"""Checks of how single faults propagate: hook errors and fault propagation weight.

Also holds the atomic fault enumerator (exact, noiseless Pauli frame
propagation) that ``fault_propagation_weight`` is built on."""

from __future__ import annotations

import dataclasses
from collections import defaultdict
from collections.abc import Mapping
from collections.abc import Sequence
from functools import lru_cache
from typing import Any

import stim

from emlint.report import PropertyResult

from ._common import (
    _MAX_SHOWN,
    _PAULI_CHANNEL_2_ORDER,
    _SINGLE_QUBIT_MEAS,
    _X_BASIS_MEAS,
    _as_circuit,
    _expansion_too_large,
    _fail,
    _gd,
    _inconclusive,
    _invalid_max_shown,
    _invalid_param,
    _is_noise,
    _is_positive_int,
    _pairs_of,
    _pass,
    _prelude,
    _qubits_of,
    _skip,
    _skipped_not_circuit,
)

_NAME_IRREDUCIBLE_HOOK_EXCESS = "irreducible_hook_excess"


_ENTANGLING_TWO_QUBIT_GATES = frozenset(
    {
        "CX",
        "CNOT",
        "CY",
        "CZ",
        "XCX",
        "XCY",
        "XCZ",
        "YCX",
        "YCY",
        "YCZ",
        "ZCX",
        "ZCY",
        "ZCZ",
    }
)


_MEASURE_RESET_GATES = frozenset({"MR", "MRX", "MRY", "MRZ"})


_MEASURE_ONLY_GATES = frozenset({"M", "MZ", "MX", "MY"})


_ANCILLA_BOUNDARY_GATES = frozenset(
    {"M", "MZ", "MX", "MY", "MR", "MRZ", "MRX", "MRY", "R", "RZ", "RX", "RY"}
)


def _infer_ancilla_qubits(flat: stim.Circuit) -> set[int]:
    """Identify ancilla/flag qubits without misclassifying initialized/measured data qubits.

    A qubit is classified as a reused ancilla if it undergoes any
    measure-and-reset gate (``MR*``) or any measurement/reset boundary strictly
    between entangling gates (at least one entangling gate before and at least
    one after).

    In single-round circuits with no reused ancillas (plain ``M*`` only), if
    some entangled qubits are measured after entangling gates while others are
    not, the measured qubits are treated as ancillas/flags. When every
    entangled qubit is measured only once at the end of a single round,
    measurement boundaries alone cannot separate ancillas from data qubits, so
    an empty set is returned rather than dropping all data qubits.
    """
    mr_qubits: set[int] = set()
    entangled_qubits: set[int] = set()
    seen_entangle: set[int] = set()
    seen_boundary_after_entangle: set[int] = set()
    mid_circuit_boundary: set[int] = set()
    post_entangle_measured: set[int] = set()

    for inst in flat:
        if not isinstance(inst, stim.CircuitInstruction):
            continue
        name = inst.name
        if name in _ENTANGLING_TWO_QUBIT_GATES:
            raw_targets = inst.targets_copy()
            for i in range(0, len(raw_targets) - 1, 2):
                t0, t1 = raw_targets[i], raw_targets[i + 1]
                if t0.is_qubit_target and t1.is_qubit_target:
                    for q in (t0.value, t1.value):
                        entangled_qubits.add(q)
                        if q in seen_boundary_after_entangle:
                            mid_circuit_boundary.add(q)
                        seen_entangle.add(q)
        elif name in _ANCILLA_BOUNDARY_GATES:
            is_mr = name in _MEASURE_RESET_GATES
            is_meas = is_mr or name in _MEASURE_ONLY_GATES
            for t in inst.targets_copy():
                if not t.is_qubit_target:
                    continue
                q = t.value
                if is_mr:
                    mr_qubits.add(q)
                if q in seen_entangle:
                    seen_boundary_after_entangle.add(q)
                    if is_meas:
                        post_entangle_measured.add(q)

    reused_ancillas = mr_qubits | mid_circuit_boundary
    if reused_ancillas:
        return reused_ancillas
    if post_entangle_measured and post_entangle_measured < entangled_qubits:
        return post_entangle_measured
    return set()


def _is_ignored_entangler(name: str) -> bool:
    """True for multi-qubit unitary gates the hook heuristic does not analyze.

    Recognized entanglers in ``_ENTANGLING_TWO_QUBIT_GATES`` return False, as
    do noise, measurement, reset, and annotation instructions. Names without
    gate data (which cannot appear in a parsed circuit) return False.
    """
    if name in _ENTANGLING_TWO_QUBIT_GATES:
        return False
    try:
        data = stim.gate_data(name)
    except (ValueError, IndexError):
        return False
    return data.is_unitary and not data.is_single_qubit_gate


def _partial_coverage_hint(ignored_entanglers: set[str], *, tail: str) -> str:
    gates = ", ".join(sorted(ignored_entanglers))
    return (
        f"Partial gate coverage: unrecognized multi-qubit gate(s) ({gates}) "
        f"were not analyzed{tail}"
    )


_PAULI_LETTERS = ("X", "Y", "Z")


_IDENTITY_FRAME = {"X": "X", "Y": "Y", "Z": "Z"}


