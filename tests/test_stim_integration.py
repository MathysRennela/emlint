"""Integration tests: full pipeline from stim → emlint.check().

These tests exercise the real stim dependency end-to-end. stim is a hard
runtime dependency (stim >= 1.14 in pyproject.toml), so no skip gate is
needed — if stim is missing the whole suite cannot run.
"""

from __future__ import annotations

import textwrap
from typing import Any, cast
from pathlib import Path

import pytest

import stim

import emlint
from emlint.report import Report
from emlint.checks import (
    check_aggregate_noise_load,
    check_connectivity,
    check_distance,
    check_gauge_detectors,
    check_high_probability_mechanisms,
    check_hook_errors,
    check_detector_redundancy,
    check_linear_independence,
    check_observable_independence,
    check_mechanism_arity,
    check_temporal_span,
)

from emlint.frontends import from_stim_dem

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_dem(
    task: str, distance: int = 3, rounds: int = 3, decompose: bool = False
) -> stim.DetectorErrorModel:
    circuit = stim.Circuit.generated(
        task,
        rounds=rounds,
        distance=distance,
        after_clifford_depolarization=0.001,
    )
    return circuit.detector_error_model(decompose_errors=decompose)


# ---------------------------------------------------------------------------
# String input
# ---------------------------------------------------------------------------


def test_raw_dem_string_input():
    """emlint.check() should accept a raw DEM string."""
    dem_str = textwrap.dedent("""\
        error(0.1) D0 L0
        detector D0
    """)
    report = emlint.check(dem_str)
    assert isinstance(report, Report)
    # D0 is covered and L0 is covered — detectability, sensitivity pass
    names = {r.name for r in report.results if not r.passed}
    # correctability: D0 has one unique observable set — should pass
    assert "correctability" not in names
    assert "duplicates" not in names


# ---------------------------------------------------------------------------
# File input
# ---------------------------------------------------------------------------


def test_file_path_input(tmp_path: Path):
    """emlint.check() should accept a pathlib.Path to a .dem file."""
    dem_str = textwrap.dedent("""\
        error(0.1) D0 L0
        detector D0
    """)
    dem_file = tmp_path / "test.dem"
    dem_file.write_text(dem_str)
    report = emlint.check(dem_file)
    assert isinstance(report, Report)


def test_string_file_path_input_remains_supported(tmp_path: Path):
    """A string path remains supported for backward compatibility."""
    dem_str = textwrap.dedent("""\
        error(0.1) D0 L0
        detector D0
    """)
    dem_file = tmp_path / "test.dem"
    dem_file.write_text(dem_str)
    report = emlint.check(str(dem_file))
    assert isinstance(report, Report)
    assert report.all_passed()


def test_existing_filename_precedes_raw_text_parsing(tmp_path: Path, monkeypatch):
    """Explicit Path is preferred when raw text could also be a filename."""
    dem_str = "error(0.1) D0\ndetector D0"
    dem_file = tmp_path / dem_str
    dem_file.write_text("error(0.9) L0")
    monkeypatch.chdir(tmp_path)
    report = emlint.check(dem_str)
    assert not report.all_passed()
    assert any(result.name == "detectability" for result in report.results)


def test_invalid_content_in_path_file_raises_value_error(tmp_path: Path):
    """A Path pointing to a file with invalid DEM content must raise ValueError."""
    bad_file = tmp_path / "bad.dem"
    bad_file.write_text("this is not a valid DEM")
    with pytest.raises(ValueError, match="Failed to parse DEM"):
        emlint.check(bad_file)


def test_invalid_raw_dem_string_raises_value_error_for_path_string(tmp_path: Path):
    """A str that names an existing file is parsed as DEM text, not read as a file.

    A string that is not valid DEM syntax raises ValueError even if a file with
    that name exists.
    """
    bad_file = tmp_path / "bad.dem"
    bad_file.write_text("this is not a valid DEM")
    # The string "bad.dem" is not valid DEM syntax, so it raises regardless of
    # the existing file.
    with pytest.raises(ValueError, match="Failed to parse DEM"):
        emlint.check("bad.dem")


