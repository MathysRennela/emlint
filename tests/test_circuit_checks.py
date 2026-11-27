"""Coverage for emlint.circuits (circlint minimal slice)."""

from __future__ import annotations

import stim
from hypothesis import example, given, settings
import hypothesis.strategies as st

from helpers import assert_failed
from emlint.circuits import (
    EXPERIMENTAL_CIRCUIT_CHECKS,
    check_detector_record_validity,
    check_irreducible_hook_excess,
    check_noiseless_detector_determinism,
    check_nondeterministic_detector,
    check_observable_record_validity,
    check_rec_target_validity,
)

_DETERMINISTIC = "M 0\nM 0\nDETECTOR rec[-1] rec[-2]"
_NONDETERMINISTIC = "H 0\nM 0\nH 0\nM 0\nDETECTOR rec[-1] rec[-2]"
_REC_TOO_DEEP = "M 0\nDETECTOR rec[-2]"
_OBS_TOO_DEEP = "M 0\nDETECTOR rec[-1]\nOBSERVABLE_INCLUDE(0) rec[-2]"


def test_check_fns_accept_a_circuit_context() -> None:
    from emlint.circuits import from_circuit

    context = from_circuit(stim.Circuit(_DETERMINISTIC))
    assert check_detector_record_validity(context).passed
    assert check_observable_record_validity(context).passed


def test_detector_record_validity_flags_unresolvable_rec_target() -> None:
    result = check_detector_record_validity(stim.Circuit(_REC_TOO_DEEP))

    assert not result.passed
    assert result.name == "detector_record_validity"
    assert result.counter_example is not None
    assert result.counter_example_data["violation_count"] == 1


def test_observable_record_validity_flags_unresolvable_rec_target() -> None:
    result = check_observable_record_validity(stim.Circuit(_OBS_TOO_DEEP))

    assert not result.passed
    assert result.name == "observable_record_validity"
    assert result.counter_example is not None


def test_detector_record_validity_skips_on_non_circuit() -> None:
    result = check_detector_record_validity(123)

    assert not result.passed
    assert result.status == "skipped"


def test_skip_paths_carry_the_declared_severity() -> None:
    # Skip-path results (unsupported input, invalid
    # max_shown) must label the check's declared severity, matching the
    # severity of its verdict-family results.
    circuit = stim.Circuit("M 0\nDETECTOR rec[-1]")
    for name, fn in EXPERIMENTAL_CIRCUIT_CHECKS.items():
        declared = fn(circuit).severity

        non_circuit = fn("error(0.01) D0")
        assert non_circuit.status == "skipped", name
        assert non_circuit.severity == declared, name

        bad_max_shown = fn(circuit, 0)
        assert bad_max_shown.status == "skipped", name
        assert bad_max_shown.severity == declared, name


def test_noiseless_determinism_fails_on_nondeterministic_detector() -> None:
    result = check_noiseless_detector_determinism(stim.Circuit(_NONDETERMINISTIC))

    assert not result.passed
    assert result.status == "verdict"
    assert result.severity == "error"
    assert result.counter_example is not None
    assert result.counter_example_data["first_collapse_only"] is True


def test_noiseless_determinism_fails_on_random_single_record_detector() -> None:
    circuit = stim.Circuit("H 0\nM 0\nDETECTOR rec[-1]")

    result = assert_failed(check_noiseless_detector_determinism(circuit))

    assert result.status == "verdict"
    assert result.severity == "error"
    assert "non-deterministic" in result.message.lower()


def test_noiseless_determinism_reports_nondeterministic_observable() -> None:
    circuit = stim.Circuit("H 0\nM 0\nM 1\nOBSERVABLE_INCLUDE(0) rec[-1] rec[-2]")

    result = check_noiseless_detector_determinism(circuit)

    assert not result.passed
    assert result.status == "verdict"
    assert result.severity == "error"
    assert result.counter_example_data["nondeterministic"][0]["kind"] == "observable"
    assert "observable" in result.message.lower()
    assert "detector that fires" not in result.message.lower()


