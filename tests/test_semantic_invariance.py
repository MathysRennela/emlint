"""Semantic and intent checks keep their result under rewrites that preserve
the DEM's distribution over detector and observable flips.

Representation checks (CheckSpec.level == "representation") look at how the
DEM is written and are exempt by design. The
last two tests are regressions for two former leaks: the
`high` finding of high_probability_mechanisms now judges the folded rate per
target set, and correctability compares effective target sets when `^`
components overlap.
"""

from __future__ import annotations

import math

import pytest
import stim

from emlint.checks.registry import CHECK_SPECS
from emlint.frontends import from_stim_dem

# The classification lives in CheckSpec.level. Intent checks read only the
# distribution too, so they promise the same invariance; representation checks
# (boundary_symmetry among them: it reads the decoder-facing graph built from
# ^ hints) are exempt.
SEMANTIC_CHECKS = tuple(
    name for name, spec in CHECK_SPECS.items() if spec.level != "representation"
)
REPRESENTATION_CHECKS = tuple(
    name for name, spec in CHECK_SPECS.items() if spec.level == "representation"
)
KW = {
    "distance": {"expected_distance": 4},
    "mechanism_time_span": {"round_axis": 2},
    "high_probability_mechanisms": {"max_load": 0.2},
    "detector_redundancy": {"expected_redundancy": 0},
}


def test_classification_matches_the_2026_12_07_probe():
    # Guards against a silent reclassification: moving a check out of the
    # invariant set must be a deliberate edit here too.
    assert set(REPRESENTATION_CHECKS) == {
        "probability_bounds",
        "duplicates",
        "null_mechanism",
        "mechanism_arity",
        "boundary_symmetry",
    }
    assert len(SEMANTIC_CHECKS) == 10


def _outcome(name: str, dem: stim.DetectorErrorModel) -> tuple:
    r = CHECK_SPECS[name].fn(from_stim_dem(dem), **KW.get(name, {}))
    return (r.status, r.passed, r.severity)


def _rebuild(dem: stim.DetectorErrorModel, fn) -> stim.DetectorErrorModel:
    out = stim.DetectorErrorModel()
    k = 0
    for ins in dem.flattened():
        if ins.type == "error":
            for new in fn(k, ins):
                out.append(new)
            k += 1
        else:
            out.append(ins)
    return out


def _split(k, ins):
    if k:
        return [ins]
    p = ins.args_copy()[0]
    q = (1 - math.sqrt(1 - 2 * p)) / 2
    return [stim.DemInstruction("error", [q], ins.targets_copy())] * 2


def _zero_copy(k, ins):
    extra = [stim.DemInstruction("error", [0.0], ins.targets_copy())] if k == 0 else []
    return [ins, *extra]


def _cancel_pair(k, ins):
    dets = [t for t in ins.targets_copy() if t.is_relative_detector_id()]
    if k or not dets:
        return [ins]
    return [
        stim.DemInstruction(
            "error", ins.args_copy(), ins.targets_copy() + [dets[0]] * 2
        )
    ]


def _null(k, ins):
    extra = (
        [
            stim.DemInstruction(
                "error", [0.01], [stim.target_relative_detector_id(0)] * 2
            )
        ]
        if k == 0
        else []
    )
    return [ins, *extra]


def _drop_hints(k, ins):
    return [
        stim.DemInstruction(
            "error",
            ins.args_copy(),
            [t for t in ins.targets_copy() if not t.is_separator()],
        )
    ]


def _reverse(dem):
    flat = list(dem.flattened())
    out = stim.DetectorErrorModel()
    for ins in [i for i in flat if i.type != "error"] + [
        i for i in flat if i.type == "error"
    ][::-1]:
        out.append(ins)
    return out


def _deterministic_pair(dem):
    # Two rate-1 lines on the same effective set fold to rate 0 (1 XOR 1 = 0):
    # the pair never flips L0, so the distribution is unchanged. Outside the
    # [0, 1/2) domain, but exact.
    return dem + stim.DetectorErrorModel("error(1) L0\nerror(1) L0\n")


