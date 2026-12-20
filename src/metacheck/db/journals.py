"""Journal name and succession lists from Wikidata (port of ``R/db-journals.R``).

Two lists of journal names from Wikidata (CC0), used by ``ref_accuracy``:

* journal names that look like conference names (e.g. ``"IEEE Transactions on ..."``,
  ``"Proceedings of the National Academy of Sciences"``, ``"PLOS One"``), so that a
  reference to such a journal is still treated as one to a journal;
* the former and later names of journals, so that a cited name the journal had
  at the time is accepted when Crossref's record gives its current name.

metacheck ships a copy of each (``journal_names.json.gz`` and
``journal_successions.json.gz``) and :func:`_journal_lists` looks for a newer
one at most once a day: metacheck's daily summary in the online snapshots
(``databases/journals/``), at EOSC and then on GitHub, and — only when the copy
in use is more than a week old — Wikidata itself through QLever.
"""

from __future__ import annotations

import csv
import datetime as dt
import functools
import gzip
import hashlib
import io
import os
import re
import tempfile
from collections.abc import Mapping, Sequence
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING, Any

from metacheck.db._utils import user_data_dir
from metacheck.db.online import (
    _db_check_due,
    _db_fetch,
    _db_snapshot_bases,
    _db_snapshot_entry,
    _db_stamp,
)
from metacheck.utils import get_option

if TYPE_CHECKING:
    import pandas as pd

__all__ = [
    "_journal_lists",
    "_journal_refresh",
]

_FORMAT = 1
_journals_cache: dict[str, Any] = {}
_journals_check: dict[str, Any] = {}

_JOURNAL_QLEVER = "https://qlever.dev/api/wikidata"
_JOURNAL_SOURCE_NAMES = "Wikidata (CC0), items with an ISSN, via qlever.dev"
_JOURNAL_SOURCE_SUCCESSIONS = (
    "Wikidata (CC0), English names of journals with an ISSN that have an alias or "
    "are linked by P155, P156, P1365 or P1366, via qlever.dev"
)

# journals often cited by their acronym alone
_JOURNAL_ACRONYMS: tuple[str, ...] = (
    "PNAS",
    "JAMA",
    "BMJ",
    "NEJM",
    "PLoS ONE",
    "PLOS ONE",
    "JMLR",
    "TMLR",
    "TACL",
    "JAIR",
    "TPAMI",
    "IJCV",
)

_QID_RE = re.compile(r"^<http://www.wikidata\.org/entity/(Q\d+)>$")
_CONF_WORDS_RE = re.compile(
    r"(?i)\b(?:proc|proceedings|conference|conf|workshops?|symposium|meeting|"
    r"congress|colloquium|summit|track)\b|advances in neural information processing"
)
_EVENT_RE = re.compile(
    r"(?i)\b(?:conferences?|conferencia|congreso|symposium|workshops?|meetings?|"
    r"congress|colloquium|summit|digest|convention|forum)\b"
)
_JOURNAL_WORD_RE = re.compile(
    r"(?i)\b(?:journal|review|letters|transactions|bulletin|annals|quarterly|magazine)\b"
)
_SERIES_RE = re.compile(
    r"(?i)\bproceedings (?:in|series)\b|machine learning research|"
    r"lecture notes|electronic proceedings|conference proceedings|"
    r"\babstracts\b|\bseminar\b|sinn und bedeutung|"
    r"advances in neural information processing"
)
_URL_LIKE_RE = re.compile(r"/|\.(?:com|org|net)\b|^www\.")
_STOP_WORDS = frozenset({"of", "and", "the", "for", "in", "on", "a", "an", "de"})


def _alnum_patterns() -> tuple[Any, Any]:
    """Compiled regexes needing Unicode [:alnum:] class (matching R TRE)."""
    import regex

    acronym_word = regex.compile(
        r"(?:^|[^[:alnum:]])[[:alnum:]]*[A-Z][[:alnum:]]*[A-Z][[:alnum:]]*(?:$|[^[:alnum:]])"
    )
    ends_with_acronym = regex.compile(r",\s*[[:alnum:] -]*[A-Z]{2,}[[:alnum:] -]*$")
    return acronym_word, ends_with_acronym


