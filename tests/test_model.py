"""Tests for emlint.model — RepeatBlock and ErrorModel.flattened()."""

from __future__ import annotations

import pytest
from hypothesis import given
import hypothesis.strategies as st

from emlint.model import ErrorMechanism, RepeatBlock, ErrorModel

# ---------------------------------------------------------------------------
# RepeatBlock construction
# ---------------------------------------------------------------------------


def test_repeat_block_construction():
    """RepeatBlock is a frozen dataclass with body and count."""
    mech = ErrorMechanism(
        probability=0.1, detectors=frozenset({0}), observables=frozenset()
    )
    block = RepeatBlock(body=(mech,), count=3)
    assert block.count == 3
    assert len(block.body) == 1
    assert block.body[0] is mech


def test_repeat_block_frozen():
    """RepeatBlock is immutable."""
    mech = ErrorMechanism(
        probability=0.1, detectors=frozenset({0}), observables=frozenset()
    )
    block = RepeatBlock(body=(mech,), count=3)
    with pytest.raises(AttributeError):
        setattr(block, "count", 5)


def test_repeat_block_hashable():
    """RepeatBlock is hashable (all members frozen)."""
    mech = ErrorMechanism(
        probability=0.1, detectors=frozenset({0}), observables=frozenset()
    )
    block1 = RepeatBlock(body=(mech,), count=3)
    block2 = RepeatBlock(body=(mech,), count=3)
    # Both should be hashable and equal
    assert hash(block1) == hash(block2)
    assert block1 == block2


def test_repeat_block_nested():
    """RepeatBlock can nest other RepeatBlock instances."""
    mech = ErrorMechanism(
        probability=0.1, detectors=frozenset({0}), observables=frozenset()
    )
    inner_block = RepeatBlock(body=(mech,), count=2)
    outer_block = RepeatBlock(body=(inner_block,), count=3)
    assert outer_block.count == 3
    assert len(outer_block.body) == 1
    assert isinstance(outer_block.body[0], RepeatBlock)


# ---------------------------------------------------------------------------
# ErrorModel.flattened() with flat list (no RepeatBlock)
# ---------------------------------------------------------------------------


def test_flattened_empty():
    """flattened() on an empty model returns an empty list."""
    model = ErrorModel(detectors=set(), observables=set(), error_mechanisms=[])
    assert model.flattened() == []


def test_flattened_single_mechanism():
    """flattened() on a model with a single mechanism returns that mechanism."""
    mech = ErrorMechanism(
        probability=0.1, detectors=frozenset({0}), observables=frozenset()
    )
    model = ErrorModel(
        detectors={0},
        observables=set(),
        error_mechanisms=[mech],
    )
    flat = model.flattened()
    assert len(flat) == 1
    assert flat[0] is mech


def test_flattened_multiple_mechanisms():
    """flattened() on a model with multiple mechanisms returns them in order."""
    mech1 = ErrorMechanism(
        probability=0.1, detectors=frozenset({0}), observables=frozenset()
    )
    mech2 = ErrorMechanism(
        probability=0.2, detectors=frozenset({1}), observables=frozenset()
    )
    model = ErrorModel(
        detectors={0, 1},
        observables=set(),
        error_mechanisms=[mech1, mech2],
    )
    flat = model.flattened()
    assert flat == [mech1, mech2]


# ---------------------------------------------------------------------------
# ErrorModel.flattened() with RepeatBlock
# ---------------------------------------------------------------------------


def test_flattened_single_repeat_block():
    """flattened() on a model with a single RepeatBlock expands it correctly."""
    mech = ErrorMechanism(
        probability=0.1, detectors=frozenset({0}), observables=frozenset()
    )
    block = RepeatBlock(body=(mech,), count=2)
    model = ErrorModel(
        detectors={0},
        observables=set(),
        error_mechanisms=[block],
    )
    flat = model.flattened()
    # The mechanism should appear twice
    assert len(flat) == 2
    assert flat[0] == mech
    assert flat[1] == mech


def test_flattened_repeat_block_with_multiple_items():
    """flattened() on a RepeatBlock with multiple items in body."""
    mech1 = ErrorMechanism(
        probability=0.1, detectors=frozenset({0}), observables=frozenset()
    )
    mech2 = ErrorMechanism(
        probability=0.2, detectors=frozenset({1}), observables=frozenset()
    )
    block = RepeatBlock(body=(mech1, mech2), count=2)
    model = ErrorModel(
        detectors={0, 1},
        observables=set(),
        error_mechanisms=[block],
    )
    flat = model.flattened()
    # Each repetition expands to (mech1, mech2), so 2 repetitions = 4 items
    assert len(flat) == 4
    assert flat[0] == mech1
    assert flat[1] == mech2
    assert flat[2] == mech1
    assert flat[3] == mech2


