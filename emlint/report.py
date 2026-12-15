"""Check results and reports: ``PropertyResult``, ``Report`` and formatters.

``format_text``, ``format_json`` and ``format_sarif`` render a ``Report``; the
exit code of the command line is derived from the report's severities.
"""

from __future__ import annotations

import dataclasses
import datetime
import json
import math
import re
import textwrap
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Callable, Literal, TypeAlias, TypeVar

Severity: TypeAlias = Literal["error", "warning", "info"]

# Reserved rule ID namespaces per layer:
# - DEM*: core DEM checks (emlint)
# - CIRC*: circuit-tier checks (circlint / emlint.circuits)
# - QEC*: code-tier checks (qeclint / emlint.codes)
RESERVED_RULE_PREFIXES: tuple[str, ...] = ("DEM", "CIRC", "QEC")

# ``Report.profile`` label stamped by ``emlint.codes.check_code``. Formatting
# and vacuity dispatch on ``Report.layer`` and ``Report.subject`` (not on this
# string); for v0.2.8 backward compatibility, ``Report.__post_init__`` still
# mirrors ``CodeSummary`` counts into ``num_detectors`` / ``num_observables`` /
# ``num_error_mechanisms``.
CODE_REPORT_PROFILE = "codes"

# Central rule-ID lookup populated by each layer's registry through
# ``register_rule_ids`` (never hardcoded here). ``RULE_IDS`` remains the
# DEM-layer view populated when ``emlint.checks.registry`` registers ``DEM``.
_REGISTERED_RULE_IDS: dict[str, str] = {}
RULE_IDS: dict[str, str] = {}


@dataclass
class PropertyResult:
    name: str
    passed: bool
    severity: Severity
    message: str
    counter_example: str | None = None
    counter_example_data: dict | None = None
    status: Literal["verdict", "skipped", "inconclusive"] = "verdict"
    # Remediation hypothesis
    hint: str | None = None
    rule_id: str | None = None

    def __post_init__(self) -> None:
        # Attaches the rule ID from layers already loaded in this process.
        # Importing any check module loads its package's registry first;
        # callers constructing synthetic results before importing a layer
        # should load that layer or resolve via ``emlint.profiles.resolve_rule_id``.
        if self.rule_id is None:
            self.rule_id = _REGISTERED_RULE_IDS.get(self.name)


# The canonical type for all check functions.
# Extension packages should use this to type-check their custom checks.
# Callable[..., PropertyResult] accommodates optional parameters such as
# max_shown without breaking structural compatibility.
CheckFn = Callable[..., PropertyResult]


@dataclass(frozen=True, kw_only=True)
class CheckMetadata:
    """Shared check-metadata contract across DEM, circuit, and code layers.

    Every layer's spec dataclass (:class:`~emlint.checks.CheckSpec`,
    :class:`~emlint.circuits.CircuitCheckSpec`,
    :class:`~emlint.codes.CodeCheckSpec`) inherits from this record so rule-ID
    plumbing, determinism checks, and severity overrides share one vocabulary.
    All fields are keyword-only for uniform, self-documenting declarations.
    """

    name: str
    fn: CheckFn
    severity: Literal["error", "warning"]
    deterministic: bool
    rule_id: str = ""
    opt_in: bool = False


_SpecT = TypeVar("_SpecT", bound=CheckMetadata)
_VALID_SPEC_SEVERITIES: tuple[str, ...] = ("error", "warning")


def build_spec_registry(specs: Iterable[_SpecT]) -> Mapping[str, _SpecT]:
    """Return a read-only ``{spec.name: spec}`` mapping, rejecting duplicate names."""
    by_name: dict[str, _SpecT] = {}
    for spec in specs:
        if spec.name in by_name:
            raise ValueError(f"duplicate check spec {spec.name!r}")
        by_name[spec.name] = spec
    return MappingProxyType(by_name)


