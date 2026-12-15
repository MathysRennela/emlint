"""Tests for emlint.report: format_text, format_json, and _xor_fold."""

from __future__ import annotations

import json
from typing import Literal

import pytest
from hypothesis import given
import hypothesis.strategies as st

from emlint.checks._common import _xor_fold
from emlint.report import (
    PropertyResult,
    Report,
    format_json,
    format_sarif,
    format_text,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _passed(
    name: str = "completeness", severity: Literal["error", "warning"] = "error"
) -> PropertyResult:
    return PropertyResult(name=name, passed=True, severity=severity, message="ok")


def _failed(
    name: str = "completeness",
    severity: Literal["error", "warning"] = "error",
    ce: str = "ce",
    hint: str | None = None,
) -> PropertyResult:
    return PropertyResult(
        name=name,
        passed=False,
        severity=severity,
        message="fail",
        counter_example=ce,
        hint=hint,
    )


def _report(*results: PropertyResult) -> Report:
    return Report(
        results=list(results),
        num_detectors=4,
        num_observables=1,
        num_error_mechanisms=10,
    )


# ---------------------------------------------------------------------------
# _xor_fold
# ---------------------------------------------------------------------------


def test_xor_fold_empty():
    assert _xor_fold([]) == 0.0


def test_xor_fold_single():
    assert _xor_fold([0.3]) == pytest.approx(0.3)


def test_xor_fold_identity():
    """p ⊕ 0 = p."""
    assert _xor_fold([0.25, 0.0]) == pytest.approx(0.25)


def test_xor_fold_symmetry():
    """p1 ⊕ p2 = p2 ⊕ p1."""
    assert _xor_fold([0.1, 0.2]) == pytest.approx(_xor_fold([0.2, 0.1]))


def test_xor_fold_known_value():
    """0.1 ⊕ 0.1 = 0.1*0.9 + 0.1*0.9 = 0.18."""
    assert _xor_fold([0.1, 0.1]) == pytest.approx(0.18)


def test_xor_fold_fixed_point():
    """0.5 ⊕ 0.5 = 0.5."""
    assert _xor_fold([0.5, 0.5]) == pytest.approx(0.5)


@given(st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False))
def test_xor_fold_result_in_unit_interval(p):
    result = _xor_fold([p, p])
    assert 0.0 <= result <= 1.0


@given(
    p=st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False),
    q=st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False),
)
def test_xor_fold_commutative(p, q):
    assert _xor_fold([p, q]) == pytest.approx(_xor_fold([q, p]))


# ---------------------------------------------------------------------------
# format_text
# ---------------------------------------------------------------------------


def test_format_text_contains_counts():
    text = format_text(_report(_passed()))
    assert "4" in text  # num_detectors
    assert "1" in text  # num_observables
    assert "10" in text  # num_error_mechanisms


def test_format_text_passed_check_has_checkmark():
    text = format_text(_report(_passed("completeness")))
    assert "✓" in text
    assert "completeness" in text


def test_format_text_failed_check_has_cross():
    text = format_text(_report(_failed("sensitivity")))
    assert "✗" in text
    assert "sensitivity" in text


def test_format_text_counter_example_included():
    text = format_text(_report(_failed(ce="D3 is dead")))
    assert "D3 is dead" in text


def test_format_text_no_counter_example_when_passed():
    text = format_text(_report(_passed()))
    assert "Counter-example" not in text


def test_format_text_multiple_results():
    text = format_text(_report(_passed("completeness"), _failed("sensitivity")))
    assert "completeness" in text
    assert "sensitivity" in text


def test_format_text_failed_error_has_error_tag():
    text = format_text(_report(_failed("completeness", severity="error")))
    assert "[error]" in text


def test_format_text_failed_warning_has_warning_tag():
    text = format_text(_report(_failed("sensitivity", severity="warning")))
    assert "[warning]" in text


def test_format_text_passed_has_no_severity_tag():
    text = format_text(_report(_passed("completeness", severity="error")))
    assert "[error]" not in text
    assert "[warning]" not in text


def test_format_text_states_epistemic_boundary():
    text = format_text(_report(_passed()))
    assert "circuit semantic correctness" in text


