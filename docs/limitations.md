# v0.2 limitations

emlint v0.2 is a preliminary release. This page lists what a passing report
does not show, and the known limits of the current version.

## What each layer analyses

`emlint check model.dem` analyzes a detector error model (DEM), not the
circuit that produced it or the decoder that reads it. A passing report does
not prove that:

- the circuit generated the intended DEM;
- the decoder is configured correctly;
- the code has a desired distance (emlint never certifies a distance);
- all combinations of physical faults are correctable.

A DEM estimated from syndrome data usually declares no logical observables,
because syndrome samples contain only detector outcomes. `observable_coverage`
then has nothing to check and passes. Declare the observable count with
`--context expected_observables=N` so that an observable no mechanism flips is
reported.

`emlint relate`, which compares a DEM with the reference DEM that Stim derives
from a circuit, compares error probabilities only under
`relation_intent=derived`, within a tolerance. Under `support_faithful` or
`extended`, a DEM whose probabilities differ from the circuit's can pass it.

The circuit checks of `emlint check --circuit` are opt-in and outside the
stability promise ([Stability](stability.md)). Each one
checks one structural property of the circuit or of its noise as written:
together they do not show that the circuit implements the intended code, that
its noise model matches the hardware, or that every fault path is covered.
Three of them (`noise_model_intent`, `fault_propagation_weight`,
`logical_action`) need a declaration supplied either via `--circuit-contracts FILE`
on the command line or as Python keyword arguments,
and the two leakage checks follow the DEM behaviour of Deltakit-Stim 0.2.7.
The text report of a circuit run still opens with the DEM-only notice, because
the DEM checks then run on the derived DEM.

The code checks of `emlint check --codes` read a static list of stabilizer
generators and logical operators. They show that the list defines a valid
stabilizer code with the claimed number of logical qubits and a valid logical
basis. They say nothing about the code's distance (a `d_claimed` is reported
as unverified), about how the code was constructed, or about any circuit or
DEM built from it.

The code checks accept stabilizer codes only. Subsystem (gauge) codes are out
of their domain: a gauge generator set does not commute, so it fails
`stabilizer_commutativity` instead of being read as a subsystem code.

## Warnings are contextual

`warning` findings are deliberately advisory. In particular:

- `sensitivity` can flag detectors that are intentionally unreachable;
- `duplicates` can arise from legitimate code-family structure or DEM
  composition;
- `correctability` can flag valid degeneracy or decomposition behavior;
- `null_mechanism` can flag an intentional no-op line in a hand-written DEM.

Review the counter-example and the code family before treating a warning as a
construction bug. Use `--severity error` when continuous integration (CI)
should report only the unconditional error-severity checks.

## An empty audit is not a clean audit

A DEM with no error mechanisms passes every production check and exits `0`,
because there is nothing for a mechanism-level check to examine. The text
report marks this as `[vacuous]`, and the JSON and SARIF (Static Analysis
Results Interchange Format) outputs carry `is_vacuous: true`, so a
mechanism-free DEM is not mistaken for a checked one.
The Python helper `emlint.testing.assert_valid` fails on a vacuous report
unless you pass `allow_vacuous=True`.

The disclosure covers the case the report can see: no error mechanisms at all.
It does **not** compare the counts against *expected* detector and observable
counts, because a bare DEM does not carry an expectation. A DEM that declares
fewer detectors than the code needs is a different gap, and it is not covered
here.

## Decomposition provenance

The Stim frontend preserves the combined detector and observable exclusive-or
(XOR) semantics of an `error(...)` instruction, but v0.2 does not preserve the
individual components separated by `^` targets. Consequently, emlint cannot
independently validate decomposition hints or explain every warning in terms
of the original components. A later version may preserve them.

## Repeat blocks

v0.2 accepts DEMs containing `REPEAT` blocks. The implementation can inspect
repeat-local structure without expanding every iteration for some checks.
`duplicates` and `correctability` remain expansion-based, so their runtime and
memory use can grow with the number of expanded repeat mechanisms.

This is a performance limitation, not a correctness one. emlint does not
promise constant runtime in the number of repeat rounds.

## API stability

The fifteen production check names, the command line, the exit codes and the
report formats are the intended v0.2 user contract; [Stability](stability.md)
lists exactly what is pinned. Internal classes, traversal strategy, caching and
experimental checks may change before v1.0.
