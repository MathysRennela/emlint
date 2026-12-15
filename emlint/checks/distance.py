"""The ``distance`` check: a refutation-only search for a light logical error.

Opt-in and global. Against a declared ``expected_distance`` it reports a
re-validated witness lighter than the target (``error``) or ``inconclusive``;
it never certifies a distance. It reuses the shortest-path helpers and time
budget of :mod:`emlint.checks.graph`.
"""

from __future__ import annotations

import itertools
import math
from collections import deque
from dataclasses import dataclass

from emlint.model import ErrorMechanism, ErrorModel, RepeatBlock
from emlint.report import PropertyResult
from emlint.checks._common import (
    _MAX_SHOWN,
    _declared_detector_ids,
    _format_mech,
)
from emlint.checks._repeat import (
    _has_repeat_blocks,
    _iter_repeat_templates,
    _semantic_view,
    build_repeat_index,
)
from emlint.checks._witness import _xor_witness
from emlint.checks.graph import (
    _distance_now,
    _DISTANCE_DEADLINE,
    _DistanceTimeBudget,
    _add_weighted_edge,
    _cycle_detectors,
    _distance_time_check,
    _observable_distances,
    _shortest_weighted_path,
)

# ---------------------------------------------------------------------------
# distance. Opt-in, refutation only: it never certifies a distance.
# ---------------------------------------------------------------------------


_MAX_COMBINATIONS = 100_000


_MITM_COMBINATION_BUDGET = 2_000_000


_MAX_NEIGHBORHOOD_MECHANISMS = 1_000_000


# Measured on a non-representative pilot of 35 DEMs with exact enumeration.
_PILOT_FALSE_INCONCLUSIVE_RATE = 0.286


def _observable_witness_indices(
    model: ErrorModel, obs: int, flat: list[ErrorMechanism]
) -> list[int] | None:
    r"""Return indices into ``flat`` forming the shortest logical error for ``obs``.

    Reconstructs the concrete witness (mechanism indices whose XOR is an
    undetectable logical operator) for the *graphlike* case (all mechanisms
    weight ≤ 2), where each graph edge corresponds to one mechanism. Callers
    must only invoke this on a graphlike model; returned indices are still
    independently re-validated before emitting an error verdict.
    """
    _BOUNDARY = "__boundary__"

    g: dict[object, dict[object, float]] = {}
    edge_idx: dict[tuple[object, object], int] = {}
    cycle_detectors = sorted(_declared_detector_ids(model, flat))
    for d in cycle_detectors:
        g.setdefault((d, 0), {})
        g.setdefault((d, 1), {})
    g.setdefault((_BOUNDARY, 0), {})
    g.setdefault((_BOUNDARY, 1), {})

    def add_edge(left, right, weight, mech_idx: int) -> None:
        _add_weighted_edge(g, left, right, weight)
        edge_idx[(left, right)] = mech_idx
        edge_idx[(right, left)] = mech_idx

    for idx, mech in enumerate(flat):
        flips = obs in mech.observables
        dets = sorted(mech.detectors)
        if len(dets) == 0:
            continue
        if len(dets) == 1:
            a = dets[0]
            p0, p1 = (0, 1) if flips else (0, 0)
            add_edge((a, p0), (_BOUNDARY, p1), 1.0, idx)
            p0, p1 = (1, 0) if flips else (1, 1)
            add_edge((a, p0), (_BOUNDARY, p1), 1.0, idx)
        elif len(dets) == 2:
            a, b = dets[0], dets[1]
            p_b0 = 1 if flips else 0
            add_edge((a, 0), (b, p_b0), 1.0, idx)
            add_edge((a, 1), (b, 1 - p_b0), 1.0, idx)

    best = _shortest_weighted_path(g, (_BOUNDARY, 0), (_BOUNDARY, 1))
    if best is None or best[0] > 2:
        cycle_detectors = _cycle_detectors(
            g, cycle_detectors, {(_BOUNDARY, 0), (_BOUNDARY, 1)}
        )
    for d in cycle_detectors:
        if best is not None and best[0] <= 2:
            break
        _distance_time_check()
        cand = _shortest_weighted_path(g, (d, 0), (d, 1))
        if cand is not None and (best is None or cand[0] < best[0]):
            best = cand

    if best is None:
        return None
    _length, path = best
    parity_counts: dict[int, int] = {}
    for left, right in zip(path, path[1:]):
        mech_idx = edge_idx.get((left, right))
        if mech_idx is not None:
            parity_counts[mech_idx] = parity_counts.get(mech_idx, 0) + 1
    return [idx for idx, count in parity_counts.items() if count % 2 == 1]


def _is_graphlike(flat: list[ErrorMechanism]) -> bool:
    """Return True when every mechanism's XOR fold flips at most two detectors.

    This is a *sufficient* condition for the doubled-graph BFS distance to be
    exact, and it is deliberately conservative. Arity itself is judged per
    ``^`` component (see ``_detector_components`` and ``check_mechanism_arity``)
    because that is Stim's ``is_graphlike`` rule: ``error(0.0625) D0 D3 ^ D1 D2
    ^ D4`` has a five-detector fold but only two-detector components. The
    distance graph below is still built from folded detector sets, so claiming
    exactness for such a mechanism would be unsound. For such DEMs the graph
    value comes from a star expansion, which is an *estimate* and not a lower
    bound: it can exceed the true distance. ``flat`` must be
    ``model.flattened()``.
    """
    return all(len(mech.detectors) <= 2 for mech in flat)