def test_format_text_renders_hint_when_present():
    text = format_text(_report(_failed("sensitivity", hint="Hypothesis: try X")))
    assert "Hint: Hypothesis: try X" in text


def test_format_text_no_hint_line_when_absent():
    text = format_text(_report(_failed("sensitivity")))
    assert "Hint:" not in text


def test_format_text_wraps_long_counter_example_with_hanging_indent():
    long_ce = "word " * 40
    text = format_text(_report(_failed(ce=long_ce)))
    body_lines = [line for line in text.splitlines() if "word" in line]
    assert len(body_lines) >= 2
    assert all(line.startswith("        ") for line in body_lines)


def test_format_text_preserves_newlines_in_counter_example():
    """One-line-per-group counter-examples keep their line breaks after wrapping."""
    multi_line_ce = (
        "signature D0: p = {0.1} -> p_eff = 0.1\n"
        "signature D1: p = {0.2} -> p_eff = 0.2"
    )
    text = format_text(_report(_failed(ce=multi_line_ce)))
    group_lines = [line for line in text.splitlines() if "p_eff" in line]
    assert len(group_lines) == 2
    assert group_lines[0] != group_lines[1]


# ---------------------------------------------------------------------------
# format_json
# ---------------------------------------------------------------------------


def test_format_json_is_valid_json():
    output = format_json(_report(_passed()))
    json.loads(output)  # must not raise


def test_format_json_has_top_level_fields():
    data = json.loads(format_json(_report(_passed())))
    assert "num_detectors" in data
    assert "num_observables" in data
    assert "num_error_mechanisms" in data
    assert "all_passed" in data
    assert "has_errors" in data
    assert "has_warnings" in data
    assert "has_inconclusive" in data
    assert "results" in data


def test_format_json_results_is_list():
    data = json.loads(format_json(_report(_passed(), _failed())))
    assert isinstance(data["results"], list)
    assert len(data["results"]) == 2


def test_format_json_result_has_required_fields():
    data = json.loads(format_json(_report(_passed("completeness"))))
    r = data["results"][0]
    assert r["name"] == "completeness"
    assert r["passed"] is True
    assert "severity" in r
    assert "message" in r
    assert "counter_example" in r


def test_format_json_counter_example_null_when_none():
    data = json.loads(format_json(_report(_passed())))
    assert data["results"][0]["counter_example"] is None


def test_format_json_counter_example_present_when_failed():
    data = json.loads(format_json(_report(_failed(ce="D0 is dead"))))
    assert data["results"][0]["counter_example"] == "D0 is dead"


def test_format_json_all_passed_true_when_all_pass():
    data = json.loads(
        format_json(_report(_passed(), _passed("sensitivity", "warning")))
    )
    assert data["all_passed"] is True


def test_format_json_all_passed_false_when_any_fails():
    data = json.loads(format_json(_report(_passed(), _failed())))
    assert data["all_passed"] is False


def test_format_json_has_errors_false_for_warning_only():
    data = json.loads(format_json(_report(_failed("sensitivity", severity="warning"))))
    assert data["has_errors"] is False


def test_format_json_has_errors_true_for_error_severity():
    data = json.loads(format_json(_report(_failed("completeness", severity="error"))))
    assert data["has_errors"] is True


# ---------------------------------------------------------------------------
# format_sarif
# ---------------------------------------------------------------------------


def test_format_sarif_is_valid_sarif():
    data = json.loads(format_sarif(_report(_failed("detectability"))))
    assert data["version"] == "2.1.0"
    assert len(data["runs"]) == 1
    assert data["runs"][0]["results"][0]["ruleId"] == "DEM001"
    assert data["runs"][0]["results"][0]["properties"]["check_name"] == "detectability"


def test_format_sarif_reports_only_failures():
    data = json.loads(format_sarif(_report(_passed(), _failed("sensitivity"))))
    assert [r["ruleId"] for r in data["runs"][0]["results"]] == ["DEM002"]


# ---------------------------------------------------------------------------
# Report.all_passed / has_errors / has_warnings — direct unit tests
# ---------------------------------------------------------------------------


def test_all_passed_true_when_empty():
    assert _report().all_passed()


