from __future__ import annotations

import dataclasses
import json
import textwrap
from dataclasses import dataclass
from typing import Callable, Literal


@dataclass
class PropertyResult:
    name: str
    passed: bool
    severity: Literal["error", "warning", "info"]
    message: str
    counter_example: str | None = None
    counter_example_data: dict | None = None
    status: Literal["verdict", "skipped", "inconclusive"] = "verdict"
    # Remediation hypothesis
    hint: str | None = None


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
        """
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
    lines: list[str] = [
        f"Detectors: {report.num_detectors}  "
        f"Observables: {report.num_observables}  "
        f"Error mechanisms: {report.num_error_mechanisms}",
        "DEM-only analysis: findings do not establish circuit semantic " "correctness.",
        "",
    ]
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
        if r.status == "skipped":
            lines.append(f"  - [skipped] {r.name}: {r.message}")
            continue
        if r.status == "inconclusive":
            lines.append(f"  ? [inconclusive] {r.name}: {r.message}")
            continue
        icon = "✓" if r.passed else ("ℹ" if r.severity == "info" else "✗")
        severity_tag = f" [{r.severity}]" if not r.passed else ""
        lines.append(f"  {icon}{severity_tag} {r.name}: {r.message}")
        if r.counter_example:
            lines.append(_wrap(f"Counter-example: {r.counter_example}"))
        if r.hint:
            lines.append(_wrap(f"Hint: {r.hint}"))
    return "\n".join(lines)


def format_json(report: Report) -> str:
    data = {
        "num_detectors": report.num_detectors,
        "num_observables": report.num_observables,
        "num_error_mechanisms": report.num_error_mechanisms,
        "profile": report.profile,
        "context": report.context,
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
    return json.dumps(data, indent=2)


def format_sarif(report: Report) -> str:
    """Format failed checks as a SARIF 2.1.0 static-analysis report."""
    rules = [
        {
            "id": result.name,
            "shortDescription": {"text": result.name},
            "help": {"text": result.message},
            "properties": {"severity": result.severity},
        }
        for result in report.results
    ]
    results = [
        {
            "ruleId": result.name,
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
                    "context": report.context,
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
    return json.dumps(data, indent=2)
