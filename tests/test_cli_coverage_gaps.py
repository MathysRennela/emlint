"""Behaviour tests for CLI paths the main CLI suites do not reach.

Each test runs ``emlint.cli.main`` in-process from a temporary working
directory (so only that directory's ``pyproject.toml`` applies) and asserts
the exit code together with a fragment of standard output or standard error.
Exit codes: 0 pass, 1 error, 2 warnings/inconclusive, 3 unlintable input or
invalid configuration.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from emlint.cli import main

PASSING_DEM = "error(0.1) D0 L0\ndetector D0\n"
ERROR_DEM = "error(0.1) L0\n"  # detectability error: an undetectable logical flip
CIRCUIT = "X_ERROR(0.1) 0\nM 0\nDETECTOR rec[-1]\nOBSERVABLE_INCLUDE(0) rec[-1]\n"


def _run(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    cwd: Path,
    args: list[str],
) -> tuple[int, str, str]:
    """Run ``emlint <args>`` in-process from *cwd*; return (code, out, err)."""
    monkeypatch.chdir(cwd)
    monkeypatch.setattr(sys, "argv", ["emlint", *args])
    code = 0
    try:
        main()
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 0
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _pyproject(directory: Path, body: str) -> None:
    (directory / "pyproject.toml").write_text(body, encoding="utf-8")


# ---------------------------------------------------------------------------
# Source resolution
# ---------------------------------------------------------------------------


def test_raw_text_longer_than_path_limit_is_linted_as_dem(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    # A raw DEM argument longer than the OS file-name limit must not crash the
    # file/directory probe; it is linted as DEM text.
    long_text = PASSING_DEM + "# " + "x" * 5000 + "\n"
    code, out, _err = _run(monkeypatch, capsys, tmp_path, ["check", long_text])
    assert code == 0
    assert "Error mechanisms: 1" in out
    assert "detectability" in out


def test_glob_matching_directory_lints_files_inside_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "bad.dem").write_text(ERROR_DEM, encoding="utf-8")
    code, out, _err = _run(monkeypatch, capsys, tmp_path, ["check", "su*"])
    assert code == 1
    assert "==> sub/bad.dem <==" in out
    assert "1 target(s): 0 passed, 1 with errors" in out


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
def test_non_utf8_file_is_unlintable(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    (tmp_path / "bad.dem").write_bytes(b"\xff\xfe error(0.1) D0\n")
    code, out, err = _run(monkeypatch, capsys, tmp_path, ["check", "bad.dem"])
    assert code == 3
    assert "unable to lint input" in err
    assert "No static checks were run." in err
    assert "✓" not in out


# ---------------------------------------------------------------------------
# SARIF for inline sources
# ---------------------------------------------------------------------------


def test_single_inline_sarif_results_have_no_file_location(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    code, out, _err = _run(
        monkeypatch, capsys, tmp_path, ["check", ERROR_DEM, "--format", "sarif"]
    )
    assert code == 1
    results = json.loads(out)["runs"][0]["results"]
    assert any(r["ruleId"] == "DEM001" for r in results)
    assert all("locations" not in r for r in results)


def test_multi_inline_sarif_labels_each_argument_without_location(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    code, out, _err = _run(
        monkeypatch,
        capsys,
        tmp_path,
        ["check", ERROR_DEM, PASSING_DEM, "--format", "sarif"],
    )
    assert code == 1
    run = json.loads(out)["runs"][0]
    assert run["properties"]["exit_code"] == 1
    sources = [t["source"] for t in run["properties"]["targets"]]
    assert sources == ["<argument 1>", "<argument 2>"]
    assert run["results"]
    assert all("locations" not in r for r in run["results"])
    assert {r["properties"]["source"] for r in run["results"]} == {"<argument 1>"}


# ---------------------------------------------------------------------------
# Profile and option conflicts (exit 3)
# ---------------------------------------------------------------------------


def test_explicit_check_outside_profile_is_invalid_configuration(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    # subsystem-code does not enable connectivity.
    code, out, err = _run(
        monkeypatch,
        capsys,
        tmp_path,
        [
            "check",
            PASSING_DEM,
            "--profile",
            "subsystem-code",
            "--check",
            "connectivity",
        ],
    )
    assert code == 3
    assert "check(s) connectivity are outside profile 'subsystem-code'" in err
    assert out == ""


def test_circuit_mode_explicit_check_outside_profile_is_invalid_configuration(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    (tmp_path / "c.stim").write_text(CIRCUIT, encoding="utf-8")
    code, out, err = _run(
        monkeypatch,
        capsys,
        tmp_path,
        [
            "check",
            "--circuit",
            "c.stim",
            "--profile",
            "subsystem-code",
            "--check",
            "connectivity",
        ],
    )
    assert code == 3
    assert "check(s) connectivity are outside profile 'subsystem-code'" in err
    assert out == ""


def test_circuit_mode_non_utf8_file_is_unlintable(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    (tmp_path / "bad.stim").write_bytes(b"\xff\xfe M 0\n")
    code, out, err = _run(
        monkeypatch, capsys, tmp_path, ["check", "--circuit", "bad.stim"]
    )
    assert code == 3
    assert "unable to lint input" in err
    assert "No static checks were run." in err
    assert out == ""


def test_localize_with_codes_is_invalid_configuration(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    (tmp_path / "c.stim").write_text(CIRCUIT, encoding="utf-8")
    code, _out, err = _run(
        monkeypatch,
        capsys,
        tmp_path,
        ["check", PASSING_DEM, "--codes", "--localize", "c.stim"],
    )
    assert code == 3
    assert "--localize cannot be combined with --codes" in err


# ---------------------------------------------------------------------------
# [tool.emlint] values of the wrong type (exit 3)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("setting", "fragment"),
    [
        ("profile = 3", "Unknown profile 3"),
        ("format = 3", "format must be one of: text, json, sarif"),
        ("severity = 3", "severity must be one of: error, warning, info"),
    ],
)
def test_check_non_string_project_setting_is_invalid_configuration(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    setting: str,
    fragment: str,
) -> None:
    _pyproject(tmp_path, f"[tool.emlint]\n{setting}\n")
    code, out, err = _run(monkeypatch, capsys, tmp_path, ["check", PASSING_DEM])
    assert code == 3
    assert fragment in err
    assert out == ""


# ---------------------------------------------------------------------------
# emlint relate: project configuration errors (exit 3)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "fragment"),
    [
        ("[tool.emlint\n", "Invalid project configuration"),
        ('[tool.emlint]\ncontext = "x"\n', "context must be a TOML table"),
        ('[tool.emlint]\nformat = "xml"\n', "format must be one of: text, json, sarif"),
        (
            '[tool.emlint]\nseverity = "fatal"\n',
            "severity must be one of: error, warning, info",
        ),
    ],
    ids=["malformed-toml", "context-not-table", "bad-format", "bad-severity"],
)
def test_relate_invalid_project_configuration_exits_3(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    body: str,
    fragment: str,
) -> None:
    _pyproject(tmp_path, body)
    (tmp_path / "m.dem").write_text(PASSING_DEM, encoding="utf-8")
    (tmp_path / "c.stim").write_text(CIRCUIT, encoding="utf-8")
    code, out, err = _run(monkeypatch, capsys, tmp_path, ["relate", "m.dem", "c.stim"])
    assert code == 3
    assert fragment in err
    assert out == ""
