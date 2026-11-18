# CLI reference

This page describes the stable command-line behavior of emlint v0.2.

## Command

```text
emlint check SOURCE [OPTIONS]
```

`SOURCE` is either a raw Detector Error Model (DEM) string or a path to a DEM
file. In shell usage, quote raw DEM strings. Existing file paths are accepted
both by the CLI and Python API; use an explicit `pathlib.Path` in Python when
an input could be ambiguous. A source that cannot be parsed or read is an input
failure, not a lint finding.

## Options

```text
--format text|json|sarif
--check NAME[,NAME...]
--only NAME[,NAME...]
--ignore NAME[,NAME...]
--severity error|warning
--allow-severity-downgrade
--profile NAME
--context KEY=VALUE
--version
--help
```

- `--format text` is the default human-readable output.
- `--format json` emits a JSON report suitable for scripts. Results include the
  check name, pass/fail status, severity, message, and optional counter-example
  fields.
- `--format sarif` emits a SARIF 2.1.0 report for code-scanning tools. Failed
  checks become SARIF results; passing checks remain in the rule catalog.
- `--check` runs only the named checks. It is retained as a backward-compatible
  alias for `--only`. Available production checks are listed in [the check
  catalog](checks.md).
- `--only` runs only the named checks, and `--ignore` removes named checks from
  the selected set. Both accept comma-separated names. Passing `--ignore ""`
  explicitly clears any `ignore` list configured in `pyproject.toml`.
- `--severity error` hides warning verdicts from output. It does not change the
  underlying checks or suppress error-severity failures. If the selected report
  contains only warning verdicts and no errors or inconclusive checks, the CLI
  exits `0`; any `inconclusive` result still surfaces and drives exit code `2`
  so incompleteness is never masked.
- `--severity warning` includes both warning and error findings.
- `--allow-severity-downgrade` permits `severity_overrides` in `pyproject.toml`
  to downgrade deterministic (`error`) checks to `warning`. Off by default.
- `--profile NAME` selects a named profile from the registry
  (`strict-dem`, `graphlike`, `surface-code-circuit`,
  `subsystem-code`). A profile restricts the battery to its enabled checks and
  demands context: checks whose required context is missing are reported as
  explicit `[inconclusive]` (for deterministic checks, contributing to exit `2`)
  or `[skipped]` (for warning checks, exit-neutral) results, never silently
  omitted.
- `--context KEY=VALUE` supplies applicability metadata (repeatable), e.g.
  `--context circuit_role=memory --context complete_syndrome=true`. Values
  `true`/`false` are parsed as booleans; everything else stays a string.
  Declaring any context opts the run into applicability enforcement: checks
  whose required context is absent or whose declared circuit role is outside
  their domain (e.g. `detectability` on a post-selected verification) produce
  explicit `skipped` or `inconclusive` results instead of verdicts. Without
  declared context every check runs as before.

  Additional context keys introduced in v0.2.5:
  - `expected_observables=N` — declared logical-observable count; used by
    `observable_coverage` to catch the single-observable blind spot even when
    Stim reports `num_observables = 0`.
  - `expected_detector_ids=ID[,ID,...]` — declared detector-ID set; used by
    `sensitivity` instead of an implied `0..max` range, so sparse detector
    IDs do not create phantom dead detectors.
  - `fault_provenance=elementary|transformed|...` and `transformation_note=...`
    — fault-location provenance metadata.
  - `circuit_generation_path=...`, `circuit_converter=...`, and
    `circuit_converter_version=...` — upstream circuit-to-DEM conversion
    provenance metadata.

### Project-level settings

The nearest `pyproject.toml` (starting beside a DEM file, or in the current
working directory for raw DEM input) may contain a `[tool.emlint]` table:

```toml
[tool.emlint]
only = ["detectability", "sensitivity"]
ignore = ["duplicates"]
format = "sarif"
severity = "error"
profile = "strict-dem"

[tool.emlint.severity_overrides]
# Downgrade a deterministic check (requires --allow-severity-downgrade on the CLI);
# heuristic checks such as `duplicates` cannot be upgraded to error.
observable_coverage = "warning"

[tool.emlint.context]
circuit_role = "memory"
complete_syndrome = true
```

The keys are `only`, `ignore`, `format`, `severity`, `profile`,
`severity_overrides`, and `context`. Command-line options override the
corresponding project setting. Disabled checks and applied severity overrides
are surfaced in every output format so omissions and weakenings are never
silent. `--check` and `only` cannot be used together; use `--only` for new
configurations.

## Exit codes

| Code | Meaning |
|---:|---|
| `0` | All selected checks passed. |
| `1` | At least one error-severity check failed. |
| `2` | Warning findings or `inconclusive` results occurred, with no error-severity failures. |
| `3` | emlint could not read or parse the input, or configuration is invalid. |

Exit code `3` is intentionally distinct from warning-only exit code `2`, so a
CI job cannot mistake an input failure for a non-blocking lint warning.

## CI guidance

Use the default severity when every error or warning should affect the job:

```yaml
- name: Lint DEM
  run: emlint check circuit.dem
```

Use `--severity error` when warnings are intentionally non-blocking. This keeps
warning findings out of the output and returns `0` when no error finding exists:

```yaml
- name: Lint DEM errors
  run: emlint check circuit.dem --severity error
```

Do not treat every nonzero result as equivalent: exit code `1` identifies an
error-severity finding, exit code `2` identifies warnings only, and exit code `3`
means the input could not be read or parsed.

## Examples

Check a file:

```bash
emlint check circuit.dem
```

Check a raw DEM:

```bash
emlint check 'error(0.01) D0 L0
detector D0'
```

Run a subset of checks:

```bash
emlint check circuit.dem --check detectability,sensitivity
```

Produce machine-readable output:

```bash
emlint check circuit.dem --format json
emlint check circuit.dem --format sarif > emlint.sarif
```

Select and exclude checks:

```bash
emlint check circuit.dem --only detectability,sensitivity
emlint check circuit.dem --ignore duplicates
```

Use only hard-error findings in CI output:

```bash
emlint check circuit.dem --severity error
```

## Python input distinction

The Python API accepts raw DEM strings, `pathlib.Path` objects, and existing
string paths for backward compatibility. Use `Path("circuit.dem")` when you
want file input to be unambiguous.
