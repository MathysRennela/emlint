"""Public contract snapshot.

Pins the surface downstream users rely on: check names and their declared
severity/scope, deprecated check-name aliases, CLI flags, the ``0/1/2/3`` exit contract, JSON/SARIF report
shapes, the context schema keys, and the Python API. What this test pins is
stable; anything it does not pin (message text, experimental checks and
experimental imports) is not promised.

The snapshot holds names and shapes, never messages. A deliberate contract
change regenerates it in the same PR so the change shows up in review::

    EMLINT_UPDATE_CONTRACT=1 python -m pytest tests/test_public_contract.py

Pre-1.0 minors may still break: this test
makes breaks visible, it does not forbid them.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import inspect
import io
import json
import os
import sys
from pathlib import Path
from typing import Any, get_args, get_type_hints

import pytest

import emlint
from emlint.checks import CHECK_ALIASES, CHECK_SPECS
from emlint.circuits import CIRCUIT_RULE_IDS
from emlint.cli import _build_parser, main
from emlint.report import PropertyResult, Report, Severity

SNAPSHOT = Path(__file__).parent / "data" / "public_contract.json"
_HINTS = get_type_hints(PropertyResult)

# One DEM per exit code. Kept tiny and explicit; the test pins the code each
# produces, not the findings' wording.
_CLEAN = "error(0.1) D0 L0\nerror(0.1) D0 D1\nerror(0.1) D1\n"
_WARNING = "error(0.1) D0 L0\nerror(0.1) D0\n"  # duplicate signatures
_ERROR = "error(0.1) L0\n"  # undetectable logical flip
_UNPARSEABLE = "this is not a DEM\n"


def _run(args: list[str]) -> tuple[str, int]:
    out = io.StringIO()
    old_argv = sys.argv
    sys.argv = ["emlint", *args]
    code = 0
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            main()
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 0
    finally:
        sys.argv = old_argv
    return out.getvalue(), code


def _shape(value: Any) -> Any:
    """Type shape of a JSON value: dict keys recursively, list element shape."""
    if isinstance(value, dict):
        return {k: _shape(v) for k, v in sorted(value.items())}
    if isinstance(value, list):
        return [_shape(value[0])] if value else []
    return type(value).__name__


def _cli_flags() -> dict[str, dict[str, Any]]:
    parser = _build_parser()
    subparsers = next(
        a for a in parser._actions if isinstance(a, argparse._SubParsersAction)
    )
    out: dict[str, dict[str, Any]] = {}
    for command, sub in sorted(subparsers.choices.items()):
        flags: dict[str, Any] = {}
        for action in sub._actions:
            if isinstance(action, argparse._HelpAction):
                continue
            key = (
                max(action.option_strings, key=len)
                if action.option_strings
                else action.dest
            )
            flags[key] = {
                "aliases": sorted(action.option_strings),
                "nargs": action.nargs,
                "choices": sorted(action.choices) if action.choices else None,
                "takes_value": action.nargs != 0,
            }
        out[command] = dict(sorted(flags.items()))
    return out


def _exit_codes(tmp: Path) -> dict[str, int]:
    files = {}
    for name, text in [
        ("clean", _CLEAN),
        ("warning", _WARNING),
        ("error", _ERROR),
        ("unparseable", _UNPARSEABLE),
    ]:
        path = tmp / f"{name}.dem"
        path.write_text(text)
        files[name] = str(path)
    codes = {name: _run(["check", path])[1] for name, path in files.items()}
    codes["missing_file"] = _run(["check", str(tmp / "absent.dem")])[1]
    # Multi-target precedence 3 > 1 > 2 > 0.
    codes["multi:clean+warning"] = _run(["check", files["clean"], files["warning"]])[1]
    codes["multi:warning+error"] = _run(["check", files["warning"], files["error"]])[1]
    codes["multi:error+unparseable"] = _run(
        ["check", files["error"], files["unparseable"]]
    )[1]
    # Invalid configuration: an empty check selection and command-line usage
    # errors exit 3 (argparse's own default would be 2, a warnings-only code).
    codes["empty_selection"] = _run(["check", files["clean"], "--only", ""])[1]
    codes["usage:unknown_flag"] = _run(["check", files["clean"], "--no-such-flag"])[1]
    codes["usage:invalid_choice"] = _run(["check", files["clean"], "--format", "xml"])[
        1
    ]
    codes["usage:missing_source"] = _run(["check"])[1]
    codes["usage:relate_missing_circuit"] = _run(["relate", files["clean"]])[1]
    codes["help"] = _run(["check", "--help"])[1]
    return codes


def _report_shapes(tmp: Path) -> dict[str, Any]:
    single = tmp / "warning.dem"
    other = tmp / "clean.dem"
    single_json = json.loads(_run(["check", str(single), "--format", "json"])[0])
    multi_json = json.loads(
        _run(["check", str(single), str(other), "--format", "json"])[0]
    )
    sarif = json.loads(_run(["check", str(single), "--format", "sarif"])[0])
    run = sarif["runs"][0]
    failing = next(r for r in single_json["results"] if not r["passed"])
    return {
        "json_top_level": _shape(
            {k: v for k, v in single_json.items() if k != "results"}
        ),
        "json_result": _shape(failing),
        "json_multi_top_level": sorted(multi_json),
        "json_multi_target": sorted(multi_json["targets"][0]),
        "sarif_top_level": sorted(sarif),
        "sarif_run": sorted(run),
        "sarif_driver": sorted(run["tool"]["driver"]),
        "sarif_result": sorted(run["results"][0]),
        "sarif_run_properties": sorted(run.get("properties", {})),
    }


def current_contract(tmp: Path) -> dict[str, Any]:
    for name, text in [("warning", _WARNING), ("clean", _CLEAN)]:
        (tmp / f"{name}.dem").write_text(text)
    return {
        "checks": {
            name: {
                "severity": spec.severity,
                "scope": spec.scope,
                "default": name in emlint.DEFAULT_CHECKS,
                "deterministic": spec.deterministic,
            }
            for name, spec in sorted(CHECK_SPECS.items())
        },
        "all_checks": sorted(emlint.ALL_CHECKS),
        "circuit_rule_ids": dict(CIRCUIT_RULE_IDS),
        # Deprecated names that still select a check.
        "check_aliases": {
            name: {"canonical": alias.canonical, "subset": alias.subset}
            for name, alias in sorted(CHECK_ALIASES.items())
        },
        "result_statuses": sorted(get_args(_HINTS["status"])),
        "severities": sorted(get_args(Severity)),
        "property_result_fields": [f.name for f in dataclasses.fields(PropertyResult)],
        "report_fields": sorted(f.name for f in dataclasses.fields(Report)),
        "report_properties": sorted(
            n for n in dir(Report) if isinstance(getattr(Report, n), property)
        ),
        "python_api": {
            "__all__": sorted(emlint.__all__),
            "check_signature": str(inspect.signature(emlint.check)),
        },
        "context": {
            "schema_version": emlint.CONTEXT_SCHEMA_VERSION,
            "known_keys": sorted(emlint.KNOWN_CONTEXT_KEYS),
        },
        "cli_flags": _cli_flags(),
        "exit_codes": _exit_codes(tmp),
        "report_shapes": _report_shapes(tmp),
    }


def test_public_contract_matches_snapshot(tmp_path: Path) -> None:
    current = current_contract(tmp_path)
    if os.environ.get("EMLINT_UPDATE_CONTRACT") == "1":
        SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
        SNAPSHOT.write_text(json.dumps(current, indent=2, sort_keys=True) + "\n")
        pytest.skip("snapshot regenerated; commit tests/data/public_contract.json")
    assert SNAPSHOT.exists(), (
        "missing contract snapshot; generate it with "
        "EMLINT_UPDATE_CONTRACT=1 python -m pytest tests/test_public_contract.py"
    )
    expected = json.loads(SNAPSHOT.read_text())
    assert current == expected, (
        "The public contract changed. If this is intended, regenerate the "
        "snapshot with EMLINT_UPDATE_CONTRACT=1 python -m pytest "
        "tests/test_public_contract.py and note the change in CHANGELOG.md."
    )


def test_exit_code_contract_is_the_documented_one(tmp_path: Path) -> None:
    """The documented ``0/1/2/3`` meanings, independent of the snapshot."""
    codes = _exit_codes(tmp_path)
    assert codes["clean"] == 0
    assert codes["error"] == 1
    assert codes["warning"] == 2
    assert codes["unparseable"] == 3
    assert codes["missing_file"] == 3
    assert codes["multi:clean+warning"] == 2
    assert codes["multi:warning+error"] == 1
    assert codes["multi:error+unparseable"] == 3
    assert codes["empty_selection"] == 3
    assert codes["usage:unknown_flag"] == 3
    assert codes["usage:invalid_choice"] == 3
    assert codes["usage:missing_source"] == 3
    assert codes["usage:relate_missing_circuit"] == 3
    assert codes["help"] == 0
