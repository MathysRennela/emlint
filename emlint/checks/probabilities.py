"""Probability checks: are the mechanism probabilities plausible?

A probability check reads the ``p`` of each error mechanism, alone or summed
over the mechanisms that touch one detector, and ignores the structure of the
targets beyond that:

- ``probability_bounds``: every probability is finite and in (0, 1].
- ``high_probability_mechanisms``: no probability exceeds a threshold. Its
  ``coin_flip`` finding flags mechanisms at p = 0.5 that trigger detectors but
  flip no observable, and its ``load`` finding, run when ``max_load`` is
  declared, sums the probabilities seen by each detector.

``gauge_detectors`` and ``aggregate_noise_load`` are deprecated aliases that
run one finding of ``high_probability_mechanisms``.
"""

from __future__ import annotations

import math
from collections import Counter

from emlint.model import ErrorMechanism, ErrorModel
from emlint.report import CheckFn, PropertyResult
from emlint.checks._common import (
    _MAX_SHOWN,
    _det_label,
    _format_mech,
    _require_max_shown,
    _xor_fold,
)
from emlint.checks._repeat import _iter_repeat_templates, _template_multiplicity


def _prob_label(p: float) -> tuple[str, str]:
    """Return (summary_tag, counter_example_hint) for an out-of-range probability."""
    if math.isnan(p):
        return "p = NaN", "NaN probability"
    if not math.isfinite(p):
        return "p = ±inf", "infinite probability"
    if p < 0.0:
        return "p < 0", "negative probability"
    if p == 0.0:
        return "p = 0", "zero probability"
    return "p > 1", "probability above 1"


