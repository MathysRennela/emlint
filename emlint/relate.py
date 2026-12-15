"""Compare a DEM with the reference DEM that Stim derives from a circuit.

``emlint.relate(dem, circuit)`` derives the reference DEM from ``circuit`` and
runs four relation predicates on the pair:

- ``relation_index_domain``: every detector and observable index of the DEM
  exists in the reference;
- ``relation_justified_support``: every mechanism of the DEM (its set of
  detectors and observables) occurs in the reference;
- ``relation_complete_support``: every mechanism of the reference occurs in
  the DEM;
- ``relation_probability_policy`` (R2, ``warning``): under
  ``relation_intent='derived'``, every mechanism signature the two share has
  the same total probability, within a tolerance.

Which predicates run depends on the declared ``relation_intent`` context key
(see :func:`relate`). Decomposition hints (``^``) are not compared: a mechanism
is its merged set of detectors and observables, so a DEM whose ``^`` components
differ from the reference passes.

Relation predicates take ``(circuit, model)``, not a single DEM, so they have
their own registry (``RELATION_PREDICATES``) and are not part of
``emlint.checks.ALL_CHECKS``.
"""

from __future__ import annotations

from collections.abc import Mapping
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Literal

import stim

from emlint import frontends
from emlint.checks._common import _MAX_SHOWN
from emlint.context import ContextSchema, parse_context
from emlint.model import ErrorMechanism, ErrorModel, RepeatBlock
from emlint.normal_form import (
    FLOOR,
    below_floor,
    normal_form,
    relative_deviation,
    unshared_above_floor,
)
from emlint.report import PropertyResult, Report

RelationPredicateFn = Callable[[stim.Circuit, ErrorModel], PropertyResult]

# A mechanism's signature: the detectors and observables it flips.
_Signature = tuple[frozenset[int], frozenset[int]]

_INDEX_DOMAIN = "relation_index_domain"
_JUSTIFIED = "relation_justified_support"
_COMPLETE = "relation_complete_support"
_PROBABILITY = "relation_probability_policy"

# Default tolerance of relation_probability_policy: absolute, on the merged
# probability of each signature. Stim prints probabilities rounded, so an exact
# re-derivation can differ in the last printed digits.
_PROBABILITY_TOLERANCE = 1e-6

# A signature on one side only whose merged probability is at most this floor
# changes no distribution (to double precision), so the support predicates
# disclose it instead of failing on it. The floor, the fold and the relative
# deviation are the ones ``emlint equiv`` uses (``emlint/normal_form.py``).
_UNSHARED_FLOOR = FLOOR
_below_floor = below_floor
_relative_deviation = relative_deviation


# Under the absolute tolerance, a rate bug of size proportional to p differs
# from the reference by O(p^2) in absolute terms, so it can pass at small p
# (a converter that writes q = p/3 for each Pauli component of a
# depolarizing channel passes 1e-6 absolute at p <= 5e-4). The
# absolute verdict is kept, and a shared signature whose relative deviation
# exceeds this threshold also fails the predicate, at its warning severity.
# The criterion applies only while probability_tolerance is at most the 1e-6
# default: a caller who loosens the absolute tolerance has chosen an absolute
# comparison, and the report says the relative criterion is off. No error
# bound is derived for it.
_RELATIVE_CAUTION = 1e-6


# ---------------------------------------------------------------------------
# Inputs and the reference derivation
# ---------------------------------------------------------------------------


def _read_dem(
    dem: str | Path | stim.DetectorErrorModel | ErrorModel,
) -> stim.DetectorErrorModel | ErrorModel:
    """Read a DEM from an ErrorModel, a stim DEM, a ``Path`` or DEM text.

    A Stim DEM is not converted here: converting costs time linear in its
    detector count, so its size is checked first.
    """
    if isinstance(dem, ErrorModel):
        return dem
    if isinstance(dem, Path):
        dem = dem.read_text(encoding="utf-8")
    if isinstance(dem, str):
        dem = stim.DetectorErrorModel(dem)
    if isinstance(dem, stim.DetectorErrorModel):
        return dem
    raise TypeError(
        "dem must be an ErrorModel, stim.DetectorErrorModel, Path, or str "
        f"(got {type(dem).__name__})"
    )


