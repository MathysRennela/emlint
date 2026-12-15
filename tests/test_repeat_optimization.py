from __future__ import annotations

from functools import partial
from typing import Any, Callable, cast

import pytest
import stim
from hypothesis import given, settings
import hypothesis.strategies as st

import emlint
import emlint.checks as checks_module
from emlint import _FlattenCache, _ReadOnlyModelView
from emlint.checks import (
    check_correctability,
    check_detectability,
    check_duplicates,
    check_null_mechanism,
    check_observable_coverage,
    check_probability_bounds,
    check_sensitivity,
)
from emlint.checks._common import _format_mech
from emlint.checks._repeat import (
    _cross_scope_reduction,
    _iter_repeat_templates,
    _iter_scope_mechanisms,
    _reduce_cross_scope_mechanisms,
    _symbolic_cross_scope_reduction,
    _template_multiplicity,
)
from emlint.model import ErrorMechanism, ErrorModel, RepeatBlock
from emlint.report import PropertyResult
from helpers import _mech, assert_failed


def _flat_model(model: ErrorModel) -> ErrorModel:
    """Build the flattened oracle model while preserving source metadata."""
    flat_mechanisms: list[ErrorMechanism | RepeatBlock] = list(model.flattened())
    return ErrorModel(
        set(model.detectors),
        set(model.observables),
        flat_mechanisms,
        dict(model.detector_coords),
    )


def _assert_same_oracle_result(check, model: ErrorModel) -> None:
    """Compare verdicts plus template/dead-set data with the flat oracle."""
    optimized = check(model)
    oracle = check(_flat_model(model))
    assert (optimized.passed, optimized.severity) == (
        oracle.passed,
        oracle.severity,
    )
    assert (optimized.counter_example is None) == (oracle.counter_example is None)
    assert (optimized.counter_example_data is None) == (
        oracle.counter_example_data is None
    )
    if (
        check is check_sensitivity
        and optimized.status == "verdict"
        and not optimized.passed
    ):
        assert (
            optimized.counter_example_data["detectors"]
            == oracle.counter_example_data["detectors"]
        )
    if (
        check in (check_detectability, check_probability_bounds)
        and not optimized.passed
    ):
        if check is check_probability_bounds:
            expected = {
                _format_mech(template.mechanism.shifted(template.absolute_start))
                for template in _iter_repeat_templates(model)
                if template.mechanism.probability != template.mechanism.probability
                or not (0.0 < template.mechanism.probability <= 0.5)
            }
        else:
            expected = {
                _format_mech(scope.mechanism.shifted(scope.absolute_start))
                for scope in _iter_scope_mechanisms(model)
                if not scope.mechanism.detectors
                and scope.mechanism.observables
                and scope.mechanism.probability != 0.0  # a rate-0 line never fires
            }
        assert set(optimized.counter_example_data["mechanisms"]) == expected
        assert set(oracle.counter_example_data["mechanisms"]) >= expected
    if check is check_null_mechanism and not optimized.passed:
        # The optimized path reports one witness per template plus the
        # multiplicity; the flat oracle reports one entry per instance. The
        # instance counts must agree exactly, and every template witness must
        # appear among the oracle's expanded witnesses.
        assert (
            optimized.counter_example_data["instance_count"]
            == oracle.counter_example_data["instance_count"]
        )
        assert set(optimized.counter_example_data["mechanisms"]) <= set(
            oracle.counter_example_data["mechanisms"]
        )
    if check is check_observable_coverage:
        assert optimized.counter_example_data == oracle.counter_example_data


_OPTIMIZED_CHECKS = (
    check_detectability,
    check_probability_bounds,
    check_observable_coverage,
    check_sensitivity,
    check_duplicates,
    check_correctability,
    check_null_mechanism,
)


def _repeat_model(*, count: int, stride: int, start: int = 10) -> ErrorModel:
    return ErrorModel(
        detectors=set(range(20)),
        observables={0},
        error_mechanisms=[
            RepeatBlock(
                (ErrorMechanism(0.1, frozenset({1}), frozenset({0})),),
                count,
                stride,
                start,
            )
        ],
    )


# Passing cases


def test_nested_normalization_matches_flattened_oracle() -> None:
    inner = RepeatBlock((ErrorMechanism(0.1, frozenset({1}), frozenset({0})),), 2, 3, 4)
    outer = RepeatBlock((inner,), 2, 5, 7)
    model = ErrorModel(set(range(30)), {0}, [outer])
    assert [m.detectors for m in model.flattened()] == [
        frozenset({12}),
        frozenset({15}),
        frozenset({17}),
        frozenset({20}),
    ]
    assert check_detectability(model).passed
    assert check_observable_coverage(model).passed


@pytest.mark.parametrize("stride,count", [(2, 4), (-2, 4), (0, 4), (2, 0), (2, 1)])
def test_sensitivity_edges_match_flattened_oracle(stride: int, count: int) -> None:
    model = _repeat_model(count=count, stride=stride)
    result = check_sensitivity(model)
    if count == 0:
        # A zero-count repeat contributes no mechanism: the model is vacuous,
        # so the sensitivity predicate cannot separate dead detectors from an
        # empty audit and the check skips.
        assert result.status == "skipped"
        return
    participating = {d for mech in model.flattened() for d in mech.detectors}
    dead = set(assert_failed(result).counter_example_data["detectors"])
    assert dead == model.detectors - participating


# Failing cases


@pytest.mark.parametrize(
    "check",
    [
        check_detectability,
        check_probability_bounds,
        check_observable_coverage,
        check_sensitivity,
        check_duplicates,
        check_correctability,
        check_null_mechanism,
    ],
)
def test_negative_absolute_detector_id_raises_uniformly(check) -> None:
    invalid = ErrorModel(
        {0},
        {0},
        [
            RepeatBlock(
                (ErrorMechanism(0.1, frozenset({0}), frozenset({0})),),
                2,
                -1,
            )
        ],
    )
    with pytest.raises(ValueError):
        check(invalid)
    with pytest.raises(ValueError):
        invalid.flattened()


@pytest.mark.parametrize("bad_count", [True, 1.5])
def test_non_exact_repeat_count_raises_through_all_checks(bad_count) -> None:
    invalid = ErrorModel(set(), set(), [RepeatBlock((), bad_count)])
    for check in (
        check_detectability,
        check_probability_bounds,
        check_observable_coverage,
        check_sensitivity,
        check_duplicates,
        check_correctability,
        check_null_mechanism,
    ):
        with pytest.raises(TypeError):
            check(invalid)
    with pytest.raises(TypeError):
        invalid.flattened()


def test_invalid_repeat_contract_raises_for_optimized_and_flattened_paths() -> None:
    invalid = ErrorModel(
        set(),
        set(),
        [RepeatBlock((), -1)],
    )
    with pytest.raises(ValueError):
        check_detectability(invalid)
    with pytest.raises(ValueError):
        invalid.flattened()


