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
    """connectivity's error-severity failure (single-decoding-graph claim) cascades too."""
    dem = "error(0.1) D0 L0\nerror(0.1) D1\n"
    report = emlint.check(
        dem,
        profile="strict-dem",
        context={
            "circuit_role": "memory",
            "complete_syndrome": True,
            "single_decoding_graph": True,
        },
    )
    by_name = {r.name: r for r in report.results}
    assert by_name["connectivity"].severity == "error"
    assert by_name["sensitivity"].status == "inconclusive"


def test_strict_dem_alone_keeps_connectivity_a_warning():
    """strict-dem does not raise connectivity: a correct Stim circuit whose only
    noise is before-round data depolarization has final-layer detectors no
    fault flips, so its graph is split.
    A run raises connectivity to error by declaring single_decoding_graph."""
    import stim

    dem = stim.Circuit.generated(
        "surface_code:rotated_memory_z",
        distance=3,
        rounds=3,
        before_round_data_depolarization=0.01,
    ).detector_error_model()
    report = emlint.check(dem, profile="strict-dem")
    by_name = {r.name: r for r in report.results}
    assert not by_name["connectivity"].passed
    assert by_name["connectivity"].severity == "warning"
    # no substrate cascade: downstream checks keep their verdicts
    assert by_name["sensitivity"].status == "verdict"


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
        level="semantic",
    )
    base.update(kwargs)
    return CheckSpec(**base)  # type: ignore[arg-type]


def test_validate_specs_rejects_heuristic_error_check():
    with pytest.raises(ValueError, match="must be deterministic"):
        _validate_specs((_spec(severity="error"),))


def test_validate_specs_rejects_duplicate_name():
    with pytest.raises(ValueError, match="duplicate check spec"):
        _validate_specs((_spec(), _spec()))


def test_validate_specs_rejects_error_semantic_check():
    # An error must name what it judges: a hypothesis or a consumer.
    with pytest.raises(ValueError, match="must name the"):
        _validate_specs((_spec(severity="error", deterministic=True),))


@pytest.mark.parametrize(
    "kwargs, match",
    [
        ({"level": "representation"}, "consumer"),
        ({"consumer": "PyMatching"}, "consumer"),
        ({"level": "intent"}, "hypothesis"),
        ({"hypothesis": "H1"}, "hypothesis"),
        ({"required_claims": ("complete_syndrome",)}, "intent"),
    ],
)
def test_validate_specs_enforces_level_fields(kwargs, match):
    with pytest.raises(ValueError, match=match):
        _validate_specs((_spec(**kwargs),))


def test_every_error_check_names_a_hypothesis_or_consumer():
    for name, spec in CHECK_SPECS.items():
        if spec.severity == "error" or spec.accepts_single_decoding_graph:
            assert spec.level in ("representation", "intent"), name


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


def test_docs_levels_table_matches_the_registry():
    # docs/checks.md "Levels" lists each check's level and what it judges.
    from pathlib import Path

    text = (Path(__file__).parent.parent / "docs" / "checks.md").read_text()
    header = "| Check | Level | Hypothesis (intent) or consumer (representation) |"
    rows = text.split(header, 1)[1].split("\n\n", 1)[0].strip().splitlines()[1:]
    documented = {}
    for row in rows:
        name, level, judges = [c.strip() for c in row.strip("|").split("|")]
        documented[name.strip("`")] = (level, judges)
    assert documented == {
        name: (spec.level, spec.hypothesis or spec.consumer or "—")
        for name, spec in CHECK_SPECS.items()
    }


# ---------------------------------------------------------------------------
# Unified multi-layer check metadata & rule-ID plumbing
# ---------------------------------------------------------------------------


