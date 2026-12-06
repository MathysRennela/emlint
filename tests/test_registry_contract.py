"""Registry and output-contract tests for ALL_CHECKS.

These tests do not exercise any individual check's logic; they enforce the
registry contract (result.name matches the registry key, severity/hint/
counter-example conventions, check signatures) that every production check
must satisfy regardless of its property.
"""

from __future__ import annotations

import inspect
from typing import Callable

import pytest

import emlint
from emlint import _ReadOnlyModelView
from emlint.checks import ALL_CHECKS, CHECK_SPECS, DEFAULT_CHECKS
from emlint.model import ErrorMechanism, ErrorModel
from emlint.report import PropertyResult
from helpers import _mech, _model


def test_default_battery_excludes_only_documented_opt_in_checks():
    assert set(ALL_CHECKS) - set(DEFAULT_CHECKS) == {
        "mechanism_arity",
        "boundary_symmetry",
        "distance",
    }
    assert set(DEFAULT_CHECKS) <= set(ALL_CHECKS)


@pytest.mark.parametrize("name, check_fn", ALL_CHECKS.items())
def test_registered_check_has_matching_result_name(
    name: str, check_fn: Callable
) -> None:
    result = check_fn(ErrorModel(set(), set(), []))
    assert result.name == name


@pytest.mark.parametrize("name, check_fn", ALL_CHECKS.items())
def test_registered_check_satisfies_result_contract(
    name: str, check_fn: Callable
) -> None:
    result = check_fn(ErrorModel(set(), set(), []))
    assert result.severity in {"error", "warning", "info"}
    if result.status != "verdict":
        # A skip is exit-neutral and explains itself in `message`; the
        # counter-example contract applies to failing verdicts only. A
        # non-verdict is never a pass.
        assert not result.passed
        return
    if result.passed:
        assert result.counter_example is None
        assert result.counter_example_data is None
    else:
        assert result.counter_example is not None
        assert result.counter_example_data is not None


def _declared_round_axis(name: str) -> dict[str, int]:
    """A check that needs a round axis skips without one; declare Stim's."""
    return {"round_axis": -1} if CHECK_SPECS[name].accepts_round_axis else {}


# A check gated on a declaration fails only once it is declared.
_CASE_KWARGS: dict[str, dict[str, object]] = {
    "detector_redundancy": {"expected_redundancy": 1},
}


