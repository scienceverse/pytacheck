"""bibr export schema 12.x / 13.x: read and write (port of ``R/import-bibr12.R``).

bibr export schemas 12.x and 13.x are read natively here. A JSON file with a
root ``schema_version`` starting with ``12.`` or ``13.`` is read here; any
other version (e.g. bibr 11.x) stops with metacheck's error, and files without
a root ``schema_version`` (bibr v10.x and older, metacheck's demo and fixture
papers) are read by the older reader exactly as before. A later minor version
may add keys and enum values: unknown keys are ignored, and an unknown enum
value is kept and logged once (bibr's forward policy).

A paper read from a 12.x/13.x file keeps metacheck's own names where it has
them -- the ``metadata`` and ``source`` objects make the ``info`` table and
``metadata_match`` is ``info_match`` -- and the 12.x/13.x names and meanings
everywhere else: ``xref_id`` is the row's own key and ``target_id`` the row it
cites, and a caption or footnote is a text row with no section that
``figure``, ``table`` or ``footnote`` points at with ``text_id``. The export's
``extraction`` block is kept as ``paper["extraction"]``. Degrees of freedom are
kept in their parentheses (``"(28)"``), as metacheck's statistics code
expects; 12.x/13.x writes them bare (``"28"``).

:func:`paper_to_bibr12` and :func:`bibr12_json` write a paper back as a 12.0,
12.6, or 13.0 export with the values metacheck's ``paper_write()`` writes,
except that pytacheck names itself as the ``converter``, and writes a double
that 15 significant digits would change in full (U22). When writing strict
13.0 drops populated 12.6 fields, ``METACHECK_V13_DROPPED_FIELDS`` is recorded
in ``extraction.warnings``, a ``UserWarning`` is emitted, and callers may pass
``sidecar=True`` to preserve them losslessly in ``<stem>.v126-extras.json``.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import math
import os
import re
import warnings
from collections.abc import Mapping, Sequence
from os import PathLike
from pathlib import Path, PurePath
from typing import Any, cast

import numpy as np
import orjson
import pandas as pd

from metacheck._r.base import as_character
from metacheck._r.regex import grepl, sub
from metacheck._values import as_str, is_missing
from metacheck.log import logger
from metacheck.papers.io import _field
from metacheck.papers.model import Paper
from metacheck.papers.schema import (
    SCHEMA_DTYPES,
    coerce_column,
    infer_column,
    load_schema_bibr12,
    records_to_frame,
)

__all__ = [
    "BIBR12_COLS",
    "BIBR12_TABLES",
    "BIBR13_COLS",
    "BIBR13_TABLES",
    "bibr12_json",
    "is_bibr12",
    "is_bibr13",
    "paper_to_bibr12",
    "read_bibr12",
    "write_bibr12",
]

# The columns of each 12.0 table, in the order bibr writes them, and their
# types: chr, int, num and lgl are scalars; chr[] and int[] are arrays;
# chr[][] is an array of arrays of strings (table contents); json is kept as
# parsed (the person and funder objects of the match tables).
_MATCH_COLS: dict[str, str] = {
    "service": "chr",
    "service_id": "chr",
    "score": "num",
    "bib_type": "chr",
    "doi": "chr",
    "title": "chr",
    "author": "json",
    "editor": "json",
    "publisher": "chr",
    "year": "int",
    "published_date": "chr",
    "container": "chr",
    "volume": "chr",
    "issue": "chr",
    "first_page": "chr",
    "last_page": "chr",
    "edition": "chr",
    "version": "chr",
    "url": "chr",
    "license_url": "chr",
    "license_spdx": "chr",
    "funder": "json",
}

BIBR12_COLS: dict[str, dict[str, str]] = {
    "metadata": {
        "title": "chr",
        "abstract": "chr",
        "keywords": "chr[]",
        "doi": "chr",
        "title_formatted": "chr",  # 12.6: inline formatting
        "abstract_formatted": "chr",
        "pmid": "chr",
        "pmcid": "chr",
        "arxiv": "chr",
        "language": "chr",
        "paper_type": "chr",
        "oecd_l1": "chr",
        "oecd_l2": "chr",
        "journal": "chr",
        "volume": "chr",
        "issue": "chr",
        "first_page": "chr",
        "last_page": "chr",
        "issn": "chr",
        "publisher": "chr",
        "published": "chr",
        "published_date": "chr",
        "license": "chr",
        "license_url": "chr",
        "license_spdx": "chr",
        "funding_statement": "chr",
        "coi_statement": "chr",
        "ethics_statement": "chr",
        "data_availability": "chr",
        # 12.6: what a publisher's XML declares
        "article_type": "chr",
        "received_date": "chr",
        "revised_date": "chr",
        "accepted_date": "chr",
        "copyright_statement": "chr",
        "copyright_holder": "chr",
        "copyright_year": "int",
        "significance_statement": "chr",
        "ai_statement": "chr",
        "open_practices_statement": "chr",
        "word_count": "int",
        "figure_count": "int",
        "table_count": "int",
        "ref_count": "int",
        "page_count": "int",
    },
    "author": {
        "author_id": "int",
        "given": "chr",
        "family": "chr",
        "suffix": "chr",
        "literal": "chr",
        "email": "chr",
        "corresponding": "lgl",
        "orcid": "chr",
        "role": "chr[]",
        "credit_roles": "chr[]",
    },
    "affiliation": {
        "affiliation_id": "int",
        "text": "chr",
        "institution": "chr",
        "department": "chr",
        "city": "chr",
        "country": "chr",
        "author_ids": "int[]",
        "ror": "chr",  # 12.6
    },
    "funding": {
        "funding_id": "int",
        "funder": "chr",
        "award_ids": "chr[]",
        "funder_doi": "chr",  # 12.6
        "recipients": "chr[]",  # 12.6
    },
    "text": {
        "text": "chr",
        "text_id": "int",
        "paragraph_id": "int",
        "section_id": "int",
        "page_number": "int",
        "formatted": "chr",
        "kind": "chr",  # 13.0: body, abstract, caption, footnote, reference
    },
    "section": {
        "section_id": "int",
        "header": "chr",
        "level": "int",
        "parent_section_id": "int",
        "section_type": "chr",
    },
    "url": {
        "url_id": "int",
        "href": "chr",
        "link_text": "chr",
        "text_id": "int",
        "start": "int",
        "end": "int",
        "table_id": "int",  # 12.5: a link printed in a table cell
        "where": "chr",  # 13.0: body, references, table, furniture
    },
    "bib": {
        "bib_id": "int",
        "text_id": "int",
        "bib_type": "chr",
        "doi": "chr",
        "title": "chr",
        "authors": "chr",
        "editors": "chr",
        "publisher": "chr",
        "year": "int",
        "year_suffix": "chr",
        "date": "chr",
        "published_date": "chr",
        "container": "chr",
        "volume": "chr",
        "issue": "chr",
        "first_page": "chr",
        "last_page": "chr",
        "edition": "chr",
        "version": "chr",
        "url": "chr",
        "is_in_press": "lgl",
        "arxiv": "chr",
        "pmid": "chr",
        "series": "chr",
        "access_date": "chr",
        "note": "chr",
        "relation": "chr",  # 12.6
    },
    "bib_author": {
        "bib_author_id": "int",
        "bib_id": "int",
        "position": "int",
        "given": "chr",
        "family": "chr",
        "suffix": "chr",
        "literal": "chr",
    },
    "xref": {
        "xref_id": "int",
        "target_id": "int",
        "xref_type": "chr",
        "contents": "chr",
        "text_id": "int",
        "start": "int",
        "end": "int",
    },
    "figure": {
        "figure_id": "int",
        "label": "chr",
        "section_id": "int",
        "text_id": "int",
        "image": "chr",
        "caption": "chr",
        "page_number": "int",
        "alt_text": "chr",  # 12.6
        "image_file": "chr",  # 12.6
    },
    "table": {
        "table_id": "int",
        "label": "chr",
        "section_id": "int",
        "text_id": "int",
        "html": "chr",
        "contents": "chr[][]",
        "caption": "chr",
        "page_number": "int",
        "header_rows": "int",  # 12.6
    },
    "footnote": {
        "footnote_id": "int",
        "label": "chr",
        "text_id": "int",
        "type": "chr",  # metacheck only (_OWN_COLS)
    },
    # 12.6: what a publisher's XML declares beyond the text
    "subject": {"subject_id": "int", "scheme": "chr", "term": "chr", "code": "chr"},
    "related": {
        "related_id": "int",
        "relation": "chr",
        "doi": "chr",
        "url": "chr",
        "title": "chr",
    },
    "contributor": {
        "contributor_id": "int",
        "given": "chr",
        "family": "chr",
        "literal": "chr",
        "orcid": "chr",
        "role": "chr[]",
        "affiliation": "chr",
    },
    "supplement": {
        "supplement_id": "int",
        "label": "chr",
        "text_id": "int",
        "caption": "chr",
        "doi": "chr",
        "url": "chr",
        "file_name": "chr",
        "media_type": "chr",
    },
    "review": {
        "review_id": "int",
        "review_type": "chr",
        "title": "chr",
        "round": "int",
        "date": "chr",
        "doi": "chr",
        "url": "chr",
        "contributor_ids": "int[]",
    },
    "review_text": {
        "review_text_id": "int",
        "review_id": "int",
        "paragraph_id": "int",
        "text": "chr",
    },
    "eq": {
        "eq_id": "int",
        "text_id": "int",
        "start": "int",
        "end": "int",
        "grp_id": "int",
        "verbatim": "chr",
        "lhs": "chr",
        "df": "chr",
        "comp": "chr",
        "rhs": "chr",
    },
    "equation": {
        "equation_id": "int",
        "label": "chr",
        "latex": "chr",
        "section_id": "int",
        "paragraph_id": "int",
        "text_id": "int",
        "page_number": "int",
    },
    "stat": {
        "stat_id": "int",
        "text_id": "int",
        "start": "int",
        "end": "int",
        "grp_id": "int",
        "verbatim": "chr",
        "lhs": "chr",
        "df": "chr",
        "comp": "chr",
        "rhs": "chr",
    },
    "metadata_match": _MATCH_COLS,
    "affiliation_match": {
        "affiliation_id": "int",
        "service": "chr",
        "service_id": "chr",
        "score": "num",
        "name": "chr",
        "country_code": "chr",
    },
    "funding_match": {
        "funding_id": "int",
        "service": "chr",
        "service_id": "chr",
        "score": "num",
        "name": "chr",
        "country_code": "chr",
        "funder_doi": "chr",
    },
    "bib_match": {"bib_id": "int", **_MATCH_COLS},
}

# 12.x/13.x record tables (keys) and the paper table that holds each (values),
# in metacheck's canonical order (R/import-bibr12.R::.bibr12_tables).
BIBR12_TABLES: dict[str, str] = {
    "author": "author",
    "affiliation": "affiliation",
    "funding": "funding",
    "text": "text",
    "section": "section",
    "url": "url",
    "bib": "bib",
    "bib_author": "bib_author",
    "xref": "xref",
    "figure": "figure",
    "table": "table",
    "footnote": "footnote",
    "eq": "eq",
    "equation": "equation",
    "stat": "stat",
    "subject": "subject",
    "related": "related",
    "contributor": "contributor",
    "supplement": "supplement",
    "review": "review",
    "review_text": "review_text",
    "metadata_match": "info_match",
    "affiliation_match": "affiliation_match",
    "funding_match": "funding_match",
    "bib_match": "bib_match",
}

# the extraction keys 12.0 defines; other keys are not written
_EXTRACTION_KEYS = (
    "producer",
    "converter",
    "completed_at",
    "ocr",
    "llm",
    "settings",
    "timings",
    "usage",
    "identity",
    "enrichment",
    "fields",
    "diagnostics",
    "validation",
    "qualification",
    "warnings",
    "pages",
    "float_parts",
    "text_regions",
    "regions",
    "trace",
)

# the order 12.0 writes its record tables in
_WRITE_ORDER = (
    "author",
    "affiliation",
    "funding",
    "text",
    "section",
    "url",
    "bib",
    "xref",
    "figure",
    "table",
    "footnote",
    "eq",
    "metadata_match",
    "affiliation_match",
    "funding_match",
    "bib_match",
)

# 12.5 added url.table_id (links printed in table cells).
_V125_COLS: dict[str, tuple[str, ...]] = {
    "url": ("table_id",),
}
# What bibr export schema 12.6 added to 12.0: the columns of existing tables (and of the
# metadata), and the new tables. A 12.0 export leaves all of them out; a 12.6 export writes
# them all, so a paper read from a publisher's XML, written and read back, keeps everything.
_V126_COLS: dict[str, tuple[str, ...]] = {
    "metadata": (
        "title_formatted",
        "abstract_formatted",
        "article_type",
        "received_date",
        "revised_date",
        "accepted_date",
        "copyright_statement",
        "copyright_holder",
        "copyright_year",
        "significance_statement",
        "ai_statement",
        "open_practices_statement",
        "word_count",
        "figure_count",
        "table_count",
        "ref_count",
        "page_count",
    ),
    "affiliation": ("ror",),
    "funding": ("funder_doi", "recipients"),
    "url": ("table_id",),
    "bib": ("relation",),
    "figure": ("alt_text", "image_file"),
    "table": ("header_rows",),
}
# the order 12.6 writes its record tables in (bibr's order)
_WRITE_ORDER_126 = (
    *_WRITE_ORDER[:12],
    "supplement",
    "subject",
    "related",
    "contributor",
    "review",
    "review_text",
    *_WRITE_ORDER[12:],
)

# bibr export schema 13.0 columns/tables are now merged into BIBR12_COLS /
# BIBR12_TABLES (matching upstream R/import-bibr12.R); kept as aliases.
BIBR13_COLS: dict[str, dict[str, str]] = BIBR12_COLS
BIBR13_TABLES: dict[str, str] = BIBR12_TABLES

# Columns added in bibr 13.0 (stripped when writing 12.0 or 12.6).
_V13_ONLY_COLS: dict[str, tuple[str, ...]] = {
    "text": ("kind",),
    "url": ("where",),
}

# Columns only metacheck's paper object has. bibr's schemas allow no column they do not define, so
# every bibr export leaves these out; a paper written as metacheck's own object
# (``paper_write(schema_version=None)``) keeps them.
_OWN_COLS: dict[str, tuple[str, ...]] = {"footnote": ("type",)}

_WRITE_ORDER_13 = (
    "author",
    "affiliation",
    "funding",
    "text",
    "section",
    "url",
    "bib",
    "bib_author",
    "xref",
    "figure",
    "table",
    "footnote",
    "equation",
    "stat",
    "supplement",
    "subject",
    "contributor",
    "review",
    "review_text",
    "metadata_match",
    "affiliation_match",
    "funding_match",
    "bib_match",
)

_V13_DROP_126: dict[str, tuple[str, ...]] = {
    "funding": ("recipients",),
    "bib": ("relation",),
    "figure": ("alt_text", "image_file"),
}

_V13_METADATA_COLS = (
    "title",
    "title_formatted",
    "abstract",
    "abstract_formatted",
    "keywords",
    "doi",
    "pmid",
    "pmcid",
    "arxiv",
    "language",
    "paper_type",
    "article_type",
    "oecd_l1",
    "oecd_l2",
    "journal",
    "volume",
    "issue",
    "first_page",
    "last_page",
    "issn",
    "publisher",
    "published",
    "published_date",
    "license",
    "license_url",
    "license_spdx",
    "funding_statement",
    "coi_statement",
    "ethics_statement",
    "data_availability",
)

_V13_TEXT_ORDER = (
    "text_id",
    "text",
    "kind",
    "paragraph_id",
    "section_id",
    "page_number",
    "formatted",
)

_SCALAR_SCHEMA = {"chr": "string", "int": "integer", "num": "number", "lgl": "boolean"}
_INT_MAX = 2147483647

_BIB_TYPES = (
    "journal_article",
    "book",
    "book_chapter",
    "dataset",
    "software",
    "preprint",
    "conference_paper",
    "report",
    "thesis",
    "other",
)
_BIB_TYPE_SET = frozenset(_BIB_TYPES)
_SERVICES = frozenset(
    ["crossref", "openalex", "datacite", "doi.org", "openlibrary", "ror", "manual", "other"]
)

# The values bibr's 12.x schema lists for its enum columns, by export table
# and column (the info columns oecd_l1 and oecd_l2 are not checked). Any 12.x
# release may add values (bibr's forward policy), so a value not listed is read
# as it is and logged once (:func:`_log_new_values`).
_BIBR12_VOCAB: dict[str, dict[str, frozenset[str]]] = {
    "source": {
        "input_format": frozenset(["pdf", "docx", "jats", "tei", "html", "epub", "unknown"])
    },
    "metadata": {
        "paper_type": frozenset(
            [
                "empirical",
                "review",
                "meta_analysis",
                "case_study",
                "commentary",
                "corrigendum",
                "erratum",
                "retraction",
                "unknown",
            ]
        )
    },
    "section": {
        "section_type": frozenset(
            [
                "title",
                "abstract",
                "intro",
                "method",
                "results",
                "discussion",
                "references",
                "acknowledgment",
                "funding",
                "keywords",
                "endnote",
                "appendix",
                "data_availability",
                "author_contributions",
                "coi",
                "ethics",
                "footnote",
                "table",
                "figure",
                "unknown",
            ]
        )
    },
    "bib": {"bib_type": _BIB_TYPE_SET},
    "xref": {
        "xref_type": frozenset(
            ["bib", "table", "figure", "foot", "supplementary", "equation", "section"]
        )
    },
    "eq": {"comp": frozenset(["=", "<", ">", "≤", "≥", "≈", "≠", "≪", "≫", "~"])},
    "metadata_match": {"bib_type": _BIB_TYPE_SET, "service": _SERVICES},
    "affiliation_match": {"service": _SERVICES},
    "funding_match": {"service": _SERVICES},
    "bib_match": {"bib_type": _BIB_TYPE_SET, "service": _SERVICES},
}

_BIBR13_VOCAB: dict[str, dict[str, frozenset[str]]] = {
    **_BIBR12_VOCAB,
    "text": {"kind": frozenset(["body", "abstract", "caption", "footnote", "reference"])},
    "section": {
        "section_type": _BIBR12_VOCAB["section"]["section_type"]
        - frozenset(["footnote", "table", "figure"])
    },
    "xref": {
        "xref_type": frozenset(
            ["bib", "table", "figure", "footnote", "supplement", "equation", "section"]
        )
    },
    "stat": {"comp": _BIBR12_VOCAB["eq"]["comp"]},
}

# values already logged in this process: (table, column, value). The values come
# from the input (a server reads uploads), so the set and each log entry stay small.
_LOGGED_VALUES: set[tuple[str, str, str]] = set()
_MAX_LOGGED_VALUES = 500
_MAX_VALUES_PER_COLUMN = 10
_MAX_VALUE_CHARS = 64


def _paper_schema_bibr12() -> dict[str, Any]:
    """Port of ``R/import-bibr12.R::.paper_schema_bibr12()`` (see :mod:`metacheck.papers.schema`)."""
    return load_schema_bibr12()


# ---------------------------------------------------------------------------
# which papers are 12.x papers
# ---------------------------------------------------------------------------


def is_bibr13(paper: Any) -> bool:
    """Whether *paper* is in bibr export schema 13.x form."""
    info = paper.get("info") if isinstance(paper, Paper) else None
    if not isinstance(info, pd.DataFrame) or "schema_version" not in info.columns or not len(info):
        return False
    version = as_character(info["schema_version"].iloc[0])
    return version is not None and version.startswith("13.")


def is_bibr12(paper: Any) -> bool:
    """Port of ``R/import-bibr12.R::.is_bibr12()``.

    Whether *paper* is in bibr export schema 12.x or 13.x form: its ``info``
    table's ``schema_version`` starts with ``12.`` or ``13.``.
    """
    info = paper.get("info") if isinstance(paper, Paper) else None
    if not isinstance(info, pd.DataFrame) or "schema_version" not in info.columns or not len(info):
        return False
    version = as_character(info["schema_version"].iloc[0])
    return version is not None and version.startswith(("12.", "13."))


_is_bibr12 = is_bibr12


def _bibr12_paper_ids(paper: Any) -> list[str]:
    """Port of ``R/import-bibr12.R::.bibr12_paper_ids()``: IDs of the 12.x papers."""
    papers: Any = [paper] if isinstance(paper, Paper) else paper
    if isinstance(papers, Mapping):
        papers = list(papers.values())
    ids = [as_character(p.paper_id) if is_bibr12(p) else None for p in papers]
    return [i for i in ids if i is not None]


# ---------------------------------------------------------------------------
# JSON values as R sees them (jsonlite::read_json(simplifyVector = FALSE))
# ---------------------------------------------------------------------------


def _jnum(v: Any) -> Any:
    """jsonlite reads an integer beyond R's integer range as a double."""
    if type(v) is int and not -_INT_MAX <= v <= _INT_MAX:
        return float(v)
    return v


