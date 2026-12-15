"""Independent executable specifications for production checks.

These tests deliberately do not call private implementation helpers.  The
specifications operate on ``model.flattened()`` and use direct set/grouping
operations, so they can detect shared mistakes in the optimized production
paths.

One exception: ``_boundary_symmetry_oracle`` reuses
``emlint.checks._observable_distances`` for the per-observable fault distances
over its own independently built graphlike edge list (``^`` components as
edges), and applies its own independent symmetry judgment on top. Reimplementing the
BFS distance computation here would duplicate a nontrivial graph algorithm
whose own bugs the oracle could not then detect; the symmetry predicate —
the property under test — is fully independent.
"""

from __future__ import annotations

import collections
import dataclasses
import math

from hypothesis import example, given, settings, strategies as st

from emlint.checks import (
    check_boundary_symmetry,
    check_connectivity,
    check_correctability,
    check_detectability,
    check_distance,
    check_duplicates,
    check_high_probability_mechanisms,
    check_mechanism_time_span,
    check_detector_redundancy,
    check_observable_independence,
    check_mechanism_arity,
    check_null_mechanism,
    check_observable_coverage,
    check_probability_bounds,
    check_sensitivity,
)
from emlint.checks.graph import _observable_distances
from emlint.model import ErrorMechanism, ErrorModel, RepeatBlock

_CHECKS = (
    check_boundary_symmetry,
    check_connectivity,
    check_correctability,
    check_detectability,
    check_distance,
    check_duplicates,
    check_high_probability_mechanisms,
    check_mechanism_time_span,
    check_detector_redundancy,
    check_observable_independence,
    check_mechanism_arity,
    check_null_mechanism,
    check_observable_coverage,
    check_probability_bounds,
    check_sensitivity,
)


@st.composite
def _flat_models(draw):
    mechanism_count = draw(st.integers(min_value=0, max_value=8))
    mechanisms = []
    for _ in range(mechanism_count):
        mechanisms.append(
            _with_repeated_target(
                draw,
                ErrorMechanism(
                    probability=draw(
                        st.one_of(
                            st.floats(
                                min_value=-0.5,
                                max_value=1.5,
                                allow_nan=False,
                                allow_infinity=False,
                            ),
                            st.sampled_from(
                                [float("nan"), float("inf"), float("-inf")]
                            ),
                        )
                    ),
                    detectors=draw(st.frozensets(st.integers(0, 8))),
                    observables=draw(st.frozensets(st.integers(0, 4))),
                ),
            )
        )
    declared_detectors = draw(st.frozensets(st.integers(0, 10)))
    declared_observables = draw(st.frozensets(st.integers(0, 5)))
    return ErrorModel(
        detectors=set(declared_detectors),
        observables=set(declared_observables),
        error_mechanisms=mechanisms,
    )


def _with_repeated_target(draw, mech: ErrorMechanism) -> ErrorMechanism:
    """Sometimes mark one detector as written twice in the instruction (the
    repeated-target finding of duplicates), keeping its oracle branch live."""
    if mech.detectors and draw(st.booleans()):
        return ErrorMechanism(
            mech.probability,
            mech.detectors,
            mech.observables,
            repeated_targets=(f"D{min(mech.detectors)}",),
        )
    return mech


@st.composite
def _repeat_models(draw):
    body_count = draw(st.integers(min_value=0, max_value=4))
    body = tuple(
        _with_repeated_target(
            draw,
            ErrorMechanism(
                # p = 1 and p = 0.5 are sampled on purpose: the p = 1 warning
                # of probability_bounds and the coin-flip finding need them.
                probability=draw(
                    st.one_of(
                        st.floats(
                            min_value=0.0,
                            max_value=0.9,
                            allow_nan=False,
                            allow_infinity=False,
                        ),
                        st.sampled_from([0.5, 1.0]),
                    )
                ),
                detectors=draw(st.frozensets(st.integers(0, 3))),
                observables=draw(st.frozensets(st.integers(0, 2))),
            ),
        )
        for _ in range(body_count)
    )
    count = draw(st.integers(min_value=0, max_value=4))
    stride = draw(st.integers(min_value=0, max_value=3))
    start = draw(st.integers(min_value=0, max_value=4))
    trailing = draw(st.lists(st.integers(0, 3), max_size=3))
    trailing_mechanisms = tuple(
        ErrorMechanism(0.1, frozenset({detector}), frozenset()) for detector in trailing
    )
    block = RepeatBlock(body, count, stride, start)
    return ErrorModel(
        detectors=set(range(16)),
        observables={0, 1, 2},
        error_mechanisms=[block, *trailing_mechanisms],
    )


