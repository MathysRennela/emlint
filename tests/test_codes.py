"""Tests for the code layer (emlint.codes / qeclint)."""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

import emlint
from emlint.cli import main
from emlint.codes import (
    CODE_CHECKS,
    CODE_RULE_IDS,
    CODE_SCHEMA_VERSION,
    CodeModel,
    check_code,
    check_logical_anticommutativity,
    from_file,
    from_json,
    from_pauli_strings,
    from_symplectic,
    from_yaml,
)
from emlint.codes.equiv import check_stabilizer_equality, stabilizer_equality


def _run_cli(args: list[str]) -> tuple[str, str, int]:
    out = io.StringIO()
    err = io.StringIO()
    old_argv = sys.argv
    sys.argv = ["emlint", *args]
    code = 0
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            main()
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 0
    finally:
        sys.argv = old_argv
    return out.getvalue(), err.getvalue(), code


# ---------------------------------------------------------------------------
# Import isolation
# ---------------------------------------------------------------------------


def test_core_import_does_not_load_codes_or_numpy() -> None:
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys, emlint; "
                "assert 'emlint.codes' not in sys.modules; "
                "assert 'numpy' not in sys.modules"
            ),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


# ---------------------------------------------------------------------------
# Strict frontends
# ---------------------------------------------------------------------------


def test_strict_frontends_fail_loudly() -> None:
    with pytest.raises(ValueError):
        from_pauli_strings(3, ["ZZ"])  # wrong length, no silent padding
    with pytest.raises(ValueError):
        from_pauli_strings(2, ["iZZ"])  # imaginary sign
    with pytest.raises(ValueError):
        from_symplectic([[1, 1]], [[0]])  # row length mismatch
    with pytest.raises(ValueError):
        from_symplectic([[2, 0]], [[0, 0]])  # non-binary entry
    with pytest.raises(ValueError):
        from_symplectic([], [])  # empty matrices
    with pytest.raises(ValueError):
        from_json(json.dumps({"schema_version": 99, "n": 2, "stabilizers": ["ZZ"]}))
    with pytest.raises(ValueError):
        from_json(
            json.dumps(
                {
                    "schema_version": CODE_SCHEMA_VERSION,
                    "n": 2,
                    "stabilizers": ["ZZ"],
                    "extra": 1,
                }
            )
        )


def test_frontends_roundtrip_json_and_symplectic(tmp_path: Path) -> None:
    # [[5,1,3]] non-CSS stabilizer code
    five_qubit = from_symplectic(
        [
            [1, 0, 0, 1, 0],
            [0, 1, 0, 0, 1],
            [1, 0, 1, 0, 0],
            [0, 1, 0, 1, 0],
        ],
        [
            [0, 1, 1, 0, 0],
            [0, 0, 1, 1, 0],
            [0, 0, 0, 1, 1],
            [1, 0, 0, 0, 1],
        ],
        L_x=([[1, 1, 1, 1, 1]], [[0, 0, 0, 0, 0]]),
        L_z=([[0, 0, 0, 0, 0]], [[1, 1, 1, 1, 1]]),
        k_claimed=1,
    )
    rep = check_code(five_qubit)
    assert rep.all_passed()
    assert not rep.has_errors()

    spec = {
        "schema_version": CODE_SCHEMA_VERSION,
        "n": 3,
        "stabilizers": ["ZZI", "IZZ"],
        "logical_x": ["XXX"],
        "logical_z": ["ZZZ"],
        "k_claimed": 1,
    }
    p = tmp_path / "rep3.json"
    p.write_text(json.dumps(spec))
    loaded = from_file(p)
    assert loaded.n == 3 and loaded.k_claimed == 1
    assert check_code(loaded).all_passed()
    # JSON-compatible YAML path
    yp = tmp_path / "rep3.yaml"
    yp.write_text(json.dumps(spec))
    assert check_code(from_yaml(yp)).all_passed()


# ---------------------------------------------------------------------------
# Degenerate-spec corpus & Phase 1 checks
# ---------------------------------------------------------------------------


