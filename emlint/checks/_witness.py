"""Witness re-validation shared by ``distance`` and :func:`emlint.verify_witness`.

It lives in the checks layer so that ``emlint/checks/distance.py`` imports
downward only; ``emlint/witness.py`` (an entry point) re-exports
:class:`WitnessResult`.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import math
import operator


@dataclass(frozen=True)
class WitnessResult:
    """Outcome of :func:`emlint.verify_witness`.

    ``is_logical`` is True only for valid input whose detector XOR is empty and
    observable XOR is non-empty. ``input_valid`` is False when the indices are
    malformed (empty, non-integer, boolean, out of range, repeated, or
    referencing a non-(0, 1] probability mechanism); then ``reason`` says why
    and the XOR fields are empty. ``reason`` also explains a valid non-witness.
    ``indices`` is sorted.
    """

    is_logical: bool
    input_valid: bool
    reason: str | None
    indices: tuple[int, ...]
    detector_xor: tuple[int, ...]
    observable_xor: tuple[int, ...]
    num_mechanisms: int

    @property
    def weight(self) -> int:
        """Return the number of mechanisms in the witness."""
        return len(self.indices)


def _xor_witness(flat: Sequence, indices: Sequence[int]) -> WitnessResult:
    """Validate *indices* against *flat* and XOR the chosen mechanisms.

    The one witness re-validation of emlint: :func:`emlint.verify_witness` returns
    it, and ``check_distance`` re-validates every witness it reports through
    it (``emlint.checks.distance._revalidate_witness``), so the check and the
    public verifier cannot disagree. *flat* is the flattened model with
    ``p = 0`` mechanisms dropped.
    """
    n = len(flat)

    def invalid(reason: str) -> WitnessResult:
        return WitnessResult(False, False, reason, (), (), (), n)

    if isinstance(indices, (str, bytes, bytearray, memoryview)) or not isinstance(
        indices, Sequence
    ):
        return invalid(f"indices must be a sequence of int (got {indices!r})")
    if not indices:
        return invalid("no indices given (an empty set is not a fault)")
    seen: set[int] = set()
    for raw in indices:
        # NumPy booleans are not ``bool`` instances, and NumPy < 2.3 still lets
        # ``operator.index`` read them as 0/1 (with a DeprecationWarning).
        if (
            isinstance(raw, bool)
            or getattr(getattr(raw, "dtype", None), "kind", "") == "b"
        ):
            return invalid(f"index {raw!r} is a boolean, not an integer")
        try:
            idx = operator.index(raw)
        except TypeError:
            return invalid(f"index {raw!r} is not an integer")
        if idx < 0 or idx >= n:
            valid_range = f"0..{n - 1}" if n else "empty model (no valid indices)"
            return invalid(f"index {idx} is out of range {valid_range}")
        if idx in seen:
            return invalid(f"index {idx} is repeated")
        seen.add(idx)
        p = flat[idx].probability
        if not isinstance(p, (int, float)) or not math.isfinite(p) or not 0 < p <= 1:
            return invalid(
                f"mechanism {idx} has probability {p!r}, not in (0, 1]; it is not "
                "a fault"
            )

    ordered = tuple(sorted(seen))
    det_xor: set[int] = set()
    obs_xor: set[int] = set()
    for idx in ordered:
        det_xor.symmetric_difference_update(flat[idx].detectors)
        obs_xor.symmetric_difference_update(flat[idx].observables)
    dets = tuple(sorted(det_xor))
    obs = tuple(sorted(obs_xor))
    if dets:
        reason: str | None = f"detector XOR is non-empty ({len(dets)} detector(s))"
    elif not obs:
        reason = "detector XOR is empty but observable XOR is empty (not logical)"
    else:
        reason = None
    return WitnessResult(reason is None, True, reason, ordered, dets, obs, n)
