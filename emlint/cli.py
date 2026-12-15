"""Command-line interface for emlint."""

from __future__ import annotations

import argparse
import glob
import importlib.metadata
import json
import math
import os
import sys
from dataclasses import dataclass
from collections.abc import Mapping
from typing import NoReturn

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - Python 3.10 compatibility
    import tomli as tomllib  # ty: ignore[import-not-found]

from pathlib import Path
from typing import Any

import emlint
from emlint.checks import (
    CHECK_SPECS,
    ALL_CHECKS,
    CHECK_ALIASES,
    DEFAULT_CHECKS,
    canonical_check_name,
)
from emlint.equiv.ladder import LEVELS
from emlint.profiles import ContextValue
from emlint.report import Severity, format_json, format_sarif, format_text


class _ArgumentParser(argparse.ArgumentParser):
    """``argparse`` parser whose usage errors exit with code 3.

    A command-line usage error (unknown flag, invalid choice, missing argument,
    malformed or conflicting options) is invalid configuration under the
    stable exit-code contract, so it exits ``3`` rather than argparse's default
    ``2``, which means "warnings only / inconclusive". Subparsers inherit this
    class. ``--help`` and ``--version`` still exit ``0``.
    """

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(3, f"{self.prog}: error: {message}\n")


def _build_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(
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
        "sources",
        nargs="+",
        metavar="SOURCE",
        help="One or more inputs: a .dem file (or .stim file with --circuit), "
        "a directory (searched recursively for *.dem, *.stim with "
        "--circuit, or *.json, *.yaml and *.yml with --codes), a glob "
        "pattern (quoted, e.g. 'dems/**/*.dem'), '-' for standard input, or "
        "raw text. With several targets the exit code is "
        "the most severe per-target code under the precedence 3 > 1 > 2 > 0.",
    )
    check_cmd.add_argument(
        "--circuit",
        action="store_true",
        default=False,
        help="Treat the input as a Stim circuit (.stim file or raw circuit text), "
        "run circuit checks, and compose with DEM checks on its derived DEM.",
    )
    check_cmd.add_argument(
        "--circuit-contracts",
        metavar="FILE",
        default=None,
        help="With --circuit: a TOML or JSON file (by extension; other "
        "extensions are read as TOML) declaring what the circuit is meant to "
        "do, for the intent circuit checks: [noise_model_intent] "
        "expected_noise, [fault_propagation_weight] gadget_contract, "
        "[logical_action] declared_action and stabilizers. Each check named "
        "in the file must be selected (--check or a profile). An invalid "
        "declaration exits 3.",
    )
    check_cmd.add_argument(
        "--codes",
        action="store_true",
        default=False,
        help="Treat the input as a static stabilizer code specification "
        "(.json, .yaml/.yml, or raw JSON) and run code-layer checks.",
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
        action="append",
        help=(
            "Comma-separated list of check names to run (legacy alias for --only; "
            "may be repeated). "
            f"Available: {', '.join(ALL_CHECKS)}."
        ),
    )
    check_cmd.add_argument(
        "--only",
        metavar="NAMES",
        action="append",
        help="Comma-separated list of checks to run (default: all); may be repeated.",
    )
    check_cmd.add_argument(
        "--ignore",
        metavar="NAMES",
        action="append",
        help="Comma-separated list of checks to exclude; may be repeated.",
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
        "Declared code distance (refutation target of the opt-in distance "
        "check): --context expected_distance=5 . Declared detector redundancy "
        "(gate of detector_redundancy): --context expected_redundancy=0 . "
        "Declared detector-noise XOR-fold bound: --context max_load=0.3 . "
        "Repeatable. Checks whose required context is missing are reported "
        "as skipped, never silently omitted.",
    )
    check_cmd.add_argument(
        "--localize",
        metavar="CIRCUIT",
        default=None,
        help="Exit-neutral diagnostic: localize each flagged mechanism to the "
        "instruction(s) of this Stim circuit (.stim file). A location is "
        "reported only after the DEM re-derived from CIRCUIT under the "
        "declared --dem-option values is textually identical to the linted "
        "DEM; otherwise every entry is 'skipped'. Never inferred from a "
        "sibling file.",
    )
    check_cmd.add_argument(
        "--dem-option",
        metavar="KEY=VALUE",
        action="append",
        default=None,
        help="Declared stim.Circuit.detector_error_model option: for "
        "--localize, the option the linted DEM was generated with; for "
        "--circuit, the option used to lower the circuit to a DEM, e.g. "
        "--dem-option approximate_disjoint_errors=true. Repeatable. Options "
        "are never guessed: an undeclared option is taken as stim's default.",
    )
    check_cmd.add_argument(
        "--pairing-tolerance",
        metavar="REL",
        type=float,
        default=None,
        help="Opt-in, for --localize: also accept a DEM whose flattened "
        "structure (instructions, order, targets, coordinates) is identical to "
        "the re-derived one and whose error probabilities agree within this "
        "relative tolerance, e.g. 1e-9 for DEMs serialized on another machine. "
        "Default: exact canonical text only.",
    )

    vw_cmd = sub.add_parser(
        "verify-witness",
        help="Verify a claimed logical fault (0=logical, 1=not witness, 3=invalid).",
    )
    vw_cmd.add_argument("path", help="DEM (.dem) or circuit (.stim) file.")
    vw_cmd.add_argument(
        "indices",
        help="Comma-separated zero-based flattened mechanism indices.",
    )
    vw_cmd.add_argument(
        "--decompose-errors",
        action="store_true",
        default=False,
        help="For a .stim circuit, convert with decompose_errors=True. "
        "Rejected (exit 3) for a DEM input.",
    )
    vw_cmd.add_argument(
        "--format",
        choices=["json", "text"],
        default="json",
        help="Output format (default: json).",
    )

    relate_cmd = sub.add_parser(
        "relate",
        help="Compare a DEM against a Stim circuit's reference derivation.",
    )
    relate_cmd.add_argument(
        "dem",
        metavar="DEM",
        help="Path to the .dem file to compare.",
    )
    relate_cmd.add_argument(
        "circuit",
        metavar="CIRCUIT",
        help="Path to the reference .stim circuit file.",
    )
    relate_cmd.add_argument(
        "--format",
        choices=["text", "json", "sarif"],
        default=None,
        help="Output format (default: text, or project setting).",
    )
    relate_cmd.add_argument(
        "--severity",
        choices=["error", "warning", "info"],
        default=None,
        help="Minimum severity to report (default: warning, or project setting).",
    )
    relate_cmd.add_argument(
        "--context",
        metavar="KEY=VALUE",
        action="append",
        default=None,
        help="Relational context metadata, e.g. --context relation_intent=derived "
        "(or support_faithful, extended).",
    )
    relate_cmd.add_argument(
        "--decompose-errors",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="Derive reference DEM with decompose_errors=True (default: False).",
    )
    relate_cmd.add_argument(
        "--approximate-disjoint-errors",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Derive reference DEM with approximate_disjoint_errors=True (default: True).",
    )
    relate_cmd.add_argument(
        "--flatten-loops",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Derive reference DEM with flatten_loops=True (default: True).",
    )

    equiv_cmd = sub.add_parser(
        "equiv",
        help="Compare two DEMs on the identical / same-mechanisms / "
        "same-decomposition / equivalent / close ladder.",
        description="Compare two DEMs. Equivalent means Stim's sampler gives "
        "identically distributed detector and observable records for both "
        "(same declared detectors and observables, same normal form; exact "
        "for rates below 1/2). The ladder is always reported in full; "
        "--require picks the level that decides the exit code: 0 when it "
        "holds, 1 when it fails or is inconclusive, 3 on invalid input. "
        "'equivalent' covers any fixed decoder, not a decoder rebuilt from "
        "each DEM's ^ decomposition (that needs same-decomposition) or "
        "mechanism list (same-mechanisms). A regression "
        "check within one pipeline with stable detector numbering; it does "
        "not certify code distance. Provisional: outside docs/stability.md.",
    )
    equiv_cmd.add_argument("first", metavar="A", help="First .dem file.")
    equiv_cmd.add_argument("second", metavar="B", help="Second .dem file.")
    equiv_cmd.add_argument(
        "--require",
        choices=list(LEVELS),
        default="equivalent",
        help="Ladder level that decides the exit code (default: equivalent).",
    )
    equiv_cmd.add_argument(
        "--map",
        metavar="FILE",
        default=None,
        help='Declared relabelling of B onto A, JSON: {"detectors": {"3": 0}, '
        '"observables": {}}. Unmapped labels keep their index; an undeclared '
        "relabelling is never guessed.",
    )
    equiv_cmd.add_argument(
        "--tolerance",
        type=float,
        default=None,
        help="Absolute normal-form rate threshold for close (default: 1e-6).",
    )
    equiv_cmd.add_argument(
        "--search-relabelling",
        action="store_true",
        default=False,
        help="Search for a relabelling of B onto A (GI-hard, bounded) and "
        "report it. Diagnostic only: the command then never exits 0.",
    )
    equiv_cmd.add_argument(
        "--time-budget",
        metavar="SECONDS",
        type=float,
        default=None,
        help="Wall-clock budget of the comparison (default: 10). When it runs "
        "out every level is inconclusive (exit 1). Pass a larger value for "
        "large inputs.",
    )
    equiv_cmd.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="Output format (default: text).",
    )
    return parser


