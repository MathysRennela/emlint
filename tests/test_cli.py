"""Tests for the emlint CLI (emlint/cli.py).

All tests invoke main() in-process with sys.argv patched so that
pytest-cov instruments every branch inside main().
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys

import pytest

from emlint.cli import _build_parser, main
from emlint.profiles import PROFILES, Profile

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

PASSING_DEM = "error(0.1) D0 L0\ndetector D0\n"
ERROR_DEM = "error(0.1) L0\n"  # detectability violation (no detectors)
WARNING_DEM = "error(0.1) D0 L0\nerror(0.1) D0 D0 D0 L0\ndetector D0\n"  # repeated target (warning)


class _Result:
    def __init__(self, stdout: str, stderr: str, returncode: int) -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


def _run(args: list[str]) -> _Result:
    """Invoke main() in-process with argv patched; capture output and exit code."""
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    old_argv = sys.argv
    sys.argv = ["emlint"] + args
    returncode = 0
    try:
        with (
            contextlib.redirect_stdout(stdout_buf),
            contextlib.redirect_stderr(stderr_buf),
        ):
            main()
    except SystemExit as exc:
        returncode = exc.code if isinstance(exc.code, int) else 0
    finally:
        sys.argv = old_argv
    return _Result(stdout_buf.getvalue(), stderr_buf.getvalue(), returncode)


def _run_with_cwd(directory, args: list[str]) -> _Result:
    """Run _run from *directory* so project pyproject.toml settings apply."""
    import os

    old_cwd = os.getcwd()
    os.chdir(directory)
    try:
        return _run(args)
    finally:
        os.chdir(old_cwd)


# ---------------------------------------------------------------------------
# --version
# ---------------------------------------------------------------------------


def test_version_flag():
    with pytest.raises(SystemExit) as exc:
        _build_parser().parse_args(["--version"])
    assert exc.value.code == 0


# ---------------------------------------------------------------------------
# Exit codes
# ---------------------------------------------------------------------------


def test_exit_0_on_all_checks_pass(tmp_path):
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run(["check", str(dem_file)])
    assert result.returncode == 0


def test_exit_1_on_error_severity_failure(tmp_path):
    dem_file = tmp_path / "bad.dem"
    dem_file.write_text(ERROR_DEM)
    result = _run(["check", str(dem_file)])
    assert result.returncode == 1


def test_exit_2_on_warning_only_failure(tmp_path):
    dem_file = tmp_path / "warn.dem"
    dem_file.write_text(WARNING_DEM)
    result = _run(["check", str(dem_file)])
    assert result.returncode == 2


# ---------------------------------------------------------------------------
# Output format
# ---------------------------------------------------------------------------


def test_default_battery_omits_opt_in_mechanism_arity(tmp_path):
    dem_file = tmp_path / "hyperedge.dem"
    dem_file.write_text("error(0.1) D0 D1 D2\ndetector D0\ndetector D1\ndetector D2\n")

    default = _run(["check", str(dem_file), "--format", "json"])
    default_names = {r["name"] for r in json.loads(default.stdout)["results"]}
    assert "mechanism_arity" not in default_names

    explicit = _run(
        [
            "check",
            str(dem_file),
            "--check",
            "mechanism_arity",
            "--format",
            "json",
        ]
    )
    explicit_data = json.loads(explicit.stdout)
    assert explicit_data["results"][0]["name"] == "mechanism_arity"
    assert explicit.returncode == 2


def test_graphlike_profile_includes_opt_in_mechanism_arity(tmp_path):
    dem_file = tmp_path / "hyperedge.dem"
    dem_file.write_text("error(0.1) D0 D1 D2\ndetector D0\ndetector D1\ndetector D2\n")

    result = _run(
        [
            "check",
            str(dem_file),
            "--profile",
            "graphlike",
            "--format",
            "json",
        ]
    )

    names = {r["name"] for r in json.loads(result.stdout)["results"]}
    assert "mechanism_arity" in names


def test_text_format_is_default(tmp_path):
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run(["check", str(dem_file)])
    assert "Detectors" in result.stdout


def test_json_format_is_valid_json(tmp_path):
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run(["check", str(dem_file), "--format", "json"])
    data = json.loads(result.stdout)
    assert "results" in data


def test_json_format_all_passed_field(tmp_path):
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run(["check", str(dem_file), "--format", "json"])
    data = json.loads(result.stdout)
    assert isinstance(data["all_passed"], bool)


# ---------------------------------------------------------------------------
# Vacuity disclosure
# ---------------------------------------------------------------------------


def test_empty_dem_is_disclosed_as_vacuous(tmp_path):
    """A mechanism-free DEM must be disclosed, not read as a clean audit."""
    dem_file = tmp_path / "empty.dem"
    dem_file.write_text("")
    result = _run(["check", str(dem_file)])
    assert "[vacuous]" in result.stdout
    assert "no error mechanisms" in result.stdout


def test_empty_dem_vacuity_disclosure_keeps_exit_0(tmp_path):
    """The disclosure is report-layer only: it carries no severity."""
    dem_file = tmp_path / "empty.dem"
    dem_file.write_text("")
    result = _run(["check", str(dem_file)])
    assert result.returncode == 0


def test_non_empty_dem_has_no_vacuity_disclosure(tmp_path):
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run(["check", str(dem_file)])
    assert "[vacuous]" not in result.stdout


def test_json_output_carries_vacuity_flag(tmp_path):
    dem_file = tmp_path / "empty.dem"
    dem_file.write_text("")
    result = _run(["check", str(dem_file), "--format", "json"])
    assert json.loads(result.stdout)["is_vacuous"] is True


# ---------------------------------------------------------------------------
# --check filter
# ---------------------------------------------------------------------------


def test_check_flag_restricts_results(tmp_path):
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run(
        [
            "check",
            str(dem_file),
            "--format",
            "json",
            "--check",
            "detectability,sensitivity",
        ]
    )
    data = json.loads(result.stdout)
    names = {r["name"] for r in data["results"]}
    assert names == {"detectability", "sensitivity"}


def test_only_flag_restricts_results(tmp_path):
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run(
        ["check", str(dem_file), "--format", "json", "--only", "detectability"]
    )
    data = json.loads(result.stdout)
    assert {r["name"] for r in data["results"]} == {"detectability"}


def test_ignore_flag_excludes_results(tmp_path):
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run(
        ["check", str(dem_file), "--format", "json", "--ignore", "sensitivity"]
    )
    data = json.loads(result.stdout)
    assert "sensitivity" not in {r["name"] for r in data["results"]}


@pytest.mark.parametrize("flag", ["--check", "--only"])
def test_repeated_selection_flag_accumulates(tmp_path, flag):
    # Every occurrence counts; the last one must not silently replace the rest.
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run(
        [
            "check",
            str(dem_file),
            "--format",
            "json",
            flag,
            "detectability",
            flag,
            "sensitivity,observable_coverage",
        ]
    )
    data = json.loads(result.stdout)
    assert {r["name"] for r in data["results"]} == {
        "detectability",
        "sensitivity",
        "observable_coverage",
    }


def test_repeated_ignore_flag_accumulates(tmp_path):
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run(
        [
            "check",
            str(dem_file),
            "--format",
            "json",
            "--ignore",
            "detectability",
            "--ignore",
            "sensitivity",
        ]
    )
    names = {r["name"] for r in json.loads(result.stdout)["results"]}
    assert names and not names & {"detectability", "sensitivity"}


def test_repeated_check_flag_accumulates_in_circuit_mode(tmp_path):
    circuit = tmp_path / "c.stim"
    circuit.write_text("R 0\nX_ERROR(0.1) 0\nM 0\nDETECTOR rec[-1]\n")
    result = _run(
        [
            "check",
            "--circuit",
            str(circuit),
            "--format",
            "json",
            "--check",
            "detectability",
            "--check",
            "measurement_coverage",
        ]
    )
    names = {r["name"] for r in json.loads(result.stdout)["results"]}
    assert {"detectability", "measurement_coverage"} <= names


def test_sarif_format_is_valid(tmp_path):
    dem_file = tmp_path / "bad.dem"
    dem_file.write_text(ERROR_DEM)
    result = _run(["check", str(dem_file), "--format", "sarif"])
    data = json.loads(result.stdout)
    assert data["version"] == "2.1.0"
    assert data["runs"][0]["results"][0]["ruleId"] == "DEM001"
    assert data["runs"][0]["results"][0]["properties"]["check_name"] == "detectability"


def test_single_target_sarif_results_are_located(tmp_path, monkeypatch):
    # GitHub code scanning requires a location on every result; the Action
    # uploads single-target SARIF.
    _write(tmp_path, "dems/bad.dem", ERROR_DEM)
    monkeypatch.chdir(tmp_path)
    result = _run(["check", "dems/bad.dem", "--format", "sarif"])
    assert result.returncode == 1
    findings = json.loads(result.stdout)["runs"][0]["results"]
    assert findings
    for finding in findings:
        location = finding["locations"][0]["physicalLocation"]
        assert location["artifactLocation"]["uri"] == "dems/bad.dem"


def test_project_settings_apply_to_check(tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").write_text(
        "[tool.emlint]\nonly = ['detectability']\nformat = 'json'\n"
    )
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    monkeypatch.chdir(tmp_path)
    result = _run(["check", str(dem_file)])
    data = json.loads(result.stdout)
    assert {r["name"] for r in data["results"]} == {"detectability"}


def test_check_flag_unknown_name_exits_nonzero(tmp_path):
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run(["check", str(dem_file), "--check", "nonexistent_check"])
    assert result.returncode != 0
    assert "nonexistent_check" in result.stderr or "nonexistent_check" in result.stdout


# ---------------------------------------------------------------------------
# Error handling
# ---------------------------------------------------------------------------


def test_nonexistent_file_does_not_traceback():
    result = _run(["check", "/nonexistent/path/circuit.dem"])
    assert result.returncode != 0
    assert "Traceback" not in result.stderr


def test_no_subcommand_exits_0():
    result = _run([])
    assert result.returncode == 0


def test_raw_dem_string_input():
    result = _run(["check", PASSING_DEM])
    assert result.returncode == 0


def test_valid_mixed_coordinate_dem_is_linted():
    dem = "detector(1, 2) D0\ndetector(3, 4, 5) D1\nerror(0.01) D0 D1 L0"
    result = _run(
        ["check", dem, "--only", "mechanism_time_span", "--context", "round_axis=-1"]
    )
    # Mixed coordinate dimensions make mechanism_time_span inconclusive,
    # which surfaces as exit code 2 (warnings/inconclusive), not a crash.
    assert result.returncode == 2
    assert "Detectors" in result.stdout


def test_unparseable_dem_has_distinct_exit_code():
    result = _run(["check", "this is not a DEM"])
    assert result.returncode == 3
    assert "unable to lint input" in result.stderr
    assert "No static checks were run." in result.stderr


def test_directory_input_has_distinct_exit_code(tmp_path):
    result = _run(["check", str(tmp_path)])
    assert result.returncode == 3
    assert "unable to lint input" in result.stderr
    assert "Traceback" not in result.stderr


# ---------------------------------------------------------------------------
# --severity filter
# ---------------------------------------------------------------------------


def test_severity_error_suppresses_warnings(tmp_path):
    """--severity error hides warning-severity results from output."""
    dem_file = tmp_path / "warn.dem"
    dem_file.write_text(WARNING_DEM)
    result = _run(["check", str(dem_file), "--format", "json", "--severity", "error"])
    assert result.returncode == 0
    data = json.loads(result.stdout)
    # No warning-severity *verdicts* in output; non-verdict (skipped/inconclusive)
    # results may remain because incompleteness must never be silent.
    assert all(
        r["severity"] == "error" or r["status"] != "verdict" for r in data["results"]
    )


def test_severity_warning_only_exits_2_by_default(tmp_path):
    dem_file = tmp_path / "warn.dem"
    dem_file.write_text(WARNING_DEM)
    result = _run(["check", str(dem_file)])
    assert result.returncode == 2


def test_severity_error_still_exits_1_on_errors(tmp_path):
    """--severity error does not suppress error-severity exit code."""
    dem_file = tmp_path / "bad.dem"
    dem_file.write_text(ERROR_DEM)
    result = _run(["check", str(dem_file), "--severity", "error"])
    assert result.returncode == 1


def test_severity_warning_is_default(tmp_path):
    """Default behaviour includes warnings in output and exits 2 for warnings-only."""
    dem_file = tmp_path / "warn.dem"
    dem_file.write_text(WARNING_DEM)
    result = _run(["check", str(dem_file), "--format", "json"])
    data = json.loads(result.stdout)
    warning_results = [
        r for r in data["results"] if not r["passed"] and r["severity"] == "warning"
    ]
    assert len(warning_results) > 0
    assert result.returncode == 2


# ---------------------------------------------------------------------------
# Disabled-check reporting and severity overrides
# ---------------------------------------------------------------------------


def test_disabled_checks_reported_in_json(tmp_path):
    """--ignore surfaces the omitted check explicitly; omissions are never silent."""
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run(
        ["check", str(dem_file), "--format", "json", "--ignore", "duplicates"]
    )
    data = json.loads(result.stdout)
    assert data["disabled_checks"] == ["duplicates"]
    assert "duplicates" not in {r["name"] for r in data["results"]}


def test_disabled_checks_reported_in_text(tmp_path):
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run(["check", str(dem_file), "--ignore", "sensitivity"])
    assert "[disabled]" in result.stdout
    assert "sensitivity" in result.stdout


def test_disabled_checks_do_not_affect_exit_code(tmp_path):
    """Disabling a warning check removes its exit-2 contribution."""
    dem_file = tmp_path / "warn.dem"
    dem_file.write_text(WARNING_DEM)
    result = _run(
        ["check", str(dem_file), "--format", "json", "--ignore", "duplicates"]
    )
    assert result.returncode == 0


def test_severity_override_downgrade_applied_and_surfaced(tmp_path):
    """A downgrade override changes severity and appears in applied_overrides."""
    (tmp_path / "pyproject.toml").write_text(
        "[tool.emlint]\nformat = 'json'\n"
        "[tool.emlint.severity_overrides]\n"
        "observable_coverage = 'warning'\n"
    )
    # observable_coverage violation: declared L1 never flipped.
    dem_file = tmp_path / "cov.dem"
    dem_file.write_text("detector D0\nerror(0.1) D0 L1\n")
    monkeypatched = _run_with_cwd(
        tmp_path, ["check", str(dem_file), "--allow-severity-downgrade"]
    )
    data = json.loads(monkeypatched.stdout)
    cov = next(r for r in data["results"] if r["name"] == "observable_coverage")
    assert not cov["passed"]
    assert cov["severity"] == "warning"
    assert data["applied_overrides"] == {"observable_coverage": "error"}


def test_severity_override_upgrade_of_heuristic_check_rejected(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        "[tool.emlint]\n" "[tool.emlint.severity_overrides]\n" "duplicates = 'error'\n"
    )
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run_with_cwd(tmp_path, ["check", str(dem_file)])
    assert result.returncode != 0
    assert "heuristic" in result.stderr or "heuristic" in result.stdout


def test_severity_override_unknown_check_rejected(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        "[tool.emlint]\n"
        "[tool.emlint.severity_overrides]\n"
        "no_such_check = 'warning'\n"
    )
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run_with_cwd(tmp_path, ["check", str(dem_file)])
    assert result.returncode != 0
    assert "no_such_check" in result.stderr or "no_such_check" in result.stdout


# ---------------------------------------------------------------------------
# --profile pass-through
# ---------------------------------------------------------------------------


def test_profile_context_requirements_enforced_via_cli(tmp_path):
    """--profile must reach emlint.check(): strict-dem demands circuit_role and
    complete_syndrome for detectability, which yields an explicit skip instead
    of a verdict when no context is declared."""
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run(
        ["check", str(dem_file), "--format", "json", "--profile", "strict-dem"]
    )
    data = json.loads(result.stdout)
    detectability = next(r for r in data["results"] if r["name"] == "detectability")
    assert detectability["status"] == "inconclusive"
    assert "complete_syndrome" in detectability["message"]


def test_profile_severity_overrides_applied_via_cli(tmp_path):
    """Profile-declared severity overrides apply on the CLI path."""
    from emlint.profiles import PROFILES

    # The graphlike profile no longer demands a `decoder` context field: arity
    # applicability is encoded by profile membership, not a per-check argument.
    profile = PROFILES["graphlike"]
    assert not any(name == "*" for name, _ in profile.context_requirements)
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run(
        [
            "check",
            str(dem_file),
            "--format",
            "json",
            "--profile",
            "graphlike",
        ]
    )
    data = json.loads(result.stdout)
    # No decoder context is demanded; detectability still needs its own
    # complete_syndrome context, so it surfaces as inconclusive.
    # detector_redundancy (the detector half of the former
    # linear_independence) is allow-listed but has no declared family
    # expectation on this DEM, so it reports skipped (not a context skip);
    # boundary_symmetry needs two observables and this DEM has one.
    assert data["results"]
    assert all(
        r["status"] != "skipped"
        or r["name"] in {"detector_redundancy", "boundary_symmetry"}
        for r in data["results"]
    )
    boundary = [r for r in data["results"] if r["name"] == "boundary_symmetry"]
    assert all(r["counter_example_data"] == {"num_observables": 1} for r in boundary)
    assert (
        next(r for r in data["results"] if r["name"] == "detectability")["status"]
        == "inconclusive"
    )


def test_filtered_output_preserves_unknown_instructions(
    tmp_path, monkeypatch: pytest.MonkeyPatch
):
    """--severity error display reconstruction keeps the partial-parse flag."""
    from emlint import frontends

    real_from_stim_dem = frontends.from_stim_dem
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)

    def patched(d):
        model = real_from_stim_dem(d)
        model.unknown_instructions.append("adaptive_metadata")
        return model

    monkeypatch.setattr(frontends, "from_stim_dem", patched)
    result = _run(["check", str(dem_file), "--format", "json", "--severity", "error"])
    data = json.loads(result.stdout)
    assert data["unknown_instructions"] == ["adaptive_metadata"]


# ---------------------------------------------------------------------------
# Configuration validation error paths
# ---------------------------------------------------------------------------


def test_cli_rejects_non_table_top_level_tool(tmp_path):
    """[tool] itself must be a TOML table and exit with stable code 3 (IFACE-01)."""
    (tmp_path / "pyproject.toml").write_text("tool = 'not-a-table'\n")
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run_with_cwd(tmp_path, ["check", str(dem_file)])
    assert result.returncode == 3
    assert "Invalid project configuration" in result.stderr
    assert "[tool] must be a TOML table" in result.stderr
    assert "Traceback" not in result.stderr


def test_cli_rejects_non_table_tool_emlint(tmp_path):
    """[tool.emlint] must be a TOML table (catches the uncovered TypeError)."""
    # foo=1 is a valid table; to force the error we need a non-table value.
    (tmp_path / "pyproject.toml").write_text("tool = { emlint = 'not-a-table' }\n")
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run_with_cwd(tmp_path, ["check", str(dem_file)])
    assert result.returncode == 3
    assert "Invalid project configuration" in result.stderr


def test_cli_empty_ignore_overrides_project_ignore(tmp_path):
    """An explicit --ignore '' must clear project-configured ignore list (IFACE-02)."""
    (tmp_path / "pyproject.toml").write_text("[tool.emlint]\nignore = ['duplicates']\n")
    dem_file = tmp_path / "warn.dem"
    dem_file.write_text(WARNING_DEM)
    result = _run_with_cwd(
        tmp_path, ["check", str(dem_file), "--format", "json", "--ignore", ""]
    )
    data = json.loads(result.stdout)
    assert data["disabled_checks"] == []
    assert any(r["name"] == "duplicates" and not r["passed"] for r in data["results"])
    assert result.returncode == 2


def test_cli_rejects_context_not_a_table(tmp_path):
    """[tool.emlint] context must be a TOML table."""
    (tmp_path / "pyproject.toml").write_text("[tool.emlint]\ncontext = 'not-a-table'\n")
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run_with_cwd(tmp_path, ["check", str(dem_file)])
    assert result.returncode != 0
    assert "context must be a TOML table" in result.stderr


def test_cli_rejects_severity_overrides_not_a_table(tmp_path):
    """[tool.emlint] severity_overrides must be a TOML table."""
    (tmp_path / "pyproject.toml").write_text(
        "[tool.emlint]\nseverity_overrides = 'nope'\n"
    )
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run_with_cwd(tmp_path, ["check", str(dem_file)])
    assert result.returncode != 0
    assert "severity_overrides must be a table" in result.stderr


def test_cli_rejects_invalid_context_entry(tmp_path):
    """A malformed --context entry (no '=') must be rejected."""
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run(["check", str(dem_file), "--context", "noequals"])
    assert result.returncode != 0
    assert "Invalid --context" in result.stderr


def test_context_expected_counts_and_sparse_detector_ids(tmp_path):
    import emlint
    from emlint.checks import check_observable_coverage, check_sensitivity

    observable_report = emlint.check(
        "error(0.1) D0",
        checks={"observable_coverage": check_observable_coverage},
        context={"expected_observables": 1},
    )
    observable_result = observable_report.results[0]
    assert not observable_result.passed
    assert observable_result.counter_example_data == {
        "cause": "uncovered_observable",
        "observables": [0],
    }

    observable_dem = tmp_path / "missing_observable.dem"
    observable_dem.write_text("error(0.1) D0\n")
    observable_cli_result = _run(
        [
            "check",
            str(observable_dem),
            "--check",
            "observable_coverage",
            "--context",
            "expected_observables=1",
        ]
    )
    assert observable_cli_result.returncode == 1
    assert "L0" in observable_cli_result.stdout

    gap_dem = "error(0.1) D0\nerror(0.1) D0 D2\n"
    assert emlint.check(gap_dem, checks={"sensitivity": check_sensitivity}).results[
        0
    ].counter_example_data == {
        "cause": "untriggered_detector",
        "detectors": [1],
    }
    assert emlint.check(
        gap_dem,
        checks={"sensitivity": check_sensitivity},
        context={"expected_detector_ids": [0, 1, 2]},
    ).results[0].counter_example_data == {
        "cause": "untriggered_detector",
        "detectors": [1],
    }
    assert (
        emlint.check(
            gap_dem,
            checks={"sensitivity": check_sensitivity},
            context={"expected_detector_ids": [0, 2]},
        )
        .results[0]
        .passed
    )

    sparse_report = emlint.check(
        "error(0.1) D5",
        checks={"sensitivity": check_sensitivity},
        context={"expected_detector_ids": [5]},
    )
    assert sparse_report.results[0].passed

    dem_file = tmp_path / "sparse.dem"
    dem_file.write_text("error(0.1) D5\n")
    cli_result = _run(
        [
            "check",
            str(dem_file),
            "--check",
            "sensitivity",
            "--context",
            "expected_detector_ids=5",
        ]
    )
    assert cli_result.returncode == 0
    assert "All detectors are triggered" in cli_result.stdout


def test_fractional_expected_count_in_project_config_is_rejected(tmp_path):
    dem_file = tmp_path / "input.dem"
    dem_file.write_text("error(0.1) D0\n")
    (tmp_path / "pyproject.toml").write_text(
        "[tool.emlint.context]\nexpected_observables = 0.9\n"
    )

    result = _run_with_cwd(
        tmp_path, ["check", str(dem_file), "--check", "observable_coverage"]
    )

    assert result.returncode == 3
    assert "expected_observables must be a non-negative integer" in result.stderr


def test_cli_rejects_check_and_only_together(tmp_path):
    """--check and --only cannot be used together."""
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run(
        ["check", str(dem_file), "--check", "detectability", "--only", "sensitivity"]
    )
    assert result.returncode != 0
    assert "--check and --only cannot be used together" in result.stderr


def test_cli_rejects_unknown_profile(tmp_path):
    """An unknown --profile must be rejected."""
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run(["check", str(dem_file), "--profile", "no-such-profile"])
    assert result.returncode != 0
    assert "Unknown profile" in result.stderr


def test_cli_rejects_invalid_format_setting(tmp_path):
    """An invalid format in project settings must be rejected."""
    (tmp_path / "pyproject.toml").write_text("[tool.emlint]\nformat = 'xml'\n")
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run_with_cwd(tmp_path, ["check", str(dem_file)])
    assert result.returncode != 0
    assert "format must be one of" in result.stderr


def test_cli_rejects_invalid_severity_setting(tmp_path):
    """An invalid severity in project settings must be rejected."""
    (tmp_path / "pyproject.toml").write_text("[tool.emlint]\nseverity = 'fatal'\n")
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run_with_cwd(tmp_path, ["check", str(dem_file)])
    assert result.returncode != 0
    assert "severity must be one of" in result.stderr


def test_cli_rejects_invalid_override_severity(tmp_path):
    """An invalid override severity value must be rejected."""
    (tmp_path / "pyproject.toml").write_text(
        "[tool.emlint]\n"
        "[tool.emlint.severity_overrides]\n"
        "observable_coverage = 'fatal'\n"
    )
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run_with_cwd(tmp_path, ["check", str(dem_file)])
    assert result.returncode != 0
    assert "Invalid override severity" in result.stderr


def test_cli_info_override_is_exit_neutral_when_downgrade_allowed(tmp_path):
    """Downgrading a failing check to info via config stays exit-code 0 neutral."""
    (tmp_path / "pyproject.toml").write_text(
        "[tool.emlint]\n"
        "only = ['duplicates']\n"
        "[tool.emlint.severity_overrides]\n"
        "duplicates = 'info'\n"
    )
    dem_file = tmp_path / "warn.dem"
    dem_file.write_text(WARNING_DEM)
    # Without --allow-severity-downgrade, exit 3.
    denied = _run_with_cwd(tmp_path, ["check", str(dem_file)])
    assert denied.returncode == 3
    # With --allow-severity-downgrade, exit 0 and surfaced in applied_overrides.
    allowed = _run_with_cwd(
        tmp_path,
        [
            "check",
            str(dem_file),
            "--format",
            "json",
            "--severity",
            "info",
            "--allow-severity-downgrade",
        ],
    )
    assert allowed.returncode == 0
    data = json.loads(allowed.stdout)
    dup = next(r for r in data["results"] if r["name"] == "duplicates")
    assert not dup["passed"]
    assert dup["severity"] == "info"
    assert data["applied_overrides"] == {"duplicates": "warning"}


_TIME_SPAN_DEM = (
    "\n".join(f"detector(0, 0, {t}) D{t}" for t in range(7)) + "\nerror(0.01) D1 D5\n"
)


def test_cli_deprecated_alias_names_keep_working_in_configuration(tmp_path):
    """Old names in only/ignore/severity_overrides select the merged check;
    the report shows the canonical name."""
    (tmp_path / "pyproject.toml").write_text(
        "[tool.emlint]\n"
        "only = ['hook_errors', 'temporal_span']\n"
        "ignore = ['temporal_span']\n"
        "[tool.emlint.context]\n"
        "round_axis = -1\n"
        "[tool.emlint.severity_overrides]\n"
        "hook_errors = 'info'\n"
    )
    dem_file = tmp_path / "span.dem"
    dem_file.write_text(_TIME_SPAN_DEM)
    result = _run_with_cwd(
        tmp_path,
        [
            "check",
            str(dem_file),
            "--format",
            "json",
            "--severity",
            "info",
            "--allow-severity-downgrade",
        ],
    )
    assert result.returncode == 0
    data = json.loads(result.stdout)
    (res,) = data["results"]
    assert res["name"] == "mechanism_time_span"
    assert res["severity"] == "info"
    assert "deprecated alias 'hook_errors' selected" in res["message"]
    assert "spatial distance" in res["counter_example"]
    assert data["applied_overrides"] == {"mechanism_time_span": "warning"}


def test_cli_ignoring_an_alias_keeps_the_other_class():
    result = _run(
        [
            "check",
            _TIME_SPAN_DEM,
            "--only",
            "mechanism_time_span",
            "--ignore",
            "hook_errors",
            "--context",
            "round_axis=-1",
        ]
    )
    assert result.returncode == 2
    assert "bulk temporal span 4" in result.stdout
    assert "deprecated alias 'hook_errors' ignored" in result.stdout


def test_cli_config_discovery_ignores_foreign_file_directory(tmp_path):
    """Linting a DEM in another directory must not silently adopt its pyproject.toml."""
    work_dir = tmp_path / "work"
    foreign_dir = tmp_path / "foreign"
    work_dir.mkdir()
    foreign_dir.mkdir()
    (foreign_dir / "pyproject.toml").write_text(
        "[tool.emlint]\nonly = ['detectability']\nformat = 'json'\n"
    )
    dem_file = foreign_dir / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run_with_cwd(work_dir, ["check", str(dem_file)])
    assert result.returncode == 0
    # Default output format is text, not the foreign directory's json setting.
    assert not result.stdout.lstrip().startswith("{")


def test_cli_warns_when_override_has_no_effect(tmp_path):
    """An override for a check that did not run must warn, not silently pass."""
    (tmp_path / "pyproject.toml").write_text(
        "[tool.emlint]\n"
        "only = ['detectability']\n"
        "[tool.emlint.severity_overrides]\n"
        "observable_coverage = 'warning'\n"
    )
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run_with_cwd(
        tmp_path, ["check", str(dem_file), "--allow-severity-downgrade"]
    )
    assert "had no effect" in result.stderr


def test_cli_rejects_checks_outside_profile(tmp_path, monkeypatch):
    """An explicit --only selection outside the profile must be rejected."""
    monkeypatch.setitem(
        PROFILES,
        "audit-narrow",
        Profile(
            name="audit-narrow",
            description="only detectability",
            enabled_checks=("detectability",),
        ),
    )
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run(
        [
            "check",
            str(dem_file),
            "--profile",
            "audit-narrow",
            "--only",
            "sensitivity",  # not in audit-narrow's enabled set
        ]
    )
    assert result.returncode != 0
    assert "outside profile" in result.stderr


def test_cli_context_boolean_parsing(tmp_path):
    """--context complete_syndrome=true must parse as a boolean and re-enable
    detectability on an unsupported role."""
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run(
        [
            "check",
            str(dem_file),
            "--format",
            "json",
            "--context",
            "circuit_role=state_preparation",
            "--context",
            "complete_syndrome=true",
        ]
    )
    data = json.loads(result.stdout)
    detectability = next(r for r in data["results"] if r["name"] == "detectability")
    assert detectability["status"] == "verdict"


def test_names_rejects_non_string_list():
    """_names must reject a list containing non-strings (catches the uncovered
    ValueError path)."""
    from emlint.cli import _names

    with pytest.raises(ValueError, match="check lists must be"):
        _names([1, 2])


def test_cli_rejects_non_string_only_list(tmp_path):
    """A [tool.emlint] only list containing non-strings must be rejected as an
    invalid project configuration (catches the uncovered config error path)."""
    (tmp_path / "pyproject.toml").write_text("[tool.emlint]\nonly = [1, 2]\n")
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run_with_cwd(tmp_path, ["check", str(dem_file)])
    assert result.returncode != 0
    assert "Invalid project configuration" in result.stderr


def test_cli_rejects_non_string_ignore_list(tmp_path):
    """A [tool.emlint] ignore list containing non-strings must be rejected."""
    (tmp_path / "pyproject.toml").write_text("[tool.emlint]\nignore = [1]\n")
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run_with_cwd(tmp_path, ["check", str(dem_file)])
    assert result.returncode != 0
    assert "Invalid project configuration" in result.stderr


def test_cli_context_round_axis_passes_and_rejects_invalid(tmp_path):
    """--context round_axis=0 supports (round, basis, check_idx) coordinates and rejects bad values."""
    dem_file = tmp_path / "qldpc_coords.dem"
    dem_file.write_text(
        "\n".join(
            [
                "detector(0, 0, 0) D0",
                "detector(1, 0, 1) D1",
                "detector(1, 0, 3) D2",
                "detector(2, 0, 1) D3",
                "detector(3, 0, 4) D4",
                "error(0.01) D1 D2 L0",
                "error(0.01) D1 D3",
                "error(0.01) D0 D1",
                "error(0.01) D3 D4",
            ]
        )
        + "\n"
    )
    # Without a declared round axis the merged check is skipped (exit-neutral).
    res_none = _run(["check", str(dem_file), "--only", "hook_errors,temporal_span"])
    assert res_none.returncode == 0
    assert "no round axis declared" in res_none.stdout
    res_def = _run(
        [
            "check",
            str(dem_file),
            "--only",
            "hook_errors,temporal_span",
            "--context",
            "round_axis=-1",
        ]
    )
    assert res_def.returncode == 2
    res_ax0 = _run(
        [
            "check",
            str(dem_file),
            "--only",
            "hook_errors,temporal_span",
            "--context",
            "round_axis=0",
        ]
    )
    assert res_ax0.returncode == 0
    res_bad = _run(
        [
            "check",
            str(dem_file),
            "--only",
            "temporal_span",
            "--context",
            "round_axis=abc",
        ]
    )
    assert res_bad.returncode == 3
    assert "round_axis must be an integer" in res_bad.stderr


# ---------------------------------------------------------------------------
# --circuit mode
# ---------------------------------------------------------------------------


def test_cli_circuit_passing_stim_file_composes_circuit_and_dem_checks(tmp_path):
    import stim

    stim_file = tmp_path / "clean.stim"
    circuit = stim.Circuit.generated(
        "surface_code:rotated_memory_z",
        distance=3,
        rounds=2,
        after_clifford_depolarization=0.01,
    )
    stim_file.write_text(str(circuit), encoding="utf-8")
    res = _run(
        [
            "check",
            "--circuit",
            str(stim_file),
            "--context",
            "complete_syndrome=true",
            "--format",
            "json",
        ]
    )
    assert res.returncode == 0
    data = json.loads(res.stdout)
    assert data["context"]["input_kind"] == "circuit"
    assert data["context"]["dem_buildable"] is True
    names = {r["name"] for r in data["results"]}
    assert "noiseless_detector_determinism" in names
    assert "detectability" in names


def test_cli_circuit_inconclusive_no_noise_returns_exit_2(tmp_path):
    stim_file = tmp_path / "noiseless.stim"
    stim_file.write_text(
        "M 0\nDETECTOR rec[-1]\nOBSERVABLE_INCLUDE(0) rec[-1]\n",
        encoding="utf-8",
    )
    res = _run(
        [
            "check",
            "--circuit",
            str(stim_file),
            "--context",
            "complete_syndrome=true",
            "--format",
            "json",
        ]
    )
    assert res.returncode == 2
    data = json.loads(res.stdout)
    assert data["has_inconclusive"] is True


def test_cli_circuit_unbuildable_dem_surfaces_error_and_skips_dem_checks(tmp_path):
    stim_file = tmp_path / "nondet.stim"
    stim_file.write_text("H 0\nM 0\nDETECTOR rec[-1]\n", encoding="utf-8")
    res = _run(
        [
            "check",
            "--circuit",
            str(stim_file),
            "--context",
            "complete_syndrome=true",
            "--format",
            "json",
        ]
    )
    assert res.returncode == 1
    data = json.loads(res.stdout)
    assert data["context"]["dem_buildable"] is False
    by_name = {r["name"]: r for r in data["results"]}
    assert by_name["circuit_dem_lowering"]["passed"] is False
    assert by_name["circuit_dem_lowering"]["severity"] == "error"
    assert by_name["noiseless_detector_determinism"]["passed"] is False
    assert by_name["detectability"]["status"] == "skipped"


def test_cli_circuit_only_and_invalid_input(tmp_path):
    import stim

    stim_file = tmp_path / "clean.stim"
    circuit = stim.Circuit.generated(
        "surface_code:rotated_memory_z",
        distance=3,
        rounds=2,
        after_clifford_depolarization=0.01,
    )
    stim_file.write_text(str(circuit), encoding="utf-8")
    res_only = _run(
        [
            "check",
            "--circuit",
            str(stim_file),
            "--only",
            "noiseless_detector_determinism,detectability",
            "--context",
            "complete_syndrome=true",
            "--format",
            "json",
        ]
    )
    assert res_only.returncode == 0
    names = [r["name"] for r in json.loads(res_only.stdout)["results"]]
    assert names == ["noiseless_detector_determinism", "detectability"]

    res_bad = _run(["check", "--circuit", "NOT_A_VALID_STIM_GATE 0"])
    assert res_bad.returncode == 3


# ---------------------------------------------------------------------------
# Multi-target CLI: several files, directories, globs, and stdin `-`
# ---------------------------------------------------------------------------

UNPARSEABLE_DEM = "this is not a DEM\n"

_DEM_BY_KIND = {
    "pass": PASSING_DEM,
    "warning": WARNING_DEM,
    "error": ERROR_DEM,
    "unlintable": UNPARSEABLE_DEM,
}
_CODE_BY_KIND = {"pass": 0, "warning": 2, "error": 1, "unlintable": 3}


def _write(tmp_path, name: str, text: str):
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _run_stdin(args: list[str], stdin_text: str, monkeypatch) -> _Result:
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin_text))
    return _run(args)


@pytest.mark.parametrize(
    "codes, expected",
    [
        ([], 0),
        ([0], 0),
        ([0, 2], 2),
        ([2, 0], 2),
        ([2, 1], 1),
        ([1, 2], 1),
        ([1, 3], 3),
        ([3, 0], 3),
        ([0, 2, 1, 3], 3),
        ([2, 2, 0], 2),
    ],
)
def test_aggregate_exit_code_precedence(codes, expected):
    from emlint.cli import aggregate_exit_code

    assert aggregate_exit_code(codes) == expected


@pytest.mark.parametrize(
    "kinds",
    [
        ("pass", "pass"),
        ("pass", "warning"),
        ("warning", "pass"),
        ("warning", "error"),
        ("error", "warning"),
        ("error", "unlintable"),
        ("unlintable", "error"),
        ("pass", "unlintable"),
        ("warning", "error", "pass"),
    ],
)
def test_multi_file_exit_code_follows_precedence(tmp_path, kinds):
    from emlint.cli import aggregate_exit_code

    paths = [
        _write(tmp_path, f"t{i}_{kind}.dem", _DEM_BY_KIND[kind])
        for i, kind in enumerate(kinds)
    ]
    result = _run(["check", *map(str, paths)])
    expected = aggregate_exit_code([_CODE_BY_KIND[k] for k in kinds])
    assert result.returncode == expected, result.stdout + result.stderr
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize("kind", ["pass", "warning", "error", "unlintable"])
def test_single_file_behavior_unchanged(tmp_path, kind):
    """One file argument keeps the single-target output shape and exit code."""
    path = _write(tmp_path, "one.dem", _DEM_BY_KIND[kind])
    result = _run(["check", str(path), "--format", "json"])
    assert result.returncode == _CODE_BY_KIND[kind]
    if kind == "unlintable":
        # JSON still gets the error entry a multi-target run records.
        data = json.loads(result.stdout)
        assert data["exit_code"] == 3 and data["source"] == str(path)
        assert "Unrecognized instruction" in data["error"]
        assert "unable to lint input" in result.stderr
        assert "No static checks were run." in result.stderr
    else:
        data = json.loads(result.stdout)
        assert "results" in data and "targets" not in data


def test_multi_file_text_output_has_headers_and_summary(tmp_path):
    a = _write(tmp_path, "a.dem", PASSING_DEM)
    b = _write(tmp_path, "b.dem", ERROR_DEM)
    result = _run(["check", str(a), str(b)])
    assert result.returncode == 1
    assert f"==> {a} <==" in result.stdout
    assert f"==> {b} <==" in result.stdout
    assert result.stdout.index(str(a)) < result.stdout.index(str(b))
    assert "2 target(s): 1 passed, 1 with errors" in result.stdout
    assert "exit code 1" in result.stdout


def test_multi_file_unlintable_target_does_not_abort_others(tmp_path):
    bad = _write(tmp_path, "bad.dem", UNPARSEABLE_DEM)
    good = _write(tmp_path, "good.dem", PASSING_DEM)
    result = _run(["check", str(bad), str(good), "--format", "json"])
    assert result.returncode == 3
    assert f"unable to lint input {bad}" in result.stderr
    data = json.loads(result.stdout)
    assert data["num_targets"] == 2
    assert data["exit_code"] == 3
    first, second = data["targets"]
    assert first["source"] == str(bad)
    assert first["exit_code"] == 3
    assert "Failed to parse DEM" in first["error"]
    assert "report" not in first
    assert second["source"] == str(good)
    assert second["exit_code"] == 0
    assert second["report"]["all_passed"] is True


def test_multi_file_missing_path_is_unlintable(tmp_path):
    good = _write(tmp_path, "good.dem", PASSING_DEM)
    result = _run(["check", str(good), str(tmp_path / "missing.dem")])
    assert result.returncode == 3
    assert "Traceback" not in result.stderr


def test_duplicate_file_arguments_are_linted_once(tmp_path):
    a = _write(tmp_path, "a.dem", PASSING_DEM)
    result = _run(["check", str(a), str(a), "--format", "json"])
    assert result.returncode == 0
    assert json.loads(result.stdout)["num_targets"] == 1


def test_directory_is_searched_recursively_in_sorted_order(tmp_path):
    _write(tmp_path, "b.dem", PASSING_DEM)
    _write(tmp_path, "a.dem", PASSING_DEM)
    _write(tmp_path, "nested/deeper/c.dem", WARNING_DEM)
    _write(tmp_path, "notes.txt", UNPARSEABLE_DEM)  # not a .dem: ignored
    _write(tmp_path, "circuit.stim", UNPARSEABLE_DEM)  # ignored in DEM mode
    result = _run(["check", str(tmp_path), "--format", "json"])
    assert result.returncode == 2
    data = json.loads(result.stdout)
    sources = [t["source"] for t in data["targets"]]
    assert sources == [
        str(tmp_path / "a.dem"),
        str(tmp_path / "b.dem"),
        str(tmp_path / "nested" / "deeper" / "c.dem"),
    ]


def test_directory_without_dem_files_is_unlintable(tmp_path):
    _write(tmp_path, "notes.txt", "irrelevant")
    result = _run(["check", str(tmp_path), "--format", "json"])
    assert result.returncode == 3
    assert "contains no *.dem files" in result.stderr
    data = json.loads(result.stdout)
    assert data["targets"][0]["exit_code"] == 3


def test_empty_subdirectory_does_not_mask_other_targets(tmp_path):
    (tmp_path / "empty").mkdir()
    good = _write(tmp_path, "good.dem", PASSING_DEM)
    result = _run(["check", str(good), str(tmp_path / "empty")])
    assert result.returncode == 3


def test_quoted_glob_pattern_is_expanded(tmp_path):
    _write(tmp_path, "x/one.dem", PASSING_DEM)
    _write(tmp_path, "y/z/two.dem", ERROR_DEM)
    _write(tmp_path, "y/three.txt", UNPARSEABLE_DEM)
    pattern = str(tmp_path / "**" / "*.dem")
    result = _run(["check", pattern, "--format", "json"])
    assert result.returncode == 1
    data = json.loads(result.stdout)
    assert sorted(t["source"] for t in data["targets"]) == [
        str(tmp_path / "x" / "one.dem"),
        str(tmp_path / "y" / "z" / "two.dem"),
    ]


def test_unmatched_glob_pattern_is_unlintable_not_silent(tmp_path):
    result = _run(["check", str(tmp_path / "*.dem")])
    assert result.returncode == 3
    assert "unable to lint input" in result.stderr


@pytest.mark.parametrize("kind", ["pass", "warning", "error", "unlintable"])
def test_stdin_dash_matches_file_behavior(tmp_path, monkeypatch, kind):
    path = _write(tmp_path, "one.dem", _DEM_BY_KIND[kind])
    from_file = _run(["check", str(path), "--format", "json"])
    from_stdin = _run_stdin(
        ["check", "-", "--format", "json"], _DEM_BY_KIND[kind], monkeypatch
    )
    assert from_stdin.returncode == from_file.returncode == _CODE_BY_KIND[kind]
    if kind == "unlintable":
        # The error entry names its source; only the label differs.
        assert from_stdin.stdout == from_file.stdout.replace(str(path), "<stdin>")
    else:
        assert from_stdin.stdout == from_file.stdout


def test_stdin_text_naming_a_file_is_not_read_as_a_path(tmp_path, monkeypatch):
    """`echo path.dem | emlint check -` parses the text, never opens the file."""
    path = _write(tmp_path, "good.dem", PASSING_DEM)
    result = _run_stdin(["check", "-"], str(path), monkeypatch)
    assert result.returncode == 3
    assert "Failed to parse DEM" in result.stderr


def test_stdin_combined_with_files(tmp_path, monkeypatch):
    good = _write(tmp_path, "good.dem", PASSING_DEM)
    result = _run_stdin(
        ["check", str(good), "-", "--format", "json"], ERROR_DEM, monkeypatch
    )
    assert result.returncode == 1
    data = json.loads(result.stdout)
    assert [t["source"] for t in data["targets"]] == [str(good), "<stdin>"]


def test_stdin_dash_given_twice_is_invalid(monkeypatch):
    result = _run_stdin(["check", "-", "-"], PASSING_DEM, monkeypatch)
    assert result.returncode == 3
    assert "at most once" in result.stderr


def test_multi_target_severity_error_hides_warnings_from_exit(tmp_path):
    a = _write(tmp_path, "a.dem", PASSING_DEM)
    w = _write(tmp_path, "w.dem", WARNING_DEM)
    assert _run(["check", str(a), str(w)]).returncode == 2
    assert _run(["check", str(a), str(w), "--severity", "error"]).returncode == 0


def test_multi_target_sarif_single_run_with_locations(tmp_path):
    good = _write(tmp_path, "good.dem", PASSING_DEM)
    bad = _write(tmp_path, "bad.dem", ERROR_DEM)
    broken = _write(tmp_path, "broken.dem", UNPARSEABLE_DEM)
    result = _run(["check", str(good), str(bad), str(broken), "--format", "sarif"])
    assert result.returncode == 3
    data = json.loads(result.stdout)
    assert data["version"] == "2.1.0"
    assert len(data["runs"]) == 1
    run = data["runs"][0]
    assert run["results"], "the error on bad.dem must be reported"
    for finding in run["results"]:
        uri = finding["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
        assert uri == bad.resolve().as_uri()
        assert finding["properties"]["source"] == str(bad)
    rule_ids = [rule["id"] for rule in run["tool"]["driver"]["rules"]]
    assert len(rule_ids) == len(set(rule_ids))
    invocation = run["invocations"][0]
    assert invocation["executionSuccessful"] is False
    assert invocation["exitCode"] == 3
    (notification,) = invocation["toolExecutionNotifications"]
    assert str(broken) in notification["message"]["text"]
    assert [t["exit_code"] for t in run["properties"]["targets"]] == [0, 1, 3]


def test_multi_target_relative_paths_use_relative_sarif_uris(tmp_path, monkeypatch):
    _write(tmp_path, "dems/bad.dem", ERROR_DEM)
    monkeypatch.chdir(tmp_path)
    result = _run(["check", "dems", "--format", "sarif"])
    assert result.returncode == 1
    run = json.loads(result.stdout)["runs"][0]
    uris = {
        f["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
        for f in run["results"]
    }
    assert uris == {"dems/bad.dem"}


def test_multi_target_override_no_effect_warning_names_target(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        "[tool.emlint]\n"
        "only = ['detectability']\n"
        "[tool.emlint.severity_overrides]\n"
        "observable_coverage = 'warning'\n"
    )
    a = _write(tmp_path, "a.dem", PASSING_DEM)
    b = _write(tmp_path, "b.dem", PASSING_DEM)
    result = _run_with_cwd(
        tmp_path, ["check", str(a), str(b), "--allow-severity-downgrade"]
    )
    assert result.returncode == 0, result.stderr
    assert f"had no effect on {a}" in result.stderr
    assert f"had no effect on {b}" in result.stderr


def test_multi_target_invalid_config_aborts_before_linting(tmp_path):
    a = _write(tmp_path, "a.dem", PASSING_DEM)
    b = _write(tmp_path, "b.dem", PASSING_DEM)
    result = _run(["check", str(a), str(b), "--only", "no_such_check"])
    assert result.returncode == 3
    assert result.stdout == ""


def test_circuit_mode_directory_lints_stim_files(tmp_path):
    import stim

    circuit = stim.Circuit.generated(
        "surface_code:rotated_memory_z",
        distance=3,
        rounds=2,
        after_clifford_depolarization=0.01,
    )
    _write(tmp_path, "a.stim", str(circuit))
    _write(tmp_path, "sub/b.stim", str(circuit))
    _write(tmp_path, "ignored.dem", UNPARSEABLE_DEM)
    result = _run(
        [
            "check",
            "--circuit",
            str(tmp_path),
            "--context",
            "complete_syndrome=true",
            "--format",
            "json",
        ]
    )
    assert result.returncode == 0, result.stdout + result.stderr
    data = json.loads(result.stdout)
    assert [t["source"] for t in data["targets"]] == [
        str(tmp_path / "a.stim"),
        str(tmp_path / "sub" / "b.stim"),
    ]
    for target in data["targets"]:
        assert target["report"]["context"]["input_kind"] == "circuit"


@pytest.mark.parametrize(
    "old_name",
    [
        "rec_target_validity",
        "detector_record_validity",
        "observable_record_validity",
        "nondeterministic_detector",
    ],
)
def test_cli_circuit_names_from_the_dev_prerelease_are_unknown(tmp_path, old_name):
    """Names from v0.2.6-dev were never released on PyPI and are not aliases."""
    stim_file = tmp_path / "bad.stim"
    stim_file.write_text("M 0\nDETECTOR rec[-2]\n", encoding="utf-8")
    for flag in ("--check", "--ignore"):
        res = _run(["check", "--circuit", str(stim_file), flag, old_name])
        assert res.returncode == 3
        assert "Unknown check" in res.stderr


# ---------------------------------------------------------------------------
# Aliases, overrides and context (red-team regressions)
# ---------------------------------------------------------------------------

_ALIAS_DEM = (
    "detector(0,0,0) D0\ndetector(0,0,1) D1\ndetector(0,0,2) D2\n"
    "detector(0,0,3) D3\ndetector(0,0,4) D4\n"
    "error(0.01) D1 D3\nerror(0.5) D2\nerror(0.01) D0 L0\n"
)


@pytest.mark.parametrize(
    "alias",
    [
        "hook_errors",
        "temporal_span",
        "gauge_detectors",
        "aggregate_noise_load",
        "linear_independence",
    ],
)
def test_ignoring_the_canonical_check_removes_a_selected_alias(tmp_path, alias):
    """--only <alias> --ignore <canonical> leaves zero checks, which is
    invalid configuration (exit 3), never an empty passing report."""
    from emlint.checks import canonical_check_name

    dem = tmp_path / "a.dem"
    dem.write_text(_ALIAS_DEM, encoding="utf-8")
    canonical = canonical_check_name(alias)
    res = _run(
        [
            "check",
            str(dem),
            "--only",
            alias,
            "--ignore",
            canonical,
            "--context",
            "round_axis=-1",
            "--format",
            "json",
        ]
    )
    assert res.returncode == 3
    assert res.stdout == ""
    assert "no checks selected" in res.stderr


def test_disabled_canonical_name_removes_alias_selection_in_the_api():
    """disabled_checks is symmetric for aliases and canonicals;
    the resulting empty selection is rejected, never an empty passing report."""
    import emlint

    fn = emlint.ALL_CHECKS["observable_independence"]
    for checks, disabled in (
        ({"linear_independence": fn}, ["observable_independence"]),
        ({"observable_independence": fn}, ["linear_independence"]),
        ({"observable_independence": fn}, ["observable_independence"]),
    ):
        with pytest.raises(ValueError, match="no checks selected"):
            emlint.check(
                "error(0.1) D0 L0\nerror(0.1) D0 L1",
                checks=checks,
                disabled_checks=disabled,
            )


def _override_project(tmp_path, table: str):
    (tmp_path / "pyproject.toml").write_text(
        "[tool.emlint.severity_overrides]\n" + table, encoding="utf-8"
    )
    (tmp_path / "a.dem").write_text(_ALIAS_DEM, encoding="utf-8")


@pytest.mark.parametrize(
    "table",
    [
        'hook_errors = "banana"\ntemporal_span = "info"\n',
        'hook_errors = "error"\ntemporal_span = "info"\n',
        'hook_errors = "info"\ntemporal_span = "info"\n',
        'mechanism_time_span = "info"\nhook_errors = "info"\n',
    ],
)
def test_colliding_or_invalid_alias_overrides_exit_3(tmp_path, table):
    """Every raw entry is validated before aliases are mapped, and two
    entries for one check are a configuration error (exit 3, not 0)."""
    _override_project(tmp_path, table)
    res = _run_with_cwd(
        tmp_path,
        [
            "check",
            "a.dem",
            "--only",
            "mechanism_time_span",
            "--context",
            "round_axis=-1",
            "--allow-severity-downgrade",
        ],
    )
    assert res.returncode == 3
    assert "invalid configuration" in res.stderr


def test_alias_override_discloses_its_whole_check_scope(tmp_path):
    """An alias override applies to the whole merged result; say so."""
    _override_project(tmp_path, 'hook_errors = "info"\n')
    res = _run_with_cwd(
        tmp_path,
        [
            "check",
            "a.dem",
            "--only",
            "mechanism_time_span",
            "--context",
            "round_axis=-1",
            "--allow-severity-downgrade",
        ],
    )
    assert res.returncode == 0
    assert "applies to the whole 'mechanism_time_span' result" in res.stderr


@pytest.mark.parametrize(
    "entry",
    [
        "expected_distance=0",
        "expected_distance=true",
        "expected_redundancy=-1",
        "unknown=foo",
    ],
)
@pytest.mark.parametrize(
    "circuit",
    ["H 0\nM 0\nDETECTOR rec[-1]\n", "M 0\nDETECTOR rec[-1]\nX_ERROR(0.1) 0\n"],
)
def test_circuit_mode_invalid_context_exits_3(tmp_path, entry, circuit):
    """No traceback and exit 1; an invalid context is exit 3 even when
    the circuit cannot be lowered to a DEM."""
    stim_file = tmp_path / "c.stim"
    stim_file.write_text(circuit, encoding="utf-8")
    res = _run(["check", "--circuit", str(stim_file), "--context", entry])
    assert res.returncode == 3
    assert "invalid context" in res.stderr
    assert "Traceback" not in res.stderr


def test_help_lists_expected_distance_and_redundancy():
    """The --context help names every declared-target key."""
    help_text = _build_parser().format_help()
    sub = _build_parser()._subparsers._group_actions[0].choices["check"]  # type: ignore[union-attr]
    text = help_text + sub.format_help()
    assert "expected_distance" in text
    assert "expected_redundancy" in text


_RECORD_CIRCUIT = (
    "M 0\nDETECTOR rec[-1]\nOBSERVABLE_INCLUDE(0) rec[-1]\nDETECTOR rec[-5]\n"
)


def test_circuit_override_applies_to_record_lookback(tmp_path):
    """record_lookback is deterministic, so an error override is allowed."""
    (tmp_path / "c.stim").write_text(_RECORD_CIRCUIT, encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[tool.emlint.severity_overrides]\nrecord_lookback = "error"\n',
        encoding="utf-8",
    )
    res = _run_with_cwd(
        tmp_path, ["check", "--circuit", "c.stim", "--only", "record_lookback"]
    )
    assert res.returncode == 1
    assert "had no effect" not in res.stderr
    assert "invalid configuration" not in res.stderr


def test_unlowerable_circuit_names_canonical_dem_checks(tmp_path):
    """Skipped DEM results use canonical names, once each."""
    stim_file = tmp_path / "nondet.stim"
    stim_file.write_text("H 0\nM 0\nDETECTOR rec[-1]\n", encoding="utf-8")
    res = _run(
        [
            "check",
            "--circuit",
            str(stim_file),
            "--only",
            "hook_errors,temporal_span,record_lookback",
            "--format",
            "json",
        ]
    )
    names = [r["name"] for r in json.loads(res.stdout)["results"]]
    assert "hook_errors" not in names and "temporal_span" not in names
    assert names.count("mechanism_time_span") == 1


@pytest.mark.parametrize(
    "entry",
    [
        "expected_distance=0",
        "expected_distance=x",
        "expected_redundancy=-1",
        "max_load=1.1",
        "max_load=true",
    ],
)
def test_dem_mode_invalid_declared_target_exits_3(tmp_path, entry):
    """The declared-target context keys are validated on the DEM path."""
    dem = tmp_path / "a.dem"
    dem.write_text(PASSING_DEM, encoding="utf-8")
    res = _run(["check", str(dem), "--context", entry])
    assert res.returncode == 3


def _small_mechanism_load_dem() -> str:
    return "".join(f"error(0.03) D0 D{i}\n" for i in range(1, 31))


def test_max_load_context_catches_seeded_small_mechanisms(tmp_path):
    dem = tmp_path / "small-load.dem"
    dem.write_text(_small_mechanism_load_dem(), encoding="utf-8")
    args = [
        "check",
        str(dem),
        "--check",
        "high_probability_mechanisms",
        "--format",
        "json",
    ]

    without_context = _run(args)
    with_context = _run([*args, "--context", "max_load=0.3"])

    assert without_context.returncode == 0
    assert with_context.returncode == 2
    (result,) = json.loads(with_context.stdout)["results"]
    assert result["passed"] is False
    assert "D0" in result["counter_example"]


def test_max_load_from_pyproject_overrides_alias_default(tmp_path):
    dem = tmp_path / "small-load.dem"
    dem.write_text(_small_mechanism_load_dem(), encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        "[tool.emlint.context]\nmax_load = 0.3\n", encoding="utf-8"
    )

    result = _run_with_cwd(
        tmp_path,
        ["check", str(dem), "--check", "aggregate_noise_load", "--format", "json"],
    )

    assert result.returncode == 2
    (check_result,) = json.loads(result.stdout)["results"]
    assert check_result["passed"] is False
    assert check_result["name"] == "high_probability_mechanisms"
    assert "D0" in check_result["counter_example"]


def test_max_load_is_safe_with_gauge_alias_and_disabling_load_alias(tmp_path):
    dem = tmp_path / "small-load.dem"
    dem.write_text(_small_mechanism_load_dem(), encoding="utf-8")
    selected = _run(
        [
            "check",
            str(dem),
            "--check",
            "gauge_detectors",
            "--context",
            "max_load=0.3",
            "--format",
            "json",
        ]
    )
    assert selected.returncode in (0, 2)
    assert (
        json.loads(selected.stdout)["results"][0]["name"]
        == "high_probability_mechanisms"
    )

    disabled_gauge = _run(
        [
            "check",
            str(dem),
            "--check",
            "high_probability_mechanisms",
            "--ignore",
            "gauge_detectors",
            "--context",
            "max_load=0.3",
            "--format",
            "json",
        ]
    )
    assert disabled_gauge.returncode in (0, 2)
    assert (
        json.loads(disabled_gauge.stdout)["results"][0]["name"]
        == "high_probability_mechanisms"
    )

    disabled = _run(
        [
            "check",
            str(dem),
            "--check",
            "high_probability_mechanisms",
            "--ignore",
            "aggregate_noise_load",
            "--context",
            "max_load=0.3",
            "--format",
            "json",
        ]
    )
    assert disabled.returncode == 0
    assert json.loads(disabled.stdout)["results"][0]["passed"]


def test_declared_distance_refutes_and_redundancy_gates(tmp_path):
    """expected_distance reaches distance (exit 1 on a weight-2 logical
    below 3); expected_redundancy reaches detector_redundancy."""
    dem = tmp_path / "a.dem"
    dem.write_text("error(0.1) D0 L0\nerror(0.1) D0\n", encoding="utf-8")
    res = _run(
        ["check", str(dem), "--check", "distance", "--context", "expected_distance=3"]
    )
    assert res.returncode == 1
    res = _run(
        [
            "check",
            str(dem),
            "--check",
            "detector_redundancy",
            "--context",
            "expected_redundancy=0",
            "--format",
            "json",
        ]
    )
    (result,) = json.loads(res.stdout)["results"]
    assert result["status"] == "verdict"


def test_memory_error_while_linting_is_exit_3(tmp_path, monkeypatch):
    # A short DEM can expand past memory (huge REPEAT count or detector
    # index). Exit 1 would read as an error finding; the input is unlintable.
    import emlint

    def out_of_memory(*_args, **_kwargs):
        raise MemoryError("std::bad_alloc")

    monkeypatch.setattr(emlint, "check", out_of_memory)
    result = _run(["check", str(_write(tmp_path, "a.dem", PASSING_DEM))])
    assert result.returncode == 3
    assert "too large to lint" in result.stderr


# ---------------------------------------------------------------------------
# v0.2.7: empty check selection, usage errors, and input robustness
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "selection",
    [
        ["--only", ""],
        ["--check", ""],
        ["--only", ","],
        ["--check", " , "],
        ["--ignore", ",".join(sorted(__import__("emlint").DEFAULT_CHECKS))],
        [
            "--profile",
            "graphlike",
            "--ignore",
            ",".join(PROFILES["graphlike"].enabled_checks),
        ],
    ],
)
def test_empty_check_selection_is_invalid_configuration(tmp_path, selection):
    """Zero selected checks exits 3, never an empty passing report."""
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run(["check", str(dem_file), *selection])
    assert result.returncode == 3
    assert result.stdout == ""
    assert "no checks selected" in result.stderr


@pytest.mark.parametrize("value", ["[]", '""', '" , "'])
def test_empty_project_only_is_invalid_configuration(tmp_path, value):
    (tmp_path / "pyproject.toml").write_text(f"[tool.emlint]\nonly = {value}\n")
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run_with_cwd(tmp_path, ["check", str(dem_file)])
    assert result.returncode == 3
    assert "no checks selected" in result.stderr


def test_empty_check_selection_in_circuit_and_codes_modes(tmp_path):
    stim_file = tmp_path / "c.stim"
    stim_file.write_text("R 0\nX_ERROR(0.1) 0\nM 0\nDETECTOR rec[-1]\n")
    circuit = _run(["check", "--circuit", str(stim_file), "--only", ""])
    assert circuit.returncode == 3 and "no checks selected" in circuit.stderr
    codes = _run(["check", "--codes", '{"stabilizers": ["ZZ"]}', "--only", ","])
    assert codes.returncode == 3 and "no checks selected" in codes.stderr


def test_circuit_only_selection_still_reports_dem_counts(tmp_path):
    """Selecting only circuit checks is a non-empty selection: it runs, and the
    derived DEM's counts are reported without an empty DEM battery."""
    stim_file = tmp_path / "c.stim"
    stim_file.write_text(
        "R 0\nX_ERROR(0.1) 0\nM 0\nDETECTOR rec[-1]\nOBSERVABLE_INCLUDE(0) rec[-1]\n"
    )
    result = _run(
        [
            "check",
            "--circuit",
            str(stim_file),
            "--only",
            "record_lookback",
            "--format",
            "json",
        ]
    )
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert [r["name"] for r in data["results"]] == ["record_lookback"]
    assert data["num_detectors"] == 1
    assert data["num_error_mechanisms"] == 1


