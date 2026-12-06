"""Algebraic checks of one static stabilizer code, and their registry.

Each check takes a :class:`~emlint.codes.model.CodeModel` and is an exact GF(2)
computation over the helpers of ``model``. ``CODE_CHECKS`` is the registry
that :func:`emlint.codes.check_code` runs; the pairwise check of two codes is
in ``equiv``.
"""

from __future__ import annotations

from collections.abc import Callable

from emlint.report import PropertyResult, Severity

from .model import (
    _MAX_SHOWN,
    CodeModel,
    _analyse,
    _anti,
    _anti_qubits,
    _anticommuting_pairs,
    _bits,
    _fmt_combo,
    _product,
    _sign_str,
    _vec,
)

CodeCheckFn = Callable[[CodeModel], PropertyResult]

CODE_RULE_IDS: dict[str, str] = {
    "redundant_stabilizers": "QEC001",
    "stabilizer_commutativity": "QEC002",
    "logical_dimension_corank": "QEC003",
    "logical_anticommutativity": "QEC004",
    "logical_synthesis": "QEC005",
    "stabilizer_equality": "QEC006",
}

# Every code check is an exact GF(2) computation (each carries a completeness
# argument in its docstring), so a severity override may upgrade any of them
# to ``error`` (emlint.profiles.validate_severity_override).
DETERMINISTIC_CODE_CHECKS: frozenset[str] = frozenset(CODE_RULE_IDS)


def _skip(name: str, severity: Severity, message: str) -> PropertyResult:
    return PropertyResult(
        name=name,
        rule_id=CODE_RULE_IDS[name],
        passed=False,
        severity=severity,
        status="skipped",
        message=message,
    )


def check_redundant_stabilizers(code: CodeModel) -> PropertyResult:
    """No dependency among the generators multiplies to -I; redundancy is info.

    Metric moved: degeneracy / redundancy count (rank deficit of the generator
    matrix, reported at info); a -I dependency leaves no code space at all

    A dependency (a non-empty set of generators whose product is the identity up
    to sign) is designed redundancy when its product is +I, as in the toric and
    bivariate-bicycle codes: the result fails at ``info`` (exit-neutral) with
    the rank and the dependencies. A dependency whose product is not +I (-I, or
    an imaginary phase for anticommuting generators) means -I is in the
    generated group, which stabilizes no state: the result fails at ``error``.
    Independent generators pass.

    Completeness argument (not labelled PROVEN): Gaussian elimination over
    GF(2) is exact; rank H < |S| iff a non-empty GF(2) combination of rows is
    the zero vector. Every generator is inserted, so no dependency is missed,
    and each reported dependency is an explicit witness with its product sign.

    Property: rank H = |S|, else every dependency of a GF(2) basis of the
    generator dependencies multiplies to +I (``info``), else ``error``; for
    commuting generators the latter is equivalent to -I ∉ ⟨S⟩.

    Unsupported behavior / scope: meaningful on a supplied static stabilizer
    code (its generator list); not a claim about how the code was built, its
    distance, or any circuit or DEM derived from it. Anticommuting generators
    are diagnosed by ``stabilizer_commutativity``, not here.
    """
    name = "redundant_stabilizers"
    n = code.n
    a = _analyse(code.stabilizers, n)
    m = len(code.stabilizers)
    if not a.dependencies:
        return PropertyResult(
            name=name,
            rule_id=CODE_RULE_IDS[name],
            passed=True,
            severity="error",
            message=f"rank H = |S| = {m}: generators are independent",
        )
    entries: list[dict] = []
    for i, combo in a.dependencies:
        others = [j for j in _bits(combo) if j != i]
        prod = _product(code.stabilizers, _bits(combo), n)
        entries.append(
            {
                "generator": i,
                "pauli": str(code.stabilizers[i]),
                "identity": a.vecs[i] == 0,
                "product_of": others,
                "dependency_product_sign": _sign_str(prod),
            }
        )
    consistent = all(e["dependency_product_sign"] == "+" for e in entries)
    minus = [e for e in entries if e["dependency_product_sign"] != "+"]
    lines = []
    for e in entries[:_MAX_SHOWN]:
        if e["identity"]:
            lines.append(f"S[{e['generator']}] = {e['pauli']} is the identity")
        else:
            lines.append(
                f"S[{e['generator']}] = {_fmt_combo(e['product_of'])} up to phase "
                f"(dependency product {e['dependency_product_sign']}I)"
            )
    if len(entries) > _MAX_SHOWN:
        lines.append(f"... and {len(entries) - _MAX_SHOWN} more dependencies")
    return PropertyResult(
        name=name,
        rule_id=CODE_RULE_IDS[name],
        passed=False,
        severity="info" if consistent else "error",
        message=(
            f"-I is in the generated group: {len(minus)} dependency product(s) "
            f"are not +I (rank H = {a.rank} < |S| = {m})"
            if not consistent
            else f"rank H = {a.rank} < |S| = {m}: {len(entries)} generator(s) are "
            "products of others, all sign-consistent (+I): redundancy, not a "
            "contradiction"
        ),
        counter_example="\n".join(lines),
        counter_example_data={
            "rule_id": CODE_RULE_IDS[name],
            "num_generators": m,
            "rank": a.rank,
            "num_dependencies": len(entries),
            "sign_consistent": consistent,
            "minus_identity_dependencies": [e["generator"] for e in minus],
            "dependencies": entries[:_MAX_SHOWN],
        },
    )


