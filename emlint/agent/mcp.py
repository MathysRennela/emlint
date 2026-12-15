"""Lightweight MCP server for emlint.

A Model Context Protocol server over the stdio transport (newline-delimited
JSON-RPC 2.0), implemented with the standard library only, so it adds no
runtime dependency. Run it as ``emlint-mcp`` (or ``python -m
emlint.agent.mcp``) and register that command with an MCP client.

Every lint tool shells out to the ``emlint`` CLI of the same interpreter and
returns its stdout JSON report together with its exit code. The server never
recomputes a verdict or an exit code, so the ``0/1/2/3`` contract an agent
sees cannot drift from the CLI's:

- ``0`` all checks passed (skips allowed; see ``any_skipped``);
- ``1`` at least one ``error``-severity finding;
- ``2`` warnings only, or an ``inconclusive`` result;
- ``3`` unlintable input or invalid configuration — no checks ran, so "no
  findings" carries no evidence.

A tool error (``isError``) carries no exit code and no verdict: it is returned
for invalid or unknown arguments, for a ``path`` outside the server root, and for
a lint killed by the per-call timeout (``emlint-mcp --timeout SECONDS``, default
120) or by a signal.

Limits on what one call can reach:

- a ``path`` must resolve (symbolic links followed) to a file under the server
  root (``emlint-mcp --root DIR``, default: the working directory the server
  was started in). A path outside it is refused with the same message whether
  or not it exists, so the server is not an existence oracle for the rest of
  the file system;
- each lint subprocess gets an address-space limit (``emlint-mcp --memory-limit
  MIB``, default 4096; ``0`` disables it) on platforms that allow it (Linux). An input that expands
  past it exits ``3`` ("input too large to lint in available memory") instead
  of exhausting the host. Where the platform refuses the limit (macOS), the
  default run applies none and says so on standard error and in ``contract``,
  and an explicit ``--memory-limit`` exits ``3``.

Scope disclosed, not hidden: the DEM layer and the opt-in circuit layer
(``--circuit``, outside the stability promise) are exposed. The code layer runs only through the CLI
(``emlint check --codes``); no tool here runs it. DEM results carry stable
``DEM*`` rule IDs and failing ones a machine-readable ``cause`` tag; circuit
results carry ``CIRC*`` rule IDs (renumberable until v0.3.0). The ``contract``
tool says so explicitly instead of returning empty fields.
"""

from __future__ import annotations

import argparse
import importlib.metadata
import os
import json
import math
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO

PROTOCOL_VERSION = "2025-06-18"
SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
SERVER_NAME = "emlint"

# JSON-RPC 2.0 error codes.
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

EXIT_CODES = {
    "0": "All checks passed. Skipped checks are exit-neutral; read any_skipped.",
    "1": "At least one error-severity finding: a correctness bug in the input.",
    "2": "Warnings only, or at least one inconclusive result (missing context).",
    "3": (
        "Unlintable input or invalid configuration. No checks ran, so the "
        "absence of findings carries no evidence."
    ),
}

# Wall-clock limit for one lint subprocess. One pathological input (a DEM
# whose ``repeat`` blocks unroll to millions of instructions) would otherwise
# hang this single-threaded server. Set with ``emlint-mcp --timeout SECONDS``.
DEFAULT_TIMEOUT_SECONDS = 120.0
timeout_seconds = DEFAULT_TIMEOUT_SECONDS

# Address-space limit for one lint subprocess, in MiB (0: none). The timeout
# bounds time only: a short DEM whose ``repeat`` blocks expand past memory could
# exhaust the host before it fires. Set with ``emlint-mcp --memory-limit MIB``.
DEFAULT_MEMORY_LIMIT_MIB = 4096
memory_limit_mib = DEFAULT_MEMORY_LIMIT_MIB

# ``path`` arguments must resolve under this directory. Set with
# ``emlint-mcp --root DIR``; ``main`` defaults it to the working directory.
root_directory: Path | None = None