def check_probability_bounds(
    model: ErrorModel, max_shown: int = _MAX_SHOWN
) -> PropertyResult:
    """Verify every error mechanism has a finite probability in (0, 1].

    Metric moved: calibration error, logical error rate p_L

        Probabilities above 0.5 are not flagged here; they are handled by the
        separate warning-only check ``high_probability_mechanisms``.

        p = 0 is a no-op that should be pruned from the DEM.
        p < 0, p = NaN or p = ±inf indicates a genuine error upstream. On compiler
        output the culprit is the compiler; on syndrome-learned DEMs these values
        are documented estimator outputs (partial hyperedge subtraction, negative
        moment radicands, vanishing denominators — Takou & Brown,
        arXiv:2510.23797, Eqs. 1, 2, 4), so on such input the finding names an
        estimator bug instead.

        p > 0.5 is anomalous: for a physical single-fault channel the lower-probability
        branch should be used instead (p → 1−p), though valid use-cases such as
        conditioned or adversarial models may legitimately exceed 0.5. The attenuation
        formalism gives a second reason to flag it: a = −ln(1−2p) is undefined at
        p ≥ 0.5, so such a mechanism falls outside the estimable model class of
        Blume-Kohout & Young (arXiv:2504.14643).

        Severity: "error" — every remaining violation is unphysical (NaN, ±inf,
        ≤ 0, or a finite p > 1). The verdict is monotone in p: [0, 1) outside
        zero passes, p = 1 warns, everything else is an error. Probabilities
        with 0.5 < p < 1 are not flagged here; they belong to the warning-only
        check ``high_probability_mechanisms``.

        **p = 1 (deterministic flip)** is a ``warning`` sub-finding
        (``deterministic``): the mechanism always
        fires, so it is not noise but a fixed flip of its detectors and
        observables. Alone it makes the result a ``warning``; next to an
        out-of-range probability the result stays ``error`` and lists both.

        **Shift-invariance.** The predicate reads only the mechanism probability, which
        a repeat never changes, so the check evaluates one template per mechanism
        position (``_iter_repeat_templates``) and reports shifted witnesses with the
        instance count.

        Property: ∀m ∈ mechanisms, 0 < p(m) ≤ 1 (finite), error; p(m) ≠ 1,
        warning; p > 0.5 is a separate check.
    """
    _require_max_shown(max_shown)
    deterministic_templates = [
        template
        for template in _iter_repeat_templates(model)
        if template.mechanism.probability == 1.0
    ]
    deterministic = [
        template.mechanism.shifted(template.absolute_start)
        for template in deterministic_templates
    ]
    deterministic_instances = sum(
        _template_multiplicity(t) for t in deterministic_templates
    )
    deterministic_data: dict[str, object] = (
        {
            "cause": "deterministic_probability",
            "deterministic_mechanisms": [_format_mech(m) for m in deterministic],
            "deterministic_instance_count": deterministic_instances,
        }
        if deterministic
        else {}
    )
    violating_templates = [
        template
        for template in _iter_repeat_templates(model)
        if math.isnan(template.mechanism.probability)
        or math.isinf(template.mechanism.probability)
        or template.mechanism.probability <= 0.0
        or template.mechanism.probability > 1.0
    ]
    if violating_templates:
        violations = [
            template.mechanism.shifted(template.absolute_start)
            for template in violating_templates
        ]
        lines: list[str] = []
        tag_counts: Counter[str] = Counter()
        for template, mech in zip(violating_templates, violations):
            p = mech.probability
            tag, hint = _prob_label(p)
            tag_counts[tag] += _template_multiplicity(template)
            if len(lines) < max_shown:
                target_parts = [f"D{d}" for d in sorted(mech.detectors)] + [
                    f"L{o}" for o in sorted(mech.observables)
                ]
                targets = (" " + " ".join(target_parts)) if target_parts else ""
                lines.append(f"error({p}){targets} — {hint}")
        counter = "; ".join(lines)
        if len(violations) > max_shown:
            counter += f" (and {len(violations) - max_shown} more)"
        if deterministic:
            # The p = 1 sub-finding stays visible next to the error.
            counter += "; p = 1: " + "; ".join(
                f"{_format_mech(m)} — deterministic flip"
                for m in deterministic[:max_shown]
            )
            if len(deterministic) > max_shown:
                counter += f" (and {len(deterministic) - max_shown} more)"
        total_instances = sum(tag_counts.values())
        parts = [f"{n} with {tag}" for tag, n in tag_counts.items()]
        also = (
            f" Also {deterministic_instances} instance(s) with p = 1 "
            "(deterministic flip; warning sub-finding)."
            if deterministic
            else ""
        )
        if set(tag_counts) == {"p = 0"}:
            why = (
                " A p = 0 mechanism can never fire, so it adds no information, and "
                "decoders that weight edges by log((1-p)/p) get an infinite weight."
            )
            fix = (
                "Hypothesis: a noise parameter was not substituted; restore the "
                "probability the producer intended, or remove the instruction."
            )
        else:
            why = (
                " Such a value is not a probability, so sampling and decoder edge "
                "weights log((1-p)/p) are undefined or wrong."
            )
            fix = (
                "Hypothesis: the producer (compiler, estimator or merge script) "
                "computed the value wrongly; trace the listed mechanisms back to it "
                "and fix the value there"
                + (", and remove p = 0 instructions." if "p = 0" in tag_counts else ".")
            )

        return PropertyResult(
            name="probability_bounds",
            passed=False,
            severity="error",
            message=(
                f"Found {total_instances} error mechanism instance(s) across "
                f"{len(violations)} distinct location(s) with out-of-range "
                f"probability ({', '.join(parts)}).{why}{also}"
            ),
            counter_example=counter,
            hint=fix,
            counter_example_data={
                **deterministic_data,
                "cause": "out_of_range_probability",
                "mechanisms": [_format_mech(m) for m in violations],
                "instance_count": total_instances,
            },
        )

    if deterministic:
        shown = "; ".join(
            f"{_format_mech(m)} — deterministic flip" for m in deterministic[:max_shown]
        )
        if len(deterministic) > max_shown:
            shown += f" (and {len(deterministic) - max_shown} more)"
        return PropertyResult(
            name="probability_bounds",
            passed=False,
            severity="warning",
            message=(
                f"Found {deterministic_instances} error mechanism instance(s) across "
                f"{len(deterministic)} distinct location(s) with p = 1: each always "
                "fires, a fixed flip rather than noise."
            ),
            counter_example=shown,
            hint=(
                "Hypothesis: the flip belongs to the reference frame, or "
                "probabilities were summed instead of XOR-combined when sub-circuit "
                "DEMs were merged; fold a genuine fixed flip into the circuit (or "
                "the detector and observable definitions) and remove it from the DEM."
            ),
            counter_example_data=deterministic_data,
        )

    return PropertyResult(
        name="probability_bounds",
        passed=True,
        severity="error",
        message=(
            "All error mechanism probabilities are finite and in the open "
            "interval (0, 1)."
        ),
    )


# Check Registry
_HIGH_PROBABILITY_CLASSES = ("high", "coin_flip", "load")
# max_load of the ``load`` finding when it runs under the deprecated alias
# ``aggregate_noise_load`` (that check's default).
_ALIAS_MAX_LOAD = 0.5


