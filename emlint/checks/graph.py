"""Graph checks: what does the decoding graph look like as a whole?

A graph check builds the decoding graph (detectors as nodes, mechanisms as
edges or hyperedges, plus a boundary) over the whole flattened model, and
reasons about paths and components in it. These are global checks:

- ``connectivity``: the decoding graph is one connected component.
- ``boundary_symmetry``: the graph-like distances of the observables are
  balanced. Opt-in.

The shortest-path helpers and the distance time budget here are shared with
:mod:`emlint.checks.distance`, which imports them (never the reverse).
"""

from __future__ import annotations

import contextvars
import heapq
import itertools
import math
import time
from collections.abc import Container, Iterable

from emlint.model import ErrorMechanism, ErrorModel
from emlint.report import PropertyResult
from emlint.checks._common import (
    _MAX_SHOWN,
    _declared_detector_ids,
    _det_label,
    _has_error_mechanisms,
)
from emlint.checks._repeat import (
    _semantic_view,
    _has_live_mechanisms,
    _is_live,
    _repeat_local_mechanisms,
    _repeat_local_weighted,
)
from emlint.checks.decoder import _format_mech_components


def _add_edge(graph, left, right) -> None:
    """Add an undirected unweighted edge to an adjacency-set graph."""
    graph.setdefault(left, set()).add(right)
    graph.setdefault(right, set()).add(left)


def _boundary_targets(
    mech: ErrorMechanism, boundary_nodes: dict[int, str]
) -> list[str]:
    """Return the boundary node(s) a weight-1 mechanism attaches to."""
    if mech.observables and boundary_nodes:
        known_obs = [obs for obs in mech.observables if obs in boundary_nodes]
        if known_obs:
            return [boundary_nodes[obs] for obs in known_obs]
        return ["boundary_noobs"]
    if boundary_nodes:
        return ["boundary_noobs"]
    return ["boundary"]


def _connectivity_component_count(
    mechanisms: Iterable[ErrorMechanism],
    boundary_nodes: dict[int, str],
    declared_detectors: set[int],
) -> int:
    """Count components of ``check_connectivity``'s graph by union-find.

    Uses the same nodes and the same connectivity relation as the adjacency
    graph in :func:`check_connectivity` (a weight-1 mechanism joins its
    detector to its boundary node(s); a heavier mechanism joins all of its
    detectors, for which a star is equivalent to the clique), plus one
    component per declared detector no mechanism touches. Mechanisms with a
    signature already seen add no new edges and are skipped.
    """
    parent: dict[object, object] = {}

    def find(node: object) -> object:
        root = parent.setdefault(node, node)
        while True:
            up = parent[root]
            if up == root:
                break
            root = up
        while node != root:  # path compression
            parent[node], node = root, parent[node]
        return root

    seen: set[tuple[frozenset[int], frozenset[int]]] = set()
    for mech in mechanisms:
        dets = mech.detectors
        if not dets:
            continue
        key = (dets, mech.observables)
        if key in seen:
            continue
        seen.add(key)
        if len(dets) == 1:
            (anchor,) = dets
            others: Iterable[object] = _boundary_targets(mech, boundary_nodes)
        else:
            anchor, *others = dets
        root = find(anchor)
        for other in others:
            other_root = find(other)
            if other_root != root:
                parent[other_root] = root
    roots = {find(node) for node in list(parent)}
    isolated = sum(1 for d in declared_detectors if d not in parent)
    return len(roots) + isolated


def _connected_components(graph) -> list[set]:
    """Return connected components using iterative depth-first search."""
    components = []
    unseen = set(graph)
    while unseen:
        start = unseen.pop()
        component = {start}
        stack = [start]
        while stack:
            node = stack.pop()
            for neighbour in graph[node]:
                if neighbour in unseen:
                    unseen.remove(neighbour)
                    component.add(neighbour)
                    stack.append(neighbour)
        components.append(component)
    return components


