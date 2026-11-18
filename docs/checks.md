# Check catalog

This page describes the production checks in emlint v0.2. Each check
returns a `PropertyResult` with a pass/fail status, severity, message, and (on
failure) a counter-example. The default battery is `DEFAULT_CHECKS`; checks
that encode a decoder-family assumption (currently `mechanism_arity`) remain in
`ALL_CHECKS` and are opt-in through a profile or an explicit selection.

## Production checks

| Check | Scope | Detects | Severity | Repeat behavior |
|---|---|---|---|---|
| `detectability` | Per mechanism | An observable flip with no detector syndrome | error | Template-local; detector shifts preserve emptiness |
| `sensitivity` | Global detector union | A declared detector never triggered by a mechanism | warning | Exact symbolic support for supported repeat shapes; exact fallback otherwise |
| `observable_coverage` | Global observable union | A declared observable never flipped by a mechanism | error | Template-local union because observable IDs are not shifted |
| `probability_bounds` | Per mechanism | Invalid or suspicious mechanism probabilities | error or warning | Template-local because probabilities are not shifted |
| `duplicates` | Cross-mechanism relation | Repeated detector/observable signatures | warning | Exact shared flattening; repetition can create collisions |
| `correctability` | Cross-mechanism relation | Syndrome-to-observable ambiguity | warning | Exact shared flattening; repetition can create conflicts |
| `null_mechanism` | Per mechanism | Error mechanism with empty detector and observable support | warning | Template-local; repetition preserves emptiness |
| `high_probability_mechanisms` | Per mechanism | Mechanism probability above threshold (default 0.3) | warning | Template-local; probabilities are not shifted |
| `mechanism_arity` | Per mechanism | Mechanism whose widest `^` component exceeds `max_check_weight` raw detector targets (default 2) | warning (opt-in; `graphlike` profile or `--check mechanism_arity`) | Uses flattened model; arity is shift-invariant |
| `hook_errors` | Per mechanism | Local mechanism spanning too many measurement rounds | warning | Repeat-local optimization; skipped when no coords, inconclusive when coverage too partial |
| `temporal_span` | Per mechanism | Bulk mechanism with excessive temporal span | warning | Repeat-local optimization; skipped when no coords, inconclusive when coverage too partial; 2D coords assume the last axis is time |
| `gauge_detectors` | Per mechanism | Mechanism with probability ≈ 0.5 and no logical observable flip (gauge detector event) | warning | Uses flattened model; shift-invariant |
| `linear_independence` | Cross-scope GF(2) | Dependent observable rows / detector redundancy mismatch | warning | Uses flattened model |
| `connectivity` | Global graph | Disconnected detector-mechanism Tanner graph components | error or warning (profile-scoped) | Uses flattened model; repeat expansion is global |
| `boundary_symmetry` | Global graph | Imbalanced per-observable distance lower bounds | warning | Uses flattened model; repeat expansion is global |

## Report disclosures

A passing battery is not by itself a statement that a DEM was audited. The
report layer discloses the three cases where it was not. `[partial-parse]`
and `[vacuous]` are exit-neutral; an `inconclusive` result (surfaced under
`[partial]`) contributes to exit code 2 even under `--severity error`, so
incompleteness is never silent:

| Disclosure | Meaning |
|---|---|
| `[partial-parse]` | The DEM contains instructions emlint cannot represent; the checks ran on a partial view. |
| `[vacuous]` | The DEM has no error mechanisms, so every mechanism-level check had nothing to examine. |
| `[partial]` | Some selected checks emitted no verdict (`skipped` or `inconclusive`). |

`[vacuous]` is reported as `is_vacuous` in the JSON and SARIF outputs. See
[limitations.md](limitations.md) § "An empty audit is not a clean audit".

## What each result means

### `detectability`

Flags an error mechanism that flips one or more logical observables but triggers
no detectors. The decoder has no syndrome signal for that mechanism.

Example:

```text
error(0.01) L0
```

This is an error-severity finding.

### `sensitivity`

Flags declared detectors that no mechanism ever triggers. This can indicate a
missing fault model or a detector wiring problem. It is warning-level because a
model may intentionally omit some physically impossible fault paths, and because
a detector with a constant outcome has no mechanism in the DEM either — the two
cases are indistinguishable from DEM text. A DEM with no mechanisms at all is
reported as `skipped`; the report discloses it as vacuous.

### `observable_coverage`

