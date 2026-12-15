"""Tests for ``emlint.relate`` and relation predicates (R4, R1a, R1b)."""

from __future__ import annotations

import dataclasses
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
import stim
from helpers import assert_failed

import emlint
from emlint.checks import ALL_CHECKS
from emlint.model import ErrorMechanism
from emlint.report import PropertyResult, Report
from emlint.relate import (
    RELATION_PREDICATES,
    relation_complete_support,
    relation_index_domain,
    relation_justified_support,
)


def _toy_circuit() -> stim.Circuit:
    return stim.Circuit("""
        R 0 1
        X_ERROR(0.01) 0 1
        M 0 1
        DETECTOR rec[-2]
        DETECTOR rec[-1]
        OBSERVABLE_INCLUDE(0) rec[-1]
        """)


def _drop_decomposed_hyperedges(
    dem_text: str,
) -> tuple[str, set[tuple[frozenset[int], frozenset[int]]]]:
    """Apply ``systemic_drop_decomposed_hyperedges`` and return (mutated_dem, missing_sigs)."""
    kept_lines: list[str] = []
    for line in dem_text.splitlines():
        if line.lstrip().startswith("error(") and "^" in line:
            continue
        kept_lines.append(line)
    clean_dem = emlint.frontends.from_stim_dem(stim.DetectorErrorModel(dem_text))
    mutated_text = "\n".join(kept_lines) + "\n"
    mutated_dem = emlint.frontends.from_stim_dem(stim.DetectorErrorModel(mutated_text))
    clean_sigs = {(m.detectors, m.observables) for m in clean_dem.flattened()}
    mutated_sigs = {(m.detectors, m.observables) for m in mutated_dem.flattened()}
    return mutated_text, clean_sigs - mutated_sigs


def test_stratification_invariant() -> None:
    """Relation predicates never enter ALL_CHECKS."""
    assert set(RELATION_PREDICATES) == {
        "relation_index_domain",
        "relation_justified_support",
        "relation_complete_support",
        "relation_probability_policy",
    }
    assert not (set(RELATION_PREDICATES) & set(ALL_CHECKS))


def test_relation_intent_context_validation() -> None:
    for valid in ("derived", "support_faithful", "extended"):
        ctx = emlint.parse_context({"relation_intent": valid})
        assert ctx.relation_intent == valid

    with pytest.raises(ValueError, match="relation_intent"):
        emlint.parse_context({"relation_intent": "derive"})

    with pytest.raises(ValueError, match="Unknown context key"):
        emlint.parse_context({"relation_intnet": "derived"})


def test_missing_relation_intent_is_inconclusive() -> None:
    circuit = _toy_circuit()
    dem = circuit.detector_error_model()
    report = emlint.relate(dem, circuit)

    assert len(report.results) == 4
    support = [r for r in report.results if r.name != "relation_probability_policy"]
    assert all(r.status == "inconclusive" for r in support)
    probability = report.results[-1]
    assert probability.name == "relation_probability_policy"
    # Warning-grade: an absent declaration skips it (RELATIONAL_CHECKS.md R2).
    assert probability.status == "skipped" and probability.severity == "warning"
    assert all(not r.passed for r in report.results)
    assert report.has_inconclusive()
    assert report.has_warnings()
    assert not report.has_errors()
    assert report.all_passed()