def check_high_probability_mechanisms(
    model: ErrorModel,
    threshold: float = 0.3,
    allow_erasure: bool = False,
    tol: float = 1e-6,
    max_load: float | None = None,
) -> PropertyResult:
    """Verify no error mechanism has probability above the configured threshold.

    Metric moved: calibration error, logical error rate p_L

        Three findings, each mechanism reported per finding:

        - ``high``: probability above ``threshold``;
        - ``coin_flip`` (absorbs the former ``gauge_detectors``, still accepted
          as an alias that runs this finding only): probability within ``tol``
          of 0.5, no observable flip and at least one detector. Such a
          mechanism fires on every other shot and carries no error information;
          it is intentional in subsystem codes (for example Bacon-Shor, with
          ``allow_gauge_detectors`` in Stim) and a construction bug in a
          stabilizer-code DEM. ``allow_erasure`` does not change this finding.
        - ``load`` (absorbs the former ``aggregate_noise_load``; the old name
          is an alias that runs this finding only, at its old default
          ``max_load = 0.5``): for each detector the XOR fold of the
          probabilities of the mechanisms touching it (the probability that its
          syndrome bit fires) exceeds ``max_load``; the finding names the
          overloaded detector. It runs only when the caller declares
          ``max_load``: it is the small-mechanism test (many mechanisms each
          below ``threshold`` that together overload one detector), which needs
          ``max_load < 0.5``. Evaluated on ``model.flattened()`` (adjacent
          ``REPEAT`` iterations can share a detector).

        If a mechanism probability is outside [0, 1] or not finite, the load
        is undefined: the result is ``inconclusive`` unless another finding
        already fails, and the failure then says the load was not evaluated.
        A negative or NaN probability passes the ``high`` and ``coin_flip``
        predicates vacuously, so it too makes the result ``inconclusive``
        (naming the mechanisms) unless another finding fails, with or without
        ``max_load``.

        **Subsumption (PROVEN, under stated hypotheses).** For finite
        probabilities p_i in [0, 1], the XOR fold starting from q_0 = 0 of
        probabilities that are each at most 0.5 is at most 0.5: by induction,
        q' = q(1 - p) + p(1 - q) = 1/2 - 2(1/2 - p)(1/2 - q) <= 1/2 when
        p, q <= 1/2. So at ``max_load = 0.5`` the ``load`` finding fires only
        when some mechanism touching the detector has p > 0.5, which the
        ``high`` finding flags whenever ``allow_erasure=False`` and
        ``threshold <= 0.5``: under those hypotheses the load finding at the
        old default never adds a verdict. With ``allow_erasure=True`` or a
        ``threshold`` above 0.5 it can (``error(0.6) D0 L0``).

        High-probability mechanisms (p > threshold, default 0.3) on a low-noise
        device are a strong signal of a probability-accumulation bug: naive addition
        instead of XOR convolution when composing sub-circuit DEMs.
        `probability_bounds` catches the extreme case (p > 0.5); this check catches
        the intermediate range that is numerically valid yet suspicious.

        A rate outlier is not always accumulation: coherent interference can
        legitimately double a mechanism's rate (e.g. boundary edges of rotated
        surface codes, sin²(2θ) vs. the independent-combination value — Takou &
        Brown arXiv:2510.23797 §III.1). The absolute threshold is far above such
        doubling at physical angles; a relative-rate variant of this check would
        false-flag coherent DEMs and is rejected.

        Adjust threshold upward (e.g. 0.4) for intentionally high-noise test DEMs.

        ``allow_erasure=True`` raises the effective threshold to 1.0 so that
        heralded erasure channels (p in (0, 1]) do not trip this check.

        Note: the model carries no channel-type marker, so this exempts *every*
        mechanism while the flag is set, including a genuine high-probability
        Pauli mechanism. Set it only on models that are dominated by heralded
        erasure.

        **Shift-invariance.** The ``high`` and ``coin_flip`` predicates read only
        the mechanism probability and whether its detector and observable sets are
        empty (``allow_erasure`` changes the threshold, not the predicate), and a
        repeat changes none of these, so both findings evaluate one template per
        mechanism position (``_iter_repeat_templates``) and report shifted
        witnesses with an instance count. Only a declared ``max_load`` flattens the
        model: a detector's load sums mechanisms across repeat iterations, so the
        check is cross-scope.

        Property: ∀m ∈ mechanisms, p(m) ≤ threshold, and
        (|p(m) − 0.5| ≤ tol ∧ obs(m) = ∅) → det(m) = ∅, and, when ``max_load``
        is declared, ∀d ∈ detectors, xor_fold({p(m) : d ∈ det(m)}) ≤ max_load
        (threshold defaults to 0.3; mechanisms at or below the threshold pass)

        Unsupported behavior / scope: meaningful on independent-event DEMs (raw
        or transform-produced). Not meaningful on unnormalized intermediate
        construction states, conditioned/adversarial models (use
        ``allow_erasure=True``), or subsystem-code DEMs where ``p ≈ 0.5``
        ``coin_flip`` mechanisms are intentional gauge degrees of freedom.
    """
    return _high_probability_mechanisms(
        model, threshold, allow_erasure, tol, _HIGH_PROBABILITY_CLASSES, max_load
    )


