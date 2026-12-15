"""Checks of the measurement records: ``rec[-k]`` targets and measurement coverage."""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from typing import Any

import stim

from emlint.report import PropertyResult

from ._common import (
    _MAX_SHOWN,
    _ANNOTATIONS,
    _SINGLE_QUBIT_MEAS,
    _as_circuit,
    _expansion_too_large,
    _fail,
    _format_rec_violation,
    _gd,
    _inconclusive,
    _invalid_max_shown,
    _invalid_param,
    _is_positive_int,
    _items,
    _pass,
    _prelude,
    _qubits_of,
    _scan_rec_targets,
    _skipped_not_circuit,
)

_NAME_RECORD_LOOKBACK = "record_lookback"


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


def check_record_lookback(
    circuit: object, max_shown: int = _MAX_SHOWN
) -> PropertyResult:
    """Every ``rec[-k]`` target reaches an existing measurement record.

    Metric moved: localization time (a reporting layer: Stim already rejects
    every failing circuit; the check adds the witness)

    One bounds check over the ``rec[...]`` targets of every instruction
    (``DETECTOR``, ``OBSERVABLE_INCLUDE`` and feedback); each witness names its
    instruction kind, so detector, observable and feedback defects are
    findings of one check.

    **A reporting layer.** Stim already rejects every circuit this check fails
    (``detector_error_model`` raises; all 31 defects of the measurement were
    rejected): the check adds the witness, the offending instruction, its
    location and the number of records available.

    Severity: ``error`` — an unresolvable ``rec[-k]`` makes the circuit
    unconvertible to a DEM. Inside ``REPEAT`` blocks only the first iteration
    is walked: later iterations see strictly more earlier measurements.

    Property: ∀rec[-k] in circuit, 1 ≤ k ≤ prior_measurements(instruction)

    Unsupported behavior / scope: meaningful on any ``stim.Circuit`` (a DEM
    input is ``skipped``). A bounds check only: it does not establish that a
    target reads the intended round's measurement, nor anything about the
    noise model or decoder.
    """
    real = _as_circuit(circuit)
    if real is None:
        return _skipped_not_circuit(_NAME_RECORD_LOOKBACK, circuit)
    invalid = _invalid_max_shown(_NAME_RECORD_LOOKBACK, max_shown)
    if invalid is not None:
        return invalid
    return _make_rec_result(_NAME_RECORD_LOOKBACK, real, max_shown, None)


def _num_measurements(inst: stim.CircuitInstruction) -> int:
    if inst.name in _SINGLE_QUBIT_MEAS or inst.name.startswith("HERALDED_"):
        return len(inst.targets_copy())
    if not _gd(inst.name).produces_measurements:
        return 0
    one = stim.Circuit()
    one.append(inst)
    return one.num_measurements


def _dem_mechanisms(
    dem: stim.DetectorErrorModel,
) -> list[tuple[float, frozenset[int], frozenset[int]]]:
    """Flattened ``(probability, detectors, observables)``; ``^`` components XOR."""
    out: list[tuple[float, frozenset[int], frozenset[int]]] = []
    for inst in dem.flattened():
        if not isinstance(inst, stim.DemInstruction) or inst.type != "error":
            continue
        dets: set[int] = set()
        obs: set[int] = set()
        for t in inst.targets_copy():
            if not isinstance(t, stim.DemTarget):
                continue
            if t.is_relative_detector_id():
                dets ^= {t.val}
            elif t.is_logical_observable_id():
                obs ^= {t.val}
        out.append((inst.args_copy()[0], frozenset(dets), frozenset(obs)))
    return out


@dataclasses.dataclass(frozen=True)
class _Record:
    index: int
    instruction: int
    gate: str
    qubits: tuple[int, ...]
    tick: int


def _scan_records(
    flat: stim.Circuit,
) -> tuple[list[_Record], list[tuple[str, int, tuple[int, ...]]]]:
    """Measurement records and annotations ``(kind, instr, absolute records)``."""
    records: list[_Record] = []
    annotations: list[tuple[str, int, tuple[int, ...]]] = []
    tick = 0
    for k, inst in enumerate(_items(flat)):
        if not isinstance(inst, stim.CircuitInstruction):
            continue
        name = inst.name
        if name == "TICK":
            tick += 1
            continue
        if name in ("DETECTOR", "OBSERVABLE_INCLUDE"):
            recs = tuple(
                len(records) + t.value
                for t in inst.targets_copy()
                if t.is_measurement_record_target
            )
            annotations.append((name, k, recs))
            continue
        if name in _ANNOTATIONS and name != "MPAD":
            continue
        n = _num_measurements(inst)
        if n == 0:
            continue
        qs = _qubits_of(inst)
        if name in _SINGLE_QUBIT_MEAS or name.startswith("HERALDED_") or name == "MPAD":
            per = [(q,) for q in qs] if qs else [() for _ in range(n)]
        else:
            # One record per target group: an MPP product, or an MXX/MZZ pair.
            groups = [
                tuple(t.qubit_value for t in group if t.qubit_value is not None)
                for group in inst.target_groups()
            ]
            per = groups if len(groups) == n else [tuple(qs)] * n
        for j in range(n):
            records.append(
                _Record(len(records), k, name, per[j] if j < len(per) else (), tick)
            )
    return records, annotations


