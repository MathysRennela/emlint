"""Circuit-tier checks (the ``circlint`` minimal slice).

These checks consume a ``stim.Circuit`` rather than an ``ErrorModel``, so they
cannot satisfy the DEM check contract ``Callable[[ErrorModel], PropertyResult]``
and live in their own module and registry (``EXPERIMENTAL_CIRCUIT_CHECKS``).
They return the shared ``PropertyResult`` so reporting and the 0/1/2 exit
semantics are unchanged.

Scope boundary: circuit checks establish properties of the *noiseless circuit
semantics*. They do not establish that the noise model is correct, that fault
paths are complete, or that a decoder succeeds. They are not part of the DEM
battery or the DEM CLI, and no DEM check imports this module.
"""

from __future__ import annotations

import re
from typing import Literal

import stim

from emlint.report import PropertyResult

_MAX_SHOWN = 10  # max counter-examples shown in truncated lists

_NOT_A_CIRCUIT = "expected a stim.Circuit"

# Canonical check names (result.name) for the circuit checks.
_NAME_DETECTOR_RECORD = "detector_record_validity"
_NAME_OBSERVABLE_RECORD = "observable_record_validity"
_NAME_NOISELESS_DETERMINISM = "noiseless_detector_determinism"
_NAME_REC_TARGET_VALIDITY = "rec_target_validity"
_NAME_NONDETERMINISTIC_DETECTOR = "nondeterministic_detector"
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


def _as_circuit(obj: object) -> stim.Circuit | None:
    """Coerce a stim.Circuit, CircuitContext-like object, or str to a circuit."""
    if isinstance(obj, stim.Circuit):
        return obj
    if hasattr(obj, "circuit") and isinstance(getattr(obj, "circuit"), stim.Circuit):
        return getattr(obj, "circuit")
    if isinstance(obj, str):
        try:
            return stim.Circuit(obj)
        except Exception:
            return None
    return None


def _skipped_not_circuit(
    name: str,
    circuit: object,
    *,
    severity: Literal["error", "warning", "info"] = "error",
) -> PropertyResult:
    return PropertyResult(
        name=name,
        passed=False,
        severity=severity,
        status="skipped",
        message=(
            f"skipped: {_NOT_A_CIRCUIT} (got {type(circuit).__name__}); circuit "
            "checks do not accept a DEM."
        ),
        counter_example=f"unsupported input type: {type(circuit).__name__}",
        counter_example_data={"input_type": type(circuit).__name__},
    )


def _invalid_max_shown(
    name: str,
    max_shown: object,
    *,
    severity: Literal["error", "warning", "info"] = "error",
) -> PropertyResult | None:
    if isinstance(max_shown, bool) or not isinstance(max_shown, int) or max_shown < 1:
        return PropertyResult(
            name=name,
            passed=False,
            severity=severity,
            status="skipped",
            message=f"skipped: max_shown must be a positive integer (got {max_shown!r}).",
            counter_example=f"invalid max_shown: {max_shown!r}",
            counter_example_data={"max_shown": max_shown},
        )
    return None


def _coords_label(args: list[float]) -> str:
    return ", ".join(f"{a:g}" for a in args)


# ---------------------------------------------------------------------------
# rec target scanning
# ---------------------------------------------------------------------------