DEGENERATE_CODE_CORPUS: list[tuple[str, CodeModel, bool]] = [
    (
        "rank_deficient_overclaimed_k",
        from_pauli_strings(3, ["ZZI", "IZZ", "ZIZ"], ["XXX"], ["ZZZ"], k_claimed=0),
        False,
    ),
    (
        "duplicate_generator",
        from_pauli_strings(2, ["ZZ", "ZZ"], ["XX"], ["ZI"], k_claimed=0),
        False,
    ),
    (
        "annihilated_minus_identity",
        from_pauli_strings(2, ["XX", "ZZ", "YY"], k_claimed=0),
        False,
    ),
    (
        "empty_stabilizers_with_claimed_k",
        from_pauli_strings(2, [], ["XI", "IX"], ["ZI", "IZ"], k_claimed=2),
        False,
    ),
    (
        "group_membership_trap",
        from_pauli_strings(3, ["ZZI", "IZZ"], ["ZIZ"], ["XXX"], k_claimed=1),
        False,
    ),
    (
        "k_gt_1_partial_input_challenge",
        from_pauli_strings(
            4,
            ["ZZZZ"],
            ["XXII"],
            ["ZIZI"],
            k_claimed=3,
        ),
        False,
    ),
    (
        "non_css_five_qubit_clean",
        from_pauli_strings(
            5,
            ["XZZXI", "IXZZX", "XIXZZ", "ZXIXZ"],
            ["XXXXX"],
            ["ZZZZZ"],
            k_claimed=1,
        ),
        True,
    ),
]


@pytest.mark.parametrize(
    ("label", "code", "expected_clean"),
    DEGENERATE_CODE_CORPUS,
    ids=[row[0] for row in DEGENERATE_CODE_CORPUS],
)
def test_degenerate_spec_corpus(
    label: str, code: CodeModel, expected_clean: bool
) -> None:
    report = check_code(code)
    if expected_clean:
        assert report.all_passed(), label
        assert not report.has_errors(), label
    else:
        assert not report.all_passed(), label
        assert report.has_errors(), label
    for res in report.results:
        if res.counter_example_data is not None:
            json.dumps(res.counter_example_data)


def test_logical_anticommutativity_incomplete_basis_never_passes() -> None:
    # k_computed = 1, no logicals -> skipped (not passed)
    no_log = from_pauli_strings(3, ["ZZI", "IZZ"], k_claimed=1)
    r_none = check_logical_anticommutativity(no_log)
    assert r_none.status == "skipped" and not r_none.passed

    # Partial basis -> error failure
    partial = from_pauli_strings(4, ["ZZZZ"], ["XXII"], ["ZIZI"], k_claimed=3)
    r_part = check_logical_anticommutativity(partial)
    assert r_part.status == "verdict" and not r_part.passed
    assert (
        r_part.counter_example_data["rule_id"]
        == CODE_RULE_IDS["logical_anticommutativity"]
    )

    # k_computed = 0 ancilla state -> vacuous pass
    ancilla = from_pauli_strings(2, ["ZZ", "XX"], k_claimed=0)
    assert check_logical_anticommutativity(ancilla).passed


def test_stabilizer_equality_pairwise() -> None:
    a = from_pauli_strings(3, ["ZZI", "IZZ"])
    b = from_pauli_strings(3, ["ZZI", "ZIZ"])
    c = from_pauli_strings(3, ["ZZI", "-IZZ"])
    assert stabilizer_equality is check_stabilizer_equality
    assert check_stabilizer_equality(a, b).passed
    diff = check_stabilizer_equality(a, c)
    assert not diff.passed
    assert diff.counter_example_data["rule_id"] == CODE_RULE_IDS["stabilizer_equality"]


# ---------------------------------------------------------------------------
# CLI --codes end-to-end 0/1/2/3
# ---------------------------------------------------------------------------


