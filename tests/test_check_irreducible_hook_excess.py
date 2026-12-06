"""Tests for circuit check: irreducible_hook_excess."""

from __future__ import annotations

import stim
from hypothesis import given, settings
from hypothesis import strategies as st

from emlint.circuits.faults import (
    check_irreducible_hook_excess,
)
from emlint.circuits import CIRCUIT_CHECKS

# ---------------------------------------------------------------------------
# Passing cases
# ---------------------------------------------------------------------------


def test_registered():
    assert "irreducible_hook_excess" in CIRCUIT_CHECKS
    assert CIRCUIT_CHECKS["irreducible_hook_excess"] is check_irreducible_hook_excess


def test_passes_on_rotated_surface_code_d3_and_d5():
    expected_cycles = {3: 12, 5: 48}
    for d, expected in expected_cycles.items():
        circuit = stim.Circuit.generated(
            "surface_code:rotated_memory_z", distance=d, rounds=3
        )
        res = check_irreducible_hook_excess(circuit)
        assert res.passed is True
        assert res.severity == "warning"
        assert res.status == "verdict"
        assert res.name == "irreducible_hook_excess"
        assert f"across {expected} weight->=4 check cycle(s)" in res.message


def test_passes_on_color_code_d3_and_d5():
    expected_cycles = {3: 9, 5: 27}
    for d, expected in expected_cycles.items():
        circuit = stim.Circuit.generated("color_code:memory_xyz", distance=d, rounds=3)
        res = check_irreducible_hook_excess(circuit)
        assert res.passed is True
        assert res.severity == "warning"
        assert res.status == "verdict"
        assert f"across {expected} weight->=4 check cycle(s)" in res.message


def test_passes_on_flag_qubit_gadget_single_round():
    # Standard Chao-Reichardt weight-4 flag gadget: ancilla 4 couples twice
    # to flag qubit 5 inside a symmetric weight-4 data schedule on {0, 1, 2, 3}.
    c = stim.Circuit("""
        R 4 5
        CX 0 4
        TICK
        CX 4 5
        TICK
        CX 1 4
        TICK
        CX 2 4
        TICK
        CX 4 5
        TICK
        CX 3 4
        TICK
        M 4 5
        """)
    res = check_irreducible_hook_excess(c)
    assert res.passed is True
    assert res.severity == "warning"
    assert res.status == "verdict"
    assert "across 1 weight->=4 check cycle(s)" in res.message


def test_passes_on_flag_qubit_gadget_with_data_reset_and_readout():
    # Multi-round flag gadget with full data initialization (R) and final
    # data readout (M): data qubits must NOT be misclassified as ancillas.
    c = stim.Circuit("""
        R 0 1 2 3 4 5
        REPEAT 2 {
            CX 0 4
            TICK
            CX 4 5
            TICK
            CX 1 4
            TICK
            CX 2 4
            TICK
            CX 4 5
            TICK
            CX 3 4
            TICK
            MR 4 5
            TICK
        }
        M 0 1 2 3
        """)
    res = check_irreducible_hook_excess(c)
    assert res.passed is True
    assert res.severity == "warning"
    assert res.status == "verdict"
    assert "across 2 weight->=4 check cycle(s)" in res.message


def test_passes_on_flag_qubit_gadget_with_split_measure_reset():
    # Same multi-round flag gadget using separate M + R instead of MR.
    c = stim.Circuit("""
        R 0 1 2 3 4 5
        REPEAT 2 {
            CX 0 4
            TICK
            CX 4 5
            TICK
            CX 1 4
            TICK
            CX 2 4
            TICK
            CX 4 5
            TICK
            CX 3 4
            TICK
            M 4 5
            R 4 5
            TICK
        }
        M 0 1 2 3
        """)
    res = check_irreducible_hook_excess(c)
    assert res.passed is True
    assert res.severity == "warning"
    assert res.status == "verdict"
    assert "across 2 weight->=4 check cycle(s)" in res.message


def test_ignores_classically_controlled_target_without_misaligning_pairs():
    c = stim.Circuit("""
        R 4
        M 6
        CX rec[-1] 5 0 4
        TICK
        CX 1 4
        TICK
        CX 2 4
        TICK
        CX 3 4
        TICK
        M 4
        """)
    res = check_irreducible_hook_excess(c)
    assert res.passed is True
    assert res.severity == "warning"
    assert "across 1 weight->=4 check cycle(s)" in res.message


def test_passes_on_repetition_code_no_weight4_checks():
    circuit = stim.Circuit.generated("repetition_code:memory", distance=5, rounds=3)
    res = check_irreducible_hook_excess(circuit)
    assert res.passed is True
    assert res.severity == "warning"


