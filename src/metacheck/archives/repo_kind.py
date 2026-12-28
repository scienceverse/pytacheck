"""Is a repository record a data or code deposit, or a publication? (port of ``R/repo-kind.R``)

Institutional repositories (DSpace, EPrints) hold papers, books and theses beside data, and a
paper often cites one of its own earlier papers or a thesis there. Such a record is not a
deposit, and ``repo_check`` ignores it (metacheck #637).

* A DOI's kind is known before its record is read: DataCite's record of a DOI gives its registered
  address and its resource type in one request. A DOI DataCite does not have (a journal article
  registered with Crossref) is looked up through the handle service, as before.
* A plain link carries no type, so the record read anyway decides: EPrints records give ``type``,
  DSpace items ``dc.type``, Invenio's ``resource_type``. When the record gives none, the deposit is
  kept only when it holds data or code files.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Sequence
from typing import Any

from metacheck._values import field, is_missing
from metacheck.archives._memo import session_memo

__all__ = [
    "PUBLICATION_RESOURCE_TYPES",
    "datacite_related_deposits",
    "unknown_doi_links",
]

#: R ``.publication_resource_types``: DataCite resource types (``resourceTypeGeneral``) of
#: publications
PUBLICATION_RESOURCE_TYPES: tuple[str, ...] = (
    "Text",
    "JournalArticle",
    "Journal",
    "Book",
    "BookChapter",
    "ConferencePaper",
    "ConferenceProceeding",
    "Dissertation",
    "Preprint",
    "Report",
    "PeerReview",
    "Standard",
)

_PUBLICATION_RX = re.compile(
    r"\b(publication|article|articles|book|book section|chapter|monograph"
    r"|conference( item| paper| proceedings?)?"
    r"|proceedings?|thesis|theses|dissertation|patent|report|working paper|preprint|review|journal|text"
    r"|journalarticle|bookchapter|conferencepaper|conferenceproceeding|peerreview|standard"
    r"|letter|editorial|poster|presentation|lecture)\b"
)
_DATA_RX = re.compile(r"\b(dataset|data set|data collection|data|software|code)\b")
_SEPARATORS = re.compile(r"[_-]+")
_PUBLICATION_LOWER = frozenset(t.lower() for t in PUBLICATION_RESOURCE_TYPES)


def _publication_one(value: Any) -> bool | None:
    if is_missing(value):
        return None
    t = _SEPARATORS.sub(" ", str(value).strip().lower())
    if t == "":
        return None
    out = _PUBLICATION_RX.search(t) is not None or t in _PUBLICATION_LOWER
    # a record that also names data or software is not a publication
    return out and _DATA_RX.search(t) is None


def _repo_publication_type(type: Any) -> Any:
    """Port of R/repo-kind.R::.repo_publication_type(): does a record's own type say it is a publication?

    The type is EPrints' ``type``, DSpace's ``dc.type`` or a DataCite/Invenio resource type.
    EPrints' own publication types are article, book, book_section, monograph, conference_item,
    thesis and patent; DSpace's ``dc.type`` is free text ("Article", "Journal article",
    "Doctoral thesis", "Working paper", "Text", ...); Zenodo's "publication" (InvenioRDM:
    "publication-article", ...), poster and presentation are publications too. A type that also
    names data or software is not a publication. A string gives ``True``/``False``/``None`` (``None``:
    no type); a sequence gives a list.
    """
    if isinstance(type, str) or not isinstance(type, Sequence):
        return _publication_one(type)
    return [_publication_one(v) for v in type]


#: R ``.repo_doi_cache``: lower-cased DOI -> ``{"url", "resource_type", "in_datacite"}``
_DOI_CACHE = session_memo()


def _repo_doi_records(doi: Sequence[str]) -> list[dict[str, Any]]:
    """Port of R/repo-kind.R::.repo_doi_records(): DataCite's record of each DOI.

    Its registered address and resource type, several requests at once. One dict per distinct
    lower-cased DOI, in order: ``doi``, ``url``, ``resource_type`` and ``in_datacite`` (``False`` for
    a DOI DataCite does not have, ``None`` when the request failed: not remembered, so asked again).
    """
    from metacheck import http
    from metacheck.db._utils import url_encode

    dois = list(dict.fromkeys(str(d).lower() for d in doi if not is_missing(d) and str(d) != ""))
    todo = [d for d in dois if d not in _DOI_CACHE]
    if todo:
        resps = http.batch_query(
            [f"https://api.datacite.org/dois/{url_encode(d)}" for d in todo],
            msg=None,
            throttle_capacity=3,
            throttle_fill_time_s=1,
        )
        for d, resp in zip(todo, resps, strict=True):
            status = None if resp is None else resp.status_code
            attrs = None
            if resp is not None and status == 200:
                try:
                    attrs = field(http.resp_json(resp, check_type=False), "data", "attributes")
                except Exception:  # R: tryCatch(..., error = \(e) NULL)
                    attrs = None
            if attrs is not None:
                rtype = field(attrs, "types", "resourceTypeGeneral")
                url = field(attrs, "url")
                _DOI_CACHE[d] = {
                    "url": url if isinstance(url, str) and url != "" else None,
                    "resource_type": rtype if isinstance(rtype, str) and rtype != "" else None,
                    "in_datacite": True,
                }
            elif status == 404:
                _DOI_CACHE[d] = {"url": None, "resource_type": None, "in_datacite": False}
    out = []
    for d in dois:
        rec = _DOI_CACHE.get(d, {"url": None, "resource_type": None, "in_datacite": None})
        out.append({"doi": d, **rec})
    return out


def _repo_doi_url(doi: Any) -> tuple[str | None, bool, bool]:
    """Port of R/repo-kind.R::.repo_doi_url(): the address a DOI is registered with, unless it is a publication.

    DataCite's registered address, else (a DOI DataCite does not have, or DataCite did not answer)
    the handle service's. Returns ``(url, ok, publication)``: *ok* is ``False`` when no lookup
    answered, as :func:`metacheck.archives.dspace7._handle_registered_url` gives it; *publication*
    is ``True`` when DataCite calls the DOI a publication (then there is no url and *ok* is ``True``).
    """
    from metacheck.archives.dspace7 import _handle_registered_url

    if not isinstance(doi, str) or doi == "":
        return None, False, False
    rec = _repo_doi_records([doi])[0]
    if _publication_one(rec["resource_type"]) is True:
        return None, True, True
    if rec["url"] is not None:
        return str(rec["url"]), True, False
    try:
        url, ok = _handle_registered_url(doi)
    except Exception:  # R: tryCatch(.handle_registered_url(doi), error = \(e) none)
        url, ok = None, False
    return url, bool(ok), False


_UNKNOWN_DOI_RX = r"""(?i)(?:https?://(?:dx\.)?doi\.org/|doi:\s*)?(10\.\d{4,9}/[^\s<>"')\],;]+)"""


def _route_deposit_urls(urls: Sequence[str]) -> list[tuple[int, str, str]]:
    """Route candidate deposit URLs/DOIs through all built-in finders and the re3data registry.

    Returns ``[(source_idx_0based, href, repo_type), ...]``.
    """
    from metacheck.archives.handle import _repo_link_finders
    from metacheck.archives.registry import registry_links
    from metacheck.papers.io import test_paper

    if not urls:
        return []
    import pandas as pd

    q = test_paper(text=list(urls))
    q.url = pd.DataFrame(
        {
            "url_id": pd.Series(range(1, len(urls) + 1), dtype="Int64"),
            "href": pd.Series(list(urls), dtype="string"),
            "link_text": pd.Series(list(urls), dtype="string"),
            "text_id": pd.Series(range(1, len(urls) + 1), dtype="Int64"),
        }
    )
    finders = _repo_link_finders()
    hits: list[tuple[int, str, str]] = []
    seen: set[tuple[int, str]] = set()
    matched_idx: set[int] = set()
    for kind, fn in finders.items():
        df = None
        with contextlib.suppress(Exception):
            df = fn(q)
        if df is None or len(df) == 0 or "href" not in df.columns:
            continue
        tids = df["text_id"].tolist() if "text_id" in df.columns else [None] * len(df)
        for tid, href in zip(tids, df["href"].tolist(), strict=True):
            if is_missing(tid) or is_missing(href):
                continue
            idx = int(tid) - 1
            if 0 <= idx < len(urls) and (idx, kind) not in seen:
                seen.add((idx, kind))
                matched_idx.add(idx)
                hits.append((idx, str(href), kind))
    try:
        reg = registry_links(q)
    except Exception:
        reg = None
    if reg is not None and len(reg) > 0 and "href" in reg.columns:
        tids = reg["text_id"].tolist() if "text_id" in reg.columns else [None] * len(reg)
        for tid, href in zip(tids, reg["href"].tolist(), strict=True):
            if is_missing(tid) or is_missing(href):
                continue
            idx = int(tid) - 1
            if 0 <= idx < len(urls) and idx not in matched_idx and (idx, "registry") not in seen:
                seen.add((idx, "registry"))
                hits.append((idx, str(href), "registry"))
    return hits


def unknown_doi_links(paper: Any, known_urls: Sequence[str] = ()) -> Any:
    """Port of ``R/repo-kind.R::unknown_doi_links()`` (#786): deposits cited by an unknown-prefix DOI.

    Extracts DOIs in the paper body not already claimed by *known_urls* (and not the paper's own
    DOI), looks them up in DataCite, skips publications, and routes resolved landing URLs through
    metacheck's repository finders and the re3data registry.
    """
    import pandas as pd

    from metacheck.archives import _paper_urls
    from metacheck.archives.handle import _repo_link_alias_note
    from metacheck.db.doi import doi_clean
    from metacheck.papers.tables import paper_id, paper_table
    from metacheck.text.search import text_search

    none = pd.DataFrame(
        {
            "paper_id": pd.Series([], dtype="string"),
            "href": pd.Series([], dtype="string"),
            "repo_type": pd.Series([], dtype="string"),
            "doi": pd.Series([], dtype="string"),
            "text_id": pd.Series([], dtype="Int64"),
        }
    )
    rx = re.compile(_UNKNOWN_DOI_RX)
    candidates: list[tuple[str | None, str, str, int | None]] = []

    pids = paper_id(paper)
    default_pid = str(pids[0]) if len(pids) else None

    found_href = _paper_urls(paper)
    if len(found_href) and "href" in found_href.columns:
        for row in found_href.itertuples(index=False):
            h = getattr(row, "href", None)
            if not isinstance(h, str):
                continue
            m = rx.search(h)
            if m:
                href_clean = h.strip().rstrip(".,;:")
                doi = m.group(1).lower().rstrip(".,;:")
                pid = getattr(row, "paper_id", default_pid)
                tid = getattr(row, "text_id", None)
                tid_int = None if tid is None or is_missing(tid) else int(tid)
                candidates.append((None if is_missing(pid) else str(pid), href_clean, doi, tid_int))

    hits = text_search(paper, _UNKNOWN_DOI_RX, return_="match", perl=True, include_refs=False)
    if len(hits) and "text" in hits.columns:
        for row in hits.itertuples(index=False):
            t = getattr(row, "text", None)
            if not isinstance(t, str):
                continue
            m = rx.search(t)
            if m:
                href_clean = t.strip().rstrip(".,;:")
                doi = m.group(1).lower().rstrip(".,;:")
                pid = getattr(row, "paper_id", default_pid)
                tid = getattr(row, "text_id", None)
                tid_int = None if tid is None or is_missing(tid) else int(tid)
                candidates.append((None if is_missing(pid) else str(pid), href_clean, doi, tid_int))

    if not candidates:
        return none

    skip: set[str] = set()
    with contextlib.suppress(Exception):
        info = paper_table(paper, "info", ["doi"])
        if len(info) and "doi" in info.columns:
            for d in doi_clean(info["doi"].tolist()):
                if isinstance(d, str) and d:
                    skip.add(d.lower())
    bare_doi = re.compile(r"10\.\d{4,9}/[^\s<>\"')\],;]+", re.IGNORECASE)
    for u in known_urls:
        if isinstance(u, str):
            for m in bare_doi.finditer(u):
                skip.add(m.group(0).lower().rstrip(".,;:"))

    dedup: list[tuple[str | None, str, str, int | None]] = []
    seen_pd: set[tuple[str | None, str]] = set()
    for pid, href_c, doi, tid in candidates:
        if not doi or doi in skip or (pid, doi) in seen_pd:
            continue
        seen_pd.add((pid, doi))
        dedup.append((pid, href_c, doi, tid))
    if not dedup:
        return none

    try:
        recs = {r["doi"]: r for r in _repo_doi_records([d[2] for d in dedup])}
    except Exception:
        return none

    resolved_rows: list[tuple[str | None, str, str, int | None, str]] = []
    for pid, href_c, doi, tid in dedup:
        rec = recs.get(doi)
        if not rec or rec.get("in_datacite") is not True:
            continue
        if _publication_one(rec.get("resource_type")) is True:
            continue
        url = rec.get("url")
        if isinstance(url, str) and url:
            resolved_rows.append((pid, href_c, doi, tid, url))
    if not resolved_rows:
        return none

    routed = _route_deposit_urls([r[4] for r in resolved_rows])
    if not routed:
        return none

    out_rows: list[dict[str, Any]] = []
    seen_out: set[tuple[str | None, str]] = set()
    alias_hrefs: list[str] = []
    alias_orig: list[str] = []
    for idx, href, rtype in routed:
        pid, orig_href, doi, tid, _ = resolved_rows[idx]
        if (pid, href) in seen_out:
            continue
        seen_out.add((pid, href))
        out_rows.append(
            {"paper_id": pid, "href": href, "repo_type": rtype, "doi": doi, "text_id": tid}
        )
        alias_hrefs.append(href)
        alias_orig.append(orig_href)
    _repo_link_alias_note(alias_hrefs, alias_orig)
    if not out_rows:
        return none
    return pd.DataFrame(
        {
            "paper_id": pd.Series([r["paper_id"] for r in out_rows], dtype="string"),
            "href": pd.Series([r["href"] for r in out_rows], dtype="string"),
            "repo_type": pd.Series([r["repo_type"] for r in out_rows], dtype="string"),
            "doi": pd.Series([r["doi"] for r in out_rows], dtype="string"),
            "text_id": pd.Series([r["text_id"] for r in out_rows], dtype="Int64"),
        }
    )


def datacite_related_deposits(paper: Any) -> Any:
    """Port of ``R/repo-kind.R::datacite_related_deposits()`` (#786): DataCite reverse lookup.

    Queries DataCite for Dataset/Software records whose ``relatedIdentifiers`` name the paper's
    DOI, then routes each deposit DOI or landing URL through metacheck's repository finders.
    """
    from urllib.parse import quote

    import pandas as pd

    from metacheck import http
    from metacheck.db.doi import doi_clean
    from metacheck.papers.tables import paper_table

    none = pd.DataFrame(
        {
            "paper_id": pd.Series([], dtype="string"),
            "href": pd.Series([], dtype="string"),
            "repo_type": pd.Series([], dtype="string"),
            "deposit_doi": pd.Series([], dtype="string"),
            "title": pd.Series([], dtype="string"),
            "resource_type": pd.Series([], dtype="string"),
        }
    )
    try:
        info = paper_table(paper, "info", ["doi"])
    except Exception:
        return none
    if len(info) == 0 or "doi" not in info.columns:
        return none

    out_rows: list[dict[str, Any]] = []
    seen_dep: set[tuple[str | None, str]] = set()
    for pid, raw_doi in zip(
        info["paper_id"].tolist(),
        doi_clean(info["doi"].tolist()),
        strict=True,
    ):
        if not isinstance(raw_doi, str) or not raw_doi:
            continue
        pdoi = raw_doi.lower()
        pid_s = None if is_missing(pid) else str(pid)
        q = quote(f'relatedIdentifiers.relatedIdentifier:"{pdoi}"', safe="")
        url = f"https://api.datacite.org/dois?query={q}&resource-type-id=dataset,software"
        resp = None
        with contextlib.suppress(Exception):
            resp = http.client().get(url)
        if resp is None or resp.status_code != 200:
            continue
        body = None
        with contextlib.suppress(Exception):
            body = http.resp_json(resp, check_type=False)
        items = body.get("data") if isinstance(body, dict) else None
        if not isinstance(items, list) or not items:
            continue

        cands: list[dict[str, Any]] = []
        for it in items:
            if not isinstance(it, dict):
                continue
            dep_doi = str(it.get("id") or "").lower()
            if not dep_doi or dep_doi == pdoi:
                continue
            raw_attrs = it.get("attributes")
            attrs: dict[str, Any] = raw_attrs if isinstance(raw_attrs, dict) else {}
            rtype = field(attrs, "types", "resourceTypeGeneral")
            rtype_s = str(rtype) if isinstance(rtype, str) and rtype else None
            if _publication_one(rtype_s) is True:
                continue
            titles = attrs.get("titles") if isinstance(attrs.get("titles"), list) else []
            ttl = (
                str(titles[0].get("title") or "") if titles and isinstance(titles[0], dict) else ""
            )
            landing = str(attrs.get("url") or "")
            cands.append(
                {
                    "dep_doi": dep_doi,
                    "doi_url": f"https://doi.org/{dep_doi}",
                    "landing": landing,
                    "title": ttl,
                    "rtype": rtype_s,
                }
            )
        if not cands:
            continue

        routed = _route_deposit_urls([c["doi_url"] for c in cands])
        matched = {idx for idx, _, _ in routed}
        missing = [i for i in range(len(cands)) if i not in matched]
        if missing:
            land_routed = _route_deposit_urls([cands[i]["landing"] for i in missing])
            for sub_i, href, kind in land_routed:
                routed.append((missing[sub_i], href, kind))

        if not routed:
            for c in cands:
                if (pid_s, c["dep_doi"]) not in seen_dep:
                    seen_dep.add((pid_s, c["dep_doi"]))
                    out_rows.append(
                        {
                            "paper_id": pid_s,
                            "href": c["doi_url"],
                            "repo_type": "datacite",
                            "deposit_doi": c["dep_doi"],
                            "title": c["title"],
                            "resource_type": c["rtype"],
                        }
                    )
        else:
            for idx, href, kind in routed:
                c = cands[idx]
                if (pid_s, c["dep_doi"]) not in seen_dep:
                    seen_dep.add((pid_s, c["dep_doi"]))
                    out_rows.append(
                        {
                            "paper_id": pid_s,
                            "href": href,
                            "repo_type": kind,
                            "deposit_doi": c["dep_doi"],
                            "title": c["title"],
                            "resource_type": c["rtype"],
                        }
                    )

    if not out_rows:
        return none
    return pd.DataFrame(
        {
            "paper_id": pd.Series([r["paper_id"] for r in out_rows], dtype="string"),
            "href": pd.Series([r["href"] for r in out_rows], dtype="string"),
            "repo_type": pd.Series([r["repo_type"] for r in out_rows], dtype="string"),
            "deposit_doi": pd.Series([r["deposit_doi"] for r in out_rows], dtype="string"),
            "title": pd.Series([r["title"] for r in out_rows], dtype="string"),
            "resource_type": pd.Series([r["resource_type"] for r in out_rows], dtype="string"),
        }
    )
