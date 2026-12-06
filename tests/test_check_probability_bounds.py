"""Tests for check_probability_bounds and its _prob_label helper.

After the severity split, probability_bounds flags only unphysical
probabilities: p <= 0, NaN, and +/-inf. Probabilities with 0.5 < p are handled
by the separate warning-only check high_probability_mechanisms.
"""

from __future__ import annotations

import pytest
from hypothesis import given, settings, assume
import hypothesis.strategies as st

from emlint.checks import check_probability_bounds
from emlint.checks._common import _MAX_SHOWN
from emlint.model import ErrorModel
from helpers import _mech, _model, assert_failed

# ---------------------------------------------------------------------------
# Passing cases
# ---------------------------------------------------------------------------


def test_empty_model_passes():
    model = ErrorModel(detectors=set(), observables=set(), error_mechanisms=[])
    result = check_probability_bounds(model)
    assert result.passed
    assert result.name == "probability_bounds"
    assert result.severity == "error"
    assert result.counter_example is None


def test_p_epsilon_passes():
    """p just above 0 is valid."""
    result = check_probability_bounds(_model(_mech(1e-10)))
    assert result.passed


def test_p_half_passes():
    """p = 0.5 is the boundary and must pass."""
    result = check_probability_bounds(_model(_mech(0.5)))
    assert result.passed


def test_p_just_below_half_passes():
    """p just below 0.5 is valid — boundary is closed from below."""
    result = check_probability_bounds(_model(_mech(0.5 - 1e-10)))
    assert result.passed


def test_p_typical_passes():
    result = check_probability_bounds(_model(_mech(0.1)))
    assert result.passed


def test_multiple_valid_mechanisms_pass():
    mechs = [_mech(p) for p in (0.01, 0.1, 0.25, 0.5)]
    result = check_probability_bounds(_model(*mechs))
    assert result.passed


def test_passing_result_has_no_counter_example():
    result = check_probability_bounds(_model(_mech(0.1)))
    assert result.counter_example is None


# ---------------------------------------------------------------------------
# Failing cases
# ---------------------------------------------------------------------------


def test_p_zero_fails():
    result = check_probability_bounds(_model(_mech(0.0)))
    assert not result.passed


def test_p_just_above_half_passes():
    # After the split, p in (0.5, 1] is not an error for probability_bounds.
    result = check_probability_bounds(_model(_mech(0.5 + 1e-10)))
    assert result.passed


def test_p_one_is_a_warning_sub_finding():
    # p = 1 is a deterministic flip, flagged as a
    # warning; it used to pass.
    result = assert_failed(check_probability_bounds(_model(_mech(1.0))))
    assert result.severity == "warning"
    assert "p = 1" in result.message
    assert result.counter_example_data["deterministic_instance_count"] == 1


def test_p_one_next_to_p_zero_stays_error_and_lists_both():
    result = assert_failed(
        check_probability_bounds(_model(_mech(1.0), _mech(0.0, frozenset({1}))))
    )
    assert result.severity == "error"
    assert "p = 1" in result.message
    assert result.counter_example_data["instance_count"] == 1
    assert result.counter_example_data["deterministic_instance_count"] == 1


def test_p_negative_fails():
    result = check_probability_bounds(_model(_mech(-0.1)))
    assert not result.passed


@pytest.mark.parametrize("p", [1.0 + 2**-52, 1.5, 7.0, 1e300])
def test_finite_p_above_one_fails_at_error(p):
    """A finite p > 1 is unphysical, an error (it used to pass)."""
    result = assert_failed(check_probability_bounds(_model(_mech(p))))
    assert result.name == "probability_bounds"
    assert result.severity == "error"
    assert f"error({p})" in result.counter_example
    assert "probability above 1" in result.counter_example
    assert "p > 1" in result.message


def test_p_one_next_to_p_zero_names_the_p_one_mechanism():
    """The p = 1 witness stays in the counter-example text; its data key
    is deterministic_mechanisms, not mechanisms."""
    result = assert_failed(
        check_probability_bounds(
            _model(_mech(1.0, frozenset({0})), _mech(0.0, frozenset({1})))
        )
    )
    assert "error(1.0) D0 — deterministic flip" in result.counter_example
    assert "error(0.0) D1" in result.counter_example
    assert result.counter_example_data["mechanisms"] == ["error(0.0) D1"]
    assert result.counter_example_data["deterministic_mechanisms"] == ["error(1.0) D0"]


