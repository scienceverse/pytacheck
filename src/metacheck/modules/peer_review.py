"""Peer Review (port of ``inst/modules/peer_review.R``)."""

from __future__ import annotations

from typing import Any

import pandas as pd

from metacheck.module import module
from metacheck.modules._empty import empty_input_result, paper_is_empty

_DOC_COLS = ("review_type", "stage", "round", "date", "reviewer", "title", "doi", "where", "source")
_LABELS = {
    "referee_report": "Reviewer report",
    "decision_letter": "Decision letter",
    "editor_report": "Editor's report",
    "author_response": "Author response",
    "assessment": "Assessment",
    "acceptance_letter": "Acceptance letter",
    "history": "Peer review history",
}
# a sentence about the record of the review (its history, reports, file)
_RECORD = (
    "peer[- ]review(ed|ers?)?[^.]{0,40}\\b(histor(y|ies)|reports?|files?|records?|comments|information)\\b|"
    "\\b(referee|reviewer|review)s?'? reports?\\b"
)


def _label(review_type: Any) -> str:
    """Port of ``.peer_review_label()``: the words for a kind of peer review document."""
    return (
        _LABELS.get(review_type, "Peer review document")
        if isinstance(review_type, str)
        else ("Peer review document")
    )


def _count(types: list[Any]) -> str:
    """Port of ``.peer_review_count()``: the documents at one address, in words.

    One document by its kind ("Reviewer report"); several counted by kind ("4 reviewer
    reports, 4 decision letters"), in the order given.
    """
    import re

    lab = [_label(t) for t in types]
    if len(lab) == 1:
        return lab[0]
    kinds = list(dict.fromkeys(lab))
    parts = []
    for k in kinds:
        n = lab.count(k)
        word = k.lower() if n == 1 else re.sub("y$", "ie", k.lower()) + "s"
        parts.append(f"{n} {word}")
    return ", ".join(parts)


def _missing(x: Any) -> bool:
    from metacheck._values import is_missing

    return x is None or (not isinstance(x, list | tuple) and is_missing(x))


def _str(x: Any) -> str | None:
    return None if _missing(x) else str(x)


def _int(x: Any) -> int | None:
    from metacheck._values import as_int

    return None if _missing(x) else as_int(x)


def _sentence_links(p: Any) -> list[str]:
    """Port of ``.peer_review_sentence_links()``: the links in sentences that say where the
    article's peer review can be read (not in the reference list)."""
    from metacheck._r import grepl, regextract_all, sub

    tx = p.get("text")
    if not isinstance(tx, pd.DataFrame) or not len(tx) or "text" not in tx.columns:
        return []
    se = p.get("section")
    if isinstance(se, pd.DataFrame) and "section_id" in tx.columns and "section_type" in se.columns:
        types = dict(zip(se["section_id"].tolist(), se["section_type"].tolist(), strict=True))
        sec_type = [types.get(s) for s in tx["section_id"].tolist()]
    else:
        sec_type = [None] * len(tx)
    texts = tx["text"].tolist()
    found = grepl(_RECORD, texts, ignore_case=True, perl=True)
    hit = [
        i
        for i, (f, t) in enumerate(zip(found, sec_type, strict=True))
        if f and not (isinstance(t, str) and t == "references")
    ]
    if not hit:
        return []
    u = p.get("url")
    linked: list[Any] = []
    if isinstance(u, pd.DataFrame) and len(u) and {"href", "text_id"} <= set(u.columns):
        ids = (
            set(tx["text_id"].iloc[hit].tolist())  # type: ignore[call-overload]  # stubs lack list[int] iloc
            if "text_id" in tx.columns
            else set()
        )
        linked = [h for h, t in zip(u["href"], u["text_id"], strict=True) if t in ids]
    hit_text = [texts[i] for i in hit if isinstance(texts[i], str)]
    printed = [m for ms in regextract_all('https?://[^[:space:]<>"]+', hit_text) for m in ms]
    links = [str(sub("[.,;:)]+$", "", x)) for x in [*linked, *printed] if not _missing(x)]
    return [x for x in dict.fromkeys(links) if x]


