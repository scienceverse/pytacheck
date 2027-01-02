"""Figure and Table References (port of ``inst/modules/figure_table_refs.R`` / ``R/mod-bibr-extras.R``).

Checks that every figure and table is referred to in the text. Reads bibr's
``xref`` cross-reference table first and falls back to searching the running
text outside captions and placement notes for the float's label, including
Scheme/Chart/Plate/Box captions and range expressions ("Figures 1-3"). Also
checks figure alt-text coverage, declared float count completeness, and
cross-references for supplements, footnotes, and labeled display equations.
"""

from __future__ import annotations

import re
from typing import Any

import pandas as pd

from metacheck._r.regex import compile_r
from metacheck.module import module
from metacheck.papers.model import Paper

_KINDS = (("figure", "figure_id", "Figure"), ("table", "table_id", "Table"))
# how the text names a figure or table: "Figure 2", "Fig. 2a", "Figs. 1 and 2", "Table S1", "Tab. 1"
_WORDS = {"figure": r"fig(?:ure)?s?\.?", "table": r"(?:tables?|tabs?\.)"}
_CAPTION_ALT_KIND = re.compile(r"^(scheme|chart|plate|box)\.?\s*([A-Z]?[0-9]+)\b", re.IGNORECASE)
_LABEL_WORDS_RX = compile_r(
    r"^((?:(?!(?:fig(?:ure)?|table)(?!\p{L}))[\p{L} .])*)(fig(?:ure)?|table|)\.?\s*"
    r"([A-Z]?[0-9][0-9A-Z.-]*|)$",
    ignore_case=True,
    perl=True,
)
_RANGE_RX = compile_r(
    r"(?<![\w.])([A-Z]?)[0-9]{1,2}[a-z]?\s*(?:\p{Pd}|\u2212|(?:to|through)\b)\s*"
    r"\1?[0-9]{1,2}(?![0-9%]|[A-Za-z]{2}|\.[0-9])",
    perl=True,
)
_PLACE_NOTE_RX = re.compile(
    r"^\W*(?:please\s+)?(?:(?:insert|place)\s+"
    r"(?:fig(?:ure)?s?\.?|tables?)\s*\w+(?:\s*(?:,|and|&)\s*\w+)*"
    r"(?:\s+(?:goes\s+)?(?:(?:about|near|around|approximately)\s+)?here)?"
    r"|(?:fig(?:ure)?s?\.?|tables?)\s*\w+(?:\s*(?:,|and|&)\s*\w+)*"
    r"\s+(?:goes\s+)?(?:(?:about|near|around|approximately)\s+)?here)\W*$",
    re.IGNORECASE,
)


def _label_words(label: str) -> tuple[str, str, str] | None:
    """Port of ``R/mod-bibr-extras.R::.ftr_label_words()``."""
    m = _LABEL_WORDS_RX.search(label)
    if m is None:
        return None
    pre, word, num = m.group(1), m.group(2), m.group(3)
    if word or (compile_r(r"\p{L}{3}", perl=True).search(pre) and num):
        return pre, word, num
    return None


def _spell_ranges(text: str) -> str:
    """Port of ``R/mod-bibr-extras.R::.ftr_spell_ranges()``: '1-3' -> '1, 2, 3'."""

    def _repl(m: Any) -> str:
        rng: str = m.group(0)
        nums = [int(n) for n in re.findall(r"[0-9]+", rng)]
        if len(nums) >= 2 and nums[0] < nums[1]:
            prefix = re.sub(r"[0-9].*$", "", rng)
            return ", ".join(f"{prefix}{k}" for k in range(nums[0], nums[1] + 1))
        return rng

    return _RANGE_RX.sub(_repl, text)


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


def _mention(kind: str, label: str) -> Any:
    """Port of ``R/mod-bibr-extras.R::.ftr_mention_pattern()``."""
    word = _WORDS[kind]
    own = _label_words(label)
    if own is not None:
        pre, mid, num = own
        if mid:
            word = _WORDS["figure" if mid.lower().startswith("fig") else "table"]
        else:
            word = r"(?:e?s\b)?"
        before = re.sub(r"[ .]", "", pre)
        if before:
            word = "".join(f"{re.escape(ch)}[\\s.]*" for ch in before) + word
        label = num
    end = r"(?!\d)(?!\.\d)" if re.search(r"[0-9]$", label) else r"(?!\w)"
    pat = (
        rf"(?<![\p{{L}}\p{{N}}_]){word}"
        rf"\s*(?:[\w.]+\s*(?:,\s*(?:and\b|&)|,|\band\b|&|-|\u2013|\bto\b)\s*)*"
        rf"{re.escape(label)}{end}"
    )
    return compile_r(pat, ignore_case=True, perl=True)


