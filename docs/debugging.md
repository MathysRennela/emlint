# Debugging with emlint

When a check fails, its counter-example identifies where to start. This guide
connects each production check to common circuit or DEM-construction mistakes.

## `detectability` fails

> `error(0.001) flips L0 but triggers 0 detectors`

The mechanism flips a logical observable but no detector fires. The decoder has
no syndrome signal to correct it.

**Possible causes:**

- A `DETECTOR` instruction was omitted from a syndrome measurement round.
- `OBSERVABLE_INCLUDE` targets the wrong qubit or basis.

**Where to look:** inspect the round that should cover the data qubits referenced
by the failing mechanism. Check that the syndrome extraction round ends with a
`DETECTOR` pointing at the intended measurement record.

## `sensitivity` fails

> `Detector(s) not triggered by any error mechanism: D17@(1,0,2)`

The detector is declared but no modelled fault ever triggers it.

**Possible causes:**

- The ancilla is measured in the wrong Pauli basis.
- Detector coordinates or `rec[...]` indices are off by one.
- A syndrome round was removed while its detector declaration remained.
- The fault model omits errors that should participate in this detector.

**Where to look:** use the detector coordinates to identify the syndrome round
and spatial position. Verify the corresponding ancilla schedule and noise model.
This is a warning because some detectors may intentionally be outside the
represented fault support.

## `observable_coverage` fails

> `Observable(s) not flipped by any error mechanism: L1`

The observable is declared but no mechanism flips it.

**Possible causes:**

- `OBSERVABLE_INCLUDE` refers to the wrong qubit or circuit location.
- An observable index is off by one.
- A reset or basis change removed the intended correlation.

**Where to look:** search the circuit for every `OBSERVABLE_INCLUDE` with the
reported index and verify that the referenced qubit belongs to the logical
operator support.

## `probability_bounds` fails

> `error(0.0) D0 D1 — zero probability`  
> `error(nan) D3 — NaN probability`

The mechanism has a zero, negative, non-finite, or otherwise suspicious
probability.

**Possible causes:**

- Numerical underflow produced a zero instead of pruning the mechanism.
- Probability composition used ordinary addition instead of the appropriate
  XOR/channel composition.
- A generated DEM contains a placeholder such as `nan`, `-1`, or `0`.
- A conditioned or adversarial model intentionally uses a probability above
  `0.5`; this is reported as a warning rather than an unconditional error.

Trace the mechanism's detector and observable targets back to the DEM-generation
code and its noise parameters.

## `duplicates` fails

> `error(0.001, 0.001) share signature D3 D7; XOR-fused probability is 0.001998`

Multiple mechanisms share the same detector and observable signature.

**Possible causes:**

- Sub-circuit DEMs were concatenated without merging coincident mechanisms.
- A legitimate code-family boundary or decomposition produced equivalent
  signatures.

If the mechanisms represent the same fault path, combine their probabilities
using XOR fusion rather than treating them as independent entries:

```text
p_eff = p1(1 − p2) + p2(1 − p1)
```

Use `--severity error` in CI when warnings from a known-correct code family are
not actionable.

## `correctability` fails

> `syndrome {D3 D7} maps to observable sets {L0}, {L1}`

The same detector syndrome is associated with mechanisms that flip different
observables. This can make the logical correction ambiguous.

**Possible causes:**

- Two physically distinct faults produce the same syndrome but different
  logical effects.
- A missing stabilizer measurement or miswired gate merged distinct fault paths.
- A degenerate code family legitimately admits multiple logical mappings.
- DEM decomposition produced multiple component mechanisms with this signature.

This check is warning-level in v0.2. Inspect the reported syndrome and
observable sets before deciding whether the result is a circuit bug or an
expected property of the code family.

**Scope:** the check examines mechanisms individually. It does not analyze
combinations of co-occurring faults or prove the general code distance.

## `null_mechanism` fails

> `Found 1 null error mechanism instance(s) across 1 distinct location(s) that
> trigger no detector and flip no observable`

An error mechanism with no detector targets and no observable targets. It
contributes nothing to the syndrome and nothing to the logical flip, so no
decoder can observe it and no correction can depend on it. It is a provable
no-op.

**Possible causes:**

- A hand-written or third-party DEM carries an intentional no-op line. This is
  the expected case, and it is why the check is warning-level.
- A mechanism was emitted with its targets lost — for example a `^`-separated
  decomposition component whose targets were dropped upstream. Decomposition
  provenance is not preserved in v0.2 (see `limitations.md`).
- A fault site was declared in a circuit but produced an error instruction with
  no observable effect, so the DEM no longer represents the fault it came from.

