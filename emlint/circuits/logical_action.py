"""Check that a Clifford circuit implements the logical gate it is meant to.

A detector error model (DEM) records which faults flip which detectors; it says
nothing about which logical gate the circuit applies. A circuit that applies
``CZ`` instead of ``CNOT``, or swaps control and target, can therefore produce
a clean DEM. This check catches such mistakes by tracking Pauli operators
through the noiseless circuit.

The caller declares, for a few input Pauli operators ``P``, the output ``Q``
that the gate should produce. For a transversal ``CNOT`` between two copies of
a code, for example::

    declared_action = {"X0": "X0*X1", "Z1": "Z0*Z1"}

The check removes noise and annotations, conjugates each declared operator
through the remaining Clifford circuit ``U`` with Stim
(``PauliString.after``, linear in the circuit), and verifies ``U P U† = Q``
for every declared pair.
When ``stabilizers`` are declared, equality is only required up to an element
of the stabilizer group ``S`` (``U P U† ∈ Q·S``), and every stabilizer must
itself be mapped back into ``S``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

import stim

from emlint.report import PropertyResult

from ._common import (
    _ANNOTATIONS,
    _MAX_SHOWN,
    _as_circuit,
    _expansion_too_large,
    _invalid_max_shown,
)

_NAME = "logical_action"
_SEVERITY = "error"


@dataclass(frozen=True)
class _Declared:
    """One declared operator: what the caller wrote and its parsed form."""

    text: object
    pauli: stim.PauliString


class _InvalidDeclaration(Exception):
    """A declared operator or stabilizer that cannot be checked."""

    def __init__(self, message: str, data: dict[str, Any]) -> None:
        super().__init__(message)
        self.data = data


def _skipped(message: str, data: Mapping[str, Any] | None = None) -> PropertyResult:
    return PropertyResult(
        name=_NAME,
        passed=False,
        severity=_SEVERITY,
        status="skipped",
        message=f"skipped: {message}",
        counter_example=message,
        counter_example_data=dict(data or {}),
    )


# ---------------------------------------------------------------------------
# Reading the declaration
# ---------------------------------------------------------------------------


def _parse_operator(text: object, role: str) -> _Declared:
    """Parse one declared Pauli operator; it must have a real (+1 or -1) sign."""
    if isinstance(text, stim.PauliString):
        pauli = text.copy()
    elif isinstance(text, str):
        try:
            pauli = stim.PauliString(text)
        except ValueError:
            pauli = None
    else:
        pauli = None
    if pauli is None:
        raise _InvalidDeclaration(
            f"{role} {text!r} is not a Pauli string.", {"invalid_operator": repr(text)}
        )
    if pauli.sign not in (1, -1):
        raise _InvalidDeclaration(
            f"{role} {text!r} must be Hermitian (real +/-1 sign).",
            {"non_hermitian_operator": repr(text)},
        )
    return _Declared(text, pauli)


def _has_explicit_sign(text: object) -> bool:
    """Whether the caller fixed the sign of a declared output.

    A ``stim.PauliString`` always has a sign; a string has one only when it
    starts with ``+`` or ``-``. Unsigned outputs are compared up to sign.
    """
    if isinstance(text, stim.PauliString):
        return True
    return isinstance(text, str) and text.lstrip()[:1] in ("+", "-")


def _parse_declaration(
    declared_action: Mapping[object, object], stabilizers: Iterable[object] | None
) -> tuple[list[tuple[_Declared, _Declared]], list[_Declared]]:
    pairs = [
        (
            _parse_operator(src, "declared operator"),
            _parse_operator(dst, "declared operator"),
        )
        for src, dst in declared_action.items()
    ]
    if stabilizers is None:
        return pairs, []
    if isinstance(stabilizers, (str, bytes)) or not isinstance(stabilizers, Iterable):
        kind = type(stabilizers).__name__
        raise _InvalidDeclaration(
            f"stabilizers must be an iterable of Pauli strings (got {kind}).",
            {"invalid_stabilizers_type": kind},
        )
    return pairs, [_parse_operator(s, "stabilizer") for s in stabilizers]


# ---------------------------------------------------------------------------
# Stabilizer group membership
# ---------------------------------------------------------------------------


def _pivot(p: stim.PauliString) -> tuple[int, int]:
    """The first nonzero bit of ``p`` as (qubit, 0 for X part or 1 for Z part)."""
    x, z = p.to_numpy()
    for q in range(len(p)):
        if x[q]:
            return q, 0
        if z[q]:
            return q, 1
    raise ValueError("the identity has no pivot")


def _has_bit(p: stim.PauliString, pivot: tuple[int, int]) -> bool:
    q, part = pivot
    return bool(p.to_numpy()[part][q])


class _StabilizerGroup:
    """The group generated by commuting Pauli operators, signs included.

    The generators are kept in reduced echelon form over GF(2): each has a
    pivot bit that no other generator has. Multiplying an operator by the
    generators whose pivot it contains leaves the identity (up to sign)
    exactly when the operator is in the group.
    """

    def __init__(self) -> None:
        self._rows: list[tuple[tuple[int, int], stim.PauliString]] = []

    def residual(self, p: stim.PauliString) -> stim.PauliString:
        r = p.copy()
        for pivot, g in self._rows:
            if _has_bit(r, pivot):
                r *= g
        return r

    def add(self, g: stim.PauliString) -> bool:
        """Add a generator; ``False`` if it makes the group contain ``-I``."""
        r = self.residual(g)
        if r.weight == 0:
            return r.sign == 1  # +I is redundant; -I is inconsistent
        pivot = _pivot(r)
        self._rows = [(pv, g * r if _has_bit(g, pivot) else g) for pv, g in self._rows]
        self._rows.append((pivot, r))
        return True

    def contains(self, p: stim.PauliString, *, up_to_sign: bool = False) -> bool:
        """Whether ``p`` is in the group (or its negation, with ``up_to_sign``).

        A residual with an imaginary sign (``±i``) never matches: it means
        ``p`` is an anti-Hermitian product, not a group element of either sign.
        """
        r = self.residual(p)
        if r.weight != 0:
            return False
        return r.sign == 1 or (up_to_sign and r.sign == -1)


def _build_group(stabilizers: list[_Declared]) -> _StabilizerGroup:
    for i, a in enumerate(stabilizers):
        for b in stabilizers[i + 1 :]:
            if not a.pauli.commutes(b.pauli):
                raise _InvalidDeclaration(
                    f"stabilizers {a.text!r} and {b.text!r} anticommute; "
                    "a stabilizer group must be abelian.",
                    {"anticommuting_stabilizers": [str(a.text), str(b.text)]},
                )
    group = _StabilizerGroup()
    for s in stabilizers:
        if not group.add(s.pauli):
            raise _InvalidDeclaration(
                f"stabilizer {s.text!r} makes the declared stabilizer group "
                "inconsistent (-I is generated).",
                {"inconsistent_stabilizer": str(s.text)},
            )
    return group


# ---------------------------------------------------------------------------
# The circuit's unitary
# ---------------------------------------------------------------------------


def _noiseless_unitary(circuit: stim.Circuit) -> tuple[stim.Circuit | None, str]:
    """The circuit without noise and annotations, or ``None`` and the reason.

    Measurements, resets and classically controlled gates make the action
    non-unitary; the check does not model them and reports the first one.
    """
    out = stim.Circuit()
    for inst in circuit.flattened():
        if not isinstance(inst, stim.CircuitInstruction):
            continue  # unreachable: flattened() yields no REPEAT blocks
        if inst.name in _ANNOTATIONS:  # MPAD included: it acts on no qubit
            continue
        gate = stim.gate_data(inst.name)
        if gate.produces_measurements or gate.is_reset:
            return None, f"{inst.name} (measurement or reset)"
        if gate.is_noisy_gate:
            continue
        if any(
            t.is_measurement_record_target or t.is_sweep_bit_target
            for t in inst.targets_copy()
        ):
            return None, f"{inst.name} with a classically controlled target"
        if not gate.is_unitary:
            return None, f"{inst.name} (not a unitary gate)"
        out.append(inst)
    return out, ""


def _padded(d: _Declared, width: int) -> _Declared:
    return _Declared(d.text, d.pauli * stim.PauliString(width))


# ---------------------------------------------------------------------------
# The check
# ---------------------------------------------------------------------------


def check_logical_action(
    circuit: object,
    max_shown: int = _MAX_SHOWN,
    *,
    declared_action: Mapping[object, object] | None = None,
    stabilizers: Iterable[object] | None = None,
) -> PropertyResult:
    """The noiseless circuit maps each declared Pauli operator to its declared output.

    Metric moved: logical error rate (a wrong logical gate fails every logical
    experiment that depends on it, whatever the noise strength)

    ``declared_action`` maps input Pauli operators to expected outputs, as Stim
    Pauli strings (sparse ``"X0*X7"`` or dense ``"XX_Z"``). With
    ``stabilizers``, an output only has to match up to a stabilizer, and every
    stabilizer must be mapped back into the stabilizer group (the gate keeps
    the code space).

    Signs: a stabilizer is always compared with its sign (an unsigned one
    means ``+``), because a sign flip moves the code space to another syndrome
    sector. An output is compared with its sign when written with ``+`` or
    ``-`` or given as a ``stim.PauliString``, and up to sign otherwise.

    Severity ``error``: the action of a Clifford unitary on Pauli operators is
    exact, so a mismatch is a wrong gate, never a calibration effect.

    Property: ∀ (P → Q) ∈ declared_action: U P U† ∈ Q·⟨S⟩, and ∀ s ∈ S:
    U s U† ∈ ⟨S⟩.

    Unsupported behavior / scope: ``skipped`` without a ``declared_action``,
    on circuits with measurements, resets or classically controlled gates (the
    measurement-based part of a gadget is not modelled), and on input Stim
    cannot read (including non-Clifford gates). ``inconclusive`` above
    1,000,000 flattened instructions. It does not check noise, fault tolerance
    or decoding, and a wrong declaration passes if the circuit matches it.
    """
    invalid = _invalid_max_shown(_NAME, max_shown)
    if invalid is not None:
        return invalid
    real = _as_circuit(circuit)
    if real is None:
        return _skipped(
            "expected a stim.Circuit (input could not be read as a Stim "
            "circuit; non-Clifford gates are not supported)."
        )
    if declared_action is not None and not isinstance(declared_action, Mapping):
        return _skipped(
            "declared_action must be a mapping "
            f"(got {type(declared_action).__name__})."
        )
    if not declared_action:
        return _skipped(
            "no declared_action given; pass a mapping from input Pauli "
            "strings to expected output Pauli strings."
        )
    too_large = _expansion_too_large(_NAME, real, _SEVERITY)
    if too_large is not None:
        return too_large
    unitary, reason = _noiseless_unitary(real)
    if unitary is None:
        return _skipped(
            f"the noiseless circuit is not a pure unitary: found {reason}; only "
            "measurement-free Clifford circuits are supported.",
            {"first_unsupported": reason},
        )
    try:
        pairs, stabs = _parse_declaration(declared_action, stabilizers)
    except _InvalidDeclaration as exc:
        return _skipped(str(exc), exc.data)

    # Bring every operator to one width. Each is conjugated with
    # PauliString.after, linear in the circuit: a dense tableau is quadratic
    # in the width, and one wide qubit index (X1000000) exhausted memory.
    width = max(
        [unitary.num_qubits]
        + [len(d.pauli) for pair in pairs for d in pair]
        + [len(s.pauli) for s in stabs]
    )
    pairs = [(_padded(src, width), _padded(dst, width)) for src, dst in pairs]
    stabs = [_padded(s, width) for s in stabs]
    try:
        group = _build_group(stabs)
    except _InvalidDeclaration as exc:
        return _skipped(str(exc), exc.data)

    findings: list[dict[str, Any]] = []
    for s in stabs:
        image = s.pauli.after(unitary)
        if not group.contains(image):
            findings.append(
                {
                    "kind": "stabilizer",
                    "input": str(s.text),
                    "expected": "an element of the declared stabilizer group",
                    "actual": str(image),
                }
            )
    for src, dst in pairs:
        image = src.pauli.after(unitary)
        if not group.contains(
            image * dst.pauli, up_to_sign=not _has_explicit_sign(dst.text)
        ):
            findings.append(
                {
                    "kind": "logical",
                    "input": str(src.text),
                    "expected": str(dst.text),
                    "actual": str(image),
                }
            )

    total = len(pairs) + len(stabs)
    if not findings:
        return PropertyResult(
            name=_NAME,
            passed=True,
            severity=_SEVERITY,
            message=(
                f"All {len(pairs)} declared operator(s) and {len(stabs)} "
                "stabilizer(s) map to their declared outputs under the "
                "noiseless unitary."
            ),
        )
    modulo = " (mod stabilizers)" if stabs else ""
    lines = [
        f"{f['kind']} {f['input']} -> {f['actual']}, expected {f['expected']}"
        + (modulo if f["kind"] == "logical" else "")
        for f in findings[:max_shown]
    ]
    if len(findings) > max_shown:
        lines.append(f"... and {len(findings) - max_shown} more")
    return PropertyResult(
        name=_NAME,
        passed=False,
        severity=_SEVERITY,
        message=(
            f"{len(findings)} of {total} declared operator(s) do not map to their "
            "declared output under the noiseless circuit: the circuit implements "
            "a different logical action than declared (for example swapped "
            "control and target, or CZ instead of CNOT)."
        ),
        counter_example="; ".join(lines),
        counter_example_data={"violations": findings},
        hint=(
            "compare the gate order and operands on the listed operator's "
            "support with the intended gate; if the circuit is right, fix the "
            "declared action"
        ),
    )