def _peer_review_of(
    p: Any,
    pid: str,
    lookup: bool = True,
    pubpeer_all: Any = ...,
) -> dict[str, Any]:
    """Port of ``.peer_review_of()``: the peer review documents of one paper.

    *pubpeer_all* is what ``pubpeer_comments()`` answered for the DOIs of all papers
    (None when it did not answer); when not given, PubPeer is asked for this paper.
    Returns ``docs`` (a row per document), ``texts``, ``pubpeer`` (``n`` and
    ``url``) and ``not_asked`` (the services that did not answer).
    """
    import re

    docs: list[dict[str, Any]] = []
    texts: list[dict[str, Any]] = []  # key, paragraph_id, text
    not_asked: list[str] = []

    def next_key() -> int:
        key: int = max([0, *(d["key"] for d in docs)]) + 1
        return key

    # 1. the reviews the publisher's XML prints or links to
    rv = p.get("review")
    if isinstance(rv, pd.DataFrame) and len(rv):
        ct = p.get("contributor")

        def col(name: str) -> list[Any]:
            return rv[name].tolist() if name in rv.columns else [None] * len(rv)

        cids_col = col("contributor_ids")
        for k, row_doi in enumerate(col("doi")):
            cid = cids_col[k]
            cid = [] if _missing(cid) else list(cid)
            who = None
            if cid and isinstance(ct, pd.DataFrame):
                r = ct[ct["contributor_id"].isin(cid)]
                names = []
                for g, f, lit in zip(
                    r["given"] if "given" in r.columns else [None] * len(r),
                    r["family"] if "family" in r.columns else [None] * len(r),
                    r["literal"] if "literal" in r.columns else [None] * len(r),
                    strict=True,
                ):
                    last = _str(lit) if _missing(f) else _str(f)
                    nm = " ".join(x for x in (_str(g) or "", last or "") if x).strip()
                    if nm:
                        names.append(nm)
                who = "; ".join(names) if names else None
            doi = _str(row_doi)
            url = _str(col("url")[k])
            docs.append(
                {
                    "review_type": _str(col("review_type")[k]),
                    "stage": "pre-publication",
                    "round": _int(col("round")[k]),
                    "date": _str(col("date")[k]),
                    "reviewer": who,
                    "title": _str(col("title")[k]),
                    "doi": doi.lower() if doi is not None else None,
                    "where": f"https://doi.org/{doi}" if doi is not None else url,
                    "source": "xml",
                    "key": _int(col("review_id")[k]),
                }
            )
        # a link to the whole history is one document of its own kind
        for d in docs:
            if d["review_type"] == "other" and d["doi"] is None and d["where"] is not None:
                d["review_type"] = "history"
        rt = p.get("review_text")
        if isinstance(rt, pd.DataFrame) and len(rt):
            texts = [
                {"key": _int(k), "paragraph_id": _int(i), "text": _str(t)}
                for k, i, t in zip(rt["review_id"], rt["paragraph_id"], rt["text"], strict=True)
            ]
            keys = {t["key"] for t in texts}
            for d in docs:
                if d["where"] is None and d["key"] in keys:
                    d["where"] = "in the article's XML"

    # 1b. bibr 12.6+ related table entries with relation == "peer_review"
    rel = p.get("related")
    if isinstance(rel, pd.DataFrame) and len(rel) and "relation" in rel.columns:
        rel_dois = rel["doi"].tolist() if "doi" in rel.columns else [None] * len(rel)
        rel_urls = rel["url"].tolist() if "url" in rel.columns else [None] * len(rel)
        rel_titles = rel["title"].tolist() if "title" in rel.columns else [None] * len(rel)
        seen_where = {
            re.sub("/+$", "", d["where"]).lower() for d in docs if d.get("where") is not None
        }
        for r_kind, r_doi, r_url, r_title in zip(
            rel["relation"].tolist(), rel_dois, rel_urls, rel_titles, strict=True
        ):
            if not isinstance(r_kind, str) or r_kind.lower() != "peer_review":
                continue
            rd = _str(r_doi)
            ru = _str(r_url)
            where = f"https://doi.org/{rd}" if rd else ru
            if where is None:
                continue
            wkey = re.sub("/+$", "", where).lower()
            if wkey in seen_where:
                continue
            seen_where.add(wkey)
            docs.append(
                {
                    "review_type": "report",
                    "stage": "pre-publication",
                    "title": _str(r_title),
                    "doi": rd,
                    "where": where,
                    "source": "related",
                    "key": next_key(),
                }
            )

    # 2. a sentence of the paper that says where the reviews are
    def norm(x: str) -> str:
        return re.sub("/+$", "", x).lower()

    known = {norm(d["where"]) for d in docs if d["where"] is not None}
    said = [s for s in _sentence_links(p) if norm(s) not in known]
    base = next_key()
    docs.extend(
        {
            "review_type": "history",
            "stage": "pre-publication",
            "where": link,
            "source": "text",
            "key": base + j,
        }
        for j, link in enumerate(said)
    )

    from metacheck.papers.tables import _paper_doi

    article_doi = _paper_doi(p)
    if not article_doi:
        info = p.get("info")
        if isinstance(info, pd.DataFrame) and "doi" in info.columns and len(info):
            article_doi = _str(info["doi"].iloc[0])
    pubpeer: dict[str, Any] = {"n": None, "url": None}
    if lookup is True and article_doi:
        from concurrent.futures import Future, ThreadPoolExecutor
        from contextvars import copy_context

        from metacheck.db.peer_review import _europepmc_peer_reviews, crossref_peer_reviews

        def _fetch_cr() -> Any:
            try:
                return crossref_peer_reviews(article_doi)
            except Exception:
                return None

        def _fetch_ep() -> Any:
            try:
                return _europepmc_peer_reviews(article_doi)
            except Exception:
                return None

        def _fetch_pp() -> Any:
            from metacheck.db.pubpeer import pubpeer_comments

            try:
                return pubpeer_comments(article_doi)
            except Exception:
                return None

        need_ep = not texts
        need_pp = pubpeer_all is ...
        if need_ep or need_pp:
            with ThreadPoolExecutor(max_workers=1 + int(need_ep) + int(need_pp)) as pool:
                f_cr = pool.submit(copy_context().run, _fetch_cr)
                f_ep = pool.submit(copy_context().run, _fetch_ep) if need_ep else None
                f_pp = pool.submit(copy_context().run, _fetch_pp) if need_pp else None
                cr = f_cr.result()
                ep = f_ep.result() if f_ep is not None else None
                pp_direct = f_pp.result() if f_pp is not None else None
        else:
            cr = _fetch_cr()
            ep = None
            pp_direct = None

        # 3. the documents Crossref registers for the article
        if cr is None:
            not_asked.append("Crossref")
        elif len(cr):
            by_doi: dict[Any, int] = {}
            for i, d in enumerate(docs):
                if d.get("doi") is not None:
                    by_doi.setdefault(d["doi"], i)
            new = []
            for c in cr.to_dict("records"):
                c = {k: _str(v) if k != "round" else _int(v) for k, v in c.items()}
                at = by_doi.get(c["doi"]) if c["doi"] is not None else None
                if at is None:
                    new.append(c)
                    continue
                d = docs[at]
                d["source"] = "xml, crossref"
                for f in ("reviewer", "date", "round"):
                    if d.get(f) is None:
                        d[f] = c[f]
            if new:
                base = next_key()
                docs.extend(
                    {
                        "review_type": c["review_type"],
                        "stage": c["stage"],
                        "round": c["round"],
                        "date": c["date"],
                        "reviewer": c["reviewer"],
                        "title": c["title"],
                        "doi": c["doi"],
                        "where": c["url"]
                        if c["url"] is not None
                        else f"https://doi.org/{c['doi']}",
                        "source": "crossref",
                        "key": base + j,
                    }
                    for j, c in enumerate(new)
                )

                # the link to the whole history is not a document next to the documents
                # themselves, which are on the same website
                def host(u: Any) -> Any:
                    return None if u is None else re.sub(r"^https?://(www\.)?([^/]+).*$", r"\2", u)

                hosts = {host(c["url"]) for c in new}
                docs = [
                    d
                    for d in docs
                    if not (d["review_type"] == "history" and host(d.get("where")) in hosts)
                ]

        # 4. the reviews Europe PMC's XML prints, when no text is at hand
        if need_ep and ep is not None and len(ep["review"]):
            ep_text = ep["review_text"]
            for e in ep["review"].to_dict("records"):
                e = {k: _int(v) if k in ("review_id", "round") else _str(v) for k, v in e.items()}
                at = None
                if e["doi"] is not None:
                    at = next(
                        (i for i, d in enumerate(docs) if d.get("doi") == e["doi"].lower()),
                        None,
                    )
                # without a DOI in the XML: the document of the same kind that Crossref
                # registered and that has no text yet
                if at is None:
                    keys = {t["key"] for t in texts}
                    at = next(
                        (
                            i
                            for i, d in enumerate(docs)
                            if d["review_type"] == e["review_type"] and d["key"] not in keys
                        ),
                        None,
                    )
                if at is None:
                    docs.append(
                        {
                            "review_type": e["review_type"],
                            "stage": "pre-publication",
                            "round": e["round"],
                            "date": e["date"],
                            "title": e["title"],
                            "doi": e["doi"].lower() if e["doi"] is not None else None,
                            "where": f"https://doi.org/{e['doi']}"
                            if e["doi"] is not None
                            else f"https://europepmc.org/article/PMC/{ep['pmcid']}",
                            "source": "europepmc",
                            "key": next_key(),
                        }
                    )
                    at = len(docs) - 1
                else:
                    docs[at]["source"] = f"{docs[at]['source']}, europepmc"
                tk = ep_text[ep_text["review_id"] == e["review_id"]]
                texts.extend(
                    {"key": docs[at]["key"], "paragraph_id": _int(i), "text": _str(t)}
                    for i, t in zip(tk["paragraph_id"], tk["text"], strict=True)
                )

        # comments after publication, on the article itself
        resolved_pp = pubpeer_all.result() if isinstance(pubpeer_all, Future) else pubpeer_all
        if need_pp:
            pp = pp_direct
        elif isinstance(resolved_pp, pd.DataFrame):
            pp = resolved_pp[resolved_pp["doi"].astype("string").str.lower() == article_doi.lower()]
        else:
            pp = None
        if pp is None:
            not_asked.append("PubPeer")
        elif len(pp) and "total_comments" in pp.columns:
            users_raw = pp["users"].iloc[0] if "users" in pp.columns else None
            users = [
                x.strip().lower()
                for x in ("" if _missing(users_raw) else str(users_raw)).split(",")
            ]
            total = _int(pp["total_comments"].iloc[0])
            n_pp = None if total is None else total - int("statcheck" in users)
            url = pp["url"].iloc[0] if "url" in pp.columns else None
            pubpeer = {"n": n_pp, "url": _str(url) if n_pp is not None and n_pp > 0 else None}
        else:
            pubpeer["n"] = 0

    # in the order of the review: round, then date
    def order(d: dict[str, Any]) -> tuple[Any, ...]:
        r, dt = d.get("round"), d.get("date")
        return (r is None, r or 0, dt is None, dt or "")

    docs.sort(key=order)
    keys_with_text = {t["key"] for t in texts}
    rid = {d["key"]: i for i, d in enumerate(docs, 1)}
    n = len(docs)
    out = pd.DataFrame(
        {
            "paper_id": pd.Series([pid] * n, dtype="string"),
            "review_id": pd.Series(range(1, n + 1), dtype="Int64"),
            **{
                c: pd.Series([d.get(c) for d in docs], dtype="Int64" if c == "round" else "string")
                for c in _DOC_COLS
            },
            "has_text": pd.Series([d["key"] in keys_with_text for d in docs], dtype="boolean"),
        }
    )
    text_out = pd.DataFrame(
        {
            "paper_id": pd.Series([pid] * len(texts), dtype="string"),
            "review_id": pd.Series([rid.get(t["key"]) for t in texts], dtype="Int64"),
            "paragraph_id": pd.Series([t["paragraph_id"] for t in texts], dtype="Int64"),
            "text": pd.Series([t["text"] for t in texts], dtype="string"),
        }
    )
    return {"docs": out, "texts": text_out, "pubpeer": pubpeer, "not_asked": not_asked}


