"""The ``emlint equiv`` comparison: two DEMs on the five-level ladder.

**Relation.** Two DEMs are *equivalent* iff Stim's sampler gives identically
distributed detector and observable records for both. For rates in
``[0, 1/2)`` that holds iff they declare the same detectors and observables and
have the same normal form: one class per nonempty effective target set
(targets written an odd number of times), with the XOR-folded rate, classes of
rate 0 dropped (a proved result).

**Ladder, always reported in full** (each level is computed on its own, so a
report can show, for example, ``equivalent`` holding and ``identical``
failing):

1. ``identical``: the same ``REPEAT`` structure (nesting, counts and
   ``shift_detectors`` strides) and the same unrolled mechanism sequence, in
   order (targets, ``^`` components), rates equal;
2. ``same-mechanisms``: the same multiset of mechanisms, ``^`` components
   included, rates equal;
3. ``same-decomposition``: ``equivalent``, and every normal-form class has the
   same set of ``^`` decompositions in both DEMs (what a matching decoder
   builds its graph from);
4. ``equivalent``: the same normal form: the same support (nonempty target
   sets of nonzero folded rate) and, per target set,
   ``|p_A - p_B| <= 64 * 2^-53 * max(p_A, p_B)``, the producer-rounding band;
5. ``close``: normal forms within ``tolerance`` (absolute, per target set).

Levels 1 and 2 compare rates exactly and keep the ``^`` components, so each
implies level 3, which implies level 4 by definition: the ladder is monotone.

Every level also requires the same declared detector and observable sets: the
records have that shape. Coordinates and ``^`` agreement are reported as side
invariants and never decide a level.

**Exact arithmetic.** Each side's lines are folded exactly, in rational
arithmetic on the rates as written, so no comparison carries rounding error of
its own. The band of level 3 models a producer computing one rate by different
floating-point paths (calibrated on 142 Stim circuits: worst gap 7.6 units of
rounding). A pass that uses it says so, and the report always
carries the proven total-variation bound below. It is not a user tolerance:
that is ``close``. A failing ``equivalent`` or ``close`` level on a DEM with a
rate of ``1/2`` or more is ``inconclusive``: there the normal form no longer
determines the distribution (equal normal forms still prove equivalence). The
exception is ``equivalent`` when one target's flip probability differs, which
proves the distributions differ.

**Relabelling.** Only a declared map is applied (``detector_map``,
``observable_map``: labels of the second DEM to labels of the first). An
undeclared relabelling is never guessed. ``search_relabelling=True`` runs the
isomorphism search of ``emlint/equiv/isomorphism.py`` and reports the map it
finds, but the result then never passes.

**Bound.** For paired normal-form classes with rate differences ``d_i``, the
total-variation distance between the two record distributions is at most
``1 - prod(1 - d_i) <= sum(d_i)`` (a proved bound), and so is the difference in logical error rate of any *fixed*
decoder. Both values are computed from the exact rate differences and rounded
up, so the reported numbers are upper bounds on the exact ones. It says nothing about a decoder rebuilt from each DEM's mechanism
list: that is covered only by ``same-mechanisms``.

**Scope.** A regression check within one pipeline with stable detector
numbering, and for DEM-level passes. It compares two DEMs, not two circuits,
and certifies nothing about code distance.
"""

from __future__ import annotations

import json
import math
import time
from collections import defaultdict
from fractions import Fraction
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import stim

from emlint import frontends
from emlint.checks._common import _MAX_SHOWN
from emlint.model import ErrorMechanism, ErrorModel, RepeatBlock
from emlint.normal_form import (
    FLOOR,
    Key,
    normal_form_exact,
    relative_deviation,
    unshared_above_floor,
)

Level = Literal[
    "identical", "same-mechanisms", "same-decomposition", "equivalent", "close"
]
LEVELS: tuple[Level, ...] = (
    "identical",
    "same-mechanisms",
    "same-decomposition",
    "equivalent",
    "close",
)
Status = Literal["holds", "fails", "inconclusive"]
Outcome = Literal["met", "not_met", "inconclusive", "search_only"]

#: The producer-rounding band of level 3, relative: ``64 * 2^-53`` (about
#: 7.1e-15): 8x headroom over the worst gap Stim's own pipeline produced on 142
#: circuits (Stim 1.16.0).
ROUNDING_BAND = Fraction(64, 2**53)
#: Absolute threshold on normal-form rates for ``close``; the same default as
#: ``emlint relate``'s probability policy.
DEFAULT_TOLERANCE = 1e-6
#: Default wall-clock budget of one comparison, in seconds.
DEFAULT_TIME_BUDGET_S = 10.0
#: Above this many flattened mechanisms in either DEM (``REPEAT`` iterations
#: included), every level is ``inconclusive``: a few-line input with a large
#: ``REPEAT`` count would otherwise be unrolled without bound. ``emlint relate``
#: uses the same limit.
MAX_FLATTENED = 1_000_000
#: Conservative cost per flattened mechanism of loading, validating and comparing,
#: in seconds. With a time budget, inputs larger than ``budget / this`` are not
#: compared: loading and validation always run to completion, so a larger input
#: could not finish within the budget. Measured at about 32 µs on one core.
SECONDS_PER_MECHANISM = 40e-6
#: A class present on one side only counts as unshared when its rate exceeds
#: this floor; below it, it is rounding noise (``emlint relate`` uses the same).
#: The floor and the class metrics follow the DEMVal oracle of J. Luo and
#: Y. Suzuki (arXiv:2611.20501).
UNSHARED_FLOOR = FLOOR

_Key = Key
_Shape = tuple[frozenset[int], frozenset[int], tuple]


@dataclass(frozen=True)
class LevelResult:
    """One rung of the ladder: its status, why, and the first differences."""

    level: Level
    status: Status
    reason: str
    diff: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "level": self.level,
            "status": self.status,
            "reason": self.reason,
            "diff": list(self.diff),
        }