def _first(e: Any) -> Any:
    """``if (length(e) == 0) NA else e[[1]]`` for one parsed JSON value."""
    if isinstance(e, list):
        e = e[0] if e else None
    elif isinstance(e, dict):
        e = next(iter(e.values())) if e else None
    return _jnum(e)


def _flatten(e: Any, out: list[Any]) -> None:
    """``unlist()``: the scalars of a nested value, dropping ``NULL``."""
    if e is None:
        return
    if isinstance(e, list | tuple):
        for v in e:
            _flatten(v, out)
    elif isinstance(e, dict):
        for v in e.values():
            _flatten(v, out)
    elif isinstance(e, np.ndarray):
        for v in e.tolist():
            _flatten(v, out)
    elif isinstance(e, pd.Series):
        for v in e.tolist():
            _flatten(None if is_missing(v) else v, out)
    else:
        out.append(_jnum(e))


def _unlist_as(e: Any, schema_type: str) -> list[Any]:
    """``as.character(unlist(e))`` / ``as.integer(unlist(e))`` as a Python list."""
    vals: list[Any] = []
    _flatten(e, vals)
    if schema_type == "string" and all(type(v) is str for v in vals):
        return vals
    if schema_type == "integer" and all(type(v) is int for v in vals):
        return vals
    series = coerce_column(infer_column(vals), schema_type)
    return [None if is_missing(v) else v for v in series.tolist()]


