"""``parse_dem`` reads every form of DEM text that Stim reads."""

from __future__ import annotations

import pytest

from emlint.equiv.parser import parse_dem

_PLAIN = "detector(0, 0.5) D0\nerror(0.1) D0 L0\nshift_detectors 1\nerror(0.2) D0\n"


@pytest.mark.parametrize(
    "text",
    [
        # Coordinates in exponent notation, as Stim prints small values.
        "detector(0, 1e-05) D0\nerror(0.1) D0 L0\nshift_detectors(1e-05) 1\n"
        "error(0.2) D0\n",
        # Upper-case instruction names.
        "DETECTOR(0, 0.5) D0\nERROR(0.1) D0 L0\nSHIFT_DETECTORS 1\nERROR(0.2) D0\n",
        # Spaces inside the parentheses.
        "detector( 0, 0.5 ) D0\nerror( 0.1 ) D0 L0\nshift_detectors 1\n"
        "error( 0.2 ) D0\n",
        # Tags and comments.
        "detector(0, 0.5) D0\nerror[t](0.1) D0 L0 # note\nshift_detectors 1\n"
        "error(0.2) D0\n",
    ],
)
def test_stim_syntax_variants_parse_like_the_plain_text(text):
    assert parse_dem(text) == parse_dem(_PLAIN)


def test_repeat_blocks_resolve_shifts_to_absolute_indices():
    term = parse_dem("REPEAT 3 {\n error(0.1) D0 D1\n shift_detectors 1\n}\n")
    block = term.items[0]
    assert block.count == 3 and block.det_shift == 1


def test_observable_shift_still_reads_through_the_term_reader():
    # Stim rejects an observable shift; the term language allows it.
    term = parse_dem("repeat 2 {\n error(0.1) L0\n shift_detectors 0 1\n}\n")
    assert term.items[0].obs_shift == 1


@pytest.mark.parametrize("text", ["error(1.5) D0\n", "error(0.1) X0\n"])
def test_invalid_text_still_raises(text):
    with pytest.raises(ValueError):
        parse_dem(text)


def test_unknown_stim_instruction_type_is_rejected_not_dropped() -> None:
    from types import SimpleNamespace

    from emlint.equiv.parser import _from_stim

    future = SimpleNamespace(type="future_instruction")
    with pytest.raises(ValueError, match="unsupported DEM instruction"):
        _from_stim([future], 0)  # type: ignore[arg-type]
