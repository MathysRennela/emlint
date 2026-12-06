"""Check results and reports: ``PropertyResult``, ``Report`` and formatters.

``format_text``, ``format_json`` and ``format_sarif`` render a ``Report``; the
exit code of the command line is derived from the report's severities.
"""

from __future__ import annotations

import dataclasses
import datetime
import json
import math
import textwrap
from dataclasses import dataclass
from typing import Any, Callable, Literal, TypeAlias

Severity: TypeAlias = Literal["error", "warning", "info"]

# Reserved rule ID namespaces per layer:
# - DEM*: core DEM checks (emlint)
# - CIRC*: circuit-tier checks (circlint / emlint.circuits)
# - QEC*: code-tier checks (qeclint / emlint.codes)
RESERVED_RULE_PREFIXES: tuple[str, ...] = ("DEM", "CIRC", "QEC")

# ``Report.profile`` of a code-layer report (``emlint.codes.check_code``). Its
# counts are reused as: num_detectors = qubits n, num_observables = logical
# qubits (claimed, or the number of supplied logical X operators),
# num_error_mechanisms = stabilizer generators. The text formatter prints a
# code-layer header for it and no DEM vacuity disclosure.
CODE_REPORT_PROFILE = "codes"

RULE_IDS: dict[str, str] = {
    "detectability": "DEM001",
    "sensitivity": "DEM002",
    "observable_coverage": "DEM003",
    "probability_bounds": "DEM004",
    "duplicates": "DEM005",
    "correctability": "DEM006",
    "null_mechanism": "DEM007",
    "high_probability_mechanisms": "DEM008",
    "mechanism_arity": "DEM009",
    "observable_independence": "DEM010",
    "detector_redundancy": "DEM011",
    "mechanism_time_span": "DEM012",
    "connectivity": "DEM013",
    "distance": "DEM014",
    "boundary_symmetry": "DEM015",
}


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
        if self.rule_id is None:
            self.rule_id = RULE_IDS.get(self.name)


@dataclass
class Report:
    results: list[PropertyResult]
    num_detectors: int
    num_observables: int
    num_error_mechanisms: int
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

    def all_passed(self) -> bool:
        # Non-verdict results (skipped/inconclusive) are exit-code neutral:
        # they are surfaced on the report but are not pass/fail verdicts.
        return all(r.passed or r.status != "verdict" for r in self.results)

    @property
    def is_vacuous(self) -> bool:
        """True when the DEM carries no error mechanisms.

        Every mechanism-level check then had nothing to examine, so an
        all-green report describes an *empty audit* rather than a clean DEM.
        The report layer discloses this instead of letting the counts speak
        for themselves: a user reading "Error mechanisms: 0" next to a column
        of green checks would otherwise read it as certification.

        This is a report-layer disclosure only: it carries no severity, adds no
        check, and changes no exit code. The full form — comparing the counts
        against *expected* detector/observable counts — is deferred until
        corpus metadata supplies the expectation.

        Always false for a code-layer report: it has no DEM, and its third
        count is the number of stabilizer generators.
        """
        if self.profile == CODE_REPORT_PROFILE:
            return False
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


# The canonical type for all check functions.
# Extension packages should use this to type-check their custom checks.
# Callable[..., PropertyResult] accommodates the optional max_shown parameter
# without breaking structural compatibility.
CheckFn = Callable[..., PropertyResult]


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
    if report.profile == CODE_REPORT_PROFILE:
        lines: list[str] = [
            f"Qubits: {report.num_detectors}  "
            f"Logical qubits (supplied): {report.num_observables}  "
            f"Stabilizer generators: {report.num_error_mechanisms}",
            "Static code analysis: findings check the supplied stabilizer code "
            "algebra only; code distance is not verified.",
            "",
        ]
    else:
        if isinstance(ref_derivation, dict):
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
            f"Detectors: {report.num_detectors}  "
            f"Observables: {report.num_observables}  "
            f"Error mechanisms: {report.num_error_mechanisms}",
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
    data = {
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
