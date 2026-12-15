"""Toy-model tests for the declared label-alignment wrapper.

Hand-built ``ErrorModel`` values only -- no stim dependency. Both directions are
covered: a relabeled but semantically identical model must be accepted under a
declared alignment and rejected without one.
"""

from __future__ import annotations

import pytest

from emlint.model import ErrorModel, RepeatBlock
from emlint.equiv.verify import Alignment, verify_with_alignment
from helpers import _mech, assert_failed


def _single(p: float, det: int, obs: int) -> ErrorModel:
    return ErrorModel(
        detectors={det},
        observables={obs},
        error_mechanisms=[_mech(p, frozenset({det}), frozenset({obs}))],
    )


# ---------------------------------------------------------------------------
# Passing cases
# ---------------------------------------------------------------------------


def test_identity_alignment_passes_identical_models() -> None:
    model = _single(0.1, 0, 0)
    result = verify_with_alignment(model, model)
    assert result.passed
    assert result.name == "verify_with_alignment"
    assert result.counter_example_data["alignment"] == "identity"


def test_detector_relabeling_passes_under_declared_alignment() -> None:
    # D5 in the rewritten model is D0 in the original (different label convention).
    original = _single(0.1, 0, 0)
    rewritten = _single(0.1, 5, 0)
    assert not verify_with_alignment(original, rewritten).passed

    alignment = Alignment(detectors={5: 0}, label="det5-to-det0")
    result = verify_with_alignment(original, rewritten, alignments=[alignment])
    assert result.passed
    assert result.counter_example_data["alignment"] == "det5-to-det0"


def test_observable_relabeling_passes_under_declared_alignment() -> None:
    original = _single(0.1, 0, 0)
    rewritten = _single(0.1, 0, 3)
    assert not verify_with_alignment(original, rewritten).passed

    result = verify_with_alignment(
        original,
        rewritten,
        alignments=[Alignment(observables={3: 0}, label="L3-to-L0")],
    )
    assert result.passed


def test_observable_representative_change_passes() -> None:
    # The reference redefines its observable L1 by XORing in the detector D0
    # (a deterministic stabiliser), and calls the result L0 to match the other
    # model's index convention. Both declared changes are needed: the parity
    # change alone does not rename the observable index.
    original = _single(0.1, 0, 0)
    # In the reference, redefining L1 as L0 XOR D0 means a mechanism that flips
    # D0 but not L1 becomes one that flips L0 in the original's convention.
    rewritten = ErrorModel(
        detectors={0},
        observables={1},
        error_mechanisms=[_mech(0.1, frozenset({0}), frozenset())],
    )
    alignment = Alignment(
        observables={1: 0},
        observable_stabilizers={1: frozenset({0})},
        label="L1-plus-D0",
    )
    assert not verify_with_alignment(original, rewritten).passed
    assert verify_with_alignment(original, rewritten, alignments=[alignment]).passed


def test_second_candidate_is_selected_when_first_fails() -> None:
    original = _single(0.1, 0, 0)
    rewritten = _single(0.1, 5, 0)
    result = verify_with_alignment(
        original,
        rewritten,
        alignments=[
            Alignment(detectors={5: 9}, label="wrong"),
            Alignment(detectors={5: 0}, label="right"),
        ],
    )
    assert result.passed
    assert result.counter_example_data["alignment"] == "right"


def test_coordinate_map_is_relabeled_with_detectors() -> None:
    a = ErrorModel(
        detectors={0},
        observables=set(),
        error_mechanisms=[_mech(0.1, frozenset({0}), frozenset())],
        detector_coords={0: (1.0, 2.0)},
    )
    b = ErrorModel(
        detectors={7},
        observables=set(),
        error_mechanisms=[_mech(0.1, frozenset({7}), frozenset())],
        detector_coords={7: (1.0, 2.0)},
    )
    assert verify_with_alignment(a, b, alignments=[Alignment(detectors={7: 0})]).passed