def _shortest_weighted_path(graph, start, goal) -> tuple[float, list] | None:
    """Return (length, node_path) of the shortest weighted path, or None.

    Dijkstra with predecessor tracking. The returned path is the node sequence
    from ``start`` to ``goal``; callers map consecutive node pairs back to the
    mechanisms that produced the edges.
    """
    distances = {start: 0.0}
    previous: dict = {}
    sequence = itertools.count()
    queue = [(0.0, next(sequence), start)]
    pops = 0
    while queue:
        distance, _, node = heapq.heappop(queue)
        pops += 1
        if not pops & 1023:
            # No-op outside a distance run (no deadline set).
            _distance_time_check()
        if distance != distances.get(node):
            continue
        if node == goal:
            path = [goal]
            while path[-1] != start:
                path.append(previous[path[-1]])
            path.reverse()
            return distance, path
        for neighbour, weight in graph.get(node, {}).items():
            candidate = distance + weight
            if candidate < distances.get(neighbour, float("inf")):
                distances[neighbour] = candidate
                previous[neighbour] = node
                heapq.heappush(queue, (candidate, next(sequence), neighbour))
    return None


def _add_weighted_edge(graph, left, right, weight: float) -> None:
    """Add an undirected weighted edge, matching NetworkX Graph semantics."""
    graph.setdefault(left, {})[right] = weight
    graph.setdefault(right, {})[left] = weight


def _bounded_path_length(graph, start, goal, bound: float) -> float | None:
    """Return the shortest ``start``-to-``goal`` length if it is at most ``bound``."""
    distances = {start: 0.0}
    sequence = itertools.count()
    queue = [(0.0, next(sequence), start)]
    pops = 0
    while queue:
        distance, _, node = heapq.heappop(queue)
        pops += 1
        if not pops & 1023:
            _distance_time_check()
        if distance > bound:
            return None
        if distance != distances.get(node):
            continue
        if node == goal:
            return distance
        for neighbour, weight in graph.get(node, {}).items():
            candidate = distance + weight
            if candidate <= bound and candidate < distances.get(neighbour, math.inf):
                distances[neighbour] = candidate
                heapq.heappush(queue, (candidate, next(sequence), neighbour))
    return None


def _cycle_detectors(graph, detectors, boundary: Container) -> list:
    """Detectors whose two parity copies are joined without the boundary.

    A ``(d, 0)``-to-``(d, 1)`` path through a boundary node contains, after
    the parity flip that maps the graph onto itself, a boundary-to-boundary
    path no longer than it, so it is never shorter than the boundary logical
    the caller already has. Only detectors whose copies share a component of
    the graph without the boundary nodes can close a shorter, boundary-free
    cycle; the others are skipped (one linear component pass instead of a
    search per detector).
    """
    component: dict = {}
    label = 0
    for start in graph:
        if start in component or start in boundary:
            continue
        label += 1
        component[start] = label
        stack = [start]
        while stack:
            node = stack.pop()
            if not label & 1023:
                _distance_time_check()
            for neighbour in graph.get(node, {}):
                if neighbour not in component and neighbour not in boundary:
                    component[neighbour] = label
                    stack.append(neighbour)
    return [
        d
        for d in detectors
        if (d, 0) in component and component[(d, 0)] == component.get((d, 1))
    ]


def _shortest_odd_cycle(
    graph, detectors, limit: float | None, boundary: Container = ()
) -> float | None:
    """Return the shortest boundary-free logical cycle length, if below ``limit``.

    A cycle is the shortest ``(d, 0)``-to-``(d, 1)`` path over detectors ``d``.
    Searches run in rounds with a doubling cutoff, so short logicals cost only a
    small ball around each detector; the first round that finds a cycle holds the
    exact minimum because every shorter cycle was already excluded. With
    ``boundary`` nodes given, detectors that can only close a cycle through the
    boundary are skipped (``_cycle_detectors``).
    """
    if boundary:
        detectors = _cycle_detectors(graph, detectors, boundary)
        if not detectors:
            return None
    cap = float(len(graph))
    if limit is not None:
        cap = min(cap, limit)
    cutoff = 2.0
    while True:
        bound = min(cutoff, cap)
        best: float | None = None
        for d in detectors:
            _distance_time_check()
            length = _bounded_path_length(graph, (d, 0), (d, 1), bound)
            if length is not None and (best is None or length < best):
                best = length
        if best is not None:
            return best
        if bound >= cap:
            return None
        cutoff *= 2