def check_stabilizer_commutativity(code: CodeModel) -> PropertyResult:
    """All supplied generators pairwise commute and no dependency product is -I.

    Metric moved: rate k/n (a non-commuting or -I-containing generator set
    stabilizes no state, so no logical dimension is defined)

    Pairwise commutation alone is insufficient: {XX, ZZ, YY} commutes pairwise
    but generates -I. An anticommuting pair fails at ``error`` naming the pair
    and the qubits where it anticommutes; with no such pair, a dependency
    product with a sign other than +1 fails at ``error`` (sub-finding
    ``minus_identity``). Sign-consistent redundancy passes. The logical checks
    and ``logical_dimension_corank`` are skipped when this check fails.

    Completeness argument (not labelled PROVEN): every unordered pair is
    tested with the exact symplectic inner product, and every GF(2) dependency
    among commuting generators is multiplied with exact sign tracking, so no
    non-abelian pair or -I-generating dependency can pass.

    Property: ∀i < j, [S_i, S_j] = 0, and -I ∉ ⟨S⟩.

    Unsupported behavior / scope: meaningful on a supplied static stabilizer
    code (its generator list); not a claim about how the code was built, its
    distance, or any circuit or DEM derived from it.
    """
    name = "stabilizer_commutativity"
    n = code.n
    vecs = tuple(_vec(p, n) for p in code.stabilizers)
    pairs = _anticommuting_pairs(vecs, n)
    if not pairs:
        a = _analyse(code.stabilizers, n)
        minus: list[tuple[int, list[int], str]] = []
        for i, combo in a.dependencies:
            prod = _product(code.stabilizers, _bits(combo), n)
            if prod.sign != 1:
                minus.append((i, _bits(combo), _sign_str(prod)))
        if minus:
            lines = [
                f"{_fmt_combo(product_of)} = {sign}I"
                for _generator, product_of, sign in minus[:_MAX_SHOWN]
            ]
            if len(minus) > _MAX_SHOWN:
                lines.append(f"... and {len(minus) - _MAX_SHOWN} more products")
            return PropertyResult(
                name=name,
                rule_id=CODE_RULE_IDS[name],
                passed=False,
                severity="error",
                message=(
                    f"The {len(vecs)} generators pairwise commute, but "
                    f"{len(minus)} product(s) of generators equal -I: the "
                    "generated group contains -I and stabilizes no state"
                ),
                counter_example="\n".join(lines),
                counter_example_data={
                    "rule_id": CODE_RULE_IDS[name],
                    "num_anticommuting_pairs": 0,
                    "sub_finding": "minus_identity",
                    "minus_identity_products": [
                        {
                            "generator": generator,
                            "product_of": product_of,
                            "dependency_product_sign": sign,
                        }
                        for generator, product_of, sign in minus[:_MAX_SHOWN]
                    ],
                },
            )
        return PropertyResult(
            name=name,
            rule_id=CODE_RULE_IDS[name],
            passed=True,
            severity="error",
            message=(
                f"All {len(vecs)} stabilizer generators pairwise commute and no "
                "product of them equals -I"
            ),
        )
    data_pairs = []
    lines = []
    for i, j in pairs[:_MAX_SHOWN]:
        q = _anti_qubits(vecs[i], vecs[j], n)
        data_pairs.append(
            {
                "i": i,
                "j": j,
                "S_i": str(code.stabilizers[i]),
                "S_j": str(code.stabilizers[j]),
                "anticommuting_qubits": q,
            }
        )
        lines.append(
            f"S[{i}] = {code.stabilizers[i]} and S[{j}] = {code.stabilizers[j]} "
            f"anticommute (locally anticommuting on qubits {q})"
        )
    if len(pairs) > _MAX_SHOWN:
        lines.append(f"... and {len(pairs) - _MAX_SHOWN} more pairs")
    return PropertyResult(
        name=name,
        rule_id=CODE_RULE_IDS[name],
        passed=False,
        severity="error",
        message=(
            f"{len(pairs)} anticommuting generator pair(s): the generated group "
            "contains -I and stabilizes no state"
        ),
        counter_example="\n".join(lines),
        counter_example_data={
            "rule_id": CODE_RULE_IDS[name],
            "num_anticommuting_pairs": len(pairs),
            "pairs": data_pairs,
        },
    )


