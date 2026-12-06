"""Regressions for ``unheralded_leakage`` heralded-source confirmation.

A herald that a DETECTOR references does not always bring the leakage into
the Deltakit-Stim DEM; the check confirms heralded sources against the DEM.
Real-Deltakit tests skip without the optional ``deltakit_stim`` package; the
mock-module regression tests at the bottom always run.
"""

from __future__ import annotations

import re
import sys
import types

import pytest
from helpers import assert_failed

from emlint.circuits import check_unheralded_leakage


@pytest.fixture
def dk():
    return pytest.importorskip("deltakit_stim")


def _run(dk, text: str):
    return check_unheralded_leakage(dk.Circuit(text))


# ---------------------------------------------------------------------------
# Passing cases (real deltakit_stim)
# ---------------------------------------------------------------------------


def test_pure_herald_detector_passes(dk):
    r = _run(
        dk,
        "R 0\nLEAKAGE(0.1) 0\nHERALD_LEAKAGE_EVENT 0\nM 0\n"
        "DETECTOR rec[-2]\nDETECTOR rec[-1]\n",
    )
    assert r.passed


def test_mixed_detector_that_still_reaches_the_dem_passes(dk):
    # With an entangled partner the mixed detector does carry the leakage.
    r = _run(
        dk,
        "R 0 1\nLEAKAGE(0.1) 0\nCZ 0 1\nHERALD_LEAKAGE_EVENT 0\nM 0 1\n"
        "DETECTOR rec[-3] rec[-2]\nDETECTOR rec[-1]\n",
    )
    assert r.passed


def test_repeat_body_is_confirmed(dk):
    r = _run(
        dk,
        "R 0 1\nREPEAT 3 {\n  LEAKAGE(0.1) 0 1\n  CZ 0 1\n  HERALD_LEAKAGE_EVENT 0 1\n"
        "  M 0 1\n  DETECTOR rec[-4]\n  DETECTOR rec[-3]\n  DETECTOR rec[-2]\n"
        "  DETECTOR rec[-1]\n  R 0 1\n}\n",
    )
    assert r.passed


def test_transport_originated_heralded_leakage_passes(dk):
    # Regression (B6): qubit 1 leaks only via CZ transport, with no direct LEAKAGE.
    r = _run(
        dk,
        "R 0 1\nLEAKAGE(0.1) 0\nCZ(0.5, 0, 0, 0) 0 1\n"
        "HERALD_LEAKAGE_EVENT 0 1\nM 0 1\n"
        "DETECTOR rec[-4]\nDETECTOR rec[-3]\nDETECTOR rec[-2]\nDETECTOR rec[-1]\n",
    )
    assert r.passed


# ---------------------------------------------------------------------------
# Failing cases (real deltakit_stim)
# ---------------------------------------------------------------------------


def test_herald_only_in_a_mixed_detector_fails(dk):
    r = assert_failed(
        _run(
            dk,
            "R 0\nLEAKAGE(0.1) 0\nHERALD_LEAKAGE_EVENT 0\nM 0\n"
            "DETECTOR rec[-2] rec[-1]\n",
        )
    )
    assert r.status == "verdict" and r.severity == "warning"
    assert r.counter_example_data["violations"][0]["herald_not_in_dem"] is True
    assert "DEM does not change" in r.counter_example


def test_leaked_measurement_in_no_detector_fails(dk):
    r = assert_failed(
        _run(dk, "R 0\nLEAKAGE(0.1) 0\nHERALD_LEAKAGE_EVENT 0\nM 0\nDETECTOR rec[-2]\n")
    )
    assert r.status == "verdict" and r.severity == "warning"
    assert r.counter_example_data["violations"][0]["herald_not_in_dem"] is True


def test_multi_site_working_and_broken_herald_on_same_qubit_fails(dk):
    # Regression (B7): Round 1 valid pure herald must not mask Round 2 mixed detector.
    r = assert_failed(
        _run(
            dk,
            "R 0\nLEAKAGE(0.1) 0\nHERALD_LEAKAGE_EVENT 0\nM 0\n"
            "DETECTOR rec[-2]\nDETECTOR rec[-1]\n"
            "R 0\nLEAKAGE(0.1) 0\nHERALD_LEAKAGE_EVENT 0\nM 0\n"
            "DETECTOR rec[-2] rec[-1]\n",
        )
    )
    assert r.status == "verdict" and r.severity == "warning"
    assert r.counter_example_data["violations"][0]["herald_not_in_dem"] is True