def _load_circuit(circuit: str | Path | stim.Circuit) -> stim.Circuit:
    """Read a circuit from a stim.Circuit, a ``Path`` or circuit text."""
    if isinstance(circuit, Path):
        circuit = circuit.read_text(encoding="utf-8")
    if isinstance(circuit, str):
        circuit = stim.Circuit(circuit)
    if isinstance(circuit, stim.Circuit):
        return circuit
    raise TypeError(
        "circuit must be a stim.Circuit, Path, or str "
        f"(got {type(circuit).__name__})"
    )


def _signatures(model: ErrorModel) -> frozenset[_Signature]:
    """The non-empty mechanism signatures of *model*."""
    return frozenset(
        (m.detectors, m.observables)
        for m in model.flattened()
        if m.detectors or m.observables
    )


def _signature_rates(model: ErrorModel) -> dict[_Signature, float]:
    """The merged probability of each non-empty signature of *model*.

    Independent mechanisms with the same signature flip it with probability
    ``p ⊕ q = p + q - 2pq`` (the normal form Stim also uses when it fuses
    them), so two DEMs that split a signature differently compare equal.
    """
    return normal_form(model.flattened())


@dataclass(frozen=True)
class _Reference:
    """What the predicates need from the circuit's reference DEM."""

    num_detectors: int
    num_observables: int
    signatures: frozenset[_Signature]
    rates: dict[_Signature, float]
    options: dict[str, bool]

    @classmethod
    def derive(cls, circuit: stim.Circuit, **options: bool) -> _Reference:
        dem = circuit.detector_error_model(**options)
        model = frontends.from_stim_dem(dem)
        return cls(
            num_detectors=dem.num_detectors,
            num_observables=dem.num_observables,
            signatures=_signatures(model),
            rates=_signature_rates(model),
            options=dict(options),
        )

    def describe(self) -> str:
        return ", ".join(f"{k}={v}" for k, v in self.options.items())


# ---------------------------------------------------------------------------
# Result helpers
# ---------------------------------------------------------------------------


def _truncated(items: list[str], max_shown: int, sep: str) -> str:
    text = sep.join(items[:max_shown])
    if len(items) > max_shown:
        text += f" ... (+{len(items) - max_shown} more)"
    return text


def _format_signature(sig: _Signature) -> str:
    dets, obs = sig
    parts = [*(f"D{d}" for d in sorted(dets)), *(f"L{o}" for o in sorted(obs))]
    return " ".join(parts) if parts else "(empty)"


def _signature_order(sig: _Signature) -> tuple[int, list[int], list[int]]:
    dets, obs = sig
    return (len(dets) + len(obs), sorted(dets), sorted(obs))


# Above this many flattened instructions (circuit) or mechanisms (DEM), the
# predicates are inconclusive: a few-line input with a large REPEAT count
# would otherwise expand without bound. The circuit checks use the same limit.
_MAX_FLATTENED = 1_000_000
_SIZE_LABELS = {
    "circuit_instructions": "circuit instructions",
    "dem_mechanisms": "DEM mechanisms",
    "dem_detectors": "DEM detectors",
}


def _circuit_size(circuit: stim.Circuit) -> int:
    """Flattened instruction count, by arithmetic over the REPEAT blocks."""
    total = 0
    for item in circuit:
        if isinstance(item, stim.CircuitRepeatBlock):
            total += max(1, _circuit_size(item.body_copy())) * item.repeat_count
        else:
            total += 1
    return total


def _dem_size(nodes: Any) -> int:
    """Flattened mechanism count, by arithmetic over the repeat blocks.

    Takes an ``ErrorModel``'s mechanism tree or a ``stim.DetectorErrorModel``.
    """
    total = 0
    for node in nodes:
        if isinstance(node, RepeatBlock):
            total += _dem_size(node.body) * node.count
        elif isinstance(node, stim.DemRepeatBlock):
            total += _dem_size(node.body_copy()) * node.repeat_count
        elif isinstance(node, ErrorMechanism) or (
            isinstance(node, stim.DemInstruction) and node.type == "error"
        ):
            total += 1
    return total