@lru_cache(maxsize=None)
def _preserved_axis(name: str, side: int) -> str | None:
    """The single-qubit Pauli on ``side`` that the two-qubit gate leaves fixed.

    ``CX`` keeps ``Z`` on its control and ``X`` on its target; every gate in
    ``_ENTANGLING_TWO_QUBIT_GATES`` has exactly one such axis per side.
    """
    tableau = stim.Tableau.from_named_gate(name)
    for letter in _PAULI_LETTERS:
        probe = stim.PauliString(2)
        probe[side] = letter
        image = tableau(probe)
        if image[1 - side] == 0 and image[side] == probe[side]:
            return letter
    return None


@lru_cache(maxsize=None)
def _inverse_letter_map(name: str) -> dict[str, str] | None:
    """Unsigned Pauli map of a single-qubit unitary gate's inverse, else None."""
    data = stim.gate_data(name)
    if not (data.is_unitary and data.is_single_qubit_gate):
        return None
    inverse = stim.Tableau.from_named_gate(name).inverse()
    letters = "_XYZ"
    out = {}
    for letter in _PAULI_LETTERS:
        image = inverse(stim.PauliString(letter))
        out[letter] = letters[image[0]]
    return out


def check_irreducible_hook_excess(
    circuit: object, max_shown: int = _MAX_SHOWN
) -> PropertyResult:
    """Flag check cycles whose repeated entangling gates create extra hook supports.

    Metric moved: effective distance d_eff (extra hook supports can shorten
    it; no real defect of this class is known, only a synthetic one)

    A cycle is the sequence of recognized entangling gates on one qubit (in
    circuit order, after ``flattened()``) between its reset/measurement
    boundaries. For each cut of that sequence, the data qubits the qubit still
    has to touch (counted mod 2) form the support an ancilla fault at the cut
    would spread to; the check counts the distinct weight->=2 bipartitions of
    the cycle's data support (weight w) that those cuts produce. ``TICK`` only
    feeds the reported ``tick_span``; it does not affect the verdict.

    What it detects: an ancilla that interacts with the same data qubit more
    than once in a cycle (a redundant, non-cancelling entangling gate), which
    can create hook supports beyond the w - 3 of a single pass (Shao & Liu,
    arXiv:2610.03399 App. A.5). Not every repetition is flagged, and two
    adjacent identical gates do not always pass: the verdict depends on where
    the pair sits. A leading duplicate (data partners in order 0, 0, 1, 2, 3)
    cancels and passes. A duplicate pair later in the schedule can create a
    genuine weight-2 hook: in 0, 1, 2, 2, 3 an ancilla fault after the first
    gate spreads to {1, 3}, a support a single pass does not produce, and the
    cycle is flagged.

    What it does not detect: CNOT *ordering*. A single pass over w distinct data
    qubits yields exactly w - 3 bipartitions in every order (cut j, for
    2 ≤ j ≤ w - 2, splits off the first j partners, and no prefix equals a
    suffix), so such a cycle can never be flagged. A passing result therefore
    says nothing about whether the order aligns hook errors with a logical
    operator; that hazard shows up as reduced distance in the DEM-side distance
    checks, not here.

    Incompleteness:
        Heuristic calibrated on bare w >= 4 stabilizer schedules (Shao & Liu,
        arXiv:2610.03399 App. A.5). Couplings between identified ancilla/flag
        qubits (inferred via ``MR*`` gates, mid-circuit measurement/reset
        boundaries, or ancilla-only measurements in single-round circuits) are
        excluded so standard flag-qubit gadgets do not masquerade as bare-check
        hook excess. Single-round circuits that measure every data and ancilla
        qubit once with plain ``M*`` (no ``MR*``) cannot separate flag qubits
        from data qubits by boundary structure alone and may still warn.
        A cycle whose qubit changes control axis between gates (tracked
        through single-qubit Cliffords on it; for example acting as both
        control and target of ``CX``) is not a bare check and is not
        analyzed; the passing hint names such qubits. This keeps encoder and
        code-switching networks out of the heuristic, and also skips
        a check ancilla whose control axis a bug has flipped.

    Gate coverage: the heuristic recognizes ``CX``/``CNOT``, ``CY``, ``CZ``,
    and the single-Pauli-controlled two-qubit names in
    ``_ENTANGLING_TWO_QUBIT_GATES``. Other multi-qubit unitary gates, including
    ``ISWAP``, are ignored. A passing result with zero checked cycles means no
    recognized eligible cycle was analyzed; it does not establish hook safety
    for an unsupported gate family. When unlisted multi-qubit gates appear
    alongside recognized cycles, the passing hint reports partial gate coverage
    and names those gates, because their cycles fall outside the heuristic's
    claim just as zero-cycle circuits do. Severity ``warning`` (heuristic).

    Property: ∀cycle of bare weight-w (w ≥ 4) check, |distinct_reduced_hooks(cycle)| ≤ w - 3

    Unsupported behavior / scope: bare weight-4-or-higher check schedules of
    recognized gates (a DEM input is ``skipped``); a pass is no hook-safety or
    distance claim.
    """
    bad = _invalid_max_shown(
        _NAME_IRREDUCIBLE_HOOK_EXCESS, max_shown, severity="warning"
    )
    if bad is not None:
        return bad
    real = _as_circuit(circuit)
    if real is None:
        return _skipped_not_circuit(
            _NAME_IRREDUCIBLE_HOOK_EXCESS, circuit, severity="warning"
        )

    too_large = _expansion_too_large(_NAME_IRREDUCIBLE_HOOK_EXCESS, real)
    if too_large is not None:
        return too_large

    flat = real.flattened()
    ancilla_qubits = _infer_ancilla_qubits(flat)

    # Track per-qubit active cycle of (tick_idx, partner_qubit) entangling gates.
    # A cycle closes when a qubit is measured or reset.
    active: dict[int, list[tuple[int, int, str | None]]] = {}
    # Per qubit: current-frame Pauli letter -> letter at the cycle's start,
    # after the single-qubit Cliffords applied since its last boundary.
    frames: dict[int, dict[str, str]] = {}
    tick_idx = 0
    excess_findings: list[dict[str, object]] = []
    # Message text only, parallel to excess_findings: the ancilla's entangling
    # partners in gate order with the TICK count before each gate.
    excess_schedules: list[str] = []
    ignored_entanglers: set[str] = set()
    cycles_checked = 0
    mixed_axis_qubits: list[int] = []

    def _flush_qubit(q: int) -> None:
        nonlocal cycles_checked
        frames.pop(q, None)
        ops = active.pop(q, None)
        if not ops:
            return
        ops = [op for op in ops if op[1] not in ancilla_qubits]
        if len(ops) < 4:
            return
        # Only treat q as an ancilla if its partners are distinct data qubits
        # (or at least 4 distinct partners, or repeated gates).
        partners = [p for _, p, _ in ops]
        full_support = frozenset(partners)
        w = len(full_support)
        if w < 4:
            return
        # A bare check ancilla keeps one control axis through its cycle (Z for
        # CX data->anc, X for CX anc->data). Mixed axes mean an encoder or
        # other entangling network, outside the heuristic's premise.
        if len({axis for _, _, axis in ops}) > 1:
            mixed_axis_qubits.append(q)
            return
        cycles_checked += 1
        # Compute distinct reduced hook bipartitions (modulo full_support)
        # for an ancilla fault after each intermediate gate j in 1..len(ops)-1.
        bipartitions: set[frozenset[frozenset[int]]] = set()
        for j in range(1, len(ops)):
            # Remaining partners after layer j (mod 2 parity for repeated gates)
            rem: set[int] = set()
            for _, p, _ in ops[j:]:
                if p in rem:
                    rem.remove(p)
                else:
                    rem.add(p)
            comp = full_support - rem
            if len(rem) >= 2 and len(comp) >= 2:
                bipartitions.add(frozenset((frozenset(rem), frozenset(comp))))
        allowed = max(1, w - 3)
        if len(bipartitions) > allowed:
            excess_findings.append(
                {
                    "ancilla": q,
                    "weight": w,
                    "num_gates": len(ops),
                    "irreducible_hooks": len(bipartitions),
                    "allowed": allowed,
                    "tick_span": ops[-1][0] - ops[0][0] + 1,
                }
            )
            excess_schedules.append(" ".join(f"q{p}@{t}" for t, p, _ in ops))

    for inst in flat:
        if not isinstance(inst, stim.CircuitInstruction):
            continue
        name = inst.name
        if name == "TICK":
            tick_idx += 1
            continue
        if _is_ignored_entangler(name):
            ignored_entanglers.add(name)
        if name in _ENTANGLING_TWO_QUBIT_GATES:
            raw_targets = inst.targets_copy()
            for i in range(0, len(raw_targets) - 1, 2):
                t0, t1 = raw_targets[i], raw_targets[i + 1]
                if t0.is_qubit_target and t1.is_qubit_target:
                    q0, q1 = t0.value, t1.value
                    for side, q, partner in ((0, q0, q1), (1, q1, q0)):
                        axis = _preserved_axis(name, side)
                        if axis is not None:
                            axis = frames.get(q, _IDENTITY_FRAME)[axis]
                        active.setdefault(q, []).append((tick_idx, partner, axis))
        elif name in _ANCILLA_BOUNDARY_GATES:
            for t in inst.targets_copy():
                if t.is_qubit_target:
                    _flush_qubit(t.value)
        else:
            inverse = _inverse_letter_map(name)
            if inverse is not None:
                for t in inst.targets_copy():
                    if t.is_qubit_target:
                        back = frames.get(t.value, _IDENTITY_FRAME)
                        frames[t.value] = {
                            letter: back[inverse[letter]] for letter in _PAULI_LETTERS
                        }

    for q in list(active):
        _flush_qubit(q)

    mixed_axis_note: str | None = None
    if mixed_axis_qubits:
        unique_mixed = list(dict.fromkeys(mixed_axis_qubits))
        shown_mixed = ", ".join(f"q{q}" for q in unique_mixed[:max_shown])
        if len(unique_mixed) > max_shown:
            shown_mixed += f", ... (+{len(unique_mixed) - max_shown} more)"
        mixed_axis_note = (
            f"{len(mixed_axis_qubits)} weight->=4 cycle(s) were not analyzed "
            f"({shown_mixed}): the qubit's control axis changes within the "
            "cycle, so it is not a bare check ancilla (for example an encoder "
            "network)."
        )

    if excess_findings:
        shown = excess_findings[:max_shown]
        summary = "; ".join(
            f"q{f['ancilla']} (w={f['weight']}, hooks={f['irreducible_hooks']}>{f['allowed']}; "
            f"gate order as partner@TICK: {schedule})"
            for f, schedule in zip(shown, excess_schedules)
        )
        if len(excess_findings) > max_shown:
            summary += f"; ... (+{len(excess_findings) - max_shown} more)"
        hint = (
            "Hypothesis: the flagged ancilla(s) interact with the same data "
            "qubit more than once in a cycle; look for a duplicated or "
            "misplaced entangling gate (arXiv:2610.03399 App. A.5)."
        )
        if ignored_entanglers:
            hint += " " + _partial_coverage_hint(ignored_entanglers, tail=".")
        if mixed_axis_note:
            hint += " " + mixed_axis_note
        return PropertyResult(
            name=_NAME_IRREDUCIBLE_HOOK_EXCESS,
            passed=False,
            severity="warning",
            message=(
                f"{len(excess_findings)} stabilizer-check cycle(s) show an excess "
                f"of irreducible weight->=2 hook supports (out of {cycles_checked} "
                f"checked). Each extra hook is an ancilla fault that spreads to "
                f"several data qubits and can lower the circuit distance."
            ),
            counter_example=summary,
            counter_example_data={
                "excess_cycles": excess_findings[:max_shown],
                "total_excess": len(excess_findings),
                "cycles_checked": cycles_checked,
                "ignored_entanglers": sorted(ignored_entanglers),
                "mixed_axis_cycles": len(mixed_axis_qubits),
            },
            hint=hint,
        )

    if cycles_checked == 0 and not mixed_axis_qubits:
        hint = (
            "No supported weight-4-or-higher cycle was analyzed. The heuristic "
            "does not inspect unlisted two-qubit gates such as ISWAP."
        )
    elif ignored_entanglers:
        hint = _partial_coverage_hint(
            ignored_entanglers,
            tail=(
                "; this result covers only recognized-gate cycles and does not "
                "establish hook safety for them."
            ),
        )
    else:
        hint = None
    if mixed_axis_note:
        hint = f"{hint} {mixed_axis_note}" if hint else mixed_axis_note

    return PropertyResult(
        name=_NAME_IRREDUCIBLE_HOOK_EXCESS,
        passed=True,
        severity="warning",
        message=(
            f"No irreducible hook excess detected across {cycles_checked} "
            "weight->=4 check cycle(s) (repeated entangling gates only; CNOT "
            "ordering is not assessed)."
        ),
        hint=hint,
    )