def _cell(e: Any, typ: str) -> Any:
    """One row's value of a column of type *typ*, normalised as ``.bibr12_df()`` does.

    Scalar columns keep the first value (their type is set per column, as
    ``unlist()`` and ``as.character()`` etc. do); array columns hold Python
    lists; ``json`` values are kept as parsed.
    """
    if typ in _SCALAR_SCHEMA:
        return _first(e)
    if typ == "chr[]":
        return _unlist_as(e, "string")
    if typ == "int[]":
        return _unlist_as(e, "integer")
    if typ == "chr[][]":
        if e is None:
            return []
        if isinstance(e, dict):
            # lapply() over a named list keeps its names: written back as an object
            return {k: _unlist_as(r, "string") for k, r in e.items()}
        rows = e if isinstance(e, list | tuple) else [e]
        return [_unlist_as(r, "string") for r in rows]
    return e  # json


# ---------------------------------------------------------------------------
# building 12.x tables
# ---------------------------------------------------------------------------


def _bibr12_rows(rows: Any, cols: Mapping[str, str]) -> dict[str, list[Any]]:
    """Port of ``R/import-bibr12.R::.bibr12_rows()``.

    The columns of a JSON array of objects: one list per column, ``None`` for
    a missing value.
    """
    records = _as_rows(rows)
    return {col: [_r_index(r, col) for r in records] for col in cols}


def _as_rows(rows: Any) -> list[Any]:
    """The elements ``lapply(rows, ...)`` runs over: an array's, an object's values, a scalar."""
    if rows is None:
        return []
    if isinstance(rows, list):
        return rows
    if isinstance(rows, dict):
        return list(rows.values())
    return [rows]


def _r_index(r: Any, col: str) -> Any:
    """``r[[col]]`` on one parsed JSON row: NULL for null, an array or a missing key.

    A scalar row (a string, number or boolean) stops, as in R.
    """
    if type(r) is dict:
        return r.get(col)
    if isinstance(r, Mapping):
        return r.get(col)
    if r is None or type(r) is list or isinstance(r, list):
        return None
    raise ValueError("subscript out of bounds")


def _flat_first(e: Any) -> list[Any]:
    """What ``unlist(lapply(v, \\(e) if (length(e) == 0) NA else e[[1]]))`` keeps of one value.

    One value for a scalar, ``null``, ``[]`` or ``{}`` (NA), or an array whose
    first element is a scalar; none when that element is null; every scalar
    of it when it is an array or object (``unlist()`` flattens it).
    """
    if isinstance(e, list):
        if not e:
            return [None]
        f = e[0]
    elif isinstance(e, dict):
        if not e:
            return [None]
        f = next(iter(e.values()))
    else:
        return [_jnum(e)]
    if f is None:
        return []
    if isinstance(f, list | dict):
        out: list[Any] = []
        _flatten(f, out)
        return out
    return [_jnum(f)]


def _as_character_list(v: Any) -> list[str | None]:
    """``as.character(v)`` of a parsed JSON value (``character(0)`` for NULL)."""
    if v is None:
        return []
    if isinstance(v, list | dict):
        out: list[str | None] = []
        for e in v.values() if isinstance(v, dict) else v:
            if e is None:
                out.append("NULL")
            elif isinstance(e, list | dict):
                out.append(orjson.dumps(e).decode())  # R deparses it; not a value bibr writes
            else:
                out.append(as_character(_jnum(e)))
        return out
    return [as_character(_jnum(v))]


def _is_list_column(v: Any) -> bool:
    """R ``is.list()`` of a column: a list, or an object Series of list-like cells."""
    if isinstance(v, list):
        return True
    if isinstance(v, pd.Series) and v.dtype == object:
        return any(isinstance(e, list | tuple | dict | np.ndarray | pd.DataFrame) for e in v)
    return False


def _length(v: Any) -> int:
    if v is None:
        return 0
    if isinstance(v, pd.Series | list | tuple | np.ndarray):
        return len(v)
    return 1


def _column_values(v: Any) -> list[Any]:
    """The cells of a column, with missing scalars as ``None``."""
    if isinstance(v, pd.Series | np.ndarray):
        v = v.tolist()
    elif not isinstance(v, list | tuple):
        v = [v]
    return [None if _scalar_na(e) else e for e in v]


_PLAIN = {"string": str, "integer": int, "number": float, "boolean": bool}


def _plain_cells(v: list[Any], schema_type: str) -> bool:
    """Every cell is ``None`` or a Python value of the column's type (an ``int`` in
    R's integer range for an integer column), which the R coercion keeps as it is."""
    t = _PLAIN[schema_type]
    if t is int:
        return all(e is None or (type(e) is int and -_INT_MAX <= e <= _INT_MAX) for e in v)
    return all(e is None or type(e) is t for e in v)


def _bibr12_columns(
    columns: Mapping[str, Any], cols: Mapping[str, str], n: int
) -> dict[str, list[Any]]:
    """The typed columns of ``.bibr12_df()``, as lists (``None`` for NA).

    Scalar columns hold values of the column's type (converted as ``unlist()``
    and ``as.character()`` etc. do); array columns hold lists; ``json``
    columns the values as they are.
    """
    out: dict[str, list[Any]] = {}
    for col, typ in cols.items():
        v = columns.get(col) if col in columns else None
        if typ in _SCALAR_SCHEMA:
            schema_type = _SCALAR_SCHEMA[typ]
            if isinstance(v, pd.Series) and str(v.dtype) == str(SCHEMA_DTYPES[schema_type]):
                vals: list[Any] = v.tolist()  # already the column's type
            elif isinstance(v, list) and _plain_cells(v, schema_type):
                vals = v  # what the converters make: values of the type, or None
            else:
                if v is None:
                    vals = [None] * n
                elif _is_list_column(v):
                    vals = [_first(e) if isinstance(e, list | dict) else _first_any(e) for e in v]
                else:
                    vals = _column_values(v)
                vals = coerce_column(infer_column(vals), schema_type).tolist()
            out[col] = [None if e is None or e is pd.NA or e != e else e for e in vals]
            continue
        if typ in ("chr[]", "int[]", "chr[][]"):
            out[col] = _array_cells(v, n, typ)
            continue
        cells: list[Any] = [None] * n if v is None else _column_values(v)
        out[col] = [None if _scalar_na(e) else e for e in cells]
    return out


