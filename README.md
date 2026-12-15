# emlint

<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MathysRennela/emlint/main/docs/images/emlint_logo_with_name-dark.png">
    <img src="https://raw.githubusercontent.com/MathysRennela/emlint/main/docs/images/emlint_logo_with_name.png" alt="emlint logo" width="350">
  </picture>
</div>

<p align="center">
  <a href="https://pypi.org/project/emlint/"><img src="https://img.shields.io/pypi/v/emlint.svg?color=blue" alt="PyPI version"></a>
  <a href="https://pypi.org/project/emlint/"><img src="https://img.shields.io/pypi/pyversions/emlint.svg" alt="Python versions"></a>
  <a href="https://github.com/MathysRennela/emlint/actions/workflows/ci.yml"><img src="https://github.com/MathysRennela/emlint/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://codecov.io/gh/MathysRennela/emlint"><img src="https://codecov.io/gh/MathysRennela/emlint/graph/badge.svg?branch=main" alt="Codecov"></a>
  <a href="https://github.com/MathysRennela/emlint/tree/main/docs"><img src="https://img.shields.io/badge/docs-reference-blue.svg?logo=readthedocs&logoColor=white" alt="Documentation"></a>
  <a href="https://github.com/MathysRennela/emlint/blob/main/LICENSE"><img src="https://img.shields.io/github/license/MathysRennela/emlint.svg" alt="License"></a>
  <a href="https://unitary.foundation"><img src="https://img.shields.io/badge/Supported%20By-Unitary%20Foundation-FFFF00.svg" alt="Supported By Unitary Foundation"></a>
  <a href="http://discord.unitary.foundation"><img src="https://img.shields.io/badge/dynamic/json?color=orange&label=Discord&query=approximate_presence_count&suffix=%20online.&url=https%3A%2F%2Fdiscord.com%2Fapi%2Finvites%2FJqVGmpkP96%3Fwith_counts%3Dtrue" alt="Discord"></a>
  <a href="https://pepy.tech/project/emlint"><img src="https://static.pepy.tech/badge/emlint" alt="Downloads"></a>
</p>

**stim simulates. sinter samples. emlint verifies.**