@pytest.mark.parametrize(
    "argv",
    [
        ["check", "{dem}", "--context", "noequals"],
        ["check", "{dem}", "--format", "xml"],
        ["check", "{dem}", "--no-such-flag"],
        ["check"],
        ["check", "{dem}", "--check", "detectability", "--only", "sensitivity"],
        ["check", "{dem}", "--dem-option", "decompose_errors=true"],
        ["check", "{dem}", "--pairing-tolerance", "1e-9"],
        ["check", "{dem}", "--pairing-tolerance", "not-a-number"],
        ["relate", "{dem}"],
        ["relate", "{dem}", "{dem}", "--format", "xml"],
        ["relate", "{dem}", "{dem}", "--context", "noequals"],
        ["equiv", "{dem}"],
        ["equiv", "{dem}", "{dem}", "--require", "same"],
        ["equiv", "{dem}", "{dem}", "--tolerance", "-1"],
        ["equiv", "{dem}", "{dem}", "--map", "/no/such/map.json"],
        ["verify-witness", "{dem}"],
        ["verify-witness", "{dem}", "0", "--format", "sarif"],
        ["no-such-command"],
    ],
)
def test_usage_errors_exit_3(tmp_path, argv):
    """Every command-line usage error is invalid configuration (exit 3), not
    argparse's default 2 (which means warnings only / inconclusive)."""
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run([arg.replace("{dem}", str(dem_file)) for arg in argv])
    assert result.returncode == 3
    assert result.stdout == ""
    assert "error" in result.stderr


