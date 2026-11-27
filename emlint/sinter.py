"""Optional pre-flight validation wrapper for ``sinter.Task`` collections.

Validates the ``detector_error_model`` or ``circuit`` attached to each task
before launching expensive Monte Carlo sampling sweeps. Uses duck-typing so
``sinter`` is **never** required at runtime and ``import emlint`` stays
strictly ``stdlib + stim``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

import stim

import emlint
from emlint.context import ContextSchema
from emlint.report import CheckFn, PropertyResult, Report


@dataclass(frozen=True)
class TaskPreflightResult:
    """Pre-flight validation outcome for a single ``sinter.Task``-like object."""

    index: int
    label: str
    passed: bool
    report: Report | None = None
    error: str | None = None


def _task_label(task: object, index: int) -> str:
    meta = getattr(task, "json_metadata", None)
    if meta is not None:
        return f"task[{index}] ({meta!r})"
    return f"task[{index}]"


def _failing_results(
    report: Report, *, allow_warnings: bool, allow_inconclusive: bool
) -> list[PropertyResult]:
    failing: list[PropertyResult] = []
    for res in report.results:
        if res.status == "inconclusive":
            if not allow_inconclusive:
                failing.append(res)
        elif res.status == "verdict" and not res.passed:
            if res.severity == "error":
                failing.append(res)
            elif res.severity == "warning" and not allow_warnings:
                failing.append(res)
    return failing


def preflight_tasks(
    tasks: Iterable[object],
    *,
    checks: dict[str, CheckFn] | None = None,
    context: Mapping[str, object] | ContextSchema | None = None,
    profile: str | None = None,
    allow_warnings: bool = False,
    allow_inconclusive: bool = False,
    allow_severity_downgrade: bool = False,
    dem_options: Mapping[str, Any] | None = None,
    prefer_dem: bool = True,
) -> list[TaskPreflightResult]:
    """Validate every task in *tasks* and return per-task pre-flight results.

    Each task is duck-typed for ``detector_error_model`` and ``circuit``
    attributes (matching ``sinter.Task``). Tasks supplying neither, or whose
    circuit fails DEM compilation, are returned with ``passed=False`` and a
    diagnostic ``error`` message — never silently skipped.
    """
    results: list[TaskPreflightResult] = []
    compile_opts = dict(dem_options or {})

    for index, task in enumerate(tasks):
        label = _task_label(task, index)
        dem = getattr(task, "detector_error_model", None)
        circuit = getattr(task, "circuit", None)

        source: stim.DetectorErrorModel | str | None = None
        if prefer_dem and dem is not None:
            source = dem
        elif circuit is not None:
            if not isinstance(circuit, stim.Circuit):
                results.append(
                    TaskPreflightResult(
                        index=index,
                        label=label,
                        passed=False,
                        error=(
                            f"task.circuit must be a stim.Circuit "
                            f"(got {type(circuit).__name__})"
                        ),
                    )
                )
                continue
            try:
                source = circuit.detector_error_model(**compile_opts)
            except Exception as exc:  # noqa: BLE001
                results.append(
                    TaskPreflightResult(
                        index=index,
                        label=label,
                        passed=False,
                        error=f"failed to compile task.circuit to DEM: {exc}",
                    )
                )
                continue
        elif dem is not None:
            source = dem
        else:
            results.append(
                TaskPreflightResult(
                    index=index,
                    label=label,
                    passed=False,
                    error="task provides neither detector_error_model nor circuit",
                )
            )
            continue

        try:
            report = emlint.check(
                source,
                checks=checks,
                context=context,
                profile=profile,
                allow_severity_downgrade=allow_severity_downgrade,
            )
        except Exception as exc:  # noqa: BLE001
            results.append(
                TaskPreflightResult(
                    index=index,
                    label=label,
                    passed=False,
                    error=f"failed to lint task: {exc}",
                )
            )
            continue

        failing = _failing_results(
            report,
            allow_warnings=allow_warnings,
            allow_inconclusive=allow_inconclusive,
        )
        results.append(
            TaskPreflightResult(
                index=index,
                label=label,
                passed=not failing,
                report=report,
                error=None,
            )
        )

    return results


def assert_tasks_valid(
    tasks: Iterable[object],
    *,
    checks: dict[str, CheckFn] | None = None,
    context: Mapping[str, object] | ContextSchema | None = None,
    profile: str | None = None,
    allow_warnings: bool = False,
    allow_inconclusive: bool = False,
    allow_severity_downgrade: bool = False,
    dem_options: Mapping[str, Any] | None = None,
    prefer_dem: bool = True,
) -> list[TaskPreflightResult]:
    """Run :func:`preflight_tasks` and raise ``AssertionError`` if any task fails."""
    outcomes = preflight_tasks(
        tasks,
        checks=checks,
        context=context,
        profile=profile,
        allow_warnings=allow_warnings,
        allow_inconclusive=allow_inconclusive,
        allow_severity_downgrade=allow_severity_downgrade,
        dem_options=dem_options,
        prefer_dem=prefer_dem,
    )
    failed = [o for o in outcomes if not o.passed]
    if failed:
        lines = [
            f"emlint.sinter pre-flight failed for {len(failed)} of {len(outcomes)} task(s):"
        ]
        for item in failed:
            if item.error is not None:
                lines.append(f"  - {item.label}: {item.error}")
            elif item.report is not None:
                bad = _failing_results(
                    item.report,
                    allow_warnings=allow_warnings,
                    allow_inconclusive=allow_inconclusive,
                )
                names = ", ".join(f"{r.name} ({r.severity})" for r in bad)
                lines.append(f"  - {item.label}: {names}")
        raise AssertionError("\n".join(lines))
    return outcomes


__all__ = [
    "TaskPreflightResult",
    "assert_tasks_valid",
    "preflight_tasks",
]
