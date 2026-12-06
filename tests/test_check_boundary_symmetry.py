"""Tests for check_boundary_symmetry."""

from __future__ import annotations

from hypothesis import given
import hypothesis.strategies as st
import pytest
import stim

import emlint
from emlint.checks import check_boundary_symmetry
from emlint.checks.graph import _observable_distances
from emlint.frontends import from_stim_dem
from emlint.model import ErrorMechanism, ErrorModel, RepeatBlock
from helpers import _mech, _model, assert_failed

# ---------------------------------------------------------------------------
# Passing cases
# ---------------------------------------------------------------------------


def test_balanced_observable_distances_pass():
    model = ErrorModel(
        detectors={0, 1},
        observables={0, 1},
        error_mechanisms=[
            ErrorMechanism(0.1, frozenset({0}), frozenset()),
            ErrorMechanism(0.1, frozenset({0}), frozenset({0})),
            ErrorMechanism(0.1, frozenset({1}), frozenset()),
            ErrorMechanism(0.1, frozenset({1}), frozenset({1})),
        ],
    )
    result = check_boundary_symmetry(model)
    assert result.passed
    assert result.name == "boundary_symmetry"
    assert result.severity == "warning"
    assert result.counter_example is None
    assert "L0=2, L1=2" in result.message


def test_imbalance_within_threshold_passes():
    model = ErrorModel(
        detectors={0},
        observables={0, 1},
        error_mechanisms=[
            ErrorMechanism(0.1, frozenset(), frozenset({0})),
            ErrorMechanism(0.1, frozenset({0}), frozenset()),
            ErrorMechanism(0.1, frozenset({0}), frozenset({1})),
        ],
    )
    result = check_boundary_symmetry(model, max_imbalance=2)
    assert result.passed
    assert result.name == "boundary_symmetry"
    assert result.severity == "warning"
    assert result.counter_example is None


def _surface_dem(distance: int, observable: int = 0) -> stim.DetectorErrorModel:
    circuit = stim.Circuit.generated(
        "surface_code:rotated_memory_z",
        distance=distance,
        rounds=3,
        after_clifford_depolarization=0.001,
    )
    text = str(circuit.detector_error_model(decompose_errors=True).flattened())
    return stim.DetectorErrorModel(text.replace(" L0", f" L{observable}"))


def _disjoint_pair(d0: int, d1: int) -> stim.DetectorErrorModel:
    """Two independent surface codes: L0 has distance d0, L1 has distance d1."""
    first = _surface_dem(d0, observable=0)
    second = _surface_dem(d1, observable=1)
    return first + stim.DetectorErrorModel(
        f"shift_detectors {first.num_detectors}\n{second}"
    )


@pytest.mark.parametrize("distance", [3, 5])
def test_decomposed_stim_pair_reports_exact_graphlike_distances(distance: int):
    dem = _disjoint_pair(distance, distance)
    result = check_boundary_symmetry(from_stim_dem(dem))
    assert result.passed
    assert result.status == "verdict"
    assert result.severity == "warning"
    assert result.counter_example is None
    assert f"L0={distance}, L1={distance}" in result.message


# ---------------------------------------------------------------------------
# Skipped / inconclusive cases
# ---------------------------------------------------------------------------


def test_single_observable_is_explicitly_skipped():
    model = _model(_mech(0.1, frozenset({0}), frozenset({0})))
    result = assert_failed(check_boundary_symmetry(model))
    assert result.status == "skipped"
    assert result.name == "boundary_symmetry"
    assert result.severity == "warning"
    assert result.counter_example_data == {"num_observables": 1}


def test_undecomposed_hyperedge_dem_is_inconclusive_not_balanced():
    # Without ^ decomposition the weight-3/4 mechanisms cannot be placed on
    # the graph; the star-expansion bound would read L0=2, L1=2 and pass.
    circuit = stim.Circuit.generated(
        "surface_code:rotated_memory_z",
        distance=3,
        rounds=3,
        after_clifford_depolarization=0.001,
    )
    text = str(circuit.detector_error_model().flattened())
    dem = stim.DetectorErrorModel(text.replace(" L0", " L0 L1"))
    result = assert_failed(check_boundary_symmetry(from_stim_dem(dem)))
    assert result.status == "inconclusive"
    assert result.severity == "warning"
    assert result.counter_example_data["reason"] == "non_graphlike_mechanisms"
    assert result.counter_example_data["non_graphlike_count"] > 0


def test_non_graphlike_decomposition_component_is_inconclusive():
    model = ErrorModel(
        detectors={0, 1, 2, 3},
        observables={0, 1},
        error_mechanisms=[
            ErrorMechanism(0.1, frozenset({0}), frozenset({0})),
            ErrorMechanism(0.1, frozenset({1}), frozenset({1})),
            ErrorMechanism(
                0.1,
                frozenset({0, 1, 2, 3}),
                frozenset(),
                decomposition_hints=(
                    (frozenset({0, 1, 2}), frozenset()),
                    (frozenset({3}), frozenset()),
                ),
            ),
        ],
    )
    result = assert_failed(check_boundary_symmetry(model))
    assert result.status == "inconclusive"
    assert result.counter_example_data["non_graphlike_count"] == 1


