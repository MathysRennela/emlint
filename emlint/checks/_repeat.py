"""Repeat-block algebra: per-scope mechanisms, repeat templates and the
cross-scope reduction that lets checks avoid full flattening.
"""

from __future__ import annotations

from bisect import bisect_right
import dataclasses
import itertools
import math
from collections.abc import Iterable, Sequence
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
class RepeatLocation:
    """REPEAT-tree location of one flattened mechanism instance.

    ``block_path`` is the tuple of 0-based ``REPEAT`` block indices from
    outermost to innermost (empty ``()`` for a top-level mechanism outside any
    ``REPEAT`` block). ``iteration`` is the matching tuple of 0-based iteration
    indices inside each enclosing ``REPEAT`` block (same length as
    ``block_path``; empty ``()`` at top level).
    """

    block_path: tuple[int, ...]
    iteration: tuple[int, ...]

    def format(self) -> str:
        """Render the block path and iteration for human-readable witnesses."""
        if not self.block_path:
            return "top-level"
        return " > ".join(
            f"REPEAT[{block}] iter {k}"
            for block, k in zip(self.block_path, self.iteration)
        )

    def to_dict(self) -> dict[str, list[int]]:
        """Serialize as JSON-friendly lists of block indices and iterations."""
        return {
            "block_path": list(self.block_path),
            "iteration": list(self.iteration),
        }


def _has_repeat_blocks(model: ErrorModel) -> bool:
    """Return True iff *model* contains any ``RepeatBlock`` (O(top-level items))."""
    return any(isinstance(item, RepeatBlock) for item in model.error_mechanisms)


def _format_repeat_tag(location: RepeatLocation) -> str:
    """Bracketed repeat-location suffix for witness strings."""
    return f" [{location.format()}]"


@dataclass(frozen=True)
class _RepeatNodeIndex:
    block_idx: int
    body: _ScopeIndex
    count: int
    body_count: int


@dataclass(frozen=True)
class _ScopeIndex:
    total_count: int
    ends: tuple[int, ...]
    children: tuple[_RepeatNodeIndex | None, ...]


def _build_scope_index(
    items: Sequence[ErrorMechanism | RepeatBlock],
) -> _ScopeIndex:
    ends: list[int] = []
    children: list[_RepeatNodeIndex | None] = []
    running = 0
    repeat_idx = 0
    for item in items:
        if isinstance(item, ErrorMechanism):
            running += 1
            ends.append(running)
            children.append(None)
        elif isinstance(item, RepeatBlock):
            block_idx = repeat_idx
            repeat_idx += 1
            if item.count == 0:
                continue
            body_index = _build_scope_index(item.body)
            if body_index.total_count == 0:
                continue
            running += item.count * body_index.total_count
            ends.append(running)
            children.append(
                _RepeatNodeIndex(
                    block_idx=block_idx,
                    body=body_index,
                    count=item.count,
                    body_count=body_index.total_count,
                )
            )
    return _ScopeIndex(total_count=running, ends=tuple(ends), children=tuple(children))


class RepeatIndex:
    """O(nesting depth) mapper from flat mechanism index to ``RepeatLocation``.

    Built in one walk over the model's ``REPEAT`` tree (cost proportional to
    AST size, never to repeat counts). Each ``locate(flat_index)`` call uses
    binary search and ``divmod`` per nesting level.
    """

    def __init__(self, root: _ScopeIndex) -> None:
        self._root = root

    @property
    def total_mechanisms(self) -> int:
        return self._root.total_count

    def locate(self, flat_index: int) -> RepeatLocation:
        """Map *flat_index* in ``model.flattened()`` to ``(block_path, iteration)``."""
        if (
            isinstance(flat_index, bool)
            or not isinstance(flat_index, int)
            or flat_index < 0
            or flat_index >= self._root.total_count
        ):
            raise IndexError(
                f"flat mechanism index {flat_index!r} out of range "
                f"(0..{self._root.total_count - 1})"
            )
        block_path: list[int] = []
        iteration: list[int] = []
        cur = self._root
        rem = flat_index
        while True:
            pos = bisect_right(cur.ends, rem)
            start = cur.ends[pos - 1] if pos > 0 else 0
            local = rem - start
            child = cur.children[pos]
            if child is None:
                return RepeatLocation(tuple(block_path), tuple(iteration))
            iter_idx, rem = divmod(local, child.body_count)
            block_path.append(child.block_idx)
            iteration.append(iter_idx)
            cur = child.body


