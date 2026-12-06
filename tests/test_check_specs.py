"""Consistency tests for the single check-metadata registry (TD:59, 60, 63).

``emlint.checks.CHECK_SPECS`` is the one declared record per production check;
every other registry is derived from it. These tests validate each record
against the check's observable behavior and against the design documents, so
a wrong or missing declaration fails here instead of being silent.
"""

from __future__ import annotations

import dataclasses
import inspect
import re

import pytest

import emlint
from emlint import profiles
from emlint.checks import (
    ALL_CHECKS,
    CHECK_SPECS,
    DEFAULT_CHECKS,
    GLOBAL_CHECKS,
    LOCAL_CHECKS,
    OPT_IN_CHECKS,
    CheckSpec,
    check_sensitivity,
)
from emlint.checks.registry import _validate_specs
from emlint.profiles import (
    apply_severity_override,
    validate_severity_override,
    validate_severity_overrides,
)
from emlint.report import PropertyResult

# ---------------------------------------------------------------------------
# Derived registries
# ---------------------------------------------------------------------------


def test_every_registered_check_has_exactly_one_spec():
    assert list(CHECK_SPECS) == list(ALL_CHECKS)
    for name, spec in CHECK_SPECS.items():
        assert spec.name == name
        assert spec.fn is ALL_CHECKS[name]


def test_local_global_split_is_derived_from_scope():
    assert set(GLOBAL_CHECKS) == {
        n for n, s in CHECK_SPECS.items() if s.scope == "global"
    }
    assert set(LOCAL_CHECKS) == {
        n for n, s in CHECK_SPECS.items() if s.scope != "global"
    }
    assert not set(LOCAL_CHECKS) & set(GLOBAL_CHECKS)


def test_default_battery_is_derived_from_opt_in():
    assert OPT_IN_CHECKS == {n for n, s in CHECK_SPECS.items() if s.opt_in}
    assert list(DEFAULT_CHECKS) == [n for n in ALL_CHECKS if n not in OPT_IN_CHECKS]


def test_profile_tables_are_derived_from_specs():
    assert profiles._DETERMINISTIC_CHECKS == {
        n for n, s in CHECK_SPECS.items() if s.deterministic
    }
    assert profiles._UNSUPPORTED_ROLES == {
        n: s.unsupported_roles for n, s in CHECK_SPECS.items() if s.unsupported_roles
    }
    assert profiles._CHECK_REQUIRED_CONTEXT == {
        n: s.required_claims for n, s in CHECK_SPECS.items() if s.required_claims
    }


def test_specs_are_frozen_and_read_only():
    spec = CHECK_SPECS["duplicates"]
    with pytest.raises(dataclasses.FrozenInstanceError):
        spec.severity = "error"  # type: ignore[misc]
    with pytest.raises(TypeError):
        CHECK_SPECS["new"] = spec  # type: ignore[index]


# ---------------------------------------------------------------------------
# Declarations validated against behavior and documents
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", list(CHECK_SPECS))
def test_deterministic_flag_matches_override_gate(name: str):
    if CHECK_SPECS[name].deterministic:
        validate_severity_override(name, "error")
    else:
        with pytest.raises(ValueError, match="heuristic"):
            validate_severity_override(name, "error")


@pytest.mark.parametrize("name", list(CHECK_SPECS))
def test_accepts_round_axis_matches_signature(name: str):
    params = inspect.signature(CHECK_SPECS[name].fn).parameters
    assert CHECK_SPECS[name].accepts_round_axis == ("round_axis" in params)


@pytest.mark.parametrize("name", list(CHECK_SPECS))
def test_declared_target_flags_match_signature(name: str):
    """The dispatcher passes expected_distance positionally (second
    parameter) and expected_redundancy by keyword; the CheckSpec flags must
    match the signatures exactly."""
    spec = CHECK_SPECS[name]
    params = list(inspect.signature(spec.fn).parameters)
    assert spec.accepts_expected_distance == (
        len(params) > 1 and params[1] == "expected_distance"
    )
    assert spec.accepts_expected_redundancy == ("expected_redundancy" in params)


@pytest.mark.parametrize("name", list(CHECK_SPECS))
def test_accepts_single_decoding_graph_matches_signature(name: str):
    params = inspect.signature(CHECK_SPECS[name].fn).parameters
    assert CHECK_SPECS[name].accepts_single_decoding_graph == (
        "single_decoding_graph" in params
    )


@pytest.mark.parametrize("name", list(CHECK_SPECS))
def test_accepts_max_load_matches_signature(name: str):
    spec = CHECK_SPECS[name]
    params = inspect.signature(spec.fn).parameters
    assert spec.accepts_max_load == ("max_load" in params)


def test_error_default_severity_implies_deterministic():
    for spec in CHECK_SPECS.values():
        if spec.severity == "error":
            assert spec.deterministic, spec.name


@pytest.mark.parametrize(
    "name", [n for n, s in CHECK_SPECS.items() if s.substrate and s.severity == "error"]
)
def test_substrate_error_failure_cascades(name: str):
    failing = {
        "detectability": "error(0.1) L0\n",
        "observable_coverage": "error(0.1) D0\ndetector D0\nlogical_observable L0\n",
        "probability_bounds": "error(0) D0 L0\n",
    }[name]
    report = emlint.check(
        failing, checks={name: ALL_CHECKS[name], "sensitivity": check_sensitivity}
    )
    by_name = {r.name: r for r in report.results}
    assert by_name[name].severity == "error" and not by_name[name].passed
    assert by_name["sensitivity"].status == "inconclusive"


