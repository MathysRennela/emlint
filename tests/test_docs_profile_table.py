"""The profile table in docs/cli.md matches what each profile actually runs."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from emlint.checks.registry import DEFAULT_CHECKS
from emlint.profiles import PROFILES

_DOC = Path(__file__).resolve().parents[1] / "docs" / "cli.md"
_DEM_PROFILES = (
    "strict-dem",
    "graphlike",
    "surface-code",
    "subsystem-code",
    "graphlike-decoder",
)


def _rows() -> dict[str, tuple[set[str], set[str]]]:
    rows = {}
    for line in _DOC.read_text(encoding="utf-8").splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) != 5 or not cells[0].startswith("`"):
            continue
        name = cells[0].strip("`")
        if name in _DEM_PROFILES:
            adds = set(re.findall(r"`([a-z_]+)`", cells[2]))
            # Parenthesised notes may name things that are not checks.
            leaves = set(re.findall(r"`([a-z_]+)`", re.sub(r"\([^)]*\)", "", cells[3])))
            rows[name] = (adds, leaves)
    return rows


@pytest.mark.parametrize("name", _DEM_PROFILES)
def test_profile_row_matches_enabled_checks(name):
    rows = _rows()
    assert name in rows, f"docs/cli.md has no profile row for {name}"
    adds, leaves = rows[name]
    enabled = set(PROFILES[name].enabled_checks)
    assert adds == enabled - set(DEFAULT_CHECKS)
    assert leaves == set(DEFAULT_CHECKS) - enabled