def check_logical_dimension_corank(code: CodeModel) -> PropertyResult:
    """``k_computed := n - rank S`` (symplectic) matches ``k_claimed``.

    Metric moved: rate k/n (a wrong claimed k)

    An over- or under-claimed number of logical qubits fails at ``error``. A
    generator set with no non-identity generator (empty, or identity rows
    only) fails whenever logicals are claimed (``k_claimed > 0`` or any
    logical operator supplied), even though ``n - 0 = n`` would match: no code
    protects them. ``skipped`` when no ``k_claimed`` is supplied or when
    ``stabilizer_commutativity`` fails (``n - rank S`` is then no logical
    dimension).

    Completeness argument (not labelled PROVEN): exact GF(2) elimination
    determines ``rank S``; gated on ``stabilizer_commutativity`` so ``n - rank S``
    is only evaluated on valid abelian groups without ``-I``.

    Property: n - rank S = k_claimed, and rank S > 0 whenever k_claimed > 0 or
    a logical operator is supplied.

    Unsupported behavior / scope: meaningful on a supplied static stabilizer
    code with a claimed k; a deliberately trivial code (``[[n, n, 1]]``) with
    claimed logicals fails by design. Not a claim about the code's distance or
    construction.
    """
    name = "logical_dimension_corank"
    if code.k_claimed is None:
        return _skip(
            name, "error", "No k_claimed supplied: no dimension claim to check"
        )
    gate = check_stabilizer_commutativity(code)
    if not gate.passed:
        return _skip(
            name,
            "error",
            f"stabilizer_commutativity failed ({gate.message}); n - rank S is a "
            "logical dimension only for a commuting generator set without -I",
        )
    n = code.n
    a = _analyse(code.stabilizers, n)
    k_computed = n - a.rank
    trivial = a.rank == 0
    claims_logicals = code.k_claimed > 0 or bool(code.logical_x or code.logical_z)
    if trivial and claims_logicals:
        identity_rows = list(range(len(code.stabilizers)))
        what = (
            "the generator set is empty"
            if not code.stabilizers
            else f"every generator is the identity (rows {identity_rows[:_MAX_SHOWN]})"
        )
        return PropertyResult(
            name=name,
            rule_id=CODE_RULE_IDS[name],
            passed=False,
            severity="error",
            message=(
                f"No stabilizer: {what}, so rank S = 0 and the {code.k_claimed} "
                "claimed logical qubit(s) are not protected by any code"
            ),
            counter_example=(
                f"n = {n}, |S| = {len(code.stabilizers)}, rank S = 0, "
                f"k_claimed = {code.k_claimed}; {what}"
            ),
            counter_example_data={
                "rule_id": CODE_RULE_IDS[name],
                "n": n,
                "num_generators": len(code.stabilizers),
                "rank": 0,
                "k_computed": k_computed,
                "k_claimed": code.k_claimed,
                "identity_generators": identity_rows[:_MAX_SHOWN],
                "num_logical_x": len(code.logical_x),
                "num_logical_z": len(code.logical_z),
            },
        )
    dependent = [i for i, _ in a.dependencies]
    if k_computed == code.k_claimed:
        return PropertyResult(
            name=name,
            rule_id=CODE_RULE_IDS[name],
            passed=True,
            severity="error",
            message=(
                f"k_computed = n - rank S = {n} - {a.rank} = {k_computed} "
                f"= k_claimed ({len(code.stabilizers)} generators)"
            ),
        )
    ce = (
        f"n = {n}, |S| = {len(code.stabilizers)}, rank S = {a.rank}, "
        f"k_computed = {k_computed}, k_claimed = {code.k_claimed}"
    )
    if dependent:
        ce += f"; dependent generators: {dependent[:_MAX_SHOWN]}"
    if not code.stabilizers:
        ce += "; the empty set has rank 0"
    return PropertyResult(
        name=name,
        rule_id=CODE_RULE_IDS[name],
        passed=False,
        severity="error",
        message=(
            f"Dimension mismatch: k_computed = n - rank S = {n} - {a.rank} = "
            f"{k_computed}, but k_claimed = {code.k_claimed}. The claimed number of "
            "logical qubits disagrees with the generators, so checks and tools "
            "that trust k_claimed work on the wrong code space."
        ),
        counter_example=ce,
        hint=(
            "Hypothesis: k_claimed is wrong, or a generator is missing, or a "
            "listed generator is a product of others"
            + (f" (dependent generators {dependent[:_MAX_SHOWN]})" if dependent else "")
            + "; fix the claim or the generator list."
        ),
        counter_example_data={
            "rule_id": CODE_RULE_IDS[name],
            "n": n,
            "num_generators": len(code.stabilizers),
            "rank": a.rank,
            "k_computed": k_computed,
            "k_claimed": code.k_claimed,
            "dependent_generators": dependent[:_MAX_SHOWN],
            "num_logical_x": len(code.logical_x),
            "num_logical_z": len(code.logical_z),
        },
    )


