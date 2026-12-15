"""Declared contracts for the intent circuit checks, read from a file.

Three circuit checks decide nothing without a caller's declaration of what the
circuit is meant to do: ``noise_model_intent`` (``expected_noise``),
``fault_propagation_weight`` (``gadget_contract``) and ``logical_action``
(``declared_action`` with optional ``stabilizers``). In Python those are
keyword arguments. :func:`load_circuit_contracts` reads the same declarations
from a TOML or JSON document so ``emlint check --circuit --circuit-contracts
FILE`` can pass them:

.. code-block:: toml

    [noise_model_intent.expected_noise]
    2q = [["DEPOLARIZE2", 0.001]]
    meas = [["FLIP", 0.001]]

    [fault_propagation_weight.gadget_contract]
    data_qubits = [0, 1, 2]
    max_weight = 1

    [logical_action]
    stabilizers = ["Z0*Z1"]
    [logical_action.declared_action]
    X0 = "X0*X1"

Each top-level table is named after its check and holds that check's keyword
arguments with the shapes the Python API takes (a TOML array stands for a
Python sequence; a noise-class list entry is ``[channel, rate]`` or
``[channel, [rates...]]``). Every declaration is validated here, so a
misspelled key or malformed value is a configuration error (exit 3), never a
check that silently skips.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping
from typing import Any

import stim

from .logical_action import _InvalidDeclaration, _parse_declaration
from .noise import _parse_expected_noise_profile

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - exercised on Python 3.10 only
    import tomli as tomllib  # ty: ignore[import-not-found]

# check name -> keyword arguments it accepts from a contracts file
CONTRACT_ARGUMENTS: Mapping[str, tuple[str, ...]] = {
    "noise_model_intent": ("expected_noise",),
    "fault_propagation_weight": ("gadget_contract",),
    "logical_action": ("declared_action", "stabilizers"),
}
# the argument without which the check is skipped
_REQUIRED = {
    "noise_model_intent": "expected_noise",
    "fault_propagation_weight": "gadget_contract",
    "logical_action": "declared_action",
}
_GADGET_KEYS = ("data_qubits", "max_weight", "output_tick", "pauli", "stabilizers")


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_gadget_contract(raw: object) -> None:
    """Reject a gadget contract ``check_fault_propagation_weight`` would skip.

    Mirrors the checks the function makes before it reads the circuit; the
    bound on ``output_tick`` needs the circuit and stays with the check.
    """
    if not isinstance(raw, Mapping):
        raise ValueError("gadget_contract must be a table")
    unknown = sorted(set(raw) - set(_GADGET_KEYS))
    if unknown:
        raise ValueError(
            f"gadget_contract has unknown keys {unknown}; allowed {list(_GADGET_KEYS)}"
        )
    for key in ("data_qubits", "max_weight"):
        if key not in raw:
            raise ValueError(f"gadget_contract needs {key}")
    data = raw["data_qubits"]
    if (
        not isinstance(data, list)
        or not all(_is_int(q) and q >= 0 for q in data)
        or len(set(data)) != len(data)
    ):
        raise ValueError(
            "gadget_contract data_qubits must be unique non-negative integers"
        )
    if not _is_int(raw["max_weight"]) or raw["max_weight"] < 0:
        raise ValueError("gadget_contract max_weight must be a non-negative integer")
    tick = raw.get("output_tick")
    if tick is not None and (not _is_int(tick) or tick < 0):
        raise ValueError("gadget_contract output_tick must be a non-negative integer")
    if raw.get("pauli", "any") not in ("any", "X", "Z"):
        raise ValueError("gadget_contract pauli must be one of any, X, Z")
    stabilizers = raw.get("stabilizers", [])
    if not isinstance(stabilizers, list) or not all(
        isinstance(s, str) for s in stabilizers
    ):
        raise ValueError("gadget_contract stabilizers must be a list of Pauli strings")
    outside: set[int] = set()
    for text in stabilizers:
        try:
            pauli = stim.PauliString(text)
        except ValueError as exc:
            raise ValueError(
                f"gadget_contract stabilizer {text!r} is not a Pauli string"
            ) from exc
        outside |= {q for q in range(len(pauli)) if pauli[q] and q not in set(data)}
    if outside:
        raise ValueError(
            f"gadget_contract stabilizers act outside data_qubits: {sorted(outside)}"
        )


def _validate(check: str, kwargs: Mapping[str, Any]) -> None:
    if check == "noise_model_intent":
        _parse_expected_noise_profile(kwargs["expected_noise"])
    elif check == "fault_propagation_weight":
        _validate_gadget_contract(kwargs["gadget_contract"])
    else:
        action = kwargs["declared_action"]
        if not isinstance(action, Mapping) or not action:
            raise ValueError(
                "declared_action must be a non-empty table of input Pauli "
                "string = output Pauli string"
            )
        stabilizers = kwargs.get("stabilizers")
        if stabilizers is not None and not isinstance(stabilizers, list):
            raise ValueError("stabilizers must be a list of Pauli strings")
        try:
            _parse_declaration(action, stabilizers)
        except _InvalidDeclaration as exc:
            raise ValueError(str(exc)) from exc


def parse_circuit_contracts(document: object) -> dict[str, dict[str, Any]]:
    """Validate a parsed contracts document; return check name -> kwargs."""
    if not isinstance(document, Mapping):
        raise ValueError("a circuit contracts document must be a table")
    unknown = sorted(set(document) - set(CONTRACT_ARGUMENTS))
    if unknown:
        raise ValueError(
            f"unknown circuit contract table(s) {unknown}; allowed "
            f"{list(CONTRACT_ARGUMENTS)}"
        )
    out: dict[str, dict[str, Any]] = {}
    for check, table in document.items():
        if not isinstance(table, Mapping):
            raise ValueError(f"[{check}] must be a table")
        allowed = CONTRACT_ARGUMENTS[check]
        bad = sorted(set(table) - set(allowed))
        if bad:
            raise ValueError(
                f"[{check}] has unknown keys {bad}; allowed {list(allowed)}"
            )
        if _REQUIRED[check] not in table:
            raise ValueError(f"[{check}] needs {_REQUIRED[check]}")
        kwargs = dict(table)
        try:
            _validate(check, kwargs)
        except ValueError as exc:
            raise ValueError(f"[{check}] {exc}") from exc
        out[check] = kwargs
    return out


def load_circuit_contracts(text: str, *, fmt: str) -> dict[str, dict[str, Any]]:
    """Parse ``text`` as ``fmt`` (``"toml"`` or ``"json"``) and validate it.

    Raises :class:`ValueError` on a syntax error or an invalid declaration.
    """
    if fmt == "toml":
        try:
            document = tomllib.loads(text)
        except tomllib.TOMLDecodeError as exc:
            raise ValueError(f"invalid TOML: {exc}") from exc
    elif fmt == "json":
        try:
            document = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid JSON: {exc}") from exc
    else:
        raise ValueError(f"unknown contracts format {fmt!r}; use toml or json")
    return parse_circuit_contracts(document)


__all__ = [
    "CONTRACT_ARGUMENTS",
    "load_circuit_contracts",
    "parse_circuit_contracts",
]
