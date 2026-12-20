"""Read JASP (``.jasp``) data archives.

Port of ``R/jasp.R``. A ``.jasp`` file is a ZIP archive bundling a dataset,
its variable metadata, the analyses that were run and JASP's own rendered
output (``index.html``). Two on-disk formats exist and both are handled: the
legacy BINARY format (``metadata.json`` + ``xdata.json`` + a column-major
``data.bin``) and the modern SQLITE format (one ``internal.sqlite`` entry).

Haven-style labels: R attaches ``labels``/``label`` attributes to each column.
Here they follow the convention of :mod:`metacheck.datacheck` (which reads a
``.jasp``/``.omv`` as a data file): ``df.attrs["col_attrs"][column]`` holds

* ``"labels"``: R's named vector ``c(label = code)`` as a list of
  ``(label, code)`` pairs (codes are floats, in R's order; a repeated label or
  code keeps every entry, as the named vector does);
* ``"label"``: the variable label, when the column has one. (In R,
  ``attr(x, "label")`` partially matches ``"labels"``, so a value-labelled
  column without a variable label of its own got its value labels as its
  variable label; UPSTREAM_ISSUES U145.)

Columns with neither attribute have no entry.

This module also provides :func:`export_jasp_html`, which re-exports the
archive's own ``index.html`` with every referenced plot inlined.
"""

from __future__ import annotations

import base64
import json
import math
import os
import re
import sqlite3
import struct
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from metacheck import _json
from metacheck._r import grepl, regextract_all, sub
from metacheck._values import as_float, as_str, field
from metacheck.statout.spv import _unzip, _write_lines

if TYPE_CHECKING:
    import pandas as pd

__all__ = ["export_jasp_html", "import_jasp"]

_JASP_INT_MIN = -2147483648  # JASP's integer missing-value sentinel


def _reject_constant(name: str) -> Any:
    raise ValueError(f"lexical error: invalid char in json text ({name})")


