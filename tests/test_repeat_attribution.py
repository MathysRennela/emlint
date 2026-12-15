"""Tests for REPEAT block path and iteration witness attribution."""

from __future__ import annotations

import random

import pytest
import stim
from hypothesis import given
import hypothesis.strategies as st

from emlint.checks import (
    check_correctability,
    check_detectability,
    check_distance,
    check_duplicates,
    check_high_probability_mechanisms,
    check_mechanism_arity,
    check_mechanism_time_span,
    check_null_mechanism,
    check_probability_bounds,
)
from emlint.checks._repeat import (
    RepeatLocation,
    build_repeat_index,
    locate_flat_mechanism,
)
from emlint.frontends import from_stim_dem
from emlint.model import ErrorMechanism, ErrorModel, RepeatBlock
from helpers import assert_failed


def _explicit_expansion_locations(
    items: (
        list[ErrorMechanism | RepeatBlock] | tuple[ErrorMechanism | RepeatBlock, ...]
    ),
    block_path: tuple[int, ...] = (),
    iteration: tuple[int, ...] = (),
) -> list[RepeatLocation]:
    """Reference oracle: walk every iteration explicitly to list RepeatLocations."""
    out: list[RepeatLocation] = []
    repeat_idx = 0
    for item in items:
        if isinstance(item, ErrorMechanism):
            out.append(RepeatLocation(block_path=block_path, iteration=iteration))
        elif isinstance(item, RepeatBlock):
            b_idx = repeat_idx
            repeat_idx += 1
            for k in range(item.count):
                out.extend(
                    _explicit_expansion_locations(
                        item.body,
                        block_path + (b_idx,),
                        iteration + (k,),
                    )
                )
    return out


def _random_tree(
    rng: random.Random, depth: int = 0
) -> list[ErrorMechanism | RepeatBlock]:
    items: list[ErrorMechanism | RepeatBlock] = []
    n_items = rng.randint(0, 4)
    for _ in range(n_items):
        if depth < 3 and rng.random() < 0.45:
            body = tuple(_random_tree(rng, depth + 1))
            count = rng.choice([0, 1, 2, 3, 4])
            items.append(
                RepeatBlock(
                    body=body,
                    count=count,
                    detector_offset_per_iteration=0,
                    absolute_start_offset=0,
                )
            )
        else:
            items.append(ErrorMechanism(0.01, frozenset({0}), frozenset()))
    return items


# ---------------------------------------------------------------------------
# Core helper: locate_flat_mechanism / RepeatIndex
# ---------------------------------------------------------------------------


def test_locate_flat_mechanism_toy_repeat_5_and_boundaries() -> None:
    """Mechanisms before, inside REPEAT 5, and after map to exact locations."""
    before = ErrorMechanism(0.01, frozenset({0}), frozenset())
    m0 = ErrorMechanism(0.01, frozenset({1}), frozenset())
    m1 = ErrorMechanism(0.01, frozenset({2}), frozenset())
    after = ErrorMechanism(0.01, frozenset({20}), frozenset())
    block = RepeatBlock(
        body=(m0, m1),
        count=5,
        detector_offset_per_iteration=2,
        absolute_start_offset=0,
    )
    model = ErrorModel(
        detectors=set(range(25)),
        observables=set(),
        error_mechanisms=[before, block, after],
    )
    idx = build_repeat_index(model)
    assert idx.total_mechanisms == 1 + 5 * 2 + 1
    assert idx.locate(0) == RepeatLocation(block_path=(), iteration=())
    for k in range(5):
        assert idx.locate(1 + 2 * k) == RepeatLocation(block_path=(0,), iteration=(k,))
        assert idx.locate(1 + 2 * k + 1) == RepeatLocation(
            block_path=(0,), iteration=(k,)
        )
    assert locate_flat_mechanism(model, 11) == RepeatLocation(
        block_path=(), iteration=()
    )
    with pytest.raises(IndexError):
        idx.locate(-1)
    with pytest.raises(IndexError):
        idx.locate(12)
    with pytest.raises(IndexError):
        idx.locate(True)


