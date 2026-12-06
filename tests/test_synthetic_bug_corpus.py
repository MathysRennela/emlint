"""Typed synthetic defect corpus with explicit input adapters."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

import pytest
import stim

import emlint
from emlint.circuits import CIRCUIT_CHECKS
from emlint.report import PropertyResult


@dataclass(frozen=True)
class SyntheticBugCase:
    """One minimal defect and the registered checks expected to catch it."""

    input_kind: str
    bug_name: str
    input_text: str
    expected_checks: tuple[str, ...]
    # Run context the check needs to emit a verdict (mechanism_time_span
    # requires a declared round axis).
    context: dict[str, object] | None = None


class CorpusAdapter(Protocol):
    """Test-only adapter for one synthetic corpus input type."""

    def registered_check_names(self) -> set[str]: ...

    def run_checks(
        self, input_text: str, context: dict[str, object] | None = None
    ) -> dict[str, PropertyResult]: ...


class _DemCorpusAdapter:
    def registered_check_names(self) -> set[str]:
        return set(emlint.ALL_CHECKS)

    def run_checks(
        self, input_text: str, context: dict[str, object] | None = None
    ) -> dict[str, PropertyResult]:
        report = emlint.check(input_text, checks=emlint.ALL_CHECKS, context=context)
        return {result.name: result for result in report.results}


# Circuit checks whose defects only a Deltakit-Stim circuit can express
# (leakage instructions); the plain Stim adapter cannot parse their inputs.
_DELTAKIT_CIRCUIT_CHECKS = frozenset(
    name
    for name, check in CIRCUIT_CHECKS.items()
    if check.__module__ == "emlint.circuits.leakage"
)


class _CircuitCorpusAdapter:
    def registered_check_names(self) -> set[str]:
        return set(CIRCUIT_CHECKS) - _DELTAKIT_CIRCUIT_CHECKS

    def run_checks(
        self, input_text: str, context: dict[str, object] | None = None
    ) -> dict[str, PropertyResult]:
        import inspect

        circuit = stim.Circuit(input_text)
        ctx = context or {}
        results: dict[str, PropertyResult] = {}
        for name, check in CIRCUIT_CHECKS.items():
            params = inspect.signature(check).parameters
            kwargs = {k: v for k, v in ctx.items() if k in params}
            results[name] = check(circuit, **kwargs)
        return results


class _DeltakitCircuitCorpusAdapter:
    """Deltakit-Stim circuit text; skips the test without ``deltakit_stim``."""

    def registered_check_names(self) -> set[str]:
        return set(_DELTAKIT_CIRCUIT_CHECKS)

    def run_checks(
        self, input_text: str, context: dict[str, object] | None = None
    ) -> dict[str, PropertyResult]:
        deltakit_stim = pytest.importorskip("deltakit_stim")
        circuit = deltakit_stim.Circuit(input_text)
        return {
            name: CIRCUIT_CHECKS[name](circuit, **(context or {}))
            for name in sorted(_DELTAKIT_CIRCUIT_CHECKS)
        }


CORPUS_ADAPTERS: dict[str, CorpusAdapter] = {
    "dem": _DemCorpusAdapter(),
    "circuit": _CircuitCorpusAdapter(),
    "deltakit_circuit": _DeltakitCircuitCorpusAdapter(),
}


def _dem_bug(
    bug_name: str,
    input_text: str,
    expected_check: str,
    context: dict[str, object] | None = None,
) -> SyntheticBugCase:
    return SyntheticBugCase("dem", bug_name, input_text, (expected_check,), context)


_DEM_BUGS = [
    _dem_bug("empty syndrome logical error", "error(0.1) L0", "detectability"),
    _dem_bug(
        "zero-probability mechanism",
        "error(0) D0\ndetector D0",
        "probability_bounds",
    ),
    _dem_bug(
        "uncovered observable",
        "error(0.1) D0 L1\ndetector D0",
        "observable_coverage",
    ),
    _dem_bug(
        "dead detector",
        "error(0.1) D0 L0\ndetector D0\ndetector D1",
        "sensitivity",
    ),
    _dem_bug(
        "duplicate mechanism",
        "error(0.1) D0 L0\nerror(0.2) D0 L0\ndetector D0",
        "duplicates",
    ),
    # The warning-severity finding of duplicates: a target written twice in
    # one instruction.
    _dem_bug(
        "repeated target in one instruction",
        "error(0.1) D0 D0 D1 L0\nerror(0.1) D1\ndetector D0",
        "duplicates",
    ),
    # The p = 1 warning sub-finding of probability_bounds.
    _dem_bug(
        "deterministic mechanism",
        "error(1) D0 L0\nerror(0.1) D0\ndetector D0",
        "probability_bounds",
    ),
    _dem_bug(
        "conflicting observable syndrome",
        "error(0.1) D0 L0\nerror(0.1) D0 L1\ndetector D0",
        "correctability",
    ),
    _dem_bug("null mechanism", "error(0.1)", "null_mechanism"),
    _dem_bug(
        "high probability mechanism",
        "error(0.4) D0\ndetector D0",
        "high_probability_mechanisms",
    ),
    _dem_bug(
        "disconnected decoding graph",
        "error(0.1) D0\ndetector D0\ndetector D1",
        "connectivity",
    ),
    _dem_bug(
        "undecomposed hyperedge",
        "error(0.1) D0 D1 D2\ndetector D0\ndetector D1\ndetector D2",
        "mechanism_arity",
    ),
    _dem_bug(
        "imbalanced observable distances",
        "error(0.1) D0 L0\n"
        "error(0.1) D0\n"
        "error(0.1) D0 D1\n"
        "error(0.1) D1 L1\n"
        "error(0.1) D1 D2\n"
        "error(0.1) D2\n"
        "detector D0\n"
        "detector D1\n"
        "detector D2",
        "boundary_symmetry",
    ),
    _dem_bug(
        "dependent observables",
        "error(0.1) D0 L0 L1\ndetector D0",
        "observable_independence",
    ),
    # detector_redundancy is gated on a declared family expectation
    # (split from linear_independence): a duplicated detector row is one redundant
    # bit against a declared expectation of none.
    _dem_bug(
        "surplus detector redundancy",
        "error(0.1) D0 D1 L0\nerror(0.1) D0 D1\ndetector D0\ndetector D1",
        "detector_redundancy",
        {"expected_redundancy": 0},
    ),
    # The former gauge_detectors is the coin_flip finding.
    _dem_bug(
        "gauge detector event",
        "error(0.5) D0\ndetector D0",
        "high_probability_mechanisms",
    ),
    _dem_bug(
        "local hook error",
        "error(0.1) D0 D1\ndetector(0,0,0) D0\ndetector(1,0,2) D1",
        "mechanism_time_span",
        {"round_axis": -1},
    ),
    _dem_bug(
        "long bulk temporal span",
        "error(0.1) D1 D2\ndetector(0,0,0) D0\n"
        "detector(0,0,1) D1\ndetector(0,0,3) D2\n"
        "detector(0,0,4) D3",
        "mechanism_time_span",
        {"round_axis": -1},
    ),
    # aggregate_noise_load is the load finding of high_probability_mechanisms
    # now; at its old default max_load = 0.5 the
    # p > 0.5 mechanism that overloads D0 is the high finding's catch.
    _dem_bug(
        "overloaded detector aggregate noise load",
        "error(0.6) D0\ndetector D0",
        "high_probability_mechanisms",
    ),
    # distance: a weight-2 logical below
    # a declared code distance of 3.
    _dem_bug(
        "logical error below the declared distance",
        "error(0.1) D0 L0\nerror(0.1) D0\ndetector D0",
        "distance",
        {"expected_distance": 3},
    ),
    # Seeded defect: two populated
    # decoding-graph islands with no boundary edge.
    _dem_bug(
        "two populated decoding-graph islands",
        "error(0.1) D0 D1 L0\nerror(0.1) D1 D2\nerror(0.1) D2 D0\n"
        "error(0.1) D3 D4 L0\nerror(0.1) D4 D5\nerror(0.1) D5 D3",
        "connectivity",
    ),
]

# Seeded defects, with the exact set of registered checks that catch each at
# default parameters, to measure whether a check's catch is unique.
_VALUE_MUTANTS = [
    (
        "two populated decoding-graph islands",
        "error(0.1) D0 D1 L0\nerror(0.1) D1 D2\nerror(0.1) D2 D0\n"
        "error(0.1) D3 D4 L0\nerror(0.1) D4 D5\nerror(0.1) D5 D3",
        {"connectivity"},
    ),
    (
        "many small mechanisms adding up on one detector",
        "\n".join(
            [f"error(0.03) D0 D{i}" for i in range(1, 31)]
            + [f"error(0.01) D{i} L0" for i in range(1, 31)]
        ),
        set(),
    ),
]

_CIRCUIT_BUGS = [
    SyntheticBugCase(
        "circuit",
        "unresolvable detector record target",
        "M 0\nDETECTOR rec[-2]",
        ("record_lookback",),
    ),
    SyntheticBugCase(
        "circuit",
        "unresolvable observable record target",
        "M 0\nDETECTOR rec[-1]\nOBSERVABLE_INCLUDE(0) rec[-2]",
        ("record_lookback",),
    ),
    SyntheticBugCase(
        "circuit",
        "nondeterministic detector parity",
        "H 0\nM 0\nH 0\nM 0\nDETECTOR rec[-1] rec[-2]",
        ("noiseless_detector_determinism",),
    ),
    SyntheticBugCase(
        "circuit",
        "single-record nondeterministic detector",
        "H 0\nM 0\nDETECTOR rec[-1]",
        ("noiseless_detector_determinism",),
    ),
    SyntheticBugCase(
        "circuit",
        "single-record nondeterministic observable",
        "H 0\nM 0\nOBSERVABLE_INCLUDE(0) rec[-1]",
        ("noiseless_detector_determinism",),
    ),
    SyntheticBugCase(
        "circuit",
        "redundant weight-four hook schedule",
        "R 4\n"
        "CX 0 4\nTICK\nCX 1 4\nTICK\nCX 2 4\nTICK\nCX 3 4\nTICK\n"
        "CX 0 4\nTICK\nCX 1 4\nTICK\nCX 0 4\nTICK\nCX 2 4\nTICK\nM 4",
        ("irreducible_hook_excess",),
    ),
    SyntheticBugCase(
        "circuit",
        "asymmetric two-qubit gate noise",
        "R 0 1\nTICK\nCX 0 1\nDEPOLARIZE1(0.01) 0\nTICK\nM 0 1",
        ("two_qubit_noise_operand_symmetry",),
    ),
    SyntheticBugCase(
        "circuit",
        "unused deterministic measurement",
        "R 0\nTICK\nM 0",
        ("measurement_coverage",),
    ),
    SyntheticBugCase(
        "circuit",
        "repeat seam double occupation",
        "REPEAT 2 {\n  M 0\n  TICK\n  R 0\n}",
        ("repeat_boundary_tick_consistency",),
    ),
    SyntheticBugCase(
        "circuit",
        "missing expected two-qubit noise channel",
        "R 0 1\nTICK\nCX 0 1\nTICK\nM 0 1",
        ("noise_model_intent",),
        context={
            "expected_noise": {
                "2q": [("DEPOLARIZE2", 0.01)],
                "1q": None,
                "meas": None,
                "reset": None,
                "idle": None,
            }
        },
    ),
    SyntheticBugCase(
        "circuit",
        "excess hook fault propagation weight",
        "RX 4\nR 0 1 2 3\nTICK\nCX 4 0\nTICK\nCX 4 1\nTICK\n"
        "X_ERROR(0.01) 4\nCX 4 2\nTICK\nCX 4 3\nTICK\nMX 4",
        ("fault_propagation_weight",),
        context={"gadget_contract": {"data_qubits": [0, 1, 2, 3], "max_weight": 1}},
    ),
    SyntheticBugCase(
        "circuit",
        "transversal CNOT with control and target swapped",
        "CX 1 0",
        ("logical_action",),
        context={"declared_action": {"X0": "X0*X1", "Z1": "Z0*Z1"}},
    ),
]

_DELTAKIT_CIRCUIT_BUGS = [
    SyntheticBugCase(
        "deltakit_circuit",
        "leaked qubit observed without relaxation",
        "R 0 1\nLEAKAGE(0.1) 0\nCZ 0 1\nHERALD_LEAKAGE_EVENT 0\nM 0 1\n"
        "DETECTOR(0, 0) rec[-2]\nDETECTOR(1, 0) rec[-1]\nDETECTOR rec[-3]",
        ("leakage_relaxation_coverage",),
    ),
    SyntheticBugCase(
        "deltakit_circuit",
        "herald record read by no detector",
        "R 0 1\nLEAKAGE(0.1) 0\nCZ 0 1\nRELAX(0.2) 0\nHERALD_LEAKAGE_EVENT 0\n"
        "M 0 1\nDETECTOR(0, 0) rec[-2]\nDETECTOR(1, 0) rec[-1]",
        ("unheralded_leakage",),
    ),
]

_SYNTHETIC_BUGS = (*_DEM_BUGS, *_CIRCUIT_BUGS, *_DELTAKIT_CIRCUIT_BUGS)


@pytest.mark.parametrize("case", _SYNTHETIC_BUGS, ids=lambda case: case.bug_name)
def test_synthetic_bug_corpus_kills_mutation(case: SyntheticBugCase) -> None:
    """Each input adapter runs its registered checks on a minimal defect."""
    adapter = CORPUS_ADAPTERS[case.input_kind]
    results = adapter.run_checks(case.input_text, case.context)

    for expected_check in case.expected_checks:
        assert expected_check in results, (
            f"adapter {case.input_kind!r} omitted registered check "
            f"{expected_check!r}"
        )
        result = results[expected_check]
        assert not result.passed, (
            f"Synthetic mutation {case.bug_name!r} was not caught by "
            f"{expected_check!r}"
        )
        assert result.status == "verdict"
        assert result.counter_example is not None
        assert result.counter_example_data is not None


_PROVENANCE = {
    # bug name -> (check, finding-specific data key, severity): the catch must
    # come from the named finding, not from another one of the same check.
    "gauge detector event": (
        "high_probability_mechanisms",
        "coin_flip_mechanisms",
        "warning",
    ),
    "repeated target in one instruction": ("duplicates", "mechanism_count", "warning"),
    "deterministic mechanism": (
        "probability_bounds",
        "deterministic_mechanisms",
        "warning",
    ),
}


@pytest.mark.parametrize("bug_name", sorted(_PROVENANCE))
def test_synthetic_bug_is_caught_by_its_own_finding(bug_name: str) -> None:
    """The catch comes from the intended finding (for example the
    coin_flip finding for the former gauge_detectors), at its severity."""
    (case,) = [c for c in _SYNTHETIC_BUGS if c.bug_name == bug_name]
    check, key, severity = _PROVENANCE[bug_name]
    result = CORPUS_ADAPTERS[case.input_kind].run_checks(case.input_text, case.context)[
        check
    ]
    assert not result.passed and result.status == "verdict"
    assert result.severity == severity
    assert result.counter_example_data is not None
    assert result.counter_example_data.get(key)


@pytest.mark.parametrize(
    "name, text, catchers", _VALUE_MUTANTS, ids=[m[0] for m in _VALUE_MUTANTS]
)
def test_value_mutant_catch_set(name: str, text: str, catchers: set[str]) -> None:
    report = emlint.check(text, checks=emlint.ALL_CHECKS)
    caught = {r.name for r in report.results if r.status == "verdict" and not r.passed}
    assert caught == catchers, name


def test_small_mechanisms_need_a_declared_noise_load_bound() -> None:
    # The XOR fold of probabilities below 0.5 stays below 0.5, so at the
    # default max_load=0.5 aggregate_noise_load cannot see this defect; with a
    # declared bound it is the only catcher.
    from emlint.checks import check_aggregate_noise_load
    from emlint.frontends import from_stim_dem

    text = _VALUE_MUTANTS[1][1]
    model = from_stim_dem(stim.DetectorErrorModel(text))
    assert check_aggregate_noise_load(model).passed
    result = check_aggregate_noise_load(model, max_load=0.3)
    assert not result.passed
    assert result.counter_example is not None and "D0" in result.counter_example
    # The merged check catches it once max_load is declared,
    # naming the overloaded detector; without it the load finding is off.
    from emlint.checks import check_high_probability_mechanisms

    assert check_high_probability_mechanisms(model).passed
    merged = check_high_probability_mechanisms(model, max_load=0.3)
    assert not merged.passed and merged.status == "verdict"
    assert merged.counter_example is not None and "D0" in merged.counter_example
    assert merged.counter_example_data["overloaded"][0][0] == 0


def test_every_registered_check_has_a_synthetic_bug() -> None:
    """Every explicitly registered adapter check has a matching defect case."""
    for input_kind, adapter in CORPUS_ADAPTERS.items():
        covered = {
            check_name
            for case in _SYNTHETIC_BUGS
            if case.input_kind == input_kind
            for check_name in case.expected_checks
        }
        missing = adapter.registered_check_names() - covered
        unexpected = covered - adapter.registered_check_names()
        assert not missing, (
            f"no {input_kind} synthetic bug for registered checks: "
            f"{sorted(missing)}"
        )
        assert not unexpected, (
            f"{input_kind} corpus expects unregistered checks: " f"{sorted(unexpected)}"
        )
