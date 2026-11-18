"""Tests for check_connectivity."""

from __future__ import annotations

from emlint.checks import check_connectivity
from emlint.model import ErrorMechanism, ErrorModel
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


def test_sparse_detector_ids_create_phantom_components_without_declaration():
    result = assert_failed(check_connectivity(_sparse_model(None)))
    components = result.counter_example_data["components"]
    assert len(components) == 6
    assert sorted(components) == [[d] for d in range(6)]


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
