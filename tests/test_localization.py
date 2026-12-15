"""Tests for ``emlint.circuits.localization``.

Covers the exit criteria that do not need a CLI/JSON carrier: pinned field
access, canonical-text pairing (never ``==``), the per-option-combination
pairing table, mismatch → ``skipped``, the round-skew guard, the four states,
and ``REPEAT`` template expansion.
"""

from __future__ import annotations

import dataclasses

import pytest
import stim

import emlint
from emlint.circuits import localization as loc_mod
from emlint.circuits.localization import (
    canonical_dem_text,
    localize,
    localize_report,
    verify_pairing,
)

_P = 0.001
_NOISE = dict(
    after_clifford_depolarization=_P,
    before_round_data_depolarization=_P,
    before_measure_flip_probability=_P,
    after_reset_flip_probability=_P,
)

OPTION_COMBINATIONS = [
    pytest.param({}, id="plain"),
    pytest.param({"decompose_errors": True}, id="decompose_errors"),
    pytest.param(
        {"approximate_disjoint_errors": True}, id="approximate_disjoint_errors"
    ),
    pytest.param(
        {"decompose_errors": True, "approximate_disjoint_errors": True},
        id="decompose+approximate",
    ),
]


def _surface(rounds: int, **noise: float) -> stim.Circuit:
    return stim.Circuit.generated(
        "surface_code:rotated_memory_z",
        distance=3,
        rounds=rounds,
        **(noise or _NOISE),
    )


def _mechanisms(dem: stim.DetectorErrorModel) -> list[stim.DemInstruction]:
    return [i for i in dem.flattened() if i.type == "error"]


def _raw_locations(circuit: stim.Circuit, dem: stim.DetectorErrorModel) -> dict:
    """The unguarded stim answer, keyed by mechanism symptom set."""
    out = {}
    for e in circuit.explain_detector_error_model_errors(
        dem_filter=dem, reduce_to_one_representative_error=True
    ):
        out[loc_mod._symptom(e.dem_error_terms)] = [
            (
                loc.tick_offset,
                loc.stack_frames[-1].instruction_offset,
                tuple(str(t) for t in loc.flipped_pauli_product),
                str(loc.flipped_measurement),
            )
            for loc in e.circuit_error_locations
        ]
    return out


# ---------------------------------------------------------------------------
# Pinned stim API shape
# ---------------------------------------------------------------------------


def test_circuit_error_location_field_access_is_pinned() -> None:
    circuit = _surface(3)
    explained = circuit.explain_detector_error_model_errors(
        dem_filter=circuit.detector_error_model(),
        reduce_to_one_representative_error=True,
    )
    location = explained[0].circuit_error_locations[0]
    # There is no ``instruction_index``; the offset lives on stack frames.
    assert not hasattr(location, "instruction_index")
    frame = location.stack_frames[-1]
    assert isinstance(frame.instruction_offset, int)
    assert isinstance(frame.iteration_index, int)
    assert isinstance(location.tick_offset, int)
    # A list of GateTargetWithCoords, not a string.
    assert not isinstance(location.flipped_pauli_product, str)
    assert all(
        isinstance(t, stim.GateTargetWithCoords) for t in location.flipped_pauli_product
    )


# ---------------------------------------------------------------------------
# Canonical-text pairing
# ---------------------------------------------------------------------------


def test_pairing_never_uses_stim_equality(monkeypatch: pytest.MonkeyPatch) -> None:
    def _forbidden(self, other):  # noqa: ANN001
        raise AssertionError("stim.DetectorErrorModel == must not be used")

    monkeypatch.setattr(stim.DetectorErrorModel, "__eq__", _forbidden)
    monkeypatch.setattr(stim.DetectorErrorModel, "__ne__", _forbidden)
    circuit = _surface(3)
    dem = circuit.detector_error_model()
    assert verify_pairing(circuit, dem).status == "verified"
    report = localize(circuit, dem, _mechanisms(dem)[:3])
    assert [e.status for e in report.entries] == ["localized"] * 3


def test_canonical_text_accepts_text_and_objects() -> None:
    dem = _surface(3).detector_error_model()
    assert canonical_dem_text(str(dem)) == canonical_dem_text(dem)


