"""Circuit checks (circlint): lint a ``stim.Circuit`` before it becomes a DEM.

Modules, by what each check inspects:

- ``records``: measurement records (``rec[-k]`` targets, measurement coverage);
- ``determinism``: detectors and observables of the noiseless circuit;
- ``faults``: how single faults propagate (hook errors, propagation weight);
- ``noise``: the noise instructions;
- ``schedule``: the ``TICK`` layers;
- ``leakage``: Deltakit-Stim leakage instructions;
- ``logical_action``: the logical operation the circuit implements.

``localization`` is a diagnostic, not a check, and ``registry`` lists the checks.
``frontend`` lowers a circuit into a ``context.CircuitContext``; ``_common``
holds the helpers the checks share (input coercion, result builders, size
limits).
"""

from __future__ import annotations

from .context import CircuitContext
from .determinism import check_noiseless_detector_determinism
from .distance import check_distance
from .faults import check_fault_propagation_weight, check_irreducible_hook_excess
from .frontend import from_circuit
from .leakage import check_leakage_relaxation_coverage, check_unheralded_leakage
from .logical_action import check_logical_action
from .noise import check_noise_model_intent, check_two_qubit_noise_operand_symmetry
from .records import check_measurement_coverage, check_record_lookback
from .registry import (
    CIRCUIT_CHECK_SPECS,
    CIRCUIT_CHECKS,
    CIRCUIT_RULE_IDS,
    DEFAULT_CIRCUIT_CHECKS,
    DETERMINISTIC_CIRCUIT_CHECKS,
    OPT_IN_CIRCUIT_CHECKS,
    CircuitCheckSpec,
)
from .schedule import check_repeat_boundary_tick_consistency

__all__ = [
    "CIRCUIT_CHECK_SPECS",
    "CIRCUIT_CHECKS",
    "CIRCUIT_RULE_IDS",
    "CircuitCheckSpec",
    "CircuitContext",
    "DEFAULT_CIRCUIT_CHECKS",
    "DETERMINISTIC_CIRCUIT_CHECKS",
    "OPT_IN_CIRCUIT_CHECKS",
    "from_circuit",
    "check_distance",
    "check_fault_propagation_weight",
    "check_irreducible_hook_excess",
    "check_leakage_relaxation_coverage",
    "check_logical_action",
    "check_measurement_coverage",
    "check_noise_model_intent",
    "check_noiseless_detector_determinism",
    "check_record_lookback",
    "check_repeat_boundary_tick_consistency",
    "check_two_qubit_noise_operand_symmetry",
    "check_unheralded_leakage",
]
