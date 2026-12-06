"""Validation tests for reusable GitHub Action and remote pre-commit hooks."""

from __future__ import annotations

import re
import shlex
import os
import shutil
import subprocess
import sys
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
    assert "entry: emlint check" in text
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
        assert hook["entry"].startswith("emlint check")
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
def test_pre_commit_hook_entry_lints_multiple_staged_files(
    hook_id: str, tmp_path: Path
) -> None:
    # pre-commit appends every staged .dem path to the entry; `emlint check`
    # lints all of them and fails if any fails (multi-target CLI).
    argv = shlex.split(_hook_entries()[hook_id])
    fixed = str(ROOT / "examples" / "fixed.dem")
    buggy = str(ROOT / "examples" / "buggy.dem")
    if hook_id == "emlint-errors-only":
        # buggy.dem's defect (a dead detector) is warning-severity, which this
        # hook ignores by design; it used to exit 2 only because the coordinate-
        # less file left hook_errors/temporal_span inconclusive. Give the hook
        # an error-severity defect instead: an observable flip with no detector.
        error_dem = tmp_path / "error_bug.dem"
        error_dem.write_text(Path(fixed).read_text() + "\nerror(0.1) L0\n")
        buggy = str(error_dem)

    clean = subprocess.run([*argv, fixed, fixed], capture_output=True, text=True)
    assert clean.returncode == 0, clean.stdout + clean.stderr
    assert "unrecognized arguments" not in clean.stderr

    if hook_id == "emlint-errors-only":
        # The warning-only buggy.dem is ignored by this hook: exit 0.
        warning_only = str(ROOT / "examples" / "buggy.dem")
        res = subprocess.run([*argv, warning_only], capture_output=True, text=True)
        assert res.returncode == 0, res.stdout + res.stderr

    alone = subprocess.run([*argv, buggy], capture_output=True, text=True)
    # Exact codes: an error-severity defect exits 1; buggy.dem's
    # warning-severity dead detector exits 2.
    expected_code = 1 if hook_id == "emlint-errors-only" else 2
    assert alone.returncode == expected_code, alone.stdout + alone.stderr
    # The aggregate equals the buggy file's own code in either order: a clean
    # file never masks it. (pre-commit never runs a hook with zero files.)
    failing = subprocess.run([*argv, fixed, buggy], capture_output=True, text=True)
    assert failing.returncode == alone.returncode, failing.stdout + failing.stderr
    reversed_ = subprocess.run([*argv, buggy, fixed], capture_output=True, text=True)
    assert reversed_.returncode == alone.returncode


def _run_action_step(tmp_path: Path, **inputs: str) -> tuple[int, str, str, str]:
    """Run the Action's "Run emlint check" script with this checkout's emlint.

    Returns the exit status, the argv emlint received, GITHUB_OUTPUT and the
    job summary.
    """
    yaml = pytest.importorskip("yaml")
    if shutil.which("bash") is None:
        pytest.skip("bash is not available")
    action = yaml.safe_load((ROOT / "action.yml").read_text())
    step = next(s for s in action["runs"]["steps"] if s.get("id") == "run-emlint")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    argv_log = tmp_path / "argv.txt"
    shim = bin_dir / "emlint"
    shim.write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s\\n" "$*" >> {shlex.quote(str(argv_log))}\n'
        f"PYTHONPATH={shlex.quote(str(ROOT))} "
        f'exec {shlex.quote(sys.executable)} -m emlint.cli "$@"\n'
    )
    shim.chmod(0o755)
    output, summary = tmp_path / "out.txt", tmp_path / "summary.md"
    defaults = {
        name: str(spec.get("default", "")) for name, spec in action["inputs"].items()
    }
    values = {**defaults, "upload-sarif": "false", **inputs}
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "GITHUB_OUTPUT": str(output),
        "GITHUB_STEP_SUMMARY": str(summary),
    }
    for name, expression in step["env"].items():
        key = expression.removeprefix("${{ inputs.").removesuffix(" }}")
        env[name] = values[key]
    run = subprocess.run(
        ["bash", "-c", step["run"]], env=env, capture_output=True, text=True
    )
    argv = argv_log.read_text() if argv_log.exists() else ""
    read = lambda p: p.read_text() if p.exists() else ""  # noqa: E731
    return run.returncode, argv, read(output), read(summary)


def test_action_circuit_input_lints_stim_circuits(tmp_path: Path) -> None:
    circuits = tmp_path / "circuits"
    circuits.mkdir()
    stim = pytest.importorskip("stim")
    circuit = stim.Circuit.generated(
        "repetition_code:memory",
        distance=3,
        rounds=2,
        before_measure_flip_probability=0.01,
    )
    (circuits / "rep.stim").write_text(str(circuit))
    code, argv, output, summary = _run_action_step(
        tmp_path, source=str(circuits), circuit="true", severity="error"
    )
    assert "--circuit" in argv.split()
    assert code == 0 and "exit-code=0" in output
    assert "| Input kind | circuit |" in summary


def test_action_circuit_input_defaults_to_dem_mode(tmp_path: Path) -> None:
    code, argv, output, summary = _run_action_step(
        tmp_path, source=str(ROOT / "examples" / "buggy.dem"), severity="error"
    )
    assert "--circuit" not in argv.split()
    assert code == 0 and "exit-code=0" in output
    assert "| Input kind | DEM |" in summary


@pytest.mark.parametrize(
    "source, shown",
    [
        ("error(0.1) D0 L0\nerror(0.1) D0 L0\n", "| Source | `raw text, 2 lines` |"),
        ("a|b`c", "| Source | `a\\|b'c` |"),
        ("x" * 300, "| Source | `" + "x" * 200 + "...` |"),
    ],
)
def test_action_summary_shows_the_source_safely(
    tmp_path: Path, source: str, shown: str
) -> None:
    # Regression: raw DEM text with newlines, "|" or "`" broke the
    # job summary's Markdown table.
    _, _, _, summary = _run_action_step(tmp_path, source=source)
    assert shown in summary.splitlines()


def test_action_rejects_a_circuit_value_other_than_true_or_false(
    tmp_path: Path,
) -> None:
    code, argv, output, _ = _run_action_step(
        tmp_path, source=str(ROOT / "examples" / "buggy.dem"), circuit="yes"
    )
    assert code == 3 and "exit-code=3" in output
    assert argv == ""  # emlint never ran


def test_action_source_shaped_like_an_option_is_a_target_not_an_option(
    tmp_path: Path,
) -> None:
    # Regression: source "--help" printed the help and exited 0
    # with nothing linted. After "--" it is a target, and an unreadable one.
    code, argv, output, _ = _run_action_step(tmp_path, source="--help")
    assert argv.split()[-2:] == ["--", "--help"]
    assert code == 3 and "exit-code=3" in output


def test_action_scripts_take_inputs_only_through_the_environment() -> None:
    # Regression: ${{ inputs.emlint-version }} pasted into the
    # install script let a quote in the value run shell code.
    yaml = pytest.importorskip("yaml")
    action = yaml.safe_load((ROOT / "action.yml").read_text())
    for step in action["runs"]["steps"]:
        assert "${{" not in step.get("run", ""), step.get("name")