try:
    import resource
except ImportError:  # pragma: no cover - Windows
    resource = None  # type: ignore[assignment]

_SKILL_PATH = Path(__file__).with_name("SKILL.md")


class ToolError(Exception):
    """An invalid tool call, reported to the client as ``isError``."""


def _version() -> str:
    try:
        return importlib.metadata.version("emlint")
    except importlib.metadata.PackageNotFoundError:  # pragma: no cover
        return "unknown"


# ---------------------------------------------------------------------------
# Tool argument validation
# ---------------------------------------------------------------------------


def _reject_unknown_args(args: dict[str, Any], schema: dict[str, Any]) -> None:
    """Reject keys the tool's ``inputSchema`` does not declare.

    The allowed keys are read from the schema itself, so the check cannot
    drift from what ``tools/list`` advertises. A silently ignored key (for
    example ``check`` instead of ``only``) would run a battery the caller did
    not ask for and report it as their answer.
    """
    if schema.get("additionalProperties", True) is not False:
        return
    allowed = set(schema.get("properties", {}))
    unknown = sorted(k for k in args if k not in allowed)
    if unknown:
        raise ToolError(
            f"unknown argument(s): {', '.join(repr(k) for k in unknown)}; "
            f"allowed: {', '.join(sorted(allowed)) or 'none'}"
        )


def _str_arg(args: dict[str, Any], key: str, *, required: bool = False) -> str | None:
    value = args.get(key)
    if value is None:
        if required:
            raise ToolError(f"missing required argument {key!r}")
        return None
    if not isinstance(value, str):
        raise ToolError(f"argument {key!r} must be a string")
    return value


def _names_arg(args: dict[str, Any], key: str) -> list[str] | None:
    value = args.get(key)
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ToolError(f"argument {key!r} must be a list of check names")
    # The CLI receives the list joined with commas, so a name holding a comma
    # would silently become two names.
    with_comma = [v for v in value if "," in v]
    if with_comma:
        raise ToolError(
            f"argument {key!r} takes one check name per element; split "
            f"{with_comma[0]!r} into separate elements"
        )
    return value


def _context_args(args: dict[str, Any]) -> list[str]:
    context = args.get("context")
    if context is None:
        return []
    if not isinstance(context, dict):
        raise ToolError("argument 'context' must be an object of KEY: VALUE")
    out: list[str] = []
    for key, value in context.items():
        if isinstance(value, bool):
            text = "true" if value else "false"
        elif isinstance(value, (int, float, str)):
            text = str(value)
        elif isinstance(value, list) and all(
            isinstance(v, (int, float)) and not isinstance(v, bool) for v in value
        ):
            text = ",".join(str(v) for v in value)
        else:
            raise ToolError(
                f"context value for {key!r} must be a string, number, boolean, "
                "or list of numbers"
            )
        out += ["--context", f"{key}={text}"]
    return out


# ---------------------------------------------------------------------------
# CLI invocation
# ---------------------------------------------------------------------------


def _confined_path(source: str) -> str:
    """Resolve *source* and require a file under the server root.

    Containment is checked before existence, so a path outside the root gets
    the same error whether or not it exists. ``..`` is collapsed lexically
    before symbolic links are resolved: otherwise ``outside/link/../..``
    would climb from the link's target, and whether such a path is refused
    would reveal that a path outside the root is a symbolic link.
    """
    root = (root_directory or Path.cwd()).resolve()
    try:
        lexical = os.path.abspath(Path(source).expanduser())
        resolved = Path(lexical).resolve()
    except (OSError, ValueError, RuntimeError):
        # A null byte, a lone surrogate, an over-long name or a link loop.
        raise ToolError(f"invalid path: {source!r}") from None
    if not resolved.is_relative_to(root):
        raise ToolError(
            f"path is outside the server root {root}; pass the text instead, or "
            "start emlint-mcp with --root DIR"
        )
    try:
        is_file = resolved.is_file()
    except OSError as exc:  # an unreadable directory inside the root
        raise ToolError(f"cannot read {source}: {exc.strerror or exc}") from None
    if not is_file:
        raise ToolError(f"no such file: {source}")
    return str(resolved)


