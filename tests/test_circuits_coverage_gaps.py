"""Behaviour tests for circuit-layer paths the rest of the suite did not reach.

Covers ``emlint/circuits/leakage.py``, ``faults.py``, ``determinism.py`` and
``frontend.py``. Each test asserts an observable result (verdict, status,
message or counter-example fragment, or a raised exception). Tests that need
the optional ``deltakit_stim`` package skip without it.
"""

from __future__ import annotations

import sys

import pytest
import stim

from emlint.circuits import (
    check_fault_propagation_weight,
    check_irreducible_hook_excess,
    check_leakage_relaxation_coverage,
    check_noiseless_detector_determinism,
    check_unheralded_leakage,
    from_circuit,
)
from emlint.circuits import leakage as leakage_module
from emlint.circuits.determinism import (
    _complete_stim_diagnosis,
    _parse_stim_nondeterminism,
)
from emlint.circuits.faults import (
    AtomicFault,
    _propagate_faults,
    enumerate_atomic_faults,
)


@pytest.fixture
def dk():
    return pytest.importorskip("deltakit_stim")


@pytest.fixture
def without_deltakit(monkeypatch):
    """Make ``import deltakit_stim`` raise ImportError for the test's duration."""
    monkeypatch.setitem(sys.modules, "deltakit_stim", None)


# ---------------------------------------------------------------------------
# frontend.py
# ---------------------------------------------------------------------------


def test_frontend_leakage_text_without_deltakit_names_the_missing_package(
    without_deltakit,
):
    with pytest.raises(ValueError, match="needs the optional deltakit_stim package"):
        from_circuit("R 0\nLEAKAGE(0.1) 0\nM 0\n")


def test_frontend_plain_syntax_error_without_deltakit_reraises_stim_error(
    without_deltakit,
):
    with pytest.raises(ValueError) as info:
        from_circuit("R 0\nNOT_A_GATE 0\n")
    assert "NOT_A_GATE" in str(info.value)
    assert "deltakit_stim" not in str(info.value)


def test_frontend_rejects_non_circuit_object():
    with pytest.raises(TypeError, match="expected a stim.Circuit"):
        from_circuit(42)


# ---------------------------------------------------------------------------
# determinism.py
# ---------------------------------------------------------------------------


def test_determinism_more_collapsed_detectors_than_max_shown_counts_the_rest():
    circuit = stim.Circuit(
        "H 0 1\nM 0 1\nDETECTOR rec[-1]\nDETECTOR rec[-2]\n"
        "DETECTOR rec[-1] rec[-2]\n"
    )
    r = check_noiseless_detector_determinism(circuit, max_shown=1)
    assert not r.passed and r.status == "verdict" and r.severity == "error"
    assert r.counter_example.startswith("D1 is non-deterministic")
    assert "(and 1 more)" in r.counter_example
    assert [d["label"] for d in r.counter_example_data["nondeterministic"]] == [
        "D1",
        "D2",
    ]


def test_determinism_stim_error_other_than_nondeterminism_is_inconclusive():
    # An anti-Hermitian MPP product makes Stim fail for a reason that is not
    # non-determinism: the check must not pass or claim a collapse.
    r = check_noiseless_detector_determinism("MPP X0*Y0\nDETECTOR rec[-1]\n")
    assert not r.passed
    assert r.status == "inconclusive"
    assert r.counter_example_data["reason"] == "unsupported_or_unbuildable"
    assert "anti-Hermitian" in r.counter_example_data["stim_error"]
    assert r.counter_example.startswith("Stim analysis failed:")


def test_parse_nondeterminism_reads_names_up_to_end_of_text():
    text = (
        "The circuit contains non-deterministic detectors.\n"
        "The collapse anti-commuted with these detectors/observables:\n"
        "    D3 [coords (1, 2)]\n"
        "    L0"
    )
    named, diagnosis = _parse_stim_nondeterminism(text)
    assert [(n["label"], n["kind"], n["coords"]) for n in named] == [
        ("D3", "detector", "1, 2"),
        ("L0", "observable", None),
    ]
    # No "This was discovered while" line: the diagnosis is the first line.
    assert diagnosis == "The circuit contains non-deterministic detectors."