def _mitm_find_logical_with_budget(
    model: ErrorModel,
    max_weight: int,
    flat: list[ErrorMechanism] | None = None,
) -> tuple[int | None, list[int] | None, bool, dict[str, object]]:
    """Best-effort search for a logical error of weight ``<= max_weight``.

    Returns ``(weight, mechanism_indices, complete, budget_info)``. ``complete``
    is True only when the search exhaustively ruled out (or found) such an
    error. The search is deliberately budgeted: large models or large weights
    stop when the work estimate exceeds ``_MITM_COMBINATION_BUDGET``.
    """
    from itertools import combinations
    from math import comb

    mechs = list(flat) if flat is not None else list(model.flattened())
    n = len(mechs)
    if max_weight < 1 or n == 0:
        return (
            None,
            None,
            True,
            {
                "search_mode": "disabled" if max_weight < 1 else "empty",
                "max_search_weight": max_weight,
                "num_mechanisms": n,
                "combination_budget": _MITM_COMBINATION_BUDGET,
                "estimated_combinations": 0,
                "combinations_searched": 0,
                "exhausted": True,
            },
        )

    # Every observable a mechanism flips counts, declared or not, exactly as
    # in the witness re-validation and the connected-neighborhood search.
    obs_list = sorted(set(model.observables).union(*(m.observables for m in mechs)))
    obs_index = {o: i for i, o in enumerate(obs_list)}

    det_masks = [0] * n
    obs_masks = [0] * n
    for i, m in enumerate(mechs):
        dm = 0
        for d in m.detectors:
            dm ^= 1 << d
        om = 0
        for o in m.observables:
            if o in obs_index:
                om ^= 1 << obs_index[o]
        det_masks[i] = dm
        obs_masks[i] = om

    # Exact singleton scan for max_weight == 1 regardless of n.
    if max_weight == 1:
        for i in range(n):
            if det_masks[i] == 0 and obs_masks[i] != 0:
                return (
                    1,
                    [i],
                    True,
                    {
                        "search_mode": "exhaustive",
                        "max_search_weight": max_weight,
                        "num_mechanisms": n,
                        "combination_budget": _MITM_COMBINATION_BUDGET,
                        "estimated_combinations": n,
                        "combinations_searched": i + 1,
                        "exhausted": True,
                    },
                )
        return (
            None,
            None,
            True,
            {
                "search_mode": "exhaustive",
                "max_search_weight": max_weight,
                "num_mechanisms": n,
                "combination_budget": _MITM_COMBINATION_BUDGET,
                "estimated_combinations": n,
                "combinations_searched": n,
                "exhausted": True,
            },
        )

    # Exhaustive path for small models.
    exhaustive_est = (
        sum(comb(n, w) for w in range(1, min(max_weight, n) + 1))
        if n <= 80 and max_weight <= 5
        else None
    )
    if exhaustive_est is not None and exhaustive_est <= _MITM_COMBINATION_BUDGET:
        est = exhaustive_est
        searched = 0
        for w in range(1, min(max_weight, n) + 1):
            for combo in combinations(range(n), w):
                searched += 1
                if not searched & 1023:
                    _distance_time_check()
                det = 0
                obs = 0
                for i in combo:
                    det ^= det_masks[i]
                    obs ^= obs_masks[i]
                if det == 0 and obs != 0:
                    return (
                        w,
                        list(combo),
                        True,
                        {
                            "search_mode": "exhaustive",
                            "max_search_weight": max_weight,
                            "num_mechanisms": n,
                            "combination_budget": _MITM_COMBINATION_BUDGET,
                            "estimated_combinations": est,
                            "combinations_searched": searched,
                            "exhausted": True,
                        },
                    )
        return (
            None,
            None,
            True,
            {
                "search_mode": "exhaustive",
                "max_search_weight": max_weight,
                "num_mechanisms": n,
                "combination_budget": _MITM_COMBINATION_BUDGET,
                "estimated_combinations": est,
                "combinations_searched": searched,
                "exhausted": True,
            },
        )

    # Meet-in-the-middle for moderate models (witness finding; not a complete
    # proof of absence, since the split may miss unbalanced subsets).
    a = min(max_weight // 2, 2)
    b = max_weight - a
    if a < 1:
        a = 1
        b = max_weight - 1

    half = n // 2
    left = list(range(half))
    right = list(range(half, n))

    est = sum(comb(len(left), i) for i in range(a + 1)) + sum(
        comb(len(right), i) for i in range(b + 1)
    )
    if est > _MITM_COMBINATION_BUDGET:
        return (
            None,
            None,
            False,
            {
                "search_mode": "budget_exceeded",
                "max_search_weight": max_weight,
                "num_mechanisms": n,
                "combination_budget": _MITM_COMBINATION_BUDGET,
                "estimated_combinations": est,
                "combinations_searched": 0,
                "exhausted": False,
            },
        )

    left_map: dict[int, dict[int, tuple[int, ...]]] = {}
    searched = 0
    for size in range(0, a + 1):
        for combo in combinations(left, size):
            searched += 1
            if not searched & 1023:
                _distance_time_check()
            det = 0
            obs = 0
            for i in combo:
                det ^= det_masks[i]
                obs ^= obs_masks[i]
            left_map.setdefault(det, {}).setdefault(obs, combo)

    best: tuple[int, list[int]] | None = None
    for size in range(0, b + 1):
        for combo in combinations(right, size):
            searched += 1
            if not searched & 1023:
                _distance_time_check()
            det = 0
            obs = 0
            for i in combo:
                det ^= det_masks[i]
                obs ^= obs_masks[i]
            obs_dict = left_map.get(det)
            if not obs_dict:
                continue
            for obs_a, combo_a in obs_dict.items():
                if obs_a == obs:
                    continue
                total = len(combo_a) + len(combo)
                if total == 0 or total > max_weight:
                    continue
                if best is None or total < best[0]:
                    best = (total, list(combo_a) + list(combo))

    budget = {
        "search_mode": "mitm",
        "max_search_weight": max_weight,
        "num_mechanisms": n,
        "combination_budget": _MITM_COMBINATION_BUDGET,
        "estimated_combinations": est,
        "combinations_searched": searched,
        "exhausted": False,
    }
    if best is not None:
        return best[0], best[1], False, budget
    return None, None, False, budget


def _duplicate_signature_info(flat: list[ErrorMechanism]) -> dict[str, object]:
    """Summarize duplicate (detectors, observables) signatures in ``flat``."""
    counts: dict[tuple[frozenset[int], frozenset[int]], int] = {}
    for mech in flat:
        sig = (mech.detectors, mech.observables)
        counts[sig] = counts.get(sig, 0) + 1
    dup_sigs = sum(1 for c in counts.values() if c > 1)
    info: dict[str, object] = {
        "duplicate_signatures_present": dup_sigs > 0,
        "duplicate_signature_count": dup_sigs,
    }
    if dup_sigs > 0:
        info["fused_signature_note"] = (
            "DEM contains duplicate (detectors, observables) signatures; "
            "mechanism-count weights do not resolve duplicate/fused-signature "
            "multiplicity (see `duplicates`)."
        )
    return info


def _revalidate_witness(
    flat: list[ErrorMechanism], indices: list[int] | tuple[int, ...]
) -> tuple[bool, list[int], list[int], list[int]]:
    """Re-validate candidate witness indices against ``flat`` in GF(2).

    Returns ``(is_logical, detector_xor, observable_xor, sorted_indices)``,
    or ``(False, [], [], [])`` for malformed indices. The rules are those of
    the public :func:`emlint.verify_witness` (``emlint.checks._witness._xor_witness``),
    including a probability in ``(0, 1]`` for every chosen mechanism.
    """
    result = _xor_witness(flat, list(indices))
    if not result.input_valid:
        return False, [], [], []
    return (
        result.is_logical,
        list(result.detector_xor),
        list(result.observable_xor),
        list(result.indices),
    )


def _format_xor_summary(det_xor: list[int], obs_xor: list[int]) -> str:
    """Format GF(2) detector/observable XOR vectors cleanly."""
    parts = [f"D{d}" for d in det_xor] + [f"L{o}" for o in obs_xor]
    return " ".join(parts) or "(none)"


def _distance_witness_failure(
    flat: list[ErrorMechanism],
    indices: list[int] | tuple[int, ...],
    *,
    expected_distance: int | None,
    obs_dists: dict[int, int | None],
    exact: bool,
    dup_info: dict[str, object],
    search_budget: dict[str, object],
    min_observable: int | None = None,
    zero_detector: bool = False,
    source_desc: str = "",
    extra_data: dict[str, object] | None = None,
) -> PropertyResult:
    """Re-validate a below-target logical-fault witness and build the error result."""
    valid, det_xor, obs_xor, sorted_idx = _revalidate_witness(flat, indices)
    if not valid:
        return PropertyResult(
            name="distance",
            passed=False,
            severity="error",
            status="inconclusive",
            message=(
                "inconclusive: candidate distance witness failed independent "
                "GF(2) re-validation."
            ),
            counter_example="Candidate witness failed independent GF(2) re-validation.",
            counter_example_data={
                "expected_distance": expected_distance,
                "exact": exact,
                "per_observable": obs_dists,
                "search": search_budget,
                "witness_revalidated": False,
                "witness_revalidation_failed": True,
                "certified_pass_excluded": True,
                "pilot_false_inconclusive_rate": _PILOT_FALSE_INCONCLUSIVE_RATE,
                **dup_info,
            },
        )

    witness = [flat[i] for i in sorted_idx]
    witness_str = " + ".join(_format_mech(m) for m in witness) or "(none)"
    xor_str = _format_xor_summary(det_xor, obs_xor)
    reported_dist = 0 if zero_detector else len(sorted_idx)

    dup_note = (
        " Duplicate (detectors, observables) signatures are present; "
        "mechanism-count weight does not resolve signature multiplicity."
        if dup_info["duplicate_signatures_present"]
        else ""
    )

    if zero_detector:
        obs_label = (
            f"L{min_observable}"
            if min_observable is not None and min_observable in obs_xor
            else (f"L{obs_xor[0]}" if obs_xor else "observable")
        )
        msg = f"Distance is 0: undetectable logical error exists.{dup_note}"
        ce = (
            f"{obs_label} has a zero-detector mechanism: {witness_str}; "
            f"detector/observable XOR: {xor_str}."
        )
    else:
        if exact:
            obs_phrase = f" for L{min_observable}" if min_observable is not None else ""
            msg = (
                f"Distance is {reported_dist}, expected ≥ {expected_distance}. "
                f"{source_desc}{dup_note}"
            ).strip()
            ce = (
                f"Shortest logical error{obs_phrase} uses {reported_dist} fault(s): "
                f"{witness_str}; detector/observable XOR: {xor_str}."
            )
        else:
            target_note = (
                f" (expected ≥ {expected_distance})"
                if expected_distance is not None
                else ""
            )
            msg = (
                f"Found a logical-error witness of weight {reported_dist}, an "
                f"upper bound on the distance{target_note}.{dup_note}"
            )
            ce = (
                f"Logical-error witness uses {reported_dist} fault(s): "
                f"{witness_str}; detector/observable XOR: {xor_str}."
            )

    data: dict[str, object] = {
        "cause": ("zero_detector_logical" if zero_detector else "witness_below_target"),
        "distance": reported_dist,
        "exact": exact,
        "witness": [_format_mech(m) for m in witness],
        "witness_indices": sorted_idx,
        "witness_revalidated": True,
        "detector_xor": det_xor,
        "observable_xor": obs_xor,
        "per_observable": obs_dists,
        "search": search_budget,
        **dup_info,
    }
    if expected_distance is not None:
        data["expected_distance"] = expected_distance
    if not exact and not zero_detector:
        data["distance_upper_bound"] = reported_dist
    if min_observable is not None and min_observable in obs_xor:
        data["observable"] = min_observable
    if extra_data:
        data.update(extra_data)

    return PropertyResult(
        name="distance",
        passed=False,
        severity="error",
        status="verdict",
        message=msg,
        counter_example=ce,
        counter_example_data=data,
    )


def _distance_inconclusive_result(
    *,
    message: str,
    counter_example: str,
    expected_distance: int | None,
    obs_dists: dict[int, int | None],
    exact: bool,
    dup_info: dict[str, object],
    search_budget: dict[str, object],
    min_distance: int | None = None,
    min_observable: int | None = None,
    extra_data: dict[str, object] | None = None,
) -> PropertyResult:
    """Build a refutation-only inconclusive result with budget and pilot-rate context."""
    data: dict[str, object] = {
        "cause": "distance_inconclusive",
        "exact": exact,
        "per_observable": obs_dists,
        "search": search_budget,
        "certified_pass_excluded": True,
        "pilot_false_inconclusive_rate": _PILOT_FALSE_INCONCLUSIVE_RATE,
        **dup_info,
    }
    if expected_distance is not None:
        data["expected_distance"] = expected_distance
    if min_distance is not None:
        data["distance"] = min_distance
        # Only a graphlike DEM's graph value is a distance; otherwise it is an
        # estimate that can exceed the true distance.
        data["distance_kind"] = "exact" if exact else "estimate"
    if min_observable is not None:
        data["observable"] = min_observable
    if extra_data:
        data.update(extra_data)
    return PropertyResult(
        name="distance",
        passed=False,
        severity="error",
        status="inconclusive",
        message=message,
        counter_example=counter_example,
        counter_example_data=data,
    )


@dataclass(frozen=True)
class _NeighborhoodSearchOutcome:
    """Result of a connected-neighborhood undetectable-logical search."""

    witness_weight: int | None
    witness_indices: tuple[int, ...] | None
    exhausted_weight: int
    exact_minimum: bool
    budget_exhausted: bool
    radius_truncated: bool
    nodes_visited: int
    unique_mechanisms: int
    seed_count: int


def _connected_find_logical(
    mechs: list[ErrorMechanism],
    observables: set[int],
    *,
    max_weight: int,
    max_radius: int | None = None,
    max_nodes: int = _MAX_COMBINATIONS,
) -> _NeighborhoodSearchOutcome:
    """Search connected detector-sharing neighborhoods for undetectable logicals.

    Exploits the detector-sharing connectedness lemma (Proxima, arXiv:2611.19715
    §3.2): every minimum-weight undetectable logical fault set is connected
    under detector-sharing adjacency, so a minimum-weight set of weight ``w``
    lies within ``w - 1`` hops of each of its faults and contains at least one
    observable-flipping seed mechanism.

    Iterative deepening (``w = 1..max_weight``) with minimum-remaining-values
    (MRV) syndrome-directed branching and banned-set symmetry breaking visits
    each candidate subset at most once. When ``max_radius`` is ``None`` (or
    ``>= w - 1``) and ``max_nodes`` is not hit, absence at weight ``w`` is
    exhaustive. Any returned witness is an exact GF(2) logical fault set (a
    sound upper bound on distance); absence under radius or node truncation is
    never reported as exhaustive.
    """
    if max_weight < 1 or not mechs:
        return _NeighborhoodSearchOutcome(
            witness_weight=None,
            witness_indices=None,
            exhausted_weight=max(max_weight, 0),
            exact_minimum=False,
            budget_exhausted=False,
            radius_truncated=False,
            nodes_visited=0,
            unique_mechanisms=0,
            seed_count=0,
        )

    all_dets = sorted({d for m in mechs for d in m.detectors})
    all_obs = sorted(set(observables).union(*(m.observables for m in mechs)))
    det_to_bit = {d: idx for idx, d in enumerate(all_dets)}
    obs_to_bit = {o: idx for idx, o in enumerate(all_obs)}

    # Deduplicate identical (detector_mask, observable_mask) signatures and drop
    # null mechanisms (0, 0): neither duplicate copies nor null mechanisms can
    # appear in a minimum-weight undetectable logical fault set.
    seen_sig: set[tuple[int, int]] = set()
    orig_indices: list[int] = []
    det_masks: list[int] = []
    obs_masks: list[int] = []
    det_bits: list[tuple[int, ...]] = []
    for orig_idx, mech in enumerate(mechs):
        dm = 0
        bits: list[int] = []
        for d in mech.detectors:
            bit = det_to_bit[d]
            dm |= 1 << bit
            bits.append(bit)
        om = 0
        for o in mech.observables:
            om |= 1 << obs_to_bit[o]
        if dm == 0 and om == 0:
            continue
        sig = (dm, om)
        if sig in seen_sig:
            continue
        seen_sig.add(sig)
        orig_indices.append(orig_idx)
        det_masks.append(dm)
        obs_masks.append(om)
        det_bits.append(tuple(bits))

    unique_count = len(orig_indices)
    obs_seeds = [idx for idx in range(unique_count) if obs_masks[idx] != 0]
    seed_count = len(obs_seeds)
    if not obs_seeds:
        return _NeighborhoodSearchOutcome(
            witness_weight=None,
            witness_indices=None,
            exhausted_weight=max_weight,
            exact_minimum=False,
            budget_exhausted=False,
            radius_truncated=False,
            nodes_visited=0,
            unique_mechanisms=unique_count,
            seed_count=0,
        )

    nodes_visited = 0

    for seed in obs_seeds:
        if nodes_visited >= max_nodes:
            return _NeighborhoodSearchOutcome(
                witness_weight=None,
                witness_indices=None,
                exhausted_weight=0,
                exact_minimum=False,
                budget_exhausted=True,
                radius_truncated=False,
                nodes_visited=nodes_visited,
                unique_mechanisms=unique_count,
                seed_count=seed_count,
            )
        nodes_visited += 1
        if det_masks[seed] == 0:
            return _NeighborhoodSearchOutcome(
                witness_weight=1,
                witness_indices=(orig_indices[seed],),
                exhausted_weight=0,
                exact_minimum=True,
                budget_exhausted=False,
                radius_truncated=False,
                nodes_visited=nodes_visited,
                unique_mechanisms=unique_count,
                seed_count=seed_count,
            )

    exhausted_weight = 1
    if max_weight == 1:
        return _NeighborhoodSearchOutcome(
            witness_weight=None,
            witness_indices=None,
            exhausted_weight=exhausted_weight,
            exact_minimum=False,
            budget_exhausted=False,
            radius_truncated=False,
            nodes_visited=nodes_visited,
            unique_mechanisms=unique_count,
            seed_count=seed_count,
        )

    by_det_mask: dict[int, list[int]] = {}
    det_to_mechs: dict[int, list[int]] = {}
    max_det_arity = 0
    for idx in range(unique_count):
        dm = det_masks[idx]
        if dm == 0:
            continue
        by_det_mask.setdefault(dm, []).append(idx)
        bits_tuple = det_bits[idx]
        if len(bits_tuple) > max_det_arity:
            max_det_arity = len(bits_tuple)
        for bit in bits_tuple:
            det_to_mechs.setdefault(bit, []).append(idx)

    def _hop_neighborhood(seed: int, radius: int) -> set[int]:
        visited = {seed}
        if radius <= 0:
            return visited
        queue: deque[tuple[int, int]] = deque([(seed, 0)])
        seen_bits: set[int] = set()
        while queue:
            cur, dist = queue.popleft()
            if dist >= radius:
                continue
            for bit in det_bits[cur]:
                if bit in seen_bits:
                    continue
                seen_bits.add(bit)
                for nxt in det_to_mechs.get(bit, ()):
                    if nxt not in visited:
                        visited.add(nxt)
                        queue.append((nxt, dist + 1))
        return visited

    neighborhood_cache: dict[tuple[int, int], set[int]] = {}
    budget_exhausted = False
    radius_truncated = False

    def _dfs(
        res_det: int,
        res_obs: int,
        rem: int,
        chosen: list[int],
        chosen_set: set[int],
        banned: set[int],
        allowed: set[int] | None,
    ) -> tuple[int, ...] | None:
        nonlocal nodes_visited, budget_exhausted
        if nodes_visited >= max_nodes:
            budget_exhausted = True
            return None
        nodes_visited += 1
        if not nodes_visited & 1023:
            _distance_time_check()

        if res_det == 0:
            if res_obs != 0:
                return tuple(chosen)
            return None
        if rem == 0:
            return None
        if res_det.bit_count() > rem * max_det_arity:
            return None

        if rem == 1:
            for j in by_det_mask.get(res_det, ()):
                if j in chosen_set or j in banned:
                    continue
                if allowed is not None and j not in allowed:
                    continue
                if (res_obs ^ obs_masks[j]) != 0:
                    return tuple(chosen) + (j,)
            return None

        best_cand: list[int] | None = None
        tmp = res_det
        while tmp:
            lsb = tmp & -tmp
            bit = lsb.bit_length() - 1
            tmp ^= lsb
            cand = [
                j
                for j in det_to_mechs.get(bit, ())
                if j not in chosen_set
                and j not in banned
                and (allowed is None or j in allowed)
            ]
            if not cand:
                return None
            if best_cand is None or len(cand) < len(best_cand):
                best_cand = cand
                if len(best_cand) == 1:
                    break
        assert best_cand is not None

        added_to_banned: list[int] = []
        try:
            for j in best_cand:
                chosen.append(j)
                chosen_set.add(j)
                found = _dfs(
                    res_det ^ det_masks[j],
                    res_obs ^ obs_masks[j],
                    rem - 1,
                    chosen,
                    chosen_set,
                    banned,
                    allowed,
                )
                chosen.pop()
                chosen_set.remove(j)
                if found is not None:
                    return found
                if budget_exhausted:
                    return None
                banned.add(j)
                added_to_banned.append(j)
        finally:
            for j in added_to_banned:
                banned.remove(j)
        return None

    for w in range(2, max_weight + 1):
        truncated_this_w = max_radius is not None and max_radius < w - 1
        if truncated_this_w:
            radius_truncated = True
        for seed_pos, seed in enumerate(obs_seeds):
            if budget_exhausted:
                break
            allowed: set[int] | None = None
            if truncated_this_w:
                assert max_radius is not None
                key = (seed, max_radius)
                allowed = neighborhood_cache.get(key)
                if allowed is None:
                    allowed = _hop_neighborhood(seed, max_radius)
                    neighborhood_cache[key] = allowed
                banned: set[int] = set()
            else:
                banned = set(obs_seeds[:seed_pos])

            found = _dfs(
                det_masks[seed],
                obs_masks[seed],
                w - 1,
                [seed],
                {seed},
                banned,
                allowed,
            )
            if found is not None:
                mapped = tuple(sorted(orig_indices[idx] for idx in found))
                return _NeighborhoodSearchOutcome(
                    witness_weight=len(mapped),
                    witness_indices=mapped,
                    exhausted_weight=exhausted_weight,
                    exact_minimum=(exhausted_weight == len(mapped) - 1),
                    budget_exhausted=budget_exhausted,
                    radius_truncated=radius_truncated,
                    nodes_visited=nodes_visited,
                    unique_mechanisms=unique_count,
                    seed_count=seed_count,
                )

        if budget_exhausted:
            break
        if not truncated_this_w and exhausted_weight == w - 1:
            exhausted_weight = w

    return _NeighborhoodSearchOutcome(
        witness_weight=None,
        witness_indices=None,
        exhausted_weight=exhausted_weight,
        exact_minimum=False,
        budget_exhausted=budget_exhausted,
        radius_truncated=radius_truncated,
        nodes_visited=nodes_visited,
        unique_mechanisms=unique_count,
        seed_count=seed_count,
    )


def _bounded_refutation_search(
    model: ErrorModel,
    max_weight: int,
    *,
    flat: list[ErrorMechanism],
    max_nodes: int = _MAX_COMBINATIONS,
) -> tuple[int | None, list[int] | None, bool, dict[str, object]]:
    """Run MITM search and fall back to connected-neighborhood search on large DEMs."""
    requested_max_weight = max_weight
    max_weight = min(max_weight, len(flat))
    mitm_result = _mitm_find_logical_with_budget(model, max_weight, flat=flat)
    weight, indices, complete, _budget = mitm_result
    if requested_max_weight != max_weight:
        budget = {**_budget, "requested_max_search_weight": requested_max_weight}
        mitm_result = (weight, indices, complete, budget)
    if weight is not None or complete:
        return mitm_result

    outcome = _connected_find_logical(
        flat,
        model.observables,
        max_weight=max_weight,
        max_radius=None,
        max_nodes=max_nodes,
    )
    exhausted = outcome.exhausted_weight == max_weight and not outcome.budget_exhausted
    budget: dict[str, object] = {
        "search_mode": "neighborhood_fallback",
        "max_search_weight": max_weight,
        "num_mechanisms": len(flat),
        "unique_mechanisms": outcome.unique_mechanisms,
        "seed_count": outcome.seed_count,
        "combination_budget": max_nodes,
        "estimated_combinations": outcome.nodes_visited,
        "combinations_searched": outcome.nodes_visited,
        "node_budget": max_nodes,
        "nodes_visited": outcome.nodes_visited,
        "max_clean_weight": outcome.exhausted_weight,
        "budget_exhausted": outcome.budget_exhausted,
        "exhausted": exhausted,
    }
    if requested_max_weight != max_weight:
        budget["requested_max_search_weight"] = requested_max_weight
    if outcome.witness_weight is not None and outcome.witness_indices is not None:
        return (
            outcome.witness_weight,
            list(outcome.witness_indices),
            outcome.exact_minimum,
            budget,
        )
    return None, None, exhausted, budget


def _check_distance_neighborhood(
    model: ErrorModel,
    expected_distance: int | None,
    *,
    limit: int,
    max_radius: int | None,
    max_nodes: int,
) -> PropertyResult:
    """Connected-neighborhood refutation mode for ``check_distance``."""
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        return PropertyResult(
            name="distance",
            passed=False,
            severity="warning",
            status="skipped",
            message=f"skipped: search limit must be a positive integer (got {limit!r}).",
            counter_example=f"invalid search limit: {limit!r}",
            counter_example_data={"method": "neighborhood", "search_limit": limit},
        )
    if isinstance(max_nodes, bool) or not isinstance(max_nodes, int) or max_nodes < 1:
        return PropertyResult(
            name="distance",
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                f"skipped: max_nodes must be a positive integer (got {max_nodes!r})."
            ),
            counter_example=f"invalid max_nodes: {max_nodes!r}",
            counter_example_data={"method": "neighborhood", "max_nodes": max_nodes},
        )
    if max_radius is not None and (
        isinstance(max_radius, bool)
        or not isinstance(max_radius, int)
        or max_radius < 0
    ):
        return PropertyResult(
            name="distance",
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                "skipped: max_radius must be a non-negative integer or None "
                f"(got {max_radius!r})."
            ),
            counter_example=f"invalid max_radius: {max_radius!r}",
            counter_example_data={"method": "neighborhood", "max_radius": max_radius},
        )

    if not model.observables:
        return PropertyResult(
            name="distance",
            passed=False,
            severity="warning",
            status="skipped",
            message="Skipped: no logical observables declared.",
            counter_example="skipped: no logical observables declared",
            counter_example_data={"method": "neighborhood", "reason": "no_observables"},
        )

    model._validate_tree()
    num_mechanisms = _tree_mechanism_count(model.error_mechanisms)
    mech_cap = max(_MAX_NEIGHBORHOOD_MECHANISMS, max_nodes)
    if num_mechanisms > mech_cap:
        guard_budget: dict[str, object] = {
            "search_mode": "neighborhood",
            "search_limit": limit,
            "num_mechanisms": num_mechanisms,
            "node_budget": max_nodes,
            "nodes_visited": 0,
            "max_radius": max_radius,
            "max_clean_weight": 0,
            "radius_truncated": False,
            "budget_exhausted": True,
            "exhausted": False,
            "expansion_guard": mech_cap,
        }
        msg = (
            f"inconclusive: model expands to {num_mechanisms} mechanisms, "
            f"exceeding the neighborhood expansion guard of {mech_cap}."
        )
        ce = f"{num_mechanisms} expanded mechanisms exceed expansion guard {mech_cap}."
        if expected_distance is not None:
            return _distance_inconclusive_result(
                message=msg,
                counter_example=ce,
                expected_distance=expected_distance,
                obs_dists={},
                exact=False,
                dup_info={},
                search_budget=guard_budget,
                extra_data={
                    "method": "neighborhood",
                    "num_mechanisms": num_mechanisms,
                    "expansion_guard": mech_cap,
                    "nodes_visited": 0,
                    "budget_exhausted": True,
                    "exhausted": False,
                },
            )
        return PropertyResult(
            name="distance",
            passed=False,
            severity="error",
            status="inconclusive",
            message=msg,
            counter_example=ce,
            counter_example_data={
                "method": "neighborhood",
                "num_mechanisms": num_mechanisms,
                "expansion_guard": mech_cap,
                "search_limit": limit,
                "max_radius": max_radius,
                "max_nodes": max_nodes,
                "nodes_visited": 0,
                "budget_exhausted": True,
                "exhausted": False,
                "search": guard_budget,
            },
        )

    flat = model.flattened()
    # Disclose duplicate signatures on raw flattened instructions before
    # internal signature deduplication inside _connected_find_logical.
    dup_info = _duplicate_signature_info(flat)
    outcome = _connected_find_logical(
        flat,
        model.observables,
        max_weight=limit,
        max_radius=max_radius,
        max_nodes=max_nodes,
    )
    exhausted = outcome.exhausted_weight == limit and not outcome.budget_exhausted
    search_budget: dict[str, object] = {
        "search_mode": "neighborhood",
        "search_limit": limit,
        "num_mechanisms": len(flat),
        "unique_mechanisms": outcome.unique_mechanisms,
        "seed_count": outcome.seed_count,
        "node_budget": max_nodes,
        "nodes_visited": outcome.nodes_visited,
        "max_radius": max_radius,
        "max_clean_weight": outcome.exhausted_weight,
        "radius_truncated": outcome.radius_truncated,
        "budget_exhausted": outcome.budget_exhausted,
        "exhausted": exhausted,
    }

    if outcome.seed_count == 0:
        msg = (
            "inconclusive: no mechanism flips any declared observable "
            "(check observable_coverage)."
        )
        ce = "No observable-flipping mechanisms in model."
        if expected_distance is not None:
            return _distance_inconclusive_result(
                message=msg,
                counter_example=ce,
                expected_distance=expected_distance,
                obs_dists={},
                exact=False,
                dup_info=dup_info,
                search_budget=search_budget,
                extra_data={
                    "method": "neighborhood",
                    "seed_count": 0,
                    "unique_mechanisms": outcome.unique_mechanisms,
                    "search_limit": limit,
                    "max_radius": max_radius,
                    "max_nodes": max_nodes,
                    "nodes_visited": outcome.nodes_visited,
                },
            )
        return PropertyResult(
            name="distance",
            passed=False,
            severity="error",
            status="inconclusive",
            message=msg,
            counter_example=ce,
            counter_example_data={
                "method": "neighborhood",
                "seed_count": 0,
                "unique_mechanisms": outcome.unique_mechanisms,
                "search_limit": limit,
                "max_radius": max_radius,
                "max_nodes": max_nodes,
                "nodes_visited": outcome.nodes_visited,
                "search": search_budget,
                **dup_info,
            },
        )

    if outcome.witness_weight is not None and outcome.witness_indices is not None:
        w = outcome.witness_weight
        evidence_label = (
            "measured (connected-neighborhood refutation; exact minimum within scope)"
            if outcome.exact_minimum
            else "measured (connected-neighborhood refutation; upper bound)"
        )
        shared_extra: dict[str, object] = {
            "method": "neighborhood",
            "distance_upper_bound": w,
            "smallest_witness_weight": w,
            "exact_minimum": outcome.exact_minimum,
            "search_limit": limit,
            "max_radius": max_radius,
            "max_clean_weight": outcome.exhausted_weight,
            "nodes_visited": outcome.nodes_visited,
            "max_nodes": max_nodes,
            "unique_mechanisms": outcome.unique_mechanisms,
            "seed_count": outcome.seed_count,
            "budget_exhausted": outcome.budget_exhausted,
            "radius_truncated": outcome.radius_truncated,
            "evidence_label": evidence_label,
        }
        if expected_distance is not None:
            if w < expected_distance:
                return _distance_witness_failure(
                    flat,
                    outcome.witness_indices,
                    expected_distance=expected_distance,
                    obs_dists={},
                    exact=outcome.exact_minimum,
                    dup_info=dup_info,
                    search_budget=search_budget,
                    source_desc=(
                        f"Connected-neighborhood search found a logical error of "
                        f"weight {w}."
                    ),
                    extra_data=shared_extra,
                )
            valid, det_xor, obs_xor, sorted_idx = _revalidate_witness(
                flat, outcome.witness_indices
            )
            dup_note = (
                " Duplicate (detectors, observables) signatures are present."
                if dup_info.get("duplicate_signatures_present")
                else ""
            )
            extra_inconclusive: dict[str, object] = {
                **shared_extra,
                "witness_revalidated": valid,
                "evidence_label": "inconclusive (refutation-only gate)",
                "scope_note": (
                    "Under the refutation-only contract, a witness at or above "
                    "expected_distance does not certify the target (this check "
                    "refutes and never certifies a pass)."
                ),
            }
            if valid:
                extra_inconclusive["witness"] = [
                    _format_mech(flat[i]) for i in sorted_idx
                ]
                extra_inconclusive["witness_indices"] = sorted_idx
                extra_inconclusive["detector_xor"] = det_xor
                extra_inconclusive["observable_xor"] = obs_xor
            else:
                extra_inconclusive["witness_revalidation_failed"] = True
            return _distance_inconclusive_result(
                message=(
                    f"inconclusive: refutation-only connected-neighborhood search "
                    f"through weight {limit} found witness at weight {w} >= "
                    f"expected {expected_distance} (this check never certifies a pass, "
                    f"28.6% pilot false-inconclusive rate).{dup_note}"
                ),
                counter_example=(
                    f"No below-target witness found within search limit {limit} "
                    f"(found weight {w} >= {expected_distance}; clean weights "
                    f"verified through {outcome.exhausted_weight})."
                ),
                expected_distance=expected_distance,
                obs_dists={},
                exact=outcome.exact_minimum,
                dup_info=dup_info,
                search_budget=search_budget,
                extra_data=extra_inconclusive,
            )

        valid, det_xor, obs_xor, sorted_idx = _revalidate_witness(
            flat, outcome.witness_indices
        )
        if not valid:
            return _distance_inconclusive_result(
                message=(
                    "inconclusive: candidate neighborhood witness failed "
                    "independent GF(2) re-validation."
                ),
                counter_example=(
                    "Candidate neighborhood witness failed independent GF(2) "
                    "re-validation."
                ),
                expected_distance=None,
                obs_dists={},
                exact=False,
                dup_info=dup_info,
                search_budget=search_budget,
                extra_data={
                    **shared_extra,
                    "witness_revalidated": False,
                    "witness_revalidation_failed": True,
                },
            )
        witness_strs = [_format_mech(flat[i]) for i in sorted_idx]
        witness_summary = " + ".join(witness_strs)
        xor_str = _format_xor_summary(det_xor, obs_xor)
        return PropertyResult(
            name="distance",
            passed=False,
            # The declared severity of distance (CheckSpec, SARIF rule).
            severity="error",
            status="verdict",
            message=(
                f"Found a detector-free logical witness of weight {len(sorted_idx)} "
                "via connected-neighborhood search."
            ),
            counter_example=(
                f"Witness of weight {len(sorted_idx)}: {witness_summary}; "
                f"detector/observable XOR: {xor_str}."
            ),
            counter_example_data={
                "distance": len(sorted_idx),
                "witness": witness_strs,
                "witness_indices": sorted_idx,
                "witness_revalidated": True,
                "detector_xor": det_xor,
                "observable_xor": obs_xor,
                "search": search_budget,
                **shared_extra,
                **dup_info,
            },
        )

    scope_note = (
        "Absence is established only up to max_clean_weight without radius or "
        "node-budget truncation; a budget-limited or refutation-only search never "
        "certifies distance. One DEM mechanism need not correspond to one physical "
        "fault, so this is a DEM-level fault-mechanism bound."
    )
    no_witness_extra: dict[str, object] = {
        "method": "neighborhood",
        "distance_upper_bound": None,
        "smallest_witness_weight": None,
        "exact_minimum": False,
        "search_limit": limit,
        "max_radius": max_radius,
        "max_clean_weight": outcome.exhausted_weight,
        "exhausted": exhausted,
        "nodes_visited": outcome.nodes_visited,
        "max_nodes": max_nodes,
        "unique_mechanisms": outcome.unique_mechanisms,
        "seed_count": outcome.seed_count,
        "budget_exhausted": outcome.budget_exhausted,
        "radius_truncated": outcome.radius_truncated,
        "evidence_label": (
            "inconclusive (exhaustive bounded absence)"
            if exhausted
            else "inconclusive (truncated connected-neighborhood search)"
        ),
        "scope_note": scope_note,
    }

    if expected_distance is not None:
        if outcome.budget_exhausted:
            reason = f"node budget {max_nodes} exhausted"
        elif outcome.radius_truncated:
            assert max_radius is not None  # only a declared cap truncates
            reason = f"radius cap {max_radius} truncated weights > {max_radius + 1}"
        elif outcome.exhausted_weight >= expected_distance - 1:
            reason = "this check never certifies a pass (refutation-only contract)"
        else:
            reason = (
                f"search limit {limit} < expected_distance - 1 "
                f"({expected_distance - 1})"
            )
        dup_note = (
            " Duplicate (detectors, observables) signatures are present."
            if dup_info.get("duplicate_signatures_present")
            else ""
        )
        return _distance_inconclusive_result(
            message=(
                f"inconclusive: refutation-only connected-neighborhood search "
                f"found no witness up to weight {limit} (clean weights through "
                f"{outcome.exhausted_weight}; {reason}; 28.6% pilot "
                f"false-inconclusive rate).{dup_note}"
            ),
            counter_example=(
                f"No witness below {expected_distance} found within budget "
                f"(nodes={outcome.nodes_visited}/{max_nodes}, clean through "
                f"weight {outcome.exhausted_weight}; {reason})."
            ),
            expected_distance=expected_distance,
            obs_dists={},
            exact=False,
            dup_info=dup_info,
            search_budget=search_budget,
            extra_data=no_witness_extra,
        )

    if outcome.budget_exhausted:
        return PropertyResult(
            name="distance",
            passed=False,
            severity="error",
            status="inconclusive",
            message=(
                f"inconclusive: connected-neighborhood search hit the node budget "
                f"of {max_nodes} after verifying clean weights through "
                f"{outcome.exhausted_weight}."
            ),
            counter_example=(
                f"Node budget {max_nodes} reached before completing weight {limit} "
                f"(verified clean through weight {outcome.exhausted_weight})."
            ),
            counter_example_data={
                "search": search_budget,
                **no_witness_extra,
                **dup_info,
            },
        )

    return PropertyResult(
        name="distance",
        passed=False,
        severity="error",
        status="inconclusive",
        message=(
            f"inconclusive: no detector-free logical witness found up to weight "
            f"{limit} (verified clean through weight {outcome.exhausted_weight}; "
            "bounded absence, no distance is reported)."
        ),
        counter_example=(
            f"No witness found up to weight {limit}; bounded absence only."
        ),
        counter_example_data={
            "search": search_budget,
            **no_witness_extra,
            **dup_info,
        },
    )


