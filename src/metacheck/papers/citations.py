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
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
}
_BIBTEX_ESCAPE_RX = re.compile(r"[\\{}%&$#_~^]")
_BIBTEX_MONTHS: tuple[str, ...] = (
    "jan",
    "feb",
    "mar",
    "apr",
    "may",
    "jun",
    "jul",
    "aug",
    "sep",
    "oct",
    "nov",
    "dec",
)
_BIBTEX_AND_COMMA = re.compile(r"\band\b|,", re.IGNORECASE)
_SERVICE_NAMES: dict[str, str] = {
    "crossref": "Crossref",
    "openalex": "OpenAlex",
    "datacite": "DataCite",
    "doi.org": "doi.org",
    "openlibrary": "Open Library",
    "ror": "ROR",
}
_NOTICE_WORDS: dict[str, tuple[str, str]] = {
    "retraction": ("retraction", "retracted"),
    "partial_retraction": ("partial retraction", "partly retracted"),
    "withdrawal": ("withdrawal", "withdrawn"),
    "removal": ("removal", "removed"),
}
_FIELD_WORDS: dict[str, str] = {"first_page": "pages", "last_page": "pages", "container": "journal"}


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
            parts = [int(g) for g in m.groups() if g is not None]
            if len(parts) >= 2 and not (1 <= parts[1] <= 12):
                parts = parts[:1]
            if len(parts) >= 3 and not (1 <= parts[2] <= 31):
                parts = parts[:2]
            return parts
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
    if mf and ml and (mf.group(1) == ml.group(1) or not ml.group(1)):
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


def _bib_checks(paper: Paper) -> dict[Any, dict[str, Any]]:
    """Map ``bib_id`` -> ``bib_check`` row when present on *paper*."""
    bc = paper.get("bib_check")
    if isinstance(bc, pd.DataFrame) and len(bc) and "bib_id" in bc.columns:
        return {
            row["bib_id"]: {str(k): v for k, v in row.items()}
            for row in bc.to_dict("records")
            if row.get("bib_id") is not None and not pd.isna(row.get("bib_id"))
        }
    if isinstance(bc, list):
        return {
            row["bib_id"]: dict(row)
            for row in bc
            if isinstance(row, Mapping) and row.get("bib_id") is not None
        }
    return {}


def _check_notes(check: Mapping[str, Any] | None) -> list[str]:
    if not check:
        return []
    service = _SERVICE_NAMES.get(str(check.get("service")), "registry")
    status = _str(check.get("status"))
    notes: list[str] = []
    if status == "fields_disagree":
        fields: list[str] = []
        for note in check.get("notes") or []:
            name = note.get("field") if isinstance(note, Mapping) else None
            if isinstance(name, str):
                word = _FIELD_WORDS.get(name, name.replace("_", " "))
                if word not in fields:
                    fields.append(word)
        record = f"the {service} record" if check.get("service") else "the record its DOI names"
        detail = f" ({', '.join(fields)})" if fields else ""
        notes.append(f"bibr reference check: differs from {record}{detail}")
    elif status == "doi_unregistered":
        notes.append("bibr reference check: doi.org says the printed DOI does not exist")
    elif status == "not_found":
        notes.append("bibr reference check: not found in Crossref")
    retraction = check.get("retraction")
    if isinstance(retraction, Mapping):
        noun, done = _NOTICE_WORDS.get(str(retraction.get("type")), _NOTICE_WORDS["retraction"])
        notice = f"a {noun} notice"
        if _str(retraction.get("date")):
            notice += f" dated {_str(retraction.get('date'))}"
        rdoi = _clean_doi(retraction.get("doi"))
        if rdoi:
            notice += f", https://doi.org/{rdoi}"
        if status == "matched":
            notes.append(f"bibr reference check: {done} (the {service} record lists {notice})")
        else:
            notes.append(
                f"bibr reference check: the {service} record matched to this reference "
                f"lists {notice}"
            )
    return notes


