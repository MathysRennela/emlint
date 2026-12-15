"""Property checks for detector error models.

Every check is a pure function that takes an ``ErrorModel`` and returns a
``PropertyResult``. A check does not raise: an internal error is reported as a
failed result with an appropriate severity and message, and a failed result
carries ``counter_example`` and ``counter_example_data``.

Modules, one per kind of check:

- ``coverage``: detectability, sensitivity, observable coverage, null
  mechanisms.
- ``signatures``: duplicate mechanisms and correctability.
- ``probabilities``: probability bounds, high-probability mechanisms, gauge
  detectors, aggregate noise load.
- ``geometry``: mechanism time span and hook errors.
- ``graph``: boundary symmetry, connectivity and the ``distance`` search.
- ``linear_algebra``: observable independence and detector redundancy.
- ``decoder``: mechanism arity.
- ``registry``: the check metadata (``CHECK_SPECS``) and the batteries and
  aliases derived from it.

Private helpers live in ``_common`` (formatting, labels, shared limits),
``_repeat`` (symbolic handling of ``REPEAT`` blocks) and ``_gf2`` (rank over
GF(2)). This module re-exports the public names of the check modules and the
registry; import private helpers from the module that defines them.
"""

from __future__ import annotations

from emlint.checks.coverage import (
    check_detectability,
    check_sensitivity,
    check_observable_coverage,
    check_null_mechanism,
)
from emlint.checks.signatures import (
    check_duplicates,
    apply_duplicates_dem_assembly,
    check_correctability,
)
from emlint.checks.probabilities import (
    check_probability_bounds,
    check_high_probability_mechanisms,
    check_gauge_detectors,
    check_aggregate_noise_load,
)
from emlint.checks.decoder import (
    check_mechanism_arity,
)
from emlint.checks.geometry import (
    check_mechanism_time_span,
    check_hook_errors,
    check_temporal_span,
)
from emlint.checks.distance import check_distance, Witness
from emlint.checks.graph import (
    check_boundary_symmetry,
    check_connectivity,
)
from emlint.checks.linear_algebra import (
    check_linear_independence,
    check_observable_independence,
    check_detector_redundancy,
)
from emlint.checks.registry import (
    ScopeCategory,
    CheckSpec,
    CHECK_SPECS,
    DEM_RULE_IDS,
    LOCAL_CHECKS,
    GLOBAL_CHECKS,
    ALL_CHECKS,
    OPT_IN_CHECKS,
    DEFAULT_CHECKS,
    CheckAlias,
    CHECK_ALIASES,
    CHECK_SUBSET_RUNNERS,
    canonical_check_name,
)

__all__ = [
    "ALL_CHECKS",
    "CHECK_ALIASES",
    "CHECK_SPECS",
    "CHECK_SUBSET_RUNNERS",
    "CheckAlias",
    "CheckSpec",
    "DEFAULT_CHECKS",
    "DEM_RULE_IDS",
    "GLOBAL_CHECKS",
    "LOCAL_CHECKS",
    "OPT_IN_CHECKS",
    "ScopeCategory",
    "Witness",
    "apply_duplicates_dem_assembly",
    "canonical_check_name",
    "check_aggregate_noise_load",
    "check_boundary_symmetry",
    "check_connectivity",
    "check_correctability",
    "check_detectability",
    "check_detector_redundancy",
    "check_distance",
    "check_duplicates",
    "check_gauge_detectors",
    "check_high_probability_mechanisms",
    "check_hook_errors",
    "check_linear_independence",
    "check_mechanism_arity",
    "check_mechanism_time_span",
    "check_null_mechanism",
    "check_observable_coverage",
    "check_observable_independence",
    "check_probability_bounds",
    "check_sensitivity",
    "check_temporal_span",
]
