"""Whose deposit is each repository link? Port of ``R/repo-ownership.R`` (metacheck #634).

repo_check() finds repository links in a paper. Some hold the authors' own data, code or
materials, made for this paper or earlier; others hold other people's data or code that the paper
reuses; and some are not deposits at all (a preprint or other publication).
:func:`_repo_ownership` tells these apart without a language model, from four kinds of
information:

- the sentence or reference that cites the link (the paper's own text);
- the deposit's own record, from the request that lists its files: who made it (names, ORCID
  iDs), its title, description, type, the papers it names, and its dates;
- the paper's own record: its authors' names, ORCID iDs and affiliations, its title and DOI;
- the deposit's files: a software package's layout, installation instructions in its README,
  file names that share words with the paper.

Each link gets a label -- ``own_this`` (made by the authors for this paper),
``own_earlier_data`` / ``own_earlier_code`` (the authors' own, from earlier work),
``others_data`` / ``others_code`` (made by other people), ``unconfirmed`` (a link only DataCite
gives, without enough evidence of whose it is) and ``not_data`` (not a deposit: a preprint, an
article, a manuscript) -- with the group (``own``, ``others``, ``unconfirmed``, ``not_data``) and
the step that decided it. repo_check() adds one more, ``preregistration``
(:func:`_own_preregistrations`).
"""

from __future__ import annotations

import datetime as dt
import functools
import math
import re
import unicodedata
import warnings
from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np
import pandas as pd

from metacheck._r import grepl, gsub, regextract_all, sub, trimws
from metacheck._values import is_missing

# ---- small helpers ---------------------------------------------------------------------------


def _na(v: Any) -> bool:
    if isinstance(v, list | tuple | dict | pd.DataFrame | pd.Series):
        return False
    return bool(is_missing(v))


def _chr(v: Any) -> str | None:
    """``as.character()`` of one value (``None`` for NA)."""
    if _na(v):
        return None
    if isinstance(v, str):
        return v
    if isinstance(v, bool | np.bool_):
        return "TRUE" if v else "FALSE"
    if isinstance(v, float | np.floating) and float(v).is_integer() and abs(float(v)) < 1e15:
        return str(int(v))
    return str(v)


def _num(v: Any) -> float | None:
    """``suppressWarnings(as.numeric())`` of one value (``None`` for NA)."""
    if _na(v):
        return None
    try:
        f = float(str(v).strip()) if isinstance(v, str) else float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) else f


def _T(v: Any) -> bool:
    """``v %in% TRUE``."""
    return isinstance(v, bool | np.bool_) and bool(v)


def _F(v: Any) -> bool:
    """``v %in% FALSE``."""
    return isinstance(v, bool | np.bool_) and not bool(v)


def _split(s: str | None, pattern: str) -> list[str]:
    """``unlist(strsplit(s, pattern))``: a leading match gives "", a trailing one nothing."""
    if s is None or s == "":
        return []
    parts = re.split(pattern, s)
    if len(parts) > 1 and parts[-1] == "":
        parts.pop()
    return parts


def _unique(x: Sequence[Any]) -> list[Any]:
    return list(dict.fromkeys(x))


# iconv(x, "UTF-8", "ASCII//TRANSLIT", sub = ""): the letters glibc writes as more than one
# letter, or not as a base letter and an accent
_TRANSLIT = str.maketrans(
    {
        "ß": "ss",
        "æ": "ae",
        "Æ": "AE",
        "œ": "oe",
        "Œ": "OE",
        "ø": "o",
        "Ø": "O",
        "ł": "l",
        "Ł": "L",
        "đ": "d",
        "Đ": "D",
        "ð": "d",
        "Ð": "D",
        "þ": "th",
        "Þ": "TH",
        "ı": "i",
        "‘": "'",
        "’": "'",
        "“": '"',
        "”": '"',
        "–": "-",
        "—": "-",
    }
)


def _translit(x: str | None) -> str | None:
    """``iconv(x, "UTF-8", "ASCII//TRANSLIT", sub = "")``."""
    if x is None:
        return None
    s = unicodedata.normalize("NFKD", x.translate(_TRANSLIT))
    return s.encode("ascii", "ignore").decode("ascii")


def _own_ascii(x: Any) -> str | None:
    """Port of ``.own_ascii()``: text in plain small ASCII letters (``None`` for NA)."""
    s = _translit(_chr(x))
    return None if s is None else s.lower()


def _col(df: Any, name: str, n: int | None = None) -> list[Any]:
    """A column's values with NA as ``None``; all ``None`` when the table has no such column."""
    if isinstance(df, pd.DataFrame) and name in df.columns:
        return [None if _na(v) else v for v in df[name].tolist()]
    return [None] * (n if n is not None else (len(df) if isinstance(df, pd.DataFrame) else 0))


def _ser(values: Sequence[Any], kind: str) -> pd.Series:
    """A column of R's type *kind* ("chr", "lgl", "int", "dbl"; "na" for R's logical NA)."""
    vals = list(values)
    if kind == "chr":
        return pd.Series([_chr(v) for v in vals], dtype="string")
    if kind == "lgl":
        return pd.Series([None if _na(v) else bool(v) for v in vals], dtype="boolean")
    if kind == "int":
        return pd.Series([None if _na(v) else int(v) for v in vals], dtype="Int64")
    if kind == "dbl":
        return pd.Series([None if _na(v) else float(v) for v in vals], dtype="Float64")
    return pd.Series([None] * len(vals), dtype=object)


def _paper_of(paper: Any, pid: Any) -> Any:
    """``if (.is_paper_list(paper)) paper[[id]] else paper``."""
    from metacheck.papers.model import is_paper_list

    if is_paper_list(paper):
        try:
            return paper[pid]
        except (KeyError, IndexError, TypeError):
            return None
    return paper


def _r_order_keys(ids: Sequence[Any]) -> list[Any]:
    """The levels of ``factor(ids)``: the distinct non-missing values in R's sort order."""
    from metacheck._r import r_sorted

    return r_sorted(_unique([i for i in ids if not _na(i)]))


# ---- the paper ---------------------------------------------------------------------------------


def _own_paper_facts(paper: Any) -> dict[str, Any]:
    """Port of ``.own_paper_facts()``: the facts about a paper the rules compare a deposit with.

    Its title, DOI and abstract, its authors' family names, full names, ORCID iDs and
    affiliations, and its year (the newest year in its reference list, since a paper read from
    a PDF carries no date of its own).
    """
    from metacheck.fair.metadata import _FAIR_repo_authors

    au = _FAIR_repo_authors(paper)
    raw = getattr(paper, "author", None)
    fam: list[str] = []
    if isinstance(raw, pd.DataFrame) and "family" in raw.columns:
        fam = [str(_chr(v)) for v in raw["family"].tolist() if not _na(v)]
    # without Grobid's noise ("Hecker -Orcid"; #682)
    fam = [f for f in _own_fam_clean(fam) if f]
    orc: list[str] = []
    for o in _col(au, "orcid"):
        if o is not None:
            orc.extend(re.findall(r"\d{4}-\d{4}-\d{4}-\d{3}[0-9X]", str(o)))
    aff: list[str] = []
    for a in _col(au, "affiliation"):
        if a is not None:
            aff.extend(_split(str(a), r"[;\n\t]+"))
    # Include ROR / normalized organization names from affiliation_match and affiliation.ror
    am = getattr(paper, "affiliation_match", None)
    if isinstance(am, pd.DataFrame) and len(am):
        for col_name in ("name", "service_id"):
            if col_name in am.columns:
                aff.extend(
                    str(v).strip()
                    for v in am[col_name].tolist()
                    if isinstance(v, str) and v.strip()
                )
    at_raw = getattr(paper, "affiliation", None)
    if isinstance(at_raw, pd.DataFrame):
        # bibr gives the university as the author's institution; a hospital, institute or lab
        # below it, which can have made a deposit as well, is in the department
        for col_name in ("ror", "department"):
            if col_name in at_raw.columns:
                aff.extend(
                    str(v).strip()
                    for v in at_raw[col_name].tolist()
                    if isinstance(v, str) and v.strip()
                )
    aff = [a for a in _unique([str(trimws(a)) for a in aff]) if len(a) > 2]

    # Prefer declared publication/acceptance/submission date (info / info_match) over
    # fabricating a year from max(bib["year"]) + July 1.
    pub_date = _own_declared_date(paper)
    year: float | None = float(pub_date.year) if pub_date is not None else None
    if year is None:
        b = getattr(paper, "bib", None)
        yr: list[float] = []
        if isinstance(b, pd.DataFrame) and "year" in b.columns:
            this_year = dt.date.today().year
            yr = [y for y in (_num(v) for v in b["year"].tolist()) if y is not None]
            yr = [y for y in yr if 1900 <= y <= this_year]
        year = max(yr) if yr else None
        if year is not None:
            pub_date = dt.date(int(year), 7, 1)
    tx = getattr(paper, "text", None)
    se = getattr(paper, "section", None)
    abstract = ""
    if (
        isinstance(tx, pd.DataFrame)
        and isinstance(se, pd.DataFrame)
        and {"section_id", "section_type"} <= set(se.columns)
    ):
        types: dict[Any, Any] = {}
        for s_id, s_type in zip(
            se["section_id"].tolist(), se["section_type"].tolist(), strict=True
        ):
            types.setdefault(s_id, s_type)
        texts = [
            "NA" if _na(t) else str(t)
            for t, s in zip(_col(tx, "text"), _col(tx, "section_id"), strict=True)
            if types.get(s) == "abstract"
        ]
        abstract = " ".join(texts)
    if not abstract:
        from metacheck.papers.tables import _paper_abstract

        abstract = _paper_abstract(paper)

    from metacheck.papers.tables import _best_info_match_row, _paper_info_fallback

    def one(name: str) -> str | None:
        info = getattr(paper, "info", None)
        if isinstance(info, pd.DataFrame) and name in info.columns and len(info):
            v = info[name].tolist()[0]
            if isinstance(v, list | tuple):
                v = v[0] if v else None
            s = _chr(v)
            if s is not None and str(trimws(s)) != "":
                return s
        fb = _paper_info_fallback(paper, name)
        s = _chr(fb)
        return s if s is not None and str(trimws(s)) != "" else None

    full = ["NA" if n is None else str(n) for n in _col(au, "name") if n != ""]
    title = one("title")
    # a paper whose author table is empty (53 of 13,706 papers in 17 corpora) still names its
    # authors in the text, in 25 of them: the byline after the title, or "Correspondence ...
    # should be addressed to <name>" — or in info_match.author (Crossref/OpenAlex self-match)
    if not fam:
        match = _best_info_match_row(paper)
        m_auth = match.get("author") if match else None
        if isinstance(m_auth, list | tuple):
            for person in m_auth:
                if not isinstance(person, dict):
                    continue
                f_val = _chr(person.get("family"))
                g_val = _chr(person.get("given"))
                l_val = _chr(person.get("literal"))
                if f_val:
                    fam.append(f_val)
                    full.append(f"{g_val} {f_val}".strip() if g_val else f_val)
                elif l_val:
                    full.append(l_val)
            fam = [f for f in _own_fam_clean(fam) if f]
    if not fam:
        ta = _own_text_authors(paper, title)
        fam = ta["family"]
        full = [*full, *ta["full"]]
    doi = one("doi")
    return {
        "title": title,
        "doi": None if doi is None else doi.lower(),
        "family": fam,
        "full": full,
        "orcids": _unique(orc),
        "affiliations": aff,
        "year": year,
        "date": pub_date,
        "abstract": abstract,
    }


_ISO_DATE_RX = re.compile(r"^(\d{4})(?:-(\d{1,2})(?:-(\d{1,2}))?)?")


def _parse_iso_date(val: Any) -> dt.date | None:
    if val is None or _na(val):
        return None
    if isinstance(val, dt.date):
        return val
    s = str(val).strip()
    m = _ISO_DATE_RX.match(s)
    if not m:
        return None
    yr = int(m.group(1))
    if not (1900 <= yr <= dt.date.today().year + 1):
        return None
    mo = int(m.group(2)) if m.group(2) else 7
    day = int(m.group(3)) if m.group(3) else (15 if m.group(2) else 1)
    try:
        return dt.date(yr, mo, day)
    except ValueError:
        return dt.date(yr, 7, 1)


def _own_declared_date(paper: Any) -> dt.date | None:
    """Read publication/acceptance/submission date from ``info`` or ``info_match``."""
    from metacheck.papers.tables import _best_info_match_row

    info = getattr(paper, "info", None)
    if isinstance(info, pd.DataFrame) and len(info):
        for col in ("published_date", "accepted_date", "received_date"):
            if col in info.columns:
                parsed = _parse_iso_date(info[col].iloc[0])
                if parsed is not None:
                    return parsed
    match = _best_info_match_row(paper)
    if match:
        for key in ("published_date", "year"):
            parsed = _parse_iso_date(match.get(key))
            if parsed is not None:
                return parsed
    return None


_NAME = r"\p{Lu}[\p{L}'.-]+(?:\s+\p{Lu}[\p{L}'.-]*){1,3}"


