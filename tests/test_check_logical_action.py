"""Tests for the opt-in circuit check ``logical_action``."""

from __future__ import annotations

import json

import stim
from helpers import assert_failed
from hypothesis import given, settings
from hypothesis import strategies as st

from emlint.circuits import (
    CIRCUIT_CHECKS,
    DEFAULT_CIRCUIT_CHECKS,
    OPT_IN_CIRCUIT_CHECKS,
    check_logical_action,
    from_circuit,
)
from emlint.circuits.registry import (
    DETERMINISTIC_CIRCUIT_CHECKS,
)

_HAMMING = ("1010101", "0110011", "0001111")


def _op(pauli: str, qubits) -> str:
    return "*".join(f"{pauli}{q}" for q in qubits)


def _steane_stabilizers(offset: int) -> list[str]:
    return [
        _op(p, [offset + i for i, b in enumerate(row) if b == "1"])
        for p in "XZ"
        for row in _HAMMING
    ]


_STEANE_STABS = _steane_stabilizers(0) + _steane_stabilizers(7)
_B1, _B2 = range(7), range(7, 14)
_STEANE_CNOT_ACTION = {
    _op("X", _B1): _op("X", [*_B1, *_B2]),
    _op("Z", _B2): _op("Z", [*_B1, *_B2]),
    _op("X", _B2): _op("X", _B2),
    _op("Z", _B1): _op("Z", _B1),
}


def _transversal_cx(control, target, noise: bool = False) -> stim.Circuit:
    pairs = " ".join(f"{c} {t}" for c, t in zip(control, target))
    text = f"CX {pairs}"
    if noise:
        text = f"TICK\n{text}\nDEPOLARIZE2(0.001) {pairs}\nTICK"
    return stim.Circuit(text)


def _repetition(n: int):
    """Two bit-flip repetition blocks of length n and a transversal CNOT."""
    b1, b2 = range(n), range(n, 2 * n)
    stabs = [f"Z{i}*Z{i + 1}" for blk in (b1, b2) for i in list(blk)[:-1]]
    action = {
        _op("X", b1): _op("X", [*b1, *b2]),
        f"Z{n}": f"Z0*Z{n}",
        _op("X", b2): _op("X", b2),
        "Z0": "Z0",
    }
    return b1, b2, stabs, action


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


def test_registered_opt_in_and_deterministic():
    assert CIRCUIT_CHECKS["logical_action"] is check_logical_action
    assert "logical_action" in OPT_IN_CIRCUIT_CHECKS
    assert "logical_action" not in DEFAULT_CIRCUIT_CHECKS
    assert "logical_action" in DETERMINISTIC_CIRCUIT_CHECKS


# ---------------------------------------------------------------------------
# Passing cases
# ---------------------------------------------------------------------------


def test_steane_transversal_cnot_passes():
    r = check_logical_action(
        _transversal_cx(_B1, _B2, noise=True),
        declared_action=_STEANE_CNOT_ACTION,
        stabilizers=_STEANE_STABS,
    )
    assert r.passed and r.status == "verdict" and r.severity == "error"


def test_output_differing_by_a_stabilizer_passes():
    # X1 X2 times the stabilizer X0 X2 X4 X6 of block 1.
    coset_rep = _op("X", [q for q in range(14) if q not in (0, 2, 4, 6)])
    r = check_logical_action(
        _transversal_cx(_B1, _B2),
        declared_action={_op("X", _B1): coset_rep},
        stabilizers=_STEANE_STABS,
    )
    assert r.passed


def test_annotations_and_noise_are_ignored():
    c = stim.Circuit(
        "QUBIT_COORDS(0, 0) 0\nX_ERROR(0.1) 0\nH 0\nTICK\nDEPOLARIZE1(0.1) 0"
    )
    assert check_logical_action(c, declared_action={"X0": "Z0", "Z0": "X0"}).passed


def test_sign_ignored_unless_explicit():
    c = stim.Circuit("H 0\nS 0\nS 0\nH 0")  # X -> X, Z -> -Z
    assert check_logical_action(c, declared_action={"Z0": "Z0"}).passed
    assert not check_logical_action(c, declared_action={"Z0": "+Z0"}).passed
    assert check_logical_action(c, declared_action={"Z0": "-Z0"}).passed


# ---------------------------------------------------------------------------
# Failing cases
# ---------------------------------------------------------------------------


