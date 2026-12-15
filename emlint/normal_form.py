"""The normal form of a DEM, shared by ``emlint equiv`` and ``emlint relate``.

Independent mechanisms that flip the same nonempty set of detectors and
observables are indistinguishable to anything that reads the records, and
together they flip that set with the exclusive-or (XOR) of their rates,
``p ⊕ q = p + q - 2pq``. The *normal form* of a DEM is one class per nonempty
flipped set with that folded rate. Two DEMs with rates in ``[0, 1/2)`` give
identically distributed records iff they declare the same detectors and
observables and have the same normal form, classes of rate 0 aside (a proved
result). Rate-1 pairs cancel through the
same arithmetic: ``1 ⊕ 1 = 0``.

``normal_form`` folds in floating point (``relate``, ``verify``);
``normal_form_exact`` folds in rational arithmetic (``equiv``'s levels).
``FLOOR`` is the one cutoff below which a class on one side only counts as
rounding noise, not structure, and ``relative_deviation`` is the per-class
rate deviation ``|p - q| / max(p, q)``. The floor and the deviation are those
of the DEMVal oracle of J. Luo and Y. Suzuki (arXiv:2611.20501). Both tools use these, so a fix to any
of them reaches both.

Depends only on ``emlint.model``.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from fractions import Fraction

from emlint.model import ErrorMechanism

Key = tuple[frozenset[int], frozenset[int]]
"""A normal-form class: the (detectors, observables) a mechanism flips."""

FLOOR = 1e-15
"""A class on one side only at or below this rate changes no comparison."""


def xor_fold(rates: Iterable[float]) -> float:
    """``p1 ⊕ p2 ⊕ …``, the rate at which an odd number of them fire; 0 for none."""
    f = 0.0
    for p in rates:
        f = f + p - 2.0 * f * p
    return f


def normal_form(mechanisms: Iterable[ErrorMechanism]) -> dict[Key, float]:
    """The folded rate of each nonempty class of *mechanisms*, in floating
    point. Classes of rate 0 are kept: callers decide whether a rate-0 class
    differs from an absent one."""
    groups: dict[Key, list[float]] = {}
    for m in mechanisms:
        if m.detectors or m.observables:
            groups.setdefault((m.detectors, m.observables), []).append(m.probability)
    return {key: xor_fold(rates) for key, rates in groups.items()}


def normal_form_exact(mechanisms: Iterable[ErrorMechanism]) -> dict[Key, Fraction]:
    """The exact normal form: the fold of each nonempty class in rational
    arithmetic on the rates as written, classes of folded rate 0 dropped
    (``1 ⊕ 1 = 0`` exactly). ``emlint equiv`` decides its levels on it."""
    acc: dict[Key, Fraction] = {}
    for m in mechanisms:
        if m.detectors or m.observables:
            key = (m.detectors, m.observables)
            f, p = acc.get(key, Fraction(0)), Fraction(m.probability)
            acc[key] = f + p - 2 * f * p
    return {k: v for k, v in acc.items() if v != 0}


def below_floor(p: float) -> bool:
    """Whether *p* is a valid probability at most ``FLOOR``.

    A negative or ``NaN`` rate is never below the floor, so it is never
    ignored.
    """
    return 0.0 <= p <= FLOOR


def relative_deviation(p: float, q: float) -> float:
    """Per-class rate deviation ``|p - q| / max(p, q)``.

    Two zero rates deviate by 0. A non-finite argument gives ``math.inf``, so
    it never compares within a tolerance.
    """
    if not (math.isfinite(p) and math.isfinite(q)):
        return math.inf
    denom = max(p, q)
    return abs(p - q) / denom if denom > 0 else 0.0


def unshared_above_floor(a: Mapping[Key, float], b: Mapping[Key, float]) -> list[Key]:
    """The classes on one side only whose rate is not below ``FLOOR``."""
    return [k for k in set(a) ^ set(b) if not below_floor(a[k] if k in a else b[k])]
