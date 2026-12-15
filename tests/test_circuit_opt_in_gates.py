"""Promote-check gate evidence for the seven profile-wired opt-in circuit checks.

This file adds only what the existing suites lack: Stim integration at d=3 and d=5 for the
five Stim-circuit checks, Deltakit-Stim integration at d=3 and d=5 for the two
leakage checks, the profile wiring, and two-sided Hypothesis
properties at integration scale. The per-check suites live in the experimental test suite
and ``tests/test_synthetic_bug_corpus.py``.
"""

from __future__ import annotations

import hypothesis.strategies as st
import pytest
import stim
from hypothesis import given, settings

from emlint.circuits import (
    CIRCUIT_CHECKS,
    DEFAULT_CIRCUIT_CHECKS,
    OPT_IN_CIRCUIT_CHECKS,
    check_fault_propagation_weight,
    check_leakage_relaxation_coverage,
    check_measurement_coverage,
    check_noise_model_intent,
    check_repeat_boundary_tick_consistency,
    check_two_qubit_noise_operand_symmetry,
    check_unheralded_leakage,
)
from emlint.profiles import PROFILES
from helpers import assert_failed

# Helpers inlined from the experimental support code (``stim_profile``,
# ``_drop_one_depolarize2``, ``_drop_repeat_leading_tick``,
# ``_first_operand_noise``) so this file needs no ``experimental`` import and
# runs in the public file set.


def stim_profile(p: float) -> dict[str, list[tuple[str, float]] | None]:
    """Expected-noise profile of ``stim.Circuit.generated`` with uniform ``p``."""
    return {
        "2q": [("DEPOLARIZE2", p)],
        "1q": [("DEPOLARIZE1", p)],
        "meas": [("FLIP", p)],
        "reset": [("FLIP", p)],
        "idle": None,
        "before_round": [("DEPOLARIZE1", p)],
    }


def _pairs(inst: stim.CircuitInstruction) -> list[tuple[int, int]]:
    qs = [t.value for t in inst.targets_copy()]
    return list(zip(qs[::2], qs[1::2]))


def _first_operand_noise(circuit: stim.Circuit) -> stim.Circuit:
    """Re-create a real defect: two-qubit gate noise on the first operand only."""
    out = stim.Circuit()
    for inst in circuit.flattened():
        if isinstance(inst, stim.CircuitInstruction) and inst.name == "DEPOLARIZE2":
            out.append(
                "DEPOLARIZE1", [a for a, _ in _pairs(inst)], inst.gate_args_copy()
            )
        else:
            out.append(inst)
    return out


def _drop_one_depolarize2(circuit: stim.Circuit) -> stim.Circuit:
    """Drop the first pair of the first ``DEPOLARIZE2`` instruction."""
    out = stim.Circuit()
    done = False
    for inst in circuit.flattened():
        if (
            not done
            and isinstance(inst, stim.CircuitInstruction)
            and inst.name == "DEPOLARIZE2"
        ):
            done = True
            rest = _pairs(inst)[1:]
            if rest:
                out.append(
                    "DEPOLARIZE2", [q for pr in rest for q in pr], inst.gate_args_copy()
                )
            continue
        out.append(inst)
    return out


def _drop_repeat_leading_tick(circuit: stim.Circuit) -> stim.Circuit:
    """Re-create a real defect: a ``REPEAT`` body exported without its leading TICK."""
    out = stim.Circuit()
    for item in circuit:
        if isinstance(item, stim.CircuitRepeatBlock):
            body = stim.Circuit()
            dropped = False
            for inst in item.body_copy():
                if (
                    not dropped
                    and isinstance(inst, stim.CircuitInstruction)
                    and inst.name == "TICK"
                ):
                    dropped = True
                    continue
                body.append(inst)
            out.append(stim.CircuitRepeatBlock(item.repeat_count, body))
        else:
            out.append(item)
    return out


OPT_IN = (
    "noise_model_intent",
    "measurement_coverage",
    "fault_propagation_weight",
    "repeat_boundary_tick_consistency",
    "two_qubit_noise_operand_symmetry",
    "leakage_relaxation_coverage",
    "unheralded_leakage",
)
P = 1e-3
DISTANCES = (3, 5)


def _generated(task: str, d: int) -> stim.Circuit:
    return stim.Circuit.generated(
        task,
        distance=d,
        rounds=d,
        after_clifford_depolarization=P,
        before_round_data_depolarization=P,
        before_measure_flip_probability=P,
        after_reset_flip_probability=P,
    )


def _surface(d: int, basis: str = "z") -> stim.Circuit:
    return _generated(f"surface_code:rotated_memory_{basis}", d)


def _assert_pass(result, name: str) -> None:
    assert result.name == name
    assert result.status == "verdict"
    assert result.passed, result.message
    assert result.severity == "warning"
    assert result.counter_example is None


