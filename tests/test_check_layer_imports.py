"""Guard: the checks layer imports downward only (notes/design/ARCHITECTURE.md).

``emlint/checks/`` may import the standard library, ``stim``, the model and
result types (``emlint.model``, ``emlint.report``) and other check modules;
never an entry point such as ``emlint.witness``, ``emlint.cli`` or the
``emlint`` package itself, which would create an import cycle.
"""

from __future__ import annotations

import ast
from pathlib import Path

_CHECKS = Path(__file__).resolve().parents[1] / "emlint" / "checks"
_ALLOWED = ("emlint.model", "emlint.report", "emlint.checks")


def _emlint_imports(path: Path) -> list[str]:
    names = []
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.append(node.module)
        elif isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
    return [n for n in names if n == "emlint" or n.startswith("emlint.")]


def test_checks_layer_imports_downward_only():
    bad = {
        f"{path.name}: {name}"
        for path in sorted(_CHECKS.glob("*.py"))
        for name in _emlint_imports(path)
        if not any(name == a or name.startswith(a + ".") for a in _ALLOWED)
    }
    assert not bad, f"checks layer imports upward: {sorted(bad)}"


def test_guard_sees_the_checks_layer():
    assert len(list(_CHECKS.glob("*.py"))) > 10
