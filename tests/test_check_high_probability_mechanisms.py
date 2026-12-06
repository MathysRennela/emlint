"""Tests for check_high_probability_mechanisms (findings high, coin_flip, load)."""

from __future__ import annotations

from hypothesis import given, settings
import hypothesis.strategies as st
import pytest

import stim

import emlint
from emlint.checks import (
    CHECK_ALIASES,
    CHECK_SPECS,
    check_aggregate_noise_load,
    check_gauge_detectors,
    check_high_probability_mechanisms,
)
from emlint.frontends import from_stim_dem
from emlint.model import ErrorMechanism, ErrorModel
from helpers import _mech, _model, assert_failed


def _dem(text: str) -> ErrorModel:
    return from_stim_dem(stim.DetectorErrorModel(text))


def _hub(n: int = 30, p: float = 0.03) -> ErrorModel:
    lines = [f"error({p}) D0 D{i}" for i in range(1, n + 1)]
    lines += [f"error(0.01) D{i} L0" for i in range(1, n + 1)]
    return _dem("\n".join(lines))


def _overloaded_plus(bad: float) -> ErrorModel:
    """Detector D1 overloaded (30 x p = 0.03, folded load 0.42) plus one
    mechanism with an out-of-range probability on D0."""
    mechs = [ErrorMechanism(0.03, frozenset({1}), frozenset()) for _ in range(30)]
    mechs.append(ErrorMechanism(bad, frozenset({0}), frozenset()))
    return ErrorModel(detectors={0, 1}, observables=set(), error_mechanisms=mechs)


def _assert_pass(result) -> None:
    assert result.passed
    assert result.name == "high_probability_mechanisms"
    assert result.severity == "warning"
    assert result.counter_example is None


# ---------------------------------------------------------------------------
# Passing cases
# ---------------------------------------------------------------------------


def test_empty_model_passes():
    model = ErrorModel(detectors=set(), observables=set(), error_mechanisms=[])
    _assert_pass(check_high_probability_mechanisms(model))


def test_low_probability_passes():
    _assert_pass(check_high_probability_mechanisms(_model(_mech(0.1))))


def test_at_threshold_passes():
    _assert_pass(check_high_probability_mechanisms(_model(_mech(0.3))))


@pytest.mark.parametrize("p", [0.01, 0.1, 0.29, 0.3])
def test_valid_never_fail(p):
    _assert_pass(check_high_probability_mechanisms(_model(_mech(p))))


def test_allow_erasure_passes_high_probability_mechanism():
    # With the flag set the effective threshold becomes 1.0, so a heralded
    # erasure-class mechanism (p in (0, 1]) no longer trips the check.
    result = check_high_probability_mechanisms(_model(_mech(0.99)), allow_erasure=True)
    _assert_pass(result)
    assert "≤ 1.0" in result.message


def test_coin_flip_finding_ignores_observable_flip():
    model = _model(_mech(0.5, frozenset({0}), frozenset({0})))
    _assert_pass(check_high_probability_mechanisms(model, allow_erasure=True))


def test_load_finding_needs_a_declared_max_load() -> None:
    _assert_pass(check_high_probability_mechanisms(_hub()))


def test_findings_list_load_only_under_a_declared_max_load() -> None:
    """Without max_load the load finding does not run and is not listed."""
    r = assert_failed(check_high_probability_mechanisms(_model(_mech(0.4))))
    assert r.counter_example_data["findings"] == ["high", "coin_flip"]
    r = assert_failed(
        check_high_probability_mechanisms(_model(_mech(0.4)), max_load=0.9)
    )
    assert r.counter_example_data["findings"] == ["high", "coin_flip", "load"]