def test_swapped_control_and_target_fails_with_exact_witness():
    r = check_logical_action(
        _transversal_cx(_B2, _B1),
        declared_action=_STEANE_CNOT_ACTION,
        stabilizers=_STEANE_STABS,
    )
    assert not r.passed and r.status == "verdict" and r.severity == "error"
    assert r.counter_example and r.counter_example_data
    inputs = {v["input"] for v in r.counter_example_data["violations"]}
    assert _op("X", _B1) in inputs and _op("Z", _B2) in inputs
    assert all(v["kind"] == "logical" for v in r.counter_example_data["violations"])
    assert r.hint


def test_cz_instead_of_cnot_fails():
    r = assert_failed(
        check_logical_action(
            stim.Circuit("CZ 0 1"), declared_action={"X0": "X0*X1", "Z1": "Z0*Z1"}
        )
    )
    assert r.severity == "error" and "X0" in r.counter_example
    (bad,) = [v for v in r.counter_example_data["violations"] if v["input"] == "X0"]
    assert bad["actual"] == "+XZ"


def test_stabilizer_not_preserved_fails():
    r = assert_failed(
        check_logical_action(
            stim.Circuit("H 0"), declared_action={"Z1": "Z1"}, stabilizers=["Z0*Z1"]
        )
    )
    assert r.severity == "error" and "Z0*Z1" in r.counter_example
    assert "(mod stabilizers)" not in r.counter_example
    assert r.counter_example_data["violations"][0]["kind"] == "stabilizer"


def test_max_shown_truncates():
    action = {f"X{q}": f"Z{q}" for q in range(5)}
    r = assert_failed(
        check_logical_action(stim.Circuit("I 0 1 2 3 4"), 2, declared_action=action)
    )
    assert r.severity == "error" and "... and 3 more" in r.counter_example


# ---------------------------------------------------------------------------
# Skips (never a false pass)
# ---------------------------------------------------------------------------


def test_skips_without_declared_action():
    r = check_logical_action(stim.Circuit("H 0"))
    assert r.status == "skipped" and not r.passed and r.severity == "error"


def test_skips_measurement_and_reset_circuits():
    for text in ("H 0\nM 0", "R 0\nH 0", "M 0\nCX rec[-1] 1"):
        r = check_logical_action(stim.Circuit(text), declared_action={"X0": "X0"})
        assert r.status == "skipped" and not r.passed, text


def test_skips_non_clifford_and_unparseable_input():
    for bad in ("T 0", "error(0.1) D0", 42):
        r = check_logical_action(bad, declared_action={"X0": "X0"})
        assert r.status == "skipped" and not r.passed


def test_skips_invalid_operator_and_max_shown():
    c = stim.Circuit("H 0")
    assert check_logical_action(c, declared_action={"Q0": "X0"}).status == "skipped"
    assert check_logical_action(c, 0, declared_action={"X0": "Z0"}).status == (
        "skipped"
    )
    assert (
        check_logical_action(c, declared_action={"X0": "Z0"}, stabilizers=["?"]).status
        == "skipped"
    )


def test_repeat_is_flattened():
    c = stim.Circuit("REPEAT 3 {\n  H 0\n}")  # odd count: H
    assert check_logical_action(c, declared_action={"X0": "Z0"}).passed
    c = stim.Circuit("REPEAT 2 {\n  H 0\n}")  # even count: identity
    assert not check_logical_action(c, declared_action={"X0": "Z0"}).passed


# ---------------------------------------------------------------------------
# Stim integration (d=3, d=5)
# ---------------------------------------------------------------------------


def test_repetition_code_transversal_cnot_d3_d5():
    for n in (3, 5):
        b1, b2, stabs, action = _repetition(n)
        good = _transversal_cx(b1, b2, noise=True)
        assert check_logical_action(
            good, declared_action=action, stabilizers=stabs
        ).passed
        bad = _transversal_cx(b2, b1)
        assert not check_logical_action(
            bad, declared_action=action, stabilizers=stabs
        ).passed


# ---------------------------------------------------------------------------
# Hypothesis: property-based tests
# ---------------------------------------------------------------------------

_GATES = ("H", "S", "S_DAG", "X", "Y", "Z", "SQRT_X", "CX", "CZ", "SWAP")


