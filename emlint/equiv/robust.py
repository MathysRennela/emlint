"""Declared label map plus rate tolerance: a quantitative comparison mode.

Correct DEMs from independent implementations can differ in labels and in
rounded rates. Instead of a bare pass/fail, this mode reports the largest
per-mechanism probability difference after relabelling and the bound it
implies on any fixed decoder's logical error rate.

What is proved, for rates in ``[0, 1/2)``:

- Equivalence is invariant under injective relabelling, so with a declared
  map one relabels and compares normal forms. ``exactly_equivalent`` below is
  that comparison.
- If every normal-form probability differs by at most ``eps`` after a
  relabelling, every test ``f`` with ``|f| <= M`` changes in expectation by at
  most ``2 * M * eps * |V|``, where ``V`` is the union of the two normal-form
  supports. Taking ``f`` to be a fixed decoder's failure indicator (``M = 1``)
  bounds the change in its logical error rate.

How that statement applies here:

1. Comparison is on the unrolled term (``term.flatten``), the flat term the
   decoder sees, with Stim's detector numbering across ``REPEAT`` iterations.
2. Each term is first reduced by dropping lines with ``p = 0``, dropping lines
   with no targets, and cancelling targets written an even number of times.
   Each of these steps preserves the distribution.
3. The union of the two normal-form supports is then the set of distinct
   nonempty effective target sets with ``p > 0``; its size is
   ``support_size`` (``|V|``).
4. The declared map need only be injective on the labels that occur in the
   normal-form support; the comparison and the bound hold for exactly that
   case, so no extension to a bijection is needed.

Limits: the bound is for a *fixed* test. A decoder whose weights are rebuilt
from each DEM's own rates is a different test for each DEM and is not
covered. The converse (close distributions imply close normal forms) is not
proved.

Arithmetic: normal-form probabilities and differences are computed exactly with
``fractions.Fraction`` from the float rates as given, so ``within_tolerance``
and ``exactly_equivalent`` carry no floating-point rounding. Reported floats
(``max_difference``, ``bound``) are roundings of those exact values.

Normal form: this module fuses by *effective target set* (all targets XOR-ed,
decomposition separators ``^`` ignored), the normal form the bound is stated
for.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from fractions import Fraction

from emlint.equiv.alignment import TermAlignment
from emlint.equiv.term import Scope, Target, flatten

Vector = frozenset[Target]
"""A nonzero effective target vector: the targets flipped by a mechanism."""

NormalForm = dict[Vector, Fraction]
"""Effective-vector normal form: vector -> normal-form probability (> 0)."""

_MAX_SHOWN = 10


def _render_vector(vector: Vector) -> str:
    return " ".join(f"{kind}{index}" for kind, index in sorted(vector))


def effective_normal_form(scope: Scope) -> NormalForm:
    """Normal form of the unrolled term, with exact probabilities.

    Each nonzero effective vector ``v`` gets ``(1 - prod(1 - 2 p_i)) / 2`` over
    the instructions whose effective vector is ``v``. Vectors
    with normal-form probability zero are absent.

    Raises ``ValueError`` if any instruction's probability is outside
    ``[0, 1/2)``: the results above assume that range, so an
    invalid term is refused rather than compared.
    """
    bias: dict[Vector, Fraction] = {}
    for inst in flatten(scope):
        p = inst.probability
        if not (isinstance(p, (int, float, Fraction)) and 0 <= p < 0.5):
            raise ValueError(
                f"probability {p!r} outside [0, 1/2) in error({p}) "
                f"{' '.join(f'{k}{i}' for k, i in inst.targets)}: the robustness "
                "theorems assume valid terms"
            )
        if p == 0:  # a rate-0 line describes no event
            continue
        counts = Counter(inst.targets)
        vector = frozenset(
            t for t, c in counts.items() if c % 2 == 1
        )  # cancel even repeats
        if not vector:  # flips nothing
            continue
        bias[vector] = bias.get(vector, Fraction(1)) * (1 - 2 * Fraction(p))
    # Every factor lies in (0, 1], so every product is in (0, 1) once p > 0
    # appears: the normal-form probability is strictly positive.
    return {v: (1 - b) / 2 for v, b in bias.items()}


def _labels(scope: Scope) -> tuple[set[int], set[int]]:
    dets: set[int] = set()
    obs: set[int] = set()
    for inst in flatten(scope):
        for kind, index in inst.targets:
            (dets if kind == "D" else obs).add(index)
    return dets, obs


def _support_labels(nf: NormalForm) -> tuple[set[int], set[int]]:
    dets: set[int] = set()
    obs: set[int] = set()
    for vector in nf:
        for kind, index in vector:
            (dets if kind == "D" else obs).add(index)
    return dets, obs


def _is_index(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_declared(
    name: str, mapping: Mapping[int, int], labels: set[int], support: set[int]
) -> None:
    """Keys must be labels of the term; the map must be injective on the support.

    Labels outside the mapping keep their index. Injectivity is required on
    the labels of the reduced term (the normal-form support), which is where
    the relabelling acts; labels that cancel out or occur only with ``p = 0``
    do not affect the distribution.
    """
    if not isinstance(mapping, Mapping):
        raise TypeError(f"{name} must be a mapping")
    for old, new in mapping.items():
        if not _is_index(old) or not _is_index(new):
            raise TypeError(f"{name} keys and values must be integers")
    unknown = set(mapping) - labels
    if unknown:
        raise ValueError(
            f"{name} references indices absent from the term: {sorted(unknown)}"
        )
    image: dict[int, int] = {}
    for old in sorted(support):
        new = mapping.get(old, old)
        if new in image:
            raise ValueError(
                f"{name} is not injective on the term's labels: "
                f"{image[new]} and {old} both map to {new}"
            )
        image[new] = old


def _relabel_nf(nf: NormalForm, alignment: TermAlignment) -> NormalForm:
    def move(target: Target) -> Target:
        kind, index = target
        table = alignment.detectors if kind == "D" else alignment.observables
        return (kind, table.get(index, index))

    return {frozenset(move(t) for t in v): p for v, p in nf.items()}


@dataclass(frozen=True)
class ToleranceResult:
    """Outcome of the declared-map-plus-tolerance comparison.

    ``bound`` is the proven ``2 * M * eps * |V|`` and is ``None`` when the
    tolerance is exceeded (the theorem's hypothesis fails). ``observed_bound``
    instantiates the same theorem with ``eps = max_difference`` and is always
    valid. When ``within_tolerance`` is false, ``worst_vector`` names the
    offending mechanism and ``worst_probabilities`` its two rates.
    """

    alignment_label: str
    tolerance: float
    test_bound: float
    max_difference: float
    worst_vector: str | None
    worst_probabilities: tuple[float, float] | None
    support_size: int
    within_tolerance: bool
    exactly_equivalent: bool
    bound: float | None
    observed_bound: float
    differing: tuple[str, ...]
    summary: str


def _check_nonnegative(name: str, value: float) -> Fraction:
    if isinstance(value, bool) or not isinstance(value, (int, float, Fraction)):
        raise TypeError(f"{name} must be a real number")
    if not (math.isfinite(value) and value >= 0):
        raise ValueError(f"{name} must be finite and >= 0, got {value!r}")
    return Fraction(value)


def compare_normal_forms(
    nf1: NormalForm,
    nf2: NormalForm,
    tolerance: float = 0.0,
    test_bound: float = 1.0,
    alignment_label: str = "identity",
) -> ToleranceResult:
    """Compare two effective normal forms whose labels already agree."""
    eps = _check_nonnegative("tolerance", tolerance)
    m = _check_nonnegative("test_bound", test_bound)
    support = set(nf1) | set(nf2)
    zero = Fraction(0)
    diffs = sorted(
        ((abs(nf1.get(v, zero) - nf2.get(v, zero)), sorted(v)) for v in support),
        reverse=True,
    )
    max_diff = diffs[0][0] if diffs else zero
    worst = frozenset(diffs[0][1]) if diffs and max_diff > 0 else None
    within = max_diff <= eps
    size = len(support)
    differing = tuple(
        f"{_render_vector(frozenset(v))}: "
        f"{float(nf1.get(frozenset(v), zero))!r} vs "
        f"{float(nf2.get(frozenset(v), zero))!r}"
        for d, v in diffs[:_MAX_SHOWN]
        if d > 0
    )
    bound = float(2 * m * eps * size) if within else None
    observed = float(2 * m * max_diff * size)
    exact = max_diff == 0

    if exact:
        verdict = f"exactly equivalent under {alignment_label} " "(normal forms equal)"
    elif within:
        verdict = (
            f"within tolerance {float(eps)!r} under {alignment_label}: any fixed "
            f"test bounded by {float(m)!r} changes by at most {bound!r} "
            f"(2·M·eps·|V| with |V| = {size})"
        )
    else:
        verdict = (
            f"tolerance {float(eps)!r} exceeded under {alignment_label}: "
            f"max difference {float(max_diff)!r} at {_render_vector(worst or frozenset())}"
            f"; the bound at the observed difference is {observed!r}"
        )
    caveat = ""
    if bound is not None and bound >= 2 * float(m) and not exact:
        caveat = "; the bound is vacuous (>= 2·M)"
    summary = (
        f"{verdict}{caveat}. Covers fixed tests only: a decoder rebuilt from each "
        "DEM's own rates is not covered."
    )
    return ToleranceResult(
        alignment_label=alignment_label,
        tolerance=float(eps),
        test_bound=float(m),
        max_difference=float(max_diff),
        worst_vector=None if within or worst is None else _render_vector(worst),
        worst_probabilities=(
            None
            if within or worst is None
            else (float(nf1.get(worst, zero)), float(nf2.get(worst, zero)))
        ),
        support_size=size,
        within_tolerance=within,
        exactly_equivalent=exact,
        bound=bound,
        observed_bound=observed,
        differing=differing,
        summary=summary,
    )


def compare_declared(
    t1: Scope,
    t2: Scope,
    alignment: TermAlignment | None = None,
    tolerance: float = 0.0,
    test_bound: float = 1.0,
) -> ToleranceResult:
    """Relabel ``t2`` by ``alignment``, then compare normal forms within ``tolerance``.

    ``alignment`` maps ``t2``'s labels to ``t1``'s, as in
    ``alignment.check_equivalence_aligned``. Unlisted labels keep their index.
    Both terms are unrolled, so the map refers to absolute (unrolled) indices
    and ``REPEAT`` shifts pose no ambiguity here.

    Reports the largest per-mechanism probability difference, ``|V|`` (the
    number of distinct nonzero vectors in either normal form), and the bound
    ``2 * test_bound * tolerance * |V|`` on the change in any fixed test's
    expectation (``test_bound = 1`` for a decoder's failure indicator).

    The existing exact comparison with ``rel_tol``
    (``equivalence.check_equivalence``) is unchanged and remains available.
    """
    alignment = alignment if alignment is not None else TermAlignment()
    if not isinstance(alignment, TermAlignment):
        raise TypeError("alignment must be a TermAlignment")
    nf1 = effective_normal_form(t1)
    nf2 = effective_normal_form(t2)
    dets, obs = _labels(t2)
    support_dets, support_obs = _support_labels(nf2)
    _validate_declared("detector map", alignment.detectors, dets, support_dets)
    _validate_declared("observable map", alignment.observables, obs, support_obs)
    label = alignment.label
    if label == "identity" and (alignment.detectors or alignment.observables):
        label = "declared map"  # TermAlignment's default label would mislead
    return compare_normal_forms(
        nf1,
        _relabel_nf(nf2, alignment),
        tolerance=tolerance,
        test_bound=test_bound,
        alignment_label=label,
    )


__all__ = [
    "NormalForm",
    "ToleranceResult",
    "Vector",
    "compare_declared",
    "compare_normal_forms",
    "effective_normal_form",
]
