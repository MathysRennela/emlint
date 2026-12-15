"""The ``ErrorModel`` representation of a detector error model.

``ErrorModel`` holds detectors, observables and error mechanisms
(``ErrorMechanism``), with ``REPEAT`` blocks kept symbolic as ``RepeatBlock``
until a check asks for the flattened mechanisms. The ``validate_*`` helpers
check the identifiers and metadata a frontend or caller supplies.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
import math
import numbers


def _validate_exact_int(value: object, label: str) -> None:
    """Require an integer field without accepting booleans as integers."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{label} must be an exact integer")


def _validate_ids(values: Collection[object], label: str) -> None:
    """Require every identifier in a collection to be a non-negative integer."""
    for value in values:
        if type(value) is int and value >= 0:
            continue
        _validate_exact_int(value, f"{label} ID")
        if isinstance(value, int) and value < 0:
            raise ValueError(f"{label} ID must be non-negative")


def validate_shifted_ids(values: Collection[int], offset: int, label: str) -> None:
    """Reject detector IDs that become negative after one scope offset."""
    for value in values:
        absolute = value + offset
        if absolute < 0:
            raise ValueError(f"{label} ID becomes negative after applying offset")


def validate_progression_ids(
    values: Collection[int], start: int, stride: int, count: int, label: str
) -> None:
    """Reject negative IDs at both endpoints of a symbolic progression."""
    if count == 0:
        return
    validate_shifted_ids(values, start, label)
    if count > 1:
        validate_shifted_ids(values, start + (count - 1) * stride, label)


def _coerce_rate(value: object, label: str) -> float:
    """Return ``value`` as a finite non-negative float, rejecting booleans."""
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        raise TypeError(f"{label} must be a real number (got {value!r})")
    try:
        rate = float(value)
    except OverflowError:
        raise ValueError(f"{label} is too large to be a rate (got {value!r})") from None
    if not math.isfinite(rate) or rate < 0:
        raise ValueError(f"{label} must be finite and non-negative (got {value!r})")
    return rate


def normalize_allowed_rates(value: object) -> list[float] | None:
    """Validate ``allowed_rates`` metadata and return it as a list of floats.

    Accepts ``None`` or any re-iterable, non-string collection of real numbers
    (lists, tuples, NumPy arrays). Single-pass iterators are rejected because a
    model's metadata is validated more than once.
    """
    if value is None:
        return None
    if isinstance(value, (str, bytes, Mapping, Iterator)) or not isinstance(
        value, Iterable
    ):
        raise TypeError("allowed_rates must be a collection of numbers or None")
    return [
        _coerce_rate(rate, f"allowed_rates[{idx}]") for idx, rate in enumerate(value)
    ]


def validate_channel_spec(value: object) -> None:
    """Require ``channel_spec`` metadata to be a mapping or ``None``."""
    if value is not None and not isinstance(value, Mapping):
        raise TypeError(
            f"channel_spec must be a mapping or None (got {type(value).__name__})"
        )


def _shift_target_label(label: str, offset: int) -> str:
    """Shift a ``"D<n>"`` target label by *offset*; leave ``"L<n>"`` labels alone."""
    if offset and label.startswith("D"):
        return f"D{int(label[1:]) + offset}"
    return label


def _validate_target_label(label: str, path: str) -> None:
    """Require a repeated-target label to be a canonical DEM target identifier."""
    if (
        len(label) < 2
        or label[0] not in "DL"
        or not label[1:].isascii()
        or not label[1:].isdigit()
    ):
        raise ValueError(f"{path} must be a D<n> or L<n> target label")


