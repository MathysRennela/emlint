# Examples

Hand-written and generated detector error model (DEM) files for trying emlint.

## Hand-written

- [`buggy.dem`](buggy.dem): a distance-5 surface code with a missing detector
  connection (`D17` is declared but never triggered).
  `emlint check examples/buggy.dem` exits `2` with a `sensitivity` warning
  naming `D17@(1,0,2)` and a `connectivity` warning for the isolated
  component `[17]`.
- [`fixed.dem`](fixed.dem): the same model with `D17` reconnected to its
  neighbours `D9` and `D18`. Every check that can reach a verdict passes, and
  `emlint check examples/fixed.dem` exits `0`.

## Generated

[`generate_examples.py`](generate_examples.py) writes more DEMs, each aimed
at one check, into this directory. Run it from the repository root:

```bash
python examples/generate_examples.py
```

| File | Check exercised | Exit code |
|---|---|---:|
| `surface_code_d5_good.dem` | Baseline: all checks pass | `0` |
| `surface_code_d5_undetectable.dem` | `detectability` (error) | `1` |
| `surface_code_d5_dead_detector.dem` | `sensitivity` (warning), with a `connectivity` warning | `2` |
| `uncovered_observable.dem` | `observable_coverage` (error) | `1` |

The generated files are not committed; regenerate them as needed.