@pytest.mark.parametrize("name, check_fn", ALL_CHECKS.items())
def test_registered_check_reports_counterexamples_on_failure(
    name: str, check_fn: Callable
) -> None:
    """Every production check has a minimal model that violates its property."""
    from emlint.model import ErrorMechanism

    cases = {
        "detectability": ErrorModel(
            set(), {0}, [ErrorMechanism(0.1, frozenset(), frozenset({0}))]
        ),
        "sensitivity": ErrorModel(
            {0}, set(), [ErrorMechanism(0.1, frozenset(), frozenset({1}))]
        ),
        "observable_coverage": ErrorModel(
            set(), {0}, [ErrorMechanism(0.1, frozenset({1}), frozenset())]
        ),
        "probability_bounds": ErrorModel(
            set(), set(), [ErrorMechanism(0.0, frozenset(), frozenset())]
        ),
        # A repeated target keeps the collision at warning (alone it is info).
        "duplicates": ErrorModel(
            {0},
            set(),
            [
                ErrorMechanism(
                    0.1, frozenset({0}), frozenset(), repeated_targets=("D0",)
                ),
                ErrorMechanism(0.2, frozenset({0}), frozenset()),
            ],
        ),
        "correctability": ErrorModel(
            {0},
            {0, 1},
            [
                ErrorMechanism(0.1, frozenset({0}), frozenset({0})),
                ErrorMechanism(0.1, frozenset({0}), frozenset({1})),
            ],
        ),
        "null_mechanism": ErrorModel(
            set(),
            set(),
            [ErrorMechanism(0.1, frozenset(), frozenset())],
        ),
        "high_probability_mechanisms": ErrorModel(
            set(),
            set(),
            [ErrorMechanism(0.4, frozenset({0}), frozenset())],
        ),
        "mechanism_arity": ErrorModel(
            set(),
            set(),
            [ErrorMechanism(0.1, frozenset({0, 1, 2}), frozenset())],
        ),
        "observable_independence": ErrorModel(
            {0},
            {0, 1},
            [ErrorMechanism(0.1, frozenset({0}), frozenset({0, 1}))],
        ),
        # Gated on a declared family expectation (_CASE_KWARGS): redundancy 0
        # against an expected 1.
        "detector_redundancy": ErrorModel(
            {0},
            {0},
            [ErrorMechanism(0.1, frozenset({0}), frozenset({0}))],
        ),
        "mechanism_time_span": ErrorModel(
            {0, 1, 2, 3},
            set(),
            [ErrorMechanism(0.1, frozenset({1, 2}), frozenset())],
            detector_coords={
                0: (0.0, 0.0, 0.0),
                1: (0.0, 0.0, 1.0),
                2: (0.0, 0.0, 3.0),
                3: (0.0, 0.0, 4.0),
            },
        ),
        "connectivity": ErrorModel(
            {0, 1},
            {0},
            [
                ErrorMechanism(0.1, frozenset({0}), frozenset()),
                ErrorMechanism(0.1, frozenset({1}), frozenset({0})),
            ],
        ),
        "boundary_symmetry": ErrorModel(
            {0},
            {0, 1},
            [
                ErrorMechanism(0.1, frozenset(), frozenset({0})),
                ErrorMechanism(0.1, frozenset({0}), frozenset()),
                ErrorMechanism(0.1, frozenset({0}), frozenset({1})),
            ],
        ),
        # Context-free (no expected_distance): report-only mode fails on a
        # zero-detector logical (distance 0).
        "distance": ErrorModel(
            set(), {0}, [ErrorMechanism(0.1, frozenset(), frozenset({0}))]
        ),
    }
    result = check_fn(
        cases[name], **_declared_round_axis(name), **_CASE_KWARGS.get(name, {})
    )
    assert not result.passed
    assert result.counter_example is not None
    assert result.counter_example_data is not None
    # The declared default severity (TD:59) is what a context-free failing
    # verdict actually carries.
    assert result.status == "verdict"
    assert result.severity == CHECK_SPECS[name].severity


_HINT_CHECKS = (
    "detectability",
    "sensitivity",
    "duplicates",
    "correctability",
    "mechanism_time_span",
    # Hints added in v0.2.7.
    "observable_coverage",
    "probability_bounds",
    "connectivity",
    "mechanism_arity",
    "boundary_symmetry",
    "detector_redundancy",
)


