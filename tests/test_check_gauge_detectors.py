from __future__ import annotations

from hypothesis import given
import hypothesis.strategies as st
import stim

from emlint.frontends import from_stim_dem
from emlint.checks import check_gauge_detectors
from helpers import _mech, _model, assert_failed

# ---------------------------------------------------------------------------
# Passing cases
# ---------------------------------------------------------------------------


def test_clean_detector_passes() -> None:
    clean = from_stim_dem(
        stim.DetectorErrorModel(
            "error(0.01) D0 L0\ndetector D0\nlogical_observable L0\n"
        )
    )
    result = check_gauge_detectors(clean)
    assert result.passed
    assert result.counter_example is None


# ---------------------------------------------------------------------------
# Failing cases
# ---------------------------------------------------------------------------


def test_gauge_detector_pair_from_tsim() -> None:
    # tsim test/unit/noise/test_dem.py::test_get_detector_error_model_with_gauge_detectors
    # keeps error(0.5) D0 and drops the observable-only gauge error.
    model = from_stim_dem(
        stim.DetectorErrorModel(
            "error(0.5) D0\nerror(0.01) D0 L0\ndetector D0\nlogical_observable L0\n"
        )
    )
    result = assert_failed(check_gauge_detectors(model))
    assert result.severity == "warning"
    assert "error(0.5) D0" in result.counter_example


# ---------------------------------------------------------------------------
# Hypothesis: property-based tests
# ---------------------------------------------------------------------------


@given(
    d=st.integers(0, 10),
    p=st.floats(min_value=1e-4, max_value=0.49),
)
def test_sub_half_single_detector_never_flagged_as_gauge(d: int, p: float) -> None:
    model = _model(_mech(p, frozenset({d}), frozenset({0})))
    result = check_gauge_detectors(model)
    assert result.passed


@given(d=st.integers(0, 10))
def test_half_prob_single_detector_always_flagged(d: int) -> None:
    model = _model(_mech(0.5, frozenset({d})))
    result = assert_failed(check_gauge_detectors(model))
    assert result.severity == "warning"
    assert f"D{d}" in result.counter_example