**Scope:** the predicate is *empty support on both sides*, never even detector
weight. A mechanism flipping several detectors is not flagged. The check does
not assert that a DEM is a faithful model of a circuit, and it does not detect
merely low-weight mechanisms.

## `high_probability_mechanisms` fails

> `error(0.4) D0 D1 — probability 0.4 exceeds threshold 0.3`

A mechanism probability is above the configured threshold (default 0.3). High
probabilities can indicate a mis-scaled noise model or a mechanism that should
have been pruned.

**Possible causes:**

- A noise parameter was set an order of magnitude too high.
- A rare combined fault was assigned an implausibly large probability.
- The threshold is too strict for an intentional adversarial/conditioned model
  (raise via the check's `threshold` argument).

## `mechanism_arity` fails

> `Found 1 mechanism(s) with component arity > 2`

A `^`-decomposed mechanism has a component whose raw detector target count
exceeds `max_check_weight` (default 2). Such wide components can be invisible
to weight-limited decoders. This check is opt-in: run it with
`--check mechanism_arity` or through the `graphlike` profile.

**Possible causes:**

- A stabilizer measurement touches more data qubits than the decoder weight
  limit.
- A decomposition produced a component that is too wide to be correctable by
  the assumed decoder.

## `hook_errors` fails

> `error(0.01) D0 D1 has spatial distance ... and temporal span ...`

A local mechanism spanning 2..`max_weight` detectors has temporal span above
`max_span` (default 1) while its endpoints are spatially close. This is a
signature of wrong CNOT ordering in a syndrome extraction round.

**Possible causes:**

- A gate was scheduled in the wrong round, stretching a hook error across
  measurement cycles.
- Detector coordinates are mis-assigned (round axis wrong).

Skipped when no detector coordinates are declared; inconclusive when coordinate
dimensions are inconsistent or coverage is too partial.

## `temporal_span` fails

> `Found 1 bulk mechanism(s) with excessive temporal span`

A mechanism touches many detectors (more than `max_weight`) and spans more
measurement rounds than `max_span`. Bulk/long-range mechanisms can indicate a
mis-scheduled or non-local fault.

**Possible causes:**

- A stabilizer or gauge operator spans too many rounds.
- Coordinate round indices are off by one.

Skipped when no detector coordinates are declared; inconclusive when coordinate
dimensions are inconsistent or coverage is too partial.

## `gauge_detectors` fails

> `Found 1 mechanism(s) with probability ≈ 0.5 and no observable flip`

A mechanism with non-empty detector support, probability near 0.5, and no
logical observable flip matches a gauge-like DEM warning signature: it fires
randomly every shot and carries no error information, yet a minimum-weight
decoder may treat it as a likely error. Whether this signature reflects
physical gauge semantics depends on the code family and caller context.

**Possible causes:**

- A subsystem code (e.g. Bacon-Shor) where gauge detectors are expected — in
  that case the finding is structural, not a bug.
- A stabilizer code where such a mechanism can indicate a mis-constructed
  stabilizer or unconditioned random measurement.

## `linear_independence` fails

> `Observable rows are linearly dependent over GF(2): rank 1 < 2 declared observables`

Declared observables are not independent over GF(2), or detector redundancy
deviates from the declared family expectation.

**Possible causes:**

- The DEM claims more independent logical qubits than exist.
- A family expectation (`expected_redundancy`) was mis-declared.
- Detector/observable incidence rows are incomplete (sparse detector IDs).

## `connectivity` fails

> (disconnected detector-mechanism Tanner graph)

The decoding graph has more than one connected component, so some detectors can
never contribute to correcting a logical error.

**Possible causes:**

- A syndrome extraction round is disconnected from the rest of the code.
- A detector was declared but never participates in any mechanism.

Severity is profile-scoped: `error` for a declared single-decoding-graph
profile, `warning` otherwise.

## `boundary_symmetry` fails

> (imbalanced per-observable distance lower bounds)

Per-observable distance lower bounds are imbalanced beyond `max_imbalance`.

**Possible causes:**

- An asymmetric code layout or boundary condition.
- A logical observable with unusually short distance.

Requires at least two logical observables; skipped otherwise.

## General workflow

1. Re-run with the default text output and read the counter-example.
2. Use detector coordinates when available to locate the relevant round.
3. Use `--format json` when a script needs `counter_example_data`.
4. Check whether the finding is an error or a contextual warning.
5. Compare against the [formal properties](formal-grounding.md) and the
   [v0.2 limitations](limitations.md) before changing the circuit.
