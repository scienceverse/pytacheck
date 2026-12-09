"""Complement a paper with another XML version of the same article.

Port of ``R/import-add-xml.R`` (metacheck 0.5.2, #746). Many articles are available as
XML from more than one source: PubMed Central, the publisher's own XML, Europe PMC.
The versions are not copies of each other: the text is usually the same, but what is
tagged around it differs, and each has things the others lack. :func:`add_xml` takes a
paper that was already read and fills its empty values from another version: the
paper's own text, sections, figures and tables are never touched, and a value the
paper already has is never changed.
"""

from __future__ import annotations

import os
import unicodedata
import warnings
from collections.abc import Callable, Sequence
from typing import Any, cast

import pandas as pd

from metacheck._r import sub
from metacheck.io.bibr12 import BIBR12_COLS, _bibr12_doi
from metacheck.papers.model import Paper, PaperList, is_paper, is_paper_list
from metacheck.utils import is_missing

__all__ = ["add_xml"]

Keys = list[list[str | None]]


def _complement_log() -> pd.DataFrame:
    """Port of ``.complement_log()``: an empty ``complement`` table."""
    return pd.DataFrame(
        {
            "table": pd.Series([], dtype="string"),
            "id": pd.Series([], dtype="Int64"),
            "column": pd.Series([], dtype="string"),
            "file": pd.Series([], dtype="string"),
        }
    )


def _complement_table(paper: Paper) -> Paper:
    """Port of ``.complement_table()``: the paper with a ``complement`` table."""
    if not isinstance(paper.get("complement"), pd.DataFrame):
        paper["complement"] = _complement_log()
    return paper


def _is_list(v: Any) -> bool:
    return isinstance(v, list | tuple | set)


def _empty(v: Any) -> bool:
    """Port of ``.complement_empty()`` for one value: NA, "" or (a list) nothing or only NA."""
    if _is_list(v):
        vals = list(v)
        return not vals or all(is_missing(x) for x in vals) or all(not str(x) for x in vals)
    if v is None or is_missing(v):
        return True
    return isinstance(v, str) and not v.strip()


def _key1(x: Any) -> str | None:
    if x is None or is_missing(x):
        return None
    s = unicodedata.normalize("NFKD", str(x)).encode("ascii", "ignore").decode("ascii")
    s = "".join(c for c in s.lower() if "a" <= c <= "z" or "0" <= c <= "9")
    return s or None


def _complement_key(xs: Sequence[Any]) -> list[str | None]:
    """Port of ``.complement_key()``: lower case, accents removed, letters and digits only."""
    return [_key1(x) for x in xs]


def _unique_keys(keys: list[str | None], used: set[int]) -> list[str | None]:
    """The keys of rows not matched yet that are unique in their table, else None."""
    seen: dict[str, int] = {}
    for k in keys:
        if k is not None:
            seen[k] = seen.get(k, 0) + 1
    return [None if i in used or k is None or seen[k] > 1 else k for i, k in enumerate(keys)]


def _complement_match(keys_to: Keys, keys_from: Keys) -> list[tuple[int, int]]:
    """Port of ``.complement_match()``: matched row numbers ``(to, from)``, 0-based.

    A row is matched on the first key it shares with exactly one row of the other
    table and that is unique in its own table.
    """
    pairs: list[tuple[int, int]] = []
    for a0, b0 in zip(keys_to, keys_from, strict=True):
        a = _unique_keys(a0, {t for t, _ in pairs})
        b = _unique_keys(b0, {f for _, f in pairs})
        where = {k: j for j, k in enumerate(b) if k is not None}
        pairs.extend((i, where[k]) for i, k in enumerate(a) if k is not None and k in where)
    return pairs


def _kind(s: pd.Series) -> str:
    if s.dtype == object:
        return "list"
    if isinstance(s.dtype, pd.StringDtype):
        return "chr"
    return "other"


def _complement_fill(
    to: pd.DataFrame, frm: pd.DataFrame, pairs: list[tuple[int, int]], cols: Sequence[str]
) -> tuple[pd.DataFrame, list[tuple[int, str]]]:
    """Port of ``.complement_fill()``: the paper's table with the empty values of matched rows
    filled, and the ``(row, column)`` filled."""
    filled: list[tuple[int, str]] = []
    if not pairs:
        return to, filled
    to = to.copy()
    for col in [c for c in cols if c in to.columns and c in frm.columns]:
        ka, kb = _kind(to[col]), _kind(frm[col])
        if (ka == "list") != (kb == "list") or (ka != "list" and (ka == "chr") != (kb == "chr")):
            continue
        a = to[col].tolist()
        b = frm[col].tolist()
        take = [(t, f) for t, f in pairs if _empty(a[t]) and not _empty(b[f])]
        if not take:
            continue
        for t, f in take:
            a[t] = list(b[f]) if _is_list(b[f]) else b[f]
        to[col] = pd.Series(a, index=to.index, dtype=to[col].dtype)
        filled.extend((t, col) for t, _ in take)
    return to, filled


