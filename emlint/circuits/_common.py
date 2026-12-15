"""Helpers shared by the circuit checks: input coercion, result builders, size limits."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import stim

from emlint.report import PropertyResult, Severity

_MAX_SHOWN = 10  # max counter-examples shown in truncated lists


_NOT_A_CIRCUIT = "expected a stim.Circuit"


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
    severity: Severity = "error",
) -> PropertyResult:
    inner = getattr(circuit, "circuit", circuit)
    inner_type = type(inner).__name__
    if type(inner).__module__.startswith("deltakit") and inner_type == "Circuit":
        # A Deltakit-Stim circuit (leakage syntax) read by the --circuit
        # frontend: only the leakage checks understand it.
        reason = (
            "the input is a Deltakit-Stim circuit (leakage instructions); this "
            "check needs a plain stim.Circuit."
        )
    else:
        reason = (
            f"{_NOT_A_CIRCUIT} (got {inner_type}); circuit checks do "
            "not accept a DEM."
        )
    return PropertyResult(
        name=name,
        passed=False,
        severity=severity,
        status="skipped",
        message=f"skipped: {reason}",
        counter_example=f"unsupported input type: {inner_type}",
        counter_example_data={"input_type": inner_type},
    )


def _invalid_max_shown(
    name: str,
    max_shown: object,
    *,
    severity: Severity = "error",
) -> PropertyResult | None:
    if isinstance(max_shown, bool) or not isinstance(max_shown, int) or max_shown < 1:
        # Keep counter_example_data JSON-serializable whatever was passed.
        shown = (
            max_shown
            if isinstance(max_shown, (int, float, str, type(None)))
            else repr(max_shown)
        )
        return PropertyResult(
            name=name,
            passed=False,
            severity=severity,
            status="skipped",
            message=f"skipped: max_shown must be a positive integer (got {max_shown!r}).",
            counter_example=f"invalid max_shown: {max_shown!r}",
            counter_example_data={"max_shown": shown},
        )
    return None


def _coords_label(args: list[float]) -> str:
    return ", ".join(f"{a:g}" for a in args)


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


# Annotation-like instructions: they occupy no qubit in a tick layer.
_ANNOTATIONS = frozenset(
    {"DETECTOR", "OBSERVABLE_INCLUDE", "SHIFT_COORDS", "QUBIT_COORDS", "TICK", "MPAD"}
)


_Z_BASIS_MEAS = frozenset({"M", "MZ", "MR", "MRZ"})


_X_BASIS_MEAS = frozenset({"MX", "MRX"})


_Y_BASIS_MEAS = frozenset({"MY", "MRY"})


_SINGLE_QUBIT_MEAS = _Z_BASIS_MEAS | _X_BASIS_MEAS | _Y_BASIS_MEAS


_PAULI_CHANNEL_2_ORDER = (
    "IX",
    "IY",
    "IZ",
    "XI",
    "XX",
    "XY",
    "XZ",
    "YI",
    "YX",
    "YY",
    "YZ",
    "ZI",
    "ZX",
    "ZY",
    "ZZ",
)


_GATE_DATA: dict[str, Any] = {}


# Flattened-instruction limit of the checks that flatten the whole circuit
# (through ``_expansion_too_large``); above it they are inconclusive.
_MAX_FLATTENED_INSTRUCTIONS = 1_000_000


def _gd(name: str) -> Any:
    data = _GATE_DATA.get(name)
    if data is None:
        data = stim.gate_data(name)
        _GATE_DATA[name] = data
    return data


def _is_noise(name: str) -> bool:
    """True for noise channels (including heralded ones), false for noisy measurements."""
    if name in _ANNOTATIONS:
        return False
    data = _gd(name)
    if not data.is_noisy_gate:
        return False
    return (not data.produces_measurements) or name.startswith("HERALDED_")


def _qubits_of(inst: stim.CircuitInstruction) -> list[int]:
    out: list[int] = []
    for t in inst.targets_copy():
        q = t.qubit_value
        if q is not None:
            out.append(q)
    return out


def _pairs_of(inst: stim.CircuitInstruction) -> list[tuple[int, int]]:
    """Return qubit pairs from raw target groups before filtering feedback targets."""
    targets = inst.targets_copy()
    pairs = []
    for i in range(0, len(targets) - 1, 2):
        a, b = targets[i], targets[i + 1]
        if a.is_qubit_target and b.is_qubit_target:
            pairs.append((a.value, b.value))
    return pairs


def _truncate(items: Sequence[str], max_shown: int) -> str:
    text = "; ".join(items[:max_shown])
    if len(items) > max_shown:
        text += f" (and {len(items) - max_shown} more)"
    return text


def _skip(
    name: str, severity: Severity, message: str, data: dict | None = None
) -> PropertyResult:
    return PropertyResult(
        name=name,
        passed=False,
        severity=severity,
        status="skipped",
        message=f"skipped: {message}",
        counter_example=f"skipped: {message}",
        counter_example_data=data if data is not None else {"reason": message},
    )


def _inconclusive(
    name: str, severity: Severity, message: str, data: dict
) -> PropertyResult:
    return PropertyResult(
        name=name,
        passed=False,
        severity=severity,
        status="inconclusive",
        message=f"inconclusive: {message}",
        counter_example=f"inconclusive: {message}",
        counter_example_data=data,
    )


def _fail(
    name: str,
    severity: Severity,
    message: str,
    items: Sequence[str],
    data: dict,
    max_shown: int,
    hint: str | None = None,
) -> PropertyResult:
    return PropertyResult(
        name=name,
        passed=False,
        severity=severity,
        message=message,
        counter_example=_truncate(items, max_shown),
        counter_example_data=data,
        hint=hint,
    )


def _pass(
    name: str, severity: Severity, message: str, hint: str | None = None
) -> PropertyResult:
    return PropertyResult(
        name=name,
        passed=True,
        severity=severity,
        message=message,
        hint=hint,
    )


def _prelude(
    name: str, circuit: object, max_shown: object, severity: Severity
) -> stim.Circuit | PropertyResult:
    bad = _invalid_max_shown(name, max_shown, severity=severity)
    if bad is not None:
        return bad
    real = _as_circuit(circuit)
    if real is None:
        return _skipped_not_circuit(name, circuit, severity=severity)
    return real


def _invalid_param(
    name: str, param: str, value: object, requirement: str, severity: Severity
) -> PropertyResult:
    """``skipped`` for an invalid keyword parameter (same shape as max_shown's)."""
    return PropertyResult(
        name=name,
        passed=False,
        severity=severity,
        status="skipped",
        message=f"skipped: {param} must be {requirement} (got {value!r}).",
        counter_example=f"invalid {param}: {value!r}",
        counter_example_data={param: value},
    )


def _is_positive_int(value: object) -> bool:
    return not isinstance(value, bool) and isinstance(value, int) and value >= 1


def _items(
    circuit: stim.Circuit,
) -> list[stim.CircuitInstruction | stim.CircuitRepeatBlock]:
    return [circuit[i] for i in range(len(circuit))]


def _expanded_instruction_count(circuit: stim.Circuit, limit: int) -> int:
    """Count flattened instructions, stopping as soon as ``limit`` is exceeded."""
    total = 0
    for item in circuit:
        if isinstance(item, stim.CircuitRepeatBlock):
            # An empty body still costs one step per iteration to flatten.
            body_count = _expanded_instruction_count(item.body_copy(), limit)
            total += max(1, body_count) * item.repeat_count
        else:
            total += 1
        if total > limit:
            return total
    return total


def _expansion_too_large(
    name: str, circuit: stim.Circuit, severity: Severity = "warning"
) -> PropertyResult | None:
    """``inconclusive`` when flattening would exceed the instruction limit."""
    expanded_count = _expanded_instruction_count(circuit, _MAX_FLATTENED_INSTRUCTIONS)
    if expanded_count <= _MAX_FLATTENED_INSTRUCTIONS:
        return None
    return _inconclusive(
        name,
        severity,
        "expanded circuit exceeds the instruction limit "
        f"({_MAX_FLATTENED_INSTRUCTIONS:,})",
        {
            "expanded_instructions_lower_bound": expanded_count,
            "instruction_limit": _MAX_FLATTENED_INSTRUCTIONS,
        },
    )
