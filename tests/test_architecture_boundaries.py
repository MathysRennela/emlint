"""Mechanical enforcement of emlint's pipeline layer and dependency boundaries.

Guards the architectural invariants documented in ``AGENTS.md``,
``.github/copilot-instructions.md``, and ``CONTEXT.md``:

- Pipeline layers never import upward (``model`` / ``report`` -> ``frontends``
  -> ``checks`` -> ``cli`` / ``__init__``).
- ``emlint/checks/`` imports only Python's standard library, ``stim``,
  ``emlint.model``, ``emlint.report``, and sibling ``emlint.checks.*`` modules.
- Shipped ``emlint/`` code never imports ``experimental/`` or test helpers
  (``tests``, ``helpers``, ``pytest``, ``hypothesis``).
- ``emlint/circuits/`` may import downward from ``emlint.checks`` (e.g.
  lowering a circuit to run DEM distance refutation), while ``emlint/checks/``
  never imports ``emlint.circuits``. Neither ``emlint/circuits/`` nor
  ``emlint/codes/`` may import ``emlint.cli``, ``emlint.profiles``,
  ``emlint.agent``, ``emlint.__init__``, or each other.
- ``ALL_CHECKS`` (DEM battery) and ``CIRCUIT_CHECKS`` (opt-in circuit layer)
  remain disjoint registries.
- Every non-empty module in ``emlint/`` uses ``from __future__ import annotations``.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

from emlint.checks import ALL_CHECKS
from emlint.circuits import CIRCUIT_CHECKS

_REPO_ROOT = Path(__file__).resolve().parent.parent
_EMLINT_ROOT = _REPO_ROOT / "emlint"
_STDLIB_AND_STIM = frozenset(sys.stdlib_module_names) | {"__future__", "stim"}


def _module_name_for(path: Path) -> str:
    rel = path.relative_to(_REPO_ROOT).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _resolve_relative_import(
    module_name: str, is_package: bool, level: int, target: str | None
) -> str:
    parts = module_name.split(".")
    base = parts if is_package else parts[:-1]
    up = level - 1
    if up > len(base):
        raise ValueError(f"Relative import escapes root in {module_name}")
    prefix = base[: len(base) - up] if up else base
    if target:
        return ".".join([*prefix, target])
    return ".".join(prefix)


def _extract_imports(source: str, module_name: str, is_package: bool) -> set[str]:
    """Return every imported module name (including inside functions/branches)."""
    tree = ast.parse(source)
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                resolved = _resolve_relative_import(
                    module_name, is_package, node.level, node.module
                )
                if node.module is None:
                    for alias in node.names:
                        if alias.name == "*":
                            found.add(resolved)
                        else:
                            found.add(f"{resolved}.{alias.name}")
                else:
                    found.add(resolved)
            elif node.module is not None:
                found.add(node.module)
    return found


def _has_future_annotations(source: str) -> bool:
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            if isinstance(node.value.value, str):
                continue  # module docstring
        if (
            isinstance(node, ast.ImportFrom)
            and node.module == "__future__"
            and any(alias.name == "annotations" for alias in node.names)
        ):
            return True
        break
    return False


def _matches_any(module: str, prefixes: tuple[str, ...]) -> bool:
    return any(module == p or module.startswith(f"{p}.") for p in prefixes)


def _iter_emlint_files() -> list[Path]:
    return sorted(_EMLINT_ROOT.rglob("*.py"))


# ---------------------------------------------------------------------------
# Shipped package isolation
# ---------------------------------------------------------------------------


def test_no_shipped_module_imports_experimental() -> None:
    violations: list[str] = []
    for path in _iter_emlint_files():
        mod = _module_name_for(path)
        imports = _extract_imports(
            path.read_text(encoding="utf-8"), mod, path.name == "__init__.py"
        )
        bad = sorted(imp for imp in imports if _matches_any(imp, ("experimental",)))
        if bad:
            violations.append(f"{path.relative_to(_REPO_ROOT)}: {bad}")
    assert not violations, "Shipped emlint/ imported experimental:\n" + "\n".join(
        violations
    )


def test_no_production_module_imports_test_helpers() -> None:
    forbidden = ("tests", "helpers", "pytest", "hypothesis")
    violations: list[str] = []
    for path in _iter_emlint_files():
        mod = _module_name_for(path)
        imports = _extract_imports(
            path.read_text(encoding="utf-8"), mod, path.name == "__init__.py"
        )
        bad = sorted(imp for imp in imports if _matches_any(imp, forbidden))
        if bad:
            violations.append(f"{path.relative_to(_REPO_ROOT)}: {bad}")
    assert (
        not violations
    ), "Production emlint/ imported test-only helpers:\n" + "\n".join(violations)


# ---------------------------------------------------------------------------
# Pipeline layer boundaries (no upward imports)
# ---------------------------------------------------------------------------


def test_model_and_report_have_no_internal_or_third_party_imports() -> None:
    stdlib_only = frozenset(sys.stdlib_module_names) | {"__future__"}
    for filename in ("model.py", "report.py"):
        path = _EMLINT_ROOT / filename
        mod = _module_name_for(path)
        imports = _extract_imports(path.read_text(encoding="utf-8"), mod, False)
        bad = sorted(imp for imp in imports if imp.split(".")[0] not in stdlib_only)
        assert not bad, f"emlint/{filename} has non-stdlib imports: {bad}"


def test_frontends_only_imports_model_internally() -> None:
    path = _EMLINT_ROOT / "frontends.py"
    imports = _extract_imports(
        path.read_text(encoding="utf-8"), "emlint.frontends", False
    )
    internal = sorted(imp for imp in imports if _matches_any(imp, ("emlint",)))
    assert set(internal) <= {
        "emlint.model"
    }, f"emlint/frontends.py imported above model layer: {internal}"


def test_checks_do_not_import_upward_or_sideways() -> None:
    allowed_exact = {"emlint.model", "emlint.report"}
    violations: list[str] = []
    for path in sorted((_EMLINT_ROOT / "checks").rglob("*.py")):
        mod = _module_name_for(path)
        imports = _extract_imports(
            path.read_text(encoding="utf-8"), mod, path.name == "__init__.py"
        )
        internal = [imp for imp in imports if _matches_any(imp, ("emlint",))]
        bad = sorted(
            imp
            for imp in internal
            if imp not in allowed_exact and not imp.startswith("emlint.checks.")
        )
        if bad:
            violations.append(f"{path.relative_to(_REPO_ROOT)}: {bad}")
    assert not violations, "Upward/sideways import in emlint/checks/:\n" + "\n".join(
        violations
    )


def test_checks_only_import_stdlib_and_stim() -> None:
    violations: list[str] = []
    for path in sorted((_EMLINT_ROOT / "checks").rglob("*.py")):
        mod = _module_name_for(path)
        imports = _extract_imports(
            path.read_text(encoding="utf-8"), mod, path.name == "__init__.py"
        )
        bad = sorted(
            imp
            for imp in imports
            if not _matches_any(imp, ("emlint",))
            and imp.split(".")[0] not in _STDLIB_AND_STIM
        )
        if bad:
            violations.append(f"{path.relative_to(_REPO_ROOT)}: {bad}")
    assert (
        not violations
    ), "Disallowed external dependency in emlint/checks/:\n" + "\n".join(violations)


def test_circuits_and_codes_stay_decoupled_from_upper_layers() -> None:
    # Circuits may import downward from emlint.checks (see emlint/circuits/distance.py),
    # but never upward (cli, profiles, agent, __init__) or sideways into codes.
    forbidden_for_circuits = (
        "emlint.codes",
        "emlint.cli",
        "emlint.profiles",
        "emlint.agent",
    )
    forbidden_for_codes = (
        "emlint.checks",
        "emlint.circuits",
        "emlint.cli",
        "emlint.profiles",
        "emlint.agent",
    )
    violations: list[str] = []
    for subdir, forbidden in (
        ("circuits", forbidden_for_circuits),
        ("codes", forbidden_for_codes),
    ):
        for path in sorted((_EMLINT_ROOT / subdir).rglob("*.py")):
            mod = _module_name_for(path)
            imports = _extract_imports(
                path.read_text(encoding="utf-8"), mod, path.name == "__init__.py"
            )
            bad = sorted(
                imp
                for imp in imports
                if imp == "emlint" or _matches_any(imp, forbidden)
            )
            if bad:
                violations.append(f"{path.relative_to(_REPO_ROOT)}: {bad}")
    assert (
        not violations
    ), "Layer coupling violation in circuits/ or codes/:\n" + "\n".join(violations)


# ---------------------------------------------------------------------------
# Registry separation & style invariants
# ---------------------------------------------------------------------------


def test_dem_and_circuit_registries_stay_disjoint() -> None:
    from emlint.codes import CODE_CHECK_SPECS

    code_funcs = {name: spec.fn for name, spec in CODE_CHECK_SPECS.items()}
    pairs = (
        ("DEM", ALL_CHECKS, "circuits", CIRCUIT_CHECKS),
        ("DEM", ALL_CHECKS, "codes", code_funcs),
        ("circuits", CIRCUIT_CHECKS, "codes", code_funcs),
    )
    for left_label, left, right_label, right in pairs:
        shared_keys = set(left) & set(right)
        shared_funcs = set(left.values()) & set(right.values())
        assert (
            not shared_keys
        ), f"Shared check names between {left_label} and {right_label}: {shared_keys}"
        assert (
            not shared_funcs
        ), f"{left_label} and {right_label} registries share check functions"


def test_all_nonempty_emlint_modules_use_future_annotations() -> None:
    missing: list[str] = []
    for path in _iter_emlint_files():
        text = path.read_text(encoding="utf-8")
        if not text.strip():
            continue
        if not _has_future_annotations(text):
            missing.append(str(path.relative_to(_REPO_ROOT)))
    assert (
        not missing
    ), "Missing `from __future__ import annotations` at top of:\n" + "\n".join(missing)


# ---------------------------------------------------------------------------
# Self-tests: guard against silent false passes in the boundary checker
# ---------------------------------------------------------------------------


def test_extract_imports_catches_relative_and_lazy_violations() -> None:
    snippet = """
from __future__ import annotations
from .. import cli
from . import _common

def check_bad():
    import experimental.checks
    import numpy as np
"""
    imports = _extract_imports(snippet, "emlint.checks.fake", is_package=False)
    assert "emlint.cli" in imports
    assert "emlint.checks._common" in imports
    assert "experimental.checks" in imports
    assert "numpy" in imports


def test_has_future_annotations_rejects_missing_or_late_import() -> None:
    assert _has_future_annotations('"""Doc."""\nfrom __future__ import annotations\n')
    assert not _has_future_annotations("import os\n")
    assert not _has_future_annotations(
        "import os\nfrom __future__ import annotations\n"
    )
