"""Validation tests for reusable GitHub Action and remote pre-commit hooks (#170)."""

from __future__ import annotations

import re
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def test_action_yml_exists_and_declares_sarif_and_outputs() -> None:
    action_path = ROOT / "action.yml"
    assert action_path.is_file()
    text = action_path.read_text()
    assert "using: composite" in text
    assert "upload-sarif" in text
    assert "github/codeql-action/upload-sarif" in text
    assert "GITHUB_STEP_SUMMARY" in text
    assert "exit-code:" in text


def test_pre_commit_hooks_yaml_exists_and_declares_hooks() -> None:
    hooks_path = ROOT / ".pre-commit-hooks.yaml"
    assert hooks_path.is_file()
    text = hooks_path.read_text()
    assert "id: emlint" in text
    assert "id: emlint-errors-only" in text
    assert "'emlint', 'check'" in text
    assert "language: python" in text


def test_yaml_manifests_parse_cleanly_when_pyyaml_installed() -> None:
    yaml = pytest.importorskip("yaml")

    action = yaml.safe_load((ROOT / "action.yml").read_text())
    assert isinstance(action, dict)
    assert action["runs"]["using"] == "composite"
    assert "source" in action["inputs"]
    assert action["inputs"]["source"]["required"] is True
    assert "exit-code" in action["outputs"]
    assert "sarif-file" in action["outputs"]
    assert len(action["runs"]["steps"]) >= 3

    hooks = yaml.safe_load((ROOT / ".pre-commit-hooks.yaml").read_text())
    assert isinstance(hooks, list)
    hook_ids = {h["id"] for h in hooks}
    assert {"emlint", "emlint-errors-only"} <= hook_ids
    for hook in hooks:
        assert hook["language"] == "python"
        assert hook["entry"].startswith("python -c ")
        assert hook["files"] == r"\.dem$"


def _hook_entries() -> dict[str, str]:
    """Extract ``id -> entry`` from the hooks manifest without needing PyYAML."""
    text = (ROOT / ".pre-commit-hooks.yaml").read_text()
    ids = re.findall(r"^- id: (\S+)$", text, flags=re.MULTILINE)
    entries = re.findall(r"^  entry: (.+)$", text, flags=re.MULTILINE)
    assert len(ids) == len(entries)
    return dict(zip(ids, entries))


@pytest.mark.skipif(shutil.which("emlint") is None, reason="emlint not on PATH")
@pytest.mark.parametrize("hook_id", ["emlint", "emlint-errors-only"])
def test_pre_commit_hook_entry_lints_multiple_staged_files(hook_id: str) -> None:
    # pre-commit appends every staged .dem path to the entry; `emlint check`
    # takes one source, so the entry must lint each file and fail if any fails.
    argv = shlex.split(_hook_entries()[hook_id])
    fixed = str(ROOT / "examples" / "fixed.dem")
    buggy = str(ROOT / "examples" / "buggy.dem")

    clean = subprocess.run([*argv, fixed, fixed], capture_output=True, text=True)
    assert clean.returncode == 0, clean.stdout + clean.stderr
    assert "unrecognized arguments" not in clean.stderr

    failing = subprocess.run([*argv, fixed, buggy], capture_output=True, text=True)
    assert failing.returncode != 0

    nothing = subprocess.run(argv, capture_output=True, text=True)
    assert nothing.returncode == 0