# ---------------------------------------------------------------------------
# Deterministic mock regressions (run without deltakit_stim installed)
# ---------------------------------------------------------------------------


def test_record_controlled_transport_survives_source_stripping(dk):
    """A transport gate with a ``rec[...]`` control is rewritten as valid text.

    Above 256 heralded sources the check confirms each one by stripping it and
    re-parsing the circuit. A kept non-qubit pair used to print as
    ``stim.target_rec(-1)``, which does not parse, turning a pass into a false
    inconclusive.
    """
    body = (
        "  R 0 1 2\n  M 2\n  LEAKAGE(0.1) 0\n  CZ(0.1, 0, 0, 0) rec[-1] 2 0 1\n"
        "  HERALD_LEAKAGE_EVENT 0 1\n  M 0 1\n  DETECTOR rec[-4]\n"
        "  DETECTOR rec[-3]\n  DETECTOR rec[-2]\n  DETECTOR rec[-1]\n"
    )
    once = _run(dk, f"REPEAT 1 {{\n{body}}}\n")
    assert once.passed
    many = _run(dk, f"REPEAT 257 {{\n{body}}}\n")
    assert many.passed and many.status == "verdict", many.message


def test_format_target_round_trips_through_circuit_text():
    """Every target kind kept by the stripper re-parses to the same target."""
    import stim

    from emlint.circuits.leakage import _format_target

    circuit = stim.Circuit("M 0\nCX rec[-1] 1 sweep[3] 2\nM !4")
    targets = circuit[1].targets_copy() + circuit[2].targets_copy()
    for target in targets:
        text = _format_target(target)
        assert "stim." not in text
    rebuilt = stim.Circuit(
        "M 0\nCX "
        + " ".join(_format_target(t) for t in circuit[1].targets_copy())
        + "\nM "
        + _format_target(circuit[2].targets_copy()[0])
    )
    assert rebuilt == circuit


def _install_fake_deltakit(monkeypatch, dem_fn):
    """Install a minimal fake ``_fake_dk`` module whose Circuit parses text."""

    class FakeTarget:
        def __init__(self, tok: str):
            self._raw = tok
            self.is_combiner = False
            self.is_sweep_bit_target = False
            if tok.startswith("rec[") and tok.endswith("]"):
                self.is_measurement_record_target = True
                self.is_qubit_target = False
                self.value = int(tok[4:-1])
            else:
                self.is_measurement_record_target = False
                self.is_qubit_target = True
                self.value = int(tok)

        def __str__(self) -> str:
            return self._raw

    class FakeInst:
        def __init__(self, name: str, args: list[float], targets: list[FakeTarget]):
            self.name = name
            self._args = args
            self._targets = targets

        def gate_args_copy(self) -> list[float]:
            return list(self._args)

        def targets_copy(self) -> list[FakeTarget]:
            return list(self._targets)

        def __str__(self) -> str:
            a = f"({', '.join(repr(x) for x in self._args)})" if self._args else ""
            t = " ".join(str(x) for x in self._targets)
            return f"{self.name}{a} {t}".strip()

    class FakeGateData:
        def __init__(self, name: str):
            self.produces_measurements = name in ("M", "HERALD_LEAKAGE_EVENT")
            self.is_two_qubit_gate = name in ("CZ", "CX")
            self.is_reset = name == "R"
            self.is_unitary = name in ("CZ", "CX", "H")

    class Circuit:
        def __init__(self, text: str):
            self.text = text
            self._insts: list[FakeInst] = []
            for raw in text.splitlines():
                s = raw.strip()
                if not s:
                    continue
                m = re.match(r"^([A-Z_]+)(?:\(([^)]*)\))?\s*(.*)$", s)
                assert m is not None, f"unparsed line: {s}"
                name, arg_s, rest = m.groups()
                args = (
                    [float(x.strip()) for x in arg_s.split(",") if x.strip()]
                    if arg_s
                    else []
                )
                targets = [FakeTarget(tok) for tok in rest.split()]
                self._insts.append(FakeInst(name, args, targets))

        def __iter__(self):
            return iter(self._insts)

        def __str__(self) -> str:
            return "\n".join(str(i) for i in self._insts)

        def detector_error_model(self):
            return dem_fn(self)

    mod = types.ModuleType("_fake_dk")
    mod.Circuit = Circuit  # type: ignore[attr-defined]
    mod.gate_data = FakeGateData  # type: ignore[attr-defined]
    Circuit.__module__ = "_fake_dk"
    monkeypatch.setitem(sys.modules, "_fake_dk", mod)
    return mod


