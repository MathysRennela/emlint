"""Unknown-label comparison: search for a relabelling of normal-form hypergraphs.

Two flat terms are equivalent up to a bijection of detectors and of
observables iff their normal forms are isomorphic as weighted hypergraphs, each
normal-form mechanism mapped to one with equal probability. Deciding this is
at least as hard as graph isomorphism (GI-hard), so **large or highly symmetric instances may be
slow**; the search has a node budget and reports ``inconclusive`` when it runs
out instead of guessing.

Hypergraph: vertices are the labels in the effective normal form
(``robust.effective_normal_form``) of the unrolled term, in two kinds
(detectors, observables) that are never mapped onto each other; hyperedges are
the normal-form mechanisms, weighted by their exact probabilities.

Algorithm (stdlib only): colour refinement (one-dimensional Weisfeiler-Leman)
run jointly on both hypergraphs, so equal colours mean the same thing in both,
followed by individualisation-refinement backtracking. Pruning is sound: any
isomorphism preserves the refined colours, and every branch fixes one vertex of
the second term and tries every same-coloured vertex of the first. An
exhausted search is therefore a proof that no relabelling exists (for the
tolerance case, see below). A candidate map is never reported on the search's
own say-so: it is re-checked by ``robust.compare_declared``.

Tolerance: with ``tolerance = 0`` probabilities must be equal (exact rational
comparison), which decides equivalence up to relabelling. With ``tolerance > 0`` the search
looks for a map sending each mechanism onto one whose rate is within
``tolerance``. A relabelling can also be within tolerance by leaving a mechanism
of rate ``<= tolerance`` unmatched; the search does not explore those, so when
some normal-form rate is ``<= tolerance`` a failed search is reported as
``inconclusive``, not as ``none``.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from fractions import Fraction

from emlint.equiv.alignment import TermAlignment
from emlint.equiv.robust import (
    NormalForm,
    ToleranceResult,
    compare_declared,
    effective_normal_form,
)
from emlint.equiv.term import Scope, Target

_DEFAULT_MAX_NODES = 100_000

Colours = tuple[int, ...]


@dataclass(frozen=True)
class _Hypergraph:
    vertices: tuple[Target, ...]
    edges: tuple[tuple[tuple[int, ...], Fraction], ...]
    incidence: tuple[tuple[int, ...], ...]


def _hypergraph(nf: NormalForm) -> _Hypergraph:
    vertices = tuple(sorted({t for v in nf for t in v}))
    index = {t: i for i, t in enumerate(vertices)}
    edges = tuple(
        (tuple(sorted(index[t] for t in v)), p)
        for v, p in sorted(nf.items(), key=lambda kv: sorted(kv[0]))
    )
    incidence: list[list[int]] = [[] for _ in vertices]
    for e, (members, _) in enumerate(edges):
        for u in members:
            incidence[u].append(e)
    return _Hypergraph(vertices, edges, tuple(tuple(x) for x in incidence))


@dataclass(frozen=True)
class RelabellingResult:
    """Outcome of the unknown-label search.

    ``status`` is ``"found"`` (``alignment`` maps the second term's labels to
    the first's and ``comparison`` is its independent verification),
    ``"none"`` (exhaustive search: no relabelling exists; ``reason`` says why)
    or ``"inconclusive"`` (budget exhausted, or tolerance too coarse for the
    search to be complete; ``reason`` says which).
    """

    status: str
    alignment: TermAlignment | None
    comparison: ToleranceResult | None
    nodes: int
    reason: str
    summary: str


def _refine(
    g1: _Hypergraph,
    g2: _Hypergraph,
    c1: Colours,
    c2: Colours,
    edge_base: tuple[tuple[object, ...], tuple[object, ...]],
) -> tuple[Colours, Colours] | None:
    """Joint colour refinement to a stable partition; ``None`` on mismatch."""
    classes = len(set(c1) | set(c2))
    while True:
        edge_ids: dict[tuple[object, ...], int] = {}
        edge_colours: list[list[int]] = []
        for g, c, base in ((g1, c1, edge_base[0]), (g2, c2, edge_base[1])):
            row = []
            for e, (members, _) in enumerate(g.edges):
                sig = (base[e], tuple(sorted(c[u] for u in members)))
                row.append(edge_ids.setdefault(sig, len(edge_ids)))
            edge_colours.append(row)
        if Counter(edge_colours[0]) != Counter(edge_colours[1]):
            return None
        vertex_ids: dict[tuple[object, ...], int] = {}
        refined: list[Colours] = []
        for g, c, ec in ((g1, c1, edge_colours[0]), (g2, c2, edge_colours[1])):
            refined.append(
                tuple(
                    vertex_ids.setdefault(
                        (c[u], tuple(sorted(ec[e] for e in g.incidence[u]))),
                        len(vertex_ids),
                    )
                    for u in range(len(g.vertices))
                )
            )
        n1, n2 = refined
        if Counter(n1) != Counter(n2):
            return None
        c1, c2 = n1, n2
        if len(vertex_ids) == classes:
            return c1, c2
        classes = len(vertex_ids)


def _leaf_map(
    g1: _Hypergraph,
    g2: _Hypergraph,
    c1: Colours,
    c2: Colours,
    eps: Fraction,
) -> dict[Target, Target] | None:
    """For a discrete colouring, the unique candidate map if it is an isomorphism."""
    by_colour = {colour: u for u, colour in enumerate(c1)}
    sigma = [by_colour[colour] for colour in c2]  # g2 vertex -> g1 vertex
    edges1 = {members: p for members, p in g1.edges}
    for members, q in g2.edges:
        image = tuple(sorted(sigma[u] for u in members))
        p = edges1.get(image)
        if p is None or abs(p - q) > eps:
            return None
    return {g2.vertices[u]: g1.vertices[sigma[u]] for u in range(len(sigma))}


def _children(
    g1: _Hypergraph,
    g2: _Hypergraph,
    c1: Colours,
    c2: Colours,
    edge_base: tuple[tuple[object, ...], tuple[object, ...]],
) -> Iterator[tuple[Colours, Colours]]:
    """Individualise one vertex of ``g2`` against each same-coloured vertex of ``g1``."""
    sizes = Counter(c2)
    colour = min((size, col) for col, size in sizes.items() if size > 1)[1]
    fixed = c2.index(colour)
    fresh = max(max(c1), max(c2)) + 1
    for u in range(len(c1)):
        if c1[u] != colour:
            continue
        n1 = c1[:u] + (fresh,) + c1[u + 1 :]
        n2 = c2[:fixed] + (fresh,) + c2[fixed + 1 :]
        refined = _refine(g1, g2, n1, n2, edge_base)
        if refined is not None:
            yield refined


def _summary(status: str, reason: str, comparison: ToleranceResult | None) -> str:
    if status == "found" and comparison is not None:
        return f"relabelling found; {comparison.summary}"
    if status == "none":
        return f"no relabelling exists: {reason}"
    return (
        f"inconclusive: {reason}. Equivalence up to relabelling is GI-hard "
        "(at least as hard as graph isomorphism); large or symmetric instances may "
        "need a larger "
        "budget or a declared label map."
    )


def find_relabelling(
    t1: Scope,
    t2: Scope,
    tolerance: float = 0.0,
    test_bound: float = 1.0,
    max_nodes: int = _DEFAULT_MAX_NODES,
) -> RelabellingResult:
    """Search for a relabelling of ``t2``'s labels onto ``t1``'s.

    Detectors map to detectors and observables to observables. Only labels in
    the normal-form support are mapped; labels that cancel or occur only with
    ``p = 0`` do not affect the distribution and keep their index.

    The problem is GI-hard: the search explores at
    most ``max_nodes`` nodes and reports ``"inconclusive"`` beyond that.
    """
    if isinstance(max_nodes, bool) or not isinstance(max_nodes, int) or max_nodes < 1:
        raise ValueError(f"max_nodes must be a positive integer, got {max_nodes!r}")
    if isinstance(tolerance, bool) or not isinstance(tolerance, (int, float)):
        raise TypeError("tolerance must be a real number")
    if not (math.isfinite(tolerance) and tolerance >= 0):
        raise ValueError(f"tolerance must be finite and >= 0, got {tolerance!r}")
    eps = Fraction(tolerance)
    nf1 = effective_normal_form(t1)
    nf2 = effective_normal_form(t2)
    complete = all(p > eps for nf in (nf1, nf2) for p in nf.values())
    incomplete_note = (
        "some normal-form rate is <= tolerance, so a within-tolerance map that "
        "leaves such a mechanism unmatched was not searched"
    )

    def result(
        status: str,
        reason: str,
        nodes: int,
        alignment: TermAlignment | None = None,
        comparison: ToleranceResult | None = None,
    ) -> RelabellingResult:
        if status == "none" and not complete:
            status, reason = "inconclusive", f"{reason}; {incomplete_note}"
        return RelabellingResult(
            status=status,
            alignment=alignment,
            comparison=comparison,
            nodes=nodes,
            reason=reason,
            summary=_summary(status, reason, comparison),
        )

    g1, g2 = _hypergraph(nf1), _hypergraph(nf2)
    if len(g1.edges) != len(g2.edges):
        return result(
            "none",
            f"normal forms have {len(g1.edges)} vs {len(g2.edges)} mechanisms",
            0,
        )
    kinds1 = Counter(kind for kind, _ in g1.vertices)
    kinds2 = Counter(kind for kind, _ in g2.vertices)
    if kinds1 != kinds2:
        return result(
            "none",
            f"normal forms use {kinds1['D']} vs {kinds2['D']} detectors and "
            f"{kinds1['L']} vs {kinds2['L']} observables",
            0,
        )
    if eps == 0:
        probs1 = Counter(p for _, p in g1.edges)
        probs2 = Counter(p for _, p in g2.edges)
        if probs1 != probs2:
            example = min((probs1 - probs2) or (probs2 - probs1))
            return result(
                "none",
                "multisets of normal-form probabilities differ "
                f"(e.g. {float(example)!r})",
                0,
            )
        # Exact mode: probabilities are part of the edge colour.
        edge_base: tuple[tuple[object, ...], tuple[object, ...]] = (
            tuple(p for _, p in g1.edges),
            tuple(p for _, p in g2.edges),
        )
    else:
        # Tolerance mode: closeness is not transitive, so it cannot colour
        # edges; it is checked at the leaves instead.
        edge_base = ((None,) * len(g1.edges), (None,) * len(g2.edges))
    if not g1.edges:
        comparison = compare_declared(t1, t2, None, tolerance, test_bound)
        return result("found", "", 0, TermAlignment(label="identity"), comparison)

    root1 = tuple(0 if kind == "D" else 1 for kind, _ in g1.vertices)
    root2 = tuple(0 if kind == "D" else 1 for kind, _ in g2.vertices)
    root = _refine(g1, g2, root1, root2, edge_base)
    if root is None:
        return result(
            "none", "colour refinement separates the normal-form hypergraphs", 1
        )

    nodes = 0
    stack: list[Iterator[tuple[Colours, Colours]]] = [iter([root])]
    while stack:
        try:
            c1, c2 = next(stack[-1])
        except StopIteration:
            stack.pop()
            continue
        nodes += 1
        if nodes > max_nodes:
            return result(
                "inconclusive",
                f"search budget of {max_nodes} nodes exhausted",
                nodes - 1,
            )
        if len(set(c2)) < len(c2):
            stack.append(_children(g1, g2, c1, c2, edge_base))
            continue
        sigma = _leaf_map(g1, g2, c1, c2, eps)
        if sigma is None:
            continue
        alignment = TermAlignment(
            detectors={b: a for (k, b), (_, a) in sigma.items() if k == "D" and a != b},
            observables={
                b: a for (k, b), (_, a) in sigma.items() if k == "L" and a != b
            },
            label="found relabelling",
        )
        comparison = compare_declared(t1, t2, alignment, tolerance, test_bound)
        if not comparison.within_tolerance:
            # The leaf check and the declared comparison disagree: a bug, not
            # a verdict. Crash rather than report either answer.
            raise RuntimeError(
                "internal inconsistency: search accepted a map that the declared "
                f"comparison rejects ({comparison.summary})"
            )
        return result("found", "", nodes, alignment, comparison)
    return result(
        "none",
        f"exhaustive individualisation-refinement search ({nodes} nodes) found no "
        "relabelling",
        nodes,
    )


__all__ = ["RelabellingResult", "find_relabelling"]
