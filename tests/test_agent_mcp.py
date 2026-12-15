"""End-to-end smoke tests for the emlint MCP server and agent skill.

The server is launched as a real subprocess (``python -m emlint.agent.mcp``)
speaking newline-delimited JSON-RPC over stdio, exactly as an MCP client
would. Exit codes returned by the lint tools are compared with the CLI's.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from emlint.agent import mcp

CLEAN = "error(0.1) D0 L0\n"  # detectable, covered: exit 0
ERROR = "error(0.1) L0\n"  # undetectable logical error: exit 1
WARNING = (
    "error(0.1) D0 L0\nerror(0.2) D0 D0 D0 L0\n"  # duplicates (repeated target): exit 2
)
UNPARSEABLE = "this is not a DEM\n"  # exit 3
VACUOUS = "detector D0\nlogical_observable L0\n"  # no mechanisms


class _Server:
    def __init__(
        self, extra: list[str] | None = None, root: Path | None = None
    ) -> None:
        self.root = root
        if root is not None:
            extra = [*(extra or []), "--root", str(root)]
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "emlint.agent.mcp", *(extra or [])],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        self.next_id = 0

    def request(self, method: str, params: dict | None = None) -> dict:
        self.next_id += 1
        msg = {"jsonrpc": "2.0", "id": self.next_id, "method": method}
        if params is not None:
            msg["params"] = params
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()
        response = json.loads(self.proc.stdout.readline())
        assert response["id"] == self.next_id
        return response

    def notify(self, method: str) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": method}) + "\n")
        self.proc.stdin.flush()

    def call(self, name: str, arguments: dict) -> dict:
        return self.request("tools/call", {"name": name, "arguments": arguments})[
            "result"
        ]

    def close(self) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.close()
        self.proc.wait(timeout=30)
        assert self.proc.stdout is not None
        self.proc.stdout.close()


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    srv = _Server(root=tmp_path_factory.mktemp("mcp-root"))
    init = srv.request(
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "0"},
        },
    )
    assert init["result"]["serverInfo"]["name"] == "emlint"
    srv.notify("notifications/initialized")
    yield srv
    srv.close()


def _cli_exit(text: str, tmp_path: Path, *extra: str) -> int:
    path = tmp_path / "x.dem"
    path.write_text(text)
    return subprocess.run(
        [sys.executable, "-m", "emlint.cli", "check", str(path), *extra],
        capture_output=True,
        cwd=tmp_path,
        check=False,
    ).returncode


# ---------------------------------------------------------------------------
# Protocol
# ---------------------------------------------------------------------------


def test_initialize_negotiates_protocol_and_tools(server):
    tools = server.request("tools/list")["result"]["tools"]
    assert {t["name"] for t in tools} == {
        "check_dem",
        "check_circuit",
        "list_checks",
        "contract",
    }
    for tool in tools:
        assert tool["inputSchema"]["type"] == "object"


def test_ping(server):
    assert server.request("ping")["result"] == {}


def test_unknown_method_is_a_jsonrpc_error(server):
    assert server.request("nope")["error"]["code"] == mcp.METHOD_NOT_FOUND


def test_unknown_tool_is_invalid_params(server):
    resp = server.request("tools/call", {"name": "nope", "arguments": {}})
    assert resp["error"]["code"] == mcp.INVALID_PARAMS


def test_unsupported_protocol_version_falls_back_to_latest():
    resp = mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert resp is not None
    assert resp["result"]["protocolVersion"] == mcp.PROTOCOL_VERSION


def test_malformed_line_is_a_parse_error():
    out = io.StringIO()
    mcp.serve(io.StringIO("{not json\n\n"), out)
    assert json.loads(out.getvalue())["error"]["code"] == mcp.PARSE_ERROR


def test_notifications_get_no_response():
    assert mcp.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None


def test_non_jsonrpc_message_is_invalid_request():
    resp = mcp.handle({"id": 1, "method": "ping"})
    assert resp is not None and resp["error"]["code"] == mcp.INVALID_REQUEST


# ---------------------------------------------------------------------------
# The 0/1/2/3 exit contract, end to end
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, expected",
    [(CLEAN, 0), (ERROR, 1), (WARNING, 2), (UNPARSEABLE, 3)],
    ids=["exit0", "exit1", "exit2", "exit3"],
)
def test_check_dem_exit_codes_match_the_cli(server, tmp_path, text, expected):
    result = server.call("check_dem", {"dem": text})
    payload = result["structuredContent"]
    assert result["isError"] is False
    assert payload["exit_code"] == expected == _cli_exit(text, tmp_path)
    assert payload["exit_meaning"] == mcp.EXIT_CODES[str(expected)]
    if expected == 3:
        # The CLI's single-target error entry: no results, no verdict.
        assert payload["report"]["exit_code"] == 3
        assert "results" not in payload["report"]
        assert "unable to lint input" in payload["stderr"]
    else:
        assert payload["report"]["has_errors"] is (expected == 1)
    # The text content carries the same payload for clients without
    # structured-content support.
    assert json.loads(result["content"][0]["text"]) == payload


def test_check_dem_exposes_is_vacuous(server):
    payload = server.call("check_dem", {"dem": VACUOUS})["structuredContent"]
    assert payload["report"]["is_vacuous"] is True


def test_check_dem_by_path_and_options(server, tmp_path):
    path = server.root / "w.dem"
    path.write_text(WARNING)
    plain = server.call("check_dem", {"path": str(path)})["structuredContent"]
    filtered = server.call("check_dem", {"path": str(path), "severity": "error"})[
        "structuredContent"
    ]
    assert plain["exit_code"] == 2
    assert (
        filtered["exit_code"]
        == 0
        == _cli_exit(WARNING, tmp_path, "--severity", "error")
    )


def test_check_dem_context_and_profile_reach_the_cli(server):
    payload = server.call(
        "check_dem",
        {
            "dem": CLEAN,
            "profile": "strict-dem",
            "context": {"circuit_role": "memory", "complete_syndrome": True},
        },
    )["structuredContent"]
    assert payload["report"]["profile"] == "strict-dem"
    assert payload["report"]["context"]["complete_syndrome"] is True


def test_invalid_configuration_is_exit_3(server):
    payload = server.call("check_dem", {"dem": CLEAN, "profile": "no-such"})[
        "structuredContent"
    ]
    assert payload["exit_code"] == 3


def test_only_and_ignore(server):
    payload = server.call(
        "check_dem", {"dem": WARNING, "only": ["duplicates", "detectability"]}
    )["structuredContent"]
    assert {r["name"] for r in payload["report"]["results"]} == {
        "duplicates",
        "detectability",
    }
    payload = server.call("check_dem", {"dem": WARNING, "ignore": ["duplicates"]})[
        "structuredContent"
    ]
    assert payload["exit_code"] == 0


def test_long_raw_text_is_never_read_as_a_path(server):
    text = "".join(f"error(0.1) D{i} L0\n" for i in range(200))
    assert server.call("check_dem", {"dem": text})["structuredContent"][
        "exit_code"
    ] in {0, 2}


@pytest.mark.parametrize(
    "arguments, message",
    [
        ({}, "pass exactly one of 'dem' or 'path'"),
        ({"dem": CLEAN, "path": "x.dem"}, "pass exactly one"),
        ({"dem": 3}, "must be a string"),
        ({"path": "/definitely/not/here.dem"}, "outside the server root"),
        ({"dem": CLEAN, "only": "duplicates"}, "list of check names"),
        ({"dem": CLEAN, "context": [1]}, "must be an object"),
        ({"dem": CLEAN, "context": {"k": {"x": 1}}}, "context value"),
        ({"dem": CLEAN, "severity": "fatal"}, "severity must be one of"),
    ],
)
def test_invalid_arguments_are_tool_errors(server, arguments, message):
    result = server.call("check_dem", arguments)
    assert result["isError"] is True
    assert message in result["content"][0]["text"]


def test_check_circuit(server):
    import stim

    circuit = stim.Circuit.generated(
        "repetition_code:memory",
        distance=3,
        rounds=2,
        after_clifford_depolarization=0.01,
    )
    payload = server.call("check_circuit", {"circuit": str(circuit)})[
        "structuredContent"
    ]
    assert payload["report"]["context"]["input_kind"] == "circuit"
    assert payload["exit_code"] in {0, 2}


# ---------------------------------------------------------------------------
# Discovery tools
# ---------------------------------------------------------------------------


def test_list_checks_matches_the_registry(server):
    from emlint.checks import ALL_CHECKS, DEFAULT_CHECKS

    payload = server.call("list_checks", {})["structuredContent"]
    names = [c["name"] for c in payload["dem_checks"]]
    assert names == list(ALL_CHECKS)
    for check in payload["dem_checks"]:
        assert check["default"] == (check["name"] in DEFAULT_CHECKS)
    by_name = {c["name"]: c for c in payload["dem_checks"]}
    assert by_name["detectability"]["deterministic"] is True
    assert by_name["duplicates"]["deterministic"] is False
    assert by_name["detectability"]["level"] == "intent"
    assert "complete_syndrome" in by_name["detectability"]["judges"]
    assert by_name["sensitivity"]["level"] == "semantic"
    assert by_name["sensitivity"]["judges"] is None
    assert "strict-dem" in payload["profiles"]


def test_contract_discloses_exit_codes_and_missing_features(server):
    payload = server.call("contract", {})["structuredContent"]
    assert set(payload["exit_codes"]) == {"0", "1", "2", "3"}
    assert "is_vacuous" in payload["report_fields"]
    assert payload["layers"]["code"].startswith("shipped in the CLI")
    assert "results[].rule_id" in payload["report_fields"]
    assert set(payload["not_yet_available"]) == {"code_tool"}


# ---------------------------------------------------------------------------
# Installable skill
# ---------------------------------------------------------------------------


def test_skill_has_valid_front_matter():
    text = (Path(mcp.__file__).with_name("SKILL.md")).read_text()
    assert text.startswith("---\nname: emlint\ndescription: ")
    assert "| `3` |" in text and "is_vacuous" in text


def test_install_skill(tmp_path):
    proc = subprocess.run(
        [sys.executable, "-m", "emlint.agent.mcp", "--install-skill", str(tmp_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    target = tmp_path / "emlint" / "SKILL.md"
    assert proc.stdout.strip() == str(target)
    assert target.read_text() == Path(mcp.__file__).with_name("SKILL.md").read_text()


def test_print_skill():
    proc = subprocess.run(
        [sys.executable, "-m", "emlint.agent.mcp", "--print-skill"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc.stdout.startswith("---\nname: emlint")


def test_console_script_is_declared():
    text = (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text()
    assert 'emlint-mcp = "emlint.agent.mcp:main"' in text
    assert '"agent/SKILL.md"' in text


def test_lint_ignores_a_pyproject_in_a_parent_of_the_temp_dir(tmp_path, monkeypatch):
    # The CLI reads the nearest pyproject.toml walking up from its working
    # directory. A file planted in a parent of the server's temporary
    # directory (a shared /tmp) must not configure the lint.
    import tempfile

    (tmp_path / "pyproject.toml").write_text(
        '[tool.emlint]\nignore = ["detectability"]\n', encoding="utf-8"
    )
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    result = mcp._run_cli(ERROR, is_text=True, suffix=".dem", extra=[])
    assert result["exit_code"] == 1
    assert result["report"]["has_errors"] is True


# ---------------------------------------------------------------------------
# Hardening: unknown arguments and the per-call timeout
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "tool, arguments, unknown",
    [
        ("check_dem", {"dem": ERROR, "check": ["distance"]}, "'check'"),
        ("check_circuit", {"circuit": "H 0\n", "dem": CLEAN}, "'dem'"),
        ("list_checks", {"verbose": True}, "'verbose'"),
        ("contract", {"x": 1, "y": 2}, "'x', 'y'"),
    ],
)
def test_unknown_arguments_are_rejected(server, tool, arguments, unknown):
    # A silently ignored key (``check`` instead of ``only``) would run the
    # default battery and return its verdict as the answer to another question.
    result = server.call(tool, arguments)
    assert result["isError"] is True
    text = result["content"][0]["text"]
    assert f"unknown argument(s): {unknown}" in text
    assert "structuredContent" not in result


def test_allowed_arguments_are_derived_from_the_input_schema():
    for name, (_, spec) in mcp.TOOLS.items():
        schema = spec["inputSchema"]
        assert schema["additionalProperties"] is False, name
        for key in schema["properties"]:
            mcp._reject_unknown_args({key: None}, schema)


def test_lint_timeout_is_a_tool_error_without_a_verdict():
    srv = _Server(["--timeout", "0.01"])
    try:
        result = srv.call("check_dem", {"dem": CLEAN})
        assert result["isError"] is True
        assert "structuredContent" not in result
        text = result["content"][0]["text"]
        assert "lint timed out after 0.01 s; no verdict" in text
        # The server survives the killed subprocess and keeps answering.
        assert srv.request("ping")["result"] == {}
        contract = srv.call("contract", {})["structuredContent"]
        assert "after 0.01 s" in contract["tool_errors"]["timeout"]
    finally:
        srv.close()


def test_default_timeout_is_finite():
    assert 0 < mcp.DEFAULT_TIMEOUT_SECONDS < float("inf")


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "soon"])
def test_timeout_option_rejects_non_positive_values(value, capsys):
    with pytest.raises(SystemExit) as exc:
        mcp.main(["--timeout", value, "--print-skill"])
    assert exc.value.code != 0
    assert "positive, finite number of seconds" in capsys.readouterr().err


def test_contract_and_skill_disclose_tool_errors(server):
    errors = server.call("contract", {})["structuredContent"]["tool_errors"]
    assert "rejected" in errors["unknown_arguments"]
    assert "no verdict" in errors["timeout"]
    skill = Path(mcp.__file__).with_name("SKILL.md").read_text()
    assert "Unknown arguments are rejected" in skill
    assert "--timeout SECONDS" in skill and "no verdict" in skill


@pytest.mark.parametrize("argv", [["--timeout", "0"], ["--bogus"]])
def test_emlint_mcp_usage_errors_exit_3(argv):
    # Every emlint command maps usage errors to 3 (invalid configuration).
    with pytest.raises(SystemExit) as exc:
        mcp.main(argv)
    assert exc.value.code == 3


# ---------------------------------------------------------------------------
# Path confinement and memory limit
# ---------------------------------------------------------------------------


def test_path_outside_the_root_is_refused_whether_or_not_it_exists(server, tmp_path):
    outside = tmp_path / "outside.dem"
    outside.write_text("root:x:0:0:root:/root:/bin/bash\n")
    texts = []
    for path in (outside, tmp_path / "missing.dem"):
        result = server.call("check_dem", {"path": str(path)})
        assert result["isError"] is True
        assert "structuredContent" not in result
        texts.append(result["content"][0]["text"])
    # Same message for an existing and a missing file: no existence oracle,
    # and the file's content is never parsed or echoed.
    assert texts[0] == texts[1]
    assert "outside the server root" in texts[0]
    assert "root:x" not in texts[0]


def test_symlink_out_of_the_root_is_refused(server, tmp_path):
    target = tmp_path / "secret.dem"
    target.write_text(CLEAN)
    link = server.root / "link.dem"
    link.symlink_to(target)
    result = server.call("check_dem", {"path": str(link)})
    assert result["isError"] is True
    assert "outside the server root" in result["content"][0]["text"]


def test_relative_path_and_missing_file_inside_the_root(server):
    (server.root / "sub").mkdir()
    (server.root / "sub" / "c.dem").write_text(CLEAN)
    inside = server.call("check_dem", {"path": str(server.root / "sub" / "c.dem")})
    assert inside["structuredContent"]["exit_code"] == 0
    dotted = server.call(
        "check_dem", {"path": str(server.root / "sub" / ".." / "sub" / "c.dem")}
    )
    assert dotted["structuredContent"]["exit_code"] == 0
    missing = server.call("check_dem", {"path": str(server.root / "nope.dem")})
    assert missing["isError"] is True
    assert "no such file" in missing["content"][0]["text"]


def test_root_defaults_to_the_working_directory(tmp_path):
    (tmp_path / "w.dem").write_text(WARNING)
    proc = subprocess.run(
        [sys.executable, "-m", "emlint.agent.mcp"],
        input=json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "check_dem", "arguments": {"path": "w.dem"}},
            }
        )
        + "\n",
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])},
        check=True,
        timeout=120,
    )
    result = json.loads(proc.stdout)["result"]
    assert result["structuredContent"]["exit_code"] == 2


@pytest.mark.skipif(
    not mcp._memory_limit_works(), reason="the platform refuses a memory limit"
)
def test_input_expanding_past_the_memory_limit_exits_3():
    # A short DEM whose repeat block unrolls past 300 MiB. Without the limit
    # it runs until the timeout and holds the memory; with it, the CLI's own
    # MemoryError handling reports exit 3 (unlintable, no evidence).
    dem = (
        "repeat 3000000 {\n error(0.1) D0 D1 L0\n detector D0\n shift_detectors 1\n}\n"
    )
    srv = _Server(["--memory-limit", "300"])
    try:
        payload = srv.call("check_dem", {"dem": dem})["structuredContent"]
        assert payload["exit_code"] == 3
        assert "too large to lint in available memory" in payload["stderr"]
        assert payload["report"]["exit_code"] == 3
        assert "results" not in payload["report"]
        assert srv.request("ping")["result"] == {}
    finally:
        srv.close()


def test_a_lint_killed_by_a_signal_is_a_tool_error(monkeypatch):
    def killed(*args, **kwargs):
        return subprocess.CompletedProcess(args[0], -9, stdout="", stderr="")

    monkeypatch.setattr(mcp, "_memory_limit_works", lambda: True)
    monkeypatch.setattr(mcp.subprocess, "run", killed)
    with pytest.raises(mcp.ToolError, match="killed by signal 9; no verdict"):
        mcp.tool_check_dem({"dem": CLEAN})


def test_memory_limit_is_passed_to_the_subprocess(monkeypatch):
    seen = {}

    def fake_run(*args, **kwargs):
        seen["preexec_fn"] = kwargs.get("preexec_fn")
        return subprocess.CompletedProcess(args[0], 0, stdout="{}", stderr="")

    monkeypatch.setattr(mcp.subprocess, "run", fake_run)
    monkeypatch.setattr(mcp, "memory_limit_mib", 512)
    monkeypatch.setattr(mcp, "_memory_limit_works", lambda: True)
    mcp.tool_check_dem({"dem": CLEAN})
    assert seen["preexec_fn"] is mcp._limit_memory
    monkeypatch.setattr(mcp, "_memory_limit_works", lambda: False)
    mcp.tool_check_dem({"dem": CLEAN})
    assert seen["preexec_fn"] is None
    monkeypatch.setattr(mcp, "_memory_limit_works", lambda: True)
    monkeypatch.setattr(mcp, "memory_limit_mib", 0)
    mcp.tool_check_dem({"dem": CLEAN})
    assert seen["preexec_fn"] is None


def test_contract_discloses_the_root_and_the_memory_limit(server):
    errors = server.call("contract", {})["structuredContent"]["tool_errors"]
    assert str(server.root.resolve()) in errors["path_root"]
    if mcp._memory_limit_works():
        assert f"{mcp.DEFAULT_MEMORY_LIMIT_MIB} MiB" in errors["memory_limit"]
    else:
        assert "No memory limit is applied" in errors["memory_limit"]


@pytest.mark.parametrize(
    "argv, message",
    [
        (["--memory-limit", "-1"], "non-negative whole number of MiB"),
        (["--memory-limit", "lots"], "non-negative whole number of MiB"),
        # Regression: setrlimit overflowed on the first lint.
        (["--memory-limit", "99999999999999"], "of at most 1099511627776"),
        (["--root", "/definitely/not/a/dir"], "not a directory"),
    ],
)
def test_limit_options_are_validated(argv, message, capsys):
    with pytest.raises(SystemExit) as exc:
        mcp.main([*argv, "--print-skill"])
    assert exc.value.code == 3
    assert message in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Malformed requests and symlink probing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "arguments",
    [
        {"path": "a\x00b"},  # null byte
        {"path": "\ud800"},  # lone surrogate in a path
        {"dem": "\ud800"},  # lone surrogate in text
        {"dem": CLEAN, "only": ["\ud800"]},  # lone surrogate in argv
        {"path": "a" * 5000},  # over-long name
    ],
)
def test_malformed_arguments_are_tool_errors_and_the_server_keeps_serving(
    server, arguments
):
    result = server.call("check_dem", arguments)
    assert result["isError"] is True
    assert "structuredContent" not in result
    assert server.request("ping")["result"] == {}


@pytest.mark.parametrize(
    "params, message",
    [
        ({"name": ["x"]}, "unknown tool"),
        ({"name": "check_dem", "arguments": []}, "arguments must be an object"),
        ({"name": "check_dem", "arguments": 0}, "arguments must be an object"),
    ],
)
def test_malformed_tool_calls_are_invalid_params(server, params, message):
    response = server.request("tools/call", params)
    assert response["error"]["code"] == mcp.INVALID_PARAMS
    assert message in response["error"]["message"]
    assert server.request("ping")["result"] == {}


def test_params_that_are_not_an_object_are_refused(server):
    response = server.request("tools/call", [])  # type: ignore[arg-type]
    assert response["error"] == {
        "code": mcp.INVALID_PARAMS,
        "message": "params must be an object",
    }


def test_a_symlink_outside_the_root_does_not_change_the_answer(server, tmp_path):
    # ".." is collapsed before links are resolved, so a path through a
    # symbolic link outside the root is answered like one through a plain
    # directory: refusing only the first would reveal that it is a link.
    (server.root / "probe.dem").write_text(CLEAN)
    outside = tmp_path / "outside"
    (outside / "plain_dir").mkdir(parents=True)
    (tmp_path / "deep" / "er" / "dir").mkdir(parents=True)
    (outside / "probe_link").symlink_to(tmp_path / "deep" / "er" / "dir")
    back = os.path.relpath(server.root / "probe.dem", outside)
    for via in ("probe_link", "plain_dir", "does_not_exist"):
        result = server.call("check_dem", {"path": f"{outside / via}/../{back}"})
        assert result["isError"] is False, via
        assert result["structuredContent"]["exit_code"] == 0


def test_a_check_name_holding_a_comma_is_refused(server):
    # Regression: ["connectivity,detectability"] silently selected two.
    result = server.call(
        "check_dem", {"dem": CLEAN, "only": ["connectivity,detectability"]}
    )
    assert result["isError"] is True
    assert "one check name per element" in result["content"][0]["text"]


def _refusing_platform(monkeypatch):
    """Make ``setrlimit`` fail in the child, as it does on macOS."""

    def refuse() -> None:
        raise ValueError("current limit exceeds maximum limit")

    monkeypatch.setattr(mcp, "_limit_memory", refuse)
    monkeypatch.setattr(mcp, "_limit_probe", None)
    # main() sets these module globals: have monkeypatch restore them.
    for name in ("timeout_seconds", "memory_limit_mib", "root_directory"):
        monkeypatch.setattr(mcp, name, getattr(mcp, name))


@pytest.mark.skipif(not hasattr(os, "fork"), reason="memory limit is POSIX-only")
def test_a_platform_that_refuses_the_limit_is_detected(monkeypatch):
    _refusing_platform(monkeypatch)
    assert mcp._memory_limit_works() is False
    monkeypatch.setattr(mcp, "memory_limit_mib", 512)
    assert mcp._memory_limit_applies() is False


@pytest.mark.skipif(not hasattr(os, "fork"), reason="memory limit is POSIX-only")
def test_an_explicit_memory_limit_exits_3_where_the_platform_refuses_it(
    monkeypatch, capsys
):
    _refusing_platform(monkeypatch)
    with pytest.raises(SystemExit) as exc:
        mcp.main(["--memory-limit", "512"])
    assert exc.value.code == 3
    assert "--memory-limit is not supported on this platform" in capsys.readouterr().err


@pytest.mark.skipif(not hasattr(os, "fork"), reason="memory limit is POSIX-only")
def test_the_default_limit_is_dropped_with_a_note_where_the_platform_refuses_it(
    monkeypatch, capsys
):
    _refusing_platform(monkeypatch)
    monkeypatch.setattr(mcp, "serve", lambda *a, **k: None)
    mcp.main([])
    assert "no memory limit is applied" in capsys.readouterr().err
    assert mcp._memory_limit_applies() is False
