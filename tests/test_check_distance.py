"""Tests for the production check ``distance``.

The detailed search tests (meet-in-the-middle, connected neighborhood, odd
cycles, units) predate the promotion and live in the experimental test suite, importing
the same functions. This file covers the production contract:
opt-in registration, the declared ``expected_distance`` context, the
size-dependent time budget, and refutation only (never a pass on a target).
"""

from __future__ import annotations

import math

import hypothesis.strategies as st
import pytest
from hypothesis import given, settings

import stim

import emlint
from emlint.checks import (
    CHECK_SPECS,
    DEFAULT_CHECKS,
    OPT_IN_CHECKS,
    check_distance,
)
from emlint.checks.distance import _distance_time_budget
from emlint.frontends import from_stim_dem
from emlint.model import ErrorMechanism, ErrorModel
from helpers import _mech, _model, assert_failed


def _chain(n: int) -> ErrorModel:
    """Repetition-like chain D0..D{n-1} with boundary edges; distance n + 1."""
    mechs = [_mech(0.01, frozenset({0}), frozenset({0}))]
    mechs += [_mech(0.01, frozenset({i, i + 1})) for i in range(n - 1)]
    mechs.append(_mech(0.01, frozenset({n - 1})))
    return _model(*mechs)


def _stim_graphlike(kind: str, d: int) -> stim.DetectorErrorModel:
    """A Stim-generated graphlike DEM (repetition or decomposed surface code)."""
    if kind == "repetition":
        circuit = stim.Circuit.generated(
            "repetition_code:memory",
            distance=d,
            rounds=d,
            after_clifford_depolarization=0.01,
        )
        return circuit.detector_error_model()
    circuit = stim.Circuit.generated(
        "surface_code:rotated_memory_x",
        distance=d,
        rounds=d,
        after_clifford_depolarization=0.001,
    )
    dem = circuit.detector_error_model(decompose_errors=True)
    # Keep the graphlike components: every ^ component as its own mechanism.
    out = stim.DetectorErrorModel()
    for inst in dem.flattened():
        if inst.type != "error":
            out.append(inst)
            continue
        part: list = []
        for target in inst.targets_copy() + [stim.target_separator()]:
            if target.is_separator():
                if part:
                    out.append("error", inst.args_copy(), part)
                part = []
            else:
                part.append(target)
    return out


def _boundary_detector_with_logical(dem: stim.DetectorErrorModel) -> int:
    for inst in dem.flattened():
        if inst.type == "error":
            targets = inst.targets_copy()
            dets = [t.val for t in targets if t.is_relative_detector_id()]
            if len(dets) == 1 and any(t.is_logical_observable_id() for t in targets):
                return dets[0]
    raise AssertionError("no boundary edge carrying a logical")


# ---------------------------------------------------------------------------
# Regression fixture from Dueñez, "An Introduction to Quantum Error Correction
# for Mathematicians" (UTSA notes, 2026-10-22), Problem 4.5 / §3: the rotated
# patch of odd distance d is a [[d^2, 1, d]] code, so its minimum undetectable
# logical weight is exactly d. check_distance is refutation-only, so a declared
# target above d must be refuted with distance d, and a target of d must be
# inconclusive (no witness below d).
# ---------------------------------------------------------------------------


def _surface_patch_dem(d: int) -> "stim.DetectorErrorModel":
    circuit = stim.Circuit.generated(
        "surface_code:rotated_memory_x",
        distance=d,
        rounds=d,
        after_clifford_depolarization=0.001,
    )
    dem = circuit.detector_error_model(decompose_errors=True)
    # Keep each ^ component as its own mechanism (graphlike decomposition),
    # matching the convention used by _stim_graphlike.
    out = stim.DetectorErrorModel()
    for inst in dem.flattened():
        if inst.type != "error":
            out.append(inst)
            continue
        part: list = []
        for target in inst.targets_copy() + [stim.target_separator()]:
            if target.is_separator():
                if part:
                    out.append("error", inst.args_copy(), part)
                part = []
            else:
                part.append(target)
    return out


def test_surface_patch_distance_matches_paper_claim():
    # d = 3 (the nine-qubit patch): distance must be exactly 3.
    dem = _surface_patch_dem(3)
    model = from_stim_dem(dem)
    # Target equal to the true distance: no witness below it -> inconclusive.
    r_equal = check_distance(model, 3)
    assert r_equal.status == "inconclusive"
    assert not r_equal.passed
    # Target above the true distance: refuted with distance 3.
    r_above = check_distance(model, 4)
    assert r_above.status == "verdict"
    assert not r_above.passed
    assert r_above.counter_example_data is not None
    assert r_above.counter_example_data.get("distance") == 3


