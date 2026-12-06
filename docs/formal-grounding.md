# Formal grounding

## Overview

A Stim detector error model (DEM) is a list of independent error mechanisms.
Each mechanism has a probability, a set of detectors it triggers and a set of
logical observables it flips. Every emlint check tests one property of that
list: for example, "no mechanism flips an observable without triggering a
detector". This page states each property as a formula over the mechanisms,
so you can see exactly what a pass or a failure means.

The properties are about the DEM as written. They do not say the DEM matches
the circuit, or that a decoder will succeed. The checks on a stabilizer code
(`--codes`) are stated in [Code-layer properties](#code-layer-properties). The
[check catalog](checks.md) gives each check's severity, context and fixes.

## Notation

A detector error model is treated as a collection of error mechanisms.

- **Error mechanism** `m`: an independent fault with a probability and a
  signature.
- **Detector:** an index `D0`, `D1`, … in the detector list. A mechanism may
  trigger zero or more detectors.
- **Observable:** an index `L0`, `L1`, … of a logical observable. A mechanism
  may flip zero or more observables.
- **Syndrome:** the set of detectors a mechanism triggers.
- **Signature:** the pair (syndrome, flipped observables).

For a mechanism `m`:

- `p(m)` is its probability;
- `det(m)` is the set of detectors it triggers;
- `obs(m)` is the set of observables it flips.

`D` is the set of declared detectors and `O` the set of declared observables.
`|S|` is the number of elements of a set `S`.

Symbols used in the formulas:

| Symbol | Meaning |
|---|---|
| `∀m` | for every mechanism `m` |
| `→` | implies |
| `∧`, `¬` | and, not |
| `∅` | the empty set |
| `⊆` | is a subset of |
| `⋃ₘ` | union over all mechanisms |
| `⊕` | XOR. On sets it is the symmetric difference, so a detector triggered by two mechanisms cancels. On probabilities, `p ⊕ q = p(1 − q) + q(1 − p)`, the probability that exactly one of two independent events happens. |
| GF(2) | the field with two elements, 0 and 1, where addition is XOR |
| `rank_GF2` | the rank of a 0/1 matrix over GF(2) |

## Checked properties

Each section names the check that tests the property. Severity is in the
[check catalog](checks.md).

### Detectability

`detectability`:

```text
∀m, obs(m) ≠ ∅ → det(m) ≠ ∅
```

Every mechanism that flips a logical observable produces a non-empty syndrome.
Otherwise the decoder receives no detector information about that logical
fault.

### Sensitivity

`sensitivity`:

```text
D ⊆ ⋃ₘ det(m)
```

Every declared detector is triggered by at least one mechanism. A detector
with a constant outcome also has no mechanism, so a failure is a warning.

### Observable coverage

`observable_coverage`:

```text
O ⊆ ⋃ₘ obs(m)
```

Every declared observable is flipped by at least one mechanism. An observable
absent from all mechanisms may be missing or miswired.

### Probability bounds

`probability_bounds`:

```text
∀m, p(m) is finite and 0 < p(m) ≤ 1     (error otherwise)
∀m, p(m) ≠ 1                             (warning otherwise)
```

Invalid values (`NaN`, infinities, zero, negative values, or a value above 1)
are errors. `p = 1`, a flip that always happens, is a warning. Values in
(0.5, 1) are not flagged here; `high_probability_mechanisms` reports them.

### Duplicate signatures

`duplicates`:

```text
∀m ≠ m′, (det(m), obs(m)) ≠ (det(m′), obs(m′))
```

No two mechanisms share a signature. A shared signature can mean one fault
path was counted twice; its probabilities should then be combined with `⊕`.
A shared signature alone is reported at `info`, because distinct fault paths
legitimately share signatures in multi-round DEMs. A target repeated inside
one instruction (`D0 D0`) is a `warning`.

### Correctability

`correctability`:

```text
∀m, m′, det(m) = det(m′) → obs(m) = obs(m′)
```

Each syndrome maps to at most one observable set, mechanism by mechanism. If
`m` and `m′` violate this, then `det(m) ⊕ det(m′) = ∅` and
`obs(m) ⊕ obs(m′) ≠ ∅`: together they form an undetectable logical error of
two mechanisms, so the distance is at most 2 (DEFINITIONAL, when neither
mechanism is `^`-decomposed). Degenerate codes and decomposed DEMs can
violate the property legitimately, so a failure is a warning.

This is not a code-distance theorem. It compares mechanisms pairwise and does
not examine larger combinations.

### Null mechanism

`null_mechanism`:

```text
∀m, ¬(det(m) = ∅ ∧ obs(m) = ∅)
```

A mechanism with no detector and no observable contributes nothing to any
syndrome or logical flip. It is a provable no-op.

### High-probability mechanisms

`high_probability_mechanisms` has three findings. `threshold` defaults to
0.3, `tol` to 10⁻⁶; `max_load` has no default.

```text
high:       ∀m, p(m) ≤ threshold
coin_flip:  ∀m, ¬(|p(m) − 0.5| ≤ tol ∧ obs(m) = ∅ ∧ det(m) ≠ ∅)
load:       ∀d ∈ D, ⊕_{m : d ∈ det(m)} p(m) ≤ max_load      (only with max_load)
```

The `load` term is the probability that detector `d` fires, assuming the
mechanisms are independent: the `⊕`-fold of the probabilities of every
mechanism that touches `d`.

At `max_load = 0.5` the `load` finding never adds a failure (PROVEN, for
finite probabilities in [0, 1], `threshold ≤ 0.5` and `allow_erasure=False`).
Writing `q ⊕ p = 1/2 − 2(1/2 − p)(1/2 − q)`, a fold that starts from 0 and
combines probabilities each at most 1/2 stays at most 1/2, by induction. So
the load exceeds 0.5 only if some mechanism has `p > 0.5`, which `high`
already flags.

A coin-flip mechanism fires on about half of all shots and carries no error
information. Whether it is an intended gauge degree of freedom (subsystem
codes) or a bug (stabilizer codes) depends on context that the DEM text does
not carry.

### Mechanism arity

`mechanism_arity`:

```text
∀m, max over the ^-components c of m of |det(c)| ≤ max_check_weight     (default 2)
```

`|det(c)|` counts raw detector targets in a component, before XOR folding. A
graph decoder needs every component to have at most two.

### Mechanism time span

`mechanism_time_span` reads the round of each detector `d`, `round(d)`, from
the coordinate `round_axis`. For a mechanism `m`, let
`span(m) = max_{d ∈ det(m)} round(d) − min_{d ∈ det(m)} round(d)`. Let
`r_first` and `r_last` be the first and last rounds over all declared
detectors.

```text
local:  ∀m with 2 ≤ |det(m)| ≤ max_weight, coordinates on every d ∈ det(m),
        and every pair of detectors within max_spatial_distance in space:
          span(m) ≤ max_span
bulk:   ∀m with |det(m)| ≥ 2, coordinates on every d ∈ det(m),
        and r_first < round(d) < r_last for every d ∈ det(m):
          span(m) ≤ max_span
```

Defaults: `max_span = 1`, `max_weight = 2`, `max_spatial_distance = 1.5`.
Mechanisms outside both scopes are not evaluated. These are heuristics:
correct schedules can produce mechanisms that span two rounds.

### Linear independence

`observable_independence` and `detector_redundancy`. Write each observable
and each detector as a 0/1 row with one column per mechanism, set to 1 where
the mechanism flips that observable or triggers that detector.

```text
rank_GF2(observable rows) = |O|                              (observable_independence)
|D| − rank_GF2(detector rows) = expected_redundancy           (detector_redundancy)
```

Dependent observable rows mean the DEM claims more independent logical qubits
than it has. Dependent observables are legitimate in some degenerate codes,
so this is a warning. Detector redundancy, the number of detectors minus
their rank, is checked only against a declared `expected_redundancy`, and a
mismatch is also a warning.

### Connectivity

`connectivity`:

```text
The Tanner graph (detectors joined through the mechanisms that trigger them)
has exactly one connected component.
```

A disconnected graph means some detectors can never contribute to correcting
a logical error.

### Boundary symmetry

`boundary_symmetry`. For each observable `ℓ`, let `d_ℓ` be its exact
graphlike distance: the fewest graph edges whose `⊕` flips `ℓ` and triggers
no detector. A mechanism with at most two detectors is one edge; each
`^`-component of a decomposed mechanism is one edge.

```text
max_ℓ d_ℓ − min_ℓ d_ℓ ≤ max_imbalance      (default 0)
```

Requires at least two observables. A mechanism with more than two detectors
and no decomposition makes the result inconclusive.

### Distance

`distance`. A logical error is a set `S` of mechanisms with

```text
⊕_{m ∈ S} det(m) = ∅   and   ⊕_{m ∈ S} obs(m) ≠ ∅
```

The distance is the smallest `|S|` over all logical errors. With a declared
`expected_distance`, the check fails only when it finds and re-validates a
logical error `S` with `|S| < expected_distance`. It never certifies that the
distance holds: no witness means `inconclusive`.

## Code-layer properties

The code checks (`--codes`) read a stabilizer code on `n` qubits: generators
`S = (S_0, …, S_{m-1})`, Pauli operators with signs, and optional logical
operators `X̄_1, …, X̄_k'` and `Z̄_1, …, Z̄_k'`. Each Pauli operator `P` without its
sign is a vector `(x | z)` in GF(2)^{2n}, and two operators commute exactly
when their symplectic product `x·z' + z·x'` is `0`. `rank S` is the GF(2) rank
of the generator vectors, `⟨S⟩` the group they generate, and `N(S)` the
operators that commute with every generator. Signs are tracked exactly in every
product.

| Check | Property |
|---|---|
| `stabilizer_commutativity` | `S_i` and `S_j` commute for all `i < j`, and `-I ∉ ⟨S⟩`. |
| `redundant_stabilizers` | `rank S = m`; otherwise every dependency in a GF(2) basis of the dependencies multiplies to `+I` (an `info` finding), and a product other than `+I` is an `error`. |
| `logical_dimension_corank` | `n - rank S = k_claimed`, and `rank S > 0` whenever logical qubits are claimed or logical operators supplied. |
| `logical_anticommutativity` | `k' = n - rank S`; `X̄_i` and `Z̄_j` anticommute exactly when `i = j`; any two `X̄` commute, and any two `Z̄` commute. |
| `logical_synthesis` | `k' = n - rank S`; every supplied logical is in `N(S)` and not in `⟨S⟩`; the supplied logicals are linearly independent modulo `⟨S⟩`. Together these say they form a basis of `N(S)/⟨S⟩`. |

The logical checks and `logical_dimension_corank` are evaluated only when
`stabilizer_commutativity` holds: without it `n - rank S` is not the number of
logical qubits. Each property is decided by Gaussian elimination over GF(2),
with no sampling or search, so a pass is exact for the operators supplied. It
is not a claim about the code's distance.

## Counter-example index convention

When a check names a detector (`D17`), a mechanism, or an observable (`L0`),
the index is the index **in the detector error model you supplied**, made
absolute. emlint applies `shift_detectors` offsets and expands `REPEAT`
blocks, so the indices it reports correspond to `dem.flattened()`. emlint
performs no canonicalization, no merging of mechanisms with equal signatures,
and no reordering of mechanisms, detectors or observables.

This matters most for machine-generated DEMs. Compiler pipelines that build
DEMs from stored per-gadget pieces often renumber detectors into a canonical
order. If you lint such a DEM, emlint reports the canonical indices
unchanged: state the numbering rather than assume it.

If emlint ever gains a normalization step, this convention will instead be
reported as a field of the report (text, JSON and SARIF) with the
normalization applied. It is a contract term, not a pending feature.

## Scope of the properties

The DEM properties are properties of the DEM given to emlint, and the code
properties are properties of the generator and logical lists given to it.
They do not prove that:

- the original circuit generated the intended DEM;
- a decoder is configured correctly;
- a code has a particular distance;
- all multi-fault combinations are correctable.

See the [limitations](limitations.md) for representation and `REPEAT`-block
caveats.

## Further reading

- Stim's [detector error model format
  reference](https://github.com/quantumlib/Stim/blob/main/doc/file_format_dem_detector_error_model.md):
  the instructions and targets these formulas read.
- Dueñez, *An Introduction to Quantum Error Correction for Mathematicians*
  (lecture notes, 2026), section 8: background on detectors, logical
  observables and the DEM as `δ = Df, o = Of`, where `f` is the fault vector,
  `D` and `O` are the detector and observable incidence matrices, and `δ`
  and `o` are the resulting syndrome and observable flips. Its two
  approximations (mutually exclusive faults modeled as independent, and
  faults on more than two detectors split into graph edges) are inherent to
  the DEM format or covered by `mechanism_arity`.
