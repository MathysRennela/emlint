"""Circuit context: a circuit with its lowered DEM.

``frontend.from_circuit`` builds a :class:`CircuitContext`; the circuit checks
accept one wherever they accept a circuit.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Any

import stim

from emlint.model import ErrorModel

_DemLoader = Callable[
    [], tuple["stim.DetectorErrorModel | None", ErrorModel | None, str | None]
]
_LAZY_FIELDS = frozenset({"dem", "model", "dem_error"})


@dataclasses.dataclass(frozen=True)
class CircuitContext:
    """Immutable container tying a ``stim.Circuit`` to its lowered DEM.

    When built via :func:`from_circuit`, DEM lowering (``dem``, ``model``,
    ``dem_error``) is deferred until one of those fields is first accessed, so
    pure circuit checks pay no DEM-conversion cost.
    """

    # A stim.Circuit, or a deltakit_stim.Circuit when the frontend fell back
    # to Deltakit-Stim syntax (leakage instructions).
    circuit: "stim.Circuit | Any"
    dem: "stim.DetectorErrorModel | None" = None
    model: ErrorModel | None = None
    dem_options: Mapping[str, Any] = dataclasses.field(
        default_factory=lambda: MappingProxyType({})
    )
    dem_error: str | None = None
    _dem_loader: _DemLoader | None = dataclasses.field(
        default=None, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        if not isinstance(self.dem_options, MappingProxyType):
            object.__setattr__(
                self, "dem_options", MappingProxyType(dict(self.dem_options))
            )

    def __getattribute__(self, name: str) -> Any:
        if name in _LAZY_FIELDS:
            loader = object.__getattribute__(self, "_dem_loader")
            if loader is not None:
                dem, model, dem_error = loader()
                object.__setattr__(self, "dem", dem)
                object.__setattr__(self, "model", model)
                object.__setattr__(self, "dem_error", dem_error)
                object.__setattr__(self, "_dem_loader", None)
        return object.__getattribute__(self, name)
