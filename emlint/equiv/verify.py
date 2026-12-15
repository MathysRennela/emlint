"""Two-model comparison of a DEM against its rewritten or exported form.

``verify_rewrite`` gathers both models by symptom class (the set of
detectors and observables a mechanism flips) and compares them.
``verify_with_alignment`` retries that comparison under a declared family of
relabelings (:class:`Alignment`).

Neither is a single-model check, nor a circuit-against-DEM comparison (the
scope of ``emlint relate``).

Attribution: both implement the DEMVal method of
J. Luo and Y. Suzuki, "A Testing Method for Detector Error Models in
Quantum Error Correction Compilers", arXiv:2611.20501 (2026), §4.2:
``verify_rewrite`` is its differential oracle (Algorithm 1: gather by symptom
class, ignore unshared classes at or below ``1e-15``, report the unshared-class
count ``u`` and the largest relative deviation ``delta``), and
``verify_with_alignment`` is its ``AlignLabels`` step. This implementation also
requires equal declared detector and observable sets and equal coordinate
maps, and uses one relative tolerance (default ``1e-9``) where the paper uses
a tolerance per tool.

Relation to :func:`emlint.equiv.robust.compare_declared`
---------------------------------------------------------
Both compare XOR-folded rates per symptom class after an optional declared
relabeling. They are kept apart because they answer different questions:

- ``verify_rewrite`` uses a *relative* tolerance, accepts probabilities in
  ``[0, 1]``, and also compares the detector coordinate maps;
- ``compare_declared`` uses an *absolute* tolerance on the normal form,
  refuses probabilities outside ``[0, 1/2)``, and reports a proved bound on
  any fixed decoder's logical error rate.

On 72 mutated stim DEM pairs (surface, repetition, colour; d = 3, 5;
decomposed or not; scale, drop, split, reorder, tiny-perturbation, flatten)
``verify_rewrite`` and ``compare_declared(tolerance=1e-9)`` gave the same
verdict on all 72.

:class:`Alignment` stays separate from :class:`TermAlignment`: its
``observable_stabilizers`` change of representative is not a relabeling, so it
is outside what ``compare_declared``'s bound covers.
"""

from __future__ import annotations

import dataclasses
import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from emlint.checks._common import _MAX_SHOWN
from emlint.model import ErrorModel
from emlint.normal_form import FLOOR, Key, normal_form, relative_deviation
from emlint.report import PropertyResult
from emlint.checks._common import _format_mech
from emlint.equiv.alignment import _is_index, _validate_map

# Unshared symptom classes whose gathered probability is at most this are
# treated as rounding noise, not structure. The cutoff, the fold and the deviation are the shared
# ones of ``emlint/normal_form.py``.
_EPSILON = FLOOR


def _gather_rates(model: ErrorModel) -> dict[Key, float]:
    """Fold mechanisms by symptom class into the canonical gathered form.

    Mechanisms that flip nothing the experiment can observe (the empty
    symptom class) are dropped: they do not constrain the rewrite.
    """
    return normal_form(model.flattened())