@dataclass(frozen=True)
class EquivResult:
    """The full ladder report of :func:`equiv`.

    ``equivalent`` and ``close`` cover the sampled record distribution and any
    *fixed* decoder; a decoder rebuilt from each DEM's mechanism list or ``^``
    decomposition hints is covered only by ``same-mechanisms``.
    """

    required: Level
    outcome: Outcome
    levels: tuple[LevelResult, ...]
    side_invariants: Mapping[str, bool]
    bound: Mapping[str, float]
    class_metrics: Mapping[str, Any]
    band_used: bool
    tolerance: float
    relabelling: Mapping[str, Any]
    notes: tuple[str, ...] = field(default=())

    @property
    def exit_code(self) -> int:
        """``0`` when the required level holds, else ``1``.

        ``inconclusive`` and ``search_only`` also give ``1``: an undecided
        comparison never passes a gate.
        Invalid input raises instead, and the command line maps that to ``3``.
        """
        return 0 if self.outcome == "met" else 1

    def level(self, name: Level) -> LevelResult:
        return next(r for r in self.levels if r.level == name)

    def to_dict(self) -> dict[str, Any]:
        return {
            "relation": "equiv",
            "required": self.required,
            "outcome": self.outcome,
            "exit_code": self.exit_code,
            "levels": [r.to_dict() for r in self.levels],
            "side_invariants": dict(self.side_invariants),
            "bound": dict(self.bound),
            "class_metrics": dict(self.class_metrics),
            "band": {"relative": float(ROUNDING_BAND), "used": self.band_used},
            "tolerance": self.tolerance,
            "relabelling": dict(self.relabelling),
            "notes": list(self.notes),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, sort_keys=True)

    def format_text(self) -> str:
        lines = [f"emlint equiv: required level {self.required}: {self.outcome}"]
        for r in self.levels:
            lines.append(f"  {r.level:<16} {r.status:<13} {r.reason}")
            lines.extend(f"      {d}" for d in r.diff)
        inv = ", ".join(
            f"{k}={'yes' if v else 'no'}" for k, v in self.side_invariants.items()
        )
        lines.append(f"  side invariants: {inv or 'not computed'}")
        if self.bound:
            lines.append(
                "  bound (any fixed decoder): total variation <= "
                f"{self.bound['tv_bound']:.3g} (sum of rate differences "
                f"{self.bound['sum_abs_delta']:.3g})"
            )
        else:
            lines.append("  bound: not computed (the inputs were not compared)")
        if self.class_metrics:
            lines.append(
                f"  normal-form classes: {self.class_metrics['unshared']} on one "
                f"side only above {UNSHARED_FLOOR:g}; largest relative rate "
                f"deviation {self.class_metrics['max_relative_deviation']:.3g}"
            )
        search = self.relabelling.get("search")
        if search is not None:
            lines.append(
                f"  relabelling search: {search['status']}: {search['summary']}"
            )
            if search.get("status") == "found":
                found_map: dict[str, Any] = {}
                if search.get("detector_map"):
                    found_map["detectors"] = search["detector_map"]
                if search.get("observable_map"):
                    found_map["observables"] = search["observable_map"]
                lines.append(
                    "  found map (pass to --map): "
                    f"{json.dumps(found_map, sort_keys=True)}"
                )
        lines.extend(f"  note: {n}" for n in self.notes)
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------


def _as_stim(dem: object) -> stim.DetectorErrorModel | None:
    if isinstance(dem, Path):
        dem = dem.read_text(encoding="utf-8")
    if isinstance(dem, str):
        return stim.DetectorErrorModel(dem)
    if isinstance(dem, stim.DetectorErrorModel):
        return dem
    return None


def _as_model(dem: object) -> ErrorModel:
    if isinstance(dem, ErrorModel):
        return dem
    parsed = _as_stim(dem)
    if parsed is None:
        raise TypeError(
            "a DEM must be an ErrorModel, stim.DetectorErrorModel, Path or DEM "
            f"text (got {type(dem).__name__})"
        )
    return frontends.from_stim_dem(parsed)


def _validate_map(name: str, mapping: Mapping[int, int] | None) -> dict[int, int]:
    if mapping is None:
        return {}
    if not isinstance(mapping, Mapping):
        raise TypeError(
            f"{name}: expected a mapping of int to int, got {type(mapping).__name__}"
        )
    out: dict[int, int] = {}
    for key, value in mapping.items():
        for v in (key, value):
            if isinstance(v, bool) or not isinstance(v, int) or v < 0:
                raise ValueError(
                    f"{name}: labels must be non-negative integers, got {v!r}"
                )
        out[key] = value
    if len(set(out.values())) != len(out):
        raise ValueError(f"{name}: two labels map to the same label")
    return out


def _apply(mapping: dict[int, int], labels: Iterable[int]) -> frozenset[int]:
    return frozenset(mapping.get(x, x) for x in labels)


def _check_injective(name: str, mapping: dict[int, int], universe: set[int]) -> None:
    unknown = sorted(set(mapping) - universe)
    if unknown:
        raise ValueError(f"{name}: label(s) not present in the second DEM: {unknown}")
    image = [mapping.get(x, x) for x in universe]
    if len(set(image)) != len(image):
        raise ValueError(
            f"{name}: the map sends two labels of the second DEM to one label "
            "(an unmapped label keeps its index)"
        )


def _relabel(
    mechs: list[ErrorMechanism], dmap: dict[int, int], omap: dict[int, int]
) -> list[ErrorMechanism]:
    if not dmap and not omap:
        return mechs
    out = []
    for m in mechs:
        out.append(
            ErrorMechanism(
                probability=m.probability,
                detectors=_apply(dmap, m.detectors),
                observables=_apply(omap, m.observables),
                decomposition_hints=tuple(
                    (_apply(dmap, d), _apply(omap, o)) for d, o in m.decomposition_hints
                ),
            )
        )
    return out