# stim.Circuit.detector_error_model keyword options accepted by --dem-option.
_DEM_OPTIONS = (
    "decompose_errors",
    "flatten_loops",
    "allow_gauge_detectors",
    "approximate_disjoint_errors",
    "ignore_decomposition_failures",
    "block_decomposition_from_introducing_remnant_edges",
)


def _parse_dem_options(raw: list[str] | None) -> dict[str, bool | float]:
    """Parse ``--dem-option KEY=VALUE`` items (booleans; a float threshold is
    also accepted for ``approximate_disjoint_errors``)."""
    options: dict[str, bool | float] = {}
    for item in raw or []:
        key, sep, value = item.partition("=")
        key = key.strip()
        if not sep:
            raise ValueError(f"expected KEY=VALUE, got {item!r}")
        if key not in _DEM_OPTIONS:
            raise ValueError(
                f"unknown DEM option {key!r}; expected one of: "
                + ", ".join(_DEM_OPTIONS)
            )
        lowered = value.strip().lower()
        if lowered in {"true", "false"}:
            options[key] = lowered == "true"
        elif key == "approximate_disjoint_errors":
            try:
                threshold = float(value)
            except ValueError:
                threshold = math.nan
            if not 0.0 <= threshold <= 1.0:
                raise ValueError(
                    f"{key} must be true, false or a probability in [0, 1], "
                    f"got {value!r}"
                )
            options[key] = threshold
        else:
            raise ValueError(f"{key} must be true or false, got {value!r}")
    return options