def _live(m: ErrorMechanism) -> bool:
    """A line that can change an outcome: nonzero rate and nonempty targets
    Restated here, not imported."""
    return m.probability != 0.0 and bool(m.detectors or m.observables)


def _cancel_rate_one_pairs(model: ErrorModel) -> ErrorModel:
    """Flat copy in which rate-1 lines on one effective target set are set to
    rate 0 in pairs (1 XOR 1 = 0); with an odd number, one stays. The fold of
    each set is unchanged. Restated here, not imported from _semantic_view."""
    flat = model.flattened()
    total = collections.Counter(
        (m.detectors, m.observables) for m in flat if m.probability == 1.0
    )
    seen: collections.Counter = collections.Counter()
    out = []
    for m in flat:
        key = (m.detectors, m.observables)
        if m.probability == 1.0:
            seen[key] += 1
            if not (total[key] % 2 == 1 and seen[key] == total[key]):
                m = dataclasses.replace(m, probability=0.0)
        out.append(m)
    return dataclasses.replace(model, error_mechanisms=out)


def _high_oracle(mechanisms, threshold: float = 0.3) -> bool:
    """True iff the high finding fires: a live line above the threshold, or
    two or more lines with the same nonempty targets, all rates in [0, 1],
    each at most the threshold, whose XOR fold exceeds it."""
    if any(_live(m) and m.probability > threshold for m in mechanisms):
        return True
    groups: dict[tuple, list[float]] = {}
    for m in mechanisms:
        groups.setdefault((m.detectors, m.observables), []).append(m.probability)
    return any(
        (dets or obs)
        and len(rates) >= 2
        and all(math.isfinite(r) and 0.0 <= r <= 1.0 for r in rates)
        and max(rates) <= threshold
        and _fold(rates) > threshold
        for (dets, obs), rates in groups.items()
    )


def _connectivity_oracle(model: ErrorModel) -> bool:
    # Detectors referenced only by dead lines stay in the universe (they can
    # never fire, so they are isolated); dead lines are no edges.
    g: dict[object, set[object]] = {
        d: set()
        for d in set(model.detectors)
        | {d for m in model.flattened() for d in m.detectors}
    }
    boundary_nodes = (
        {obs: f"boundary_L{obs}" for obs in model.observables}
        if model.observables
        else {}
    )
    for mech in model.flattened():
        if not _live(mech):
            continue
        dets = sorted(mech.detectors)
        if len(dets) == 0:
            continue
        if len(dets) == 1:
            if mech.observables and boundary_nodes:
                known = [obs for obs in mech.observables if obs in boundary_nodes]
                if known:
                    for obs in known:
                        g.setdefault(dets[0], set()).add(boundary_nodes[obs])
                        g.setdefault(boundary_nodes[obs], set()).add(dets[0])
                else:
                    g.setdefault(dets[0], set()).add("boundary_noobs")
                    g.setdefault("boundary_noobs", set()).add(dets[0])
            elif boundary_nodes:
                g.setdefault(dets[0], set()).add("boundary_noobs")
                g.setdefault("boundary_noobs", set()).add(dets[0])
            else:
                g.setdefault(dets[0], set()).add("boundary")
                g.setdefault("boundary", set()).add(dets[0])
        else:
            for i in range(len(dets)):
                for j in range(i + 1, len(dets)):
                    g.setdefault(dets[i], set()).add(dets[j])
                    g.setdefault(dets[j], set()).add(dets[i])
    unseen = set(g)
    components = 0
    while unseen:
        components += 1
        start = unseen.pop()
        stack = [start]
        while stack:
            node = stack.pop()
            for neighbour in g.get(node, ()):
                if neighbour in unseen:
                    unseen.remove(neighbour)
                    stack.append(neighbour)
    return components <= 1


