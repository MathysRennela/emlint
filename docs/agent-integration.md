# Agent integration guide

How to run emlint inside a coding-agent loop: the agent writes or edits a Stim
detector error model (DEM), emlint reports, the agent fixes, and the loop
repeats. This page is for machine consumers. For what each finding means, see
the [check catalog](checks.md) and the [debugging guide](debugging.md).

## The loop

```
author/edit DEM  →  emlint check file.dem --format json  →  parse exit code
      ↑                                                        ↓
      └────────────── fix targeted mechanisms ←── findings + hints
```

A minimal loop step:

```bash
emlint check candidate.dem --format json
```

Branch on the exit code:

| Exit | Meaning | Agent action |
|---|---|---|
| `0` | All checks passed. Skips are allowed and shown by `any_skipped`. | Check `is_vacuous` (below), then proceed. Record which checks were skipped. |
| `1` | At least one `error`-severity finding. | A correctness bug in the DEM. Fix it before using the DEM. |
| `2` | Warnings only, or an `inconclusive` result. | Classify each warning as intentional or a bug. Supply the missing context for `inconclusive`. |
| `3` | No checks ran: unreadable or unparseable input, invalid configuration, or a command-line usage error. | Fix the input, flags or configuration. This is **not** a clean report. |

Exit `3` is the code agents most often misread. It means emlint could not
evaluate the input, so "no findings" carries no evidence. Treat it like a
parse failure in your own tooling. Since 0.2.7 every command-line usage error
exits `3`, including an unknown flag, a bad `--format` or `--context` value,
and a check selection that leaves no check (`--only ""`). `--help` and
`--version` exit `0`.

Also read `is_vacuous`. `true` means the DEM has no error mechanisms, so a
green report audited nothing. Treat it like exit `3`: no evidence.

## MCP server and installable skill

