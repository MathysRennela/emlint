"""Typed, versioned provenance and calibration-metadata context schema.

Provides the single validated contract for ``--context`` / ``[tool.emlint.context]``
and ``ErrorModel`` provenance/calibration metadata shared across single-DEM
checks and the circuit layer (``emlint.circuits``).

Invalid keys or types fail loudly with ``ValueError`` (exit code ``3`` in the
CLI) rather than being silently ignored.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from emlint.model import (
    FAULT_PROVENANCE_VALUES,
    ErrorModel,
    normalize_allowed_rates,
    validate_channel_spec,
)

CONTEXT_SCHEMA_VERSION = "1"

KNOWN_CONTEXT_KEYS: frozenset[str] = frozenset(
    {
        "schema_version",
        # Applicability & circuit-role declarations
        "circuit_role",
        "complete_syndrome",
        "decoder",
        "single_decoding_graph",
        "noise_convention",
        "dem_assembly",
        "round_axis",
        "expected_distance",
        "expected_redundancy",
        "max_load",
        # Absence-of-structure declarations
        "expected_observables",
        "expected_detector_ids",
        # Provenance metadata
        "fault_provenance",
        "transformation_note",
        "circuit_generation_path",
        "circuit_converter",
        "circuit_converter_version",
        # Circuit-front-end run provenance (set by ``emlint check --circuit``)
        "input_kind",
        "circuit_checks",
        "dem_buildable",
        "dem_options",
        # Noise-channel, rate-snapshot, and calibration / leakage metadata
        "channel_spec",
        "allowed_rates",
        "calibration_metadata",
        # Declared relational / equivalence label alignment metadata
        "declared_alignment",
        "relation_intent",
    }
)

_VALID_RELATION_INTENTS: frozenset[str] = frozenset(
    {"derived", "support_faithful", "extended"}
)

# Values ``duplicates`` reads from ``dem_assembly``; anything else would be a
# silent no-op, so it is rejected.
_VALID_DEM_ASSEMBLIES: tuple[str, ...] = ("monolithic", "concatenated")


def _parse_dem_assembly(value: object) -> str | None:
    """Parse the ``dem_assembly`` declaration read by ``duplicates``."""
    if value is None:
        return None
    if not isinstance(value, str) or value.strip() not in _VALID_DEM_ASSEMBLIES:
        raise ValueError(
            f"dem_assembly must be 'monolithic' or 'concatenated' (got {value!r})"
        )
    return value.strip()


def _parse_fault_provenance(value: object) -> str | None:
    """Parse ``fault_provenance`` against the values ``ErrorModel`` accepts."""
    parsed = _parse_string(value, "fault_provenance")
    if parsed is None:
        return None
    if parsed not in FAULT_PROVENANCE_VALUES:
        raise ValueError(
            "fault_provenance must be one of "
            f"{', '.join(FAULT_PROVENANCE_VALUES)} (got {parsed!r})"
        )
    return parsed


def _parse_relation_intent(value: object) -> str | None:
    """Parse the ``relation_intent`` declaration for ``emlint relate``."""
    parsed = _parse_string(value, "relation_intent")
    if parsed is None:
        return None
    if parsed not in _VALID_RELATION_INTENTS:
        raise ValueError(
            "relation_intent must be one of 'derived', 'support_faithful', "
            f"or 'extended' (got {parsed!r})"
        )
    return parsed


def _parse_signed_int(value: object, name: str) -> int | None:
    """Parse an exact signed integer context parameter (e.g. ``round_axis``)."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{name} must be an integer, not a boolean")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError as exc:
            raise ValueError(f"{name} must be an integer") from exc
    raise ValueError(f"{name} must be an integer")


def _parse_positive_int(value: object, name: str) -> int | None:
    """Parse an exact positive integer context parameter (``expected_distance``)."""
    parsed = _parse_signed_int(value, name)
    if parsed is not None and parsed < 1:
        raise ValueError(f"{name} must be a positive integer")
    return parsed


