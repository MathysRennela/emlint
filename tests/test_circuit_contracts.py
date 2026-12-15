"""``--circuit-contracts``: the intent circuit checks are reachable from the CLI.

The file declares, per check, the keyword arguments the Python API takes
(``emlint/circuits/contracts.py``). Every invalid or unused declaration is a
configuration error (exit 3), never a silent skip.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys

import pytest
import stim

from emlint.circuits import check_fault_propagation_weight
from emlint.circuits.contracts import load_circuit_contracts, parse_circuit_contracts
from emlint.cli import main

P = 0.001
NOISE_OK = f"""
[noise_model_intent.expected_noise]
2q = [["DEPOLARIZE2", {P}]]
1q = [["DEPOLARIZE1", {P}]]
meas = [["FLIP", {P}]]
reset = [["FLIP", {P}]]
before_round = [["DEPOLARIZE1", {P}]]
"""


def _run(args: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    old, sys.argv = sys.argv, ["emlint", *args]
    code = 0
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            main()
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 0
    finally:
        sys.argv = old
    return code, out.getvalue(), err.getvalue()


def _files(tmp_path, circuit: str, contracts: str, suffix: str = ".toml"):
    c = tmp_path / "c.stim"
    c.write_text(circuit, encoding="utf-8")
    k = tmp_path / f"contracts{suffix}"
    k.write_text(contracts, encoding="utf-8")
    return str(c), str(k)


def _result(stdout: str, name: str) -> dict:
    return next(r for r in json.loads(stdout)["results"] if r["name"] == name)


def _memory(p: float = P) -> str:
    return str(
        stim.Circuit.generated(
            "repetition_code:memory",
            distance=3,
            rounds=2,
            after_clifford_depolarization=p,
            before_round_data_depolarization=p,
            before_measure_flip_probability=p,
            after_reset_flip_probability=p,
        )
    )


def test_noise_model_intent_runs_from_the_cli(tmp_path):
    circuit, contracts = _files(tmp_path, _memory(), NOISE_OK)
    args = ["check", "--circuit", circuit, "--only", "noise_model_intent"]
    code, out, _ = _run([*args, "--circuit-contracts", contracts, "--format", "json"])
    assert code == 0
    assert _result(out, "noise_model_intent")["status"] == "verdict"
    # Without the file the check is skipped, as before.
    code, out, _ = _run([*args, "--format", "json"])
    assert _result(out, "noise_model_intent")["status"] == "skipped"


def test_noise_model_intent_catches_a_rate_mismatch(tmp_path):
    circuit, contracts = _files(tmp_path, _memory(2 * P), NOISE_OK)
    code, out, _ = _run(
        [
            "check",
            "--circuit",
            circuit,
            "--only",
            "noise_model_intent",
            "--circuit-contracts",
            contracts,
            "--format",
            "json",
        ]
    )
    result = _result(out, "noise_model_intent")
    assert (code, result["status"], result["passed"]) == (2, "verdict", False)


@pytest.mark.parametrize("output, passed, code", [("X0*X1", True, 0), ("X0", False, 1)])
def test_logical_action_runs_from_the_cli(tmp_path, output, passed, code):
    contracts = f'[logical_action.declared_action]\nX0 = "{output}"\n'
    circuit, path = _files(tmp_path, "CX 0 1\n", contracts)
    got, out, _ = _run(
        [
            "check",
            "--circuit",
            circuit,
            "--only",
            "logical_action",
            "--circuit-contracts",
            path,
            "--format",
            "json",
        ]
    )
    result = _result(out, "logical_action")
    assert (got, result["status"], result["passed"]) == (code, "verdict", passed)


@pytest.mark.parametrize("max_weight, passed", [(0, False), (1, True)])
def test_fault_propagation_weight_runs_from_the_cli(tmp_path, max_weight, passed):
    contracts = json.dumps(
        {
            "fault_propagation_weight": {
                "gadget_contract": {"data_qubits": [0, 1], "max_weight": max_weight}
            }
        }
    )
    circuit, path = _files(
        tmp_path, "R 0 1\nX_ERROR(0.01) 0\nM 0 1\n", contracts, ".json"
    )
    _, out, _ = _run(
        [
            "check",
            "--circuit",
            circuit,
            "--only",
            "fault_propagation_weight",
            "--circuit-contracts",
            path,
            "--format",
            "json",
        ]
    )
    result = _result(out, "fault_propagation_weight")
    assert (result["status"], result["passed"]) == ("verdict", passed)


def test_a_profile_that_enables_the_check_reads_the_contract(tmp_path):
    circuit, contracts = _files(tmp_path, _memory(), NOISE_OK)
    _, out, _ = _run(
        [
            "check",
            "--circuit",
            circuit,
            "--profile",
            "surface-code-circuit",
            "--circuit-contracts",
            contracts,
            "--format",
            "json",
        ]
    )
    assert _result(out, "noise_model_intent")["status"] == "verdict"


@pytest.mark.parametrize(
    "contracts, message",
    [
        ("[noise_model_intent.expected_noise]\n2Q = []\n", "unknown classes"),
        ("[noise_model_intent]\nexpected_nosie = {}\n", "unknown keys"),
        ("[noise_intent.expected_noise]\n", "unknown circuit contract"),
        ("[logical_action]\nstabilizers = []\n", "needs declared_action"),
        ('[logical_action.declared_action]\nX0 = "Q1"\n', "not a Pauli string"),
        (
            "[fault_propagation_weight.gadget_contract]\ndata_qubits = [0]\n",
            "needs max_weight",
        ),
        (
            "[fault_propagation_weight.gadget_contract]\n"
            "data_qubits = [0]\nmax_weight = 1\nmax_wieght = 2\n",
            "unknown keys",
        ),
        ("not toml [", "invalid TOML"),
        ("", "declares no contract"),
    ],
)
def test_invalid_contracts_exit_3(tmp_path, contracts, message):
    circuit, path = _files(tmp_path, _memory(), contracts)
    code, _, err = _run(
        [
            "check",
            "--circuit",
            circuit,
            "--only",
            "noise_model_intent,logical_action,fault_propagation_weight",
            "--circuit-contracts",
            path,
        ]
    )
    assert code == 3
    assert message in err


def test_a_contract_for_an_unselected_check_exits_3(tmp_path):
    circuit, path = _files(tmp_path, _memory(), NOISE_OK)
    code, _, err = _run(["check", "--circuit", circuit, "--circuit-contracts", path])
    assert code == 3
    assert "does not select" in err


def test_contracts_require_circuit_mode(tmp_path):
    _, path = _files(tmp_path, "", NOISE_OK)
    code, _, err = _run(["check", "error(0.1) D0 L0\n", "--circuit-contracts", path])
    assert code == 3
    assert "requires --circuit" in err


@pytest.mark.parametrize(
    "contract",
    [
        {"data_qubits": [0, 0], "max_weight": 1},
        {"data_qubits": [-1], "max_weight": 1},
        {"data_qubits": [0], "max_weight": -1},
        {"data_qubits": [0], "max_weight": True},
        {"data_qubits": [0], "max_weight": 1, "pauli": "Y"},
        {"data_qubits": [0], "max_weight": 1, "stabilizers": ["Q0"]},
        {"data_qubits": [0], "max_weight": 1, "stabilizers": ["X1"]},
        {"data_qubits": [0], "max_weight": 1, "output_tick": -1},
        {"data_qubits": [0, 1], "max_weight": 1, "stabilizers": ["Z0*Z1"]},
    ],
)
def test_gadget_validation_agrees_with_the_check(contract):
    # The loader rejects exactly the contracts the check would skip for a
    # contract reason (output_tick's bound needs the circuit and stays there).
    circuit = stim.Circuit("R 0 1\nX_ERROR(0.01) 0\nTICK\nM 0 1\n")
    result = check_fault_propagation_weight(circuit, gadget_contract=contract)
    try:
        parse_circuit_contracts(
            {"fault_propagation_weight": {"gadget_contract": contract}}
        )
        accepted = True
    except ValueError:
        accepted = False
    assert accepted == (result.status != "skipped"), result.message


def test_json_and_toml_give_the_same_contract():
    toml = load_circuit_contracts(NOISE_OK, fmt="toml")
    as_json = load_circuit_contracts(json.dumps(toml), fmt="json")
    assert toml == as_json
