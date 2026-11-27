"""Stim integration tests for the circuit-tier checks (circlint minimal slice).

Exercises the real stim dependency end-to-end on generated surface-code circuits
at d=3 and d=5, as required by the promotion gate for shipped checks.
"""

from __future__ import annotations

import stim

from emlint.circuits import (
    check_detector_record_validity,
    check_irreducible_hook_excess,
    check_noiseless_detector_determinism,
    check_observable_record_validity,
    check_rec_target_validity,
    from_circuit,
)


def _circuit(task: str, distance: int = 3, rounds: int = 3) -> stim.Circuit:
    return stim.Circuit.generated(task, distance=distance, rounds=rounds)


TASKS = [
    "surface_code:rotated_memory_z",
    "surface_code:rotated_memory_x",
]


def test_rec_target_validity_passes_on_generated_circuits():
    for task in TASKS:
        for d in (3, 5):
            circuit = _circuit(task, distance=d)
            for fn in (
                check_rec_target_validity,
                check_detector_record_validity,
                check_observable_record_validity,
            ):
                result = fn(circuit)
                assert result.passed is True, (
                    task,
                    d,
                    fn.__name__,
                    result.counter_example,
                )
                assert result.status == "verdict"
                assert result.severity in ("error", "warning")


def test_noiseless_determinism_passes_on_generated_circuits():
    for task in TASKS:
        for d in (3, 5):
            circuit = _circuit(task, distance=d)
            result = check_noiseless_detector_determinism(circuit)
            assert result.passed is True, (task, d, result.counter_example)
            assert result.status == "verdict"
            assert result.severity == "error"


def test_irreducible_hook_excess_passes_on_generated_circuits():
    for task in TASKS:
        for d in (3, 5):
            circuit = _circuit(task, distance=d)
            result = check_irreducible_hook_excess(circuit)
            assert result.passed is True, (task, d, result.counter_example)
            assert result.status == "verdict"
            assert result.name == "irreducible_hook_excess"


def test_from_circuit_round_trips_generated_circuit():
    for task in TASKS:
        for d in (3, 5):
            circuit = _circuit(task, distance=d)
            ctx = from_circuit(circuit)
            assert ctx.circuit is circuit
            assert ctx.dem.num_detectors > 0
            assert len(ctx.model.detectors) > 0