def test_locate_flat_mechanism_matches_explicit_expansion_on_random_trees() -> None:
    """Compare O(depth) helper against explicit tree expansion on 250 random trees."""
    rng = random.Random(270)
    total_checked = 0
    for _ in range(250):
        tree = _random_tree(rng)
        model = ErrorModel(detectors={0}, observables=set(), error_mechanisms=tree)
        expected = _explicit_expansion_locations(tree)
        idx = build_repeat_index(model)
        assert idx.total_mechanisms == len(expected)
        for flat_i, want in enumerate(expected):
            got = idx.locate(flat_i)
            assert got == want, (flat_i, got, want)
            total_checked += 1
    assert total_checked > 500


def test_locate_flat_mechanism_is_o_depth_on_huge_nested_repeats() -> None:
    """Cost depends on nesting depth, not on repeat counts (10^12 total instances)."""
    leaf_a = ErrorMechanism(0.01, frozenset({0}), frozenset())
    leaf_b = ErrorMechanism(0.02, frozenset({0}), frozenset())
    inner = RepeatBlock(
        body=(leaf_a, leaf_b),
        count=10**6,
        detector_offset_per_iteration=0,
        absolute_start_offset=0,
    )
    outer = RepeatBlock(
        body=(inner,),
        count=10**6,
        detector_offset_per_iteration=0,
        absolute_start_offset=0,
    )
    model = ErrorModel(
        detectors={0},
        observables=set(),
        error_mechanisms=[leaf_a, outer, leaf_b],
    )
    idx = build_repeat_index(model)
    assert idx.total_mechanisms == 2 + 2 * 10**12
    # Target outer iter 543210, inner iter 987654, second leaf.
    target_flat = 1 + (543210 * (2 * 10**6)) + (987654 * 2) + 1
    assert idx.locate(target_flat) == RepeatLocation(
        block_path=(0, 0), iteration=(543210, 987654)
    )
    assert idx.locate(idx.total_mechanisms - 1) == RepeatLocation(
        block_path=(), iteration=()
    )


# ---------------------------------------------------------------------------
# Per-check witness attribution inside REPEAT 5 vs flat models
# ---------------------------------------------------------------------------


