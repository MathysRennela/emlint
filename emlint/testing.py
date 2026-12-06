"""Pytest-friendly assertion helpers for gating circuits and DEMs in unit tests.

This module keeps ``pytest`` strictly optional: importing ``emlint`` or
``emlint.testing`` never requires ``pytest`` at runtime.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import stim

import emlint
from emlint.context import ContextSchema
from emlint.model import ErrorModel
from emlint.report import CheckFn, PropertyResult, Report

LintSource = stim.DetectorErrorModel | stim.Circuit | ErrorModel | str | Path


def _format_failure_summary(
    report: Report,
    *,
    failing: list[PropertyResult],
    profile: str | None,
) -> str:
    header = "emlint.testing.assert_valid failed"
    if profile is not None:
        header += f" (profile={profile!r})"
    lines = [
        header
        + f": {len(failing)} finding(s) across "
        + f"{report.num_detectors} detector(s), "
        + f"{report.num_observables} observable(s), "
        + f"{report.num_error_mechanisms} mechanism(s)."
    ]
    for res in failing:
        tag = res.status if res.status != "verdict" else res.severity
        lines.append(f"  - [{tag}] {res.name}: {res.message}")
        if res.counter_example:
            lines.append(f"      counter-example: {res.counter_example}")
        if res.hint:
            lines.append(f"      hint: {res.hint}")
    return "\n".join(lines)


def _check_error_model(
    model: ErrorModel,
    *,
    checks: dict[str, CheckFn] | None,
    context: Mapping[str, object] | ContextSchema | None,
    profile: str | None,
    allow_severity_downgrade: bool,
) -> Report:
    """Run the shared ``emlint.check`` dispatcher on a pre-built ``ErrorModel``.

    The caller's model is deep-copied so neither context application nor any
    check can mutate it. Metadata already attached to the model (e.g.
    ``expected_observables``) is kept unless *context* sets that field, so
    ``assert_valid(model)`` never reports less than ``emlint.check`` would on
    the same declarations.
    """
    from emlint import _check_model, _parse_run_context, _resolve_profile_checks

    selected, profile_obj = _resolve_profile_checks(checks, profile)
    parsed_context, run_context = _parse_run_context(context)
    model_copy = copy.deepcopy(model)
    parsed_context.apply_to_model(model_copy)
    return _check_model(
        model_copy,
        selected,
        profile=profile,
        profile_obj=profile_obj,
        parsed_context=parsed_context,
        run_context=run_context,
        disabled_checks=None,
        allow_severity_downgrade=allow_severity_downgrade,
    )


def assert_valid(
    source: LintSource,
    *,
    checks: dict[str, CheckFn] | None = None,
    context: Mapping[str, object] | ContextSchema | None = None,
    profile: str | None = None,
    allow_warnings: bool = False,
    allow_inconclusive: bool = False,
    allow_severity_downgrade: bool = False,
    dem_options: Mapping[str, Any] | None = None,
    allow_vacuous: bool = False,
) -> Report:
    """Lint *source* and raise ``AssertionError`` with a readable summary on failure.

    Parameters
    ----------
    source:
        A ``stim.DetectorErrorModel``, ``stim.Circuit``, ``ErrorModel``,
        ``pathlib.Path``, or DEM string/path. When a ``stim.Circuit`` is
        passed, it is compiled via ``source.detector_error_model(**dem_options)``.
    checks, context, profile, allow_severity_downgrade:
        Forwarded to :func:`emlint.check`. An empty *checks* mapping raises
        ``ValueError`` (no checks selected): it never passes vacuously.
    allow_warnings:
        When ``False`` (default), warning-severity verdicts fail the assertion.
        When ``True``, only error-severity verdicts (and inconclusive results
        unless ``allow_inconclusive=True``) fail. ``info``-severity results
        never fail ``assert_valid``.
    allow_inconclusive:
        When ``False`` (default), ``status="inconclusive"`` results fail the
        assertion so missing context or broken substrates never pass silently.
    dem_options:
        Optional keyword arguments forwarded to
        ``stim.Circuit.detector_error_model(**dem_options)`` when *source* is
        a ``stim.Circuit``.
    allow_vacuous:
        When ``False`` (default), a vacuous report (``Report.is_vacuous``: the
        DEM has no error mechanisms, so the mechanism-level checks audited
        nothing) fails the assertion. Pass ``True`` to accept an empty noise
        model deliberately.
    """
    if isinstance(source, stim.Circuit):
        options = dict(dem_options or {})
        try:
            compiled: stim.DetectorErrorModel = source.detector_error_model(**options)
        except Exception as exc:  # noqa: BLE001
            raise AssertionError(
                f"emlint.testing.assert_valid failed: circuit could not compile "
                f"to a DetectorErrorModel ({exc})"
            ) from exc
        report = emlint.check(
            compiled,
            checks=checks,
            context=context,
            profile=profile,
            allow_severity_downgrade=allow_severity_downgrade,
        )
    elif isinstance(source, ErrorModel):
        if dem_options:
            raise ValueError("dem_options is only valid when source is a stim.Circuit")
        report = _check_error_model(
            source,
            checks=checks,
            context=context,
            profile=profile,
            allow_severity_downgrade=allow_severity_downgrade,
        )
    else:
        if dem_options:
            raise ValueError("dem_options is only valid when source is a stim.Circuit")
        report = emlint.check(
            source,
            checks=checks,
            context=context,
            profile=profile,
            allow_severity_downgrade=allow_severity_downgrade,
        )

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

    if failing:
        raise AssertionError(
            _format_failure_summary(report, failing=failing, profile=profile)
        )
    if report.is_vacuous and not allow_vacuous:
        raise AssertionError(
            "emlint.testing.assert_valid failed: vacuous report: the DEM has no "
            "error mechanisms, so the mechanism-level checks audited nothing "
            f"({report.num_detectors} detector(s), {report.num_observables} "
            "observable(s)). Pass allow_vacuous=True to accept an empty noise "
            "model deliberately."
        )
    return report


def make_assert_valid_fixture(
    *,
    checks: dict[str, CheckFn] | None = None,
    context: Mapping[str, object] | ContextSchema | None = None,
    profile: str | None = None,
    allow_warnings: bool = False,
    allow_inconclusive: bool = False,
    allow_severity_downgrade: bool = False,
    dem_options: Mapping[str, Any] | None = None,
    allow_vacuous: bool = False,
) -> Callable[[LintSource], Report]:
    """Return a pre-configured ``assert_valid`` callable for use in pytest fixtures.

    Example in ``conftest.py``::

        import pytest
        from emlint.testing import make_assert_valid_fixture

        @pytest.fixture
        def assert_dem_valid():
            return make_assert_valid_fixture(profile="graphlike")
    """

    def _bound(source: LintSource, **overrides: Any) -> Report:
        merged_dem_options = dict(dem_options or {})
        if "dem_options" in overrides and overrides["dem_options"] is not None:
            merged_dem_options.update(overrides.pop("dem_options"))
        return assert_valid(
            source,
            checks=overrides.pop("checks", checks),
            context=overrides.pop("context", context),
            profile=overrides.pop("profile", profile),
            allow_warnings=overrides.pop("allow_warnings", allow_warnings),
            allow_inconclusive=overrides.pop("allow_inconclusive", allow_inconclusive),
            allow_severity_downgrade=overrides.pop(
                "allow_severity_downgrade", allow_severity_downgrade
            ),
            dem_options=merged_dem_options or None,
            allow_vacuous=overrides.pop("allow_vacuous", allow_vacuous),
            **overrides,
        )

    return _bound


__all__ = [
    "LintSource",
    "assert_valid",
    "make_assert_valid_fixture",
]
