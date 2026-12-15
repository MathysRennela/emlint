"""``emlint equiv`` above its size limit: inconclusive, nothing unrolled."""

from __future__ import annotations

import json
import time

import pytest

import emlint


@pytest.mark.parametrize(
    "big",
    [
        "repeat 10000000 {\n error(0.01) D0\n shift_detectors 1\n}\n",
        "repeat 100000 {\n repeat 100000 {\n  error(0.01) D0\n }\n}\n",
        "repeat 1000000000 {\n}\nerror(0.01) D0\n",
    ],
)
def test_input_above_the_size_limit_is_inconclusive_without_unrolling(big):
    start = time.monotonic()
    result = emlint.equiv(big, big)
    assert time.monotonic() - start < 5.0
    assert result.outcome == "inconclusive"
    assert result.exit_code == 1
    assert all(level.status == "inconclusive" for level in result.levels)
    assert any("1,000,000" in note for note in result.notes)
    data = json.loads(result.to_json())
    assert data["bound"] == {} and data["class_metrics"] == {}
    assert "not computed" in result.format_text()


def test_input_below_the_size_limit_is_compared():
    dem = "repeat 1000 {\n error(0.01) D0\n shift_detectors 1\n}\n"
    assert emlint.equiv(dem, dem).outcome == "met"


def test_detector_declarations_count_toward_the_limit():
    # Converting walks every detector declaration too: 500,000 iterations of
    # 10 declarations are 5,000,000 entries though only 500,000 error lines.
    body = "".join(f" detector({k}) D{k}\n" for k in range(10))
    big = f"repeat 500000 {{\n error(0.01) D0\n{body} shift_detectors 10\n}}\n"
    start = time.monotonic()
    result = emlint.equiv(big, big)
    assert time.monotonic() - start < 5.0
    assert result.outcome == "inconclusive"


@pytest.mark.parametrize("bad", [1.5, float("nan")])
def test_invalid_rate_in_a_large_error_model_still_raises(bad):
    # Invalid input is exit 3 (ValueError), not hidden behind the size limit.
    from emlint.model import ErrorMechanism, ErrorModel, RepeatBlock

    mech = ErrorMechanism(bad, frozenset({0}), frozenset())
    model = ErrorModel({0}, set(), [RepeatBlock((mech,), 2_000_000)])
    with pytest.raises(ValueError):
        emlint.equiv(model, model)


def test_text_output_has_no_blank_side_invariants_line():
    big = "repeat 10000000 {\n error(0.01) D0\n shift_detectors 1\n}\n"
    text = emlint.equiv(big, big).format_text()
    assert "side invariants: not computed" in text
    assert "side invariants: \n" not in text + "\n"