REWRITES = {
    "split": lambda d: _rebuild(d, _split),
    "zero_copy": lambda d: _rebuild(d, _zero_copy),
    "cancel_pair": lambda d: _rebuild(d, _cancel_pair),
    "null": lambda d: _rebuild(d, _null),
    "drop_hints": lambda d: _rebuild(d, _drop_hints),
    "reverse": _reverse,
    "deterministic_pair": _deterministic_pair,
}
DEMS = {
    "repetition": stim.Circuit.generated(
        "repetition_code:memory",
        distance=3,
        rounds=3,
        after_clifford_depolarization=1e-3,
        before_measure_flip_probability=1e-3,
    ).detector_error_model(decompose_errors=True),
    "surface": stim.Circuit.generated(
        "surface_code:rotated_memory_z",
        distance=3,
        rounds=3,
        after_clifford_depolarization=1e-3,
        before_measure_flip_probability=1e-3,
    ).detector_error_model(decompose_errors=True),
}


@pytest.mark.parametrize("dem_name", sorted(DEMS))
@pytest.mark.parametrize("rewrite", sorted(REWRITES))
def test_semantic_checks_are_invariant(dem_name, rewrite):
    dem = DEMS[dem_name]
    rewritten = REWRITES[rewrite](dem)
    changed = [
        name
        for name in SEMANTIC_CHECKS
        if _outcome(name, dem) != _outcome(name, rewritten)
    ]
    assert not changed, changed


def _split_text(p: float, targets: str) -> str:
    """Two lines on *targets* whose rates fold to *p* (for p < 1/2)."""
    q = (1 - math.sqrt(1 - 2 * p)) / 2
    return f"error({q!r}) {targets}\nerror({q!r}) {targets}\n"


def _full(result) -> tuple:
    return (
        result.status,
        result.passed,
        result.severity,
        result.message,
        result.counter_example,
        result.counter_example_data,
    )


@pytest.mark.parametrize(
    "p, targets, kwargs",
    [
        # one high line or two that fold to it
        (0.4, "D0 D1 L0", {}),
        # coin_flip: a near-1/2 line, judged at its folded rate, at a threshold
        # and under allow_erasure where `high` cannot fire
        (0.4999995, "D0 D1", {"threshold": 0.6}),
        (0.4999995, "D0 D1", {"allow_erasure": True}),
        (0.4999995, "D0 D1", {}),
        # passing cases stay passing, with the same message
        (0.2, "D0 L0", {}),
    ],
)
def test_high_probability_full_result_is_invariant_under_a_split(p, targets, kwargs):
    # The whole result, not only `passed`: verdict, cause, counter-example
    # and message all describe events (target sets at their folded rate),
    # never lines.
    check = CHECK_SPECS["high_probability_mechanisms"].fn
    one = from_stim_dem(stim.DetectorErrorModel(f"error({p!r}) {targets}\n"))
    split = from_stim_dem(stim.DetectorErrorModel(_split_text(p, targets)))
    assert _full(check(one, **kwargs)) == _full(check(split, **kwargs))


def test_high_probability_full_result_is_invariant_under_reordering():
    check = CHECK_SPECS["high_probability_mechanisms"].fn
    lines = ["error(0.35) D0", "error(0.2) D1 L0", "error(0.2) D1 L0", "error(0.4) D2"]
    a = from_stim_dem(stim.DetectorErrorModel("\n".join(lines)))
    b = from_stim_dem(stim.DetectorErrorModel("\n".join(reversed(lines))))
    assert _full(check(a)) == _full(check(b))


@pytest.mark.parametrize(
    "text",
    [
        "error(1) L0\nerror(1) L0\nerror(0.1) D0 L0\n",
        "error(1) D0 L0\nerror(0) D0 L0\nerror(1) D0 L0\nerror(0.1) D0 L0\n",
        # The pair spans two REPEAT iterations: it cancels only after flattening.
        "error(0.1) D0 L0\nrepeat 2 {\n    error(1) L0\n}\n",
    ],
)
def test_cancelling_deterministic_lines_are_not_live(text):
    dem = stim.DetectorErrorModel(text)
    clean = stim.DetectorErrorModel("error(0.1) D0 L0\n")
    changed = [
        name for name in SEMANTIC_CHECKS if _outcome(name, dem) != _outcome(name, clean)
    ]
    assert not changed, changed


def test_an_odd_number_of_deterministic_lines_stays_live():
    # Three rate-1 lines fold to rate 1: L0 flips on every shot.
    dem = stim.DetectorErrorModel("error(1) L0\nerror(1) L0\nerror(1) L0\n")
    result = CHECK_SPECS["detectability"].fn(from_stim_dem(dem))
    assert result.status == "verdict" and not result.passed


