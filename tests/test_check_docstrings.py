"""Docstring format of the code-layer and circuit-layer checks.

Every check carries the standard emlint check docstring: a one-line summary,
then ``Metric moved:``, ``Property:`` and ``Unsupported behavior / scope:``
lines, in that order (see ``.github/copilot-instructions.md``, "Authoring a
check").
The DEM registries are not covered here: some of their checks do not follow
the format yet.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable

import pytest

from emlint.circuits.registry import (
    CIRCUIT_CHECKS,
)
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
