"""Behavioural tests for uncovered paths of the circuit noise, localization and
record checks, the context parser and the ``ErrorModel`` tree validation.

Every test pins one observable outcome (status, message fragment, counter
example data, localization entry, or exception type and message).
"""

from __future__ import annotations

import dataclasses
from types import MappingProxyType

import pytest
import stim

from emlint.circuits.localization import (
    Pairing,
    _parse_mechanism,
    _structural_deviation,
    localize,
    verify_pairing,
)
from emlint.circuits.noise import (
    check_noise_model_intent,
    check_two_qubit_noise_operand_symmetry,
    classify_tick_layers,
)
from emlint.circuits.records import check_measurement_coverage, check_record_lookback
from emlint.context import ContextSchema, parse_context
from emlint.model import ErrorMechanism, ErrorModel
from helpers import assert_failed

# ---------------------------------------------------------------------------
# noise_model_intent: profile validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("profile", "fragment"),
    [
        ({"1q": [("X_ERROR",)]}, "['1q'][0] must be a (channel, arguments) pair"),
        ({"1q": [(5, 0.1)]}, "['1q'][0] channel must be a non-empty string"),
        ({"1q": [("X_ERROR", True)]}, "['1q'][0] arguments must be finite numbers"),
        (
            {"1q": [("X_ERROR", [0.1, "a"])]},
            "['1q'][0] arguments must be finite numbers",
        ),
        ({"1q": [("X_ERROR", [10**400])]}, "['1q'][0] arguments must be finite"),
        ({"1q": [("X_ERROR", float("inf"))]}, "['1q'][0] arguments must be finite"),
        ({"1q": [("BOGUS", 0.1)]}, "['1q'][0] has unknown channel 'BOGUS'"),
        ({"1q": [("H", 0.1)]}, "['1q'][0] channel 'H' is not a noise channel"),
        ({"weird": []}, "unknown classes ['weird']"),
    ],
)
def test_noise_model_intent_skips_malformed_profile_with_reason(profile, fragment):
    result = check_noise_model_intent(stim.Circuit("H 0"), expected_noise=profile)
    assert result.status == "skipped"
    assert not result.passed
    assert result.severity == "warning"
    assert "malformed expected_noise profile" in result.message
    assert fragment in result.counter_example_data["reason"]


def test_noise_model_intent_unresolvable_flip_on_gate_layer_is_disclosed_and_skipped():
    # FLIP in a non-meas class resolves as a reset flip; H is not a reset, so
    # the qubit-layer is left unchecked and counted, never silently passed.
    result = check_noise_model_intent(
        stim.Circuit("H 0"), expected_noise={"1q": [("FLIP", 0.01)]}
    )
    assert result.status == "skipped"
    assert not result.passed
    assert "no qubit-layer was constrained" in result.message
    assert "1 qubit-layer(s) with unresolvable FLIP left unchecked" in result.message


def test_classify_tick_layers_leaves_an_empty_tick_layer_unclassified():
    layers = classify_tick_layers(stim.Circuit("H 0\nTICK\nTICK\nH 0"))
    assert layers == [
        {0: (frozenset({"1q"}), ("H",))},
        {},
        {0: (frozenset({"1q"}), ("H",))},
    ]


# ---------------------------------------------------------------------------
# two_qubit_noise_operand_symmetry
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        # A Z flip right before an X-basis measurement only flips that record.
        "CX 0 1\nZ_ERROR(0.1) 0\nMX 0 1",
        # Both X and Z flips are absorbed by a following Y-basis measurement.
        "CX 0 1\nX_ERROR(0.1) 0\nMY 0 1",
        "CX 0 1\nZ_ERROR(0.1) 0\nMY 0 1",
    ],
)
def test_operand_symmetry_attributes_basis_flip_to_following_measurement(text):
    result = check_two_qubit_noise_operand_symmetry(stim.Circuit(text))
    assert result.status == "verdict"
    assert result.passed
    assert "All 1 entangling pair(s)" in result.message


def test_operand_symmetry_flags_flip_before_multi_qubit_pauli_measurement():
    # MPP is not a single-basis measurement: the X flip is not attributed to it.
    result = check_two_qubit_noise_operand_symmetry(
        stim.Circuit("CX 0 1\nX_ERROR(0.1) 0\nMPP X0*X1")
    )
    assert not result.passed
    assert result.status == "verdict"
    assert result.counter_example_data["pairs"][0]["noise_on_first"] == [
        ["X_ERROR", [0.1]]
    ]
    assert result.counter_example_data["pairs"][0]["noise_on_second"] == []


