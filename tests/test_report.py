"""Tests for emlint.report: format_text, format_json, and _xor_fold."""

from __future__ import annotations

import json
import math
from typing import Literal

import pytest
from hypothesis import given
import hypothesis.strategies as st

from emlint.checks import _xor_fold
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
    assert data["runs"][0]["results"][0]["ruleId"] == "detectability"


def test_format_sarif_reports_only_failures():
    data = json.loads(format_sarif(_report(_passed(), _failed("sensitivity"))))
    assert [r["ruleId"] for r in data["runs"][0]["results"]] == ["sensitivity"]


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
    assert rule_ids == ["duplicates"]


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
