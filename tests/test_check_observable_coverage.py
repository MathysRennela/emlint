"""Tests for check_observable_coverage.

check_observable_coverage flags every declared logical observable that is never
flipped by any error mechanism.  An uncovered observable is invisible to the
decoder, which always predicts the trivial (no-flip) correction for it and
therefore silently masks any real logical error on that observable.

Property: ∀ℓ ∈ O, ∃m ∈ mechanisms, ℓ ∈ obs(m)
          equivalently: O ⊆ ⋃_{m} obs(m)
"""

from __future__ import annotations

from hypothesis import given
import hypothesis.strategies as st

from emlint.checks import check_observable_coverage
from emlint.checks._common import _MAX_SHOWN
from emlint.model import ErrorModel, RepeatBlock
from helpers import _mech, _model, assert_failed

# ---------------------------------------------------------------------------
# Passing cases
# ---------------------------------------------------------------------------


def test_vacuous_model_is_skipped():
    # A noiseless compile keeps its observables declared but has no mechanisms.
    # Failing every observable would turn a correct control artifact into an
    # error-grade report; the report layer already discloses the model as vacuous.
    model = ErrorModel(detectors={0}, observables={0}, error_mechanisms=[])
    result = check_observable_coverage(model)
    assert not result.passed
    assert result.status == "skipped"
    assert result.severity == "warning"
    assert result.counter_example is not None
    assert "no error mechanisms" in result.message


def test_repeat_block_without_mechanisms_is_skipped():
    block = RepeatBlock((), count=5, detector_offset_per_iteration=1)
    model = ErrorModel(detectors={0}, observables={0}, error_mechanisms=[block])
    result = check_observable_coverage(model)
    assert result.status == "skipped"


def test_single_observable_covered_passes():
    m = _mech(0.1, observables=frozenset({0}))
    result = check_observable_coverage(_model(m))
    assert result.passed


def test_multiple_observables_all_covered_passes():
    m0 = _mech(0.1, observables=frozenset({0}))
    m1 = _mech(0.1, observables=frozenset({1}))
    result = check_observable_coverage(_model(m0, m1))
    assert result.passed


def test_observable_covered_by_multiple_mechanisms_passes():
    """L0 appearing in two mechanisms still counts as covered."""
    m0 = _mech(0.1, observables=frozenset({0}))
    m1 = _mech(0.2, observables=frozenset({0}))
    result = check_observable_coverage(_model(m0, m1))
    assert result.passed


def test_mechanism_with_no_observables_does_not_satisfy_coverage():
    """A mechanism that flips no observable must not count as covering anything."""
    model = ErrorModel(
        detectors=set(),
        observables={0},
        error_mechanisms=[_mech(0.1, detectors=frozenset({99}))],
    )
    result = check_observable_coverage(model)
    assert not result.passed


def test_passing_result_has_no_counter_example():
    m = _mech(0.1, observables=frozenset({0}))
    result = check_observable_coverage(_model(m))
    assert result.counter_example is None


# ---------------------------------------------------------------------------
# Failing cases
# ---------------------------------------------------------------------------


def test_single_uncovered_observable_fails():
    model = ErrorModel(
        detectors=set(),
        observables={0},
        error_mechanisms=[_mech(0.1, detectors=frozenset({99}))],
    )
    result = check_observable_coverage(model)
    assert not result.passed
    assert result.severity == "error"


def test_multiple_uncovered_observables_fail():
    model = ErrorModel(
        detectors=set(),
        observables={0, 1, 2},
        error_mechanisms=[_mech(0.1, detectors=frozenset({99}))],
    )
    result = check_observable_coverage(model)
    assert not result.passed


def test_result_name_on_failure():
    model = ErrorModel(
        detectors=set(),
        observables={0},
        error_mechanisms=[_mech(0.1, detectors=frozenset({99}))],
    )
    result = check_observable_coverage(model)
    assert result.name == "observable_coverage"


def test_counter_example_not_none_on_failure():
    model = ErrorModel(
        detectors=set(),
        observables={0},
        error_mechanisms=[_mech(0.1, detectors=frozenset({99}))],
    )
    assert_failed(check_observable_coverage(model))


def test_only_uncovered_observables_reported():
    """L0 is covered; L1 is not — only L1 must appear in the counter-example."""
    m = _mech(0.1, observables=frozenset({0}))
    model = ErrorModel(
        detectors=set(),
        observables={0, 1},
        error_mechanisms=[m],
    )
    result = assert_failed(check_observable_coverage(model))
    assert not result.passed
    assert "L1" in result.counter_example
    assert "L0" not in result.counter_example


# ---------------------------------------------------------------------------
# Truncation
# ---------------------------------------------------------------------------


def test_truncation_message_when_many_uncovered_observables():
    """More than _MAX_SHOWN uncovered observables should mention the overflow count."""
    n = _MAX_SHOWN + 3
    model = ErrorModel(
        detectors=set(),
        observables=set(range(n)),
        error_mechanisms=[_mech(0.1, detectors=frozenset({99}))],
    )
    result = assert_failed(check_observable_coverage(model))
    assert not result.passed
    assert "more" in result.counter_example


def test_truncation_boundary_exactly_max_shown_has_no_overflow():
    """Exactly _MAX_SHOWN uncovered observables must render all, no overflow.

    Guards the off-by-one at the truncation boundary (mutants: `>` → `>=`,
    `-` → `+` in the overflow count).
    """
    n = _MAX_SHOWN
    model = ErrorModel(
        detectors=set(),
        observables=set(range(n)),
        error_mechanisms=[_mech(0.1, detectors=frozenset({99}))],
    )
    result = assert_failed(check_observable_coverage(model))
    assert not result.passed
    assert "more" not in result.counter_example
    assert f"L{n - 1}" in result.counter_example