def _distance_skipped(
    message: str, counter_example: str, data: dict[str, object]
) -> PropertyResult:
    """Build the ``skipped`` result for an invalid ``check_distance`` argument."""
    return PropertyResult(
        name="distance",
        passed=False,
        severity="warning",
        status="skipped",
        message=message,
        counter_example=counter_example,
        counter_example_data=data,
    )


def _is_int_at_least(value: object, minimum: int) -> bool:
    """Return True for a non-``bool`` ``int`` that is at least ``minimum``."""
    return not isinstance(value, bool) and isinstance(value, int) and value >= minimum


def _distance_target_argument_error(
    method: str, expected_distance: int | None
) -> PropertyResult | None:
    """Reject an unknown ``method`` or an invalid ``expected_distance``."""
    if method not in ("graph", "combinatorial", "neighborhood"):
        return _distance_skipped(
            f"skipped: unknown method {method!r}; "
            "allowed: 'graph', 'combinatorial', 'neighborhood'.",
            f"unknown method: {method!r}",
            {"method": method},
        )
    if expected_distance is not None and not _is_int_at_least(expected_distance, 1):
        return _distance_skipped(
            "skipped: expected_distance must be a positive integer or None "
            f"(got {expected_distance!r}).",
            f"invalid expected_distance: {expected_distance!r}",
            {"expected_distance": expected_distance},
        )
    return None


