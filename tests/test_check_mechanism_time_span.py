"""Tests for check_mechanism_time_span and its deprecated aliases.

``mechanism_time_span`` merges ``hook_errors`` (the ``local`` class) and
``temporal_span`` (the ``bulk`` class); it is skipped unless a round axis is
declared. The old names stay selectable as aliases.
"""

from __future__ import annotations

from hypothesis import given, settings
import pytest
import hypothesis.strategies as st
import stim

import emlint
from emlint.frontends import from_stim_dem
from emlint.checks import (
    CHECK_ALIASES,
    check_hook_errors,
    check_mechanism_time_span,
    check_temporal_span,
)
from emlint.model import ErrorMechanism, ErrorModel
from helpers import _mech, _model, assert_failed


def _site_model(left: int, right: int, rounds: int = 7) -> ErrorModel:
    """One site, detectors at rounds 0..rounds-1, one mechanism D{left} D{right}."""
    return ErrorModel(
        detectors=set(range(rounds)),
        observables=set(),
        error_mechanisms=[ErrorMechanism(0.01, frozenset({left, right}), frozenset())],
        detector_coords={i: (0.0, 0.0, float(i)) for i in range(rounds)},
    )


def _bulk_only_model() -> ErrorModel:
    """A bulk mechanism whose endpoints are spatially far apart (not local)."""
    return ErrorModel(
        detectors={0, 1, 2, 3},
        observables=set(),
        error_mechanisms=[ErrorMechanism(0.1, frozenset({1, 2}), frozenset())],
        detector_coords={
            0: (0.0, 0.0, 0.0),
            1: (0.0, 0.0, 1.0),
            2: (5.0, 0.0, 3.0),
            3: (0.0, 0.0, 4.0),
        },
    )


def _local_only_model() -> ErrorModel:
    """A local mechanism touching the boundary rounds (not bulk)."""
    return ErrorModel(
        detectors={0, 1},
        observables=set(),
        error_mechanisms=[ErrorMechanism(0.1, frozenset({0, 1}), frozenset())],
        detector_coords={0: (0.0, 0.0, 0.0), 1: (1.0, 0.0, 2.0)},
    )


# ---------------------------------------------------------------------------
# Passing cases
# ---------------------------------------------------------------------------


def test_skipped_without_declared_round_axis():
    result = check_mechanism_time_span(_site_model(1, 5))
    assert result.name == "mechanism_time_span"
    assert result.status == "skipped"
    assert not result.passed
    assert result.severity == "warning"
    assert "round_axis" in result.message


def test_short_spans_pass_with_both_classes_reported():
    result = check_mechanism_time_span(_site_model(2, 3), round_axis=-1)
    assert result.passed
    assert result.name == "mechanism_time_span"
    assert result.severity == "warning"
    assert result.counter_example is None
    assert "local:" in result.message and "bulk:" in result.message


def test_pass_discloses_a_skipped_class():
    """Two coordinate rounds: the bulk class is skipped, and the pass says so."""
    model = ErrorModel(
        detectors={0, 1},
        observables=set(),
        error_mechanisms=[ErrorMechanism(0.1, frozenset({0, 1}), frozenset())],
        detector_coords={0: (0.0, 0.0, 0.0), 1: (0.0, 0.0, 1.0)},
    )
    result = check_mechanism_time_span(model, round_axis=-1)
    assert result.passed
    assert "bulk: skipped" in result.message


def test_no_coordinates_is_skipped_for_both_classes():
    result = check_mechanism_time_span(
        _model(_mech(0.1, frozenset({0, 1}))), round_axis=-1
    )
    assert result.status == "skipped"
    assert "local: skipped" in result.message
    assert "bulk: skipped" in result.message


def test_invalid_round_axis_is_skipped():
    result = check_mechanism_time_span(_site_model(1, 5), round_axis=True)  # type: ignore[arg-type]
    assert result.status == "skipped"
    assert result.counter_example == "invalid round_axis: True"


def _weight_three_bulk_model() -> ErrorModel:
    """A weight-3 bulk mechanism spanning 4 rounds: only the bulk class sees it."""
    return ErrorModel(
        detectors=set(range(7)),
        observables=set(),
        error_mechanisms=[ErrorMechanism(0.01, frozenset({1, 3, 5}), frozenset())],
        detector_coords={i: (float(i), 0.0, float(i)) for i in range(7)},
    )


def test_weight_three_bulk_violation_fails_on_the_declared_axis():
    r = assert_failed(
        check_mechanism_time_span(_weight_three_bulk_model(), round_axis=-1)
    )
    assert r.severity == "warning"
    assert "D1 D3 D5 has temporal span 4" in r.counter_example


