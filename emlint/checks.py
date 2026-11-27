"""
Property checks for detector error models.

All checks must be pure functions that take an ErrorModel and return a PropertyResult.
They should not raise exceptions.
Any internal errors should be caught and reported as failed checks with appropriate severity and messaging.
They must include counter_example and counter_example_data when passed=False.
"""

from __future__ import annotations

import heapq
import itertools
import math
from bisect import bisect_right
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Iterator

from emlint.model import (
    ErrorMechanism,
    ErrorModel,
    RepeatBlock,
    validate_progression_ids,
    validate_shifted_ids,
)
from emlint.report import CheckFn, PropertyResult

_MAX_SHOWN = 10  # max counter-examples shown in truncated lists


def _require_max_shown(max_shown: object) -> None:
    """Raise ``ValueError`` unless ``max_shown`` is a positive non-bool ``int``.

    ``max_shown`` only bounds the counter-example listing, so an invalid value
    is a caller bug. It is rejected loudly rather than replacing the verdict
    with an exit-code-neutral ``skipped`` result, which would let an
    ``error``-severity check stop reporting a buggy DEM.
    """
    if isinstance(max_shown, bool) or not isinstance(max_shown, int) or max_shown < 1:
        raise ValueError(f"max_shown must be a positive integer (got {max_shown!r})")


_MAX_EXPECTED_OBSERVABLES = 100_000  # budget cap for declared observable counts


def _declared_detector_ids(
    model: ErrorModel,
    mechanisms: Iterable[ErrorMechanism] | None = None,
) -> set[int]:
    """Return the authoritative detector universe for a check.

    When ``expected_detector_ids`` is declared it replaces Stim's inferred
    ``0..num_detectors-1`` range, so sparse detector labels do not create
    phantom obligations. Referenced detector IDs and coordinate-bearing IDs are
    always unioned in: an incomplete declared set must not be able to hide a
    detector that the DEM actually uses (soundness floor).
    """
    expected = getattr(model, "expected_detector_ids", None)
    if expected is None:
        base = set(model.detectors)
    else:
        base = set(expected)
    if mechanisms is None:
        mechanisms = model.flattened()
    return (
        base
        | set(model.detector_coords)
        | {detector for mech in mechanisms for detector in mech.detectors}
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
) -> dict[tuple[frozenset[int], frozenset[int]], set[tuple]]:
    """Map each merged signature to the distinct decomposition structures it spans.

    Iterates the flattened mechanisms so the map is faithful to the decoder-
    facing view: a signature is mixed when it is produced by mechanisms with
    different decomposition structures, including collisions that only arise
    across repeat iterations (a plain mechanism in one round and a decomposed
    mechanism with the same merged signature in another). A signature whose set
    has more than one element is a mixed group: distinct fault paths that
    collide at the merged-signature granularity but are not true duplicates.
    """

    result: dict[tuple[frozenset[int], frozenset[int]], set[tuple]] = {}
    for mechanism in _repeat_local_mechanisms(model):
        signature = _consumer_signature(mechanism)
        result.setdefault(signature, set()).add(_decomposition_structure(mechanism))
    return result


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


def _det_label(d: int, coords: dict[int, tuple[float, ...]]) -> str:
    """Format a detector as 'D17@(1,0,2)' when coordinates are available, else 'D17'."""
    c = coords.get(d)
    if c is not None:
        coord_str = ",".join(f"{v:g}" for v in c)
        return f"D{d}@({coord_str})"
    return f"D{d}"


def _xor_fold(probs: list[float]) -> float:
    """XOR-fold a list of probabilities: p1 ⊕ p2 ⊕ … = p1(1-p2) + p2(1-p1) iterated.

    Two independent faults p and q that produce the same (detectors,
    observables) signature are indistinguishable to a decoder and occur
    exclusively-or — exactly one fires — so the fused probability is exclusive
    addition, never plain addition. Derived in Blume-Kohout & Young,
    arXiv:2504.14643 Eq. 22, under the independent-event model class; the same
    derivation shows the fused attenuation a = -ln(1-2p) is just a_p + a_q.

    The identity element is 0.0 (no error), so an empty list returns 0.0.
    """
    if not probs:
        return 0.0
    p = probs[0]
    for q in probs[1:]:
        p = p * (1 - q) + q * (1 - p)
    return p


def _format_mech(mech) -> str:
    """Format a mechanism as 'error(p) D1 D2 L1'."""
    targets = [f"D{d}" for d in sorted(mech.detectors)] + [
        f"L{o}" for o in sorted(mech.observables)
    ]
    suffix = (" " + " ".join(targets)) if targets else ""
    return f"error({mech.probability}){suffix}"


def _has_error_mechanisms(model: ErrorModel) -> bool:
    """Return True when the model declares a mechanism at any nesting depth.

    This is declaration-based, not effect-based: a mechanism whose targets
    cancel under parity folding still counts as declared.

    Walks the repeat tree without expanding it, so a ``REPEAT 1e15`` block is
    inspected once. An empty body, or a body holding only nested empty blocks,
    counts as no mechanism. The tree is validated first, so a malformed model
    raises the same error here as on the flattening path instead of being
    silently reported as vacuous.
    """
    model._validate_tree()

    def walk(items) -> bool:
        for item in items:
            if isinstance(item, ErrorMechanism):
                return True
            if isinstance(item, RepeatBlock) and item.count and walk(item.body):
                return True
        return False

    return walk(model.error_mechanisms)


def _iter_declared_mechanisms(items):
    """Yield each ``ErrorMechanism`` node once, without expanding repeat blocks.

    Inside a repeat body, detector IDs are iteration-relative, which is exactly
    what the instruction text said — the right granularity for a parse-level
    diagnostic.
    """
    for item in items:
        if isinstance(item, ErrorMechanism):
            yield item
        elif isinstance(item, RepeatBlock) and item.count:
            yield from _iter_declared_mechanisms(item.body)


def _repeated_target_failure(
    repeated: list[ErrorMechanism], max_shown: int, skipped_all_decomposed: int = 0
) -> PropertyResult:
    """Build the ``duplicates`` failure for instructions that repeat a target."""
    lines = [
        f"error({mech.probability}) repeats {' '.join(mech.repeated_targets)}"
        for mech in repeated[:max_shown]
    ]
    if len(repeated) > max_shown:
        lines.append(f"(and {len(repeated) - max_shown} more)")
    skipped_clause = ""
    if skipped_all_decomposed:
        skipped_clause = (
            f" {skipped_all_decomposed} all-decomposed group(s) were treated as "
            f"intentional multi-decomposition and do not fail by default; pass "
            f"flag_mixed_decompositions=True to audit them."
        )
    return PropertyResult(
        name="duplicates",
        passed=False,
        severity="warning",
        message=(
            f"Found {len(repeated)} mechanism(s) that repeat a target inside "
            f"one instruction. The parity fold is unambiguous (a repeated "
            f"target cancels), but DEM readers disagree: some cancel, some "
            f"keep a self-loop, and at least one mainstream decoder rejects "
            f"the model. Stim itself folds duplicates before export, so this "
            f"shape comes from another producer or a hand edit." + skipped_clause
        ),
        counter_example="\n".join(lines),
        counter_example_data={
            "mechanism_count": len(repeated),
            "mechanisms": [
                f"error({mech.probability}) repeats "
                f"{' '.join(mech.repeated_targets)}"
                for mech in repeated
            ],
            "skipped_all_decomposed_count": skipped_all_decomposed,
        },
        hint=(
            "Re-export the DEM from a producer that XOR-folds repeated "
            "targets, or delete the duplicate target (D0 D0 has no effect)."
        ),
    )


def check_detectability(
    model: ErrorModel, max_shown: int = _MAX_SHOWN
) -> PropertyResult:
    """Verify every error mechanism that flips observables also triggers detectors.

    Metric moved: logical error rate p_L (catastrophic, -> 1/2), threshold p_th, overhead

        This check is about *detectability*: a logical error that leaves the syndrome
        trivially empty cannot be detected, and therefore not corrected, by any decoder.
        It does not verify whether the syndrome uniquely identifies which observable
        was flipped; that stronger guarantee is checked by check_correctability.

        **Shift-invariance.** The predicate (empty detector set, non-empty observable
        set) is invariant under the detector-ID shift a repeat applies: shifting an
        empty set keeps it empty, and observable IDs are never shifted. The check
        therefore evaluates one template per mechanism position
        (``_iter_repeat_templates``) without expanding repeats, and reports the instance
        count separately.

        Property: ∀m ∈ mechanisms, obs(m) ≠ ∅ → det(m) ≠ ∅

        Note: violating mechanisms have an empty detector set by definition, so
        counter-examples name observables only; coordinate-annotated detector
        labels (as used by sensitivity/duplicates/correctability) do not apply.
    """
    _require_max_shown(max_shown)
    violating_templates = [
        template
        for template in _iter_repeat_templates(model)
        if not template.mechanism.detectors and template.mechanism.observables
    ]

    if violating_templates:
        violations = [
            template.mechanism.shifted(template.absolute_start)
            for template in violating_templates
        ]
        total_instances = sum(
            _template_multiplicity(template) for template in violating_templates
        )
        lines = []
        for mech in violations[:max_shown]:
            obs_str = ", ".join(f"L{o}" for o in sorted(mech.observables))
            lines.append(
                f"error({mech.probability}) flips {obs_str} but triggers 0 detectors"
            )
        counter = "; ".join(lines)
        if len(violations) > max_shown:
            counter += f" (and {len(violations) - max_shown} more)"

        return PropertyResult(
            name="detectability",
            passed=False,
            severity="error",
            message=(
                f"Found {total_instances} undetectable error mechanism instance(s) "
                f"across {len(violations)} distinct location(s) that flip observable(s)."
            ),
            counter_example=counter,
            counter_example_data={
                "mechanisms": [_format_mech(m) for m in violations],
                "instance_count": total_instances,
            },
            hint=(
                "Hypothesis: an observable flip with no detector syndrome often "
                "comes from a fault path after the last stabilizer-measurement "
                "round, or from a data-qubit region whose measurement is not "
                "wrapped in a DETECTOR; inspect the circuit region between the "
                "fault location and the observable's final measurement."
            ),
        )

    return PropertyResult(
        name="detectability",
        passed=True,
        severity="error",
        message="All error mechanisms that flip observables also trigger detectors.",
    )


def check_sensitivity(model: ErrorModel, max_shown: int = _MAX_SHOWN) -> PropertyResult:
    """Verify every declared detector is triggered by at least one error mechanism.

    Metric moved: decoder information / runtime, false confidence (LER-blind)

        A detector that is never triggered by any modelled fault is either wired
        incorrectly or redundant.  It contributes no information to decoding and
        may indicate a missing fault model.

        Limit: a detector whose outcome is constant modulo the reference sample
        (always fires, or never fires) also has no mechanism in the DEM, so this
        predicate cannot distinguish it from a dead detector. That is why the
        finding is a ``warning``, not an ``error``.

        **Shift-invariance.** Not shift-invariant: whether a declared detector is
        touched depends on the absolute IDs each repeat iteration produces. The check
        summarizes each template's detector IDs across iterations as an exact arithmetic
        progression (start, stride, count) and tests every declared detector for
        membership; nested repeats expand their outer iterations
        (``_iter_scope_mechanisms``) so each progression has one axis. Membership is
        exact, so the verdict equals the flattened one.

        Property: ∀d ∈ D, ∃m ∈ mechanisms, d ∈ det(m)
                  equivalently: D ⊆ ⋃_{m} det(m)

        A model with no mechanisms at all is reported as ``skipped``: every
        declared detector is trivially un-triggered, so this predicate cannot
        separate a dead detector from an empty audit. The report layer already
        discloses such a model as vacuous; failing each declared detector here
        would turn a legitimate noiseless artifact (for example an ideal reference
        DEM compiled by clifft or LightStim) into an ``error``-grade report.

        If ``model.expected_detector_ids`` is supplied it is the authoritative
        detector set (plus any detector with coordinates). Stim's inferred range is
        then not used, so gap IDs between sparse labels are not obligations. The
        supplied set must be the complete declared detector set: an incomplete
        set can mask a genuinely dead detector. Without it, Stim's inferred range
        ``0..num_detectors-1`` is checked.
    """
    _require_max_shown(max_shown)
    if not _has_error_mechanisms(model):
        return PropertyResult(
            name="sensitivity",
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                "skipped: the DEM declares no error mechanisms, so no detector "
                "can be shown to be dead; the report discloses the model as "
                "vacuous."
            ),
            counter_example="skipped: no error mechanisms declared; detector liveness cannot be evaluated",
            counter_example_data={"reason": "no_error_mechanisms"},
        )

    intervals: dict[tuple[int, int], list[tuple[int, int]]] = {}
    participating: set[int] = set()
    templates = _iter_repeat_templates(model)
    has_nested_repeats = any(len(template.repeat_axes) > 1 for template in templates)

    if has_nested_repeats:
        # The exact progression summary below is for one repeat axis. Keep the
        # existing expansion path for nested scopes until their multi-axis
        # membership proof is implemented.
        scopes = _iter_scope_mechanisms(model)
        for scope in scopes:
            for detector in scope.mechanism.detectors:
                start = detector + scope.absolute_start
                if scope.count == 1 or scope.detector_stride == 0:
                    participating.add(start)
                    continue
                stride = abs(scope.detector_stride)
                residue = start % stride
                end = start + (scope.count - 1) * scope.detector_stride
                lo, hi = sorted((start, end))
                intervals.setdefault((stride, residue), []).append((lo, hi))
    else:
        for template in templates:
            for detector in template.mechanism.detectors:
                start = detector + template.absolute_start
                if not template.repeat_axes:
                    participating.add(start)
                    continue
                count, detector_stride = template.repeat_axes[0]
                if count == 1 or detector_stride == 0:
                    participating.add(start)
                    continue
                stride = abs(detector_stride)
                residue = start % stride
                end = start + (count - 1) * detector_stride
                lo, hi = sorted((start, end))
                intervals.setdefault((stride, residue), []).append((lo, hi))

    merged: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for key, ranges in intervals.items():
        stride, _ = key
        for lo, hi in sorted(ranges):
            if merged.setdefault(key, []) and lo <= merged[key][-1][1] + stride:
                prev_lo, prev_hi = merged[key][-1]
                merged[key][-1] = (prev_lo, max(prev_hi, hi))
            else:
                merged[key].append((lo, hi))

    indexed_ranges: dict[int, dict[int, tuple[list[int], list[tuple[int, int]]]]] = {}
    for (stride, residue), ranges in merged.items():
        indexed_ranges.setdefault(stride, {})[residue] = (
            [lo for lo, _ in ranges],
            ranges,
        )

    def is_participating(detector: int) -> bool:
        if detector in participating:
            return True
        for stride, residue_ranges in indexed_ranges.items():
            residue = detector % stride
            indexed = residue_ranges.get(residue)
            if indexed is None:
                continue
            starts, ranges = indexed
            position = bisect_right(starts, detector) - 1
            if position >= 0 and ranges[position][1] >= detector:
                return True
        return False

    expected_ids = getattr(model, "expected_detector_ids", None)
    if expected_ids is not None:
        declared_detectors = set(expected_ids) | set(model.detector_coords)
    else:
        declared_detectors = set(model.detectors)

    dead = sorted(d for d in declared_detectors if not is_participating(d))

    if dead:
        counter = "Detector(s) not triggered by any error mechanism: " + ", ".join(
            _det_label(d, model.detector_coords) for d in dead[:max_shown]
        )
        if len(dead) > max_shown:
            counter += f" (and {len(dead) - max_shown} more)"
        return PropertyResult(
            name="sensitivity",
            passed=False,
            severity="warning",
            message=f"{len(dead)} detector(s) are never triggered by any error mechanism.",
            counter_example=counter,
            counter_example_data={"detectors": dead},
            hint=(
                "Hypothesis: a detector no mechanism ever triggers is either "
                "miswired or redundant. Expected shape: at least one mechanism "
                "per stabilizer check per round; look for a missing noise "
                "instruction on the gates feeding this detector, or a DETECTOR "
                "declared on a comparison that never receives a fault. "
                "Limit: a detector with a constant outcome (fires every shot, "
                "or never fires) also has no mechanism in the DEM, so it is "
                "indistinguishable from a dead detector here; check the "
                "reference sample before treating this as a wiring bug."
            ),
        )

    return PropertyResult(
        name="sensitivity",
        passed=True,
        severity="warning",
        message="All detectors are triggered by at least one error mechanism.",
    )


