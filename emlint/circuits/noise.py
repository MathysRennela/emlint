"""Checks of the noise instructions: the declared noise model and two-qubit operand symmetry."""

from __future__ import annotations

import bisect
import math
from collections import Counter
from collections import defaultdict
from collections.abc import Iterator
from collections.abc import Mapping
from collections.abc import Sequence
from typing import Any

import stim

from emlint.report import PropertyResult

from ._common import (
    _MAX_SHOWN,
    _ANNOTATIONS,
    _PAULI_CHANNEL_2_ORDER,
    _X_BASIS_MEAS,
    _Y_BASIS_MEAS,
    _Z_BASIS_MEAS,
    _expansion_too_large,
    _fail,
    _gd,
    _inconclusive,
    _invalid_param,
    _is_noise,
    _pairs_of,
    _pass,
    _prelude,
    _qubits_of,
    _skip,
    _truncate,
)

_Z_BASIS_RESET = frozenset({"R", "RZ", "MR", "MRZ"})


_X_BASIS_RESET = frozenset({"RX", "MRX"})


_Y_BASIS_RESET = frozenset({"RY", "MRY"})


# Two-qubit unitaries that do not entangle (excluded from the operand check).
_NON_ENTANGLING_2Q = frozenset({"SWAP", "II"})


_NOISE_CLASSES = ("2q", "1q", "meas", "reset", "idle")


