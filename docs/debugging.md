# Debugging with emlint

Find the symptom, then read its likely causes and the fix. Most of this page
covers emlint runs on a Stim detector error model (DEM); the last two sections
cover [circuit checks](#a-circuit-check-fails) (`--circuit`) and
[code checks](#a-code-check-fails) (`--codes`). Each failing check names the
exact mechanisms, detectors, observables, instructions or generators in its
counter-example; start there. The [check catalog](checks.md) has each check's
severity, context and limits.

## First steps

1. Read the counter-example in the default text output.
2. Use detector coordinates, when the DEM has them, to find the round and the
   position.
3. Use `--format json` when a script needs `counter_example_data`.
4. Decide whether the finding is an `error` (a defect) or a `warning` that
   may be intentional for your model.
5. Read the [limitations](limitations.md) before changing the circuit.

## The run itself looks wrong

### Exit code 3, "No static checks were run"

emlint could not lint the input, so the report carries no evidence.

- **DEM text Stim cannot parse**, including probabilities that are negative,
  above 1, `nan` or `inf`: Stim's parser rejects them. Fix the generator.
- **A usage or configuration error**: an unknown flag, a bad `--context`
  value, an unknown profile, or a check selection that leaves no check. Read
  the message on standard error and fix the command or `[tool.emlint]`.

### Everything passes but the report says `[vacuous]`

The DEM has no error mechanisms, so no mechanism-level check examined
anything. Typical causes: a noiseless circuit, or noise parameters left at
zero. Regenerate the DEM with noise.

### A check is `skipped` or `inconclusive`

`skipped` means the check does not apply; `inconclusive` means it could not
decide, usually for lack of context. The message names the missing key.

- `detectability` inconclusive: you declared a `circuit_role` or a profile but
  not `complete_syndrome`. Add `--context complete_syndrome=true` if the
  detectors form the complete syndrome.
- `mechanism_time_span` skipped: add `--context round_axis=-1` for Stim's
  generated circuits.
- `detector_redundancy` skipped: add `--context expected_redundancy=N` if
  your code family has a known redundancy.
- Any check inconclusive with "substrate check(s) failed": an `error` finding
  earlier in the battery suppressed it. Fix that error first.
- A circuit check skipped: `noise_model_intent`, `fault_propagation_weight`
  and `logical_action` need a Python argument (`expected_noise`,
  `gadget_contract`, `declared_action`) that the command line cannot pass; the
  leakage checks need a Deltakit-Stim circuit with leakage instructions.
- A circuit check inconclusive: the expanded circuit is above the check's size
  limit, or Stim could not analyse it; the message gives Stim's reason.
- A code check skipped: see [below](#a-code-check-is-skipped).

## A check fails

### `detectability` fails

> `error(0.01) flips L0 but triggers 0 detectors`

A mechanism flips a logical observable and no detector fires, so the decoder
can never correct it.

- **Likely causes:** a `DETECTOR` is missing, often after the last syndrome
  round; `OBSERVABLE_INCLUDE` targets the wrong qubit or basis.
- **Fix:** inspect the round that should cover the data qubits of the failing
  mechanism. Check that it ends with a `DETECTOR` on the intended measurement
  record.

### `sensitivity` fails

> `Detector(s) not triggered by any error mechanism: D17@(1,0,2)`

A detector is declared but no modelled fault triggers it.

- **Likely causes:** the ancilla is measured in the wrong basis; `rec[...]`
  indices or coordinates are off by one; a round was removed but its detector
  kept; the noise model omits the faults that should reach it.
- **Fix:** use the coordinates to find the round and position, then check
  the ancilla schedule and the noise on the gates that feed it. A detector
  with a constant outcome also lands here; if so, accept the warning.

### `observable_coverage` fails

> `Observable(s) not flipped by any error mechanism: L1`

A declared observable never flips, so its logical errors are hidden.

- **Likely causes:** `OBSERVABLE_INCLUDE` refers to the wrong qubit or
  measurement; an observable index is off by one; a reset or basis change
  removed the intended correlation.
- **Fix:** check every `OBSERVABLE_INCLUDE` with that index against the
  logical operator's support. Declare `--context expected_observables=N` so a
  dropped highest-index observable is also caught.

### `probability_bounds` fails

> `error(0.0) D0 L0 — zero probability`

A mechanism has a probability of zero, or (in a model built in Python) a
negative, non-finite or above-1 value. `p = 1` is a separate warning:

> `error(1.0) D0 L0 — deterministic flip`

- **Likely causes:** numerical underflow produced a zero instead of pruning
  the mechanism; probabilities were added instead of XOR-combined; the
  generator wrote a placeholder; a fixed frame change was folded into the
  noise as `p = 1`.
- **Fix:** trace the mechanism's targets back to the DEM generator and its
  noise parameters. Remove zero-rate mechanisms.

### `duplicates` fails

> `error(0.01) repeats D0`

A mechanism repeats a target (`warning`). With `--severity info` you may also
see a shared signature (`info`, exit-neutral):

> `signature D3 D7: p = {0.01, 0.02} -> p_eff = 0.0296`

- **Likely causes:** a producer other than Stim, or a hand edit, wrote
  `D0 D0`; sub-circuit DEMs were concatenated without merging the same fault
  path; Stim's own `REPEAT` or decomposition output (benign).
- **Fix:** delete the repeated target. If two entries are one fault path,
  replace them with one mechanism of probability
  `p_eff = p1(1 - p2) + p2(1 - p1)`. Declare
  `--context dem_assembly=concatenated` or `monolithic` for a message that
  matches how the DEM was built.

### `correctability` fails

> `syndrome {D3 D7} maps to observable sets {L0}, {L1}`

One syndrome is produced by mechanisms that flip different observables, so
the decoder must guess.

- **Likely causes:** two physically distinct faults with the same syndrome; a
  missing stabilizer measurement or a miswired gate; a degenerate code family
  (expected); `decompose_errors=True` components (expected).
- **Fix:** compare the witnesses' detector coordinates. Distant conflicts
  point at a circuit bug; co-located ones usually do not. If neither mechanism
  is decomposed, the DEM's distance is at most 2.

### `null_mechanism` fails

> `error(0.01)`

A mechanism with no detector and no observable: a provable no-op.

- **Likely causes:** an intentional no-op line in a hand-written DEM; targets
  lost upstream, for example a decomposition component whose targets were
  dropped.
- **Fix:** delete the line, or restore the targets in the generator.

### `high_probability_mechanisms` fails

> `error(0.4) D0 D1 — highest probability mechanism (threshold: 0.3)`

- **Likely causes:** a noise parameter an order of magnitude too high;
  probabilities added (`p1 + p2`) instead of XOR-combined
  (`p1 + p2 - 2*p1*p2`) when merging DEMs; an intentionally high-noise test
  model.
- **Fix:** review how the generator combines probabilities. For an
  intentional model, raise `threshold=` in the Python call or accept the
  warning.

The same check reports coin-flip mechanisms (formerly `gauge_detectors`):

> `p ≈ 0.5, no observable: error(0.5) D0 D1`

Expected in a subsystem code such as Bacon-Shor; in a stabilizer code it
points at a mis-constructed stabilizer or an unconditioned random
measurement. With `--context max_load=P` it also reports an overloaded
detector (`detector load > 0.3: D0: folded load 0.32`): many small
mechanisms that together fire one detector too often.

### `mechanism_arity` fails

> `error(0.01) D0 D1 D2 has arity 3 (max allowed: 2)`

Opt-in. A mechanism component has more detectors than a graph (matching)
decoder accepts.

- **Likely causes:** the DEM was generated without `decompose_errors=True`; a
  decomposition left a component that is too wide.
- **Fix:** regenerate with `decompose_errors=True`, or use a hypergraph
  decoder and leave this check off.

### `mechanism_time_span` fails

> `error(0.01) D1 D3 has temporal span 2 (max allowed: 1) [local, bulk; spatial distance 0]`

A mechanism spans more than `max_span` rounds (default 1).

- **Likely causes:** the declared `round_axis` is not the axis your producer
  uses for time (Stim: `-1`; some quantum low-density parity-check (qLDPC)
  producers: `0`); detector
  coordinates are mis-assigned; a gate scheduled in the wrong round (a hook
  error from a wrong CNOT order); a skipped stabilizer reset or measurement.
- **Fix:** confirm `round_axis` first. Then inspect the schedule between the
  rounds the mechanism spans. A `local` finding is a hypothesis: correct
  schedules, such as Stim's colour code, also span two rounds.

### `observable_independence` fails

> `Observable rows are linearly dependent over GF(2): rank 1 < 2 declared observables`

Observables are linearly dependent over GF(2), arithmetic modulo 2.

- **Likely causes:** the DEM claims more independent logical qubits than
  exist; two observables include the same measurements.
- **Fix:** check the `OBSERVABLE_INCLUDE` targets of the observables in
  `dependent_observables` (the counter-example shows, for example,
  `L1 = L0`).

### `detector_redundancy` fails

> `redundancy |D| - rank = 1, expected 0 (surplus 1); dependent detectors: D1 = D0`

- **Likely causes:** a mis-declared `expected_redundancy`; extra or missing
  detectors; sparse detector IDs that leave incidence rows incomplete.
- **Fix:** recompute the expectation for your code family, then compare with
  the detectors the circuit declares.

### `connectivity` fails

> `Component 1: D0 D1; Component 2: D2 D3`

The decoding graph splits into components.

- **Likely causes:** a syndrome round or patch that no mechanism links to the
  rest; detectors with no mechanism at all; a DEM that is deliberately
  several independent graphs.
- **Fix:** find the component without an observable and the missing noise
  that should connect it. For a deliberately split DEM, ignore the check.

### `boundary_symmetry` fails

Opt-in. Per-observable graphlike distances differ by more than
`max_imbalance`.

- **Likely causes:** an asymmetric layout or boundary; one logical observable
  with an unusually short support.
- **Fix:** inspect the boundary of the observable with the smallest entry in
  `distances`.

### `distance` fails

> `Distance is 3, expected ≥ 4. The DEM is graphlike (all mechanisms weight ≤ 2), so this distance is exact`

Opt-in. emlint found a logical error lighter than `expected_distance`.

- **Likely causes:** a hook error that spreads to several data qubits; a
  missing detector; a wrong declared distance.
- **Fix:** read the witness mechanisms in `counter_example_data.witness`. A
  result of `inconclusive` means no lighter witness was found, which is not a
  proof that the distance holds.

## A circuit check fails

These checks run under `emlint check circuit.stim --circuit`. A circuit run
also lints the DEM that Stim derives from the circuit, so read the DEM
findings above for anything listed after the circuit results. When the
circuit cannot be turned into a DEM, the report says so in a
`circuit_dem_lowering` error and the DEM checks have nothing to run on.

### `record_lookback` fails

> `detector D0 at instruction 2: rec[-2] reaches before the first measurement (only 1 recorded)`

A `rec[-k]` target points before the start of the circuit. Stim refuses to
build a DEM from it.

- **Likely causes:** record offsets computed for a different number of
  measurements per round, after a round, patch or ancilla was added or
  removed; a `DETECTOR` placed before the measurements it reads.
- **Fix:** recompute the offsets from the measurements actually made before
  that instruction. `noiseless_detector_determinism` stays `inconclusive`
  until this check passes.

### `noiseless_detector_determinism` fails

> `D0 is non-deterministic in the noiseless circuit: …`

Without noise, the parity a detector or observable reads is random. Stim
cannot represent it in a DEM; the message carries Stim's explanation of the
collapse.

- **Likely causes:** a detector that compares measurements in incompatible
  bases (an `X`-type stabilizer read after a `Z`-basis reset); a missing reset
  or a wrong reset basis; a detector that skips one of the records its
  stabilizer needs; an observable that does not commute with the stabilizers.
- **Fix:** read the qubits and the instruction named in Stim's explanation,
  then check the reset basis and the records of the named detector. Stim
  reports the first collapse it finds, so fix that one and run again.

### `irreducible_hook_excess` fails

> `q4 (w=4, hooks=2>1; gate order as partner@TICK: q0@0 q1@1 q2@2 q2@3 q3@4)`

An ancilla touches the same data qubit twice in one check cycle, so an ancilla
fault can spread to more distinct sets of data qubits than a single pass
allows.

- **Likely causes:** a duplicated gate in the schedule (`q2@2 q2@3` above); a
  scheduler that merged two rounds without a reset or measurement between
  them.
- **Fix:** remove the repeated interaction, or put the reset or measurement
  that ends the cycle back. The check says nothing about CNOT order: a correct
  set of interactions in a bad order passes.

### `measurement_coverage` fails

> `rec #0 (M 0, instruction #1, after 0 TICKs)`

Opt-in. A measurement whose noiseless outcome is deterministic is read by no
`DETECTOR` or `OBSERVABLE_INCLUDE`, so the error information it carries is
thrown away.

- **Likely causes:** a dropped detector, often in the first or last round;
  final data measurements with no detectors that compare them with the last
  stabilizer round.
- **Fix:** add the missing detector. An unused outcome that is random without
  noise is never flagged.

### `repeat_boundary_tick_consistency` fails

> `REPEAT#0 inner seam fuses 1 + 1 operation(s) into one tick layer; double occupation q0: H then H`

Opt-in. A `REPEAT` body with `TICK`s has no `TICK` at a seam, so the last
layer of one iteration and the first layer of the next share a tick layer and
a qubit.

- **Likely causes:** an exporter that dropped the `TICK` at the end (or
  start) of the repeated body.
- **Fix:** add the `TICK`. The DEM does not change, but any tool that attaches
  noise or schedules per tick layer sees fused layers.

### `two_qubit_noise_operand_symmetry` fails

> `CX 0 1 at instruction #1: q0 gets X_ERROR(0.01), q1 gets none, no two-qubit noise`

Opt-in. After a two-qubit gate, one operand gets noise that the other does
not, and no two-qubit channel covers the pair. The operand without noise is
modelled as perfect.

- **Likely causes:** gate noise attached to the first operand only; a
  `DEPOLARIZE2` or `PAULI_CHANNEL_2` written on the wrong pair.
- **Fix:** use a two-qubit channel on the gate's pair (for example
  `DEPOLARIZE2`), or give both operands the same single-qubit channel. If
  the asymmetry is intended (a noisier control), leave the check off.

### `noise_model_intent` fails

> `layer 2 qubit 3 (2q): expected DEPOLARIZE2(0.001), observed DEPOLARIZE2(0.002)`

Opt-in; needs `--circuit-contracts` or Python. A qubit in a tick layer carries different noise from the
`expected_noise` profile for its class (`2q`, `1q`, `meas`, `reset`, `idle`).

- **Likely causes:** a noise parameter passed to the wrong argument of the
  generator; a missing noise class, such as no measurement flips or no idle
  noise; a rate in the wrong unit.
- **Fix:** compare the named layer and qubit with the generator call. If the
  check is `skipped` with "no qubit-layer was constrained", every qubit-layer
  holds a class the profile leaves out. A qubit takes every class of the
  operations it gets in one tick layer, so `R 0 1` then `CX 0 1` with no `TICK`
  between them is `reset` and `2q` at once; declare both classes, or add the
  `TICK`.

### `fault_propagation_weight` fails

> `X0 at instruction #1 (X_ERROR, after 0 TICKs) -> undetected residual X1*X2 of weight 2 > 1`

Opt-in; needs `--circuit-contracts` or Python. One fault spreads to more data qubits than the
`gadget_contract` allows, and no detector notices it.

- **Likely causes:** a missing flag qubit or verification measurement; a gate
  order that spreads an ancilla fault to the data; a contract whose
  `stabilizers` leave out an operator that would reduce the residual (for a
  prepared logical state, include its logical operators).
- **Fix:** add the flag or detector that catches the named fault, or correct
  the contract.

### `leakage_relaxation_coverage` fails

> `qubit 0: last leakage at instruction #1 (round 0.0), then M at #2 with no RELAX or reset after it`

Opt-in, Deltakit-Stim circuits. A qubit can stay leaked into a later
operation that observes or spreads it.

- **Likely causes:** a leakage model with no `RELAX` or reset step; leakage
  added after the last reset of a round.
- **Fix:** add a `RELAX` or reset where the hardware has one. A producer that
  deliberately lets leakage last until the final measurement can leave the
  check off.

### `unheralded_leakage` fails

> `qubit 0: 1 unheralded leakage source(s), first at instruction #1 (round 0.0)`

Opt-in, Deltakit-Stim circuits. Deltakit-Stim puts leakage into the DEM only
through detectors that read a `HERALD_LEAKAGE_EVENT`. Without one, the leakage
is silently missing from the DEM, and a decoder built from it ignores it.

- **Likely causes:** no `HERALD_LEAKAGE_EVENT` after the leakage; a herald
  whose record no `DETECTOR` reads; a herald read only inside a detector where
  the leaked qubit's own measurement cancels it.
- **Fix:** add a herald and a detector that reads it. A circuit used only for
  sampling, not for decoding from its DEM, can leave the check off.

### `logical_action` fails

> `logical X0 -> +Z, expected X0`

Opt-in; needs `--circuit-contracts` or Python. The noiseless circuit maps a declared Pauli operator to
something other than its declared output: it implements a different logical
gate.

- **Likely causes:** swapped control and target; `CZ` where `CX` was meant; a
  missing or extra single-qubit Clifford such as `H` or `S`; a wrong
  declaration.
- **Fix:** read the actual image (`+Z` above) and compare it with the gate you
  meant. Signs count: write an output with `+` or `-`, or as a
  `stim.PauliString`, to compare signs, and without one to compare up to sign.

## A code check fails

These checks run under `emlint check code.json --codes`, or from Python with
`emlint.codes.check_code`. Generators are numbered `S[0]`, `S[1]`, … in the
order given.

### `stabilizer_commutativity` fails

> `S[0] = +XX and S[1] = +Z_ anticommute`
>
> `S[0]*S[1]*S[2] = -I`

The generators do not define a stabilizer group: two of them anticommute, or
a product of commuting generators is `-I`, so no state is stabilized. The
logical checks are `skipped` until this passes.

- **Likely causes:** a typo in one Pauli string; `X` and `Z` swapped in one
  generator; rows of a parity-check matrix with the wrong qubit order; a sign
  convention that flips a generator, as in `XX`, `ZZ`, `YY`.
- **Fix:** fix the named generators first. For a `-I` product, drop one
  generator of the product or correct its sign.

### `redundant_stabilizers` fails

> `S[2] = S[0]*S[1] up to phase (dependency product -I)`

At `error`, a dependency multiplies to `-I`, which leaves no code space. At
`info` (exit-neutral), the generators are only redundant: the dependency
multiplies to `+I`, as in the toric and bivariate-bicycle codes.

- **Fix:** for `-I`, correct the sign of a generator in the dependency. For
  `info`, nothing is wrong if the redundancy is designed; otherwise drop the
  dependent generator.

### `logical_dimension_corank` fails

> `n = 3, |S| = 2, rank S = 2, k_computed = 1, k_claimed = 2`

`k_claimed` differs from `n - rank S`, the number of logical qubits the
generators leave.

- **Likely causes:** a dependent generator counted as independent; a missing
  generator; a wrong `n`; a `k_claimed` copied from another code.
- **Fix:** trust `rank S` and correct either the generators or `k_claimed`.

### `logical_anticommutativity` fails

The logical operators break the canonical relations: logical `X` and `Z` of
the same qubit must anticommute, all other pairs must commute, and there must
be one `X` and one `Z` per logical qubit.

- **Likely causes:** logical operators listed in a different order for `X` and
  `Z`; one operator for the wrong qubit; a basis for a different `k`.
- **Fix:** pair each logical `X` with the logical `Z` it anticommutes with, in
  the same position.

### `logical_synthesis` fails

> `X0 = +X__ anticommutes with S[0]`

A logical operator is not a logical operator of this code: it anticommutes
with a generator, it is itself a stabilizer, or it depends on the other
logicals modulo the stabilizers.

- **Fix:** multiply the logical by stabilizers or recompute it from the
  normalizer. A logical that is a stabilizer acts trivially on the code space.

### A code check is `skipped`

- All three logical checks: `stabilizer_commutativity` failed.
- `logical_dimension_corank`: no `k_claimed`.
- `logical_anticommutativity` and `logical_synthesis`: no logical operators
  were supplied but the generators leave logical qubits. Supply
  `logical_x` and `logical_z`; a missing basis is never a pass.
