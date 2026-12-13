"""Reference export to BibTeX, RIS, and CSL-JSON for reference managers.

Mirrors ``bibr.export.citations`` conventions directly on pytacheck ``Paper`` /
``PaperList`` objects (supporting both bibr 12.x ``bib``/``bib_match`` and v13
``bib_author`` tables) with zero external dependencies.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

import pandas as pd

from metacheck.papers.model import Paper, PaperList

__all__ = [
    "EXTENSIONS",
    "FORMATS",
    "expand_page_range",
    "export_references",
    "paper_to_bibtex",
    "paper_to_csl_json",
    "paper_to_ris",
]

ReferenceFormat = Literal["bibtex", "ris", "csl-json"]
PreferMode = Literal["printed", "record"]

FORMATS: tuple[str, ...] = ("bibtex", "ris", "csl-json")
EXTENSIONS: dict[str, str] = {"bibtex": ".bib", "ris": ".ris", "csl-json": ".json"}

_FORMAT_ALIASES: dict[str, ReferenceFormat] = {
    "bibtex": "bibtex",
    "bib": "bibtex",
    "ris": "ris",
    "csl-json": "csl-json",
    "csl_json": "csl-json",
    "csljson": "csl-json",
    "csl": "csl-json",
    "json": "csl-json",
}

# bib_type -> (CSL type, BibTeX type, RIS type)
_TYPES: dict[str, tuple[str, str, str]] = {
    "journal_article": ("article-journal", "article", "JOUR"),
    "article": ("article-journal", "article", "JOUR"),
    "book": ("book", "book", "BOOK"),
    "book_chapter": ("chapter", "incollection", "CHAP"),
    "conference_paper": ("paper-conference", "inproceedings", "CPAPER"),
    "report": ("report", "techreport", "RPRT"),
    "thesis": ("thesis", "phdthesis", "THES"),
    "dataset": ("dataset", "misc", "DATA"),
    "software": ("software", "misc", "COMP"),
    "preprint": ("article", "misc", "UNPB"),
    "other": ("document", "misc", "GEN"),
}

_DOI_PREFIX = re.compile(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", re.IGNORECASE)
_TAGS = re.compile(r"</?[A-Za-z][A-Za-z0-9:-]*(?:\s[^<>]*)?/?>")
_ISO_DATE = re.compile(r"^(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?$")
_LOCATOR = re.compile(r"^([^\W\d_]*)(\d+)$")
_ET_AL = re.compile(r"(?:,?\s*(?:&|and)?\s*)?\bet\s+al\.?\s*$", re.IGNORECASE)
_SPECIAL = str.maketrans(
    {
        "ß": "ss",
        "æ": "ae",
        "œ": "oe",
        "ø": "o",
        "đ": "d",
        "ł": "l",
        "ı": "i",
        "þ": "th",
        "Æ": "AE",
        "Œ": "OE",
        "Ø": "O",
        "Đ": "D",
        "Ł": "L",
        "Þ": "Th",
    }
)
_BIBTEX_ESCAPES = {
    "\\": r"\textbackslash{}",
    "{": r"\textbraceleft{}",
    "}": r"\textbraceright{}",
    "%": r"\%",
    "&": r"\&",
    "#": r"\#",
    "_": r"\_",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
}
_BIBTEX_ESCAPE_RX = re.compile(r"[\\{}%&#_~^]")


def _papers(paper: Any) -> list[Paper]:
    if isinstance(paper, Paper):
        return [paper]
    if isinstance(paper, PaperList):
        return list(paper)
    if isinstance(paper, list | tuple) and all(isinstance(p, Paper) for p in paper):
        return list(paper)
    raise TypeError("paper must be a Paper or PaperList object.")


def _str(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, list | tuple | dict | pd.DataFrame | pd.Series):
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        return None
    s = " ".join(_TAGS.sub("", str(value)).split())
    return s or None


def _clean_doi(value: Any) -> str | None:
    s = _str(value)
    if not s:
        return None
    cleaned = _DOI_PREFIX.sub("", s).strip()
    return cleaned or None


def _year_int(value: Any) -> int | None:
    s = _str(value)
    if not s:
        return None
    m = re.search(r"\b((?:1[5-9]|20|21)\d{2})\b", s)
    return int(m.group(1)) if m else None


def _date_parts(published_date: Any, year: Any) -> list[int] | None:
    pd_s = _str(published_date)
    if pd_s:
        m = _ISO_DATE.match(pd_s)
        if m:
            return [int(g) for g in m.groups() if g is not None]
    yr = _year_int(year)
    return [yr] if yr is not None else None


def expand_page_range(
    first_page: str | None, last_page: str | None
) -> tuple[str | None, str | None]:
    """Expand abbreviated end pages (e.g. ``("1267", "89")`` -> ``("1267", "1289")``)."""
    fp = _str(first_page)
    lp = _str(last_page)
    if fp is None or lp is None:
        return fp, lp
    if fp == lp:
        return fp, None
    mf = _LOCATOR.match(fp)
    ml = _LOCATOR.match(lp)
    if mf and ml and mf.group(1) == ml.group(1):
        d1, d2 = mf.group(2), ml.group(2)
        if len(d2) < len(d1):
            expanded = d1[: len(d1) - len(d2)] + d2
            if int(expanded) > int(d1):
                lp = mf.group(1) + expanded
    return fp, lp


def _parse_author_records(raw: Any) -> tuple[list[dict[str, str]], bool]:
    """Normalize structured author dicts or printed author strings into ``(authors, et_al)``."""
    if isinstance(raw, pd.DataFrame):
        raw = raw.to_dict("records") if len(raw) else []
    if isinstance(raw, list | tuple) and raw and all(isinstance(r, Mapping) for r in raw):
        out: list[dict[str, str]] = []
        for r in raw:
            fam = _str(r.get("family"))
            giv = _str(r.get("given"))
            lit = _str(r.get("literal"))
            if fam:
                item: dict[str, str] = {"family": fam}
                if giv:
                    item["given"] = giv
                out.append(item)
            elif lit:
                out.append({"literal": lit})
        return out, False

    s = _str(raw)
    if not s:
        return [], False
    has_et_al = bool(_ET_AL.search(s))
    s = _ET_AL.sub("", s).strip(" ,;&")
    if not s:
        return [], has_et_al

    # Split on semicolons first (standard bibr/CrossRef printed format: "Last, F.; Other, G.")
    if ";" in s:
        chunks = [c.strip() for c in s.split(";") if c.strip()]
    elif re.search(r"\s+(?:&|and)\s+", s):
        chunks = [c.strip() for c in re.split(r",?\s+(?:&|and)\s+", s) if c.strip()]
    else:
        chunks = [s]

    authors: list[dict[str, str]] = []
    for chunk in chunks:
        chunk = chunk.strip(" ,;")
        if not chunk:
            continue
        if "," in chunk:
            parts = [p.strip() for p in chunk.split(",", 1)]
            if parts[0]:
                entry: dict[str, str] = {"family": parts[0]}
                if len(parts) > 1 and parts[1]:
                    entry["given"] = parts[1]
                authors.append(entry)
        else:
            words = chunk.split()
            if len(words) == 2 and all(w[0].isupper() for w in words):
                authors.append({"given": words[0], "family": words[1]})
            else:
                authors.append({"literal": chunk})
    return authors, has_et_al


def _best_bib_matches(paper: Paper) -> dict[Any, dict[str, Any]]:
    """Map ``bib_id`` -> best ``bib_match`` row (prefers Crossref, then highest score)."""
    bm = paper.get("bib_match")
    if not isinstance(bm, pd.DataFrame) or not len(bm) or "bib_id" not in bm.columns:
        return {}
    best: dict[Any, tuple[tuple[int, float], dict[str, Any]]] = {}
    for row in bm.to_dict("records"):
        bid = row.get("bib_id")
        if bid is None or pd.isna(bid):
            continue
        svc = row.get("service")
        is_cr = 1 if isinstance(svc, str) and svc.lower() == "crossref" else 0
        sc = row.get("score")
        score = float(sc) if isinstance(sc, int | float) and not pd.isna(sc) else -1.0
        rank = (is_cr, score)
        cur = best.get(bid)
        if cur is None or rank > cur[0]:
            best[bid] = (rank, {str(k): v for k, v in row.items()})
    return {k: v[1] for k, v in best.items()}


def _v13_bib_authors(paper: Paper) -> dict[Any, list[dict[str, str]]]:
    """Map ``bib_id`` -> ordered author dicts from bibr 13.0 ``bib_author``."""
    ba = paper.get("bib_author")
    if not isinstance(ba, pd.DataFrame) or not len(ba) or "bib_id" not in ba.columns:
        return {}
    df = ba.sort_values("position", kind="stable") if "position" in ba.columns else ba
    out: dict[Any, list[dict[str, str]]] = {}
    for row in df.to_dict("records"):
        bid = row.get("bib_id")
        if bid is None or pd.isna(bid):
            continue
        fam = _str(row.get("family"))
        giv = _str(row.get("given"))
        lit = _str(row.get("literal"))
        if fam:
            item: dict[str, str] = {"family": fam}
            if giv:
                item["given"] = giv
            out.setdefault(bid, []).append(item)
        elif lit:
            out.setdefault(bid, []).append({"literal": lit})
    return out


def _resolve_type(
    bib_type: str | None,
    container: str | None,
    volume: str | None,
    issue: str | None,
    first_page: str | None,
) -> str:
    if bib_type:
        low = bib_type.strip().lower().replace("-", "_").replace(" ", "_")
        if low in _TYPES:
            return low
    if container and (volume or issue or first_page):
        return "journal_article"
    return "other"


def _ascii_slug(text: str) -> str:
    s = unicodedata.normalize("NFKD", text.translate(_SPECIAL))
    return re.sub(r"[^A-Za-z0-9]", "", s)


def _cite_key(
    authors: list[dict[str, str]], year: int | None, fallback_idx: int, used: set[str]
) -> str:
    lead = ""
    if authors:
        first = authors[0]
        lead = _ascii_slug(first.get("family") or first.get("literal") or "")
    base = f"{lead or 'ref'}{year if year is not None else fallback_idx}"
    if base not in used:
        used.add(base)
        return base
    for n in range(26):
        cand = f"{base}{chr(ord('a') + n)}"
        if cand not in used:
            used.add(cand)
            return cand
    k = 2
    while f"{base}_{k}" in used:
        k += 1
    cand = f"{base}_{k}"
    used.add(cand)
    return cand


def _collect_entries(paper: Any, prefer: PreferMode = "printed") -> list[dict[str, Any]]:
    if prefer not in ("printed", "record"):
        raise ValueError(f"prefer must be 'printed' or 'record', got {prefer!r}")
    entries: list[dict[str, Any]] = []
    used_keys: set[str] = set()
    seq = 0
    for p in _papers(paper):
        bib = p.get("bib")
        if not isinstance(bib, pd.DataFrame) or not len(bib):
            continue
        matches = _best_bib_matches(p) if prefer == "record" else {}
        ba_map = _v13_bib_authors(p)
        for row in bib.to_dict("records"):
            seq += 1
            bid = row.get("bib_id")
            match = matches.get(bid) if prefer == "record" else None

            def pick(
                field: str, _row: Mapping[Any, Any] = row, _match: dict[str, Any] | None = match
            ) -> Any:
                if _match is not None:
                    mv = _match.get(field)
                    if _str(mv) is not None:
                        return mv
                return _row.get(field)

            # Authors: record authors (prefer="record") -> v13 bib_author -> bib.authors string
            authors: list[dict[str, str]] = []
            et_al = False
            if match is not None and match.get("authors") is not None:
                authors, et_al = _parse_author_records(match.get("authors"))
            if not authors and bid in ba_map:
                authors = list(ba_map[bid])
                raw_a = _str(row.get("authors"))
                et_al = bool(raw_a and _ET_AL.search(raw_a))
            if not authors:
                authors, et_al = _parse_author_records(row.get("authors"))

            title = _str(pick("title"))
            container = _str(pick("container"))
            volume = _str(pick("volume"))
            issue = _str(pick("issue"))
            fp, lp = expand_page_range(_str(pick("first_page")), _str(pick("last_page")))
            doi = _clean_doi(pick("doi"))
            url = _str(pick("url"))
            publisher = _str(pick("publisher"))
            issn = _str(pick("issn"))
            isbn = _str(pick("isbn"))
            dparts = _date_parts(pick("published_date"), pick("year"))
            yr = dparts[0] if dparts else None
            btype_raw = _str(pick("bib_type"))
            if btype_raw == "other" and _str(row.get("bib_type")):
                btype_raw = _str(row.get("bib_type"))
            btype = _resolve_type(btype_raw, container, volume, issue, fp)
            key = _cite_key(authors, yr, seq, used_keys)
            entries.append(
                {
                    "id": key,
                    "bib_id": bid,
                    "bib_type": btype,
                    "authors": authors,
                    "et_al": et_al,
                    "title": title,
                    "container": container,
                    "volume": volume,
                    "issue": issue,
                    "first_page": fp,
                    "last_page": lp,
                    "date_parts": dparts,
                    "year": yr,
                    "doi": doi,
                    "url": url,
                    "publisher": publisher,
                    "issn": issn,
                    "isbn": isbn,
                }
            )
    return entries


def _bibtex_escape(text: str) -> str:
    return _BIBTEX_ESCAPE_RX.sub(lambda m: _BIBTEX_ESCAPES[m.group(0)], text)


def _bibtex_author_str(authors: list[dict[str, str]], et_al: bool) -> str | None:
    parts: list[str] = []
    for a in authors:
        if "literal" in a:
            parts.append("{" + _bibtex_escape(a["literal"]) + "}")
        elif "given" in a:
            parts.append(f"{_bibtex_escape(a['family'])}, {_bibtex_escape(a['given'])}")
        else:
            parts.append(_bibtex_escape(a["family"]))
    if et_al:
        parts.append("others")
    return " and ".join(parts) if parts else None


def paper_to_csl_json(paper: Any, *, prefer: PreferMode = "printed") -> list[dict[str, Any]]:
    """Convert the references of *paper* into a CSL-JSON item list."""
    items: list[dict[str, Any]] = []
    for e in _collect_entries(paper, prefer=prefer):
        csl_type = _TYPES[e["bib_type"]][0]
        item: dict[str, Any] = {"id": e["id"], "type": csl_type}
        if e["title"]:
            item["title"] = e["title"]
        if e["authors"]:
            item["author"] = e["authors"]
        if e["date_parts"]:
            item["issued"] = {"date-parts": [e["date_parts"]]}
        if e["container"]:
            item["container-title"] = e["container"]
        if e["volume"]:
            item["volume"] = e["volume"]
        if e["issue"]:
            item["issue"] = e["issue"]
        if e["first_page"]:
            item["page"] = (
                f"{e['first_page']}-{e['last_page']}" if e["last_page"] else e["first_page"]
            )
        if e["doi"]:
            item["DOI"] = e["doi"]
        if e["url"]:
            item["URL"] = e["url"]
        if e["publisher"]:
            item["publisher"] = e["publisher"]
        if e["issn"]:
            item["ISSN"] = e["issn"]
        if e["isbn"]:
            item["ISBN"] = e["isbn"]
        items.append(item)
    return items


def paper_to_bibtex(paper: Any, *, prefer: PreferMode = "printed") -> str:
    """Render the references of *paper* as a BibTeX string."""
    blocks: list[str] = []
    for e in _collect_entries(paper, prefer=prefer):
        btype = _TYPES[e["bib_type"]][1]
        fields: list[tuple[str, str]] = []
        auth = _bibtex_author_str(e["authors"], e["et_al"])
        if auth:
            fields.append(("author", auth))
        if e["title"]:
            fields.append(("title", _bibtex_escape(e["title"])))
        if e["container"]:
            ckey = "booktitle" if btype in ("incollection", "inproceedings") else "journal"
            fields.append((ckey, _bibtex_escape(e["container"])))
        if e["year"] is not None:
            fields.append(("year", str(e["year"])))
        if e["volume"]:
            fields.append(("volume", _bibtex_escape(e["volume"])))
        if e["issue"]:
            fields.append(("number", _bibtex_escape(e["issue"])))
        if e["first_page"]:
            pg = f"{e['first_page']}--{e['last_page']}" if e["last_page"] else e["first_page"]
            fields.append(("pages", _bibtex_escape(pg)))
        if e["publisher"]:
            fields.append(("publisher", _bibtex_escape(e["publisher"])))
        if e["doi"]:
            fields.append(("doi", _bibtex_escape(e["doi"])))
        if e["url"]:
            fields.append(("url", _bibtex_escape(e["url"])))
        if e["issn"]:
            fields.append(("issn", _bibtex_escape(e["issn"])))
        if e["isbn"]:
            fields.append(("isbn", _bibtex_escape(e["isbn"])))
        body = ",\n".join(f"  {k} = {{{v}}}" for k, v in fields)
        blocks.append(f"@{btype}{{{e['id']},\n{body}\n}}" if body else f"@{btype}{{{e['id']}}}")
    return ("\n\n".join(blocks) + "\n") if blocks else ""


def paper_to_ris(paper: Any, *, prefer: PreferMode = "printed") -> str:
    """Render the references of *paper* as an RIS string."""
    blocks: list[str] = []
    for e in _collect_entries(paper, prefer=prefer):
        ris_type = _TYPES[e["bib_type"]][2]
        lines = [f"TY  - {ris_type}"]
        for a in e["authors"]:
            if "literal" in a:
                lines.append(f"AU  - {a['literal']}")
            elif "given" in a:
                lines.append(f"AU  - {a['family']}, {a['given']}")
            else:
                lines.append(f"AU  - {a['family']}")
        if e["title"]:
            lines.append(f"TI  - {e['title']}")
        if e["container"]:
            lines.append(f"T2  - {e['container']}")
        if e["year"] is not None:
            lines.append(f"PY  - {e['year']}")
        if e["volume"]:
            lines.append(f"VL  - {e['volume']}")
        if e["issue"]:
            lines.append(f"IS  - {e['issue']}")
        if e["first_page"]:
            lines.append(f"SP  - {e['first_page']}")
        if e["last_page"]:
            lines.append(f"EP  - {e['last_page']}")
        if e["publisher"]:
            lines.append(f"PB  - {e['publisher']}")
        if e["doi"]:
            lines.append(f"DO  - {e['doi']}")
        if e["url"]:
            lines.append(f"UR  - {e['url']}")
        if e["issn"] or e["isbn"]:
            lines.append(f"SN  - {e['issn'] or e['isbn']}")
        lines.append("ER  - ")
        blocks.append("\n".join(lines))
    return ("\n\n".join(blocks) + "\n") if blocks else ""


def _normalize_format(fmt: str, path: str | Path | None) -> ReferenceFormat:
    low = fmt.strip().lower()
    if low == "auto":
        if path is not None:
            ext = Path(path).suffix.lower()
            if ext == ".ris":
                return "ris"
            if ext == ".json":
                return "csl-json"
        return "bibtex"
    resolved = _FORMAT_ALIASES.get(low)
    if resolved is None:
        raise ValueError(f"Unknown reference export format {fmt!r}; expected one of {FORMATS}.")
    return resolved


def export_references(
    paper: Any,
    fmt: str = "auto",
    *,
    path: str | Path | None = None,
    prefer: PreferMode = "printed",
) -> str:
    """Export the references of *paper* to BibTeX, RIS, or CSL-JSON.

    When *fmt* is ``"auto"``, infers the format from *path*'s extension (``.bib``,
    ``.ris``, ``.json``) or defaults to ``"bibtex"``. If *path* is given, writes
    the rendered text to that file and returns it.
    """
    resolved = _normalize_format(fmt, path)
    if resolved == "bibtex":
        text = paper_to_bibtex(paper, prefer=prefer)
    elif resolved == "ris":
        text = paper_to_ris(paper, prefer=prefer)
    else:
        text = (
            json.dumps(paper_to_csl_json(paper, prefer=prefer), indent=2, ensure_ascii=False) + "\n"
        )
    if path is not None:
        dest = Path(path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
    return text