def test_toy_repeat_5_checks_report_block_path_and_iteration() -> None:
    """Every witness-reporting check names block path and iteration inside REPEAT 5."""
    # detectability
    det_dem = from_stim_dem(
        stim.DetectorErrorModel("repeat 5 {\n  error(0.01) L0\n}\n")
    )
    r = assert_failed(check_detectability(det_dem))
    assert "REPEAT[0] iter 0" in r.counter_example
    assert r.counter_example_data["repeat_locations"] == [
        {"block_path": [0], "iteration": [0]}
    ]

    # null_mechanism
    null_dem = from_stim_dem(stim.DetectorErrorModel("repeat 5 {\n  error(0.01)\n}\n"))
    r = assert_failed(check_null_mechanism(null_dem))
    assert "REPEAT[0] iter 0" in r.counter_example
    assert r.counter_example_data["repeat_locations"] == [
        {"block_path": [0], "iteration": [0]}
    ]

    # probability_bounds
    prob_dem = ErrorModel(
        detectors={0},
        observables=set(),
        error_mechanisms=[
            RepeatBlock(
                body=(ErrorMechanism(0.0, frozenset({0}), frozenset()),),
                count=5,
                detector_offset_per_iteration=0,
            )
        ],
    )
    r = assert_failed(check_probability_bounds(prob_dem))
    assert "REPEAT[0] iter 0" in r.counter_example
    assert r.counter_example_data["repeat_locations"] == [
        {"block_path": [0], "iteration": [0]}
    ]

    # high_probability_mechanisms
    hi_dem = from_stim_dem(
        stim.DetectorErrorModel("repeat 5 {\n  error(0.4) D0\n  shift_detectors 1\n}\n")
    )
    r = assert_failed(check_high_probability_mechanisms(hi_dem))
    assert "REPEAT[0] iter 0" in r.counter_example
    assert r.counter_example_data["repeat_locations"][0] == {
        "block_path": [0],
        "iteration": [0],
    }

    # mechanism_arity
    arity_dem = from_stim_dem(
        stim.DetectorErrorModel(
            "repeat 5 {\n  error(0.01) D0 D1 D2\n  shift_detectors 3\n}\n"
        )
    )
    r = assert_failed(check_mechanism_arity(arity_dem))
    assert "REPEAT[0] iter 0" in r.counter_example
    assert r.counter_example_data["repeat_locations"] == [
        {"block_path": [0], "iteration": [0]}
    ]

    # duplicates (top-level D2 collides with iteration 2 of REPEAT 5)
    dup_dem = from_stim_dem(
        stim.DetectorErrorModel(
            "error(0.02) D2\nrepeat 5 {\n  error(0.01) D0\n  shift_detectors 1\n}\n"
        )
    )
    r = assert_failed(check_duplicates(dup_dem))
    assert "REPEAT[0] iter 2" in r.counter_example
    assert "top-level" in r.counter_example
    assert {"block_path": [0], "iteration": [2]} in r.counter_example_data[
        "repeat_locations"
    ]

    # correctability (top-level D3 collides with iteration 3 of REPEAT 5)
    corr_dem = from_stim_dem(
        stim.DetectorErrorModel(
            "error(0.02) D3\nrepeat 5 {\n  error(0.01) D0 L0\n  shift_detectors 1\n}\n"
        )
    )
    r = assert_failed(check_correctability(corr_dem))
    assert "[REPEAT[0] iter 3]" in r.counter_example
    assert "[top-level]" in r.counter_example
    assert "(block ()" not in r.counter_example
    witnesses = r.counter_example_data["conflicts"][0]["witnesses"]
    assert any(w["block_path"] == [0] and w["iteration"] == [3] for w in witnesses)
    assert any(w["block_path"] == [] and w["iteration"] == [] for w in witnesses)

    # mechanism_time_span
    span_dem = from_stim_dem(
        stim.DetectorErrorModel(
            "\n".join(f"detector(0, 0, {t}) D{t}" for t in range(10))
            + "\nrepeat 5 {\n  error(0.01) D1 D4\n  shift_detectors 1\n}\n"
        )
    )
    r = assert_failed(check_mechanism_time_span(span_dem, round_axis=-1))
    assert "REPEAT[0] iter 0" in r.counter_example
    assert {"block_path": [0], "iteration": [0]} in r.counter_example_data[
        "repeat_locations"
    ]

    # distance (weight-2 logical formed by top-level D2 L0 + iter 2 inside REPEAT 5)
    dist_dem = from_stim_dem(
        stim.DetectorErrorModel(
            "error(0.01) D2 L0\nrepeat 5 {\n  error(0.01) D0\n  shift_detectors 1\n}\n"
        )
    )
    r = assert_failed(check_distance(dist_dem, expected_distance=3))
    assert "REPEAT[0] iter 2" in r.counter_example
    assert "top-level" in r.counter_example
    assert r.counter_example_data["witness_repeat_locations"] == [
        {"block_path": [], "iteration": []},
        {"block_path": [0], "iteration": [2]},
    ]


# ---------------------------------------------------------------------------
# Passing cases (flat models emit no repeat attribution)
# ---------------------------------------------------------------------------


