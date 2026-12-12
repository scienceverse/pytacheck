"""The peer review of an article (port of ``R/peer-review.R``).

Where an article's peer review is public, it can be found in three places:

* the publisher's XML prints the reviews with the article (eLife, F1000, part of PLOS):
  a paper read from such XML has them in its ``review`` and ``review_text`` tables;
* Crossref registers a review as a record of its own, with a DOI, linked to the article it
  reviews (:func:`crossref_peer_reviews`): the kind of document, the round, the date,
  the reviewer when named, and an address; not the text;
* Europe PMC's XML of an article in PubMed Central holds the reviews the publisher
  printed, also for an article read from a PDF (:func:`_europepmc_peer_reviews`).

The ``peer_review`` module (:mod:`metacheck.modules.peer_review`) puts these together.
"""

from __future__ import annotations

from typing import Any, cast

import pandas as pd

from metacheck._values import field, is_missing

__all__ = ["crossref_peer_reviews"]

_WORKS = "https://api.crossref.org/works"
_EUROPEPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest/"

# Crossref's kinds of review document
_KIND = {
    "referee-report": "referee_report",
    "editor-report": "editor_report",
    "author-comment": "author_response",
    "community-comment": "other",
    "manuscript": "other",
    "aggregate": "other",
    "recommendation": "editor_report",
}

_COLUMNS = {
    "article_doi": "string",
    "doi": "string",
    "review_type": "string",
    "stage": "string",
    "round": "Int64",
    "date": "string",
    "reviewer": "string",
    "title": "string",
    "url": "string",
}


def _empty() -> pd.DataFrame:
    return pd.DataFrame({c: pd.Series([], dtype=t) for c, t in _COLUMNS.items()})


def _ask(url: str, params: dict[str, Any] | None = None) -> Any:
    """One GET request to Crossref (3 tries): the response, or None when it could not be asked."""
    from metacheck import http
    from metacheck.db._utils import default_email

    try:
        return http.request(
            "GET", url, params={**(params or {}), "mailto": default_email()}, max_tries=3
        )
    except Exception:
        return None


def _items(resp: Any) -> list[Any]:
    from metacheck.http import resp_json

    items = field(resp_json(resp, check_type=False), "message", "items")
    return list(items) if isinstance(items, list) else []


def _round(x: Any) -> int | None:
    import re

    if x is None:
        return None
    m = re.match(r"^[^0-9]*([0-9]+)$", str(x))
    return int(m.group(1)) if m else None


def _row(it: Any, doi: str) -> dict[str, Any]:
    people = [*(field(it, "author") or []), *(field(it, "editor") or [])]
    names = []
    for a in people:
        given = field(a, "given") or ""
        family = field(a, "family") or field(a, "name") or ""
        n = f"{given} {family}".strip()
        if n and not n.lower().startswith("anonymous"):
            names.append(n)
    parts = field(it, "issued", "date-parts", 0) or field(it, "created", "date-parts", 0) or []
    parts = [p for p in parts if p is not None]
    title = field(it, "title")
    title = (
        title[0] if isinstance(title, list) and title else title if isinstance(title, str) else None
    )
    item_doi = field(it, "DOI")
    return {
        "article_doi": doi,
        "doi": item_doi.lower() if isinstance(item_doi, str) else None,
        "review_type": _KIND.get(field(it, "review", "type") or "", "other"),
        "stage": field(it, "review", "stage"),
        "round": _round(field(it, "review", "revision-round")),
        "date": "-".join(f"{int(p):02d}" for p in parts) if parts else None,
        "reviewer": "; ".join(names) if names else None,
        "title": title,
        "url": field(it, "resource", "primary", "URL"),
    }


