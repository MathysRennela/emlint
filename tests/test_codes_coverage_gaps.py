"""Targeted tests for previously uncovered behaviours of the code layer.

Covers ``emlint/codes/frontends.py`` (strict-frontend error paths, the
PyYAML-free YAML fallback, suffix dispatch), ``emlint/codes/__init__.py``
(``check_code`` selection) and the ``_MAX_SHOWN`` truncation branches of
``emlint/codes/checks.py``. Each test asserts one observable behaviour.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from emlint.codes import (
    CODE_CHECKS,
    CODE_RULE_IDS,
    CodeModel,
    check_code,
    check_logical_anticommutativity,
    check_logical_dimension_corank,
    check_logical_synthesis,
    check_stabilizer_commutativity,
    from_file,
    from_json,
    from_pauli_strings,
    from_symplectic,
    from_yaml,
)
from emlint.codes.model import _MAX_SHOWN

# A [[2, 1]] code: stabilizer ZZ, logicals X̄ = XX, Z̄ = ZI.
_SPEC = {
    "schema_version": 1,
    "n": 2,
    "stabilizers": ["ZZ"],
    "logical_x": ["XX"],
    "logical_z": ["ZI"],
    "k_claimed": 1,
}


def _unit(n: int, q: int, p: str) -> str:
    """Weight-one Pauli string *p* on qubit *q* of *n*."""
    return "".join(p if i == q else "_" for i in range(n))


# --------------------------------------------------------------------------
# frontends.from_pauli_strings
# --------------------------------------------------------------------------


@pytest.mark.parametrize("bad_n", [-1, True, 2.0, "2"])
def test_from_pauli_strings_rejects_invalid_qubit_count(bad_n: object) -> None:
    """A negative, bool, float or str ``n`` raises before any Pauli parsing."""
    with pytest.raises(ValueError, match="n must be a non-negative integer"):
        from_pauli_strings(bad_n, ["ZZ"])  # type: ignore[arg-type]


# --------------------------------------------------------------------------
# frontends.from_symplectic
# --------------------------------------------------------------------------


def test_from_symplectic_rejects_mismatched_stabilizer_row_counts() -> None:
    """H_x and H_z with different row counts are refused, naming both counts."""
    with pytest.raises(ValueError, match=r"H_x has 2 row\(s\) while H_z has 1"):
        from_symplectic([[0, 0], [0, 0]], [[1, 1]])


def test_from_symplectic_rejects_mismatched_logical_row_counts() -> None:
    """An L_x pair whose X and Z parts have different row counts is refused."""
    with pytest.raises(ValueError, match=r"L_x_x has 1 row\(s\) while L_x_z has 0"):
        from_symplectic([[0, 0]], [[1, 1]], L_x=([[1, 1]], []))


def test_from_symplectic_rejects_signs_of_wrong_length() -> None:
    """A ``signs`` list not matching the stabilizer row count is refused."""
    with pytest.raises(ValueError, match=r"signs has 2 entry/entries, expected 1"):
        from_symplectic([[0, 0]], [[1, 1]], signs=[1, -1])


def test_from_symplectic_rejects_non_binary_z_entry() -> None:
    """A Z entry other than 0/1 is refused with its row/column position."""
    with pytest.raises(ValueError, match=r"H_z\[0\]\[1\] must be 0 or 1, got 2"):
        from_symplectic([[0, 0]], [[1, 2]])


def test_from_symplectic_applies_signs_to_generators() -> None:
    """``signs`` of +1 / -1 become the generators' Pauli signs, in order."""
    code = from_symplectic([[0, 0], [1, 1]], [[1, 1], [0, 0]], signs=[-1, 1])
    assert [str(s) for s in code.stabilizers] == ["-ZZ", "+XX"]


@pytest.mark.parametrize("bad_sign", [0, 2, True])
def test_from_symplectic_rejects_invalid_sign(bad_sign: object) -> None:
    """A sign that is not the integer +1 or -1 (including bool) is refused."""
    with pytest.raises(ValueError, match=r"signs\[0\] must be \+1 or -1"):
        from_symplectic([[0, 0]], [[1, 1]], signs=[bad_sign])  # type: ignore[list-item]


def test_from_symplectic_rejects_l_x_that_is_not_a_pair() -> None:
    """L_x must be a two-element (L_xx, L_xz) pair."""
    with pytest.raises(ValueError, match=r"L_x must be a \(L_xx, L_xz\) pair"):
        from_symplectic([[0, 0]], [[1, 1]], L_x=([[1, 1]],))  # type: ignore[arg-type]


def test_from_symplectic_rejects_l_z_that_is_not_a_pair() -> None:
    """L_z must be a two-element (L_zx, L_zz) pair."""
    with pytest.raises(ValueError, match=r"L_z must be a \(L_zx, L_zz\) pair"):
        from_symplectic(
            [[0, 0]],
            [[1, 1]],
            L_z=([[0, 0]], [[1, 0]], [[0, 0]]),  # type: ignore[arg-type]
        )