def test_registered_opt_in_global_error():
    spec = CHECK_SPECS["distance"]
    assert (spec.severity, spec.scope, spec.opt_in) == ("error", "global", True)
    assert spec.deterministic and spec.accepts_expected_distance
    assert "distance" in OPT_IN_CHECKS and "distance" not in DEFAULT_CHECKS


def test_at_the_true_distance_is_inconclusive_never_pass():
    r = check_distance(_chain(4), 5)
    assert r.name == "distance"
    assert not r.passed and r.status == "inconclusive"
    assert r.severity == "error"


def test_report_only_mode_reports_the_exact_graphlike_distance():
    r = check_distance(_chain(3))
    assert r.passed and r.status == "verdict"
    assert "graphlike distance of this DEM is 4" in r.message


@pytest.mark.parametrize("method", ["graph", "neighborhood", "combinatorial"])
@pytest.mark.parametrize("target", [None, 3])
def test_no_observables_is_skipped_never_passed(method, target):
    """On a declared target (and in report-only mode) the check never
    passes; every method skips a model without observables alike."""
    r = check_distance(_model(_mech(0.1, frozenset({0, 1}))), target, method=method)
    assert r.status == "skipped"
    assert not r.passed
    assert r.counter_example_data is not None
    assert r.counter_example_data["reason"] == "no_observables"


def test_empty_model_on_a_target_is_never_a_pass():
    r = check_distance(ErrorModel(set(), set(), []), 3)
    assert not r.passed and r.status != "verdict"


@pytest.mark.parametrize(
    "kind, d", [("repetition", 3), ("repetition", 5), ("surface", 3), ("surface", 5)]
)
def test_report_only_graphlike_distance_matches_stim(kind, d):
    """Oracle: report-only graphlike distance equals Stim's
    shortest_graphlike_error on Stim-generated graphlike DEMs."""
    dem = _stim_graphlike(kind, d)
    expected = len(dem.shortest_graphlike_error())
    r = check_distance(from_stim_dem(dem), time_budget_s=math.inf)
    assert r.passed and r.status == "verdict"
    assert r.severity == "error"
    assert f"graphlike distance of this DEM is {expected} " in r.message


@pytest.mark.parametrize("kind, d", [("repetition", 3), ("surface", 3)])
def test_zero_probability_mechanism_matches_stim(kind, d):
    """A p = 0 mechanism never fires; Stim drops it, and so does
    distance (report-only value, and no refutation of the true distance)."""
    dem = _stim_graphlike(kind, d)
    k = _boundary_detector_with_logical(dem)
    with_zero = dem + stim.DetectorErrorModel(f"error(0) D{k}")
    expected = len(with_zero.shortest_graphlike_error())
    assert expected == d
    model = from_stim_dem(with_zero)
    report = check_distance(model, time_budget_s=math.inf)
    assert report.passed
    assert f"graphlike distance of this DEM is {expected} " in report.message
    at_target = check_distance(model, d, time_budget_s=math.inf)
    assert at_target.status == "inconclusive" and not at_target.passed
    witness = assert_failed(check_distance(model, d + 1, time_budget_s=math.inf))
    assert "error(0.0)" not in witness.counter_example
    assert witness.counter_example_data["distance"] == d


def test_only_zero_probability_logical_is_not_a_distance_zero():
    """error(0) L0 never fires, so it is no zero-detector logical."""
    model = _model(_mech(0.0, frozenset(), frozenset({0})), *_chain(2).flattened())
    r = check_distance(model)
    assert r.passed
    assert "graphlike distance of this DEM is 3" in r.message


def test_default_time_budget_is_size_dependent():
    assert _distance_time_budget(0) == pytest.approx(2.0)
    assert _distance_time_budget(2_000) == pytest.approx(3.0)
    assert _distance_time_budget(10**7) == pytest.approx(10.0)


def test_dispatcher_routes_the_expected_distance_context():
    text = "error(0.1) D0 L0\nerror(0.1) D0\ndetector D0"
    report = emlint.check(text, checks={"distance": check_distance})
    (res,) = report.results
    assert res.passed  # report-only: exact distance 2, no target
    report = emlint.check(
        text, checks={"distance": check_distance}, context={"expected_distance": 3}
    )
    (res,) = report.results
    assert res.status == "verdict" and not res.passed and res.severity == "error"


