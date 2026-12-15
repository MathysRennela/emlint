"""Frontend: lower a circuit into a :class:`CircuitContext`.

Reads a ``stim.Circuit`` or its text; text that Stim cannot parse falls back
to the optional ``deltakit_stim`` package (leakage syntax, read by the checks
of ``leakage``).
"""

from __future__ import annotations

import importlib
import re
from typing import Any

import stim

from emlint.frontends import from_stim_dem

from .context import CircuitContext

_DELTAKIT_TOKEN_RE = re.compile(r"\b(?:LEAKAGE|RELAX|HERALD_LEAKAGE_EVENT|RL)\b")
_INSTRUCTION_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)")
_PREFLIGHT_MAX_LINES = 5


def _unknown_instructions(text: str) -> dict[str, list[int]]:
    """Instruction names Stim does not know, each with its 1-based line numbers."""
    found: dict[str, list[int]] = {}
    known: dict[str, bool] = {"REPEAT": True}
    spelled: dict[str, str] = {}  # first spelling seen, as Stim's error quotes it
    for number, line in enumerate(text.splitlines(), start=1):
        # A block can open and close on one line ("REPEAT 2 {T 0}"): each
        # piece between braces can start an instruction.
        for piece in re.split(r"[{}]", line.split("#", 1)[0]):
            match = _INSTRUCTION_RE.match(piece)
            if match is None:
                continue
            name = match.group(1).upper()
            if name not in known:
                try:
                    stim.gate_data(name)
                    known[name] = True
                except (IndexError, ValueError, KeyError):
                    known[name] = False
            if not known[name]:
                shown = spelled.setdefault(name, match.group(1))
                lines = found.setdefault(shown, [])
                if not lines or lines[-1] != number:
                    lines.append(number)
    return found


def _preflight_note(text: str) -> str:
    """Name the instructions that block Stim from reading ``text``, or ``""``."""
    found = _unknown_instructions(text)
    if not found:
        return ""
    parts = []
    for name, lines in found.items():
        shown = ", ".join(str(n) for n in lines[:_PREFLIGHT_MAX_LINES])
        more = (
            f", +{len(lines) - _PREFLIGHT_MAX_LINES} more"
            if len(lines) > _PREFLIGHT_MAX_LINES
            else ""
        )
        label = "line" if len(lines) == 1 else "lines"
        parts.append(f"{name} ({label} {shown}{more})")
    return (
        f"; Stim cannot read {len(found)} instruction(s): {', '.join(parts)}. "
        "emlint lints only circuits that Stim reads (Clifford gates and Stim's "
        "noise channels): lint a Clifford proxy, or simulate this circuit with a "
        "non-Clifford simulator such as clifft"
    )


def _deltakit_module() -> Any:
    """The optional ``deltakit_stim`` module, or ``None`` when not installed."""
    try:
        return importlib.import_module("deltakit_stim")
    except ImportError:
        return None


def _is_deltakit_circuit(obj: object) -> bool:
    dk = _deltakit_module() if type(obj).__module__.startswith("deltakit") else None
    return dk is not None and isinstance(obj, dk.Circuit)


def _parse_text(text: str) -> Any:
    """Parse circuit text with Stim, falling back to Deltakit-Stim.

    Deltakit-Stim extends Stim's syntax with leakage instructions
    (``LEAKAGE``, ``RELAX``, ``HERALD_LEAKAGE_EVENT``, ``RL``); the leakage
    circuit checks need them. The fallback is used only when Stim rejects the
    text and the optional ``deltakit_stim`` package is installed; otherwise
    Stim's error is raised (with a pointer to ``deltakit_stim`` when leakage
    syntax is present). When ``deltakit_stim`` is installed and the text uses
    leakage syntax, Deltakit-Stim's parse error is preserved.
    """
    try:
        return stim.Circuit(text)
    except ValueError as stim_error:
        # Comments are stripped first: a leakage word in a comment is not syntax.
        has_deltakit = any(
            _DELTAKIT_TOKEN_RE.search(line.split("#", 1)[0])
            for line in text.splitlines()
        )
        dk = _deltakit_module()
        if dk is None:
            if has_deltakit:
                raise ValueError(
                    f"{stim_error} (a Deltakit-Stim circuit with leakage "
                    "instructions needs the optional deltakit_stim package)"
                ) from stim_error
            raise ValueError(f"{stim_error}{_preflight_note(text)}") from stim_error
        try:
            return dk.Circuit(text)
        except ValueError as dk_error:
            if has_deltakit:
                raise dk_error from None
            raise ValueError(f"{stim_error}{_preflight_note(text)}") from None


def from_circuit(circuit: Any, **dem_options):
    """Lower a ``stim.Circuit`` (or its text form) into a ``CircuitContext``.

    ``dem_options`` are forwarded to ``stim.Circuit.detector_error_model``;
    they are load-bearing for any downstream identity comparison (e.g.
    ``decompose_errors`` changes both the mechanism set and the graphlike
    decomposition), so callers should pass the same options consistently.

    Text that Stim cannot parse is read as a Deltakit-Stim circuit when the
    optional ``deltakit_stim`` package is installed (for the ``leakage``
    profile). The context then holds the Deltakit-Stim circuit;
    its DEM (Deltakit-Stim's own lowering) is converted to a
    ``stim.DetectorErrorModel``. Circuit checks that need a ``stim.Circuit``
    report ``skipped`` on it.
    """
    if isinstance(circuit, str):
        circuit = _parse_text(circuit)
    if not isinstance(circuit, stim.Circuit) and not _is_deltakit_circuit(circuit):
        raise TypeError("expected a stim.Circuit")

    opts = dict(dem_options)
    # Lowering is deferred, but invalid options must fail here, at the call:
    # an empty circuit of the same type lowers instantly and rejects unknown
    # option names or bad types.
    type(circuit)().detector_error_model(**opts)

    def _load_dem():
        try:
            dem = circuit.detector_error_model(**opts)
            if not isinstance(dem, stim.DetectorErrorModel):
                dem = stim.DetectorErrorModel(str(dem))
            model = from_stim_dem(dem)
            return dem, model, None
        except ValueError as exc:
            return None, None, str(exc)

    return CircuitContext(
        circuit=circuit,
        dem_options=opts,
        _dem_loader=_load_dem,
    )