def test_from_symplectic_logical_z_only() -> None:
    """With only L_z given, logical_x stays empty and logical_z is built."""
    code = from_symplectic([[0, 0]], [[1, 1]], L_z=([[0, 0]], [[1, 0]]))
    assert code.logical_x == ()
    assert [str(p) for p in code.logical_z] == ["+Z_"]


def test_from_symplectic_logical_x_only() -> None:
    """With only L_x given, logical_z stays empty and logical_x is built."""
    code = from_symplectic([[0, 0]], [[1, 1]], L_x=([[1, 1]], [[0, 0]]))
    assert [str(p) for p in code.logical_x] == ["+XX"]
    assert code.logical_z == ()


# --------------------------------------------------------------------------
# frontends: JSON / YAML mapping validation
# --------------------------------------------------------------------------


def test_from_json_rejects_non_object_top_level() -> None:
    """A JSON array at top level is refused, naming the type found."""
    with pytest.raises(ValueError, match="must be a JSON/YAML object, got list"):
        from_json("[1, 2]")


@pytest.mark.parametrize("field", ["schema_version", "n", "stabilizers"])
def test_from_json_rejects_missing_required_field(field: str) -> None:
    """Each required field, when absent, is named in the error."""
    spec = {k: v for k, v in _SPEC.items() if k != field}
    with pytest.raises(ValueError, match=f"missing required field '{field}'"):
        from_json(json.dumps(spec))


def test_from_json_rejects_malformed_json_text() -> None:
    """Syntactically invalid JSON raises ValueError, not JSONDecodeError leakage."""
    with pytest.raises(ValueError, match="invalid JSON code spec"):
        from_json('{"schema_version": 1,')


def test_from_yaml_without_pyyaml_accepts_strict_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without PyYAML, YAML text that is also strict JSON still parses."""
    monkeypatch.setitem(sys.modules, "yaml", None)
    code = from_yaml(json.dumps(_SPEC))
    assert code.n == 2
    assert [str(s) for s in code.stabilizers] == ["+ZZ"]
    assert code.k_claimed == 1


def test_from_yaml_without_pyyaml_refuses_non_json_yaml(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without PyYAML, block-style YAML raises ImportError naming PyYAML."""
    monkeypatch.setitem(sys.modules, "yaml", None)
    with pytest.raises(ImportError, match="PyYAML is required"):
        from_yaml("schema_version: 1\nn: 1\nstabilizers: [Z]\n")