def _observable_distances(
    model: ErrorModel, flat: list[ErrorMechanism] | None = None
) -> dict[int, int | None]:
    r"""Return {obs: distance_lower_bound} for every declared observable.

    Algorithm — doubled-graph BFS (parity trick):
        For observable L, the code distance is the minimum weight set of errors
        whose syndromes cancel (form a logical operator). This equals the
        shortest path in a "doubled" Tanner graph where each detector node d
        is split into two copies (d, 0) and (d, 1) representing the two parities
        of that syndrome node w.r.t. L. An error mechanism that flips L connects
        opposite-parity copies of its detector nodes; one that does not flips L
        connects same-parity copies. The boundary injects (boundary, 0)→(boundary, 1).
        A path from (boundary, 0) to (boundary, 1) of length k corresponds to a
        weight-k logical operator, so BFS gives the distance.

    Exact for graphable DEMs (weight ≤ 2). For hyperedges (weight > 2), uses
    star expansion (an auxiliary hub node added per mechanism), giving an
    *estimate* rounded to the nearest integer fault count. The estimate is NOT
    a lower bound: it can exceed the true distance, so callers must not treat
    it as one.

    Returns 0 for observables with a completeness violation (0-detector mechanism
    that flips the observable). Returns None if the observable is unreachable
    in the doubled graph (observable_coverage will catch this separately).
    """
    _BOUNDARY = "__boundary__"

    # Collect unique (detectors, observables) signatures once (avoiding k+1
    # redundant flatten passes on multi-observable DEMs and collapsing zero-
    # stride repeats). Unweighted shortest paths depend only on distinct
    # (detectors, observables) pairs; isolated detectors have degree 0 and
    # cannot lie on any boundary-to-boundary path.
    mechanisms = (
        list(flat) if flat is not None else list(_repeat_local_mechanisms(model))
    )
    zero_det_obs: set[int] = set()
    neutral_sigs: list[tuple[int, tuple[int, ...]]] = []
    obs_sigs: list[tuple[int, tuple[int, ...], frozenset[int]]] = []
    seen_sigs: set[tuple[frozenset[int], frozenset[int]]] = set()
    flipped_obs: set[int] = set()
    sig_idx = 0
    for mech in mechanisms:
        if len(mech.detectors) == 0:
            if mech.observables:
                zero_det_obs.update(mech.observables)
            continue
        sig = (mech.detectors, mech.observables)
        if sig not in seen_sigs:
            seen_sigs.add(sig)
            sorted_dets = tuple(sorted(mech.detectors))
            if mech.observables:
                obs_sigs.append((sig_idx, sorted_dets, mech.observables))
                flipped_obs.update(mech.observables)
            else:
                neutral_sigs.append((sig_idx, sorted_dets))
            sig_idx += 1

    def _insert_sig(
        graph: dict[object, dict[object, float]],
        idx: int,
        dets: tuple[int, ...],
        flips: bool,
    ) -> None:
        if len(dets) == 1:
            a = dets[0]
            p0, p1 = (0, 1) if flips else (0, 0)
            _add_weighted_edge(graph, (a, p0), (_BOUNDARY, p1), 1.0)
            p0, p1 = (1, 0) if flips else (1, 1)
            _add_weighted_edge(graph, (a, p0), (_BOUNDARY, p1), 1.0)
        elif len(dets) == 2:
            a, b = dets[0], dets[1]
            p_b0 = 1 if flips else 0
            _add_weighted_edge(graph, (a, 0), (b, p_b0), 1.0)
            _add_weighted_edge(graph, (a, 1), (b, 1 - p_b0), 1.0)
        else:
            # Hyperedge: star expansion through a virtual hub (negative int
            # avoids string formatting and cannot collide with detector IDs >= 0).
            hub = -1 - idx
            center0 = (hub, 0)
            center1 = (hub, 1)
            graph.setdefault(center0, {})
            graph.setdefault(center1, {})
            for d in dets:
                _add_weighted_edge(graph, (d, 0), center0, 0.5)
                _add_weighted_edge(graph, (d, 1), center1, 0.5)
            if flips:
                _add_weighted_edge(graph, (_BOUNDARY, 0), center1, 0.5)
                _add_weighted_edge(graph, (_BOUNDARY, 1), center0, 0.5)
            else:
                _add_weighted_edge(graph, (_BOUNDARY, 0), center0, 0.5)
                _add_weighted_edge(graph, (_BOUNDARY, 1), center1, 0.5)

    # Prebuild the observable-neutral subgraph once; mechanisms that flip no
    # observables contribute identical parity-preserving edges for every obs.
    neutral_g: dict[object, dict[object, float]] = {
        (_BOUNDARY, 0): {},
        (_BOUNDARY, 1): {},
    }
    for idx, dets in neutral_sigs:
        _insert_sig(neutral_g, idx, dets, False)

    # Every detector a mechanism references can carry a boundary-free cycle,
    # declared or not (an undeclared one must not hide a shorter logical).
    cycle_detectors = sorted(_declared_detector_ids(model, mechanisms))
    distances: dict[int, int | None] = {}
    for obs in sorted(model.observables):
        _distance_time_check()
        if obs in zero_det_obs:
            distances[obs] = 0
            continue
        if obs not in flipped_obs:
            # No parity-flipping edge exists for obs, so (_BOUNDARY, 0) and
            # (_BOUNDARY, 1) are provably disconnected.
            distances[obs] = None
            continue

        g = {node: dict(nbrs) for node, nbrs in neutral_g.items()}
        for idx, dets, obs_set in obs_sigs:
            _insert_sig(g, idx, dets, obs in obs_set)

        best = _shortest_weighted_path(g, (_BOUNDARY, 0), (_BOUNDARY, 1))
        length = best[0] if best is not None else None
        if length is None or length > 2:
            cycle = _shortest_odd_cycle(
                g,
                cycle_detectors,
                length,
                boundary={(_BOUNDARY, 0), (_BOUNDARY, 1)},
            )
            if cycle is not None and (length is None or cycle < length):
                length = cycle

        distances[obs] = round(length) if length is not None else None

    return distances