def _cite_key(
    authors: list[dict[str, str]],
    year: int | None,
    fallback_idx: int,
    used: set[str],
    *,
    in_press: bool = False,
) -> str:
    lead = ""
    if authors:
        first = authors[0]
        lead = _ascii_slug(first.get("family") or first.get("literal") or first.get("given") or "")[
            :40
        ]
    when = str(year) if year is not None else ("inpress" if in_press else str(fallback_idx))
    base = f"{lead or 'ref'}{when}"
    if base.casefold() not in used:
        used.add(base.casefold())
        return base
    for n in range(26):
        cand = f"{base}{chr(ord('a') + n)}"
        if cand.casefold() not in used:
            used.add(cand.casefold())
            return cand
    k = 2
    while f"{base}_{k}".casefold() in used:
        k += 1
    cand = f"{base}_{k}"
    used.add(cand.casefold())
    return cand


def _collect_entries(
    paper: Any, prefer: PreferMode = "printed", *, check_note: bool = True
) -> list[dict[str, Any]]:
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
        checks = _bib_checks(p)
        ba_map = _v13_bib_authors(p)
        for row in bib.to_dict("records"):
            seq += 1
            bid = row.get("bib_id")
            match = matches.get(bid) if prefer == "record" else None
            check = checks.get(bid)

            def pick(
                field: str, _row: Mapping[Any, Any] = row, _match: dict[str, Any] | None = match
            ) -> Any:
                if _match is not None:
                    mv = _match.get(field)
                    if _str(mv) is not None:
                        return mv
                return _row.get(field)

            # Authors: record author/authors (prefer="record") -> v13 bib_author -> bib.authors
            authors: list[dict[str, str]] = []
            et_al = False
            if match is not None:
                raw_m_auth = match.get("author")
                if raw_m_auth is None:
                    raw_m_auth = match.get("authors")
                if raw_m_auth is not None:
                    authors, et_al = _parse_author_records(raw_m_auth)
            if not authors and bid in ba_map:
                authors = list(ba_map[bid])
                raw_a = _str(row.get("authors"))
                et_al = bool(raw_a and _ET_AL.search(raw_a))
            if not authors:
                authors, et_al = _parse_author_records(row.get("authors"))

            editors: list[dict[str, str]] = []
            editors_et_al = False
            if match is not None:
                raw_m_ed = match.get("editor")
                if raw_m_ed is None:
                    raw_m_ed = match.get("editors")
                if raw_m_ed is not None:
                    editors, editors_et_al = _parse_author_records(raw_m_ed)
            if not editors:
                editors, editors_et_al = _parse_author_records(row.get("editors"))

            title = _str(pick("title"))
            container = _str(pick("container"))
            series = _str(row.get("series"))
            edition = _str(pick("edition"))
            version = _str(pick("version"))
            volume = _str(pick("volume"))
            issue = _str(pick("issue"))
            fp, lp = expand_page_range(_str(pick("first_page")), _str(pick("last_page")))
            doi = _clean_doi(pick("doi"))
            url = _str(pick("url"))
            pmid = _str(row.get("pmid"))
            arxiv = _str(row.get("arxiv"))
            access_date = _str(row.get("access_date"))
            publisher = _str(pick("publisher"))
            issn = _str(pick("issn"))
            isbn = _str(pick("isbn"))
            dparts = _date_parts(pick("published_date"), pick("year"))
            yr = dparts[0] if dparts else None
            month = dparts[1] if dparts and len(dparts) >= 2 and 1 <= dparts[1] <= 12 else None
            day = dparts[2] if dparts and len(dparts) >= 3 and 1 <= dparts[2] <= 31 else None
            in_press = bool(row.get("is_in_press") is True) and yr is None
            btype_raw = _str(pick("bib_type"))
            if btype_raw == "other" and _str(row.get("bib_type")):
                btype_raw = _str(row.get("bib_type"))
            btype = _resolve_type(btype_raw, container, volume, issue, fp)
            notes: list[str] = []
            printed_note = _str(row.get("note"))
            if printed_note:
                notes.append(printed_note)
            if check_note:
                notes.extend(_check_notes(check))
            key = _cite_key(authors, yr, seq, used_keys, in_press=in_press)
            entries.append(
                {
                    "id": key,
                    "bib_id": bid,
                    "bib_type": btype,
                    "authors": authors,
                    "et_al": et_al,
                    "editors": editors,
                    "editors_et_al": editors_et_al,
                    "title": title,
                    "container": container,
                    "series": series,
                    "edition": edition,
                    "version": version,
                    "volume": volume,
                    "issue": issue,
                    "first_page": fp,
                    "last_page": lp,
                    "date_parts": dparts,
                    "year": yr,
                    "month": month,
                    "day": day,
                    "in_press": in_press,
                    "doi": doi,
                    "url": url,
                    "pmid": pmid,
                    "arxiv": arxiv,
                    "access_date": access_date,
                    "publisher": publisher,
                    "issn": issn,
                    "isbn": isbn,
                    "notes": notes,
                }
            )
    return entries


