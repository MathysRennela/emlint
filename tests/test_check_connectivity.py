"""Tests for check_connectivity."""

from __future__ import annotations

import stim

from hypothesis import given
import hypothesis.strategies as st

from emlint.checks import check_connectivity
from emlint.checks._common import _MAX_SHOWN
from emlint.frontends import from_stim_dem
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
    assert result.counter_example.endswith(f": D{n}")


_HASH_SEED_DEM = """\
detector(3, 1, 1) D0
detector(2, 2, 1) D1
detector(1, 1, 3) D2
error(0.6) D2 L0
error(0.1) D1 ^ D2 L0
error(0.1) D1 D0 D1 L1
"""


def test_component_order_is_independent_of_hash_seed():
    """Reported components must not depend on per-process string hashing.

    Components were discovered by popping from a set that contains string
    boundary nodes, so their order varied with ``PYTHONHASHSEED``.
    """
    import json
    import os
    import subprocess
    import sys

    script = (
        "import json, sys, stim\n"
        "from emlint.checks import check_connectivity\n"
        "from emlint.frontends import from_stim_dem\n"
        "r = check_connectivity(from_stim_dem(stim.DetectorErrorModel(sys.argv[1])))\n"
        "print(json.dumps([r.counter_example, r.counter_example_data]))\n"
    )
    outputs = set()
    for seed in ("0", "1", "2", "3", "4", "5"):
        env = {**os.environ, "PYTHONHASHSEED": seed}
        proc = subprocess.run(
            [sys.executable, "-c", script, _HASH_SEED_DEM],
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        outputs.add(proc.stdout)
    assert len(outputs) == 1, outputs
    counter, data = json.loads(outputs.pop())
    assert data["components"] == [[0], [1, 2]]
    assert counter == "Component 1: D0@(3,1,1); Component 2: D1@(2,2,1) D2@(1,1,3)"


def test_component_order_sorted_by_smallest_detector_isolated_last():
    model = ErrorModel(
        detectors=set(range(7)),
        observables={0},
        error_mechanisms=[
            ErrorMechanism(0.1, frozenset({5, 4}), frozenset()),
            ErrorMechanism(0.1, frozenset({3}), frozenset({0})),
            ErrorMechanism(0.1, frozenset({1, 2}), frozenset()),
        ],
    )
    result = check_connectivity(model)
    assert_failed(result)
    assert result.counter_example_data["components"] == [[1, 2], [3], [4, 5], [0], [6]]


def test_vacuous_dem_is_skipped_not_failed():
    # A noiseless DEM has no decoding graph; skipping keeps noiseless
    # reference DEMs at exit 0.
    model = from_stim_dem(
        stim.DetectorErrorModel(
            "detector D0\ndetector D1\ndetector D2\nlogical_observable L0"
        )
    )
    for single in (None, False, True):
        r = check_connectivity(model, single_decoding_graph=single)
        assert r.status == "skipped" and not r.passed
        assert r.severity == ("error" if single else "warning")
        assert r.counter_example_data == {"reason": "no_error_mechanisms"}

    # A DEM whose only lines have rate 0 describes no noise either: it is
    # skipped as such (probability_bounds reports the zero rate), not judged.
    p0_model = from_stim_dem(
        stim.DetectorErrorModel("error(0) D0\ndetector D0\ndetector D1")
    )
    r_p0 = check_connectivity(p0_model, single_decoding_graph=True)
    assert r_p0.status == "skipped" and not r_p0.passed
    assert r_p0.counter_example_data == {"reason": "no_live_mechanisms"}


def test_zero_rate_line_is_no_edge():
    # error(0) D0 D1 never fires, so it does not join D0 and D1.
    joined = from_stim_dem(
        stim.DetectorErrorModel("error(0.1) D0\nerror(0.1) D1 L0\nerror(0.1) D0 D1")
    )
    split = from_stim_dem(
        stim.DetectorErrorModel("error(0.1) D0\nerror(0.1) D1 L0\nerror(0) D0 D1")
    )
    assert check_connectivity(joined).passed
    assert not check_connectivity(split).passed
