"""Tests for ``emlint.equiv`` (``emlint/equiv/ladder.py``) and ``emlint equiv``.

Covers each ladder level (``identical`` compares ``REPEAT`` structure), the
declared-map and refusal rules, the producer-rounding band, the rate-1/2
rule, the bound, the normal-form class metrics and the command-line exit codes
(met 0; not met, inconclusive or search-only 1; invalid input 3).
"""

from __future__ import annotations

import json
import math
from fractions import Fraction
import subprocess
import sys

import pytest
import stim
from hypothesis import given
import hypothesis.strategies as st

import emlint
from emlint.equiv.ladder import LEVELS


def _statuses(result) -> list[str]:
    return [r.status for r in result.levels]


CIRCUIT = stim.Circuit.generated(
    "surface_code:rotated_memory_z",
    distance=3,
    rounds=3,
    after_clifford_depolarization=1e-3,
    before_measure_flip_probability=1e-3,
)
DECOMPOSED = CIRCUIT.detector_error_model(decompose_errors=True)


# ---------------------------------------------------------------------------
# Passing cases
# ---------------------------------------------------------------------------


def test_same_dem_meets_every_level():
    result = emlint.equiv(DECOMPOSED, DECOMPOSED)
    assert _statuses(result) == ["holds"] * 5
    assert result.outcome == "met" and result.exit_code == 0
    assert all(result.side_invariants.values())
    assert result.bound == {"sum_abs_delta": 0.0, "tv_bound": 0.0}
    assert (
        result.class_metrics["unshared"] == 0
        and result.class_metrics["max_relative_deviation"] == 0.0
    )


def test_stim_decomposed_with_loops_vs_undecomposed_flattened_is_equivalent():
    flat = CIRCUIT.detector_error_model(decompose_errors=False).flattened()
    result = emlint.equiv(DECOMPOSED, flat)
    # The decompositions differ, so same-decomposition fails.
    assert _statuses(result) == ["fails", "fails", "fails", "holds", "holds"]
    assert result.exit_code == 0
    assert not result.side_invariants["decomposition_agrees"]


def test_loop_folded_vs_flattened_fails_identical_only():
    # identical compares REPEAT structure.
    looped = stim.Circuit.generated(
        "surface_code:rotated_memory_z",
        distance=3,
        rounds=10,
        after_clifford_depolarization=1e-3,
    ).detector_error_model(decompose_errors=True)
    assert "repeat" in str(looped)
    result = emlint.equiv(looped, looped.flattened())
    assert _statuses(result) == ["fails", "holds", "holds", "holds", "holds"]
    assert result.level("identical").reason == "REPEAT structure differs"


@pytest.mark.parametrize(
    "a, b",
    [
        ("error(0.1) D0\nerror(0.1) D0\n", "repeat 2 {\n    error(0.1) D0\n}\n"),
        (
            "repeat 4 {\n    error(0.1) D0\n}\n",
            "repeat 2 {\n    repeat 2 {\n        error(0.1) D0\n    }\n}\n",
        ),
    ],
)
def test_same_unrolling_in_different_loops_is_not_identical(a, b):
    result = emlint.equiv(a, b)
    assert _statuses(result) == ["fails", "holds", "holds", "holds", "holds"]
    first, second = result.level("identical").diff
    assert first.startswith("first: ") and second.startswith("second: ")


def test_same_loops_are_identical():
    a = "repeat 3 {\n    error(0.1) D0 D1\n    shift_detectors 1\n}\ndetector D3\n"
    assert emlint.equiv(a, a, require="identical").exit_code == 0


def test_reordered_dem_fails_identical_only():
    reordered = stim.DetectorErrorModel()
    for inst in reversed(list(DECOMPOSED.flattened())):
        reordered.append(inst)
    result = emlint.equiv(DECOMPOSED, reordered)
    assert _statuses(result) == ["fails", "holds", "holds", "holds", "holds"]
    assert emlint.equiv(DECOMPOSED, reordered, require="identical").exit_code == 1


def test_split_line_is_equivalent_but_not_same_mechanisms():
    q = 0.05
    folded = q + q - 2 * q * q
    result = emlint.equiv(
        f"error({folded!r}) D0 L0\n", f"error({q}) D0 L0\nerror({q}) D0 L0\n"
    )
    assert _statuses(result) == ["fails", "fails", "holds", "holds", "holds"]