def register_rule_ids(
    prefix: str, specs: Mapping[str, CheckMetadata]
) -> dict[str, str]:
    """Validate and register each spec's rule ID under *prefix*.

    Called by each layer's registry (``DEM``, ``CIRC``, ``QEC``) at import time
    so :class:`PropertyResult` attaches rule IDs without hardcoding layer check
    names in :mod:`emlint.report`. Returns the ``{check_name: rule_id}`` map
    for that layer in registry order.
    """
    if prefix not in RESERVED_RULE_PREFIXES:
        raise ValueError(
            f"unknown rule prefix {prefix!r}; expected one of {RESERVED_RULE_PREFIXES}"
        )
    rid_pattern = re.compile(rf"^{re.escape(prefix)}\d{{3}}$")
    layer_ids: dict[str, str] = {}
    seen_ids: dict[str, str] = {
        rid: check_name for check_name, rid in _REGISTERED_RULE_IDS.items()
    }
    for name, spec in specs.items():
        if spec.name != name:
            raise ValueError(
                f"registry key {name!r} does not match spec.name {spec.name!r}"
            )
        if spec.severity not in _VALID_SPEC_SEVERITIES:
            raise ValueError(
                f"{spec.name}: invalid spec severity {spec.severity!r}; "
                f"expected one of {_VALID_SPEC_SEVERITIES}"
            )
        if spec.severity == "error" and not spec.deterministic:
            raise ValueError(
                f"{spec.name}: an error-severity check must be deterministic"
            )
        rid = spec.rule_id
        if not rid or not rid_pattern.match(rid):
            raise ValueError(
                f"{spec.name}: rule_id {rid!r} must match {prefix}NNN (three digits)"
            )
        existing = _REGISTERED_RULE_IDS.get(name)
        if existing is not None and existing != rid:
            raise ValueError(
                f"{name!r} already registered with rule_id {existing!r}, got {rid!r}"
            )
        owner = seen_ids.get(rid)
        if owner is not None and owner != name:
            raise ValueError(
                f"duplicate rule_id {rid!r} for {name!r} (already owned by {owner!r})"
            )
        seen_ids[rid] = name
        layer_ids[name] = rid

    _REGISTERED_RULE_IDS.update(layer_ids)
    if prefix == "DEM":
        RULE_IDS.update(layer_ids)
    return layer_ids


def lookup_rule_id(check_name: str) -> str | None:
    """Return the registered rule ID for *check_name* across loaded layers, or ``None``.

    Only layers whose registry module has been imported in this process are
    present. For lazy cross-layer resolution (loading ``emlint.circuits`` and
    ``emlint.codes`` on demand), use :func:`emlint.profiles.resolve_rule_id`.
    """
    return _REGISTERED_RULE_IDS.get(check_name)


def require_rule_id(check_name: str) -> str:
    """Return the registered rule ID for *check_name*, raising ``KeyError`` if absent.

    Use at check return sites that embed ``rule_id`` in structured output so
    check-name drift fails loudly instead of silently emitting ``None``.
    """
    rid = _REGISTERED_RULE_IDS.get(check_name)
    if rid is None:
        raise KeyError(f"no rule_id registered for check {check_name!r}")
    return rid


def registered_rule_ids() -> dict[str, str]:
    """Return a copy of all rule IDs registered across currently loaded layers.

    Only layers whose registry has been imported in this process are included;
    use :func:`emlint.profiles.all_rule_ids` to load and inspect every layer.
    """
    return dict(_REGISTERED_RULE_IDS)


ReportLayer: TypeAlias = Literal["dem", "circuit", "codes", "relation"]
_VALID_REPORT_LAYERS: tuple[ReportLayer, ...] = ("dem", "circuit", "codes", "relation")


@dataclass(frozen=True)
class DemSummary:
    """Subject counters for a DEM or DEM-vs-circuit relational report."""

    num_detectors: int
    num_observables: int
    num_error_mechanisms: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": "dem",
            "num_detectors": self.num_detectors,
            "num_observables": self.num_observables,
            "num_error_mechanisms": self.num_error_mechanisms,
        }


@dataclass(frozen=True)
class CircuitSummary:
    """Subject counters for a circuit-layer report (with optional lowered DEM)."""

    num_detectors: int
    num_observables: int
    num_error_mechanisms: int
    dem_buildable: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": "circuit",
            "num_detectors": self.num_detectors,
            "num_observables": self.num_observables,
            "num_error_mechanisms": self.num_error_mechanisms,
            "dem_buildable": self.dem_buildable,
        }


