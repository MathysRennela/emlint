"""Circuit checks of Deltakit-Stim leakage instructions.

Both checks are opt-in entries of ``CIRCUIT_CHECKS`` (listed in
``OPT_IN_CIRCUIT_CHECKS``): they run only when a profile enables them
(``leakage``), when named (``emlint check --circuit SOURCE --check NAME``) or
on a direct call; the default circuit battery (``DEFAULT_CIRCUIT_CHECKS``)
does not contain them. They inspect the circuit rather than its DEM because a
Deltakit-Stim DEM is blind to the defects they look for (EMPIRICAL: a
Deltakit-Stim DEM is identical with and without ``RELAX``, and identical with
and without ``LEAKAGE`` when no herald exists):

- ``leakage_relaxation_coverage``: every qubit that may be leaked gets a
  ``RELAX(p>0)`` or a reset after its last leakage source, unless nothing after
  that source can observe or spread it (per-qubit end of circuit).
- ``unheralded_leakage``: every consequential leakage source is covered by a
  ``HERALD_LEAKAGE_EVENT`` whose record some ``DETECTOR`` uses; Deltakit-Stim
  omits unheralded leakage from the DEM.

Input. Each check takes ``circuit``: a ``deltakit_stim.Circuit``, a
``stim.Circuit`` (which cannot contain leakage instructions, so the checks skip
it), an object with a ``.circuit`` attribute holding one of those, or raw
circuit text. Text is parsed with ``deltakit_stim`` when it is installed,
otherwise with ``stim``; text that neither parses is skipped.
``deltakit_stim`` is an optional, lazily imported dependency (in the ``test``
and ``dev`` extras only, so CI runs the tests); this module needs only the
standard library, ``stim`` and ``emlint`` at import time.

Command line: ``emlint check --circuit --profile leakage SOURCE`` reads
Deltakit-Stim files via the optional ``deltakit_stim`` fallback in
``emlint.circuits.from_circuit`` (without ``deltakit_stim`` installed, a
Deltakit-Stim file exits ``3``). Plain Stim circuits have no leakage
instructions and are skipped. Direct Python calls also accept a
``deltakit_stim.Circuit`` or its text.

Result conventions follow the other circuit checks: non-verdict results
(``skipped``/``inconclusive``) have ``passed=False`` and a non-None
``counter_example``; failures carry ``counter_example`` and
``counter_example_data``; lists are truncated to ``max_shown``.

Shared semantics (Deltakit-Stim 0.2.7 gate documentation):

- leakage source on q: ``LEAKAGE(p>0) q``; or a unitary two-qubit gate with a
  non-zero leakage-transport argument (spreading or mobility, its first four
  parens arguments) whose partner may be leaked at that point.
- may be leaked: after a leakage source on q and before the next reset of q.
- reset (deterministic leakage clearing): any gate Deltakit-Stim reports as a
  reset (``R``, ``RX``, ``RY``, ``MR*``, ``RL``).
- relaxation opportunity: a reset, or ``RELAX(p>0)``.
- observing or spreading operation on q: a measurement of q (``M*``, ``MPP``,
  pair measurements, ``HERALD_LEAKAGE_EVENT``) or a unitary two-qubit gate on q.
- round of an instruction: the time coordinate (``time_axis``, default the
  last coordinate) of the accumulated ``SHIFT_COORDS`` at that instruction,
  in the dimension of the circuit's detector coordinates. ``time_axis`` must
  be an integer index valid for that dimension (at least 1), i.e. in
  ``[-d, d)``; otherwise the check is ``skipped``, whether or not it would fail.

Limits: ``REPEAT`` blocks are expanded (capped at ``_MAX_EXPANDED``
instructions, beyond which checks are inconclusive); ``SWAP``-like gates are
treated as interactions, not as moving leakage; classically controlled gates
(``rec`` targets) are not interactions.
"""

from __future__ import annotations

import importlib
from itertools import groupby
from dataclasses import dataclass, field
from typing import Literal

from emlint.report import PropertyResult

from ._common import _MAX_SHOWN, _truncate

_MAX_EXPANDED = 2_000_000

_NAME_RELAX = "leakage_relaxation_coverage"
_NAME_UNHERALDED = "unheralded_leakage"