def check_observable_coverage(
    model: ErrorModel, max_shown: int = _MAX_SHOWN
) -> PropertyResult:
    """Verify every declared logical observable is flipped by at least one error mechanism.

    Metric moved: logical error rate p_L (masking), false confidence

        An observable that never appears in any mechanism is either perfectly protected
        (implausible) or the OBSERVABLE_INCLUDE instruction is not linked to any data qubits.
        In both cases the decoder will always predict the trivial correction for that
        observable, masking real logical errors entirely.

        **Shift-invariance.** The observables a mechanism flips are invariant under the
        detector-ID shift (observable IDs are never shifted), so every iteration of a
        repeat with count >= 1 contributes the same observables, and count-0 repeats
        contribute none and are skipped. The union over templates
        (``_iter_repeat_templates``) therefore equals the union over the flattened
        model, and the check reads templates only.

        Property: ∀ℓ ∈ O, ∃m ∈ mechanisms, ℓ ∈ obs(m)
                  equivalently: O ⊆ ⋃_{m} obs(m)

        A model with no mechanisms at all is reported as ``skipped`` rather than as
        one ``error`` per declared observable. Noiseless compiles keep their
        observables declared (clifft's ideal reference, LightStim's sequential
        compile), and the report layer already discloses the model as vacuous;
        failing every observable would make a correct control artifact exit 1.

        **Declared-observable inference semantics.** Stim DEM files do
        not carry an explicit ``observable`` declaration instruction;
        ``from_stim_dem`` infers ``observables = set(range(dem.num_observables))``
        from the highest referenced observable index plus one. Consequently,
        dropping all mechanisms for a lower-index observable (e.g. ``L0`` when
        ``L1`` remains) is caught automatically, whereas dropping all references
        to the highest-index (or sole) observable shrinks ``dem.num_observables``
        and is undetectable from bare DEM text alone.

        When ``model.expected_observables`` is declared (e.g. via
        ``--context expected_observables=N``), the declared set is the union of the
        DEM's own observables and ``range(N)``: a dropped last-referencer that made
        ``stim`` report zero observables is still caught. An undeclared count leaves
        behavior unchanged.
    """
    _require_max_shown(max_shown)
    if not _has_error_mechanisms(model):
        return PropertyResult(
            name="observable_coverage",
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                "skipped: the DEM declares no error mechanisms, so no observable "
                "can be shown to be uncovered; the report discloses the model as "
                "vacuous."
            ),
            counter_example="skipped: no error mechanisms declared; observable coverage cannot be evaluated",
            counter_example_data={"reason": "no_error_mechanisms"},
        )

    covered = {
        observable
        for template in _iter_repeat_templates(model)
        for observable in template.mechanism.observables
    }

    expected = getattr(model, "expected_observables", None)
    if expected is None:
        declared = set(model.observables)
    elif expected > _MAX_EXPECTED_OBSERVABLES:
        return PropertyResult(
            name="observable_coverage",
            passed=False,
            severity="warning",
            status="inconclusive",
            message=(
                f"inconclusive: declared expected_observables={expected} exceeds "
                f"the budget of {_MAX_EXPECTED_OBSERVABLES}; materialising the "
                f"full declared set would be a hang risk."
            ),
            counter_example=(
                f"expected_observables={expected} exceeds budget "
                f"{_MAX_EXPECTED_OBSERVABLES}."
            ),
            counter_example_data={
                "expected_observables": expected,
                "budget": _MAX_EXPECTED_OBSERVABLES,
            },
        )
    else:
        # Union with the observables already declared in the DEM text so that a
        # declared count can only add obligations, never hide an observable that
        # the DEM itself references (soundness: no false pass from a low count).
        declared = set(model.observables) | set(range(expected))

    uncovered = sorted(declared - covered)

    if uncovered:
        counter = "Observable(s) not flipped by any error mechanism: " + ", ".join(
            f"L{o}" for o in uncovered[:max_shown]
        )
        if len(uncovered) > max_shown:
            counter += f" (and {len(uncovered) - max_shown} more)"
        return PropertyResult(
            name="observable_coverage",
            passed=False,
            severity="error",
            message=(
                f"{len(uncovered)} logical observable(s) are never flipped by any "
                f"error mechanism. The decoder will always predict the correct logical "
                f"outcome for these observables, masking real logical errors entirely."
            ),
            counter_example=counter,
            counter_example_data={"observables": uncovered},
        )

    return PropertyResult(
        name="observable_coverage",
        passed=True,
        severity="error",
        message="All declared observables are flipped by at least one error mechanism.",
    )


def _prob_label(p: float) -> tuple[str, str]:
    """Return (summary_tag, counter_example_hint) for an out-of-range probability."""
    if math.isnan(p):
        return "p = NaN", "NaN probability"
    if not math.isfinite(p):
        return "p = ±inf", "infinite probability"
    if p < 0.0:
        return "p < 0", "negative probability"
    if p == 0.0:
        return "p = 0", "zero probability"
    return "p > 0.5", "use complementary probability (p → 1−p)"


# Tags that represent unphysical probabilities; p > 0.5 is merely anomalous.
_UNPHYSICAL_TAGS = {"p = NaN", "p = ±inf", "p < 0", "p = 0"}


def check_probability_bounds(
    model: ErrorModel, max_shown: int = _MAX_SHOWN
) -> PropertyResult:
    """Verify every error mechanism has a finite, strictly positive probability.

    Metric moved: calibration error, logical error rate p_L

        Probabilities above 0.5 are not flagged here; they are handled by the
        separate warning-only check ``high_probability_mechanisms``.

        p = 0 is a no-op that should be pruned from the DEM.
        p < 0, p = NaN or p = ±inf indicates a genuine error upstream. On compiler
        output the culprit is the compiler; on syndrome-learned DEMs these values
        are documented estimator outputs (partial hyperedge subtraction, negative
        moment radicands, vanishing denominators — Takou & Brown,
        arXiv:2510.23797, Eqs. 1, 2, 4), so on such input the finding names an
        estimator bug instead.

        p > 0.5 is anomalous: for a physical single-fault channel the lower-probability
        branch should be used instead (p → 1−p), though valid use-cases such as
        conditioned or adversarial models may legitimately exceed 0.5. The attenuation
        formalism gives a second reason to flag it: a = −ln(1−2p) is undefined at
        p ≥ 0.5, so such a mechanism falls outside the estimable model class of
        Blume-Kohout & Young (arXiv:2504.14643).

        Severity: "error" — every remaining violation is unphysical (NaN, ±inf, ≤ 0).
        Probabilities with 0.5 < p ≤ 1 are not flagged here; they belong to the
        warning-only check ``high_probability_mechanisms``.

        **Shift-invariance.** The predicate reads only the mechanism probability, which
        a repeat never changes, so the check evaluates one template per mechanism
        position (``_iter_repeat_templates``) and reports shifted witnesses with the
        instance count.

        Property: ∀m ∈ mechanisms, 0 < p(m) (finite); p > 0.5 is a separate check.
    """
    _require_max_shown(max_shown)
    violating_templates = [
        template
        for template in _iter_repeat_templates(model)
        if math.isnan(template.mechanism.probability)
        or math.isinf(template.mechanism.probability)
        or template.mechanism.probability <= 0.0
    ]
    if violating_templates:
        violations = [
            template.mechanism.shifted(template.absolute_start)
            for template in violating_templates
        ]
        lines: list[str] = []
        tag_counts: Counter[str] = Counter()
        for template, mech in zip(violating_templates, violations):
            p = mech.probability
            tag, hint = _prob_label(p)
            tag_counts[tag] += _template_multiplicity(template)
            if len(lines) < max_shown:
                target_parts = [f"D{d}" for d in sorted(mech.detectors)] + [
                    f"L{o}" for o in sorted(mech.observables)
                ]
                targets = (" " + " ".join(target_parts)) if target_parts else ""
                lines.append(f"error({p}){targets} — {hint}")
        counter = "; ".join(lines)
        if len(violations) > max_shown:
            counter += f" (and {len(violations) - max_shown} more)"
        total_instances = sum(tag_counts.values())
        parts = [f"{n} with {tag}" for tag, n in tag_counts.items()]

        return PropertyResult(
            name="probability_bounds",
            passed=False,
            severity="error",
            message=(
                f"Found {total_instances} error mechanism instance(s) across "
                f"{len(violations)} distinct location(s) with out-of-range "
                f"probability ({', '.join(parts)})."
            ),
            counter_example=counter,
            counter_example_data={
                "mechanisms": [_format_mech(m) for m in violations],
                "instance_count": total_instances,
            },
        )

    return PropertyResult(
        name="probability_bounds",
        passed=True,
        severity="error",
        message="All error mechanism probabilities are finite and strictly positive.",
    )