@pytest.mark.parametrize(
    "argv",
    [
        ["--help"],
        ["--version"],
        ["check", "--help"],
        ["relate", "--help"],
        ["equiv", "--help"],
    ],
)
def test_help_and_version_exit_0(argv):
    result = _run(argv)
    assert result.returncode == 0
    assert result.stdout


def test_empty_source_argument_exits_3(tmp_path):
    """Path("") is the current directory; an empty argument must not lint it."""
    (tmp_path / "ok.dem").write_text(PASSING_DEM)
    result = _run_with_cwd(tmp_path, ["check", ""])
    assert result.returncode == 3
    assert "empty source argument" in result.stderr
    assert result.stdout == ""


def test_api_empty_string_is_the_empty_dem(tmp_path, monkeypatch):
    import emlint

    monkeypatch.chdir(tmp_path)
    report = emlint.check("")
    assert report.is_vacuous
    assert report.num_detectors == 0 and report.num_error_mechanisms == 0


def test_api_empty_checks_raise_value_error():
    import emlint

    with pytest.raises(ValueError, match="no checks selected"):
        emlint.check(PASSING_DEM, checks={})


def test_empty_profile_flag_exits_3(tmp_path):
    dem_file = tmp_path / "ok.dem"
    dem_file.write_text(PASSING_DEM)
    result = _run(["check", str(dem_file), "--profile", ""])
    assert result.returncode == 3
    assert "Unknown profile ''" in result.stderr