def _boundary_symmetry_oracle(model: ErrorModel) -> bool:
    # Fewer than two observables is an explicit skip, never a pass.
    if len(model.observables) < 2:
        return False
    # Decoder-facing graph: ^ components are edges; anything wider than two
    # detectors without a graphlike decomposition makes the result inconclusive.
    edges: list[ErrorMechanism] = []
    for mech in model.flattened():
        if not _live(mech):
            continue
        parts = (
            [
                ErrorMechanism(mech.probability, d, o)
                for d, o in mech.decomposition_hints
            ]
            if mech.decomposition_hints
            else [mech]
        )
        if any(len(part.detectors) > 2 for part in parts):
            return False
        # A detector-free ^ component beside a detected one is no edge (Stim
        # and PyMatching ignore it).
        detected = [part for part in parts if part.detectors]
        edges.extend(detected if mech.decomposition_hints and detected else parts)
    distances = _observable_distances(model, flat=edges)
    if any(d is None for d in distances.values()):
        return False
    reachable = {obs: d for obs, d in distances.items() if d is not None}
    if not reachable:
        return False
    return max(reachable.values()) - min(reachable.values()) <= 0


def _mechanism_arity_oracle(model: ErrorModel) -> tuple[bool, str]:
    max_arity = 0
    for mech in model.flattened():
        if mech.decomposition_hints:
            arities = [len(dets) for dets, _ in mech.decomposition_hints]
        else:
            arities = [len(mech.detectors)]
        max_arity = max(max_arity, max(arities, default=0))
    if max_arity > 2:
        return (False, "warning")
    return (True, "warning")


def _observable_independence_oracle(model: ErrorModel) -> tuple[bool, str]:
    """Pass iff the observable rows are independent over GF(2);
    p = 0 mechanisms never fire and give no support."""
    mechs = [m for m in model.flattened() if m.probability != 0.0]
    ordered_obs = sorted(model.observables)
    if not mechs:
        # Skipped: <= 1 observable, or no declared mechanism at all;
        # >= 2 observables with only p = 0 mechanisms: dependent (zero rows).
        return (False, "warning")
    rows = []
    for obs in ordered_obs:
        bits = 0
        for j, mech in enumerate(mechs):
            if obs in mech.observables:
                bits |= 1 << j
        rows.append(bits)
    basis: list[int] = []
    for row in rows:
        v = row
        for b in basis:
            if v.bit_length() == b.bit_length():
                v ^= b
        if v:
            basis.append(v)
            basis.sort(reverse=True)
    return (len(basis) == len(ordered_obs), "warning")


def _detector_redundancy_oracle(model: ErrorModel) -> tuple[bool, str]:
    # Context-free invocation: no expected_redundancy, so always skipped.
    return (False, "warning")


def _mechanism_time_span_oracle(model: ErrorModel) -> tuple[bool, str]:
    # Stub: the heuristic depends on a declared round axis, geometric
    # coordinates and weight thresholds that the oracle inputs do not carry;
    # without a round axis the check is skipped (passed=False, warning). The
    # production check is exercised via dedicated tests.
    return (False, "warning")


