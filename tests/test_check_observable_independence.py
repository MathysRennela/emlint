"""Tests for ``check_observable_independence`` and ``check_detector_redundancy``.

The two checks are the split of ``linear_independence``.
"""

from __future__ import annotations

import stim

from hypothesis import given, settings
import pytest
import hypothesis.strategies as st

import emlint
from emlint.frontends import from_stim_dem
from emlint.checks import (
    ALL_CHECKS,
    CHECK_ALIASES,
    DEFAULT_CHECKS,
    check_detector_redundancy,
    check_linear_independence,
    check_observable_independence,
)
from emlint.model import ErrorModel
from helpers import _mech, _model, assert_failed

# A duplicated observable: every mechanism that flips L0 also flips L1.
_DUPLICATED_OBSERVABLE = "error(0.1) D0 L0 L1\nerror(0.1) D0 D1\nerror(0.1) D1 L0 L1\n"

# ---------------------------------------------------------------------------
# Passing cases
# ---------------------------------------------------------------------------


def test_both_halves_are_default_and_registered():
    assert {"observable_independence", "detector_redundancy"} <= set(DEFAULT_CHECKS)
    assert "linear_independence" not in ALL_CHECKS
    alias = CHECK_ALIASES["linear_independence"]
    assert alias.canonical == "observable_independence"
    assert alias.legacy_fn is check_linear_independence


def test_independent_observables_pass():
    model = _model(
        _mech(0.1, frozenset({0}), frozenset({0})),
        _mech(0.1, frozenset({0}), frozenset({1})),
    )
    result = check_observable_independence(model)
    assert result.passed and result.severity == "warning"


def test_detector_redundancy_skips_without_expectation():
    result = check_detector_redundancy(_model(_mech(0.1, frozenset({0}))))
    assert result.status == "skipped" and not result.passed
    assert "expected_redundancy" in result.message


def test_detector_redundancy_matches_declared_expectation():
    model = _model(
        _mech(0.1, frozenset({0, 1})), _mech(0.1, frozenset({0, 1}), frozenset({0}))
    )
    assert check_detector_redundancy(model, expected_redundancy=1).passed


def test_context_routes_expected_redundancy():
    text = "error(0.1) D0 D1 L0\nerror(0.1) D0 D1\n"
    report = emlint.check(text, context={"expected_redundancy": 0})
    result = next(r for r in report.results if r.name == "detector_redundancy")
    assert result.status == "verdict" and not result.passed
    report = emlint.check(text, context={"expected_redundancy": 1})
    result = next(r for r in report.results if r.name == "detector_redundancy")
    assert result.passed


def test_alias_runs_observable_independence_with_a_note():
    report = emlint.check(
        _DUPLICATED_OBSERVABLE,
        checks={"linear_independence": check_linear_independence},
    )
    (result,) = report.results
    assert result.name == "observable_independence"
    assert "deprecated alias 'linear_independence'" in result.message
    assert not result.passed


# ---------------------------------------------------------------------------
# Failing cases
# ---------------------------------------------------------------------------


def test_duplicated_observable_fails():
    report = emlint.check(_DUPLICATED_OBSERVABLE)
    result = next(r for r in report.results if r.name == "observable_independence")
    r = assert_failed(result)
    assert r.name == "observable_independence"
    assert r.severity == "warning"
    assert "L1 = L0" in r.counter_example
    assert r.counter_example_data["observable_rank"] == 1


def test_no_declared_profile_escalation_remains():
    """Both halves are heuristics and
    always report warning; the old escalation argument is rejected loudly and
    a third positional argument cannot silently land on another flag."""
    model = _model(_mech(0.1, frozenset({0}), frozenset({0, 1})))
    r = assert_failed(check_observable_independence(model))
    assert r.name == "observable_independence"
    assert r.severity == "warning"
    assert "L1 = L0" in r.counter_example
    with pytest.raises(TypeError):
        check_observable_independence(model, declared_profile=True)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        check_observable_independence(model, 10, True)  # type: ignore[misc]
    redundant = _model(
        _mech(0.1, frozenset({0, 1}), frozenset({0})), _mech(0.1, frozenset({0, 1}))
    )
    d = assert_failed(check_detector_redundancy(redundant, expected_redundancy=0))
    assert d.severity == "warning"
    with pytest.raises(TypeError):
        check_detector_redundancy(redundant, 0, declared_profile=True)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        check_detector_redundancy(redundant, 0, True)  # type: ignore[misc]


def test_allow_dependent_observables_skips():
    model = _model(_mech(0.1, frozenset({0}), frozenset({0, 1})))
    result = check_observable_independence(model, allow_dependent_observables=True)
    assert result.status == "skipped"


def test_detector_redundancy_mismatch_fails():
    model = _model(
        _mech(0.1, frozenset({0, 1}), frozenset({0})), _mech(0.1, frozenset({0, 1}))
    )
    r = assert_failed(check_detector_redundancy(model, expected_redundancy=0))
    assert r.name == "detector_redundancy"
    assert r.severity == "warning"
    assert "surplus 1" in r.counter_example
    assert r.counter_example_data["direction"] == "surplus"


def test_detector_redundancy_skips_when_observables_dependent():
    model = _model(_mech(0.1, frozenset({0}), frozenset({0, 1})))
    result = check_detector_redundancy(model, expected_redundancy=0)
    assert result.status == "skipped"
    assert result.counter_example_data["reason"] == "dependent_observables"


