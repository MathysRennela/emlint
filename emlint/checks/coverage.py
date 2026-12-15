"""Coverage checks: does every part of the model take part in detection?

A coverage check reads each error mechanism's targets one mechanism at a time,
and asks whether the detectors, observables and mechanisms are wired to each
other at all. It needs no probabilities, graph or linear algebra:

- ``detectability``: a mechanism that flips an observable triggers at least one
  detector, so no single fault is a silent logical error.
- ``sensitivity``: every declared detector is triggered by some mechanism.
- ``observable_coverage``: every declared observable is flipped by some
  mechanism.
- ``null_mechanism``: no mechanism triggers nothing and flips nothing.

All four are template-local: they read repeat-block templates and never
flatten the model.
"""

from __future__ import annotations

from bisect import bisect_right

from emlint.model import ErrorModel
from emlint.report import PropertyResult
from emlint.checks._common import (
    _MAX_EXPECTED_OBSERVABLES,
    _MAX_SHOWN,
    _det_label,
    _format_mech,
    _has_error_mechanisms,
    _require_max_shown,
)
from emlint.checks._repeat import (
    RepeatLocation,
    _format_repeat_tag,
    _has_live_mechanisms,
    _has_repeat_blocks,
    _is_live,
    _iter_repeat_templates,
    _iter_scope_mechanisms,
    _semantic_view,
    _template_location,
    _template_multiplicity,
    build_repeat_index,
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

        Unsupported behavior / scope: meaningful on any decoder-facing DEM
        (raw or transform-produced, including decomposed or folded models),
        because an observable-flipping mechanism with no detectors is
        undetectable regardless of origin. Not meaningful on an intermediate
        construction state before syndrome detectors are attached.
    """
    has_repeats = _has_repeat_blocks(model)
    orig_model = model
    model = _semantic_view(model)
    _require_max_shown(max_shown)
    violating_templates = [
        template
        for template in _iter_repeat_templates(model)
        if not template.mechanism.detectors and template.mechanism.observables
        # a rate-0 line never fires
        and _is_live(template.mechanism)
    ]

    if violating_templates:
        violations = [
            template.mechanism.shifted(template.absolute_start)
            for template in violating_templates
        ]
        total_instances = sum(
            _template_multiplicity(template) for template in violating_templates
        )
        repeat_locs: list[RepeatLocation] | None = None
        if has_repeats:
            if model is not orig_model:
                repeat_index = build_repeat_index(orig_model)
                repeat_locs = [
                    repeat_index.locate(t.first_flat_index) for t in violating_templates
                ]
            else:
                repeat_locs = [_template_location(t) for t in violating_templates]
        lines = []
        for idx, mech in enumerate(violations[:max_shown]):
            obs_str = ", ".join(f"L{o}" for o in sorted(mech.observables))
            tag = (
                _format_repeat_tag(repeat_locs[idx]) if repeat_locs is not None else ""
            )
            lines.append(
                f"error({mech.probability}) flips {obs_str} but triggers 0 detectors{tag}"
            )
        counter = "; ".join(lines)
        if len(violations) > max_shown:
            counter += f" (and {len(violations) - max_shown} more)"
        data: dict[str, object] = {
            "cause": "undetectable_observable_flip",
            "mechanisms": [_format_mech(m) for m in violations],
            "instance_count": total_instances,
        }
        if repeat_locs is not None:
            data["repeat_locations"] = [loc.to_dict() for loc in repeat_locs]

        return PropertyResult(
            name="detectability",
            passed=False,
            severity="error",
            message=(
                f"Found {total_instances} undetectable error mechanism instance(s) "
                f"across {len(violations)} distinct location(s) that flip observable(s)."
            ),
            counter_example=counter,
            counter_example_data=data,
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
        membership; nested repeats keep their outermost axis and expand the
        inner ones (``_iter_scope_mechanisms``), so each progression has one axis. Membership is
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

        Unsupported behavior / scope: meaningful on complete DEMs (raw or
        transform-produced). Not meaningful on intermediate construction states
        or partial sub-circuit slices whose declared detectors are only
        triggered in a later composition step.
    """
    model = _semantic_view(model)
    _require_max_shown(max_shown)
    if not _has_error_mechanisms(model) or not _has_live_mechanisms(model):
        if _has_error_mechanisms(model):
            # Every line has rate 0 or flips nothing: the DEM describes no
            # noise, so it is as vacuous as one with no lines.
            return PropertyResult(
                name="sensitivity",
                passed=False,
                severity="warning",
                status="skipped",
                message=(
                    "skipped: every error mechanism has rate 0 or flips no "
                    "target, so the DEM describes no noise and no detector can "
                    "be judged."
                ),
                counter_example="skipped: no error mechanism can fire",
                counter_example_data={"reason": "no_live_mechanisms"},
            )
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
            if not _is_live(scope.mechanism):
                continue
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
            if not _is_live(template.mechanism):
                continue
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
            counter_example_data={
                "cause": "untriggered_detector",
                "detectors": dead,
            },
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

        Unsupported behavior / scope: meaningful on complete DEMs (raw or
        transform-produced). Not meaningful on intermediate construction states
        before logical observables are wired to data faults, or when the
        highest-index observable was dropped completely without
        ``expected_observables`` declared.
    """
    model = _semantic_view(model)
    _require_max_shown(max_shown)
    if not _has_error_mechanisms(model) or not _has_live_mechanisms(model):
        if _has_error_mechanisms(model):
            # Every line has rate 0 or flips nothing: the DEM describes no
            # noise, so it is as vacuous as one with no lines.
            return PropertyResult(
                name="observable_coverage",
                passed=False,
                severity="warning",
                status="skipped",
                message=(
                    "skipped: every error mechanism has rate 0 or flips no "
                    "target, so the DEM describes no noise and no observable can "
                    "be judged."
                ),
                counter_example="skipped: no error mechanism can fire",
                counter_example_data={"reason": "no_live_mechanisms"},
            )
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

    # A rate-0 line never flips its observable.
    covered = {
        observable
        for template in _iter_repeat_templates(model)
        if _is_live(template.mechanism)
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
            hint=(
                "Hypothesis: the OBSERVABLE_INCLUDE of a listed observable targets "
                "the wrong measurement records, or the qubits whose measurements it "
                "reads carry no noise; check both."
            ),
            counter_example_data={
                "cause": "uncovered_observable",
                "observables": uncovered,
            },
        )

    if expected is None:
        # Point to the context path that makes a
        # dropped highest-index observable visible.
        message = (
            "All declared observables are flipped by at least one error mechanism. "
            "An observable whose every mechanism was dropped is invisible in DEM "
            "text when it has the highest index; declare --context "
            "expected_observables=N to check it."
        )
    else:
        message = (
            "All declared observables are flipped by at least one error mechanism "
            f"(expected_observables={expected} declared)."
        )
    return PropertyResult(
        name="observable_coverage",
        passed=True,
        severity="error",
        message=message,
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

        Unsupported behavior / scope: meaningful on any DEM (raw or
        transform-produced); a targetless ``error(p)`` is a provable no-op,
        though hand-written or intermediate construction DEMs may carry
        intentional placeholder lines (hence ``warning``).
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
        repeat_locs = (
            [_template_location(t) for t in violating_templates]
            if _has_repeat_blocks(model)
            else None
        )
        lines = []
        for idx, mech in enumerate(violations[:max_shown]):
            line = _format_mech(mech)
            if mech.repeated_targets:
                line += " — folded from repeated targets: " + " ".join(
                    mech.repeated_targets
                )
            if repeat_locs is not None:
                line += _format_repeat_tag(repeat_locs[idx])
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
        null_data: dict[str, object] = {
            "cause": "empty_mechanism",
            "mechanisms": [_format_mech(mech) for mech in violations],
            "repeated_targets": [list(mech.repeated_targets) for mech in violations],
            "instance_count": total_instances,
        }
        if repeat_locs is not None:
            null_data["repeat_locations"] = [loc.to_dict() for loc in repeat_locs]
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
            counter_example_data=null_data,
        )

    return PropertyResult(
        name="null_mechanism",
        passed=True,
        severity="warning",
        message="No mechanism has empty detector and observable support.",
    )