def _check_rates(mechs: Iterable[ErrorMechanism], side: str) -> None:
    for m in mechs:
        p = m.probability
        if not (math.isfinite(p) and 0.0 <= p <= 1.0):
            raise ValueError(f"{side} DEM: rate {p!r} is not a probability in [0, 1]")


# ---------------------------------------------------------------------------
# Comparison helpers
# ---------------------------------------------------------------------------


def _fmt_set(dets: frozenset[int], obs: frozenset[int]) -> str:
    parts = [f"D{d}" for d in sorted(dets)] + [f"L{o}" for o in sorted(obs)]
    return " ".join(parts) or "(nothing)"


def _fmt_mech(m: ErrorMechanism) -> str:
    if m.decomposition_hints:
        body = " ^ ".join(_fmt_set(d, o) for d, o in m.decomposition_hints)
    else:
        body = _fmt_set(m.detectors, m.observables)
    return f"error({m.probability!r}) {body}"


def _shape(m: ErrorMechanism) -> _Shape:
    if not m.decomposition_hints:
        return (m.detectors, m.observables, ())
    hints = tuple(
        sorted((tuple(sorted(d)), tuple(sorted(o))) for d, o in m.decomposition_hints)
    )
    return (m.detectors, m.observables, hints)


# ---------------------------------------------------------------------------
# Levels
# ---------------------------------------------------------------------------


def _declarations_reason(
    a: ErrorModel, b_dets: frozenset[int], b_obs: frozenset[int]
) -> str | None:
    if frozenset(a.detectors) != b_dets:
        only_a = sorted(frozenset(a.detectors) - b_dets)[:_MAX_SHOWN]
        only_b = sorted(b_dets - frozenset(a.detectors))[:_MAX_SHOWN]
        return f"declared detectors differ (first DEM only: {only_a}; second only: {only_b})"
    if frozenset(a.observables) != b_obs:
        return (
            f"declared observables differ ({sorted(a.observables)} vs {sorted(b_obs)})"
        )
    return None


_Skeleton = tuple  # nested: ("m", n) runs and ("repeat", count, stride, start, body)


def _skeleton(items) -> _Skeleton:
    """The ``REPEAT`` tree of a model with each run of lines reduced to its length.

    Equal skeletons and equal unrolled sequences together fix the tree: the
    unrolled order follows the tree, and the strides and offsets fix every
    relative detector index.
    """
    out: list = []
    for item in items:
        if isinstance(item, RepeatBlock):
            out.append(
                (
                    "repeat",
                    item.count,
                    item.detector_offset_per_iteration,
                    item.absolute_start_offset,
                    _skeleton(item.body),
                )
            )
        elif out and out[-1][0] == "m":
            out[-1] = ("m", out[-1][1] + 1)
        else:
            out.append(("m", 1))
    return tuple(out)


def _fmt_skeleton(sk: _Skeleton) -> str:
    parts = []
    for node in sk:
        if node[0] == "m":
            parts.append(f"{node[1]} line{'s' if node[1] != 1 else ''}")
        else:
            _, count, stride, _start, body = node
            shift = f" shift {stride}" if stride else ""
            parts.append(f"repeat {count}{shift} {{{_fmt_skeleton(body)}}}")
    return ", ".join(parts) or "(no lines)"


def _has_repeat(sk: tuple) -> bool:
    return any(node[0] == "repeat" for node in sk)


def _level_identical(ma, mb, sa, sb, decl, max_shown, ska, skb) -> LevelResult:
    if decl:
        return LevelResult("identical", "fails", decl)
    if ska != skb:
        if _has_repeat(ska) or _has_repeat(skb):
            return LevelResult(
                "identical",
                "fails",
                "REPEAT structure differs",
                (
                    f"first: {_fmt_skeleton(ska)}"[:200],
                    f"second: {_fmt_skeleton(skb)}"[:200],
                ),
            )
        return LevelResult(
            "identical",
            "fails",
            f"{len(ma)} mechanisms vs {len(mb)}",
            (
                f"first: {_fmt_skeleton(ska)}"[:200],
                f"second: {_fmt_skeleton(skb)}"[:200],
            ),
        )
    diffs: list[str] = []
    for i, (x, y, shx, shy) in enumerate(zip(ma, mb, sa, sb)):
        if shx != shy:
            diffs.append(f"mechanism {i}: {_fmt_mech(x)} vs {_fmt_mech(y)}")
        elif x.probability != y.probability:
            diffs.append(f"mechanism {i}: rate {x.probability!r} vs {y.probability!r}")
    if diffs:
        return LevelResult(
            "identical",
            "fails",
            f"{len(diffs)} position(s) differ",
            tuple(diffs[:max_shown]),
        )
    return LevelResult(
        "identical",
        "holds",
        f"same REPEAT structure and {len(ma)} mechanisms in order, rates equal",
    )