@dataclass(frozen=True)
class CodeSummary:
    """Subject counters for a static stabilizer-code report (``emlint.codes``)."""

    num_qubits: int
    num_logical_qubits: int
    num_stabilizers: int
    logical_dimension_computed: bool = True
    logical_dimension_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "kind": "codes",
            "num_qubits": self.num_qubits,
            "num_logical_qubits": self.num_logical_qubits,
            "num_stabilizers": self.num_stabilizers,
            "logical_dimension_computed": self.logical_dimension_computed,
        }
        if self.logical_dimension_reason is not None:
            data["logical_dimension_reason"] = self.logical_dimension_reason
        return data


SubjectSummary: TypeAlias = DemSummary | CircuitSummary | CodeSummary


@dataclass
class Report:
    results: list[PropertyResult]
    num_detectors: int = 0
    num_observables: int = 0
    num_error_mechanisms: int = 0
    # Check names selected out of the battery by user configuration. Surfaced
    # so that omissions are never silent.
    disabled_checks: list[str] = dataclasses.field(default_factory=list)
    # Per-check severity overrides applied after checks ran, as
    # {check_name: original_severity}. Surfaced so weakenings are visible.
    applied_overrides: dict[str, str] = dataclasses.field(default_factory=dict)
    unknown_instructions: list[str] = dataclasses.field(default_factory=list)
    profile: str | None = None
    context: dict[str, object] = dataclasses.field(default_factory=dict)
    # Report-layer diagnostics, keyed by name (e.g. "localization"). Outside ``results`` by design: a diagnostic carries no severity
    # and no status, so it can never change all_passed/has_errors/... or the
    # exit code. Formatters emit the block only when it is non-empty, keeping
    # runs without diagnostics byte-identical.
    diagnostics: dict[str, object] = dataclasses.field(default_factory=dict)
    layer: ReportLayer = "dem"
    subject: SubjectSummary | None = None

    def __post_init__(self) -> None:
        if self.layer not in _VALID_REPORT_LAYERS:
            raise ValueError(
                f"invalid Report.layer {self.layer!r}; "
                f"expected one of {_VALID_REPORT_LAYERS}"
            )
        if self.subject is None:
            if self.layer == "codes":
                dimension = self.diagnostics.get("logical_dimension")
                computed = not (
                    isinstance(dimension, dict) and dimension.get("computed") is False
                )
                reason = (
                    str(dimension.get("reason"))
                    if not computed
                    and isinstance(dimension, dict)
                    and dimension.get("reason") is not None
                    else None
                )
                self.subject = CodeSummary(
                    num_qubits=self.num_detectors,
                    num_logical_qubits=self.num_observables,
                    num_stabilizers=self.num_error_mechanisms,
                    logical_dimension_computed=computed,
                    logical_dimension_reason=reason,
                )
            elif self.layer == "circuit":
                self.subject = CircuitSummary(
                    num_detectors=self.num_detectors,
                    num_observables=self.num_observables,
                    num_error_mechanisms=self.num_error_mechanisms,
                    dem_buildable=self.context.get("dem_buildable") is not False,
                )
            else:
                self.subject = DemSummary(
                    num_detectors=self.num_detectors,
                    num_observables=self.num_observables,
                    num_error_mechanisms=self.num_error_mechanisms,
                )
            return

        if isinstance(self.subject, CodeSummary):
            if self.layer not in ("dem", "codes"):
                raise ValueError(
                    f"Report.layer={self.layer!r} conflicts with CodeSummary"
                )
            self.layer = "codes"
            expected = (
                self.subject.num_qubits,
                self.subject.num_logical_qubits,
                self.subject.num_stabilizers,
            )
        elif isinstance(self.subject, CircuitSummary):
            if self.layer not in ("dem", "circuit"):
                raise ValueError(
                    f"Report.layer={self.layer!r} conflicts with CircuitSummary"
                )
            self.layer = "circuit"
            expected = (
                self.subject.num_detectors,
                self.subject.num_observables,
                self.subject.num_error_mechanisms,
            )
        elif isinstance(self.subject, DemSummary):
            if self.layer not in ("dem", "relation"):
                raise ValueError(
                    f"Report.layer={self.layer!r} conflicts with DemSummary"
                )
            expected = (
                self.subject.num_detectors,
                self.subject.num_observables,
                self.subject.num_error_mechanisms,
            )
        else:
            raise TypeError(
                f"Report.subject must be a SubjectSummary or None, got "
                f"{type(self.subject).__name__}"
            )

        actual = (
            self.num_detectors,
            self.num_observables,
            self.num_error_mechanisms,
        )
        if actual == (0, 0, 0):
            (
                self.num_detectors,
                self.num_observables,
                self.num_error_mechanisms,
            ) = expected
        elif actual != expected:
            raise ValueError(
                f"Report legacy counters {actual} conflict with subject {self.subject!r}"
            )

    def all_passed(self) -> bool:
        # Non-verdict results (skipped/inconclusive) are exit-code neutral:
        # they are surfaced on the report but are not pass/fail verdicts.
        return all(r.passed or r.status != "verdict" for r in self.results)

    @property
    def is_vacuous(self) -> bool:
        """True when a DEM-backed report carries no error mechanisms.

        Every mechanism-level check then had nothing to examine, so an
        all-green report describes an *empty audit* rather than a clean DEM.
        The report layer discloses this instead of letting the counts speak
        for themselves: a user reading "Error mechanisms: 0" next to a column
        of green checks would otherwise read it as certification.

        This is a report-layer disclosure only: it carries no severity, adds no
        check, and changes no exit code. The full form — comparing the counts
        against *expected* detector/observable counts — is deferred until
        corpus metadata supplies the expectation.

        Always false for a code-layer report (it has no DEM) and for a circuit
        report whose circuit could not be lowered to a DEM.
        """
        if self.layer == "codes" or isinstance(self.subject, CodeSummary):
            return False
        if isinstance(self.subject, CircuitSummary):
            if not self.subject.dem_buildable:
                return False
            return self.subject.num_error_mechanisms == 0
        if isinstance(self.subject, DemSummary):
            return self.subject.num_error_mechanisms == 0
        return self.num_error_mechanisms == 0

    @property
    def any_skipped(self) -> bool:
        """True when the battery is partial: some checks did not emit a verdict."""
        return any(r.status != "verdict" for r in self.results)

    def has_errors(self) -> bool:
        # Only verdicts count: an inconclusive error-severity check detected
        # no bug, it just could not run (it contributes to exit 2 instead).
        return any(
            r.status == "verdict" and not r.passed and r.severity == "error"
            for r in self.results
        )

    def has_warnings(self) -> bool:
        # Backward-compatible public predicate: warning-severity verdict
        # failures plus inconclusive results. The CLI uses
        # has_warning_verdicts() for display filtering under --severity error.
        return any(
            (r.status == "verdict" and not r.passed and r.severity == "warning")
            or r.status == "inconclusive"
            for r in self.results
        )

    def has_warning_verdicts(self) -> bool:
        # Warning-severity verdict failures only (excludes inconclusive).
        # Used by the CLI under --severity error, where warnings are filtered
        # from output and must not drive the exit code, but incompleteness
        # (inconclusive) still must.
        return any(
            r.status == "verdict" and not r.passed and r.severity == "warning"
            for r in self.results
        )

    def has_inconclusive(self) -> bool:
        return any(r.status == "inconclusive" for r in self.results)