def _distance_budget_argument_error(
    max_search_weight: int | None, max_nodes: int
) -> PropertyResult | None:
    """Reject invalid budgets of the ``graph`` and ``combinatorial`` methods."""
    if max_search_weight is not None and not _is_int_at_least(max_search_weight, 0):
        return _distance_skipped(
            "skipped: max_search_weight must be a non-negative integer "
            f"(got {max_search_weight!r}).",
            f"invalid max_search_weight: {max_search_weight!r}",
            {"max_search_weight": max_search_weight},
        )
    if not _is_int_at_least(max_nodes, 1):
        return _distance_skipped(
            f"skipped: max_nodes must be a positive integer (got {max_nodes!r}).",
            f"invalid max_nodes: {max_nodes!r}",
            {"max_nodes": max_nodes},
        )
    return None


def _combinatorial_target_result(
    mechs: list[ErrorMechanism],
    found: list[Witness],
    weight: int,
    *,
    expected_distance: int,
    limit: int,
    max_combinations: int,
    combinations_searched: int,
    dup_info: dict[str, object],
    search_budget: dict[str, object],
) -> PropertyResult:
    """Contract branch: a declared target and a smallest witness of ``weight``.

    A witness strictly below the target refutes at ``error`` (after GF(2)
    re-validation); one at or above it is ``inconclusive``, never a pass.
    """
    if weight < expected_distance:
        return _distance_witness_failure(
            mechs,
            found[0].mechanisms,
            expected_distance=expected_distance,
            obs_dists={},
            exact=False,
            dup_info=dup_info,
            search_budget=search_budget,
            source_desc=f"A combinatorial logical error of weight {weight} was found.",
            extra_data={
                "method": "combinatorial",
                "smallest_witness_weight": weight,
                "witness_count_at_weight": len(found),
                "search_limit": limit,
                "combinations_searched": combinations_searched,
                "estimated_combinations": combinations_searched,
                "exhausted": True,
                "evidence_label": "measured (exhaustive within scope)",
            },
        )
    return _distance_inconclusive_result(
        message=(
            f"inconclusive: refutation-only combinatorial search through "
            f"weight {limit} found smallest witness at weight {weight} >= "
            f"expected {expected_distance} (this check never certifies a pass)."
        ),
        counter_example=(
            f"No below-target witness found within search limit {limit} "
            f"(smallest found weight {weight} >= {expected_distance})."
        ),
        expected_distance=expected_distance,
        obs_dists={},
        exact=False,
        dup_info=dup_info,
        search_budget=search_budget,
        extra_data={
            "method": "combinatorial",
            "smallest_witness_weight": weight,
            "search_limit": limit,
            "combinations_searched": combinations_searched,
            "estimated_combinations": combinations_searched,
            "max_combinations": max_combinations,
            "exhausted": limit >= len(mechs),
            "evidence_label": "inconclusive (refutation-only gate)",
        },
    )