def _level_same_mechanisms(
    ma, mb, sa, sb, decl, max_shown, deadline: _Deadline | None = None
) -> LevelResult:
    if decl:
        return LevelResult("same-mechanisms", "fails", decl)
    ga: dict[_Shape, list[float]] = defaultdict(list)
    gb: dict[_Shape, list[float]] = defaultdict(list)
    each = deadline.each if deadline is not None else iter
    for m, shape in each(zip(ma, sa)):
        ga[shape].append(m.probability)
    for m, shape in each(zip(mb, sb)):
        gb[shape].append(m.probability)
    for rates in (*ga.values(), *gb.values()):
        rates.sort()
    differing = [shape for shape in set(ga) | set(gb) if ga.get(shape) != gb.get(shape)]
    diffs: list[str] = []
    # Sort by the labels, not by repr: a frozenset prints in an order that
    # depends on how it was built, which would make the shown subset unstable.
    for shape in sorted(
        differing, key=lambda sh: (sorted(sh[0]), sorted(sh[1]), sh[2])
    ):
        ra, rb = ga.get(shape, []), gb.get(shape, [])
        label = (
            " ^ ".join(_fmt_set(frozenset(d), frozenset(o)) for d, o in shape[2])
            if shape[2]
            else _fmt_set(shape[0], shape[1])
        )
        if len(ra) != len(rb):
            diffs.append(f"{label}: {len(ra)} line(s) vs {len(rb)}")
            continue
        for p, q in zip(ra, rb):
            if p != q:
                diffs.append(f"{label}: rate {p!r} vs {q!r}")
    if diffs:
        return LevelResult(
            "same-mechanisms",
            "fails",
            f"{len(diffs)} mechanism group(s) differ",
            tuple(diffs[:max_shown]),
        )
    return LevelResult(
        "same-mechanisms",
        "holds",
        f"same multiset of {len(ma)} mechanisms, rates equal",
    )


def _outside_domain(
    name: Level, diffs: tuple[str, ...], high_rate: bool, result: LevelResult
) -> LevelResult:
    if result.status == "fails" and high_rate:
        return LevelResult(
            name,
            "inconclusive",
            "normal forms differ, but a rate is 1/2 or more, where the normal "
            "form does not determine the distribution",
            diffs,
        )
    return result


def _marginal_witness(
    nfa: dict[_Key, Fraction], nfb: dict[_Key, Fraction]
) -> str | None:
    """A target whose flip probability differs beyond producer rounding, if any.

    Each normal-form class flips independently, so one target flips with
    probability ``(1 - prod(1 - 2p)) / 2`` over the classes that contain it, at
    any rate. A difference there proves the distributions differ, also at
    rates of 1/2 and above, where unequal normal forms alone prove nothing.

    Only targets of classes whose rates differ can differ; a target in a class
    that both sides hold at exactly 1/2 flips with 1/2 on both. The marginals
    are float products (linear in the model, no exact product of many
    fractions), and a target refutes only when its two marginals differ by
    more than the producer-rounding band plus the products' rounding error, so
    the refutation stays sound and never rests on rounding.
    """
    half = Fraction(1, 2)

    def labels(key: _Key) -> list[str]:
        dets, obs = key
        return [f"D{d}" for d in dets] + [f"L{o}" for o in obs]

    shared = set(nfa) & set(nfb)
    masked = {lab for k in shared if nfa[k] == nfb[k] == half for lab in labels(k)}
    differing = {k for k in set(nfa) | set(nfb) if nfa.get(k) != nfb.get(k)}
    candidates = {lab for k in differing for lab in labels(k)} - masked
    if not candidates:
        return None

    def factors(nf: dict[_Key, Fraction]) -> tuple[dict[str, float], dict[str, int]]:
        prod: dict[str, float] = {}
        count: dict[str, int] = {}
        for key, p in nf.items():
            factor = 1.0 - 2.0 * float(p)
            for lab in labels(key):
                if lab in candidates:
                    prod[lab] = prod.get(lab, 1.0) * factor
                    count[lab] = count.get(lab, 0) + 1
        return prod, count

    (fa, ca), (fb, cb) = factors(nfa), factors(nfb)
    band = float(ROUNDING_BAND)
    for lab in sorted(candidates):
        qa = (1.0 - fa.get(lab, 1.0)) / 2.0
        qb = (1.0 - fb.get(lab, 1.0)) / 2.0
        # Each product of n float factors is within about 2n units of rounding.
        slack = 4.0 * (ca.get(lab, 0) + cb.get(lab, 0) + 2) * 2.0**-53
        if abs(qa - qb) > band * max(qa, qb) + slack:
            return f"{lab} flips with {qa!r} vs {qb!r}"
    return None


def _level_equivalent(
    nfa: dict[_Key, Fraction],
    nfb: dict[_Key, Fraction],
    decl: str | None,
    high_rate: bool,
    max_shown: int,
) -> tuple[LevelResult, bool]:
    """Level 3 with the producer-rounding band; also returns whether it was used."""
    if decl:
        return LevelResult("equivalent", "fails", decl), False
    rows: list[tuple[Fraction, str]] = []
    for key in set(nfa) ^ set(nfb):
        pa, pb = nfa.get(key, Fraction(0)), nfb.get(key, Fraction(0))
        rows.append(
            (
                abs(pa - pb),
                f"{_fmt_set(*key)}: {float(pa)!r} vs {float(pb)!r} "
                "(on one side only)",
            )
        )
    band_used = False
    half = Fraction(1, 2)
    for key in set(nfa) & set(nfb):
        pa, pb = nfa[key], nfb[key]
        if pa == pb:
            continue
        if (
            not high_rate
            and pa < half
            and pb < half
            and abs(pa - pb) <= ROUNDING_BAND * max(pa, pb)
        ):
            band_used = True
            continue
        rows.append(
            (
                abs(pa - pb),
                f"{_fmt_set(*key)}: {float(pa)!r} vs {float(pb)!r}",
            )
        )
    rows.sort(key=lambda r: -r[0])
    diffs = tuple(r[1] for r in rows[:max_shown])
    n = len(set(nfa) | set(nfb))
    if rows:
        if high_rate:
            witness = _marginal_witness(nfa, nfb)
            if witness is not None:
                reason = (
                    f"{len(rows)} normal-form class(es) differ; a rate is 1/2 or "
                    f"more, but the marginal flip probability of one target "
                    f"differs, so the distributions differ: {witness}"
                )
                return LevelResult("equivalent", "fails", reason, diffs), False
        result = LevelResult(
            "equivalent",
            "fails",
            f"{len(rows)} normal-form class(es) differ beyond the rounding band",
            diffs,
        )
        return _outside_domain("equivalent", diffs, high_rate, result), False
    reason = (
        f"{n} normal-form classes agree, some within the producer-rounding band "
        f"(|dp| <= 64*2^-53*max p)"
        if band_used
        else f"{n} normal-form classes agree exactly"
    )
    return LevelResult("equivalent", "holds", reason), band_used