@pytest.mark.parametrize("annotation", ["SHIFT_COORDS(1)", "QUBIT_COORDS(1) 5"])
def test_operand_symmetry_looks_past_annotations_in_the_window(annotation):
    result = check_two_qubit_noise_operand_symmetry(
        stim.Circuit(f"CX 0 1\n{annotation}\nX_ERROR(0.1) 0")
    )
    assert not result.passed
    assert "q0 gets X_ERROR(0.1), q1 gets none" in result.counter_example


@pytest.mark.parametrize("targets", ["0 1", "2 3 0 1"])
def test_operand_symmetry_two_qubit_pauli_channel_term_on_the_pair_counts_as_2q(
    targets,
):
    # Only the XX term (two-qubit support) is non-zero; with "2 3 0 1" the
    # gate's pair is the second pair of the channel.
    pc2 = f"PAULI_CHANNEL_2(0,0,0,0,0.1,0,0,0,0,0,0,0,0,0,0) {targets}"
    result = check_two_qubit_noise_operand_symmetry(stim.Circuit("CX 0 1\n" + pc2))
    assert result.passed
    assert result.status == "verdict"


def test_operand_symmetry_pauli_channel_terms_on_a_stopped_operand_are_ignored():
    # H 0 ends qubit 0's window: the XI and XX terms after it are not gate
    # noise, so no operand noise is left to compare: skipped.
    pc2 = "PAULI_CHANNEL_2(0,0,0,0.1,0.1,0,0,0,0,0,0,0,0,0,0) 0 1"
    result = check_two_qubit_noise_operand_symmetry(stim.Circuit("CX 0 1\nH 0\n" + pc2))
    assert result.status == "skipped"
    assert result.counter_example_data["noisy_pairs"] == 0


def test_operand_symmetry_single_support_pauli_channel_term_on_open_operand_flags():
    # IX acts on qubit 1 only, whose window is still open after H 0.
    pc2 = "PAULI_CHANNEL_2(0.1,0,0,0,0,0,0,0,0,0,0,0,0,0,0) 0 1"
    result = check_two_qubit_noise_operand_symmetry(stim.Circuit("CX 0 1\nH 0\n" + pc2))
    assert not result.passed
    pair = result.counter_example_data["pairs"][0]
    assert pair["noise_on_first"] == []
    assert pair["noise_on_second"] == [["PAULI_CHANNEL_2:X", [0.1]]]


@pytest.mark.parametrize(
    "text",
    [
        # Minimal reproduction of the noise-before convention.
        "DEPOLARIZE1(0.001) 0 1\nCX 0 1\nDEPOLARIZE1(0.001) 0\nM 0",
        # Full ScaLERQEC SID-style circuit: single-qubit noise before every reset, gate, and measurement.
        (
            "DEPOLARIZE1(0.001) 0 1 2\nR 0 1 2\n"
            "DEPOLARIZE1(0.001) 0\nH 0\n"
            "DEPOLARIZE1(0.001) 0 1\nCX 0 1\n"
            "DEPOLARIZE1(0.001) 1 2\nCX 1 2\n"
            "DEPOLARIZE1(0.001) 0 2\nM 0 2\n"
            "DETECTOR rec[-2] rec[-1]"
        ),
        # TICK-separated noise-before convention.
        "DEPOLARIZE1(0.001) 0 1\nCX 0 1\nTICK\nDEPOLARIZE1(0.001) 0\nM 0",
    ],
)
def test_operand_symmetry_noise_before_operations_is_inconclusive(text):
    result = check_two_qubit_noise_operand_symmetry(stim.Circuit(text))
    assert not result.passed
    assert result.status == "inconclusive"
    assert result.severity == "warning"
    assert "before operations" in result.message
    assert result.counter_example is not None
    assert result.counter_example_data["noise_placement"] == "before_operations"


