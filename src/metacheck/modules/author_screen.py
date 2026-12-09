"""Author RetractionWatch and PubPeer Screening (port of ``inst/modules/author_screen.R``)."""

from __future__ import annotations

import contextlib
import re
import unicodedata
from typing import Any
from urllib.parse import quote

import pandas as pd

from metacheck.module import module
from metacheck.modules._empty import empty_input_result, paper_is_empty

__all__ = ["author_screen"]

_ORCID_RX = re.compile(r"\d{4}-\d{4}-\d{4}-\d{3}[0-9X]", re.IGNORECASE)
_DOI_PREFIX_RX = re.compile(r"^https?://(?:dx\.)?doi\.org/", re.IGNORECASE)


def _norm_name(text: Any) -> str:
    if not isinstance(text, str):
        return ""
    decomposed = unicodedata.normalize("NFKD", text.strip().lower())
    plain = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", " ", plain)).strip()


def _clean_orcid(val: Any) -> str | None:
    if not isinstance(val, str):
        return None
    m = _ORCID_RX.search(val)
    return m.group(0).upper() if m else None


def _clean_doi(val: Any) -> str | None:
    if not isinstance(val, str):
        return None
    d = _DOI_PREFIX_RX.sub("", val).strip().lower()
    return d or None


def _fetch_openalex_dois(
    display_name: str, orcid_id: str | None, max_works: int
) -> tuple[list[tuple[str, str]], str]:
    from metacheck import http

    match_type = "orcid" if orcid_id else "name_only"
    client = http.client()

    if orcid_id:
        filter_q = f"authorships.author.orcid:https://orcid.org/{orcid_id}"
    else:
        url_a = f"https://api.openalex.org/authors?search={quote(display_name, safe='')}&per-page=3"
        try:
            resp_a = client.get(url_a, timeout=10.0)
        except Exception:
            return [], match_type
        if resp_a.status_code != 200:
            return [], match_type
        try:
            res_a = resp_a.json().get("results") or []
        except Exception:
            return [], match_type
        if not res_a:
            return [], match_type
        target_norm = _norm_name(display_name)
        oa_id: str | None = None
        for cand in res_a:
            if _norm_name(cand.get("display_name") or "") == target_norm:
                oa_id = cand.get("id")
                break
        if oa_id is None:
            oa_id = res_a[0].get("id")
        if not oa_id:
            return [], match_type
        short_id = re.sub(r"^https?://openalex\.org/", "", str(oa_id))
        filter_q = f"authorships.author.id:{short_id}"

    per_page = min(200, max(1, int(max_works)))
    url_w = (
        f"https://api.openalex.org/works?filter={quote(filter_q, safe='')}"
        f"&select=doi,title&per-page={per_page}"
    )
    try:
        resp_w = client.get(url_w, timeout=15.0)
    except Exception:
        return [], match_type
    if resp_w.status_code != 200:
        return [], match_type
    try:
        works = resp_w.json().get("results") or []
    except Exception:
        return [], match_type

    out: list[tuple[str, str]] = []
    for w in works:
        d = _clean_doi(w.get("doi"))
        if d:
            out.append((d, str(w.get("title") or "")))
    return out, match_type


