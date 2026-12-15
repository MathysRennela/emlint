"""Circuit-input mode of ``distance``: refutation with circuit fault and hook attribution.

Refutes a declared ``expected_distance`` (the code distance) on a
``stim.Circuit`` or :class:`~emlint.circuits.context.CircuitContext` by
lowering the circuit to its detector error model, running the production DEM
refutation check (:func:`emlint.checks.distance.check_distance`), confirming
every witness mechanism against the circuit via Stim's
``explain_detector_error_model_errors``, and naming any ancilla hook culprit
in the witness.

Layers never import upward: this module lives in ``emlint.circuits`` and
imports downward from ``emlint.checks.distance``.

Contract:
- **Refutation only:** never certifies a pass on a circuit input. Every
  non-refuting outcome is ``inconclusive`` (or ``skipped`` on invalid/missing
  arguments or an unbuildable DEM).
- **Soundness under approximation:** if the circuit's model was built with
  ``approximate_disjoint_errors=True``, or if Stim cannot explain every witness
  mechanism as circuit faults, refutation is withheld as ``inconclusive``.
- **Bounded size and time:** rejects circuits exceeding
  ``_MAX_FLATTENED_INSTRUCTIONS`` (1,000,000) before lowering or flattening,
  and accounts for lowering, DEM search, and hook attribution under one
  end-to-end ``time_budget_s`` deadline.
"""

from __future__ import annotations

import dataclasses
import math
from typing import Any

import stim

from emlint.checks._repeat import _semantic_view
from emlint.checks.distance import (
    _MAX_COMBINATIONS,
    _distance_search_model,
    _distance_skipped,
    _distance_target_argument_error,
    _distance_time_budget,
    _tree_mechanism_count,
    check_distance as _production_check_distance,
)
from emlint.checks.graph import _distance_now
from emlint.model import ErrorMechanism, ErrorModel
from emlint.report import PropertyResult

from ._common import (
    _MAX_FLATTENED_INSTRUCTIONS,
    _as_circuit,
    _expanded_instruction_count,
)
from .context import CircuitContext
from .frontend import from_circuit

_CIRCUIT_ANNOTATIONS = frozenset(
    {"DETECTOR", "OBSERVABLE_INCLUDE", "TICK", "QUBIT_COORDS", "SHIFT_COORDS", "MPAD"}
)


def _circuit_qubits(inst: stim.CircuitInstruction) -> list[int]:
    return [t.value for t in inst.targets_copy() if t.is_qubit_target]


def _measures(inst: stim.CircuitInstruction) -> bool:
    return (
        inst.name not in _CIRCUIT_ANNOTATIONS
        and stim.gate_data(inst.name).produces_measurements
    )


def _circuit_data_qubits(insts: list[stim.CircuitInstruction]) -> dict[int, str]:
    """Data qubits and the Paulis that flip their final measurement.

    Data qubits are measured after the last ``TICK`` and never before it; the
    value is the set of Paulis that flip that measurement (``"XY"`` for a
    Z-basis, ``"ZY"`` for an X-basis, ``"XZ"`` for a Y-basis measurement).
    """
    measurement_indices = [k for k, inst in enumerate(insts) if _measures(inst)]
    if not measurement_indices:
        return {}
    last_measurement = measurement_indices[-1]
    ticks = [
        k
        for k, inst in enumerate(insts)
        if inst.name == "TICK" and k < last_measurement
    ]
    start = ticks[-1] + 1 if ticks else 0
    earlier = {
        q for inst in insts[:start] if _measures(inst) for q in _circuit_qubits(inst)
    }
    out: dict[int, str] = {}
    for inst in insts[start:]:
        if not _measures(inst):
            continue
        name = inst.name
        flips = "ZY" if "X" in name[1:] else "XZ" if "Y" in name[1:] else "XY"
        for q in _circuit_qubits(inst):
            if q not in earlier:
                out[q] = flips
    return out