def _wrap(text: str, width: int = 88, indent: str = "        ") -> str:
    """Wrap a long line with a hanging indent so counter-examples stay readable.

    Newlines in the text are preserved: each segment is wrapped independently,
    so counter-examples formatted as one line per group keep their line breaks.
    """
    return "\n".join(
        "\n".join(
            textwrap.wrap(
                segment,
                width=width,
                initial_indent=indent,
                subsequent_indent=indent,
                break_long_words=False,
                break_on_hyphens=False,
            )
        )
        for segment in text.split("\n")
    )


def format_text(report: Report) -> str:
    ref_derivation = report.diagnostics.get("reference_derivation")
    if isinstance(report.subject, CodeSummary):
        code_summary = report.subject
        dimension = report.diagnostics.get("logical_dimension")
        diag_reason = dimension.get("reason") if isinstance(dimension, dict) else None
        if not code_summary.logical_dimension_computed:
            reason = code_summary.logical_dimension_reason or diag_reason or "undefined"
            logical = f"not computed ({reason})"
        elif isinstance(dimension, dict) and dimension.get("computed") is False:
            logical = f"not computed ({diag_reason or 'undefined'})"
        else:
            logical = str(code_summary.num_logical_qubits)
        lines: list[str] = [
            f"Qubits: {code_summary.num_qubits}  "
            f"Logical qubits (computed): {logical}  "
            f"Stabilizer generators: {code_summary.num_stabilizers}",
            "Static code analysis: findings check the supplied stabilizer code "
            "algebra only; code distance is not verified.",
            "",
        ]
    elif isinstance(report.subject, CircuitSummary):
        circuit_summary = report.subject
        if not circuit_summary.dem_buildable:
            lines = [
                "Circuit analysis (DEM lowering failed: no detector error model built).",
                "Circuit-only analysis: DEM checks were skipped because the circuit "
                "could not be lowered to a DEM.",
                "",
            ]
        else:
            lines = [
                f"Detectors: {circuit_summary.num_detectors}  "
                f"Observables: {circuit_summary.num_observables}  "
                f"Error mechanisms: {circuit_summary.num_error_mechanisms}",
                "Circuit + DEM analysis: circuit checks inspect the circuit directly; "
                "DEM checks inspect the lowered detector error model.",
                "",
            ]
    else:
        if isinstance(report.subject, DemSummary):
            n_det = report.subject.num_detectors
            n_obs = report.subject.num_observables
            n_mech = report.subject.num_error_mechanisms
        else:
            n_det = report.num_detectors
            n_obs = report.num_observables
            n_mech = report.num_error_mechanisms
        if report.layer == "relation" or isinstance(ref_derivation, dict):
            banner = (
                "Relational analysis (DEM vs circuit reference derivation): "
                "compares detector/observable index ranges and mechanism "
                "supports with the stamped derivation; error probabilities are "
                "not compared. Says nothing about device faithfulness or "
                "circuit semantic correctness."
            )
        else:
            banner = (
                "DEM-only analysis: findings do not establish circuit semantic "
                "correctness."
            )
        lines = [
            f"Detectors: {n_det}  "
            f"Observables: {n_obs}  "
            f"Error mechanisms: {n_mech}",
            banner,
            "",
        ]
    distance_claim = report.diagnostics.get("distance_claim")
    if isinstance(distance_claim, dict):
        lines.append(f"  [unverified] {distance_claim.get('message')}")
        lines.append("")
    if isinstance(ref_derivation, dict):
        ref_str = ", ".join(f"{k}={v}" for k, v in ref_derivation.items())
        lines.append(f"  [reference_derivation] {ref_str}")
        lines.append("")
    relation = report.diagnostics.get("relation")
    if isinstance(relation, dict) and relation.get("probabilities_compared") is False:
        lines.append(f"  [probabilities not compared] {relation.get('reason')}")
        lines.append("")
    if report.profile:
        lines.append(f"  [profile] {report.profile}")
        lines.append("")
    if report.context:
        ctx_str = ", ".join(f"{k}={v}" for k, v in sorted(report.context.items()))
        lines.append(f"  [context] {ctx_str}")
        lines.append("")
    if report.disabled_checks:
        lines.append(
            "  [disabled] checks not run by configuration: "
            + ", ".join(report.disabled_checks)
        )
        lines.append("")
    if report.applied_overrides:
        for name, original in report.applied_overrides.items():
            current = next((r.severity for r in report.results if r.name == name), None)
            if current is None:
                continue
            lines.append(f"  [override] {name}: severity {original} -> {current}")
        lines.append("")
    if report.unknown_instructions:
        lines.append(
            "  [partial-parse] DEM instructions not representable by emlint "
            "(checks ran on a partial view): " + ", ".join(report.unknown_instructions)
        )
        lines.append("")
    if report.is_vacuous:
        lines.append(
            "  [vacuous] DEM has no error mechanisms: the mechanism-level checks "
            "audited nothing, so a passing report certifies no noise model."
        )
        lines.append("")
    if report.any_skipped:
        skipped_names = [r.name for r in report.results if r.status != "verdict"]
        lines.append(
            "  [partial] checks without a verdict (skipped/inconclusive): "
            + ", ".join(skipped_names)
        )
        lines.append("")
    for r in report.results:
        rule_tag = f"[{r.rule_id}] " if r.rule_id else ""
        if r.status == "skipped":
            lines.append(f"  - [skipped] {rule_tag}{r.name}: {r.message}")
            continue
        if r.status == "inconclusive":
            lines.append(f"  ? [inconclusive] {rule_tag}{r.name}: {r.message}")
            continue
        icon = "✓" if r.passed else ("ℹ" if r.severity == "info" else "✗")
        severity_tag = f" [{r.severity}]" if not r.passed else ""
        lines.append(f"  {icon}{severity_tag} {rule_tag}{r.name}: {r.message}")
        if r.counter_example:
            lines.append(_wrap(f"Counter-example: {r.counter_example}"))
        if r.hint:
            lines.append(_wrap(f"Hint: {r.hint}"))
    localization = report.diagnostics.get("localization")
    if isinstance(localization, dict):
        lines.extend(_format_localization(localization))
    return "\n".join(lines)