def test_complete_diagnosis_leaves_a_finished_sentence_unchanged():
    assert _complete_stim_diagnosis("Bad thing.", "Bad thing.") == "Bad thing."


def test_complete_diagnosis_drops_dangling_on_when_nothing_follows():
    text = "Header\nThis was discovered while analyzing a reset on:\n"
    diagnosis = "Header This was discovered while analyzing a reset on:"
    assert _complete_stim_diagnosis(diagnosis, text) == (
        "Header This was discovered while analyzing a reset"
    )


# ---------------------------------------------------------------------------
# faults.py: check_irreducible_hook_excess
# ---------------------------------------------------------------------------

_EXCESS_CYCLE = "CX 0 {a} 1 {a} 2 {a} 3 {a} 0 {a} 1 {a} 0 {a} 2 {a}\n"
_ENCODER = "CX {a} 0 1 {a} {a} 2 3 {a}\nCX 3 {a} {a} 2 1 {a} {a} 0\n"


def test_hook_excess_truncates_findings_beyond_max_shown():
    circuit = stim.Circuit(
        "R 0 1 2 3 10 11\n"
        + _EXCESS_CYCLE.format(a=10)
        + _EXCESS_CYCLE.format(a=11)
        + "M 0 1 2 3 10 11\n"
    )
    r = check_irreducible_hook_excess(circuit, max_shown=1)
    assert not r.passed and r.severity == "warning"
    assert r.counter_example_data["total_excess"] == 2
    assert len(r.counter_example_data["excess_cycles"]) == 1
    assert r.counter_example.startswith("q10 ")
    assert "; ... (+1 more)" in r.counter_example


def test_hook_excess_mixed_axis_note_truncates_beyond_max_shown():
    circuit = stim.Circuit(
        "R 0 1 2 3 4 5\n"
        + _ENCODER.format(a=4)
        + _ENCODER.format(a=5)
        + "M 0 1 2 3 4 5\n"
    )
    r = check_irreducible_hook_excess(circuit, max_shown=1)
    assert r.passed and r.status == "verdict"
    assert r.hint is not None
    assert "2 weight->=4 cycle(s) were not analyzed (q4, ... (+1 more))" in r.hint


# ---------------------------------------------------------------------------
# faults.py: check_fault_propagation_weight / enumerate_atomic_faults
# ---------------------------------------------------------------------------

_CONTRACT = {"data_qubits": [0, 1], "max_weight": 1}
# An X fault on q2 before this fan-out is copied onto both data qubits.
_FANOUT = "R 0 1 2\n{noise}\nCX 2 0 2 1\n"


@pytest.mark.parametrize(
    ("noise", "gate"),
    [
        ("PAULI_CHANNEL_1(0.1, 0, 0) 2", "PAULI_CHANNEL_1"),
        (
            "PAULI_CHANNEL_2(0, 0, 0, 0.1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0) 2 0",
            "PAULI_CHANNEL_2",
        ),
        ("E(0.1) X2", "E"),
    ],
)
def test_fault_weight_enumerates_noise_channel_terms(noise, gate):
    r = check_fault_propagation_weight(
        _FANOUT.format(noise=noise), gadget_contract=_CONTRACT
    )
    assert not r.passed and r.status == "verdict"
    assert r.counter_example == (
        f"X2 at instruction #1 ({gate}, after 0 TICKs) -> undetected residual "
        "X0*X1 of weight 2 > 1"
    )


def test_fault_weight_pauli_channel_skips_zero_probability_terms():
    # Only the X term of PAULI_CHANNEL_1(0.1, 0, 0) is a fault: one atomic fault.
    enum = enumerate_atomic_faults(stim.Circuit("PAULI_CHANNEL_1(0.1, 0, 0) 0"))
    assert enum.exhausted
    assert [e.fault.pauli for e in enum.effects] == [((0, "X"),)]