@st.composite
def _clifford_circuits(draw):
    n = draw(st.integers(2, 4))
    ops = draw(
        st.lists(
            st.tuples(st.sampled_from(_GATES), st.permutations(range(n))),
            max_size=12,
        )
    )
    c = stim.Circuit()
    for gate, perm in ops:
        c.append(gate, list(perm[:2]) if gate in ("CX", "CZ", "SWAP") else [perm[0]])
    return n, c


@settings(max_examples=60, deadline=None)
@given(_clifford_circuits(), st.data())
def test_true_action_passes_and_perturbed_action_fails(nc, data):
    n, c = nc
    if c.num_qubits < n:
        c.append("I", [n - 1])
    p = stim.PauliString.random(n)
    if p.weight == 0:
        p = stim.PauliString("X0") * stim.PauliString(n)
    true = c.to_tableau()(p)
    # The exact image (with sign) passes.
    assert check_logical_action(c, declared_action={str(p): str(true)}).passed
    # Multiplying the image by a non-identity Pauli outside the (empty)
    # stabilizer group always fails.
    q = data.draw(st.integers(0, n - 1))
    flip = stim.PauliString(n)
    flip[q] = data.draw(st.sampled_from(["X", "Y", "Z"]))
    wrong = true * flip
    assert not check_logical_action(c, declared_action={str(p): str(wrong)}).passed


# ---------------------------------------------------------------------------
# Red-team regressions
# ---------------------------------------------------------------------------


def test_la1_stabilizer_sign_flip_fails():
    # X 0 maps the stabilizer Z0*Z1 to -Z0*Z1: the code space leaves its
    # syndrome sector, even though the unsigned logical outputs match.
    b1, b2, stabs, action = _repetition(3)
    c = _transversal_cx(b1, b2)
    c.append("X", [0])
    for declared in (stabs, ["+" + s for s in stabs]):
        r = check_logical_action(c, declared_action=action, stabilizers=declared)
        assert not r.passed and r.status == "verdict"
        kinds = {v["kind"] for v in r.counter_example_data["violations"]}
        assert "stabilizer" in kinds


def test_la2_pauli_string_output_is_sign_checked():
    c = stim.Circuit("H 0\nS 0\nS 0\nH 0")  # Z -> -Z
    assert not check_logical_action(
        c, declared_action={"Z0": stim.PauliString("+Z0")}
    ).passed
    assert check_logical_action(
        c, declared_action={"Z0": stim.PauliString("-Z0")}
    ).passed


def test_la3_huge_repeat_is_inconclusive_not_a_crash():
    c = stim.Circuit("REPEAT 100000000 {\n  H 0\n  H 0\n}")
    r = check_logical_action(c, declared_action={"X0": "X0"})
    assert r.status == "inconclusive" and not r.passed


def test_generator_stabilizers_are_not_exhausted():
    # Regression (B1): a one-shot generator must still be checked for preservation.
    r = assert_failed(
        check_logical_action(
            stim.Circuit("H 0"),
            declared_action={"Z1": "+Z1"},
            stabilizers=(s for s in ["Z0*Z1"]),
        )
    )
    assert r.status == "verdict" and r.severity == "error"
    assert r.counter_example_data["violations"][0]["kind"] == "stabilizer"


def test_string_and_non_iterable_stabilizers_skip():
    # Regression (B2, M1): str must not iterate characters; non-iterable must not crash.
    r_str = check_logical_action(
        stim.Circuit("X 1"), declared_action={"Z0": "+Z0"}, stabilizers="ZZ"
    )
    assert r_str.status == "skipped" and not r_str.passed and r_str.severity == "error"
    r_int = check_logical_action(
        stim.Circuit("I 0"), declared_action={"X0": "X0"}, stabilizers=42
    )
    assert r_int.status == "skipped" and not r_int.passed and r_int.severity == "error"


def test_imaginary_coset_residual_fails_when_unsigned():
    # Regression (B3): (Y0*Z1)*X0 = -i Z0*Z1 must not match X0 mod <Z0*Z1>.
    r = assert_failed(
        check_logical_action(
            stim.Circuit("S 0\nCZ 0 1"),
            declared_action={"X0": "X0"},
            stabilizers=["Z0*Z1"],
        )
    )
    assert r.status == "verdict" and r.severity == "error"
    assert "X0" in r.counter_example


def test_non_hermitian_operators_and_stabilizers_skip():
    # Regression (B4): anti-Hermitian (+/-i) PauliStrings are skipped cleanly.
    for action, stabs in (
        ({"iX0": "+iZ0"}, None),
        ({"iX0": "-iZ0"}, None),
        ({"X0": "iZ0"}, None),
        ({"X0": "X0"}, ["iZ0"]),
    ):
        r = check_logical_action(
            stim.Circuit("H 0"), declared_action=action, stabilizers=stabs
        )
        assert r.status == "skipped" and not r.passed and r.severity == "error"