# Max booleans in one detector-flip table of the fault enumerator (about 32 MB).
_FLIP_TABLE_BUDGET = 32_000_000


def _tick_count(circuit: stim.Circuit) -> int:
    """Number of TICKs in the flattened circuit, without flattening it."""
    total = 0
    for item in circuit:
        if isinstance(item, stim.CircuitRepeatBlock):
            total += _tick_count(item.body_copy()) * item.repeat_count
        elif item.name == "TICK":
            total += 1
    return total


def _effect_label(dets: frozenset[int], obs: frozenset[int]) -> str:
    parts = [f"D{d}" for d in sorted(dets)] + [f"L{o}" for o in sorted(obs)]
    return " ".join(parts) if parts else "(no effect)"


@dataclasses.dataclass(frozen=True)
class AtomicFault:
    """One Pauli term of one noise-channel instance, or one measurement-record flip.

    ``index`` is the instruction index in ``circuit.flattened()`` (``-1`` for a
    boundary fault injected before the first instruction); ``pauli`` pairs a
    qubit with ``"X"``, ``"Y"``, ``"Z"`` or ``"FLIP"`` (a record flip of a noisy
    measurement). ``target_position`` is the position of the flipped target in
    the measurement's target list (record flips only, ``-1`` otherwise), so a
    qubit measured twice by one instruction gets one fault per record.
    """

    index: int
    tick: int
    gate: str
    targets: tuple[int, ...]
    pauli: tuple[tuple[int, str], ...]
    probability: float
    target_position: int = -1

    def label(self) -> str:
        term = "*".join(f"{p}{q}" for q, p in self.pauli)
        where = "input" if self.index < 0 else f"instruction #{self.index}"
        return f"{term} at {where} ({self.gate}, after {self.tick} TICKs)"