def test_fault_weight_else_correlated_error_is_its_own_fault():
    r = check_fault_propagation_weight(
        _FANOUT.format(
            noise="CORRELATED_ERROR(0.1) X2 Z0\nELSE_CORRELATED_ERROR(0.1) X2"
        ),
        gadget_contract=_CONTRACT,
    )
    assert not r.passed
    locations = [f["location"] for f in r.counter_example_data["faults"]]
    assert locations == [
        "X2*Z0 at instruction #1 (E, after 0 TICKs)",
        "X2 at instruction #2 (ELSE_CORRELATED_ERROR, after 0 TICKs)",
    ]


def test_fault_weight_identity_error_and_noiseless_measurement_add_no_faults():
    r = check_fault_propagation_weight(
        "R 0 1 2\nX_ERROR(0.1) 0\nI_ERROR(0.2) 2\nM(0) 2\nCX 2 0 2 1\n",
        gadget_contract=_CONTRACT,
    )
    assert r.passed and r.status == "verdict"
    assert r.message.startswith("All 1 atomic fault(s)")


@pytest.mark.parametrize(
    ("noise", "unsupported"),
    [
        ("HERALDED_ERASE(0.1) 2", "HERALDED_ERASE at instruction #2"),
        ("MPP(0.1) Z0*Z1", "MPP(0.1) at instruction #2"),
    ],
)
def test_fault_weight_unenumerated_noise_is_inconclusive_not_pass(noise, unsupported):
    r = check_fault_propagation_weight(
        "R 0 1 2\nX_ERROR(0.1) 0\n" + noise + "\nCX 2 0 2 1\n",
        gadget_contract=_CONTRACT,
    )
    assert not r.passed
    assert r.status == "inconclusive"
    assert r.counter_example_data == {"unsupported": [unsupported]}


def test_fault_weight_heralded_channel_keeps_later_records_aligned():
    # HERALDED_ERASE writes a herald record; the propagation must account for
    # it so the X fault on q0 still flips the detector on q0's measurement.
    enum = enumerate_atomic_faults(
        stim.Circuit(
            "R 0 1\nX_ERROR(0.1) 0\nHERALDED_ERASE(0.1) 1\nM 0 1\n"
            "DETECTOR rec[-2]\nDETECTOR rec[-1]\n"
        )
    )
    assert enum.unsupported == ("HERALDED_ERASE at instruction #2",)
    assert [sorted(e.detectors) for e in enum.effects] == [[0]]


def test_fault_weight_missing_max_weight_is_skipped():
    r = check_fault_propagation_weight(
        _FANOUT.format(noise="X_ERROR(0.1) 2"), gadget_contract={"data_qubits": [0]}
    )
    assert r.status == "skipped" and not r.passed
    assert "needs data_qubits and integer max_weight" in r.message


@pytest.mark.parametrize(
    ("contract", "fragment"),
    [
        (
            {"data_qubits": [0, 0], "max_weight": 1},
            "data_qubits must be unique non-negative integers",
        ),
        ({**_CONTRACT, "pauli": "Y"}, "pauli must be any/X/Z, got Y"),
        ({**_CONTRACT, "stabilizers": [3]}, "stabilizers must be Pauli strings"),
    ],
)
def test_fault_weight_invalid_contract_field_is_skipped(contract, fragment):
    r = check_fault_propagation_weight(
        _FANOUT.format(noise="X_ERROR(0.1) 2"), gadget_contract=contract
    )
    assert r.status == "skipped" and not r.passed
    assert fragment in r.message


def test_fault_weight_stabilizers_none_means_no_reduction():
    r = check_fault_propagation_weight(
        _FANOUT.format(noise="X_ERROR(0.1) 2"),
        gadget_contract={**_CONTRACT, "stabilizers": None},
    )
    assert not r.passed and r.status == "verdict"
    assert "modulo the group of 0 stabilizer generator(s)" in r.message


