"""Figure and Table References: every figure and table is referred to in the text.

A pytacheck module (metacheck has no counterpart). It reads bibr's cross-reference
table first and falls back to searching the text for the float's label.
"""

from __future__ import annotations

import re
from typing import Any

import pandas as pd

from metacheck.module import module
from metacheck.papers.model import Paper

_KINDS = (("figure", "figure_id", "Figure"), ("table", "table_id", "Table"))
# how the text names a figure or table: "Figure 2", "Fig. 2a", "Figs. 1 and 2", "Table S1"
_WORDS = {"figure": r"fig(?:ure)?s?\.?", "table": r"tables?"}


def _floats(paper: Paper) -> pd.DataFrame:
    """One row per figure and table: ``kind``, ``float_id``, ``label``, its caption's
    ``caption_text_id``, ``caption``, ``page_number``, and ``has_alt_text``."""
    from metacheck.papers.locations import float_page_map

    pages = float_page_map(paper)
    pid = str(paper.paper_id)
    rows: list[dict[str, Any]] = []
    for kind, id_col, _ in _KINDS:
        t = paper.get(kind)
        if not isinstance(t, pd.DataFrame) or not len(t) or id_col not in t.columns:
            continue
        has_alt_col = kind == "figure" and "alt_text" in t.columns
        for r in t.to_dict("records"):
            fid = r[id_col]
            label = r.get("label")
            pn = r.get("page_number")
            if pn is None or pd.isna(pn):
                try:
                    pn = (
                        pages.get((pid, kind, int(fid)))
                        if fid is not None and not pd.isna(fid)
                        else None
                    )
                except (TypeError, ValueError):
                    pn = None
            alt_val = r.get("alt_text") if has_alt_col else None
            has_alt: bool | None = (
                (isinstance(alt_val, str) and bool(alt_val.strip())) if has_alt_col else None
            )
            rows.append(
                {
                    "kind": kind,
                    "float_id": None if fid is None or pd.isna(fid) else str(fid),
                    "label": None if label is None or pd.isna(label) else str(label),
                    "caption_text_id": r.get("text_id"),
                    "caption": r.get("caption"),
                    "page_number": pn,
                    "has_alt_text": has_alt,
                }
            )
    return pd.DataFrame(
        rows,
        columns=[
            "kind",
            "float_id",
            "label",
            "caption_text_id",
            "caption",
            "page_number",
            "has_alt_text",
        ],
    )


def _xref_counts(paper: Paper) -> dict[tuple[str, Any], list[Any]]:
    """The sentences (``text_id``) that refer to each float, from the ``xref`` table."""
    xref = paper.get("xref")
    out: dict[tuple[str, Any], list[Any]] = {}
    if not isinstance(xref, pd.DataFrame) or not len(xref):
        return out
    target_col = (
        "target_id"
        if "target_id" in xref.columns
        else "xref_id"
        if "xref_id" in xref.columns
        else None
    )
    if target_col is None:
        return out
    type_aliases = {
        "figure": "figure",
        "fig": "figure",
        "table": "table",
        "supplement": "supplement",
        "supplementary": "supplement",
        "footnote": "footnote",
        "foot": "footnote",
        "equation": "equation",
    }
    for r in xref.to_dict("records"):
        raw_kind, target = r.get("xref_type"), r.get(target_col)
        kind = type_aliases.get(str(raw_kind).lower()) if isinstance(raw_kind, str) else None
        if kind is not None and target is not None and not pd.isna(target):
            out.setdefault((kind, str(target)), []).append(r.get("text_id"))
    return out