def test_rounded_rates_are_close_only():
    result = emlint.equiv("error(0.1) D0\n", "error(0.100000001) D0\n")
    assert _statuses(result) == ["fails", "fails", "fails", "fails", "holds"]
    assert result.exit_code == 1
    assert (
        emlint.equiv(
            "error(0.1) D0\n", "error(0.100000001) D0\n", require="close"
        ).exit_code
        == 0
    )


def test_lines_that_flip_nothing_or_never_fire_do_not_change_equivalence():
    result = emlint.equiv(
        "error(0.1) D0\n", "error(0.1) D0\nerror(0.2) D0 D0\nerror(0) D0\n"
    )
    assert result.level("equivalent").status == "holds"
    assert result.level("same-mechanisms").status == "fails"


def test_equal_normal_forms_above_one_half_still_prove_equivalence():
    result = emlint.equiv("error(0.6) D0\n", "error(0.6) D0\n")
    assert result.outcome == "met"
    assert result.notes  # the domain note is still reported


# ---------------------------------------------------------------------------
# Failing cases
# ---------------------------------------------------------------------------


def test_shift_only_pair_fails_equivalent():
    a = "repeat 2 {\n    error(0.1) D0\n    shift_detectors 1\n}\n"
    b = "repeat 2 {\n    error(0.1) D0\n    shift_detectors 2\n}\n"
    result = emlint.equiv(a, b)
    assert result.level("equivalent").status == "fails"
    assert "declared detectors differ" in result.level("equivalent").reason


def test_different_declared_observables_fail_every_level():
    result = emlint.equiv("error(0.1) D0\n", "error(0.1) D0\nlogical_observable L0\n")
    assert _statuses(result) == ["fails"] * 5
    assert not result.side_invariants["observables_equal"]


def test_diff_names_the_class_that_differs():
    result = emlint.equiv(
        "error(0.1) D0\nerror(0.2) D1\n", "error(0.1) D0\nerror(0.3) D1\n"
    )
    (row,) = result.level("equivalent").diff
    assert row.startswith("D1: 0.2 vs 0.3")


def test_rate_above_one_half_turns_a_difference_into_inconclusive():
    # Same distribution (L1 alone flips a quarter of the time on both), unequal
    # normal forms: outside the domain, never a "fails".
    a = "error(0.5) D0 L0\nerror(0.5) L1\n"
    b = "error(0.5) D0 L0\nerror(0.5) D0 L0 L1\n"
    result = emlint.equiv(a, b)
    assert result.level("equivalent").status == "inconclusive"
    assert result.outcome == "inconclusive" and result.exit_code == 1


def _ulps(p: float, n: int) -> float:
    for _ in range(n):
        p = math.nextafter(p, 1.0)
    return p


def test_inside_the_rounding_band_passes_and_says_so():
    # |dp| <= 64 * 2^-53 * max p is a disclosed pass, never inconclusive.
    p = 0.1
    result = emlint.equiv(f"error({p!r}) D0\n", f"error({_ulps(p, 8)!r}) D0\n")
    assert result.level("equivalent").status == "holds"
    assert result.outcome == "met" and result.band_used
    assert "rounding band" in result.level("equivalent").reason
    assert any("rounding band" in n for n in result.notes)
    assert result.bound["sum_abs_delta"] > 0
    assert json.loads(result.to_json())["band"]["used"] is True
    # identical and same-mechanisms compare rates exactly.
    assert result.level("identical").status == "fails"
    assert result.level("same-mechanisms").status == "fails"


def test_beyond_the_rounding_band_fails():
    p = 0.1
    result = emlint.equiv(f"error({p!r}) D0\n", f"error({_ulps(p, 200)!r}) D0\n")
    assert result.level("equivalent").status == "fails"
    assert result.level("close").status == "holds"
    assert not result.band_used


def test_the_band_never_applies_to_support():
    # A class present on one side only fails level 3, however small its rate.
    a = "error(0.1) D0\nerror(0.2) D1\n"
    result = emlint.equiv(a, a + "error(1e-300) D0 D1\n")
    assert result.level("equivalent").status == "fails"
    assert "one side only" in result.level("equivalent").diff[0]