def test_default_battery_does_not_run_distance():
    report = emlint.check("error(0.1) D0 L0\nerror(0.1) D0\ndetector D0")
    assert "distance" not in {r.name for r in report.results}


# ---------------------------------------------------------------------------
# Failing cases
# ---------------------------------------------------------------------------


def test_below_the_target_names_a_revalidated_witness():
    r = assert_failed(check_distance(_chain(2), 4))
    assert r.severity == "error" and r.status == "verdict"
    assert r.counter_example_data["distance"] == 3
    assert r.counter_example_data["witness_revalidated"] is True
    assert "error(0.01) D0 L0" in r.counter_example


def test_exhausted_time_budget_is_inconclusive_fast(monkeypatch):
    # A hypergraph DEM whose bounded search outlasts a 1 ms budget; the result
    # must never pass. Deterministic: a fake clock passes the budget at the
    # first poll (the search takes about 175 ms of real time; that the
    # deadline is polled is test_time_budget_is_polled_while_flattening).
    import types

    from emlint.checks import graph as checks_module

    ticks = iter([0.0])
    monkeypatch.setattr(
        checks_module,
        "time",
        types.SimpleNamespace(perf_counter=lambda: next(ticks, 100.0)),
    )
    mechs = [
        ErrorMechanism(0.01, frozenset({i, i + 1, i + 2}), frozenset())
        for i in range(60)
    ]
    mechs.append(ErrorMechanism(0.01, frozenset({0}), frozenset({0})))
    model = ErrorModel(set(range(62)), {0}, mechs)
    r = check_distance(model, 6, time_budget_s=1e-3)
    assert not r.passed and r.status == "inconclusive" and r.severity == "error"
    data = r.counter_example_data
    assert data["time_budget_exhausted"] is True
    assert data["time_budget_s"] == pytest.approx(1e-3)
    assert data["certified_pass_excluded"] is True
    assert "time budget" in r.message


@pytest.mark.parametrize("bad", [0, -1.0, True, "1"])
def test_invalid_time_budget_is_skipped(bad):
    r = check_distance(_chain(2), 4, time_budget_s=bad)
    assert r.status == "skipped" and not r.passed


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -0.5, 1.5])
@pytest.mark.parametrize("target", [None, 3])
def test_undefined_probability_is_inconclusive_never_a_verdict(bad, target):
    """NaN, infinite, negative (or above 1) probabilities make the noise
    model undefined: inconclusive, never a refutation or a pass."""
    model = _model(*_chain(2).flattened(), _mech(bad, frozenset({0})))
    r = check_distance(model, target)
    assert not r.passed
    assert r.status == "inconclusive"
    assert r.severity == "error"
    assert "invalid probability" in (r.counter_example or "")


def test_hypergraph_disconnected_report_only_is_never_a_pass():
    """The star expansion reaches no observable, yet a logical exists;
    report-only mode must not pass ("Distance at most 3", exit 0)."""
    for text in (
        "error(0.01) D0 D1 D2 D3 L0\nerror(0.01) D0 D1\nerror(0.01) D2 D3",
        "error(0.01) D0 D1 ^ D2 D3 L0\nerror(0.01) D0 D1\nerror(0.01) D2 D3",
    ):
        r = check_distance(from_stim_dem(stim.DetectorErrorModel(text)))
        assert not r.passed
        assert r.status == "inconclusive"
        assert r.counter_example_data is not None
        assert r.counter_example_data["witness_revalidated"] is True
        report = emlint.check(text, checks={"distance": emlint.ALL_CHECKS["distance"]})
        assert report.has_inconclusive()  # exit 2, not 0


def test_undeclared_detector_cycle_is_found_by_the_graph():
    """A boundary-free odd cycle on detectors outside model.detectors
    must not leave a false exact distance of 4."""
    mechs = [
        ErrorMechanism(0.1, frozenset({0}), frozenset({0})),
        ErrorMechanism(0.1, frozenset({0, 1}), frozenset()),
        ErrorMechanism(0.1, frozenset({1, 2}), frozenset()),
        ErrorMechanism(0.1, frozenset({2}), frozenset()),
        ErrorMechanism(0.1, frozenset({10, 11}), frozenset()),
        ErrorMechanism(0.1, frozenset({10, 11}), frozenset({0})),
    ]
    model = ErrorModel(detectors={0}, observables={0}, error_mechanisms=mechs)
    r = check_distance(model)
    assert "graphlike distance of this DEM is 2" in r.message
    refuted = assert_failed(check_distance(model, 3))
    assert refuted.severity == "error"
    assert "D10 D11" in refuted.counter_example


