"""Circuit pre-flight: name the instructions Stim cannot read.

An unreadable circuit still exits 3; the
message now lists each instruction name Stim does not know, with its line
numbers, so a non-Clifford circuit is a reported result instead of a bare
parse error.
"""

from __future__ import annotations

import subprocess
import sys

import pytest

from emlint.circuits import from_circuit


def _parse_error(text: str) -> str:
    with pytest.raises(ValueError) as info:
        from_circuit(text)
    return str(info.value)


def test_names_each_unknown_instruction_with_its_lines():
    message = _parse_error("R 0 1\nT 0\nU3(0.1, 0.2, 0.3) 1\nT_DAG 0\nT 1\nM 0 1\n")
    assert message.startswith("Gate not found: 'T'")
    assert "Stim cannot read 3 instruction(s): T (lines 2, 5), U3 (line 3), " in (
        message
    )
    assert "T_DAG (line 4)." in message
    assert "lint a Clifford proxy" in message and "clifft" in message


def test_truncates_long_line_lists():
    text = "R 0\n" + "T 0\n" * 8 + "M 0\n"
    assert "T (lines 2, 3, 4, 5, 6, +3 more)" in _parse_error(text)


def test_reads_inside_repeat_ignores_comments_and_case():
    # Names are matched ignoring case and shown as first written, as Stim's
    # own error quotes them.
    text = "R 0\nREPEAT 2 {\n  t 0  # T gate\n}\n# CCZ 0 1 2\nT 0\nM 0\n"
    message = _parse_error(text)
    assert "Stim cannot read 1 instruction(s): t (lines 3, 6)." in message
    assert "CCZ" not in message and "REPEAT" not in message


def test_other_parse_errors_keep_stims_message_alone():
    message = _parse_error("R 0\nH(0.5) 0\n")
    assert "parens arguments" in message
    assert "Stim cannot read" not in message


def test_cli_exits_3_with_the_preflight_message(tmp_path):
    path = tmp_path / "t.stim"
    path.write_text("R 0\nT 0\nM 0\nDETECTOR rec[-1]\n", encoding="utf-8")
    run = subprocess.run(
        [sys.executable, "-m", "emlint.cli", "check", "--circuit", str(path)],
        capture_output=True,
        text=True,
    )
    assert run.returncode == 3
    assert "Stim cannot read 1 instruction(s): T (line 2)." in run.stderr
    assert "No static checks were run." in run.stderr


@pytest.mark.parametrize("without_deltakit", [True, False])
@pytest.mark.parametrize("comment", ["T 0  # LEAKAGE model later\n", "# RL\nT 0\n"])
def test_a_leakage_word_in_a_comment_keeps_the_preflight_note(
    monkeypatch, comment, without_deltakit
):
    # Regression: the leakage-word search read comments, so the
    # pre-flight note was replaced by a wrong "needs deltakit_stim" message.
    if without_deltakit:
        import emlint.circuits.frontend as frontend

        monkeypatch.setattr(frontend, "_deltakit_module", lambda: None)
    message = _parse_error(comment)
    assert "Stim cannot read 1 instruction(s): T" in message
    assert "deltakit_stim" not in message


def test_reads_an_instruction_after_a_brace_on_the_same_line():
    # Regression: only REPEAT was read on "REPEAT 2 {T 0}".
    assert "Stim cannot read 1 instruction(s): T (line 1)." in _parse_error(
        "REPEAT 2 {T 0}"
    )


def test_names_an_unknown_word_as_written():
    # Regression: "rec[-1]" was reported as "REC"; Stim says 'rec'.
    message = _parse_error("R 0\nrec[-1]\n")
    assert "Gate not found: 'rec'" in message
    assert "rec (line 2)" in message and "REC" not in message