def test_empty_expected_detector_ids_exits_3(tmp_path):
    """An empty value would declare no detectors and hide dead ones."""
    dem_file = tmp_path / "dead.dem"
    dem_file.write_text("error(0.1) D0 L0\ndetector D0\ndetector D1\n")
    result = _run(["check", str(dem_file), "--context", "expected_detector_ids="])
    assert result.returncode == 3
    assert "expected_detector_ids" in result.stderr


@pytest.mark.parametrize(("dem", "expected"), [(PASSING_DEM, 0), (ERROR_DEM, 1)])
def test_closed_stdout_keeps_report_exit_code(tmp_path, dem, expected):
    """A reader that closes the pipe early (``| head -c 10``) yields neither a
    traceback nor a different exit code."""
    import os
    import subprocess
    from pathlib import Path

    dem_file = tmp_path / "x.dem"
    dem_file.write_text(dem)
    read_end, write_end = os.pipe()
    os.close(read_end)  # every write to stdout now fails with EPIPE
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
    try:
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "emlint.cli",
                "check",
                str(dem_file),
                "--format",
                "json",
            ],
            stdout=write_end,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            check=False,
        )
    finally:
        os.close(write_end)
    assert proc.returncode == expected, proc.stderr
    assert "Traceback" not in proc.stderr
    assert "BrokenPipeError" not in proc.stderr