def test_gauge_detectors_alias_runs_the_coin_flip_finding_only():
    assert CHECK_ALIASES["gauge_detectors"].canonical == "high_probability_mechanisms"
    assert "gauge_detectors" not in emlint.ALL_CHECKS
    # p = 0.4: a high finding, not a coin flip; the alias sees no defect.
    report = emlint.check(
        "error(0.4) D0\nerror(0.1) D0 L0",
        checks={"gauge_detectors": check_gauge_detectors},
    )
    (res,) = report.results
    assert res.name == "high_probability_mechanisms"
    assert res.passed
    assert "deprecated alias 'gauge_detectors' selected" in res.message
    report = emlint.check(
        "error(0.5) D0\nerror(0.1) D0 L0",
        checks={"gauge_detectors": check_gauge_detectors},
    )
    (res,) = report.results
    old = check_gauge_detectors(_dem("error(0.5) D0\nerror(0.1) D0 L0"))
    assert (res.passed, res.severity) == (old.passed, old.severity)


def test_ignoring_gauge_alias_keeps_high_and_leaves_load_off() -> None:
    """Ignoring a sibling alias never turns the opt-in load finding on."""
    report = emlint.check(
        "\n".join(["error(0.03) D0"] * 30) + "\nerror(0.01) D0 L0",
        disabled_checks=["gauge_detectors"],
    )
    result = next(r for r in report.results if r.name == "high_probability_mechanisms")
    assert result.passed
    assert "the high class only" in result.message
    report = emlint.check(
        "error(0.6) D0\ndetector D0", disabled_checks=["gauge_detectors"]
    )
    result = next(r for r in report.results if r.name == "high_probability_mechanisms")
    r = assert_failed(result)
    assert r.counter_example_data["findings"] == ["high"]
    assert "overloaded" not in r.counter_example_data


def test_coin_flip_on_a_large_repeat_stays_template_local(monkeypatch) -> None:
    """high and coin_flip evaluate repeat templates, O(1) in the count;
    only a declared max_load flattens the model."""
    model = _dem("repeat 200000 {\n error(0.01) D0 D1\n shift_detectors 1\n}")

    def no_flatten(self):
        raise AssertionError("flattened() called on a default run")

    monkeypatch.setattr(ErrorModel, "flattened", no_flatten)
    monkeypatch.setattr(ErrorModel, "iter_flattened", no_flatten)
    _assert_pass(check_high_probability_mechanisms(model))
    with pytest.raises(AssertionError, match="flattened"):
        check_high_probability_mechanisms(model, max_load=0.3)


# ---------------------------------------------------------------------------
# Failing cases
# ---------------------------------------------------------------------------


def test_above_threshold_fails():
    result = assert_failed(check_high_probability_mechanisms(_model(_mech(0.4))))
    assert result.name == "high_probability_mechanisms"
    assert result.severity == "warning"
    assert "error(0.4)" in result.counter_example


def test_counter_example_names_mechanism():
    m = _mech(0.4, detectors=frozenset({2}))
    result = assert_failed(check_high_probability_mechanisms(_model(m)))
    assert result.severity == "warning"
    assert "0.4" in result.counter_example
    assert "D2" in result.counter_example


def test_custom_threshold():
    result = assert_failed(
        check_high_probability_mechanisms(_model(_mech(0.25)), threshold=0.2)
    )
    assert result.severity == "warning"
    assert "error(0.25)" in result.counter_example


def test_allow_erasure_false_still_flags_high_probability_mechanism():
    result = assert_failed(
        check_high_probability_mechanisms(_model(_mech(0.99)), allow_erasure=False)
    )
    assert result.severity == "warning"
    assert "error(0.99)" in result.counter_example


def test_allow_erasure_must_be_boolean():
    result = check_high_probability_mechanisms(_model(_mech(0.1)), allow_erasure="yes")
    assert result.status == "skipped" and not result.passed
    assert "allow_erasure must be a boolean" in result.message


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -0.1, True, "0.3", None])
def test_invalid_threshold_is_skipped(bad) -> None:
    """A non-numeric or non-finite threshold never passes silently."""
    r = check_high_probability_mechanisms(_model(_mech(0.9)), threshold=bad)
    assert r.status == "skipped" and not r.passed
    assert "invalid threshold" in (r.counter_example or "")


