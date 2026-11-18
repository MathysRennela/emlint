# Formal grounding

This page records the mathematical properties checked by emlint v0.2. It is
separate from the getting-started documentation because the definitions are
more stable and precise than the current implementation strategy.

## DEM vocabulary

A detector error model is treated as a collection of error mechanisms.

- **Error mechanism:** an independent fault with a probability and a signature.
- **Detector:** an index in the detector list. A mechanism may trigger zero or
  more detectors.
- **Observable:** an index identifying a logical observable. A mechanism may
  flip zero or more observables.
- **Syndrome:** the set of detectors triggered by a mechanism.

For a mechanism `m`, write:

- `p(m)` for its probability;
- `det(m)` for its detector set;
- `obs(m)` for its observable set.

Let `D` be the declared detector set and `O` the declared observable set.

## Checked properties

### Detectability

```text
∀m, obs(m) ≠ ∅ → det(m) ≠ ∅
```

Every mechanism that flips a logical observable must produce a non-empty
syndrome. Otherwise the decoder receives no detector information about that
logical fault.

### Sensitivity

```text
D ⊆ ⋃ₘ det(m)
```

Every declared detector must be triggered by at least one mechanism. This is a
structural participation property and is reported as a warning because some
models may intentionally contain detectors outside the represented fault
support.

### Observable coverage

```text
O ⊆ ⋃ₘ obs(m)
```

Every declared observable must be flipped by at least one mechanism. An
observable absent from all mechanisms may indicate a missing or miswired
logical observable.

### Probability bounds

```text
∀m, 0 < p(m) ≤ 0.5
```

The implementation also rejects NaN and infinite probabilities. Nonphysical
values (`NaN`, infinities, zero, or negative values) are error-severity
findings. Values above `0.5` are warning-level anomalies because some
conditioned or adversarial models may intentionally use them.

### Duplicate signatures

```text
∀m ≠ m′, (det(m), obs(m)) ≠ (det(m′), obs(m′))
```

The detector/observable signature map is required to be injective. Duplicate
signatures can indicate that a fault path was counted more than once and should
be XOR-folded. The check is warning-level because valid code families and DEM
composition can also produce duplicate signatures.

### Correctability

```text
∀m, m′, det(m) = det(m′) → obs(m) = obs(m′)
```

A detector syndrome should map to at most one observable set at the individual
mechanism level. The check is warning-level because valid degenerate code
families and decomposed DEMs can legitimately contain multiple observable
mappings for a syndrome.

This is not a general code-distance theorem. It does not analyze combinations
of co-occurring mechanisms or prove that a decoder succeeds on every physical
fault pattern.

### Null mechanism

```text
∀m, det(m) = ∅ ∧ obs(m) = ∅  →  m is a no-op
```

A mechanism with empty detector and observable support contributes nothing to
any syndrome or logical flip. It is a provable no-op; the check is
warning-level because a hand-written DEM may carry an intentional no-op line.

### High-probability mechanisms

```text
∀m, p(m) ≤ threshold (default 0.3)
```

Flags mechanisms whose probability exceeds the configured threshold. Advisory:
high probabilities can be intentional for conditioned or adversarial models.

### Mechanism arity

```text
∀m, max_component_arity(m) ≤ max_check_weight (default 2)
```

For a `^`-decomposed mechanism, no component may have more raw detector
targets than the decoder weight limit. Uses the flattened model.

### Hook errors

```text
∀m with 2 ≤ |det(m)| ≤ max_weight, full endpoint coords, and pairwise d_spatial(m) ≤ max_spatial_distance:
  max_round(m) − min_round(m) ≤ max_span
```

Warning heuristic: spatially local mechanisms (few detectors, all endpoints
carrying coordinates, and every pair of endpoints within
`max_spatial_distance`) should not span more than `max_span` measurement
rounds. Mechanisms lacking endpoint coordinates or exceeding
`max_spatial_distance` are outside the heuristic's local scope and are not
evaluated. Requires detector coordinates with a consistent round axis; skipped
without coordinates, inconclusive when dimensions are inconsistent or coverage
is too partial.

### Temporal span

```text
∀m with |det(m)| > max_weight, max_round(m) − min_round(m) ≤ max_span
```

Bulk mechanisms must not span more measurement rounds than `max_span`. Same
coordinate requirements as `hook_errors`.

### Gauge detectors

```text
∀m, ¬(|p(m) − 0.5| ≤ tol ∧ obs(m) = ∅ ∧ det(m) ≠ ∅)
```

Warning heuristic for a gauge-like DEM signature: a mechanism with non-empty
detector support, probability near `0.5`, and no logical observable flip fires
randomly every shot and carries no error information. Whether this signature is
an intentional subsystem-code gauge degree of freedom or a stabilizer-code
construction bug depends on caller-supplied code context; DEM text alone does
not establish physical gauge semantics.

### Linear independence

```text
rank_GF2({obs(m) rows}) = |O|   (observable independence)
|D| − rank_GF2({det(m) rows}) = expected_redundancy   (detector redundancy)
```

Observable rows must be independent over GF(2); detector redundancy must match
the declared family expectation. Warning on observable deficiency (demoted from
error in v0.2.5 because dependent observables are legitimate in degenerate
codes); warning or error on redundancy mismatch depending on profile.

### Connectivity

```text
The detector–mechanism Tanner graph has exactly one connected component
```

A disconnected graph means some detectors can never contribute to correcting a
logical error. Severity is profile-scoped.

### Boundary symmetry

```text
max_observable(distance lower bound) − min_observable(distance lower bound) ≤ max_imbalance
```

Per-observable distance lower bounds must be balanced. Requires at least two
logical observables; skipped otherwise.

## Counter-example index convention

When a check names a detector (`D17`), a mechanism, or an observable (`L0`), the
index is the index **in the detector error model you supplied**, made absolute.
Concretely: emlint applies `shift_detectors` offsets and expands repeat blocks, so
the indices it reports correspond to `dem.flattened()`. emlint performs no
canonicalization, no merging of mechanisms with equal detector signatures, and no
reordering of mechanisms, detectors, or observables.

This matters most for machine-generated DEMs. Fault-tolerant compiler pipelines
that compose detector error models from stored per-gadget artifacts bind
probabilities and canonicalize detector numbering as part of a single contract,
so a canonicalized input has canonical indices. If you lint a DEM that has been
canonicalized, emlint reports those indices unchanged — which is what you want,
but only if the numbering is stated rather than assumed.

If emlint ever gains a normalization or canonicalization step, this section
becomes false and the convention must instead be reported as a field in the
`Report` (text, JSON, and SARIF), with the normalization applied. It is recorded
here as a contract term, not as a pending feature.

## Scope of the properties

These are properties of the DEM representation supplied to emlint. They do not
prove that:

- the original circuit generated the intended DEM;
- a decoder is configured correctly;
- a code has a particular distance;
- all multi-fault combinations are correctable.

See [the v0.2 limitations](limitations.md) for current representation and
repeat-block caveats.
