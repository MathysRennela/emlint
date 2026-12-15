# MCP server

`emlint-mcp` is a [Model Context Protocol](https://modelcontextprotocol.io)
(MCP) server that lets a coding agent lint detector error models (DEMs) and
Stim circuits. It ships with emlint and needs no other dependency. For how an
agent should use the results in a fix loop, see the
[agent integration guide](agent-integration.md).

## Register the server

`emlint-mcp` speaks MCP over standard input and output (newline-delimited
JSON-RPC 2.0, protocol versions `2025-06-18`, `2025-03-26` and `2024-11-05`).
Register it with any MCP client:

```json
{"mcpServers": {"emlint": {"command": "emlint-mcp"}}}
```

To change the per-call timeout (default 120 seconds), the memory limit
(default 4096 MiB) or the directory that `path` arguments may read (default:
the directory the server starts in):

```json
{"mcpServers": {"emlint": {"command": "emlint-mcp",
  "args": ["--timeout", "300", "--memory-limit", "8192", "--root", "/work/qec"]}}}
```

| Option | Default | Effect |
|---|---|---|
| `--timeout SECONDS` | `120` | Kill a lint after SECONDS; a tool error with no verdict. |
| `--memory-limit MIB` | `4096` | Address-space limit of each lint subprocess (Linux; `0` disables it; at most 2^40 MiB). An input that needs more exits `3`, "input too large to lint in available memory". macOS refuses such a limit on a subprocess: there the default run applies none and says so on standard error and in the `contract` tool, and an explicit `--memory-limit` exits `3`. |
| `--root DIR` | working directory | A `path` argument must resolve, symbolic links followed, to a file under DIR. `..` is collapsed before links are followed. |

## Tools

| Tool | Arguments | Returns |
|---|---|---|
| `check_dem` | Exactly one of `dem` (DEM text) or `path` (a `.dem` file). Optional: `profile` (string), `context` (object), `only` and `ignore` (lists of check names, one name per element), `severity` (`error`, `warning` or `info`). | `{exit_code, exit_meaning, report, stderr}` |
| `check_circuit` | Opt-in circuit mode, outside the stability promise. Exactly one of `circuit` (circuit text) or `path` (a `.stim` file), plus the same optional arguments. Runs `emlint check --circuit`. | `{exit_code, exit_meaning, report, stderr}` |
| `list_checks` | None. | The DEM checks (summary, default, deterministic, profiles), the circuit checks, and the profiles. |
| `contract` | None. | Exit codes, report fields (including `is_vacuous`), shipped layers, what is not yet available, and `tool_errors`: what a tool error means, unknown arguments and the timeout. |

- **Each lint tool runs the `emlint` command-line interface (CLI)** and
  returns its exit code and its JSON report (see [A session](#a-session)). The server never
  recomputes a verdict or an exit code, so the `0/1/2/3` contract is the
  CLI's own.
- **Context values** may be a string, number, boolean or list of numbers,
  for example `{"circuit_role": "memory", "complete_syndrome": true}`.
- **Isolation.** A `path` outside the root is refused with the same message
  whether or not the file exists, so the server neither reads nor reveals
  files outside the root. `..` is collapsed before symbolic links are
  followed, so a path through a link outside the root is answered like one
  through a plain directory. Raw text is written to a temporary file, so it is never
  mistaken for a path. The CLI runs in an empty temporary directory holding
  an empty `pyproject.toml`, so no `[tool.emlint]` settings from your project
  or a parent directory apply.
- **Scope.** The circuit layer is opt-in and outside the stability promise.
  The code layer runs only
  through the CLI (`emlint check --codes`); no MCP tool runs it. DEM results
  carry stable `DEM*` rule IDs and failing ones a `cause` tag; circuit results
  carry `CIRC*` rule IDs (`CIRC001`–`CIRC011`, renumerable until v0.3.0).

## A session

A client first sends `initialize`, then calls tools. Here an agent lints a
DEM file with one mechanism that flips `L0` and no detector, then asks for a
file outside the root:

```json
{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"check_dem","arguments":{"path":"bad.dem","only":["detectability"]}}}
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"check_dem","arguments":{"path":"/etc/passwd"}}}
```

The first call returns the CLI's exit code and report as text content:

```json
{"exit_code": 1,
 "exit_meaning": "At least one error-severity finding: a correctness bug in the input.",
 "report": {"num_detectors": 1, "num_observables": 1, "num_error_mechanisms": 2,
            "all_passed": false, "is_vacuous": false, "has_errors": true,
            "results": [{"name": "detectability", "passed": false, "...": "..."}]},
 "stderr": ""}
```

The second is a tool error, with no exit code and no verdict:

```json
{"content": [{"type": "text", "text": "path is outside the server root /work; pass the text instead, or start emlint-mcp with --root DIR"}],
 "isError": true}
```

The `report` object is the `emlint check --format json` report, described in
[Reading the JSON report](agent-integration.md#reading-the-json-report).

## Tool errors

A tool error is a response with `isError: true`. It has **no exit code and no
verdict**: treat it as no evidence, never as a pass. The server returns one
when:

- an argument is unknown. Arguments are rejected, not ignored, and the error
  names the allowed keys. Example:
  `unknown argument(s): 'check'; allowed: context, dem, ignore, only, path, profile, severity`.
- an argument has the wrong type or is missing, or both `dem` and `path` are
  given (`pass exactly one of 'dem' or 'path'`).
- a `path` is outside the root (`path is outside the server root ...`), does
  not exist under it (`no such file: ...`), cannot be read (`cannot read
  ...`), or is not a usable path, for example one with a null byte
  (`invalid path: ...`).
- the server cannot start the lint, for example for text the file system
  cannot encode (`could not run the lint: ...`).
- the lint runs past the timeout. The subprocess is killed and the error reads
  `lint timed out after N s; no verdict`. Raise `emlint-mcp --timeout SECONDS`
  or run the CLI directly. The value must be a positive, finite number of
  seconds.
- the lint subprocess is killed by a signal, for example an allocation failure
  inside Stim under the memory limit (`lint subprocess was killed by signal N;
  no verdict`).

An invalid configuration that the CLI itself rejects, such as `"only": []`, is
not a tool error: it returns `exit_code` `3` with the reason in `stderr`.
An input the CLI cannot lint also returns `exit_code` `3`; its `report` is
then the CLI's error entry (`source`, `exit_code`, `error`), with no
`results`.

## Agent skill

The bundled skill teaches an agent the loop of the
[agent integration guide](agent-integration.md#the-loop): branch on the exit
code, treat exit `3`, `is_vacuous` and tool errors as no evidence, fix
mechanisms rather than messages, and bound the loop. Install it into an
agent's skills directory:

```bash
emlint-mcp --install-skill ~/.claude/skills   # writes ~/.claude/skills/emlint/SKILL.md
emlint-mcp --print-skill                      # or print it
```