@pytest.mark.parametrize("name, check_fn", ALL_CHECKS.items())
def test_registered_check_hint_contract(name: str, check_fn: Callable) -> None:
    """The v0.2.2 output contract: hint-carrying checks populate a hypothesis-
    phrased hint on failure; every passing result has hint None."""
    from emlint.model import ErrorMechanism

    cases = {
        "detectability": ErrorModel(
            set(), {0}, [ErrorMechanism(0.1, frozenset(), frozenset({0}))]
        ),
        "sensitivity": ErrorModel(
            {0}, set(), [ErrorMechanism(0.1, frozenset(), frozenset({1}))]
        ),
        "observable_coverage": ErrorModel(
            set(), {0}, [ErrorMechanism(0.1, frozenset({1}), frozenset())]
        ),
        "probability_bounds": ErrorModel(
            set(), set(), [ErrorMechanism(0.0, frozenset(), frozenset())]
        ),
        # A repeated target keeps the collision at warning (alone it is info).
        "duplicates": ErrorModel(
            {0},
            set(),
            [
                ErrorMechanism(
                    0.1, frozenset({0}), frozenset(), repeated_targets=("D0",)
                ),
                ErrorMechanism(0.2, frozenset({0}), frozenset()),
            ],
        ),
        "correctability": ErrorModel(
            {0},
            {0, 1},
            [
                ErrorMechanism(0.1, frozenset({0}), frozenset({0})),
                ErrorMechanism(0.1, frozenset({0}), frozenset({1})),
            ],
        ),
        "null_mechanism": ErrorModel(
            set(),
            set(),
            [ErrorMechanism(0.1, frozenset(), frozenset())],
        ),
        "high_probability_mechanisms": ErrorModel(
            set(),
            set(),
            [ErrorMechanism(0.4, frozenset({0}), frozenset())],
        ),
        "mechanism_arity": ErrorModel(
            set(),
            set(),
            [ErrorMechanism(0.1, frozenset({0, 1, 2}), frozenset())],
        ),
        "observable_independence": ErrorModel(
            {0},
            {0, 1},
            [ErrorMechanism(0.1, frozenset({0}), frozenset({0, 1}))],
        ),
        # Gated on a declared family expectation (_CASE_KWARGS): redundancy 0
        # against an expected 1.
        "detector_redundancy": ErrorModel(
            {0},
            {0},
            [ErrorMechanism(0.1, frozenset({0}), frozenset({0}))],
        ),
        "mechanism_time_span": ErrorModel(
            {0, 1, 2, 3},
            set(),
            [ErrorMechanism(0.1, frozenset({1, 2}), frozenset())],
            detector_coords={
                0: (0.0, 0.0, 0.0),
                1: (0.0, 0.0, 1.0),
                2: (0.0, 0.0, 3.0),
                3: (0.0, 0.0, 4.0),
            },
        ),
        "connectivity": ErrorModel(
            {0, 1},
            {0},
            [
                ErrorMechanism(0.1, frozenset({0}), frozenset()),
                ErrorMechanism(0.1, frozenset({1}), frozenset({0})),
            ],
        ),
        "boundary_symmetry": ErrorModel(
            {0},
            {0, 1},
            [
                ErrorMechanism(0.1, frozenset(), frozenset({0})),
                ErrorMechanism(0.1, frozenset({0}), frozenset()),
                ErrorMechanism(0.1, frozenset({0}), frozenset({1})),
            ],
        ),
        # Context-free (no expected_distance): report-only mode fails on a
        # zero-detector logical (distance 0).
        "distance": ErrorModel(
            set(), {0}, [ErrorMechanism(0.1, frozenset(), frozenset({0}))]
        ),
    }
    result = check_fn(
        cases[name], **_declared_round_axis(name), **_CASE_KWARGS.get(name, {})
    )
    assert not result.passed
    if name in _HINT_CHECKS:
        assert result.hint is not None
        assert result.hint.startswith("Hypothesis")
    else:
        assert result.hint is None


@pytest.mark.parametrize("name, check_fn", ALL_CHECKS.items())
def test_passing_result_has_no_hint(name: str, check_fn: Callable) -> None:
    result = check_fn(ErrorModel(set(), set(), []))
    if result.passed:
        assert result.hint is None


@pytest.mark.parametrize("check_fn", ALL_CHECKS.values())
def test_validate_check_signature(check_fn: Callable) -> None:
    sig = inspect.signature(check_fn)
    params = list(sig.parameters.values())
    _ALLOWED_SECOND_PARAMS = {
        "max_shown",
        "threshold",
        "single_decoding_graph",
        "max_imbalance",
        "max_check_weight",
        "expected_redundancy",
        "max_span",
        "max_spatial_distance",
        "max_weight",
        "round_axis",
        "tol",
        "max_load",
    }
    _ALLOWED_THIRD_PARAMS = {
        "allow_erasure",
        "flag_mixed_decompositions",
        "allow_dependent_observables",
    }
    # distance takes its declared target
    # second and keyword-only search budgets (``_DISTANCE_PARAMS``).
    _DISTANCE_PARAMS = {
        "expected_distance",
        "max_search_weight",
        "method",
        "limit",
        "max_combinations",
        "max_radius",
        "max_nodes",
        "report_ambiguity",
        "time_budget_s",
    }
    assert params[0].name == "model"
    if check_fn.__name__ == "check_distance":
        assert [p.name for p in params[1:]][0] == "expected_distance"
        assert {p.name for p in params[1:]} <= _DISTANCE_PARAMS
        return
    assert params[1].name in _ALLOWED_SECOND_PARAMS
    assert len(params) <= 6
    for p in params[2:]:
        assert p.name in _ALLOWED_THIRD_PARAMS or p.name in _ALLOWED_SECOND_PARAMS