def test_noiseless_determinism_detects_split_nondeterministic_observable() -> None:
    circuit = stim.Circuit(
        "H 0\nM 0\nM 1\n"
        "OBSERVABLE_INCLUDE(0) rec[-1]\n"
        "OBSERVABLE_INCLUDE(0) rec[-2]"
    )

    result = check_noiseless_detector_determinism(circuit)

    assert not result.passed
    assert result.status == "verdict"
    assert result.severity == "error"
    assert result.counter_example_data["nondeterministic"][0]["kind"] == "observable"


def test_noiseless_determinism_passes_split_deterministic_observable() -> None:
    circuit = stim.Circuit(
        "H 0\nCX 0 1\nM 0 1\n"
        "OBSERVABLE_INCLUDE(0) rec[-1]\n"
        "OBSERVABLE_INCLUDE(0) rec[-2]"
    )

    result = check_noiseless_detector_determinism(circuit)

    assert result.passed
    assert result.status == "verdict"


def test_noiseless_determinism_aggregates_observable_targets_across_repeats() -> None:
    circuit = stim.Circuit(
        "H 0\nREPEAT 2 {\n    M 0\n    OBSERVABLE_INCLUDE(0) rec[-1]\n}"
    )

    result = check_noiseless_detector_determinism(circuit)

    assert result.passed
    assert result.status == "verdict"


def test_noiseless_determinism_passes_when_parity_is_stabilizer() -> None:
    result = check_noiseless_detector_determinism(stim.Circuit(_DETERMINISTIC))

    assert result.passed
    assert result.status == "verdict"


def test_max_shown_validation() -> None:
    result = check_noiseless_detector_determinism(stim.Circuit(_DETERMINISTIC), 0)

    assert not result.passed
    assert result.status == "skipped"
    assert "max_shown" in result.message


def test_legacy_names_are_still_available() -> None:
    circuit = stim.Circuit(_DETERMINISTIC)

    legacy_rec = check_rec_target_validity(circuit)
    legacy_nondet = check_nondeterministic_detector(circuit)

    assert legacy_rec.name == "rec_target_validity"
    assert legacy_rec.passed
    assert legacy_nondet.name == "nondeterministic_detector"
    # Both legacy aliases report the same underlying analysis.
    assert legacy_nondet.status == check_noiseless_detector_determinism(circuit).status


# ---------------------------------------------------------------------------
# REPEAT-block and adversarial coverage for rec-target validity (#116)
# ---------------------------------------------------------------------------


def test_detector_record_validity_passes_inside_repeat_block() -> None:
    circuit = stim.Circuit("M 0\nREPEAT 4 {\n    M 0\n    DETECTOR rec[-2] rec[-1]\n}")
    result = check_detector_record_validity(circuit)
    assert result.passed
    assert result.status == "verdict"


def test_detector_record_validity_flags_first_iteration_underflow_in_repeat() -> None:
    """Later iterations would have enough measurements, but iteration 1 fails."""
    circuit = stim.Circuit("REPEAT 4 {\n    M 0\n    DETECTOR rec[-2] rec[-1]\n}")
    result = check_detector_record_validity(circuit)
    assert not result.passed
    assert result.status == "verdict"
    assert result.severity == "error"
    assert "REPEAT@0(first iteration)" in result.counter_example
    assert result.counter_example_data["violation_count"] == 1


def test_detector_record_validity_accounts_for_accumulated_repeat_measurements() -> (
    None
):
    valid = stim.Circuit("REPEAT 3 {\n    M 0\n}\nDETECTOR rec[-3] rec[-1]")
    assert check_detector_record_validity(valid).passed

    invalid = stim.Circuit("REPEAT 3 {\n    M 0\n}\nDETECTOR rec[-4] rec[-1]")
    result = check_detector_record_validity(invalid)
    assert not result.passed
    assert result.status == "verdict"
    assert "rec[-4]" in result.counter_example


def test_observable_record_validity_repeat_and_nested_repeat() -> None:
    valid = stim.Circuit(
        "REPEAT 2 {\n"
        "    REPEAT 2 {\n"
        "        M 0\n"
        "    }\n"
        "}\n"
        "OBSERVABLE_INCLUDE(0) rec[-4] rec[-1]"
    )
    assert check_observable_record_validity(valid).passed

    invalid = stim.Circuit(
        "REPEAT 2 {\n" "    M 0\n" "    OBSERVABLE_INCLUDE(0) rec[-2]\n" "}"
    )
    result = check_observable_record_validity(invalid)
    assert not result.passed
    assert result.status == "verdict"
    assert result.severity == "error"
    assert "rec[-2]" in result.counter_example


