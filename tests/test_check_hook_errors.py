"""Tests for check_hook_errors.

check_hook_errors flags local mechanisms spanning too many measurement rounds.
"""

from __future__ import annotations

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


# ---------------------------------------------------------------------------
# Hypothesis
# ---------------------------------------------------------------------------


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
