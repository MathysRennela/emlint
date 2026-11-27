"""Typed, versioned provenance and calibration-metadata context schema.

Provides the single validated contract for ``--context`` / ``[tool.emlint.context]``
and ``ErrorModel`` provenance/calibration metadata shared across single-DEM
checks and ``emlint[circuits]``.

Invalid keys or types fail loudly with ``ValueError`` (exit code ``3`` in the
CLI) rather than being silently ignored.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from emlint.model import ErrorModel, normalize_allowed_rates, validate_channel_spec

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
        # Noise-channel, rate-snapshot, and calibration / leakage metadata
        "channel_spec",
        "allowed_rates",
        "calibration_metadata",
        # Declared relational / equivalence label alignment metadata
        "declared_alignment",
    }
)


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


def _parse_detector_ids(value: object) -> frozenset[int] | None:
    """Parse exact detector IDs from a list, set, or comma-separated string."""
    if value is None:
        return None
    if isinstance(value, str):
        raw_ids: list[object] = [] if not value.strip() else list(value.split(","))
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
    ``circuit_converter_version = 1.0`` keeps working, #121); containers and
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
    dem_assembly: bool | str | None = None
    round_axis: int | None = None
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
    # Noise-channel, rate-snapshot, and calibration / leakage metadata
    channel_spec: Mapping[str, Any] | None = None
    allowed_rates: tuple[float, ...] | None = None
    calibration_metadata: Mapping[str, Any] | None = None
    # Declared relational / equivalence label alignment
    declared_alignment: Mapping[str, Any] | None = None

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
            "expected_observables",
            "fault_provenance",
            "transformation_note",
            "circuit_generation_path",
            "circuit_converter",
            "circuit_converter_version",
            "input_kind",
            "circuit_checks",
            "dem_buildable",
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

    dem_assembly = raw.get("dem_assembly")
    if dem_assembly is not None and not isinstance(dem_assembly, (bool, str)):
        raise ValueError("dem_assembly must be a string or boolean")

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
        expected_observables=_parse_nonnegative_count(
            raw.get("expected_observables"), "expected_observables"
        ),
        expected_detector_ids=_parse_detector_ids(raw.get("expected_detector_ids")),
        fault_provenance=_parse_string(raw.get("fault_provenance"), "fault_provenance"),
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
        channel_spec=channel_spec,
        allowed_rates=allowed_rates,
        calibration_metadata=_parse_string_keyed_mapping(
            raw.get("calibration_metadata"), "calibration_metadata"
        ),
        declared_alignment=_parse_string_keyed_mapping(
            raw.get("declared_alignment"), "declared_alignment"
        ),
    )


__all__ = [
    "CONTEXT_SCHEMA_VERSION",
    "ContextSchema",
    "KNOWN_CONTEXT_KEYS",
    "parse_context",
]