# ---------------------------------------------------------------------------
# Failing cases
# ---------------------------------------------------------------------------


def test_imbalanced_observable_distances_fail():
    model = ErrorModel(
        detectors={0},
        observables={0, 1},
        error_mechanisms=[
            ErrorMechanism(0.1, frozenset(), frozenset({0})),
            ErrorMechanism(0.1, frozenset({0}), frozenset()),
            ErrorMechanism(0.1, frozenset({0}), frozenset({1})),
        ],
    )
    r = assert_failed(check_boundary_symmetry(model))
    assert r.severity == "warning"
    assert r.status == "verdict"
    assert "L1 distance 2 vs L0 distance 0" in r.counter_example
    assert r.counter_example_data == {
        "cause": "imbalanced_observable_distances",
        "distances": {0: 0, 1: 2},
        "imbalance": 2,
        "max_imbalance": 0,
    }


@pytest.mark.parametrize(("d0", "d1"), [(3, 5), (5, 3)])
def test_real_imbalance_between_decomposed_stim_codes_fails(d0: int, d1: int):
    # Regression: the star-expansion bound reported "balanced: L0=2, L1=2".
    dem = _disjoint_pair(d0, d1)
    result = assert_failed(check_boundary_symmetry(from_stim_dem(dem)))
    assert result.status == "verdict"
    assert result.severity == "warning"
    assert result.counter_example_data["distances"] == {0: d0, 1: d1}
    assert result.counter_example_data["imbalance"] == 2


def test_real_imbalance_fails_through_emlint_check():
    report = emlint.check(
        _disjoint_pair(3, 5), checks={"boundary_symmetry": check_boundary_symmetry}
    )
    (result,) = report.results
    assert not result.passed
    assert result.status == "verdict"
    assert result.counter_example_data["distances"] == {0: 3, 1: 5}


def test_unknown_observable_distance_is_inconclusive():
    """PROD-02 regression: an observable with unknown distance must not be silently
    omitted to produce a passing verdict on the remaining observable(s)."""
    model = ErrorModel(
        detectors={0, 1, 2},
        observables={0, 1},
        error_mechanisms=[
            ErrorMechanism(0.1, frozenset({0, 1}), frozenset({0})),
            ErrorMechanism(0.1, frozenset({2}), frozenset()),
            ErrorMechanism(0.1, frozenset({2}), frozenset({1})),
        ],
    )
    r = assert_failed(check_boundary_symmetry(model))
    assert r.severity == "warning"
    assert r.status == "inconclusive"
    assert "L0" in r.counter_example
    assert r.counter_example_data == {
        "distances": {0: None, 1: 2},
        "unknown": [0],
    }


def test_all_observable_distances_unknown_is_inconclusive():
    model = ErrorModel(
        detectors={0, 1},
        observables={0, 1},
        error_mechanisms=[
            ErrorMechanism(0.1, frozenset({0, 1}), frozenset()),
        ],
    )
    r = assert_failed(check_boundary_symmetry(model))
    assert r.severity == "warning"
    assert r.status == "inconclusive"
    assert "L0, L1" in r.counter_example
    assert r.counter_example_data == {
        "distances": {0: None, 1: None},
        "unknown": [0, 1],
    }


# ---------------------------------------------------------------------------
# Hypothesis: property-based tests
# ---------------------------------------------------------------------------


@given(
    p=st.floats(min_value=1e-4, max_value=0.5, allow_nan=False, allow_infinity=False),
)
def test_symmetric_pair_always_passes(p: float):
    model = ErrorModel(
        detectors={0, 1},
        observables={0, 1},
        error_mechanisms=[
            ErrorMechanism(p, frozenset({0}), frozenset()),
            ErrorMechanism(p, frozenset({0}), frozenset({0})),
            ErrorMechanism(p, frozenset({1}), frozenset()),
            ErrorMechanism(p, frozenset({1}), frozenset({1})),
        ],
    )
    result = check_boundary_symmetry(model)
    assert result.passed
    assert result.severity == "warning"


@given(
    p=st.floats(min_value=1e-4, max_value=0.5, allow_nan=False, allow_infinity=False),
)
def test_asymmetric_pair_always_fails_at_zero_imbalance(p: float):
    model = ErrorModel(
        detectors={0},
        observables={0, 1},
        error_mechanisms=[
            ErrorMechanism(p, frozenset(), frozenset({0})),
            ErrorMechanism(p, frozenset({0}), frozenset()),
            ErrorMechanism(p, frozenset({0}), frozenset({1})),
        ],
    )
    r = assert_failed(check_boundary_symmetry(model, max_imbalance=0))
    assert r.severity == "warning"
    assert "L1 distance 2 vs L0 distance 0" in r.counter_example