emlint is a static linter for [Stim](https://github.com/quantumlib/Stim)
detector error models (DEMs). It finds structural bugs in a DEM, such as an
error that flips a logical observable without triggering any detector, in
milliseconds and before you spend hours on simulation.

> **Versions:** v0.2.8 is the latest version on PyPI, so `pip install emlint`
> installs it. v0.2.6 was published on GitHub only, as the tag `v0.2.6-dev`.
> If you upgrade from 0.2.5, read the 0.2.6, 0.2.7 and 0.2.8 entries of the
> [changelog](https://github.com/MathysRennela/emlint/blob/main/CHANGELOG.md). emlint is pre-1.0: the command line, exit codes
> and report formats are the supported surface, and a minor release can still
> change them ([stability policy](https://github.com/MathysRennela/emlint/blob/main/docs/stability.md)).

## Quick start

Install emlint and lint a DEM file:

```bash
pip install emlint
emlint check circuit.dem
```

You can also pass raw DEM text instead of a file name:

```bash
emlint check 'error(0.01) D0 L0
detector D0'
```

A failing check prints a counter-example that names the offending mechanism,
detector or observable. The exit code tells a script or a continuous
integration (CI) job what happened:

| Code | Meaning |
|---:|---|
| `0` | All checks passed. |
| `1` | At least one error-severity finding. |
| `2` | Warnings or inconclusive results only. |
| `3` | emlint could not lint: the input is unreadable or unparseable, the configuration is invalid, or the command line is wrong. |

`info` findings never change the exit code. Treat exit code `3` as a failure
to run, not as findings: no report describes your DEM. An empty DEM (no error
mechanisms) exits `0` but is flagged `[vacuous]`, because there was nothing
to check.

## See it in action

A distance-5 surface-code DEM with a missing detector connection
([`examples/buggy.dem`](https://github.com/MathysRennela/emlint/blob/main/examples/buggy.dem)):

```text
$ emlint check examples/buggy.dem
Detectors: 24  Observables: 1  Error mechanisms: 31
DEM-only analysis: findings do not establish circuit semantic correctness.

  [partial] checks without a verdict (skipped/inconclusive): detector_redundancy, mechanism_time_span

  ✓ [DEM001] detectability: All error mechanisms that flip observables also trigger detectors.
  ✗ [warning] [DEM002] sensitivity: 1 detector(s) are never triggered by any error mechanism.
        Counter-example: Detector(s) not triggered by any error mechanism: D17@(1,0,2)
        Hint: Hypothesis: a detector no mechanism ever triggers is either miswired or
        redundant. Expected shape: at least one mechanism per stabilizer check per
        round; look for a missing noise instruction on the gates feeding this detector,
        or a DETECTOR declared on a comparison that never receives a fault. Limit: a
        detector with a constant outcome (fires every shot, or never fires) also has no
        mechanism in the DEM, so it is indistinguishable from a dead detector here;
        check the reference sample before treating this as a wiring bug.
  ✓ [DEM003] observable_coverage: All declared observables are flipped by at least one error mechanism. An observable whose every mechanism was dropped is invisible in DEM text when it has the highest index; declare --context expected_observables=N to check it.
  ✓ [DEM004] probability_bounds: All error mechanism probabilities are finite and in the open interval (0, 1).
  ✓ [DEM005] duplicates: No duplicate mechanism signatures found.
  ✓ [DEM006] correctability: Every syndrome maps to at most one distinct set of logical observables.
  ✓ [DEM007] null_mechanism: No mechanism has empty detector and observable support.
  ✓ [DEM008] high_probability_mechanisms: All mechanism probabilities are ≤ 0.3, and no mechanism has probability ≈ 0.5 without an observable flip.
  ✓ [DEM010] observable_independence: Observable rows are linearly independent over GF(2) (rank 1 of 1).
  - [skipped] [DEM011] detector_redundancy: skipped: detector_redundancy needs a declared family expectation (expected_redundancy, e.g. k/2 for bivariate bicycle codes); a bare intolerance of detector dependence is a family assumption, not a check.
  - [skipped] [DEM012] mechanism_time_span: skipped: no round axis declared; the time coordinate of a detector is producer-specific. Declare it with --context round_axis=<index> (Stim's generated circuits use the last coordinate: round_axis=-1).
  ✗ [warning] [DEM013] connectivity: Decoding graph has 2 connected components with no edge between them. A matching decoder treats each component as a separate code, so an error chain that spans components cannot be corrected.
        Counter-example: Component 1: D0 D1 D2 D3 D4 D5 D6 D7 D8 D9 D10 D11 D12 D13 D14
        D15 D16 D18 D19 D20 D21 D22 D23; Component 2: D17@(1,0,2)
        Hint: Hypothesis: two-qubit noise or a boundary mechanism between the listed
        components is missing; add it. A component that is a single detector with no
        mechanism is also reported by `sensitivity`.
```

The run exits `2` (warnings only). The counter-examples name the dead detector
(`D17` at coordinates `(1,0,2)`) and the isolated decoding-graph component
(`D17@(1,0,2)`), so the fix is local. After reconnecting `D17` to its neighbours
([`examples/fixed.dem`](https://github.com/MathysRennela/emlint/blob/main/examples/fixed.dem)), every check that can reach a
verdict passes and the run exits `0`. Two checks stay explicitly skipped
because they need declared context (a round axis, a code-family redundancy);
emlint never drops a check silently. More examples are in
[`examples/`](https://github.com/MathysRennela/emlint/blob/main/examples/README.md).

## Why emlint?

- **Catch DEM bugs before the expensive simulation.** A silent DEM bug can
  inflate logical error rates and may not show up until 10⁶ simulation shots.
  emlint finds structural problems in milliseconds.
- **Counter-examples.** A failing check names the offending mechanism,
  detector or observable, so you know where to look.
- **Severity that respects the stakes.** `error` findings are unconditional
  DEM bugs. `warning` findings are heuristic, or patterns that can be
  intentional; review them before acting. `info` findings are notes.
- **Built for scripts, CI and coding agents.** Stable exit codes; JSON output
  for scripts; SARIF (Static Analysis Results Interchange Format) output for
  code-scanning tools; and `emlint-mcp`, a Model Context Protocol (MCP)
  server that gives coding agents the same contract.

## Common tasks

```bash
# Run only some checks, or skip some
emlint check circuit.dem --only detectability,sensitivity
emlint check circuit.dem --ignore duplicates

# Machine-readable output
emlint check circuit.dem --format json
emlint check circuit.dem --format sarif > emlint.sarif

# Many files at once: files, directories (searched recursively), quoted globs
emlint check a.dem b.dem dems/ 'more/**/*.dem'

# DEM text from another program, on standard input
python build_dem.py | emlint check -

# Show informational findings too, or report errors only
emlint check circuit.dem --severity info
emlint check circuit.dem --severity error
```

With several targets, the run exits with the most severe per-target code,
in the order `3 > 1 > 2 > 0`.

Project defaults (`only`, `ignore`, `format`, `severity`, `profile`,
`context`) can go in a `[tool.emlint]` table of `pyproject.toml`. Other
commands compare a DEM with the circuit it came from (`emlint relate`) and
verify a claimed logical fault (`emlint verify-witness`). An opt-in circuit
mode (`emlint check --circuit circuit.stim`) runs circuit checks that are
separate from the default DEM checks and outside the stability promise. The [CLI reference](https://github.com/MathysRennela/emlint/blob/main/docs/cli.md)
documents every command, option and setting.

## Python

```python
import emlint
import stim

circuit = stim.Circuit.generated(
    "surface_code:rotated_memory_z",
    distance=3,
    rounds=3,
    after_clifford_depolarization=0.001,
)
report = emlint.check(circuit.detector_error_model())
print(emlint.format_text(report))
```

`emlint.check()` also accepts raw DEM text or a `pathlib.Path`. For test
suites, `emlint.testing.assert_valid` raises a readable `AssertionError`,
including on each Sinter task's circuit before sampling
(see the [CLI reference](https://github.com/MathysRennela/emlint/blob/main/docs/cli.md#ci-pre-commit-pytest-and-sinter-integration)).

## CI

The minimal GitHub Actions setup lints every `.dem` file in the repository
(a directory argument is searched recursively):

```yaml
- name: Install emlint
  run: pip install emlint
- name: Lint DEM files
  run: emlint check .
```

emlint also ships a reusable GitHub Action, which can upload SARIF results to
GitHub code scanning, and a pre-commit hook:

```yaml
# .pre-commit-config.yaml
repos:
  - repo: https://github.com/MathysRennela/emlint
    rev: v0.2.8
    hooks:
      - id: emlint-errors-only
```

The `emlint-errors-only` hook runs `emlint check --severity error` on the
staged `.dem` files: warnings do not block the commit, but errors and
unlintable inputs do. The `emlint` hook also blocks on warnings. See
[CI guidance](https://github.com/MathysRennela/emlint/blob/main/docs/cli.md#ci-guidance) for the Action's inputs.

## What emlint does not do

emlint is deliberately a DEM-level linter. Its findings are structural
properties of the DEM itself. emlint does not:

- verify that the underlying circuit is semantically correct (use `stim`);
- prove that a decoder succeeds, or estimate logical error rates;
- certify the code distance (the opt-in `distance` check only searches for
  a logical fault lighter than a declared distance);
- execute or simulate circuits.

`emlint relate` compares a DEM with the reference DEM that Stim derives from a
circuit. It compares detector and observable index ranges and mechanism
supports, and compares error probabilities only under
`relation_intent=derived` (within a tolerance, at `warning`). Under the other
intents a DEM whose probabilities differ from the circuit's can pass. It says nothing about device
faithfulness or circuit correctness. Circuit-level verification remains
necessary.

## Documentation

| Guide | Use it for |
|---|---|
| [CLI reference](https://github.com/MathysRennela/emlint/blob/main/docs/cli.md) | Commands, options, configuration, output formats and exit codes |
| [Check catalog](https://github.com/MathysRennela/emlint/blob/main/docs/checks.md) | What each check detects, how to read its findings, and the JSON and SARIF output contract |
| [Debugging guide](https://github.com/MathysRennela/emlint/blob/main/docs/debugging.md) | Likely causes and investigation steps for each finding |
| [Agent integration guide](https://github.com/MathysRennela/emlint/blob/main/docs/agent-integration.md) | Using emlint in a coding-agent fix loop, the `emlint-mcp` server and the installable agent skill |
| [Context schema](https://github.com/MathysRennela/emlint/blob/main/docs/context-schema.md) | The `--context` keys: applicability, provenance and calibration metadata |
| [Formal grounding](https://github.com/MathysRennela/emlint/blob/main/docs/formal-grounding.md) | DEM vocabulary and formal properties |
| [Limitations](https://github.com/MathysRennela/emlint/blob/main/docs/limitations.md) | What a passing report does not show, and known limits |
| [Stability](https://github.com/MathysRennela/emlint/blob/main/docs/stability.md) | Which outputs and APIs are pinned between releases |
| [Changelog](https://github.com/MathysRennela/emlint/blob/main/CHANGELOG.md) | Version history and user-visible changes |

## Repository layout

| Path | Holds |
|---|---|
| `emlint/` | Package: checks, model, command line, output formatters |
| `docs/` | Documentation site sources |
| `examples/` | Small DEM fixtures (`buggy.dem`, `fixed.dem`) and a generator |
| `tests/` | Test suite |

## Citation

If you use emlint in your work, please cite the repository:

```bibtex
@software{rennela2026emlint,
  title        = {emlint: a static linter for Stim Detector Error Models},
  author       = {Mathys Rennela},
  year         = {2026},
  version      = {0.2.8},
  publisher    = {Mathys Rennela},
  url          = {https://github.com/MathysRennela/emlint},
  license      = {Apache-2.0}
}
```

## Contributing

Bug reports and pull requests are welcome on
[GitHub](https://github.com/MathysRennela/emlint/issues).

## AI acknowledgement

emlint is developed with AI assistance for scaffolding, test generation,
adversarial testing and documentation. All design decisions, technical content
and final code are reviewed and owned by the maintainers.

## Funding

This project is funded by a [Mozilla Foundation](https://foundation.mozilla.org/)
fellowship and supported by the [Unitary Foundation](https://unitary.foundation/).

## License

Apache 2.0