def _not_run(
    name: str,
    status: Literal["skipped", "inconclusive"],
    reason: str,
    severity: Literal["error", "warning"] = "error",
) -> PropertyResult:
    return PropertyResult(
        name=name,
        passed=False,
        severity=severity,
        status=status,
        message=f"{status}: {reason}",
    )


# ---------------------------------------------------------------------------
# Predicates, against a derived reference
# ---------------------------------------------------------------------------


def _index_domain(
    model: ErrorModel, ref: _Reference, max_shown: int, *, equal_counts: bool = False
) -> PropertyResult:
    """Every DEM index lies in the reference ranges; with *equal_counts*
    (``relation_intent='derived'``), the counts must also be equal."""
    detectors = set(model.detectors)
    observables = set(model.observables)
    for mech in model.flattened():
        detectors.update(mech.detectors)
        observables.update(mech.observables)
    bad_dets = sorted(d for d in detectors if not 0 <= d < ref.num_detectors)
    bad_obs = sorted(o for o in observables if not 0 <= o < ref.num_observables)
    ranges = (
        f"num_detectors={ref.num_detectors}, num_observables={ref.num_observables}; "
        f"{ref.describe()}"
    )
    # Counted as Stim counts them: one more than the largest index.
    num_dets = max(detectors) + 1 if detectors else 0
    num_obs = max(observables) + 1 if observables else 0
    if (
        equal_counts
        and not (bad_dets or bad_obs)
        and (num_dets, num_obs) != (ref.num_detectors, ref.num_observables)
    ):
        # A derived DEM that omits detectors or observables the circuit
        # declares (typically ones no noise touches) disagrees with the
        # circuit's sampler on the shape of every shot.
        mismatch = []
        if num_dets != ref.num_detectors:
            mismatch.append(f"{num_dets} detector(s), reference {ref.num_detectors}")
        if num_obs != ref.num_observables:
            mismatch.append(f"{num_obs} observable(s), reference {ref.num_observables}")
        return PropertyResult(
            name=_INDEX_DOMAIN,
            passed=False,
            severity="error",
            message=(
                "Under relation_intent='derived' the DEM must declare as many "
                "detectors and observables as the reference derivation; it "
                f"declares {'; '.join(mismatch)} ({ranges})."
            ),
            counter_example="; ".join(mismatch),
            counter_example_data={
                "num_detectors": num_dets,
                "num_observables": num_obs,
                "ref_num_detectors": ref.num_detectors,
                "ref_num_observables": ref.num_observables,
                "reference_derivation": dict(ref.options),
            },
            hint=(
                "Derive the DEM again from this circuit, or declare "
                "relation_intent='support_faithful' if the counts may differ."
            ),
        )
    if not (bad_dets or bad_obs):
        return PropertyResult(
            name=_INDEX_DOMAIN,
            passed=True,
            severity="error",
            message=(
                "All DEM detector/observable indices lie within reference "
                f"derivation ranges ({ranges})."
            ),
        )
    shown = [*(f"D{d}" for d in bad_dets), *(f"L{o}" for o in bad_obs)]
    return PropertyResult(
        name=_INDEX_DOMAIN,
        passed=False,
        severity="error",
        message=(
            f"DEM references {len(bad_dets)} out-of-range detector(s) and "
            f"{len(bad_obs)} out-of-range observable(s) relative to reference "
            f"derivation ({ranges})."
        ),
        counter_example=_truncated(shown, max_shown, ", "),
        counter_example_data={
            "out_of_range_detectors": bad_dets,
            "out_of_range_observables": bad_obs,
            "ref_num_detectors": ref.num_detectors,
            "ref_num_observables": ref.num_observables,
            "reference_derivation": dict(ref.options),
        },
    )