def check_duplicates(
    model: ErrorModel,
    max_shown: int = _MAX_SHOWN,
    flag_mixed_decompositions: bool = False,
) -> PropertyResult:
    """Flag error mechanisms that share the same (detectors, observables) signature.

    Metric moved: logical error rate p_L (inflated likelihood), decoder runtime

        The property checked is signature injectivity. On multi-round circuit-level
        DEMs this property is routinely violated by *correct* DEMs: distinct
        physical fault locations legitimately share a detector signature.
        Declare ``context={"dem_assembly": "concatenated" | "monolithic"}`` to select the
        message matching what is known about the DEM's origin.

        When entries represent the same fault path, their probabilities should be
        XOR-folded rather than treated as independent entries; the XOR-fold is
        also the correct decoder-facing quantity for a shared signature.

        Caveat: the XOR-fold assumes the entries are independent faults. If one
        coherent fault was split into entries that co-occur in reality (the
        model-class split), the correct fused rate is sin²(θ₁+θ₂) for single-axis
        rotations — about twice the XOR-fold at small angles (Takou & Brown,
        arXiv:2510.23797 §III.1). The reported p_eff is then a lower bound.


        Note on fused probabilities: the XOR-fold of probabilities that are all
        ≤ 0.5 never exceeds 0.5 (f(p,q) = p+q−2pq is maximized at (0.5, 0.5) =
        0.5, preserved under further folds by induction). A duplicate group whose
        fold exceeds 0.5 therefore always contains a probability above 0.5,
        which `probability_bounds` already flags as anomalous — no separate
        severity gate is needed here.

        Note on decomposed mechanisms: for ``^``-separated error instructions the
        signature compared here is the union over decomposition components (the
        decoder-facing view), not the raw XOR-folded target list, so that distinct
        decompositions do not collide with unrelated mechanisms.

        Augmentation-produced DEMs (arXiv:2611.06605) legitimately emit one
        instruction per decomposition of the same hyperedge: same merged signature,
        different component splits. Such all-decomposed mixed groups are treated as
        intentional multi-decomposition and do not fail this check; mixed groups
        involving an undecomposed mechanism keep the legacy "distinct fault paths"
        finding. Pass ``flag_mixed_decompositions=True`` to also fail groups whose
        members are all decomposed (useful for auditing augmentation output).
        **Shift-invariance.** Not shift-invariant: mechanisms from different repeat
        iterations, or from a repeat body and the surrounding scope, can share a
        signature only once the detector-ID shift is applied, so templates alone cannot
        decide injectivity. The check is cross-scope: ``_cross_scope_reduction`` uses an
        exact symbolic reduction when shifted iterations provably cannot collide (zero
        stride, or every overlapping iteration difference checked), and otherwise falls
        back to the exact flattened stream.

        Property: ∀m, m' ∈ mechanisms, m ≠ m' → (det(m), obs(m)) ≠ (det(m'), obs(m'))
                  i.e., the signature map m ↦ (det(m), obs(m)) is injective.
    """
    _require_max_shown(max_shown)
    repeated = [
        mechanism
        for mechanism in _iter_declared_mechanisms(model.error_mechanisms)
        if mechanism.repeated_targets
    ]
    reduction = _cross_scope_reduction(model)
    duplicates = {
        signature: (state[0], state[1], state[2])
        for signature, state in reduction.signature_states.items()
        if state[0] > 1 and state[2] is not None
    }
    if not duplicates:
        if repeated:
            return _repeated_target_failure(repeated, max_shown)
        return PropertyResult(
            name="duplicates",
            passed=True,
            severity="warning",
            message="No duplicate mechanism signatures found.",
        )
    decomps = _decompositions_per_signature(model)
    # Injectivity is violated if two distinct mechanisms share the same signature.
    # One line per duplicate group; coordinates are kept in counter_example_data.
    lines = []
    groups: list[dict[str, Any]] = []
    mixed_groups = 0
    skipped_all_decomposed = 0
    failing_duplicates: dict[tuple, list[float]] = {}
    for (dets, obs), (dup_count, p_fused, probs) in duplicates.items():
        full_targets = [f"D{d}" for d in sorted(dets)] + [f"L{o}" for o in sorted(obs)]
        coords = {
            _det_label(d, model.detector_coords)
            for d in sorted(dets)
            if d in model.detector_coords
        }
        structures = sorted(decomps.get((dets, obs), {("plain",)}))
        is_mixed = len(structures) > 1
        # Intentional multi-decomposition (arXiv:2611.06605): when *all*
        # contributing mechanisms are themselves decomposed and differ only in
        # their component split, the group is multiple decompositions of one
        # hyperedge, not a signature collision. Such groups are informational
        # only and do not fail the check. A mixed group that involves a plain
        # (undecomposed) mechanism keeps the legacy "distinct fault paths"
        # finding.
        all_decomposed = (
            is_mixed
            and all(
                (isinstance(s, tuple) and len(s) > 0 and s[0] == "decomposed")
                for s in structures
            )
            and len(structures) == dup_count
        )
        if is_mixed and not all_decomposed:
            mixed_groups += 1
        if all_decomposed and not flag_mixed_decompositions:
            skipped_all_decomposed += 1
            continue
        failing_duplicates[(dets, obs)] = probs
        groups.append(
            {
                "signature": full_targets or ["(no detectors)"],
                "detector_coordinates": sorted(coords),
                "probabilities": list(probs),
                "p_fused": p_fused,
                "decompositions": structures,
            }
        )
        if len(lines) < max_shown:
            shown = full_targets[:3]
            if len(full_targets) > 3:
                shown = [
                    *shown,
                    f"...(+{len(full_targets) - len(shown)} more)",
                ]
            sig = " ".join(shown) or "(no detectors)"
            if len(probs) > max_shown:
                prob_list = (
                    ", ".join(f"{p:.6g}" for p in probs[:max_shown])
                    + f", ... (+{len(probs) - max_shown} more)"
                )
            else:
                prob_list = ", ".join(f"{p:.6g}" for p in probs)
            mixed_tag = " [mixed decomposition]" if is_mixed else ""
            lines.append(
                f"signature {sig}{mixed_tag}: p = {{{prob_list}}} -> p_eff = {p_fused:.6g}"
            )
    if not groups:
        if repeated:
            return _repeated_target_failure(repeated, max_shown, skipped_all_decomposed)
        message = "No duplicate mechanism signatures found."
        if skipped_all_decomposed:
            message += (
                f" ({skipped_all_decomposed * reduction.multiplicity} "
                f"all-decomposed group(s) treated as "
                f"intentional multi-decomposition; pass "
                f"flag_mixed_decompositions=True to fail them.)"
            )
        return PropertyResult(
            name="duplicates",
            passed=True,
            severity="warning",
            message=message,
        )
    counter = "\n".join(lines[:max_shown])
    if len(failing_duplicates) > max_shown:
        counter += f"\n(and {len(failing_duplicates) - max_shown} more)"
    if repeated:
        repeated_lines = [
            f"error({mech.probability}) repeats {' '.join(mech.repeated_targets)}"
            for mech in repeated[:max_shown]
        ]
        if len(repeated) > max_shown:
            repeated_lines.append(f"(and {len(repeated) - max_shown} more)")
        counter += "\n" + "\n".join(repeated_lines)
    all_dup_mechs: list[str] = []
    for (dets, obs), probs in failing_duplicates.items():
        tgt = " ".join([f"D{d}" for d in sorted(dets)] + [f"L{o}" for o in sorted(obs)])
        tgt_str = f" {tgt}" if tgt else ""
        for p in probs:
            all_dup_mechs.append(f"error({p}){tgt_str}")
    total_duplicate_signatures = len(failing_duplicates) * reduction.multiplicity
    mixed_clause = ""
    if mixed_groups:
        mixed_clause = (
            f" {mixed_groups} of {len(failing_duplicates)} group(s) are mixed "
            f"(mechanisms with different decomposition structures share only "
            f"the merged signature — distinct fault paths, not true duplicates)."
        )
    skipped_clause = ""
    if skipped_all_decomposed:
        skipped_clause = (
            f" {skipped_all_decomposed} all-decomposed group(s) were treated as "
            f"intentional multi-decomposition and do not fail by default; pass "
            f"flag_mixed_decompositions=True to audit them."
        )
    repeat_clause = ""
    if repeated:
        repeat_clause = (
            f" Additionally, {len(repeated)} mechanism(s) repeat a target "
            f"inside one instruction; the parity fold cancels the repetition, "
            f"but not every DEM reader agrees on that reading."
        )
    result = PropertyResult(
        name="duplicates",
        passed=False,
        severity="warning",
        message=(
            f"Found {total_duplicate_signatures} duplicate mechanism signature(s) "
            f"across {len(failing_duplicates) * reduction.multiplicity} distinct location(s). Distinct fault "
            f"paths can legitimately share a (detector, observable) signature "
            f"on multi-round circuit-level DEMs (signature collision); if this "
            f"DEM was assembled by concatenating sub-circuit DEMs, the same "
            f"fault path may instead be double-counted. The decoder-facing "
            f"probability for a shared signature is the XOR-folded value "
            f"p_eff = p1*(1-p2) + p2*(1-p1) (iterated for 3+), shown per "
            f"group in the counter-example."
            + mixed_clause
            + skipped_clause
            + repeat_clause
        ),
        counter_example=counter,
        counter_example_data={
            "mechanisms": all_dup_mechs,
            "signature_count": total_duplicate_signatures,
            "location_count": len(failing_duplicates) * reduction.multiplicity,
            "mixed_group_count": mixed_groups,
            "skipped_all_decomposed_count": skipped_all_decomposed
            * reduction.multiplicity,
            "scope_note": (
                "All-decomposed groups (augmentation pattern) are treated as "
                "intentional multi-decomposition and do not fail unless "
                "flag_mixed_decompositions=True; such groups may launder a "
                "genuine cross-instance duplicate."
            ),
            "repeated_target_mechanisms": [
                f"error({mech.probability}) repeats "
                f"{' '.join(mech.repeated_targets)}"
                for mech in repeated
            ],
            "groups": groups,
        },
        hint=(
            "Hypothesis: mechanisms sharing a full signature in the same "
            "spatial boundary region suggest sub-circuit DEMs concatenated "
            "without XOR-merging; the correct probability is the XOR-fused "
            "value shown in the counter-example. On decompose_errors=True "
            "output, an undecomposed and a ^-decomposed instruction can also "
            "legitimately share a merged signature; groups marked "
            "'[mixed decomposition]' are distinct fault paths that collide "
            "only at the merged-signature granularity and are not true "
            "duplicates."
        ),
    )
    return result


_DUPLICATES_CLAIMS: dict[str | None, str] = {
    "monolithic": (
        "Signature collision on a monolithic DEM: expected on multi-round "
        "circuit-level DEMs and usually benign."
    ),
    "concatenated": (
        "The same fault path appears more than once in the DEM, which "
        "typically happens when sub-circuit DEMs are concatenated without "
        "merging coincident mechanisms."
    ),
}


def apply_duplicates_dem_assembly(
    result: PropertyResult, dem_assembly: bool | str | None
) -> None:
    """Rewrite a failed `duplicates` verdict per the dem_assembly context gate.

    For ``concatenated`` the message selects the double-counting claim and the
    XOR-fold instruction; the hint from ``check_duplicates`` (concatenation
    hypothesis) already matches and is left unchanged. For ``monolithic`` the
    message states the benign signature-collision claim *without* the XOR-fold
    imperative, and the hint is rewritten to a consistent monolithic
    hypothesis — the default hint would otherwise still assert concatenation
    next to a "usually benign" message.

    No-op for passing results, non-verdicts, or undeclared/unknown values.
    """
    if dem_assembly not in _DUPLICATES_CLAIMS or result.passed:
        return
    if result.name != "duplicates" or result.status != "verdict":
        return
    data = result.counter_example_data or {}
    total = data.get("signature_count")
    locations = data.get("location_count")
    if total is None or locations is None:
        return
    result.message = (
        f"Found {total} duplicate mechanism signature(s) across "
        f"{locations} distinct location(s). {_DUPLICATES_CLAIMS[dem_assembly]} "
    )
    if dem_assembly == "monolithic":
        result.hint = (
            "Hypothesis: distinct fault paths legitimately share this "
            "signature on a declared monolithic DEM; confirm no assembly "
            "step duplicated a mechanism, then treat this finding as "
            "informational."
        )
    else:
        result.message += (
            f"Duplicate probabilities should be XOR-folded as "
            f"p_eff = p1*(1-p2) + p2*(1-p1) (iterated for 3+), not left as "
            f"separate entries."
        )


def check_correctability(
    model: ErrorModel, max_shown: int = _MAX_SHOWN
) -> PropertyResult:
    """Verify that every detector syndrome maps to at most one observable set.

    Metric moved: uncorrectable-error probability, logical error rate p_L

        A decoder that receives a syndrome must infer a unique logical correction.
        If two mechanisms produce the same syndrome yet flip *different* sets of
        observables, any decoder may be forced to guess between them. This is a
        warning because valid degenerate codes and decomposed DEMs can legitimately
        contain such mappings.

        **Shift-invariance.** Not shift-invariant: two mechanisms from different repeat
        iterations can present the same decoder-facing syndrome with different
        observable sets only after the detector-ID shift is applied, so templates alone
        cannot find conflicts. The check is cross-scope: ``_cross_scope_reduction`` uses
        an exact symbolic reduction when shifted iterations provably cannot collide, and
        otherwise falls back to the exact flattened stream; witnesses are recovered with
        their repeat-iteration path (``_origin_mechanisms``).

        Property: ∀m, m' ∈ mechanisms, det(m) = det(m') → obs(m) = obs(m')
                  equivalently: the map det(m) ↦ obs(m) is well-defined (functional)
                  on the image of the syndrome map.

        Relationship to check_duplicates: mechanisms that share a full
        (detectors, observables) signature — i.e. duplicates — contribute only one
        observable set to a syndrome and are therefore not flagged here. Use
        check_duplicates to detect them.

        Scope: this check examines each mechanism independently. It does not detect
        cases where two mechanisms, when they co-occur, produce a combined syndrome
        that maps to conflicting observable corrections — that is the code distance
        problem and is in general NP-hard to verify.

        Scope: this check establishes that the syndrome-to-observable map is functional
        over the mechanisms listed in the DEM. It does not establish that those
        mechanisms span the physical process. If a single physical fault has been split
        into independent DEM entries that in reality co-occur, the conflict it creates
        is absent from the DEM and from this check.

        Note on decomposed mechanisms: syndromes are compared using the union over
        ``^``-decomposition components (the decoder-facing view), not the raw
        XOR-folded target list, matching how sinter/pymatching consume components.
    """
    _require_max_shown(max_shown)

    def _format_witness_mechanism(mech):
        if mech.decomposition_hints:
            components = " ^ ".join(
                " ".join(
                    [f"D{d}" for d in sorted(cdets)] + [f"L{o}" for o in sorted(cobs)]
                )
                for cdets, cobs in mech.decomposition_hints
            )
            return f"error({mech.probability}) {components}"
        return _format_mech(mech)

    reduction = _cross_scope_reduction(model)
    conflicts = reduction.conflicts
    # A conflict occurs when a syndrome (detector set) maps to more than one distinct observable set,
    # i.e. there exist at least two mechanisms m and m' such that det(m) = det(m') but obs(m) ≠ obs(m').
    if conflicts:
        shown_conflicts = list(conflicts.items())[:max_shown]
        signatures = {
            (dets, obs) for dets, obs_set in shown_conflicts for obs in obs_set
        }
        origins = _origin_mechanisms(model, signatures)
        lines = []
        for dets, obs_set in shown_conflicts:
            det_str = (
                " ".join(_det_label(d, model.detector_coords) for d in sorted(dets))
                if dets
                else "(no detectors)"
            )

            obs_variants = ", ".join(
                "{" + " ".join(f"L{o}" for o in sorted(obs)) + "}"
                for obs in sorted(obs_set, key=lambda s: sorted(s))
            )
            witness_text = ", ".join(
                f"{_format_witness_mechanism(mech)} (iteration {path or (0,)})"
                for obs in sorted(obs_set, key=lambda s: sorted(s))
                for mech, path in origins.get((dets, obs), [])
            )
            lines.append(
                f"syndrome {{{det_str}}} maps to observable sets {obs_variants}"
                + (f"; witnesses: {witness_text}" if witness_text else "")
            )
        counter = "; ".join(lines)
        if len(conflicts) > max_shown:
            counter += f" (and {len(conflicts) - max_shown} more)"
        decomps = _decompositions_per_signature(model)
        mixed_conflicts = 0
        for dets, obs_set in conflicts.items():
            structures: set[tuple] = set()
            for obs in obs_set:
                structures.update(decomps.get((dets, obs), {("plain",)}))
            if len(structures) > 1:
                mixed_conflicts += 1
        conflicts_list = []
        for dets, obs_set in shown_conflicts:
            witnesses = [
                {
                    "mechanism": _format_witness_mechanism(mech),
                    "iteration": list(path),
                }
                for obs in sorted(obs_set, key=lambda s: sorted(s))
                for mech, path in origins.get((dets, obs), [])
            ]
            structures = set()
            for obs in obs_set:
                structures.update(decomps.get((dets, obs), {("plain",)}))
            is_mixed = len(structures) > 1
            conflicts_list.append(
                {
                    "syndrome": sorted(dets),
                    "observable_sets": [
                        sorted(obs) for obs in sorted(obs_set, key=lambda s: sorted(s))
                    ],
                    "witnesses": witnesses,
                    "mixed_decomposition": is_mixed,
                }
            )
        total_conflicts = len(conflicts) * reduction.multiplicity
        return PropertyResult(
            name="correctability",
            passed=False,
            severity="warning",
            message=(
                f"Found {total_conflicts} syndrome(s) across {len(conflicts)} "
                f"distinct location(s) that map to more than one distinct "
                f"observable set. The decoder cannot determine which logical observable "
                f"was flipped from the measurement outcome alone."
            ),
            counter_example=counter,
            counter_example_data={
                "conflicts": conflicts_list,
                "total_conflicts": total_conflicts,
                "mixed_conflict_count": mixed_conflicts * reduction.multiplicity,
                "witnesses_truncated": len(conflicts) > max_shown,
            },
            hint=(
                "Hypothesis: spatially distant conflicting mechanisms suggest "
                "genuine code-distance collapse; co-located ones suggest a "
                "degenerate code family or a decompose_errors=True artefact. "
                "Compare the conflicting witnesses' detector coordinates (from "
                "counter_example_data) before treating this as a code bug."
            ),
        )

    return PropertyResult(
        name="correctability",
        passed=True,
        severity="warning",
        message="Every syndrome maps to at most one distinct set of logical observables.",
    )