def test_flat_models_without_repeat_produce_no_attribution() -> None:
    """Acceptance criterion 3: models without REPEAT emit no repeat attribution."""
    r_det = assert_failed(
        check_detectability(from_stim_dem(stim.DetectorErrorModel("error(0.01) L0\n")))
    )
    assert "REPEAT" not in r_det.counter_example
    assert "top-level" not in r_det.counter_example
    assert "repeat_locations" not in r_det.counter_example_data

    r_null = assert_failed(
        check_null_mechanism(from_stim_dem(stim.DetectorErrorModel("error(0.01)\n")))
    )
    assert "REPEAT" not in r_null.counter_example
    assert "repeat_locations" not in r_null.counter_example_data

    r_prob = assert_failed(
        check_probability_bounds(
            from_stim_dem(stim.DetectorErrorModel("error(0.0) D0\n"))
        )
    )
    assert "REPEAT" not in r_prob.counter_example
    assert "repeat_locations" not in r_prob.counter_example_data

    r_hi = assert_failed(
        check_high_probability_mechanisms(
            from_stim_dem(stim.DetectorErrorModel("error(0.4) D0\n"))
        )
    )
    assert "REPEAT" not in r_hi.counter_example
    assert "repeat_locations" not in r_hi.counter_example_data

    r_arity = assert_failed(
        check_mechanism_arity(
            from_stim_dem(stim.DetectorErrorModel("error(0.01) D0 D1 D2\n"))
        )
    )
    assert "REPEAT" not in r_arity.counter_example
    assert "repeat_locations" not in r_arity.counter_example_data

    r_dup = assert_failed(
        check_duplicates(
            from_stim_dem(stim.DetectorErrorModel("error(0.01) D0\nerror(0.02) D0\n"))
        )
    )
    assert "REPEAT" not in r_dup.counter_example
    assert "repeat_locations" not in r_dup.counter_example_data

    r_span = assert_failed(
        check_mechanism_time_span(
            from_stim_dem(
                stim.DetectorErrorModel(
                    "detector(0, 0, 0) D0\ndetector(0, 0, 4) D1\nerror(0.01) D0 D1\n"
                )
            ),
            round_axis=-1,
        )
    )
    assert "REPEAT" not in r_span.counter_example
    assert "repeat_locations" not in r_span.counter_example_data

    r_dist = assert_failed(
        check_distance(
            from_stim_dem(
                stim.DetectorErrorModel("error(0.01) D0\nerror(0.01) D0 L0\n")
            ),
            expected_distance=3,
        )
    )
    assert "locations:" not in r_dist.counter_example
    assert "witness_repeat_locations" not in r_dist.counter_example_data

    r_corr = assert_failed(
        check_correctability(
            from_stim_dem(
                stim.DetectorErrorModel("error(0.01) D0 L0\nerror(0.01) D0\n")
            )
        )
    )
    assert "REPEAT" not in r_corr.counter_example
    for w in r_corr.counter_example_data["conflicts"][0]["witnesses"]:
        assert "block_path" not in w


# ---------------------------------------------------------------------------
# Failing cases & regression tests for attribution soundness/scaling
# ---------------------------------------------------------------------------


def test_high_probability_attributes_out_of_domain_and_ignores_dead_lines() -> None:
    """Out-of-domain templates and dead/cancelled lines must never misattribute witnesses."""
    # Scenario A: low-rate top-level D0 must not be blamed for REPEAT[0] error(0.8) D0.
    m_a = from_stim_dem(
        stim.DetectorErrorModel("error(0.001) D0\nrepeat 5 {\n  error(0.8) D0\n}\n")
    )
    r_a = assert_failed(check_high_probability_mechanisms(m_a))
    assert "[REPEAT[0] iter 0]" in r_a.counter_example
    assert "[top-level]" not in r_a.counter_example
    assert r_a.counter_example_data["repeat_locations"] == [
        {"block_path": [0], "iteration": [0]}
    ]

    # Scenario B: two out-of-domain blocks sharing signature keep distinct block paths.
    m_b = from_stim_dem(
        stim.DetectorErrorModel(
            "repeat 5 {\n  error(0.8) D0\n}\nrepeat 5 {\n  error(0.9) D0\n}\n"
        )
    )
    r_b = assert_failed(check_high_probability_mechanisms(m_b))
    assert "error(0.9) D0 [REPEAT[1] iter 0]" in r_b.counter_example
    assert r_b.counter_example_data["repeat_locations"] == [
        {"block_path": [1], "iteration": [0]},
        {"block_path": [0], "iteration": [0]},
    ]

    # Scenario C: dead p=0 and cancelled p=1 pair at top level must not shadow REPEAT[0].
    m_c = from_stim_dem(
        stim.DetectorErrorModel(
            "error(0.0) D0\nerror(1.0) D0\nerror(1.0) D0\n"
            "repeat 5 {\n  error(0.4) D0\n  shift_detectors 1\n}\n"
        )
    )
    r_c = assert_failed(check_high_probability_mechanisms(m_c))
    assert "[REPEAT[0] iter 0]" in r_c.counter_example
    assert r_c.counter_example_data["repeat_locations"][0] == {
        "block_path": [0],
        "iteration": [0],
    }

    # Coin flip inside REPEAT[0] not shadowed by cancelled p=1 pair at top level.
    m_coin = from_stim_dem(
        stim.DetectorErrorModel(
            "error(1.0) D0\nerror(1.0) D0\n"
            "repeat 5 {\n  error(0.5) D0\n  shift_detectors 1\n}\n"
        )
    )
    r_coin = assert_failed(check_high_probability_mechanisms(m_coin))
    assert "[REPEAT[0] iter 0]" in r_coin.counter_example
    assert r_coin.counter_example_data["coin_flip_repeat_locations"][0] == {
        "block_path": [0],
        "iteration": [0],
    }


