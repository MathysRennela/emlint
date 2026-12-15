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
from emlint.checks._repeat import (
    RepeatLocation,
    _consumer_signature,
    _cross_scope_reduction,
    _effective_signature_states,
    _format_repeat_tag,
    _has_overlapping_components,
    _has_repeat_blocks,
    _is_live,
    _iter_repeat_templates,
    _locate_signature_locations,
    _semantic_view,
    _template_location,
    _template_multiplicity,
    build_repeat_index,
)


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
    has_repeats = _has_repeat_blocks(model)
    det_locs = (
        [_template_location(t) for t in deterministic_templates]
        if has_repeats and deterministic_templates
        else None
    )
    det_loc_dicts = (
        [loc.to_dict() for loc in det_locs] if det_locs is not None else None
    )
    deterministic_data: dict[str, object] = (
        {
            "cause": "deterministic_probability",
            "deterministic_mechanisms": [_format_mech(m) for m in deterministic],
            "deterministic_instance_count": deterministic_instances,
            **(
                {"deterministic_repeat_locations": det_loc_dicts}
                if det_loc_dicts is not None
                else {}
            ),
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
        viol_locs = (
            [_template_location(t) for t in violating_templates]
            if has_repeats
            else None
        )
        lines: list[str] = []
        tag_counts: Counter[str] = Counter()
        for idx, (template, mech) in enumerate(zip(violating_templates, violations)):
            p = mech.probability
            tag, hint = _prob_label(p)
            tag_counts[tag] += _template_multiplicity(template)
            if len(lines) < max_shown:
                target_parts = [f"D{d}" for d in sorted(mech.detectors)] + [
                    f"L{o}" for o in sorted(mech.observables)
                ]
                targets = (" " + " ".join(target_parts)) if target_parts else ""
                loc_tag = (
                    _format_repeat_tag(viol_locs[idx]) if viol_locs is not None else ""
                )
                lines.append(f"error({p}){targets} — {hint}{loc_tag}")
        counter = "; ".join(lines)
        if len(violations) > max_shown:
            counter += f" (and {len(violations) - max_shown} more)"
        if deterministic:
            # The p = 1 sub-finding stays visible next to the error.
            counter += "; p = 1: " + "; ".join(
                f"{_format_mech(m)} — deterministic flip"
                + (_format_repeat_tag(det_locs[idx]) if det_locs is not None else "")
                for idx, m in enumerate(deterministic[:max_shown])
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
                **(
                    {"repeat_locations": [loc.to_dict() for loc in viol_locs]}
                    if viol_locs is not None
                    else {}
                ),
            },
        )

    if deterministic:
        shown = "; ".join(
            f"{_format_mech(m)} — deterministic flip"
            + (_format_repeat_tag(det_locs[idx]) if det_locs is not None else "")
            for idx, m in enumerate(deterministic[:max_shown])
        )
        if len(deterministic) > max_shown:
            shown += f" (and {len(deterministic) - max_shown} more)"
        det_only_data = dict(deterministic_data)
        if det_loc_dicts is not None:
            det_only_data["repeat_locations"] = det_loc_dicts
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
            counter_example_data=det_only_data,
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

        Three findings. ``high`` and ``coin_flip`` judge *events*: an event is
        an effective target set, at the XOR fold of the rates of every line
        flipping exactly it. The verdict, cause, counter-example and message are
        therefore unchanged by splitting, merging or reordering lines that keep
        the distribution (``tests/test_semantic_invariance.py``):

        - ``high``: an event with rate above ``threshold``; a live line with a
          rate outside ``[0, 1/2)`` above ``threshold`` is reported as written,
          since there the fold no longer bounds its lines, and so is any line
          above ``threshold`` whose event holds such a line (a negative or NaN
          sibling does not hide it);
        - ``coin_flip`` (absorbs the former ``gauge_detectors``, still accepted
          as an alias that runs this finding only): an event with rate within
          ``tol`` of 0.5, no observable flip and at least one detector (a line
          within ``tol`` of 0.5 is judged as written when a sibling's rate is
          negative or NaN). Such a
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

        **Repeats.** Lines of different repeat iterations can share a target set,
        so ``high`` and ``coin_flip`` fold through the shared cross-scope
        reduction, which reports one representative per event with an instance
        count when it can. A template-level bound skips the reduction whenever
        no event can reach the threshold (``_combined_rate_cannot_exceed``). A
        declared ``max_load`` flattens the model: a detector's load sums
        mechanisms across repeat iterations.

        Property: for every event e (a nonempty effective target set at the
        folded rate p(e)), p(e) ≤ threshold, every line outside [0, 1/2) is at
        most threshold, and (|p(e) − 0.5| ≤ tol ∧ obs(e) = ∅) → det(e) = ∅,
        and, when ``max_load``
        is declared, ∀d ∈ detectors, xor_fold({p(m) : d ∈ det(m)}) ≤ max_load
        (threshold defaults to 0.3; mechanisms at or below the threshold pass)

        Unsupported behavior / scope: meaningful on independent-event DEMs (raw
        or transform-produced). Not meaningful on unnormalized intermediate
        construction states, conditioned/adversarial models (use
        ``allow_erasure=True``), or subsystem-code DEMs where ``p ≈ 0.5``
        ``coin_flip`` mechanisms are intentional gauge degrees of freedom.
    """
    orig_model = model
    model = _semantic_view(model)
    return _high_probability_mechanisms(
        model,
        threshold,
        allow_erasure,
        tol,
        _HIGH_PROBABILITY_CLASSES,
        max_load,
        source_model=orig_model,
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


# A combined rate is the XOR fold of rates in [0, 1], which never exceeds
# their sum. The relative margin keeps the bound safe against rounding in
# both sums (each is a few hundred float additions or fewer per class).
_COMBINED_BOUND_MARGIN = 1e-6
# Above this many iteration combinations the exact coincidence count is not
# computed and every instance is assumed to coincide (a weaker, still safe bound).
_COINCIDENCE_ENUMERATION_LIMIT = 1 << 16


def _max_offset_coincidence(repeat_axes: tuple[tuple[int, int], ...]) -> int:
    """Largest number of a template's instances that share one detector offset.

    Instance offsets are ``sum(k_j * stride_j)`` with ``0 <= k_j < count_j``.
    Zero-stride axes repeat every offset; one nonzero-stride axis gives
    distinct offsets; several nonzero-stride axes can coincide, so their sum
    distribution is counted exactly when small, else bounded by the product.
    """
    same = 1
    moving: list[tuple[int, int]] = []
    for count, stride in repeat_axes:
        if count <= 0:
            return 0
        if stride == 0:
            same *= count
        else:
            moving.append((count, stride))
    if len(moving) <= 1:
        return same
    total = 1
    for count, _stride in moving:
        total *= count
    if total > _COINCIDENCE_ENUMERATION_LIMIT:
        return same * total
    sums: Counter[int] = Counter({0: 1})
    for count, stride in moving:
        nxt: Counter[int] = Counter()
        for offset, ways in sums.items():
            for k in range(count):
                nxt[offset + k * stride] += ways
        sums = nxt
    return same * max(sums.values())


def _combined_rate_cannot_exceed(model: ErrorModel, threshold: float) -> bool:
    """Whether no group of lines sharing a target set can fold above ``threshold``.

    Two lines with the same consumer signature have the same signature
    *shape* (detectors relative to their smallest one, and observables) and
    the same smallest detector. Every instance of a template has its smallest
    detector at the template's start plus a sum of repeat strides, so its
    residue modulo ``g``, the gcd of every nonzero stride in the model, is the
    template's. Lines that can share a target set therefore come from
    templates with the same shape and, when the signature has a detector, the
    same residue. One template contributes at most ``_max_offset_coincidence``
    instances to one group (all of them when its signature has no detector).
    The sum, over the templates of one key, of rate times that count bounds the
    rate sum of every group, and a combined rate (an XOR fold of rates in
    [0, 1]) never exceeds that sum. Groups holding a rate outside [0, 1] never
    report, so such lines are left out. Exact as a skip test: it returns True
    only when the full reduction could not report anything. O(templates).
    """
    templates = _iter_repeat_templates(model)
    modulus = 0
    for template in templates:
        for count, stride in template.repeat_axes:
            if count > 1 and stride:
                modulus = math.gcd(modulus, abs(stride))
    bound: dict[object, float] = {}
    if modulus == 0:
        for template in templates:
            rate = template.mechanism.probability
            if not (math.isfinite(rate) and 0.0 < rate <= 1.0):
                continue
            dets, obs = _consumer_signature(template.mechanism)
            if dets and template.absolute_start:
                shift = template.absolute_start
                dets = frozenset(d + shift for d in dets)
            key: object = (dets, obs)
            copies = (
                _max_offset_coincidence(template.repeat_axes)
                if dets
                else _template_multiplicity(template)
            )
            total = bound.get(key, 0.0) + rate * copies
            if total * (1.0 + _COMBINED_BOUND_MARGIN) > threshold:
                return False
            bound[key] = total
        return True
    for template in templates:
        rate = template.mechanism.probability
        if not (math.isfinite(rate) and 0.0 < rate <= 1.0):
            continue
        dets, obs = _consumer_signature(template.mechanism)
        if dets:
            low = min(dets)
            start = low + template.absolute_start
            residue = start % modulus
            key = (frozenset(d - low for d in dets), obs, residue)
            copies = _max_offset_coincidence(template.repeat_axes)
        else:
            key = (frozenset(), obs, None)
            copies = _template_multiplicity(template)
        total = bound.get(key, 0.0) + rate * copies
        if total * (1.0 + _COMBINED_BOUND_MARGIN) > threshold:
            return False
        bound[key] = total
    return True


def _high_probability_mechanisms(
    model: ErrorModel,
    threshold: float,
    allow_erasure: bool,
    tol: float,
    classes: tuple[str, ...],
    max_load: float | None = None,
    *,
    source_model: ErrorModel | None = None,
) -> PropertyResult:
    orig_model = model if source_model is None else source_model
    has_repeats = _has_repeat_blocks(orig_model)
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

    # Both findings judge each event, "these targets flip", at its rate: the
    # XOR fold over every line with that effective target set. Splitting a
    # line into lines that fold to its rate, merging lines, or reordering them
    # describes the same distribution and so leaves the verdict, the cause and
    # the reported events unchanged. A
    # single line is the event of one line. The promise covers rates in
    # [0, 1/2); a line outside that domain with a rate above the threshold is
    # reported as written, since there the fold no longer bounds its lines
    # (two error(0.9) lines fold to 0.18).
    def _out_of_domain(p: float) -> bool:
        return not (0.0 <= p < 0.5)

    out_of_domain_templates = (
        [
            template
            for template in _iter_repeat_templates(model)
            if _out_of_domain(template.mechanism.probability)
            and template.mechanism.probability > effective_threshold
            # a line that flips nothing describes no event; null_mechanism
            # reports it
            and _is_live(template.mechanism)
        ]
        if "high" in classes
        else []
    )
    # The skip bound keys lines by the decoder-facing union of ^ components,
    # which equals the effective target set unless components overlap.
    overlapping = ("high" in classes or "coin_flip" in classes) and (
        _has_overlapping_components(model)
    )
    need_high = "high" in classes and (
        overlapping or not _combined_rate_cannot_exceed(model, effective_threshold)
    )
    need_coin = "coin_flip" in classes and (
        overlapping or not _combined_rate_cannot_exceed(model, 0.5 - tol)
    )
    states: dict[
        tuple[frozenset[int], frozenset[int]], tuple[int, float, list[float] | None]
    ] = {}
    multiplicity = 1
    if need_high or need_coin:
        if overlapping:
            # Per effective target set (the shared reduction keys by the
            # decoder-facing union of ^ components).
            states = dict(_effective_signature_states(model))
        else:
            reduction = _cross_scope_reduction(model)
            # A target set seen once keeps no rate list: its one rate is the fold.
            states = {
                sig: (count, folded, rates if rates is not None else [folded])
                for sig, (count, folded, rates) in reduction.signature_states.items()
            }
            multiplicity = reduction.multiplicity

    def _valid(rates: list[float] | None) -> bool:
        return rates is not None and all(
            math.isfinite(r) and 0.0 <= r <= 1.0 for r in rates
        )

    def _event(sig: tuple[frozenset[int], frozenset[int]], rate: float) -> str:
        dets, obs = sig
        targets = [f"D{d}" for d in sorted(dets)] + [f"L{o}" for o in sorted(obs)]
        # 12 significant digits: a rewrite that keeps the distribution moves
        # the fold by a few units of rounding, not the reported event.
        return f"error({rate:.12g}) " + " ".join(targets)

    # (rate, sort key, formatted event, direct_loc, exact_rate_filter)
    high_events: list[tuple[float, tuple, str, RepeatLocation | None, float | None]] = (
        []
    )
    if need_high:
        for sig, (_count, folded, rates) in states.items():
            if (
                (sig[0] or sig[1])
                and _valid(rates)
                and not any(_out_of_domain(r) for r in rates or ())
                and folded > effective_threshold
            ):
                high_events.append(
                    (
                        folded,
                        (sorted(sig[0]), sorted(sig[1])),
                        _event(sig, folded),
                        None,
                        None,
                    )
                )
            elif (sig[0] or sig[1]) and any(_out_of_domain(r) for r in rates or ()):
                # The fold does not judge an event holding a rate outside
                # [0, 1/2) (negative and NaN rates included), so its lines are
                # judged as written: a line above the threshold is reported
                # even when a sibling's rate is undefined. Out-of-domain lines
                # are reported below from their templates.
                for r in rates or ():
                    if not _out_of_domain(r) and r > effective_threshold:
                        high_events.append(
                            (
                                r,
                                (sorted(sig[0]), sorted(sig[1])),
                                _event(sig, r),
                                None,
                                r,
                            )
                        )
    high_instances = len(high_events) * multiplicity + sum(
        _template_multiplicity(t) for t in out_of_domain_templates
    )
    ood_repeat_index = (
        build_repeat_index(orig_model)
        if has_repeats and model is not orig_model and out_of_domain_templates
        else None
    )
    for template in out_of_domain_templates:
        m = template.mechanism.shifted(template.absolute_start)
        direct_loc: RepeatLocation | None = None
        if has_repeats:
            direct_loc = (
                ood_repeat_index.locate(template.first_flat_index)
                if ood_repeat_index is not None
                else _template_location(template)
            )
        high_events.append(
            (
                m.probability,
                (sorted(m.detectors), sorted(m.observables)),
                _format_mech(m),
                direct_loc,
                None,
            )
        )
    high_events.sort(key=lambda e: (-e[0], e[1]))
    coin_events: list[tuple[float, tuple, str]] = []
    if need_coin:
        for sig, (_count, folded, rates) in states.items():
            if not sig[0] or sig[1]:
                continue
            if _valid(rates):
                if abs(folded - 0.5) <= tol:
                    coin_events.append(
                        (folded, (sorted(sig[0]), sorted(sig[1])), _event(sig, folded))
                    )
                continue
            # A negative or NaN sibling leaves the fold undefined, so the lines
            # are judged as written, as for ``high``. A valid line within tol
            # of 1/2 is a coin flip whatever rate q in [0, 1] its siblings
            # were meant to have: the fold minus 1/2 is (p - 1/2)(1 - 2q).
            coins = [
                r
                for r in rates or ()
                if math.isfinite(r) and 0.0 <= r <= 1.0 and abs(r - 0.5) <= tol
            ]
            if coins:
                coin_events.append(
                    (coins[0], (sorted(sig[0]), sorted(sig[1])), _event(sig, coins[0]))
                )
        coin_events.sort(key=lambda e: e[1])
    coin_instances = len(coin_events) * multiplicity
    violations = high_events
    coin_flips = coin_events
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
            worst = violations[0][2]
            high_repeat_locs: list[RepeatLocation] | None = None
            worst_tag = ""
            if has_repeats:
                folded_sigs = [
                    (frozenset(d), frozenset(o))
                    for _r, (d, o), _e, loc, exact_r in violations
                    if loc is None and exact_r is None
                ]
                located_folded = (
                    _locate_signature_locations(
                        model,
                        folded_sigs,
                        use_effective=True,
                        max_per_signature=1,
                        live_only=True,
                        source_model=orig_model,
                    )
                    if folded_sigs
                    else {}
                )
                resolved: list[RepeatLocation | None] = []
                for _r, (d, o), _e, loc, exact_r in violations:
                    if loc is not None:
                        resolved.append(loc)
                    else:
                        sig = (frozenset(d), frozenset(o))
                        if exact_r is not None:
                            matched = _locate_signature_locations(
                                model,
                                [sig],
                                use_effective=True,
                                max_per_signature=1,
                                live_only=True,
                                source_model=orig_model,
                                predicate=lambda m, tr=exact_r: m.probability == tr,
                            )
                            entries = matched.get(sig, [])
                        else:
                            entries = located_folded.get(sig, [])
                        resolved.append(entries[0][1] if entries else None)
                high_repeat_locs = [loc for loc in resolved if loc is not None]
                if resolved and resolved[0] is not None:
                    worst_tag = _format_repeat_tag(resolved[0])
            counters.append(
                f"{worst}{worst_tag} — highest probability mechanism (threshold: "
                f"{effective_threshold})"
            )
            # Lines judged as written can share a target set.
            distinct = len(
                {(tuple(d), tuple(o)) for _r, (d, o), _e, _loc, _er in violations}
            )
            messages.append(
                f"Found {high_instances} event(s) across {distinct} "
                f"distinct target set(s) with probability > {effective_threshold}, "
                f"the rate of an event being the XOR fold of the lines that flip "
                f"exactly its targets. "
                f"On a low-noise device this is unexpected and may indicate that "
                f"probabilities were summed (p1 + p2) instead of correctly combined "
                f"(p1 + p2 - 2*p1*p2) when merging sub-circuit DEMs. Consider "
                f"reviewing DEM generation code or passing a higher threshold to "
                f"check_high_probability_mechanisms if high noise is intentional."
            )
            data["mechanisms"] = [e[2] for e in violations]
            data["instance_count"] = high_instances
            if high_repeat_locs:
                data["repeat_locations"] = [loc.to_dict() for loc in high_repeat_locs]
        if coin_flips:
            shown = [e[2] for e in coin_flips]
            coin_repeat_locs = None
            if has_repeats:
                coin_sigs = [
                    (frozenset(d), frozenset(o)) for _r, (d, o), _e in coin_flips
                ]
                located = _locate_signature_locations(
                    model,
                    coin_sigs,
                    use_effective=True,
                    max_per_signature=1,
                    live_only=True,
                    source_model=orig_model,
                )
                coin_repeat_locs = [
                    located[sig][0][1]
                    for sig in coin_sigs
                    if sig in located and located[sig]
                ]
                shown_text = [
                    e[2]
                    + (
                        _format_repeat_tag(located[sig][0][1])
                        if sig in located and located[sig]
                        else ""
                    )
                    for e, sig in zip(coin_flips[:_MAX_SHOWN], coin_sigs[:_MAX_SHOWN])
                ]
            else:
                shown_text = shown[:_MAX_SHOWN]
            counter = "; ".join(shown_text)
            if len(shown) > _MAX_SHOWN:
                counter += f" (and {len(shown) - _MAX_SHOWN} more)"
            counters.append(f"p ≈ 0.5, no observable: {counter}")
            messages.append(
                f"Found {coin_instances} event(s) across "
                f"{len(coin_flips)} distinct target set(s) with probability ≈ 0.5 "
                "and no observable flip (coin-flip mechanisms): they fire on "
                "every other shot and carry no error information. Expected in "
                "subsystem (e.g. Bacon-Shor) codes; a bug in stabilizer codes."
            )
            data["coin_flip_mechanisms"] = shown
            data["coin_flip_instance_count"] = coin_instances
            if coin_repeat_locs:
                data["coin_flip_repeat_locations"] = [
                    loc.to_dict() for loc in coin_repeat_locs
                ]
                if "repeat_locations" not in data:
                    data["repeat_locations"] = data["coin_flip_repeat_locations"]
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
        parts.append(
            f"every event's probability, the XOR fold of the lines flipping "
            f"its targets, is ≤ {effective_threshold}"
        )
    if "coin_flip" in classes:
        parts.append("no event has probability ≈ 0.5 without an observable flip")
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
