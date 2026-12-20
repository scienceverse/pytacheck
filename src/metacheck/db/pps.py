"""Problematic Paper Screener tortured phrases database (port of ``R/db-pps.R``).

Fingerprints of tortured phrases from the Problematic Paper Screener (PPS),
downloaded on first use into the user data directory (with fallback to the
weekly GitHub backup when the Screener cannot be reached), together with the
Dimensions-style query parser and whole-word sentence matcher.
"""

from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import heapq
import os
import re
import tempfile
import threading
import warnings
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, overload

from metacheck._r.base import r_sort_key
from metacheck._values import is_missing
from metacheck.db._utils import message, user_data_dir
from metacheck.db.online import (
    _db_check_due,
    _db_fetch,
    _db_fetch_json,
    _db_snapshot_bases,
    _db_stamp,
)
from metacheck.utils import get_option

if TYPE_CHECKING:
    import pandas as pd

__all__ = [
    "PPS_TORTURED_URL",
    "pps_date",
    "pps_tortured",
    "pps_update",
]

# The CSV dump of the tortured phrases on the Fingerprints page of the
# Problematic Paper Screener (the page says "We invite publishers to screen
# their incoming manuscripts against this CSV dump of fingerprints").
PPS_TORTURED_URL = "https://dbrech.irit.fr/pls/apex/f?p=9999:5::IR%5Btortured%5D_CSV::::"
_PPS_TORTURED_URL = PPS_TORTURED_URL

_pps_check: dict[str, Any] = {}

_FORMAT = 1
_PPS_FILENAME = "pps_tortured.json.gz"
_CSV_COLS = ("Fingerprint - Tortured Phrase", "Expected Text", "Nb Retrieved Papers")
_DB_COLS = ("fingerprint", "expected", "n_papers")
_DTYPES = {"string": "string", "integer": "Int64", "number": "float64", "boolean": "boolean"}
_PUNCT = frozenset({",", "/", "(", ")", "|"})

_DASH = r"[\-\u2010\u2011\u2012\u2013\u2014\u2015\u2212]"
_PLAIN_QUOTE_RE = re.compile(r'^"[^"]+"$')
_SLOP_RE = re.compile(r"~([0-9]+)$")
_AS_LISTED_SPACE_PUNCT_RE = re.compile(r" ([,)])")


class _PPSLookup(NamedTuple):
    keys: dict[int, frozenset[str]]
    first: dict[int, frozenset[str]]
    n_groups: dict[int, int]
    prox: tuple[tuple[str, tuple[str, ...], int], ...]
    terms_by_key: dict[tuple[str, int | None], list[tuple[int, int]]]
    g1_terms: dict[int, list[tuple[str, int | None]]]


class _PPSIndex(NamedTuple):
    df: pd.DataFrame
    terms: pd.DataFrame
    lookup: _PPSLookup


_CACHE_LOCK = threading.Lock()
_CACHE_SIG: tuple[str, int, int] | None = None
_CACHE_VAL: _PPSIndex | None = None

_REGEX_COMPILED: dict[str, Any] = {}


def _rx() -> dict[str, Any]:
    """Lazily compile Unicode-property ``regex`` patterns once."""
    if not _REGEX_COMPILED:
        import regex

        _REGEX_COMPILED.update(
            {
                "spaced_dash": regex.compile(rf"\s+{_DASH}+\s*|\s*{_DASH}+\s+"),
                "dash": regex.compile(_DASH),
                "punct_pad": regex.compile(r"([,/()|-])"),
                "split_words": regex.compile(r"[^\p{L}\p{N},/()|-]+"),
                "word_char": regex.compile(r"[\p{L}\p{N}]"),
                "token": regex.compile(r'"[^"]*"(?:~[0-9]+)?|[()]|[^\s()"]+'),
                "nonspace": regex.compile(r"\S"),
                "sent_split": regex.compile(r"(?<=[.!?;:])\s+"),
            }
        )
    return _REGEX_COMPILED


# ---------------------------------------------------------------------------
# Disk persistence (user data directory, gzipped column-major JSON)
# ---------------------------------------------------------------------------


def _pps_path() -> Path:
    """Path to the cached PPS tortured-phrases database in the user data directory."""
    return user_data_dir() / _PPS_FILENAME


_pps_local_path = _pps_path