def test_invalid_raw_dem_string_raises_value_error():
    """A raw string that is not a valid DEM and not an existing path must raise ValueError."""
    with pytest.raises(ValueError, match="Failed to parse DEM"):
        emlint.check("not valid DEM syntax @@@@")


# ---------------------------------------------------------------------------
# Pathological DEMs
# ---------------------------------------------------------------------------


def test_empty_dem_passes_all_checks():
    """An empty DEM (no mechanisms, no detectors, no observables) must pass everything."""
    report = emlint.check(stim.DetectorErrorModel())
    assert report.all_passed()


def test_detectability_violation_detected():
    """An observable-flipping mechanism with no detectors must fail detectability."""
    dem = stim.DetectorErrorModel("error(0.1) L0")
    report = emlint.check(dem)
    detectability = next(r for r in report.results if r.name == "detectability")
    assert not detectability.passed


def test_correctability_violation_detected():
    """The same syndrome pointing at two different observable sets must fail correctability."""
    dem = stim.DetectorErrorModel(textwrap.dedent("""\
        error(0.1) D0 L0
        error(0.1) D0 L1
        detector D0
    """))
    report = emlint.check(dem)
    correctability = next(r for r in report.results if r.name == "correctability")
    assert not correctability.passed


def test_sensitivity_violation_detected():
    """A declared detector with no mechanism referencing it must fail sensitivity."""
    # detector D1 is declared but no error mechanism fires it
    dem = stim.DetectorErrorModel(textwrap.dedent("""\
        error(0.1) D0 L0
        detector D0
        detector D1
    """))
    report = emlint.check(dem)
    sensitivity = next(r for r in report.results if r.name == "sensitivity")
    assert not sensitivity.passed


def test_observable_coverage_violation_detected():
    """An observable that no mechanism flips must fail observable_coverage.
    The mechanism flips L1, so stim sets num_observables=2. L0 is never flipped
    by any mechanism and is therefore uncovered."""
    dem = stim.DetectorErrorModel("error(0.1) D0 L1\ndetector D0")
    report = emlint.check(dem)
    cov = next(r for r in report.results if r.name == "observable_coverage")
    assert not cov.passed


def test_probability_bounds_violation_detected():
    """p=0 must fail probability_bounds."""
    dem = stim.DetectorErrorModel(textwrap.dedent("""\
        error(0) D0
        detector D0
    """))
    report = emlint.check(dem)
    bounds = next(r for r in report.results if r.name == "probability_bounds")
    assert not bounds.passed


def test_duplicates_violation_detected():
    """The same mechanism listed twice must fail duplicates."""
    dem = stim.DetectorErrorModel(textwrap.dedent("""\
        error(0.1) D0 L0
        error(0.2) D0 L0
        detector D0
    """))
    report = emlint.check(dem)
    dups = next(r for r in report.results if r.name == "duplicates")
    assert not dups.passed


def test_null_mechanism_violation_detected():
    """A targetless mechanism must fail null_mechanism.

    stim's circuit-to-DEM generator never emits one, but its parser preserves a
    hand-written targetless ``error(p)``, so the input is reachable.
    """
    dem = stim.DetectorErrorModel("error(0.1)")
    report = emlint.check(dem)
    null = next(r for r in report.results if r.name == "null_mechanism")
    assert not null.passed
    assert null.severity == "warning"


@pytest.mark.parametrize("distance", [3, 5])
def test_null_mechanism_passes_on_generated_surface_codes(distance: int):
    """A genuine surface-code DEM carries no null mechanism, at d=3 and d=5."""
    dem = _make_dem("surface_code:rotated_memory_z", distance=distance)
    report = emlint.check(dem)
    null = next(r for r in report.results if r.name == "null_mechanism")
    assert null.passed


