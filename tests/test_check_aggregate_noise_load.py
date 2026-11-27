"""Tests for ``check_aggregate_noise_load``."""

from __future__ import annotations

import pytest
from hypothesis import given
import hypothesis.strategies as st

from emlint.checks import check_aggregate_noise_load
from emlint.model import ErrorMechanism, ErrorModel, RepeatBlock
from helpers import _mech, _model, assert_failed

# ---------------------------------------------------------------------------
# Passing cases
# ---------------------------------------------------------------------------


def test_aggregate_noise_load_passes_low_load() -> None:
    model = _model(_mech(0.1, frozenset({0})))
    result = check_aggregate_noise_load(model, max_load=0.5)
    assert result.passed
    assert result.name == "aggregate_noise_load"
    assert result.severity == "warning"
    assert result.status == "verdict"
    assert result.counter_example is None


def test_aggregate_noise_load_passes_empty_model() -> None:
    model = ErrorModel(detectors={0}, observables=set(), error_mechanisms=[])
    result = check_aggregate_noise_load(model)
    assert result.passed
    assert result.name == "aggregate_noise_load"
    assert result.severity == "warning"
    assert result.counter_example is None


def test_aggregate_noise_load_passes_exact_threshold_boundary() -> None:
    model = _model(_mech(0.5, frozenset({0})))
    result = check_aggregate_noise_load(model, max_load=0.5)
    assert result.passed
    assert result.severity == "warning"
    assert result.counter_example is None


def test_aggregate_noise_load_pair_above_half_xor_folds_below_half() -> None:
    # Two independent p=0.6 mechanisms touching D0 XOR-fold to 2*0.6*0.4 = 0.48 <= 0.5.
    model = _model(
        _mech(0.6, frozenset({0})),
        _mech(0.6, frozenset({0})),
    )
    result = check_aggregate_noise_load(model, max_load=0.5)
    assert result.passed
    assert result.severity == "warning"
    assert result.counter_example is None


def test_aggregate_noise_load_passes_in_repeat_block_below_threshold() -> None:
    block = RepeatBlock(
        body=(ErrorMechanism(0.1, frozenset({0, 1}), frozenset()),),
        count=3,
        detector_offset_per_iteration=1,
        absolute_start_offset=0,
    )
    model = ErrorModel(
        detectors={0, 1, 2, 3}, observables=set(), error_mechanisms=[block]
    )
    # Interior detectors D1, D2 each receive two p=0.1 faults: 0.1 ^ 0.1 = 0.18 <= 0.5.
    result = check_aggregate_noise_load(model, max_load=0.5)
    assert result.passed
    assert result.severity == "warning"


# ---------------------------------------------------------------------------
# Failing cases
# ---------------------------------------------------------------------------


def test_aggregate_noise_load_flags_overloaded_detector() -> None:
    model = _model(
        _mech(0.4, frozenset({0})),
        _mech(0.4, frozenset({0})),
    )
    result = assert_failed(check_aggregate_noise_load(model, max_load=0.4))
    assert result.severity == "warning"
    assert result.status == "verdict"
    assert "D0" in result.counter_example
    assert result.counter_example_data["max_load"] == 0.4
    assert result.counter_example_data["overloaded"][0][0] == 0
    assert result.counter_example_data["overloaded"][0][1] == pytest.approx(0.48)


def test_aggregate_noise_load_flags_cross_repeat_boundary_accumulation() -> None:
    # Each isolated iteration touches D0 and D1 with p=0.3 (<= 0.4),
    # but across adjacent iterations D1 and D2 each receive two faults:
    # 0.3 XOR 0.3 = 0.42 > 0.4.
    block = RepeatBlock(
        body=(ErrorMechanism(0.3, frozenset({0, 1}), frozenset()),),
        count=3,
        detector_offset_per_iteration=1,
        absolute_start_offset=0,
    )
    model = ErrorModel(
        detectors={0, 1, 2, 3}, observables=set(), error_mechanisms=[block]
    )
    result = assert_failed(check_aggregate_noise_load(model, max_load=0.4))
    assert result.severity == "warning"
    assert result.status == "verdict"
    assert "D1" in result.counter_example
    assert "D2" in result.counter_example
    overloaded_ids = [d for d, _ in result.counter_example_data["overloaded"]]
    assert overloaded_ids == [1, 2]