def _nondeterministic_records(
    flat: stim.Circuit, candidates: Sequence[int]
) -> set[int]:
    """Exact: records whose noiseless outcome is random (Stim gauge analysis)."""
    noiseless = stim.Circuit()
    for inst in flat.without_noise():
        if isinstance(inst, stim.CircuitInstruction) and inst.name in (
            "DETECTOR",
            "OBSERVABLE_INCLUDE",
        ):
            continue
        noiseless.append(inst)
    total = noiseless.num_measurements
    for m in candidates:
        noiseless.append("DETECTOR", [stim.target_rec(m - total)])
    dem = noiseless.detector_error_model(allow_gauge_detectors=True)
    nondet: set[int] = set()
    for p, dets, _ in _dem_mechanisms(dem):
        for d in dets:
            nondet.add(candidates[d])
    return nondet


# Extra noiseless shots beyond the measurement count when estimating the
# random-outcome rank: the rank is underestimated with probability <= 2**-64.
_RANK_SAMPLE_MARGIN = 65


# Largest measurement count for the maximality rank sub-finding: its sampling
# and elimination grow roughly cubically. Measured worst case (every outcome
# random, RX then M on 5,000 qubits): 3.6 s; 10,000 took 20 s.
_MAX_RANK_MEASUREMENTS = 5_000


def _circuit_parity_rows(
    circuit: stim.Circuit,
) -> tuple[int, list[int], dict[int, int], bool]:
    """Measurement-index bit rows of every detector and observable."""
    count = 0
    det_rows: list[int] = []
    obs_rows: dict[int, int] = {}
    pauli_observable = False
    for inst in circuit.flattened():
        if not isinstance(inst, stim.CircuitInstruction):
            continue
        gate = inst.name
        if gate == "DETECTOR" or gate == "OBSERVABLE_INCLUDE":
            row = 0
            for t in inst.targets_copy():
                if t.is_measurement_record_target:
                    row ^= 1 << (count + t.value)
                else:
                    pauli_observable = True
            if gate == "DETECTOR":
                det_rows.append(row)
            else:
                idx = int(inst.gate_args_copy()[0])
                obs_rows[idx] = obs_rows.get(idx, 0) ^ row
        else:
            count += inst.num_measurements
    return count, det_rows, obs_rows, pauli_observable


def _deterministic_parity_basis(circuit: stim.Circuit, num_meas: int) -> list[int]:
    """Basis of measurement parities that are deterministic in the noiseless circuit.

    Randomised: the random outcomes are an affine image of uniform bits, and
    ``num_meas + 65`` noiseless shots span that image except with probability
    <= 2**-64. Returns the null space of the shot differences.
    """
    shots = num_meas + _RANK_SAMPLE_MARGIN
    sampler = circuit.without_noise().compile_sampler(seed=0)
    packed = sampler.sample(shots=shots, bit_packed=True)
    rows = [int.from_bytes(bytes(r), "little") for r in packed]
    base = rows[0]
    pivots: dict[int, int] = {}
    for r in rows[1:]:
        r ^= base
        while r:
            p = r.bit_length() - 1
            if p not in pivots:
                pivots[p] = r
                break
            r ^= pivots[p]
    # Reduce to reduced row echelon form.
    order = sorted(pivots)
    for i, p in enumerate(order):
        r = pivots[p]
        for q in reversed(order[:i]):
            if (r >> q) & 1:
                r ^= pivots[q]
        pivots[p] = r
    pivot_set = set(order)
    basis = []
    for f in range(num_meas):
        if f in pivot_set:
            continue
        v = 1 << f
        for p in order:
            if (pivots[p] >> f) & 1:
                v ^= 1 << p
        basis.append(v)
    return basis