def test_all_passed_true_when_all_pass():
    assert _report(_passed(), _passed("sensitivity", "warning")).all_passed()


def test_all_passed_false_when_any_fails():
    assert not _report(_passed(), _failed()).all_passed()


def test_has_errors_false_when_all_pass():
    assert not _report(_passed(), _passed("sensitivity", "warning")).has_errors()


def test_has_errors_false_when_empty():
    assert not _report().has_errors()


def test_has_errors_true_when_error_severity_fails():
    assert _report(_failed("completeness", severity="error")).has_errors()


def test_has_errors_false_when_only_warning_fails():
    assert not _report(_failed("sensitivity", severity="warning")).has_errors()


def test_has_warnings_false_when_all_pass():
    assert not _report(_passed(), _passed("sensitivity", "warning")).has_warnings()


def test_has_warnings_false_when_empty():
    assert not _report().has_warnings()


def test_has_warnings_true_when_warning_severity_fails():
    assert _report(_failed("sensitivity", severity="warning")).has_warnings()


def test_has_warnings_false_when_only_error_fails():
    assert not _report(_failed("completeness", severity="error")).has_warnings()


# ---------------------------------------------------------------------------
# Non-verdict statuses (skipped / inconclusive) in formatters
# ---------------------------------------------------------------------------


def _skipped(name: str = "detectability") -> PropertyResult:
    # Matches the dispatcher construction (emlint/__init__.py): non-verdict
    # results carry passed=False; only status distinguishes them from verdicts.
    return PropertyResult(
        name=name,
        passed=False,
        severity="error",
        message="skipped: missing required context: complete_syndrome",
        status="skipped",
    )


def _inconclusive(name: str = "distance") -> PropertyResult:
    return PropertyResult(
        name=name,
        passed=False,
        severity="error",
        message="inconclusive: missing required context: complete_syndrome",
        status="inconclusive",
    )


def test_format_text_marks_skipped_explicitly():
    text = format_text(_report(_skipped()))
    assert "[skipped]" in text
    assert "detectability" in text
    assert "✓" not in text.split("detectability")[0].splitlines()[-1]


def test_format_text_marks_inconclusive_explicitly():
    text = format_text(_report(_inconclusive()))
    assert "[inconclusive]" in text
    assert "distance" in text


def test_format_json_includes_status_field():
    data = json.loads(format_json(_report(_passed(), _skipped(), _inconclusive())))
    statuses = {r["name"]: r["status"] for r in data["results"]}
    assert statuses["completeness"] == "verdict"
    assert statuses["detectability"] == "skipped"
    assert statuses["distance"] == "inconclusive"


def test_skipped_does_not_affect_exit_code_semantics():
    """A plain skip (heuristic check) is exit-neutral, matching the dispatcher
    construction: passed=False, severity=warning, status=skipped."""
    skipped = PropertyResult(
        name="detectability",
        passed=False,
        severity="warning",
        message="skipped: missing required context: decoder",
        status="skipped",
    )
    report = _report(skipped)
    assert report.all_passed()
    assert not report.has_errors()
    assert not report.has_warnings()


def test_inconclusive_surfaces_as_exit_2_not_exit_1():
    """An inconclusive deterministic check drives exit 2 (has_inconclusive),
    never exit 1 (has_errors) and never a silent exit 0. This is the documented
    applicability contract; see emlint.profiles and tests/test_profiles.py."""
    inconclusive = PropertyResult(
        name="detectability",
        passed=False,
        severity="error",
        message="inconclusive: missing required context: complete_syndrome",
        status="inconclusive",
    )
    report = _report(inconclusive)
    assert report.all_passed()
    assert not report.has_errors()
    assert report.has_warnings()
    assert report.has_inconclusive()


def test_sarif_excludes_non_verdict_results():
    """SARIF results carry findings; skipped/inconclusive are not findings.

    The _skipped/_inconclusive fixtures use the dispatcher construction
    (passed=False), so this pins the exclusion against real dispatcher
    output, not just fixture-shaped results."""
    data = json.loads(
        format_sarif(_report(_failed("duplicates"), _skipped(), _inconclusive()))
    )
    rule_ids = [r["ruleId"] for r in data["runs"][0]["results"]]
    assert rule_ids == ["DEM005"]