def test_glob_matching_only_a_dangling_symlink_is_unlintable(tmp_path):
    """A glob whose matches are all unreadable never resolves to zero targets.

    It used to report "0 target(s)" and exit 0: a vacuous pass.
    """
    (tmp_path / "gone.dem").symlink_to(tmp_path / "missing" / "gone.dem")
    result = _run(["check", str(tmp_path / "gon*")])
    assert result.returncode == 3
    assert "gone.dem" in result.stderr
    assert "matched 1 path(s) that cannot be read" in result.stderr


def test_glob_with_one_dangling_symlink_among_readable_matches_is_unlintable(
    tmp_path,
):
    """A dangling match beside a readable one is reported, not dropped."""
    (tmp_path / "ok.dem").write_text("error(0.1) D0 L0\n", encoding="utf-8")
    (tmp_path / "gone.dem").symlink_to(tmp_path / "missing" / "gone.dem")
    result = _run(["check", str(tmp_path / "*.dem")])
    assert result.returncode == 3, result.stdout + result.stderr
    assert "gone.dem" in result.stderr
    assert "matched 1 path(s) that cannot be read" in result.stderr


# A directory target drops nothing silently.


def _clean_dir(tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    (d / "a.dem").write_text("error(0.1) D0 L0\n", encoding="utf-8")
    return d


def test_directory_with_a_dangling_symlink_is_unlintable(tmp_path):
    d = _clean_dir(tmp_path)
    (d / "gone.dem").symlink_to(tmp_path / "nowhere.dem")
    result = _run(["check", str(d)])
    assert result.returncode == 3, result.stdout + result.stderr
    assert "has 1 path(s) that cannot be read" in result.stderr
    assert "gone.dem" in result.stderr


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs FIFOs")
def test_directory_with_a_fifo_is_unlintable(tmp_path):
    d = _clean_dir(tmp_path)
    os.mkfifo(d / "pipe.dem")
    result = _run(["check", str(d)])
    assert result.returncode == 3, result.stdout + result.stderr
    assert "pipe.dem" in result.stderr


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="root reads mode-000 directories",
)
def test_directory_with_an_unreadable_subdirectory_is_unlintable(tmp_path):
    d = _clean_dir(tmp_path)
    locked = d / "locked"
    locked.mkdir()
    (locked / "bad.dem").write_text("error(0.1) L0\n", encoding="utf-8")
    locked.chmod(0)
    try:
        result = _run(["check", str(d)])
    finally:
        locked.chmod(0o755)
    assert result.returncode == 3, result.stdout + result.stderr
    assert "locked" in result.stderr