def check_null_mechanism(
    model: ErrorModel, max_shown: int = _MAX_SHOWN
) -> PropertyResult:
    """Flag error mechanisms that trigger no detector and flip no observable.

    Metric moved: none (provable no-op; runtime negligible)

        Such a mechanism is a provable no-op: it contributes nothing to the
        syndrome ``sigma = H * e`` and nothing to the observable flip
        ``ell = L * e`` for any error vector ``e``, so no decoder can observe it and
        no correction can depend on it. Stim's circuit-to-DEM generator never emits
        one, but stim's parser and ``.flattened()`` preserve a hand-written
        targetless ``error(p)``, and such a line passes every production check
        silently.

        **Severity boundary (binding).** The predicate is *empty support on both
        sides*, never even detector weight. A mechanism flipping detectors
        ``{d1, d2}`` does flip two syndrome bits; the claim that even detector
        support "has no effect" is a statement about a decoder family's pairing
        behaviour, not a property of the DEM. ``warning`` rather than ``error``
        because a hand-written DEM may carry an intentional no-op line.

        **Shift-invariance (why the check is template-local).** The predicate reads
        only whether a mechanism's detector and observable support are *empty*, and
        both are invariant under the detector-ID shift a repeat applies: shifting an
        empty detector set keeps it empty, and observable IDs are never shifted.
        Repetition therefore cannot create a violation that the template does not
        already carry, so the check evaluates one template per mechanism position
        and reports the instance count separately instead of expanding the repeat
        body. This is the same argument that licenses ``detectability``'s
        template-local path.

        Property: no mechanism m satisfies det(m) = ∅ and obs(m) = ∅
    """
    _require_max_shown(max_shown)
    violating_templates = [
        template
        for template in _iter_repeat_templates(model)
        if not template.mechanism.detectors and not template.mechanism.observables
    ]

    if violating_templates:
        violations = [
            template.mechanism.shifted(template.absolute_start)
            for template in violating_templates
        ]
        total_instances = sum(
            _template_multiplicity(template) for template in violating_templates
        )
        lines = []
        for mech in violations[:max_shown]:
            line = _format_mech(mech)
            if mech.repeated_targets:
                line += " — folded from repeated targets: " + " ".join(
                    mech.repeated_targets
                )
            lines.append(line)
        counter = "; ".join(lines)
        if len(violations) > max_shown:
            counter += f" (and {len(violations) - max_shown} more)"
        folded_locations = sum(1 for mech in violations if mech.repeated_targets)
        folded_note = (
            f" ({folded_locations} location(s) collapsed to empty from repeated "
            "target labels; see duplicates)"
            if folded_locations
            else ""
        )
        return PropertyResult(
            name="null_mechanism",
            passed=False,
            severity="warning",
            message=(
                f"Found {total_instances} null error mechanism instance(s) across "
                f"{len(violations)} distinct location(s) that trigger no detector "
                f"and flip no observable{folded_note}. These are provable no-ops: "
                "they cannot appear in any syndrome or observable flip, so no "
                "decoder can observe them."
            ),
            counter_example=counter,
            counter_example_data={
                "mechanisms": [_format_mech(mech) for mech in violations],
                "repeated_targets": [
                    list(mech.repeated_targets) for mech in violations
                ],
                "instance_count": total_instances,
            },
        )

    return PropertyResult(
        name="null_mechanism",
        passed=True,
        severity="warning",
        message="No mechanism has empty detector and observable support.",
    )


def _add_edge(graph, left, right) -> None:
    """Add an undirected unweighted edge to an adjacency-set graph."""
    graph.setdefault(left, set()).add(right)
    graph.setdefault(right, set()).add(left)


def _connected_components(graph) -> list[set]:
    """Return connected components using iterative depth-first search."""
    components = []
    unseen = set(graph)
    while unseen:
        start = unseen.pop()
        component = {start}
        stack = [start]
        while stack:
            node = stack.pop()
            for neighbour in graph[node]:
                if neighbour in unseen:
                    unseen.remove(neighbour)
                    component.add(neighbour)
                    stack.append(neighbour)
        components.append(component)
    return components


def _shortest_weighted_path(graph, start, goal) -> tuple[float, list] | None:
    """Return (length, node_path) of the shortest weighted path, or None.

    Dijkstra with predecessor tracking. The returned path is the node sequence
    from ``start`` to ``goal``; callers map consecutive node pairs back to the
    mechanisms that produced the edges.
    """
    distances = {start: 0.0}
    previous: dict = {}
    sequence = itertools.count()
    queue = [(0.0, next(sequence), start)]
    while queue:
        distance, _, node = heapq.heappop(queue)
        if distance != distances.get(node):
            continue
        if node == goal:
            path = [goal]
            while path[-1] != start:
                path.append(previous[path[-1]])
            path.reverse()
            return distance, path
        for neighbour, weight in graph.get(node, {}).items():
            candidate = distance + weight
            if candidate < distances.get(neighbour, float("inf")):
                distances[neighbour] = candidate
                previous[neighbour] = node
                heapq.heappush(queue, (candidate, next(sequence), neighbour))
    return None


def _add_weighted_edge(graph, left, right, weight: float) -> None:
    """Add an undirected weighted edge, matching NetworkX Graph semantics."""
    graph.setdefault(left, {})[right] = weight
    graph.setdefault(right, {})[left] = weight


def _bounded_path_length(graph, start, goal, bound: float) -> float | None:
    """Return the shortest ``start``-to-``goal`` length if it is at most ``bound``."""
    distances = {start: 0.0}
    sequence = itertools.count()
    queue = [(0.0, next(sequence), start)]
    while queue:
        distance, _, node = heapq.heappop(queue)
        if distance > bound:
            return None
        if distance != distances.get(node):
            continue
        if node == goal:
            return distance
        for neighbour, weight in graph.get(node, {}).items():
            candidate = distance + weight
            if candidate <= bound and candidate < distances.get(neighbour, math.inf):
                distances[neighbour] = candidate
                heapq.heappush(queue, (candidate, next(sequence), neighbour))
    return None


def _shortest_odd_cycle(graph, detectors, limit: float | None) -> float | None:
    """Return the shortest boundary-free logical cycle length, if below ``limit``.

    A cycle is the shortest ``(d, 0)``-to-``(d, 1)`` path over detectors ``d``.
    Searches run in rounds with a doubling cutoff, so short logicals cost only a
    small ball around each detector; the first round that finds a cycle holds the
    exact minimum because every shorter cycle was already excluded.
    """
    cap = float(len(graph))
    if limit is not None:
        cap = min(cap, limit)
    cutoff = 2.0
    while True:
        bound = min(cutoff, cap)
        best: float | None = None
        for d in detectors:
            length = _bounded_path_length(graph, (d, 0), (d, 1), bound)
            if length is not None and (best is None or length < best):
                best = length
        if best is not None:
            return best
        if bound >= cap:
            return None
        cutoff *= 2


def _observable_distances(
    model: ErrorModel, flat: list[ErrorMechanism] | None = None
) -> dict[int, int | None]:
    r"""Return {obs: distance_lower_bound} for every declared observable.

    Algorithm — doubled-graph BFS (parity trick):
        For observable L, the code distance is the minimum weight set of errors
        whose syndromes cancel (form a logical operator). This equals the
        shortest path in a "doubled" Tanner graph where each detector node d
        is split into two copies (d, 0) and (d, 1) representing the two parities
        of that syndrome node w.r.t. L. An error mechanism that flips L connects
        opposite-parity copies of its detector nodes; one that does not flips L
        connects same-parity copies. The boundary injects (boundary, 0)→(boundary, 1).
        A path from (boundary, 0) to (boundary, 1) of length k corresponds to a
        weight-k logical operator, so BFS gives the distance.

    Exact for graphable DEMs (weight ≤ 2). For hyperedges (weight > 2), uses
    star expansion (an auxiliary hub node added per mechanism), giving a
    lower bound rounded to the nearest integer fault count.

    Returns 0 for observables with a completeness violation (0-detector mechanism
    that flips the observable). Returns None if the observable is unreachable
    in the doubled graph (observable_coverage will catch this separately).
    """
    _BOUNDARY = "__boundary__"

    # Collect unique (detectors, observables) signatures once (avoiding k+1
    # redundant flatten passes on multi-observable DEMs and collapsing zero-
    # stride repeats). Unweighted shortest paths depend only on distinct
    # (detectors, observables) pairs; isolated detectors have degree 0 and
    # cannot lie on any boundary-to-boundary path.
    mechanisms = (
        list(flat) if flat is not None else list(_repeat_local_mechanisms(model))
    )
    zero_det_obs: set[int] = set()
    neutral_sigs: list[tuple[int, tuple[int, ...]]] = []
    obs_sigs: list[tuple[int, tuple[int, ...], frozenset[int]]] = []
    seen_sigs: set[tuple[frozenset[int], frozenset[int]]] = set()
    flipped_obs: set[int] = set()
    sig_idx = 0
    for mech in mechanisms:
        if len(mech.detectors) == 0:
            if mech.observables:
                zero_det_obs.update(mech.observables)
            continue
        sig = (mech.detectors, mech.observables)
        if sig not in seen_sigs:
            seen_sigs.add(sig)
            sorted_dets = tuple(sorted(mech.detectors))
            if mech.observables:
                obs_sigs.append((sig_idx, sorted_dets, mech.observables))
                flipped_obs.update(mech.observables)
            else:
                neutral_sigs.append((sig_idx, sorted_dets))
            sig_idx += 1

    def _insert_sig(
        graph: dict[object, dict[object, float]],
        idx: int,
        dets: tuple[int, ...],
        flips: bool,
    ) -> None:
        if len(dets) == 1:
            a = dets[0]
            p0, p1 = (0, 1) if flips else (0, 0)
            _add_weighted_edge(graph, (a, p0), (_BOUNDARY, p1), 1.0)
            p0, p1 = (1, 0) if flips else (1, 1)
            _add_weighted_edge(graph, (a, p0), (_BOUNDARY, p1), 1.0)
        elif len(dets) == 2:
            a, b = dets[0], dets[1]
            p_b0 = 1 if flips else 0
            _add_weighted_edge(graph, (a, 0), (b, p_b0), 1.0)
            _add_weighted_edge(graph, (a, 1), (b, 1 - p_b0), 1.0)
        else:
            # Hyperedge: star expansion through a virtual hub (negative int
            # avoids string formatting and cannot collide with detector IDs >= 0).
            hub = -1 - idx
            center0 = (hub, 0)
            center1 = (hub, 1)
            graph.setdefault(center0, {})
            graph.setdefault(center1, {})
            for d in dets:
                _add_weighted_edge(graph, (d, 0), center0, 0.5)
                _add_weighted_edge(graph, (d, 1), center1, 0.5)
            if flips:
                _add_weighted_edge(graph, (_BOUNDARY, 0), center1, 0.5)
                _add_weighted_edge(graph, (_BOUNDARY, 1), center0, 0.5)
            else:
                _add_weighted_edge(graph, (_BOUNDARY, 0), center0, 0.5)
                _add_weighted_edge(graph, (_BOUNDARY, 1), center1, 0.5)

    # Prebuild the observable-neutral subgraph once; mechanisms that flip no
    # observables contribute identical parity-preserving edges for every obs.
    neutral_g: dict[object, dict[object, float]] = {
        (_BOUNDARY, 0): {},
        (_BOUNDARY, 1): {},
    }
    for idx, dets in neutral_sigs:
        _insert_sig(neutral_g, idx, dets, False)

    distances: dict[int, int | None] = {}
    for obs in sorted(model.observables):
        if obs in zero_det_obs:
            distances[obs] = 0
            continue
        if obs not in flipped_obs:
            # No parity-flipping edge exists for obs, so (_BOUNDARY, 0) and
            # (_BOUNDARY, 1) are provably disconnected.
            distances[obs] = None
            continue

        g = {node: dict(nbrs) for node, nbrs in neutral_g.items()}
        for idx, dets, obs_set in obs_sigs:
            _insert_sig(g, idx, dets, obs in obs_set)

        best = _shortest_weighted_path(g, (_BOUNDARY, 0), (_BOUNDARY, 1))
        length = best[0] if best is not None else None
        if length is None or length > 2:
            cycle = _shortest_odd_cycle(g, model.detectors, length)
            if cycle is not None and (length is None or cycle < length):
                length = cycle

        distances[obs] = round(length) if length is not None else None

    return distances