def test_unrecognized_iswap_gate_reports_heuristic_scope():
    circuit = stim.Circuit("""
        R 4
        ISWAP 0 4
        TICK
        ISWAP 1 4
        TICK
        ISWAP 2 4
        TICK
        ISWAP 3 4
        TICK
        M 4
        """)

    result = check_irreducible_hook_excess(circuit)

    assert result.passed is True
    assert result.status == "verdict"
    assert result.severity == "warning"
    assert "0 weight->=4 check cycle(s)" in result.message
    assert result.hint is not None
    assert "ISWAP" in result.hint


_ISWAP_VULNERABLE_TAIL = """
    TICK
    ISWAP 6 5
    TICK
    ISWAP 7 5
    TICK
    ISWAP 8 5
    TICK
    ISWAP 9 5
    TICK
    ISWAP 6 5
    TICK
    MR 5
"""


def test_mixed_recognized_and_unrecognized_gates_report_partial_coverage():
    # One clean recognized CX cycle (ancilla 0 / data {1,2,3,4}) plus one
    # hook-vulnerable ISWAP cycle (ancilla 5 / data {6,7,8,9}) that the
    # heuristic does not analyze. The passing result must carry the
    # partial-coverage hint naming the skipped gate,
    # not read as whole-circuit hook safety.
    circuit = stim.Circuit("""
        R 0 1 2 3 4 5
        CX 1 0
        TICK
        CX 2 0
        TICK
        CX 3 0
        TICK
        CX 4 0
        TICK
        MR 0
        """ + _ISWAP_VULNERABLE_TAIL + "M 1 2 3 4 6 7 8 9\n")

    result = check_irreducible_hook_excess(circuit)

    assert result.passed is True
    assert result.status == "verdict"
    assert result.severity == "warning"
    assert "across 1 weight->=4 check cycle(s)" in result.message
    assert result.hint is not None
    assert "Partial gate coverage" in result.hint
    assert "ISWAP" in result.hint


def test_passes_on_minimal_symmetric_w4_check():
    c = stim.Circuit("""
        R 4
        CX 0 4
        TICK
        CX 1 4
        TICK
        CX 2 4
        TICK
        CX 3 4
        TICK
        M 4
        """)
    res = check_irreducible_hook_excess(c)
    assert res.passed is True
    assert res.severity == "warning"


def _single_ancilla_cycle(data_sequence: tuple[int, ...], ancilla: int = 4):
    lines = [f"R {ancilla}"]
    for data_qubit in data_sequence:
        lines.extend((f"CX {data_qubit} {ancilla}", "TICK"))
    lines.append(f"M {ancilla}")
    return stim.Circuit("\n".join(lines))


def test_cnot_ordering_is_not_assessed():
    # Documented limitation: a single pass over distinct data qubits gives
    # exactly w - 3 hook bipartitions in every order, so a hook-unsafe order
    # passes like the textbook one. The pass message must say so.
    for order in ((0, 1, 2, 3), (0, 2, 1, 3), (3, 0, 2, 1)):
        res = check_irreducible_hook_excess(_single_ancilla_cycle(order))
        assert res.passed is True
        assert res.severity == "warning"
        assert "across 1 weight->=4 check cycle(s)" in res.message
        assert "CNOT ordering is not assessed" in res.message


def test_adjacent_duplicate_gates_cancel_and_pass():
    # Two identical adjacent entangling gates cancel mod 2, so the cycle is
    # equivalent to a single pass and is not flagged.
    res = check_irreducible_hook_excess(_single_ancilla_cycle((0, 0, 0, 1, 2, 3)))
    assert res.passed is True
    assert res.counter_example is None


def test_skips_on_non_circuit_input():
    res = check_irreducible_hook_excess("error(0.01) D0")
    assert res.passed is False
    assert res.status == "skipped"


# ---------------------------------------------------------------------------
# Failing cases
# ---------------------------------------------------------------------------


def test_fails_on_redundant_cnot_creating_excess_irreducible_hooks():
    # Ancilla 4 interacts with {0, 1, 2, 3} with redundant gates producing
    # two distinct weight-2 hook bipartitions ({1,2}|{0,3} and {0,2}|{1,3})
    # in a w=4 check (allowed=1).
    c = stim.Circuit("""
        R 4
        CX 0 4
        TICK
        CX 1 4
        TICK
        CX 2 4
        TICK
        CX 3 4
        TICK
        CX 0 4
        TICK
        CX 1 4
        TICK
        CX 0 4
        TICK
        CX 2 4
        TICK
        M 4
        """)
    res = check_irreducible_hook_excess(c)
    assert res.passed is False
    assert res.severity == "warning"
    assert res.status == "verdict"
    assert res.counter_example is not None
    assert "q4" in res.counter_example
    assert res.counter_example_data is not None
    assert res.counter_example_data["total_excess"] >= 1