def _own_text_authors(paper: Any, title: str | None = None) -> dict[str, list[str]]:
    """Port of ``.own_text_authors()``: the authors a paper with an empty author table names.

    The byline that follows the title in the first sentence ("Alexandre René 1,2,3 & André
    Longtin 3, 4, 5", each name followed by its affiliation numbers), and the person
    correspondence is addressed to. Returns full names and family names (the last word of each).
    """
    none: dict[str, list[str]] = {"full": [], "family": []}
    tx = getattr(paper, "text", None)
    if not isinstance(tx, pd.DataFrame) or not len(tx) or "text" not in tx.columns:
        return none
    s = ["" if v is None else str(v) for v in _col(tx, "text")]
    found: list[str] = []
    # the byline: names, each followed by affiliation numbers, after the title
    if title is not None and len(title) >= 20:
        t40 = title[:40]
        k = next((i for i, x in enumerate(s) if t40 in x), None)
        if k is not None:
            rest = s[k][s[k].index(t40) + len(title) :]
            by = regextract_all(
                "^\\s*(?:" + _NAME + "\\s*[0-9][0-9,*\\s]*(?:&|and|,)?\\s*)+", rest, perl=True
            )
            if by:
                found.extend(regextract_all(_NAME, by[0], perl=True))
    # "Correspondence and requests for materials should be addressed to <name>"
    corr = (
        "(?i:correspondence|requests for materials)[^.]{0,80}?(?i:addressed|sent) to:?\\s+(?:"
        + _NAME
        + ")(?:\\s*(?:,|or|and|&)\\s*"
        + _NAME
        + ")*"
    )
    for x in s:
        m = regextract_all(corr, x, perl=True)
        if not m:
            continue
        y = sub("^.*?(?i:addressed|sent) to:?\\s+", "", m[0], perl=True)
        found.extend(regextract_all(_NAME, y, perl=True))
    found = _unique([re.sub(r"[.]+$", "", str(trimws(f))) for f in found])
    found = [f for f in found if len(f) >= 4]
    if not found:
        return none
    family = [re.split(r"\s+", f)[-1] for f in found]
    return {"full": found, "family": _unique([f for f in family if len(f) >= 2])}


# ---- the paper's text around each link ---------------------------------------------------


def _own_core(h: Any) -> str | None:
    """Port of ``.own_core()``: the part of a link that identifies it, for finding it in a sentence.

    Without its scheme, ``dx.``, ``www.``, closing slashes and white space, in small letters.
    """
    if _na(h):
        return None
    s = re.sub(r"/+$", "", str(h))
    s = re.sub(r"^https?://(dx\.)?(www\.)?", "", s)
    return re.sub(r"\s", "", s).lower()


def _own_key(h: Sequence[Any]) -> list[str | None]:
    """Port of ``.own_key()``: one key for every form of one deposit's link.

    A DOI as written in a reference and as a link, an OSF project and its other forms (see
    ``_repo_link_same_key()``), so a lookup's record matches every form of its link (#644).
    """
    from metacheck.archives.link_versions import _repo_link_same_key

    vals = list(h)
    keep = [i for i, v in enumerate(vals) if not _na(v)]
    keys = _repo_link_same_key([vals[i] for i in keep]) if keep else []
    out: list[str | None] = [None] * len(vals)
    for i, k in zip(keep, keys, strict=True):
        out[i] = _own_core(k)
    return out


def _own_needle(h: Sequence[Any]) -> list[str | None]:
    """Port of ``.own_needle()``: what to look for in a sentence to find a link.

    The link's own words; for a sequence or expression archive's record (#660) its accession
    number, as papers name these deposits by number ("GSE149523") more than by link; for an
    address found by resolving a Handle (or another form of the link), the link the paper gave.
    """
    from metacheck.archives.handle import _repo_link_alias_of
    from metacheck.archives.seq import _seq_acc_of

    vals = list(h)
    acc = _seq_acc_of(vals)
    alias = _repo_link_alias_of(vals)
    out: list[str | None] = []
    for v, a, al in zip(vals, acc, alias, strict=True):
        archive = a is not None and bool(
            grepl(r"ncbi\.nlm\.nih\.gov/geo/|ebi\.ac\.uk/(ena|biostudies)", _chr(v))
        )
        if archive:
            out.append(str(a).lower())
        elif al is not None:
            out.append(_own_core(al))
        else:
            out.append(_own_core(v))
    return out


# A sentence citing a reference that says data or code are available there: the reference is
# where the paper shares them (also used for links to file-sharing services in the reference
# list, ``.file_share_cited_only()``; PCRE, matched ignoring case).
_own_avail_cite_rx = (
    r"\b(code|codes|scripts?|data|materials)\b[^.]{0,80}\b(are|is) (freely |publicly |openly )?"
    r"(available|deposited|accessible)"
    r"|\b(available|deposited) (online )?(on|at|in|via) "
    r"(zenodo|github|figshare|dryad|osf|the open science framework)"
)


def _own_citations(paper: Any) -> pd.DataFrame:
    """Which sentence cites which reference: ``bib_id`` and ``text_id`` (``.own_citations()``).

    From the paper's ``xref`` table: a bibr 12.x paper names the reference in ``target_id`` (its
    ``xref_type`` "bib"), an older one in ``xref_id`` (``xref_type`` "bibr" or "bib").
    """
    x = getattr(paper, "xref", None)
    if (
        not isinstance(x, pd.DataFrame)
        or not len(x)
        or not {"xref_id", "text_id", "xref_type"} <= set(x.columns)
    ):
        return pd.DataFrame(
            {"bib_id": pd.Series([], dtype="string"), "text_id": pd.Series([], dtype="Int64")}
        )
    if "target_id" in x.columns:
        x = x[(x["xref_type"] == "bib").fillna(False).astype(bool) & x["target_id"].notna()]
        return pd.DataFrame({"bib_id": x["target_id"].tolist(), "text_id": x["text_id"].tolist()})
    x = x[x["xref_type"].isin(["bibr", "bib"]).fillna(False).astype(bool)]
    return pd.DataFrame({"bib_id": x["xref_id"].tolist(), "text_id": x["text_id"].tolist()})


def _sections_of(paper: Any, tx: pd.DataFrame) -> tuple[list[Any], list[Any]]:
    """The section type and header of each sentence (NA where the sentence has no section)."""
    se = getattr(paper, "section", None)
    n = len(tx)
    if not isinstance(se, pd.DataFrame) or "section_id" not in se.columns:
        return [None] * n, [None] * n
    first: dict[Any, int] = {}
    for i, s in enumerate(se["section_id"].tolist()):
        first.setdefault(s, i)
    st, hd = _col(se, "section_type"), _col(se, "header")
    rows = [first.get(s) for s in _col(tx, "section_id")]
    return [None if r is None else st[r] for r in rows], [
        None if r is None else hd[r] for r in rows
    ]


def _paste0(*parts: Any) -> str:
    """``paste0()`` of single values: NA is written "NA"."""
    return "".join("NA" if _na(p) else str(p) for p in parts)


def _own_text_context(
    paper: Any, urls: Sequence[Any], resolved: pd.DataFrame | None = None
) -> pd.DataFrame:
    """Port of ``.own_text_context()``: the sentences of the main text holding each link.

    At most two sentences (``context``), their sections (``sections``, "type:header"), and
    whether those sentences cite other people's work (``cites_others``) or the authors' own
    (``cites_own``: a reference sharing a family name with them).

    *resolved*: the addresses a DOI in this paper leads to (``href``, ``doi``, ``text_id``, from
    :func:`~metacheck.archives.datacite.unknown_doi_links`). The sentences are then those with the
    DOI, or the one whose link it is, also when the link stands on a word such as "here".
    """
    urls = list(urls)
    n = len(urls)
    context: list[Any] = [None] * n
    sections: list[Any] = [None] * n
    cites_others: list[Any] = [None] * n
    cites_own: list[Any] = [None] * n
    tx = getattr(paper, "text", None)
    if n and isinstance(tx, pd.DataFrame) and len(tx):
        texts = _col(tx, "text")
        text_ids = _col(tx, "text_id")
        sec_type, sec_header = _sections_of(paper, tx)
        squeezed = [None if t is None else re.sub(r"\s", "", str(t)).lower() for t in texts]
        refs = [t == "references" for t in sec_type]
        fam = _own_paper_facts(paper)["family"]
        b = getattr(paper, "bib", None)
        x = _own_citations(paper)
        x_bib, x_tid = x["bib_id"].tolist(), x["text_id"].tolist()
        needles = _own_needle(urls)
        # Map url.href -> text_id (including table-cell links via url.table_id -> table.text_id)
        # so anchor-text links ("here") and table links get proper sentence & section context.
        url_tids: list[tuple[str, Any]] = []
        u_tbl = getattr(paper, "url", None)
        if isinstance(u_tbl, pd.DataFrame) and len(u_tbl) and "href" in u_tbl.columns:
            tbl_tid_map: dict[Any, Any] = {}
            tb_df = getattr(paper, "table", None)
            if isinstance(tb_df, pd.DataFrame) and {"table_id", "text_id"} <= set(tb_df.columns):
                for tb_id, tb_tid in zip(tb_df["table_id"], tb_df["text_id"], strict=True):
                    if not _na(tb_id) and not _na(tb_tid):
                        tbl_tid_map.setdefault(tb_id, tb_tid)
            u_hrefs = _col(u_tbl, "href", len(u_tbl))
            u_links = _col(u_tbl, "link_text", len(u_tbl))
            u_text_ids = _col(u_tbl, "text_id", len(u_tbl))
            u_table_ids = _col(u_tbl, "table_id", len(u_tbl))
            for uh, ulink, utid, utblid in zip(
                u_hrefs, u_links, u_text_ids, u_table_ids, strict=True
            ):
                if uh is None:
                    continue
                if utid is None and utblid is not None:
                    resolved_tid = tbl_tid_map.get(utblid)
                elif utid is not None and isinstance(ulink, str) and ulink.strip():
                    resolved_tid = utid
                else:
                    resolved_tid = None
                if resolved_tid is not None:
                    url_tids.append((re.sub(r"\s", "", str(uh)).lower(), resolved_tid))
        tid_to_rows: dict[Any, list[int]] = {}
        for row_idx, tid_val in enumerate(text_ids):
            if tid_val is not None:
                tid_to_rows.setdefault(tid_val, []).append(row_idx)
        by_doi: dict[Any, tuple[Any, Any]] = {}
        doi_rows: dict[str, set[int]] = {}
        if resolved is not None and len(resolved):
            from metacheck.archives.datacite import _datacite_mentions

            for h, d, t in zip(resolved["href"], resolved["doi"], resolved["text_id"], strict=True):
                by_doi.setdefault(h, (d, t))
            for j, d in _datacite_mentions(texts):
                doi_rows.setdefault(d, set()).add(j)
        for i in range(n):
            nd = needles[i]
            if nd is None:
                continue
            doi = by_doi.get(urls[i])
            if doi is not None:
                with_doi = doi_rows.get(doi[0], set())
                hit = [
                    j
                    for j in range(len(texts))
                    if not refs[j]
                    and (j in with_doi or (text_ids[j] is not None and text_ids[j] == doi[1]))
                ]
            else:
                hit = [
                    j
                    for j in range(len(texts))
                    if texts[j] is not None and nd in (squeezed[j] or "") and not refs[j]
                ]
            if not hit and url_tids:
                matched_tids = [utid for uh, utid in url_tids if nd in uh]
                hit = [
                    j
                    for utid in matched_tids
                    for j in tid_to_rows.get(utid, ())
                    if texts[j] is not None and not refs[j]
                ]
            if not hit:
                continue
            ut = _unique([texts[j] for j in hit])
            context[i] = " || ".join(str(t) for t in ut[: min(2, len(ut))])
            sections[i] = " | ".join(
                _unique([_paste0(sec_type[j], ":", sec_header[j]) for j in hit])
            )
            hit_ids = {text_ids[j] for j in hit}
            cited = _unique([bb for bb, t in zip(x_bib, x_tid, strict=True) if t in hit_ids])
            if cited and isinstance(b, pd.DataFrame) and {"bib_id", "authors"} <= set(b.columns):
                bib_ids = b["bib_id"].tolist()
                authors = b["authors"].tolist()
                ov = []
                for c in cited:
                    k = next((j for j, bb in enumerate(bib_ids) if bb == c), None)
                    a = None if k is None else authors[k]
                    ov.append(
                        _own_people_author(
                            _chr(a) if not isinstance(a, list) else "; ".join(map(str, a)), fam
                        )
                        is True
                    )
                cites_others[i] = any(not o for o in ov)
                cites_own[i] = any(ov)
            else:
                cites_others[i] = False
                cites_own[i] = False
    return pd.DataFrame(
        {
            "repo_url": _ser(urls, "chr"),
            "context": _ser(context, "chr"),
            "sections": _ser(sections, "chr"),
            "cites_others": _ser(cites_others, "lgl"),
            "cites_own": _ser(cites_own, "lgl"),
        }
    )


