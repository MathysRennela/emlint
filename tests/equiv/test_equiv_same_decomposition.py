"""The ``same-decomposition`` level: ``equivalent`` plus equal ``^`` decompositions.

A decoder rebuilt from a DEM (a matching decoder) is built from its ``^``
components. On the check-value battery, ``close`` held on a rate-conversion bug
that changed the decomposition, and such a decoder failed 2.6 to 3.4 times as
often. ``same-decomposition`` holds when ``equivalent`` holds and every
normal-form class has the same set of decompositions in both DEMs. It sits
between ``same-mechanisms`` and ``equivalent``, so the ladder stays monotone.
"""

from __future__ import annotations

import json

import emlint
from emlint.equiv.ladder import LEVELS


def _levels(a: str, b: str) -> dict[str, str]:
    return {lv.level: lv.status for lv in emlint.equiv(a, b).levels}


def test_level_order():
    assert LEVELS == (
        "identical",
        "same-mechanisms",
        "same-decomposition",
        "equivalent",
        "close",
    )


def test_differing_decomposition_fails_only_this_level_and_above():
    lv = _levels("error(0.1) D0 D1\n", "error(0.1) D0 ^ D1\n")
    assert lv["equivalent"] == "holds"
    assert lv["same-decomposition"] == "fails"
    assert lv["same-mechanisms"] == "fails"


def test_split_lines_with_equal_decomposition_hold():
    # Two lines that fold to one class with the same decomposition: the
    # mechanism multiset differs, the decomposition does not.
    a = "error(0.1) D0 ^ D1\nerror(0.1) D0 ^ D1\n"
    b = f"error({0.1 + 0.1 - 2 * 0.1 * 0.1!r}) D0 ^ D1\n"
    lv = _levels(a, b)
    assert lv["same-mechanisms"] == "fails"
    assert lv["same-decomposition"] == "holds"
    assert lv["equivalent"] == "holds"


def test_fails_when_equivalent_fails():
    lv = _levels("error(0.1) D0\n", "error(0.2) D0\n")
    assert lv["equivalent"] == "fails"
    assert lv["same-decomposition"] == "fails"


def test_ladder_is_monotone_on_examples():
    pairs = [
        ("error(0.1) D0\n", "error(0.1) D0\n"),
        ("error(0.1) D0 D1\n", "error(0.1) D0 ^ D1\n"),
        ("error(0.1) D0 ^ D1\nerror(0.1) D0 ^ D1\n", "error(0.18) D0 ^ D1\n"),
        ("error(0.1) D0\n", "error(0.2) D0\n"),
    ]
    for a, b in pairs:
        lv = _levels(a, b)
        holds = [lv[name] == "holds" for name in LEVELS]
        # Once a level holds, every weaker (later) level holds.
        first = holds.index(True) if True in holds else len(holds)
        assert all(holds[first:]), (a, b, lv)


def test_require_same_decomposition_from_the_cli(tmp_path):
    import subprocess
    import sys

    a = tmp_path / "a.dem"
    b = tmp_path / "b.dem"
    a.write_text("error(0.1) D0 D1\n")
    b.write_text("error(0.1) D0 ^ D1\n")
    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "emlint.cli",
            "equiv",
            str(a),
            str(b),
            "--require",
            "same-decomposition",
            "--format",
            "json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 1, run.stderr
    data = json.loads(run.stdout)
    assert [lv["level"] for lv in data["levels"]] == list(LEVELS)
