"""Tests for ``emlint.testing`` pytest helper and import isolation."""

from __future__ import annotations

import copy
import subprocess
import sys

import pytest
import stim

from emlint.model import ErrorModel
from emlint.report import PropertyResult
from emlint.testing import assert_valid, make_assert_valid_fixture
from helpers import _mech, _model

PASSING_DEM = "detector D0\nerror(0.01) D0 L0\n"
ERROR_DEM = "detector D0\nerror(0.01) L0\n"
WARNING_DEM = "detector D0\nerror(0.01) D0 L0\nerror(0.02) D0 D0 D0 L0\n"


# ---------------------------------------------------------------------------
# Passing cases
# ---------------------------------------------------------------------------


def test_assert_valid_passes_raw_dem_and_stim_dem() -> None:
    rep_str = assert_valid(PASSING_DEM)
    assert rep_str.all_passed()

    rep_dem = assert_valid(stim.DetectorErrorModel(PASSING_DEM))
    assert rep_dem.all_passed()


def test_assert_valid_passes_dynamically_generated_circuit() -> None:
    circuit = stim.Circuit.generated(
        "repetition_code:memory",
        distance=3,
        rounds=2,
        before_round_data_depolarization=0.001,
        before_measure_flip_probability=0.001,
    )
    report = assert_valid(
        circuit,
        dem_options={"decompose_errors": True},
        allow_warnings=True,
    )
    assert report.num_detectors > 0
    assert report.num_observables == 1
    assert not report.has_errors()


def test_assert_valid_passes_error_model_directly() -> None:
    model = _model(_mech(0.01, frozenset({0}), frozenset({0})))
    report = assert_valid(model)
    assert report.all_passed()


def test_assert_valid_error_model_keeps_metadata_and_matches_check() -> None:
    # expected_observables=2 declares an L1 the DEM never references: an
    # error under emlint.check. assert_valid(ErrorModel) must agree, and must
    # neither erase nor mutate the caller's metadata.
    import emlint
    from emlint.frontends import from_stim_dem

    dem_text = "error(0.1) D0 L0\nerror(0.1) D0 D1\nerror(0.1) D1\n"
    assert emlint.check(dem_text, context={"expected_observables": 2}).has_errors()

    model = from_stim_dem(stim.DetectorErrorModel(dem_text))
    model.expected_observables = 2
    snapshot = copy.deepcopy(model)
    with pytest.raises(AssertionError, match="observable_coverage"):
        assert_valid(model, allow_warnings=True, allow_inconclusive=True)
    assert model == snapshot

    # Context still overrides model metadata when it sets the field.
    report = assert_valid(
        model,
        context={"expected_observables": 1},
        allow_warnings=True,
        allow_inconclusive=True,
    )
    assert not report.has_errors()
    assert model == snapshot


def test_assert_valid_error_model_shares_check_dispatcher() -> None:
    # The ErrorModel path runs emlint.check's dispatcher, so its results
    # (including the substrate-failure inconclusive cascade) are identical.
    import emlint
    from emlint.frontends import from_stim_dem

    dem_text = "error(0.1) L0\nerror(0.1) D0 D1\n"
    via_check = emlint.check(dem_text)
    model = from_stim_dem(stim.DetectorErrorModel(dem_text))
    with pytest.raises(AssertionError) as excinfo:
        assert_valid(model, allow_warnings=True)
    assert any(r.status == "inconclusive" for r in via_check.results)
    for res in via_check.results:
        if res.status == "inconclusive" or (
            res.status == "verdict" and not res.passed and res.severity == "error"
        ):
            assert res.name in str(excinfo.value)


def test_assert_valid_allow_warnings_permits_warnings_only() -> None:
    report = assert_valid(WARNING_DEM, allow_warnings=True)
    assert not report.has_errors()
    assert report.has_warnings()