def test_flattened_nested_repeat_blocks():
    """flattened() on nested RepeatBlock structures expands fully."""
    mech = ErrorMechanism(
        probability=0.1, detectors=frozenset({0}), observables=frozenset()
    )
    # Inner block: mech repeated 2 times
    inner_block = RepeatBlock(body=(mech,), count=2)
    # Outer block: inner_block repeated 3 times
    outer_block = RepeatBlock(body=(inner_block,), count=3)
    model = ErrorModel(
        detectors={0},
        observables=set(),
        error_mechanisms=[outer_block],
    )
    flat = model.flattened()
    # 3 outer repetitions * 2 inner repetitions = 6 total
    assert len(flat) == 6
    assert all(m == mech for m in flat)


# ---------------------------------------------------------------------------
# Round-trip semantics
# ---------------------------------------------------------------------------


def test_flattened_roundtrip_no_nesting():
    """flattened() on a flat model returns an equivalent list."""
    mech1 = ErrorMechanism(
        probability=0.1, detectors=frozenset({0}), observables=frozenset()
    )
    mech2 = ErrorMechanism(
        probability=0.2, detectors=frozenset({1}), observables=frozenset()
    )
    original: list[ErrorMechanism | RepeatBlock] = [mech1, mech2]
    model = ErrorModel(
        detectors={0, 1},
        observables=set(),
        error_mechanisms=original,
    )
    flat = model.flattened()
    assert flat == original


def test_iter_flattened_matches_flattened_in_order_for_repeat_edges():
    """Lazy expansion has the same ordered mechanisms as materialized expansion."""
    before = ErrorMechanism(0.1, frozenset({0}), frozenset())
    body = (
        ErrorMechanism(0.2, frozenset({1}), frozenset({0})),
        RepeatBlock(
            (ErrorMechanism(0.3, frozenset({2}), frozenset()),),
            count=2,
            detector_offset_per_iteration=-1,
            absolute_start_offset=3,
        ),
    )
    model = ErrorModel(
        detectors=set(range(10)),
        observables={0},
        error_mechanisms=[
            before,
            RepeatBlock(
                body,
                count=2,
                detector_offset_per_iteration=3,
                absolute_start_offset=1,
            ),
            ErrorMechanism(0.4, frozenset({4}), frozenset()),
            RepeatBlock((ErrorMechanism(0.5, frozenset({5}), frozenset()),), 0, 2, 6),
        ],
    )
    assert list(model.iter_flattened()) == model.flattened()


# ---------------------------------------------------------------------------
# Hypothesis: property-based tests
# ---------------------------------------------------------------------------


@st.composite
def _hint_models(draw):
    """Models whose mechanisms may carry decomposition hints."""
    n_components = draw(st.integers(min_value=0, max_value=3))
    hints = []
    merged_dets: set[int] = set()
    merged_obs: set[int] = set()
    for _ in range(n_components):
        cdets = draw(st.frozensets(st.integers(0, 8)))
        cobs = draw(st.frozensets(st.integers(0, 3)))
        hints.append((cdets, cobs))
        # XOR-fold merge: a detector appearing in an even number of components
        # cancels out of the merged signature.
        for d in cdets:
            if d in merged_dets:
                merged_dets.discard(d)
            else:
                merged_dets.add(d)
        for o in cobs:
            if o in merged_obs:
                merged_obs.discard(o)
            else:
                merged_obs.add(o)
    mech = ErrorMechanism(
        probability=draw(st.floats(min_value=1e-4, max_value=0.5)),
        detectors=frozenset(merged_dets),
        observables=frozenset(merged_obs),
        decomposition_hints=tuple(hints),
    )
    return ErrorModel(
        detectors=set(range(12)),
        observables=set(range(4)),
        error_mechanisms=[mech],
    )


@given(model=_hint_models())
def test_flattened_preserves_decomposition_hints_when_offset_zero(model):
    """flattened() with scope offset 0 must return hints unchanged."""
    flat = model.flattened()
    assert len(flat) == 1
    original = model.error_mechanisms[0]
    assert flat[0].decomposition_hints == original.decomposition_hints


