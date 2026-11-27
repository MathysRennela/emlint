"""Typed synthetic defect corpus with explicit input adapters."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

import pytest
import stim

import emlint
from emlint.circuits import EXPERIMENTAL_CIRCUIT_CHECKS
from emlint.report import PropertyResult


@dataclass(frozen=True)
class SyntheticBugCase:
    """One minimal defect and the registered checks expected to catch it."""

    input_kind: str
    bug_name: str
    input_text: str
    expected_checks: tuple[str, ...]


class CorpusAdapter(Protocol):
    """Test-only adapter for one synthetic corpus input type."""

    def registered_check_names(self) -> set[str]: ...

    def run_checks(self, input_text: str) -> dict[str, PropertyResult]: ...


class _DemCorpusAdapter:
    def registered_check_names(self) -> set[str]:
        return set(emlint.ALL_CHECKS)

    def run_checks(self, input_text: str) -> dict[str, PropertyResult]:
        report = emlint.check(input_text, checks=emlint.ALL_CHECKS)
        return {result.name: result for result in report.results}


class _CircuitCorpusAdapter:
    def registered_check_names(self) -> set[str]:
        return set(EXPERIMENTAL_CIRCUIT_CHECKS)

    def run_checks(self, input_text: str) -> dict[str, PropertyResult]:
        circuit = stim.Circuit(input_text)
        return {
            name: check(circuit) for name, check in EXPERIMENTAL_CIRCUIT_CHECKS.items()
        }


CORPUS_ADAPTERS: dict[str, CorpusAdapter] = {
    "dem": _DemCorpusAdapter(),
    "circuit": _CircuitCorpusAdapter(),
}


def _dem_bug(bug_name: str, input_text: str, expected_check: str) -> SyntheticBugCase:
    return SyntheticBugCase("dem", bug_name, input_text, (expected_check,))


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
        "linear_independence",
    ),
    _dem_bug("gauge detector event", "error(0.5) D0\ndetector D0", "gauge_detectors"),
    _dem_bug(
        "local hook error",
        "error(0.1) D0 D1\ndetector(0,0,0) D0\ndetector(1,0,2) D1",
        "hook_errors",
    ),
    _dem_bug(
        "long bulk temporal span",
        "error(0.1) D1 D2\ndetector(0,0,0) D0\n"
        "detector(0,0,1) D1\ndetector(0,0,3) D2\n"
        "detector(0,0,4) D3",
        "temporal_span",
    ),
    _dem_bug(
        "overloaded detector aggregate noise load",
        "error(0.6) D0\ndetector D0",
        "aggregate_noise_load",
    ),
]

_CIRCUIT_BUGS = [
    SyntheticBugCase(
        "circuit",
        "unresolvable detector record target",
        "M 0\nDETECTOR rec[-2]",
        ("rec_target_validity", "detector_record_validity"),
    ),
    SyntheticBugCase(
        "circuit",
        "unresolvable observable record target",
        "M 0\nDETECTOR rec[-1]\nOBSERVABLE_INCLUDE(0) rec[-2]",
        ("rec_target_validity", "observable_record_validity"),
    ),
    SyntheticBugCase(
        "circuit",
        "nondeterministic detector parity",
        "H 0\nM 0\nH 0\nM 0\nDETECTOR rec[-1] rec[-2]",
        ("noiseless_detector_determinism", "nondeterministic_detector"),
    ),
    SyntheticBugCase(
        "circuit",
        "single-record nondeterministic detector",
        "H 0\nM 0\nDETECTOR rec[-1]",
        ("noiseless_detector_determinism", "nondeterministic_detector"),
    ),
    SyntheticBugCase(
        "circuit",
        "single-record nondeterministic observable",
        "H 0\nM 0\nOBSERVABLE_INCLUDE(0) rec[-1]",
        ("noiseless_detector_determinism", "nondeterministic_detector"),
    ),
    SyntheticBugCase(
        "circuit",
        "redundant weight-four hook schedule",
        "R 4\n"
        "CX 0 4\nTICK\nCX 1 4\nTICK\nCX 2 4\nTICK\nCX 3 4\nTICK\n"
        "CX 0 4\nTICK\nCX 1 4\nTICK\nCX 0 4\nTICK\nCX 2 4\nTICK\nM 4",
        ("irreducible_hook_excess",),
    ),
]

_SYNTHETIC_BUGS = (*_DEM_BUGS, *_CIRCUIT_BUGS)


@pytest.mark.parametrize("case", _SYNTHETIC_BUGS, ids=lambda case: case.bug_name)
def test_synthetic_bug_corpus_kills_mutation(case: SyntheticBugCase) -> None:
    """Each input adapter runs its registered checks on a minimal defect."""
    adapter = CORPUS_ADAPTERS[case.input_kind]
    results = adapter.run_checks(case.input_text)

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