def _surface_contract(circuit: stim.Circuit, pauli: str) -> dict:
    """A gadget contract derived from a generated rotated memory-Z circuit.

    Data qubits are the final ``M`` targets; each ancilla's ``CX`` partners in
    the first round give its stabilizer (X-type when the ancilla gets ``H``).
    For ``pauli="Z"`` the logical Z (the observable's support) is a stabilizer
    of the prepared state and is included.
    """
    flat = [i for i in circuit.flattened() if isinstance(i, stim.CircuitInstruction)]
    ancillas = {t.value for t in next(i for i in flat if i.name == "MR").targets_copy()}
    x_ancillas: set[int] = set()
    support: dict[int, set[int]] = {}
    seen_cx = False
    for inst in flat:
        if inst.name == "H" and not seen_cx:
            x_ancillas |= {t.value for t in inst.targets_copy()}
        elif inst.name == "CX":
            seen_cx = True
            qs = [t.value for t in inst.targets_copy()]
            for a, b in zip(qs[::2], qs[1::2]):
                for anc, dat in ((a, b), (b, a)):
                    if anc in ancillas:
                        support.setdefault(anc, set()).add(dat)
        elif inst.name == "MR" and seen_cx:
            break
    data = [t.value for t in [i for i in flat if i.name == "M"][-1].targets_copy()]
    n = max(data) + 1

    def pauli_string(qs: set[int], p: str) -> stim.PauliString:
        return stim.PauliString("".join(p if q in qs else "_" for q in range(n)))

    if pauli == "X":
        stabilizers = [
            pauli_string(s, "X") for a, s in support.items() if a in x_ancillas
        ]
    else:
        stabilizers = [
            pauli_string(s, "Z") for a, s in support.items() if a not in x_ancillas
        ]
        observable = [i for i in flat if i.name == "OBSERVABLE_INCLUDE"][-1]
        logical = {data[len(data) + t.value] for t in observable.targets_copy()}
        stabilizers.append(pauli_string(logical, "Z"))
    d = int(round(len(data) ** 0.5))
    return {
        "data_qubits": data,
        "max_weight": (d - 1) // 2,
        "pauli": pauli,
        "stabilizers": stabilizers,
    }


# ---------------------------------------------------------------------------
# Passing cases
# ---------------------------------------------------------------------------


def test_registry_and_profiles_reach_every_opt_in_check() -> None:
    """Profile wiring: registered, not default, enabled by exactly one profile."""
    assert set(OPT_IN) | {"logical_action"} == set(OPT_IN_CIRCUIT_CHECKS)
    expected_profile = {
        "noise_model_intent": "surface-code-circuit",
        "measurement_coverage": "surface-code-circuit",
        "repeat_boundary_tick_consistency": "surface-code-circuit",
        "two_qubit_noise_operand_symmetry": "surface-code-circuit",
        "fault_propagation_weight": "strict-dem-circuit",
        "leakage_relaxation_coverage": "leakage",
        "unheralded_leakage": "leakage",
    }
    for name in OPT_IN:
        assert name in CIRCUIT_CHECKS
        assert name in OPT_IN_CIRCUIT_CHECKS
        assert name not in DEFAULT_CIRCUIT_CHECKS
        enabling = {
            p.name
            for p in PROFILES.values()
            if name in (getattr(p, "enabled_circuit_checks", None) or ())
        }
        assert enabling == {expected_profile[name]}


@pytest.mark.parametrize("d", DISTANCES)
@pytest.mark.parametrize("basis", ["x", "z"])
def test_noise_model_intent_passes_generated_surface(d: int, basis: str) -> None:
    r = check_noise_model_intent(_surface(d, basis), expected_noise=stim_profile(P))
    _assert_pass(r, "noise_model_intent")


@pytest.mark.parametrize("d", DISTANCES)
@pytest.mark.parametrize(
    "task",
    [
        "surface_code:rotated_memory_x",
        "surface_code:rotated_memory_z",
        "surface_code:unrotated_memory_z",
        "repetition_code:memory",
        "color_code:memory_xyz",
    ],
)
@pytest.mark.parametrize(
    "check",
    [
        check_measurement_coverage,
        check_repeat_boundary_tick_consistency,
        check_two_qubit_noise_operand_symmetry,
    ],
)
def test_contract_free_checks_pass_generated_codes(check, task: str, d: int) -> None:
    r = check(_generated(task, d))
    _assert_pass(r, r.name)


@pytest.mark.parametrize("d", DISTANCES)
@pytest.mark.parametrize("pauli", ["X", "Z"])
def test_fault_propagation_weight_passes_generated_surface_with_contract(
    d: int, pauli: str
) -> None:
    c = _surface(d)
    r = check_fault_propagation_weight(c, gadget_contract=_surface_contract(c, pauli))
    _assert_pass(r, "fault_propagation_weight")


