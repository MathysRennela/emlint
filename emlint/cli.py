"""Command-line interface for emlint."""

from __future__ import annotations

import argparse
import importlib.metadata
import sys

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - Python 3.10 compatibility
    import tomli as tomllib  # ty: ignore[import-not-found]

from pathlib import Path
from typing import Any

import emlint
from emlint.checks import ALL_CHECKS, DEFAULT_CHECKS
from emlint.profiles import ContextValue
from emlint.report import format_json, format_sarif, format_text


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="emlint",
        description="Static analysis for Detector Error Models.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {importlib.metadata.version('emlint')}",
    )
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    check_cmd = sub.add_parser("check", help="Run checks against a DEM file or string.")
    check_cmd.add_argument(
        "source",
        help="Path to a .dem file (or .stim file with --circuit), or raw text.",
    )
    check_cmd.add_argument(
        "--circuit",
        action="store_true",
        default=False,
        help="Treat the input as a Stim circuit (.stim file or raw circuit text), "
        "run circuit checks, and compose with DEM checks on its derived DEM.",
    )
    check_cmd.add_argument(
        "--format",
        choices=["text", "json", "sarif"],
        default=None,
        help="Output format (default: text, or project setting).",
    )
    check_cmd.add_argument(
        "--check",
        metavar="NAMES",
        help=(
            "Comma-separated list of check names to run (legacy alias for --only). "
            f"Available: {', '.join(ALL_CHECKS)}."
        ),
    )
    check_cmd.add_argument(
        "--only",
        metavar="NAMES",
        help="Comma-separated list of checks to run (default: all).",
    )
    check_cmd.add_argument(
        "--ignore",
        metavar="NAMES",
        help="Comma-separated list of checks to exclude.",
    )
    check_cmd.add_argument(
        "--severity",
        choices=["error", "warning", "info"],
        default=None,
        help="Minimum severity to report (default: warning, or project setting). "
        "Use 'error' to suppress warnings/info, or 'info' to include informational findings.",
    )
    check_cmd.add_argument(
        "--allow-severity-downgrade",
        action="store_true",
        default=False,
        help="Permit severity_overrides that downgrade deterministic checks to "
        "warning (changes exit codes 1 -> 2). Off by default.",
    )
    check_cmd.add_argument(
        "--profile",
        metavar="NAME",
        default=None,
        help="Select a named profile (default: none, or project setting). "
        "Profiles restrict the battery and demand context; they never alter "
        "the 0/1/2 exit-code contract.",
    )
    check_cmd.add_argument(
        "--context",
        metavar="KEY=VALUE",
        action="append",
        default=None,
        help="Applicability metadata, e.g. --context circuit_role=memory, "
        "--context expected_detector_ids=0,2,5, or --context round_axis=0 "
        "(for producers that place rounds on axis 0, such as qLDPC). "
        "Fault-location provenance: --context fault_provenance=elementary "
        "(or transformed) and --context transformation_note=... . "
        "Circuit-conversion provenance: --context circuit_generation_path=..., "
        "--context circuit_converter=..., and "
        "--context circuit_converter_version=... . "
        "Declared rate set: --context allowed_rates=0.001,0.002 . "
        "Repeatable. Checks whose required context is missing are reported "
        "as skipped, never silently omitted.",
    )
    return parser


def _config_path(source: str) -> Path | None:
    """Find the nearest project pyproject.toml walking upward from cwd.

    Walking from ``Path.cwd()`` rather than ``Path(source).parent`` prevents
    linting a DEM in a foreign checkout or external directory from silently
    inheriting that unrelated project's ``[tool.emlint]`` settings.
    """
    _ = source
    start = Path.cwd()
    for directory in (start, *start.parents):
        path = directory / "pyproject.toml"
        if path.is_file():
            return path
    return None


def _project_settings(source: str) -> dict[str, Any]:
    path = _config_path(source)
    if path is None:
        return {}
    with path.open("rb") as handle:
        document = tomllib.load(handle)
    tool = document.get("tool", {})
    if not isinstance(tool, dict):
        raise TypeError("[tool] must be a TOML table")
    settings = tool.get("emlint", {})
    if not isinstance(settings, dict):
        raise TypeError("[tool.emlint] must be a TOML table")
    return settings


def _invalid_config(message: str) -> None:
    """Report an invalid configuration and exit with the documented code 3."""
    print(f"emlint: invalid configuration: {message}", file=sys.stderr)
    sys.exit(3)