def test_exact_identity_does_not_use_the_band():
    result = emlint.equiv(DECOMPOSED, DECOMPOSED)
    assert not result.band_used and "exactly" in result.level("equivalent").reason


def test_rate_one_pairs_cancel_exactly():
    a = "error(0.1) D0 L0\n"
    result = emlint.equiv(a, a + "error(1) L0\nerror(1) L0\n")
    assert result.level("equivalent").status == "holds" and not result.band_used


@pytest.mark.parametrize("bad", ["error(-0.1) D0\n", "error(1.5) D0\n"])
def test_rates_outside_zero_one_are_invalid(bad):
    with pytest.raises(ValueError):
        emlint.equiv(
            emlint.frontends.from_stim_dem(stim.DetectorErrorModel()), _model(bad)
        )


def _model(text: str):
    # Stim rejects these rates in text; build the model directly.
    from emlint.model import ErrorMechanism, ErrorModel

    p = float(text.split("(")[1].split(")")[0])
    return ErrorModel(
        detectors={0},
        observables=set(),
        error_mechanisms=[ErrorMechanism(p, frozenset({0}), frozenset())],
    )


def test_unknown_level_and_bad_thresholds_are_invalid():
    with pytest.raises(ValueError):
        emlint.equiv("error(0.1) D0\n", "error(0.1) D0\n", require="same")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        emlint.equiv("error(0.1) D0\n", "error(0.1) D0\n", tolerance=float("nan"))


# ---------------------------------------------------------------------------
# Relabelling: declared maps only; the shared refusal fixture
# ---------------------------------------------------------------------------

REFUSAL_A = "error(0.1) D0 L0\nerror(0.2) D0 D1\nerror(0.3) D1\n"
# The same model with D0 and D1 swapped: an undeclared relabelling.
REFUSAL_B = "error(0.1) D1 L0\nerror(0.2) D0 D1\nerror(0.3) D0\n"


def test_undeclared_relabelling_never_passes():
    result = emlint.equiv(REFUSAL_A, REFUSAL_B)
    assert result.level("equivalent").status == "fails"
    for level in LEVELS:
        assert emlint.equiv(REFUSAL_A, REFUSAL_B, require=level).exit_code == 1


def test_search_reports_the_map_but_never_passes():
    result = emlint.equiv(REFUSAL_A, REFUSAL_B, search_relabelling=True)
    assert result.outcome == "search_only" and result.exit_code == 1
    search = result.relabelling["search"]
    assert search["status"] == "found"
    assert search["detector_map"] == {"0": 1, "1": 0}
    # Even when the identity already holds, a search run never passes.
    same = emlint.equiv(REFUSAL_A, REFUSAL_A, search_relabelling=True)
    assert same.level("equivalent").status == "holds" and same.exit_code == 1


def test_declared_map_makes_the_pair_equivalent():
    result = emlint.equiv(REFUSAL_A, REFUSAL_B, detector_map={0: 1, 1: 0})
    assert result.outcome == "met"
    assert result.relabelling["declared_detector_map"] == {"0": 1, "1": 0}


@pytest.mark.parametrize(
    "detector_map",
    [{0: 1}, {0: 2, 1: 2}, {-1: 0}, {True: 0}],
)
def test_malformed_or_colliding_maps_are_invalid(detector_map):
    # {0: 1} sends D0 onto the unmapped D1: two labels on one.
    with pytest.raises(ValueError):
        emlint.equiv(REFUSAL_A, REFUSAL_B, detector_map=detector_map)


# ---------------------------------------------------------------------------
# Bound and normal-form class metrics
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "a, b",
    [
        ("error(0.1) D0\n", "error(0.1) D0\ndetector D1\n"),
        ("error(0.1) D0 L0\n", "error(0.1) D0 L0\nlogical_observable L1\n"),
    ],
)
def test_bound_is_trivial_when_declarations_differ(a, b):
    # Different declared detectors or observables give records of different
    # shapes, so no rate difference bounds their distance: the bound is 1.
    result = emlint.equiv(a, b)
    assert result.level("equivalent").status == "fails"
    assert result.bound["tv_bound"] == 1.0
    assert any("declared" in note for note in result.notes)


