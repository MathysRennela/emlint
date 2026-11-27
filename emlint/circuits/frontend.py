"""Frontend: lower a stim.Circuit into a CircuitContext."""

from __future__ import annotations

import stim

from emlint.frontends import from_stim_dem

from .context import CircuitContext


def from_circuit(circuit: stim.Circuit | str, **dem_options):
    """Lower a ``stim.Circuit`` (or its text form) into a ``CircuitContext``.

    ``dem_options`` are forwarded to ``stim.Circuit.detector_error_model``;
    they are load-bearing for any downstream identity comparison (e.g.
    ``decompose_errors`` changes both the mechanism set and the graphlike
    decomposition), so callers should pass the same options consistently.
    """
    if isinstance(circuit, str):
        circuit = stim.Circuit(circuit)
    if not isinstance(circuit, stim.Circuit):
        raise TypeError("expected a stim.Circuit")
    try:
        dem = circuit.detector_error_model(**dem_options)
        model = from_stim_dem(dem)
    except ValueError as exc:
        return CircuitContext(
            circuit=circuit,
            dem=None,
            model=None,
            dem_options=dem_options,
            dem_error=str(exc),
        )
    return CircuitContext(
        circuit=circuit,
        dem=dem,
        model=model,
        dem_options=dem_options,
        dem_error=None,
    )
