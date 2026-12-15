"""Profile and applicability contracts.

Profiles select checks and demand context; applicability metadata turns
missing-context situations into explicit ``skipped`` results instead of silent
passes. Profiles never alter the 0/1/2 exit-code contract.
"""

from __future__ import annotations

import warnings
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Literal, TypeAlias

from emlint.checks import CHECK_SPECS
from emlint.report import CheckMetadata, PropertyResult, Severity

ContextValue: TypeAlias = bool | str | int | list[int] | tuple[int, ...]

# Applicability tables derived from the single check-metadata registry
# (emlint.checks.CHECK_SPECS); never edit them here.
#
# Deterministic DEM checks that surface missing required context as
# inconclusive (exit 2) rather than a silent skip. Severity-override
# upgrades check ``spec.deterministic`` across all three layers via
# ``_lookup_check_spec``.
_DETERMINISTIC_CHECKS = frozenset(
    name for name, spec in CHECK_SPECS.items() if spec.deterministic
)

# Circuit roles under which a check's verdict is meaningless. A run declaring
# such a role gets an explicit skipped result, never a pass/fail.
_UNSUPPORTED_ROLES: dict[str, frozenset[str]] = {
    name: spec.unsupported_roles
    for name, spec in CHECK_SPECS.items()
    if spec.unsupported_roles
}

# Boolean context claims a check presumes (detectability: complete_syndrome).
_CHECK_REQUIRED_CONTEXT: dict[str, tuple[str, ...]] = {
    name: spec.required_claims
    for name, spec in CHECK_SPECS.items()
    if spec.required_claims
}

_VALID_OVERRIDE_SEVERITIES = ("error", "warning", "info")

# Context keys that declare the circuit's role. Only these (or a profile) make
# a check demand its required claims.
_ROLE_KEYS: tuple[str, ...] = ("circuit_role",)


@dataclass(frozen=True)
class Profile:
    """A named lint configuration: enabled checks plus context demands."""

    name: str
    description: str
    # Check names this profile allows. Intended as a subset of the production
    # registry (ALL_CHECKS). Names outside that registry (experimental checks)
    # are recorded for gating and documentation only: emlint.check() and the
    # CLI intersect this list with ALL_CHECKS, so they do not run until they
    # ship in production.
    enabled_checks: tuple[str, ...]
    # Maps a check name (or "*" for every enabled check) to context fields the
    # profile demands before that check may emit a verdict.
    context_requirements: tuple[tuple[str, tuple[str, ...]], ...] = ()
    # Per-check severity overrides applied after checks run; validated for
    # direction by validate_severity_override().
    severity_overrides: tuple[tuple[str, str], ...] = ()
    # Circuit checks (``emlint.circuits.CIRCUIT_CHECKS``) this profile runs
    # under ``emlint check --circuit``. ``None`` keeps the default circuit
    # battery (``DEFAULT_CIRCUIT_CHECKS``); a tuple replaces it. DEM runs
    # ignore this field, so the DEM checks and the circuit checks stay
    # separate batteries.
    enabled_circuit_checks: tuple[str, ...] | None = None

    def required_context_for(self, check_name: str) -> tuple[str, ...]:
        """Return the context fields this profile demands for *check_name*."""
        fields: tuple[str, ...] = ()
        for name, required in self.context_requirements:
            if name == check_name or name == "*":
                fields = tuple(dict.fromkeys(fields + required))
        return fields


