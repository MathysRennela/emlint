"""Circuit-check registry and profiles.

One registry (``CIRCUIT_CHECKS``) with a default/opt-in spec per check; the
default ``emlint check --circuit`` battery is unchanged; ``<base>-circuit``
profiles and ``leakage`` enable opt-in circuit checks.
"""

from __future__ import annotations

import json

import pytest
import stim

from emlint.circuits import (
    CIRCUIT_CHECK_SPECS,
    CIRCUIT_CHECKS,
    DEFAULT_CIRCUIT_CHECKS,
    OPT_IN_CIRCUIT_CHECKS,
)
from emlint.profiles import PROFILES
from test_cli import _run

_DEFAULT = {
    "record_lookback",
    "noiseless_detector_determinism",
    "irreducible_hook_excess",
}
_OPT_IN = {
    "noise_model_intent",
    "measurement_coverage",
    "fault_propagation_weight",
    "repeat_boundary_tick_consistency",
    "two_qubit_noise_operand_symmetry",
    "leakage_relaxation_coverage",
    "unheralded_leakage",
}


@pytest.fixture
def stim_file(tmp_path):
    circuit = stim.Circuit.generated(
        "surface_code:rotated_memory_z",
        distance=3,
        rounds=2,
        after_clifford_depolarization=0.001,
    )
    path = tmp_path / "c.stim"
    path.write_text(str(circuit))
    return path


def _circuit_names(res) -> set[str]:
    data = json.loads(res.stdout)
    circuit = set(CIRCUIT_CHECKS)
    return {r["name"] for r in data["results"] if r["name"] in circuit}


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------


def test_one_registry_with_a_spec_per_check():
    # Ten registered checks plus logical_action.
    assert set(CIRCUIT_CHECKS) == _DEFAULT | _OPT_IN | {"logical_action"}
    assert set(CIRCUIT_CHECK_SPECS) == set(CIRCUIT_CHECKS)
    for name, spec in CIRCUIT_CHECK_SPECS.items():
        assert spec.name == name and spec.fn is CIRCUIT_CHECKS[name]
    assert set(DEFAULT_CIRCUIT_CHECKS) == _DEFAULT
    assert OPT_IN_CIRCUIT_CHECKS == set(CIRCUIT_CHECKS) - _DEFAULT
    assert _OPT_IN <= OPT_IN_CIRCUIT_CHECKS


def test_removed_experimental_name_is_gone():
    import emlint.circuits as circuits

    assert not hasattr(circuits, "EXPERIMENTAL_CIRCUIT_CHECKS")


# ---------------------------------------------------------------------------
# Profiles
# ---------------------------------------------------------------------------


def test_profile_circuit_names_are_registered():
    for profile in PROFILES.values():
        if profile.enabled_circuit_checks is not None:
            assert set(profile.enabled_circuit_checks) <= set(CIRCUIT_CHECKS)
            assert _DEFAULT <= set(profile.enabled_circuit_checks), profile.name