def _file_md5(path: Path) -> str:
    h = hashlib.md5(usedforsecurity=False)
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _parse_iso_date(value: Any) -> dt.date | None:
    if isinstance(value, dt.date):
        return value
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return dt.date.fromisoformat(value[:10])
    except ValueError:
        return None


def _json_value(v: Any) -> Any:
    if is_missing(v):
        return None
    if hasattr(v, "item"):
        return v.item()
    return v


def _col_kind(series: pd.Series) -> str:
    import pandas as pd

    dtype = series.dtype
    if pd.api.types.is_bool_dtype(dtype):
        return "boolean"
    if pd.api.types.is_integer_dtype(dtype):
        return "integer"
    if pd.api.types.is_float_dtype(dtype):
        return "number"
    return "string"


def _write_pps(df: pd.DataFrame, path: Path) -> Path:
    """Atomically write *df* (with ``date`` and ``source`` attrs) as gzipped JSON."""
    import orjson

    columns = {str(c): _col_kind(df[c]) for c in df.columns}
    data: dict[str, list[Any]] = {}
    for c, kind in columns.items():
        vals = [_json_value(v) for v in df[c].tolist()]
        if kind == "string":
            vals = [None if v is None else str(v) for v in vals]
        data[c] = vals
    raw_date = df.attrs.get("date")
    date_iso = (
        raw_date.isoformat()
        if isinstance(raw_date, dt.date)
        else (str(raw_date) if raw_date is not None else None)
    )
    raw_source = df.attrs.get("source")
    raw_md5 = df.attrs.get("source_md5")
    obj = {
        "format": _FORMAT,
        "name": "pps_tortured",
        "date": date_iso,
        "source": str(raw_source) if raw_source is not None else None,
        "source_md5": str(raw_md5) if raw_md5 is not None else None,
        "nrow": len(df),
        "columns": columns,
        "data": data,
    }
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = gzip.compress(orjson.dumps(obj), compresslevel=9, mtime=0)
    fd, tmp_name = tempfile.mkstemp(dir=p.parent, prefix=p.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
        os.replace(tmp_name, p)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return p


def _read_pps(path: Path) -> pd.DataFrame:
    """Read a PPS tortured-phrases database written by :func:`_write_pps`."""
    import orjson
    import pandas as pd

    obj = orjson.loads(gzip.decompress(Path(path).read_bytes()))
    if obj.get("format") != _FORMAT:
        raise ValueError(f"unsupported PPS database format {obj.get('format')!r}")
    columns: dict[str, str] = obj["columns"]
    data: dict[str, Any] = obj["data"]
    n = int(obj.get("nrow", 0))
    frame = pd.DataFrame(
        {
            name: pd.array(
                data.get(name) if data.get(name) is not None else [None] * n,  # type: ignore[arg-type]
                dtype=_DTYPES.get(kind, object),  # type: ignore[call-overload]
            )
            for name, kind in columns.items()
        },
        index=pd.RangeIndex(n),
    )
    date_str = obj.get("date")
    frame.attrs["date"] = dt.date.fromisoformat(date_str) if date_str else None
    if obj.get("source") is not None:
        frame.attrs["source"] = str(obj["source"])
    if obj.get("source_md5") is not None:
        frame.attrs["source_md5"] = str(obj["source_md5"])
    return frame


# ---------------------------------------------------------------------------
# Online snapshot / Screener cascade
# ---------------------------------------------------------------------------


def _pps_sources() -> list[dict[str, str]]:
    """Port of ``.pps_sources()``: online snapshots first, then the Screener itself."""
    return [
        *({"kind": "snapshot", "url": u} for u in _db_snapshot_bases()),
        {"kind": "screener", "url": _PPS_TORTURED_URL},
    ]


def _pps_label(
    df: pd.DataFrame, date: dt.date | None, source: str | None, md5: str | None
) -> pd.DataFrame:
    """Port of ``.pps_label()``: attach date, source and source_md5 attributes."""
    df.attrs["date"] = date
    if source is not None:
        df.attrs["source"] = source
    if md5 is not None:
        df.attrs["source_md5"] = md5
    return df


def _pps_from_snapshot(base: str, current: pd.DataFrame | None) -> pd.DataFrame | str | None:
    """Port of ``.pps_from_snapshot()``: daily copy in metacheck's online snapshots."""
    manifest = _db_fetch_json(f"{base}/databases/manifest.json")
    if not isinstance(manifest, Mapping):
        return None
    databases = manifest.get("databases")
    if not isinstance(databases, Mapping):
        return None
    entry = databases.get("pps")
    if not isinstance(entry, Mapping):
        return None
    files = [
        f
        for f in (entry.get("files") or [])
        if isinstance(f, Mapping) and Path(str(f.get("path") or "")).name == "tortured.csv"
    ]
    if not files or not files[0].get("md5"):
        return None
    file_info = files[0]
    checked = _parse_iso_date(entry.get("checked_at") or entry.get("prepared_at") or "")
    if checked is None:
        return None
    if (dt.date.today() - checked).days > 7:
        return "stale"
    if current is not None and current.attrs.get("source_md5") == file_info["md5"]:
        return "current"
    url = f"{base}/{file_info['path']}"
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir) / "tortured.csv"
        if _db_fetch(url, tmp) is None:
            return None
        if _file_md5(tmp) != file_info["md5"]:
            return None
        df = _pps_read_csv(tmp)
    return _pps_label(df, checked, url, str(file_info["md5"]))


