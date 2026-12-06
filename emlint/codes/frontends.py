"""Strict frontends for constructing :class:`CodeModel`.

All frontends fail loudly on malformed specs: zero silent padding, truncation,
deduplication, or reinterpretation.
"""

from __future__ import annotations

import json
import operator
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import stim

from .model import CodeModel, _as_pauli, _require_list

CODE_SCHEMA_VERSION = 1

# A binary matrix: a list or tuple of rows, or a 2-D array exposing ``tolist()``
# (such as a NumPy array). Typed ``Any`` so NumPy is never a dependency.
_Matrix = Any

_ALLOWED_JSON_KEYS = frozenset(
    {
        "schema_version",
        "n",
        "stabilizers",
        "logical_x",
        "logical_z",
        "k_claimed",
        "d_claimed",
    }
)


def from_pauli_strings(
    n: int,
    stabilizers: Sequence[str | stim.PauliString],
    logical_x: Sequence[str | stim.PauliString] = (),
    logical_z: Sequence[str | stim.PauliString] = (),
    *,
    k_claimed: int | None = None,
    d_claimed: int | None = None,
) -> CodeModel:
    """Construct a :class:`CodeModel` from Pauli strings with strict length/sign checks."""
    if isinstance(n, bool) or not isinstance(n, int) or n < 0:
        raise ValueError(f"n must be a non-negative integer, got {n!r}")
    return CodeModel(
        n=n,
        stabilizers=tuple(
            _as_pauli(p, "stabilizers", i, n)
            for i, p in enumerate(_require_list(stabilizers, "stabilizers"))
        ),
        logical_x=tuple(
            _as_pauli(p, "logical_x", i, n)
            for i, p in enumerate(_require_list(logical_x, "logical_x"))
        ),
        logical_z=tuple(
            _as_pauli(p, "logical_z", i, n)
            for i, p in enumerate(_require_list(logical_z, "logical_z"))
        ),
        k_claimed=k_claimed,
        d_claimed=d_claimed,
    )


def _as_rows(raw: object, label: str) -> list[Any]:
    """Return *raw* as a list, accepting any ordered sequence or array.

    An object with ``tolist()`` (a NumPy array, without importing NumPy) is
    converted first. A string, mapping, set or other unordered or non-sequence
    input is refused loudly rather than iterated.
    """
    tolist = getattr(raw, "tolist", None)
    if not isinstance(raw, (list, tuple, str, bytes)) and callable(tolist):
        raw = tolist()
    if isinstance(raw, (str, bytes)) or not isinstance(raw, Sequence):
        raise ValueError(
            f"{label} must be a sequence (list, tuple or array), "
            f"got {type(raw).__name__}"
        )
    return list(raw)


def _is_bool_like(value: object) -> bool:
    """Python ``bool`` or a NumPy boolean scalar (detected without NumPy)."""
    if isinstance(value, bool):
        return True
    dtype = getattr(value, "dtype", None)
    return getattr(dtype, "kind", None) == "b" or type(value).__name__ == "bool_"


def _as_int_entry(value: Any, label: str, allowed: tuple[int, ...]) -> int:
    """An integer entry (Python or NumPy integer) in *allowed*, else ValueError.

    Booleans (Python or NumPy) and floats (even ``1.0``) are refused.
    """
    wanted = " or ".join(f"{a:+d}" if -1 in allowed else str(a) for a in allowed)
    if _is_bool_like(value) or isinstance(value, float):
        raise ValueError(f"{label} must be {wanted}, got {value!r}")
    try:
        i = operator.index(value)
    except TypeError:
        raise ValueError(f"{label} must be {wanted}, got {value!r}") from None
    if i not in allowed:
        raise ValueError(f"{label} must be {wanted}, got {value!r}")
    return i