def _limit_memory() -> None:  # pragma: no cover - runs in the child process
    """Cap the lint subprocess's address space (``preexec_fn``)."""
    assert resource is not None
    limit = memory_limit_mib * 1024 * 1024
    _, hard = resource.getrlimit(resource.RLIMIT_AS)
    if hard != resource.RLIM_INFINITY:
        limit = min(limit, hard)  # a soft limit may not exceed the hard one
    resource.setrlimit(resource.RLIMIT_AS, (limit, limit))


_limit_probe: bool | None = None


def _memory_limit_works() -> bool:
    """Whether this platform lets a child process take the address-space cap.

    Some platforms (macOS) refuse ``setrlimit(RLIMIT_AS)``, which makes every
    lint subprocess fail to start. One throwaway child finds out; the answer is
    cached.
    """
    global _limit_probe
    if _limit_probe is None:
        if resource is None or os.name != "posix":
            _limit_probe = False
        else:
            try:
                subprocess.run(
                    [sys.executable, "-c", "pass"],
                    capture_output=True,
                    check=False,
                    timeout=60,
                    preexec_fn=_limit_memory,
                )
                _limit_probe = True
            except (subprocess.SubprocessError, OSError):
                # A child that dies under the limit is not an exception here;
                # only a failed ``preexec_fn`` is.
                _limit_probe = False
    return _limit_probe


def _memory_limit_applies() -> bool:
    return memory_limit_mib > 0 and _memory_limit_works()


def _run_cli(
    source: str, *, is_text: bool, suffix: str, extra: list[str]
) -> dict[str, Any]:
    """Run ``emlint check`` and return ``{exit_code, report, stderr}``.

    Raw text is written to a temporary file so it is never mistaken for a path
    and never hits OS path-length limits. The working directory is a fresh
    temporary directory holding an empty ``pyproject.toml``: the CLI reads the
    nearest ``pyproject.toml`` walking up from its working directory, so
    without it a file in a parent of the temporary directory (for example a
    world-writable ``/tmp``) would configure every lint. No unrelated
    ``[tool.emlint]`` settings apply.
    """
    with tempfile.TemporaryDirectory(prefix="emlint-mcp-") as tmp:
        (Path(tmp) / "pyproject.toml").write_text("", encoding="utf-8")
        if is_text:
            target = Path(tmp) / f"input{suffix}"
            target.write_text(source, encoding="utf-8")
            path = str(target)
        else:
            path = _confined_path(source)
        cmd = [sys.executable, "-m", "emlint.cli", "check", path, "--format", "json"]
        try:
            proc = subprocess.run(
                cmd + extra,
                capture_output=True,
                text=True,
                cwd=tmp,
                check=False,
                timeout=timeout_seconds,
                preexec_fn=_limit_memory if _memory_limit_applies() else None,
            )
        except subprocess.TimeoutExpired:
            # subprocess.run has already killed the child. No exit code is
            # returned: 0/1/2 would read as a verdict and 3 as a bad input.
            raise ToolError(
                f"lint timed out after {timeout_seconds:g} s; no verdict. The "
                "subprocess was killed. Raise emlint-mcp --timeout or run the "
                "emlint CLI directly."
            ) from None
    if proc.returncode < 0:
        # Killed by a signal (for example an allocation failure inside Stim
        # under the memory limit). No exit code: it would read as a verdict.
        raise ToolError(
            f"lint subprocess was killed by signal {-proc.returncode}; no "
            "verdict. Raise emlint-mcp --memory-limit or run the emlint CLI "
            "directly."
        )
    report: Any = None
    if proc.stdout.strip():
        try:
            report = json.loads(proc.stdout)
        except json.JSONDecodeError:
            report = proc.stdout
    return {
        "exit_code": proc.returncode,
        "exit_meaning": EXIT_CODES.get(str(proc.returncode), "unexpected exit code"),
        "report": report,
        "stderr": proc.stderr.strip(),
    }