def check_boundary_symmetry(
    model: ErrorModel, max_imbalance: int = 0
) -> PropertyResult:
    """Check that per-observable distances are balanced (Boundary Symmetry).

    Metric moved: effective distance d_eff, overhead, logical error rate p_L

        In CSS codes, X- and Z-type distances can differ. A large spread (max − min > delta)
        indicates the code wastes resources protecting one error type while being exposed to
        another. For symmetric constructions (toric, bicycle), all per-observable distances
        should be equal.

        max_imbalance: maximum allowed difference between the largest and smallest
        per-observable distance. Default 0 requires exact equality.

        Distance basis: the distances compared are exact *graphlike* distances
        (the decoder-facing view used by ``duplicates`` and ``correctability``).
        A mechanism with at most two detectors is one graph edge; a mechanism
        with ``^`` decomposition hints contributes each component as its own edge,
        which is the graph a matching decoder builds. On such DEMs the distances
        equal Stim's ``shortest_graphlike_error`` length. A mechanism with more
        than two detectors and no graphlike decomposition cannot be placed on the
        graph; the star-expansion bound ``_observable_distances`` would use for it
        collapses toward 2 on circuit-level DEMs, so comparing those bounds could
        report a real imbalance as balanced. Such DEMs are ``inconclusive``
        rather than passed.

        Requires ≥ 2 logical observables; ``skipped`` otherwise.

        **Shift-invariance.** Not shift-invariant: per-observable distances are shortest
        paths over the whole decoding graph, which shifted repeat copies extend.
        Distances are computed from ``_repeat_local_mechanisms`` (or the flattened tuple
        the dispatcher passes in): a zero-stride repeat adds no new edges after its
        first iteration and is evaluated once, and any nonzero stride uses the exact
        flattened traversal.

        Property: max(per-observable distance) - min(per-observable distance) <= max_imbalance.
    """
    if len(model.observables) < 2:
        return PropertyResult(
            name="boundary_symmetry",
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                "skipped: fewer than 2 logical observables "
                "(boundary symmetry requires ≥ 2)."
            ),
            counter_example=(
                f"skipped: {len(model.observables)} logical observable(s) declared"
            ),
            counter_example_data={"num_observables": len(model.observables)},
        )

    graph_mechs, non_graphlike = _graphlike_decoder_mechanisms(model)
    if non_graphlike:
        shown = [_format_mech_components(m) for m in non_graphlike[:_MAX_SHOWN]]
        more = len(non_graphlike) - len(shown)
        return PropertyResult(
            name="boundary_symmetry",
            passed=False,
            severity="warning",
            status="inconclusive",
            message=(
                f"inconclusive: {len(non_graphlike)} mechanism(s) touch more than "
                "two detectors without a graphlike ^ decomposition, so exact "
                "per-observable distances cannot be computed and balance cannot be "
                "certified. Decompose the DEM (e.g. Stim's decompose_errors=True)."
            ),
            counter_example="; ".join(shown)
            + (f" (and {more} more)" if more > 0 else ""),
            counter_example_data={
                "reason": "non_graphlike_mechanisms",
                "non_graphlike_count": len(non_graphlike),
                "non_graphlike": shown,
            },
        )

    obs_dists = _observable_distances(model, flat=graph_mechs)
    reachable = {obs: d for obs, d in obs_dists.items() if d is not None}
    unknown = sorted(obs for obs, d in obs_dists.items() if d is None)

    if unknown:
        shown = ", ".join(f"L{obs}" for obs in unknown)
        return PropertyResult(
            name="boundary_symmetry",
            passed=False,
            severity="warning",
            status="inconclusive",
            message=(
                f"inconclusive: per-observable distance could not be determined "
                f"for {shown}; boundary symmetry cannot be certified."
            ),
            counter_example=(f"Unknown per-observable distance for {shown}."),
            counter_example_data={
                "distances": {obs: d for obs, d in sorted(obs_dists.items())},
                "unknown": unknown,
            },
        )

    if not reachable:
        return PropertyResult(
            name="boundary_symmetry",
            passed=False,
            severity="warning",
            status="inconclusive",
            message="inconclusive: could not determine per-observable distances.",
            counter_example="No per-observable distance could be determined.",
            counter_example_data={
                "distances": {obs: d for obs, d in sorted(obs_dists.items())}
            },
        )

    max_d = max(reachable.values())
    min_d = min(reachable.values())
    imbalance = max_d - min_d
    dist_str = ", ".join(f"L{obs}={d}" for obs, d in sorted(reachable.items()))

    if imbalance > max_imbalance:
        worst_low = min(obs for obs, d in reachable.items() if d == min_d)
        worst_high = max(obs for obs, d in reachable.items() if d == max_d)
        return PropertyResult(
            name="boundary_symmetry",
            passed=False,
            severity="warning",
            message=(
                f"Observable distances are imbalanced ({dist_str}). "
                f"Resources are wasted protecting the long direction while the short "
                f"direction is exposed. Spread {imbalance} exceeds threshold {max_imbalance}."
            ),
            counter_example=(
                f"L{worst_high} distance {max_d} vs L{worst_low} distance {min_d}."
            ),
            counter_example_data={
                "distances": {obs: d for obs, d in sorted(reachable.items())},
                "imbalance": imbalance,
                "max_imbalance": max_imbalance,
            },
        )

    return PropertyResult(
        name="boundary_symmetry",
        passed=True,
        severity="warning",
        message=(
            f"Observable distances are balanced: {dist_str} "
            "(exact graphlike distances)."
        ),
    )


def _graphlike_decoder_mechanisms(
    model: ErrorModel,
) -> tuple[list[ErrorMechanism], list[ErrorMechanism]]:
    """Split the DEM into decoder-facing graph edges and non-graphlike mechanisms.

    Returns ``(edges, non_graphlike)``. A mechanism with ``^`` decomposition
    hints contributes each component as an edge; otherwise a mechanism with at
    most two detectors is itself an edge. A mechanism (or component) with more
    than two detectors goes to ``non_graphlike``. Repeats are expanded exactly
    by ``_repeat_local_mechanisms``.
    """
    edges: list[ErrorMechanism] = []
    non_graphlike: list[ErrorMechanism] = []
    for mech in _repeat_local_mechanisms(model):
        if mech.decomposition_hints:
            components = [
                ErrorMechanism(mech.probability, cdets, cobs)
                for cdets, cobs in mech.decomposition_hints
            ]
            if any(len(comp.detectors) > 2 for comp in components):
                non_graphlike.append(mech)
            else:
                edges.extend(components)
        elif len(mech.detectors) > 2:
            non_graphlike.append(mech)
        else:
            edges.append(mech)
    return edges, non_graphlike


def check_connectivity(
    model: ErrorModel, single_decoding_graph: bool | None = None
) -> PropertyResult:
    """Verify the decoding graph forms a single connected component.

    Metric moved: effective distance d_eff (-> 1), logical error rate p_L

        Each logical observable gets its own boundary node (boundary_L0, boundary_L1, …)
        so that weight-1 mechanisms from spatially separate regions are not falsely merged
        through a single shared boundary node.  If the model declares no observables, a
        single generic boundary node is used.

        Global check: connectivity is a global topological property of the
        assembled decoding graph.  It cannot be reduced to a per-mechanism predicate.
        No local predicate certifies distance preservation for identifying
        compositions, so connectivity is verified globally rather than
        compositionally.

        Connectivity is only a correctness invariant when the DEM is a single decoding graph. The
        severity therefore depends on the declared context:

        - ``single_decoding_graph=True`` (a declared single-decoding-graph profile):
          a disconnected graph is a genuine defect -> ``error``.
        - ``single_decoding_graph=None`` (no assumption declared): a disconnected
          graph is a ``warning`` — the DEM may legitimately be a decomposed or
          multi-component model, so no fail can be certified.
        - ``single_decoding_graph=False`` (explicitly decomposed/multi-component):
          connectivity is not meaningful -> explicit ``skipped``, never a verdict.

        **Shift-invariance.** Not shift-invariant: which detectors a mechanism links
        depends on the absolute IDs each iteration produces, and shifted copies of a
        repeat body can join components across iterations. The check uses
        ``_repeat_local_mechanisms``: a zero-stride repeat adds the same edges in every
        iteration and is evaluated once, and any nonzero stride falls back to the exact
        flattened traversal.

        Property: the detector-mechanism Tanner graph has exactly one connected component.
    """
    flat = list(_repeat_local_mechanisms(model))
    declared_detectors = _declared_detector_ids(model, flat)
    g: dict[object, set] = {}
    active_detectors: set[int] = set()

    # One boundary node per declared observable; fall back to a single node when
    # there are no observables (pure-detector DEMs used in some test contexts).
    # A separate boundary_noobs node handles weight-1 mechanisms that flip no observable,
    # preventing them from being arbitrarily merged with observable-specific boundaries.
    # Boundary nodes are added lazily (via _add_edge) only when a weight-1 mechanism
    # actually touches them, so unused/isolated boundary nodes do not create
    # spurious connected components on mechanism-free or multi-detector-only DEMs.
    if model.observables:
        boundary_nodes = {obs: f"boundary_L{obs}" for obs in model.observables}
    else:
        boundary_nodes = {}

    for mech in flat:
        dets = sorted(mech.detectors)
        if len(dets) == 0:
            pass  # handled by completeness
        elif len(dets) == 1:
            active_detectors.add(dets[0])
            # Connect to the boundary node of each declared observable this mechanism
            # touches; skip any observable not present in boundary_nodes (undeclared).
            # If it touches no declared observable, connect to the neutral noobs boundary.
            if mech.observables and boundary_nodes:
                known_obs = [obs for obs in mech.observables if obs in boundary_nodes]
                if known_obs:
                    for obs in known_obs:
                        _add_edge(g, dets[0], boundary_nodes[obs])
                else:
                    _add_edge(g, dets[0], "boundary_noobs")
            elif boundary_nodes:
                _add_edge(g, dets[0], "boundary_noobs")
            else:
                _add_edge(g, dets[0], "boundary")
        else:
            active_detectors.update(dets)
            for i in range(len(dets)):
                for j in range(i + 1, len(dets)):
                    _add_edge(g, dets[i], dets[j])

    boundary_set = set(boundary_nodes.values()) | {"boundary", "boundary_noobs"}
    active_components = _connected_components(g)
    isolated_detectors = sorted(declared_detectors - active_detectors)
    total_components = len(active_components) + len(isolated_detectors)
    if total_components > 1:
        det_components = [
            sorted(c for c in comp if c not in boundary_set)
            for comp in active_components
        ]
        det_components.extend([d] for d in isolated_detectors)
        shown_parts = [
            f"Component {i + 1}: {comp}"
            for i, comp in enumerate(det_components[:_MAX_SHOWN])
        ]
        parts = "; ".join(shown_parts)
        if len(det_components) > _MAX_SHOWN:
            parts += f" (and {len(det_components) - _MAX_SHOWN} more)"
        if single_decoding_graph is False:
            # Explicitly decomposed/multi-component model: connectivity is not
            # meaningful, so report an explicit skip rather than a verdict.
            return PropertyResult(
                name="connectivity",
                passed=False,
                severity="warning",
                status="skipped",
                message=(
                    "skipped: the DEM is explicitly decomposed/multi-component, "
                    "so single-graph connectivity is not a meaningful invariant."
                ),
                counter_example="skipped: explicitly decomposed/multi-component DEM; single-graph connectivity not meaningful",
                counter_example_data={"reason": "decomposed_model"},
            )
        severity = "error" if single_decoding_graph else "warning"
        return PropertyResult(
            name="connectivity",
            passed=False,
            severity=severity,
            message=f"Decoding graph has {total_components} connected components.",
            counter_example=parts,
            counter_example_data={"components": det_components},
        )

    return PropertyResult(
        name="connectivity",
        passed=True,
        severity="error" if single_decoding_graph else "warning",
        message="Decoding graph is fully connected.",
    )


# Check Registry
def check_high_probability_mechanisms(
    model: ErrorModel,
    threshold: float = 0.3,
    allow_erasure: bool = False,
) -> PropertyResult:
    """Verify no error mechanism has probability above the configured threshold.

    Metric moved: calibration error, logical error rate p_L

        High-probability mechanisms (p > threshold, default 0.3) on a low-noise
        device are a strong signal of a probability-accumulation bug: naive addition
        instead of XOR convolution when composing sub-circuit DEMs.
        `probability_bounds` catches the extreme case (p > 0.5); this check catches
        the intermediate range that is numerically valid yet suspicious.

        A rate outlier is not always accumulation: coherent interference can
        legitimately double a mechanism's rate (e.g. boundary edges of rotated
        surface codes, sin²(2θ) vs. the independent-combination value — Takou &
        Brown arXiv:2510.23797 §III.1). The absolute threshold is far above such
        doubling at physical angles; a relative-rate variant of this check would
        false-flag coherent DEMs and is rejected.

        Adjust threshold upward (e.g. 0.4) for intentionally high-noise test DEMs.

        ``allow_erasure=True`` raises the effective threshold to 1.0 so that
        heralded erasure channels (p in (0, 1]) do not trip this check.

        Note: the model carries no channel-type marker, so this exempts *every*
        mechanism while the flag is set, including a genuine high-probability
        Pauli mechanism. Set it only on models that are dominated by heralded
        erasure.

        **Shift-invariance.** The predicate compares only the mechanism probability with
        the threshold (``allow_erasure`` changes the threshold, not the predicate), and
        a repeat never changes a probability, so the check evaluates one template per
        mechanism position (``_iter_repeat_templates``) and reports shifted witnesses.

        Property: ∀m ∈ mechanisms, p(m) ≤ threshold
        (threshold defaults to 0.3; mechanisms at or below the threshold pass)
    """
    if not isinstance(allow_erasure, bool):
        return PropertyResult(
            name="high_probability_mechanisms",
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                "skipped: allow_erasure must be a boolean " f"(got {allow_erasure!r})."
            ),
            counter_example=f"invalid allow_erasure: {allow_erasure!r}",
            counter_example_data={"allow_erasure": allow_erasure},
        )

    effective_threshold = 1.0 if allow_erasure else threshold
    violating_templates = [
        template
        for template in _iter_repeat_templates(model)
        if template.mechanism.probability > effective_threshold
    ]

    violations = [
        template.mechanism.shifted(template.absolute_start)
        for template in violating_templates
    ]
    if violations:
        offenders_sorted = sorted(violations, key=lambda m: m.probability, reverse=True)
        worst = offenders_sorted[0]
        targets = " ".join(f"D{d}" for d in sorted(worst.detectors))
        obs_str = (
            (" " + " ".join(f"L{o}" for o in sorted(worst.observables)))
            if worst.observables
            else ""
        )
        counter = (
            f"error({worst.probability}) {targets}{obs_str} "
            f"— highest probability mechanism (threshold: {effective_threshold})"
        )
        total_instances = sum(_template_multiplicity(t) for t in violating_templates)
        return PropertyResult(
            name="high_probability_mechanisms",
            passed=False,
            severity="warning",
            message=(
                f"Found {total_instances} mechanism instance(s) across "
                f"{len(violations)} distinct location(s) with probability > "
                f"{effective_threshold}. "
                f"On a low-noise device this is unexpected and may indicate that "
                f"probabilities were summed (p1 + p2) instead of correctly combined "
                f"(p1 + p2 - 2*p1*p2) when merging sub-circuit DEMs. Consider "
                f"reviewing DEM generation code or passing a higher threshold to "
                f"check_high_probability_mechanisms if high noise is intentional."
            ),
            counter_example=counter,
            counter_example_data={
                "mechanisms": [_format_mech(m) for m in violations],
                "instance_count": total_instances,
                "threshold": threshold,
                "effective_threshold": effective_threshold,
                "allow_erasure": allow_erasure,
            },
        )

    return PropertyResult(
        name="high_probability_mechanisms",
        passed=True,
        severity="warning",
        message=f"All mechanism probabilities are ≤ {effective_threshold}.",
    )


def _detector_components(mech: ErrorMechanism) -> tuple[frozenset[int], ...]:
    """Return XOR-folded detector sets for a mechanism's ``^`` components.

    Stim's reference ``is_graphlike`` predicate
    (``src/stim/simulators/error_analyzer.test.cc``, ``is_graph_like``) applies the
    two-detector limit *per separator-delimited component*: ``error(0.0625) D0 D3
    ^ D1 D2 ^ D4`` is graphlike even though its XOR fold flips five detectors.
    The frontend preserves those components in
    ``ErrorMechanism.decomposition_hints``. An undecomposed instruction has no
    components, and its folded detector set is then the whole effect of the
    mechanism, so it is returned as the single component.
    """
    if mech.decomposition_hints:
        return tuple(dets for dets, _ in mech.decomposition_hints)
    return (mech.detectors,)


def _format_mech_components(mech: ErrorMechanism) -> str:
    """Format a mechanism as ``error(p) D0 D3 ^ D1 D2`` when it is decomposed."""
    if not mech.decomposition_hints:
        return _format_mech(mech)
    parts = []
    for dets, obs in mech.decomposition_hints:
        targets = [f"D{d}" for d in sorted(dets)] + [f"L{o}" for o in sorted(obs)]
        parts.append(" ".join(targets) if targets else "(empty)")
    return f"error({mech.probability}) " + " ^ ".join(parts)


