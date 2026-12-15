"""Check metadata registry: ``CheckSpec``, ``CHECK_SPECS``, the derived
batteries and the deprecated aliases.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Literal

from emlint.report import CheckFn, CheckMetadata, PropertyResult, register_rule_ids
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
CheckLevel = Literal["representation", "semantic", "intent"]


@dataclass(frozen=True, kw_only=True)
class CheckSpec(CheckMetadata):
    """The single declared metadata record of one production DEM check.

    Inherits the shared :class:`~emlint.report.CheckMetadata` contract
    (``name``, ``fn``, ``severity``, ``deterministic``, ``rule_id``, ``opt_in``)
    and adds DEM-specific dispatch and level fields. Every per-check fact the
    dispatcher, the profiles, and the CLI need lives here, next to the check
    functions; ``LOCAL_CHECKS``, ``GLOBAL_CHECKS``, ``ALL_CHECKS``,
    ``DEFAULT_CHECKS``, ``OPT_IN_CHECKS``, ``DEM_RULE_IDS``, and the private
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
    rule_id:
        Flat ``DEM*`` rule identifier (``DEM001``–``DEM015`` in registry order).
    scope:
        ``template_local`` (decided per mechanism template, so one ``REPEAT``
        body stands for all its iterations), ``cross_scope`` (compares
        mechanisms across repeat iterations or scopes) or ``global`` (needs
        the whole assembled mechanism set). Global
        checks are registered in ``GLOBAL_CHECKS``, the others in
        ``LOCAL_CHECKS``.
    level:
        What the check reads and what a failure means. ``representation``: how the
        DEM is written (rates as written, repeated targets, ``^`` hints, line
        order); a failure breaks the convention of the consumer named in
        ``consumer``. ``semantic``: only the distribution over detector and
        observable flips the DEM describes; the result is unchanged by any
        rewrite that keeps that distribution, for rates in ``[0, 1/2)``
        (``tests/test_semantic_invariance.py``). ``intent``: a semantic
        check whose failure refutes the hypothesis about the producing
        circuit named in ``hypothesis``; it promises the same invariance.
        A flat DEM with rates in ``(0, 1)`` and distinct, nonempty target sets
        is the correct DEM of some circuit, so only
        ``representation`` and ``intent`` checks may fail at ``error``.
    consumer:
        For ``representation`` checks only: the consumer whose convention the
        check enforces.
    hypothesis:
        For ``intent`` checks only: the hypothesis a failure refutes, and the
        context claim or key that asserts it when there is one.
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

    scope: ScopeCategory
    level: CheckLevel
    consumer: str | None = None
    hypothesis: str | None = None
    shares_flatten_cache: bool = False
    substrate: bool = False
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
        if (spec.level == "representation") != (spec.consumer is not None):
            raise ValueError(
                f"{spec.name}: a consumer is named by, and only by, a "
                "representation check"
            )
        if (spec.level == "intent") != (spec.hypothesis is not None):
            raise ValueError(
                f"{spec.name}: a hypothesis is named by, and only by, an "
                "intent check"
            )
        if spec.level == "semantic" and spec.severity == "error":
            raise ValueError(
                f"{spec.name}: an error-severity check must name the "
                "hypothesis (intent) or consumer (representation) it judges"
            )
        if spec.required_claims and spec.level != "intent":
            raise ValueError(f"{spec.name}: required_claims make it an intent check")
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
                name="detectability",
                fn=check_detectability,
                rule_id="DEM001",
                severity="error",
                deterministic=True,
                scope="template_local",
                level="intent",
                hypothesis=(
                    "no single fault flips an observable without flipping "
                    "a detector, the detectors being the complete syndrome "
                    "(claim complete_syndrome)"
                ),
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
                name="sensitivity",
                fn=check_sensitivity,
                rule_id="DEM002",
                severity="warning",
                deterministic=False,
                scope="template_local",
                level="semantic",
            ),
            CheckSpec(
                name="observable_coverage",
                fn=check_observable_coverage,
                rule_id="DEM003",
                severity="error",
                deterministic=True,
                scope="template_local",
                level="intent",
                hypothesis=("every declared observable is flipped by some fault"),
                substrate=True,
            ),
            CheckSpec(
                name="probability_bounds",
                fn=check_probability_bounds,
                rule_id="DEM004",
                severity="error",
                deterministic=True,
                scope="template_local",
                level="representation",
                consumer=(
                    "every DEM consumer (Stim sampler, decoders): each line's "
                    "rate is an independent Bernoulli probability in (0, 1)"
                ),
                substrate=True,
            ),
            # severity is the repeated-target finding; a cross-mechanism
            # signature collision alone fails at info (exit-neutral).
            CheckSpec(
                name="duplicates",
                fn=check_duplicates,
                rule_id="DEM005",
                severity="warning",
                deterministic=False,
                scope="cross_scope",
                level="representation",
                consumer=(
                    "readers and tools that compare DEMs line by line, and "
                    "decoders that merge lines per the declared dem_assembly"
                ),
                shares_flatten_cache=True,
                finalize=_finalize_duplicates,
            ),
            CheckSpec(
                name="correctability",
                fn=check_correctability,
                rule_id="DEM006",
                severity="warning",
                deterministic=False,
                scope="cross_scope",
                level="semantic",
                shares_flatten_cache=True,
            ),
            CheckSpec(
                name="null_mechanism",
                fn=check_null_mechanism,
                rule_id="DEM007",
                severity="warning",
                deterministic=False,
                scope="template_local",
                level="representation",
                consumer=(
                    "readers, and samplers or decoders that carry a line "
                    "flipping nothing as dead weight"
                ),
            ),
            # Absorbs gauge_detectors as its coin_flip finding; the old name is
            # an alias (CHECK_ALIASES).
            # cross_scope: the opt-in load finding (declared max_load) sums
            # mechanisms across repeat iterations; high and coin_flip stay
            # template-local and O(1) in repeat counts.
            CheckSpec(
                name="high_probability_mechanisms",
                fn=check_high_probability_mechanisms,
                rule_id="DEM008",
                severity="warning",
                deterministic=False,
                scope="cross_scope",
                level="semantic",
                accepts_max_load=True,
            ),
            # Decoder-family-specific: states a compatibility property under a
            # graphlike-decoder assumption; running it on hyperedge-native DEMs
            # by default would warn on correct models.
            CheckSpec(
                name="mechanism_arity",
                fn=check_mechanism_arity,
                rule_id="DEM009",
                severity="warning",
                deterministic=False,
                scope="template_local",
                level="representation",
                consumer=(
                    "graphlike decoders (minimum-weight perfect matching, "
                    "PyMatching): at most 2 detectors per ^ component"
                ),
                opt_in=True,
            ),
            # Split of linear_independence; the old name is an alias of observable_independence (CHECK_ALIASES).
            CheckSpec(
                name="observable_independence",
                fn=check_observable_independence,
                rule_id="DEM010",
                severity="warning",
                deterministic=False,
                scope="cross_scope",
                level="semantic",
            ),
            CheckSpec(
                name="detector_redundancy",
                fn=check_detector_redundancy,
                rule_id="DEM011",
                severity="warning",
                deterministic=False,
                scope="cross_scope",
                level="intent",
                hypothesis=(
                    "the detector redundancy equals the declared " "expected_redundancy"
                ),
                accepts_expected_redundancy=True,
            ),
            # Merges hook_errors + temporal_span; skipped
            # unless a round axis is declared. The old names are aliases
            # (CHECK_ALIASES).
            # cross_scope: the bulk class derives the boundary rounds from all
            # declared detector coordinates.
            CheckSpec(
                name="mechanism_time_span",
                fn=check_mechanism_time_span,
                rule_id="DEM012",
                severity="warning",
                deterministic=False,
                scope="cross_scope",
                level="semantic",
                accepts_round_axis=True,
            ),
            # Global checks: topological properties of the assembled decoding
            # graph; they need the full mechanism set.
            CheckSpec(
                name="connectivity",
                fn=check_connectivity,
                rule_id="DEM013",
                severity="warning",
                deterministic=True,
                scope="global",
                level="intent",
                hypothesis=(
                    "the fault graph is connected; decided at error only "
                    "under single_decoding_graph=true"
                ),
                substrate=True,
                accepts_single_decoding_graph=True,
            ),
            # Opt-in, refutation only against a declared expected_distance, under a
            # size-dependent time budget; never certifies a pass.
            CheckSpec(
                name="distance",
                fn=check_distance,
                rule_id="DEM014",
                severity="error",
                deterministic=True,
                scope="global",
                level="intent",
                hypothesis=(
                    "the fault distance is at least the declared "
                    "expected_distance (refutation only, never certified)"
                ),
                opt_in=True,
                accepts_expected_distance=True,
            ),
            # Opt-in: skipped on most DEMs and slow, with no finding that the
            # default checks miss.
            CheckSpec(
                name="boundary_symmetry",
                fn=check_boundary_symmetry,
                rule_id="DEM015",
                severity="warning",
                deterministic=False,
                scope="global",
                level="representation",
                consumer=(
                    "matching decoders that build their graph from the ^ " "components"
                ),
                opt_in=True,
            ),
        )
    )
)

# Register DEM rule IDs with emlint.report so PropertyResult attaches them
# without emlint/report.py hardcoding DEM check names.
DEM_RULE_IDS: dict[str, str] = register_rule_ids("DEM", CHECK_SPECS)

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