def test_invalid_tol_is_skipped():
    r = check_high_probability_mechanisms(_model(_mech(0.1, frozenset({0}))), tol=-1)
    assert r.status == "skipped" and not r.passed


@pytest.mark.parametrize("bad", [-0.1, 1.5, float("nan"), True, "0.3"])
def test_invalid_max_load_is_skipped(bad) -> None:
    r = check_high_probability_mechanisms(_hub(), max_load=bad)
    assert r.status == "skipped" and not r.passed


def test_coin_flip_finding_flags_half_probability_without_observable():
    # The former gauge_detectors, visible even when the high
    # finding is switched off by allow_erasure.
    model = _model(_mech(0.5, frozenset({0})))
    r = assert_failed(check_high_probability_mechanisms(model, allow_erasure=True))
    assert r.severity == "warning"
    assert r.counter_example_data["coin_flip_mechanisms"] == ["error(0.5) D0"]
    assert "p ≈ 0.5, no observable" in r.counter_example


def test_coin_flip_inside_a_repeat_reports_instances() -> None:
    """A coin flip in a repeat is one location with its instance count."""
    model = _dem("repeat 1000 {\n error(0.5) D0\n shift_detectors 1\n}")
    r = assert_failed(check_high_probability_mechanisms(model, allow_erasure=True))
    assert r.severity == "warning"
    assert r.counter_example_data["coin_flip_mechanisms"] == ["error(0.5) D0"]
    assert r.counter_example_data["coin_flip_instance_count"] == 1000
    assert "Found 1000 mechanism instance(s)" in r.message


def test_ignored_alias_keeps_the_high_finding():
    report = emlint.check(
        "error(0.5) D0\nerror(0.1) D0 L0", disabled_checks=["gauge_detectors"]
    )
    res = next(r for r in report.results if r.name == "high_probability_mechanisms")
    r = assert_failed(res)
    assert r.severity == "warning"
    assert "error(0.5) D0" in r.counter_example
    assert "coin_flip_mechanisms" not in r.counter_example_data
    assert "deprecated alias 'gauge_detectors' ignored" in res.message


def test_load_finding_names_the_overloaded_detector() -> None:
    r = assert_failed(check_high_probability_mechanisms(_hub(), max_load=0.3))
    assert r.severity == "warning"
    assert "D0" in r.message and "D0" in r.counter_example
    assert r.counter_example_data["overloaded"][0][0] == 0
    assert r.counter_example_data["max_load"] == 0.3


def test_load_finding_sums_across_repeat_iterations() -> None:
    """The load is cross-scope, so the check is too."""
    model = _dem("repeat 2 {\n error(0.25) D0 D1\n shift_detectors 1\n}")
    r = assert_failed(check_high_probability_mechanisms(model, max_load=0.3))
    assert r.severity == "warning"
    assert "D1" in r.counter_example
    assert CHECK_SPECS["high_probability_mechanisms"].scope == "cross_scope"


@pytest.mark.parametrize("bad", [-0.1, float("nan")])
def test_undefined_load_is_inconclusive_not_a_pass(bad) -> None:
    """An out-of-range probability makes the declared load undefined;
    the result must not pass over the overloaded detector."""
    r = check_high_probability_mechanisms(_overloaded_plus(bad), max_load=0.3)
    assert not r.passed
    assert r.status == "inconclusive"
    assert r.severity == "warning"
    assert "invalid probability" in (r.counter_example or "")


def test_undefined_load_is_disclosed_next_to_another_finding() -> None:
    """p > 1 fails the high finding; the failure says load was not run."""
    r = assert_failed(
        check_high_probability_mechanisms(_overloaded_plus(1.5), max_load=0.3)
    )
    assert r.status == "verdict"
    assert "error(1.5) D0" in r.counter_example
    assert r.counter_example_data["load_unevaluated"] == "error(1.5) D0"
    assert "load was not evaluated" in r.message