def check_boundary_symmetry(
    model: ErrorModel, max_imbalance: int = 0
) -> PropertyResult:
    """Check that per-observable distances are balanced (Boundary Symmetry).

    Metric moved: effective distance d_eff, overhead, logical error rate p_L

        In CSS codes, X- and Z-type distances can differ. A large spread (max − min > delta)
        indicates the code wastes resources protecting one error type while being exposed to
        another. For symmetric constructions (toric, bicycle), all per-observable distances
        should be equal.

        max_imbalance: maximum allowed difference between the largest and smallest
        per-observable distance. Default 0 requires exact equality.

        Distance basis: the distances compared are exact *graphlike* distances
        (the decoder-facing view used by ``duplicates`` and ``correctability``).
        A mechanism with at most two detectors is one graph edge; a mechanism
        with ``^`` decomposition hints contributes each component as its own edge,
        which is the graph a matching decoder builds. On such DEMs the distances
        equal Stim's ``shortest_graphlike_error`` length. A mechanism with more
        than two detectors and no graphlike decomposition cannot be placed on the
        graph; the star-expansion estimate ``_observable_distances`` would use for
        it is not a bound on the distance and collapses toward 2 on circuit-level
        DEMs, so comparing those estimates could report a real imbalance as
        balanced. Such DEMs are ``inconclusive`` rather than passed.

        Requires ≥ 2 logical observables; ``skipped`` otherwise.

        **Shift-invariance.** Not shift-invariant: per-observable distances are shortest
        paths over the whole decoding graph, which shifted repeat copies extend.
        Distances are computed from ``_repeat_local_mechanisms`` (or the flattened tuple
        the dispatcher passes in): a zero-stride repeat adds no new edges after its
        first iteration and is evaluated once, and any nonzero stride uses the exact
        flattened traversal.

        Property: max(per-observable distance) - min(per-observable distance) <= max_imbalance.

        Unsupported behavior / scope: meaningful on complete graphlike or
        ``^``-decomposed DEMs (raw or transform-produced) with ≥ 2 observables.
        Not meaningful on intermediate construction states or sub-circuit slices
        before all boundary connections are present.
    """
    if len(model.observables) < 2:
        return PropertyResult(
            name="boundary_symmetry",
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                "skipped: fewer than 2 logical observables "
                "(boundary symmetry requires ≥ 2)."
            ),
            counter_example=(
                f"skipped: {len(model.observables)} logical observable(s) declared"
            ),
            counter_example_data={"num_observables": len(model.observables)},
        )

    graph_mechs, non_graphlike, non_graphlike_count, dropped_detector_free = (
        _graphlike_decoder_mechanisms(model)
    )
    # Disclosed on every verdict: these components are not edges.
    dropped_note = (
        f" {dropped_detector_free} detector-free observable component(s) of "
        "decomposed mechanisms are not graph edges, as for Stim's and "
        "PyMatching's graphlike readers."
        if dropped_detector_free
        else ""
    )
    if non_graphlike:
        shown = [_format_mech_components(m) for m in non_graphlike[:_MAX_SHOWN]]
        more = len(non_graphlike) - len(shown)
        return PropertyResult(
            name="boundary_symmetry",
            passed=False,
            severity="warning",
            status="inconclusive",
            message=(
                f"inconclusive: {non_graphlike_count} mechanism(s) touch more than "
                "two detectors without a graphlike ^ decomposition, so exact "
                "per-observable distances cannot be computed and balance cannot be "
                "certified. Decompose the DEM (e.g. Stim's decompose_errors=True)."
            ),
            counter_example="; ".join(shown)
            + (f" (and {more} more)" if more > 0 else ""),
            counter_example_data={
                "reason": "non_graphlike_mechanisms",
                "non_graphlike_count": non_graphlike_count,
                "non_graphlike": shown,
            },
        )

    obs_dists = _observable_distances(model, flat=graph_mechs)
    reachable = {obs: d for obs, d in obs_dists.items() if d is not None}
    unknown = sorted(obs for obs, d in obs_dists.items() if d is None)

    if unknown:
        shown = ", ".join(f"L{obs}" for obs in unknown)
        return PropertyResult(
            name="boundary_symmetry",
            passed=False,
            severity="warning",
            status="inconclusive",
            message=(
                f"inconclusive: per-observable distance could not be determined "
                f"for {shown}; boundary symmetry cannot be certified."
            ),
            counter_example=(f"Unknown per-observable distance for {shown}."),
            counter_example_data={
                "distances": {obs: d for obs, d in sorted(obs_dists.items())},
                "unknown": unknown,
            },
        )

    if not reachable:
        return PropertyResult(
            name="boundary_symmetry",
            passed=False,
            severity="warning",
            status="inconclusive",
            message="inconclusive: could not determine per-observable distances.",
            counter_example="No per-observable distance could be determined.",
            counter_example_data={
                "distances": {obs: d for obs, d in sorted(obs_dists.items())}
            },
        )

    max_d = max(reachable.values())
    min_d = min(reachable.values())
    imbalance = max_d - min_d
    dist_str = ", ".join(f"L{obs}={d}" for obs, d in sorted(reachable.items()))

    if imbalance > max_imbalance:
        worst_low = min(obs for obs, d in reachable.items() if d == min_d)
        worst_high = max(obs for obs, d in reachable.items() if d == max_d)
        return PropertyResult(
            name="boundary_symmetry",
            passed=False,
            severity="warning",
            message=(
                f"Observable distances are imbalanced ({dist_str}). "
                f"Resources are wasted protecting the long direction while the short "
                f"direction is exposed. Spread {imbalance} exceeds threshold "
                f"{max_imbalance}.{dropped_note}"
            ),
            counter_example=(
                f"L{worst_high} distance {max_d} vs L{worst_low} distance {min_d}."
            ),
            hint=(
                "Hypothesis: the code patch is shorter, or a boundary stabilizer "
                f"is missing, on the side of L{worst_low}; if equal protection is "
                "intended, check the patch dimensions and boundary there (the "
                "`distance` check with a declared target names its shortest "
                "logical error); otherwise "
                "declare the expected imbalance with max_imbalance."
            ),
            counter_example_data={
                "cause": "imbalanced_observable_distances",
                "distances": {obs: d for obs, d in sorted(reachable.items())},
                "imbalance": imbalance,
                "max_imbalance": max_imbalance,
                "dropped_detector_free_components": dropped_detector_free,
            },
        )

    return PropertyResult(
        name="boundary_symmetry",
        passed=True,
        severity="warning",
        message=(
            f"Observable distances are balanced: {dist_str} "
            f"(exact graphlike distances).{dropped_note}"
        ),
    )