@given(model=_hint_models(), offset=st.integers(min_value=1, max_value=10))
def test_flattened_shifts_hint_detector_ids_by_scope_offset(model, offset):
    """Component detector IDs shift by the same scope offset as merged IDs;
    observable IDs are never shifted. Uses count=2 so iteration 1 exercises
    the k*stride offset term."""
    block = RepeatBlock(
        body=tuple(model.error_mechanisms),
        count=2,
        detector_offset_per_iteration=offset,
        absolute_start_offset=0,
    )
    shifted = ErrorModel(
        detectors=model.detectors,
        observables=model.observables,
        error_mechanisms=[block],
    )
    flat = shifted.flattened()
    assert len(flat) == 2
    mech = model.error_mechanisms[0]
    for k in range(2):
        scope_offset = k * offset
        expected_hints = tuple(
            (
                frozenset(d + scope_offset for d in cdets),
                cobs,
            )
            for cdets, cobs in mech.decomposition_hints
        )
        assert flat[k].decomposition_hints == expected_hints
        assert flat[k].detectors == frozenset(d + scope_offset for d in mech.detectors)


@given(model=_hint_models())
def test_merged_signature_is_xor_fold_of_component_signatures(model):
    """The merged signature equals the XOR fold of component signatures —
    this is exactly the stim semantic the frontend must preserve."""
    mech = model.error_mechanisms[0]
    merged_dets: set[int] = set()
    merged_obs: set[int] = set()
    for cdets, cobs in mech.decomposition_hints:
        merged_dets ^= set(cdets)
        merged_obs ^= set(cobs)
    assert mech.detectors == frozenset(merged_dets)
    assert mech.observables == frozenset(merged_obs)


def test_flattened_distribution_with_mixed_content():
    """flattened() correctly handles a mix of mechanisms and repeat blocks."""
    m1 = ErrorMechanism(
        probability=0.1, detectors=frozenset({0}), observables=frozenset()
    )
    m2 = ErrorMechanism(
        probability=0.2, detectors=frozenset({1}), observables=frozenset()
    )
    m3 = ErrorMechanism(
        probability=0.3, detectors=frozenset({2}), observables=frozenset()
    )

    block = RepeatBlock(body=(m2,), count=2)

    model = ErrorModel(
        detectors={0, 1, 2},
        observables=set(),
        error_mechanisms=[m1, block, m3],
    )
    flat = model.flattened()
    # Expected: m1, m2, m2 (from block), m3
    assert len(flat) == 4
    assert flat[0] == m1
    assert flat[1] == m2
    assert flat[2] == m2
    assert flat[3] == m3


# ---------------------------------------------------------------------------
# detector_coords dimensionality
# ---------------------------------------------------------------------------


def test_coord_dimensionality_uniform_2d_passes():
    """Uniform 2-coord (spatial-only) detectors validate without error."""
    model = ErrorModel(
        detectors={0, 1},
        observables=set(),
        error_mechanisms=[],
        detector_coords={0: (0.0, 0.0), 1: (1.0, 0.0)},
    )
    model._validate_tree()  # must not raise


def test_coord_dimensionality_uniform_3d_passes():
    """Uniform 3-coord (spacetime) detectors validate without error."""
    model = ErrorModel(
        detectors={0, 1},
        observables=set(),
        error_mechanisms=[],
        detector_coords={0: (0.0, 0.0, 1.0), 1: (1.0, 0.0, 1.0)},
    )
    model._validate_tree()  # must not raise


def test_coord_dimensionality_empty_passes():
    """A model with no coordinates validates without error."""
    model = ErrorModel(detectors=set(), observables=set(), error_mechanisms=[])
    model._validate_tree()  # must not raise


def test_coord_dimensionality_mixed_is_accepted():
    """Stim-valid mixed-dimensional detector coordinates remain lintable."""
    model = ErrorModel(
        detectors={0, 1},
        observables=set(),
        error_mechanisms=[],
        detector_coords={0: (0.0, 0.0), 1: (0.0, 0.0, 1.0)},
    )
    model._validate_tree()
    assert model.flattened() == []


# ---------------------------------------------------------------------------
# Validation error paths
# ---------------------------------------------------------------------------


