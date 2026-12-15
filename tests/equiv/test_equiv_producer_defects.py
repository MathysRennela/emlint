"""Six known producer defects, each caught by ``emlint equiv`` and ``emlint relate``.

Six silent defects found in real DEM producers by J. Luo and Y. Suzuki
(DEMVal, arXiv:2611.20501), re-created as mutations of Stim references: a rate conversion, three canonicalisation defects, noise on one
operand of a two-qubit gate, and a dropped ``TICK`` at a ``REPEAT`` boundary.
Each must be caught by ``emlint.equiv`` and by ``emlint.relate`` at its
documented setting. A defect that passes every applicable predicate is a coverage gap: it
is recorded in the test, not tuned away.
"""

from __future__ import annotations

import pytest
import stim

import emlint

P = 1e-3


def _surface(**noise: float) -> stim.Circuit:
    return stim.Circuit.generated(
        "surface_code:rotated_memory_z", distance=3, rounds=3, **noise
    )


REFERENCE = _surface(
    after_clifford_depolarization=P,
    before_round_data_depolarization=P,
    before_measure_flip_probability=P,
)


def _map_instructions(circuit: stim.Circuit, fn) -> stim.Circuit:
    out = stim.Circuit()
    for inst in circuit:
        if isinstance(inst, stim.CircuitRepeatBlock):
            out.append(
                stim.CircuitRepeatBlock(
                    inst.repeat_count, _map_instructions(inst.body_copy(), fn)
                )
            )
        else:
            for new in fn(inst):
                out.append(new)
    return out


def _dem(circuit: stim.Circuit) -> stim.DetectorErrorModel:
    return circuit.detector_error_model(decompose_errors=True)


def _relate_fails(dem: stim.DetectorErrorModel, circuit: stim.Circuit) -> bool:
    report = emlint.relate(dem, circuit, context={"relation_intent": "derived"})
    return any(r.status == "verdict" and not r.passed for r in report.results)


def test_reference_passes_both_tools():
    dem = _dem(REFERENCE)
    assert emlint.equiv(dem, _dem(REFERENCE)).outcome == "met"
    assert not _relate_fails(dem, REFERENCE)


# ---------------------------------------------------------------------------
# Rate conversion: depolarizing channels converted to independent Pauli components
# ---------------------------------------------------------------------------

_PAULIS_2 = [a + b for a in "IXYZ" for b in "IXYZ"][1:]


def _independent_components(inst: stim.CircuitInstruction):
    targets = inst.targets_copy()
    if inst.name == "DEPOLARIZE1":
        (p,) = inst.gate_args_copy()
        for basis in "XYZ":
            yield stim.CircuitInstruction(f"{basis}_ERROR", targets, [p / 3])
    elif inst.name == "DEPOLARIZE2":
        (p,) = inst.gate_args_copy()
        for a, b in zip(targets[::2], targets[1::2]):
            for pauli in _PAULIS_2:
                parts = [
                    stim.target_pauli(q.value, s)
                    for q, s in zip((a, b), pauli)
                    if s != "I"
                ]
                yield stim.CircuitInstruction("CORRELATED_ERROR", parts, [p / 15])
    else:
        yield inst


def test_rate_conversion_q_equals_p_over_3():
    buggy = _dem(_map_instructions(REFERENCE, _independent_components))
    result = emlint.equiv(_dem(REFERENCE), buggy)
    assert result.level("equivalent").status == "fails"
    assert result.exit_code == 1
    assert result.class_metrics["max_relative_deviation"] > 1e-6
    # relate catches it through the relative criterion at its default setting.
    assert _relate_fails(buggy, REFERENCE)


# ---------------------------------------------------------------------------
# Canonicalisation defects on the DEM itself
# ---------------------------------------------------------------------------


def _lines(dem: stim.DetectorErrorModel) -> list[stim.DemInstruction]:
    return [i for i in dem.flattened() if i.type == "error"]


def _rebuild(dem: stim.DetectorErrorModel, errors) -> stim.DetectorErrorModel:
    out = stim.DetectorErrorModel()
    for inst in dem.flattened():
        if inst.type != "error":
            out.append(inst)
    for inst in errors:
        out.append(inst)
    return out


def _key(inst: stim.DemInstruction) -> tuple[frozenset, frozenset]:
    dets, obs = set(), set()
    for t in inst.targets_copy():
        if t.is_relative_detector_id():
            dets ^= {t.val}
        elif t.is_logical_observable_id():
            obs ^= {t.val}
    return frozenset(dets), frozenset(obs)


def _undecomposed(dem: stim.DetectorErrorModel) -> list[stim.DemInstruction]:
    out = []
    for inst in _lines(dem):
        dets, obs = _key(inst)
        targets = [stim.target_relative_detector_id(d) for d in sorted(dets)]
        targets += [stim.target_logical_observable_id(o) for o in sorted(obs)]
        out.append(stim.DemInstruction("error", inst.args_copy(), targets))
    return out


# Two observables whose faults share one detector: X on qubit 0 flips
# (D0, L0), X on qubit 1 flips (D0, L1).
MERGED_OBSERVABLES_REFERENCE = stim.Circuit("""
    X_ERROR(0.001) 0
    X_ERROR(0.002) 1
    M 0 1
    DETECTOR rec[-1] rec[-2]
    OBSERVABLE_INCLUDE(0) rec[-2]
    OBSERVABLE_INCLUDE(1) rec[-1]
    """)