@pytest.mark.parametrize("d", DISTANCES)
def test_fault_propagation_weight_skips_generated_surface_without_contract(
    d: int,
) -> None:
    r = check_fault_propagation_weight(_surface(d))
    assert r.status == "skipped"
    assert not r.passed
    assert r.counter_example is not None


@pytest.mark.parametrize("d", DISTANCES)
@pytest.mark.parametrize(
    "check", [check_leakage_relaxation_coverage, check_unheralded_leakage]
)
def test_leakage_checks_skip_plain_stim(check, d: int) -> None:
    r = check(_surface(d))
    assert r.status == "skipped"
    assert not r.passed


# ---------------------------------------------------------------------------
# Failing cases
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("d", DISTANCES)
def test_noise_model_intent_flags_dropped_two_qubit_noise(d: int) -> None:
    r = check_noise_model_intent(
        _drop_one_depolarize2(_surface(d)), expected_noise=stim_profile(P)
    )
    f = assert_failed(r)
    assert "DEPOLARIZE2" in f.counter_example


@pytest.mark.parametrize("d", DISTANCES)
def test_measurement_coverage_flags_unused_deterministic_flag_record(d: int) -> None:
    """A flag-like ancilla, reset and measured with no DETECTOR (deterministic 0).

    Re-measuring a data qubit would not do: single data outcomes of a surface
    code are random (only their stabilizer parities are deterministic).
    """
    c = _surface(d)
    flag = c.num_qubits
    c.append("R", [flag])
    c.append("M", [flag])
    r = check_measurement_coverage(c)
    f = assert_failed(r)
    assert f.counter_example_data["records"][0]["index"] == c.num_measurements - 1


@pytest.mark.parametrize("d", DISTANCES)
def test_fault_propagation_weight_flags_contract_violation(d: int) -> None:
    c = _surface(d)
    contract = dict(_surface_contract(c, "Z"), max_weight=0)
    r = check_fault_propagation_weight(c, gadget_contract=contract)
    f = assert_failed(r)
    assert "undetected residual" in f.counter_example


@pytest.mark.parametrize("d", DISTANCES)
def test_repeat_boundary_flags_dropped_leading_tick(d: int) -> None:
    r = check_repeat_boundary_tick_consistency(_drop_repeat_leading_tick(_surface(d)))
    f = assert_failed(r)
    assert "inner seam" in f.counter_example


@pytest.mark.parametrize("d", DISTANCES)
def test_two_qubit_symmetry_flags_first_operand_noise(d: int) -> None:
    r = check_two_qubit_noise_operand_symmetry(_first_operand_noise(_surface(d)))
    f = assert_failed(r)
    assert "no two-qubit noise" in f.counter_example


# --- Deltakit-Stim integration (producer generator; needs deltakit_stim) ---


def _deltakit_generated(dk, d: int):
    return dk.Circuit.generated(
        "surface_code:rotated_memory_z",
        distance=d,
        rounds=d,
        after_clifford_depolarization=P,
        before_round_data_depolarization=P,
        before_measure_flip_probability=P,
        after_reset_flip_probability=P,
        after_reset_leakage=1e-4,
        after_clifford_leakage_and_relaxation=1e-4,
    )


def _with_heralds(dk, circuit):
    """Derived variant: ``HERALD_LEAKAGE_EVENT`` before every single-qubit
    measurement, a ``DETECTOR`` on each herald record, and every existing
    record target re-indexed."""
    lines: list[str] = []
    old = new = 0
    index: dict[int, int] = {}
    for inst in circuit.flattened():
        name = inst.name
        args = inst.gate_args_copy()
        targets = inst.targets_copy()
        parens = f"({', '.join(repr(a) for a in args)})" if args else ""
        if name in ("DETECTOR", "OBSERVABLE_INCLUDE"):
            parts = [
                (
                    f"rec[{index[old + t.value] - new}]"
                    if t.is_measurement_record_target
                    else str(t)
                )
                for t in targets
            ]
            lines.append(f"{name}{parens} " + " ".join(parts))
            continue
        data = dk.gate_data(name)
        if (
            data.produces_measurements
            and data.is_single_qubit_gate
            and name != "HERALD_LEAKAGE_EVENT"
        ):
            qubits = [t.value for t in targets]
            lines.append("HERALD_LEAKAGE_EVENT " + " ".join(map(str, qubits)))
            start = new
            new += len(qubits)
            lines.append(str(inst))
            for j in range(len(qubits)):
                index[old + j] = new + j
            old += len(qubits)
            new += len(qubits)
            lines += [f"DETECTOR rec[{start + j - new}]" for j in range(len(qubits))]
            continue
        for j in range(inst.num_measurements):
            index[old + j] = new + j
        old += inst.num_measurements
        new += inst.num_measurements
        lines.append(str(inst))
    return dk.Circuit("\n".join(lines))


