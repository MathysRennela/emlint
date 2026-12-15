"""Docstring format of the code-layer and circuit-layer checks.

Every check carries the standard emlint check docstring: a one-line summary,
then ``Metric moved:``, ``Property:`` and ``Unsupported behavior / scope:``
lines, in that order (see ``.github/copilot-instructions.md``, "Authoring a
check").
The DEM registries are not covered here: some of their checks do not follow
the format yet.
"""

from __future__ import annotations

import ast
import inspect
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

from emlint.circuits.registry import (
    CIRCUIT_CHECKS,
)
import emlint.codes.checks as code_checks_module
import emlint.codes.equiv as code_equiv_module
from emlint.codes import CODE_CHECKS
from emlint.codes.equiv import check_stabilizer_equality

_SECTIONS = ("Metric moved:", "Property:", "Unsupported behavior / scope:")


def _checks() -> dict[str, Callable[..., object]]:
    checks: dict[str, Callable[..., object]] = {}
    for prefix, registry in (
        ("code", CODE_CHECKS),
        ("circuit", CIRCUIT_CHECKS),
    ):
        for name, fn in registry.items():
            checks[f"{prefix}:{name}"] = fn
    checks["code:stabilizer_equality"] = check_stabilizer_equality
    return checks


_CHECKS = _checks()


def test_registries_are_not_empty() -> None:
    assert len(_CHECKS) >= 16


@pytest.mark.parametrize("key", sorted(_CHECKS))
def test_check_docstring_format(key: str) -> None:
    doc = inspect.getdoc(_CHECKS[key])
    assert doc, f"{key}: missing docstring"
    lines = doc.splitlines()
    summary = lines[0].strip()
    assert summary and summary.endswith("."), f"{key}: first line is no summary"
    assert (
        len(lines) == 1 or not lines[1].strip()
    ), f"{key}: the one-line summary must be followed by a blank line"
    positions = []
    for section in _SECTIONS:
        found = [i for i, line in enumerate(lines) if line.startswith(section)]
        assert found, f"{key}: no line starts with {section!r}"
        positions.append(found[0])
    assert positions == sorted(
        positions
    ), f"{key}: sections out of order {list(zip(_SECTIONS, positions))}"


# ---------------------------------------------------------------------------
# Code layer: verdicts use k_computed, never k_claimed
# ---------------------------------------------------------------------------

# The one check whose predicate *is* the comparison of the claim with the
# computed dimension (QEC003). Every other check must reason on k_computed.
_K_CLAIMED_COMPARATOR = "check_logical_dimension_corank"
_CODE_CHECK_MODULES = (code_checks_module, code_equiv_module)


def _module_tree(module: ModuleType) -> ast.Module:
    path = Path(inspect.getfile(module))
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _enclosing_functions(tree: ast.Module) -> dict[ast.AST, str]:
    """Map every node to the name of its outermost enclosing module-level function."""
    owner: dict[ast.AST, str] = {}
    for top in tree.body:
        if isinstance(top, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for node in ast.walk(top):
                owner[node] = top.name
    return owner


def _reporting_values(tree: ast.Module) -> set[ast.AST]:
    """Dict-literal values stored under the key ``"k_claimed"`` (report payload)."""
    values: set[ast.AST] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if isinstance(key, ast.Constant) and key.value == "k_claimed":
                    values.add(value)
    return values


def _claimed_reads(tree: ast.Module) -> list[ast.AST]:
    """Every read of a claimed parameter: ``x.k_claimed``, ``x.d_claimed``, or
    ``getattr(x, "k_claimed"/"d_claimed")``."""
    reads: list[ast.AST] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in ("k_claimed", "d_claimed"):
            reads.append(node)
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "getattr"
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and node.args[1].value in ("k_claimed", "d_claimed")
        ):
            reads.append(node)
    return reads


def test_code_checks_never_consume_k_claimed_for_a_verdict() -> None:
    """No code-layer check reads ``k_claimed`` (or ``d_claimed``) for a verdict.

    Rule, applied by AST scan to the modules that hold the code-layer checks
    and their private helpers (``emlint/codes/checks.py``, ``equiv.py``):

    * ``k_claimed`` may be read anywhere inside
      ``check_logical_dimension_corank`` (QEC003): its predicate is the
      claim-versus-``k_computed`` comparison, so the claim is its input.
    * Everywhere else ``k_claimed`` may appear only as the value of a
      dict-literal entry keyed ``"k_claimed"``, i.e. echoed into
      ``counter_example_data`` for reporting. Any other read (a branch, an
      arithmetic use, a message, a helper) is a check consuming the claim.
    * ``d_claimed`` is never read: emlint does not certify code distance, and
      no shipped code check evaluates a distance claim.

    A check whose verdict trusted ``k_claimed`` would judge the wrong code
    space whenever the claim is wrong; the verdicts must use ``n - rank S``.
    """
    offences: list[str] = []
    comparator_reads = 0
    for module in _CODE_CHECK_MODULES:
        tree = _module_tree(module)
        owner = _enclosing_functions(tree)
        reporting = _reporting_values(tree)
        for node in _claimed_reads(tree):
            where = f"{module.__name__}:{node.lineno}"
            attr = node.attr if isinstance(node, ast.Attribute) else "getattr"
            fn = owner.get(node, "<module level>")
            if attr == "d_claimed" or isinstance(node, ast.Call):
                offences.append(f"{where} {fn}: reads {ast.unparse(node)}")
            elif fn == _K_CLAIMED_COMPARATOR:
                comparator_reads += 1
            elif node not in reporting:
                offences.append(
                    f"{where} {fn}: reads k_claimed outside a reporting "
                    "dict entry; verdicts must use k_computed = n - rank S"
                )
    assert not offences, "\n".join(offences)
    # Guard against a stale allowlist or a scan that finds nothing.
    assert CODE_CHECKS["logical_dimension_corank"].__name__ == _K_CLAIMED_COMPARATOR
    assert comparator_reads > 0


def _computes_k(fn: Callable[..., object]) -> bool:
    """True if the function body evaluates ``<x> - <y>.rank`` (``k_computed``).

    Syntactic only: a check that computes k in a helper, or binds the rank to a
    name first, is not detected. The current consumers are also listed by name
    in the test below, so this lint is a backstop, not the only guard.
    """
    tree = ast.parse(inspect.getsource(fn))
    return any(
        isinstance(node, ast.BinOp)
        and isinstance(node.op, ast.Sub)
        and isinstance(node.right, ast.Attribute)
        and node.right.attr == "rank"
        for node in ast.walk(tree)
    )


def test_k_consuming_code_checks_cite_k_computed_in_docstring() -> None:
    """Every code check that evaluates ``n - rank S`` names ``k_computed``.

    An ``error`` check that consumes ``k`` must reference
    ``k_computed`` (never ``k_claimed``) and the rank-reduced generating set in
    its docstring. "Consumes ``k``" is
    detected mechanically as a ``<x> - <y>.rank`` subtraction in the check's
    own body.
    """
    consumers = {
        name: fn
        for name, fn in {
            **CODE_CHECKS,
            "stabilizer_equality": check_stabilizer_equality,
        }.items()
        if _computes_k(fn)
    }
    assert {
        "logical_dimension_corank",
        "logical_anticommutativity",
        "logical_synthesis",
    } <= set(consumers)
    for name, fn in consumers.items():
        doc = inspect.getdoc(fn) or ""
        assert "k_computed" in doc, f"code:{name}: docstring does not cite k_computed"
        assert (
            "rank-reduced" in doc
        ), f"code:{name}: docstring does not state the rank-reduced generating set"