def _names(value: str | list[str] | None) -> list[str] | None:
    if value is None:
        return None
    if isinstance(value, str):
        return [name.strip() for name in value.split(",") if name.strip()]
    if isinstance(value, list) and all(isinstance(name, str) for name in value):
        return [name.strip() for name in value if name.strip()]
    raise ValueError("check lists must be comma-separated strings or TOML arrays")


def _parse_context_args(pairs: list[str] | None) -> dict[str, ContextValue]:
    from emlint.profiles import parse_context_value

    context: dict[str, ContextValue] = {}
    if not pairs:
        return context
    for pair in pairs:
        key, sep, raw = pair.partition("=")
        if not sep or not key:
            raise ValueError(f"invalid --context entry {pair!r}; expected KEY=VALUE")
        context[key] = parse_context_value(raw)
    return context


def _report_with_severities(report: "emlint.Report", severities: set[str]):
    """Rebuild ``report`` showing only verdict findings at ``severities``.

    Non-verdict results (skipped/inconclusive) are always kept: they are
    exit-neutral disclosures, not severity-filterable findings. Statistics,
    overrides, profile, and context are carried over unchanged.
    """
    from emlint.report import Report

    return Report(
        results=[
            r
            for r in report.results
            if r.severity in severities or r.status != "verdict"
        ],
        num_detectors=report.num_detectors,
        num_observables=report.num_observables,
        num_error_mechanisms=report.num_error_mechanisms,
        disabled_checks=report.disabled_checks,
        applied_overrides=report.applied_overrides,
        unknown_instructions=report.unknown_instructions,
        profile=report.profile,
        context=report.context,
    )


def _run_circuit_check(
    source_arg: str,
    *,
    selected: list[str] | None,
    ignored: list[str],
    profile_obj: Any,
    profile_name: str | None,
    run_context: dict[str, ContextValue],
    allow_severity_downgrade: bool,
) -> tuple["emlint.Report", dict[str, Any]]:
    """Run circuit checks and (when lowerable) DEM checks for ``--circuit``."""
    from emlint.circuits import (
        CIRCUIT_CHECKS,
        EXPERIMENTAL_CIRCUIT_CHECKS,
        from_circuit,
    )
    from emlint.report import PropertyResult, Report

    available_checks = {**ALL_CHECKS, **EXPERIMENTAL_CIRCUIT_CHECKS}
    if selected is not None:
        names = [name for name in selected if name not in ignored]
        unknown = [name for name in names + ignored if name not in available_checks]
        if unknown:
            _invalid_config(
                f"Unknown check(s): {', '.join(dict.fromkeys(unknown))}. "
                f"Available: {', '.join(available_checks)}."
            )
        circuit_names = [name for name in names if name in EXPERIMENTAL_CIRCUIT_CHECKS]
        dem_names = [name for name in names if name in ALL_CHECKS]
    else:
        unknown = [name for name in ignored if name not in available_checks]
        if unknown:
            _invalid_config(
                f"Unknown check(s): {', '.join(dict.fromkeys(unknown))}. "
                f"Available: {', '.join(available_checks)}."
            )
        circuit_names = [name for name in CIRCUIT_CHECKS if name not in ignored]
        if profile_obj is not None:
            dem_names = [
                name
                for name in ALL_CHECKS
                if name in profile_obj.enabled_checks and name not in ignored
            ]
        else:
            dem_names = [name for name in DEFAULT_CHECKS if name not in ignored]

    dem_checks = {name: ALL_CHECKS[name] for name in dem_names}
    if profile_obj is not None:
        outside = sorted(set(dem_checks) - set(profile_obj.enabled_checks))
        if outside and set(dem_checks) != set(ALL_CHECKS):
            _invalid_config(
                f"check(s) {', '.join(outside)} are outside profile "
                f"{profile_name!r}; drop the profile or the explicit check "
                "selection."
            )

    candidate = Path(source_arg)
    try:
        raw_circuit = (
            candidate.read_text(encoding="utf-8") if candidate.is_file() else source_arg
        )
        context = from_circuit(raw_circuit)
    except (OSError, ValueError) as exc:
        print(f"emlint: unable to lint input: {exc}", file=sys.stderr)
        print("No static checks were run.", file=sys.stderr)
        sys.exit(3)

    circuit_results = [
        EXPERIMENTAL_CIRCUIT_CHECKS[name](context) for name in circuit_names
    ]

    provenance_context: dict[str, Any] = dict(run_context)
    provenance_context.setdefault("input_kind", "circuit")
    provenance_context.setdefault(
        "circuit_checks", ",".join(circuit_names) if circuit_names else "none"
    )
    provenance_context.setdefault("dem_buildable", context.dem is not None)

    if context.dem is None:
        circuit_results.append(
            PropertyResult(
                name="circuit_dem_lowering",
                passed=False,
                severity="error",
                message=f"Circuit cannot be lowered to a DEM: {context.dem_error}",
                counter_example=context.dem_error,
                counter_example_data={"dem_error": context.dem_error},
            )
        )
        for name in dem_names:
            circuit_results.append(
                PropertyResult(
                    name=name,
                    passed=False,
                    severity="warning",
                    status="skipped",
                    message="Skipped: circuit could not be lowered to a DEM.",
                )
            )
        report = Report(
            results=circuit_results,
            num_detectors=0,
            num_observables=0,
            num_error_mechanisms=0,
            disabled_checks=ignored,
            profile=profile_name,
            context=provenance_context,
        )
        return report, available_checks

    dem_report = emlint.check(
        context.dem,
        checks=dem_checks,
        context=provenance_context,
        profile=profile_name,
        disabled_checks=ignored,
        allow_severity_downgrade=allow_severity_downgrade,
    )
    report = Report(
        results=[*circuit_results, *dem_report.results],
        num_detectors=dem_report.num_detectors,
        num_observables=dem_report.num_observables,
        num_error_mechanisms=dem_report.num_error_mechanisms,
        disabled_checks=dem_report.disabled_checks,
        applied_overrides=dem_report.applied_overrides,
        unknown_instructions=dem_report.unknown_instructions,
        profile=dem_report.profile,
        context=dem_report.context,
    )
    return report, available_checks


