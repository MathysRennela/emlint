"""Behaviour tests for DEM-check paths the per-check suites do not reach.

Argument validation (an invalid argument is an explicit ``skipped`` result,
never a pass), budget caps (``inconclusive``), counter-example truncation at
``max_shown``, coordinate edge cases of the time-span check, and repeat-block
shapes whose fast paths must agree with the flattened model.

Imports go through ``emlint.checks`` only.
"""

from __future__ import annotations

import math

import pytest
import stim

from emlint.checks import (
    check_detector_redundancy,
    check_distance,
    check_duplicates,
    check_gauge_detectors,
    check_high_probability_mechanisms,
    check_hook_errors,
    check_linear_independence,
    check_mechanism_arity,
    check_mechanism_time_span,
    check_observable_coverage,
    check_observable_independence,
    check_probability_bounds,
    check_temporal_span,
)
from emlint.frontends import from_stim_dem
from emlint.model import ErrorMechanism, ErrorModel


def _dem(text: str) -> ErrorModel:
    return from_stim_dem(stim.DetectorErrorModel(text))


def _mech(
    p: float, detectors: set[int], observables: set[int] | None = None
) -> ErrorMechanism:
    return ErrorMechanism(
        probability=p,
        detectors=frozenset(detectors),
        observables=frozenset(observables or ()),
    )


# ---------------------------------------------------------------------------
# Invalid arguments are explicit skips, never verdicts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad", [0, -3, True, 2.0, "2"])
def test_mechanism_arity_invalid_max_check_weight_is_skipped(bad: object) -> None:
    result = check_mechanism_arity(
        _dem("error(0.1) D0 D1 D2 L0"), max_check_weight=bad  # type: ignore[arg-type]
    )
    assert not result.passed
    assert result.status == "skipped"
    assert result.severity == "warning"
    assert "max_check_weight must be an integer >= 1" in result.message
    assert result.counter_example_data == {"max_check_weight": bad}


@pytest.mark.parametrize("bad", [-1, True, 1.5])
def test_linear_independence_invalid_expected_redundancy_is_skipped(
    bad: object,
) -> None:
    result = check_linear_independence(
        _dem("error(0.1) D0 L0"), expected_redundancy=bad  # type: ignore[arg-type]
    )
    assert not result.passed
    assert result.status == "skipped"
    assert "expected_redundancy must be a non-negative integer" in result.message
    assert result.counter_example_data == {"expected_redundancy": bad}


@pytest.mark.parametrize("bad", [-1e-3, math.inf, math.nan, True, "0.1"])
def test_gauge_detectors_invalid_tol_is_skipped(bad: object) -> None:
    # A probability-0.5 mechanism is present: an invalid tol must not let the
    # check reach (or skip past) a verdict on it.
    result = check_gauge_detectors(_dem("error(0.5) D0"), tol=bad)  # type: ignore[arg-type]
    assert not result.passed
    assert result.status == "skipped"
    assert "tol must be a finite non-negative number" in result.message
    assert "tol" in result.counter_example_data


@pytest.mark.parametrize("bad", [0, -1.0, math.inf, math.nan, True])
def test_mechanism_time_span_invalid_max_spatial_distance_is_skipped(
    bad: object,
) -> None:
    model = _dem(
        "error(0.1) D0 D1\ndetector(0, 0, 0) D0\ndetector(1, 0, 3) D1\n"
        "detector(0, 1, 6) D2\n"
    )
    result = check_mechanism_time_span(
        model, max_spatial_distance=bad, round_axis=2  # type: ignore[arg-type]
    )
    assert not result.passed
    assert result.status == "skipped"
    assert "max_spatial_distance must be a positive number" in result.message
    assert "max_spatial_distance" in result.counter_example_data