def test_p_nan_fails():
    result = check_probability_bounds(_model(_mech(float("nan"))))
    assert not result.passed


def test_p_inf_fails():
    result = check_probability_bounds(_model(_mech(float("inf"))))
    assert not result.passed


def test_p_neg_inf_fails():
    result = check_probability_bounds(_model(_mech(float("-inf"))))
    assert not result.passed


# ---------------------------------------------------------------------------
# Severity discrimination: unphysical (NaN / inf / ≤0) → error; p > 0.5 → warning
# ---------------------------------------------------------------------------


def test_p_above_half_passes_probability_bounds():
    """p > 0.5 is no longer flagged by probability_bounds after the split."""
    result = check_probability_bounds(_model(_mech(0.6)))
    assert result.passed
    assert result.severity == "error"


def test_p_zero_has_error_severity():
    result = check_probability_bounds(_model(_mech(0.0)))
    assert not result.passed
    assert result.severity == "error"


def test_p_negative_has_error_severity():
    result = check_probability_bounds(_model(_mech(-0.1)))
    assert not result.passed
    assert result.severity == "error"


def test_p_nan_has_error_severity():
    result = check_probability_bounds(_model(_mech(float("nan"))))
    assert not result.passed
    assert result.severity == "error"


def test_p_inf_has_error_severity():
    result = check_probability_bounds(_model(_mech(float("inf"))))
    assert not result.passed
    assert result.severity == "error"


def test_mixed_unphysical_and_above_half_has_error_severity():
    """If NaN and > 0.5 violations co-exist, severity must be error (not warning)."""
    mechs = [_mech(float("nan")), _mech(-0.1)]
    result = check_probability_bounds(_model(*mechs))
    assert not result.passed
    assert result.severity == "error"


# ---------------------------------------------------------------------------
# Counter-example content
# ---------------------------------------------------------------------------


def test_counter_example_not_none_on_failure():
    result = check_probability_bounds(_model(_mech(0.0)))
    assert result.counter_example is not None


def test_counter_example_contains_probability_value():
    """The counter-example string must include the offending probability."""
    result = check_probability_bounds(_model(_mech(-0.1)))
    assert result.counter_example is not None
    assert "-0.1" in result.counter_example


def test_counter_example_includes_detector_indices():
    """When the violating mechanism references detectors, they appear in the counter-example."""
    m = _mech(0.0, detectors=frozenset({3, 7}))
    result = check_probability_bounds(_model(m))
    assert result.counter_example is not None
    assert "D3" in result.counter_example
    assert "D7" in result.counter_example


# ---------------------------------------------------------------------------
# Mixed violations: all four categories together
# ---------------------------------------------------------------------------


def test_mixed_violations_all_tags_in_message():
    mechs = [
        _mech(float("nan")),  # NaN
        _mech(-0.1),  # negative
        _mech(0.0),  # zero
        _mech(-0.1),  # > 0.5
    ]
    result = check_probability_bounds(_model(*mechs))
    assert not result.passed
    assert "p = NaN" in result.message
    assert "p < 0" in result.message
    assert "p = 0" in result.message


def test_mixed_valid_and_invalid_counts_only_violations():
    mechs = [_mech(0.1), _mech(0.0), _mech(0.5), _mech(-0.1)]
    result = check_probability_bounds(_model(*mechs))
    assert not result.passed
    # 2 violations: p=0 and p=-0.1
    assert "Found 2 error mechanism instance(s)" in result.message


@pytest.mark.parametrize(
    "p, hint",
    [
        (0.0, "zero probability"),
        (-0.1, "negative probability"),
        (float("nan"), "NaN probability"),
        (float("inf"), "infinite probability"),
        (float("-inf"), "infinite probability"),
        (2.0, "probability above 1"),
    ],
)
def test_failing_triple_names_the_mechanism(p, hint):
    """Every failing case asserts name, severity and the witness."""
    r = assert_failed(check_probability_bounds(_model(_mech(p, frozenset({3})))))
    assert r.name == "probability_bounds"
    assert r.severity == "error"
    assert "D3" in r.counter_example and hint in r.counter_example