# ---------------------------------------------------------------------------
# Profile stamping (certifier contract)
# ---------------------------------------------------------------------------


def _profiled_report(profile: str | None = "strict-dem") -> Report:
    return Report(
        results=[_passed()],
        num_detectors=4,
        num_observables=1,
        num_error_mechanisms=10,
        profile=profile,
    )


def test_report_default_profile_is_none():
    assert _report(_passed()).profile is None


def test_format_text_stamps_profile():
    text = format_text(_profiled_report("graphlike"))
    assert "[profile] graphlike" in text


def test_format_text_omits_profile_when_none():
    assert "[profile]" not in format_text(_report(_passed()))


def test_format_json_stamps_profile():
    data = json.loads(format_json(_profiled_report("strict-dem")))
    assert data["profile"] == "strict-dem"


def test_format_json_profile_null_when_none():
    data = json.loads(format_json(_report(_passed())))
    assert data["profile"] is None


def test_format_sarif_stamps_profile():
    data = json.loads(format_sarif(_profiled_report("strict-dem")))
    assert data["runs"][0]["properties"]["profile"] == "strict-dem"


# ---------------------------------------------------------------------------
# applied_overrides rendering
# ---------------------------------------------------------------------------


def test_format_text_renders_applied_overrides():
    """format_text must render the applied_overrides section (catches the
    uncovered rendering path)."""
    result = PropertyResult(
        name="duplicates", passed=False, severity="warning", message="x"
    )
    report = Report(
        results=[result],
        num_detectors=1,
        num_observables=1,
        num_error_mechanisms=1,
        applied_overrides={"duplicates": "error"},
    )
    text = format_text(report)
    assert "[override] duplicates: severity error -> warning" in text


def test_format_text_skips_override_without_matching_result():
    """An override whose check has no result must not crash or render."""
    report = Report(
        results=[],
        num_detectors=1,
        num_observables=1,
        num_error_mechanisms=1,
        applied_overrides={"ghost": "error"},
    )
    text = format_text(report)
    assert "[override] ghost" not in text


# ---------------------------------------------------------------------------
# Vacuity disclosure
# ---------------------------------------------------------------------------


def _vacuous_report(*results: PropertyResult) -> Report:
    return Report(
        results=list(results),
        num_detectors=0,
        num_observables=0,
        num_error_mechanisms=0,
    )


def test_is_vacuous_true_when_no_error_mechanisms():
    assert _vacuous_report(_passed()).is_vacuous


def test_is_vacuous_false_when_mechanisms_present():
    assert not _report(_passed()).is_vacuous


def test_format_text_discloses_vacuous_dem():
    """A mechanism-free DEM must be disclosed, not read as a clean audit."""
    text = format_text(_vacuous_report(_passed()))
    assert "[vacuous]" in text
    assert "no error mechanisms" in text


def test_format_text_omits_vacuity_when_mechanisms_present():
    text = format_text(_report(_passed()))
    assert "[vacuous]" not in text


def test_format_json_reports_vacuity_flag():
    data = json.loads(format_json(_vacuous_report(_passed())))
    assert data["is_vacuous"] is True
    assert json.loads(format_json(_report(_passed())))["is_vacuous"] is False


def test_format_sarif_reports_vacuity_flag():
    data = json.loads(format_sarif(_vacuous_report(_passed())))
    assert data["runs"][0]["properties"]["is_vacuous"] is True


def test_vacuity_disclosure_carries_no_severity_or_exit_code_change():
    """The disclosure is report-layer only: a vacuous DEM still passes."""
    report = _vacuous_report(_passed())
    assert report.all_passed()
    assert not report.has_errors()
    assert not report.has_warnings()


# ---------------------------------------------------------------------------
# info severity tier, profile/context stamping, cascade inconclusive
# ---------------------------------------------------------------------------


