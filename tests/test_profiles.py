"""Tests for applicability, profile, and check-customization contracts.

Context metadata turns missing-context situations into explicit skipped results; profiles select
checks and demand context without altering the 0/1/2 exit-code contract.
"""

from __future__ import annotations

import pytest
from hypothesis import given
import hypothesis.strategies as st
import stim

import emlint
from emlint.checks import ALL_CHECKS
from emlint.profiles import (
    PROFILES,
    Profile,
    applicability_skip,
    applicability_skip_reason,
    parse_context_value,
    validate_severity_override,
)

# ---------------------------------------------------------------------------
# Passing cases (verdicts unaffected by opt-in applicability)
# ---------------------------------------------------------------------------


def test_no_context_runs_everything_as_before():
    """Default invocation: no context declared, no skips, full battery."""
    report = emlint.check("error(0.1) L0")
    detectability = next(r for r in report.results if r.name == "detectability")
    assert detectability.status == "verdict"
    assert not detectability.passed  # the error verdict still fires


def test_complete_context_produces_verdicts():
    report = emlint.check(
        "error(0.1) L0",
        context={"circuit_role": "memory", "complete_syndrome": True},
    )
    detectability = next(r for r in report.results if r.name == "detectability")
    assert detectability.status == "verdict"
    assert not detectability.passed


def test_default_battery_omits_opt_in_mechanism_arity():
    report = emlint.check("error(0.1) D0 D1 D2")
    assert "mechanism_arity" not in {result.name for result in report.results}


def test_profile_restricts_battery_to_enabled_checks():
    report = emlint.check("error(0.1) D0 L0\ndetector D0", profile="strict-dem")
    ran = {r.name for r in report.results}
    assert ran <= set(PROFILES["strict-dem"].enabled_checks)
    # strict-dem demands circuit_role/complete_syndrome for detectability;
    # without declared context it must appear as an explicit inconclusive
    # result (exit 2), never a silent skip that could mask an error-severity
    # failure behind exit 0.
    detectability = next(r for r in report.results if r.name == "detectability")
    assert detectability.status == "inconclusive"
    assert not detectability.passed
    # boundary_symmetry is an input skip (one observable), not a profile skip.
    assert all(
        r.status == "verdict"
        for r in report.results
        if r.name not in {"detectability", "boundary_symmetry"}
    )
    boundary = [r for r in report.results if r.name == "boundary_symmetry"]
    assert all(
        r.status == "skipped" and r.counter_example_data == {"num_observables": 1}
        for r in boundary
    )


def test_graphlike_decoder_alias_retained_for_v024_compatibility():
    alias = PROFILES["graphlike-decoder"]
    canonical = PROFILES["graphlike"]
    assert alias.enabled_checks == canonical.enabled_checks
    assert alias.context_requirements == canonical.context_requirements
    assert alias.severity_overrides == canonical.severity_overrides

    report = emlint.check("error(0.1) D0 L0\ndetector D0", profile="graphlike-decoder")
    assert report.profile == "graphlike-decoder"


def test_unknown_profile_raises_value_error():
    with pytest.raises(ValueError, match="Unknown profile"):
        emlint.check("error(0.1) D0", profile="no-such-profile")


def test_report_is_stamped_with_profile():
    """A PASS certificate is valid only relative to a declared context; the
    producing profile must be stamped onto the report (certifier contract)."""
    report = emlint.check("error(0.1) D0 L0\ndetector D0", profile="strict-dem")
    assert report.profile == "strict-dem"


def test_report_profile_is_none_without_profile():
    report = emlint.check("error(0.1) D0 L0\ndetector D0")
    assert report.profile is None


# ---------------------------------------------------------------------------
# Failing cases (explicit skipped results, never silent omissions)
# ---------------------------------------------------------------------------


def test_post_selected_state_preparation_skips_detectability():
    """The QECirc-470 case: post-selected role without complete_syndrome must
    produce an explicit non-verdict result, never a pass or misleading
    failure. A declared unsupported role is an affirmative user declaration,
    so the status is a plain exit-neutral skip."""
    report = emlint.check(
        "error(0.1) L0",
        context={"circuit_role": "post_selected_verification"},
    )
    detectability = next(r for r in report.results if r.name == "detectability")
    assert detectability.status == "skipped"
    assert not detectability.passed
    assert "applicability" in detectability.message
    assert not report.has_errors()
    assert not report.has_warnings()