def test_fault_weight_more_faults_than_max_faults_is_inconclusive():
    r = check_fault_propagation_weight(
        _FANOUT.format(noise="X_ERROR(0.1) 0 1 2"),
        gadget_contract=_CONTRACT,
        max_faults=2,
    )
    assert not r.passed and r.status == "inconclusive"
    assert "more than max_faults=2 atomic faults" in r.message


def test_fault_weight_over_budget_returns_before_any_propagation(monkeypatch):
    """Over max_faults, the faults are counted, not propagated: no simulator runs."""
    import emlint.circuits.faults as faults_module

    def no_propagation(*args, **kwargs):
        raise AssertionError("faults were propagated despite the budget")

    monkeypatch.setattr(faults_module, "_propagate_faults", no_propagation)
    circuit = stim.Circuit.generated(
        "repetition_code:memory",
        distance=5,
        rounds=5,
        after_clifford_depolarization=0.01,
        before_measure_flip_probability=0.01,
    )
    r = check_fault_propagation_weight(
        circuit,
        gadget_contract={"data_qubits": [0, 2, 4, 6, 8], "max_weight": 1},
        max_faults=10,
    )
    assert not r.passed and r.status == "inconclusive"
    assert "more than max_faults=10 atomic faults" in r.message


def test_fault_weight_output_tick_zero_reads_frame_before_any_gate():
    circuit = "R 0 1 2\nX_ERROR(0.1) 2\nTICK\nCX 2 0 2 1\n"
    at_start = check_fault_propagation_weight(
        circuit, gadget_contract={**_CONTRACT, "output_tick": 0}
    )
    at_end = check_fault_propagation_weight(circuit, gadget_contract=_CONTRACT)
    # At TICK 0 the frame is read before X_ERROR fires: no residual yet.
    assert at_start.passed and at_start.status == "verdict"
    assert not at_end.passed


def test_fault_weight_output_tick_counts_ticks_inside_repeat():
    circuit = "R 0 1 2\nREPEAT 2 {\nTICK\n}\nX_ERROR(0.1) 2\nCX 2 0 2 1\nTICK\n"
    ok = check_fault_propagation_weight(
        circuit, gadget_contract={**_CONTRACT, "output_tick": 3}
    )
    too_far = check_fault_propagation_weight(
        circuit, gadget_contract={**_CONTRACT, "output_tick": 4}
    )
    assert ok.status == "verdict" and not ok.passed
    assert "after 2 TICKs" in ok.counter_example
    assert too_far.status == "skipped"
    assert too_far.counter_example_data == {"output_tick": 4, "available_ticks": 3}


def test_fault_weight_data_qubit_absent_from_circuit_carries_no_weight():
    r = check_fault_propagation_weight(
        _FANOUT.format(noise="X_ERROR(0.1) 2"),
        gadget_contract={"data_qubits": [0, 1, 7], "max_weight": 1},
    )
    assert not r.passed and r.status == "verdict"
    assert r.counter_example_data["faults"][0]["residual"] == [[0, "X"], [1, "X"]]


def test_record_flip_alone_in_a_batch_flips_only_its_own_record():
    # A batch holding the flip of the middle record only (as at a chunk
    # boundary) must split the measurement and flip just that record.
    circuit = stim.Circuit(
        "R 0 1 2\nM(0.1) 0 1 2\nDETECTOR rec[-3]\nDETECTOR rec[-2]\nDETECTOR rec[-1]\n"
    )
    insts = [i for i in circuit.flattened() if isinstance(i, stim.CircuitInstruction)]
    fault = AtomicFault(1, 0, "M", (1,), ((1, "FLIP"),), 0.1, 1)
    (effect,) = _propagate_faults(circuit, insts, [fault], (), None)
    assert effect.detectors == frozenset({1})
    assert effect.observables == frozenset()


# ---------------------------------------------------------------------------
# leakage.py: input coercion and limits
# ---------------------------------------------------------------------------


