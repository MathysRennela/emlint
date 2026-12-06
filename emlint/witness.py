"""Public witness verification for claimed logical faults."""

from __future__ import annotations

from collections.abc import Sequence

import stim

from emlint.checks._witness import WitnessResult, _xor_witness
from emlint.model import ErrorModel

_INDEX_CONVENTION = (
    "zero-based indices into model.flattened() with p = 0 mechanisms dropped "
    "(REPEAT blocks expanded, one entry per error instruction), as "
    "counter_example_data['witness_indices'] of check_distance"
)


def verify_witness(
    model: ErrorModel | stim.DetectorErrorModel, indices: Sequence[int]
) -> WitnessResult:
    """Verify a claimed logical fault: mechanisms whose XOR is an undetectable logical.

    **Index convention.** ``indices`` are positions in the flattened model with
    ``p = 0`` mechanisms dropped (``emlint.checks._distance_search_model``):
    every ``REPEAT`` block expanded in order, one entry per ``error``
    instruction with non-zero probability (a ``^``-decomposed instruction is one
    entry), zero-based. This is the convention of
    ``counter_example_data["witness_indices"]`` emitted by ``check_distance``
    (a ``p = 0`` mechanism never fires, so it is not a fault). Without
    ``p = 0`` mechanisms it equals the order of
    ``stim.DetectorErrorModel.flattened()`` error instructions. Indices into the
    unflattened text, or into a deduplicated signature list, are a different
    convention and will generally give a wrong answer.

    ``model`` is an :class:`emlint.ErrorModel` or a
    ``stim.DetectorErrorModel`` (converted with
    ``emlint.frontends.from_stim_dem``, as :func:`emlint.check` does); any other
    type raises ``TypeError``.

    Checks: non-empty, every index an integer (``int`` or any type implementing
    ``__index__``, such as a NumPy integer; ``bool`` is rejected), in range, no
    repeats, finite probability in ``(0, 1]``; then the GF(2) XOR of the chosen
    mechanisms' detector sets must be empty and of their observable sets
    non-empty.

    **What True proves:** the model contains a logical fault of this weight
    (number of mechanisms), so its fault distance in mechanism count is at most
    ``weight``. It proves nothing about smaller logical faults and certifies no
    distance. Cost: one flatten plus time linear in the targets of the chosen
    mechanisms.
    """
    from emlint.checks.distance import _distance_search_model
    from emlint.frontends import from_stim_dem

    if isinstance(model, stim.DetectorErrorModel):
        model = from_stim_dem(model)
    elif not isinstance(model, ErrorModel):
        raise TypeError(
            f"Unsupported model type {type(model).__name__}. "
            "Pass an emlint.ErrorModel or a stim.DetectorErrorModel."
        )

    return _xor_witness(_distance_search_model(model).flattened(), indices)
