"""Tests for ``emlint.equiv.verify.verify_rewrite``."""

from __future__ import annotations

from hypothesis import given
import hypothesis.strategies as st

from emlint.model import ErrorModel, RepeatBlock
from emlint.equiv.verify import verify_rewrite
from helpers import _mech, _model, assert_failed


def _model_with_coords(
    p: float, dets: frozenset[int], obs: frozenset[int]
) -> ErrorModel:
    return ErrorModel(
        detectors=set(dets),
        observables=set(obs),
        error_mechanisms=[_mech(p, dets, obs)],
        detector_coords={d: (float(d), 0.0, 0.0) for d in dets},
    )


# ---------------------------------------------------------------------------
# Passing cases
# ---------------------------------------------------------------------------


def test_verify_rewrite_passes_identical() -> None:
    model = _model(_mech(0.1, frozenset({0}), frozenset({0})))
    result = verify_rewrite(model, model)
    assert result.passed
    assert result.name == "verify_rewrite"
    assert result.severity == "warning"
    assert result.counter_example is None
    assert result.counter_example_data is None


def test_verify_rewrite_ignores_unobservable_mechanisms() -> None:
    # The empty symptom class does not constrain the rewrite.
    a = _model(_mech(0.1, frozenset(), frozenset()))
    b = _model(_mech(0.2, frozenset(), frozenset()))
    result = verify_rewrite(a, b)
    assert result.passed


def test_verify_rewrite_passes_with_matching_coordinates() -> None:
    a = _model_with_coords(0.1, frozenset({0}), frozenset({0}))
    b = _model_with_coords(0.1, frozenset({0}), frozenset({0}))
    assert verify_rewrite(a, b).passed


def test_verify_rewrite_ignores_rounding_noise_unshared_class() -> None:
    # An unshared class at or below the 1e-15 epsilon floor is rounding noise,
    # not structure.
    a = ErrorModel(
        detectors={0, 1},
        observables=set(),
        error_mechanisms=[_mech(0.1, frozenset({0}), frozenset())],
    )
    b = ErrorModel(
        detectors={0, 1},
        observables=set(),
        error_mechanisms=[
            _mech(0.1, frozenset({0}), frozenset()),
            _mech(1e-16, frozenset({1}), frozenset()),
        ],
    )
    assert verify_rewrite(a, b).passed


def test_verify_rewrite_ignores_rounding_noise_shared_class() -> None:
    # A shared class where both models are at or below the 1e-15 epsilon floor
    # must also be treated as rounding noise, not flagged with 0.9 relative dev.
    a = ErrorModel(
        detectors={0, 1},
        observables=set(),
        error_mechanisms=[
            _mech(0.1, frozenset({0}), frozenset()),
            _mech(1e-17, frozenset({1}), frozenset()),
        ],
    )
    b = ErrorModel(
        detectors={0, 1},
        observables=set(),
        error_mechanisms=[
            _mech(0.1, frozenset({0}), frozenset()),
            _mech(1e-16, frozenset({1}), frozenset()),
        ],
    )
    assert verify_rewrite(a, b).passed


def test_verify_rewrite_passes_unrolled_repeat_block() -> None:
    repeat_model = ErrorModel(
        detectors={0, 1},
        observables={0},
        error_mechanisms=[
            RepeatBlock(
                body=(_mech(0.05, frozenset({0}), frozenset({0})),),
                count=2,
                detector_offset_per_iteration=1,
                absolute_start_offset=0,
            )
        ],
    )
    flat_model = _model(
        _mech(0.05, frozenset({0}), frozenset({0})),
        _mech(0.05, frozenset({1}), frozenset({0})),
    )
    assert verify_rewrite(repeat_model, flat_model).passed


# ---------------------------------------------------------------------------
# Failing cases
# ---------------------------------------------------------------------------