def _high_probability_high(
    model: ErrorModel,
    threshold: float = 0.3,
    allow_erasure: bool = False,
    tol: float = 1e-6,
    *,
    max_load: float | None = None,
) -> PropertyResult:
    """``high_probability_mechanisms`` restricted to the ``high`` finding (alias runner)."""
    return _high_probability_mechanisms(model, threshold, allow_erasure, tol, ("high",))


def _high_probability_coin_flip(
    model: ErrorModel,
    threshold: float = 0.3,
    allow_erasure: bool = False,
    tol: float = 1e-6,
    *,
    max_load: float | None = None,
) -> PropertyResult:
    """``high_probability_mechanisms`` restricted to ``coin_flip`` (alias runner)."""
    return _high_probability_mechanisms(
        model, threshold, allow_erasure, tol, ("coin_flip",)
    )


def _high_probability_load(
    model: ErrorModel,
    threshold: float = 0.3,
    allow_erasure: bool = False,
    tol: float = 1e-6,
    max_load: float | None = None,
) -> PropertyResult:
    """``high_probability_mechanisms`` restricted to ``load`` (alias runner of
    ``aggregate_noise_load``, at its old default ``max_load = 0.5`` when no
    explicit ``max_load`` context is supplied)."""
    return _high_probability_mechanisms(
        model,
        threshold,
        allow_erasure,
        tol,
        ("load",),
        _ALIAS_MAX_LOAD if max_load is None else max_load,
    )


def _high_probability_subset_runner(subsets: frozenset[str]) -> CheckFn:
    """Runner of ``high_probability_mechanisms`` restricted to *subsets* (for
    alias selections that name more than one finding); ``load`` runs at the
    alias default ``max_load`` when no load bound is passed."""

    def run(model: ErrorModel, *, max_load: float | None = None) -> PropertyResult:
        classes = tuple(c for c in _HIGH_PROBABILITY_CLASSES if c in subsets)
        load = (
            (_ALIAS_MAX_LOAD if max_load is None else max_load)
            if "load" in subsets
            else None
        )
        return _high_probability_mechanisms(model, 0.3, False, 1e-6, classes, load)

    return run


def _detector_loads(
    model: ErrorModel,
) -> tuple[dict[int, float], ErrorMechanism | None]:
    """XOR-folded probability per detector over ``model.flattened()``; the second
    value is the first mechanism with a probability outside [0, 1], if any."""
    by_detector: dict[int, list[float]] = {}
    for m in model.flattened():
        p = m.probability
        if not math.isfinite(p) or p < 0.0 or p > 1.0:
            return {}, m
        for d in m.detectors:
            by_detector.setdefault(d, []).append(p)
    return {d: _xor_fold(ps) for d, ps in by_detector.items()}, None