def test_model_rejects_non_numeric_probability():
    """ErrorMechanism.probability must be numeric; a string is rejected by
    _validate_tree (catches the uncovered TypeError path)."""
    mech = ErrorMechanism("0.1", frozenset({0}), frozenset())
    model = ErrorModel(detectors={0}, observables=set(), error_mechanisms=[mech])
    with pytest.raises(TypeError, match="probability must be numeric"):
        model._validate_tree()


def test_model_rejects_malformed_repeated_target_label():
    mech = ErrorMechanism(0.1, frozenset(), frozenset(), repeated_targets=("Dx",))
    model = ErrorModel(detectors=set(), observables=set(), error_mechanisms=[mech])
    with pytest.raises(ValueError, match="must be a D<n> or L<n> target label"):
        model._validate_tree()


def test_model_rejects_non_tuple_decomposition_hints():
    """decomposition_hints must be a tuple (catches the uncovered TypeError)."""
    mech = ErrorMechanism(0.1, frozenset({0}), frozenset(), decomposition_hints="nope")
    model = ErrorModel(detectors={0}, observables=set(), error_mechanisms=[mech])
    with pytest.raises(TypeError, match="decomposition_hints must be a tuple"):
        model._validate_tree()


def test_model_rejects_non_tuple_body():
    """RepeatBlock.body must be a tuple (catches the uncovered TypeError)."""
    block = RepeatBlock(
        body=[ErrorMechanism(0.1, frozenset({0}), frozenset())], count=2
    )
    model = ErrorModel(detectors={0}, observables=set(), error_mechanisms=[block])
    with pytest.raises(TypeError, match="body must be a tuple"):
        model._validate_tree()


def test_model_rejects_non_list_error_mechanisms():
    """error_mechanisms must be a list (catches the uncovered TypeError)."""
    mech = ErrorMechanism(0.1, frozenset({0}), frozenset())
    model = ErrorModel(detectors={0}, observables=set(), error_mechanisms=(mech,))
    with pytest.raises(TypeError, match="error_mechanisms must be a list"):
        model._validate_tree()


def test_model_rejects_boolean_probability():
    """bool is not a valid probability (must be rejected, not treated as 0/1)."""
    mech = ErrorMechanism(True, frozenset({0}), frozenset())
    model = ErrorModel(detectors={0}, observables=set(), error_mechanisms=[mech])
    with pytest.raises(TypeError, match="probability must be numeric"):
        model._validate_tree()


def test_model_rejects_boolean_detector_id():
    """bool is not a valid detector ID (must be rejected, not treated as 0/1)."""
    mech = ErrorMechanism(0.1, frozenset({True}), frozenset())
    model = ErrorModel(detectors={0}, observables=set(), error_mechanisms=[mech])
    with pytest.raises(TypeError, match="detector ID must be an exact integer"):
        model._validate_tree()


def test_model_rejects_negative_detector_id():
    """Negative detector IDs are rejected by validation."""
    mech = ErrorMechanism(0.1, frozenset({-1}), frozenset())
    model = ErrorModel(detectors={0}, observables=set(), error_mechanisms=[mech])
    with pytest.raises(ValueError, match="detector ID must be non-negative"):
        model._validate_tree()


def test_model_rejects_negative_repeat_count():
    """A negative repeat count is rejected."""
    block = RepeatBlock((ErrorMechanism(0.1, frozenset({0}), frozenset()),), count=-1)
    model = ErrorModel(detectors={0}, observables=set(), error_mechanisms=[block])
    with pytest.raises(ValueError, match="count must be non-negative"):
        model._validate_tree()


def test_model_rejects_boolean_repeat_count():
    """bool is not a valid repeat count."""
    block = RepeatBlock((ErrorMechanism(0.1, frozenset({0}), frozenset()),), count=True)
    model = ErrorModel(detectors={0}, observables=set(), error_mechanisms=[block])
    with pytest.raises(TypeError, match="count must be an exact integer"):
        model._validate_tree()


def test_model_rejects_non_mechanism_non_block_item():
    """An item that is neither ErrorMechanism nor RepeatBlock is rejected."""
    model = ErrorModel(detectors=set(), observables=set(), error_mechanisms=["junk"])
    with pytest.raises(TypeError, match="must be an ErrorMechanism or RepeatBlock"):
        model._validate_tree()


def test_progression_ids_count_zero_does_not_validate_endpoints():
    """validate_progression_ids with count==0 must not validate the end
    endpoint (catches the uncovered early-return path)."""
    from emlint.model import validate_progression_ids

    # start would make the end negative, but count==0 means no end exists.
    validate_progression_ids({0}, start=-5, stride=2, count=0, label="x")  # no raise