def _support(
    model: ErrorModel,
    ref: _Reference,
    max_shown: int,
    direction: Literal["justified", "complete"],
) -> PropertyResult:
    """Signatures of the DEM absent from the reference, or the other way round."""
    dem_sigs = _signatures(model)
    if direction == "justified":
        name, key = _JUSTIFIED, "extra"
        checked, one_sided = dem_sigs, dem_sigs - ref.signatures
        side_rates = _signature_rates(model)
        found = "DEM mechanism signature(s) do not occur in the reference derivation"
        ok = "DEM mechanism signature(s) occur in the reference derivation"
    else:
        name, key = _COMPLETE, "missing"
        checked, one_sided = ref.signatures, ref.signatures - dem_sigs
        side_rates = ref.rates
        found = "reference-derivation mechanism signature(s) are missing from the DEM"
        ok = "reference-derivation mechanism signature(s) occur in the DEM"
    floored = sorted(
        (s for s in one_sided if _below_floor(side_rates[s])),
        key=_signature_order,
    )
    diff = one_sided.difference(floored)
    floor_note = (
        f"; {len(floored)} signature(s) on one side only with merged probability "
        f"<= {_UNSHARED_FLOOR:g} are ignored, as they change no distribution: "
        + _truncated([_format_signature(s) for s in floored], max_shown, "; ")
        if floored
        else ""
    )
    if not diff:
        return PropertyResult(
            name=name,
            passed=True,
            severity="error",
            message=(
                f"All {len(checked) - len(floored)} {ok} "
                f"({ref.describe()}){floor_note}."
            ),
        )
    ordered = sorted(diff, key=_signature_order)
    return PropertyResult(
        name=name,
        passed=False,
        severity="error",
        message=f"{len(ordered)} {found} ({ref.describe()}){floor_note}.",
        counter_example=_truncated(
            [_format_signature(s) for s in ordered], max_shown, "; "
        ),
        counter_example_data={
            f"{key}_signatures": [
                {"detectors": sorted(d), "observables": sorted(o)} for d, o in ordered
            ],
            f"{key}_count": len(ordered),
            "ignored_below_floor_count": len(floored),
            "unshared_floor": _UNSHARED_FLOOR,
            "reference_derivation": dict(ref.options),
        },
    )


_ToleranceMode = Literal["absolute", "relative"]


def _check_tolerance(tolerance: object, mode: object) -> None:
    """Reject a tolerance that would make the comparison vacuous or undefined."""
    if mode not in ("absolute", "relative"):
        raise ValueError(
            f"probability_tolerance_mode must be 'absolute' or 'relative' (got {mode!r})"
        )
    if (
        isinstance(tolerance, bool)
        or not isinstance(tolerance, (int, float))
        or not 0 <= tolerance < 1
    ):
        raise ValueError(
            f"probability_tolerance must be a real number in [0, 1) (got {tolerance!r})"
        )


def _relative_threshold(tolerance: float, mode: str) -> float | None:
    """The relative criterion of the absolute mode, or ``None`` when off."""
    if mode == "absolute" and tolerance <= _PROBABILITY_TOLERANCE:
        return _RELATIVE_CAUTION
    return None


