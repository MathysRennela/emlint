# Context schema

Some checks need facts that a detector error model (DEM) does not carry, such
as which coordinate holds the round index or how many logical observables the
code has. You declare these facts as context. There are three ways to pass
context:

- the command line: `emlint check model.dem --context round_axis=-1`
  (repeatable);
- `pyproject.toml`: a `[tool.emlint.context]` table;
- Python: `emlint.check(..., context={"round_axis": -1})`.

Every key is validated against the schema below (`schema_version = "1"`).
**An unknown key or an invalid value fails loudly**: a `ValueError` in Python,
exit code `3` on the command line. A misspelled key such as
`complete_syndrom` would otherwise silently leave a check without the context
it needs.

## Schema fields

The "Used by" column names the checks or commands that read a key. "Recorded
only" means the key is validated and stored on the report but changes no
verdict yet.

| Key | Type (Python / TOML / command line) | Used by | Meaning |
|---|---|---|---|
| `schema_version` | `str` (`"1"`) | all | Optional explicit schema version; defaults to `"1"`. Other versions fail. |
| `circuit_role` | non-empty `str` | profiles | Circuit role, for example `memory`, `state_preparation`, `post_selected_verification`. Declaring it turns on applicability enforcement. |
| `complete_syndrome` | `bool` (`true`/`false`) | `detectability` | Asserts that the detectors form the complete available syndrome. Demanded by `detectability` only when `circuit_role` or a profile is declared; `false` always makes it inconclusive. |
| `decoder` | non-empty `str` | recorded only | Target decoder family, for example `mwpm`, `bp_osd`, `correlated`. |
| `single_decoding_graph` | `bool` (`true`/`false`) | `connectivity` | Asserts that the DEM is a single decoding graph. `true` makes a disconnected graph an `error` (with or without the `strict-dem` profile); `false` behaves as undeclared. |
| `noise_convention` | non-empty `str` | recorded only | Declared noise convention, for example `independent`. |
| `dem_assembly` | `monolithic` or `concatenated` | `duplicates` | How the DEM was assembled. Selects the matching explanation for a shared signature. Any other value exits `3`. |
| `expected_distance` | `int >= 1` | `distance` (opt-in) | Declared code distance: the target the `distance` check tries to refute. A re-validated logical fault lighter than it fails at `error`; without it `distance` only reports. Never certifies a distance. |
| `round_axis` | `int` (may be negative) | `mechanism_time_span` | Detector coordinate that holds the round index (Stim's generated circuits: `-1`). `mechanism_time_span`, which replaces `hook_errors` and `temporal_span`, is skipped until it is declared. |
| `expected_redundancy` | `int >= 0` | `detector_redundancy` | Declared detector redundancy of the code family, for example k/2 for bivariate bicycle codes. Without it `detector_redundancy` is skipped. |
| `max_load` | finite `float` in `[0, 1]` | `high_probability_mechanisms` (load finding; also the `aggregate_noise_load` alias) | Maximum probability that an odd number of a detector's independent mechanisms fires (their XOR-folded probability). The finding is off when omitted. An explicit value overrides the alias's historical default of `0.5`. |
| `expected_observables` | `int >= 0` | `observable_coverage` | Expected number of logical observables. Catches an unflipped highest-index observable, which Stim cannot see in DEM text. |
| `expected_detector_ids` | `list[int]` / `frozenset[int]` / comma-separated string | `sensitivity` | The exact non-negative detector IDs, without duplicates. An empty string is rejected; an explicit empty list (Python or TOML) declares a DEM with no detectors. |
| `relation_intent` | `derived`, `support_faithful` or `extended` | `emlint relate` | What the DEM is meant to be relative to the circuit. Without it the relation checks are inconclusive. See [`emlint relate`](cli.md#emlint-relate). |
| `fault_provenance` | non-empty `str` | recorded only | One of `elementary`, `undecomposed`, `graphlike`, `decomposed`, `transformed`, `unknown`. Any other value is invalid configuration (exit `3`). |
| `transformation_note` | `str` (may be empty) | recorded only | Free-text justification when `fault_provenance` is `transformed`. |
| `circuit_generation_path` | non-empty `str` | recorded only | Source of the circuit that produced the DEM. |
| `circuit_converter` | non-empty `str` | recorded only | Tool that compiled the circuit into a DEM, for example `stim` or `stimcirq`. |
| `circuit_converter_version` | non-empty `str` | recorded only | Version of `circuit_converter`. |
| `input_kind` | non-empty `str` | circuit mode (`--circuit`) | Report provenance: the input kind (`circuit`). Set automatically by `emlint check --circuit`; declaring it (or `circuit_checks`, `dem_buildable`, `dem_options`) exits `3` on every run. |
| `circuit_checks` | non-empty `str` | circuit mode (`--circuit`) | Report provenance: the circuit checks that ran, comma-separated (or `none`). Set automatically. |
| `dem_buildable` | `bool` | circuit mode (`--circuit`) | Report provenance: whether the circuit could be converted to a DEM. Set automatically. |
| `dem_options` | non-empty `str` | circuit mode (`--circuit`) | Report provenance: the `--dem-option` values used to lower the circuit, as sorted `key=value` pairs joined by commas. Set automatically, only when an option was given. |
| `channel_spec` | `Mapping[str, Any]` (TOML table) | experimental checks only | Declared noise channel: `{"kind": "depolarizing1"\|"depolarizing2"\|"bitflip"\|"phaseflip", "p": <float>, "max_fold": <int>}`. |
| `allowed_rates` | `Sequence[float]` / comma-separated string | experimental checks only | Declared set of error rates the DEM may use. |
| `calibration_metadata` | `Mapping[str, Any]` (TOML table) | recorded only | Optional hardware calibration or leakage metadata (string keys). |
| `declared_alignment` | `Mapping[str, Any]` (TOML table) | recorded only (reserved) | Optional detector or observable relabeling metadata (string keys). |

## Validation rules

- String fields accept scalar TOML values and parse them as strings, for
  example `circuit_converter_version = 1.0` is read as `"1.0"`.
- Non-scalar values for string fields, and non-boolean values for boolean
  fields (for example `complete_syndrome = "yes"`), fail.
- In Python you can pass either a plain mapping or a pre-validated
  `emlint.ContextSchema`. Fields a context leaves unset never overwrite
  metadata already present on a model.

## Compatibility

- Every context key and `ErrorModel` attribute accepted before the schema
  (`expected_observables`, `expected_detector_ids`, `fault_provenance`,
  `transformation_note`, `circuit_generation_path`, `circuit_converter`,
  `circuit_converter_version`, `channel_spec`, `allowed_rates`) keeps its
  accepted values.
- Keys outside the table now fail with exit code `3` instead of being
  accepted and ignored. No documented key was removed.
- Since 0.2.7, an empty `expected_detector_ids` string (for example
  `--context expected_detector_ids=` from an unset shell variable) is
  rejected instead of declaring "no detectors".