def _own_reference_links(paper: Any, exclude: Sequence[Any] = ()) -> pd.DataFrame:
    """Port of ``.own_reference_links()``: deposits cited in the reference list.

    Each reference becomes one sentence (its text and its DOI as a link), and the same link
    finders as repo_check() read them, with the sequence archives (#660), Handles and ICPSR.
    Returns one row per deposit with the reference's text, authors, year and title, and the
    sentences citing it.
    """
    from metacheck.archives.handle import _repo_link_finders, handle_links
    from metacheck.archives.icpsr import icpsr_links
    from metacheck.archives.link_versions import _paper_link_hrefs, _repo_link_undoubled
    from metacheck.archives.seq import seq_archive_links
    from metacheck.papers.tables import paper_id

    cols = [
        "repo_url",
        "repo_type",
        "bib_id",
        "ref_text",
        "ref_authors",
        "ref_year",
        "ref_title",
        "citing",
        "citing_sections",
    ]
    empty = pd.DataFrame({c: _ser([], "chr") for c in cols})
    b = getattr(paper, "bib", None)
    tx = getattr(paper, "text", None)
    if (
        not isinstance(b, pd.DataFrame)
        or not len(b)
        or "text_id" not in b.columns
        or not isinstance(tx, pd.DataFrame)
    ):
        return empty
    ids = paper_id(paper)
    pid = ids[0] if ids else "paper"
    tx_text = _col(tx, "text")
    tx_ids = _col(tx, "text_id")
    pos: dict[Any, int] = {}
    for row_no, t in enumerate(tx_ids):
        pos.setdefault(t, row_no)
    s = []
    for t in _col(b, "text_id"):
        j = pos.get(t)
        s.append("" if j is None or tx_text[j] is None else str(tx_text[j]))
    dois = _col(b, "doi", len(b))
    urls_b = _col(b, "url", len(b))
    # Also consult bib_match (doi and url) for references without printed DOIs/URLs
    bm = getattr(paper, "bib_match", None)
    bm_extra: dict[Any, list[str]] = {}
    if isinstance(bm, pd.DataFrame) and len(bm) and "bib_id" in bm.columns:
        bm_dois = _col(bm, "doi", len(bm))
        bm_urls = _col(bm, "url", len(bm))
        for b_id, m_d, m_u in zip(_col(bm, "bib_id", len(bm)), bm_dois, bm_urls, strict=True):
            if b_id is None:
                continue
            if m_d is not None and str(m_d).strip():
                bm_extra.setdefault(b_id, []).append(f"https://doi.org/{m_d}")
            if m_u is not None and str(m_u).strip():
                bm_extra.setdefault(b_id, []).append(str(m_u))
    bib_ids_b = _col(b, "bib_id", len(b))
    q_text = []
    for base_s, x_doi, x_url, b_id in zip(s, dois, urls_b, bib_ids_b, strict=True):
        parts = [base_s]
        if x_doi is not None and str(x_doi) != "":
            parts.append(f"https://doi.org/{x_doi}")
        if x_url is not None and str(x_url) != "":
            parts.append(str(x_url))
        parts.extend(extra for extra in bm_extra.get(b_id, ()) if extra not in base_s)
        q_text.append(" ".join(parts) + (" " if len(parts) > 1 else ""))
    q = _own_reference_paper(pid, q_text)
    finders = {
        **_repo_link_finders(),
        "seq": seq_archive_links,
        "handle": handle_links,
        "icpsr": icpsr_links,
    }
    found: list[list[Any]] = []
    for k, finder in finders.items():
        try:
            x = finder(q)
        except Exception:  # noqa: S112 - a finder that fails finds nothing (R's tryCatch)
            continue
        if not isinstance(x, pd.DataFrame) or not len(x) or "href" not in x.columns:
            continue
        hrefs = [re.sub(r"[.,;:]+$", "", str(h)) for h in x["href"].tolist()]
        tids = _col(x, "text_id", len(x))
        types = _col(x, "repo_type", len(x)) if "repo_type" in x.columns else [k] * len(x)
        for h, t, r in zip(hrefs, tids, types, strict=True):
            found.append([h, t, k if r is None else r])
    if not found:
        return empty
    # a GitHub repository written by its name alone ("GitHub repository, bouralab/Prop3D") gets
    # its address, so it is looked up and matched to the same repository linked in the text
    for f in found:
        if (
            f[2] == "github"
            and "github" not in f[0].lower()
            and re.match(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", f[0])
        ):
            f[0] = "https://github.com/" + f[0]
    # a link whose ending reading the PDF wrote twice ("macroeco_phylophylo")
    undoubled = _repo_link_undoubled([f[0] for f in found], _paper_link_hrefs(paper))
    for f, u in zip(found, undoubled, strict=True):
        f[0] = u
    # one row per deposit, however often and in whatever form the reference writes it; the full
    # address is kept, which a report can link to
    found.sort(key=lambda f: not re.match(r"^https?://", f[0], re.I))
    keys = _own_key([f[0] for f in found])
    ex = set(_own_key(list(exclude))) if len(exclude) else set()
    seen: set[Any] = set()
    kept = []
    for f, key in zip(found, keys, strict=True):
        if key in seen:
            continue
        seen.add(key)
        if key in ex:
            continue
        kept.append(f)
    if not kept:
        return empty
    sec_type, sec_header = _sections_of(paper, tx)
    has_sec = isinstance(getattr(paper, "section", None), pd.DataFrame)
    x = _own_citations(paper)
    x_bib, x_tid = x["bib_id"].tolist(), x["text_id"].tolist()
    q_squeezed = [re.sub(r"\s", "", t).lower() for t in q_text]
    bib_ids = _col(b, "bib_id")
    rows = []
    needles = _own_needle([f[0] for f in kept])
    for f, nd in zip(kept, needles, strict=True):
        j = f[1]
        if _na(j):
            j = next((i + 1 for i, t in enumerate(q_squeezed) if nd is not None and nd in t), None)
        if j is None:
            continue
        j = int(j) - 1
        bid = bib_ids[j]
        cit = _unique([t for bb, t in zip(x_bib, x_tid, strict=True) if bb == bid and not _na(bid)])
        cit_rows = [pos.get(c) for c in cit]
        citing = " || ".join(
            "NA" if r is None or tx_text[r] is None else str(tx_text[r]) for r in cit_rows[:3]
        )
        if has_sec:
            parts = _unique(
                [
                    _paste0(
                        None if r is None else sec_type[r],
                        ":",
                        None if r is None else sec_header[r],
                    )
                    for r in cit_rows
                ]
            )
            # paste0() of no values gives ":" in R
            citing_sections: Any = " | ".join(parts) if parts else ":"
        else:
            citing_sections = None

        def at(col: str, j: int = j) -> Any:
            v = _col(b, col, len(b))[j]
            if isinstance(v, list | tuple):
                v = "; ".join(map(str, v)) if v else None
            return _chr(v)

        rows.append(
            [
                f[0],
                f[2],
                _chr(bid),
                s[j],
                at("authors"),
                at("year"),
                at("title"),
                citing,
                citing_sections,
            ]
        )
    if not rows:
        return empty
    return pd.DataFrame({c: _ser([r[i] for r in rows], "chr") for i, c in enumerate(cols)})


# Is a reference-list link a preprint server's record? Those are publications, decided without
# asking any host. The DOI prefixes of the preprint servers, in one place (the owner of each
# prefix, except those of bioRxiv and arXiv, was looked up in Crossref's register): the servers
# on OSF (31219 to 31237, 31730, 34055, 35542), AgriXiv (31220), EarthArXiv (31223), engrXiv
# (31224), EcoEvoRxiv (32942), Research Square (21203), bioRxiv and medRxiv (1101), arXiv
# (48550), Preprints.org (20944), SSRN (2139), ChemRxiv (26434), Authorea (22541), TechRxiv
# (36227), PeerJ Preprints (7287), Cambridge Open Engage (33774) and SAGE Advance (31124). Left
# out, as their prefix is shared with journals: Qeios, SciELO Preprints and JMIR Preprints.
_own_preprint_prefixes = (
    "31234|31222|31219|31235|31730|31233|31236|31237|35542|21203|1101|48550|20944|2139|"
    "31220|31221|31223|31224|31225|31226|31227|31228|31229|31230|31231|31232|34055|"
    "32942|26434|22541|36227|7287|33774|31124"
)
_own_preprint_rx = "10\\.(" + _own_preprint_prefixes + ")/"


def _osf_id_in_ref(osf_id: str | None, ref: str | None) -> bool:
    """Does a reference give a preprint server's DOI for the OSF id ("osf.io/" optional)?"""
    if osf_id is None or ref is None:
        return False
    try:
        return bool(
            grepl("10\\.(" + _own_preprint_prefixes + ")/(osf\\.io/)?" + osf_id, ref.lower())
        )
    except Exception:  # an address that is no pattern (R stops there)
        return False


def _own_preprint_link(href: Sequence[Any] | str, ref_text: Any = None) -> list[bool]:
    """Port of ``.own_preprint_link()``: is each link a preprint server's record?

    A DOI under a preprint server's prefix, or an OSF id whose reference gives a preprint
    server's DOI for it (PsyArXiv's own site gives 10.31234/<id>_v1, without "osf.io/").
    """
    hrefs = [href] if isinstance(href, str) else list(href)
    refs = (
        list(ref_text)
        if isinstance(ref_text, list | tuple | pd.Series)
        else [ref_text] * len(hrefs)
    )
    out = []
    for h, r in zip(hrefs, refs, strict=True):
        hs = _chr(h) or ""
        pre = bool(grepl(_own_preprint_rx, hs, ignore_case=True))
        osf_id = None
        if grepl("osf\\.io/[a-z0-9]{5}", hs, ignore_case=True):
            osf_id = str(sub("^.*osf\\.io/([a-z0-9]{5}).*$", "\\1", hs, ignore_case=True)).lower()
        out.append(pre or _osf_id_in_ref(osf_id, _chr(r)))
    return out


def _own_reference_paper(pid: Any, urls: Sequence[str]) -> Any:
    """Port of ``.own_reference_paper()``: a paper whose text is one link per sentence.

    For looking up deposits cited in a reference list with repo_check()'s own machinery.
    """
    from metacheck.papers.io import paper as empty_paper

    q = empty_paper(pid)
    n = len(urls)
    q["text"] = pd.DataFrame(
        {
            "text": pd.Series(list(urls), dtype="string"),
            "text_id": pd.Series(range(1, n + 1), dtype="Int64"),
            "paragraph_id": pd.Series(range(1, n + 1), dtype="Int64"),
            "section_id": pd.Series([1] * n, dtype="Int64"),
            "paper_id": pd.Series([pid] * n, dtype="string"),
        }
    )
    q["section"] = pd.DataFrame(
        {
            "section_id": pd.Series([1], dtype="Int64"),
            "header": pd.Series(["refs"], dtype="string"),
            "section_type": pd.Series(["body"], dtype="string"),
        }
    )
    return q


def _repo_readme_text(url: Any, n: int = 20000) -> str | None:
    """Port of ``.repo_readme_text()``: a README's text from its plain download address.

    One request; at most 300 kB read, *n* characters kept. ``None`` when it cannot be read.
    """
    from metacheck import http
    from metacheck.archives.zip_peek import _url_encoded

    if _na(url) or not str(url):
        return None
    # a space or other character an address may not hold, encoded (#667)
    u = _url_encoded(str(url))
    try:
        r = http.request("GET", u, max_tries=1, retry_on_failure=False, timeout=30)
    except Exception:
        return None
    if r is None or r.status_code != 200:
        return None
    raw = r.content
    cut = len(raw) > 300_000
    if cut:
        raw = raw[:300_000]
    s = _repo_readme_utf8(raw, cut=cut)
    if s is None:
        return None
    return s[:n]


def _repo_readme_utf8(b: bytes | bytearray | memoryview | None, cut: bool = False) -> str | None:
    """Port of ``R/repo-ownership.R::.repo_readme_utf8()`` (medrxiv_metacheck#8).

    The bytes of a README as UTF-8 text. Bytes that are not valid UTF-8 are read as
    Latin-1; when the bytes were cut off (*cut*), an incomplete trailing UTF-8 multibyte
    character (up to 3 bytes) is dropped first. ``None`` when *b* cannot be read as text.
    """
    if b is None:
        return None
    try:
        raw = bytes(b).replace(b"\x00", b"")
    except (TypeError, ValueError):
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    if cut:
        for k in range(1, min(3, len(raw) - 1) + 1):
            try:
                return raw[:-k].decode("utf-8")
            except UnicodeDecodeError:
                continue
    return raw.decode("latin-1")


def _repo_readme_from_listing(files: Any, n: int = 20000) -> str | None:
    """Port of ``.repo_readme_from_listing()``: the README at a code repository's top level.

    From its file listing (columns ``path`` and ``download_url``, as the GitHub and GitLab tree
    listings give them): README.md first, then README, .rst, .txt or .markdown. One plain file
    request, not the host's rate-limited API.
    """
    if (
        not isinstance(files, pd.DataFrame)
        or not len(files)
        or not {"path", "download_url"} <= set(files.columns)
    ):
        return None
    paths = _col(files, "path")
    k = [
        i
        for i, p in enumerate(paths)
        if p is not None and re.match(r"^readme([.](md|rst|txt|markdown))?$", str(p), re.I)
    ]
    if not k:
        return None
    k.sort(key=lambda i: not re.search(r"[.]md$", str(paths[i]), re.I))
    return _repo_readme_text(_col(files, "download_url")[k[0]], n)


# ---- the deposit's own record ------------------------------------------------------------------

# Is a file list a software package
_own_pkg_files = (
    r"^(DESCRIPTION|NAMESPACE|setup[.]py|setup[.]cfg|pyproject[.]toml|package[.]json"
    r"|CMakeLists[.]txt|Cargo[.]toml|environment[.]ya?ml|Makefile|configure)$"
)


def _own_facts(
    paper: Any, links: pd.DataFrame, meta: Any, files: Any, osf_desc: Any = None
) -> pd.DataFrame:
    """Port of ``.own_facts()``: what repo_check() knows about each linked deposit.

    The columns :func:`_repo_ownership` reads: the deposit's record (*meta*, repo_check's
    ``repo_metadata``, and *osf_desc*, the OSF descriptions of every OSF link, registrations
    included) and its files (the listing, with ``data_type``). *links* has ``paper_id``,
    ``repo_url`` and ``repo_type``.
    """
    n = len(links)
    urls = _col(links, "repo_url")
    rtypes = _col(links, "repo_type")
    x = pd.DataFrame(
        {
            "paper_id": _ser(_col(links, "paper_id"), "chr"),
            "repo_url": _ser(urls, "chr"),
            "repo_type": _ser(rtypes, "chr"),
        }
    )
    if not n:
        return x

    def first_rows(df: Any) -> pd.DataFrame | None:
        if not isinstance(df, pd.DataFrame) or not len(df) or "repo_url" not in df.columns:
            return None
        return df[~df["repo_url"].duplicated()].reset_index(drop=True)

    m = first_rows(meta)
    od = first_rows(osf_desc)

    def index(df: pd.DataFrame | None) -> list[int | None]:
        if df is None:
            return [None] * n
        at: dict[Any, int] = {}
        for i, u in enumerate(df["repo_url"].tolist()):
            if not _na(u):
                at.setdefault(u, i)
        return [None if _na(u) else at.get(u) for u in urls]

    k, ko = index(m), index(od)

    def col(df: pd.DataFrame | None, name: str, idx: list[int | None]) -> list[str | None]:
        if df is None or name not in df.columns:
            return [None] * n
        vals = df[name].tolist()
        return [None if i is None else _chr(vals[i]) for i in idx]

    def pick(name: str) -> list[str | None]:
        return [
            a if a is not None else b
            for a, b in zip(col(m, name, k), col(od, name, ko), strict=True)
        ]

    code_host = [t in ("github", "gitlab") for t in rtypes]
    is_osf = [t == "osf" for t in rtypes]
    x["dep_title"] = _ser(pick("title"), "chr")
    x["dep_description"] = _ser(pick("description"), "chr")
    x["dep_creators"] = _ser(
        [None if c else v for c, v in zip(code_host, pick("creators"), strict=True)], "chr"
    )
    x["dep_orcids"] = _ser(pick("creator_orcids"), "chr")
    # the OSF's own family names of its contributors, and how many it has: it names only the
    # first 10 in its answer (#682)
    x["dep_creator_families"] = _ser(col(od, "creator_families", ko), "chr")
    x["dep_n_creators"] = _ser(col(od, "n_creators", ko), "chr")
    x["dep_type"] = _ser(
        _own_dep_type(rtypes, col(m, "resource_type", k), col(m, "resource_subtype", k)), "chr"
    )
    # the institute that submitted it, where the record names no people (#660)
    x["dep_org"] = _ser(col(m, "organisation", k), "chr")
    x["dep_related"] = _ser(col(m, "related", k), "chr")
    dep_date = [None if v is None else v[:10] for v in pick("published")]
    x["dep_date"] = _ser(dep_date, "chr")
    # its last change (GitHub's pushed_at, the OSF's date_modified), for the age rule of the
    # authors' own repositories (#710)
    x["dep_updated"] = _ser([None if v is None else v[:10] for v in pick("updated")], "chr")
    x["dep_year"] = _ser([None if v is None else v[:4] for v in dep_date], "chr")
    x["osf_type"] = _ser(
        [v if o else None for o, v in zip(is_osf, col(od, "osf_type", ko), strict=True)], "chr"
    )
    x["osf_category"] = _ser(
        [v if o else None for o, v in zip(is_osf, col(od, "category", ko), strict=True)], "chr"
    )
    x["osf_template"] = _ser(
        [v if o else None for o, v in zip(is_osf, col(od, "template", ko), strict=True)], "chr"
    )
    x["osf_contributors"] = _ser(
        [v if o else None for o, v in zip(is_osf, pick("creators"), strict=True)], "chr"
    )
    x["readme"] = _ser(col(m, "readme", k), "chr")
    x["gh_owner_name"] = _ser(col(m, "owner_name", k), "chr")
    x["gh_stars"] = _ser(col(m, "stars", k), "chr")
    x["gh_forks"] = _ser(col(m, "forks", k), "chr")
    # the files; a repository two papers share has its files once per paper in `files`
    f = (
        files
        if isinstance(files, pd.DataFrame) and len(files) and "repo_url" in files.columns
        else None
    )
    by: list[pd.DataFrame | None] = []
    for u in urls:
        if f is None:
            by.append(None)
            continue
        d = f[(f["repo_url"] == u).fillna(False).astype(bool)] if u is not None else f.iloc[0:0]
        if len(d):
            key = [
                _paste0(
                    a if "file_url" in d.columns else "",
                    " ",
                    b2 if "file_path" in d.columns else "",
                    " ",
                    c,
                )
                for a, b2, c in zip(
                    _col(d, "file_url", len(d)),
                    _col(d, "file_path", len(d)),
                    _col(d, "file_name", len(d)),
                    strict=True,
                )
            ]
            d = d[~pd.Series(key, index=d.index).duplicated()]
        by.append(d)
    n_files = [0 if d is None else len(d) for d in by]
    x["n_files"] = _ser(n_files, "int")
    x["listed"] = _ser([v > 0 for v in n_files], "lgl")

    def dtypes(d: pd.DataFrame) -> list[Any]:
        return _col(d, "data_type") if "data_type" in d.columns else _col(d, "file_type", len(d))

    x["has_data"] = _ser([d is not None and len(d) > 0 and "data" in dtypes(d) for d in by], "lgl")
    x["has_code"] = _ser([d is not None and len(d) > 0 and "code" in dtypes(d) for d in by], "lgl")

    def paths(d: pd.DataFrame) -> tuple[list[Any], list[str]]:
        fn = _col(d, "file_name", len(d))
        fp = _col(d, "file_path") if "file_path" in d.columns else list(fn)
        return fn, [
            "NA" if (p if p is not None else n_) is None else str(p if p is not None else n_)
            for p, n_ in zip(fp, fn, strict=True)
        ]

    def pkg(d: pd.DataFrame | None) -> bool:
        if d is None or not len(d):
            return False
        fn, fp = paths(d)
        return any(n_ is not None and re.search(_own_pkg_files, str(n_)) for n_ in fn) or (
            any(re.search(r"(^|/)src/", p) for p in fp)
            and any(re.search(r"(^|/)tests?/", p) for p in fp)
        )

    x["pkg_layout"] = _ser([pkg(d) for d in by], "lgl")
    # file names that share words with the paper's title or abstract
    pfs: dict[Any, list[str]] = {}
    pids = _col(links, "paper_id")
    words = []
    for i, d in enumerate(by):
        if d is None or not len(d):
            words.append(0)
            continue
        pid = pids[i]
        if pid not in pfs:
            pf = _own_paper_facts(_paper_of(paper, pid))
            pfs[pid] = _unique([*_own_cwords(pf["title"]), *_own_cwords(pf["abstract"])])
        _, fp = paths(d)
        joined = " ".join(re.sub(r"[_.-]", " ", p) for p in fp)
        words.append(sum(w in pfs[pid] for w in _own_cwords(joined)))
    x["file_paper_words"] = _ser(words, "int")
    return x


def _own_not_this(ownership: Any, reg_parent: Mapping[str, str] | None = None) -> pd.DataFrame:
    """Port of ``.own_not_this()``: the links in the main text that are not this paper's own.

    Other people's deposits, the authors' earlier work (#648) and preregistrations (#747).
    repo_check lists them but does not check them. A registration's files are kept under the
    project it was registered from (*reg_parent*: registration address -> project address),
    so that project is set aside with it, unless the paper also links it as its own deposit for
    this paper. Returns ``paper_id`` and ``repo_url``.
    """
    reg_parent = dict(reg_parent or {})
    none = pd.DataFrame({"paper_id": _ser([], "chr"), "repo_url": _ser([], "chr")})
    if not isinstance(ownership, pd.DataFrame) or not len(ownership):
        return none
    src, lab = _col(ownership, "source"), _col(ownership, "ownership")
    pids, urls = _col(ownership, "paper_id"), _col(ownership, "repo_url")
    out = [
        (p, u)
        for s, lb, p, u in zip(src, lab, pids, urls, strict=True)
        if (
            s == "text"
            and lb is not None
            and (re.match(r"^(others|own_earlier)", str(lb)) or lb == "preregistration")
        )
        # a deposit that only DataCite links to the paper is checked only when there is evidence
        # that the authors made it for this paper
        or (s == "datacite" and lb != "own_this")
    ]
    if not out:
        return none
    regs = [u for u in _unique([u for _, u in out]) if u in reg_parent]
    if regs:
        own = {
            (p, u)
            for s, lb, p, u in zip(src, lab, pids, urls, strict=True)
            if s in ("text", "datacite") and lb == "own_this"
        }
        for r in regs:
            p = next(p for p, u in out if u == r)
            add = (p, reg_parent[r])
            if add not in own:
                out.append(add)
    out = _unique(out)
    return pd.DataFrame(
        {"paper_id": _ser([p for p, _ in out], "chr"), "repo_url": _ser([u for _, u in out], "chr")}
    )


def _own_keep_all(ownership: Any) -> Any:
    """Port of ``.own_keep_all()``: relabel text-linked deposits for standalone checks.

    Standalone repository checks (``repo_check(check_ownership=False)``, such as
    the repository-check web apps or external modules checking a URL directly
    without a manuscript): relabel text-linked deposits that ownership rules
    would otherwise set aside (``others_*``, ``own_earlier_*``, ``preregistration``)
    as ``own_this``, so their files remain in ``table`` and standalone CRAN/ICPSR/GEO/
    re3data links remain listed. ``not_data`` publications are left untouched.
    """
    if not isinstance(ownership, pd.DataFrame) or not len(ownership):
        return ownership
    src = _col(ownership, "source")
    lab = _col(ownership, "ownership")
    k = [
        s == "text"
        and lb is not None
        and (
            re.match(r"^(others|own_earlier)", str(lb)) is not None
            or lb in ("preregistration", "own_this")
        )
        for s, lb in zip(src, lab, strict=True)
    ]
    if any(k):
        out = ownership.copy()
        own_vals = _col(out, "ownership")
        grp_vals = _col(out, "ownership_group")
        rsn_vals = _col(out, "ownership_reason")
        out["ownership"] = _ser(
            ["own_this" if flag else v for flag, v in zip(k, own_vals, strict=True)], "chr"
        )
        out["ownership_group"] = _ser(
            ["own" if flag else v for flag, v in zip(k, grp_vals, strict=True)], "chr"
        )
        out["ownership_reason"] = _ser(
            [
                "checked on its own, without a paper" if flag else v
                for flag, v in zip(k, rsn_vals, strict=True)
            ],
            "chr",
        )
        return out
    return ownership


#: Why a link is a preregistration and not the paper's deposit (#747)
_own_prereg_reasons = {
    "template": "a preregistration (its OSF template says so), through which no data or code file was reached",
    "said": "the sentence calls it a preregistration, registration or protocol, and no data or code file was reached through it",
}


def _own_prereg_said(text: Sequence[Any]) -> list[bool]:
    """Port of ``.own_prereg_said()``: does a sentence call the link a preregistration?

    A preregistration, registration or protocol, without denying it, and naming no data, code
    or materials. Data named only as the moment of registering ("prior to data collection") do
    not count as data.
    """
    out = []
    for t in text:
        s = "" if _na(t) else str(t)
        claim = grepl(r"pre-?regist|\bregist(ered|ration)\b|\bprotocols?\b", s, ignore_case=True)
        denied = grepl(
            r"\b(not|never)\s+(\w+\s+){0,2}?(pre-?)?regist(er|ered)\b|\bno\s+(pre-?)?registration\b",
            s,
            ignore_case=True,
            perl=True,
        )
        shared = grepl(
            r"\bdata(sets?)?\b(?!\s+(collection|analys|gathering|acquisition|were\s+collected|was\s+collected))"
            r"|\bcode\b|\bscripts?\b|\bmaterials?\b|\bstimuli\b|\bsoftware\b",
            s,
            ignore_case=True,
            perl=True,
        )
        out.append(bool(claim) and not denied and not shared)
    return out


def _own_preregistrations(
    ownership: Any, files: Any, reg_parent: Mapping[str, str] | None = None
) -> Any:
    """Port of ``.own_preregistrations()``: the links in the text that are a preregistration.

    ``own_this`` OSF links through which no data or code file was reached, and that are a
    registration under a dedicated preregistration template, or that the sentence calls a
    preregistration, registration or protocol (#747). A registration through which data or code
    were reached stays a deposit, whatever its template; so does an Open-Ended Registration,
    unless the sentence calls it a preregistration. *files* is repo_check's file list (with
    ``data_type``); *reg_parent* maps a registration's address to the project it was made from,
    under which its files are listed.
    """
    from metacheck.archives.osf import osf_check_id

    reg_parent = dict(reg_parent or {})
    if not isinstance(ownership, pd.DataFrame) or not len(ownership):
        return ownership
    n = len(ownership)
    src, lab, rtype = (
        _col(ownership, "source"),
        _col(ownership, "ownership"),
        _col(ownership, "repo_type"),
    )
    k = [
        s in ("text", "datacite") and lb == "own_this" and t == "osf"
        for s, lb, t in zip(src, lab, rtype, strict=True)
    ]
    if not any(k):
        return ownership

    def bare(u: Any) -> str | None:
        if _na(u):
            return None
        try:
            with warnings.catch_warnings():
                # R: suppressWarnings(), a link that is no OSF link has no id
                warnings.simplefilter("ignore")
                i = osf_check_id(str(u))
        except Exception:
            i = None
        if isinstance(i, list):
            i = i[0] if i else None
        return None if i is None else re.sub(r"[?#/].*$", "", str(i)).lower()

    urls = _col(ownership, "repo_url")
    ids = [bare(u) for u in urls]
    parent: list[Any] = [None] * n
    if reg_parent:
        reg_ids: dict[str | None, str] = {}
        for r, p in reg_parent.items():
            reg_ids.setdefault(bare(r), p)
        parent = [reg_ids.get(i) if i is not None else None for i in ids]
    dc: list[Any] = []
    if isinstance(files, pd.DataFrame) and len(files):
        dt_ = (
            _col(files, "data_type")
            if "data_type" in files.columns
            else _col(files, "file_type", len(files))
        )
        dc = _unique(
            [
                u
                for u, t in zip(_col(files, "repo_url", len(files)), dt_, strict=True)
                if t in ("data", "code")
            ]
        )
    dc_set = set(dc)
    dc_ids = {bare(u) for u in dc}
    reached = [
        (i is not None and i in dc_ids)
        or u in dc_set
        or (p is not None and (p in dc_set or bare(p) in dc_ids))
        for i, u, p in zip(ids, urls, parent, strict=True)
    ]
    template = _col(ownership, "osf_template", n)
    otype = _col(ownership, "osf_type", n)
    dedicated = [
        o == "registrations" and t is not None and str(t) != "" and t != "Open-Ended Registration"
        for o, t in zip(otype, template, strict=True)
    ]
    said = _own_prereg_said(_col(ownership, "context", n))
    pre = [a and not r and (d or s) for a, r, d, s in zip(k, reached, dedicated, said, strict=True)]
    if not any(pre):
        return ownership
    out = ownership.copy()
    lab2, grp, why = list(lab), _col(out, "ownership_group"), _col(out, "ownership_reason")
    for i in range(n):
        if pre[i]:
            lab2[i] = "preregistration"
            grp[i] = "not_data"
            why[i] = _own_prereg_reasons["template" if dedicated[i] else "said"]
    out["ownership"] = _ser(lab2, "chr")
    out["ownership_group"] = _ser(grp, "chr")
    out["ownership_reason"] = _ser(why, "chr")
    return out


def _own_classify(paper: Any, x: pd.DataFrame) -> pd.DataFrame:
    """Port of ``.own_classify()``: classify the links of one or more papers.

    *x* holds :func:`_own_facts` columns plus ``source`` and the citing text. Each paper's links
    are compared with that paper's own facts; the papers come in R's sort order of their ids
    (``split()``), and a link without a paper id is dropped, as there.
    """
    if not len(x):
        return _repo_ownership(x, {})
    pids = _col(x, "paper_id")
    parts = []
    for pid in _r_order_keys(pids):
        rows = [i for i, p in enumerate(pids) if p == pid]
        parts.append(
            _repo_ownership(
                x.iloc[rows].reset_index(drop=True), _own_paper_facts(_paper_of(paper, pid))
            )
        )
    from metacheck._r import bind_rows

    return bind_rows(parts).reset_index(drop=True) if parts else _repo_ownership(x.iloc[0:0], {})


#: A record repo_check ignores as a publication (a paper or thesis in a repository, its own type
#: says so, without data or code files; #636, #637) is not a deposit
_own_pub_reason = "a publication in a repository (its record says so), without data or code files"


def _own_mark_publications(out: Any, urls: Sequence[Any]) -> Any:
    """Port of ``.own_mark_publications()``: the rows whose link repo_check ignored as a publication."""
    if not isinstance(out, pd.DataFrame) or not len(out) or not len(urls):
        return out
    pub = set(_own_key(list(urls))) - {None}
    keys = _own_key(_col(out, "repo_url"))
    hit = [k in pub for k in keys]
    if not any(hit):
        return out
    out = out.copy()
    for name, value in (
        ("ownership", "not_data"),
        ("ownership_group", "not_data"),
        ("ownership_reason", _own_pub_reason),
    ):
        vals = _col(out, name)
        out[name] = _ser([value if h else v for h, v in zip(hit, vals, strict=True)], "chr")
    return out


_ZEN_TYPES = {
    "dataset": "Dataset",
    "software": "Software",
    "poster": "Text",
    "presentation": "Text",
    "image": "Image",
    "video": "Audiovisual",
    "lesson": "Text",
    "workflow": "Workflow",
    "model": "Model",
    "other": "Other",
    "physicalobject": "PhysicalObject",
}
_ZEN_PUB = {
    "preprint": "Preprint",
    "article": "JournalArticle",
    "conferencepaper": "ConferencePaper",
    "book": "Book",
    "section": "BookChapter",
    "report": "Report",
    "thesis": "Dissertation",
    "proposal": "Text",
    "deliverable": "Report",
    "milestone": "Report",
    "workingpaper": "Preprint",
    "other": "Text",
}
_FIG_TYPES = {
    "dataset": "Dataset",
    "software": "Software",
    "code": "Software",
    "journal contribution": "JournalArticle",
    "preprint": "Preprint",
    "thesis": "Dissertation",
    "conference contribution": "ConferencePaper",
    "book": "Book",
    "chapter": "BookChapter",
    "report": "Report",
    "presentation": "Text",
    "poster": "Text",
    "figure": "Image",
    "media": "Audiovisual",
    "workflow": "Workflow",
    "online resource": "Other",
    "educational resource": "Text",
    "data management plan": "Text",
    "monograph": "Book",
    "model": "Model",
}
_DATASET_HOSTS = {
    "dryad",
    "dataverse",
    "mendeley",
    "reshare",
    "researchdata4tu",
    "dataone",
    "ldbase",
    "geo",
    "ena",
    "arrayexpress",
    "icpsr",
}


def _own_dep_type(
    repo_type: Sequence[Any], type_: Sequence[Any], subtype: Sequence[Any] | None = None
) -> list[str | None]:
    """Port of ``.own_dep_type()``: a host's record type as a DataCite resource type.

    "Dataset", "Software", "Preprint", "JournalArticle", "Text", ..., so every host is read
    alike. InvenioRDM gives type and subtype in one ("publication-article").
    """
    rt = list(repo_type)
    tp = [None if _na(t) else str(t).strip().lower() for t in type_]
    st = (
        [None] * len(rt)
        if subtype is None
        else [None if _na(s) else str(s).strip().lower() for s in subtype]
    )
    out: list[str | None] = []
    for r, t, s in zip(rt, tp, st, strict=True):
        if t is not None and "-" in t:
            if s is None:
                s = re.sub(r"^[^-]+-", "", t)
            t = re.sub(r"-.*$", "", t)
        v: str | None = None
        if r == "zenodo":
            if t == "publication":
                v = _ZEN_PUB.get(s) if s is not None else None
                v = v or "Text"
            else:
                v = _ZEN_TYPES.get(t) if t is not None else None
        elif r == "figshare":
            v = _FIG_TYPES.get(t) if t is not None else None
            if t is not None and v is None:
                v = "Other"
        if r in _DATASET_HOSTS:
            v = "Dataset"
        out.append(v)
    return out


# ---- name and text matching --------------------------------------------------------------------


def _own_fam_words(x: Any) -> list[str]:
    """Port of ``.own_fam_words()``: words of three letters or more, as family names are matched."""
    s = _own_ascii(x)
    if s is None:
        return []
    return _unique([w for w in _split(s, "[^a-z]+") if len(w) >= 3])


# Name particles: words that begin a family name ("van", "von", "der", "dos", "al") and that many
# unrelated people share. On its own such a word says nothing about who a person is (#682).
_own_particles = (
    "van",
    "von",
    "der",
    "den",
    "des",
    "dei",
    "del",
    "della",
    "delle",
    "dello",
    "degli",
    "dalla",
    "das",
    "dos",
    "las",
    "les",
    "los",
    "ter",
    "ten",
    "het",
    "auf",
    "vom",
    "zum",
    "zur",
    "bin",
    "ibn",
    "abu",
    "mac",
)


def _own_fam_clean(x: Sequence[Any]) -> list[str]:
    """Port of ``.own_fam_clean()``: a family name as Grobid can write it, without its noise.

    A word broken at a line end is joined ("Przybyl- Ski"), and what follows a hyphen with a
    space before it is no part of the name ("Hecker -Orcid", "Ruge - Orcid").
    """
    out = []
    for v in x:
        s = str(gsub("([[:alpha:]])-\\s+([[:alpha:]])", "\\1\\2", str(v), perl=True))
        out.append(str(trimws(sub("\\s+-.*$", "", s, perl=True))))
    return out


def _own_fam_keys(family: Sequence[Any], joined: bool = False) -> list[str]:
    """Port of ``.own_fam_keys()``: the words by which the paper's family names are matched.

    Each name's words of three letters or more, without its particles ("Van Lissa" ->
    "lissa"). A name of particles only ("Van Der") keeps the whole name, written together
    ("vander"). With *joined*, each name written together ("vanaert") is added, as a name runs
    together in an account name or a README.
    """
    out: list[str] = []
    for f in _own_fam_clean([v for v in family if not _na(v)]):
        a = _own_ascii(f) or ""
        w = [x for x in _split(a, "[^a-z]+") if len(x) >= 3]
        k = [x for x in w if x not in _own_particles]
        whole = re.sub("[^a-z]", "", a)
        if not k and len(whole) >= 3:
            k = [whole]
        if joined and len(whole) >= 3:
            k = [*k, whole]
        out.extend(k)
    return _unique(out)


def _own_names_author(x: Any, family: Sequence[Any], inside: bool = False) -> bool | None:
    """Port of ``.own_names_author()``: is a family name of the paper's authors written in *x*?

    *x* is an account name, a README, or the name an account gives itself. A key of
    :func:`_own_fam_keys` must be a whole word of *x*; with *inside* (an account name or a
    README, where names run together), a key of five letters or more, or a name written
    together, may also be part of a word. ``None`` (NA) when either side has no names.
    """
    if _na(x) or not len(family):
        return None
    wx = _own_fam_words(x)
    wa = _own_fam_keys(family)
    if not wx or not wa:
        return None
    if any(w in wx for w in wa):
        return True
    if not inside:
        return False
    long = [w for w in _own_fam_keys(family, joined=True) if len(w) >= 5]
    return any(w in y for w in long for y in wx)


def _own_person_family(people: str | Sequence[str | None] | None) -> list[str]:
    """The family part of each person in a list of people (``"Name; Name"``).

    Port of ``.own_person_family()``: the part before the comma of ``"Family, Given"``; otherwise
    every word after the first (``"Given Family"``, with any middle names), the first word when
    every other word is an initial (``"Smith AB"``), or the name itself when it is one word.
    """
    items: list[str | None] = (
        [people] if isinstance(people, str) or people is None else list(people)
    )
    out: list[str] = []
    for item in items:
        if item is None or _na(item):
            continue
        for q in re.split(";", str(item)):
            q = str(trimws(q))
            if not q:
                continue
            if "," in q:
                out.append(str(trimws(q.split(",", 1)[0])))
                continue
            w = [x for x in re.split(r"\s+", q) if x != ""]
            if len(w) == 1:
                out.append(q)
            elif all(grepl(r"^([[:upper:]][.]?){1,3}$", x) for x in w[1:]):
                out.append(w[0])
            else:
                out.append(" ".join(w[1:]))
    return out


def _own_people_author(people: Any, family: Sequence[Any], families: Any = None) -> bool | None:
    """Port of ``.own_people_author()``: is a paper author's family name a person's in *people*?

    *people* is a deposit's creators or contributors (``"Name; Name"``) or a reference's authors
    (``"Family, G; ..."``): a key of :func:`_own_fam_keys` must be a whole word of a person's
    family part. A given name, a particle or part of a word is no match (#682). *families*
    gives each person's family name where the source says it (the OSF does, as
    ``"Family; Family"``). ``None`` (NA) when either side has no names.
    """
    if _na(people) or not len(family):
        return None
    fam_s = _chr(families)
    if fam_s is not None and str(trimws(fam_s)) != "":
        fp = [str(trimws(f)) for f in re.split(";", fam_s)]
    else:
        fp = _own_person_family(str(people))
    wp = _unique([w for f in fp for w in _own_fam_words(f)])
    # a particle-only key ("vander") is a family part written together
    wp = [*wp, *(re.sub("[^a-z]", "", _own_ascii(f) or "") for f in fp)]
    wa = _own_fam_keys(family)
    if not wp or not any(len(w) >= 3 for w in wp) or not wa:
        return None
    return any(w in wp for w in wa)


def _own_full_match(people: Any, full: Sequence[str]) -> bool:
    """Port of ``.own_full_match()``: a paper author's full name (first and last word) among *people*."""
    if _na(people) or not len(full):
        return False

    def norm(x: Any) -> str:
        return re.sub("[^a-z ]", "", _own_ascii(x) or "")

    fn = [str(trimws(norm(f))) for f in full]
    fn = [f for f in fn if len(f) > 3]
    pp = [str(trimws(norm(q))) for q in re.split(";", str(people))]
    for f in fn:
        w = re.split(" +", f)
        ends = [w[0], w[-1]]
        for q in pp:
            words = re.split(" +", q)
            if all(e in words for e in ends):
                return True
    return False


_own_stop = (
    "this",
    "that",
    "with",
    "from",
    "were",
    "have",
    "their",
    "which",
    "these",
    "between",
    "using",
    "study",
    "data",
    "results",
    "based",
    "effect",
    "effects",
    "during",
    "after",
    "about",
    "there",
    "other",
    "while",
    "both",
    "into",
    "than",
    "also",
    "more",
    "such",
    "when",
    "they",
    "only",
    "analysis",
    "model",
    "models",
    "files",
    "file",
    "code",
    "script",
    "scripts",
    "readme",
    "final",
    "version",
    "figure",
    "table",
)


def _own_cwords(x: Any, n: int = 5) -> list[str]:
    """Port of ``.own_cwords()``: a text's content words of *n* letters or more."""
    s = _own_ascii(x)
    if s is None or s == "":
        return []
    return _unique([w for w in _split(s, "[^a-z]+") if len(w) >= n and w not in _own_stop])


def _own_tw(x: Any) -> list[str]:
    """Port of ``.own_tw()``: words of four letters or more, for "names the paper's title"."""
    s = _own_ascii(x)
    if s is None:
        return []
    return _unique([w for w in _split(s, "[^a-z0-9]+") if len(w) >= 4])


def _own_title_in(t: Any, x: Any) -> bool:
    """Port of ``.own_title_in()``: nearly all (80%) of the title's words (at least four) in *x*."""
    tw = _own_tw(t)
    if len(tw) < 4 or _na(x):
        return False
    xw = set(_own_tw(x))
    return sum(w in xw for w in tw) / len(tw) >= 0.8


def _own_doi_in(d: Any, x: Any) -> bool:
    """Port of ``.own_doi_in()``."""
    return not _na(d) and not _na(x) and str(d).lower() in str(x).lower()


def _own_rel_dois(x: Any, types: str) -> list[str]:
    """Port of ``.own_rel_dois()``: the DOIs of the related works whose relation is one of *types*."""
    if _na(x):
        return []
    parts = [str(trimws(p)) for p in str(x).split("|")]
    parts = [p for p in parts if grepl("^(" + types + "):", p, ignore_case=True)]
    d = [m for p in parts for m in regextract_all(r"10\.\d{4,9}/[^\s|]+", p, perl=True)]
    return _unique([re.sub(r"[.,;)]+$", "", m).lower() for m in d])


_own_org_stop = (
    "university",
    "universidad",
    "universitat",
    "universite",
    "universita",
    "universidade",
    "universiteit",
    "institute",
    "institut",
    "instituto",
    "istituto",
    "inst",
    "department",
    "dept",
    "center",
    "centre",
    "centro",
    "research",
    "national",
    "of",
    "the",
    "and",
    "for",
    "de",
    "la",
    "del",
    "der",
    "fur",
    "school",
    "college",
    "laboratory",
    "laboratories",
    "lab",
    "hospital",
    "medical",
    "medicine",
    "sciences",
    "science",
    "faculty",
    "academy",
    "and",
    "et",
    "di",
    "da",
    "do",
    "y",
    "e",
    "at",
    "in",
    "for",
    "group",
    "unit",
    "foundation",
    "health",
    "biology",
    "biological",
    "technology",
)


def _own_org_match(org: Any, affiliations: Sequence[str]) -> bool | None:
    """Port of ``.own_org_match()``: is an institute's name one of the paper's affiliations?

    Its own words (leaving out "University", "Institute", "of" and the like) are mostly in one
    affiliation, or its short form ("FISABIO", "NIEHS") is a word or the initials of one. NA
    when the name has no such words or the paper gives no affiliations.
    """
    if _na(org) or str(trimws(org)) == "" or not len(affiliations):
        return None
    # a submission number or other code is no name
    o = str(gsub("\\b[A-Za-z]*[0-9][A-Za-z0-9]*\\b", " ", str(org), perl=True))

    def words(s: str) -> list[str]:
        return [w for w in _split(_own_ascii(s) or "", "[^a-z]+") if w]

    ow = words(o)
    sig = _unique([w for w in ow if len(w) >= 3 and w not in _own_org_stop])
    short = _unique([s.lower() for s in re.findall(r"\b[A-Z]{3,10}\b", o)])
    if not sig and not short:
        return None
    for a in affiliations:
        aw = words(a)
        ini = "".join(w[0] for w in _split(_translit(a) or "", "[^A-Za-z]+") if w).lower()
        if (len(sig) >= 2 and sum(w in aw for w in sig) / len(sig) >= 0.6) or (
            len(sig) == 1 and len(sig[0]) >= 4 and sig[0] in aw
        ):
            return True
        if short and any(s in aw or s in ini for s in short):
            return True
    return False


_TITLE_COMMON = {
    "data",
    "code",
    "codes",
    "analysis",
    "analyses",
    "script",
    "scripts",
    "project",
    "projects",
    "paper",
    "study",
    "model",
    "models",
    "package",
    "pipeline",
    "pipelines",
    "tool",
    "tools",
    "software",
    "supplement",
    "supplementary",
    "materials",
    "method",
    "methods",
    "workflow",
    "the",
    "and",
    "for",
    "with",
    "from",
    "open",
    "source",
    "new",
    "lab",
    "group",
    "team",
    "github",
    "gitlab",
    "repository",
    "online",
    "toolbox",
    "app",
    "shiny",
}


def _own_title_names_repo(href: Sequence[Any], repo_type: Sequence[Any], title: Any) -> list[bool]:
    """Port of ``.own_title_names_repo()``: does the paper's title name a GitHub or GitLab repository?

    Its whole name, the first part of its name (before "-" or "_", at least 4 letters), or its
    account's name is a word of the title, not counting common words (#710).
    """
    hrefs, types = list(href), list(repo_type)
    if not hrefs or _na(title) or not str(title):
        return [False] * len(hrefs)
    tw = set(_split(_own_ascii(title) or "", "[^a-z0-9]+"))
    out = []
    for h, t in zip(hrefs, types, strict=True):
        if t not in ("github", "gitlab"):
            out.append(False)
            continue
        rest = re.sub(r"^(?:https?://)?(?:www\.)?(?:github|gitlab)\.com/", "", str(h), flags=re.I)
        parts = rest.split("/")
        if len(parts) < 2:
            out.append(False)
            continue
        owner = parts[0].lower()
        repo = re.sub(r"\.git$", "", parts[1].lower())
        whole = re.sub("[^a-z0-9]", "", repo)
        first = (_split(repo, "[-_.]") or [""])[0]
        own = re.sub("[^a-z0-9]", "", owner)
        cand = [
            *([whole] if len(whole) >= 3 else []),
            *([first] if len(first) >= 4 else []),
            *([own] if len(own) >= 4 else []),
        ]
        cand = [c for c in _unique(cand) if c not in _TITLE_COMMON]
        out.append(bool(cand) and any(c in tw for c in cand))
    return out


# ---- the classification ------------------------------------------------------------------------


@functools.lru_cache(maxsize=1024)
def _is_ref_list_heading(heading: str) -> bool:
    """Whether *heading* names the reference list ("7. References", "REFERENCES:", "References
    cited", "Literaturverzeichnis"); not one that only holds the word ("Preferences", "Reference
    group").

    metacheck's rule, or the rule of papers read as blocks, which knows more forms and languages.
    """
    from metacheck.io.grobid import _REF_LIST_HEADING
    from metacheck.io.xml_blocks import _blk_heading_kind

    bare = re.sub(r"\s", "", heading)
    return (
        re.search(_REF_LIST_HEADING, bare, re.IGNORECASE) is not None
        or _blk_heading_kind(heading) == "references"
    )


def _own_in_ref_list(sections: Sequence[Any]) -> list[bool]:
    """Port of ``.own_in_ref_list()``: whether each link stands only under the heading of a
    reference list.

    *sections*: per link, the sections of its sentences as "type:header", joined by " | "
    (:func:`_own_text_context`).
    """
    # a heading can hold the bar itself ("6 | References"): split only before the next "type:"
    return [
        all(
            _is_ref_list_heading(x.split(":", 1)[-1])
            for x in re.split(r" \| (?=(?:[a-z_]*|NA):)", _chr(s) or "")
        )
        for s in sections
    ]


#: Columns :func:`_repo_ownership` reads; any it is not given are NA
_own_columns = (
    "source",
    "repo_url",
    "repo_type",
    "context",
    "sections",
    "ref_text",
    "ref_authors",
    "ref_year",
    "ref_title",
    "citing",
    "citing_sections",
    "cites_others",
    "cites_own",
    "dep_title",
    "dep_description",
    "dep_creators",
    "dep_orcids",
    "dep_type",
    "dep_related",
    "dep_year",
    "dep_date",
    "dep_updated",
    "listed",
    "n_files",
    "has_data",
    "has_code",
    "pkg_layout",
    "file_paper_words",
    "readme",
    "osf_type",
    "osf_category",
    "osf_template",
    "osf_contributors",
    "gh_owner_name",
    "gh_stars",
    "gh_forks",
    "cff_dois",
    "dep_org",
    "dep_creator_families",
    "dep_n_creators",
)

_INSTALL_RX = (
    "install[.]packages|pip install|devtools::install_github|remotes::install_github"
    "|conda install|library[(]|import [a-z]|usage:|## install"
)
_OWN_WORDS = (
    r"\b(our|we|us)\b|data (and|&) (code|materials?) (are|is)|(are|is) (openly |publicly |freely )?"
    r"available (at|on|from|via|in)|have been (deposited|uploaded|made available)|can be "
    r"(found|accessed|downloaded)|data availability|code availability|preregist|pre-regist|supplementa"
)
_REUSE = (
    r"(obtained|downloaded|taken|retrieved|derived|adapted|sourced) from|publicly available "
    r"(data|dataset)|using (the )?[A-Za-z0-9._-]+ (package|toolbox|software|pipeline|library|algorithm)"
    r"|implemented in|(provided|developed|written) by|as described (in|by)|(package|toolbox|software"
    r"|pipeline|library) \("
)
_GITHUB_RELEASE = r"isSupplementTo:https?://github\.com/[^/ ]+/[^/ ]+/tree/"
_DEPOSIT_MARK = (
    r"\[(data ?set|computer software|software|code)\]|\bversion\b|\bv[0-9]+\.[0-9]|\b(zenodo|"
    r"figshare|dryad|dataverse|github|gitlab|software heritage|swh:|osf\b|open science framework"
    r"|repository|data repository)\b"
)
_RT_LINKS = (
    r"https?://\S+|\bdoi:\s*\S+|\b10\.\d{4,9}/\S+"
    r"|\b(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:io|org|com|net|edu)/\S*"
)
_PUB_TYPES = (
    "Preprint",
    "JournalArticle",
    "ConferencePaper",
    "Book",
    "BookChapter",
    "Dissertation",
    "Report",
)
_TEXT_TYPES = (
    "Text",
    "Preprint",
    "JournalArticle",
    "ConferencePaper",
    "Report",
    "Book",
    "BookChapter",
    "Dissertation",
)
_OSF_PROJECT_CATS = (
    "project",
    "data",
    "analysis",
    "methods and measures",
    "procedure",
    "hypothesis",
    "communication",
    "",
)
_REPO_DOI = r"10\.(5061|5281|6084|17632|7910|5255|3886|4121|15146|25338|5068|15482|5522|26180)/"
_REPO_DOI_HOSTS = (
    "dryad",
    "zenodo",
    "figshare",
    "dataverse",
    "reshare",
    "mendeley",
    "researchdata4tu",
    "dataone",
)
_DATA_FOR = (
    r"^\s*(data|code|scripts?|supplementary (data|code|materials?|information)|replication "
    r"(data|code|materials|package)|materials?|data and code|code and data)\b.{0,20}\b(for|from|of)\b"
)
_ACCOMPANIES = (
    r"\b(accompan(y|ies|ying)|supporting|for|associated with|underlying|to reproduce)\s+(the|this|our)"
    r"\s+(paper|manuscript|article|publication|study)\b"
)
_ACCOMPANIES_DESC = (
    r"\b(accompan(y|ies|ying)|for|underlying|to reproduce)\s+(the|this|our)\s+(paper|manuscript"
    r"|article|publication|study)\b"
)
_MADE_HERE = (
    r"\b(custom|our|in-house)[- ](written )?(code|scripts?|pipeline|software|analysis code)\b"
    r"|\b(code|scripts?|data|materials)\b[^.]{0,60}\b(used|produced|generated|written|developed|collected)\b"
    r"[^.]{0,20}\b(in|for|during) (this|the present|the current|our) (study|paper|work|article|analys[ie]s|manuscript)"
    r"|\bto reproduce (the|all|our|these) (results|analys[ie]s|figures|findings)"
    r"|\bwe (developed|wrote|built|created|implemented)\b"
    r"|\b(all|the) (experimental )?(materials|data)[^.]{0,40}(reported|analy[sz]ed) here\b"
    r"|\bdata and code (necessary|needed|required|used) to reproduce"
)
_FROM_EARLIER = (
    r"\b(original|previous|prior|earlier|first|parent) (study|studies|experiment|experiments|work"
    r"|dataset|data collection|paper|publication)\b"
    r"|\bas (noted|described|reported|detailed) (in|by) [A-Z][a-z]+ (et al|and)"
)
_PUB_MARK = (
    r"registered report|unpublished manuscript|\(manuscript\)|manuscript in preparation|\bin press\b"
    r"|\breport on\b|\bpreprint\b"
    r"|\b[0-9]{1,4}\s*\([0-9-]{1,5}\)\s*[,:]\s*[0-9a-z]+|\b(journal|proceedings|psychological science"
    r"|nature|science|plos)\b[^.]{0,40}\b[0-9]{1,4}\b"
)
_STATEMENT = (
    r"\b(can be found|are available|is available|available (at|on|from|via)|deposited|repository:"
    r"|pository:|(is|are) (located|stored|archived|hosted) (in|at|on))"
)
_AVAIL_TEXT = (
    r"\b(code|scripts?|notebooks?|software)\b[^.]{0,40}\b(used|needed|written)\b[^.]{0,30}\b(to|for) "
    r"(generate|reproduce|produce|run|perform|analy[sz]e)"
    r"|\b(source code|code) of [A-Za-z0-9-]+ is (freely |publicly |openly )?available"
)
_CRAN_PRESENTED = (
    r"\bavailable\b|\bhosted\b|can be (downloaded|installed)|\bour (open[- ]source )?(r )?package\b"
    r"|\bwe (developed|wrote|present|introduce)\b"
)
_SUPP_REL = (
    "IsSupplementTo|IsReferencedBy|IsCitedBy|IsDocumentedBy|IsDescribedBy|primary_article|article"
    "|IsSupplementedBy"
)


def _g(pattern: str, x: Any, ic: bool = False, perl: bool = False, fixed: bool = False) -> bool:
    """``grepl()`` of one value (NA gives FALSE)."""
    if _na(x):
        return False
    return bool(grepl(pattern, str(x), ignore_case=ic, perl=perl, fixed=fixed))


def _days(a: dt.date | None, b: dt.date | None) -> float | None:
    return None if a is None or b is None else (a - b).days / 365.25


def _as_date(v: Any) -> dt.date | None:
    """``as.Date(substr(v, 1, 10), optional = TRUE)``."""
    s = _chr(v)
    if s is None:
        return None
    try:
        return dt.date.fromisoformat(s[:10])
    except ValueError:
        try:
            return dt.datetime.strptime(s[:10], "%Y/%m/%d").date()
        except ValueError:
            return None


def _tok(o: str) -> list[str]:
    w = _split(re.sub("([a-z])([A-Z])", r"\1 \2", o), "[^A-Za-z]+")
    return [x.lower() for x in w if x]


def _repo_ownership(x: pd.DataFrame, pf: Mapping[str, Any]) -> pd.DataFrame:
    """Port of ``.repo_ownership()``: whose deposit is each repository link?

    *x* has one row per link: ``source`` ("text", "reference", or "datacite" for a deposit that
    only DataCite links to the paper), ``repo_url``, ``repo_type``,
    the citing text (``context``, ``sections`` for the main text; ``ref_text``, ``ref_authors``,
    ``ref_year``, ``ref_title``, ``citing``, ``citing_sections`` for the reference list), and the
    deposit's record and files (see :data:`_own_columns`); missing columns count as unknown.
    *pf* is the paper's facts (:func:`_own_paper_facts`). Returns *x* with ``ownership``,
    ``ownership_group`` ("own", "others", "not_data" or "unconfirmed") and ``ownership_reason``.
    """
    x = pd.DataFrame(x).reset_index(drop=True).copy()
    n = len(x)
    for cc in _own_columns:
        if cc not in x.columns:
            x[cc] = _ser([None] * n, "na")
    if n == 0:
        x["ownership"] = _ser([], "chr")
        x["ownership_group"] = _ser([], "chr")
        x["ownership_reason"] = _ser([], "chr")
        return x
    c = {cc: _col(x, cc) for cc in _own_columns}
    fam = list(pf.get("family") or [])
    pdoi = pf.get("doi")
    ptitle = pf.get("title")
    pyear = pf.get("year")
    pdate = pf.get("date")
    affs = list(pf.get("affiliations") or [])
    porc = list(pf.get("orcids") or [])
    pfull = list(pf.get("full") or [])
    title_words = _own_cwords(ptitle)
    fam3 = [w for w in (re.sub("[^a-z]", "", _own_ascii(f) or "") for f in fam) if len(w) >= 3]
    first_author = None if not fam else re.sub("[^a-z]", "", _own_ascii(fam[0]) or "")
    yr = None if pyear is None else _chr(float(pyear))
    labels: list[str] = []
    reasons: list[str] = []
    target = None
    if "datacite" in _col(x, "source"):
        from metacheck.db.doi import doi_clean

        target = _chr(doi_clean(pdoi))
        target = None if target is None else target.lower()
    preprint_rx = "^10\\.(" + _own_preprint_prefixes + "|17605/osf\\.io)/"
    for i in range(n):
        g = {cc: c[cc][i] for cc in _own_columns}
        rtype = _chr(g["repo_type"])
        href = _chr(g["repo_url"]) or "NA"
        source = _chr(g["source"])
        ref = source == "reference"
        said = _chr(g["context"] if source == "text" else g["citing"]) or ""
        rt = _chr(g["ref_text"]) if ref else None
        rt = rt or ""
        rd = _chr(g["readme"])
        dep_type = _chr(g["dep_type"])
        dc_kind = (
            None
            if dep_type is None
            else "text"
            if dep_type in _TEXT_TYPES
            else "software"
            if dep_type in ("Software", "Workflow", "ComputationalNotebook")
            else "data"
        )
        dep_date = _as_date(g["dep_date"])
        gap_years = _days(dep_date, pdate)
        # from its last change when known: a repository of the authors that was still changing
        # until shortly before the paper is not earlier work (#710)
        dep_updated = _as_date(g["dep_updated"])
        gap_years_last = _days(dep_updated if dep_updated is not None else dep_date, pdate)
        dy, ry = _num(g["dep_year"]), _num(g["ref_year"])
        dc_year_gap = None if dy is None or pyear is None else dy - pyear
        ref_year_gap = None if ry is None or pyear is None else ry - pyear
        creators = _chr(g["dep_creators"])
        families = _chr(g["dep_creator_families"])
        # how many creators the deposit has: the OSF names only the first 10 of a project's
        # contributors (#682); a list cut short shows who is among its creators, not who is not
        n_listed = len(_split(creators or "", ";"))
        n_total = _num(g["dep_n_creators"])
        creators_cut = creators is not None and (
            (rtype == "osf" and n_listed == 10) if n_total is None else n_listed < n_total
        )
        n_creators = n_total if n_total is not None else (None if creators_cut else n_listed)
        dc_creator_overlap = _own_people_author(creators, fam, families)
        ref_author_overlap = _own_people_author(_chr(g["ref_authors"]), fam) if ref else None
        osf_author = _own_people_author(_chr(g["osf_contributors"]), fam, families)
        if creators_cut and _F(osf_author):
            osf_author = None
        owner = (
            str(
                sub(
                    "^(https?://)?(www\\.)?(github|gitlab)[^/]*/([^/]+).*",
                    "\\4",
                    href,
                    ignore_case=True,
                )
            ).lower()
            if rtype in ("github", "gitlab")
            else None
        )
        # the account: its login, and the name its owner gives (#682)
        login_author = _own_names_author(owner, fam, inside=True)
        owner_name_author = _own_names_author(_chr(g["gh_owner_name"]), fam)
        owner_author = (
            True
            if _T(login_author) or _T(owner_name_author)
            else False
            if _F(login_author) or _F(owner_name_author)
            else None
        )
        # names in the README's opening only (its title and author line)
        readme_author = _own_names_author(None if rd is None else rd[:1500], fam, inside=True)
        readme_paper_words = None if rd is None else sum(w in title_words for w in _own_cwords(rd))
        readme_install = rd is not None and _g(_INSTALL_RX, rd, ic=True)
        own_wording = _g(_OWN_WORDS, said, ic=True, perl=True)
        avail_section = _g(
            "availab|supplement|accessib|open (data|science|practices)|data sharing|transparen|resource",
            _chr(g["sections"]),
            ic=True,
        ) or _g(
            "availab|supplement|accessib|open (data|science|practices)|data sharing|transparen",
            _chr(g["citing_sections"]),
            ic=True,
        )
        # A link that stands only under the heading of the reference list is a reference, also
        # when the conversion found no reference list and gave its lines to the section before it:
        # spaCy's Zenodo record, cited as software, stood under "References" with the section type
        # of the data availability statement above it, and was called the paper's own
        ref_list = source == "text" and _own_in_ref_list([g["sections"]])[0]
        avail_section = avail_section and not ref_list
        # Zenodo's copy of a release of a GitHub repository
        gh_release = rtype == "zenodo" and _g(_GITHUB_RELEASE, _chr(g["dep_related"]), ic=True)
        reuse_wording = _g(_REUSE, said, ic=True, perl=True)

        # 1. not a deposit: an OSF preprint, a publication type with a few files at most, or a
        #    reference whose deposit could not be listed and is no data repository's record or
        #    OSF project
        osf_type = _chr(g["osf_type"])
        osf_cat = _chr(g["osf_category"])
        osf_project = rtype == "osf" and (
            osf_cat in _OSF_PROJECT_CATS or osf_type == "registrations"
        )
        osf_node = rtype == "osf" and osf_type in ("nodes", "registrations")
        repo_doi = _g(_REPO_DOI, href, ic=True) or rtype in _REPO_DOI_HOSTS
        nf = _num(g["n_files"])
        few_files = not _T(g["listed"]) or (nf is not None and nf <= 3)
        data_mark = _g(_DEPOSIT_MARK, rt, ic=True, perl=True)
        rt_words = str(gsub(_RT_LINKS, " ", rt, ignore_case=True, perl=True))
        deposit_words = _g(_DEPOSIT_MARK, rt_words, ic=True, perl=True)
        publication = (
            osf_type == "preprints"
            or (dep_type in _PUB_TYPES and few_files)
            or (
                ref
                and not _T(g["listed"])
                and dc_kind not in ("data", "software")
                and not osf_project
                and not osf_node
                and not repo_doi
                and not deposit_words
            )
        )

        # 2. made for this paper: the README or the record names the paper (its DOI, or 80% of
        #    its title's words), relates to its DOI, or the reference's title begins "Data for"
        rel = _chr(g["dep_related"])
        dc = _paste0(g["dep_title"]) + " " + _paste0(g["dep_description"])
        # A deposit that only DataCite links to the paper: no sentence of the paper is about it.
        # Dryad names the papers that reused the data as "article" beside the "primary_article",
        # and other repositories name the papers that cite them too. Only a primary article or a
        # supplement says which paper a deposit belongs to, before any mention in the record. A
        # preprint named beside the article need not be another study; the DOI we asked for
        # counts also when it is a preprint's. A README can cite a paper, or say that it
        # "accompanies the paper", when the deposit is another study's.
        reverse = source == "datacite"
        primary = (
            [
                v
                for v in _own_rel_dois(rel, "primary_article|IsSupplementTo")
                if v == target or not _g(preprint_rx, v, perl=True)
            ]
            if reverse
            else []
        )
        names_paper = (
            (primary == [target] if primary else _own_title_in(ptitle, _chr(g["dep_title"])))
            if reverse
            else _own_title_in(ptitle, rd)
            or _own_doi_in(pdoi, rd)
            or _own_title_in(ptitle, dc)
            or _own_doi_in(pdoi, dc)
            or (
                pdoi is not None
                and rel is not None
                and (
                    pdoi in _own_rel_dois(rel, "IsSupplementTo")
                    if rtype == "icpsr"
                    else pdoi in rel.lower()
                )
            )
        ) or (ref and _g(_DATA_FOR, _chr(g["ref_title"]), ic=True, perl=True))
        # named after the paper: "Smith_et_al_2020", "Smith et al. (2020)", or a README that
        # says it accompanies this paper
        repo_name = (
            str(
                sub(
                    "^(?:https?://)?(?:www\\.)?git(?:hub|lab)[^/]*/[^/]+/([^/?#]+).*$",
                    "\\1",
                    href,
                    perl=True,
                    ignore_case=True,
                )
            ).lower()
            if rtype in ("github", "gitlab")
            else ""
        )
        r_low = (rd or "").lower()
        accompanies = _g(_ACCOMPANIES, r_low, perl=True)
        fa = first_author
        if fa is None or len(fa) < 3:
            named_after = accompanies
        else:
            named_after = (
                (
                    repo_name != ""
                    and fa in re.sub("[^a-z]", "", repo_name)
                    and (_g("et.?al", repo_name) or (yr is not None and yr in repo_name))
                )
                or (
                    yr is not None
                    and _g("\\b" + fa + "\\s+et\\s+al\\.?,?\\s*\\(?(" + yr + ")", r_low, perl=True)
                )
                or accompanies
            )
        names_paper = names_paper or (named_after and not reverse)

        # authorship: a family name of the paper's authors among the reference's authors, the
        # deposit's creators (20 at most: community software lists many), the OSF
        # contributors, the account name, or the README
        author_raw = (
            _T(ref_author_overlap)
            or (_T(dc_creator_overlap) and n_creators is not None and n_creators <= 20)
            or _T(osf_author)
            or _T(owner_author)
            or _T(readme_author)
        )
        # a text record of a few files by others is a document
        publication = publication or (
            dep_type == "Text" and nf is not None and nf <= 3 and not author_raw and rtype != "osf"
        )
        stars, forks = _num(g["gh_stars"]), _num(g["gh_forks"])
        popular = (stars is not None and stars > 50) or (forks is not None and forks > 20)
        pkg_words = ref and _g(
            r"\b(package|toolbox|library|plug-?in)\b", _chr(g["citing"]), ic=True, perl=True
        )
        code_host = rtype in ("github", "gitlab") or dep_type in ("Software", "Workflow")
        tool = _T(g["pkg_layout"]) or (readme_install and code_host) or pkg_words
        known_not_author = (
            (
                _F(dc_creator_overlap)
                and n_creators is not None
                and n_creators <= 20
                and not creators_cut
            )
            or _F(osf_author)
            or _F(owner_author)
        )
        reused = reuse_wording or _T(g["cites_others"])
        old = gap_years is not None and gap_years < -3 and not osf_project
        old_last = gap_years_last is not None and gap_years_last < -3 and not osf_project
        recent = (gap_years is not None and gap_years >= -1.5) or (
            gap_years is None
            and (
                (dc_year_gap is not None and dc_year_gap >= -1)
                or (ref_year_gap is not None and ref_year_gap >= -1)
            )
        )
        presented = own_wording or avail_section
        fpw = _num(g["file_paper_words"])
        shares_words = (fpw is not None and fpw > 0) or (
            readme_paper_words is not None and readme_paper_words > 0
        )
        code = (
            rtype in ("github", "gitlab")
            or dep_type in ("Software", "Workflow")
            or (_T(g["has_code"]) and not _T(g["has_data"]))
        )
        kind = "code" if code else "data"

        # the deposit's creators' ORCID iDs among the paper's settle authorship, as does a paper
        # author's full name among the OSF contributors or creators
        dep_orc = re.findall(r"\d{4}-\d{4}-\d{4}-\d{3}[0-9X]", _chr(g["dep_orcids"]) or "")
        orcid_author = bool(dep_orc) and bool(porc) and any(o in porc for o in dep_orc)
        name_author = (
            _own_full_match(_chr(g["gh_owner_name"]), pfull)
            or _own_full_match(_chr(g["osf_contributors"]), pfull)
            or _own_full_match(creators, pfull)
        )
        # (H) a code-host account named after a paper author ("WonLab") or one of the paper's
        # institutes ("AllenNeuralDynamics")
        owner_raw = (
            str(
                sub(
                    "^(?:https?://)?(?:www\\.)?git(?:hub|lab)[^/]*/([^/?#]+).*$",
                    "\\1",
                    href,
                    perl=True,
                    ignore_case=True,
                )
            )
            if rtype in ("github", "gitlab")
            else None
        )
        host_author = False
        if owner_raw is not None and "/" not in owner_raw:
            t = _tok(owner_raw)
            t2 = [re.sub("(lab|labs|group)$", "", w) for w in t]
            if fam3 and any(f in [*t, *(w for w in t2 if len(w) >= 3)] for f in fam3):
                host_author = True
            elif affs:
                core = [
                    w
                    for w in _unique(t)
                    if w not in ("lab", "labs", "group", "the", "of", "and", "for")
                ]
                for a in affs:
                    aw = [w for w in _split(_own_ascii(a) or "", "[^a-z]+") if w]
                    wc = _split(
                        re.sub("([a-z])([A-Z])", r"\1 \2", _translit(a) or ""), "[^A-Za-z]+"
                    )
                    ini = "".join(w[0] for w in wc if re.match("^[A-Z]", w)).lower()
                    if (len(core) >= 2 and all(w in aw for w in core)) or (
                        len(core) == 1 and len(core[0]) >= 4 and (core[0] in aw or core[0] in ini)
                    ):
                        host_author = True
                        break
        # (I) the institute that submitted a sequence or expression archive's record, which
        # names no people (#660): only for a record without people
        org_match = None if creators is not None else _own_org_match(_chr(g["dep_org"]), affs)
        author = author_raw or orcid_author or name_author or host_author or _T(org_match)
        org_only = _T(org_match) and not (author_raw or orcid_author or name_author or host_author)
        # (J) an R package on CRAN (#478, #660): the paper's own when the paper presents it
        cran = rtype == "cran"
        cran_title = False
        if cran:
            from metacheck.archives.cran import _cran_pkg_of

            pk = _cran_pkg_of(href)
            if pk is not None and ptitle is not None:
                tw = _split(_own_ascii(ptitle) or "", "[^a-z0-9.]+")
                cran_title = str(pk).lower() in tw
        cran_presented = presented or cran_title or _g(_CRAN_PRESENTED, said, ic=True, perl=True)
        cran_others = cran and not author and creators is not None
        # (K) ICPSR and openICPSR (#660): a study's creators are its investigators
        icpsr_others = rtype == "icpsr" and not author and creators is not None
        known_not_author = (known_not_author or (_F(org_match) and creators is None)) and not author

        # names another paper: "is supplement to" (or Dryad's primary article, Figshare's
        # article) a different article's DOI, preprint servers left out
        d = [
            v
            for v in _own_rel_dois(rel, _SUPP_REL)
            if not _g(preprint_rx, v, perl=True)
            and not _g("^10\\.5281/|^10\\.6084/|^10\\.5061/", v)
        ]
        other_paper = (
            bool(primary) and target not in primary
            if reverse
            else bool(d) and pdoi is not None and pdoi not in d
        )
        this_paper = False
        if pdoi is not None:
            cff = _chr(g["cff_dois"])
            dd = [*_own_rel_dois(rel, "primary_article|article"), *_split(cff or "", " ")]
            txt = (
                (_paste0(g["dep_title"]) + " " + _paste0(g["dep_description"])).lower()
                if rtype in ("github", "gitlab", "osf")
                else ""
            )
            this_paper = pdoi in dd or _g(_ACCOMPANIES_DESC, txt, perl=True)
        names_paper = names_paper or (this_paper and not reverse)
        # a software paper's own repository: its name is a word of the paper's title (#710)
        title_names_repo = _own_title_names_repo([href], [rtype], ptitle)[0]
        old_osf_others = rtype == "osf" and gap_years is not None and gap_years < -5 and not author
        # a plan or protocol is not a publication
        plan = _g(
            "analysis plan|protocol|pre-?registration|registered report",
            _paste0(g["dep_title"]),
            ic=True,
        )
        publication = publication and not plan

        # the citing sentence: eLife's "copy archived at", made for this study, from earlier work
        elife_copy = _g("copy archived at", said, ic=True)
        made_here = _g(_MADE_HERE, said, ic=True, perl=True)
        from_earlier = _g(_FROM_EARLIER, said, perl=True)
        elife_copy = elife_copy and not tool and not popular
        publication = publication and not made_here

        # the reference itself: a publication's marks without a deposit's, a sentence of the
        # paper's own data statement, an availability statement in the citing sentence,
        # software marks
        pub_mark = _g(_PUB_MARK, rt, ic=True, perl=True)
        ref_publication = ref and pub_mark and not data_mark
        statement_ref = (
            ref
            and _g(_STATEMENT, rt, ic=True, perl=True)
            and not _g("^\\s*[A-Z][^.,]{1,40},\\s*[A-Z]", rt, perl=True)
            and not _g(
                "\\b(19|20)[0-9]{2}\\b",
                str(sub("https?://\\S+|10\\.[0-9]{4,9}/\\S+", "", rt)),
                perl=True,
            )
        )
        avail_cite = ref and _g(_own_avail_cite_rx, _chr(g["citing"]) or "", ic=True, perl=True)
        avail_text = source == "text" and (
            avail_section or _g(_AVAIL_TEXT, said, ic=True, perl=True)
        )
        ref_tool = ref and _g(
            r"\[computer software\]|\b(r|python|matlab|julia) package\b", rt, ic=True, perl=True
        )
        publication = (publication or ref_publication) and not statement_ref and not avail_cite
        tool = (tool and not (avail_text and not popular)) or ref_tool

        # a preprint server's DOI, or an OSF preprint, is a publication
        osf_id = (
            str(sub("^.*osf\\.io/([a-z0-9]{5}).*$", "\\1", href, ignore_case=True)).lower()
            if rtype == "osf"
            else None
        )
        preprint_pub = (
            _g(_own_preprint_rx, href, ic=True)
            or osf_type == "preprints"
            or (osf_id is not None and _osf_id_in_ref(osf_id, rt))
        )
        # eLife's "copy archived at <name>" with a paper author's family name
        archived_by = False
        m = regextract_all("copy archived at ([^,;)]+)", said, ignore_case=True) if said else []
        if m:
            w = [re.sub("[^a-z]", "", v) for v in re.split(r"\s+", _own_ascii(" ".join(m)) or "")]
            archived_by = bool(fam3) and any(f in w for f in fam3)
        # an availability sentence naming the reference's creator as the source, when that
        # creator is not a paper author, says the data are the creator's
        names_creator = False
        if ref:
            c1 = str(sub("^\\s*([^,.(]{3,80}).*$", "\\1", rt, perl=True))
            w = [v for v in _split(_own_ascii(c1) or "", "[^a-z]+") if len(v) >= 4]
            if w and said:
                ms = regextract_all(
                    "\\b(from|by|of|at|through|via)\\s+(the\\s+)?[^.;]{0,60}",
                    said,
                    ignore_case=True,
                    perl=True,
                )
                names_creator = any(
                    any(v in _split(_own_ascii(s_) or "", "[^a-z]+") for v in w) for s_ in ms
                )
        avail_cite = avail_cite and not (names_creator and not author)
        publication = publication or preprint_pub

        e, o = "own_earlier_" + kind, "others_" + kind
        steps: list[tuple[bool, str, str]] = [
            (
                publication,
                "not_data",
                "a publication: a preprint, an article or a manuscript, not a deposit",
            ),
            (cran_others, "others_code", "an R package on CRAN by others"),
            (
                icpsr_others,
                "others_data",
                "an ICPSR study whose investigators are not the paper's authors",
            ),
            (
                cran and author and cran_presented,
                "own_this",
                "an R package on CRAN by the paper's authors, presented in the paper",
            ),
            (
                cran and author,
                "own_earlier_code",
                "an R package on CRAN by the paper's authors, used in the paper",
            ),
            (statement_ref, "own_this", "the reference is the paper's own data statement"),
            (
                names_paper,
                "own_this",
                "the deposit names this paper (its DOI, its title, or a link to it)",
            ),
            (
                title_names_repo,
                "own_this",
                "the paper's title names the repository: a tool the paper presents",
            ),
            (archived_by, "own_this", "eLife's archived copy is credited to a paper author"),
            (elife_copy, "own_this", "eLife archived it as this paper's code"),
            (
                made_here and not other_paper,
                "own_this",
                "the paper says it was made for this study",
            ),
            (
                avail_cite and not tool and not popular and not other_paper,
                "own_this",
                "the citing sentence is an availability statement",
            ),
            (from_earlier and author, e, "the paper says it comes from the authors' earlier work"),
            (
                from_earlier and known_not_author,
                o,
                "the paper says it comes from earlier work by others",
            ),
            (other_paper and author, e, "the deposit belongs to another paper by the authors"),
            (other_paper, o, "the deposit belongs to another paper, by others"),
            (
                old_osf_others,
                o,
                "an OSF project more than 5 years older than the paper, without a paper author",
            ),
            (popular and author, "own_earlier_code", "a widely used tool by the authors"),
            (popular, "others_code", "a widely used tool by others"),
            (tool and author, "own_earlier_code", "a tool by the authors"),
            (tool, "others_code", "a tool by others"),
            (
                old_last and author,
                e,
                "the authors' deposit last changed more than 3 years before the paper",
            ),
            # not the authors' own: theirs is judged by its last change, above (#710)
            (old and not author, o, "a deposit more than 3 years older than the paper, by others"),
            (
                ref and author and recent,
                "own_this",
                "a reference by the authors, from about the paper's time",
            ),
            (ref and author, e, "an older reference by the authors"),
            (ref, o, "a reference by others"),
            (
                ref_list and author and recent,
                "own_this",
                "a link in the reference list by the authors, from about the paper's time",
            ),
            (ref_list and author, e, "an older link in the reference list by the authors"),
            (ref_list, o, "a link in the reference list, by others"),
            (
                known_not_author and not presented and not shares_words,
                o,
                "made by others, and not presented as the paper's own",
            ),
            (
                known_not_author and reused,
                o,
                "made by others, and the sentence says it is used or taken from them",
            ),
            (
                org_only and reuse_wording,
                o,
                "the sentence says it is taken from elsewhere, and only the institute is shared",
            ),
            # a link is taken for the paper's own unless shown otherwise because the paper gives
            # it; a DataCite search has no such evidence
            (reverse, "unconfirmed", "the available record does not establish ownership"),
            (
                gh_release and known_not_author and not presented,
                "others_code",
                "Zenodo's copy of a GitHub release made by others, and not presented as the paper's own",
            ),
            (True, "own_this", "a link in the main text, not shown to be anyone else's"),
        ]
        lab, why = next((lb, wy) for ok, lb, wy in steps if ok is True)
        labels.append(lab)
        reasons.append(why)
    x["ownership"] = _ser(labels, "chr")
    x["ownership_group"] = _ser(
        [
            lb
            if lb == "unconfirmed"
            else next((g for g in ("own", "others") if lb.startswith(g)), "not_data")
            for lb in labels
        ],
        "chr",
    )
    x["ownership_reason"] = _ser(reasons, "chr")
    return x