def test_failure_hint_points_at_repeated_gate_not_ordering():
    res = check_irreducible_hook_excess(_single_ancilla_cycle((0, 1, 2, 3, 0, 1, 0, 2)))
    assert not res.passed
    assert res.severity == "warning"
    assert "q4" in res.counter_example
    assert res.hint is not None
    assert "same data qubit more than once" in res.hint
    assert "ordering" not in res.hint


def test_excess_with_unrecognized_gates_reports_partial_coverage():
    # The redundant CX schedule of
    # test_fails_on_redundant_cnot_creating_excess_irreducible_hooks (excess on
    # ancilla 4) plus a hook-vulnerable ISWAP cycle the heuristic cannot
    # analyze. The failing result must carry both the ordering hint and the
    # partial-coverage note naming the skipped gate.
    c = stim.Circuit("""
        R 4
        CX 0 4
        TICK
        CX 1 4
        TICK
        CX 2 4
        TICK
        CX 3 4
        TICK
        CX 0 4
        TICK
        CX 1 4
        TICK
        CX 0 4
        TICK
        CX 2 4
        TICK
        MR 4
        """ + _ISWAP_VULNERABLE_TAIL + "M 0 1 2 3 6 7 8 9\n")
    res = check_irreducible_hook_excess(c)
    assert res.passed is False
    assert res.severity == "warning"
    assert res.status == "verdict"
    assert res.hint is not None
    assert "same data qubit more than once" in res.hint
    assert "ISWAP" in res.hint
    assert res.counter_example_data is not None
    assert res.counter_example_data["ignored_entanglers"] == ["ISWAP"]


def test_fails_inside_repeat_block():
    c = stim.Circuit("""
        REPEAT 3 {
            R 4
            CX 0 4
            TICK
            CX 1 4
            TICK
            CX 2 4
            TICK
            CX 3 4
            TICK
            CX 0 4
            TICK
            CX 1 4
            TICK
            CX 0 4
            TICK
            CX 2 4
            TICK
            M 4
        }
        """)
    res = check_irreducible_hook_excess(c)
    assert res.passed is False
    assert res.severity == "warning"
    assert res.counter_example is not None
    assert "q4" in res.counter_example


def test_fails_when_data_qubits_also_have_initial_reset_and_final_readout():
    # Regression guard: initial R and final M on data qubits {0, 1, 2, 3}
    # must not classify data qubits as ancillas and silently zero out checks.
    c = stim.Circuit("""
        R 0 1 2 3 4
        CX 0 4
        TICK
        CX 1 4
        TICK
        CX 2 4
        TICK
        CX 3 4
        TICK
        CX 0 4
        TICK
        CX 1 4
        TICK
        CX 0 4
        TICK
        CX 2 4
        TICK
        MR 4
        M 0 1 2 3
        """)
    res = check_irreducible_hook_excess(c)
    assert res.passed is False
    assert res.severity == "warning"
    assert res.status == "verdict"
    assert res.counter_example is not None
    assert "q4" in res.counter_example
    assert res.counter_example_data is not None
    assert res.counter_example_data["cycles_checked"] == 1
    assert res.counter_example_data["total_excess"] == 1


def test_fails_on_flag_qubit_gadget_with_buggy_data_schedule():
    # Excluding flag qubit 5 must not hide genuine excess hooks on data qubits.
    c = stim.Circuit("""
        R 0 1 2 3 4 5
        CX 0 4
        TICK
        CX 4 5
        TICK
        CX 1 4
        TICK
        CX 2 4
        TICK
        CX 3 4
        TICK
        CX 0 4
        TICK
        CX 1 4
        TICK
        CX 0 4
        TICK
        CX 4 5
        TICK
        CX 2 4
        TICK
        MR 4 5
        M 0 1 2 3
        """)
    res = check_irreducible_hook_excess(c)
    assert res.passed is False
    assert res.severity == "warning"
    assert res.status == "verdict"
    assert res.counter_example is not None
    assert "q4" in res.counter_example
    assert res.counter_example_data is not None
    assert res.counter_example_data["cycles_checked"] == 1
    assert res.counter_example_data["total_excess"] == 1


# ---------------------------------------------------------------------------
# Hypothesis property-based tests
# ---------------------------------------------------------------------------


@st.composite
def _weight_and_data_order(draw):
    weight = draw(st.integers(min_value=4, max_value=8))
    order = draw(st.permutations(tuple(range(weight))))
    return weight, order


