"""Pairwise stabilizer-group equivalence of two static code models.

Not in ``CODE_CHECKS``: it takes two :class:`~emlint.codes.model.CodeModel`
objects, where the single-code checks of ``checks`` take one.
"""

from __future__ import annotations

from emlint.report import PropertyResult

from .checks import CODE_RULE_IDS, _skip, check_stabilizer_commutativity
from .model import (
    _MAX_SHOWN,
    CodeModel,
    _analyse,
    _bits,
    _minus_identity_in_group,
    _product,
)


def check_stabilizer_equality(a: CodeModel, b: CodeModel) -> PropertyResult:
    """Pairwise: the two generator sets generate the same signed stabilizer group.

    Metric moved: provenance fidelity (whether two code artifacts presented as
    the same code are the same signed group; no metric of either code alone)

    Signed reading: row-space equality alone would call ⟨Z⟩ and ⟨-Z⟩ (the states
    |0⟩ and |1⟩) equal, so a sign-only difference fails and reports
    ``row_space_equal`` as data. Findings, all ``warning``: different qubit
    counts, different row spaces, or a generator sign mismatch. ``skipped``
    when either input has an anticommuting generator pair or generates -I
    (a product of generators equal to -I, as in ``XX, ZZ, YY``): neither is a
    stabilizer group, so equality is not defined; the skip message names the
    -I product.

    Completeness argument (not labelled PROVEN): row-space equality is decided
    exactly by reducing every generator against the other's echelon basis, and
    generator signs are compared via exact ``stim.PauliString`` multiplication.

    Property: n_a = n_b and ⟨S_a⟩ = ⟨S_b⟩ as signed Pauli groups.

    Unsupported behavior / scope: compares two supplied final code artifacts
    with the same qubit labels; qubit relabelling (permutation equivalence) and
    local-Clifford equivalence are not covered, and a pass does not certify
    that a construction or compiler preserved the group.
    """
    name = "stabilizer_equality"
    rule_id = CODE_RULE_IDS[name]
    if a.n != b.n:
        return PropertyResult(
            name=name,
            rule_id=rule_id,
            passed=False,
            severity="warning",
            message=f"Different qubit counts: n = {a.n} vs n = {b.n}",
            counter_example=f"n_a = {a.n}, n_b = {b.n}",
            counter_example_data={
                "rule_id": rule_id,
                "reason": "qubit_count",
                "n_a": a.n,
                "n_b": b.n,
                "row_space_equal": False,
            },
        )
    n = a.n
    for label, code in (("a", a), ("b", b)):
        commutation = check_stabilizer_commutativity(code)
        data = commutation.counter_example_data or {}
        if data.get("num_anticommuting_pairs", 0):
            return _skip(
                name,
                "warning",
                f"skipped: input {label} has non-commuting generators; "
                "stabilizer group equality is defined only for abelian inputs",
            )
    for label, code in (("a", a), ("b", b)):
        has_minus_identity, why = _minus_identity_in_group(code.stabilizers, n)
        if has_minus_identity:
            return _skip(
                name,
                "warning",
                f"skipped: input {label} generates -I ({why}); a group containing "
                "-I is not a stabilizer group, so group equality is not defined",
            )
    an = _analyse(a.stabilizers, n)
    bn = _analyse(b.stabilizers, n)
    not_in_a = [j for j, v in enumerate(bn.vecs) if an.echelon.reduce(v)[0] != 0]
    not_in_b = [i for i, v in enumerate(an.vecs) if bn.echelon.reduce(v)[0] != 0]
    if not_in_a or not_in_b:
        lines = [
            f"b.S[{j}] = {b.stabilizers[j]} is not in <a.S> (even up to sign)"
            for j in not_in_a[:_MAX_SHOWN]
        ] + [
            f"a.S[{i}] = {a.stabilizers[i]} is not in <b.S> (even up to sign)"
            for i in not_in_b[:_MAX_SHOWN]
        ]
        return PropertyResult(
            name=name,
            rule_id=rule_id,
            passed=False,
            severity="warning",
            message=(
                f"Row spaces differ (rank {an.rank} vs {bn.rank}): "
                f"{len(not_in_a)} generator(s) of b outside <a>, "
                f"{len(not_in_b)} of a outside <b>"
            ),
            counter_example="\n".join(lines),
            counter_example_data={
                "rule_id": rule_id,
                "reason": "row_space",
                "row_space_equal": False,
                "rank_a": an.rank,
                "rank_b": bn.rank,
                "b_not_in_a": [
                    {"index": j, "pauli": str(b.stabilizers[j])}
                    for j in not_in_a[:_MAX_SHOWN]
                ],
                "a_not_in_b": [
                    {"index": i, "pauli": str(a.stabilizers[i])}
                    for i in not_in_b[:_MAX_SHOWN]
                ],
            },
        )
    mismatches: list[dict] = []
    for j, v in enumerate(bn.vecs):
        _, combo = an.echelon.reduce(v)
        idx = _bits(combo)
        prod = _product(a.stabilizers, idx, n)
        if prod.sign != b.stabilizers[j].sign:
            mismatches.append(
                {
                    "b_index": j,
                    "b_pauli": str(b.stabilizers[j]),
                    "a_product_of": idx,
                    "a_product": str(prod),
                }
            )
    if mismatches:
        lines = [
            f"b.S[{m['b_index']}] = {m['b_pauli']} but the product of a's "
            f"generators {m['a_product_of'][:_MAX_SHOWN]} is {m['a_product']}"
            for m in mismatches[:_MAX_SHOWN]
        ]
        return PropertyResult(
            name=name,
            rule_id=rule_id,
            passed=False,
            severity="warning",
            message=(
                f"Same row space but different groups: {len(mismatches)} "
                "generator sign(s) disagree (different stabilizer states/cosets)"
            ),
            counter_example="\n".join(lines),
            counter_example_data={
                "rule_id": rule_id,
                "reason": "sign",
                "row_space_equal": True,
                "num_sign_mismatches": len(mismatches),
                "sign_mismatches": mismatches[:_MAX_SHOWN],
            },
        )
    return PropertyResult(
        name=name,
        rule_id=rule_id,
        passed=True,
        severity="warning",
        message=(
            f"Same stabilizer group (rank {an.rank}; "
            f"{len(a.stabilizers)} vs {len(b.stabilizers)} generators)"
        ),
    )


stabilizer_equality = check_stabilizer_equality

__all__ = ["check_stabilizer_equality", "stabilizer_equality"]