def _bibtex_escape(text: str) -> str:
    return _BIBTEX_ESCAPE_RX.sub(lambda m: _BIBTEX_ESCAPES[m.group(0)], text)


def _bibtex_verbatim(text: str) -> str:
    cleaned = "".join(text.split())
    return cleaned.replace("\\", "%5C").replace("{", "%7B").replace("}", "%7D").replace("^", "%5E")


def _bibtex_author_str(authors: list[dict[str, str]], et_al: bool) -> str | None:
    def _part(s: str) -> str:
        esc = _bibtex_escape(s)
        return "{" + esc + "}" if _BIBTEX_AND_COMMA.search(s) else esc

    parts: list[str] = []
    for a in authors:
        if "literal" in a:
            parts.append("{" + _bibtex_escape(a["literal"]) + "}")
        elif "given" in a:
            parts.append(f"{_part(a['family'])}, {_part(a['given'])}")
        else:
            parts.append(_part(a["family"]))
    if et_al:
        parts.append("others")
    return " and ".join(parts) if parts else None


def paper_to_csl_json(
    paper: Any, *, prefer: PreferMode = "printed", check_note: bool = True
) -> list[dict[str, Any]]:
    """Convert the references of *paper* into a CSL-JSON item list."""
    items: list[dict[str, Any]] = []
    for e in _collect_entries(paper, prefer=prefer, check_note=check_note):
        csl_type = _TYPES[e["bib_type"]][0]
        item: dict[str, Any] = {"id": e["id"], "citation-key": e["id"], "type": csl_type}
        if e["title"]:
            item["title"] = e["title"]
        if e["authors"]:
            item["author"] = e["authors"]
        if e["editors"]:
            item["editor"] = e["editors"]
        if e["date_parts"]:
            item["issued"] = {"date-parts": [e["date_parts"]]}
        if e["in_press"]:
            item["status"] = "in press"
        if e["container"]:
            item["container-title"] = e["container"]
        if e["series"]:
            item["collection-title"] = e["series"]
        if e["edition"]:
            item["edition"] = e["edition"]
        if e["version"]:
            item["version"] = e["version"]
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
        if e["pmid"]:
            item["PMID"] = e["pmid"]
        if e["access_date"]:
            aparts = _date_parts(e["access_date"], None)
            item["accessed"] = {"date-parts": [aparts]} if aparts else {"raw": e["access_date"]}
        if e["publisher"]:
            item["publisher"] = e["publisher"]
        if e["issn"]:
            item["ISSN"] = e["issn"]
        if e["isbn"]:
            item["ISBN"] = e["isbn"]
        notes = list(e["notes"])
        if e["arxiv"]:
            notes.append(f"arXiv: {e['arxiv']}")
        if notes:
            item["note"] = "\n".join(notes)
        items.append(item)
    return items