def _ancilla_hook(
    insts: list[stim.CircuitInstruction],
    offset: int,
    qubit: int,
    paulis: dict[int, str],
    data: dict[int, str],
) -> dict[str, object] | None:
    """Hook attribution of a fault with one ancilla component after instruction ``offset``.

    ``paulis`` is the fault (qubit -> Pauli), with ``qubit`` its only ancilla
    component. It is propagated through the unitary gates up to the ancilla's
    next measurement or reset; it is a hook when it ends on at least two data
    qubits and on more data qubits than it started with (the ancilla part
    spread), after one of the ancilla's two-qubit gates. Only data Paulis that
    flip the qubit's final measurement count. Returns the gate, partner, CNOT
    layer (position among the ancilla's two-qubit gates since its last reset or
    measurement) and data qubits reached, or ``None``.
    """

    def _on_qubit(inst: stim.CircuitInstruction) -> bool:
        return inst.name not in _CIRCUIT_ANNOTATIONS and qubit in _circuit_qubits(inst)

    def _stops(inst: stim.CircuitInstruction) -> bool:
        if not _on_qubit(inst):
            return False
        gd = stim.gate_data(inst.name)
        return gd.produces_measurements or gd.is_reset

    def _qubit_pairs(inst: stim.CircuitInstruction) -> list[tuple[int, int]]:
        targets = inst.targets_copy()
        pairs: list[tuple[int, int]] = []
        for i in range(0, len(targets) - 1, 2):
            a, b = targets[i], targets[i + 1]
            if a.is_qubit_target and b.is_qubit_target:
                pairs.append((a.value, b.value))
        return pairs

    def _two_qubit_pairs_on(inst: stim.CircuitInstruction) -> list[tuple[int, int]]:
        gd = stim.gate_data(inst.name)
        if not gd.is_two_qubit_gate or not gd.is_unitary:
            return []
        return [pair for pair in _qubit_pairs(inst) if qubit in pair]

    n = 1 + max((q for inst in insts for q in _circuit_qubits(inst)), default=0)
    ps = stim.PauliString(n)
    for q, pauli in paulis.items():
        ps[q] = pauli
    segment = stim.Circuit()
    end = len(insts)
    for k in range(offset + 1, len(insts)):
        if _stops(insts[k]):
            end = k
            break
        name = insts[k].name
        if name not in _CIRCUIT_ANNOTATIONS and stim.gate_data(name).is_unitary:
            segment.append(insts[k])
    spread = ps.after(segment) if len(segment) else ps
    reached = [q for q in sorted(data) if "_XYZ"[spread[q]] in data[q]]
    begin = 0
    for k in range(offset, -1, -1):
        if _stops(insts[k]):
            begin = k + 1
            break
    layer, total, gate_at = 0, 0, -1
    for k in range(begin, end):
        pair_count = len(_two_qubit_pairs_on(insts[k]))
        if pair_count:
            total += pair_count
            if k <= offset:
                layer, gate_at = total, k
    direct = sum(1 for q, p in paulis.items() if q in data and p in data[q])
    if len(reached) < 2 or len(reached) <= direct or gate_at < 0:
        return None
    pairs = _qubit_pairs(insts[gate_at])
    partner = next(
        (b if a == qubit else a for a, b in reversed(pairs) if qubit in (a, b)),
        None,
    )
    return {
        "gate": insts[gate_at].name,
        "partner": partner,
        "cnot_layer": layer,
        "cnot_layers_in_round": total,
        "data_reached": reached,
    }