def _array_cells(v: Any, n: int, typ: str) -> list[Any]:
    """The cells of an array column, as ``lapply(v, \\(e) as.character(unlist(e)))`` makes them.

    ``unlist()`` drops ``NULL`` but keeps ``NA``. A Series without list cells
    is an atomic vector, so its missing cells are ``[NA]`` (``[[NA]]`` for
    ``chr[][]``); in a list column (a Series with list cells, or a plain
    Python list of cells) ``None`` is ``NULL`` (``[]``) and ``pd.NA`` / NaN
    (what pandas fills in when rows are added) is ``NA``, as in metacheck.
    """
    if v is None:
        return [_cell(None, typ) for _ in range(n)]
    atomic = isinstance(v, pd.Series | np.ndarray) and (
        v.dtype != object or not _is_list_column(pd.Series(v) if isinstance(v, np.ndarray) else v)
    )
    if isinstance(v, pd.Series | np.ndarray):
        values = v.tolist()
    elif isinstance(v, list | tuple):
        values = list(v)
    else:
        values = [v]
    out = []
    for e in values:
        if not isinstance(e, list | tuple | dict | np.ndarray | pd.DataFrame | pd.Series) and (
            (atomic and is_missing(e)) or (e is not None and is_missing(e))
        ):
            out.append([[None]] if typ == "chr[][]" else [None])
        else:
            out.append(_cell_na(_to_json_value(e), typ))
    return out


def _flatten_na(e: Any, out: list[Any]) -> None:
    """``unlist()`` of a paper's array cell: its scalars, missing values kept as NA.

    A cell read from JSON is already normalised (its nulls dropped), so a
    ``None`` left in it is an NA, e.g. ``as.integer("x")``.
    """
    if isinstance(e, list | tuple):
        for v in e:
            _flatten_na(v, out)
    elif isinstance(e, dict):
        for v in e.values():
            _flatten_na(v, out)
    else:
        out.append(None if _scalar_na(e) else _jnum(e))


def _unlist_na(e: Any, schema_type: str) -> list[Any]:
    vals: list[Any] = []
    _flatten_na(e, vals)
    if schema_type == "string" and all(type(v) is str for v in vals):
        return vals
    if schema_type == "integer" and all(type(v) is int for v in vals):
        return vals
    series = coerce_column(infer_column(vals), schema_type)
    return [None if is_missing(v) else v for v in series.tolist()]


def _cell_na(e: Any, typ: str) -> Any:
    """An array cell of a paper's table as ``.bibr12_df()`` makes it (see :func:`_flatten_na`)."""
    if e is None:
        return [] if typ != "json" else None
    if typ == "chr[]":
        return _unlist_na(e, "string")
    if typ == "int[]":
        return _unlist_na(e, "integer")
    if isinstance(e, dict):
        return {k: _unlist_na(r, "string") for k, r in e.items()}
    rows = e if isinstance(e, list | tuple) else [e]
    return [_unlist_na(r, "string") for r in rows]


def _scalar_na(e: Any) -> bool:
    return not isinstance(e, list | tuple | dict | np.ndarray | pd.DataFrame) and is_missing(e)


def _first_any(e: Any) -> Any:
    """``e[[1]]`` for a list-column cell that may be a tuple, array or data frame."""
    if isinstance(e, tuple | np.ndarray):
        return _jnum(e[0]) if len(e) else None
    if isinstance(e, pd.DataFrame):
        return _jnum(e.iloc[0, 0]) if e.shape[1] and len(e) else None
    return None if _scalar_na(e) else _jnum(e)


def _to_json_value(e: Any) -> Any:
    """A cell as parsed JSON (tuples, arrays and data frames as lists)."""
    if isinstance(e, tuple | np.ndarray):
        return [_to_json_value(v) for v in list(e)]
    if isinstance(e, pd.Series):
        return [None if is_missing(v) else v for v in e.tolist()]
    if isinstance(e, pd.DataFrame):
        return [
            {k: (None if _scalar_na(v) else v) for k, v in r.items()} for r in e.to_dict("records")
        ]
    if _scalar_na(e):
        return None
    return e


def _bibr12_df(
    columns: Mapping[str, Any], cols: Mapping[str, str], n: int | None = None
) -> pd.DataFrame:
    """Port of ``R/import-bibr12.R::.bibr12_df()``: a typed data frame for one 12.0 table.

    *columns* holds vectors (Series or lists), or lists with one element per
    row (``None`` for a missing value); a missing column is all NA. The result
    has the columns of *cols*, in order.
    """
    if n is None:
        n = max([0, *(_length(v) for v in columns.values())])
    data = _bibr12_columns(columns, cols, n)
    frame: dict[str, Any] = {}
    for col, typ in cols.items():
        dtype = SCHEMA_DTYPES[_SCALAR_SCHEMA[typ]] if typ in _SCALAR_SCHEMA else object
        frame[col] = pd.Series(data[col], dtype=dtype)
    if not frame:
        return pd.DataFrame(index=range(n))
    return pd.DataFrame(frame)


def _bibr12_records(
    rows: Any, cols: Mapping[str, str], drop: Sequence[str] = (), *, _validated: bool = False
) -> list[dict[str, Any]]:
    """The rows of one 12.0 table as normalised records (for lazy materialisation).

    ``records_to_frame()`` builds from these records the data frame
    ``.bibr12_df(.bibr12_rows(rows, cols), cols)`` makes, coerced by
    ``.paper_coerce()``: every 12.0 column is in the merged paper schema with
    the same type. Columns in *drop* are all NA. A row whose values need no
    normalisation is kept as parsed (keys 12.0 does not define are never read).

    A scalar column holding an array or object (which bibr does not write)
    keeps its first value, NA for ``null``, ``[]`` or ``[null]``, row by row.
    metacheck ``unlist()``s the column, so such a value moves the values of
    the rows after it to the rows before them, is recycled across the table,
    or fails the paper ("replacement has 2 rows, data has 3"; U24).
    """
    records = rows if _validated else _as_rows(rows)
    if not _validated:
        for row in records:
            if type(row) is not dict:
                _r_index(row, "")  # a scalar row stops, as .bibr12_rows() does
    drop_set = set(drop) if drop else None
    scalar = tuple(
        col
        for col, typ in cols.items()
        if typ in _SCALAR_SCHEMA and (drop_set is None or col not in drop_set)
    )
    special = tuple((col, typ) for col, typ in cols.items() if typ in ("chr[]", "int[]", "chr[][]"))
    int_max = _INT_MAX
    int_min = -_INT_MAX
    out: list[dict[str, Any]] = []
    append = out.append
    for row in records:
        r: dict[str, Any] = row if type(row) is dict or isinstance(row, dict) else {}
        rec: dict[str, Any] | None = None
        r_get = r.get
        for col in scalar:
            v: Any = r_get(col)
            if v is None:
                continue
            t = type(v)
            if t is str or t is float or t is bool:
                continue
            if t is int and int_min <= v <= int_max:
                continue
            if rec is None:
                rec = dict(r)
            rec[col] = _first_value(v)
        if special:
            if rec is None:
                rec = dict(r)
            for col, typ in special:
                rec[col] = _cell(r_get(col), typ)
        if drop:
            if rec is None:
                rec = dict(r)
            for col in drop:
                rec[col] = None
        append(r if rec is None else rec)
    return out


def _first_value(e: Any) -> Any:
    """A scalar field's value: the first value of an array or object (``None`` for none).

    What ``unlist(if (length(e) == 0) NA else e[[1]])`` gives when that is one
    value (``[{"given": "A"}]`` is ``"A"``); an array or object as first
    element gives its first value, and ``[null]`` gives ``None`` (see
    :func:`_bibr12_records`).
    """
    flat = _flat_first(e)
    return flat[0] if flat else None


def _chr_first(v: Any) -> str | None:
    """``as.character()`` of a field's value (its first value; ``None`` for none)."""
    e = _first_value(v)
    return None if e is None else as_character(e)


def _bibr12_info(metadata: Any, source: Any, schema_version: str, extraction: Any) -> pd.DataFrame:
    """Port of ``R/import-bibr12.R::.bibr12_info()``: the one-row ``info`` table of a 12.x paper.

    *extraction* is the export's extraction block (R reads ``$producer`` of
    it lazily, after the source). A field holding an array keeps its first
    value (metacheck fails the paper; U24, see :func:`_bibr12_records`).
    """
    meta = metadata if isinstance(metadata, Mapping) else {}
    row: dict[str, Any] = {}
    for col, typ in BIBR12_COLS["metadata"].items():
        if typ in _SCALAR_SCHEMA:
            row[col] = _first_value(meta.get(col))
        else:
            row[col] = _cell(meta.get(col), typ)
    for col in ("file_name", "sha256", "input_format"):
        # info$file_name <- as.character(source$file_name %||% NA)
        row[col] = _chr_first(_field(source, col))
    row["schema_version"] = schema_version
    # the older info columns paper.json requires
    sha = row["sha256"]
    row["file_hash"] = None if sha is None else str(sha)[:16]
    row["bibr_version"] = None
    producer = _field(extraction, "producer")
    if _field(producer, "name") == "bibr":
        row["bibr_version"] = _chr_first(_field(producer, "version"))
    frame = records_to_frame("info", [row], list(row))
    frame["keywords"] = pd.Series([row["keywords"]], dtype=object)
    return frame


def _names_records(persons: Any) -> Any:
    """The given/family names of a list of person objects (``names_df()``).

    A data frame in R: pytacheck holds a non-empty one as a list of records,
    as it does for the data frames jsonlite makes from JSON arrays of objects,
    and an empty one as a zero-row data frame.
    """
    # vapply() runs over the elements of a JSON array or object; a scalar is
    # a length-1 vector
    if persons is None:
        people: list[Any] = []
    elif isinstance(persons, list):
        people = persons
    elif isinstance(persons, Mapping):
        people = list(persons.values())
    else:
        people = [persons]
    if not people:
        return _EMPTY_NAMES.copy(deep=False)  # zero rows: nothing to share
    out = []
    for p in people:
        if p is not None and not isinstance(p, list | Mapping):
            raise ValueError("$ operator is invalid for atomic vectors")
        # NULL$given and an unnamed list's $given are NULL: NA
        person = p if isinstance(p, Mapping) else {}
        out.append(
            {
                "given": _person_name(person.get("given")),
                "family": _person_name(person.get("family")),
            }
        )
    return out