def test_info_severity_is_exit_neutral_and_renders_distinctly():
    info_res = PropertyResult(
        name="info_note",
        passed=False,
        severity="info",
        message="informational observation",
        counter_example="info witness",
    )
    report = _report(_passed(), info_res)
    assert not report.has_errors()
    assert not report.has_warnings()
    assert not report.has_warning_verdicts()
    assert not report.has_inconclusive()

    text = format_text(report)
    assert "ℹ [info] info_note: informational observation" in text

    data = json.loads(format_json(report))
    assert data["results"][1]["severity"] == "info"
    assert data["has_errors"] is False
    assert data["has_warnings"] is False

    sarif = json.loads(format_sarif(report))
    assert sarif["runs"][0]["results"][0]["level"] == "note"


def test_profile_and_context_stamping_across_all_formats():
    report = Report(
        results=[_passed()],
        num_detectors=1,
        num_observables=1,
        num_error_mechanisms=1,
        profile="graphlike",
        context={"single_decoding_graph": True, "circuit_role": "memory"},
    )
    text = format_text(report)
    assert "[profile] graphlike" in text
    assert "[context] circuit_role=memory, single_decoding_graph=True" in text

    data = json.loads(format_json(report))
    assert data["profile"] == "graphlike"
    assert data["context"] == {"single_decoding_graph": True, "circuit_role": "memory"}

    sarif = json.loads(format_sarif(report))
    props = sarif["runs"][0]["properties"]
    assert props["profile"] == "graphlike"
    assert props["context"] == {"single_decoding_graph": True, "circuit_role": "memory"}


def test_cascade_inconclusive_on_substrate_error():
    import emlint

    # Logical-without-syndrome fails detectability at error severity.
    dem = "error(0.01) D0\nerror(0.01) L0\ndetector(0, 0, 0) D0\n"
    report = emlint.check(
        dem, context={"single_decoding_graph": True, "complete_syndrome": True}
    )
    by_name = {r.name: r for r in report.results}

    # Substrate providers still run and emit verdicts.
    assert by_name["detectability"].status == "verdict"
    assert by_name["detectability"].passed is False
    assert by_name["detectability"].severity == "error"
    assert by_name["probability_bounds"].status == "verdict"
    assert by_name["observable_coverage"].status == "verdict"

    # Downstream checks become inconclusive with failed_substrates recorded.
    assert by_name["duplicates"].status == "inconclusive"
    assert by_name["duplicates"].counter_example_data["failed_substrates"] == [
        "detectability"
    ]
    assert by_name["correctability"].status == "inconclusive"
    assert report.context == {"single_decoding_graph": True, "complete_syndrome": True}


def test_rule_ids_across_text_json_and_sarif():
    import emlint
    from emlint.checks import ALL_CHECKS
    from emlint.report import RESERVED_RULE_PREFIXES, RULE_IDS

    assert set(RULE_IDS) == set(ALL_CHECKS)
    assert len(set(RULE_IDS.values())) == len(RULE_IDS)
    assert all(rid.startswith("DEM") for rid in RULE_IDS.values())
    assert RESERVED_RULE_PREFIXES == ("DEM", "CIRC", "QEC")

    report = emlint.check("error(0.1) L0\n")
    text = format_text(report)
    assert "[DEM001] detectability:" in text

    json_data = json.loads(format_json(report))
    det_json = next(r for r in json_data["results"] if r["name"] == "detectability")
    assert det_json["rule_id"] == "DEM001"

    sarif_data = json.loads(format_sarif(report))
    det_sarif = next(
        r
        for r in sarif_data["runs"][0]["results"]
        if r["properties"]["check_name"] == "detectability"
    )
    assert det_sarif["ruleId"] == "DEM001"