def _pps_from_screener(url: str, current: pd.DataFrame | None) -> pd.DataFrame | str | None:
    """Port of ``.pps_from_screener()``: fetch directly from the Problematic Paper Screener."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir) / "tortured.csv"
        if _db_fetch(url, tmp) is None:
            return None
        md5 = _file_md5(tmp)
        if current is not None and current.attrs.get("source_md5") == md5:
            return "current"
        df = _pps_read_csv(tmp)
    return _pps_label(df, dt.date.today(), url, md5)


def _pps_refresh(force: bool = False) -> pd.DataFrame | str | None:
    """Port of ``.pps_refresh()``: look for a newer PPS list at most once a day."""
    stamp = user_data_dir() / "pps_checked.txt"
    if force:
        _db_stamp(stamp)
    elif not _db_check_due(stamp, get_option("metacheck.pps.check", 1), _pps_check):
        return None
    local_path = _pps_local_path()
    current: pd.DataFrame | None = None
    if not force and local_path.exists():
        try:
            current = _read_pps(local_path)
        except Exception:
            current = None
    for src in _pps_sources():
        try:
            kind = src.get("kind")
            if kind == "snapshot":
                got = _pps_from_snapshot(src["url"], current)
            elif kind == "screener":
                got = _pps_from_screener(src["url"], current)
            else:
                got = None
        except Exception:
            got = None
        if got is None:
            continue
        if isinstance(got, str):
            if got == "current":
                return "current"
            continue
        _write_pps(got, local_path)
        return got
    return None


# ---------------------------------------------------------------------------
# Public API: pps_tortured(), pps_date(), pps_update()
# ---------------------------------------------------------------------------


def pps_tortured() -> pd.DataFrame:
    """Tortured phrases from the Problematic Paper Screener (port of ``pps_tortured()``).

    Returns a DataFrame with columns ``fingerprint``, ``expected`` and
    ``n_papers`` (and ``attrs["date"]`` / ``attrs["source"]``). Downloads the
    list on first use into the user data directory from metacheck's daily
    snapshots (EOSC, then GitHub) or the Screener itself, and checks for updates
    at most once a day (option ``metacheck.pps.check``).
    """
    df = _pps_index().df
    out = df.copy(deep=False)
    out.attrs = dict(df.attrs)
    return out


def pps_date() -> dt.date | None:
    """Date the tortured phrases list in use was got from the PPS (port of ``pps_date()``)."""
    date: dt.date | None = pps_tortured().attrs.get("date")
    return date


def pps_update() -> Path:
    """Download the latest tortured phrases list now (port of ``pps_update()``).

    Tries metacheck's online snapshots first, then the Problematic Paper
    Screener itself. Saves the parsed table in the user data directory and
    returns its path.
    """
    import pandas as pd

    got = _pps_refresh(force=True)
    if not isinstance(got, pd.DataFrame):
        raise RuntimeError(
            "Could not download the tortured phrases from metacheck's copy "
            "(https://github.com/scienceverse/snapshots) or from the Problematic Paper "
            "Screener (https://dbrech.irit.fr/pls/apex/f?p=9999:5::::::)"
        )
    return _pps_local_path()


def _pps_read_csv(path: str | Path) -> pd.DataFrame:
    """Port of ``R/db-pps.R::.pps_read_csv()``: read and validate a PPS CSV dump."""
    import pandas as pd

    try:
        raw = pd.read_csv(
            path,
            dtype=str,
            keep_default_na=False,
            encoding="utf-8-sig",
            encoding_errors="replace",
        )
    except Exception:
        raw = pd.DataFrame()
    if not set(_CSV_COLS) <= set(raw.columns) or len(raw) == 0:
        raise ValueError("The downloaded file is not the list of tortured phrases; try again later")

    fps_raw = [str(v).strip() for v in raw[_CSV_COLS[0]].tolist()]
    exp_raw = [str(v).strip() for v in raw[_CSV_COLS[1]].tolist()]
    n_raw = raw[_CSV_COLS[2]].tolist()

    fps: list[str] = []
    exps: list[str] = []
    ns: list[int | None] = []
    for fp, exp, n_str in zip(fps_raw, exp_raw, n_raw, strict=True):
        if fp == "":
            continue
        digits = re.sub(r"[^0-9]", "", str(n_str))
        fps.append(fp)
        exps.append(exp)
        ns.append(int(digits) if digits else None)

    ok: list[bool] = []
    bad: list[str] = []
    for q in fps:
        try:
            _pps_parse(q)
            ok.append(True)
        except Exception:
            ok.append(False)
            bad.append(q)
    if bad:
        plural_s = "" if len(bad) == 1 else "s"
        warnings.warn(
            f"Left out {len(bad)} fingerprint{plural_s} that metacheck cannot read: "
            + "; ".join(bad),
            stacklevel=2,
        )

    kept_fps = [v for v, keep in zip(fps, ok, strict=True) if keep]
    kept_exps = [v for v, keep in zip(exps, ok, strict=True) if keep]
    kept_ns = [v for v, keep in zip(ns, ok, strict=True) if keep]

    return pd.DataFrame(
        {
            "fingerprint": pd.Series(kept_fps, dtype="string"),
            "expected": pd.Series(kept_exps, dtype="string"),
            "n_papers": pd.Series(kept_ns, dtype="Int64"),
        }
    )


# ---------------------------------------------------------------------------
# Tokenisation and Dimensions query parsing
# ---------------------------------------------------------------------------


def _pps_words(x: str | Sequence[Any]) -> list[list[str]]:
    """Port of ``R/db-pps.R::.pps_words()``: split text into tokens for matching.

    Lower-cases text and splits into runs of Unicode letters/digits while
    preserving punctuation boundaries that a phrase cannot cross (``,``, ``/``,
    ``(``, ``)``, ``|``; square brackets become parentheses; dashes with space
    next to them become ``|``; hyphens/dashes between words become ``-``).
    """
    rx = _rx()
    spaced_dash = rx["spaced_dash"]
    dash = rx["dash"]
    punct_pad = rx["punct_pad"]
    split_words = rx["split_words"]

    items: Sequence[Any] = [x] if isinstance(x, str) else x
    out: list[list[str]] = []
    for item in items:
        if is_missing(item):
            out.append([])
            continue
        s = str(item).lower()
        if not s:
            out.append([])
            continue
        s = spaced_dash.sub(" | ", s)
        s = dash.sub("-", s)
        s = s.replace("[", "(").replace("]", ")")
        s = punct_pad.sub(r" \1 ", s)
        out.append([w for w in split_words.split(s) if w])
    return out


def _pps_term_words(x: str | Sequence[Any]) -> list[list[str]]:
    """Port of ``R/db-pps.R::.pps_term_words()``: phrase words with hyphens as spaces."""
    return [[w for w in ws if w != "-"] for ws in _pps_words(x)]


def _pps_parse(query: str) -> pd.DataFrame:
    """Port of ``R/db-pps.R::.pps_parse()``: split a PPS fingerprint into terms.

    Returns a DataFrame with columns ``group``, ``term``, ``n_words`` and ``slop``.
    Group 1 is the tortured phrase itself; group 0 holds excluded (``NOT``) terms.
    """
    import pandas as pd

    rx = _rx()
    token_re = rx["token"]
    nonspace_re = rx["nonspace"]
    word_char_re = rx["word_char"]

    q = query.replace("\u201c", '"').replace("\u201d", '"').replace("\\", "")
    tokens = token_re.findall(q)
    rest = token_re.sub("", q)
    if nonspace_re.search(rest):
        raise ValueError(f"Cannot read the fingerprint {query}")

    group = 0
    in_brackets = False
    brackets_not = False
    next_not = False
    next_or = False

    groups: list[int] = []
    terms: list[str] = []
    n_words_list: list[int] = []
    slops: list[int | None] = []

    for tok in tokens:
        if tok == "AND":
            if in_brackets:
                raise ValueError(f"Cannot read AND inside brackets in {query}")
            continue
        if tok == "OR":
            if not in_brackets:
                next_or = True
            continue
        if tok == "NOT":
            next_not = True
            continue
        if tok == "(":
            if in_brackets:
                raise ValueError(f"Cannot read nested brackets in {query}")
            in_brackets = True
            brackets_not = next_not
            next_not = False
            if not brackets_not:
                group += 1
            continue
        if tok == ")":
            if not in_brackets:
                raise ValueError(f"Unbalanced brackets in {query}")
            in_brackets = False
            continue

        slop: int | None = None
        m = _SLOP_RE.search(tok)
        if m:
            slop = int(m.group(1))
            tok = tok[: m.start()]
        words = _pps_term_words(tok.replace('"', ""))[0]
        if not any(word_char_re.search(w) for w in words):
            raise ValueError(f"Empty term in {query}")

        if in_brackets:
            g = 0 if brackets_not else group
        elif next_not:
            g = 0
        elif next_or and group > 0:
            g = group
        else:
            group += 1
            g = group
        next_not = False
        next_or = False

        groups.append(g)
        terms.append(" ".join(words))
        n_words_list.append(len(words))
        slops.append(slop)

    if in_brackets:
        raise ValueError(f"Unbalanced brackets in {query}")
    if group == 0:
        raise ValueError(f"No term to search for in {query}")

    return pd.DataFrame(
        {
            "group": pd.Series(groups, dtype="Int64"),
            "term": pd.Series(terms, dtype="string"),
            "n_words": pd.Series(n_words_list, dtype="Int64"),
            "slop": pd.Series(slops, dtype="Int64"),
        }
    )


def _build_lookup(terms: pd.DataFrame) -> _PPSLookup:
    """Precompute lookup tables from parsed *terms* for fast per-paper matching."""
    keys_mut: dict[int, set[str]] = {}
    first_mut: dict[int, set[str]] = {}
    pos_groups: dict[int, set[int]] = {}
    prox_seen: dict[tuple[str, int], tuple[str, tuple[str, ...], int]] = {}
    terms_by_key: dict[tuple[str, int | None], list[tuple[int, int]]] = {}
    g1_terms: dict[int, list[tuple[str, int | None]]] = {}

    for group_v, term_v, n_words_v, slop_v, fp_id_v in zip(
        terms["group"].tolist(),
        terms["term"].tolist(),
        terms["n_words"].tolist(),
        terms["slop"].tolist(),
        terms["fp_id"].tolist(),
        strict=True,
    ):
        g = int(group_v)
        t = str(term_v)
        nw = int(n_words_v)
        slop = None if is_missing(slop_v) else int(slop_v)
        fp_id = int(fp_id_v)

        if slop is None:
            keys_mut.setdefault(nw, set()).add(t)
            first_mut.setdefault(nw, set()).add(t.split(" ", 1)[0])
        else:
            pkey = (t, slop)
            if pkey not in prox_seen:
                w = tuple(tk for tk in t.split(" ") if tk not in _PUNCT)
                prox_seen[pkey] = (t, w, slop)

        if g > 0:
            pos_groups.setdefault(fp_id, set()).add(g)
        tkey = (t, slop)
        terms_by_key.setdefault(tkey, []).append((fp_id, g))
        if g == 1:
            g1_terms.setdefault(fp_id, []).append(tkey)

    return _PPSLookup(
        keys={nw: frozenset(s) for nw, s in keys_mut.items()},
        first={nw: frozenset(s) for nw, s in first_mut.items()},
        n_groups={fp_id: len(gs) for fp_id, gs in pos_groups.items()},
        prox=tuple(prox_seen.values()),
        terms_by_key=terms_by_key,
        g1_terms=g1_terms,
    )


def _pps_index() -> _PPSIndex:
    """Port of ``R/db-pps.R::.pps_index()``: load and index the cached PPS list.

    Downloads the list with :func:`pps_update` on first use. Re-reads whenever
    the cached file's path, mtime or size changes.
    """
    global _CACHE_SIG, _CACHE_VAL
    import pandas as pd

    path = _pps_path()
    if not path.exists():
        message(
            "Downloading the list of tortured phrases of the Problematic "
            "Paper Screener (only the first time)"
        )
        pps_update()
    else:
        _pps_refresh()

    st = path.stat()
    sig = (str(path.resolve()), st.st_mtime_ns, st.st_size)
    with _CACHE_LOCK:
        if sig == _CACHE_SIG and _CACHE_VAL is not None:
            return _CACHE_VAL

    df = _read_pps(path)
    if not set(_DB_COLS) <= set(df.columns):
        raise ValueError(
            f"The list of tortured phrases in {path} is not complete; "
            "download it again with pps_update()"
        )

    rx = _rx()
    word_char_re = rx["word_char"]

    fps = df["fingerprint"].tolist()
    plain_idx: list[int] = []
    plain_raw: list[str] = []
    other_idx: list[int] = []
    for i, fp in enumerate(fps):
        s = "" if is_missing(fp) else str(fp)
        if _PLAIN_QUOTE_RE.match(s):
            plain_idx.append(i)
            plain_raw.append(s.replace("\\", "").replace('"', ""))
        else:
            other_idx.append(i)

    groups: list[int] = []
    term_strs: list[str] = []
    n_words_list: list[int] = []
    slops: list[int | None] = []
    fp_ids: list[int] = []

    if plain_raw:
        plain_words = _pps_term_words(plain_raw)
        for i, ws in zip(plain_idx, plain_words, strict=True):
            if any(word_char_re.search(w) for w in ws):
                groups.append(1)
                term_strs.append(" ".join(ws))
                n_words_list.append(len(ws))
                slops.append(None)
                fp_ids.append(i + 1)

    for i in other_idx:
        s = "" if is_missing(fps[i]) else str(fps[i])
        try:
            parsed = _pps_parse(s)
        except ValueError:
            parsed = None
        if parsed is not None and len(parsed):
            for g, t, nw, sl in zip(
                parsed["group"].tolist(),
                parsed["term"].tolist(),
                parsed["n_words"].tolist(),
                parsed["slop"].tolist(),
                strict=True,
            ):
                groups.append(int(g))
                term_strs.append(str(t))
                n_words_list.append(int(nw))
                slops.append(None if is_missing(sl) else int(sl))
                fp_ids.append(i + 1)

    order = sorted(range(len(fp_ids)), key=lambda k: (fp_ids[k], groups[k]))
    terms = pd.DataFrame(
        {
            "group": pd.Series([groups[k] for k in order], dtype="Int64"),
            "term": pd.Series([term_strs[k] for k in order], dtype="string"),
            "n_words": pd.Series([n_words_list[k] for k in order], dtype="Int64"),
            "slop": pd.Series([slops[k] for k in order], dtype="Int64"),
            "fp_id": pd.Series([fp_ids[k] for k in order], dtype="Int64"),
        }
    )
    lookup = _build_lookup(terms)
    result = _PPSIndex(df=df, terms=terms, lookup=lookup)
    with _CACHE_LOCK:
        _CACHE_SIG = sig
        _CACHE_VAL = result
    return result


# ---------------------------------------------------------------------------
# Matching sentences against parsed fingerprints
# ---------------------------------------------------------------------------


def _min_span(pos_lists: list[list[int]]) -> int:
    """Minimum span ``max(p) - min(p) + 1`` choosing one index from each sorted list."""
    heap: list[tuple[int, int, int]] = []
    current_max = -1
    for k, plist in enumerate(pos_lists):
        v = plist[0]
        if v > current_max:
            current_max = v
        heap.append((v, k, 0))
    heapq.heapify(heap)
    best = current_max - heap[0][0] + 1
    while True:
        lo, k, j = heapq.heappop(heap)
        span = current_max - lo + 1
        if span < best:
            best = span
        nxt = j + 1
        if nxt >= len(pos_lists[k]):
            break
        v = pos_lists[k][nxt]
        if v > current_max:
            current_max = v
        heapq.heappush(heap, (v, k, nxt))
    return best


def _pps_match_paper(
    words: Sequence[list[str]],
    rows: Sequence[int],
    terms: pd.DataFrame,
    part_row: Sequence[int],
    lookup: _PPSLookup | None = None,
) -> pd.DataFrame | None:
    """Port of ``R/db-pps.R::.pps_match_paper()``: matches of one paper's sentence parts."""
    import pandas as pd

    if lookup is None:
        lookup = _build_lookup(terms)

    # Flatten sentence parts while removing hyphens and recording whether each token
    # was hyphenated to the preceding token in the same part.
    tok: list[str] = []
    sid: list[int] = []
    joined: list[bool] = []
    prev_was_hy = False
    prev_sid = -1
    for part_idx, part_words in zip(rows, words, strict=True):
        for w in part_words:
            same = part_idx == prev_sid
            if w == "-":
                prev_was_hy = True
                prev_sid = part_idx
            else:
                tok.append(w)
                sid.append(part_idx)
                joined.append(prev_was_hy and same)
                prev_was_hy = False
                prev_sid = part_idx

    nt = len(tok)
    if nt == 0:
        return None

    found_by_key: dict[tuple[str, int | None], set[int]] = {}

    # Exact phrases: runs of n tokens within one sentence part, not hyphenated outside.
    for n, key_set in lookup.keys.items():
        if n > nt:
            continue
        first_set = lookup.first[n]
        limit = nt - n + 1
        for start in range(limit):
            w0 = tok[start]
            if w0 not in first_set:
                continue
            s0 = sid[start]
            if sid[start + n - 1] != s0 or joined[start]:
                continue
            after = start + n
            if after < nt and joined[after] and sid[after] == s0:
                continue
            gram = w0 if n == 1 else " ".join(tok[start : start + n])
            if gram in key_set:
                found_by_key.setdefault((gram, None), set()).add(s0)

    # Proximity (slop) phrases: all words in one sentence part, punctuation ignored.
    if lookup.prox:
        part_wtoks: dict[int, list[str]] = {}
        word_parts: dict[str, set[int]] = {}
        for t_i, s_i in zip(tok, sid, strict=True):
            if t_i not in _PUNCT:
                part_wtoks.setdefault(s_i, []).append(t_i)
                word_parts.setdefault(t_i, set()).add(s_i)

        for term_str, w_words, slop in lookup.prox:
            if not w_words:
                continue
            cand: set[int] | None = None
            for w in w_words:
                parts_with_w = word_parts.get(w)
                if not parts_with_w:
                    cand = None
                    break
                cand = set(parts_with_w) if cand is None else (cand & parts_with_w)
                if not cand:
                    break
            if not cand:
                continue
            max_span = len(w_words) + slop
            for r in cand:
                st = part_wtoks[r]
                pos_lists = [[idx for idx, tk in enumerate(st) if tk == w] for w in w_words]
                if _min_span(pos_lists) <= max_span:
                    found_by_key.setdefault((term_str, slop), set()).add(r)

    if not found_by_key:
        return None

    # Apply paper-level AND, OR and NOT.
    got_groups: dict[int, set[int]] = {}
    excluded: set[int] = set()
    for tkey in found_by_key:
        for fp_id, g in lookup.terms_by_key.get(tkey, ()):
            if g == 0:
                excluded.add(fp_id)
            else:
                got_groups.setdefault(fp_id, set()).add(g)

    matched = [
        fp_id
        for fp_id, gs in got_groups.items()
        if fp_id not in excluded and len(gs) == lookup.n_groups[fp_id]
    ]
    if not matched:
        return None

    # Group 1 sentences (1-based rows of the input sentences table).
    out_set: set[tuple[int, str, int]] = set()
    for fp_id in matched:
        for tkey in lookup.g1_terms.get(fp_id, ()):
            part_indices = found_by_key.get(tkey)
            if not part_indices:
                continue
            term_str = tkey[0]
            for part_idx in part_indices:
                out_set.add((fp_id, term_str, part_row[part_idx]))

    if not out_set:
        return None

    ordered = sorted(out_set, key=lambda rec: (rec[2], rec[0], rec[1]))
    return pd.DataFrame(
        {
            "fp_id": pd.Series([r[0] for r in ordered], dtype="Int64"),
            "term": pd.Series([r[1] for r in ordered], dtype="string"),
            "row": pd.Series([r[2] for r in ordered], dtype="Int64"),
        }
    )