def _person_name(v: Any) -> str | None:
    """``as.character(p$given %||% NA)``: the name, its first value when it is an array.

    (metacheck's ``vapply()`` fails the paper when a name is an array of
    other than one value, and reads ``[null]`` as ``"NULL"``; U24.)
    """
    return _chr_first(v)


_EMPTY_NAMES = pd.DataFrame(
    {"given": pd.Series([], dtype="string"), "family": pd.Series([], dtype="string")}
)


def _repair_ufffe(val: Any) -> Any:
    """Replace legacy PDFium U+FFFE line-end hyphen markers with ASCII '-'."""
    if isinstance(val, str):
        return val.replace("\ufffe", "-") if "\ufffe" in val else val
    if isinstance(val, list):
        return [_repair_ufffe(x) for x in val]
    return val


def _bibr12_paper(
    paper_id: Any,
    info: pd.DataFrame,
    tables: Mapping[str, list[dict[str, Any]]],
    extraction: Any,
    *,
    is_v13: bool = False,
) -> Paper:
    """Port of ``R/import-bibr12.R::.bibr12_paper()``: assemble a paper from 12.x/13.x parts.

    *tables* maps export table names to their normalised records (see
    :func:`_bibr12_records`); they are materialised as data frames on first
    use, like every table read from JSON.
    """
    # paper(id) then as.character(paper_id): an array id [null] is "NULL"
    pid: Any = paper_id
    if isinstance(pid, list | dict):
        ids = _as_character_list(pid)
        pid = ids[0] if ids else None  # R keeps a character(0) or longer vector
    p = Paper(None if pid is None else as_str(_jnum(pid)))
    p.info = info
    table_map = BIBR13_TABLES if is_v13 else BIBR12_TABLES
    col_map = BIBR13_COLS if is_v13 else BIBR12_COLS
    # the older given/family columns metacheck's modules read (ref_accuracy),
    # made in R's order: bib_match, then info_match; authors, then editors
    names: dict[str, dict[str, list[Any]]] = {}
    for tbl in ("bib_match", "metadata_match"):
        records = list(tables.get(tbl) or [])
        names[tbl] = {
            "authors": [_names_records(r.get("author")) for r in records],
            "editors": [_names_records(r.get("editor")) for r in records],
        }
    for tbl, name in table_map.items():
        records = list(tables.get(tbl) or [])
        columns = list(col_map[tbl])
        if tbl == "table" and records:
            records = [
                {
                    **r,
                    **({"html": _repair_ufffe(r["html"])} if "html" in r else {}),
                    **({"contents": _repair_ufffe(r["contents"])} if "contents" in r else {}),
                }
                for r in records
            ]
        if tbl in names:
            records = [
                {**r, "authors": a, "editors": e}
                for r, a, e in zip(
                    records, names[tbl]["authors"], names[tbl]["editors"], strict=True
                )
            ]
            columns += ["authors", "editors"]
        p._set_raw(name, records, columns)
    if extraction is not None:
        p["extraction"] = extraction
    # the elements in R's order: paper_id, info, the 12.x/13.x tables, extraction
    order = ["info", *table_map.values(), "extraction"]
    tables_now = p._tables
    object.__setattr__(
        p,
        "_tables",
        {
            **{k: tables_now[k] for k in order if k in tables_now},
            **{k: v for k, v in tables_now.items() if k not in order},
        },
    )
    # links split by a space when the PDF was read (see metacheck.io.read._repair_links())
    from metacheck.io.read import _paper_repair_text

    return cast(Paper, _paper_repair_text(p))


# ---------------------------------------------------------------------------
# reading
# ---------------------------------------------------------------------------


def _schema_version(x: Mapping[str, Any]) -> str:
    """``as.character(x$schema_version[[1]])``."""
    v = _field(x, "schema_version")
    if isinstance(v, list):
        if not v:
            raise ValueError("subscript out of bounds")
        v = v[0]
    elif isinstance(v, dict):
        if not v:
            raise ValueError("subscript out of bounds")
        v = next(iter(v.values()))
    version = as_character(_jnum(v)) if not isinstance(v, list | dict) else None
    if version is None:
        raise ValueError("argument is of length zero")
    return version


def _other_schema_advice(version: str) -> str:
    """What to do about an export in a schema other than 12.x or 13.x."""
    major = re.match(r"\s*(\d+)", version)
    if major is not None and int(major.group(1)) > 13:
        return "Update pytacheck, or extract the paper again with a bibr version that writes schema 12.x or 13.x."
    return "Extract the paper again with a bibr version that writes schema 12.x or 13.x."


def _log_new_values(
    records: Mapping[str, Sequence[Any]],
    version: str,
    file_name: str,
    vocab: Mapping[str, Mapping[str, frozenset[str]]] = _BIBR12_VOCAB,
) -> None:
    """Log the enum values of *records* that the schema does not list, each once per process.

    The values stay in the paper as they are: bibr's policy for 12.x/13.x is that a
    reader accepts enum values it does not know. Only strings are checked. A
    value is cut to 64 characters, an entry lists at most 10 values per column
    (``left_out`` counts the others), and a process remembers at most 500 values.
    A failing log never fails the read.
    """
    new: dict[str, list[str]] = {}
    left_out = 0
    for table, columns in vocab.items():
        for row in records.get(table, ()):
            if not isinstance(row, Mapping):
                continue
            for column, known in columns.items():
                value = row.get(column)
                if not isinstance(value, str) or value in known:
                    continue
                key = (table, column, value[:_MAX_VALUE_CHARS])
                if key in _LOGGED_VALUES:
                    continue
                if len(_LOGGED_VALUES) >= _MAX_LOGGED_VALUES:
                    left_out += 1
                    continue
                _LOGGED_VALUES.add(key)
                listed = new.setdefault(f"{table}.{column}", [])
                if len(listed) < _MAX_VALUES_PER_COLUMN:
                    listed.append(key[2])
                else:
                    left_out += 1
    if not new:
        return
    entry: dict[str, Any] = {
        "schema_version": version[:_MAX_VALUE_CHARS],
        "file": file_name[:_MAX_VALUE_CHARS],
        "values": new,
    }
    if left_out:
        entry["left_out"] = left_out
    logger("bibr12_new_value", entry)


def _bibr12_from_json(
    x: Mapping[str, Any], include_images: bool = False, file_name: str = "<memory>"
) -> Paper:
    """``.read_bibr12_from_list()`` on already parsed JSON (``file_name`` names it in errors).

    Malformed input stops where and as metacheck stops: a scalar table row
    (``.bibr12_rows()``), a scalar ``source``/``extraction``/``producer``
    (``$``), a scalar person (``names_df()``). A scalar field holding an
    array keeps its first value (see :func:`_bibr12_records`).
    """
    version = _schema_version(x)
    if not grepl(r"^1[23]\.", version):
        raise ValueError(
            f"bibr export schema {version} is not supported: metacheck reads schema 12.x and 13.x "
            f"and the older files without a root schema_version ({file_name}). "
            + _other_schema_advice(version)
        )

    is_v13 = version.startswith("13.")
    table_map = BIBR12_TABLES
    col_map = BIBR12_COLS

    raw = {tbl: _as_rows(x.get(tbl)) for tbl in table_map}
    for rows in raw.values():
        for row in rows:
            if type(row) is not dict:
                _r_index(row, "")  # .bibr12_rows(): a scalar row stops
    _log_new_values(
        {**raw, "source": [_field(x, "source")], "metadata": [_field(x, "metadata")]},
        version,
        file_name,
        _BIBR13_VOCAB if is_v13 else _BIBR12_VOCAB,
    )

    # metacheck keeps degrees of freedom in parentheses, as printed: "(28)"
    raw["eq"] = [
        {**r, "df": _paren_df(r.get("df"))} if type(r) is dict or isinstance(r, dict) else r
        for r in raw["eq"]
    ]
    raw["stat"] = [
        {**r, "df": _paren_df(r.get("df"))} if type(r) is dict or isinstance(r, dict) else r
        for r in raw["stat"]
    ]
    if is_v13 and not raw["eq"] and raw["stat"]:
        # Mirror v13 stat[] into eq[] (stat_id -> eq_id) so existing checks reading paper.eq work
        raw["eq"] = [
            {
                **{k: v for k, v in r.items() if k != "stat_id"},
                "eq_id": r.get("stat_id"),
            }
            for r in raw["stat"]
            if isinstance(r, dict)
        ]

    # exact keys (metacheck's `$` also matches a prefix: metadata_match stands
    # in for a missing metadata object; U25)
    extraction = _field(x, "extraction")
    info = _bibr12_info(_field(x, "metadata"), _field(x, "source"), version, extraction)

    tables: dict[str, list[dict[str, Any]]] = {}
    for tbl in table_map:
        drop = ("image",) if tbl == "figure" and not include_images else ()
        tables[tbl] = _bibr12_records(raw[tbl], col_map[tbl], drop, _validated=True)
    return _bibr12_paper(_field(x, "paper_id"), info, tables, extraction, is_v13=is_v13)


def _read_bibr12_from_list(
    x: Mapping[str, Any], include_images: bool = False, label: str = "<memory>"
) -> Paper:
    """Port of ``R/import-bibr12.R::.read_bibr12_from_list()``."""
    return _bibr12_from_json(x, include_images=include_images, file_name=label)


