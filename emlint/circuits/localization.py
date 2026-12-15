"""Circuit-to-DEM fault localization diagnostic.

Given the circuit that produced a DEM, report the circuit instruction(s)
responsible for a flagged DEM mechanism. This is a *diagnostic*, not a check:
it returns no ``PropertyResult``, borrows no severity, and has no exit-code
effect. The CLI runs it only on explicit request
(``emlint check DEM --localize CIRCUIT``) and carries its output in the
report-level ``Report.diagnostics["localization"]`` block, outside the results
list; a DEM run without ``--localize`` never calls this module.

Soundness guard. ``stim``'s
``explain_detector_error_model_errors`` cannot detect a mismatched circuit: fed
a circuit that did not produce the DEM it returns *wrong* locations as well as
empty ones, without warning. So the pairing is established first, by a
positive identity check on canonicalized DEM text (never ``stim``'s ``==``):
the DEM is re-derived from the circuit under the declared generation options
and compared as text. Text equality is sound for every option combination: an
equal text *is* the DEM this circuit produces under those options. What varies
per option combination is only whether a pairing can be established at all.

Four outcomes per flagged mechanism instance:

- ``localized`` — pairing verified; at least one circuit fault produces exactly
  this mechanism's symptoms. The location is a *location*, never a claim that
  the circuit is correct or incorrect. Matching is by symptom set (folded
  detectors and observables), so DEM instructions with identical symptoms —
  including decompositions with the same total symptoms — share locations.
  By default one representative fault is reported: the producing fault with
  the largest probability (stim's own representative on a tie or when a
  fault's probability is unknown, e.g. heralded noise); pass
  ``representative_only=False`` to list every producing fault.
- ``unexplained`` — pairing verified and the mechanism is in the DEM, but no
  single circuit fault produces it (it needs more than one fault). Not a
  negative verdict, and not "wrong circuit".
- ``blocked`` — the pairing is unverified and ``stim`` *did* return a location;
  it is suppressed entirely, because under skew such locations can be wrong.
- ``skipped`` — no pairing established (identity check failed, or nothing to
  localize); ``stim`` is not consulted, or returned nothing.

Mechanism strings come from ``counter_example_data["mechanisms"]``, which name
*templates*: inside a ``REPEAT`` body they use body-relative detector indices.
A template is therefore matched against the paired DEM's instructions as
written and expanded to every absolute instance (one entry per instance, with
its iteration path); it is never looked up as if its indices were absolute.
"""

from __future__ import annotations

import dataclasses
import math
import re
from types import MappingProxyType
from collections.abc import Iterable, Mapping
from typing import Any, Literal

import stim

from emlint.report import Report

LocalizationStatus = Literal["localized", "unexplained", "blocked", "skipped"]
PairingStatus = Literal["verified", "mismatch", "unverified"]

LOCALIZATION_STATUSES: tuple[LocalizationStatus, ...] = (
    "localized",
    "unexplained",
    "blocked",
    "skipped",
)

# Upper bound on template-instance expansion per mechanism. Exceeding it yields
# an explicit ``skipped`` entry, never a truncated list.
_MAX_INSTANCES = 10_000

_MECH_RE = re.compile(r"^\s*error\(([^)]*)\)((?:\s+(?:D\d+|L\d+|\^))*)\s*$")
# Detector-only witnesses: mechanism_time_span ("... has temporal span ...";
# restricted to one class through a deprecated alias, "... has spatial
# distance ..." or "... has bulk temporal span ...") names a mechanism by its
# probability and detectors only. Both properties depend on detector
# coordinates alone, so every DEM instruction with that probability and those
# detectors (whatever its observables) violates the property; matching them
# with an observable wildcard localizes exactly the flagged instances.
_DETECTOR_ONLY_RE = re.compile(
    r"^\s*error\(([^)]*)\)((?:\s+D\d+)+)\s+has\s+"
    r"(?:spatial distance|(?:bulk )?temporal span)\b"
)

# (probability, folded detectors, folded observables); observables None means
# "any" (a detector-only witness, see _DETECTOR_ONLY_RE).
_MechKey = tuple[float, frozenset[int], frozenset[int] | None]