def _localization_diagnostic(
    circuit_path: str,
    dem_text: str,
    report: "emlint.Report",
    dem_options: dict[str, bool | float],
    pairing_tolerance: float | None = None,
) -> dict[str, Any]:
    """Run the localization diagnostic and return its JSON block."""
    import stim

    from emlint.circuits.localization import localize_report

    try:
        circuit = stim.Circuit(Path(circuit_path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(
            f"emlint: unable to read --localize circuit {circuit_path!r}: {exc}",
            file=sys.stderr,
        )
        sys.exit(3)
    return localize_report(
        circuit,
        dem_text,
        report,
        dem_options=dem_options,
        pairing_tolerance=pairing_tolerance,
    ).to_dict()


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


# Every key ``[tool.emlint]`` may set. Any other key is rejected (exit 3), as an
# unknown context key is: a misspelled ``severty`` must not be silently ignored.
KNOWN_SETTINGS_KEYS: tuple[str, ...] = (
    "context",
    "format",
    "ignore",
    "only",
    "profile",
    "severity",
    "severity_overrides",
)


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
    unknown = sorted(set(settings) - set(KNOWN_SETTINGS_KEYS))
    if unknown:
        raise ValueError(
            f"Unknown [tool.emlint] key(s): {', '.join(unknown)}. "
            f"Known keys: {', '.join(KNOWN_SETTINGS_KEYS)}."
        )
    return settings


def _emit(text: str) -> None:
    """Print *text* to standard output, tolerating a reader that closed early.

    ``emlint check big.dem --format json | head -c 10`` closes the pipe before
    the report is written. Following the "Note on SIGPIPE" in the Python
    ``signal`` documentation, standard output is then pointed at
    ``os.devnull`` so the interpreter's final flush cannot raise again, and the
    caller still exits with the code the report computed: a closed pipe never
    turns a result into a traceback or a different exit code.
    """
    try:
        print(text)
        sys.stdout.flush()
    except BrokenPipeError:
        try:
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
        except (OSError, ValueError):  # no real file descriptor to redirect
            pass


# Zero selected checks is invalid configuration (exit 3), never a vacuous pass.
_NO_CHECKS_SELECTED = (
    "no checks selected: the check selection (--only/--check, --ignore, "
    "--profile, or [tool.emlint] only/ignore/profile) leaves zero checks to run"
)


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


def _validated_context(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate *raw* against the context schema and return its typed values.

    Raises :class:`ValueError` on an unknown key or an invalid value. A value
    given as text (``--context round_axis=-1``) is replaced by the value the
    schema parsed (``-1``), so the report records the same typed context a
    TOML ``round_axis = -1`` gives; key order is kept.
    """
    parsed = emlint.parse_context(raw, strict=True)
    typed = parsed.to_dict(include_schema_version="schema_version" in raw)
    return {key: typed.get(key, value) for key, value in raw.items()}


# Report provenance keys ``emlint check --circuit`` sets itself. A declared
# value could contradict what the run observed (or, on a DEM run, claim a
# circuit run that never happened), so it is rejected on every run (exit 3).
_CIRCUIT_STAMPED_CONTEXT_KEYS: tuple[str, ...] = (
    "input_kind",
    "circuit_checks",
    "dem_buildable",
    "dem_options",
)


def _report_with_severities(report: "emlint.Report", severities: set[str]):
    """Rebuild ``report`` showing only verdict findings at ``severities``.

    Non-verdict results (skipped/inconclusive) are always kept: they are
    exit-neutral disclosures, not severity-filterable findings. Statistics,
    overrides, profile, context, and diagnostics are carried over unchanged.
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
        diagnostics=dict(report.diagnostics),
        layer=report.layer,
        subject=report.subject,
    )


# ---------------------------------------------------------------------------
# Targets (multi-file, directory, glob, and standard-input support)
# ---------------------------------------------------------------------------

STDIN_SOURCE = "-"

_Severity = Severity

# Aggregate exit-code precedence across targets: an unlintable input or invalid
# configuration (3) dominates an error verdict (1), which dominates a warning or
# inconclusive result (2), which dominates a clean pass (0).
_EXIT_PRECEDENCE: dict[int, int] = {3: 3, 1: 2, 2: 1, 0: 0}


def aggregate_exit_code(codes: list[int]) -> int:
    """Combine per-target exit codes under the precedence ``3 > 1 > 2 > 0``.

    An empty list aggregates to ``0``. The precedence is part of the stable
    exit-code contract: a single unlintable target must never be masked by
    other targets passing, and an error verdict on one target is never
    downgraded to a warning exit by another target's warnings.
    """
    return max(codes, key=_EXIT_PRECEDENCE.__getitem__, default=0)


@dataclass(frozen=True)
class _Target:
    """One lint target resolved from the positional ``SOURCE`` arguments.

    Exactly one of ``path``, ``text``, or ``error`` is set: a regular file, raw
    text (a literal argument or standard input), or a resolution failure that
    is reported as unlintable (exit 3) instead of being silently dropped.
    """

    label: str
    path: Path | None = None
    text: str | None = None
    error: str | None = None


class _UnlintableInput(Exception):
    """A target could not be read or parsed; no static checks ran on it."""


def _is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:  # e.g. raw DEM text longer than the OS path limit
        return False


def _is_dir(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


def _expand_sources(
    sources: list[str], *, suffixes: tuple[str, ...]
) -> tuple[list[_Target], bool]:
    """Resolve positional arguments into lint targets.

    Returns ``(targets, multi)``. ``multi`` is false only when a single
    argument names one file, ``-``, or raw text; output and exit behavior are
    then identical to the single-source CLI. Directories and glob patterns
    always select multi-target output so its shape does not depend on how many
    files happen to be discovered.

    Resolution per argument, in order: ``-`` reads standard input (at most
    once); an existing regular file is linted as-is; an existing directory is
    searched recursively for files whose names end in any of ``suffixes``
    (for example ``.dem``), ignoring case, in sorted order, following linked
    subdirectories (an empty search, or an entry that cannot be read, is an
    unlintable target, never a silent pass); a glob pattern with
    at least one match expands to the matching files (matched directories are
    searched as above); anything else is treated as raw text. Duplicate files
    are linted once.
    """
    targets: list[_Target] = []
    seen: set[Path] = set()
    multi = len(sources) > 1
    stdin_used = False

    def add_file(path: Path) -> None:
        key = path.resolve()
        if key in seen:
            return
        seen.add(key)
        targets.append(_Target(label=str(path), path=path))

    def add_dir(path: Path) -> None:
        # Suffixes match case-insensitively: a ``*.YAML`` or ``*.DEM`` file
        # must not be skipped without notice. Linked subdirectories are
        # followed (each real directory once, so a link loop ends), and an
        # entry that cannot be read is reported, as for a glob: a silent
        # drop would be a vacuous pass.
        found: list[Path] = []
        unreadable: list[str] = []
        visited: set[str] = set()

        def walk_error(error: OSError) -> None:
            unreadable.append(str(error.filename or path))

        for dirpath, dirnames, filenames in os.walk(
            path, onerror=walk_error, followlinks=True
        ):
            real = os.path.realpath(dirpath)
            if real in visited:
                dirnames.clear()
                continue
            visited.add(real)
            dirnames.sort()
            for name in filenames:
                if not name.lower().endswith(suffixes):
                    continue
                f = Path(dirpath, name)
                if _is_file(f):
                    found.append(f)
                else:  # a dangling link or a special file such as a FIFO
                    unreadable.append(str(f))
        if unreadable:
            targets.append(
                _Target(
                    label=str(path),
                    error=(
                        f"directory {str(path)!r} has {len(unreadable)} path(s) "
                        f"that cannot be read: {', '.join(sorted(unreadable))}"
                    ),
                )
            )
        elif not found:
            patterns = ", ".join(f"*{suffix}" for suffix in suffixes)
            targets.append(
                _Target(
                    label=str(path),
                    error=f"directory {str(path)!r} contains no {patterns} files",
                )
            )
        for f in sorted(found):
            add_file(f)

    for index, arg in enumerate(sources, start=1):
        if arg == "":
            # Path("") is the current directory: an empty argument (often an
            # unset shell variable) must not lint the working tree.
            _invalid_config(
                "empty source argument; pass a file, a directory, a glob "
                "pattern, '-' for standard input, or raw text"
            )
        if arg == STDIN_SOURCE:
            if stdin_used:
                _invalid_config("standard input '-' may be given at most once")
            stdin_used = True
            targets.append(_Target(label="<stdin>", text=sys.stdin.read()))
            continue
        path = Path(arg)
        if _is_file(path):
            add_file(path)
            continue
        if _is_dir(path):
            multi = True
            add_dir(path)
            continue
        if glob.has_magic(arg) and "\n" not in arg:
            matches = sorted(glob.glob(arg, recursive=True))
            if matches:
                multi = True
                unreadable = []
                for match in matches:
                    match_path = Path(match)
                    if _is_dir(match_path):
                        add_dir(match_path)
                    elif _is_file(match_path):
                        add_file(match_path)
                    else:
                        unreadable.append(match)
                if unreadable:
                    # A dangling link or special file among the matches is
                    # reported, never skipped: a silent drop is a vacuous pass.
                    targets.append(
                        _Target(
                            label=arg,
                            error=(
                                f"glob {arg!r} matched {len(unreadable)} path(s) "
                                f"that cannot be read: {', '.join(unreadable)}"
                            ),
                        )
                    )
                continue
        # Not a file, directory, or matching glob: raw text. A mistyped path
        # lands here and fails to parse, which is reported as exit 3.
        label = "<text>" if len(sources) == 1 else f"<argument {index}>"
        targets.append(_Target(label=label, text=arg))
    return targets, multi


# Deprecated alias names are accepted wherever a check
# name is; emlint.check() resolves them to their canonical check.
_ALIAS_CHECKS = {
    name: ALL_CHECKS[alias.canonical] for name, alias in CHECK_ALIASES.items()
}


def _builtin(name: str) -> Any:
    """Return the registry function selected by *name* (a check or an alias)."""
    return ALL_CHECKS[canonical_check_name(name)]


def _is_ignored(name: str, ignored: list[str]) -> bool:
    """Whether *name* (a check or an alias) is removed by ``--ignore``.

    Ignoring a canonical check removes every alias of it; an ignored alias
    alone removes only its class, which ``emlint.check`` handles through
    ``disabled_checks``.
    """
    return name in ignored or canonical_check_name(name) in ignored


def _profile_names(profile_obj: Any) -> list[str]:
    """Registry names a profile enables, in registry order, aliases last."""
    enabled = profile_obj.enabled_checks
    return [name for name in ALL_CHECKS if name in enabled] + [
        name for name in enabled if name in CHECK_ALIASES
    ]


def _resolve_circuit_selection(
    *,
    selected: list[str] | None,
    ignored: list[str],
    profile_obj: Any,
    profile_name: str | None,
) -> tuple[list[str], list[str], dict[str, Any]]:
    """Resolve the circuit/DEM check split for ``--circuit`` (once per run)."""
    from emlint.circuits import CIRCUIT_CHECKS, DEFAULT_CIRCUIT_CHECKS

    # Circuit checks the profile enables; None = default battery.
    profile_circuit = (
        getattr(profile_obj, "enabled_circuit_checks", None)
        if profile_obj is not None
        else None
    )

    available_checks = {
        **ALL_CHECKS,
        **_ALIAS_CHECKS,
        **CIRCUIT_CHECKS,
    }
    ignored_circuit = {name for name in ignored if name in CIRCUIT_CHECKS}
    if selected is not None:
        names = [name for name in selected if not _is_ignored(name, ignored)]
        unknown = [name for name in names + ignored if name not in available_checks]
        if unknown:
            _invalid_config(
                f"Unknown check(s): {', '.join(dict.fromkeys(unknown))}. "
                f"Available: {', '.join(available_checks)}."
            )
        circuit_names = list(
            dict.fromkeys(
                name
                for name in names
                if name in CIRCUIT_CHECKS and name not in ignored_circuit
            )
        )
        dem_names = [
            name for name in names if name in ALL_CHECKS or name in CHECK_ALIASES
        ]
    else:
        unknown = [name for name in ignored if name not in available_checks]
        if unknown:
            _invalid_config(
                f"Unknown check(s): {', '.join(dict.fromkeys(unknown))}. "
                f"Available: {', '.join(available_checks)}."
            )
        default_circuit = (
            DEFAULT_CIRCUIT_CHECKS if profile_circuit is None else profile_circuit
        )
        circuit_names = [
            name
            for name in CIRCUIT_CHECKS
            if name in default_circuit and name not in ignored_circuit
        ]
        if profile_obj is not None:
            dem_names = [
                name
                for name in _profile_names(profile_obj)
                if not _is_ignored(name, ignored)
            ]
        else:
            dem_names = [
                name for name in DEFAULT_CHECKS if not _is_ignored(name, ignored)
            ]

    if profile_obj is not None and selected is not None:
        allowed_circuit = (
            DEFAULT_CIRCUIT_CHECKS if profile_circuit is None else profile_circuit
        )
        outside_circuit = sorted(set(circuit_names) - set(allowed_circuit))
        if outside_circuit:
            _invalid_config(
                f"circuit check(s) {', '.join(outside_circuit)} are outside "
                f"profile {profile_name!r}; drop the profile or the explicit "
                "check selection."
            )
    if profile_obj is not None:
        canonical = {canonical_check_name(name) for name in dem_names}
        outside = sorted(canonical - set(profile_obj.enabled_checks))
        if outside and canonical != set(ALL_CHECKS):
            _invalid_config(
                f"check(s) {', '.join(outside)} are outside profile "
                f"{profile_name!r}; drop the profile or the explicit check "
                "selection."
            )
    if not emlint._resolve_aliases(
        {name: _builtin(name) for name in dem_names}, ignored
    )[0]:
        # No DEM check survives alias resolution: the derived DEM is not
        # linted (emlint.check() rejects an empty selection).
        dem_names = []
    if not circuit_names and not dem_names:
        _invalid_config(_NO_CHECKS_SELECTED)
    return circuit_names, dem_names, available_checks


def _load_circuit_contracts(
    path: str | None, circuit_names: list[str]
) -> dict[str, dict[str, Any]]:
    """Read ``--circuit-contracts``; exit 3 on any invalid or unused entry."""
    if path is None:
        return {}
    from emlint.circuits.contracts import load_circuit_contracts

    fmt = "json" if Path(path).suffix.lower() == ".json" else "toml"
    contracts: dict[str, dict[str, Any]] = {}
    try:
        text = Path(path).read_text(encoding="utf-8")
        contracts = load_circuit_contracts(text, fmt=fmt)
    except (OSError, UnicodeDecodeError) as exc:
        _invalid_config(f"cannot read --circuit-contracts {path}: {exc}")
    except ValueError as exc:
        _invalid_config(f"invalid --circuit-contracts {path}: {exc}")
    if not contracts:
        _invalid_config(f"--circuit-contracts {path} declares no contract")
    unselected = [name for name in contracts if name not in circuit_names]
    if unselected:
        # A declaration that no selected check reads would be silently unused.
        _invalid_config(
            f"--circuit-contracts declares {', '.join(unselected)}, which this "
            "run does not select; add --check NAME or use a profile that "
            "enables it"
        )
    return contracts


def _run_circuit_check(
    raw_circuit: str,
    *,
    circuit_names: list[str],
    dem_names: list[str],
    ignored: list[str],
    profile_name: str | None,
    run_context: dict[str, ContextValue],
    allow_severity_downgrade: bool,
    dem_options: dict[str, bool | float] | None = None,
    circuit_contracts: Mapping[str, Mapping[str, Any]] | None = None,
) -> "emlint.Report":
    """Run circuit checks and (when lowerable) DEM checks for ``--circuit``.

    ``dem_options`` are the declared ``--dem-option`` lowering options,
    forwarded to ``stim.Circuit.detector_error_model``; none declared means
    stim's defaults. ``circuit_contracts`` maps an intent circuit check to the
    keyword arguments read by ``--circuit-contracts``."""
    import stim
    from emlint.circuits import (
        CIRCUIT_CHECKS,
        check_distance as check_circuit_distance,
        from_circuit,
    )
    from emlint.report import CircuitSummary, PropertyResult, Report

    try:
        context = from_circuit(raw_circuit, **(dem_options or {}))
    except (OSError, ValueError, MemoryError) as exc:
        raise _UnlintableInput(str(exc)) from exc

    contracts = circuit_contracts or {}
    circuit_results = [
        CIRCUIT_CHECKS[name](context, **contracts.get(name, {}))
        for name in circuit_names
    ]

    # Under --circuit, always route ``distance`` through the circuit-input mode
    # BEFORE touching ``context.dem`` so its 1,000,000-instruction guard and
    # ``time_budget_s`` deadline execute ahead of lazy DEM lowering, witnesses
    # are confirmed in the circuit, approximate_disjoint_errors and
    # decompose_errors refutations are withheld, and omitting
    # ``expected_distance`` yields ``skipped`` instead of DEM report-only pass.
    has_circuit_distance = isinstance(context.circuit, stim.Circuit) and any(
        canonical_check_name(n) == "distance" for n in dem_names
    )
    remaining_dem_names = [
        n
        for n in dem_names
        if not (has_circuit_distance and canonical_check_name(n) == "distance")
    ]
    circuit_distance_results: list[PropertyResult] = []
    if has_circuit_distance:
        expected_distance = run_context.get("expected_distance")
        circuit_distance_results.append(
            check_circuit_distance(
                context,
                expected_distance=(
                    expected_distance
                    if isinstance(expected_distance, int)
                    and not isinstance(expected_distance, bool)
                    else None
                ),
            )
        )

    # The stamps always describe this run: main() rejects a declared value
    # for any of them under --circuit.
    provenance_context: dict[str, Any] = dict(run_context)
    provenance_context["input_kind"] = "circuit"
    provenance_context["circuit_checks"] = (
        ",".join(circuit_names) if circuit_names else "none"
    )
    if dem_options:
        # A lowering option changes the DEM every DEM check sees, so the
        # report must say which ones were set.
        provenance_context["dem_options"] = ",".join(
            f"{key}={str(value).lower()}" for key, value in sorted(dem_options.items())
        )

    # Lowering happens here, after the distance check, whatever that check
    # did: "dem_buildable" then always reports a lowering that was attempted,
    # and a circuit that cannot be lowered gets the error finding below.
    provenance_context["dem_buildable"] = context.dem is not None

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
        for name in dict.fromkeys(canonical_check_name(n) for n in remaining_dem_names):
            circuit_results.append(
                PropertyResult(
                    name=name,
                    passed=False,
                    severity="warning",
                    status="skipped",
                    message="Skipped: circuit could not be lowered to a DEM.",
                )
            )
        return Report(
            results=[*circuit_results, *circuit_distance_results],
            disabled_checks=ignored,
            profile=profile_name,
            context=provenance_context,
            layer="circuit",
            subject=CircuitSummary(
                num_detectors=0,
                num_observables=0,
                num_error_mechanisms=0,
                dem_buildable=False,
            ),
        )

    if not remaining_dem_names:
        # Only circuit checks were selected:
        # report the derived DEM's counts without running an empty DEM battery.
        dem_model = (
            context.model
            if context.model is not None
            else emlint.frontends.from_stim_dem(context.dem)
        )
        return Report(
            results=[*circuit_results, *circuit_distance_results],
            disabled_checks=list(ignored),
            unknown_instructions=list(dem_model.unknown_instructions),
            profile=profile_name,
            context=provenance_context,
            layer="circuit",
            subject=CircuitSummary(
                num_detectors=len(dem_model.detectors),
                num_observables=len(dem_model.observables),
                num_error_mechanisms=len(dem_model.error_mechanisms),
                dem_buildable=True,
            ),
        )

    dem_report = emlint.check(
        context.dem,
        checks={name: _builtin(name) for name in remaining_dem_names},
        context=provenance_context,
        profile=profile_name,
        disabled_checks=ignored,
        allow_severity_downgrade=allow_severity_downgrade,
    )

    return Report(
        results=[*circuit_results, *dem_report.results, *circuit_distance_results],
        disabled_checks=dem_report.disabled_checks,
        applied_overrides=dem_report.applied_overrides,
        unknown_instructions=dem_report.unknown_instructions,
        profile=dem_report.profile,
        context=dem_report.context,
        layer="circuit",
        subject=CircuitSummary(
            num_detectors=dem_report.num_detectors,
            num_observables=dem_report.num_observables,
            num_error_mechanisms=dem_report.num_error_mechanisms,
            dem_buildable=True,
        ),
    )


def _read_target(target: _Target) -> str:
    if target.error is not None:
        raise _UnlintableInput(target.error)
    if target.path is not None:
        try:
            return target.path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise _UnlintableInput(str(exc)) from exc
    assert target.text is not None
    return target.text


def _lint_dem_target(
    target: _Target,
    *,
    checks: dict[str, Any],
    run_context: dict[str, ContextValue],
    profile_name: str | None,
    ignored: list[str],
    allow_severity_downgrade: bool,
) -> "emlint.Report":
    import stim

    if target.error is not None:
        raise _UnlintableInput(target.error)
    if target.path is not None:
        source: Any = target.path
    else:
        # Raw text (argument or standard input) is parsed here rather than
        # handed to emlint.check() as a str, so text that happens to name an
        # existing file is never silently reinterpreted as a path.
        try:
            source = stim.DetectorErrorModel(_read_target(target))
        except Exception as exc:
            raise _UnlintableInput(f"Failed to parse DEM: {exc}") from exc
    try:
        return emlint.check(
            source,
            checks=checks,
            context=run_context,
            profile=profile_name,
            disabled_checks=ignored,
            allow_severity_downgrade=allow_severity_downgrade,
        )
    except MemoryError as exc:
        # A short file can expand past memory (a huge REPEAT count or detector
        # index). Exit 1 would read as an error finding; this is unlintable.
        raise _UnlintableInput(
            f"input too large to lint in available memory ({exc or 'MemoryError'})"
        ) from exc
    except (OSError, ValueError) as exc:
        raise _UnlintableInput(str(exc)) from exc


def _exit_code(report: "emlint.Report", severity: str) -> int:
    if report.has_errors():
        return 1
    if report.has_inconclusive() or (
        severity != "error" and report.has_warning_verdicts()
    ):
        return 2
    return 0


def _validate_overrides(
    overrides: dict[Any, Any],
    valid_checks: dict[str, Any],
    *,
    allow_downgrade: bool,
    profile_obj: Any = None,
    run_context: Mapping[str, Any] | None = None,
) -> dict[str, _Severity]:
    """Validate ``[tool.emlint] severity_overrides`` once, before any linting.

    Every raw entry's name and severity value are validated first, then
    alias names are mapped to their canonical check and two entries naming
    one check (``hook_errors`` and ``temporal_span``) are rejected, and only
    then is each entry's direction judged on the check it stands for, against
    the check's effective severity (the selected profile's override, else
    its base severity, raised to ``error`` for a check that a declared
    ``single_decoding_graph = true`` makes fail at ``error``). An alias
    override applies to the whole canonical
    result, which is disclosed on standard error. Shares the dispatcher's
    validation helper; an invalid entry exits with code 3.
    """
    from emlint.profiles import validate_severity_overrides

    canonical = canonical_check_name
    valid = [*valid_checks, *CHECK_ALIASES]
    for name, target in overrides.items():
        if not isinstance(name, str) or name not in valid:
            _invalid_config(
                f"Unknown check {name!r} in severity_overrides. "
                f"Available: {', '.join(valid)}."
            )
        if target not in ("error", "warning", "info"):
            _invalid_config(
                f"Invalid override severity {target!r} for {name}; "
                "expected 'error', 'warning', or 'info'."
            )
    by_check: dict[str, list[str]] = {}
    for name in overrides:
        by_check.setdefault(canonical(name), []).append(name)
    for check, names in by_check.items():
        if len(names) > 1:
            _invalid_config(
                f"severity_overrides names {check!r} more than once "
                f"({', '.join(repr(n) for n in names)}); keep one entry per check"
            )
    profile_severities = (
        dict(profile_obj.severity_overrides) if profile_obj is not None else {}
    )
    if (run_context or {}).get("single_decoding_graph") is True:
        # The dispatcher forwards a declared ``true`` to these checks, which
        # then fail at ``error``: lowering them is a downgrade, profile or not.
        for name, spec in CHECK_SPECS.items():
            if spec.accepts_single_decoding_graph:
                profile_severities[name] = "error"
    try:
        # The direction on the canonical check (an alias is as heuristic as
        # its check), judged against the profile's override when it has one.
        validate_severity_overrides(
            {canonical(name): target for name, target in overrides.items()},
            valid_checks,
            allow_downgrade=allow_downgrade,
            effective_severities=profile_severities,
        )
    except ValueError as exc:
        _invalid_config(str(exc))
    for name in overrides:
        if canonical(name) != name:
            print(
                f"emlint: note: severity override for deprecated alias {name!r} "
                f"applies to the whole {canonical(name)!r} result (every class)",
                file=sys.stderr,
            )
    return {canonical(name): target for name, target in overrides.items()}


def _apply_overrides(
    report: "emlint.Report", overrides: dict[str, _Severity], *, where: str
) -> None:
    """Apply validated per-check severity overrides to ``report`` in place.

    Uses the one application helper the dispatcher also uses.
    """
    from emlint.profiles import apply_severity_override

    applied: dict[str, str] = {}
    by_name = {r.name: r for r in report.results}
    for name, target in overrides.items():
        original = apply_severity_override(by_name.get(name), target)
        if original is None:
            # A no-op override (check disabled via only/ignore, skipped by
            # profile, or without a verdict) must not be silent.
            print(
                f"emlint: warning: severity override for {name!r} had no "
                f"effect{where} (check not run or no verdict emitted)",
                file=sys.stderr,
            )
            continue
        # Record the severity this override replaced: the profile's override
        # when one applied (strict-dem's connectivity "error"), so a config
        # downgrade shows as "error -> warning", never "warning -> warning".
        # An override restating the profile's severity keeps its record.
        if original == target:
            applied[name] = report.applied_overrides.get(name, original)
        else:
            applied[name] = original
    if applied:
        # Merge, don't replace: profile-applied overrides recorded by
        # emlint.check() must stay visible alongside config overrides.
        merged = dict(report.applied_overrides)
        merged.update(applied)
        report.applied_overrides = merged


def _display_report(report: "emlint.Report", severity: str) -> "emlint.Report":
    # Apply the severity filter to the displayed output only. With --severity
    # error, warning-severity findings are hidden from output and do not
    # contribute to the exit code (exit 2 is reserved for runs that actually
    # report warnings); error-severity failures are never silently dropped.
    # The exit code is computed from the unfiltered report.
    if severity == "error":
        return _report_with_severities(report, {"error"})
    if severity == "warning":
        return _report_with_severities(report, {"error", "warning"})
    return report


@dataclass
class _Outcome:
    """The result of linting one target in a multi-target run."""

    target: _Target
    exit_code: int
    report: Any = None  # display report (None when unlintable)
    error: str | None = None


def _sarif_location(target: _Target) -> list[dict[str, Any]]:
    if target.path is None:
        return []
    uri = (
        target.path.resolve().as_uri()
        if target.path.is_absolute()
        else target.path.as_posix()
    )
    return [{"physicalLocation": {"artifactLocation": {"uri": uri}}}]


def _finish_single_sarif(sarif: str, target: _Target, code: int) -> str:
    """Complete a single-target SARIF run as a multi-target run is completed.

    Each result is located at its source file (GitHub code scanning requires
    a location on every result; an inline source has no file, so its results
    stay unlocated), and the run records its invocation and exit code.
    """
    data = json.loads(sarif)
    run = data["runs"][0]
    locations = _sarif_location(target)
    if locations:
        for result in run["results"]:
            result["locations"] = locations
    run["properties"]["exit_code"] = code
    data["runs"][0] = {
        "tool": run["tool"],
        "invocations": [
            {
                "executionSuccessful": True,
                "exitCode": code,
                "toolExecutionNotifications": [],
            }
        ],
        **{key: value for key, value in run.items() if key != "tool"},
    }
    return json.dumps(data, indent=2)


def _format_multi(outcomes: list[_Outcome], output_format: str, code: int) -> str:
    """Render a multi-target run as one text, JSON, or SARIF document."""
    if output_format == "text":
        blocks = []
        for outcome in outcomes:
            header = f"==> {outcome.target.label} <=="
            if outcome.report is None:
                body = (
                    f"  ! [unlintable] {outcome.error}\n"
                    "  No static checks were run on this target."
                )
            else:
                body = format_text(outcome.report)
            blocks.append(f"{header}\n{body}")
        counts = {c: sum(o.exit_code == c for o in outcomes) for c in (0, 1, 2, 3)}
        blocks.append(
            f"emlint: {len(outcomes)} target(s): {counts[0]} passed, "
            f"{counts[1]} with errors, {counts[2]} with warnings/inconclusive, "
            f"{counts[3]} unlintable; exit code {code} "
            "(precedence 3 > 1 > 2 > 0)"
        )
        return "\n\n".join(blocks)

    if output_format == "json":
        entries = []
        for outcome in outcomes:
            entry: dict[str, Any] = {
                "source": outcome.target.label,
                "exit_code": outcome.exit_code,
            }
            if outcome.report is None:
                entry["error"] = outcome.error
            else:
                entry["report"] = json.loads(format_json(outcome.report))
            entries.append(entry)
        return json.dumps(
            {"num_targets": len(outcomes), "exit_code": code, "targets": entries},
            indent=2,
        )

    # SARIF: one run (GitHub Code Scanning rejects several runs sharing a tool
    # and category), with each finding located at its target file.
    rules: dict[str, Any] = {}
    results: list[dict[str, Any]] = []
    target_props: list[dict[str, Any]] = []
    notifications: list[dict[str, Any]] = []
    for outcome in outcomes:
        locations = _sarif_location(outcome.target)
        if outcome.report is None:
            notifications.append(
                {
                    "level": "error",
                    "message": {
                        "text": f"{outcome.target.label}: unable to lint input: "
                        f"{outcome.error}; no static checks were run."
                    },
                    "locations": locations,
                }
            )
            target_props.append(
                {
                    "source": outcome.target.label,
                    "exit_code": outcome.exit_code,
                    "error": outcome.error,
                }
            )
            continue
        run = json.loads(format_sarif(outcome.report))["runs"][0]
        for rule in run["tool"]["driver"]["rules"]:
            rules.setdefault(rule["id"], rule)
        for result in run["results"]:
            result["properties"]["source"] = outcome.target.label
            if locations:
                result["locations"] = locations
            results.append(result)
        target_props.append(
            {
                "source": outcome.target.label,
                "exit_code": outcome.exit_code,
                **run["properties"],
            }
        )
    data = {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {"driver": {"name": "emlint", "rules": list(rules.values())}},
                "invocations": [
                    {
                        "executionSuccessful": not notifications,
                        "exitCode": code,
                        "toolExecutionNotifications": notifications,
                    }
                ],
                "results": results,
                "properties": {"exit_code": code, "targets": target_props},
            }
        ],
    }
    return json.dumps(data, indent=2)


def _parse_witness_indices(text: str) -> list[int]:
    parts = [p.strip() for p in text.split(",")]
    if not parts or any(not p for p in parts):
        raise ValueError(f"malformed index list {text!r}")
    return [int(p, 10) for p in parts]


def _run_verify_witness(args: argparse.Namespace) -> int:
    """Run ``emlint verify-witness``.

    Exit codes (this subcommand's own scheme):
    ``0`` logical fault confirmed, ``1`` valid indices that are not a witness,
    ``3`` invalid input (unreadable or unparseable model, malformed or invalid
    indices, or incompatible options). ``2`` is unused. Every exit-``3`` text
    message goes to standard error; JSON always goes to standard output.
    """
    import dataclasses

    import stim

    from emlint.witness import _INDEX_CONVENTION, verify_witness

    out: dict[str, object] = {
        "command": "verify-witness",
        "path": args.path,
        "index_convention": _INDEX_CONVENTION,
    }

    def invalid_input(message: str) -> int:
        out.update(status="invalid_input", error=message)
        if args.format == "json":
            _emit(json.dumps(out))
        else:
            print(f"invalid_input: {message}", file=sys.stderr)
        return 3

    path = Path(args.path)
    is_circuit = path.suffix.lower() == ".stim"
    if args.decompose_errors and not is_circuit:
        return invalid_input(
            "--decompose-errors applies only to a .stim circuit; "
            f"{args.path!r} is read as a DEM"
        )
    # Any failure to read, parse or convert the input is invalid input (exit 3).
    # stim raises several exception types for malformed text (for example
    # IndexError), and an uncaught exception would exit 1, which this command
    # reserves for "valid indices, not a witness".
    try:
        if is_circuit:
            circuit = stim.Circuit.from_file(str(path))
            dem = circuit.detector_error_model(decompose_errors=args.decompose_errors)
        else:
            dem = stim.DetectorErrorModel.from_file(str(path))
        model = emlint.frontends.from_stim_dem(dem)
    except Exception as exc:
        return invalid_input(f"cannot load model: {exc}")
    try:
        indices = _parse_witness_indices(args.indices)
    except Exception as exc:
        return invalid_input(str(exc))

    result = verify_witness(model, indices)
    out.update(dataclasses.asdict(result))
    out["weight"] = result.weight
    if not result.input_valid:
        out["status"] = "invalid_input"
        code = 3
    elif result.is_logical:
        out["status"] = "logical_fault"
        out["claim"] = (
            f"a logical fault of weight {result.weight} exists, so the "
            f"mechanism-count distance is at most {result.weight}; no smaller "
            "fault is ruled out"
        )
        code = 0
    else:
        out["status"] = "not_a_witness"
        code = 1

    if args.format == "json":
        _emit(json.dumps(out))
    elif code == 0:
        _emit(
            f"logical_fault: weight={result.weight} "
            f"observables={list(result.observable_xor)}"
        )
    elif code == 3:
        print(f"{out['status']}: {result.reason}", file=sys.stderr)
    else:
        _emit(f"{out['status']}: {result.reason}")
    return code


def _run_relate_cli(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    """Execute ``emlint relate <dem> <circuit>``."""
    try:
        settings = _project_settings(args.dem)
    except (OSError, tomllib.TOMLDecodeError, TypeError, ValueError) as exc:
        _invalid_config(f"Invalid project configuration: {exc}")

    configured_context = settings.get("context", {})
    if not isinstance(configured_context, dict):
        _invalid_config("[tool.emlint] context must be a TOML table")

    try:
        run_context = dict(configured_context)
        run_context.update(_parse_context_args(args.context))
    except ValueError as exc:
        parser.error(f"Invalid --context: {exc}")
    try:
        run_context = _validated_context(run_context)
    except ValueError as exc:
        _invalid_config(f"invalid context: {exc}")

    output_format = args.format or settings.get("format", "text")
    severity = args.severity or settings.get("severity", "warning")
    if not isinstance(output_format, str) or output_format not in {
        "text",
        "json",
        "sarif",
    }:
        _invalid_config("format must be one of: text, json, sarif")
    if not isinstance(severity, str) or severity not in {"error", "warning", "info"}:
        _invalid_config("severity must be one of: error, warning, info")

    try:
        report = emlint.relate(
            Path(args.dem),
            Path(args.circuit),
            context=run_context,
            decompose_errors=args.decompose_errors,
            approximate_disjoint_errors=args.approximate_disjoint_errors,
            flatten_loops=args.flatten_loops,
        )
    # Stim raises IndexError for an unrecognized DEM or circuit instruction.
    except (OSError, UnicodeDecodeError, ValueError, TypeError, IndexError) as exc:
        print(f"emlint: unable to relate inputs: {exc}", file=sys.stderr)
        print("No relational predicates were run.", file=sys.stderr)
        sys.exit(3)

    formatter = {
        "text": format_text,
        "json": format_json,
        "sarif": format_sarif,
    }[output_format]
    display_report = _display_report(report, severity)
    _emit(formatter(display_report))
    sys.exit(_exit_code(report, severity))


def _run_equiv_cli(args: argparse.Namespace) -> int:
    """Execute ``emlint equiv A B``; returns the exit code."""
    from emlint.equiv.ladder import (
        DEFAULT_TIME_BUDGET_S,
        DEFAULT_TOLERANCE,
        load_map,
    )

    try:
        dmap, omap = load_map(args.map) if args.map else ({}, {})
        result = emlint.equiv(
            Path(args.first),
            Path(args.second),
            require=args.require,
            detector_map=dmap,
            observable_map=omap,
            tolerance=DEFAULT_TOLERANCE if args.tolerance is None else args.tolerance,
            search_relabelling=args.search_relabelling,
            time_budget_s=(
                DEFAULT_TIME_BUDGET_S if args.time_budget is None else args.time_budget
            ),
        )
    # Stim raises IndexError for an unrecognized DEM instruction.
    except (OSError, UnicodeDecodeError, ValueError, TypeError, IndexError) as exc:
        print(f"emlint: error: unable to compare inputs: {exc}", file=sys.stderr)
        return 3
    _emit(result.to_json() if args.format == "json" else result.format_text())
    return result.exit_code


def main() -> None:
    parser = _build_parser()
    # Usage errors exit 3 for every subcommand (_ArgumentParser.error).
    args = parser.parse_args()

    if args.command is None:
        parser.print_help()
        sys.exit(0)

    if args.command == "verify-witness":
        sys.exit(_run_verify_witness(args))

    if args.command == "relate":
        _run_relate_cli(args, parser)
        return

    if args.command == "equiv":
        sys.exit(_run_equiv_cli(args))

    try:
        settings = _project_settings(args.sources[0])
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

    run_context: dict[str, Any] = {}
    profile_name = None
    profile_obj = None
    # [tool.emlint] keys that configure the DEM/circuit battery and are not
    # applied with --codes; disclosed on standard error, never silently.
    codes_unapplied_settings: list[str] = []
    if args.codes:
        # --profile and --context describe the DEM battery and its
        # applicability; with --codes they would be validated and then have
        # no effect, so an explicit flag is a configuration error.
        if args.profile is not None:
            _invalid_config(
                "--profile selects a DEM check profile and cannot be combined "
                "with --codes"
            )
        if args.context:
            _invalid_config(
                "--context declares DEM/circuit applicability metadata and "
                "cannot be combined with --codes"
            )
        codes_unapplied_settings = [
            key
            for key in ("only", "ignore", "profile", "context")
            if settings.get(key) not in (None, "", [], {})
        ]
    else:
        try:
            run_context = dict(configured_context)
            run_context.update(_parse_context_args(args.context))
        except ValueError as exc:
            parser.error(f"Invalid --context: {exc}")
        try:
            # Validate the declared context once, before any target: an
            # invalid value is a configuration error (exit 3) on every path,
            # including --circuit and circuits that cannot be lowered to a DEM.
            run_context = _validated_context(run_context)
        except ValueError as exc:
            _invalid_config(f"invalid context: {exc}")
        stamped = [k for k in _CIRCUIT_STAMPED_CONTEXT_KEYS if k in run_context]
        if stamped:
            _invalid_config(
                f"context key(s) {', '.join(stamped)} are set by "
                "emlint check --circuit from the run itself and cannot be "
                "declared; remove them from --context or [tool.emlint.context]"
            )
        # An explicit --profile "" is an unknown profile (exit 3), exactly as
        # profile = "" in [tool.emlint]; it never silently means "no profile".
        profile_name = (
            args.profile if args.profile is not None else settings.get("profile")
        )
    if profile_name is not None:
        from emlint.profiles import DEPRECATED_PROFILE_ALIASES, PROFILES

        if not isinstance(profile_name, str):
            _invalid_config(f"Unknown profile {profile_name!r}")
        if profile_name not in PROFILES:
            _invalid_config(
                f"Unknown profile {profile_name!r}. Available: {', '.join(PROFILES)}."
            )
        profile_obj = PROFILES[profile_name]
        replacement = DEPRECATED_PROFILE_ALIASES.get(profile_name)
        if replacement is not None:
            print(
                f"emlint: note: profile {profile_name!r} is a deprecated alias "
                f"of {replacement!r}; use {replacement!r} (the old name will "
                "be removed)",
                file=sys.stderr,
            )

    if args.check and args.only:
        parser.error("--check and --only cannot be used together")
    # With --codes only the command-line selection applies: the project-level
    # only/ignore lists name DEM checks (disclosed below as not applied).
    # The selection flags may be repeated (``--check a --check b``); every
    # occurrence counts, joined as one comma-separated list. Before they
    # accumulated, the last occurrence silently replaced the earlier ones.
    selected = (
        _names(",".join(args.only or args.check))
        if (args.only or args.check)
        else (None if args.codes else configured_only)
    )
    ignored = (
        _names(",".join(args.ignore))
        if args.ignore is not None
        else ([] if args.codes else configured_ignore)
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

    if args.circuit_contracts is not None and not args.circuit:
        parser.error("--circuit-contracts requires --circuit")
    if args.dem_option and args.localize is None and not args.circuit:
        parser.error("--dem-option requires --localize or --circuit")
    if args.pairing_tolerance is not None and args.localize is None:
        parser.error("--pairing-tolerance requires --localize")
    if args.pairing_tolerance is not None and not (0.0 <= args.pairing_tolerance < 1.0):
        _invalid_config(
            f"--pairing-tolerance must be in [0, 1), got {args.pairing_tolerance!r}"
        )
    if args.circuit and args.codes:
        _invalid_config("--circuit and --codes cannot be used together")
    if args.localize is not None and args.circuit:
        _invalid_config(
            "--localize pairs a circuit with a linted DEM and cannot be "
            "combined with --circuit"
        )
    if args.localize is not None and args.codes:
        _invalid_config("--localize cannot be combined with --codes")
    try:
        dem_options = _parse_dem_options(args.dem_option)
    except ValueError as exc:
        _invalid_config(f"invalid --dem-option: {exc}")
    # Resolve the battery once: configuration errors are global and abort the
    # run (exit 3) before any target is linted.
    if args.codes:
        from emlint.codes import CODE_CHECKS, check_code, from_json, from_yaml

        code_names = list(selected) if selected is not None else list(CODE_CHECKS)
        code_names = [n for n in code_names if not _is_ignored(n, ignored)]
        unknown_code = [n for n in code_names + ignored if n not in CODE_CHECKS]
        if unknown_code:
            _invalid_config(
                f"Unknown code check(s): {', '.join(dict.fromkeys(unknown_code))}. "
                f"Available: {', '.join(CODE_CHECKS)}."
            )
        if not code_names:
            _invalid_config(_NO_CHECKS_SELECTED)
        valid_override_checks = CODE_CHECKS
        # Project severity_overrides apply to the code checks they name; the
        # entries naming other (DEM/circuit) checks are not applied in this
        # mode and are disclosed below.
        other_overrides = [
            str(name) for name in configured_overrides if name not in CODE_CHECKS
        ]
        configured_overrides = {
            name: target
            for name, target in configured_overrides.items()
            if name in CODE_CHECKS
        }
        if other_overrides:
            codes_unapplied_settings.append(
                "severity_overrides for " + ", ".join(other_overrides)
            )
        if codes_unapplied_settings:
            print(
                "emlint: note: --codes runs the code-layer checks only; these "
                "[tool.emlint] settings configure the DEM/circuit battery and "
                "are not applied: " + "; ".join(codes_unapplied_settings),
                file=sys.stderr,
            )

        def lint(target: _Target) -> "emlint.Report":
            text = _read_target(target)
            try:
                if target.path is not None and target.path.suffix.lower() in {
                    ".yaml",
                    ".yml",
                }:
                    code_model = from_yaml(text)
                else:
                    code_model = from_json(text)
            except (OSError, ValueError, TypeError, ImportError) as exc:
                raise _UnlintableInput(str(exc)) from exc
            return check_code(code_model, checks=code_names, disabled_checks=ignored)

    elif args.circuit:
        circuit_names, dem_names, valid_override_checks = _resolve_circuit_selection(
            selected=selected,
            ignored=ignored,
            profile_obj=profile_obj,
            profile_name=profile_name,
        )
        circuit_contracts = _load_circuit_contracts(
            args.circuit_contracts, circuit_names
        )

        def lint(target: _Target) -> "emlint.Report":
            return _run_circuit_check(
                _read_target(target),
                circuit_names=circuit_names,
                dem_names=dem_names,
                ignored=ignored,
                profile_name=profile_name,
                run_context=run_context,
                allow_severity_downgrade=args.allow_severity_downgrade,
                dem_options=dem_options,
                circuit_contracts=circuit_contracts,
            )

    else:
        if profile_name == "leakage":
            _invalid_config(
                "profile 'leakage' requires --circuit (leakage checks run at "
                "the circuit layer; a DEM run would execute zero leakage checks)."
            )
        if selected is not None:
            names = list(selected)
        elif profile_obj is not None:
            names = _profile_names(profile_obj)
        else:
            names = list(DEFAULT_CHECKS)
        names = [name for name in names if not _is_ignored(name, ignored)]
        unknown = [
            name
            for name in names + ignored
            if name not in ALL_CHECKS and name not in CHECK_ALIASES
        ]
        if unknown:
            _invalid_config(
                f"Unknown check(s): {', '.join(dict.fromkeys(unknown))}. "
                f"Available: {', '.join(ALL_CHECKS)}."
            )
        checks = {name: _builtin(name) for name in names}
        # Resolve deprecated aliases as emlint.check() will: ignoring every
        # class of a selected check leaves nothing to run either.
        if not emlint._resolve_aliases(checks, ignored)[0]:
            _invalid_config(_NO_CHECKS_SELECTED)
        valid_override_checks = ALL_CHECKS

        if profile_obj is not None:
            canonical = {canonical_check_name(name) for name in checks}
            outside = sorted(canonical - set(profile_obj.enabled_checks))
            if outside and canonical != set(ALL_CHECKS):
                _invalid_config(
                    f"check(s) {', '.join(outside)} are outside profile "
                    f"{profile_name!r}; drop the profile or the explicit check "
                    "selection."
                )

        def lint(target: _Target) -> "emlint.Report":
            return _lint_dem_target(
                target,
                checks=checks,
                run_context=run_context,
                profile_name=profile_name,
                ignored=ignored,
                allow_severity_downgrade=args.allow_severity_downgrade,
            )

    overrides = _validate_overrides(
        configured_overrides,
        valid_override_checks,
        allow_downgrade=args.allow_severity_downgrade,
        profile_obj=profile_obj,
        run_context=run_context,
    )

    targets, multi = _expand_sources(
        args.sources,
        suffixes=(
            (".json", ".yaml", ".yml")
            if args.codes
            else ((".stim",) if args.circuit else (".dem",))
        ),
    )
    if args.localize is not None and multi:
        _invalid_config(
            "--localize pairs one circuit with one linted DEM; pass a single "
            "DEM source, not several files, a directory or a glob"
        )

    formatter = {
        "text": format_text,
        "json": format_json,
        "sarif": format_sarif,
    }[output_format]

    if not multi:
        # Single source: output and exit behavior are those of the
        # single-target CLI, unchanged.
        (target,) = targets
        try:
            report = lint(target)
        except _UnlintableInput as exc:
            print(f"emlint: unable to lint input: {exc}", file=sys.stderr)
            print("No static checks were run.", file=sys.stderr)
            # Machine-readable formats still get a document on standard
            # output, with the error entry a multi-target run records.
            outcome = _Outcome(target, 3, error=str(exc))
            if output_format == "json":
                _emit(
                    json.dumps(
                        {"source": target.label, "exit_code": 3, "error": str(exc)},
                        indent=2,
                    )
                )
            elif output_format == "sarif":
                _emit(_format_multi([outcome], "sarif", 3))
            sys.exit(3)
        _apply_overrides(report, overrides, where="")
        display_report = _display_report(report, severity)
        if args.localize is not None:
            # Exit-neutral report-layer diagnostic over the findings being
            # shown; it never touches results, so the exit code is unchanged.
            display_report.diagnostics["localization"] = _localization_diagnostic(
                args.localize,
                _read_target(target),
                display_report,
                dem_options,
                args.pairing_tolerance,
            )
        code = _exit_code(report, severity)
        output = formatter(display_report)
        if output_format == "sarif":
            output = _finish_single_sarif(output, target, code)
        _emit(output)
        sys.exit(code)

    outcomes: list[_Outcome] = []
    for target in targets:
        try:
            report = lint(target)
        except _UnlintableInput as exc:
            # One unlintable target never aborts the others, and is never
            # masked by them: it is disclosed and forces aggregate exit 3.
            print(
                f"emlint: unable to lint input {target.label}: {exc}",
                file=sys.stderr,
            )
            print(
                f"No static checks were run on {target.label}.",
                file=sys.stderr,
            )
            outcomes.append(_Outcome(target, 3, error=str(exc)))
            continue
        _apply_overrides(report, overrides, where=f" on {target.label}")
        outcomes.append(
            _Outcome(
                target,
                _exit_code(report, severity),
                report=_display_report(report, severity),
            )
        )

    code = aggregate_exit_code([o.exit_code for o in outcomes])
    _emit(_format_multi(outcomes, output_format, code))
    sys.exit(code)


if __name__ == "__main__":
    main()