def test_directory_follows_a_linked_subdirectory(tmp_path):
    # Path.rglob stopped following directory links in Python 3.13, so the
    # undetectable logical error below was skipped and the run exited 0.
    d = _clean_dir(tmp_path)
    real = tmp_path / "real"
    real.mkdir()
    (real / "bad.dem").write_text("error(0.1) L0\n", encoding="utf-8")
    (d / "sub").symlink_to(real, target_is_directory=True)
    result = _run(["check", str(d)])
    assert result.returncode == 1, result.stdout + result.stderr
    assert "2 target(s)" in result.stdout


def test_directory_link_loop_ends(tmp_path):
    d = _clean_dir(tmp_path)
    (d / "loop").symlink_to(d, target_is_directory=True)
    result = _run(["check", str(d)])
    assert result.returncode == 0, result.stdout + result.stderr


# ---------------------------------------------------------------------------
# Configuration validation and reporting gaps
# ---------------------------------------------------------------------------

_TWO_COMPONENT_DEM = "error(0.1) D0 L0\nerror(0.1) D1\n"


def test_unknown_tool_emlint_key_is_invalid_configuration(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[tool.emlint]\nseverty = "error"\n')
    dem = _write(tmp_path, "ok.dem", PASSING_DEM)
    result = _run_with_cwd(tmp_path, ["check", str(dem)])
    assert result.returncode == 3
    assert "invalid configuration" in result.stderr
    assert "severty" in result.stderr


@pytest.mark.parametrize("value", ["concatenatd", "true"])
def test_dem_assembly_outside_allowed_values_exits_3(tmp_path, value):
    dem = _write(tmp_path, "ok.dem", PASSING_DEM)
    result = _run(["check", str(dem), "--context", f"dem_assembly={value}"])
    assert result.returncode == 3
    assert "dem_assembly must be 'monolithic' or 'concatenated'" in result.stderr


def test_dem_assembly_typo_in_toml_exits_3(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[tool.emlint.context]\ndem_assembly = "concatenatd"\n'
    )
    dem = _write(tmp_path, "ok.dem", PASSING_DEM)
    result = _run_with_cwd(tmp_path, ["check", str(dem)])
    assert result.returncode == 3
    assert "dem_assembly" in result.stderr


def test_fault_provenance_is_validated_as_configuration(tmp_path):
    a = _write(tmp_path, "a.dem", PASSING_DEM)
    b = _write(tmp_path, "b.dem", PASSING_DEM)
    for sources in ([str(a)], [str(a), str(b)]):
        result = _run(["check", *sources, "--context", "fault_provenance=bogus"])
        assert result.returncode == 3
        assert "invalid configuration" in result.stderr
        assert "fault_provenance must be one of" in result.stderr
        assert "unable to lint input" not in result.stderr
        assert result.stdout == ""


def test_deprecated_profile_alias_prints_note(tmp_path):
    dem = _write(tmp_path, "ok.dem", PASSING_DEM)
    result = _run(["check", str(dem), "--profile", "graphlike-decoder"])
    assert result.returncode in (0, 2)
    assert "'graphlike-decoder' is a deprecated alias of 'graphlike'" in result.stderr
    plain = _run(["check", str(dem), "--profile", "graphlike"])
    assert "deprecated" not in plain.stderr


def test_strict_dem_keeps_connectivity_a_warning_unless_claimed(tmp_path):
    """strict-dem does not raise connectivity to error: a split graph exits 2 under
    the profile alone, and 1 once the run claims a single decoding graph."""
    dem = _write(tmp_path, "two.dem", _TWO_COMPONENT_DEM)
    plain = _run(["check", str(dem), "--profile", "strict-dem"])
    assert plain.returncode == 2, plain.stdout + plain.stderr
    claimed = _run(
        [
            "check",
            str(dem),
            "--profile",
            "strict-dem",
            "--context",
            "single_decoding_graph=true",
        ]
    )
    assert claimed.returncode == 1, claimed.stdout + claimed.stderr
    (tmp_path / "pyproject.toml").write_text(
        '[tool.emlint.severity_overrides]\nconnectivity = "warning"\n'
    )
    restated = _run_with_cwd(tmp_path, ["check", str(dem), "--profile", "strict-dem"])
    assert restated.returncode == 2
    assert "downgrading" not in restated.stderr


def test_override_at_base_severity_is_not_a_downgrade(tmp_path):
    """connectivity's base severity is warning: warning is no downgrade."""
    (tmp_path / "pyproject.toml").write_text(
        '[tool.emlint.severity_overrides]\nconnectivity = "warning"\n'
    )
    dem = _write(tmp_path, "two.dem", _TWO_COMPONENT_DEM)
    result = _run_with_cwd(tmp_path, ["check", str(dem)])
    assert result.returncode == 2, result.stderr
    assert "downgrading" not in result.stderr


def test_profile_restated_override_keeps_profile_record(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[tool.emlint.severity_overrides]\nconnectivity = "error"\n'
    )
    dem = _write(tmp_path, "two.dem", _TWO_COMPONENT_DEM)
    result = _run_with_cwd(tmp_path, ["check", str(dem), "--profile", "strict-dem"])
    assert result.returncode == 1
    assert "[override] connectivity: severity warning -> error" in result.stdout


def test_duplicate_override_entries_reported_before_downgrade(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        "[tool.emlint.severity_overrides]\n"
        'mechanism_time_span = "info"\ntemporal_span = "info"\n'
    )
    dem = _write(tmp_path, "ok.dem", PASSING_DEM)
    result = _run_with_cwd(tmp_path, ["check", str(dem)])
    assert result.returncode == 3
    assert "more than once" in result.stderr
    assert "downgrading" not in result.stderr


@pytest.mark.parametrize(
    "pair",
    [
        "input_kind=dem",
        "dem_buildable=false",
        "circuit_checks=none",
        "dem_options=allow_gauge_detectors=true",
    ],
)
@pytest.mark.parametrize("circuit_mode", [True, False])
def test_circuit_stamps_cannot_be_declared(tmp_path, pair, circuit_mode):
    """The run sets these itself; on a DEM run a declared value would claim a
    circuit run that never happened (red-team T2-F05)."""
    if circuit_mode:
        target = _write(tmp_path, "c.stim", "M 0\nDETECTOR rec[-1]\n")
        args = ["check", "--circuit", str(target)]
    else:
        target = _write(tmp_path, "ok.dem", PASSING_DEM)
        args = ["check", str(target)]
    result = _run([*args, "--context", pair])
    assert result.returncode == 3
    assert "set by emlint check --circuit" in result.stderr
    assert pair.split("=")[0] in result.stderr


def test_cli_context_values_are_stamped_typed(tmp_path):
    dem = _write(tmp_path, "ok.dem", PASSING_DEM)
    cli = _run(
        [
            "check",
            str(dem),
            "--format",
            "json",
            "--context",
            "round_axis=-1",
            "--context",
            "expected_detector_ids=0",
        ]
    )
    context = json.loads(cli.stdout)["context"]
    assert context["round_axis"] == -1
    assert context["expected_detector_ids"] == [0]
    (tmp_path / "pyproject.toml").write_text(
        "[tool.emlint.context]\nround_axis = -1\nexpected_detector_ids = [0]\n"
    )
    toml = _run_with_cwd(tmp_path, ["check", str(dem), "--format", "json"])
    assert json.loads(toml.stdout)["context"] == context


def test_single_target_sarif_unlintable_prints_notification(tmp_path):
    dem = _write(tmp_path, "bad.dem", "error(0.1) D0\nbogus 1\n")
    result = _run(["check", str(dem), "--format", "sarif"])
    assert result.returncode == 3
    run = json.loads(result.stdout)["runs"][0]
    (invocation,) = run["invocations"]
    assert invocation["exitCode"] == 3
    assert invocation["executionSuccessful"] is False
    assert invocation["toolExecutionNotifications"]


def test_single_target_sarif_records_invocation_and_rule_help(tmp_path):
    dem = _write(tmp_path, "two.dem", _TWO_COMPONENT_DEM)
    result = _run(["check", str(dem), "--format", "sarif"])
    run = json.loads(result.stdout)["runs"][0]
    (invocation,) = run["invocations"]
    assert invocation["exitCode"] == result.returncode == 2
    assert run["properties"]["exit_code"] == 2
    help_texts = [rule["help"]["text"] for rule in run["tool"]["driver"]["rules"]]
    assert "Decoding graph is fully connected." not in help_texts
    assert all("emlint check" in text for text in help_texts)


def test_single_decoding_graph_is_forwarded_to_connectivity(tmp_path):
    dem = _write(tmp_path, "two.dem", _TWO_COMPONENT_DEM)
    args = ["check", str(dem), "--check", "connectivity", "--format", "json"]
    declared = _run([*args, "--context", "single_decoding_graph=true"])
    assert declared.returncode == 1
    (result,) = json.loads(declared.stdout)["results"]
    assert result["severity"] == "error" and not result["passed"]
    # A declared false behaves as undeclared: a warning, never a skip.
    decomposed = _run([*args, "--context", "single_decoding_graph=false"])
    undeclared = _run(args)
    assert decomposed.returncode == undeclared.returncode == 2
    (result,) = json.loads(decomposed.stdout)["results"]
    assert result["status"] == "verdict" and result["severity"] == "warning"


def test_downgrade_of_single_decoding_graph_error_needs_opt_in(tmp_path):
    """single_decoding_graph=true makes connectivity an error, so lowering it
    to warning is a downgrade with or without a profile (red-team T2-F01)."""
    _write(tmp_path, "two.dem", _TWO_COMPONENT_DEM)
    (tmp_path / "pyproject.toml").write_text(
        "[tool.emlint]\nformat = 'json'\n"
        "[tool.emlint.context]\nsingle_decoding_graph = true\n"
        "[tool.emlint.severity_overrides]\nconnectivity = 'warning'\n"
    )
    args = ["check", "two.dem", "--check", "connectivity"]
    refused = _run_with_cwd(tmp_path, args)
    assert refused.returncode == 3
    assert "downgrading connectivity from error to warning" in refused.stderr
    allowed = _run_with_cwd(tmp_path, [*args, "--allow-severity-downgrade"])
    assert allowed.returncode == 2
    data = json.loads(allowed.stdout)
    assert data["applied_overrides"] == {"connectivity": "error"}
    # Without the declaration connectivity is a warning: no downgrade.
    (tmp_path / "pyproject.toml").write_text(
        "[tool.emlint]\nformat = 'json'\n"
        "[tool.emlint.severity_overrides]\nconnectivity = 'warning'\n"
    )
    assert _run_with_cwd(tmp_path, args).returncode == 2
