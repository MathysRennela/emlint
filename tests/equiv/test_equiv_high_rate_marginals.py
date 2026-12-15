"""``equivalent`` at rates of 1/2 and above: refuted by a single-target marginal.

There the normal form no longer determines the distribution, so unequal normal
forms alone prove nothing. But each class flips independently, so the
probability that one target flips is ``(1 - prod(1 - 2p)) / 2`` over the classes
that contain it, at any rate. If that differs for some detector or observable,
the distributions differ and ``equivalent`` fails; otherwise it stays
``inconclusive``.
"""

from __future__ import annotations

import pytest

import emlint


def test_differing_detector_marginal_refutes_at_high_rate():
    # D0 flips with 0.6 on one side and 0.7 on the other.
    result = emlint.equiv("error(0.6) D0\n", "error(0.7) D0\n")
    level = result.level("equivalent")
    assert level.status == "fails"
    assert "D0" in level.reason and "marginal" in level.reason
    assert result.outcome == "not_met"


def test_differing_observable_marginal_refutes_at_high_rate():
    a = "error(0.6) D0\nerror(0.1) D1 L0\n"
    b = "error(0.6) D0\nerror(0.2) D1 L0\n"
    level = emlint.equiv(a, b).level("equivalent")
    assert level.status == "fails"
    assert "marginal" in level.reason


def test_equal_distributions_with_unequal_normal_forms_stay_inconclusive():
    # A rate-1/2 flip of D0 masks whether the other noise flips D1 alone or
    # D0 and D1 together: D0 is uniform and independent of D1 on both sides, so
    # the distributions are equal although the normal forms differ. Every
    # marginal agrees, and nothing is refuted.
    a = "error(0.5) D0\nerror(0.3) D1\n"
    b = "error(0.5) D0\nerror(0.3) D0 D1\n"
    result = emlint.equiv(a, b)
    assert result.level("equivalent").status == "inconclusive"
    assert result.outcome == "inconclusive"


def test_below_one_half_is_unchanged():
    result = emlint.equiv("error(0.1) D0\n", "error(0.2) D0\n")
    assert result.level("equivalent").status == "fails"
    assert "marginal" not in result.level("equivalent").reason


def test_marginal_within_the_rounding_band_does_not_refute():
    # A masking pair (identical distributions) plus a class D2 whose folded
    # rates agree within the producer-rounding band: D2's marginals differ only
    # by rounding, so nothing is refuted and the result stays inconclusive.
    a = "error(0.5) D0\nerror(0.3) D1\nerror(0.1) D2\nerror(0.1) D2\n"
    for d2 in ("0.18", "0.18000000000000002"):
        b = f"error(0.5) D0\nerror(0.3) D0 D1\nerror({d2}) D2\n"
        level = emlint.equiv(a, b).level("equivalent")
        assert level.status == "inconclusive", (d2, level.reason)


def test_witness_never_prints_two_identical_values():
    result = emlint.equiv("error(0.6) D0\n", "error(0.7) D0\n")
    reason = result.level("equivalent").reason
    left, right = reason.rsplit("flips with ", 1)[1].split(" vs ")
    assert left != right


def test_many_shared_classes_stay_fast():
    # One target in many classes shared by both sides, plus one differing class
    # at a high rate: the shared factors cancel, so no exact product of
    # thousands of fractions is formed.
    import time

    shared = "".join(f"error(1e-06) D0 D{k}\n" for k in range(1, 30001))
    a = shared + "error(0.6) D0\n"
    b = shared + "error(0.7) D0\n"
    start = time.monotonic()
    level = emlint.equiv(a, b).level("equivalent")
    assert time.monotonic() - start < 20.0
    assert level.status == "fails"