# ---------------------------------------------------------------------------
# Hypothesis: property-based tests
# ---------------------------------------------------------------------------


@given(st.floats(min_value=1e-10, max_value=0.5, allow_nan=False, allow_infinity=False))
def test_valid_p_always_passes(p):
    """Any p strictly in (0, 0.5] must pass probability_bounds."""
    assert check_probability_bounds(_model(_mech(p))).passed


@given(st.floats(max_value=0.0, allow_nan=False, allow_infinity=False))
def test_p_at_most_zero_always_fails(p):
    """p ≤ 0 must always fail (p = 0 is a no-op; p < 0 is unphysical)."""
    result = check_probability_bounds(_model(_mech(p)))
    assert not result.passed


@settings(deadline=None)
@given(st.floats(min_value=1.0, exclude_min=True, allow_nan=False))
def test_any_p_above_one_fails_at_error(p):
    """The verdict is monotone in p; above 1 is always an error."""
    result = assert_failed(check_probability_bounds(_model(_mech(p))))
    assert result.severity == "error"


@settings(deadline=None)
@given(
    st.floats(
        min_value=0.5 + 1e-10, max_value=1.0, allow_nan=False, allow_infinity=False
    )
)
def test_p_strictly_between_half_and_one_passes(p):
    """After the split, 0.5 < p < 1 passes probability_bounds (p = 1 warns)."""
    assume(0.5 < p < 1.0)
    result = check_probability_bounds(_model(_mech(p)))
    assert result.passed


# ---------------------------------------------------------------------------
# counter_example_data
# ---------------------------------------------------------------------------


def test_passing_result_has_no_counter_example_data():
    result = check_probability_bounds(_model(_mech(0.1)))
    assert result.counter_example_data is None


def test_failing_result_has_counter_example_data():
    result = check_probability_bounds(_model(_mech(0.0)))
    assert result.counter_example_data is not None


def test_counter_example_data_has_mechanisms_key():
    result = assert_failed(check_probability_bounds(_model(_mech(0.0))))
    data = result.counter_example_data
    assert "mechanisms" in data


def test_counter_example_data_mechanisms_is_list():
    result = assert_failed(check_probability_bounds(_model(_mech(-0.1))))
    assert isinstance(result.counter_example_data["mechanisms"], list)


def test_counter_example_data_mechanism_string_contains_probability():
    result = assert_failed(
        check_probability_bounds(_model(_mech(-0.1, detectors=frozenset({2}))))
    )
    mechs = result.counter_example_data["mechanisms"]
    assert any("-0.1" in s and "D2" in s for s in mechs)


def test_counter_example_data_contains_all_violations():
    m0 = _mech(0.0, detectors=frozenset({0}))
    m1 = _mech(-0.1, detectors=frozenset({1}))
    result = assert_failed(check_probability_bounds(_model(m0, m1)))
    mechs = result.counter_example_data["mechanisms"]
    assert len(mechs) == 2
    assert any("D0" in s for s in mechs)
    assert any("D1" in s for s in mechs)


def test_instance_count_scales_with_repeat_multiplicity():
    """A violation inside a REPEAT block recurs once per iteration.

    counter_example_data["instance_count"] and the message must report the
    true number of flattened instances, not just the number of distinct
    repeat-body locations (regression test for undercounting).
    """
    from emlint.model import RepeatBlock

    body = (_mech(0.0, detectors=frozenset({0})),)
    block = RepeatBlock(
        body=body, count=4, detector_offset_per_iteration=1, absolute_start_offset=0
    )
    model = ErrorModel(
        detectors=set(range(10)), observables=set(), error_mechanisms=[block]
    )
    result = assert_failed(check_probability_bounds(model))
    assert result.counter_example_data["instance_count"] == 4
    assert "Found 4 error mechanism instance(s)" in result.message
    # Ground truth: flattening confirms 4 independent violating instances.
    flattened_violations = [
        m for m in model.flattened() if not (0.0 < m.probability <= 0.5)
    ]
    assert len(flattened_violations) == 4