def test_aggregate_noise_load_alias_runs_the_load_finding_at_half() -> None:
    alias = CHECK_ALIASES["aggregate_noise_load"]
    assert (alias.canonical, alias.subset) == ("high_probability_mechanisms", "load")
    assert "aggregate_noise_load" not in emlint.checks.ALL_CHECKS
    report = emlint.check(
        "error(0.6) D0\ndetector D0",
        checks={"aggregate_noise_load": check_aggregate_noise_load},
    )
    (result,) = report.results
    r = assert_failed(result)
    assert r.name == "high_probability_mechanisms"
    assert r.severity == "warning"
    assert "D0" in r.counter_example
    assert "aggregate noise load of 0.5" in result.message
    assert "deprecated alias 'aggregate_noise_load'" in result.message


def test_canonical_plus_load_alias_runs_every_finding() -> None:
    """--only high_probability_mechanisms,aggregate_noise_load runs load."""
    fn = emlint.ALL_CHECKS["high_probability_mechanisms"]
    report = emlint.check(
        "error(0.6) D0\ndetector D0",
        checks={"high_probability_mechanisms": fn, "aggregate_noise_load": fn},
    )
    (result,) = report.results
    r = assert_failed(result)
    assert r.counter_example_data["findings"] == ["high", "coin_flip", "load"]
    assert "the coin_flip, high, load classes" in result.message


def test_load_at_half_adds_a_verdict_outside_the_proven_hypotheses() -> None:
    """The subsumption needs allow_erasure=False and threshold <= 0.5."""
    model = _dem("error(0.6) D0 L0")
    assert check_high_probability_mechanisms(model, allow_erasure=True).passed
    assert not check_high_probability_mechanisms(
        model, allow_erasure=True, max_load=0.5
    ).passed
    assert check_high_probability_mechanisms(model, threshold=0.7).passed
    assert not check_high_probability_mechanisms(
        model, threshold=0.7, max_load=0.5
    ).passed


# ---------------------------------------------------------------------------
# Hypothesis: property-based tests
# ---------------------------------------------------------------------------


@given(
    dets=st.frozensets(st.integers(0, 10), min_size=1),
    obs=st.frozensets(st.integers(0, 3)),
)
def test_coin_flip_finding_iff_no_observable(dets, obs):
    model = _model(_mech(0.5, dets, obs))
    r = check_high_probability_mechanisms(model, allow_erasure=True)
    assert r.passed == bool(obs)


@given(
    p=st.floats(min_value=1e-4, max_value=0.3),
    dets=st.frozensets(st.integers(0, 10), min_size=1),
)
def test_at_or_below_default_threshold_always_passes(p: float, dets: frozenset[int]):
    result = check_high_probability_mechanisms(_model(_mech(p, dets)))
    assert result.passed
    assert result.counter_example is None


@given(
    p=st.floats(min_value=0.3001, max_value=0.5),
    dets=st.frozensets(st.integers(0, 10), min_size=1),
)
def test_above_default_threshold_always_fails(p: float, dets: frozenset[int]):
    result = assert_failed(check_high_probability_mechanisms(_model(_mech(p, dets))))
    assert result.severity == "warning"
    assert f"D{min(dets)}" in result.counter_example


@given(probs=st.lists(st.floats(min_value=0.0, max_value=1.0), min_size=1, max_size=8))
def test_load_at_half_never_adds_a_verdict(probs) -> None:
    """PROVEN subsumption (finite p in [0, 1], fold from 0, allow_erasure=False,
    threshold <= 0.5): at max_load = 0.5 the load finding fails only where the
    high finding fails."""
    model = _model(*[_mech(p, frozenset({0})) for p in probs])
    plain = check_high_probability_mechanisms(model)
    with_load = check_high_probability_mechanisms(model, max_load=0.5)
    assert plain.passed == with_load.passed