def _distance_hook_culprits(
    circuit: stim.Circuit,
    witness: list[ErrorMechanism],
    *,
    deadline: float | None = None,
) -> tuple[list[dict[str, object]], str | None]:
    """Name the ancilla hooks among a witness's mechanisms (absorbs ``hook_error_ordering``).

    Returns ``(hooks, incomplete_reason)``. For each witness mechanism, every
    circuit fault location Stim explains (``explain_detector_error_model_errors``)
    with exactly one ancilla component (a qubit not in the final measurement
    layer) is propagated; one whose ancilla part spreads so that it ends on two
    or more data qubits, after a two-qubit gate, is a hook. At most one hook is
    reported per mechanism.

    Respects ``_MAX_FLATTENED_INSTRUCTIONS`` and ``deadline``: if either binds,
    returns the hooks found so far together with ``"expansion_limit"`` or
    ``"time_budget_exhausted"`` instead of flattening or running unboundedly.
    """
    if _expanded_instruction_count(circuit, _MAX_FLATTENED_INSTRUCTIONS) > (
        _MAX_FLATTENED_INSTRUCTIONS
    ):
        return [], "expansion_limit"
    if deadline is not None and _distance_now() >= deadline:
        return [], "time_budget_exhausted"

    flat = circuit.flattened()
    insts = [i for i in flat if isinstance(i, stim.CircuitInstruction)]
    data = _circuit_data_qubits(insts)
    hooks: list[dict[str, object]] = []
    for pos, mech in enumerate(witness):
        if deadline is not None and _distance_now() >= deadline:
            return hooks, "time_budget_exhausted"
        dem_filter = stim.DetectorErrorModel()
        targets: list[Any] = [
            stim.target_relative_detector_id(d) for d in sorted(mech.detectors)
        ]
        targets += [
            stim.target_logical_observable_id(o) for o in sorted(mech.observables)
        ]
        dem_filter.append("error", 0.5, targets)
        try:
            explained = flat.explain_detector_error_model_errors(
                dem_filter=dem_filter, reduce_to_one_representative_error=False
            )
        except ValueError:
            continue
        locations = [loc for ex in explained for loc in ex.circuit_error_locations]
        # Prefer a bare ancilla fault (the canonical hook) over an equivalent
        # fault with data components.
        locations.sort(key=lambda loc: len(loc.flipped_pauli_product))
        found: dict[str, object] | None = None
        for idx, loc in enumerate(locations):
            if deadline is not None and (idx & 15) == 0 and _distance_now() >= deadline:
                return hooks, "time_budget_exhausted"
            prod = loc.flipped_pauli_product
            ancillas = [t for t in prod if t.gate_target.value not in data]
            if len(ancillas) != 1 or not loc.stack_frames:
                continue
            paulis = {
                t.gate_target.value: (
                    "X"
                    if t.gate_target.is_x_target
                    else "Y" if t.gate_target.is_y_target else "Z"
                )
                for t in prod
            }
            anc = ancillas[0].gate_target.value
            offset = loc.stack_frames[0].instruction_offset
            hook = _ancilla_hook(insts, offset, anc, paulis, data)
            if hook is not None:
                found = {
                    "witness_position": pos,
                    "ancilla": anc,
                    "ancilla_coords": list(ancillas[0].coords),
                    "pauli": paulis[anc],
                    "tick": loc.tick_offset,
                    **hook,
                }
                break
        if found:
            hooks.append(found)
    return hooks, None


_PAULI_CHANNEL_1_INDEX = {"X": 0, "Y": 1, "Z": 2}
_PAULI_CHANNEL_2_INDEX = {
    "IX": 0,
    "IY": 1,
    "IZ": 2,
    "XI": 3,
    "XX": 4,
    "XY": 5,
    "XZ": 6,
    "YI": 7,
    "YX": 8,
    "YY": 9,
    "YZ": 10,
    "ZI": 11,
    "ZX": 12,
    "ZY": 13,
    "ZZ": 14,
}


def _pauli_mul(a: str, b: str) -> str:
    """Multiply two single-qubit Pauli letters modulo global phase."""
    if a == "I":
        return b
    if b == "I":
        return a
    if a == b:
        return "I"
    return ({"X", "Y", "Z"} - {a, b}).pop()