def test_anticommuting_and_inconsistent_stabilizers_skip():
    # Regression (B5): invalid stabilizer groups must skip, never false-pass or blame circuit.
    for stabs in (
        ["X0", "Z0"],
        ["Y0", "X0"],
        ["+Z0", "-Z0"],
        ["-I"],
        ["+Z0", "+Z1", "-Z0*Z1"],
    ):
        r = check_logical_action(
            stim.Circuit("I 0 1"), declared_action={"X0": "Y0"}, stabilizers=stabs
        )
        assert r.status == "skipped" and not r.passed and r.severity == "error", stabs


def test_empty_huge_repeat_is_inconclusive():
    # Regression (M2): empty REPEAT must not bypass the 1,000,000 limit.
    c = stim.Circuit("REPEAT 1000000000 {\n}")
    r = check_logical_action(c, declared_action={"X0": "X0"})
    assert r.status == "inconclusive" and not r.passed and r.severity == "error"


def test_invalid_max_shown_is_json_serializable_and_non_mapping_declared_action():
    r_max = check_logical_action(
        stim.Circuit("H 0"), object(), declared_action={"X0": "Z0"}
    )
    assert r_max.status == "skipped" and not r_max.passed
    json.dumps(r_max.counter_example_data)
    r_list = check_logical_action(stim.Circuit("H 0"), declared_action=[])
    assert r_list.status == "skipped" and "mapping" in r_list.message


def test_circuit_context_and_spp_and_negative_stabilizer_coset():
    ctx = from_circuit("SPP X0*Z1")
    assert check_logical_action(
        ctx, declared_action={"Z0": "-Y0*Z1", "X1": "+X0*Y1"}
    ).passed
    # Negative stabilizers: X 0 1 2 preserves <-Z0*Z1, +Z1*Z2>; Z0 and -Z1 share a coset.
    assert check_logical_action(
        stim.Circuit("X 0 1 2"),
        declared_action={"Z0": "+Z1"},
        stabilizers=["-Z0*Z1", "+Z1*Z2"],
    ).passed
    r_bad = assert_failed(
        check_logical_action(
            stim.Circuit("X 0 1 2"),
            declared_action={"Z0": "-Z1"},
            stabilizers=["-Z0*Z1", "+Z1*Z2"],
        )
    )
    assert r_bad.severity == "error" and "Z0" in r_bad.counter_example


@settings(max_examples=40, deadline=None)
@given(_clifford_circuits(), st.data())
def test_stabilizer_coset_property_with_random_commuting_stabilizers(nc, data):
    n, prep = nc
    if prep.num_qubits < n:
        prep.append("I", [n - 1])
    t_prep = prep.to_tableau()
    k = data.draw(st.integers(1, n - 1))
    stabs = []
    for idx in range(k):
        z = stim.PauliString(n)
        z[idx] = "Z"
        s = t_prep(z)
        if data.draw(st.booleans()):
            s = -s
        stabs.append(s)
    # Pick a logical operator commuting with every stabilizer (on qubit k..n-1).
    log_q = data.draw(st.integers(k, n - 1))
    base = stim.PauliString(n)
    base[log_q] = data.draw(st.sampled_from(["X", "Y", "Z"]))
    p = t_prep(base)
    rep = p * stabs[0]
    assert check_logical_action(
        stim.Circuit(f"I {n - 1}"),
        declared_action={str(p): str(rep)},
        stabilizers=[str(s) for s in stabs],
    ).passed
    assert not check_logical_action(
        stim.Circuit(f"I {n - 1}"),
        declared_action={str(p): str(-rep)},
        stabilizers=[str(s) for s in stabs],
    ).passed


def test_wide_qubit_index_is_linear_not_a_dense_tableau():
    # Regression: X1000000 built a 10^6-qubit tableau and
    # crashed the interpreter. Conjugation is now linear in the circuit.
    r = check_logical_action(
        "H 0", declared_action={"X0": "Z0", "X1000000": "X1000000"}
    )
    assert r.passed and r.status == "verdict"
    r = check_logical_action("H 0\nI 1000000", declared_action={"X0": "X0"})
    assert_failed(r)