@pytest.mark.parametrize(
    "text",
    [
        # After-reset noise followed by buggy single-operand CX noise and ancilla M:
        # R 0 1 has no noise before it, so this is NOT a noise-before convention.
        "R 0 1\nDEPOLARIZE1(0.001) 0 1\nCX 0 1\nDEPOLARIZE1(0.001) 0\nM 0",
        # Trailing single-operand noise after the final gate is still flagged.
        "DEPOLARIZE1(0.001) 0 1\nCX 0 1\nDEPOLARIZE1(0.001) 0",
        # Zero-probability noise before CX does not count as effective pre-noise.
        "DEPOLARIZE1(0) 0 1\nCX 0 1\nDEPOLARIZE1(0.001) 0\nM 0",
    ],
)
def test_operand_symmetry_still_flags_after_gate_asymmetry_not_noise_before(text):
    result = assert_failed(check_two_qubit_noise_operand_symmetry(stim.Circuit(text)))
    assert result.status == "verdict"
    assert result.severity == "warning"
    assert "q0 gets DEPOLARIZE1(0.001), q1 gets none" in result.counter_example


def test_operand_symmetry_noise_before_with_no_entangling_gate_skips():
    result = check_two_qubit_noise_operand_symmetry(
        stim.Circuit("DEPOLARIZE1(0.001) 0\nR 0\nDEPOLARIZE1(0.001) 0\nM 0")
    )
    assert result.status == "skipped"
    assert result.counter_example_data["pairs_checked"] == 0


# ---------------------------------------------------------------------------
# localization: pairing
# ---------------------------------------------------------------------------

_NOISY = stim.Circuit("X_ERROR(0.1) 0\nM 0\nDETECTOR(1) rec[-1]")


def test_pairing_keeps_a_supplied_mappingproxy_as_is():
    options = MappingProxyType({"decompose_errors": True})
    pairing = Pairing("verified", options, "ok")
    assert pairing.dem_options is options


def test_verify_pairing_unparseable_dem_is_unverified_with_reason():
    pairing = verify_pairing(_NOISY, "error(0.1) D0 garbage(")
    assert pairing.status == "unverified"
    assert pairing.reason.startswith("supplied DEM does not parse:")


@pytest.mark.parametrize(
    "supplied",
    [
        "detector(1) D0",  # instruction count differs
        "detector(1) D0\nerror(0.1) D0",  # instruction types swapped
        "error(0.1) D1\ndetector(1) D0",  # targets differ
        "error(0.1) D0\ndetector(1,2) D0",  # argument count differs
        "error(0.1) D0\ndetector(2) D0",  # non-probability argument differs
    ],
)
def test_verify_pairing_with_tolerance_rejects_structural_differences(supplied):
    pairing = verify_pairing(_NOISY, supplied, pairing_tolerance=0.01)
    assert pairing.status == "mismatch"
    assert "(structure differs)" in pairing.reason
    assert pairing.tolerance == 0.01


def test_verify_pairing_with_tolerance_accepts_small_probability_drift():
    pairing = verify_pairing(
        _NOISY, "error(0.1000001) D0\ndetector(1) D0", pairing_tolerance=0.01
    )
    assert pairing.status == "verified"
    assert "largest relative deviation 1e-06" in pairing.reason


def test_structural_deviation_ignores_zero_probabilities():
    zero = stim.DetectorErrorModel("error(0) D0")
    assert _structural_deviation(zero, zero) == 0.0


def test_structural_deviation_never_matches_a_nan_probability():
    nan = stim.DetectorErrorModel()
    nan.append(
        stim.DemInstruction(
            "error", [float("nan")], [stim.target_relative_detector_id(0)]
        )
    )
    assert _structural_deviation(stim.DetectorErrorModel("error(0.1) D0"), nan) is None


# ---------------------------------------------------------------------------
# localization: mechanism parsing and localize()
# ---------------------------------------------------------------------------


def test_parse_mechanism_rejects_non_error_dem_instruction():
    detector = stim.DemInstruction(
        "detector", [], [stim.target_relative_detector_id(0)]
    )
    with pytest.raises(ValueError, match="not an error instruction"):
        _parse_mechanism(detector)


def test_parse_mechanism_skips_decomposition_separator_and_xors_components():
    assert _parse_mechanism("error(0.1) D0 ^ D1 L0") == (
        0.1,
        frozenset({0, 1}),
        frozenset({0}),
    )


def test_localize_with_unparseable_dem_blocks_absolute_mechanism():
    report = localize(_NOISY, "error(0.1) D0 garbage(", ["error(0.1) D0"])
    (entry,) = report.entries
    assert report.pairing.status == "unverified"
    assert entry.status == "blocked"
    assert entry.instance == "error(0.1) D0"
    assert entry.locations == ()
    assert "location suppressed: pairing unverified" in entry.reason


