"""CLI and report-carrier tests for ``emlint check DEM --localize CIRCUIT``.

The diagnostic is exit-neutral, lives
in the report-level ``diagnostics`` block (never in ``results``), exposes the
four states ``localized`` / ``unexplained`` / ``blocked`` / ``skipped`` in
machine-readable output, and leaves a run without ``--localize``
byte-identical.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
from pathlib import Path

import pytest
import stim

from emlint.circuits import localization as loc_mod
from emlint.cli import main

_STATUSES = ("localized", "unexplained", "blocked", "skipped")


def _run(args: list[str]) -> tuple[str, str, int]:
    out, err = io.StringIO(), io.StringIO()
    old = sys.argv
    sys.argv = ["emlint", *args]
    code = 0
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            main()
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 0
    finally:
        sys.argv = old
    return out.getvalue(), err.getvalue(), code


def _surface(rounds: int, measure_flip: float = 0.35) -> stim.Circuit:
    # A high measurement-flip rate makes high_probability_mechanisms flag
    # mechanisms, so the run has findings with mechanism witnesses.
    return stim.Circuit.generated(
        "surface_code:rotated_memory_z",
        distance=3,
        rounds=rounds,
        after_clifford_depolarization=0.001,
        before_measure_flip_probability=measure_flip,
    )


@pytest.fixture
def pair(tmp_path: Path) -> tuple[Path, Path]:
    circuit = _surface(3)
    stim_path = tmp_path / "c.stim"
    dem_path = tmp_path / "c.dem"
    stim_path.write_text(str(circuit))
    dem_path.write_text(str(circuit.detector_error_model()))
    return dem_path, stim_path


def _diag(stdout: str) -> dict:
    return json.loads(stdout)["diagnostics"]["localization"]


# ---------------------------------------------------------------------------
# Byte-identity and exit neutrality
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("fmt", ["text", "json", "sarif"])
def test_run_without_localize_has_no_diagnostics_block(pair, fmt):
    dem, _ = pair
    out, _, _ = _run(["check", str(dem), "--format", fmt])
    assert "diagnostics" not in out
    assert "Localization" not in out


def test_localize_only_adds_the_diagnostics_block(pair):
    dem, circuit = pair
    bare, _, bare_code = _run(["check", str(dem), "--format", "json"])
    loc, _, loc_code = _run(
        ["check", str(dem), "--format", "json", "--localize", str(circuit)]
    )
    data = json.loads(loc)
    del data["diagnostics"]
    assert data == json.loads(bare)
    assert loc_code == bare_code


@pytest.mark.parametrize("rounds", [3, 5])
def test_exit_code_is_independent_of_pairing(pair, tmp_path, rounds):
    dem, _ = pair
    other = tmp_path / f"r{rounds}.stim"
    other.write_text(str(_surface(rounds)))
    _, _, bare = _run(["check", str(dem)])
    _, _, with_loc = _run(["check", str(dem), "--localize", str(other)])
    assert bare == with_loc == 2


# ---------------------------------------------------------------------------
# The four states in machine-readable output
# ---------------------------------------------------------------------------


def test_verified_pairing_localizes_every_flagged_mechanism(pair):
    dem, circuit = pair
    out, _, _ = _run(
        ["check", str(dem), "--format", "json", "--localize", str(circuit)]
    )
    diag = _diag(out)
    assert diag["pairing"]["status"] == "verified"
    assert set(diag["counts"]) == {*_STATUSES, "denominator"}
    assert diag["counts"]["denominator"] > 0
    assert diag["counts"]["localized"] == diag["counts"]["denominator"]
    for entry in diag["entries"]:
        assert entry["status"] == "localized"
        assert entry["locations"]
        assert {"tick_offset", "instruction_offsets", "text"} <= set(
            entry["locations"][0]
        )


def test_round_skew_is_skipped_with_no_location(pair, tmp_path):
    dem, _ = pair
    skewed = tmp_path / "r5.stim"
    skewed.write_text(str(_surface(5)))
    out, _, _ = _run(["check", str(dem), "--format", "json", "--localize", str(skewed)])
    diag = _diag(out)
    assert diag["pairing"]["status"] == "mismatch"
    assert diag["counts"]["skipped"] == diag["counts"]["denominator"] > 0
    assert all(not e["locations"] for e in diag["entries"])


def test_undeclared_decompose_errors_is_a_mismatch(tmp_path):
    circuit = _surface(3)
    stim_path = tmp_path / "c.stim"
    dem_path = tmp_path / "c.dem"
    stim_path.write_text(str(circuit))
    dem_path.write_text(str(circuit.detector_error_model(decompose_errors=True)))
    base = ["check", str(dem_path), "--format", "json", "--localize", str(stim_path)]
    undeclared, _, _ = _run(base)
    declared, _, _ = _run([*base, "--dem-option", "decompose_errors=true"])
    assert _diag(undeclared)["pairing"]["status"] == "mismatch"
    assert _diag(declared)["pairing"]["status"] == "verified"
    assert _diag(declared)["pairing"]["dem_options"] == {"decompose_errors": True}


@pytest.fixture
def hyperedge(tmp_path: Path) -> tuple[Path, Path]:
    """One fault flips three detectors: undecomposable into graphlike parts."""
    circuit = stim.Circuit(
        "R 0\nX_ERROR(0.1) 0\nM 0\n"
        "DETECTOR rec[-1]\nDETECTOR rec[-1]\nDETECTOR rec[-1]\n"
    )
    stim_path = tmp_path / "h.stim"
    dem_path = tmp_path / "h.dem"
    stim_path.write_text(str(circuit))
    dem_path.write_text(str(circuit.detector_error_model()))
    return dem_path, stim_path


def test_unverified_pairing_blocks_the_location(hyperedge):
    """A wrong declaration that prevents lowering leaves the pairing unverified;
    stim still returns a location for the mechanism, which must be suppressed."""
    dem, circuit = hyperedge
    out, _, code = _run(
        [
            "check",
            str(dem),
            "--check",
            "mechanism_arity",
            "--format",
            "json",
            "--localize",
            str(circuit),
            "--dem-option",
            "decompose_errors=true",
        ]
    )
    diag = _diag(out)
    assert diag["pairing"]["status"] == "unverified"
    assert [e["status"] for e in diag["entries"]] == ["blocked"]
    assert diag["entries"][0]["locations"] == []
    assert code == 2  # the mechanism_arity warning, unchanged by the block


def test_correct_declaration_localizes_the_hyperedge(hyperedge):
    dem, circuit = hyperedge
    out, _, _ = _run(
        [
            "check",
            str(dem),
            "--check",
            "mechanism_arity",
            "--format",
            "json",
            "--localize",
            str(circuit),
        ]
    )
    assert [e["status"] for e in _diag(out)["entries"]] == ["localized"]


def test_unexplained_is_distinct_and_rendered_as_non_verdict(
    pair, monkeypatch: pytest.MonkeyPatch
):
    # No single-fault-free mechanism is known for generated circuits, so the
    # branch is driven directly (as in tests/test_localization.py).
    monkeypatch.setattr(loc_mod, "_explain", lambda *a, **k: {})
    dem, circuit = pair
    out, _, _ = _run(
        ["check", str(dem), "--format", "json", "--localize", str(circuit)]
    )
    diag = _diag(out)
    assert diag["counts"]["unexplained"] == diag["counts"]["denominator"] > 0
    assert all(not e["locations"] for e in diag["entries"])
    text, _, _ = _run(["check", str(dem), "--localize", str(circuit)])
    assert "[unexplained]" in text
    assert "this is not a negative verdict" in " ".join(text.split())


def test_failing_checks_without_mechanism_witnesses_are_disclosed(tmp_path):
    # L0 is read from a qubit no fault touches: observable_coverage fails with
    # an observable witness, not a mechanism list, so it cannot be localized.
    circuit = stim.Circuit(
        "R 0 1\nX_ERROR(0.1) 0\nM 0 1\nDETECTOR rec[-2]\n"
        "OBSERVABLE_INCLUDE(0) rec[-1]\n"
    )
    stim_path = tmp_path / "s.stim"
    dem_path = tmp_path / "s.dem"
    stim_path.write_text(str(circuit))
    dem_path.write_text(str(circuit.detector_error_model()))
    out, _, code = _run(
        ["check", str(dem_path), "--format", "json", "--localize", str(stim_path)]
    )
    assert code == 1
    assert "observable_coverage" in _diag(out)["unconsumed_results"]


# ---------------------------------------------------------------------------
# Carrier in SARIF and text
# ---------------------------------------------------------------------------


def test_sarif_carries_diagnostics_in_run_properties(pair):
    dem, circuit = pair
    out, _, _ = _run(
        ["check", str(dem), "--format", "sarif", "--localize", str(circuit)]
    )
    run = json.loads(out)["runs"][0]
    diag = run["properties"]["diagnostics"]["localization"]
    assert diag["pairing"]["status"] == "verified"
    # Diagnostics are never SARIF results.
    assert all(r["ruleId"] != "localization" for r in run["results"])


def test_text_output_states_exit_neutrality_and_counts(pair):
    dem, circuit = pair
    out, _, _ = _run(["check", str(dem), "--localize", str(circuit)])
    assert "Localization (diagnostic; does not affect the exit code)" in out
    assert "[localized]" in out
    assert "TICK(s)" in out


def test_severity_error_localizes_only_displayed_findings(pair):
    dem, circuit = pair
    out, _, _ = _run(
        [
            "check",
            str(dem),
            "--format",
            "json",
            "--severity",
            "error",
            "--localize",
            str(circuit),
        ]
    )
    assert _diag(out)["counts"]["denominator"] == 0


# ---------------------------------------------------------------------------
# Invocation errors
# ---------------------------------------------------------------------------


def test_dem_option_requires_localize(pair):
    dem, _ = pair
    _, err, code = _run(["check", str(dem), "--dem-option", "decompose_errors=true"])
    assert code == 3 and "--dem-option requires --localize" in err


@pytest.mark.parametrize(
    "option, message",
    [
        ("nope=true", "unknown DEM option 'nope'"),
        ("decompose_errors=maybe", "decompose_errors must be true or false"),
        ("decompose_errors", "expected KEY=VALUE"),
        ("approximate_disjoint_errors=x", "must be true, false or a probability"),
        # Out-of-range or non-finite thresholds are configuration errors
        # (red-team T2-F04), never a lowering failure reported at error.
        ("approximate_disjoint_errors=-1", "probability in [0, 1]"),
        ("approximate_disjoint_errors=nan", "probability in [0, 1]"),
        ("approximate_disjoint_errors=inf", "probability in [0, 1]"),
        ("approximate_disjoint_errors=2", "probability in [0, 1]"),
    ],
)
def test_invalid_dem_option_is_exit_3(pair, option, message):
    dem, circuit = pair
    _, err, code = _run(
        ["check", str(dem), "--localize", str(circuit), "--dem-option", option]
    )
    assert code == 3 and message in err


def test_approximate_disjoint_errors_accepts_a_threshold(pair):
    dem, circuit = pair
    out, _, _ = _run(
        [
            "check",
            str(dem),
            "--format",
            "json",
            "--localize",
            str(circuit),
            "--dem-option",
            "approximate_disjoint_errors=0.5",
        ]
    )
    assert _diag(out)["pairing"]["dem_options"] == {"approximate_disjoint_errors": 0.5}


def test_missing_circuit_is_exit_3(pair, tmp_path):
    dem, _ = pair
    _, err, code = _run(["check", str(dem), "--localize", str(tmp_path / "no.stim")])
    assert code == 3 and "unable to read --localize circuit" in err


def test_unparseable_circuit_is_exit_3(pair, tmp_path):
    dem, _ = pair
    bad = tmp_path / "bad.stim"
    bad.write_text("NOT_A_GATE 0\n")
    _, err, code = _run(["check", str(dem), "--localize", str(bad)])
    assert code == 3 and "unable to read --localize circuit" in err


def test_localize_cannot_combine_with_circuit_mode(pair):
    _, circuit = pair
    _, err, code = _run(
        ["check", str(circuit), "--circuit", "--localize", str(circuit)]
    )
    assert code == 3 and "cannot be combined with --circuit" in err


def test_raw_dem_text_source_is_paired_too(hyperedge):
    dem, circuit = hyperedge
    out, _, _ = _run(
        [
            "check",
            dem.read_text(),
            "--check",
            "mechanism_arity",
            "--format",
            "json",
            "--localize",
            str(circuit),
        ]
    )
    assert _diag(out)["pairing"]["status"] == "verified"


def test_localize_rejects_multi_target_runs(pair, tmp_path):
    """One circuit pairs with one DEM: several sources, a directory or a glob
    are an invalid configuration, never a guessed pairing."""
    dem, circuit = pair
    other = tmp_path / "other.dem"
    other.write_text(dem.read_text())
    for sources in ([str(dem), str(other)], [str(tmp_path)]):
        _, err, code = _run(["check", *sources, "--localize", str(circuit)])
        assert code == 3
        assert "--localize pairs one circuit with one linted DEM" in err


def test_pairing_tolerance_flag(tmp_path):
    circuit = _surface(3)
    dem = circuit.detector_error_model()
    perturbed = "\n".join(
        (
            (
                f"error({float(line[6:].split(')', 1)[0]) * (1 + 1e-12)!r})"
                + line.split(")", 1)[1]
            )
            if line.startswith("error(")
            else line
        )
        for line in str(dem).splitlines()
    )
    stim_path = tmp_path / "c.stim"
    dem_path = tmp_path / "c.dem"
    stim_path.write_text(str(circuit))
    dem_path.write_text(perturbed + "\n")
    base = ["check", str(dem_path), "--format", "json", "--localize", str(stim_path)]
    exact, _, code_exact = _run(base)
    tolerant, _, code_tol = _run([*base, "--pairing-tolerance", "1e-9"])
    assert _diag(exact)["pairing"]["status"] == "mismatch"
    assert _diag(exact)["pairing"]["tolerance"] is None
    assert _diag(tolerant)["pairing"]["status"] == "verified"
    assert _diag(tolerant)["pairing"]["tolerance"] == 1e-9
    assert _diag(tolerant)["counts"]["localized"] > 0
    assert code_exact == code_tol  # exit-neutral either way


def test_pairing_tolerance_requires_localize(pair):
    dem, _ = pair
    _, err, code = _run(["check", str(dem), "--pairing-tolerance", "1e-9"])
    assert code == 3 and "--pairing-tolerance requires --localize" in err


@pytest.mark.parametrize("bad", ["-1", "1", "2"])
def test_pairing_tolerance_out_of_range_is_exit_3(pair, bad):
    dem, circuit = pair
    _, err, code = _run(
        ["check", str(dem), "--localize", str(circuit), "--pairing-tolerance", bad]
    )
    assert code == 3 and "--pairing-tolerance must be in [0, 1)" in err


# ---------------------------------------------------------------------------
# --dem-option with --circuit (#311)
# ---------------------------------------------------------------------------

_HERALDED = (
    "R 0 1\nHERALDED_ERASE(0.1) 0\nCX 0 1\nM 0 1\n"
    "DETECTOR rec[-1] rec[-2]\nDETECTOR rec[-3]\n"
)


def _results(stdout: str) -> tuple[dict, dict]:
    data = json.loads(stdout)
    return {r["name"]: r for r in data["results"]}, data


def test_circuit_dem_option_lowers_heralded_circuit(tmp_path):
    path = tmp_path / "heralded.stim"
    path.write_text(_HERALDED)
    out, _, code = _run(["check", "--circuit", str(path), "--format", "json"])
    by_name, _ = _results(out)
    assert code == 1
    assert by_name["circuit_dem_lowering"]["severity"] == "error"

    out, err, code = _run(
        [
            "check",
            "--circuit",
            str(path),
            "--dem-option",
            "approximate_disjoint_errors=true",
            "--format",
            "json",
        ]
    )
    by_name, data = _results(out)
    assert code in (0, 2), err
    assert "circuit_dem_lowering" not in by_name
    assert data["context"]["dem_buildable"] is True
    # The lowering option changed the DEM, so the report records it (T2-F03).
    assert data["context"]["dem_options"] == "approximate_disjoint_errors=true"


def test_circuit_dem_option_keeps_nondeterministic_detector_an_error(tmp_path):
    path = tmp_path / "nondet.stim"
    path.write_text("R 0\nH 0\nM 0\nDETECTOR rec[-1]\n")
    out, _, code = _run(
        [
            "check",
            "--circuit",
            str(path),
            "--dem-option",
            "approximate_disjoint_errors=true",
            "--format",
            "json",
        ]
    )
    by_name, _ = _results(out)
    assert code == 1
    assert by_name["circuit_dem_lowering"]["passed"] is False
    assert by_name["circuit_dem_lowering"]["severity"] == "error"
    # Allowing gauge detectors lowers it, but the default circuit battery
    # still flags the non-deterministic detector at error.
    out, _, code = _run(
        [
            "check",
            "--circuit",
            str(path),
            "--dem-option",
            "allow_gauge_detectors=true",
            "--format",
            "json",
        ]
    )
    by_name, _ = _results(out)
    assert code == 1
    determinism = by_name["noiseless_detector_determinism"]
    assert determinism["passed"] is False and determinism["severity"] == "error"


def test_circuit_dem_option_is_validated(tmp_path):
    path = tmp_path / "heralded.stim"
    path.write_text(_HERALDED)
    _, err, code = _run(["check", "--circuit", str(path), "--dem-option", "nope=1"])
    assert code == 3 and "unknown DEM option 'nope'" in err


# ---------------------------------------------------------------------------
# Representative fault: the most probable contributor (#311)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("weak", ["X_ERROR(0.001) 0", "DEPOLARIZE1(0.001) 0"])
def test_localize_blames_the_most_probable_equivalent_fault(tmp_path, weak):
    circuit = stim.Circuit(
        f"R 0 1\n{weak}\nX_ERROR(0.4) 0\nX_ERROR(0.001) 1\nM 0 1\n"
        "DETECTOR rec[-2]\nDETECTOR rec[-1]\nOBSERVABLE_INCLUDE(0) rec[-1]\n"
    )
    stim_path, dem_path = tmp_path / "c.stim", tmp_path / "c.dem"
    stim_path.write_text(str(circuit))
    dem_path.write_text(str(circuit.detector_error_model()))
    out, err, _ = _run(
        [
            "check",
            str(dem_path),
            "--localize",
            str(stim_path),
            "--only",
            "high_probability_mechanisms",
            "--format",
            "json",
        ]
    )
    entries = json.loads(out)["diagnostics"]["localization"]["entries"]
    localized = [e for e in entries if e["status"] == "localized"]
    assert localized, err
    texts = [loc["text"] for e in localized for loc in e["locations"]]
    assert len(texts) == 1
    assert "X_ERROR(0.4) 0" in texts[0]


def test_localize_reads_pauli_channel_2_with_qubit_coords(tmp_path):
    """QUBIT_COORDS adds ``[coords ...]`` to stim's target text; the most
    probable fault must still be found, not the whole batch skipped
    (red-team T2-F02)."""
    circuit = stim.Circuit(
        "QUBIT_COORDS(1, 2) 0\nQUBIT_COORDS(3, 4) 1\nQUBIT_COORDS(5, 6) 2\n"
        "R 0 1 2\nTICK\n"
        "PAULI_CHANNEL_2(0,0,0,0,0.4,0,0,0,0,0,0,0,0,0,0) 0 1\n"
        "X_ERROR(0.45) 2\nX_ERROR(0.01) 0 1\nM 0 1 2\n"
        "DETECTOR(1, 2, 0) rec[-2]\nDETECTOR(3, 4, 0) rec[-3]\n"
        "DETECTOR(5, 6, 0) rec[-1]\nOBSERVABLE_INCLUDE(0) rec[-2]\n"
    )
    stim_path, dem_path = tmp_path / "c.stim", tmp_path / "c.dem"
    stim_path.write_text(str(circuit))
    dem_path.write_text(str(circuit.detector_error_model()))
    out, err, _ = _run(
        ["check", str(dem_path), "--localize", str(stim_path), "--format", "json"]
    )
    entries = json.loads(out)["diagnostics"]["localization"]["entries"]
    assert entries, err
    assert all(e["status"] == "localized" for e in entries), entries
    texts = [loc["text"] for e in entries for loc in e["locations"]]
    assert any("PAULI_CHANNEL_2" in text for text in texts)