def _is_valid_rel_tol(value: object) -> bool:
    """A finite real in [0, 1): ``rel_tol >= 1`` makes any same-name channel match."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(value) and 0 <= value < 1


def _tick_layers(flat: stim.Circuit) -> list[list[stim.CircuitInstruction]]:
    layers: list[list[stim.CircuitInstruction]] = [[]]
    for inst in flat:
        if not isinstance(inst, stim.CircuitInstruction):
            continue
        if inst.name == "TICK":
            layers.append([])
        else:
            layers[-1].append(inst)
    return layers


def _flip_name(op_name: str, role: str) -> str | None:
    if role == "meas":
        if op_name in _Z_BASIS_MEAS or op_name in _Y_BASIS_MEAS:
            return "X_ERROR"
        if op_name in _X_BASIS_MEAS:
            return "Z_ERROR"
        return None
    if op_name in _Z_BASIS_RESET or op_name in _Y_BASIS_RESET:
        return "X_ERROR"
    if op_name in _X_BASIS_RESET:
        return "Z_ERROR"
    return None


def classify_tick_layers(
    circuit: stim.Circuit,
) -> list[dict[int, tuple[frozenset[str], tuple[str, ...]]]]:
    """Classify every active qubit of every tick layer by the operation on it.

    For every tick layer of ``circuit.flattened()``, map each active qubit to
    its classes (``2q``, ``1q``, ``meas``, ``reset``, ``idle``) and the names of
    the operations occupying it. A qubit is active between its first and last
    operation; outside that window it is not classified. Layers holding only
    annotations are empty.
    """
    layers = _tick_layers(circuit.flattened())
    occ: list[dict[int, tuple[set[str], list[str]]]] = []
    first: dict[int, int] = {}
    last: dict[int, int] = {}
    noise_only: list[bool] = []
    for li, layer in enumerate(layers):
        cur: dict[int, tuple[set[str], list[str]]] = {}
        has_op = False
        has_noise = False
        for inst in layer:
            name = inst.name
            if name in _ANNOTATIONS:
                continue
            if _is_noise(name):
                has_noise = True
                continue
            has_op = True
            data = _gd(name)
            qubits = _qubits_of(inst)
            paired_qubits = {q for pair in _pairs_of(inst) for q in pair}
            for q in qubits:
                classes: set[str] = set()
                if data.produces_measurements:
                    classes.add("meas")
                if data.is_reset:
                    classes.add("reset")
                if data.is_unitary:
                    classes.add(
                        "2q" if data.is_two_qubit_gate and q in paired_qubits else "1q"
                    )
                if not classes:
                    classes.add("1q")
                entry = cur.setdefault(q, (set(), []))
                entry[0].update(classes)
                entry[1].append(name)
                first.setdefault(q, li)
                last[q] = li
        occ.append(cur)
        noise_only.append(has_noise and not has_op)
    out: list[dict[int, tuple[frozenset[str], tuple[str, ...]]]] = []
    for li, cur in enumerate(occ):
        layer_map: dict[int, tuple[frozenset[str], tuple[str, ...]]] = {}
        if cur or noise_only[li]:
            for q in first:
                if q in cur:
                    layer_map[q] = (frozenset(cur[q][0]), tuple(cur[q][1]))
                elif first[q] <= li <= last[q]:
                    layer_map[q] = (frozenset({"idle"}), ())
        out.append(layer_map)
    return out


def _norm_channel(name: str, args: Sequence[float]) -> tuple[str, tuple[float, ...]]:
    return name, tuple(float(a) for a in args)


def _noise_has_effect(name: str, args: Sequence[float]) -> bool:
    """Whether a channel can change the state or its measurement record."""
    if name in {"I_ERROR", "II_ERROR"}:
        return False
    return not args or any(value != 0 for value in args)


def _is_measurement_flip(channel: str, measurement: str) -> bool:
    """Whether a pure Pauli error is absorbed by the following basis measurement.

    *channel* is a name, or a normalized ``flip:P`` name (``_as_pauli_flip``).
    """
    channel = {"flip:X": "X_ERROR", "flip:Y": "Y_ERROR", "flip:Z": "Z_ERROR"}.get(
        channel, channel
    )
    if measurement in _Z_BASIS_MEAS:
        return channel == "X_ERROR"
    if measurement in _X_BASIS_MEAS:
        return channel == "Z_ERROR"
    if measurement in _Y_BASIS_MEAS:
        return channel in {"X_ERROR", "Z_ERROR"}
    return False


_FLIP_PAULI = {"X_ERROR": "X", "Y_ERROR": "Y", "Z_ERROR": "Z"}


def _as_pauli_flip(
    channel: tuple[str, tuple[float, ...]],
) -> tuple[str, tuple[float, ...]]:
    """One Pauli flip on one qubit as ``("flip:P", (p,))``, whatever wrote it.

    ``X_ERROR(p)``, ``PAULI_CHANNEL_1`` with one nonzero term, a
    single-support ``PAULI_CHANNEL_2`` term and a one-qubit ``E`` link are the
    same channel on that qubit; anything else is returned unchanged.
    """
    name, args = channel
    if name in _FLIP_PAULI:
        return f"flip:{_FLIP_PAULI[name]}", args
    if name == "PAULI_CHANNEL_1":
        terms = [(pauli, p) for pauli, p in zip("XYZ", args) if p]
        if len(terms) == 1:
            return f"flip:{terms[0][0]}", (terms[0][1],)
    elif name.startswith("PAULI_CHANNEL_2:") and name != "PAULI_CHANNEL_2:other-pair":
        return f"flip:{name.split(':')[1]}", args
    elif name.startswith("E:"):
        _, pair, external = name.split(":")
        if len(pair) == 1 and not external:
            return f"flip:{pair}", args
    return channel


def _erased_by_reset(channel: tuple[str, tuple[float, ...]]) -> bool:
    """Single-qubit, unheralded noise: a reset right after it discards it."""
    name = _as_pauli_flip(channel)[0]
    return name.startswith("flip:") or name in {"DEPOLARIZE1", "PAULI_CHANNEL_1"}


def _channels_match(
    observed: list[tuple[str, tuple[float, ...]]],
    expected: list[tuple[str, tuple[float, ...]]],
    rel_tol: float,
) -> bool:
    if len(observed) != len(expected):
        return False
    remaining = list(expected)
    for name, args in observed:
        for i, (en, ea) in enumerate(remaining):
            if en == name and len(ea) == len(args):
                if all(
                    math.isclose(a, b, rel_tol=rel_tol, abs_tol=0.0)
                    for a, b in zip(args, ea)
                ):
                    del remaining[i]
                    break
        else:
            return False
    return True


def _fmt_channels(chs: Sequence[tuple[str, tuple[float, ...]]]) -> str:
    if not chs:
        return "none"
    return ", ".join(f"{n}({','.join(f'{a:g}' for a in args)})" for n, args in chs)


def _parse_expected_noise_entries(
    raw: object, label: str
) -> list[tuple[str, tuple[float, ...]]] | None:
    """Validate one declared noise-class entry list without coercing bad shapes."""
    if raw is None:
        return None
    if isinstance(raw, (str, bytes, bytearray, memoryview)) or not isinstance(
        raw, Sequence
    ):
        raise ValueError(f"{label} must be a sequence of (channel, arguments) entries")
    out: list[tuple[str, tuple[float, ...]]] = []
    for i, entry in enumerate(raw):
        if (
            isinstance(entry, (str, bytes, bytearray, memoryview))
            or not isinstance(entry, Sequence)
            or len(entry) != 2
        ):
            raise ValueError(f"{label}[{i}] must be a (channel, arguments) pair")
        channel, raw_args = entry
        if not isinstance(channel, str) or not channel:
            raise ValueError(f"{label}[{i}] channel must be a non-empty string")
        if isinstance(raw_args, bool):
            raise ValueError(f"{label}[{i}] arguments must be finite numbers")
        if isinstance(raw_args, (int, float)):
            values = (raw_args,)
        elif isinstance(
            raw_args, (str, bytes, bytearray, memoryview)
        ) or not isinstance(raw_args, Sequence):
            raise ValueError(f"{label}[{i}] arguments must be a number or sequence")
        else:
            values = tuple(raw_args)
        args: list[float] = []
        for value in values:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{label}[{i}] arguments must be finite numbers")
            try:
                numeric = float(value)
            except (OverflowError, ValueError) as exc:
                raise ValueError(
                    f"{label}[{i}] arguments must be finite numbers"
                ) from exc
            if not math.isfinite(numeric):
                raise ValueError(f"{label}[{i}] arguments must be finite numbers")
            args.append(numeric)
        if channel != "FLIP":
            try:
                # Canonical Stim name: aliases (CORRELATED_ERROR -> E) and
                # lowercase spellings must match the circuit's instructions.
                channel = _gd(channel).name
                is_noise = _is_noise(channel)
            except (IndexError, KeyError, ValueError) as exc:
                raise ValueError(
                    f"{label}[{i}] has unknown channel {channel!r}"
                ) from exc
            if not is_noise:
                raise ValueError(
                    f"{label}[{i}] channel {channel!r} is not a noise channel"
                )
        out.append((channel, tuple(args)))
    return out


def _parse_expected_noise_profile(
    raw: object,
) -> tuple[
    dict[str, list[tuple[str, tuple[float, ...]]] | None],
    list[tuple[str, tuple[float, ...]]],
]:
    """Validate the complete expected-noise mapping and its optional allowance."""
    if not isinstance(raw, Mapping):
        raise ValueError("expected_noise must be a mapping")
    bad_keys = [key for key in raw if not isinstance(key, str)]
    if bad_keys:
        raise ValueError(f"expected_noise keys must be strings (got {bad_keys!r})")
    unknown = sorted(set(raw) - set(_NOISE_CLASSES) - {"before_round"})
    if unknown:
        raise ValueError(
            f"expected_noise has unknown classes {unknown}; allowed "
            f"{list(_NOISE_CLASSES)} and before_round"
        )
    spec = {
        cls: _parse_expected_noise_entries(raw.get(cls), f"expected_noise[{cls!r}]")
        for cls in _NOISE_CLASSES
    }
    before_round = _parse_expected_noise_entries(
        raw.get("before_round"), "expected_noise['before_round']"
    )
    return spec, before_round or []


def check_noise_model_intent(
    circuit: object,
    max_shown: int = _MAX_SHOWN,
    *,
    expected_noise: Mapping[str, Sequence[tuple[str, Any]] | None] | None = None,
    rel_tol: float = 1e-9,
) -> PropertyResult:
    """Declared noise channels match a caller-supplied per-class noise profile.

    Metric moved: logical error rate p_L (dropped two-qubit or measurement
    noise raised it on 8 of 12 measured pairs), calibration error

    Absorbs ``idle_error_coverage`` (the ``idle`` class). In every tick layer
    of the flattened circuit, each active qubit is classified ``2q`` (operand
    of a two-qubit unitary), ``1q`` (single-qubit unitary), ``meas``,
    ``reset`` (``MR`` is both) or ``idle`` (active but untouched); see
    ``classify_tick_layers``.

    ``expected_noise`` maps each class to a list of ``(channel, args)`` entries
    (``args`` a float or a sequence of floats), or ``None`` for "unconstrained".
    The channel name ``"FLIP"`` resolves per qubit to the basis-appropriate
    flip (``X_ERROR`` for Z- and Y-basis, ``Z_ERROR`` for X-basis measurements
    and resets). A class missing from the mapping is unconstrained and is named
    in the result. A noisy measurement ``M(p)`` counts as a ``FLIP(p)`` on its
    qubit. Expected entries of the classes a qubit holds are combined as a
    multiset. A noisy padding ``MPAD(p)`` (p > 0) has no qubit: each such
    instruction counts as one ``FLIP(p)`` record flip checked against the
    ``meas`` entries (unchecked when ``meas`` is unconstrained); a noiseless
    ``MPAD`` is an annotation. ``rel_tol`` must be a finite real in [0, 1)
    (``rel_tol >= 1`` would match any two rates), else ``skipped``.

    Before-round allowance: the optional profile
    key ``before_round`` lists the per-round data noise (Stim's
    ``before_round_data_depolarization`` is ``[("DEPOLARIZE1", p)]``). Stim's
    repetition and colour-code generators place it inside the first gate layer
    of a round, so a data qubit there carries it on top of its gate noise; the
    allowance accepts exactly that, and the result counts the qubit-layers it
    accepted. It can mask one spurious extra copy of the before-round channel
    on a gate-layer qubit. Opt-in circuit check, severity ``warning``. Without
    a profile, or with a malformed one, it is ``skipped``; also ``skipped``
    when the profile constrains no qubit-layer. ``inconclusive`` when the
    flattened circuit exceeds 1,000,000 instructions.

    Property: for every tick layer and active qubit, the multiset of noise
    channels acting on that qubit in that layer equals the union of the
    expected entries of its classes (probabilities equal within ``rel_tol``),
    or, for a qubit of a gate layer (class ``1q`` or ``2q``), that union plus
    one copy of the profile's ``before_round`` entries. Noise on a qubit
    outside its active window in a layer (before its first or after its last
    operation, or on a qubit no operation touches) is covered by no class: it
    is reported as a deviation of class ``unclassified`` (expected: none).

    Unsupported behavior / scope: meaningful only with a caller-supplied
    profile; its consumer is an independent-noise sampler or DEM built from
    the circuit, whose noise is assumed to follow the declared per-gate
    profile (SD6/SI1000-style rule sets); no universal default exists.
    Incompleteness: the classification depends on ``TICK`` placement; a
    circuit without ``TICK`` is one layer. Two-qubit noise is attributed to
    each of its qubits; the check does not verify that a ``DEPOLARIZE2``
    pair equals the gate pair. Unresolvable ``FLIP`` (multi-qubit
    measurements) leaves that qubit-layer unchecked, counted in the result.
    A noisy ``MPAD`` cannot be compared with a ``meas`` class that declares
    non-``FLIP`` channels: the result is then ``inconclusive`` (with the MPAD
    layers) unless a deviation fails it.
    """
    name = "noise_model_intent"
    real = _prelude(name, circuit, max_shown, "warning")
    if isinstance(real, PropertyResult):
        return real
    if not _is_valid_rel_tol(rel_tol):
        return _invalid_param(
            name, "rel_tol", rel_tol, "a finite real number in [0, 1)", "warning"
        )
    if expected_noise is None:
        return _skip(
            name,
            "warning",
            "no expected_noise profile supplied (no universal default exists)",
        )
    try:
        spec, before_round = _parse_expected_noise_profile(expected_noise)
    except ValueError as exc:
        return _skip(
            name,
            "warning",
            f"malformed expected_noise profile: {exc}",
            {"reason": str(exc)},
        )
    unconstrained = [c for c in _NOISE_CLASSES if spec[c] is None]
    allowed_before_round = 0
    too_large = _expansion_too_large(name, real)
    if too_large is not None:
        return too_large

    flat = real.flattened()
    layers = _tick_layers(flat)
    classes = classify_tick_layers(real)
    violations: list[dict[str, Any]] = []
    checked = 0
    unresolved = 0
    unclassified = 0
    # Noisy MPAD(p): a padding record that flips with probability p. It has no
    # qubit (its targets are the padded bit values), so it is checked as a
    # measurement-record flip against the ``meas`` class's FLIP entries.
    mpad_checked = 0
    mpad_unresolved: list[dict[str, Any]] = []
    meas_spec = spec["meas"]
    for li, layer in enumerate(layers):
        observed: dict[int, list[tuple[str, tuple[float, ...]]]] = defaultdict(list)
        op_of: dict[int, list[str]] = defaultdict(list)
        for inst in layer:
            nm = inst.name
            if nm == "MPAD":
                pad_args = inst.gate_args_copy()
                if not pad_args or pad_args[0] == 0 or meas_spec is None:
                    continue
                pad_obs = [_norm_channel("FLIP", pad_args[:1])]
                record = {
                    "layer": li,
                    "qubit": None,
                    "classes": ["meas"],
                    "operations": ["MPAD"],
                    "padding_records": len(inst.targets_copy()),
                    "expected": [[n, list(a)] for n, a in sorted(meas_spec)],
                    "observed": [[n, list(a)] for n, a in pad_obs],
                }
                if any(ch != "FLIP" for ch, _ in meas_spec):
                    # Qubit channels of the meas class have no meaning on a
                    # qubit-less padding record: disclose, never skip silently.
                    mpad_unresolved.append(record)
                    continue
                mpad_checked += 1
                if not _channels_match(pad_obs, list(meas_spec), rel_tol):
                    violations.append(record)
                continue
            if nm in _ANNOTATIONS:
                continue
            if _is_noise(nm):
                for q in _qubits_of(inst):
                    observed[q].append(_norm_channel(nm, inst.gate_args_copy()))
                continue
            for q in _qubits_of(inst):
                op_of[q].append(nm)
            data = _gd(nm)
            if data.produces_measurements and inst.gate_args_copy():
                flip = _flip_name(nm, "meas")
                for q in _qubits_of(inst):
                    observed[q].append(
                        _norm_channel(flip or f"{nm}_FLIP", inst.gate_args_copy()[:1])
                    )
        for q in sorted(set(observed) - set(classes[li])):
            # Noise on a qubit outside its active window (before its first or
            # after its last operation, or on a qubit never operated on): no
            # class of the profile covers it, so it is never silently skipped.
            unclassified += 1
            violations.append(
                {
                    "layer": li,
                    "qubit": q,
                    "classes": ["unclassified"],
                    "operations": [],
                    "expected": [],
                    "observed": [[n, list(a)] for n, a in sorted(observed[q])],
                }
            )
        for q, (cls_set, ops) in classes[li].items():
            if any(spec[c] is None for c in cls_set):
                continue
            expected: list[tuple[str, tuple[float, ...]]] = []
            ok = True
            for c in sorted(cls_set):
                for ch, args in spec[c] or []:
                    if ch == "FLIP":
                        role = "meas" if c == "meas" else "reset"
                        resolved = None
                        for op in ops:
                            resolved = _flip_name(op, role)
                            if resolved is not None:
                                break
                        if resolved is None:
                            ok = False
                            break
                        expected.append((resolved, args))
                    else:
                        expected.append((ch, args))
            if not ok:
                unresolved += 1
                continue
            checked += 1
            obs = sorted(observed.get(q, []))
            if (
                before_round
                and cls_set & {"1q", "2q"}
                and not _channels_match(obs, expected, rel_tol)
                and _channels_match(obs, expected + before_round, rel_tol)
            ):
                allowed_before_round += 1
                continue
            if not _channels_match(obs, expected, rel_tol):
                violations.append(
                    {
                        "layer": li,
                        "qubit": q,
                        "classes": sorted(cls_set),
                        "operations": list(ops),
                        "expected": [[n, list(a)] for n, a in sorted(expected)],
                        "observed": [[n, list(a)] for n, a in obs],
                    }
                )
    note = ""
    if allowed_before_round:
        note += (
            f" {allowed_before_round} gate-layer qubit-layer(s) carry the declared "
            "before-round noise (allowed)."
        )
    if unconstrained:
        note += f" Unconstrained classes: {unconstrained}."
    if unresolved:
        note += f" {unresolved} qubit-layer(s) with unresolvable FLIP left unchecked."
    if unclassified:
        note += (
            f" {unclassified} noisy qubit-layer(s) lie outside their qubit's active "
            "window (unclassified; no profile class covers them)."
        )
    if mpad_checked:
        note += (
            f" {mpad_checked} noisy MPAD instruction(s) checked as measurement flips."
        )
    if mpad_unresolved:
        note += (
            f" {len(mpad_unresolved)} noisy MPAD instruction(s) unchecked: the meas "
            "class declares non-FLIP channels, which have no qubit to act on."
        )

    def _where(v: dict[str, Any]) -> str:
        if v["qubit"] is None:
            return f"layer {v['layer']} MPAD ({v['padding_records']} padding record(s))"
        return f"layer {v['layer']} qubit {v['qubit']} ({'+'.join(v['classes'])})"

    def _describe(v: dict[str, Any]) -> str:
        return (
            f"{_where(v)}: expected "
            f"{_fmt_channels([(n, tuple(a)) for n, a in v['expected']])}, observed "
            f"{_fmt_channels([(n, tuple(a)) for n, a in v['observed']])}"
        )

    if violations:
        return _fail(
            name,
            "warning",
            f"{len(violations)} of {checked + unclassified + mpad_checked} "
            f"qubit-layer(s) or MPAD instruction(s) deviate from the expected noise "
            f"profile.{note}",
            [_describe(v) for v in violations],
            {
                "violations": violations,
                "checked": checked,
                "unclassified": unclassified,
                "unconstrained": unconstrained,
                "allowed_before_round": allowed_before_round,
                "mpad_checked": mpad_checked,
                "mpad_unresolved": mpad_unresolved,
            },
            max_shown,
        )
    if mpad_unresolved:
        return _inconclusive(
            name,
            "warning",
            f"{len(mpad_unresolved)} noisy MPAD instruction(s) could not be compared "
            "with the meas class (it declares non-FLIP channels): "
            + _truncate([_where(v) for v in mpad_unresolved], max_shown)
            + "."
            + note,
            {
                "mpad_unresolved": mpad_unresolved,
                "checked": checked,
                "mpad_checked": mpad_checked,
                "unconstrained": unconstrained,
            },
        )
    if checked + mpad_checked == 0:
        return _skip(
            name,
            "warning",
            "no qubit-layer was constrained by the expected_noise profile" + note,
        )
    return _pass(
        name,
        "warning",
        f"All {checked} constrained qubit-layer(s) match the expected noise profile.{note}",
    )


def _is_entangling_2q(name: str) -> bool:
    if name in _ANNOTATIONS or name in _NON_ENTANGLING_2Q:
        return False
    data = _gd(name)
    return bool(data.is_unitary and data.is_two_qubit_gate)


def _external_two_qubit_channel(
    name: str, args: tuple[float, ...], position: int
) -> tuple[str, tuple[float, ...]] | None:
    """Label a two-qubit channel seen from the operand at *position* of its pair.

    ``PAULI_CHANNEL_2`` arguments are reordered so the operand comes first,
    and the terms that act as identity on the operand (``IX``, ``IY``, ``IZ``
    after reordering) are zeroed: they are noise on the other qubit only. The
    two operands of a gate then compare equal when each gets the same channel
    from its own side. Returns ``None`` when no term acts on the operand.
    """
    if name == "PAULI_CHANNEL_2":
        by_pauli = dict(zip(_PAULI_CHANNEL_2_ORDER, args))
        if position == 1:
            by_pauli = {p: by_pauli[p[::-1]] for p in _PAULI_CHANNEL_2_ORDER}
        args = tuple(
            0.0 if p[0] == "I" else by_pauli[p] for p in _PAULI_CHANNEL_2_ORDER
        )
        if not any(args):
            return None
    return (f"{name}:other-pair", args)


def _correlated_error_marginals(insts: list) -> dict[int, float]:
    """Marginal probability of each ``E`` / ``ELSE_CORRELATED_ERROR`` by index.

    ``E(p)`` starts a chain; ``ELSE_CORRELATED_ERROR(p)`` fires with
    probability ``p`` only if no earlier link of the chain fired, so its
    marginal is ``p`` times the product of ``1 - p`` over earlier links.
    """
    marginals: dict[int, float] = {}
    none_fired = 1.0
    for index, inst in enumerate(insts):
        if inst.name not in ("E", "CORRELATED_ERROR", "ELSE_CORRELATED_ERROR"):
            continue
        p = inst.gate_args_copy()[0]
        if inst.name != "ELSE_CORRELATED_ERROR":
            none_fired = 1.0
        marginals[index] = p * none_fired
        none_fired *= 1.0 - p
    return marginals


def _symmetry_layer_index(
    insts: list, start: int, end: int
) -> tuple[dict[int, list[int]], dict[int, dict[str, Any]]]:
    """Index one TICK-delimited layer for ``two_qubit_noise_operand_symmetry``.

    Returns ``touch`` (qubit -> ascending positions of the instructions in
    ``insts[start:end]`` that act on it) and ``layer`` (position -> what the
    window scan needs from that instruction, computed once). Annotations and
    noise channels without effect are left out: the scan skips them.
    """
    touch: dict[int, list[int]] = defaultdict(list)
    layer: dict[int, dict[str, Any]] = {}
    for j in range(start, end):
        nxt = insts[j]
        nm = nxt.name
        if nm in _ANNOTATIONS:
            continue
        qs = _qubits_of(nxt)
        entry: dict[str, Any] = {"name": nm, "qset": set(qs)}
        qubits = set(qs)
        if _is_noise(nm):
            args = tuple(nxt.gate_args_copy())
            if not _noise_has_effect(nm, args):
                continue
            data = _gd(nm)
            entry["noise"] = True
            entry["args"] = args
            if data.is_two_qubit_gate:
                entry["kind"] = "2q"
                pairs = _pairs_of(nxt)
                positions: dict[int, list[tuple[int, int]]] = defaultdict(list)
                for index, pair in enumerate(pairs):
                    for position, q in enumerate(pair):
                        positions[q].append((index, position))
                        qubits.add(q)
                entry["pairs"] = pairs
                entry["pair_sets"] = [set(pair) for pair in pairs]
                entry["positions"] = positions
                entry["external"] = [
                    _external_two_qubit_channel(nm, args, position)
                    for position in (0, 1)
                ]
            elif nm in ("E", "CORRELATED_ERROR", "ELSE_CORRELATED_ERROR"):
                entry["kind"] = "E"
                paulis = []
                for target in nxt.targets_copy():
                    q = target.qubit_value
                    if q is None:
                        continue
                    pauli = (
                        "X"
                        if target.is_x_target
                        else (
                            "Y"
                            if target.is_y_target
                            else "Z" if target.is_z_target else "I"
                        )
                    )
                    paulis.append((q, pauli))
                entry["paulis"] = paulis
            elif data.is_single_qubit_gate:
                entry["kind"] = "1q"
                entry["counts"] = Counter(qs)
                entry["channel"] = _norm_channel(nm, args)
            else:
                continue
        else:
            entry["noise"] = False
        layer[j] = entry
        for q in qubits:
            touch[q].append(j)
    return touch, layer


def _symmetry_window(
    a: int,
    b: int,
    k: int,
    touch: dict[int, list[int]],
    layer: dict[int, dict[str, Any]],
    marginals: dict[int, float],
) -> tuple[dict[int, list[tuple[str, tuple[float, ...]]]], bool, dict[int, str]]:
    """Noise in the window of pair (a, b) of the gate at position *k*.

    The window runs from the gate to the end of its layer, or until both
    operands have been acted on by a non-noise operation. Returns the
    single-qubit channels on each operand, whether two-qubit noise acts on
    the pair, and the operation that stopped each operand.
    """
    one: dict[int, list[tuple[str, tuple[float, ...]]]] = {a: [], b: []}
    two = False
    stopped_by: dict[int, str] = {}
    active = {a, b}
    operands = (a,) if a == b else (a, b)
    pair_set = {a, b}
    for j in _merged_after(touch.get(a, []), touch.get(b, []), k):
        entry = layer[j]
        nm = entry["name"]
        if entry["noise"]:
            kind = entry["kind"]
            args = entry["args"]
            if kind == "2q":
                # A two-qubit channel on another pair that shares one
                # active operand is noise on that operand alone,
                # as a correlated error there is (below).
                pair_sets = entry["pair_sets"]
                for q in operands:
                    if q not in active:
                        continue
                    for index, position in entry["positions"].get(q, ()):
                        if pair_sets[index] == pair_set:
                            continue
                        channel = entry["external"][position]
                        if channel is not None:
                            one[q].append(channel)
                on_pair = []
                for index, _ in entry["positions"].get(a, ()):
                    if pair_sets[index] == pair_set and (
                        not on_pair or on_pair[-1] != index
                    ):
                        on_pair.append(index)
                if nm == "PAULI_CHANNEL_2":
                    for index in on_pair:
                        pair = entry["pairs"][index]
                        for pauli, probability in zip(_PAULI_CHANNEL_2_ORDER, args):
                            if probability <= 0:
                                continue
                            support = [i for i, p in enumerate(pauli) if p != "I"]
                            if len(support) == 2 and active == pair_set:
                                two = True
                            elif len(support) == 1:
                                q = pair[support[0]]
                                if q in active:
                                    one[q].append(
                                        (
                                            f"PAULI_CHANNEL_2:{pauli[support[0]]}",
                                            (probability,),
                                        )
                                    )
                elif active == pair_set and on_pair:
                    two = True
            elif kind == "E":
                touched = entry["qset"] & pair_set
                if touched == pair_set:
                    # As for DEPOLARIZE2 and PAULI_CHANNEL_2 on the
                    # pair: two-qubit noise while both operands are
                    # active, ignored once one has stopped.
                    if active == pair_set:
                        two = True
                else:
                    pair_paulis = []
                    external_paulis = []
                    for q, pauli in entry["paulis"]:
                        if q in (a, b):
                            pair_paulis.append(pauli)
                        else:
                            external_paulis.append(pauli)
                    # External qubits are named by their Paulis only,
                    # as for a two-qubit channel on another pair, so
                    # symmetric crosstalk (E X0 X2 and E X1 X3 after
                    # CX 0 1) compares equal.
                    # An ELSE_CORRELATED_ERROR argument is conditional
                    # on no earlier error in its chain, so every link
                    # is compared by its marginal probability, as E.
                    channel = (
                        f"E:{''.join(sorted(pair_paulis))}:"
                        f"{''.join(sorted(external_paulis))}",
                        (marginals[j],),
                    )
                    for q in touched & active:
                        one[q].append(channel)
            else:
                for q in active:
                    one[q].extend([entry["channel"]] * entry["counts"][q])
            continue
        hit = active & entry["qset"]
        for q in hit:
            stopped_by[q] = nm
            active.remove(q)
        if not active:
            break
    return one, two, stopped_by


def _merged_after(first: list[int], second: list[int], k: int) -> Iterator[int]:
    """Yield the positions after *k* in two ascending lists, merged, once each."""
    i = bisect.bisect_right(first, k)
    j = bisect.bisect_right(second, k)
    while i < len(first) or j < len(second):
        if j >= len(second) or (i < len(first) and first[i] < second[j]):
            yield first[i]
            i += 1
        elif i >= len(first) or second[j] < first[i]:
            yield second[j]
            j += 1
        else:
            yield first[i]
            i += 1
            j += 1


def _detect_noise_before_operations(
    insts: list[stim.CircuitInstruction],
) -> dict[str, int | str] | None:
    """Detect circuits that place single-qubit noise before every operation.

    Under a noise-before convention (such as ScaLERQEC's single-qubit
    independent depolarizing model), each gate, reset and measurement
    is preceded by single-qubit noise on all its operands and no trailing noise
    follows the final operation on any qubit. Because this check examines a
    window *after* each two-qubit gate, such a circuit would otherwise attribute
    the next operation's pre-noise to the preceding gate.

    Returns diagnostic metadata when every non-noise operation in *insts* is
    immediately preceded by effective single-qubit noise on all its operands,
    at least one entangling two-qubit pair is present, no two-qubit or
    correlated noise appears, and no single-qubit noise trails after the final
    operation on any qubit. Returns ``None`` otherwise (exiting on the first
    unpreceded operation or multi-qubit noise channel).
    """
    pending_1q: set[int] = set()
    ops_checked = 0
    entangling_pairs = 0
    for inst in insts:
        nm = inst.name
        if nm in _ANNOTATIONS or nm == "TICK":
            continue
        if _is_noise(nm):
            args = tuple(inst.gate_args_copy())
            if not _noise_has_effect(nm, args):
                continue
            if _gd(nm).is_single_qubit_gate:
                pending_1q.update(_qubits_of(inst))
            else:
                return None
            continue
        qs = set(_qubits_of(inst))
        if not qs:
            continue
        if not qs.issubset(pending_1q):
            return None
        ops_checked += 1
        if _is_entangling_2q(nm):
            entangling_pairs += len(_pairs_of(inst))
        pending_1q.difference_update(qs)
    if entangling_pairs == 0 or ops_checked == 0 or pending_1q:
        return None
    return {
        "noise_placement": "before_operations",
        "ops_checked": ops_checked,
        "entangling_pairs": entangling_pairs,
    }


def check_two_qubit_noise_operand_symmetry(
    circuit: object, max_shown: int = _MAX_SHOWN
) -> PropertyResult:
    """Single-qubit noise after a two-qubit gate is not applied to one operand only.

    Metric moved: logical error rate p_L (a measured rise on 2 of 6 seeded
    re-creations at d <= 5), calibration error

    Inspired by a real failure, found by J. Luo and Y. Suzuki (DEMVal,
    arXiv:2611.20501): a compiler attached two-qubit gate noise only to the
    first operand of ``CX``.

    For each pair of a two-qubit entangling unitary (``SWAP`` excluded), the
    window is the noise that follows the gate up to the next ``TICK`` or the
    next operation on either operand. The pair is flagged when no two-qubit
    noise (``DEPOLARIZE2``, ``PAULI_CHANNEL_2``, or a correlated error on both
    operands) acts on the pair in the window and the multisets of single-qubit
    noise channels (name and arguments) on the two operands differ; a single
    Pauli flip compares equal however it is written (``X_ERROR(p)``,
    ``PAULI_CHANNEL_1`` with one term, a single-support ``PAULI_CHANNEL_2``
    term, a one-qubit ``E``). A
    two-qubit channel or correlated error that pairs one operand with a qubit
    outside the gate counts as noise on that operand alone, unless every term
    is identity on it; the outside qubit is named by its Pauli, not its index,
    so symmetric crosstalk on two outside qubits compares equal. Each link of
    an ``E`` / ``ELSE_CORRELATED_ERROR`` chain is compared by its marginal
    probability, since an ``ELSE`` argument is conditional on the earlier
    links. Two-qubit noise on the pair after one operand has stopped is
    ignored.

    Pure Pauli flips that only change an operand's immediately following
    measurement record are attributed to that measurement and excluded; broad
    channels such as ``DEPOLARIZE1`` remain in the comparison. Unheralded
    single-qubit noise right before an operand's reset is excluded too: the
    reset discards it. Opt-in circuit
    check, severity ``warning``; ``inconclusive`` when the flattened circuit
    exceeds 1,000,000 instructions, or when single-qubit noise consistently
    sits immediately before operations rather than after them.

    Property: ∀ entangling pair (a, b): 2q-noise(a, b) ≠ ∅ ∨ noise1(a) = noise1(b).

    Unsupported behavior / scope: meaningful on noisy circuits whose gate
    noise is meant to be operand-symmetric (a DEM input is ``skipped``; so is
    a circuit with no entangling pair, or with no noise after any of them).
    Incompleteness: noise placed before the gate is not attributed to it — when
    single-qubit noise consistently precedes every gate, reset and measurement
    with no trailing noise, the check returns ``inconclusive`` instead of
    assessing operand symmetry; deliberately asymmetric noise models (for
    example a noisier control) are flagged.
    """
    name = "two_qubit_noise_operand_symmetry"
    real = _prelude(name, circuit, max_shown, "warning")
    if isinstance(real, PropertyResult):
        return real
    too_large = _expansion_too_large(name, real)
    if too_large is not None:
        return too_large
    insts = [i for i in real.flattened() if isinstance(i, stim.CircuitInstruction)]
    noise_before = _detect_noise_before_operations(insts)
    if noise_before is not None:
        return _inconclusive(
            name,
            "warning",
            "single-qubit noise is placed before operations; operand symmetry "
            "is not assessed.",
            noise_before,
        )
    findings: list[dict[str, Any]] = []
    pairs_checked = 0
    noisy_pairs = 0
    marginals = _correlated_error_marginals(insts)
    # Each pair's window ends at the next TICK, so the flattened circuit is
    # walked one TICK-delimited layer at a time. A layer is indexed once
    # (qubit -> instructions that touch it); a pair then visits only the
    # instructions on its own two qubits, in circuit order. An instruction
    # that touches neither operand changes nothing in the window, so the
    # result is the same as a scan of every instruction up to the TICK.
    layer_start = 0
    while layer_start < len(insts):
        layer_end = layer_start
        while layer_end < len(insts) and insts[layer_end].name != "TICK":
            layer_end += 1
        gates = [
            k for k in range(layer_start, layer_end) if _is_entangling_2q(insts[k].name)
        ]
        if gates:
            touch, layer = _symmetry_layer_index(insts, layer_start, layer_end)
        else:
            touch, layer = {}, {}
        for k in gates:
            inst = insts[k]
            for a, b in _pairs_of(inst):
                pairs_checked += 1
                one, two, stopped_by = _symmetry_window(
                    a, b, k, touch, layer, marginals
                )
                if two or one[a] or one[b]:
                    noisy_pairs += 1
                # Compared as Pauli flips where they are one (_as_pauli_flip), so
                # X_ERROR(p) on one operand matches PAULI_CHANNEL_2(XI=p) on the
                # other; reported under the names they were written with.
                paired_a = [False] * len(one[a])
                paired_b = [False] * len(one[b])
                for i, ca in enumerate(one[a]):
                    for j, cb in enumerate(one[b]):
                        if not paired_b[j] and _channels_match(
                            [_as_pauli_flip(ca)], [_as_pauli_flip(cb)], rel_tol=1e-9
                        ):
                            paired_a[i] = paired_b[j] = True
                            break
                one[a] = [
                    channel for i, channel in enumerate(one[a]) if not paired_a[i]
                ]
                one[b] = [
                    channel for i, channel in enumerate(one[b]) if not paired_b[i]
                ]
                for q, op in stopped_by.items():
                    data = _gd(op)
                    if data.produces_measurements:
                        one[q] = [
                            channel
                            for channel in one[q]
                            if not _is_measurement_flip(_as_pauli_flip(channel)[0], op)
                        ]
                    elif data.is_reset:
                        one[q] = [c for c in one[q] if not _erased_by_reset(c)]
                if two:
                    continue
                if not _channels_match(
                    [_as_pauli_flip(c) for c in one[a]],
                    [_as_pauli_flip(c) for c in one[b]],
                    rel_tol=1e-9,
                ):
                    ca, cb = Counter(one[a]), Counter(one[b])
                    findings.append(
                        {
                            "instruction": k,
                            "gate": inst.name,
                            "pair": [a, b],
                            "noise_on_first": [
                                [n, list(x)] for n, x in sorted(ca.elements())
                            ],
                            "noise_on_second": [
                                [n, list(x)] for n, x in sorted(cb.elements())
                            ],
                        }
                    )
        layer_start = layer_end + 1
    if pairs_checked == 0:
        return _skip(
            name,
            "warning",
            "no entangling two-qubit gate in the circuit; no pair was examined.",
            {"pairs_checked": 0, "noisy_pairs": 0},
        )
    if noisy_pairs == 0:
        return _skip(
            name,
            "warning",
            f"no noise follows any of the {pairs_checked} entangling pair(s) "
            "(noiseless gates); there is no operand noise to compare.",
            {"pairs_checked": pairs_checked, "noisy_pairs": 0},
        )
    if findings:
        items = [
            f"{f['gate']} {f['pair'][0]} {f['pair'][1]} at instruction #{f['instruction']}: "
            f"q{f['pair'][0]} gets {_fmt_channels([(n, tuple(x)) for n, x in f['noise_on_first']])}, "
            f"q{f['pair'][1]} gets {_fmt_channels([(n, tuple(x)) for n, x in f['noise_on_second']])}, "
            "no two-qubit noise"
            for f in findings
        ]
        return _fail(
            name,
            "warning",
            f"{len(findings)} of {pairs_checked} entangling pair(s) carry single-qubit "
            "noise on one operand only, with no two-qubit noise. The un-noised "
            "operand is modelled as perfect, so the DEM under-estimates errors on it.",
            items,
            {"pairs": findings},
            max_shown,
            hint=(
                "Hypothesis: gate noise was attached to the first operand only; "
                "use a two-qubit channel (for example DEPOLARIZE2) "
                "or apply the same single-qubit channel to both operands."
            ),
        )
    return _pass(
        name,
        "warning",
        f"All {pairs_checked} entangling pair(s) carry two-qubit noise or symmetric "
        "single-qubit noise.",
    )
