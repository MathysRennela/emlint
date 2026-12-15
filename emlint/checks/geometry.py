"""Geometry checks: are mechanisms local in space and time?

A geometry check reads the detector coordinates the model declares and asks
whether each mechanism stays within the extent a fault should have:

- ``mechanism_time_span``: no mechanism's detectors span more rounds than
  ``max_span`` along the declared round axis. It is ``skipped`` unless
  ``round_axis`` is declared.

``hook_errors`` and ``temporal_span`` are deprecated aliases that run one class
of ``mechanism_time_span`` each.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Literal

from emlint.model import ErrorModel
from emlint.report import PropertyResult
from emlint.checks._common import _MAX_SHOWN, _declared_detector_ids, _require_max_shown
from emlint.checks._repeat import (
    RepeatIndex,
    RepeatLocation,
    _format_repeat_tag,
    _has_repeat_blocks,
    _is_live,
    _repeat_local_weighted_indexed,
    _semantic_view,
    build_repeat_index,
)

_COVERAGE_INCONCLUSIVE_RATIO = 0.5


def _spatial_distance(
    left: tuple[float, ...], right: tuple[float, ...]
) -> float | None:
    """Return the Euclidean distance over every spatial coordinate.

    ``left``/``right`` are the spatial components of two detector
    coordinates (i.e. with the round axis already removed); at least two
    spatial dimensions, the same number on both sides, are required to
    establish locality. Every spatial component counts, so detectors that
    differ only in a third spatial axis are not reported as co-located.
    """
    if len(left) < 2 or len(right) < 2 or len(left) != len(right):
        return None
    return math.dist(left, right)


def _coverage_disclosure(examined: int, unexamined: int) -> tuple[str, bool]:
    """Return (disclosure_suffix, is_inconclusive) for partial coordinate coverage."""
    if unexamined <= 0:
        return "", False
    total = examined + unexamined
    suffix = (
        f" {unexamined} of {total} checkable mechanism(s) unexamined "
        f"due to missing or non-finite detector coordinates."
    )
    if unexamined / total > _COVERAGE_INCONCLUSIVE_RATIO:
        return suffix, True
    return suffix, False


def _inconclusive_coverage_result(
    name: str, examined: int, unexamined: int
) -> PropertyResult:
    """Build the shared inconclusive result for too-partial coordinate coverage.

    ``warning``: ``mechanism_time_span`` is a heuristic (non-deterministic)
    check, so its inconclusive results never carry ``error`` severity.
    """
    return PropertyResult(
        name=name,
        passed=False,
        severity="warning",
        status="inconclusive",
        message="inconclusive: coordinate coverage too partial to audit.",
        counter_example=(
            f"{unexamined} of {examined + unexamined} checkable mechanism(s) "
            f"unexamined due to missing or non-finite detector coordinates."
        ),
        counter_example_data={"examined": examined, "unexamined": unexamined},
    )


@dataclass(frozen=True)
class _TimeSpanRecord:
    """One mechanism flagged by a time-span class, keyed for the merge."""

    probability: float
    detectors: tuple[int, ...]
    span: float
    spatial_distance: float | None
    repeat_location: RepeatLocation | None = None


# The two classes of mechanism_time_span, in report order.
_TIME_SPAN_CLASSES: tuple[str, ...] = ("local", "bulk")


def _time_span_argument_error(
    name: str,
    *,
    max_span: object,
    round_axis: object,
    max_weight: object = None,
    max_spatial_distance: object = None,
) -> PropertyResult | None:
    """Return the ``skipped`` result for an invalid time-span argument, or None.

    ``max_weight`` and ``max_spatial_distance`` are validated only when given
    (the ``local`` class reads them); the order of the checks is the order the
    pre-merge checks used, so their skip messages are unchanged.
    """

    def _skip(message: str, counter: str, data: dict[str, object]) -> PropertyResult:
        return PropertyResult(
            name=name,
            passed=False,
            severity="warning",
            status="skipped",
            message="skipped: " + message,
            counter_example=counter,
            counter_example_data=data,
        )

    if max_weight is not None and (
        isinstance(max_weight, bool)
        or not isinstance(max_weight, int)
        or max_weight < 2
    ):
        return _skip(
            "max_weight must be an integer >= 2 "
            f"(got {max_weight!r}); weight-1 mechanisms have no spatial "
            "separation to audit.",
            f"invalid max_weight: {max_weight!r}",
            {"max_weight": max_weight},
        )
    if isinstance(max_span, bool) or not isinstance(max_span, int) or max_span < 0:
        return _skip(
            f"max_span must be a non-negative integer (got {max_span!r}).",
            f"invalid max_span: {max_span!r}",
            {"max_span": max_span},
        )
    if max_spatial_distance is not None and (
        isinstance(max_spatial_distance, bool)
        or not isinstance(max_spatial_distance, (int, float))
        or not math.isfinite(max_spatial_distance)
        or max_spatial_distance <= 0
    ):
        return _skip(
            "max_spatial_distance must be a positive number "
            f"(got {max_spatial_distance!r}).",
            f"invalid max_spatial_distance: {max_spatial_distance!r}",
            {"max_spatial_distance": max_spatial_distance},
        )
    if isinstance(round_axis, bool) or not isinstance(round_axis, int):
        return _skip(
            f"round_axis must be an integer (got {round_axis!r}).",
            f"invalid round_axis: {round_axis!r}",
            {"round_axis": round_axis},
        )
    return None


def _round_axis_hint(round_axis: int, name: str) -> str:
    """Axis sentence of the time-span hints: names the axis that was read and
    suggests only other axes (never re-running with the one already used)."""
    source = (
        f"the declared round axis round_axis={round_axis}"
        if name == "mechanism_time_span"
        else f"round_axis={round_axis} (the argument of {name}, default -1)"
    )
    layouts = [
        (-1, "Stim's generated circuits put the round on the last coordinate"),
        (0, "qLDPC's (round, basis, check_idx) layout puts it on the first"),
    ]
    others = [
        f"{text} (round_axis={axis})" for axis, text in layouts if axis != round_axis
    ]
    return (
        f"The round/time coordinate was read from {source}. If your circuit "
        "producer puts the round index on another axis ("
        + "; ".join(others)
        + "), declare that axis with --context round_axis=<index>."
    )


def _local_time_span(
    model: ErrorModel,
    max_span: int,
    max_spatial_distance: float,
    max_weight: int,
    max_shown: int,
    round_axis: int,
    name: str,
    records: list[_TimeSpanRecord],
    repeat_index: RepeatIndex | None = None,
) -> PropertyResult:
    """Flag local mechanisms spanning too many measurement rounds (``local`` class).

    Returns the result named *name* and appends one record per flagged
    mechanism to *records*, for ``mechanism_time_span`` to merge with the
    ``bulk`` class.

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

    invalid = _time_span_argument_error(
        name,
        max_span=max_span,
        round_axis=round_axis,
        max_weight=max_weight,
        max_spatial_distance=max_spatial_distance,
    )
    if invalid is not None:
        return invalid

    if not model.detector_coords:
        return PropertyResult(
            name=name,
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
            name=name,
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
    violation_lines: list[str] = []
    repeat_locs: list[RepeatLocation] = []
    examined = 0
    unexamined = 0
    any_in_scope = False
    # Weighted by the flattened instances a collapsed zero-stride mechanism
    # stands for, so the coverage ratio and disclosure match the flattened model.
    for mech, weight, flat_idx in _repeat_local_weighted_indexed(model):
        if not _is_live(mech):
            continue  # a rate-0 line never fires
        detectors = sorted(mech.detectors)
        if len(detectors) < 2 or len(detectors) > max_weight:
            continue
        any_in_scope = True
        coords = [model.detector_coords.get(d) for d in detectors]
        present_coords = [c for c in coords if c]
        if len(present_coords) != len(coords):
            unexamined += weight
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
            unexamined += weight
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
        examined += weight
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
            loc = repeat_index.locate(flat_idx) if repeat_index is not None else None
            tag = _format_repeat_tag(loc) if loc is not None else ""
            if loc is not None:
                repeat_locs.append(loc)
            base_line = (
                f"error({mech.probability}) {det_str} has "
                f"spatial distance {max_spatial:g} and temporal span {span:g} "
                f"(max allowed: {max_span})"
            )
            violations.append(base_line)
            violation_lines.append(base_line + tag)
            records.append(
                _TimeSpanRecord(
                    mech.probability, tuple(detectors), span, max_spatial, loc
                )
            )

    disclosure, too_partial = _coverage_disclosure(examined, unexamined)
    if examined == 0 and unexamined == 0 and any_in_scope:
        return PropertyResult(
            name=name,
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                "skipped: no mechanism had all endpoints with a coordinate on "
                f"round_axis={round_axis} and at least two other coordinates; "
                "locality cannot be established."
            ),
            counter_example=(
                "skipped: no mechanism had all endpoints with a coordinate on "
                f"round_axis={round_axis} and at least two other coordinates"
            ),
            counter_example_data={
                "reason": "insufficient_coords",
                "examined": examined,
                "unexamined": unexamined,
            },
        )
    if violations:
        return PropertyResult(
            name=name,
            passed=False,
            severity="warning",
            message=(
                f"Found {len(violations)} local hook error(s) "
                f"(weights 2..{max_weight})." + disclosure
            ),
            counter_example="; ".join(violation_lines[:max_shown])
            + (
                f" (and {len(violation_lines) - max_shown} more)"
                if len(violation_lines) > max_shown
                else ""
            ),
            counter_example_data={
                "cause": "local_time_span_exceeded",
                "mechanisms": violations,
                "examined": examined,
                "unexamined": unexamined,
                "max_weight": max_weight,
                **(
                    {"repeat_locations": [loc.to_dict() for loc in repeat_locs]}
                    if repeat_locs
                    else {}
                ),
            },
            hint=(
                "Hypothesis: a cross-round, spatially separated mechanism can "
                "indicate a genuine hook error or a coordinate-axis mismatch. "
                + _round_axis_hint(round_axis, name)
            ),
        )

    if too_partial:
        return _inconclusive_coverage_result(name, examined, unexamined)

    return PropertyResult(
        name=name,
        passed=True,
        severity="warning",
        message=f"No local hook errors detected (weights 2..{max_weight})."
        + disclosure,
    )