def _has_rows(x: Any) -> bool:
    return isinstance(x, pd.DataFrame) and len(x) > 0


def _col(df: pd.DataFrame, name: str) -> list[Any]:
    return df[name].tolist() if name in df.columns else [None] * len(df)


def _first_value(df: Any, name: str) -> Any:
    if not isinstance(df, pd.DataFrame) or name not in df.columns or not len(df):
        return None
    v = df[name].iloc[0]
    return None if is_missing(v) else v


def _same_article(paper: Paper, extra: Paper) -> tuple[bool, str]:
    doi_a = _bibr12_doi([_first_value(paper.info, "doi")])[0]
    doi_b = _bibr12_doi([_first_value(extra.info, "doi")])[0]
    title_a = _key1(_first_value(paper.info, "title"))
    title_b = _key1(_first_value(extra.info, "title"))
    if doi_a is not None and doi_b is not None:
        return doi_a == doi_b, f"DOI {doi_b} against {doi_a}"
    if title_a is not None and title_b is not None:
        # a version may add a subtitle: the shorter title opens the longer
        n = min(len(title_a), len(title_b))
        return title_a[:n] == title_b[:n], "another title"
    return True, ""


def _complement_paper(paper: Paper, extra: Paper, file: str | None = None) -> Paper:
    """Port of ``.complement_paper()``: *paper* filled from *extra*, with rows added to its
    ``complement`` table."""
    # the path, not the name alone: versions of one article in a folder per source
    # have the same file name
    if file is None:
        file = _first_value(extra.info, "file_name")
    if file is None:
        file = str(extra.paper_id)
    file = str(file).replace("\\", "/")
    log: list[dict[str, Any]] = []

    def note(table: str, ids: Sequence[Any], columns: Sequence[str | None]) -> None:
        for i, c in zip(ids, columns, strict=True):
            log.append(
                {"table": table, "id": None if is_missing(i) else int(i), "column": c, "file": file}
            )

    same, why = _same_article(paper, extra)
    if not same:
        warnings.warn(
            f"add_xml: '{file}' is not the article of paper '{paper.paper_id}' ({why}); nothing was filled.",
            stacklevel=3,
        )
        return paper

    # the article's information
    info, xinfo = paper.info, extra.info
    if _has_rows(info) and _has_rows(xinfo):
        cols = [c for c in BIBR12_COLS["metadata"] if c in xinfo.columns]
        info = info.copy()
        # a column a paper read from a PDF does not have yet
        for c in cols:
            if c not in info.columns:
                info[c] = pd.Series([None] * len(info), index=info.index, dtype=xinfo[c].dtype)
        info, filled = _complement_fill(info, xinfo, [(0, 0)], cols)
        paper["info"] = info
        note("info", [None] * len(filled), [c for _, c in filled])

    # references
    bib, xbib = paper.bib, extra.bib
    if _has_rows(bib) and _has_rows(xbib):

        def bib_keys(b: pd.DataFrame) -> Keys:
            titles = _complement_key(_col(b, "title"))
            years = _col(b, "year")
            return [
                _bibr12_doi(_col(b, "doi")),
                [
                    None if t is None or is_missing(y) else f"{t} {int(y)}"
                    for t, y in zip(titles, years, strict=True)
                ],
            ]

        pairs = _complement_match(bib_keys(bib), bib_keys(xbib))
        skip = {"bib_id", "text_id", "bib_type", "is_in_press", "year_suffix", "relation"}
        bib, filled = _complement_fill(bib, xbib, pairs, [c for c in bib.columns if c not in skip])
        paper["bib"] = bib
        ids = bib["bib_id"].tolist()
        note("bib", [ids[r] for r, _ in filled], [c for _, c in filled])

    # authors
    author_pairs: list[tuple[int, int]] = []
    au, xau = paper.author, extra.author
    if _has_rows(au) and _has_rows(xau):

        def author_keys(a: pd.DataFrame) -> Keys:
            fam = _complement_key(_col(a, "family"))
            giv = _complement_key(_col(a, "given"))
            return [
                [
                    None if f is None else f"{f} {'NA' if g is None else g[0]}"
                    for f, g in zip(fam, giv, strict=True)
                ]
            ]

        author_pairs = _complement_match(author_keys(au), author_keys(xau))
        au, filled = _complement_fill(
            au, xau, author_pairs, ["orcid", "email", "suffix", "credit_roles", "affiliation"]
        )
        ids = au["author_id"].tolist()
        note("author", [ids[r] for r, _ in filled], [c for _, c in filled])
        # no corresponding author known: the one the other version names
        if "corresponding" in au.columns and "corresponding" in xau.columns:
            cor_a = au["corresponding"].tolist()
            cor_b = xau["corresponding"].tolist()
            if not any(x is True for x in cor_a):
                take = [t for t, f in author_pairs if cor_b[f] is True]
                if take:
                    au = au.copy()
                    cor = au["corresponding"].tolist()
                    for t in take:
                        cor[t] = True
                    au["corresponding"] = pd.Series(
                        cor, index=au.index, dtype=au["corresponding"].dtype
                    )
                    note("author", [ids[t] for t in take], ["corresponding"] * len(take))
        paper["author"] = au

    # affiliations: a table of their own in a paper read from XML
    aff, xaff = paper.affiliation, extra.affiliation
    if isinstance(aff, pd.DataFrame) and _has_rows(xaff):
        if not len(aff) and author_pairs:
            # the paper has none: the other version's, for the authors matched
            id_to = paper.author["author_id"].tolist()
            id_from = extra.author["author_id"].tolist()
            mapping: dict[Any, int] = {}
            for t, f in author_pairs:
                mapping.setdefault(id_from[f], int(id_to[t]))
            new = xaff.copy()
            new["author_ids"] = [
                [mapping[i] for i in ids if i in mapping] for ids in new["author_ids"]
            ]
            new = new[[bool(x) for x in new["author_ids"]]].reset_index(drop=True)
            if len(new):
                new["affiliation_id"] = pd.Series(range(1, len(new) + 1), dtype="Int64")
                paper["affiliation"] = new
                note("affiliation", new["affiliation_id"].tolist(), [None] * len(new))
        elif len(aff):
            pairs = _complement_match(
                [_complement_key(_col(aff, "text"))], [_complement_key(_col(xaff, "text"))]
            )
            aff, filled = _complement_fill(
                aff, xaff, pairs, ["ror", "institution", "department", "city", "country"]
            )
            paper["affiliation"] = aff
            ids = aff["affiliation_id"].tolist()
            note("affiliation", [ids[r] for r, _ in filled], [c for _, c in filled])

    # funders and supplementary files: filled, and those lacking added. A row is
    # lacking when none of its keys is a key of a row the paper has. Supplementary
    # files are added only to a paper that lists none: two versions name the same
    # file differently, so adding to a list the paper has would list files twice.
    def add_rows(
        table: str,
        id_col: str,
        keys: Callable[[pd.DataFrame], Keys],
        cols: Sequence[str],
        only_if_none: bool = False,
    ) -> None:
        frm = extra.get(table)
        if not _has_rows(frm):
            return
        to = paper.get(table)
        if not isinstance(to, pd.DataFrame):
            to = frm.iloc[0:0].copy()
        pairs = _complement_match(keys(to), keys(frm))
        to, filled = _complement_fill(to, frm, pairs, cols)
        ids = to[id_col].tolist()
        note(table, [ids[r] for r, _ in filled], [c for _, c in filled])
        k_to, k_from = keys(to), keys(frm)
        n = len(frm)
        present = [
            any(b[i] is not None and b[i] in a for a, b in zip(k_to, k_from, strict=True))
            for i in range(n)
        ]
        twice = [any(b[i] is not None and b[i] in b[:i] for b in k_from) for i in range(n)]
        matched = {f for _, f in pairs}
        lacking = [not present[i] and not twice[i] and i not in matched for i in range(n)]
        if only_if_none and len(to):
            lacking = [False] * n
        new = frm[lacking].copy()
        if len(new):
            start = max([0] + [int(i) for i in ids if not is_missing(i)])
            new[id_col] = pd.Series(
                range(start + 1, start + 1 + len(new)), index=new.index, dtype="Int64"
            )
            # the row of the other version's text is not a row of this paper's
            if "text_id" in new.columns:
                new["text_id"] = pd.Series([pd.NA] * len(new), index=new.index, dtype="Int64")
            to = (
                new.reset_index(drop=True)
                if not len(to)
                else pd.concat([to, new], ignore_index=True)
            )
            note(table, new[id_col].tolist(), [None] * len(new))
        paper[table] = to

    add_rows(
        "funding",
        "funding_id",
        lambda f: [_bibr12_doi(_col(f, "funder_doi")), _complement_key(_col(f, "funder"))],
        ["funder_doi", "award_ids", "recipients"],
    )
    add_rows(
        "supplement",
        "supplement_id",
        lambda s: [
            _bibr12_doi(_col(s, "doi")),
            _complement_key(_col(s, "file_name")),
            _complement_key(_col(s, "url")),
            _complement_key(_col(s, "label")),
        ],
        ["doi", "url", "file_name", "media_type", "caption", "label"],
        only_if_none=True,
    )

    new_log = _complement_log()
    if log:
        new_log = pd.DataFrame(log).astype(new_log.dtypes.to_dict())
    old = paper.get("complement")
    if isinstance(old, pd.DataFrame) and len(old):
        new_log = pd.concat([old, new_log], ignore_index=True)
    paper["complement"] = new_log
    return paper


