# Stability

The stable surface of emlint is what the public contract test,
[`tests/test_public_contract.py`](https://github.com/MathysRennela/emlint/blob/main/tests/test_public_contract.py),
pins. Continuous integration (CI) checks it against a committed snapshot,
`tests/data/public_contract.json`. A change to anything listed below fails
that test until the snapshot is updated in the same change, so every contract
change is visible in review.

## Pinned

- **Checks:**
  - the names in `ALL_CHECKS`, and which of them run by default;
  - the deprecated check names that still select a check, and what they map
    to;
  - each production check's declared severity, scope and determinism (its
    `CheckSpec`).
- **Exit codes:**
  - `0` clean, `1` error finding, `2` warnings or inconclusive results only,
    `3` input that cannot be linted or invalid configuration, including every
    command-line usage error;
  - the multi-target precedence `3 > 1 > 2 > 0`.
- **Command line:** the flags of `emlint check`, `emlint relate` and
  `emlint verify-witness`, their aliases, whether they take a value, and their
  fixed choices.
- **JSON report:**
  - top-level keys and their types;
  - per-result keys (`name`, `passed`, `severity`, `status`, `message`,
    `counter_example`, `counter_example_data`, `hint`, `rule_id`);
  - the multi-target `targets` shape;
  - the allowed `status` and `severity` values.
- **SARIF (Static Analysis Results Interchange Format):** the top-level, run,
  driver and result keys emlint emits, and the `runs[0].properties` keys.
- **Context schema:** `CONTEXT_SCHEMA_VERSION` and the known context keys.
- **Python API:**
  - `emlint.__all__`;
  - the `emlint.check(...)` signature;
  - the `PropertyResult` fields;
  - the `Report` fields and properties.

## Not promised

- Message, hint and counter-example **text**: wording can change in any
  release.
- Experimental checks.
- The circuit checks of `emlint check --circuit` (names, severities,
  messages and which checks run by default).
- Performance numbers.

## What "stable" means before 1.0

emlint follows [Semantic Versioning](https://semver.org/). Before 1.0, rule 4
of that specification applies: a `0.y.z` release may still change the pinned
surface. The contract test makes such a change explicit and reviewed; it does
not forbid it. Every such change is listed in the
[changelog](https://github.com/MathysRennela/emlint/blob/main/CHANGELOG.md).