# ---------------------------------------------------------------------------
# Error handling
# ---------------------------------------------------------------------------


def test_invalid_source_type_raises_type_error():
    with pytest.raises(TypeError):
        emlint.check(cast(Any, 12345))


# ---------------------------------------------------------------------------
# False-positive audit: warning inventory
# ---------------------------------------------------------------------------
# For the false-positive audit we run all checks on every circuit family at
# d=3,5,7 with decompose_errors=False and decompose_errors=True and record
# which warning-severity checks (not error-severity) fire. The allowed set below
# documents *expected* warnings so that any new unexpected warning breaks CI.
#
# Observed warning profile (confirmed as of v0.1, using stim >= 1.14). The
# `duplicates` collisions listed below are reported at info (`_EXPECTED_INFO`), not as warnings:
#
#  decompose=False:
#  - surface_code:rotated_memory_z  d=3,5   → (none)
#  - surface_code:rotated_memory_z  d=7     → duplicates
#        Stim emits genuinely duplicate mechanisms in the d=7 rotated surface
#        code DEM even without decomposition (boundary geometry at this scale
#        produces coincident fault paths). This is a property of the code/stim
#        output, not a bug in emlint.
#  - surface_code:rotated_memory_x  d=3     → (none)
#  - surface_code:unrotated_memory_x d=3    → (none)
#  - surface_code:unrotated_memory_z d=3    → (none)
#  - repetition_code:memory         d=3,5,7 → duplicates
#        Repetition code DEMs always contain duplicate boundary mechanisms;
#        XOR-folded probability is correct but stim emits both entries.
#  - color_code:memory_xyz          d=3     → correctability
#        CSS colour codes are degenerate: multiple syndromes can map to the
#        same logical; this is a known property, not a bug.
#
#  decompose=True (all families additionally):
#  - duplicates fires universally
#        Stim's error decomposition splits hyperedge error mechanisms into
#        multiple simpler mechanisms that share the same (detectors, observables)
#        signature. Every decomposed DEM will trigger this warning.
#  - correctability fires for surface codes (same reason as decompose=False
#        colour code: decomposition artefacts produce conflicting syndrome maps).
#        These are warnings, not error-severity failures.
#
# Hard constraint (confirmed by this audit): zero error-severity violations on
# any well-formed stim-generated DEM across all code families and distances.
# ---------------------------------------------------------------------------

# Maps (task, distance, decompose) → set of warning check names that are expected to fire.
# Using distance as part of the key prevents masking distance-specific regressions
# (e.g. rotated_memory_z only emits `duplicates` at d=7, not d=3/d=5).
_EXPECTED_WARNINGS: dict[tuple[str, int, bool], set[str]] = {
    ("surface_code:rotated_memory_z", 3, False): set(),
    ("surface_code:rotated_memory_z", 5, False): set(),
    ("surface_code:rotated_memory_z", 7, False): set(),
    ("surface_code:rotated_memory_z", 3, True): set(),
    ("surface_code:rotated_memory_z", 5, True): set(),
    ("surface_code:rotated_memory_z", 7, True): set(),
    ("surface_code:rotated_memory_x", 3, False): set(),
    ("surface_code:rotated_memory_x", 3, True): set(),
    ("surface_code:unrotated_memory_x", 3, False): set(),
    ("surface_code:unrotated_memory_x", 3, True): set(),
    ("surface_code:unrotated_memory_z", 3, False): set(),
    ("surface_code:unrotated_memory_z", 3, True): set(),
    ("repetition_code:memory", 3, False): set(),
    ("repetition_code:memory", 5, False): set(),
    ("repetition_code:memory", 7, False): set(),
    ("repetition_code:memory", 3, True): set(),
    ("repetition_code:memory", 5, True): set(),
    ("repetition_code:memory", 7, True): set(),
    ("color_code:memory_xyz", 3, False): {"correctability"},
    ("color_code:memory_xyz", 3, True): {"correctability"},
}
# Cross-mechanism signature collisions alone are reported at info: they do
# not count as warnings.
_EXPECTED_INFO: dict[tuple[str, int, bool], set[str]] = {
    ("surface_code:rotated_memory_z", 7, False): {"duplicates"},
    ("surface_code:rotated_memory_z", 3, True): {"duplicates"},
    ("surface_code:rotated_memory_z", 5, True): {"duplicates"},
    ("surface_code:rotated_memory_z", 7, True): {"duplicates"},
    ("surface_code:rotated_memory_x", 3, True): {"duplicates"},
    ("surface_code:unrotated_memory_x", 3, True): {"duplicates"},
    ("surface_code:unrotated_memory_z", 3, True): {"duplicates"},
    ("repetition_code:memory", 3, False): {"duplicates"},
    ("repetition_code:memory", 5, False): {"duplicates"},
    ("repetition_code:memory", 7, False): {"duplicates"},
    ("repetition_code:memory", 3, True): {"duplicates"},
    ("repetition_code:memory", 5, True): {"duplicates"},
    ("repetition_code:memory", 7, True): {"duplicates"},
    ("color_code:memory_xyz", 3, True): {"duplicates"},
}

