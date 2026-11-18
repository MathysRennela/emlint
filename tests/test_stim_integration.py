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
from emlint.checks import check_gauge_detectors, check_mechanism_arity

try:
    from experimental.checks import check_decomposed_hyperedge_consistency
except ImportError:  # pragma: no cover - experimental package is dev-only
    check_decomposed_hyperedge_consistency = None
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
# Observed warning profile (confirmed as of v0.1, using stim >= 1.14):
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
    ("surface_code:rotated_memory_z", 7, False): {"duplicates"},
    ("surface_code:rotated_memory_z", 3, True): {"duplicates"},
    ("surface_code:rotated_memory_z", 5, True): {"duplicates"},
    ("surface_code:rotated_memory_z", 7, True): {"duplicates"},
    ("surface_code:rotated_memory_x", 3, False): set(),
    ("surface_code:rotated_memory_x", 3, True): {"duplicates"},
    ("surface_code:unrotated_memory_x", 3, False): set(),
    ("surface_code:unrotated_memory_x", 3, True): {"duplicates"},
    ("surface_code:unrotated_memory_z", 3, False): set(),
    ("surface_code:unrotated_memory_z", 3, True): {"duplicates"},
    ("repetition_code:memory", 3, False): {"duplicates"},
    ("repetition_code:memory", 5, False): {"duplicates"},
    ("repetition_code:memory", 7, False): {"duplicates"},
    ("repetition_code:memory", 3, True): {"duplicates"},
    ("repetition_code:memory", 5, True): {"duplicates"},
    ("repetition_code:memory", 7, True): {"duplicates"},
    ("color_code:memory_xyz", 3, False): {"correctability"},
    ("color_code:memory_xyz", 3, True): {
        "duplicates",
        "correctability",
    },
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


# ---------------------------------------------------------------------------
# Simultaneous multi-check violations
# ---------------------------------------------------------------------------


def test_multiple_checks_fail_simultaneously():
    """A model with several independent bugs causes multiple checks to fail at once.

    error(0.1) L0  — flips L0 with no detectors  → detectability violation
    error(0.1) L1  — flips L1 with no detectors  → detectability violation
                     both share the empty syndrome but map to different observable
                     sets ({L0} vs {L1})          → correctability violation
    detector D0    — declared but never triggered → sensitivity violation

    Expected failures: detectability, sensitivity, correctability.
    Expected passes:   duplicates, probability_bounds, observable_coverage
                       (L0 and L1 are each flipped by one mechanism, so coverage holds).
    """
    dem = stim.DetectorErrorModel(textwrap.dedent("""\
        error(0.1) L0
        error(0.1) L1
        detector D0
    """))
    report = emlint.check(dem)
    failed = {r.name for r in report.results if not r.passed}

    assert "detectability" in failed
    assert "sensitivity" in failed
    assert "correctability" in failed
    assert "duplicates" not in failed
    assert "probability_bounds" not in failed
    assert "observable_coverage" not in failed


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


@pytest.mark.skipif(
    check_decomposed_hyperedge_consistency is None,
    reason="experimental package is unavailable in this installation",
)
@pytest.mark.parametrize("distance", [3, 5])
def test_decomposed_hyperedge_consistency_on_stim_decomposed_dem(distance: int):
    """A real Stim-generated decomposed DEM (surface code, d=3/5) must satisfy
    the structural consistency check: every ^-separated mechanism's merged
    detector/observable sets must equal the parity/XOR of its components."""
    dem = _make_dem(
        "surface_code:rotated_memory_z", distance=distance, rounds=3, decompose=True
    )
    model = from_stim_dem(dem)
    result = check_decomposed_hyperedge_consistency(model)
    assert result.passed
    assert result.severity == "warning"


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
