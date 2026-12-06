"""Registry of the circuit checks.

Circuit checks take a ``stim.Circuit`` rather than an ``ErrorModel``, so they
have their own registry, separate from the DEM checks of ``emlint.checks``.
They return the shared ``PropertyResult``, so reporting and exit codes are
unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from emlint.report import PropertyResult

from .determinism import check_noiseless_detector_determinism
from .faults import check_fault_propagation_weight, check_irreducible_hook_excess
from .leakage import check_leakage_relaxation_coverage, check_unheralded_leakage
from .logical_action import check_logical_action
from .noise import check_noise_model_intent, check_two_qubit_noise_operand_symmetry
from .records import check_measurement_coverage, check_record_lookback
from .schedule import check_repeat_boundary_tick_consistency


@dataclass(frozen=True)
class CircuitCheckSpec:
    """Declared metadata of one circuit check.

    Mirrors :class:`emlint.checks.CheckSpec` for the circuit layer:
    :data:`CIRCUIT_CHECKS`, :data:`DEFAULT_CIRCUIT_CHECKS` and
    :data:`OPT_IN_CIRCUIT_CHECKS` are all derived from
    :data:`CIRCUIT_CHECK_SPECS`.

    Fields
    ------
    name:
        Registry key; equals ``PropertyResult.name`` of every result.
    fn:
        The check function (``circuit -> PropertyResult``).
    opt_in:
        ``True`` if ``emlint check --circuit`` does not run the check unless a
        profile enables it or ``--check``/``--only`` names it.
    """

    name: str
    fn: Callable[..., PropertyResult]
    opt_in: bool


CIRCUIT_CHECK_SPECS: dict[str, CircuitCheckSpec] = {
    spec.name: spec
    for spec in (
        # Default circuit battery.
        CircuitCheckSpec("record_lookback", check_record_lookback, False),
        CircuitCheckSpec(
            "noiseless_detector_determinism",
            check_noiseless_detector_determinism,
            False,
        ),
        CircuitCheckSpec(
            "irreducible_hook_excess", check_irreducible_hook_excess, False
        ),
        # Opt-in: enabled by a profile (emlint/profiles.py) or by name.
        CircuitCheckSpec("noise_model_intent", check_noise_model_intent, True),
        CircuitCheckSpec("measurement_coverage", check_measurement_coverage, True),
        CircuitCheckSpec(
            "fault_propagation_weight", check_fault_propagation_weight, True
        ),
        CircuitCheckSpec(
            "repeat_boundary_tick_consistency",
            check_repeat_boundary_tick_consistency,
            True,
        ),
        CircuitCheckSpec(
            "two_qubit_noise_operand_symmetry",
            check_two_qubit_noise_operand_symmetry,
            True,
        ),
        CircuitCheckSpec(
            "leakage_relaxation_coverage", check_leakage_relaxation_coverage, True
        ),
        CircuitCheckSpec("unheralded_leakage", check_unheralded_leakage, True),
        # Needs a caller-declared logical action; skipped without one.
        CircuitCheckSpec("logical_action", check_logical_action, True),
    )
}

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

# Circuit checks whose invariant is deterministic (their failing verdict is
# ``error``); a severity override may upgrade only these and the deterministic
# DEM checks to ``error``. ``irreducible_hook_excess`` is a heuristic.
DETERMINISTIC_CIRCUIT_CHECKS = frozenset(
    {"record_lookback", "noiseless_detector_determinism", "logical_action"}
)