def _graphlike_decoder_mechanisms(
    model: ErrorModel,
) -> tuple[list[ErrorMechanism], list[ErrorMechanism], int, int]:
    """Split the DEM into decoder-facing graph edges and non-graphlike mechanisms.

    Returns ``(edges, non_graphlike, non_graphlike_instances,
    dropped_detector_free)``; the counts are of flattened instances (a
    collapsed zero-stride mechanism stands for one per iteration). A mechanism
    with ``^`` decomposition hints contributes each component as an edge;
    otherwise a mechanism with at most two detectors is itself an edge. A
    mechanism (or component) with more than two detectors goes to
    ``non_graphlike``. Repeats are expanded exactly by
    ``_repeat_local_mechanisms``.

    A detector-free component (``D0 D1 ^ L2``) of a mechanism that also has a
    component with detectors is no edge: Stim's ``shortest_graphlike_error``
    and PyMatching's ``from_detector_error_model`` both ignore it, so a
    graphlike decoder never sees it. Counting it as an edge would read its
    observables as flipped by zero detected faults (distance 0). Such
    components are counted in ``dropped_detector_free``.
    A mechanism whose components are all detector-free keeps them: the whole
    fault flips its observables undetected, a real distance-0 logical.
    """
    edges: list[ErrorMechanism] = []
    non_graphlike: list[ErrorMechanism] = []
    instances = 0
    dropped = 0
    for mech, weight in _repeat_local_weighted(model):
        if not _is_live(mech):
            continue  # a rate-0 line is no edge (an infinite matching weight)
        if mech.decomposition_hints:
            components = [
                ErrorMechanism(mech.probability, cdets, cobs)
                for cdets, cobs in mech.decomposition_hints
            ]
            if any(len(comp.detectors) > 2 for comp in components):
                non_graphlike.append(mech)
                instances += weight
                continue
            detected = [comp for comp in components if comp.detectors]
            if detected:
                dropped += weight * sum(
                    1 for comp in components if not comp.detectors and comp.observables
                )
                components = detected
            edges.extend(components)
        elif len(mech.detectors) > 2:
            non_graphlike.append(mech)
            instances += weight
        else:
            edges.append(mech)
    return edges, non_graphlike, instances, dropped


