"""Circuit-extension smoke tests (circlint minimal slice, v0.2.6 P4)."""

from __future__ import annotations

import pytest
import stim

from emlint.circuits import (
    check_record_lookback,
    check_noiseless_detector_determinism,
    from_circuit,
)


def test_from_circuit_builds_context_and_dem_model():
    context = from_circuit(stim.Circuit("M 0\nDETECTOR rec[-1]"))
    assert context.circuit.num_measurements == 1
    assert context.dem.num_detectors == 1
    assert len(context.model.detectors) == 1


def test_record_validity_passes_for_resolvable_targets():
    context = from_circuit(
        stim.Circuit("M 0\nDETECTOR rec[-1]\nOBSERVABLE_INCLUDE(0) rec[-1]")
    )
    assert check_record_lookback(context).passed


def test_noiseless_determinism_is_explicitly_inconclusive_on_no_variation():
    context = from_circuit(stim.Circuit("M 0\nDETECTOR rec[-1]"))
    result = check_noiseless_detector_determinism(context)
    assert result.status == "inconclusive"
    assert not result.passed


def test_circuit_subpackage_is_importable():
    import emlint.circuits  # noqa: F401

    assert emlint.circuits.from_circuit is not None


def test_from_circuit_records_immutable_dem_options():
    import pytest

    context = from_circuit(
        stim.Circuit("X_ERROR(0.01) 0\nM 0\nDETECTOR rec[-1]"),
        decompose_errors=True,
    )
    assert context.dem is not None
    assert context.model is not None
    assert context.dem_error is None
    assert dict(context.dem_options) == {"decompose_errors": True}
    with pytest.raises(TypeError):
        context.dem_options["decompose_errors"] = False  # type: ignore[index]


def test_from_circuit_surfaces_unbuildable_dem_without_silent_pass():
    context = from_circuit(stim.Circuit("H 0\nM 0\nH 0\nM 0\nDETECTOR rec[-1] rec[-2]"))
    assert context.dem is None
    assert context.model is None
    assert context.dem_error is not None
    det_res = check_noiseless_detector_determinism(context)
    assert det_res.status == "verdict"
    assert not det_res.passed
    assert det_res.severity == "error"


def test_from_circuit_defers_dem_lowering_until_accessed():
    """Pure circuit checks must not trigger eager DEM derivation."""
    context = from_circuit(
        stim.Circuit("R 0\nX_ERROR(0.01) 0\nM 0\nM 0\nDETECTOR rec[-1] rec[-2]")
    )
    assert object.__getattribute__(context, "_dem_loader") is not None
    det_res = check_noiseless_detector_determinism(context)
    assert det_res.passed
    # Still deferred after running a pure circuit check.
    assert object.__getattribute__(context, "_dem_loader") is not None
    # Materializes once on first .model/.dem/.dem_error access.
    assert context.model is not None
    assert context.dem is not None
    assert context.dem_error is None
    assert object.__getattribute__(context, "_dem_loader") is None


def test_from_circuit_rejects_invalid_dem_options_eagerly():
    """Deferred lowering must not defer an invalid-option error."""
    circuit = stim.Circuit("R 0\nX_ERROR(0.01) 0\nM 0\nDETECTOR rec[-1]")
    with pytest.raises(TypeError):
        from_circuit(circuit, bogus_option=True)
    with pytest.raises(TypeError):
        from_circuit(circuit, decompose_errors="yes")