def _bulk_time_span(
    model: ErrorModel,
    max_span: int,
    max_shown: int,
    round_axis: int,
    name: str,
    records: list[_TimeSpanRecord],
    repeat_index: RepeatIndex | None = None,
) -> PropertyResult:
    """Flag long temporal spans whose endpoints are both in the bulk (``bulk`` class).

    Returns the result named *name* and appends one record per flagged
    mechanism to *records*, for ``mechanism_time_span`` to merge with the
    ``local`` class.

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
    invalid = _time_span_argument_error(name, max_span=max_span, round_axis=round_axis)
    if invalid is not None:
        return invalid
    if not model.detector_coords:
        return PropertyResult(
            name=name,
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
            name=name,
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
    every_weighted = list(_repeat_local_weighted_indexed(model))
    # The detector universe includes detectors only dead lines touch; the
    # spans are judged on live lines only (a rate-0 line never fires).
    declared_detectors = _declared_detector_ids(
        model, [m for m, _, _ in every_weighted]
    )
    local_weighted = [
        (mech, weight, flat_idx)
        for mech, weight, flat_idx in every_weighted
        if _is_live(mech)
    ]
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
            name=name,
            passed=False,
            severity="warning",
            status="inconclusive",
            message=(
                "inconclusive: boundary rounds cannot be established reliably "
                "because declared detector(s) lack finite coordinates: "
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
            name=name,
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
    # Per-detector round coordinate, computed once instead of once per
    # mechanism. A detector is absent when it has no (or empty) coordinates,
    # a non-finite/non-numeric coordinate value, or no value on the round
    # axis; any such detector makes a mechanism unexamined, exactly as the
    # per-mechanism tests did.
    round_time: dict[int, float] = {}
    for detector, c in model.detector_coords.items():
        if not c or not all(
            isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
            for v in c
        ):
            continue
        idx = round_axis if round_axis >= 0 else len(c) + round_axis
        if 0 <= idx < len(c):
            round_time[detector] = c[idx]
    violations: list[str] = []
    violation_lines: list[str] = []
    repeat_locs: list[RepeatLocation] = []
    examined = 0
    unexamined = 0
    for mech, weight, flat_idx in local_weighted:
        if len(mech.detectors) < 2:
            continue  # no span is possible for a single-detector mechanism
        mech_times = [round_time[d] for d in mech.detectors if d in round_time]
        if len(mech_times) != len(mech.detectors):
            unexamined += weight
            continue
        examined += weight
        if any(t <= boundary_min or t >= boundary_max for t in mech_times):
            continue
        span = max(mech_times) - min(mech_times)
        if span > max_span:
            detectors = " ".join(f"D{d}" for d in sorted(mech.detectors))
            loc = repeat_index.locate(flat_idx) if repeat_index is not None else None
            tag = _format_repeat_tag(loc) if loc is not None else ""
            if loc is not None:
                repeat_locs.append(loc)
            base_line = (
                f"error({mech.probability}) {detectors} has bulk temporal "
                f"span {span:g} (max allowed: {max_span})"
            )
            violations.append(base_line)
            violation_lines.append(base_line + tag)
            records.append(
                _TimeSpanRecord(
                    mech.probability, tuple(sorted(mech.detectors)), span, None, loc
                )
            )

    disclosure, too_partial = _coverage_disclosure(examined, unexamined)
    if violations:
        return PropertyResult(
            name=name,
            passed=False,
            severity="warning",
            message=(
                f"Found {len(violations)} bulk mechanism(s) with excessive temporal span."
                + disclosure
            ),
            counter_example="; ".join(violation_lines[:max_shown])
            + (
                f" (and {len(violation_lines) - max_shown} more)"
                if len(violation_lines) > max_shown
                else ""
            ),
            counter_example_data={
                "cause": "bulk_time_span_exceeded",
                "mechanisms": violations,
                "examined": examined,
                "unexamined": unexamined,
                **(
                    {"repeat_locations": [loc.to_dict() for loc in repeat_locs]}
                    if repeat_locs
                    else {}
                ),
            },
            hint=(
                "Hypothesis: a bulk mechanism spanning too many rounds can "
                "indicate a skipped stabilizer reset/measurement or a "
                "coordinate-axis mismatch. " + _round_axis_hint(round_axis, name)
            ),
        )

    if too_partial:
        return _inconclusive_coverage_result(name, examined, unexamined)

    return PropertyResult(
        name=name,
        passed=True,
        severity="warning",
        message=(
            f"All checked bulk mechanisms have temporal span ≤ {max_span}." + disclosure
        ),
    )


def _merge_time_span_results(
    results: dict[str, PropertyResult],
    records: dict[str, list[_TimeSpanRecord]],
    max_span: int,
    max_shown: int,
    round_axis: int,
) -> PropertyResult:
    """Merge the ``local`` and ``bulk`` results: each mechanism reported once."""
    name = "mechanism_time_span"
    detail = (
        "; ".join(f"{cls}: {res.message.rstrip('.')}" for cls, res in results.items())
        + "."
    )
    sub_data = {
        cls: {"status": res.status, "passed": res.passed, "message": res.message}
        for cls, res in results.items()
    }

    # A mechanism flagged by both classes is one finding classified "both".
    # Copies of one mechanism (same probability and detectors) are flagged
    # alike by each class, so the multiplicity is the larger per-class count.
    merged: dict[tuple[float, tuple[int, ...]], dict[str, Any]] = {}
    for cls in _TIME_SPAN_CLASSES:
        counts: dict[tuple[float, tuple[int, ...]], int] = {}
        for rec in records.get(cls, []):
            key = (rec.probability, rec.detectors)
            counts[key] = counts.get(key, 0) + 1
            entry = merged.setdefault(
                key,
                {
                    "classes": [],
                    "span": rec.span,
                    "spatial": None,
                    "count": 0,
                    "locations_by_class": {},
                },
            )
            if cls not in entry["classes"]:
                entry["classes"].append(cls)
            if rec.spatial_distance is not None:
                entry["spatial"] = rec.spatial_distance
            if rec.repeat_location is not None:
                entry["locations_by_class"].setdefault(cls, []).append(
                    rec.repeat_location
                )
        for key, count in counts.items():
            merged[key]["count"] = max(merged[key]["count"], count)

    if merged:
        lines: list[str] = []
        display_lines: list[str] = []
        classification: list[dict[str, Any]] = []
        merged_locs: list[dict[str, list[int]]] = []
        for (probability, detectors), entry in merged.items():
            mech = f"error({probability}) " + " ".join(f"D{d}" for d in detectors)
            extra = (
                f"; spatial distance {entry['spatial']:g}"
                if entry["spatial"] is not None
                else ""
            )
            locs_by_class: dict[str, list[RepeatLocation]] = entry["locations_by_class"]
            locs: list[RepeatLocation] = max(
                locs_by_class.values(), key=len, default=[]
            )
            for i in range(entry["count"]):
                loc = locs[i] if i < len(locs) else (locs[0] if locs else None)
                tag = _format_repeat_tag(loc) if loc is not None else ""
                base_line = (
                    f"{mech} has temporal span {entry['span']:g} "
                    f"(max allowed: {max_span}) [{', '.join(entry['classes'])}{extra}]"
                )
                lines.append(base_line)
                display_lines.append(base_line + tag)
                item: dict[str, Any] = {
                    "mechanism": mech,
                    "classes": list(entry["classes"]),
                    "temporal_span": entry["span"],
                    "spatial_distance": entry["spatial"],
                }
                if loc is not None:
                    loc_dict = loc.to_dict()
                    item["repeat_location"] = loc_dict
                    merged_locs.append(loc_dict)
                classification.append(item)
        both = sum(1 for c in classification if len(c["classes"]) == 2)
        local = sum(1 for c in classification if c["classes"] == ["local"])
        bulk = sum(1 for c in classification if c["classes"] == ["bulk"])
        counter = "; ".join(display_lines[:max_shown])
        if len(display_lines) > max_shown:
            counter += f" (and {len(display_lines) - max_shown} more)"
        unrun_classes = sorted(
            cls for cls, res in results.items() if res.status != "verdict"
        )
        if unrun_classes:
            # A finding never hides that another class could not run.
            counter += "; not evaluated: " + ", ".join(
                f"{cls} ({results[cls].status})" for cls in unrun_classes
            )
        return PropertyResult(
            name=name,
            passed=False,
            severity="warning",
            message=(
                f"Found {len(lines)} mechanism(s) with temporal span above "
                f"{max_span} ({local} local only, {bulk} bulk only, {both} both). "
                + detail
            ),
            counter_example=counter,
            counter_example_data={
                "cause": (
                    "local_and_bulk_time_span_exceeded"
                    if (local or both) and (bulk or both)
                    else (
                        "local_time_span_exceeded"
                        if local
                        else "bulk_time_span_exceeded"
                    )
                ),
                "mechanisms": lines,
                "classification": classification,
                "classes": sub_data,
                "round_axis": round_axis,
                **({"repeat_locations": merged_locs} if merged_locs else {}),
            },
            hint=(
                "Hypothesis: a local mechanism spanning several rounds can "
                "indicate a hook error from a wrong CNOT ordering; a bulk one a "
                "skipped stabilizer reset or measurement; either can be a "
                "coordinate-axis mismatch. " + _round_axis_hint(round_axis, name)
            ),
        )

    statuses = {res.status for res in results.values()}
    if "inconclusive" in statuses or statuses == {"skipped"}:
        status: Literal["skipped", "inconclusive"] = (
            "inconclusive" if "inconclusive" in statuses else "skipped"
        )
        unrun = {cls: res for cls, res in results.items() if res.status != "verdict"}
        return PropertyResult(
            name=name,
            passed=False,
            severity="warning",
            status=status,
            message=f"{status}: {detail}",
            counter_example="; ".join(
                f"{cls}: {res.counter_example or res.message}"
                for cls, res in unrun.items()
            ),
            counter_example_data={
                cls: res.counter_example_data for cls, res in unrun.items()
            },
        )
    return PropertyResult(
        name=name,
        passed=True,
        severity="warning",
        message=f"No mechanism has temporal span above {max_span}. {detail}",
    )


def _mechanism_time_span(
    model: ErrorModel,
    max_span: int,
    max_spatial_distance: float,
    max_weight: int,
    max_shown: int,
    round_axis: int | None,
    classes: tuple[str, ...],
    *,
    source_model: ErrorModel | None = None,
) -> PropertyResult:
    """Run the requested time-span classes and merge them (see the public check)."""
    _require_max_shown(max_shown)
    name = "mechanism_time_span"
    if round_axis is None:
        # An invalid argument is reported even without an axis: the missing
        # axis must not hide it.
        invalid = _time_span_argument_error(
            name,
            max_span=max_span,
            round_axis=0,
            max_weight=max_weight if "local" in classes else None,
            max_spatial_distance=(max_spatial_distance if "local" in classes else None),
        )
        if invalid is not None:
            return invalid
        return PropertyResult(
            name=name,
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                "skipped: no round axis declared; the time coordinate of a "
                "detector is producer-specific. Declare it with --context "
                "round_axis=<index> (Stim's generated circuits use the last "
                "coordinate: round_axis=-1)."
            ),
            counter_example="skipped: no round_axis declared",
            counter_example_data={"reason": "no_round_axis"},
        )
    invalid = _time_span_argument_error(
        name,
        max_span=max_span,
        round_axis=round_axis,
        max_weight=max_weight if "local" in classes else None,
        max_spatial_distance=max_spatial_distance if "local" in classes else None,
    )
    if invalid is not None:
        return invalid
    assert isinstance(round_axis, int)
    coord_dims = sorted({len(c) for c in model.detector_coords.values() if c})
    out_of_range = [d for d in coord_dims if not -d <= round_axis < d]
    if out_of_range:
        # An axis outside the coordinate tuples reads no time at all: every
        # class would see no rounds and could pass vacuously.
        return PropertyResult(
            name=name,
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                f"skipped: round_axis={round_axis} is outside the detector "
                f"coordinates (dimension {', '.join(map(str, out_of_range))}); "
                f"a valid axis satisfies -dimension <= round_axis < dimension."
            ),
            counter_example=(
                f"invalid round_axis: {round_axis} for coordinate dimension "
                f"{', '.join(map(str, out_of_range))}"
            ),
            counter_example_data={
                "round_axis": round_axis,
                "coordinate_dimensions": coord_dims,
            },
        )
    orig_model = model if source_model is None else source_model
    repeat_index = (
        build_repeat_index(orig_model) if _has_repeat_blocks(orig_model) else None
    )
    records: dict[str, list[_TimeSpanRecord]] = {cls: [] for cls in classes}
    results: dict[str, PropertyResult] = {}
    if "local" in classes:
        results["local"] = _local_time_span(
            model,
            max_span,
            max_spatial_distance,
            max_weight,
            max_shown,
            round_axis,
            name,
            records["local"],
            repeat_index=repeat_index,
        )
    if "bulk" in classes:
        results["bulk"] = _bulk_time_span(
            model,
            max_span,
            max_shown,
            round_axis,
            name,
            records["bulk"],
            repeat_index=repeat_index,
        )
    if len(results) == 1:
        # A deprecated alias (hook_errors, temporal_span) selects one class:
        # its result is the pre-merge verdict under the canonical name.
        return next(iter(results.values()))
    return _merge_time_span_results(results, records, max_span, max_shown, round_axis)


def check_mechanism_time_span(
    model: ErrorModel,
    max_span: int = 1,
    max_spatial_distance: float = 1.5,
    max_weight: int = 2,
    max_shown: int = _MAX_SHOWN,
    round_axis: int | None = None,
) -> PropertyResult:
    """Flag mechanisms whose detectors span more than ``max_span`` rounds.

    Metric moved: effective distance d_eff (halving), logical error rate p_L,
    decoder runtime / ambiguity

        Merges the former ``hook_errors`` and ``temporal_span`` checks. One
        quantity, two
        classes of mechanism, each mechanism reported once and classified
        ``local``, ``bulk`` or both:

        - ``local`` (formerly ``hook_errors``): 2 to ``max_weight`` detectors,
          every pairwise spatial separation at most ``max_spatial_distance``.
          A warning heuristic for wrong CNOT ordering; ``max_weight`` (the
          detector-count cap, unrelated to the bounded-search ``max_weight`` of
          the distance family) may be raised to 4 for the hook errors of
          weight-8 stabilizers (arXiv:2610.41413).
        - ``bulk`` (formerly ``temporal_span``): every detector strictly between
          the first and last coordinate rounds, which are inferred from all
          declared detectors; a heuristic for a skipped reset or measurement.

        **Requires a declared round axis.** The time coordinate of a detector is
        producer-specific (Stim's colour-code XYZ schedule spans two rounds;
        other producers use other time units), so without ``round_axis`` (the
        context key or this argument) the check returns ``skipped``, never a
        verdict. Missing coordinates, too few rounds or too partial coverage
        give ``skipped`` or ``inconclusive`` per class, disclosed in the
        message; a pass with one class skipped says so.

        **Shift-invariance.** Not shift-invariant: both classes read detector
        coordinates. ``_repeat_local_mechanisms`` evaluates a zero-stride repeat
        once and falls back to the exact flattened traversal otherwise.

        Property: every checked local or bulk mechanism has temporal span
        <= ``max_span``. Not a completeness claim for arbitrary hook errors.

        Unsupported behavior / scope: meaningful on DEMs (raw or
        transform-produced) whose detector coordinates use a consistent
        spatial/temporal layout with a declared ``round_axis``. Not meaningful
        on intermediate construction states or coordinate-transformed DEMs
        where ``round_axis`` or spatial units no longer reflect physical rounds.
    """
    orig_model = model
    model = _semantic_view(model)
    return _mechanism_time_span(
        model,
        max_span,
        max_spatial_distance,
        max_weight,
        max_shown,
        round_axis,
        _TIME_SPAN_CLASSES,
        source_model=orig_model,
    )


def _mechanism_time_span_local(
    model: ErrorModel,
    max_span: int = 1,
    max_spatial_distance: float = 1.5,
    max_weight: int = 2,
    max_shown: int = _MAX_SHOWN,
    round_axis: int | None = None,
) -> PropertyResult:
    """``mechanism_time_span`` restricted to the ``local`` class (alias runner)."""
    return _mechanism_time_span(
        model,
        max_span,
        max_spatial_distance,
        max_weight,
        max_shown,
        round_axis,
        ("local",),
    )


def _mechanism_time_span_bulk(
    model: ErrorModel,
    max_span: int = 1,
    max_spatial_distance: float = 1.5,
    max_weight: int = 2,
    max_shown: int = _MAX_SHOWN,
    round_axis: int | None = None,
) -> PropertyResult:
    """``mechanism_time_span`` restricted to the ``bulk`` class (alias runner)."""
    return _mechanism_time_span(
        model,
        max_span,
        max_spatial_distance,
        max_weight,
        max_shown,
        round_axis,
        ("bulk",),
    )


def check_hook_errors(
    model: ErrorModel,
    max_span: int = 1,
    max_spatial_distance: float = 1.5,
    max_weight: int = 2,
    max_shown: int = _MAX_SHOWN,
    round_axis: int = -1,
) -> PropertyResult:
    """Deprecated: the ``local`` class of ``mechanism_time_span``, old name.

    Kept importable so existing callers keep their result: same verdict, same
    message, name ``hook_errors``, and the
    pre-merge default ``round_axis=-1``. It is not registered; the registry
    alias ``hook_errors`` runs ``mechanism_time_span`` restricted to this class
    instead (see ``CHECK_ALIASES``).

    Property: every checked local mechanism with 2..``max_weight`` detectors
    has temporal span <= ``max_span``.
    """
    return _local_time_span(
        model,
        max_span,
        max_spatial_distance,
        max_weight,
        max_shown,
        round_axis,
        "hook_errors",
        [],
    )


def check_temporal_span(
    model: ErrorModel,
    max_span: int = 1,
    max_shown: int = _MAX_SHOWN,
    round_axis: int = -1,
) -> PropertyResult:
    """Deprecated: the ``bulk`` class of ``mechanism_time_span``, old name.

    Kept importable so existing callers keep their result: same verdict, same
    message, name ``temporal_span``, and the
    pre-merge default ``round_axis=-1``. It is not registered; the registry
    alias ``temporal_span`` runs ``mechanism_time_span`` restricted to this
    class instead (see ``CHECK_ALIASES``).

    Property: every checked bulk mechanism has temporal span <= ``max_span``.
    """
    return _bulk_time_span(model, max_span, max_shown, round_axis, "temporal_span", [])