@settings(deadline=None)
@given(
    count=st.integers(1, 50),
    p=st.floats(min_value=1e-4, max_value=0.99),
)
def test_repeat_templates_agree_with_the_flattened_model(count: int, p: float):
    """high and coin_flip on repeat templates give the flattened verdict."""
    text = f"repeat {count} {{\n error({p!r}) D0\n shift_detectors 1\n}}"
    model = _dem(text)
    flat = ErrorModel(
        detectors=set(model.detectors),
        observables=set(model.observables),
        error_mechanisms=list(model.flattened()),
    )
    assert (
        check_high_probability_mechanisms(model).passed
        == check_high_probability_mechanisms(flat).passed
    )


def test_repeat_coin_flip_and_cross_scope_load():
    """coin_flip is template-local while load accumulates across repeat boundary."""
    coin_flip_dem = _dem("repeat 4 {\n error(0.5) D0\n shift_detectors 1\n}")
    coin_flip_res = assert_failed(check_high_probability_mechanisms(coin_flip_dem))
    assert "D0" in coin_flip_res.counter_example

    boundary_load_dem = _dem("repeat 3 {\n error(0.15) D0 D1\n shift_detectors 1\n}")
    load_res = assert_failed(
        check_high_probability_mechanisms(boundary_load_dem, max_load=0.25)
    )
    assert "D1" in load_res.counter_example
    assert "D2" in load_res.counter_example


@pytest.mark.parametrize("bad", [-0.1, float("nan")])
def test_negative_or_nan_probability_without_max_load_is_inconclusive(bad) -> None:
    """Issue #310: ``nan > 0.3`` and ``-0.1 > 0.3`` are False, so without
    ``max_load`` the check used to claim every probability was <= 0.3."""
    model = ErrorModel(
        detectors={0, 1},
        observables={0},
        error_mechanisms=[
            ErrorMechanism(bad, frozenset({0}), frozenset()),
            ErrorMechanism(0.01, frozenset({0, 1}), frozenset({0})),
        ],
    )
    r = check_high_probability_mechanisms(model)
    assert not r.passed
    assert r.status == "inconclusive"
    assert r.severity == "warning"
    assert f"error({bad}) D0" in r.message
    assert r.counter_example_data["mechanisms"] == [f"error({bad}) D0"]


def test_negative_probability_is_disclosed_next_to_a_high_finding() -> None:
    model = ErrorModel(
        detectors={0, 1},
        observables=set(),
        error_mechanisms=[
            ErrorMechanism(-0.1, frozenset({0}), frozenset()),
            ErrorMechanism(0.4, frozenset({1}), frozenset()),
        ],
    )
    r = assert_failed(check_high_probability_mechanisms(model))
    assert r.status == "verdict"
    assert r.counter_example_data["invalid_probability_mechanisms"] == [
        "error(-0.1) D0"
    ]
    assert "error(-0.1) D0" in r.message


def test_full_battery_cascade_still_replaces_the_result() -> None:
    """In a full battery probability_bounds fails at error and the cascade
    replaces this check's result, unchanged by the direct-call fix."""
    from emlint.testing import _check_error_model

    model = ErrorModel(
        detectors={0},
        observables={0},
        error_mechanisms=[
            ErrorMechanism(-0.1, frozenset({0}), frozenset()),
            ErrorMechanism(0.01, frozenset({0}), frozenset({0})),
        ],
    )
    report = _check_error_model(
        model,
        checks=None,
        context=None,
        profile=None,
        allow_severity_downgrade=False,
    )
    by_name = {r.name: r for r in report.results}
    r = by_name["high_probability_mechanisms"]
    assert r.status == "inconclusive"
    assert "substrate check(s) failed" in r.message
