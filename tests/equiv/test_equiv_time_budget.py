"""The time budget of ``emlint equiv``: running out is ``inconclusive``, never a verdict.

A comparison that runs out of time has decided nothing, so every level is
``inconclusive`` and the exit code is 1. Invalid input is still rejected whatever the
budget, and a budget that does not run out changes no result.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest
import stim

import emlint
from emlint.equiv.ladder import DEFAULT_TIME_BUDGET_S, LEVELS

_DEM = stim.Circuit.generated(
    "surface_code:rotated_memory_z",
    distance=3,
    rounds=3,
    after_clifford_depolarization=1e-3,
).detector_error_model(decompose_errors=True)


# ---------------------------------------------------------------------------
# Passing: a budget that does not run out changes nothing
# ---------------------------------------------------------------------------


def test_default_budget_is_ten_seconds() -> None:
    assert DEFAULT_TIME_BUDGET_S == 10.0


@pytest.mark.parametrize("budget", [None, 60.0, DEFAULT_TIME_BUDGET_S])
def test_budget_that_does_not_run_out_changes_no_result(budget) -> None:
    flat = str(_DEM.flattened())
    reference = json.loads(emlint.equiv(str(_DEM), flat, time_budget_s=None).to_json())
    result = json.loads(emlint.equiv(str(_DEM), flat, time_budget_s=budget).to_json())
    assert result == reference
    assert result["outcome"] == "met"


# ---------------------------------------------------------------------------
# Failing: an expired budget, invalid budgets, invalid input
# ---------------------------------------------------------------------------


def test_expired_budget_makes_every_level_inconclusive() -> None:
    result = emlint.equiv(str(_DEM), str(_DEM.flattened()), time_budget_s=1e-9)
    assert result.outcome == "inconclusive"
    assert result.exit_code == 1
    assert [lv.level for lv in result.levels] == list(LEVELS)
    assert all(lv.status == "inconclusive" for lv in result.levels)
    assert all("time budget" in lv.reason for lv in result.levels)
    assert result.bound == {}
    assert any("time budget" in note for note in result.notes)


@pytest.mark.parametrize("budget", [0, -1.0, float("nan"), float("inf"), True, "10"])
def test_invalid_budget_is_rejected(budget) -> None:
    with pytest.raises(ValueError, match="time_budget_s"):
        emlint.equiv(str(_DEM), str(_DEM), time_budget_s=budget)


def test_invalid_input_is_rejected_even_when_the_budget_is_spent() -> None:
    with pytest.raises(ValueError, match="probabilit"):
        emlint.equiv("error(1.5) D0\n", "error(0.1) D0\n", time_budget_s=1e-9)


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def _cli(tmp_path, *extra: str) -> subprocess.CompletedProcess:
    a, b = tmp_path / "a.dem", tmp_path / "b.dem"
    a.write_text(str(_DEM))
    b.write_text(str(_DEM.flattened()))
    return subprocess.run(
        [sys.executable, "-m", "emlint.cli", "equiv", str(a), str(b), *extra],
        capture_output=True,
        text=True,
        check=False,
    )


def test_cli_expired_budget_exits_1(tmp_path) -> None:
    proc = _cli(tmp_path, "--time-budget", "1e-9", "--format", "json")
    assert proc.returncode == 1, proc.stderr
    data = json.loads(proc.stdout)
    assert data["outcome"] == "inconclusive"
    assert all(lv["status"] == "inconclusive" for lv in data["levels"])


def test_cli_default_budget_decides(tmp_path) -> None:
    assert _cli(tmp_path).returncode == 0


@pytest.mark.parametrize("value", ["0", "-3"])
def test_cli_invalid_budget_exits_3(tmp_path, value) -> None:
    assert _cli(tmp_path, "--time-budget", value).returncode == 3
