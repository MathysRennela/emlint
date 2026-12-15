"""Symptom naming used by the circuit-input distance refutation (distance.py).

A refutation is reported only when every witness mechanism is realised by one
circuit fault location whose own effect is that mechanism's symptom. These
tests pin how a witness mechanism's symptom is named for that comparison.
"""

from __future__ import annotations

from types import SimpleNamespace

from emlint.circuits.distance import _witness_symptoms


def test_witness_symptoms_name_detectors_then_observables() -> None:
    flat = [
        SimpleNamespace(detectors=frozenset({8, 1}), observables=frozenset({2, 0})),
        SimpleNamespace(detectors=frozenset(), observables=frozenset({2})),
    ]
    assert _witness_symptoms(flat, [0, 1]) == [["D1", "D8", "L0", "L2"], ["L2"]]


def test_witness_symptoms_follow_the_requested_indices_only() -> None:
    flat = [
        SimpleNamespace(detectors=frozenset({0}), observables=frozenset()),
        SimpleNamespace(detectors=frozenset({5}), observables=frozenset({1})),
    ]
    assert _witness_symptoms(flat, [1]) == [["D5", "L1"]]