def test_merges_classes_that_differ_in_observables():
    # (D, O1) and (D, O2) merged into one line keyed by O1.
    dem = MERGED_OBSERVABLES_REFERENCE.detector_error_model()
    lines = _undecomposed(dem)
    assert {_key(i) for i in lines} == {
        (frozenset({0}), frozenset({0})),
        (frozenset({0}), frozenset({1})),
    }
    p, q = (i.args_copy()[0] for i in lines)
    merged = stim.DemInstruction("error", [p + q - 2 * p * q], lines[0].targets_copy())
    mutant = _rebuild(dem, [merged])
    result = emlint.equiv(dem, mutant)
    assert result.level("equivalent").status == "fails"
    assert result.level("close").status == "fails"
    assert result.class_metrics["unshared"] == 1
    assert _relate_fails(mutant, MERGED_OBSERVABLES_REFERENCE)


# A reference whose DEM has an undetectable observable flip (empty detector
# set), as when an observable qubit is left unprotected.
UNDETECTABLE_CLASS_REFERENCE = REFERENCE + stim.Circuit(
    "X_ERROR(0.001) 30\nM 30\nOBSERVABLE_INCLUDE(0) rec[-1]"
)


def test_drops_the_undetectable_class():
    dem = UNDETECTABLE_CLASS_REFERENCE.detector_error_model()
    lines = _undecomposed(dem)
    assert any(not _key(i)[0] and _key(i)[1] for i in lines)
    mutant = _rebuild(dem, [i for i in lines if _key(i)[0] or not _key(i)[1]])
    result = emlint.equiv(dem, mutant)
    assert result.level("equivalent").status == "fails"
    assert result.class_metrics["unshared"] == 1
    assert _relate_fails(mutant, UNDETECTABLE_CLASS_REFERENCE)


# Two independent channels on one class: the reference folds them by XOR.
TWO_CHANNELS_REFERENCE = stim.Circuit("""
    X_ERROR(0.001) 0
    X_ERROR(0.001) 0
    M 0
    DETECTOR rec[-1]
    OBSERVABLE_INCLUDE(0) rec[-1]
    """)


def test_additive_merge_of_two_channels():
    dem = TWO_CHANNELS_REFERENCE.detector_error_model()
    mutant = stim.DetectorErrorModel("error(0.002) D0 L0")
    result = emlint.equiv(dem, mutant)
    # 2pq = 2e-6: beyond the rounding band and the default close tolerance.
    assert result.level("equivalent").status == "fails"
    assert result.level("close").status == "fails"
    assert result.bound["sum_abs_delta"] == pytest.approx(2e-6, rel=1e-9)
    assert _relate_fails(mutant, TWO_CHANNELS_REFERENCE)


# ---------------------------------------------------------------------------
# Two-qubit noise applied to the first operand only
# ---------------------------------------------------------------------------


def _first_operand_only(inst: stim.CircuitInstruction):
    if inst.name == "DEPOLARIZE2":
        targets = inst.targets_copy()
        yield stim.CircuitInstruction(
            "DEPOLARIZE1", targets[::2], inst.gate_args_copy()
        )
    else:
        yield inst


def test_first_operand_noise():
    buggy = _dem(_map_instructions(REFERENCE, _first_operand_only))
    result = emlint.equiv(_dem(REFERENCE), buggy)
    assert result.level("equivalent").status == "fails"
    assert result.level("close").status == "fails"
    assert _relate_fails(buggy, REFERENCE)


# ---------------------------------------------------------------------------
# The TICK at a REPEAT boundary is dropped, so a noise model that
# adds idle noise per TICK layer adds one layer fewer per round
# ---------------------------------------------------------------------------


def _layer_noise(circuit: stim.Circuit, p: float) -> stim.Circuit:
    qubits = list(range(circuit.num_qubits))

    def fn(inst):
        yield inst
        if inst.name == "TICK":
            yield stim.CircuitInstruction("DEPOLARIZE1", qubits, [p])

    return _map_instructions(circuit, fn)


def _drop_last_tick_of_repeat(circuit: stim.Circuit) -> stim.Circuit:
    out = stim.Circuit()
    for inst in circuit:
        if isinstance(inst, stim.CircuitRepeatBlock):
            body = inst.body_copy()
            ticks = [k for k, i in enumerate(body) if i.name == "TICK"]
            trimmed = stim.Circuit()
            for k, i in enumerate(body):
                if k != ticks[-1]:
                    trimmed.append(i)
            out.append(stim.CircuitRepeatBlock(inst.repeat_count, trimmed))
        else:
            out.append(inst)
    return out


def test_dropped_boundary_tick():
    noiseless = _surface()
    reference = _layer_noise(noiseless, P)
    buggy = _layer_noise(_drop_last_tick_of_repeat(noiseless), P)
    assert reference.num_ticks != buggy.num_ticks
    result = emlint.equiv(_dem(reference), _dem(buggy))
    assert result.level("equivalent").status == "fails"
    assert _relate_fails(_dem(buggy), reference)