def _rows_to_paulis(
    x_matrix: _Matrix,
    z_matrix: _Matrix,
    n: int,
    label: str,
    signs: _Matrix | None = None,
) -> tuple[stim.PauliString, ...]:
    x_rows = _as_rows(x_matrix, f"{label}_x")
    z_rows = _as_rows(z_matrix, f"{label}_z")
    sign_list = None if signs is None else _as_rows(signs, "signs")
    if len(x_rows) != len(z_rows):
        raise ValueError(
            f"{label}_x has {len(x_rows)} row(s) while {label}_z has {len(z_rows)}"
        )
    if sign_list is not None and len(sign_list) != len(x_rows):
        raise ValueError(
            f"signs has {len(sign_list)} entry/entries, expected {len(x_rows)}"
        )
    out: list[stim.PauliString] = []
    for r_idx, (xr_raw, zr_raw) in enumerate(zip(x_rows, z_rows)):
        xr = _as_rows(xr_raw, f"{label}_x[{r_idx}]")
        zr = _as_rows(zr_raw, f"{label}_z[{r_idx}]")
        if len(xr) != n or len(zr) != n:
            raise ValueError(
                f"{label} row {r_idx} has lengths ({len(xr)}, {len(zr)}), expected n = {n}"
            )
        chars: list[str] = []
        for q, (xb, zb) in enumerate(zip(xr, zr)):
            x = _as_int_entry(xb, f"{label}_x[{r_idx}][{q}]", (0, 1))
            z = _as_int_entry(zb, f"{label}_z[{r_idx}][{q}]", (0, 1))
            chars.append("_XZY"[x + 2 * z])
        prefix = ""
        if sign_list is not None:
            s = _as_int_entry(sign_list[r_idx], f"signs[{r_idx}]", (1, -1))
            prefix = "-" if s == -1 else "+"
        out.append(stim.PauliString(prefix + "".join(chars)))
    return tuple(out)


def from_symplectic(
    H_x: _Matrix,
    H_z: _Matrix,
    *,
    L_x: tuple[_Matrix, _Matrix] | None = None,
    L_z: tuple[_Matrix, _Matrix] | None = None,
    signs: _Matrix | None = None,
    k_claimed: int | None = None,
    d_claimed: int | None = None,
) -> CodeModel:
    """Construct a :class:`CodeModel` from binary symplectic matrices ``(H_x, H_z)``.

    Each matrix may be a list or tuple of rows or a 2-D array (NumPy arrays are
    accepted through ``tolist()``; NumPy is never imported). Entries must be the
    integers 0 or 1 (Python or NumPy integer types); booleans and floats,
    including ``1.0``, are refused with a ``ValueError`` naming the row and
    column. ``signs`` entries must be the integers +1 or -1.
    """
    hx_rows = _as_rows(H_x, "H_x")
    hz_rows = _as_rows(H_z, "H_z")
    if len(hx_rows) != len(hz_rows):
        raise ValueError(f"H_x has {len(hx_rows)} row(s) while H_z has {len(hz_rows)}")
    if not hx_rows:
        raise ValueError(
            "H_x and H_z are empty; qubit count n cannot be inferred without rows"
        )
    n = len(_as_rows(hx_rows[0], "H_x[0]"))
    stabilizers = _rows_to_paulis(hx_rows, hz_rows, n, "H", signs=signs)
    logical_x: tuple[stim.PauliString, ...] = ()
    logical_z: tuple[stim.PauliString, ...] = ()
    if L_x is not None:
        lx_pair = _as_rows(L_x, "L_x")
        if len(lx_pair) != 2:
            raise ValueError("L_x must be a (L_xx, L_xz) pair of matrices")
        logical_x = _rows_to_paulis(lx_pair[0], lx_pair[1], n, "L_x")
    if L_z is not None:
        lz_pair = _as_rows(L_z, "L_z")
        if len(lz_pair) != 2:
            raise ValueError("L_z must be a (L_zx, L_zz) pair of matrices")
        logical_z = _rows_to_paulis(lz_pair[0], lz_pair[1], n, "L_z")
    return CodeModel(
        n=n,
        stabilizers=stabilizers,
        logical_x=logical_x,
        logical_z=logical_z,
        k_claimed=k_claimed,
        d_claimed=d_claimed,
    )


