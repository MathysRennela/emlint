"""Tests for check_mechanism_arity.

check_mechanism_arity flags mechanisms whose widest ``^`` component exceeds
``max_check_weight`` raw detector targets (default 2). Arity is measured before
parity-folding within each separator-delimited component, matching Stim's
``is_graphlike`` reference predicate.

Property: every `^` component has at most `max_check_weight` raw detector targets.
"""

from __future__ import annotations

from hypothesis import given
import hypothesis.strategies as st

import stim

from emlint.checks import check_mechanism_arity
from emlint.frontends import from_stim_dem
from emlint.model import ErrorMechanism
from helpers import _mech, _model, assert_failed

# ---------------------------------------------------------------------------
# Passing cases
# ---------------------------------------------------------------------------


def _decomposed(p, components, observables=frozenset()):
    folded = frozenset().union(*components) if components else frozenset()
    return ErrorMechanism(
        probability=p,
        detectors=folded,
        observables=observables,
        decomposition_hints=tuple((c, frozenset()) for c in components),
    )


def test_empty_model_passes():
    result = check_mechanism_arity(_model())
    assert result.passed
    assert result.name == "mechanism_arity"
    assert result.severity == "warning"


def test_clean_graphlike_dem_passes():
    model = _model(
        _mech(0.1, frozenset({0, 1}), frozenset({0})),
        _mech(0.1, frozenset({1, 2}), frozenset()),
    )
    result = check_mechanism_arity(model)
    assert result.passed
    assert result.counter_example is None


def test_decomposed_wide_fold_narrow_components_passes():
    model = _model(
        _decomposed(0.0625, [frozenset({0, 3}), frozenset({1, 2}), frozenset({4})])
    )
    result = check_mechanism_arity(model)
    assert result.passed
    assert "Max observed component arity: 2" in result.message
    assert "max XOR-fold arity: 5" in result.message


def test_max_check_weight_parameterizable():
    model = _model(_mech(0.1, frozenset({0, 1, 2}), frozenset({0})))
    result = check_mechanism_arity(model, max_check_weight=3)
    assert result.passed


def test_real_surface_code_dem_passes_d3():
    dem = stim.Circuit.generated(
        "surface_code:rotated_memory_z", distance=3, rounds=3
    ).detector_error_model(decompose_errors=True)
    model = from_stim_dem(dem)
    result = check_mechanism_arity(model)
    assert result.passed


def test_real_surface_code_dem_passes_d5():
    dem = stim.Circuit.generated(
        "surface_code:rotated_memory_z", distance=5, rounds=3
    ).detector_error_model(decompose_errors=True)
    model = from_stim_dem(dem)
    result = check_mechanism_arity(model)
    assert result.passed


# ---------------------------------------------------------------------------
# Failing cases
# ---------------------------------------------------------------------------


def test_hyperedge_is_warning():
    model = _model(
        _mech(0.1, frozenset({0, 1, 2}), frozenset({0})),
        _mech(0.1, frozenset({2, 3}), frozenset()),
    )
    result = assert_failed(check_mechanism_arity(model))
    assert result.severity == "warning"
    assert result.counter_example_data["max_arity"] == 3
    assert result.counter_example_data["hyperedge_count"] == 1
    assert "arity 3" in result.counter_example


def test_decomposed_wide_component_warns():
    model = _model(_decomposed(0.1, [frozenset({0, 1, 2}), frozenset({3, 4})]))
    result = assert_failed(check_mechanism_arity(model))
    assert result.severity == "warning"
    assert "^" in result.counter_example
    assert "arity-3 component" in result.counter_example


def test_undecomposed_hyperedge_warns():
    result = assert_failed(
        check_mechanism_arity(_model(_mech(0.1, frozenset({0, 1, 2}))))
    )
    assert result.severity == "warning"


# ---------------------------------------------------------------------------
# Hypothesis: property-based tests
# ---------------------------------------------------------------------------


@given(
    st.lists(
        st.frozensets(st.integers(0, 5), min_size=0, max_size=6),
        min_size=1,
        max_size=6,
    )
)
def test_pass_iff_max_component_arity_le_threshold(detector_sets):
    mechs = [_mech(0.1, ds) for ds in detector_sets]
    model = _model(*mechs)
    result = check_mechanism_arity(model)
    expected_max = max((len(ds) for ds in detector_sets), default=0)
    assert result.passed == (expected_max <= 2)


# ---------------------------------------------------------------------------
# Repeat-aware tests
# ---------------------------------------------------------------------------


def test_repeat_graphlike_passes():
    dem = stim.DetectorErrorModel("""
        repeat 10 {
            error(0.01) D0 D1
            shift_detectors 1
        }
        """)
    result = check_mechanism_arity(from_stim_dem(dem))
    assert result.passed


def test_repeat_hyperedge_fails_with_template_witness():
    dem = stim.DetectorErrorModel("""
        repeat 10 {
            error(0.01) D0 D1 D2
            shift_detectors 1
        }
        """)
    result = assert_failed(check_mechanism_arity(from_stim_dem(dem)))
    assert result.severity == "warning"
    assert "D0 D1 D2" in result.counter_example