def build_repeat_index(model: ErrorModel) -> RepeatIndex:
    """Build an O(depth) flat-index locator for *model*'s ``REPEAT`` tree."""
    model._validate_tree()
    return RepeatIndex(_build_scope_index(model.error_mechanisms))


def locate_flat_mechanism(model: ErrorModel, flat_index: int) -> RepeatLocation:
    """Map *flat_index* in ``model.flattened()`` to ``RepeatLocation`` in O(depth)."""
    return build_repeat_index(model).locate(flat_index)


@dataclass(frozen=True)
class _RepeatTemplate:
    mechanism: ErrorMechanism
    absolute_start: int
    repeat_axes: tuple[tuple[int, int], ...]
    block_path: tuple[int, ...] = ()
    first_flat_index: int = 0


def _template_location(template: _RepeatTemplate) -> RepeatLocation:
    """First-iteration ``RepeatLocation`` of *template* (matching ``absolute_start``)."""
    return RepeatLocation(
        block_path=template.block_path,
        iteration=(0,) * len(template.block_path),
    )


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


def _is_live(mechanism: ErrorMechanism) -> bool:
    """Whether a line can change an outcome: nonzero rate, nonempty effective set.

    A rate-0 line never fires and a line whose targets cancel flips nothing;
    neither changes the distribution the DEM describes, so checks that answer
    a question about that distribution ignore them (as
    ``observable_independence`` always has for rate 0). Representation checks
    (``probability_bounds``, ``null_mechanism``, ``duplicates``,
    ``mechanism_arity``) still report them. Rate and emptiness are unchanged by
    a repeat shift, so filtering templates is exact.
    """
    return mechanism.probability != 0.0 and bool(
        mechanism.detectors or mechanism.observables
    )


def _semantic_view(model: ErrorModel) -> ErrorModel:
    """Return *model*, or a flat copy in which rate-1 lines that cancel have rate 0.

    Lines on one effective target set fold by XOR of their events, and two
    lines of rate exactly 1 fold to the identity (``x XOR 1 XOR 1 = x``):
    ``error(1) L0`` written twice never flips ``L0``. ``_is_live`` and the
    per-line findings judge one line at a time and would count both. So in
    each effective target set of the flattened stream (where cancellation
    across ``REPEAT`` iterations shows), the rate-1 lines are set to rate 0 in
    pairs, keeping the first one when their number is odd. The fold of every
    set is unchanged, so the distribution is too, and every semantic check
    already ignores rate-0 lines. Rates of 1 are outside the ``[0, 1/2)``
    semantic domain and ``probability_bounds`` warns on each; this only keeps
    the semantic checks exact on such input.

    Common path: fewer than two lines of rate 1, *model* returned as is after
    one pass over the written lines (no template construction, which on a
    large flat model costs as much as a cheap check). Otherwise O(flattened
    mechanisms); a returned copy is flat and keeps line positions, so
    witnesses still name the same lines.
    """

    def rate_one_lines(
        items: (
            tuple[ErrorMechanism | RepeatBlock, ...]
            | list[ErrorMechanism | RepeatBlock]
        ),
        multiplicity: int,
        found: int,
    ) -> int:
        # Instances of rate-1 lines, counted with their REPEAT multiplicity
        # (as _template_multiplicity does), stopping once two are found.
        for item in items:
            if found >= 2:
                break
            if isinstance(item, ErrorMechanism):
                if item.probability == 1.0:
                    found += multiplicity
            elif isinstance(item, RepeatBlock) and item.count:
                found = rate_one_lines(item.body, multiplicity * item.count, found)
        return found

    if rate_one_lines(model.error_mechanisms, 1, 0) < 2:
        return model
    flat = list(model.iter_flattened())
    positions: dict[tuple[frozenset[int], frozenset[int]], list[int]] = {}
    for index, mech in enumerate(flat):
        if mech.probability == 1.0:
            positions.setdefault((mech.detectors, mech.observables), []).append(index)
    zeroed = {
        index for found in positions.values() for index in found[len(found) % 2 :]
    }
    if not zeroed:
        return model
    values = {f.name: getattr(model, f.name) for f in dataclasses.fields(ErrorModel)}
    values.update(
        detectors=set(model.detectors),
        observables=set(model.observables),
        detector_coords=dict(model.detector_coords),
        unknown_instructions=list(model.unknown_instructions),
        allowed_rates=(
            list(model.allowed_rates) if model.allowed_rates is not None else None
        ),
        channel_spec=(
            dict(model.channel_spec) if model.channel_spec is not None else None
        ),
        error_mechanisms=[
            dataclasses.replace(mech, probability=0.0) if index in zeroed else mech
            for index, mech in enumerate(flat)
        ],
    )
    return ErrorModel(**values)


