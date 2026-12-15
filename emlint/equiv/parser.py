"""Parse `.dem` text into the term language, and render terms back.

Parsing resolves `shift_detectors` offsets to absolute indices at parse time.
Annotations (`detector`,
`logical_observable`) are stripped; decomposition separators `^` are kept as
instruction components.

Rendering emits stim-parseable text: instructions with indices relative to the
running offset, and each repeat block's per-iteration advance as a single
`shift_detectors(d, o)` at the end of its body. This is a faithful round trip:
for iteration k, stim resolves a body-relative index r to
entry + k*net + r, which reproduces the original per-iteration resolution
regardless of where the original shifts occurred inside the body.
"""

from __future__ import annotations

import re

import stim

from emlint.equiv.term import (
    Instruction,
    Item,
    RepeatBlock,
    Scope,
    Target,
)

_TOKEN_RE = re.compile(r"[^\s{}]+|[{}]")
_TARGET_RE = re.compile(r"^(?:D(\d+)|L(\d+))$")
_INT_RE = re.compile(r"^-?\d+$")
_ARG_RE = re.compile(r"^[^a-zA-Z{}]*$")
_ANNOT_KEYWORDS = ("detector", "logical_observable")
# A Stim (>= 1.15) instruction tag: `name[tag]` right after an instruction
# name at the start of a line. Stim escapes `]` inside a tag, and a tag never
# spans lines, so `[^\]\n]*` matches it whole, spaces included.
_TAG_RE = re.compile(r"^(\s*[A-Za-z_]+)\[[^\]\n]*\]", flags=re.MULTILINE)


def strip_tags(text: str) -> str:
    """Remove Stim instruction tags (`error[tag](p)` -> `error(p)`).

    Tags carry no semantics in the `.dem` format (Stim's specification
    defines none), so the comparison ignores them. Tools that give tags a
    meaning, such as `xtim`'s `[clifford:f<k>]` fault records, need their own
    importer.
    """
    return _TAG_RE.sub(r"\1", text)


_COMMENT_RE = re.compile(r"#[^\n]*")


def parse_dem(text: str) -> Scope:
    """Parse the error-mechanism fragment of a `.dem` text into a term.

    Text that Stim accepts is parsed by Stim, so every form Stim reads works:
    coordinates in exponent notation, upper-case instruction names, spaces
    inside parentheses, tags and comments. Text that Stim rejects falls back
    to the term language's own reader, which also accepts observable shifts
    (`shift_detectors d o`); it ignores tags (`strip_tags`), then `#` comments.
    """
    try:
        dem = stim.DetectorErrorModel(text)
    except ValueError:
        return _parse_term_text(text)
    items, _ = _from_stim(dem, 0)
    return Scope(items)


def _from_stim(
    dem: stim.DetectorErrorModel, det_off: int
) -> tuple[tuple[Item, ...], int]:
    """Convert a Stim DEM block: (items, detector advance).

    Indices are made absolute with the running ``shift_detectors`` offset, as
    `_parse_term_text` does; Stim DEMs have no observable shift.
    """
    items: list[Item] = []
    det_shift = 0
    for inst in dem:
        if isinstance(inst, stim.DemRepeatBlock):
            count = inst.repeat_count
            entry = det_off
            body, body_shift = _from_stim(inst.body_copy(), det_off)
            det_off = entry + count * body_shift
            det_shift += count * body_shift
            items.append(RepeatBlock(count, Scope(body), body_shift, 0))
        elif inst.type == "error":
            p = inst.args_copy()[0]
            components: list[tuple[Target, ...]] = []
            current: list[Target] = []
            for t in inst.targets_copy():
                if not isinstance(t, stim.DemTarget):
                    continue  # an error instruction has no integer targets
                if t.is_separator():
                    components.append(tuple(current))
                    current = []
                elif t.is_relative_detector_id():
                    current.append(("D", t.val + det_off))
                else:
                    current.append(("L", t.val))
            components.append(tuple(current))
            items.append(Instruction(p, tuple(components)))
        elif inst.type == "shift_detectors":
            shift = sum(t for t in inst.targets_copy() if isinstance(t, int))
            det_off += shift
            det_shift += shift
        elif inst.type in ("detector", "logical_observable"):
            continue  # declarations do not change the distribution
        else:
            # A future Stim instruction must never be dropped silently.
            raise ValueError(f"unsupported DEM instruction {inst.type!r}")
    return tuple(items), det_shift


