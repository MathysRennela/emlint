"""Linear-algebra checks: are the declared detectors and observables
independent over GF(2)?

A linear-algebra check treats each detector and each observable as a GF(2)
vector over the mechanisms that flip it, and computes ranks and dependencies:

- ``observable_independence``: no observable is a sum of other observables.
- ``detector_redundancy``: the number of dependent detectors matches a
  declared ``expected_redundancy``. It is ``skipped`` unless that is declared.

``linear_independence`` is a deprecated alias of ``observable_independence``;
``check_linear_independence`` stays importable with its old combined result.
"""

from __future__ import annotations

import warnings
from typing import Literal

from emlint.model import ErrorMechanism, ErrorModel
from emlint.report import PropertyResult
from emlint.checks._common import (
    _MAX_SHOWN,
    _declared_detector_ids,
    _has_error_mechanisms,
    _require_max_shown,
)
from emlint.checks._gf2 import _gf2_rank_and_dependencies
from emlint.checks._repeat import _iter_repeat_templates, _semantic_view


def check_linear_independence(
    model: ErrorModel,
    expected_redundancy: int | None = None,
    declared_profile: bool | None = None,
    allow_dependent_observables: bool = False,
    max_shown: int = _MAX_SHOWN,
) -> PropertyResult:
    """Verify observable independence and family-expected detector redundancy.

    **Deprecated parameter:** ``declared_profile`` still raises the severity of
    an observable-dependence failure to ``error``, but passing it emits a
    ``DeprecationWarning``; ``check_observable_independence`` has no such
    parameter. It will be removed in a later minor release.

    **Deprecated name:** split into ``check_observable_independence`` (default) and
    ``check_detector_redundancy`` (gated on ``expected_redundancy``).
    ``linear_independence`` is an alias of ``observable_independence`` in
    ``CHECK_ALIASES``; this function stays importable with its old result.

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
    if declared_profile is not None:
        warnings.warn(
            "check_linear_independence(declared_profile=...) is deprecated; "
            "check_observable_independence has no such parameter.",
            DeprecationWarning,
            stacklevel=2,
        )
    declared_profile = bool(declared_profile)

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
                "cause": "dependent_observable_rows",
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
                "cause": "detector_redundancy_mismatch",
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


def _observable_dependencies(
    model: ErrorModel, mechs: list[ErrorMechanism]
) -> tuple[list[int], int, list[tuple[int, frozenset[int]]]]:
    """Ordered observables, GF(2) rank and dependent rows of the observable rows."""
    ordered_obs = sorted(model.observables)
    obs_row_bits: dict[int, int] = {o: 0 for o in ordered_obs}
    for j, mech in enumerate(mechs):
        for o in mech.observables:
            if o in obs_row_bits:
                obs_row_bits[o] |= 1 << j
    rank, dependent = _gf2_rank_and_dependencies([obs_row_bits[o] for o in ordered_obs])
    return ordered_obs, rank, dependent


def check_observable_independence(
    model: ErrorModel,
    max_shown: int = _MAX_SHOWN,
    *,
    allow_dependent_observables: bool = False,
) -> PropertyResult:
    """Verify the declared logical observables are linearly independent over GF(2).

    Metric moved: degeneracy count, false confidence

        The observable half of the former ``linear_independence``. Dependent
        observables mean the declared logical qubits do not all exist (one is a
        product of others, or has no mechanism support). Real catch: a published
        circuit family (``L0`` equal to ``L1``; Stim, PyMatching and the logical error rate are
        silent). Always ``warning``: the check is a heuristic
        (``deterministic=False``), so it never escalates to ``error``.
        ``allow_dependent_observables=True`` (keyword-only) declares
        dependence structural for the code family and turns a dependent
        result into ``skipped``. Mechanisms with p = 0 never fire and are left
        out of the incidence rows, so they cannot give an observable spurious
        support. A vacuous DEM (no declared error mechanisms) returns
        ``skipped`` because incidence rank is undefined (the report discloses
        the model as vacuous).

        **Shift-invariance.** Template-local. A repeat shifts detector IDs but
        never observable IDs, so every instance of a repeat-body mechanism has
        the observable column of its template. Repeating a column changes
        neither the rank of the observable rows nor which sets of rows sum to
        zero, so the check uses one column per template
        (``_iter_repeat_templates``, which skips count-0 repeats) and its
        result equals the flattened one.

        Property: the observable-incidence rows are linearly independent over
        GF(2), unless ``allow_dependent_observables`` waives it (``skipped``).
    """
    model = _semantic_view(model)
    name = "observable_independence"
    _require_max_shown(max_shown)
    ordered_obs = sorted(model.observables)
    severity: Literal["warning"] = "warning"
    # A noiseless (vacuous) DEM gives every observable an empty row; check this
    # before flattening so huge empty RepeatBlocks skip in O(1).
    if not _has_error_mechanisms(model):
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
    # A p = 0 mechanism never fires: it gives no observable support (as in
    # Stim, which drops it), so it must not mask an unsupported observable.
    # One column per repeat-body position: observable IDs are not shifted, so
    # the other iterations would only repeat this column.
    mechs = [
        t.mechanism
        for t in _iter_repeat_templates(model)
        if t.mechanism.probability != 0.0
    ]
    if not mechs and len(ordered_obs) <= 1:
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
    ordered_obs, obs_rank, obs_dependent = _observable_dependencies(model, mechs)
    if obs_dependent and allow_dependent_observables:
        return PropertyResult(
            name=name,
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                "skipped: observable-independence deactivated "
                "(allow_dependent_observables=True); dependent observables are "
                "structural for this code family."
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
            severity=severity,
            message=(
                f"Observable rows are linearly dependent over GF(2): rank "
                f"{obs_rank} < {len(ordered_obs)} declared observables. "
                f"Dependent observables mean the DEM claims more independent "
                f"logical qubits than exist."
            ),
            counter_example="; ".join(lines),
            counter_example_data={
                "cause": "dependent_observable_rows",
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
    return PropertyResult(
        name=name,
        passed=True,
        severity=severity,
        message=(
            f"Observable rows are linearly independent over GF(2) (rank "
            f"{obs_rank} of {len(ordered_obs)})."
        ),
    )


def check_detector_redundancy(
    model: ErrorModel,
    expected_redundancy: int | None = None,
    *,
    max_shown: int = _MAX_SHOWN,
) -> PropertyResult:
    """Verify the detector redundancy matches a declared code-family expectation.

    Metric moved: redundancy count, calibration error

        The detector half of the former ``linear_independence``. Compares the
        measured redundancy |D| − rank of the detector-incidence rows with
        ``expected_redundancy`` (for example k/2 for bivariate bicycle codes,
        Rowshan arXiv:2609.39121v2, Eq. 11); a surplus or deficit is a finding.
        **Gated:** without a declared expectation the result is ``skipped``,
        never a pass, because a bare intolerance of dependent detectors is a
        family assumption, not a check. When the observable rows are dependent,
        k is over-claimed and the result is ``skipped`` too. Always
        ``warning`` (a heuristic).
        Declared-but-unreferenced detectors enter |D| as surplus redundancy.
        Mechanisms with p = 0 never fire and are left out of the incidence
        rows. ``max_shown`` (keyword-only) caps the dependent detectors the
        counter-example names (each as ``D<i> = D<j> + ...``).

        **Shift-invariance.** Not template-local: the check evaluates
        ``model.flattened()``.

        Property: |D| − rank(detector rows) = ``expected_redundancy``.
    """
    model = _semantic_view(model)
    name = "detector_redundancy"
    _require_max_shown(max_shown)
    if expected_redundancy is None:
        return PropertyResult(
            name=name,
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                "skipped: detector_redundancy needs a declared family expectation "
                "(expected_redundancy, e.g. k/2 for bivariate bicycle codes); a "
                "bare intolerance of detector dependence is a family assumption, "
                "not a check."
            ),
            counter_example="skipped: no declared family expectation",
            counter_example_data={"reason": "no_expected_redundancy"},
        )
    if (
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
    # p = 0 mechanisms never fire and contribute no incidence (as in Stim).
    mechs = [m for m in model.flattened() if m.probability != 0.0]
    if not mechs:
        return PropertyResult(
            name=name,
            passed=False,
            severity="warning",
            status="skipped",
            message="skipped: no error mechanisms; incidence rank is undefined.",
            counter_example="skipped: no error mechanisms; incidence rank undefined",
            counter_example_data={"reason": "no_mechanisms"},
        )
    ordered_obs, obs_rank, obs_dependent = _observable_dependencies(model, mechs)
    if obs_dependent:
        return PropertyResult(
            name=name,
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                f"skipped: the observable rows are dependent (rank {obs_rank} < "
                f"{len(ordered_obs)}), so k is over-claimed and no family "
                "expectation is trustworthy; see observable_independence."
            ),
            counter_example="skipped: dependent observables over-claim k",
            counter_example_data={
                "reason": "dependent_observables",
                "observable_rank": obs_rank,
                "declared_observables": len(ordered_obs),
            },
        )
    severity: Literal["warning"] = "warning"
    declared_detectors = _declared_detector_ids(model, mechs)
    det_row_bits: dict[int, int] = {d: 0 for d in declared_detectors}
    for j, mech in enumerate(mechs):
        for d in mech.detectors:
            if d in det_row_bits:
                det_row_bits[d] |= 1 << j
    det_ids = sorted(det_row_bits)
    det_rows = [det_row_bits[d] for d in det_ids]
    det_rank, det_dependent = _gf2_rank_and_dependencies(det_rows)
    redundancy = len(det_rows) - det_rank
    if redundancy != expected_redundancy:
        delta = redundancy - expected_redundancy
        direction = "surplus" if delta > 0 else "deficit"
        dependency_parts = [
            f"D{det_ids[i]} = "
            + (
                " + ".join(f"D{det_ids[j]}" for j in sorted(combo))
                or "0 (flipped by no mechanism)"
            )
            for i, combo in det_dependent[:max_shown]
        ]
        dependency_note = (
            "; dependent detectors: " + ", ".join(dependency_parts)
            if dependency_parts
            else ""
        )
        if len(det_dependent) > max_shown:
            dependency_note += f" (and {len(det_dependent) - max_shown} more)"
        return PropertyResult(
            name=name,
            passed=False,
            severity=severity,
            message=(
                f"Detector redundancy {redundancy} (|D|={len(det_rows)}, "
                f"rank={det_rank}) deviates from the declared family "
                f"expectation {expected_redundancy} by {abs(delta)} "
                f"({direction}). A surplus means some detectors are linear "
                "combinations of others, a deficit that expected checks are missing."
            ),
            counter_example=(
                f"redundancy |D| - rank = {redundancy}, expected "
                f"{expected_redundancy} ({direction} {abs(delta)}){dependency_note}"
            ),
            hint=(
                "Hypothesis: a detector is declared twice or compares a redundant "
                "pair (surplus), or expected checks are missing (deficit); inspect "
                + (
                    "the listed dependent detectors and the code family's checks. "
                    if dependency_parts
                    else "the code family's checks. "
                )
                + "If the family really has this redundancy, correct "
                "expected_redundancy."
            ),
            counter_example_data={
                "cause": "detector_redundancy_mismatch",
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
            f"Detector redundancy {redundancy} matches the declared family "
            "expectation."
        ),
    )