def _read_one(path: str) -> Paper | None:
    from metacheck.io.read import read

    try:
        p = read(path)
    except Exception as exc:  # metacheck's read() warns and gives no paper; pytacheck's raises
        warnings.warn(f"Could not read {os.path.basename(path)}: {exc}", stacklevel=3)
        return None
    return cast(Paper, p) if is_paper(p) else None


def add_xml(paper: Paper | PaperList, xml: Any) -> Paper | PaperList:
    """Complement a paper with another XML version of the same article.

    Port of ``metacheck::add_xml()``. Fill the empty values of a paper from another
    XML file of the same article, for example the publisher's own XML next to PubMed
    Central's. The paper that was read first keeps its text, sections, figures,
    tables and every value it has; only what it lacks is filled:

    * the article's information (``info``): licence, statements, dates, identifiers,
      abstract and keywords
    * references (``bib``): matched on DOI, else on title and year; a reference's
      missing DOI, PMID and other fields are filled; no reference is added or removed
    * authors: matched on family name and first initial; a missing ORCID, email and
      affiliation are filled
    * funders (``funding``): matched on funder DOI, else on name; a missing funder DOI
      and award numbers are filled, and funders the paper lacks are added
    * supplementary files (``supplement``): a file's missing DOI, address and caption
      are filled; the other version's files are added only when the paper lists none

    Every filled value is listed in the paper's ``complement`` table (``table``, ``id``,
    ``column``, ``file``); an added row has NA as its column. When the other file is
    another article (a different DOI, or a different title when one of the two has no
    DOI), nothing is filled and a warning is given.

    Parameters
    ----------
    paper:
        A paper or a paper list.
    xml:
        The other version: the path of an XML file, several paths, a folder of XML
        files, or a paper or paper list already read. For a single paper every file
        is used, in the order given; for a paper list, each file is used for the
        paper with the same ``paper_id`` (the file's name without its extension).

    Returns
    -------
    The paper or paper list (a copy), with its empty values filled and a
    ``complement`` table.
    """
    from metacheck.utils import message

    single = is_paper(paper)
    if not single and not is_paper_list(paper):
        raise ValueError("paper must be a paper or paperlist object.")
    files: list[str] | None = None
    extra: list[Paper]
    if is_paper(xml):
        extra = [xml]
    elif not isinstance(xml, str | os.PathLike) and is_paper_list(xml) and len(xml):
        extra = list(xml.values()) if isinstance(xml, dict) else list(xml)
    else:
        if isinstance(xml, str | os.PathLike):
            paths = [os.fspath(xml)]
        elif isinstance(xml, Sequence) and all(isinstance(x, str | os.PathLike) for x in xml):
            paths = [os.fspath(x) for x in xml]
        else:
            raise ValueError("xml must be file paths, a folder, or papers already read.")
        if len(paths) == 1 and os.path.isdir(paths[0]):
            d = paths[0]
            paths = sorted(
                os.path.join(d, f)
                for f in os.listdir(d)
                if f.lower().endswith(".xml") and not f.startswith(".")
            )
        # each file on its own: versions of one article have the same file name,
        # so the same paper_id, which a paper list would rename ("id~2")
        read_ = [(f, _read_one(f)) for f in paths]
        files = [f for f, p in read_ if p is not None]
        extra = [p for _, p in read_ if p is not None]
    extra_ids = [str(sub("~[0-9]+$", "", str(e.paper_id))) for e in extra]

    if single:
        out = cast(Paper, paper).copy()
        for j, e in enumerate(extra):
            out = _complement_paper(out, e, None if files is None else files[j])
        return _complement_table(out)

    papers = [_complement_table(p.copy()) for p in cast(PaperList, paper)]
    ids = [str(p.paper_id) for p in papers]
    used = [i in ids for i in extra_ids]
    if not all(used):
        message(
            f"{sum(not u for u in used)} of {len(extra)} XML files match no paper_id and were not used."
        )
    for j, e in enumerate(extra):
        if used[j]:
            i = ids.index(extra_ids[j])
            papers[i] = _complement_paper(papers[i], e, None if files is None else files[j])
    return PaperList(papers)