_HERALD = "HERALD_LEAKAGE_EVENT"


# ---------------------------------------------------------------------------
# Input coercion and the instruction timeline
# ---------------------------------------------------------------------------


def _as_leakage_circuit(circuit: object):
    """Return (circuit object, its stim-like module) or None."""
    if hasattr(circuit, "circuit") and not isinstance(circuit, str):
        circuit = getattr(circuit, "circuit")
    if isinstance(circuit, str):
        for name in ("deltakit_stim", "stim"):
            try:
                mod = importlib.import_module(name)
            except ImportError:
                continue
            try:
                return mod.Circuit(circuit), mod
            except Exception:
                continue
        return None
    cls = type(circuit)
    if cls.__name__ == "Circuit" and hasattr(circuit, "detector_error_model"):
        try:
            mod = importlib.import_module(cls.__module__.split(".")[0])
        except ImportError:
            return None
        if hasattr(mod, "gate_data"):
            return circuit, mod
    return None


class _TooLarge(Exception):
    pass


@dataclass
class _Timeline:
    names: list[str] = field(default_factory=list)
    shifts: list[tuple[float, ...]] = field(default_factory=list)
    events: dict[int, list[tuple[int, str]]] = field(default_factory=dict)
    herald_rec: dict[int, tuple[int, int]] = field(default_factory=dict)
    detectors: list[tuple[tuple[int, ...], tuple[float, ...], int]] = field(
        default_factory=list
    )
    partners: dict[tuple[int, int], int] = field(default_factory=dict)
    n_leak_instr: int = 0
    dim: int = 0

    def add(self, q: int, pos: int, kind: str) -> None:
        self.events.setdefault(q, []).append((pos, kind))

    def round(self, pos: int, time_axis: int) -> float:
        s = self.shifts[pos]
        n = max(self.dim, len(s), 1)
        s = s + (0.0,) * (n - len(s))
        return s[time_axis]


def _qubits(targets) -> list[int]:
    return [
        t.value
        for t in targets
        if not (
            t.is_combiner or t.is_measurement_record_target or t.is_sweep_bit_target
        )
    ]


