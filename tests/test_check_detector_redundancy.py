"""Tests for check_detector_redundancy (the detector half of the former
linear_independence; gated on a declared ``expected_redundancy``)."""

from __future__ import annotations

from hypothesis import given, settings
import hypothesis.strategies as st
import pytest
import stim

import emlint
from emlint.checks import check_detector_redundancy
from emlint.frontends import from_stim_dem
from emlint.model import ErrorModel
from helpers import _mech, _model, assert_failed


def _dem(text: str) -> ErrorModel:
    return from_stim_dem(stim.DetectorErrorModel(text))


# ---------------------------------------------------------------------------
# Passing cases
# ---------------------------------------------------------------------------


def test_matching_declared_redundancy_passes():
    # D0 and D1 rows are independent: redundancy 0.
    model = _model(
        _mech(0.1, frozenset({0}), frozenset({0})), _mech(0.1, frozenset({1}))
    )
    result = check_detector_redundancy(model, expected_redundancy=0)
    assert result.passed
    assert result.name == "detector_redundancy"
    assert result.severity == "warning"
    assert result.counter_example is None


def test_dependent_detector_rows_match_a_declared_surplus():
    # Every mechanism flips D0 and D1 together: rows equal, redundancy 1.
    model = _model(
        _mech(0.1, frozenset({0, 1}), frozenset({0})), _mech(0.1, frozenset({0, 1}))
    )
    result = check_detector_redundancy(model, expected_redundancy=1)
    assert result.passed
    assert result.counter_example is None


def test_repeat_block_matches_its_flattened_redundancy():
    """REPEAT coverage; the check evaluates the flattened model."""
    model = _dem(
        "repeat 4 {\n error(0.1) D0 D1\n shift_detectors 2\n}\nerror(0.1) D0 L0"
    )
    flat = ErrorModel(
        detectors=set(model.detectors),
        observables=set(model.observables),
        error_mechanisms=list(model.flattened()),
    )
    for expected in range(5):
        assert (
            check_detector_redundancy(model, expected_redundancy=expected).passed
            == check_detector_redundancy(flat, expected_redundancy=expected).passed
        )
    # Stim declares D0..D8 (the last shift), the rows have rank 5 (four pair
    # mechanisms plus the D0 L0 one): redundancy 9 - 5 = 4.
    assert check_detector_redundancy(model, expected_redundancy=4).passed


def test_context_routes_expected_redundancy():
    report = emlint.check(
        "error(0.1) D0 D1 L0\nerror(0.1) D0 D1",
        checks={"detector_redundancy": emlint.ALL_CHECKS["detector_redundancy"]},
        context={"expected_redundancy": 1},
    )
    (result,) = report.results
    assert result.passed


# ---------------------------------------------------------------------------
# Failing cases
# ---------------------------------------------------------------------------


def test_without_expectation_is_skipped_never_a_pass():
    result = check_detector_redundancy(_model(_mech(0.1, frozenset({0}))))
    assert not result.passed
    assert result.status == "skipped"
    assert result.counter_example == "skipped: no declared family expectation"


@pytest.mark.parametrize("bad", [-1, True, 1.5, "2"])
def test_invalid_expectation_is_skipped(bad):
    result = check_detector_redundancy(_model(_mech(0.1, frozenset({0}))), bad)
    assert not result.passed and result.status == "skipped"
    assert "invalid expected_redundancy" in (result.counter_example or "")


def test_surplus_fails_with_its_counts():
    model = _model(
        _mech(0.1, frozenset({0, 1}), frozenset({0})), _mech(0.1, frozenset({0, 1}))
    )
    r = assert_failed(check_detector_redundancy(model, expected_redundancy=0))
    assert r.name == "detector_redundancy"
    assert r.severity == "warning"
    assert "redundancy |D| - rank = 1, expected 0 (surplus 1)" in r.counter_example
    assert r.counter_example_data["direction"] == "surplus"


def test_deficit_fails_with_its_counts():
    model = _model(
        _mech(0.1, frozenset({0}), frozenset({0})), _mech(0.1, frozenset({1}))
    )
    r = assert_failed(check_detector_redundancy(model, expected_redundancy=2))
    assert r.severity == "warning"
    assert "deficit 2" in r.counter_example
    assert r.counter_example_data["delta"] == 2


def test_dependent_observables_skip():
    model = _model(
        _mech(0.1, frozenset({0}), frozenset({0, 1})), _mech(0.1, frozenset({1}))
    )
    result = check_detector_redundancy(model, expected_redundancy=0)
    assert result.status == "skipped" and not result.passed
    assert "dependent observables" in (result.counter_example or "")


# ---------------------------------------------------------------------------
# Hypothesis: property-based tests
# ---------------------------------------------------------------------------


@settings(deadline=None)
@given(
    dets=st.lists(st.frozensets(st.integers(0, 6), min_size=1), min_size=1, max_size=6),
    expected=st.integers(0, 6),
)
def test_verdict_is_equality_with_the_measured_redundancy(dets, expected):
    """Pass iff the declared expectation equals |D| - rank; never both."""
    model = _model(
        _mech(0.1, frozenset({0}), frozenset({0})),
        *[_mech(0.1, d) for d in dets],
    )
    result = check_detector_redundancy(model, expected_redundancy=expected)
    assert result.status == "verdict"
    measured = check_detector_redundancy(model, expected_redundancy=0)
    redundancy = (
        0 if measured.passed else measured.counter_example_data["redundancy"]  # type: ignore[index]
    )
    assert result.passed == (redundancy == expected)


@settings(deadline=None)
@given(dets=st.frozensets(st.integers(0, 6), min_size=1), p=st.floats(1e-4, 0.5))
def test_adding_a_zero_probability_copy_never_changes_the_verdict(dets, p):
    base = _model(_mech(p, dets, frozenset({0})))
    with_zero = _model(_mech(p, dets, frozenset({0})), _mech(0.0, dets))
    for expected in range(3):
        assert (
            check_detector_redundancy(base, expected_redundancy=expected).passed
            == check_detector_redundancy(with_zero, expected_redundancy=expected).passed
        )
