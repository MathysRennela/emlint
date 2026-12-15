"""Golden positive controls for the code layer (emlint.codes).

Known-good codes: the rotated surface code, the Steane code and the toric
code. Every shipped code-layer check must pass on them, and the computed
number of logical qubits ``k_computed = n - rank S`` must equal the known
value.

The fixtures are built with stim only. Each fixture is validated independently
of emlint with stim's tableau construction before emlint's verdicts are
trusted.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

import pytest
import stim

from emlint.codes import (
    CODE_CHECKS,
    CODE_RULE_IDS,
    CodeModel,
    check_code,
    check_logical_dimension_corank,
    from_pauli_strings,
)
from emlint.codes.equiv import check_stabilizer_equality
from helpers import assert_failed


def _pauli(n: int, qubits: Iterable[int], kind: str) -> stim.PauliString:
    chars = ["_"] * n
    for q in qubits:
        chars[q] = kind
    return stim.PauliString("".join(chars))


def rotated_surface_code(d: int) -> CodeModel:
    """Rotated surface code [[d^2, 1, d]]: data qubit (r, c) is index r*d + c.

    Face (i, j) has corners (i..i+1, j..j+1); bulk faces alternate X/Z, X-type
    weight-2 faces sit on the top and bottom boundaries, Z-type on the left and
    right. Logical X runs down column 0, logical Z along row 0.
    """
    n = d * d
    stabs: list[stim.PauliString] = []
    for i in range(-1, d):
        for j in range(-1, d):
            kind = "X" if (i + j) % 2 == 0 else "Z"
            bulk = 0 <= i < d - 1 and 0 <= j < d - 1
            top_bottom = i in (-1, d - 1) and 0 <= j <= d - 2 and kind == "X"
            left_right = j in (-1, d - 1) and 0 <= i <= d - 2 and kind == "Z"
            if not (bulk or top_bottom or left_right):
                continue
            corners = [
                r * d + c
                for r in (i, i + 1)
                for c in (j, j + 1)
                if 0 <= r < d and 0 <= c < d
            ]
            stabs.append(_pauli(n, corners, kind))
    assert len(stabs) == n - 1
    return from_pauli_strings(
        n,
        stabs,
        [_pauli(n, (r * d for r in range(d)), "X")],
        [_pauli(n, range(d), "Z")],
        k_claimed=1,
        d_claimed=d,
    )


_HAMMING_ROWS = ((3, 4, 5, 6), (1, 2, 5, 6), (0, 2, 4, 6))


def steane_code() -> CodeModel:
    """Steane [[7, 1, 3]] code from the [7, 4] Hamming parity checks."""
    n = 7
    stabs = [_pauli(n, r, "X") for r in _HAMMING_ROWS]
    stabs += [_pauli(n, r, "Z") for r in _HAMMING_ROWS]
    return from_pauli_strings(
        n,
        stabs,
        [_pauli(n, range(n), "X")],
        [_pauli(n, range(n), "Z")],
        k_claimed=1,
        d_claimed=3,
    )


def toric_code(L: int, *, minimal: bool = False) -> CodeModel:
    """Toric code [[2L^2, 2, L]] with every star and plaquette.

    The full set has two dependencies by design (product of all stars, product
    of all plaquettes). ``minimal=True`` drops the last star and the last
    plaquette, leaving an independent generating set of the same group.
    """
    n = 2 * L * L

    def h(i: int, j: int) -> int:
        return (i % L) * L + (j % L)

    def v(i: int, j: int) -> int:
        return L * L + (i % L) * L + (j % L)

    cells = [(i, j) for i in range(L) for j in range(L)]
    stars = [
        _pauli(n, (h(i, j), h(i, j - 1), v(i, j), v(i - 1, j)), "X") for i, j in cells
    ]
    plaqs = [
        _pauli(n, (h(i, j), h(i + 1, j), v(i, j), v(i, j + 1)), "Z") for i, j in cells
    ]
    if minimal:
        stars, plaqs = stars[:-1], plaqs[:-1]
    return from_pauli_strings(
        n,
        stars + plaqs,
        [
            _pauli(n, (h(i, 0) for i in range(L)), "X"),
            _pauli(n, (v(0, j) for j in range(L)), "X"),
        ],
        [
            _pauli(n, (h(0, j) for j in range(L)), "Z"),
            _pauli(n, (v(i, 0) for i in range(L)), "Z"),
        ],
        k_claimed=2,
        d_claimed=L,
    )


# (label, builder, known k, generators are independent)
CONTROLS: list[tuple[str, Callable[[], CodeModel], int, bool]] = [
    ("rotated_surface_d3", lambda: rotated_surface_code(3), 1, True),
    ("rotated_surface_d5", lambda: rotated_surface_code(5), 1, True),
    ("steane", steane_code, 1, True),
    ("toric_L3_minimal", lambda: toric_code(3, minimal=True), 2, True),
    ("toric_L4_minimal", lambda: toric_code(4, minimal=True), 2, True),
    ("toric_L3_full", lambda: toric_code(3), 2, False),
]
_IDS = [row[0] for row in CONTROLS]


@pytest.mark.parametrize(
    ("label", "build", "k_known", "independent"), CONTROLS, ids=_IDS
)
def test_fixture_is_valid_by_stim(
    label: str, build: Callable[[], CodeModel], k_known: int, independent: bool
) -> None:
    """Independent oracle: stim accepts the group and the logical relations."""
    code = build()
    assert len(code.logical_x) == len(code.logical_z) == k_known
    # Raises if generators anticommute, are contradictory (-I), or, with
    # allow_redundant=False, dependent.
    stim.Tableau.from_stabilizers(
        list(code.stabilizers),
        allow_redundant=not independent,
        allow_underconstrained=True,
    )
    for i, lx in enumerate(code.logical_x):
        for j, lz in enumerate(code.logical_z):
            assert lx.commutes(lz) == (i != j), (label, i, j)
        for p in code.stabilizers:
            assert lx.commutes(p), label
    for lz in code.logical_z:
        for p in code.stabilizers:
            assert lz.commutes(p), label


@pytest.mark.parametrize(
    ("label", "build", "k_known", "independent"), CONTROLS, ids=_IDS
)
def test_every_shipped_check_passes_on_positive_controls(
    label: str, build: Callable[[], CodeModel], k_known: int, independent: bool
) -> None:
    report = check_code(build())
    by_name = {r.name: r for r in report.results}
    assert set(by_name) == set(CODE_CHECKS), label
    assert not report.has_errors(), label
    for name, res in by_name.items():
        assert res.rule_id == CODE_RULE_IDS[name]
        assert res.status == "verdict", (label, name, res.message)
        if not independent and name == "redundant_stabilizers":
            # Designed redundancy (toric stars and plaquettes) is reported at
            # info, never error, and names exactly the two dependencies.
            failed = assert_failed(res)
            assert res.severity == "info", label
            data = failed.counter_example_data
            assert data["num_dependencies"] == 2, label
            assert data["rank"] == data["num_generators"] - 2, label
            assert data["sign_consistent"] is True, label
            continue
        assert res.passed, (label, name, res.message)
        assert res.severity == "error", (label, name)
        assert res.counter_example is None, (label, name)
    if independent:
        assert report.all_passed(), label


@pytest.mark.parametrize(
    ("label", "build", "k_known", "independent"), CONTROLS, ids=_IDS
)
def test_computed_k_matches_known_value(
    label: str, build: Callable[[], CodeModel], k_known: int, independent: bool
) -> None:
    """``k_computed`` equals the known k: the claim passes, both neighbours fail."""
    code = build()
    assert check_logical_dimension_corank(code).passed, label
    for wrong in (k_known - 1, k_known + 1):
        res = check_logical_dimension_corank(
            from_pauli_strings(
                code.n,
                code.stabilizers,
                code.logical_x,
                code.logical_z,
                k_claimed=wrong,
            )
        )
        failed = assert_failed(res)
        assert failed.counter_example_data["k_computed"] == k_known, (label, wrong)
        assert failed.counter_example_data["k_claimed"] == wrong, (label, wrong)
        assert failed.counter_example_data["rank"] == code.n - k_known, label


def test_toric_full_and_minimal_generate_the_same_group() -> None:
    for L in (3, 4):
        assert check_stabilizer_equality(
            toric_code(L), toric_code(L, minimal=True)
        ).passed
