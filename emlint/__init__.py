"""emlint: a static linter for Stim detector error models (DEMs).

``emlint.check`` parses a DEM, runs a battery of property checks and returns a
``Report``. The package is layered; each layer imports only the layers below
it:

- ``model``: the ``ErrorModel`` representation of a DEM.
- ``frontends``: converting a ``stim.DetectorErrorModel`` into an
  ``ErrorModel``.
- ``context``: the typed context schema (provenance and calibration claims).
- ``checks``: the DEM property checks and their registry.
- ``profiles``: named check selections and applicability rules.
- ``report``: ``PropertyResult``, ``Report`` and the text, JSON and SARIF
  formatters.
- ``relate``: comparing a DEM with the reference DEM of a circuit.
- ``equiv``: comparing two DEMs on the four-level ladder (``emlint/equiv/``).
- ``witness``: verifying a claimed logical-fault witness.
- ``testing``: assertion helpers for test suites.
- ``cli``: the ``emlint`` command.

The subpackages ``circuits`` (circuit-level checks), ``codes`` (code-level
checks) and ``agent`` (an MCP server) build on the DEM layer.
"""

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
    CHECK_ALIASES,
    CHECK_SUBSET_RUNNERS,
    CheckAlias,
    CHECK_SPECS,
    DEFAULT_CHECKS,
    CheckSpec,
    canonical_check_name,
)
from emlint.checks.registry import (
    _CHECK_SUBSET_COMBINERS,
    _OPT_IN_SUBSETS,
)
from emlint.context import (
    CONTEXT_SCHEMA_VERSION,
    ContextSchema,
    KNOWN_CONTEXT_KEYS,
    parse_context,
)
from emlint.model import (
    ErrorMechanism,
    ErrorModel,
    RepeatBlock,
)
from emlint.report import CheckFn, PropertyResult, Report, format_json, format_text
from emlint.equiv.ladder import equiv
from emlint.relate import RELATION_PREDICATES, RelationPredicateFn, relate
from emlint.profiles import ContextValue, Profile
from emlint.witness import WitnessResult, verify_witness


def _is_optimized_builtin(name: str, fn: CheckFn) -> bool:
    """Return whether *fn* is an unwrapped read-only built-in eligible for shared-view routing."""
    return name in ALL_CHECKS and fn is ALL_CHECKS[name]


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
            self._flat = tuple(self._model._iter_flattened_unchecked())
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
    channel_spec: Mapping | None
    allowed_rates: tuple[float, ...] | list[float] | None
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
            "channel_spec",
            "allowed_rates",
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
        object.__setattr__(
            self,
            "channel_spec",
            (
                MappingProxyType(dict(model.channel_spec))
                if isinstance(model.channel_spec, Mapping)
                else model.channel_spec
            ),
        )
        object.__setattr__(
            self,
            "allowed_rates",
            (
                tuple(model.allowed_rates)
                if isinstance(model.allowed_rates, (list, tuple))
                else model.allowed_rates
            ),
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
        """Yield absolute mechanisms, reusing the shared expansion when built.

        Once another check has materialized the dispatcher's flat tuple,
        re-walking (and re-validating) the source tree would repeat the most
        expensive step of the run for an identical sequence.
        Before that, stream from the source so a streaming-only battery never
        materializes the expansion.
        """
        cache = self._cache
        if cache is not None and cache._flat is not None:
            return iter(cache._flat)
        if self._validated:
            return self._source._iter_flattened_unchecked()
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
        channel_spec=(
            dict(model.channel_spec)
            if isinstance(model.channel_spec, Mapping)
            else model.channel_spec
        ),
        allowed_rates=(
            list(model.allowed_rates)
            if isinstance(model.allowed_rates, (list, tuple))
            else model.allowed_rates
        ),
    )


__all__ = [
    "ALL_CHECKS",
    "CONTEXT_SCHEMA_VERSION",
    "DEFAULT_CHECKS",
    "KNOWN_CONTEXT_KEYS",
    "RELATION_PREDICATES",
    "CheckFn",
    "ContextSchema",
    "ContextValue",
    "ErrorModel",
    "RelationPredicateFn",
    "Report",
    "WitnessResult",
    "check",
    "format_json",
    "format_text",
    "parse_context",
    "equiv",
    "relate",
    "verify_witness",
]


