from __future__ import annotations

import itertools

from hypothesis import given
import hypothesis.strategies as st
import pytest
import stim

from emlint.frontends import from_stim_dem
from emlint.model import ErrorMechanism, ErrorModel
from emlint.checks import check_gauge_detectors
from helpers import _mech, _model, assert_failed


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

    clean = from_stim_dem(
        stim.DetectorErrorModel(
            "error(0.01) D0 L0\ndetector D0\nlogical_observable L0\n"
        )
    )
    assert check_gauge_detectors(clean).passed