def test_temporal_span_invalid_max_span_is_skipped() -> None:
    model = _dem(
        "error(0.1) D0 D2\ndetector(0, 0, 0) D0\ndetector(0, 0, 1) D1\n"
        "detector(0, 0, 2) D2\n"
    )
    result = check_temporal_span(model, max_span=-1)
    assert result.name == "temporal_span"
    assert not result.passed
    assert result.status == "skipped"
    assert "max_span must be a non-negative integer" in result.message
    assert result.counter_example_data == {"max_span": -1}


@pytest.mark.parametrize("bad", [0, -5, True])
def test_distance_combinatorial_invalid_max_combinations_is_skipped(
    bad: object,
) -> None:
    result = check_distance(
        _dem("error(0.1) D0 L0\nerror(0.1) D0"),
        3,
        method="combinatorial",
        max_combinations=bad,  # type: ignore[arg-type]
    )
    assert not result.passed
    assert result.status == "skipped"
    assert "max_combinations must be a positive integer" in result.message
    assert result.counter_example_data["max_combinations"] == bad


# ---------------------------------------------------------------------------
# Budget caps are inconclusive, never a pass
# ---------------------------------------------------------------------------


def test_observable_coverage_expected_observables_over_budget_is_inconclusive() -> None:
    model = _dem("error(0.1) D0 L0")
    model.expected_observables = 100_001
    result = check_observable_coverage(model)
    assert not result.passed
    assert result.status == "inconclusive"
    assert "exceeds the budget of 100000" in result.message
    assert result.counter_example_data["expected_observables"] == 100_001
    assert result.counter_example_data["budget"] == 100_000


# ---------------------------------------------------------------------------
# Counter-example truncation at max_shown
# ---------------------------------------------------------------------------


def test_gauge_detectors_truncates_counter_example_but_keeps_all_offenders() -> None:
    result = check_gauge_detectors(
        _dem("error(0.5) D0\nerror(0.5) D1\nerror(0.5) D2"), max_shown=1
    )
    assert not result.passed
    assert result.status == "verdict"
    assert "Found 3 mechanism(s) with probability ≈ 0.5" in result.message
    assert result.counter_example == "error(0.5) D0 (and 2 more)"
    assert len(result.counter_example_data["mechanisms"]) == 3


def test_probability_bounds_truncates_deterministic_only_finding() -> None:
    result = check_probability_bounds(
        _dem("error(1) D0 L0\nerror(1) D1 L0\nerror(1) D2 L0"), max_shown=1
    )
    assert not result.passed
    assert result.severity == "warning"
    assert "with p = 1" in result.message
    assert result.counter_example.endswith("deterministic flip (and 2 more)")
    data = result.counter_example_data
    assert data["cause"] == "deterministic_probability"
    assert len(data["deterministic_mechanisms"]) == 3


def test_probability_bounds_out_of_range_error_keeps_truncated_p1_subfinding() -> None:
    model = ErrorModel(
        detectors={0, 1, 2, 3},
        observables={0},
        error_mechanisms=[
            _mech(1.0, {0}, {0}),
            _mech(1.0, {1}, {0}),
            _mech(1.5, {2}, {0}),
            _mech(-0.1, {3}, {0}),
        ],
    )
    result = check_probability_bounds(model, max_shown=1)
    assert not result.passed
    assert result.severity == "error"
    assert "1 with p > 1, 1 with p < 0" in result.message
    # Both lists are truncated independently; the p = 1 finding stays visible.
    assert "probability above 1 (and 1 more)" in result.counter_example
    assert "; p = 1: " in result.counter_example
    assert result.counter_example.endswith("deterministic flip (and 1 more)")
    assert len(result.counter_example_data["deterministic_mechanisms"]) == 2
    assert result.counter_example_data["instance_count"] == 2


def test_duplicates_repeated_targets_only_truncates_list() -> None:
    result = check_duplicates(
        _dem("error(0.1) D0 D0 D1 L0\nerror(0.1) D2 D2 D3\nerror(0.1) D4 D4 D5"),
        max_shown=1,
    )
    assert not result.passed
    assert result.severity == "warning"
    assert "repeat a target inside one instruction" in result.message
    assert result.counter_example.splitlines() == [
        "error(0.1) repeats D0",
        "(and 2 more)",
    ]
    assert result.counter_example_data["mechanism_count"] == 3