def test_leakage_text_without_deltakit_is_skipped_as_unparsable(without_deltakit):
    r = check_unheralded_leakage("R 0\nLEAKAGE(0.1) 0\nM 0\nDETECTOR rec[-1]\n")
    assert not r.passed and r.status == "skipped"
    assert r.counter_example == "unsupported or unparsable input: str"


def test_leakage_plain_stim_text_without_deltakit_has_no_leakage_source(
    without_deltakit,
):
    r = check_leakage_relaxation_coverage("R 0\nM 0\n")
    assert r.status == "skipped"
    assert "no leakage source" in r.message


def _fake_circuit(module_name: str):
    cls = type("Circuit", (), {"detector_error_model": lambda self: None})
    cls.__module__ = module_name
    return cls()


def test_leakage_circuit_from_unimportable_module_is_skipped():
    r = check_unheralded_leakage(_fake_circuit("emlint_no_such_module_xyz"))
    assert r.status == "skipped"
    assert r.counter_example_data == {"input_type": "Circuit"}


def test_leakage_circuit_from_module_without_gate_data_is_skipped():
    r = check_leakage_relaxation_coverage(_fake_circuit("json"))
    assert r.status == "skipped"
    assert r.counter_example == "unsupported or unparsable input: Circuit"


def test_leakage_expansion_limit_is_inconclusive(dk, monkeypatch):
    monkeypatch.setattr(leakage_module, "_MAX_EXPANDED", 5)
    r = check_unheralded_leakage(
        dk.Circuit("R 0\nREPEAT 3 {\n  LEAKAGE(0.1) 0\n  M 0\n}\n")
    )
    assert not r.passed and r.status == "inconclusive"
    assert r.counter_example_data == {"max_expanded": 5}
    assert "more than 5 instructions" in r.message


# ---------------------------------------------------------------------------
# leakage.py: record accounting and observers
# ---------------------------------------------------------------------------

_HERALD_AFTER = (
    "R 0 1\n{prefix}\nLEAKAGE(0.1) 0\nHERALD_LEAKAGE_EVENT 0\nM 0\n"
    "DETECTOR rec[-2]\nDETECTOR rec[-1]\n"
)


@pytest.mark.parametrize("prefix", ["MPAD 0", "MPP Z0*Z1", "MZZ 0 1"])
def test_herald_record_index_counts_earlier_records(dk, prefix):
    # A miscount of MPAD / MPP / two-qubit measurement records would point
    # DETECTOR rec[-2] away from the herald and report it unheralded.
    r = check_unheralded_leakage(dk.Circuit(_HERALD_AFTER.format(prefix=prefix)))
    assert r.passed and r.status == "verdict"
    assert r.message == "All 1 consequential leakage sources are heralded (0 exempt)."


@pytest.mark.parametrize("observer", ["MPP Z0*Z1", "MZZ 0 1"])
def test_multi_qubit_measurement_observes_leaked_qubit(dk, observer):
    r = check_leakage_relaxation_coverage(
        dk.Circuit(f"R 0 1\nLEAKAGE(0.1) 0\n{observer}\n")
    )
    assert not r.passed and r.status == "verdict"
    assert r.counter_example_data["violations"][0]["next_observer"] == observer[:3]


def test_classically_controlled_gate_does_not_spread_leakage(dk):
    # CX rec[-1] 0 is a Pauli feedback on q0, not a two-qubit interaction:
    # leakage on q0 is never observed again, so it is exempt.
    r = check_leakage_relaxation_coverage(
        dk.Circuit("R 0 1\nLEAKAGE(0.1) 0\nM 1\nCX rec[-1] 0\n")
    )
    assert r.passed and r.status == "verdict"
    assert "(0 relax, 1 exempt at end of circuit)" in r.message


def test_heralded_erase_is_not_an_observer_of_leakage(dk):
    r = check_leakage_relaxation_coverage(
        dk.Circuit("R 0\nLEAKAGE(0.1) 0\nHERALDED_ERASE(0.1) 0\n")
    )
    assert r.passed
    assert "1 exempt" in r.message