def _maximality_finding(
    circuit: stim.Circuit, records: Sequence[_Record], max_shown: int
) -> dict[str, Any]:
    """Rank sub-finding of ``measurement_coverage`` (``maximality=True``).

    Detectors plus observables should span every measurement parity that is
    deterministic in the noiseless circuit (Derks et al. arXiv:2407.13826v3
    §2.6): rank_GF(2)(DETECTOR rows ∪ OBSERVABLE_INCLUDE rows) = M − r, with M
    measurements of which r are random. ``MPAD`` padding records count as
    covered, and are left out of the reported ``deterministic_dimension``:
    each is a deterministic coordinate of its own, not a measurement.
    Returns ``{"status": "pass" | "fail" | "not_evaluated", ...}``.
    """
    num_meas, det_rows, obs_rows, pauli_obs = _circuit_parity_rows(circuit)
    if pauli_obs:
        return {
            "status": "not_evaluated",
            "reason": "the circuit has Pauli-target detectors or observables",
        }
    if any(r.gate.startswith("HERALDED_") for r in records):
        return {
            "status": "not_evaluated",
            "reason": "heralded noise channels add measurement records",
        }
    if num_meas > _MAX_RANK_MEASUREMENTS:
        return {
            "status": "not_evaluated",
            "reason": f"{num_meas} measurements exceed the rank sub-finding limit "
            f"({_MAX_RANK_MEASUREMENTS:,})",
        }
    rows = list(det_rows) + list(obs_rows.values())
    padding = [1 << r.index for r in records if r.gate == "MPAD"]
    rows += padding
    span: dict[int, int] = {}
    for r in rows:
        while r:
            p = r.bit_length() - 1
            if p not in span:
                span[p] = r
                break
            r ^= span[p]
    det_basis = _deterministic_parity_basis(circuit, num_meas)
    # Reduce each deterministic basis vector against the span, extending the
    # span as it goes: the number of extensions is dim(D) - dim(span ∩ D),
    # the count of missing constraints.
    uncovered: list[int] = []
    for v in det_basis:
        r = v
        while r:
            p = r.bit_length() - 1
            if p not in span:
                span[p] = r
                break
            r ^= span[p]
        if r:
            uncovered.append(v)
    # Each MPAD record adds one deterministic coordinate to the basis.
    target = len(det_basis) - len(padding)
    if not uncovered:
        return {"status": "pass", "deterministic_dimension": target}
    return {
        "status": "fail",
        "deterministic_dimension": target,
        "missing_constraints": len(uncovered),
        "uncovered_parities": [
            [i for i in range(v.bit_length()) if (v >> i) & 1]
            for v in uncovered[:max_shown]
        ],
    }