Flags declared observables that never appear in any mechanism. This commonly
indicates a missing or miswired logical observable. It is an error-severity
finding. A DEM with no mechanisms at all is reported as `skipped` rather than as
one error per observable: noiseless reference artifacts keep their observables
declared, and the report already discloses the model as vacuous.

### `probability_bounds`

Checks mechanism probabilities in two categories.

- `NaN`, infinities, zero, and negative values violate probability validity and
  are error-severity findings.
- Values above `0.5` are warning-level anomalies because conditioned or
  adversarial models may intentionally use them.

A warning-only result from this check has warning severity; a result containing
any unphysical value has error severity.

### `duplicates`

Flags multiple mechanisms with the same detector and observable signature.
When the entries represent the same fault path, their probabilities should be
XOR-folded rather than treated as independent entries. Valid code families and
DEM composition can also produce duplicate signatures, so this check is a
warning.

### `correctability`

Flags a detector syndrome that maps to multiple distinct observable sets. Such
a mapping can make the logical correction ambiguous, but it can also be valid
for degenerate code families or decomposed DEMs. It is therefore a warning in
v0.2, not an unconditional correctness error.

The check is mechanism-local: it does not prove or disprove the general code
distance, and it does not analyze combinations of co-occurring mechanisms.

### `null_mechanism`

Flags error mechanisms whose detector support and observable support are both
empty. Such a mechanism cannot appear in any syndrome or observable flip, so
it is a provable no-op. It is a warning because a hand-written DEM may carry
an intentional no-op line.

The predicate reads only whether both supports are empty, so it is
shift-invariant: repeating a mechanism never creates a violation the template
does not already carry. The check is therefore template-local, and a repeat
body is reported as one witness per template plus an `instance_count` rather
than as one entry per expanded iteration.

### `connectivity`

Verifies that the detector-mechanism Tanner graph forms a single connected
component. A disconnected graph means some detectors can never contribute to
correcting a logical error. Severity is profile-scoped: `error` for a declared
single-decoding-graph profile, `warning` otherwise, and `skipped` for explicitly
decomposed or multi-component models.

### `boundary_symmetry`

Checks that per-observable distance lower bounds are balanced. Requires at
least two logical observables; skipped otherwise. When any declared
observable's distance lower bound cannot be determined (`None`), the check
returns `inconclusive` rather than certifying balance on the remaining subset.
Warning severity.

### `high_probability_mechanisms`

Flags error mechanisms whose probability exceeds a configurable threshold
(default `0.3`). High probabilities can indicate a mis-scaled noise model or an
unpruned combined fault; the check is warning-level because conditioned or
adversarial models may intentionally use large probabilities.

### `mechanism_arity`

Flags mechanisms whose widest `^`-decomposed component exceeds
`max_check_weight` raw detector targets (default `2`). Enabled via the
`graphlike` profile or explicit `--check mechanism_arity` / `--only
mechanism_arity` selection, and excluded from `DEFAULT_CHECKS` because it
encodes a graphlike-decoder assumption. Warning severity.

### `hook_errors`

Flags spatially local mechanisms (`2 <= |det(m)| <= max_weight`, with all
endpoint coordinates present and pairwise spatial distance at most
`max_spatial_distance`) whose temporal span exceeds `max_span` measurement
rounds (default `1`). Skipped when no detector coordinates are declared;
inconclusive when coordinate dimensions are inconsistent or coverage is too
partial. Warning severity.

### `temporal_span`

Flags bulk mechanisms (`|det(m)| > max_weight`) whose temporal span exceeds
`max_span` measurement rounds. Uses the same coordinate-gating rules as
`hook_errors`. Warning severity.

### `gauge_detectors`

Flags mechanisms with non-empty detector support, probability near `0.5`
(`|p - 0.5| <= tol`), and no logical observable flip. This is a structural
warning heuristic for a gauge-like DEM signature (random detector-only events
that carry no error information); whether it represents an intentional
subsystem-code gauge degree of freedom or a stabilizer-code construction bug
depends on caller-supplied code context. Warning severity.

### `linear_independence`

Checks two GF(2) rank properties over the flattened model: (1) whether declared
observable incidence rows are linearly independent (warning when rank is below
the declared observable count, unless `allow_dependent_observables=True`), and
(2) when `expected_redundancy` is supplied, whether detector-row redundancy
matches the declared code-family expectation.

## Experimental checks (not in default battery)