def test_bound_does_not_underflow_for_tiny_differences():
    result = emlint.equiv("error(0.001) D0\n", f"error({0.001 + 1e-18!r}) D0\n")
    assert 0.0 < result.bound["tv_bound"] <= result.bound["sum_abs_delta"]


def test_counts_unshared_classes_above_the_floor():
    result = emlint.equiv(
        "error(0.1) D0\nerror(1e-16) D1\n", "error(0.2) D0\ndetector D1\n"
    )
    assert result.class_metrics["unshared"] == 0  # D1's class is below 1e-15
    assert result.class_metrics["max_relative_deviation"] == pytest.approx(0.5)


@given(
    st.lists(st.floats(0.0, 0.45), min_size=1, max_size=5),
    st.lists(st.floats(0.0, 0.45), min_size=1, max_size=5),
)
def test_bound_dominates_the_exact_single_class_distance(ra, rb):
    # One class D0: the record distribution is Bernoulli(fold), so the total
    # variation distance is |fold_a - fold_b|.
    def fold(rates):
        f = 0.0
        for p in rates:
            f = f + p - 2 * f * p
        return f

    a = "".join(f"error({p!r}) D0\n" for p in ra)
    b = "".join(f"error({p!r}) D0\n" for p in rb)
    result = emlint.equiv(a, b)
    assert result.bound["tv_bound"] >= abs(fold(ra) - fold(rb)) - 1e-15


@given(
    st.lists(st.floats(0.0, 0.45), min_size=1, max_size=4),
    st.lists(st.floats(0.0, 0.45), min_size=1, max_size=4),
)
def test_reported_bound_never_understates_the_exact_bound(ra, rb):
    # The displayed bound must upper-bound the
    # exact 1 - prod(1 - d_i) and sum(d_i) over exact rates, not a rounded
    # float computation of them.
    def fold(rates):
        f = Fraction(0)
        for p in rates:
            q = Fraction(p)
            f = f + q - 2 * f * q
        return f

    a = "".join(f"error({p!r}) D0\n" for p in ra) + "error(0.01) D1\n"
    b = "".join(f"error({p!r}) D0\n" for p in rb) + "error(0.02) D1\n"
    d0 = abs(fold(ra) - fold(rb))
    d1 = abs(Fraction(0.01) - Fraction(0.02))
    result = emlint.equiv(a, b)
    assert Fraction(result.bound["sum_abs_delta"]) >= d0 + d1
    assert Fraction(result.bound["tv_bound"]) >= 1 - (1 - d0) * (1 - d1)
    assert result.bound["tv_bound"] <= result.bound["sum_abs_delta"]


def test_json_report_carries_the_ladder_bound_and_class_metrics():
    data = json.loads(emlint.equiv(REFUSAL_A, REFUSAL_B).to_json())
    assert [lv["level"] for lv in data["levels"]] == list(LEVELS)
    assert {"unshared", "max_relative_deviation", "floor"} <= set(data["class_metrics"])
    assert {"tv_bound", "sum_abs_delta"} <= set(data["bound"])
    assert data["exit_code"] == 1 and data["relation"] == "equiv"


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def _cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "emlint.cli", "equiv", *args],
        capture_output=True,
        text=True,
        check=False,
    )


def test_cli_exit_codes(tmp_path):
    a, b, m = tmp_path / "a.dem", tmp_path / "b.dem", tmp_path / "map.json"
    a.write_text(REFUSAL_A)
    b.write_text(REFUSAL_B)
    m.write_text(json.dumps({"detectors": {"0": 1, "1": 0}}))
    assert _cli(str(a), str(a)).returncode == 0
    assert _cli(str(a), str(b)).returncode == 1
    assert _cli(str(a), str(b), "--map", str(m)).returncode == 0
    searched = _cli(str(a), str(b), "--search-relabelling", "--format", "json")
    assert searched.returncode == 1
    assert json.loads(searched.stdout)["outcome"] == "search_only"
    m.write_text(json.dumps({"detectors": {"0": "x"}}))
    bad = _cli(str(a), str(b), "--map", str(m))
    assert bad.returncode == 3 and "map file" in bad.stderr


