"""Static stabilizer code model and GF(2) binary symplectic algebra (qeclint).

All algebra is binary symplectic linear algebra over GF(2) on Python ``int``
bitsets: bit ``i`` is the X component of qubit ``i`` and bit ``n + i`` its Z
component. Signs are tracked with ``stim.PauliString`` multiplication where a
check needs them. No NumPy dependency is required.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

import stim

_MAX_SHOWN = 10


def _require_list(raw: object, field_name: str) -> list | tuple:
    """Return *raw* if it is a list or tuple, else raise ``ValueError``.

    A mapping, set, generator, string or any other collection is rejected
    loudly: iterating a mapping would silently keep only its keys, and an
    unordered collection would silently reorder the generators.
    """
    if not isinstance(raw, (list, tuple)):
        raise ValueError(
            f"{field_name} must be a list of Pauli strings, not {type(raw).__name__}"
        )
    return raw


def _as_pauli(
    p: str | stim.PauliString, field_name: str, index: int, n: int
) -> stim.PauliString:
    if not isinstance(p, (str, stim.PauliString)):
        raise ValueError(
            f"{field_name}[{index}] must be a Pauli string or stim.PauliString, "
            f"got {type(p).__name__}"
        )
    ps = stim.PauliString(p)
    if len(ps) != n:
        raise ValueError(
            f"{field_name}[{index}] = {ps} has length {len(ps)}, expected n = {n}"
        )
    if ps.sign not in (1, -1):
        raise ValueError(
            f"{field_name}[{index}] = {ps} has an imaginary sign; a stabilizer "
            "generator or logical operator must be Hermitian (sign +1 or -1)"
        )
    return ps


@dataclass(frozen=True, eq=False)
class CodeModel:
    """A supplied static Pauli stabilizer code (final artifact).

    ``n`` physical qubits, stabilizer generators (possibly redundant), logical
    X and Z operators (``logical_x[i]`` pairs with ``logical_z[i]``), and the
    claimed parameters. ``k_claimed = 0`` with ``d_claimed = None`` is an
    ancilla stabilizer state.

    Construction raises ``ValueError`` (loudly, never a silent coercion) when a
    Pauli string's length differs from ``n`` or its sign is imaginary, or when
    ``k_claimed < 0`` or ``d_claimed < 1``.
    """

    n: int
    stabilizers: tuple[stim.PauliString, ...]
    logical_x: tuple[stim.PauliString, ...] = ()
    logical_z: tuple[stim.PauliString, ...] = ()
    k_claimed: int | None = None
    d_claimed: int | None = None
    _analysis_cache: _GeneratorAnalysis | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _commutativity_cache: Any = field(
        default=None, init=False, repr=False, compare=False
    )

    def _stabilizer_analysis(self) -> _GeneratorAnalysis:
        """Cached GF(2) echelon analysis of ``self.stabilizers``."""
        cached = self._analysis_cache
        if cached is None:
            cached = _analyse(self.stabilizers, self.n)
            object.__setattr__(self, "_analysis_cache", cached)
        return cached

    def __post_init__(self) -> None:
        if isinstance(self.n, bool) or not isinstance(self.n, int) or self.n < 0:
            raise ValueError(f"n must be a non-negative integer, got {self.n!r}")
        for name in ("k_claimed", "d_claimed"):
            value = getattr(self, name)
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int)
            ):
                raise ValueError(f"{name} must be an integer or None, got {value!r}")
        if self.k_claimed is not None and self.k_claimed < 0:
            raise ValueError(
                f"k_claimed must be >= 0 (number of logical qubits), "
                f"got {self.k_claimed}"
            )
        if self.d_claimed is not None and self.d_claimed < 1:
            raise ValueError(
                f"d_claimed must be >= 1 (code distance), got {self.d_claimed}"
            )
        for name in ("stabilizers", "logical_x", "logical_z"):
            raw = _require_list(getattr(self, name), name)
            object.__setattr__(
                self,
                name,
                tuple(_as_pauli(p, name, i, self.n) for i, p in enumerate(raw)),
            )


def _vec(p: stim.PauliString, n: int) -> int:
    x = z = 0
    for i in p.pauli_indices("X"):
        x |= 1 << i
    for i in p.pauli_indices("Y"):
        bit = 1 << i
        x |= bit
        z |= bit
    for i in p.pauli_indices("Z"):
        z |= 1 << i
    return x | (z << n)


def _anti(a: int, b: int, n: int) -> int:
    """1 iff the Paulis with symplectic vectors a and b anticommute."""
    mask = (1 << n) - 1
    return (((a & mask) & (b >> n)) ^ ((a >> n) & (b & mask))).bit_count() & 1


def _bits(v: int) -> list[int]:
    out = []
    while v:
        low = v & -v
        out.append(low.bit_length() - 1)
        v ^= low
    return out


def _anti_qubits(a: int, b: int, n: int) -> list[int]:
    mask = (1 << n) - 1
    w = ((a & mask) & (b >> n)) ^ ((a >> n) & (b & mask))
    return _bits(w)


class _Echelon:
    """Row-echelon basis keyed by leading bit; each row carries a tag bitset
    recording which input vectors it is the GF(2) sum of."""

    def __init__(self) -> None:
        self.rows: dict[int, tuple[int, int]] = {}

    def copy(self) -> _Echelon:
        e = _Echelon()
        e.rows = dict(self.rows)
        return e

    @property
    def rank(self) -> int:
        return len(self.rows)

    def reduce(self, v: int) -> tuple[int, int]:
        """Return (residual, combo): residual == 0 iff v is in the span."""
        combo = 0
        while v:
            entry = self.rows.get(v.bit_length() - 1)
            if entry is None:
                break
            v ^= entry[0]
            combo ^= entry[1]
        return v, combo

    def add(self, v: int, tag: int) -> tuple[bool, int]:
        """Insert v (labelled by tag). Returns (independent, combo)."""
        r, combo = self.reduce(v)
        combo ^= tag
        if r:
            self.rows[r.bit_length() - 1] = (r, combo)
            return True, combo
        return False, combo


@dataclass(frozen=True)
class _GeneratorAnalysis:
    vecs: tuple[int, ...]
    echelon: _Echelon
    dependencies: tuple[tuple[int, int], ...]

    @property
    def rank(self) -> int:
        return self.echelon.rank


def _analyse(paulis: tuple[stim.PauliString, ...], n: int) -> _GeneratorAnalysis:
    vecs = tuple(_vec(p, n) for p in paulis)
    ech = _Echelon()
    deps = []
    for i, v in enumerate(vecs):
        independent, combo = ech.add(v, 1 << i)
        if not independent:
            deps.append((i, combo))
    return _GeneratorAnalysis(vecs, ech, tuple(deps))


def _product(paulis: tuple[stim.PauliString, ...], idx: Iterable[int], n: int):
    prod = stim.PauliString(n)
    for i in idx:
        prod *= paulis[i]
    return prod


def _sign_str(p: stim.PauliString) -> str:
    return {1: "+", -1: "-", 1j: "+i", -1j: "-i"}[p.sign]


def _anticommuting_pairs(vecs: tuple[int, ...], n: int) -> list[tuple[int, int]]:
    mask = (1 << n) - 1
    xs = [v & mask for v in vecs]
    zs = [v >> n for v in vecs]
    m = len(vecs)
    out = []
    for i in range(m):
        xi = xs[i]
        zi = zs[i]
        for j in range(i + 1, m):
            if ((xi & zs[j]) ^ (zi & xs[j])).bit_count() & 1:
                out.append((i, j))
    return out


def _minus_identity_in_group(
    paulis: tuple[stim.PauliString, ...], n: int
) -> tuple[bool, str]:
    """Whether -I lies in the group generated by ``paulis`` and why."""
    a = _analyse(paulis, n)
    pairs = _anticommuting_pairs(a.vecs, n)
    if pairs:
        i, j = pairs[0]
        return True, f"S[{i}] and S[{j}] anticommute"
    for i, combo in a.dependencies:
        idx = _bits(combo)
        prod = _product(paulis, idx, n)
        if prod.sign != 1:
            return True, f"{_fmt_combo(idx)} = {_sign_str(prod)}I"
    return False, ""


def _fmt_combo(indices: list[int]) -> str:
    shown = "*".join(f"S[{j}]" for j in indices[:_MAX_SHOWN])
    if len(indices) > _MAX_SHOWN:
        shown += f"*... ({len(indices)} generators)"
    return shown or "(empty product)"
