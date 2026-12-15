"""Signature checks: do distinct mechanisms collide on what they flip?

A mechanism's signature is the pair (detectors it triggers, observables it
flips). A signature check compares signatures across mechanisms, and across
repeat iterations (cross-scope), to find mechanisms a decoder cannot tell
apart:

- ``duplicates``: two mechanisms share a full signature, or a mechanism
  repeats a target inside itself.
- ``correctability``: two mechanisms trigger the same detectors but flip
  different observables, so one syndrome has two logical outcomes.
"""

from __future__ import annotations

from typing import Any

from emlint.model import ErrorModel
from emlint.report import PropertyResult
from emlint.checks._common import (
    _MAX_SHOWN,
    _det_label,
    _format_mech,
    _repeated_target_failure,
    _require_max_shown,
)
from emlint.checks._repeat import (
    _cross_scope_reduction,
    _decompositions_per_signature,
    _effective_signature_states,
    _format_repeat_tag,
    _has_overlapping_components,
    _has_repeat_blocks,
    _iter_repeat_templates,
    _locate_signature_locations,
    _semantic_view,
    _template_location,
    _template_multiplicity,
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

        **Two findings, two severities.** A target repeated
        inside one mechanism (``error(p) D0 D0``) is a ``warning``: DEM readers
        disagree on it. A signature shared by distinct mechanisms, with no
        repeated target, is reported at ``info``, which never changes the exit
        code: Stim does not fuse equal signatures across ``REPEAT`` blocks or
        decomposition variants, so the collision is usually benign. When both
        are present the result is a ``warning`` and carries both findings.

        Property: ∀m, m' ∈ mechanisms, m ≠ m' → (det(m), obs(m)) ≠ (det(m'), obs(m'))
                  i.e., the signature map m ↦ (det(m), obs(m)) is injective.
    """
    _require_max_shown(max_shown)
    has_repeats = _has_repeat_blocks(model)
    # One witness per repeat template (its first iteration, shifted), counted
    # once per iteration: a repeated target inside REPEAT 5 is five instances.
    repeated_templates = [
        template
        for template in _iter_repeat_templates(model)
        if template.mechanism.repeated_targets
    ]
    repeated = [t.mechanism.shifted(t.absolute_start) for t in repeated_templates]
    repeated_instances = sum(_template_multiplicity(t) for t in repeated_templates)
    rep_locs = (
        [_template_location(t) for t in repeated_templates]
        if has_repeats and repeated_templates
        else None
    )
    rep_tags = (
        [_format_repeat_tag(loc) for loc in rep_locs] if rep_locs is not None else None
    )
    rep_loc_dicts = (
        [loc.to_dict() for loc in rep_locs] if rep_locs is not None else None
    )
    reduction = _cross_scope_reduction(model)
    duplicates = {
        signature: (state[0], state[1], state[2])
        for signature, state in reduction.signature_states.items()
        if state[0] > 1 and state[2] is not None
    }
    if not duplicates:
        if repeated:
            return _repeated_target_failure(
                repeated,
                max_shown,
                instances=repeated_instances,
                repeat_locations=rep_loc_dicts,
                repeat_tags=rep_tags,
            )
        return PropertyResult(
            name="duplicates",
            passed=True,
            severity="warning",
            message="No duplicate mechanism signatures found.",
        )
    decomps = _decompositions_per_signature(model, duplicates.keys())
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
            return _repeated_target_failure(
                repeated,
                max_shown,
                skipped_all_decomposed,
                instances=repeated_instances,
                repeat_locations=rep_loc_dicts,
                repeat_tags=rep_tags,
            )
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
    dup_repeat_locs: list[dict[str, list[int]]] | None = None
    if has_repeats:
        all_dup_sigs = list(failing_duplicates)
        located_dups = _locate_signature_locations(
            model, all_dup_sigs, max_per_signature=2
        )
        dup_repeat_locs = []
        annotated_lines: list[str] = []
        for idx, (sig_key, group) in enumerate(zip(all_dup_sigs, groups)):
            entries = located_dups.get(sig_key, [])
            unique_locs = list(dict.fromkeys(loc for _m, loc in entries))
            loc_dicts = [loc.to_dict() for loc in unique_locs]
            if loc_dicts:
                group["repeat_locations"] = loc_dicts
                dup_repeat_locs.extend(loc_dicts)
            if idx < len(lines):
                if unique_locs:
                    tag = " [" + ", ".join(loc.format() for loc in unique_locs) + "]"
                    annotated_lines.append(lines[idx] + tag)
                else:
                    annotated_lines.append(lines[idx])
        lines = annotated_lines
    counter = "\n".join(lines[:max_shown])
    if len(failing_duplicates) > max_shown:
        counter += f"\n(and {len(failing_duplicates) - max_shown} more)"
    if repeated:
        repeated_lines = [
            f"error({mech.probability}) repeats {' '.join(mech.repeated_targets)}"
            + (rep_tags[idx] if rep_tags is not None else "")
            for idx, mech in enumerate(repeated[:max_shown])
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
            f" {mixed_groups * reduction.multiplicity} of "
            f"{total_duplicate_signatures} group(s) are mixed "
            f"(mechanisms with different decomposition structures share only "
            f"the merged signature — distinct fault paths, not true duplicates)."
        )
    skipped_clause = ""
    if skipped_all_decomposed:
        skipped_clause = (
            f" {skipped_all_decomposed * reduction.multiplicity} all-decomposed "
            f"group(s) were treated as "
            f"intentional multi-decomposition and do not fail by default; pass "
            f"flag_mixed_decompositions=True to audit them."
        )
    repeat_clause = ""
    if repeated:
        repeat_clause = (
            f" Additionally, {repeated_instances} mechanism instance(s) repeat a target "
            f"inside one instruction; the parity fold cancels the repetition, "
            f"but not every DEM reader agrees on that reading."
        )
    # Cross-mechanism collisions alone are informational (exit-neutral); a
    # repeated target inside one mechanism keeps the result at warning.
    result = PropertyResult(
        name="duplicates",
        passed=False,
        severity="warning" if repeated else "info",
        message=(
            f"Found {total_duplicate_signatures} duplicate mechanism signature(s) "
            f"across {len(failing_duplicates)} distinct location(s). Distinct fault "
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
            + (
                ""
                if repeated
                else " Reported at info severity: a signature collision alone "
                "does not change the exit code."
            )
        ),
        counter_example=counter,
        counter_example_data={
            "cause": (
                "repeated_target_and_duplicate_signature"
                if repeated
                else "duplicate_signature_across_mechanisms"
            ),
            "mechanisms": all_dup_mechs,
            "signature_count": total_duplicate_signatures,
            # Repeat-body positions, as in correctability and detectability;
            # signature_count counts every instance.
            "location_count": len(failing_duplicates),
            "mixed_group_count": mixed_groups * reduction.multiplicity,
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
            **(
                {"repeated_target_repeat_locations": rep_loc_dicts}
                if rep_loc_dicts is not None
                else {}
            ),
            **(
                {"repeat_locations": dup_repeat_locs}
                if has_repeats and dup_repeat_locs
                else (
                    {"repeat_locations": rep_loc_dicts}
                    if rep_loc_dicts is not None
                    else {}
                )
            ),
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
    repeated = data.get("repeated_target_mechanisms") or []
    result.message = (
        f"Found {total} duplicate mechanism signature(s) across "
        f"{locations} distinct location(s). {_DUPLICATES_CLAIMS[dem_assembly]} "
    )
    if dem_assembly != "monolithic":
        result.message += (
            "Duplicate probabilities should be XOR-folded as "
            "p_eff = p1*(1-p2) + p2*(1-p1) (iterated for 3+), not left as "
            "separate entries."
        )
    # The repeated-target finding is independent of how the DEM was
    # assembled: it keeps its clause (and the warning severity) under both
    # declarations.
    repeat_clause = (
        f" Additionally, {len(repeated)} mechanism(s) repeat a target inside "
        f"one instruction; the parity fold cancels the repetition, but not "
        f"every DEM reader agrees on that reading."
        if repeated
        else ""
    )
    result.message = result.message.rstrip() + repeat_clause
    if dem_assembly == "monolithic":
        result.hint = (
            "Hypothesis: distinct fault paths legitimately share this "
            "signature on a declared monolithic DEM; confirm no assembly "
            "step duplicated a mechanism, then treat the signature collision "
            "as informational."
            + (
                " The repeated-target mechanisms are not covered by that: "
                "re-export the DEM from a producer that XOR-folds repeated "
                "targets, or delete the duplicate target."
                if repeated
                else ""
            )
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
        their repeat block path and iteration (``_locate_signature_locations``).

        Property: ∀m, m' ∈ mechanisms, det(m) = det(m') → obs(m) = obs(m')
                  equivalently: the map det(m) ↦ obs(m) is well-defined (functional)
                  on the image of the syndrome map.

        Relationship to check_duplicates: mechanisms that share a full
        (detectors, observables) signature — i.e. duplicates — contribute only one
        observable set to a syndrome and are therefore not flagged here. Use
        check_duplicates to detect them.

        Scope: this check compares mechanisms in pairs. Two mechanisms with the same
        syndrome and different observable effects are exactly a co-occurring pair
        whose combined syndrome is trivial while its observable effect is not (an
        undetectable logical of weight 2), so such pairs are found. Combinations of
        three or more mechanisms are not examined: that is the code distance problem
        (``distance``), NP-hard in general.

        Scope: this check establishes that the syndrome-to-observable map is functional
        over the mechanisms listed in the DEM. It does not establish that those
        mechanisms span the physical process. If a single physical fault has been split
        into independent DEM entries that in reality co-occur, the conflict it creates
        is absent from the DEM and from this check.

        Note on decomposed mechanisms: syndromes are compared using the union over
        ``^``-decomposition components (the decoder-facing view), not the raw
        XOR-folded target list, matching how sinter/pymatching consume components.

        Unsupported behavior / scope: meaningful on decoder-facing DEMs (raw or
        transform-produced). Not meaningful on intermediate construction states
        where degeneracy-breaking or boundary mechanisms are not yet present.
    """
    has_repeats = _has_repeat_blocks(model)
    orig_model = model
    model = _semantic_view(model)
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

    def _live_signature(sig: tuple[frozenset[int], frozenset[int]]) -> bool:
        # A signature whose lines all have rate 0, or that flips nothing, is
        # no fault: it cannot form a conflict.
        if not (sig[0] or sig[1]):
            return False
        state = reduction.signature_states.get(sig)
        if state is None:
            return True
        _count, folded, rates = state
        return any(r != 0.0 for r in (rates if rates is not None else [folded]))

    conflicts = {
        dets: live
        for dets, obs_set in reduction.conflicts.items()
        if len(live := {obs for obs in obs_set if _live_signature((dets, obs))}) > 1
    }
    # The comparison above uses the decoder-facing union of ^ components. What
    # a mechanism flips is the XOR of its components; the two differ only when
    # components overlap (Stim never writes that). Then a pair with equal
    # effective detector sets and different observables, a weight-2
    # undetectable logical, can hide behind different unions. Compare
    # effective sets too.
    hidden: dict[frozenset[int], set[frozenset[int]]] = {}
    if _has_overlapping_components(model):
        by_dets: dict[frozenset[int], set[frozenset[int]]] = {}
        for (dets, obs), (_n, _f, rates) in _effective_signature_states(model).items():
            if (dets or obs) and any(r != 0.0 for r in rates):
                by_dets.setdefault(dets, set()).add(obs)
        hidden = {
            dets: obs_sets
            for dets, obs_sets in by_dets.items()
            if len(obs_sets) > 1 and dets not in conflicts
        }
    if hidden and not conflicts:
        lines = [
            "effective syndrome {"
            + (
                " ".join(_det_label(d, model.detector_coords) for d in sorted(dets))
                or "(no detectors)"
            )
            + "} maps to observable sets "
            + ", ".join(
                "{" + " ".join(f"L{o}" for o in sorted(obs)) + "}"
                for obs in sorted(obs_sets, key=lambda o: sorted(o))
            )
            for dets, obs_sets in list(hidden.items())[:max_shown]
        ]
        counter = "; ".join(lines)
        if len(hidden) > max_shown:
            counter += f" (and {len(hidden) - max_shown} more)"
        return PropertyResult(
            name="correctability",
            passed=False,
            severity="warning",
            message=(
                f"Found {len(hidden)} syndrome(s) that map to more than one "
                "distinct observable set once each mechanism's ^ components are "
                "XOR-folded into the targets it actually flips. Overlapping "
                "components hide them from the decoder-facing comparison, which "
                "uses the union of components. A pair with equal effective "
                "syndromes and different observables flips no detector together "
                "but flips an observable: a weight-2 undetectable logical."
            ),
            counter_example=counter,
            counter_example_data={
                "cause": "overlapping_components_hide_conflict",
                "effective_set_conflicts": [
                    {
                        "syndrome": sorted(dets),
                        "observable_sets": [
                            sorted(obs)
                            for obs in sorted(obs_sets, key=lambda o: sorted(o))
                        ],
                    }
                    for dets, obs_sets in hidden.items()
                ],
                "total_conflicts": len(hidden),
            },
        )
    # A conflict occurs when a syndrome (detector set) maps to more than one distinct observable set,
    # i.e. there exist at least two mechanisms m and m' such that det(m) = det(m') but obs(m) ≠ obs(m').
    if conflicts:
        shown_conflicts = list(conflicts.items())[:max_shown]
        signatures = {
            (dets, obs) for dets, obs_set in shown_conflicts for obs in obs_set
        }
        raw_origins = _locate_signature_locations(
            model,
            signatures,
            max_per_signature=max_shown + 1,
            live_only=True,
            source_model=orig_model,
        )
        per_sig_truncated = any(len(v) > max_shown for v in raw_origins.values())
        origins = {sig: entries[:max_shown] for sig, entries in raw_origins.items()}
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
            if has_repeats:
                witness_text = ", ".join(
                    f"{_format_witness_mechanism(mech)}{_format_repeat_tag(loc)}"
                    for obs in sorted(obs_set, key=lambda s: sorted(s))
                    for mech, loc in origins.get((dets, obs), [])
                )
            else:
                witness_text = ", ".join(
                    f"{_format_witness_mechanism(mech)} (iteration {loc.iteration or (0,)})"
                    for obs in sorted(obs_set, key=lambda s: sorted(s))
                    for mech, loc in origins.get((dets, obs), [])
                )
            lines.append(
                f"syndrome {{{det_str}}} maps to observable sets {obs_variants}"
                + (f"; witnesses: {witness_text}" if witness_text else "")
            )
        counter = "; ".join(lines)
        if len(conflicts) > max_shown:
            counter += f" (and {len(conflicts) - max_shown} more)"
        decomps = _decompositions_per_signature(
            model,
            {(dets, obs) for dets, obs_set in conflicts.items() for obs in obs_set},
        )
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
                (
                    {
                        "mechanism": _format_witness_mechanism(mech),
                        "block_path": list(loc.block_path),
                        "iteration": list(loc.iteration),
                    }
                    if has_repeats
                    else {
                        "mechanism": _format_witness_mechanism(mech),
                        "iteration": list(loc.iteration),
                    }
                )
                for obs in sorted(obs_set, key=lambda s: sorted(s))
                for mech, loc in origins.get((dets, obs), [])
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
                # Inherent cases: same verdict, the message says what the finding implies.
                f" When neither mechanism of a conflicting pair is "
                f"^-decomposed (or each one's components are disjoint), the "
                f"pair's XOR flips no detector but flips an observable: it is a "
                f"weight-2 undetectable logical, so the DEM's distance is at "
                f"most 2, which is inherent to a distance-2 code, not a defect "
                f"of the DEM. A decomposed mechanism is compared by the union "
                f"of its components, so its conflict does not by itself bound "
                f"the distance; and a distance-2 code does not always fire "
                f"here."
            ),
            counter_example=counter,
            counter_example_data={
                "cause": "same_syndrome_disagreeing_observables",
                "conflicts": conflicts_list,
                "total_conflicts": total_conflicts,
                "mixed_conflict_count": mixed_conflicts * reduction.multiplicity,
                "witnesses_truncated": len(conflicts) > max_shown or per_sig_truncated,
                **(
                    {
                        "effective_set_conflicts": [
                            {
                                "syndrome": sorted(dets),
                                "observable_sets": [
                                    sorted(obs)
                                    for obs in sorted(obs_sets, key=lambda o: sorted(o))
                                ],
                            }
                            for dets, obs_sets in hidden.items()
                        ]
                    }
                    if hidden
                    else {}
                ),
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