def test_connectivity_is_substrate_when_upgraded_to_error():
    """connectivity's error-severity failure (profile upgrade) cascades too."""
    dem = "error(0.1) D0 L0\nerror(0.1) D1\n"
    report = emlint.check(
        dem,
        profile="strict-dem",
        context={"circuit_role": "memory", "complete_syndrome": True},
    )
    by_name = {r.name: r for r in report.results}
    assert by_name["connectivity"].severity == "error"
    assert by_name["sensitivity"].status == "inconclusive"


def test_non_substrate_failure_does_not_cascade():
    report = emlint.check("error(0.1) D0 L0\nerror(0.1) D0 L0\n")
    assert not any(r.status == "inconclusive" for r in report.results)


def test_required_claim_gates_detectability():
    dem = "error(0.1) D0 L0\n"
    missing = emlint.check(dem, context={"circuit_role": "memory"})
    false_claim = emlint.check(dem, context={"complete_syndrome": False})
    by_missing = {r.name: r for r in missing.results}
    by_false = {r.name: r for r in false_claim.results}
    assert by_missing["detectability"].status == "inconclusive"
    assert "missing required context: complete_syndrome" in (
        by_missing["detectability"].message
    )
    assert by_false["detectability"].message == (
        "inconclusive: complete_syndrome must be true for detectability"
    )


def test_role_override_claim_reenables_detectability():
    dem = "error(0.1) D0 L0\n"
    blocked = emlint.check(dem, context={"circuit_role": "state_preparation"})
    reenabled = emlint.check(
        dem,
        context={"circuit_role": "state_preparation", "complete_syndrome": True},
    )
    det_blocked = next(r for r in blocked.results if r.name == "detectability")
    det_reenabled = next(r for r in reenabled.results if r.name == "detectability")
    assert det_blocked.status == "skipped"
    assert det_reenabled.status == "verdict"


def test_duplicates_finalize_hook_applies_dem_assembly():
    dem = "error(0.1) D0\nerror(0.2) D0\n"
    plain = emlint.check(dem, checks={"duplicates": ALL_CHECKS["duplicates"]})
    mono = emlint.check(
        dem,
        checks={"duplicates": ALL_CHECKS["duplicates"]},
        context={"dem_assembly": "monolithic"},
    )
    assert plain.results[0].message != mono.results[0].message
    assert "monolithic" in mono.results[0].message
    hooks = [n for n, s in CHECK_SPECS.items() if s.finalize is not None]
    assert hooks == ["duplicates"]


# ---------------------------------------------------------------------------
# Spec validation
# ---------------------------------------------------------------------------


def _spec(**kwargs) -> CheckSpec:
    base = dict(
        name="x",
        fn=check_sensitivity,
        severity="warning",
        deterministic=False,
        scope="template_local",
    )
    base.update(kwargs)
    return CheckSpec(**base)  # type: ignore[arg-type]


def test_validate_specs_rejects_heuristic_error_check():
    with pytest.raises(ValueError, match="must be deterministic"):
        _validate_specs((_spec(severity="error"),))


def test_validate_specs_rejects_duplicate_name():
    with pytest.raises(ValueError, match="duplicate check spec"):
        _validate_specs((_spec(), _spec()))


def test_validate_specs_rejects_dangling_role_override():
    with pytest.raises(ValueError, match="role_override_claim"):
        _validate_specs((_spec(role_override_claim="complete_syndrome"),))


# ---------------------------------------------------------------------------
# Shared severity-override helpers (TD:60)
# ---------------------------------------------------------------------------


def _result(status: str = "verdict") -> PropertyResult:
    return PropertyResult(
        name="sensitivity",
        passed=False,
        severity="warning",
        message="m",
        status=status,  # type: ignore[arg-type]
    )


def test_apply_override_returns_original_and_rewrites_verdict():
    res = _result()
    assert apply_severity_override(res, "info") == "warning"
    assert res.severity == "info"


@pytest.mark.parametrize("status", ["skipped", "inconclusive"])
def test_apply_override_is_noop_on_non_verdicts(status: str):
    res = _result(status)
    assert apply_severity_override(res, "info") is None
    assert res.severity == "warning"


def test_apply_override_is_noop_on_missing_result():
    assert apply_severity_override(None, "info") is None


def test_apply_override_rejects_invalid_target():
    with pytest.raises(ValueError, match="invalid override severity"):
        apply_severity_override(_result(), "fatal")


@pytest.mark.parametrize(
    "overrides, match",
    [
        ({1: "error"}, "Unknown check 1 in severity_overrides."),
        ({"sensitivity": 2}, "Invalid override severity 2 for sensitivity"),
        ({"nope": "error"}, "Unknown check 'nope' in severity_overrides. Available"),
        ({"sensitivity": "fatal"}, "Invalid override severity 'fatal'"),
        ({"sensitivity": "error"}, "heuristic and cannot be upgraded"),
        ({"detectability": "warning"}, "weakens the severity contract"),
    ],
)
def test_validate_overrides_rejects(overrides, match):
    with pytest.raises(ValueError, match=re.escape(match)):
        validate_severity_overrides(overrides, ALL_CHECKS)


def test_validate_overrides_accepts_and_preserves_order():
    table = {"connectivity": "error", "detectability": "warning"}
    assert validate_severity_overrides(table, ALL_CHECKS, allow_downgrade=True) == table