@dataclasses.dataclass(frozen=True)
class Pairing:
    """Outcome of the circuit/DEM identity check.

    ``tolerance`` is ``None`` for the default exact canonical-text check, or the
    declared relative probability tolerance of an opt-in structural check.
    """

    status: PairingStatus
    dem_options: Mapping[str, Any]
    reason: str
    tolerance: float | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.dem_options, MappingProxyType):
            object.__setattr__(
                self, "dem_options", MappingProxyType(dict(self.dem_options))
            )


@dataclasses.dataclass(frozen=True)
class CircuitLocation:
    """One circuit fault, copied out of a ``stim.CircuitErrorLocation``."""

    tick_offset: int
    # Outermost frame first; the last entry is the instruction itself.
    instruction_offsets: tuple[int, ...]
    iteration_indices: tuple[int, ...]
    flipped_pauli_product: tuple[str, ...]
    flipped_measurement: str | None
    text: str

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready form (tuples become lists)."""
        return {
            "tick_offset": self.tick_offset,
            "instruction_offsets": list(self.instruction_offsets),
            "iteration_indices": list(self.iteration_indices),
            "flipped_pauli_product": list(self.flipped_pauli_product),
            "flipped_measurement": self.flipped_measurement,
            "text": self.text,
        }


@dataclasses.dataclass(frozen=True)
class Localization:
    """Localization outcome for one instance of one flagged mechanism."""

    mechanism: str
    status: LocalizationStatus
    reason: str
    # Absolute (flattened) instance text, or None when no instance was found.
    instance: str | None = None
    # REPEAT iteration index per nesting level of the instance (outermost first).
    iteration: tuple[int, ...] = ()
    # Non-empty only when status == "localized".
    locations: tuple[CircuitLocation, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready form. ``locations`` is empty unless ``localized``."""
        return {
            "mechanism": self.mechanism,
            "status": self.status,
            "reason": self.reason,
            "instance": self.instance,
            "iteration": list(self.iteration),
            "locations": [loc.to_dict() for loc in self.locations],
        }