@pytest.mark.parametrize("axis", [3, 10, -4, -100])
def test_out_of_range_round_axis_is_skipped_not_a_pass(axis):
    """An axis outside the coordinates reads no time; never a pass."""
    result = check_mechanism_time_span(_weight_three_bulk_model(), round_axis=axis)
    assert not result.passed
    assert result.status == "skipped"
    assert result.severity == "warning"
    assert result.counter_example == (
        f"invalid round_axis: {axis} for coordinate dimension 3"
    )
    assert result.counter_example_data["coordinate_dimensions"] == [3]


def test_spatial_distance_counts_every_spatial_axis():
    """Detectors 100 apart on a third spatial axis are not local."""
    model = ErrorModel(
        detectors={0, 1},
        observables=set(),
        error_mechanisms=[ErrorMechanism(0.1, frozenset({0, 1}), frozenset())],
        detector_coords={0: (0.0, 0.0, 0.0, 0.0), 1: (0.0, 0.0, 100.0, 2.0)},
    )
    result = check_mechanism_time_span(model, round_axis=-1)
    assert result.passed
    assert "spatial distance 0" not in result.message


def test_inconclusive_class_is_a_warning_not_an_error():
    """A heuristic check never reports an inconclusive at error."""
    model = _bulk_only_model()
    model = ErrorModel(
        detectors=model.detectors | {9},
        observables=set(),
        error_mechanisms=[ErrorMechanism(0.1, frozenset({0, 2}), frozenset())],
        detector_coords=model.detector_coords,
    )
    result = check_mechanism_time_span(model, round_axis=-1)
    assert result.status == "inconclusive"
    assert result.severity == "warning"
    assert "D9" in (result.counter_example or "")


def test_finding_discloses_a_class_that_could_not_run():
    """A local finding never hides that bulk was inconclusive."""
    base = _local_only_model()
    model = ErrorModel(
        detectors=base.detectors | {9},
        observables=set(),
        error_mechanisms=list(base.error_mechanisms),
        detector_coords=base.detector_coords,
    )
    r = assert_failed(check_mechanism_time_span(model, round_axis=-1))
    assert r.severity == "warning"
    assert "D0 D1 has temporal span 2" in r.counter_example
    assert "not evaluated: bulk (inconclusive)" in r.counter_example


# ---------------------------------------------------------------------------
# Failing cases
# ---------------------------------------------------------------------------


def test_mechanism_in_both_classes_is_reported_once():
    r = assert_failed(check_mechanism_time_span(_site_model(1, 5), round_axis=-1))
    assert r.severity == "warning"
    assert "error(0.01) D1 D5 has temporal span 4" in r.counter_example
    assert "[local, bulk" in r.counter_example
    assert len(r.counter_example_data["mechanisms"]) == 1
    (entry,) = r.counter_example_data["classification"]
    assert entry["classes"] == ["local", "bulk"]
    assert entry["temporal_span"] == 4
    assert r.hint is not None and r.hint.startswith("Hypothesis")


def test_local_only_mechanism():
    r = assert_failed(check_mechanism_time_span(_local_only_model(), round_axis=-1))
    (entry,) = r.counter_example_data["classification"]
    assert entry["classes"] == ["local"]
    assert "D0 D1 has temporal span 2" in r.counter_example
    assert "bulk: skipped" in r.message


def test_bulk_only_mechanism():
    r = assert_failed(check_mechanism_time_span(_bulk_only_model(), round_axis=-1))
    (entry,) = r.counter_example_data["classification"]
    assert entry["classes"] == ["bulk"]
    assert entry["spatial_distance"] is None
    assert "D1 D2 has temporal span 2" in r.counter_example


def test_copies_of_one_mechanism_are_each_reported():
    model = _site_model(1, 5)
    model = ErrorModel(
        detectors=model.detectors,
        observables=set(),
        error_mechanisms=list(model.error_mechanisms) * 2,
        detector_coords=model.detector_coords,
    )
    r = assert_failed(check_mechanism_time_span(model, round_axis=-1))
    assert len(r.counter_example_data["mechanisms"]) == 2


# ---------------------------------------------------------------------------
# Deprecated aliases
# ---------------------------------------------------------------------------


def test_aliases_are_declared():
    assert {
        name: a.canonical
        for name, a in CHECK_ALIASES.items()
        if a.canonical == "mechanism_time_span"
    } == {
        "hook_errors": "mechanism_time_span",
        "temporal_span": "mechanism_time_span",
    }
    assert "hook_errors" not in emlint.ALL_CHECKS
    assert "temporal_span" not in emlint.ALL_CHECKS