def _source(args: dict[str, Any], text_key: str) -> tuple[str, bool]:
    text = _str_arg(args, text_key)
    path = _str_arg(args, "path")
    if (text is None) == (path is None):
        raise ToolError(f"pass exactly one of {text_key!r} or 'path'")
    if text is not None:
        return text, True
    assert path is not None
    return path, False


def _selection_args(args: dict[str, Any]) -> list[str]:
    extra: list[str] = []
    only = _names_arg(args, "only")
    ignore = _names_arg(args, "ignore")
    if only is not None:
        extra += ["--only", ",".join(only)]
    if ignore is not None:
        extra += ["--ignore", ",".join(ignore)]
    profile = _str_arg(args, "profile")
    if profile is not None:
        extra += ["--profile", profile]
    severity = _str_arg(args, "severity")
    if severity is not None:
        if severity not in {"error", "warning", "info"}:
            raise ToolError("severity must be one of: error, warning, info")
        extra += ["--severity", severity]
    return extra + _context_args(args)


def tool_check_dem(args: dict[str, Any]) -> dict[str, Any]:
    source, is_text = _source(args, "dem")
    return _run_cli(source, is_text=is_text, suffix=".dem", extra=_selection_args(args))


def tool_check_circuit(args: dict[str, Any]) -> dict[str, Any]:
    source, is_text = _source(args, "circuit")
    return _run_cli(
        source,
        is_text=is_text,
        suffix=".stim",
        extra=["--circuit", *_selection_args(args)],
    )


def tool_list_checks(args: dict[str, Any]) -> dict[str, Any]:
    from emlint.checks import ALL_CHECKS, CHECK_SPECS, DEFAULT_CHECKS
    from emlint.profiles import _DETERMINISTIC_CHECKS, PROFILES

    checks = []
    for name, fn in ALL_CHECKS.items():
        doc = (fn.__doc__ or "").strip().splitlines()
        checks.append(
            {
                "name": name,
                "summary": doc[0] if doc else "",
                "default": name in DEFAULT_CHECKS,
                "deterministic": name in _DETERMINISTIC_CHECKS,
                "level": CHECK_SPECS[name].level,
                "judges": CHECK_SPECS[name].hypothesis or CHECK_SPECS[name].consumer,
                "profiles": sorted(
                    p for p, prof in PROFILES.items() if name in prof.enabled_checks
                ),
            }
        )
    circuit_checks: list[str] = []
    try:
        from emlint.circuits import CIRCUIT_CHECKS

        circuit_checks = sorted(CIRCUIT_CHECKS)
    except ImportError:  # pragma: no cover - circuits ship with core today
        pass
    return {
        "dem_checks": checks,
        "circuit_checks": circuit_checks,
        "profiles": {p: prof.description for p, prof in PROFILES.items()},
    }