@given(n=st.integers(min_value=1, max_value=20))
def test_rec_target_validity_passes_for_n_measurements(n: int) -> None:
    # A detector referencing the last n measurements resolves.
    body = "M 0\n" * n + f"DETECTOR rec[-{n}] rec[-1]"
    result = check_detector_record_validity(stim.Circuit(body))
    assert result.passed is True
    assert result.status == "verdict"


@given(k=st.integers(min_value=2, max_value=5))
def test_rec_target_validity_flags_first_iteration_underflow(k: int) -> None:
    circuit = stim.Circuit(f"REPEAT 2 {{\n    M 0\n    DETECTOR rec[-{k}] rec[-1]\n}}")
    result = check_detector_record_validity(circuit)
    assert not result.passed
    assert result.status == "verdict"
    assert result.severity == "error"


@given(n=st.integers(min_value=1, max_value=10))
def test_noiseless_determinism_passes_deterministic_stabilizer(n: int) -> None:
    # n measurements on one qubit followed by a detector pairing the first and last:
    # parity is deterministic (product of two measurements of the same qubit).
    body = "M 0\n" * n + "DETECTOR rec[-1] rec[-2]"
    # need at least 2 measurements; guard
    if n < 2:
        return
    result = check_noiseless_detector_determinism(stim.Circuit(body))
    assert result.passed is True
    assert result.status == "verdict"


@example(qubit=0, annotation="detector", random_measurement=False)
@example(qubit=0, annotation="detector", random_measurement=True)
@example(qubit=0, annotation="observable", random_measurement=False)
@example(qubit=0, annotation="observable", random_measurement=True)
@given(
    qubit=st.integers(min_value=0, max_value=8),
    annotation=st.sampled_from(("detector", "observable")),
    random_measurement=st.booleans(),
)
@settings(max_examples=16, deadline=None)
def test_single_record_annotations_match_exact_determinism_boundary(
    qubit: int, annotation: str, random_measurement: bool
) -> None:
    prefix = f"H {qubit}\n" if random_measurement else ""
    if annotation == "detector":
        suffix = "DETECTOR rec[-1]"
    else:
        suffix = "OBSERVABLE_INCLUDE(0) rec[-1]"
    circuit = stim.Circuit(f"{prefix}M {qubit}\n{suffix}")

    result = assert_failed(check_noiseless_detector_determinism(circuit))

    assert result.severity == "error"
    if random_measurement:
        assert result.status == "verdict"
        assert "non-deterministic" in result.message.lower()
    else:
        assert result.status == "inconclusive"
        assert "deterministic" in result.message.lower()


@given(n=st.integers(min_value=1, max_value=6))
def test_irreducible_hook_excess_passes_on_single_qubit(n: int) -> None:
    # Single-qubit (no 2-qubit gates) circuits have no check cycles; pass.
    circuit = stim.Circuit("M 0\n" * n)
    result = check_irreducible_hook_excess(circuit)
    assert result.passed is True
    assert result.status == "verdict"


@given(
    task=st.sampled_from(
        ["surface_code:rotated_memory_z", "surface_code:rotated_memory_x"]
    ),
    distance=st.sampled_from([3, 5]),
    rounds=st.sampled_from([1, 2, 3]),
)
def test_noiseless_determinism_passes_on_generated_circuits(
    task: str, distance: int, rounds: int
) -> None:
    circuit = stim.Circuit.generated(task, distance=distance, rounds=rounds)
    result = check_noiseless_detector_determinism(circuit)
    assert result.passed is True
    assert result.status == "verdict"
    assert result.severity == "error"


