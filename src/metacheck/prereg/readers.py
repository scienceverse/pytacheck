"""Shared reader engine and snapshot loader for study registries (port of ``R/prereg-readers.R``).

Each registry reader (``ctgov_info()``, ``prospero_info()``, ``isrctn_info()``, ...)
hands its registry-specific steps to :func:`_prereg_read`, which handles
deduplication, session caching, optional on-disk caching, local ``.rds``
snapshots, online Parquet snapshots (EOSC -> GitHub failover), batching,
courtesy waits, error rows, and table-join preservation.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import math
import threading
from collections.abc import Callable, Mapping, Sequence
from importlib import resources
from pathlib import Path
from typing import Any, Literal, cast

import pandas as pd
import regex

from metacheck import _json
from metacheck._r.frames import bind_rows
from metacheck._values import is_missing
from metacheck.archives._memo import session_memo
from metacheck.archives.info_cache import _repo_info_cache_get, _repo_info_cache_put
from metacheck.db.online import _db_snapshot_bases
from metacheck.utils import get_option

__all__ = [
    "_PREREG_SNAPSHOT_URL",
    "_json_path",
    "_prereg_fields_row",
    "_prereg_first_number",
    "_prereg_get",
    "_prereg_get_html",
    "_prereg_html_value",
    "_prereg_inline_history",
    "_prereg_read",
    "_prereg_readers",
    "_prereg_record_row",
    "_prereg_registry_fields",
    "_prereg_session_clear",
    "_prereg_session_env",
    "_prereg_snapshot",
    "_prereg_snapshot_changes",
    "_prereg_snapshot_crosswalk",
    "_prereg_snapshot_file",
    "_prereg_snapshot_get",
    "_prereg_snapshot_manifest",
    "_prereg_snapshot_online",
    "_prereg_snapshot_part",
    "_prereg_snapshot_table",
    "_prereg_timing",
]

_PREREG_SNAPSHOT_URL = "https://raw.githubusercontent.com/scienceverse/snapshots/data"
_PREREG_USER_AGENT = "metacheck (https://www.scienceverse.org/metacheck/)"

#: Records read this session, one dict per registry (R: ``.prereg_session``).
_PREREG_SESSION: dict[str, dict[Any, Any]] = session_memo()

#: Fields table read once per session (R: ``.prereg_fields_cache``).
_PREREG_FIELDS_CACHE: dict[str, pd.DataFrame] = {}

_SNAPSHOT_LOCK = threading.Lock()
_SNAPSHOT_INIT_LOCKS: dict[tuple[str, ...], threading.Lock] = {}
_SNAPSHOT_PART_LOCKS: dict[tuple[tuple[str, ...], str], threading.Lock] = {}

_UNSET = object()

_HTML_EMPTY_PLACEHOLDERS = frozenset({"no entry", "/", "n/a", "na", "-", "keine angabe"})

_ARTICLE_AN_RE = regex.compile(r"^([AIO]|E(?!U)|U(?![A-Z]))")
_INLINE_HIST_TEST_RE = regex.compile(r"(?i)(^|\n)\s*(Current|Previous|Original)\b[^:\n]{0,80}:")
_INLINE_HIST_SPLIT_RE = regex.compile(r"\n?\s*_{3,}\s*\n?")
_INLINE_HIST_STRIP_RE = regex.compile(r"(?is)^\s*(Current|Previous|Original)\b[^:\n]{0,80}:\s*")


def _prereg_readers() -> dict[str, dict[str, Callable[..., Any]]]:
    """Port of ``R/prereg-readers.R::.prereg_readers()``."""
    from metacheck.prereg.aea import _prereg_aea_report, aea_info
    from metacheck.prereg.asr import _prereg_asr_report, asr_info
    from metacheck.prereg.ctgov import _prereg_ctgov_report, ctgov_info
    from metacheck.prereg.ctis import _prereg_ctis_report, ctis_info
    from metacheck.prereg.drks import _prereg_drks_report, drks_info
    from metacheck.prereg.euctr import _prereg_euctr_report, euctr_info
    from metacheck.prereg.ictrp import _prereg_ictrp_report, ictrp_info
    from metacheck.prereg.inplasy import _prereg_inplasy_report, inplasy_info
    from metacheck.prereg.isrctn import _prereg_isrctn_report, isrctn_info
    from metacheck.prereg.pcte import _prereg_pcte_report, pcte_info
    from metacheck.prereg.prospero import _prereg_prospero_report, prospero_info

    return {
        "ctgov": {"info": ctgov_info, "report": _prereg_ctgov_report},
        "prospero": {"info": prospero_info, "report": _prereg_prospero_report},
        "isrctn": {"info": isrctn_info, "report": _prereg_isrctn_report},
        "ctis": {"info": ctis_info, "report": _prereg_ctis_report},
        "euctr": {"info": euctr_info, "report": _prereg_euctr_report},
        "aea": {"info": aea_info, "report": _prereg_aea_report},
        "pcte": {"info": pcte_info, "report": _prereg_pcte_report},
        "asr": {"info": asr_info, "report": _prereg_asr_report},
        "drks": {"info": drks_info, "report": _prereg_drks_report},
        "inplasy": {"info": inplasy_info, "report": _prereg_inplasy_report},
        "ictrp": {"info": ictrp_info, "report": _prereg_ictrp_report},
    }


def _prereg_session_clear() -> None:
    """Port of ``R/prereg-readers.R::.prereg_session_clear()``."""
    _PREREG_SESSION.clear()


def _snapshot_partition(
    bases: Sequence[str] | None = None,
) -> tuple[tuple[str, ...], dict[str, Any]]:
    """Return ``(bases_key, partition_dict)`` isolated per snapshot source list."""
    bases_list = list(_db_snapshot_bases()) if bases is None else list(bases)
    bases_key = tuple(bases_list)
    with _SNAPSHOT_LOCK:
        all_parts = _PREREG_SESSION.get("snapshots_online")
        if not isinstance(all_parts, dict):
            all_parts = {}
            _PREREG_SESSION["snapshots_online"] = all_parts
        part = all_parts.get(bases_key)
        if not isinstance(part, dict):
            part = {"bases": bases_list}
            all_parts[bases_key] = part
        return bases_key, part


def _prereg_session_env(registry: str) -> dict[str, Any]:
    """Port of ``R/prereg-readers.R::.prereg_session_env()``."""
    if registry == "snapshots_online":
        return _snapshot_partition()[1]
    with _SNAPSHOT_LOCK:
        env = _PREREG_SESSION.get(registry)
        if env is None:
            env = {}
            _PREREG_SESSION[registry] = env
        return env


def _prereg_registry_fields(registry: str | None = None) -> pd.DataFrame:
    """Port of ``R/prereg-ctgov.R::.prereg_registry_fields()``."""
    if "table" not in _PREREG_FIELDS_CACHE:
        raw = (
            resources.files("metacheck.resources")
            .joinpath("data/prereg_registry_fields.tsv")
            .read_text("utf-8")
        )
        tbl = pd.read_csv(
            io.StringIO(raw),
            sep="\t",
            dtype="string",
            quoting=csv.QUOTE_NONE,
            keep_default_na=False,
            na_values=[""],
        )
        _PREREG_FIELDS_CACHE["table"] = tbl
    tbl = _PREREG_FIELDS_CACHE["table"]
    if registry is None:
        return tbl
    return tbl.loc[tbl["registry"] == registry].reset_index(drop=True)


def _flatten_json_values(obj: Any, out: list[Any]) -> None:
    if obj is None:
        return
    if isinstance(obj, list):
        for item in obj:
            _flatten_json_values(item, out)
    elif isinstance(obj, Mapping):
        for item in obj.values():
            _flatten_json_values(item, out)
    else:
        out.append(obj)


def _json_path(x: Any, path: str) -> list[Any]:
    """Port of ``R/prereg-ctgov.R::.json_path()``.

    Names joined by ``.``, with ``[]`` after a name that holds a list whose
    every element is walked. Returns a flat list of scalar values (empty when
    no value exists at *path*).
    """
    vals: list[Any] = [x]
    for p in path.split("."):
        each = p.endswith("[]")
        key = p[:-2] if each else p
        nxt: list[Any] = []
        for v in vals:
            y = v.get(key) if isinstance(v, Mapping) else None
            if y is None:
                continue
            if each:
                if isinstance(y, list):
                    nxt.extend(y)
                else:
                    nxt.append(y)
            else:
                nxt.append(y)
        vals = nxt
    out: list[Any] = []
    _flatten_json_values(vals, out)
    return out


def _as_logical_scalar(v: Any) -> bool | None:
    if isinstance(v, bool):
        return v
    if isinstance(v, int | float) and not isinstance(v, bool):
        if isinstance(v, float) and math.isnan(v):
            return None
        return bool(v)
    if isinstance(v, str):
        s = v.strip().upper()
        if s in ("TRUE", "T", "1"):
            return True
        if s in ("FALSE", "F", "0"):
            return False
    return None


def _prereg_first_number(x: Any) -> int | None:
    """Port of ``R/prereg-readers.R::.prereg_first_number()``."""
    if is_missing(x) or x is None:
        return None
    if isinstance(x, bool):
        return None
    if isinstance(x, int):
        return x if -(2**31) < x <= 2147483647 else None
    s = regex.sub(r"(?<=[0-9])[,.](?=[0-9]{3}\b)", "", str(x))
    m = regex.search(r"[0-9]+", s)
    if m is None:
        return None
    val = int(m.group(0))
    return val if val <= 2147483647 else None


def _prereg_fields_row(fields: pd.DataFrame, value: Callable[[str], Sequence[Any]]) -> pd.DataFrame:
    """Port of ``R/prereg-readers.R::.prereg_fields_row()``."""
    valid = fields.loc[fields["path"].notna()].reset_index(drop=True)
    cols: dict[str, pd.Series] = {}
    for path_v, field_v, type_v in zip(
        valid["path"].tolist(), valid["field"].tolist(), valid["type"].tolist(), strict=True
    ):
        raw = value(str(path_v))
        vals = [v for v in raw if v is not None and not is_missing(v) and str(v).strip() != ""]
        fname = str(field_v)
        ftype = str(type_v)
        if ftype == "integer":
            cols[fname] = pd.Series(
                [_prereg_first_number(vals[0]) if vals else None], dtype="Int64"
            )
        elif ftype == "logical":
            cols[fname] = pd.Series(
                [_as_logical_scalar(vals[0]) if vals else None], dtype="boolean"
            )
        else:
            joined = "\n".join(str(v).strip() for v in vals) if vals else None
            cols[fname] = pd.Series([joined], dtype="string")
    return pd.DataFrame(cols)


def _prereg_record_row(record: Any, fields: pd.DataFrame) -> pd.DataFrame:
    """Port of ``R/prereg-ctgov.R::.prereg_record_row()``."""
    return _prereg_fields_row(fields, lambda path: _json_path(record, path))


def _ctgov_date_one(x: Any) -> dt.date | None:
    if is_missing(x) or x is None:
        return None
    s = str(x)
    if regex.fullmatch(r"\d{4}-\d{2}", s):
        s = s + "-01"
    if len(s) < 10:
        return None
    try:
        return dt.date.fromisoformat(s[:10])
    except ValueError:
        return None


def _ctgov_date(x: Any) -> Any:
    """Port of ``R/prereg-ctgov.R::.ctgov_date()``."""
    if isinstance(x, str) or x is None or not isinstance(x, Sequence | pd.Series):
        return _ctgov_date_one(x)
    return [_ctgov_date_one(v) for v in x]


def _ctgov_prospective_one(registered: Any, start: Any) -> bool | None:
    reg = _ctgov_date_one(registered)
    st = _ctgov_date_one(start)
    if reg is None or st is None:
        return None
    start_s = "" if is_missing(start) or start is None else str(start)
    if regex.fullmatch(r"\d{4}-\d{2}", start_s) and reg.strftime("%Y-%m") == start_s[:7]:
        return None
    return reg <= st


def _ctgov_prospective(registered: Any, start: Any) -> Any:
    """Port of ``R/prereg-ctgov.R::.ctgov_prospective()``."""
    r_seq = isinstance(registered, Sequence | pd.Series) and not isinstance(registered, str | bytes)
    s_seq = isinstance(start, Sequence | pd.Series) and not isinstance(start, str | bytes)
    if not r_seq and not s_seq:
        return _ctgov_prospective_one(registered, start)
    r_list = list(registered) if r_seq else [registered]
    s_list = list(start) if s_seq else [start]
    n = max(len(r_list), len(s_list))
    if n == 0:
        return []
    if len(r_list) == 1:
        r_list = r_list * n
    if len(s_list) == 1:
        s_list = s_list * n
    return [_ctgov_prospective_one(a, b) for a, b in zip(r_list, s_list, strict=True)]


def _prereg_timing(
    row: pd.DataFrame,
    registered: Any = _UNSET,
    start: Any = _UNSET,
) -> pd.DataFrame:
    """Port of ``R/prereg-readers.R::.prereg_timing()``."""
    row = row.copy()
    if registered is _UNSET:
        reg_val = (
            row["date_registered"].iloc[0]
            if "date_registered" in row.columns and len(row)
            else None
        )
    else:
        reg_val = registered
    if start is _UNSET:
        start_val = row["date_start"].iloc[0] if "date_start" in row.columns and len(row) else None
    else:
        start_val = start

    prosp = _ctgov_prospective_one(reg_val, start_val)
    d_reg = _ctgov_date_one(reg_val)
    d_start = _ctgov_date_one(start_val)
    days = (d_reg - d_start).days if (d_reg is not None and d_start is not None) else None

    row["registered_prospectively"] = pd.Series([prosp], dtype="boolean", index=row.index)
    row["days_registered_after_start"] = pd.Series([days], dtype="Int64", index=row.index)
    return row


def _prereg_get(
    url: str,
    name: str,
    accept: str = "application/json",
    headers: Mapping[str, str] | None = None,
    quick: bool = False,
) -> Any:
    """Port of ``R/prereg-readers.R::.prereg_get()``: response or error message string."""
    import httpx

    from metacheck import http

    hdrs = {"Accept": accept, "User-Agent": _PREREG_USER_AGENT}
    if headers:
        hdrs.update(headers)
    try:
        if quick:
            resp = http.request(
                "GET",
                url,
                headers=hdrs,
                max_tries=1,
                retry_on_failure=False,
                cache=False,
                timeout=httpx.Timeout(60.0, connect=5.0),
            )
        else:
            resp = http.request(
                "GET",
                url,
                headers=hdrs,
                max_tries=5,
                retry_on_failure=True,
                cache=False,
            )
    except Exception as exc:
        return f"{name} could not be reached: {exc}"
    if resp is None:
        return f"{name} could not be reached: request failed"
    if resp.status_code == 404:
        return f"not found on {name}"
    if resp.status_code != 200:
        return f"{name} answered with status {resp.status_code}"
    return resp


def _prereg_inline_history(x: Any) -> dict[str, Any]:
    """Port of ``R/prereg-readers.R::.prereg_inline_history()``."""
    if is_missing(x) or x is None:
        return {"current": None, "registered": None, "changed": False}
    s = str(x)
    if _INLINE_HIST_TEST_RE.search(s) is None:
        return {"current": s, "registered": s, "changed": False}
    blocks = [b.strip() for b in _INLINE_HIST_SPLIT_RE.split(s)]
    blocks = [b for b in blocks if b]
    if not blocks:
        return {"current": s, "registered": s, "changed": False}

    def strip_label(b: str) -> str:
        return _INLINE_HIST_STRIP_RE.sub("", b, count=1).strip()

    return {
        "current": strip_label(blocks[0]),
        "registered": strip_label(blocks[-1]),
        "changed": len(blocks) > 1,
    }


def _prereg_html_value(doc: Any, path: str) -> list[str]:
    """Port of ``R/prereg-readers.R::.prereg_html_value()``."""
    if doc is None:
        return []
    nodes = doc.xpath(path)
    out: list[str] = []
    for node in nodes:
        txt = node if isinstance(node, str) else "".join(node.itertext())
        txt = txt.replace("\r", "").strip()
        if txt and txt.lower() not in _HTML_EMPTY_PLACEHOLDERS:
            out.append(txt)
    return out


def _prereg_get_html(url: str, name: str) -> Any:
    """Port of ``R/prereg-readers.R::.prereg_get_html()``."""
    resp = _prereg_get(url, name, accept="text/html")
    if isinstance(resp, str):
        return resp
    from lxml import html as lxml_html

    raw = resp.content
    if not raw or not raw.strip():
        return f"{name}'s page could not be read"
    try:
        parser = lxml_html.HTMLParser(encoding="utf-8")
        return lxml_html.fromstring(raw, parser=parser)
    except Exception:
        return f"{name}'s page could not be read"


def _apply_key_fn(key: Callable[..., Any] | None, values: Sequence[Any]) -> list[str | None]:
    if key is None:
        return [None if is_missing(v) else str(v) for v in values]
    res = key(list(values))
    return [None if is_missing(v) else str(v) for v in res]


def _read_rds_frame(path: Path) -> pd.DataFrame | None:
    from metacheck.datacheck._files_rdata import r_frame_to_pandas, read_rds

    try:
        obj = read_rds(path)
        if obj is None or "data.frame" not in getattr(obj, "classes", []):
            return None
        return r_frame_to_pandas(obj)
    except Exception:
        return None


def _prereg_snapshot(registry: str, key: Callable[..., Any] | None) -> pd.DataFrame | None:
    """Port of ``R/prereg-readers.R::.prereg_snapshot()``."""
    snap_dir = get_option("metacheck.snapshot.dir")
    if snap_dir is None or not isinstance(snap_dir, str | Path) or not str(snap_dir):
        return None
    path = Path(snap_dir).expanduser() / registry / f"{registry}.rds"
    if not path.is_file():
        return None
    env = _prereg_session_env("snapshots")
    path_str = str(path)
    if env.get(f"{registry}_path") != path_str:
        snap = _read_rds_frame(path)
        if snap is None or "id" not in snap.columns:
            return None
        snap = snap.copy()
        snap["key"] = pd.Series(_apply_key_fn(key, snap["id"].tolist()), dtype="string")
        snap = (
            snap.loc[snap["key"].notna()]
            .drop_duplicates(subset=["key"], keep="first")
            .reset_index(drop=True)
        )
        env[registry] = snap
        env[f"{registry}_path"] = path_str
    val = env.get(registry)
    return val if isinstance(val, pd.DataFrame) and "key" in val.columns else None


def _has_pyarrow() -> bool:
    try:
        import pyarrow.parquet  # type: ignore[import-not-found, import-untyped]  # noqa: F401

        return True
    except ImportError:
        return False


def _prereg_snapshot_file(base: str, rel: str, quick: bool = False) -> bytes | None:
    """Port of ``R/prereg-readers.R::.prereg_snapshot_file()``."""
    if not regex.match(r"^https?://", base):
        path = Path(base).expanduser() / rel
        if not path.is_file():
            return None
        try:
            return path.read_bytes()
        except OSError:
            return None
    resp = _prereg_get(f"{base}/{rel}", "the snapshot", accept="*/*", quick=quick)
    if isinstance(resp, str):
        return None
    return bytes(resp.content)


def _prereg_snapshot_manifest(
    _bases: Sequence[str] | None = None,
) -> dict[str, Any] | None:
    """Port of ``R/prereg-readers.R::.prereg_snapshot_manifest()``."""
    bases = list(_db_snapshot_bases()) if _bases is None else list(_bases)
    if not bases:
        return None
    if not _has_pyarrow():
        return None
    bases_key, env = _snapshot_partition(bases)
    with _SNAPSHOT_LOCK:
        if "manifest" in env:
            man_cached = env["manifest"]
            return man_cached if isinstance(man_cached, dict) else None
        init_lock = _SNAPSHOT_INIT_LOCKS.setdefault(bases_key, threading.Lock())
    with init_lock:
        with _SNAPSHOT_LOCK:
            if "manifest" in env:
                man_cached = env["manifest"]
                return man_cached if isinstance(man_cached, dict) else None
        found_man: dict[str, Any] | Literal[False] = False
        found_base: str | None = None
        found_others: list[str] = []
        for i, base in enumerate(bases):
            got = _prereg_snapshot_file(base, "registries/manifest.json", quick=True)
            man: Any = None
            if got is not None:
                try:
                    man = _json.loads(got)
                except Exception:
                    man = None
            if isinstance(man, dict):
                found_man = man
                found_base = base
                found_others = list(bases[i + 1 :])
                break
        with _SNAPSHOT_LOCK:
            env["bases"] = list(bases)
            env["manifest"] = found_man
            if found_base is not None:
                env["base"] = found_base
                env["others"] = found_others
        return found_man if isinstance(found_man, dict) else None


def _prereg_snapshot_get(
    rel: str,
    _bases: Sequence[str] | None = None,
) -> bytes | None:
    """Port of ``R/prereg-readers.R::.prereg_snapshot_get()``."""
    _, env = _snapshot_partition(_bases)
    with _SNAPSHOT_LOCK:
        base = env.get("base")
        others = list(env.get("others") or [])
    if base is None:
        return None
    got = _prereg_snapshot_file(base, rel)
    if got is not None:
        return got
    for other in others:
        got = _prereg_snapshot_file(other, rel)
        if got is not None:
            with _SNAPSHOT_LOCK:
                if env.get("base") == base:
                    env["others"] = [o for o in others if o != other] + [base]
                    env["base"] = other
            return got
    return None


def _read_parquet_bytes(
    raw: bytes, file_columns: Sequence[str] | None = None
) -> pd.DataFrame | None:
    import pyarrow.parquet as pq  # type: ignore[import-not-found, import-untyped]

    try:
        buf = io.BytesIO(raw)
        if file_columns is None:
            return cast(pd.DataFrame, pq.read_table(buf).to_pandas())
        pf = pq.ParquetFile(buf)
        want = {"id", *file_columns}
        cols = [name for name in pf.schema_arrow.names if name in want]
        if not cols:
            return pd.DataFrame()
        return cast(pd.DataFrame, pf.read(columns=cols).to_pandas())
    except Exception:
        return None


def _prereg_snapshot_part(
    rel: str,
    key: Callable[..., Any] | None = None,
    file_columns: Sequence[str] | None = None,
    _bases: Sequence[str] | None = None,
) -> pd.DataFrame | None:
    """Port of ``R/prereg-readers.R::.prereg_snapshot_part()``."""
    bases_key, env = _snapshot_partition(_bases)
    with _SNAPSHOT_LOCK:
        if rel in env:
            val = env[rel]
            return val if isinstance(val, pd.DataFrame) else None
        part_lock = _SNAPSHOT_PART_LOCKS.setdefault((bases_key, rel), threading.Lock())
    with part_lock:
        with _SNAPSHOT_LOCK:
            if rel in env:
                val = env[rel]
                return val if isinstance(val, pd.DataFrame) else None
        got = _prereg_snapshot_get(rel, _bases=bases_key)
        tab = None if got is None else _read_parquet_bytes(got, file_columns)
        if tab is not None and "id" in tab.columns and "key" not in tab.columns:
            tab = tab.copy()
            tab["key"] = pd.Series(_apply_key_fn(key, tab["id"].tolist()), dtype="string")
        most = get_option("metacheck.snapshot.files", 200)
        with _SNAPSHOT_LOCK:
            if tab is None:
                env[rel] = False
            else:
                env[rel] = tab
                kept: list[str] = list(env.get("kept_files") or [])
                kept = [k for k in kept if k != rel] + [rel]
                if (
                    isinstance(most, int | float)
                    and not isinstance(most, bool)
                    and len(kept) > most
                ):
                    n_drop = len(kept) - int(most)
                    for d in kept[:n_drop]:
                        env.pop(d, None)
                    kept = kept[n_drop:]
                env["kept_files"] = kept
            val = env.get(rel)
        return val if isinstance(val, pd.DataFrame) else None


def _prereg_snapshot_changes(
    entry: Mapping[str, Any],
    key: Callable[..., Any] | None,
    _bases: Sequence[str] | None = None,
) -> dict[str, str]:
    """Port of ``R/prereg-readers.R::.prereg_snapshot_changes()``."""
    changes = entry.get("changes")
    if not isinstance(changes, Mapping):
        return {}
    records = changes.get("records")
    if records == 0:
        return {}
    index = changes.get("index")
    rel = index.get("path") if isinstance(index, Mapping) else None
    if not isinstance(rel, str) or not rel:
        return {}
    tab = _prereg_snapshot_part(rel, key, _bases=_bases)
    if tab is None or not {"key", "path"} <= set(tab.columns):
        return {}
    out: dict[str, str] = {}
    for k, p in zip(tab["key"].tolist(), tab["path"].tolist(), strict=True):
        if not is_missing(k) and not is_missing(p):
            out[str(k)] = str(p)
    return out


def _prereg_snapshot_online(
    registry: str,
    keys: Sequence[str],
    key: Callable[..., Any] | None,
    columns: Sequence[str],
    file_columns: Sequence[str] | None = None,
) -> dict[str, pd.DataFrame]:
    """Port of ``R/prereg-readers.R::.prereg_snapshot_online()``."""
    bases_key = tuple(_db_snapshot_bases())
    if not bases_key:
        return {}
    manifest = _prereg_snapshot_manifest(_bases=bases_key)
    if manifest is None:
        return {}
    regs = manifest.get("registries")
    entry = regs.get(registry) if isinstance(regs, Mapping) else None
    if not isinstance(entry, Mapping):
        return {}
    prefix_len = entry.get("prefix_length")
    files = entry.get("files")
    if prefix_len is None or not isinstance(files, list) or not files:
        return {}
    plen = int(prefix_len)
    have = {str(f["path"]) for f in files if isinstance(f, Mapping) and f.get("path") is not None}
    key_list = [str(k) for k in keys]
    rel_list = [
        f"registries/{registry}/{regex.sub(r'[^A-Za-z0-9-]', '_', k[:plen])}.parquet"
        for k in key_list
    ]

    changed = _prereg_snapshot_changes(entry, key, _bases=bases_key)
    now_list = [changed.get(k) for k in key_list]
    cols = list(columns)
    out: dict[str, pd.DataFrame] = {}

    def take(r: str, ks: list[str]) -> None:
        tab = _prereg_snapshot_part(r, key, file_columns, _bases=bases_key)
        if tab is None or "key" not in tab.columns:
            return
        key_idx: dict[str, int] = {}
        for idx, kv in enumerate(tab["key"].tolist()):
            if not is_missing(kv):
                ks_str = str(kv)
                if ks_str not in key_idx:
                    key_idx[ks_str] = idx
        for k in ks:
            pos = key_idx.get(k)
            if pos is None:
                continue
            row_data: dict[str, Any] = {}
            for col in cols:
                if col in tab.columns:
                    row_data[col] = [tab[col].iloc[pos]]
                else:
                    row_data[col] = [None]
            out[k] = pd.DataFrame(row_data)

    for r in dict.fromkeys(r for r in now_list if r is not None):
        take(r, [k for k, nr in zip(key_list, now_list, strict=True) if nr == r])
    for r in dict.fromkeys(r for r in rel_list if r in have):
        ks = [k for k, rl in zip(key_list, rel_list, strict=True) if rl == r and k not in out]
        if ks:
            take(r, ks)
    return out


def _prereg_snapshot_crosswalk(registry: str) -> pd.DataFrame | None:
    """Port of ``R/prereg-readers.R::.prereg_snapshot_crosswalk()``."""
    bases_key = tuple(_db_snapshot_bases())
    if not bases_key:
        return None
    manifest = _prereg_snapshot_manifest(_bases=bases_key)
    if manifest is None:
        return None
    rel = f"registries/crosswalk/{registry}.parquet"
    cw = manifest.get("crosswalk")
    have = {
        str(f["path"])
        for f in (cw if isinstance(cw, list) else [])
        if isinstance(f, Mapping) and f.get("path") is not None
    }
    if rel not in have:
        return None
    tab = _prereg_snapshot_part(rel, _bases=bases_key)
    if tab is None or not {"key", "registry", "id"} <= set(tab.columns):
        return None
    return tab


def _prereg_snapshot_table(name: str) -> pd.DataFrame | None:
    """Port of ``R/prereg-readers.R::.prereg_snapshot_table()``."""
    bases_key = tuple(_db_snapshot_bases())
    if not bases_key:
        return None
    manifest = _prereg_snapshot_manifest(_bases=bases_key)
    if manifest is None:
        return None
    tables = manifest.get("tables")
    entry = tables.get(name) if isinstance(tables, Mapping) else None
    rel = entry.get("path") if isinstance(entry, Mapping) else None
    if not isinstance(rel, str) or not rel:
        return None
    _, env = _snapshot_partition(bases_key)
    slot = f"table:{name}"
    with _SNAPSHOT_LOCK:
        if slot in env:
            val = env[slot]
            return val if isinstance(val, pd.DataFrame) else None
        part_lock = _SNAPSHOT_PART_LOCKS.setdefault((bases_key, slot), threading.Lock())
    with part_lock:
        with _SNAPSHOT_LOCK:
            if slot in env:
                val = env[slot]
                return val if isinstance(val, pd.DataFrame) else None
        got = _prereg_snapshot_get(rel, _bases=bases_key)
        tab = None if got is None else _read_parquet_bytes(got)
        with _SNAPSHOT_LOCK:
            env[slot] = tab if tab is not None else False
            val = env.get(slot)
        return val if isinstance(val, pd.DataFrame) else None


def _coerce_column(series: pd.Series, target_dtype: Any) -> pd.Series:
    """Coerce *series* to match the dtype of *empty*'s column."""
    if str(target_dtype) == "Int64":
        vals: list[int | None] = []
        for v in series.tolist():
            if is_missing(v) or v is None:
                vals.append(None)
            elif isinstance(v, bool):
                vals.append(int(v))
            else:
                try:
                    vals.append(int(v))
                except (TypeError, ValueError):
                    vals.append(_prereg_first_number(v))
        return pd.Series(vals, dtype="Int64", index=series.index)
    if str(target_dtype) == "boolean":
        vals_b = [
            None if is_missing(v) or v is None else _as_logical_scalar(v) for v in series.tolist()
        ]
        return pd.Series(vals_b, dtype="boolean", index=series.index)
    if str(target_dtype) == "string":
        vals_s = [None if is_missing(v) or v is None else str(v) for v in series.tolist()]
        return pd.Series(vals_s, dtype="string", index=series.index)
    return series