PROFILES: dict[str, Profile] = {
    "strict-dem": Profile(
        name="strict-dem",
        description=(
            "Default for ordinary compiled DEMs assumed to be single decoding "
            "graphs; demands syndrome-completeness context for detectability. "
            "Declare single_decoding_graph=true to make a split graph an error."
        ),
        enabled_checks=(
            "connectivity",
            "correctability",
            "detectability",
            "duplicates",
            "high_probability_mechanisms",
            "null_mechanism",
            "observable_coverage",
            "probability_bounds",
            "sensitivity",
        ),
        context_requirements=(
            ("detectability", ("circuit_role", "complete_syndrome")),
        ),
        # No connectivity override: a disconnected graph is an error only when
        # the run declares single_decoding_graph=True. Stim's own correct
        # memory circuits with before-round data noise alone have final-layer
        # detectors no fault flips, so a profile-wide error failed correct
        # circuits.
    ),
    "graphlike": Profile(
        name="graphlike",
        description=(
            "For DEMs decoded by a graphlike matcher; enables the mechanism_arity "
            "arity check (warning, default threshold), observable_independence "
            "and detector_redundancy (warning; dependent observables are "
            "legitimate in degenerate codes)."
        ),
        enabled_checks=(
            "boundary_symmetry",
            "connectivity",
            "correctability",
            "detectability",
            "detector_redundancy",
            "duplicates",
            "high_probability_mechanisms",
            "mechanism_arity",
            "observable_coverage",
            "observable_independence",
            "probability_bounds",
            "sensitivity",
        ),
        context_requirements=(),
    ),
    "surface-code": Profile(
        name="surface-code",
        description=(
            "Circuit-level surface-code DEMs where geometric heuristics are "
            "meaningful; no additional context demands. Enables "
            "mechanism_time_span (formerly hook_errors and temporal_span), "
            "which is skipped unless round_axis is declared."
        ),
        enabled_checks=(
            "connectivity",
            "correctability",
            "detectability",
            "duplicates",
            "high_probability_mechanisms",
            "mechanism_time_span",
            "observable_coverage",
            "probability_bounds",
            "sensitivity",
        ),
    ),
    "subsystem-code": Profile(
        name="subsystem-code",
        description=(
            "Subsystem-code DEMs; gauge-related findings stay warnings and "
            "correctability is model-specific. Connectivity is not meaningful "
            "for multi-component subsystem codes and is disabled (not a "
            "silent pass)."
        ),
        enabled_checks=(
            "correctability",
            "detectability",
            "duplicates",
            "observable_coverage",
            "probability_bounds",
            "sensitivity",
        ),
        context_requirements=(("correctability", ("circuit_role",)),),
    ),
}

# The default circuit battery, as profile entries.
_DEFAULT_CIRCUIT_BATTERY: tuple[str, ...] = (
    "record_lookback",
    "noiseless_detector_determinism",
    "irreducible_hook_excess",
)

# Circuit-level extensions of DEM profiles: ``<base>-circuit`` runs the DEM
# checks of ``<base>`` on the derived DEM and adds opt-in circuit checks under
# ``--circuit``.
PROFILES["surface-code-circuit"] = replace(
    PROFILES["surface-code"],
    name="surface-code-circuit",
    description=(
        "Circuit-level extension of 'surface-code' for emlint check --circuit: "
        "the surface-code DEM checks on the derived DEM, the default circuit "
        "battery, and the opt-in circuit checks noise_model_intent (skipped on "
        "runs without an expected_noise declaration, from --circuit-contracts "
        "or Python), "
        "measurement_coverage, repeat_boundary_tick_consistency and "
        "two_qubit_noise_operand_symmetry. On a DEM run it equals "
        "'surface-code' (deprecated there: use 'surface-code')."
    ),
    enabled_circuit_checks=(
        *_DEFAULT_CIRCUIT_BATTERY,
        "noise_model_intent",
        "measurement_coverage",
        "repeat_boundary_tick_consistency",
        "two_qubit_noise_operand_symmetry",
    ),
)
PROFILES["strict-dem-circuit"] = replace(
    PROFILES["strict-dem"],
    name="strict-dem-circuit",
    description=(
        "Circuit-level extension of 'strict-dem' for emlint check --circuit: "
        "the strict-dem DEM checks and context demands on the derived DEM, the "
        "default circuit battery, and the opt-in fault_propagation_weight "
        "(skipped without a gadget_contract, from --circuit-contracts or "
        "Python). "
        "On a DEM run it equals 'strict-dem'."
    ),
    enabled_circuit_checks=(*_DEFAULT_CIRCUIT_BATTERY, "fault_propagation_weight"),
)
PROFILES["leakage"] = Profile(
    name="leakage",
    description=(
        "Leakage-aware Deltakit-Stim circuits (requires emlint check --circuit): "
        "the default circuit battery plus leakage_relaxation_coverage and "
        "unheralded_leakage (both need the optional deltakit_stim package and "
        "skip without leakage instructions). The derived DEM gets the default "
        "DEM battery."
    ),
    enabled_checks=tuple(name for name, spec in CHECK_SPECS.items() if not spec.opt_in),
    enabled_circuit_checks=(
        *_DEFAULT_CIRCUIT_BATTERY,
        "leakage_relaxation_coverage",
        "unheralded_leakage",
    ),
)