def test_missing_required_context_yields_inconclusive_for_error_check():
    report = emlint.check("error(0.1) L0", context={"circuit_role": "memory"})
    detectability = next(r for r in report.results if r.name == "detectability")
    assert detectability.status == "inconclusive"
    assert not detectability.passed
    assert "complete_syndrome" in detectability.message


def test_role_declaration_makes_requirements_explicit():
    """Declaring a role opts the run into the check's required claims.

    Any context key used to; the trigger is now restricted to role keys
    (``circuit_role``) and profiles.
    """
    report = emlint.check("error(0.1) L0", context={"circuit_role": "memory"})
    detectability = next(r for r in report.results if r.name == "detectability")
    assert detectability.status == "inconclusive"
    assert "missing required context: complete_syndrome" in detectability.message


@pytest.mark.parametrize(
    "context",
    [
        {"noise_convention": "independent"},
        {"round_axis": -1},
        {"expected_observables": 1},
    ],
)
def test_data_keys_alone_do_not_demand_complete_syndrome(context):
    """Data keys alone leave detectability's verdict in place."""
    report = emlint.check("error(0.1) L0", context=context)
    detectability = next(r for r in report.results if r.name == "detectability")
    assert detectability.status == "verdict"
    assert not detectability.passed and detectability.severity == "error"


def test_round_axis_alone_keeps_clean_surface_code_exit_zero():
    """The evidence case: a clean d=3 surface code with only
    ``round_axis=-1`` declared used to exit 2 (detectability inconclusive)."""
    circuit = stim.Circuit.generated(
        "surface_code:rotated_memory_z",
        distance=3,
        rounds=3,
        after_clifford_depolarization=0.001,
    )
    report = emlint.check(
        circuit.detector_error_model(decompose_errors=True),
        context={"round_axis": -1},
    )
    detectability = next(r for r in report.results if r.name == "detectability")
    assert detectability.status == "verdict" and detectability.passed
    assert not any(r.status == "inconclusive" for r in report.results)


def test_state_preparation_with_explicit_syndrome_claim_gets_verdict():
    """An explicit complete_syndrome=true claim re-enables the invariant."""
    report = emlint.check(
        "error(0.1) L0",
        context={
            "circuit_role": "state_preparation",
            "complete_syndrome": True,
        },
    )
    detectability = next(r for r in report.results if r.name == "detectability")
    assert detectability.status == "verdict"
    assert not detectability.passed


def test_skipped_results_do_not_trigger_exit_code_2():
    """Plain skips of heuristic checks are exit-code neutral: visible on the
    report, but no error/warning contribution. (Inconclusive deterministic
    checks DO drive exit 2 — see test_profile_restricts_battery... above.)
    Exercises the real dispatcher path via emlint.check()."""
    from emlint.checks import ALL_CHECKS

    report = emlint.check(
        "error(0.1) D0 L0\ndetector D0",
        checks={
            "duplicates": ALL_CHECKS["duplicates"],
            "sensitivity": ALL_CHECKS["sensitivity"],
        },
        profile="graphlike",
    )
    # graphlike no longer demands a decoder context field, so the selected
    # checks run normally on this tiny model.
    assert {r.name for r in report.results} == {"duplicates", "sensitivity"}
    assert all(r.status != "skipped" for r in report.results)
    assert not report.has_errors()
    assert not report.has_warnings()
    assert report.all_passed()


def test_inconclusive_deterministic_check_triggers_exit_2():
    """An error-severity check without its required context is inconclusive
    and must surface as exit 2 (has_inconclusive), never a silent exit 0."""
    report = emlint.check("error(0.1) D0 L0\ndetector D0", profile="strict-dem")
    detectability = next(r for r in report.results if r.name == "detectability")
    assert detectability.status == "inconclusive"
    assert detectability.severity == "error"
    assert not report.has_errors()
    assert report.has_warnings()
    assert report.has_inconclusive()


