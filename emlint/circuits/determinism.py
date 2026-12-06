"""Check that every detector and observable is deterministic in the noiseless circuit."""

from __future__ import annotations

import re
import stim
from emlint.report import PropertyResult
from ._common import (
    _MAX_SHOWN,
    _as_circuit,
    _format_rec_violation,
    _invalid_max_shown,
    _scan_rec_targets,
    _skipped_not_circuit,
)

_NAME_NOISELESS_DETERMINISM = "noiseless_detector_determinism"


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


def _complete_stim_diagnosis(diagnosis: str, text: str) -> str:
    """Finish a diagnosis that ends in Stim's dangling "on:" (message text only).

    Stim puts the qubit or gate on the line after "This was discovered while
    ... on:"; append it, or drop the "on:" when no such line follows.
    """
    if not diagnosis.endswith(":"):
        return diagnosis
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.strip().startswith("This was discovered while"):
            following = lines[i + 1].strip() if i + 1 < len(lines) else ""
            if following:
                return f"{diagnosis} {following}"
            break
    return diagnosis.removesuffix(" on:").removesuffix(":")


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

    Metric moved: localization time (Stim already rejects a noiselessly random
    annotation; the check names the collapse)

    Uses Stim's exact stabilizer-flow analysis of the noise-free circuit
    (``circuit.without_noise().detector_error_model()``): a detector whose
    noiseless parity is random is rejected by Stim with the anti-commuting
    collapse that proves it. A finite sample could only be evidence; this check
    issues ``error`` only on Stim's exact determination.

    Determinism is judged on the reference-relative event, so a detector whose
    deterministic raw parity is 1 passes (a nonzero noiseless baseline is not a
    defect). Unsupported constructs and any other failure to build the
    noise-free DEM return ``inconclusive`` with Stim's reason, never a pass;
    so do ``rec[...]`` targets that reach before the first measurement (run
    ``record_lookback``). A circuit with no annotation is ``skipped``.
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

    Unsupported behavior / scope: any annotated ``stim.Circuit`` (a DEM input
    is ``skipped``); not a producer/consumer detector-stream contract.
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
                "first measurement; run record_lookback first."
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
                f": {_complete_stim_diagnosis(diagnosis, text)}" if diagnosis else ""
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
