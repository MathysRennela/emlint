"""Tests for check_temporal_span.

check_temporal_span flags bulk mechanisms with excessive temporal span.
"""

from __future__ import annotations

import pytest

from emlint.checks import check_temporal_span
from emlint.model import ErrorModel, ErrorMechanism
from helpers import _mech, _model, assert_failed

# ---------------------------------------------------------------------------
# Passing cases
# ---------------------------------------------------------------------------


def test_no_coords_skips():
    model = _model(_mech(0.1, frozenset({0, 1})))
    result = check_temporal_span(model)
    assert not result.passed
    assert result.status == "skipped"


def test_short_span_passes():
    model = ErrorModel(
        detectors={0, 1, 2, 3},
        observables=set(),
        error_mechanisms=[_mech(0.1, frozenset({1, 2}))],
        detector_coords={
            0: (0.0, 0.0, 0.0),
            1: (0.0, 0.0, 1.0),
            2: (0.0, 0.0, 2.0),
            3: (0.0, 0.0, 3.0),
        },
    )
    # mechanism span 1 <= 1, passes
    result = check_temporal_span(model)
    assert result.passed


# ---------------------------------------------------------------------------
# Failing cases
# ---------------------------------------------------------------------------


def test_long_bulk_span_flagged():
    model = ErrorModel(
        detectors={0, 1, 2, 3},
        observables=set(),
        error_mechanisms=[_mech(0.1, frozenset({1, 2}))],
        detector_coords={
            0: (0.0, 0.0, 0.0),
            1: (0.0, 0.0, 1.0),
            2: (0.0, 0.0, 3.0),
            3: (0.0, 0.0, 4.0),
        },
    )
    result = assert_failed(check_temporal_span(model))
    assert result.severity == "warning"
    assert "D1 D2" in result.counter_example


# ---------------------------------------------------------------------------
# Hypothesis
# ---------------------------------------------------------------------------


def test_fewer_than_three_rounds_skips():
    model = ErrorModel(
        detectors={0, 1},
        observables=set(),
        error_mechanisms=[_mech(0.1, frozenset({0, 1}))],
        detector_coords={0: (0.0, 0.0, 0.0), 1: (0.0, 0.0, 1.0)},
    )
    result = check_temporal_span(model)
    assert result.status == "skipped"


def test_expected_detector_ids_remove_phantom_boundary_detectors():
    model = ErrorModel(
        detectors=set(range(10)),
        observables=set(),
        error_mechanisms=[_mech(0.1, frozenset({5, 7}))],
        detector_coords={
            5: (0.0, 0.0, 0.0),
            7: (0.0, 0.0, 1.0),
            9: (0.0, 0.0, 2.0),
        },
        expected_detector_ids=frozenset({5, 7, 9}),
    )

    result = check_temporal_span(model)

    assert result.status == "verdict"
    assert result.passed


def test_mixed_coordinate_dimensions_inconclusive():
    model = ErrorModel(
        detectors={0, 1},
        observables=set(),
        error_mechanisms=[_mech(0.1, frozenset({0, 1}))],
        detector_coords={
            0: (0.0, 0.0, 0.0),
            1: (1.0, 0.0),
        },
    )
    result = check_temporal_span(model)
    assert not result.passed
    assert result.status == "inconclusive"