def _parse_nonnegative_count(value: object, name: str) -> int | None:
    """Parse exact integer context counts without truncating invalid values."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a non-negative integer, not a boolean")
    if isinstance(value, int):
        count = value
    elif isinstance(value, str):
        try:
            count = int(value)
        except ValueError as exc:
            raise ValueError(f"{name} must be a non-negative integer") from exc
    else:
        raise ValueError(f"{name} must be a non-negative integer")
    if count < 0:
        raise ValueError(f"{name} must be non-negative")
    return count


def _parse_unit_interval_float(value: object, name: str) -> float | None:
    """Parse a finite context probability in the closed interval [0, 1]."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a finite number in [0, 1]")
    if isinstance(value, (int, float, str)):
        try:
            parsed = float(value)
        except (OverflowError, ValueError) as exc:
            raise ValueError(f"{name} must be a finite number in [0, 1]") from exc
    else:
        raise ValueError(f"{name} must be a finite number in [0, 1]")
    if not math.isfinite(parsed) or not 0 <= parsed <= 1:
        raise ValueError(f"{name} must be a finite number in [0, 1]")
    return parsed


def _parse_detector_ids(value: object) -> frozenset[int] | None:
    """Parse exact detector IDs from a list, set, or comma-separated string.

    An explicit empty collection declares a detector-free DEM. An empty (or
    blank) string is rejected: it is what ``--context expected_detector_ids=``
    or an unset shell variable produces, and reading it as the empty set
    would declare no detectors and hide dead ones.
    """
    if value is None:
        return None
    if isinstance(value, str):
        if not value.strip():
            raise ValueError(
                "expected_detector_ids must list at least one detector ID when "
                "given as a string (got an empty value); pass an empty list "
                "through the Python API to declare a detector-free DEM"
            )
        raw_ids: list[object] = list(value.split(","))
    elif isinstance(value, (list, tuple, set, frozenset)):
        raw_ids = list(value)
    else:
        raise ValueError("expected_detector_ids must be a list of non-negative IDs")

    ids: list[int] = []
    for raw_id in raw_ids:
        detector_id = _parse_nonnegative_count(raw_id, "expected_detector_ids entry")
        if detector_id is None:
            raise ValueError(
                "expected_detector_ids entries must be non-negative integers"
            )
        ids.append(detector_id)
    if len(ids) != len(set(ids)):
        raise ValueError("expected_detector_ids must not contain duplicates")
    return frozenset(ids)


def _parse_allowed_rates(value: object) -> list[float] | None:
    """Parse ``allowed_rates`` from a collection or comma-separated string."""
    if isinstance(value, str):
        try:
            value = [float(part) for part in value.split(",")]
        except ValueError:
            raise ValueError(
                f"allowed_rates must be comma-separated numbers (got {value!r})"
            ) from None
    try:
        return normalize_allowed_rates(value)
    except TypeError as exc:
        raise ValueError(str(exc)) from exc


