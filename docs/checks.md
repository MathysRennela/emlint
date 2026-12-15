# Check catalog

This page lists every check emlint runs, what each one catches, and how to
fix a failure. Most of it covers the checks on a Stim detector error model
(DEM), the default input. The [circuit checks](#circuit-checks) run on a Stim
circuit under `--circuit`, and the [code checks](#code-checks) on a stabilizer
code under `--codes`. For a symptom-first view, see
the [debugging guide](debugging.md). For the mathematical definitions, see
[formal grounding](formal-grounding.md).

## How to read this page

**Severity.** Every failing result has one of three severities:

- `error`: the DEM breaks a hypothesis the check names (an intent check) or a
  convention every consumer relies on (a representation check); see
  [Levels](#levels). Exit code `1`. Every well-formed DEM is the correct DEM of
  some circuit, so an `error` is a defect relative to that hypothesis or
  convention, not relative to the DEM alone.
- `warning`: a likely defect that can also be intentional. Exit code `2`.
- `info`: a note. It never changes the exit code; show it with
  `--severity info`.

**Status.** Every result has a status:

- `verdict`: the check ran and passed or failed.
- `skipped`: the check does not apply to this DEM or to the declared context.
  A skip does not change the exit code.
- `inconclusive`: the check could not decide, usually because context is
  missing. It contributes exit code `2`, even under `--severity error`.

**Default battery and opt-in checks.** `emlint check model.dem` runs the
default battery (`DEFAULT_CHECKS`, 12 checks). Three checks are opt-in
(`OPT_IN_CHECKS`): `boundary_symmetry`, `mechanism_arity` and `distance`. Run
an opt-in check with `--only NAME` (or `--check NAME`), or through a profile
that lists it. All 15 checks are in `ALL_CHECKS`.

**Lines that can never fire.** A line with rate 0 never fires, and a line
whose targets cancel (`error(0.1) D0 D0`) flips nothing; neither changes the
noise the DEM describes. Checks that judge that noise (`detectability`,
`sensitivity`, `observable_coverage`, `correctability`,
`high_probability_mechanisms`, `observable_independence`,
`detector_redundancy`, `mechanism_time_span`, `connectivity`, `distance`)
ignore such lines: `error(0) L0` does not make `L0` covered, and it is not an
undetectable logical. A DEM whose lines are all of this kind is skipped by
those checks, like a DEM with no lines. The checks about how the DEM is
written (`probability_bounds`, `null_mechanism`, `duplicates`,
`mechanism_arity`, `boundary_symmetry`) still see every line, and
`probability_bounds` fails a rate of 0. Two lines of rate exactly 1 on the
same effective target set also cancel (`error(1) L0` written twice never flips
`L0`), so the semantic and intent checks count them in pairs as rate 0, also
when the pair only meets across `REPEAT` iterations; `probability_bounds`
warns on each.

<a id="levels"></a>**Levels.** Each check works at one of three levels, declared as
`CheckSpec.level` and listed by the `list_checks` tool of the MCP server:

- `representation`: how the DEM is written (rates as written, repeated
  targets, `^` hints). A failure breaks the convention of the named consumer.
- `semantic`: only the distribution over detector and observable flips that
  the DEM describes. The result does not change under any rewrite that keeps
  that distribution, such as splitting a line into two lines whose rates fold
  to the original, dropping `^` hints or reordering lines.
- `intent`: a semantic check whose failure refutes a hypothesis about the
  circuit the DEM comes from. It promises the same invariance.

The semantic promise holds for rates in `[0, 1/2)`. At `1/2` and above, DEMs
written differently can describe the same distribution in ways the checks do
not see (`error(0.5) D0 L0` with `error(0.5) L1` describes the same
distribution as `error(0.5) D0 L0` with `error(0.5) D0 L0 L1`). Such lines are outside that domain,
and the default battery flags them: `probability_bounds` warns on a rate of
`1` and `high_probability_mechanisms` fails rates above its threshold (0.3 by
default). Its `high` finding judges events at their folded rate, but reports
a line outside `[0, 1/2)` as written, together with every line above the
threshold in an event holding such a line, so this guard does not depend on
how such lines fold.
In Python, `allow_erasure=True` or a `threshold` of `1/2` or more
removes this guard.

| Check | Level | Hypothesis (intent) or consumer (representation) |
|---|---|---|
| `detectability` | intent | no single fault flips an observable without flipping a detector, the detectors being the complete syndrome (claim complete_syndrome) |
| `sensitivity` | semantic | — |
| `observable_coverage` | intent | every declared observable is flipped by some fault |
| `probability_bounds` | representation | every DEM consumer (Stim sampler, decoders): each line's rate is an independent Bernoulli probability in (0, 1) |
| `duplicates` | representation | readers and tools that compare DEMs line by line, and decoders that merge lines per the declared dem_assembly |
| `correctability` | semantic | — |
| `null_mechanism` | representation | readers, and samplers or decoders that carry a line flipping nothing as dead weight |
| `high_probability_mechanisms` | semantic | — |
| `mechanism_arity` | representation | graphlike decoders (minimum-weight perfect matching, PyMatching): at most 2 detectors per ^ component |
| `observable_independence` | semantic | — |
| `detector_redundancy` | intent | the detector redundancy equals the declared expected_redundancy |
| `mechanism_time_span` | semantic | — |
| `connectivity` | intent | the fault graph is connected; decided at error only under single_decoding_graph=true |
| `distance` | intent | the fault distance is at least the declared expected_distance (refutation only, never certified) |
| `boundary_symmetry` | representation | matching decoders that build their graph from the ^ components |

**Context.** Some checks need facts the DEM text cannot carry, such as which
coordinate is time. Declare them with `--context KEY=VALUE` or in
`[tool.emlint.context]`. The keys are listed in the
[context schema](context-schema.md).

**Evidence labels.** Some claims on this page carry a label that says how
strong the support is:

- `PROVEN`: follows by a derivation that holds for every input the claim
  covers, without relying on running code.
- `DEFINITIONAL`: true by the definition of the quantities involved; a
  one-step consequence, not a separate result.
- `EMPIRICAL`: measured on specific test inputs. It describes those inputs and
  is not a guarantee for others.

**Abbreviations.** p_L is the logical error rate. d_eff is the effective
code distance as a decoder sees it. GF(2) is arithmetic modulo 2, where addition is exclusive or (XOR).
MWPM is minimum-weight perfect matching, the graph decoder used by
PyMatching. BP-OSD is belief propagation with ordered-statistics decoding.

## Production checks

| Rule ID | Check | Catches | Severity | Runs by default |
|---|---|---|---|---|
| `DEM001` | [`detectability`](#detectability) | A mechanism that flips an observable but no detector | error | yes |
| `DEM002` | [`sensitivity`](#sensitivity) | A declared detector that no mechanism triggers | warning | yes |
| `DEM003` | [`observable_coverage`](#observable_coverage) | A declared observable that no mechanism flips | error | yes |
| `DEM004` | [`probability_bounds`](#probability_bounds) | A probability that is not in (0, 1); `p = 1` | error; warning for `p = 1` | yes |
| `DEM005` | [`duplicates`](#duplicates) | A target repeated inside one mechanism; one signature shared by several mechanisms | warning; info for a shared signature | yes |
| `DEM006` | [`correctability`](#correctability) | One syndrome that maps to different observable sets | warning | yes |
| `DEM007` | [`null_mechanism`](#null_mechanism) | A mechanism with no detector and no observable | warning | yes |
| `DEM008` | [`high_probability_mechanisms`](#high_probability_mechanisms) | A probability above 0.3; a coin-flip mechanism; an overloaded detector (with `max_load`) | warning | yes |
| `DEM009` | [`mechanism_arity`](#mechanism_arity) | A mechanism component with more than 2 detectors | warning | no (opt-in) |
| `DEM010` | [`observable_independence`](#observable_independence) | Observables that are linearly dependent over GF(2) | warning | yes |
| `DEM011` | [`detector_redundancy`](#detector_redundancy) | Detector redundancy that differs from a declared expectation | warning | yes (skipped without context) |
| `DEM012` | [`mechanism_time_span`](#mechanism_time_span) | A mechanism that spans more than one round | warning | yes (skipped without context) |
| `DEM013` | [`connectivity`](#connectivity) | A decoding graph with more than one component | warning; error with `single_decoding_graph=true` | yes |
| `DEM014` | [`distance`](#distance) | A logical error lighter than a declared distance | error | no (opt-in) |
| `DEM015` | [`boundary_symmetry`](#boundary_symmetry) | Per-observable distances that differ | warning | no (opt-in) |

Profiles select checks for you. `boundary_symmetry` and `mechanism_arity` are
in `graphlike`; `distance` is in no profile. See the
[command-line interface (CLI) reference](cli.md) for the profile list.

## Report disclosures

A passing battery does not by itself mean a DEM was audited. The report flags
three cases where it was not. `[partial-parse]` and `[vacuous]` do not change
the exit code. An `inconclusive` result (listed under `[partial]`) contributes
exit code `2`, even under `--severity error`, so incompleteness is never
silent.

| Disclosure | Meaning |
|---|---|
| `[partial-parse]` | The DEM contains instructions emlint cannot represent; the checks ran on a partial view. |
| `[vacuous]` | The DEM has no error mechanisms, so every mechanism-level check had nothing to examine. |
| `[partial]` | Some selected checks emitted no verdict (`skipped` or `inconclusive`). |

`[vacuous]` appears as `is_vacuous` in the JSON and SARIF (Static Analysis
Results Interchange Format) outputs. See
[limitations](limitations.md#an-empty-audit-is-not-a-clean-audit).

## What each result means

Each entry answers, in order: what the check catches, why it matters, its
severity and whether it runs by default, how to fix a failure, the context it
uses, and its limits.

### `detectability`

Rule ID `DEM001`.

- **Catches:** an error mechanism that flips one or more logical observables
  but triggers no detector, such as `error(0.01) L0`.
- **Why it matters:** the decoder gets no syndrome for that fault, so it can
  never correct it. Each occurrence adds its probability directly to p_L.
- **Severity:** `error`. Default battery.
- **Assumes:** a failure means some single fault flips an observable and no
  detector. That is a defect only if the circuit is meant to have fault
  distance at least 2 and its detectors are the complete syndrome the decoder
  gets (`complete_syndrome`).
- **Fix:** give the fault a detector. Usually a `DETECTOR` is missing after the
  last syndrome round, or `OBSERVABLE_INCLUDE` points at the wrong measurement.
  The failing mechanisms are in `counter_example_data.mechanisms`.
- **Context:** none by default. With `circuit_role=state_preparation` or
  `post_selected_verification` the check is `skipped`, because the detectors
  of such circuits need not form a complete syndrome. Declare `complete_syndrome=true`
  to run it anyway. Once any `circuit_role` or a profile is declared, the
  check needs `complete_syndrome`; without it, or with `false`, the result is
  `inconclusive`.
- **Limits:** it examines one mechanism at a time. A combination of
  mechanisms that is undetectable together is the job of `correctability` and
  `distance`.

### `sensitivity`

Rule ID `DEM002`.

- **Catches:** a declared detector that no error mechanism triggers.
- **Why it matters:** the detector carries no information for the decoder. It
  often means a fault path is missing from the noise model, or the detector
  compares the wrong measurements.
- **Severity:** `warning`. Default battery.
- **Fix:** add the missing noise on the gates that feed the detector, or fix
  the detector's `rec[...]` targets. If the detector is intentionally outside
  the fault model, accept the warning and record why.
- **Context:** optional `expected_detector_ids` lists the exact detector IDs
  the source declared, so sparse IDs are checked correctly.
- **Limits:** a detector whose outcome is constant (it always fires, or never
  fires) also has no mechanism in the DEM. From DEM text the two cases look
  the same, which is why this is a warning. A DEM with no mechanisms at all is
  `skipped` and the report flags it as vacuous.

### `observable_coverage`

Rule ID `DEM003`.

- **Catches:** a declared observable that no error mechanism flips.
- **Why it matters:** the decoder always predicts "no flip" for that
  observable, so its real logical errors are hidden and p_L looks better than
  it is.
- **Severity:** `error`. Default battery.
- **Assumes:** a failure means no fault flips that observable. That is a
  defect only if every declared observable is meant to be a logical observable
  that noise can flip.
- **Fix:** check every `OBSERVABLE_INCLUDE` with the reported index. It may
  target the wrong qubit, the wrong basis, or the wrong index.
- **Context:** declare `--context expected_observables=N` (or set
  `model.expected_observables = N`). Stim infers the observable count from the
  highest index used. If every mechanism of the highest-index (or only)
  observable is dropped, that observable disappears from the DEM and cannot be
  detected from the text alone. Declaring the count closes this gap. On the
  measured dropped-observable defects, the default caught 3 of 16 and the
  declared count 16 of 16, with no false positive on clean DEMs (EMPIRICAL).
  The pass message names the key when it is not declared.
- **Limits:** a DEM with no mechanisms at all is `skipped` rather than failing
  once per observable: noiseless reference models keep their observables, and
  the report already flags the model as vacuous.

### `probability_bounds`

Rule ID `DEM004`.

- **Catches:** a mechanism probability that is not a valid noise rate.
  - `error`: zero, negative, above 1, `NaN` or infinite.
  - `warning`: exactly `p = 1`, a flip that always happens.
- **Why it matters:** a zero rate is a no-op that should have been pruned, and
  the other invalid values break decoder weights. A `p = 1` mechanism is a fixed
  frame change, not noise, and is usually a placeholder.
- **Severity:** `error`, or `warning` when the only finding is `p = 1`.
  Default battery.
- **Assumes:** nothing about the circuit. Stim never writes a rate outside
  (0, 1], so a failure means the DEM text did not come from a correct Stim
  export or was edited afterwards. A rate of 0 changes nothing in the
  distribution the DEM describes: it fails as a representation error, because
  Stim never writes one, not
  because the model's noise is wrong.
- **Fix:** trace the mechanism back to the DEM generator and its noise
  parameters. Common causes are numerical underflow, probabilities added
  instead of XOR-combined, and placeholder values.
- **Context:** none.
- **Limits:** Stim's parser already rejects negative, above-1 and non-finite
  values in DEM text, so a `.dem` file with them exits `3`. emlint reports them
  when a model is built in Python. Values in (0.5, 1) are left to
  `high_probability_mechanisms`. Next to an error, a `p = 1` mechanism is
  still named, under `deterministic_mechanisms`.

### `duplicates`

Rule ID `DEM005`. Two findings with two severities:

- **Catches:**
  - a target repeated inside one mechanism, such as `error(p) D0 D0`
    (`warning`);
  - one detector/observable signature shared by distinct mechanisms (`info`).
- **Why it matters:** DEM readers disagree on a repeated target: some cancel
  it, some keep a self-loop, and one decoder rejects the model. A shared
  signature matters when the entries are the same fault path counted twice:
  the decoder then sees the wrong probability.
- **Severity:** `warning` for a repeated target; `info` for a shared
  signature, which never changes the exit code. With both, the result is a
  `warning` and carries both. Default battery.
- **Fix:** delete the repeated target, or re-export from a producer that
  XOR-folds repeated targets. For a shared signature that is one fault path,
  replace the entries with one mechanism of probability
  `p_eff = p1(1 - p2) + p2(1 - p1)`.
- **Context:** `dem_assembly=concatenated` or `monolithic` replaces the
  two-hypothesis message with the one that matches how the DEM was built;
  any other value exits `3`.
- **Limits:** Stim leaves equal signatures unfused across `REPEAT` blocks and
  decomposition variants, so on generated DEMs a shared signature is usually
  benign. Groups marked `[mixed decomposition]` are distinct fault paths.

### `correctability`

Rule ID `DEM006`.

- **Catches:** one detector syndrome that maps to more than one observable
  set, for example `D3 D7` with `L0` in one mechanism and `L1` in another.
- **Why it matters:** the decoder cannot tell which logical correction to
  apply, so it guesses. When neither mechanism of a conflicting pair is
  `^`-decomposed (or each one's components are disjoint), their XOR flips no detector but flips an observable: a
  weight-2 undetectable logical error, so the DEM's distance is at most 2
  (DEFINITIONAL).
- **Severity:** `warning`. Default battery.
- **Fix:** compare the conflicting witnesses' detector coordinates. Distant
  conflicts suggest a missing stabilizer measurement or a miswired gate.
  Co-located conflicts suggest a degenerate code or a `decompose_errors=True`
  artifact, which are expected.
- **Context:** none. The `subsystem-code` profile requires `circuit_role`.
- **Limits:** it compares mechanisms pairwise. It does not examine larger
  combinations and does not compute the code distance. A decomposed mechanism
  is compared by the union of its components, so its conflict does not by
  itself bound the distance, and a distance-2 code does not always fail here.
  When a mechanism's components share a detector (Stim never writes that), the
  union differs from what the mechanism flips, the XOR of its components; the
  check then also compares those effective sets, so overlapping components
  cannot hide a weight-2 undetectable logical.
  It fires on some correct circuits whose fault distance is 2: every Stim
  memory task at code distance 2, and Stim's `color_code:memory_xyz` at code
  distance 3, whose gate noise gives 2-fault undetectable logicals (Stim's
  own `search_for_undetectable_logical_errors` finds them). The warning is
  true there; it describes the circuit, not a compilation defect.

### `null_mechanism`

Rule ID `DEM007`.

- **Catches:** an error mechanism with no detector and no observable, such as
  a bare `error(0.01)`.
- **Why it matters:** it is a provable no-op: no syndrome and no logical flip
  can depend on it. It usually means targets were lost upstream.
- **Severity:** `warning`. Default battery.
- **Fix:** delete the line, or restore its targets if the generator dropped
  them.
- **Context:** none.
- **Limits:** it flags only empty support on both sides, never merely
  low-weight mechanisms. A hand-written DEM may carry an intentional no-op
  line, which is why this is a warning.

### `high_probability_mechanisms`

Rule ID `DEM008`. Three findings. `high` and `coin_flip` judge *events*: an
event is a target set, and its rate is the XOR fold of the rates of every
line that flips exactly those targets. One line at `0.4` and two lines that
fold to `0.4` give the same verdict, cause, counter-example and message.

- **Catches:**
  - `high`: an event with rate above `threshold` (default `0.3`). A line
    with a rate outside `[0, 1/2)` and above `threshold` is reported as
    written, because there the fold no longer bounds its lines;
  - `coin_flip`: an event with rate within `tol` (default `1e-6`) of 0.5, at
    least one detector and no observable (a line within `tol` of 0.5 is
    judged as written when a sibling on its target set has a negative or
    NaN rate);
  - `load` (only with a declared `max_load`): a detector whose combined firing
    probability, the XOR fold of every mechanism touching it, exceeds
    `max_load`.
- **Why it matters:** on a low-noise device, a rate above 0.3 usually means
  probabilities were added (`p1 + p2`) instead of XOR-combined
  (`p1 + p2 - 2*p1*p2`). A coin-flip mechanism fires on every other shot and
  carries no information, yet a decoder may treat it as a likely error. An
  overloaded detector is noise that no single mechanism shows.
- **Severity:** `warning`. Default battery; `load` runs only with `max_load`.
- **Fix:** review how the generator combines probabilities. A coin-flip
  mechanism is expected in subsystem codes (for example Bacon-Shor gauge
  detectors) and a construction bug in a stabilizer code.
- **Context:** `max_load` (a probability in [0, 1]) turns on the `load`
  finding. In Python, `threshold=`, `tol=` and `allow_erasure=True` adjust
  the check; `allow_erasure` raises the threshold to 1 for every mechanism, so
  set it only on erasure-dominated models.
- **Limits:** at `max_load = 0.5` the `load` finding adds nothing (PROVEN,
  for `allow_erasure=False`, `threshold <= 0.5` and finite probabilities in
  [0, 1]): XOR-folding probabilities that are each at most 0.5 stays at most
  0.5, so an overload needs a mechanism above 0.5, which `high` already flags.
  A probability outside [0, 1] makes the load undefined: the result is
  `inconclusive` unless another finding fails. The XOR fold assumes
  independent mechanisms.

### `mechanism_arity`

Rule ID `DEM009`.

- **Catches:** a mechanism whose widest `^`-separated component has more than
  `max_check_weight` raw detector targets (default 2).
- **Why it matters:** a graph decoder such as MWPM accepts only edges with
  one or two detectors. A wider component cannot be decoded as written.
- **Severity:** `warning`. Opt-in: the `graphlike` profile or
  `--only mechanism_arity`.
- **Fix:** regenerate the DEM with `decompose_errors=True`, or use a
  hypergraph decoder such as BP-OSD and leave this check off.
- **Context:** none. In Python, `max_check_weight=` sets the limit.
- **Limits:** it encodes a graphlike-decoder assumption, which is why it is
  not in the default battery. `error(0.0625) D0 D3 ^ D1 D2 ^ D4` passes: each
  component has at most two targets, even though their XOR flips five.

### `observable_independence`

Rule ID `DEM010`.

- **Catches:** declared observables whose incidence rows are linearly
  dependent over GF(2), for example `L1` always flipping with `L0`.
- **Why it matters:** the DEM claims more independent logical qubits than it
  has. One observable is the product of others, or has no support.
- **Severity:** `warning`. Default battery.
- **Fix:** check the `OBSERVABLE_INCLUDE` targets of the observables named in
  `dependent_observables`.
- **Context:** none. In Python, `allow_dependent_observables=True` accepts
  dependence.
- **Limits:** dependent observables are legitimate in some degenerate codes.
  On a vacuous DEM (no declared error mechanisms), the check returns `skipped`
  because incidence rank is undefined. The old name `linear_independence` is a
  deprecated alias of this check.

### `detector_redundancy`

Rule ID `DEM011`.

- **Catches:** a detector redundancy (number of detectors minus the GF(2) rank
  of their incidence rows) that differs from a declared expectation.
- **Why it matters:** a surplus or a deficit of redundant syndrome bits means
  detectors were added, dropped or miswired relative to the code family.
- **Severity:** `warning`. Default battery, but `skipped` without context.
- **Fix:** compare the reported `direction` and `delta` with the detectors
  your circuit declares.
- **Context:** required: `--context expected_redundancy=N` (for example k/2 for
  bivariate bicycle codes with k logical qubits).
- **Limits:** skipped when no expectation is declared, and when the
  observables are dependent.

### `mechanism_time_span`

Rule ID `DEM012`.

- **Catches:** a mechanism whose detectors span more than `max_span`
  measurement rounds (default 1). Each mechanism is reported once, with a
  class:
  - `local`: 2 to `max_weight` (default 2) detectors, all with coordinates,
    every pair within `max_spatial_distance` (default 1.5) in space;
  - `bulk`: every detector strictly between the first and last rounds of the
    DEM.
- **Why it matters:** a long time-like edge can halve d_eff. A `local` span
  can come from a hook error caused by a wrong CNOT order; a `bulk` span from
  a skipped stabilizer reset or measurement.
- **Severity:** `warning`. Default battery, but `skipped` without context.
- **Fix:** first confirm the declared time axis is right. Then inspect the
  gate schedule and the resets between the rounds the mechanism spans.
- **Context:** required: `--context round_axis=<index>`, the coordinate that
  holds the round. Stim's generated circuits put the round on the last
  coordinate (`round_axis=-1`); some quantum low-density parity-check (qLDPC)
  producers put it first (`round_axis=0`).
- **Limits:** a heuristic. Correct schedules also produce such mechanisms
  (for example Stim's colour-code schedule spans two rounds). Per class, the
  check is skipped without detector coordinates and (`bulk`) with fewer than
  three rounds; it is inconclusive when coordinate widths differ or too few
  mechanisms carry coordinates.

The old names `hook_errors` and `temporal_span` are deprecated aliases. Each
runs this check restricted to its class (`local` or `bulk`) and the report
adds a deprecation note. Selecting both runs the whole check; ignoring one
removes its class. The functions `check_hook_errors` and
`check_temporal_span` stay importable and return results under their old
names.

### `connectivity`

Rule ID `DEM013`.

- **Catches:** a detector-mechanism Tanner graph (detectors joined through the
  mechanisms that touch them) with more than one connected component.
- **Why it matters:** a component without an observable can never help
  correct a logical error, and a split graph can drop d_eff to 1.
- **Severity:** `warning`; `error` with `single_decoding_graph=true`. Default
  battery. No profile raises it: until 0.2.7 `strict-dem` did, which failed
  correct Stim circuits whose final-layer detectors no fault can flip.
- **Assumes:** a failure means the faults do not join every detector and
  boundary into one graph. That is a defect only if the DEM is meant to be a
  single decoding graph, which `single_decoding_graph=true` states.
- **Fix:** look for a syndrome round, a patch or a detector block that no
  mechanism links to the rest. A detector that no mechanism touches is its own
  component (`sensitivity` reports it too); in a Stim memory circuit whose only
  noise is before-round data depolarization, the final-layer detectors are
  such detectors, and the split is expected. If the DEM is deliberately several independent
  graphs, accept the warning, `--ignore connectivity`, or use the
  `subsystem-code` profile, which disables the check.
- **Context:** `single_decoding_graph=true` makes a failure an `error`,
  with or without a profile; `single_decoding_graph=false` behaves as
  undeclared.
- **Limits:** the `subsystem-code` profile disables it, because subsystem
  codes can have several components. On a vacuous DEM (no declared error
  mechanisms), the check returns `skipped` because there is no decoding graph
  to connect. Connected does not mean one code: every single-detector
  mechanism that flips no observable joins one shared boundary node, as in a
  matching decoder with one virtual boundary, so two unrelated codes in one
  DEM usually pass as one connected graph.

### `boundary_symmetry`

Rule ID `DEM015`.

- **Catches:** per-observable distances that differ by more than
  `max_imbalance` (default 0, exact equality).
- **Why it matters:** in a symmetric code, one observable with a shorter
  distance is the one that fails first, so the code wastes protection on the
  others.
- **Severity:** `warning`. Opt-in: the `graphlike` profile lists it, or use
  `--only boundary_symmetry`.
- **Fix:** check the boundary of the logical with the shortest distance, and
  the observable's `OBSERVABLE_INCLUDE` targets.
- **Context:** none. In Python, `max_imbalance=` sets the tolerance.
- **Limits:** the distances are exact graphlike distances: mechanisms with at
  most two detectors, and each `^` component, are graph edges (equal to the
  length of Stim's `shortest_graphlike_error`). A `^` component with no
  detectors beside one with detectors (`D0 D1 ^ L2`) is no edge, as in Stim
  and PyMatching; the result says how many were left out
  (`dropped_detector_free_components` in the data of a failure). A mechanism with more than two
  detectors and no decomposition makes the result `inconclusive`. Needs at
  least two observables; `skipped` otherwise. If any observable's distance
  cannot be determined, the result is `inconclusive`.

### `distance`

Rule ID `DEM014`.

- **Catches:** a logical error with fewer faults than a declared distance.
  The witness is a set of mechanisms whose XOR flips an observable and no
  detector.
- **Why it matters:** a DEM whose distance is below the code's intended
  distance suppresses errors less than planned.
- **Severity:** `error`. Opt-in: `--only distance`; no profile includes it.
- **Assumes:** a failure means a combination of fewer faults than
  `expected_distance` flips an observable and no detector. That is a defect
  only if the circuit is meant to reach that distance.
- **Fix:** read the witness in `counter_example_data.witness`. Its mechanisms
  usually point at a hook error or a missing detector.
- **Context:** `--context expected_distance=N` declares the target.
- **Limits:** it refutes a declared distance and never certifies one. It does
  not certify code distance; other tools do that better.
  - With a target, a re-validated witness below the target gives `error`.
    Otherwise the result is `inconclusive` (exit `2`), never a pass.
  - Without a target, it reports the graphlike distance (exact when every
    mechanism has at most two detectors). On a hypergraph DEM the graph value
    is an estimate, not a bound (it can be above or below the true distance),
    and the result is `inconclusive`.
  - A time budget of 2 s plus 0.5 ms per mechanism, at most 10 s, turns a long
    search into `inconclusive` with the budget recorded.
  - On the measured inputs the search found witnesses up to weight 4, and
    none of 18 witnesses of weight 5 to 15 within budget (EMPIRICAL). A missed
    witness gives `inconclusive`, never a false pass.

## Deprecated check names

These names still work wherever a check name is accepted (`--check`,
`--only`, `--ignore`, `checks=`, and `only`, `ignore` and
`severity_overrides` in the configuration). Each runs part of its canonical
check, which is the name shown in the report, with a deprecation note.

| Old name | Runs | Notes |
|---|---|---|
| `gauge_detectors` | `high_probability_mechanisms`, `coin_flip` finding | `check_gauge_detectors` stays importable. |
| `aggregate_noise_load` | `high_probability_mechanisms`, `load` finding | Uses `max_load = 0.5` unless `max_load` is declared. Uses the flattened model. |
| `hook_errors` | `mechanism_time_span`, `local` class | Needs `round_axis`. |
| `temporal_span` | `mechanism_time_span`, `bulk` class | Needs `round_axis`. |
| `linear_independence` | `observable_independence` | The detector half is now `detector_redundancy`. |

## Circuit checks

`emlint check memory.stim --circuit` lints a Stim circuit. It runs the circuit
checks, then the DEM battery on the DEM that Stim derives from the circuit.
Circuit results use the same result format as the DEM checks with rule IDs
`CIRC001`–`CIRC011` (renumbering allowed until v0.3.0), and they can only be
selected under `--circuit`. They are outside the stability promise: their names,
rule IDs and messages may change between releases (see [Stability](stability.md)).

A passing circuit check is a statement about the circuit's structure and
annotations, or about the noise as written. It does not show that the
circuit implements the intended code, that every fault path is covered, or
that a decoder succeeds.

### Default circuit checks

These three run on every `--circuit` input.

| Rule ID | Check | Catches | Severity |
|---|---|---|---|
| `CIRC001` | `record_lookback` | A `rec[-k]` target (in a `DETECTOR`, `OBSERVABLE_INCLUDE` or feedback instruction) that reaches before the first measurement. | error |
| `CIRC002` | `noiseless_detector_determinism` | A detector or observable whose parity is not deterministic in the noise-free circuit (Stim's exact flow analysis). | error |
| `CIRC003` | `irreducible_hook_excess` | A bare (unflagged) check cycle of weight `w` ≥ 4 where the ancilla touches the same data qubit more than once, creating more than `w - 3` distinct hook supports of weight at least 2. | warning |

- `record_lookback` is a bounds check. A target that resolves to a wrong but
  existing record passes. Stim already refuses to build a DEM from such a
  circuit; the check adds the witness (instruction, index and offset).
- `noiseless_detector_determinism` is exact where Stim supports the analysis
  and `inconclusive` otherwise, never a pass. It is also `inconclusive` when
  `record_lookback` fails, and when every parity reads fewer than two
  measurement records. For an observable, it combines every
  `OBSERVABLE_INCLUDE` with that index, including inside `REPEAT` blocks. A
  detector whose deterministic noiseless value is 1 passes.
- `irreducible_hook_excess` does not assess CNOT order: one pass over distinct
  data qubits never fails. A wrong order that aligns hook errors with a
  logical operator shows up as a lower distance on the DEM side instead.

### Opt-in circuit checks

Select an opt-in circuit check by name with `--circuit --only NAME`, or use a
circuit-level profile (`surface-code-circuit`, `strict-dem-circuit`,
`leakage`; see the [CLI reference](cli.md#profiles)).

| Rule ID | Check | Catches | Severity | Needs |
|---|---|---|---|---|
| `CIRC004` | `noise_model_intent` | Noise channels that differ from a declared per-class noise profile. The classes are `2q`, `1q`, `meas`, `reset` and `idle`, assigned per qubit in each tick layer. | warning | `expected_noise` (`--circuit-contracts` or Python) |
| `CIRC005` | `measurement_coverage` | A measurement outcome that is deterministic without noise but that no `DETECTOR` or `OBSERVABLE_INCLUDE` reads. | warning | — |
| `CIRC006` | `fault_propagation_weight` | A single fault that spreads beyond the declared data weight without flipping any detector. | warning | `gadget_contract` (`--circuit-contracts` or Python) and at least one noise fault |
| `CIRC007` | `repeat_boundary_tick_consistency` | A `REPEAT` body that uses `TICK` but puts an operation on the same qubit on both sides of a seam, fusing two tick layers. | warning | a `REPEAT` block (count >= 2) whose body uses `TICK` |
| `CIRC008` | `two_qubit_noise_operand_symmetry` | Single-qubit noise after a two-qubit gate on one operand only, with no two-qubit noise on the pair. | warning | noise after at least one entangling gate |
| `CIRC009` | `leakage_relaxation_coverage` | A qubit that may be leaked, with no relaxation (`RELAX` or reset) after its last leakage source although a later operation observes or spreads it. | warning | Deltakit-Stim circuit |
| `CIRC010` | `unheralded_leakage` | A leakage source whose effect reaches a measurement with no detector-referenced herald, so the Deltakit-Stim DEM does not contain it. | warning | Deltakit-Stim circuit |
| `CIRC011` | `logical_action` | A measurement-free Clifford circuit that maps a declared Pauli operator outside its declared output (up to stabilizers): the wrong logical gate. | error | `declared_action` (`--circuit-contracts` or Python) |

Without what the "Needs" column names, the check is `skipped`. On the
command line, `--circuit-contracts FILE` supplies `expected_noise`,
`gadget_contract` and `declared_action` (see the
[CLI reference](cli.md#circuit-contracts)). In Python, pass them to the
function:

```python
import stim
from emlint.circuits import check_noise_model_intent

circuit = stim.Circuit.from_file("memory.stim")
result = check_noise_model_intent(
    circuit,
    expected_noise={"2q": [("DEPOLARIZE2", 0.001)], "meas": [("FLIP", 0.001)]},
)
```

A class missing from `expected_noise` is unconstrained and named in the
result.

- `measurement_coverage` flags only outcomes that are deterministic without
  noise, since such an outcome could have been a detector on its own. Unused
  random outcomes are legitimate (a one-round memory, a GHZ state, lattice
  surgery). Its optional `maximality=True` finding (Python only) also checks
  that the detectors and observables span every deterministic parity, which
  catches a dropped detector whose records other detectors still read.
- `repeat_boundary_tick_consistency` does not change the DEM: noise is
  positional. It matters when a later tool attaches noise per tick layer.
- `two_qubit_noise_operand_symmetry` treats a two-qubit channel or correlated
  error that pairs one operand with a qubit outside the gate as noise on that
  operand alone. A Pauli flip just before an operand's measurement belongs to
  that measurement and is not compared, and unheralded single-qubit noise just
  before an operand's reset is not compared either (the reset discards it). A
  Pauli flip compares equal however it is written: `X_ERROR(p)`,
  `PAULI_CHANNEL_1` with one term, a single-support `PAULI_CHANNEL_2` term, or
  a one-qubit `E`. When single-qubit noise consistently precedes every
  operation (gates, resets and measurements) with no multi-qubit or trailing
  noise, the check returns `inconclusive` instead of assessing operand
  symmetry. A deliberately noisier control is flagged.
- `leakage_relaxation_coverage` and `unheralded_leakage` read Deltakit-Stim
  circuits (`LEAKAGE`, `RELAX`, `HERALD_LEAKAGE_EVENT`) and need the optional
  `deltakit_stim` package; on a plain Stim circuit they are `skipped`.
  `unheralded_leakage` confirms each heralded source against the
  Deltakit-Stim DEM. It is `inconclusive` above 256 heralded leaking qubits,
  or when the DEM cannot be built, unless it already found a structural
  violation.
- `logical_action` is `skipped` on circuits with measurements, resets or
  classically controlled gates, and on non-Clifford gates. A wrong
  declaration passes if the circuit matches it.
- Most circuit checks that expand `REPEAT` blocks are `inconclusive` above a
  size limit: 1,000,000 flattened instructions, or 2,000,000 for the leakage
  checks.

The v0.2.6 names `rec_target_validity`, `detector_record_validity`,
`observable_record_validity` and `nondeterministic_detector` are not kept as
aliases: they are unknown check names (exit `3`), and their functions are
removed. Use `record_lookback` and `noiseless_detector_determinism`.

To map DEM mechanisms back to circuit fault locations, use Stim's
`stim.Circuit.explain_detector_error_model_errors`, or
`emlint check model.dem --localize circuit.stim`, which first confirms the
circuit produced that DEM (see the
[CLI reference](cli.md#fault-localization-diagnostic-localize)).

When running `emlint check circuit.stim --circuit --only distance --context
expected_distance=D` (or calling `emlint.circuits.check_distance(circuit,
expected_distance=D)` from Python), `distance` (`DEM014`) runs in circuit-input
mode: every sub-target witness is confirmed against the circuit via Stim's
`explain_detector_error_model_errors`, lists `circuit_witness_locations`, and
names any ancilla hook culprits (`hooks`). Omitting `expected_distance` skips
the check (it never returns a pass on a circuit input). Circuits above 1,000,000
flattened instructions return `inconclusive` without flattening or lowering the
DEM. The circuit is lowered to an undecomposed detector error model, so each
mechanism is one fault class, and `time_budget_s` includes that lowering. A
refutation is withheld as `inconclusive` under `approximate_disjoint_errors=True`,
under `decompose_errors=True`, when any witness mechanism is not realised by one
circuit fault location whose effect is that mechanism's symptom, or when two
witness mechanisms map to mutually exclusive branches of the same noise
instruction that cannot occur together in a single shot.

## Code checks

`emlint check code.json --codes` checks a static stabilizer code: its
generators and, optionally, its logical operators, `k_claimed` and
`d_claimed`. The input format is in the
[CLI reference](cli.md#code-layer-codes); from Python, use
`emlint.codes.check_code` on a model from `from_pauli_strings`,
`from_symplectic`, `from_json` or `from_file`. All five checks run by default
and are exact linear algebra over GF(2), with signs tracked.

| Rule ID | Check | Catches | Severity |
|---|---|---|---|
| `QEC001` | `redundant_stabilizers` | Dependent generators. A dependency whose product is `-I` (or an imaginary phase) leaves no code space. | error for `-I`; info for designed redundancy (product `+I`) |
| `QEC002` | `stabilizer_commutativity` | Two generators that anticommute, or commuting generators whose product is `-I` (for example `XX`, `ZZ`, `YY`). | error |
| `QEC003` | `logical_dimension_corank` | A `k_claimed` that differs from `n - rank S`, or logicals claimed on a code with no non-identity generator. | error |
| `QEC004` | `logical_anticommutativity` | Logical operators that break the canonical relations: logical `X` and `Z` of the same qubit commute, of different qubits anticommute, or two logical `X` (or two `Z`) anticommute. Also a basis of the wrong size. | error |
| `QEC005` | `logical_synthesis` | A logical outside the normalizer of the stabilizer group, inside the stabilizer group, or dependent on the others modulo the stabilizers. Also a basis of the wrong size. | error |

- Subsystem codes (codes specified by gauge generators) are outside the
  domain: the code layer takes stabilizer codes only. Gauge generators given
  as `stabilizers` do not mutually commute, so `stabilizer_commutativity`
  fails at `error` (for example on Bacon-Shor gauge generators).
- When `stabilizer_commutativity` fails, `logical_dimension_corank`,
  `logical_anticommutativity` and `logical_synthesis` are `skipped`: with no
  valid stabilizer group there is no logical space to compare against.
- `logical_dimension_corank` is `skipped` without `k_claimed`. The two logical
  checks are `skipped` when no logicals are supplied but `n - rank S > 0`:
  a missing basis is never a pass.
- A supplied `d_claimed` is reported as unverified in the report's
  diagnostics. emlint does not certify distance.
- An empty check selection raises `ValueError` in Python and exits `3` on the
  command line.
- Building a code rejects `k_claimed < 0` and `d_claimed < 1` with
  `ValueError` (exit `3` on the command line).
- `from_symplectic` takes `H_x` and `H_z` as lists or tuples of rows or as
  2-D NumPy arrays (NumPy is not required). Entries must be the integers `0`
  or `1`, including NumPy integer types. Booleans and floats (even `1.0`)
  raise `ValueError` naming the row and column.

`QEC006` is `stabilizer_equality`, which compares the stabilizer groups of two
codes. It is a Python function (`emlint.codes.check_stabilizer_equality`) and
does not run under `--codes`. It is `skipped` when either input is not a
stabilizer group: two generators anticommute, or a product of generators is
`-I` (for example `XX`, `ZZ`, `YY`, skipped with the message naming the
product `S[0]*S[1]*S[2] = -I`).

## Experimental checks

Candidate checks are developed outside the released package. They do not
ship in `emlint` and cannot be selected from the command line. A candidate
that becomes a production check is announced in the [changelog](https://github.com/MathysRennela/emlint/blob/main/CHANGELOG.md).

## `REPEAT` blocks and large DEMs

Some checks can evaluate a `REPEAT` body once instead of expanding every
iteration. That shortcut is valid only when it gives the same pass or fail as
the fully expanded model; a benchmark alone does not establish this. The
table gives the strategy of each check that uses a shortcut; every other check
works on the expanded model (`model.flattened()`).

| Check | Can repetition create a new violation? | Strategy | Evidence |
|---|---|---|---|
| `detectability` | no: emptiness survives the detector shift | one template per mechanism | PROVEN from definitions |
| `observable_coverage` | no: observable IDs are not shifted | union over templates | PROVEN from definitions |
| `probability_bounds` | no: probabilities are not shifted | one template per mechanism | PROVEN from definitions |
| `null_mechanism` | no: empty support survives the shift | one template per mechanism | PROVEN from definitions |
| `sensitivity` | no: repetition only adds triggered detectors | exact symbolic support for supported shapes; full expansion otherwise | PROVEN from definitions |
| `duplicates` | yes: repetition can create collisions | shared exact expansion | PROVEN from definitions |
| `correctability` | yes: repetition can create conflicts | shared exact expansion | PROVEN from definitions |

`high_probability_mechanisms` folds lines into events with the shared
cross-scope reduction for `high` and `coin_flip`, after a template-level bound
that skips the reduction when no event can reach the threshold, and expands
for `load`. The tests `tests/test_check_oracles.py` and
`tests/test_repeat_optimization.py` compare each shortcut with the expanded
model.

## Reading counter-examples

Indices in a counter-example (`D17`, `L0`) are absolute indices of the DEM you
supplied, after `shift_detectors` and `REPEAT` expansion. emlint never
reorders, merges or renumbers. For large repeated DEMs, counts may refer to
mechanism templates or signatures rather than every expanded iteration. The
text `counter_example` is capped with `(and N more)`; use `--format json` when
a script needs the complete `counter_example_data`.

## Machine-readable output contract (stable)

Each failing verdict carries `counter_example_data` with the keys and value
types below, plus an optional `hint`. This schema is a contract for machine
consumers such as agent loops and continuous-integration tools: changes are
additive only, and a public contract test pins the keys (see
[stability](stability.md)).

- List fields are complete: `mechanisms` names every violating template even
  when the text witness is truncated. The exception is
  `correctability.witnesses_truncated`, which discloses a bound.
- Every failing DEM result also carries a `cause` tag (below).

| Check | `counter_example_data` keys | Types |
|---|---|---|
| `detectability` | `mechanisms`, `instance_count` | `list[str]`, `int` |
| `sensitivity` | `detectors` | `list[int]` |
| `observable_coverage` | `observables` | `list[int]` |
| `probability_bounds` | with an invalid probability (`error`): `mechanisms`, `instance_count`; with a `p = 1` mechanism (alone a `warning`): `deterministic_mechanisms`, `deterministic_instance_count`; both pairs when both occur | `list[str]`, `int`; `list[str]`, `int` |
| `duplicates` | with a shared signature: `mechanisms`, `signature_count`, `location_count`, `mixed_group_count`, `skipped_all_decomposed_count`, `scope_note`, `repeated_target_mechanisms`, `groups`; with only a repeated target: `mechanisms`, `mechanism_count`, `skipped_all_decomposed_count` | `list[str]`, `int`, `int`, `int`, `int`, `str`, `list[str]`, `list[object]`; `list[str]`, `int`, `int` |
| `correctability` | `conflicts`, `total_conflicts`, `mixed_conflict_count`, `witnesses_truncated` | `list[object]`, `int`, `int`, `bool` |
| `null_mechanism` | `mechanisms`, `repeated_targets`, `instance_count` | `list[str]`, `list[list[str]]`, `int` |
| `high_probability_mechanisms` | always `threshold`, `effective_threshold`, `allow_erasure`, `tol`, `findings`; with `high`: `mechanisms`, `instance_count`; with `coin_flip`: `coin_flip_mechanisms`, `coin_flip_instance_count`; with a declared `max_load` also `max_load`, plus `overloaded` when `load` fails or `load_unevaluated` when a probability outside [0, 1] left it unevaluated | `float`, `float`, `bool`, `float`, `list[str]`; `list[str]`, `int`; `list[str]`, `int`; `float`, `list[tuple[int, float]]`, `str` |
| `mechanism_arity` | `mechanisms`, `max_arity`, `max_folded_arity`, `hyperedge_count`, `offending_detector_sets`, `offending_components`, `offending_component_target_counts`, `affected_observables`, `arity_histogram` | `list[str]`, `int`, `int`, `int`, `list[list[int]]`, `list[list[list[int]]]`, `list[list[int]]`, `list[int]`, `dict[str, int]` (JSON object with string keys) |
| `mechanism_time_span` | `mechanisms`, `classification`, `classes`, `round_axis` (one class through an alias: `mechanisms`, `examined`, `unexamined`, and `max_weight` for `local`) | `list[str]`, `list[object]`, `dict[str, object]`, `int` |
| `observable_independence` | `observable_rank`, `declared_observables`, `dependent_observables` | `int`, `int`, `list[{"observable": int, "equals": list[int]}]` |
| `detector_redundancy` | `redundancy`, `expected_redundancy`, `detector_rank`, `declared_detectors`, `direction`, `delta` | `int`, `int`, `int`, `int`, `str`, `int` |
| `connectivity` | `components` | `list[list[int]]` |
| `boundary_symmetry` | `distances`, `imbalance`, `max_imbalance` | `dict[int, int]`, `int`, `int` |
| `distance` | always `witness`, `witness_indices`, `witness_revalidated`, `detector_xor`, `observable_xor`, `search`, `duplicate_signatures_present`, `duplicate_signature_count`; with a declared target `expected_distance`; graph method also `distance`, `exact`, `per_observable`, `observable`; with a witness from the bounded search `distance_upper_bound`; the `combinatorial` and `neighborhood` methods add their search record (`method`, `search_limit`, `smallest_witness_weight`, `evidence_label`, and the counters of that search) | `list[str]`, `list[int]`, `bool`, `list[int]`, `list[int]`, `dict[str, object]`, `bool`, `int`; `int`; `int`, `bool`, `dict[int, int \| None]`, `int`; `int`; `str`, `int`, `int \| None`, `str` |

- `mechanisms` entries are rendered instructions of the form
  `error(p) D<i>… L<j>…`. For `high_probability_mechanisms` each entry of
  `mechanisms` and `coin_flip_mechanisms` is an event: its target set at the
  folded rate, printed to 12 significant digits (`emlint check --localize`
  resolves it to the lines that make it up). `coin_flip_mechanisms` and
  `deterministic_mechanisms` use the same form; a `null_mechanism` entry is
  the bare `error(p)`.
- Each `correctability` entry in `conflicts` is an object with `syndrome`
  (`list[int]`), `observable_sets` (`list[list[int]]`), `witnesses`
  (`list[object]` with `mechanism: str` and `iteration: list[int]`) and
  `mixed_decomposition` (`bool`).
- The deprecated names (`gauge_detectors`, `aggregate_noise_load`,
  `hook_errors`, `temporal_span`, `linear_independence`) report under the
  canonical check and its keys.
- A `distance` run that stops at its time budget is `inconclusive`, not a
  failing verdict, and carries `expected_distance`, `time_budget_s`,
  `elapsed_s`, `time_budget_exhausted` and `certified_pass_excluded`.

### Rule IDs and `cause` tags

- **Rule IDs.** Every DEM check carries a stable `rule_id` (`DEM001` to
  `DEM015`, table above). It appears as `[DEM…]` in text output, as `rule_id`
  in JSON and as `ruleId` in SARIF, where `check_name` stays in
  `properties`. Circuit checks carry `CIRC001` to `CIRC011` in registry order
  (see [Circuit checks](#circuit-checks); renumbering is allowed until v0.3.0,
  after which IDs are never reused or renumbered and new checks append). Code
  checks carry `QEC001` to `QEC006` (see [Code checks](#code-checks)).
- **`cause` tags.** A failing DEM result's `counter_example_data` includes a
  stable `cause` string, so scripts never need to parse the message:

| Check | `cause` values |
|---|---|
| `detectability` | `undetectable_observable_flip` |
| `sensitivity` | `untriggered_detector` |
| `observable_coverage` | `uncovered_observable` |
| `probability_bounds` | `out_of_range_probability`, `deterministic_probability` |
| `duplicates` | `repeated_target_in_mechanism`, `duplicate_signature_across_mechanisms`, `repeated_target_and_duplicate_signature` |
| `correctability` | `same_syndrome_disagreeing_observables` |
| `null_mechanism` | `empty_mechanism` |
| `high_probability_mechanisms` | `high_probability_mechanism`, `coin_flip_mechanism`, `detector_noise_load_exceeded`, or several of them joined with `_and_` when several findings fire |
| `mechanism_arity` | `non_graphlike_mechanism` |
| `observable_independence` | `dependent_observable_rows` |
| `detector_redundancy` | `detector_redundancy_mismatch` |
| `mechanism_time_span` | `local_time_span_exceeded`, `bulk_time_span_exceeded`, `local_and_bulk_time_span_exceeded` |
| `connectivity` | `disconnected_decoding_graph` |
| `boundary_symmetry` | `imbalanced_observable_distances` |
| `distance` | `witness_below_target`, `zero_detector_logical`, `distance_inconclusive` |

### Hints

`hint` is a string or `None`. It is set only on failure, by `detectability`,
`sensitivity`, `duplicates`, `correctability` and `mechanism_time_span`. A
hint is a hypothesis about where to look, phrased as such; it is never a
verdict about the root cause.
