"""Registry of the static stabilizer-code checks (``emlint.codes``).

Mirrors :mod:`emlint.checks.registry` and :mod:`emlint.circuits.registry` via
the shared :class:`~emlint.report.CheckMetadata` contract. ``CODE_CHECKS``,
``DEFAULT_CODE_CHECKS``, ``CODE_RULE_IDS``, and ``DETERMINISTIC_CODE_CHECKS``
are all derived from :data:`CODE_CHECK_SPECS`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from emlint.report import (
    CheckMetadata,
    PropertyResult,
    build_spec_registry,
    register_rule_ids,
)

from .checks import (
    CodeCheckFn,
    check_logical_anticommutativity,
    check_logical_dimension_corank,
    check_logical_synthesis,
    check_redundant_stabilizers,
    check_stabilizer_commutativity,
)
from .equiv import check_stabilizer_equality
from .model import CodeModel


@dataclass(frozen=True, kw_only=True)
class CodeCheckSpec(CheckMetadata):
    """Declared metadata of one code-layer check.

    Inherits the shared :class:`~emlint.report.CheckMetadata` contract
    (``name``, ``fn``, ``severity``, ``deterministic``, ``rule_id``, ``opt_in``)
    and marks pairwise checks (which take two :class:`CodeModel` inputs and
    therefore sit outside the single-code ``CODE_CHECKS`` battery).
    """

    pairwise: bool = False


CODE_CHECK_SPECS: Mapping[str, CodeCheckSpec] = build_spec_registry(
    (
        CodeCheckSpec(
            name="redundant_stabilizers",
            fn=check_redundant_stabilizers,
            severity="error",
            deterministic=True,
            rule_id="QEC001",
            opt_in=False,
        ),
        CodeCheckSpec(
            name="stabilizer_commutativity",
            fn=check_stabilizer_commutativity,
            severity="error",
            deterministic=True,
            rule_id="QEC002",
            opt_in=False,
        ),
        CodeCheckSpec(
            name="logical_dimension_corank",
            fn=check_logical_dimension_corank,
            severity="error",
            deterministic=True,
            rule_id="QEC003",
            opt_in=False,
        ),
        CodeCheckSpec(
            name="logical_anticommutativity",
            fn=check_logical_anticommutativity,
            severity="error",
            deterministic=True,
            rule_id="QEC004",
            opt_in=False,
        ),
        CodeCheckSpec(
            name="logical_synthesis",
            fn=check_logical_synthesis,
            severity="error",
            deterministic=True,
            rule_id="QEC005",
            opt_in=False,
        ),
        CodeCheckSpec(
            name="stabilizer_equality",
            fn=check_stabilizer_equality,
            severity="warning",
            deterministic=True,
            rule_id="QEC006",
            opt_in=False,
            pairwise=True,
        ),
    )
)

# Derived from CODE_CHECK_SPECS and registered in emlint.report so
# PropertyResult attaches QEC* rule IDs without per-call-site plumbing.
CODE_RULE_IDS: dict[str, str] = register_rule_ids("QEC", CODE_CHECK_SPECS)

# Single-code checks run by check_code(), in registry order.
CODE_CHECKS: dict[str, CodeCheckFn] = {
    name: spec.fn for name, spec in CODE_CHECK_SPECS.items() if not spec.pairwise
}

DEFAULT_CODE_CHECKS: tuple[str, ...] = tuple(CODE_CHECKS)

# Every code check is an exact GF(2) computation (derived from specs), so a
# severity override may upgrade any of them to ``error``.
DETERMINISTIC_CODE_CHECKS: frozenset[str] = frozenset(
    name for name, spec in CODE_CHECK_SPECS.items() if spec.deterministic
)

PairwiseCodeCheckFn = Callable[[CodeModel, CodeModel], PropertyResult]

__all__ = [
    "CODE_CHECKS",
    "CODE_CHECK_SPECS",
    "CODE_RULE_IDS",
    "CodeCheckSpec",
    "DEFAULT_CODE_CHECKS",
    "DETERMINISTIC_CODE_CHECKS",
    "PairwiseCodeCheckFn",
]