def _combinatorial_report_result(
    mechs: list[ErrorMechanism],
    found: list[Witness],
    weight: int,
    *,
    limit: int,
    combinations_searched: int,
    dup_info: dict[str, object],
    search_budget: dict[str, object],
) -> PropertyResult:
    """Report-only branch: disclose the smallest re-validated witness found."""
    valid, det_xor, obs_xor, sorted_idx = _revalidate_witness(
        mechs, found[0].mechanisms
    )
    if not valid:
        return _distance_inconclusive_result(
            message="inconclusive: candidate combinatorial witness failed GF(2) re-validation.",
            counter_example="Candidate combinatorial witness failed independent GF(2) re-validation.",
            expected_distance=None,
            obs_dists={},
            exact=False,
            dup_info=dup_info,
            search_budget=search_budget,
            extra_data={"witness_revalidated": False},
        )
    ce = (
        f"mechanisms {list(sorted_idx)} combine to a detector-free "
        f"logical error on observables {obs_xor}"
    )
    return PropertyResult(
        name="distance",
        passed=False,
        # The declared severity of distance (CheckSpec, SARIF rule).
        severity="error",
        status="verdict",
        message=f"Found {len(found)} detector-free logical combination(s) of {weight} mechanisms.",
        counter_example=ce,
        counter_example_data={
            "method": "combinatorial",
            "smallest_witness_weight": weight,
            "witness_count_at_weight": len(found),
            "witnesses": [
                {
                    "mechanisms": list(x.mechanisms),
                    "observable": sorted(x.observable),
                }
                for x in found[:_MAX_SHOWN]
            ],
            "witness": [_format_mech(mechs[i]) for i in sorted_idx],
            "witness_indices": sorted_idx,
            "witness_revalidated": True,
            "detector_xor": det_xor,
            "observable_xor": obs_xor,
            "search": search_budget,
            "search_limit": limit,
            "searched_weights": list(range(1, limit + 1)),
            "max_clean_weight": weight - 1,
            "combinations_searched": combinations_searched,
            "estimated_combinations": combinations_searched,
            "exhausted": True,
            "evidence_label": "measured (exhaustive within scope)",
            **dup_info,
        },
    )


def _combinatorial_no_witness_result(
    mechs: list[ErrorMechanism],
    *,
    expected_distance: int | None,
    limit: int,
    max_combinations: int,
    combinations_searched: int,
    dup_info: dict[str, object],
    search_budget: dict[str, object],
) -> PropertyResult:
    """Contract branch: the bounded search found no witness (bounded absence)."""
    if expected_distance is not None:
        return _distance_inconclusive_result(
            message=(
                f"inconclusive: refutation-only combinatorial search found no "
                f"logical witness of up to {limit} mechanism(s) "
                f"({combinations_searched} combinations searched, budget "
                f"{max_combinations}; this check never certifies a pass)."
            ),
            counter_example=(
                f"No witness found within budget (limit={limit}, "
                f"searched={combinations_searched}/{max_combinations}); "
                f"target ≥ {expected_distance} not certified."
            ),
            expected_distance=expected_distance,
            obs_dists={},
            exact=False,
            dup_info=dup_info,
            search_budget=search_budget,
            extra_data={
                "method": "combinatorial",
                "smallest_witness_weight": None,
                "witness_count_at_weight": 0,
                "search_limit": limit,
                "searched_weights": list(range(1, limit + 1)),
                "combinations_searched": combinations_searched,
                "estimated_combinations": combinations_searched,
                "max_combinations": max_combinations,
                "exhausted": limit >= len(mechs),
                "evidence_label": "inconclusive (bounded absence)",
                "scope_note": (
                    "Absence is established only within the explored weight and "
                    "combination budget; a budget-limited search never certifies "
                    "distance."
                ),
            },
        )

    return PropertyResult(
        name="distance",
        passed=False,
        severity="error",
        status="inconclusive",
        message=(
            f"inconclusive: no detector-free logical combination of up to {limit} "
            "mechanisms found (bounded absence; no distance is reported)."
        ),
        counter_example=(
            f"No witness of up to {limit} mechanism(s) found; bounded absence only."
        ),
        counter_example_data={
            "method": "combinatorial",
            "smallest_witness_weight": None,
            "witness_count_at_weight": 0,
            "search_limit": limit,
            "searched_weights": list(range(1, limit + 1)),
            "max_clean_weight": limit,
            "combinations_searched": combinations_searched,
            "estimated_combinations": combinations_searched,
            "exhausted": True,
            "evidence_label": "inconclusive (bounded absence)",
            "scope_note": (
                "Absence is established only within the explored weight range; "
                "combinations of more than `limit` mechanisms were not examined. "
                "One DEM mechanism need not correspond to one physical fault, so "
                "this is not a circuit-level fault distance."
            ),
            "search": search_budget,
            **dup_info,
        },
    )


def _check_distance_combinatorial(
    model: ErrorModel,
    expected_distance: int | None,
    *,
    limit: int,
    max_search_weight: int | None,
    max_combinations: int,
) -> PropertyResult:
    """``method="combinatorial"``: bounded global subset search through ``limit``."""
    if (
        isinstance(limit, bool)
        or not isinstance(limit, int)
        or limit < 1
        or isinstance(max_combinations, bool)
        or not isinstance(max_combinations, int)
        or max_combinations < 1
    ):
        # Argument errors come first: _prepare_bounded_search reports them
        # before it flattens anything.
        _mechs, blocked = _prepare_bounded_search(
            model, "distance", limit, max_combinations
        )
        assert blocked is not None
        return blocked
    if not model.observables:
        return PropertyResult(
            name="distance",
            passed=False,
            severity="warning",
            status="skipped",
            message="Skipped: no logical observables declared.",
            counter_example="skipped: no logical observables declared",
            counter_example_data={
                "method": "combinatorial",
                "reason": "no_observables",
            },
        )
    if max_search_weight == 0:
        # A zero search weight disables the search; it is not an invalid limit.
        return _distance_inconclusive_result(
            message=(
                "inconclusive: max_search_weight=0 disables the combinatorial "
                "search, so no witness was looked for."
            ),
            counter_example="combinatorial search disabled (max_search_weight=0)",
            expected_distance=expected_distance,
            obs_dists={},
            exact=False,
            dup_info={},
            search_budget=_unsearched_budget("disabled", 0, len(model.flattened())),
            extra_data={"method": "combinatorial"},
        )
    if (
        max_search_weight is not None
        and not isinstance(limit, bool)
        and isinstance(limit, int)
    ):
        limit = min(limit, max_search_weight)

    mechs, blocked = _prepare_bounded_search(model, "distance", limit, max_combinations)
    if blocked is not None:
        if blocked.status == "inconclusive":
            blocked.severity = "error"
        return blocked
    assert mechs is not None
    dup_info = _duplicate_signature_info(mechs)
    witnesses_by_w = _search_witnesses(mechs, limit)
    combinations_searched = _combination_count(len(mechs), limit)
    search_budget: dict[str, object] = {
        "search_mode": "combinatorial",
        "search_limit": limit,
        "num_mechanisms": len(mechs),
        "combination_budget": max_combinations,
        "estimated_combinations": combinations_searched,
        "combinations_searched": combinations_searched,
        "exhausted": limit >= len(mechs),
    }
    if not witnesses_by_w:
        return _combinatorial_no_witness_result(
            mechs,
            expected_distance=expected_distance,
            limit=limit,
            max_combinations=max_combinations,
            combinations_searched=combinations_searched,
            dup_info=dup_info,
            search_budget=search_budget,
        )

    weight = min(witnesses_by_w)
    found = witnesses_by_w[weight]
    if expected_distance is not None:
        return _combinatorial_target_result(
            mechs,
            found,
            weight,
            expected_distance=expected_distance,
            limit=limit,
            max_combinations=max_combinations,
            combinations_searched=combinations_searched,
            dup_info=dup_info,
            search_budget=search_budget,
        )
    return _combinatorial_report_result(
        mechs,
        found,
        weight,
        limit=limit,
        combinations_searched=combinations_searched,
        dup_info=dup_info,
        search_budget=search_budget,
    )