# Known error-severity violations. Correctability is warning-level because
# valid degenerate and decomposed DEMs can produce syndrome conflicts.
_EXPECTED_ERRORS: dict[tuple[str, int, bool], set[str]] = {}

_AUDIT_CASES = [
    pytest.param(
        task,
        d,
        r,
        decompose,
        id=f"{task.split(':')[1]}_d{d}_r{r}_decomp{int(decompose)}",
    )
    for task, d, r in [
        ("surface_code:rotated_memory_z", 3, 3),
        ("surface_code:rotated_memory_z", 5, 5),
        ("surface_code:rotated_memory_z", 7, 7),
        # High-rounds case: catches temporal duplicates that only emerge at depth.
        ("surface_code:rotated_memory_z", 7, 20),
        ("surface_code:rotated_memory_x", 3, 3),
        ("surface_code:unrotated_memory_x", 3, 3),
        ("surface_code:unrotated_memory_z", 3, 3),
        ("repetition_code:memory", 3, 5),
        ("repetition_code:memory", 5, 5),
        ("repetition_code:memory", 7, 7),
        ("color_code:memory_xyz", 3, 3),
    ]
    for decompose in (False, True)
]


@pytest.mark.parametrize("task,distance,rounds,decompose", _AUDIT_CASES)
def test_false_positive_audit(task, distance, rounds, decompose):
    """False-positive audit: no error-severity violations; only expected warnings fire.

    This test encodes the known warning profile for each (code-family, decompose)
    combination. An unexpected warning is treated as a regression just as an
    unexpected error would be.
    """
    dem = _make_dem(task, distance, rounds, decompose=decompose)
    report = emlint.check(dem)

    # --- Hard rule: no unexpected error-severity failures -------------------------
    expected_errors = _EXPECTED_ERRORS.get((task, distance, decompose), set())
    error_failures = [
        r
        for r in report.results
        if not r.passed and r.severity == "error" and r.name not in expected_errors
    ]
    assert error_failures == [], (
        f"[{task} d={distance} decompose={decompose}] unexpected error-severity failures: "
        f"{[r.name for r in error_failures]}"
    )
    actual_errors = {
        r.name for r in report.results if not r.passed and r.severity == "error"
    }
    assert actual_errors == expected_errors, (
        f"[{task} d={distance} decompose={decompose}] error profile mismatch — "
        f"got {actual_errors}, expected {expected_errors}. "
        f"Update _EXPECTED_ERRORS if the change is intentional."
    )

    # --- Soft rule: warning profile matches the known-good inventory -------------
    actual_warnings = {
        r.name
        for r in report.results
        if r.status == "verdict" and not r.passed and r.severity == "warning"
    }
    expected_warnings = _EXPECTED_WARNINGS.get((task, distance, decompose), set())
    assert actual_warnings == expected_warnings, (
        f"[{task} d={distance} decompose={decompose}] warning mismatch — "
        f"got {actual_warnings}, expected {expected_warnings}. "
        f"Update _EXPECTED_WARNINGS if the change is intentional."
    )
    actual_info = {
        r.name
        for r in report.results
        if r.status == "verdict" and not r.passed and r.severity == "info"
    }
    expected_info = _EXPECTED_INFO.get((task, distance, decompose), set())
    assert actual_info == expected_info, (
        f"[{task} d={distance} decompose={decompose}] info mismatch — "
        f"got {actual_info}, expected {expected_info}. "
        f"Update _EXPECTED_INFO if the change is intentional."
    )