def test_aggregate_noise_load_includes_detector_coords_and_truncates() -> None:
    model = ErrorModel(
        detectors={0, 1, 2},
        observables=set(),
        error_mechanisms=[
            _mech(0.6, frozenset({0})),
            _mech(0.8, frozenset({1})),
            _mech(0.7, frozenset({2})),
        ],
        detector_coords={1: (2.0, 4.0, 1.0)},
    )
    result = assert_failed(check_aggregate_noise_load(model, max_load=0.5, max_shown=1))
    assert result.severity == "warning"
    # Sorted descending by load, so D1@(2,4,1) is first and 2 more are truncated.
    assert "D1@(2,4,1)" in result.counter_example
    assert "(and 2 more)" in result.counter_example
    assert [d for d, _ in result.counter_example_data["overloaded"]] == [1, 2, 0]


@pytest.mark.parametrize(
    "bad_prob",
    [float("nan"), float("inf"), float("-inf"), -0.1, 1.5],
)
def test_aggregate_noise_load_invalid_probability_is_inconclusive(
    bad_prob: float,
) -> None:
    model = _model(_mech(bad_prob, frozenset({0})))
    result = assert_failed(check_aggregate_noise_load(model, max_load=0.5))
    assert result.severity == "warning"
    assert result.status == "inconclusive"
    assert "invalid probability" in result.counter_example


@pytest.mark.parametrize(
    "bad_max_load",
    [True, False, -0.1, 1.1, float("nan"), float("inf")],
)
def test_aggregate_noise_load_invalid_max_load_is_skipped(
    bad_max_load: object,
) -> None:
    model = _model(_mech(0.1, frozenset({0})))
    result = assert_failed(check_aggregate_noise_load(model, max_load=bad_max_load))  # type: ignore[arg-type]
    assert result.severity == "warning"
    assert result.status == "skipped"
    assert "invalid max_load" in result.counter_example


@pytest.mark.parametrize("bad_max_shown", [0, -1, True])
def test_aggregate_noise_load_invalid_max_shown_raises(
    bad_max_shown: object,
) -> None:
    model = _model(_mech(0.6, frozenset({0})))
    with pytest.raises(ValueError, match="max_shown must be a positive integer"):
        check_aggregate_noise_load(model, max_shown=bad_max_shown)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Hypothesis: property-based tests
# ---------------------------------------------------------------------------


@given(
    probs=st.lists(
        st.floats(
            min_value=0.0, max_value=0.499, allow_nan=False, allow_infinity=False
        ),
        min_size=1,
        max_size=8,
    ),
    dets=st.frozensets(st.integers(0, 6), min_size=1),
)
def test_sub_half_mechanisms_always_pass_default_threshold(
    probs: list[float], dets: frozenset[int]
) -> None:
    # Under the independent-event XOR fold, any number of mechanisms with
    # p in [0, 0.5) always fold to a load strictly below 0.5.
    model = _model(*(_mech(p, dets) for p in probs))
    result = check_aggregate_noise_load(model, max_load=0.5)
    assert result.passed
    assert result.severity == "warning"


@given(
    p=st.floats(min_value=0.501, max_value=1.0, allow_nan=False, allow_infinity=False),
    dets=st.frozensets(st.integers(0, 6), min_size=1),
)
def test_single_mechanism_above_half_always_fails_default_threshold(
    p: float, dets: frozenset[int]
) -> None:
    model = _model(_mech(p, dets))
    result = assert_failed(check_aggregate_noise_load(model, max_load=0.5))
    assert result.severity == "warning"
    assert result.status == "verdict"
    overloaded_ids = {d for d, _ in result.counter_example_data["overloaded"]}
    assert overloaded_ids == set(dets)


# ---------------------------------------------------------------------------
# Odd-multiplicity detector targets (non-frozenset containers)
# ---------------------------------------------------------------------------


def test_odd_multiplicity_detector_targets_fold_to_parity() -> None:
    # ``ErrorMechanism.detectors`` is typed as a frozenset, but the model
    # validation accepts any integer collection, so a list with repeated
    # targets is a reachable input. The check must fold it to its parity
    # support: [0, 0, 1] behaves as {1} — D0 is not flagged, D1 is.
    model = ErrorModel({0}, set(), [ErrorMechanism(0.6, [0, 0, 1], frozenset())])
    result = assert_failed(check_aggregate_noise_load(model, max_load=0.5))
    assert result.counter_example == "D1: folded load 0.6"
    assert result.counter_example_data["overloaded"] == [(1, 0.6)]


def test_even_multiplicity_detector_targets_cancel_completely() -> None:
    # [0, 0] folds to an empty detector support, so the mechanism carries no
    # load on any detector and the check passes.
    model = ErrorModel({0}, set(), [ErrorMechanism(0.6, [0, 0], frozenset())])
    result = check_aggregate_noise_load(model, max_load=0.5)
    assert result.passed is True
    assert result.status == "verdict"
    assert result.counter_example is None