@dataclasses.dataclass(frozen=True)
class LocalizationReport:
    pairing: Pairing
    entries: tuple[Localization, ...]
    # Failing verdicts whose findings carry no ``mechanisms`` list and were
    # therefore not localized (disclosed so the omission is never silent).
    unconsumed_results: tuple[str, ...] = ()

    def counts(self) -> dict[str, int]:
        """Per-status counts plus the denominator (total entries)."""
        out: dict[str, int] = {status: 0 for status in LOCALIZATION_STATUSES}
        for entry in self.entries:
            out[entry.status] += 1
        out["denominator"] = len(self.entries)
        return out

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready form of the whole diagnostic.

        ``counts`` always carries all four statuses plus the denominator, so a
        consumer never has to infer a zero from a missing key.
        """
        return {
            "pairing": {
                "status": self.pairing.status,
                "reason": self.pairing.reason,
                "tolerance": self.pairing.tolerance,
                "dem_options": dict(self.pairing.dem_options),
            },
            "counts": self.counts(),
            "entries": [entry.to_dict() for entry in self.entries],
            "unconsumed_results": list(self.unconsumed_results),
        }


# ---------------------------------------------------------------------------
# Pairing
# ---------------------------------------------------------------------------


def canonical_dem_text(dem: stim.DetectorErrorModel | str) -> str:
    """Canonical text of a DEM: parsed by ``stim`` and re-serialized.

    Used for the identity check instead of ``stim.DetectorErrorModel.__eq__``,
    which is not relied on to compare DEMs by value.
    """
    if isinstance(dem, str):
        dem = stim.DetectorErrorModel(dem)
    return str(dem)


def _flat_instructions(dem: stim.DetectorErrorModel) -> list[stim.DemInstruction]:
    """The flattened instruction stream (``flattened()`` has no repeat blocks)."""
    flat = dem.flattened()
    out = []
    for i in range(len(flat)):
        inst = flat[i]
        if isinstance(inst, stim.DemInstruction):
            out.append(inst)
    return out


def _structural_deviation(
    derived: stim.DetectorErrorModel, supplied: stim.DetectorErrorModel
) -> float | None:
    """Largest relative probability deviation between two DEMs whose flattened
    instruction streams are otherwise identical, or ``None`` if they are not.

    Instruction count, order, types, targets and every non-probability argument
    (detector coordinates, shifts) must match exactly; only ``error``
    probabilities may differ. Mirrors the structural test qldpc-challenge uses
    to accept honest artifacts serialized on another machine
    (``verify/circuit_tools.py::dem_matches``).
    """
    a = _flat_instructions(derived)
    b = _flat_instructions(supplied)
    if len(a) != len(b):
        return None
    worst = 0.0
    for x, y in zip(a, b):
        if x.type != y.type:
            return None
        if [str(t) for t in x.targets_copy()] != [str(t) for t in y.targets_copy()]:
            return None
        ax, ay = x.args_copy(), y.args_copy()
        if len(ax) != len(ay):
            return None
        if x.type != "error":
            if ax != ay:
                return None
            continue
        for p, q in zip(ax, ay):
            scale = max(abs(p), abs(q))
            if scale == 0.0:
                continue
            if p != p or q != q:  # NaN never matches
                return None
            worst = max(worst, abs(p - q) / scale)
    return worst


def verify_pairing(
    circuit: stim.Circuit,
    dem: stim.DetectorErrorModel | str | None,
    *,
    pairing_tolerance: float | None = None,
    **dem_options: Any,
) -> Pairing:
    """Positive identity check: does ``circuit`` produce exactly ``dem``?

    ``dem_options`` are the declared ``stim.Circuit.detector_error_model``
    options; they are never guessed. By default a pairing is ``verified`` only
    when the re-derived DEM's canonical text equals the supplied DEM's.

    ``pairing_tolerance`` (opt-in, a relative tolerance in ``[0, 1)``) also
    accepts a supplied DEM whose flattened structure is identical and whose
    probabilities agree to within that relative tolerance: DEMs serialized on
    another machine can differ in the last digits. Localization stays sound
    under it, because mechanisms are matched by their exact symptom sets; the
    accepted deviation is reported in the pairing reason.
    """
    options = dict(dem_options)
    tol = pairing_tolerance
    if tol is not None and not (0.0 <= tol < 1.0):
        raise ValueError(f"pairing_tolerance must be in [0, 1), got {tol!r}")
    if dem is None:
        return Pairing("unverified", options, "no DEM supplied to compare against", tol)
    try:
        supplied_dem = (
            dem
            if isinstance(dem, stim.DetectorErrorModel)
            else (stim.DetectorErrorModel(dem))
        )
        supplied = canonical_dem_text(supplied_dem)
    except ValueError as exc:
        return Pairing(
            "unverified", options, f"supplied DEM does not parse: {exc}", tol
        )
    try:
        derived_dem = circuit.detector_error_model(**options)
        derived = canonical_dem_text(derived_dem)
    except (ValueError, TypeError) as exc:
        return Pairing(
            "unverified",
            options,
            f"circuit cannot be lowered under the declared options: {exc}",
            tol,
        )
    if derived == supplied:
        return Pairing("verified", options, "canonical DEM text identical", tol)
    if tol is not None:
        deviation = _structural_deviation(derived_dem, supplied_dem)
        if deviation is not None and deviation <= tol:
            return Pairing(
                "verified",
                options,
                "structure identical; error probabilities within relative "
                f"tolerance {tol:g} (largest relative deviation {deviation:.3g})",
                tol,
            )
        detail = (
            "structure differs"
            if deviation is None
            else f"largest relative probability deviation {deviation:.3g} "
            f"exceeds the tolerance {tol:g}"
        )
        return Pairing(
            "mismatch",
            options,
            "DEM re-derived from the circuit under the declared options differs "
            f"from the supplied DEM ({detail})",
            tol,
        )
    return Pairing(
        "mismatch",
        options,
        "DEM re-derived from the circuit under the declared options differs "
        "from the supplied DEM",
    )


# ---------------------------------------------------------------------------
# Mechanism parsing and template expansion
# ---------------------------------------------------------------------------


def _error_targets(inst: stim.DemInstruction) -> list[stim.DemTarget]:
    """Targets of an ``error`` instruction (always ``DemTarget`` there; the
    ``int`` members of ``targets_copy``'s union belong to ``shift_detectors``)."""
    return [t for t in inst.targets_copy() if isinstance(t, stim.DemTarget)]


def _fold(targets: Iterable[stim.DemTarget], offset: int = 0) -> tuple[
    frozenset[int],
    frozenset[int],
]:
    dets: set[int] = set()
    obs: set[int] = set()
    for t in targets:
        if t.is_relative_detector_id():
            dets ^= {t.val + offset}
        elif t.is_logical_observable_id():
            obs ^= {t.val}
    return frozenset(dets), frozenset(obs)


def _parse_mechanism(mechanism: str | stim.DemInstruction) -> _MechKey:
    if isinstance(mechanism, stim.DemInstruction):
        if mechanism.type != "error":
            raise ValueError(f"not an error instruction: {mechanism}")
        dets, obs = _fold(_error_targets(mechanism))
        return float(mechanism.args_copy()[0]), dets, obs
    match = _MECH_RE.match(mechanism)
    if match is None:
        detector_only = _DETECTOR_ONLY_RE.match(mechanism)
        if detector_only is None:
            raise ValueError(f"unrecognised mechanism string: {mechanism!r}")
        dets_only: set[int] = set()
        for token in detector_only.group(2).split():
            dets_only ^= {int(token[1:])}
        return float(detector_only.group(1)), frozenset(dets_only), None
    probability = float(match.group(1))
    dets: set[int] = set()
    obs: set[int] = set()
    for token in match.group(2).split():
        if token.startswith("D"):
            dets ^= {int(token[1:])}
        elif token.startswith("L"):
            obs ^= {int(token[1:])}
    return probability, frozenset(dets), frozenset(obs)


@dataclasses.dataclass(frozen=True)
class _Instance:
    instruction: stim.DemInstruction  # absolute targets
    iteration: tuple[int, ...]


class _BudgetExceeded(Exception):
    pass


def _matches(actual: _MechKey, key: _MechKey) -> bool:
    """Whether a DEM instruction's key matches a requested key (wildcard obs)."""
    if key[2] is None:
        return actual[:2] == key[:2]
    return actual == key


def _expand(dem: stim.DetectorErrorModel, key: _MechKey) -> list[_Instance]:
    """Every absolute instance named by ``key`` in ``dem``.

    ``key`` is first read as a *template* (indices as written, which is how
    template-local checks name mechanisms inside ``REPEAT`` bodies) and
    expanded to every absolute instance. If no template matches, it is read as
    an *absolute* (flattened) instance, which is how ``duplicates`` names
    mechanisms: only the instance whose shifted targets equal the witness is
    returned. Either way every returned instance is a real instruction of
    ``dem`` with exactly the witnessed probability and targets, reported with
    its iteration path. Which reading a witness needs is a per-check fact;
    until it is declared per check, a witness that matches both readings is
    read as a template (the shipped behavior).

    If neither reading matches a line, ``key`` is read as an *event*: the
    absolute target set at the exclusive-or (XOR) fold of the rates of every
    line that flips exactly it, which is how ``high_probability_mechanisms``
    names what it flags. The event resolves to all of those lines when their
    folded rate equals the witnessed one to 1e-9 relative (the witness prints
    12 significant digits).
    """
    templates: list[_Instance] = []
    absolutes: list[_Instance] = []
    event_lines: list[_Instance] = []
    visited = 0

    def walk(block: stim.DetectorErrorModel, offset: int, path: tuple[int, ...]) -> int:
        nonlocal visited
        for inst in block:
            visited += 1
            if (
                visited > _MAX_INSTANCES * 100
                or len(templates) > _MAX_INSTANCES
                or len(absolutes) > _MAX_INSTANCES
            ):
                raise _BudgetExceeded
            if isinstance(inst, stim.DemRepeatBlock):
                body = inst.body_copy()
                for i in range(inst.repeat_count):
                    offset = walk(body, offset, (*path, i))
            elif inst.type == "error":
                targets = _error_targets(inst)
                p = float(inst.args_copy()[0])
                as_template = _matches((p, *_fold(targets)), key)
                as_absolute = _matches((p, *_fold(targets, offset)), key)
                as_event = _matches((key[0], *_fold(targets, offset)), key)
                if as_template or as_absolute or as_event:
                    shifted = [
                        (
                            stim.DemTarget.relative_detector_id(t.val + offset)
                            if t.is_relative_detector_id()
                            else t
                        )
                        for t in targets
                    ]
                    instance = _Instance(
                        stim.DemInstruction("error", [p], shifted), path
                    )
                    if as_template:
                        templates.append(instance)
                    if as_absolute:
                        absolutes.append(instance)
                    if as_event:
                        event_lines.append(instance)
                        if len(event_lines) > _MAX_INSTANCES:
                            raise _BudgetExceeded
            elif inst.type == "shift_detectors":
                shift = inst.targets_copy()[0]
                offset += shift if isinstance(shift, int) else shift.val
        return offset

    walk(dem, 0, ())
    if templates or absolutes:
        return templates or absolutes
    folded = 0.0
    for line in event_lines:
        q = float(line.instruction.args_copy()[0])
        folded = folded + q - 2.0 * folded * q
    if event_lines and math.isclose(folded, key[0], rel_tol=1e-9, abs_tol=0.0):
        return event_lines
    return []


def _symptom(terms: Iterable[stim.DemTargetWithCoords]) -> tuple[
    frozenset[int],
    frozenset[int],
]:
    return _fold(t.dem_target for t in terms)


def _location(loc: stim.CircuitErrorLocation) -> CircuitLocation:
    measured = loc.flipped_measurement
    return CircuitLocation(
        tick_offset=loc.tick_offset,
        instruction_offsets=tuple(f.instruction_offset for f in loc.stack_frames),
        iteration_indices=tuple(f.iteration_index for f in loc.stack_frames),
        flipped_pauli_product=tuple(str(t) for t in loc.flipped_pauli_product),
        flipped_measurement=None if measured is None else str(measured),
        text=str(loc),
    )


_PAULI_INDEX = {"I": 0, "X": 1, "Y": 2, "Z": 3}


def _fault_probability(loc: stim.CircuitErrorLocation) -> float | None:
    """Probability of this single fault component, or ``None`` when unknown.

    Covers the Pauli channels, ``CORRELATED_ERROR`` and measurement-flip
    noise. Heralded and ``ELSE_CORRELATED_ERROR`` faults (whose argument is a
    conditional probability) are unknown.
    """
    inst = loc.instruction_targets
    gate, args = inst.gate, list(inst.args)
    # Read the Pauli letter and qubit from the target itself: its string form
    # carries ``[coords ...]`` when the circuit declares QUBIT_COORDS.
    paulis = [
        (t.gate_target.pauli_type, t.gate_target.value)
        for t in loc.flipped_pauli_product
    ]
    if gate in {"X_ERROR", "Y_ERROR", "Z_ERROR", "E", "CORRELATED_ERROR"}:
        return args[0] if args else None
    if gate == "DEPOLARIZE1":
        return args[0] / 3
    if gate == "DEPOLARIZE2":
        return args[0] / 15
    if gate == "PAULI_CHANNEL_1" and len(paulis) == 1 and len(args) == 3:
        index = _PAULI_INDEX.get(paulis[0][0], 0)
        return args[index - 1] if index else None
    if gate == "PAULI_CHANNEL_2" and len(args) == 15:
        pair = [t.gate_target.value for t in inst.targets_in_range]
        if len(pair) != 2:
            return None
        letters = {qubit: letter for letter, qubit in paulis}
        if set(letters) - set(pair):
            return None
        index = (
            4 * _PAULI_INDEX[letters.get(pair[0], "I")]
            + _PAULI_INDEX[letters.get(pair[1], "I")]
        )
        return args[index - 1] if index else None
    if loc.flipped_measurement is not None and not paulis and len(args) == 1:
        return args[0]
    return None


def _circuit_position(loc: stim.CircuitErrorLocation) -> tuple[Any, ...]:
    frames = tuple((f.instruction_offset, f.iteration_index) for f in loc.stack_frames)
    return (frames, loc.instruction_targets.target_range_start)


def _most_probable(
    representative: stim.CircuitErrorLocation,
    candidates: list[stim.CircuitErrorLocation],
) -> stim.CircuitErrorLocation:
    """The contributing fault with the largest probability.

    ``representative`` is stim's own choice; it is kept on a tie and whenever
    a probability is unknown, so the choice only moves to a strictly more
    probable fault (the earliest in the circuit among equals).
    """
    rep_p = _fault_probability(representative)
    scored: list[tuple[float, stim.CircuitErrorLocation]] = []
    for candidate in candidates:
        p = _fault_probability(candidate)
        if p is None:
            return representative
        scored.append((p, candidate))
    if rep_p is None or not scored:
        return representative
    best = max(p for p, _ in scored)
    if rep_p >= best:
        return representative
    return min((c for p, c in scored if p == best), key=_circuit_position)


def _explain(
    circuit: stim.Circuit,
    instances: list[_Instance],
    representative_only: bool,
) -> dict[tuple[frozenset[int], frozenset[int]], tuple[CircuitLocation, ...]]:
    """Map each symptom set to its producing faults.

    With ``representative_only`` one fault per symptom set: the one with the
    largest probability (see :func:`_most_probable`), so a high-probability
    mechanism is blamed on the fault that makes it high.
    """
    if not instances:
        return {}
    dem_filter = stim.DetectorErrorModel()
    for inst in instances:
        dem_filter.append(inst.instruction)
    explained = circuit.explain_detector_error_model_errors(
        dem_filter=dem_filter,
        reduce_to_one_representative_error=representative_only,
    )
    if not representative_only:
        return {
            _symptom(e.dem_error_terms): tuple(
                _location(loc) for loc in e.circuit_error_locations
            )
            for e in explained
        }
    every = {
        _symptom(e.dem_error_terms): list(e.circuit_error_locations)
        for e in circuit.explain_detector_error_model_errors(
            dem_filter=dem_filter,
            reduce_to_one_representative_error=False,
        )
    }
    out: dict[tuple[frozenset[int], frozenset[int]], tuple[CircuitLocation, ...]] = {}
    for e in explained:
        symptom = _symptom(e.dem_error_terms)
        locations = list(e.circuit_error_locations)
        if locations:
            locations = [_most_probable(locations[0], every.get(symptom, []))]
        out[symptom] = tuple(_location(loc) for loc in locations)
    return out


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------


def localize(
    circuit: stim.Circuit,
    dem: stim.DetectorErrorModel | str | None,
    mechanisms: Iterable[str | stim.DemInstruction],
    *,
    dem_options: Mapping[str, Any] | None = None,
    representative_only: bool = True,
    pairing_tolerance: float | None = None,
) -> LocalizationReport:
    """Localize flagged mechanisms of ``dem`` to instructions of ``circuit``.

    ``dem_options`` must be the options ``dem`` was generated with. A location
    is emitted only under a ``verified`` pairing; see the module docstring for
    the four outcomes. ``pairing_tolerance`` opts into the structural pairing
    check of :func:`verify_pairing`.
    """
    options = dict(dem_options or {})
    pairing = verify_pairing(
        circuit, dem, pairing_tolerance=pairing_tolerance, **options
    )
    requested = list(mechanisms)

    if pairing.status == "mismatch":
        return LocalizationReport(
            pairing,
            tuple(
                Localization(str(m), "skipped", "pairing mismatch: " + pairing.reason)
                for m in requested
            ),
        )

    # Under an unverified pairing the supplied DEM still resolves templates to
    # instances; whatever stim returns for them is suppressed below.
    parsed_dem: stim.DetectorErrorModel | None = None
    if dem is not None:
        try:
            # Preserve the original argument values when the caller supplied
            # a DEM object. Stim's text serialization can move a probability
            # by one ULP, which breaks the exact mechanism-key comparison in
            # _expand. Text input is parsed once here.
            parsed_dem = (
                dem
                if isinstance(dem, stim.DetectorErrorModel)
                else stim.DetectorErrorModel(dem)
            )
        except ValueError:
            parsed_dem = None

    # Resolve each requested mechanism to concrete instances.
    resolved: list[tuple[str, _Instance | None, str]] = []
    seen_instances: set[tuple[str, tuple[int, ...]]] = set()
    for mech in requested:
        label = str(mech)
        try:
            key = _parse_mechanism(mech)
        except ValueError as exc:
            resolved.append((label, None, str(exc)))
            continue
        if parsed_dem is None:
            # No DEM structure: indices can only be read as absolute.
            p, dets, obs = key
            if obs is None:
                resolved.append(
                    (
                        label,
                        None,
                        "detector-only witness needs the DEM to resolve its "
                        "observables",
                    )
                )
                continue
            targets = [stim.DemTarget.relative_detector_id(d) for d in sorted(dets)]
            targets += [stim.DemTarget.logical_observable_id(o) for o in sorted(obs)]
            resolved.append(
                (label, _Instance(stim.DemInstruction("error", [p], targets), ()), "")
            )
            continue
        try:
            instances = _expand(parsed_dem, key)
        except _BudgetExceeded:
            resolved.append(
                (
                    label,
                    None,
                    f"template expansion exceeded {_MAX_INSTANCES} instances",
                )
            )
            continue
        if not instances:
            resolved.append((label, None, "mechanism not present in the DEM"))
        for inst in instances:
            # One entry per DEM instance: two witnesses (e.g. from different
            # checks, or a template and its absolute form) naming the same
            # instance must not inflate the denominator.
            identity = (str(inst.instruction), inst.iteration)
            if identity in seen_instances:
                continue
            seen_instances.add(identity)
            resolved.append((label, inst, ""))

    try:
        explained = _explain(
            circuit,
            [inst for _, inst, _ in resolved if inst is not None],
            representative_only,
        )
    except ValueError as exc:
        return LocalizationReport(
            pairing,
            tuple(
                Localization(label, "skipped", f"stim could not explain: {exc}")
                for label, _, _ in resolved
            ),
        )

    entries: list[Localization] = []
    for label, inst, why in resolved:
        if inst is None:
            entries.append(Localization(label, "skipped", why))
            continue
        locations = explained.get(_fold(_error_targets(inst.instruction)), ())
        instance_text = str(inst.instruction)
        if pairing.status != "verified":
            if locations:
                entries.append(
                    Localization(
                        label,
                        "blocked",
                        "location suppressed: pairing unverified ("
                        + pairing.reason
                        + ")",
                        instance_text,
                        inst.iteration,
                    )
                )
            else:
                entries.append(
                    Localization(
                        label,
                        "skipped",
                        "pairing unverified (" + pairing.reason + ")",
                        instance_text,
                        inst.iteration,
                    )
                )
        elif locations:
            entries.append(
                Localization(
                    label,
                    "localized",
                    "pairing verified",
                    instance_text,
                    inst.iteration,
                    locations,
                )
            )
        else:
            entries.append(
                Localization(
                    label,
                    "unexplained",
                    "no single circuit fault produces this mechanism",
                    instance_text,
                    inst.iteration,
                )
            )
    return LocalizationReport(pairing, tuple(entries))


# Keys of counter_example_data that hold lists of mechanism strings
# (``error(p) D0 D1 L0``): the generic one and the findings that report
# under their own key (coin_flip of high_probability_mechanisms, the p = 1
# finding of probability_bounds).
_MECHANISM_KEYS = ("mechanisms", "coin_flip_mechanisms", "deterministic_mechanisms")


def localize_report(
    circuit: stim.Circuit,
    dem: stim.DetectorErrorModel | str | None,
    report: Report,
    *,
    dem_options: Mapping[str, Any] | None = None,
    representative_only: bool = True,
    pairing_tolerance: float | None = None,
) -> LocalizationReport:
    """Localize every mechanism named by a failing verdict in ``report``.

    Consumes every mechanism list of ``counter_example_data`` named in
    ``_MECHANISM_KEYS`` (``mechanisms``, and the ``coin_flip_mechanisms`` and
    ``deterministic_mechanisms`` findings that report under their own keys);
    failing verdicts without any of them are listed in ``unconsumed_results``
    rather than dropped.
    """
    mechanisms: list[str] = []
    unconsumed: list[str] = []
    for result in report.results:
        if result.passed or result.status != "verdict":
            continue
        data = result.counter_example_data or {}
        found = False
        for key in _MECHANISM_KEYS:
            names = data.get(key)
            if isinstance(names, list) and names:
                found = True
                mechanisms.extend(m for m in names if m not in mechanisms)
        if not found:
            unconsumed.append(result.name)
    out = localize(
        circuit,
        dem,
        mechanisms,
        dem_options=dem_options,
        representative_only=representative_only,
        pairing_tolerance=pairing_tolerance,
    )
    return dataclasses.replace(out, unconsumed_results=tuple(unconsumed))