def test_assert_valid_info_findings_never_fail() -> None:
    def _info_finding(_model: ErrorModel) -> PropertyResult:
        return PropertyResult(
            name="custom_info",
            passed=False,
            severity="info",
            message="informational note",
            counter_example="note",
            counter_example_data={"k": 1},
        )

    report = assert_valid(PASSING_DEM, checks={"custom_info": _info_finding})
    assert not report.results[0].passed
    assert report.results[0].severity == "info"


def test_make_assert_valid_fixture_forwards_defaults_and_overrides() -> None:
    bound = make_assert_valid_fixture(allow_warnings=True)
    assert bound(WARNING_DEM).has_warnings()
    with pytest.raises(AssertionError, match="duplicates"):
        bound(WARNING_DEM, allow_warnings=False)


# ---------------------------------------------------------------------------
# Failing cases
# ---------------------------------------------------------------------------


def test_assert_valid_raises_readable_summary_on_error() -> None:
    with pytest.raises(AssertionError) as exc_info:
        assert_valid(ERROR_DEM)
    msg = str(exc_info.value)
    assert "emlint.testing.assert_valid failed" in msg
    assert "[error] detectability" in msg
    assert "counter-example:" in msg


def test_assert_valid_fails_on_warning_by_default() -> None:
    with pytest.raises(AssertionError, match=r"\[warning\] duplicates"):
        assert_valid(WARNING_DEM)


def test_assert_valid_fails_on_uncompilable_circuit() -> None:
    bad_circuit = stim.Circuit("H 0\nM 0\nDETECTOR rec[-1]\n")
    with pytest.raises(AssertionError, match="circuit could not compile"):
        assert_valid(bad_circuit)


def test_assert_valid_fails_on_inconclusive_unless_allowed() -> None:
    # strict-dem requires circuit_role + complete_syndrome for detectability -> inconclusive.
    with pytest.raises(AssertionError, match=r"\[inconclusive\] detectability"):
        assert_valid(PASSING_DEM, profile="strict-dem")
    report = assert_valid(PASSING_DEM, profile="strict-dem", allow_inconclusive=True)
    assert report.has_inconclusive()


def test_assert_valid_rejects_dem_options_for_non_circuit() -> None:
    with pytest.raises(ValueError, match="dem_options is only valid"):
        assert_valid(PASSING_DEM, dem_options={"decompose_errors": True})


# ---------------------------------------------------------------------------
# Import isolation (core emlint must never depend on pytest)
# ---------------------------------------------------------------------------


def test_core_import_does_not_require_pytest() -> None:
    code = (
        "import sys; "
        "sys.modules['pytest'] = None; "
        "import emlint, emlint.testing; "
        "assert 'pytest' not in sys.modules or sys.modules['pytest'] is None; "
        "rep = emlint.testing.assert_valid('detector D0\\nerror(0.01) D0 L0\\n'); "
        "assert rep.all_passed()"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


# ---------------------------------------------------------------------------
# Empty selections and vacuous reports (v0.2.7)
# ---------------------------------------------------------------------------


def test_assert_valid_rejects_empty_check_selection() -> None:
    with pytest.raises(ValueError, match="no checks selected"):
        assert_valid(PASSING_DEM, checks={})
    with pytest.raises(ValueError, match="no checks selected"):
        assert_valid(_model(_mech(0.01, [0], [0])), checks={})


def test_assert_valid_fails_vacuous_report_by_default() -> None:
    with pytest.raises(AssertionError, match="vacuous"):
        assert_valid(stim.DetectorErrorModel("detector D0\n"))
    with pytest.raises(AssertionError, match="vacuous"):
        make_assert_valid_fixture()(stim.DetectorErrorModel(""))


def test_assert_valid_allow_vacuous_restores_passing() -> None:
    report = assert_valid(stim.DetectorErrorModel("detector D0\n"), allow_vacuous=True)
    assert report.is_vacuous
    bound = make_assert_valid_fixture(allow_vacuous=True)
    assert bound(stim.DetectorErrorModel("")).is_vacuous