@dataclass(frozen=True)
class ErrorMechanism:
    """A single error mechanism, e.g. "X error on qubit 3 with probability 0.01"."""

    probability: float
    detectors: frozenset[int]
    observables: frozenset[int]
    # Per-^ component signatures from a decomposed error instruction.
    # Each element is (detectors, observables) for one component; empty when
    # the instruction carried no separator targets. Component detector IDs are
    # stored with the same scoping as `detectors` (relative inside repeat bodies).
    decomposition_hints: tuple[tuple[frozenset[int], frozenset[int]], ...] = ()
    # Target labels that appeared more than once in this instruction's raw target
    # list, e.g. ("D0", "L1") for "error(0.1) D0 D0 D1 L1 L1". The XOR fold has
    # already cancelled the repetition in `detectors`/`observables`; this field
    # preserves the fact that the DEM text repeated a target, which readers
    # disagree about (parity cancellation vs self-loop vs kept twice). Detector
    # labels are stored with the same scoping as `detectors` (relative inside
    # repeat bodies).
    repeated_targets: tuple[str, ...] = ()
    # Raw detector-target counts per instruction component. Unlike `detectors`
    # and `decomposition_hints`, these counts do not parity-fold repetitions.
    # Empty for hand-built mechanisms that do not carry source target metadata.
    component_detector_target_counts: tuple[int, ...] = ()

    def shifted(self, offset: int) -> ErrorMechanism:
        """Return a copy with detector IDs translated by ``offset``.

        Decomposition-hint component detector IDs and repeated-target detector
        labels shift identically so provenance stays consistent with ``detectors``.
        """
        if offset == 0:
            return self
        # Hot path: called once per flattened mechanism. List comprehensions
        # and skipping empty fields are measurably faster than generators here.
        hints = self.decomposition_hints
        repeated = self.repeated_targets
        return ErrorMechanism(
            self.probability,
            frozenset([d + offset for d in self.detectors]),
            self.observables,
            (
                tuple(
                    [
                        (frozenset([d + offset for d in cdets]), cobs)
                        for cdets, cobs in hints
                    ]
                )
                if hints
                else ()
            ),
            (
                tuple([_shift_target_label(label, offset) for label in repeated])
                if repeated
                else ()
            ),
            self.component_detector_target_counts,
        )


@dataclass(frozen=True)
class RepeatBlock:
    """A repeat block structure, containing a body repeated N times.

    The body is a tuple of ErrorMechanism or nested RepeatBlock nodes.
    This preserves the tree structure of the DEM for the Repeat Rule (v0.2).

    Attributes:
        body: tuple of error mechanisms and/or nested repeat blocks, in order.
            ErrorMechanism.detectors stores IDs that are relative to the start of
            the body scope (i.e. starting from 0 for each independent body walk).
            The absolute ID for mechanism m in iteration k is:
                m.det_id + absolute_start_offset + k * detector_offset_per_iteration.
        count: positive integer, the repetition count.
        detector_offset_per_iteration: total detector index shift accumulated by
            all shift_detectors instructions in one pass of the body. Zero for
            repeat blocks that contain no shift_detectors.
        absolute_start_offset: the cumulative detector index offset at the point
            where this block appears in its parent scope (i.e. the sum of all
            shifts preceding it in the same scope). For top-level blocks this is
            the global accumulated shift; for body blocks it is the accumulated
            shift within the parent body. Used by flattened() to compute the
            correct absolute ID for iteration 0.
    """

    body: tuple[ErrorMechanism | RepeatBlock, ...]
    count: int
    detector_offset_per_iteration: int = 0
    absolute_start_offset: int = 0


# Accepted ``fault_provenance`` declarations, in documentation order. Shared
# by ``ErrorModel`` validation and the context schema, so an invalid value is
# rejected as invalid configuration before any input is read.
FAULT_PROVENANCE_VALUES: tuple[str, ...] = (
    "elementary",
    "undecomposed",
    "graphlike",
    "decomposed",
    "transformed",
    "unknown",
)