# v0.2.4 exposed this profile under its old name. Keep it as an alias so the
# rename to "graphlike" is additive for existing CLI/config users.
PROFILES["graphlike-decoder"] = replace(
    PROFILES["graphlike"],
    name="graphlike-decoder",
    description=(
        "Deprecated alias for the 'graphlike' profile; retained for "
        "compatibility with v0.2.4 configuration."
    ),
)

# Deprecated profile names and the profile that replaces each. The CLI prints
# a deprecation note on standard error when one is selected.
DEPRECATED_PROFILE_ALIASES: dict[str, str] = {"graphlike-decoder": "graphlike"}


def _lookup_check_spec(check_name: str) -> CheckMetadata | None:
    """Look up *check_name* across DEM, circuit, and code registries.

    Circuit and code registries are imported lazily so ``import emlint`` never
    loads ``emlint.circuits`` or ``emlint.codes``.
    """
    spec: CheckMetadata | None = CHECK_SPECS.get(check_name)
    if spec is not None:
        return spec
    from emlint.circuits.registry import CIRCUIT_CHECK_SPECS

    circuit_spec = CIRCUIT_CHECK_SPECS.get(check_name)
    if circuit_spec is not None:
        return circuit_spec
    from emlint.codes.registry import CODE_CHECK_SPECS

    return CODE_CHECK_SPECS.get(check_name)


def resolve_rule_id(check_name: str) -> str | None:
    """Resolve the rule ID for *check_name* across DEM, circuit, and code layers.

    Unlike :func:`emlint.report.lookup_rule_id` (which inspects only already
    loaded layers), this helper lazily loads ``emlint.circuits.registry`` and
    ``emlint.codes.registry`` on demand so rule-ID lookup is never sensitive
    to import order.
    """
    spec = _lookup_check_spec(check_name)
    return spec.rule_id if spec is not None else None


def all_rule_ids() -> dict[str, str]:
    """Return ``{check_name: rule_id}`` across all three layers (DEM, circuit, code).

    Lazily imports the circuit and code registries on demand; ``import emlint``
    does not invoke this helper.
    """
    from emlint.checks import DEM_RULE_IDS
    from emlint.circuits.registry import CIRCUIT_RULE_IDS
    from emlint.codes.registry import CODE_RULE_IDS

    return {**DEM_RULE_IDS, **CIRCUIT_RULE_IDS, **CODE_RULE_IDS}


_SEVERITY_RANK: dict[str, int] = {"info": 0, "warning": 1, "error": 2}


def base_severity(check_name: str) -> str:
    """Return the severity of a failing verdict of *check_name* without context.

    Reads ``spec.severity`` from the unified check registries (DEM, circuit,
    code). An unknown (custom) check is taken to be ``error``, so any override
    lowering it still counts as a downgrade.
    """
    spec = _lookup_check_spec(check_name)
    if spec is not None:
        return spec.severity
    return "error"