def test_error_mechanism_shifted_translates_all_detector_fields():
    mech = ErrorMechanism(
        probability=0.01,
        detectors=frozenset({1, 2}),
        observables=frozenset({0}),
        decomposition_hints=(
            (frozenset({1}), frozenset()),
            (frozenset({2}), frozenset({0})),
        ),
        repeated_targets=("D1", "L0"),
        component_detector_target_counts=(1, 1),
    )
    assert mech.shifted(0) is mech
    shifted = mech.shifted(10)
    assert shifted.detectors == frozenset({11, 12})
    assert shifted.observables == frozenset({0})
    assert shifted.decomposition_hints == (
        (frozenset({11}), frozenset()),
        (frozenset({12}), frozenset({0})),
    )
    assert shifted.repeated_targets == ("D11", "L0")
    assert shifted.component_detector_target_counts == (1, 1)


def test_model_rejects_non_mapping_channel_spec():
    model = ErrorModel(
        detectors=set(),
        observables=set(),
        error_mechanisms=[],
        channel_spec="not-a-mapping",  # type: ignore[arg-type]
    )
    with pytest.raises(TypeError, match="channel_spec must be a mapping"):
        model._validate_tree()


@pytest.mark.parametrize(
    ("bad_rates", "error", "match"),
    [
        ("0.01", TypeError, "allowed_rates must be a collection"),
        ({"p": 0.01}, TypeError, "allowed_rates must be a collection"),
        (iter([0.01]), TypeError, "allowed_rates must be a collection"),
        ([True], TypeError, r"allowed_rates\[0\] must be a real number"),
        ([0.01, "0.02"], TypeError, r"allowed_rates\[1\] must be a real number"),
        ([-0.1], ValueError, r"allowed_rates\[0\] must be finite and non-negative"),
        ([float("nan")], ValueError, "must be finite and non-negative"),
        ([float("inf")], ValueError, "must be finite and non-negative"),
        ([10**400], ValueError, "too large to be a rate"),
    ],
)
def test_model_rejects_invalid_allowed_rates(bad_rates, error, match):
    model = ErrorModel(
        detectors=set(),
        observables=set(),
        error_mechanisms=[],
        allowed_rates=bad_rates,
    )
    with pytest.raises(error, match=match):
        model._validate_tree()


def test_model_accepts_numpy_allowed_rates():
    import numpy as np

    model = ErrorModel(
        detectors=set(),
        observables=set(),
        error_mechanisms=[],
        allowed_rates=np.array([1e-3, 2e-3], dtype=np.float32),  # type: ignore[arg-type]
    )
    model._validate_tree()  # no raise


@pytest.mark.parametrize(
    ("context", "match"),
    [
        ({"channel_spec": "bad"}, r"channel_spec must be a mapping.*tool\.emlint"),
        ({"allowed_rates": [-0.5]}, "must be finite and non-negative"),
        ({"allowed_rates": [10**400]}, "too large to be a rate"),
        ({"allowed_rates": "0.001,abc"}, "comma-separated numbers"),
        ({"allowed_rates": 0.001}, "allowed_rates must be a collection"),
    ],
)
def test_check_rejects_invalid_rate_context_with_value_error(context, match):
    import emlint

    with pytest.raises(ValueError, match=match):
        emlint.check("error(0.01) D0\n", context=context)


def _allowed_rates_seen_by_checks(rates: object) -> list[float]:
    import emlint
    from emlint.report import PropertyResult

    seen: dict[str, object] = {}

    def probe(model):
        seen["rates"] = model.allowed_rates
        return PropertyResult(name="probe", passed=True, severity="warning", message="")

    emlint.check(
        "error(0.01) D0\n", checks={"probe": probe}, context={"allowed_rates": rates}
    )
    return list(seen["rates"])  # type: ignore[call-overload]


@pytest.mark.parametrize(
    "rates",
    ["0.001,0.002", " 0.001 , 0.002 ", [0.001, 0.002], (0.001, 0.002)],
)
def test_check_normalizes_allowed_rates_context(rates):
    assert _allowed_rates_seen_by_checks(rates) == [0.001, 0.002]


def test_check_accepts_numpy_allowed_rates_context():
    import numpy as np

    rates = np.array([1, 2], dtype=np.int64)
    assert _allowed_rates_seen_by_checks(rates) == [1.0, 2.0]