_LOCALIZATION_MARKS = {
    "localized": "→",
    "unexplained": "·",
    "blocked": "⊘",
    "skipped": "-",
}


def _first_line(text: object) -> str:
    """First line of a (possibly multi-line stim) message; JSON keeps it all."""
    lines = str(text).strip().splitlines()
    return lines[0] if lines else ""


def _compact_location(loc: dict) -> str:
    """One-line rendering of a circuit location (full text stays in JSON)."""
    frames = []
    offsets = loc.get("instruction_offsets", [])
    iterations = loc.get("iteration_indices", [])
    for depth, offset in enumerate(offsets):
        frame = f"#{offset}"
        if depth + 1 < len(offsets) and depth < len(iterations):
            frame += f" (REPEAT iteration {iterations[depth]})"
        frames.append(frame)
    flips = " ".join(loc.get("flipped_pauli_product") or [])
    measured = loc.get("flipped_measurement")
    what = f"flips {flips}" if flips else ""
    if measured:
        what = (what + "; " if what else "") + f"flips measurement {measured}"
    return (
        f"instruction {' > '.join(frames)} after {loc.get('tick_offset')} TICK(s)"
        + (f": {what}" if what else "")
    )


def _format_localization(diag: dict) -> list[str]:
    """Render the localization diagnostic (exit-neutral).

    A localized entry is a *location*, never a correctness claim about the
    circuit; ``unexplained`` is never rendered as a negative verdict.
    """
    pairing = diag.get("pairing", {})
    counts = diag.get("counts", {})
    lines = [
        "",
        "Localization (diagnostic; does not affect the exit code): "
        f"pairing {pairing.get('status')} — {_first_line(pairing.get('reason'))}",
        "  "
        + ", ".join(
            f"{status} {counts.get(status, 0)}"
            for status in ("localized", "unexplained", "blocked", "skipped")
        )
        + f" (of {counts.get('denominator', 0)})",
    ]
    for entry in diag.get("entries", []):
        status = entry.get("status")
        where = entry.get("instance") or entry.get("mechanism")
        lines.append(f"  {_LOCALIZATION_MARKS.get(status, '?')} [{status}] {where}")
        if status == "localized":
            for loc in entry.get("locations", []):
                lines.append(_wrap("at " + _compact_location(loc)))
        elif status == "unexplained":
            lines.append(
                _wrap(
                    "no single circuit fault produces this mechanism (needs two "
                    "or more faults); this is not a negative verdict"
                )
            )
        else:
            lines.append(_wrap(_first_line(entry.get("reason"))))
    unconsumed = diag.get("unconsumed_results") or []
    if unconsumed:
        lines.append(
            "  [not localized] failing checks without mechanism witnesses: "
            + ", ".join(unconsumed)
        )
    return lines