def test_alias_returns_the_old_verdict_under_the_new_name():
    dem = "\n".join(
        [f"detector(0, 0, {t}) D{t}" for t in range(7)] + ["error(0.01) D1 D5"]
    )
    for alias, legacy in (
        ("hook_errors", check_hook_errors),
        ("temporal_span", check_temporal_span),
    ):
        report = emlint.check(dem, checks={alias: legacy}, context={"round_axis": -1})
        (res,) = report.results
        old = legacy(from_stim_dem(stim.DetectorErrorModel(dem)))
        assert res.name == "mechanism_time_span"
        assert (res.passed, res.status, res.severity) == (
            old.passed,
            old.status,
            old.severity,
        )
        assert res.counter_example == old.counter_example
        assert f"deprecated alias {alias!r} selected" in res.message


def test_alias_without_round_axis_is_skipped():
    report = emlint.check(
        "detector(0,0,0) D0\ndetector(1,0,2) D1\nerror(0.1) D0 D1",
        checks={"hook_errors": check_hook_errors},
    )
    (res,) = report.results
    assert res.name == "mechanism_time_span"
    assert res.status == "skipped"
    assert "deprecated alias 'hook_errors'" in res.message


def test_both_aliases_select_the_whole_check():
    report = emlint.check(
        "\n".join(
            [f"detector(0, 0, {t}) D{t}" for t in range(7)] + ["error(0.01) D1 D5"]
        ),
        checks={"hook_errors": check_hook_errors, "temporal_span": check_temporal_span},
        context={"round_axis": -1},
    )
    (res,) = report.results
    assert res.counter_example_data is not None
    assert res.counter_example_data["classification"][0]["classes"] == [
        "local",
        "bulk",
    ]


def test_ignored_alias_removes_its_class_from_the_default_battery():
    report = emlint.check(
        "\n".join(
            [f"detector(0, 0, {t}) D{t}" for t in range(7)] + ["error(0.01) D1 D5"]
        ),
        context={"round_axis": -1},
        disabled_checks=["hook_errors"],
    )
    res = next(r for r in report.results if r.name == "mechanism_time_span")
    assert "deprecated alias 'hook_errors' ignored" in res.message
    assert "bulk temporal span" in (res.counter_example or "")
    assert "spatial distance" not in (res.counter_example or "")


def test_custom_check_under_an_alias_name_is_left_alone():
    def custom(model):
        return check_mechanism_time_span(model)

    report = emlint.check("error(0.1) D0 L0", checks={"hook_errors": custom})
    assert [r.name for r in report.results] == ["mechanism_time_span"]
    assert "deprecated" not in report.results[0].message


def test_invalid_max_span_is_reported_without_a_round_axis():
    """A missing round axis must not hide an invalid argument."""
    result = check_mechanism_time_span(_site_model(1, 5), max_span=-1)
    assert result.status == "skipped" and not result.passed
    assert result.counter_example == "invalid max_span: -1"


def test_zero_stride_repeat_matches_its_flattened_verdict():
    """REPEAT coverage for the merged time-span check."""
    coords = "\n".join(f"detector(0, 0, {t}) D{t}" for t in range(7))
    model = from_stim_dem(
        stim.DetectorErrorModel(coords + "\nrepeat 3 {\n error(0.01) D1 D5\n}")
    )
    flat = ErrorModel(
        detectors=set(model.detectors),
        observables=set(),
        error_mechanisms=list(model.flattened()),
        detector_coords=dict(model.detector_coords),
    )
    r = assert_failed(check_mechanism_time_span(model, round_axis=-1))
    f = assert_failed(check_mechanism_time_span(flat, round_axis=-1))
    assert r.severity == "warning"
    assert "D1 D5 has temporal span 4" in r.counter_example
    # Same finding; a zero-stride repeat is evaluated once (one witness for
    # the three identical iterations), the flattened model lists each copy.
    assert set(r.counter_example_data["mechanisms"]) == set(
        f.counter_example_data["mechanisms"]
    )


def test_registered_cross_scope():
    """The bulk class reads model-wide
    boundary rounds, so the check is classified cross-scope."""
    from emlint.checks import CHECK_SPECS

    assert CHECK_SPECS["mechanism_time_span"].scope == "cross_scope"


# ---------------------------------------------------------------------------
# Hypothesis: property-based tests
# ---------------------------------------------------------------------------


@given(left=st.integers(1, 5), right=st.integers(1, 5))
def test_span_at_most_max_span_passes(left, right):
    if abs(left - right) > 1 or left == right:
        return
    assert check_mechanism_time_span(_site_model(left, right), round_axis=-1).passed