def test_heuristic_check_cannot_be_upgraded_to_error():
    with pytest.raises(ValueError, match="heuristic"):
        validate_severity_override("duplicates", "error")


def test_deterministic_check_can_be_upgraded_to_error():
    validate_severity_override("observable_coverage", "error")  # no raise


def test_invalid_override_severity_rejected():
    with pytest.raises(ValueError, match="invalid override severity"):
        validate_severity_override("duplicates", "fatal")


def test_info_override_requires_allow_downgrade_and_applies(monkeypatch):
    with pytest.raises(ValueError, match="downgrad"):
        validate_severity_override("duplicates", "info")
    validate_severity_override("duplicates", "info", allow_downgrade=True)

    prof = Profile(
        name="audit-info",
        description="test profile downgrading a check to info",
        enabled_checks=("duplicates",),
        severity_overrides=(("duplicates", "info"),),
    )
    monkeypatch.setitem(PROFILES, "audit-info", prof)
    report = emlint.check(
        "detector D0\nerror(0.1) D0\nerror(0.2) D0 D0 D0\n",
        profile="audit-info",
        allow_severity_downgrade=True,
    )
    dup = next(r for r in report.results if r.name == "duplicates")
    assert not dup.passed
    assert dup.severity == "info"
    assert report.applied_overrides == {"duplicates": "warning"}
    assert not report.has_errors()
    assert not report.has_warnings()
    assert not report.has_warning_verdicts()


def test_applicability_skip_reason_is_deprecated_but_still_answers():
    with pytest.warns(DeprecationWarning, match="applicability_skip"):
        reason = applicability_skip_reason(
            "detectability", {"circuit_role": "encoding"}, None
        )
    assert reason is not None and "complete_syndrome" in reason
    with pytest.warns(DeprecationWarning):
        assert applicability_skip_reason("sensitivity", {}, None) is None


def test_applicability_skip_status_splits_the_two_skip_sources():
    role_skip = applicability_skip(
        "detectability", {"circuit_role": "state_preparation"}, None
    )
    assert role_skip is not None
    reason, status = role_skip
    assert status == "skipped"
    assert "applicability domain" in reason
    missing_skip = applicability_skip(
        "detectability", {"circuit_role": "encoding"}, None
    )
    assert missing_skip is not None
    reason, status = missing_skip
    assert status == "inconclusive"
    assert "complete_syndrome" in reason
    assert (
        applicability_skip(
            "detectability",
            {"circuit_role": "memory", "complete_syndrome": True},
            None,
        )
        is None
    )


# ---------------------------------------------------------------------------
# Hypothesis: property-based tests
# ---------------------------------------------------------------------------

_ROLES = st.sampled_from(
    [
        "memory",
        "syndrome_extraction",
        "encoding",
        "state_preparation",
        "post_selected_verification",
        "lattice_operation",
        "unknown",
    ]
)


@given(role=_ROLES, complete=st.booleans() | st.none())
def test_detectability_verdict_or_skip_never_silent_pass(role, complete):
    """For every context combination, detectability either runs or reports an
    explicit skip — a silent verdict outside its domain is forbidden."""
    context: dict[str, bool | str] = {"circuit_role": role}
    if complete is not None:
        context["complete_syndrome"] = complete
    report = emlint.check("error(0.1) L0", context=context)
    detectability = next(r for r in report.results if r.name == "detectability")
    unsupported = {"state_preparation", "post_selected_verification"}
    if role in unsupported and complete is not True:
        # Declared unsupported role → plain exit-neutral skip.
        assert detectability.status == "skipped"
    elif complete is True:
        # Explicit complete_syndrome=true claim re-enables the invariant.
        assert detectability.status == "verdict"
    else:
        # Missing or false complete_syndrome → inconclusive.
        assert detectability.status == "inconclusive"