def _pps_match(
    sentences: pd.DataFrame,
    terms: pd.DataFrame | None,
    *,
    _lookup: _PPSLookup | None = None,
) -> pd.DataFrame:
    """Port of ``R/db-pps.R::.pps_match()``: find PPS fingerprints in sentences.

    Returns a DataFrame with columns ``fp_id``, ``term`` and ``row`` (1-based
    indices into the fingerprint list and *sentences*, matching R).
    """
    import pandas as pd

    none = pd.DataFrame(
        {
            "fp_id": pd.Series([], dtype="Int64"),
            "term": pd.Series([], dtype="string"),
            "row": pd.Series([], dtype="Int64"),
        }
    )
    if len(sentences) == 0 or terms is None or len(terms) == 0:
        return none

    sent_split = _rx()["sent_split"]
    part_texts: list[str] = []
    part_row: list[int] = []
    paper_of_part: list[str] = []

    pids = sentences["paper_id"].tolist()
    texts = sentences["text"].tolist()
    for row_1based, (pid, txt) in enumerate(zip(pids, texts, strict=True), start=1):
        if is_missing(txt):
            continue
        s = str(txt)
        if not s:
            continue
        pid_str = "" if is_missing(pid) else str(pid)
        for seg in sent_split.split(s):
            part_texts.append(seg)
            part_row.append(row_1based)
            paper_of_part.append(pid_str)

    if not part_texts:
        return none

    words = _pps_words(part_texts)
    lookup = _lookup if _lookup is not None else _build_lookup(terms)

    by_paper: dict[str, list[int]] = {}
    for idx, pid_str in enumerate(paper_of_part):
        by_paper.setdefault(pid_str, []).append(idx)

    hits: list[pd.DataFrame] = []
    for pid_str in sorted(by_paper, key=r_sort_key):
        indices = by_paper[pid_str]
        part_hits = _pps_match_paper(
            [words[i] for i in indices],
            indices,
            terms,
            part_row,
            lookup,
        )
        if part_hits is not None and len(part_hits):
            hits.append(part_hits)

    if not hits:
        return none
    return pd.concat(hits, ignore_index=True)