@given(left=st.integers(1, 5), gap=st.integers(2, 4))
def test_bulk_span_above_max_span_fails_in_both_classes(left, gap):
    right = left + gap
    if right > 5:
        return
    r = assert_failed(
        check_mechanism_time_span(_site_model(left, right), round_axis=-1)
    )
    assert r.counter_example_data["classification"][0]["classes"] == ["local", "bulk"]


@given(p=st.floats(min_value=1e-4, max_value=0.5))
def test_never_a_verdict_without_round_axis(p):
    model = ErrorModel(
        detectors={0, 1, 2},
        observables=set(),
        error_mechanisms=[ErrorMechanism(p, frozenset({0, 2}), frozenset())],
        detector_coords={i: (0.0, 0.0, float(i)) for i in range(3)},
    )
    assert check_mechanism_time_span(model).status == "skipped"


@settings(deadline=None)
@given(left=st.integers(1, 3), gap=st.integers(0, 2))
def test_short_local_span_never_fails(left, gap):
    """Invariant direction: a local mechanism within max_span always passes."""
    result = check_mechanism_time_span(
        _site_model(left, left + gap, rounds=7), round_axis=-1, max_span=2
    )
    assert result.passed


@settings(deadline=None)
@given(left=st.integers(1, 2), gap=st.integers(3, 4))
def test_long_bulk_span_always_fails(left, gap):
    """Invariant direction: a bulk mechanism beyond max_span always fails."""
    r = assert_failed(
        check_mechanism_time_span(
            _site_model(left, left + gap, rounds=8), round_axis=-1, max_span=2
        )
    )
    assert f"D{left} D{left + gap}" in r.counter_example


@pytest.mark.parametrize(
    ("coords", "axis"),
    [
        # Three coordinates, but the axis is past the first detector's.
        ("detector(0, 0, 0) D0\ndetector(0, 1, 3) D1\n", 5),
        # (x, t): one spatial coordinate left once the axis is removed.
        ("detector(0, 0) D0\ndetector(0, 3) D1\n", 1),
    ],
)
def test_local_skip_message_names_the_round_axis(coords: str, axis: int) -> None:
    """The skip says what is missing: the axis or two spatial coordinates.

    It used to ask for "at least three detector coordinates" even when every
    detector had three.
    """
    from emlint.checks import check_hook_errors

    model = from_stim_dem(stim.DetectorErrorModel("error(0.1) D0 D1\n" + coords))
    result = check_hook_errors(model, round_axis=axis)
    assert result.status == "skipped"
    assert result.counter_example_data["reason"] == "insufficient_coords"
    assert f"round_axis={axis}" in result.message
    assert "three detector coordinates" not in result.message


def test_non_finite_coordinate_is_not_called_missing() -> None:
    model = ErrorModel(
        detectors={0, 1},
        observables=set(),
        error_mechanisms=[ErrorMechanism(0.1, frozenset({0, 1}), frozenset())],
        detector_coords={0: (0.0, 0.0, float("nan")), 1: (0.0, 0.0, 1.0)},
    )
    result = check_mechanism_time_span(model, round_axis=-1)
    assert result.status == "inconclusive"
    assert "missing or non-finite detector coordinates" in result.counter_example
    assert "lack coordinates" not in result.message
    assert "lack finite coordinates: D0" in result.message


def test_hints_name_the_declared_axis_and_do_not_suggest_it_again():
    """Issue #310: with round_axis=0 declared, no hint may say "re-run with
    round_axis=0" or call the axis "Stim's (x, y, t) convention"."""
    from emlint.checks.geometry import _bulk_time_span, _local_time_span

    base = _site_model(1, 5)
    model = ErrorModel(
        detectors=set(base.detectors),
        observables=set(),
        error_mechanisms=list(base.error_mechanisms),
        detector_coords={
            d: (c[2], c[0], c[1]) for d, c in base.detector_coords.items()
        },
    )
    merged = assert_failed(check_mechanism_time_span(model, round_axis=0))
    local = assert_failed(
        _local_time_span(model, 1, 1.5, 2, 5, 0, "mechanism_time_span", [])
    )
    bulk = assert_failed(_bulk_time_span(model, 1, 5, 0, "mechanism_time_span", []))
    for r in (merged, local, bulk):
        assert r.hint is not None
        assert "declared round axis round_axis=0" in r.hint
        assert "round_axis=0 or --context round_axis=0" not in r.hint
        assert "(round_axis=0)" not in r.hint
        assert "x, y, t" not in r.hint
        assert "round_axis=-1" in r.hint