_SearchResult = tuple[int | None, list[int] | None, bool, dict[str, object]]


def _closest_observable(obs_dists: dict[int, int | None]) -> tuple[int, int] | None:
    """Return ``(distance, observable)`` for the nearest reachable observable.

    Ties resolve to the smallest observable index. ``None`` when the decoding
    graph reaches no observable.
    """
    reachable = {obs: d for obs, d in obs_dists.items() if d is not None}
    if not reachable:
        return None
    min_distance = min(reachable.values())
    return min_distance, min(obs for obs, d in reachable.items() if d == min_distance)


def _distance_search_depth(
    max_search_weight: int | None, expected_distance: int | None
) -> int | None:
    """Weight bound for the bounded refutation search, or ``None`` to skip it.

    The search never looks above ``max_search_weight`` and, with a declared
    target, only strictly below it; a bound under 2 leaves nothing to search
    that the graph pass does not already settle.
    """
    if not max_search_weight or max_search_weight < 2:
        return None
    depth = max_search_weight
    if expected_distance is not None:
        depth = min(depth, expected_distance - 1)
    return depth if depth >= 2 else None


def _unsearched_budget(
    mode: str, max_search_weight: int | None, num_mechanisms: int
) -> dict[str, object]:
    """Search-budget record for a bounded search that did not run."""
    return {
        "search_mode": mode,
        "max_search_weight": max_search_weight,
        "num_mechanisms": num_mechanisms,
        "combination_budget": _MITM_COMBINATION_BUDGET,
        "estimated_combinations": 0,
        "combinations_searched": 0,
        "exhausted": False,
    }


def _zero_detector_logical_index(
    flat: list[ErrorMechanism], observable: int
) -> int | None:
    """Index of a zero-detector logical mechanism, preferring one on ``observable``."""
    for idx, mech in enumerate(flat):
        if not mech.detectors and observable in mech.observables:
            return idx
    for idx, mech in enumerate(flat):
        if not mech.detectors and mech.observables:
            return idx
    return None


def _distance_unreachable_result(
    model: ErrorModel,
    flat: list[ErrorMechanism],
    expected_distance: int | None,
    *,
    max_search_weight: int | None,
    max_nodes: int,
    obs_dists: dict[int, int | None],
    dup_info: dict[str, object],
) -> PropertyResult:
    """Contract branch: the decoding graph reaches no observable.

    Only the bounded search can then produce evidence: a re-validated witness
    refutes a declared target or is disclosed in report-only mode; anything
    else is ``inconclusive``.
    """
    search_budget = _unsearched_budget("disabled", max_search_weight, len(flat))
    found_weight: int | None = None
    found_indices: list[int] | None = None
    depth = _distance_search_depth(max_search_weight, expected_distance)
    if depth is not None:
        search_result = _bounded_refutation_search(
            model, depth, flat=flat, max_nodes=max_nodes
        )
        found_weight, found_indices = search_result[0], search_result[1]
        search_budget = dict(search_result[3])

    if found_weight is not None and found_indices is not None:
        if expected_distance is not None and found_weight < expected_distance:
            return _distance_witness_failure(
                flat,
                found_indices,
                expected_distance=expected_distance,
                obs_dists=obs_dists,
                exact=False,
                dup_info=dup_info,
                search_budget=search_budget,
                source_desc=(
                    f"A logical error of weight {found_weight} was found by bounded search."
                ),
                extra_data={"search": search_budget},
            )
        if expected_distance is None:
            valid, det_xor, obs_xor, sorted_idx = _revalidate_witness(
                flat, found_indices
            )
            if valid:
                # The graph reached no observable, yet a logical exists: on a
                # hypergraph DEM the star expansion missed it, so nothing is
                # exact and the report-only result is never a pass.
                return PropertyResult(
                    name="distance",
                    passed=False,
                    severity="error",
                    status="inconclusive",
                    message=(
                        f"inconclusive: distance at most {found_weight} "
                        "(report-only bounded search found a re-validated logical "
                        "error; the decoding graph reaches no observable, so no "
                        "distance is reported)."
                    ),
                    counter_example=(
                        f"re-validated logical error of weight {found_weight}; "
                        "no reachable observable in the decoding graph"
                    ),
                    counter_example_data={
                        "per_observable": obs_dists,
                        "witness": [_format_mech(flat[i]) for i in sorted_idx],
                        "witness_indices": sorted_idx,
                        "witness_revalidated": True,
                        "detector_xor": det_xor,
                        "observable_xor": obs_xor,
                        "search": search_budget,
                        **dup_info,
                    },
                )

    return _distance_inconclusive_result(
        message=(
            "inconclusive: could not determine distance (no reachable observables "
            "in decoding graph); bounded search did not find a below-target "
            f"witness (budget: {search_budget['combinations_searched']}/"
            f"{search_budget['combination_budget']}, max_search_weight="
            f"{search_budget['max_search_weight']}; 28.6% pilot "
            "false-inconclusive rate)."
        ),
        counter_example="No reachable observables in decoding graph; no witness found within budget.",
        expected_distance=expected_distance,
        obs_dists=obs_dists,
        exact=False,
        dup_info=dup_info,
        search_budget=search_budget,
    )


def _distance_below_target_result(
    model: ErrorModel,
    flat: list[ErrorMechanism],
    expected_distance: int,
    *,
    min_distance: int,
    min_observable: int,
    exact: bool,
    obs_dists: dict[int, int | None],
    dup_info: dict[str, object],
    search_result: _SearchResult | None,
    search_budget: dict[str, object],
    fallback_depth: int | None = None,
    max_nodes: int = _MAX_COMBINATIONS,
) -> PropertyResult:
    """Contract branch: the lower bound is below the declared target.

    A concrete re-validated witness (the graphlike shortest path, else the
    bounded search's) refutes at ``error``. A below-target bound without a
    witness is ``inconclusive``, not a failure.
    """
    if exact:
        witness_indices = _observable_witness_indices(model, min_observable, flat)
        if witness_indices is not None and len(witness_indices) < expected_distance:
            return _distance_witness_failure(
                flat,
                witness_indices,
                expected_distance=expected_distance,
                obs_dists=obs_dists,
                exact=True,
                dup_info=dup_info,
                search_budget=search_budget,
                min_observable=min_observable,
                source_desc=(
                    f"The DEM is graphlike (all mechanisms weight ≤ 2), so this "
                    f"distance is exact: a logical error of weight {len(witness_indices)} "
                    f"provably exists."
                ),
            )
        if search_result is None and fallback_depth is not None:
            # The exact witness could not be rebuilt: search for one.
            search_result = _bounded_refutation_search(
                model, fallback_depth, flat=flat, max_nodes=max_nodes
            )
            search_budget = dict(search_result[3])
    if search_result is not None:
        found_weight, found_indices, _complete, _budget = search_result
        if (
            found_weight is not None
            and found_indices is not None
            and found_weight < expected_distance
        ):
            return _distance_witness_failure(
                flat,
                found_indices,
                expected_distance=expected_distance,
                obs_dists=obs_dists,
                exact=False,
                dup_info=dup_info,
                search_budget=search_budget,
                min_observable=min_observable,
                source_desc=(
                    f"A logical error of weight {found_weight} was found by bounded search."
                ),
            )

    # Estimate below target without a confirmed witness: explicit inconclusive (exit 2).
    return _distance_inconclusive_result(
        message=(
            f"inconclusive: the graph value is {min_distance}, "
            f"expected ≥ {expected_distance}. The DEM contains hypergraph "
            f"mechanisms (weight > 2), so this value is an estimate, not a "
            f"bound: the true distance may be lower or higher. No fail can be "
            f"declared without a concrete re-validated witness (budget: "
            f"{search_budget['combinations_searched']}/"
            f"{search_budget['combination_budget']}, max_search_weight="
            f"{search_budget['max_search_weight']}; 28.6% pilot "
            "false-inconclusive rate)."
        ),
        counter_example=(
            f"Graph estimate for L{min_observable}: {min_distance} fault(s) "
            f"(not a bound on hypergraph DEMs); no witness found within budget."
        ),
        expected_distance=expected_distance,
        obs_dists=obs_dists,
        exact=False,
        dup_info=dup_info,
        search_budget=search_budget,
        min_distance=min_distance,
        min_observable=min_observable,
    )


def _distance_withheld_pass_result(
    expected_distance: int,
    *,
    min_distance: int,
    min_observable: int,
    exact: bool,
    obs_dists: dict[int, int | None],
    dup_info: dict[str, object],
    search_budget: dict[str, object],
) -> PropertyResult:
    """Contract branch: no witness below the declared target, pass withheld.

    Refutation-only contract: this check finds counter-examples and never
    certifies a pass when ``expected_distance`` is declared. Certifying a
    distance is not a goal of emlint.
    """
    dup_note = (
        " Duplicate (detectors, observables) signatures are present."
        if dup_info["duplicate_signatures_present"]
        else ""
    )
    return _distance_inconclusive_result(
        message=(
            f"inconclusive: refutation-only distance gate found no witness below "
            f"{expected_distance} (graph value: {min_distance}, "
            f"{'exact graphlike' if exact else 'estimate, not a bound on hypergraph DEMs'}; "
            f"this check refutes and never certifies a pass, "
            f"28.6% pilot false-inconclusive rate).{dup_note}"
        ),
        counter_example=(
            f"No below-target witness found (target ≥ {expected_distance}, "
            f"graph value {min_distance}); no pass is certified."
        ),
        expected_distance=expected_distance,
        obs_dists=obs_dists,
        exact=exact,
        dup_info=dup_info,
        search_budget=search_budget,
        min_distance=min_distance,
        min_observable=min_observable,
    )


def _distance_estimate_only_result(
    *,
    estimate: int,
    min_observable: int,
    cleared_through: int | None,
    flat: list[ErrorMechanism],
    search_result: _SearchResult | None,
    obs_dists: dict[int, int | None],
    dup_info: dict[str, object],
    search_budget: dict[str, object],
) -> PropertyResult:
    """Report-only result on a hypergraph DEM: no distance, only what is sound.

    The graph value is a star-expansion estimate and can be above or below
    the true distance, so it is never reported as a bound. The sound
    statements are the floor from a *complete* bounded search and, when the
    search found one, a re-validated witness (an upper bound).
    """
    floor = None if cleared_through is None else cleared_through + 1
    if floor is None:
        sound = (
            "The bounded search did not rule out every weight up to its depth, "
            "so no lower bound is available."
        )
    else:
        sound = (
            f"A complete bounded search found no logical error of weight <= "
            f"{cleared_through}, so the distance is at least {floor}."
        )
    witness_data: dict[str, object] = {}
    if search_result is not None and search_result[1] is not None:
        valid, det_xor, obs_xor, sorted_idx = _revalidate_witness(
            flat, search_result[1]
        )
        if valid:
            sound += (
                f" A re-validated logical error of weight {len(sorted_idx)} "
                f"exists, so the distance is at most {len(sorted_idx)}."
            )
            witness_data = {
                "upper_bound": len(sorted_idx),
                "witness": [_format_mech(flat[i]) for i in sorted_idx],
                "witness_indices": sorted_idx,
                "witness_revalidated": True,
                "detector_xor": det_xor,
                "observable_xor": obs_xor,
            }
    return PropertyResult(
        name="distance",
        passed=False,
        severity="error",
        status="inconclusive",
        message=(
            "inconclusive: the DEM contains hypergraph mechanisms (weight > 2), "
            f"so no distance is reported. The graph value ({estimate}) is an "
            "estimate, not a bound: it can be above or below the true "
            f"distance. {sound}"
        ),
        counter_example=(
            f"Graph estimate for L{min_observable}: {estimate} (not a bound on "
            "hypergraph DEMs)."
        ),
        counter_example_data={
            "exact": False,
            "per_observable": obs_dists,
            "distance_estimate": estimate,
            "distance_kind": "estimate",
            "observable": min_observable,
            "lower_bound": floor,
            "search": search_budget,
            **witness_data,
            **dup_info,
        },
    )