def _level_same_decomposition(
    equivalent: LevelResult,
    nfa: dict[_Key, Fraction],
    nfb: dict[_Key, Fraction],
    hints_a: Mapping[_Key, set],
    hints_b: Mapping[_Key, set],
    max_shown: int,
) -> LevelResult:
    """``equivalent`` plus the same set of ``^`` decompositions in every class."""
    name: Level = "same-decomposition"
    if equivalent.status != "holds":
        return LevelResult(
            name,
            equivalent.status,
            f"equivalent {equivalent.status}: {equivalent.reason}",
            equivalent.diff,
        )

    def fmt(shapes: set) -> str:
        return " | ".join(
            sorted(
                " ^ ".join(_fmt_set(frozenset(d), frozenset(o)) for d, o in hints)
                or "(no ^)"
                for hints in shapes
            )
        )

    differing = [
        key
        for key in set(nfa) | set(nfb)
        if hints_a.get(key, set()) != hints_b.get(key, set())
    ]
    rows = [
        f"{_fmt_set(*key)}: {fmt(hints_a.get(key, set()))} vs "
        f"{fmt(hints_b.get(key, set()))}"
        for key in sorted(differing, key=lambda k: (sorted(k[0]), sorted(k[1])))
    ]
    if rows:
        return LevelResult(
            name,
            "fails",
            f"{len(rows)} normal-form class(es) have different ^ decompositions",
            tuple(rows[:max_shown]),
        )
    return LevelResult(
        name, "holds", "equivalent holds and every class has the same ^ decompositions"
    )


def _level_close(
    nfa: dict[_Key, Fraction],
    nfb: dict[_Key, Fraction],
    tolerance: float,
    decl: str | None,
    high_rate: bool,
    max_shown: int,
) -> LevelResult:
    if decl:
        return LevelResult("close", "fails", decl)
    tol = Fraction(tolerance)
    rows: list[tuple[Fraction, str]] = []
    for key in set(nfa) | set(nfb):
        pa, pb = nfa.get(key, Fraction(0)), nfb.get(key, Fraction(0))
        if abs(pa - pb) > tol:
            rows.append(
                (abs(pa - pb), f"{_fmt_set(*key)}: {float(pa)!r} vs {float(pb)!r}")
            )
    rows.sort(key=lambda r: -r[0])
    diffs = tuple(r[1] for r in rows[:max_shown])
    if rows:
        result = LevelResult(
            "close",
            "fails",
            f"{len(rows)} normal-form class(es) differ by more than {tolerance:g}",
            diffs,
        )
        return _outside_domain("close", diffs, high_rate, result)
    return LevelResult(
        "close",
        "holds",
        f"{len(set(nfa) | set(nfb))} normal-form classes agree within {tolerance:g}",
    )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


# Above this many differing classes the product form is skipped (its exact
# value grows in size with each factor) and the bound is the sum alone.
_EXACT_PRODUCT_LIMIT = 64


def _round_up(x: Fraction) -> float:
    """The smallest double at or above the exact value *x*."""
    f = float(x)
    return math.nextafter(f, math.inf) if Fraction(f) < x else f