def test_relabeling_works_on_repeat_blocks() -> None:
    # The wrapper aligns the flattened symptom classes, so repeat structure on
    # the rewritten side must not create a false mismatch.
    original = ErrorModel(
        detectors={0, 1},
        observables=set(),
        error_mechanisms=[_mech(0.1, frozenset({0}), frozenset())],
    )
    rewritten = ErrorModel(
        detectors={5, 6},
        observables=set(),
        error_mechanisms=[
            RepeatBlock(
                body=(
                    _mech(0.1, frozenset({5}), frozenset()),
                    RepeatBlock(body=(), count=1),
                ),
                count=1,
            )
        ],
    )
    assert verify_with_alignment(
        original, rewritten, alignments=[Alignment(detectors={5: 0, 6: 1})]
    ).passed


# ---------------------------------------------------------------------------
# Failing cases
# ---------------------------------------------------------------------------


def test_no_alignment_reports_structural_mismatch() -> None:
    original = _single(0.1, 0, 0)
    rewritten = _single(0.1, 5, 0)
    result = verify_with_alignment(original, rewritten)
    assert_failed(result)
    assert result.severity == "warning"
    assert result.counter_example_data["alignment"] == "identity"
    # Detector sets differ, so the set-mismatch branch fires before Gather.
    assert result.counter_example_data["missing"] == [0]
    assert result.counter_example_data["extra"] == [5]


def test_best_failing_alignment_is_reported() -> None:
    # Candidate "fewer" leaves one rate-deviation class; candidate "worse"
    # leaves two unshared classes. The wrapper must report the former.
    original = ErrorModel(
        detectors={0, 1, 2},
        observables=set(),
        error_mechanisms=[
            _mech(0.1, frozenset({0}), frozenset()),
            _mech(0.2, frozenset({1}), frozenset()),
        ],
    )
    rewritten = ErrorModel(
        detectors={0, 8, 9},
        observables=set(),
        error_mechanisms=[
            _mech(0.1, frozenset({0}), frozenset()),
            _mech(0.25, frozenset({8}), frozenset()),
        ],
    )
    result = verify_with_alignment(
        original,
        rewritten,
        alignments=[
            Alignment(detectors={9: 2}, label="worse"),
            Alignment(detectors={8: 1, 9: 2}, label="fewer"),
        ],
    )
    assert_failed(result)
    assert result.counter_example_data["alignment"] == "fewer"


def test_rate_deviation_still_fails_after_alignment() -> None:
    original = _single(0.1, 0, 0)
    rewritten = _single(0.2, 5, 0)
    result = verify_with_alignment(
        original,
        rewritten,
        alignments=[Alignment(detectors={5: 0}, label="detectors-only")],
    )
    assert_failed(result)
    assert result.counter_example_data["alignment"] == "detectors-only"
    assert len(result.counter_example_data["bad"]) == 1


# ---------------------------------------------------------------------------
# Invalid declarations (caller errors, fail loudly)
# ---------------------------------------------------------------------------


def test_non_injective_detector_map_rejected() -> None:
    model = _single(0.1, 0, 0)
    with pytest.raises(ValueError, match="not injective"):
        verify_with_alignment(
            model, model, alignments=[Alignment(detectors={0: 1, 2: 1})]
        )


def test_detector_map_colliding_with_untouched_label_rejected() -> None:
    model = ErrorModel(
        detectors={0, 1},
        observables=set(),
        error_mechanisms=[_mech(0.1, frozenset({0}), frozenset())],
    )
    with pytest.raises(ValueError, match="collides"):
        verify_with_alignment(model, model, alignments=[Alignment(detectors={0: 1})])


def test_unknown_stabiliser_detector_rejected() -> None:
    model = _single(0.1, 0, 0)
    with pytest.raises(ValueError, match="undeclared detector"):
        verify_with_alignment(
            model,
            model,
            alignments=[Alignment(observable_stabilizers={0: frozenset({7})})],
        )


def test_out_of_domain_detector_map_key_rejected() -> None:
    model = _single(0.1, 0, 0)
    with pytest.raises(ValueError, match="undeclared indices"):
        verify_with_alignment(model, model, alignments=[Alignment(detectors={99: 100})])


def test_out_of_domain_observable_map_key_rejected() -> None:
    model = _single(0.1, 0, 0)
    with pytest.raises(ValueError, match="undeclared indices"):
        verify_with_alignment(
            model, model, alignments=[Alignment(observables={99: 100})]
        )