def test_cli_codes_exit_codes_and_formats(tmp_path: Path) -> None:
    clean = tmp_path / "clean.json"
    clean.write_text(
        json.dumps(
            {
                "schema_version": CODE_SCHEMA_VERSION,
                "n": 3,
                "stabilizers": ["ZZI", "IZZ"],
                "logical_x": ["XXX"],
                "logical_z": ["ZZZ"],
                "k_claimed": 1,
            }
        )
    )
    bad_code = tmp_path / "bad.json"
    bad_code.write_text(
        json.dumps(
            {
                "schema_version": CODE_SCHEMA_VERSION,
                "n": 2,
                "stabilizers": ["XX", "ZZ", "YY"],
                "k_claimed": 0,
            }
        )
    )
    malformed = tmp_path / "malformed.json"
    malformed.write_text('{"schema_version": 1, "n": 2, "stabilizers": ["Z"]}')

    out0, _, code0 = _run_cli(["check", "--codes", str(clean), "--format", "json"])
    assert code0 == 0
    assert json.loads(out0)["profile"] == "codes"

    out_sarif, _, code_sarif = _run_cli(
        ["check", "--codes", str(bad_code), "--format", "sarif"]
    )
    assert code_sarif == 1
    assert json.loads(out_sarif)["version"] == "2.1.0"

    _, _, code3 = _run_cli(["check", "--codes", str(malformed)])
    assert code3 == 3

    _, _, conflict = _run_cli(["check", "--codes", "--circuit", str(clean)])
    assert conflict == 3

    # Multi-target precedence 3 > 1 > 2 > 0
    _, _, multi_1 = _run_cli(["check", "--codes", str(clean), str(bad_code)])
    assert multi_1 == 1
    _, _, multi_3 = _run_cli(["check", "--codes", str(bad_code), str(malformed)])
    assert multi_3 == 3
    assert set(CODE_CHECKS) == {
        "redundant_stabilizers",
        "stabilizer_commutativity",
        "logical_dimension_corank",
        "logical_anticommutativity",
        "logical_synthesis",
    }


# ---------------------------------------------------------------------------
# Review-finding regressions
# ---------------------------------------------------------------------------

_CLEAN_SPEC = {
    "schema_version": CODE_SCHEMA_VERSION,
    "n": 3,
    "stabilizers": ["ZZI", "IZZ"],
    "logical_x": ["XXX"],
    "logical_z": ["ZZZ"],
    "k_claimed": 1,
}
_ANTICOMMUTING_SPEC = {
    "schema_version": CODE_SCHEMA_VERSION,
    "n": 2,
    "stabilizers": ["XI", "ZI"],
    "k_claimed": 1,
}


def test_rule_ids_reach_results_and_sarif(tmp_path: Path) -> None:
    clean = check_code(from_json(json.dumps(_CLEAN_SPEC)))
    no_claim = check_code(from_pauli_strings(2, ["ZZ"]))  # corank is skipped
    bad = check_code(from_json(json.dumps(_ANTICOMMUTING_SPEC)))
    for report in (clean, no_claim, bad):
        for r in report.results:
            assert r.rule_id == CODE_RULE_IDS[r.name], (r.name, r.status)
    assert any(r.status == "skipped" for r in no_claim.results)
    assert any(r.status == "skipped" for r in bad.results)
    assert all(r.passed for r in clean.results)

    a = from_pauli_strings(2, ["ZZ"])
    for b in (
        from_pauli_strings(2, ["ZZ"]),  # pass
        from_pauli_strings(2, ["XX"]),  # fail
        from_pauli_strings(2, ["XI", "ZI"]),  # skipped (non-abelian input)
        from_pauli_strings(3, ["ZZZ"]),  # fail (qubit count)
    ):
        assert check_stabilizer_equality(a, b).rule_id == "QEC006"

    spec = tmp_path / "bad.json"
    spec.write_text(json.dumps(_ANTICOMMUTING_SPEC))
    out, _, code = _run_cli(["check", "--codes", str(spec), "--format", "sarif"])
    assert code == 1
    run = json.loads(out)["runs"][0]
    assert {res["ruleId"] for res in run["results"]} == {"QEC002"}
    assert {rule["id"] for rule in run["tool"]["driver"]["rules"]} <= set(
        CODE_RULE_IDS.values()
    )
    text, _, _ = _run_cli(["check", "--codes", str(spec)])
    assert "[QEC002] stabilizer_commutativity" in text


