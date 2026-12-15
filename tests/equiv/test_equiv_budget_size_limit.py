"""The size limit of ``emlint equiv`` follows its time budget.

Loading and validation always run to completion, so an input whose size the budget
cannot cover is not compared: every level is ``inconclusive`` at once, with the
budget that would allow it. A larger budget raises the limit, up to
``MAX_FLATTENED``; no budget keeps ``MAX_FLATTENED``.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

import emlint
from emlint.equiv.ladder import (
    DEFAULT_TIME_BUDGET_S,
    MAX_FLATTENED,
    size_limit,
)

# 3,000 flattened mechanisms: over the limit of a 0.1 s budget (2,500).
_LOOP = "repeat 3000 {\n error(0.01) D0 D1\n shift_detectors 1\n}\n"


# ---------------------------------------------------------------------------
# Passing: the limit and inputs under it
# ---------------------------------------------------------------------------


def test_limit_follows_the_budget() -> None:
    assert size_limit(None) == MAX_FLATTENED
    assert size_limit(DEFAULT_TIME_BUDGET_S) == 250_000
    assert size_limit(0.1) == 2_500
    assert size_limit(10_000.0) == MAX_FLATTENED


@pytest.mark.parametrize("budget", [None, DEFAULT_TIME_BUDGET_S])
def test_input_under_the_limit_is_compared(budget) -> None:
    result = emlint.equiv(_LOOP, _LOOP, time_budget_s=budget)
    assert result.outcome == "met"


# ---------------------------------------------------------------------------
# Failing: inputs over the limit, and invalid input
# ---------------------------------------------------------------------------


def test_input_over_the_budget_limit_is_inconclusive_with_the_budget_needed() -> None:
    result = emlint.equiv(_LOOP, _LOOP, time_budget_s=0.1)
    assert result.outcome == "inconclusive"
    assert result.exit_code == 1
    assert all(lv.status == "inconclusive" for lv in result.levels)
    reason = result.levels[0].reason
    assert "limit 2,500" in reason
    assert "time budget of 0.1 s" in reason
    assert "a budget of 0.2 s would allow it" in reason
    assert size_limit(0.2) >= 3_000
    assert result.bound == {}


def test_invalid_rates_are_rejected_over_the_limit() -> None:
    bad = "repeat 3000 {\n error(1.5) D0\n shift_detectors 1\n}\n"
    with pytest.raises(ValueError):
        emlint.equiv(bad, _LOOP, time_budget_s=0.1)


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def test_cli_budget_limit(tmp_path) -> None:
    a = tmp_path / "a.dem"
    a.write_text(_LOOP)
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "emlint.cli",
            "equiv",
            str(a),
            str(a),
            "--time-budget",
            "0.1",
            "--format",
            "json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1, proc.stderr
    data = json.loads(proc.stdout)
    assert all(lv["status"] == "inconclusive" for lv in data["levels"])
    assert "time budget" in data["levels"][0]["reason"]