def test_correctability_ignores_dead_and_cancelled_rate_one_lines_and_tracks_truncation() -> (
    None
):
    """Dead p=0 and cancelled p=1 lines in REPEAT must not shadow live witnesses."""
    m_zero = from_stim_dem(
        stim.DetectorErrorModel(
            "repeat 10 {\n  error(0.0) D0 L0\n}\n"
            "error(0.01) D0 L0\nerror(0.01) D0 L1\n"
        )
    )
    r_zero = assert_failed(check_correctability(m_zero))
    witnesses = r_zero.counter_example_data["conflicts"][0]["witnesses"]
    assert {w["mechanism"] for w in witnesses} == {
        "error(0.01) D0 L0",
        "error(0.01) D0 L1",
    }
    assert all(w["block_path"] == [] and w["iteration"] == [] for w in witnesses)

    m_cancel = from_stim_dem(
        stim.DetectorErrorModel(
            "repeat 10 {\n  error(1.0) D0 L0\n}\n"
            "error(0.01) D0 L0\nerror(0.01) D0 L1\n"
        )
    )
    r_cancel = assert_failed(check_correctability(m_cancel))
    witnesses_c = r_cancel.counter_example_data["conflicts"][0]["witnesses"]
    assert {w["mechanism"] for w in witnesses_c} == {
        "error(0.01) D0 L0",
        "error(0.01) D0 L1",
    }

    # Per-signature witness truncation sets witnesses_truncated=True.
    m_trunc = from_stim_dem(
        stim.DetectorErrorModel(
            "repeat 5 {\n  error(0.01) D0 L0\n}\nerror(0.01) D0 L1\n"
        )
    )
    r_trunc = assert_failed(check_correctability(m_trunc, max_shown=2))
    assert r_trunc.counter_example_data["witnesses_truncated"] is True


def test_probability_bounds_preserves_deterministic_locations_with_out_of_range() -> (
    None
):
    """Combined out-of-range + p=1 preserves both repeat_locations and deterministic_repeat_locations."""
    m = from_stim_dem(
        stim.DetectorErrorModel(
            "repeat 5 {\n  error(0.0) D0\n}\nrepeat 5 {\n  error(1.0) D1\n}\n"
        )
    )
    r = assert_failed(check_probability_bounds(m))
    assert r.severity == "error"
    assert r.counter_example_data["repeat_locations"] == [
        {"block_path": [0], "iteration": [0]}
    ]
    assert r.counter_example_data["deterministic_repeat_locations"] == [
        {"block_path": [1], "iteration": [0]}
    ]


def test_duplicates_attaches_per_group_and_repeated_target_locations() -> None:
    """Each duplicate group carries its own repeat_locations and repeated targets stay separate."""
    body_lines = "\n".join(f"  error(0.01) D{i}\n  error(0.02) D{i}" for i in range(12))
    m = from_stim_dem(
        stim.DetectorErrorModel(
            f"repeat 2 {{\n{body_lines}\n  error(0.01) D20 D20 D21\n  shift_detectors 30\n}}\n"
        )
    )
    r = assert_failed(check_duplicates(m, max_shown=3))
    groups = r.counter_example_data["groups"]
    assert len(groups) == 12
    assert all("repeat_locations" in g and g["repeat_locations"] for g in groups)
    assert r.counter_example_data["repeated_target_repeat_locations"] == [
        {"block_path": [0], "iteration": [0]}
    ]


