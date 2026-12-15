"""``emlint equiv``: compare two detector error models (DEMs).

The relation: two DEMs are *equivalent* iff Stim's sampler gives identically
distributed detector and observable records for both, which holds iff their
normal forms agree (one line per nonempty effective target set, XOR-folded
rate, zero-rate lines dropped) for rates in ``[0, 1/2)``. ``equivalent`` and
``close`` cover the sampled distribution and any *fixed* decoder; a decoder
rebuilt from each DEM's mechanism list or ``^`` decomposition hints is covered
only by ``same-mechanisms``. The public entry
point is :func:`emlint.equiv` (``emlint/equiv/ladder.py``), which reports the
five-level ladder ``identical`` / ``same-mechanisms`` /
``same-decomposition`` / ``equivalent`` / ``close``.

The other modules (``term``, ``parser``, ``signature``, ``robust``,
``isomorphism``, ``alignment``, ``verify``) are internal: only
:func:`emlint.equiv` and its result types are documented.
"""

from __future__ import annotations
