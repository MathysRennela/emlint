"""Adversarial tests for GitHub Actions selective-CI skip logic and ci_audit.py.

Guards against selective-CI regressions where ``paths`` / ``paths-ignore``
filters accidentally skip checks when core source, fixtures, or manifests
change. Also tests ``tools/ci_audit.py`` offline on synthetic job payloads.
"""

from __future__ import annotations

import json
from pathlib import Path
from pathlib import PurePosixPath
import re
import sys

import pytest

yaml = pytest.importorskip("yaml")

_REPO_ROOT = Path(__file__).resolve().parent.parent
_WORKFLOWS = _REPO_ROOT / ".github" / "workflows"


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Translate a GitHub Actions path filter glob into an anchored regex."""
    i = 0
    out = ["^"]
    n = len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                if i + 2 < n and pattern[i + 2] == "/":
                    out.append("(?:.*/)?")
                    i += 3
                else:
                    out.append(".*")
                    i += 2
            else:
                out.append("[^/]*")
                i += 1
        elif ch == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(ch))
            i += 1
    out.append("$")
    return re.compile("".join(out))


def _matches_path_filter(path: str, patterns: list[str]) -> bool:
    """Evaluate ordered positive and ``!``-negated GitHub Actions path patterns."""
    normalized = str(PurePosixPath(path))
    matched = False
    for raw in patterns:
        negated = raw.startswith("!")
        pat = raw[1:] if negated else raw
        if _glob_to_regex(pat).match(normalized):
            matched = not negated
    return matched


def _workflow_triggers_for_files(
    trigger_cfg: dict[str, object], changed_files: list[str]
) -> bool:
    """Return True if GitHub Actions would run a trigger for ``changed_files``."""
    paths = trigger_cfg.get("paths")
    paths_ignore = trigger_cfg.get("paths-ignore")
    if isinstance(paths, list):
        return any(_matches_path_filter(f, paths) for f in changed_files)
    if isinstance(paths_ignore, list):
        return any(not _matches_path_filter(f, paths_ignore) for f in changed_files)
    return True


def _load_workflow(filename: str) -> dict[str, object]:
    path = _WORKFLOWS / filename
    if not path.is_file():
        pytest.skip(f"workflow {filename} not present in this checkout")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    # PyYAML parses unquoted YAML 1.1 key `on:` as boolean True.
    on_block = data.get("on", data.get(True))
    assert isinstance(on_block, dict), f"{filename} missing 'on:' block"
    return on_block


# ---------------------------------------------------------------------------
# Adversarial selective-CI skip-logic tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("event", ["push", "pull_request"])
@pytest.mark.parametrize(
    "critical_path",
    [
        "emlint/__init__.py",
        "emlint/model.py",
        "emlint/checks/coverage.py",
        "emlint/circuits/distance.py",
        "emlint/codes/checks.py",
        "experimental/checks.py",
        "tests/conftest.py",
        "tests/test_cli.py",
        "tools/review_packet.py",
        "tools/ci_audit.py",
        "pyproject.toml",
        ".github/workflows/ci.yml",
    ],
)
def test_ci_never_skips_critical_code_or_fixtures(
    event: str, critical_path: str
) -> None:
    on_block = _load_workflow("ci.yml")
    trigger = on_block[event]
    assert isinstance(trigger, dict)
    assert _workflow_triggers_for_files(
        trigger, [critical_path]
    ), f"ci.yml ({event}) would skip critical path {critical_path!r}"


@pytest.mark.parametrize("event", ["push", "pull_request"])
@pytest.mark.parametrize(
    "doc_only_path",
    [
        "README.md",
        "docs/checks.md",
        "notes/design/EXAMPLE.md",
        "papers/example/MANUSCRIPT.md",
    ],
)
def test_ci_skips_pure_documentation_changes(event: str, doc_only_path: str) -> None:
    on_block = _load_workflow("ci.yml")
    trigger = on_block[event]
    assert isinstance(trigger, dict)
    assert not _workflow_triggers_for_files(
        trigger, [doc_only_path]
    ), f"ci.yml ({event}) ran unnecessarily for doc-only path {doc_only_path!r}"


def test_ci_runs_when_doc_and_code_change_together() -> None:
    on_block = _load_workflow("ci.yml")
    trigger = on_block["pull_request"]
    assert isinstance(trigger, dict)
    assert _workflow_triggers_for_files(trigger, ["docs/checks.md", "emlint/model.py"])


def test_slow_workflow_triggers_on_guarded_paths_and_skips_markdown() -> None:
    on_block = _load_workflow("slow.yml")
    trigger = on_block["pull_request"]
    assert isinstance(trigger, dict)
    for must_trigger in (
        "emlint/checks/distance.py",
        "experimental/checks.py",
        "tests/conftest.py",
        "tests/test_corpus_oracle.py",
        "tests/test_perf_budget.py",
        "notes/audits/validation/corpus.json",
        ".github/workflows/slow.yml",
    ):
        assert _workflow_triggers_for_files(
            trigger, [must_trigger]
        ), f"slow.yml missed guarded path {must_trigger!r}"
    assert not _workflow_triggers_for_files(
        trigger, ["notes/audits/validation/README.md"]
    )
    assert not _workflow_triggers_for_files(trigger, ["docs/index.md"])


def test_glob_matcher_handles_doublestar_and_negation() -> None:
    patterns = ["notes/**", "!**/*.md"]
    assert _matches_path_filter("notes/audits/data.json", patterns)
    assert not _matches_path_filter("notes/audits/README.md", patterns)
    assert not _matches_path_filter("emlint/model.py", patterns)


# ---------------------------------------------------------------------------
# Offline unit tests for tools/ci_audit.py
# ---------------------------------------------------------------------------


def test_ci_audit_decomposes_wait_setup_and_running(tmp_path: Path) -> None:
    audit_path = _REPO_ROOT / "tools" / "ci_audit.py"
    if not audit_path.is_file():
        pytest.skip("dev-only tools/ci_audit.py not present")
    sys.path.insert(0, str(audit_path.parent))
    import ci_audit  # noqa: E402

    sample_jobs = [
        {
            "name": "test (3.12)",
            "conclusion": "success",
            "created_at": "2026-12-08T10:00:00Z",
            "started_at": "2026-12-08T10:00:05Z",
            "completed_at": "2026-12-08T10:01:35Z",
            "steps": [
                {
                    "name": "Set up Python 3.12",
                    "started_at": "2026-12-08T10:00:05Z",
                    "completed_at": "2026-12-08T10:00:15Z",
                },
                {
                    "name": "Install package and test dependencies",
                    "started_at": "2026-12-08T10:00:15Z",
                    "completed_at": "2026-12-08T10:00:25Z",
                },
                {
                    "name": "Run tests (warnings as errors)",
                    "started_at": "2026-12-08T10:00:25Z",
                    "completed_at": "2026-12-08T10:01:35Z",
                },
            ],
        },
        {
            "name": "lint-and-smoke",
            "conclusion": "failure",
            "created_at": "2026-12-08T10:00:00Z",
            "started_at": "2026-12-08T10:00:02Z",
            "completed_at": "2026-12-08T10:00:20Z",
            "steps": [],
        },
    ]
    breakdowns = ci_audit.decompose_jobs(sample_jobs, job_prefix="test (3.12)")
    assert len(breakdowns) == 1
    b = breakdowns[0]
    assert b.queue_wait_s == 5.0
    assert b.setup_s == 20.0
    assert b.running_s == 70.0
    assert b.total_s == 90.0

    summary = ci_audit.summarize(breakdowns)
    assert summary["jobs_analyzed"] == 1
    assert summary["queue_wait"]["p50_s"] == 5.0
    assert summary["setup"]["p50_s"] == 20.0
    assert summary["running"]["p50_s"] == 70.0
    assert summary["steps"][0]["name"] == "Run tests (warnings as errors)"

    snap = tmp_path / "jobs.json"
    snap.write_text(json.dumps({"jobs": sample_jobs}), encoding="utf-8")
    assert ci_audit.main(["--from-json", str(snap), "--job", "test (3.12)"]) == 0