def crossref_peer_reviews(doi: Any) -> pd.DataFrame | None:
    """Peer Reviews of an Article in Crossref (port of ``crossref_peer_reviews()``).

    Asks Crossref for the peer review documents registered for an article: referee
    reports, decision letters and editors' reports, author responses. Crossref gives what
    each document is and where it can be read, not its text.

    Returns a data frame with a row per document: ``article_doi``, ``doi`` (the
    document's own DOI), ``review_type`` ("referee_report", "editor_report",
    "decision_letter", "author_response", "other"), ``stage`` ("pre-publication" or
    "post-publication"), ``round``, ``date``, ``reviewer`` (the names given, NA for an
    anonymous review), ``title`` and ``url``; no rows when Crossref has none, ``None``
    when Crossref could not be asked.
    """
    from metacheck._r.base import r_sort_key
    from metacheck.db._utils import url_encode
    from metacheck.db.doi import doi_clean

    first = doi[0] if isinstance(doi, list | tuple) and doi else doi
    if isinstance(first, pd.Series):
        first = first.iloc[0] if len(first) else None
    cleaned = None if is_missing(first) else doi_clean(str(first))
    if cleaned is None or is_missing(cleaned) or not str(cleaned):
        return _empty()
    doi = str(cleaned)

    # Crossref's search for the reviews of an article tells capital letters apart, and
    # publishers write the article's DOI in their own way, so the reviews are asked for in
    # two ways, concurrently:
    # 1. the reviews of the DOI as given, in small letters and in capitals
    # 2. the reviews the article's own record lists (capitals do not matter there), for a
    #    DOI written in yet another way; a record made in the last weeks can be missing from
    #    this list, so it does not replace 1.
    from concurrent.futures import ThreadPoolExecutor
    from contextvars import copy_context

    forms = list(dict.fromkeys([doi, doi.lower(), doi.upper()]))
    filter_params = {
        "filter": "type:peer-review,relation.type:is-review-of,"
        + ",".join(f"relation.object:{f}" for f in forms),
        "rows": 100,
    }
    # (httr2 sends an escaped "/" of the DOI as "/")
    art_url = f"{_WORKS}/{url_encode(doi, reserved=True).replace('%2F', '/')}"
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_search = pool.submit(copy_context().run, _ask, _WORKS, filter_params)
        f_art = pool.submit(copy_context().run, _ask, art_url)
        resp = f_search.result()
        art = f_art.result()
    if resp is None or resp.status_code != 200:
        return None
    items = _items(resp)
    art_ok = art is not None and art.status_code in (200, 404)
    if not art_ok and not items:
        return None
    if art_ok and art.status_code == 200:
        from metacheck.archives._parallel import map_ordered
        from metacheck.http import resp_json

        listed_raw = (
            field(resp_json(art, check_type=False), "message", "relation", "has-review") or []
        )
        listed = list(
            dict.fromkeys(
                str(x["id"]).lower()
                for x in listed_raw
                if isinstance(x, dict) and x.get("id") is not None
            )
        )
        have = {str(field(it, "DOI") or "").lower() for it in items}
        listed = [x for x in listed if x not in have]
        chunks = [listed[start : start + 40] for start in range(0, len(listed), 40)]
        more_resps = map_ordered(
            lambda part: _ask(
                _WORKS,
                {"filter": "type:peer-review," + ",".join(f"doi:{d}" for d in part), "rows": 100},
            ),
            chunks,
            workers=3,
        )
        for more in more_resps:
            if more is None or more.status_code != 200:
                if not items:
                    return None
                break
            items.extend(_items(more))
    if not items:
        return _empty()

    rows = [_row(it, doi) for it in items]
    seen: set[Any] = set()
    kept = []
    for r in rows:  # !duplicated(out$doi)
        if r["doi"] in seen:
            continue
        seen.add(r["doi"])
        kept.append(r)
    # Crossref has one kind for what an editor writes: by its title, a decision letter is
    # told from an editor's assessment
    for r in kept:
        if (
            r["review_type"] == "editor_report"
            and isinstance(r["title"], str)
            and r["title"].lower().startswith("decision letter")
        ):
            r["review_type"] = "decision_letter"

    def key(r: dict[str, Any]) -> tuple[Any, ...]:
        return tuple(
            (1, "") if r[c] is None else (0, r[c] if c == "round" else r_sort_key(r[c]))
            for c in ("round", "date", "doi")
        )

    kept.sort(key=key)
    return pd.DataFrame({c: pd.Series([r[c] for r in kept], dtype=t) for c, t in _COLUMNS.items()})


def _europepmc_peer_reviews(doi: str) -> dict[str, Any] | None:
    """Port of ``.europepmc_peer_reviews()``: the peer reviews an article's XML at Europe PMC prints.

    For an article in PubMed Central whose publisher printed the peer reviews with it: the
    reviews and their paragraphs, read from Europe PMC's XML as from a publisher's XML
    (:func:`metacheck.io.jats_extras._jats_extras`). A dict with ``review``,
    ``review_text`` (data frames as a paper's tables of those names) and ``pmcid``, or
    None when the article is not in PubMed Central, prints no reviews, or Europe PMC could
    not be asked.
    """
    from metacheck import http

    try:
        hit = http.request(
            "GET",
            _EUROPEPMC + "search",
            params={"query": f'DOI:"{doi}"', "format": "json", "resultType": "lite"},
        )
        if hit is None:
            return None
        results = field(http.resp_json(hit, check_type=False), "resultList", "result") or []
        r = [
            x
            for x in results
            if str(field(x, "doi") or "").lower() == str(doi).lower()
            and field(x, "pmcid") is not None
        ]
        if not r:
            return None
        pmcid = str(r[0]["pmcid"])
        resp = http.request("GET", f"{_EUROPEPMC}{pmcid}/fullTextXML")
        if resp is None:
            return None
        txt = resp.text
        # only an XML that prints reviews is read
        if "<sub-article" not in txt:
            return None
        from lxml import etree

        from metacheck.io.jats_extras import _jats_extras
        from metacheck.io.xml import _strip_default_namespaces

        parser = etree.XMLParser(huge_tree=True, resolve_entities=False, no_network=True)
        tree = etree.ElementTree(etree.fromstring(txt.encode("utf-8"), parser))
        _strip_default_namespaces(tree)
        found = cast("list[Any]", tree.xpath("//article"))
        if not found:
            return None
        ex = _jats_extras(found[0], {"bib": {}, "fig": {}, "tab": {}, "foot": {}})
        if not ex["review"]:
            return None
        review = pd.DataFrame(
            {
                "review_id": pd.Series(range(1, len(ex["review"]) + 1), dtype="Int64"),
                **{
                    c: pd.Series([v.get(c) for v in ex["review"]], dtype=t)
                    for c, t in (
                        ("review_type", "string"),
                        ("title", "string"),
                        ("round", "Int64"),
                        ("date", "string"),
                        ("doi", "string"),
                        ("url", "string"),
                    )
                },
            }
        )
        review_text = pd.DataFrame(
            {
                "review_id": pd.Series([t["review_id"] for t in ex["review_text"]], dtype="Int64"),
                "paragraph_id": pd.Series(
                    [t["paragraph_id"] for t in ex["review_text"]], dtype="Int64"
                ),
                "text": pd.Series([t["text"] for t in ex["review_text"]], dtype="string"),
            }
        )
        return {"review": review, "review_text": review_text, "pmcid": pmcid}
    except Exception:
        return None