def test_undeclared_observable_counts_alike_in_every_search():
    """Neutral mechanisms that push the search to its fallback must not
    change the verdict: every search counts observables like the witness
    re-validation does."""
    base = [
        ErrorMechanism(0.1, frozenset({0, 1, 2}), frozenset({1})),
        ErrorMechanism(0.1, frozenset({0, 1, 2}), frozenset()),
        ErrorMechanism(0.1, frozenset({5}), frozenset({0})),
        ErrorMechanism(0.1, frozenset({5, 6, 7}), frozenset()),
    ]
    neutral = [
        ErrorMechanism(0.1, frozenset({100 + i}), frozenset()) for i in range(90)
    ]
    verdicts = set()
    for mechs in (base, base + neutral):
        model = ErrorModel(
            detectors={d for m in mechs for d in m.detectors},
            observables={0},
            error_mechanisms=mechs,
        )
        r = check_distance(model, 3, max_search_weight=5)
        verdicts.add((r.status, r.passed))
    assert verdicts == {("verdict", False)}


def test_exact_refutation_does_not_wait_for_the_search(monkeypatch):
    """On a graphlike DEM the exact witness refutes; the redundant
    bounded search no longer runs and cannot turn it into a timeout.
    Structural, not timed: the search is replaced by a tripwire."""
    from emlint.checks import distance as checks_module

    def tripwire(*args, **kwargs):
        raise AssertionError("bounded search ran on a graphlike DEM")

    monkeypatch.setattr(checks_module, "_bounded_refutation_search", tripwire)
    model = from_stim_dem(_stim_graphlike("repetition", 41))
    r = assert_failed(
        check_distance(model, 42, max_search_weight=6, time_budget_s=math.inf)
    )
    assert r.status == "verdict" and r.severity == "error"
    assert r.counter_example_data["distance"] == 41


def test_time_budget_is_polled_while_flattening(monkeypatch):
    """The deadline is polled during flattening. Deterministic: a fake
    clock is past the 1 ms budget at the first poll after the start."""
    import sys
    import types

    from emlint.checks import distance as distance_module
    from emlint.checks import graph as checks_module

    ticks = iter([0.0])
    fake_time = types.SimpleNamespace(perf_counter=lambda: next(ticks, 100.0))
    monkeypatch.setattr(checks_module, "time", fake_time)
    pollers: list[str] = []
    original = distance_module._distance_time_check

    def spy() -> None:
        pollers.append(sys._getframe(1).f_code.co_name)
        original()

    monkeypatch.setattr(distance_module, "_distance_time_check", spy)
    model = from_stim_dem(_stim_graphlike("repetition", 41))
    r = check_distance(model, 42, time_budget_s=1e-3)
    assert not r.passed and r.status == "inconclusive"
    assert r.counter_example_data["time_budget_exhausted"] is True
    assert pollers == ["_distance_search_model"]


def test_time_budget_is_polled_in_the_graph_pass():
    """The graph value and the witness reconstruction poll the deadline
    (deterministic: the deadline is set in the past)."""
    from emlint.checks import distance as distance_module
    from emlint.checks import graph as checks_module

    model = from_stim_dem(_stim_graphlike("repetition", 41))
    flat = model.flattened()
    token = checks_module._DISTANCE_DEADLINE.set(-1.0)
    try:
        with pytest.raises(checks_module._DistanceTimeBudget):
            checks_module._observable_distances(model, flat=flat)
        with pytest.raises(checks_module._DistanceTimeBudget):
            distance_module._observable_witness_indices(model, 0, flat)
    finally:
        checks_module._DISTANCE_DEADLINE.reset(token)


def test_report_only_timeout_names_no_target():
    """Without a target the timeout message does not mention one."""
    r = check_distance(_chain(30), time_budget_s=1e-9)
    assert r.status == "inconclusive"
    assert "below the target" not in r.message
    assert "no distance is reported" in r.message


def test_report_ambiguity_must_be_a_boolean():
    """The inert compatibility flag is validated."""
    r = check_distance(_chain(2), 3, report_ambiguity="yes")
    assert r.status == "skipped" and not r.passed
    assert check_distance(_chain(2), 3, report_ambiguity=True).status == "inconclusive"


