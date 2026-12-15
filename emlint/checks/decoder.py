"""Decoder-compatibility checks: can a given kind of decoder take the model?

A decoder-compatibility check asks whether the model meets the input
requirements of a class of decoders, rather than whether it is correct:

- ``mechanism_arity``: every mechanism, or every component of a decomposed
  mechanism, has at most ``max_check_weight`` (default 2) detector targets,
  as a matching (graph-like) decoder requires. Opt-in.
"""

from __future__ import annotations

from emlint.model import ErrorMechanism, ErrorModel
from emlint.report import PropertyResult
from emlint.checks._common import _MAX_SHOWN, _format_mech, _require_max_shown
from emlint.checks._repeat import (
    _format_repeat_tag,
    _has_repeat_blocks,
    _iter_repeat_templates,
    _template_location,
    _template_multiplicity,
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
        evaluates one template per repeat-body position
        (``_iter_repeat_templates``), without expanding repeats, and reports the
        instance at the first iteration; counts and the histogram weight each
        template by its number of instances. The verdict equals the flattened
        one.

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
    templates = _iter_repeat_templates(model)
    arities = [_component_arity(t.mechanism) for t in templates]
    max_arity = max(arities) if arities else 0
    max_folded_arity = max((len(t.mechanism.detectors) for t in templates), default=0)
    histogram: dict[int, int] = {}
    for template, arity in zip(templates, arities):
        histogram[arity] = histogram.get(arity, 0) + _template_multiplicity(template)
    offending = [
        template
        for template, arity in zip(templates, arities)
        if arity > max_check_weight
    ]
    # One witness per repeat-body position, at its first iteration.
    hyperedges = [t.mechanism.shifted(t.absolute_start) for t in offending]
    instance_count = sum(_template_multiplicity(t) for t in offending)

    offending_detector_sets = [sorted(mech.detectors) for mech in hyperedges]
    offending_components = [
        [sorted(component) for component in _detector_components(mech)]
        for mech in hyperedges
    ]
    affected_observables = sorted({o for mech in hyperedges for o in mech.observables})

    if hyperedges:
        repeat_locs = (
            [_template_location(t) for t in offending]
            if _has_repeat_blocks(model)
            else None
        )
        lines = []
        for idx, mech in enumerate(hyperedges[:max_shown]):
            arity = _component_arity(mech)
            repeated_note = (
                f" (source instruction repeats {' '.join(mech.repeated_targets)}; "
                "shown after the repeats cancel, arity counts every raw target)"
                if mech.repeated_targets
                else ""
            )
            if mech.decomposition_hints:
                detail = f"{repeated_note} has an arity-{arity} component"
            else:
                detail = f"{repeated_note} has arity {arity}"
            tag = (
                _format_repeat_tag(repeat_locs[idx]) if repeat_locs is not None else ""
            )
            lines.append(
                f"{_format_mech_components(mech)}{detail} "
                f"(max allowed: {max_check_weight}){tag}"
            )
        if len(hyperedges) > max_shown:
            lines.append(f"(and {len(hyperedges) - max_shown} more)")
        counter = "; ".join(lines)
        locations = (
            f" across {len(hyperedges)} distinct location(s)"
            if instance_count != len(hyperedges)
            else ""
        )
        arity_data: dict[str, object] = {
            "cause": "non_graphlike_mechanism",
            "max_arity": max_arity,
            "max_folded_arity": max_folded_arity,
            "hyperedge_count": instance_count,
            "location_count": len(hyperedges),
            "offending_detector_sets": offending_detector_sets,
            "offending_components": offending_components,
            "offending_component_target_counts": [
                list(_component_detector_target_counts(mech)) for mech in hyperedges
            ],
            "affected_observables": affected_observables,
            "arity_histogram": histogram,
            "mechanisms": [_format_mech_components(m) for m in hyperedges],
        }
        if repeat_locs is not None:
            arity_data["repeat_locations"] = [loc.to_dict() for loc in repeat_locs]
        return PropertyResult(
            name="mechanism_arity",
            passed=False,
            severity="warning",
            message=(
                f"Found {instance_count} mechanism(s){locations} with component "
                f"arity > {max_check_weight}. Max observed component "
                f"arity: {max_arity} (max XOR-fold arity: {max_folded_arity})."
                + (
                    " Matching decoders (for example PyMatching) need mechanisms with "
                    "at most 2 detectors per component and will reject or approximate "
                    "these."
                    if max_arity > 2
                    else ""
                )
            ),
            counter_example=counter,
            hint=(
                "Hypothesis: the DEM was exported without decomposition; re-export "
                "it with decompose_errors=True, or use a hypergraph decoder."
                + (
                    " A source instruction repeats a target: check whether "
                    "the producer meant the repetition."
                    if any(mech.repeated_targets for mech in hyperedges)
                    else ""
                )
            ),
            counter_example_data=arity_data,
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