def check_connectivity(
    model: ErrorModel, single_decoding_graph: bool | None = None
) -> PropertyResult:
    """Verify the decoding graph forms a single connected component.

    Metric moved: effective distance d_eff (-> 1), logical error rate p_L

        Each logical observable gets its own boundary node (boundary_L0, boundary_L1, …)
        so that weight-1 mechanisms from spatially separate regions are not falsely merged
        through a single shared boundary node.  If the model declares no observables, a
        single generic boundary node is used.

        Global check: connectivity is a global topological property of the
        assembled decoding graph.  It cannot be reduced to a per-mechanism predicate.
        No local predicate certifies distance preservation for identifying
        compositions, so connectivity is verified globally rather than
        compositionally.

        Connectivity is only a correctness invariant when the DEM is a single decoding graph. The
        severity therefore depends on the declared context:

        - ``single_decoding_graph=True`` (a declared single-decoding-graph profile):
          a disconnected graph is a genuine defect -> ``error``.
        - ``single_decoding_graph=None`` (no assumption declared): a disconnected
          graph is a ``warning`` — the DEM may legitimately be a decomposed or
          multi-component model, so no fail can be certified.
        - ``single_decoding_graph=False`` (explicitly decomposed/multi-component):
          connectivity is not meaningful -> explicit ``skipped``, never a verdict.

        - A vacuous DEM (no declared error mechanisms) has no decoding graph ->
          explicit ``skipped`` (the report discloses the model as vacuous).

        **Shift-invariance.** Not shift-invariant: which detectors a mechanism links
        depends on the absolute IDs each iteration produces, and shifted copies of a
        repeat body can join components across iterations. The check uses
        ``_repeat_local_mechanisms``: a zero-stride repeat adds the same edges in every
        iteration and is evaluated once, and any nonzero stride falls back to the exact
        flattened traversal.

        Property: the detector-mechanism Tanner graph has exactly one connected component.
    """
    model = _semantic_view(model)
    if _has_error_mechanisms(model) and not _has_live_mechanisms(model):
        # Every line has rate 0 or flips nothing: no noise, no decoding graph.
        return PropertyResult(
            name="connectivity",
            passed=False,
            severity="error" if single_decoding_graph else "warning",
            status="skipped",
            message=(
                "skipped: every error mechanism has rate 0 or flips no target, "
                "so the DEM describes no noise and has no decoding graph to "
                "connect."
            ),
            counter_example="skipped: no error mechanism can fire",
            counter_example_data={"reason": "no_live_mechanisms"},
        )
    if not _has_error_mechanisms(model):
        # A noiseless (vacuous) DEM has no edges: every declared detector would
        # be its own component. The report discloses the model as vacuous;
        # failing here would make noiseless reference DEMs exit 2.
        return PropertyResult(
            name="connectivity",
            passed=False,
            severity="error" if single_decoding_graph else "warning",
            status="skipped",
            message=(
                "skipped: the DEM declares no error mechanisms, so it has no "
                "decoding graph to connect; the report discloses the model as "
                "vacuous."
            ),
            counter_example="skipped: no error mechanisms declared; connectivity cannot be evaluated",
            counter_example_data={"reason": "no_error_mechanisms"},
        )
    every = list(_repeat_local_mechanisms(model))
    declared_detectors = _declared_detector_ids(model, every)
    # A rate-0 line never fires, so it is no edge; a detector only it touches
    # can never fire either.
    flat = [mech for mech in every if _is_live(mech)]
    if model.observables:
        boundary_nodes = {obs: f"boundary_L{obs}" for obs in model.observables}
    else:
        boundary_nodes = {}
    if _connectivity_component_count(flat, boundary_nodes, declared_detectors) <= 1:
        # Fast path: the union-find count is exactly the component count of
        # the graph built below, so a connected graph needs no adjacency
        # construction. Disconnected graphs fall through to the reporting path.
        return PropertyResult(
            name="connectivity",
            passed=True,
            severity="error" if single_decoding_graph else "warning",
            message="Decoding graph is fully connected.",
        )
    g: dict[object, set] = {}
    active_detectors: set[int] = set()

    # One boundary node per declared observable; fall back to a single node when
    # there are no observables (pure-detector DEMs used in some test contexts).
    # A separate boundary_noobs node handles weight-1 mechanisms that flip no observable,
    # preventing them from being arbitrarily merged with observable-specific boundaries.
    # Boundary nodes are added lazily (via _add_edge) only when a weight-1 mechanism
    # actually touches them, so unused/isolated boundary nodes do not create
    # spurious connected components on mechanism-free or multi-detector-only DEMs.
    # (boundary_nodes is computed above, shared with the fast path.)

    for mech in flat:
        dets = sorted(mech.detectors)
        if len(dets) == 0:
            pass  # handled by completeness
        elif len(dets) == 1:
            active_detectors.add(dets[0])
            # Connect to the boundary node of each declared observable this mechanism
            # touches; skip any observable not present in boundary_nodes (undeclared).
            # If it touches no declared observable, connect to the neutral noobs boundary.
            if mech.observables and boundary_nodes:
                known_obs = [obs for obs in mech.observables if obs in boundary_nodes]
                if known_obs:
                    for obs in known_obs:
                        _add_edge(g, dets[0], boundary_nodes[obs])
                else:
                    _add_edge(g, dets[0], "boundary_noobs")
            elif boundary_nodes:
                _add_edge(g, dets[0], "boundary_noobs")
            else:
                _add_edge(g, dets[0], "boundary")
        else:
            active_detectors.update(dets)
            for i in range(len(dets)):
                for j in range(i + 1, len(dets)):
                    _add_edge(g, dets[i], dets[j])

    boundary_set = set(boundary_nodes.values()) | {"boundary", "boundary_noobs"}
    active_components = _connected_components(g)
    isolated_detectors = sorted(declared_detectors - active_detectors)
    total_components = len(active_components) + len(isolated_detectors)
    if total_components > 1:
        # Discovery order follows set iteration over string boundary nodes,
        # whose hashes vary per process; sort so the reported order is
        # reproducible. Components are disjoint and each is sorted, so the
        # smallest detector is a total order. Isolated detectors stay last.
        det_components = sorted(
            (
                sorted(c for c in comp if c not in boundary_set)
                for comp in active_components
            ),
            key=lambda comp: (not comp, comp[0] if comp else 0),
        )
        det_components.extend([d] for d in isolated_detectors)
        shown_parts = [
            f"Component {i + 1}: "
            + (
                " ".join(_det_label(d, model.detector_coords) for d in comp)
                or "(boundary nodes only)"
            )
            for i, comp in enumerate(det_components[:_MAX_SHOWN])
        ]
        parts = "; ".join(shown_parts)
        if len(det_components) > _MAX_SHOWN:
            parts += f" (and {len(det_components) - _MAX_SHOWN} more)"
        if single_decoding_graph is False:
            # Explicitly decomposed/multi-component model: connectivity is not
            # meaningful, so report an explicit skip rather than a verdict.
            return PropertyResult(
                name="connectivity",
                passed=False,
                severity="warning",
                status="skipped",
                message=(
                    "skipped: the DEM is explicitly decomposed/multi-component, "
                    "so single-graph connectivity is not a meaningful invariant."
                ),
                counter_example="skipped: explicitly decomposed/multi-component DEM; single-graph connectivity not meaningful",
                counter_example_data={"reason": "decomposed_model"},
            )
        severity = "error" if single_decoding_graph else "warning"
        # Name the cause when some components are only detectors that no
        # mechanism touches: the graph is split because those detectors can
        # never fire, not because an edge between live regions is missing.
        untouched_note = ""
        if isolated_detectors:
            shown = " ".join(
                _det_label(d, model.detector_coords)
                for d in isolated_detectors[:_MAX_SHOWN]
            )
            more = (
                f" (and {len(isolated_detectors) - _MAX_SHOWN} more)"
                if len(isolated_detectors) > _MAX_SHOWN
                else ""
            )
            untouched_note = (
                f" {len(isolated_detectors)} of the components are declared "
                f"detectors that no mechanism touches ({shown}{more}); they can "
                "never fire, so the noise model reaches none of them. This is "
                "expected when, for example, no noise acts between the last "
                "round and the final data measurement."
            )
        return PropertyResult(
            name="connectivity",
            passed=False,
            severity=severity,
            message=(
                f"Decoding graph has {total_components} connected components with "
                "no edge between them. A matching decoder treats each component as "
                "a separate code, so an error chain that spans components cannot be "
                "corrected." + untouched_note
            ),
            counter_example=parts,
            hint=(
                "Hypothesis: two-qubit noise or a boundary mechanism between the "
                "listed components is missing; add it. A component that is a single "
                "detector with no mechanism is also reported by `sensitivity`."
            ),
            counter_example_data={
                "cause": "disconnected_decoding_graph",
                "components": det_components,
                "untouched_detectors": isolated_detectors,
            },
        )

    return PropertyResult(
        name="connectivity",
        passed=True,
        severity="error" if single_decoding_graph else "warning",
        message="Decoding graph is fully connected.",
    )


_DISTANCE_DEADLINE: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "emlint_distance_deadline", default=None
)


class _DistanceTimeBudget(Exception):
    """Raised inside a distance search when its time budget is exhausted."""


def _distance_now() -> float:
    """The clock of the distance time budget (one module, so tests can fake it)."""
    return time.perf_counter()


def _distance_time_check() -> None:
    """Raise ``_DistanceTimeBudget`` once the current distance deadline has passed."""
    deadline = _DISTANCE_DEADLINE.get()
    if deadline is not None and _distance_now() > deadline:
        raise _DistanceTimeBudget