def _has_live_mechanisms(model: ErrorModel) -> bool:
    """Whether some line of the model is live (``_is_live``); O(templates)."""
    return any(_is_live(t.mechanism) for t in _iter_repeat_templates(model))


def _has_overlapping_components(model: ErrorModel) -> bool:
    """Whether some mechanism's ``^`` components share a detector.

    Only then does the decoder-facing union of components (``_consumer_signature``)
    differ from the effective target set, the XOR of the components, which is
    what the mechanism flips. Stim never writes overlapping components.
    """
    return any(
        template.mechanism.decomposition_hints
        and _consumer_signature(template.mechanism)[0] != template.mechanism.detectors
        for template in _iter_repeat_templates(model)
    )


def _effective_signature_states(
    model: ErrorModel,
) -> dict[tuple[frozenset[int], frozenset[int]], tuple[int, float, list[float]]]:
    """Per effective target set: line count, XOR-folded rate and the rates.

    Streams the flattened model; used only when components overlap, where the
    shared cross-scope reduction (keyed by the decoder-facing union) differs.
    """
    states: dict[
        tuple[frozenset[int], frozenset[int]], tuple[int, float, list[float]]
    ] = {}
    for mech in model.iter_flattened():
        key = (mech.detectors, mech.observables)
        count, folded, rates = states.get(key, (0, 0.0, []))
        p = mech.probability
        rates.append(p)
        states[key] = (count + 1, folded + p - 2.0 * folded * p, rates)
    return states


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
            # XOR fold of `count` copies of b_peff: (1 - (1 - 2p)^N) / 2, in a
            # form that keeps precision for small p (expm1/log1p); p >= 1/2 uses
            # the direct form, where log1p(-2p) is undefined or -inf.
            if 0.0 <= b_peff < 0.5:
                p_total = -0.5 * math.expm1(block.count * math.log1p(-2.0 * b_peff))
            else:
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
        block_path: tuple[int, ...],
        flat_offset: int,
    ) -> int:
        """Walk *items* once, returning the total flattened mechanism count."""
        body_flat = 0
        repeat_idx = 0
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
                result.append(
                    _RepeatTemplate(
                        item,
                        scope_start,
                        repeat_axes,
                        block_path,
                        flat_offset + body_flat,
                    )
                )
                body_flat += 1
            elif isinstance(item, RepeatBlock):
                block_idx = repeat_idx
                repeat_idx += 1
                if item.count == 0:
                    continue
                child_body_flat = walk(
                    item.body,
                    scope_start + item.absolute_start_offset,
                    repeat_axes + ((item.count, item.detector_offset_per_iteration),),
                    block_path + (block_idx,),
                    flat_offset + body_flat,
                )
                body_flat += item.count * child_body_flat
        return body_flat

    walk(model.error_mechanisms, 0, (), (), 0)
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


