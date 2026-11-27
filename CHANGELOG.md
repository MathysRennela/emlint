# Changelog

Versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.2.6] — 2026-11-26

Soundness expansion and reporting discipline: promotion of
`aggregate_noise_load` to production (`warning`), exit-neutral `info` severity
tier, profile and context stamping across all output formats, substrate cascade
`inconclusive`, cheap metrics-impact disclosure, plus opt-in circuit and
validation helpers from current `main`.

### Added

- Opt-in prototype circuit input via `emlint check --circuit SOURCE`, with
  `CircuitContext`, explicit DEM-conversion options, circuit checks, and DEM
  checks when lowering succeeds. Circuit checks remain separate from the
  default DEM battery and are not a stable supported API.
- `emlint.testing` assertion and fixture helpers for DEMs and generated
  circuits, plus optional duck-typed `emlint.sinter` task pre-flight helpers.
  Neither helper requires `pytest` or `sinter` at runtime.
- Versioned `ContextSchema` for typed applicability, provenance, calibration,
  rate-snapshot, and circuit-input metadata; unknown keys and invalid values
  fail explicitly.
- `aggregate_noise_load` promoted to production (warning): flags detectors whose
  XOR-folded incident mechanism probability exceeds `max_load` (default `0.5`)
  under the independent-event model, returning `inconclusive` on non-finite
  mechanism probabilities.
- Exit-neutral `info` severity tier on `PropertyResult.severity`
  (`Literal["error", "warning", "info"]`), rendered across `text`, `json`, and
  `sarif` outputs and selectable via `--severity info` (excluded from
  `has_errors()`, `has_warnings()`, and `has_inconclusive()`, so `info`-only
  reports exit `0`).
- Profile and context stamping on `Report` (`Report.profile` and additive
  `Report.context`), surfaced across `text` (`[profile]`, `[context]`), `json`,
  and `sarif` (`runs[].properties`) so every passing certificate records its
  declared assumptions.
- Cheap metrics-impact disclosure in production check docstrings and
  `docs/checks.md` (citing the metric each finding moves and recording
  `null_mechanism` as a check that moves no metric).

### Changed

- Substrate cascade `inconclusive`: when any of the four deterministic
  substrate providers (`detectability`, `observable_coverage`,
  `probability_bounds`, `connectivity`) fails at `error` severity, downstream
  checks in the battery report `status="inconclusive"` instead of noisy
  secondary verdicts. Exit code `1` is unchanged when a substrate error fires.
- Every DEM check now raises `ValueError` when `max_shown` is not a positive
  integer. This prevents an invalid counter-example limit from turning an
  `error` verdict into an exit-neutral skip.
- `emlint.check` validates `channel_spec` and `allowed_rates`. Invalid context
  raises `ValueError` (CLI exit code 3); `allowed_rates` accepts finite,
  non-negative numeric collections or comma-separated strings, and
  `channel_spec` must be a table in `[tool.emlint.context]`.
- Pre-1.0.0 versioning follows plain Semantic Versioning §4: breaking changes
  to declared-stable surfaces use a minor bump and are called out in release
  notes; `1.0.0` is a deliberate stabilization decision, and post-1.0.0
  breaking changes use a major bump.
- `irreducible_hook_excess` documentation and messages now describe repeated
  ancilla/data interactions and clarify that CNOT ordering is not assessed;
  verdicts are unchanged.

### Fixed

- `boundary_symmetry` now compares exact graphlike distances, finds logicals
  that do not touch a boundary, returns `inconclusive` when a higher-weight
  mechanism lacks a graphlike decomposition, and returns `skipped` with fewer
  than two observables. This fixes wrong distance-balance verdicts on decomposed
  and bulk-logical DEMs.

## [0.2.5] — 2026-11-18

Semantic repair wave: decomposition-aware `correctability` and separator-preserving
`duplicates`, protocol-scoped `detectability`, expected detector/observable count
provenance (including the single-observable blind spot), sparse detector-ID
handling, and frontend silent-drop hardening. Degree-threshold absolute arm made opt-in
(`None` by default) to remove an uncalibrated family-dependent constant.

### Added

- `ErrorModel` gains three additive circuit-provenance fields —
  `circuit_generation_path`, `circuit_converter`, and
  `circuit_converter_version` — also accepted as `--context` keys. They record
  where a DEM's source circuit came from and which tool converted it to a DEM,
  so a faulty upstream conversion (e.g. stimcirq) cannot be mistaken for a DEM
  defect.

### Changed

- `check_mechanism_arity` promoted to production (warning, opt-in): flags mechanisms whose widest `^` component exceeds `max_check_weight` raw detector targets (default 2). It is enabled by the `graphlike` profile and explicit selection, but excluded from `DEFAULT_CHECKS` because it assumes a graphlike decoder.
- `check_linear_independence` promoted to production (warning on observable-row dependence; warning or error on family-expected detector redundancy): verifies observable-row independence and family-expected detector redundancy.
- `check_hook_errors` promoted to production (warning): flags local mechanisms spanning too many measurement rounds.
- `check_temporal_span` promoted to production (warning): flags bulk mechanisms with excessive temporal span.
- `check_gauge_detectors` promoted to production (warning): flags mechanisms with probability ≈ 0.5 and no logical observable flip (gauge detector events).
- `observable_coverage` accepts a declared expected observable count
  (`--context expected_observables=N`) and catches the single-observable blind
  spot even when Stim reports zero observables.
