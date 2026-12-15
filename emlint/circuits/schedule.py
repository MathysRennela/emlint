"""Check of the ``TICK`` layers at the seams of ``REPEAT`` blocks."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import stim

from emlint.report import PropertyResult

from ._common import (
    _MAX_SHOWN,
    _ANNOTATIONS,
    _expansion_too_large,
    _fail,
    _is_noise,
    _items,
    _pass,
    _prelude,
    _qubits_of,
    _skip,
)


def _is_op(name: str) -> bool:
    """True for gates, measurements and resets (anything that occupies a qubit)."""
    return name not in _ANNOTATIONS and not _is_noise(name)


def _split_edges(
    items: Sequence[stim.CircuitInstruction],
) -> tuple[list[stim.CircuitInstruction], list[stim.CircuitInstruction], bool]:
    """(ops before the first TICK, ops after the last TICK, has TICK)."""
    first: list[stim.CircuitInstruction] = []
    last: list[stim.CircuitInstruction] = []
    seen_tick = False
    for inst in items:
        if inst.name == "TICK":
            seen_tick = True
            last = []
            continue
        if inst.name in _ANNOTATIONS:
            continue
        if not seen_tick:
            first.append(inst)
        last.append(inst)
    if not seen_tick:
        last = list(first)
    return first, last, seen_tick


def _occupation(layer: Sequence[stim.CircuitInstruction]) -> dict[int, str]:
    occ: dict[int, str] = {}
    for inst in layer:
        if _is_op(inst.name):
            for q in _qubits_of(inst):
                occ.setdefault(q, inst.name)
    return occ


def _flat_list(items: Sequence[object]) -> list[stim.CircuitInstruction]:
    c = stim.Circuit()
    for it in items:
        if isinstance(it, stim.CircuitInstruction):
            c.append(it)
        elif isinstance(it, stim.CircuitRepeatBlock):
            c.append(it)
    return [i for i in c.flattened() if isinstance(i, stim.CircuitInstruction)]


def check_repeat_boundary_tick_consistency(
    circuit: object,
    max_shown: int = _MAX_SHOWN,
) -> PropertyResult:
    """A ``REPEAT`` body that uses ``TICK`` does not fuse tick layers at its seams.

    Metric moved: calibration error (only of a noise model that a tick-layer
    rule later attaches; the DEM of the circuit as written is unchanged)

    Inspired by a real failure, found by J. Luo and Y. Suzuki (DEMVal,
    arXiv:2611.20501): an exporter emitted ``REPEAT`` bodies without their boundary ``TICK``, so the
    last layer of iteration k and the first layer of iteration k+1 became one
    tick layer. The DEM is unchanged (noise is positional), but any tick-layer
    noise rule (SD6, SI1000) or scheduler applied to the exported circuit sees
    fused layers.

    For each ``REPEAT N { body }`` with ``N >= 2`` whose body contains ``TICK``,
    a seam fails only when one qubit is occupied by a gate, measurement or
    reset on both sides of it (a double occupation). Seams:

    - inner seam: the body's layer after its last ``TICK`` followed by its
      layer before its first ``TICK`` (iteration k to k+1);
    - outer seams: the layer before the block (operations after the last
      ``TICK`` that precedes it in the same parent block) followed by the
      body's first layer, and the body's last layer followed by the layer
      after the block.

    A fused outer seam without a double occupation is not flagged: flagging
    every fused outer seam would fire on every ``stim.Circuit.generated`` memory circuit with a
    ``REPEAT`` (its final data measurement shares the last round's ``MR`` layer
    on disjoint qubits). Opt-in circuit check, severity ``warning``;
    ``inconclusive`` when the flattened circuit exceeds 1,000,000
    instructions.

    Property: no seam of a REPEAT block (N >= 2, TICK in the body) has a qubit
    occupied on both sides.

    Unsupported behavior / scope: circuits whose ``REPEAT`` bodies use ``TICK``
    (a DEM input is ``skipped``; so is a circuit with no ``REPEAT`` block of
    count >= 2 whose body uses ``TICK``, since no seam is examined). Incompleteness: outer seams of nested blocks
    only look at the parent block's own instructions.
    """
    name = "repeat_boundary_tick_consistency"
    real = _prelude(name, circuit, max_shown, "warning")
    if isinstance(real, PropertyResult):
        return real
    too_large = _expansion_too_large(name, real)
    if too_large is not None:
        return too_large

    findings: list[dict[str, Any]] = []
    blocks_checked = 0
    blocks_seen = 0

    def _seam(kind: str, path: str, left: list, right: list) -> None:
        if not left or not right:
            return
        lo, ro = _occupation(left), _occupation(right)
        doubles = [
            {"qubit": q, "before_seam": lo[q], "after_seam": ro[q]}
            for q in sorted(set(lo) & set(ro))
        ]
        if not doubles:
            return
        findings.append(
            {
                "block": path,
                "seam": kind,
                "left_layer": [str(i) for i in left],
                "right_layer": [str(i) for i in right],
                "double_occupation": doubles,
            }
        )

    def _walk(block: stim.Circuit, path: str) -> None:
        nonlocal blocks_checked, blocks_seen
        items = _items(block)
        for idx, it in enumerate(items):
            if not isinstance(it, stim.CircuitRepeatBlock):
                continue
            blocks_seen += 1
            here = f"{path}REPEAT#{idx}"
            body = it.body_copy()
            _walk(body, here + "/")
            if it.repeat_count < 2:
                continue
            body_flat = [
                i for i in body.flattened() if isinstance(i, stim.CircuitInstruction)
            ]
            first, last, has_tick = _split_edges(body_flat)
            if not has_tick:
                continue
            blocks_checked += 1
            _seam("inner", here, last, first)
            _, before, _ = _split_edges(_flat_list(items[:idx]))
            after, _, _ = _split_edges(_flat_list(items[idx + 1 :]))
            _seam("entry", here, before, first)
            _seam("exit", here, last, after)

    _walk(real, "")
    if blocks_checked == 0:
        return _skip(
            name,
            "warning",
            "no REPEAT block with a repeat count >= 2 whose body uses TICK "
            f"(found {blocks_seen} REPEAT block(s)); no seam was examined.",
            {"repeat_blocks": blocks_seen, "blocks_checked": 0},
        )
    if findings:
        items_txt = []
        for f in findings:
            dbl = ", ".join(
                f"q{d['qubit']}: {d['before_seam']} then {d['after_seam']}"
                for d in f["double_occupation"]
            )
            items_txt.append(
                f"{f['block']} {f['seam']} seam fuses {len(f['left_layer'])} + "
                f"{len(f['right_layer'])} operation(s) into one tick layer"
                + (f"; double occupation {dbl}" if dbl else "")
            )
        return _fail(
            name,
            "warning",
            f"{len(findings)} REPEAT seam(s) fuse tick layers with a qubit occupied "
            "on both sides. Two operations on one qubit in one tick layer break "
            "per-layer noise models, which assign idle and gate noise per layer.",
            items_txt,
            {"seams": findings},
            max_shown,
            hint=(
                "Hypothesis: a TICK at the start or end of the REPEAT body was "
                "dropped; add it so each listed qubit gets one operation per layer."
            ),
        )
    return _pass(
        name,
        "warning",
        f"No doubly occupied fused tick layer at the seams of {blocks_checked} "
        "REPEAT block(s) using TICK.",
    )