def _probability_policy(
    model: ErrorModel,
    ref: _Reference,
    max_shown: int,
    tolerance: float,
    mode: _ToleranceMode,
) -> PropertyResult:
    """Shared signatures have the same merged probability, within *tolerance*.

    Under the absolute mode with *tolerance* at most the default, a shared
    signature whose relative deviation exceeds ``_RELATIVE_CAUTION`` also
    fails, so that a rate bug scaling with ``p`` is not hidden at small ``p``.
    A looser *tolerance* turns that criterion off, and the message says so.
    """
    relative_threshold = _relative_threshold(tolerance, mode)
    rates = _signature_rates(model)
    shared = sorted(set(rates) & set(ref.rates), key=_signature_order)
    unshared = len(unshared_above_floor(rates, ref.rates))
    rule = (
        f"|p - p_ref| <= {tolerance:g}, and |p - p_ref| / max(p, p_ref) <= "
        f"{relative_threshold:g} (no error bound is derived for the relative "
        "criterion)"
        if relative_threshold is not None
        else (
            f"|p - p_ref| <= {tolerance:g} (the relative criterion is off "
            f"because the tolerance is looser than {_PROBABILITY_TOLERANCE:g})"
            if mode == "absolute"
            else f"|p - p_ref| / max(p, p_ref) <= {tolerance:g} (no error bound is "
            "derived for the relative mode)"
        )
    )
    note = (
        f"; {unshared} signature(s) occur on one side only and are reported by "
        "the support predicates"
        if unshared
        else ""
    )
    bad: list[tuple[_Signature, float, float]] = []
    relative_only = 0
    max_relative = 0.0
    for sig in shared:
        p, q = rates[sig], ref.rates[sig]
        if not (math.isfinite(p) and math.isfinite(q)):
            bad.append((sig, p, q))
            continue
        rel = _relative_deviation(p, q)
        if max(p, q) > _UNSHARED_FLOOR:
            max_relative = max(max_relative, rel)
        if mode == "relative":
            if rel > tolerance:
                bad.append((sig, p, q))
        elif abs(p - q) > tolerance:
            bad.append((sig, p, q))
        elif (
            relative_threshold is not None
            and rel > relative_threshold
            and max(p, q) > _UNSHARED_FLOOR
        ):
            bad.append((sig, p, q))
            relative_only += 1
    deviation = f"largest relative deviation {max_relative:.3g}"
    if not bad:
        return PropertyResult(
            name=_PROBABILITY,
            passed=True,
            severity="warning",
            message=(
                f"All {len(shared)} shared mechanism signature(s) have the "
                f"reference's merged probability ({rule}; {deviation}; "
                f"{ref.describe()}){note}."
            ),
        )
    relative_note = (
        f"; {relative_only} of them are within the absolute tolerance but "
        f"exceed the relative deviation {relative_threshold:g}, the signature of "
        "a rate bug proportional to p"
        if relative_only
        else ""
    )
    return PropertyResult(
        name=_PROBABILITY,
        passed=False,
        severity="warning",
        message=(
            f"{len(bad)} of {len(shared)} shared mechanism signature(s) differ "
            f"in merged probability from the reference derivation ({rule}; "
            f"{deviation}; {ref.describe()}){relative_note}{note}."
        ),
        counter_example=_truncated(
            [
                f"{_format_signature(s)}: p={p:.6g}, reference {q:.6g}"
                for s, p, q in bad
            ],
            max_shown,
            "; ",
        ),
        counter_example_data={
            "mismatched_signatures": [
                {
                    "detectors": sorted(s[0]),
                    "observables": sorted(s[1]),
                    "probability": p,
                    "reference_probability": q,
                }
                for s, p, q in bad
            ],
            "mismatched_count": len(bad),
            "relative_only_count": relative_only,
            "shared_count": len(shared),
            "max_relative_deviation": max_relative,
            "tolerance": tolerance,
            "tolerance_mode": mode,
            "relative_caution": relative_threshold,
            "reference_derivation": dict(ref.options),
        },
        hint=(
            "Derive the DEM again from this circuit, or declare "
            "relation_intent='support_faithful' if the probabilities were "
            "refitted on purpose. A DEM printed with fewer significant digits "
            "than Stim can exceed the relative deviation from rounding alone: "
            "compare with probability_tolerance_mode='relative' and a looser "
            "tolerance to tell rounding from a rate bug."
        ),
    )


# ---------------------------------------------------------------------------
# Public predicates (each derives its own reference)
# ---------------------------------------------------------------------------


def relation_index_domain(
    circuit: stim.Circuit,
    model: ErrorModel,
    *,
    decompose_errors: bool = False,
    approximate_disjoint_errors: bool = True,
    flatten_loops: bool = True,
    max_shown: int = _MAX_SHOWN,
) -> PropertyResult:
    """Every detector and observable index of *model* exists in the reference DEM."""
    ref = _Reference.derive(
        circuit,
        decompose_errors=decompose_errors,
        approximate_disjoint_errors=approximate_disjoint_errors,
        flatten_loops=flatten_loops,
    )
    return _index_domain(model, ref, max_shown)