def verify_rewrite(
    original: ErrorModel,
    rewritten: ErrorModel,
    tolerance: float = 1e-9,
    max_shown: int = _MAX_SHOWN,
) -> PropertyResult:
    """Compare a DEM against its rewritten/exported form for consistency.

    Both models are gathered into symptom-class maps, and the comparison
    reports the unshared classes and the largest relative rate deviation.
    (Rebuilding a reference DEM from a circuit first is the job of
    ``emlint relate``.) The comparison is symmetric -- it reports that the testing scope contains a defect without
    identifying which model is wrong -- so failures are ``warning`` severity.

    Checks, in order: detector set, observable set, detector coordinate map,
    then symptom-class rate agreement within ``tolerance``.

    Assumptions and scope:

    - Mechanisms fire independently across shots: gathering folds each
      symptom class's rates with x ⊕ y = x + y - 2xy.
    - Label conventions must already agree: a different detector/observable
      indexing is reported as a set mismatch. ``verify_with_alignment`` retries
      under declared relabelings.
    - The empty symptom class (mechanisms flipping nothing observable) is
      dropped, and unshared classes with gathered probability at most 1e-15
      are ignored as rounding noise.

        Property: gather(original) and gather(rewritten) have equal domains,
        and on every shared class s,
        abs(M(s) - R(s)) / max(M(s), R(s)) <= tolerance.
    """
    if (
        isinstance(tolerance, bool)
        or not isinstance(tolerance, (int, float))
        or not math.isfinite(tolerance)
        or tolerance < 0
    ):
        return PropertyResult(
            name="verify_rewrite",
            passed=False,
            severity="warning",
            status="skipped",
            message="skipped: tolerance must be a finite non-negative number.",
            counter_example=f"invalid tolerance: {tolerance!r}",
            counter_example_data={"tolerance": tolerance},
        )

    # detector sets
    orig_dets = set(original.detectors) | {
        d for m in original.flattened() for d in m.detectors
    }
    new_dets = set(rewritten.detectors) | {
        d for m in rewritten.flattened() for d in m.detectors
    }
    if orig_dets != new_dets:
        missing = sorted(orig_dets - new_dets)
        extra = sorted(new_dets - orig_dets)
        return PropertyResult(
            name="verify_rewrite",
            passed=False,
            severity="warning",
            message="detector set not preserved by rewrite.",
            counter_example=f"missing={missing[:max_shown]}, extra={extra[:max_shown]}",
            counter_example_data={"missing": missing, "extra": extra},
        )

    # observable sets
    orig_obs = set(original.observables) | {
        o for m in original.flattened() for o in m.observables
    }
    new_obs = set(rewritten.observables) | {
        o for m in rewritten.flattened() for o in m.observables
    }
    if orig_obs != new_obs:
        missing = sorted(orig_obs - new_obs)
        extra = sorted(new_obs - orig_obs)
        return PropertyResult(
            name="verify_rewrite",
            passed=False,
            severity="warning",
            message="observable set not preserved by rewrite.",
            counter_example=f"missing={missing[:max_shown]}, extra={extra[:max_shown]}",
            counter_example_data={"missing": missing, "extra": extra},
        )

    # coordinate maps (a dropped or altered map is a mismatch, never a
    # silent pass)
    orig_coords = dict(getattr(original, "detector_coords", None) or {})
    new_coords = dict(getattr(rewritten, "detector_coords", None) or {})
    if orig_coords != new_coords:
        return PropertyResult(
            name="verify_rewrite",
            passed=False,
            severity="warning",
            message="detector coordinate map not preserved by rewrite.",
            counter_example="coordinate map differs",
            counter_example_data={
                "original": orig_coords,
                "rewritten": new_coords,
            },
        )

    for side, model in (("original", original), ("rewritten", rewritten)):
        for m in model.flattened():
            if (
                isinstance(m.probability, bool)
                or not isinstance(m.probability, (int, float))
                or not math.isfinite(m.probability)
                or m.probability < 0
                or m.probability > 1
            ):
                return PropertyResult(
                    name="verify_rewrite",
                    passed=False,
                    severity="warning",
                    status="inconclusive",
                    message=(
                        "inconclusive: mechanism probability must be a finite "
                        "number in [0, 1]."
                    ),
                    counter_example=f"bad probability in {side}: {_format_mech(m)}",
                    counter_example_data={
                        "side": side,
                        "mechanism": _format_mech(m),
                    },
                )

    # rate agreement by symptom class
    orig_rates = _gather_rates(original)
    new_rates = _gather_rates(rewritten)

    shared = set(orig_rates) & set(new_rates)
    unshared = sorted(
        (
            key
            for key in set(orig_rates) ^ set(new_rates)
            if max(orig_rates.get(key, 0.0), new_rates.get(key, 0.0)) > _EPSILON
        ),
        key=lambda k: (sorted(k[0]), sorted(k[1])),
    )
    bad: list[tuple[Key, float, float]] = []
    for key in shared:
        r1 = orig_rates[key]
        r2 = new_rates[key]
        if max(r1, r2) <= _EPSILON:
            continue
        if relative_deviation(r1, r2) > tolerance:
            bad.append((key, r1, r2))
    bad.sort(
        key=lambda item: (
            -relative_deviation(item[1], item[2]),
            sorted(item[0][0]),
            sorted(item[0][1]),
        )
    )

    if not unshared and not bad:
        return PropertyResult(
            name="verify_rewrite",
            passed=True,
            severity="warning",
            message=(
                f"Rewrite preserved detectors, observables, coordinates, and "
                f"{len(orig_rates)} symptom-class rate(s) within tolerance "
                f"{tolerance:g}."
            ),
        )

    lines = []
    for key in unshared[:max_shown]:
        dets, obs = key
        rate = orig_rates.get(key, new_rates.get(key, 0.0))
        side = "original" if key in orig_rates else "rewritten"
        lines.append(f"D{sorted(dets)} L{sorted(obs)}: only in {side} ({rate:.4g})")
    remaining = max_shown - min(len(unshared), max_shown)
    for key, r1, r2 in bad[: max(remaining, 0)]:
        dets, obs = key
        lines.append(f"D{sorted(dets)} L{sorted(obs)}: {r1:.4g} vs {r2:.4g}")
    total = len(unshared) + len(bad)
    if total > max_shown:
        lines.append(f"(and {total - max_shown} more)")

    return PropertyResult(
        name="verify_rewrite",
        passed=False,
        severity="warning",
        message=(
            f"{len(unshared)} symptom class(es) present in only one model and "
            f"{len(bad)} shared class(es) deviate after rewrite."
        ),
        counter_example="; ".join(lines),
        counter_example_data={
            "unshared": [
                {"detectors": sorted(dets), "observables": sorted(obs)}
                for dets, obs in unshared
            ],
            "bad": [
                {
                    "detectors": sorted(dets),
                    "observables": sorted(obs),
                    "original": r1,
                    "rewritten": r2,
                }
                for (dets, obs), r1, r2 in bad
            ],
            "tolerance": tolerance,
            "epsilon": _EPSILON,
        },
    )