def _scan(circ, mod) -> _Timeline:
    tl = _Timeline()
    shift: tuple[float, ...] = ()
    nrec = 0
    maybe_leaked: set[int] = set()
    relaxed_since_leak: set[int] = set()
    budget = [_MAX_EXPANDED]

    def walk(c):
        for inst in c:
            if hasattr(inst, "body_copy"):
                body = inst.body_copy()
                for _ in range(inst.repeat_count):
                    yield from walk(body)
            else:
                budget[0] -= 1
                if budget[0] < 0:
                    raise _TooLarge
                yield inst

    for inst in walk(circ):
        name = inst.name
        pos = len(tl.names)
        tl.names.append(name)
        tl.shifts.append(shift)
        args = inst.gate_args_copy()
        targets = inst.targets_copy()
        if name == "SHIFT_COORDS":
            n = max(len(shift), len(args))
            a = shift + (0.0,) * (n - len(shift))
            b = tuple(args) + (0.0,) * (n - len(args))
            shift = tuple(x + y for x, y in zip(a, b))
            continue
        if name == "DETECTOR":
            recs = tuple(
                nrec + t.value for t in targets if t.is_measurement_record_target
            )
            coords = tuple(
                a + (shift[i] if i < len(shift) else 0.0) for i, a in enumerate(args)
            )
            tl.dim = max(tl.dim, len(coords))
            tl.detectors.append((recs, coords, pos))
            continue
        if name in ("OBSERVABLE_INCLUDE", "QUBIT_COORDS", "TICK", "MPAD"):
            if name == "MPAD":
                nrec += len(targets)
            continue
        if name == "LEAKAGE":
            tl.n_leak_instr += 1
            if args and args[0] > 0:
                for q in _qubits(targets):
                    tl.add(q, pos, "leak")
                    maybe_leaked.add(q)
                    relaxed_since_leak.discard(q)
            continue
        if name == "RELAX":
            if args and args[0] > 0:
                for q in _qubits(targets):
                    tl.add(q, pos, "relax")
                    relaxed_since_leak.add(q)
            continue
        gd = mod.gate_data(name)
        if gd.produces_measurements:
            if name == "MPP":
                nc = sum(1 for t in targets if t.is_combiner)
                count = len(targets) - 2 * nc
            elif gd.is_two_qubit_gate:
                count = len(_qubits(targets)) // 2
            else:
                count = len(targets)
            if name == _HERALD:
                for i, q in enumerate(_qubits(targets)):
                    tl.add(q, pos, "herald")
                    tl.herald_rec[nrec + i] = (q, pos)
            elif not name.startswith("HERALDED_"):
                for q in _qubits(targets):
                    tl.add(q, pos, "meas")
            nrec += count
        if gd.is_reset:
            for q in _qubits(targets):
                tl.add(q, pos, "reset")
                maybe_leaked.discard(q)
                relaxed_since_leak.discard(q)
        if gd.is_two_qubit_gate and gd.is_unitary:
            transport = any(a > 0 for a in args[:4])
            for i in range(0, len(targets) - 1, 2):
                a, b = targets[i], targets[i + 1]
                if not (a.is_qubit_target and b.is_qubit_target):
                    continue
                qa, qb = a.value, b.value
                was = (qa in maybe_leaked, qb in maybe_leaked)
                relaxed = (qa in relaxed_since_leak, qb in relaxed_since_leak)
                tl.add(qa, pos, "g2")
                tl.add(qb, pos, "g2")
                tl.partners[(qa, pos)] = qb
                tl.partners[(qb, pos)] = qa
                if transport:
                    if was == (True, True) and relaxed == (False, False):
                        # A leaked pair can produce fresh leakage after the
                        # herald for either operand; preserve that later event.
                        tl.add(qa, pos, "leak")
                        tl.add(qb, pos, "leak")
                    leak_a = was[1] and (not was[0] or relaxed[0])
                    leak_b = was[0] and (not was[1] or relaxed[1])
                    if leak_a:
                        tl.add(qa, pos, "leak")
                        maybe_leaked.add(qa)
                        relaxed_since_leak.discard(qa)
                    if leak_b:
                        tl.add(qb, pos, "leak")
                        maybe_leaked.add(qb)
                        relaxed_since_leak.discard(qb)
    return tl


# ---------------------------------------------------------------------------
# Shared result helpers
# ---------------------------------------------------------------------------


def _nonverdict(
    name: str,
    status: Literal["skipped", "inconclusive"],
    message: str,
    ce: str,
    data: dict,
):
    return PropertyResult(
        name=name,
        passed=False,
        severity="warning",
        status=status,
        message=message,
        counter_example=ce,
        counter_example_data=data,
    )


def _invalid_time_axis(name: str, time_axis: object, dim: int | None):
    allowed = (
        "an integer"
        if dim is None
        else f"an integer in [-{dim}, {dim}) for the circuit's {dim}-dimensional "
        "round coordinates"
    )
    return _nonverdict(
        name,
        "skipped",
        f"skipped: time_axis must be {allowed} (got {time_axis!r}).",
        f"invalid time_axis: {time_axis!r}",
        {"time_axis": time_axis, "coordinate_dimension": dim},
    )


