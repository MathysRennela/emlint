---
name: emlint
description: "Lint Stim detector error models (DEMs) and circuits with emlint before decoding or simulating with them. Use when you write, generate, edit or receive a .dem or .stim file, when a decoder or sinter run behaves unexpectedly, or when asked to validate a noise model."
---

# emlint: lint DEMs before you trust them

emlint statically checks a Stim detector error model (DEM) for properties a
decoder relies on: undetectable logical errors, dead detectors, unflipped
observables, invalid probabilities, duplicate or conflicting mechanisms,
disconnected decoding graphs, and more. A silent wrong answer is worse than a
crash, so every omission is reported.

## Run it

Command line:

```bash
emlint check model.dem --format json
emlint check memory.stim --circuit --format json   # opt-in circuit mode
```

MCP (Model Context Protocol), if the `emlint` server is registered (command
`emlint-mcp`): call `check_dem` with exactly one of `dem` (text) or `path`;
optional `profile`, `context` (object), `only`, `ignore`, `severity`. Use
`check_circuit` (`circuit` or `path`) for `.stim`, `list_checks` for the
battery, and `contract` for the machine-readable contract. Each lint tool
returns `exit_code`, `exit_meaning`, the JSON `report` of the emlint
command-line interface (CLI) and `stderr`.

Unknown arguments are rejected, not ignored. A lint that runs past the
server's per-call timeout (default 120 s, `emlint-mcp --timeout SECONDS`) is
killed and returned as a tool error, "lint timed out after N s; no verdict".
A `path` must be a file under the server's root (its working directory, or
`emlint-mcp --root DIR`); pass the text instead when it is not. Each lint runs
under a memory limit (default 4096 MiB, `emlint-mcp --memory-limit MIB`): an
input that needs more exits `3`. Any tool error (`isError: true`) has no exit code: treat it as no evidence,
never as a pass.

## Branch on the exit code, always

| Exit | Meaning | Do |
|---|---|---|
| `0` | All checks passed (skips allowed) | Check `is_vacuous`, then proceed. If `any_skipped`, note which checks did not run. |
| `1` | At least one `error` finding | A correctness bug in the DEM. Fix it before using the DEM. |
| `2` | Warnings only, or `inconclusive` | Classify each warning (intentional or bug); supply the missing context for `inconclusive`. |
| `3` | Unlintable input, invalid configuration or a usage error | No checks ran. Fix the input, flags or configuration. **Never read this as "clean".** |

Also read `is_vacuous`: `true` means the DEM has no error mechanisms, so a
green report audited nothing. Treat it like exit `3`: no evidence. In Python,
`emlint.testing.assert_valid` fails on a vacuous DEM unless you pass
`allow_vacuous=True`.

## Fix mechanisms, not messages

1. Take failing results with `status == "verdict"`, errors first.
2. Act on `counter_example_data` (contractual keys, including a stable
   `cause` tag), not on the prose `message`. `mechanisms` lists the exact DEM
   instructions to edit.
3. `hint` is a hypothesis about where to look, never the fix itself.
4. Re-run the **full** battery after every fix (no partial `--only` gates).
5. Cap the loop (for example at 5 iterations). If an `error` persists, stop
   and ask a human: a recurring error usually means a wrong circuit
   invariant.

## Declare what you know

Undeclared context is the main source of noise on DEMs that are not memory
experiments:

```bash
emlint check prep.dem --context circuit_role=state_preparation
emlint check mem.dem --profile strict-dem --context circuit_role=memory --context complete_syndrome=true
```

A role outside a check's domain yields `skipped` (exit-neutral), not a false
error. Missing context that a role or profile demands yields `inconclusive`
(exit `2`). Stim-generated DEMs need `--context round_axis=-1` for
`mechanism_time_span`.

## Limits: do not overclaim

- A passing DEM is well-formed for its decoder. It is **not** proof that the
  DEM matches the circuit's intended semantics.
- Warnings can be correct for the model (`correctability` conflicts in
  degenerate codes or `decompose_errors=True` output, coin-flip gauge
  mechanisms in subsystem codes, intentionally high probabilities). Record
  why you accept one.
- `info` findings never change the exit code and are listed only with
  `--severity info`.
- The circuit mode is opt-in and outside the stability promise. The code layer runs only through the CLI
  (`emlint check --codes`), not through the MCP server. DEM results carry a
  stable `rule_id` (`DEM*`), circuit results carry `CIRC*` (renumberable until
  v0.3.0), and code results carry `QEC*`.

Full guide: `docs/agent-integration.md` in the emlint repository.