def test_localize_detector_only_witness_without_dem_is_skipped():
    report = localize(
        _NOISY, "error(0.1) D0 garbage(", ["error(0.1) D0 has temporal span 3"]
    )
    (entry,) = report.entries
    assert entry.status == "skipped"
    assert entry.instance is None
    assert "detector-only witness needs the DEM" in entry.reason


def test_localize_template_expansion_budget_is_disclosed():
    # The template matches every one of 10,001 iterations (> _MAX_INSTANCES).
    # An unknown DEM option keeps the pairing unverified, not mismatched.
    dem = "repeat 10001 {\n error(0.1) D0\n shift_detectors 1\n}"
    report = localize(_NOISY, dem, ["error(0.1) D0"], dem_options={"bogus": 1})
    (entry,) = report.entries
    assert report.pairing.status == "unverified"
    assert entry.status == "skipped"
    assert entry.reason == "template expansion exceeded 10000 instances"


def test_localize_reports_stim_explain_failure_as_skipped():
    circuit = stim.Circuit("M 0\nDETECTOR rec[-2]")
    report = localize(circuit, "error(0.1) D0", ["error(0.1) D0"])
    (entry,) = report.entries
    assert report.pairing.status == "unverified"
    assert entry.status == "skipped"
    assert entry.reason.startswith("stim could not explain:")
    assert report.counts()["skipped"] == 1


# ---------------------------------------------------------------------------
# records
# ---------------------------------------------------------------------------


def test_record_lookback_truncates_counter_example_to_max_shown():
    circuit = stim.Circuit(
        "M 0 1 2\nDETECTOR rec[-5]\nDETECTOR rec[-6]\nDETECTOR rec[-7]"
    )
    result = check_record_lookback(circuit, max_shown=1)
    assert not result.passed
    assert result.severity == "error"
    assert "rec[-5]" in result.counter_example
    assert "rec[-6]" not in result.counter_example
    assert "(and 2 more)" in result.counter_example
    assert result.counter_example_data["violation_count"] == 3


def test_maximality_pass_message_leaves_out_mpad_padding():
    # Regression: two MPAD records were counted as deterministic
    # measurement parities ("span all 3").
    from emlint.circuits import check_measurement_coverage

    r = check_measurement_coverage(
        "MPAD 0 1\nR 0\nM 0\nDETECTOR rec[-1]", maximality=True
    )
    assert r.passed
    assert "span all 1 deterministic measurement parities" in r.message


def test_measurement_coverage_flags_unread_deterministic_mpp_record():
    # Z0*Z1 on |00> is deterministic and read by no detector.
    result = check_measurement_coverage(stim.Circuit("MPP Z0*Z1"))
    assert not result.passed
    assert result.status == "verdict"
    (record,) = result.counter_example_data["records"]
    assert record["gate"] == "MPP"
    assert record["index"] == 0
    assert set(record["qubits"]) == {0, 1}


def test_measurement_coverage_rank_not_evaluated_for_pauli_target_observable():
    circuit = stim.Circuit("H 0\nM 0 1\nDETECTOR rec[-1]\nOBSERVABLE_INCLUDE(0) X0")
    result = check_measurement_coverage(circuit, maximality=True)
    assert result.status == "inconclusive"
    assert not result.passed
    assert result.counter_example_data["maximality"] == {
        "status": "not_evaluated",
        "reason": "the circuit has Pauli-target detectors or observables",
    }


def test_measurement_coverage_inconclusive_above_measurement_budget():
    result = check_measurement_coverage(stim.Circuit("M 0 1 2"), max_measurements=2)
    assert result.status == "inconclusive"
    assert not result.passed
    assert "3 measurements exceed max_measurements=2" in result.message
    assert result.counter_example_data == {
        "num_measurements": 3,
        "max_measurements": 2,
    }


