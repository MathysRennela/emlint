"""Term language for the normal-form comparison of DEMs.

The grammar is the error-mechanism fragment of the `.dem` format:
`t ::= epsilon | error(p) S | t ; t | REPEAT N { t }`, with `p in [0, 0.5)`.

Representation: a term is a `Scope`, a flat sequence of items. Sequential
composition is associative and same-scope commutative, so a
scope is a list, not a binary tree. Items are `Instruction`s and `RepeatBlock`s.

Indices are absolute: `shift_detectors` offsets are resolved at parse time,
and the body of a repeat block is stored once, with a single template
assignment of absolute indices. A `RepeatBlock` therefore carries the per-iteration
index advance (`det_shift`, `obs_shift`) as metadata so that
`parser.render_dem` can emit stim-parseable text; the shifts are not part of
the calculus.

Decomposition hints (`^`) do not change the distribution a DEM describes, but
are retained as `Instruction.components` so that rendered DEMs stay consumable
by Stim and PyMatching, which require graphlike components. The comparisons in
this package fuse by effective target set and ignore them.
"""

from __future__ import annotations

from dataclasses import dataclass

Target = tuple[str, int]
"""A target: `("D", i)` for detector `D_i`, `("L", j)` for observable `L_j`."""


@dataclass(frozen=True)
class Instruction:
    """`error(p) S` with `S` split into decomposition components.

    `components` is a tuple of target tuples; their concatenation is the raw
    target multiset `S` exactly as written in the `.dem` text (with `^`
    separators removed). A single-component instruction is undecomposed.
    """

    probability: float
    components: tuple[tuple[Target, ...], ...]

    @property
    def targets(self) -> tuple[Target, ...]:
        return tuple(t for comp in self.components for t in comp)


@dataclass(frozen=True)
class RepeatBlock:
    """`REPEAT N { body }` with the per-iteration index advance."""

    count: int
    body: "Scope"
    det_shift: int = 0
    obs_shift: int = 0


@dataclass(frozen=True)
class Scope:
    """A scope: an associative, same-scope-commutative sequence of items."""

    items: tuple["Item", ...]


Item = Instruction | RepeatBlock
Term = Scope


def instruction(p: float, *targets: Target) -> Instruction:
    """Single-component instruction from flat targets."""
    return Instruction(p, (tuple(targets),))


def skeleton(scope: Scope) -> tuple:
    """Skeleton of a term: its syntax tree restricted to REPEAT nodes."""
    return tuple(
        (item.count, skeleton(item.body))
        for item in scope.items
        if isinstance(item, RepeatBlock)
    )


def shift_diffs(a: Scope, b: Scope, path: tuple[int, ...] = ()) -> list[str]:
    """Repeat blocks at the same position whose per-iteration shifts differ.

    The skeleton records counts only. An unrolling that gives every iteration
    fresh detectors would ignore the shift; Stim instead resolves each iteration's indices with the shift, so
    two terms with equal skeletons and different shifts can flatten to
    different models. Callers compare skeletons first; blocks are paired by
    position within each scope.
    """
    diffs: list[str] = []
    ba = [it for it in a.items if isinstance(it, RepeatBlock)]
    bb = [it for it in b.items if isinstance(it, RepeatBlock)]
    for k, (x, y) in enumerate(zip(ba, bb)):
        here = path + (k,)
        if (x.det_shift, x.obs_shift) != (y.det_shift, y.obs_shift):
            diffs.append(
                f"repeat block {here}: shift ({x.det_shift}, {x.obs_shift}) "
                f"vs ({y.det_shift}, {y.obs_shift})"
            )
        diffs.extend(shift_diffs(x.body, y.body, here))
    return diffs


def iter_scopes(
    scope: Scope, path: tuple[int, ...] = ()
) -> list[tuple[tuple[int, ...], Scope]]:
    """All scopes of the term, keyed by block-index path (top level is `()`)."""
    out: list[tuple[tuple[int, ...], Scope]] = [(path, scope)]
    for i, item in enumerate(scope.items):
        if isinstance(item, RepeatBlock):
            out.extend(iter_scopes(item.body, path + (i,)))
    return out


def shift_target(target: Target, det_shift: int, obs_shift: int) -> Target:
    kind, idx = target
    return (kind, idx + (det_shift if kind == "D" else obs_shift))


def shift_instruction(inst: Instruction, det_shift: int, obs_shift: int) -> Instruction:
    return Instruction(
        inst.probability,
        tuple(
            tuple(shift_target(t, det_shift, obs_shift) for t in comp)
            for comp in inst.components
        ),
    )


def flatten(scope: Scope, det_off: int = 0, obs_off: int = 0) -> list[Instruction]:
    """Unroll all repeat blocks into a flat instruction list.

    Iteration `k` (0-based) of a block resolves the body's template indices
    with an additional `k * (det_shift, obs_shift)` offset, as Stim does.
    Hand-built terms whose repeat bodies share detector indices across
    iterations (no shift) unroll with colliding indices; this is fine for the
    signature comparison in `signature.py` because both compared terms unroll
    identically, but such terms are not detector-separated in the sense of
    `def:det-separated` at unroll time.
    """
    out: list[Instruction] = []
    for item in scope.items:
        if isinstance(item, Instruction):
            out.append(shift_instruction(item, det_off, obs_off))
        else:
            for k in range(item.count):
                out.extend(
                    flatten(
                        item.body,
                        det_off + k * item.det_shift,
                        obs_off + k * item.obs_shift,
                    )
                )
    return out