def relation_justified_support(
    circuit: stim.Circuit,
    model: ErrorModel,
    *,
    decompose_errors: bool = False,
    approximate_disjoint_errors: bool = True,
    flatten_loops: bool = True,
    max_shown: int = _MAX_SHOWN,
) -> PropertyResult:
    """Every mechanism signature of *model* occurs in the reference DEM."""
    ref = _Reference.derive(
        circuit,
        decompose_errors=decompose_errors,
        approximate_disjoint_errors=approximate_disjoint_errors,
        flatten_loops=flatten_loops,
    )
    return _support(model, ref, max_shown, "justified")


def relation_complete_support(
    circuit: stim.Circuit,
    model: ErrorModel,
    *,
    decompose_errors: bool = False,
    approximate_disjoint_errors: bool = True,
    flatten_loops: bool = True,
    max_shown: int = _MAX_SHOWN,
) -> PropertyResult:
    """Every mechanism signature of the reference DEM occurs in *model*."""
    ref = _Reference.derive(
        circuit,
        decompose_errors=decompose_errors,
        approximate_disjoint_errors=approximate_disjoint_errors,
        flatten_loops=flatten_loops,
    )
    return _support(model, ref, max_shown, "complete")


def relation_probability_policy(
    circuit: stim.Circuit,
    model: ErrorModel,
    *,
    decompose_errors: bool = False,
    approximate_disjoint_errors: bool = True,
    flatten_loops: bool = True,
    max_shown: int = _MAX_SHOWN,
    probability_tolerance: float = _PROBABILITY_TOLERANCE,
    probability_tolerance_mode: _ToleranceMode = "absolute",
) -> PropertyResult:
    """Every signature *model* shares with the reference DEM has its merged probability.

    Same-signature mechanisms are merged on each side (``p ⊕ q``) before the
    comparison; signatures on one side only are left to the support
    predicates. ``warning``: this states derivation, not a defect.
    """
    _check_tolerance(probability_tolerance, probability_tolerance_mode)
    ref = _Reference.derive(
        circuit,
        decompose_errors=decompose_errors,
        approximate_disjoint_errors=approximate_disjoint_errors,
        flatten_loops=flatten_loops,
    )
    return _probability_policy(
        model, ref, max_shown, probability_tolerance, probability_tolerance_mode
    )