def _oracle_results(model: ErrorModel) -> dict[str, tuple[bool, str]]:
    mechanisms = model.flattened()
    # Semantic checks see only live lines, after cancelling rate-1 pairs;
    # representation checks see every line as written.
    semantic_model = _cancel_rate_one_pairs(model)
    semantic = semantic_model.flattened()
    live = [m for m in semantic if _live(m)]

    signatures = [(m.detectors, m.observables) for m in mechanisms]
    syndrome_to_observables: dict[frozenset[int], set[frozenset[int]]] = {}
    for mechanism in live:
        syndrome_to_observables.setdefault(mechanism.detectors, set()).add(
            mechanism.observables
        )

    probability_invalid = any(
        math.isnan(m.probability)
        or not math.isfinite(m.probability)
        or m.probability <= 0.0
        or m.probability > 1.0
        for m in mechanisms
    )
    probability_one = any(m.probability == 1.0 for m in mechanisms)
    return {
        "detectability": (
            all(not m.observables or m.detectors for m in live),
            "error",
        ),
        # A mechanism-free DEM is reported as skipped (passed=False, status
        # "skipped"): the two predicates cannot separate a dead object from an
        # empty audit, and the report layer discloses the model as vacuous.
        "sensitivity": (
            (
                False
                if not live
                else model.detectors <= {d for m in live for d in m.detectors}
            ),
            "warning",
        ),
        "observable_coverage": (
            (
                False
                if not live
                else model.observables <= {o for m in live for o in m.observables}
            ),
            "warning" if not live else "error",
        ),
        # p = 1 alone is a warning sub-finding.
        "probability_bounds": (
            not probability_invalid and not probability_one,
            "warning" if probability_one and not probability_invalid else "error",
        ),
        # A repeated target is a warning; a collision alone is info.
        "duplicates": (
            len(signatures) == len(set(signatures))
            and not any(m.repeated_targets for m in mechanisms),
            (
                "warning"
                if len(signatures) == len(set(signatures))
                or any(m.repeated_targets for m in mechanisms)
                else "info"
            ),
        ),
        "correctability": (
            all(
                len(observables) <= 1
                for observables in syndrome_to_observables.values()
            ),
            "warning",
        ),
        "null_mechanism": (
            all(m.detectors or m.observables for m in mechanisms),
            "warning",
        ),
        # Two default findings: p > threshold, and the coin-flip finding of the
        # former gauge_detectors. The load finding runs only with a declared
        # max_load.
        # A NaN or negative probability makes it inconclusive (passed=False).
        "high_probability_mechanisms": (
            not _high_oracle(semantic)
            and all(
                not (math.isnan(m.probability) or m.probability < 0.0)
                for m in mechanisms
            )
            and all(
                not (
                    abs(m.probability - 0.5) <= 1e-6
                    and not m.observables
                    and m.detectors
                )
                for m in mechanisms
            ),
            "warning",
        ),
        "mechanism_time_span": _mechanism_time_span_oracle(model),
        "observable_independence": _observable_independence_oracle(semantic_model),
        "detector_redundancy": _detector_redundancy_oracle(model),
        "mechanism_arity": _mechanism_arity_oracle(model),
        # A model with no declared mechanism is vacuous: skipped.
        "connectivity": (
            bool(live) and _connectivity_oracle(semantic_model),
            "warning",
        ),
        "boundary_symmetry": (
            _boundary_symmetry_oracle(model),
            "warning",
        ),
        # distance (production check), context-free: report-only
        # mode fails with a verdict exactly on a zero-detector logical; every
        # other outcome is a pass, skipped or inconclusive (never a failing
        # verdict). Compared on that failing-verdict predicate only, see
        # _assert_matches_oracle; the target-driven oracle is
        # test_distance_matches_brute_force_minimum_logical.
        # p = 0 mechanisms are dropped (as Stim does) and an undefined
        # probability makes the result inconclusive.
        "distance": (
            any(
                not math.isfinite(m.probability) or not 0.0 <= m.probability <= 1.0
                for m in mechanisms
            )
            or not any(
                m.observables & model.observables
                and not m.detectors
                and m.probability != 0.0
                for m in semantic
            ),
            "error",
        ),
    }


def _assert_matches_oracle(model: ErrorModel) -> None:
    expected = _oracle_results(model)
    for check in _CHECKS:
        result = check(model)
        if result.name == "distance":
            failing_verdict = result.status == "verdict" and not result.passed
            assert failing_verdict == (not expected["distance"][0])
            if failing_verdict:
                assert result.severity == "error"
            continue
        assert (result.passed, result.severity) == expected[result.name]


def _brute_force_min_logical(model: ErrorModel) -> int | None:
    """Fewest mechanisms whose XOR flips no detector and some observable."""
    import itertools

    mechs = model.flattened()
    for w in range(1, len(mechs) + 1):
        for combo in itertools.combinations(mechs, w):
            dets: frozenset[int] = frozenset()
            obs: frozenset[int] = frozenset()
            for m in combo:
                dets ^= m.detectors
                obs ^= m.observables
            if not dets and obs:
                return w
    return None


@settings(max_examples=150, deadline=None)
@given(
    edges=st.lists(
        st.tuples(
            st.frozensets(st.integers(0, 4), min_size=1, max_size=2),
            st.frozensets(st.integers(0, 1), max_size=1),
        ),
        min_size=1,
        max_size=7,
    )
)
def test_distance_matches_brute_force_minimum_logical(edges) -> None:
    """Target-driven oracle on graphlike models: refute below, never pass at."""
    model = ErrorModel(
        detectors={d for dets, _ in edges for d in dets},
        observables={o for _, obs in edges for o in obs},
        error_mechanisms=[ErrorMechanism(0.1, dets, obs) for dets, obs in edges],
    )
    w = _brute_force_min_logical(model)
    if w is None:
        return
    below = check_distance(model, w + 1)
    assert below.status == "verdict" and not below.passed
    assert below.severity == "error"
    assert below.counter_example_data is not None
    assert below.counter_example_data["distance"] == w
    at = check_distance(model, w)
    assert not at.passed and at.status == "inconclusive"


