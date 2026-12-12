"""A paper stored in metacheck's older form, brought to the 12.x form (port of ``R/import-bibr10.R``).

Before bibr export schema 12, metacheck saved a paper converted from Grobid's output as JSON
without a ``schema_version`` (its info says bibr 10.x). :func:`metacheck.papers.io.read_bibr`
reads such a file as it always did and :func:`_bibr10_to_bibr12` then gives the paper the
tables and columns of the 12.x form, as :func:`metacheck.io.grobid_bibr12._grobid_to_bibr12`
makes them, so that every paper has one form whatever it was read from. What differs between
the two forms:

* sections, references and the targets of cross-references counted from 0, and count from 1;
* a cross-reference's ``xref_id`` was the row it cites, which is ``target_id``; ``xref_id``
  is the row's own key;
* a caption or footnote was text in a section of type "figure", "table" or "foot"; it is text
  without a section that ``figure``, ``table`` or ``footnote`` points at with ``text_id``;
* an author's affiliation was a column of ``author``, and is the ``affiliation`` table.

The text rows keep their order and their ``text_id``, so a caption of several sentences stays
several rows. Only this one older layout is converted: a file without a ``schema_version``
that has another layout stops with a message.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from typing import Any

import pandas as pd

from metacheck._r.base import as_character, trimws
from metacheck._r.regex import grepl, gsub, sub
from metacheck._values import as_int, is_missing, is_true
from metacheck.papers.model import Paper

__all__: list[str] = []

_WARNING = (
    "The paper was saved in metacheck's older form and brought to the 12.x form on reading: "
    "a caption of several sentences is several text rows, and the source file's SHA-256 is "
    "unknown."
)
_XREF_TYPES = {
    "bibr": "bib",
    "bib": "bib",
    "figure": "figure",
    "table": "table",
    "foot": "foot",
    "formula": "equation",
    "equation": "equation",
}


def _bibr12_section_type(x: Sequence[Any]) -> list[Any]:
    """Port of ``.bibr12_section_type()``: the 12.x section types of Grobid's section types.

    Types 12.x does not have are "unknown"; missing types stay missing.
    """
    from metacheck.io.grobid_bibr12 import _SECTION_TYPES, _SECTION_VOCAB

    out: list[Any] = []
    for v in x:
        if is_missing(v):
            out.append(None)
            continue
        t = _SECTION_TYPES.get(str(v), str(v))
        out.append(t if t in _SECTION_VOCAB else "unknown")
    return out


def _na_if_empty(x: Sequence[Any]) -> list[str | None]:
    """``as.character(x)``, with an empty or blank value missing."""
    out: list[str | None] = []
    for v in x:
        s = None if is_missing(v) else as_character(v)
        out.append(None if s is None or trimws(s) == "" else s)
    return out


class _TableView:
    """Uniform column reader over either a materialised DataFrame or raw JSON records."""

    __slots__ = ("columns", "df", "nrows", "records")

    def __init__(
        self,
        df: pd.DataFrame | None,
        records: list[dict[str, Any]] | None,
        columns: Sequence[str],
    ) -> None:
        self.df = df
        self.records = records
        self.columns = tuple(columns)
        self.nrows = len(df) if df is not None else (len(records) if records is not None else 0)

    def has_cols(self, *names: str) -> bool:
        return all(c in self.columns for c in names)

    def col(self, name: str) -> list[Any]:
        if self.df is not None:
            return _col(self.df, name)
        if self.records is None or name not in self.columns:
            return [None] * self.nrows
        out: list[Any] = []
        for r in self.records:
            v = r.get(name)
            out.append(None if not isinstance(v, list | dict) and is_missing(v) else v)
        return out


def _view(paper: Paper, name: str) -> _TableView | None:
    """View table *name* without materialising raw JSON records into a DataFrame."""
    raw = paper._raw_records(name)
    if raw is not None:
        records, columns = raw
        return _TableView(None, records, columns)
    val = paper._tables.get(name)
    if isinstance(val, pd.DataFrame):
        return _TableView(val, None, list(val.columns))
    if val is None and name in paper._tables:
        from metacheck.papers.schema import base_table_columns, table_names

        if name in table_names():
            cols = [c for c, _ in base_table_columns(name)]
            return _TableView(None, [], cols)
        return None
    return None


def _col(df: Any, name: str) -> list[Any]:
    """``df[[name]] %||% rep(NA, NROW(df))`` as a list (``None`` for missing values)."""
    if isinstance(df, _TableView):
        return df.col(name)
    if not isinstance(df, pd.DataFrame):
        return []
    if name not in df.columns:
        return [None] * len(df)
    return [None if not isinstance(v, list | dict) and is_missing(v) else v for v in df[name]]


def _ints(x: Sequence[Any]) -> list[int | None]:
    return [as_int(v) for v in x]


def _from1(ids: Sequence[Any]) -> list[int | None]:
    """Ids that counted from 0 count from 1."""
    out = _ints(ids)
    return [None if i is None else i + 1 for i in out] if 0 in out else out


def _cell_strings(v: Any) -> list[str]:
    """``as.character(unlist(v))``."""
    if v is None:
        return []
    if isinstance(v, list | tuple):
        out: list[str] = []
        for e in v:
            out.extend(_cell_strings(e))
        return out
    if isinstance(v, dict):
        return _cell_strings(list(v.values()))
    if is_missing(v):
        return ["NA"]
    return [str(as_character(v))]


def _persons(x: Sequence[Any]) -> list[list[dict[str, Any]]]:
    """The 12.x person objects of the older ``authors``/``editors`` cells (data frames of
    given and family names)."""
    out: list[list[dict[str, Any]]] = []
    for p in x:
        if isinstance(p, pd.DataFrame):
            records = p.to_dict("records") if len(p) else []
        elif isinstance(p, list):
            records = [r for r in p if isinstance(r, dict)]
        else:
            records = []
        out.append(
            [
                {
                    "given": None if is_missing(r.get("given")) else r.get("given"),
                    "family": None if is_missing(r.get("family")) else r.get("family"),
                }
                for r in records
            ]
        )
    return out


def _bibr10_to_bibr12(paper: Paper, file_name: str | None = None) -> Paper:
    """Port of ``.bibr10_to_bibr12()``: a paper read from metacheck's older JSON in 12.x form.

    *paper* is the paper the older reader made from a file without a ``schema_version``;
    *file_name* names the file in the message for a layout that cannot be converted.
    """
    from metacheck.io.bibr12 import (
        BIBR12_COLS,
        _bibr12_bib_type,
        _bibr12_doi,
        _bibr12_info,
        _bibr12_paper,
        _converter,
        _now_utc,
    )

    if file_name is None:
        file_name = str(paper.paper_id)
    tx = _view(paper, "text")
    sec = _view(paper, "section")
    known = (
        tx is not None
        and tx.has_cols("text", "text_id", "section_id")
        and sec is not None
        and sec.has_cols("section_id", "section_type")
    )
    info = paper.get("info")
    if not known:
        version = None
        if isinstance(info, pd.DataFrame) and "bibr_version" in info.columns and len(info):
            version = info["bibr_version"].iloc[0]
        raise ValueError(
            f"{file_name} was saved in an older form of bibr output that metacheck no longer "
            f"reads (bibr {'?' if is_missing(version) else version}); convert the paper "
            "again with convert()"
        )
    assert tx is not None and sec is not None

    # sections: the float sections go, the others are numbered from 1 ----
    sec_id = _col(sec, "section_id")
    sec_type = _col(sec, "section_type")
    sec_header = _col(sec, "header")
    is_float = [t in ("figure", "table", "foot") for t in sec_type]
    keep = [i for i, f in enumerate(is_float) if not f]
    header = _na_if_empty([sec_header[i] for i in keep])
    header = [None if h is not None and grepl(r"^\[div-\d+\]$", h) else h for h in header]
    sections: dict[str, list[Any]] = {
        "section_id": list(range(1, len(keep) + 1)),
        "header": header,
        "level": [1] * len(keep),
        "section_type": _bibr12_section_type([sec_type[i] for i in keep]),
    }
    # match(tx$section_id, keep$section_id): numbers compare as numbers
    kept_ids: dict[Any, int] = {}
    for pos, i in enumerate(keep, 1):
        kept_ids.setdefault(_key(sec_id[i]), pos)
    tx_sid = _col(tx, "section_id")
    tx_tid = _col(tx, "text_id")
    tx_text = _col(tx, "text")
    text_section = [None if s is None else kept_ids.get(_key(s)) for s in tx_sid]

    # Pre-index text rows and sections by section_id key for O(1) lookup per float.
    tx_rows_by_key: dict[Any, list[int]] = {}
    for i, s in enumerate(tx_sid):
        if s is not None:
            tx_rows_by_key.setdefault(_key(s), []).append(i)
    sec_first_by_key: dict[Any, int] = {}
    for i, x in enumerate(sec_id):
        if x is not None:
            sec_first_by_key.setdefault(_key(x), i)

    # figures, tables and footnotes point at their text ----
    def rows_of(section_ids: Sequence[Any]) -> list[int]:
        # a float without a section has no rows of its own (U261: metacheck's %in%
        # matches NA to NA and gives it every text row without a section)
        wanted = {_key(s) for s in section_ids if s is not None}
        if not wanted:
            return []
        if len(wanted) == 1:
            return tx_rows_by_key.get(next(iter(wanted)), [])
        return [i for i, s in enumerate(tx_sid) if s is not None and _key(s) in wanted]

    def float_cols(df: Any) -> dict[str, list[Any]]:
        sid = _col(df, "section_id")
        n = len(sid)
        tid: list[Any] = []
        said: list[str] = []
        head: list[Any] = []
        for s in sid:
            k = None if s is None else _key(s)
            rows = tx_rows_by_key.get(k, ()) if k is not None else ()
            tid.append(as_int(tx_tid[rows[0]]) if rows else None)
            said.append(" ".join("NA" if tx_text[r] is None else str(tx_text[r]) for r in rows))
            mi = sec_first_by_key.get(k) if k is not None else None
            head.append(sec_header[mi] if mi is not None else None)
        caption = _na_if_empty(_col(df, "caption"))
        said_na = _na_if_empty(said)
        caption = [c if c is not None else s for c, s in zip(caption, said_na, strict=True)]
        stripped = [
            None
            if h is None
            else gsub(r"[^0-9A-Za-z.]|^(fig(ure)?|tab(le)?)\.?", "", str(h), ignore_case=True)
            for h in head
        ]
        return {
            "id": list(range(1, n + 1)),
            "label": _na_if_empty(stripped),
            "text_id": tid,
            "caption": caption,
            "page_number": _ints(_col(df, "page_number")),
        }

    fig_df = _view(paper, "figure")
    fig = float_cols(fig_df)
    figure = {
        "figure_id": fig["id"],
        "label": fig["label"],
        "text_id": fig["text_id"],
        "image": _col(fig_df, "image"),
        "caption": fig["caption"],
        "page_number": fig["page_number"],
    }
    tab_df = _view(paper, "table")
    tab = float_cols(tab_df)
    table = {
        "table_id": tab["id"],
        "label": tab["label"],
        "text_id": tab["text_id"],
        "html": _col(tab_df, "html"),
        "contents": _col(tab_df, "contents"),
        "caption": tab["caption"],
        "page_number": tab["page_number"],
    }
    foot_rows = rows_of([s for s, t in zip(sec_id, sec_type, strict=True) if t == "foot"])
    footnote: dict[str, list[Any]] = {
        "footnote_id": list(range(1, len(foot_rows) + 1)),
        "label": [None] * len(foot_rows),
        "text_id": [as_int(tx_tid[r]) for r in foot_rows],
    }

    # references ----
    bib = _view(paper, "bib")
    bib_ids = _ints(_col(bib, "bib_id"))
    year = _ints(_col(bib, "year"))
    n_bib = len(bib_ids)
    bib_tbl: dict[str, list[Any]] = {
        "bib_id": _from1(bib_ids),
        "text_id": _ints(_col(bib, "text_id")),
        "bib_type": _bibr12_bib_type(_col(bib, "bib_type")),
        "doi": _bibr12_doi(_na_if_empty(_col(bib, "doi"))),
        "title": _na_if_empty(_col(bib, "title")),
        "authors": _na_if_empty(_col(bib, "authors")),
        "editors": _na_if_empty(_col(bib, "editors")),
        "publisher": _na_if_empty(_col(bib, "publisher")),
        "year": year,
        "year_suffix": _na_if_empty(_col(bib, "year_suffix")),
        "published_date": [
            f"{y:04d}" if y is not None and 1000 <= y <= 2999 else None for y in year
        ],
        "container": _na_if_empty(_col(bib, "container")),
        "volume": _na_if_empty(_col(bib, "volume")),
        "issue": _na_if_empty(_col(bib, "issue")),
        "first_page": _na_if_empty(_col(bib, "first_page")),
        "last_page": _na_if_empty(_col(bib, "last_page")),
        "is_in_press": [False] * n_bib,
    }
    zero_based = n_bib > 0 and 0 in bib_ids

    # cross-references: xref_id was the row cited ----
    xr = _view(paper, "xref")
    xr_type = _col(xr, "xref_type")
    rows = [i for i, t in enumerate(xr_type) if t in _XREF_TYPES]
    xr_ids_all = _col(xr, "xref_id")
    target = [as_int(xr_ids_all[i]) for i in rows]
    # the rows of the older form were numbered from 0 in document order
    if zero_based or 0 in target:
        target = [None if t is None else t + 1 for t in target]
    contents = _col(xr, "contents")
    xr_text = _col(xr, "text_id")
    xref: dict[str, list[Any]] = {
        "xref_id": list(range(1, len(rows) + 1)),
        "target_id": target,
        "xref_type": [_XREF_TYPES[xr_type[i]] for i in rows],
        "contents": [None if contents[i] is None else as_character(contents[i]) for i in rows],
        "text_id": [as_int(xr_text[i]) for i in rows],
    }

    # authors and their affiliations ----
    from metacheck.papers.schema import _r_as_logical

    au = _view(paper, "author")
    n_au = au.nrows if au is not None else 0
    affs = [
        [a for a in _cell_strings(v) if a != "NA" and trimws(a) != ""]
        for v in _col(au, "affiliation")
    ]
    aff_text = list(dict.fromkeys(a for x in affs for a in x))
    corr_vals = _col(au, "corresponding")
    author: dict[str, list[Any]] = {
        "author_id": list(range(1, n_au + 1)),
        "given": _na_if_empty(_col(au, "given")),
        "family": _na_if_empty(_col(au, "family")),
        "email": _na_if_empty(_col(au, "email")),
        "corresponding": [
            is_true(v) if au is not None and au.df is not None else _r_as_logical(v) is True
            for v in corr_vals
        ],
        "orcid": _na_if_empty(_col(au, "orcid")),
        "role": [_cell_strings(v) for v in _col(au, "role")],
        "credit_roles": [[] for _ in range(n_au)],
    }
    affiliation: dict[str, list[Any]] = {
        "affiliation_id": list(range(1, len(aff_text) + 1)),
        "text": aff_text,
        "author_ids": [[i for i, x in enumerate(affs, 1) if t in x] for t in aff_text],
    }

    # the Crossref matches add_bib_match() stored ----
    bm = _view(paper, "bib_match")
    bib_match: dict[str, list[Any]] | None = None
    if bm is not None and bm.nrows:
        bib_match = {c: _col(bm, c) for c in bm.columns if c in BIBR12_COLS["bib_match"]}
        ids = _ints(_col(bm, "bib_id"))
        bib_match["bib_id"] = [None if i is None else i + 1 for i in ids] if zero_based else ids
        bib_match["author"] = _persons(_col(bm, "authors"))
        bib_match["editor"] = _persons(_col(bm, "editors"))

    # metadata, source and producer ----
    def first(col: str) -> Any:
        if not isinstance(info, pd.DataFrame) or col not in info.columns or not len(info):
            return None
        v = info[col].iloc[0]
        return v if isinstance(v, list | dict) or not is_missing(v) else None

    metadata = {
        "title": _na_if_empty([first("title")])[0],
        "keywords": list(_cell_strings(first("keywords"))),
        "doi": _bibr12_doi(_na_if_empty([first("doi")]))[0],
        "paper_type": _na_if_empty([first("paper_type")])[0],
        "oecd_l1": _na_if_empty([first("oecd_l1")])[0],
        "oecd_l2": _na_if_empty([first("oecd_l2")])[0],
    }
    made_by = first("input_format")
    made_by = None if made_by is None else str(as_character(made_by))
    grobid = made_by is not None and grepl("^grobid", made_by, ignore_case=True)
    if grobid:
        version = str(sub(r"^grobid\s*", "", made_by, ignore_case=True))
    else:
        bv = first("bibr_version")
        version = "unknown" if bv is None else str(as_character(bv))
    producer = {"name": "grobid" if grobid else "bibr", "version": version, "build_sha": None}
    src = first("file_name")
    source = {
        "file_name": None if src is None else os.path.basename(str(src)),
        "sha256": None,
        "input_format": "pdf",
    }
    extraction = {
        "producer": producer,
        "converter": _converter(),
        "completed_at": _now_utc(),
        "ocr": None,
        "llm": None,
        "warnings": [{"code": "METACHECK_FROM_OLDER_FORM", "message": _WARNING}],
    }

    url = _view(paper, "url")
    eq = _view(paper, "eq")
    n_url = url.nrows if url is not None else 0
    n_eq = eq.nrows if eq is not None else 0
    columns: dict[str, dict[str, list[Any]] | None] = {
        "author": author,
        "affiliation": affiliation,
        "text": {
            "text": tx_text,
            "text_id": tx_tid,
            "paragraph_id": _col(tx, "paragraph_id"),
            "section_id": text_section,
            "page_number": _col(tx, "page_number"),
            "formatted": _col(tx, "formatted"),
        },
        "section": sections,
        "url": {
            "url_id": list(range(1, n_url + 1)),
            "href": _col(url, "href"),
            "link_text": _col(url, "link_text"),
            "text_id": _col(url, "text_id"),
        },
        "bib": bib_tbl,
        "xref": xref,
        "figure": figure,
        "table": table,
        "footnote": footnote,
        "eq": {
            "eq_id": list(range(1, n_eq + 1)),
            **{c: _col(eq, c) for c in ("text_id", "grp_id", "lhs", "df", "comp", "rhs")},
        },
        "bib_match": bib_match,
    }
    tables = {
        tbl: _records(cols, BIBR12_COLS[tbl]) for tbl, cols in columns.items() if cols is not None
    }
    info12 = _bibr12_info(metadata, source, "12.0", {"producer": producer})
    return _bibr12_paper(paper.paper_id, info12, tables, extraction)


def _key(v: Any) -> Any:
    """An id as a dict key: numbers compare as numbers (``match()``)."""
    try:
        return float(v)
    except (TypeError, ValueError):
        return str(v)


def _records(columns: dict[str, list[Any]], cols: dict[str, str]) -> list[dict[str, Any]]:
    """The rows ``.bibr12_df(columns, cols)`` makes, as records (typed by the 12.x columns)."""
    from metacheck.io.bibr12 import _bibr12_columns

    n = max([0, *(len(v) for v in columns.values())])
    typed = _bibr12_columns(columns, cols, n)
    names = list(cols)
    extra = [c for c in columns if c not in cols]
    out = []
    for i in range(n):
        row = {c: typed[c][i] for c in names}
        for c in extra:
            row[c] = columns[c][i]
        out.append(row)
    return out