def test_duplicates_groups_and_repeated_targets_both_reported_and_truncated() -> None:
    result = check_duplicates(
        _dem(
            "error(0.1) D0 L0\nerror(0.2) D0 L0\n"
            "error(0.1) D2 D2 D3\nerror(0.1) D4 D4 D5"
        ),
        max_shown=1,
    )
    assert not result.passed
    assert "Found 1 duplicate mechanism signature(s)" in result.message
    lines = result.counter_example.splitlines()
    assert lines[0].startswith("signature D0 L0:")
    assert "p_eff = 0.26" in lines[0]
    assert lines[1:] == ["error(0.1) repeats D2", "(and 1 more)"]
    assert len(result.counter_example_data["repeated_target_mechanisms"]) == 2


@pytest.mark.parametrize(
    "run",
    [
        lambda m: check_observable_independence(m, max_shown=1),
        lambda m: check_linear_independence(m, max_shown=1),
    ],
    ids=["observable_independence", "linear_independence"],
)
def test_dependent_observables_list_is_truncated(run) -> None:
    # One mechanism flips four observables: rank 1 < 4, three dependent rows.
    result = run(_dem("error(0.1) D0 L0 L1 L2 L3"))
    assert not result.passed
    assert "rank 1 < 4 declared observables" in result.message
    assert result.counter_example == "L1 = L0; (and 2 more)"
    assert len(result.counter_example_data["dependent_observables"]) == 3


def _two_observables_no_mechanisms() -> ErrorModel:
    return ErrorModel(detectors=set(), observables={0, 1}, error_mechanisms=[])


def test_linear_independence_no_mechanisms_two_observables_are_dependent() -> None:
    # With no mechanisms both observable rows are zero: rank 0 < 2.
    result = check_linear_independence(_two_observables_no_mechanisms())
    assert not result.passed
    assert result.status == "verdict"
    assert result.severity == "warning"
    assert "rank 0 < 2 declared observables" in result.message
    assert result.counter_example == "L1 = L0"
    assert result.counter_example_data["observable_rank"] == 0


def test_linear_independence_no_mechanisms_declared_profile_is_error() -> None:
    with pytest.warns(DeprecationWarning, match="declared_profile"):
        result = check_linear_independence(
            _two_observables_no_mechanisms(), declared_profile=True
        )
    assert not result.passed
    assert result.severity == "error"


def test_linear_independence_declared_profile_false_also_warns() -> None:
    with pytest.warns(DeprecationWarning, match="declared_profile"):
        result = check_linear_independence(
            _two_observables_no_mechanisms(), declared_profile=False
        )
    assert result.severity == "warning"


def test_linear_independence_no_mechanisms_allowed_dependence_is_skipped() -> None:
    result = check_linear_independence(
        _two_observables_no_mechanisms(), allow_dependent_observables=True
    )
    assert not result.passed
    assert result.status == "skipped"
    assert "allow_dependent_observables=True" in result.message
    assert result.counter_example_data == {
        "reason": "allow_dependent_observables",
        "observable_count": 2,
    }


def test_detector_redundancy_dependent_detectors_note_is_truncated() -> None:
    result = check_detector_redundancy(
        _dem("error(0.1) D0 D1 D2 D3 D4 L0"), expected_redundancy=0, max_shown=1
    )
    assert not result.passed
    assert result.severity == "warning"
    assert "Detector redundancy 4" in result.message
    assert result.counter_example.endswith("dependent detectors: D1 = D0 (and 3 more)")
    assert result.counter_example_data["direction"] == "surplus"
    assert result.counter_example_data["delta"] == 4