# ---------------------------------------------------------------------------
# Simultaneous multi-check violations
# ---------------------------------------------------------------------------


def test_multiple_checks_fail_simultaneously():
    """A model with several independent bugs causes multiple checks to fail at once.

    error(0.1) D0 L0 — flips L0 on D0
    error(0.1) D0 L1 — flips L1 on D0 (same syndrome as D0 L0 -> correctability)
    error(0.01)      — empty syndrome and empty observable   -> null_mechanism
    detector D1      — declared but never triggered          -> sensitivity

    All four substrate providers pass, so every check emits a verdict.
    """
    dem = stim.DetectorErrorModel(textwrap.dedent("""\
        error(0.1) D0 L0
        error(0.1) D0 L1
        error(0.01)
        detector D0
        detector D1
    """))
    report = emlint.check(dem)
    failed = {r.name for r in report.results if not r.passed and r.status == "verdict"}

    assert "sensitivity" in failed
    assert "correctability" in failed
    assert "null_mechanism" in failed
    assert "duplicates" not in failed
    assert "probability_bounds" not in failed
    assert "observable_coverage" not in failed


def test_substrate_error_cascades_inconclusive_in_stim_integration():
    """Substrate error (detectability) cascades inconclusive to downstream checks."""
    dem = stim.DetectorErrorModel(textwrap.dedent("""\
        error(0.1) L0
        error(0.1) L1
        detector D0
    """))
    report = emlint.check(dem)
    by_name = {r.name: r for r in report.results}
    assert by_name["detectability"].status == "verdict"
    assert by_name["detectability"].passed is False
    assert by_name["probability_bounds"].passed is True
    assert by_name["observable_coverage"].passed is True
    assert by_name["correctability"].status == "inconclusive"
    assert by_name["duplicates"].status == "inconclusive"
    assert by_name["sensitivity"].status == "inconclusive"


# ---------------------------------------------------------------------------
# decompose_errors=True: XOR fix for observable cancellation
# ---------------------------------------------------------------------------


def test_correctability_passes_on_decomposed_surface_code():
    """check_correctability must not fire false positives when the DEM was generated
    with decompose_errors=True.  Stim's ^ notation collapses observables via XOR;
    the parser must fold them correctly so that artifical syndrome collisions
    (where L0 appears in both components of a ^ pair) are eliminated."""
    dem = _make_dem(
        "surface_code:rotated_memory_z", distance=3, rounds=3, decompose=True
    )
    report = emlint.check(dem)
    correctability = next(r for r in report.results if r.name == "correctability")
    assert correctability.passed


@pytest.mark.parametrize("distance", [3, 5])
def test_gauge_detectors_on_stim_surface_code(distance: int):
    """A real Stim-generated surface-code DEM (d=3/5) must pass gauge_detectors:
    no mechanism has probability ≈ 0.5 with no logical observable flip."""
    dem = _make_dem(
        "surface_code:rotated_memory_z", distance=distance, rounds=3, decompose=True
    )
    model = from_stim_dem(dem)
    result = check_gauge_detectors(model)
    assert result.passed
    assert result.severity == "warning"