@given(
    task=st.sampled_from(
        ["surface_code:rotated_memory_z", "surface_code:rotated_memory_x"]
    ),
    distance=st.sampled_from([3, 5]),
)
def test_rec_target_validity_passes_on_generated_circuits(
    task: str, distance: int
) -> None:
    circuit = stim.Circuit.generated(task, distance=distance, rounds=3)
    for fn in (
        check_rec_target_validity,
        check_detector_record_validity,
        check_observable_record_validity,
    ):
        result = fn(circuit)
        assert result.passed is True, (
            task,
            distance,
            fn.__name__,
            result.counter_example,
        )
        assert result.status == "verdict"


@given(n=st.integers(min_value=1, max_value=8))
def test_noiseless_determinism_passes_on_empty_parity_circuit(n: int) -> None:
    # No detectors/observables → skipped (not a pass, but not a false fail).
    circuit = stim.Circuit("M 0\n" * n)
    result = check_noiseless_detector_determinism(circuit)
    assert result.status == "skipped"
    assert not result.passed


@given(
    task=st.sampled_from(
        ["surface_code:rotated_memory_z", "surface_code:rotated_memory_x"]
    ),
    distance=st.sampled_from([3, 5]),
)
def test_irreducible_hook_excess_verdict_on_generated_circuits(
    task: str, distance: int
) -> None:
    circuit = stim.Circuit.generated(task, distance=distance, rounds=3)
    result = check_irreducible_hook_excess(circuit)
    assert result.status == "verdict"
    assert result.passed is True


def test_rec_target_validity_passes_on_empty_circuit() -> None:
    result = check_rec_target_validity(stim.Circuit(""))
    assert result.passed is True
    assert result.status == "verdict"


def test_rec_target_validity_skips_on_non_circuit() -> None:
    for fn in (
        check_rec_target_validity,
        check_detector_record_validity,
        check_observable_record_validity,
        check_noiseless_detector_determinism,
        check_irreducible_hook_excess,
    ):
        bad = fn(123)
        assert not bad.passed
        assert bad.status == "skipped"


def test_noiseless_determinism_skips_on_non_circuit() -> None:
    result = check_noiseless_detector_determinism("not a circuit")
    assert not result.passed
    assert result.status == "skipped"


def test_irreducible_hook_excess_skips_on_non_circuit() -> None:
    result = check_irreducible_hook_excess(42)
    assert not result.passed
    assert result.status == "skipped"


def test_record_validity_adversarial_inputs_skip_cleanly() -> None:
    for fn in (check_detector_record_validity, check_observable_record_validity):
        bad_input = fn("not a circuit")
        assert not bad_input.passed
        assert bad_input.status == "skipped"

        bad_max = fn(stim.Circuit(_DETERMINISTIC), 0)
        assert not bad_max.passed
        assert bad_max.status == "skipped"

        bool_max = fn(stim.Circuit(_DETERMINISTIC), True)
        assert not bool_max.passed
        assert bool_max.status == "skipped"


# ---------------------------------------------------------------------------
# Rec-target drift fixtures: unresolvable and non-deterministic forms.
# A builder-versus-instrument disagreement is a two-artifact differential
# property, not a single-circuit noiseless determinism predicate, so it is
# not covered here.
# ---------------------------------------------------------------------------


def test_rec_drift_catastrophic_form_flags_unresolvable_rec_target() -> None:
    """Skip-schedule offset drift can push a rec target before the first
    measurement, making the DEM unbuildable — the catastrophic form."""
    circuit = stim.Circuit("M 0\nDETECTOR rec[-2] rec[-1]")

    rec = check_rec_target_validity(circuit)
    assert not rec.passed

    det = check_noiseless_detector_determinism(circuit)
    assert not det.passed
    assert det.status == "inconclusive"


def test_rec_drift_wrong_pairing_form_flags_nondeterministic_detector() -> None:
    """Drift can also leave every target resolvable but pair the wrong records,
    so the noiseless detector parity is random."""
    circuit = stim.Circuit("H 0\nM 0\nDETECTOR rec[-1]\nM 0\nDETECTOR rec[-2] rec[-1]")

    rec = check_rec_target_validity(circuit)
    assert rec.passed  # every target resolves

    det = check_noiseless_detector_determinism(circuit)
    assert not det.passed
    assert det.status == "verdict"
    assert det.severity == "error"
    assert "D0" in det.counter_example