- `sensitivity` uses the declared `expected_detector_ids` set instead of an
  implied `0..max` range.
- TD:3 quarantine lifted: decomposition-aware `correctability` and
  separator-preserving `duplicates` re-audited with 0 unadjudicated cases.

### Audit

- Production battery over 53 clean corpus DEMs: 88 findings (87 warning,
  1 error), 85 EXPECTED, 3 GENUINE, 0 UNADJUDICATED, 1 error-severity
  (`detectability` on `loom_shor9_mem_r3.dem`, F-001 GENUINE). The two
  `linear_independence` findings on `circls_bv5_d3.dem` /
  `circls_ghz4_d3.dem` (E-010) are now `warning` severity.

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
  anti-masking contract (`docs/agent-integration.md`); `--severity error` runs
  that produce only warnings still exit 0.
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

- F-001 (Loom Shor undetectable logical error) kept as a genuine positive;
  upstream filing held pending Loom reproduction.
- Promotion verdicts for the five checks above are recorded as of this release.
- `linear_independence` sub-check 1 demoted from `error` to `warning` (dependent
  observables are legitimate in degenerate codes); the check is no longer in
  `_DETERMINISTIC_CHECKS`.

## [0.2.4] — 2026-10-27

Ships new checks (`connectivity`, `boundary_symmetry` and `high_probability_mechanisms`) to production, plus the `duplicates` enhancement (promoted in the same cycle), and the `LOCAL_CHECKS` / `GLOBAL_CHECKS` registry split.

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
- Zero-count repeat bodies no longer produce repeated-target findings. Local repeat traversal now shifts decomposition-hint detector IDs with the mechanism.
- Python 3.10 installations include the `tomli` fallback dependency required by the CLI configuration loader.
- `sensitivity` and `observable_coverage` report a DEM with no error mechanisms as `skipped` instead of failing each declared detector/observable. 

## [0.2.3] — 2026-10-21

Hardening release for existing checks and report/CLI behavior, plus the
`null_mechanism` promotion. Public check signatures and the exit-code contract
remain unchanged.

### Added

- Production check `null_mechanism` (warning): flags error mechanisms whose detector and observable support are both empty. Enabled in the `strict-dem` profile.
- Repeat-aware contract table for all production checks (`docs/checks.md`).
- Vacuity disclosure in the report layer: a DEM with no error mechanisms now reports `[vacuous]` (and `is_vacuous` in the JSON and SARIF outputs) instead of reading as a clean audit. Report-layer only — no new check, no severity change, and no exit-code change.

### Changed

- `duplicates` now identifies groups whose merged signatures match while their
  `^` decomposition structures differ, and includes per-group details in
  `counter_example_data`.
- Reports retain the selected profile in text, JSON, and SARIF output.
- CLI input errors state that no static checks ran; string/path disambiguation
  now handles filesystem errors from path probing.
- `null_mechanism` evaluates repeat templates rather than expanding the repeat body, and reports `instance_count` alongside `mechanisms` in `counter_example_data`.

### Known limitations

- `duplicates` remains a warning for matching merged signatures. Mixed
  decomposition details clarify when those signatures may represent distinct
  fault paths.
- The matched shift-left simulation benchmark is deferred to v0.3 (technical
  debt item 52); no full-corpus shift-left index is claimed.

## [0.2.2] — 2026-09-03

Agent-facing output contract and validation-corpus expansion. No new production checks; no changes to the public check API, severities, or exit-code semantics.

### Added

- Stable machine-readable output contract: each production check documents the exact keys and value types of its `counter_example_data` dict (`docs/checks.md`, §"Machine-readable output contract (stable)").
- `PropertyResult.hint: str | None` (additive, default `None`): optional remediation hint on failed checks, phrased as hypotheses. Rendered in text output (with an epistemic-boundary header and 88-column counter-example wrapping) and in SARIF `properties.hint`.
- Exit code 3 (unlintable input) documented in the exit-code contract alongside 0/1/2 (README, copilot instructions, `docs/cli.md`).
- Applicability status semantics: `emlint.check`/CLI now distinguish a *declared unsupported circuit role* (plain `skipped`, exit-neutral) from *missing required context* on deterministic checks (`inconclusive`, contributes to exit 2 — anti-masking preserved). Warning-severity checks keep the exit-neutral skip in both cases. An explicit `complete_syndrome=True` context claim re-enables `detectability`.
- `duplicates` rescope: honest "signature collision" message with `location_count` in `counter_example_data`, a remediation hint (XOR-fused probability), and a `dem_assembly` context gate that selects the claim matching the declared DEM origin (monolithic vs concatenated).

### Known false positives and status