RELATION_PREDICATES: dict[str, RelationPredicateFn] = {
    _INDEX_DOMAIN: relation_index_domain,
    _JUSTIFIED: relation_justified_support,
    _COMPLETE: relation_complete_support,
    _PROBABILITY: relation_probability_policy,
}


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def relate(
    dem: str | Path | stim.DetectorErrorModel | ErrorModel,
    circuit: str | Path | stim.Circuit,
    *,
    context: Mapping[str, Any] | ContextSchema | None = None,
    decompose_errors: bool = False,
    approximate_disjoint_errors: bool = True,
    flatten_loops: bool = True,
    max_shown: int = _MAX_SHOWN,
    probability_tolerance: float = _PROBABILITY_TOLERANCE,
    probability_tolerance_mode: _ToleranceMode = "absolute",
) -> Report:
    """Compare *dem* with the reference DEM derived from *circuit*.

    The ``relation_intent`` context key decides what runs:

    - not declared: every predicate is ``inconclusive``;
    - ``derived``: all four predicates run; ``relation_index_domain`` also
      requires the DEM to declare as many detectors and observables as the
      reference, and ``relation_probability_policy`` compares the merged
      probability of every shared signature (absolute tolerance
      ``probability_tolerance``, default ``1e-6``; while the tolerance is at
      most that default, a relative deviation ``|p - p'| / max(p, p')`` above
      ``1e-6`` also fails, and a looser tolerance turns that off;
      ``probability_tolerance_mode='relative'`` compares only the relative
      deviation, at ``probability_tolerance``);
    - ``support_faithful`` (probabilities may be refitted): the three support
      predicates run, ``relation_probability_policy`` is ``skipped``;
    - ``extended`` (the DEM may add mechanisms): ``relation_justified_support``
      and ``relation_probability_policy`` are ``skipped``.

    Without ``relation_intent`` the support predicates are ``inconclusive`` and
    ``relation_probability_policy`` (a ``warning``) is ``skipped``. When
    ``relation_index_domain`` fails, the DEM and the reference do not share an
    index space, so the other predicates are ``inconclusive``.

    A signature present on one side only whose merged probability is at most
    ``1e-15`` changes no distribution: the support predicates list it in their
    message and ``ignored_below_floor_count`` and never fail on it. A negative
    or ``NaN`` rate is never ignored.

    Decomposition hints (``^``) are never compared, so a DEM whose ``^``
    components differ from the reference can pass; ``diagnostics["relation"]``
    says so, and says whether probabilities were compared.
    ``decompose_errors`` only decides whether Stim must be able to decompose
    the reference.

    Every predicate is ``inconclusive`` when the flattened circuit has more
    than 1,000,000 instructions, or the flattened DEM more than 1,000,000
    mechanisms or detectors.
    """
    ctx = parse_context(context, strict=True)
    _check_tolerance(probability_tolerance, probability_tolerance_mode)
    raw = _read_dem(dem)
    real_circuit = _load_circuit(circuit)
    intent = ctx.relation_intent
    if isinstance(raw, ErrorModel):
        num_mechanisms = _dem_size(raw.error_mechanisms)
        num_detectors = len(raw.detectors)
    else:
        num_mechanisms = _dem_size(raw)
        num_detectors = raw.num_detectors
    sizes = {
        "circuit_instructions": _circuit_size(real_circuit),
        "dem_mechanisms": num_mechanisms,
        "dem_detectors": num_detectors,
    }
    too_large = {k: v for k, v in sizes.items() if v > _MAX_FLATTENED}
    ref: _Reference | None = None
    model: ErrorModel | None = None
    derive_error: str | None = None
    if not too_large:
        model = raw if isinstance(raw, ErrorModel) else frontends.from_stim_dem(raw)
        try:
            ref = _Reference.derive(
                real_circuit,
                decompose_errors=decompose_errors,
                approximate_disjoint_errors=approximate_disjoint_errors,
                flatten_loops=flatten_loops,
            )
        except ValueError as exc:
            # Only a failed decomposition is inconclusive: the circuit lowers
            # without it, so Stim could not satisfy the requested option. Any
            # other failure (e.g. non-deterministic detectors) means the
            # circuit has no reference DEM at all, and is raised.
            if not decompose_errors:
                raise
            try:
                _Reference.derive(
                    real_circuit,
                    decompose_errors=False,
                    approximate_disjoint_errors=approximate_disjoint_errors,
                    flatten_loops=flatten_loops,
                )
            except ValueError:
                raise exc from None
            derive_error = str(exc)

    if derive_error is not None:
        first_line = (
            derive_error.splitlines()[0] if derive_error else "derivation failed"
        )
        hint = (
            " Pass decompose_errors=False (or --no-decompose-errors) for "
            "non-graphlike circuits; relate does not compare ^ hints."
            if decompose_errors
            else ""
        )
        reason = (
            "could not derive reference DEM from circuit: "
            f"{first_line.rstrip('.')}.{hint}"
        )
        results = [
            _not_run(
                name,
                "inconclusive",
                reason,
                "warning" if name == _PROBABILITY else "error",
            )
            for name in RELATION_PREDICATES
        ]
    elif ref is None or model is None:
        reason = (
            "input too large to relate: "
            + ", ".join(
                f"{v:,} flattened {_SIZE_LABELS[k]}" for k, v in too_large.items()
            )
            + f" (limit {_MAX_FLATTENED:,})"
        )
        results = [
            _not_run(
                name,
                "inconclusive",
                reason,
                "warning" if name == _PROBABILITY else "error",
            )
            for name in RELATION_PREDICATES
        ]
    elif intent is None:
        reason = (
            "missing required context 'relation_intent' "
            "(declare 'derived', 'support_faithful', or 'extended')"
        )
        results = [
            _not_run(name, "inconclusive", reason)
            for name in RELATION_PREDICATES
            if name != _PROBABILITY
        ]
        results.append(
            _not_run(
                _PROBABILITY,
                "skipped",
                f"{_PROBABILITY} runs only under relation_intent='derived' "
                "(no intent declared)",
                "warning",
            )
        )
    else:
        index_domain = _index_domain(
            model, ref, max_shown, equal_counts=intent == "derived"
        )
        incompatible = (
            "reference derivation incompatible (relation_index_domain failed)"
        )
        if intent == "extended":
            justified = _not_run(
                _JUSTIFIED,
                "skipped",
                f"{_JUSTIFIED} is out of scope under relation_intent='extended'",
            )
        elif not index_domain.passed:
            justified = _not_run(_JUSTIFIED, "inconclusive", incompatible)
        else:
            justified = _support(model, ref, max_shown, "justified")
        if index_domain.passed:
            complete = _support(model, ref, max_shown, "complete")
        else:
            complete = _not_run(_COMPLETE, "inconclusive", incompatible)
        if intent != "derived":
            probability = _not_run(
                _PROBABILITY,
                "skipped",
                f"{_PROBABILITY} runs only under relation_intent='derived' "
                f"(declared {intent!r}: probabilities may differ)",
                "warning",
            )
        elif not index_domain.passed:
            probability = _not_run(
                _PROBABILITY, "inconclusive", incompatible, "warning"
            )
        else:
            probability = _probability_policy(
                model,
                ref,
                max_shown,
                probability_tolerance,
                probability_tolerance_mode,
            )
        results = [index_domain, justified, complete, probability]

    return Report(
        results=results,
        num_detectors=num_detectors,
        num_observables=(
            len(model.observables)
            if model is not None
            else (
                len(raw.observables)
                if isinstance(raw, ErrorModel)
                else raw.num_observables
            )
        ),
        num_error_mechanisms=num_mechanisms,
        unknown_instructions=list(model.unknown_instructions) if model else [],
        context=ctx.to_dict(),
        layer="relation",
        diagnostics={
            "reference_derivation": (
                dict(ref.options)
                if ref is not None
                else (
                    {
                        "error": (
                            derive_error.splitlines()[0]
                            if derive_error
                            else "derivation failed"
                        ),
                        "decompose_errors": decompose_errors,
                        "approximate_disjoint_errors": approximate_disjoint_errors,
                        "flatten_loops": flatten_loops,
                    }
                    if derive_error is not None
                    else {"not_derived": sizes}
                )
            ),
            "relation": _relation_diagnostics(
                probabilities_compared=any(
                    r.name == _PROBABILITY and r.status == "verdict" for r in results
                ),
                tolerance=probability_tolerance,
                mode=probability_tolerance_mode,
            ),
        },
    )