def main() -> None:
    parser = _build_parser()
    args = parser.parse_args()

    if args.command is None:
        parser.print_help()
        sys.exit(0)

    try:
        settings = _project_settings(args.source)
    except (OSError, tomllib.TOMLDecodeError, TypeError, ValueError) as exc:
        _invalid_config(f"Invalid project configuration: {exc}")

    try:
        configured_only = _names(settings.get("only"))
        configured_ignore = _names(settings.get("ignore")) or []
    except ValueError as exc:
        _invalid_config(f"Invalid project configuration: {exc}")

    configured_context = settings.get("context", {})
    if not isinstance(configured_context, dict):
        _invalid_config("[tool.emlint] context must be a TOML table")

    configured_overrides = settings.get("severity_overrides", {})
    if not isinstance(configured_overrides, dict):
        _invalid_config(
            "[tool.emlint] severity_overrides must be a table of "
            "check-name = severity"
        )

    try:
        run_context = dict(configured_context)
        run_context.update(_parse_context_args(args.context))
    except ValueError as exc:
        parser.error(f"Invalid --context: {exc}")

    profile_name = args.profile or settings.get("profile")
    profile_obj = None
    if profile_name is not None:
        from emlint.profiles import PROFILES

        if not isinstance(profile_name, str):
            _invalid_config(f"Unknown profile {profile_name!r}")
        if profile_name not in PROFILES:
            _invalid_config(
                f"Unknown profile {profile_name!r}. Available: {', '.join(PROFILES)}."
            )
        profile_obj = PROFILES[profile_name]

    if args.check and args.only:
        parser.error("--check and --only cannot be used together")
    selected = (
        _names(args.only or args.check)
        if (args.only or args.check)
        else configured_only
    )
    ignored = (
        _names(args.ignore) if args.ignore is not None else configured_ignore
    ) or []

    output_format = args.format or settings.get("format", "text")
    severity = args.severity or settings.get("severity", "warning")
    if not isinstance(output_format, str):
        _invalid_config("format must be one of: text, json, sarif")
    if not isinstance(severity, str):
        _invalid_config("severity must be one of: error, warning, info")
    if output_format not in {"text", "json", "sarif"}:
        _invalid_config("format must be one of: text, json, sarif")
    if severity not in {"error", "warning", "info"}:
        _invalid_config("severity must be one of: error, warning, info")

    if args.circuit:
        report, valid_override_checks = _run_circuit_check(
            args.source,
            selected=selected,
            ignored=ignored,
            profile_obj=profile_obj,
            profile_name=profile_name,
            run_context=run_context,
            allow_severity_downgrade=args.allow_severity_downgrade,
        )
    else:
        if selected is not None:
            names = list(selected)
        elif profile_obj is not None:
            names = [name for name in ALL_CHECKS if name in profile_obj.enabled_checks]
        else:
            names = list(DEFAULT_CHECKS)
        names = [name for name in names if name not in ignored]
        unknown = [name for name in names + ignored if name not in ALL_CHECKS]
        if unknown:
            _invalid_config(
                f"Unknown check(s): {', '.join(dict.fromkeys(unknown))}. "
                f"Available: {', '.join(ALL_CHECKS)}."
            )
        checks = {name: ALL_CHECKS[name] for name in names}
        valid_override_checks = ALL_CHECKS

        if profile_obj is not None:
            outside = sorted(set(checks) - set(profile_obj.enabled_checks))
            if outside and set(checks) != set(ALL_CHECKS):
                _invalid_config(
                    f"check(s) {', '.join(outside)} are outside profile "
                    f"{profile_name!r}; drop the profile or the explicit check "
                    "selection."
                )

        # Resolve an existing regular file explicitly. Non-files are passed through
        # so emlint.check() can parse raw DEM text and report input failures.
        candidate = Path(args.source)
        source = candidate if candidate.is_file() else args.source

        try:
            report = emlint.check(
                source,
                checks=checks,
                context=run_context,
                profile=profile_name,
                disabled_checks=ignored,
                allow_severity_downgrade=args.allow_severity_downgrade,
            )
        except (OSError, ValueError) as exc:
            print(f"emlint: unable to lint input: {exc}", file=sys.stderr)
            print("No static checks were run.", file=sys.stderr)
            sys.exit(3)

    # Apply per-check severity overrides after the checks ran.
    applied_overrides: dict[str, str] = {}
    if configured_overrides:
        from emlint.profiles import validate_severity_override

        by_name = {r.name: r for r in report.results}
        for name, target in configured_overrides.items():
            if not isinstance(name, str):
                _invalid_config(f"Unknown check {name!r} in severity_overrides.")
            if not isinstance(target, str):
                _invalid_config(
                    f"Invalid override severity {target!r} for {name}; "
                    "expected 'error', 'warning', or 'info'."
                )
            if name not in valid_override_checks:
                _invalid_config(
                    f"Unknown check {name!r} in severity_overrides. "
                    f"Available: {', '.join(valid_override_checks)}."
                )
            if target not in {"error", "warning", "info"}:
                _invalid_config(
                    f"Invalid override severity {target!r} for {name}; "
                    "expected 'error', 'warning', or 'info'."
                )
            try:
                validate_severity_override(
                    name, target, allow_downgrade=args.allow_severity_downgrade
                )
            except ValueError as exc:
                _invalid_config(str(exc))
            result = by_name.get(name)
            if result is None or result.status != "verdict":
                # A no-op override (check disabled via only/ignore, skipped by
                # profile, or without a verdict) must not be silent.
                print(
                    f"emlint: warning: severity override for {name!r} had no "
                    "effect (check not run or no verdict emitted)",
                    file=sys.stderr,
                )
                continue
            applied_overrides.setdefault(
                name, report.applied_overrides.get(name, result.severity)
            )
            result.severity = target  # type: ignore[assignment]
    if applied_overrides:
        # Merge, don't replace: profile-applied overrides recorded by
        # emlint.check() must stay visible alongside config overrides.
        merged = dict(report.applied_overrides)
        merged.update(applied_overrides)
        report.applied_overrides = merged

    # Apply severity filter to the displayed output only. With --severity error,
    # warning-severity findings are hidden from output and do not contribute to
    # the exit code (exit 2 is reserved for runs that actually report warnings);
    # error-severity failures are never silently dropped. The exit code is
    # computed from the unfiltered report below.
    if severity == "error":
        display_report = _report_with_severities(report, {"error"})
    elif severity == "warning":
        display_report = _report_with_severities(report, {"error", "warning"})
    else:
        display_report = report

    formatter = {
        "text": format_text,
        "json": format_json,
        "sarif": format_sarif,
    }[output_format]
    print(formatter(display_report))

    if report.has_errors():
        sys.exit(1)
    elif report.has_inconclusive() or (
        severity != "error" and report.has_warning_verdicts()
    ):
        sys.exit(2)
    else:
        sys.exit(0)


if __name__ == "__main__":
    main()