def test_every_registered_check_has_an_oracle_entry():
    """A check missing from `_oracle_results` gets no semantic verification here.

    `_CHECKS`/`_oracle_results` are hand-maintained; a new check added to
    `ALL_CHECKS` without a matching entry would silently skip this file's
    oracle comparison. Guard the registry against that gap explicitly.
    """
    from emlint.checks import ALL_CHECKS

    probe = ErrorModel(detectors=set(), observables=set(), error_mechanisms=[])
    covered = _oracle_results(probe)
    missing = set(ALL_CHECKS) - set(covered)
    assert not missing, f"no oracle entry for: {sorted(missing)}"
    assert {check.__name__ for check in _CHECKS} == {
        f"check_{name}" for name in ALL_CHECKS
    }


@given(model=_flat_models())
def test_checks_match_independent_specifications_on_flat_models(model):
    _assert_matches_oracle(model)


@given(model=_repeat_models())
def test_checks_match_independent_specifications_on_repeat_models(model):
    _assert_matches_oracle(model)


def _flattened_model(model: ErrorModel) -> ErrorModel:
    return ErrorModel(
        detectors=set(model.detectors),
        observables=set(model.observables),
        error_mechanisms=list(model.flattened()),
        detector_coords=dict(model.detector_coords),
    )


@given(model=_repeat_models())
def test_flattening_preserves_each_check_verdict(model):
    flattened = _flattened_model(model)
    for check in _CHECKS:
        source_result = check(model)
        flat_result = check(flattened)
        assert (source_result.passed, source_result.severity) == (
            flat_result.passed,
            flat_result.severity,
        )


@given(model=_flat_models())
def test_permuting_mechanisms_preserves_each_check_verdict(model):
    permuted = ErrorModel(
        detectors=set(model.detectors),
        observables=set(model.observables),
        error_mechanisms=list(reversed(model.error_mechanisms)),
        detector_coords=dict(model.detector_coords),
    )
    for check in _CHECKS:
        original = check(model)
        reordered = check(permuted)
        assert (original.passed, original.severity) == (
            reordered.passed,
            reordered.severity,
        )


def _gf2_rank(rows: list[int]) -> int:
    """Rank over GF(2) by plain elimination on the highest set bit."""
    basis: dict[int, int] = {}
    for row in rows:
        v = row
        while v:
            top = v.bit_length() - 1
            if top not in basis:
                basis[top] = v
                break
            v ^= basis[top]
    return len(basis)


def _fold(probs: list[float]) -> float:
    q = 0.0
    for p in probs:
        q = q * (1 - p) + p * (1 - q)
    return q


@settings(deadline=None)
@given(model=_flat_models(), max_load=st.floats(min_value=0.0, max_value=1.0))
# Found by CI (Hypothesis 6.170.33): a line above the threshold sharing its
# target set with a negative line was hidden, and the result was inconclusive.
@example(
    model=ErrorModel(
        detectors=set(),
        observables=set(),
        error_mechanisms=[
            ErrorMechanism(
                probability=p,
                detectors=frozenset(range(6)),
                observables=frozenset([0, 1]),
            )
            for p in (0.375, -0.5)
        ],
    ),
    max_load=0.0,
)
def test_load_finding_matches_an_independent_fold(model, max_load):
    """Replaces the deleted aggregate_noise_load oracle: the declared load
    finding fails exactly on a detector whose XOR fold exceeds max_load, and
    an undefined probability is never a pass."""
    mechs = model.flattened()
    high = _high_oracle(mechs)
    coin = any(
        abs(m.probability - 0.5) <= 1e-6 and not m.observables and m.detectors
        for m in mechs
    )
    undefined = any(
        not math.isfinite(m.probability) or not 0.0 <= m.probability <= 1.0
        for m in mechs
    )
    loads: dict[int, list[float]] = {}
    for m in mechs:
        for d in m.detectors:
            loads.setdefault(d, []).append(m.probability)
    overloaded = not undefined and any(_fold(ps) > max_load for ps in loads.values())
    result = check_high_probability_mechanisms(model, max_load=max_load)
    if high or coin or overloaded:
        assert result.status == "verdict" and not result.passed
    elif undefined:
        assert result.status == "inconclusive" and not result.passed
    else:
        assert result.passed