def test_cause_tags_in_counter_example_data():
    import stim
    from emlint.checks import check_correctability, check_duplicates
    from emlint.frontends import from_stim_dem
    from emlint.model import ErrorMechanism, ErrorModel

    rep_only = ErrorModel(
        {0},
        set(),
        [ErrorMechanism(0.1, frozenset({0}), frozenset(), repeated_targets=("D0",))],
    )
    assert (
        check_duplicates(rep_only).counter_example_data["cause"]
        == "repeated_target_in_mechanism"
    )

    col_only = from_stim_dem(stim.DetectorErrorModel("error(0.1) D0\nerror(0.2) D0\n"))
    assert (
        check_duplicates(col_only).counter_example_data["cause"]
        == "duplicate_signature_across_mechanisms"
    )

    both = ErrorModel(
        {0},
        set(),
        [
            ErrorMechanism(0.1, frozenset({0}), frozenset(), repeated_targets=("D0",)),
            ErrorMechanism(0.2, frozenset({0}), frozenset()),
        ],
    )
    assert (
        check_duplicates(both).counter_example_data["cause"]
        == "repeated_target_and_duplicate_signature"
    )

    amb = from_stim_dem(stim.DetectorErrorModel("error(0.1) D0 L0\nerror(0.1) D0 L1\n"))
    assert (
        check_correctability(amb).counter_example_data["cause"]
        == "same_syndrome_disagreeing_observables"
    )


def test_context_values_json_cannot_encode_are_stamped_json_safe():
    # A frozenset (documented for expected_detector_ids), a TOML datetime and
    # non-finite floats crashed format_json/format_sarif (exit 1 through the
    # CLI) or produced bare NaN/Infinity tokens, which are not JSON.
    import datetime
    import json

    import emlint
    from emlint.report import format_json, format_sarif

    report = emlint.check(
        "error(0.01) D0 L0\ndetector D0",
        context={"expected_detector_ids": frozenset({10, 2, 0})},
    )
    report.context["calibration_metadata"] = {
        "taken": datetime.datetime(1979, 5, 27, 7, 32, tzinfo=datetime.timezone.utc),
        "t1": float("nan"),
        "t2": float("inf"),
    }

    def strict(text: str) -> dict:
        def reject(token: str) -> None:
            raise ValueError(token)

        return json.loads(text, parse_constant=reject)

    for payload in (
        strict(format_json(report))["context"],
        strict(format_sarif(report))["runs"][0]["properties"]["context"],
    ):
        assert payload["expected_detector_ids"] == [0, 2, 10]
        assert payload["calibration_metadata"] == {
            "taken": "1979-05-27T07:32:00+00:00",
            "t1": "nan",
            "t2": "inf",
        }


# ---------------------------------------------------------------------------
# Multi-layer Report & SubjectSummary
# ---------------------------------------------------------------------------


def test_code_summary_dispatches_without_profile_sentinel():
    from emlint.report import CODE_REPORT_PROFILE, CodeSummary, DemSummary

    # A CodeSummary report needs no magic profile="codes" sentinel.
    code_report = Report(
        results=[_passed("redundant_stabilizers")],
        profile=None,
        subject=CodeSummary(
            num_qubits=7,
            num_logical_qubits=1,
            num_stabilizers=0,
        ),
    )
    assert code_report.layer == "codes"
    assert code_report.is_vacuous is False
    text = format_text(code_report)
    assert text.startswith(
        "Qubits: 7  Logical qubits (computed): 1  Stabilizer generators: 0"
    )
    assert "[vacuous]" not in text

    payload = json.loads(format_json(code_report))
    assert payload["layer"] == "codes"
    assert payload["subject"] == {
        "kind": "codes",
        "num_qubits": 7,
        "num_logical_qubits": 1,
        "num_stabilizers": 0,
        "logical_dimension_computed": True,
    }
    sarif_props = json.loads(format_sarif(code_report))["runs"][0]["properties"]
    assert sarif_props["layer"] == "codes"
    assert sarif_props["subject"] == payload["subject"]

    # Conversely, a DEM report with profile="codes" is not mistaken for a code report.
    dem_report = Report(
        results=[_passed()],
        num_detectors=2,
        num_observables=1,
        num_error_mechanisms=0,
        profile=CODE_REPORT_PROFILE,
        layer="dem",
        subject=DemSummary(num_detectors=2, num_observables=1, num_error_mechanisms=0),
    )
    assert dem_report.layer == "dem"
    assert dem_report.is_vacuous is True
    assert format_text(dem_report).startswith("Detectors: 2")