def _prepare(name: str, circuit: object, max_shown: object, time_axis: object = -1):
    """Return (timeline, module, circuit) or a non-verdict PropertyResult."""
    if isinstance(max_shown, bool) or not isinstance(max_shown, int) or max_shown < 1:
        return _nonverdict(
            name,
            "skipped",
            f"skipped: max_shown must be a positive integer (got {max_shown!r}).",
            f"invalid max_shown: {max_shown!r}",
            {"max_shown": max_shown},
        )
    if isinstance(time_axis, bool) or not isinstance(time_axis, int):
        return _invalid_time_axis(name, time_axis, None)
    got = _as_leakage_circuit(circuit)
    if got is None:
        return _nonverdict(
            name,
            "skipped",
            "skipped: expected a deltakit_stim.Circuit, stim.Circuit or parsable "
            f"circuit text (got {type(circuit).__name__}); leakage instructions "
            "need deltakit_stim to parse.",
            f"unsupported or unparsable input: {type(circuit).__name__}",
            {"input_type": type(circuit).__name__},
        )
    circ, mod = got
    try:
        tl = _scan(circ, mod)
    except _TooLarge:
        return _nonverdict(
            name,
            "inconclusive",
            f"inconclusive: more than {_MAX_EXPANDED} instructions after REPEAT "
            "expansion.",
            "expansion limit reached",
            {"max_expanded": _MAX_EXPANDED},
        )
    # ``_Timeline.round`` pads each position's coordinates to at least the
    # detector-coordinate dimension (and at least 1), so this range is valid
    # at every instruction, whether or not the circuit fails.
    dim = max(tl.dim, 1)
    if not -dim <= time_axis < dim:
        return _invalid_time_axis(name, time_axis, dim)
    if not any(k == "leak" for ev in tl.events.values() for _, k in ev):
        return _nonverdict(
            name,
            "skipped",
            "skipped: the circuit has no leakage source (no LEAKAGE(p>0) and no "
            "leakage-transport gate argument).",
            f"no leakage source ({tl.n_leak_instr} LEAKAGE instructions, all p=0)",
            {"leakage_instructions": tl.n_leak_instr},
        )
    return tl, mod, circ


_OBSERVE = ("meas", "herald", "g2")


# ---------------------------------------------------------------------------
# leakage_relaxation_coverage
# ---------------------------------------------------------------------------


def check_leakage_relaxation_coverage(
    circuit: object, max_shown: int = _MAX_SHOWN, *, time_axis: int = -1
) -> PropertyResult:
    """Every possibly leaked qubit gets a relaxation opportunity after its last leakage.

    Metric moved: logical error rate p_L of circuit-level sampling (leakage
    persists; effect not measured); the Deltakit-Stim DEM is unchanged
    (byte-identical with and without RELAX)

    End of circuit is per qubit: the point after the qubit's last measurement
    (including HERALD_LEAKAGE_EVENT) and last unitary two-qubit gate. Leakage
    after it cannot change any measurement record, so no relaxation is needed.
    A global "after the final data measurement" rule was not used: it
    exempts nothing that the per-qubit rule does not, and cannot handle
    qubits measured at different times.

    Severity ``warning``: a producer may legitimately model leakage that lasts
    until the final measurement without relaxation; this reports it rather
    than calling it a bug. A pass is a structural statement about the
    instruction stream. It says nothing about the relaxation rates.
    ``skipped`` when the input does not parse, has no leakage source (every
    plain Stim circuit) or ``time_axis`` is not a valid coordinate index;
    ``inconclusive`` beyond 2,000,000 instructions after ``REPEAT`` expansion.

    Property: ∀q with a leakage source, let s = the last source on q. Then
    ∃ a reset or RELAX(p>0) on q after s, OR no operation after s observes or
    spreads q (end-of-circuit exemption).

    Unsupported behavior / scope: meaningful on Deltakit-Stim circuits with
    leakage instructions, through the Python API or ``emlint check --circuit``
    with the optional ``deltakit_stim`` package installed. Gate semantics
    follow Deltakit-Stim 0.2.7; ``SWAP``-like gates are treated as
    interactions, not as moving leakage.
    """
    got = _prepare(_NAME_RELAX, circuit, max_shown, time_axis)
    if isinstance(got, PropertyResult):
        return got
    tl, _mod, _circ = got
    leaked = relaxed = exempt = 0
    bad: list[dict] = []
    for q in sorted(tl.events):
        ev = tl.events[q]
        srcs = [p for p, k in ev if k == "leak"]
        if not srcs:
            continue
        leaked += 1
        s = srcs[-1]
        if any(p > s and k in ("relax", "reset") for p, k in ev):
            relaxed += 1
            continue
        nxt = next(((p, k) for p, k in ev if p > s and k in _OBSERVE), None)
        if nxt is None:
            exempt += 1
            continue
        bad.append(
            {
                "qubit": q,
                "last_leakage_instruction": s,
                "last_leakage_round": tl.round(s, time_axis),
                "next_observer_instruction": nxt[0],
                "next_observer": tl.names[nxt[0]],
            }
        )
    if bad:
        lines = [
            f"qubit {b['qubit']}: last leakage at instruction #{b['last_leakage_instruction']}"
            f" (round {b['last_leakage_round']}), then {b['next_observer']} at "
            f"#{b['next_observer_instruction']} with no RELAX or reset after it"
            for b in bad
        ]
        return PropertyResult(
            name=_NAME_RELAX,
            passed=False,
            severity="warning",
            message=(
                f"{len(bad)} of {leaked} possibly leaked qubits have no relaxation "
                "opportunity after their last leakage although a later operation "
                "observes or spreads it."
            ),
            counter_example=_truncate(lines, max_shown),
            counter_example_data={"violations": bad, "exempt": exempt},
            hint="add RELAX(p) or a reset after the last LEAKAGE, or confirm the "
            "leakage is meant to persist until the final measurement",
        )
    return PropertyResult(
        name=_NAME_RELAX,
        passed=True,
        severity="warning",
        message=(
            f"All {leaked} possibly leaked qubits relax after their last leakage "
            f"({relaxed} relax, {exempt} exempt at end of circuit)."
        ),
    )