def _journal_sparql(query: str, tries: int = 1, timeout: float = 300.0) -> pd.DataFrame:
    """Port of ``.journal_sparql()``: query QLever's copy of Wikidata as a text DataFrame."""
    import httpx
    import pandas as pd

    from metacheck import http

    resp = http.request(
        "GET",
        _JOURNAL_QLEVER,
        params={"query": query},
        headers={
            "Accept": "text/tab-separated-values",
            "User-Agent": "metacheck (https://www.scienceverse.org/metacheck/)",
        },
        timeout=httpx.Timeout(timeout, connect=60.0),
        max_tries=max(1, int(tries)),
        cache=False,
    )
    if resp is None or resp.status_code >= 400:
        status = "no response" if resp is None else f"HTTP {resp.status_code}"
        raise RuntimeError(f"QLever SPARQL query failed ({status})")
    text = resp.text
    reader = csv.reader(io.StringIO(text), delimiter="\t", quoting=csv.QUOTE_NONE)
    rows = list(reader)
    if not rows:
        return pd.DataFrame()
    header = rows[0]
    body = rows[1:]
    ncols = len(header)
    cols: dict[str, list[str]] = {h: [] for h in header}
    for row in body:
        if len(row) < ncols:
            row = row + [""] * (ncols - len(row))
        for h, val in zip(header, row[:ncols], strict=True):
            cols[h].append(val)
    return pd.DataFrame({h: pd.Series(v, dtype="string") for h, v in cols.items()})


def _journal_literal(x: Any) -> Any:
    """Port of ``.journal_literal()``: unquote an English RDF literal."""

    def _one(s: str) -> str:
        if s.startswith('"'):
            s = s[1:]
        if s.endswith('"@en'):
            s = s[:-4]
        return s.replace('\\"', '"')

    if isinstance(x, str):
        return _one(x)
    return [_one(str(v)) for v in x]


def _journal_qid(x: Any) -> Any:
    """Port of ``.journal_qid()``: extract ``Q...`` from a Wikidata entity IRI."""
    if isinstance(x, str):
        return _QID_RE.sub(r"\1", x)
    return [_QID_RE.sub(r"\1", str(v)) for v in x]


def _journal_names_query(tries: int = 1) -> list[str]:
    """Port of ``.journal_names_query()``: journal names that look like conference names."""
    query = " ".join(
        [
            "PREFIX wdt: <http://www.wikidata.org/prop/direct/>",
            "PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>",
            "SELECT DISTINCT ?l WHERE { ?j wdt:P236 ?issn . ?j rdfs:label ?l .",
            'FILTER(LANG(?l) = "en") }',
        ]
    )
    df = _journal_sparql(query, tries)
    if df.empty:
        return []
    raw_titles = _journal_literal(df.iloc[:, 0].dropna().tolist())
    titles = list(dict.fromkeys(t for t in raw_titles if t))
    acronym_word_re, ends_with_acronym_re = _alnum_patterns()
    kept: list[str] = []
    for t in titles:
        looks_like_conf = bool(_CONF_WORDS_RE.search(t) or acronym_word_re.search(t))
        if not looks_like_conf:
            continue
        is_event = bool(_EVENT_RE.search(t) and not _JOURNAL_WORD_RE.search(t))
        ends_acr = bool(ends_with_acronym_re.search(t))
        is_series = bool(_SERIES_RE.search(t))
        if not (is_event or ends_acr or is_series):
            kept.append(t)
    # fixed radix (code-point) order
    return sorted(kept)


def _journal_names_list(
    titles: Sequence[str], date: dt.date, source: str = _JOURNAL_SOURCE_NAMES
) -> dict[str, Any]:
    """Port of ``.journal_names_list()``: list structure ``ref_accuracy`` reads."""
    return {
        "titles": list(titles),
        "acronyms": list(_JOURNAL_ACRONYMS),
        "source": source,
        "date": date,
    }