def test_cli_codes_directory_collects_json_and_yaml(tmp_path: Path) -> None:
    specs = tmp_path / "specs"
    specs.mkdir()
    (specs / "clean.json").write_text(json.dumps(_CLEAN_SPEC))
    # JSON text is valid YAML, so this parses with or without PyYAML.
    (specs / "bad.yaml").write_text(json.dumps(_ANTICOMMUTING_SPEC))
    (specs / "also.yml").write_text(json.dumps(_CLEAN_SPEC))
    out, _, code = _run_cli(["check", "--codes", str(specs), "--format", "json"])
    assert code == 1
    sources = sorted(Path(t["source"]).name for t in json.loads(out)["targets"])
    assert sources == ["also.yml", "bad.yaml", "clean.json"]

    empty = tmp_path / "empty"
    empty.mkdir()
    _, err, code = _run_cli(["check", "--codes", str(empty)])
    assert code == 3
    assert "*.json, *.yaml, *.yml" in err


def test_cli_codes_directory_matches_suffixes_ignoring_case(tmp_path: Path) -> None:
    specs = tmp_path / "specs"
    specs.mkdir()
    (specs / "clean.JSON").write_text(json.dumps(_CLEAN_SPEC))
    (specs / "bad.YAML").write_text(json.dumps(_ANTICOMMUTING_SPEC))
    out, _, code = _run_cli(["check", "--codes", str(specs), "--format", "json"])
    assert code == 1
    sources = sorted(Path(t["source"]).name for t in json.loads(out)["targets"])
    assert sources == ["bad.YAML", "clean.JSON"]


def test_duplicate_keys_in_a_json_spec_are_rejected(tmp_path: Path) -> None:
    # Last-wins would lint a different code than the first key states.
    text = (
        '{"schema_version": 1, "n": 2, "stabilizers": ["XX", "ZZ", "YY"], '
        '"stabilizers": ["XX", "ZZ"]}'
    )
    with pytest.raises(ValueError, match="duplicate key 'stabilizers'"):
        from_json(text)
    spec = tmp_path / "dup.json"
    spec.write_text(text)
    _, err, code = _run_cli(["check", "--codes", str(spec)])
    assert code == 3
    assert "duplicate key 'stabilizers'" in err


def test_duplicate_keys_in_a_yaml_spec_are_rejected() -> None:
    pytest.importorskip("yaml")
    text = "schema_version: 1\nn: 2\nstabilizers: [XX, ZZ, YY]\nstabilizers: [XX, ZZ]\n"
    with pytest.raises(ValueError, match="duplicate key 'stabilizers'"):
        from_yaml(text)
    nested = "schema_version: 1\nn: 1\nstabilizers: [Z]\nextra: {a: 1, a: 2}\n"
    with pytest.raises(ValueError, match="duplicate key 'a'"):
        from_yaml(nested)


@pytest.mark.parametrize("field", ["stabilizers", "logical_x", "logical_z"])
def test_mapping_or_unordered_operator_lists_are_rejected(field: str) -> None:
    spec = dict(_CLEAN_SPEC)
    spec[field] = {"ZZI": 1}
    with pytest.raises(ValueError, match=field):
        from_json(json.dumps(spec))
    kwargs: dict = {"n": 3, "stabilizers": ("ZZI",), field: {"ZZI": "IZZ"}}
    with pytest.raises(ValueError, match=field):
        CodeModel(**kwargs)
    for bad in ({"ZZI"}, (p for p in ["ZZI"]), "ZZI"):
        kwargs[field] = bad
        with pytest.raises(ValueError, match=field):
            CodeModel(**kwargs)
    with pytest.raises(ValueError, match="stabilizers"):
        from_pauli_strings(3, {"ZZI": 0})  # type: ignore[arg-type]


