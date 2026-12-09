"""Duplicated Text and Open-Source Overlap Check (port of ``inst/modules/duplicate_text.R``)."""

from __future__ import annotations

import contextlib
import re
from collections import defaultdict
from typing import Any
from urllib.parse import quote

import pandas as pd

from metacheck.module import module
from metacheck.modules._empty import empty_input_result, paper_is_empty

__all__ = ["duplicate_text"]

_REF_HEAD_RX = re.compile(r"^(?:references|bibliography|works\s+cited)$", re.IGNORECASE)
_DOI_PREFIX_RX = re.compile(r"^https?://(?:dx\.)?doi\.org/", re.IGNORECASE)


def _tokenize(text: str) -> list[str]:
    return [w for w in re.sub(r"[^a-z0-9]+", " ", text.lower()).split() if w]


def _make_shingles(words: list[str], k: int) -> set[str]:
    if len(words) < k:
        return set()
    return {" ".join(words[i : i + k]) for i in range(len(words) - k + 1)}


def _clean_doi(val: Any) -> str:
    if not isinstance(val, str):
        return ""
    return _DOI_PREFIX_RX.sub("", val).strip().lower()


def _query_europe_pmc(client: Any, phrase: str) -> list[dict[str, Any]]:
    quoted = quote('"' + phrase + '"', safe="")
    q_url = (
        f"https://www.ebi.ac.uk/europepmc/webservices/rest/search?query={quoted}"
        "&format=json&pageSize=5"
    )
    try:
        resp = client.get(q_url, timeout=12.0)
    except Exception:
        return []
    if resp.status_code != 200:
        return []
    try:
        hits = (resp.json().get("resultList") or {}).get("result") or []
    except Exception:
        return []
    return [h for h in hits if isinstance(h, dict)]


