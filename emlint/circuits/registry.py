"""Registry of the circuit checks.

Circuit checks take a ``stim.Circuit`` rather than an ``ErrorModel``, so they
have their own registry, separate from the DEM checks of ``emlint.checks``.
They return the shared ``PropertyResult``, so reporting and exit codes are
unchanged.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Callable

from emlint.report import (
    CheckMetadata,
    PropertyResult,
    build_spec_registry,
    register_rule_ids,
)

from .determinism import check_noiseless_detector_determinism
from .faults import check_fault_propagation_weight, check_irreducible_hook_excess
from .leakage import check_leakage_relaxation_coverage, check_unheralded_leakage
from .logical_action import check_logical_action
from .noise import check_noise_model_intent, check_two_qubit_noise_operand_symmetry
from .records import check_measurement_coverage, check_record_lookback
from .schedule import check_repeat_boundary_tick_consistency


@dataclass(frozen=True, kw_only=True)
class CircuitCheckSpec(CheckMetadata):
    """Declared metadata of one circuit check.

    Inherits the shared :class:`~emlint.report.CheckMetadata` contract
    (``name``, ``fn``, ``severity``, ``deterministic``, ``rule_id``, ``opt_in``).
    :data:`CIRCUIT_CHECKS`, :data:`DEFAULT_CIRCUIT_CHECKS`,
    :data:`OPT_IN_CIRCUIT_CHECKS`, :data:`CIRCUIT_RULE_IDS`, and
    :data:`DETERMINISTIC_CIRCUIT_CHECKS` are all derived from
    :data:`CIRCUIT_CHECK_SPECS`.
    """


CIRCUIT_CHECK_SPECS: Mapping[str, CircuitCheckSpec] = build_spec_registry(
    (
        # Default circuit battery.
        CircuitCheckSpec(
            name="record_lookback",
            fn=check_record_lookback,
            severity="error",
            deterministic=True,
            rule_id="CIRC001",
            opt_in=False,
        ),
        CircuitCheckSpec(
            name="noiseless_detector_determinism",
            fn=check_noiseless_detector_determinism,
            severity="error",
            deterministic=True,
            rule_id="CIRC002",
            opt_in=False,
        ),
        CircuitCheckSpec(
            name="irreducible_hook_excess",
            fn=check_irreducible_hook_excess,
            severity="warning",
            deterministic=False,
            rule_id="CIRC003",
            opt_in=False,
        ),
        # Opt-in: enabled by a profile (emlint/profiles.py) or by name.
        CircuitCheckSpec(
            name="noise_model_intent",
            fn=check_noise_model_intent,
            severity="warning",
            deterministic=False,
            rule_id="CIRC004",
            opt_in=True,
        ),
        CircuitCheckSpec(
            name="measurement_coverage",
            fn=check_measurement_coverage,
            severity="warning",
            deterministic=False,
            rule_id="CIRC005",
            opt_in=True,
        ),
        CircuitCheckSpec(
            name="fault_propagation_weight",
            fn=check_fault_propagation_weight,
            severity="warning",
            deterministic=False,
            rule_id="CIRC006",
            opt_in=True,
        ),
        CircuitCheckSpec(
            name="repeat_boundary_tick_consistency",
            fn=check_repeat_boundary_tick_consistency,
            severity="warning",
            deterministic=False,
            rule_id="CIRC007",
            opt_in=True,
        ),
        CircuitCheckSpec(
            name="two_qubit_noise_operand_symmetry",
            fn=check_two_qubit_noise_operand_symmetry,
            severity="warning",
            deterministic=False,
            rule_id="CIRC008",
            opt_in=True,
        ),
        CircuitCheckSpec(
            name="leakage_relaxation_coverage",
            fn=check_leakage_relaxation_coverage,
            severity="warning",
            deterministic=False,
            rule_id="CIRC009",
            opt_in=True,
        ),
        CircuitCheckSpec(
            name="unheralded_leakage",
            fn=check_unheralded_leakage,
            severity="warning",
            deterministic=False,
            rule_id="CIRC010",
            opt_in=True,
        ),
        # Needs a caller-declared logical action; skipped without one.
        CircuitCheckSpec(
            name="logical_action",
            fn=check_logical_action,
            severity="error",
            deterministic=True,
            rule_id="CIRC011",
            opt_in=True,
        ),
    )
)

# Derived from CIRCUIT_CHECK_SPECS and registered in emlint.report so
# PropertyResult attaches CIRC* rule IDs without duplicating the map.
CIRCUIT_RULE_IDS: dict[str, str] = register_rule_ids("CIRC", CIRCUIT_CHECK_SPECS)

__all__ = [
    "CIRCUIT_CHECK_SPECS",
    "CIRCUIT_CHECKS",
    "CIRCUIT_RULE_IDS",
    "CircuitCheckSpec",
    "DEFAULT_CIRCUIT_CHECKS",
    "DETERMINISTIC_CIRCUIT_CHECKS",
    "OPT_IN_CIRCUIT_CHECKS",
]

# Every circuit check (default and opt-in), in registry order.
CIRCUIT_CHECKS: dict[str, Callable[..., PropertyResult]] = {
    name: spec.fn for name, spec in CIRCUIT_CHECK_SPECS.items()
}

# Circuit checks that only run when a profile enables them or they are named.
OPT_IN_CIRCUIT_CHECKS = frozenset(
    name for name, spec in CIRCUIT_CHECK_SPECS.items() if spec.opt_in
)

# The default circuit battery: what ``emlint check --circuit`` runs with no
# profile and no selection.
DEFAULT_CIRCUIT_CHECKS: dict[str, Callable[..., PropertyResult]] = {
    name: fn for name, fn in CIRCUIT_CHECKS.items() if name not in OPT_IN_CIRCUIT_CHECKS
}

# Circuit checks whose invariant is deterministic (derived from specs); a
# severity override may upgrade only deterministic checks to ``error``.
DETERMINISTIC_CIRCUIT_CHECKS = frozenset(
    name for name, spec in CIRCUIT_CHECK_SPECS.items() if spec.deterministic
)