def test_toy_trio_faithful_pruned_hallucinated() -> None:
    circuit = _toy_circuit()
    faithful_dem = circuit.detector_error_model()

    # 1. Faithful
    r_faithful = emlint.relate(
        faithful_dem, circuit, context={"relation_intent": "derived"}
    )
    assert r_faithful.all_passed()
    assert not r_faithful.has_errors()
    assert not r_faithful.has_warnings()
    assert r_faithful.diagnostics["reference_derivation"] == {
        "decompose_errors": False,
        "approximate_disjoint_errors": True,
        "flatten_loops": True,
    }
    banner_text = emlint.format_text(r_faithful)
    assert "Relational analysis" in banner_text
    assert "DEM-only analysis" not in banner_text

    # 2. Pruned (delete D0 mechanism)
    pruned_lines = [
        ln
        for ln in str(faithful_dem).splitlines()
        if ln.strip() and not ln.strip().endswith(" D0")
    ]
    assert len(pruned_lines) == 1
    r_pruned = emlint.relate(
        "\n".join(pruned_lines), circuit, context={"relation_intent": "derived"}
    )
    assert r_pruned.has_errors()
    by_name = {r.name: r for r in r_pruned.results}
    assert by_name["relation_index_domain"].passed
    assert by_name["relation_justified_support"].passed
    r1b = by_name["relation_complete_support"]
    assert not r1b.passed
    assert r1b.severity == "error"
    assert r1b.counter_example is not None
    assert r1b.counter_example_data is not None
    assert r1b.counter_example_data["missing_count"] == 1
    assert r1b.counter_example_data["missing_signatures"] == [
        {"detectors": [0], "observables": []}
    ]

    # 3. Hallucinated (add D0 D1 mechanism)
    hallucinated_text = str(faithful_dem) + "\nerror(0.01) D0 D1\n"
    r_hallucinated = emlint.relate(
        hallucinated_text, circuit, context={"relation_intent": "derived"}
    )
    assert r_hallucinated.has_errors()
    by_name_h = {r.name: r for r in r_hallucinated.results}
    r1a = by_name_h["relation_justified_support"]
    assert not r1a.passed
    assert r1a.severity == "error"
    assert r1a.counter_example is not None
    assert r1a.counter_example_data is not None
    assert r1a.counter_example_data["extra_signatures"] == [
        {"detectors": [0, 1], "observables": []}
    ]
    assert by_name_h["relation_complete_support"].passed

    # Under extended intent, extra mechanism is skipped for R1a and passes R1b.
    r_extended = emlint.relate(
        hallucinated_text, circuit, context={"relation_intent": "extended"}
    )
    by_name_ext = {r.name: r for r in r_extended.results}
    assert by_name_ext["relation_justified_support"].status == "skipped"
    assert by_name_ext["relation_complete_support"].passed
    assert r_extended.all_passed()
    assert not r_extended.has_errors()
    assert not r_extended.has_warnings()


def test_support_faithful_allows_refitted_probabilities() -> None:
    circuit = _toy_circuit()
    refitted_dem = str(circuit.detector_error_model()).replace("0.01", "0.025")
    report = emlint.relate(
        refitted_dem, circuit, context={"relation_intent": "support_faithful"}
    )
    assert report.all_passed()
    assert not report.has_errors()


def test_r4_index_domain_failure_makes_r1_inconclusive() -> None:
    circuit = _toy_circuit()
    bad_dem = str(circuit.detector_error_model()) + "\nerror(0.01) D99 L5\n"
    report = emlint.relate(bad_dem, circuit, context={"relation_intent": "derived"})
    by_name = {r.name: r for r in report.results}

    r4 = by_name["relation_index_domain"]
    assert not r4.passed
    assert r4.status == "verdict"
    assert r4.severity == "error"
    assert r4.counter_example is not None
    assert r4.counter_example_data is not None
    assert r4.counter_example_data["out_of_range_detectors"] == list(range(2, 100))
    assert r4.counter_example_data["out_of_range_observables"] == [1, 2, 3, 4, 5]

    assert by_name["relation_justified_support"].status == "inconclusive"
    assert by_name["relation_complete_support"].status == "inconclusive"
    assert report.has_errors()


def test_repeat_blocks_flattened_on_both_sides() -> None:
    circuit = stim.Circuit("""
        REPEAT 3 {
            R 0
            X_ERROR(0.01) 0
            M 0
            DETECTOR rec[-1]
        }
        OBSERVABLE_INCLUDE(0) rec[-1]
        """)
    dem = circuit.detector_error_model(flatten_loops=False)
    report = emlint.relate(
        dem, circuit, context={"relation_intent": "derived"}, flatten_loops=True
    )
    assert report.all_passed()
    assert not report.has_errors()


def test_standalone_predicate_signatures() -> None:
    circuit = _toy_circuit()
    model = emlint.frontends.from_stim_dem(circuit.detector_error_model())
    assert relation_index_domain(circuit, model).passed
    assert relation_justified_support(circuit, model).passed
    assert relation_complete_support(circuit, model).passed