def validate_severity_override(
    check_name: str,
    severity: str,
    *,
    allow_downgrade: bool = False,
    effective_severity: str | None = None,
) -> None:
    """Reject overrides outside the allowed directions of the severity contract.

    Heuristic checks may not be upgraded to ``error``. Lowering a check below
    its effective severity requires an explicit opt-in
    (``allow_downgrade=True``, wired to the CLI's
    ``--allow-severity-downgrade``), because a downgrade weakens exit-code
    blocking (``1 -> 2`` or ``1/2 -> 0``). The effective severity is
    *effective_severity* when given (the CLI passes a profile's override),
    else the check's :func:`base_severity`; an override at or above it is
    not a downgrade. The opt-in lives here so every caller — CLI, library
    API, and profile declarations — goes through the same gate.
    """
    if severity not in _VALID_OVERRIDE_SEVERITIES:
        raise ValueError(f"invalid override severity {severity!r} for {check_name}")
    if severity == "error":
        spec = _lookup_check_spec(check_name)
        if spec is None or not spec.deterministic:
            raise ValueError(
                f"{check_name} is heuristic and cannot be upgraded to error; "
                "only deterministic checks may be promoted"
            )
        return
    effective = effective_severity or base_severity(check_name)
    if (
        _SEVERITY_RANK[severity] < _SEVERITY_RANK.get(effective, 2)
        and not allow_downgrade
    ):
        raise ValueError(
            f"downgrading {check_name} from {effective} to {severity} weakens "
            "the severity contract; pass --allow-severity-downgrade (CLI) or "
            "allow_downgrade=True (library) to permit it"
        )


def validate_severity_overrides(
    overrides: Mapping[object, object],
    valid_checks: Iterable[str],
    *,
    allow_downgrade: bool = False,
    effective_severities: Mapping[str, str] | None = None,
) -> dict[str, Severity]:
    """Validate a whole ``{check: severity}`` override table.

    Checks every key against *valid_checks* and every value against
    :func:`validate_severity_override`, raising :class:`ValueError` on the
    first invalid entry. Returns the table with its values typed as
    severities, in input order. Shared by the CLI (config-file
    ``severity_overrides``) so it and the dispatcher (profile overrides) go
    through one validation path. *effective_severities* maps a check to the
    severity it has before these overrides (a profile's override); checks
    absent from it are judged against their :func:`base_severity`.
    """
    valid = list(valid_checks)
    validated: dict[str, Severity] = {}
    for name, target in overrides.items():
        if not isinstance(name, str):
            raise ValueError(f"Unknown check {name!r} in severity_overrides.")
        if not isinstance(target, str):
            raise ValueError(
                f"Invalid override severity {target!r} for {name}; "
                "expected 'error', 'warning', or 'info'."
            )
        if name not in valid:
            raise ValueError(
                f"Unknown check {name!r} in severity_overrides. "
                f"Available: {', '.join(valid)}."
            )
        if target not in _VALID_OVERRIDE_SEVERITIES:
            raise ValueError(
                f"Invalid override severity {target!r} for {name}; "
                "expected 'error', 'warning', or 'info'."
            )
        validate_severity_override(
            name,
            target,
            allow_downgrade=allow_downgrade,
            effective_severity=(effective_severities or {}).get(name),
        )
        validated[name] = target
    return validated


def apply_severity_override(
    result: PropertyResult | None, target: str
) -> Severity | None:
    """Set *result*'s severity to *target* and return its original severity.

    Only verdicts are overridden: a missing result (check not run) or a
    skipped/inconclusive one is left untouched and ``None`` is returned, so
    the caller can surface the no-effect override. *target* must already be
    validated (:func:`validate_severity_override`). This is the one place a
    result's severity is rewritten after a check ran.
    """
    if result is None or result.status != "verdict":
        return None
    if target not in _VALID_OVERRIDE_SEVERITIES:
        raise ValueError(f"invalid override severity {target!r} for {result.name}")
    original = result.severity
    result.severity = target
    return original


def parse_context_value(raw: str) -> bool | str:
    """Parse a CLI/TOML context scalar: booleans stay booleans, rest is str.

    Surrounding whitespace is stripped, so ``" true "`` is the boolean the
    context schema also reads it as.
    """
    stripped = raw.strip()
    lowered = stripped.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    return stripped


