"""Tests for ``emlint/normal_form.py``, the core ``equiv`` and ``relate`` share."""

from __future__ import annotations

import importlib
import math
from fractions import Fraction

import pytest

from emlint import normal_form as nf
from emlint.equiv import ladder, verify

# ``emlint.relate`` is also the name of the public function, so import the
# module by its path.
relate = importlib.import_module("emlint.relate")
from emlint.model import ErrorMechanism


def _m(p: float, dets=(), obs=()) -> ErrorMechanism:
    return ErrorMechanism(p, frozenset(dets), frozenset(obs))


def test_both_tools_use_the_one_core():
    assert (
        relate._UNSHARED_FLOOR == ladder.UNSHARED_FLOOR == verify._EPSILON == nf.FLOOR
    )
    assert relate._below_floor is nf.below_floor
    assert relate._relative_deviation is nf.relative_deviation
    assert ladder.normal_form_exact is nf.normal_form_exact
    assert verify.relative_deviation is nf.relative_deviation


def test_fold_is_xor_and_rate_one_pairs_cancel():
    q = 0.05
    assert nf.xor_fold([q, q]) == pytest.approx(2 * q - 2 * q * q)
    assert nf.xor_fold([1.0, 1.0]) == 0.0
    assert nf.xor_fold([1.0, 1.0, 0.1]) == pytest.approx(0.1)
    assert nf.xor_fold([]) == 0.0


def test_normal_form_drops_empty_classes_and_keeps_rate_zero():
    form = nf.normal_form([_m(0.1, [0]), _m(0.2), _m(0.0, [1]), _m(0.1, [0])])
    assert set(form) == {(frozenset({0}), frozenset()), (frozenset({1}), frozenset())}


def test_exact_normal_form_is_rational_and_drops_rate_zero():
    exact = nf.normal_form_exact(
        [_m(0.1, [0]), _m(0.1, [0]), _m(1.0, [1]), _m(1.0, [1])]
    )
    (key,) = exact
    q = Fraction(0.1)
    assert exact[key] == 2 * q - 2 * q * q  # no rounding at all
    assert nf.normal_form_exact([_m(0.0, [2])]) == {}


def test_floor_deviation_and_unshared():
    assert nf.below_floor(1e-16) and not nf.below_floor(1e-14)
    assert not nf.below_floor(-1e-16) and not nf.below_floor(math.nan)
    assert nf.relative_deviation(0.0, 0.0) == 0.0
    assert nf.relative_deviation(0.1, 0.2) == pytest.approx(0.5)
    assert nf.relative_deviation(math.nan, 0.1) == math.inf
    a = {(frozenset({0}), frozenset()): 0.1, (frozenset({1}), frozenset()): 1e-16}
    b = {(frozenset({0}), frozenset()): 0.1, (frozenset({2}), frozenset()): 1e-3}
    assert nf.unshared_above_floor(a, b) == [(frozenset({2}), frozenset())]