def _check_threshold(name: str, value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a real number")
    if not (math.isfinite(value) and value >= 0):
        raise ValueError(f"{name} must be finite and >= 0, got {value!r}")
    return float(value)


def _flattened_size(items: Iterable[ErrorMechanism | RepeatBlock]) -> int:
    """Mechanisms after unrolling, by arithmetic over the ``REPEAT`` counts.

    An empty body still counts one per iteration: unrolling walks every
    iteration whether or not it holds a mechanism.
    """
    total = 0
    for item in items:
        if isinstance(item, RepeatBlock):
            total += max(1, _flattened_size(item.body)) * item.count
        else:
            total += 1
    return total


def _stim_flattened_size(dem: stim.DetectorErrorModel) -> int:
    """``_flattened_size`` on a Stim DEM, counted before conversion.

    Converting a DEM to an ``ErrorModel`` already walks every ``REPEAT``
    iteration, so the size has to be known from the Stim text first.
    """
    total = 0
    for item in dem:
        if isinstance(item, stim.DemRepeatBlock):
            total += max(1, _stim_flattened_size(item.body_copy())) * item.repeat_count
        elif item.type in ("error", "detector", "logical_observable"):
            # Converting walks declarations as well as error lines.
            total += 1
    return total


def _check_tree_rates(items: Iterable[ErrorMechanism | RepeatBlock], side: str) -> None:
    """``_check_rates`` on a model's tree, without unrolling it."""
    for item in items:
        if isinstance(item, RepeatBlock):
            _check_tree_rates(item.body, side)
        else:
            _check_rates((item,), side)


def _load(dem: object, side: str) -> tuple[ErrorModel | stim.DetectorErrorModel, int]:
    """The input as given or parsed, and its flattened size, without converting.

    A model's rates are checked first, so invalid input raises whatever its size.
    """
    if isinstance(dem, ErrorModel):
        _check_tree_rates(dem.error_mechanisms, side)
        return dem, _flattened_size(dem.error_mechanisms)
    parsed = _as_stim(dem)
    if parsed is None:
        raise TypeError(
            "a DEM must be an ErrorModel, stim.DetectorErrorModel, Path or DEM "
            f"text (got {type(dem).__name__})"
        )
    return parsed, _stim_flattened_size(parsed)


class _OutOfTime(Exception):
    """The time budget ran out before the comparison finished."""


class _Deadline:
    """A wall-clock deadline, checked between steps and inside long loops."""

    def __init__(self, budget_s: float | None) -> None:
        self.budget_s = budget_s
        self.end = None if budget_s is None else time.perf_counter() + budget_s

    def check(self) -> None:
        if self.end is not None and time.perf_counter() > self.end:
            raise _OutOfTime

    def each(self, items: Iterable, every: int = 4096) -> Iterator:
        """Yield *items*, checking the deadline every *every* items."""
        for i, item in enumerate(items):
            if i % every == 0:
                self.check()
            yield item


def size_limit(time_budget_s: float | None) -> int:
    """The largest flattened size compared under *time_budget_s*.

    ``MAX_FLATTENED`` with no budget; otherwise the size the budget can be
    expected to cover at ``SECONDS_PER_MECHANISM``, at most ``MAX_FLATTENED``.
    """
    if time_budget_s is None:
        return MAX_FLATTENED
    return min(MAX_FLATTENED, round(time_budget_s / SECONDS_PER_MECHANISM))


def _too_large(
    require: Level,
    tolerance: float,
    sizes: Mapping[str, int],
    dmap: Mapping[int, int],
    omap: Mapping[int, int],
    limit: int = MAX_FLATTENED,
    time_budget_s: float | None = None,
) -> EquivResult:
    """Every level inconclusive, nothing unrolled or compared."""
    reason = (
        "input too large to compare: "
        + ", ".join(
            f"{side} DEM {n:,} flattened mechanisms" for side, n in sizes.items()
        )
        + f" (limit {limit:,}"
    )
    if limit < MAX_FLATTENED and time_budget_s is not None:
        # Rounded up to a tenth of a second, so the stated budget suffices.
        needed = math.ceil(max(sizes.values()) * SECONDS_PER_MECHANISM * 10) / 10
        reason += (
            f" for a time budget of {time_budget_s:g} s; a budget of {needed:g} s "
            f"would allow it, up to {MAX_FLATTENED:,} mechanisms)"
        )
    else:
        reason += ")"
    return _all_inconclusive(require, tolerance, reason, dmap, omap)


def _all_inconclusive(
    require: Level,
    tolerance: float,
    reason: str,
    dmap: Mapping[int, int],
    omap: Mapping[int, int],
) -> EquivResult:
    """Every level inconclusive with *reason*; nothing else reported."""
    return EquivResult(
        required=require,
        outcome="inconclusive",
        levels=tuple(LevelResult(level, "inconclusive", reason) for level in LEVELS),
        side_invariants={},
        bound={},
        class_metrics={},
        band_used=False,
        tolerance=tolerance,
        relabelling={
            "declared_detector_map": {str(k): v for k, v in sorted(dmap.items())},
            "declared_observable_map": {str(k): v for k, v in sorted(omap.items())},
            "search": None,
        },
        notes=(reason,),
    )


def equiv(
    a: str | Path | stim.DetectorErrorModel | ErrorModel,
    b: str | Path | stim.DetectorErrorModel | ErrorModel,
    *,
    require: Level = "equivalent",
    detector_map: Mapping[int, int] | None = None,
    observable_map: Mapping[int, int] | None = None,
    tolerance: float = DEFAULT_TOLERANCE,
    search_relabelling: bool = False,
    max_shown: int = _MAX_SHOWN,
    time_budget_s: float | None = DEFAULT_TIME_BUDGET_S,
) -> EquivResult:
    """Compare DEM *a* with DEM *b* on the five-level ladder.

    *b* is relabelled by the declared ``detector_map`` / ``observable_map``
    (labels of *b* to labels of *a*; unmapped labels keep their index) before
    any comparison. ``require`` names the level that decides
    :attr:`EquivResult.exit_code`.

    Decoder scope: ``equivalent`` and ``close`` cover the sampled record
    distribution and any *fixed* decoder. A decoder rebuilt from each DEM's
    mechanism list or ``^`` decomposition hints is not covered and requires
    ``same-mechanisms``. See the module docstring for the relation, the levels,
    the rounding band, the bound and the scope.

    ``time_budget_s`` bounds the wall-clock time of the comparison (default
    ``DEFAULT_TIME_BUDGET_S`` seconds; ``None`` for no budget). When it runs
    out, every level is ``inconclusive`` and nothing else is reported. With a
    budget, inputs larger than :func:`size_limit` of it (budget divided by
    ``SECONDS_PER_MECHANISM``, at most ``MAX_FLATTENED``) are not compared. The
    deadline is checked between steps and every few thousand mechanisms, so
    a step in progress finishes before the result is returned. Invalid input
    is still rejected whatever the budget.

    Raises ``ValueError`` or ``TypeError`` on invalid input (a malformed map,
    a rate outside ``[0, 1]``, an unknown level); the command line exits ``3``.
    """
    if require not in LEVELS:
        raise ValueError(f"require must be one of {', '.join(LEVELS)}; got {require!r}")
    tolerance = _check_threshold("tolerance", tolerance)
    if isinstance(max_shown, bool) or not isinstance(max_shown, int) or max_shown < 1:
        raise ValueError(f"max_shown must be a positive integer, got {max_shown!r}")
    if time_budget_s is not None and (
        isinstance(time_budget_s, bool)
        or not isinstance(time_budget_s, (int, float))
        or not math.isfinite(time_budget_s)
        or time_budget_s <= 0
    ):
        raise ValueError(
            f"time_budget_s must be a positive number or None, got {time_budget_s!r}"
        )
    deadline = _Deadline(None if time_budget_s is None else float(time_budget_s))
    dmap = _validate_map("detector map", detector_map)
    omap = _validate_map("observable map", observable_map)
    if search_relabelling and (dmap or omap):
        raise ValueError(
            "cannot combine a declared map (detector_map/observable_map) with "
            "search_relabelling"
        )

    (loaded_a, size_a), (loaded_b, size_b) = _load(a, "first"), _load(b, "second")
    limit = size_limit(time_budget_s)
    if max(size_a, size_b) > limit:
        sizes = {"first": size_a, "second": size_b}
        return _too_large(require, tolerance, sizes, dmap, omap, limit, time_budget_s)
    model_a, model_b = _as_model(loaded_a), _as_model(loaded_b)
    # Validation always finishes: invalid input is rejected whatever the budget.
    ma = list(model_a.iter_flattened())
    _check_rates(ma, "first")
    raw_b = list(model_b.iter_flattened())
    _check_rates(raw_b, "second")
    if dmap or omap:
        b_det_universe = set(model_b.detectors) | {
            d for m in raw_b for d in m.detectors
        }
        b_obs_universe = set(model_b.observables) | {
            o for m in raw_b for o in m.observables
        }
        _check_injective("detector map", dmap, b_det_universe)
        _check_injective("observable map", omap, b_obs_universe)
    try:
        return _compare(
            a,
            b,
            model_a,
            model_b,
            ma,
            raw_b,
            dmap,
            omap,
            require,
            tolerance,
            search_relabelling,
            max_shown,
            deadline,
        )
    except _OutOfTime:
        reason = (
            f"time budget of {deadline.budget_s:g} s ran out before the comparison "
            "finished (time_budget_s / --time-budget)"
        )
        return _all_inconclusive(require, tolerance, reason, dmap, omap)


def _compare(
    a: object,
    b: object,
    model_a: ErrorModel,
    model_b: ErrorModel,
    ma: list[ErrorMechanism],
    raw_b: list[ErrorMechanism],
    dmap: dict[int, int],
    omap: dict[int, int],
    require: Level,
    tolerance: float,
    search_relabelling: bool,
    max_shown: int,
    deadline: _Deadline,
) -> EquivResult:
    """The comparison proper, on validated and flattened inputs."""
    deadline.check()
    mb = _relabel(raw_b, dmap, omap)
    b_dets = _apply(dmap, model_b.detectors)
    b_obs = _apply(omap, model_b.observables)
    b_coords = {dmap.get(k, k): v for k, v in model_b.detector_coords.items()}

    decl = _declarations_reason(model_a, b_dets, b_obs)
    deadline.check()
    nfa = normal_form_exact(deadline.each(ma))
    nfb = normal_form_exact(deadline.each(mb))
    deadline.check()
    half = Fraction(1, 2)
    high_rate = any(p >= half for p in (*nfa.values(), *nfb.values()))
    unknown = [*model_a.unknown_instructions, *model_b.unknown_instructions]

    # One shape per mechanism, shared by the hint tables and the levels.
    sa = [_shape(m) for m in deadline.each(ma)]
    sb = [_shape(m) for m in deadline.each(mb)]
    hints_a: dict[_Key, set] = defaultdict(set)
    hints_b: dict[_Key, set] = defaultdict(set)
    for dets, obs, hints in sa:
        hints_a[(dets, obs)].add(hints)
    for dets, obs, hints in sb:
        hints_b[(dets, obs)].add(hints)
    deadline.check()

    if unknown:
        band_used = False
        unk_diffs = tuple(unknown[:max_shown])
        unk_reason = (
            f"{len(unknown)} unparsed DEM instruction(s); cannot decide equivalence"
        )
        levels = tuple(
            LevelResult(lvl, "inconclusive", unk_reason, unk_diffs) for lvl in LEVELS
        )
        by_level = {lv.level: lv for lv in levels}
        same_mechs = by_level["same-mechanisms"]
        equivalent = by_level["equivalent"]
        close_lvl = by_level["close"]
    else:
        equivalent, band_used = _level_equivalent(nfa, nfb, decl, high_rate, max_shown)
        deadline.check()
        same_mechs = _level_same_mechanisms(ma, mb, sa, sb, decl, max_shown, deadline)
        deadline.check()
        close_lvl = _level_close(nfa, nfb, tolerance, decl, high_rate, max_shown)
        deadline.check()
        levels = (
            _level_identical(
                ma,
                mb,
                sa,
                sb,
                decl,
                max_shown,
                _skeleton(model_a.error_mechanisms),
                _skeleton(model_b.error_mechanisms),
            ),
            same_mechs,
            _level_same_decomposition(
                equivalent, nfa, nfb, hints_a, hints_b, max_shown
            ),
            equivalent,
            close_lvl,
        )
    side_invariants = {
        "detectors_equal": frozenset(model_a.detectors) == b_dets,
        "observables_equal": frozenset(model_a.observables) == b_obs,
        "coordinates_equal": dict(model_a.detector_coords) == b_coords,
        "decomposition_agrees": hints_a == hints_b,
    }

    deadline.check()

    # Bound over paired normal-form classes (an unpaired class pairs with 0).
    def rate(nf: dict[_Key, Fraction], key: _Key) -> Fraction:
        return nf.get(key, Fraction(0))

    # The bound is computed from the exact differences and every reported
    # value is rounded up, so it is a true upper bound on the exact quantity
    # (the proof is about exact rates). The product form 1 - prod(1 - d_i) is
    # tighter than the sum; it is evaluated exactly while few classes differ.
    # Equal rates contribute nothing: compare first, subtract only where they
    # differ (exact arithmetic, so the order of the sum and product is free).
    differences = (
        abs(rate(nfa, k) - rate(nfb, k))
        for k in set(nfa) | set(nfb)
        if nfa.get(k) != nfb.get(k)
    )
    nonzero = [d for d in differences if d]
    total = sum(nonzero, Fraction(0))
    tv = total
    if len(nonzero) <= _EXACT_PRODUCT_LIMIT:
        product = Fraction(1)
        for d in nonzero:
            product *= 1 - d
        tv = min(tv, 1 - product)
    bound = {
        "sum_abs_delta": _round_up(total),
        # Different declared detectors or observables give records of
        # different shapes, and an unparsed instruction can change the
        # distribution arbitrarily: no rate difference bounds either.
        "tv_bound": 1.0 if decl or unknown else _round_up(min(tv, Fraction(1))),
    }

    shared = set(nfa) & set(nfb)
    unshared = unshared_above_floor(
        {k: float(v) for k, v in nfa.items()}, {k: float(v) for k, v in nfb.items()}
    )
    rel = [relative_deviation(float(nfa[k]), float(nfb[k])) for k in shared]
    class_metrics = {
        "unshared": len(unshared),
        "max_relative_deviation": max(rel, default=0.0),
        "floor": UNSHARED_FLOOR,
    }

    relabelling: dict[str, Any] = {
        "declared_detector_map": {str(k): v for k, v in sorted(dmap.items())},
        "declared_observable_map": {str(k): v for k, v in sorted(omap.items())},
        "search": None,
    }
    notes: list[str] = []
    if unknown:
        notes.append(
            "input contains unparsed DEM instructions: equivalence is "
            "inconclusive and the total-variation bound is 1"
        )
    if decl:
        notes.append(
            "declared detectors or observables differ, so the records have "
            "different shapes: the total-variation bound is 1"
        )
    if high_rate:
        notes.append(
            "a rate is 1/2 or more: outside the domain where the normal form "
            "determines the distribution"
        )
    if band_used:
        notes.append(
            "equivalent holds within the producer-rounding band "
            "(|dp| <= 64*2^-53*max p per target set); the total-variation "
            f"bound is {bound['tv_bound']:.3g}"
        )
    if not side_invariants["decomposition_agrees"] or (
        same_mechs.status != "holds"
        and (equivalent.status == "holds" or close_lvl.status == "holds")
    ):
        notes.append(
            "equivalent and close bound any fixed decoder only; a decoder "
            "rebuilt from each DEM's mechanism list or '^' decomposition hints "
            "is not covered: same-decomposition checks the decompositions, and "
            "same-mechanisms also the mechanism list"
        )
    if not side_invariants["coordinates_equal"]:
        notes.append("detector coordinates differ (not part of the relation)")

    required = next(r for r in levels if r.level == require)
    outcome: Outcome = {
        "holds": "met",
        "fails": "not_met",
        "inconclusive": "inconclusive",
    }[required.status]
    if search_relabelling:
        relabelling["search"] = _search(a, b, tolerance=0.0)
        outcome = "search_only"
        notes.append(
            "--search-relabelling never passes: declare the map it found to "
            "rerun the comparison"
        )
    return EquivResult(
        required=require,
        outcome=outcome,
        levels=levels,
        side_invariants=side_invariants,
        bound=bound,
        class_metrics=class_metrics,
        band_used=band_used,
        tolerance=tolerance,
        relabelling=relabelling,
        notes=tuple(notes),
    )


def _search(a: object, b: object, tolerance: float) -> dict[str, Any]:
    """Run the isomorphism search on the DEM texts; diagnostic only."""
    from emlint.equiv.isomorphism import find_relabelling
    from emlint.equiv.parser import parse_dem

    sa, sb = _as_stim(a), _as_stim(b)
    if sa is None or sb is None:
        raise ValueError(
            "search_relabelling needs DEM text, a Path or a stim.DetectorErrorModel"
        )
    try:
        found = find_relabelling(
            parse_dem(str(sa)), parse_dem(str(sb)), tolerance=tolerance
        )
    except ValueError as exc:
        return {
            "status": "unavailable",
            "summary": str(exc),
            "nodes": 0,
            "detector_map": None,
            "observable_map": None,
        }
    out: dict[str, Any] = {
        "status": found.status,
        "summary": found.summary,
        "nodes": found.nodes,
        "detector_map": None,
        "observable_map": None,
    }
    if found.alignment is not None:
        out["detector_map"] = {
            str(k): v for k, v in sorted(found.alignment.detectors.items())
        }
        out["observable_map"] = {
            str(k): v for k, v in sorted(found.alignment.observables.items())
        }
    return out


def load_map(path: str | Path) -> tuple[dict[int, int], dict[int, int]]:
    """Read a declared relabelling from a JSON file.

    Format: ``{"detectors": {"<label in second DEM>": <label in first>, ...},
    "observables": {...}}``; either key may be omitted.
    """
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or set(data) - {"detectors", "observables"}:
        raise ValueError(
            "map file: expected an object with keys 'detectors' and/or 'observables'"
        )

    def conv(name: str) -> dict[int, int]:
        raw = data.get(name, {})
        if not isinstance(raw, dict):
            raise ValueError(f"map file: '{name}' must be an object")
        out: dict[int, int] = {}
        for k, v in raw.items():
            try:
                key = int(k)
            except ValueError:
                raise ValueError(
                    f"map file: '{name}' key {k!r} is not an integer"
                ) from None
            if isinstance(v, bool) or not isinstance(v, int):
                raise ValueError(f"map file: '{name}' value {v!r} is not an integer")
            if key in out:
                raise ValueError(f"map file: '{name}' has duplicate key {key}")
            out[key] = v
        return out

    return conv("detectors"), conv("observables")


__all__ = [
    "DEFAULT_TIME_BUDGET_S",
    "DEFAULT_TOLERANCE",
    "LEVELS",
    "MAX_FLATTENED",
    "SECONDS_PER_MECHANISM",
    "ROUNDING_BAND",
    "UNSHARED_FLOOR",
    "EquivResult",
    "LevelResult",
    "equiv",
    "load_map",
    "size_limit",
]