- `duplicates` (warning) reports graphlike-decomposition signature sharing on clean `decompose_errors=True` DEMs; the `dem_assembly` context gate and the `graphlike` profile context reframe the message. Unchanged verdict semantics.

## [0.2.1] — 2026-08-26

Incremental feature and hardening release: CLI/output-format features, project-level configuration, applicability profiles, and validation hardening. No new production checks; no changes to the public check API, severities, or exit-code semantics.

### Added

- `--only NAMES` / `--ignore NAMES` check selection on the CLI (`--check` retained as a backward-compatible alias for `--only`; passing both is rejected).
- `--format sarif`: SARIF 2.1.0 output. Every check becomes a rule; only failed checks become results.
- Project-level configuration: the nearest `pyproject.toml` may contain a `[tool.emlint]` table with keys `only`, `ignore`, `format`, and `severity`. Command-line options override project settings.
- Applicability profiles (`emlint/profiles.py`) via `--profile`/`--context` on the CLI, `[tool.emlint] profile`/`context` keys, and `emlint.check(..., context=..., profile=...)`. Initial profiles: `strict-dem`, `graphlike`, `surface-code-circuit`, `subsystem-code`. Opt-in: with no declared context or profile, behavior is unchanged.
- `PropertyResult.status` reports disabled, skipped, and inconclusive checks explicitly. Skipped/inconclusive results are visible in text and JSON, excluded from SARIF, and exit-code neutral (the 0/1/2 contract is preserved).
- Repeat-aware diagnostics: `detectability`, `probability_bounds`, `duplicates`, and `correctability` report expanded instance counts (with `instance_count` / `signature_count` in `counter_example_data`). Verdicts are unchanged.
- Frontend: `ErrorMechanism.decomposition_hints` preserves `^`-separated decomposition components from Stim DEMs.
- Validation corpus: stim-generated DEMs pinned by manifest hashes with a byte-reproducibility guard test (`tests/test_corpus_regenerable.py`).

### Changed

- `duplicates` findings (structural and fused) are uniformly `warning` severity.
- CI matrix and tag-triggered release workflow added (`.github/workflows/ci.yml`, `.github/workflows/release.yml`); non-blocking lint workflow over the regression corpus.

## [0.2.0] — 2026-08-06

This version includes optimization to the existing checks, affecting performance relative to v0.1.2. A conscious choice was made to favour speeding up large DEMs at the cost of some overhead for small DEMs.

### Added

- Repeat-aware DEM processing: scope-local checks can inspect repeated mechanisms without expanding every iteration.
- Strict validation of repeat counts, offsets, detector/observable IDs, and tree node types. Invalid internal trees now raise instead of changing a verdict.
- Shared flatten caching for the cross-scope `duplicates` and `correctability` checks.
- Repeat-origin witnesses in `correctability` diagnostics.
- A validated no-repeat dispatcher path that reduces small-model overhead while preserving the existing check behavior.

### Changed

- Scope-local-only selections perform no flatten operation on repeat-free input.
- Cross-scope selections use one shared flatten operation.
- Built-in checks receive isolated read-only views; custom checks receive
  independent defensive views.
- Repeated violations are reported by mechanism template/signature count rather
  than expanded repeat-iteration count.
- `correctability` structured diagnostics include rendered conflicts, a total
  conflict count, and an explicit witness-truncation flag.
- Input failures that prevent linting now use exit code `3`.
- `correctability` is now `warning` severity, to account that some codes violate it by design.
- Existing string file paths remain accepted by the Python API for backward
  compatibility; explicit `Path` objects remain available for unambiguous file input.

### Known limitations

The checks `duplicates` and `correctability` remain flatten-based. Their runtime grows with the expanded mechanism count in repeated DEMs. As a result, the time complexity of a full round of checks is still a function of the number of repeat block rounds.

The Stim frontend still discards `^` separator targets instead of preserving per-component decomposition provenance. The six production checks therefore
validate the combined `ErrorMechanism` representation and do not independently
validate the original decomposition.

### Compatibility

- Python >= 3.10
- Stim >= 1.14
- No breaking changes to the public Python API or check-result exit-code meanings.
  CLI input failures now use exit code `3` so that `2` remains exclusively for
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

[0.2.6]: https://github.com/MathysRennela/emlint/releases/tag/v0.2.6
[0.2.5]: https://github.com/MathysRennela/emlint/releases/tag/v0.2.5
[0.2.4]: https://github.com/MathysRennela/emlint/releases/tag/v0.2.4
[0.2.3]: https://github.com/MathysRennela/emlint/releases/tag/v0.2.3
[0.2.2]: https://github.com/MathysRennela/emlint/releases/tag/v0.2.2
[0.2.1]: https://github.com/MathysRennela/emlint/releases/tag/v0.2.1
[0.2.0]: https://github.com/MathysRennela/emlint/releases/tag/v0.2.0
[0.1.2]: https://github.com/MathysRennela/emlint/releases/tag/v0.1.2
[0.1.1]: https://github.com/MathysRennela/emlint/releases/tag/v0.1.1
[0.1.0]: https://github.com/MathysRennela/emlint/releases/tag/v0.1.0