def _resolve_aliases(
    checks: dict[str, CheckFn],
    disabled_checks: list[str] | None,
    round_axis: int | None = None,
) -> tuple[dict[str, CheckFn], dict[str, tuple[CheckFn, str]]]:
    """Replace deprecated alias names by their canonical check.

    An alias key in *checks* (``hook_errors``) whose value is a built-in (the
    old function, the alias runner or the canonical check) selects the
    canonical check restricted to the alias's class; the canonical name
    selects its default classes, in union with the classes its aliases
    select. A name in *disabled_checks* is excluded from the battery: a
    canonical name removes the whole check (however it was selected), an
    alias removes its class from a canonical check that would otherwise run.
    A custom function registered under a canonical name is never replaced by
    an alias runner; the alias is then ignored, with a note. Returns the
    resolved battery and, per canonical name that an alias touched, the
    function to run and the deprecation note to show.
    """
    resolved: dict[str, CheckFn] = {}
    subsets: dict[str, set[str]] = {}
    notes: dict[str, list[str]] = {}
    # The old function of a time-span alias had the default round_axis=-1;
    # the merged check needs a declared axis, and the note says so.
    legacy_round_axis: set[str] = set()

    def default_subsets(canonical: str) -> set[str]:
        # The classes the canonical check runs on its own: an opt-in class
        # (load, under a declared max_load) is never implied by selecting or
        # ignoring a sibling alias.
        return set(CHECK_SUBSET_RUNNERS[canonical]) - _OPT_IN_SUBSETS.get(
            canonical, frozenset()
        )

    def note(canonical: str, text: str) -> None:
        listed = notes.setdefault(canonical, [])
        if text not in listed:
            listed.append(text)

    aliased: list[tuple[str, CheckAlias, CheckFn]] = []
    for name, fn in checks.items():
        alias = CHECK_ALIASES.get(name)
        if alias is not None and fn in (
            alias.legacy_fn,
            alias.runner,
            ALL_CHECKS[alias.canonical],
        ):
            aliased.append((name, alias, fn))
            continue
        resolved[name] = fn
        if name in CHECK_SUBSET_RUNNERS and fn is ALL_CHECKS[name]:
            subsets.setdefault(name, set()).update(default_subsets(name))
    for name, alias, fn in aliased:
        canonical = alias.canonical
        if canonical in resolved and resolved[canonical] is not ALL_CHECKS[canonical]:
            # A caller's own function under the canonical name wins.
            note(
                canonical,
                f"deprecated alias {name!r} ignored: a custom function is "
                f"registered under {canonical!r}",
            )
            continue
        note(canonical, f"deprecated alias {name!r} selected")
        resolved.setdefault(canonical, ALL_CHECKS[canonical])
        subsets.setdefault(canonical, set()).add(alias.subset)
        if fn is alias.legacy_fn and CHECK_SPECS[canonical].accepts_round_axis:
            legacy_round_axis.add(canonical)
    for name in dict.fromkeys(disabled_checks or ()):
        alias = CHECK_ALIASES.get(name)
        if alias is None:
            resolved.pop(name, None)
            continue
        canonical = alias.canonical
        if canonical not in resolved:
            continue
        if resolved[canonical] is not ALL_CHECKS[canonical]:
            continue
        current = subsets.setdefault(canonical, default_subsets(canonical))
        current.discard(alias.subset)
        note(canonical, f"deprecated alias {name!r} ignored")
        if not current:
            del resolved[canonical]
    runs: dict[str, tuple[CheckFn, str]] = {}
    for canonical, alias_notes in notes.items():
        if canonical not in resolved:
            continue
        if resolved[canonical] is not ALL_CHECKS[canonical]:
            runs[canonical] = (
                resolved[canonical],
                f" Deprecation: {', '.join(alias_notes)}. Use {canonical!r}; "
                "the old name will be removed.",
            )
            continue
        current = subsets[canonical]
        combiner = _CHECK_SUBSET_COMBINERS.get(canonical)
        if current == default_subsets(canonical):
            fn = ALL_CHECKS[canonical]
            scope = (
                "its default classes" if canonical in _OPT_IN_SUBSETS else "all classes"
            )
        elif len(current) == 1:
            (subset,) = current
            fn = CHECK_SUBSET_RUNNERS[canonical][subset]
            scope = f"the {subset} class only"
        else:
            # Several (but not all) findings of a check with more than two.
            assert combiner is not None
            fn = combiner(frozenset(current))
            scope = "the " + ", ".join(sorted(current)) + " classes"
        if canonical in legacy_round_axis and round_axis is None:
            scope += (
                " (the old function's default round_axis=-1 is not applied: "
                "declare round_axis)"
            )
        runs[canonical] = (
            fn,
            f" Deprecation: {', '.join(alias_notes)}; selects {canonical} on "
            f"{scope}. Use {canonical!r}; the old name will be removed.",
        )
    return resolved, runs