def _journal_successions_query(tries: int = 1, pause: float = 5.0) -> dict[str, pd.DataFrame]:
    """Port of ``.journal_successions_query()``: former and later journal names from Wikidata."""
    import pandas as pd

    from metacheck.http import sleep

    prefixes = " ".join(
        [
            "PREFIX wdt: <http://www.wikidata.org/prop/direct/>",
            "PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>",
            "PREFIX skos: <http://www.w3.org/2004/02/skos/core#>",
        ]
    )

    def sparql(q: str) -> pd.DataFrame:
        return _journal_sparql(f"{prefixes} {q}", tries)

    raw_links = sparql(
        " ".join(
            [
                "SELECT DISTINCT ?j ?o WHERE { ?j wdt:P236 ?i1 . ?o wdt:P236 ?i2 .",
                "VALUES ?p { wdt:P155 wdt:P156 wdt:P1365 wdt:P1366 } ?j ?p ?o .",
                "FILTER(?j != ?o) }",
            ]
        )
    )
    sleep(pause)
    link_pairs: set[tuple[str, str]] = set()
    if not raw_links.empty:
        froms = _journal_qid(raw_links["?j"].tolist())
        tos = _journal_qid(raw_links["?o"].tolist())
        for a, b in zip(froms, tos, strict=True):
            link_pairs.add((a, b))
            link_pairs.add((b, a))

    aliased = sparql(
        " ".join(
            [
                "SELECT DISTINCT ?j ?l WHERE { ?j wdt:P236 ?i . ?j skos:altLabel ?a .",
                'FILTER(LANG(?a) = "en") { ?j rdfs:label ?l } UNION { ?j skos:altLabel ?l }',
                'FILTER(LANG(?l) = "en") }',
            ]
        )
    )
    linked_dfs: list[pd.DataFrame] = []
    for link_clause in ("?j ?p ?o", "?o ?p ?j"):
        sleep(pause)
        linked_dfs.append(
            sparql(
                " ".join(
                    [
                        "SELECT DISTINCT ?j ?l WHERE { ?j wdt:P236 ?i1 . ?o wdt:P236 ?i2 .",
                        f"VALUES ?p {{ wdt:P155 wdt:P156 wdt:P1365 wdt:P1366 }} {link_clause} .",
                        '{ ?j rdfs:label ?l } UNION { ?j skos:altLabel ?l } FILTER(LANG(?l) = "en") }',
                    ]
                )
            )
        )
    all_raw = pd.concat([aliased, *linked_dfs], ignore_index=True)
    name_rows: list[tuple[str, str]] = []
    seen_name: set[tuple[str, str]] = set()
    if not all_raw.empty:
        items = _journal_qid(all_raw["?j"].tolist())
        lits = _journal_literal(all_raw["?l"].tolist())
        for it, nm in zip(items, lits, strict=True):
            if not nm or not nm.strip():
                continue
            if _URL_LIKE_RE.search(nm):
                continue
            pair = (it, nm)
            if pair not in seen_name:
                seen_name.add(pair)
                name_rows.append(pair)

    # Deduplicate by (item, normalised stop-word-filtered key) and drop
    # word-for-word abbreviations or strict prefixes within the same item.
    kept_rows: list[tuple[str, str]] = []
    kept_words: list[list[str]] = []
    seen_key: set[tuple[str, str]] = set()
    for it, nm in name_rows:
        cleaned = re.sub(r"[^a-z ]", " ", nm.lower().replace("&", " and "))
        w = [tok for tok in cleaned.split() if tok and tok not in _STOP_WORDS]
        key = " ".join(w)
        if not key or (it, key) in seen_key:
            continue
        seen_key.add((it, key))
        kept_rows.append((it, nm))
        kept_words.append(w)

    def abbreviates(a: list[str], b: list[str]) -> bool:
        return (
            len(a) == len(b)
            and a != b
            and all(bv.startswith(av) for av, bv in zip(a, b, strict=True))
        )

    def begins(a: list[str], b: list[str]) -> bool:
        return len(a) < len(b) and b[: len(a)] == a

    by_item: dict[str, list[int]] = {}
    for idx, (it, _) in enumerate(kept_rows):
        by_item.setdefault(it, []).append(idx)

    redundant = [False] * len(kept_rows)
    for idxs in by_item.values():
        if len(idxs) < 2:
            continue
        for k in idxs:
            wk = kept_words[k]
            for o in idxs:
                if o == k:
                    continue
                wo = kept_words[o]
                if abbreviates(wk, wo) or begins(wk, wo):
                    redundant[k] = True
                    break

    final_names = [row for row, red in zip(kept_rows, redundant, strict=True) if not red]
    present_items = {it for it, _ in final_names}
    final_links = [(a, b) for a, b in link_pairs if a in present_items and b in present_items]

    item_counts: dict[str, int] = {}
    for it, _ in final_names:
        item_counts[it] = item_counts.get(it, 0) + 1
    keep_items = {it for it, c in item_counts.items() if c > 1}
    for a, b in final_links:
        keep_items.add(a)
        keep_items.add(b)
    final_names = [(it, nm) for it, nm in final_names if it in keep_items]

    def qnum(q: str) -> float:
        try:
            return float(q[1:] if q.startswith("Q") else q)
        except ValueError:
            return float("inf")

    final_names.sort(key=lambda r: (qnum(r[0]), r[1]))
    final_links.sort(key=lambda r: (qnum(r[0]), qnum(r[1])))

    names_df = pd.DataFrame(
        {
            "item": pd.Series([r[0] for r in final_names], dtype="string"),
            "name": pd.Series([r[1] for r in final_names], dtype="string"),
        }
    )
    links_df = pd.DataFrame(
        {
            "from": pd.Series([r[0] for r in final_links], dtype="string"),
            "to": pd.Series([r[1] for r in final_links], dtype="string"),
        }
    )
    return {"names": names_df, "links": links_df}