def _resolve_id_col(table: pd.DataFrame, id_col: int | str) -> str:
    if isinstance(id_col, int) and not isinstance(id_col, bool):
        return str(table.columns[id_col - 1])
    if id_col not in table.columns:
        raise KeyError(f"Column '{id_col}' not found in table.")
    return str(id_col)


def _prereg_read(
    id: Any,
    id_col: int | str,
    registry: str,
    name: str,
    key: Callable[[Sequence[str | None]], list[str | None]],
    fetch: Callable[[list[str], list[list[str]]], Any],
    empty: pd.DataFrame,
    url: Callable[[Sequence[str | None]], list[str | None]],
    batch: int = 1,
    wait: float = 0,
    cache: bool = False,
) -> pd.DataFrame:
    """Port of ``R/prereg-readers.R::.prereg_read()``."""
    from metacheck import http

    table: pd.DataFrame | None = None
    col_name: str = str(id_col)
    if isinstance(id, pd.DataFrame):
        table = id
        if "registry" in table.columns:
            keep = (table["registry"] == registry).fillna(False).to_numpy(dtype=bool)
            if "read_via" in table.columns:
                keep = keep | (table["read_via"] == registry).fillna(False).to_numpy(dtype=bool)
            table = table.loc[keep].reset_index(drop=True)
        col_name = _resolve_id_col(table, id_col)
        raw_ids: Any = table[col_name].tolist()
    elif isinstance(id, str):
        raw_ids = [id]
    elif isinstance(id, pd.Series | pd.Index):
        raw_ids = id.tolist()
    elif isinstance(id, Sequence) and not isinstance(id, bytes | bytearray):
        raw_ids = list(id)
    else:
        raise ValueError(f"id must be {name} numbers or a table that holds them.")

    # Reject non-character non-empty sequences (e.g. [1])
    if raw_ids and not all(v is None or is_missing(v) or isinstance(v, str) for v in raw_ids):
        raise ValueError(f"id must be {name} numbers or a table that holds them.")

    given: list[str | None] = [None if is_missing(v) or v is None else str(v) for v in raw_ids]
    keys = key(given)
    wait_opt = get_option("metacheck.prereg.wait", wait)
    wait_sec = (
        float(wait_opt)
        if isinstance(wait_opt, int | float) and not isinstance(wait_opt, bool)
        else 0.0
    )

    session = _prereg_session_env(registry)
    wanted = list(dict.fromkeys(k for k in keys if k is not None))
    records: dict[str, pd.DataFrame] = {}
    failed: dict[str, str] = {}

    snapshot = _prereg_snapshot(registry, key) if wanted else None
    snap_idx: dict[str, int] = {}
    if snapshot is not None:
        for idx, kv in enumerate(snapshot["key"].tolist()):
            if not is_missing(kv):
                ks = str(kv)
                if ks not in snap_idx:
                    snap_idx[ks] = idx

    for k in wanted:
        rec = session.get(k)
        if rec is None and cache is True:
            rec = _repo_info_cache_get(registry, k)
        if rec is None and snapshot is not None and k in snap_idx:
            drop_cols = {"key", "url", "snapshot_date"}
            keep_cols = [c for c in snapshot.columns if c not in drop_cols]
            rec = snapshot.iloc[[snap_idx[k]]][keep_cols].reset_index(drop=True)
        if isinstance(rec, pd.DataFrame):
            records[k] = rec

    ask = [k for k in wanted if k not in records]
    if ask:
        online = _prereg_snapshot_online(registry, ask, key, list(empty.columns))
        for k, rec in online.items():
            records[k] = rec
            session[k] = rec
        ask = [k for k in ask if k not in online]

    batches = [ask[i : i + batch] for i in range(0, len(ask), batch)] if ask else []
    for b_idx, keys_b in enumerate(batches):
        if b_idx > 0 and wait_sec > 0:
            http.sleep(wait_sec)
        given_b = [
            list(
                dict.fromkeys(
                    g for g, ky in zip(given, keys, strict=True) if ky == k and g is not None
                )
            )
            for k in keys_b
        ]
        got = fetch(keys_b, given_b)
        if isinstance(got, str):
            for k in keys_b:
                failed[k] = got
            continue
        for k in keys_b:
            rec = got.get(k) if isinstance(got, Mapping) else None
            if rec is None:
                failed[k] = f"not found on {name}"
            elif isinstance(rec, str):
                failed[k] = rec
            else:
                records[k] = rec
                session[k] = rec
                if cache is True:
                    _repo_info_cache_put(registry, k, rec)

    article = "an" if _ARTICLE_AN_RE.search(name) else "a"
    not_msg = f"not {article} {name} number"

    rows: list[pd.DataFrame] = []
    for g, key_v in zip(given, keys, strict=True):
        row = (
            (records[key_v] if (key_v is not None and key_v in records) else empty)
            .copy()
            .reset_index(drop=True)
        )
        if "id" not in row.columns or is_missing(row["id"].iloc[0]):
            row["id"] = pd.Series([g], dtype="string")
        if key_v is None:
            err: str | None = not_msg
        elif key_v in failed:
            err = failed[key_v]
        else:
            err = None
        row["error"] = pd.Series([err], dtype="string")
        rows.append(row)

    if rows:
        info = bind_rows(rows).reset_index(drop=True)
    else:
        info = empty.iloc[0:0].copy().reset_index(drop=True)
        info["id"] = pd.Series([], dtype="string")
        info["error"] = pd.Series([], dtype="string")

    # Restore empty's column dtypes (e.g. after combining with snapshot rows that had None/object)
    for col in empty.columns:
        if col in info.columns:
            info[col] = _coerce_column(info[col], empty[col].dtype)

    info_ids = [None if is_missing(v) else str(v) for v in info["id"].tolist()]
    computed_urls = url(info_ids) if info_ids else []
    final_urls = [None if k is None else u for k, u in zip(keys, computed_urls, strict=True)]
    info["url"] = pd.Series(final_urls, dtype="string")

    if "registered_prospectively" not in info.columns:
        info["registered_prospectively"] = pd.Series([None] * len(info), dtype="boolean")
    if "days_registered_after_start" not in info.columns:
        info["days_registered_after_start"] = pd.Series([None] * len(info), dtype="Int64")

    first = ["id", "url"]
    last = ["registered_prospectively", "days_registered_after_start", "error"]
    middle = [c for c in info.columns if c not in set(first) | set(last)]
    info = info.loc[:, first + middle + last].reset_index(drop=True)

    if table is None:
        return info

    drop_from_table = set(info.columns) - {col_name}
    keep_table_cols = [c for c in table.columns if c not in drop_from_table]
    info_add_cols = [c for c in info.columns if c != "id"]
    out = pd.concat(
        [
            table.loc[:, keep_table_cols].reset_index(drop=True),
            info.loc[:, info_add_cols].reset_index(drop=True),
        ],
        axis=1,
    )
    return out.reset_index(drop=True)