def _written_paper_version(x: Mapping[str, Any]) -> str | None:
    """The 12.x/13.x schema version of a paper object ``paper_write(schema_version = NULL)`` saved.

    Such a file has no root ``schema_version``; its ``info`` (one row) names the
    form of the paper it holds. ``None`` for any other file (metacheck's older form,
    bibr 10.x and before, whose info has no ``schema_version``).
    """
    info = _field(x, "info")
    row = info[0] if isinstance(info, list) and info else info
    version = _chr_first(_field(row, "schema_version")) if isinstance(row, Mapping) else None
    return version if version is not None and version.startswith(("12.", "13.")) else None


def _bibr12_from_paper_object(x: Mapping[str, Any], include_images: bool) -> Paper:
    """A 12.x/13.x paper saved as a paper object (``paper_write(schema_version = NULL)``), as it was.

    metacheck reads such a file as its older form and converts it again
    (``.bibr10_to_bibr12()``), which loses what the 12.x paper had: cross-references
    point at their own row, footnotes and the abstract are dropped and every figure and
    table without a section gets all caption rows as its caption (U259). The paper's
    tables are kept as they were written instead.
    """
    info_rows = _field(x, "info")
    row = info_rows[0] if isinstance(info_rows, list) and info_rows else info_rows
    row = row if isinstance(row, Mapping) else {}
    extraction = _field(x, "extraction")
    version = _written_paper_version(x) or "12.0"
    is_v13 = version.startswith("13.")
    table_map = BIBR13_TABLES if is_v13 else BIBR12_TABLES
    col_map = BIBR13_COLS if is_v13 else BIBR12_COLS
    info = _bibr12_info(row, row, version, extraction)
    for col in ("file_hash", "bibr_version"):
        if col in row:
            info[col] = pd.Series([_chr_first(row[col])], dtype=info[col].dtype)
    tables: dict[str, list[dict[str, Any]]] = {}
    for tbl, name in table_map.items():
        drop = ("image",) if tbl == "figure" and not include_images else ()
        tables[tbl] = _bibr12_records(_as_rows(x.get(name)), col_map[tbl], drop)
    return _bibr12_paper(_field(x, "paper_id"), info, tables, extraction, is_v13=is_v13)


def _paren_df(df: Any) -> str | None:
    """Degrees of freedom in parentheses: ``"28"`` is ``"(28)"``, ``"(28)"`` stays.

    An empty ``df`` is no df (``None``; metacheck makes it ``"()"``), and an
    array holds the degrees of freedom (``[1, 27]`` is ``"(1, 27)"``; metacheck
    fails the paper for an empty or longer one; U24).
    """
    if isinstance(df, list | dict):
        values: list[Any] = []
        _flatten(df, values)
        parts = [str(sub(r"^\((.*)\)$", r"\1", as_character(_jnum(v)))) for v in values]
        # (blank values are no degrees of freedom: ["", ""] is no df, not "(, )")
        parts = [p for p in parts if p.strip()]
        s = ", ".join(parts) if parts else None
    else:
        s = _chr_first(df)
    if s is None or s.strip() == "":
        return None
    if grepl(r"^\(.*\)$", s):
        return s
    return f"({s})"


def _bibr13_sidecar_path(file_path: str | PathLike[str]) -> Path:
    """Companion sidecar path for lossless preservation of 12.6 fields dropped on strict 13.0 write."""
    p = Path(file_path)
    stem = p.name[:-5] if p.name.lower().endswith(".json") else p.name
    return p.with_name(f"{stem}.v126-extras.json")


def _merge_v13_sidecar(x: Mapping[str, Any], sidecar_path: Path) -> dict[str, Any]:
    """Merge a companion ``.v126-extras.json`` sidecar back into a parsed v13 JSON dict."""
    try:
        sc = orjson.loads(sidecar_path.read_bytes())
    except Exception:
        return dict(x)
    if not isinstance(sc, Mapping):
        return dict(x)
    if (
        sc.get("paper_id") is not None
        and x.get("paper_id") is not None
        and str(sc["paper_id"]) != str(x["paper_id"])
    ):
        return dict(x)
    merged = dict(x)
    sc_meta = sc.get("metadata")
    if isinstance(sc_meta, Mapping) and isinstance(merged.get("metadata"), Mapping):
        meta = dict(merged["metadata"])
        for k, v in sc_meta.items():
            if meta.get(k) is None:
                meta[k] = v
        merged["metadata"] = meta
    sc_rel = sc.get("related")
    if isinstance(sc_rel, list) and not merged.get("related"):
        merged["related"] = sc_rel
    id_cols = {"funding": "funding_id", "bib": "bib_id", "figure": "figure_id"}
    sc_tables = sc.get("tables")
    if isinstance(sc_tables, Mapping):
        for tbl, entries in sc_tables.items():
            rows = merged.get(tbl)
            if not isinstance(rows, list) or not isinstance(entries, list):
                continue
            id_col = id_cols.get(tbl)
            if id_col is None:
                continue
            new_rows = [dict(r) if isinstance(r, Mapping) else r for r in rows]
            by_id = {
                str(r.get(id_col)): idx
                for idx, r in enumerate(new_rows)
                if isinstance(r, dict) and r.get(id_col) is not None
            }
            for entry in entries:
                if not isinstance(entry, Mapping):
                    continue
                eid = entry.get(id_col)
                idx = by_id.get(str(eid)) if eid is not None else None
                if idx is None:
                    continue
                for col, val in entry.items():
                    if col != id_col:
                        new_rows[idx][col] = val
            merged[tbl] = new_rows
    return merged


def collect_v13_dropped_126(
    paper: Paper, meta_cols: Mapping[str, list[Any]] | None = None
) -> tuple[list[str], dict[str, Any] | None]:
    """Collect populated 12.6 fields omitted by strict bibr 13.0 export.

    Returns ``(dropped_field_names, extras_payload_or_None)``.
    """
    pid = as_str(paper.paper_id)
    if meta_cols is None:
        info = paper.info
        meta_cols = _bibr12_columns(
            {c: info[c] for c in BIBR12_COLS["metadata"] if c in info.columns},
            BIBR12_COLS["metadata"],
            1,
        )
    dropped: list[str] = []
    extras: dict[str, Any] = {"paper_id": pid, "schema_version": "13.0-extras"}

    # 1. Dropped 12.6 metadata fields (14 fields not in _V13_METADATA_COLS)
    v13_meta_set = set(_V13_METADATA_COLS)
    meta_extras: dict[str, Any] = {}
    for col, typ in BIBR12_COLS["metadata"].items():
        if col in v13_meta_set:
            continue
        vals = meta_cols.get(col)
        if not vals:
            continue
        v0 = vals[0]
        if typ in _SCALAR_SCHEMA:
            sv = _json_scalar(v0)
            if sv is None or (isinstance(sv, str) and not sv.strip()):
                continue
            dropped.append(f"metadata.{col}")
            meta_extras[col] = sv
        else:
            if not v0:
                continue
            dropped.append(f"metadata.{col}")
            meta_extras[col] = list(v0)
    if meta_extras:
        extras["metadata"] = meta_extras

    # 2. Dropped 12.6 table columns (funding.recipients, bib.relation, figure.alt_text/image_file)
    id_cols = {"funding": "funding_id", "bib": "bib_id", "figure": "figure_id"}
    tbl_extras: dict[str, list[dict[str, Any]]] = {}
    for tbl, drop_cols in _V13_DROP_126.items():
        df = paper.get(BIBR12_TABLES[tbl])
        if not isinstance(df, pd.DataFrame) or not len(df):
            continue
        id_col = id_cols[tbl]
        for col in drop_cols:
            if col not in df.columns:
                continue
            typ = BIBR12_COLS[tbl][col]
            entries: list[dict[str, Any]] = []
            for row_idx in range(len(df)):
                raw_v = df[col].iloc[row_idx]
                if typ in ("chr[]", "int[]"):
                    if isinstance(raw_v, np.ndarray):
                        raw_v = raw_v.tolist()
                    items = (
                        [x for x in raw_v if not is_missing(x) and str(x).strip()]
                        if isinstance(raw_v, list | tuple)
                        else []
                    )
                    if not items:
                        continue
                    out_val: Any = items
                else:
                    sv = _json_scalar(raw_v)
                    if sv is None or (isinstance(sv, str) and not sv.strip()):
                        continue
                    out_val = sv
                rid = (
                    _json_scalar(df[id_col].iloc[row_idx]) if id_col in df.columns else row_idx + 1
                )
                entries.append({id_col: rid, col: out_val})
            if entries:
                dropped.append(f"{tbl}.{col}")
                tbl_extras.setdefault(tbl, []).extend(entries)
    if tbl_extras:
        extras["tables"] = tbl_extras

    # 3. Dropped 12.6 `related` table
    rel = paper.get("related")
    if isinstance(rel, pd.DataFrame) and len(rel):
        dropped.append("related")
        rel_cols = _bibr12_columns(
            {c: rel[c] for c in BIBR12_COLS["related"] if c in rel.columns},
            BIBR12_COLS["related"],
            len(rel),
        )
        extras["related"] = _rows_out(rel_cols, BIBR12_COLS["related"])

    return dropped, (extras if dropped else None)


def read_bibr12(
    file_path: str | PathLike[str],
    include_images: bool = False,
    *,
    read_sidecar: bool = True,
) -> Paper:
    """Port of ``R/import-bibr12.R::.read_bibr12()``: read a bibr export schema 12.x/13.x file.

    Called by :func:`metacheck.papers.read_bibr` for a file with a root
    ``schema_version``; any version other than 12.x or 13.x raises metacheck's
    error. Figure images are dropped unless *include_images* is true. When
    *read_sidecar* is true and a companion ``<stem>.v126-extras.json`` exists,
    its preserved 12.6 fields are restored automatically.
    """
    x = orjson.loads(Path(file_path).read_bytes())
    if not isinstance(x, Mapping):
        raise ValueError(f"{os.path.basename(file_path)} is not a bibr export (a JSON object)")
    if read_sidecar:
        sc_path = _bibr13_sidecar_path(file_path)
        if sc_path.is_file():
            x = _merge_v13_sidecar(x, sc_path)
    return _bibr12_from_json(x, include_images, os.path.basename(file_path))