def _scan_rec_targets(
    circuit: stim.Circuit, kinds: set[str] | None = None
) -> tuple[list[dict], int]:
    """Return ``(violations, targets_checked)`` for out-of-range ``rec[-k]`` targets.

    A ``rec[-k]`` target is valid when at least ``k`` measurement results were
    recorded before the instruction that uses it. Inside ``REPEAT`` blocks only
    the first iteration is walked: later iterations see strictly more earlier
    measurements, so if the first iteration resolves, every later one does.

    ``kinds`` restricts violations/targets to instructions whose name is in the
    set (e.g. ``{"DETECTOR"}`` or ``{"OBSERVABLE_INCLUDE"}``). ``None`` means
    every instruction that uses ``rec[...]`` targets (the combined check).
    """
    violations: list[dict] = []
    state = {"measurements": 0, "detectors": 0, "checked": 0}

    kind_names = kinds  # None => all

    def qualifies(inst_name: str) -> bool:
        if kind_names is None:
            return True
        return inst_name in kind_names

    def walk(block: stim.Circuit, path: tuple[str, ...]) -> None:
        for position in range(len(block)):
            inst = block[position]
            if isinstance(inst, stim.CircuitRepeatBlock):
                body = inst.body_copy()
                measurements_before = state["measurements"]
                detectors_before = state["detectors"]
                walk(body, path + (f"REPEAT@{position}(first iteration)",))
                body_measurements = state["measurements"] - measurements_before
                body_detectors = state["detectors"] - detectors_before
                extra = inst.repeat_count - 1
                state["measurements"] += extra * body_measurements
                state["detectors"] += extra * body_detectors
                continue

            rec_offsets = [
                -t.value for t in inst.targets_copy() if t.is_measurement_record_target
            ]
            detector_index: int | None = None
            if inst.name == "DETECTOR":
                detector_index = state["detectors"]
                state["detectors"] += 1
            if rec_offsets and qualifies(inst.name):
                state["checked"] += len(rec_offsets)
                bad = sorted({k for k in rec_offsets if k > state["measurements"]})
                if bad:
                    args = inst.gate_args_copy()
                    if inst.name == "DETECTOR":
                        subject = f"detector D{detector_index}"
                    elif inst.name == "OBSERVABLE_INCLUDE":
                        subject = f"observable L{int(args[0]) if args else 0}"
                    else:
                        subject = f"{inst.name} instruction"
                    violations.append(
                        {
                            "instruction": inst.name,
                            "subject": subject,
                            "detector": detector_index,
                            "location": "/".join(path + (f"instruction {position}",)),
                            "rec_targets": [f"rec[-{k}]" for k in sorted(rec_offsets)],
                            "unresolvable": [f"rec[-{k}]" for k in bad],
                            "measurements_available": state["measurements"],
                            "args": (list(args) if inst.name == "DETECTOR" else []),
                        }
                    )
            state["measurements"] += inst.num_measurements

    walk(circuit, ())
    return violations, state["checked"]


def _format_rec_violation(v: dict) -> str:
    coords = f" (coords {_coords_label(v['args'])})" if v["args"] else ""
    return (
        f"{v['subject']}{coords} at {v['location']}: "
        f"{', '.join(v['unresolvable'])} reaches before the first measurement "
        f"(only {v['measurements_available']} recorded)"
    )


def _make_rec_result(
    name: str, circuit: stim.Circuit, max_shown: int, kinds: set[str] | None
) -> PropertyResult:
    violations, checked = _scan_rec_targets(circuit, kinds=kinds)
    if not violations:
        return PropertyResult(
            name=name,
            passed=True,
            severity="error",
            message=(
                f"All {checked} rec[...] target(s) resolve to an existing "
                "measurement record (bounds check only; intended-round "
                "alignment is not established)."
            ),
        )

    shown = [_format_rec_violation(v) for v in violations[:max_shown]]
    counter = "; ".join(shown)
    if len(violations) > max_shown:
        counter += f" (and {len(violations) - max_shown} more)"
    return PropertyResult(
        name=name,
        passed=False,
        severity="error",
        message=(
            f"Found {len(violations)} instruction(s) with rec[...] targets that "
            "reach before the first measurement record. The circuit cannot be "
            "converted to a DEM; this is typically offset-arithmetic drift "
            "after a per-round measurement count changed."
        ),
        counter_example=counter,
        counter_example_data={
            "violations": violations,
            "violation_count": len(violations),
            "targets_checked": checked,
        },
        hint=(
            "Hypothesis: relative offsets were computed assuming a constant "
            "number of measurements per round; recompute them from the actual "
            "per-round measurement counts of the active schedule."
        ),
    )


# ---------------------------------------------------------------------------
# rec target validity (bounds-check variant)
# ---------------------------------------------------------------------------