def check_logical_anticommutativity(code: CodeModel) -> PropertyResult:
    """The supplied logicals obey the canonical relations on a complete basis.

    Metric moved: rate k/n (the supplied logical basis does not realize
    k_computed canonical logical qubits)

    The full canonical relations are checked, not only X-Z pairs: checking
    only {X̄_i, Z̄_j} = 2δ_ij would pass X̄ = (X0, X1 Z0), Z̄ = (Z0, Z1),
    whose two logical X anticommute. A basis whose size is not ``k_computed``
    X and ``k_computed`` Z fails, as does any violated relation (``error``).
    No logicals with ``k_computed = 0`` passes; ``skipped`` when no logicals
    are supplied but ``k_computed > 0``, or when ``stabilizer_commutativity``
    fails. Membership in N(S) and independence modulo S are
    ``logical_synthesis``'s concern.

    Completeness argument (not labelled PROVEN): every one of the
    ``(2k)(2k-1)/2`` pairs is tested with the exact symplectic inner product;
    missing bases with ``k_computed > 0`` return ``skipped`` (never a pass),
    and partial/over-full bases fail.

    Property: |X̄| = |Z̄| = k_computed, X̄_i and Z̄_j anticommute iff i = j,
    and [X̄_i, X̄_j] = [Z̄_i, Z̄_j] = 0 for all i ≠ j.

    Unsupported behavior / scope: meaningful on a supplied static stabilizer
    code with its logical operators; not a claim about logical operator
    weight, the code's distance, or its construction.
    """
    name = "logical_anticommutativity"
    gate = check_stabilizer_commutativity(code)
    if not gate.passed:
        return _skip(
            name,
            "error",
            f"stabilizer_commutativity failed ({gate.message}); logical operators "
            "are only defined for a commuting generator set without -I",
        )
    n = code.n
    a = _analyse(code.stabilizers, n)
    k = n - a.rank
    nx, nz = len(code.logical_x), len(code.logical_z)
    if nx == 0 and nz == 0:
        if k == 0:
            return PropertyResult(
                name=name,
                rule_id=CODE_RULE_IDS[name],
                passed=True,
                severity="error",
                message="k_computed = 0 and no logicals supplied: nothing to pair",
            )
        return _skip(
            name,
            "error",
            f"No logical operators supplied but k_computed = {k}: a complete "
            "logical X/Z basis is required (never a pass)",
        )
    if nx != k or nz != k:
        return PropertyResult(
            name=name,
            rule_id=CODE_RULE_IDS[name],
            passed=False,
            severity="error",
            message=(
                f"Incomplete or over-full logical basis: {nx} X and {nz} Z "
                f"logicals supplied, k_computed = {k}"
            ),
            counter_example=(
                f"supplied {nx} logical X and {nz} logical Z; a complete basis "
                f"has exactly k_computed = n - rank S = {n} - {a.rank} = {k} of each"
            ),
            counter_example_data={
                "rule_id": CODE_RULE_IDS[name],
                "reason": "basis_size",
                "num_logical_x": nx,
                "num_logical_z": nz,
                "k_computed": k,
                "k_claimed": code.k_claimed,
            },
        )
    ops = [("X", i, p) for i, p in enumerate(code.logical_x)] + [
        ("Z", i, p) for i, p in enumerate(code.logical_z)
    ]
    vecs = [_vec(p, n) for _, _, p in ops]
    violations = []
    for s in range(len(ops)):
        for t in range(s + 1, len(ops)):
            ts, i, _ = ops[s]
            tt, j, _ = ops[t]
            want = 1 if (ts != tt and i == j) else 0
            got = _anti(vecs[s], vecs[t], n)
            if got != want:
                violations.append(
                    {
                        "first": f"{ts}{i}",
                        "second": f"{tt}{j}",
                        "first_pauli": str(ops[s][2]),
                        "second_pauli": str(ops[t][2]),
                        "expected": "anticommute" if want else "commute",
                        "kind": (
                            "conjugate_pair_commutes"
                            if want
                            else ("cross_pair" if ts != tt else f"{ts}{ts}_pair")
                        ),
                    }
                )
    if not violations:
        return PropertyResult(
            name=name,
            rule_id=CODE_RULE_IDS[name],
            passed=True,
            severity="error",
            message=f"{k} logical pair(s) satisfy the canonical relations",
        )
    lines = [
        f"{v['first']} = {v['first_pauli']} and {v['second']} = "
        f"{v['second_pauli']} should {v['expected']}"
        for v in violations[:_MAX_SHOWN]
    ]
    if len(violations) > _MAX_SHOWN:
        lines.append(f"... and {len(violations) - _MAX_SHOWN} more")
    return PropertyResult(
        name=name,
        rule_id=CODE_RULE_IDS[name],
        passed=False,
        severity="error",
        message=f"{len(violations)} logical commutation relation(s) violated",
        counter_example="\n".join(lines),
        counter_example_data={
            "rule_id": CODE_RULE_IDS[name],
            "reason": "relations",
            "num_violations": len(violations),
            "violations": violations[:_MAX_SHOWN],
        },
    )


