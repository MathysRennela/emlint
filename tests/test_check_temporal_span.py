"""Tests for check_temporal_span.

check_temporal_span flags bulk mechanisms with excessive temporal span.
"""

from __future__ import annotations

from hypothesis import given
import hypothesis.strategies as st
import pytest

from emlint.checks import check_temporal_span
from emlint.model import ErrorModel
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


def test_fewer_than_three_rounds_skips():
    model = ErrorModel(
        detectors={0, 1},
        observables=set(),
        error_mechanisms=[_mech(0.1, frozenset({0, 1}))],
        detector_coords={0: (0.0, 0.0, 0.0), 1: (0.0, 0.0, 1.0)},
    )
    result = check_temporal_span(model)
    assert result.status == "skipped"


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


def test_round_axis_zero_convention_and_hint():
    """qLDPC-style (round, basis, check_idx) coordinates fail at axis=-1 with hint and pass at axis=0."""
    import emlint
    from emlint.checks import ALL_CHECKS

    # Round on axis 0 (0..3), basis on axis 1 (0), check index on axis 2 (0..4).
    dem_lines = [
        "detector(0, 0, 0) D0",
        "detector(1, 0, 1) D1",
        "detector(1, 0, 3) D2",
        "detector(2, 0, 1) D3",
        "detector(3, 0, 4) D4",
        "error(0.01) D1 D2 L0",
        "error(0.01) D1 D3",
        "error(0.01) D0 D1",
        "error(0.01) D3 D4",
    ]
    dem_text = "\n".join(dem_lines) + "\n"
    # Registry path: the merged check (both classes) with the declared
    # pre-merge default axis.
    selected = {"mechanism_time_span": ALL_CHECKS["mechanism_time_span"]}

    default_report = emlint.check(dem_text, checks=selected, context={"round_axis": -1})
    (res_def,) = default_report.results
    assert res_def.name == "mechanism_time_span"
    assert not res_def.passed
    assert res_def.hint is not None
    assert "round_axis=0" in res_def.hint
    classes = {
        cls
        for entry in res_def.counter_example_data["classification"]
        for cls in entry["classes"]
    }
    assert classes == {"local", "bulk"}

    fixed_report = emlint.check(dem_text, checks=selected, context={"round_axis": 0})
    (res_fix,) = fixed_report.results
    assert res_fix.passed

    with pytest.raises(ValueError, match="round_axis must be an integer"):
        emlint.check(dem_text, checks=selected, context={"round_axis": True})
    with pytest.raises(ValueError, match="round_axis must be an integer"):
        emlint.check(dem_text, checks=selected, context={"round_axis": "not_an_int"})


# ---------------------------------------------------------------------------
# Hypothesis: property-based tests
# ---------------------------------------------------------------------------


def _bulk_model(span: int) -> ErrorModel:
    # Detectors 0 and 3 pin the first and last rounds so D1-D2 is in the bulk.
    return ErrorModel(
        detectors={0, 1, 2, 3},
        observables=set(),
        error_mechanisms=[_mech(0.01, frozenset({1, 2}))],
        detector_coords={
            0: (0.0, 0.0, 0.0),
            1: (0.0, 0.0, 1.0),
            2: (0.0, 0.0, float(1 + span)),
            3: (0.0, 0.0, float(2 + span)),
        },
    )


@given(
    max_span=st.integers(min_value=1, max_value=6),
    slack=st.integers(min_value=0, max_value=6),
)
def test_bulk_mechanism_within_max_span_passes(max_span: int, slack: int):
    span = max_span - min(slack, max_span)
    result = check_temporal_span(_bulk_model(span), max_span=max_span)
    assert result.passed
    assert result.counter_example is None


@given(
    max_span=st.integers(min_value=1, max_value=6),
    excess=st.integers(min_value=1, max_value=6),
)
def test_bulk_mechanism_exceeding_max_span_fails(max_span: int, excess: int):
    model = _bulk_model(max_span + excess)
    result = assert_failed(check_temporal_span(model, max_span=max_span))
    assert result.severity == "warning"
    assert "D1" in result.counter_example