def _relation_diagnostics(
    *, probabilities_compared: bool, tolerance: float, mode: str
) -> dict[str, object]:
    """``diagnostics["relation"]``: what the relation predicates compared."""
    if probabilities_compared:
        reason = (
            "merged probabilities of shared signatures compared "
            f"({mode} tolerance {tolerance:g}"
            + (
                f", and relative deviation at most {threshold:g}"
                if (threshold := _relative_threshold(tolerance, mode)) is not None
                else ""
            )
            + "); signatures on one side only with merged probability <= "
            f"{_UNSHARED_FLOOR:g} are ignored by the support predicates; "
            "decomposition hints (^) are not compared"
        )
        return {
            "probabilities_compared": True,
            "decomposition_compared": False,
            "probability_tolerance": tolerance,
            "probability_tolerance_mode": mode,
            "reason": reason,
        }
    return {
        "probabilities_compared": False,
        "decomposition_compared": False,
        "reason": (
            "probabilities are compared only under relation_intent='derived'; "
            "decomposition hints (^) are never compared; the predicates that "
            "ran compare index ranges and merged mechanism supports only"
        ),
    }


__all__ = [
    "RELATION_PREDICATES",
    "RelationPredicateFn",
    "relate",
    "relation_complete_support",
    "relation_index_domain",
    "relation_justified_support",
    "relation_probability_policy",
]