@dataclass(frozen=True)
class Alignment:
    """One declared relabeling of the rewritten model's indices.

    ``detectors`` / ``observables`` map old indices to new ones. Both are
    partial maps: omitted indices keep their labels. ``observable_stabilizers``
    maps an observable to the detector set whose parity is XORed into it
    (the change-of-representative transformation); it is applied *before* the
    observable permutation. A representative change alters which detector
    parity defines ``L_o``, not the observable's index, so a model that also
    uses a different observable index needs an entry in ``observables`` too.
    ``label`` is recorded in the result so a caller can tell which alignment
    made the comparison consistent.

    Callers declare the candidates; no permutation search is attempted
    (comparison under fixed indices is quasilinear, while searching for an
    unknown relabelling is as hard as graph isomorphism). A map must be injective and must
    not collide with an untouched label; a malformed declaration raises
    ``TypeError`` or ``ValueError`` rather than producing a warning verdict.

    A change of representative is semantics-preserving only when the
    detectors of the stabiliser are deterministic in the noiseless circuit.
    That cannot be checked from the DEM alone and is the caller's
    responsibility.
    """

    detectors: Mapping[int, int] = field(default_factory=dict)
    observables: Mapping[int, int] = field(default_factory=dict)
    observable_stabilizers: Mapping[int, frozenset[int]] = field(default_factory=dict)
    label: str = "identity"


def _validate_alignment(alignment: Alignment, model: ErrorModel) -> None:
    if not isinstance(alignment, Alignment):
        raise TypeError("alignments must contain Alignment values")
    _validate_map("detector map", alignment.detectors, set(model.detectors))
    _validate_map("observable map", alignment.observables, set(model.observables))
    if not isinstance(alignment.observable_stabilizers, Mapping):
        raise TypeError("observable_stabilizers must be a mapping")
    for obs, stabiliser in alignment.observable_stabilizers.items():
        if not _is_index(obs):
            raise TypeError("observable_stabilizers keys must be integers")
        if obs not in model.observables:
            raise ValueError(f"observable {obs} is not declared by the model")
        if not isinstance(stabiliser, frozenset) or not all(
            _is_index(d) for d in stabiliser
        ):
            raise TypeError("a stabiliser must be a frozenset of detector indices")
        unknown = stabiliser - set(model.detectors)
        if unknown:
            raise ValueError(
                f"stabiliser for L{obs} uses undeclared detector(s) "
                f"{sorted(unknown)}"
            )