@pytest.mark.parametrize(
    "code_task",
    [
        "surface_code:rotated_memory_z",
        "surface_code:rotated_memory_x",
        "surface_code:unrotated_memory_z",
    ],
)
def test_issue255_systemic_drop_decomposed_hyperedges_acceptance(
    code_task: str,
) -> None:
    """Acceptance test for systemic drops of decomposed hyperedges.

    ``dropped_hyperedges_reported == dropped_hyperedges_injected`` on the three
    d=3 bases where strong BP/OSD showed logical-error-rate impact.
    """
    circuit = stim.Circuit.generated(
        code_task,
        distance=3,
        rounds=3,
        after_clifford_depolarization=0.001,
        before_measure_flip_probability=0.001,
        after_reset_flip_probability=0.001,
    )
    clean_dem = circuit.detector_error_model(decompose_errors=True)
    mutated_dem_text, dropped_sigs = _drop_decomposed_hyperedges(str(clean_dem))
    assert len(dropped_sigs) > 0

    report = emlint.relate(
        mutated_dem_text,
        circuit,
        context={"relation_intent": "derived"},
        decompose_errors=True,
    )
    assert report.has_errors()
    r1b = next(r for r in report.results if r.name == "relation_complete_support")
    assert not r1b.passed
    assert r1b.severity == "error"
    assert r1b.counter_example is not None
    assert r1b.counter_example_data is not None

    reported_sigs = {
        (frozenset(item["detectors"]), frozenset(item["observables"]))
        for item in r1b.counter_example_data["missing_signatures"]
    }
    assert reported_sigs == dropped_sigs
    assert r1b.counter_example_data["missing_count"] == len(dropped_sigs)