# ---------------------------------------------------------------------------
# leakage.py: DEM-differential confirmation of heralded sources
# ---------------------------------------------------------------------------


def test_unbuildable_dem_without_structural_failure_is_inconclusive(dk):
    # Deltakit-Stim's DEM rejects HERALDED_ERASE without
    # approximate_disjoint_errors: the heralded source cannot be confirmed.
    r = check_unheralded_leakage(
        dk.Circuit(
            "R 0 1\nHERALDED_ERASE(0.1) 1\nLEAKAGE(0.1) 0\nHERALD_LEAKAGE_EVENT 0\n"
            "M 0\nDETECTOR rec[-2]\nDETECTOR rec[-1]\n"
        )
    )
    assert not r.passed and r.status == "inconclusive"
    assert r.counter_example == "DEM not buildable"
    assert "approximate_disjoint_errors" in r.counter_example_data["dem_error"]


def test_unconfirmed_earlier_source_moves_first_instruction_back(dk):
    # Source #1 is heralded only inside a mixed detector (DEM unchanged);
    # source #6 is unheralded. Both are reported, first at #1.
    r = check_unheralded_leakage(
        dk.Circuit(
            "R 0\nLEAKAGE(0.1) 0\nHERALD_LEAKAGE_EVENT 0\nM 0\n"
            "DETECTOR rec[-2] rec[-1]\nR 0\nLEAKAGE(0.1) 0\nM 0\nDETECTOR rec[-1]\n"
        )
    )
    assert not r.passed and r.status == "verdict"
    (row,) = r.counter_example_data["violations"]
    assert row["sources"] == 2
    assert row["first_instruction"] == 1
    assert row["herald_not_in_dem"] is True
    assert "lack a detector-referenced HERALD_LEAKAGE_EVENT or do not reach" in (
        r.message
    )
    assert "also has heralded source(s) where the DEM does not change" in (
        r.counter_example
    )


_PURE = "  R 0\n  LEAKAGE(0.1) 0\n  HERALD_LEAKAGE_EVENT 0\n  M 0\n"


def test_many_sources_confirmed_per_qubit_pass(dk):
    r = check_unheralded_leakage(
        dk.Circuit(
            f"REPEAT 257 {{\n{_PURE}  DETECTOR rec[-2]\n  DETECTOR rec[-1]\n}}\n"
        )
    )
    assert r.passed and r.status == "verdict"
    assert r.message.startswith("All 257 consequential leakage sources")


def test_many_sources_in_mixed_detector_fail_per_qubit_confirmation(dk):
    r = check_unheralded_leakage(
        dk.Circuit(f"REPEAT 257 {{\n{_PURE}  DETECTOR rec[-2] rec[-1]\n}}\n")
    )
    assert not r.passed and r.status == "verdict"
    assert "are heralded and detected, but do not change the" in r.message
    (row,) = r.counter_example_data["violations"]
    assert row["sources"] == 257 and row["herald_not_in_dem"] is True


def test_many_sources_with_transport_gate_strip_only_that_qubit(dk):
    # Per-qubit confirmation rewrites CZ(transport) pairs touching q0 and
    # keeps the 2-3 pair; q0's leakage reaches the DEM, so the check passes.
    body = (
        "  R 0 1 2 3\n  LEAKAGE(0.1) 0\n  CZ(0.1, 0, 0, 0) 0 1 2 3\n"
        "  HERALD_LEAKAGE_EVENT 0 1\n  M 0 1 2 3\n  DETECTOR rec[-6]\n"
        "  DETECTOR rec[-5]\n  DETECTOR rec[-4]\n  DETECTOR rec[-3]\n"
    )
    r = check_unheralded_leakage(dk.Circuit(f"REPEAT 257 {{\n{body}}}\n"))
    assert r.passed and r.status == "verdict"
    assert r.message.startswith("All 514 consequential leakage sources")