def _parse_bool(value: object, name: str) -> bool | None:
    """Parse a strict boolean context field (accepting ``'true'``/``'false'``)."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered == "true":
            return True
        if lowered == "false":
            return False
    raise ValueError(f"{name} must be a boolean (got {value!r})")


def _parse_string(value: object, name: str, *, allow_empty: bool = False) -> str | None:
    """Parse a string context field.

    Scalar TOML/CLI values (``bool``/``int``/``float``) are stringified, as the
    pre-schema parser did for provenance fields (so e.g. a numeric
    ``circuit_converter_version = 1.0`` keeps working); containers and
    other non-scalar types fail loudly.
    """
    if value is None:
        return None
    if isinstance(value, (bool, int, float)):
        value = str(value)
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string (got {type(value).__name__})")
    if not allow_empty and not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


def _parse_string_keyed_mapping(value: object, name: str) -> Mapping[str, Any] | None:
    """Parse an immutable string-keyed mapping (e.g. calibration or alignment)."""
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ValueError(
            f"{name} must be a mapping (got {type(value).__name__}); "
            f"set {name} as a table in [tool.emlint.context]"
        )
    bad_keys = [k for k in value if not isinstance(k, str)]
    if bad_keys:
        raise ValueError(f"{name} keys must be strings (got {bad_keys!r})")
    return MappingProxyType(dict(value))


@dataclass(frozen=True)
class ContextSchema:
    """Typed, versioned metadata context shared across emlint layers."""

    schema_version: str = CONTEXT_SCHEMA_VERSION
    # Applicability & circuit-role declarations
    circuit_role: str | None = None
    complete_syndrome: bool | None = None
    decoder: str | None = None
    single_decoding_graph: bool | None = None
    noise_convention: str | None = None
    dem_assembly: str | None = None
    round_axis: int | None = None
    # Declared code distance: the refutation target of ``distance`` (opt-in).
    expected_distance: int | None = None
    # Declared code-family detector redundancy: the gate of ``detector_redundancy``.
    expected_redundancy: int | None = None
    # Opt-in folded detector-noise probability bound.
    max_load: float | None = None
    # Absence-of-structure declarations
    expected_observables: int | None = None
    expected_detector_ids: frozenset[int] | None = None
    # Provenance metadata
    fault_provenance: str | None = None
    transformation_note: str | None = None
    circuit_generation_path: str | None = None
    circuit_converter: str | None = None
    circuit_converter_version: str | None = None
    # Circuit-front-end run provenance (set by ``emlint check --circuit``)
    input_kind: str | None = None
    circuit_checks: str | None = None
    dem_buildable: bool | None = None
    dem_options: str | None = None
    # Noise-channel, rate-snapshot, and calibration / leakage metadata
    channel_spec: Mapping[str, Any] | None = None
    allowed_rates: tuple[float, ...] | None = None
    calibration_metadata: Mapping[str, Any] | None = None
    # Declared relational / equivalence label alignment
    declared_alignment: Mapping[str, Any] | None = None
    relation_intent: str | None = None

    def apply_to_model(self, model: ErrorModel) -> None:
        """Populate ``ErrorModel`` provenance and calibration fields in place.

        Only fields this context actually sets are written: a field left
        unset (``None``) keeps the model's existing value, so metadata a caller
        attached to a pre-built ``ErrorModel`` is never silently erased.
        """
        for name in (
            "expected_observables",
            "expected_detector_ids",
            "fault_provenance",
            "transformation_note",
            "circuit_generation_path",
            "circuit_converter",
            "circuit_converter_version",
        ):
            value = getattr(self, name)
            if value is not None:
                setattr(model, name, value)
        if self.channel_spec is not None:
            model.channel_spec = dict(self.channel_spec)
        if self.allowed_rates is not None:
            model.allowed_rates = list(self.allowed_rates)

    def to_dict(self, *, include_schema_version: bool = False) -> dict[str, Any]:
        """Return a JSON-friendly dictionary of populated context fields."""
        out: dict[str, Any] = {}
        if include_schema_version:
            out["schema_version"] = self.schema_version
        scalar_fields = (
            "circuit_role",
            "complete_syndrome",
            "decoder",
            "single_decoding_graph",
            "noise_convention",
            "dem_assembly",
            "round_axis",
            "expected_distance",
            "expected_redundancy",
            "max_load",
            "expected_observables",
            "fault_provenance",
            "transformation_note",
            "circuit_generation_path",
            "circuit_converter",
            "circuit_converter_version",
            "input_kind",
            "circuit_checks",
            "dem_buildable",
            "dem_options",
            "relation_intent",
        )
        for name in scalar_fields:
            val = getattr(self, name)
            if val is not None:
                out[name] = val
        if self.expected_detector_ids is not None:
            out["expected_detector_ids"] = sorted(self.expected_detector_ids)
        if self.channel_spec is not None:
            out["channel_spec"] = dict(self.channel_spec)
        if self.allowed_rates is not None:
            out["allowed_rates"] = list(self.allowed_rates)
        if self.calibration_metadata is not None:
            out["calibration_metadata"] = dict(self.calibration_metadata)
        if self.declared_alignment is not None:
            out["declared_alignment"] = dict(self.declared_alignment)
        return out


def parse_context(
    raw: Mapping[str, Any] | ContextSchema | None,
    *,
    strict: bool = True,
) -> ContextSchema:
    """Validate and parse a raw context mapping into a typed ``ContextSchema``.

    When ``strict=True`` (the default), unknown keys raise ``ValueError`` so
    misspelled ``--context`` flags or config keys never fail silently.
    """
    if raw is None:
        return ContextSchema()
    if isinstance(raw, ContextSchema):
        if raw.schema_version != CONTEXT_SCHEMA_VERSION:
            raise ValueError(
                f"Unsupported context schema_version {raw.schema_version!r}; "
                f"expected {CONTEXT_SCHEMA_VERSION!r}"
            )
        # A directly constructed schema bypasses the field parsers: validate
        # its populated fields the same way (ContextSchema(expected_distance=0)
        # is as invalid as the mapping {"expected_distance": 0}).
        parse_context(raw.to_dict(), strict=True)
        return raw
    if not isinstance(raw, Mapping):
        raise ValueError(
            f"context must be a mapping or ContextSchema (got {type(raw).__name__})"
        )

    for key in raw:
        if not isinstance(key, str):
            raise ValueError(f"context keys must be strings (got {key!r})")

    if strict:
        unknown = sorted(set(raw) - KNOWN_CONTEXT_KEYS)
        if unknown:
            raise ValueError(
                f"Unknown context key(s): {', '.join(unknown)}. "
                f"Known keys: {', '.join(sorted(KNOWN_CONTEXT_KEYS))}."
            )

    raw_version = raw.get("schema_version")
    if raw_version is None:
        schema_version = CONTEXT_SCHEMA_VERSION
    else:
        schema_version = _parse_string(raw_version, "schema_version") or ""
        if schema_version != CONTEXT_SCHEMA_VERSION:
            raise ValueError(
                f"Unsupported context schema_version {schema_version!r}; "
                f"expected {CONTEXT_SCHEMA_VERSION!r}"
            )

    dem_assembly = _parse_dem_assembly(raw.get("dem_assembly"))

    channel_spec_raw = raw.get("channel_spec")
    try:
        validate_channel_spec(channel_spec_raw)
    except TypeError as exc:
        raise ValueError(
            f"{exc}; set channel_spec as a table in [tool.emlint.context] "
            "(it cannot be given with --context)"
        ) from exc
    channel_spec = (
        MappingProxyType(dict(channel_spec_raw))
        if isinstance(channel_spec_raw, Mapping)
        else None
    )

    allowed_rates_list = _parse_allowed_rates(raw.get("allowed_rates"))
    allowed_rates = (
        tuple(allowed_rates_list) if allowed_rates_list is not None else None
    )

    return ContextSchema(
        schema_version=schema_version,
        circuit_role=_parse_string(raw.get("circuit_role"), "circuit_role"),
        complete_syndrome=_parse_bool(
            raw.get("complete_syndrome"), "complete_syndrome"
        ),
        decoder=_parse_string(raw.get("decoder"), "decoder"),
        single_decoding_graph=_parse_bool(
            raw.get("single_decoding_graph"), "single_decoding_graph"
        ),
        noise_convention=_parse_string(raw.get("noise_convention"), "noise_convention"),
        dem_assembly=dem_assembly,
        round_axis=_parse_signed_int(raw.get("round_axis"), "round_axis"),
        expected_distance=_parse_positive_int(
            raw.get("expected_distance"), "expected_distance"
        ),
        expected_redundancy=_parse_nonnegative_count(
            raw.get("expected_redundancy"), "expected_redundancy"
        ),
        max_load=_parse_unit_interval_float(raw.get("max_load"), "max_load"),
        expected_observables=_parse_nonnegative_count(
            raw.get("expected_observables"), "expected_observables"
        ),
        expected_detector_ids=_parse_detector_ids(raw.get("expected_detector_ids")),
        fault_provenance=_parse_fault_provenance(raw.get("fault_provenance")),
        transformation_note=_parse_string(
            raw.get("transformation_note"),
            "transformation_note",
            allow_empty=True,
        ),
        circuit_generation_path=_parse_string(
            raw.get("circuit_generation_path"), "circuit_generation_path"
        ),
        circuit_converter=_parse_string(
            raw.get("circuit_converter"), "circuit_converter"
        ),
        circuit_converter_version=_parse_string(
            raw.get("circuit_converter_version"), "circuit_converter_version"
        ),
        input_kind=_parse_string(raw.get("input_kind"), "input_kind"),
        circuit_checks=_parse_string(raw.get("circuit_checks"), "circuit_checks"),
        dem_buildable=_parse_bool(raw.get("dem_buildable"), "dem_buildable"),
        dem_options=_parse_string(raw.get("dem_options"), "dem_options"),
        channel_spec=channel_spec,
        allowed_rates=allowed_rates,
        calibration_metadata=_parse_string_keyed_mapping(
            raw.get("calibration_metadata"), "calibration_metadata"
        ),
        declared_alignment=_parse_string_keyed_mapping(
            raw.get("declared_alignment"), "declared_alignment"
        ),
        relation_intent=_parse_relation_intent(raw.get("relation_intent")),
    )


__all__ = [
    "CONTEXT_SCHEMA_VERSION",
    "ContextSchema",
    "KNOWN_CONTEXT_KEYS",
    "parse_context",
]