def _profile_battery(profile_obj: Profile) -> dict[str, CheckFn]:
    """The checks a profile enables, in registry order, aliases last.

    Names outside the production registry (experimental checks) are recorded
    by the profile for documentation only and do not run.
    """
    enabled = profile_obj.enabled_checks
    battery = {name: ALL_CHECKS[name] for name in ALL_CHECKS if name in enabled}
    for name in enabled:
        if name in CHECK_ALIASES:
            battery[name] = ALL_CHECKS[CHECK_ALIASES[name].canonical]
    return battery


# An empty battery would produce a vacuous all-passed report: invalid input.
_NO_CHECKS_SELECTED = (
    "no checks selected: the check selection is empty (after disabled_checks); "
    "pass checks=None for the default battery or name at least one check"
)


def _resolve_profile_checks(
    checks: dict[str, CheckFn] | None, profile: str | None
) -> tuple[dict[str, CheckFn], Profile | None]:
    """Return the battery to run and the resolved profile (validating both)."""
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
        enabled = {canonical_check_name(n) for n in profile_obj.enabled_checks}
        if checks is ALL_CHECKS or checks is DEFAULT_CHECKS:
            # A deprecated alias in a (custom) profile selects its class of
            # the canonical check; it is never dropped silently.
            checks = _profile_battery(profile_obj)
        elif not {canonical_check_name(n) for n in checks} <= enabled:
            outside = {canonical_check_name(n) for n in checks} - enabled
            raise ValueError(
                f"checks {sorted(outside)} "
                f"are outside profile {profile!r}; drop the profile or the "
                "explicit check selection."
            )
    if not checks:
        raise ValueError(_NO_CHECKS_SELECTED)
    return checks, profile_obj


def _parse_run_context(
    context: Mapping[str, object] | ContextSchema | None,
) -> tuple[ContextSchema, dict[str, object]]:
    """Validate *context* and return (typed schema, raw run-context dict)."""
    parsed_context = parse_context(context, strict=True)
    run_context: dict[str, object] = (
        dict(context) if isinstance(context, Mapping) else parsed_context.to_dict()
    )
    return parsed_context, run_context


