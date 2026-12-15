"""Subsystem codes are outside the code layer's domain and must fail loudly.

The code layer accepts stabilizer codes only. A user who passes a subsystem code's gauge generators as
``stabilizers`` must get an ``error`` from ``stabilizer_commutativity``, not a
pass: gauge generators of a code with gauge qubits do not mutually commute.

Fixtures: Bacon-Shor codes on an L x L grid, qubit (r, c) at index r * L + c,
X-type gauge generators on vertically adjacent pairs and Z-type gauge
generators on horizontally adjacent pairs.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from emlint.codes import (
    CODE_SCHEMA_VERSION,
    check_code,
    from_json,
    from_pauli_strings,
)
from emlint.codes.checks import check_stabilizer_commutativity


def _bacon_shor_gauge_generators(size: int) -> list[str]:
    n = size * size
    gens: list[str] = []
    for r in range(size - 1):
        for c in range(size):
            p = ["I"] * n
            p[r * size + c] = "X"
            p[(r + 1) * size + c] = "X"
            gens.append("".join(p))
    for r in range(size):
        for c in range(size - 1):
            p = ["I"] * n
            p[r * size + c] = "Z"
            p[r * size + c + 1] = "Z"
            gens.append("".join(p))
    return gens


@pytest.mark.parametrize("size", [2, 3])
def test_gauge_generators_as_stabilizers_fail_commutativity(size: int) -> None:
    gens = _bacon_shor_gauge_generators(size)
    assert len(gens) == 2 * size * (size - 1)
    code = from_pauli_strings(size * size, gens)
    result = check_stabilizer_commutativity(code)
    assert result.status == "verdict"
    assert not result.passed, result.message
    assert result.severity == "error"
    assert result.counter_example is not None
    assert result.counter_example_data is not None
    assert result.counter_example_data["num_anticommuting_pairs"] > 0


@pytest.mark.parametrize("size", [2, 3])
def test_gauge_generators_as_stabilizers_fail_full_battery(size: int) -> None:
    gens = _bacon_shor_gauge_generators(size)
    code = from_pauli_strings(size * size, gens, k_claimed=1)
    report = check_code(code)
    assert not report.all_passed()
    by_name = {r.name: r for r in report.results}
    commutativity = by_name["stabilizer_commutativity"]
    assert not commutativity.passed
    assert commutativity.status == "verdict"
    # With no valid stabilizer group the dependent checks never pass silently.
    for name in (
        "logical_dimension_corank",
        "logical_anticommutativity",
        "logical_synthesis",
    ):
        assert by_name[name].status == "skipped", (name, by_name[name].message)
    # n - rank S would be negative here (3x3: 9 - 12); the report carries 0.
    assert report.num_observables == 0
    assert report.diagnostics["logical_dimension"]["computed"] is False


def test_gauge_generators_as_stabilizers_json_spec_fails(tmp_path: Path) -> None:
    spec = {
        "schema_version": CODE_SCHEMA_VERSION,
        "n": 9,
        "stabilizers": _bacon_shor_gauge_generators(3),
    }
    path = tmp_path / "bacon_shor_3x3_gauge.json"
    path.write_text(json.dumps(spec))
    report = check_code(from_json(path))
    failed = [r.name for r in report.results if r.status == "verdict" and not r.passed]
    assert "stabilizer_commutativity" in failed
