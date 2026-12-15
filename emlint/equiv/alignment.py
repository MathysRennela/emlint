"""Declared label alignment for the normal-form comparison.

Two correct DEMs of one experiment can number their detectors and
observables differently. This module aligns one to the other with a
*declared family* of relabelings before comparing them exactly; the
comparison itself still runs under fixed indices. Aligning with a declared
family follows the ``AlignLabels`` step of the DEMVal method of
J. Luo and Y. Suzuki, "A Testing Method for Detector Error Models in
Quantum Error Correction Compilers", arXiv:2611.20501 (2026).

A general quotient by detector permutations is deliberately **not** attempted:
comparison is quasilinear only under fixed indices, and searching for an
unknown relabelling is as hard as graph isomorphism. Callers supply the candidate maps, and
a result records which one succeeded.

Non-identity candidates are skipped when either term contains a ``REPEAT`` with
a nonzero detector or observable shift. Permuting a repeat body's template
index does not permute its per-iteration shift, so such a candidate has no
well-defined meaning; the skip is surfaced in the result summary rather than
being applied silently.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from dataclasses import dataclass, field

from emlint.equiv.term import (
    Instruction,
    RepeatBlock,
    Scope,
    Target,
)

# Matches equivalence._REL_TOL (equivalence.py:27).
_DEFAULT_REL_TOL = 1e-12


@dataclass(frozen=True)
class TermAlignment:
    """A declared relabeling of one term's targets (applied to the second term)."""

    detectors: Mapping[int, int] = field(default_factory=dict)
    observables: Mapping[int, int] = field(default_factory=dict)
    label: str = "identity"


def _is_index(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_map(name: str, mapping: Mapping[int, int], universe: set[int]) -> None:
    if not isinstance(mapping, Mapping):
        raise TypeError(f"{name} must be a mapping")
    for old, new in mapping.items():
        if not _is_index(old) or not _is_index(new):
            raise TypeError(f"{name} keys and values must be integers")
    if len(set(mapping.values())) != len(mapping):
        raise ValueError(f"{name} is not injective")
    unknown = set(mapping) - universe
    if unknown:
        raise ValueError(f"{name} references undeclared indices: {sorted(unknown)}")
    collisions = set(mapping.values()) & (universe - set(mapping))
    if collisions:
        raise ValueError(f"{name} collides with untouched labels: {sorted(collisions)}")


def relabel_target(target: Target, alignment: TermAlignment) -> Target:
    """Relabel one ``("D", i)`` / ``("L", j)`` target."""
    kind, index = target
    if kind == "D":
        return (kind, alignment.detectors.get(index, index))
    if kind == "L":
        return (kind, alignment.observables.get(index, index))
    return target


def relabel_term(scope: Scope, alignment: TermAlignment) -> Scope:
    """Apply ``alignment`` to every target of ``scope``, preserving structure."""
    items = []
    for item in scope.items:
        if isinstance(item, Instruction):
            items.append(
                dataclasses.replace(
                    item,
                    components=tuple(
                        tuple(relabel_target(t, alignment) for t in component)
                        for component in item.components
                    ),
                )
            )
        elif isinstance(item, RepeatBlock):
            items.append(
                dataclasses.replace(
                    item,
                    body=relabel_term(item.body, alignment),
                )
            )
        else:  # pragma: no cover - the term grammar has only two item kinds
            raise TypeError(f"unsupported term item: {item!r}")
    return Scope(tuple(items))


__all__ = [
    "TermAlignment",
    "relabel_target",
    "relabel_term",
]