def test_mock_transport_originated_leakage_passes(monkeypatch):
    # Regression (B6): qubit 1 leaks only via CZ(0.5, 0, 0, 0) 0 1, and in
    # Deltakit-Stim 0.2.7 the DEM reflects only direct LEAKAGE instructions
    # (not CZ transport arguments). A properly heralded transport-leaked qubit
    # must pass, while an unheralded one still fails structurally.
    def dem_fn(circ):
        events = []
        for inst in circ:
            if inst.name == "LEAKAGE" and inst.gate_args_copy()[0] > 0:
                events.append(f"L:{[t.value for t in inst.targets_copy()]}")
        return "\n".join(events)

    mod = _install_fake_deltakit(monkeypatch, dem_fn)
    text_heralded = (
        "R 0 1\nLEAKAGE(0.1) 0\nCZ(0.5, 0, 0, 0) 0 1\n"
        "HERALD_LEAKAGE_EVENT 0 1\nM 0 1\n"
        "DETECTOR rec[-4]\nDETECTOR rec[-3]\nDETECTOR rec[-2]\nDETECTOR rec[-1]\n"
    )
    r = check_unheralded_leakage(mod.Circuit(text_heralded))
    assert r.passed and r.status == "verdict"

    text_unheralded_q1 = (
        "R 0 1\nLEAKAGE(0.1) 0\nCZ(0.5, 0, 0, 0) 0 1\n"
        "HERALD_LEAKAGE_EVENT 0\nM 0 1\n"
        "DETECTOR rec[-3]\nDETECTOR rec[-2]\nDETECTOR rec[-1]\n"
    )
    r_fail = assert_failed(check_unheralded_leakage(mod.Circuit(text_unheralded_q1)))
    assert [v["qubit"] for v in r_fail.counter_example_data["violations"]] == [1]


def test_mock_multi_site_working_plus_broken_herald_fails(monkeypatch):
    # Regression (B7): Round 1 has pure herald (enters DEM), Round 2 has mixed
    # detector (absent from DEM). Per-source confirmation catches Round 2.
    def dem_fn(circ):
        insts = list(circ)
        # Emit DEM line only for the first LEAKAGE (before index 5), mimicking
        # Round 1 reaching the DEM while Round 2's mixed detector cancels out.
        leaks = [i for i, inst in enumerate(insts) if inst.name == "LEAKAGE"]
        # If there are 2 LEAKAGE lines, only index 1 contributes; if index 1 was
        # stripped, the remaining line is the Round-2 one (does NOT contribute).
        # Identify Round 1 by checking whether DETECTOR rec[-2] (pure) follows it.
        active = []
        for idx in leaks:
            window = insts[idx : idx + 6]
            if any(w.name == "DETECTOR" and len(w.targets_copy()) == 1 for w in window):
                active.append(f"error(0.1) D{idx}")
        return "\n".join(active)

    mod = _install_fake_deltakit(monkeypatch, dem_fn)
    text = (
        "R 0\nLEAKAGE(0.1) 0\nHERALD_LEAKAGE_EVENT 0\nM 0\n"
        "DETECTOR rec[-2]\nDETECTOR rec[-1]\n"
        "R 0\nLEAKAGE(0.1) 0\nHERALD_LEAKAGE_EVENT 0\nM 0\n"
        "DETECTOR rec[-2] rec[-1]\n"
    )
    r = assert_failed(check_unheralded_leakage(mod.Circuit(text)))
    assert r.status == "verdict" and r.severity == "warning"
    v = r.counter_example_data["violations"][0]
    assert v["qubit"] == 0 and v["sources"] == 1 and v["herald_not_in_dem"] is True