@given(
    extra=st.dictionaries(
        st.sampled_from(["decoder", "noise_convention"]),
        st.sampled_from(["mwpm", "correlated", "independent", "adversarial"]),
    )
)
def test_non_role_context_does_not_enforce_syndrome_requirement(extra):
    """Non-role context alone does not opt into the required claims.

    Only a role key
    (``circuit_role``) or a profile makes detectability demand
    ``complete_syndrome``; before, any non-empty context did.
    """
    context: dict[str, bool | str] = dict(extra)
    report = emlint.check("error(0.1) L0", context=context)
    detectability = next(r for r in report.results if r.name == "detectability")
    assert detectability.status == "verdict"
    with_role = emlint.check(
        "error(0.1) L0", context={**context, "circuit_role": "memory"}
    )
    detectability = next(r for r in with_role.results if r.name == "detectability")
    assert detectability.status == "inconclusive"


# ---------------------------------------------------------------------------
# Severity overrides: profile-declared, gated by the downgrade opt-in
# ---------------------------------------------------------------------------


PASSING_DEM = "error(0.1) D0 L0\ndetector D0\n"


def _profile_with_override() -> Profile:
    return Profile(
        name="audit-override",
        description="test profile with a severity override",
        enabled_checks=("observable_coverage", "detectability"),
        severity_overrides=(("observable_coverage", "warning"),),
    )


def test_profile_severity_override_downgrade_applied(monkeypatch):
    """A profile-declared downgrade override must apply to the verdict when
    allow_severity_downgrade is passed (catches the uncovered override path)."""
    monkeypatch.setitem(PROFILES, "audit-override", _profile_with_override())
    report = emlint.check(
        "detector D0\nerror(0.1) D0 L1\n",  # L1 never flipped -> observable_coverage fails
        profile="audit-override",
        allow_severity_downgrade=True,
    )
    cov = next(r for r in report.results if r.name == "observable_coverage")
    assert not cov.passed
    assert cov.severity == "warning"  # downgraded from error
    assert report.applied_overrides == {"observable_coverage": "error"}


def test_profile_severity_override_downgrade_rejected_without_optin(monkeypatch):
    """A profile downgrade without allow_severity_downgrade must raise."""
    monkeypatch.setitem(PROFILES, "audit-override", _profile_with_override())
    with pytest.raises(ValueError, match="downgrad"):
        emlint.check(
            "detector D0\nerror(0.1) D0 L1\n",
            profile="audit-override",
        )


def test_profile_severity_override_upgrade_applied(monkeypatch):
    """A profile upgrade of a deterministic check to error must apply."""
    prof = Profile(
        name="audit-upgrade",
        description="test profile with an upgrade override",
        enabled_checks=("observable_coverage",),
        severity_overrides=(("observable_coverage", "error"),),
    )
    monkeypatch.setitem(PROFILES, "audit-upgrade", prof)
    report = emlint.check(
        "detector D0\nerror(0.1) D0 L1\n",
        profile="audit-upgrade",
    )
    cov = next(r for r in report.results if r.name == "observable_coverage")
    assert cov.severity == "error"


def test_checks_outside_profile_raise(monkeypatch):
    """Passing an explicit check selection outside the profile's enabled set
    must raise (catches the uncovered dispatcher guard)."""
    # All built-in profiles enable every check, so use a custom one.
    monkeypatch.setitem(
        PROFILES,
        "audit-narrow",
        Profile(
            name="audit-narrow",
            description="only detectability",
            enabled_checks=("detectability",),
        ),
    )
    with pytest.raises(ValueError, match="outside profile"):
        emlint.check(
            PASSING_DEM,
            checks={"sensitivity": ALL_CHECKS["sensitivity"]},
            profile="audit-narrow",
        )


# ---------------------------------------------------------------------------
# parse_context_value and validate_severity_override units
# ---------------------------------------------------------------------------


def test_parse_context_value_booleans_and_strings():
    """parse_context_value maps true/false to bool, everything else to str."""
    assert parse_context_value("true") is True
    assert parse_context_value("TRUE") is True
    assert parse_context_value("false") is False
    assert parse_context_value("False") is False
    assert parse_context_value("memory") == "memory"
    assert parse_context_value("0") == "0"