@dataclasses.dataclass(frozen=True)
class FaultEffect:
    """Propagated effect of one atomic fault."""

    fault: AtomicFault
    detectors: frozenset[int]
    observables: frozenset[int]
    frame: tuple[tuple[int, str], ...] = ()  # Pauli frame on requested qubits


@dataclasses.dataclass(frozen=True)
class FaultEnumeration:
    """Result of ``enumerate_atomic_faults``."""

    effects: tuple[FaultEffect, ...]
    unsupported: tuple[str, ...]  # noise instructions whose faults were not enumerated
    exhausted: bool  # False when ``max_faults`` bound the enumeration


def _noise_terms(
    inst: stim.CircuitInstruction,
) -> tuple[
    list[tuple[tuple[int, ...], list[tuple[tuple[tuple[int, str], ...], float]]]], bool
]:
    """Pauli terms of a noise instruction, grouped by target group; flag = supported."""
    name = inst.name
    args = inst.gate_args_copy()
    qs = _qubits_of(inst)
    groups: list[
        tuple[tuple[int, ...], list[tuple[tuple[tuple[int, str], ...], float]]]
    ] = []
    if name in ("X_ERROR", "Y_ERROR", "Z_ERROR"):
        p = name[0]
        for q in qs:
            groups.append(((q,), [(((q, p),), args[0])]))
    elif name == "DEPOLARIZE1":
        for q in qs:
            groups.append(((q,), [(((q, p),), args[0] / 3) for p in "XYZ"]))
    elif name == "PAULI_CHANNEL_1":
        for q in qs:
            pc1: list[tuple[tuple[tuple[int, str], ...], float]] = [
                (((q, p),), a) for p, a in zip("XYZ", args) if a > 0
            ]
            groups.append(((q,), pc1))
    elif name in ("DEPOLARIZE2", "PAULI_CHANNEL_2"):
        for a, b in _pairs_of(inst):
            terms: list[tuple[tuple[tuple[int, str], ...], float]] = []
            for k, pp in enumerate(_PAULI_CHANNEL_2_ORDER):
                prob = args[0] / 15 if name == "DEPOLARIZE2" else args[k]
                if prob <= 0:
                    continue
                term = tuple((q, p) for q, p in ((a, pp[0]), (b, pp[1])) if p != "I")
                terms.append((term, prob))
            groups.append(((a, b), terms))
    elif name in ("E", "CORRELATED_ERROR", "ELSE_CORRELATED_ERROR"):
        term_list: list[tuple[int, str]] = []
        for t in inst.targets_copy():
            q = t.qubit_value
            if q is None:
                continue
            p = "X" if t.is_x_target else "Y" if t.is_y_target else "Z"
            term_list.append((q, p))
        groups.append((tuple(q for q, _ in term_list), [(tuple(term_list), args[0])]))
    elif name in ("I_ERROR", "II_ERROR"):
        pass
    else:
        return [], False
    return groups, True