def test_passing_message_states_the_invariant():
    """The passing message must state the verified invariant (mutant:
    passing-path `message=None` — a silent pass)."""
    m = _mech(0.1, observables=frozenset({0}))
    result = check_observable_coverage(_model(m))
    assert result.passed
    assert result.message
    assert "observable" in result.message.lower()


# ---------------------------------------------------------------------------
# Counter-example format
# ---------------------------------------------------------------------------


def test_counter_example_uses_L_prefix():
    """Uncovered observables must be reported as 'L{n}', not bare integers."""
    model = ErrorModel(
        detectors=set(),
        observables={5},
        error_mechanisms=[_mech(0.1, detectors=frozenset({99}))],
    )
    result = assert_failed(check_observable_coverage(model))
    assert "L5" in result.counter_example


def test_message_contains_violation_count():
    """The failure message must state how many observables are uncovered."""
    model = ErrorModel(
        detectors=set(),
        observables={0, 1, 2},
        error_mechanisms=[_mech(0.1, detectors=frozenset({99}))],
    )
    result = check_observable_coverage(model)
    assert not result.passed
    assert "3 logical observable(s) are never flipped" in result.message


# ---------------------------------------------------------------------------
# Hypothesis: property-based tests
# ---------------------------------------------------------------------------


@given(
    obs=st.frozensets(st.integers(0, 10), min_size=1),
    p=st.floats(min_value=1e-4, max_value=0.5),
)
def test_mechanism_always_covers_its_own_observables(obs, p):
    """The observables of any mechanism are trivially covered by that mechanism."""
    m = _mech(p, observables=obs)
    assert check_observable_coverage(_model(m)).passed


@given(
    o=st.integers(0, 20),
    p=st.floats(min_value=1e-4, max_value=0.5),
)
def test_declared_observable_not_in_any_mechanism_always_fails(o, p):
    """An observable declared in the model but absent from every mechanism must fail."""
    model = ErrorModel(
        detectors=set(),
        observables={o},
        error_mechanisms=[_mech(p, observables=frozenset())],
    )
    assert not check_observable_coverage(model).passed


# ---------------------------------------------------------------------------
# counter_example_data
# ---------------------------------------------------------------------------


def test_passing_result_has_no_counter_example_data():
    m = _mech(0.1, observables=frozenset({0}))
    result = check_observable_coverage(_model(m))
    assert result.counter_example_data is None


def test_failing_result_has_counter_example_data():
    model = ErrorModel(
        detectors=set(),
        observables={0},
        error_mechanisms=[_mech(0.1, detectors=frozenset({99}))],
    )
    assert_failed(check_observable_coverage(model))


def test_counter_example_data_contains_observables_key():
    model = ErrorModel(
        detectors=set(),
        observables={0},
        error_mechanisms=[_mech(0.1, detectors=frozenset({99}))],
    )
    result = assert_failed(check_observable_coverage(model))
    assert "observables" in result.counter_example_data


def test_counter_example_data_observables_is_list_of_ints():
    model = ErrorModel(
        detectors=set(),
        observables={1, 3},
        error_mechanisms=[_mech(0.1, detectors=frozenset({99}))],
    )
    result = assert_failed(check_observable_coverage(model))
    data = result.counter_example_data
    assert isinstance(data["observables"], list)
    assert all(isinstance(o, int) for o in data["observables"])


def test_counter_example_data_contains_all_uncovered_observables():
    model = ErrorModel(
        detectors=set(),
        observables={1, 3},
        error_mechanisms=[_mech(0.1, detectors=frozenset({99}))],
    )
    result = assert_failed(check_observable_coverage(model))
    assert set(result.counter_example_data["observables"]) == {1, 3}


def test_counter_example_data_excludes_covered_observables():
    m = _mech(0.1, observables=frozenset({0}))
    model = ErrorModel(detectors=set(), observables={0, 1}, error_mechanisms=[m])
    result = assert_failed(check_observable_coverage(model))
    assert result.counter_example_data["observables"] == [1]


def test_repeat_block_observables_are_covered_across_iterations():
    """An observable flipped inside a REPEAT body counts as covered — the
    check must see through the repeat structure, not just top-level
    mechanisms (regression test for repeat-blind coverage)."""
    from emlint.model import RepeatBlock

    body = (_mech(0.1, detectors=frozenset({0}), observables=frozenset({0})),)
    block = RepeatBlock(
        body=body, count=3, detector_offset_per_iteration=1, absolute_start_offset=0
    )
    model = ErrorModel(detectors={0, 1, 2}, observables={0}, error_mechanisms=[block])
    result = check_observable_coverage(model)
    assert result.passed
    assert result.name == "observable_coverage"
    assert result.severity == "error"
    assert result.counter_example is None


# ---------------------------------------------------------------------------
# from_stim_dem round-trip
# ---------------------------------------------------------------------------


def test_uncovered_observable_from_stim_dem_fails():
    """error(0.1) D0 L1 forces num_observables=2; L0 is never flipped.
    from_stim_dem must expose L0 as undeclared and observable_coverage must catch it."""
    import stim
    from emlint.frontends import from_stim_dem

    dem = stim.DetectorErrorModel("error(0.1) D0 L1\ndetector D0")
    model = from_stim_dem(dem)
    result = assert_failed(check_observable_coverage(model))
    assert not result.passed
    assert "L0" in result.counter_example


def test_all_observables_covered_from_stim_dem_passes():
    """Every declared observable is flipped by at least one mechanism — coverage must pass."""
    import stim
    from emlint.frontends import from_stim_dem

    dem = stim.DetectorErrorModel("error(0.1) D0 L0\ndetector D0")
    model = from_stim_dem(dem)
    assert check_observable_coverage(model).passed