def _site_combined_pauli_realisable(group: list[Any]) -> bool:
    """True iff multiple witness locations on one atomic fault site can occur together.

    In one shot, an atomic Stim noise site applies at most one Pauli branch.
    When two or more witness mechanisms explain through the same site, their
    combined effect is physically realisable only if their Pauli product has
    strictly positive probability at that site.
    """
    it = group[0].instruction_targets
    gate = it.gate
    args = list(it.args)
    qubits = [t.gate_target.value for t in it.targets_in_range]
    combined = {q: "I" for q in qubits}
    for loc in group:
        for term in loc.flipped_pauli_product:
            q = term.gate_target.value
            if q not in combined:
                return False
            p = (
                "X"
                if term.gate_target.is_x_target
                else "Y" if term.gate_target.is_y_target else "Z"
            )
            combined[q] = _pauli_mul(combined[q], p)
    pauli_word = "".join(combined[q] for q in qubits)
    if gate == "DEPOLARIZE1" and len(qubits) == 1 and len(args) == 1:
        p_err = args[0]
        return (1.0 - p_err > 0.0) if pauli_word == "I" else (p_err > 0.0)
    if gate == "DEPOLARIZE2" and len(qubits) == 2 and len(args) == 1:
        p_err = args[0]
        return (1.0 - p_err > 0.0) if pauli_word == "II" else (p_err > 0.0)
    if gate == "PAULI_CHANNEL_1" and len(qubits) == 1 and len(args) == 3:
        if pauli_word == "I":
            return 1.0 - sum(args) > 0.0
        idx = _PAULI_CHANNEL_1_INDEX.get(pauli_word)
        return idx is not None and args[idx] > 0.0
    if gate == "PAULI_CHANNEL_2" and len(qubits) == 2 and len(args) == 15:
        if pauli_word == "II":
            return 1.0 - sum(args) > 0.0
        idx = _PAULI_CHANNEL_2_INDEX.get(pauli_word)
        return idx is not None and args[idx] > 0.0
    return False


def _witness_locations_mutually_compatible(explained: list[Any]) -> bool:
    """True iff the single-location explanations of a witness can co-occur in one shot."""
    by_site: dict[tuple[Any, ...], list[Any]] = {}
    for ex in explained:
        for loc in ex.circuit_error_locations:
            it = loc.instruction_targets
            if it.gate == "ELSE_CORRELATED_ERROR":
                return False
            frames = tuple(
                (f.instruction_offset, f.iteration_index) for f in loc.stack_frames
            )
            site_key = (frames, it.target_range_start, it.target_range_end)
            by_site.setdefault(site_key, []).append(loc)
    return all(
        _site_combined_pauli_realisable(group)
        for group in by_site.values()
        if len(group) > 1
    )


def _witness_symptoms(flat: Any, indices: Any) -> list[list[str]]:
    """Target names (``D<i>``, ``L<k>``) of each witness mechanism's symptom."""
    return [
        [f"D{d}" for d in sorted(flat[i].detectors)]
        + [f"L{o}" for o in sorted(flat[i].observables)]
        for i in indices
    ]


def _budget_exhausted_result(
    *,
    expected_distance: int,
    budget: float,
    elapsed: float,
    dem_decomposed: bool | None,
) -> PropertyResult:
    return PropertyResult(
        name="distance",
        passed=False,
        severity="error",
        status="inconclusive",
        message=(
            "circuit input: inconclusive: the distance search stopped at its "
            f"time budget ({budget:.3g} s, after {elapsed:.3g} s) without a "
            "witness below the target; not a pass."
        ),
        counter_example="time budget exhausted before a witness was found",
        counter_example_data={
            "input": "circuit",
            "dem_decomposed": dem_decomposed,
            "expected_distance": expected_distance,
            "time_budget_s": budget,
            "elapsed_s": elapsed,
            "time_budget_exhausted": True,
            "certified_pass_excluded": True,
        },
    )