def test_circuit_summary_unbuildable_is_not_vacuous_and_serializes():
    from emlint.report import CircuitSummary

    report = Report(
        results=[_failed("noiseless_detector_determinism")],
        subject=CircuitSummary(
            num_detectors=0,
            num_observables=0,
            num_error_mechanisms=0,
            dem_buildable=False,
        ),
    )
    assert report.layer == "circuit"
    assert report.is_vacuous is False
    text = format_text(report)
    assert "Circuit analysis (DEM lowering failed" in text
    assert "DEM-only analysis" not in text
    assert "Detectors: 0" not in text
    data = json.loads(format_json(report))
    assert data["layer"] == "circuit"
    assert data["subject"] == {
        "kind": "circuit",
        "num_detectors": 0,
        "num_observables": 0,
        "num_error_mechanisms": 0,
        "dem_buildable": False,
    }
    sarif_props = json.loads(format_sarif(report))["runs"][0]["properties"]
    assert sarif_props["layer"] == "circuit"
    assert sarif_props["subject"] == data["subject"]

    buildable = Report(
        results=[_passed("record_lookback")],
        subject=CircuitSummary(
            num_detectors=4,
            num_observables=1,
            num_error_mechanisms=8,
            dem_buildable=True,
        ),
    )
    assert buildable.is_vacuous is False
    b_text = format_text(buildable)
    assert b_text.startswith("Detectors: 4  Observables: 1  Error mechanisms: 8")
    assert "Circuit + DEM analysis" in b_text
    assert "DEM-only analysis" not in b_text


def test_relation_layer_renders_relational_banner_without_diagnostics_sentinel():
    report = Report(
        results=[_passed("index_domain")],
        num_detectors=3,
        num_observables=1,
        num_error_mechanisms=5,
        layer="relation",
    )
    assert "Relational analysis" in format_text(report)
    data = json.loads(format_json(report))
    assert data["layer"] == "relation"
    assert data["subject"]["kind"] == "dem"
    assert data["num_detectors"] == 3


def test_report_rejects_invalid_layer_or_conflicting_subject_and_counters():
    import dataclasses
    from emlint.report import CircuitSummary, CodeSummary, DemSummary

    with pytest.raises(ValueError, match="invalid Report.layer"):
        Report(results=[], layer="bogus")  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="conflicts with CodeSummary"):
        Report(
            results=[],
            layer="circuit",
            subject=CodeSummary(num_qubits=5, num_logical_qubits=1, num_stabilizers=4),
        )

    with pytest.raises(ValueError, match="conflicts with CircuitSummary"):
        Report(
            results=[],
            layer="codes",
            subject=CircuitSummary(
                num_detectors=2, num_observables=1, num_error_mechanisms=3
            ),
        )

    with pytest.raises(ValueError, match="conflicts with DemSummary"):
        Report(
            results=[],
            layer="circuit",
            subject=DemSummary(
                num_detectors=2, num_observables=1, num_error_mechanisms=3
            ),
        )

    with pytest.raises(ValueError, match="legacy counters"):
        Report(
            results=[],
            num_detectors=5,
            num_observables=1,
            num_error_mechanisms=10,
            subject=DemSummary(
                num_detectors=2, num_observables=1, num_error_mechanisms=3
            ),
        )

    base = Report(
        results=[_passed()], num_detectors=4, num_observables=1, num_error_mechanisms=10
    )
    with pytest.raises(ValueError, match="legacy counters"):
        dataclasses.replace(
            base,
            subject=DemSummary(
                num_detectors=4, num_observables=1, num_error_mechanisms=0
            ),
        )


def test_report_post_init_inference_and_not_computed_fallback():
    from emlint.report import CircuitSummary, CodeSummary, DemSummary

    legacy = Report([_passed()], 4, 1, 10)
    assert legacy.layer == "dem"
    assert legacy.subject == DemSummary(4, 1, 10)

    inferred_circuit = Report(
        results=[_failed("record_lookback")],
        layer="circuit",
        context={"dem_buildable": False},
    )
    assert inferred_circuit.subject == CircuitSummary(0, 0, 0, dem_buildable=False)
    assert inferred_circuit.is_vacuous is False

    inferred_code = Report(
        results=[_failed("stabilizer_commutativity")],
        num_detectors=2,
        num_observables=0,
        num_error_mechanisms=2,
        layer="codes",
        diagnostics={"logical_dimension": {"computed": False}},
    )
    assert isinstance(inferred_code.subject, CodeSummary)
    assert inferred_code.subject.logical_dimension_computed is False
    assert inferred_code.subject.logical_dimension_reason is None
    text = format_text(inferred_code)
    assert "not computed (undefined)" in text
    assert "not computed (None)" not in text

    # Also guard the diagnostic-only fallback when reason is missing/None.
    code_diag_only = Report(
        results=[_passed("redundant_stabilizers")],
        subject=CodeSummary(num_qubits=2, num_logical_qubits=0, num_stabilizers=2),
        diagnostics={"logical_dimension": {"computed": False, "reason": None}},
    )
    assert "not computed (undefined)" in format_text(code_diag_only)
    assert "not computed (None)" not in format_text(code_diag_only)