def _from_mapping(data: object) -> CodeModel:
    if not isinstance(data, Mapping):
        raise ValueError(
            f"code spec must be a JSON/YAML object, got {type(data).__name__}"
        )
    unknown = sorted(set(data.keys()) - _ALLOWED_JSON_KEYS)
    if unknown:
        raise ValueError(f"unknown code spec key(s): {', '.join(unknown)}")
    if "schema_version" not in data:
        raise ValueError("missing required field 'schema_version'")
    sv = data["schema_version"]
    if isinstance(sv, bool) or sv != CODE_SCHEMA_VERSION:
        raise ValueError(
            f"unsupported schema_version {sv!r}; expected {CODE_SCHEMA_VERSION}"
        )
    if "n" not in data:
        raise ValueError("missing required field 'n'")
    if "stabilizers" not in data:
        raise ValueError("missing required field 'stabilizers'")
    return CodeModel(
        n=data["n"],
        stabilizers=tuple(_require_list(data["stabilizers"], "stabilizers")),
        logical_x=tuple(_require_list(data.get("logical_x", ()), "logical_x")),
        logical_z=tuple(_require_list(data.get("logical_z", ()), "logical_z")),
        k_claimed=data.get("k_claimed"),
        d_claimed=data.get("d_claimed"),
    )


def _reject_duplicate_keys(pairs: list[tuple[Any, Any]]) -> dict[Any, Any]:
    """Build a mapping, refusing a key given twice (no silent last-wins)."""
    data: dict[Any, Any] = {}
    for key, value in pairs:
        if key in data:
            raise ValueError(f"duplicate key {key!r} in code spec")
        data[key] = value
    return data


def from_json(source: str | Path) -> CodeModel:
    """Parse a versioned canonical JSON code spec.

    A ``str`` is parsed as JSON text, never opened as a path; a
    :class:`~pathlib.Path` is read. Use :func:`from_file` to load a spec from a
    path given as a string.
    """
    text = source.read_text(encoding="utf-8") if isinstance(source, Path) else source
    try:
        data = json.loads(text, object_pairs_hook=_reject_duplicate_keys)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON code spec: {exc}") from exc
    return _from_mapping(data)


def _unique_key_loader(yaml: Any) -> Any:
    """A PyYAML safe loader that refuses a mapping key given twice."""

    class _UniqueKeyLoader(yaml.SafeLoader):
        def construct_mapping(self, node: Any, deep: bool = False) -> Any:
            seen: list[Any] = []
            for key_node, _ in node.value:
                key = self.construct_object(key_node, deep=deep)
                if key in seen:
                    raise ValueError(f"duplicate key {key!r} in code spec")
                seen.append(key)
            return super().construct_mapping(node, deep=deep)

    return _UniqueKeyLoader


def from_yaml(source: str | Path) -> CodeModel:
    """Parse a versioned canonical YAML code spec.

    A ``str`` is parsed as YAML text, never opened as a path; a
    :class:`~pathlib.Path` is read. Use :func:`from_file` to load a spec from a
    path given as a string. Uses PyYAML if installed; without it, only YAML
    that is also strict JSON is accepted.
    """
    text = source.read_text(encoding="utf-8") if isinstance(source, Path) else source
    try:
        import yaml
    except ImportError:
        try:
            data = json.loads(text, object_pairs_hook=_reject_duplicate_keys)
        except json.JSONDecodeError as exc:
            raise ImportError(
                "PyYAML is required to parse non-JSON YAML code specs"
            ) from exc
    else:
        try:
            data = yaml.load(text, Loader=_unique_key_loader(yaml))
        except Exception as exc:
            raise ValueError(f"invalid YAML code spec: {exc}") from exc
    return _from_mapping(data)


def from_file(path: str | Path) -> CodeModel:
    """Load a code spec from a ``.json``, ``.yaml``, or ``.yml`` file."""
    p = Path(path)
    if p.suffix.lower() in {".yaml", ".yml"}:
        return from_yaml(p)
    return from_json(p)