def test_code_report_header_and_no_dem_vacuity_text() -> None:
    report = check_code(from_json(json.dumps(_CLEAN_SPEC)))
    text = emlint.format_text(report)
    assert text.startswith(
        "Qubits: 3  Logical qubits (supplied): 1  Stabilizer generators: 2"
    )
    assert "Detectors:" not in text
    assert "DEM-only" not in text
    # An ancilla stabilizer state with no generators at all (n = 0).
    empty = check_code(from_pauli_strings(0, [], k_claimed=0))
    assert not empty.is_vacuous
    assert "[vacuous]" not in emlint.format_text(empty)
    assert json.loads(emlint.format_json(empty))["is_vacuous"] is False


def test_claimed_distance_is_disclosed_as_unverified(tmp_path: Path) -> None:
    spec = dict(_CLEAN_SPEC, d_claimed=3)
    report = check_code(from_json(json.dumps(spec)))
    claim = report.diagnostics["distance_claim"]
    assert claim["d_claimed"] == 3 and claim["verified"] is False
    assert "[unverified] d_claimed = 3 was not checked" in emlint.format_text(report)
    assert (
        "distance_claim"
        not in check_code(from_json(json.dumps(_CLEAN_SPEC))).diagnostics
    )

    path = tmp_path / "d.json"
    path.write_text(json.dumps(spec))
    out, _, code = _run_cli(["check", "--codes", str(path), "--format", "json"])
    assert code == 0  # exit-neutral disclosure
    assert json.loads(out)["diagnostics"]["distance_claim"]["verified"] is False
    text, _, _ = _run_cli(["check", "--codes", str(path)])
    assert "[unverified] d_claimed = 3" in text


def test_cli_codes_ignores_project_dem_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "pyproject.toml").write_text(
        "[tool.emlint]\n"
        'only = ["boundary_symmetry"]\n'
        'ignore = ["duplicates"]\n'
        'profile = "strict-dem"\n'
        "[tool.emlint.context]\n"
        'circuit_role = "memory"\n'
        "[tool.emlint.severity_overrides]\n"
        'connectivity = "error"\n'
    )
    spec = tmp_path / "clean.json"
    spec.write_text(json.dumps(_CLEAN_SPEC))
    monkeypatch.chdir(tmp_path)
    out, err, code = _run_cli(["check", "--codes", str(spec), "--format", "json"])
    assert code == 0, err
    assert {r["name"] for r in json.loads(out)["results"]} == set(CODE_CHECKS)
    assert "not applied" in err
    for key in ("only", "ignore", "profile", "context", "connectivity"):
        assert key in err

    # Command-line selection still applies, and an unknown name still exits 3.
    out, _, code = _run_cli(
        ["check", "--codes", str(spec), "--only", "redundant_stabilizers"]
    )
    assert code == 0
    _, err, code = _run_cli(["check", "--codes", str(spec), "--only", "connectivity"])
    assert code == 3
    assert "Unknown code check(s): connectivity" in err
    _, _, code = _run_cli(["check", "--codes", str(spec), "--ignore", "nope"])
    assert code == 3


def test_cli_codes_rejects_profile_and_context_flags(tmp_path: Path) -> None:
    spec = tmp_path / "clean.json"
    spec.write_text(json.dumps(_CLEAN_SPEC))
    _, err, code = _run_cli(["check", "--codes", str(spec), "--profile", "strict-dem"])
    assert code == 3
    assert "--profile" in err and "--codes" in err
    _, err, code = _run_cli(
        ["check", "--codes", str(spec), "--context", "circuit_role=memory"]
    )
    assert code == 3
    assert "--context" in err and "--codes" in err