def _json_safe_context(value: object) -> object:
    """A JSON-encodable copy of a stamped context value.

    A context can hold values JSON has no type for: a ``set``/``frozenset``
    passed through the Python API (``expected_detector_ids``), a TOML date or
    time from ``[tool.emlint.context]``, or a non-finite float. Sets become
    sorted lists, dates and times ISO 8601 strings, and non-finite floats the
    strings ``"nan"``, ``"inf"`` and ``"-inf"`` (bare ``NaN``/``Infinity`` are
    not JSON). Other values are returned unchanged.
    """
    if isinstance(value, dict):
        return {str(k): _json_safe_context(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe_context(v) for v in value]
    if isinstance(value, (set, frozenset)):
        items: list[Any] = [_json_safe_context(v) for v in value]
        try:
            return sorted(items)
        except TypeError:  # mixed types: any reproducible order will do
            return sorted(items, key=lambda v: (type(v).__name__, repr(v)))
    if isinstance(value, (datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    return value


def format_json(report: Report) -> str:
    data: dict[str, Any] = {
        "layer": report.layer,
        "subject": report.subject.to_dict() if report.subject is not None else None,
        "num_detectors": report.num_detectors,
        "num_observables": report.num_observables,
        "num_error_mechanisms": report.num_error_mechanisms,
        "profile": report.profile,
        "context": _json_safe_context(report.context),
        "disabled_checks": report.disabled_checks,
        "applied_overrides": report.applied_overrides,
        "unknown_instructions": report.unknown_instructions,
        "all_passed": report.all_passed(),
        "any_skipped": report.any_skipped,
        "is_vacuous": report.is_vacuous,
        "has_errors": report.has_errors(),
        "has_warnings": report.has_warnings(),
        "has_inconclusive": report.has_inconclusive(),
        "results": [dataclasses.asdict(r) for r in report.results],
    }
    if report.diagnostics:
        data["diagnostics"] = report.diagnostics
    return json.dumps(data, indent=2)


def format_sarif(report: Report) -> str:
    """Format failed checks as a SARIF 2.1.0 static-analysis report."""
    rules = [
        {
            "id": result.rule_id or result.name,
            "name": result.name,
            "shortDescription": {"text": result.name},
            # Describes the rule, not this run's result: a passing result's
            # message ("Decoding graph is fully connected.") is no rule help.
            "help": {
                "text": (
                    f"emlint check {result.name!r}"
                    + (f" (rule {result.rule_id})" if result.rule_id else "")
                    + ". See the emlint check reference for what it catches "
                    "and how to fix it."
                )
            },
            "properties": {
                "severity": result.severity,
                "check_name": result.name,
            },
        }
        for result in report.results
    ]
    results = [
        {
            "ruleId": result.rule_id or result.name,
            "level": (
                "error"
                if result.status == "verdict" and result.severity == "error"
                else (
                    "warning"
                    if result.status == "verdict" and result.severity == "warning"
                    else "note"
                )
            ),
            "message": {"text": result.message},
            "properties": {
                "check_name": result.name,
                "passed": result.passed,
                "status": result.status,
                "counter_example": result.counter_example,
                "counter_example_data": result.counter_example_data,
                "hint": result.hint,
            },
        }
        for result in report.results
        # Failed verdicts only: skipped/inconclusive results are not findings
        # and are excluded from SARIF per the output contract (they carry
        # passed=False from the dispatcher, so status must be checked too).
        if not result.passed and result.status == "verdict"
    ]
    data = {
        "$schema": ("https://json.schemastore.org/sarif-2.1.0.json"),
        "version": "2.1.0",
        "runs": [
            {
                "tool": {"driver": {"name": "emlint", "rules": rules}},
                "results": results,
                "properties": {
                    "layer": report.layer,
                    "subject": (
                        report.subject.to_dict() if report.subject is not None else None
                    ),
                    "num_detectors": report.num_detectors,
                    "num_observables": report.num_observables,
                    "num_error_mechanisms": report.num_error_mechanisms,
                    "profile": report.profile,
                    "context": _json_safe_context(report.context),
                    "disabled_checks": report.disabled_checks,
                    "applied_overrides": report.applied_overrides,
                    "unknown_instructions": report.unknown_instructions,
                    "any_skipped": report.any_skipped,
                    "has_inconclusive": report.has_inconclusive(),
                    "is_vacuous": report.is_vacuous,
                },
            }
        ],
    }
    if report.diagnostics:
        data["runs"][0]["properties"]["diagnostics"] = report.diagnostics
    return json.dumps(data, indent=2)
