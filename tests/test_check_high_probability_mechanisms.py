"""Tests for check_high_probability_mechanisms."""

from __future__ import annotations

from hypothesis import given
import hypothesis.strategies as st
import pytest

from emlint.checks import check_high_probability_mechanisms
from emlint.model import ErrorModel
from helpers import _mech, _model, assert_failed

# ---------------------------------------------------------------------------
# Passing cases
# ---------------------------------------------------------------------------


def test_empty_model_passes():
    model = ErrorModel(detectors=set(), observables=set(), error_mechanisms=[])
    result = check_high_probability_mechanisms(model)
    assert result.passed
    assert result.severity == "warning"


def test_low_probability_passes():
    result = check_high_probability_mechanisms(_model(_mech(0.1)))
    assert result.passed


def test_at_threshold_passes():
    result = check_high_probability_mechanisms(_model(_mech(0.3)))
    assert result.passed


# ---------------------------------------------------------------------------
# Failing cases
# ---------------------------------------------------------------------------


def test_above_threshold_fails():
    result = check_high_probability_mechanisms(_model(_mech(0.4)))
    assert not result.passed
    assert result.severity == "warning"
    assert result.counter_example is not None


def test_counter_example_names_mechanism():
    m = _mech(0.4, detectors=frozenset({2}))
    result = assert_failed(check_high_probability_mechanisms(_model(m)))
    assert "0.4" in result.counter_example
    assert "D2" in result.counter_example


def test_custom_threshold():
    result = check_high_probability_mechanisms(_model(_mech(0.25)), threshold=0.2)
    assert not result.passed


@pytest.mark.parametrize("p", [0.01, 0.1, 0.29, 0.3])
def test_valid_never_fail(p):
    assert check_high_probability_mechanisms(_model(_mech(p))).passed


def test_allow_erasure_passes_high_probability_mechanism():
    # With the flag set the effective threshold becomes 1.0, so a heralded
    # erasure-class mechanism (p in (0, 1]) no longer trips the check.
    result = check_high_probability_mechanisms(_model(_mech(0.99)), allow_erasure=True)
    assert result.passed
    assert "≤ 1.0" in result.message


def test_allow_erasure_false_still_flags_high_probability_mechanism():
    result = check_high_probability_mechanisms(_model(_mech(0.99)), allow_erasure=False)
    assert not result.passed


def test_allow_erasure_must_be_boolean():
    result = check_high_probability_mechanisms(_model(_mech(0.1)), allow_erasure="yes")
    assert result.status == "skipped"
    assert "allow_erasure must be a boolean" in result.message


# ---------------------------------------------------------------------------
# Hypothesis: property-based tests
# ---------------------------------------------------------------------------


@given(
    p=st.floats(min_value=1e-4, max_value=0.3),
    dets=st.frozensets(st.integers(0, 10), min_size=1),
)
def test_at_or_below_default_threshold_always_passes(p: float, dets: frozenset[int]):
    result = check_high_probability_mechanisms(_model(_mech(p, dets)))
    assert result.passed
    assert result.counter_example is None


@given(
    p=st.floats(min_value=0.3001, max_value=0.5),
    dets=st.frozensets(st.integers(0, 10), min_size=1),
)
def test_above_default_threshold_always_fails(p: float, dets: frozenset[int]):
    result = assert_failed(check_high_probability_mechanisms(_model(_mech(p, dets))))
    assert result.severity == "warning"
    assert f"D{min(dets)}" in result.counter_example