def check_measurement_coverage(
    circuit: object,
    max_shown: int = _MAX_SHOWN,
    *,
    maximality: bool = False,
    max_measurements: int = 1_000_000,
) -> PropertyResult:
    """Every deterministic measurement outcome is covered by a DETECTOR or OBSERVABLE_INCLUDE.

    Metric moved: logical error rate p_L, effective distance d_eff (possible
    loss of syndrome information; no impact was measured)

    Only unused records whose noiseless outcome is deterministic are flagged,
    since such a record could have been a detector on its own, so leaving it
    unused discards syndrome information. Unused random records are not
    flagged: they are legitimate (one-round memories, GHZ, lattice surgery).
    Determinism is exact: each candidate record is attached as a
    single-record detector to the noiseless circuit and Stim's gauge analysis
    (``allow_gauge_detectors=True``) names the random ones. Records are
    resolved on the flattened circuit (absolute record indices). Herald records
    of ``HERALDED_*`` noise channels and ``MPAD`` padding are not measurement
    outcomes and are excluded. Opt-in circuit check, severity ``warning``.

    Sub-finding ``maximality=True``: the
    DETECTOR and OBSERVABLE_INCLUDE rows span every measurement parity that is
    deterministic in the noiseless circuit, rank_GF(2)(rows) = M − r (Derks et
    al. arXiv:2407.13826v3 §2.6). Equivalently, the rows span the dual of the
    circuit's outcome code (Delfosse and Paetznick, arXiv:2304.05943v2, Thm. 1
    and Cor. 2, whose Algorithm 1 computes that dual deterministically). It
    catches a dropped detector whose records other detectors still read. The deterministic space is the null space of
    noiseless-shot differences (randomised; a false failure has probability
    <= 2**-64). When it cannot be evaluated (Pauli-target observables,
    heralded records, more than ``_MAX_RANK_MEASUREMENTS`` = 5,000
    measurements) and nothing else fails, the result is ``inconclusive``,
    never a pass. Off by default: it fires on many qLDPC memory circuits
    whose missing parities have not been adjudicated.

    Severity ``warning``.
    ``inconclusive`` when the circuit has more than ``max_measurements``
    measurements (a positive integer, else ``skipped``), when the flattened
    circuit exceeds 1,000,000 instructions, or when Stim's determinism
    analysis fails.

    Property: ∀ measurement record m, (∃ DETECTOR or OBSERVABLE_INCLUDE reading
    m) or m is random under noiseless execution.

    Unsupported behavior / scope: any ``stim.Circuit`` (a DEM input is
    ``skipped``); it does not judge whether a covering detector is the intended one.
    """
    name = "measurement_coverage"
    real = _prelude(name, circuit, max_shown, "warning")
    if isinstance(real, PropertyResult):
        return real
    if not _is_positive_int(max_measurements):
        return _invalid_param(
            name, "max_measurements", max_measurements, "a positive integer", "warning"
        )
    if real.num_measurements > max_measurements:
        return _inconclusive(
            name,
            "warning",
            f"{real.num_measurements} measurements exceed max_measurements={max_measurements}",
            {
                "num_measurements": real.num_measurements,
                "max_measurements": max_measurements,
            },
        )
    too_large = _expansion_too_large(name, real)
    if too_large is not None:
        return too_large
    flat = real.flattened()
    records, annotations = _scan_records(flat)
    used: set[int] = set()
    for _, _, recs in annotations:
        used.update(recs)
    outcome_records = [
        r for r in records if not r.gate.startswith("HERALDED_") and r.gate != "MPAD"
    ]
    unused = [r for r in outcome_records if r.index not in used]
    random_unused: list[int] = []
    if unused:
        try:
            nondet = _nondeterministic_records(flat, [r.index for r in unused])
        except ValueError as exc:
            return _inconclusive(
                name,
                "warning",
                f"determinism analysis failed ({str(exc).splitlines()[0]})",
                {"unused": len(unused)},
            )
        random_unused = sorted(r.index for r in unused if r.index in nondet)
        unused = [r for r in unused if r.index not in nondet]
    rank: dict[str, Any] = {"status": "off"}
    if maximality:
        try:
            rank = _maximality_finding(real, records, max_shown)
        except ValueError as exc:
            rank = {
                "status": "not_evaluated",
                "reason": f"noiseless sampling failed ({str(exc).splitlines()[0]})",
            }
    if unused or rank["status"] == "fail":
        items = [
            f"rec #{r.index} ({r.gate} {' '.join(map(str, r.qubits))}, instruction "
            f"#{r.instruction}, after {r.tick} TICKs)"
            for r in unused
        ]
        parts = []
        if unused:
            parts.append(
                f"{len(unused)} of {len(outcome_records)} deterministic measurement "
                "outcome(s) are read by no DETECTOR or OBSERVABLE_INCLUDE."
            )
        if rank["status"] == "fail":
            missing = rank["missing_constraints"]
            parts.append(
                f"Detectors and observables miss {missing} of "
                f"{rank['deterministic_dimension']} deterministic measurement "
                "parities."
            )
            items += [
                "deterministic parity of recs "
                + ", ".join(f"#{i}" for i in parity)
                + " is covered by no DETECTOR/OBSERVABLE_INCLUDE combination"
                for parity in rank["uncovered_parities"]
            ]
        parts.append(
            "A deterministic outcome that no detector reads is lost "
            "error-detection information."
        )
        return _fail(
            name,
            "warning",
            " ".join(parts),
            items,
            {
                "records": [dataclasses.asdict(r) for r in unused],
                "num_measurements": len(outcome_records),
                "random_unused": random_unused,
                "maximality": rank,
            },
            max_shown,
            hint=(
                "Hypothesis: a DETECTOR (or OBSERVABLE_INCLUDE) on these records was "
                "dropped; add it, or remove the measurement if it is intentionally "
                "unused."
            ),
        )
    if rank["status"] == "not_evaluated":
        return _inconclusive(
            name,
            "warning",
            f"All {len(outcome_records)} measurement outcome(s) are covered, but the "
            f"deterministic-parity rank was not evaluated: {rank['reason']}.",
            {"maximality": rank, "num_measurements": len(outcome_records)},
        )
    extra = (
        f" ({len(random_unused)} unused record(s) are random and exempt)"
        if random_unused
        else ""
    )
    if rank["status"] == "pass":
        extra += (
            f", and detectors and observables span all "
            f"{rank['deterministic_dimension']} deterministic measurement parities"
        )
    return _pass(
        name,
        "warning",
        f"All {len(outcome_records)} measurement outcome(s) are covered{extra}.",
    )