def _parse_term_text(text: str) -> Scope:
    """The term language's own reader, for text Stim rejects."""
    tokens = _TOKEN_RE.findall(_COMMENT_RE.sub("", strip_tags(text)))
    pos = 0
    det_off = 0
    obs_off = 0

    def parse_scope() -> tuple[tuple[Item, ...], int, int]:
        nonlocal pos, det_off, obs_off
        items: list[Item] = []
        det_shift = 0
        obs_shift = 0
        while pos < len(tokens):
            tok = tokens[pos]
            if tok == "}":
                pos += 1
                return tuple(items), det_shift, obs_shift
            if tok == "repeat":
                if pos + 3 > len(tokens) or tokens[pos + 2] != "{":
                    raise ValueError(f"malformed repeat block at token {pos}: {tok!r}")
                count = int(tokens[pos + 1])
                pos += 3
                entry_det, entry_obs = det_off, obs_off
                body, body_det_shift, body_obs_shift = parse_scope()
                det_off = entry_det + count * body_det_shift
                obs_off = entry_obs + count * body_obs_shift
                # The enclosing body advances by every iteration of this block.
                det_shift += count * body_det_shift
                obs_shift += count * body_obs_shift
                items.append(
                    RepeatBlock(count, Scope(body), body_det_shift, body_obs_shift)
                )
            elif tok.startswith("error("):
                p = float(tok[len("error(") : -1])
                if not 0.0 <= p <= 1.0:  # also false for nan
                    # Stim rejects these too; accepting them would put the
                    # term outside every theorem's domain without a word.
                    raise ValueError(
                        f"probability {p!r} outside [0, 1] in {tok}: "
                        "not a valid .dem error rate"
                    )
                pos += 1
                components: list[tuple[Target, ...]] = []
                current: list[Target] = []
                while pos < len(tokens) and tokens[pos] not in ("}", "repeat"):
                    nxt = tokens[pos]
                    if nxt.split("(")[0] in (
                        "error",
                        "detector",
                        "logical_observable",
                        "shift_detectors",
                    ):
                        break
                    if nxt == "^":
                        components.append(tuple(current))
                        current = []
                    else:
                        m = _TARGET_RE.match(nxt)
                        if m is None:
                            raise ValueError(f"unexpected target token {nxt!r}")
                        kind = "D" if m.group(1) is not None else "L"
                        idx = int(m.group(1) if m.group(1) is not None else m.group(2))
                        current.append(
                            (kind, idx + (det_off if kind == "D" else obs_off))
                        )
                    pos += 1
                components.append(tuple(current))
                items.append(Instruction(p, tuple(components)))
            elif tok.startswith("shift_detectors"):
                # .dem format: `shift_detectors[(coord deltas)] [det_shift [obs_shift]]`.
                # Parenthesised arguments are coordinate deltas (irrelevant to the
                # error-mechanism fragment); bare trailing integers are the
                # detector/observable index shifts.
                pos += 1
                shifts: list[int] = []
                while pos < len(tokens):
                    nxt = tokens[pos]
                    if _INT_RE.match(nxt):
                        shifts.append(int(nxt))
                        pos += 1
                        if len(shifts) == 2:
                            break
                    elif _ARG_RE.match(nxt):
                        pos += 1
                    else:
                        break
                d = shifts[0] if len(shifts) > 0 else 0
                o = shifts[1] if len(shifts) > 1 else 0
                det_off += d
                obs_off += o
                det_shift += d
                obs_shift += o
            elif tok.split("(")[0] in _ANNOT_KEYWORDS:
                # Annotation line (coordinates + D/L targets): semantically
                # irrelevant, skip the whole line.
                pos += 1
                while pos < len(tokens) and (
                    _ARG_RE.match(tokens[pos])
                    or _TARGET_RE.match(tokens[pos])
                    or tokens[pos] == "^"
                ):
                    pos += 1
            else:
                raise ValueError(f"unexpected token {tok!r}")
        return tuple(items), det_shift, obs_shift

    items, _, _ = parse_scope()
    return Scope(items)


def render_dem(scope: Scope) -> str:
    """Render a term as stim-parseable `.dem` text."""
    lines: list[str] = []

    def render_scope(s: Scope, det_off: int, obs_off: int, depth: int) -> None:
        indent = "  " * depth
        for item in s.items:
            if isinstance(item, Instruction):
                parts: list[str] = []
                for comp in item.components:
                    parts.append(
                        " ".join(
                            "{}{}".format(
                                kind,
                                idx - (det_off if kind == "D" else obs_off),
                            )
                            for kind, idx in comp
                        )
                    )
                body = " ^ ".join(parts)
                lines.append(f"{indent}error({item.probability!r}) {body}")
            else:
                lines.append(f"{indent}repeat {item.count} {{")
                render_scope(item.body, det_off, obs_off, depth + 1)
                # `det_shift` is the body's whole per-iteration advance; nested
                # blocks already emitted their own shifts, so emit the rest.
                nested = [b for b in item.body.items if isinstance(b, RepeatBlock)]
                rest_det = item.det_shift - sum(b.count * b.det_shift for b in nested)
                rest_obs = item.obs_shift - sum(b.count * b.obs_shift for b in nested)
                if rest_det or rest_obs:
                    shift = f"shift_detectors {rest_det}"
                    if rest_obs:
                        shift += f" {rest_obs}"
                    lines.append(f"{indent}  {shift}")
                lines.append(f"{indent}}}")
                det_off += item.count * item.det_shift
                obs_off += item.count * item.obs_shift

    render_scope(scope, 0, 0, 0)
    return "\n".join(lines) + "\n"