def _component_arity(mech: ErrorMechanism) -> int:
    """Return the raw detector-target count of the widest ``^`` component."""
    return max(_component_detector_target_counts(mech), default=0)


def _component_detector_target_counts(mech: ErrorMechanism) -> tuple[int, ...]:
    """Return raw detector-target counts, falling back for hand-built models."""
    if mech.component_detector_target_counts:
        return mech.component_detector_target_counts
    return tuple(len(component) for component in _detector_components(mech))


def check_mechanism_arity(
    model: ErrorModel,
    max_check_weight: int = 2,
    max_shown: int = _MAX_SHOWN,
) -> PropertyResult:
    """Decoder-compatibility check (component arity).

    Metric moved: graph compatibility, decoder runtime, logical error rate (approx)

        **Arity (primary).** Reports mechanisms whose widest ``^`` component
        exceeds ``max_check_weight`` raw detector targets (default 2). Arity is
        measured before parity-folding within each separator-delimited component,
        consistent with Stim's ``is_graphlike`` reference predicate on the tested
        instances (no formal proof of equivalence is provided):
        ``error(0.0625) D0 D3 ^ D1 D2 ^ D4`` is graphlike (components of
        at most two raw detector targets each) even though its XOR fold flips five
        detectors,
        while an undecomposed ``error(0.1) D0 D1 D2`` is not. Arity > 2 breaks the
        graphlike assumption
        and is MWPM-incompatible; it is *not* incorrect (colour codes legitimately
        have arity-3 errors — Webster & Higgott arXiv:2603.22532 §4.3.3, Table 13;
        coherent gate noise produces three- and four-detector mechanisms absent
        from the Pauli-twirled model entirely — Takou & Brown arXiv:2510.23797
        §III.3), so the finding is a ``warning``, never an ``error``. Remediation
        is provenance-dependent: decompose (stochastic origin) or switch to a
        hyperedge-native decoder (coherent/learned origin); "undecomposed" is not
        the default reading. ``max_check_weight`` is parameterisable (> 2 for
        hyperedge-native qLDPC decoders).

        Detector degree (how many mechanisms touch a single detector) is a
        separate concern and is not measured here; this check focuses on
        component arity only.
        **Severity.** Always ``warning``: arity > ``max_check_weight`` is a
        decoder-compatibility fact, not a universal correctness defect. Enable this
        check via the ``graphlike`` profile (or set ``max_check_weight`` to a
        hyperedge-native decoder's limit) to avoid false positives on codes that
        legitimately use hyperedges.

        Output contract: maximum observed raw component arity, maximum XOR-fold
        arity, offending detector sets and target counts, affected observables,
        hyperedge count, the component-arity histogram, and the decomposed form of
        each offending mechanism.
        **Shift-invariance.** Component arity depends only on the cardinality of
        each ``^``-component's detector set and on observable membership; neither
        changes under the detector-ID shift a repeat applies (cardinalities are
        preserved and observable IDs are never shifted). The check therefore
        evaluates the flattened model, which expands repeats, and needs no
        template-local fast path.

        Property: every `^` component has at most `max_check_weight` raw detector targets.
    """
    # No applicability gate: when this function runs it always emits a
    # verdict; selection is the caller's job. Registered in LOCAL_CHECKS and
    # enabled for the `graphlike` profile, so `--profile graphlike` and
    # `emlint.check(profile="graphlike")` run it as part of the production
    # battery.
    _require_max_shown(max_shown)

    if (
        isinstance(max_check_weight, bool)
        or not isinstance(max_check_weight, int)
        or max_check_weight < 1
    ):
        return PropertyResult(
            name="mechanism_arity",
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                "skipped: max_check_weight must be an integer >= 1 "
                f"(got {max_check_weight!r})."
            ),
            counter_example=f"invalid max_check_weight: {max_check_weight!r}",
            counter_example_data={"max_check_weight": max_check_weight},
        )
    flat = model.flattened()
    arities = [_component_arity(mech) for mech in flat]
    max_arity = max(arities) if arities else 0
    max_folded_arity = max((len(mech.detectors) for mech in flat), default=0)
    hyperedges = [mech for mech in flat if _component_arity(mech) > max_check_weight]
    histogram: dict[int, int] = {}
    for arity in arities:
        histogram[arity] = histogram.get(arity, 0) + 1

    offending_detector_sets = [sorted(mech.detectors) for mech in hyperedges]
    offending_components = [
        [sorted(component) for component in _detector_components(mech)]
        for mech in hyperedges
    ]
    affected_observables = sorted({o for mech in hyperedges for o in mech.observables})

    if hyperedges:
        lines = []
        for mech in hyperedges[:max_shown]:
            arity = _component_arity(mech)
            repeated_note = (
                f"; repeated target labels: {' '.join(mech.repeated_targets)}"
                if mech.repeated_targets
                else ""
            )
            if mech.decomposition_hints:
                detail = f"has an arity-{arity} component{repeated_note}"
            else:
                detail = f"has arity {arity}{repeated_note}"
            lines.append(
                f"{_format_mech_components(mech)} {detail} "
                f"(max allowed: {max_check_weight})"
            )
        if len(hyperedges) > max_shown:
            lines.append(f"(and {len(hyperedges) - max_shown} more)")
        counter = "; ".join(lines)
        return PropertyResult(
            name="mechanism_arity",
            passed=False,
            severity="warning",
            message=(
                f"Found {len(hyperedges)} mechanism(s) with component arity > "
                f"{max_check_weight}. Max observed component "
                f"arity: {max_arity} (max XOR-fold arity: {max_folded_arity})."
            ),
            counter_example=counter,
            counter_example_data={
                "max_arity": max_arity,
                "max_folded_arity": max_folded_arity,
                "hyperedge_count": len(hyperedges),
                "offending_detector_sets": offending_detector_sets,
                "offending_components": offending_components,
                "offending_component_target_counts": [
                    list(_component_detector_target_counts(mech)) for mech in hyperedges
                ],
                "affected_observables": affected_observables,
                "arity_histogram": histogram,
                "mechanisms": [_format_mech_components(m) for m in hyperedges],
            },
        )

    return PropertyResult(
        name="mechanism_arity",
        passed=True,
        severity="warning",
        message=(
            f"All mechanisms have component arity ≤ {max_check_weight}. "
            f"Max observed component arity: {max_arity} "
            f"(max XOR-fold arity: {max_folded_arity})."
        ),
    )


def _gf2_rank_and_dependencies(
    rows: list[int],
) -> tuple[int, list[tuple[int, frozenset[int]]]]:
    """Return (rank, dependent rows) of a GF(2) matrix given as row bitmasks.

    Bit ``j`` of each row is column ``j``. During elimination each reduced row
    carries a companion bitmask of the original rows composing it; a row that
    reduces to zero therefore yields an explicit dependency witness (the XOR
    of its companion rows is the zero vector). Stdlib-only: Python ints act
    as bitvectors, so no ``numpy`` dependency is needed. The bitmask form
    keeps the elimination exact.
    """
    pivots: dict[int, tuple[int, int]] = {}
    dependent: list[tuple[int, frozenset[int]]] = []
    for i, row in enumerate(rows):
        value, companion = row, 1 << i
        while value:
            high = value.bit_length() - 1
            if high in pivots:
                pivot_value, pivot_companion = pivots[high]
                value ^= pivot_value
                companion ^= pivot_companion
            else:
                pivots[high] = (value, companion)
                break
        if value == 0:
            combo = frozenset(j for j in range(len(rows)) if (companion >> j) & 1)
            dependent.append((i, combo - {i}))
    return len(pivots), dependent


def check_linear_independence(
    model: ErrorModel,
    expected_redundancy: int | None = None,
    declared_profile: bool = False,
    allow_dependent_observables: bool = False,
    max_shown: int = _MAX_SHOWN,
) -> PropertyResult:
    """Verify observable independence and family-expected detector redundancy.

    Metric moved: degeneracy/redundancy count, calibration error

         Two sub-checks sharing one GF(2) elimination over mechanism-incidence
         rows:

         1. **Observable rows linearly independent** (``error`` when
        ``declared_profile=True``, else ``warning``). The
            observable-incidence rows over GF(2) must be independent: dependent
            observables mean the declared logical qubits do not actually exist
            (one is a product of the others) — a correctness bug. Unaffected by
            the severity correction. Sources: Derks et al. arXiv:2407.13826v3
            §2.2; Holmes et al. arXiv:2606.13521v1.

         2. **Detector redundancy matches the family expectation** (corrected
            predicate). The original spec flagged *any* dependent detector rows
            at ``error`` severity; that false-fails whole code families for which
            redundant syndrome bits are structural — for encoded bivariate
            bicycle codes their number is identically k/2 (Rowshan
            arXiv:2609.39121v2, Eq. 11). The corrected predicate compares the
            measured redundancy |D| − rank against a declared family expectation
            (``expected_redundancy``, e.g. k/2 with independently trustworthy k);
            a surplus or deficit of redundant bits is itself a finding. Without a
            declared expectation the sub-check reports ``skipped``, never a clean
            pass — a bare intolerance of dependence is a family assumption stated
            as an invariant, not a check. The check is ``warning`` severity: both
            sub-checks are family-dependent heuristics (dependent observables are
            legitimate in degenerate codes), so neither a dependent-observable
            finding nor a redundancy mismatch is reported as a deterministic
            ``error``.

         Dependency note: when sub-check 1 of the *observables* fails, k is
         over-claimed and therefore not trustworthy, so the detector sub-check is
         not evaluated.

         Deactivation (``allow_dependent_observables=True``): waives sub-check 1
         for code families whose dependent logical observables are structural
         (GHZ-like preparations, parity-tree observables). When the flag is set and
         the rows really are dependent, the check reports ``skipped`` rather than a
         verdict, and the detector sub-check is still not evaluated — with
         dependence permitted the declared observable set no longer pins down k, so
         no family expectation is trustworthy. The flag is a library-API argument
         only: no profile and no ``--context`` field supplies it.

         Boundary (binding): the k/2 identity holds for bivariate bicycle codes
         under the group-ring conventions of arXiv:2609.39121, not for arbitrary
         DEMs; the expectation must come from the declared code family and is
         never inferred from the DEM itself. Declared-but-unreferenced detectors
         enter |D| and surface here as surplus redundancy.

         **Shift-invariance.** Not template-local: the GF(2) rank of the incidence
         matrix depends on how the shifted copies of every repeat body overlap, so the
         check evaluates ``model.flattened()``, which expands repeats exactly.

         Property: (1) the observable-incidence rows are linearly independent over
         GF(2), unless ``allow_dependent_observables`` declares that dependence to
         be structural for this code family (reported as ``skipped``); (2) the
         detector redundancy |D| − rank equals the declared family expectation.
    """
    name = "linear_independence"
    _require_max_shown(max_shown)

    if expected_redundancy is not None and (
        isinstance(expected_redundancy, bool)
        or not isinstance(expected_redundancy, int)
        or expected_redundancy < 0
    ):
        return PropertyResult(
            name=name,
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                "skipped: expected_redundancy must be a non-negative integer or "
                f"None (got {expected_redundancy!r})."
            ),
            counter_example=f"invalid expected_redundancy: {expected_redundancy!r}",
            counter_example_data={"expected_redundancy": expected_redundancy},
        )
    mechs = model.flattened()
    ordered_obs = sorted(model.observables)
    if not mechs:
        if len(ordered_obs) <= 1:
            return PropertyResult(
                name=name,
                passed=False,
                severity="warning",
                status="skipped",
                message="skipped: no error mechanisms; incidence rank is undefined.",
                counter_example="skipped: no error mechanisms; incidence rank undefined",
                counter_example_data={
                    "reason": "no_mechanisms",
                    "observable_count": len(ordered_obs),
                },
            )
        if allow_dependent_observables:
            return PropertyResult(
                name=name,
                passed=False,
                severity="warning",
                status="skipped",
                message=(
                    "skipped: observable-independence sub-check deactivated "
                    "(allow_dependent_observables=True); dependent observables "
                    "are structural for this code family. Detector-redundancy "
                    "sub-check not evaluated: with dependence permitted the "
                    "declared observable set does not pin down k, so no family "
                    "expectation is trustworthy."
                ),
                counter_example="skipped: observable-independence deactivated (allow_dependent_observables=True); no family expectation trustworthy",
                counter_example_data={
                    "reason": "allow_dependent_observables",
                    "observable_count": len(ordered_obs),
                },
            )
        # With no mechanisms every observable row is zero, so two or more
        # declared observables are trivially dependent (duplicate support).
        lines = [
            f"L{ordered_obs[i]} = L{ordered_obs[0]}" for i in range(1, len(ordered_obs))
        ]
        return PropertyResult(
            name=name,
            passed=False,
            severity="error" if declared_profile else "warning",
            message=(
                f"Observable rows are linearly dependent over GF(2): rank "
                f"0 < {len(ordered_obs)} declared observables. Dependent "
                f"observables mean the DEM claims more independent logical "
                f"qubits than exist."
            ),
            counter_example="; ".join(lines),
            counter_example_data={
                "observable_rank": 0,
                "declared_observables": len(ordered_obs),
                "dependent_observables": [
                    {"observable": ordered_obs[i], "equals": [ordered_obs[0]]}
                    for i in range(1, len(ordered_obs))
                ],
            },
        )

    # Sub-check 1: observable independence (error on deficiency).
    obs_row_bits: dict[int, int] = {o: 0 for o in ordered_obs}
    for j, mech in enumerate(mechs):
        for o in mech.observables:
            if o in obs_row_bits:
                obs_row_bits[o] |= 1 << j
    obs_rank, obs_dependent = _gf2_rank_and_dependencies(
        [obs_row_bits[o] for o in ordered_obs]
    )

    if allow_dependent_observables and obs_dependent:
        return PropertyResult(
            name=name,
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                "skipped: observable-independence sub-check deactivated "
                "(allow_dependent_observables=True); dependent observables "
                "are structural for this code family. Detector-redundancy "
                "sub-check not evaluated: with dependence permitted the "
                "declared observable set does not pin down k, so no family "
                "expectation is trustworthy."
            ),
            counter_example="skipped: observable-independence deactivated; dependent observables are structural",
            counter_example_data={
                "reason": "allow_dependent_observables",
                "observable_rank": obs_rank,
                "declared_observables": len(ordered_obs),
            },
        )

    if obs_dependent:
        lines = []
        for i, combo in obs_dependent[:max_shown]:
            label = f"L{ordered_obs[i]}"
            if combo:
                others = " ⊕ ".join(f"L{ordered_obs[j]}" for j in sorted(combo))
                lines.append(f"{label} = {others}")
            else:
                lines.append(f"{label} has no mechanism support")
        if len(obs_dependent) > max_shown:
            lines.append(f"(and {len(obs_dependent) - max_shown} more)")
        return PropertyResult(
            name=name,
            passed=False,
            severity="error" if declared_profile else "warning",
            message=(
                f"Observable rows are linearly dependent over GF(2): rank "
                f"{obs_rank} < {len(ordered_obs)} declared observables. "
                f"Dependent observables mean the DEM claims more independent "
                f"logical qubits than exist. The detector-redundancy sub-check "
                f"is not evaluated: dependent observables over-claim k, so no "
                f"family expectation is trustworthy."
            ),
            counter_example="; ".join(lines),
            counter_example_data={
                "observable_rank": obs_rank,
                "declared_observables": len(ordered_obs),
                "dependent_observables": [
                    {
                        "observable": ordered_obs[i],
                        "equals": sorted(ordered_obs[j] for j in combo),
                    }
                    for i, combo in obs_dependent
                ],
            },
        )

    severity = "error" if declared_profile else "warning"
    if expected_redundancy is None:
        return PropertyResult(
            name=name,
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                "skipped: the detector-redundancy sub-check needs a declared "
                "family expectation (expected_redundancy, e.g. k/2 for "
                "bivariate bicycle codes); a bare intolerance of detector "
                "dependence is a family assumption, not a check. Observable "
                f"independence verified: rank {obs_rank} of "
                f"{len(ordered_obs)}."
            ),
            counter_example=f"skipped: no declared family expectation; observable rank {obs_rank} of {len(ordered_obs)}",
            counter_example_data={
                "reason": "no_expected_redundancy",
                "observable_rank": obs_rank,
                "declared_observables": len(ordered_obs),
            },
        )

    declared_detectors = _declared_detector_ids(model, mechs)
    det_row_bits: dict[int, int] = {d: 0 for d in declared_detectors}
    for j, mech in enumerate(mechs):
        for d in mech.detectors:
            if d in det_row_bits:
                det_row_bits[d] |= 1 << j
    det_rows = [det_row_bits[d] for d in sorted(det_row_bits)]
    det_rank, _ = _gf2_rank_and_dependencies(det_rows)
    redundancy = len(det_rows) - det_rank

    if redundancy != expected_redundancy:
        delta = redundancy - expected_redundancy
        direction = "surplus" if delta > 0 else "deficit"
        return PropertyResult(
            name=name,
            passed=False,
            severity=severity,
            message=(
                f"Detector redundancy {redundancy} (|D|={len(det_rows)}, "
                f"rank={det_rank}) deviates from the declared family "
                f"expectation {expected_redundancy} by {abs(delta)} "
                f"({direction}). A surplus or deficit of redundant syndrome "
                f"bits is itself a finding."
            ),
            counter_example=(
                f"redundancy |D| - rank = {redundancy}, expected "
                f"{expected_redundancy} ({direction} {abs(delta)})"
            ),
            counter_example_data={
                "redundancy": redundancy,
                "expected_redundancy": expected_redundancy,
                "detector_rank": det_rank,
                "declared_detectors": len(det_rows),
                "direction": direction,
                "delta": abs(delta),
            },
        )

    return PropertyResult(
        name=name,
        passed=True,
        severity=severity,
        message=(
            f"Observable rows are linearly independent (rank {obs_rank} of "
            f"{len(ordered_obs)}); detector redundancy {redundancy} matches "
            f"the declared family expectation."
        ),
    )


