"""Tests for check_boundary_symmetry."""

from __future__ import annotations

from hypothesis import given
import hypothesis.strategies as st

from emlint.checks import check_boundary_symmetry
from emlint.model import ErrorMechanism, ErrorModel
from helpers import _mech, _model, assert_failed

# ---------------------------------------------------------------------------
# Passing cases
# ---------------------------------------------------------------------------


def test_single_observable_is_skipped():
    model = _model(_mech(0.1, frozenset({0}), frozenset({0})))
    result = check_boundary_symmetry(model)
    assert result.passed
    assert result.name == "boundary_symmetry"
    assert result.severity == "warning"
    assert result.counter_example is None


def test_balanced_observable_distances_pass():
    model = ErrorModel(
        detectors={0, 1},
        observables={0, 1},
        error_mechanisms=[
            ErrorMechanism(0.1, frozenset({0}), frozenset()),
            ErrorMechanism(0.1, frozenset({0}), frozenset({0})),
            ErrorMechanism(0.1, frozenset({1}), frozenset()),
            ErrorMechanism(0.1, frozenset({1}), frozenset({1})),
        ],
    )
    result = check_boundary_symmetry(model)
    assert result.passed
    assert result.name == "boundary_symmetry"
    assert result.severity == "warning"
    assert result.counter_example is None
    assert "L0=2, L1=2" in result.message


def test_imbalance_within_threshold_passes():
    model = ErrorModel(
        detectors={0},
        observables={0, 1},
        error_mechanisms=[
            ErrorMechanism(0.1, frozenset(), frozenset({0})),
            ErrorMechanism(0.1, frozenset({0}), frozenset()),
            ErrorMechanism(0.1, frozenset({0}), frozenset({1})),
        ],
    )
    result = check_boundary_symmetry(model, max_imbalance=2)
    assert result.passed
    assert result.name == "boundary_symmetry"
    assert result.severity == "warning"
    assert result.counter_example is None


# ---------------------------------------------------------------------------
# Failing cases
# ---------------------------------------------------------------------------


def test_imbalanced_observable_distances_fail():
    model = ErrorModel(
        detectors={0},
        observables={0, 1},
        error_mechanisms=[
            ErrorMechanism(0.1, frozenset(), frozenset({0})),
            ErrorMechanism(0.1, frozenset({0}), frozenset()),
            ErrorMechanism(0.1, frozenset({0}), frozenset({1})),
        ],
    )
    r = assert_failed(check_boundary_symmetry(model))
    assert r.severity == "warning"
    assert r.status == "verdict"
    assert "L1 distance 2 vs L0 distance 0" in r.counter_example
    assert r.counter_example_data == {
        "distances": {0: 0, 1: 2},
        "imbalance": 2,
        "max_imbalance": 0,
    }


def test_unknown_observable_distance_is_inconclusive():
    """PROD-02 regression: an observable with unknown distance must not be silently
    omitted to produce a passing verdict on the remaining observable(s)."""
    model = ErrorModel(
        detectors={0, 1, 2},
        observables={0, 1},
        error_mechanisms=[
            ErrorMechanism(0.1, frozenset({0, 1}), frozenset({0})),
            ErrorMechanism(0.1, frozenset({2}), frozenset()),
            ErrorMechanism(0.1, frozenset({2}), frozenset({1})),
        ],
    )
    r = assert_failed(check_boundary_symmetry(model))
    assert r.severity == "warning"
    assert r.status == "inconclusive"
    assert "L0" in r.counter_example
    assert r.counter_example_data == {
        "distances": {0: None, 1: 2},
        "unknown": [0],
    }


def test_all_observable_distances_unknown_is_inconclusive():
    model = ErrorModel(
        detectors={0, 1},
        observables={0, 1},
        error_mechanisms=[
            ErrorMechanism(0.1, frozenset({0, 1}), frozenset({0})),
            ErrorMechanism(0.1, frozenset({0, 1}), frozenset({1})),
        ],
    )
    r = assert_failed(check_boundary_symmetry(model))
    assert r.severity == "warning"
    assert r.status == "inconclusive"
    assert "L0, L1" in r.counter_example
    assert r.counter_example_data == {
        "distances": {0: None, 1: None},
        "unknown": [0, 1],
    }


# ---------------------------------------------------------------------------
# Hypothesis: property-based tests
# ---------------------------------------------------------------------------


@given(
    p=st.floats(min_value=1e-4, max_value=0.5, allow_nan=False, allow_infinity=False),
)
def test_symmetric_pair_always_passes(p: float):
    model = ErrorModel(
        detectors={0, 1},
        observables={0, 1},
        error_mechanisms=[
            ErrorMechanism(p, frozenset({0}), frozenset()),
            ErrorMechanism(p, frozenset({0}), frozenset({0})),
            ErrorMechanism(p, frozenset({1}), frozenset()),
            ErrorMechanism(p, frozenset({1}), frozenset({1})),
        ],
    )
    result = check_boundary_symmetry(model)
    assert result.passed
    assert result.severity == "warning"


@given(
    p=st.floats(min_value=1e-4, max_value=0.5, allow_nan=False, allow_infinity=False),
)
def test_asymmetric_pair_always_fails_at_zero_imbalance(p: float):
    model = ErrorModel(
        detectors={0},
        observables={0, 1},
        error_mechanisms=[
            ErrorMechanism(p, frozenset(), frozenset({0})),
            ErrorMechanism(p, frozenset({0}), frozenset()),
            ErrorMechanism(p, frozenset({0}), frozenset({1})),
        ],
    )
    r = assert_failed(check_boundary_symmetry(model, max_imbalance=0))
    assert r.severity == "warning"
    assert "L1 distance 2 vs L0 distance 0" in r.counter_example