def test_validate_severity_override_downgrade_rejected():
    """A downgrade without allow_downgrade must raise (catches the uncovered
    rejection path)."""
    with pytest.raises(ValueError, match="downgrad"):
        validate_severity_override("observable_coverage", "warning")


def test_validate_severity_override_downgrade_allowed():
    """A downgrade with allow_downgrade=True must pass."""
    validate_severity_override("observable_coverage", "warning", allow_downgrade=True)


def test_custom_profile_alias_runs_its_class(monkeypatch):
    """A deprecated alias in a custom profile is never dropped silently."""
    prof = Profile(
        name="audit-alias",
        description="test profile enabling a deprecated alias",
        enabled_checks=("detectability", "gauge_detectors"),
    )
    monkeypatch.setitem(PROFILES, "audit-alias", prof)
    report = emlint.check(
        "detector D0\nerror(0.5) D0\nerror(0.1) D0 L0", profile="audit-alias"
    )
    names = [r.name for r in report.results]
    assert names == ["detectability", "high_probability_mechanisms"]
    hpm = report.results[1]
    assert not hpm.passed
    assert "deprecated alias 'gauge_detectors' selected" in hpm.message


def test_custom_function_under_canonical_name_is_kept():
    """An alias never replaces a caller's own function."""
    from emlint.report import PropertyResult

    def custom(model):
        return PropertyResult(
            name="mechanism_time_span", passed=True, severity="warning", message="mine"
        )

    from emlint.checks import check_hook_errors

    for checks in (
        {"mechanism_time_span": custom, "hook_errors": check_hook_errors},
        {"hook_errors": check_hook_errors, "mechanism_time_span": custom},
    ):
        report = emlint.check("error(0.1) D0 L0", checks=checks)
        (res,) = report.results
        assert res.message.startswith("mine")
        assert "custom function is registered" in res.message


def test_deprecation_note_is_once_per_alias_and_neutral():
    """Duplicate entries give one note; the note does not claim the
    check ran (a substrate failure suppresses it)."""
    report = emlint.check(
        "error(0.1) L0\nerror(0.5) D0\ndetector D0",
        disabled_checks=["gauge_detectors", "gauge_detectors"],
    )
    hpm = next(r for r in report.results if r.name == "high_probability_mechanisms")
    assert hpm.status == "inconclusive"
    assert hpm.message.count("deprecated alias 'gauge_detectors' ignored") == 1
    assert "; ran " not in hpm.message
    assert "selects high_probability_mechanisms" in hpm.message


def test_legacy_time_span_function_says_its_default_axis_is_not_applied():
    """The old function's round_axis=-1 is not silently dropped: the
    merged check needs a declared axis, and the note says so."""
    from emlint.checks import check_hook_errors

    report = emlint.check(
        "detector(0,0,0) D0\ndetector(1,0,2) D1\nerror(0.1) D0 D1",
        checks={"hook_errors": check_hook_errors},
    )
    (res,) = report.results
    assert res.status == "skipped"
    assert "default round_axis=-1 is not applied" in res.message


def test_override_at_or_above_effective_severity_is_not_a_downgrade():
    """#309: a downgrade is judged against the effective severity."""
    validate_severity_override("connectivity", "warning")  # base warning
    with pytest.raises(ValueError, match="from warning to info"):
        validate_severity_override("connectivity", "info")
    with pytest.raises(ValueError, match="from error to warning"):
        validate_severity_override(
            "connectivity", "warning", effective_severity="error"
        )


def test_graphlike_decoder_is_a_declared_deprecated_alias():
    from emlint.profiles import DEPRECATED_PROFILE_ALIASES

    assert DEPRECATED_PROFILE_ALIASES == {"graphlike-decoder": "graphlike"}
    assert set(DEPRECATED_PROFILE_ALIASES.values()) <= set(PROFILES)


def test_library_check_forwards_single_decoding_graph():
    """#309: the declared key reaches connectivity without a profile."""
    dem = "error(0.1) D0 L0\nerror(0.1) D1\n"
    report = emlint.check(
        dem,
        checks={"connectivity": ALL_CHECKS["connectivity"]},
        context={"single_decoding_graph": True},
    )
    (res,) = report.results
    assert res.severity == "error" and not res.passed