def test_without_leakage_on_rewrites_transport_pairs(dk):
    circ = dk.Circuit("R 0 1 2 3\nREPEAT 2 {\n  CZ(0.1, 0, 0, 0) 0 1 2 3\n}\n")
    out = str(leakage_module._without_leakage_on(circ, dk, 0))
    assert "CZ(0.1, 0, 0, 0) 2 3" in out
    assert "CZ 0 1" in out
    assert "REPEAT 2 {" in out


def _many_heralded_qubits(n: int) -> str:
    qs = " ".join(str(q) for q in range(n))
    return f"R {qs}\nLEAKAGE(0.1) {qs}\nHERALD_LEAKAGE_EVENT {qs}\nM {qs}\n" + "".join(
        f"DETECTOR rec[-{k}]\n" for k in range(1, 2 * n + 1)
    )


def test_too_many_heralded_qubits_is_inconclusive(dk):
    r = check_unheralded_leakage(dk.Circuit(_many_heralded_qubits(257)))
    assert not r.passed and r.status == "inconclusive"
    assert r.counter_example_data == {"max_dem_confirmations": 256}


def test_too_many_heralded_qubits_still_reports_structural_failure(dk):
    text = _many_heralded_qubits(257) + "R 300\nLEAKAGE(0.1) 300\nM 300\n"
    text += "DETECTOR rec[-1]\n"
    r = check_unheralded_leakage(dk.Circuit(text))
    assert not r.passed and r.status == "verdict"
    assert [v["qubit"] for v in r.counter_example_data["violations"]] == [300]
    assert "exceed the 256" in r.counter_example_data["dem_confirmation_incomplete"]
    assert "DEM confirmation was skipped for 257" in r.message


# ---------------------------------------------------------------------------
# #311: vacuous passes are skipped; hook-excess duplicate-pair wording
# ---------------------------------------------------------------------------

_NOISELESS_311 = "R 0 1\nCX 0 1\nM 0 1\nDETECTOR rec[-1] rec[-2]\n"


def test_repeat_boundary_without_repeat_block_is_skipped():
    from emlint.circuits import check_repeat_boundary_tick_consistency

    r = check_repeat_boundary_tick_consistency(stim.Circuit(_NOISELESS_311))
    assert r.status == "skipped" and not r.passed
    assert "found 0 REPEAT block(s)" in r.message
    assert r.counter_example_data == {"repeat_blocks": 0, "blocks_checked": 0}


def test_operand_symmetry_on_noiseless_circuit_is_skipped():
    from emlint.circuits import check_two_qubit_noise_operand_symmetry

    r = check_two_qubit_noise_operand_symmetry(stim.Circuit(_NOISELESS_311))
    assert r.status == "skipped" and not r.passed
    assert "no noise follows any of the 1 entangling pair(s)" in r.message
    no_pair = check_two_qubit_noise_operand_symmetry(stim.Circuit("R 0\nM 0\n"))
    assert no_pair.status == "skipped"
    assert "no entangling two-qubit gate" in no_pair.message


def test_fault_weight_with_zero_atomic_faults_is_skipped():
    r = check_fault_propagation_weight(
        _NOISELESS_311, gadget_contract={"data_qubits": [1], "max_weight": 1}
    )
    assert r.status == "skipped" and not r.passed
    assert "no atomic fault was enumerated" in r.message
    assert r.counter_example_data == {"atomic_faults": 0}


@pytest.mark.parametrize(
    ("order", "passed"),
    [
        ((0, 0, 1, 2, 3), True),  # leading duplicate cancels
        ((0, 1, 2, 2, 3), False),  # later duplicate: genuine extra hook {1, 3}
    ],
)
def test_hook_excess_duplicate_pair_position_decides_the_verdict(order, passed):
    text = "R 4\n" + "".join(f"CX {q} 4\nTICK\n" for q in order) + "M 4\n"
    r = check_irreducible_hook_excess(stim.Circuit(text))
    assert r.status == "verdict"
    assert r.passed is passed
    if not passed:
        assert "q4 (w=4, hooks=2>1" in r.counter_example
