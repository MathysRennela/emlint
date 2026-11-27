"""Tests for ``emlint.sinter`` optional pre-flight wrapper (#169)."""

from __future__ import annotations

from dataclasses import dataclass
import subprocess
import sys

import pytest
import stim

from emlint.sinter import TaskPreflightResult, assert_tasks_valid, preflight_tasks


@dataclass
class _MockTask:
    circuit: stim.Circuit | None = None
    detector_error_model: stim.DetectorErrorModel | None = None
    json_metadata: dict[str, object] | None = None


def _clean_circuit() -> stim.Circuit:
    return stim.Circuit.generated(
        "repetition_code:memory",
        distance=3,
        rounds=3,
        after_clifford_depolarization=0.001,
        before_measure_flip_probability=0.001,
        after_reset_flip_probability=0.001,
    )


# ---------------------------------------------------------------------------
# Passing cases
# ---------------------------------------------------------------------------


def test_preflight_tasks_passes_valid_dem_and_circuit_tasks() -> None:
    circuit = _clean_circuit()
    dem = circuit.detector_error_model(decompose_errors=True)
    tasks = [
        _MockTask(detector_error_model=dem, json_metadata={"d": 3, "kind": "dem"}),
        _MockTask(circuit=circuit, json_metadata={"d": 3, "kind": "circuit"}),
    ]
    outcomes = assert_tasks_valid(
        tasks,
        dem_options={"decompose_errors": True},
        allow_warnings=True,
    )
    assert len(outcomes) == 2
    assert all(isinstance(o, TaskPreflightResult) and o.passed for o in outcomes)
    assert all(o.report is not None and o.error is None for o in outcomes)


def test_preflight_tasks_works_with_real_sinter_task() -> None:
    sinter = pytest.importorskip("sinter")
    circuit = _clean_circuit()
    task = sinter.Task(
        circuit=circuit,
        json_metadata={"code": "rep", "d": 3},
    )
    outcomes = assert_tasks_valid(
        [task],
        dem_options={"decompose_errors": True},
        allow_warnings=True,
    )
    assert len(outcomes) == 1
    assert outcomes[0].passed


# ---------------------------------------------------------------------------
# Failing cases
# ---------------------------------------------------------------------------


def test_preflight_tasks_flags_failing_dem_and_raises() -> None:
    bad_dem = stim.DetectorErrorModel("detector D0\nerror(0.01) L0\n")
    tasks = [_MockTask(detector_error_model=bad_dem, json_metadata={"id": "bad"})]
    outcomes = preflight_tasks(tasks)
    assert len(outcomes) == 1
    assert not outcomes[0].passed
    assert outcomes[0].report is not None
    assert outcomes[0].report.has_errors()

    with pytest.raises(AssertionError, match="detectability"):
        assert_tasks_valid(tasks)


def test_preflight_tasks_flags_uncompilable_circuit() -> None:
    bad_circuit = stim.Circuit("H 0\nM 0\nDETECTOR rec[-1]\n")
    tasks = [_MockTask(circuit=bad_circuit, json_metadata={"id": "nondet"})]
    outcomes = preflight_tasks(tasks)
    assert not outcomes[0].passed
    assert outcomes[0].error is not None
    assert "failed to compile" in outcomes[0].error

    with pytest.raises(AssertionError, match="failed to compile"):
        assert_tasks_valid(tasks)


def test_preflight_tasks_flags_empty_task_never_silent_skip() -> None:
    tasks = [_MockTask(json_metadata={"id": "empty"})]
    outcomes = preflight_tasks(tasks)
    assert not outcomes[0].passed
    assert outcomes[0].error is not None
    assert "neither detector_error_model nor circuit" in outcomes[0].error

    with pytest.raises(
        AssertionError, match="neither detector_error_model nor circuit"
    ):
        assert_tasks_valid(tasks)


def test_preflight_tasks_allow_warnings_controls_warning_gate() -> None:
    warn_dem = stim.DetectorErrorModel(
        "detector D0\nerror(0.01) D0 L0\nerror(0.02) D0 L0\n"
    )
    tasks = [_MockTask(detector_error_model=warn_dem)]
    with pytest.raises(AssertionError, match="duplicates"):
        assert_tasks_valid(tasks)
    outcomes = assert_tasks_valid(tasks, allow_warnings=True)
    assert outcomes[0].passed


# ---------------------------------------------------------------------------
# Import isolation (core emlint must never depend on sinter)
# ---------------------------------------------------------------------------


def test_core_import_does_not_require_sinter() -> None:
    code = "\n".join(
        [
            "import sys, types",
            "sys.modules['sinter'] = None",
            "import emlint, emlint.sinter, stim",
            "t = types.SimpleNamespace(detector_error_model=stim.DetectorErrorModel('detector D0\\nerror(0.01) D0 L0\\n'))",
            "res = emlint.sinter.assert_tasks_valid([t])",
            "assert len(res) == 1 and res[0].passed",
        ]
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