@pytest.mark.parametrize("options", OPTION_COMBINATIONS)
def test_option_combination_self_pairing_verifies(options: dict, tmp_path) -> None:
    circuit = _surface(3)
    dem = circuit.detector_error_model(**options)
    assert verify_pairing(circuit, dem, **options).status == "verified"
    # A DEM written to disk and read back (the committed-.dem workflow).
    path = tmp_path / "model.dem"
    dem.to_file(path)
    reloaded = stim.DetectorErrorModel.from_file(path)
    assert verify_pairing(circuit, reloaded, **options).status == "verified"
    assert verify_pairing(circuit, path.read_text(), **options).status == "verified"


@pytest.mark.parametrize("supplied", OPTION_COMBINATIONS)
@pytest.mark.parametrize("declared", OPTION_COMBINATIONS)
def test_option_combination_table(supplied: dict, declared: dict) -> None:
    """Verified iff the two DEM texts are identical; never by option name."""
    circuit = _surface(3)
    dem = circuit.detector_error_model(**supplied)
    same_text = str(circuit.detector_error_model(**declared)) == str(dem)
    status = verify_pairing(circuit, dem, **declared).status
    assert status == ("verified" if same_text else "mismatch")
    # Decomposition always changes the DEM of this circuit (219 -> 286
    # instructions when measured), so mixing it is always a mismatch.
    if supplied.get("decompose_errors", False) != declared.get(
        "decompose_errors", False
    ):
        assert status == "mismatch"


def test_unknown_option_is_unverified_not_guessed() -> None:
    circuit = _surface(3)
    pairing = verify_pairing(circuit, circuit.detector_error_model(), bogus=True)
    assert pairing.status == "unverified"