@given(case=_weight_and_data_order())
@settings(max_examples=20, deadline=None)
def test_single_pass_cycle_passes_in_every_order(
    case: tuple[int, tuple[int, ...]],
):
    # Pins the documented limitation: a single pass over distinct data qubits
    # is never flagged, whatever the order.
    w, order = case
    lines = [f"R {w}"]
    for d in order:
        lines.append(f"CX {d} {w}")
        lines.append("TICK")
    lines.append(f"M {w}")
    c = stim.Circuit("\n".join(lines))
    res = check_irreducible_hook_excess(c)
    assert res.passed is True
    assert res.severity == "warning"


@given(order=st.permutations((0, 1, 2, 3)))
@settings(max_examples=24, deadline=None)
def test_relabelled_redundant_weight4_schedule_is_flagged(
    order: tuple[int, ...],
):
    pattern = tuple(order[index] for index in (0, 1, 2, 3, 0, 1, 0, 2))
    lines = ["R 4"]
    for data_qubit in pattern:
        lines.extend((f"CX {data_qubit} 4", "TICK"))
    lines.append("M 4")
    circuit = stim.Circuit("\n".join(lines))

    result = check_irreducible_hook_excess(circuit)

    assert not result.passed
    assert result.status == "verdict"
    assert result.severity == "warning"
    assert result.counter_example is not None
    assert result.counter_example_data is not None
    assert result.counter_example_data["cycles_checked"] == 1
    assert result.counter_example_data["total_excess"] >= 1


def test_huge_repeat_is_inconclusive_without_flattening():
    # 10^8 iterations would exhaust memory if flattened; the instruction limit
    # shared with the experimental circuit checks returns inconclusive first.
    circuit = stim.Circuit(
        "R 0 1\nREPEAT 100000000 {\n  CX 0 1\n  TICK\n}\nM 0 1\nDETECTOR rec[-1] rec[-2]"
    )
    result = check_irreducible_hook_excess(circuit)
    assert result.status == "inconclusive"
    assert result.passed is False
    assert result.counter_example_data is not None
    assert result.counter_example_data["instruction_limit"] == 1_000_000


def test_fp003_encoder_network_mixed_axis_is_not_a_check_cycle():
    # Regression (false positive): q4 is a data qubit of an encoder ->
    # inverse-encoder network, acting as both CX control and CX target with
    # repeated partners. It is not a bare check ancilla and must not warn.
    c = stim.Circuit("""
        R 0 1 2 3 4
        CX 4 0 1 4 4 2 3 4
        CX 3 4 4 2 1 4 4 0
        M 0 1 2 3 4
        """)
    res = check_irreducible_hook_excess(c)
    assert res.passed and res.status == "verdict"
    assert res.hint is not None and "q4" in res.hint
    assert "control axis changes" in res.hint


def test_axis_tracked_through_single_qubit_cliffords():
    # CX 0 4 keeps X on q4; after H, CX 4 1 keeps Z = H X H: the same axis in
    # the cycle's frame. The duplicated gates must still warn.
    c = stim.Circuit("R 4\nCX 0 4\nH 4\nCX 4 1\nH 4\nCX 2 4 3 4 0 4 1 4 0 4 2 4\nM 4")
    res = check_irreducible_hook_excess(c)
    assert not res.passed
    assert res.counter_example_data["mixed_axis_cycles"] == 0


def test_mixed_axis_hint_deduplicates_repeat_qubits_and_appears_on_failure():
    c_rep = stim.Circuit("""
        R 0 1 2 3
        REPEAT 5 {
            R 4
            CX 4 0 1 4 4 2 3 4
            CX 3 4 4 2 1 4 4 0
            M 4
        }
        M 0 1 2 3
        """)
    res_pass = check_irreducible_hook_excess(c_rep)
    assert res_pass.passed and res_pass.hint is not None
    assert "5 weight->=4 cycle(s)" in res_pass.hint
    assert res_pass.hint.count("q4") == 1

    # Mixed-axis cycle on q4 + failing hook-excess cycle on q10: failing hint notes q4.
    c_both = stim.Circuit("""
        R 0 1 2 3 4 10
        CX 4 0 1 4 4 2 3 4
        CX 3 4 4 2 1 4 4 0
        CX 0 10 1 10 2 10 3 10 0 10 1 10 0 10 2 10
        M 0 1 2 3 4 10
        """)
    res_fail = check_irreducible_hook_excess(c_both)
    assert not res_fail.passed and res_fail.hint is not None
    assert res_fail.counter_example_data["mixed_axis_cycles"] == 1
    assert "q4" in res_fail.hint and "control axis changes" in res_fail.hint