def check_logical_synthesis(code: CodeModel) -> PropertyResult:
    """The supplied logicals are a basis of N(S)/S.

    Metric moved: rate k/n (the supplied logicals do not span the
    k_computed-dimensional logical space)

    Fails at ``error`` on any of: a basis size other than ``k_computed`` X and
    Z logicals, a logical outside the normalizer N(S), a logical inside the
    stabilizer group (group membership, not generator-list membership), or a
    logical dependent on the others modulo S. It uses ``k_computed`` and does
    not short-circuit on a mismatch with ``k_claimed`` (that is
    ``logical_dimension_corank``'s finding). No logicals with
    ``k_computed = 0`` passes; ``skipped`` when no logicals are supplied but
    ``k_computed > 0``, or when ``stabilizer_commutativity`` fails.

    Completeness argument (not labelled PROVEN): gated on
    ``stabilizer_commutativity``; normalizer membership, stabilizer-group
    membership, and independence modulo S are exact GF(2) computations, so 2k
    independent normalizer elements modulo S span N(S)/S.

    Property: |X̄| = |Z̄| = k_computed, every supplied logical L ∈ N(S) \\ S,
    and the supplied logicals are linearly independent modulo S.

    Unsupported behavior / scope: meaningful on a supplied static stabilizer
    code with its logical operators; does not check the canonical commutation
    relations (``logical_anticommutativity``), logical weight, or distance.
    """
    name = "logical_synthesis"
    gate = check_stabilizer_commutativity(code)
    if not gate.passed:
        return _skip(
            name,
            "error",
            f"stabilizer_commutativity failed ({gate.message}); the logical basis "
            "is only defined for a commuting generator set without -I",
        )
    n = code.n
    a = _analyse(code.stabilizers, n)
    k = n - a.rank
    ops = [(f"X{i}", p) for i, p in enumerate(code.logical_x)] + [
        (f"Z{i}", p) for i, p in enumerate(code.logical_z)
    ]
    nx, nz = len(code.logical_x), len(code.logical_z)
    if not ops:
        if k == 0:
            return PropertyResult(
                name=name,
                rule_id=CODE_RULE_IDS[name],
                passed=True,
                severity="error",
                message="k_computed = 0 and no logicals supplied: vacuous",
            )
        return _skip(
            name,
            "error",
            f"No logical operators supplied but k_computed = {k}",
        )
    problems: list[dict] = []
    if nx != k or nz != k:
        problems.append(
            {
                "reason": "basis_size",
                "detail": (
                    f"{nx} X and {nz} Z logicals supplied; N(S)/S has dimension "
                    f"2*k_computed = 2*({n} - {a.rank}) = {2 * k}"
                ),
            }
        )
    ext = a.echelon.copy()
    m = len(code.stabilizers)
    for t, (label, p) in enumerate(ops):
        v = _vec(p, n)
        bad = [i for i, g in enumerate(a.vecs) if _anti(v, g, n)]
        if bad:
            problems.append(
                {
                    "reason": "not_in_normalizer",
                    "logical": label,
                    "pauli": str(p),
                    "anticommuting_generators": bad[:_MAX_SHOWN],
                    "detail": f"{label} = {p} anticommutes with S{bad[:_MAX_SHOWN]}",
                }
            )
        r, combo = a.echelon.reduce(v)
        if r == 0:
            idx = _bits(combo)
            problems.append(
                {
                    "reason": "in_stabilizer_group",
                    "logical": label,
                    "pauli": str(p),
                    "product_of": idx,
                    "detail": f"{label} = {p} equals {_fmt_combo(idx)} up to phase",
                }
            )
            continue
        independent, dep = ext.add(v, 1 << (m + t))
        if not independent:
            others = [ops[b - m][0] for b in _bits(dep) if b >= m and b != m + t]
            gens = [b for b in _bits(dep) if b < m]
            problems.append(
                {
                    "reason": "dependent_mod_stabilizers",
                    "logical": label,
                    "pauli": str(p),
                    "dependent_on_logicals": others,
                    "times_generators": gens,
                    "detail": (
                        f"{label} = {p} is the product of {others} times stabilizers"
                    ),
                }
            )
    if not problems:
        return PropertyResult(
            name=name,
            rule_id=CODE_RULE_IDS[name],
            passed=True,
            severity="error",
            message=(
                f"{2 * k} supplied logicals form a basis of N(S)/S "
                f"(k_computed = {k})"
            ),
        )
    lines = [pr["detail"] for pr in problems[:_MAX_SHOWN]]
    if len(problems) > _MAX_SHOWN:
        lines.append(f"... and {len(problems) - _MAX_SHOWN} more")
    return PropertyResult(
        name=name,
        rule_id=CODE_RULE_IDS[name],
        passed=False,
        severity="error",
        message=(
            f"Supplied logicals are not a basis of N(S)/S: {len(problems)} "
            f"problem(s) (k_computed = {k})"
        ),
        counter_example="\n".join(lines),
        counter_example_data={
            "rule_id": CODE_RULE_IDS[name],
            "k_computed": k,
            "k_claimed": code.k_claimed,
            "num_problems": len(problems),
            "problems": problems[:_MAX_SHOWN],
        },
    )


CODE_CHECKS: dict[str, CodeCheckFn] = {
    "redundant_stabilizers": check_redundant_stabilizers,
    "stabilizer_commutativity": check_stabilizer_commutativity,
    "logical_dimension_corank": check_logical_dimension_corank,
    "logical_anticommutativity": check_logical_anticommutativity,
    "logical_synthesis": check_logical_synthesis,
}

DEFAULT_CODE_CHECKS: tuple[str, ...] = tuple(CODE_CHECKS)