def test_from_yaml_without_pyyaml_still_rejects_duplicate_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The JSON fallback keeps the no-silent-last-wins duplicate-key guard."""
    monkeypatch.setitem(sys.modules, "yaml", None)
    with pytest.raises(ValueError, match="duplicate key 'n'"):
        from_yaml('{"schema_version": 1, "n": 1, "n": 2, "stabilizers": ["Z"]}')


@pytest.mark.parametrize("suffix", [".yaml", ".YML"])
def test_from_file_dispatches_yaml_suffix_case_insensitively(
    tmp_path: Path, suffix: str
) -> None:
    """``.yaml``/``.yml`` (any case) is parsed as YAML, not as JSON.

    Needs PyYAML for the block-style text; the dispatch itself is checked
    without it by the next test.
    """
    pytest.importorskip("yaml")
    path = tmp_path / f"code{suffix}"
    path.write_text(
        "schema_version: 1\nn: 2\nstabilizers: [ZZ]\nk_claimed: 1\n",
        encoding="utf-8",
    )
    code = from_file(path)
    assert code.n == 2
    assert [str(s) for s in code.stabilizers] == ["+ZZ"]


@pytest.mark.parametrize(
    ("suffix", "parser"),
    [(".yaml", "from_yaml"), (".YML", "from_yaml"), (".json", "from_json")],
)
def test_from_file_dispatches_on_suffix_without_pyyaml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, suffix: str, parser: str
) -> None:
    """The suffix alone picks the parser, whether or not PyYAML is installed."""
    import emlint.codes.frontends as frontends

    calls: list[str] = []
    for name in ("from_yaml", "from_json"):
        monkeypatch.setattr(
            frontends, name, lambda p, name=name: calls.append(name) or "parsed"
        )
    path = tmp_path / f"code{suffix}"
    path.write_text("{}", encoding="utf-8")
    assert frontends.from_file(path) == "parsed"
    assert calls == [parser]


def test_from_file_accepts_string_path(tmp_path: Path) -> None:
    """``from_file`` opens a path given as ``str`` (unlike ``from_json``)."""
    path = tmp_path / "code.json"
    path.write_text(json.dumps(_SPEC), encoding="utf-8")
    code = from_file(str(path))
    assert [str(p) for p in code.logical_x] == ["+XX"]


# --------------------------------------------------------------------------
# check_code selection (emlint/codes/__init__.py)
# --------------------------------------------------------------------------


def _good_code() -> CodeModel:
    return from_pauli_strings(2, ["ZZ"], ["XX"], ["ZI"], k_claimed=1)


def test_check_code_accepts_mapping_of_custom_checks() -> None:
    """A mapping runs exactly the given functions, in order."""
    fn = CODE_CHECKS["stabilizer_commutativity"]
    report = check_code(_good_code(), checks={"stabilizer_commutativity": fn})
    assert [r.name for r in report.results] == ["stabilizer_commutativity"]
    assert report.results[0].passed


def test_check_code_rejects_unknown_check_name() -> None:
    """An unknown name in a sequence selection raises KeyError naming it."""
    with pytest.raises(KeyError, match="Unknown code check 'no_such_check'"):
        check_code(_good_code(), checks=["no_such_check"])


def test_check_code_skips_disabled_checks_and_records_them() -> None:
    """A disabled check is not run and is listed in ``report.disabled_checks``."""
    report = check_code(_good_code(), disabled_checks=["logical_synthesis"])
    names = [r.name for r in report.results]
    assert "logical_synthesis" not in names
    assert set(names) == set(CODE_CHECKS) - {"logical_synthesis"}
    assert report.disabled_checks == ["logical_synthesis"]


# --------------------------------------------------------------------------
# checks.py: truncation of long witness lists (> _MAX_SHOWN)
# --------------------------------------------------------------------------


def test_commutativity_truncates_many_minus_identity_products() -> None:
    """+Z with 11 copies of -Z: 11 -I products, 10 listed plus a '... more' line."""
    extra = _MAX_SHOWN + 1
    code = from_pauli_strings(1, ["+Z"] + ["-Z"] * extra)
    result = check_stabilizer_commutativity(code)
    assert not result.passed and result.severity == "error"
    assert f"{extra} product(s) of generators equal -I" in result.message
    data = result.counter_example_data
    assert data["sub_finding"] == "minus_identity"
    assert len(data["minus_identity_products"]) == _MAX_SHOWN
    assert result.counter_example.splitlines()[-1] == "... and 1 more products"


def test_commutativity_truncates_many_anticommuting_pairs() -> None:
    """X with 11 copies of Z: 11 anticommuting pairs, 10 listed plus '... more'."""
    extra = _MAX_SHOWN + 1
    code = from_pauli_strings(1, ["X"] + ["Z"] * extra)
    result = check_stabilizer_commutativity(code)
    assert not result.passed
    assert result.message.startswith(f"{extra} anticommuting generator pair(s)")
    data = result.counter_example_data
    assert data["num_anticommuting_pairs"] == extra
    assert len(data["pairs"]) == _MAX_SHOWN
    assert {(p["i"], p["j"]) for p in data["pairs"]} <= {
        (0, j) for j in range(1, extra + 1)
    }
    assert result.counter_example.splitlines()[-1] == "... and 1 more pairs"


def test_corank_mismatch_with_empty_generator_set_notes_rank_zero() -> None:
    """n = 2, no generators, k_claimed = 0: k_computed = 2 mismatches the claim."""
    code = from_pauli_strings(2, [], k_claimed=0)
    result = check_logical_dimension_corank(code)
    assert not result.passed and result.severity == "error"
    assert "k_computed = 2" in result.counter_example
    assert "k_claimed = 0" in result.counter_example
    assert result.counter_example.endswith("; the empty set has rank 0")


def test_anticommutativity_truncates_many_violations() -> None:
    """11 qubits, X̄_i = Z̄_i = X_i: 11 conjugate pairs commute, 10 listed."""
    n = _MAX_SHOWN + 1
    xs = [_unit(n, q, "X") for q in range(n)]
    code = from_pauli_strings(n, [], xs, xs)
    result = check_logical_anticommutativity(code)
    assert not result.passed
    assert result.message == f"{n} logical commutation relation(s) violated"
    data = result.counter_example_data
    assert data["reason"] == "relations"
    assert data["num_violations"] == n
    assert len(data["violations"]) == _MAX_SHOWN
    assert all(v["kind"] == "conjugate_pair_commutes" for v in data["violations"])
    assert result.counter_example.splitlines()[-1] == "... and 1 more"


def test_synthesis_truncates_many_problems() -> None:
    """11 qubits, Z̄_i = X̄_i = X_i: each Z̄_i is dependent mod S; 10 listed."""
    n = _MAX_SHOWN + 1
    xs = [_unit(n, q, "X") for q in range(n)]
    code = from_pauli_strings(n, [], xs, xs)
    result = check_logical_synthesis(code)
    assert not result.passed
    assert f"{n} problem(s) (k_computed = {n})" in result.message
    data = result.counter_example_data
    assert data["rule_id"] == CODE_RULE_IDS["logical_synthesis"]
    assert data["num_problems"] == n
    assert len(data["problems"]) == _MAX_SHOWN
    assert all(p["reason"] == "dependent_mod_stabilizers" for p in data["problems"])
    assert data["problems"][0]["logical"] == "Z0"
    assert data["problems"][0]["dependent_on_logicals"] == ["X0"]
    assert result.counter_example.splitlines()[-1] == "... and 1 more"