def test_code_checks_can_be_upgraded_to_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from emlint.profiles import validate_severity_override

    for name in CODE_RULE_IDS:
        validate_severity_override(name, "error")
    (tmp_path / "pyproject.toml").write_text(
        "[tool.emlint.severity_overrides]\n" 'redundant_stabilizers = "error"\n'
    )
    # Sign-consistent redundancy: an info finding, upgraded to error.
    spec = tmp_path / "redundant.json"
    spec.write_text(
        json.dumps(
            {
                "schema_version": CODE_SCHEMA_VERSION,
                "n": 3,
                "stabilizers": ["ZZI", "IZZ", "ZIZ"],
                "logical_x": ["XXX"],
                "logical_z": ["ZZZ"],
                "k_claimed": 1,
            }
        )
    )
    monkeypatch.chdir(tmp_path)
    out, err, code = _run_cli(["check", "--codes", str(spec), "--format", "json"])
    assert code == 1, err
    data = json.loads(out)
    assert data["applied_overrides"] == {"redundant_stabilizers": "info"}


@pytest.mark.parametrize(
    "selection",
    [
        {"checks": []},
        {"checks": {}},
        {"disabled_checks": list(CODE_CHECKS)},
        {"checks": ["logical_synthesis"], "disabled_checks": ["logical_synthesis"]},
    ],
)
def test_check_code_empty_battery_raises(selection: dict) -> None:
    """An empty code battery is invalid input, never a vacuous all-passed report.

    Mirrors the detector error model API, which raises "no checks selected"
    for the same selection.
    """
    code = from_pauli_strings(2, ["ZZ"], ["XX"], ["ZI"], k_claimed=1)
    with pytest.raises(ValueError, match="no checks selected"):
        check_code(code, **selection)


@pytest.mark.parametrize("label", ["checks", "disabled_checks"])
def test_check_code_bare_string_selection_raises_type_error(label: str) -> None:
    """A bare string would be read character by character."""
    code = from_pauli_strings(2, ["ZZ"], ["XX"], ["ZI"], k_claimed=1)
    with pytest.raises(TypeError, match=f"{label} must be a list"):
        check_code(code, **{label: "stabilizer_commutativity"})


def test_check_code_one_remaining_check_still_runs() -> None:
    """The guard fires only when nothing is left to run."""
    code = from_pauli_strings(2, ["ZZ"], ["XX"], ["ZI"], k_claimed=1)
    keep = "stabilizer_commutativity"
    report = check_code(
        code, disabled_checks=[name for name in CODE_CHECKS if name != keep]
    )
    assert [r.name for r in report.results] == [keep]
    assert report.all_passed()


# ---------------------------------------------------------------------------
# Issue #312: from_symplectic input types, claimed-parameter ranges,
# stabilizer_equality gating on -I
# ---------------------------------------------------------------------------


def test_from_symplectic_accepts_numpy_arrays_and_integer_scalars() -> None:
    np = pytest.importorskip("numpy")
    h_x = np.array([[0, 0], [1, 1]], dtype=np.int64)
    h_z = np.array([[1, 1], [0, 0]], dtype=np.uint8)
    code = from_symplectic(
        h_x,
        h_z,
        L_x=(np.array([[1, 1]]), np.array([[0, 0]])),
        L_z=np.array([[[0, 0]], [[1, 0]]]),
        signs=np.array([-1, 1]),
    )
    assert [str(s) for s in code.stabilizers] == ["-ZZ", "+XX"]
    assert [str(p) for p in code.logical_x] == ["+XX"]
    assert [str(p) for p in code.logical_z] == ["+Z_"]
    # A list of rows holding NumPy integer scalars is accepted too.
    mixed = from_symplectic([[np.int32(1), np.int64(0)]], [[0, np.uint8(1)]])
    assert [str(s) for s in mixed.stabilizers] == ["+XZ"]
    with pytest.raises(ValueError, match="H_x and H_z are empty"):
        from_symplectic(np.zeros((0, 3), dtype=int), np.zeros((0, 3), dtype=int))


@pytest.mark.parametrize("bad", [True, False, 1.0, 0.0, "1", None])
def test_from_symplectic_rejects_bool_float_and_other_entries(bad: object) -> None:
    with pytest.raises(ValueError, match=r"H_z\[0\]\[1\] must be 0 or 1"):
        from_symplectic([[0, 0]], [[1, bad]])  # type: ignore[list-item]