# ---------------------------------------------------------------------------
# unheralded_leakage (opt-in)
# ---------------------------------------------------------------------------


# Maximum DEM-differential confirmation builds; above this limit on a circuit
# with no structural failures, the check returns inconclusive rather than a
# silent pass.
_MAX_DEM_CONFIRMATIONS = 256

_NON_GATE_NAMES = frozenset(
    {
        "SHIFT_COORDS",
        "DETECTOR",
        "OBSERVABLE_INCLUDE",
        "QUBIT_COORDS",
        "TICK",
        "MPAD",
        "RELAX",
    }
)


def _format_args(args: list[float]) -> str:
    return f"({', '.join(repr(a) for a in args)})" if args else ""


def _format_target(t) -> str:
    """Return *t* in circuit-text form (``str`` of a GateTarget is its repr)."""
    if t.is_measurement_record_target:
        return f"rec[{t.value}]"
    if t.is_sweep_bit_target:
        return f"sweep[{t.value}]"
    return f"!{t.value}" if t.is_inverted_result_target else str(t.value)


def _strip_source_from_inst(inst, mod, qubit: int) -> list[str]:
    """Rewrite one instruction to remove leakage or transport onto *qubit*."""
    name = inst.name
    if name == "LEAKAGE":
        args = inst.gate_args_copy()
        kept = [
            t.value
            for t in inst.targets_copy()
            if t.is_qubit_target and t.value != qubit
        ]
        if not kept:
            return []
        return [f"LEAKAGE{_format_args(args)} {' '.join(str(q) for q in kept)}"]
    if name not in _NON_GATE_NAMES:
        gd = mod.gate_data(name)
        if gd.is_two_qubit_gate and gd.is_unitary:
            args = inst.gate_args_copy()
            if any(a > 0 for a in args[:4]):
                targets = inst.targets_copy()
                # (stripped?, "a b") per pair. Pairs in one instruction act in
                # sequence, so runs are emitted in their original order: a
                # reordering of overlapping pairs (CX 0 1 1 2) would change
                # the unitary, and the DEM would differ for an unrelated reason.
                pairs: list[tuple[bool, str]] = []
                for i in range(0, len(targets) - 1, 2):
                    a, b = targets[i], targets[i + 1]
                    stripped = (
                        a.is_qubit_target
                        and b.is_qubit_target
                        and qubit in (a.value, b.value)
                    )
                    pairs.append((stripped, f"{_format_target(a)} {_format_target(b)}"))
                if any(stripped for stripped, _ in pairs):
                    zero_args = [0.0] * min(4, len(args)) + list(args[4:])
                    zero_str = (
                        _format_args(zero_args)
                        if any(a != 0 for a in zero_args)
                        else ""
                    )
                    out: list[str] = []
                    for stripped, run in groupby(pairs, key=lambda p: p[0]):
                        head = name + (zero_str if stripped else _format_args(args))
                        out.append(f"{head} {' '.join(text for _, text in run)}")
                    return out
    return [str(inst)]