def paper_to_bibtex(paper: Any, *, prefer: PreferMode = "printed", check_note: bool = True) -> str:
    """Render the references of *paper* as a BibTeX string."""
    blocks: list[str] = []
    for e in _collect_entries(paper, prefer=prefer, check_note=check_note):
        btype = _TYPES[e["bib_type"]][1]
        fields: list[tuple[str, str]] = []
        auth = _bibtex_author_str(e["authors"], e["et_al"])
        if auth:
            fields.append(("author", "{" + auth + "}"))
        ed = _bibtex_author_str(e["editors"], e["editors_et_al"])
        if ed:
            fields.append(("editor", "{" + ed + "}"))
        if e["title"]:
            fields.append(("title", "{" + _bibtex_escape(e["title"]) + "}"))
        container, series, publisher = e["container"], e["series"], e["publisher"]
        if e["bib_type"] in ("journal_article", "article"):
            if container:
                fields.append(("journal", "{" + _bibtex_escape(container) + "}"))
        elif e["bib_type"] in ("book_chapter", "conference_paper"):
            if container:
                fields.append(("booktitle", "{" + _bibtex_escape(container) + "}"))
        elif e["bib_type"] == "book":
            series = series or container
        elif e["bib_type"] == "report":
            inst = publisher or container
            if inst:
                fields.append(("institution", "{" + _bibtex_escape(inst) + "}"))
            if publisher:
                series = series or container
            publisher = None
        elif e["bib_type"] == "thesis":
            school = publisher or container
            if school:
                fields.append(("school", "{" + _bibtex_escape(school) + "}"))
            publisher = None
        elif container:
            fields.append(("howpublished", "{" + _bibtex_escape(container) + "}"))
        if series:
            fields.append(("series", "{" + _bibtex_escape(series) + "}"))
        if e["edition"]:
            fields.append(("edition", "{" + _bibtex_escape(e["edition"]) + "}"))
        if publisher:
            fields.append(("publisher", "{" + _bibtex_escape(publisher) + "}"))
        if e["year"] is not None:
            fields.append(("year", "{" + str(e["year"]) + "}"))
        if e["month"] is not None:
            fields.append(("month", _BIBTEX_MONTHS[e["month"] - 1]))
        if e["volume"]:
            fields.append(("volume", "{" + _bibtex_escape(e["volume"]) + "}"))
        if e["issue"]:
            fields.append(("number", "{" + _bibtex_escape(e["issue"]) + "}"))
        if e["first_page"]:
            pg = f"{e['first_page']}--{e['last_page']}" if e["last_page"] else e["first_page"]
            fields.append(("pages", "{" + _bibtex_escape(pg) + "}"))
        if e["doi"]:
            fields.append(("doi", "{" + _bibtex_verbatim(e["doi"]) + "}"))
        if e["url"]:
            fields.append(("url", "{" + _bibtex_verbatim(e["url"]) + "}"))
        if e["access_date"] and _ISO_DATE.match(e["access_date"]):
            fields.append(("urldate", "{" + _bibtex_escape(e["access_date"]) + "}"))
        if e["pmid"]:
            fields.append(("pmid", "{" + _bibtex_escape(e["pmid"]) + "}"))
        if e["arxiv"]:
            fields.append(("eprint", "{" + _bibtex_verbatim(e["arxiv"]) + "}"))
            fields.append(("eprinttype", "{arxiv}"))
            fields.append(("archiveprefix", "{arXiv}"))
        if e["version"]:
            fields.append(("version", "{" + _bibtex_escape(e["version"]) + "}"))
        if e["in_press"]:
            fields.append(("pubstate", "{inpress}"))
        if e["issn"]:
            fields.append(("issn", "{" + _bibtex_escape(e["issn"]) + "}"))
        if e["isbn"]:
            fields.append(("isbn", "{" + _bibtex_escape(e["isbn"]) + "}"))
        if e["notes"]:
            fields.append(("note", "{" + _bibtex_escape("; ".join(e["notes"])) + "}"))
        body = ",\n".join(f"  {k} = {v}" for k, v in fields)
        blocks.append(f"@{btype}{{{e['id']},\n{body}\n}}" if body else f"@{btype}{{{e['id']}}}")
    return ("\n\n".join(blocks) + "\n") if blocks else ""