def check_distance(
    source: object,
    expected_distance: int | None = None,
    *,
    max_search_weight: int = 4,
    method: str = "graph",
    limit: int = 4,
    max_combinations: int = _MAX_COMBINATIONS,
    max_radius: int | None = None,
    max_nodes: int = _MAX_COMBINATIONS,
    report_ambiguity: bool = False,
    time_budget_s: float | None = None,
) -> PropertyResult:
    """Refute a declared ``expected_distance`` on a circuit, naming fault and hook culprits.

    Opt-in and refutation only:
    accepts a ``stim.Circuit``, :class:`~emlint.circuits.context.CircuitContext`,
    or raw circuit text with a declared positive integer ``expected_distance``
    (the code distance). The circuit's detector error model (a supplied
    ``CircuitContext``'s model, else Stim's undecomposed DEM) goes through
    :func:`emlint.checks.distance.check_distance` for bounded search and GF(2)
    re-validation. A re-validated witness below the target is confirmed against
    the circuit via ``stim.Circuit.explain_detector_error_model_errors`` and
    fails as "Circuit distance below declared code distance" with one circuit
    fault location per witness mechanism plus any ancilla hook culprits. Every
    other outcome stays ``inconclusive`` (or ``skipped``); it never passes.

    Property: no independently re-validated and circuit-confirmed logical-fault
    witness of weight strictly below ``expected_distance`` is found within the
    size and time budgets.

    Unsupported behavior / scope: never certifies that a circuit achieves its
    declared distance; refutation is withheld as ``inconclusive`` when the
    supplied context was lowered with ``approximate_disjoint_errors=True`` or
    when Stim cannot explain every witness mechanism. Circuits exceeding
    1,000,000 flattened instructions return ``inconclusive`` before lowering or
    flattening. End-to-end ``time_budget_s`` bounds lowering, DEM search, and
    hook attribution (default: size-dependent 2 s + 0.5 ms per mechanism,
    capped at 10 s); if the budget expires during hook attribution after a
    witness is already confirmed, the refutation stands with
    ``hooks_incomplete_reason="time_budget_exhausted"``.
    """
    invalid = _distance_target_argument_error(method, expected_distance)
    if invalid is not None:
        return invalid
    if not isinstance(report_ambiguity, bool):
        return _distance_skipped(
            "skipped: report_ambiguity must be a boolean "
            f"(got {report_ambiguity!r}).",
            f"invalid report_ambiguity: {report_ambiguity!r}",
            {"report_ambiguity": report_ambiguity},
        )
    if time_budget_s is not None and (
        isinstance(time_budget_s, bool)
        or not isinstance(time_budget_s, (int, float))
        or not time_budget_s > 0
    ):
        return _distance_skipped(
            f"skipped: time_budget_s must be a positive number (got {time_budget_s!r}).",
            f"invalid time_budget_s: {time_budget_s!r}",
            {"time_budget_s": time_budget_s},
        )

    circuit = _as_circuit(source)
    if circuit is None:
        inner = getattr(source, "circuit", source)
        inner_type = type(inner).__name__
        return _distance_skipped(
            f"skipped: expected a stim.Circuit or CircuitContext (got {inner_type}).",
            f"unsupported input type: {inner_type}",
            {"input": "circuit", "input_type": inner_type},
        )
    if expected_distance is None:
        return _distance_skipped(
            "skipped: circuit input needs a declared expected_distance (the code "
            "distance); the circuit mode is refutation only.",
            "Circuit input without expected_distance.",
            {"input": "circuit"},
        )

    expanded = _expanded_instruction_count(circuit, _MAX_FLATTENED_INSTRUCTIONS)
    if expanded > _MAX_FLATTENED_INSTRUCTIONS:
        return PropertyResult(
            name="distance",
            passed=False,
            severity="error",
            status="inconclusive",
            message=(
                "circuit input: inconclusive: expanded circuit exceeds the "
                f"instruction limit ({_MAX_FLATTENED_INSTRUCTIONS:,}); no "
                "distance search ran."
            ),
            counter_example=(
                f"expanded circuit exceeds {_MAX_FLATTENED_INSTRUCTIONS:,} instructions"
            ),
            counter_example_data={
                "input": "circuit",
                "expected_distance": expected_distance,
                "instruction_limit": _MAX_FLATTENED_INSTRUCTIONS,
                "certified_pass_excluded": True,
            },
        )

    t_start = _distance_now()
    explicit_budget: float | None = (
        None if time_budget_s is None else float(time_budget_s)
    )

    is_context = isinstance(source, CircuitContext)
    source_opts = dict(source.dem_options) if is_context else {}
    decomposed: bool | None = (
        bool(source_opts.get("decompose_errors", False)) if is_context else False
    )
    if is_context:
        model = source.model
        if not isinstance(model, ErrorModel):
            return _distance_skipped(
                f"skipped: Stim could not build the detector error model "
                f"({source.dem_error}).",
                "Circuit without a detector error model.",
                {"input": "circuit", "dem_error": source.dem_error},
            )
    else:
        # Undecomposed on purpose: each mechanism is then one fault class, so
        # every witness mechanism can be matched to a single circuit fault
        # location (checked before a refutation is reported, below).
        # Decomposition would split a fault's symptom into components with no
        # single circuit location of their own.
        ctx = from_circuit(circuit)
        if ctx.model is None:
            return _distance_skipped(
                f"skipped: Stim could not build the detector error model "
                f"({ctx.dem_error}).",
                "Circuit without a detector error model.",
                {"input": "circuit", "dem_error": ctx.dem_error},
            )
        model = ctx.model

    total_budget = (
        _distance_time_budget(_tree_mechanism_count(model.error_mechanisms))
        if explicit_budget is None
        else explicit_budget
    )
    deadline = math.inf if math.isinf(total_budget) else t_start + total_budget
    remaining = math.inf if math.isinf(deadline) else deadline - _distance_now()
    if remaining <= 0:
        return _budget_exhausted_result(
            expected_distance=expected_distance,
            budget=total_budget,
            elapsed=_distance_now() - t_start,
            dem_decomposed=decomposed,
        )

    result = _production_check_distance(
        model,
        expected_distance,
        max_search_weight=max_search_weight,
        method=method,
        limit=limit,
        max_combinations=max_combinations,
        max_radius=max_radius,
        max_nodes=max_nodes,
        report_ambiguity=report_ambiguity,
        time_budget_s=remaining,
    )
    data = dict(result.counter_example_data or {})
    data.update({"input": "circuit", "dem_decomposed": decomposed})
    if data.get("time_budget_exhausted"):
        elapsed = _distance_now() - t_start
        data["time_budget_s"] = total_budget
        data["elapsed_s"] = elapsed
        return _budget_exhausted_result(
            expected_distance=expected_distance,
            budget=total_budget,
            elapsed=elapsed,
            dem_decomposed=decomposed,
        )
    if result.status != "verdict" or result.passed:
        return dataclasses.replace(
            result,
            message="circuit input: " + result.message,
            counter_example_data=data,
        )

    def _withheld(reason: str) -> PropertyResult:
        # The DEM witness is real, but not confirmed as a circuit logical error:
        # no circuit-distance verdict.
        data["circuit_refutation_withheld"] = reason
        return dataclasses.replace(
            result,
            status="inconclusive",
            passed=False,
            message=(
                "circuit input: inconclusive: the detector error model witness "
                f"is not confirmed in the circuit ({reason}). " + result.message
            ),
            counter_example_data=data,
        )

    if source_opts.get("approximate_disjoint_errors"):
        return _withheld(
            "the model was built with approximate_disjoint_errors, which can "
            "invent faults the circuit does not have"
        )
    if decomposed:
        return _withheld(
            "the model was built with decompose_errors=True; circuit "
            "refutations require an undecomposed model"
        )
    if "witness_indices" not in data:
        return _withheld("no witness mechanisms to map to circuit faults")
    # Witness indices index the production search model (semantic view with
    # cancelling rate-1 pairs zeroed, then flattened with p = 0 dropped), not
    # ``model.flattened()``.
    flat = _distance_search_model(_semantic_view(model)).flattened()
    locations: list[str] = []
    dem_filter = stim.DetectorErrorModel()
    for i in data["witness_indices"]:
        mech = flat[i]
        targets: list[Any] = [
            stim.target_relative_detector_id(d) for d in sorted(mech.detectors)
        ]
        targets += [
            stim.target_logical_observable_id(o) for o in sorted(mech.observables)
        ]
        dem_filter.append("error", 0.5, targets)
    try:
        explained = circuit.explain_detector_error_model_errors(
            dem_filter=dem_filter, reduce_to_one_representative_error=True
        )
    except ValueError:
        explained = []
    if len(explained) != len(data["witness_indices"]) or not all(
        ex.circuit_error_locations for ex in explained
    ):
        return _withheld(
            "Stim explained only part of the witness as circuit faults; the "
            "model may not match the circuit"
        )
    # Each witness mechanism must be realised by ONE circuit fault location whose
    # own effect is exactly that mechanism's symptom. Only then is the number of
    # circuit faults at most the witness weight, so a witness lighter than the
    # declared distance is a set of circuit faults lighter than it.
    #
    # For an undecomposed model the explanation check above already ensures
    # this: with reduce_to_one_representative_error=True, Stim returns one
    # location per explained mechanism, and its terms are that mechanism's
    # symptom. The comparison below checks it again, so that a change in that
    # Stim behaviour withholds the refutation instead of reporting it.
    expected_symptoms = sorted(
        tuple(sorted(str(t) for t in symptom))
        for symptom in _witness_symptoms(flat, data["witness_indices"])
    )
    realised_symptoms = sorted(
        tuple(sorted(str(t.dem_target) for t in ex.dem_error_terms))
        for ex in explained
        if len(ex.circuit_error_locations) == 1
    )
    if realised_symptoms != expected_symptoms:
        return _withheld(
            "a witness mechanism is not realised by a single circuit fault "
            "location with its own symptom, so the witness weight does not bound "
            "the number of circuit faults"
        )
    if not _witness_locations_mutually_compatible(explained):
        return _withheld(
            "two witness mechanisms map to mutually exclusive branches of the "
            "same circuit noise instruction and cannot occur together in one shot"
        )
    for ex in explained:
        for loc in ex.circuit_error_locations:
            paulis = " ".join(
                (
                    "X"
                    if t.gate_target.is_x_target
                    else "Y" if t.gate_target.is_y_target else "Z"
                )
                + str(t.gate_target.value)
                for t in loc.flipped_pauli_product
            )
            locations.append(
                f"{paulis or 'measurement flip'} at {loc.instruction_targets.gate} "
                f"(tick {loc.tick_offset})"
            )
    data["circuit_witness_locations"] = locations

    hook_deadline = None if math.isinf(deadline) else deadline
    hooks, hooks_incomplete = _distance_hook_culprits(
        circuit, [flat[i] for i in data["witness_indices"]], deadline=hook_deadline
    )
    data["hooks"] = hooks
    if hooks_incomplete is not None:
        data["hooks_incomplete_reason"] = hooks_incomplete
    hook_text = "; ".join(
        f"ancilla q{h['ancilla']} {h['ancilla_coords']}: {h['pauli']} after "
        f"{h['gate']} with q{h['partner']} at tick {h['tick']} (CNOT layer "
        f"{h['cnot_layer']} of {h['cnot_layers_in_round']}) spreads to data qubits "
        f"{h['data_reached']}"
        for h in hooks
    )
    weight = data.get("distance")
    hook_note = (
        f"; it contains {len(hooks)} ancilla hook(s) of the CNOT order" if hooks else ""
    )
    if hooks_incomplete is not None:
        hook_note += f" (hook attribution omitted: {hooks_incomplete})"
    return dataclasses.replace(
        result,
        message=(
            f"Circuit distance below declared code distance: a re-validated "
            f"logical-error witness of weight {weight} < {expected_distance}"
            f"{hook_note}. " + result.message
        ),
        counter_example=(
            (result.counter_example or "")
            + (
                f" Circuit fault locations: {'; '.join(locations)}."
                if locations
                else ""
            )
            + (f" Hook culprit(s): {hook_text}." if hooks else "")
        ),
        counter_example_data=data,
    )