def _extra_elements_and_completeness(
    papers: list[Paper], table: pd.DataFrame
) -> tuple[pd.DataFrame, dict[str, Any], list[str]]:
    """Check figure alt-text accessibility, declared float count completeness, and
    cross-references for supplements, footnotes, and labeled display equations."""
    extra_rows: list[dict[str, Any]] = []
    notes: list[str] = []
    alt_present = 0
    alt_missing = 0
    count_mismatches: list[dict[str, Any]] = []

    for p in papers:
        pid = str(p.paper_id)
        xrefs = _xref_counts(p)

        # 1. Figure alt-text accessibility coverage (bibr 12.6+ / JATS)
        fig = p.get("figure")
        if isinstance(fig, pd.DataFrame) and len(fig) and "alt_text" in fig.columns:
            p_pres = sum(isinstance(v, str) and bool(v.strip()) for v in fig["alt_text"].tolist())
            p_miss = len(fig) - p_pres
            alt_present += p_pres
            alt_missing += p_miss
            if p_pres > 0 and p_miss > 0:
                notes.append(f"**Accessibility:** {p_miss} of {len(fig)} figure(s) lack alt text.")

        # 2. Declared info.figure_count / info.table_count vs extracted counts
        info = p.get("info")
        if isinstance(info, pd.DataFrame) and len(info):
            sub = table.loc[table["paper_id"] == pid]
            for kind, col in (("figure", "figure_count"), ("table", "table_count")):
                if col not in info.columns:
                    continue
                decl = info[col].iloc[0]
                if decl is None or pd.isna(decl):
                    continue
                expected = int(decl)
                actual = int((sub["kind"] == kind).sum())
                if expected > 0 and actual != expected:
                    count_mismatches.append(
                        {"paper_id": pid, "kind": kind, "declared": expected, "extracted": actual}
                    )
                    notes.append(
                        f"**Completeness:** Metadata declares {expected} {kind}(s), "
                        f"but {actual} were extracted."
                    )

        # 3. Supplement, footnote, and labeled equation cross-reference checks
        for kind, tbl_name, id_col in (
            ("supplement", "supplement", "supplement_id"),
            ("footnote", "footnote", "footnote_id"),
            ("equation", "equation", "equation_id"),
        ):
            df = p.get(tbl_name)
            if not isinstance(df, pd.DataFrame) or not len(df) or id_col not in df.columns:
                continue
            for r in df.to_dict("records"):
                eid = r.get(id_col)
                label = r.get("label")
                # Only check equations that carry a printed label (unlabeled display formulas
                # are not expected to be cross-referenced by number).
                if kind == "equation" and (
                    label is None or pd.isna(label) or not str(label).strip()
                ):
                    continue
                hits = (
                    xrefs.get((kind, str(eid)), []) if eid is not None and not pd.isna(eid) else []
                )
                extra_rows.append(
                    {
                        "paper_id": pid,
                        "kind": kind,
                        "element_id": eid,
                        "label": None if label is None or pd.isna(label) else str(label),
                        "references": len(hits),
                    }
                )

    extra_df = pd.DataFrame(
        extra_rows, columns=["paper_id", "kind", "element_id", "label", "references"]
    )
    if len(extra_df):
        extra_df = extra_df.astype(
            {
                "paper_id": "string",
                "kind": "string",
                "element_id": "Int64",
                "label": "string",
                "references": "Int64",
            }
        )
        unref_extra = extra_df.loc[extra_df["references"] == 0]
        if len(unref_extra):
            by_kind = unref_extra.groupby("kind").size().to_dict()
            parts = [f"{n} {k}(s)" for k, n in sorted(by_kind.items())]
            notes.append(
                f"**Other unreferenced elements:** {', '.join(parts)} not cross-referenced in the text."
            )

    completeness: dict[str, Any] = {
        "alt_text_present": alt_present,
        "alt_text_missing": alt_missing,
        "count_mismatches": count_mismatches,
        "extra_unreferenced": int((extra_df["references"] == 0).sum()) if len(extra_df) else 0,
    }
    return extra_df, completeness, notes