def test_circuit_profiles_extend_their_dem_base():
    for base in ("surface-code", "strict-dem"):
        ext = PROFILES[f"{base}-circuit"]
        assert ext.enabled_checks == PROFILES[base].enabled_checks
        assert ext.context_requirements == PROFILES[base].context_requirements
        assert ext.severity_overrides == PROFILES[base].severity_overrides
        assert PROFILES[base].enabled_circuit_checks is None
    assert set(PROFILES["surface-code-circuit"].enabled_circuit_checks or ()) == (
        _DEFAULT
        | {
            "noise_model_intent",
            "measurement_coverage",
            "repeat_boundary_tick_consistency",
            "two_qubit_noise_operand_symmetry",
        }
    )
    assert set(PROFILES["strict-dem-circuit"].enabled_circuit_checks or ()) == (
        _DEFAULT | {"fault_propagation_weight"}
    )
    assert set(PROFILES["leakage"].enabled_circuit_checks or ()) == (
        _DEFAULT | {"leakage_relaxation_coverage", "unheralded_leakage"}
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def test_default_circuit_run_is_unchanged(stim_file):
    res = _run(["check", "--circuit", str(stim_file), "--format", "json"])
    assert res.returncode in (0, 2), res.stderr
    assert _circuit_names(res) == _DEFAULT


@pytest.mark.parametrize("profile", ["strict-dem", "graphlike", "surface-code"])
def test_dem_profiles_keep_the_default_circuit_battery(stim_file, profile):
    res = _run(
        [
            "check",
            "--circuit",
            str(stim_file),
            "--profile",
            profile,
            "--format",
            "json",
        ]
    )
    assert res.returncode != 3, res.stderr
    assert _circuit_names(res) == _DEFAULT


@pytest.mark.parametrize(
    "profile", ["surface-code-circuit", "strict-dem-circuit", "leakage"]
)
def test_circuit_profile_runs_its_circuit_checks(stim_file, profile):
    res = _run(
        [
            "check",
            "--circuit",
            str(stim_file),
            "--profile",
            profile,
            "--format",
            "json",
        ]
    )
    assert res.returncode != 3, res.stderr
    assert _circuit_names(res) == set(PROFILES[profile].enabled_circuit_checks or ())


def test_ignore_removes_a_profile_circuit_check(stim_file):
    res = _run(
        [
            "check",
            "--circuit",
            str(stim_file),
            "--profile",
            "surface-code-circuit",
            "--ignore",
            "measurement_coverage",
            "--format",
            "json",
        ]
    )
    assert res.returncode != 3, res.stderr
    names = _circuit_names(res)
    assert "measurement_coverage" not in names
    assert "two_qubit_noise_operand_symmetry" in names


def test_selecting_a_circuit_check_outside_the_profile_exits_3(stim_file):
    res = _run(
        [
            "check",
            "--circuit",
            str(stim_file),
            "--profile",
            "surface-code-circuit",
            "--check",
            "unheralded_leakage",
        ]
    )
    assert res.returncode == 3
    assert "outside profile" in res.stderr


def test_unknown_profile_exits_3(stim_file):
    res = _run(["check", "--circuit", str(stim_file), "--profile", "no-such"])
    assert res.returncode == 3


def test_explicit_selection_of_an_opt_in_check_still_works(stim_file):
    res = _run(
        [
            "check",
            "--circuit",
            str(stim_file),
            "--check",
            "two_qubit_noise_operand_symmetry",
            "--format",
            "json",
        ]
    )
    assert res.returncode != 3, res.stderr
    assert _circuit_names(res) == {"two_qubit_noise_operand_symmetry"}


def test_surface_code_circuit_equals_surface_code_on_a_dem(tmp_path):
    dem = tmp_path / "x.dem"
    dem.write_text("error(0.1) D0 L0\ndetector D0\n")
    a = _run(["check", str(dem), "--profile", "surface-code", "--format", "json"])
    b = _run(
        ["check", str(dem), "--profile", "surface-code-circuit", "--format", "json"]
    )
    assert a.returncode == b.returncode
    names = lambda r: sorted(
        x["name"] for x in json.loads(r.stdout)["results"]
    )  # noqa: E731
    assert names(a) == names(b)


# ---------------------------------------------------------------------------
# Deltakit-Stim circuits under --circuit (leakage profile)
# ---------------------------------------------------------------------------

_LEAKY = (
    "R 0 1\nLEAKAGE(0.1) 0\nCZ 0 1\nHERALD_LEAKAGE_EVENT 0\nM 0 1\n"
    "DETECTOR(0, 0) rec[-2]\nDETECTOR(1, 0) rec[-1]\nDETECTOR rec[-3]\n"
)


def test_leakage_profile_reaches_the_leakage_checks(tmp_path):
    pytest.importorskip("deltakit_stim")
    path = tmp_path / "leaky.stim"
    path.write_text(_LEAKY)
    res = _run(
        ["check", "--circuit", str(path), "--profile", "leakage", "--format", "json"]
    )
    assert res.returncode != 3, res.stderr
    results = {r["name"]: r for r in json.loads(res.stdout)["results"]}
    # No RELAX after the leakage: a verdict, not a skip.
    assert results["leakage_relaxation_coverage"]["status"] == "verdict"
    assert results["leakage_relaxation_coverage"]["passed"] is False
    assert results["unheralded_leakage"]["passed"] is True
    # Checks that need a plain stim.Circuit skip explicitly.
    assert results["record_lookback"]["status"] == "skipped"
    assert "Deltakit-Stim" in results["record_lookback"]["message"]


def test_deltakit_text_without_the_package_exits_3_with_a_pointer(
    tmp_path, monkeypatch
):
    import emlint.circuits.frontend as frontend

    monkeypatch.setattr(frontend, "_deltakit_module", lambda: None)
    path = tmp_path / "leaky.stim"
    path.write_text(_LEAKY)
    res = _run(["check", "--circuit", str(path), "--profile", "leakage"])
    assert res.returncode == 3
    assert "deltakit_stim" in res.stderr


def test_unparseable_text_keeps_stim_error(tmp_path):
    path = tmp_path / "bad.stim"
    path.write_text("NOT_A_GATE 0\n")
    res = _run(["check", "--circuit", str(path)])
    assert res.returncode == 3
    assert "NOT_A_GATE" in res.stderr
    # Plain Stim syntax errors do not append the deltakit_stim pointer.
    assert "deltakit_stim" not in res.stderr


def test_selecting_opt_in_circuit_check_outside_dem_profile_or_full_set_exits_3(
    stim_file,
):
    # Regression (M1): DEM profile with enabled_circuit_checks=None still allows
    # only DEFAULT_CIRCUIT_CHECKS; selecting an opt-in circuit check exits 3.
    res_dem = _run(
        [
            "check",
            "--circuit",
            str(stim_file),
            "--profile",
            "surface-code",
            "--check",
            "unheralded_leakage",
        ]
    )
    assert res_dem.returncode == 3
    assert "outside profile" in res_dem.stderr

    # Selecting all 11 circuit checks must not bypass profile enforcement.
    res_all = _run(
        [
            "check",
            "--circuit",
            str(stim_file),
            "--profile",
            "surface-code-circuit",
            "--only",
            ",".join(CIRCUIT_CHECKS),
        ]
    )
    assert res_all.returncode == 3
    assert "outside profile" in res_all.stderr


def test_leakage_profile_without_circuit_exits_3(tmp_path):
    # Regression (M4): --profile leakage on a DEM run would silently run 0 leakage checks.
    dem = tmp_path / "x.dem"
    dem.write_text("error(0.1) D0 L0\ndetector D0\n")
    res = _run(["check", str(dem), "--profile", "leakage"])
    assert res.returncode == 3
    assert "--circuit" in res.stderr


def test_deltakit_parse_error_preserved_when_deltakit_installed(monkeypatch):
    # Regression (M2): when deltakit_stim is installed and input contains leakage
    # tokens, Deltakit-Stim's ValueError is preserved rather than masked by Stim's.
    import types

    import emlint.circuits.frontend as frontend

    class _FakeDKCircuit:
        def __init__(self, _text: str):
            raise ValueError("LEAKAGE probability 2.0 out of range [0, 1]")

    fake_dk = types.SimpleNamespace(Circuit=_FakeDKCircuit)
    monkeypatch.setattr(frontend, "_deltakit_module", lambda: fake_dk)
    with pytest.raises(ValueError, match="probability 2.0 out of range"):
        frontend._parse_text("R 0\nLEAKAGE(2.0) 0\nM 0\n")
