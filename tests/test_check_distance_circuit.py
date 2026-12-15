"""Production tests for circuit-input mode of ``distance`` (``emlint.circuits.distance``)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import hypothesis.strategies as st
import pytest
import stim
from hypothesis import given, settings

from emlint.circuits import check_distance, from_circuit
from emlint.circuits.distance import _distance_hook_culprits
from helpers import assert_failed


def _surface(d: int, rounds: int | None = None) -> stim.Circuit:
    return stim.Circuit.generated(
        "surface_code:rotated_memory_z",
        distance=d,
        rounds=d if rounds is None else rounds,
        after_clifford_depolarization=0.001,
    )


def _bad_cnot_surface(d: int) -> stim.Circuit:
    def _transform(block: stim.Circuit) -> stim.Circuit:
        cx_pos = [
            i
            for i, inst in enumerate(block)
            if isinstance(inst, stim.CircuitInstruction) and inst.name == "CX"
        ]
        items = list(block)
        if len(cx_pos) >= 4:
            items[cx_pos[1]], items[cx_pos[2]] = items[cx_pos[2]], items[cx_pos[1]]
        out = stim.Circuit()
        for inst in items:
            if isinstance(inst, stim.CircuitRepeatBlock):
                out.append(
                    stim.CircuitRepeatBlock(
                        inst.repeat_count, _transform(inst.body_copy())
                    )
                )
            else:
                out.append(inst)
        return out

    return _transform(_surface(d))


# ---------------------------------------------------------------------------
# Passing cases (non-refuting / skipped / inconclusive — never certifies pass)
# ---------------------------------------------------------------------------


def test_clean_circuit_at_declared_distance_is_inconclusive_never_pass() -> None:
    result = check_distance(_surface(3), expected_distance=3)
    assert not result.passed
    assert result.name == "distance"
    assert result.rule_id == "DEM014"
    assert result.severity == "error"
    assert result.status == "inconclusive"
    assert result.counter_example_data["input"] == "circuit"
    assert result.counter_example_data["certified_pass_excluded"] is True


def test_missing_or_invalid_arguments_skip() -> None:
    c = _surface(3)
    r_none = check_distance(c)
    assert r_none.status == "skipped"
    assert r_none.rule_id == "DEM014"
    assert "expected_distance" in r_none.message

    r_bad_tb = check_distance(c, expected_distance=3, time_budget_s=0)
    assert r_bad_tb.status == "skipped"
    assert "time_budget_s" in r_bad_tb.message

    r_bad_amb = check_distance(
        c, expected_distance=3, report_ambiguity="yes"  # type: ignore[arg-type]
    )
    assert r_bad_amb.status == "skipped"
    assert "report_ambiguity" in r_bad_amb.message

    r_not_circuit = check_distance(123, expected_distance=3)
    assert r_not_circuit.status == "skipped"
    assert "stim.Circuit" in r_not_circuit.message


def test_expansion_guard_returns_inconclusive_without_flattening() -> None:
    huge = stim.Circuit.generated(
        "repetition_code:memory",
        distance=3,
        rounds=200_000,
        after_clifford_depolarization=0.001,
    )
    result = check_distance(huge, expected_distance=3, time_budget_s=1.0)
    assert not result.passed
    assert result.status == "inconclusive"
    assert result.severity == "error"
    assert result.rule_id == "DEM014"
    assert result.counter_example is not None
    assert result.counter_example_data["instruction_limit"] == 1_000_000
    assert result.counter_example_data["certified_pass_excluded"] is True


def test_approximate_disjoint_errors_withholds_refutation() -> None:
    ctx = from_circuit(_bad_cnot_surface(3), approximate_disjoint_errors=True)
    result = check_distance(ctx, expected_distance=3)
    assert not result.passed
    assert result.status == "inconclusive"
    assert result.rule_id == "DEM014"
    assert "approximate_disjoint_errors" in result.message
    assert "circuit_refutation_withheld" in result.counter_example_data


def test_tight_time_budget_returns_inconclusive_exhausted() -> None:
    result = check_distance(
        _surface(7, rounds=20), expected_distance=7, time_budget_s=1e-6
    )
    assert not result.passed
    assert result.status == "inconclusive"
    assert result.rule_id == "DEM014"
    assert result.counter_example_data["time_budget_exhausted"] is True
    assert result.counter_example_data["certified_pass_excluded"] is True


# ---------------------------------------------------------------------------
# Failing cases
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("d,expected_weight", [(3, 2), (5, 3)])
def test_bad_cnot_surface_code_refutes_with_circuit_locations_and_hooks(
    d: int, expected_weight: int
) -> None:
    result = assert_failed(
        check_distance(_bad_cnot_surface(d), expected_distance=d, time_budget_s=30.0)
    )
    assert result.status == "verdict"
    assert result.severity == "error"
    assert result.rule_id == "DEM014"
    assert "Circuit distance below declared code distance" in result.message
    assert result.counter_example_data["distance"] == expected_weight
    assert (
        len(result.counter_example_data["circuit_witness_locations"]) == expected_weight
    )
    assert result.counter_example_data["hooks"]
    assert "Circuit fault locations:" in result.counter_example
    assert "Hook culprit(s): ancilla q" in result.counter_example


def test_hook_culprits_respect_expired_deadline_and_expansion_limit() -> None:
    bad = _bad_cnot_surface(3)
    ctx = from_circuit(bad, decompose_errors=True)
    assert ctx.model is not None
    sample_mech = ctx.model.flattened()[0]

    hooks, reason = _distance_hook_culprits(bad, [sample_mech], deadline=0.0)
    assert hooks == []
    assert reason == "time_budget_exhausted"

    huge = stim.Circuit.generated(
        "repetition_code:memory",
        distance=3,
        rounds=200_000,
        after_clifford_depolarization=0.001,
    )
    hooks_huge, reason_huge = _distance_hook_culprits(huge, [sample_mech])
    assert hooks_huge == []
    assert reason_huge == "expansion_limit"


def test_cli_circuit_mode_distance_routes_refutation_and_hooks(tmp_path: Path) -> None:
    bad_path = tmp_path / "bad_d3.stim"
    bad_path.write_text(str(_bad_cnot_surface(3)) + "\n", encoding="utf-8")

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "emlint.cli",
            "check",
            str(bad_path),
            "--circuit",
            "--only",
            "distance",
            "--context",
            "expected_distance=3",
            "--format",
            "json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1, proc.stderr
    payload = json.loads(proc.stdout)
    dist_results = [r for r in payload["results"] if r["name"] == "distance"]
    assert len(dist_results) == 1
    dist = dist_results[0]
    assert dist["rule_id"] == "DEM014"
    assert dist["passed"] is False
    assert dist["status"] == "verdict"
    assert dist["severity"] == "error"
    data = dist["counter_example_data"]
    assert data["input"] == "circuit"
    assert data["distance"] == 2
    assert len(data["circuit_witness_locations"]) == 2
    assert data["hooks"]


def test_cli_circuit_mode_distance_withholds_under_approximate_disjoint_errors(
    tmp_path: Path,
) -> None:
    bad_path = tmp_path / "bad_d3.stim"
    bad_path.write_text(str(_bad_cnot_surface(3)) + "\n", encoding="utf-8")

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "emlint.cli",
            "check",
            str(bad_path),
            "--circuit",
            "--only",
            "distance",
            "--context",
            "expected_distance=3",
            "--dem-option",
            "approximate_disjoint_errors=true",
            "--format",
            "json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 2, proc.stderr
    payload = json.loads(proc.stdout)
    dist = next(r for r in payload["results"] if r["name"] == "distance")
    assert dist["status"] == "inconclusive"
    assert "circuit_refutation_withheld" in dist["counter_example_data"]


def test_mutually_exclusive_pauli_channel_branches_are_withheld() -> None:
    """Two mutually exclusive branches of PAULI_CHANNEL_1(1e-8, 0, 1e-8) cannot
    co-occur in one shot (p_Y = 0), so true fault distance is 3, not 2."""
    circuit = stim.Circuit("""
        RX 0 1 2 3 4
        MPP Y0*Y1
        PAULI_CHANNEL_1(1e-8, 0.0, 1e-8) 0
        MPP Y0*Y1
        DETECTOR rec[-2] rec[-1]
        Z_ERROR(0.01) 2
        Z_ERROR(0.01) 3
        Z_ERROR(0.01) 4
        MPP X2*X3
        DETECTOR rec[-1]
        MPP X3*X4
        DETECTOR rec[-1]
        MPP X0*X1*X2*X3*X4
        OBSERVABLE_INCLUDE(0) rec[-1]
        """)
    result = check_distance(circuit, expected_distance=3)
    assert result.status == "inconclusive"
    assert not result.passed
    assert (
        "mutually exclusive"
        in result.counter_example_data["circuit_refutation_withheld"]
    )


def test_cancelling_rate_one_repeat_does_not_skew_witness_locations() -> None:
    """_semantic_view cancels paired rate-1 lines; circuit confirmation must
    index the same filtered model so it attributes qubit 1 (L0), not qubit 0."""
    circuit = stim.Circuit("""
        R 0 1
        REPEAT 2 {
            X_ERROR(1.0) 0
        }
        X_ERROR(0.01) 1
        M 0 1
        DETECTOR rec[-2]
        OBSERVABLE_INCLUDE(0) rec[-1]
        """)
    result = check_distance(circuit, expected_distance=2)
    assert result.status == "verdict"
    assert not result.passed
    assert result.counter_example_data["dem_decomposed"] is False
    assert result.counter_example_data["circuit_witness_locations"] == [
        "X1 at X_ERROR (tick 0)"
    ]


def test_cancelling_rate_one_context_cannot_bypass_circuit_confirmation() -> None:
    from emlint.circuits.context import CircuitContext
    from emlint.frontends import from_stim_dem

    circuit = stim.Circuit("""
        R 0 1
        X_ERROR(1.0) 0
        M 0 1
        DETECTOR rec[-2]
        OBSERVABLE_INCLUDE(0) rec[-1]
        """)
    fake_dem = stim.DetectorErrorModel("error(1) D0\nerror(1) D0\nerror(0.01) L0")
    ctx = CircuitContext(circuit=circuit, model=from_stim_dem(fake_dem), dem=fake_dem)
    result = check_distance(ctx, expected_distance=2)
    assert result.status == "inconclusive"
    assert not result.passed
    assert "circuit_refutation_withheld" in result.counter_example_data


def test_failed_lowering_circuit_context_skips_instead_of_relowering() -> None:
    undecomposable = stim.Circuit("""
        R 0 1 2
        X_ERROR(0.01) 0
        CX 0 1 0 2
        M 0 1 2
        DETECTOR rec[-3]
        DETECTOR rec[-2]
        DETECTOR rec[-1]
        OBSERVABLE_INCLUDE(0) rec[-1]
        """)
    ctx = from_circuit(undecomposable, decompose_errors=True)
    assert ctx.model is None and ctx.dem_error is not None
    result = check_distance(ctx, expected_distance=2)
    assert result.status == "skipped"
    assert not result.passed
    assert result.counter_example_data["dem_error"] == ctx.dem_error


def test_decomposed_circuit_context_is_withheld() -> None:
    ctx = from_circuit(_bad_cnot_surface(3), decompose_errors=True)
    result = check_distance(ctx, expected_distance=3)
    assert result.status == "inconclusive"
    assert not result.passed
    assert result.counter_example_data["dem_decomposed"] is True
    assert (
        "decompose_errors" in result.counter_example_data["circuit_refutation_withheld"]
    )


def test_cli_circuit_distance_without_expected_distance_is_skipped(
    tmp_path: Path,
) -> None:
    rep_path = tmp_path / "rep3.stim"
    rep_path.write_text(
        str(
            stim.Circuit.generated(
                "repetition_code:memory",
                distance=3,
                rounds=2,
                after_clifford_depolarization=0.001,
            )
        )
        + "\n",
        encoding="utf-8",
    )
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "emlint.cli",
            "check",
            str(rep_path),
            "--circuit",
            "--only",
            "distance",
            "--format",
            "json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    dist = next(r for r in payload["results"] if r["name"] == "distance")
    assert dist["status"] == "skipped"
    assert dist["passed"] is False


def test_cli_circuit_distance_withholds_under_decompose_errors(tmp_path: Path) -> None:
    bad_path = tmp_path / "bad_d3.stim"
    bad_path.write_text(str(_bad_cnot_surface(3)) + "\n", encoding="utf-8")
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "emlint.cli",
            "check",
            str(bad_path),
            "--circuit",
            "--only",
            "distance",
            "--context",
            "expected_distance=3",
            "--dem-option",
            "decompose_errors=true",
            "--format",
            "json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 2, proc.stderr
    payload = json.loads(proc.stdout)
    dist = next(r for r in payload["results"] if r["name"] == "distance")
    assert dist["status"] == "inconclusive"
    assert dist["passed"] is False
    assert dist["counter_example_data"]["dem_decomposed"] is True
    assert (
        "decompose_errors"
        in dist["counter_example_data"]["circuit_refutation_withheld"]
    )


def test_cli_circuit_distance_expansion_guard_still_reports_the_lowered_dem(
    tmp_path: Path,
) -> None:
    big_path = tmp_path / "huge.stim"
    big_path.write_text(
        "R 0\nREPEAT 250001 {\n  X_ERROR(0.01) 0\n  M 0\n  R 0\n  DETECTOR rec[-1]\n}\n",
        encoding="utf-8",
    )
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "emlint.cli",
            "check",
            str(big_path),
            "--circuit",
            "--only",
            "distance",
            "--context",
            "expected_distance=3",
            "--format",
            "json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 2, proc.stderr
    payload = json.loads(proc.stdout)
    dist = next(r for r in payload["results"] if r["name"] == "distance")
    assert dist["status"] == "inconclusive"
    # The guard bounds the distance search, not the lowering: the summary
    # reports the lowered DEM, never a lowering failure that did not happen.
    assert payload["subject"]["num_detectors"] == 250001
    assert payload["context"]["dem_buildable"] is True


def _run_circuit_distance(path: Path, *extra: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "emlint.cli",
            "check",
            str(path),
            "--circuit",
            "--only",
            "distance",
            *extra,
            "--format",
            "json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def test_cli_circuit_distance_on_an_unlowerable_circuit_exits_1(
    tmp_path: Path,
) -> None:
    path = tmp_path / "nondet.stim"
    path.write_text("H 0\nM 0\nDETECTOR rec[-1]\nOBSERVABLE_INCLUDE(0) rec[-1]\n")
    proc = _run_circuit_distance(path, "--context", "expected_distance=3")
    assert proc.returncode == 1, proc.stderr
    payload = json.loads(proc.stdout)
    by_name = {r["name"]: r for r in payload["results"]}
    assert by_name["circuit_dem_lowering"]["passed"] is False
    assert by_name["circuit_dem_lowering"]["severity"] == "error"
    assert payload["context"]["dem_buildable"] is False


def test_cli_circuit_distance_without_target_reports_a_buildable_dem(
    tmp_path: Path,
) -> None:
    circuit = stim.Circuit.generated(
        "repetition_code:memory",
        distance=3,
        rounds=2,
        after_clifford_depolarization=0.01,
    )
    path = tmp_path / "rep3.stim"
    path.write_text(str(circuit))
    proc = _run_circuit_distance(path)
    payload = json.loads(proc.stdout)
    dist = next(r for r in payload["results"] if r["name"] == "distance")
    assert dist["status"] == "skipped"
    assert payload["context"]["dem_buildable"] is True
    assert payload["subject"]["num_detectors"] == circuit.num_detectors


# ---------------------------------------------------------------------------
# Hypothesis: property-based tests
# ---------------------------------------------------------------------------


@settings(max_examples=12, deadline=None)
@given(
    d=st.integers(min_value=2, max_value=4),
    target=st.integers(min_value=1, max_value=6),
)
def test_circuit_distance_never_certifies_pass(d: int, target: int) -> None:
    circuit = stim.Circuit.generated(
        "repetition_code:memory",
        distance=d,
        rounds=2,
        after_clifford_depolarization=0.001,
    )
    result = check_distance(circuit, expected_distance=target)
    assert not result.passed
    assert result.rule_id == "DEM014"
    if target > d:
        assert result.status == "verdict"
        assert result.counter_example_data["distance"] == d
        assert len(result.counter_example_data["circuit_witness_locations"]) == d
    else:
        assert result.status == "inconclusive"


@settings(max_examples=12, deadline=None)
@given(bad_budget=st.floats(max_value=0.0, allow_nan=False, allow_infinity=True))
def test_nonpositive_time_budget_always_skips(bad_budget: float) -> None:
    result = check_distance(
        stim.Circuit("R 0\nM 0\nOBSERVABLE_INCLUDE(0) rec[-1]"),
        expected_distance=2,
        time_budget_s=bad_budget,
    )
    assert not result.passed
    assert result.status == "skipped"
    assert result.rule_id == "DEM014"