def _mention(kind: str, label: str) -> re.Pattern[str]:
    """A mention of the float in running text: its word, then its label as a whole token,
    alone or in a list or range ("Figures 1 and 2", "Tables 2-4" mention 2)."""
    lab = re.escape(label)
    return re.compile(
        # Each step of the list is read in one way: "standard," is a word, not "st" and "ard".
        rf"\b{_WORDS[kind]}\s*(?>[\w.]+\s*(?:,|and|&|-|–|to)\s*)*{lab}(?!\d)(?![.,]\d)",
        re.IGNORECASE,
    )


def _text_mentions(sentences: pd.DataFrame, kind: str, label: str, skip: set[Any]) -> list[Any]:
    """The sentences outside the captions (*skip*) that mention the float by its label."""
    pattern = _mention(kind, label)
    return [
        tid
        for tid, text in zip(sentences["text_id"], sentences["text"], strict=True)
        if tid not in skip and isinstance(text, str) and pattern.search(text)
    ]


def _paper_rows(paper: Paper) -> pd.DataFrame:
    from metacheck.text.search import text_search

    floats = _floats(paper)
    if not len(floats):
        return floats.assign(
            references=pd.Series([], dtype="Int64"),
            first_text_id=pd.Series([], dtype="Int64"),
            found_by=pd.Series([], dtype="string"),
        )
    xrefs = _xref_counts(paper)
    sentences = text_search(paper)
    captions = {c for c in floats["caption_text_id"] if c is not None and not pd.isna(c)}
    first: list[Any] = []
    found_by: list[str | None] = []
    refs: list[int | None] = []
    for kind, float_id, label in zip(
        floats["kind"], floats["float_id"], floats["label"], strict=True
    ):
        hits = xrefs.get((str(kind), float_id), [])
        how: str | None = "xref" if hits else None
        if not hits and isinstance(label, str):
            # cascade: the reference was not linked to its target, so look for the label
            hits = _text_mentions(sentences, str(kind), label, captions)
            how = "text" if hits else None
        known = [h for h in hits if h is not None and not pd.isna(h)]
        # without a reference or a label (an older export), it cannot be decided
        refs.append(len(hits) if hits or isinstance(label, str) else None)
        first.append(min(known) if known else None)
        found_by.append(how)
    out = floats.assign(
        references=pd.Series(refs, dtype="Int64"),
        first_text_id=pd.Series(first, dtype="Int64"),
        found_by=pd.Series(found_by, dtype="string"),
    )
    # a converter may list a figure twice (the TEI of a PDF): one row per kind and label
    labelled = out["label"].notna()
    dup = labelled & out.duplicated(["kind", "label"], keep=False)
    if dup.any():
        keep = ~(labelled & out.duplicated(["kind", "label"], keep="first"))
        for _, group in out.loc[dup].groupby(["kind", "label"], sort=False):
            i = group.index[0]
            out.loc[i, "references"] = int(group["references"].max())
            out.loc[i, "first_text_id"] = group["first_text_id"].min()
            out.loc[i, "found_by"] = (
                "xref"
                if (group["found_by"] == "xref").any()
                else (
                    group["found_by"].dropna().iloc[0] if group["found_by"].notna().any() else pd.NA
                )
            )
        out = out.loc[keep].reset_index(drop=True)
    return out


def _name(kind: str, label: str) -> str:
    word = {k: w for k, _, w in _KINDS}[kind]
    return label if label.lower().startswith(word.lower()[:3]) else f"{word} {label}"