@pytest.mark.parametrize("distance", [3, 5])
def test_mechanism_arity_on_stim_surface_code(distance: int):
    """A real Stim-generated surface-code DEM (d=3/5) must pass mechanism_arity
    at the default threshold: Stim decomposes errors so components stay graphlike."""
    dem = _make_dem(
        "surface_code:rotated_memory_z", distance=distance, rounds=3, decompose=True
    )
    model = from_stim_dem(dem)
    result = check_mechanism_arity(model)
    assert result.passed
    assert result.severity == "warning"


@pytest.mark.parametrize("distance", [3, 5])
def test_aggregate_noise_load_on_stim_surface_code(distance: int):
    """A real Stim-generated surface-code DEM (d=3/5) must pass aggregate_noise_load
    at the default threshold: no detector has XOR-folded noise load > 0.5."""
    dem = _make_dem(
        "surface_code:rotated_memory_z", distance=distance, rounds=3, decompose=True
    )
    model = from_stim_dem(dem)
    result = check_aggregate_noise_load(model)
    assert result.passed
    assert result.severity == "warning"
    assert result.name == "aggregate_noise_load"


# ---------------------------------------------------------------------------
# Failing cases on real Stim DEMs (d=3/d=5): one injected defect per check
# ---------------------------------------------------------------------------


def _flat_surface_dem(distance: int, rounds: int = 3) -> stim.DetectorErrorModel:
    # Flattened so appended instructions use absolute detector IDs.
    return _make_dem(
        "surface_code:rotated_memory_z",
        distance=distance,
        rounds=rounds,
        decompose=True,
    ).flattened()


def _same_site_pair(dem: stim.DetectorErrorModel, t0: float, t1: float) -> tuple:
    """Two detectors at the same (x, y) site in rounds t0 and t1."""
    by_site: dict[tuple[float, float], dict[float, int]] = {}
    for det, coords in dem.get_detector_coordinates().items():
        by_site.setdefault((coords[0], coords[1]), {})[coords[2]] = det
    return next(
        (rounds[t0], rounds[t1])
        for rounds in by_site.values()
        if t0 in rounds and t1 in rounds
    )


@pytest.mark.parametrize("distance", [3, 5])
def test_high_probability_mechanism_flagged_on_stim_surface_code(distance: int):
    dem = _flat_surface_dem(distance) + stim.DetectorErrorModel("error(0.4) D0")
    result = check_high_probability_mechanisms(from_stim_dem(dem))
    assert not result.passed
    assert result.severity == "warning"
    assert result.counter_example is not None
    # The surface code's own noise on D0 folds into the injected line: the
    # event D0 is reported at its folded rate, just above 0.4.
    assert result.counter_example.startswith("error(0.4")
    assert " D0 — " in result.counter_example


@pytest.mark.parametrize("distance", [3, 5])
def test_isolated_detector_flagged_by_connectivity_on_stim_surface_code(
    distance: int,
):
    clean = _flat_surface_dem(distance)
    isolated = clean.num_detectors
    dem = clean + stim.DetectorErrorModel(f"detector(100, 100, 0) D{isolated}")
    result = check_connectivity(from_stim_dem(dem))
    assert not result.passed
    assert result.severity == "warning"
    assert result.counter_example_data is not None
    assert [isolated] in result.counter_example_data["components"]


@pytest.mark.parametrize("distance", [3, 5])
def test_round_skipping_pair_flagged_by_hook_errors_on_stim_surface_code(
    distance: int,
):
    clean = _flat_surface_dem(distance)
    a, b = _same_site_pair(clean, 0, 2)
    dem = clean + stim.DetectorErrorModel(f"error(0.001) D{a} D{b}")
    result = check_hook_errors(from_stim_dem(dem))
    assert not result.passed
    assert result.severity == "warning"
    assert result.counter_example is not None
    assert f"D{a} D{b}" in result.counter_example


