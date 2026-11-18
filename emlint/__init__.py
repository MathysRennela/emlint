from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import cast

import stim

from emlint import frontends
from emlint.checks import (
    ALL_CHECKS,
    DEFAULT_CHECKS,
    check_boundary_symmetry,
    check_connectivity,
    check_correctability,
    check_detectability,
    check_duplicates,
    check_null_mechanism,
    check_observable_coverage,
    check_probability_bounds,
    check_sensitivity,
)
from emlint.model import ErrorMechanism, ErrorModel, RepeatBlock
from emlint.report import CheckFn, PropertyResult, Report, format_json, format_text
from emlint.profiles import ContextValue

_SCOPE_LOCAL_CHECKS = {
    check_detectability,
    check_probability_bounds,
    check_observable_coverage,
    check_sensitivity,
    check_null_mechanism,
}

_CROSS_SCOPE_CHECKS = {
    check_duplicates,
    check_correctability,
}


def _is_optimized_builtin(name: str, fn: CheckFn) -> bool:
    """Return whether *fn* is an unwrapped built-in eligible for fast routing."""
    return (
        name in ALL_CHECKS
        and fn is ALL_CHECKS[name]
        and fn in (_SCOPE_LOCAL_CHECKS | _CROSS_SCOPE_CHECKS)
    )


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
    """Parse exact detector IDs from a context list or comma-separated value."""
    if value is None:
        return None
    if isinstance(value, str):
        raw_ids = [] if not value.strip() else value.split(",")
    elif isinstance(value, (list, tuple)):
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


class _FlattenCache:
    """Own one lazy immutable flattened result for a dispatcher invocation."""

    def __init__(
        self,
        model: ErrorModel,
        flat: tuple[ErrorMechanism, ...] | None = None,
    ) -> None:
        """Bind the cache to the source model without flattening it yet."""
        self._model = model
        self._flat = flat

    def get(self) -> tuple[ErrorMechanism, ...]:
        """Compute the flat tuple once and return the shared immutable result."""
        if self._flat is None:
            self._flat = tuple(self._model._flatten_unchecked())
        return self._flat


class _ReadOnlyModelView:
    """Immutable check view with optional shared flattened storage.

    Built-ins share this view because repeat expansion is expensive and the
    production checks are read-only. Custom checks continue to receive
    defensive copies because arbitrary user code cannot be trusted with shared
    dispatcher state.
    """

    detectors: frozenset[int]
    observables: frozenset[int]
    error_mechanisms: tuple[ErrorMechanism | RepeatBlock, ...]
    detector_coords: Mapping[int, tuple[float, ...]]
    unknown_instructions: tuple[str, ...]
    expected_observables: int | None
    expected_detector_ids: frozenset[int] | None
    fault_provenance: str | None
    transformation_note: str | None
    circuit_generation_path: str | None
    circuit_converter: str | None
    circuit_converter_version: str | None
    _source: ErrorModel
    _cache: _FlattenCache | None
    _validated: bool
    _repeat_templates: tuple | None
    _cross_scope_reduction: object | None

    _READ_ONLY_FIELDS = frozenset(
        {
            "detectors",
            "observables",
            "error_mechanisms",
            "detector_coords",
            "unknown_instructions",
            "expected_observables",
            "expected_detector_ids",
            "fault_provenance",
            "transformation_note",
            "circuit_generation_path",
            "circuit_converter",
            "circuit_converter_version",
        }
    )

    def __init__(
        self,
        model: ErrorModel,
        mechanisms: tuple[ErrorMechanism | RepeatBlock, ...],
        cache: _FlattenCache | None = None,
        validated: bool = False,
    ) -> None:
        object.__setattr__(self, "detectors", frozenset(model.detectors))
        object.__setattr__(self, "observables", frozenset(model.observables))
        object.__setattr__(self, "error_mechanisms", mechanisms)
        object.__setattr__(
            self, "detector_coords", MappingProxyType(dict(model.detector_coords))
        )
        object.__setattr__(
            self, "unknown_instructions", tuple(model.unknown_instructions)
        )
        object.__setattr__(self, "expected_observables", model.expected_observables)
        object.__setattr__(self, "expected_detector_ids", model.expected_detector_ids)
        object.__setattr__(self, "fault_provenance", model.fault_provenance)
        object.__setattr__(self, "transformation_note", model.transformation_note)
        object.__setattr__(
            self, "circuit_generation_path", model.circuit_generation_path
        )
        object.__setattr__(self, "circuit_converter", model.circuit_converter)
        object.__setattr__(
            self, "circuit_converter_version", model.circuit_converter_version
        )
        object.__setattr__(self, "_source", model)
        object.__setattr__(self, "_cache", cache)
        object.__setattr__(self, "_validated", validated)
        object.__setattr__(self, "_repeat_templates", None)
        object.__setattr__(self, "_cross_scope_reduction", None)

    def __setattr__(self, name: str, value: object) -> None:
        if name in self._READ_ONLY_FIELDS and hasattr(self, name):
            raise AttributeError(f"{name} is read-only")
        object.__setattr__(self, name, value)

    def _validate_tree(self) -> None:
        """Validate the source tree unless dispatch already validated it."""
        if not self._validated:
            self._source._validate_tree()
            object.__setattr__(self, "_validated", True)

    def iter_flattened(self):
        """Lazily yield absolute mechanisms from the source model."""
        return self._source.iter_flattened()

    def flattened(self) -> tuple[ErrorMechanism, ...]:
        """Return cached expanded mechanisms or the already-flat mechanisms."""
        if self._cache is not None:
            return self._cache.get()
        return cast(tuple[ErrorMechanism, ...], self.error_mechanisms)