def _rewrite_circuit_lines(circ, mod, qubit: int, indent: str = "") -> list[str]:
    """Recursively rewrite *circ* removing leakage/transport onto *qubit*."""
    out: list[str] = []
    for inst in circ:
        if hasattr(inst, "body_copy"):
            body_lines = _rewrite_circuit_lines(
                inst.body_copy(), mod, qubit, indent + "  "
            )
            if body_lines:
                out.append(f"{indent}REPEAT {inst.repeat_count} {{")
                out.extend(body_lines)
                out.append(f"{indent}}}")
        else:
            for line in _strip_source_from_inst(inst, mod, qubit):
                out.append(f"{indent}{line}")
    return out


def _flatten_insts(circ) -> list:
    out = []
    for inst in circ:
        if hasattr(inst, "body_copy"):
            body = _flatten_insts(inst.body_copy())
            for _ in range(inst.repeat_count):
                out.extend(body)
        else:
            out.append(inst)
    return out


def _without_leakage_on(circ, mod, qubit: int):
    """The circuit with every ``LEAKAGE`` and transport source on *qubit* removed."""
    return mod.Circuit("\n".join(_rewrite_circuit_lines(circ, mod, qubit)))


def _leakage_reaches_dem(circ, mod, qubit: int, reference: str) -> bool:
    """Whether removing the leakage/transport of *qubit* changes the DEM."""
    return str(_without_leakage_on(circ, mod, qubit).detector_error_model()) != (
        reference
    )


def _source_reaches_dem(
    flat_insts: list,
    flat_lines: list[str],
    mod,
    qubit: int,
    source_pos: int,
    flat_reference: str,
) -> bool:
    """Whether removing the single source at *source_pos* on *qubit* changes the DEM."""
    replacement = _strip_source_from_inst(flat_insts[source_pos], mod, qubit)
    modified = flat_lines[:source_pos] + replacement + flat_lines[source_pos + 1 :]
    return str(mod.Circuit("\n".join(modified)).detector_error_model()) != (
        flat_reference
    )