@settings(deadline=None)
@given(model=_flat_models(), expected=st.integers(0, 6))
def test_detector_redundancy_matches_an_independent_rank(model, expected):
    """Replaces the constant stub: with a declared expectation the verdict is
    |D| - rank(detector rows) == expected, over mechanisms with p != 0."""
    mechs = [m for m in model.flattened() if m.probability != 0.0]
    result = check_detector_redundancy(model, expected_redundancy=expected)
    if not mechs:
        assert result.status == "skipped"
        return
    obs_rows = [
        sum(1 << j for j, m in enumerate(mechs) if o in m.observables)
        for o in sorted(model.observables)
    ]
    if _gf2_rank(obs_rows) < len(obs_rows):
        assert result.status == "skipped"
        return
    detectors = set(model.detectors) | {d for m in mechs for d in m.detectors}
    det_rows = [
        sum(1 << j for j, m in enumerate(mechs) if d in m.detectors)
        for d in sorted(detectors)
    ]
    redundancy = len(det_rows) - _gf2_rank(det_rows)
    assert result.status == "verdict"
    assert result.passed == (redundancy == expected)


def _min_logical(mechs: list[ErrorMechanism]) -> int | None:
    import itertools

    for w in range(1, len(mechs) + 1):
        for combo in itertools.combinations(mechs, w):
            dets: frozenset[int] = frozenset()
            obs: frozenset[int] = frozenset()
            for m in combo:
                dets ^= m.detectors
                obs ^= m.observables
            if not dets and obs:
                return w
    return None


@settings(max_examples=150, deadline=None)
@given(
    edges=st.lists(
        st.tuples(
            st.frozensets(st.integers(0, 4), min_size=1, max_size=3),
            st.frozensets(st.integers(0, 2), max_size=2),
            st.sampled_from([0.1, 0.1, 0.1, 0.0]),
        ),
        min_size=1,
        max_size=6,
    ),
    above=st.integers(1, 3),
)
def test_distance_target_oracle_with_hyperedges_and_observables(edges, above):
    """Extends the target oracle to hyperedges, several observables, p = 0
    mechanisms and models without any logical: a declared
    target above the true minimum is refuted with a witness of that weight
    (the search depth raised past the default recall limit of 4); at
    or below it, or with no logical at all, it is never a failing verdict."""
    mechs = [ErrorMechanism(p, dets, obs) for dets, obs, p in edges]
    model = ErrorModel(
        detectors={d for m in mechs for d in m.detectors},
        observables={o for m in mechs for o in m.observables},
        error_mechanisms=mechs,
    )
    w = _min_logical([m for m in mechs if m.probability != 0.0])
    if not model.observables:
        assert check_distance(model, above).status == "skipped"
        return
    if w is None:
        for target in (1, 2, 5):
            r = check_distance(model, target)
            assert not (r.status == "verdict" and not r.passed)
        return
    # The default search depth is 4 (the documented recall limit); with at
    # most six mechanisms a depth of 6 is exhaustive within budget.
    below = check_distance(model, w + above, max_search_weight=6)
    assert below.status == "verdict" and not below.passed
    assert below.counter_example_data is not None
    assert len(below.counter_example_data["witness"]) == w
    at = check_distance(model, w)
    assert not at.passed and at.status != "verdict"


@settings(max_examples=150, deadline=None)
@given(
    edges=st.lists(
        st.tuples(
            st.frozensets(st.integers(0, 4), min_size=1, max_size=3),
            st.frozensets(st.integers(0, 1), max_size=1),
        ),
        min_size=1,
        max_size=6,
    )
)
def test_report_only_distance_never_passes_a_hypergraph(edges):
    """Without a target, a pass is reserved for graphlike DEMs
    (where the value is exact); a hypergraph DEM is never a pass."""
    mechs = [ErrorMechanism(0.1, dets, obs) for dets, obs in edges]
    model = ErrorModel(
        detectors={d for m in mechs for d in m.detectors},
        observables={o for m in mechs for o in m.observables},
        error_mechanisms=mechs,
    )
    r = check_distance(model)
    if r.passed:
        assert all(len(m.detectors) <= 2 for m in mechs)
        w = _min_logical(mechs)
        assert w is not None and f"distance of this DEM is {w} " in r.message