def check(
    source: stim.DetectorErrorModel | str | Path,
    checks: dict[str, CheckFn] | None = None,
    *,
    context: Mapping[str, object] | ContextSchema | None = None,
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
        could be ambiguous. The empty string is the empty DEM text (a vacuous
        report), never the current directory.
    checks:
        Dict of ``{name: check_fn}`` to run; must not be empty. Defaults to
        ``DEFAULT_CHECKS``;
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
        Also raised when the check selection is empty: ``checks={}``, or a
        selection that *disabled_checks* empties (``"no checks selected"``).
    TypeError
        If *source* is not a ``stim.DetectorErrorModel``, ``pathlib.Path``, or
        ``str``.

    Examples
    --------
    ::

        report = emlint.check(stim.Circuit.generated(...).detector_error_model())
        print(report.all_passed())
    """
    checks, profile_obj = _resolve_profile_checks(checks, profile)
    parsed_context, run_context = _parse_run_context(context)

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
            # Path("") is the current directory: the empty string is the
            # empty DEM text, as for stim.DetectorErrorModel("").
            is_path = source != "" and path.exists()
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

    model = frontends.from_stim_dem(dem)
    parsed_context.apply_to_model(model)
    return _check_model(
        model,
        checks,
        profile=profile,
        profile_obj=profile_obj,
        parsed_context=parsed_context,
        run_context=run_context,
        disabled_checks=disabled_checks,
        allow_severity_downgrade=allow_severity_downgrade,
    )


def _check_model(
    model: ErrorModel,
    checks: dict[str, CheckFn],
    *,
    profile: str | None,
    profile_obj: Profile | None,
    parsed_context: ContextSchema,
    run_context: dict[str, object],
    disabled_checks: list[str] | None,
    allow_severity_downgrade: bool,
) -> Report:
    """Run the dispatcher on an already-built model (shared by check() and
    ``emlint.testing``, so both paths apply identical gates, cascades, and
    disclosures)."""
    round_axis = parsed_context.round_axis
    expected_distance = parsed_context.expected_distance
    expected_redundancy = parsed_context.expected_redundancy
    max_load = parsed_context.max_load
    single_decoding_graph = parsed_context.single_decoding_graph
    if "aggregate_noise_load" in (disabled_checks or ()):
        max_load = None
    checks, alias_runs = _resolve_aliases(checks, disabled_checks, round_axis)
    if not checks:
        raise ValueError(_NO_CHECKS_SELECTED)

    has_repeats = any(isinstance(item, RepeatBlock) for item in model.error_mechanisms)
    model._validate_tree()
    use_flattened_path = not has_repeats

    needs_cross_scope_cache = has_repeats or any(
        _is_optimized_builtin(name, fn) and CHECK_SPECS[name].shares_flatten_cache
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
    profile_overrides = (
        {canonical_check_name(k): v for k, v in profile_obj.severity_overrides}
        if profile_obj
        else {}
    )
    from emlint.profiles import (
        applicability_skip,
        apply_severity_override,
        validate_severity_override,
    )

    substrate_providers = frozenset(
        name for name, spec in CHECK_SPECS.items() if spec.substrate
    )

    # Applicability reads the parsed context, never the raw mapping: a value
    # the schema accepts (``complete_syndrome="true"``) must count as declared,
    # and a key set to None counts as undeclared, exactly as for ContextSchema.
    applicability_context = parsed_context.to_dict()

    def _run_one(name: str, fn: CheckFn) -> PropertyResult:
        skip = applicability_skip(name, applicability_context, profile_obj)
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
            return PropertyResult(
                name=name,
                passed=False,
                severity="error" if skip_status == "inconclusive" else "warning",
                message=f"{skip_status}: {skip_reason}",
                status=skip_status,
            )
        spec: CheckSpec | None = CHECK_SPECS.get(name)
        is_exact_builtin = _is_optimized_builtin(name, fn)
        if name in alias_runs:
            # A deprecated alias restricts the built-in to one subset; it
            # keeps the built-in's shared view and round_axis routing.
            fn = alias_runs[name][0]
        if is_exact_builtin:
            assert spec is not None
            view = flat_model if use_flattened_path else proxy
            assert view is not None
            if round_axis is not None and spec.accepts_round_axis:
                res = fn(view, round_axis=round_axis)
            elif expected_distance is not None and spec.accepts_expected_distance:
                res = fn(view, expected_distance)
            elif expected_redundancy is not None and spec.accepts_expected_redundancy:
                res = fn(view, expected_redundancy=expected_redundancy)
            elif max_load is not None and spec.accepts_max_load:
                res = fn(view, max_load=max_load)
            elif single_decoding_graph is True and spec.accepts_single_decoding_graph:
                # Only ``true`` is forwarded: a declared ``false`` behaves as
                # undeclared, so it never silences connectivity.
                res = fn(view, single_decoding_graph=True)
            else:
                res = fn(view)
        elif use_flattened_path:
            assert flat_model is not None
            res = fn(_defensive_model(model, list(flat_model.error_mechanisms)))
        else:
            assert cache is not None
            res = fn(_defensive_model(model, list(cache.get())))
        if spec is not None and spec.finalize is not None:
            # Declared per-check context hook: e.g. the dem_assembly
            # gate selects the duplicates claim matching what the caller knows
            # about the DEM's origin.
            spec.finalize(res, parsed_context)
        # Apply profile-declared severity overrides after the check ran.
        # Downgrades are rejected here unless explicitly opted into via
        # allow_severity_downgrade — the same gate the CLI enforces for config
        # overrides. Profile authors who want a downgrade must declare it and
        # callers must pass allow_severity_downgrade=True.
        target = profile_overrides.get(name)
        if target is not None:
            validate_severity_override(
                name, target, allow_downgrade=allow_severity_downgrade
            )
            original = apply_severity_override(res, target)
            if original is not None:
                applied_overrides[name] = original
        return res

    # Run the four deterministic substrate providers first so any error-severity
    # substrate failure can cascade `inconclusive` to downstream checks while
    # preserving the registry ordering in report.results.
    results_by_name: dict[str, PropertyResult] = {}
    for name, fn in checks.items():
        if name in substrate_providers:
            results_by_name[name] = _run_one(name, fn)

    failed_substrates = [
        name
        for name in checks
        if name in substrate_providers
        and results_by_name[name].status == "verdict"
        and not results_by_name[name].passed
        and results_by_name[name].severity == "error"
    ]

    for name, fn in checks.items():
        if name in substrate_providers:
            continue
        if failed_substrates:
            results_by_name[name] = PropertyResult(
                name=name,
                passed=False,
                severity="warning",
                status="inconclusive",
                message=(
                    "inconclusive: substrate check(s) failed at error severity ("
                    + ", ".join(failed_substrates)
                    + "); downstream verdict suppressed on known-broken input."
                ),
                counter_example="failed substrate check(s): "
                + ", ".join(failed_substrates),
                counter_example_data={"failed_substrates": list(failed_substrates)},
            )
        else:
            results_by_name[name] = _run_one(name, fn)

    for name, (_fn, note) in alias_runs.items():
        results_by_name[name].message += note
    results.extend(results_by_name[name] for name in checks)
    return Report(
        results=results,
        num_detectors=len(model.detectors),
        num_observables=len(model.observables),
        num_error_mechanisms=len(model.error_mechanisms),
        disabled_checks=list(disabled_checks or []),
        applied_overrides=applied_overrides,
        unknown_instructions=list(model.unknown_instructions),
        profile=profile,
        context=dict(run_context),
    )