def tool_contract(args: dict[str, Any]) -> dict[str, Any]:
    return {
        "emlint_version": _version(),
        "exit_codes": EXIT_CODES,
        "report_fields": {
            "all_passed": "True if no verdict failed; skips do not fail.",
            "any_skipped": "True if any check returned skipped/inconclusive.",
            "is_vacuous": (
                "True if the DEM has no error mechanisms: every mechanism-level "
                "check audited nothing, so a green report certifies nothing. "
                "Treat like exit 3: no evidence."
            ),
            "has_errors": "Error-severity verdict failures exist (exit 1).",
            "has_inconclusive": "An inconclusive result exists (exit 2).",
            "results[].status": "verdict | skipped | inconclusive",
            "results[].severity": "error | warning | info",
            "results[].counter_example_data": (
                "Structured witness; contractual per-check keys (docs/checks.md)."
            ),
            "results[].hint": "Remediation hypothesis, never a root-cause verdict.",
            "results[].rule_id": (
                "Rule ID: DEM* for DEM checks (stable), CIRC* for circuit checks "
                "(renumberable until v0.3.0), QEC* for code checks."
            ),
            "results[].counter_example_data.cause": (
                "Stable machine-readable cause tag on failing DEM-check results "
                "(docs/checks.md)."
            ),
        },
        "layers": {
            "dem": "shipped (check_dem)",
            "circuit": "opt-in (check_circuit); not a stable API",
            "code": ("shipped in the CLI (emlint check --codes); no MCP tool runs it"),
        },
        "not_yet_available": {
            "code_tool": "No MCP tool runs the code layer; use the CLI "
            "(emlint check --codes).",
        },
        "tool_errors": {
            "meaning": (
                "isError=true means no lint ran to completion: there is no "
                "exit_code and no verdict."
            ),
            "unknown_arguments": (
                "Arguments a tool's inputSchema does not declare are rejected, "
                "never ignored."
            ),
            "timeout": (
                f"Each lint is killed after {timeout_seconds:g} s (emlint-mcp "
                "--timeout SECONDS; default "
                f"{DEFAULT_TIMEOUT_SECONDS:g}) and reported as 'lint timed out "
                "after N s; no verdict'."
            ),
            "path_root": (
                "A path argument must resolve to a file under "
                f"{(root_directory or Path.cwd()).resolve()} (emlint-mcp --root "
                "DIR; default: the server's working directory); otherwise it is "
                "refused, whether or not the file exists."
            ),
            "memory_limit": (
                f"Each lint subprocess is limited to {memory_limit_mib} MiB of "
                "address space (emlint-mcp --memory-limit MIB; default "
                f"{DEFAULT_MEMORY_LIMIT_MIB}); an input that needs more exits 3, "
                "and a lint killed by a signal is a tool error with no verdict."
                if _memory_limit_applies()
                else "No memory limit is applied to the lint subprocess "
                "(disabled with --memory-limit 0, or this platform does not allow "
                "an address-space limit on a subprocess, as on macOS)."
            ),
        },
        "documentation": "docs/agent-integration.md",
    }


_SELECTION_PROPS: dict[str, Any] = {
    "profile": {
        "type": "string",
        "description": "Named profile: strict-dem, graphlike, surface-code, "
        "subsystem-code; with a circuit source also surface-code-circuit, "
        "strict-dem-circuit, leakage.",
    },
    "context": {
        "type": "object",
        "description": "Applicability metadata, e.g. "
        '{"circuit_role": "memory", "complete_syndrome": true}.',
    },
    "only": {"type": "array", "items": {"type": "string"}},
    "ignore": {"type": "array", "items": {"type": "string"}},
    "severity": {"type": "string", "enum": ["error", "warning", "info"]},
}