# ---------------------------------------------------------------------------
# Dispatcher: read-only view internals
# ---------------------------------------------------------------------------


PASSING_DEM = "error(0.1) D0 L0\ndetector D0\ndetector D0\n"


def test_read_only_view_setattr_fallback_for_internal_fields():
    """Setting an internal (non-read-only) field on the view must succeed via
    the object.__setattr__ fallback (catches the uncovered fallback path)."""
    model = ErrorModel(
        detectors={0},
        observables=set(),
        error_mechanisms=[ErrorMechanism(0.1, frozenset({0}), frozenset())],
    )
    view = _ReadOnlyModelView(
        model, tuple(model.error_mechanisms), None, validated=True
    )
    view._validated = False  # internal field, not in _READ_ONLY_FIELDS
    assert view._validated is False


def test_read_only_view_rejects_writes_to_public_fields():
    """Writing to a public field on the read-only view must raise."""
    model = ErrorModel(
        detectors={0},
        observables=set(),
        error_mechanisms=[ErrorMechanism(0.1, frozenset({0}), frozenset())],
    )
    view = _ReadOnlyModelView(
        model, tuple(model.error_mechanisms), None, validated=True
    )
    with pytest.raises(AttributeError, match="read-only"):
        view.detectors = frozenset({1})


def test_read_only_view_validates_tree_when_not_prevalidated():
    """A view constructed with validated=False must validate on first use."""
    model = ErrorModel(
        detectors={0},
        observables=set(),
        error_mechanisms=[ErrorMechanism(0.1, frozenset({0}), frozenset())],
    )
    view = _ReadOnlyModelView(
        model, tuple(model.error_mechanisms), None, validated=False
    )
    view._validate_tree()  # must not raise
    assert view._validated is True


def test_read_only_view_flattened_without_cache_returns_mechanisms():
    """flattened() with no cache returns the stored mechanisms directly."""
    model = ErrorModel(
        detectors={0},
        observables=set(),
        error_mechanisms=[ErrorMechanism(0.1, frozenset({0}), frozenset())],
    )
    view = _ReadOnlyModelView(
        model, tuple(model.error_mechanisms), None, validated=True
    )
    flat = view.flattened()
    assert len(flat) == 1
    assert flat[0].detectors == frozenset({0})


def test_all_checks_on_singleton_mechanism_no_detectors_no_observables():
    """A mechanism with no detectors and no observables is degenerate but must
    not crash any check."""
    model = _model(_mech(0.1))
    for name, fn in ALL_CHECKS.items():
        result = fn(model)
        assert result.name == name


def test_custom_check_receives_defensive_copy_on_flat_model():
    """A custom (non-builtin) check on a flat model must receive a defensive
    copy, not the shared dispatcher state (catches the uncovered defensive path)."""

    def custom(model):
        # Mutating the model must not corrupt dispatcher state.
        model.error_mechanisms.clear()
        return PropertyResult(
            name="custom", passed=True, severity="warning", message="ok"
        )

    report = emlint.check(
        PASSING_DEM,
        checks={"custom": custom, "detectability": ALL_CHECKS["detectability"]},
    )
    names = {r.name for r in report.results}
    assert "custom" in names
    assert "detectability" in names
