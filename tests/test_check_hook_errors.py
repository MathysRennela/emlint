"""Tests for check_hook_errors.

check_hook_errors flags local mechanisms spanning too many measurement rounds.
"""

from __future__ import annotations

from hypothesis import given
import hypothesis.strategies as st
import pytest

from emlint.checks import check_hook_errors
from emlint.model import ErrorModel, ErrorMechanism
from helpers import _mech, _model, assert_failed

# ---------------------------------------------------------------------------
# Passing cases
# ---------------------------------------------------------------------------


def test_no_coords_skips():
    model = _model(_mech(0.1, frozenset({0, 1})))
    result = check_hook_errors(model)
    assert not result.passed
    assert result.status == "skipped"


def test_short_span_passes():
    model = ErrorModel(
        detectors={0, 1},
        observables=set(),
        error_mechanisms=[_mech(0.1, frozenset({0, 1}))],
        detector_coords={
            0: (0.0, 0.0, 0.0),
            1: (1.0, 0.0, 0.0),
        },
    )
    result = check_hook_errors(model)
    assert result.passed


# ---------------------------------------------------------------------------
# Failing cases
# ---------------------------------------------------------------------------


def test_long_span_flagged():
    model = ErrorModel(
        detectors={0, 1},
        observables=set(),
        error_mechanisms=[_mech(0.1, frozenset({0, 1}))],
        detector_coords={
            0: (0.0, 0.0, 0.0),
            1: (1.0, 0.0, 2.0),
        },
    )
    result = assert_failed(check_hook_errors(model))
    assert result.severity == "warning"
    assert "D0 D1" in result.counter_example


def test_invalid_max_weight_skips():
    model = ErrorModel(
        detectors={0, 1},
        observables=set(),
        error_mechanisms=[_mech(0.1, frozenset({0, 1}))],
        detector_coords={0: (0.0, 0.0, 0.0), 1: (1.0, 0.0, 0.0)},
    )
    result = check_hook_errors(model, max_weight=1)
    assert result.status == "skipped"


def test_mixed_coordinate_dimensions_inconclusive():
    model = ErrorModel(
        detectors={0, 1},
        observables=set(),
        error_mechanisms=[_mech(0.1, frozenset({0, 1}))],
        detector_coords={
            0: (0.0, 0.0, 0.0),
            1: (1.0, 0.0),  # different dimension
        },
    )
    result = check_hook_errors(model)
    assert not result.passed
    assert result.status == "inconclusive"


# ---------------------------------------------------------------------------
# Hypothesis: property-based tests
# ---------------------------------------------------------------------------


def _two_detector_model(dx: float, dy: float, span: int) -> ErrorModel:
    return ErrorModel(
        detectors={0, 1},
        observables=set(),
        error_mechanisms=[_mech(0.01, frozenset({0, 1}))],
        detector_coords={0: (0.0, 0.0, 0.0), 1: (dx, dy, float(span))},
    )


# Spatial offsets within [-1, 1]^2 stay under the default max_spatial_distance
# (1.5 > sqrt(2)), so every generated mechanism is "local".
_local_offset = st.floats(min_value=-1.0, max_value=1.0)


@given(
    max_span=st.integers(min_value=0, max_value=6),
    slack=st.integers(min_value=0, max_value=6),
    dx=_local_offset,
    dy=_local_offset,
)
def test_local_mechanism_within_max_span_passes(
    max_span: int, slack: int, dx: float, dy: float
):
    span = max_span - min(slack, max_span)
    result = check_hook_errors(_two_detector_model(dx, dy, span), max_span=max_span)
    assert result.passed
    assert result.counter_example is None


@given(
    max_span=st.integers(min_value=0, max_value=6),
    excess=st.integers(min_value=1, max_value=6),
    dx=_local_offset,
    dy=_local_offset,
)
def test_local_mechanism_exceeding_max_span_fails(
    max_span: int, excess: int, dx: float, dy: float
):
    model = _two_detector_model(dx, dy, max_span + excess)
    result = assert_failed(check_hook_errors(model, max_span=max_span))
    assert result.severity == "warning"
    assert "D0" in result.counter_example