def check_rec_target_validity(
    circuit: object, max_shown: int = _MAX_SHOWN
) -> PropertyResult:
    """Bounds check for every ``rec[...]`` target (detector, observable, and
    feedback instructions): k ≤ number of measurement results recorded before
    the instruction that uses it.

    Property: ∀rec[-k] in circuit, 1 ≤ k ≤ prior_measurements(instruction)

    Severity: ``error`` — an unresolvable ``rec[-k]`` makes the circuit
    unconvertible to a DEM (offset arithmetic drift), so the lint cannot
    proceed; this is a hard failure, not a heuristic.
    """
    real = _as_circuit(circuit)
    if real is None:
        return _skipped_not_circuit(_NAME_REC_TARGET_VALIDITY, circuit)
    invalid = _invalid_max_shown(_NAME_REC_TARGET_VALIDITY, max_shown)
    if invalid is not None:
        return invalid
    return _make_rec_result(_NAME_REC_TARGET_VALIDITY, real, max_shown, None)


def check_detector_record_validity(
    circuit: object, max_shown: int = _MAX_SHOWN
) -> PropertyResult:
    """Bounds check restricted to ``DETECTOR`` ``rec[...]`` targets.

    Property: ∀rec[-k] ∈ DETECTOR, 1 ≤ k ≤ prior_measurements(DETECTOR)

    Severity: ``error`` — an unresolvable ``rec[-k]`` makes the circuit
    unconvertible to a DEM (offset arithmetic drift).
    """
    real = _as_circuit(circuit)
    if real is None:
        return _skipped_not_circuit(_NAME_DETECTOR_RECORD, circuit)
    invalid = _invalid_max_shown(_NAME_DETECTOR_RECORD, max_shown)
    if invalid is not None:
        return invalid
    return _make_rec_result(_NAME_DETECTOR_RECORD, real, max_shown, {"DETECTOR"})


def check_observable_record_validity(
    circuit: object, max_shown: int = _MAX_SHOWN
) -> PropertyResult:
    """Bounds check restricted to ``OBSERVABLE_INCLUDE`` ``rec[...]`` targets.

    Property: ∀rec[-k] ∈ OBSERVABLE_INCLUDE, 1 ≤ k ≤ prior_measurements(OBSERVABLE_INCLUDE)

    Severity: ``error`` — an unresolvable ``rec[-k]`` makes the circuit
    unconvertible to a DEM (offset arithmetic drift).
    """
    real = _as_circuit(circuit)
    if real is None:
        return _skipped_not_circuit(_NAME_OBSERVABLE_RECORD, circuit)
    invalid = _invalid_max_shown(_NAME_OBSERVABLE_RECORD, max_shown)
    if invalid is not None:
        return invalid
    return _make_rec_result(
        _NAME_OBSERVABLE_RECORD, real, max_shown, {"OBSERVABLE_INCLUDE"}
    )


# ---------------------------------------------------------------------------
# noiseless determinism
# ---------------------------------------------------------------------------

_COLLAPSE_MARKER = "The collapse anti-commuted with these detectors/observables:"
_NAME_LINE = re.compile(r"^\s+([DL])(\d+)(?:\s+\[coords \(([^)]*)\)\])?\s*$")


def _parse_stim_nondeterminism(text: str) -> tuple[list[dict], str]:
    """Extract named detectors/observables and a short diagnosis from Stim's error."""
    named: list[dict] = []
    lines = text.splitlines()
    in_block = False
    for line in lines:
        if line.strip() == _COLLAPSE_MARKER:
            in_block = True
            continue
        if in_block:
            match = _NAME_LINE.match(line)
            if match:
                kind, index, coords = match.groups()
                named.append(
                    {
                        "kind": "detector" if kind == "D" else "observable",
                        "label": f"{kind}{index}",
                        "index": int(index),
                        "coords": coords,
                    }
                )
            elif line.strip():
                break
    diagnosis_parts = [lines[0].strip()] if lines else []
    for line in lines:
        if line.strip().startswith("This was discovered while"):
            diagnosis_parts.append(line.strip())
            break
    return named, " ".join(diagnosis_parts)