# ---------------------------------------------------------------------------
# context
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "fragment"),
    [
        ({"round_axis": 1.5}, "round_axis must be an integer"),
        (
            {"expected_redundancy": "abc"},
            "expected_redundancy must be a non-negative integer",
        ),
        ({"max_load": "abc"}, "max_load must be a finite number in [0, 1]"),
        ({"max_load": [0.1]}, "max_load must be a finite number in [0, 1]"),
        (
            {"expected_detector_ids": 5},
            "expected_detector_ids must be a list of non-negative IDs",
        ),
        (
            {"expected_detector_ids": [None]},
            "expected_detector_ids entries must be non-negative integers",
        ),
        (
            {"expected_detector_ids": [1, 1]},
            "expected_detector_ids must not contain duplicates",
        ),
        ([1, 2], "context must be a mapping or ContextSchema (got list)"),
        ({5: 1}, "context keys must be strings (got 5)"),
        ({"dem_assembly": 5}, "dem_assembly must be 'monolithic' or 'concatenated'"),
        (
            {"dem_assembly": "concatenatd"},
            "dem_assembly must be 'monolithic' or 'concatenated'",
        ),
        ({"dem_assembly": True}, "dem_assembly must be 'monolithic' or"),
        ({"fault_provenance": "bogus"}, "fault_provenance must be one of elementary"),
    ],
)
def test_parse_context_rejects_invalid_value(raw, fragment):
    with pytest.raises(ValueError) as info:
        parse_context(raw)
    assert fragment in str(info.value)


def test_parse_context_reads_false_string_as_boolean_false():
    schema = parse_context({"complete_syndrome": " False "})
    assert schema.complete_syndrome is False
    assert schema.to_dict()["complete_syndrome"] is False


def test_context_to_dict_round_trips_declared_alignment():
    schema = parse_context({"declared_alignment": {"rounds": 3}})
    assert schema.to_dict()["declared_alignment"] == {"rounds": 3}


def test_parse_context_rejects_schema_object_with_unsupported_version():
    with pytest.raises(ValueError, match="Unsupported context schema_version '0'"):
        parse_context(ContextSchema(schema_version="0"))


# ---------------------------------------------------------------------------
# model: ErrorModel tree validation at traversal
# ---------------------------------------------------------------------------

_BASE = ErrorModel(detectors={0}, observables=set(), error_mechanisms=[])
_MECH = ErrorMechanism(0.1, frozenset({0}), frozenset())


@pytest.mark.parametrize(
    ("changes", "exc", "fragment"),
    [
        (
            {"expected_observables": "3"},
            TypeError,
            "expected_observables must be an integer or None",
        ),
        (
            {"expected_observables": -1},
            ValueError,
            "expected_observables must be non-negative",
        ),
        (
            {"expected_detector_ids": [1]},
            TypeError,
            "expected_detector_ids must be a frozenset or None",
        ),
        (
            {"fault_provenance": 5},
            TypeError,
            "fault_provenance must be a string or None",
        ),
        (
            {"fault_provenance": "bogus"},
            ValueError,
            "fault_provenance must be one of elementary",
        ),
        (
            {"transformation_note": 5},
            TypeError,
            "transformation_note must be a string or None",
        ),
        (
            {"circuit_generation_path": 5},
            TypeError,
            "circuit_generation_path must be a string or None",
        ),
        (
            {"circuit_converter": "  "},
            ValueError,
            "circuit_converter must be a non-empty string or None",
        ),
        (
            {"error_mechanisms": [dataclasses.replace(_MECH, repeated_targets=["D0"])]},
            TypeError,
            "error_mechanisms[0] repeated_targets must be a tuple",
        ),
        (
            {"error_mechanisms": [dataclasses.replace(_MECH, repeated_targets=(5,))]},
            TypeError,
            "error_mechanisms[0] repeated_targets[0] must be a string",
        ),
        (
            {
                "error_mechanisms": [
                    dataclasses.replace(_MECH, component_detector_target_counts=[1])
                ]
            },
            TypeError,
            "error_mechanisms[0] component_detector_target_counts must be a tuple",
        ),
        (
            {
                "error_mechanisms": [
                    dataclasses.replace(_MECH, component_detector_target_counts=(-1,))
                ]
            },
            ValueError,
            "component_detector_target_counts[0] must be non-negative",
        ),
        (
            {
                "error_mechanisms": [
                    dataclasses.replace(_MECH, component_detector_target_counts=(1, 1))
                ]
            },
            ValueError,
            "component_detector_target_counts must have 1 entries",
        ),
    ],
)
def test_error_model_traversal_rejects_invalid_metadata(changes, exc, fragment):
    model = dataclasses.replace(_BASE, **changes)
    with pytest.raises(exc) as info:
        model.flattened()
    assert fragment in str(info.value)


# ELSE_CORRELATED_ERROR chains and stopped operands.