def check_unheralded_leakage(
    circuit: object, max_shown: int = _MAX_SHOWN, *, time_axis: int = -1
) -> PropertyResult:
    """Every consequential leakage source is covered by a detector-referenced herald.

    Metric moved: effective distance d_eff (optimistic: the unheralded source is
    a missing mechanism of the Deltakit-Stim DEM), calibration error

    Why: Deltakit-Stim 0.2.7 emits leakage into the DEM only through herald
    detectors. EMPIRICAL: without heralds (or when a herald is read only inside
    a mixed detector whose leaked qubit's measurement cancels it, or when the
    leaked qubit's measurement is in no detector) the DEM is identical to that
    of the circuit with LEAKAGE removed, so the source is absent from the DEM,
    silently.

    Severity ``warning``, opt-in: a circuit meant only for sampling (not for
    DEM-based decoding) may deliberately omit heralds. ``skipped`` when the
    input does not parse, has no leakage source (every plain Stim circuit) or
    ``time_axis`` is not a valid coordinate index; ``inconclusive`` beyond
    2,000,000 instructions after ``REPEAT`` expansion, or when no structural
    failure was found and DEM-differential confirmation cannot run (more than
    256 heralded leaking qubits, or ``detector_error_model()`` raises).

    Property: for every leakage source s on q, let n = the next reset of q
    after s (or the circuit end). If some operation in (s, n) observes or
    spreads q, then some HERALD_LEAKAGE_EVENT on q in (s, n) has a record
    referenced by a DETECTOR; for direct ``LEAKAGE`` sources, removing the
    source also changes the Deltakit-Stim DEM. Sources with no observing or
    spreading operation before the next reset are exempt.

    Unsupported behavior / scope: meaningful on Deltakit-Stim circuits with
    leakage instructions whose DEM feeds a decoder, through the Python API or
    ``emlint check --circuit`` with ``deltakit_stim`` installed. The DEM
    behaviour it guards was measured with Deltakit-Stim 0.2.7 only. Known
    limitations: (1) two-qubit leakage-transport sources are checked
    structurally only, because Deltakit-Stim 0.2.7's ``detector_error_model()``
    does not emit DEM mechanisms for two-qubit transport arguments; (2)
    DEM-differential confirmation checks whether removing a ``LEAKAGE`` source
    changes the DEM, so a source whose own herald is ignored but whose leakage
    reaches the DEM through a partner's herald (or when >256 total sources fall
    back to per-qubit confirmation) still changes the DEM.
    """
    got = _prepare(_NAME_UNHERALDED, circuit, max_shown, time_axis)
    if isinstance(got, PropertyResult):
        return got
    tl, mod, circ = got
    used = {r for recs, _c, _p in tl.detectors for r in recs}
    good_herald = {(q, p) for r, (q, p) in tl.herald_rec.items() if r in used}
    n_src = n_exempt = 0
    bad: dict[int, dict] = {}
    heralded: dict[int, list[int]] = {}
    for q in sorted(tl.events):
        ev = tl.events[q]
        for s, k in ev:
            if k != "leak":
                continue
            n_src += 1
            n = next((p for p, kk in ev if p > s and kk == "reset"), float("inf"))
            # ``p <= n``: a measure-reset (``MR``) records its measurement and
            # its reset at one position, and it measures before it resets.
            if not any(s < p <= n and kk in _OBSERVE for p, kk in ev):
                n_exempt += 1
                continue
            hs = [p for p, kk in ev if kk == "herald" and s < p < n]
            if any((q, p) in good_herald for p in hs):
                # Deltakit-Stim 0.2.7 emits DEM error mechanisms for direct
                # LEAKAGE instructions only (not two-qubit transport args), so
                # DEM-differential confirmation applies to direct LEAKAGE
                # sources; transport sources are verified structurally above.
                if tl.names[s] == "LEAKAGE":
                    heralded.setdefault(q, []).append(s)
                continue
            b = bad.setdefault(
                q,
                {
                    "qubit": q,
                    "sources": 0,
                    "first_instruction": s,
                    "first_round": tl.round(s, time_axis),
                    "herald_without_detector": False,
                    "herald_not_in_dem": False,
                    "_structural_sources": 0,
                },
            )
            b["sources"] += 1
            b["_structural_sources"] += 1
            b["herald_without_detector"] |= bool(hs)
    # A herald that a DETECTOR references does
    # not always bring the leakage into the Deltakit-Stim DEM (a herald read
    # only inside a detector that also reads the leaked qubit's measurement,
    # or a leaked qubit whose measurement no detector reads). Confirm each
    # structurally heralded source (or qubit when total sources > 256) against
    # the DEM itself; never discard already-proven structural violations.
    unconfirmed: dict[int, list[int]] = {}
    dem_incomplete_reason: str | None = None
    if heralded:
        total_heralded_sources = sum(len(srcs) for srcs in heralded.values())
        if len(heralded) > _MAX_DEM_CONFIRMATIONS:
            dem_incomplete_reason = (
                f"{len(heralded)} heralded leaking qubits exceed "
                f"the {_MAX_DEM_CONFIRMATIONS} whose DEM contribution is confirmed"
            )
            if not bad:
                return _nonverdict(
                    _NAME_UNHERALDED,
                    "inconclusive",
                    f"inconclusive: {dem_incomplete_reason}.",
                    "DEM confirmation limit reached",
                    {"max_dem_confirmations": _MAX_DEM_CONFIRMATIONS},
                )
        else:
            try:
                if total_heralded_sources <= _MAX_DEM_CONFIRMATIONS:
                    flat_insts = _flatten_insts(circ)
                    flat_lines = [str(inst) for inst in flat_insts]
                    flat_reference = str(
                        mod.Circuit("\n".join(flat_lines)).detector_error_model()
                    )
                    for q in sorted(heralded):
                        bad_srcs = [
                            s
                            for s in heralded[q]
                            if not _source_reaches_dem(
                                flat_insts, flat_lines, mod, q, s, flat_reference
                            )
                        ]
                        if bad_srcs:
                            unconfirmed[q] = bad_srcs
                else:
                    reference = str(circ.detector_error_model())
                    for q in sorted(heralded):
                        if not _leakage_reaches_dem(circ, mod, q, reference):
                            unconfirmed[q] = heralded[q]
            except (ValueError, AttributeError) as exc:
                dem_incomplete_reason = (
                    "the DEM could not be built to confirm that the heralds "
                    f"bring leakage into it ({exc})"
                )
                if not bad:
                    return _nonverdict(
                        _NAME_UNHERALDED,
                        "inconclusive",
                        f"inconclusive: {dem_incomplete_reason}.",
                        "DEM not buildable",
                        {"dem_error": str(exc)},
                    )
    for q in sorted(unconfirmed):
        srcs = unconfirmed[q]
        if q in bad:
            b = bad[q]
            b["sources"] += len(srcs)
            if srcs[0] < b["first_instruction"]:
                b["first_instruction"] = srcs[0]
                b["first_round"] = tl.round(srcs[0], time_axis)
            b["herald_not_in_dem"] = True
        else:
            bad[q] = {
                "qubit": q,
                "sources": len(srcs),
                "first_instruction": srcs[0],
                "first_round": tl.round(srcs[0], time_axis),
                "herald_without_detector": False,
                "herald_not_in_dem": True,
                "_structural_sources": 0,
            }
    if bad:
        rows = []
        lines = []
        any_structural = False
        any_unconfirmed = False
        for q in sorted(bad):
            b = bad[q]
            struct_n = b.pop("_structural_sources")
            any_structural |= struct_n > 0
            any_unconfirmed |= bool(b["herald_not_in_dem"])
            rows.append(b)
            if struct_n == 0 and b["herald_not_in_dem"]:
                line = (
                    f"qubit {b['qubit']}: {b['sources']} leakage source(s), "
                    f"first at instruction #{b['first_instruction']} "
                    f"(round {b['first_round']}); heralded and detected, but "
                    "the DEM does not change when its leakage is removed "
                    "(herald read only inside a mixed detector, or the "
                    "qubit's measurement in no detector)"
                )
            else:
                line = (
                    f"qubit {b['qubit']}: {b['sources']} unheralded leakage "
                    f"source(s), first at instruction #{b['first_instruction']} "
                    f"(round {b['first_round']})"
                    + (
                        "; a herald exists but no DETECTOR uses it"
                        if b["herald_without_detector"]
                        else ""
                    )
                    + (
                        "; also has heralded source(s) where the DEM does not "
                        "change when its leakage is removed"
                        if b["herald_not_in_dem"]
                        else ""
                    )
                )
            lines.append(line)
        if any_structural and any_unconfirmed:
            reason_text = (
                "lack a detector-referenced HERALD_LEAKAGE_EVENT or do not "
                "reach the Deltakit-Stim DEM"
            )
            hint_text = (
                "add HERALD_LEAKAGE_EVENT before the measurement of each "
                "unheralded qubit, reference it from a pure herald DETECTOR, "
                "and ensure the qubit's measurement is covered by a DETECTOR"
            )
        elif any_unconfirmed:
            reason_text = (
                "are heralded and detected, but do not change the " "Deltakit-Stim DEM"
            )
            hint_text = (
                "reference each HERALD_LEAKAGE_EVENT from a pure herald "
                "DETECTOR and ensure the leaked qubit's measurement is read "
                "by a DETECTOR"
            )
        else:
            reason_text = (
                "are not covered by a detector-referenced HERALD_LEAKAGE_EVENT"
            )
            hint_text = (
                "add HERALD_LEAKAGE_EVENT before the measurement of each such "
                "qubit and a DETECTOR on its record"
            )
        msg = (
            f"{sum(b['sources'] for b in rows)} of {n_src} leakage sources on "
            f"{len(rows)} qubits {reason_text}; Deltakit-Stim omits them from "
            "the DEM."
        )
        data: dict[str, object] = {"violations": rows, "exempt": n_exempt}
        if dem_incomplete_reason is not None:
            msg += (
                f" (Additionally, DEM confirmation was skipped for "
                f"{len(heralded)} structurally heralded qubit(s): "
                f"{dem_incomplete_reason}.)"
            )
            data["dem_confirmation_incomplete"] = dem_incomplete_reason
        return PropertyResult(
            name=_NAME_UNHERALDED,
            passed=False,
            severity="warning",
            message=msg,
            counter_example=_truncate(lines, max_shown),
            counter_example_data=data,
            hint=hint_text,
        )
    return PropertyResult(
        name=_NAME_UNHERALDED,
        passed=True,
        severity="warning",
        message=(
            f"All {n_src - n_exempt} consequential leakage sources are heralded "
            f"({n_exempt} exempt)."
        ),
    )