def _max_annotation_rec_targets(circuit: stim.Circuit) -> int:
    """Largest number of rec targets in one detector or complete observable.

    A DETECTOR defines one parity. OBSERVABLE_INCLUDE adds terms incrementally
    to the observable with the given index, including across REPEAT iterations.
    """
    max_detector_targets = 0
    observable_target_counts: dict[int, int] = {}

    def walk(block: stim.Circuit, repeat_multiplier: int = 1) -> None:
        nonlocal max_detector_targets
        for position in range(len(block)):
            inst = block[position]
            if isinstance(inst, stim.CircuitRepeatBlock):
                walk(inst.body_copy(), repeat_multiplier * inst.repeat_count)
                continue
            count = sum(
                1 for t in inst.targets_copy() if t.is_measurement_record_target
            )
            if inst.name == "DETECTOR":
                max_detector_targets = max(max_detector_targets, count)
            elif inst.name == "OBSERVABLE_INCLUDE":
                args = inst.gate_args_copy()
                observable = int(args[0]) if args else 0
                observable_target_counts[observable] = (
                    observable_target_counts.get(observable, 0)
                    + repeat_multiplier * count
                )

    walk(circuit)
    return max(max_detector_targets, max(observable_target_counts.values(), default=0))


def check_noiseless_detector_determinism(
    circuit: object, max_shown: int = _MAX_SHOWN
) -> PropertyResult:
    """Every DETECTOR and OBSERVABLE_INCLUDE parity is deterministic without noise.

    Uses Stim's exact stabilizer-flow analysis of the noise-free circuit
    (``circuit.without_noise().detector_error_model()``): a detector whose
    noiseless parity is random is rejected by Stim with the anti-commuting
    collapse that proves it. A finite sample could only be evidence; this check
    issues ``error`` only on Stim's exact determination.

    Determinism is judged on the reference-relative event, so a detector whose
    deterministic raw parity is 1 passes (a nonzero noiseless baseline is not a
    defect). Unsupported constructs and any other failure to build the
    noise-free DEM return ``inconclusive`` with Stim's reason, never a pass.
    The check is repeat-aware because Stim analyses ``REPEAT`` blocks natively.

    Parity scope boundary: Stim is consulted before applying the minimum-record
    policy. A random one-record annotation is still rejected by Stim's exact
    analysis; if all annotations are deterministic but none combines two or
    more measurement records, the result is ``inconclusive`` ("no variation")
    instead of claiming that a one-record expression is a parity.

    Severity: ``error`` — a non-deterministic detector/observable parity cannot
    be represented in a DEM (Stim rejects it), so the circuit is unlintable;
    this is an exact (non-heuristic) determination by Stim's flow analysis.

    Epistemic boundary: Stim reports the first collapse it finds, so the named
    detectors are the ones involved in that collapse, not necessarily every
    nondeterministic detector in the circuit (``first_collapse_only``). A
    passing result certifies noiseless determinism of the annotations only; it
    says nothing about the noise model, fault paths, or decoder.

    Property: in the noise-free circuit, the parity of every DETECTOR and
    OBSERVABLE_INCLUDE is independent of measurement randomness.
    """
    real = _as_circuit(circuit)
    if real is None:
        return _skipped_not_circuit(_NAME_NOISELESS_DETERMINISM, circuit)
    invalid = _invalid_max_shown(_NAME_NOISELESS_DETERMINISM, max_shown)
    if invalid is not None:
        return invalid

    if real.num_detectors == 0 and real.num_observables == 0:
        return PropertyResult(
            name=_NAME_NOISELESS_DETERMINISM,
            passed=False,
            severity="error",
            status="skipped",
            message=(
                "skipped: the circuit declares no DETECTOR or OBSERVABLE_INCLUDE "
                "annotations, so there is no parity to test."
            ),
            counter_example="no detector or observable annotations",
            counter_example_data={"num_detectors": 0, "num_observables": 0},
        )

    rec_violations, _checked = _scan_rec_targets(real)
    if rec_violations:
        return PropertyResult(
            name=_NAME_NOISELESS_DETERMINISM,
            passed=False,
            severity="error",
            status="inconclusive",
            message=(
                "inconclusive: determinism cannot be analysed because "
                f"{len(rec_violations)} rec[...] target(s) reach before the "
                "first measurement; run rec_target_validity first."
            ),
            counter_example=_format_rec_violation(rec_violations[0]),
            counter_example_data={
                "reason": "invalid_rec_targets",
                "violation_count": len(rec_violations),
            },
        )

    try:
        real.without_noise().detector_error_model()
    except ValueError as exc:
        text = str(exc)
        if "non-deterministic" in text:
            named, diagnosis = _parse_stim_nondeterminism(text)
            shown = named[:max_shown]
            labels = []
            for item in shown:
                coords = f" (coords {item['coords']})" if item["coords"] else ""
                labels.append(f"{item['label']}{coords}")
            subject = ", ".join(labels) if labels else "an annotated parity"
            counter = f"{subject} is non-deterministic in the noiseless circuit" + (
                f": {diagnosis}" if diagnosis else ""
            )
            if len(named) > max_shown:
                counter += f" (and {len(named) - max_shown} more)"
            return PropertyResult(
                name=_NAME_NOISELESS_DETERMINISM,
                passed=False,
                severity="error",
                message=(
                    "Found a non-deterministic detector or observable parity in "
                    "the noise-free circuit (Stim exact flow analysis). Stim "
                    "cannot represent a noiselessly random annotation in the DEM."
                ),
                counter_example=counter,
                counter_example_data={
                    "nondeterministic": named,
                    "first_collapse_only": True,
                    "stim_diagnosis": diagnosis,
                    "analysis": "stim noise-free detector_error_model (exact)",
                },
                hint=(
                    "Hypothesis: an annotation pairs measurements whose product "
                    "is not fixed by the noiseless state (wrong rec offset after a "
                    "schedule change, or pairing valid only for a different check "
                    "or round)."
                ),
            )
        first_line = text.splitlines()[0] if text else type(exc).__name__
        return PropertyResult(
            name=_NAME_NOISELESS_DETERMINISM,
            passed=False,
            severity="error",
            status="inconclusive",
            message=(
                "inconclusive: Stim could not analyse the noise-free circuit, so "
                f"determinism is undetermined ({first_line})."
            ),
            counter_example=f"Stim analysis failed: {first_line}",
            counter_example_data={
                "reason": "unsupported_or_unbuildable",
                "stim_error": first_line,
            },
        )

    if _max_annotation_rec_targets(real) < 2:
        return PropertyResult(
            name=_NAME_NOISELESS_DETERMINISM,
            passed=False,
            severity="error",
            status="inconclusive",
            message=(
                "inconclusive: the annotations are deterministic, but no detector "
                "or observable parity combines two or more measurement records "
                "(no variation to test against)."
            ),
            counter_example="no parity spans two measurement records",
            counter_example_data={"reason": "no_measurement_variation"},
        )

    return PropertyResult(
        name=_NAME_NOISELESS_DETERMINISM,
        passed=True,
        severity="error",
        message=(
            f"All {real.num_detectors} detector(s) and "
            f"{real.num_observables} observable(s) are deterministic in the "
            "noise-free circuit (Stim exact flow analysis; certifies the "
            "annotations only, not the noise model or decoder)."
        ),
    )