_COVERAGE_INCONCLUSIVE_RATIO = 0.5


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


def _spatial_distance(
    left: tuple[float, ...], right: tuple[float, ...]
) -> float | None:
    """Return Euclidean distance in the first two spatial coordinates.

    ``left``/``right`` are the spatial components of two detector
    coordinates (i.e. with the round axis already removed); at least two
    spatial dimensions are required to establish locality.
    """
    if len(left) < 2 or len(right) < 2:
        return None
    return math.hypot(left[0] - right[0], left[1] - right[1])


def _coverage_disclosure(examined: int, unexamined: int) -> tuple[str, bool]:
    """Return (disclosure_suffix, is_inconclusive) for partial coordinate coverage."""
    if unexamined <= 0:
        return "", False
    total = examined + unexamined
    suffix = (
        f" {unexamined} of {total} checkable mechanism(s) unexamined "
        f"due to missing detector coordinates."
    )
    if unexamined / total > _COVERAGE_INCONCLUSIVE_RATIO:
        return suffix, True
    return suffix, False


def _inconclusive_coverage_result(
    name: str, examined: int, unexamined: int
) -> PropertyResult:
    """Build the shared inconclusive result for too-partial coordinate coverage."""
    return PropertyResult(
        name=name,
        passed=False,
        severity="error",
        status="inconclusive",
        message="inconclusive: coordinate coverage too partial to audit.",
        counter_example=(
            f"{unexamined} of {examined + unexamined} checkable mechanism(s) "
            f"unexamined due to missing detector coordinates."
        ),
        counter_example_data={"examined": examined, "unexamined": unexamined},
    )


def check_hook_errors(
    model: ErrorModel,
    max_span: int = 1,
    max_spatial_distance: float = 1.5,
    max_weight: int = 2,
    max_shown: int = _MAX_SHOWN,
    round_axis: int = -1,
) -> PropertyResult:
    """Flag local mechanisms spanning too many measurement rounds.

    Metric moved: effective distance d_eff (halving), logical error rate p_L

        Note: ``max_weight`` here is the mechanism detector-count cap (how many
        detectors a single mechanism may touch); it is unrelated to the
        ``max_weight`` bounded-search depth used by the distance/detectability
        family.

        This is a warning heuristic for wrong CNOT ordering: it considers
        mechanisms touching between 2 and ``max_weight`` detectors (default 2, the
        historical weight-two behaviour), with coordinates for every endpoint,
        whose pairwise spatial separations are all at most ``max_spatial_distance``
        and whose time span exceeds ``max_span``. Mechanisms lacking a coordinate
        with two spatial dimensions and a time for some endpoint are skipped
        because their locality cannot be established; a DEM that declares no
        coordinates at all yields an explicit ``skipped`` result, never a pass.
        ``max_weight`` may be raised (for example to 4) to cover the higher-weight
        hook errors produced by weight-8 stabilizers (arXiv:2610.41413).

        **Shift-invariance.** Not shift-invariant: the predicate reads detector
        coordinates, and a repeat with a nonzero detector stride maps one template onto
        detectors with different coordinates in each iteration. The check uses
        ``_repeat_local_mechanisms``: a zero-stride repeat, whose iterations share
        absolute detector IDs and therefore coordinates, is evaluated once, and any
        nonzero stride falls back to the exact flattened traversal.

        Property: every checked local mechanism with 2..``max_weight`` detectors
        has temporal span <= ``max_span``. This is not a completeness claim for
        arbitrary hook errors.
    """
    _require_max_shown(max_shown)

    if (
        isinstance(max_weight, bool)
        or not isinstance(max_weight, int)
        or max_weight < 2
    ):
        return PropertyResult(
            name="hook_errors",
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                "skipped: max_weight must be an integer >= 2 "
                f"(got {max_weight!r}); weight-1 mechanisms have no spatial "
                "separation to audit."
            ),
            counter_example=f"invalid max_weight: {max_weight!r}",
            counter_example_data={"max_weight": max_weight},
        )

    if isinstance(max_span, bool) or not isinstance(max_span, int) or max_span < 0:
        return PropertyResult(
            name="hook_errors",
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                "skipped: max_span must be a non-negative integer "
                f"(got {max_span!r})."
            ),
            counter_example=f"invalid max_span: {max_span!r}",
            counter_example_data={"max_span": max_span},
        )

    if (
        isinstance(max_spatial_distance, bool)
        or not isinstance(max_spatial_distance, (int, float))
        or not math.isfinite(max_spatial_distance)
        or max_spatial_distance <= 0
    ):
        return PropertyResult(
            name="hook_errors",
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                "skipped: max_spatial_distance must be a positive number "
                f"(got {max_spatial_distance!r})."
            ),
            counter_example=f"invalid max_spatial_distance: {max_spatial_distance!r}",
            counter_example_data={"max_spatial_distance": max_spatial_distance},
        )

    if isinstance(round_axis, bool) or not isinstance(round_axis, int):
        return PropertyResult(
            name="hook_errors",
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                "skipped: round_axis must be an integer " f"(got {round_axis!r})."
            ),
            counter_example=f"invalid round_axis: {round_axis!r}",
            counter_example_data={"round_axis": round_axis},
        )

    if not model.detector_coords:
        return PropertyResult(
            name="hook_errors",
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                "skipped: no detector coordinates are declared; locality "
                "cannot be established, so no temporal span was measured."
            ),
            counter_example="skipped: no detector coordinates declared; locality cannot be established",
            counter_example_data={"reason": "no_detector_coords"},
        )

    coord_dims = {len(c) for c in model.detector_coords.values() if c}
    if len(coord_dims) > 1:
        return PropertyResult(
            name="hook_errors",
            passed=False,
            severity="warning",
            status="inconclusive",
            message=(
                "inconclusive: detector coordinates use inconsistent "
                f"dimensions {sorted(coord_dims)}; locality cannot be "
                "established reliably, so no temporal span was measured."
            ),
            counter_example=(
                f"inconsistent coordinate dimensions: {sorted(coord_dims)}"
            ),
            counter_example_data={"coordinate_dimensions": sorted(coord_dims)},
        )

    violations: list[str] = []
    examined = 0
    unexamined = 0
    any_in_scope = False
    for mech in _repeat_local_mechanisms(model):
        detectors = sorted(mech.detectors)
        if len(detectors) < 2 or len(detectors) > max_weight:
            continue
        any_in_scope = True
        coords = [model.detector_coords.get(d) for d in detectors]
        present_coords = [c for c in coords if c]
        if len(present_coords) != len(coords):
            unexamined += 1
            continue
        if any(
            not all(
                isinstance(v, (int, float))
                and not isinstance(v, bool)
                and math.isfinite(v)
                for v in c
            )
            for c in present_coords
        ):
            unexamined += 1
            continue
        spatial_parts: list[tuple[float, ...]] = []
        times: list[float] = []
        ok = True
        for c in present_coords:
            idx = round_axis if round_axis >= 0 else len(c) + round_axis
            if idx < 0 or idx >= len(c):
                ok = False
                break
            sp = tuple(c[i] for i in range(len(c)) if i != idx)
            if len(sp) < 2:
                ok = False
                break
            spatial_parts.append(sp)
            times.append(c[idx])
        if not ok:
            # Dimension mismatch: locality cannot be established, but it is
            # not "missing" coords, so it does not count toward
            # partial-coverage inconclusiveness.
            continue
        examined += 1
        spatials = [
            _spatial_distance(spatial_parts[i], spatial_parts[j])
            for i in range(len(spatial_parts))
            for j in range(i + 1, len(spatial_parts))
        ]
        if any(
            s is None or not math.isfinite(s) or s > max_spatial_distance
            for s in spatials
        ):
            continue
        span = max(times) - min(times)
        if span > max_span:
            det_str = " ".join(f"D{d}" for d in detectors)
            max_spatial = max(s for s in spatials if s is not None)
            violations.append(
                f"error({mech.probability}) {det_str} has "
                f"spatial distance {max_spatial:g} and temporal span {span:g} "
                f"(max allowed: {max_span})"
            )

    disclosure, too_partial = _coverage_disclosure(examined, unexamined)
    if examined == 0 and unexamined == 0 and any_in_scope:
        return PropertyResult(
            name="hook_errors",
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                "skipped: no mechanism had all endpoints with at least "
                "three detector coordinates; locality cannot be established."
            ),
            counter_example="skipped: no mechanism had all endpoints with at least three detector coordinates",
            counter_example_data={
                "reason": "insufficient_coords",
                "examined": examined,
                "unexamined": unexamined,
            },
        )
    if violations:
        return PropertyResult(
            name="hook_errors",
            passed=False,
            severity="warning",
            message=(
                f"Found {len(violations)} local hook error(s) "
                f"(weights 2..{max_weight})." + disclosure
            ),
            counter_example="; ".join(violations[:max_shown])
            + (
                f" (and {len(violations) - max_shown} more)"
                if len(violations) > max_shown
                else ""
            ),
            counter_example_data={
                "mechanisms": violations,
                "examined": examined,
                "unexamined": unexamined,
                "max_weight": max_weight,
            },
            hint=(
                "Hypothesis: a cross-round, spatially separated mechanism can "
                "indicate a genuine hook error or a coordinate-axis mismatch. "
                f"Assumed the round/time coordinate is axis {round_axis} "
                "(Stim's (x, y, t) convention); if your circuit producer puts "
                "the round index on another axis (for example qLDPC's "
                "(round, basis, check_idx) layout), re-run with round_axis=0 "
                "or --context round_axis=0."
            ),
        )

    if too_partial:
        return _inconclusive_coverage_result("hook_errors", examined, unexamined)

    return PropertyResult(
        name="hook_errors",
        passed=True,
        severity="warning",
        message=f"No local hook errors detected (weights 2..{max_weight})."
        + disclosure,
    )