def test_all_three_layers_share_check_metadata_and_register_rule_ids():
    from types import MappingProxyType

    from emlint.checks import DEM_RULE_IDS
    from emlint.circuits import (
        CIRCUIT_CHECK_SPECS,
        CIRCUIT_RULE_IDS,
        DETERMINISTIC_CIRCUIT_CHECKS,
    )
    from emlint.codes import (
        CODE_CHECKS,
        CODE_CHECK_SPECS,
        CODE_RULE_IDS,
        DEFAULT_CODE_CHECKS,
        DETERMINISTIC_CODE_CHECKS,
    )
    from emlint.profiles import all_rule_ids, resolve_rule_id
    from emlint.report import (
        RULE_IDS,
        CheckMetadata,
        lookup_rule_id,
        registered_rule_ids,
        require_rule_id,
    )

    for specs, expected_map, prefix in (
        (CHECK_SPECS, DEM_RULE_IDS, "DEM"),
        (CIRCUIT_CHECK_SPECS, CIRCUIT_RULE_IDS, "CIRC"),
        (CODE_CHECK_SPECS, CODE_RULE_IDS, "QEC"),
    ):
        assert isinstance(specs, MappingProxyType)
        assert set(specs) == set(expected_map)
        for name, spec in specs.items():
            assert isinstance(spec, CheckMetadata)
            assert spec.name == name
            assert spec.rule_id == expected_map[name]
            assert spec.rule_id.startswith(prefix)
            assert lookup_rule_id(name) == spec.rule_id
            assert require_rule_id(name) == spec.rule_id
            assert resolve_rule_id(name) == spec.rule_id
            # PropertyResult attaches the registered rule_id automatically.
            res = PropertyResult(
                name=name, passed=True, severity=spec.severity, message="ok"
            )
            assert res.rule_id == spec.rule_id

    assert RULE_IDS == DEM_RULE_IDS
    assert DETERMINISTIC_CIRCUIT_CHECKS == frozenset(
        name for name, spec in CIRCUIT_CHECK_SPECS.items() if spec.deterministic
    )
    assert DETERMINISTIC_CODE_CHECKS == frozenset(
        name for name, spec in CODE_CHECK_SPECS.items() if spec.deterministic
    )
    assert set(CODE_CHECKS) == {
        name for name, spec in CODE_CHECK_SPECS.items() if not spec.pairwise
    }
    assert "stabilizer_equality" not in CODE_CHECKS
    assert DEFAULT_CODE_CHECKS == tuple(CODE_CHECKS)

    all_registered = registered_rule_ids()
    resolved_all = all_rule_ids()
    for mapping in (DEM_RULE_IDS, CIRCUIT_RULE_IDS, CODE_RULE_IDS):
        for name, rid in mapping.items():
            assert all_registered[name] == rid
            assert resolved_all[name] == rid
    assert resolve_rule_id("nonexistent_check") is None
    with pytest.raises(KeyError, match="no rule_id registered"):
        require_rule_id("nonexistent_check")


def test_register_rule_ids_and_build_spec_registry_reject_invalid_declarations():
    from emlint.report import (
        CheckMetadata,
        build_spec_registry,
        register_rule_ids,
    )

    bad_meta = CheckMetadata(
        name="fake_check",
        fn=check_sensitivity,
        severity="warning",
        deterministic=False,
        rule_id="DEM999",
    )
    with pytest.raises(ValueError, match="duplicate check spec"):
        build_spec_registry((bad_meta, bad_meta))

    with pytest.raises(ValueError, match="unknown rule prefix"):
        register_rule_ids("BOGUS", {"fake_check": bad_meta})

    with pytest.raises(ValueError, match="does not match spec.name"):
        register_rule_ids("DEM", {"other_name": bad_meta})

    bad_sev = CheckMetadata(
        name="fake_sev",
        fn=check_sensitivity,
        severity="info",  # type: ignore[arg-type]
        deterministic=False,
        rule_id="DEM997",
    )
    with pytest.raises(ValueError, match="invalid spec severity"):
        register_rule_ids("DEM", {"fake_sev": bad_sev})

    heuristic_err = CheckMetadata(
        name="fake_err",
        fn=check_sensitivity,
        severity="error",
        deterministic=False,
        rule_id="DEM998",
    )
    with pytest.raises(ValueError, match="must be deterministic"):
        register_rule_ids("DEM", {"fake_err": heuristic_err})

    for bad_rid in ("", "DEM", "DEM1", "DEMfoo", "CIRC999"):
        bad_id_meta = CheckMetadata(
            name="fake_prefix",
            fn=check_sensitivity,
            severity="warning",
            deterministic=False,
            rule_id=bad_rid,
        )
        with pytest.raises(ValueError, match="must match DEMNNN"):
            register_rule_ids("DEM", {"fake_prefix": bad_id_meta})

    dup_id = CheckMetadata(
        name="fake_dup",
        fn=check_sensitivity,
        severity="warning",
        deterministic=False,
        rule_id="DEM001",
    )
    with pytest.raises(ValueError, match="duplicate rule_id 'DEM001'"):
        register_rule_ids("DEM", {"fake_dup": dup_id})

    # Conflicting rule_id for an already-registered check name.
    conflicting = CheckMetadata(
        name="detectability",
        fn=check_sensitivity,
        severity="warning",
        deterministic=False,
        rule_id="DEM996",
    )
    with pytest.raises(ValueError, match="already registered with rule_id 'DEM001'"):
        register_rule_ids("DEM", {"detectability": conflicting})

    # Duplicate rule_id within the same batch.
    batch_a = CheckMetadata(
        name="fake_batch_a",
        fn=check_sensitivity,
        severity="warning",
        deterministic=False,
        rule_id="DEM995",
    )
    batch_b = CheckMetadata(
        name="fake_batch_b",
        fn=check_sensitivity,
        severity="warning",
        deterministic=False,
        rule_id="DEM995",
    )
    with pytest.raises(ValueError, match="duplicate rule_id 'DEM995'"):
        register_rule_ids("DEM", {"fake_batch_a": batch_a, "fake_batch_b": batch_b})

    # Idempotent re-registration of existing DEM specs succeeds.
    assert register_rule_ids("DEM", CHECK_SPECS) == {
        name: spec.rule_id for name, spec in CHECK_SPECS.items()
    }


