"""Tests for the unified provenance and calibration-metadata context schema."""

from __future__ import annotations

import pytest

import emlint
from emlint.context import (
    CONTEXT_SCHEMA_VERSION,
    KNOWN_CONTEXT_KEYS,
    ContextSchema,
    parse_context,
)
from emlint.frontends import from_stim_dem
import stim

# ---------------------------------------------------------------------------
# Passing cases
# ---------------------------------------------------------------------------


def test_parse_empty_context_returns_default_v1_schema() -> None:
    schema = parse_context(None)
    assert isinstance(schema, ContextSchema)
    assert schema.schema_version == CONTEXT_SCHEMA_VERSION
    assert schema.to_dict() == {}
    assert schema.to_dict(include_schema_version=True) == {
        "schema_version": CONTEXT_SCHEMA_VERSION
    }


def test_parse_context_full_schema_round_trip_and_apply_to_model() -> None:
    raw = {
        "schema_version": "1",
        "circuit_role": "memory",
        "complete_syndrome": "true",
        "single_decoding_graph": True,
        "noise_convention": "independent",
        "dem_assembly": "monolithic",
        "round_axis": "-1",
        "max_load": "0.3",
        "expected_observables": "2",
        "expected_detector_ids": "0,1,2",
        "fault_provenance": "transformed",
        "transformation_note": "merged parallel edges",
        "circuit_generation_path": "stim.Circuit.generated",
        "circuit_converter": "stim",
        "circuit_converter_version": "1.16.0",
        "channel_spec": {"kind": "depolarizing1", "p": 0.003},
        "allowed_rates": "0.001,0.002",
        "calibration_metadata": {"leakage_rate": 1e-4, "device": "grid-7"},
        "declared_alignment": {"label": "round-reverse", "detectors": {1: 0, 0: 1}},
    }
    schema = parse_context(raw)
    assert schema.complete_syndrome is True
    assert schema.round_axis == -1
    assert schema.max_load == 0.3
    assert schema.expected_observables == 2
    assert schema.expected_detector_ids == frozenset({0, 1, 2})
    assert schema.allowed_rates == (0.001, 0.002)
    assert schema.calibration_metadata is not None
    assert schema.calibration_metadata["device"] == "grid-7"
    assert schema.declared_alignment is not None
    assert schema.declared_alignment["label"] == "round-reverse"

    model = from_stim_dem(stim.DetectorErrorModel("error(0.01) D0 L0\n"))
    schema.apply_to_model(model)
    assert model.expected_observables == 2
    assert model.expected_detector_ids == frozenset({0, 1, 2})
    assert model.fault_provenance == "transformed"
    assert model.transformation_note == "merged parallel edges"
    assert model.circuit_converter == "stim"
    assert model.channel_spec == {"kind": "depolarizing1", "p": 0.003}
    assert model.allowed_rates == [0.001, 0.002]


def test_emlint_check_accepts_context_schema_instance() -> None:
    schema = parse_context(
        {
            "circuit_role": "memory",
            "complete_syndrome": True,
            "calibration_metadata": {"source": "cryo-run-1"},
        }
    )
    report = emlint.check("detector D0\nerror(0.01) D0 L0\n", context=schema)
    assert report.all_passed()
    assert report.context["circuit_role"] == "memory"
    assert report.context["calibration_metadata"] == {"source": "cryo-run-1"}


# ---------------------------------------------------------------------------
# Failing cases (loud validation on unknown keys and invalid types)
# ---------------------------------------------------------------------------


def test_parse_context_rejects_unknown_key_loudly() -> None:
    with pytest.raises(ValueError, match="Unknown context key"):
        parse_context({"typo_expected_obs": 1})

    with pytest.raises(ValueError, match="Unknown context key"):
        emlint.check("detector D0\nerror(0.01) D0 L0\n", context={"bogus_key": "x"})


def test_circuit_cli_provenance_keys_are_schema_keys() -> None:
    # ``emlint check --circuit`` stamps these onto the context it forwards to
    # emlint.check(); a strict schema that omits them rejects every circuit run.
    raw = {"input_kind": "circuit", "circuit_checks": "none", "dem_buildable": True}
    schema = parse_context(raw)
    assert schema.to_dict() == raw
    report = emlint.check("detector D0\nerror(0.01) D0 L0\n", context=raw)
    assert report.context == raw
    with pytest.raises(ValueError, match="dem_buildable must be a boolean"):
        parse_context({"dem_buildable": "maybe"})