@pytest.mark.parametrize(
    ("a_rate", "b_rate"),
    [
        ("0.5", "0.500000000000001"),
        ("0.5", "0.499999999999997"),
        ("0.6", "0.600000000000001"),
        ("1.0", "0.999999999999993"),
    ],
)
def test_rounding_band_is_never_applied_at_or_above_one_half(a_rate, b_rate):
    result = emlint.equiv(f"error({a_rate}) D0\n", f"error({b_rate}) D0\n")
    assert result.level("equivalent").status == "inconclusive"
    assert result.band_used is False
    assert result.outcome == "inconclusive"
    assert result.exit_code == 1


def test_cancelling_high_rate_does_not_mask_real_failure():
    a = "error(0.5) D0 D0\nerror(0.1) D0\n"
    b = "error(0.2) D0\n"
    result = emlint.equiv(a, b)
    assert result.level("equivalent").status == "fails"
    assert result.outcome == "not_met"
    assert result.exit_code == 1


def test_unknown_instructions_in_error_model_yield_inconclusive():
    from emlint.frontends import from_stim_dem
    import dataclasses

    clean = from_stim_dem(stim.DetectorErrorModel("error(0.01) D0"))
    partial = dataclasses.replace(clean, unknown_instructions=["weird_op 0"])
    result = emlint.equiv(clean, partial)
    assert result.outcome == "inconclusive"
    assert result.exit_code == 1
    assert all(lv.status == "inconclusive" for lv in result.levels)
    assert any("unparsed" in n for n in result.notes)
    # An unparsed instruction can change the distribution arbitrarily.
    assert result.bound["tv_bound"] == 1.0
    assert "total variation <= 1 " in result.format_text()


def test_rebuilt_decoder_caveat_emitted_in_text_and_json_when_hints_differ():
    result = emlint.equiv("error(0.01) D0 D1 L0\n", "error(0.01) D0 ^ D1 L0\n")
    assert result.outcome == "met"
    assert result.side_invariants["decomposition_agrees"] is False
    assert any("rebuilt" in n and "same-mechanisms" in n for n in result.notes)
    assert "rebuilt" in result.format_text()
    data = json.loads(result.to_json())
    assert any("rebuilt" in n for n in data["notes"])


def test_search_relabelling_prints_found_map_in_text_mode():
    result = emlint.equiv(REFUSAL_A, REFUSAL_B, search_relabelling=True)
    text = result.format_text()
    assert "found map (pass to --map):" in text
    assert '{"detectors": {"0": 1, "1": 0}}' in text


def test_search_relabelling_handles_high_rate_without_crashing():
    result = emlint.equiv("error(0.5) D0\n", "error(0.5) D1\n", search_relabelling=True)
    assert result.outcome == "search_only"
    assert result.exit_code == 1
    assert result.relabelling["search"]["status"] == "unavailable"


def test_map_validation_rejects_unknown_keys_non_mapping_and_search_combo(tmp_path):
    with pytest.raises(TypeError):
        emlint.equiv(REFUSAL_A, REFUSAL_B, detector_map=[(0, 1)])  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="not present"):
        emlint.equiv(REFUSAL_A, REFUSAL_A, detector_map={99: 0})
    with pytest.raises(ValueError, match="cannot combine"):
        emlint.equiv(
            REFUSAL_A, REFUSAL_B, detector_map={0: 1, 1: 0}, search_relabelling=True
        )
    dup_path = tmp_path / "dup.json"
    dup_path.write_text('{"detectors": {"0": 1, "00": 2}}', encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate key"):
        from emlint.equiv.ladder import load_map

        load_map(dup_path)


def test_flat_mechanism_count_mismatch_does_not_report_repeat_structure():
    a = "error(0.01) D0\nerror(0.01) D0\n"
    b = "error(0.01) D0\n"
    result = emlint.equiv(a, b)
    assert result.level("identical").reason == "2 mechanisms vs 1"


def test_verify_align_model_relabels_observables_in_decomposition_hints():
    from emlint.equiv.verify import Alignment, align_model
    from emlint.frontends import from_stim_dem

    model = from_stim_dem(stim.DetectorErrorModel("error(0.01) D0 L0 ^ D1 L0"))
    aligned = align_model(model, Alignment(observables={0: 5}))
    hints = aligned.error_mechanisms[0].decomposition_hints
    assert hints == ((frozenset({0}), frozenset({5})), (frozenset({1}), frozenset({5})))