def _high_probability_mechanisms(
    model: ErrorModel,
    threshold: float,
    allow_erasure: bool,
    tol: float,
    classes: tuple[str, ...],
    max_load: float | None = None,
) -> PropertyResult:
    if not isinstance(allow_erasure, bool):
        return PropertyResult(
            name="high_probability_mechanisms",
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                "skipped: allow_erasure must be a boolean " f"(got {allow_erasure!r})."
            ),
            counter_example=f"invalid allow_erasure: {allow_erasure!r}",
            counter_example_data={"allow_erasure": allow_erasure},
        )

    if (
        isinstance(threshold, bool)
        or not isinstance(threshold, (int, float))
        or not math.isfinite(threshold)
        or threshold < 0
    ):
        return PropertyResult(
            name="high_probability_mechanisms",
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                "skipped: threshold must be a finite non-negative number "
                f"(got {threshold!r})."
            ),
            counter_example=f"invalid threshold: {threshold!r}",
            counter_example_data={"threshold": threshold},
        )

    if (
        isinstance(tol, bool)
        or not isinstance(tol, (int, float))
        or tol < 0
        or not math.isfinite(tol)
    ):
        return PropertyResult(
            name="high_probability_mechanisms",
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                "skipped: tol must be a finite non-negative number " f"(got {tol!r})."
            ),
            counter_example=f"invalid tol: {tol!r}",
            counter_example_data={"tol": tol},
        )

    if max_load is not None and (
        isinstance(max_load, bool)
        or not isinstance(max_load, (int, float))
        or not math.isfinite(max_load)
        or max_load < 0
        or max_load > 1
    ):
        return PropertyResult(
            name="high_probability_mechanisms",
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                f"skipped: max_load must be a finite number in [0, 1] "
                f"(got {max_load!r})."
            ),
            counter_example=f"invalid max_load: {max_load!r}",
            counter_example_data={"max_load": max_load},
        )
    overloaded: list[tuple[int, float]] = []
    load_checked = 0
    load_unevaluated: ErrorMechanism | None = None
    if "load" in classes and max_load is not None:
        loads, load_unevaluated = _detector_loads(model)
        load_checked = len(loads)
        overloaded = sorted(
            ((d, v) for d, v in loads.items() if v > max_load),
            key=lambda x: (-x[1], x[0]),
        )
    effective_threshold = 1.0 if allow_erasure else threshold
    violating_templates = (
        [
            template
            for template in _iter_repeat_templates(model)
            if template.mechanism.probability > effective_threshold
        ]
        if "high" in classes
        else []
    )
    violations = [
        template.mechanism.shifted(template.absolute_start)
        for template in violating_templates
    ]
    # The coin-flip predicate reads only the probability and whether the
    # observable and detector sets are empty, all unchanged by a repeat shift,
    # so one template per mechanism position suffices (O(1) in repeat counts).
    coin_flip_templates = (
        [
            template
            for template in _iter_repeat_templates(model)
            if abs(template.mechanism.probability - 0.5) <= tol
            and not template.mechanism.observables
            and template.mechanism.detectors
        ]
        if "coin_flip" in classes
        else []
    )
    coin_flips = [
        template.mechanism.shifted(template.absolute_start)
        for template in coin_flip_templates
    ]
    # A negative or NaN probability passes every predicate above (``nan > t``
    # and ``-0.1 > t`` are False), so it must not be reported as a pass.
    invalid_templates = (
        [
            template
            for template in _iter_repeat_templates(model)
            if math.isnan(template.mechanism.probability)
            or template.mechanism.probability < 0.0
        ]
        if "high" in classes or "coin_flip" in classes
        else []
    )
    invalid = [
        template.mechanism.shifted(template.absolute_start)
        for template in invalid_templates
    ]
    # ``load`` runs only under a declared max_load; report the findings that
    # actually ran.
    findings = [c for c in classes if c != "load" or max_load is not None]
    if invalid and not violations and not coin_flips:
        shown = [_format_mech(m) for m in invalid]
        counter = "; ".join(shown[:_MAX_SHOWN])
        if len(shown) > _MAX_SHOWN:
            counter += f" (and {len(shown) - _MAX_SHOWN} more)"
        load_note = (
            f" The detector load is undefined, so max_load = {max_load:g} was "
            "not evaluated."
            if load_unevaluated is not None and max_load is not None
            else ""
        )
        return PropertyResult(
            name="high_probability_mechanisms",
            passed=False,
            severity="warning",
            status="inconclusive",
            message=(
                f"inconclusive: {len(invalid)} mechanism location(s) have a "
                f"negative or NaN probability ({counter}); this check cannot "
                "judge them (probability_bounds reports them)." + load_note
            ),
            counter_example=f"invalid probability: {counter}",
            counter_example_data={
                "mechanism": shown[0],
                "mechanisms": shown,
                "findings": findings,
            },
        )
    if load_unevaluated is not None and not violations and not coin_flips:
        # The load finding was declared but could not be evaluated, and no
        # other finding failed: never report a pass over an undefined load.
        return PropertyResult(
            name="high_probability_mechanisms",
            passed=False,
            severity="warning",
            status="inconclusive",
            message=(
                "inconclusive: mechanism probability outside [0, 1] or "
                "non-finite encountered; the detector load is undefined, so "
                f"max_load = {max_load:g} was not evaluated."
            ),
            counter_example=f"invalid probability: {_format_mech(load_unevaluated)}",
            counter_example_data={
                "mechanism": _format_mech(load_unevaluated),
                "findings": findings,
            },
        )
    if violations or coin_flips or overloaded:
        messages: list[str] = []
        counters: list[str] = []
        causes: list[str] = []
        if violations:
            causes.append("high_probability_mechanism")
        if coin_flips:
            causes.append("coin_flip_mechanism")
        if overloaded:
            causes.append("detector_noise_load_exceeded")
        data: dict[str, object] = {
            "cause": "_and_".join(causes),
            "threshold": threshold,
            "effective_threshold": effective_threshold,
            "allow_erasure": allow_erasure,
            "tol": tol,
            "findings": findings,
        }
        if max_load is not None:
            data["max_load"] = max_load
        if load_unevaluated is not None:
            messages.append(
                "The detector load was not evaluated: "
                f"{_format_mech(load_unevaluated)} has a probability outside "
                "[0, 1]."
            )
            data["load_unevaluated"] = _format_mech(load_unevaluated)
        if invalid:
            invalid_shown = [_format_mech(m) for m in invalid]
            listed = "; ".join(invalid_shown[:_MAX_SHOWN])
            if len(invalid_shown) > _MAX_SHOWN:
                listed += f" (and {len(invalid_shown) - _MAX_SHOWN} more)"
            messages.append(
                f"{len(invalid)} mechanism location(s) with a negative or NaN "
                f"probability were not judged: {listed}."
            )
            data["invalid_probability_mechanisms"] = invalid_shown
        if violations:
            offenders_sorted = sorted(
                violations, key=lambda m: m.probability, reverse=True
            )
            worst = offenders_sorted[0]
            targets = " ".join(f"D{d}" for d in sorted(worst.detectors))
            obs_str = (
                (" " + " ".join(f"L{o}" for o in sorted(worst.observables)))
                if worst.observables
                else ""
            )
            counters.append(
                f"error({worst.probability}) {targets}{obs_str} "
                f"— highest probability mechanism (threshold: {effective_threshold})"
            )
            total_instances = sum(
                _template_multiplicity(t) for t in violating_templates
            )
            messages.append(
                f"Found {total_instances} mechanism instance(s) across "
                f"{len(violations)} distinct location(s) with probability > "
                f"{effective_threshold}. "
                f"On a low-noise device this is unexpected and may indicate that "
                f"probabilities were summed (p1 + p2) instead of correctly combined "
                f"(p1 + p2 - 2*p1*p2) when merging sub-circuit DEMs. Consider "
                f"reviewing DEM generation code or passing a higher threshold to "
                f"check_high_probability_mechanisms if high noise is intentional."
            )
            data["mechanisms"] = [_format_mech(m) for m in violations]
            data["instance_count"] = total_instances
        if coin_flips:
            shown = [_format_mech(m) for m in coin_flips]
            counter = "; ".join(shown[:_MAX_SHOWN])
            if len(shown) > _MAX_SHOWN:
                counter += f" (and {len(shown) - _MAX_SHOWN} more)"
            counters.append(f"p ≈ 0.5, no observable: {counter}")
            coin_flip_instances = sum(
                _template_multiplicity(t) for t in coin_flip_templates
            )
            messages.append(
                f"Found {coin_flip_instances} mechanism instance(s) across "
                f"{len(coin_flips)} distinct location(s) with probability ≈ 0.5 "
                "and no observable flip (coin-flip mechanisms): they fire on "
                "every other shot and carry no error information. Expected in "
                "subsystem (e.g. Bacon-Shor) codes; a bug in stabilizer codes."
            )
            data["coin_flip_mechanisms"] = shown
            data["coin_flip_instance_count"] = coin_flip_instances
        if overloaded:
            assert max_load is not None
            lines = [
                f"{_det_label(d, model.detector_coords)}: folded load {load:.4g}"
                for d, load in overloaded[:_MAX_SHOWN]
            ]
            counter = "; ".join(lines)
            if len(overloaded) > _MAX_SHOWN:
                counter += f" (and {len(overloaded) - _MAX_SHOWN} more)"
            counters.append(f"detector load > {max_load:g}: {counter}")
            worst_d, worst_load = overloaded[0]
            messages.append(
                f"{len(overloaded)} detector(s) exceed an aggregate noise load of "
                f"{max_load:g}; the most loaded is "
                f"{_det_label(worst_d, model.detector_coords)} (folded load "
                f"{worst_load:.4g}), the XOR fold of every mechanism touching it."
            )
            data["overloaded"] = [(d, load) for d, load in overloaded]
        return PropertyResult(
            name="high_probability_mechanisms",
            passed=False,
            severity="warning",
            message=" ".join(messages),
            counter_example="; ".join(counters),
            counter_example_data=data,
        )

    parts: list[str] = []
    if "high" in classes:
        parts.append(f"all mechanism probabilities are ≤ {effective_threshold}")
    if "coin_flip" in classes:
        parts.append("no mechanism has probability ≈ 0.5 without an observable flip")
    if "load" in classes and max_load is not None:
        if load_unevaluated is not None:
            parts.append(
                "the detector load was not evaluated (a probability outside [0, 1])"
            )
        else:
            parts.append(
                f"no detector exceeds an aggregate noise load of {max_load:g} "
                f"({load_checked} detector(s) checked)"
            )
    message = (", and ".join(parts) + ".") if parts else "No finding selected."
    message = message[0].upper() + message[1:]
    return PropertyResult(
        name="high_probability_mechanisms",
        passed=True,
        severity="warning",
        message=message,
    )