def test_operand_symmetry_else_chain_compares_marginals_not_arguments():
    # Equal ELSE arguments, unequal marginals (0.2*0.5 = 0.1 vs 0.2*0.5*0.8 =
    # 0.08): Stim's DEM is asymmetric, so the pair is flagged. Y flips: an
    # X flip right before M is attributed to the measurement and exempt.
    text = (
        "R 0 1 5\nCX 0 1\nE(0.5) Z5\nELSE_CORRELATED_ERROR(0.2) Y0\n"
        "ELSE_CORRELATED_ERROR(0.2) Y1\nM 0 1\nDETECTOR rec[-2]\nDETECTOR rec[-1]"
    )
    result = check_two_qubit_noise_operand_symmetry(stim.Circuit(text))
    assert not result.passed
    pair = result.counter_example_data["pairs"][0]
    assert pair["noise_on_first"] == [["E:Y:", [pytest.approx(0.1)]]]
    assert pair["noise_on_second"] == [["E:Y:", [pytest.approx(0.08)]]]


def test_operand_symmetry_else_link_with_equal_marginal_matches_its_head():
    # E(0.1) X0 then ELSE(1/9) X1: both flips have marginal 0.1.
    text = (
        "R 0 1\nCX 0 1\nE(0.1) X0\nELSE_CORRELATED_ERROR(0.11111111111111112) X1\n"
        "M 0 1\nDETECTOR rec[-2]\nDETECTOR rec[-1]"
    )
    result = check_two_qubit_noise_operand_symmetry(stim.Circuit(text))
    assert result.passed and result.status == "verdict"


def test_operand_symmetry_correlated_error_on_a_stopped_pair_is_ignored():
    # As DEPOLARIZE2 and PAULI_CHANNEL_2 (above): H 0 ends qubit 0's window.
    for noise in ("E(0.1) X0 X1", "DEPOLARIZE2(0.1) 0 1"):
        result = check_two_qubit_noise_operand_symmetry(
            stim.Circuit("CX 0 1\nH 0\n" + noise)
        )
        # Nothing reaches the pair's window, so skipped.
        assert result.status == "skipped", noise
        assert result.counter_example_data["noisy_pairs"] == 0, noise


# Equivalent flips written two ways, and noise erased by a
# reset.


@pytest.mark.parametrize(
    "noise",
    [
        "PAULI_CHANNEL_2(0.1,0,0,0,0,0,0,0,0,0,0,0,0,0,0) 0 1\nX_ERROR(0.1) 0",
        "PAULI_CHANNEL_1(0.1,0,0) 0\nX_ERROR(0.1) 1",
        "E(0.1) X0\nX_ERROR(0.1) 1",
    ],
)
def test_operand_symmetry_compares_equivalent_flips_as_one_channel(noise):
    # PAULI_CHANNEL_2 order starts IX: the term flips qubit 1 alone.
    result = check_two_qubit_noise_operand_symmetry(
        stim.Circuit("CX 0 1\n" + noise + "\nH 0 1")
    )
    assert result.passed, result.message


def test_operand_symmetry_still_flags_different_flip_probabilities():
    result = check_two_qubit_noise_operand_symmetry(
        stim.Circuit("CX 0 1\nPAULI_CHANNEL_1(0.1,0,0) 0\nX_ERROR(0.2) 1\nH 0 1")
    )
    assert not result.passed
    pair = result.counter_example_data["pairs"][0]
    assert pair["noise_on_first"] == [["PAULI_CHANNEL_1", [0.1, 0.0, 0.0]]]


@pytest.mark.parametrize("reset", ["R", "RX", "RY"])
@pytest.mark.parametrize(
    "noise", ["X_ERROR(0.1) 0", "Z_ERROR(0.1) 0", "DEPOLARIZE1(0.1) 0"]
)
def test_operand_symmetry_noise_right_before_a_reset_is_ignored(reset, noise):
    result = check_two_qubit_noise_operand_symmetry(
        stim.Circuit(f"CX 0 1\n{noise}\n{reset} 0 1")
    )
    assert result.passed, result.message


def test_operand_symmetry_heralded_noise_before_a_reset_still_counts():
    result = check_two_qubit_noise_operand_symmetry(
        stim.Circuit("CX 0 1\nHERALDED_ERASE(0.1) 0\nR 0 1")
    )
    assert not result.passed