def _ceil_div(numerator: int, denominator: int) -> int:
    """Exact integer ceiling division for positive *denominator*."""
    return -((-numerator) // denominator)


def _solve_template_iterations(
    template: _RepeatTemplate,
    target_shift: int,
    *,
    limit: int | None = None,
) -> list[tuple[int, ...]]:
    """Solve ``target_shift - absolute_start == sum(k_i * stride_i)`` over axes.

    Clamps each nonzero-stride axis analytically from the suffix ``[min, max]``
    bounds (O(1) per axis when strides do not overlap) and solves zero-stride
    axes once before replicating up to *limit* (or using ``k = 0`` as the single
    representative iteration when *limit* is ``None``), so cost stays
    independent of huge repeat counts.
    """
    axes = template.repeat_axes
    remaining = target_shift - template.absolute_start
    if not axes:
        return [()] if remaining == 0 else []

    # Precompute suffix [min_sum, max_sum] bounds for O(depth) clamping.
    n = len(axes)
    min_rem = [0] * (n + 1)
    max_rem = [0] * (n + 1)
    for i in range(n - 1, -1, -1):
        count, stride = axes[i]
        lo = min(0, (count - 1) * stride)
        hi = max(0, (count - 1) * stride)
        min_rem[i] = min_rem[i + 1] + lo
        max_rem[i] = max_rem[i + 1] + hi

    def solve(index: int, rest: int, budget: int | None) -> list[tuple[int, ...]]:
        if budget is not None and budget <= 0:
            return []
        if rest < min_rem[index] or rest > max_rem[index]:
            return []
        count, stride = axes[index]
        if index == n - 1:
            if stride == 0:
                if rest != 0:
                    return []
                cap = 1 if budget is None else min(count, budget)
                return [(k,) for k in range(cap)]
            if rest % stride != 0:
                return []
            k = rest // stride
            return [(k,)] if 0 <= k < count else []

        if stride == 0:
            sub_solutions = solve(index + 1, rest, budget)
            if not sub_solutions:
                return []
            k_cap = 1 if budget is None else count
            out: list[tuple[int, ...]] = []
            for k in range(k_cap):
                for tail in sub_solutions:
                    out.append((k, *tail))
                    if budget is not None and len(out) >= budget:
                        return out
            return out

        lo_rem = min_rem[index + 1]
        hi_rem = max_rem[index + 1]
        if stride > 0:
            k_min = max(0, _ceil_div(rest - hi_rem, stride))
            k_max = min(count - 1, (rest - lo_rem) // stride)
        else:
            pos_stride = -stride
            k_min = max(0, _ceil_div(lo_rem - rest, pos_stride))
            k_max = min(count - 1, (hi_rem - rest) // pos_stride)
        if k_min > k_max:
            return []

        out = []
        for k in range(k_min, k_max + 1):
            rem_budget = None if budget is None else budget - len(out)
            if rem_budget is not None and rem_budget <= 0:
                break
            for tail in solve(index + 1, rest - k * stride, rem_budget):
                out.append((k, *tail))
                if budget is not None and len(out) >= budget:
                    return out
        return out

    return solve(0, remaining, limit)


def _locate_signature_locations(
    model: ErrorModel,
    signatures: Iterable[tuple[frozenset[int], frozenset[int]]],
    *,
    use_effective: bool = False,
    max_per_signature: int | None = None,
    live_only: bool = False,
    source_model: ErrorModel | None = None,
    predicate: object | None = None,
) -> dict[
    tuple[frozenset[int], frozenset[int]],
    list[tuple[ErrorMechanism, RepeatLocation]],
]:
    """Locate concrete ``(witness, RepeatLocation)`` entries for *signatures*.

    Uses the template tree and exact axis solving rather than walking every
    expanded repeat iteration, so cost grows with template/nesting size instead
    of repeat counts. When *source_model* differs from *model* (e.g. a flat
    ``_semantic_view`` copy with cancelled rate-1 lines zeroed to ``p = 0``),
    matching surviving lines are mapped back to *source_model* via one
    ``build_repeat_index(source_model)``.
    """
    sig_list = list(dict.fromkeys(signatures))
    if not sig_list:
        return {}

    def _matches_filter(mech: ErrorMechanism) -> bool:
        if live_only and mech.probability == 0.0:
            return False
        if callable(predicate) and not predicate(mech):
            return False
        return True

    if source_model is not None and source_model is not model:
        sig_set = set(sig_list)
        repeat_index = (
            build_repeat_index(source_model)
            if _has_repeat_blocks(source_model)
            else None
        )
        result: dict[
            tuple[frozenset[int], frozenset[int]],
            list[tuple[ErrorMechanism, RepeatLocation]],
        ] = {}
        for flat_idx, item in enumerate(model.error_mechanisms):
            if not isinstance(item, ErrorMechanism) or not _matches_filter(item):
                continue
            sig = (
                (item.detectors, item.observables)
                if use_effective
                else _consumer_signature(item)
            )
            if sig not in sig_set:
                continue
            bucket = result.setdefault(sig, [])
            if max_per_signature is not None and len(bucket) >= max_per_signature:
                continue
            loc = (
                repeat_index.locate(flat_idx)
                if repeat_index is not None
                else RepeatLocation((), ())
            )
            bucket.append((item, loc))
        return result

    by_shape: dict[tuple, dict[int, tuple[frozenset[int], frozenset[int]]]] = {}
    for sig in sig_list:
        dets, obs = sig
        low = min(dets) if dets else 0
        shape = (obs, tuple(sorted(d - low for d in dets)))
        by_shape.setdefault(shape, {})[low] = sig

    result = {}
    for template in _iter_repeat_templates(model):
        mech = template.mechanism
        if not _matches_filter(mech):
            continue
        dets, obs = (
            (mech.detectors, mech.observables)
            if use_effective
            else _consumer_signature(mech)
        )
        low = min(dets) if dets else 0
        shape = (obs, tuple(sorted(d - low for d in dets)))
        mates = by_shape.get(shape)
        if not mates:
            continue
        if not dets:
            ((_low, sig),) = mates.items()
            bucket = result.setdefault(sig, [])
            remaining_limit = (
                None if max_per_signature is None else max_per_signature - len(bucket)
            )
            if remaining_limit is not None and remaining_limit <= 0:
                continue
            if not template.repeat_axes:
                bucket.append(
                    (
                        mech.shifted(template.absolute_start),
                        _template_location(template),
                    )
                )
            else:
                needs_iter_shift = bool(
                    mech.decomposition_hints or mech.repeated_targets
                )
                base_shifted = (
                    None if needs_iter_shift else mech.shifted(template.absolute_start)
                )
                for ks in itertools.islice(
                    itertools.product(*(range(c) for c, _ in template.repeat_axes)),
                    remaining_limit,
                ):
                    if base_shifted is not None:
                        shifted = base_shifted
                    else:
                        iter_shift = template.absolute_start + sum(
                            k * stride
                            for k, (_c, stride) in zip(ks, template.repeat_axes)
                        )
                        shifted = mech.shifted(iter_shift)
                    bucket.append(
                        (
                            shifted,
                            RepeatLocation(
                                block_path=template.block_path, iteration=ks
                            ),
                        )
                    )
            continue
        for target_low, sig in mates.items():
            existing = result.get(sig)
            remaining_limit = (
                None
                if max_per_signature is None
                else max_per_signature - (len(existing) if existing is not None else 0)
            )
            if remaining_limit is not None and remaining_limit <= 0:
                continue
            shift = target_low - low
            sols = _solve_template_iterations(template, shift, limit=remaining_limit)
            if not sols:
                continue
            bucket = result.setdefault(sig, [])
            for ks in sols:
                loc = RepeatLocation(block_path=template.block_path, iteration=ks)
                bucket.append((mech.shifted(shift), loc))
    return result


def _repeat_local_weighted_indexed(
    model: ErrorModel,
) -> Iterator[tuple[ErrorMechanism, int, int]]:
    """Yield ``(mechanism, instances, first_flat_index)`` matching ``_repeat_local_weighted``."""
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
        for flat_idx, mech in enumerate(model.flattened()):
            yield mech, 1, flat_idx
        return

    body_counts: dict[int, int] = {}

    def compute_counts(items) -> int:
        total = 0
        for item in items:
            if isinstance(item, ErrorMechanism):
                total += 1
            elif isinstance(item, RepeatBlock) and item.count:
                bc = compute_counts(item.body)
                body_counts[id(item)] = bc
                total += item.count * bc
        return total

    compute_counts(model.error_mechanisms)

    def walk(
        items, offset: int, weight: int, flat_base: int
    ) -> Iterator[tuple[ErrorMechanism, int, int]]:
        cur_flat = flat_base
        for item in items:
            if isinstance(item, ErrorMechanism):
                yield item.shifted(offset), weight, cur_flat
                cur_flat += 1
            elif item.count:
                body_count = body_counts[id(item)]
                yield from walk(
                    item.body,
                    offset + item.absolute_start_offset,
                    weight * item.count,
                    cur_flat,
                )
                cur_flat += item.count * body_count

    yield from walk(model.error_mechanisms, 0, 1, 0)


def _repeat_local_weighted(
    model: ErrorModel,
) -> Iterator[tuple[ErrorMechanism, int]]:
    """Yield ``(mechanism, instances)`` pairs, collapsing only zero-stride repeats.

    ``instances`` is how many flattened mechanisms the yielded one stands for:
    the product of the counts of its enclosing repeats when every stride is
    zero, else 1 (the flattened traversal). Counts that must match the
    flattened model (coverage ratios, instance totals) use it.
    """
    for mech, weight, _flat_idx in _repeat_local_weighted_indexed(model):
        yield mech, weight


def _repeat_local_mechanisms(model: ErrorModel) -> Iterator[ErrorMechanism]:
    """Yield exact local-check witnesses, collapsing only zero-stride repeats.

    A zero-stride repeat renders every iteration with the same absolute detector
    IDs, so per-mechanism predicates have the same verdict and witness after one
    body evaluation. Any nonzero stride can change detector coordinates or create
    a new witness, so this helper deliberately falls back to the exact flattened
    traversal. This is a restricted optimization, not a general repeat algebra.
    A collapsed mechanism stands for several flattened ones; callers that count
    mechanisms use ``_repeat_local_weighted``.
    """
    for mech, _ in _repeat_local_weighted(model):
        yield mech
