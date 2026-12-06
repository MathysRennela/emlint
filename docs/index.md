# emlint

**stim simulates. sinter samples. emlint verifies.**

emlint is a static linter for [Stim](https://github.com/quantumlib/Stim)
detector error models (DEMs). It finds structural bugs in a DEM, such as an
error that flips a logical observable without triggering any detector, in
milliseconds and before you spend hours on simulation.

Two more layers sit beside the DEM checks. `emlint check --circuit` lints a
Stim circuit (wrong record offsets, random detectors, one-sided gate noise,
unheralded leakage) before linting the DEM derived from it. `emlint check
--codes` checks a stabilizer code: commuting generators, the number of logical
qubits and a valid logical basis. Both are described in the
[check catalog](checks.md#circuit-checks).

## Quick start

```bash
pip install emlint
emlint check circuit.dem
```

A failing check prints a counter-example that names the offending mechanism,
detector or observable. Select checks with `--only` or `--ignore`, or write
SARIF (Static Analysis Results Interchange Format) for code-scanning tools:

```bash
emlint check circuit.dem --only detectability,sensitivity
emlint check circuit.dem --format sarif > emlint.sarif
```

## Exit codes

| Code | Meaning |
|---:|---|
| `0` | All checks passed. |
| `1` | At least one error-severity finding. |
| `2` | Warnings or inconclusive results only. |
| `3` | emlint could not lint: the input is unreadable or unparseable, the configuration is invalid, or the command line is wrong. |

`info` findings never change the exit code. Treat exit code `3` as a failure
to run, not as findings: no report describes your DEM. An empty DEM (no error
mechanisms) exits `0` but is flagged `[vacuous]`. See the
[CLI reference](cli.md#exit-codes) for multi-file runs and for
`emlint verify-witness`, which has its own codes.

## Documentation

| Guide | Use it for |
|---|---|
| [CLI reference](cli.md) | Commands, options, configuration, output formats and exit codes |
| [Check catalog](checks.md) | What each DEM, circuit and code check detects, how to read its findings, and the JSON and SARIF output contract |
| [Debugging guide](debugging.md) | Likely causes and fixes for each finding, DEM, circuit and code |
| [Agent integration guide](agent-integration.md) | Using emlint in a coding-agent fix loop, the `emlint-mcp` server and the installable agent skill |
| [Context schema](context-schema.md) | The `--context` keys: applicability, provenance and calibration metadata |
| [Formal grounding](formal-grounding.md) | DEM vocabulary, and the formal properties of the DEM and code checks |
| [Limitations](limitations.md) | What a passing report does not show, and known limits |
| [Stability](stability.md) | Which outputs and APIs are pinned between releases |
| [MCP server](mcp.md) | The `emlint-mcp` server: registration, options, tools, tool errors and a sample session |

## What emlint does not do

`emlint check` findings are structural properties of the DEM, circuit or code
that was checked. They do not show that a circuit implements the intended
code, that its noise model matches the hardware, that a decoder succeeds, or
that a code has a given distance.

`emlint relate` compares a DEM with the reference DEM that Stim derives from a
circuit. It compares detector and observable index ranges and mechanism
supports only. It does **not** compare error probabilities, so a DEM whose
probabilities differ from the circuit's can pass. It says nothing about device
faithfulness or circuit correctness.

Circuit-level verification (for example with `stim`) remains necessary.