def test_multi_observable_flattens_at_most_once(monkeypatch):
    """Regression: _observable_distances must not call model.flattened() per observable."""
    mechs = []
    for o in range(6):
        mechs.append(ErrorMechanism(0.01, frozenset({o}), frozenset()))
        mechs.append(ErrorMechanism(0.01, frozenset({o}), frozenset({o})))
    block = RepeatBlock(tuple(mechs), count=2, detector_offset_per_iteration=6)
    model = ErrorModel(
        detectors=set(range(12)),
        observables=set(range(6)),
        error_mechanisms=[block],
    )
    calls = 0
    orig = ErrorModel.flattened

    def counted(self):
        nonlocal calls
        calls += 1
        return orig(self)

    monkeypatch.setattr(ErrorModel, "flattened", counted)
    result = check_boundary_symmetry(model)
    assert result.passed
    assert calls <= 1


def test_zero_stride_repeat_matches_flattened_boundary_symmetry():
    body = (
        ErrorMechanism(0.01, frozenset({0}), frozenset()),
        ErrorMechanism(0.01, frozenset({0}), frozenset({0})),
        ErrorMechanism(0.01, frozenset({1}), frozenset()),
        ErrorMechanism(0.01, frozenset({1}), frozenset({1})),
    )
    rep = ErrorModel(
        detectors={0, 1},
        observables={0, 1},
        error_mechanisms=[
            RepeatBlock(body, count=1000, detector_offset_per_iteration=0)
        ],
    )
    flat = ErrorModel(
        detectors={0, 1},
        observables={0, 1},
        error_mechanisms=list(body),
    )
    r_rep = check_boundary_symmetry(rep)
    r_flat = check_boundary_symmetry(flat)
    assert r_rep.passed == r_flat.passed
    assert r_rep.message == r_flat.message


# ---------------------------------------------------------------------------
# Boundary-free logicals (closed odd cycles in the doubled graph)
# ---------------------------------------------------------------------------


def test_bulk_closed_logical_sets_distance_without_boundary_path():
    # D9-D17, D17-D18, D18-D10, D10-D9 L0 form a boundary-free loop of weight 4;
    # no logical of weight 3 or less exists (brute-force checked on examples/fixed.dem).
    model = ErrorModel(
        detectors={9, 10, 17, 18},
        observables={0},
        error_mechanisms=[
            ErrorMechanism(0.001, frozenset({9, 17}), frozenset()),
            ErrorMechanism(0.001, frozenset({10, 18}), frozenset()),
            ErrorMechanism(0.001, frozenset({17, 18}), frozenset()),
            ErrorMechanism(0.001, frozenset({9, 10}), frozenset({0})),
        ],
    )
    assert _observable_distances(model) == {0: 4}


def test_bulk_closed_logical_five_mechanism_loop():
    # Weight-5 loop through D8, D9, D10, D16, D18 flipping L0 (examples/buggy.dem).
    model = ErrorModel(
        detectors={8, 9, 10, 16, 18},
        observables={0},
        error_mechanisms=[
            ErrorMechanism(0.001, frozenset({8, 16}), frozenset()),
            ErrorMechanism(0.001, frozenset({10, 18}), frozenset()),
            ErrorMechanism(0.001, frozenset({8, 9}), frozenset()),
            ErrorMechanism(0.001, frozenset({16, 18}), frozenset()),
            ErrorMechanism(0.001, frozenset({9, 10}), frozenset({0})),
        ],
    )
    assert _observable_distances(model) == {0: 5}


def test_two_mechanisms_sharing_detectors_give_weight_two_logicals():
    # mech1 + mech2 has empty detector parity and flips L0 once: weight-2 logical.
    model = ErrorModel(
        detectors={0, 1},
        observables={0, 1},
        error_mechanisms=[
            ErrorMechanism(0.1, frozenset({0, 1}), frozenset({0})),
            ErrorMechanism(0.1, frozenset({0, 1}), frozenset({1})),
        ],
    )
    assert _observable_distances(model) == {0: 2, 1: 2}
    assert check_boundary_symmetry(model).passed


def test_long_boundary_free_ring_logical_is_exact():
    # A 30-detector ring whose single observable sits on one edge: the only logical
    # is the full loop, so the distance is 30 (exercises the doubling cutoff rounds).
    n = 30
    model = ErrorModel(
        detectors=set(range(n)),
        observables={0},
        error_mechanisms=[
            ErrorMechanism(
                0.01,
                frozenset({i, (i + 1) % n}),
                frozenset({0}) if i == 0 else frozenset(),
            )
            for i in range(n)
        ],
    )
    assert _observable_distances(model) == {0: n}
