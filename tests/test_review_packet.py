"""Tests for tools/review_packet.py tiered merge-risk classification."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
if not (_REPO_ROOT / "tools" / "review_packet.py").is_file():
    pytest.skip("dev-only tools/review_packet.py not present", allow_module_level=True)

sys.path.insert(0, str(_REPO_ROOT / "tools"))

import review_packet as rp  # noqa: E402

# ---------------------------------------------------------------------------
# Pure merge-risk classification
# ---------------------------------------------------------------------------


def test_low_risk_for_small_docs_and_tests_change() -> None:
    files = [("docs/checks.md", 12, 4), ("tests/test_example.py", 20, 2)]
    diff = (
        "diff --git a/tests/test_example.py b/tests/test_example.py\n"
        "+++ b/tests/test_example.py\n"
        '+assert result.severity == "error"\n'
    )
    risk = rp.classify_merge_risk(files, diff)
    assert risk.tier == "LOW"
    assert risk.owned_hits == ()
    assert risk.severity_changes == 0
    assert risk.exit_changes == 0


def test_medium_risk_for_experimental_or_tools_change() -> None:
    files = [("experimental/checks.py", 35, 5)]
    risk = rp.classify_merge_risk(files, "")
    assert risk.tier == "MEDIUM"
    assert any("outside low-risk areas" in r for r in risk.reasons)


def test_medium_risk_for_oversized_test_only_change() -> None:
    files = [("tests/test_big.py", 180, 40)]
    risk = rp.classify_merge_risk(files, "")
    assert risk.tier == "MEDIUM"
    assert risk.total_lines == 220
    assert any("size budget" in r for r in risk.reasons)


def test_high_risk_for_human_owned_path() -> None:
    files = [("emlint/checks/coverage.py", 10, 2)]
    risk = rp.classify_merge_risk(files, "")
    assert risk.tier == "HIGH"
    assert risk.owned_hits == ("emlint/checks/coverage.py",)


def test_high_risk_for_release_automation() -> None:
    files = [("release.sh", 3, 1)]
    risk = rp.classify_merge_risk(files, "")
    assert risk.tier == "HIGH"
    assert any("release automation" in r for r in risk.reasons)


def test_high_risk_for_severity_or_exit_change_in_non_owned_emlint_module() -> None:
    files = [("emlint/circuits/noise.py", 4, 2)]
    diff = (
        "diff --git a/emlint/circuits/noise.py b/emlint/circuits/noise.py\n"
        "+++ b/emlint/circuits/noise.py\n"
        '-    severity="warning",\n'
        '+    severity="error",\n'
    )
    risk = rp.classify_merge_risk(files, diff)
    assert risk.tier == "HIGH"
    assert risk.severity_changes == 2


def test_high_risk_for_proven_label_change_in_notes_or_papers() -> None:
    files = [("papers/example/MANUSCRIPT.md", 2, 1)]
    diff = (
        "diff --git a/papers/example/MANUSCRIPT.md "
        "b/papers/example/MANUSCRIPT.md\n"
        "+++ b/papers/example/MANUSCRIPT.md\n"
        "+Status: PROVEN\n"
    )
    risk = rp.classify_merge_risk(files, diff)
    assert risk.tier == "HIGH"
    assert risk.proven_changes == 1


# ---------------------------------------------------------------------------
# End-to-end git integration
# ---------------------------------------------------------------------------


def _clean_git_env() -> dict[str, str]:
    """Strip parent GIT_* hook variables so temp-repo git commands stay isolated."""
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def _run_git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=repo,
        env=_clean_git_env(),
        check=True,
        capture_output=True,
        text=True,
    )


def test_analyze_range_and_cli_json_on_temp_git_repo(tmp_path: Path) -> None:
    _run_git(tmp_path, "init", "-b", "main")
    _run_git(tmp_path, "config", "user.name", "Test")
    _run_git(tmp_path, "config", "user.email", "test@example.com")

    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text("hello\n", encoding="utf-8")
    _run_git(tmp_path, "add", ".")
    _run_git(tmp_path, "commit", "-m", "base")

    (tmp_path / "emlint").mkdir()
    (tmp_path / "emlint" / "model.py").write_text(
        "def helper():\n    return 1\n", encoding="utf-8"
    )
    _run_git(tmp_path, "add", ".")
    _run_git(tmp_path, "commit", "-m", "touch owned")

    packet = rp.build_packet("HEAD~1", "HEAD", repo_root=tmp_path)
    assert "Tier: **HIGH**" in packet
    assert "`emlint/model.py`" in packet
    assert "`helper`" in packet

    proc = subprocess.run(
        [
            sys.executable,
            str(_REPO_ROOT / "tools" / "review_packet.py"),
            "--json",
            "--repo",
            str(tmp_path),
            "HEAD~1",
            "HEAD",
        ],
        env=_clean_git_env(),
        check=True,
        capture_output=True,
        text=True,
    )
    payload = json.loads(proc.stdout)
    assert payload["merge_risk"]["tier"] == "HIGH"
    assert payload["merge_risk"]["owned_hits"] == ["emlint/model.py"]
    assert payload["added_definitions"] == ["helper"]