def _first_key_wins(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        out.setdefault(k, v)
    return out


def _read_archive_json(x: str | os.PathLike[str] | bytes | bytearray | Any) -> Any:
    """Port of R/jasp.R::.read_archive_json().

    A JSON file of a JASP or jamovi archive (a path, raw bytes, or binary
    file-like object), parsed. Both programs write UTF-8, but JASP can cut a
    long text in the middle of a character (a Polish label ending in the first
    byte of a two-byte letter), and strict UTF-8 decoding then refuses the whole
    file. Invalid UTF-8 bytes are dropped first.

    Like jsonlite: a UTF-8 byte-order mark is accepted, ``NaN``/``Infinity``
    tokens are errors, and with duplicate keys ``x$key`` sees the first one.
    """
    if isinstance(x, bytes | bytearray):
        raw = bytes(x)
    elif hasattr(x, "read"):
        data = x.read()
        raw = data.encode("utf-8", errors="ignore") if isinstance(data, str) else bytes(data)
    else:
        raw = Path(x).read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    txt = raw.decode("utf-8", errors="ignore")
    return json.loads(txt, parse_constant=_reject_constant, object_pairs_hook=_first_key_wins)


_read_json = _read_archive_json


def _r_chr(x: Any) -> str | None:
    """R ``as.character()`` of one parsed-JSON scalar."""
    from metacheck._r import as_character

    if x is None:
        return None
    if isinstance(x, bool):
        return "TRUE" if x else "FALSE"
    if isinstance(x, list | dict):
        if len(x) != 1:
            raise ValueError("values must be length 1")
        return _r_chr(next(iter(x.values())) if isinstance(x, dict) else x[0])
    return as_character(x)


def _labels_from_list(lst: Any) -> list[tuple[str | None, float]]:
    """Shared body of ``.jasp_binary_labels()`` / ``.omv_labels()``.

    R's ``setNames(codes[keep], labs[keep])`` as ``(label, code)`` pairs.
    """
    if not lst:
        return []
    codes = []
    labs = []
    for entry in lst:
        if isinstance(entry, dict):
            entry = list(entry.values())
        if not isinstance(entry, list) or len(entry) < 2:
            raise IndexError("subscript out of bounds")
        if entry[0] is None or entry[1] is None:
            # as.character(NULL) is character(0): vapply(..., character(1)) fails
            raise ValueError("values must be length 1")
        codes.append(as_float(_r_chr(entry[0])))
        labs.append(_r_chr(entry[1]))
    return [
        (lab, code)
        for code, lab in zip(codes, labs, strict=True)
        if not (code is None or math.isnan(code) or lab == "")
    ]


def _xdat_entry(xdat: Any, name: Any) -> Any:
    """R ``xdat[[field$name]]`` on parsed ``xdata.json`` (``None`` when absent).

    A field without a name indexes with ``NULL``, which R refuses for a list.
    """
    if name is None and isinstance(xdat, dict | list):
        raise ValueError("attempt to select less than one element in get1index")
    return xdat.get(name) if isinstance(xdat, dict) and isinstance(name, str) else None


def _jasp_binary_labels(spec: Any, xdat: Any) -> list[tuple[str | None, float]]:
    """Port of R/jasp.R::.jasp_binary_labels().

    Value labels of one binary-format field (its own ``labels``, else
    ``xdata.json[name]$labels``) as ``(label, code)`` pairs.
    """
    lst = field(spec, "labels")
    if not lst:
        lst = field(_xdat_entry(xdat, field(spec, "name")), "labels")
    return _labels_from_list(lst)


def _field_list(fields: Any) -> list[Any]:
    """``for (j in seq_along(fields)) fields[[j]]`` over parsed JSON (an object by value)."""
    if fields is None:
        return []
    if isinstance(fields, dict):
        return list(fields.values())
    return fields if isinstance(fields, list) else [fields]


def _check_field_names(names: list[Any]) -> None:
    """``vapply(fields, function(f) f$name, character(1))`` stops on a missing name."""
    for nm in names:
        if nm is None or (isinstance(nm, list | dict) and len(nm) != 1):
            raise ValueError("values must be length 1")
        if not isinstance(nm, str):
            raise ValueError("values must be type 'character'")


def _column_attrs(labels: list[tuple[Any, float]] | None, label: Any) -> dict[str, Any]:
    """The ``labels`` (value labels) and ``label`` (variable label) of one column.

    Only a label the column has is set: R re-attaches ``attr(cols[[j]],
    "label")``, which partially matches ``"labels"``, so a value-labelled
    column without a variable label got its value labels as its variable
    label (UPSTREAM_ISSUES U145).
    """
    out: dict[str, Any] = {}
    if labels:
        out["labels"] = labels
    if label is not None:
        out["label"] = label
    return out


def _frame_from_columns(
    cols: list[Any],
    names: list[Any],
    col_attrs: list[dict[str, Any]] | None = None,
    n: int | None = None,
) -> pd.DataFrame:
    """``setNames(as.data.frame(cols), names)`` and the re-attached attributes.

    A column shorter than the others (a truncated data file) is padded with
    missing values. R's ``data.frame()`` recycles it when its length divides
    the longest one and it has no attributes, repeating values the file does
    not hold, and otherwise stops ("arguments imply differing number of
    rows"; UPSTREAM_ISSUES U145). The binary readers pass the data set's row count *n*, which
    every column is padded to (metacheck 0.4.3.7's ``.pad_to()``), also when all of them are
    short. Attributes go to ``df.attrs["col_attrs"]``.
    """
    import pandas as pd

    attrs = col_attrs if col_attrs is not None else [{} for _ in cols]
    lengths = [len(c) for c in cols]
    if lengths:
        target = max(lengths) if n is None else max(n, max(lengths))
        cols = [c if len(c) == target else _pad(c, target) for c in cols]
    df = pd.DataFrame(dict(enumerate(cols))) if cols else pd.DataFrame()
    df.columns = list(names)
    from metacheck.datacheck._colattrs import ColAttrs

    # keyed by name (a repeated name: its first column) and by position
    kept = ColAttrs(names, attrs)
    if kept.any():
        df.attrs["col_attrs"] = kept
    return df


def _pad(c: Any, n: int) -> Any:
    """Column *c* padded with missing values to length *n* (same dtype where it can)."""
    import numpy as np
    import pandas as pd

    dtype: Any = getattr(c, "dtype", None)
    if isinstance(dtype, np.dtype) and dtype.kind == "f":
        return np.concatenate([np.asarray(c, dtype=dtype), np.full(n - len(c), np.nan)])
    if isinstance(dtype, np.dtype):
        dtype = {"i": "Int64", "u": "Int64", "b": "boolean"}.get(dtype.kind, object)
    return pd.array([*list(c), *([None] * (n - len(c)))], dtype=dtype)


def _read_int32s(fh: Any, n: int) -> list[int | None]:
    b = fh.read(4 * n) if n > 0 else b""
    k = len(b) // 4
    vals = struct.unpack(f"<{k}i", b[: 4 * k])
    return [None if v == _JASP_INT_MIN else v for v in vals]


def _read_doubles(fh: Any, n: int) -> list[float]:
    b = fh.read(8 * n) if n > 0 else b""
    k = len(b) // 8
    return list(struct.unpack(f"<{k}d", b[: 8 * k]))


def import_jasp(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Read a JASP (.jasp) file.

    Port of R/jasp.R::import_jasp(). Extracts the dataset, its variable
    metadata (measurement level, value labels) and the stored analyses, from
    either the legacy binary format or the modern embedded-SQLite format.

    Args:
        path: path to a ``.jasp`` file.

    Returns:
        A dict with ``data`` (a data frame; variable and value labels in
        ``data.attrs["col_attrs"][column]``, see the module docstring),
        ``columns`` (a data frame of
        ``name`` and ``type``), ``format`` (``"binary"`` or ``"sqlite"``),
        ``data_file_path`` (the original source path recorded in the archive,
        or ``None``) and, when the archive has an ``analyses.json``,
        ``analyses`` (that JSON, parsed).

    Raises:
        FileNotFoundError: if ``path`` does not exist.
        ValueError: if it is not a readable ``.jasp`` archive.
    """
    path = os.fspath(path)
    if not os.path.exists(path):
        raise FileNotFoundError(f"File not found: {path}")
    if not grepl(r"\.jasp$", path, ignore_case=True):
        raise ValueError(f"Not a .jasp file: {path}")
    with tempfile.TemporaryDirectory(prefix="jasp_") as tmp:
        files = _unzip(path, tmp)
        if not files:
            raise ValueError(f"Could not open '{os.path.basename(path)}' as a .jasp (zip) archive.")
        base = [os.path.basename(f) for f in files]

        analyses = None
        aj = [f for f, b in zip(files, base, strict=True) if b == "analyses.json"]
        if aj:
            try:
                analyses = _read_archive_json(aj[0])
            except Exception:
                analyses = None

        if "internal.sqlite" in base:
            out = _read_jasp_sqlite(files[base.index("internal.sqlite")])
        elif "data.bin" in base:
            out = _read_jasp_binary(files)
        else:
            raise ValueError(
                "Unrecognised .jasp: no 'data.bin' or 'internal.sqlite' entry in "
                f"{os.path.basename(path)}."
            )
    if analyses is not None:
        out["analyses"] = analyses
    return out


def _read_jasp_binary(files: list[str]) -> dict[str, Any]:
    """Port of R/jasp.R::.read_jasp_binary() (JASP <= 0.16)."""
    import numpy as np
    import pandas as pd

    base = [os.path.basename(f) for f in files]
    if "metadata.json" not in base:
        raise IndexError("subscript out of bounds")
    meta = _read_archive_json(files[base.index("metadata.json")])
    xdat = _read_archive_json(files[base.index("xdata.json")]) if "xdata.json" in base else {}
    ds = field(meta, "dataSet")
    fields = _field_list(field(ds, "fields"))
    nrow = field(ds, "rowCount")
    if nrow is None:
        raise ValueError("invalid 'n' argument")

    cols: list[Any] = []
    names: list[str] = []
    types: list[Any] = []
    col_attrs: list[dict[str, Any]] = []
    with open(files[base.index("data.bin")], "rb") as fh:
        for f in fields:
            mt = field(f, "measureType")
            if mt is None:
                mt = "Nominal"
            name = field(f, "name")
            labs = None
            if mt == "Continuous":
                vals = _read_doubles(fh, int(nrow))
                cols.append(np.asarray(vals, dtype="float64"))
            else:
                cols.append(pd.array(_read_int32s(fh, int(nrow)), dtype="Int64"))
                labs = _jasp_binary_labels(f, xdat)
            title = field(f, "title")
            label = None
            if title is not None and title != "" and title != name:
                label = _r_chr(title)
            col_attrs.append(_column_attrs(labs, label))
            names.append(name)
            types.append(mt)
    _check_field_names(names)
    df = _frame_from_columns(cols, names, col_attrs, int(nrow))
    columns = (
        pd.DataFrame(
            {
                "name": pd.array(names, dtype="string"),
                "type": pd.array(types, dtype="string"),
            }
        )
        if fields
        else None
    )
    return {
        "data": df,
        "columns": columns,
        "format": "binary",
        "data_file_path": field(meta, "dataFilePath"),
    }


def _sqlite_affinity(decl: str | None) -> str:
    """SQLite's column affinity rules for a declared type."""
    d = (decl or "").upper()
    if "INT" in d:
        return "integer"
    if any(k in d for k in ("CHAR", "CLOB", "TEXT")):
        return "text"
    if d == "":
        return "none"
    if "BLOB" in d:
        return "blob"
    if any(k in d for k in ("REAL", "FLOA", "DOUB")):
        return "real"
    return "numeric"


_SQL_INT_PREFIX = re.compile(r"[ \t\n\r\f\v]*([+-]?)0*([0-9]*)")
_SQL_REAL_PREFIX = re.compile(
    r"[ \t\n\r\f\v]*([+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)"
)


def _sqlite_as_int(v: Any) -> int:
    """``sqlite3_column_int64()`` of a stored value (text: its leading integer)."""
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return int(v)
    text = v.decode("utf-8", "replace") if isinstance(v, bytes) else str(v)
    m = _SQL_INT_PREFIX.match(text)
    value = int(m.group(2)) if m and m.group(2) else 0
    value = -value if m and m.group(1) == "-" else value
    return max(-(2**63), min(2**63 - 1, value))


def _sqlite_as_real(v: Any) -> float:
    """``sqlite3_column_double()`` of a stored value (text: its leading number)."""
    if isinstance(v, int | float):
        return float(v)
    text = v.decode("utf-8", "replace") if isinstance(v, bytes) else str(v)
    m = _SQL_REAL_PREFIX.match(text)
    try:
        return float(m.group(1)) if m else 0.0
    except OverflowError:  # pragma: no cover - float() saturates to inf
        return math.inf


def _sqlite_as_text(v: Any) -> str:
    """``sqlite3_column_text()`` of a stored value (reals as SQLite's ``%!.15g``)."""
    if isinstance(v, str):
        return v
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace")
    if isinstance(v, int):
        return str(v)
    if math.isinf(v):
        return "Inf" if v > 0 else "-Inf"
    txt = f"{v:.15g}"
    mant, sep, exp = txt.partition("e")
    if "." not in mant:
        mant += ".0"
    return mant + sep + exp


def _rsqlite_column(values: list[Any], decl: str | None) -> Any:
    """How RSQLite types one query result column.

    The column takes the storage class of its first non-NULL value (the
    declared type only matters when every value is NULL); an integer column is
    upgraded to double when a real value follows, and any other mismatched
    value is coerced the way SQLite's ``sqlite3_column_*()`` accessors coerce
    it (text to its leading number, numbers to text). An integer outside R's
    integer range makes the column a double (RSQLite's ``integer64``), and
    ``-2^31`` is R's ``NA_integer_``.
    """
    import pandas as pd

    kind = None
    out: list[Any] = []
    for v in values:
        if v is None:
            out.append(None)
            continue
        if kind is None:
            kind = {int: "int", float: "real", str: "text"}.get(type(v), "blob")
            if kind == "int" and not -(2**31) <= v <= 2**31 - 1:
                kind = "real"
        elif kind == "int" and isinstance(v, float):
            kind = "real"
            out = [None if o is None else float(o) for o in out]
        if kind == "int":
            iv = _sqlite_as_int(v)
            if not -(2**31) <= iv <= 2**31 - 1:
                kind = "real"
                out = [None if o is None else float(o) for o in out]
                out.append(float(iv))
            else:
                out.append(iv)
        elif kind == "real":
            out.append(_sqlite_as_real(v))
        elif kind == "text":
            out.append(_sqlite_as_text(v))
        else:
            out.append(v if isinstance(v, bytes) else _sqlite_as_text(v).encode("utf-8"))
    if kind is None:
        kind = {
            "integer": "int",
            "real": "real",
            "numeric": "real",
            "text": "text",
            "blob": "blob",
        }.get(_sqlite_affinity(decl), "lgl")
    if kind == "int":
        return pd.array([None if o == -(2**31) else o for o in out], dtype="Int64")
    if kind == "real":
        return pd.array(out, dtype="Float64").astype("float64")
    if kind == "text":
        return pd.array(out, dtype="string")
    if kind == "lgl":
        return pd.array(out, dtype="boolean")
    return pd.array(out, dtype=object)


def _read_jasp_sqlite(sqlite_path: str) -> dict[str, Any]:
    """Port of R/jasp.R::.read_jasp_sqlite() (JASP >= 0.17).

    For ordinal and nominal columns ``Column_<id>_INT`` holds JASP's internal
    label key rather than the value in the data: numeric values come from
    ``Column_<id>_DBL`` (or ``Labels.originalValueJson``) and value labels are
    keyed on the data value; text values keep JASP's key as the code labelled
    with the text.
    """
    import numpy as np
    import pandas as pd

    con = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
    try:
        cmeta = con.execute(
            "SELECT id, name, columnType, colIdx FROM Columns ORDER BY colIdx"
        ).fetchall()
        tabs = [
            r[0]
            for r in con.execute(
                "SELECT name FROM (SELECT * FROM sqlite_master UNION ALL "
                "SELECT * FROM sqlite_temp_master) WHERE type = 'table' OR type = 'view' "
                "ORDER BY name"
            )
        ]
        dtabs = [t for t in tabs if grepl("^DataSet_", t)]
        if not dtabs:
            raise ValueError("No DataSet_* table in internal.sqlite.")
        dtab = dtabs[0]
        info = con.execute(f'PRAGMA table_info("{dtab}")').fetchall()
        phys = {r[1] for r in info}
        nrows = int(con.execute(f'SELECT COUNT(*) AS n FROM "{dtab}"').fetchone()[0])  # noqa: S608

        # A field can hold numbers and text in one column (a missing value is the
        # text 'nan'; some numbers are stored as text). Numbers and text are read
        # as two separate columns and joined here, mirroring R/jasp.R::read_col().
        def read_col(col: str) -> list[float | None] | None:
            if col not in phys:
                return None
            rows = con.execute(
                f"SELECT CASE WHEN typeof(\"{col}\") IN ('real', 'integer') "  # noqa: S608
                f'THEN CAST("{col}" AS REAL) END AS n, '
                f'CASE WHEN typeof("{col}") = \'text\' THEN "{col}" END AS t '
                f'FROM "{dtab}" ORDER BY rowNumber'
            ).fetchall()
            out: list[float | None] = []
            for n_val, t_val in rows:
                num = as_float(t_val) if t_val is not None else as_float(n_val)
                if num is not None and math.isnan(num):
                    num = None
                out.append(num)
            return out

        try:
            label_fields = {r[1] for r in con.execute('PRAGMA table_info("Labels")').fetchall()}
        except sqlite3.Error:
            label_fields = set()
        has_orig = "originalValueJson" in label_fields

        # One tuple (value, label, orig_num, orig_chr) per label of a column:
        # `value` is JASP's internal key (_INT), `label` is the label text ("" when
        # absent), and since JASP 0.17 `originalValueJson` is the value as it was
        # in the data, parsed into orig_num/orig_chr.
        def labels_tab(
            cid: Any,
        ) -> list[tuple[float | None, str, float | None, str | None]] | None:
            sel = "value, label, originalValueJson AS orig" if has_orig else "value, label"
            try:
                rows = con.execute(
                    f"SELECT {sel} FROM Labels WHERE columnId = {int(cid)} ORDER BY ordering"  # noqa: S608
                ).fetchall()
            except sqlite3.Error:
                return None
            if not rows:
                return None
            out: list[tuple[float | None, str, float | None, str | None]] = []
            for row in rows:
                val = as_float(row[0])
                if val is not None and math.isnan(val):
                    val = None
                lab = "" if row[1] is None else (as_str(row[1]) or "")
                orig_num: float | None = None
                orig_chr: str | None = None
                if has_orig and row[2] is not None:
                    orig_txt = as_str(row[2])
                    if orig_txt is not None:
                        try:
                            parsed = _json.loads(orig_txt.strip())
                        except Exception:
                            parsed = None
                        if isinstance(parsed, bool):
                            orig_chr = as_str(parsed)
                        elif isinstance(parsed, int | float) and not math.isnan(parsed):
                            orig_num = float(parsed)
                            orig_chr = as_str(parsed)
                        elif isinstance(parsed, str):
                            orig_chr = parsed
                out.append((val, lab, orig_num, orig_chr))
            return out

        # haven-style labels keyed on the value in the data. A label that only
        # repeats its number (JASP shows "1.0" for an unlabelled 1) is no label.
        def number_labels(
            lt: list[tuple[float | None, str, float | None, str | None]] | None,
        ) -> list[tuple[str | None, float]]:
            if not lt:
                return []
            out: list[tuple[str | None, float]] = []
            for _, lab, orig_num, _ in lt:
                if orig_num is None or not lab:
                    continue
                lab_num = as_float(lab)
                if lab_num is not None and not math.isnan(lab_num) and lab_num == orig_num:
                    continue
                out.append((lab, orig_num))
            return out

        # labels keyed on JASP's internal key, for columns whose values are text:
        # the key then serves as the code (as in SPSS) and the text as its label.
        def key_labels(
            lt: list[tuple[float | None, str, float | None, str | None]] | None,
        ) -> list[tuple[str | None, float]]:
            if not lt:
                return []
            out: list[tuple[str | None, float]] = []
            for val, lab, _, orig_chr in lt:
                nm = lab if lab else (orig_chr or "")
                if val is None or not nm:
                    continue
                out.append((nm, val))
            return out

        cols: list[Any] = []
        names: list[Any] = []
        col_attrs: list[dict[str, Any]] = []
        for cid, name, ctype, _ in cmeta:
            # a column without a type is read like a nominal one (the binary
            # format's default); R stops: is_scale is NA (UPSTREAM_ISSUES U145)
            is_scale = ctype is not None and (as_str(ctype) or "").lower() == "scale"
            dblc = f"Column_{int(cid)}_DBL"
            intc = f"Column_{int(cid)}_INT"
            labs: list[tuple[str | None, float]] | None = None
            if is_scale:
                vals = read_col(dblc)
                if vals is None:
                    vals = read_col(intc)
                if vals is None:
                    vals = [None] * nrows
            else:
                int_col = read_col(intc)
                dbl_col = read_col(dblc)
                lt = labels_tab(cid)
                if int_col is not None:
                    has_neg1 = lt is not None and any(row[0] == -1.0 for row in lt)
                    # -1 in _INT means "this value has no label" (the value is in _DBL),
                    # unless -1 is itself one of the column's label keys
                    int_col = [
                        None if (x == _JASP_INT_MIN or (not has_neg1 and x == -1.0)) else x
                        for x in int_col
                    ]
                key_num: list[float | None] | None = None
                if int_col is not None and lt is not None:
                    val_to_orig: dict[float, float | None] = {}
                    for row_val, _, row_orig_num, _ in lt:
                        if row_val is not None and row_val not in val_to_orig:
                            val_to_orig[row_val] = row_orig_num
                    key_num = [None if x is None else val_to_orig.get(x) for x in int_col]
                if (
                    dbl_col is not None
                    and any(x is not None for x in dbl_col)
                    and (
                        int_col is None
                        or all(
                            dbl_col[k] is not None for k, iv in enumerate(int_col) if iv is not None
                        )
                    )
                ):
                    # every value is a number: _DBL holds it
                    vals = dbl_col
                    labs = number_labels(lt)
                elif (
                    key_num is not None
                    and int_col is not None
                    and any(x is not None for x in int_col)
                    and all(
                        key_num[k] is not None for k, iv in enumerate(int_col) if iv is not None
                    )
                ):
                    # numbers recoverable only through the labels table
                    vals = key_num
                    labs = number_labels(lt)
                else:
                    # text values (or no labels table): keep JASP's key as the code
                    vals = (
                        int_col
                        if int_col is not None
                        else (dbl_col if dbl_col is not None else [None] * nrows)
                    )
                    labs = key_labels(lt)
            v = np.asarray([np.nan if x is None else x for x in vals], dtype="float64")
            label = None
            if name is not None:
                try:
                    query = f"SELECT title FROM Columns WHERE id = {int(cid)}"  # noqa: S608
                    ttl = [r[0] for r in con.execute(query)]
                except sqlite3.Error:
                    ttl = []
                if ttl and ttl[0] is not None and ttl[0] != "" and ttl[0] != name:
                    label = _r_chr(ttl[0])
            cols.append(v)
            names.append(name)
            col_attrs.append(_column_attrs(labs, label))
        df = _frame_from_columns(cols, names, col_attrs)
        try:
            dfp_rows = con.execute("SELECT dataFilePath FROM DataSets LIMIT 1").fetchall()
            dfp = dfp_rows[0][0] if dfp_rows else None
        except sqlite3.Error:
            dfp = None
    finally:
        con.close()
    return {
        "data": df,
        "columns": pd.DataFrame(
            {
                "name": pd.array([c[1] for c in cmeta], dtype="string"),
                "type": pd.array([c[2] for c in cmeta], dtype="string"),
            }
        ),
        "format": "sqlite",
        "data_file_path": dfp,
    }


def _jasp_analyses_summary(analyses: Any) -> list[str]:
    """Port of R/jasp.R::.jasp_analyses_summary(): one line per stored analysis.

    ``analyses`` is the parsed ``analyses.json`` (the whole document or its
    ``analyses`` list).
    """
    if analyses is None:
        return []
    inner = field(analyses, "analyses")
    al = inner if inner is not None else analyses
    if isinstance(al, dict):
        al = list(al.values())
    if not isinstance(al, list) or not al:
        return []
    out = []
    for i, a in enumerate(al, 1):
        if not isinstance(a, dict | list):
            if a is None:
                raise ValueError("values must be length 1")
            out.append(f"{i}. {_r_chr(a)}")
            continue
        title = field(a, "title")
        if title is None:
            title = field(a, "name")
        if title is None:
            title = "analysis"
        module = field(a, "module")
        mod = f"  [module: {_r_chr(module)}]" if module is not None else ""
        out.append(f"{i}. {_r_chr(title)}{mod}")
    return out


def _read_html_file(path: str) -> str:
    """``readChar(path, size, useBytes = TRUE)`` (truncated at an embedded NUL)."""
    raw = Path(path).read_bytes()
    nul = raw.find(b"\x00")
    if nul >= 0:
        raw = raw[:nul]
    return raw.decode("utf-8", errors="surrogateescape")


def _export_archive_html(path: str, out: str | None, ext: str, label: str, prefix: str) -> str:
    if not os.path.exists(path):
        raise FileNotFoundError(f"File not found: {path}")
    if not grepl(rf"\.{ext}$", path, ignore_case=True):
        raise ValueError(f"Not a .{label} file: {path}")
    if out is None:
        out = str(sub(rf"\.{ext}$", ".html", path, ignore_case=True))
    with tempfile.TemporaryDirectory(prefix=prefix) as tmp:
        files = _unzip(path, tmp)
        if not files:
            raise ValueError(
                f"Could not open '{os.path.basename(path)}' as a .{label} (zip) archive."
            )
        base = [os.path.basename(f) for f in files]
        if "index.html" not in base:
            raise ValueError(f"No 'index.html' in {os.path.basename(path)}; nothing to export.")
        html = _read_html_file(files[base.index("index.html")])
        _write_lines(_html_inline_images(html, tmp), out)
    return out


def export_jasp_html(
    path: str | os.PathLike[str], out: str | os.PathLike[str] | None = None
) -> str:
    """Export a JASP (.jasp) file's own rendered output as standalone HTML.

    Port of R/jasp.R::export_jasp_html(). Extracts the archive's
    ``index.html`` and inlines every plot it references as a base64 ``data:``
    URI.

    Args:
        path: path to a ``.jasp`` file.
        out: path to write the HTML file to; defaults to ``path`` with its
            extension replaced by ``.html``.

    Returns:
        The path written to.
    """
    return _export_archive_html(
        os.fspath(path), None if out is None else os.fspath(out), "jasp", "jasp", "jaspexport_"
    )


def _url_decode(url: str) -> str:
    """Decode ``%XX`` escapes (``+`` is kept, as in R's ``utils::URLdecode()``).

    A malformed escape (``%zz``, a trailing ``%``) is kept as written. R turns
    it into a NUL byte, and an embedded NUL fails the whole
    ``export_*_html()`` (UPSTREAM_ISSUES U148).
    """
    from urllib.parse import unquote

    return unquote(url, errors="surrogateescape")


def _file_ext(x: str) -> str:
    """R ``tools::file_ext()``."""
    m = regextract_all(r"\.([[:alnum:]]+)$", x)
    return m[0][1:] if m else ""


def _html_inline_images(html: str, root: str) -> str:
    """Port of R/jasp.R::.html_inline_images() (also R/omv.R).

    Inlines each distinct ``src="....png|jpg|jpeg|gif"`` that resolves to a file
    under ``root`` as a base64 ``data:`` URI, wherever it occurs (R's
    ``sub(fixed = TRUE)`` replaces only the first occurrence, so a plot shown
    twice kept a broken link the second time; UPSTREAM_ISSUES U148).
    """
    srcs = regextract_all(r'src="([^"]+\.(png|jpe?g|gif))"', html, ignore_case=True)
    for src in dict.fromkeys(srcs):
        rel = str(sub(r'^src="(.*)"$', r"\1", src, ignore_case=True))
        if grepl(r"^(https?:)?//|^data:", rel, ignore_case=True):
            continue
        img_path = root + "/" + _url_decode(rel)  # file.path(): no special case for "/..."
        if not os.path.exists(img_path):
            continue
        ext = _file_ext(img_path).lower()
        mime = "image/png" if ext == "png" else "image/gif" if ext == "gif" else "image/jpeg"
        data_uri = f"data:{mime};base64," + base64.b64encode(Path(img_path).read_bytes()).decode(
            "ascii"
        )
        html = html.replace(src, f'src="{data_uri}"')
    return html
