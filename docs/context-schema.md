# Context & Provenance Schema (`schema_version = "1"`)

`emlint` accepts structured context metadata through `emlint.check(..., context=...)`, CLI `--context KEY=VALUE` flags, and `[tool.emlint.context]` in `pyproject.toml`. All keys are validated by `emlint.context.parse_context()` (`ContextSchema`, version `"1"`): **unknown keys and invalid types fail loudly** with `ValueError` (exit code `3` on the CLI) rather than being silently ignored.

## Schema fields

| Key | Type (Python / TOML / CLI) | Consuming layers | Meaning |
|---|---|---|---|
| `schema_version` | `str` (`"1"`) | All layers | Optional explicit schema version tag; defaults to `"1"`. Unsupported versions fail loudly. |
| `circuit_role` | non-empty `str` | `emlint` profiles | Circuit role (e.g. `memory`, `state_preparation`, `post_selected_verification`). |
| `complete_syndrome` | `bool` (`true`/`false`) | `emlint` (`detectability`) | Asserts detectors form the complete available syndrome. |
| `decoder` | non-empty `str` | none yet (recorded on the report) | Target downstream decoder family (e.g. `mwpm`, `bp_osd`, `correlated`). |
| `single_decoding_graph` | `bool` (`true`/`false`) | none yet (recorded on the report; not forwarded to `connectivity`) | Asserts the DEM represents a single decoding graph. |
| `noise_convention` | non-empty `str` | none yet (recorded on the report) | Declared noise convention (e.g. `independent`). |
| `dem_assembly` | `bool \| str` | `emlint` (`duplicates`) | Declares how the DEM was assembled (`monolithic` vs `concatenated`). |
| `round_axis` | `int` (signed) | `emlint` (`hook_errors`, `temporal_span`) | Coordinate index carrying the round/time axis (default `-1`). |
| `expected_observables` | `int >= 0` | `emlint` (`observable_coverage`) | Expected logical observable count `N` (closes Stim's highest-index inference blind spot). |
| `expected_detector_ids` | `list[int]` / `frozenset[int]` / CSV | `emlint` (`sensitivity`) | Expected non-negative detector IDs (no duplicates). |
| `fault_provenance` | non-empty `str` | `emlint`, experimental provenance checks | One of `elementary`, `undecomposed`, `graphlike`, `decomposed`, `transformed`, `unknown`. |
| `transformation_note` | `str` (may be empty) | `emlint`, experimental provenance checks | Free-text justification when `fault_provenance == "transformed"`. |
| `circuit_generation_path` | non-empty `str` | `emlint`, `emlint[circuits]` | Source of the circuit that produced the DEM. |
| `circuit_converter` | non-empty `str` | `emlint`, `emlint[circuits]` | Tool that compiled the circuit into a DEM (e.g. `stim`, `stimcirq`). |
| `circuit_converter_version` | non-empty `str` | `emlint`, `emlint[circuits]` | Version string of `circuit_converter`. |
| `input_kind` | non-empty `str` | `emlint[circuits]` (CLI `--circuit`) | Report provenance: input kind (`circuit`); set automatically by `emlint check --circuit`. |
| `circuit_checks` | non-empty `str` | `emlint[circuits]` (CLI `--circuit`) | Report provenance: comma-separated circuit checks that ran (or `none`); set automatically. |
| `dem_buildable` | `bool` | `emlint[circuits]` (CLI `--circuit`) | Report provenance: whether the circuit lowered to a DEM; set automatically. |
| `channel_spec` | `Mapping[str, Any]` (TOML table) | `emlint` (`channel_rate_conversion`) | Declared noise channel (`{"kind": "depolarizing1"\|"depolarizing2"\|"bitflip"\|"phaseflip", "p": <float>, "max_fold": <int>}`). |
| `allowed_rates` | `Sequence[float]` / CSV | `emlint` (`rate_deviation_outlier`) | Declared DEM-encoded rate snapshot. |
| `calibration_metadata` | `Mapping[str, Any]` (TOML table) | none yet (validated and recorded only) | Optional hardware calibration / leakage metadata table (string keys). |
| `declared_alignment` | `Mapping[str, Any]` (TOML table) | none yet (reserved for future checks) | Optional declared detector/observable relabeling metadata (string keys). |

## Backward compatibility

- Every existing `--context KEY=VALUE` flag and `ErrorModel` attribute (`expected_observables`, `expected_detector_ids`, `fault_provenance`, `transformation_note`, `circuit_generation_path`, `circuit_converter`, `circuit_converter_version`, `channel_spec`, `allowed_rates`) keeps its previous accepted values. String fields still stringify scalar TOML values (e.g. `circuit_converter_version = 1.0` becomes `"1.0"`), as before the schema.
- **Strict validation:** keys outside the table above now fail with exit code
  `3` instead of being accepted and ignored. A misspelled key such as
  `complete_syndrom` would otherwise silently leave a check without the context
  it needs. Non-scalar values for string fields and non-boolean values for
  boolean fields (e.g. `complete_syndrome = "yes"`) also fail loudly. No
  documented context key was removed; unsupported metadata is now rejected
  rather than silently discarded.
- A key whose consumer column reads "none yet" is validated and recorded on the report but does not change any check's verdict.
- Callers may pass either a plain mapping or a pre-validated `emlint.ContextSchema` instance to `emlint.check(..., context=...)`. Fields a context leaves unset never overwrite metadata already present on a model.
