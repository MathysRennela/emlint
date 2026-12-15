"""Code-layer checks (qeclint): deterministic GF(2) verification of stabilizer codes.

Modules:

- ``model``: :class:`CodeModel` (a static Pauli stabilizer code) and the GF(2)
  binary symplectic helpers the checks share;
- ``frontends``: strict constructors of a :class:`CodeModel` (Pauli strings,
  symplectic rows, JSON, YAML);
- ``checks``: the single-code checks;
- ``registry``: ``CodeCheckSpec``, ``CODE_CHECK_SPECS``, ``CODE_CHECKS``,
  ``CODE_RULE_IDS``, and ``DETERMINISTIC_CODE_CHECKS``;
- ``equiv``: the pairwise check that two codes generate the same stabilizer
  group.

:func:`check_code` runs the battery on one code and returns a ``Report``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from emlint.report import CODE_REPORT_PROFILE, CodeSummary, PropertyResult, Report

from .checks import (
    CodeCheckFn,
    check_logical_anticommutativity,
    check_logical_dimension_corank,
    check_logical_synthesis,
    check_redundant_stabilizers,
    check_stabilizer_commutativity,
)
from .equiv import check_stabilizer_equality, stabilizer_equality
from .registry import (
    CODE_CHECKS,
    CODE_CHECK_SPECS,
    CODE_RULE_IDS,
    CodeCheckSpec,
    DEFAULT_CODE_CHECKS,
    DETERMINISTIC_CODE_CHECKS,
)
from .frontends import (
    CODE_SCHEMA_VERSION,
    from_file,
    from_json,
    from_pauli_strings,
    from_symplectic,
    from_yaml,
)
from .model import CodeModel, _analyse, _minus_identity_in_group


def check_code(
    code: CodeModel,
    *,
    checks: Sequence[str] | Mapping[str, CodeCheckFn] | None = None,
    disabled_checks: Sequence[str] | None = None,
) -> Report:
    """Run the code-layer battery on *code* and return a :class:`emlint.Report`.

    Raises ``KeyError`` for an unknown name in *checks*, and ``ValueError``
    when the selection is empty, or *disabled_checks* empties it, since an
    empty battery would report a vacuous pass. Raises ``TypeError`` when
    *checks* or *disabled_checks* is a bare string.
    """
    for label, value in (("checks", checks), ("disabled_checks", disabled_checks)):
        if isinstance(value, str):
            # A bare string is iterable by character: "abc" would read as
            # the names "a", "b", "c".
            raise TypeError(
                f"{label} must be a list of check names, not a string; "
                f"pass [{value!r}]"
            )
    if checks is None:
        selected: dict[str, CodeCheckFn] = dict(CODE_CHECKS)
    elif isinstance(checks, Mapping):
        selected = dict(checks)
    else:
        selected = {}
        for name in checks:
            if name not in CODE_CHECKS:
                raise KeyError(f"Unknown code check {name!r}")
            selected[name] = CODE_CHECKS[name]

    disabled = list(disabled_checks or ())
    to_run = {name: fn for name, fn in selected.items() if name not in disabled}
    if not to_run:
        # An empty battery would give a vacuous all-passed report: invalid
        # input, as in the detector error model API (emlint.check).
        raise ValueError(
            "no checks selected: the code check selection is empty (after "
            "disabled_checks); pass checks=None for the default battery or "
            "name at least one check"
        )
    results: list[PropertyResult] = [fn(code) for fn in to_run.values()]

    # The trusted dimension, never the claim: k_computed = n - rank S on the
    # rank-reduced generating set. n - rank S is a
    # logical dimension only for a commuting generator set without -I (the
    # logical_dimension_corank gate); otherwise it can even be negative, so the
    # report carries 0 and says why.
    diagnostics: dict[str, object] = {}
    has_minus_identity, why = _minus_identity_in_group(code.stabilizers, code.n)
    minus_reason: str | None = None
    if has_minus_identity:
        k_obs = 0
        minus_reason = (
            f"-I is in the generated group ({why}): n - rank S is no "
            "logical dimension"
        )
        diagnostics["logical_dimension"] = {
            "computed": False,
            "reason": minus_reason,
        }
    else:
        k_obs = code.n - code._stabilizer_analysis().rank
    if code.d_claimed is not None:
        # emlint does not certify code distance: the claim is disclosed as
        # unchecked, never silently carried. Exit-neutral by design.
        diagnostics["distance_claim"] = {
            "d_claimed": code.d_claimed,
            "verified": False,
            "message": (
                f"d_claimed = {code.d_claimed} was not checked: emlint does "
                "not verify or certify code distance"
            ),
        }
    return Report(
        results=results,
        disabled_checks=disabled,
        profile=CODE_REPORT_PROFILE,
        diagnostics=diagnostics,
        layer="codes",
        subject=CodeSummary(
            num_qubits=code.n,
            num_logical_qubits=k_obs,
            num_stabilizers=len(code.stabilizers),
            logical_dimension_computed=not has_minus_identity,
            logical_dimension_reason=minus_reason,
        ),
    )


__all__ = [
    "CODE_CHECKS",
    "CODE_CHECK_SPECS",
    "CODE_RULE_IDS",
    "CODE_SCHEMA_VERSION",
    "CodeCheckFn",
    "CodeCheckSpec",
    "CodeModel",
    "DEFAULT_CODE_CHECKS",
    "DETERMINISTIC_CODE_CHECKS",
    "check_code",
    "check_logical_anticommutativity",
    "check_logical_dimension_corank",
    "check_logical_synthesis",
    "check_redundant_stabilizers",
    "check_stabilizer_commutativity",
    "check_stabilizer_equality",
    "from_file",
    "from_json",
    "from_pauli_strings",
    "from_symplectic",
    "from_yaml",
    "stabilizer_equality",
]