def test_verify_rewrite_flags_rate_change() -> None:
    a = _model(_mech(0.1, frozenset({0}), frozenset({0})))
    b = _model(_mech(0.2, frozenset({0}), frozenset({0})))
    result = assert_failed(verify_rewrite(a, b))
    assert result.severity == "warning"
    assert "D[0] L[0]: 0.1 vs 0.2" in result.counter_example
    assert result.counter_example_data["bad"][0]["original"] == 0.1
    assert result.counter_example_data["bad"][0]["rewritten"] == 0.2


def test_verify_rewrite_flags_detector_set_change() -> None:
    a = _model(_mech(0.1, frozenset({0}), frozenset({0})))
    b = _model(_mech(0.1, frozenset({1}), frozenset({0})))
    result = assert_failed(verify_rewrite(a, b))
    assert "detector" in result.message
    assert result.counter_example_data["missing"] == [0]


def test_verify_rewrite_flags_unshared_symptom_class() -> None:
    a = ErrorModel(
        detectors={0, 1},
        observables={0},
        error_mechanisms=[_mech(0.1, frozenset({0}), frozenset({0}))],
    )
    b = ErrorModel(
        detectors={0, 1},
        observables={0},
        error_mechanisms=[
            _mech(0.1, frozenset({0}), frozenset({0})),
            _mech(0.05, frozenset({1}), frozenset()),
        ],
    )
    result = assert_failed(verify_rewrite(a, b))
    assert "only in rewritten" in result.counter_example
    assert result.counter_example_data["unshared"] == [
        {"detectors": [1], "observables": []}
    ]


def test_verify_rewrite_flags_coordinate_change() -> None:
    a = _model_with_coords(0.1, frozenset({0}), frozenset({0}))
    b = ErrorModel(
        detectors={0},
        observables={0},
        error_mechanisms=[_mech(0.1, frozenset({0}), frozenset({0}))],
        detector_coords={0: (9.0, 0.0, 0.0)},
    )
    result = assert_failed(verify_rewrite(a, b))
    assert "coordinate" in result.message


def test_verify_rewrite_flags_dropped_coordinates() -> None:
    # A rewrite that drops the coordinate map is flagged, never silently
    # passed (including when detector_coords is set to None).
    a = _model_with_coords(0.1, frozenset({0}), frozenset({0}))
    b = _model(_mech(0.1, frozenset({0}), frozenset({0})))
    result = assert_failed(verify_rewrite(a, b))
    assert "coordinate" in result.message

    setattr(b, "detector_coords", None)
    result_none = assert_failed(verify_rewrite(a, b))
    assert "coordinate" in result_none.message


def test_verify_rewrite_nan_probability_inconclusive() -> None:
    a = _model(_mech(float("nan"), frozenset({0}), frozenset({0})))
    b = _model(_mech(0.1, frozenset({0}), frozenset({0})))
    raw = verify_rewrite(a, b)
    assert raw.status == "inconclusive"
    result = assert_failed(raw)
    assert "probability" in result.message


def test_verify_rewrite_invalid_tolerance_skipped() -> None:
    a = _model(_mech(0.1, frozenset({0}), frozenset({0})))
    result = verify_rewrite(a, a, tolerance=-1.0)
    assert not result.passed
    assert result.status == "skipped"


# ---------------------------------------------------------------------------
# Hypothesis: property-based tests
# ---------------------------------------------------------------------------


@given(
    parts=st.lists(
        st.tuples(
            st.frozensets(st.integers(0, 5), min_size=1),
            st.frozensets(st.integers(0, 3)),
        ),
        min_size=1,
        max_size=6,
    )
)
def test_verify_rewrite_reflexive_and_order_invariant(
    parts: list[tuple[frozenset[int], frozenset[int]]],
) -> None:
    # Reflexivity, and order-independence of the gathered comparison: the
    # XOR fold is commutative and associative, so mechanism order cannot
    # change the verdict.
    mechs = [_mech(0.01, dets, obs) for dets, obs in parts]
    a = _model(*mechs)
    b = _model(*reversed(mechs))
    assert verify_rewrite(a, a).passed
    result = verify_rewrite(a, b)
    assert result.passed
    assert result.counter_example is None