@module(
    title="Duplicated Text and Open-Source Overlap Check",
    description=(
        "Detect duplicated passages within a manuscript (internal self-duplication) and "
        "optionally screen distinctive phrases against Europe PMC as an open-source alternative "
        "to iThenticate."
    ),
    details="""
        Compares manuscript passages of at least `min_words` words (excluding References) using
        overlapping word `shingle_size`-grams to catch internal self-duplication, and optionally
        queries Europe PMC (`check_online=True`) for licence-free external text overlap
        (metacheck #571).
    """,
    keywords=["general"],
    author=["Jakub Werner"],
    params={
        "paper": "a paper object or paperlist object",
        "min_words": "minimum word count for a passage to be compared (default 12)",
        "shingle_size": "word n-gram size for similarity comparison (default 6)",
        "similarity": "containment similarity threshold in (0, 1] for internal duplicates (default 0.75)",
        "check_online": (
            "if True, also query Europe PMC for exact external matches to sampled phrases "
            "(default False)"
        ),
        "max_queries": "maximum phrases to query on Europe PMC when check_online=True (default 5)",
    },
)
def duplicate_text(
    paper: Any,
    min_words: int = 12,
    shingle_size: int = 6,
    similarity: float = 0.75,
    check_online: bool = False,
    max_queries: int = 5,
) -> dict[str, Any]:
    """Detect internal text duplication and optional external Europe PMC phrase overlap."""
    from metacheck import http
    from metacheck._r.base import plural
    from metacheck.papers.tables import paper_id, paper_table
    from metacheck.report import scroll_table

    if paper_is_empty(paper):
        return empty_input_result(paper)

    min_w = max(4, int(min_words))
    sh_k = max(3, min(min_w, int(shingle_size)))
    sim_thr = max(0.1, min(1.0, float(similarity)))
    max_q = max(1, int(max_queries))

    ids = [str(i) for i in paper_id(paper)]
    tx_all: pd.DataFrame | None = None
    sec_all: pd.DataFrame | None = None
    info_all: pd.DataFrame | None = None
    with contextlib.suppress(Exception):
        tx_all = paper_table(paper, "text")
    with contextlib.suppress(Exception):
        sec_all = paper_table(paper, "section")
    with contextlib.suppress(Exception):
        info_all = paper_table(paper, "info")

    rows: list[dict[str, Any]] = []
    sum_rows: list[dict[str, Any]] = []

    for pid in ids:
        tx_p = (
            tx_all[tx_all["paper_id"].astype(str) == pid]
            if isinstance(tx_all, pd.DataFrame) and len(tx_all) and "paper_id" in tx_all.columns
            else (tx_all if isinstance(tx_all, pd.DataFrame) and len(tx_all) else None)
        )

        ref_sids: set[str] = set()
        sec_headers: dict[str, str] = {}
        if (
            isinstance(sec_all, pd.DataFrame)
            and len(sec_all) > 0
            and {"section_id", "header"} <= set(sec_all.columns)
        ):
            sec_p = (
                sec_all[sec_all["paper_id"].astype(str) == pid]
                if "paper_id" in sec_all.columns
                else sec_all
            )
            for row in sec_p.itertuples(index=False):
                sid = str(getattr(row, "section_id", ""))
                raw_hdr = getattr(row, "header", None)
                hdr = raw_hdr.strip() if isinstance(raw_hdr, str) else ""
                raw_st = getattr(row, "section_type", None)
                st = raw_st.strip().lower() if isinstance(raw_st, str) else ""
                sec_headers[sid] = hdr
                if _REF_HEAD_RX.match(hdr) or st == "references":
                    ref_sids.add(sid)

        own_doi = ""
        own_title = ""
        if isinstance(info_all, pd.DataFrame) and len(info_all):
            inf_p = (
                info_all[info_all["paper_id"].astype(str) == pid]
                if "paper_id" in info_all.columns
                else info_all
            )
            if len(inf_p):
                if "doi" in inf_p.columns:
                    own_doi = _clean_doi(inf_p["doi"].iloc[0])
                if "title" in inf_p.columns and isinstance(inf_p["title"].iloc[0], str):
                    own_title = inf_p["title"].iloc[0].strip().lower()

        passages: list[tuple[str, str, list[str], set[str]]] = []
        if tx_p is not None and "text" in tx_p.columns:
            has_sid = "section_id" in tx_p.columns
            for idx, row in enumerate(tx_p.itertuples(index=False), start=1):
                sid = str(getattr(row, "section_id", "")) if has_sid else ""
                if sid and sid in ref_sids:
                    continue
                raw = getattr(row, "text", None)
                if not isinstance(raw, str) or not raw.strip():
                    continue
                words = _tokenize(raw)
                if len(words) < min_w:
                    continue
                sh = _make_shingles(words, sh_k)
                if not sh:
                    continue
                hdr_txt = sec_headers.get(sid, "")
                loc = f"{hdr_txt} (#{idx})" if hdr_txt else f"passage #{idx}"
                passages.append((loc, raw.strip(), words, sh))

        p_rows: list[dict[str, Any]] = []
        n_p = len(passages)
        if n_p >= 2:
            inv: dict[str, list[int]] = defaultdict(list)
            for i, (_, _, _, sh) in enumerate(passages):
                for s in sh:
                    inv[s].append(i)
            checked: set[tuple[int, int]] = set()
            for i in range(n_p - 1):
                cands = {j for s in passages[i][3] for j in inv[s] if j > i}
                for j in sorted(cands):
                    if (i, j) in checked:
                        continue
                    checked.add((i, j))
                    a, b = passages[i][3], passages[j][3]
                    denom = min(len(a), len(b))
                    if denom <= 0:
                        continue
                    sim = len(a & b) / denom
                    if sim >= sim_thr:
                        shared_w = len(set(passages[i][2]) & set(passages[j][2]))
                        p_rows.append(
                            {
                                "paper_id": pid,
                                "match_type": "internal",
                                "source_location": passages[i][0],
                                "matched_location": passages[j][0],
                                "similarity": round(sim, 3),
                                "shared_words": shared_w,
                                "excerpt": passages[i][1][:200],
                                "external_doi": None,
                                "external_title": None,
                            }
                        )

        if check_online and n_p > 0:
            client = http.client()
            n_pick = min(n_p, max_q)
            if n_pick == 1:
                pick_idx = [0]
            else:
                pick_idx = sorted({round(k * (n_p - 1) / (n_pick - 1)) for k in range(n_pick)})
            for i in pick_idx:
                words = passages[i][2]
                q_len = min(len(words), 12)
                if q_len < 8:
                    continue
                phrase = " ".join(words[:q_len])
                for hit in _query_europe_pmc(client, phrase):
                    h_doi = _clean_doi(hit.get("doi"))
                    h_title = str(hit.get("title") or "").strip()
                    if own_doi and h_doi and h_doi == own_doi:
                        continue
                    if own_title and h_title and h_title.lower() == own_title:
                        continue
                    p_rows.append(
                        {
                            "paper_id": pid,
                            "match_type": "external",
                            "source_location": passages[i][0],
                            "matched_location": "Europe PMC",
                            "similarity": 1.0,
                            "shared_words": q_len,
                            "excerpt": phrase,
                            "external_doi": h_doi or None,
                            "external_title": h_title or None,
                        }
                    )
                    break

        rows.extend(p_rows)
        n_int = sum(1 for r in p_rows if r["match_type"] == "internal")
        n_ext = sum(1 for r in p_rows if r["match_type"] == "external")
        max_s = max((float(r["similarity"]) for r in p_rows), default=0.0)
        sum_rows.append(
            {
                "paper_id": pid,
                "n_passages_checked": n_p,
                "n_internal_duplicates": n_int,
                "n_external_matches": n_ext,
                "max_similarity": max_s,
            }
        )

    table = pd.DataFrame(
        {
            "paper_id": pd.Series([r["paper_id"] for r in rows], dtype="string"),
            "match_type": pd.Series([r["match_type"] for r in rows], dtype="string"),
            "source_location": pd.Series([r["source_location"] for r in rows], dtype="string"),
            "matched_location": pd.Series([r["matched_location"] for r in rows], dtype="string"),
            "similarity": pd.Series([r["similarity"] for r in rows], dtype="float64"),
            "shared_words": pd.Series([r["shared_words"] for r in rows], dtype="Int64"),
            "excerpt": pd.Series([r["excerpt"] for r in rows], dtype="string"),
            "external_doi": pd.Series([r["external_doi"] for r in rows], dtype="string"),
            "external_title": pd.Series([r["external_title"] for r in rows], dtype="string"),
        }
    )
    summary_table = pd.DataFrame(
        {
            "paper_id": pd.Series([r["paper_id"] for r in sum_rows], dtype="string"),
            "n_passages_checked": pd.Series(
                [r["n_passages_checked"] for r in sum_rows], dtype="Int64"
            ),
            "n_internal_duplicates": pd.Series(
                [r["n_internal_duplicates"] for r in sum_rows], dtype="Int64"
            ),
            "n_external_matches": pd.Series(
                [r["n_external_matches"] for r in sum_rows], dtype="Int64"
            ),
            "max_similarity": pd.Series([r["max_similarity"] for r in sum_rows], dtype="float64"),
        }
    )

    tot_p = int(summary_table["n_passages_checked"].sum()) if len(summary_table) else 0
    tot_int = int(summary_table["n_internal_duplicates"].sum()) if len(summary_table) else 0
    tot_ext = int(summary_table["n_external_matches"].sum()) if len(summary_table) else 0

    if tot_p < 2 and not check_online:
        tl = "na"
        summary_text = f"Fewer than 2 passages of at least {min_w} words were available for duplication checking."
        report: Any = summary_text
    elif tot_int == 0 and tot_ext == 0:
        tl = "green"
        summary_text = (
            f"Checked {tot_p} passage{plural(tot_p)}: no duplicated text passages detected."
        )
        report = summary_text
    else:
        tl = "yellow"
        bits: list[str] = []
        if tot_int > 0:
            bits.append(f"{tot_int} internal duplicated passage pair{plural(tot_int)}")
        if tot_ext > 0:
            bits.append(f"{tot_ext} external Europe PMC phrase match{plural(tot_ext, '', 'es')}")
        summary_text = f"Potential text overlap detected: {' and '.join(bits)}."
        report = [
            summary_text,
            scroll_table(
                table[
                    ["match_type", "source_location", "matched_location", "similarity", "excerpt"]
                ],
                maxrows=15,
            ),
        ]

    return {
        "table": table,
        "summary_table": summary_table,
        "na_replace": {
            "n_passages_checked": 0,
            "n_internal_duplicates": 0,
            "n_external_matches": 0,
            "max_similarity": 0.0,
        },
        "traffic_light": tl,
        "summary_text": summary_text,
        "report": report,
    }