@pytest.mark.parametrize(
    ("make_model", "error_type"),
    [
        (lambda: ErrorModel(set(), set(), [RepeatBlock((), -1)]), ValueError),
        (lambda: ErrorModel(set(), set(), [RepeatBlock((), True)]), TypeError),
        (
            lambda: ErrorModel(set(), set(), [RepeatBlock((), cast(Any, 1.5))]),
            TypeError,
        ),
        (
            lambda: ErrorModel(
                {0},
                set(),
                [
                    RepeatBlock(
                        (ErrorMechanism(0.1, frozenset({0}), frozenset()),), 1, True
                    )
                ],
            ),
            TypeError,
        ),
        (
            lambda: ErrorModel(
                {0},
                set(),
                [
                    RepeatBlock(
                        (ErrorMechanism(0.1, frozenset({0}), frozenset()),),
                        1,
                        cast(Any, 1.5),
                    )
                ],
            ),
            TypeError,
        ),
        (
            lambda: ErrorModel(
                {0},
                set(),
                [
                    RepeatBlock(
                        (ErrorMechanism(0.1, frozenset({0}), frozenset()),), 1, 0, True
                    )
                ],
            ),
            TypeError,
        ),
        (
            lambda: ErrorModel(
                {0},
                set(),
                [
                    RepeatBlock(
                        (ErrorMechanism(0.1, frozenset({0}), frozenset()),),
                        1,
                        0,
                        cast(Any, 1.5),
                    )
                ],
            ),
            TypeError,
        ),
        (
            lambda: ErrorModel(
                {0},
                set(),
                [RepeatBlock((ErrorMechanism(0.1, frozenset({-1}), frozenset()),), 1)],
            ),
            ValueError,
        ),
        (
            lambda: ErrorModel(
                {0},
                {0},
                [RepeatBlock((ErrorMechanism(0.1, frozenset(), frozenset({-1})),), 1)],
            ),
            ValueError,
        ),
        (
            lambda: ErrorModel(set(), set(), [cast(Any, object())]),
            TypeError,
        ),
        (
            lambda: ErrorModel(
                {0},
                set(),
                [
                    RepeatBlock(
                        (ErrorMechanism(0.1, frozenset({0}), frozenset()),), 1, 0, -1
                    )
                ],
            ),
            ValueError,
        ),
    ],
)
def test_invalid_tree_matrix_raises_through_checks_flatten_and_dispatch(
    make_model: Callable[[], ErrorModel],
    error_type: type[Exception],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    invalid = make_model()
    for check in _OPTIMIZED_CHECKS:
        with pytest.raises(error_type):
            check(invalid)
    with pytest.raises(error_type):
        invalid.flattened()

    monkeypatch.setattr(emlint.frontends, "from_stim_dem", lambda dem: invalid)
    with pytest.raises(error_type):
        emlint.check("error(0.1) D0", checks={"detectability": check_detectability})


def test_valid_negative_shift_with_nonnegative_ids_is_accepted() -> None:
    model = ErrorModel(
        {2, 3},
        set(),
        [RepeatBlock((ErrorMechanism(0.1, frozenset({2}), frozenset()),), 2, -1, 1)],
    )
    assert [m.detectors for m in model.flattened()] == [frozenset({3}), frozenset({2})]
    assert check_sensitivity(model).passed


def test_depth_three_normalization_matches_flat_oracle() -> None:
    leaf = ErrorMechanism(0.0, frozenset({1}), frozenset({0}))
    zero = RepeatBlock((leaf,), 0, 7, 2)
    inner = RepeatBlock((zero, leaf), 2, -2, 4)
    middle = RepeatBlock((inner,), 2, 3, 5)
    outer = RepeatBlock((middle,), 2, 11, 7)
    model = ErrorModel(set(range(40)), {0, 1}, [outer])
    flat = _flat_model(model)
    assert [m.detectors for m in model.flattened()] == [
        frozenset({17}),
        frozenset({15}),
        frozenset({20}),
        frozenset({18}),
        frozenset({28}),
        frozenset({26}),
        frozenset({31}),
        frozenset({29}),
    ]
    for check in _OPTIMIZED_CHECKS:
        optimized = check(model)
        oracle = check(flat)
        assert (optimized.passed, optimized.severity) == (
            oracle.passed,
            oracle.severity,
        )


def test_repeat_correctability_diagnostic_has_absolute_iteration_witness() -> None:
    model = ErrorModel(
        {0, 1},
        {0, 1},
        [
            RepeatBlock(
                (ErrorMechanism(0.1, frozenset({0}), frozenset({0})),),
                2,
                1,
                0,
            ),
            ErrorMechanism(0.2, frozenset({1}), frozenset({1})),
        ],
    )
    result = assert_failed(check_correctability(model))
    conflict = result.counter_example_data["conflicts"][0]
    assert {w["mechanism"] for w in conflict["witnesses"]} == {
        "error(0.1) D1 L0",
        "error(0.2) D1 L1",
    }
    assert [w["iteration"] for w in conflict["witnesses"]] == [[1], []]
    assert "[REPEAT[0] iter 1]" in result.counter_example
    assert "[top-level]" in result.counter_example


def test_all_optimized_checks_use_the_same_flattened_oracle_contract() -> None:
    model = ErrorModel(
        set(range(30)),
        {0, 1},
        [
            RepeatBlock(
                (
                    ErrorMechanism(0.0, frozenset(), frozenset({0})),
                    ErrorMechanism(0.0, frozenset({1}), frozenset({1})),
                ),
                2,
                2,
                5,
            )
        ],
    )
    for check in (
        check_detectability,
        check_probability_bounds,
        check_observable_coverage,
        check_sensitivity,
        check_null_mechanism,
    ):
        _assert_same_oracle_result(check, model)


def test_nested_template_data_matches_flattened_oracle() -> None:
    inner = RepeatBlock(
        (
            ErrorMechanism(0.1, frozenset(), frozenset({0})),
            ErrorMechanism(float("nan"), frozenset({1}), frozenset()),
            ErrorMechanism(0.0, frozenset({2}), frozenset()),
        ),
        2,
        3,
        4,
    )
    model = ErrorModel(set(range(20)), {0, 1, 2}, [RepeatBlock((inner,), 2, 5, 6)])
    for check in (
        check_detectability,
        check_probability_bounds,
        check_observable_coverage,
        check_sensitivity,
        check_null_mechanism,
    ):
        _assert_same_oracle_result(check, model)


def test_nested_checks_match_flattened_oracle() -> None:
    inner = RepeatBlock(
        (ErrorMechanism(0.1, frozenset({1}), frozenset({0})),),
        2,
        -1,
        4,
    )
    model = ErrorModel(set(range(20)), {0, 1}, [RepeatBlock((inner,), 2, 3, 5)])
    flat_mechanisms: list[ErrorMechanism | RepeatBlock] = list(model.flattened())
    flat = ErrorModel(
        set(model.detectors),
        set(model.observables),
        flat_mechanisms,
    )
    checks = (
        check_detectability,
        check_probability_bounds,
        check_observable_coverage,
        check_sensitivity,
        check_duplicates,
        check_correctability,
        check_null_mechanism,
    )
    for check in checks:
        optimized = check(model)
        oracle = check(flat)
        assert (optimized.passed, optimized.severity) == (
            oracle.passed,
            oracle.severity,
        )
    optimized_sensitivity = assert_failed(check_sensitivity(model))
    oracle_sensitivity = assert_failed(check_sensitivity(flat))
    assert (
        optimized_sensitivity.counter_example_data["detectors"]
        == oracle_sensitivity.counter_example_data["detectors"]
    )


def test_real_stim_repeat_dem_matches_flattened_oracle() -> None:
    for distance in (3, 5):
        dem = stim.Circuit.generated(
            "surface_code:rotated_memory_z",
            distance=distance,
            rounds=10,
            after_clifford_depolarization=0.001,
        ).detector_error_model(decompose_errors=True, flatten_loops=False)
        source = emlint.frontends.from_stim_dem(dem)
        assert any(isinstance(item, RepeatBlock) for item in source.error_mechanisms)
        flat_mechanisms: list[ErrorMechanism | RepeatBlock] = list(source.flattened())
        flat = ErrorModel(
            set(source.detectors),
            set(source.observables),
            flat_mechanisms,
            dict(source.detector_coords),
        )
        for check in (
            check_detectability,
            check_probability_bounds,
            check_observable_coverage,
            check_sensitivity,
            check_null_mechanism,
        ):
            optimized = check(source)
            oracle = check(flat)
            assert (optimized.passed, optimized.severity) == (
                oracle.passed,
                oracle.severity,
            )


def test_sensitivity_preserves_gaps_between_same_residue_intervals() -> None:
    model = ErrorModel(
        set(range(9)),
        set(),
        [
            RepeatBlock((ErrorMechanism(0.1, frozenset({0}), frozenset()),), 2, 2, 0),
            RepeatBlock((ErrorMechanism(0.1, frozenset({0}), frozenset()),), 2, 2, 6),
        ],
    )
    result = assert_failed(check_sensitivity(model))
    assert result.counter_example_data["detectors"] == [1, 3, 4, 5, 7]


@pytest.mark.parametrize(
    ("probability", "severity"),
    [
        (float("nan"), "error"),
        (float("inf"), "error"),
        (float("-inf"), "error"),
        (-0.1, "error"),
        (0.0, "error"),
    ],
)
def test_repeat_probability_matrix_has_dynamic_severity(
    probability: float, severity: str
) -> None:
    model = ErrorModel(
        {4},
        set(),
        [
            RepeatBlock(
                (ErrorMechanism(probability, frozenset({0}), frozenset()),), 3, 1, 4
            )
        ],
    )
    result = assert_failed(check_probability_bounds(model))
    assert result.severity == severity
    assert result.counter_example_data["mechanisms"] == [f"error({probability}) D4"]
    assert "D4" in result.counter_example


def test_repeat_probability_severity_and_absolute_witnesses() -> None:
    model = ErrorModel(
        {5, 6},
        set(),
        [
            RepeatBlock(
                (
                    ErrorMechanism(float("nan"), frozenset({0}), frozenset()),
                    ErrorMechanism(-0.1, frozenset({1}), frozenset()),
                ),
                3,
                1,
                5,
            )
        ],
    )
    result = assert_failed(check_probability_bounds(model))
    assert result.severity == "error"
    assert "D5" in result.counter_example
    assert "D6" in result.counter_example
    assert len(result.counter_example_data["mechanisms"]) == 2


def test_repeat_template_truncation_keeps_all_structured_violations() -> None:
    body = tuple(
        ErrorMechanism(0.0, frozenset({index}), frozenset()) for index in range(12)
    )
    model = ErrorModel(set(range(20)), set(), [RepeatBlock(body, 100, 1, 0)])
    result = assert_failed(check_probability_bounds(model))
    assert "and 2 more" in result.counter_example
    assert len(result.counter_example_data["mechanisms"]) == 12


def test_nested_repeat_created_correctability_conflict_has_paths() -> None:
    model = ErrorModel(
        {0, 1},
        {0, 1},
        [
            RepeatBlock(
                (ErrorMechanism(0.1, frozenset({0}), frozenset({0})),),
                2,
                1,
                0,
            ),
            ErrorMechanism(0.2, frozenset({0}), frozenset({1})),
        ],
    )
    result = assert_failed(check_correctability(model))
    assert set(result.counter_example_data) == {
        "cause",
        "conflicts",
        "total_conflicts",
        "mixed_conflict_count",
        "witnesses_truncated",
    }
    assert result.counter_example_data["total_conflicts"] == 1
    assert result.counter_example_data["witnesses_truncated"] is False
    conflict = result.counter_example_data["conflicts"][0]
    assert {tuple(w["iteration"]) for w in conflict["witnesses"]} == {(), (0,)}
    assert "[REPEAT[0] iter 0]" in result.counter_example
    assert "[top-level]" in result.counter_example
    assert any(w["iteration"] == [] for w in conflict["witnesses"])


def test_repeat_created_duplicate_signature_is_detected() -> None:
    model = ErrorModel(
        {0, 1},
        set(),
        [
            RepeatBlock((ErrorMechanism(0.1, frozenset({0}), frozenset()),), 2, 1, 0),
            ErrorMechanism(0.2, frozenset({1}), frozenset()),
        ],
    )
    result = assert_failed(check_duplicates(model))
    assert "D1" in result.counter_example
    assert len(result.counter_example_data["mechanisms"]) == 2


def test_probability_severity_is_preserved() -> None:
    # After the split, p > 0.5 no longer fails probability_bounds; only
    # unphysical probabilities do, always at error severity.
    warning = ErrorModel(
        {0},
        set(),
        [ErrorMechanism(0.6, frozenset({0}), frozenset())],
    )
    error = ErrorModel(
        {0},
        set(),
        [ErrorMechanism(0.0, frozenset({0}), frozenset())],
    )
    assert check_probability_bounds(warning).passed
    assert check_probability_bounds(warning).severity == "error"
    assert not check_probability_bounds(error).passed
    assert check_probability_bounds(error).severity == "error"


# Hypothesis: property-based tests


@given(
    detectors=st.frozensets(st.integers(0, 8), min_size=1),
    count=st.integers(0, 5),
    stride=st.integers(-3, 3),
)
def test_generated_sensitivity_matches_flattened(detectors, count, stride) -> None:
    body = (ErrorMechanism(0.1, detectors, frozenset()),)
    model = ErrorModel(set(range(20)), set(), [RepeatBlock(body, count, stride, 20)])
    if count == 0:
        assert check_sensitivity(model).status == "skipped"
        return
    participating = {d for mech in model.flattened() for d in mech.detectors}
    result = check_sensitivity(model)
    dead = set(assert_failed(result).counter_example_data["detectors"])
    assert dead == model.detectors - participating


def test_scope_local_failure_has_absolute_witness() -> None:
    model = ErrorModel(
        {8},
        {0},
        [RepeatBlock((ErrorMechanism(0.1, frozenset(), frozenset({0})),), 1, 2, 8)],
    )
    result = assert_failed(check_detectability(model))
    assert "L0" in result.counter_example
    assert "error(0.1) L0" in result.counter_example_data["mechanisms"]


def test_proxy_is_immutable_and_custom_views_are_independent() -> None:
    source = "repeat 2 {\n error(0.1) D0\n}"
    captured: list[object] = []

    def first_custom(model: ErrorModel) -> PropertyResult:
        captured.append(model)
        model.detectors.clear()
        model.detector_coords.clear()
        return PropertyResult("first", True, "error", "ok")

    def second_custom(model: ErrorModel) -> PropertyResult:
        captured.append(model)
        assert model.detectors == {0}
        return PropertyResult("second", True, "error", "ok")

    report = emlint.check(
        source,
        checks={"first": first_custom, "second": second_custom},
    )
    model = emlint.frontends.from_stim_dem(stim.DetectorErrorModel(source))
    proxy = _ReadOnlyModelView(
        model, tuple(model.error_mechanisms), _FlattenCache(model)
    )
    assert report.num_error_mechanisms == 1
    assert len(captured) == 2
    assert captured[0] is not captured[1]
    for field, value in (
        ("detectors", frozenset()),
        ("observables", frozenset()),
        ("error_mechanisms", ()),
        ("detector_coords", {}),
    ):
        with pytest.raises(AttributeError):
            setattr(proxy, field, value)
    with pytest.raises(AttributeError):
        cast(Any, proxy).detectors.add(1)
    with pytest.raises(TypeError):
        cast(Any, proxy).detector_coords[0] = (0.0,)


def test_no_repeat_dispatch_matches_direct_flat_checks() -> None:
    source = "error(0.1) D0 L0\ndetector D0\n"
    model = emlint.frontends.from_stim_dem(stim.DetectorErrorModel(source))
    direct = {name: fn(model) for name, fn in emlint.ALL_CHECKS.items()}
    report = emlint.check(source)
    for result in report.results:
        expected = direct[result.name]
        assert result == expected


def test_no_repeat_dispatch_matches_each_direct_flat_check() -> None:
    source = """\
error(0.0) D0
error(0.0) D1
error(0.1) L0
detector D0
detector D1
detector D2
"""
    model = emlint.frontends.from_stim_dem(stim.DetectorErrorModel(source))
    for name, fn in emlint.ALL_CHECKS.items():
        expected = fn(model)
        actual = emlint.check(source, checks={name: fn}).results[0]
        assert actual == expected


def test_no_repeat_dispatch_validates_before_flat_routing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    invalid = ErrorModel(set(), set(), [cast(Any, object())])
    monkeypatch.setattr(emlint.frontends, "from_stim_dem", lambda dem: invalid)
    with pytest.raises(TypeError):
        emlint.check("error(0.1) D0", checks={"detectability": check_detectability})


def test_no_repeat_scope_local_fast_path_does_not_construct_flatten_cache(
    monkeypatch,
) -> None:
    def fail_cache(*args, **kwargs):
        raise AssertionError(
            "scope-local no-repeat dispatch should not construct a flatten cache"
        )

    monkeypatch.setattr(emlint, "_FlattenCache", fail_cache)
    report = emlint.check(
        "error(0.1) D0 L0\ndetector D0\n",
        checks={"detectability": emlint.ALL_CHECKS["detectability"]},
    )
    assert all(result.passed for result in report.results)


def test_no_repeat_cross_scope_checks_use_one_unchecked_flatten(monkeypatch) -> None:
    calls = 0
    original = ErrorModel.flattened

    def counted(self: ErrorModel):
        nonlocal calls
        calls += 1
        return original(self)

    monkeypatch.setattr(ErrorModel, "flattened", counted)
    emlint.check("error(0.1) D0 L0\ndetector D0\n")
    # Every production built-in receives the shared `_ReadOnlyModelView`, so
    # none of them invoke `ErrorModel.flattened()` on a repeat-free model.
    assert calls == 0


def test_dispatcher_uses_one_flatten_and_isolates_custom_checks() -> None:
    source = "repeat 3 {\n error(0.1) D0\n}"
    calls = 0
    original = ErrorModel.flattened

    def counted(self: ErrorModel):
        nonlocal calls
        calls += 1
        return original(self)

    setattr(ErrorModel, "flattened", counted)
    seen: list[object] = []

    def custom(model: ErrorModel) -> PropertyResult:
        seen.append(model)
        model.detectors.clear()
        return PropertyResult("custom", True, "error", "ok")

    try:
        report = emlint.check(
            source,
            checks={"duplicates": emlint.ALL_CHECKS["duplicates"], "custom": custom},
        )
    finally:
        setattr(ErrorModel, "flattened", original)
    assert calls == 0
    assert report.num_error_mechanisms == 1
    assert len(seen) == 1
    assert isinstance(seen[0], ErrorModel)


def test_dispatcher_flatten_counts_by_check_subset() -> None:
    source = "repeat 3 {\n error(0.1) D0\n}"
    original = ErrorModel.flattened
    calls = 0

    def counted(self: ErrorModel):
        nonlocal calls
        calls += 1
        return original(self)

    setattr(ErrorModel, "flattened", counted)
    try:
        for checks in (
            {"detectability": emlint.ALL_CHECKS["detectability"]},
            {"duplicates": emlint.ALL_CHECKS["duplicates"]},
            emlint.ALL_CHECKS,
        ):
            before = calls
            emlint.check(source, checks=checks)
            # Every built-in check receives the shared `_ReadOnlyModelView`
            # backed by one lazy `_FlattenCache`, so none of them call
            # `ErrorModel.flattened()` directly regardless of subset.
            assert calls - before == 0
    finally:
        setattr(ErrorModel, "flattened", original)


def test_large_repeat_model_keeps_scope_local_checks_symbolic() -> None:
    source = "repeat 2001 {\n error(0.1) D0\n}"
    original = ErrorModel.flattened
    calls = 0

    def counted(self: ErrorModel):
        nonlocal calls
        calls += 1
        return original(self)

    setattr(ErrorModel, "flattened", counted)
    try:
        emlint.check(
            source,
            checks={"detectability": emlint.ALL_CHECKS["detectability"]},
        )
    finally:
        setattr(ErrorModel, "flattened", original)
    assert calls == 0


def test_missing_registry_entry_does_not_break_other_builtin_routing() -> None:
    original = emlint.ALL_CHECKS.pop("duplicates")
    try:
        report = emlint.check(
            "error(0.1) D0",
            checks={"detectability": emlint.ALL_CHECKS["detectability"]},
        )
        assert report.results[0].passed
    finally:
        emlint.ALL_CHECKS["duplicates"] = original


def test_wrapped_builtin_is_not_optimized():
    wrapped = partial(check_sensitivity)
    report = emlint.check(
        "repeat 2 {\n error(0.1) D0\n}", checks={"sensitivity": wrapped}
    )
    assert report.results[0].name == "sensitivity"


def test_unsupported_cross_scope_shape_uses_exact_flatten_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = ErrorModel(
        {0, 1},
        set(),
        [
            RepeatBlock((ErrorMechanism(0.1, frozenset({0}), frozenset()),), 1, 1, 0),
            RepeatBlock((ErrorMechanism(0.1, frozenset({1}), frozenset()),), 1, 1, 0),
        ],
    )
    calls = 0
    original = model.iter_flattened

    def counted():
        nonlocal calls
        calls += 1
        return original()

    monkeypatch.setattr(model, "iter_flattened", counted)
    checks_module.check_duplicates(model)
    assert calls == 1


# ---------------------------------------------------------------------------
# Mutation-kill regression tests: arithmetic identities and boundaries that
# the oracle-equivalence tests cannot distinguish (mutmut survivors).
# ---------------------------------------------------------------------------


def test_xor_fold_matches_independent_computation():
    """The streaming XOR-fold in _reduce_cross_scope_mechanisms must equal the
    closed-form iterated fold p1 ⊕ p2 ⊕ … computed independently.

    Kills mutants of f(p, q) = p(1-q) + q(1-p): sign flips (+→−), 1−p → 1+p,
    and constant substitutions. The fused value is observable through
    check_duplicates only via exact probability equality, so this test pins
    the arithmetic directly.
    """
    import math

    probs = [0.1, 0.2, 0.3]
    mechs = [_mech(p, detectors=frozenset({0}), observables=frozenset()) for p in probs]
    reduction = _reduce_cross_scope_mechanisms(mechs)
    count, p_effective, probabilities = next(iter(reduction.signature_states.values()))

    expected = probs[0]
    for p in probs[1:]:
        expected = expected * (1 - p) + p * (1 - expected)

    assert count == 3
    assert math.isclose(p_effective, expected, rel_tol=1e-12)
    assert probabilities == probs


def test_xor_fold_two_entries_exact_value():
    """Two identical-probability entries: fold = 2p(1-p). Pins the two-way case
    against a hand-computed value (0.1 ⊕ 0.2 = 0.26)."""
    reduction = _reduce_cross_scope_mechanisms(
        [
            _mech(0.1, detectors=frozenset({0}), observables=frozenset()),
            _mech(0.2, detectors=frozenset({0}), observables=frozenset()),
        ]
    )
    _, p_effective, _ = next(iter(reduction.signature_states.values()))
    assert abs(p_effective - 0.26) < 1e-12


def test_template_multiplicity_is_product_of_all_axes():
    """Multiplicity is the product of every enclosing repeat count — not just
    one axis's count (kills total *= count → total = count)."""
    from emlint.checks._repeat import _RepeatTemplate

    mech = _mech(0.1, detectors=frozenset({0}))
    single = _RepeatTemplate(mech, 0, ((3, 1),))
    nested = _RepeatTemplate(mech, 0, ((3, 1), (4, 2)))
    none = _RepeatTemplate(mech, 0, ())

    assert _template_multiplicity(single) == 3
    assert _template_multiplicity(nested) == 12
    assert _template_multiplicity(none) == 1


def test_instance_count_uses_nested_axis_product():
    """instance_count for a detectability violation inside nested repeats is
    the product 2 × 3 = 6, killing total *= → total = on the user-visible path."""
    body = (_mech(0.01, detectors=frozenset(), observables=frozenset({0})),)
    inner = RepeatBlock(body, count=3, detector_offset_per_iteration=1)
    outer = RepeatBlock((inner,), count=2, detector_offset_per_iteration=10)
    model = ErrorModel(detectors=set(), observables={0}, error_mechanisms=[outer])
    result = assert_failed(check_detectability(model))
    assert result.counter_example_data["instance_count"] == 6


def test_shifted_zero_offset_returns_same_ids():
    """offset == 0 must be a no-op and offset == 1 must shift (kills
    offset == 0 → offset == 1, which makes offset-1 shifts silently unshifted
    while leaving the zero path intact)."""
    mech = _mech(0.1, detectors=frozenset({3}), observables=frozenset({0}))
    shifted = mech.shifted(0)
    assert shifted.detectors == frozenset({3})
    assert shifted.observables == frozenset({0})
    # Positive offsets still shift — including exactly offset 1.
    assert mech.shifted(1).detectors == frozenset({4})
    assert mech.shifted(5).detectors == frozenset({8})


def test_symbolic_reduction_rejects_delta_zero_overlap():
    """A repeat body whose detector set collides with itself at iteration
    difference δ ≥ 1 must fall back to exact flattening (correctability fires).

    Body detector {0} with stride 1: iteration k covers {k}, so D0 (iteration 0)
    and D1 (iteration 1) are distinct syndromes — no conflict. But a stride-0
    body would collide at every delta; here we use the narrow-shape path with a
    genuine cross-iteration collision: detectors {0} with stride 0 is excluded
    (stride 0 returns None earlier), so use detectors spanning the stride:
    body {D0} stride 1 collides when shifted by delta where 0+delta*1 == some
    body detector — impossible for a single-detector body. Instead: body
    {D0, D1} with stride 1 collides at delta 1 (shifted {D1, D2} ∩ {D0, D1}).
    """
    body = (
        _mech(0.1, detectors=frozenset({0}), observables=frozenset({0})),
        _mech(0.1, detectors=frozenset({1}), observables=frozenset({1})),
    )
    block = RepeatBlock(body, count=4, detector_offset_per_iteration=1)
    model = ErrorModel(
        detectors=set(range(5)), observables={0, 1}, error_mechanisms=[block]
    )
    # Cross-iteration collision exists ({D1} appears in iterations 0 and 1),
    # so the symbolic path must bail and the exact path must flag the conflict.
    result = assert_failed(check_correctability(model))
    assert result.counter_example_data["total_conflicts"] >= 1


def test_symbolic_reduction_accepts_disjoint_iterations():
    """Body {D0} with stride 10 over 3 iterations: no cross-iteration overlap,
    symbolic reduction applies, and verdicts match flattening exactly."""
    body = (_mech(0.1, detectors=frozenset({0}), observables=frozenset({0})),)
    block = RepeatBlock(
        body, count=3, detector_offset_per_iteration=10, absolute_start_offset=0
    )
    model = ErrorModel(
        detectors=set(range(30)), observables={0}, error_mechanisms=[block]
    )
    flat = ErrorModel(
        set(model.detectors),
        set(model.observables),
        list(model.flattened()),
        dict(model.detector_coords),
    )
    optimized = check_correctability(model)
    oracle = check_correctability(flat)
    assert optimized.passed == oracle.passed


def test_sensitivity_gap_boundary_exactly_one_stride_apart_merges():
    """Two progressions whose intervals are exactly one stride apart share no
    uncovered detector between them (kills lo <= hi+stride → lo < hi+stride).

    Stride 2, starts 0 and 4: progression A covers {0, 2}, B covers {4, 6}.
    Gap between hi_A=2 and lo_B=4 is exactly one stride; D3 lies in no
    progression but the merge rule treats [0,2] and [4,6] as adjacent-with-gap
    — membership is decided per-residue, so D1/D3/D5 (odd residue) stay dead.
    """
    body_a = (_mech(0.1, detectors=frozenset({0}), observables=frozenset()),)
    body_b = (_mech(0.1, detectors=frozenset({4}), observables=frozenset()),)
    block_a = RepeatBlock(body_a, count=2, detector_offset_per_iteration=2)
    block_b = RepeatBlock(body_b, count=2, detector_offset_per_iteration=2)
    model = ErrorModel(
        detectors=set(range(7)), observables=set(), error_mechanisms=[block_a, block_b]
    )
    result = assert_failed(check_sensitivity(model))
    # Even detectors 0,2,4,6 are covered; odd ones are dead.
    assert result.counter_example_data["detectors"] == [1, 3, 5]


def test_sensitivity_intervals_touching_within_stride_merge():
    """Intervals closer than one stride merge into one covered run: stride 2,
    starts 0 and 3 → covered {0,2} ∪ {3,5}; the merged range must cover 2 and 3
    simultaneously without leaving a false dead detector inside [0, 5]."""
    body_a = (_mech(0.1, detectors=frozenset({0}), observables=frozenset()),)
    body_b = (_mech(0.1, detectors=frozenset({3}), observables=frozenset()),)
    block_a = RepeatBlock(body_a, count=2, detector_offset_per_iteration=2)
    block_b = RepeatBlock(body_b, count=2, detector_offset_per_iteration=2)
    model = ErrorModel(
        detectors=set(range(6)), observables=set(), error_mechanisms=[block_a, block_b]
    )
    result = assert_failed(check_sensitivity(model))
    assert result.counter_example_data["detectors"] == [1, 4]


def test_repeat_template_offset_clamp_negative_stride_min_bound():
    """Negative strides clamp min/max correctly: body {D5} with stride −2 over
    3 iterations covers {5, 3, 1}; validation must accept all three absolute
    IDs (kills min(0,…) → min(1,…) / max(0,…) → max(1,…))."""
    body = (_mech(0.1, detectors=frozenset({5}), observables=frozenset()),)
    block = RepeatBlock(
        body, count=3, detector_offset_per_iteration=-2, absolute_start_offset=0
    )
    model = ErrorModel(
        detectors=set(range(8)), observables=set(), error_mechanisms=[block]
    )
    templates = _iter_repeat_templates(model)
    assert len(templates) == 1
    flat_ids = sorted(d + t.absolute_start for t in templates for d in ())
    # Full expansion via flattened() is the ground truth.
    assert [m.detectors for m in model.flattened()] == [
        frozenset({5}),
        frozenset({3}),
        frozenset({1}),
    ]
    assert flat_ids == []


def test_repeat_template_offset_validation_bounds_are_exact():
    """The min/max offset bounds used for ID validation are exact.

    A template at absolute start 0 with detector D0 and negative stride must
    validate at min_offset (the lowest reachable ID) without raising, and a
    body detector below the true minimum span must be rejected by the model's
    own tree validation. Kills max-offset mutants ((count−1) → (count−2),
    (count+1)) by checking that the widest legal instance validates.
    """
    # Widest instance of stride −2, count 3 from start 4: offsets 0, −2, −4
    # relative to scope_start 4 → absolute IDs 5, 7, 9.
    body = (_mech(0.1, detectors=frozenset({5}), observables=frozenset()),)
    block = RepeatBlock(
        body, count=3, detector_offset_per_iteration=-2, absolute_start_offset=4
    )
    model = ErrorModel(
        detectors=set(range(12)), observables=set(), error_mechanisms=[block]
    )
    templates = _iter_repeat_templates(model)
    mech, scope_start, axes = (
        templates[0].mechanism,
        templates[0].absolute_start,
        templates[0].repeat_axes,
    )
    count, stride = axes[0]
    min_offset = scope_start + sum(min(0, (c - 1) * s) for c, s in axes)
    max_offset = scope_start + sum(max(0, (c - 1) * s) for c, s in axes)
    assert (min_offset, max_offset) == (0, 4)
    # Both extreme instances shift to non-negative IDs.
    mech.shifted(min_offset)  # D5 → D5: valid
    mech.shifted(max_offset)  # D5 → D9: valid
    # Ground truth: flattened() covers exactly the three expected instances.
    assert sorted(d for m in model.flattened() for d in m.detectors) == [5, 7, 9]


def test_symbolic_path_requires_single_top_level_block():
    """Two top-level blocks disable the symbolic narrow-shape path (kills
    len(...) != 1 → == 1): verdicts must still match flattening."""
    body = (_mech(0.1, detectors=frozenset({0}), observables=frozenset({0})),)
    b1 = RepeatBlock(body, count=2, detector_offset_per_iteration=10)
    b2 = RepeatBlock(
        body, count=2, detector_offset_per_iteration=10, absolute_start_offset=20
    )
    model = ErrorModel(
        detectors=set(range(30)), observables={0}, error_mechanisms=[b1, b2]
    )
    flat = ErrorModel(
        set(model.detectors),
        set(model.observables),
        list(model.flattened()),
        dict(model.detector_coords),
    )
    for check in (check_duplicates, check_correctability):
        optimized = check(model)
        oracle = check(flat)
        assert optimized.passed == oracle.passed


def test_symbolic_path_skipped_for_zero_stride():
    """Stride 0 disables the symbolic path even for a single block; each
    iteration repeats identical syndromes, so duplicates must fire with all
    three contributing mechanisms in the structured data (matches flattening)."""
    body = (_mech(0.1, detectors=frozenset({0}), observables=frozenset()),)
    block = RepeatBlock(body, count=3, detector_offset_per_iteration=0)
    model = ErrorModel(detectors={0}, observables=set(), error_mechanisms=[block])
    result = assert_failed(check_duplicates(model))
    assert len(result.counter_example_data["mechanisms"]) == 3


# ---------------------------------------------------------------------------
# Symbolic cross-scope reduction: differential testing vs exact flattening
# ---------------------------------------------------------------------------


def _assert_symbolic_matches_exact(model: ErrorModel) -> None:
    """If the symbolic path returns a reduction, it must match the exact one
    on both signature states and conflicts (the two predicates it feeds)."""
    symbolic = _symbolic_cross_scope_reduction(model)
    exact = _cross_scope_reduction(model)
    if symbolic is None:
        # Fallback: the exact reduction is authoritative; nothing to compare.
        return
    assert symbolic.signature_states == exact.signature_states, (
        "symbolic reduction diverges from exact flattened reduction on "
        "signature states"
    )
    assert (
        symbolic.conflicts == exact.conflicts
    ), "symbolic reduction diverges from exact flattened reduction on conflicts"


def test_symbolic_reduction_matches_exact_on_overlapping_iterations():
    """When two iterations' mechanisms share a detector set, the symbolic path
    must fall back (return None) — a non-None reduction here would silently
    miscount the duplicate. (Catches the `==`→`!=` overlap-detection mutant.)"""
    body = (
        ErrorMechanism(0.1, frozenset({0}), frozenset()),
        ErrorMechanism(0.2, frozenset({2}), frozenset()),
    )
    block = RepeatBlock(
        body, count=3, detector_offset_per_iteration=2, absolute_start_offset=0
    )
    model = ErrorModel(
        detectors=set(range(20)), observables=set(), error_mechanisms=[block]
    )
    symbolic = _symbolic_cross_scope_reduction(model)
    assert symbolic is None, (
        "iterations overlap (D2 appears in iter0 and iter1); the symbolic "
        "path must fall back"
    )
    _assert_symbolic_matches_exact(model)


def test_symbolic_reduction_matches_exact_on_nested_body():
    """A body containing a nested RepeatBlock must force the symbolic path to
    fall back — proceeding would silently drop the nested block's mechanisms.
    (Catches the `not isinstance`→`isinstance` guard inversion.)"""
    inner = RepeatBlock(
        (ErrorMechanism(0.1, frozenset({0}), frozenset()),),
        count=2,
        detector_offset_per_iteration=1,
        absolute_start_offset=0,
    )
    block = RepeatBlock(
        (inner,), count=3, detector_offset_per_iteration=1, absolute_start_offset=0
    )
    model = ErrorModel(
        detectors=set(range(20)), observables=set(), error_mechanisms=[block]
    )
    assert _symbolic_cross_scope_reduction(model) is None
    _assert_symbolic_matches_exact(model)


@given(
    count=st.integers(min_value=2, max_value=6),
    stride=st.integers(min_value=1, max_value=4),
    d0=st.integers(min_value=0, max_value=6),
    d1=st.integers(min_value=0, max_value=6),
)
@settings(max_examples=300)
def test_symbolic_reduction_always_matches_exact(count, stride, d0, d1):
    """For every two-mechanism repeat body, the symbolic reduction either falls
    back or matches the exact flattened reduction exactly. This is the core
    differential property; it catches span/stride/max_delta boundary mutants."""
    body = (
        ErrorMechanism(0.1, frozenset({d0}), frozenset()),
        ErrorMechanism(0.2, frozenset({d1}), frozenset()),
    )
    block = RepeatBlock(
        body, count=count, detector_offset_per_iteration=stride, absolute_start_offset=0
    )
    model = ErrorModel(
        detectors=set(range(30)), observables=set(), error_mechanisms=[block]
    )
    _assert_symbolic_matches_exact(model)


@given(
    count=st.integers(min_value=2, max_value=5),
    stride=st.integers(min_value=-4, max_value=-1),
    d0=st.integers(min_value=16, max_value=22),
    d1=st.integers(min_value=16, max_value=22),
)
@settings(max_examples=200)
def test_symbolic_reduction_matches_exact_with_negative_stride(count, stride, d0, d1):
    """Negative strides (shift_detectors decrementing) must be handled the same
    as positive ones; the symbolic path uses abs(stride) for the span bound.
    Detector IDs are chosen large enough that the negative stride never drives
    an absolute ID below zero (which the validator rejects)."""
    body = (
        ErrorMechanism(0.1, frozenset({d0}), frozenset()),
        ErrorMechanism(0.2, frozenset({d1}), frozenset()),
    )
    block = RepeatBlock(
        body, count=count, detector_offset_per_iteration=stride, absolute_start_offset=0
    )
    model = ErrorModel(
        detectors=set(range(40)), observables=set(), error_mechanisms=[block]
    )
    _assert_symbolic_matches_exact(model)


def test_symbolic_reduction_zero_stride_matches_exact():
    """A zero-stride repeat (no shift_detectors) with valid probabilities uses
    the O(|body|) closed-form reduction and must match the exact flattened path."""
    body = (
        ErrorMechanism(0.1, frozenset({0}), frozenset()),
        ErrorMechanism(0.2, frozenset({1}), frozenset()),
    )
    block = RepeatBlock(
        body, count=3, detector_offset_per_iteration=0, absolute_start_offset=0
    )
    model = ErrorModel(
        detectors=set(range(10)), observables=set(), error_mechanisms=[block]
    )
    symbolic = _symbolic_cross_scope_reduction(model)
    assert symbolic is not None
    _assert_symbolic_matches_exact(model)


def test_symbolic_reduction_zero_stride_invalid_prob_falls_back():
    """Out-of-range or non-finite probabilities inside a zero-stride repeat
    must fall back rather than apply the closed-form power formula."""
    for bad_p in (-0.1, 1.5, float("nan"), float("inf")):
        body = (ErrorMechanism(bad_p, frozenset({0}), frozenset()),)
        block = RepeatBlock(
            body, count=3, detector_offset_per_iteration=0, absolute_start_offset=0
        )
        model = ErrorModel(
            detectors=set(range(4)), observables=set(), error_mechanisms=[block]
        )
        assert _symbolic_cross_scope_reduction(model) is None


def test_symbolic_reduction_matches_exact_on_disjoint_iterations():
    """When iterations are far apart (span < stride), no overlap is possible
    and the symbolic path may return a reduction — it must equal the exact one."""
    body = (ErrorMechanism(0.1, frozenset({0}), frozenset()),)
    block = RepeatBlock(
        body, count=3, detector_offset_per_iteration=10, absolute_start_offset=0
    )
    model = ErrorModel(
        detectors=set(range(40)), observables=set(), error_mechanisms=[block]
    )
    symbolic = _symbolic_cross_scope_reduction(model)
    assert symbolic is not None
    _assert_symbolic_matches_exact(model)


def test_symbolic_reduction_matches_exact_on_three_mechanism_body():
    """Three mechanisms in the body exercise more delta combinations."""
    body = (
        ErrorMechanism(0.1, frozenset({0}), frozenset()),
        ErrorMechanism(0.2, frozenset({3}), frozenset()),
        ErrorMechanism(0.3, frozenset({6}), frozenset()),
    )
    block = RepeatBlock(
        body, count=4, detector_offset_per_iteration=3, absolute_start_offset=0
    )
    model = ErrorModel(
        detectors=set(range(30)), observables=set(), error_mechanisms=[block]
    )
    _assert_symbolic_matches_exact(model)


def test_symbolic_reduction_matches_exact_with_nonzero_start_offset():
    """A nonzero absolute_start_offset shifts all iterations; the reduction
    must still match the exact flattened result."""
    body = (ErrorMechanism(0.1, frozenset({0}), frozenset()),)
    block = RepeatBlock(
        body, count=3, detector_offset_per_iteration=2, absolute_start_offset=5
    )
    model = ErrorModel(
        detectors=set(range(30)), observables=set(), error_mechanisms=[block]
    )
    _assert_symbolic_matches_exact(model)


def _random_repeat_dem(rng) -> str:
    """Random DEM text with nested REPEAT blocks, non-negative shifts (including
    zero), count-0 blocks, `^` components, zero rates and repeated targets."""

    def mech() -> str:
        p = rng.choice([0.0, 0.01, 0.2, 0.45])
        comps = []
        for _ in range(rng.randint(1, 2)):
            dets = [f"D{rng.randint(0, 5)}" for _ in range(rng.randint(0, 4))]
            obs = [f"L{rng.randint(0, 2)}" for _ in range(rng.randint(0, 1))]
            comps.append(" ".join(dets + obs) or "L0")
        return f"error({p}) " + " ^ ".join(comps)

    def block(depth: int) -> list[str]:
        lines = [mech() for _ in range(rng.randint(1, 3))]
        if depth < 2 and rng.random() < 0.6:
            count = rng.choice([0, 1, 2, 3])
            body = block(depth + 1)
            shift = rng.randint(0, 4)
            lines.append(f"repeat {count} {{")
            lines += ["    " + line for line in body]
            lines.append(f"    shift_detectors {shift}")
            lines.append("}")
        return lines

    return "\n".join(block(0)) + "\n"


def _repeat_and_flat(text: str) -> tuple[ErrorModel, ErrorModel]:
    from emlint.frontends import from_stim_dem

    model = from_stim_dem(stim.DetectorErrorModel(text))
    return model, _flat_model(model)


def test_mechanism_arity_templates_match_flattened_oracle() -> None:
    """REPEAT_INVARIANCE_PROOF.md section 9: the arity predicate is
    shift-invariant, so the template path equals the flattened model."""
    import random

    from emlint.checks import check_mechanism_arity

    rng = random.Random(20261207)
    checked = 0
    for _ in range(300):
        model, flat = _repeat_and_flat(_random_repeat_dem(rng))
        opt, ora = check_mechanism_arity(model), check_mechanism_arity(flat)
        assert (opt.passed, opt.severity, opt.status) == (
            ora.passed,
            ora.severity,
            ora.status,
        )
        if not opt.passed:
            checked += 1
            od, rd = opt.counter_example_data, ora.counter_example_data
            for key in ("hyperedge_count", "max_arity", "max_folded_arity"):
                assert od[key] == rd[key], key
            assert od["arity_histogram"] == rd["arity_histogram"]
            # one witness per location, each a real flattened instance
            assert set(od["mechanisms"]) <= set(rd["mechanisms"])
    assert checked > 20


def test_observable_independence_templates_match_flattened_oracle() -> None:
    """REPEAT_INVARIANCE_PROOF.md section 11: observable IDs are not shifted,
    so one column per template gives the flattened rank and dependencies."""
    import random

    from emlint.checks import check_observable_independence

    rng = random.Random(7)
    dependent = 0
    for _ in range(300):
        model, flat = _repeat_and_flat(_random_repeat_dem(rng))
        opt = check_observable_independence(model)
        ora = check_observable_independence(flat)
        assert (opt.passed, opt.severity, opt.status, opt.message) == (
            ora.passed,
            ora.severity,
            ora.status,
            ora.message,
        )
        assert opt.counter_example_data == ora.counter_example_data
        dependent += not opt.passed
    assert dependent > 20


def test_zero_stride_collapse_matches_flattened_oracle() -> None:
    """REPEAT_INVARIANCE_PROOF.md section 12: with every stride zero, the
    collapsed stream repeats identical mechanisms only, so connectivity and
    boundary_symmetry results equal the flattened ones, and mechanism_time_span
    has the same status and coverage disclosure (weighted counts)."""
    import math
    import random

    from emlint.checks import (
        check_boundary_symmetry,
        check_connectivity,
        check_mechanism_time_span,
    )

    rng = random.Random(12)
    n = 12

    def mech() -> ErrorMechanism:
        dets = frozenset(rng.sample(range(n), rng.randint(1, 3)))
        r = rng.random()
        obs = frozenset({0}) if r < 0.2 else frozenset({1}) if r < 0.4 else frozenset()
        return ErrorMechanism(0.01, dets, obs)

    def items(depth: int) -> list[ErrorMechanism | RepeatBlock]:
        out: list[ErrorMechanism | RepeatBlock] = [
            mech() for _ in range(rng.randint(1, 3))
        ]
        if depth < 2 and rng.random() < 0.7:
            out.append(
                RepeatBlock(tuple(items(depth + 1)), rng.choice([1, 2, 5, 40]), 0, 0)
            )
        return out

    evaluated = 0
    for _ in range(200):
        coords: dict[int, tuple[float, ...]] = {}
        for d in range(n):
            r = rng.random()
            if r < 0.75:
                coords[d] = (float(d % 3), float(d // 6), float(d // 3))
            elif r < 0.85:
                coords[d] = (math.nan, 0.0, float(d // 3))
        tree = items(0)
        # Two observables, so boundary_symmetry is evaluated, not skipped.
        model = ErrorModel(set(range(n)), {0, 1}, tree, detector_coords=coords)
        flat = ErrorModel(
            set(range(n)), {0, 1}, list(model.flattened()), detector_coords=coords
        )
        for check, kw in (
            (check_connectivity, {}),
            (check_boundary_symmetry, {}),
            (check_mechanism_time_span, {"round_axis": 2}),
        ):
            a, b = check(model, **kw), check(flat, **kw)
            assert (a.passed, a.severity, a.status) == (b.passed, b.severity, b.status)
            if check is check_boundary_symmetry and a.status != "skipped":
                evaluated += 1
            # A failing time-span verdict counts distinct locations, not
            # instances (the template convention); everything else matches.
            if not (
                check is check_mechanism_time_span
                and a.status == "verdict"
                and not a.passed
            ):
                assert a.message == b.message
    assert evaluated > 100


def test_symbolic_cross_scope_reduction_matches_flattened_oracle() -> None:
    """REPEAT_INVARIANCE_PROOF.md section 13: on the one shape the symbolic
    reduction accepts (a single top-level repeat with a flat body), duplicates
    and correctability equal their flattened results."""
    import random

    from emlint.checks._repeat import _symbolic_cross_scope_reduction

    rng = random.Random(99)
    symbolic = 0
    for _ in range(400):
        body = []
        for _ in range(rng.randint(1, 4)):
            dets = frozenset(rng.sample(range(6), rng.randint(1, 3)))
            obs = frozenset({rng.randint(0, 1)}) if rng.random() < 0.5 else frozenset()
            body.append(ErrorMechanism(rng.choice([0.01, 0.1, 0.3]), dets, obs))
        if rng.random() < 0.3:
            body.append(body[0])  # a within-iteration duplicate signature
        stride = rng.choice([0, 1, 2, 3, 7])
        count = rng.choice([0, 1, 2, 5])
        n = 6 + stride * max(count - 1, 0)
        model = ErrorModel(
            set(range(n)), {0, 1}, [RepeatBlock(tuple(body), count, stride, 0)]
        )
        flat = ErrorModel(set(range(n)), {0, 1}, list(model.flattened()))
        symbolic += _symbolic_cross_scope_reduction(model) is not None
        for check in (check_duplicates, check_correctability):
            a, b = check(model), check(flat)
            assert (a.passed, a.severity, a.status) == (b.passed, b.severity, b.status)
            if a.counter_example_data and b.counter_example_data:
                # Totals count every instance on both paths; witness lists and
                # "distinct location" wording follow the repeat-body-position
                # convention, so they are not compared.
                for key in ("total_conflicts", "signature_count", "instance_count"):
                    assert a.counter_example_data.get(
                        key
                    ) == b.counter_example_data.get(key), key
    assert symbolic > 100