def test_no_mechanisms_two_observables_is_skipped():
    # A DEM with no declared
    # mechanisms is vacuous and is skipped, not failed, at any observable count.
    model = ErrorModel(set(), {0, 1}, [])
    r = check_observable_independence(model)
    assert r.status == "skipped" and not r.passed and r.severity == "warning"


def test_zero_probability_mechanism_gives_no_observable_support():
    """A p = 0 mechanism never fires, so it must not mask an observable
    without support on direct or --only calls (as Stim drops it)."""
    model = _model(
        _mech(0.1, frozenset({0}), frozenset({0})),
        _mech(0.0, frozenset({1}), frozenset({1})),
    )
    r = assert_failed(check_observable_independence(model))
    assert r.name == "observable_independence"
    assert r.severity == "warning"
    assert "L1 has no mechanism support" in r.counter_example


def test_zero_probability_mechanism_is_left_out_of_detector_rows():
    """D1 is touched only by a p = 0 mechanism: its syndrome bit never fires,
    so it is redundant (|D| = 2, rank 1)."""
    model = _model(
        _mech(0.1, frozenset({0}), frozenset({0})),
        _mech(0.0, frozenset({1}), frozenset()),
    )
    assert check_detector_redundancy(model, expected_redundancy=1).passed
    r = assert_failed(check_detector_redundancy(model, expected_redundancy=0))
    assert r.severity == "warning"
    assert "redundancy |D| - rank = 1" in r.counter_example


def test_repeat_block_matches_its_flattened_verdict():
    """REPEAT coverage; dependence can arise only across iterations."""
    import stim

    from emlint.frontends import from_stim_dem

    # One body, two iterations: L0 and L1 both flip with every instance.
    model = from_stim_dem(
        stim.DetectorErrorModel(
            "repeat 2 {\n error(0.1) D0 L0 L1\n shift_detectors 1\n}"
        )
    )
    r = assert_failed(check_observable_independence(model))
    assert r.severity == "warning"
    assert "L1 = L0" in r.counter_example
    flat = ErrorModel(
        detectors=set(model.detectors),
        observables=set(model.observables),
        error_mechanisms=list(model.flattened()),
    )
    assert not check_observable_independence(flat).passed


# ---------------------------------------------------------------------------
# Hypothesis: property-based tests
# ---------------------------------------------------------------------------


@given(
    mechs=st.lists(
        st.tuples(
            st.frozensets(st.integers(0, 5), max_size=3),
            st.frozensets(st.integers(0, 3), max_size=3),
        ),
        min_size=1,
        max_size=8,
    )
)
def test_split_agrees_with_the_legacy_check(mechs):
    model = _model(*[_mech(0.1, d, o) for d, o in mechs])
    legacy = check_linear_independence(model, expected_redundancy=0)
    obs = check_observable_independence(model)
    det = check_detector_redundancy(model, expected_redundancy=0)
    if obs.status == "verdict" and not obs.passed:
        # Legacy reports the observable failure first.
        assert legacy.status == "verdict" and not legacy.passed
        assert det.status == "skipped"
    elif obs.passed:
        assert legacy.passed == det.passed


@settings(deadline=None)
@given(n=st.integers(1, 4))
def test_one_private_mechanism_per_observable_always_passes(n):
    """Invariant direction: a mechanism flipping only L_i, for each i, makes
    the observable rows independent."""
    model = _model(*[_mech(0.1, frozenset({i}), frozenset({i})) for i in range(n)])
    assert check_observable_independence(model).passed


@settings(deadline=None)
@given(n=st.integers(2, 4))
def test_observables_always_flipped_together_always_fail(n):
    """Invariant direction: identical observable rows are dependent."""
    obs = frozenset(range(n))
    model = _model(_mech(0.1, frozenset({0}), obs), _mech(0.1, frozenset({1}), obs))
    r = assert_failed(check_observable_independence(model))
    assert r.severity == "warning"
    assert "L1 = L0" in r.counter_example


def test_vacuous_dem_with_several_observables_is_skipped():
    # Two observables and no mechanisms used to fail (rank 0 < 2).
    model = from_stim_dem(
        stim.DetectorErrorModel(
            "detector D0\nlogical_observable L0\nlogical_observable L1"
        )
    )
    r = check_observable_independence(model)
    assert r.status == "skipped" and not r.passed


def test_zero_probability_mechanisms_still_fail_with_two_observables():
    # A declared p = 0 mechanism is not vacuous: it must not mask the
    # unsupported observables.
    model = from_stim_dem(
        stim.DetectorErrorModel("error(0) D0 L0\ndetector D0\nlogical_observable L1")
    )
    r = check_observable_independence(model)
    assert r.status == "verdict" and not r.passed


def test_vacuous_huge_repeat_block_skips_without_flattening():
    # Regression (L3-06): _has_error_mechanisms must run before model.flattened().
    from emlint.model import ErrorModel, RepeatBlock

    model = ErrorModel(
        error_mechanisms=[
            RepeatBlock(body=(), count=10**12, detector_offset_per_iteration=0)
        ],
        detectors={0},
        observables={0, 1},
    )
    r = check_observable_independence(model)
    assert r.status == "skipped" and not r.passed
