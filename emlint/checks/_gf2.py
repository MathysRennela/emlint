"""Gaussian elimination over GF(2)."""

from __future__ import annotations


def _gf2_rank_and_dependencies(
    rows: list[int],
) -> tuple[int, list[tuple[int, frozenset[int]]]]:
    """Return (rank, dependent rows) of a GF(2) matrix given as row bitmasks.

    Bit ``j`` of each row is column ``j``. During elimination each reduced row
    carries a companion bitmask of the original rows composing it; a row that
    reduces to zero therefore yields an explicit dependency witness (the XOR
    of its companion rows is the zero vector). Stdlib-only: Python ints act
    as bitvectors, so no ``numpy`` dependency is needed. The bitmask form
    keeps the elimination exact.
    """
    pivots: dict[int, tuple[int, int]] = {}
    dependent: list[tuple[int, frozenset[int]]] = []
    for i, row in enumerate(rows):
        value, companion = row, 1 << i
        while value:
            high = value.bit_length() - 1
            if high in pivots:
                pivot_value, pivot_companion = pivots[high]
                value ^= pivot_value
                companion ^= pivot_companion
            else:
                pivots[high] = (value, companion)
                break
        if value == 0:
            combo = frozenset(j for j in range(len(rows)) if (companion >> j) & 1)
            dependent.append((i, combo - {i}))
    return len(pivots), dependent