TOOLS: dict[str, tuple[Callable[[dict[str, Any]], dict[str, Any]], dict[str, Any]]] = {
    "check_dem": (
        tool_check_dem,
        {
            "description": (
                "Lint a Stim detector error model. Returns the CLI's JSON report "
                "and its exit code (0 pass, 1 error, 2 warnings/inconclusive, "
                "3 unlintable: no evidence). Pass the DEM text or a file path."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "dem": {"type": "string", "description": "Raw DEM text."},
                    "path": {"type": "string", "description": "Path to a .dem."},
                    **_SELECTION_PROPS,
                },
                "additionalProperties": False,
            },
        },
    ),
    "check_circuit": (
        tool_check_circuit,
        {
            "description": (
                "Opt-in: lint a Stim circuit (emlint check --circuit): circuit "
                "checks, plus the DEM battery on its derived DEM. Same exit "
                "contract as check_dem."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "circuit": {"type": "string", "description": "Raw circuit."},
                    "path": {"type": "string", "description": "Path to a .stim."},
                    **_SELECTION_PROPS,
                },
                "additionalProperties": False,
            },
        },
    ),
    "list_checks": (
        tool_list_checks,
        {
            "description": "List the production DEM checks, circuit checks, and "
            "profiles.",
            "inputSchema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
    ),
    "contract": (
        tool_contract,
        {
            "description": "The machine-readable contract: exit codes, report "
            "fields (including is_vacuous), shipped layers, and what is not yet "
            "available.",
            "inputSchema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
    ),
}


# ---------------------------------------------------------------------------
# JSON-RPC / MCP plumbing
# ---------------------------------------------------------------------------


def _result(msg_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _tool_error(msg_id: Any, text: str) -> dict[str, Any]:
    return _result(
        msg_id, {"content": [{"type": "text", "text": text}], "isError": True}
    )


def handle(message: Any) -> dict[str, Any] | None:
    """Handle one JSON-RPC message; return the response (None for notifications)."""
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return _error(None, INVALID_REQUEST, "not a JSON-RPC 2.0 message")
    method = message.get("method")
    msg_id = message.get("id")
    is_notification = "id" not in message
    if not isinstance(method, str):
        return None if is_notification else _error(msg_id, INVALID_REQUEST, "no method")
    params = message.get("params", {})
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return _error(msg_id, INVALID_PARAMS, "params must be an object")

    if method == "initialize":
        requested = params.get("protocolVersion")
        version = (
            requested if requested in SUPPORTED_PROTOCOL_VERSIONS else PROTOCOL_VERSION
        )
        return _result(
            msg_id,
            {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": _version()},
                "instructions": (
                    "Lint Stim DEMs with check_dem; branch on exit_code. Exit 3 "
                    "and is_vacuous=true both mean no evidence; so does a tool "
                    "error (isError), e.g. a timeout. Call contract for the "
                    "full machine-readable contract."
                ),
            },
        )
    if is_notification:
        return None  # notifications/initialized, cancellations, ...
    if method == "ping":
        return _result(msg_id, {})
    if method == "tools/list":
        return _result(
            msg_id,
            {"tools": [{"name": name, **spec} for name, (_, spec) in TOOLS.items()]},
        )
    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments", {})
        if arguments is None:
            arguments = {}
        if not isinstance(name, str) or name not in TOOLS:
            return _error(msg_id, INVALID_PARAMS, f"unknown tool {name!r}")
        if not isinstance(arguments, dict):
            return _error(msg_id, INVALID_PARAMS, "arguments must be an object")
        fn, spec = TOOLS[name]
        try:
            _reject_unknown_args(arguments, spec["inputSchema"])
            payload = fn(arguments)
        except ToolError as exc:
            return _tool_error(msg_id, str(exc))
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            # For example text the file system cannot encode (a lone
            # surrogate), or a memory limit the child cannot set.
            return _tool_error(
                msg_id, f"could not run the lint: {type(exc).__name__}: {exc}"
            )
        return _result(
            msg_id,
            {
                "content": [{"type": "text", "text": json.dumps(payload, indent=2)}],
                "structuredContent": payload,
                "isError": False,
            },
        )
    return _error(msg_id, METHOD_NOT_FOUND, f"unknown method {method!r}")


def serve(stdin: TextIO, stdout: TextIO) -> None:
    """Serve newline-delimited JSON-RPC messages until stdin closes."""
    for line in stdin:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            response: dict[str, Any] | None = _error(None, PARSE_ERROR, str(exc))
        else:
            try:
                response = handle(message)
            except Exception as exc:  # one bad request must not stop the server
                msg_id = message.get("id") if isinstance(message, dict) else None
                response = _error(
                    msg_id, INTERNAL_ERROR, f"{type(exc).__name__}: {exc}"
                )
        if response is not None:
            stdout.write(json.dumps(response) + "\n")
            stdout.flush()


def install_skill(directory: str) -> Path:
    """Copy the bundled agent skill to ``DIRECTORY/emlint/SKILL.md``."""
    target_dir = Path(directory).expanduser() / "emlint"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / "SKILL.md"
    shutil.copyfile(_SKILL_PATH, target)
    return target


def _positive_seconds(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        value = math.nan
    if not (math.isfinite(value) and value > 0):
        raise argparse.ArgumentTypeError(
            f"must be a positive, finite number of seconds, got {text!r}"
        )
    return value


_MAX_MEMORY_LIMIT_MIB = 2**40  # 2**60 bytes: setrlimit takes 64-bit values


def _non_negative_mib(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        value = -1
    if not 0 <= value <= _MAX_MEMORY_LIMIT_MIB:
        raise argparse.ArgumentTypeError(
            "must be a non-negative whole number of MiB (0: no limit) of at "
            f"most {_MAX_MEMORY_LIMIT_MIB}, got {text!r}"
        )
    return value


def _directory(text: str) -> Path:
    path = Path(text).expanduser().resolve()
    if not path.is_dir():
        raise argparse.ArgumentTypeError(f"not a directory: {text!r}")
    return path


def main(argv: list[str] | None = None) -> None:
    global timeout_seconds, memory_limit_mib, root_directory
    # Usage errors exit 3 (invalid configuration), like every emlint command.
    from emlint.cli import _ArgumentParser

    parser = _ArgumentParser(
        prog="emlint-mcp",
        description="emlint MCP server (stdio) and coding-agent skill installer.",
    )
    parser.add_argument(
        "--install-skill",
        metavar="DIR",
        help="Copy the emlint agent skill to DIR/emlint/SKILL.md and exit, e.g. "
        "~/.claude/skills or .agents/skills.",
    )
    parser.add_argument(
        "--print-skill", action="store_true", help="Print the agent skill and exit."
    )
    parser.add_argument(
        "--timeout",
        type=_positive_seconds,
        default=DEFAULT_TIMEOUT_SECONDS,
        metavar="SECONDS",
        help="Kill a lint subprocess after SECONDS and report a tool error with "
        f"no verdict (default: {DEFAULT_TIMEOUT_SECONDS:g}).",
    )
    parser.add_argument(
        "--memory-limit",
        type=_non_negative_mib,
        default=None,
        metavar="MIB",
        help="Address-space limit of a lint subprocess in MiB; 0 disables it "
        f"(default: {DEFAULT_MEMORY_LIMIT_MIB}, where the platform allows it; "
        "Linux). Where it does not (macOS), an explicit value exits 3.",
    )
    parser.add_argument(
        "--root",
        type=_directory,
        default=None,
        metavar="DIR",
        help="Directory that path arguments must resolve under (default: the "
        "working directory).",
    )
    args = parser.parse_args(argv)
    timeout_seconds = args.timeout
    memory_limit_mib = (
        DEFAULT_MEMORY_LIMIT_MIB if args.memory_limit is None else args.memory_limit
    )
    root_directory = args.root if args.root is not None else Path.cwd().resolve()
    if args.print_skill:
        print(_SKILL_PATH.read_text(encoding="utf-8"), end="")
        return
    if args.install_skill is not None:
        print(install_skill(args.install_skill))
        return
    if memory_limit_mib > 0 and not _memory_limit_works():
        if args.memory_limit is not None:
            # Asked for explicitly: do not silently run without it.
            print(
                "emlint-mcp: --memory-limit is not supported on this platform "
                "(it refuses an address-space limit on a subprocess); pass "
                "--memory-limit 0 to run without one.",
                file=sys.stderr,
            )
            raise SystemExit(3)
        print(
            "emlint-mcp: no memory limit is applied: this platform refuses an "
            "address-space limit on a subprocess. A huge input can exhaust "
            "memory; the timeout still applies.",
            file=sys.stderr,
        )
    serve(sys.stdin, sys.stdout)


if __name__ == "__main__":
    main()
