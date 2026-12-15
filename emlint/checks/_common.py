"""Shared helpers of the detector error model checks: limits on shown
counter-examples, declared detector identifiers and mechanism formatting.
"""

from __future__ import annotations

from collections.abc import Iterable

from emlint.model import ErrorMechanism, ErrorModel, RepeatBlock
from emlint.report import PropertyResult

_MAX_SHOWN = 10  # max counter-examples shown in truncated lists


def _require_max_shown(max_shown: object) -> None:
    """Raise ``ValueError`` unless ``max_shown`` is a positive non-bool ``int``.

    ``max_shown`` only bounds the counter-example listing, so an invalid value
    is a caller bug. It is rejected loudly rather than replacing the verdict
    with an exit-code-neutral ``skipped`` result, which would let an
    ``error``-severity check stop reporting a buggy DEM.
    """
    if isinstance(max_shown, bool) or not isinstance(max_shown, int) or max_shown < 1:
        raise ValueError(f"max_shown must be a positive integer (got {max_shown!r})")


_MAX_EXPECTED_OBSERVABLES = 100_000  # budget cap for declared observable counts


def _declared_detector_ids(
    model: ErrorModel,
    mechanisms: Iterable[ErrorMechanism] | None = None,
) -> set[int]:
    """Return the authoritative detector universe for a check.

    When ``expected_detector_ids`` is declared it replaces Stim's inferred
    ``0..num_detectors-1`` range, so sparse detector labels do not create
    phantom obligations. Referenced detector IDs and coordinate-bearing IDs are
    always unioned in: an incomplete declared set must not be able to hide a
    detector that the DEM actually uses (soundness floor).
    """
    expected = getattr(model, "expected_detector_ids", None)
    if expected is None:
        base = set(model.detectors)
    else:
        base = set(expected)
    if mechanisms is None:
        mechanisms = model.flattened()
    return (
        base
        | set(model.detector_coords)
        | {detector for mech in mechanisms for detector in mech.detectors}
    )


def _det_label(d: int, coords: dict[int, tuple[float, ...]]) -> str:
    """Format a detector as 'D17@(1,0,2)' when coordinates are available, else 'D17'."""
    c = coords.get(d)
    if c is not None:
        coord_str = ",".join(f"{v:g}" for v in c)
        return f"D{d}@({coord_str})"
    return f"D{d}"


def _xor_fold(probs: list[float]) -> float:
    """XOR-fold a list of probabilities: p1 ⊕ p2 ⊕ … = p1(1-p2) + p2(1-p1) iterated.

    Two independent faults p and q that produce the same (detectors,
    observables) signature are indistinguishable to a decoder and occur
    exclusively-or — exactly one fires — so the fused probability is exclusive
    addition, never plain addition. Derived in Blume-Kohout & Young,
    arXiv:2504.14643 Eq. 22, under the independent-event model class; the same
    derivation shows the fused attenuation a = -ln(1-2p) is just a_p + a_q.

    The identity element is 0.0 (no error), so an empty list returns 0.0.
    """
    if not probs:
        return 0.0
    p = probs[0]
    for q in probs[1:]:
        p = p * (1 - q) + q * (1 - p)
    return p


def _format_mech(mech) -> str:
    """Format a mechanism as 'error(p) D1 D2 L1'."""
    targets = [f"D{d}" for d in sorted(mech.detectors)] + [
        f"L{o}" for o in sorted(mech.observables)
    ]
    suffix = (" " + " ".join(targets)) if targets else ""
    return f"error({mech.probability}){suffix}"


def _has_error_mechanisms(model: ErrorModel) -> bool:
    """Return True when the model declares a mechanism at any nesting depth.

    This is declaration-based, not effect-based: a mechanism whose targets
    cancel under parity folding still counts as declared.

    Walks the repeat tree without expanding it, so a ``REPEAT 1e15`` block is
    inspected once. An empty body, or a body holding only nested empty blocks,
    counts as no mechanism. The tree is validated first, so a malformed model
    raises the same error here as on the flattening path instead of being
    silently reported as vacuous.
    """
    model._validate_tree()

    def walk(items) -> bool:
        for item in items:
            if isinstance(item, ErrorMechanism):
                return True
            if isinstance(item, RepeatBlock) and item.count and walk(item.body):
                return True
        return False

    return walk(model.error_mechanisms)


def _repeated_target_failure(
    repeated: list[ErrorMechanism],
    max_shown: int,
    skipped_all_decomposed: int = 0,
    instances: int | None = None,
    repeat_locations: list[dict[str, list[int]]] | None = None,
    repeat_tags: list[str] | None = None,
) -> PropertyResult:
    """Build the ``duplicates`` failure for instructions that repeat a target.

    *repeated* holds one witness per location; *instances* counts every
    repeat iteration (``mechanism_count``), defaulting to the location count.
    """
    if instances is None:
        instances = len(repeated)
    lines = [
        f"error({mech.probability}) repeats {' '.join(mech.repeated_targets)}"
        + (repeat_tags[idx] if repeat_tags is not None else "")
        for idx, mech in enumerate(repeated[:max_shown])
    ]
    if len(repeated) > max_shown:
        lines.append(f"(and {len(repeated) - max_shown} more)")
    skipped_clause = ""
    if skipped_all_decomposed:
        skipped_clause = (
            f" {skipped_all_decomposed} all-decomposed group(s) were treated as "
            f"intentional multi-decomposition and do not fail by default; pass "
            f"flag_mixed_decompositions=True to audit them."
        )
    data: dict[str, object] = {
        "cause": "repeated_target_in_mechanism",
        "mechanism_count": instances,
        "mechanisms": [
            f"error({mech.probability}) repeats {' '.join(mech.repeated_targets)}"
            for mech in repeated
        ],
        "skipped_all_decomposed_count": skipped_all_decomposed,
    }
    if repeat_locations is not None:
        data["repeat_locations"] = repeat_locations
    return PropertyResult(
        name="duplicates",
        passed=False,
        severity="warning",
        message=(
            f"Found {instances} mechanism instance(s) across {len(repeated)} "
            f"location(s) that repeat a target inside "
            f"one instruction. The parity fold is unambiguous (a repeated "
            f"target cancels), but DEM readers disagree: some cancel, some "
            f"keep a self-loop, and at least one mainstream decoder rejects "
            f"the model. Stim itself folds duplicates before export, so this "
            f"shape comes from another producer or a hand edit." + skipped_clause
        ),
        counter_example="\n".join(lines),
        counter_example_data=data,
        hint=(
            "Re-export the DEM from a producer that XOR-folds repeated "
            "targets, or delete the duplicate target (D0 D0 has no effect)."
        ),
    )
