"""Error-severity checks never fail on Stim's own correct memory circuits.

Every well-formed DEM is the correct DEM of some circuit, so an error verdict
on a correct circuit means a check presumes something the circuit does not
satisfy. This sweep is how the strict-dem connectivity false failure was
found: Stim-generated memory circuits,
every nonempty subset of the generator's four noise sources, run under the
text-defined profiles with the syndrome-completeness claim declared.
"""

from __future__ import annotations

import itertools

import pytest
import stim

import emlint

TASKS = (
    "repetition_code:memory",
    "surface_code:rotated_memory_x",
    "surface_code:rotated_memory_z",
    "surface_code:unrotated_memory_x",
    "surface_code:unrotated_memory_z",
    "color_code:memory_xyz",
)
SOURCES = (
    "after_clifford_depolarization",
    "before_round_data_depolarization",
    "before_measure_flip_probability",
    "after_reset_flip_probability",
)
SUBSETS = [m for m in itertools.product((0, 1), repeat=4) if any(m)]
CONTEXT = {"circuit_role": "memory", "complete_syndrome": True}


def _dem(task: str, mask: tuple[int, ...]) -> stim.DetectorErrorModel:
    rates = {s: 1e-3 * (k + 1) * m for k, (s, m) in enumerate(zip(SOURCES, mask))}
    return stim.Circuit.generated(
        task, distance=3, rounds=3, **rates
    ).detector_error_model()


@pytest.mark.parametrize("task", TASKS)
@pytest.mark.parametrize("profile", ["strict-dem", "graphlike"])
def test_no_error_verdict_on_correct_generated_circuits(task, profile):
    failures = []
    for mask in SUBSETS:
        report = emlint.check(_dem(task, mask), profile=profile, context=CONTEXT)
        for r in report.results:
            if r.severity == "error" and r.status == "verdict" and not r.passed:
                failures.append((mask, r.name, r.message[:120]))
    assert not failures, failures