@dataclass
class ErrorModel:
    """Frontend-agnostic error model. All checks operate on this."""

    detectors: set[int]
    observables: set[int]
    error_mechanisms: list[ErrorMechanism | RepeatBlock]
    # Maps detector index → coordinate tuple, e.g. {17: (1.0, 0.0, 2.0)}.
    # Populated when the DEM carries detector() coordinate annotations.
    # Empty for DEMs that omit coordinates.
    detector_coords: dict[int, tuple[float, ...]] = field(default_factory=dict)
    unknown_instructions: list[str] = field(default_factory=list)
    # Provenance: number of logical observables the source declared, when that
    # count is known independently of the DEM text (e.g. from a circuit or
    # corpus metadata). None when unknown, in which case `observables` is the
    # full declared set. Used to close the single-observable blind spot where a
    # dropped last-referencer makes `stim` report zero observables and the
    # coverage check would otherwise pass vacuously.
    expected_observables: int | None = None
    # Exact source-declared detector IDs, when known. Sparse labels are allowed;
    # when set, these (plus detectors with coordinates) are the detector set that
    # checks such as ``sensitivity`` evaluate, instead of Stim's inferred range.
    expected_detector_ids: frozenset[int] | None = None
    fault_provenance: str | None = None
    transformation_note: str | None = None
    # Provenance for the circuit-generation / DEM-conversion path, when the DEM
    # was produced from (or checked against) a circuit. Records where the source
    # circuit came from, which tool converted it to a DEM, and that tool's
    # version, so a faulty upstream conversion (e.g. stimcirq) cannot be
    # mistaken for a DEM defect. None when unknown.
    circuit_generation_path: str | None = None
    circuit_converter: str | None = None
    circuit_converter_version: str | None = None
    # Declared noise-channel specification for metadata-gated rate checks: the
    # compiler's channel kind and parameter (e.g. {"kind": "depolarizing1",
    # "p": 0.001}), from which independent per-mechanism priors are derived.
    # None when the DEM carries no trusted channel declaration.
    channel_spec: dict | None = None
    # Declared allowed mechanism rates for published rule-set noise models
    # (e.g. SI1000/SD6, where every rate is a fixed multiple of one parameter).
    # None when no rule-set rate set is declared.
    allowed_rates: list[float] | None = None

    def _validate_tree(self) -> None:
        """Validate the repeat tree before any traversal can silently skip data."""
        if self.expected_observables is not None:
            if isinstance(self.expected_observables, bool) or not isinstance(
                self.expected_observables, int
            ):
                raise TypeError("expected_observables must be an integer or None")
            if self.expected_observables < 0:
                raise ValueError("expected_observables must be non-negative")
        if self.expected_detector_ids is not None:
            if not isinstance(self.expected_detector_ids, frozenset):
                raise TypeError("expected_detector_ids must be a frozenset or None")
            _validate_ids(self.expected_detector_ids, "expected detector")
        if self.fault_provenance is not None:
            if not isinstance(self.fault_provenance, str):
                raise TypeError("fault_provenance must be a string or None")
            if self.fault_provenance not in FAULT_PROVENANCE_VALUES:
                raise ValueError(
                    "fault_provenance must be one of elementary, undecomposed, "
                    "graphlike, decomposed, transformed, unknown, or None"
                )
        if self.transformation_note is not None and not isinstance(
            self.transformation_note, str
        ):
            raise TypeError("transformation_note must be a string or None")
        for _field in (
            "circuit_generation_path",
            "circuit_converter",
            "circuit_converter_version",
        ):
            _value = getattr(self, _field)
            if _value is not None and not isinstance(_value, str):
                raise TypeError(f"{_field} must be a string or None")
            if isinstance(_value, str) and not _value.strip():
                raise ValueError(f"{_field} must be a non-empty string or None")
        _validate_ids(self.detectors, "model detector")
        _validate_ids(self.observables, "model observable")
        validate_channel_spec(self.channel_spec)
        normalize_allowed_rates(self.allowed_rates)

        def validate_item(item: ErrorMechanism | RepeatBlock, path: str) -> None:
            if type(item) is ErrorMechanism or isinstance(item, ErrorMechanism):
                prob = item.probability
                if type(prob) is not float and (
                    isinstance(prob, bool) or not isinstance(prob, (int, float))
                ):
                    raise TypeError(f"{path} probability must be numeric")
                _validate_ids(item.detectors, f"{path} detector")
                if item.observables:
                    _validate_ids(item.observables, f"{path} observable")
                hints = item.decomposition_hints
                if type(hints) is not tuple:
                    raise TypeError(f"{path} decomposition_hints must be a tuple")
                if hints:
                    for ci, (cdets, cobs) in enumerate(hints):
                        _validate_ids(
                            cdets, f"{path} decomposition_hints[{ci}] detector"
                        )
                        if cobs:
                            _validate_ids(
                                cobs, f"{path} decomposition_hints[{ci}] observable"
                            )
                rep = item.repeated_targets
                if type(rep) is not tuple:
                    raise TypeError(f"{path} repeated_targets must be a tuple")
                if rep:
                    for ri, label in enumerate(rep):
                        if not isinstance(label, str):
                            raise TypeError(
                                f"{path} repeated_targets[{ri}] must be a string"
                            )
                        _validate_target_label(label, f"{path} repeated_targets[{ri}]")
                counts = item.component_detector_target_counts
                if type(counts) is not tuple:
                    raise TypeError(
                        f"{path} component_detector_target_counts must be a tuple"
                    )
                if counts:
                    for ci, count in enumerate(counts):
                        if type(count) is int and count >= 0:
                            continue
                        _validate_exact_int(
                            count, f"{path} component_detector_target_counts[{ci}]"
                        )
                        if count < 0:
                            raise ValueError(
                                f"{path} component_detector_target_counts[{ci}] "
                                "must be non-negative"
                            )
                    expected_count = len(hints) or 1
                    if len(counts) != expected_count:
                        raise ValueError(
                            f"{path} component_detector_target_counts must have "
                            f"{expected_count} entries"
                        )
                return
            if not isinstance(item, RepeatBlock):
                raise TypeError(f"{path} must be an ErrorMechanism or RepeatBlock")
            _validate_exact_int(item.count, f"{path} count")
            if item.count < 0:
                raise ValueError(f"{path} count must be non-negative")
            _validate_exact_int(
                item.detector_offset_per_iteration,
                f"{path} detector_offset_per_iteration",
            )
            _validate_exact_int(
                item.absolute_start_offset, f"{path} absolute_start_offset"
            )
            if not isinstance(item.body, tuple):
                raise TypeError(f"{path} body must be a tuple")
            for index, child in enumerate(item.body):
                validate_item(child, f"{path}.body[{index}]")

        if not isinstance(self.error_mechanisms, list):
            raise TypeError("error_mechanisms must be a list")
        for index, item in enumerate(self.error_mechanisms):
            validate_item(item, f"error_mechanisms[{index}]")

    def iter_flattened(self) -> Iterator[ErrorMechanism]:
        """Lazily yield absolute mechanisms without materializing the flat list."""
        self._validate_tree()
        yield from self._iter_flattened_unchecked()

    def flattened(self) -> list[ErrorMechanism]:
        """Recursively expand the mechanism tree to a flat list.

        Semantics: equivalent to calling dem.flattened() on the source DEM.
        For each RepeatBlock with absolute_start_offset=A, count=N, and
        detector_offset_per_iteration=S, iteration k's body is walked with a
        scope_offset of A + k*S (plus any outer scope_offset from a containing
        block). ErrorMechanism.detectors stores IDs that are scope-relative, so
        the final absolute ID is d + scope_offset.

        Returns:
            A flat list of ErrorMechanism objects with absolute detector indices,
            with all RepeatBlock nesting fully expanded.
        """
        self._validate_tree()
        return list(self._iter_flattened_unchecked())

    def _iter_flattened_unchecked(self) -> Iterator[ErrorMechanism]:
        """Lazily expand a tree after the caller completed validation."""

        def walk(
            items: (
                tuple[ErrorMechanism | RepeatBlock, ...]
                | list[ErrorMechanism | RepeatBlock]
            ),
            scope_offset: int,
        ) -> Iterator[ErrorMechanism]:
            for item in items:
                if isinstance(item, ErrorMechanism):
                    if scope_offset:
                        validate_shifted_ids(
                            item.detectors, scope_offset, "absolute detector"
                        )
                        yield item.shifted(scope_offset)
                    else:
                        yield item
                elif isinstance(item, RepeatBlock):
                    for k in range(item.count):
                        yield from walk(
                            item.body,
                            scope_offset
                            + item.absolute_start_offset
                            + k * item.detector_offset_per_iteration,
                        )

        yield from walk(self.error_mechanisms, 0)