def enumerate_atomic_faults(
    circuit: stim.Circuit,
    *,
    max_faults: int = 100_000,
    frame_qubits: Sequence[int] = (),
    frame_after_ticks: int | None = None,
    input_faults: Sequence[tuple[int, str]] = (),
) -> FaultEnumeration:
    """Enumerate and propagate every atomic fault of ``circuit`` exactly.

    Each atomic fault runs in its own instance of a noiseless
    ``stim.FlipSimulator`` with stabilizer randomization disabled, so its
    detector and observable flips are exact and deterministic. When
    ``frame_qubits`` is given, the Pauli frame on those qubits is recorded after
    ``frame_after_ticks`` TICKs (``None``: at the end of the circuit).
    ``input_faults`` adds single-qubit boundary faults ``(qubit, pauli)``
    injected before the first instruction.

    Unsupported: ``HERALDED_*`` channels and noisy multi-qubit measurements
    (``MPP(p)``, ``MXX(p)``, ...); their instructions are named in
    ``unsupported`` and their faults are not enumerated (never silently).
    ``max_faults`` must be a positive integer (else ``ValueError``). The
    circuit is flattened without an expansion limit: callers bound it first
    (``check_fault_propagation_weight`` uses ``_expansion_too_large``).
    """
    if not _is_positive_int(max_faults):
        raise ValueError(f"max_faults must be a positive integer (got {max_faults!r})")
    flat = circuit.flattened()
    faults: list[AtomicFault] = [
        AtomicFault(-1, 0, "INPUT", (q,), ((q, p),), 0.0) for q, p in input_faults
    ]
    unsupported: list[str] = []
    tick = 0
    insts = [i for i in flat if isinstance(i, stim.CircuitInstruction)]
    for k, inst in enumerate(insts):
        name = inst.name
        if name == "TICK":
            tick += 1
            continue
        if _is_noise(name):
            groups, ok = _noise_terms(inst)
            if not ok:
                unsupported.append(f"{name} at instruction #{k}")
                continue
            for targets, terms in groups:
                for term, prob in terms:
                    faults.append(AtomicFault(k, tick, name, targets, term, prob))
        elif _gd(name).produces_measurements and inst.gate_args_copy():
            prob = inst.gate_args_copy()[0]
            if prob <= 0:
                continue
            if name not in _SINGLE_QUBIT_MEAS:
                unsupported.append(f"{name}({prob}) at instruction #{k}")
                continue
            for j, t in enumerate(inst.targets_copy()):
                q = t.qubit_value
                if q is None:
                    continue
                faults.append(AtomicFault(k, tick, name, (q,), ((q, "FLIP"),), prob, j))
        if len(faults) > max_faults:
            return FaultEnumeration((), tuple(unsupported), False)

    # Bound memory: the detector-flip table is num_detectors x chunk booleans.
    chunk = max(256, _FLIP_TABLE_BUDGET // max(1, circuit.num_detectors))
    effects: list[FaultEffect] = []
    try:
        for start in range(0, max(1, len(faults)), chunk):
            effects.extend(
                _propagate_faults(
                    circuit,
                    insts,
                    faults[start : start + chunk],
                    frame_qubits,
                    frame_after_ticks,
                )
            )
    except (IndexError, ValueError) as exc:
        raise ValueError(f"fault propagation failed: {exc}") from exc
    return FaultEnumeration(tuple(effects), tuple(unsupported), True)


def _propagate_faults(
    circuit: stim.Circuit,
    insts: list[stim.CircuitInstruction],
    faults: list[AtomicFault],
    frame_qubits: Sequence[int],
    frame_after_ticks: int | None,
) -> list[FaultEffect]:
    batch = max(1, len(faults))
    sim = stim.FlipSimulator(
        batch_size=batch,
        disable_stabilizer_randomization=True,
        num_qubits=max(circuit.num_qubits, 1),
    )
    by_index: dict[int, list[int]] = defaultdict(list)
    for shot, f in enumerate(faults):
        by_index[f.index].append(shot)

    def _flip_pauli(name: str) -> str:
        return "Z" if name in _X_BASIS_MEAS else "X"

    for shot in by_index.get(-1, []):
        for q, p in faults[shot].pauli:
            sim.set_pauli_flip(p, qubit_index=q, instance_index=shot)
    frames: Any = None
    if frame_qubits and frame_after_ticks == 0:
        frames = sim.to_numpy(output_xs=True, output_zs=True)
    ticks_seen = 0
    for k, inst in enumerate(insts):
        name = inst.name
        if name == "TICK":
            ticks_seen += 1
            if (
                frame_qubits
                and frame_after_ticks is not None
                and ticks_seen == frame_after_ticks
                and frames is None
            ):
                frames = sim.to_numpy(output_xs=True, output_zs=True)
            sim.do(inst)
            continue
        shots = by_index.get(k, [])
        if _is_noise(name):
            if name.startswith("HERALDED_"):
                sim.do(stim.CircuitInstruction("MPAD", [0] * len(inst.targets_copy())))
            for shot in shots:
                for q, p in faults[shot].pauli:
                    sim.set_pauli_flip(p, qubit_index=q, instance_index=shot)
            continue
        if _gd(name).produces_measurements and inst.gate_args_copy():
            targets = inst.targets_copy()
            if not shots:
                sim.do(stim.CircuitInstruction(name, targets))
                continue
            # A record flip affects only its own record: split the measurement
            # at each flipped target (a qubit may be measured twice, M 0 0).
            at: dict[int, list[int]] = defaultdict(list)
            for shot in shots:
                at[faults[shot].target_position].append(shot)
            pending: list[stim.GateTarget] = []
            for j, t in enumerate(targets):
                hit = at.get(j)
                if not hit:
                    pending.append(t)
                    continue
                if pending:
                    sim.do(stim.CircuitInstruction(name, pending))
                    pending = []
                for shot in hit:
                    ((q, _),) = faults[shot].pauli
                    sim.set_pauli_flip(
                        _flip_pauli(name), qubit_index=q, instance_index=shot
                    )
                sim.do(stim.CircuitInstruction(name, [t]))
                for shot in hit:
                    ((q, _),) = faults[shot].pauli
                    sim.set_pauli_flip("I", qubit_index=q, instance_index=shot)
            if pending:
                sim.do(stim.CircuitInstruction(name, pending))
            continue
        sim.do(inst)
    if frame_qubits and frames is None:
        frames = sim.to_numpy(output_xs=True, output_zs=True)

    det_flips = sim.get_detector_flips()
    obs_flips = sim.get_observable_flips()
    dets_of: list[list[int]] = [[] for _ in faults]
    obs_of: list[list[int]] = [[] for _ in faults]
    if faults:
        for d, s in zip(*det_flips.nonzero()):
            dets_of[int(s)].append(int(d))
        for o, s in zip(*obs_flips.nonzero()):
            obs_of[int(s)].append(int(o))
    effects: list[FaultEffect] = []
    for shot, f in enumerate(faults):
        frame: tuple[tuple[int, str], ...] = ()
        if frame_qubits and frames is not None:
            xs, zs = frames[0], frames[1]
            items: list[tuple[int, str]] = []
            for q in frame_qubits:
                if q >= xs.shape[0]:
                    continue
                x, z = bool(xs[q, shot]), bool(zs[q, shot])
                if x or z:
                    items.append((q, "Y" if x and z else "X" if x else "Z"))
            frame = tuple(items)
        effects.append(
            FaultEffect(f, frozenset(dets_of[shot]), frozenset(obs_of[shot]), frame)
        )
    return effects


def _frame_weight(frame: Sequence[tuple[int, str]], pauli: str) -> int:
    if pauli == "any":
        return len(frame)
    if pauli == "X":
        return sum(1 for _, p in frame if p in "XY")
    return sum(1 for _, p in frame if p in "ZY")


# Largest generator count whose full group (2**m elements) is enumerated.
_MAX_GROUP_GENERATORS = 20


def _reduce_by_stabilizer_group(
    frame: tuple[tuple[int, str], ...],
    stabilizers: Sequence[stim.PauliString],
    pauli: str,
    *,
    stop_at: int | None = None,
) -> tuple[int, tuple[tuple[int, str], ...]]:
    """Minimum ``pauli``-weight of ``frame`` times any element of the group
    generated by ``stabilizers`` (exhaustive over the 2**m products, in Gray
    code order).

    With ``stop_at``, return as soon as a representative of weight
    <= ``stop_at`` is found (its weight is then an upper bound, not the
    minimum); when none exists the search is exhaustive and the minimum exact.
    """
    best = (_frame_weight(frame, pauli), frame)
    if not stabilizers or (stop_at is not None and best[0] <= stop_at):
        return best
    n = max([q for q, _ in frame] + [len(s) - 1 for s in stabilizers] + [0]) + 1
    current = stim.PauliString(n)
    for q, p in frame:
        current[q] = p
    padded = []
    for st in stabilizers:
        g = stim.PauliString(n)
        for q in range(len(st)):
            g[q] = st[q]
        padded.append(g)
    for i in range(1, 1 << len(padded)):
        # Gray code: flip the generator of the lowest set bit of i.
        current = current * padded[(i & -i).bit_length() - 1]
        items = tuple(
            (q, "_XYZ"[current[q]]) for q in range(len(current)) if current[q] != 0
        )
        w = _frame_weight(items, pauli)
        if w < best[0]:
            best = (w, items)
            if stop_at is not None and w <= stop_at:
                return best
    return best


def check_fault_propagation_weight(
    circuit: object,
    max_shown: int = _MAX_SHOWN,
    *,
    gadget_contract: Mapping[str, Any] | None = None,
    max_faults: int = 100_000,
) -> PropertyResult:
    """A declared atomic fault produces no more than the permitted data weight unless detected.

    Metric moved: effective distance d_eff (one undetected fault spreads beyond
    the gadget's declared weight contract)

    ``gadget_contract`` (required; the explicit contract input) keys:

    - ``data_qubits`` (required): qubits whose residual error is weighed;
    - ``max_weight`` (required int): permitted residual weight per atomic fault;
    - ``output_tick`` (optional int): read the residual after this many TICKs
      (default: end of the circuit; more TICKs than the flattened circuit
      holds is an invalid contract, ``skipped``);
    - ``pauli`` (optional ``"any"``, ``"X"``, ``"Z"``): which component counts;
    - ``stabilizers`` (optional list of ``stim.PauliString`` or text): the
      residual weight is the minimum over the residual times **any element of
      the group they generate** (for a prepared logical state, include its
      logical operators: they stabilize it). At most
      ``_MAX_GROUP_GENERATORS`` generators, else ``inconclusive``.

    Every atomic fault is enumerated and propagated exactly
    (``enumerate_atomic_faults``). "Detected" means it flips at least one
    detector anywhere in the circuit. Severity ``warning``: the contract is the
    caller's. The reduction is over the whole stabilizer group, not by single
    generators: reducing by one generator at a time leaves Z-side false
    positives on mqt.qecc state-preparation gadgets. ``skipped`` without a valid contract
    or when ``max_faults`` is not a positive integer; ``inconclusive`` above
    ``max_faults`` atomic faults or when the flattened circuit exceeds
    1,000,000 instructions.

    Property: ∀ atomic fault f, det(f) = ∅ → min_{g ∈ ⟨S⟩}
    weight((residual(f)·g) on data_qubits) <= max_weight.

    Unsupported behavior / scope: a gadget circuit with a caller contract
    (a noiseless circuit, with no atomic fault to enumerate, is ``skipped``).
    Single atomic faults only; ``HERALDED_*`` channels and noisy multi-qubit
    measurements (``MPP(p)``) are not enumerated (``inconclusive`` if no fault fails).
    """
    name = "fault_propagation_weight"
    real = _prelude(name, circuit, max_shown, "warning")
    if isinstance(real, PropertyResult):
        return real
    if not _is_positive_int(max_faults):
        return _invalid_param(
            name, "max_faults", max_faults, "a positive integer", "warning"
        )
    if gadget_contract is None or not isinstance(gadget_contract, Mapping):
        return _skip(name, "warning", "no gadget_contract supplied")
    try:
        raw_data_qubits = gadget_contract["data_qubits"]
        raw_max_weight = gadget_contract["max_weight"]
    except KeyError:
        return _skip(
            name, "warning", "gadget_contract needs data_qubits and integer max_weight"
        )
    if (
        isinstance(raw_data_qubits, (str, bytes, bytearray, memoryview, Mapping))
        or not isinstance(raw_data_qubits, (Sequence, set, frozenset))
        or any(
            isinstance(q, bool) or not isinstance(q, int) or q < 0
            for q in raw_data_qubits
        )
        or len(set(raw_data_qubits)) != len(raw_data_qubits)
    ):
        return _skip(
            name,
            "warning",
            "gadget_contract data_qubits must be unique non-negative integers",
        )
    if (
        isinstance(raw_max_weight, bool)
        or not isinstance(raw_max_weight, int)
        or raw_max_weight < 0
    ):
        return _skip(
            name, "warning", "gadget_contract max_weight must be a non-negative integer"
        )
    data_qubits = sorted(raw_data_qubits)
    max_weight = raw_max_weight
    pauli = str(gadget_contract.get("pauli", "any"))
    if pauli not in ("any", "X", "Z"):
        return _skip(
            name, "warning", f"gadget_contract pauli must be any/X/Z, got {pauli}"
        )
    raw_stabilizers = gadget_contract.get("stabilizers", ())
    if raw_stabilizers is None:
        raw_stabilizers = ()
    if isinstance(
        raw_stabilizers, (str, bytes, bytearray, memoryview, Mapping)
    ) or not isinstance(raw_stabilizers, Sequence):
        return _skip(name, "warning", "gadget_contract stabilizers must be a sequence")
    try:
        stabs = [
            s if isinstance(s, stim.PauliString) else stim.PauliString(s)
            for s in raw_stabilizers
            if isinstance(s, (stim.PauliString, str))
        ]
    except (IndexError, TypeError, ValueError) as exc:
        return _skip(
            name, "warning", f"gadget_contract has an invalid stabilizer: {exc}"
        )
    if len(stabs) != len(raw_stabilizers):
        return _skip(
            name, "warning", "gadget_contract stabilizers must be Pauli strings"
        )
    data_set = set(data_qubits)
    outside = sorted(
        {
            q
            for stabilizer in stabs
            for q in range(len(stabilizer))
            if stabilizer[q] and q not in data_set
        }
    )
    if outside:
        return _skip(
            name,
            "warning",
            f"gadget_contract stabilizers act outside data_qubits: {outside[:_MAX_SHOWN]}",
        )
    if len(stabs) > _MAX_GROUP_GENERATORS:
        return _inconclusive(
            name,
            "warning",
            f"{len(stabs)} stabilizer generators: the full-group reduction "
            f"enumerates at most {_MAX_GROUP_GENERATORS}",
            {"generators": len(stabs)},
        )
    output_tick = gadget_contract.get("output_tick")
    if output_tick is not None and (
        isinstance(output_tick, bool)
        or not isinstance(output_tick, int)
        or output_tick < 0
    ):
        return _skip(
            name,
            "warning",
            "gadget_contract output_tick must be a non-negative integer",
        )
    if output_tick is not None:
        available_ticks = _tick_count(real)
        if output_tick > available_ticks:
            return _skip(
                name,
                "warning",
                f"gadget_contract output_tick={output_tick} exceeds the circuit's "
                f"{available_ticks} TICK(s)",
                {"output_tick": output_tick, "available_ticks": available_ticks},
            )
    too_large = _expansion_too_large(name, real)
    if too_large is not None:
        return too_large
    try:
        enum = enumerate_atomic_faults(
            real,
            max_faults=max_faults,
            frame_qubits=data_qubits,
            frame_after_ticks=None if output_tick is None else int(output_tick),
        )
    except ValueError as exc:
        return _skip(name, "warning", f"Stim could not simulate the circuit ({exc})")
    if not enum.exhausted:
        return _inconclusive(
            name, "warning", f"more than max_faults={max_faults} atomic faults", {}
        )
    violations: list[tuple[FaultEffect, int, tuple[tuple[int, str], ...]]] = []
    # Reduce only residuals above the bound, stop at the first representative
    # within it, and reuse the result for repeated residuals: a failing
    # residual still gets the exhaustive (exact) minimum.
    reduced: dict[
        tuple[tuple[int, str], ...], tuple[int, tuple[tuple[int, str], ...]]
    ] = {}
    for e in enum.effects:
        if e.detectors or _frame_weight(e.frame, pauli) <= max_weight:
            continue
        if e.frame not in reduced:
            reduced[e.frame] = _reduce_by_stabilizer_group(
                e.frame, stabs, pauli, stop_at=max_weight
            )
        w, residual = reduced[e.frame]
        if w > max_weight:
            violations.append((e, w, residual))
    if violations:
        items = [
            f"{e.fault.label()} -> undetected residual "
            f"{'*'.join(f'{p}{q}' for q, p in res)} of weight {w} > {max_weight}"
            + (
                f" (flips {_effect_label(frozenset(), e.observables)})"
                if e.observables
                else ""
            )
            for e, w, res in violations
        ]
        return _fail(
            name,
            "warning",
            f"{len(violations)} undetected atomic fault(s) exceed the permitted residual "
            f"weight {max_weight} on {len(data_qubits)} data qubit(s) after reduction "
            f"modulo the group of {len(stabs)} stabilizer generator(s). Each such "
            "fault leaves a data error the gadget contract says it cannot tolerate.",
            items,
            {
                "faults": [
                    {
                        "location": e.fault.label(),
                        "residual": [list(x) for x in res],
                        "weight": w,
                        "observables": sorted(e.observables),
                    }
                    for e, w, res in violations
                ],
                "max_weight": max_weight,
            },
            max_shown,
            hint=(
                "Hypothesis: the entangling-gate order of the ancilla each listed "
                "fault hits spreads it too far; reorder the gates, or add a flag "
                "qubit, so the residual weight drops to "
                f"{max_weight}; if the gadget may tolerate more, raise max_weight."
            ),
        )
    if enum.unsupported:
        return _inconclusive(
            name,
            "warning",
            f"{len(enum.unsupported)} noise instruction(s) not enumerated",
            {"unsupported": list(enum.unsupported)},
        )
    if not enum.effects:
        return _skip(
            name,
            "warning",
            "no atomic fault was enumerated (the circuit carries no noise); "
            "no fault was examined.",
            {"atomic_faults": 0},
        )
    return _pass(
        name,
        "warning",
        f"All {len(enum.effects)} atomic fault(s) are detected or leave a residual of "
        f"weight <= {max_weight} on the data qubits.",
    )