| Check | Scope | Detects | Severity |
|---|---|---|---|
| `distance` | Global (DEM-level combinations) | Minimum-weight detector-free logical error; graph bound or bounded combinatorial search | warning |
| `detector_degree` | Global graph | Detector degree above an absolute or median-relative threshold | warning |
| `observable_detector_coupling` | Global | Asymmetric observable participation (gated only when `max_ratio` is supplied) | warning |
| `undetectable_combination_ambiguity` | Template-local (DEM combinations) | Distinct undetectable combinations implying different logical outcomes | warning |
| `cardinality_imbalance` | Template-local | Non-uniform mechanism-arity distribution (Gini/CV) | warning |
| `syndrome_observable_fragmentation` | Template-local | Detectors reached by mechanisms with conflicting observable sets | warning |
| `independent_event_form` | Template-local | Mechanisms outside independent-Bernoulli event form (`^` components sharing a detector, or repeated target labels) — consumer-compatibility advisory for samplers that assume one independent Bernoulli event per component | warning |
| `decomposed_hyperedge_consistency` | Template-local | ``^``-decomposed mechanisms whose component XOR does not reproduce the merged detector/observable signature (parity inconsistency) | warning |
| `inferred_mechanism_provenance` | Template-local | Decomposed (likely inferred/augmented) mechanisms whose model lacks consistent provenance: labelled elementary/undecomposed, or transformed provenance without a `transformation_note` | warning |
| `inferred_mechanism_detector_support` | Template-local | Inferred mechanisms referencing detectors/observables the model does not declare | warning |
| `coordinate_completeness` | Template-local | Detectors missing coordinates when coordinates are partially declared, or mixed coordinate widths | warning |
| `coordinate_dimension_consistency` | Template-local | Declared detector coordinate tuples with inconsistent widths | warning |
| `fault_location_provenance` | Template-local | Undocumented or transformed fault-location provenance | warning |
| `circuit_conversion_provenance` | Template-local | Partial or undocumented circuit-generation / DEM-conversion provenance | warning |
| `detector_index_continuity` | Template-local | Gaps in the detector index space | warning |
| `rate_consistency` | Template-local | Implied code rate outside caller-supplied bounds | warning |
| `aggregate_noise_load` | Template-local | Detector-level XOR-folded noise load above a caller-supplied threshold | warning |

These live in `experimental/checks.py` and are not part of `ALL_CHECKS`. `bounded_risk_profile` is a diagnostic helper, not a check.

## Repeat-aware evaluation boundaries

The production checks do not all admit the same repeat optimization:

- `detectability`, `probability_bounds`, `observable_coverage`, and
  `null_mechanism` can evaluate repeat templates or scope-local unions without
  expanding every iteration.
- `sensitivity` uses exact symbolic arithmetic-progression support for supported
  repeat shapes and retains exact fallback behavior for unsupported shapes.
- `duplicates` and `correctability` remain cross-scope checks. Their relations
  can be created by repetition, so they use the shared exact flattening boundary.
- A repeat-aware fast path is valid only when its pass/fail result agrees with
  the fully flattened model. A benchmark result alone does not establish that
  equivalence.

## Repeat-aware contract (v0.2.3)

| Check | Quantifier structure | Repetition creates new violation? | Shifts preserve predicate? | Preferred evaluation strategy | Proof/evidence status | Flattened-oracle coverage |
|---|---|---|---|---|---|---|
| `detectability` | per mechanism | no (repeats an existing undetectable mechanism) | yes (emptiness is shift-invariant) | template-local | PROVEN from definitions | `tests/test_check_oracles.py`, `tests/test_repeat_optimization.py` |
| `observable_coverage` | global observable union | no (a missing observable stays missing) | yes (observable IDs are not shifted) | template-local union | PROVEN from definitions | `tests/test_check_oracles.py`, `tests/test_repeat_optimization.py` |
| `probability_bounds` | per mechanism | no (probabilities are not shifted) | yes | template-local | PROVEN from definitions | `tests/test_check_oracles.py`, `tests/test_repeat_optimization.py` |
| `sensitivity` | global detector union | no (repetition can only add triggered detectors) | yes for supported shapes | exact symbolic support; exact fallback otherwise | PROVEN from definitions | `tests/test_check_oracles.py`, `tests/test_repeat_optimization.py` |
| `duplicates` | cross-mechanism relation | yes (repetition can create signature collisions) | n/a (cross-scope) | exact shared flattening | PROVEN from definitions | `tests/test_check_oracles.py`, `tests/test_repeat_optimization.py` |
| `correctability` | cross-mechanism relation | yes (repetition can create syndrome conflicts) | n/a (cross-scope) | exact shared flattening | PROVEN from definitions | `tests/test_check_oracles.py`, `tests/test_repeat_optimization.py` |
| `null_mechanism` | per mechanism | no (empty support is shift-invariant) | yes | template-local | PROVEN from definitions | `tests/test_check_oracles.py`, `tests/test_repeat_optimization.py` |