def check_temporal_span(
    model: ErrorModel,
    max_span: int = 1,
    max_shown: int = _MAX_SHOWN,
    round_axis: int = -1,
) -> PropertyResult:
    """Flag long temporal spans whose endpoints are both in the bulk.

    Metric moved: decoder runtime / ambiguity, logical error rate p_L (subtle)

        The global minimum and maximum detector times define boundary rounds. A
        mechanism is checked only when all of its coordinated detectors lie strictly
        between those rounds; boundary-touching mechanisms are intentionally skipped.
        Missing coordinates and mechanisms with fewer than two coordinated detectors
        are skipped. A DEM that declares no coordinates, or fewer than three
        coordinate rounds, yields an explicit ``skipped`` result — never a pass.
        This warning is incomplete by design and depends on the DEM's coordinate
        convention. With two coordinate components the last one is assumed to be
        time (Stim's repetition-code convention); a spatial-only two-dimensional
        DEM has no time axis and cannot be distinguished from a (space, time)
        model, so this check should not be applied to it.

        **Shift-invariance.** Not shift-invariant: the predicate reads detector
        coordinates (and the bulk boundary rounds derived from all declared
        coordinates), and a repeat with a nonzero detector stride maps one template onto
        detectors with different coordinates in each iteration. The check uses
        ``_repeat_local_mechanisms``: a zero-stride repeat is evaluated once, and any
        nonzero stride falls back to the exact flattened traversal.

        Property: every checked bulk mechanism has temporal span <= ``max_span``.
    """
    _require_max_shown(max_shown)
    if isinstance(max_span, bool) or not isinstance(max_span, int) or max_span < 0:
        return PropertyResult(
            name="temporal_span",
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                "skipped: max_span must be a non-negative integer "
                f"(got {max_span!r})."
            ),
            counter_example=f"invalid max_span: {max_span!r}",
            counter_example_data={"max_span": max_span},
        )
    if isinstance(round_axis, bool) or not isinstance(round_axis, int):
        return PropertyResult(
            name="temporal_span",
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                "skipped: round_axis must be an integer " f"(got {round_axis!r})."
            ),
            counter_example=f"invalid round_axis: {round_axis!r}",
            counter_example_data={"round_axis": round_axis},
        )
    if not model.detector_coords:
        return PropertyResult(
            name="temporal_span",
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                "skipped: no detector coordinates are declared; the bulk "
                "rounds cannot be identified, so no span was measured."
            ),
            counter_example="skipped: no detector coordinates declared; bulk rounds cannot be identified",
            counter_example_data={"reason": "no_detector_coords"},
        )

    coord_dims = {len(c) for c in model.detector_coords.values() if c}
    if len(coord_dims) > 1:
        return PropertyResult(
            name="temporal_span",
            passed=False,
            severity="warning",
            status="inconclusive",
            message=(
                "inconclusive: detector coordinates use inconsistent "
                f"dimensions {sorted(coord_dims)}; the bulk rounds cannot be "
                "identified reliably, so no span was measured."
            ),
            counter_example=(
                f"inconsistent coordinate dimensions: {sorted(coord_dims)}"
            ),
            counter_example_data={"coordinate_dimensions": sorted(coord_dims)},
        )

    # A bulk boundary is only trustworthy when every detector that could define
    # it is actually coordinated. A declared detector without coordinates that
    # never appears in a mechanism must not be able to move that boundary later
    # by gaining a coordinate (soundness under missing coordinates).
    local_mechs = list(_repeat_local_mechanisms(model))
    declared_detectors = _declared_detector_ids(model, local_mechs)
    uncoordinated_boundary = [
        d
        for d in sorted(declared_detectors)
        if not model.detector_coords.get(d)
        or any(
            not isinstance(v, (int, float))
            or isinstance(v, bool)
            or not math.isfinite(v)
            for v in model.detector_coords[d]
        )
    ]
    if uncoordinated_boundary:
        return PropertyResult(
            name="temporal_span",
            passed=False,
            severity="error",
            status="inconclusive",
            message=(
                "inconclusive: boundary rounds cannot be established reliably "
                "because declared detector(s) lack coordinates: "
                + ", ".join(f"D{d}" for d in uncoordinated_boundary)
                + "."
            ),
            counter_example=(
                "uncoordinated boundary detector(s): "
                + ", ".join(f"D{d}" for d in uncoordinated_boundary)
            ),
            counter_example_data={
                "uncoordinated_boundary_detectors": uncoordinated_boundary
            },
        )

    times = []
    for detector in sorted(declared_detectors):
        coords = model.detector_coords.get(detector)
        if not coords:
            continue
        idx = round_axis if round_axis >= 0 else len(coords) + round_axis
        if idx < 0 or idx >= len(coords):
            continue
        times.append(coords[idx])
    if len(set(times)) < 3:
        return PropertyResult(
            name="temporal_span",
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                "skipped: fewer than three coordinate rounds are declared; "
                "boundary rounds cannot be separated from bulk rounds."
            ),
            counter_example="skipped: fewer than three coordinate rounds declared; boundary rounds cannot be separated from bulk rounds",
            counter_example_data={
                "reason": "insufficient_rounds",
                "round_count": len(set(times)),
            },
        )
    boundary_min, boundary_max = min(times), max(times)
    violations: list[str] = []
    examined = 0
    unexamined = 0
    any_in_scope = False
    for mech in local_mechs:
        if len(mech.detectors) < 2:
            continue  # no span is possible for a single-detector mechanism
        coords = [
            model.detector_coords[d]
            for d in mech.detectors
            if d in model.detector_coords and model.detector_coords[d]
        ]
        if any(
            not all(
                isinstance(v, (int, float))
                and not isinstance(v, bool)
                and math.isfinite(v)
                for v in c
            )
            for c in coords
        ):
            unexamined += 1
            continue
        if len(coords) < 2 or len(coords) != len(mech.detectors):
            unexamined += 1
            continue
        mech_times = []
        ok = True
        for c in coords:
            idx = round_axis if round_axis >= 0 else len(c) + round_axis
            if idx < 0 or idx >= len(c):
                ok = False
                break
            mech_times.append(c[idx])
        if not ok or len(mech_times) < 2:
            unexamined += 1
            continue
        examined += 1
        if any(t <= boundary_min or t >= boundary_max for t in mech_times):
            continue
        span = max(mech_times) - min(mech_times)
        if span > max_span:
            detectors = " ".join(f"D{d}" for d in sorted(mech.detectors))
            violations.append(
                f"error({mech.probability}) {detectors} has bulk temporal "
                f"span {span:g} (max allowed: {max_span})"
            )

    disclosure, too_partial = _coverage_disclosure(examined, unexamined)
    if violations:
        return PropertyResult(
            name="temporal_span",
            passed=False,
            severity="warning",
            message=(
                f"Found {len(violations)} bulk mechanism(s) with excessive temporal span."
                + disclosure
            ),
            counter_example="; ".join(violations[:max_shown])
            + (
                f" (and {len(violations) - max_shown} more)"
                if len(violations) > max_shown
                else ""
            ),
            counter_example_data={
                "mechanisms": violations,
                "examined": examined,
                "unexamined": unexamined,
            },
            hint=(
                "Hypothesis: a bulk mechanism spanning too many rounds can "
                "indicate a skipped stabilizer reset/measurement or a "
                "coordinate-axis mismatch. "
                f"Assumed the round/time coordinate is axis {round_axis} "
                "(Stim's (x, y, t) convention); if your circuit producer puts "
                "the round index on another axis (for example qLDPC's "
                "(round, basis, check_idx) layout), re-run with round_axis=0 "
                "or --context round_axis=0."
            ),
        )

    if too_partial:
        return _inconclusive_coverage_result("temporal_span", examined, unexamined)

    return PropertyResult(
        name="temporal_span",
        passed=True,
        severity="warning",
        message=(
            f"All checked bulk mechanisms have temporal span ≤ {max_span}." + disclosure
        ),
    )


def check_gauge_detectors(
    model: ErrorModel, tol: float = 1e-6, max_shown: int = _MAX_SHOWN
) -> PropertyResult:
    """Flag mechanisms with probability ≈ 0.5 that flip no logical observable.

    Metric moved: calibration / decoder information (LER-neutral-ish)

        Such mechanisms are a DEM warning signature (a mechanism with probability
        approximately 0.5 and no observable flip): they fire randomly on every shot
        and carry no error information. This is a structural warning signature, not
        proof of physical gauge semantics; MWPM may treat them as highly likely
        errors, affecting matching.

        This is intentional in subsystem codes (e.g. Bacon-Shor) — use
        allow_gauge_detectors in Stim when building such circuits. Finding them
        unexpectedly in a stabiliser-code DEM indicates a circuit construction bug.

        **Shift-invariance.** The predicate (probability within tolerance of 0.5, no
        observable, non-empty detector set) is invariant under the detector-ID shift: a
        repeat changes neither probabilities nor observables, and a non-empty detector
        set stays non-empty. A template-local path would therefore be valid; the check
        currently evaluates ``model.flattened()``, which is exact but expands repeats.

        Property: ∀m ∈ mechanisms, (|p(m) − 0.5| ≤ tol ∧ obs(m) = ∅) → det(m) = ∅
        (no mechanism with probability ≈ 0.5 and no observable flip).
    """
    if (
        isinstance(tol, bool)
        or not isinstance(tol, (int, float))
        or tol < 0
        or not math.isfinite(tol)
    ):
        return PropertyResult(
            name="gauge_detectors",
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                "skipped: tol must be a finite non-negative number " f"(got {tol!r})."
            ),
            counter_example=f"invalid tol: {tol!r}",
            counter_example_data={"tol": tol},
        )

    _require_max_shown(max_shown)

    offenders: list[str] = []
    for mech in model.flattened():
        if (
            abs(mech.probability - 0.5) <= tol
            and len(mech.observables) == 0
            and mech.detectors
        ):
            targets = " ".join(f"D{d}" for d in sorted(mech.detectors))
            offenders.append(f"error({mech.probability}) {targets}")

    if offenders:
        shown = offenders[:max_shown]
        counter = "; ".join(shown)
        if len(offenders) > max_shown:
            counter += f" (and {len(offenders) - max_shown} more)"
        return PropertyResult(
            name="gauge_detectors",
            passed=False,
            severity="warning",
            message=(
                f"Found {len(offenders)} mechanism(s) with probability ≈ 0.5 and no "
                f"observable flip. These are gauge detector events: they fire randomly "
                f"on every shot and carry no error information. MWPM will treat them as "
                f"highly likely errors, corrupting matching. Expected in subsystem "
                f"(e.g. Bacon-Shor) codes; a bug in stabiliser codes."
            ),
            counter_example=counter,
            counter_example_data={"mechanisms": offenders},
        )

    return PropertyResult(
        name="gauge_detectors",
        passed=True,
        severity="warning",
        message="No gauge detector events detected (no mechanisms with probability ≈ 0.5 and no observable flip).",
    )


def check_aggregate_noise_load(
    model: ErrorModel,
    max_load: float = 0.5,
    max_shown: int = _MAX_SHOWN,
) -> PropertyResult:
    """Advisory: no detector should carry an O(1) XOR-folded noise load.

    Metric moved: calibration error, logical error rate p_L

        For each detector, XOR-fold the probabilities of every mechanism
        touching it. The folded value is the probability that the detector's
        syndrome bit fires (odd parity of its incident mechanisms) under the
        independent-event model (Blume-Kohout & Young arXiv:2504.14643 Eq. 22);
        it is bounded by 0.5 whenever every incident mechanism has p < 0.5, so
        the default ``max_load=0.5`` flags detectors dominated by high-rate
        mechanisms (or an odd number of mechanisms with p > 0.5). Heuristic;
        legitimate high-noise demos exist, so this is ``warning`` only.

        Repeat behavior: although individual mechanism probabilities are
        shift-invariant, adjacent ``REPEAT`` iterations can share boundary
        detectors whose incident loads accumulate across iterations. This check
        is therefore cross-scope and operates on ``model.flattened()``.

        Unsupported behavior / scope: assumes the DEM's mechanism set is
        complete and independent. Physical correlations, non-stationary noise,
        or omitted fault channels are outside static DEM inspection.

        Property: ∀d ∈ detectors, xor_fold({p(m) : d ∈ det(m)}) ≤ max_load.
    """
    if (
        isinstance(max_load, bool)
        or not isinstance(max_load, (int, float))
        or not math.isfinite(max_load)
        or max_load < 0
        or max_load > 1
    ):
        return PropertyResult(
            name="aggregate_noise_load",
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                f"skipped: max_load must be a finite number in [0, 1] "
                f"(got {max_load!r})."
            ),
            counter_example=f"invalid max_load: {max_load!r}",
            counter_example_data={"max_load": max_load},
        )

    _require_max_shown(max_shown)

    mechs = model.flattened()
    by_detector: dict[int, list[float]] = {}
    for m in mechs:
        p = m.probability
        if not math.isfinite(p) or p < 0.0 or p > 1.0:
            return PropertyResult(
                name="aggregate_noise_load",
                passed=False,
                severity="warning",
                status="inconclusive",
                message=(
                    "inconclusive: mechanism probability outside [0, 1] or "
                    "non-finite encountered."
                ),
                counter_example=f"invalid probability: {_format_mech(m)}",
                counter_example_data={"mechanism": _format_mech(m)},
            )
        dets = m.detectors
        if not isinstance(dets, (frozenset, set)):
            # Odd-multiplicity detector targets in a single mechanism (mod-2 parity).
            seen_det: set[int] = set()
            for d in dets:
                if d in seen_det:
                    seen_det.remove(d)
                else:
                    seen_det.add(d)
            dets = seen_det
        for d in dets:
            by_detector.setdefault(d, []).append(p)

    overloaded: list[tuple[int, float]] = []
    for d, probs in by_detector.items():
        folded = _xor_fold(probs)
        if folded > max_load:
            overloaded.append((d, folded))

    if not overloaded:
        return PropertyResult(
            name="aggregate_noise_load",
            passed=True,
            severity="warning",
            message=(
                f"No detector exceeds an aggregate noise load of {max_load:g} "
                f"({len(by_detector)} detector(s) checked)."
            ),
        )

    overloaded.sort(key=lambda x: (-x[1], x[0]))
    lines = [
        f"{_det_label(d, model.detector_coords)}: folded load {load:.4g}"
        for d, load in overloaded[:max_shown]
    ]
    counter = "; ".join(lines)
    if len(overloaded) > max_shown:
        counter += f" (and {len(overloaded) - max_shown} more)"

    return PropertyResult(
        name="aggregate_noise_load",
        passed=False,
        severity="warning",
        message=(
            f"{len(overloaded)} detector(s) exceed an aggregate noise load of "
            f"{max_load:g}."
        ),
        counter_example=counter,
        counter_example_data={
            "overloaded": [(d, load) for d, load in overloaded],
            "max_load": max_load,
        },
    )


LOCAL_CHECKS: dict[str, CheckFn] = {
    "detectability": check_detectability,
    "sensitivity": check_sensitivity,
    "observable_coverage": check_observable_coverage,
    "probability_bounds": check_probability_bounds,
    "duplicates": check_duplicates,
    "correctability": check_correctability,
    "null_mechanism": check_null_mechanism,
    "high_probability_mechanisms": check_high_probability_mechanisms,
    "mechanism_arity": check_mechanism_arity,
    "linear_independence": check_linear_independence,
    "hook_errors": check_hook_errors,
    "temporal_span": check_temporal_span,
    "gauge_detectors": check_gauge_detectors,
    "aggregate_noise_load": check_aggregate_noise_load,
}

# Global checks: topological properties of the assembled decoding graph. These
# require the full mechanism set and cannot be reduced to per-mechanism tests.
GLOBAL_CHECKS: dict[str, CheckFn] = {
    "connectivity": check_connectivity,
    "boundary_symmetry": check_boundary_symmetry,
}

# ALL_CHECKS is the public registry used by emlint.check() and the CLI; it is
# the union of the local and global check families.
ALL_CHECKS = {**LOCAL_CHECKS, **GLOBAL_CHECKS}

# Decoder-family-specific checks stay available through `--check NAME` and
# profile selection, but are not part of the default battery. `mechanism_arity`
# only states a compatibility property under a graphlike-decoder assumption;
# running it on hyperedge-native DEMs by default warns on correct models.
OPT_IN_CHECKS = frozenset({"mechanism_arity"})
DEFAULT_CHECKS = {
    name: check for name, check in ALL_CHECKS.items() if name not in OPT_IN_CHECKS
}