@pytest.mark.parametrize("d", DISTANCES)
def test_unheralded_leakage_flags_deltakit_generator_output(d: int) -> None:
    dk = pytest.importorskip("deltakit_stim")
    r = check_unheralded_leakage(_deltakit_generated(dk, d))
    f = assert_failed(r)
    assert "unheralded leakage source" in f.counter_example


@pytest.mark.parametrize("d", DISTANCES)
def test_unheralded_leakage_passes_heralded_deltakit_variant(d: int) -> None:
    dk = pytest.importorskip("deltakit_stim")
    c = _with_heralds(dk, _deltakit_generated(dk, d))
    c.detector_error_model()  # the derived variant is still a valid circuit
    _assert_pass(check_unheralded_leakage(c), "unheralded_leakage")


@pytest.mark.parametrize("d", DISTANCES)
def test_relaxation_flags_data_qubits_of_deltakit_generator(d: int) -> None:
    """The generator relaxes only after one-qubit Cliffords: the data qubits of a
    rotated memory-Z circuit leak through CX and never relax (recorded in the
    gate note's clean-corpus table)."""
    dk = pytest.importorskip("deltakit_stim")
    c = _deltakit_generated(dk, d)
    r = check_leakage_relaxation_coverage(c)
    f = assert_failed(r)
    data = {
        t.value for t in [i for i in c.flattened() if i.name == "M"][-1].targets_copy()
    }
    flagged = {v["qubit"] for v in f.counter_example_data["violations"]}
    assert flagged == data


# ---------------------------------------------------------------------------
# Hypothesis: property-based tests
# ---------------------------------------------------------------------------


@settings(max_examples=15, deadline=None)
@given(
    d=st.sampled_from(DISTANCES),
    p=st.floats(min_value=1e-4, max_value=1e-2),
    one_sided=st.booleans(),
)
def test_operand_symmetry_direction_at_scale(d: int, p: float, one_sided: bool) -> None:
    c = _generated("surface_code:rotated_memory_z", d)
    if one_sided:
        c = _first_operand_noise(c)
    r = check_two_qubit_noise_operand_symmetry(c)
    assert r.status == "verdict"
    assert r.passed is (not one_sided)


@settings(max_examples=15, deadline=None)
@given(
    d=st.sampled_from(DISTANCES),
    declared=st.sampled_from([5e-4, 1e-3, 2e-3]),
)
def test_noise_profile_direction_at_scale(d: int, declared: float) -> None:
    r = check_noise_model_intent(_surface(d), expected_noise=stim_profile(declared))
    assert r.status == "verdict"
    assert r.passed is (declared == P)


@settings(max_examples=15, deadline=None)
@given(d=st.sampled_from(DISTANCES), drop=st.booleans())
def test_repeat_seam_direction_at_scale(d: int, drop: bool) -> None:
    c = _surface(d)
    if drop:
        c = _drop_repeat_leading_tick(c)
    r = check_repeat_boundary_tick_consistency(c)
    assert r.status == "verdict"
    assert r.passed is (not drop)


@settings(max_examples=10, deadline=None)
@given(d=st.sampled_from(DISTANCES), heralded=st.booleans())
def test_unheralded_direction_on_deltakit_generator(d: int, heralded: bool) -> None:
    dk = pytest.importorskip("deltakit_stim")
    c = _deltakit_generated(dk, d)
    if heralded:
        c = _with_heralds(dk, c)
    r = check_unheralded_leakage(c)
    assert r.status == "verdict"
    assert r.passed is heralded


@pytest.mark.parametrize(
    ("text", "qubits"),
    [
        # Each MPP product is its own record, on its own qubits.
        ("MPP Z0*Z1 Z2*Z3\nDETECTOR rec[-2]", (2, 3)),
        ("MPP Z0*Z1 !Z2*Z3\nDETECTOR rec[-2]", (2, 3)),
        # Each MZZ pair likewise.
        ("MZZ 0 1 2 3\nDETECTOR rec[-2]", (2, 3)),
    ],
)
def test_measurement_coverage_names_the_qubits_of_one_product(
    text: str, qubits: tuple[int, ...]
) -> None:
    """An unused product record names its own qubits, not the instruction's."""
    r = assert_failed(check_measurement_coverage(stim.Circuit(text)))
    (record,) = r.counter_example_data["records"]
    assert record["qubits"] == qubits
    assert f"MPP {' '.join(map(str, qubits))}," in r.counter_example or (
        f"MZZ {' '.join(map(str, qubits))}," in r.counter_example
    )