def test_truncation_message_when_many_violations():
    """More than _MAX_SHOWN violations should mention the overflow count."""
    n = _MAX_SHOWN + 2
    mechs = [_mech(-0.1, detectors=frozenset({i})) for i in range(n)]
    result = assert_failed(check_probability_bounds(_model(*mechs)))
    assert not result.passed
    assert result.severity == "error"
    assert "more" in result.counter_example
    # All violations are still present in the structured data.
    assert len(result.counter_example_data["mechanisms"]) == n


def test_truncation_boundary_exactly_max_shown_has_no_overflow():
    """Exactly _MAX_SHOWN violations must render all of them, no overflow note.

    Guards the off-by-one at the truncation boundary (mutant: `<` → `<=`).
    """
    n = _MAX_SHOWN
    mechs = [_mech(-0.1, detectors=frozenset({i})) for i in range(n)]
    result = assert_failed(check_probability_bounds(_model(*mechs)))
    assert not result.passed
    assert "more" not in result.counter_example
    assert f"D{n - 1}" in result.counter_example


def test_tag_counts_aggregate_across_repeat_instances():
    """tag_counts must sum multiplicities across templates, not overwrite.

    Two violating templates with the same tag and multiplicity 3 each must
    report 6 instances (mutant: `+=` → `=` reports 3).
    """
    from emlint.model import RepeatBlock

    body = (
        _mech(-0.1, detectors=frozenset({0})),
        _mech(-0.2, detectors=frozenset({1})),
    )
    block = RepeatBlock(
        body=body, count=3, detector_offset_per_iteration=2, absolute_start_offset=0
    )
    model = ErrorModel(
        detectors=set(range(10)), observables=set(), error_mechanisms=[block]
    )
    result = assert_failed(check_probability_bounds(model))
    assert "Found 6 error mechanism instance(s)" in result.message


# ---------------------------------------------------------------------------
# from_stim_dem round-trip
# ---------------------------------------------------------------------------


def test_zero_probability_from_stim_dem_fails():
    """error(0) parsed via from_stim_dem should fail probability_bounds with error severity."""
    import stim
    from emlint.frontends import from_stim_dem

    dem = stim.DetectorErrorModel("error(0) D0\ndetector D0")
    model = from_stim_dem(dem)
    result = check_probability_bounds(model)
    assert not result.passed
    assert result.severity == "error"


def test_valid_probability_from_stim_dem_passes():
    """A mechanism with a valid probability parses correctly and passes the bounds check."""
    import stim
    from emlint.frontends import from_stim_dem

    dem = stim.DetectorErrorModel("error(0.1) D0\ndetector D0")
    model = from_stim_dem(dem)
    assert check_probability_bounds(model).passed


# ---------------------------------------------------------------------------
# Adversarial boundary cases
# ---------------------------------------------------------------------------


def test_probability_bounds_truncation_boundary_exactly_max_shown():
    """Exactly _MAX_SHOWN violating mechanisms must render all of them.
    (Catches the `len(lines)<max_shown`→`<=` mutant.)"""
    mechs = [_mech(-0.1, frozenset({i})) for i in range(_MAX_SHOWN)]
    result = assert_failed(check_probability_bounds(_model(*mechs)))
    assert "more" not in result.counter_example
    assert f"D{_MAX_SHOWN - 1}" in result.counter_example


def test_probability_bounds_negative_zero():
    """-0.0 must be treated as zero (unphysical), not pass the (0, 0.5] bound."""
    result = check_probability_bounds(_model(_mech(-0.0)))
    assert not result.passed
    assert result.severity == "error"


def test_probability_bounds_tiny_positive_subnormal():
    """The smallest positive subnormal float is > 0 and must pass."""
    result = check_probability_bounds(_model(_mech(5e-324)))
    assert result.passed


def test_p_one_inside_a_repeat_reports_instances():
    """REPEAT coverage for the p = 1 sub-finding."""
    import stim

    from emlint.frontends import from_stim_dem

    model = from_stim_dem(
        stim.DetectorErrorModel("repeat 3 {\n error(1) D0\n shift_detectors 1\n}")
    )
    r = assert_failed(check_probability_bounds(model))
    assert r.severity == "warning"
    assert "error(1.0) D0 — deterministic flip" in r.counter_example
    assert r.counter_example_data["deterministic_instance_count"] == 3
    assert r.counter_example_data["deterministic_mechanisms"] == ["error(1.0) D0"]