def _check_distance_graph(
    model: ErrorModel,
    expected_distance: int | None,
    *,
    max_search_weight: int | None,
    max_nodes: int,
) -> PropertyResult:
    """``method="graph"``: doubled-graph bound, bounded search, then the contract."""
    if not model.observables:
        return PropertyResult(
            name="distance",
            passed=False,
            severity="warning",
            status="skipped",
            message="Skipped: no logical observables declared.",
            counter_example="skipped: no logical observables declared",
            counter_example_data={"reason": "no_observables"},
        )

    # (a) Graph bound: doubled-graph shortest paths, exact on graphlike DEMs.
    flat = model.flattened()
    dup_info = _duplicate_signature_info(flat)
    obs_dists = _observable_distances(model, flat=flat)
    closest = _closest_observable(obs_dists)
    if closest is None:
        return _distance_unreachable_result(
            model,
            flat,
            expected_distance,
            max_search_weight=max_search_weight,
            max_nodes=max_nodes,
            obs_dists=obs_dists,
            dup_info=dup_info,
        )
    min_distance, min_observable = closest
    exact = _is_graphlike(flat)

    # (b) Bounded refutation search; a complete empty search tightens the bound.
    search_result: _SearchResult | None = None
    search_budget = _unsearched_budget("not_run", max_search_weight, len(flat))
    depth = _distance_search_depth(max_search_weight, expected_distance)
    # Weight up to which a *complete* bounded search found no logical error.
    # Unlike the star-expansion value on a hypergraph DEM, this is a sound
    # floor: no logical error of weight <= cleared_through exists.
    cleared_through: int | None = None
    # On a graphlike DEM the graph value is exact and its shortest path is the
    # witness, so the search adds nothing and only spends the time budget; it
    # runs there only as a fallback when that witness cannot be rebuilt (in
    # _distance_below_target_result). On a hypergraph DEM the graph value is
    # an estimate that can exceed the true distance, so it must
    # not skip a search that could find a witness.
    if depth is not None and not exact:
        search_result = _bounded_refutation_search(
            model, depth, flat=flat, max_nodes=max_nodes
        )
        search_budget = dict(search_result[3])
        found_weight, _found_indices, complete, _budget = search_result
        if found_weight is None and complete:
            cleared_through = depth
            if exact:
                min_distance = max(min_distance, depth + 1)

    # (c) Contract branching.
    if min_distance == 0:
        zero_idx = _zero_detector_logical_index(flat, min_observable)
        if zero_idx is not None and expected_distance is None:
            return _distance_witness_failure(
                flat,
                [zero_idx],
                expected_distance=expected_distance,
                obs_dists=obs_dists,
                exact=exact,
                dup_info=dup_info,
                search_budget=search_budget,
                min_observable=min_observable,
                zero_detector=True,
            )
        if zero_idx is not None and expected_distance is not None:
            # The doubled-graph helper uses distance 0 as a report-only
            # sentinel; the concrete witness has mechanism-count weight 1.
            # Refute only when that weight is strictly below the target.
            for obs, distance in obs_dists.items():
                if distance == 0:
                    obs_dists[obs] = 1
            normalized = _closest_observable(obs_dists)
            assert normalized is not None
            min_distance, min_observable = normalized
            if expected_distance > 1:
                return _distance_witness_failure(
                    flat,
                    [zero_idx],
                    expected_distance=expected_distance,
                    obs_dists=obs_dists,
                    exact=True,
                    dup_info=dup_info,
                    search_budget=search_budget,
                    min_observable=min_observable,
                    source_desc=(
                        "A zero-detector logical mechanism is a weight-1 witness; "
                        "no logical witness can have weight 0."
                    ),
                )

    # On a hypergraph DEM the graph value is only an estimate, so a witness
    # found by the bounded search refutes the target whatever the estimate says.
    witness_below_target = (
        expected_distance is not None
        and not exact
        and search_result is not None
        and search_result[0] is not None
        and search_result[1] is not None
        and search_result[0] < expected_distance
    )
    if expected_distance is not None and (
        min_distance < expected_distance or witness_below_target
    ):
        return _distance_below_target_result(
            model,
            flat,
            expected_distance,
            min_distance=min_distance,
            min_observable=min_observable,
            exact=exact,
            obs_dists=obs_dists,
            dup_info=dup_info,
            search_result=search_result,
            search_budget=search_budget,
            fallback_depth=depth,
            max_nodes=max_nodes,
        )

    if expected_distance is not None:
        return _distance_withheld_pass_result(
            expected_distance,
            min_distance=min_distance,
            min_observable=min_observable,
            exact=exact,
            obs_dists=obs_dists,
            dup_info=dup_info,
            search_budget=search_budget,
        )

    if not exact:
        return _distance_estimate_only_result(
            estimate=min_distance,
            min_observable=min_observable,
            cleared_through=cleared_through,
            flat=flat,
            search_result=search_result,
            obs_dists=obs_dists,
            dup_info=dup_info,
            search_budget=search_budget,
        )

    return PropertyResult(
        name="distance",
        passed=True,
        # The failing verdict of report-only mode (distance 0) is error; the
        # pass carries the same severity so SARIF rules do not drift.
        severity="error",
        # The report-only pass names what it measured,
        # the graphlike distance of this DEM, not a certified code distance.
        message=(
            f"The graphlike distance of this DEM is {min_distance} (exact: every "
            "mechanism has weight <= 2). Report only: no expected_distance is "
            "declared, and this is not a certified code distance."
        ),
        counter_example_data={
            "per_observable": obs_dists,
            "search": search_budget,
            **dup_info,
        },
    )