def test_high_probability_load_finding_truncates_after_ten_detectors() -> None:
    # Twelve detectors, each touched by two p = 0.2 mechanisms: folded load
    # 0.2 + 0.2 - 2 * 0.04 = 0.32 > 0.3, while no single mechanism exceeds
    # the 0.3 probability threshold.
    lines = []
    for d in range(12):
        lines.append(f"error(0.2) D{d} L0")
        lines.append(f"error(0.2) D{d}")
    result = check_high_probability_mechanisms(_dem("\n".join(lines)), max_load=0.3)
    assert not result.passed
    assert result.severity == "warning"
    assert "12 detector(s) exceed an aggregate noise load of 0.3" in result.message
    assert "detector load > 0.3:" in result.counter_example
    assert result.counter_example.endswith("(and 2 more)")
    overloaded = result.counter_example_data["overloaded"]
    assert len(overloaded) == 12
    assert all(load == pytest.approx(0.32) for _d, load in overloaded)


# ---------------------------------------------------------------------------
# Time-span coordinate edge cases: locality not established is never a pass
# ---------------------------------------------------------------------------


def test_hook_errors_round_axis_outside_coordinates_is_skipped() -> None:
    # The mechanism spans three rounds, but round_axis 5 does not exist in a
    # three-component coordinate, so locality cannot be established.
    model = _dem("error(0.1) D0 D1\ndetector(0, 0, 0) D0\ndetector(0, 1, 3) D1\n")
    result = check_hook_errors(model, round_axis=5)
    assert not result.passed
    assert result.status == "skipped"
    assert result.counter_example_data["examined"] == 0
    assert result.counter_example_data["unexamined"] == 0


def test_hook_errors_two_dimensional_coordinates_are_skipped() -> None:
    # (x, t) coordinates leave one spatial axis: locality needs at least two.
    model = _dem("error(0.1) D0 D1\ndetector(0, 0) D0\ndetector(0, 3) D1\n")
    result = check_hook_errors(model, round_axis=1)
    assert not result.passed
    assert result.status == "skipped"
    assert result.counter_example_data["reason"] == "insufficient_coords"


def test_mechanism_time_span_two_dimensional_coordinates_skip_both_classes() -> None:
    model = _dem("error(0.1) D0 D1\ndetector(0, 0) D0\ndetector(0, 3) D1\n")
    result = check_mechanism_time_span(model, round_axis=1)
    assert not result.passed
    assert result.status == "skipped"
    assert set(result.counter_example_data) == {"local", "bulk"}
    assert result.message.startswith("skipped: local: skipped:")


def test_hook_errors_non_finite_coordinate_leaves_mechanism_unexamined() -> None:
    # The only in-scope mechanism has an infinite coordinate: its span cannot
    # be measured, so the result is inconclusive rather than a pass.
    model = ErrorModel(
        detectors={0, 1},
        observables=set(),
        error_mechanisms=[_mech(0.1, {0, 1})],
        detector_coords={0: (0.0, 0.0, 0.0), 1: (0.0, math.inf, 3.0)},
    )
    result = check_hook_errors(model, round_axis=2)
    assert not result.passed
    assert result.status == "inconclusive"
    assert result.counter_example_data == {"examined": 0, "unexamined": 1}


# ---------------------------------------------------------------------------
# Repeat blocks: fast paths agree with the flattened model
# ---------------------------------------------------------------------------


def test_duplicates_single_iteration_repeat_matches_flat_text() -> None:
    repeated = check_duplicates(
        _dem("repeat 1 {\n  error(0.1) D0 L0\n  error(0.2) D0 L0\n}\ndetector D0")
    )
    flat = check_duplicates(_dem("error(0.1) D0 L0\nerror(0.2) D0 L0\ndetector D0"))
    assert not repeated.passed
    assert repeated.passed == flat.passed
    assert repeated.severity == flat.severity
    assert "p_eff = 0.26" in repeated.counter_example
    assert repeated.counter_example.startswith(flat.counter_example)
    assert "[REPEAT[0] iter 0]" in repeated.counter_example