def paper_to_ris(paper: Any, *, prefer: PreferMode = "printed", check_note: bool = True) -> str:
    """Render the references of *paper* as an RIS string."""
    blocks: list[str] = []
    for e in _collect_entries(paper, prefer=prefer, check_note=check_note):
        ris_type = _TYPES[e["bib_type"]][2]
        lines = [f"TY  - {ris_type}"]
        for a in e["authors"]:
            if "literal" in a:
                lines.append(f"AU  - {a['literal']}")
            elif "given" in a:
                lines.append(f"AU  - {a['family']}, {a['given']}")
            else:
                lines.append(f"AU  - {a['family']}")
        for ed in e["editors"]:
            if "literal" in ed:
                lines.append(f"ED  - {ed['literal']}")
            elif "given" in ed:
                lines.append(f"ED  - {ed['family']}, {ed['given']}")
            else:
                lines.append(f"ED  - {ed['family']}")
        if e["title"]:
            lines.append(f"TI  - {e['title']}")
        if e["container"]:
            lines.append(f"T2  - {e['container']}")
        if e["series"]:
            lines.append(f"T3  - {e['series']}")
        if e["year"] is not None:
            lines.append(f"PY  - {e['year']}")
        if e["year"] is not None and e["month"] is not None:
            day_s = f"/{e['day']:02d}" if e["day"] is not None else ""
            lines.append(f"DA  - {e['year']}/{e['month']:02d}{day_s}")
        if e["volume"]:
            lines.append(f"VL  - {e['volume']}")
        if e["issue"]:
            lines.append(f"IS  - {e['issue']}")
        if e["first_page"]:
            lines.append(f"SP  - {e['first_page']}")
        if e["last_page"]:
            lines.append(f"EP  - {e['last_page']}")
        if e["edition"]:
            lines.append(f"ET  - {e['edition']}")
        if e["publisher"]:
            lines.append(f"PB  - {e['publisher']}")
        if e["doi"]:
            lines.append(f"DO  - {e['doi']}")
        if e["url"]:
            lines.append(f"UR  - {e['url']}")
        if e["issn"] or e["isbn"]:
            lines.append(f"SN  - {e['issn'] or e['isbn']}")
        notes = list(e["notes"])
        if e["in_press"]:
            notes.append("In press")
        if e["pmid"]:
            notes.append(f"PMID: {e['pmid']}")
        if e["arxiv"]:
            notes.append(f"arXiv: {e['arxiv']}")
        lines.extend(f"N1  - {note}" for note in notes)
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
    format: str | None = None,
    path: str | Path | None = None,
    prefer: PreferMode = "printed",
    check_note: bool = True,
) -> str:
    """Export the references of *paper* to BibTeX, RIS, or CSL-JSON.

    When *fmt* (or its R-parity alias *format*) is ``"auto"``, infers the format
    from *path*'s extension (``.bib``, ``.ris``, ``.json``) or defaults to
    ``"bibtex"``. If *path* is given, writes the rendered text to that file and
    returns it.
    """
    if format is not None:
        if fmt != "auto" and fmt != format:
            raise TypeError("Specify either 'fmt' or 'format', not both.")
        fmt = format
    resolved = _normalize_format(fmt, path)
    if resolved == "bibtex":
        text = paper_to_bibtex(paper, prefer=prefer, check_note=check_note)
    elif resolved == "ris":
        text = paper_to_ris(paper, prefer=prefer, check_note=check_note)
    else:
        text = (
            json.dumps(
                paper_to_csl_json(paper, prefer=prefer, check_note=check_note),
                indent=2,
                ensure_ascii=False,
            )
            + "\n"
        )
    if path is not None:
        dest = Path(path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
    return text