@module(
    title="Author RetractionWatch and PubPeer Screening",
    description=(
        "Screen the manuscript's authors (in addition to its references) for prior works "
        "appearing in RetractionWatch or PubPeer, with explicit disambiguation certainty flags."
    ),
    details="""
        Screens manuscript authors against a supplied RetractionWatch author table (`rw_authors`)
        and/or via OpenAlex -> bundled RetractionWatch & PubPeer (`online_lookup=True`), tagging
        each hit with `match_type` (`"orcid"` vs `"name_only"`) and flagging homonym risk
        (metacheck #571).
    """,
    keywords=["general"],
    author=["Jakub Werner"],
    params={
        "paper": "a paper object or paperlist object",
        "rw_authors": (
            "optional DataFrame of author-level RetractionWatch records (columns: author/authors, "
            "doi/OriginalPaperDOI, title, notice/RetractionNature/Reason)"
        ),
        "online_lookup": (
            "if True, query OpenAlex for each author's prior DOIs and screen against "
            "RetractionWatch and PubPeer (default False)"
        ),
        "check_pubpeer": (
            "if True (default when online_lookup=True), also query PubPeer for retrieved DOIs"
        ),
        "max_works": "maximum prior works per author to fetch from OpenAlex (default 50)",
    },
)
def author_screen(
    paper: Any,
    rw_authors: pd.DataFrame | None = None,
    online_lookup: bool = False,
    check_pubpeer: bool = True,
    max_works: int = 50,
) -> dict[str, Any]:
    """Screen manuscript authors on RetractionWatch and PubPeer."""
    from metacheck._r.base import plural
    from metacheck.db.pubpeer import pubpeer_comments
    from metacheck.db.retractionwatch import rw_rows
    from metacheck.papers.tables import paper_id, paper_table
    from metacheck.report import scroll_table

    if paper_is_empty(paper):
        return empty_input_result(paper)

    ids = [str(i) for i in paper_id(paper)]
    au_all: pd.DataFrame | None = None
    info_all: pd.DataFrame | None = None
    with contextlib.suppress(Exception):
        au_all = paper_table(paper, "author")
    with contextlib.suppress(Exception):
        info_all = paper_table(paper, "info")

    # Normalize supplied rw_authors DataFrame
    rw_records: list[tuple[set[str], str | None, str | None, str]] = []
    if isinstance(rw_authors, pd.DataFrame) and len(rw_authors) > 0:
        low_map = {c.lower(): c for c in rw_authors.columns}
        au_col = next((low_map[k] for k in ("author", "authors") if k in low_map), None)
        doi_col = next(
            (low_map[k] for k in ("doi", "originalpaperdoi", "original_paper_doi") if k in low_map),
            None,
        )
        title_col = next((low_map[k] for k in ("title", "article") if k in low_map), None)
        notice_col = next(
            (
                low_map[k]
                for k in ("notice", "retractionnature", "retractionwatch", "reason")
                if k in low_map
            ),
            None,
        )
        if au_col is not None:
            for idx in range(len(rw_authors)):
                raw_au = rw_authors[au_col].iloc[idx]
                if not isinstance(raw_au, str) or not raw_au.strip():
                    continue
                names = {_norm_name(p) for p in re.split(r"[;|]", raw_au) if _norm_name(p)}
                d_val = _clean_doi(rw_authors[doi_col].iloc[idx]) if doi_col else None
                t_val = (
                    str(rw_authors[title_col].iloc[idx])
                    if title_col and pd.notna(rw_authors[title_col].iloc[idx])
                    else None
                )
                n_val = (
                    str(rw_authors[notice_col].iloc[idx])
                    if notice_col and pd.notna(rw_authors[notice_col].iloc[idx])
                    else "RetractionWatch record"
                )
                rw_records.append((names, d_val, t_val, n_val))

    if not rw_records and not online_lookup:
        empty_t = pd.DataFrame(
            {
                "paper_id": pd.Series([], dtype="string"),
                "author": pd.Series([], dtype="string"),
                "orcid": pd.Series([], dtype="string"),
                "source": pd.Series([], dtype="string"),
                "match_type": pd.Series([], dtype="string"),
                "work_doi": pd.Series([], dtype="string"),
                "work_title": pd.Series([], dtype="string"),
                "detail": pd.Series([], dtype="string"),
            }
        )
        sum_t = pd.DataFrame(
            {
                "paper_id": pd.Series(ids, dtype="string"),
                "n_authors": pd.Series([0] * len(ids), dtype="Int64"),
                "n_flagged_authors": pd.Series([0] * len(ids), dtype="Int64"),
                "n_rw_hits": pd.Series([0] * len(ids), dtype="Int64"),
                "n_pubpeer_hits": pd.Series([0] * len(ids), dtype="Int64"),
                "n_name_only_hits": pd.Series([0] * len(ids), dtype="Int64"),
            }
        )
        msg = (
            "Author screening did not run: supply `rw_authors` or set `online_lookup=True` "
            "to query OpenAlex, RetractionWatch, and PubPeer."
        )
        return {
            "table": empty_t,
            "summary_table": sum_t,
            "na_replace": {
                "n_authors": 0,
                "n_flagged_authors": 0,
                "n_rw_hits": 0,
                "n_pubpeer_hits": 0,
                "n_name_only_hits": 0,
            },
            "traffic_light": "na",
            "summary_text": msg,
            "report": msg,
        }

    rows: list[dict[str, Any]] = []
    sum_rows: list[dict[str, Any]] = []

    for pid in ids:
        au_p = (
            au_all[au_all["paper_id"].astype(str) == pid]
            if isinstance(au_all, pd.DataFrame) and len(au_all) and "paper_id" in au_all.columns
            else (au_all if isinstance(au_all, pd.DataFrame) and len(au_all) else None)
        )
        own_doi: str | None = None
        if isinstance(info_all, pd.DataFrame) and len(info_all) and "doi" in info_all.columns:
            inf_p = (
                info_all[info_all["paper_id"].astype(str) == pid]
                if "paper_id" in info_all.columns
                else info_all
            )
            if len(inf_p):
                own_doi = _clean_doi(inf_p["doi"].iloc[0])

        if au_p is None or len(au_p) == 0:
            sum_rows.append(
                {
                    "paper_id": pid,
                    "n_authors": 0,
                    "n_flagged_authors": 0,
                    "n_rw_hits": 0,
                    "n_pubpeer_hits": 0,
                    "n_name_only_hits": 0,
                }
            )
            continue

        n_au = len(au_p)
        fams = au_p["family"].tolist() if "family" in au_p.columns else [None] * n_au
        givs = au_p["given"].tolist() if "given" in au_p.columns else [None] * n_au
        lits = au_p["literal"].tolist() if "literal" in au_p.columns else [None] * n_au
        orcs = au_p["orcid"].tolist() if "orcid" in au_p.columns else [None] * n_au

        p_rows: list[dict[str, Any]] = []
        seen_keys: set[tuple[str, str, str | None]] = set()

        def add_hit(
            author_nm: str,
            orc_val: str | None,
            src: str,
            mtype: str,
            wdoi: str | None,
            wtitle: str | None,
            det: str,
            _pid: str = pid,
            _p_rows: list[dict[str, Any]] = p_rows,
            _seen: set[tuple[str, str, str | None]] = seen_keys,
        ) -> None:
            key = (author_nm, src, wdoi)
            if key in _seen:
                return
            _seen.add(key)
            _p_rows.append(
                {
                    "paper_id": _pid,
                    "author": author_nm,
                    "orcid": orc_val,
                    "source": src,
                    "match_type": mtype,
                    "work_doi": wdoi,
                    "work_title": wtitle,
                    "detail": det,
                }
            )

        for g, f, lit, orc_raw in zip(givs, fams, lits, orcs, strict=True):
            g_s = str(g).strip() if isinstance(g, str) else ""
            f_s = str(f).strip() if isinstance(f, str) else ""
            l_s = str(lit).strip() if isinstance(lit, str) else ""
            disp = f"{g_s} {f_s}".strip() if f_s else l_s
            if not disp:
                continue
            disp_norm = _norm_name(disp)
            orc = _clean_orcid(orc_raw)

            for names_set, d_hit, t_hit, n_hit in rw_records:
                if disp_norm in names_set:
                    if own_doi and d_hit and d_hit == own_doi:
                        continue
                    add_hit(disp, orc, "retractionwatch", "name_only", d_hit, t_hit, n_hit)

            if online_lookup:
                works, mtype = _fetch_openalex_dois(disp, orc, max_works)
                filtered = [(d, t) for d, t in works if not own_doi or d != own_doi]
                if filtered:
                    dois_u = list(dict.fromkeys(d for d, _ in filtered))
                    title_by_doi = dict(filtered)

                    with contextlib.suppress(Exception):
                        rw_df = rw_rows(dois_u)
                        if isinstance(rw_df, pd.DataFrame) and len(rw_df) > 0:
                            rw_df = rw_df.copy()
                            rw_df["_key"] = rw_df["doi"].astype(str).str.lower()
                            for d_k, grp in rw_df.groupby("_key", sort=False):
                                notices = "; ".join(
                                    dict.fromkeys(
                                        str(v)
                                        for v in grp["retractionwatch"].tolist()
                                        if pd.notna(v)
                                    )
                                )
                                add_hit(
                                    disp,
                                    orc,
                                    "retractionwatch",
                                    mtype,
                                    str(d_k),
                                    title_by_doi.get(str(d_k)),
                                    notices or "RetractionWatch record",
                                )

                    if check_pubpeer:
                        with contextlib.suppress(Exception):
                            pp_df = pubpeer_comments(dois_u)
                            if (
                                isinstance(pp_df, pd.DataFrame)
                                and len(pp_df) > 0
                                and {"doi", "total_comments"} <= set(pp_df.columns)
                            ):
                                for row in pp_df.itertuples(index=False):
                                    cnt = getattr(row, "total_comments", 0)
                                    if pd.notna(cnt) and int(cnt) > 0:
                                        pp_doi = _clean_doi(getattr(row, "doi", None))
                                        add_hit(
                                            disp,
                                            orc,
                                            "pubpeer",
                                            mtype,
                                            pp_doi,
                                            title_by_doi.get(pp_doi or ""),
                                            f"{int(cnt)} PubPeer comment{plural(int(cnt))}",
                                        )

        rows.extend(p_rows)
        sum_rows.append(
            {
                "paper_id": pid,
                "n_authors": n_au,
                "n_flagged_authors": len({r["author"] for r in p_rows}),
                "n_rw_hits": sum(1 for r in p_rows if r["source"] == "retractionwatch"),
                "n_pubpeer_hits": sum(1 for r in p_rows if r["source"] == "pubpeer"),
                "n_name_only_hits": sum(1 for r in p_rows if r["match_type"] == "name_only"),
            }
        )

    table = pd.DataFrame(
        {
            "paper_id": pd.Series([r["paper_id"] for r in rows], dtype="string"),
            "author": pd.Series([r["author"] for r in rows], dtype="string"),
            "orcid": pd.Series([r["orcid"] for r in rows], dtype="string"),
            "source": pd.Series([r["source"] for r in rows], dtype="string"),
            "match_type": pd.Series([r["match_type"] for r in rows], dtype="string"),
            "work_doi": pd.Series([r["work_doi"] for r in rows], dtype="string"),
            "work_title": pd.Series([r["work_title"] for r in rows], dtype="string"),
            "detail": pd.Series([r["detail"] for r in rows], dtype="string"),
        }
    )
    summary_table = pd.DataFrame(
        {
            "paper_id": pd.Series([r["paper_id"] for r in sum_rows], dtype="string"),
            "n_authors": pd.Series([r["n_authors"] for r in sum_rows], dtype="Int64"),
            "n_flagged_authors": pd.Series(
                [r["n_flagged_authors"] for r in sum_rows], dtype="Int64"
            ),
            "n_rw_hits": pd.Series([r["n_rw_hits"] for r in sum_rows], dtype="Int64"),
            "n_pubpeer_hits": pd.Series([r["n_pubpeer_hits"] for r in sum_rows], dtype="Int64"),
            "n_name_only_hits": pd.Series([r["n_name_only_hits"] for r in sum_rows], dtype="Int64"),
        }
    )

    tot_au = int(summary_table["n_authors"].sum()) if len(summary_table) else 0
    tot_hits = len(table)
    n_name_only = int((table["match_type"].astype(str) == "name_only").sum()) if tot_hits else 0

    if tot_au == 0:
        tl = "na"
        summary_text = (
            "No author metadata was available to screen against RetractionWatch or PubPeer."
        )
        report: Any = summary_text
    elif tot_hits == 0:
        tl = "green"
        summary_text = (
            f"Screened {tot_au} author{plural(tot_au)}: no prior RetractionWatch or PubPeer "
            "matches found."
        )
        report = summary_text
    else:
        tl = "yellow"
        caveat = (
            " Note: name-only matches may be homonyms and must be verified manually."
            if n_name_only > 0
            else ""
        )
        n_flagged = table["author"].nunique()
        summary_text = (
            f"Found {tot_hits} RetractionWatch/PubPeer record{plural(tot_hits)} across "
            f"{n_flagged} of {tot_au} author{plural(tot_au)}.{caveat}"
        )
        report = [
            summary_text,
            scroll_table(
                table[["author", "source", "match_type", "work_doi", "detail"]],
                maxrows=15,
            ),
        ]

    return {
        "table": table,
        "summary_table": summary_table,
        "na_replace": {
            "n_authors": 0,
            "n_flagged_authors": 0,
            "n_rw_hits": 0,
            "n_pubpeer_hits": 0,
            "n_name_only_hits": 0,
        },
        "traffic_light": tl,
        "summary_text": summary_text,
        "report": report,
    }