def test_from_symplectic_rejects_numpy_bool_and_float_entries() -> None:
    np = pytest.importorskip("numpy")
    for bad_x in (
        np.array([[True, False]]),
        np.array([[1.0, 0.0]]),
        [[np.True_, 0]],
        [[np.float64(1.0), 0]],
    ):
        with pytest.raises(ValueError, match=r"H_x\[0\]\[0\] must be 0 or 1"):
            from_symplectic(bad_x, [[0, 0]])
    with pytest.raises(ValueError, match=r"signs\[0\] must be \+1 or -1"):
        from_symplectic([[0, 0]], [[1, 1]], signs=[np.True_])
    with pytest.raises(ValueError, match=r"signs\[0\] must be \+1 or -1"):
        from_symplectic([[0, 0]], [[1, 1]], signs=np.array([1.0]))


@pytest.mark.parametrize("bad_matrix", [{0: [0, 0]}, {(0, 0)}, "00", 5])
def test_from_symplectic_rejects_non_sequence_matrices(bad_matrix: object) -> None:
    with pytest.raises(ValueError, match="H_x must be a sequence"):
        from_symplectic(bad_matrix, [[0, 0]])  # type: ignore[arg-type]
    with pytest.raises(ValueError, match=r"H_x\[0\] must be a sequence"):
        from_symplectic([bad_matrix], [[0, 0]])  # type: ignore[list-item]


@pytest.mark.parametrize(
    "field, value, match",
    [
        ("k_claimed", -1, "k_claimed must be >= 0"),
        ("d_claimed", 0, "d_claimed must be >= 1"),
        ("d_claimed", -2, "d_claimed must be >= 1"),
    ],
)
def test_claimed_parameters_are_range_checked(
    field: str, value: int, match: str, tmp_path: Path
) -> None:
    with pytest.raises(ValueError, match=match):
        CodeModel(2, ("ZZ",), **{field: value})  # type: ignore[arg-type]
    with pytest.raises(ValueError, match=match):
        from_pauli_strings(2, ["ZZ"], **{field: value})  # type: ignore[arg-type]
    with pytest.raises(ValueError, match=match):
        from_symplectic([[0, 0]], [[1, 1]], **{field: value})  # type: ignore[arg-type]
    spec = {"schema_version": CODE_SCHEMA_VERSION, "n": 2, "stabilizers": ["ZZ"]}
    spec[field] = value
    with pytest.raises(ValueError, match=match):
        from_json(json.dumps(spec))
    path = tmp_path / "bad.yaml"
    path.write_text(json.dumps(spec))
    with pytest.raises(ValueError, match=match):
        from_file(path)
    _, err, code = _run_cli(["check", "--codes", str(path)])
    assert code == 3
    assert match in err


def test_claimed_parameter_boundaries_are_accepted() -> None:
    code = CodeModel(2, ("ZZ", "XX"), k_claimed=0, d_claimed=1)
    assert code.k_claimed == 0 and code.d_claimed == 1


def test_stabilizer_equality_skips_group_containing_minus_identity() -> None:
    xx_zz_yy = from_pauli_strings(2, ["XX", "ZZ", "YY"])
    result = check_stabilizer_equality(xx_zz_yy, xx_zz_yy)
    assert result.status == "skipped" and not result.passed
    assert result.severity == "warning"
    assert "input a generates -I (S[0]*S[1]*S[2] = -I)" in result.message
    # Consistent with the anticommuting case, which is also skipped.
    anti = from_pauli_strings(2, ["XI", "ZI"])
    assert check_stabilizer_equality(anti, anti).status == "skipped"
    # Equal valid groups (including sign-consistent redundancy) still pass.
    bell = from_pauli_strings(2, ["XX", "ZZ"])
    redundant = from_pauli_strings(2, ["XX", "ZZ", "-YY"])
    assert check_stabilizer_equality(bell, redundant).passed
    assert check_stabilizer_equality(redundant, bell).passed