def _defensive_model(
    model: ErrorModel, mechanisms: list[ErrorMechanism | RepeatBlock]
) -> ErrorModel:
    return dataclasses.replace(
        model,
        detectors=set(model.detectors),
        observables=set(model.observables),
        error_mechanisms=list(mechanisms),
        detector_coords=dict(model.detector_coords),
        unknown_instructions=list(model.unknown_instructions),
    )


__all__ = [
    "ALL_CHECKS",
    "DEFAULT_CHECKS",
    "CheckFn",
    "ErrorModel",
    "Report",
    "check",
    "format_json",
    "format_text",
]


def check(
    source: stim.DetectorErrorModel | str | Path,
    checks: dict[str, CheckFn] | None = None,
    *,
    context: dict[str, ContextValue] | None = None,
    profile: str | None = None,
    disabled_checks: list[str] | None = None,
    allow_severity_downgrade: bool = False,
) -> Report:
    """Run checks against *source* and return a Report.

    Parameters
    ----------
    source:
        A ``stim.DetectorErrorModel``, a ``pathlib.Path`` or string path to a
        ``.dem`` file, or a raw DEM string. Existing string paths are retained
        for backward compatibility; use an explicit ``Path`` when the input
        could be ambiguous.
    checks:
        Dict of ``{name: check_fn}`` to run. Defaults to ``DEFAULT_CHECKS``;
        decoder-family-specific checks such as ``mechanism_arity`` remain
        available through ``ALL_CHECKS``, an explicit selection, or a profile.
    context:
        Applicability metadata (e.g. ``circuit_role``, ``complete_syndrome``).
        A check whose required context is missing or whose declared circuit
        role is unsupported returns an explicit skipped result instead of a
        verdict; omissions are never silent. ``expected_observables`` accepts an
        exact integer (or its decimal CLI string). ``expected_detector_ids``
        declares the exact detector set for sparse labels.
    profile:
        Name of a profile from :data:`emlint.profiles.PROFILES`. When given
        without *checks*, restricts the battery to the profile's enabled
        checks and applies its context requirements.
    disabled_checks:
        Names of production checks excluded from the battery by user
        configuration. Surfaced on the report so omissions are never silent;
        they do not affect exit codes.
    allow_severity_downgrade:
        Opt-in permitting severity overrides (from profiles or explicit
        selection) that downgrade deterministic checks to warning. Off by
        default; a downgrade changes exit codes 1 -> 2.

    Raises
    ------
    FileNotFoundError
        If *source* is a ``Path`` or string path that does not exist on the
        filesystem.
    OSError
        If a *Path* or string path cannot be read, including directory input.
    ValueError
        If the DEM text (from a file or a raw string) cannot be parsed by
        ``stim``.
    TypeError
        If *source* is not a ``stim.DetectorErrorModel``, ``pathlib.Path``, or
        ``str``.

    Examples
    --------
    ::

        report = emlint.check(stim.Circuit.generated(...).detector_error_model())
        print(report.all_passed())
    """
    if checks is None:
        checks = DEFAULT_CHECKS

    profile_obj = None
    if profile is not None:
        from emlint.profiles import PROFILES

        if profile not in PROFILES:
            raise ValueError(
                f"Unknown profile {profile!r}. Available: {', '.join(PROFILES)}."
            )
        profile_obj = PROFILES[profile]
        if checks is ALL_CHECKS or checks is DEFAULT_CHECKS:
            checks = {
                name: ALL_CHECKS[name]
                for name in profile_obj.enabled_checks
                if name in ALL_CHECKS
            }
        elif not set(checks) <= set(profile_obj.enabled_checks):
            raise ValueError(
                f"checks {sorted(set(checks) - set(profile_obj.enabled_checks))} "
                f"are outside profile {profile!r}; drop the profile or the "
                "explicit check selection."
            )
    run_context = dict(context or {})

    if isinstance(source, stim.DetectorErrorModel):
        dem = source
    elif isinstance(source, Path):
        text = source.read_text()  # FileNotFoundError / PermissionError propagate
        try:
            dem = stim.DetectorErrorModel(text)
        except Exception as exc:
            raise ValueError(f"Failed to parse DEM: {exc}") from exc
    elif isinstance(source, str):
        # Preserve the established string-path API while allowing raw DEM text.
        # Explicit Path objects remain preferable when a string could be either
        # a valid DEM or an existing filename.
        path = Path(source)
        try:
            is_path = path.exists()
        except OSError:
            is_path = False
        if is_path:
            text = path.read_text()  # OSError propagates to the caller
        else:
            text = source
        try:
            dem = stim.DetectorErrorModel(text)
        except Exception as exc:
            raise ValueError(f"Failed to parse DEM: {exc}") from exc
    else:
        raise TypeError(
            f"Unsupported source type {type(source).__name__}. "
            "Pass a stim.DetectorErrorModel, a path to a .dem file, "
            "or a raw DEM string."
        )

    expected_count = _parse_nonnegative_count(
        run_context.get("expected_observables"), "expected_observables"
    )
    expected_detector_ids = _parse_detector_ids(
        run_context.get("expected_detector_ids")
    )
    fault_provenance = run_context.get("fault_provenance")
    if fault_provenance is not None and not isinstance(fault_provenance, str):
        fault_provenance = str(fault_provenance)
    transformation_note = run_context.get("transformation_note")
    if transformation_note is not None and not isinstance(transformation_note, str):
        transformation_note = str(transformation_note)
    circuit_generation_path = run_context.get("circuit_generation_path")
    if circuit_generation_path is not None and not isinstance(
        circuit_generation_path, str
    ):
        circuit_generation_path = str(circuit_generation_path)
    circuit_converter = run_context.get("circuit_converter")
    if circuit_converter is not None and not isinstance(circuit_converter, str):
        circuit_converter = str(circuit_converter)
    circuit_converter_version = run_context.get("circuit_converter_version")
    if circuit_converter_version is not None and not isinstance(
        circuit_converter_version, str
    ):
        circuit_converter_version = str(circuit_converter_version)
    dem_assembly = run_context.get("dem_assembly")
    if dem_assembly is not None and not isinstance(dem_assembly, (bool, str)):
        raise ValueError("dem_assembly must be a string or boolean")

    model = frontends.from_stim_dem(dem)
    model.expected_observables = expected_count
    model.expected_detector_ids = expected_detector_ids
    model.fault_provenance = fault_provenance
    model.transformation_note = transformation_note
    model.circuit_generation_path = circuit_generation_path
    model.circuit_converter = circuit_converter
    model.circuit_converter_version = circuit_converter_version
    has_repeats = any(isinstance(item, RepeatBlock) for item in model.error_mechanisms)
    model._validate_tree()
    use_flattened_path = not has_repeats

    needs_cross_scope_cache = has_repeats or any(
        _is_optimized_builtin(name, fn) and fn in _CROSS_SCOPE_CHECKS
        for name, fn in checks.items()
    )
    cache = _FlattenCache(model) if needs_cross_scope_cache else None
    proxy = None
    flat_model = None
    if use_flattened_path:
        mechanisms = (
            cache.get()
            if cache is not None
            else cast(tuple[ErrorMechanism, ...], tuple(model.error_mechanisms))
        )
        flat_model = _ReadOnlyModelView(model, mechanisms, cache, validated=True)
    elif cache is not None:
        proxy = _ReadOnlyModelView(
            model, tuple(model.error_mechanisms), cache, validated=True
        )
    results = []
    if model.unknown_instructions:
        # Partial parse must never look like a clean pass: surface an explicit
        # inconclusive result naming the unrepresentable instructions.
        results.append(
            PropertyResult(
                name="partial_parse",
                passed=False,
                severity="warning",
                message=(
                    "inconclusive: DEM contains instructions emlint cannot "
                    "represent; checks ran on a partial view: "
                    + ", ".join(model.unknown_instructions)
                ),
                counter_example="unknown instruction types: "
                + ", ".join(model.unknown_instructions),
                counter_example_data={
                    "unknown_instructions": list(model.unknown_instructions)
                },
                status="inconclusive",
            )
        )
    applied_overrides: dict[str, str] = {}
    profile_overrides = dict(profile_obj.severity_overrides) if profile_obj else {}
    from emlint.profiles import applicability_skip

    for name, fn in checks.items():
        skip = applicability_skip(name, run_context, profile_obj)
        if skip is not None:
            # A declared unsupported circuit role reports a plain exit-neutral
            # skip (the user affirmatively declared the DEM's domain). Missing
            # required context on an error-severity check surfaces as
            # *inconclusive* (exit 2), never a silent skip: a profile run
            # without its required context must not let a DEM bug hide behind
            # exit 0. applicability_skip() assigns the status; the result
            # carries the matching severity so Report.has_errors /
            # has_warning_verdicts / has_inconclusive can apply the 0/1/2
            # contract (inconclusive drives exit 2 even under --severity
            # error).
            skip_reason, skip_status = skip
            results.append(
                PropertyResult(
                    name=name,
                    passed=False,
                    severity="error" if skip_status == "inconclusive" else "warning",
                    message=f"{skip_status}: {skip_reason}",
                    status=skip_status,
                )
            )
            continue
        is_exact_builtin = _is_optimized_builtin(name, fn)
        if is_exact_builtin:
            if use_flattened_path:
                assert flat_model is not None
                results.append(fn(flat_model))
            else:
                assert proxy is not None
                results.append(fn(proxy))
        elif use_flattened_path:
            assert flat_model is not None
            results.append(
                fn(_defensive_model(model, list(flat_model.error_mechanisms)))
            )
        else:
            assert cache is not None
            results.append(fn(_defensive_model(model, list(cache.get()))))
        if name == "duplicates":
            # The dem_assembly context gate selects the duplicates claim that
            # matches what the caller knows about the DEM's origin
            from emlint.checks import apply_duplicates_dem_assembly

            apply_duplicates_dem_assembly(results[-1], dem_assembly)
        # Apply profile-declared severity overrides after the check ran.
        # Downgrades are rejected here unless explicitly opted into via
        # allow_severity_downgrade — the same gate the CLI enforces for config
        # overrides. Profile authors who want a downgrade must declare it and
        # callers must pass allow_severity_downgrade=True.
        target = profile_overrides.get(name)
        if target is not None:
            from emlint.profiles import validate_severity_override

            validate_severity_override(
                name, target, allow_downgrade=allow_severity_downgrade
            )
            result = results[-1]
            if result.status == "verdict":
                applied_overrides[name] = result.severity
                if target == "error":
                    result.severity = "error"
                else:
                    result.severity = "warning"
    return Report(
        results=results,
        num_detectors=len(model.detectors),
        num_observables=len(model.observables),
        num_error_mechanisms=len(model.error_mechanisms),
        disabled_checks=list(disabled_checks or []),
        applied_overrides=applied_overrides,
        unknown_instructions=list(model.unknown_instructions),
        profile=profile,
    )