def _skip_reason(
    check_name: str,
    context: Mapping[str, object],
    profile: Profile | None,
) -> tuple[str, bool] | None:
    """Return (reason, declared_unsupported_role) or None if the check may run."""
    if not context and profile is None:
        return None
    spec = CHECK_SPECS.get(check_name)
    role = context.get("circuit_role")
    blocked = _UNSUPPORTED_ROLES.get(check_name, frozenset())
    if isinstance(role, str) and role in blocked:
        # An explicit override claim (detectability: complete_syndrome=True)
        # re-enables the check: the user asserts the presumption holds despite
        # the unusual role.
        override = spec.role_override_claim if spec is not None else None
        if override is not None and context.get(override) is True:
            return None
        return (
            f"circuit_role={role!r} is outside the check's applicability domain",
            True,
        )
    required = list(_CHECK_REQUIRED_CONTEXT.get(check_name, ()))
    for claim in required:
        if claim in context and context.get(claim) is not True:
            return (f"{claim} must be true for {check_name}", False)
    # A check's own required claims are demanded only once a role is declared
    # (or a profile is selected): data keys such as ``round_axis`` or
    # ``expected_observables`` alone say nothing about the syndrome's
    # completeness.
    if profile is None and not any(key in context for key in _ROLE_KEYS):
        required = []
    if profile is not None:
        required = list(
            dict.fromkeys(required + list(profile.required_context_for(check_name)))
        )
    missing = [field for field in required if field not in context]
    if missing:
        return ("missing required context: " + ", ".join(missing), False)
    return None


def applicability_skip_reason(
    check_name: str,
    context: Mapping[str, object],
    profile: Profile | None,
) -> str | None:
    """Return why *check_name* must be skipped, or None if it may run.

    Deprecated: use :func:`applicability_skip`, which also returns the
    status. This function will be removed in a later minor release.

    Combines two sources per the applicability contract:
    - declared unsupported circuit roles (never a verdict);
    - missing context fields required by the check itself or the profile.

    Applicability is opt-in: when no context is declared at all (the default
    invocation), every check runs as before. A check's own required claims
    are demanded only once a role (``circuit_role``) or a profile is declared;
    data keys alone (``round_axis``, ``expected_observables``, ...) do not
    demand them. A required claim
    that is declared but not true always blocks the check.
    """
    warnings.warn(
        "applicability_skip_reason is deprecated; use applicability_skip, "
        "which also returns the status.",
        DeprecationWarning,
        stacklevel=2,
    )
    skip = applicability_skip(check_name, context, profile)
    return skip[0] if skip is not None else None


def applicability_skip(
    check_name: str,
    context: Mapping[str, object],
    profile: Profile | None,
) -> tuple[str, Literal["skipped", "inconclusive"]] | None:
    """Return (reason, status) why *check_name* must not emit a verdict, or None.

    The status distinguishes the two skip sources per the applicability
    contract:

    - A *declared unsupported circuit role* is an affirmative user declaration
      that the DEM sits outside the check's applicability domain. The check
      reports a plain ``skipped`` result (exit-neutral): ``detectability`` on
      a state-preparation DEM with ``circuit_role=state_preparation`` is the
      canonical case. An explicit ``complete_syndrome=True`` claim re-enables
      the check instead.
    - *Missing required context* means the caller did not supply demanded
      metadata, so the check could not evaluate. Deterministic checks surface
      as ``inconclusive`` (contributes to exit 2) — a run that silently lacks
      its context must never let an error-severity bug hide behind exit 0.
      Warning-severity checks keep the exit-neutral ``skipped``.
    """
    skip = _skip_reason(check_name, context, profile)
    if skip is None:
        return None
    reason, declared_unsupported = skip
    if declared_unsupported or check_name not in _DETERMINISTIC_CHECKS:
        return reason, "skipped"
    return reason, "inconclusive"
