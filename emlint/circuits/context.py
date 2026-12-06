"""Circuit context: a circuit with its lowered DEM.

``frontend.from_circuit`` builds a :class:`CircuitContext`; the circuit checks
accept one wherever they accept a circuit.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

import stim

from emlint.model import ErrorModel


@dataclasses.dataclass(frozen=True)
class CircuitContext:
    """Immutable container tying a ``stim.Circuit`` to its lowered DEM."""

    # A stim.Circuit, or a deltakit_stim.Circuit when the frontend fell back
    # to Deltakit-Stim syntax (leakage instructions).
    circuit: "stim.Circuit | Any"
    dem: "stim.DetectorErrorModel | None"
    model: ErrorModel | None
    dem_options: Mapping[str, Any] = dataclasses.field(
        default_factory=lambda: MappingProxyType({})
    )
    dem_error: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.dem_options, MappingProxyType):
            object.__setattr__(
                self, "dem_options", MappingProxyType(dict(self.dem_options))
            )