def test_cli_relate_exit_codes(tmp_path: Path) -> None:
    circuit = _toy_circuit()
    dem_path = tmp_path / "toy.dem"
    circ_path = tmp_path / "toy.stim"
    dem_path.write_text(str(circuit.detector_error_model()), encoding="utf-8")
    circ_path.write_text(str(circuit), encoding="utf-8")

    # Exit 0 on faithful pair with relation_intent=derived
    res_ok = subprocess.run(
        [
            sys.executable,
            "-m",
            "emlint.cli",
            "relate",
            str(dem_path),
            str(circ_path),
            "--context",
            "relation_intent=derived",
            "--format",
            "json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_ok.returncode == 0
    payload = json.loads(res_ok.stdout)
    assert payload["all_passed"] is True
    assert payload["diagnostics"]["reference_derivation"]["decompose_errors"] is False

    # Exit 2 when relation_intent is omitted
    res_inc = subprocess.run(
        [
            sys.executable,
            "-m",
            "emlint.cli",
            "relate",
            str(dem_path),
            str(circ_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_inc.returncode == 2

    # Exit 3 on invalid relation_intent
    res_bad_ctx = subprocess.run(
        [
            sys.executable,
            "-m",
            "emlint.cli",
            "relate",
            str(dem_path),
            str(circ_path),
            "--context",
            "relation_intent=typo",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_bad_ctx.returncode == 3


@pytest.mark.parametrize("swap", [False, True], ids=["bad_dem", "swapped_args"])
def test_cli_relate_unparseable_input_is_exit_3(tmp_path: Path, swap: bool) -> None:
    # Stim raises IndexError on an unrecognized instruction; the CLI must exit
    # 3 (unlintable input), never with a traceback and exit 1 (error found).
    circ_path = tmp_path / "toy.stim"
    circ_path.write_text(str(_toy_circuit()), encoding="utf-8")
    bad_path = tmp_path / "bad.dem"
    bad_path.write_text("hello world\n", encoding="utf-8")
    first, second = (circ_path, bad_path) if swap else (bad_path, circ_path)
    res = subprocess.run(
        [sys.executable, "-m", "emlint.cli", "relate", str(first), str(second)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 3
    assert "Traceback" not in res.stderr
    assert "unable to relate inputs" in res.stderr


def test_derived_intent_compares_probabilities(tmp_path: Path) -> None:
    """A DEM whose every probability differs from the
    derivation fails relation_probability_policy at warning (exit 2) under
    relation_intent=derived; JSON says probabilities were compared."""
    from emlint.cli import main

    circuit = _toy_circuit()
    derived = circuit.detector_error_model()
    changed = stim.DetectorErrorModel()
    for inst in derived.flattened():
        if inst.type == "error":
            changed.append("error", [0.25], inst.targets_copy())
        else:
            changed.append(inst)
    assert str(changed) != str(derived)
    dem_path = tmp_path / "changed.dem"
    circ_path = tmp_path / "toy.stim"
    dem_path.write_text(str(changed), encoding="utf-8")
    circ_path.write_text(str(circuit), encoding="utf-8")

    def run(fmt: str, intent: str) -> tuple[str, int]:
        import contextlib
        import io

        out = io.StringIO()
        old_argv = sys.argv
        sys.argv = ["emlint", "relate", str(dem_path), str(circ_path)]
        sys.argv += ["--context", f"relation_intent={intent}", "--format", fmt]
        try:
            with contextlib.redirect_stdout(out):
                main()
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 0
        finally:
            sys.argv = old_argv
        return out.getvalue(), code

    json_out, json_code = run("json", "derived")
    assert json_code == 2
    payload = json.loads(json_out)
    relation = payload["diagnostics"]["relation"]
    assert relation["probabilities_compared"] is True
    assert relation["probability_tolerance_mode"] == "absolute"

    # support_faithful: probabilities may be refitted, so R2 is skipped and
    # the run discloses that probabilities were not compared.
    text_out, text_code = run("text", "support_faithful")
    assert text_code == 0
    assert "probabilities not compared" in text_out

    report = emlint.relate(changed, circuit, context={"relation_intent": "derived"})
    r2 = next(r for r in report.results if r.name == "relation_probability_policy")
    assert not r2.passed and r2.status == "verdict" and r2.severity == "warning"
    data = r2.counter_example_data
    assert data["mismatched_count"] == data["shared_count"] > 0

    exact = emlint.relate(derived, circuit, context={"relation_intent": "derived"})
    assert exact.all_passed()


def test_probability_policy_merges_same_signature_mechanisms() -> None:
    """Two mechanisms with one signature compare as p ⊕ q, so a DEM that
    splits the reference's merged mechanism in two still passes."""
    circuit = stim.Circuit(
        "R 0 1\nX_ERROR(0.1) 0\nX_ERROR(0.2) 0\nM 0 1\n"
        "DETECTOR rec[-2]\nDETECTOR rec[-1]\nOBSERVABLE_INCLUDE(0) rec[-1]"
    )
    merged = 0.1 + 0.2 - 2 * 0.1 * 0.2
    split = stim.DetectorErrorModel(
        "error(0.1) D0\nerror(0.2) D0\ndetector D1\nlogical_observable L0"
    )
    ctx = {"relation_intent": "derived"}
    r2 = emlint.relate(split, circuit, context=ctx).results[-1]
    assert r2.passed, r2.message
    wrong = stim.DetectorErrorModel(
        f"error({merged + 0.01}) D0\ndetector D1\nlogical_observable L0"
    )
    assert not emlint.relate(wrong, circuit, context=ctx).results[-1].passed


def test_probability_policy_tolerance_modes_and_validation() -> None:
    circuit = _toy_circuit()
    derived = circuit.detector_error_model()
    ctx = {"relation_intent": "derived"}
    # Every probability scaled by 1.001: within a 1e-2 relative tolerance,
    # outside a 1e-9 absolute one.
    scaled = stim.DetectorErrorModel()
    for inst in derived.flattened():
        if inst.type == "error":
            scaled.append("error", [inst.args_copy()[0] * 1.001], inst.targets_copy())
        else:
            scaled.append(inst)
    rel = emlint.relate(
        scaled,
        circuit,
        context=ctx,
        probability_tolerance=1e-2,
        probability_tolerance_mode="relative",
    ).results[-1]
    assert rel.passed and "no error bound" in rel.message
    tight = emlint.relate(
        scaled, circuit, context=ctx, probability_tolerance=1e-9
    ).results[-1]
    assert not tight.passed
    for bad in (-1e-3, 1.0, float("nan"), True, "0.1"):
        with pytest.raises(ValueError, match="probability_tolerance"):
            emlint.relate(derived, circuit, context=ctx, probability_tolerance=bad)
    with pytest.raises(ValueError, match="probability_tolerance_mode"):
        emlint.relate(derived, circuit, context=ctx, probability_tolerance_mode="ratio")


def test_probability_policy_inconclusive_when_index_domain_fails() -> None:
    circuit = _toy_circuit()
    dem = stim.DetectorErrorModel("error(0.1) D99")
    report = emlint.relate(dem, circuit, context={"relation_intent": "derived"})
    r2 = report.results[-1]
    assert r2.status == "inconclusive" and r2.severity == "warning"


# Size limit and the decomposition disclosure.


def test_relate_is_inconclusive_above_the_size_limit_without_expanding():
    # A 6-line circuit and a 4-line folded DEM that flatten to 10^8: this
    # used to take hours. Every predicate is inconclusive and nothing is
    # derived.
    circuit = stim.Circuit(
        "R 0 1\nREPEAT 100000000 {\n X_ERROR(0.01) 0\n CX 0 1\n M 1\n"
        " DETECTOR rec[-1]\n R 0 1\n}"
    )
    dem = circuit.detector_error_model(decompose_errors=True, flatten_loops=False)
    report = emlint.relate(dem, circuit, context={"relation_intent": "derived"})
    assert [r.status for r in report.results] == ["inconclusive"] * 4
    assert "input too large to relate" in report.results[0].message
    assert report.diagnostics["reference_derivation"]["not_derived"] == {
        "circuit_instructions": 500_000_001,
        "dem_mechanisms": 100_000_000,
        "dem_detectors": 100_000_000,
    }
    assert report.num_error_mechanisms == 100_000_000


def test_relate_size_limit_applies_to_an_error_model_input():
    from emlint.frontends import from_stim_dem

    model = from_stim_dem(
        stim.DetectorErrorModel(
            "repeat 2000000 {\n error(0.1) D0\n}\ndetector D0\nlogical_observable L0"
        )
    )
    report = emlint.relate(
        model, _toy_circuit(), context={"relation_intent": "derived"}
    )
    assert [r.status for r in report.results] == ["inconclusive"] * 4
    assert "2,000,000 flattened DEM mechanisms" in report.results[0].message


def test_relate_discloses_that_decomposition_is_not_compared():
    c = stim.Circuit.generated(
        "surface_code:rotated_memory_x",
        distance=3,
        rounds=2,
        after_clifford_depolarization=0.01,
    )
    ref = str(c.detector_error_model(decompose_errors=True))
    # The probability's digits depend on the Stim version, so read them.
    match = re.search(r"error\(([0-9.e-]+)\) D1 D2 \^ D5", ref)
    assert match is not None
    old = match.group(0)
    bad = ref.replace(old, f"error({match.group(1)}) D1 ^ D2 D5", 1)
    report = emlint.relate(
        stim.DetectorErrorModel(bad), c, context={"relation_intent": "derived"}
    )
    # Documented limit: the merged support is equal, so the relation passes.
    assert all(r.passed for r in report.results)
    relation = report.diagnostics["relation"]
    assert relation["decomposition_compared"] is False
    assert "decomposition hints" in relation["reason"]


_UNTOUCHED = stim.Circuit(
    "R 0 1 2\nX_ERROR(0.1) 0\nM 0 1 2\nDETECTOR rec[-3]\nDETECTOR rec[-2]\n"
    "DETECTOR rec[-1]\nOBSERVABLE_INCLUDE(0) rec[-3]\nOBSERVABLE_INCLUDE(1) rec[-2]"
)


def test_derived_requires_equal_detector_and_observable_counts():
    # A derived DEM that omits the
    # circuit's untouched detectors and observables no longer passes.
    report = emlint.relate(
        stim.DetectorErrorModel("error(0.1) D0 L0"),
        _UNTOUCHED,
        context={"relation_intent": "derived"},
    )
    index = report.results[0]
    assert index.name == "relation_index_domain"
    assert_failed(index)
    assert index.counter_example == (
        "1 detector(s), reference 3; 1 observable(s), reference 2"
    )
    # The full derivation passes.
    full = _UNTOUCHED.detector_error_model(decompose_errors=True)
    assert all(
        r.passed
        for r in emlint.relate(
            full, _UNTOUCHED, context={"relation_intent": "derived"}
        ).results
    )


def test_support_faithful_keeps_the_one_way_range_check():
    report = emlint.relate(
        stim.DetectorErrorModel("error(0.1) D0 L0"),
        _UNTOUCHED,
        context={"relation_intent": "support_faithful"},
    )
    assert report.results[0].passed


def test_support_ignores_one_sided_signature_below_floor() -> None:
    """A probability-0 mechanism changes no distribution, so
    relation_justified_support
    discloses it instead of failing at error; a real extra one still fails."""
    circuit = stim.Circuit.generated(
        "repetition_code:memory",
        distance=3,
        rounds=3,
        after_clifford_depolarization=0.01,
    )
    derived = circuit.detector_error_model(decompose_errors=True)
    ctx = {"relation_intent": "derived"}
    zero = derived + stim.DetectorErrorModel("error(0) D0 D5")
    report = emlint.relate(zero, circuit, context=ctx)
    r1a = next(r for r in report.results if r.name == "relation_justified_support")
    assert r1a.passed, r1a.message
    assert "1 signature(s) on one side only" in r1a.message and "D0 D5" in r1a.message
    assert report.all_passed()
    real = derived + stim.DetectorErrorModel("error(0.001) D0 D5")
    r1a = next(
        r
        for r in emlint.relate(real, circuit, context=ctx).results
        if r.name == "relation_justified_support"
    )
    assert not r1a.passed and r1a.severity == "error"
    assert r1a.counter_example_data["ignored_below_floor_count"] == 0


def test_probability_policy_flags_rate_bug_hidden_by_absolute_tolerance() -> None:
    """A converter that writes q = p/3 instead of the exact Pauli-component rate
    (a real bug found by J. Luo and Y. Suzuki, arXiv:2611.20501).
    At p = 1e-4 every merged probability is within 1e-6 absolute, but the
    relative deviation exposes the bug; the exact DEM still passes."""
    p = 1e-4
    exact = stim.Circuit.generated(
        "surface_code:rotated_memory_z",
        distance=3,
        rounds=3,
        after_clifford_depolarization=p,
    )
    buggy = stim.Circuit()
    for inst in exact.flattened():
        if inst.name == "DEPOLARIZE1":
            for gate in ("X_ERROR", "Y_ERROR", "Z_ERROR"):
                buggy.append(gate, inst.targets_copy(), p / 3)
        elif inst.name == "DEPOLARIZE2":
            # Each of the 15 two-qubit Paulis as an independent error at p/15.
            targets = [t.value for t in inst.targets_copy()]
            for a, b in zip(targets[::2], targets[1::2]):
                for pa in "IXYZ":
                    for pb in "IXYZ":
                        if pa == pb == "I":
                            continue
                        paulis = [
                            stim.target_pauli(q, g)
                            for q, g in ((a, pa), (b, pb))
                            if g != "I"
                        ]
                        buggy.append("CORRELATED_ERROR", paulis, p / 15)
        else:
            buggy.append(inst)
    dem = buggy.detector_error_model(decompose_errors=True)
    ctx = {"relation_intent": "derived"}
    r2 = emlint.relate(dem, exact, context=ctx).results[-1]
    assert r2.name == "relation_probability_policy"
    assert not r2.passed and r2.severity == "warning", r2.message
    data = r2.counter_example_data
    assert data["relative_only_count"] == data["mismatched_count"] > 0
    assert data["max_relative_deviation"] > 1e-6
    clean = emlint.relate(exact.detector_error_model(), exact, context=ctx)
    assert clean.all_passed()
    assert "largest relative deviation" in clean.results[-1].message


def _repetition_circuit() -> stim.Circuit:
    return stim.Circuit.generated(
        "repetition_code:memory",
        distance=3,
        rounds=3,
        after_clifford_depolarization=0.01,
    )


def _result(report: Report, name: str) -> PropertyResult:
    return next(r for r in report.results if r.name == name)


def test_support_ignores_nonzero_rate_below_floor() -> None:
    """A one-sided signature at 1e-16 is below the floor, like p = 0."""
    circuit = _repetition_circuit()
    dem = circuit.detector_error_model(decompose_errors=True)
    dem += stim.DetectorErrorModel("error(1e-16) D0 D5")
    report = emlint.relate(dem, circuit, context={"relation_intent": "derived"})
    r1a = _result(report, "relation_justified_support")
    assert r1a.passed and "D0 D5" in r1a.message, r1a.message
    assert report.all_passed()


def test_complete_support_ignores_reference_signature_below_floor() -> None:
    """R1b mirrors R1a: a reference-only signature below the floor is
    disclosed, not failed on; the same signature at 1e-3 fails."""
    circuit = _repetition_circuit()
    dem = circuit.detector_error_model(decompose_errors=True)
    ctx = {"relation_intent": "derived"}
    for rate, passes in ((1e-16, True), (1e-3, False)):
        ref = circuit.copy()
        ref.insert(
            1,  # after the initial reset, which would erase it
            stim.CircuitInstruction(
                "CORRELATED_ERROR", [stim.target_x(0), stim.target_x(4)], [rate]
            ),
        )
        r1b = _result(emlint.relate(dem, ref, context=ctx), "relation_complete_support")
        assert r1b.passed is passes, (rate, r1b.message)
        if passes:
            assert "1 signature(s) on one side only" in r1b.message
        else:
            assert r1b.severity == "error"
            assert r1b.counter_example_data["ignored_below_floor_count"] == 0


@pytest.mark.parametrize("bad", [-1e-3, float("nan")])
def test_support_never_ignores_invalid_one_sided_rate(bad: float) -> None:
    """A negative or NaN rate is not 'below the floor': R1a fails on it."""
    circuit = _repetition_circuit()
    dem = circuit.detector_error_model(decompose_errors=True)
    model = emlint.frontends.from_stim_dem(
        dem + stim.DetectorErrorModel("error(0.001) D0 D5")
    )
    *rest, last = model.error_mechanisms
    assert isinstance(last, ErrorMechanism)
    model = dataclasses.replace(
        model,
        error_mechanisms=[*rest, dataclasses.replace(last, probability=bad)],
    )
    report = emlint.relate(model, circuit, context={"relation_intent": "derived"})
    r1a = _result(report, "relation_justified_support")
    assert not r1a.passed and r1a.severity == "error", r1a.message
    assert r1a.counter_example_data["ignored_below_floor_count"] == 0


def test_looser_absolute_tolerance_turns_relative_criterion_off() -> None:
    """An explicit looser absolute tolerance must loosen the
    comparison; p = 0.05 against 0.0501 passes at 1e-3, fails at the default."""
    circuit = stim.Circuit("X_ERROR(0.0501) 0\nM 0\nDETECTOR rec[-1]")
    dem = stim.DetectorErrorModel("error(0.05) D0")
    ctx = {"relation_intent": "derived"}
    loose = _result(
        emlint.relate(dem, circuit, context=ctx, probability_tolerance=1e-3),
        "relation_probability_policy",
    )
    assert loose.passed, loose.message
    assert "relative criterion is off" in loose.message
    default = _result(
        emlint.relate(dem, circuit, context=ctx), "relation_probability_policy"
    )
    assert not default.passed
    assert default.counter_example_data["relative_caution"] == 1e-6


def _non_graphlike_circuit() -> stim.Circuit:
    """Minimal circuit with a weight-3 hyperedge (D0 D1 D2) that cannot decompose."""
    return stim.Circuit("""
        R 0 1 2
        X_ERROR(0.01) 0
        CX 0 1
        CX 0 2
        M 0 1 2
        DETECTOR rec[-3]
        DETECTOR rec[-2]
        DETECTOR rec[-1]
        OBSERVABLE_INCLUDE(0) rec[-3]
        """)


def test_relate_non_graphlike_circuit_passes_by_default() -> None:
    """Non-graphlike qLDPC-style circuits must work with default decompose_errors=False."""
    circuit = _non_graphlike_circuit()
    with pytest.raises(ValueError, match="Failed to decompose"):
        circuit.detector_error_model(decompose_errors=True)
    dem = circuit.detector_error_model(decompose_errors=False)
    report = emlint.relate(dem, circuit, context={"relation_intent": "derived"})
    assert report.all_passed()
    assert not report.has_errors()
    assert not report.has_warnings()
    assert report.diagnostics["reference_derivation"]["decompose_errors"] is False


def test_relate_explicit_decompose_errors_failure_is_inconclusive() -> None:
    """Explicitly requesting decompose_errors=True on a non-graphlike circuit
    returns inconclusive instead of crashing with an unhandled ValueError."""
    circuit = _non_graphlike_circuit()
    dem = circuit.detector_error_model(decompose_errors=False)
    report = emlint.relate(
        dem,
        circuit,
        context={"relation_intent": "derived"},
        decompose_errors=True,
    )
    assert report.has_inconclusive()
    assert all(r.status == "inconclusive" for r in report.results)
    assert "decompose_errors=False" in report.results[0].message
    assert "error" in report.diagnostics["reference_derivation"]


def test_relate_non_deterministic_circuit_still_raises() -> None:
    """Only decomposition failures are inconclusive; a circuit with no reference
    DEM at all (non-deterministic detector) raises under either
    decompose_errors setting, so the CLI exits 3 (invalid input)."""
    circuit = stim.Circuit("R 0\nH 0\nM 0\nDETECTOR rec[-1]")
    dem = stim.DetectorErrorModel("detector D0")
    for decompose in (False, True):
        with pytest.raises(ValueError, match="non-deterministic"):
            emlint.relate(
                dem,
                circuit,
                context={"relation_intent": "derived"},
                decompose_errors=decompose,
            )