def _journal_successions_list(
    names: pd.DataFrame,
    links: pd.DataFrame,
    date: dt.date,
    source: str = _JOURNAL_SOURCE_SUCCESSIONS,
) -> dict[str, Any]:
    """Port of ``.journal_successions_list()``: pack names, group sizes and 1-based link pairs."""
    items = names["item"].tolist()
    name_vals = names["name"].tolist()
    order = sorted(range(len(items)), key=lambda i: str(items[i]))
    ordered_items = [str(items[i]) for i in order]
    ordered_names = [str(name_vals[i]) for i in order]

    # Run-length encoding of ordered_items
    journal_values: list[str] = []
    sizes: list[int] = []
    for it in ordered_items:
        if journal_values and journal_values[-1] == it:
            sizes[-1] += 1
        else:
            journal_values.append(it)
            sizes.append(1)

    pos = {it: idx + 1 for idx, it in enumerate(journal_values)}  # 1-based like R
    pairs: list[list[int]] = []
    if len(links) > 0:
        for f_val, t_val in zip(links["from"].tolist(), links["to"].tolist(), strict=True):
            fi = pos.get(str(f_val))
            ti = pos.get(str(t_val))
            if fi is not None and ti is not None:
                pairs.append([fi, ti])

    return {
        "names": ordered_names,
        "size": sizes,
        "links": pairs,
        "source": source,
        "date": date,
    }


def _parse_iso_date(value: Any) -> dt.date | None:
    if isinstance(value, dt.date):
        return value
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return dt.date.fromisoformat(value[:10])
    except ValueError:
        return None


@functools.cache
def _journal_builtin() -> dict[str, Any]:
    """Port of ``.journal_builtin()``: bundled ``journal_names`` and ``journal_successions``."""
    import orjson

    db_dir = resources.files("metacheck.resources.databases")
    raw_names = orjson.loads(gzip.decompress(db_dir.joinpath("journal_names.json.gz").read_bytes()))
    raw_succ = orjson.loads(
        gzip.decompress(db_dir.joinpath("journal_successions.json.gz").read_bytes())
    )
    return {
        "names": {
            "titles": list(raw_names.get("titles") or []),
            "acronyms": list(raw_names.get("acronyms") or _JOURNAL_ACRONYMS),
            "source": raw_names.get("source"),
            "date": _parse_iso_date(raw_names.get("date")),
        },
        "successions": {
            "names": list(raw_succ.get("names") or []),
            "size": [int(v) for v in (raw_succ.get("size") or [])],
            "links": [[int(p[0]), int(p[1])] for p in (raw_succ.get("links") or [])],
            "source": raw_succ.get("source"),
            "date": _parse_iso_date(raw_succ.get("date")),
        },
    }


def _journal_local_path() -> Path:
    """Port of ``.journal_local_path()``: cached downloaded journal lists path."""
    return user_data_dir() / "journals.json.gz"