def test_parse_context_allows_unknown_key_only_when_non_strict() -> None:
    schema = parse_context({"circuit_role": "memory", "custom_ext": 42}, strict=False)
    assert schema.circuit_role == "memory"


def test_parse_context_rejects_unsupported_schema_version() -> None:
    with pytest.raises(ValueError, match="Unsupported context schema_version"):
        parse_context({"schema_version": "99"})


@pytest.mark.parametrize(
    ("raw", "match"),
    [
        ({"complete_syndrome": "maybe"}, "complete_syndrome must be a boolean"),
        ({"single_decoding_graph": 1}, "single_decoding_graph must be a boolean"),
        ({"fault_provenance": [1]}, "fault_provenance must be a string"),
        ({"circuit_converter_version": {"v": 1}}, "must be a string"),
        ({"decoder": "   "}, "decoder must be a non-empty string"),
        (
            {"calibration_metadata": "not-a-dict"},
            "calibration_metadata must be a mapping",
        ),
        (
            {"calibration_metadata": {1: "bad"}},
            "calibration_metadata keys must be strings",
        ),
        ({"declared_alignment": [1, 2]}, "declared_alignment must be a mapping"),
    ],
)
def test_parse_context_rejects_invalid_field_types(
    raw: dict[str, object], match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        parse_context(raw)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # Numeric TOML values were str()-coerced before the schema existed.
        ({"circuit_converter_version": 1.0}, {"circuit_converter_version": "1.0"}),
        ({"circuit_converter_version": 2}, {"circuit_converter_version": "2"}),
        ({"transformation_note": 42}, {"transformation_note": "42"}),
        ({"circuit_converter": True}, {"circuit_converter": "True"}),
    ],
)
def test_legacy_provenance_fields_keep_pre_schema_coercion(
    raw: dict[str, object], expected: dict[str, object]
) -> None:
    assert parse_context(raw).to_dict() == expected
    report = emlint.check("detector D0\nerror(0.01) D0 L0\n", context=raw)
    assert report.context == raw


def test_known_context_keys_matches_dataclass_fields() -> None:
    from dataclasses import fields

    assert KNOWN_CONTEXT_KEYS == frozenset(f.name for f in fields(ContextSchema))


@pytest.mark.parametrize(
    "field, value",
    [
        ("expected_distance", 0),
        ("expected_distance", -3),
        ("expected_distance", True),
        ("expected_redundancy", -1),
        ("expected_redundancy", True),
        ("max_load", -0.1),
        ("max_load", 1.1),
        ("max_load", True),
        ("max_load", float("nan")),
        ("round_axis", True),
    ],
)
def test_direct_schema_is_validated_like_a_mapping(field, value):
    """ContextSchema(...) built directly no longer bypasses the field
    validation that the equivalent mapping goes through."""
    with pytest.raises(ValueError):
        parse_context({field: value})
    with pytest.raises(ValueError):
        parse_context(ContextSchema(**{field: value}))
    with pytest.raises(ValueError):
        emlint.check("error(0.1) D0 L0", context=ContextSchema(**{field: value}))


@pytest.mark.parametrize(
    "raw, expected",
    [("3", 3), (3, 3), (" 7", 7)],
)
def test_expected_distance_parses_positive_integers(raw, expected):
    """The declared target keys have dedicated validation tests."""
    assert parse_context({"expected_distance": raw}).expected_distance == expected
    assert parse_context({"expected_redundancy": raw}).expected_redundancy == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("0.3", 0.3), (0.3, 0.3), (0, 0.0), (1, 1.0)],
)
def test_max_load_parses_unit_interval_values(raw, expected):
    schema = parse_context({"max_load": raw})
    assert schema.max_load == expected
    assert schema.to_dict() == {"max_load": expected}


def test_expected_detector_ids_empty_string_rejected_empty_list_kept() -> None:
    """An empty string (``--context expected_detector_ids=``) would declare no
    detectors and hide dead ones; an explicit empty collection still
    declares a detector-free DEM."""
    for raw in ("", "  "):
        with pytest.raises(ValueError, match="expected_detector_ids"):
            parse_context({"expected_detector_ids": raw}, strict=True)
    assert (
        parse_context({"expected_detector_ids": []}, strict=True).expected_detector_ids
        == frozenset()
    )