_read_bibr12 = read_bibr12


# ---------------------------------------------------------------------------
# writing
# ---------------------------------------------------------------------------


def _bibr12_doi(x: Sequence[Any]) -> list[str | None]:
    """Port of ``R/import-bibr12.R::.bibr12_doi()``: bare lowercase DOIs, NA when not a DOI."""
    from metacheck.db.doi import doi_clean, doi_valid_format

    vals = [as_character(v) for v in x]
    if not vals:
        return []
    cleaned = [None if v is None else str(v).lower() for v in doi_clean(vals)]
    valid = doi_valid_format(cleaned)
    return [c if ok else None for c, ok in zip(cleaned, valid, strict=True)]


_BIB_TYPE_MAP = {
    "article": "journal_article",
    "journal-article": "journal_article",
    "incollection": "book_chapter",
    "inbook": "book_chapter",
    "book-chapter": "book_chapter",
    "inproceedings": "conference_paper",
    "conference": "conference_paper",
    "proceedings-article": "conference_paper",
    "techreport": "report",
    "phdthesis": "thesis",
    "mastersthesis": "thesis",
    "dissertation": "thesis",
    "posted-content": "preprint",
}


def _bibr12_bib_type(x: Sequence[Any]) -> list[str | None]:
    """Port of ``R/import-bibr12.R::.bibr12_bib_type()``: reference types in the 12.x vocabulary."""
    out: list[str | None] = []
    for v in x:
        s = as_character(v)
        if s is None:
            out.append(None)
            continue
        s = _BIB_TYPE_MAP.get(s, s)
        out.append(s if s in _BIB_TYPES else "other")
    return out


def _bibr12_sha256(path: str | PathLike[str]) -> str | None:
    """Port of ``R/import-bibr12.R::.bibr12_sha256()``: the SHA-256 digest of a file (NA if unreadable)."""
    try:
        with open(path, "rb") as fh:
            return hashlib.file_digest(fh, "sha256").hexdigest()
    except OSError:
        return None


class _Array(tuple):  # type: ignore[type-arg]
    """An R atomic vector wrapped in ``I()``: an array of scalars in the file."""

    __slots__ = ()


def _persons_from_names(p: Any) -> list[dict[str, Any]] | None:
    """The 12.0 person objects of an older given/family name table (``add_bib_match()``)."""
    if isinstance(p, pd.DataFrame):
        if not len(p):
            return None
        cols = set(p.columns)
        records = p.to_dict("records")
    elif isinstance(p, list) and p and all(isinstance(r, Mapping) for r in p):
        cols = {k for r in p for k in r}
        records = p
    else:
        return None
    out = []
    for r in records:
        person: dict[str, Any] = {}
        for key in ("given", "family"):
            value = r.get(key) if key in cols else None
            if key in cols and _scalar_na(value):
                continue  # person[!is.na(person)]
            person[key] = value
        out.append(person)
    return out


def _now_utc() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _converter() -> dict[str, Any]:
    """The ``extraction.converter`` pytacheck writes (metacheck names itself)."""
    from metacheck._version import __version__

    return {"name": "pytacheck", "version": __version__, "build_sha": None}


def _fill_v13_text_kind(tables: Mapping[str, dict[str, Any]]) -> list[str]:
    """Derive missing ``text.kind`` values when upgrading a 12.x paper to 13.0."""
    text_tbl = tables["text"]
    tids = text_tbl["text_id"]
    kinds = list(text_tbl["kind"])
    sec_tbl = tables["section"]
    sec_type_by_id = dict(zip(sec_tbl["section_id"], sec_tbl["section_type"], strict=True))
    ref_ids = {t for t in tables["bib"]["text_id"] if t is not None}
    cap_ids = {t for t in tables["figure"]["text_id"] if t is not None} | {
        t for t in tables["table"]["text_id"] if t is not None
    }
    fn_ids = {t for t in tables["footnote"]["text_id"] if t is not None}
    out: list[str] = []
    for tid, sid, existing in zip(tids, text_tbl["section_id"], kinds, strict=True):
        if existing is not None:
            out.append(existing)
            continue
        stype = sec_type_by_id.get(sid)
        if tid in fn_ids:
            out.append("footnote")
        elif tid in cap_ids:
            out.append("caption")
        elif tid in ref_ids or stype == "references":
            out.append("reference")
        elif stype == "abstract":
            out.append("abstract")
        else:
            out.append("body")
    return out


def _version_tuple(version: Any) -> tuple[int, int]:
    """Parse ``"12.6"`` -> ``(12, 6)``; falls back to ``(12, 0)``."""
    m = re.match(r"^\s*(\d+)\.(\d+)", str(version)) if version is not None else None
    return (int(m.group(1)), int(m.group(2))) if m else (12, 0)