def align_model(model: ErrorModel, alignment: Alignment) -> ErrorModel:
    """Return a copy of ``model`` with ``alignment`` applied to its labels.

    Repeat blocks are expanded first: the wrapper compares flattened symptom
    classes, so an alignment on absolute detector indices is well-defined even
    for models that carry ``RepeatBlock`` structure.
    """
    _validate_alignment(alignment, model)
    det_map = dict(alignment.detectors)
    obs_map = dict(alignment.observables)
    stabs = dict(alignment.observable_stabilizers)

    mechanisms = []
    for mech in model.flattened():
        observables = set(mech.observables)
        for obs, stabiliser in stabs.items():
            if len(mech.detectors & stabiliser) % 2 == 1:
                if obs in observables:
                    observables.discard(obs)
                else:
                    observables.add(obs)
        mechanisms.append(
            dataclasses.replace(
                mech,
                detectors=frozenset(det_map.get(d, d) for d in mech.detectors),
                observables=frozenset(obs_map.get(o, o) for o in observables),
                decomposition_hints=tuple(
                    (
                        frozenset(det_map.get(d, d) for d in dets),
                        frozenset(obs_map.get(o, o) for o in obs),
                    )
                    for dets, obs in mech.decomposition_hints
                ),
            )
        )

    replacements: dict[str, object] = {
        "detectors": {det_map.get(d, d) for d in model.detectors},
        "observables": {obs_map.get(o, o) for o in model.observables},
        "error_mechanisms": mechanisms,
        "detector_coords": {
            det_map.get(d, d): coords
            for d, coords in (model.detector_coords or {}).items()
        },
    }
    if model.expected_detector_ids is not None:
        replacements["expected_detector_ids"] = frozenset(
            det_map.get(d, d) for d in model.expected_detector_ids
        )
    return dataclasses.replace(model, **replacements)


def _score(result: PropertyResult) -> tuple[int, int, int, float]:
    """Rank failures: verdicts first, then fewest structural differences."""
    data = result.counter_example_data or {}
    unshared = len(data.get("unshared", ()))
    sets = len(data.get("missing", ())) + len(data.get("extra", ()))
    coords = 1 if isinstance(data.get("original"), dict) else 0
    structural = unshared + sets + coords
    bad = data.get("bad", ())
    deviation = 0.0
    for entry in bad:
        left = float(entry.get("original", 0.0))
        right = float(entry.get("rewritten", 0.0))
        scale = max(abs(left), abs(right))
        if scale:
            deviation = max(deviation, abs(left - right) / scale)
    return (
        0 if result.status == "verdict" else 1,
        structural,
        len(bad),
        deviation,
    )


def _with_alignment_label(
    result: PropertyResult, alignment: Alignment, index: int
) -> PropertyResult:
    data = dict(result.counter_example_data or {})
    data["alignment"] = alignment.label
    data["alignment_index"] = index
    return dataclasses.replace(
        result,
        name="verify_with_alignment",
        counter_example_data=data,
    )


def verify_with_alignment(
    original: ErrorModel,
    rewritten: ErrorModel,
    alignments: Iterable[Alignment] = (),
    tolerance: float = 1e-9,
    max_shown: int = _MAX_SHOWN,
) -> PropertyResult:
    """Compare two models under a declared family of label alignments.

    The identity alignment is always tried first, so passing an empty family
    is equivalent to calling ``verify_rewrite`` directly. A candidate that
    makes the models consistent yields a passing result naming that candidate;
    when none passes, the best (fewest structural differences, then fewest
    deviating rates) failure is returned with the same metadata. The verdict
    remains a symmetric ``warning``: a mismatch says the two models differ,
    not which one is wrong.
    """
    candidates: list[Alignment] = [Alignment()] + list(alignments)
    # Validate every declaration before trying any candidate: otherwise an
    # early identity pass could hide a malformed alignment from the caller.
    for alignment in candidates:
        _validate_alignment(alignment, rewritten)
    for index, alignment in enumerate(candidates):
        # Validation happens per candidate inside align_model; the identity is
        # validated too so a malformed model cannot slip through silently.
        aligned = align_model(rewritten, alignment)
        result = verify_rewrite(
            original, aligned, tolerance=tolerance, max_shown=max_shown
        )
        if result.passed:
            return _with_alignment_label(result, alignment, index)
        if index == 0:
            best, best_index, best_alignment = result, index, alignment
        elif _score(result) < _score(best):
            best, best_index, best_alignment = result, index, alignment
    return _with_alignment_label(best, best_alignment, best_index)


__all__ = [
    "Alignment",
    "align_model",
    "verify_rewrite",
    "verify_with_alignment",
]
