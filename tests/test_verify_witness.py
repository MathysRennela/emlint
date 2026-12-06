"""Acceptance tests for public witness verification."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest
import stim

import emlint
from emlint import WitnessResult, verify_witness
from emlint.frontends import from_stim_dem

_REPEAT_DEM = (
    "error(0.1) D0\n"
    "repeat 3 {\n"
    "  error(0.1) D0 D1\n"
    "  shift_detectors 1\n"
    "}\n"
    "error(0.1) D0 L0\n"
)


def _dem(text: str) -> emlint.ErrorModel:
    return from_stim_dem(stim.DetectorErrorModel(text))


def test_public_exports() -> None:
    assert "verify_witness" in emlint.__all__
    assert "WitnessResult" in emlint.__all__


def test_verify_witness_genuine() -> None:
    model = _dem("error(0.1) D0\nerror(0.1) D0 L0\n")
    result = verify_witness(model, [1, 0])
    assert isinstance(result, WitnessResult)
    assert result.is_logical and result.input_valid
    assert result.indices == (0, 1)
    assert result.detector_xor == ()
    assert result.observable_xor == (0,)
    assert result.weight == 2


def test_verify_witness_empty_observable_is_not_logical() -> None:
    model = _dem("error(0.1) D0\nerror(0.1) D0\n")
    result = verify_witness(model, [0, 1])
    assert result.input_valid and not result.is_logical
    assert result.detector_xor == () and result.observable_xor == ()
    assert result.reason is not None and "observable XOR is empty" in result.reason


def test_verify_witness_non_empty_detector_xor() -> None:
    model = _dem("error(0.1) D0\nerror(0.1) D1 L0\n")
    result = verify_witness(model, [0, 1])
    assert result.input_valid and not result.is_logical
    assert result.detector_xor == (0, 1)
    assert result.observable_xor == (0,)
    assert result.reason is not None and "detector XOR is non-empty" in result.reason


@pytest.mark.parametrize(
    ("indices", "reason"),
    [
        ([0, 0], "repeated"),
        ([0, 2], "out of range"),
        ([-1], "out of range"),
        ([True], "boolean"),
        ([], "no indices"),
        ([0.0], "not an integer"),
        ("0", "sequence of int"),
    ],
)
def test_verify_witness_invalid_input(indices: Any, reason: str) -> None:
    model = _dem("error(0.1) D0\nerror(0.1) D0 L0\n")
    result = verify_witness(model, indices)
    assert not result.input_valid and not result.is_logical
    assert result.reason is not None and reason in result.reason
    assert result.indices == () and result.detector_xor == ()


def test_verify_witness_repeat_model_uses_flattened_order() -> None:
    model = _dem(_REPEAT_DEM)
    result = verify_witness(model, [0, 1, 2, 3, 4])
    assert result.is_logical
    assert result.observable_xor == (0,)
    assert not verify_witness(model, [0, 4]).is_logical


def _run_emlint_cli(args: list[str]) -> tuple[int, dict[str, Any]]:
    proc = subprocess.run(
        [sys.executable, "-m", "emlint.cli", *args],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode, json.loads(proc.stdout)


@pytest.mark.parametrize(
    ("indices", "code", "status"),
    [
        ("0,1", 0, "logical_fault"),
        ("0,2", 1, "not_a_witness"),
        ("0,0", 3, "invalid_input"),
        ("7", 3, "invalid_input"),
        ("a", 3, "invalid_input"),
        ("0,,1", 3, "invalid_input"),
    ],
)
def test_verify_witness_cli_exit_codes(
    tmp_path: Path, indices: str, code: int, status: str
) -> None:
    dem_path = tmp_path / "m.dem"
    dem_path.write_text("error(0.1) D0\nerror(0.1) D0 L0\nerror(0.1) D1\n")
    got, out = _run_emlint_cli(["verify-witness", str(dem_path), indices])
    assert got == code
    assert out["status"] == status
    assert "flattened" in out["index_convention"]


def test_verify_witness_cli_unreadable_file(tmp_path: Path) -> None:
    got, out = _run_emlint_cli(["verify-witness", str(tmp_path / "missing.dem"), "0"])
    assert got == 3
    assert out["status"] == "invalid_input"


def test_verify_witness_cli_stim_circuit(tmp_path: Path) -> None:
    circuit = stim.Circuit.generated(
        "repetition_code:memory",
        distance=3,
        rounds=2,
        after_clifford_depolarization=1e-3,
    )
    stim_path = tmp_path / "rep.stim"
    stim_path.write_text(str(circuit))
    from emlint.checks import check_distance

    dem = circuit.detector_error_model(decompose_errors=True)
    model = from_stim_dem(dem)
    r = check_distance(model, expected_distance=10)
    indices = ",".join(str(i) for i in r.counter_example_data["witness_indices"])
    got, out = _run_emlint_cli(
        ["verify-witness", "--decompose-errors", str(stim_path), indices]
    )
    assert got == 0
    assert out["status"] == "logical_fault"


def test_verify_witness_cli_text_format_and_bad_args(tmp_path: Path) -> None:
    dem_path = tmp_path / "m.dem"
    dem_path.write_text("error(0.1) D0\nerror(0.1) D0 L0\nerror(0.1) D1\n")

    proc_ok = subprocess.run(
        [
            sys.executable,
            "-m",
            "emlint.cli",
            "verify-witness",
            str(dem_path),
            "0,1",
            "--format",
            "text",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_ok.returncode == 0
    assert "logical_fault: weight=2" in proc_ok.stdout

    proc_not = subprocess.run(
        [
            sys.executable,
            "-m",
            "emlint.cli",
            "verify-witness",
            str(dem_path),
            "0,2",
            "--format",
            "text",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_not.returncode == 1
    assert "not_a_witness:" in proc_not.stdout

    proc_bad = subprocess.run(
        [
            sys.executable,
            "-m",
            "emlint.cli",
            "verify-witness",
            str(dem_path),
            "bad",
            "--format",
            "text",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_bad.returncode == 3
    assert "invalid_input:" in proc_bad.stderr

    proc_missing_arg = subprocess.run(
        [sys.executable, "-m", "emlint.cli", "verify-witness", str(dem_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_missing_arg.returncode == 3


def test_verify_witness_accepts_stim_dem() -> None:
    dem = stim.DetectorErrorModel("error(0.1) D0\nerror(0.1) D0 L0\n")
    result = verify_witness(dem, [0, 1])
    assert result.is_logical and result.input_valid
    assert result.indices == (0, 1)


def test_verify_witness_rejects_unsupported_model_type() -> None:
    with pytest.raises(TypeError, match="Unsupported model type str"):
        verify_witness("error(0.1) D0 L0", [0])  # type: ignore[arg-type]


class _IndexLike:
    def __init__(self, value: int) -> None:
        self.value = value

    def __index__(self) -> int:
        return self.value


def test_verify_witness_accepts_index_protocol_integers() -> None:
    model = _dem("error(0.1) D0\nerror(0.1) D0 L0\n")
    result = verify_witness(model, [_IndexLike(1), _IndexLike(0)])  # type: ignore[list-item]
    assert result.is_logical and result.input_valid
    assert result.indices == (0, 1)
    assert all(type(i) is int for i in result.indices)


def test_verify_witness_accepts_numpy_integers() -> None:
    np = pytest.importorskip("numpy")
    model = _dem("error(0.1) D0\nerror(0.1) D0 L0\n")
    result = verify_witness(model, [np.int64(1), np.int32(0)])
    assert result.is_logical and result.input_valid
    assert result.indices == (0, 1)
    assert all(type(i) is int for i in result.indices)
    json.dumps(result.indices)  # plain ints, JSON-serializable
    bad = verify_witness(model, [np.bool_(True)])
    assert not bad.input_valid
    assert not verify_witness(model, [np.float64(0.0)]).input_valid


def test_verify_witness_cli_malformed_dem_is_invalid_input(tmp_path: Path) -> None:
    dem_path = tmp_path / "bad.dem"
    dem_path.write_text("garbage(\n")
    got, out = _run_emlint_cli(["verify-witness", str(dem_path), "0"])
    assert got == 3
    assert out["status"] == "invalid_input"
    assert "cannot load model" in out["error"]


def test_verify_witness_cli_malformed_circuit_is_invalid_input(
    tmp_path: Path,
) -> None:
    stim_path = tmp_path / "bad.stim"
    stim_path.write_text("garbage(\n")
    got, out = _run_emlint_cli(["verify-witness", str(stim_path), "0"])
    assert got == 3
    assert out["status"] == "invalid_input"


def _run_text(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "emlint.cli",
            "verify-witness",
            *args,
            "--format",
            "text",
        ],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize("indices", ["0,0", "7", "bad"])
def test_verify_witness_cli_text_invalid_input_goes_to_stderr(
    tmp_path: Path, indices: str
) -> None:
    dem_path = tmp_path / "m.dem"
    dem_path.write_text("error(0.1) D0\nerror(0.1) D0 L0\nerror(0.1) D1\n")
    proc = _run_text([str(dem_path), indices])
    assert proc.returncode == 3
    assert proc.stdout == ""
    assert proc.stderr.startswith("invalid_input:")


def test_verify_witness_cli_text_malformed_dem_goes_to_stderr(tmp_path: Path) -> None:
    dem_path = tmp_path / "bad.dem"
    dem_path.write_text("garbage(\n")
    proc = _run_text([str(dem_path), "0"])
    assert proc.returncode == 3
    assert proc.stdout == ""
    assert "Traceback" not in proc.stderr
    assert proc.stderr.startswith("invalid_input: cannot load model")


def test_verify_witness_cli_decompose_errors_rejected_for_dem(tmp_path: Path) -> None:
    dem_path = tmp_path / "m.dem"
    dem_path.write_text("error(0.1) D0\nerror(0.1) D0 L0\n")
    got, out = _run_emlint_cli(
        ["verify-witness", "--decompose-errors", str(dem_path), "0,1"]
    )
    assert got == 3
    assert out["status"] == "invalid_input"
    assert "--decompose-errors" in out["error"]


def test_verify_witness_cli_stim_suffix_is_case_insensitive(tmp_path: Path) -> None:
    circuit = stim.Circuit("X_ERROR(0.1) 0\nM 0\nDETECTOR rec[-1]\n")
    stim_path = tmp_path / "c.STIM"
    stim_path.write_text(str(circuit))
    got, out = _run_emlint_cli(
        ["verify-witness", "--decompose-errors", str(stim_path), "0"]
    )
    assert got == 1
    assert out["status"] == "not_a_witness"


def test_distance_revalidation_agrees_with_verify_witness() -> None:
    """``check_distance`` re-validates through the same rules as the public
    verifier (one implementation, maintainer decision 2026-12-05), so the two
    give the same answer on every index set, valid or not."""
    import itertools

    from emlint.checks.distance import _distance_search_model, _revalidate_witness

    model = from_stim_dem(
        stim.DetectorErrorModel(
            "error(0.1) D0\nerror(0.1) D0 L0\nerror(0.2) D1\nerror(0.2) D1 L0\n"
            "error(0.3) L0"
        )
    )
    flat = _distance_search_model(model).flattened()
    cases: list[list[Any]] = [
        list(c) for r in (1, 2, 3) for c in itertools.combinations(range(5), r)
    ]
    cases += [[], [0, 0], [5], [-1], [True], [1.0]]
    for indices in cases:
        public = verify_witness(model, indices)
        ok, dets, obs, ordered = _revalidate_witness(flat, indices)
        assert ok is public.is_logical, indices
        if public.input_valid:
            assert (tuple(dets), tuple(obs), tuple(ordered)) == (
                public.detector_xor,
                public.observable_xor,
                public.indices,
            ), indices
        else:
            assert (ok, dets, obs, ordered) == (False, [], [], []), indices


def test_distance_revalidation_rejects_a_mechanism_outside_0_1() -> None:
    """A mechanism whose probability is not in (0, 1] is not a fault, for the
    check's re-validation as for ``verify_witness``."""
    from emlint.checks.distance import _revalidate_witness
    from emlint.model import ErrorMechanism

    flat = [ErrorMechanism(float("nan"), frozenset(), frozenset({0}))]
    assert _revalidate_witness(flat, [0]) == (False, [], [], [])