def _text_mentions(
    sentences: pd.DataFrame, spelled: list[str], kind: str, label: str, skip: set[Any]
) -> list[Any]:
    """The sentences outside captions and placement notes (*skip*) that mention the float."""
    pattern = _mention(kind, label)
    return [
        tid
        for tid, text, sp in zip(sentences["text_id"], sentences["text"], spelled, strict=True)
        if tid not in skip
        and isinstance(text, str)
        and (pattern.search(text) or pattern.search(sp))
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
    # Upgrade "1" -> "Scheme 1" / "Chart 1" / "Plate 1" / "Box 1" when the caption names it
    labels_fixed = floats["label"].tolist()
    for i, (cap, lab) in enumerate(zip(floats["caption"], labels_fixed, strict=True)):
        if isinstance(cap, str) and isinstance(lab, str):
            m = _CAPTION_ALT_KIND.match(cap.strip())
            if m is not None and m.group(2) == lab:
                labels_fixed[i] = f"{m.group(1)} {m.group(2)}"
    floats = floats.assign(label=labels_fixed)

    xrefs = _xref_counts(paper)
    sentences = text_search(paper)
    spelled = [_spell_ranges(t) if isinstance(t, str) else "" for t in sentences["text"]]
    place_notes = {
        tid
        for tid, txt in zip(sentences["text_id"], sentences["text"], strict=True)
        if isinstance(txt, str) and _PLACE_NOTE_RX.match(txt) is not None
    }
    captions = {
        c for c in floats["caption_text_id"] if c is not None and not pd.isna(c)
    } | place_notes
    first: list[Any] = []
    found_by: list[str | None] = []
    refs: list[int | None] = []
    for kind, float_id, label in zip(
        floats["kind"], floats["float_id"], floats["label"], strict=True
    ):
        hits = [h for h in xrefs.get((str(kind), float_id), []) if h not in captions]
        how: str | None = "xref" if hits else None
        if not hits and isinstance(label, str) and label:
            # cascade: the reference was not linked to its target, so look for the label
            hits = _text_mentions(sentences, spelled, str(kind), label, captions)
            how = "text" if hits else None
        known = [h for h in hits if h is not None and not pd.isna(h)]
        # without a reference or a label (an older export), it cannot be decided
        refs.append(len(hits) if hits or (isinstance(label, str) and label) else None)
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

    from metacheck._r.base import plural

    missing = table.loc[(table["references"] == 0).fillna(False).to_numpy(dtype=bool)]
    checked = int(table["references"].notna().sum())
    names = [_name(k, str(lab)) for k, lab in zip(missing["kind"], missing["label"], strict=True)]
    left_out = len(table) - checked
    left_text = (
        f" {left_out} more {plural(left_out, 'has', 'have')} no label and no linked reference, "
        f"so {plural(left_out, 'it', 'they')} could not be checked."
        if left_out > 0
        else ""
    )
    report: Any = ""
    if len(papers) > 1:
        tl = "info" if len(table) else "na"
        n_papers = int((summary_table["unreferenced"] > 0).sum())
        summary_text = (
            f"{n_papers} of {len(ids)} papers {plural(n_papers, 'has', 'have')} a "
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
        head = "The only figure or table" if checked == 1 else f"All {checked} figures and tables"
        qual = " that could be checked" if left_out > 0 else ""
        summary_text = (
            f"{head}{qual}{plural(checked, ' is', ' are')} referred to in the text.{left_text}"
        )
        report = summary_text
    else:
        tl = "yellow"
        summary_text = (
            f"{len(names)} of {checked} figures and tables "
            f"{'is' if len(names) == 1 else 'are'} not referred to in the text: "
            f"{', '.join(names)}.{left_text}"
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