def test_mock_structural_failure_preserved_on_dem_error_and_merged_without_clobber(
    monkeypatch,
):
    # Regression (L3-03): proven structural failure on qubit 1 must NOT be
    # discarded into inconclusive when detector_error_model() raises.
    def dem_raises(_circ):
        raise ValueError("gauge detector")

    mod_err = _install_fake_deltakit(monkeypatch, dem_raises)
    text_mixed_qubits = (
        "R 0 1\nLEAKAGE(0.1) 0 1\nHERALD_LEAKAGE_EVENT 0\nM 0 1\n"
        "DETECTOR rec[-3]\nDETECTOR rec[-2]\nDETECTOR rec[-1]\n"
    )
    r_err = assert_failed(check_unheralded_leakage(mod_err.Circuit(text_mixed_qubits)))
    assert r_err.status == "verdict" and r_err.severity == "warning"
    assert [v["qubit"] for v in r_err.counter_example_data["violations"]] == [1]
    assert "dem_confirmation_incomplete" in r_err.counter_example_data

    # Regression (L3-04): qubit 0 has BOTH an unheralded source (herald without
    # detector in Round 1) AND an unconfirmed heralded source (Round 2).
    # Merging must keep sources=2, first_instruction from Round 1, and both flags.
    mod_const = _install_fake_deltakit(monkeypatch, lambda _c: "")
    text_both = (
        "R 0\nLEAKAGE(0.1) 0\nHERALD_LEAKAGE_EVENT 0\nM 0\n"
        "R 0\nLEAKAGE(0.1) 0\nHERALD_LEAKAGE_EVENT 0\nM 0\n"
        "DETECTOR rec[-2] rec[-1]\n"
    )
    r_both = assert_failed(check_unheralded_leakage(mod_const.Circuit(text_both)))
    v = r_both.counter_example_data["violations"][0]
    assert v["qubit"] == 0
    assert v["sources"] == 2
    assert v["first_instruction"] == 1
    assert v["herald_without_detector"] is True
    assert v["herald_not_in_dem"] is True


# ---------------------------------------------------------------------------
# The per-qubit fallback keeps pair order
# ---------------------------------------------------------------------------

_OVERLAPPING_TRANSPORT_BODY = """  R 0 1 2
  X_ERROR(0.1) 0
  CX(0.1, 0, 0, 0) 0 1 1 2
  M 1 2
  DETECTOR rec[-2]
  DETECTOR rec[-1]
  R 0
  LEAKAGE(0.1) 0
  HERALD_LEAKAGE_EVENT 0
  M 0
  DETECTOR rec[-2] rec[-1]
"""


def test_strip_source_keeps_the_order_of_overlapping_pairs(dk):
    from emlint.circuits.leakage import _strip_source_from_inst

    inst = dk.Circuit("CX(0.1, 0, 0, 0) 2 3 0 1 1 2")[0]
    assert _strip_source_from_inst(inst, dk, 0) == [
        "CX(0.1, 0.0, 0.0, 0.0) 2 3",
        "CX 0 1",
        "CX(0.1, 0.0, 0.0, 0.0) 1 2",
    ]


def test_per_qubit_fallback_flags_a_mixed_herald_behind_overlapping_transport(
    dk, monkeypatch
):
    # Two sources on one qubit with a limit of 1 take the per-qubit path.
    # Reordering CX 0 1 1 2 used to change the DEM for an unrelated reason, so
    # the broken herald (only in a mixed detector) passed.
    import emlint.circuits.leakage as leakage

    monkeypatch.setattr(leakage, "_MAX_DEM_CONFIRMATIONS", 1)
    r = _run(dk, f"REPEAT 2 {{\n{_OVERLAPPING_TRANSPORT_BODY}}}\n")
    assert_failed(r)
    assert "do not change the Deltakit-Stim DEM" in r.message
