"""Circuit-tier checks (circlint, emlint[circuits])."""

from __future__ import annotations

from .context import CircuitContext
from .frontend import from_circuit
from .checks import (
    CIRCUIT_CHECKS,
    EXPERIMENTAL_CIRCUIT_CHECKS,
    check_detector_record_validity,
    check_irreducible_hook_excess,
    check_nondeterministic_detector,
    check_noiseless_detector_determinism,
    check_observable_record_validity,
    check_rec_target_validity,
)

__all__ = [
    "CIRCUIT_CHECKS",
    "CircuitContext",
    "EXPERIMENTAL_CIRCUIT_CHECKS",
    "from_circuit",
    "check_detector_record_validity",
    "check_irreducible_hook_excess",
    "check_nondeterministic_detector",
    "check_noiseless_detector_determinism",
    "check_observable_record_validity",
    "check_rec_target_validity",
]