def _write_local_journals(lists: Mapping[str, Any], path: Path) -> Path:
    import orjson

    names = lists["names"]
    succ = lists["successions"]
    obj = {
        "format": _FORMAT,
        "names": {
            "titles": list(names["titles"]),
            "acronyms": list(names.get("acronyms") or _JOURNAL_ACRONYMS),
            "source": names.get("source"),
            "date": names["date"].isoformat() if isinstance(names.get("date"), dt.date) else None,
        },
        "successions": {
            "names": list(succ["names"]),
            "size": [int(v) for v in succ["size"]],
            "links": [[int(p[0]), int(p[1])] for p in succ["links"]],
            "source": succ.get("source"),
            "date": succ["date"].isoformat() if isinstance(succ.get("date"), dt.date) else None,
        },
        "source": lists.get("source"),
        "sha256": lists.get("sha256"),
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


def _read_local_journals(path: Path) -> dict[str, Any] | None:
    import orjson

    try:
        obj = orjson.loads(gzip.decompress(path.read_bytes()))
    except Exception:
        return None
    if not isinstance(obj, Mapping):
        return None
    names = obj.get("names")
    succ = obj.get("successions")
    if not isinstance(names, Mapping) or not isinstance(succ, Mapping):
        return None
    return {
        "names": {
            "titles": list(names.get("titles") or []),
            "acronyms": list(names.get("acronyms") or _JOURNAL_ACRONYMS),
            "source": names.get("source"),
            "date": _parse_iso_date(names.get("date")),
        },
        "successions": {
            "names": list(succ.get("names") or []),
            "size": [int(v) for v in (succ.get("size") or [])],
            "links": [[int(p[0]), int(p[1])] for p in (succ.get("links") or [])],
            "source": succ.get("source"),
            "date": _parse_iso_date(succ.get("date")),
        },
        "source": obj.get("source"),
        "sha256": obj.get("sha256"),
    }


def _journal_date(lists: Mapping[str, Any]) -> dt.date | None:
    """Port of ``.journal_date()``: latest of the two lists' dates, or ``None``."""
    names = lists.get("names")
    succ = lists.get("successions")
    if not isinstance(names, Mapping) or not isinstance(succ, Mapping):
        return None
    d1 = names.get("date")
    d2 = succ.get("date")
    if isinstance(d1, dt.date) and isinstance(d2, dt.date):
        return max(d1, d2)
    return None


def _journal_usable(local: Any, builtin: Mapping[str, Any]) -> bool:
    """Port of ``.journal_usable()``: whether a downloaded copy can replace the built-in lists."""
    if not isinstance(local, Mapping):
        return False
    names = local.get("names")
    succ = local.get("successions")
    if not isinstance(names, Mapping) or not isinstance(succ, Mapping):
        return False
    titles = names.get("titles")
    snames = succ.get("names")
    links = succ.get("links")
    if not (
        isinstance(titles, list) and len(titles) > 0 and all(isinstance(t, str) for t in titles)
    ):
        return False
    if not (
        isinstance(snames, list) and len(snames) > 0 and all(isinstance(n, str) for n in snames)
    ):
        return False
    if not isinstance(links, list):
        return False
    d1, d2 = names.get("date"), succ.get("date")
    bdate = _journal_date(builtin)
    if not (isinstance(d1, dt.date) and isinstance(d2, dt.date) and isinstance(bdate, dt.date)):
        return False
    return min(d1, d2) >= bdate


def _journal_sources() -> list[dict[str, str]]:
    """Port of ``.journal_sources()``: online snapshots first, then QLever."""
    return [
        *({"kind": "snapshot", "url": u} for u in _db_snapshot_bases()),
        {"kind": "qlever", "url": _JOURNAL_QLEVER},
    ]


def _file_md5(path: Path) -> str:
    h = hashlib.md5(usedforsecurity=False)
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _journal_from_snapshot(base: str, current: Mapping[str, Any] | None) -> Any:
    """Port of ``.journal_from_snapshot()``: daily summary in metacheck's online snapshots."""
    import pandas as pd

    snap = _db_snapshot_entry(base, "journals", ("title", "item", "name", "from", "to"))
    if snap is None:
        return None
    entry = snap["entry"]
    if (
        current is not None
        and current.get("sha256") is not None
        and current.get("sha256") == entry.get("sha256_source")
    ):
        return "current"
    if (dt.date.today() - snap["checked"]).days > 7:
        return "stale"
    date = _parse_iso_date(entry.get("version") or "")
    if date is None:
        return None

    read: dict[str, pd.DataFrame] = {}
    with tempfile.TemporaryDirectory() as tmpdir:
        for idx, f in enumerate(entry.get("files") or []):
            if not isinstance(f, Mapping) or not f.get("path"):
                return None
            fpath = str(f["path"])
            tmp = Path(tmpdir) / f"{idx}_{Path(fpath).name}"
            if _db_fetch(f"{base}/{fpath}", tmp) is None:
                return None
            if _file_md5(tmp) != f.get("md5"):
                return None
            read[Path(fpath).name] = pd.read_csv(
                tmp, dtype=str, keep_default_na=False, na_values=[], encoding="utf-8"
            )

    names_csv = read.get("journal_names.csv")
    succ_csv = read.get("journal_successions.csv")
    links_csv = read.get("journal_links.csv")
    if (
        names_csv is None
        or "title" not in names_csv.columns
        or len(names_csv) == 0
        or succ_csv is None
        or not {"item", "name"} <= set(succ_csv.columns)
        or len(succ_csv) == 0
        or links_csv is None
        or not {"from", "to"} <= set(links_csv.columns)
    ):
        return None

    titles = names_csv["title"].tolist()
    return {
        "names": _journal_names_list(titles, date),
        "successions": _journal_successions_list(succ_csv, links_csv, date),
        "source": entry.get("source"),
        "sha256": entry.get("sha256_source"),
    }


def _journal_from_qlever(current: Mapping[str, Any] | None) -> Any:
    """Port of ``.journal_from_qlever()``: Wikidata via QLever when the copy in use is >7 days old."""
    if current is not None:
        cur_date = _journal_date(current)
        if cur_date is not None and (dt.date.today() - cur_date).days <= 7:
            return "current"
    titles = _journal_names_query()
    s = _journal_successions_query()
    if not titles or len(s["names"]) == 0:
        return None
    today = dt.date.today()
    return {
        "names": _journal_names_list(titles, today),
        "successions": _journal_successions_list(s["names"], s["links"], today),
        "source": _JOURNAL_QLEVER,
        "sha256": None,
    }


def _journal_refresh(force: bool = False) -> Any:
    """Port of ``.journal_refresh()``: check for newer journal lists at most once a day."""
    stamp = user_data_dir() / "journals_checked.txt"
    if force:
        _db_stamp(stamp)
    elif not _db_check_due(stamp, get_option("metacheck.journals.check", 1), _journals_check):
        return None

    builtin = _journal_builtin()
    ext_path = _journal_local_path()
    local = _read_local_journals(ext_path) if ext_path.exists() else None
    in_use = local if (local is not None and _journal_usable(local, builtin)) else builtin
    current = None if force else in_use

    for src in _journal_sources():
        try:
            kind = src.get("kind")
            if kind == "snapshot":
                got = _journal_from_snapshot(src["url"], current)
            elif kind == "qlever":
                got = _journal_from_qlever(current)
            else:
                got = None
        except Exception:
            got = None
        if got is None or (isinstance(got, str) and got == "stale"):
            continue
        if isinstance(got, str) and got == "current":
            return "current"
        if not force:
            got_date = _journal_date(got)
            in_use_date = _journal_date(in_use)
            if got_date is None or (in_use_date is not None and got_date < in_use_date):
                return "current"
        _write_local_journals(got, ext_path)
        return got
    return None


def _journal_lists() -> dict[str, Any]:
    """Port of ``.journal_lists()``: journal name and succession lists currently in use."""
    _journal_refresh()
    ext = _journal_local_path()
    if ext.exists():
        try:
            st = ext.stat()
            sig: tuple[Any, ...] = (str(ext.resolve()), st.st_mtime_ns, st.st_size)
        except OSError:
            sig = (str(ext), None, None)
    else:
        sig = (str(ext), False)
    if _journals_cache.get("sig") == sig and _journals_cache.get("lists") is not None:
        return _journals_cache["lists"]  # type: ignore[no-any-return]
    builtin = _journal_builtin()
    local = _read_local_journals(ext) if ext.exists() else None
    lists = local if (local is not None and _journal_usable(local, builtin)) else builtin
    _journals_cache["sig"] = sig
    _journals_cache["lists"] = lists
    return lists