## Reading counter-examples

Counter-examples identify the relevant detector, observable, or mechanism. For
large repeated DEMs, counts may refer to mechanism templates or signatures
rather than every expanded repeat iteration. In `correctability`, structured
JSON contains the rendered conflicts and reports `total_conflicts` plus
`witnesses_truncated` when output is bounded. Use the JSON format when a script
needs the structured `counter_example_data` field.

## Machine-readable output contract (stable)

Each failing verdict carries `counter_example_data` with the exact keys and
value types below, plus an optional `hint` string. This schema is contractual
for machine consumers (coding-agent loops, CI tooling): additive changes only.
List fields are complete — `mechanisms` names every violating template even
when the text witness is truncated — except where a truncation flag
(`correctability.witnesses_truncated`) discloses a bound. Only the
human-readable `counter_example` string is capped with `(and N more)`.
The `hint` field is `str | None` (default `None`), populated only on failure,
and phrased as a hypothesis — a check states a concrete remediation
possibility, never a verdict about the root cause.

| Check | `counter_example_data` keys | Types |
|---|---|---|
| `detectability` | `mechanisms`, `instance_count` | `list[str]`, `int` |
| `sensitivity` | `detectors` | `list[int]` |
| `observable_coverage` | `observables` | `list[int]` |
| `probability_bounds` | `mechanisms`, `instance_count` | `list[str]`, `int` |
| `duplicates` | `mechanisms`, `signature_count`, `location_count`, `mixed_group_count`, `skipped_all_decomposed_count`, `scope_note`, `repeated_target_mechanisms`, `groups` | `list[str]`, `int`, `int`, `int`, `int`, `str`, `list[str]`, `list[object]` |
| `correctability` | `conflicts`, `total_conflicts`, `mixed_conflict_count`, `witnesses_truncated` | `list[object]`, `int`, `int`, `bool` |
| `null_mechanism` | `mechanisms`, `instance_count` | `list[str]`, `int` |
| `high_probability_mechanisms` | `mechanisms`, `instance_count`, `threshold`, `effective_threshold`, `allow_erasure` | `list[str]`, `int`, `float`, `float`, `bool` |
| `mechanism_arity` | `mechanisms`, `max_arity`, `max_folded_arity`, `hyperedge_count`, `offending_detector_sets`, `offending_components`, `offending_component_target_counts`, `affected_observables`, `arity_histogram` | `list[str]`, `int`, `int`, `int`, `list[list[int]]`, `list[list[list[int]]]`, `list[list[int]]`, `list[int]`, `dict[str, int]` (JSON object with string keys) |
| `hook_errors` | `mechanisms`, `examined`, `unexamined`, `max_weight` | `list[str]`, `int`, `int`, `int` |
| `temporal_span` | `mechanisms`, `examined`, `unexamined` | `list[str]`, `int`, `int` |
| `gauge_detectors` | `mechanisms` | `list[str]` |
| `linear_independence` | `observable_rank`, `declared_observables`, `dependent_observables` (observable-deficiency failure) or `redundancy`, `expected_redundancy`, `detector_rank`, `declared_detectors`, `direction`, `delta` (redundancy mismatch) | `int`, `int`, `list[{"observable": int, "equals": list[int]}]` or `int`, `int`, `int`, `int`, `str`, `int` |
| `connectivity` | `components` | `list[list[int]]` |
| `boundary_symmetry` | `distances`, `imbalance`, `max_imbalance` | `dict[int, int]`, `int`, `int` |

`mechanisms` entries are rendered instruction strings of the form
`error(p) D<i>… L<j>…`, with the target list empty when the mechanism has none
(a `null_mechanism` entry is the bare instruction `error(p)`). Each
`correctability` entry in `conflicts` is an object
with `syndrome` (`list[int]`), `observable_sets` (`list[list[int]]`),
`witnesses` (`list[object]` with `mechanism: str` and `iteration: list[int]`),
and `mixed_decomposition` (`bool`).

The `duplicates` failure message is context-sensitive: declare
`--context dem_assembly=concatenated` (or `monolithic`) to replace the default
both-hypotheses wording with the claim matching the DEM's known origin.

Checks that can state a concrete remediation populate `hint` on failure:
`detectability`, `sensitivity`, `duplicates`, and `correctability`. Hints are
heuristic interpretations with warning-grade epistemics; do not treat them as
root-cause verdicts.
