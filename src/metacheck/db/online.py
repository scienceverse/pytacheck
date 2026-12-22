"""Shared helpers for built-in databases that check for newer copies online.

Port of ``R/db-online.R``: where metacheck's online snapshots are published
(EOSC first, then GitHub), when to check for updates (once a session and at
most once every *every* days), and low-latency file/JSON/HEAD fetching.
"""

from __future__ import annotations

import datetime as dt
import math
import os
import re
import shutil
import tempfile
import time
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from metacheck import _json
from metacheck.utils import get_option

__all__ = [
    "_PREREG_SNAPSHOT_URL",
    "_SNAPSHOT_URL_EOSC",
    "_db_check_due",
    "_db_fetch",
    "_db_fetch_json",
    "_db_head",
    "_db_snapshot_bases",
    "_db_snapshot_entry",
    "_db_stamp",
]

_SNAPSHOT_URL_EOSC = "https://s3.eu-1.iaas.open-science-cloud.ec.europa.eu/metacheck"
_PREREG_SNAPSHOT_URL = "https://raw.githubusercontent.com/scienceverse/snapshots/data"
_DB_USER_AGENT = "metacheck (https://www.scienceverse.org/metacheck/)"
_HTTP_RE = re.compile(r"^https?://")


def _db_snapshot_bases() -> list[str]:
    """Port of ``.db_snapshot_bases()``: snapshot base URLs/folders in priority order."""
    snap = get_option("metacheck.snapshot.url")
    if snap is None:
        raw: list[Any] = [_SNAPSHOT_URL_EOSC, _PREREG_SNAPSHOT_URL]
    elif isinstance(snap, str):
        raw = [snap]
    elif isinstance(snap, Sequence) and not isinstance(snap, bytes | bytearray):
        raw = list(snap)
    else:
        return []
    if not raw or not isinstance(raw[0], str) or not raw[0]:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str) or not item:
            continue
        cleaned = item.rstrip("/")
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out


def _db_check_due(stamp: str | os.PathLike[str], every: Any, cache: dict[str, Any]) -> bool:
    """Port of ``.db_check_due()``: whether it is time to check for an updated copy."""
    from metacheck.module import use_setting

    if (
        use_setting("offline", False)
        or every is False
        or isinstance(every, bool)
        or not isinstance(every, int | float)
        or math.isnan(every)
        or cache.get("checked") is True
    ):
        return False
    cache["checked"] = True
    last: float | None = None
    try:
        with open(stamp, encoding="utf-8") as fh:
            line = fh.readline().strip()
        if line:
            last = float(line)
    except (OSError, ValueError):
        last = None
    if (
        every > 0
        and last is not None
        and not math.isnan(last)
        and time.time() - last < float(every) * 86400.0
    ):
        return False
    _db_stamp(stamp)
    return True


def _db_stamp(stamp: str | os.PathLike[str]) -> None:
    """Port of ``.db_stamp()``: record the current Unix timestamp in *stamp*."""
    p = Path(stamp)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"{time.time():.0f}\n", encoding="utf-8")
    except OSError:
        pass


def _db_fetch(url: str, path: str | os.PathLike[str]) -> bool | None:
    """Port of ``.db_fetch()``: fetch a web URL or local path to *path*, or return ``None``."""
    dest = Path(path)
    if not _HTTP_RE.match(url):
        src = Path(url).expanduser()
        if not src.exists():
            return None
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dest)
            return True
        except OSError:
            return None
    import httpx

    from metacheck import http

    def _write(resp: httpx.Response) -> None:
        if resp.status_code != 200:
            return
        dest.parent.mkdir(parents=True, exist_ok=True)
        with open(dest, "wb") as fh:
            for chunk in resp.iter_bytes():
                fh.write(chunk)

    try:
        resp = http.request(
            "GET",
            url,
            max_tries=1,
            retry_on_failure=False,
            cache=False,
            sink=_write,
            headers={"User-Agent": _DB_USER_AGENT},
            timeout=httpx.Timeout(300.0, connect=5.0),
        )
    except Exception:
        return None
    if resp is None or resp.status_code != 200:
        return None
    return True


def _db_fetch_json(url: str) -> Any:
    """Port of ``.db_fetch_json()``: fetch and parse JSON from *url*, or ``None``."""
    fd, tmp_name = tempfile.mkstemp(suffix=".json")
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        if _db_fetch(url, tmp) is None:
            return None
        try:
            return _json.loads(tmp.read_bytes())
        except Exception:
            return None
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def _db_head(url: str) -> dict[str, str] | None:
    """Port of ``.db_head()``: HTTP HEAD headers (lowercased keys) for *url*, or ``None``."""
    import httpx

    from metacheck import http

    try:
        resp = http.request(
            "HEAD",
            url,
            max_tries=1,
            retry_on_failure=False,
            cache=False,
            headers={"User-Agent": _DB_USER_AGENT},
            timeout=httpx.Timeout(60.0, connect=5.0),
        )
    except Exception:
        return None
    if resp is None or resp.status_code != 200:
        return None
    return {k.lower(): v for k, v in resp.headers.items()}


def _parse_iso_date(value: Any) -> dt.date | None:
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return dt.date.fromisoformat(value[:10])
    except ValueError:
        return None


def _db_snapshot_entry(base: str, name: str, columns: Iterable[str]) -> dict[str, Any] | None:
    """Port of ``.db_snapshot_entry()``: manifest entry + first file + dates, or ``None``."""
    manifest = _db_fetch_json(f"{base}/databases/manifest.json")
    if not isinstance(manifest, Mapping):
        return None
    databases = manifest.get("databases")
    if not isinstance(databases, Mapping):
        return None
    entry = databases.get(name)
    if not isinstance(entry, Mapping):
        return None
    files = entry.get("files")
    if not isinstance(files, list) or not files or not isinstance(files[0], Mapping):
        return None
    file_info = files[0]
    if not file_info.get("path") or not file_info.get("md5"):
        return None
    entry_cols = set(entry.get("columns") or [])
    if not all(c in entry_cols for c in columns):
        return None
    prepared = _parse_iso_date(entry.get("prepared_at") or "")
    if prepared is None:
        return None
    checked = _parse_iso_date(entry.get("checked_at") or "") or prepared
    return {
        "entry": dict(entry),
        "file": dict(file_info),
        "prepared": prepared,
        "checked": checked,
    }
