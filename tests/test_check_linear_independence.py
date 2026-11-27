"""Tests for check_linear_independence.

check_linear_independence verifies observable independence (error on
dependent observable rows) and detector redundancy against a declared family
expectation.
"""

from __future__ import annotations

import pytest
from hypothesis import given
import hypothesis.strategies as st

from emlint.checks import check_linear_independence
from emlint.model import ErrorModel, ErrorMechanism
from helpers import _mech, _model, assert_failed

# ---------------------------------------------------------------------------
# Passing cases
# ---------------------------------------------------------------------------


def test_independent_observables_pass_subcheck1():
    model = _model(
        _mech(0.1, frozenset({0}), frozenset({0})),
        _mech(0.1, frozenset({1}), frozenset({1})),
    )
    result = check_linear_independence(model, expected_redundancy=0)
    assert result.passed
    assert result.severity == "warning"


def test_empty_model_with_single_observable_skips():
    result = check_linear_independence(_model())
    assert not result.passed
    assert result.status == "skipped"


# ---------------------------------------------------------------------------
# Failing cases
# ---------------------------------------------------------------------------


def test_dependent_observables_flagged_as_warning():
    model = _model(_mech(0.1, frozenset({0}), frozenset({0, 1})))
    result = assert_failed(check_linear_independence(model, expected_redundancy=0))
    assert result.severity == "warning"
    assert "L1 = L0" in result.counter_example


def test_witness_names_combination():
    model = _model(
        _mech(0.1, frozenset({0}), frozenset({0, 2})),
        _mech(0.1, frozenset({1}), frozenset({1, 2})),
    )
    result = assert_failed(check_linear_independence(model))
    assert "L2 = L0 ⊕ L1" in result.counter_example


def test_incomplete_expected_detector_ids_cannot_hide_redundancy_mismatch():
    # Detector incidence D0={m0}, D1={m0,m1}, D2={m1,m2}, D3={m2}:
    # rank 3 over four declared detectors, so redundancy 1, not 0.
    model = _model(
        _mech(0.1, frozenset({0, 1})),
        _mech(0.1, frozenset({1, 2})),
        _mech(0.1, frozenset({2, 3})),
    )
    model.expected_detector_ids = frozenset({0, 1, 2})

    result = assert_failed(check_linear_independence(model, expected_redundancy=0))

    assert result.counter_example_data["redundancy"] == 1
    assert "surplus" in result.counter_example


# ---------------------------------------------------------------------------
# Hypothesis: property-based tests
# ---------------------------------------------------------------------------


@given(st.integers(min_value=1, max_value=4))
def test_single_observable_no_mechanisms_skips(n):
    # With no mechanisms and one observable, the check skips.
    model = ErrorModel(detectors=set(), observables={0}, error_mechanisms=[])
    result = check_linear_independence(model)
    assert result.status == "skipped"
