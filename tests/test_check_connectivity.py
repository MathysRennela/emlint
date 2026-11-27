"""Tests for check_connectivity."""

from __future__ import annotations

from hypothesis import given
import hypothesis.strategies as st

from emlint.checks import _MAX_SHOWN, check_connectivity
from emlint.model import ErrorMechanism, ErrorModel, RepeatBlock
from helpers import assert_failed


def _sparse_model(expected: frozenset[int] | None) -> ErrorModel:
    model = ErrorModel(
        detectors=set(range(6)),
        observables=set(),
        error_mechanisms=[
            ErrorMechanism(0.1, frozenset({5}), frozenset()),
        ],
    )
    model.expected_detector_ids = expected
    return model


# ---------------------------------------------------------------------------
# Passing cases
# ---------------------------------------------------------------------------


def test_expected_detector_ids_remove_phantom_components():
    result = check_connectivity(_sparse_model(frozenset({5})))
    assert result.passed


def test_expected_detector_ids_still_include_referenced_detectors():
    # An incomplete declaration must not hide a detector the DEM actually uses.
    model = ErrorModel(
        detectors=set(range(6)),
        observables=set(),
        error_mechanisms=[
            ErrorMechanism(0.1, frozenset({2, 5}), frozenset()),
        ],
    )
    model.expected_detector_ids = frozenset({5})

    result = check_connectivity(model)

    assert result.passed


def test_zero_stride_repeat_connectivity_does_not_flatten_copies(monkeypatch):
    block = RepeatBlock(
        body=(ErrorMechanism(0.01, frozenset({0, 1}), frozenset({0})),),
        count=10_000,
        detector_offset_per_iteration=0,
    )
    model = ErrorModel(
        detectors={0, 1},
        observables={0},
        error_mechanisms=[block],
    )

    def fail_flatten(self):
        raise AssertionError("zero-stride connectivity should not call flattened()")

    monkeypatch.setattr(ErrorModel, "flattened", fail_flatten)
    result = check_connectivity(model)
    assert result.passed


# ---------------------------------------------------------------------------
# Failing cases
# ---------------------------------------------------------------------------


def test_sparse_detector_ids_create_phantom_components_without_declaration():
    result = assert_failed(check_connectivity(_sparse_model(None)))
    components = result.counter_example_data["components"]
    assert len(components) == 6
    assert sorted(components) == [[d] for d in range(6)]


def test_many_isolated_detectors_truncate_counter_example():
    """Regression: sparse detector IDs must truncate counter_example with _MAX_SHOWN."""
    model = ErrorModel(
        detectors=set(range(25)),
        observables={0},
        error_mechanisms=[ErrorMechanism(0.01, frozenset({0, 24}), frozenset({0}))],
    )
    r = assert_failed(check_connectivity(model))
    assert r.severity == "warning"
    assert "24 connected components" in r.message
    assert f"(and {24 - _MAX_SHOWN} more)" in r.counter_example
    assert len(r.counter_example_data["components"]) == 24


# ---------------------------------------------------------------------------
# Hypothesis: property-based tests
# ---------------------------------------------------------------------------


@given(n=st.integers(min_value=2, max_value=12))
def test_chain_graph_always_passes(n: int):
    mechs = [
        ErrorMechanism(0.01, frozenset({i, i + 1}), frozenset()) for i in range(n - 1)
    ]
    model = ErrorModel(
        detectors=set(range(n)), observables=set(), error_mechanisms=mechs
    )
    result = check_connectivity(model)
    assert result.passed
    assert result.counter_example is None


@given(
    n=st.integers(min_value=2, max_value=10),
    p=st.floats(min_value=1e-4, max_value=0.5),
)
def test_isolated_detector_always_fails(n: int, p: float):
    mechs = [
        ErrorMechanism(p, frozenset({i, i + 1}), frozenset()) for i in range(n - 1)
    ]
    model = ErrorModel(
        detectors=set(range(n + 1)), observables=set(), error_mechanisms=mechs
    )
    result = assert_failed(check_connectivity(model))
    assert result.severity == "warning"
    assert f"[{n}]" in result.counter_example