emlint ships a small [Model Context Protocol](https://modelcontextprotocol.io)
(MCP) server, `emlint-mcp`, and a coding-agent skill. The
[MCP server page](mcp.md) covers registration, options, tools, tool errors and
the skill. The rest of this page applies to the server's results as much as to
the CLI's: each lint tool returns the CLI's exit code and JSON report
unchanged.

## Reading the JSON report

`--format json` emits a stable top-level shape (values shown for a DEM with
one undetectable mechanism):

```json
{
  "num_detectors": 0,
  "num_observables": 1,
  "num_error_mechanisms": 1,
  "profile": null,
  "context": {},
  "disabled_checks": [],
  "applied_overrides": {},
  "unknown_instructions": [],
  "all_passed": false,
  "any_skipped": true,
  "is_vacuous": false,
  "has_errors": true,
  "has_warnings": true,
  "has_inconclusive": true,
  "results": [ ... ]
}
```

- `profile` and `context` echo what was declared.
- `has_inconclusive` is `true` when a result is `inconclusive`; that alone
  forces exit `2`.
- `is_vacuous` is `true` when the DEM has no error mechanisms. Every
  mechanism-level check then had nothing to examine, so an all-green report
  describes an *empty audit*, not a clean DEM. It carries no severity, so it
  does not change the exit code: you must read it.

Each entry in `results` is one check's result:

```json
{
  "name": "detectability",
  "passed": false,
  "severity": "error",
  "message": "Found 1 undetectable error mechanism instance(s) ...",
  "counter_example": "error(0.01) flips L0 but triggers 0 detectors",
  "counter_example_data": {
    "cause": "undetectable_observable_flip",
    "mechanisms": ["error(0.01) L0"],
    "instance_count": 1
  },
  "status": "verdict",
  "hint": "Hypothesis: an observable flip with no detector syndrome often ...",
  "rule_id": "DEM001"
}
```

Read these fields, in order:

1. **`status`**: `"verdict"`, `"skipped"` or `"inconclusive"`. Only
   `"verdict"` results carry a pass or fail. `skipped` means the check does
   not apply under the declared context (for example `detectability` with
   `circuit_role=state_preparation`). `inconclusive` means the check could
   not decide, usually because context was missing. Neither is a pass. An
   `inconclusive` result forces exit `2`, never a silent exit `0`.
2. **`severity`**: `error` findings are DEM bugs; `warning` findings may be
   intentional. `info` findings never change the exit code and appear in
   `results` only with `--severity info`.
3. **`rule_id`** and **`counter_example_data.cause`**: stable identifiers to
   branch on. See [rule IDs and cause tags](checks.md#rule-ids-and-cause-tags).
4. **`counter_example_data`**: the structured finding. The keys and types of
   each check are contractual and listed in the
   [machine-readable output contract](checks.md#machine-readable-output-contract-stable);
   changes are additive only. Parse these keys, not the prose `message`.
5. **`hint`**: a remediation hypothesis, present only on failure and only for
   `detectability`, `sensitivity`, `duplicates`, `correctability` and
   `mechanism_time_span`. Use it to pick where to look, never as the fix
   itself.

## Prompt-ready contract examples

Findings an agent can act on directly. Mechanism strings are the canonical fix
targets.

```json
{"name": "detectability", "passed": false, "severity": "error", "rule_id": "DEM001",
 "counter_example_data": {"cause": "undetectable_observable_flip",
                          "mechanisms": ["error(0.01) L0"], "instance_count": 1}}
```
→ the mechanism `error(0.01) L0` flips observable `L0` with no detector;
give it detector targets or remove the fault path.

```json
{"name": "probability_bounds", "passed": false, "severity": "error", "rule_id": "DEM004",
 "counter_example_data": {"cause": "out_of_range_probability",
                          "mechanisms": ["error(0.0) D0 D1"], "instance_count": 1}}
```
→ a zero probability is always a bug; prune the mechanism or fix the rate.
Negative, above-1 and non-finite values never reach the checks from DEM text:
Stim's parser rejects them and emlint exits `3`.

```json
{"name": "duplicates", "passed": false, "severity": "info", "rule_id": "DEM005",
 "counter_example_data": {"cause": "duplicate_signature_across_mechanisms",
                          "mechanisms": ["error(0.01) D3 D7", "error(0.02) D3 D7"],
                          "signature_count": 1, "location_count": 1, "...": "..."}}
```
→ the same signature twice, shown only with `--severity info` and never
changing the exit code. If both entries are the same fault path, XOR-fold the
probabilities (`p_eff = p1*(1-p2) + p2*(1-p1)`). If they are distinct fault
paths sharing a merged signature (common on `decompose_errors=True` output),
the finding is expected. Declare `--context dem_assembly=concatenated` (or
`monolithic`) when you know the DEM's origin, and the message states the
matching claim. A target repeated inside one mechanism (`D0 D0`) is the
`warning` form, with cause `repeated_target_in_mechanism`.

## Declaring context

If the agent knows what kind of DEM it is checking, it should say so.
Undeclared context is the main source of noise on DEMs that are not memory
experiments.

```bash
emlint check prep.dem --context circuit_role=state_preparation
emlint check sub.dem --context circuit_role=state_preparation --context complete_syndrome=true
emlint check composed.dem --profile surface-code --context round_axis=-1
```

- A declared role outside a check's domain produces an explicit `skipped`
  result, which does not change the exit code.
- `complete_syndrome=true` re-enables `detectability` on roles that would
  otherwise skip it. Once a `circuit_role` or a profile is declared,
  `detectability` needs `complete_syndrome`; without it the result is
  `inconclusive`.
- Profiles (`strict-dem`, `graphlike`, `surface-code`, `subsystem-code`;
  with `--circuit` also `surface-code-circuit`, `strict-dem-circuit`,
  `leakage`) bundle a check selection and context demands. See the
  [CLI reference](cli.md) and the [context schema](context-schema.md).

## Loop discipline

- **Bound iterations.** Cap fix-and-check cycles (for example at 5). If exit
  `1` persists, hand off to a human rather than churning: a recurring
  error-severity finding usually means a wrong circuit invariant, not a wrong
  patch.
- **Re-run the full battery after each fix.** Do not accumulate results from
  partial runs. `--only` and `--ignore` are for triage; the final gate is the
  full check set.
- **Fix mechanisms, not messages.** Edit the DEM instruction named in
  `counter_example_data.mechanisms` (or the `conflicts` witnesses for
  `correctability`). Never edit a DEM to silence a warning you have not
  classified.
- **Exit `2` is a decision, not a failure.** Warnings (for example `p = 1`
  mechanisms or coin-flip gauge mechanisms) may be correct for the model.
  Record the classification in the loop transcript so the decision can be
  audited.
- **DEM findings are not circuit correctness.** emlint checks properties of
  the DEM as written. It cannot show that the DEM matches the circuit's
  intended semantics. See [limitations](limitations.md).

## Programmatic use

For in-process loops, `emlint.check()` takes the same options and returns a
`Report` of `PropertyResult` objects with the same fields as the JSON output:

```python
import emlint

report = emlint.check(
    dem_string_or_path, context={"circuit_role": "memory", "complete_syndrome": True}
)
if report.has_errors():
    for r in report.results:
        if r.status == "verdict" and not r.passed and r.severity == "error":
            print(r.name, r.rule_id, r.counter_example_data, r.hint)
```

The `PropertyResult` and `Report` contract is stable: additive changes only.
Breaking changes require a major version bump. An empty check selection
(`checks={}`) raises `ValueError`.

### `all_passed()` is not a coverage claim

`Report.all_passed()` returns `True` when checks were **skipped**: a skipped
check is not a failed check. This matches the exit-code contract, where a
plain skip does not change the exit code, but it is a trap for an embedding
caller:

```python
report = emlint.check(dem, context={"circuit_role": "state_preparation"})
report.all_passed()   # True
report.any_skipped    # True: detectability never ran
```

If your gate must know whether the battery ran and audited something, combine
the checks:

```python
if report.all_passed() and not report.any_skipped and not report.is_vacuous:
    ...  # every enabled check emitted a verdict on a non-empty DEM
```

`inconclusive` results also leave `all_passed()` `True` while forcing exit
`2`. A caller that reads only `all_passed()` will treat a DEM that no
deterministic check could evaluate as a clean run; read `has_inconclusive()`
too.

### Test and sweep gates

`emlint.testing.assert_valid` (for pytest, or before a sinter sweep) fails on
a vacuous report since 0.2.7. Pass `allow_vacuous=True` only when an empty DEM
is what you meant to test. See the [CLI reference](cli.md).