@module(
    title="Figure and Table References",
    description="Check that every figure and table is referred to in the text.",
    details="""
        Lists the figures and tables of the paper and the sentences that refer to
        them. References are read from the cross-references bibr links to each
        figure and table; when a figure or table has none, the text is searched for
        its label ("Figure 2", "Fig. 2a", "Tables 1 and 2"), outside the captions.
        A figure or table that is never referred to is flagged.
    """,
    keywords=["general"],
    author=["Jakub Werner <jakub@jakubwerner.com>"],
    params={
        "paper": "a paper object or paperlist object",
        "llm": "whether this check may use the language model (TRUE or FALSE); the default copies the global setting `llm_use()`. This check calls no model itself, so the value has no effect yet",
    },
)
def figure_table_refs(paper: Any, llm: bool | None = None) -> dict[str, Any]:  # noqa: ARG001
    """Check that each figure and table of *paper* (a paper or paper list) is referred to.

    ``table`` has one row per figure and table: ``kind``, ``float_id``,
    ``label``, ``caption``, ``references`` (the number of references),
    ``first_text_id`` (the first sentence that refers to it) and ``found_by``
    (``"xref"``: bibr's cross-references; ``"text"``: the label found in the
    text; missing: not referred to). The summary table counts the figures and
    tables and the unreferenced ones per paper. The traffic light is ``"na"``
    without figures or tables, ``"green"`` when all are referred to,
    ``"yellow"`` otherwise, and ``"info"`` for several papers.
    """
    from metacheck.papers.model import PaperList

    papers = list(paper) if isinstance(paper, PaperList) else [paper]
    tables = []
    for p in papers:
        rows = _paper_rows(p)
        tables.append(rows.assign(paper_id=pd.Series([p.paper_id] * len(rows), dtype="string")))
    table = pd.concat(tables, ignore_index=True).drop(columns=["caption_text_id"])
    table = table.assign(
        float_id=table["float_id"].astype("string"),
        label=table["label"].astype("string"),
        caption=table["caption"].astype("string"),
        page_number=table["page_number"].astype("Int64"),
        has_alt_text=table["has_alt_text"].astype("boolean"),
    )

    ids = [p.paper_id for p in papers]
    by_paper = {pid: table.loc[table["paper_id"] == pid] for pid in ids}
    summary_table = pd.DataFrame(
        {
            "paper_id": pd.Series(ids, dtype="string"),
            "floats": pd.Series([len(by_paper[i]) for i in ids], dtype="Int64"),
            "unreferenced": pd.Series(
                [int((by_paper[i]["references"] == 0).fillna(False).sum()) for i in ids],
                dtype="Int64",
            ),
        }
    )

    missing = table.loc[(table["references"] == 0).fillna(False).to_numpy(dtype=bool)]
    checked = int(table["references"].notna().sum())
    names = [_name(k, str(lab)) for k, lab in zip(missing["kind"], missing["label"], strict=True)]
    report: Any = ""
    if len(papers) > 1:
        tl = "info" if len(table) else "na"
        summary_text = (
            f"{int((summary_table['unreferenced'] > 0).sum())} of {len(ids)} papers have a "
            "figure or table that is not referred to in the text."
        )
    elif not len(table):
        tl, summary_text = "na", "No figures or tables were found."
    elif not checked:
        tl = "na"
        summary_text = (
            "The figures and tables have no labels and no linked references, so they "
            "could not be checked."
        )
    elif not names:
        tl = "green"
        summary_text = f"All {checked} figures and tables are referred to in the text."
        report = summary_text
    else:
        tl = "yellow"
        summary_text = (
            f"{len(names)} of {checked} figures and tables "
            f"{'is' if len(names) == 1 else 'are'} not referred to in the text: "
            f"{', '.join(names)}."
        )
        report = (
            summary_text + " Refer to every figure and table in the text, so readers know "
            "what it shows and when to look at it; if it is not needed, consider removing it."
        )

    extra_elements, completeness, extra_notes = _extra_elements_and_completeness(papers, table)
    if extra_notes:
        base_rep = (
            [report]
            if isinstance(report, str) and report
            else (list(report) if isinstance(report, list) else [])
        )
        report = "\n\n".join([*base_rep, *extra_notes])

    return {
        "table": table,
        "summary_table": summary_table,
        "extra_elements": extra_elements,
        "completeness": completeness,
        "na_replace": {"floats": 0, "unreferenced": 0},
        "traffic_light": tl,
        "summary_text": summary_text,
        "report": report,
    }