def check_gauge_detectors(
    model: ErrorModel, tol: float = 1e-6, max_shown: int = _MAX_SHOWN
) -> PropertyResult:
    """Deprecated: the ``coin_flip`` finding of ``high_probability_mechanisms``, old name.

    Folded into ``high_probability_mechanisms``. Kept importable so existing
    callers keep their result (name ``gauge_detectors``); it is not
    registered, and the registry alias ``gauge_detectors`` runs
    ``high_probability_mechanisms`` restricted to that finding instead (see
    ``CHECK_ALIASES``).

    Flag mechanisms with probability ≈ 0.5 that flip no logical observable.

    Metric moved: calibration / decoder information (LER-neutral-ish)

        Such mechanisms are a DEM warning signature (a mechanism with probability
        approximately 0.5 and no observable flip): they fire randomly on every shot
        and carry no error information. This is a structural warning signature, not
        proof of physical gauge semantics; MWPM may treat them as highly likely
        errors, affecting matching.

        This is intentional in subsystem codes (e.g. Bacon-Shor) — use
        allow_gauge_detectors in Stim when building such circuits. Finding them
        unexpectedly in a stabiliser-code DEM indicates a circuit construction bug.

        **Shift-invariance.** The predicate (probability within tolerance of 0.5, no
        observable, non-empty detector set) is invariant under the detector-ID shift: a
        repeat changes neither probabilities nor observables, and a non-empty detector
        set stays non-empty. A template-local path would therefore be valid; the check
        currently evaluates ``model.flattened()``, which is exact but expands repeats.

        Property: ∀m ∈ mechanisms, (|p(m) − 0.5| ≤ tol ∧ obs(m) = ∅) → det(m) = ∅
        (no mechanism with probability ≈ 0.5 and no observable flip).
    """
    if (
        isinstance(tol, bool)
        or not isinstance(tol, (int, float))
        or tol < 0
        or not math.isfinite(tol)
    ):
        return PropertyResult(
            name="gauge_detectors",
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                "skipped: tol must be a finite non-negative number " f"(got {tol!r})."
            ),
            counter_example=f"invalid tol: {tol!r}",
            counter_example_data={"tol": tol},
        )

    _require_max_shown(max_shown)

    offenders: list[str] = []
    for mech in model.flattened():
        if (
            abs(mech.probability - 0.5) <= tol
            and len(mech.observables) == 0
            and mech.detectors
        ):
            targets = " ".join(f"D{d}" for d in sorted(mech.detectors))
            offenders.append(f"error({mech.probability}) {targets}")

    if offenders:
        shown = offenders[:max_shown]
        counter = "; ".join(shown)
        if len(offenders) > max_shown:
            counter += f" (and {len(offenders) - max_shown} more)"
        return PropertyResult(
            name="gauge_detectors",
            passed=False,
            severity="warning",
            message=(
                f"Found {len(offenders)} mechanism(s) with probability ≈ 0.5 and no "
                f"observable flip. These are gauge detector events: they fire randomly "
                f"on every shot and carry no error information. MWPM will treat them as "
                f"highly likely errors, corrupting matching. Expected in subsystem "
                f"(e.g. Bacon-Shor) codes; a bug in stabiliser codes."
            ),
            counter_example=counter,
            counter_example_data={"mechanisms": offenders},
        )

    return PropertyResult(
        name="gauge_detectors",
        passed=True,
        severity="warning",
        message="No gauge detector events detected (no mechanisms with probability ≈ 0.5 and no observable flip).",
    )