def test_zero_search_weight_disables_combinatorial_search():
    """max_search_weight=0 is not an invalid search limit."""
    r = check_distance(_chain(2), 3, method="combinatorial", max_search_weight=0)
    assert r.status == "inconclusive" and not r.passed
    assert "invalid search limit" not in r.message
    assert "max_search_weight=0" in r.message


def test_exhaustive_search_respects_the_combination_budget():
    """n <= 80 at weight 5 is 24 million combinations, 12.9 times the
    budget; the search no longer runs exhaustively past it."""
    from emlint.checks.distance import (
        _MITM_COMBINATION_BUDGET,
        _mitm_find_logical_with_budget,
    )

    mechs = [ErrorMechanism(0.1, frozenset({i}), frozenset()) for i in range(80)]
    model = ErrorModel(set(range(80)), {0}, mechs)
    _w, _i, _complete, budget = _mitm_find_logical_with_budget(model, 5, flat=mechs)
    assert budget["search_mode"] != "exhaustive"
    assert budget["combinations_searched"] <= _MITM_COMBINATION_BUDGET


def test_estimate_only_message_does_not_contradict_its_witness():
    """Never "No bounded search completed" next to a reported witness."""
    model = from_stim_dem(
        stim.DetectorErrorModel(
            "error(0.01) D0 D1 D2 L0\nerror(0.01) D0\nerror(0.01) D1\nerror(0.01) D2"
        )
    )
    r = check_distance(model, max_search_weight=4)
    assert not r.passed and r.status == "inconclusive"
    assert "distance is at most 4" in r.message
    assert "No bounded search completed" not in r.message


def test_zero_detector_logical_fails_context_free():
    r = assert_failed(check_distance(_model(_mech(0.1, frozenset(), frozenset({0})))))
    assert r.severity == "error"


def test_repeat_chain_is_refuted_like_its_flattened_model():
    """REPEAT coverage for distance."""
    model = from_stim_dem(
        stim.DetectorErrorModel(
            "error(0.1) D0 L0\nrepeat 3 {\n error(0.1) D0 D1\n shift_detectors 1\n}"
            "\nerror(0.1) D0"
        )
    )
    flat = ErrorModel(
        detectors=set(model.detectors),
        observables=set(model.observables),
        error_mechanisms=list(model.flattened()),
    )
    for m in (model, flat):
        r = assert_failed(check_distance(m, 6))
        assert r.severity == "error"
        assert r.counter_example_data["distance"] == 5


@pytest.mark.parametrize("method", ["combinatorial", "neighborhood"])
def test_report_only_witness_verdict_has_the_declared_severity(method):
    """A report-only witness verdict of
    the combinatorial and neighborhood methods carries error, the CheckSpec
    severity, so the SARIF rule severity does not drift."""
    r = assert_failed(check_distance(_chain(2), method=method))
    assert r.name == "distance"
    assert r.status == "verdict"
    assert r.severity == CHECK_SPECS["distance"].severity == "error"
    assert r.counter_example_data["witness_revalidated"] is True


# ---------------------------------------------------------------------------
# Hypothesis: property-based tests
# ---------------------------------------------------------------------------


@settings(max_examples=40, deadline=None)
@given(n=st.integers(1, 6), target=st.integers(1, 9))
def test_chain_is_refuted_iff_target_above_distance(n, target):
    r = check_distance(_chain(n), target)
    assert not r.passed
    assert (r.status == "verdict") == (target > n + 1)


@settings(max_examples=20, deadline=None)
@given(budget=st.floats(min_value=1e-4, max_value=10.0), n=st.integers(1, 5))
def test_budget_never_turns_a_target_into_a_pass(budget, n):
    r = check_distance(_chain(n), n + 1, time_budget_s=budget)
    assert not r.passed
    assert math.isfinite(budget)


def test_estimate_only_wording_covers_both_directions():
    """Issue #310: on the d=3 decomposed surface code the graph value (2) is
    below the true distance (3), so the wording must not claim only that it
    can exceed it. Message only: the verdict and data keys are unchanged."""
    circuit = stim.Circuit.generated(
        "surface_code:rotated_memory_z",
        distance=3,
        rounds=3,
        after_clifford_depolarization=0.001,
    )
    model = from_stim_dem(circuit.detector_error_model(decompose_errors=True))
    r = check_distance(model)
    assert not r.passed and r.status == "inconclusive"
    assert r.counter_example_data["distance_estimate"] == 2
    assert "above or below the true distance" in r.message
    assert "can exceed the true distance" not in r.message
