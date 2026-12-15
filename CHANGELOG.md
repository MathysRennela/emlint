# Changelog

Versions follow [Semantic Versioning](https://semver.org/).

emlint is a static linter for Stim detector error models (DEMs). The format of
this file follows [Keep a Changelog](https://keepachangelog.com/).

## [Unreleased]

## [0.2.8] — 2026-12-15

### Breaking changes

Before 1.0, `0.2.z` releases may carry breaking and severity changes; the
notable behaviour and verdict changes in this release are:

- **`strict-dem` lowers `connectivity` from `error` to `warning`.** Declare
  `single_decoding_graph=true` to keep exit code `1` on a split graph.
- **`emlint relate` defaults `decompose_errors` to `False`** (previously
  `True`). Pass `--decompose-errors` (or `decompose_errors=True`) to restore
  decomposed reference derivation.
- **`boundary_symmetry` left `strict-dem`, `surface-code` and
  `subsystem-code`** (kept in `graphlike` and via `--only boundary_symmetry`).
- **`relation_probability_policy` now also checks relative deviations (`1e-6`)**
  under the default absolute tolerance, so a DEM rounded to fewer digits than
  Stim can warn (exit `2`) where it previously exited `0`.
- **`high_probability_mechanisms` removes the `high_combined_probability`
  cause** and judges folded events rather than raw lines (reporting folded rates
  in `mechanisms`), while semantic checks (`detectability`,
  `observable_coverage`, `connectivity`, etc.) now ignore rate-0 and
  self-cancelling lines.
- **`emlint check --codes` always reports `num_observables` from `k_computed`**
  rather than `k_claimed`.

### Added

- **Multi-layer `Report.layer` and typed `SubjectSummary`**: `Report`
  gains additive `layer` (`"dem"`, `"circuit"`, `"codes"`, `"relation"`) and
  `subject` (`DemSummary`, `CircuitSummary`, `CodeSummary`) fields, emitted in
  JSON and SARIF run properties and used by `format_text` and `is_vacuous` in
  place of the `profile == "codes"` sentinel. Legacy `num_detectors`,
  `num_observables`, and `num_error_mechanisms` remain mirrored for v0.2.8
  backward compatibility.

- **`emlint equiv A B` and `emlint.equiv(a, b)`**: compare two DEMs on
  a five-level ladder, `identical`, `same-mechanisms`, `same-decomposition`,
  `equivalent` (default) and `close`, always reported in full with a diagnostic diff, side
  invariants, a bound on the total-variation distance between the two record
  distributions (and so on any fixed decoder's logical error rate; decoders
  rebuilt from each DEM's mechanism list or `^` hints are not covered by
  `equivalent` and require `same-mechanisms`), the
  number of normal-form classes on one side only and the largest relative
  rate deviation on shared classes (the two metrics of the DEMVal oracle of
  J. Luo and Y. Suzuki, arXiv:2611.20501). Rates are folded
  exactly (rational arithmetic); `equivalent` means the same classes and, per
  class on `[0, 1/2)`, rates within a producer-rounding band of `64 * 2^-53`
  relative, disclosed when used. At rates of 1/2 and above, where the normal
  form no longer determines the distribution, unequal normal forms are
  `inconclusive` unless the probability that one detector or observable flips
  differs beyond that band, in which case `equivalent` fails;
  `identical` and `same-mechanisms` compare rates exactly and also, for
  `identical`, `REPEAT` structure. `--require LEVEL` picks the level that decides the
  exit code: `0` when it holds, `1` when it fails or is `inconclusive`, `3` on
  invalid input. An undeclared relabelling is never guessed: `--map FILE`
  declares one, and `--search-relabelling` reports a candidate but never exits
  `0`. Provisional: outside `docs/stability.md`, no MCP tool or SARIF yet.
  Circuit pairs are not compared yet. `--time-budget SECONDS`
  (`time_budget_s`, default 10 s) bounds the comparison's wall-clock time;
  when it runs out every level is `inconclusive`. Above a size limit that
  follows the budget (error lines and declarations after unrolling `REPEAT`
  blocks, counted without unrolling; the budget divided by 40 µs, so 250,000
  by default, at most 1,000,000), every level is `inconclusive` and nothing is
  compared. Six silent defects that Luo and Suzuki
  found in real DEM producers are acceptance tests, each caught by both `equiv` and `relate`.

- **Each DEM check declares its level.** `CheckSpec` gains `level`
  (`representation`, `semantic` or `intent`) with `consumer` (the convention a
  representation check enforces) or `hypothesis` (what an intent check's
  failure refutes). The registry rejects an `error`-severity check that names
  neither, and `tests/test_semantic_invariance.py` now takes its lists from
  the registry. `docs/checks.md` gains a Levels section, states the semantic
  domain (rates in `[0, 1/2)`) and redefines `error` as a defect relative to
  the named hypothesis or convention. The MCP `list_checks` tool reports
  `level` and `judges`. No verdict changed.

- **`equiv` and `relate` share one normal-form core** (`emlint/normal_form.py`):
  the exclusive-or (XOR) fold of rates per flipped set, the `1e-15` cutoff for
  classes on one side only, and the per-class relative deviation. They had four
  copies between them. No result changes.

- **`distance` circuit-input mode is shipped as `DEM014`** (`emlint/circuits/distance.py`):
  `emlint check --circuit --only distance --context expected_distance=D` takes
  a noisy circuit and asks whether its fault distance is below `D`. It is
  opt-in, `error` severity, and refutation only: it reports a counter-example
  when it finds one and never certifies a pass (omitting `expected_distance`
  skips). A refutation is re-validated on
  the detector error model before it is reported. It returns `inconclusive`
  (never a pass) when the circuit expands past 1,000,000 instructions, when
  `time_budget_s` runs out (the budget includes circuit lowering), under
  `approximate_disjoint_errors=True`, or under `decompose_errors=True`. The
  circuit is lowered to an
  **undecomposed** detector error model, so each mechanism is one fault class.
  A refutation is reported only when every witness mechanism is realised by one
  circuit fault location whose effect is that mechanism's symptom and the
  witness fault locations are mutually compatible in a single shot (no two
  locations are mutually exclusive branches of the same noise instruction whose
  product Pauli has zero probability); otherwise it is withheld as
  `inconclusive`. See
  [Opt-in circuit checks](docs/checks.md#opt-in-circuit-checks).

- **`--circuit-contracts FILE` makes the intent circuit checks usable from
  the command line.** `noise_model_intent` (`expected_noise`),
  `fault_propagation_weight` (`gadget_contract`) and `logical_action`
  (`declared_action`, `stabilizers`) used to be skipped on every CLI run
  because their declarations were Python keyword arguments. A TOML or JSON
  file now declares them, one table per check, with the shapes the Python API
  takes (`emlint/circuits/contracts.py`). The file is validated before any
  target is linted: an unknown table or key, a malformed value, or a table
  for a check the run does not select exits `3`.

### Fixed

- **`emlint equiv --search-relabelling` reads tagged DEMs.** Its internal
  text parser (`emlint/equiv/parser.py`) rejected Stim instruction tags
  (`error[tag](p)`) and `#` comments; it now ignores both (`strip_tags`).
  Tags carry no semantics in the `.dem` format.

- **`boundary_symmetry` no longer reads a detector-free `^` component as a
  distance-0 logical.** Stim's `decompose_errors=True` can split a fault into
  a part with detectors and a part with observables only (`D0 D1 ^ L2`). The
  check made the observable-only part a graph edge, so `L2` read distance 0:
  160 of its 176 firings on DEMs from the public
  [qldpc-challenge](https://github.com/unitaryfoundation/qldpc-challenge)
  benchmark were this artifact. Such a part is now left out, as Stim's
  `shortest_graphlike_error` and PyMatching do, and the result says how many
  were left out (`dropped_detector_free_components` in failure data). A fault
  whose parts all lack detectors still reads distance 0.

- **`high_probability_mechanisms` no longer hides a high line behind an
  undefined sibling.** A line above the threshold that shared its target set
  with a negative or NaN line was not judged: the event was skipped and the
  result was `inconclusive`, although the documented contract is
  "inconclusive unless another finding already fails". The fold does not
  judge such an event, so its lines are now judged as written, as lines
  outside `[0, 1/2)` already were: the high line fails and the message says
  the undefined line was not judged. The message also counts distinct target
  sets instead of reported lines. Found by Hypothesis in
  `tests/test_check_oracles.py`, which failed intermittently in CI; the
  failing model is now a fixed `@example`.

- **`high_probability_mechanisms`: an undefined sibling no longer hides a
  coin flip either.** The `coin_flip` finding skipped a target set holding a
  negative or NaN line, so `error(0.5) D0 D1` next to `error(nan) D0 D1` was
  not reported as a coin flip, and the `gauge_detectors` alias (coin flips
  only) returned `inconclusive`. Its lines are now judged as written, as for
  `high`: a valid line within `tol` of 0.5 fails, since folding it with any
  rate q in `[0, 1]` stays within `tol` of 0.5 (the fold minus 1/2 is
  (p − 1/2)(1 − 2q)).

- **Two rate-1 lines on the same target set no longer count as faults in the
  semantic and intent checks.** Their events fold by XOR (`1 ⊕ 1 = 0`), so
  `error(1) L0` written twice never flips `L0`, yet `detectability` failed at
  `error` on it. The ten checks that judge the DEM's noise now set such lines
  to rate 0 in pairs (keeping one when their number is odd), including pairs
  that only meet across `REPEAT` iterations. `probability_bounds` still warns
  on each rate of 1. Common path unchanged: the work is done only when a model
  has two or more lines of rate 1.

- **`high_probability_mechanisms` judges events, not lines.** The `high` and
  `coin_flip` findings now judge each target set at the XOR fold of the rates
  of its lines and report it that way, so splitting, merging or reordering
  lines that keep the distribution leaves the whole result unchanged
  (verdict, cause, counter-example, message). Before, `coin_flip` read each
  line as written, so splitting an `error(0.4999995) D0 D1` line changed the
  verdict under `threshold=0.6` or `allow_erasure`; and a split high rate was
  reported with the undocumented cause `high_combined_probability`, which is
  gone: every `high` hit has cause `high_probability_mechanism`, and its
  `mechanisms` entries are events at their folded rate (12 significant
  digits). Lines with a rate outside `[0, 1/2)` above the threshold are still
  reported as written. `emlint check --localize` resolves an event to its lines.
- **`relate` support checks ignore one-sided zero-probability mechanisms.**
  `relation_justified_support` and `relation_complete_support` failed at
  `error` on a signature present on one side only with merged probability at
  most `1e-15`, such as an added `error(0) D0 D5`, which changes no
  distribution. They now list it in the message and do not fail on it.

- **`high_probability_mechanisms` speed after the combined-rate finding.** The
  combined-rate test added in this release built the cross-scope reduction,
  which reads every flattened mechanism, on every run. It now first bounds,
  from the repeat templates, the combined rate any group of lines could reach,
  and builds the reduction only when that bound passes the threshold. On a
  distance-7, 100-round surface-code memory DEM the check alone went from about
  220 ms back to about 50 ms, and the default battery from about 750 ms to
  about 620 ms. No result changed: 3,512 results on 1,554 models were
  identical with and without the skip.
- **`mechanism_time_span` coverage counts inside repeats.** A `REPEAT` block
  whose iterations share detector IDs (zero stride) is evaluated once, but its
  mechanisms were also counted once, so the partial-coordinate disclosure
  understated the unexamined share (for example "1 of 13" instead of "30 of
  42") and the local class could report a verdict where the expanded model is
  "coverage too partial". Counts are now weighted by the iterations; the
  overall status was already the same.
- **Counts inside repeats evaluated without expansion.** `boundary_symmetry`
  counted a non-graphlike mechanism inside a zero-stride `REPEAT` once instead
  of once per iteration (message and `non_graphlike_count`); `duplicates` did
  not multiply its mixed-group and skipped-group counts by the iterations; and
  the folded rate of a zero-stride duplicate group lost precision for rates
  near `1e-12` or below. All three now match the expanded model; no verdict
  changed.
- **`distance` invalid-rate witness inside a repeat.** When a mechanism inside
  a `REPEAT` body has a rate that is not a finite number in `[0, 1]`, the
  inconclusive message showed it with body-relative detector IDs; it now shows
  the first instance with absolute IDs, as the other checks do.

### Changed

- **`emlint relate` derives its reference undecomposed by default.**
  `decompose_errors` now defaults to `False` in `emlint.relate`, the four
  `relation_*` predicates and `emlint relate` (`--decompose-errors` turns it
  back on). `relate` never compares `^` hints, and with the old default it
  raised on circuits Stim cannot decompose (21 of 52 sampled
  `qldpc-challenge` circuits). With `--decompose-errors`, such a circuit now
  makes all four checks `inconclusive` with Stim's message instead of a
  traceback; any other failure to derive the reference DEM still raises (CLI
  exit `3`). Reports record `"decompose_errors": false` under
  `diagnostics.reference_derivation`.
- **Faster DEM reading and the combined-rate skip test.**
  `from_stim_dem`, the error-model validation and the combined-rate bound
  allocate less per mechanism: on a 130,380-mechanism `qldpc-challenge` DEM,
  `emlint.check` takes 1.9 s instead of 4.1 s. No result changes.
- **Circuit contexts lower the DEM only when it is read.**
  `from_circuit` defers `detector_error_model()` and `from_stim_dem()` until
  `.dem`, `.model` or `.dem_error` is first read; invalid `dem_options` still
  raise at the call. Library callers that run only the circuit checks skip the
  lowering (6.3 s to 0.7 s on a 294,840-mechanism `qldpc-challenge` circuit).
  `emlint check --circuit` reads the DEM at once, so the CLI is unchanged. No
  result changes.
- **Faster code checks.** `CodeModel` caches its GF(2) analysis and the
  `stabilizer_commutativity` result, and builds Pauli bit vectors from their
  non-identity positions, so `check_code` on the 968-qubit
  `qldpc-challenge` code takes 0.05 s instead of 4.8 s. No result changes.

- **`boundary_symmetry` is only in the `graphlike` profile.** It left
  `strict-dem`, `surface-code` and `subsystem-code` (and so
  `strict-dem-circuit` and `surface-code-circuit`), where DEMs usually have one
  observable and the check skips. Select it with `--profile graphlike` or
  `--only boundary_symmetry`.
- **`relation_probability_policy` also compares relative deviations.** Under
  the absolute default (`1e-6`), a shared signature whose relative deviation
  exceeds `1e-6` now fails the check too, at its `warning` severity, and every
  result states the largest relative deviation. An explicitly looser absolute
  tolerance turns the relative criterion off, and the result says so. A rate bug proportional to `p`
  differs by about `p²` in absolute terms: a conversion bug that writes
  `q = p/3` for the independent Pauli components of a depolarizing channel
  (found by J. Luo and Y. Suzuki, arXiv:2611.20501) passed the absolute tolerance at `p ≤ 5e-4` and now fails. No error bound is
  derived for the relative criterion. A DEM printed with fewer digits than
  Stim may now warn where it passed (exit `2` instead of `0`); the hint says
  how to tell rounding from a bug. The relative mode is unchanged.

- **`strict-dem` no longer raises `connectivity` to `error`.** A disconnected
  decoding graph is now a `warning` under `strict-dem`, as with no profile, and
  becomes an `error` only when the run declares `single_decoding_graph=true`
  (`--context single_decoding_graph=true` or `[tool.emlint.context]`). The
  override failed correct circuits: in a Stim memory circuit whose only noise
  is before-round data depolarization, no fault can flip the final-layer
  detectors, so the graph splits, `strict-dem` exited `1`, and the error turned
  downstream checks `inconclusive`. **Migration:** to keep exit code `1` on a
  split graph, declare `single_decoding_graph=true`. A
  `severity_overrides` entry `connectivity = "warning"` under `strict-dem` is
  no longer a downgrade and no longer needs `--allow-severity-downgrade`.
- **`mechanism_arity` and `observable_independence` no longer expand `REPEAT`
  blocks.** Both now evaluate one template per repeat-body position, so their
  cost no longer grows with repeat counts; verdicts are unchanged (proved for
  both checks, and confirmed by randomized comparisons with the flattened
  model). `observable_independence` output is
  identical. `mechanism_arity` now reports, like `detectability`, one witness
  per repeat-body position at its first iteration: its message reads
  "Found N mechanism(s) across K distinct location(s)" when the two differ,
  `counter_example_data` lists one entry per location in `mechanisms`,
  `offending_detector_sets` and `offending_components`, and gains
  `location_count`; `hyperedge_count` and `arity_histogram` still count every
  instance.
- **`connectivity` names detectors no mechanism touches.** When some components
  of a split graph are declared detectors that no mechanism touches, the
  message now says so and lists them, and `counter_example_data` gains
  `untouched_detectors`. Such detectors can never fire; the old message blamed
  a missing edge between regions.
- **Two checks now judge what the DEM describes, not how it is written.**
  The `high` finding of `high_probability_mechanisms` also fails when several
  lines flip the same targets and their combined rate, the XOR fold, exceeds
  the threshold although each line does not (new `combined` data); before,
  splitting one high-rate line into several lower ones hid it.
  `correctability` also compares the targets each mechanism actually flips
  (the XOR of its `^` components) when components share a detector; before,
  overlapping components could hide a weight-2 undetectable logical. Stim never
  writes overlapping components, so Stim output is unaffected by the second
  change. Both can turn a previous pass into a `warning`
  (see [How to read this page](docs/checks.md#how-to-read-this-page)).
- **Lines that can never fire are ignored by the checks that judge the
  noise.** A line with rate 0, or whose targets cancel, changes nothing in
  the distribution the DEM describes. `detectability`, `sensitivity`,
  `observable_coverage`, `correctability`, the `high` finding of
  `high_probability_mechanisms`, `mechanism_time_span`, `connectivity` and
  `boundary_symmetry` now ignore them, as `observable_independence`,
  `detector_redundancy` and `distance` already did for rate 0. So
  `error(0) L0` no longer fails `detectability` (`error`), no longer makes
  `L0` covered for `observable_coverage` (`error`), and a detector only a
  rate-0 line touches is reported dead. A DEM whose lines all have rate 0 or
  flip nothing is skipped by these checks (reason `no_live_mechanisms`).
  `probability_bounds` still fails every rate of 0 at `error`, so a normal run
  on such input still exits `1`. Every semantic check now gives the same
  result on a DEM and on its normal form
  (`tests/test_semantic_invariance.py`).
- **`duplicates` counts locations like the other checks.** Inside a `REPEAT`
  block evaluated without expansion, "distinct location(s)" and
  `location_count` now count repeat-body positions, as `correctability` and
  `detectability` do; `signature_count` still counts every instance. Before,
  both numbers counted instances and were always equal.

- **Code reports count the computed logical qubits.** The report of
  `emlint check --codes` (and `emlint.codes.check_code`) set
  `num_observables` from `k_claimed` when one was declared; it now always
  reports `k_computed = n - rank S`, on the rank-reduced generating set, so a
  wrong claim no longer shows in the report header. No verdict changes:
  `logical_dimension_corank` still reports the claim against the computed
  value. The text header reads `Logical qubits (computed)`. When `-I` is in
  the generated group (anticommuting generators or a sign clash), `n - rank S`
  is no logical dimension and can be negative: the report then carries `0`,
  and `diagnostics["logical_dimension"]` and the header say why.

## [0.2.7] — 2026-12-06

This release reorganizes the default DEM check battery after a review of what
each check catches, and makes the command-line interface (CLI) stricter: every
usage error and every empty check selection now exits `3`. It adds the code
layer (`emlint check --codes`), `emlint relate`, `emlint verify-witness`, an
opt-in refutation-only `distance` check, stable rule IDs, multi-target runs and
an MCP (Model Context Protocol) server for coding agents. Despite the patch-level
number, it contains breaking changes: before 1.0, any release may change the
stable surface ([docs/stability.md](docs/stability.md)), and by maintainer
decision releases keep the 0.2.z numbering, with breaking changes listed
here, until the 0.3.0 milestone. Version 0.2.6 was
published on GitHub only, so PyPI users upgrading from 0.2.5 also get the 0.2.6
changes listed further down. If you cannot update your jobs yet, pin
`emlint==0.2.5`.

### Highlights

- **A reorganized default check battery.** Overlapping checks are merged, two
  new checks (`observable_independence`, `detector_redundancy`) run by default,
  and stable rule IDs (`DEM001` to `DEM015`) and `cause` tags label every result.
- **A stricter command line.** Every usage error and every empty check
  selection exits `3`, and `emlint check` takes several files, directories,
  globs or standard input in one run.
- **New commands.** `emlint check --codes` (stabilizer-code layer),
  `emlint relate` (DEM against circuit), `emlint verify-witness`, and
  `--localize` (flagged mechanism back to circuit instructions).
- **New checks.** An opt-in, refutation-only `distance` check and seven opt-in
  circuit checks, plus the `logical_action` circuit check.
- **Integrations.** An MCP server for coding agents (`emlint-mcp`) and a
  reusable GitHub Action that uploads code-scanning results.

### Upgrading from 0.2.5

These changes can change your exit codes, break your scripts or break your
Python calls. Each item says what to do.

1. **Usage errors exit `3`, not `2`.** Every subcommand now exits `3` on an
   unknown flag, a bad option value (`--format xml`), a missing source,
   `--dem-option` without `--localize` or `--circuit`, or
   `--pairing-tolerance` without `--localize`. Treat `3` as
   "nothing was linted"; `--help` and `--version` still exit `0`
   ([docs/cli.md](docs/cli.md#exit-codes)).
2. **Time-span checks need a declared round axis.** `hook_errors` and
   `temporal_span` are merged into `mechanism_time_span`, which is skipped
   unless you declare the time coordinate. For Stim-generated circuits, add
   `--context round_axis=-1` ([docs/checks.md](docs/checks.md#mechanism_time_span)).
3. **The default battery changed.** `boundary_symmetry` is opt-in,
   `observable_independence` and `detector_redundancy` are new, and three more
   checks became deprecated aliases (see [Deprecated](#deprecated)). Select
   `--check boundary_symmetry` if you relied on it, and move configurations to
   the new names ([docs/checks.md](docs/checks.md#production-checks)).
4. **Profiles report more.** The `strict-dem`, `graphlike` and
   `surface-code` (formerly `surface-code-circuit`, see item 10) profiles now
   include `high_probability_mechanisms`,
   so they also warn on mechanisms with `p > 0.3`. Expect exit `2` where such
   mechanisms exist ([docs/checks.md](docs/checks.md#high_probability_mechanisms)).
5. **Some verdicts changed.** A `duplicates` signature collision alone is now
   `info` (exit `0`, not `2`), `detectability` no longer reports
   `inconclusive` when only data keys are declared, and `probability_bounds`
   now fails `p = 1` (warning). In Python, a directly built model with
   `p > 1` now fails at `error`; from the command line Stim refuses such a DEM
   (exit `3`), as before. Update jobs that expected the old codes ([docs/checks.md](docs/checks.md#probability_bounds)).
6. **Empty check selections are invalid.** `--only ""`, `only = []`, or an
   ignore list that leaves no check now exits `3`, and
   `emlint.check(..., checks={})` raises `ValueError`. Omit the selection (or
   pass `checks=None`) to run the default battery
   ([docs/cli.md](docs/cli.md#selecting-checks)).
7. **Invalid configuration exits `3`.** Conflicting `severity_overrides`,
   `--profile ""`, an empty `expected_detector_ids` string, an unknown
   `[tool.emlint]` key (a typo such as `severty` used to be ignored), a
   `dem_assembly` other than `monolithic` or `concatenated`, an invalid
   `fault_provenance`, and invalid `channel_spec` or `allowed_rates` values
   are now rejected (see
   [Breaking changes](#breaking-changes)). Fix the configuration
   ([docs/cli.md](docs/cli.md#project-level-settings)).
8. **Python signatures changed.** `check_observable_independence` and
   `check_detector_redundancy` take no `declared_profile` argument, and their
   flags are keyword-only; every DEM check that takes `max_shown` rejects one
   that is not a positive integer. Pass flags by keyword and drop `declared_profile`
   ([docs/checks.md](docs/checks.md#observable_independence)).
9. **Test helpers reject empty reports.** `emlint.testing.assert_valid`
   fails on a DEM with no error mechanisms. The `emlint.sinter` module is
   removed: call `assert_valid` on each task's circuit instead. Pass
   `allow_vacuous=True` where that is expected
   ([docs/cli.md](docs/cli.md#pytest-helper-emlinttesting)).
10. **The DEM profile `surface-code-circuit` is now `surface-code`.** On a DEM
    run the old name still works and gives the same result. Under `--circuit`,
    `surface-code-circuit` stays a profile name and now also runs four opt-in
    circuit checks (see Added). Rename the profile in DEM configurations
    ([docs/cli.md](docs/cli.md#profiles)).

### Breaking changes

- **Usage errors.** Every command-line usage error, for every subcommand, exits
  `3` (it was `2`, from Python's `argparse`). This includes `emlint check ""`,
  `--context foo` (no `=`) and an unknown `--format`
  ([docs/cli.md](docs/cli.md#exit-codes)).
- **Empty check selections.** `--only ""`, `--only ","`, `--check ""`,
  `only = []`, and an `--ignore` list or profile (or, in Python,
  `disabled_checks`) that leaves zero checks exit `3`. In Python,
  `emlint.check(..., checks={})` raises `ValueError`, and so does
  `assert_valid(checks={})`. Still valid: `--ignore ""` clears the project
  ignore list, and `--circuit` with only circuit checks selected skips the DEM
  battery ([docs/cli.md](docs/cli.md#selecting-checks)).
- **Default battery.** `hook_errors` and `temporal_span` are merged into
  `mechanism_time_span`, which is skipped unless `round_axis` is declared, so a
  default run no longer gives a time-span verdict. `boundary_symmetry` is
  opt-in ([docs/checks.md](docs/checks.md#production-checks)).
- **Deprecated aliases.** `gauge_detectors`, `aggregate_noise_load` and
  `linear_independence` become deprecated aliases (see [Deprecated](#deprecated)). The new checks
  `observable_independence` and `detector_redundancy` run by default.
- **`duplicates`.** A signature collision alone now fails at `info` severity
  (exit-neutral) instead of `warning`. Clean Stim DEMs that exited `2` on it
  now exit `0` ([docs/checks.md](docs/checks.md#duplicates)).
- **`probability_bounds`.** `p = 1` now fails at `warning` and a finite
  `p > 1` at `error`; both passed before. `(0, 1)` passes, `p = 1` warns,
  anything else is an error. A `p > 1` reaches the check only through a
  directly built `ErrorModel` in Python: Stim refuses such a DEM file (exit `3`)
  ([docs/checks.md](docs/checks.md#probability_bounds)).
- **`detectability`.** It demands `complete_syndrome` only once `circuit_role`
  or a profile is declared. Data keys alone no longer make it `inconclusive`,
  so those runs exit `0` instead of `2`
  ([docs/checks.md](docs/checks.md#detectability)).
- **`mechanism_time_span`** reports `inconclusive` at `warning` severity,
  because it is a heuristic. Exit codes are unchanged.
- **Profiles.** `strict-dem`, `graphlike` and `surface-code` (formerly
  `surface-code-circuit`) now list `high_probability_mechanisms`, so they also
  report mechanisms with `p > 0.3`. `graphlike` also lists
  `observable_independence` and `detector_redundancy`. Under `--circuit`,
  `surface-code-circuit` now adds four opt-in circuit checks; `leakage`
  requires `--circuit` (exits `3` on a DEM run).
- **Noiseless (vacuous) DEMs.** `connectivity` and `observable_independence`
  now return `skipped` on a DEM that declares no error mechanisms, so
  noiseless reference DEMs exit `0` instead of `2` (restoring the v0.2.5
  behavior; a DEM with only `p = 0` mechanisms is still checked).
- **Check scope metadata.** `high_probability_mechanisms` and
  `mechanism_time_span` are now classified `cross_scope` (they were
  `template_local`): a declared `max_load` sums across repeat iterations, and
  the `bulk` class reads boundary rounds from all detectors. Verdicts are
  unchanged; the public contract snapshot changes
  ([docs/stability.md](docs/stability.md#pinned)).
- **Severity overrides.** Two `severity_overrides` entries for one check (for
  example `hook_errors` and `temporal_span`), an invalid severity, or an
  illegal upgrade under an alias name now exit `3`. They exited `0` or `2`
  ([docs/cli.md](docs/cli.md#project-level-settings)).
- **Other configuration.** `--profile ""` and an empty `expected_detector_ids`
  string (command line, configuration or Python) are rejected with exit `3` or
  `ValueError`. An explicit empty list `[]` still declares "no detectors"
  ([docs/context-schema.md](docs/context-schema.md#schema-fields)).
- **Unknown or invalid settings.** An unknown `[tool.emlint]` key exits `3`
  and names the key; it was silently ignored. `dem_assembly` accepts only
  `monolithic` or `concatenated` (a boolean or any other value was a silent
  no-op), and an invalid `fault_provenance` exits `3` before any input is
  read (it made every target unlintable).
- **`--context` with `--circuit`.** An invalid value exits `3`. Before, it raised an
  uncaught exception and exited `1`, which reads as an error finding.
  Declaring `input_kind`, `circuit_checks`, `dem_buildable` or `dem_options`
  exits `3` on every run: `emlint check --circuit` sets these provenance stamps
  itself, and a DEM run must not claim them.
- **`observable_independence` and `detector_redundancy`** are always
  `warning`. They take no `declared_profile` argument (passing it raises
  `TypeError`), and `allow_dependent_observables` is keyword-only, so an old
  positional call fails loudly instead of setting another flag. `max_shown`
  stays positional.
- **`emlint.check`.** A canonical name in `disabled_checks` removes that check
  even when it is also passed in `checks=`. A `ContextSchema` passed as
  `context=` is validated, and an invalid value raises `ValueError`.
- **Test helpers.** `emlint.testing.assert_valid` fails on a vacuous report
  (no error mechanisms). Pass the new keyword-only argument
  `allow_vacuous=True` to accept one
  ([docs/cli.md](docs/cli.md#pytest-helper-emlinttesting)).

### Added

#### Code layer (`--codes`)

- **Code layer.** `emlint check --codes` lints static stabilizer-code
  specifications (Pauli strings, symplectic, JSON or YAML) with five checks,
  rule IDs `QEC001` to `QEC005`: `redundant_stabilizers`,
  `stabilizer_commutativity`, `logical_dimension_corank`,
  `logical_anticommutativity` and `logical_synthesis`. The Python package is
  `emlint.codes`; `emlint.codes.equiv.stabilizer_equality` (`QEC006`) compares
  two codes ([docs/cli.md](docs/cli.md#code-layer---codes)).
- With `--codes`, directories are searched for `*.json`, `*.yaml` and `*.yml`
  files, ignoring case (`*.YAML` is found too). A key given twice in a
  specification is rejected (exit `3`) instead of the last value silently
  winning. Only the command-line `--check`, `--only` and `--ignore` select code
  checks; the project's DEM settings are not applied, and this is disclosed on
  standard error.
- `emlint.codes.check_code` raises `ValueError` ("no checks selected") on an
  empty check selection, and `TypeError` when `checks` or `disabled_checks` is
  a string instead of a list.
- `from_symplectic` accepts lists, tuples or NumPy arrays (NumPy is never
  imported) and rejects boolean and float entries, including `1.0`, with a
  `ValueError` naming the row and column. A code with `k_claimed < 0` or
  `d_claimed < 1` is rejected (exit `3`). `stabilizer_equality` is `skipped`
  when either input's generators multiply to -I, and names the product, as
  for anticommuting generators.
- Severity overrides that name code checks apply and may upgrade them to
  `error`, because all are exact checks over the Galois field of two elements,
  GF(2). `--profile` and `--context` with `--codes` exit `3`. A supplied
  `d_claimed` is reported as unverified: emlint does not certify distance.
#### Comparing and verifying

- **`emlint relate DEM CIRCUIT`** and `emlint.relate(...)` compare a DEM
  against the reference DEM that Stim derives from a circuit, under a declared
  `relation_intent` (`derived`, `support_faithful` or `extended`; without it,
  the result is `inconclusive`). It checks index ranges and mechanism support
  in both directions, so it catches mechanisms missing from the DEM, such as
  dropped decomposed hyperedges ([docs/cli.md](docs/cli.md#emlint-relate)).
- Under `relation_intent=derived`, `relation_probability_policy`
  (`warning`) compares the probability of every mechanism signature present
  in both the DEM and the reference, after merging same-signature mechanisms,
  within a tolerance (absolute `1e-6` by default; `relate()` takes
  `probability_tolerance` and `probability_tolerance_mode`). Under
  `support_faithful` and `extended` probabilities are not compared, and every
  report says so: `diagnostics.relation` carries `"probabilities_compared"`,
  `true` only when that check gave a verdict, and a reason.
  It exits `3` on a DEM or circuit that cannot be parsed, including swapped
  arguments.
- Under `relation_intent=derived`, `relation_index_domain` also requires the
  DEM to declare as many detectors and observables as the reference
  derivation; `support_faithful` and `extended` check index ranges one way.
  Decomposition hints (`^`) are not compared
  (`diagnostics.relation.decomposition_compared: false`). Above 1,000,000
  flattened circuit instructions, DEM mechanisms or DEM detectors, every
  predicate is `inconclusive`.
- **`emlint verify-witness PATH INDICES`** and `emlint.verify_witness(model,
  indices)` check that the listed mechanisms together form an undetectable
  logical fault. The command exits `0` for a logical fault, `1` for a valid
  non-witness and `3` for invalid input; it does not use `2`
  ([docs/cli.md](docs/cli.md#emlint-verify-witness)).
- `verify_witness` accepts an `emlint.ErrorModel` or a
  `stim.DetectorErrorModel` and any integer type, such as NumPy integers.
  Booleans, including NumPy booleans, are rejected.
#### Distance check (opt-in)

- **`distance` check (opt-in, `error`).** Declare a target with
  `--context expected_distance=D` and run `--check distance`: it fails with a
  re-validated logical error of lower weight, otherwise it is `inconclusive`.
  It never passes a declared target, because emlint does not certify distance
  ([docs/checks.md](docs/checks.md#distance)).
- Without `expected_distance`, `distance` reports the graphlike distance as a
  pass (no target was declared, so nothing is refuted), or `inconclusive` with an estimate on hypergraph DEMs. A size-dependent time
  budget (`time_budget_s`; 2 s plus 0.5 ms per mechanism, at most 10 s) ends
  the search with `inconclusive`. The hypergraph estimate can be above or
  below the true distance. A witness is re-validated with the rules of
  `verify_witness` (one shared implementation).
- In one measurement (23 qLDPC circuits, 60 s timeout) it found 4 of 5
  published witnesses of weight 4 or less and none of 18 of weight 5 to 15;
  `inconclusive` is not evidence that no small logical fault exists. Skipped and
  `inconclusive` results carry `passed=False`.
#### MCP server and GitHub Action

- **MCP server for coding agents.** `emlint-mcp` serves the `check_dem`,
  `check_circuit`, `list_checks` and `contract` tools over standard input and
  output. Lint tools return the CLI's JSON report and exit code unchanged
  ([docs/agent-integration.md](docs/agent-integration.md#mcp-server-and-installable-skill)).
- `emlint-mcp --timeout SECONDS` (default 120) kills a slow lint and returns a
  tool error ("no verdict") with no exit code. Unknown tool arguments are also
  rejected as tool errors, and the `contract` tool lists these errors. An
  invalid `emlint-mcp` option (for example `--timeout 0`) exits `3`, like any
  `emlint` usage error.
- `emlint-mcp` lints in an empty temporary directory with its own empty
  `pyproject.toml`, so no `[tool.emlint]` table from a parent directory can
  switch checks off.
- `emlint-mcp` reads `path` arguments only under its root: the working
  directory, or `emlint-mcp --root DIR`. A path that resolves outside the root
  (symbolic links followed) is a tool error with the same message whether or
  not the file exists; start the server with `--root /` for unrestricted
  reads.
- `emlint-mcp --memory-limit MIB` runs each lint under an address-space limit,
  4096 MiB by default (`0` disables it; Linux only). A short input
  that expands past it exits `3` ("input too large to lint in available
  memory"). macOS refuses such a limit on a subprocess: there the default run
  applies none and says so on standard error and in the `contract` tool, and an
  explicit `--memory-limit` exits `3`. A lint killed by a signal is a tool error with no verdict.
  Malformed requests and arguments are tool errors or `INVALID_PARAMS`, and a
  check name containing a comma is refused.
- **GitHub Action.** `uses: MathysRennela/emlint@v0.2.7` runs `emlint check`
  in a workflow and, by default, uploads a SARIF (Static Analysis Results
  Interchange Format) report to GitHub code scanning
  ([docs/cli.md](docs/cli.md#reusable-github-action-actionyml)).
- The Action's `circuit` input (`"true"` or `"false"`, default `"false"`)
  runs `emlint check --circuit`, so `source` can be a `.stim` file or a
  directory of them. `docs/cli.md` gives an advisory workflow
  (`continue-on-error: true`, `severity: error`).
- `emlint-mcp --install-skill DIR` and `--print-skill` install or print an
  agent skill that teaches the lint loop.
#### Reports and command line

- **Stable rule IDs and `cause` tags.** Every DEM result carries a `rule_id`
  (`DEM001` to `DEM015`), shown as `[DEM…]` in text and as the SARIF `ruleId`.
  Failing DEM results carry a machine-readable `cause` in
  `counter_example_data` ([docs/checks.md](docs/checks.md#rule-ids-and-cause-tags)).
- **Multi-target runs.** `emlint check` accepts several sources, directories
  (searched recursively), quoted glob patterns and `-` for standard input. The
  run exits with the most severe per-target code, in the order `3 > 1 > 2 > 0`
  ([docs/cli.md](docs/cli.md#multiple-targets-directories-globs-and-standard-input)).
- **Fault localization.** `emlint check DEM --localize CIRCUIT` maps each
  flagged mechanism to the circuit instructions that produce it, but only when
  the DEM re-derived from the circuit (under the declared `--dem-option`
  values) matches the linted DEM exactly
  ([docs/cli.md](docs/cli.md#fault-localization-diagnostic---localize)).
- The localization diagnostic is exit-neutral and appears in a new
  report-level `diagnostics` block. `--pairing-tolerance REL` also accepts
  error probabilities that agree within relative tolerance `REL`. Among the
  equivalent faults that produce a mechanism, the most probable is reported
  (Stim's own choice on a tie or when a probability is unknown). Circuits
  with `QUBIT_COORDS` and `PAULI_CHANNEL_2` are read correctly.
- On 446 published quantum low-density parity-check (qLDPC) DEM-circuit pairs,
  exact matching verifies 324 and `--pairing-tolerance 1e-9` verifies all 446.
#### Context, circuit checks and profiles

- **New context keys** `expected_distance`, `expected_redundancy` and
  `max_load`, accepted by `--context`, `[tool.emlint.context]` and
  `ContextSchema` ([docs/context-schema.md](docs/context-schema.md#schema-fields)).
- **Opt-in circuit checks.** `noise_model_intent`,
  `measurement_coverage`, `fault_propagation_weight`,
  `repeat_boundary_tick_consistency`, `two_qubit_noise_operand_symmetry`,
  `leakage_relaxation_coverage` and `unheralded_leakage` run only when named,
  for example `emlint check --circuit --only measurement_coverage`, or when a
  circuit-level profile enables them
  ([docs/cli.md](docs/cli.md#circuit-mode)). Each reports `skipped`, not a
  pass, when nothing in its scope was examined.
- Under `--circuit`, `--dem-option KEY=VALUE` sets the options used to lower
  the circuit to a DEM, for example `approximate_disjoint_errors=true` for
  `HERALDED_ERASE`. A non-deterministic detector still fails at `error`.
  `approximate_disjoint_errors` takes `true`, `false` or a probability in
  [0, 1]; anything else exits `3`. The options used are recorded in the
  report as the `dem_options` context stamp.
- **`logical_action` circuit check (opt-in, `error`).** Checks that a
  measurement-free Clifford circuit maps each declared Pauli operator into its
  declared coset of a declared stabilizer group, so a circuit that implements
  the wrong logical gate (swapped control and target, `CZ` for `CNOT`) fails
  with the mismatched operator. The declaration is a Python argument:
  `emlint.circuits.check_logical_action(circuit, declared_action=...,
  stabilizers=...)`. From the command line it reports `skipped`; it is also
  `skipped` without a declared action or when the circuit measures or resets
  ([docs/checks.md](docs/checks.md#circuit-checks)).
- **Circuit-level profiles.** Under `emlint check --circuit`,
  `surface-code-circuit` runs the `surface-code` DEM checks plus
  `noise_model_intent`, `measurement_coverage`,
  `repeat_boundary_tick_consistency` and `two_qubit_noise_operand_symmetry`;
  `strict-dem-circuit` runs `strict-dem` plus `fault_propagation_weight`; and
  `leakage` adds the two leakage checks. Other profiles keep the three default
  circuit checks. Selecting a circuit check that a circuit-level profile does
  not enable exits `3` ([docs/cli.md](docs/cli.md#profiles)).
- These checks skip when an input they need is missing or a parameter is
  invalid, and the first five return `inconclusive` above 1,000,000 flattened
  instructions. The two leakage checks read Deltakit-Stim circuits and skip
  plain Stim circuits. `emlint check --circuit` reads a Deltakit-Stim circuit
  when Stim cannot parse it and the optional `deltakit_stim` package is
  installed; checks that need a plain Stim circuit then report `skipped`.
  Without the package such a file exits `3` with a pointer to it.
#### Public contract and Python names

- **Public contract.** A test pins check names, severities, CLI flags, exit
  codes, report shapes, context keys and the Python API against a committed
  snapshot. [docs/stability.md](docs/stability.md) says what is stable and what
  is not promised.
- **New Python names.** `emlint.checks.CheckSpec` and `CHECK_SPECS` (one record
  per check), `CHECK_ALIASES`, `CheckAlias`, `canonical_check_name`,
  `CHECK_SUBSET_RUNNERS`, `emlint.circuits.CIRCUIT_CHECK_SPECS`, `CircuitCheckSpec`, `DEFAULT_CIRCUIT_CHECKS`,
  `OPT_IN_CIRCUIT_CHECKS`, `emlint.profiles.Profile.enabled_circuit_checks`,
  `emlint.WitnessResult`, `RELATION_PREDICATES` and `Report.diagnostics`.

### Changed

- **`high_probability_mechanisms`** gains a `coin_flip` finding (the former
  `gauge_detectors`, with tolerance `tol`, default `1e-6`) and an opt-in `load`
  finding (the former `aggregate_noise_load`), which runs only when `max_load`
  is declared ([docs/checks.md](docs/checks.md#high_probability_mechanisms)).
- An invalid `threshold` for `high_probability_mechanisms` (not a number, NaN,
  infinite or negative) gives `skipped`. A probability outside [0, 1] makes the
  load finding `inconclusive`.
- **`mechanism_time_span`** reports each mechanism once, classified `local`,
  `bulk` or both. A `round_axis` outside the coordinate dimension gives
  `skipped`, never a pass
  ([docs/debugging.md](docs/debugging.md#mechanism_time_span-fails)).
- **`observable_independence`** reports dependent observables;
  **`detector_redundancy`** compares detector redundancy against a declared
  `expected_redundancy` and is skipped without one. Mechanisms with `p = 0`
  count for neither.
- **`correctability`** messages say when a conflicting pair bounds the
  distance (at most 2) and when a decomposed conflict need not. Verdicts are
  unchanged ([docs/checks.md](docs/checks.md#correctability)).
- **`duplicates`** counts a target repeated inside a `REPEAT` block once per
  iteration, and its witness names the first iteration. With `dem_assembly`
  declared, the message no longer calls a warning finding informational.
- The `observable_coverage` pass message names
  `--context expected_observables=N`.
- **Circuit checks.** `rec_target_validity`, `detector_record_validity` and
  `observable_record_validity` are merged into `record_lookback`. Both
  `record_lookback` and `noiseless_detector_determinism` are deterministic and
  fail at `error`
  ([docs/checks.md](docs/checks.md#circuit-checks)).
- **Faster default battery.** On a distance-7, 100-round rotated surface-code
  DEM, the default battery runs in about 2.6 s (it took about 4.0 s on the
  same machine). Reports are unchanged.
- **Faster `two_qubit_noise_operand_symmetry`.** Its time is now linear in
  circuit size: on a distance-21, 21-round rotated surface-code memory circuit
  it takes about 0.34 s (it took about 56 s). Results are unchanged.
- Counter-example messages and hints of 12 checks now name the offending
  mechanism, say why it matters, and suggest a fix; verdicts are
  unchanged.
- **`emlint.checks` re-exports only its public names**, now listed in
  `__all__`. Private helpers (names starting with `_`) are imported from the
  submodule that defines them, for example `emlint.checks._common`.
  Docstrings in `emlint/` no longer cite development-only files, issues or
  review records; they state each check's contract and limits.
- **A circuit Stim cannot read names the instructions that block it.**
  `emlint check --circuit` still exits `3`, and the message now
  lists each instruction name Stim does not know with its line numbers, for
  example `Stim cannot read 2 instruction(s): T (lines 2, 5), U3 (line 3)`,
  and says to lint a Clifford proxy or use a non-Clifford simulator. The same
  text reaches `from_circuit` callers in the `ValueError`.
- **`emlint.circuits` modules.** `emlint.circuits.checks` is split by what each
  check inspects: `records`, `determinism`, `faults`, `noise`, `schedule`,
  `leakage`, `logical_action`, and `registry` for the check lists. Import
  public names from `emlint.circuits`.
- **`emlint.ContextValue` is public.** It was importable since 0.2.5 but
  missing from `emlint.__all__`; it is now listed there.
- **The `test` extra installs `clifft==0.14.0`** on Python 3.12 and later, so
  the real-backend tests of the experimental sampled-determinism check run in
  CI.
- **`emlint check --circuit` is no longer a prototype.** It is an opt-in mode;
  its checks stay outside the stability promise
  ([docs/stability.md](docs/stability.md)).
- **`single_decoding_graph=true`** (from `--context` or
  `[tool.emlint.context]`) now reaches `connectivity`: a disconnected decoding
  graph fails at `error` with or without `--profile strict-dem`. `false`
  behaves as undeclared.
- **Severity overrides** count as a downgrade only below the check's
  effective severity (the profile's, else its base severity), so
  `connectivity = "warning"` without a profile is accepted. A declared
  `single_decoding_graph = true` raises `connectivity` to `error`, so lowering
  it then needs `--allow-severity-downgrade`. The `X -> Y`
  display shows the severity that was replaced.
- **`--context` values are recorded with their parsed types**
  (`round_axis=-1` is the integer `-1`, `expected_detector_ids=0,1` the list
  `[0, 1]`), as from `[tool.emlint.context]`.
- **A single target that cannot be linted** prints an error entry with
  `--format json` and an error-notification run with `--format sarif`, instead
  of nothing. Single-target SARIF records `invocations[0].exitCode` and
  `properties.exit_code`; a rule's `help.text` no longer repeats one result's
  message. Through the MCP server, the exit-3 `report` is that error entry.

### Deprecated

Old check names still work in `--check`, `--only`, `--ignore`, `checks=` and
the `only` and `ignore` configuration keys. The report shows the canonical
check with a deprecation note naming the alias, and the old `check_*`
functions stay importable. Switch to the new names; the aliases will be
removed.

- **`hook_errors` and `temporal_span`** → `mechanism_time_span`, restricted to
  the `local` or `bulk` class. Once `round_axis` is declared, the verdict is
  the same as before. A severity override under an alias applies to the whole
  merged result, and this is disclosed on standard error
  ([docs/checks.md](docs/checks.md#mechanism_time_span)).
- **`gauge_detectors`** → the `coin_flip` finding of
  `high_probability_mechanisms` (probability ≈ 0.5, no observable). Ignoring
  the alias keeps the `high` finding
  ([docs/checks.md](docs/checks.md#deprecated-check-names)).
- **`aggregate_noise_load`** → the `load` finding of
  `high_probability_mechanisms`. The alias runs it at the old default
  `max_load = 0.5`; selecting the canonical name never turns the load finding
  on, so declare `max_load` instead
  ([docs/checks.md](docs/checks.md#deprecated-check-names)).
- **`linear_independence`** → `observable_independence`. The detector half of
  the old check is now `detector_redundancy`
  ([docs/checks.md](docs/checks.md#deprecated-check-names)).
- **`graphlike-decoder`** (profile) → `graphlike`. Selecting it prints a
  deprecation note on standard error.
- **`surface-code-circuit` on a DEM run** → `surface-code`. No deprecation
  note is printed for it; the report names `surface-code-circuit`.
- **`emlint.profiles.applicability_skip_reason`** emits a
  `DeprecationWarning`; use `applicability_skip`, which also returns the
  status. It will be removed in a later minor release.
- **`check_linear_independence(declared_profile=...)`** emits a
  `DeprecationWarning` when the argument is passed. It still raises an
  observable-dependence failure to `error`; `check_observable_independence`
  has no such parameter. It will be removed in a later minor release.

Ignoring a canonical name removes every alias of it.

### Removed

- **Circuit check names** `rec_target_validity`, `detector_record_validity`,
  `observable_record_validity` (now `record_lookback`) and
  `nondeterministic_detector` (now `noiseless_detector_determinism`). They
  shipped only in the v0.2.6 GitHub release and are not kept as aliases: with
  `--circuit` they are unknown check names (exit `3`), and their Python
  functions are removed.
- **`emlint.circuits.EXPERIMENTAL_CIRCUIT_CHECKS`** (v0.2.6 GitHub release
  only): `CIRCUIT_CHECKS` holds every circuit check, and the default battery is
  `DEFAULT_CIRCUIT_CHECKS`.
- **`emlint.sinter`** (v0.2.6 GitHub release only). It looped over Sinter
  tasks with the same pass/fail policy as `emlint.testing.assert_valid`; call
  `assert_valid(task.circuit)` for each task instead
  ([docs/cli.md](docs/cli.md#before-a-sinter-sweep)).
- `hook_errors`, `temporal_span`, `gauge_detectors`, `aggregate_noise_load`
  and `linear_independence` are no longer keys of `ALL_CHECKS` or
  `DEFAULT_CHECKS`. They resolve through `emlint.checks.CHECK_ALIASES`.

### Fixed

- **`high_probability_mechanisms` no longer passes a NaN or negative
  probability** when called directly without `max_load`: the result is
  `inconclusive` and names the mechanisms (next to a failing finding they are
  listed in `invalid_probability_mechanisms`). Stim's parser already rejects
  such DEMs, so command-line runs are unaffected.
- **`unheralded_leakage` confirms heralds against the DEM.** A herald read
  only inside a detector that also reads the leaked qubit's measurement, or a
  leaked qubit whose measurement no detector reads, leaves the leakage out of
  the Deltakit-Stim DEM; the check now builds the DEM without each heralded
  qubit's `LEAKAGE` and fails when nothing changes (before, it passed).
- **`irreducible_hook_excess` no longer warns on encoder networks.** A cycle
  whose qubit changes control axis between gates (for example both control
  and target of `CX`, tracked through single-qubit Cliffords) is not a bare
  check and is no longer analyzed; the passing hint names such qubits. Before,
  code-switching encoder circuits warned on their data qubits.
- **Noiseless DEMs exit `0` again.** On a DEM that declares no error
  mechanisms, `connectivity` and `observable_independence` now return
  `skipped` (like `observable_coverage`) instead of a warning, so a noiseless
  reference DEM no longer exits `2`. A DEM whose only mechanisms have
  `p = 0` is not vacuous and is still checked.
- SARIF results of a single-file run now carry the file's location, which
  GitHub code scanning requires. Before, only runs over several files located
  their results. Raw DEM text has no file, so its results have no location.
- Directory sources match file suffixes ignoring case, so `*.DEM`, `*.STIM`,
  `*.JSON` and `*.YAML` files are no longer skipped without notice.
- Repeating `--check`, `--only` or `--ignore` now accumulates
  (`--check a --check b` runs both). Before, the last occurrence silently
  replaced the earlier ones, so a named check could be dropped without notice.
- `emlint check` exits `3` ("input too large to lint in available memory")
  when linting runs out of memory, for example on a huge `repeat` count. Before,
  it printed a traceback and exited `1`. A process the kernel kills cannot
  report anything.
- JSON and SARIF reports record a JSON-safe copy of the context. Sets become
  sorted lists, dates ISO 8601 strings, and non-finite floats `"nan"`, `"inf"`
  or `"-inf"`; before, such values crashed the formatter or wrote invalid
  JSON.
- Piping output into a command that closes early (such as `head`) no longer
  prints a `BrokenPipeError` traceback. The exit code is the report's.
- `connectivity` reports disconnected components in a reproducible order
  (smallest detector ID first, isolated detectors last). Before, the order
  could vary between Python processes. Verdicts are unchanged
  ([docs/checks.md](docs/checks.md#connectivity)).
- `irreducible_hook_excess` (in the default `--circuit` battery) is
  `inconclusive` above 1,000,000 flattened instructions. Before, a short
  circuit with a huge `REPEAT` count could exhaust memory.
- The `.pre-commit-hooks.yaml` hooks pass all staged files to one
  `emlint check`. Before, staging two or more `.dem` files could fail, and the
  exit codes were combined in the wrong order
  ([docs/cli.md](docs/cli.md#remote-pre-commit-hook-pre-commit-hooksyaml)).
- `complete_syndrome="true"` (or `" true "` on the command line) re-enables
  `detectability` under an unsupported role, and `{"circuit_role": None}`
  counts as undeclared.
- `pip install "emlint[test]"` and `"emlint[dev]"` work on Python 3.10: the
  `deltakit-stim` pin in these extras now applies only on Python 3.11 or later.
- **The profile table in `docs/cli.md` lists what each profile runs.** It
  said `strict-dem` only adds context requirements and that `graphlike`
  only adds `mechanism_arity`. Every DEM profile also adds
  `boundary_symmetry` and leaves out several default checks. The table now
  has "Adds" and "Leaves out" columns, and a test keeps it in step with
  `emlint.profiles.PROFILES`.
- **`examples/generate_examples.py` writes one dead detector, as documented.**
  The dead-detector example appended its extra detector to the unflattened
  DEM, where an index after a `REPEAT` block is shifted, so the file had 385
  detectors, 145 of them dead. It now has 241, with only `D240` dead.
- **`two_qubit_noise_operand_symmetry` compares a Pauli flip however it is
  written, and ignores noise erased by a reset.** `X_ERROR(p)` on one operand
  now matches `PAULI_CHANNEL_2(XI=p)` or `PAULI_CHANNEL_1(p,0,0)` on the
  other; unheralded single-qubit noise right before an operand's reset is no
  longer flagged.
- **`two_qubit_noise_operand_symmetry` counts two-qubit noise on another
  pair.** A `DEPOLARIZE2` or `PAULI_CHANNEL_2` that pairs one operand of a gate
  with a qubit outside it was ignored, so `CX 0 1` followed by
  `DEPOLARIZE2 0 2` passed. It now counts as noise on that operand alone, as a
  correlated error `E` there already did. `PAULI_CHANNEL_2` terms that act as
  identity on the operand are not counted. Qubits outside the gate are now
  named by their Pauli, not their index, for `E` as for these channels, so
  symmetric crosstalk (`E X0 X2` and `E X1 X3` after `CX 0 1`) passes.
- **`two_qubit_noise_operand_symmetry` reads `ELSE_CORRELATED_ERROR` by its
  marginal probability.** An `ELSE` argument is conditional on the earlier
  links of its chain. Comparing the arguments missed asymmetric noise and
  flagged symmetric noise. An `E` on both operands after one operand has
  stopped is now ignored, as `DEPOLARIZE2` and `PAULI_CHANNEL_2` are.
- **`unheralded_leakage` no longer turns inconclusive on record-controlled
  transport gates.** With more than 256 heralded sources, the check confirms
  each one by rewriting the circuit without it. A kept `rec[...]` or
  `sweep[...]` target was written as `stim.target_rec(-1)`, which does not
  parse, so the check gave up with `inconclusive`.
- **`unheralded_leakage` keeps pair order when it strips a transport gate.**
  With more than 256 heralded sources, the per-qubit confirmation rewrote
  `CX 0 1 1 2` with its pairs reordered. The rewritten circuit then gave a
  different DEM for an unrelated reason, so a herald read only in a mixed
  detector passed.
- **`measurement_coverage` names the qubits of one product.** Each record of a
  multi-product `MPP` (or `MXX`/`MYY`/`MZZ` with several pairs) listed every
  qubit of the instruction; it now lists the qubits of its own product.
- **`measurement_coverage` with `maximality=True` no longer counts `MPAD`
  padding as measurement parities.** The pass message said "span all 3
  deterministic measurement parities" for one measurement and two `MPAD`
  records; `deterministic_dimension` now leaves padding out.
- **A directory target drops nothing silently.** A dangling link, a special
  file such as a FIFO, or an unreadable subdirectory was skipped and the run
  could exit `0`. Each is now an unlintable target (exit `3`), as for a glob.
  Linked subdirectories are followed on every Python version: from Python
  3.13, `Path.rglob` had stopped following them.
- **A glob that matches an unreadable entry exits `3`.** `emlint check
  '*.dem'` skipped a dangling symbolic link among its matches, and exited `0`
  when it was the only match ("0 target(s)"). Each unreadable match is now
  reported in an unlintable target.
- **`mechanism_time_span` coordinate messages say what is wrong.** The skip
  for coordinates that do not hold the round axis and two spatial axes no
  longer asks for "at least three detector coordinates" when every detector
  has three, and a non-finite coordinate is reported as "missing or
  non-finite" (or "lack finite coordinates"), not "missing".

## [0.2.6] — 2026-11-26

Published on GitHub only (tag `v0.2.6-dev`), not on PyPI. This release added
an exit-neutral `info` severity, recorded the declared profile and context in
every report, and made downstream checks `inconclusive` when a basic check
fails at `error`. It also added the opt-in prototype circuit mode and testing
helpers.

### Added

- **Prototype circuit mode.** `emlint check --circuit SOURCE` runs circuit
  checks on a Stim circuit, then the DEM checks on its DEM when conversion
  succeeds. Circuit checks are separate from the default battery and are not a
  stable API ([docs/cli.md](docs/cli.md#circuit-mode)).
- **Testing helpers.** `emlint.testing` adds assertion and fixture helpers for
  DEMs and generated circuits, and `emlint.sinter` adds optional task
  pre-flight helpers. Neither needs `pytest` or `sinter` at runtime
  ([docs/cli.md](docs/cli.md#ci-pre-commit-pytest-and-sinter-integration)).
- **`ContextSchema`.** A versioned schema for typed context: applicability,
  provenance, calibration, rate snapshots and circuit input. Unknown keys and
  invalid values fail explicitly
  ([docs/context-schema.md](docs/context-schema.md#schema-fields)).
- **`aggregate_noise_load`** became a production `warning` check. It flagged
  detectors whose XOR-folded (exclusive-OR-folded) incident mechanism
  probability exceeds `max_load` (default `0.5`), and was `inconclusive` on
  non-finite probabilities. In 0.2.7 it became a finding of
  `high_probability_mechanisms`.
- **`info` severity.** `PropertyResult.severity` can be `"info"`, shown in all
  output formats and selected with `--severity info`. `info` findings never
  change the exit code, so `info`-only reports exit `0`.
- **Profile and context in reports.** `Report.profile` and `Report.context`
  appear in text (`[profile]`, `[context]`), JSON and SARIF
  (`runs[].properties`), so every passing report records its assumptions.
- **Metric impact.** Each production check's documentation names the metric
  its findings move; `null_mechanism` moves none
  ([docs/checks.md](docs/checks.md#what-each-result-means)).

### Changed

- **Substrate cascade.** When `detectability`, `observable_coverage`,
  `probability_bounds` or `connectivity` fails at `error` severity, the
  downstream checks report `inconclusive` instead of secondary verdicts. The
  exit code stays `1`.
- Every DEM check raises `ValueError` when `max_shown` is not a positive
  integer. Before, an invalid limit could turn an `error` verdict into an
  exit-neutral skip.
- `emlint.check` validates `channel_spec` and `allowed_rates`; an invalid value
  raises `ValueError` (exit `3` on the command line). `allowed_rates` takes
  finite non-negative numbers or a comma-separated string, and `channel_spec`
  must be a table in `[tool.emlint.context]`.
- Before 1.0.0, versioning follows plain Semantic Versioning §4: breaking
  changes to declared-stable surfaces take a minor bump and are called out in
  the release notes. After 1.0.0 they take a major bump
  ([docs/stability.md](docs/stability.md#what-stable-means-before-10)).
- `irreducible_hook_excess` documentation and messages describe repeated
  ancilla/data interactions and say that CNOT ordering is not assessed.
  Verdicts are unchanged.

### Fixed

- `boundary_symmetry` compares exact graphlike distances and finds logicals
  that do not touch a boundary. It returns `inconclusive` when a higher-weight
  mechanism lacks a graphlike decomposition, and `skipped` with fewer than two
  observables; this fixes wrong verdicts on decomposed and bulk-logical DEMs
  ([docs/checks.md](docs/checks.md#boundary_symmetry)).

## [0.2.5] — 2026-11-18

Semantic repair release: decomposition-aware `correctability` and
separator-preserving `duplicates`, protocol-scoped `detectability`, provenance
for expected detector and observable counts (including the single-observable
blind spot), sparse detector-ID handling, and hardening of the DEM reader
against silently dropped input. The absolute arm of the degree threshold is
opt-in (`None` by default), removing an uncalibrated family-dependent
constant.

### Added

- `ErrorModel` gains three additive circuit-provenance fields —
  `circuit_generation_path`, `circuit_converter`, and
  `circuit_converter_version` — also accepted as `--context` keys. They record
  where a DEM's source circuit came from and which tool converted it to a DEM,
  so a faulty upstream conversion (e.g. stimcirq) cannot be mistaken for a DEM
  defect.

### Changed

- `check_mechanism_arity` promoted to production (warning, opt-in): flags
  mechanisms whose widest `^` component exceeds `max_check_weight` raw
  detector targets (default 2).
- `mechanism_arity` is enabled by the `graphlike` profile and explicit
  selection, but excluded from `DEFAULT_CHECKS` because it assumes a graphlike
  decoder.
- `check_linear_independence` promoted to production (warning on
  observable-row dependence; warning or error on family-expected detector
  redundancy): verifies observable-row independence and family-expected
  detector redundancy.
- `check_hook_errors` promoted to production (warning): flags local mechanisms
  spanning too many measurement rounds.
- `check_temporal_span` promoted to production (warning): flags bulk
  mechanisms with excessive temporal span.
- `check_gauge_detectors` promoted to production (warning): flags mechanisms
  with probability ≈ 0.5 and no logical observable flip (gauge detector
  events).
- `observable_coverage` accepts a declared expected observable count
  (`--context expected_observables=N`) and catches the single-observable blind
  spot even when Stim reports zero observables.
- `sensitivity` uses the declared `expected_detector_ids` set instead of an
  implied `0..max` range.
- The quarantine on decomposition-aware `correctability` and
  separator-preserving `duplicates` is lifted: both were re-audited with 0
  unadjudicated cases.

### Audit

- Production battery over 53 clean corpus DEMs: 88 findings (87 warning,
  1 error); 85 expected, 3 genuine, 0 unadjudicated.
- The one error-severity finding is `detectability` on
  `loom_shor9_mem_r3.dem`, adjudicated genuine.
- The two `linear_independence` findings on `circls_bv5_d3.dem` and
  `circls_ghz4_d3.dem` are now `warning` severity.

### Known limitations

- The 14 distinct cases from the 2026-10-05 audit (3 sensitivity, 11
  correctability) were adjudicated in v0.2.4/v0.2.5; 0 remain
  unadjudicated on the 53-DEM battery.
- Bounded checks are O(n^k) on large DEMs.

### Breaking changes

- `observable_coverage`: the no-error-mechanisms (`skipped`) branch is now
  `warning` severity instead of `error`. Exit-neutral in both cases, but the
  JSON/SARIF `severity` field changes for vacuous DEMs.
- CLI: `inconclusive` results now drive exit code 2 even under
  `--severity error` (previously exit 0). This restores the documented
  anti-masking contract ([docs/agent-integration.md](docs/agent-integration.md));
  `--severity error` runs that produce only warnings still exit 0.
- `mechanism_arity` is available through `--check mechanism_arity`, the
  `graphlike` profile, and `ALL_CHECKS`, but is not part of the default
  battery (`DEFAULT_CHECKS`): it encodes a graphlike-decoder assumption and
  otherwise warns on correct hyperedge-native DEMs.
- The `graphlike-decoder` profile name is retained as a compatibility alias
  for `graphlike`.
- JSON `has_warnings` keeps its v0.2.4 meaning (warning-verdict failures only);
  the new `has_inconclusive` field is additive.
- Versioning: 0.2.5 remains a minor release under a recorded exception; the
  CLI anti-masking correction and the exit-neutral skipped-branch severity
  change are the accepted exceptions.

### Decisions

- The undetectable logical error found in the Loom Shor-code DEM is kept as a
  genuine positive; reporting it upstream waits for a reproduction in Loom.
- Promotion verdicts for the five checks above are recorded as of this release.
- `linear_independence` sub-check 1 demoted from `error` to `warning` (dependent
  observables are legitimate in degenerate codes); the check is no longer
  classed as deterministic.

## [0.2.4] — 2026-10-27

Ships new checks (`connectivity`, `boundary_symmetry` and
`high_probability_mechanisms`) to production, plus the `duplicates`
enhancement (promoted in the same cycle), and the `LOCAL_CHECKS` /
`GLOBAL_CHECKS` registry split.

### Added

- `duplicates` also reports mechanisms that repeat a target inside one
  instruction (`error(p) D0 D0`), preserving the target multiplicity that the
  parity fold discards.
- New global check `connectivity`: detector-mechanism Tanner graph
  connected-component count. Profile-scoped severity: `error` for a declared
  single-decoding-graph profile (`strict-dem`), `warning` otherwise, `skipped`
  for explicitly decomposed/multi-component models.
- New global check `boundary_symmetry` (warning): per-observable distance
  lower-bound balance.
- New local check `high_probability_mechanisms` (warning): flags mechanisms
  whose probability exceeds a configurable threshold (default 0.3).
- `LOCAL_CHECKS` / `GLOBAL_CHECKS` dictionaries in `emlint/checks.py`;
  `ALL_CHECKS` is their union.
- Corpus applicability metadata for every clean corpus DEM.
- Repeat-aware oracle tests for the promoted global checks.

### Changed

- Enhanced `duplicates` reports fused probability per group; no separate
  `error` gate because `p_eff > 0.5` requires a contributing `p > 0.5`,
  already flagged by `probability_bounds`.
- Reports retain the selected profile (carried from v0.2.3).
- `emlint/checks.py` gained the graph helpers needed by the promoted global
  checks.
- Zero-count repeat bodies no longer produce repeated-target findings.
- Local repeat traversal now shifts decomposition-hint detector IDs with the
  mechanism.
- Python 3.10 installations include the `tomli` fallback dependency required
  by the CLI configuration loader.
- `sensitivity` and `observable_coverage` report a DEM with no error
  mechanisms as `skipped` instead of failing each declared detector or
  observable.

## [0.2.3] — 2026-10-21

Hardening release for existing checks and report/CLI behavior, plus the
`null_mechanism` promotion. Public check signatures and the exit-code contract
remain unchanged.

### Added

- Production check `null_mechanism` (warning): flags error mechanisms whose
  detector and observable support are both empty. Enabled in the `strict-dem`
  profile.
- Repeat-aware contract table for all production checks
  ([docs/checks.md](docs/checks.md#repeat-blocks-and-large-dems)).
- Vacuity disclosure in the report layer: a DEM with no error mechanisms now
  reports `[vacuous]` (and `is_vacuous` in the JSON and SARIF outputs) instead
  of reading as a clean audit.
- The vacuity disclosure is report-layer only: no new check, no severity
  change, and no exit-code change.

### Changed

- `duplicates` now identifies groups whose merged signatures match while their
  `^` decomposition structures differ, and includes per-group details in
  `counter_example_data`.
- Reports retain the selected profile in text, JSON, and SARIF output.
- CLI input errors state that no static checks ran; string/path disambiguation
  now handles filesystem errors from path probing.
- `null_mechanism` evaluates repeat templates rather than expanding the repeat
  body, and reports `instance_count` alongside `mechanisms` in
  `counter_example_data`.

### Known limitations

- `duplicates` remains a warning for matching merged signatures. Mixed
  decomposition details clarify when those signatures may represent distinct
  fault paths.
- The matched shift-left simulation benchmark is deferred to v0.3; no
  full-corpus shift-left index is claimed.

## [0.2.2] — 2026-09-03

Agent-facing output contract and validation-corpus expansion. No new
production checks; no changes to the public check API, severities, or
exit-code semantics.

### Added

- Stable machine-readable output contract: each production check documents the
  exact keys and value types of its `counter_example_data` dict
  ([docs/checks.md](docs/checks.md#machine-readable-output-contract-stable)).
- `PropertyResult.hint: str | None` (additive, default `None`): optional
  remediation hint on failed checks, phrased as hypotheses. Rendered in text
  output (with an epistemic-boundary header and 88-column counter-example
  wrapping) and in SARIF `properties.hint`.
- Exit code 3 (unlintable input) documented in the exit-code contract alongside
  0/1/2 (README and `docs/cli.md`).
- Applicability status semantics: `emlint.check` and the CLI distinguish a
  *declared unsupported circuit role* (plain `skipped`, exit-neutral) from
  *missing required context* on deterministic checks (`inconclusive`,
  contributes to exit 2, so masking is still prevented).
- Warning-severity checks keep the exit-neutral skip in both cases. An explicit
  `complete_syndrome=True` context claim re-enables `detectability`.
- `duplicates` rescope: honest "signature collision" message with
  `location_count` in `counter_example_data`, a remediation hint (XOR-fused
  probability), and a `dem_assembly` context gate that selects the claim
  matching the declared DEM origin (monolithic vs concatenated).

### Known false positives and status

- `duplicates` (warning) reports graphlike-decomposition signature sharing on
  clean `decompose_errors=True` DEMs; the `dem_assembly` context gate and the
  `graphlike` profile context reframe the message. Unchanged verdict
  semantics.

## [0.2.1] — 2026-08-26

Incremental feature and hardening release: CLI/output-format features,
project-level configuration, applicability profiles, and validation hardening.
No new production checks; no changes to the public check API, severities, or
exit-code semantics.

### Added

- `--only NAMES` / `--ignore NAMES` check selection on the CLI (`--check`
  retained as a backward-compatible alias for `--only`; passing both is
  rejected).
- `--format sarif`: SARIF 2.1.0 output. Every check becomes a rule; only failed
  checks become results.
- Project-level configuration: the nearest `pyproject.toml` may contain a
  `[tool.emlint]` table with keys `only`, `ignore`, `format`, and `severity`.
  Command-line options override project settings.
- Applicability profiles (`emlint/profiles.py`) via `--profile`/`--context` on
  the CLI, `[tool.emlint] profile`/`context` keys, and
  `emlint.check(..., context=..., profile=...)`. Initial profiles:
  `strict-dem`, `graphlike`, `surface-code-circuit`, `subsystem-code`.
- Profiles are opt-in: with no declared context or profile, behavior is
  unchanged.
- `PropertyResult.status` reports disabled, skipped, and inconclusive checks
  explicitly. Skipped/inconclusive results are visible in text and JSON,
  excluded from SARIF, and exit-code neutral (the 0/1/2 contract is
  preserved).
- Repeat-aware diagnostics: `detectability`, `probability_bounds`,
  `duplicates`, and `correctability` report expanded instance counts (with
  `instance_count` / `signature_count` in `counter_example_data`). Verdicts are
  unchanged.
- Frontend: `ErrorMechanism.decomposition_hints` preserves `^`-separated
  decomposition components from Stim DEMs.
- Validation corpus: stim-generated DEMs pinned by manifest hashes with a
  byte-reproducibility guard test (`tests/test_corpus_regenerable.py`).

### Changed

- `duplicates` findings (structural and fused) are uniformly `warning`
  severity.
- Continuous integration (CI) matrix and tag-triggered release workflow added
  (`.github/workflows/ci.yml`, `.github/workflows/release.yml`); non-blocking
  lint workflow over the regression corpus.

## [0.2.0] — 2026-08-06

This version includes optimization to the existing checks, affecting
performance relative to v0.1.2. A conscious choice was made to favour speeding
up large DEMs at the cost of some overhead for small DEMs.

### Added

- Repeat-aware DEM processing: scope-local checks can inspect repeated
  mechanisms without expanding every iteration.
- Strict validation of repeat counts, offsets, detector/observable IDs, and
  tree node types. Invalid internal trees now raise instead of changing a
  verdict.
- Shared flatten caching for the cross-scope `duplicates` and `correctability`
  checks.
- Repeat-origin witnesses in `correctability` diagnostics.
- A validated no-repeat dispatcher path that reduces small-model overhead while
  preserving the existing check behavior.

### Changed

- Scope-local-only selections perform no flatten operation on repeat-free
  input.
- Cross-scope selections use one shared flatten operation.
- Built-in checks receive isolated read-only views; custom checks receive
  independent defensive views.
- Repeated violations are reported by mechanism template/signature count rather
  than expanded repeat-iteration count.
- `correctability` structured diagnostics include rendered conflicts, a total
  conflict count, and an explicit witness-truncation flag.
- Input failures that prevent linting now use exit code `3`.
- `correctability` is now `warning` severity, to account that some codes
  violate it by design.
- Existing string file paths remain accepted by the Python API for backward
  compatibility; explicit `Path` objects remain available for unambiguous file
  input.

### Known limitations

The checks `duplicates` and `correctability` remain flatten-based. Their
runtime grows with the expanded mechanism count in repeated DEMs. As a result,
the time complexity of a full round of checks is still a function of the
number of repeat block rounds.

The Stim frontend still discards `^` separator targets instead of preserving
per-component decomposition provenance. The six production checks therefore
validate the combined `ErrorMechanism` representation and do not independently
validate the original decomposition.

### Compatibility

- Python >= 3.10
- Stim >= 1.14
- No breaking changes to the public Python API or check-result exit-code
  meanings.
- CLI input failures now use exit code `3` so that `2` remains exclusively for
  warning-only lint results. With `--severity error`, warning-only reports are
  intentionally displayed as zero-error results and exit `0`.

## [0.1.2] — 2026-05-22

### Added

- `RepeatBlock` and `ErrorModel.flattened()` for structured DEM repeat blocks.
- Decomposition-aware provenance for `correctability`.

### Changed

- `correctability` severity was promoted from `warning` to `error`.
- The Stim frontend preserves repeat blocks instead of eagerly flattening them.
- CLI error handling and Stim integration coverage were expanded.

## [0.1.1] — 2026-04-08

### Changed

- Improved counter-example presentation.
- Minor check-performance improvements.

## [0.1.0] — 2026-03-26

Initial release with six production checks:

- `detectability` — observable flips without detector triggers (`error`)
- `sensitivity` — declared detectors never triggered (`warning`)
- `observable_coverage` — declared observables never flipped (`error`)
- `probability_bounds` — probabilities outside `(0, 0.5]` (`error`)
- `duplicates` — repeated mechanism signatures (`warning`)
- `correctability` — one syndrome mapping to multiple observable sets (`error`)

The CLI supports text/JSON output, check selection, severity filtering, and
exit codes `0` (pass), `1` (error), and `2` (warnings only).

[Unreleased]: https://github.com/MathysRennela/emlint/compare/v0.2.7...HEAD
[0.2.7]: https://github.com/MathysRennela/emlint/releases/tag/v0.2.7
[0.2.6]: https://github.com/MathysRennela/emlint/releases/tag/v0.2.6-dev
[0.2.5]: https://github.com/MathysRennela/emlint/releases/tag/v0.2.5
[0.2.4]: https://github.com/MathysRennela/emlint/releases/tag/v0.2.4
[0.2.3]: https://github.com/MathysRennela/emlint/releases/tag/v0.2.3
[0.2.2]: https://github.com/MathysRennela/emlint/releases/tag/v0.2.2
[0.2.1]: https://github.com/MathysRennela/emlint/releases/tag/v0.2.1
[0.2.0]: https://github.com/MathysRennela/emlint/releases/tag/v0.2.0
[0.1.2]: https://github.com/MathysRennela/emlint/releases/tag/v0.1.2
[0.1.1]: https://github.com/MathysRennela/emlint/releases/tag/v0.1.1
[0.1.0]: https://github.com/MathysRennela/emlint/releases/tag/v0.1.0