# Backward-compatible alias (old name).
def check_nondeterministic_detector(
    circuit: object, max_shown: int = _MAX_SHOWN
) -> PropertyResult:
    """Legacy alias for :func:`check_noiseless_detector_determinism`.

    Property: ∀d ∈ detectors ∪ observables, parity(d) is deterministic under noiseless execution
    """
    result = check_noiseless_detector_determinism(circuit, max_shown)
    result.name = _NAME_NONDETERMINISTIC_DETECTOR
    return result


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


def check_irreducible_hook_excess(
    circuit: object, max_shown: int = _MAX_SHOWN
) -> PropertyResult:
    """Flag check cycles whose repeated entangling gates create extra hook supports.

    Property: ∀cycle of bare weight-w (w ≥ 4) check, |distinct_reduced_hooks(cycle)| ≤ w - 3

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
    arXiv:2610.03399 App. A.5). Not every repetition is flagged; two adjacent
    identical gates cancel and pass.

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

    Gate coverage: the heuristic recognizes ``CX``/``CNOT``, ``CY``, ``CZ``,
    and the single-Pauli-controlled two-qubit names in
    ``_ENTANGLING_TWO_QUBIT_GATES``. Other multi-qubit unitary gates, including
    ``ISWAP``, are ignored. A passing result with zero checked cycles means no
    recognized eligible cycle was analyzed; it does not establish hook safety
    for an unsupported gate family. When unlisted multi-qubit gates appear
    alongside recognized cycles, the passing hint reports partial gate coverage
    and names those gates, because their cycles fall outside the heuristic's
    claim just as zero-cycle circuits do.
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

    flat = real.flattened()
    ancilla_qubits = _infer_ancilla_qubits(flat)

    # Track per-qubit active cycle of (tick_idx, partner_qubit) entangling gates.
    # A cycle closes when a qubit is measured or reset.
    active: dict[int, list[tuple[int, int]]] = {}
    tick_idx = 0
    excess_findings: list[dict[str, object]] = []
    ignored_entanglers: set[str] = set()
    cycles_checked = 0

    def _flush_qubit(q: int) -> None:
        nonlocal cycles_checked
        ops = active.pop(q, None)
        if not ops:
            return
        ops = [op for op in ops if op[1] not in ancilla_qubits]
        if len(ops) < 4:
            return
        # Only treat q as an ancilla if its partners are distinct data qubits
        # (or at least 4 distinct partners, or repeated gates).
        partners = [p for _, p in ops]
        full_support = frozenset(partners)
        w = len(full_support)
        if w < 4:
            return
        cycles_checked += 1
        # Compute distinct reduced hook bipartitions (modulo full_support)
        # for an ancilla fault after each intermediate gate j in 1..len(ops)-1.
        bipartitions: set[frozenset[frozenset[int]]] = set()
        for j in range(1, len(ops)):
            # Remaining partners after layer j (mod 2 parity for repeated gates)
            rem: set[int] = set()
            for _, p in ops[j:]:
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
                    active.setdefault(q0, []).append((tick_idx, q1))
                    active.setdefault(q1, []).append((tick_idx, q0))
        elif name in _ANCILLA_BOUNDARY_GATES:
            for t in inst.targets_copy():
                if t.is_qubit_target:
                    _flush_qubit(t.value)

    for q in list(active):
        _flush_qubit(q)

    if excess_findings:
        shown = excess_findings[:max_shown]
        summary = "; ".join(
            f"q{f['ancilla']} (w={f['weight']}, hooks={f['irreducible_hooks']}>{f['allowed']})"
            for f in shown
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
        return PropertyResult(
            name=_NAME_IRREDUCIBLE_HOOK_EXCESS,
            passed=False,
            severity="warning",
            message=(
                f"{len(excess_findings)} stabilizer-check cycle(s) show an excess "
                f"of irreducible weight->=2 hook supports (out of {cycles_checked} "
                f"checked)."
            ),
            counter_example=summary,
            counter_example_data={
                "excess_cycles": excess_findings[:max_shown],
                "total_excess": len(excess_findings),
                "cycles_checked": cycles_checked,
                "ignored_entanglers": sorted(ignored_entanglers),
            },
            hint=hint,
        )

    if cycles_checked == 0:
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


CIRCUIT_CHECKS = {
    "rec_target_validity": check_rec_target_validity,
    "detector_record_validity": check_detector_record_validity,
    "observable_record_validity": check_observable_record_validity,
    "noiseless_detector_determinism": check_noiseless_detector_determinism,
    "irreducible_hook_excess": check_irreducible_hook_excess,
}

EXPERIMENTAL_CIRCUIT_CHECKS = {
    **CIRCUIT_CHECKS,
    "nondeterministic_detector": check_nondeterministic_detector,
}