def check_aggregate_noise_load(
    model: ErrorModel,
    max_load: float = 0.5,
    max_shown: int = _MAX_SHOWN,
) -> PropertyResult:
    """Advisory: no detector should carry an O(1) XOR-folded noise load.

    Metric moved: calibration error, logical error rate p_L

        For each detector, XOR-fold the probabilities of every mechanism
        touching it. The folded value is the probability that the detector's
        syndrome bit fires (odd parity of its incident mechanisms) under the
        independent-event model (Blume-Kohout & Young arXiv:2504.14643 Eq. 22);
        it is bounded by 0.5 whenever every incident mechanism has p < 0.5, so
        the default ``max_load=0.5`` flags detectors dominated by high-rate
        mechanisms (or an odd number of mechanisms with p > 0.5). Heuristic;
        legitimate high-noise demos exist, so this is ``warning`` only.

        Repeat behavior: although individual mechanism probabilities are
        shift-invariant, adjacent ``REPEAT`` iterations can share boundary
        detectors whose incident loads accumulate across iterations. This check
        is therefore cross-scope and operates on ``model.flattened()``.

        Unsupported behavior / scope: assumes the DEM's mechanism set is
        complete and independent. Physical correlations, non-stationary noise,
        or omitted fault channels are outside static DEM inspection.

        Property: ∀d ∈ detectors, xor_fold({p(m) : d ∈ det(m)}) ≤ max_load.
    """
    if (
        isinstance(max_load, bool)
        or not isinstance(max_load, (int, float))
        or not math.isfinite(max_load)
        or max_load < 0
        or max_load > 1
    ):
        return PropertyResult(
            name="aggregate_noise_load",
            passed=False,
            severity="warning",
            status="skipped",
            message=(
                f"skipped: max_load must be a finite number in [0, 1] "
                f"(got {max_load!r})."
            ),
            counter_example=f"invalid max_load: {max_load!r}",
            counter_example_data={"max_load": max_load},
        )

    _require_max_shown(max_shown)

    mechs = model.flattened()
    by_detector: dict[int, list[float]] = {}
    for m in mechs:
        p = m.probability
        if not math.isfinite(p) or p < 0.0 or p > 1.0:
            return PropertyResult(
                name="aggregate_noise_load",
                passed=False,
                severity="warning",
                status="inconclusive",
                message=(
                    "inconclusive: mechanism probability outside [0, 1] or "
                    "non-finite encountered."
                ),
                counter_example=f"invalid probability: {_format_mech(m)}",
                counter_example_data={"mechanism": _format_mech(m)},
            )
        dets = m.detectors
        if not isinstance(dets, (frozenset, set)):
            # Odd-multiplicity detector targets in a single mechanism (mod-2 parity).
            seen_det: set[int] = set()
            for d in dets:
                if d in seen_det:
                    seen_det.remove(d)
                else:
                    seen_det.add(d)
            dets = seen_det
        for d in dets:
            by_detector.setdefault(d, []).append(p)

    overloaded: list[tuple[int, float]] = []
    for d, probs in by_detector.items():
        folded = _xor_fold(probs)
        if folded > max_load:
            overloaded.append((d, folded))

    if not overloaded:
        return PropertyResult(
            name="aggregate_noise_load",
            passed=True,
            severity="warning",
            message=(
                f"No detector exceeds an aggregate noise load of {max_load:g} "
                f"({len(by_detector)} detector(s) checked)."
            ),
        )

    overloaded.sort(key=lambda x: (-x[1], x[0]))
    lines = [
        f"{_det_label(d, model.detector_coords)}: folded load {load:.4g}"
        for d, load in overloaded[:max_shown]
    ]
    counter = "; ".join(lines)
    if len(overloaded) > max_shown:
        counter += f" (and {len(overloaded) - max_shown} more)"

    return PropertyResult(
        name="aggregate_noise_load",
        passed=False,
        severity="warning",
        message=(
            f"{len(overloaded)} detector(s) exceed an aggregate noise load of "
            f"{max_load:g}."
        ),
        counter_example=counter,
        counter_example_data={
            "overloaded": [(d, load) for d, load in overloaded],
            "max_load": max_load,
        },
    )