def test_multilayer_producers_and_severity_filtering_preserve_layer_and_subject():
    import stim
    from emlint.cli import _report_with_severities, _run_circuit_check
    from emlint.codes import CodeModel, check_code
    from emlint.relate import relate
    from emlint.report import CircuitSummary, CodeSummary, DemSummary

    # 1. check_code normal + -I in group
    steane = CodeModel(
        n=7,
        stabilizers=[
            stim.PauliString("IIIXXXX"),
            stim.PauliString("IXXIIXX"),
            stim.PauliString("XIXIXIX"),
            stim.PauliString("IIIZZZZ"),
            stim.PauliString("IZZIIZZ"),
            stim.PauliString("ZIZIZIZ"),
        ],
    )
    code_rep = check_code(steane)
    assert code_rep.layer == "codes"
    assert code_rep.subject == CodeSummary(
        num_qubits=7, num_logical_qubits=1, num_stabilizers=6
    )

    bad_code = CodeModel(
        n=2, stabilizers=[stim.PauliString("ZZ"), stim.PauliString("-ZZ")]
    )
    bad_rep = check_code(bad_code)
    assert bad_rep.layer == "codes"
    assert isinstance(bad_rep.subject, CodeSummary)
    assert bad_rep.subject.logical_dimension_computed is False
    assert bad_rep.subject.logical_dimension_reason is not None
    assert "not computed (" in format_text(bad_rep)

    filtered_code = _report_with_severities(bad_rep, {"error"})
    assert filtered_code.layer == "codes"
    assert filtered_code.subject == bad_rep.subject

    # 2. relate
    c = stim.Circuit.generated(
        "repetition_code:memory",
        rounds=2,
        distance=3,
        after_clifford_depolarization=0.01,
    )
    rel_rep = relate(c.detector_error_model(), c)
    assert rel_rep.layer == "relation"
    assert isinstance(rel_rep.subject, DemSummary)
    filtered_rel = _report_with_severities(rel_rep, {"error"})
    assert filtered_rel.layer == "relation"
    assert filtered_rel.subject == rel_rep.subject

    # 3. _run_circuit_check (buildable + unbuildable)
    circ_ok = _run_circuit_check(
        str(c),
        circuit_names=["record_lookback"],
        dem_names=["detectability"],
        ignored=[],
        profile_name=None,
        run_context={},
        allow_severity_downgrade=False,
    )
    assert circ_ok.layer == "circuit"
    assert isinstance(circ_ok.subject, CircuitSummary)
    assert circ_ok.subject.dem_buildable is True
    assert "Circuit + DEM analysis" in format_text(circ_ok)

    circ_bad = _run_circuit_check(
        "H 0\nM 0\nDETECTOR rec[-1]\n",
        circuit_names=["noiseless_detector_determinism"],
        dem_names=["detectability"],
        ignored=[],
        profile_name=None,
        run_context={},
        allow_severity_downgrade=False,
    )
    assert circ_bad.layer == "circuit"
    assert isinstance(circ_bad.subject, CircuitSummary)
    assert circ_bad.subject.dem_buildable is False
    assert circ_bad.is_vacuous is False
    assert "DEM lowering failed" in format_text(circ_bad)
    filtered_circ = _report_with_severities(circ_bad, {"error"})
    assert filtered_circ.layer == "circuit"
    assert filtered_circ.subject == circ_bad.subject