@module(
    title="Peer Review",
    description="Find the peer review of an article: whether it is public, where it can be read, and the reviews themselves when their text is available.",
    details="""
        The Peer Review module looks for the documents of an article's peer review (reviewer reports, decision letters and editors' reports, author responses) in four places:

        1. the publisher's XML, when the paper was read from it and the publisher prints the reviews with the article (eLife, F1000, part of PLOS): these come with their text;
        2. Crossref, where publishers register a review as a record of its own, linked to the article (Wiley, Copernicus, the Royal Society of Chemistry, eLife, F1000, PeerJ, the Royal Society and others): what each document is, its round, date and reviewer when named, and an address; not its text (see [crossref_peer_reviews()]);
        3. Europe PMC's XML of the article, for an article in PubMed Central whose publisher printed the reviews, also when the paper was read from a PDF: with their text;
        4. the paper's own text: a sentence that says where the peer review history, reports or file can be found, with a link.

        It also asks PubPeer for comments on the article itself, as review after publication (Statcheck's automatic comments are left out).

        A single paper's report says whether the peer review is public, lists the addresses where it can be read with the documents at each, and shows each review whose text is available in a box that folds out. For reviews on Web of Science (earlier on Publons: Wiley, the Royal Society, the Royal Society of Chemistry, SAGE, IOP and others) the address is given and the text is not shown.

        The module does not judge the paper: the traffic light is "info" when a review or a comment was found, and "na" when none was.
    """,
    keywords=["general"],
    requires=["network"],
    author=["Daniel Lakens <d.lakens@tue.nl>"],
    params={
        "paper": "a paper object or paperlist object",
        "lookup": "whether to ask Crossref, Europe PMC and PubPeer; FALSE uses only what the paper itself holds",
        "llm": "whether this check may use the language model (TRUE or FALSE); the default copies the global setting `llm_use()`. This check calls no model itself, so the value has no effect yet",
    },
)
def peer_review(paper: Any, lookup: bool = True, llm: bool | None = None) -> dict[str, Any]:  # noqa: ARG001
    """Port of ``inst/modules/peer_review.R::peer_review()``."""
    from metacheck._r.base import plural
    from metacheck.papers.model import is_paper_list
    from metacheck.papers.tables import paper_id
    from metacheck.report import collapse_section, scroll_table

    # nothing to check in an empty paper or list: "na"
    if paper_is_empty(paper):
        return empty_input_result(paper)

    from concurrent.futures import ThreadPoolExecutor
    from contextvars import copy_context

    from metacheck import http

    ids = [str(i) for i in paper_id(paper)]
    papers = list(paper) if is_paper_list(paper) else [paper]
    # PubPeer takes all DOIs in one request, so it is asked once for the whole list and not
    # once per paper (each request that gets no answer waits). Overlap the single PubPeer
    # batch with per-paper Crossref + Europe PMC lookups.
    dois: list[str] = []
    with http._request_session():
        if lookup is True:
            dois = []
            for p in papers:
                info = p.get("info")
                d = (
                    info["doi"].iloc[0]
                    if isinstance(info, pd.DataFrame) and "doi" in info.columns and len(info)
                    else None
                )
                if not _missing(d) and str(d):
                    dois.append(str(d))
            dois = list(dict.fromkeys(dois))

            def _fetch_pubpeer() -> Any:
                if not dois:
                    return None
                from metacheck.db.pubpeer import pubpeer_comments

                try:
                    return pubpeer_comments(dois)
                except Exception:
                    return None

            workers = min(8, max(2, len(papers) + (1 if dois else 0)))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                pp_fut: Any = pool.submit(copy_context().run, _fetch_pubpeer) if dois else None
                if len(papers) == 1:
                    found = [_peer_review_of(papers[0], ids[0], True, pp_fut)]
                else:
                    paper_futs = [
                        pool.submit(copy_context().run, _peer_review_of, p, ids[i], True, pp_fut)
                        for i, p in enumerate(papers)
                    ]
                    found = [f.result() for f in paper_futs]
        else:
            found = [_peer_review_of(p, ids[i], lookup, None) for i, p in enumerate(papers)]

    # table: one row per document
    table = pd.concat([f["docs"] for f in found], ignore_index=True)
    texts = pd.concat([f["texts"] for f in found], ignore_index=True)
    not_asked = list(dict.fromkeys(s for f in found for s in f["not_asked"]))
    if len(not_asked) > 2:
        not_asked = [", ".join(not_asked[:2]), *not_asked[2:]]

    # summary_table
    rows = []
    for i, f in enumerate(found):
        d = f["docs"]
        where = list(dict.fromkeys(w for w in d["where"].tolist() if not _missing(w)))
        rows.append(
            {
                "paper_id": ids[i],
                "peer_review_open": len(d) > 0,
                "review_n": len(d),
                "review_text_n": int(d["has_text"].sum()),
                "peer_review_where": "; ".join(where) if where else None,
                "pubpeer_comments": f["pubpeer"]["n"],
                "pubpeer_url": f["pubpeer"]["url"],
            }
        )
    summary_table = pd.DataFrame(
        {
            c: pd.Series([r[c] for r in rows], dtype=t)
            for c, t in (
                ("paper_id", "string"),
                ("peer_review_open", "boolean"),
                ("review_n", "Int64"),
                ("review_text_n", "Int64"),
                ("peer_review_where", "string"),
                ("pubpeer_comments", "Int64"),
                ("pubpeer_url", "string"),
            )
        }
    )

    # traffic light
    pp_counts = [r["pubpeer_comments"] for r in rows if r["pubpeer_comments"] is not None]
    any_found = len(table) > 0 or any(n > 0 for n in pp_counts)
    tl = "info" if any_found else "fail" if not_asked else "na"

    # summary_text
    n = len(rows)
    n_open = sum(r["peer_review_open"] for r in rows)
    n_text = int(table["has_text"].sum())
    if n == 1:
        if n_open:
            with_text = f", {n_text} with {plural(n_text, 'its', 'their')} text" if n_text else ""
            summary_text = (
                f"The peer review of this article is public: we found {len(table)} "
                f"document{plural(len(table))}{with_text}."
            )
        elif not_asked:
            summary_text = (
                f"We could not ask {' and '.join(not_asked)}, and the paper itself shows no "
                "public peer review."
            )
        elif lookup is True and not dois:
            summary_text = (
                "The paper has no DOI, so we could not look up its peer review; "
                "the paper itself shows none."
            )
        else:
            summary_text = "We found no public peer review for this article."
    else:
        summary_text = f"{n_open} of {n} papers have public peer review."
        if not_asked:
            summary_text += (
                f" We could not ask {' and '.join(not_asked)} for every paper, so reviews or "
                "comments may be missing."
            )
    pp_n = sum(pp_counts)
    if pp_n > 0:
        on = "it" if n == 1 else "these papers"
        summary_text = f"{summary_text} PubPeer has {pp_n} comment{plural(pp_n)} on {on}."

    # report
    report: Any = None
    if n == 1:
        report = [summary_text]
        if len(table):
            # a row per address: the documents that can be read there
            at = ["" if _missing(w) else w for w in table["where"].tolist()]

            def span(x: list[Any]) -> str:
                x = list(dict.fromkeys(v for v in x if not _missing(v)))
                if not x:
                    return ""
                if len(x) == 1:
                    return str(x[0])
                return f"{min(x)} to {max(x)}"

            shown = []
            for w in dict.fromkeys(at):
                d = table[[a == w for a in at]]
                reviewers = list(
                    dict.fromkeys(r for r in d["reviewer"].tolist() if not _missing(r))
                )
                shown.append(
                    {
                        "Documents": _count(d["review_type"].tolist()),
                        "Round": span(d["round"].tolist()),
                        "Date": span(d["date"].tolist()),
                        "Reviewer or editor": "; ".join(reviewers),
                        "Where": (
                            f"<a href='{w}' target='_blank'>{re_sub_scheme(w)}</a>"
                            if w.startswith(("http://", "https://"))
                            else w
                        ),
                    }
                )
            report.append(scroll_table(pd.DataFrame(shown), maxrows=12))
            if any(
                isinstance(w, str) and ("publons.com" in w or "webofscience.com" in w)
                for w in table["where"].tolist()
            ):
                report.append(
                    "These reviews are on Web of Science (earlier on Publons): "
                    "we give their address and do not show their text."
                )
            # each review with its text, in a box that folds out
            for _, row in table[table["has_text"].fillna(False).to_numpy(dtype=bool)].iterrows():
                body = texts.loc[
                    (texts["paper_id"] == row["paper_id"])
                    & (texts["review_id"] == row["review_id"]),
                    "text",
                ].tolist()
                title = _label(row["review_type"])
                if not _missing(row["round"]):
                    title += f", round {int(row['round'])}"
                if not _missing(row["reviewer"]):
                    title += f", by {row['reviewer']}"
                if not _missing(row["date"]):
                    title += f" ({row['date']})"
                report.append(collapse_section(body, title=title, callout="note"))
        if pp_n > 0:
            report.append(
                f"Comments after publication: <a href='{rows[0]['pubpeer_url']}' "
                "target='_blank'>PubPeer</a>."
            )
        if not_asked and n_open:
            report.append(
                f"We could not ask {' and '.join(not_asked)}, so documents, their text or "
                "comments may be missing."
            )

    return {
        "table": table,
        # the paragraphs of the reviews whose text is available: paper_id, review_id (as in
        # `table`), paragraph_id and text
        "review_text": texts,
        "summary_table": summary_table,
        "na_replace": {"peer_review_open": False, "review_n": 0, "review_text_n": 0},
        "traffic_light": tl,
        "summary_text": summary_text,
        "report": report,
    }


def re_sub_scheme(url: str) -> str:
    """``sub("^https?://", "", url)``."""
    import re

    return re.sub(r"^https?://", "", url)