def test_circuit_and_code_specs_match_actual_failing_severities_and_profiles():
    import stim
    from emlint.circuits import CIRCUIT_CHECK_SPECS, from_circuit
    from emlint.codes import CODE_CHECK_SPECS, CodeModel
    from emlint.profiles import base_severity, validate_severity_override

    # Verify profiles base_severity & validate_severity_override across all three layers.
    assert base_severity("stabilizer_equality") == "warning"
    validate_severity_override("stabilizer_equality", "warning")
    validate_severity_override("stabilizer_equality", "error")
    with pytest.raises(ValueError, match="downgrading"):
        validate_severity_override("stabilizer_equality", "info")

    for name, spec in CIRCUIT_CHECK_SPECS.items():
        assert base_severity(name) == spec.severity
        if spec.deterministic:
            validate_severity_override(name, "error")
        else:
            with pytest.raises(ValueError, match="heuristic"):
                validate_severity_override(name, "error")

    for name, spec in CODE_CHECK_SPECS.items():
        assert base_severity(name) == spec.severity
        validate_severity_override(name, "error")

    assert base_severity("unknown_custom_check") == "error"
    with pytest.raises(ValueError, match="heuristic"):
        validate_severity_override("unknown_custom_check", "error")

    # Behavioral check: every code check's failing severity matches CODE_CHECK_SPECS.
    code_failures = {
        "redundant_stabilizers": CodeModel(
            n=2, stabilizers=[stim.PauliString("ZZ"), stim.PauliString("-ZZ")]
        ),
        "stabilizer_commutativity": CodeModel(
            n=2, stabilizers=[stim.PauliString("XI"), stim.PauliString("ZI")]
        ),
        "logical_dimension_corank": CodeModel(
            n=2, stabilizers=[stim.PauliString("ZZ")], k_claimed=2
        ),
        "logical_anticommutativity": CodeModel(
            n=2,
            stabilizers=[stim.PauliString("ZZ")],
            logical_x=[stim.PauliString("XX")],
            logical_z=[stim.PauliString("XX")],
        ),
        "logical_synthesis": CodeModel(
            n=2,
            stabilizers=[stim.PauliString("ZZ")],
            logical_x=[stim.PauliString("IZ")],
            logical_z=[stim.PauliString("ZZ")],
        ),
    }
    for name, code in code_failures.items():
        spec = CODE_CHECK_SPECS[name]
        res = spec.fn(code)
        assert not res.passed and res.status == "verdict"
        assert res.severity == spec.severity
        assert res.rule_id == spec.rule_id

    eq_spec = CODE_CHECK_SPECS["stabilizer_equality"]
    eq_res = eq_spec.fn(
        CodeModel(n=2, stabilizers=[stim.PauliString("ZZ")]),
        CodeModel(n=3, stabilizers=[stim.PauliString("ZZZ")]),
    )
    assert not eq_res.passed and eq_res.status == "verdict"
    assert eq_res.severity == eq_spec.severity == "warning"
    assert eq_res.rule_id == eq_spec.rule_id == "QEC006"

    # Behavioral check: deterministic vs heuristic circuit checks match CIRCUIT_CHECK_SPECS.
    bad_rec = from_circuit("M 0\nDETECTOR rec[-2]\n")
    r_rec = CIRCUIT_CHECK_SPECS["record_lookback"].fn(bad_rec)
    assert not r_rec.passed and r_rec.severity == "error" and r_rec.rule_id == "CIRC001"

    bad_det = from_circuit("H 0\nM 0\nDETECTOR rec[-1]\n")
    r_det = CIRCUIT_CHECK_SPECS["noiseless_detector_determinism"].fn(bad_det)
    assert not r_det.passed and r_det.severity == "error" and r_det.rule_id == "CIRC002"

    bad_action = from_circuit("H 0\n")
    r_act = CIRCUIT_CHECK_SPECS["logical_action"].fn(
        bad_action, declared_action={"Z0": "Z0"}
    )
    assert not r_act.passed and r_act.severity == "error" and r_act.rule_id == "CIRC011"

    # Heuristic circuit check failing at warning.
    unmeasured = from_circuit("M 0 1\nDETECTOR rec[-1]\n")
    r_cov = CIRCUIT_CHECK_SPECS["measurement_coverage"].fn(unmeasured)
    assert (
        not r_cov.passed
        and r_cov.severity == CIRCUIT_CHECK_SPECS["measurement_coverage"].severity
        and r_cov.rule_id == "CIRC005"
    )