def test_correctability_sees_through_overlapping_hints():
    hinted = stim.DetectorErrorModel("error(0.1) D0 D1 ^ D1 D2 L0\nerror(0.1) D0 D2\n")
    plain = stim.DetectorErrorModel("error(0.1) D0 D1 D1 D2 L0\nerror(0.1) D0 D2\n")
    assert _outcome("correctability", hinted) == _outcome("correctability", plain)


def _normal_form(dem: stim.DetectorErrorModel) -> stim.DetectorErrorModel:
    """One line per nonempty effective target set with the XOR-folded rate;
    zero-rate lines dropped; declarations and coordinates kept. For rates in
    [0, 1/2) it determines the distribution and vice versa."""
    import collections

    fold: dict[frozenset, float] = {}
    for ins in dem.flattened():
        if ins.type != "error":
            continue
        parity: collections.Counter = collections.Counter()
        for t in ins.targets_copy():
            if not t.is_separator():
                parity[("D" if t.is_relative_detector_id() else "L", t.val)] += 1
        key = frozenset(k for k, c in parity.items() if c % 2)
        p, q = ins.args_copy()[0], fold.get(key, 0.0)
        fold[key] = q + p - 2 * q * p
    coords = dem.get_detector_coordinates()
    lines = [
        (
            f"detector({', '.join(map(str, coords[k]))}) D{k}"
            if coords.get(k)
            else f"detector D{k}"
        )
        for k in range(dem.num_detectors)
    ]
    lines += [f"logical_observable L{j}" for j in range(dem.num_observables)]
    for key in sorted(fold, key=sorted):
        if key and fold[key] > 0:
            targets = " ".join(f"{kind}{v}" for kind, v in sorted(key))
            lines.append(f"error({fold[key]!r}) {targets}")
    return stim.DetectorErrorModel("\n".join(lines))


def _random_dem(rng) -> stim.DetectorErrorModel:
    n, o = rng.randint(3, 7), rng.randint(1, 2)
    lines = [f"detector({k % 3}, {k // 3}, {k // 2}) D{k}" for k in range(n)]
    lines += [f"logical_observable L{j}" for j in range(o)]
    targets = [f"D{k}" for k in range(n)] + [f"L{j}" for j in range(o)]
    for _ in range(rng.randint(2, 9)):
        kind = rng.random()
        t = rng.sample(targets, rng.randint(1, 3))
        p = rng.choice([0.01, 0.05, 0.2, 0.4])
        if kind < 0.15:
            p = 0.0  # a line that never fires, possibly on new targets
        elif kind < 0.25:
            t = t + [t[0]]  # a repeated target
        elif kind < 0.35 and len(t) >= 2:
            t = [t[0], "^"] + t[1:]  # a disjoint decomposition
        lines.append(f"error({p}) " + " ".join(t))
    return stim.DetectorErrorModel("\n".join(lines))


def test_semantic_checks_agree_with_the_normal_form():
    """A check that answers a question about the distribution must give the
    same result on a DEM and on its normal form (rates in [0, 1/2))."""
    import random

    rng = random.Random(20261207)
    for _ in range(150):
        dem = _random_dem(rng)
        nf = _normal_form(dem)
        changed = [
            name
            for name in SEMANTIC_CHECKS
            if _outcome(name, dem) != _outcome(name, nf)
        ]
        assert not changed, (changed, str(dem))


# Rates of 1/2 and above leave the semantic domain: there the normal form no
# longer determines the distribution (two error(1) lines on one target set fold
# to rate 0, and rate-1/2 lines admit distinct equivalent normal forms). The
# invariance promise does not reach them, so a default check that reads rates
# as written must flag every such line.
@pytest.mark.parametrize(
    "text",
    [
        "error(0.5) L0 D4\nerror(0.5) L0 D4 L1\n",
        "error(1) L0\nerror(1) L0\n",
        "error(0.7) D0 L0\n",
    ],
)
def test_lines_outside_the_semantic_domain_are_flagged(text):
    model = from_stim_dem(stim.DetectorErrorModel(text))
    flagged = [
        name
        for name in ("probability_bounds", "high_probability_mechanisms")
        if not CHECK_SPECS[name].opt_in and not CHECK_SPECS[name].fn(model).passed
    ]
    assert flagged