def check_distance(
    model: ErrorModel,
    expected_distance: int | None = None,
    *,
    max_search_weight: int = 4,
    method: str = "graph",
    limit: int = 4,
    max_combinations: int = _MAX_COMBINATIONS,
    max_radius: int | None = None,
    max_nodes: int = _MAX_COMBINATIONS,
    report_ambiguity: bool = False,
    time_budget_s: float | None = None,
) -> PropertyResult:
    """Refutation-only DEM distance gate and report-only distance diagnostic.

    When ``expected_distance`` is supplied, this check acts as a **refutation-only**
    gate: it returns ``error`` (``status="verdict"``) only when a concrete logical-fault
    witness of weight strictly below ``expected_distance`` is found and independently
    re-validated in GF(2) against ``model.flattened()``. Every non-witness outcome —
    budget-exhausted or empty bounded search, hypergraph estimates without a
    witness, and values at or above ``expected_distance`` — returns ``status="inconclusive"``
    with the search budget recorded. **This check never certifies a pass.** Certifying
    a distance is not a goal of emlint; other tools do it better. (28.6% measured
    false-inconclusive rate on a non-representative pilot of 35 DEMs.)
    A zero-detector logical mechanism has mechanism-count weight 1 for target
    comparisons; the report-only distance-0 sentinel is retained.

    Search modes:
    - ``method="graph"`` (default): doubled-graph BFS distance (exact on
      graphlike DEMs; only an estimate on hypergraph DEMs, where it can exceed
      the true distance) plus bounded refutation search with a Proxima-inspired
      (arXiv:2611.19715 §3.2) connected-neighborhood fallback when meet-in-the-middle
      exceeds its combination budget on large hypergraph DEMs.
    - ``method="combinatorial"``: bounded global subset search through ``limit``.
    - ``method="neighborhood"``: direct solver-free connected-neighborhood search
      over detector-sharing neighborhoods around observable-flipping seeds, with
      optional ``max_radius`` and ``max_nodes`` caps.

    When ``expected_distance`` is ``None`` (report-only mode), reports the exact
    graphlike distance (``error`` only on distance 0), or runs bounded
    combinatorial / connected-neighborhood discovery. On a hypergraph DEM the
    graph path returns ``inconclusive`` with the star-expansion estimate disclosed
    as an estimate, plus the floor from a completed bounded search when one ran.

    Duplicate/fused-signature contract: mechanism-index witness weights count
    instructions in ``model.flattened()``; duplicate ``(detectors, observables)``
    signatures are disclosed in ``counter_example_data`` without silently collapsing
    multiplicity (``duplicates`` governs signature fusion). Profile stamping is carried
    by ``Report.profile``.

    **Time budget**: the searches stop when
    ``time_budget_s`` runs out and the result is ``inconclusive`` (never a
    pass) with the elapsed time recorded. ``None`` (the default) chooses a
    size-dependent budget from the expanded mechanism count (counted without
    expanding ``REPEAT`` blocks), ``_distance_time_budget``:
    ``_DISTANCE_BUDGET_BASE_S`` plus ``_DISTANCE_BUDGET_PER_MECHANISM_S`` per
    mechanism, at most ``_DISTANCE_BUDGET_MAX_S``. ``math.inf`` disables it.

    **Recall limit (gate record).** Measured: on 23 qLDPC circuits with
    published sub-target witnesses it found 4 of 5 witnesses of weight <= 4
    and 0 of 18 of weight 5 to 15 (inconclusive, never a false pass). A clean
    DEM is never a pass on a declared target.

    **Shift-invariance.** Not shift-invariant as a whole (a global property of
    the assembled decoding graph); every search runs on ``model.flattened()``.

    **Probabilities.** Like Stim, the check drops ``p = 0`` mechanisms from
    every graph, search and witness: they never fire. A NaN, infinite,
    negative or above-1 probability makes the result ``inconclusive`` (the
    noise model is undefined); ``probability_bounds`` names the mechanism.

    **Unsupported behavior.** It does not certify, compute or lower-bound a
    distance: a non-witness outcome says only that no witness was found
    within the budget. Circuit input is not accepted: a ``stim.Circuit`` is
    not an ``ErrorModel``. ``experimental.checks.check_distance`` wraps this
    DEM check while retaining its experimental circuit-input mode.

    ``report_ambiguity`` is accepted for signature compatibility with the
    experimental check it was promoted from and has no effect; it must be a
    boolean.

    Property: no independently re-validated logical-fault witness of weight below
    the declared ``expected_distance`` is found within the search budget.
    """
    orig_model = model
    has_repeats = _has_repeat_blocks(orig_model)
    model = _semantic_view(model)
    invalid = _distance_target_argument_error(method, expected_distance)
    if invalid is not None:
        return invalid
    if not isinstance(report_ambiguity, bool):
        return _distance_skipped(
            "skipped: report_ambiguity must be a boolean "
            f"(got {report_ambiguity!r}).",
            f"invalid report_ambiguity: {report_ambiguity!r}",
            {"report_ambiguity": report_ambiguity},
        )
    if time_budget_s is not None and (
        isinstance(time_budget_s, bool)
        or not isinstance(time_budget_s, (int, float))
        or not time_budget_s > 0
    ):
        return _distance_skipped(
            f"skipped: time_budget_s must be a positive number (got {time_budget_s!r}).",
            f"invalid time_budget_s: {time_budget_s!r}",
            {"time_budget_s": time_budget_s},
        )
    budget = (
        _distance_time_budget(_tree_mechanism_count(model.error_mechanisms))
        if time_budget_s is None
        else float(time_budget_s)
    )
    invalid_probability = next(
        (
            # Shown at its first iteration, with absolute detector IDs.
            t.mechanism.shifted(t.absolute_start)
            for t in _iter_repeat_templates(model)
            if not math.isfinite(t.mechanism.probability)
            or not 0.0 <= t.mechanism.probability <= 1.0
        ),
        None,
    )
    if invalid_probability is not None:
        shown = _format_mech(invalid_probability)
        return PropertyResult(
            name="distance",
            passed=False,
            severity="error",
            status="inconclusive",
            message=(
                f"inconclusive: {shown} has a probability that is not a finite "
                "number in [0, 1], so the noise model is undefined and no "
                "distance verdict is given (see probability_bounds)."
            ),
            counter_example=f"invalid probability: {shown}",
            counter_example_data={
                "expected_distance": expected_distance,
                "invalid_probability_mechanism": shown,
                "certified_pass_excluded": True,
            },
        )
    num_mechanisms = _tree_mechanism_count(model.error_mechanisms)
    expansion_guard = max(
        _MAX_NEIGHBORHOOD_MECHANISMS,
        max_nodes if _is_int_at_least(max_nodes, 1) else 0,
    )
    if num_mechanisms > expansion_guard and method != "neighborhood":
        # Flattening alone would outrun any time budget (and memory); the
        # neighborhood method reports its own guard.
        return _distance_inconclusive_result(
            message=(
                f"inconclusive: model expands to {num_mechanisms} mechanisms, "
                f"exceeding the distance expansion guard of {expansion_guard}; "
                "no search ran."
            ),
            counter_example=(
                f"{num_mechanisms} expanded mechanisms exceed expansion guard "
                f"{expansion_guard}."
            ),
            expected_distance=expected_distance,
            obs_dists={},
            exact=False,
            dup_info={},
            search_budget=_unsearched_budget(
                "not_run", max_search_weight, num_mechanisms
            ),
            extra_data={
                "num_mechanisms": num_mechanisms,
                "expansion_guard": expansion_guard,
                "combinations_searched": 0,
            },
        )
    start = _distance_now()
    token = _DISTANCE_DEADLINE.set(start + budget)
    try:
        orig_flat_indices: list[int] | None = None
        if num_mechanisms <= expansion_guard:
            if has_repeats:
                orig_flat_indices = []
            model = _distance_search_model(model, _index_out=orig_flat_indices)
        result = _check_distance_dispatch(
            model,
            expected_distance,
            max_search_weight=max_search_weight,
            method=method,
            limit=limit,
            max_combinations=max_combinations,
            max_radius=max_radius,
            max_nodes=max_nodes,
        )
        if (
            has_repeats
            and not result.passed
            and result.counter_example_data is not None
            and "witness_indices" in result.counter_example_data
        ):
            repeat_index = build_repeat_index(orig_model)
            indices = result.counter_example_data["witness_indices"]
            locs = [
                repeat_index.locate(
                    orig_flat_indices[i] if orig_flat_indices is not None else i
                )
                for i in indices
            ]
            loc_dicts = [loc.to_dict() for loc in locs]
            result.counter_example_data["witness_repeat_locations"] = loc_dicts
            result.counter_example_data["repeat_locations"] = loc_dicts
            loc_summary = ", ".join(loc.format() for loc in locs)
            if result.counter_example:
                result.counter_example = (
                    f"{result.counter_example} [locations: {loc_summary}]"
                )
        return result
    except _DistanceTimeBudget:
        elapsed = _distance_now() - start
        return PropertyResult(
            name="distance",
            passed=False,
            severity="error",
            status="inconclusive",
            message=(
                f"inconclusive: the distance search stopped at its time budget "
                f"({budget:.3g} s, after {elapsed:.3g} s) "
                + (
                    "without a witness below the target; not a pass."
                    if expected_distance is not None
                    else "before it finished; no distance is reported."
                )
            ),
            counter_example="time budget exhausted before a witness was found",
            counter_example_data={
                "expected_distance": expected_distance,
                "time_budget_s": budget,
                "elapsed_s": elapsed,
                "time_budget_exhausted": True,
                "certified_pass_excluded": True,
            },
        )
    finally:
        _DISTANCE_DEADLINE.reset(token)


# Size-dependent time budget of ``distance`` (by model size only): 2 s plus
# 0.5 ms per flattened mechanism, at most 10 s. Chosen against the measured
# clean worst cases (16 to 60 s without a budget) and the measured 0.0 to 1.6 s
# of the search up to about 10,000 mechanisms.
_DISTANCE_BUDGET_BASE_S = 2.0
_DISTANCE_BUDGET_PER_MECHANISM_S = 0.0005
_DISTANCE_BUDGET_MAX_S = 10.0


def _distance_search_model(
    model: ErrorModel, *, _index_out: list[int] | None = None
) -> ErrorModel:
    """The flattened model every distance graph, search and witness reads.

    ``p = 0`` mechanisms are dropped (they never fire; Stim drops them too),
    and the flattening polls the distance deadline, so a large ``REPEAT``
    expansion stops at the time budget. Declared detectors, observables,
    coordinates and declared detector IDs are kept. When *_index_out* is given,
    each kept mechanism's original flat index in *model* is appended to it.
    """
    flat: list[ErrorMechanism | RepeatBlock] = []
    for count, mech in enumerate(model.iter_flattened()):
        if not count & 4095:
            _distance_time_check()
        if mech.probability != 0.0:
            flat.append(mech)
            if _index_out is not None:
                _index_out.append(count)
    return ErrorModel(
        detectors=set(model.detectors),
        observables=set(model.observables),
        error_mechanisms=flat,
        detector_coords=dict(model.detector_coords),
        expected_observables=getattr(model, "expected_observables", None),
        expected_detector_ids=getattr(model, "expected_detector_ids", None),
    )


def _distance_time_budget(num_mechanisms: int) -> float:
    """Size-dependent default time budget of ``distance`` in seconds."""
    return min(
        _DISTANCE_BUDGET_MAX_S,
        _DISTANCE_BUDGET_BASE_S + _DISTANCE_BUDGET_PER_MECHANISM_S * num_mechanisms,
    )


def _check_distance_dispatch(
    model: ErrorModel,
    expected_distance: int | None,
    *,
    max_search_weight: int,
    method: str,
    limit: int,
    max_combinations: int,
    max_radius: int | None,
    max_nodes: int,
) -> PropertyResult:
    """Run one ``check_distance`` method under the deadline set by the caller."""
    if method == "neighborhood":
        return _check_distance_neighborhood(
            model,
            expected_distance,
            limit=limit,
            max_radius=max_radius,
            max_nodes=max_nodes,
        )

    invalid = _distance_budget_argument_error(max_search_weight, max_nodes)
    if invalid is not None:
        return invalid

    if method == "combinatorial":
        return _check_distance_combinatorial(
            model,
            expected_distance,
            limit=limit,
            max_search_weight=max_search_weight,
            max_combinations=max_combinations,
        )

    return _check_distance_graph(
        model,
        expected_distance,
        max_search_weight=max_search_weight,
        max_nodes=max_nodes,
    )


@dataclass(frozen=True)
class Witness:
    mechanisms: tuple[int, ...]
    observable: frozenset[int]
    weight: int


def _flat(model: ErrorModel) -> list[ErrorMechanism]:
    return list(model.flattened())


def _xor(mechs: list[ErrorMechanism]) -> tuple[frozenset[int], frozenset[int]]:
    d: set[int] = set()
    o: set[int] = set()
    for m in mechs:
        d ^= set(m.detectors)
        o ^= set(m.observables)
    return frozenset(d), frozenset(o)


def _combination_count(num_mechanisms: int, limit: int) -> int:
    """Count the subsets examined by a bounded search without exceeding n."""
    return sum(
        math.comb(num_mechanisms, weight)
        for weight in range(1, min(num_mechanisms, limit) + 1)
    )


def _tree_mechanism_count(
    items: (
        tuple[ErrorMechanism | RepeatBlock, ...] | list[ErrorMechanism | RepeatBlock]
    ),
) -> int:
    """Count expanded mechanisms from repeat structure without materializing it."""
    total = 0
    for item in items:
        if isinstance(item, ErrorMechanism):
            total += 1
        else:
            total += item.count * _tree_mechanism_count(item.body)
    return total


def _search_witnesses(
    mechs: list[ErrorMechanism], limit: int
) -> dict[int, list[Witness]]:
    n = len(mechs)
    out: dict[int, list[Witness]] = {}
    tick = 0
    for w in range(1, min(limit, n) + 1):
        found: list[Witness] = []
        for combo in itertools.combinations(range(n), w):
            tick += 1
            if not tick & 1023:
                _distance_time_check()
            ds, ls = _xor([mechs[i] for i in combo])
            if not ds and ls:
                found.append(Witness(mechanisms=combo, observable=ls, weight=w))
        if found:
            out[w] = found
    return out


def _prepare_bounded_search(
    model: ErrorModel, name: str, limit: int, max_combinations: int
) -> tuple[list[ErrorMechanism] | None, PropertyResult | None]:
    """Flatten and enforce the work budget before enumerating combinations."""
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        return None, PropertyResult(
            name=name,
            passed=False,
            severity="warning",
            status="skipped",
            message=f"skipped: search limit must be a positive integer (got {limit!r}).",
            counter_example=f"invalid search limit: {limit!r}",
            counter_example_data={"search_limit": limit},
        )
    if (
        isinstance(max_combinations, bool)
        or not isinstance(max_combinations, int)
        or max_combinations < 1
    ):
        return None, PropertyResult(
            name=name,
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                "skipped: max_combinations must be a positive integer "
                f"(got {max_combinations!r})."
            ),
            counter_example=f"invalid max_combinations: {max_combinations!r}",
            counter_example_data={"max_combinations": max_combinations},
        )

    model._validate_tree()
    num_mechanisms = _tree_mechanism_count(model.error_mechanisms)
    estimated = _combination_count(num_mechanisms, limit)
    if estimated > max_combinations:
        return None, PropertyResult(
            name=name,
            passed=False,
            severity="warning",
            status="inconclusive",
            message=(
                f"inconclusive: bounded search requires {estimated} combinations, "
                f"over the configured budget of {max_combinations}."
            ),
            counter_example=(
                f"{num_mechanisms} mechanisms through weight {limit} require "
                f"{estimated} combinations; budget is {max_combinations}."
            ),
            counter_example_data={
                "num_mechanisms": num_mechanisms,
                "search_limit": limit,
                "max_combinations": max_combinations,
                "estimated_combinations": estimated,
                "combinations_searched": 0,
                "exhausted": False,
            },
        )
    mechs = _flat(model)
    return mechs, None