@pytest.mark.parametrize("distance", [3, 5])
def test_bulk_round_skipping_pair_flagged_by_temporal_span_on_stim_surface_code(
    distance: int,
):
    # Six rounds so rounds 1 and 3 are both in the bulk.
    clean = _flat_surface_dem(distance, rounds=6)
    assert check_temporal_span(from_stim_dem(clean)).passed
    a, b = _same_site_pair(clean, 1, 3)
    dem = clean + stim.DetectorErrorModel(f"error(0.001) D{a} D{b}")
    result = check_temporal_span(from_stim_dem(dem))
    assert not result.passed
    assert result.status == "verdict"
    assert result.severity == "warning"
    assert result.counter_example is not None
    assert f"D{a} D{b}" in result.counter_example


@pytest.mark.parametrize("distance", [3, 5])
def test_duplicated_observable_flagged_by_linear_independence_on_stim_surface_code(
    distance: int,
):
    # Every mechanism that flips L0 also flips L1, so L1 = L0 over GF(2).
    text = str(_flat_surface_dem(distance)).replace(" L0", " L0 L1")
    result = check_linear_independence(from_stim_dem(stim.DetectorErrorModel(text)))
    assert not result.passed
    assert result.status == "verdict"
    assert result.severity == "warning"
    assert result.counter_example is not None
    assert "L1 = L0" in result.counter_example


@pytest.mark.parametrize("distance", [3, 5])
def test_split_linear_independence_on_stim_surface_code(distance: int):
    """observable_independence and detector_redundancy on real Stim DEMs, d = 3 and 5.

    The clean DEM passes observable_independence; duplicating L0 into L1 fails
    it. detector_redundancy skips without a declared
    expectation and checks one when declared.
    """
    clean = str(_flat_surface_dem(distance))
    model = from_stim_dem(stim.DetectorErrorModel(clean))
    assert check_observable_independence(model).passed
    dup = from_stim_dem(stim.DetectorErrorModel(clean.replace(" L0", " L0 L1")))
    bad = check_observable_independence(dup)
    assert not bad.passed and bad.status == "verdict"
    assert bad.counter_example is not None and "L1 = L0" in bad.counter_example
    assert check_detector_redundancy(model).status == "skipped"
    declared = check_detector_redundancy(model, expected_redundancy=0)
    assert declared.status == "verdict"


@pytest.mark.parametrize("distance", [3, 5])
def test_distance_on_stim_surface_code(distance: int):
    """distance on real Stim DEMs, d = 3 and 5.

    At the code distance it never passes (refutation only, inconclusive). One
    above it, d = 3 is refuted with a re-validated witness of weight 3; d = 5
    stays inconclusive, the documented recall limit (decomposed Stim DEMs are
    hypergraphs to the frontend and the bounded search stops at weight 4).
    Through the dispatcher the declared ``expected_distance`` is the target.
    """
    dem = _make_dem(
        "surface_code:rotated_memory_z",
        distance=distance,
        rounds=distance,
        decompose=True,
    )
    model = from_stim_dem(dem)
    at = check_distance(model, distance)
    assert not at.passed and at.status == "inconclusive"
    above = check_distance(model, distance + 1)
    assert not above.passed
    if distance <= 4:
        assert above.status == "verdict" and above.severity == "error"
        assert above.counter_example_data is not None
        assert above.counter_example_data["distance"] == distance
        assert above.counter_example_data["witness_revalidated"] is True
    else:
        assert above.status == "inconclusive"
    report = emlint.check(
        dem,
        checks={"distance": check_distance},
        context={"expected_distance": distance},
    )
    (result,) = report.results
    assert result.status == "inconclusive" and not result.passed
