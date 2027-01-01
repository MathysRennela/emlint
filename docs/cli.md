# CLI reference

This page documents the emlint command-line interface (CLI) of v0.2.8. The
`emlint` program has four commands, and a second program serves coding
agents:

| Command | What it does |
|---|---|
| [`emlint check`](#command) | Lint detector error models (DEMs). Also lints Stim circuits (`--circuit`, opt-in) and stabilizer code specifications (`--codes`). |
| [`emlint equiv`](#emlint-equiv) | Compare two DEMs on the five-level equivalence ladder (`identical`, `same-mechanisms`, `same-decomposition`, `equivalent`, `close`). |
| [`emlint relate`](#emlint-relate) | Compare a DEM with the reference DEM that Stim derives from a circuit. |
| [`emlint verify-witness`](#emlint-verify-witness) | Check that a list of mechanisms forms an undetectable logical fault. |
| [`emlint-mcp`](#emlint-mcp) | Model Context Protocol (MCP) server for coding agents, and agent-skill installer. |

`emlint --version` prints the version and `emlint --help` lists the commands;
both exit `0`, as does `emlint` with no command. Every command accepts
`--help`.

## Exit codes

`emlint check` and `emlint relate` share one exit-code contract:

| Code | Meaning |
|---:|---|
| `0` | All selected checks passed. |
| `1` | At least one error-severity check failed. |
| `2` | Warning findings or `inconclusive` results occurred, with no error-severity failure. |
| `3` | emlint could not lint: the input is unreadable or unparseable, the configuration is invalid, or the command line is wrong. |

- `info` findings never change the exit code.
- Exit code `3` covers every command-line usage error, for every command: an
  unknown flag, a missing argument, an invalid choice such as
  `--format xml`, or a malformed or conflicting option. Before 0.2.7 these
  exited `2`, which a continuous integration (CI) job could mistake for
  warnings only.
- Exit code `3` is distinct from `2` so that a CI job cannot mistake a failure
  to run for a non-blocking warning. When the exit code is `3`, no report
  describes your input.
- A DEM with no error mechanisms exits `0` but is marked `[vacuous]` in text
  and `is_vacuous: true` in JSON and SARIF: there was nothing to check (see
  [Limitations](limitations.md)).
- With several targets, the run exits with the most severe per-target code,
  in the order `3 > 1 > 2 > 0` (see
  [Multiple targets](#multiple-targets-directories-globs-and-standard-input)).

`emlint verify-witness` has its own exit codes, because its answer is a yes or
no about one claim rather than a lint report:

| Code | Meaning |
|---:|---|
| `0` | The indices form a logical fault: their combined exclusive-or (XOR) triggers no detector and flips at least one observable. |
| `1` | The indices are valid but do not form a logical fault. |
| `3` | Invalid input: the model could not be read or parsed, the indices are malformed, out of range or repeated, or the options are incompatible (`--decompose-errors` with a DEM input), or the command line is wrong. |

`2` is not used by `emlint verify-witness`.

`emlint equiv` also answers yes or no, for the level that `--require` names:

| Code | Meaning |
|---:|---|
| `0` | The required level holds. |
| `1` | The required level fails or is `inconclusive`, or `--search-relabelling` was given. |
| `3` | Invalid input: an unreadable or unparseable DEM, a malformed map file, a rate outside `[0, 1]`, a negative threshold, or a wrong command line. |

`2` is not used by `emlint equiv`: an undecided comparison never passes a gate.

## Command

```text
emlint check SOURCE [SOURCE ...] [OPTIONS]
```

Each `SOURCE` is a DEM file or raw DEM text. With `--circuit`, it is a Stim
circuit file (`.stim`) or raw circuit text; with `--codes`, a code
specification file or raw JSON. Quote raw text in the shell. A source that
cannot be read or parsed is an input failure (exit `3`), not a lint finding.
An empty source argument (often an unset shell variable) exits `3`; it never
lints the current directory.

### Multiple targets, directories, globs, and standard input

`emlint check` accepts any number of sources. Each argument is resolved in this
order:

1. `-` reads the source text from standard input (at most once per run). The
   text is always parsed as DEM (or circuit) text, never as a file name. To
   lint a file literally named `-`, pass `./-`.
2. An existing regular file is linted as-is.
3. An existing directory is searched recursively for `*.dem` files (`*.stim`
   with `--circuit`; `*.json`, `*.yaml` and `*.yml` with `--codes`), in sorted
   order. Suffixes match ignoring case, so `*.DEM` is found too. Linked
   subdirectories are followed, each real directory once. A directory with
   no such file, or with an entry that cannot be read (a dangling link, a
   special file such as a FIFO, an unreadable subdirectory), is an
   unlintable target (exit `3`), never a silent pass.
4. A glob pattern with at least one match expands to the matching files;
   matched directories are searched as above. Quote the pattern so the shell
   does not expand it, for example `'dems/**/*.dem'`; `**` matches
   recursively. As in the shell, a glob skips names that start with `.`;
   a directory argument does not.
5. Anything else is raw text. A mistyped path, or a glob pattern without
   matches, therefore fails to parse and exits `3`. One exception: text that
   is only a DEM comment or blank, such as a missing path that starts with
   `#`, parses as an empty DEM and is reported `[vacuous]` with exit `0`.

A file reached through several arguments is linted once. The configuration
(`--only`, `--ignore`, `--profile`, `--context`, `[tool.emlint]`) applies to
every target. It is validated once, before any target is linted; an invalid
configuration stops the run with exit `3`. An unlintable target does not stop
the remaining targets from being linted.

**Output.** With exactly one file, `-`, or raw-text argument, the output is a
single report. With several arguments, or any directory or glob argument, the
output is multi-target, so its shape does not depend on how many files are
found:

- `text`: one `==> SOURCE <==` section per target, then a summary line with
  per-outcome counts and the aggregate exit code.
- `json`: one object
  `{"num_targets": N, "exit_code": C, "targets": [...]}`; each target has
  `source`, `exit_code`, and either `report` (the single-target JSON object) or
  `error` (why it could not be linted).
- `sarif`: one SARIF run, because GitHub code scanning rejects several runs
  from one tool and category. Each finding carries a `physicalLocation` for
  its file (relative paths stay relative; absolute paths become `file://`
  URIs) and `properties.source`. Unlintable targets appear as `error`-level
  `toolExecutionNotifications`, with `executionSuccessful: false`. Per-target
  run properties are under `properties.targets`.

Unlintable targets are also reported on standard error as
`emlint: unable to lint input SOURCE: ...`.

A single target that cannot be linted (exit `3`) still prints a document with
`--format json` or `--format sarif`: JSON prints the target's error entry
(`{"source": ..., "exit_code": 3, "error": ...}`), and SARIF prints the run
with the error-level notification and `executionSuccessful: false`.

**Aggregate exit code.** Each target gets its own `0`/`1`/`2`/`3` code. The run
exits with the most severe one, in the order `3 > 1 > 2 > 0`. Passing targets
therefore cannot mask an unlintable one, and an error on one target is never
reported as a warning exit because another target only had warnings.

Closing the output early (for example piping into `head`) does not print a
traceback; the exit code is still the report's.

## Options

```text
--format text|json|sarif
--only NAME[,NAME...]
--check NAME[,NAME...]
--ignore NAME[,NAME...]
--severity error|warning|info
--allow-severity-downgrade
--profile NAME
--context KEY=VALUE
--circuit
--circuit-contracts FILE
--codes
--localize CIRCUIT
--dem-option KEY=VALUE
--pairing-tolerance REL
--help
```

### Output format

- `--format text` is the default human-readable output.
- `--format json` emits a JSON report for scripts. Each result has the check
  name, pass/fail status, severity, message and optional counter-example
  fields. The [check catalog](checks.md) documents the full output contract.
- `--format sarif` emits a SARIF 2.1.0 (Static Analysis Results Interchange
  Format) report for code-scanning tools. Failed checks become SARIF results,
  each located at the linted file (raw DEM text has no file, so its results
  have no location); passing checks remain in the rule catalog, whose `help`
  text names the check and its rule ID (never a result's message). The run
  records `invocations[0].exitCode` and `properties.exit_code`, as a
  multi-target run does.

All three formats record the `profile` and `context` that were used, so every
passing report shows the assumptions it was produced under.

### Selecting checks

- `--only` runs only the named checks. `--ignore` removes named checks from
  the selection. Both take comma-separated names and may be repeated
  (`--only a --only b` runs both). The available checks are listed in the
  [check catalog](checks.md).
- `--check` is an older alias of `--only`. It may also be repeated, but
  `--check` and `--only` cannot be combined on one command line (exit `3`).
- A selection that leaves no check to run is invalid configuration (exit
  `3`), never a vacuous pass. This covers `--only ""`, `--only ","`,
  `--check ""`, `only = []` in `pyproject.toml`, and an `--ignore` list or
  profile that removes every selected check.
- `--ignore ""` is allowed: it clears an `ignore` list set in
  `pyproject.toml`.

### Severity

- `--severity warning` (the default) shows error and warning findings and
  hides `info` findings.
- `--severity info` also shows `info` findings. They never change the exit
  code: an `info`-only report exits `0`.
- `--severity error` hides warning and `info` findings. It does not change the
  checks, and error findings still exit `1`. A report with only warning
  findings then exits `0`. An `inconclusive` result is still shown and still
  exits `2`, so missing evidence is never masked.
- `--allow-severity-downgrade` lets `severity_overrides` in `pyproject.toml`
  set a check below its effective severity, for example a deterministic
  (`error`) check to `warning`, which turns exit code `1` into `2`. The
  effective severity is the selected profile's override when it has one,
  else the check's own severity, and a declared
  `single_decoding_graph = true` raises `connectivity` to `error`. So
  `connectivity = "warning"` is a downgrade with
  `single_decoding_graph = true`, and not otherwise. It is off by default.

**Substrate cascade.** When one of the four basic checks (`detectability`,
`observable_coverage`, `probability_bounds`, `connectivity`) fails at `error`
severity, the checks that depend on it return `inconclusive` instead of noisy
secondary verdicts on a DEM that is already known to be broken. The run still
exits `1` because of the error.

### Profiles

`--profile NAME` selects a named profile. A profile runs its own set of
checks: it can add opt-in checks to the default ones and leave default checks
out. It may also demand context and raise a check's severity. A check whose
required context is missing is reported as `[inconclusive]` (deterministic
checks, exit `2`) or `[skipped]` (warning checks, no effect on the exit code);
it is never silently dropped.

Under any profile, `detectability` requires `--context complete_syndrome=true`
when applicable (otherwise it reports `[inconclusive]`); declare it only when
the detectors form the complete available syndrome. `strict-dem` and
`strict-dem-circuit` also require `circuit_role`.

| Profile | For | Adds to the default checks | Leaves out | Also |
|---|---|---|---|---|
| `strict-dem` | Ordinary compiled DEMs assumed to be one decoding graph. | none | `detector_redundancy`, `mechanism_time_span`, `observable_independence` | `detectability` needs `circuit_role` and `complete_syndrome` context; `connectivity` stays a `warning` unless the run declares `single_decoding_graph=true`. |
| `graphlike` | DEMs decoded by a graphlike matcher. | `boundary_symmetry`, `mechanism_arity` | `mechanism_time_span`, `null_mechanism` | |
| `surface-code` | Circuit-level surface-code DEMs (named `surface-code-circuit` before 0.2.7). | none | `detector_redundancy`, `null_mechanism`, `observable_independence` | `mechanism_time_span` is skipped unless `round_axis` is declared. |
| `subsystem-code` | Subsystem-code DEMs. | none | `connectivity` (not meaningful for codes with several components), `detector_redundancy`, `high_probability_mechanisms`, `mechanism_time_span`, `null_mechanism`, `observable_independence` | `correctability` needs `circuit_role` context. |
| `graphlike-decoder` | Deprecated alias of `graphlike`. | `boundary_symmetry`, `mechanism_arity` | `mechanism_time_span`, `null_mechanism` | |

Circuit-level profiles add opt-in circuit checks under `emlint check
--circuit`. On a DEM run `surface-code-circuit` and `strict-dem-circuit` equal
their DEM base, and `leakage` exits `3` (it requires `--circuit`); DEM profiles
run the default
circuit checks (`record_lookback`, `noiseless_detector_determinism`,
`irreducible_hook_excess`) under `--circuit`.

| Profile | DEM base | Adds under `--circuit` |
|---|---|---|
| `surface-code-circuit` | `surface-code` | `noise_model_intent`, `measurement_coverage`, `repeat_boundary_tick_consistency`, `two_qubit_noise_operand_symmetry` |
| `strict-dem-circuit` | `strict-dem` | `fault_propagation_weight` |
| `leakage` | default DEM checks (under `--circuit` only) | `leakage_relaxation_coverage`, `unheralded_leakage` (need `deltakit_stim`) |

With `deltakit_stim` installed, `--circuit` also reads Deltakit-Stim circuits
(leakage instructions such as `LEAKAGE`, `RELAX`, `HERALD_LEAKAGE_EVENT`) when
Stim cannot parse them. Circuit checks that need a plain Stim circuit report
`skipped` on such a file; without the package it exits `3`.

From the command line, `noise_model_intent`, `fault_propagation_weight` and
`logical_action` report `skipped` unless their declarations are supplied via
[`--circuit-contracts FILE`](#circuit-intent-contracts-circuit-contracts) (or
passed as Python keyword arguments). Selecting a circuit check that a
circuit-level profile does not enable exits `3`.

An unknown profile, including `--profile ""`, exits `3`. Selecting the
deprecated `graphlike-decoder` prints a note on standard error naming
`graphlike`, its replacement.

### Context

`--context KEY=VALUE` declares facts about the DEM that some checks need, for
example `--context circuit_role=memory --context complete_syndrome=true`. It
can be repeated. The values `true` and `false` are read as booleans; every
other value is validated by the [context schema](context-schema.md), which
lists all keys. The report records the parsed value, as the same key in
`[tool.emlint.context]` gives it: `--context round_axis=-1` is the integer
`-1`, and `--context expected_detector_ids=0,1` the list `[0, 1]`. Common
keys:

- `round_axis=K`: the detector coordinate that holds the round index (Stim's
  generated circuits: `-1`). `mechanism_time_span` is skipped without it.
- `expected_observables=N`: the number of logical observables. Lets
  `observable_coverage` catch an observable that no mechanism flips, even
  when it is the highest-index one and Stim does not see it.
- `expected_detector_ids=ID[,ID,...]`: the exact detector IDs, so sparse IDs
  do not look like dead detectors to `sensitivity`. An empty value exits `3`.
- `expected_distance=D`: the declared code distance that the opt-in `distance`
  check tries to refute. emlint never certifies a distance.
- `expected_redundancy=R`: the declared detector redundancy that
  `detector_redundancy` needs.
- `max_load=P`: turns on the load finding of `high_probability_mechanisms`.
- `single_decoding_graph=true|false`: `true` makes a disconnected
  `connectivity` graph an `error`, with or without a profile; `false`
  behaves as undeclared.

Declaring `circuit_role`, or choosing a profile, turns on applicability
enforcement. A check whose required context is absent, or whose domain does
not include the declared circuit role (for example `detectability` on a
post-selected verification circuit), then reports `skipped` or `inconclusive`
instead of a verdict. Data keys alone (`round_axis`, `expected_observables`,
...) do not demand `complete_syndrome` since 0.2.7. A declared
`complete_syndrome=false` always blocks `detectability`. Without declared
context every check runs normally.

An unknown key or an invalid value is invalid configuration (exit `3`), with or
without `--circuit`. Under `--circuit` the run sets `input_kind`,
`circuit_checks`, `dem_buildable` and `dem_options` itself; declaring any of
them exits `3` on every run.

### Circuit mode

`emlint check --circuit SOURCE` reads `SOURCE` as a Stim circuit. It runs the
circuit checks and, when the circuit can be converted to a DEM, the
DEM checks on the derived DEM. Circuit checks are separate from the default
DEM checks, are outside the [stability promise](stability.md), and do not certify that the circuit is
correct. `--only`/`--ignore` can select circuit checks; selecting only circuit
checks is valid and reports the derived DEM's counts without running DEM
checks. Python callers can build the same input with
`emlint.circuits.from_circuit`. The circuit checks are described in the
[check catalog](checks.md).

The circuit is lowered to a DEM with Stim's default options unless lowering
options are declared with `--dem-option KEY=VALUE` (repeatable; the same names
and values as for `--localize`, below). For example, a circuit with
`HERALDED_ERASE`, `HERALDED_PAULI_CHANNEL_1` or `ELSE_CORRELATED_ERROR` cannot
be lowered under the defaults, and `circuit_dem_lowering` then fails at
`error`. Depending on their probabilities (common in biased-noise and
hardware-calibrated circuits), `PAULI_CHANNEL_1` and `PAULI_CHANNEL_2` may
also fail lowering under the defaults; `--dem-option
approximate_disjoint_errors=true` lowers them:

```bash
emlint check --circuit biased_memory.stim \
    --dem-option approximate_disjoint_errors=true \
    --profile surface-code-circuit \
    --context complete_syndrome=true
```

A circuit with a non-deterministic detector fails `circuit_dem_lowering` at
`error`; with `--dem-option allow_gauge_detectors=true` it lowers, and
`noiseless_detector_determinism`, in the default circuit battery, still fails
at `error`. The guarantee holds only when that check runs: a `--check` or
`--only` selection without it exits `0` on such a circuit. The options used are
recorded in the report as the `dem_options` context stamp.

<a id="circuit-contracts"></a>**Circuit contracts.** Three opt-in circuit
checks decide nothing without a declaration of what the circuit is meant to
do: `noise_model_intent` (the noise per gate class), `fault_propagation_weight`
(the weight a single fault may leave on the data qubits) and `logical_action`
(the logical gate). `--circuit-contracts FILE` reads those declarations from a
TOML file, or a JSON file when the name ends in `.json`. Each table is named
after its check and holds the keyword arguments the Python function takes:

```toml
[noise_model_intent.expected_noise]
2q = [["DEPOLARIZE2", 0.001]]
1q = [["DEPOLARIZE1", 0.001]]
meas = [["FLIP", 0.001]]
reset = [["FLIP", 0.001]]
before_round = [["DEPOLARIZE1", 0.001]]   # optional; idle omitted = unconstrained

[fault_propagation_weight.gadget_contract]
data_qubits = [0, 1, 2]
max_weight = 1
pauli = "any"                 # optional: any, X or Z
stabilizers = ["Z0*Z1"]       # optional
output_tick = 3               # optional

[logical_action]
stabilizers = ["Z0*Z1"]       # optional
[logical_action.declared_action]
X0 = "X0*X1"
"Z0*Z1" = "Z1"
```

```bash
emlint check --circuit memory.stim --profile surface-code-circuit --circuit-contracts contracts.toml
```

The file is validated before any target is linted. An unknown table or key,
a malformed value, or a table for a check the run does not select (by
`--check`/`--only` or a profile) exits `3`, so a declaration is never silently
unused. A declaration is the caller's: a check passes when the circuit matches
it, even if the declaration itself is wrong.

### Code layer (`--codes`)

`emlint check --codes SOURCE` reads `SOURCE` as a static stabilizer code
specification and runs the code checks (`redundant_stabilizers`,
`stabilizer_commutativity`, `logical_dimension_corank`,
`logical_anticommutativity`, `logical_synthesis`). They are exact linear
algebra over GF(2) (the two-element field) and fail at `error` severity.

A specification is a JSON or YAML object:

```json
{"schema_version": 1, "n": 7,
 "stabilizers": ["XXXXIII", "XXIIXXI", "XIXIXIX", "ZZZZIII", "ZZIIZZI", "ZIZIZIZ"],
 "logical_x": ["XXXXXXX"], "logical_z": ["ZZZZZZZ"]}
```

`schema_version`, `n` and `stabilizers` are required; `logical_x`,
`logical_z`, `k_claimed` and `d_claimed` are optional. A supplied `d_claimed`
is reported as unverified: emlint does not certify distance. A key given
twice, `k_claimed` below 0 or `d_claimed` below 1 is rejected (exit `3`). YAML files need PyYAML unless they are also
valid JSON.

With `--codes`:

- only `--only`, `--check` and `--ignore` on the command line select code
  checks;
- `--profile` and `--context` exit `3`, and so do `--circuit` and `--localize`;
- the `[tool.emlint]` keys `only`, `ignore`, `profile`, `context`, and
  `severity_overrides` for non-code checks are not applied, and emlint says so
  on standard error.

### Fault localization diagnostic (`--localize`)

`emlint check DEM --localize CIRCUIT` maps every mechanism named by a failing
check back to the instructions of the Stim circuit that produced the DEM.
It is a **diagnostic, not a check**: it never changes a verdict, a severity or
the exit code. Without `--localize` the output is unchanged.

**Soundness guard.** Stim's `explain_detector_error_model_errors` cannot tell
when it is given the wrong circuit: with a round mismatch it returns *wrong*
locations as well as empty ones, without warning. So emlint first re-derives
the DEM from `CIRCUIT` under the declared generation options and compares its
canonical text with the linted DEM (never Stim's `==`). Options are never
guessed: declare each non-default option the DEM was generated with, for
example `--dem-option decompose_errors=true` or
`--dem-option flatten_loops=true`. The other accepted options are
`allow_gauge_detectors`, `approximate_disjoint_errors` (which also accepts a
probability threshold), `ignore_decomposition_failures` and
`block_decomposition_from_introducing_remnant_edges`. The pairing is never
inferred from a sibling file name.

**Tolerance.** Exact text is the default. A DEM written on another machine can
differ from the re-derived one in the last digits of its probabilities, because
floating-point arithmetic differs between architectures; without a tolerance
such a DEM is `skipped`, never localized on a guess. `--pairing-tolerance REL`
accepts it when the flattened instruction streams still match exactly
(instruction types, targets, tags, non-probability arguments and order) and
each error probability agrees within relative tolerance `REL`, which must be in
`[0, 1)`. A pairing verified under the tolerance reports the largest deviation
it accepted. The tolerance does not change which mechanisms are localized,
only whether the pairing is established.

Every entry gets one of four states:

| State | Meaning |
|---|---|
| `localized` | Pairing verified; at least one single circuit fault produces exactly this mechanism's symptoms. A *location*, never a correctness claim about the circuit. One representative fault is reported: the most probable of the faults that produce these symptoms (Stim's own representative on a tie, or when a fault's probability is unknown, as for heralded noise). |
| `unexplained` | Pairing verified and the mechanism is in the DEM, but no single fault produces it (it needs two or more). Not a negative verdict, not "wrong circuit". |
| `blocked` | Pairing unverified (for example the circuit cannot be converted under the declared options) and Stim did return a location: it is suppressed. |
| `skipped` | No pairing established (texts differ, or nothing to localize); no location. |

**Where the output goes.** The result is a report-level
`diagnostics.localization` block: a top-level `diagnostics` key in JSON,
`runs[0].properties.diagnostics` in SARIF, and a trailing `Localization`
section in text. It is not a check result, so it carries no severity and no
status. The block holds the pairing outcome; `counts` (all four states plus
`denominator`, always present); one entry per mechanism instance (mechanisms
inside `REPEAT` blocks are expanded, with their iteration path); and
`unconsumed_results`: failing checks whose counter-examples are not mechanisms
(for example `observable_coverage`) and so cannot be localized. Under
`--severity error` only the displayed findings are localized.

**Usage errors (exit `3`).** `--localize` pairs one circuit with one DEM, so it
needs a single DEM source (one file, `-`, or raw text). These exit `3`:

- an unreadable or unparseable circuit;
- an unknown or malformed `--dem-option`;
- `--localize` combined with `--circuit` or `--codes`;
- `--localize` with several sources, a directory or a glob;
- `--dem-option` without `--localize` or `--circuit`;
- `--pairing-tolerance` without `--localize`;
- a `--pairing-tolerance` outside `[0, 1)`.

### Project-level settings

emlint reads the `[tool.emlint]` table of the nearest `pyproject.toml`, looking
in the current working directory and then in each parent directory. The
location of the linted file does not matter: linting a DEM that lives in
another project does not pick up that project's settings.

```toml
[tool.emlint]
only = ["detectability", "sensitivity"]
ignore = ["duplicates"]
format = "sarif"
severity = "error"
profile = "strict-dem"

[tool.emlint.severity_overrides]
# Downgrading a deterministic check requires --allow-severity-downgrade;
# heuristic checks such as `duplicates` cannot be upgraded to error.
observable_coverage = "warning"

[tool.emlint.context]
circuit_role = "memory"
complete_syndrome = true
```

The keys are `only`, `ignore`, `format`, `severity`, `profile`,
`severity_overrides` and `context`; any other key (for example a misspelled
`severty`) exits `3` with a message naming it. A command-line option overrides the
matching setting: `--only` or `--check` replaces `only`, and `--ignore`
replaces `ignore`. Disabled checks and applied severity overrides are shown in
every output format, so omissions and weakenings are never silent. An invalid
setting exits `3`; so does a downgrade without `--allow-severity-downgrade`,
as in the example above. Two entries naming one check (a check and its
deprecated alias) exit `3` before any downgrade is judged. An applied
override is shown as `X -> Y`, where `X` is the severity it replaced: the
profile's, when the profile overrode the check (`strict-dem` with
`connectivity = "warning"` shows `error -> warning`).

`severity_overrides` relabel verdicts after all checks have run, so they never
change which checks run. A profile's own overrides are different: they apply
as each check finishes. An upgrade such as `strict-dem`'s
`connectivity = "error"` can therefore make later checks `inconclusive`
through the substrate cascade. Upgrading `connectivity` through
`severity_overrides` changes its reported severity and the exit code, but
cascades nothing.

## `emlint relate`

```text
emlint relate DEM CIRCUIT [--context relation_intent=INTENT] [OPTIONS]
```

`emlint relate` compares a DEM file with the reference DEM that Stim derives
from a circuit file. It runs four relation checks:

- `relation_index_domain`: every detector and observable index of the DEM
  exists in the reference;
- `relation_justified_support`: every mechanism of the DEM (its set of
  detectors and observables) occurs in the reference;
- `relation_complete_support`: every mechanism of the reference occurs in the
  DEM;
- `relation_probability_policy` (`warning`): for every mechanism signature
  present in both, the probabilities agree within a tolerance. Mechanisms with
  the same signature are first merged (p ⊕ q = p + q − 2pq) on both sides.

Declare what the DEM is meant to be with `--context relation_intent=...`:

| Intent | Meaning | Checks run |
|---|---|---|
| `derived` | The DEM was derived from this circuit. | All four; `relation_index_domain` also requires as many detectors and observables as the reference. |
| `support_faithful` | The DEM has the same mechanisms, with possibly different probabilities. | The three support checks; `relation_probability_policy` is skipped. |
| `extended` | The DEM may add mechanisms the circuit does not have. | `relation_index_domain` and `relation_complete_support`; `relation_justified_support` and `relation_probability_policy` are skipped. |

Without `relation_intent`, the three support checks are `inconclusive` and
`relation_probability_policy` is skipped (exit `2`). When
`relation_index_domain` fails, `relation_probability_policy` is
`inconclusive`, since signatures cannot be matched.

**Error probabilities are compared only under `derived`.** The default
tolerance is absolute, `1e-6`; the Python API `relate()` takes
`probability_tolerance` and `probability_tolerance_mode` (`absolute` or
`relative`; the tolerance must lie in [0, 1)). A relative tolerance is a
heuristic: no error bound is derived for it. Under the absolute default, a
signature within `1e-6` also fails when its relative deviation exceeds `1e-6`:
a rate bug proportional to `p` differs by about `p²` in absolute terms and
would otherwise pass at realistic `p`. Every result states the largest
relative deviation. Passing a looser absolute `probability_tolerance` turns
the relative criterion off, and the result says so. A DEM printed with fewer
digits than Stim can exceed it from rounding alone; rerun with
`probability_tolerance_mode="relative"` and a looser tolerance to tell
rounding from a bug. Only shared signatures are compared; a signature present
on one side only is the support checks' concern. A signature on one side only
whose merged probability is at most `1e-15` (an `error(0)` line, for example)
changes no distribution: the support checks list it in their message and do not
fail on it; a negative or `NaN` rate is never ignored.
Under the other intents a DEM whose probabilities differ from the circuit's
can pass, and every report says so: the text output prints
`[probabilities not compared]` with the reason, and JSON and SARIF carry
`diagnostics.relation` with `"probabilities_compared": false` and a `reason`.
A passing run says nothing about device faithfulness or circuit correctness.

**Decomposition hints (`^`) are not compared either.** A mechanism is compared
by its merged set of detectors and observables, so a DEM whose `^` components
differ from the reference's can pass. `--decompose-errors` only decides
whether Stim must be able to decompose the reference.
`diagnostics.relation` carries `"decomposition_compared": false`.

An input whose flattened circuit has more than 1,000,000 instructions, or
whose flattened DEM has more than 1,000,000 mechanisms or detectors, makes
all four checks `inconclusive` (exit `2`), with the sizes under
`diagnostics.reference_derivation.not_derived`.

Options:

- `--format text|json|sarif` and `--severity error|warning|info`, as for
  `emlint check`.
- `--context KEY=VALUE`, validated by the [context schema](context-schema.md).
- `--decompose-errors` / `--no-decompose-errors`,
  `--approximate-disjoint-errors` / `--no-approximate-disjoint-errors`,
  `--flatten-loops` / `--no-flatten-loops`: the options used to derive the
  reference DEM. `--decompose-errors` defaults to off (`^` hints are never
  compared, and many qLDPC circuits cannot be decomposed); the other two
  default to on. With `--decompose-errors`, a circuit Stim cannot decompose
  makes all four checks `inconclusive` (exit `2`) with Stim's message; a
  circuit with no reference DEM at all (for example non-deterministic
  detectors) exits `3`. The report records the options under
  `diagnostics.reference_derivation`.

`format`, `severity` and `context` can also come from `[tool.emlint]`. Exit
codes follow the [shared contract](#exit-codes); an unreadable or unparseable
DEM or circuit exits `3`.

```bash
emlint relate memory.dem memory.stim --context relation_intent=derived
```

## `emlint equiv`

```bash
emlint equiv before.dem after.dem [--require LEVEL] [--map FILE]
             [--tolerance T] [--search-relabelling]
             [--format text|json]
```

Compares two DEMs. **Provisional in this release:** its flags and JSON fields
are outside the [stability promise](stability.md), and it has no MCP tool or
SARIF output yet.

**The relation.** Two DEMs are *equivalent* when Stim's sampler gives
identically distributed detector and observable records for both, so no
decoder with fixed settings, logical error rate or detection statistic can
tell them apart. For rates below `1/2` that holds exactly when they declare the
same detectors and observables and have the same *normal form*: one class per
nonempty set of targets that a line flips (targets written an odd number of
times), with the rates of its lines combined by exclusive-or (XOR), and classes
of rate 0 dropped. `REPEAT` blocks are unrolled first; only `identical` also
compares them.

**The ladder, always shown in full.** Each level is computed on its own:

| Level | Holds when | Who needs it |
|---|---|---|
| `identical` | the same `REPEAT` structure (nesting, counts, `shift_detectors` strides) and the same unrolled mechanism sequence, in order, `^` components included, rates equal | tools that cite mechanism positions or loop structure |
| `same-mechanisms` | the same multiset of mechanisms, `^` components included, rates equal | decoders that rebuild their graph from the mechanism list |
| `same-decomposition` | `equivalent`, and every normal-form class has the same set of `^` decompositions in both DEMs | decoders that build their graph from the `^` components, such as matching decoders, when lines may be split or merged |
| `equivalent` (default) | the same normal form: the same classes, and per class `\|p_A - p_B\| ≤ 64 · 2⁻⁵³ · max(p_A, p_B)` | anything that only samples, and any decoder with fixed settings |
| `close` | normal forms within `--tolerance` | rounded rates, comparisons across implementations |

Every level also needs the same declared detectors and observables.
`identical` and `same-mechanisms` compare rates exactly, so each implies
`same-decomposition`, which implies `equivalent`. `--tolerance` defaults to `1e-6`, the default of `emlint
relate`. `--require` changes only the exit code.

**Also reported.**

- Side invariants: equal detector and observable sets, equal coordinates and
  `^` agreement. Coordinates and `^` never decide `equivalent`.
- The diagnostic diff: the first differing positions, mechanism groups or
  normal-form classes of each level that does not hold.
- The bound: the total-variation distance between the two record
  distributions is at most `1 - Π(1 - d_i) ≤ Σ d_i`, where `d_i` are the
  normal-form rate differences: each class flips independently, so the two
  models can be sampled together so that they differ on class `i` with
  probability `d_i`, and the records differ only if some class does. So is
  the difference in logical error rate of any decoder with fixed settings.
  When the declared detectors or observables differ, the records have
  different shapes and the bound is `1`. It is also `1` when either model
  holds a DEM instruction that was not parsed, which can change the
  distribution arbitrarily. Both values are computed from the
  exact rate differences and
  rounded up, so they never understate the exact bound.
- Class metrics (`class_metrics` in JSON), the two metrics of the DEMVal
  oracle of J. Luo and Y. Suzuki
  ([arXiv:2611.20501](https://arxiv.org/abs/2611.20501)): `unshared`, the number of
  normal-form classes present on one side only with rate above `1e-15`, and
  `max_relative_deviation`, the largest relative rate difference
  `|p - q| / max(p, q)` on shared classes.

**Exact arithmetic and the rounding band.** Each DEM's lines are folded
exactly, in rational arithmetic on the rates as written, so the comparison
adds no rounding of its own. `equivalent` allows a relative band of
`64 · 2⁻⁵³` (about `7.1e-15`) per class for a producer computing one rate by
different floating-point paths: Stim's `decompose_errors=False` and `True`
renderings of one circuit differ by up to 7.6 units of rounding (EMPIRICAL:
142 generated circuits, Stim 1.16.0), and the band leaves 8x headroom. The
band never applies to whether a class is present. A pass that uses it says
so, in the text and in the JSON (`band.used`), next to the total-variation
bound. It is not a tolerance you set: for that, use `close`.

**Rates of 1/2 and above.** There the normal form no longer determines the
distribution. Equal normal forms still prove equivalence. Unequal ones give
`inconclusive`, unless the probability that one detector or observable flips
differs between the two DEMs (each class flips independently, so that
probability is `(1 - Π(1 - 2p)) / 2` over the classes containing it, at any
rate) by more than the producer-rounding band: then the distributions differ
and `equivalent` fails.

**Size limit.** Above a limit on the error lines and detector or observable
declarations after unrolling `REPEAT` blocks (counted from the repeat counts,
without unrolling) in either DEM, every level is `inconclusive` and nothing is
compared. The limit follows the time budget: the budget divided by an estimated
40 µs per mechanism (250,000 for the default 10 seconds), at most 1,000,000, and
1,000,000 with no budget; the reason names the budget that would allow the
input. Loading and validation always run to completion, so a larger input could
not finish within the budget. The estimate is conservative on the machines
measured (about 32 µs), not a guarantee; the report gives both sizes, and `side_invariants`, `bound` and
`class_metrics` are empty. Invalid rates are still rejected (exit `3`)
whatever the size. A few-line DEM with a large `REPEAT`
count would otherwise take minutes and gigabytes to unroll.

**Time budget.** `--time-budget SECONDS` (Python: `time_budget_s`, default 10
seconds; `None` in Python for no budget) bounds the comparison's wall-clock
time. When it runs out, every level is `inconclusive` (exit `1`) and the
report gives only the reason; nothing is decided, so an expired budget is never
a pass. Comparisons grow about linearly with the number of mechanisms (about
12 s for 111,000 mechanisms on one core), so pass a larger budget for large
inputs; a larger budget also raises the size limit. The deadline is checked
between steps and every few thousand mechanisms: a step in progress finishes
first. Invalid input is rejected
(exit `3`) whatever the budget.

**Relabelling.** Detector and observable labels are compared as written. A
rewrite that renumbers them needs a declared map, `--map FILE`, which sends
labels of the second DEM to labels of the first; unmapped labels keep their
index:

```json
{"detectors": {"0": 1, "1": 0}, "observables": {}}
```

An undeclared relabelling is never guessed. `--search-relabelling` runs a
bounded search for one (graph isomorphism, so it can be slow and may report
`inconclusive`) and prints the map it finds, but the command then always exits
`1`: declare the map to make the comparison count.

**Limits.**

- **Decoders rebuilt from the model.** `equivalent` covers the sampled
  distribution, so any decoder with fixed settings. A decoder that rebuilds
  itself from each DEM's mechanism list, `^` hints included, is covered only by
  `same-mechanisms`. This matters in practice: a rate-conversion bug that kept
  every rate within `1e-6` but changed the `^` decomposition made a matching
  decoder rebuilt from the buggy DEM fail 2.6 to 3.4 times as often while
  `close` held. The report adds a note saying so whenever the decomposition
  differs (`decomposition_agrees` is `no`), or `equivalent` or `close` holds
  while `same-mechanisms` does not.
- **Scope.** A regression check within one pipeline with stable detector
  numbering, and for passes that rewrite DEMs. It compares two DEMs, not two
  circuits, and it says nothing about code distance.
- **Cost.** Linear in the size of the *unrolled* DEMs, plus a sort.

```bash
emlint equiv before.dem after.dem
emlint equiv before.dem after.dem --require identical --format json
```

From Python, `emlint.equiv(a, b, require=..., detector_map=..., observable_map=...)`
returns the same report; `.exit_code`, `.to_dict()` and `.format_text()` give
the exit code, the JSON object and the text.

## `emlint verify-witness`

```text
emlint verify-witness PATH INDICES [--decompose-errors] [--format json|text]
```

`emlint verify-witness` checks a claimed logical fault: that the mechanisms at
`INDICES` together trigger no detector and flip at least one observable. Use
it to confirm a counter-example independently, for example the
`witness_indices` that the `distance` check reports.

- `PATH` is a DEM file, or a Stim circuit if its name ends in `.stim`.
- `INDICES` is a comma-separated list of zero-based indices into the
  flattened model: `REPEAT` blocks expanded, one entry per `error`
  instruction, mechanisms with probability `0` dropped.
- `--decompose-errors` converts a `.stim` circuit with
  `decompose_errors=True`. With a DEM input it exits `3`.
- `--format json` (the default) prints one JSON object on standard output
  with `status` (`logical_fault`, `not_a_witness` or `invalid_input`), the
  detector and observable XORs and the `weight`. `--format text` prints one
  line; invalid-input messages go to standard error.

A confirmed fault of weight `w` shows that the mechanism-count distance is at
most `w`; it rules out no smaller fault. Exit codes are listed
[above](#exit-codes).

```bash
emlint verify-witness model.dem 0,1 --format text
```

## `emlint-mcp`

```text
emlint-mcp [--timeout SECONDS] [--memory-limit MIB] [--root DIR]
emlint-mcp --install-skill DIR
emlint-mcp --print-skill
```

With no option, `emlint-mcp` runs a Model Context Protocol (MCP) server over
standard input and output for coding agents. Its tools run the `emlint` CLI
and return the JSON report and exit code unchanged.

- `--timeout SECONDS` stops a lint that runs longer than `SECONDS` (default
  `120`). The tool then returns an error with no verdict and no exit code.
  The value must be a positive, finite number.
- `--memory-limit MIB` caps the address space of each lint subprocess
  (default `4096`; `0` disables it; Linux only). On macOS, which refuses the limit,
  the default run applies none and says so on standard error, and an explicit
  value exits `3`.
- `--root DIR` is the directory a `path` argument must resolve under
  (default: the directory the server starts in).
- `--install-skill DIR` copies the emlint agent skill to
  `DIR/emlint/SKILL.md` and exits, for example
  `emlint-mcp --install-skill ~/.claude/skills`.
- `--print-skill` prints the agent skill and exits.

An invalid `emlint-mcp` option (for example `--timeout 0`) exits `3`, like a
usage error of any `emlint` command. The [MCP server page](mcp.md) describes
the tools, their errors and a sample session.

## CI guidance

Use the default severity when every error or warning should fail the job:

```yaml
- name: Lint DEM
  run: emlint check circuit.dem
```

Use `--severity error` when warnings should not block. Warning findings are
then left out of the output, and the job passes when there is no error
finding:

```yaml
- name: Lint DEM errors
  run: emlint check circuit.dem --severity error
```

Do not treat every nonzero exit code alike: `1` is an error-severity finding,
`2` is warnings or inconclusive results only, and `3` means emlint could not
lint the input or the configuration is invalid.

## Examples

Check a file:

```bash
emlint check circuit.dem
```

Check raw DEM text:

```bash
emlint check 'error(0.01) D0 L0
detector D0'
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

Check several files, a directory tree, a quoted glob, or standard input:

```bash
emlint check a.dem b.dem
emlint check dems/
emlint check 'dems/**/*.dem' --format sarif > emlint.sarif
python build_dem.py | emlint check -
```

Report only error-severity findings:

```bash
emlint check circuit.dem --severity error
```

Lint a Stim circuit, or a stabilizer code specification:

```bash
emlint check memory.stim --circuit
emlint check --codes steane.json
```

## Python input distinction

The Python function `emlint.check()` accepts raw DEM text, `pathlib.Path`
objects, and, for backward compatibility, existing file paths given as
strings. Use `Path("circuit.dem")` when you want file input to be unambiguous.
`emlint.check("")` lints the empty DEM (a vacuous report), not the current
directory. An empty `checks={}` selection raises `ValueError`.

## CI, pre-commit, pytest, and sinter integration

### Reusable GitHub Action (`action.yml`)

```yaml
- uses: MathysRennela/emlint@v0.2.8
  with:
    source: path/to/model.dem
    severity: error
    upload-sarif: "true"
```

| Input | Default | Meaning |
|---|---|---|
| `source` | required | A `.dem` file, a directory, a quoted glob pattern, or raw DEM text. |
| `circuit` | `"false"` | `"true"` lints Stim circuits (`.stim`) with `emlint check --circuit`; a directory is then searched for `.stim` files. |
| `profile` | none | A profile name, for example `strict-dem`. |
| `only` | all | Comma-separated checks to run. |
| `ignore` | none | Comma-separated checks to skip. |
| `severity` | `warning` | Minimum severity to show and fail on: `error`, `warning` or `info`. |
| `context` | none | One `KEY=VALUE` per line, each passed as `--context`. |
| `upload-sarif` | `"true"` | Upload a SARIF report to GitHub code scanning. |
| `sarif-file` | `emlint-results.sarif` | Where the SARIF report is written. |
| `emlint-version` | latest | A version specifier, for example `==0.2.8`. |
| `python-version` | `3.12` | Python version to set up. |

The Action's `exit-code` output and the step's exit status follow the
[exit-code contract](#exit-codes). It also writes a summary to the job page.

An advisory job that lints a directory of circuits without blocking the pull
request:

```yaml
name: emlint (advisory)
on: [pull_request]
permissions:
  contents: read
  security-events: write   # for the SARIF upload
jobs:
  emlint:
    runs-on: ubuntu-latest
    continue-on-error: true   # advisory: report, never block
    steps:
      - uses: actions/checkout@v7
      - uses: MathysRennela/emlint@v0.2.8
        with:
          source: circuits/
          circuit: "true"
          severity: error
```

Each circuit is converted to its DEM, and both the circuit checks and the DEM
checks run. A circuit that Stim cannot read, for example one with a `T` gate,
is listed as unlintable with the instructions that block it, and the run exits
`3`. `continue-on-error` keeps that from failing the pull request; the job
summary and the `exit-code` output still show it. To make the job blocking,
remove `continue-on-error`.

### Remote pre-commit hook (`.pre-commit-hooks.yaml`)

```yaml
repos:
  - repo: https://github.com/MathysRennela/emlint
    rev: v0.2.8
    hooks:
      - id: emlint-errors-only
```

Each hook passes every staged `.dem` file to a single `emlint check` run and
fails the commit on any nonzero aggregate exit code. The `emlint` hook
therefore blocks on warnings too; `emlint-errors-only` passes
`--severity error`, so only errors and unlintable files block.

### Pytest helper (`emlint.testing`)

```python
import stim
from emlint.testing import assert_valid


def test_generated_surface_code_dem():
    circuit = stim.Circuit.generated(
        "surface_code:rotated_memory_z",
        distance=3,
        rounds=3,
        after_clifford_depolarization=0.001,
    )
    assert_valid(circuit, dem_options={"decompose_errors": True})
```

`assert_valid` raises `AssertionError` with a readable summary on an error or
warning finding, or on an `inconclusive` result. Relax this with
`allow_warnings=True` or `allow_inconclusive=True`. It also fails on a vacuous
report (a DEM with no error mechanisms): pass `allow_vacuous=True` to accept
an empty noise model on purpose. An empty `checks={}` selection raises
`ValueError`.

### Before a `sinter` sweep

Lint each task's circuit with `assert_valid` before sampling:

```python
import sinter
import stim
from emlint.testing import assert_valid

tasks = [
    sinter.Task(
        circuit=stim.Circuit.generated(
            "surface_code:rotated_memory_z",
            distance=d,
            rounds=d,
            after_clifford_depolarization=0.001,
        ),
        json_metadata={"d": d},
    )
    for d in (3, 5)
]
for task in tasks:
    assert_valid(task.circuit, allow_warnings=True)
```