def test_distance_attribution_survives_preceding_zero_probability_mechanism() -> None:
    """Dropping p=0 mechanisms inside distance search must not shift witness_repeat_locations."""
    m = from_stim_dem(
        stim.DetectorErrorModel(
            "error(0.0) D9\n"
            "error(0.01) D2 L0\n"
            "repeat 5 {\n  error(0.0) D8\n  error(0.01) D0\n  shift_detectors 1\n}\n"
        )
    )
    r = assert_failed(check_distance(m, expected_distance=3))
    assert r.counter_example_data["witness_repeat_locations"] == [
        {"block_path": [], "iteration": []},
        {"block_path": [0], "iteration": [2]},
    ]
    assert "[locations: top-level, REPEAT[0] iter 2]" in r.counter_example


def test_nested_solve_template_iterations_is_independent_of_outer_repeat_count() -> (
    None
):
    """Nested REPEAT 10^6 must solve in O(depth), not O(outer count)."""
    import time
    from emlint.checks._repeat import _locate_signature_locations

    huge_nested = ErrorModel(
        detectors={0, 9_999_998},
        observables=set(),
        error_mechanisms=[
            RepeatBlock(
                body=(
                    RepeatBlock(
                        body=(ErrorMechanism(0.01, frozenset({0}), frozenset()),),
                        count=5,
                        detector_offset_per_iteration=2,
                        absolute_start_offset=0,
                    ),
                ),
                count=1_000_000,
                detector_offset_per_iteration=10,
                absolute_start_offset=0,
            )
        ],
    )
    t0 = time.perf_counter()
    found = _locate_signature_locations(
        huge_nested, [(frozenset({9_999_994}), frozenset())], max_per_signature=1
    )
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.2
    assert found[(frozenset({9_999_994}), frozenset())][0][1] == RepeatLocation(
        block_path=(0, 0), iteration=(999_999, 2)
    )

    # Zero-stride outer 10^6 with unreachable odd target must also finish immediately.
    unreachable_zero = ErrorModel(
        detectors=set(range(10)),
        observables=set(),
        error_mechanisms=[
            RepeatBlock(
                body=(
                    RepeatBlock(
                        body=(ErrorMechanism(0.01, frozenset({0}), frozenset()),),
                        count=5,
                        detector_offset_per_iteration=2,
                        absolute_start_offset=0,
                    ),
                ),
                count=1_000_000,
                detector_offset_per_iteration=0,
                absolute_start_offset=0,
            )
        ],
    )
    t1 = time.perf_counter()
    miss = _locate_signature_locations(
        unreachable_zero, [(frozenset({1}), frozenset())], max_per_signature=1
    )
    assert time.perf_counter() - t1 < 0.2
    assert miss == {}


# ---------------------------------------------------------------------------
# Hypothesis: property-based tests
# ---------------------------------------------------------------------------


@given(
    pre=st.integers(0, 3),
    outer_count=st.integers(0, 4),
    inner_count=st.integers(0, 4),
    inner_mechs=st.integers(0, 3),
    post=st.integers(0, 3),
)
def test_hypothesis_repeat_index_matches_explicit_expansion(
    pre: int,
    outer_count: int,
    inner_count: int,
    inner_mechs: int,
    post: int,
) -> None:
    """RepeatIndex.locate agrees with explicit expansion for every flat index."""
    items: list[ErrorMechanism | RepeatBlock] = [
        ErrorMechanism(0.01, frozenset({0}), frozenset()) for _ in range(pre)
    ]
    inner = RepeatBlock(
        body=tuple(
            ErrorMechanism(0.01, frozenset({0}), frozenset())
            for _ in range(inner_mechs)
        ),
        count=inner_count,
        detector_offset_per_iteration=1,
        absolute_start_offset=0,
    )
    outer = RepeatBlock(
        body=(inner,),
        count=outer_count,
        detector_offset_per_iteration=max(1, inner_count),
        absolute_start_offset=0,
    )
    items.append(outer)
    items.extend(ErrorMechanism(0.01, frozenset({0}), frozenset()) for _ in range(post))
    model = ErrorModel(
        detectors=set(range(50)), observables=set(), error_mechanisms=items
    )
    expected = _explicit_expansion_locations(items)
    idx = build_repeat_index(model)
    assert idx.total_mechanisms == len(expected)
    for flat_i, exp_loc in enumerate(expected):
        assert idx.locate(flat_i) == exp_loc