# ---------------------------------------------------------------------------
# Mismatched pairings → skipped, stim never consulted
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("other", "options"),
    [
        pytest.param(
            _surface(3, after_clifford_depolarization=0.002), {}, id="altered-noise"
        ),
        pytest.param(_surface(5), {}, id="round-skew"),
        pytest.param(_surface(3), {"decompose_errors": True}, id="decompose-differs"),
        pytest.param(
            stim.Circuit.generated(
                "repetition_code:memory", distance=3, rounds=3, **_NOISE
            ),
            {},
            id="unrelated-family",
        ),
    ],
)
def test_mismatched_pairing_is_skipped_everywhere(
    other: stim.Circuit, options: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    dem = _surface(3).detector_error_model()

    def _no_explain(*args, **kwargs):  # noqa: ANN002, ANN003
        raise AssertionError("stim must not be consulted on a mismatched pairing")

    monkeypatch.setattr(
        stim.Circuit, "explain_detector_error_model_errors", _no_explain
    )
    report = localize(other, dem, _mechanisms(dem), dem_options=options)
    assert report.pairing.status == "mismatch"
    assert {e.status for e in report.entries} == {"skipped"}
    assert all(not e.locations for e in report.entries)
    assert report.counts()["skipped"] == report.counts()["denominator"] == 219


# ---------------------------------------------------------------------------
# Round-skew guard (would otherwise pass silently)
# ---------------------------------------------------------------------------


def test_round_skew_guard_never_emits_a_wrong_location() -> None:
    right, skewed = _surface(3), _surface(5)
    dem = right.detector_error_model()
    truth = _raw_locations(right, dem)
    raw = _raw_locations(skewed, dem)

    differing = [k for k in truth if truth[k] != raw.get(k)]
    empty = [k for k in differing if not raw.get(k)]
    wrong = [k for k in differing if raw.get(k)]
    # The hazard is real: unguarded, stim returns confident wrong locations.
    assert wrong, "skew produced no wrong locations; this test would be vacuous"
    if stim.__version__ == "1.16.0":
        # The recorded split, reproduced on the pinned stim version. Keyed by
        # symptom set: keying by ``str(dem_error_terms)`` includes detector
        # coordinates, which differ between the two circuits and miscount
        # wrong answers as empty ones.
        assert (len(truth), len(differing), len(empty), len(wrong)) == (
            219,
            31,
            20,
            11,
        )

    mechanisms = _mechanisms(dem)
    # Supplied DEM: the identity check catches the skew outright.
    guarded = localize(skewed, dem, mechanisms)
    assert guarded.pairing.status == "mismatch"
    assert all(e.status == "skipped" and not e.locations for e in guarded.entries)

    # No DEM to compare against (e.g. a sibling .stim guessed from a filename):
    # whatever stim returns is blocked, and no location is emitted.
    unverified = localize(skewed, None, mechanisms)
    assert unverified.pairing.status == "unverified"
    statuses = {e.status for e in unverified.entries}
    assert statuses <= {"blocked", "skipped"}
    assert all(not e.locations for e in unverified.entries)
    raw_nonempty = sum(1 for v in raw.values() if v)
    assert unverified.counts()["blocked"] == raw_nonempty
    # Every one of the confidently-wrong answers is among the blocked ones.
    blocked = {
        loc_mod._fold(stim.DetectorErrorModel(e.instance)[0].targets_copy())
        for e in unverified.entries
        if e.status == "blocked"
    }
    assert set(wrong) <= blocked


def test_verified_pairing_localizes_every_mechanism() -> None:
    circuit = _surface(3)
    dem = circuit.detector_error_model()
    report = localize(circuit, dem, _mechanisms(dem))
    counts = report.counts()
    assert counts["localized"] == counts["denominator"] == 219
    for entry in report.entries:
        assert entry.locations
    # Each representative is one of the contributors stim reports, and the
    # most probable of them.
    every = {
        loc_mod._symptom(e.dem_error_terms): e.circuit_error_locations
        for e in circuit.explain_detector_error_model_errors(
            dem_filter=dem, reduce_to_one_representative_error=False
        )
    }
    for entry in report.entries:
        instruction = stim.DetectorErrorModel(entry.instance)[0]
        symptom = loc_mod._fold(loc_mod._error_targets(instruction))
        candidates = {str(loc): loc for loc in every[symptom]}
        chosen = candidates[entry.locations[0].text]
        best = max(loc_mod._fault_probability(loc) for loc in candidates.values())
        assert loc_mod._fault_probability(chosen) == best


# ---------------------------------------------------------------------------
# State distinctions
# ---------------------------------------------------------------------------


def test_mechanism_absent_from_dem_is_skipped_not_unexplained() -> None:
    circuit = _surface(3)
    dem = circuit.detector_error_model()
    report = localize(circuit, dem, ["error(0.1) D0 D100"])
    (entry,) = report.entries
    assert entry.status == "skipped"
    assert "not present" in entry.reason


def test_unexplained_is_distinct_and_not_a_location(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # No natural single-fault-free mechanism is known for generated circuits
    # (every mechanism localizes above), so the branch is driven directly.
    monkeypatch.setattr(loc_mod, "_explain", lambda *a, **k: {})
    circuit = _surface(3)
    dem = circuit.detector_error_model()
    report = localize(circuit, dem, _mechanisms(dem)[:2])
    assert report.pairing.status == "verified"
    assert [e.status for e in report.entries] == ["unexplained"] * 2
    assert all(not e.locations for e in report.entries)


def test_unparseable_mechanism_is_skipped() -> None:
    circuit = _surface(3)
    report = localize(circuit, circuit.detector_error_model(), ["not a mechanism"])
    assert report.entries[0].status == "skipped"


def test_entries_are_frozen() -> None:
    circuit = _surface(3)
    dem = circuit.detector_error_model()
    entry = localize(circuit, dem, _mechanisms(dem)[:1]).entries[0]
    with pytest.raises(dataclasses.FrozenInstanceError):
        entry.status = "skipped"  # type: ignore[misc]


# ---------------------------------------------------------------------------
# REPEAT templates
# ---------------------------------------------------------------------------


def test_repeat_template_expands_to_every_absolute_instance() -> None:
    circuit = stim.Circuit.generated(
        "repetition_code:memory",
        distance=3,
        rounds=20,
        after_clifford_depolarization=0.01,
    )
    dem = circuit.detector_error_model()
    assert any(isinstance(i, stim.DemRepeatBlock) for i in dem)
    body = next(i for i in dem if isinstance(i, stim.DemRepeatBlock))
    template = next(
        i
        for i in body.body_copy()
        if i.type == "error"
        and len(i.targets_copy()) == 2
        and all(t.is_relative_detector_id() for t in i.targets_copy())
    )
    p = template.args_copy()[0]
    dets = sorted(t.val for t in template.targets_copy())
    # The rendering emlint findings use (``_format_mech``).
    rendered = f"error({p}) " + " ".join(f"D{d}" for d in dets)
    report = localize(circuit, dem, [rendered])
    flat_matches = [
        i
        for i in _mechanisms(dem)
        if i.args_copy()[0] == p
        and len(i.targets_copy()) == 2
        and sorted(t.val for t in i.targets_copy())[1]
        - sorted(t.val for t in i.targets_copy())[0]
        == dets[1] - dets[0]
    ]
    assert len(report.entries) >= body.repeat_count
    assert all(e.status == "localized" for e in report.entries)
    # Instance text alone is not unique: stim's DEM holds a top-level
    # ``D2 D3`` and the loop's iteration-0 ``D2 D3`` as distinct instructions.
    keys = {(e.instance, e.iteration) for e in report.entries}
    assert len(keys) == len(report.entries)
    assert {e.instance for e in report.entries} <= {str(i) for i in flat_matches}
    in_loop = [e for e in report.entries if e.iteration]
    assert sorted(e.iteration for e in in_loop) == [
        (k,) for k in range(body.repeat_count)
    ]


# ---------------------------------------------------------------------------
# Report integration (``--circuit``-mode inputs)
# ---------------------------------------------------------------------------

_HOT_CIRCUIT = stim.Circuit("""
    R 0 1
    X_ERROR(0.4) 0
    X_ERROR(0.01) 1
    M 0 1
    DETECTOR rec[-2]
    DETECTOR rec[-1]
    OBSERVABLE_INCLUDE(0) rec[-1]
    """)


def test_localize_report_points_at_the_offending_instruction() -> None:
    dem = _HOT_CIRCUIT.detector_error_model()
    report = emlint.check(dem)
    flagged = [r for r in report.results if r.name == "high_probability_mechanisms"]
    assert flagged and not flagged[0].passed
    out = localize_report(_HOT_CIRCUIT, dem, report)
    assert out.pairing.status == "verified"
    hot = [e for e in out.entries if e.mechanism.startswith("error(0.4)")]
    assert [e.status for e in hot] == ["localized"]
    assert hot[0].locations[0].instruction_offsets == (1,)
    # Failing verdicts without a ``mechanisms`` list are disclosed, not dropped.
    for r in report.results:
        if (
            not r.passed
            and r.status == "verdict"
            and not (r.counter_example_data or {}).get("mechanisms")
        ):
            assert r.name in out.unconsumed_results


def test_dem_battery_does_not_reference_localization() -> None:
    """The DEM battery and dispatcher never run the diagnostic; only the CLI's
    explicit --localize path does."""
    import inspect

    import emlint.checks

    for module in (emlint, emlint.checks):
        assert "localization" not in inspect.getsource(module)


# ---------------------------------------------------------------------------
# Witness forms of the production checks (measured gaps)
# ---------------------------------------------------------------------------


def _noisy(task: str, distance: int = 5) -> stim.Circuit:
    return stim.Circuit.generated(
        task,
        distance=distance,
        rounds=distance,
        after_clifford_depolarization=0.001,
        before_round_data_depolarization=0.001,
        before_measure_flip_probability=0.35,
        after_reset_flip_probability=0.001,
    )


def test_detector_only_witnesses_are_localized() -> None:
    """mechanism_time_span witnesses carry an annotation and omit
    observables; they must localize, not fall through as unparseable."""
    circuit = _noisy("color_code:memory_xyz")
    dem = str(circuit.detector_error_model())
    report = emlint.check(
        dem,
        checks={"mechanism_time_span": emlint.ALL_CHECKS["mechanism_time_span"]},
        context={"round_axis": -1},
    )
    flagged = {r.name for r in report.results if not r.passed and r.status == "verdict"}
    assert "mechanism_time_span" in flagged
    out = localize_report(circuit, dem, report)
    assert out.counts()["skipped"] == 0
    assert out.counts()["localized"] == out.counts()["denominator"] > 0


def test_detector_only_witness_matches_any_observable_set() -> None:
    dem = stim.DetectorErrorModel("error(0.1) D0 D1 L0\nerror(0.1) D0 D1\n")
    key = loc_mod._parse_mechanism(
        "error(0.1) D0 D1 has bulk temporal span 3 (max allowed: 1)"
    )
    assert key[2] is None
    assert len(loc_mod._expand(dem, key)) == 2


def test_unrelated_annotation_is_still_unrecognised() -> None:
    with pytest.raises(ValueError, match="unrecognised"):
        loc_mod._parse_mechanism("error(0.1) D0 D1 looks suspicious")


def test_absolute_duplicates_witnesses_are_localized() -> None:
    """duplicates names flattened (absolute) instances inside REPEAT blocks."""
    circuit = _noisy("repetition_code:memory")
    dem = str(circuit.detector_error_model())
    report = emlint.check(dem, checks={"duplicates": emlint.ALL_CHECKS["duplicates"]})
    assert not report.results[0].passed
    out = localize_report(circuit, dem, report)
    assert out.counts()["skipped"] == 0
    assert out.counts()["localized"] == out.counts()["denominator"] > 0


def test_instances_named_twice_are_counted_once() -> None:
    circuit = _surface(3)
    dem = circuit.detector_error_model()
    mech = _mechanisms(dem)[0]
    out = localize(circuit, dem, [mech, str(mech)])
    keys = [(e.instance, e.iteration) for e in out.entries]
    assert len(keys) == len(set(keys))


# ---------------------------------------------------------------------------
# Opt-in structural pairing with a probability tolerance
# ---------------------------------------------------------------------------


def _perturbed(dem: stim.DetectorErrorModel, factor: float) -> str:
    """The DEM text with every error probability multiplied by ``factor``."""
    lines = []
    for line in str(dem).splitlines():
        stripped = line.lstrip()
        if stripped.startswith("error("):
            head, rest = stripped[len("error(") :].split(")", 1)
            indent = line[: len(line) - len(stripped)]
            line = f"{indent}error({float(head) * factor!r}){rest}"
        lines.append(line)
    return "\n".join(lines) + "\n"


def test_last_digit_differences_need_the_opt_in_tolerance() -> None:
    circuit = _surface(3)
    text = _perturbed(circuit.detector_error_model(), 1 + 1e-12)
    assert verify_pairing(circuit, text).status == "mismatch"
    pairing = verify_pairing(circuit, text, pairing_tolerance=1e-9)
    assert pairing.status == "verified"
    assert pairing.tolerance == 1e-9
    assert "structure identical" in pairing.reason


def test_tolerance_is_a_bound_not_a_pass() -> None:
    circuit = _surface(3)
    text = _perturbed(circuit.detector_error_model(), 1 + 1e-6)
    pairing = verify_pairing(circuit, text, pairing_tolerance=1e-9)
    assert pairing.status == "mismatch"
    assert "exceeds the tolerance" in pairing.reason


def test_tolerance_never_excuses_a_structural_difference() -> None:
    circuit = _surface(3)
    dem = circuit.detector_error_model()
    lines = str(dem).splitlines()
    first_error = next(i for i, line in enumerate(lines) if line.startswith("error("))
    dropped = "\n".join(lines[:first_error] + lines[first_error + 1 :]) + "\n"
    pairing = verify_pairing(circuit, dropped, pairing_tolerance=0.5)
    assert pairing.status == "mismatch"
    assert "structure differs" in pairing.reason


def test_tolerance_pairing_localizes_like_exact_pairing() -> None:
    circuit = _surface(3)
    dem = circuit.detector_error_model()
    mechanisms = _mechanisms(dem)[:5]
    exact = localize(circuit, dem, mechanisms)
    text = _perturbed(dem, 1 + 1e-12)
    tolerant = localize(
        circuit,
        text,
        _mechanisms(stim.DetectorErrorModel(text))[:5],
        pairing_tolerance=1e-9,
    )
    assert tolerant.pairing.status == "verified"
    assert [e.status for e in tolerant.entries] == [e.status for e in exact.entries]
    assert [e.locations for e in tolerant.entries] == [
        e.locations for e in exact.entries
    ]


@pytest.mark.parametrize("bad", [-1e-9, 1.0, 2.0])
def test_pairing_tolerance_must_be_in_unit_interval(bad: float) -> None:
    with pytest.raises(ValueError, match="pairing_tolerance"):
        verify_pairing(_surface(3), "", pairing_tolerance=bad)


@pytest.mark.parametrize("key", ["coin_flip_mechanisms", "deterministic_mechanisms"])
def test_localize_report_consumes_finding_specific_mechanism_keys(monkeypatch, key):
    """A coin_flip (or p = 1) finding reports under its own key; the
    localization must consume it instead of dropping it silently."""
    from emlint.report import PropertyResult, Report

    seen: list[list[str]] = []

    def fake_localize(circuit, dem, mechanisms, **kwargs):
        seen.append(list(mechanisms))
        return loc_mod.LocalizationReport(None, ())

    monkeypatch.setattr(loc_mod, "localize", fake_localize)
    result = PropertyResult(
        name="high_probability_mechanisms",
        passed=False,
        severity="warning",
        message="m",
        counter_example="c",
        counter_example_data={"mechanisms": ["error(0.4) D1"], key: ["error(0.5) D0"]},
    )
    report = Report(
        results=[result], num_detectors=2, num_observables=0, num_error_mechanisms=2
    )
    out = loc_mod.localize_report(stim.Circuit(), None, report)
    assert seen == [["error(0.4) D1", "error(0.5) D0"]]
    assert out.unconsumed_results == ()


# ---------------------------------------------------------------------------
# Representative choice
# ---------------------------------------------------------------------------


def _culprit_circuit(weak: str) -> stim.Circuit:
    return stim.Circuit(
        f"R 0 1\n{weak}\nX_ERROR(0.4) 0\nX_ERROR(0.001) 1\nM 0 1\n"
        "DETECTOR rec[-2]\nDETECTOR rec[-1]\nOBSERVABLE_INCLUDE(0) rec[-1]\n"
    )


@pytest.mark.parametrize("weak", ["X_ERROR(0.001) 0", "DEPOLARIZE1(0.001) 0"])
def test_representative_is_the_most_probable_contributor(weak):
    circuit = _culprit_circuit(weak)
    dem = circuit.detector_error_model()
    mech = next(i for i in dem.flattened() if "D0" in str(i))
    entry = localize(circuit, dem, [mech]).entries[0]
    assert entry.status == "localized"
    assert len(entry.locations) == 1
    assert entry.locations[0].instruction_offsets == (2,)
    assert "X_ERROR(0.4) 0" in entry.locations[0].text
    # The all-faults mode still lists both contributors.
    every = localize(circuit, dem, [mech], representative_only=False).entries[0]
    assert {loc.instruction_offsets for loc in every.locations} == {(1,), (2,)}


def test_representative_tie_keeps_the_first_fault_in_the_circuit():
    circuit = _culprit_circuit("X_ERROR(0.4) 0")
    dem = circuit.detector_error_model()
    mech = next(i for i in dem.flattened() if "D0" in str(i))
    entry = localize(circuit, dem, [mech]).entries[0]
    assert [loc.instruction_offsets for loc in entry.locations] == [(1,)]


def test_fault_probability_of_pauli_channel_components():
    circuit = stim.Circuit(
        "R 0 1\nPAULI_CHANNEL_2(0.001,0,0,0.01,0,0,0,0,0,0,0,0,0,0.3,0.02) 1 0\n"
        "PAULI_CHANNEL_1(0.01,0.02,0.03) 0\nM 0 1\nDETECTOR rec[-1]\n"
        "DETECTOR rec[-2]\n"
    )
    seen = {}
    for e in circuit.explain_detector_error_model_errors(
        reduce_to_one_representative_error=False
    ):
        for loc in e.circuit_error_locations:
            key = (
                loc.instruction_targets.gate,
                tuple(sorted(str(t) for t in loc.flipped_pauli_product)),
            )
            seen[key] = loc_mod._fault_probability(loc)
    # PAULI_CHANNEL_2 on (1, 0): IX hits qubit 0, XI qubit 1, ZY is Z1*Y0.
    assert seen[("PAULI_CHANNEL_2", ("X0",))] == pytest.approx(0.001)
    assert seen[("PAULI_CHANNEL_2", ("X1",))] == pytest.approx(0.01)
    assert seen[("PAULI_CHANNEL_2", ("Y0", "Z1"))] == pytest.approx(0.3)
    assert seen[("PAULI_CHANNEL_1", ("X0",))] == pytest.approx(0.01)
    assert seen[("PAULI_CHANNEL_1", ("Y0",))] == pytest.approx(0.02)


def test_unknown_fault_probability_keeps_stims_representative():
    # A heralded fault has no single-fault probability here, so stim's own
    # representative (the heralded erasure) is kept, not X_ERROR(0.4).
    circuit = stim.Circuit(
        "R 0\nHERALDED_ERASE(0.1) 0\nX_ERROR(0.4) 0\nM 0\nDETECTOR rec[-1]\n"
    )
    options = {"approximate_disjoint_errors": True}
    dem = circuit.detector_error_model(**options)
    mech = next(i for i in dem.flattened() if str(i).endswith(" D0"))
    entry = localize(circuit, dem, [mech], dem_options=options).entries[0]
    assert entry.status == "localized"
    assert len(entry.locations) == 1
    assert "HERALDED_ERASE" in entry.locations[0].text