@overload
def _pps_as_written(term: str, text: str) -> str: ...


@overload
def _pps_as_written(term: Sequence[str], text: Sequence[Any]) -> list[str]: ...


def _pps_as_written(term: str | Sequence[str], text: str | Sequence[Any]) -> str | list[str]:
    """Port of ``R/db-pps.R::.pps_as_written()``: recover a matched phrase as written in text."""
    import regex

    word_char_re = _rx()["word_char"]
    scalar = isinstance(term, str) and isinstance(text, str)
    term_seq = [term] if isinstance(term, str) else list(term)
    text_seq = [text] if isinstance(text, str) else list(text)

    out: list[str] = []
    for t_raw, txt_raw in zip(term_seq, text_seq, strict=True):
        t = str(t_raw)
        as_listed = _AS_LISTED_SPACE_PUNCT_RE.sub(r"\1", t)
        as_listed = as_listed.replace("( ", "(").replace(" / ", "/")
        tok = t.split(" ")
        w = [i for i, tk in enumerate(tok) if word_char_re.search(tk)]
        if not w or is_missing(txt_raw):
            out.append(as_listed)
            continue
        parts = [regex.escape(tok[w[0]])]
        for k in range(1, len(w)):
            gap = r"[^\p{L}\p{N}]+" if (w[k] - w[k - 1] > 1) else r"[^\p{L}\p{N},/()\[\]|]+"
            parts.append(gap)
            parts.append(regex.escape(tok[w[k]]))
        end = r"(?:\s*[)\]])?" if tok[-1] == ")" else ""
        pattern = rf"(?i)(?<![\p{{L}}\p{{N}}]){''.join(parts)}{end}(?![\p{{L}}\p{{N}}])"
        m = regex.search(pattern, str(txt_raw))
        out.append(m.group(0) if m is not None else as_listed)

    if scalar:
        return out[0]
    return out