def paper_to_bibr12(
    paper: Paper,
    target_version: str | None = None,
    *,
    allow_downgrade: bool = False,
    allow_minor: bool = False,
) -> dict[str, Any]:
    """Port of ``R/import-bibr12.R::.paper_to_bibr12()``: a paper as a bibr 12.0/12.6/13.0 export.

    Called by ``paper_write(schema_version="12.0" | "13.0")``. Keeps the extraction
    block of the paper (a bibr export keeps bibr as its producer and the time
    bibr extracted it) and names the converter. A paper read from a later minor
    file (e.g. 12.1 when writing 12.0, or 13.1 when writing 13.0) is not
    rewritten, since the rewrite would have to keep keys it does not know.
    Match rows made by ``add_bib_match()`` are converted to the export columns;
    a score off the 0-1 scale is written as null with a
    ``METACHECK_MATCH_SCORE_NOT_0_1`` warning.

    Deliberate difference: ``extraction.converter`` names pytacheck and its
    version (metacheck writes ``metacheck`` and its own version).

    Returns the JSON structure :func:`bibr12_json` writes (arrays of scalars are
    ``_Array`` tuples).
    """
    pid = as_str(paper.paper_id)
    req_ver = target_version or "12.0"
    if not is_bibr12(paper):
        raise ValueError(
            f'paper_write(schema_version = "{req_ver}") writes papers read from a bibr 12.x '
            'or 13.x export, or converted from Grobid TEI with grobid_to_bibr(schema_version = "12.0"); '
            f"'{'NA' if pid is None else pid}' is in metacheck's older format"
        )
    source_version = paper.info["schema_version"].iloc[0]
    ext_in = paper.get("extraction")
    ext_in = ext_in if isinstance(ext_in, Mapping) else {}
    converted = _field(_field(ext_in, "producer"), "name") != "bibr"
    write_v13 = target_version == "13.0"
    if write_v13:
        allow_v13_minor = (
            allow_minor and isinstance(source_version, str) and source_version.startswith("13.")
        )
        if (
            source_version not in ("13.0", "12.0")
            and not (source_version == "12.6" and converted)
            and not allow_v13_minor
        ):
            raise ValueError(
                f"paper_write(schema_version = \"13.0\") cannot rewrite '{pid}': it was read from "
                f"bibr export schema {source_version}, and a rewrite keeps every key, including those "
                "metacheck does not know"
            )
        version = source_version if allow_v13_minor else "13.0"
    else:
        can_downgrade = (
            allow_downgrade and isinstance(source_version, str) and source_version.startswith("13.")
        )
        allow_v12_minor = (
            allow_minor and isinstance(source_version, str) and source_version.startswith("12.")
        )
        if (
            source_version != "12.0"
            and not (source_version == "12.6" and converted)
            and not can_downgrade
            and not allow_v12_minor
        ):
            raise ValueError(
                f"paper_write(schema_version = \"12.0\") cannot rewrite '{pid}': it was read from "
                f"bibr export schema {source_version}, and a rewrite keeps every key, including those "
                "metacheck does not know"
            )
        version = "12.0" if can_downgrade else source_version

    warns = ext_in.get("warnings")
    warnings_out: list[Any] = (
        list(warns) if isinstance(warns, list) else [] if warns is None else [warns]
    )

    table_map = BIBR13_TABLES if write_v13 else BIBR12_TABLES
    col_map = BIBR13_COLS if write_v13 else BIBR12_COLS

    tables: dict[str, dict[str, Any]] = {}
    for tbl, name in table_map.items():
        df = paper.get(name)
        columns: dict[str, Any] = {}
        n = 0
        if isinstance(df, pd.DataFrame):
            columns = {c: df[c] for c in col_map[tbl] if c in df.columns}
            n = len(df)
        tables[tbl] = _bibr12_columns(columns, col_map[tbl], n)

    # 12.x/13.x write degrees of freedom bare: "28"
    tables["eq"]["df"] = list(sub(r"^\((.*)\)$", r"\1", tables["eq"]["df"]))
    tables["stat"]["df"] = list(sub(r"^\((.*)\)$", r"\1", tables["stat"]["df"]))
    if not write_v13 and allow_downgrade and tables["xref"]["xref_type"]:
        tables["xref"]["xref_type"] = [
            "foot" if t == "footnote" else "supplementary" if t == "supplement" else t
            for t in tables["xref"]["xref_type"]
        ]
    if write_v13:
        if not tables["stat"]["stat_id"] and tables["eq"]["eq_id"]:
            tables["stat"] = {
                ("stat_id" if k == "eq_id" else k): v for k, v in tables["eq"].items()
            }
        if any(k is None for k in tables["text"]["kind"]):
            tables["text"]["kind"] = _fill_v13_text_kind(tables)
        if tables["xref"]["xref_type"]:
            tables["xref"]["xref_type"] = [
                "footnote" if t == "foot" else "supplement" if t == "supplementary" else t
                for t in tables["xref"]["xref_type"]
            ]
        if tables["section"]["section_type"]:
            tables["section"]["section_type"] = [
                "unknown" if t in ("footnote", "figure", "table") else t
                for t in tables["section"]["section_type"]
            ]
        # Strict bibr v13 schema requires non-null booleans for author.corresponding and bib.is_in_press
        if tables["author"]["corresponding"]:
            tables["author"]["corresponding"] = [
                bool(v) if v is not None else False for v in tables["author"]["corresponding"]
            ]
        if tables["bib"]["is_in_press"]:
            tables["bib"]["is_in_press"] = [
                bool(v) if v is not None else False for v in tables["bib"]["is_in_press"]
            ]

    # match rows made by metacheck's add_bib_match() have the older columns
    for tbl in ("bib_match", "metadata_match"):
        df = paper.get(table_map[tbl])
        rows = tables[tbl]
        if not isinstance(df, pd.DataFrame) or not len(df):
            continue
        for who in ("author", "editor"):
            older = df[f"{who}s"] if f"{who}s" in df.columns else None
            if who not in df.columns and older is not None and _is_list_column(older):
                rows[who] = [_persons_from_names(p) for p in older.tolist()]

        if "published_date" not in df.columns and "date" in df.columns:
            dates = [as_character(v) for v in df["date"].tolist()]
            iso = grepl(r"^[0-9]{4}(-[0-9]{2}(-[0-9]{2})?)?$", dates)
            rows["published_date"] = [d if ok else None for d, ok in zip(dates, iso, strict=True)]

        scores = rows["score"]
        off = [s is not None and (s < 0 or s > 1) for s in scores]
        if any(off):
            rows["score"] = [None if o else s for s, o in zip(scores, off, strict=True)]
            warnings_out.append(
                {
                    "code": "METACHECK_MATCH_SCORE_NOT_0_1",
                    "message": (
                        f"{sum(off):d} {tbl} score(s) were not on the 0-1 scale (e.g. CrossRef "
                        "relevance scores) and were written as null"
                    ),
                }
            )

        rows["service"] = [s if s in _SERVICES else "other" for s in rows["service"]]
        rows["bib_type"] = _bibr12_bib_type(rows["bib_type"])
        rows["doi"] = _bibr12_doi(rows["doi"])

    ver = _version_tuple(version)
    v125 = ver >= (12, 5)
    v126 = ver >= (12, 6)
    write_order = _WRITE_ORDER_13 if write_v13 else (_WRITE_ORDER_126 if v126 else _WRITE_ORDER)
    out_tables: dict[str, list[dict[str, Any]]] = {}
    for tbl in write_order:
        cols = {c: t for c, t in col_map[tbl].items() if c not in _OWN_COLS.get(tbl, ())}
        if write_v13:
            drop = _V13_DROP_126.get(tbl, ())
            cols = {c: t for c, t in cols.items() if c not in drop}
            if tbl == "text":
                cols = {c: cols[c] for c in _V13_TEXT_ORDER if c in cols}
        elif not v126:
            drop_12 = set(_V126_COLS.get(tbl, ())) | set(_V13_ONLY_COLS.get(tbl, ()))
            if v125:
                drop_12.difference_update(_V125_COLS.get(tbl, ()))
            if drop_12:
                cols = {c: t for c, t in cols.items() if c not in drop_12}
        else:
            drop_13 = _V13_ONLY_COLS.get(tbl, ())
            if drop_13:
                cols = {c: t for c, t in cols.items() if c not in drop_13}
        out_tables[tbl] = _rows_out(tables[tbl], cols)

    info = paper.info
    meta_cols = _bibr12_columns(
        {c: info[c] for c in BIBR12_COLS["metadata"] if c in info.columns},
        BIBR12_COLS["metadata"],
        1,
    )
    if write_v13:
        dropped_fields, _ = collect_v13_dropped_126(paper, meta_cols)
        if dropped_fields:
            msg = "Strict bibr 13.0 export omitted populated 12.6 field(s): " + ", ".join(
                dropped_fields
            )
            warnings_out.append({"code": "METACHECK_V13_DROPPED_FIELDS", "message": msg})
            warnings.warn(
                f"{msg} (paper '{pid}'). Pass sidecar=True to paper_write(), write_bibr12(), "
                "or write_jsonl_corpus() to preserve them losslessly.",
                UserWarning,
                stacklevel=2,
            )
    metadata: dict[str, Any] = {}
    meta_iter = (
        [(c, BIBR12_COLS["metadata"][c]) for c in _V13_METADATA_COLS]
        if write_v13
        else list(BIBR12_COLS["metadata"].items())
    )
    for col, typ in meta_iter:
        if not write_v13 and not v126 and col in _V126_COLS["metadata"]:
            continue
        v = meta_cols[col]
        if typ in _SCALAR_SCHEMA:
            metadata[col] = _json_scalar(v[0]) if v else None
        else:
            metadata[col] = _Array(v[0]) if v else _Array()

    # bibr's input formats; another (a publisher's own XML, "xml") is written as "unknown"
    input_format = _info_first(info, "input_format")
    if input_format not in _BIBR12_VOCAB["source"]["input_format"]:
        input_format = "unknown"
    source = {
        "file_name": _info_first(info, "file_name"),
        "sha256": _info_first(info, "sha256", na_if_missing=True),
        "input_format": input_format,
    }

    extraction = {k: v for k, v in ext_in.items() if k in _EXTRACTION_KEYS}
    extraction["converter"] = _converter()
    # when the producer extracted the content, which a converter keeps
    completed = extraction.get("completed_at")
    extraction["completed_at"] = completed if completed is not None else _now_utc()
    for key in ("ocr", "llm"):
        if key not in extraction:
            extraction[key] = None
    extraction["warnings"] = warnings_out
    first = [k for k in ("producer", "converter", "completed_at", "ocr", "llm") if k in extraction]
    extraction = {
        **{k: extraction[k] for k in first},
        **{k: v for k, v in extraction.items() if k not in first},
    }

    return {
        "paper_id": pid,
        "schema_version": version,
        "source": source,
        "metadata": metadata,
        **out_tables,
        "extraction": extraction,
    }


_paper_to_bibr12 = paper_to_bibr12


def _info_first(info: pd.DataFrame, col: str, na_if_missing: bool = False) -> Any:
    """``as.character(info$col[[1]])`` (``character(0)`` for a missing column)."""
    if col not in info.columns or not len(info):
        return None if na_if_missing else _Array()
    return as_str(_json_scalar(info[col].iloc[0]))


def _json_scalar(v: Any) -> Any:
    if isinstance(v, np.generic):
        v = v.item()
    if v is pd.NA or v is None:
        return None
    if isinstance(v, float) and math.isnan(v):
        return None
    return v


def _rows_out(columns: Mapping[str, list[Any]], cols: Mapping[str, str]) -> list[dict[str, Any]]:
    """A table's typed columns as the row objects jsonlite writes (arrays wrapped in ``I()``)."""
    lists: list[list[Any]] = []
    for col, typ in cols.items():
        v = columns[col]
        if typ in _SCALAR_SCHEMA:
            lists.append([_json_scalar(e) for e in v])
        elif typ in ("chr[]", "int[]"):
            lists.append([_Array(e) for e in v])
        elif typ == "chr[][]":
            lists.append(
                [
                    {k: _Array(r) for k, r in e.items()}
                    if isinstance(e, dict)
                    else [_Array(r) for r in e]
                    for e in v
                ]
            )
        else:
            lists.append(list(v))
    names = list(cols)
    return [dict(zip(names, row, strict=True)) for row in zip(*lists, strict=True)]


def _json_default(x: Any) -> Any:
    """What orjson does not write itself: the ``_Array`` tuples, ``pd.NA``, tables, other types."""
    if isinstance(x, tuple):
        return list(x)
    if x is pd.NA:
        return None
    if isinstance(x, pd.DataFrame):
        return [{k: _json_scalar(v) for k, v in r.items()} for r in x.to_dict("records")]
    if isinstance(x, Mapping):
        return dict(x)
    if isinstance(x, PurePath):  # the same file on every system: "/" between parts
        return x.as_posix()
    return str(x)


def bibr12_json(x: Any) -> str:
    """JSON text of *x*, indented by two spaces (``orjson``; the bibr 12.0 file is plain JSON).

    Doubles are written with as many digits as they need to read back equal;
    NaN and infinities are ``null``, as are ``None`` and ``pd.NA``. ``_Array``
    tuples are lists. An integer wider than 64 bits is an error.
    """
    option = orjson.OPT_INDENT_2 | orjson.OPT_SERIALIZE_NUMPY | orjson.OPT_NON_STR_KEYS
    return orjson.dumps(x, default=_json_default, option=option).decode()


_bibr12_json = bibr12_json


def write_bibr12(
    paper: Paper,
    json_path: str | PathLike[str],
    target_version: str | None = None,
    *,
    allow_downgrade: bool = False,
    allow_minor: bool = False,
    sidecar: bool = False,
) -> Path:
    """Write *paper* as a bibr 12.x/13.x file (``write_json()`` of ``.paper_to_bibr12()``).

    When ``target_version == "13.0"`` and ``sidecar=True``, any populated 12.6
    fields omitted by strict 13.0 are written losslessly to a companion
    ``<stem>.v126-extras.json`` file.
    """
    path = Path(json_path)
    payload = paper_to_bibr12(
        paper,
        target_version=target_version,
        allow_downgrade=allow_downgrade,
        allow_minor=allow_minor,
    )
    path.write_bytes((bibr12_json(payload) + "\n").encode("utf-8"))
    if sidecar and target_version == "13.0":
        _, extras = collect_v13_dropped_126(paper)
        if extras is not None:
            _bibr13_sidecar_path(path).write_bytes((bibr12_json(extras) + "\n").encode("utf-8"))
    return path
