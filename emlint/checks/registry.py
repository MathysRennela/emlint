"""Check metadata registry: ``CheckSpec``, ``CHECK_SPECS``, the derived
batteries and the deprecated aliases.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Literal

from emlint.report import CheckFn, PropertyResult
from emlint.checks.coverage import (
    check_detectability,
    check_null_mechanism,
    check_observable_coverage,
    check_sensitivity,
)
from emlint.checks.signatures import (
    apply_duplicates_dem_assembly,
    check_correctability,
    check_duplicates,
)
from emlint.checks.probabilities import (
    _high_probability_coin_flip,
    _high_probability_high,
    _high_probability_load,
    _high_probability_subset_runner,
    check_aggregate_noise_load,
    check_gauge_detectors,
    check_high_probability_mechanisms,
    check_probability_bounds,
)
from emlint.checks.decoder import check_mechanism_arity
from emlint.checks.geometry import (
    _mechanism_time_span_bulk,
    _mechanism_time_span_local,
    check_hook_errors,
    check_mechanism_time_span,
    check_temporal_span,
)
from emlint.checks.distance import check_distance
from emlint.checks.graph import check_boundary_symmetry, check_connectivity
from emlint.checks.linear_algebra import (
    check_detector_redundancy,
    check_linear_independence,
    check_observable_independence,
)

# ---------------------------------------------------------------------------
# Check metadata registry
# ---------------------------------------------------------------------------

ScopeCategory = Literal["template_local", "cross_scope", "global"]


@dataclass(frozen=True)
class CheckSpec:
    """The single declared metadata record of one production check.

    Every per-check fact the dispatcher, the profiles, and the CLI need lives
    here, next to the check functions; ``LOCAL_CHECKS``, ``GLOBAL_CHECKS``,
    ``ALL_CHECKS``, ``DEFAULT_CHECKS``, ``OPT_IN_CHECKS`` and the private
    applicability tables in :mod:`emlint.profiles` are all derived from
    :data:`CHECK_SPECS`. ``tests/test_registry_contract.py`` validates each
    record against its check's observable behavior, so an omission fails a
    test instead of being silent.

    Fields
    ------
    name:
        Registry key; must equal ``PropertyResult.name`` of every result.
    fn:
        The check function.
    severity:
        Severity of a failing verdict on a context-free invocation (the
        highest one, when a check reports a lesser finding at ``info``:
        ``duplicates``). Declared
        context may escalate it (``connectivity`` under
        ``single_decoding_graph``); a severity override may change it after
        the check ran.
    deterministic:
        Whether the invariant is deterministic. Only deterministic checks may
        be upgraded to ``error``, and only they surface missing required
        context as ``inconclusive`` rather than ``skipped``. Every check whose
        default ``severity`` is ``error`` must be deterministic.
    scope:
        ``template_local`` (decided per mechanism template, so one ``REPEAT``
        body stands for all its iterations), ``cross_scope`` (compares
        mechanisms across repeat iterations or scopes) or ``global`` (needs
        the whole assembled mechanism set). Global
        checks are registered in ``GLOBAL_CHECKS``, the others in
        ``LOCAL_CHECKS``.
    shares_flatten_cache:
        Dispatcher hint: the check reads the shared flattened stream of a
        repeat-free model through ``_FlattenCache`` (its cross-scope reduction
        needs it), so its presence makes the dispatcher build the cache.
    substrate:
        The check is a substrate provider: an error-severity failing verdict
        cascades ``inconclusive`` to every non-substrate check in the run.
    opt_in:
        Excluded from ``DEFAULT_CHECKS``; available via explicit selection,
        ``ALL_CHECKS`` or a profile.
    required_claims:
        Boolean context claims the check presumes. Once any context is
        declared, a missing claim skips the check and a claim declared other
        than ``True`` skips it with an explicit reason.
    unsupported_roles:
        Declared ``circuit_role`` values under which a verdict is meaningless
        (exit-neutral ``skipped``).
    role_override_claim:
        A boolean claim that, declared ``True``, re-enables the check under an
        unsupported role.
    accepts_round_axis:
        The check takes the ``round_axis`` context as a keyword argument.
    accepts_expected_distance:
        The check takes the declared ``expected_distance`` context as its
        refutation target (``distance``).
    accepts_expected_redundancy:
        The check takes the declared ``expected_redundancy`` context as its
        family expectation (``detector_redundancy``).
    accepts_max_load:
        The check takes the declared ``max_load`` context as its noise bound.
    accepts_single_decoding_graph:
        The check takes the declared ``single_decoding_graph`` context as a
        keyword argument (``connectivity``: ``true`` makes a disconnected
        graph an ``error``; ``false`` behaves as undeclared).
    finalize:
        Context hook run on the check's result before severity overrides. Used
        by ``duplicates`` to select the claim matching ``dem_assembly``;
        no other check declares one.
    """

    name: str
    fn: CheckFn
    severity: Literal["error", "warning"]
    deterministic: bool
    scope: ScopeCategory
    shares_flatten_cache: bool = False
    substrate: bool = False
    opt_in: bool = False
    required_claims: tuple[str, ...] = ()
    unsupported_roles: frozenset[str] = frozenset()
    role_override_claim: str | None = None
    accepts_round_axis: bool = False
    accepts_expected_distance: bool = False
    accepts_expected_redundancy: bool = False
    accepts_max_load: bool = False
    accepts_single_decoding_graph: bool = False
    finalize: Callable[[PropertyResult, Any], None] | None = None


def _finalize_duplicates(result: PropertyResult, context: Any) -> None:
    """Select the ``duplicates`` claim declared by the ``dem_assembly`` gate."""
    apply_duplicates_dem_assembly(result, getattr(context, "dem_assembly", None))


def _validate_specs(specs: tuple[CheckSpec, ...]) -> dict[str, CheckSpec]:
    """Return *specs* keyed by name, rejecting inconsistent declarations."""
    by_name: dict[str, CheckSpec] = {}
    for spec in specs:
        if spec.name in by_name:
            raise ValueError(f"duplicate check spec {spec.name!r}")
        if spec.severity == "error" and not spec.deterministic:
            raise ValueError(
                f"{spec.name}: an error-severity check must be deterministic"
            )
        if spec.role_override_claim is not None and not spec.unsupported_roles:
            raise ValueError(
                f"{spec.name}: role_override_claim without unsupported_roles"
            )
        by_name[spec.name] = spec
    return by_name


# Declaration order is the public registry order (ALL_CHECKS iteration order).
CHECK_SPECS: Mapping[str, CheckSpec] = MappingProxyType(
    _validate_specs(
        (
            CheckSpec(
                "detectability",
                check_detectability,
                severity="error",
                deterministic=True,
                scope="template_local",
                substrate=True,
                # The observable-flip => detector-trigger invariant presumes
                # the detectors form the complete available syndrome.
                required_claims=("complete_syndrome",),
                unsupported_roles=frozenset(
                    {"state_preparation", "post_selected_verification"}
                ),
                role_override_claim="complete_syndrome",
            ),
            CheckSpec(
                "sensitivity",
                check_sensitivity,
                severity="warning",
                deterministic=False,
                scope="template_local",
            ),
            CheckSpec(
                "observable_coverage",
                check_observable_coverage,
                severity="error",
                deterministic=True,
                scope="template_local",
                substrate=True,
            ),
            CheckSpec(
                "probability_bounds",
                check_probability_bounds,
                severity="error",
                deterministic=True,
                scope="template_local",
                substrate=True,
            ),
            # severity is the repeated-target finding; a cross-mechanism
            # signature collision alone fails at info (exit-neutral).
            CheckSpec(
                "duplicates",
                check_duplicates,
                severity="warning",
                deterministic=False,
                scope="cross_scope",
                shares_flatten_cache=True,
                finalize=_finalize_duplicates,
            ),
            CheckSpec(
                "correctability",
                check_correctability,
                severity="warning",
                deterministic=False,
                scope="cross_scope",
                shares_flatten_cache=True,
            ),
            CheckSpec(
                "null_mechanism",
                check_null_mechanism,
                severity="warning",
                deterministic=False,
                scope="template_local",
            ),
            # Absorbs gauge_detectors as its coin_flip finding; the old name is
            # an alias (CHECK_ALIASES).
            # cross_scope: the opt-in load finding (declared max_load) sums
            # mechanisms across repeat iterations; high and coin_flip stay
            # template-local and O(1) in repeat counts.
            CheckSpec(
                "high_probability_mechanisms",
                check_high_probability_mechanisms,
                severity="warning",
                deterministic=False,
                scope="cross_scope",
                accepts_max_load=True,
            ),
            # Decoder-family-specific: states a compatibility property under a
            # graphlike-decoder assumption; running it on hyperedge-native DEMs
            # by default would warn on correct models.
            CheckSpec(
                "mechanism_arity",
                check_mechanism_arity,
                severity="warning",
                deterministic=False,
                scope="template_local",
                opt_in=True,
            ),
            # Split of linear_independence; the old name is an alias of observable_independence (CHECK_ALIASES).
            CheckSpec(
                "observable_independence",
                check_observable_independence,
                severity="warning",
                deterministic=False,
                scope="cross_scope",
            ),
            CheckSpec(
                "detector_redundancy",
                check_detector_redundancy,
                severity="warning",
                deterministic=False,
                scope="cross_scope",
                accepts_expected_redundancy=True,
            ),
            # Merges hook_errors + temporal_span; skipped
            # unless a round axis is declared. The old names are aliases
            # (CHECK_ALIASES).
            # cross_scope: the bulk class derives the boundary rounds from all
            # declared detector coordinates.
            CheckSpec(
                "mechanism_time_span",
                check_mechanism_time_span,
                severity="warning",
                deterministic=False,
                scope="cross_scope",
                accepts_round_axis=True,
            ),
            # Global checks: topological properties of the assembled decoding
            # graph; they need the full mechanism set.
            CheckSpec(
                "connectivity",
                check_connectivity,
                severity="warning",
                deterministic=True,
                scope="global",
                substrate=True,
                accepts_single_decoding_graph=True,
            ),
            # Opt-in, refutation only against a declared expected_distance, under a
            # size-dependent time budget; never certifies a pass.
            CheckSpec(
                "distance",
                check_distance,
                severity="error",
                deterministic=True,
                scope="global",
                opt_in=True,
                accepts_expected_distance=True,
            ),
            # Opt-in: skipped on most DEMs and slow, with no finding that the
            # default checks miss.
            CheckSpec(
                "boundary_symmetry",
                check_boundary_symmetry,
                severity="warning",
                deterministic=False,
                scope="global",
                opt_in=True,
            ),
        )
    )
)

# The registries below are derived views of CHECK_SPECS; never edit them by
# hand. LOCAL_CHECKS holds template-local and cross-scope checks, GLOBAL_CHECKS
# the global ones.
LOCAL_CHECKS: dict[str, CheckFn] = {
    name: spec.fn for name, spec in CHECK_SPECS.items() if spec.scope != "global"
}
GLOBAL_CHECKS: dict[str, CheckFn] = {
    name: spec.fn for name, spec in CHECK_SPECS.items() if spec.scope == "global"
}

# ALL_CHECKS is the public registry used by emlint.check() and the CLI; it is
# the union of the local and global check families.
ALL_CHECKS = {**LOCAL_CHECKS, **GLOBAL_CHECKS}

OPT_IN_CHECKS = frozenset(name for name, spec in CHECK_SPECS.items() if spec.opt_in)
DEFAULT_CHECKS = {
    name: check for name, check in ALL_CHECKS.items() if name not in OPT_IN_CHECKS
}


@dataclass(frozen=True)
class CheckAlias:
    """A pre-merge check name that keeps working after the merge.

    Selecting ``name`` (``--check``/``--only`` or ``checks=``) runs
    ``canonical`` restricted to ``subset`` through ``runner``; ignoring it
    (``--ignore``, ``disabled_checks=``) removes that class; ignoring the
    canonical name removes every alias of it. A ``severity_overrides`` entry
    under ``name`` applies to the whole canonical result (disclosed on
    standard error). The report shows the canonical name plus a deprecation
    note naming the alias. ``legacy_fn`` is the old function, still
    importable, accepted as the value of the alias key in ``checks=``.
    """

    name: str
    canonical: str
    subset: str
    runner: CheckFn
    legacy_fn: CheckFn


CHECK_ALIASES: Mapping[str, CheckAlias] = MappingProxyType(
    {
        "hook_errors": CheckAlias(
            "hook_errors",
            "mechanism_time_span",
            "local",
            _mechanism_time_span_local,
            check_hook_errors,
        ),
        "temporal_span": CheckAlias(
            "temporal_span",
            "mechanism_time_span",
            "bulk",
            _mechanism_time_span_bulk,
            check_temporal_span,
        ),
        "gauge_detectors": CheckAlias(
            "gauge_detectors",
            "high_probability_mechanisms",
            "coin_flip",
            _high_probability_coin_flip,
            check_gauge_detectors,
        ),
        # Folded into high_probability_mechanisms as its load finding; runs at
        # the old default max_load = 0.5.
        "aggregate_noise_load": CheckAlias(
            "aggregate_noise_load",
            "high_probability_mechanisms",
            "load",
            _high_probability_load,
            check_aggregate_noise_load,
        ),
        # The detector half of the split needs expected_redundancy,
        # which no CLI or configuration path supplies, so the alias runs the
        # observable half.
        "linear_independence": CheckAlias(
            "linear_independence",
            "observable_independence",
            "all",
            check_observable_independence,
            check_linear_independence,
        ),
    }
)

# Every finding class of a merged check, with the runner restricted to it.
# An alias selects one class; ignoring an alias runs the remaining one.
CHECK_SUBSET_RUNNERS: Mapping[str, Mapping[str, CheckFn]] = MappingProxyType(
    {
        "mechanism_time_span": MappingProxyType(
            {"local": _mechanism_time_span_local, "bulk": _mechanism_time_span_bulk}
        ),
        "high_probability_mechanisms": MappingProxyType(
            {
                "high": _high_probability_high,
                "coin_flip": _high_probability_coin_flip,
                "load": _high_probability_load,
            }
        ),
        "observable_independence": MappingProxyType(
            {"all": check_observable_independence}
        ),
    }
)


# Finding classes a merged check runs only on request: selecting the canonical
# name, or ignoring a sibling alias, never turns them on. ``load`` needs a
# declared max_load; only its alias (``aggregate_noise_load``) selects it.
_OPT_IN_SUBSETS: Mapping[str, frozenset[str]] = MappingProxyType(
    {"high_probability_mechanisms": frozenset({"load"})}
)


# Runner for several findings of a merged check with more than two findings
# (private; used by the alias resolution in ``emlint.check``).
_CHECK_SUBSET_COMBINERS: Mapping[str, Callable[[frozenset[str]], CheckFn]] = (
    MappingProxyType({"high_probability_mechanisms": _high_probability_subset_runner})
)


def canonical_check_name(name: str) -> str:
    """Return the registry name *name* stands for (itself unless an alias)."""
    alias = CHECK_ALIASES.get(name)
    return alias.canonical if alias is not None else name
