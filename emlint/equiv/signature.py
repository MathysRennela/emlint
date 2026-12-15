"""Walsh–Hadamard signature of a term: an independent check of equivalence.

For a flat instruction list with instructions `(p_i, v_i)` over the finite
active index set `A`, the Walsh–Hadamard transform of the induced
distribution is `mu_hat(s) = prod_i (1 - 2 p_i)^(s . v_i)` for every
`s in {0,1}^A`. The transform is a bijection on distributions, so two terms
are decoder-equivalent iff their signatures agree over the union of their
active index sets. This is an exact (floating-point) semantic fingerprint,
used only to validate the normal-form comparison, which is the decision
procedure.

Cost is `O(2^|A| * |E|)`; only usable on small validation terms.
"""

from __future__ import annotations

from emlint.equiv.term import (
    Scope,
    Target,
    flatten,
)

_MAX_ACTIVE = 20


def active_indices(scope: Scope) -> list[Target]:
    """Sorted list of targets occurring anywhere in the term."""
    seen: set[Target] = set()
    for inst in flatten(scope):
        seen.update(inst.targets)
    return sorted(seen)


def walsh_signature(
    scope: Scope, ambient: list[Target] | None = None
) -> dict[frozenset[Target], float]:
    """Signature `mu_hat(s)` for every subset `s` of the ambient index set.

    `ambient` defaults to the term's own active index set. When comparing two
    terms, pass the union of both active sets so the transforms are taken over
    the same dimension (a subset absent from one term's active set still has a
    well-defined factor from that term's instructions).
    """
    flat = flatten(scope)
    active = (
        sorted({t for inst in flat for t in inst.targets})
        if ambient is None
        else sorted(set(ambient))
    )
    if len(active) > _MAX_ACTIVE:
        raise ValueError(
            f"active index set has {len(active)} targets; the signature is "
            f"exponential and intended only for small validation terms"
        )
    bit = {t: 1 << i for i, t in enumerate(active)}
    # XOR semantics: a target appearing an even number of times cancels, so
    # the mask is the parity (xor) of the per-target bits, not the sum.
    masks = []
    for inst in flat:
        mask = 0
        for t in inst.targets:
            mask ^= bit[t]
        masks.append(mask)
    factors = [1.0 - 2.0 * inst.probability for inst in flat]
    signature: dict[frozenset[Target], float] = {}
    for s in range(1 << len(active)):
        value = 1.0
        for mask, f in zip(masks, factors):
            e = (s & mask).bit_count()
            if e:
                value *= f**e
        signature[frozenset(t for i, t in enumerate(active) if s >> i & 1)] = value
    return signature


def signatures_equal(
    sig1: dict[frozenset[Target], float],
    sig2: dict[frozenset[Target], float],
    rel_tol: float = 1e-9,
) -> bool:
    """Whether two signatures denote the same distribution.

    Both signatures must be taken over the same ambient index set (see
    `walsh_signature`); keys missing from either dict are treated as 1.0.
    """
    for s in set(sig1) | set(sig2):
        v1 = sig1.get(s, 1.0)
        v2 = sig2.get(s, 1.0)
        if abs(v1 - v2) > rel_tol * max(abs(v1), abs(v2), 1e-15):
            return False
    return True


def decoder_equivalent(t1: Scope, t2: Scope, rel_tol: float = 1e-9) -> bool:
    """Semantic (distribution-level) equivalence, via signature comparison."""
    ambient = sorted(
        set(active_indices(t1)) | set(active_indices(t2)),
    )
    return signatures_equal(
        walsh_signature(t1, ambient),
        walsh_signature(t2, ambient),
        rel_tol,
    )
