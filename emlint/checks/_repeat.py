"""Repeat-block algebra: per-scope mechanisms, repeat templates and the
cross-scope reduction that lets checks avoid full flattening.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Iterator

from emlint.model import (
    ErrorMechanism,
    ErrorModel,
    RepeatBlock,
    validate_progression_ids,
    validate_shifted_ids,
)


@dataclass(frozen=True)
class _ScopeMechanism:
    mechanism: ErrorMechanism
    absolute_start: int
    detector_stride: int
    count: int


@dataclass(frozen=True)
class _RepeatTemplate:
    mechanism: ErrorMechanism
    absolute_start: int
    repeat_axes: tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class _CrossScopeReduction:
    signature_states: dict[
        tuple[frozenset[int], frozenset[int]], tuple[int, float, list[float] | None]
    ]
    conflicts: dict[frozenset[int], set[frozenset[int]]]
    multiplicity: int = 1


def _consumer_signature(
    mechanism: ErrorMechanism,
) -> tuple[frozenset[int], frozenset[int]]:
    """Return the mechanism signature as downstream decoders consume it.

    For decomposed mechanisms (``^``-separated components), decoder-facing
    consumers such as sinter and pymatching treat each component as an
    independent fault: detector symptoms merge by union of component sets,
    while observable frame changes compose by XOR (firing both components of
    ``D0 L0 ^ D1 L0`` flips L0 twice, i.e. not at all). For hand-written DEMs
    whose components share detectors, the XOR-folded ``mechanism.detectors``
    under-reports the syndrome; the union over decomposition_hints restores
    it. Mechanisms without hints are returned unchanged.
    """
    if not mechanism.decomposition_hints:
        return (mechanism.detectors, mechanism.observables)
    dets: set[int] = set()
    for cdets, _cobs in mechanism.decomposition_hints:
        dets |= cdets
    return (frozenset(dets), mechanism.observables)


def _decomposition_structure(mechanism: ErrorMechanism) -> tuple:
    """Return a canonical decomposition structure for component-aware reporting.

    A plain (undecomposed) mechanism is ``("plain",)``. A ``^``-decomposed
    mechanism is ``("decomposed", components)`` where ``components`` is the
    sorted tuple of its per-component ``(detectors, observables)`` pairs.

    Two mechanisms with the same merged signature but different decomposition
    structures are distinct fault paths that collide only at the decoder-facing
    (union) granularity, not true duplicates of the same path.
    """

    if not mechanism.decomposition_hints:
        return ("plain",)
    components = tuple(
        sorted(
            (tuple(sorted(cdets)), tuple(sorted(cobs)))
            for cdets, cobs in mechanism.decomposition_hints
        )
    )
    return ("decomposed", components)


def _decompositions_per_signature(
    model: ErrorModel,
    signatures: Iterable[tuple[frozenset[int], frozenset[int]]] | None = None,
) -> dict[tuple[frozenset[int], frozenset[int]], set[tuple]]:
    """Map each merged signature to the distinct decomposition structures it spans.

    Iterates the flattened mechanisms so the map is faithful to the decoder-
    facing view: a signature is mixed when it is produced by mechanisms with
    different decomposition structures, including collisions that only arise
    across repeat iterations (a plain mechanism in one round and a decomposed
    mechanism with the same merged signature in another). A signature whose set
    has more than one element is a mixed group: distinct fault paths that
    collide at the merged-signature granularity but are not true duplicates.

    When ``signatures`` is given, only those keys are populated (each with the
    same value as the unrestricted map); callers pass the signatures they will
    look up so the per-mechanism structure canonicalization is not paid for
    the (typically large) remainder.
    """

    result: dict[tuple[frozenset[int], frozenset[int]], set[tuple]] = {}
    if signatures is None:
        for mechanism in _repeat_local_mechanisms(model):
            signature = _consumer_signature(mechanism)
            result.setdefault(signature, set()).add(_decomposition_structure(mechanism))
        return result
    # Only the requested signatures are needed: solve, per repeat template,
    # which instance (if any) lands on each of them, instead of expanding
    # every repeat iteration (a nonzero-stride repeat can have 200,000
    # iterations).
    # Requested signatures grouped by translation class (shape), keyed by
    # their lowest detector.
    by_shape: dict[tuple, dict[int, tuple]] = {}
    for signature in signatures:
        dets, obs = signature
        low = min(dets) if dets else 0
        shape = (obs, tuple(sorted(d - low for d in dets)))
        by_shape.setdefault(shape, {})[low] = signature
    for template in _iter_repeat_templates(model):
        mech = template.mechanism
        dets, obs = _consumer_signature(mech)
        low = min(dets) if dets else 0
        shape = (obs, tuple(sorted(d - low for d in dets)))
        mates = by_shape.get(shape)
        if not mates:
            continue
        if not dets:
            # Detector-free: every instance has this signature and the same
            # structure; one instance stands for all.
            ((_low, signature),) = mates.items()
            result.setdefault(signature, set()).add(_decomposition_structure(mech))
            continue
        hits: list[tuple[int, tuple]] = []
        if _template_multiplicity(template) <= len(mates):
            # Fewer instances than candidate signatures: walk the instances.
            for ks in itertools.product(*(range(c) for c, _ in template.repeat_axes)):
                offset = template.absolute_start + sum(
                    k * stride for k, (_c, stride) in zip(ks, template.repeat_axes)
                )
                signature = mates.get(low + offset)
                if signature is not None:
                    hits.append((offset, signature))
        else:
            # Fewer candidates than instances (a long repeat): solve for the
            # instance that lands on each candidate, if any.
            for target_low, signature in mates.items():
                offset = _template_offset(template, target_low - low)
                if offset is not None:
                    hits.append((offset, signature))
        for offset, signature in hits:
            result.setdefault(signature, set()).add(
                _decomposition_structure(mech.shifted(offset))
            )
    return result


def _template_offset(template: _RepeatTemplate, shift: int) -> int | None:
    """Absolute shift of an instance of *template* that moves it by *shift*.

    ``shift`` is the wanted translation of the template's own detector IDs;
    the instance exists when ``shift - absolute_start`` is a sum of
    ``k_i * stride_i`` with ``0 <= k_i < count_i`` over its repeat axes.
    Returns ``None`` when no instance has that shift.
    """
    remaining = shift - template.absolute_start
    axes = template.repeat_axes

    def solve(index: int, rest: int) -> bool:
        if index == len(axes):
            return rest == 0
        count, stride = axes[index]
        if index == len(axes) - 1:
            if stride == 0:
                return rest == 0
            return rest % stride == 0 and 0 <= rest // stride < count
        return any(solve(index + 1, rest - k * stride) for k in range(count))

    return shift if solve(0, remaining) else None


def _reduce_cross_scope_mechanisms(
    mechanisms: Iterable[ErrorMechanism],
) -> _CrossScopeReduction:
    """Reduce mechanisms exactly for both cross-scope predicates."""
    signature_states: dict[
        tuple[frozenset[int], frozenset[int]], tuple[int, float, list[float] | None]
    ] = {}
    first_observable: dict[frozenset[int], frozenset[int]] = {}
    conflicts: dict[frozenset[int], set[frozenset[int]]] = {}

    for mechanism in mechanisms:
        signature = _consumer_signature(mechanism)
        state = signature_states.get(signature)
        if state is None:
            signature_states[signature] = (1, mechanism.probability, None)
        else:
            count, p_effective, probabilities = state
            if probabilities is None:
                probabilities = [p_effective]
            probabilities.append(mechanism.probability)
            p_effective = p_effective * (
                1 - mechanism.probability
            ) + mechanism.probability * (1 - p_effective)
            signature_states[signature] = (
                count + 1,
                p_effective,
                probabilities,
            )
        existing = first_observable.get(signature[0])
        if existing is None:
            first_observable[signature[0]] = signature[1]
        elif existing != signature[1]:
            conflicts.setdefault(signature[0], {existing}).add(signature[1])

    return _CrossScopeReduction(signature_states, conflicts)


def _symbolic_cross_scope_reduction(
    model: ErrorModel,
) -> _CrossScopeReduction | None:
    """Return an exact no-cross-iteration reduction for a narrow repeat shape."""
    if len(model.error_mechanisms) != 1:
        return None
    block = model.error_mechanisms[0]
    if not isinstance(block, RepeatBlock):
        return None
    if block.count == 0:
        return _CrossScopeReduction({}, {})
    if any(not isinstance(item, ErrorMechanism) for item in block.body):
        return None

    body = [item for item in block.body if isinstance(item, ErrorMechanism)]
    if not body:
        return _CrossScopeReduction({}, {})
    if block.detector_offset_per_iteration == 0:
        for item in body:
            validate_shifted_ids(
                item.detectors,
                block.absolute_start_offset,
                "absolute detector",
            )
        if not all(
            math.isfinite(item.probability) and 0.0 <= item.probability <= 1.0
            for item in body
        ):
            return None
        shifted_body = [item.shifted(block.absolute_start_offset) for item in body]
        body_reduction = _reduce_cross_scope_mechanisms(shifted_body)
        if block.count == 1:
            return body_reduction
        scaled_states: dict[
            tuple[frozenset[int], frozenset[int]], tuple[int, float, list[float] | None]
        ] = {}
        for signature, (
            b_count,
            b_peff,
            b_probs,
        ) in body_reduction.signature_states.items():
            total_count = b_count * block.count
            p_total = 0.5 * (1.0 - (1.0 - 2.0 * b_peff) ** block.count)
            base_probs = [b_peff] if b_probs is None else b_probs
            scaled_states[signature] = (
                total_count,
                p_total,
                base_probs * block.count if total_count > 1 else None,
            )
        return _CrossScopeReduction(
            signature_states=scaled_states,
            conflicts=body_reduction.conflicts,
            multiplicity=1,
        )
    for item in body:
        validate_progression_ids(
            item.detectors,
            block.absolute_start_offset,
            block.detector_offset_per_iteration,
            block.count,
            "absolute detector",
        )
    if block.count <= 1:
        return _reduce_cross_scope_mechanisms(
            item.shifted(block.absolute_start_offset) for item in body
        )

    # The reduction below groups by the decoder-facing consumer signature, so
    # the no-collision argument must be made in that same space. For decomposed
    # bodies the raw XOR-folded detector sets can differ across iterations
    # while the hint-union consumer signature sets collide; falling back on
    # raw-set equality alone would let the multiplicity shortcut silently drop
    # a cross-iteration conflict. Hint unions are supersets of raw folds, and
    # span the raw span, so the delta bound is also computed here.
    consumer_sets = [_consumer_signature(item)[0] for item in body]
    if any(not consumer for consumer in consumer_sets):
        return None
    min_detector = min(min(consumer) for consumer in consumer_sets)
    max_detector = max(max(consumer) for consumer in consumer_sets)
    body_span = max_detector - min_detector
    stride = abs(block.detector_offset_per_iteration)
    max_delta = min(block.count - 1, body_span // stride)

    # Equality between two finite translated detector sets depends only on the
    # iteration difference. Check every possible difference that can overlap.
    for delta in range(1, max_delta + 1):
        offset = delta * block.detector_offset_per_iteration
        shifted = [item.shifted(offset) for item in body]
        for left_union in consumer_sets:
            for right in shifted:
                if left_union == _consumer_signature(right)[0]:
                    return None

    reduction = _reduce_cross_scope_mechanisms(
        item.shifted(block.absolute_start_offset) for item in body
    )
    return _CrossScopeReduction(
        signature_states=reduction.signature_states,
        conflicts=reduction.conflicts,
        multiplicity=block.count,
    )


def _cross_scope_reduction(model: ErrorModel) -> _CrossScopeReduction:
    """Build or reuse one exact streaming reduction for both cross-scope checks."""
    cached = getattr(model, "_cross_scope_reduction", None)
    if cached is not None:
        return cached

    model._validate_tree()
    reduction = _symbolic_cross_scope_reduction(model)
    if reduction is None:
        reduction = _reduce_cross_scope_mechanisms(model.iter_flattened())
    if hasattr(model, "_cross_scope_reduction"):
        object.__setattr__(model, "_cross_scope_reduction", reduction)
    return reduction


def _iter_repeat_templates(model: ErrorModel) -> tuple[_RepeatTemplate, ...]:
    """Return repeat-body templates without expanding repeat counts.

    Each repeat axis is represented as ``(count, detector_stride)``.  The
    detector IDs of a concrete instance are obtained by adding the template's
    absolute start and one valid multiple of every axis stride.
    """
    cached = getattr(model, "_repeat_templates", None)
    if cached is not None:
        return cached

    model._validate_tree()
    result: list[_RepeatTemplate] = []

    def walk(
        items: (
            tuple[ErrorMechanism | RepeatBlock, ...]
            | list[ErrorMechanism | RepeatBlock]
        ),
        scope_start: int,
        repeat_axes: tuple[tuple[int, int], ...],
    ) -> None:
        for item in items:
            if isinstance(item, ErrorMechanism):
                min_offset = scope_start + sum(
                    min(0, (count - 1) * stride) for count, stride in repeat_axes
                )
                max_offset = scope_start + sum(
                    max(0, (count - 1) * stride) for count, stride in repeat_axes
                )
                validate_shifted_ids(item.detectors, min_offset, "absolute detector")
                validate_shifted_ids(item.detectors, max_offset, "absolute detector")
                result.append(_RepeatTemplate(item, scope_start, repeat_axes))
            elif isinstance(item, RepeatBlock):
                if item.count == 0:
                    continue
                walk(
                    item.body,
                    scope_start + item.absolute_start_offset,
                    repeat_axes + ((item.count, item.detector_offset_per_iteration),),
                )

    walk(model.error_mechanisms, 0, ())
    templates = tuple(result)
    if hasattr(model, "_repeat_templates"):
        object.__setattr__(model, "_repeat_templates", templates)
    return templates


def _iter_scope_mechanisms(model: ErrorModel) -> list[_ScopeMechanism]:
    """Return mechanism templates with nested scopes inlined and outer counts intact."""
    model._validate_tree()
    result: list[_ScopeMechanism] = []

    def walk(items, scope_start: int, scope_stride: int, scope_count: int) -> None:
        for item in items:
            if isinstance(item, ErrorMechanism):
                validate_progression_ids(
                    item.detectors,
                    scope_start,
                    scope_stride,
                    scope_count,
                    "absolute detector",
                )
                result.append(
                    _ScopeMechanism(item, scope_start, scope_stride, scope_count)
                )
            elif isinstance(item, RepeatBlock):
                if item.count == 0:
                    continue
                for k in range(item.count):
                    walk(
                        item.body,
                        scope_start
                        + item.absolute_start_offset
                        + k * item.detector_offset_per_iteration,
                        scope_stride,
                        scope_count,
                    )

    for item in model.error_mechanisms:
        if isinstance(item, ErrorMechanism):
            result.append(_ScopeMechanism(item, 0, 0, 1))
        else:
            if item.count:
                walk(
                    item.body,
                    item.absolute_start_offset,
                    item.detector_offset_per_iteration,
                    item.count,
                )
    return result


def _origin_mechanisms(
    model: ErrorModel,
    signatures: set[tuple[frozenset[int], frozenset[int]]],
) -> dict[
    tuple[frozenset[int], frozenset[int]], list[tuple[ErrorMechanism, tuple[int, ...]]]
]:
    """Index rendered-conflict signatures for concrete failure witnesses.

    The signature filter bounds stored provenance, but traversal still visits
    expanded repeat iterations. This helper is not repeat-count independent;
    a future streaming witness index would be a separate optimization.
    """
    model._validate_tree()
    result: dict[
        tuple[frozenset[int], frozenset[int]],
        list[tuple[ErrorMechanism, tuple[int, ...]]],
    ] = {}

    def walk(items, scope_start: int, path: tuple[int, ...]) -> None:
        for item in items:
            if isinstance(item, ErrorMechanism):
                validate_shifted_ids(item.detectors, scope_start, "absolute detector")
                witness = item.shifted(scope_start)
                consumer_signature = _consumer_signature(witness)
                if consumer_signature in signatures:
                    result.setdefault(consumer_signature, []).append((witness, path))
            elif isinstance(item, RepeatBlock):
                for k in range(item.count):
                    walk(
                        item.body,
                        scope_start
                        + item.absolute_start_offset
                        + k * item.detector_offset_per_iteration,
                        path + (k,),
                    )

    walk(model.error_mechanisms, 0, ())
    return result


def _template_multiplicity(template: _RepeatTemplate) -> int:
    """Return how many concrete mechanism instances this template represents.

    A repeat-body template is walked once per body position, not once per
    absolute instance (see _iter_repeat_templates). The actual number of
    flattened mechanism instances it stands for is the product of the repeat
    counts of every enclosing axis (1 for a template with no enclosing repeat).
    """
    total = 1
    for count, _stride in template.repeat_axes:
        total *= count
    return total


def _repeat_local_mechanisms(model: ErrorModel) -> Iterator[ErrorMechanism]:
    """Yield exact local-check witnesses, collapsing only zero-stride repeats.

    A zero-stride repeat renders every iteration with the same absolute detector
    IDs, so per-mechanism predicates have the same verdict and witness after one
    body evaluation. Any nonzero stride can change detector coordinates or create
    a new witness, so this helper deliberately falls back to the exact flattened
    traversal. This is a restricted optimization, not a general repeat algebra.
    """
    model._validate_tree()

    def has_nonzero_stride(items) -> bool:
        return any(
            isinstance(item, RepeatBlock)
            and (
                item.detector_offset_per_iteration != 0 or has_nonzero_stride(item.body)
            )
            for item in items
        )

    if has_nonzero_stride(model.error_mechanisms):
        yield from model.flattened()
        return

    def walk(items, offset: int):
        for item in items:
            if isinstance(item, ErrorMechanism):
                yield item.shifted(offset)
            elif item.count:
                yield from walk(item.body, offset + item.absolute_start_offset)

    yield from walk(model.error_mechanisms, 0)
