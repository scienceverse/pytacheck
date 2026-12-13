"""Optional local/internal ``bibr-resolver`` HTTP client.

When configured via ``metacheck.resolver.url`` (or ``METACHECK_RESOLVER_URL``),
:mod:`metacheck.db.crossref` and :mod:`metacheck.db.doi` query the local
``bibr-resolver`` service (LMDB + Quickwit shards over Crossref and OpenAlex)
before falling back to public Crossref / ``doi.org`` APIs.

Disabled by default (returns ``None`` when unconfigured), so existing callers
and test suites see zero change unless opted in. Supports both future batch
endpoints (``POST /works/batch``, ``POST /search/batch``) and automatic
capability fallback (on 404/405) to concurrent single-item requests
(``GET /works/{doi}``, ``POST /search``).
"""

from __future__ import annotations

import threading
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib.parse import quote

from metacheck._env import env_get

__all__ = [
    "RESOLVER_CROSSREF_FIELDS",
    "RESOLVER_OPENALEX_FIELDS",
    "can_satisfy_crossref",
    "can_satisfy_openalex",
    "candidate_to_crossref_item",
    "candidate_to_csl",
    "candidate_to_openalex_work",
    "resolver_search",
    "resolver_url",
    "resolver_works",
    "score_candidate",
]

#: Crossref ``select`` fields that ``bibr-resolver``'s ``Candidate`` schema provides.
RESOLVER_CROSSREF_FIELDS: frozenset[str] = frozenset(
    {
        "DOI",
        "URL",
        "author",
        "container-title",
        "editor",
        "error",
        "issue",
        "page",
        "publisher",
        "score",
        "title",
        "type",
        "volume",
        "year",
    }
)

#: OpenAlex work fields that ``bibr-resolver``'s ``Candidate`` schema provides.
RESOLVER_OPENALEX_FIELDS: frozenset[str] = frozenset(
    {
        "authorships",
        "biblio",
        "display_name",
        "doi",
        "id",
        "primary_location",
        "publication_date",
        "publication_year",
        "relevance_score",
        "title",
        "type",
    }
)

#: Per-base-URL capability cache for optional batch endpoints (False after 404/405).
_CAPS_LOCK = threading.Lock()
_BATCH_WORKS_OK: dict[str, bool] = {}
_BATCH_SEARCH_OK: dict[str, bool] = {}

_WORKS_BATCH_SIZE = 200
_SEARCH_BATCH_SIZE = 50
_SINGLE_WORKS_CONCURRENCY = 24
_SINGLE_SEARCH_CONCURRENCY = 16


def resolver_url() -> str | None:
    """Configured ``bibr-resolver`` base URL (no trailing slash), or ``None`` if unset."""
    from metacheck.utils import get_option

    raw = get_option("metacheck.resolver.url")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raw = env_get("RESOLVER_URL")
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip().rstrip("/")
    return cleaned or None


def can_satisfy_crossref(select: Sequence[str], *, allow_optional_abstract: bool = False) -> bool:
    """Whether every requested Crossref field in *select* is covered by ``Candidate``."""
    allowed = (
        RESOLVER_CROSSREF_FIELDS | {"abstract"}
        if allow_optional_abstract
        else RESOLVER_CROSSREF_FIELDS
    )
    return all(field_name in allowed for field_name in select)


def can_satisfy_openalex(select: Sequence[str] | None) -> bool:
    """Whether every requested OpenAlex field in *select* is covered by ``Candidate``."""
    if select is None:
        return False
    return all(field_name in RESOLVER_OPENALEX_FIELDS for field_name in select)


def _reset_capabilities() -> None:
    """Clear cached batch-endpoint capability flags (for tests)."""
    with _CAPS_LOCK:
        _BATCH_WORKS_OK.clear()
        _BATCH_SEARCH_OK.clear()


def _pick_candidate(
    payload: Any, preferred_source: str | None = "crossref"
) -> dict[str, Any] | None:
    """Extract the best ``Candidate`` dict from a ``/works`` response payload."""
    if isinstance(payload, Mapping):
        if "candidates" in payload and isinstance(payload["candidates"], list):
            return _pick_candidate(payload["candidates"], preferred_source)
        if "work" in payload and isinstance(payload["work"], Mapping):
            return dict(payload["work"])
        if payload.get("doi") or payload.get("title"):
            return dict(payload)
        return None
    if isinstance(payload, list):
        cands = [
            dict(c) for c in payload if isinstance(c, Mapping) and (c.get("doi") or c.get("title"))
        ]
        if not cands:
            return None
        if preferred_source:
            for c in cands:
                if str(c.get("source") or "").lower() == preferred_source:
                    return c
        return cands[0]
    return None


def candidate_to_crossref_item(
    cand: Mapping[str, Any], *, score: float | None = None
) -> dict[str, Any]:
    """Convert a ``bibr-resolver`` ``Candidate`` dict into a Crossref ``message`` work dict."""
    item: dict[str, Any] = {}
    doi = cand.get("doi")
    if isinstance(doi, str) and doi:
        item["DOI"] = doi
    work_type = cand.get("type")
    if isinstance(work_type, str) and work_type:
        item["type"] = work_type
    title = cand.get("title")
    if isinstance(title, str) and title:
        item["title"] = [title]
    elif isinstance(title, list) and title:
        item["title"] = list(title)

    for src_key, dst_key in (("authors", "author"), ("editors", "editor")):
        people = cand.get(src_key)
        if isinstance(people, list) and people:
            out_people: list[dict[str, Any]] = []
            for p in people:
                if not isinstance(p, Mapping):
                    continue
                entry: dict[str, Any] = {}
                if p.get("given") is not None:
                    entry["given"] = p["given"]
                if p.get("family") is not None:
                    entry["family"] = p["family"]
                elif p.get("name") is not None:
                    entry["name"] = p["name"]
                if entry:
                    out_people.append(entry)
            if out_people:
                item[dst_key] = out_people

    container = cand.get("container")
    if isinstance(container, str) and container:
        item["container-title"] = [container]
    elif isinstance(container, list) and container:
        item["container-title"] = list(container)

    for src_key, dst_key in (
        ("publisher", "publisher"),
        ("volume", "volume"),
        ("issue", "issue"),
    ):
        val = cand.get(src_key)
        if val is not None and val != "":
            item[dst_key] = str(val)

    first_page = cand.get("first_page")
    last_page = cand.get("last_page")
    if first_page is not None and str(first_page):
        if last_page is not None and str(last_page):
            item["page"] = f"{first_page}-{last_page}"
        else:
            item["page"] = str(first_page)

    url = cand.get("url")
    if isinstance(url, str) and url:
        item["URL"] = url
    elif isinstance(doi, str) and doi:
        item["URL"] = f"https://doi.org/{doi}"

    abstract = cand.get("abstract")
    if isinstance(abstract, str) and abstract:
        item["abstract"] = abstract

    license_url = cand.get("license_url")
    if isinstance(license_url, str) and license_url:
        item["license"] = [{"URL": license_url}]

    date_parts: list[int] | None = None
    raw_date = cand.get("published_date") or cand.get("date")
    if isinstance(raw_date, str) and raw_date.strip():
        parts = raw_date.strip().split("-")
        if 1 <= len(parts) <= 3 and all(p.isdigit() for p in parts):
            date_parts = [int(p) for p in parts]
    if date_parts is None:
        year = cand.get("year")
        if year is not None:
            try:
                date_parts = [int(year)]
            except (TypeError, ValueError):
                pass
    if date_parts is not None:
        item["published"] = {"date-parts": [date_parts]}

    eff_score = score if score is not None else cand.get("score")
    if eff_score is not None:
        try:
            item["score"] = float(eff_score)
        except (TypeError, ValueError):
            pass
    return item


def _person_display_name(person: Mapping[str, Any]) -> str | None:
    given = str(person.get("given") or "").strip()
    family = str(person.get("family") or "").strip()
    if given and family:
        return f"{given} {family}"
    if family:
        return family
    if given:
        return given
    for key in ("literal", "name"):
        val = person.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def candidate_to_openalex_work(
    cand: Mapping[str, Any], *, score: float | None = None
) -> dict[str, Any]:
    """Convert a ``bibr-resolver`` ``Candidate`` dict into an OpenAlex work dict."""
    work: dict[str, Any] = {}
    doi = cand.get("doi")
    doi_str = str(doi).strip() if isinstance(doi, str) and doi.strip() else None
    doi_url = (
        doi_str
        if (doi_str and doi_str.lower().startswith("http"))
        else (f"https://doi.org/{doi_str}" if doi_str else None)
    )

    raw_id = cand.get("id")
    if isinstance(raw_id, str) and raw_id.strip():
        rid = raw_id.strip()
        if rid.startswith("W") and rid[1:].isdigit():
            work["id"] = f"https://openalex.org/{rid}"
        elif rid.lower().startswith("http"):
            work["id"] = rid
        elif doi_url:
            work["id"] = doi_url
        else:
            work["id"] = rid
    elif doi_url:
        work["id"] = doi_url

    if doi_url:
        work["doi"] = doi_url

    title = cand.get("title")
    if isinstance(title, str) and title:
        work["title"] = title
        work["display_name"] = title
    elif isinstance(title, list) and title and isinstance(title[0], str):
        work["title"] = title[0]
        work["display_name"] = title[0]

    year = cand.get("year")
    if year is not None:
        try:
            work["publication_year"] = int(year)
        except (TypeError, ValueError):
            pass

    pub_date = cand.get("published_date") or cand.get("date")
    if isinstance(pub_date, str) and pub_date.strip():
        work["publication_date"] = pub_date.strip()

    work_type = cand.get("type")
    if isinstance(work_type, str) and work_type:
        work["type"] = work_type

    container = cand.get("container")
    if isinstance(container, list) and container:
        container = container[0]
    if isinstance(container, str) and container:
        work["primary_location"] = {"source": {"display_name": container}}
    else:
        work["primary_location"] = {"source": None}

    authorships: list[dict[str, Any]] = []
    for p in cand.get("authors") or []:
        if not isinstance(p, Mapping):
            continue
        name = _person_display_name(p)
        if name:
            authorships.append({"raw_author_name": name, "author": {"display_name": name}})
    work["authorships"] = authorships

    biblio: dict[str, str] = {}
    for key in ("volume", "issue", "first_page", "last_page"):
        val = cand.get(key)
        if val is not None and str(val).strip():
            biblio[key] = str(val).strip()
    work["biblio"] = biblio

    abstract = cand.get("abstract")
    if isinstance(abstract, str) and abstract:
        work["abstract"] = abstract

    eff_score = score if score is not None else cand.get("score")
    if eff_score is not None:
        try:
            work["relevance_score"] = float(eff_score)
        except (TypeError, ValueError):
            pass

    return work


def candidate_to_csl(cand: Mapping[str, Any]) -> dict[str, Any]:
    """Convert a ``bibr-resolver`` ``Candidate`` dict into CSL-JSON for :func:`doi_lookup`."""
    csl = candidate_to_crossref_item(cand)
    # CSL-JSON uses scalar title / container-title (though _lookup_row accepts both)
    if isinstance(csl.get("title"), list) and len(csl["title"]) == 1:
        csl["title"] = csl["title"][0]
    if isinstance(csl.get("container-title"), list) and len(csl["container-title"]) == 1:
        csl["container-title"] = csl["container-title"][0]
    return csl


def score_candidate(query: Mapping[str, Any] | str, cand: Mapping[str, Any]) -> float:
    """Compute a Crossref-compatible relevance score (0..120) for a resolver candidate.

    Calibrated so exact title+author matches score ~100–120 and unrelated titles score
    well below Crossref's default ``min_score = 50``.
    """
    from rapidfuzz import fuzz

    cand_title = str(cand.get("title") or "").strip().lower()
    if not cand_title:
        return 0.0

    if isinstance(query, str):
        q_low = query.strip().lower()
        if not q_low:
            return 0.0
        base = float(fuzz.token_set_ratio(cand_title, q_low))
        # Penalize very short candidate titles that accidentally appear inside a long ref string
        if len(cand_title) < 12 and len(q_low) > 40:
            base *= 0.6
        return base

    q_title = str(query.get("title") or "").strip().lower()
    if not q_title:
        return 0.0
    score = float(fuzz.token_set_ratio(q_title, cand_title))
    # Require reasonable length/word agreement via token_sort_ratio blend so partial overlaps
    # don't spuriously clear min_score=50.
    sort_ratio = float(fuzz.token_sort_ratio(q_title, cand_title))
    score = 0.65 * score + 0.35 * sort_ratio

    q_author = query.get("author")
    if q_author:
        if isinstance(q_author, list | tuple):
            q_auth_str = " ".join(str(a) for a in q_author if a is not None).lower()
        else:
            q_auth_str = str(q_author).lower()
        c_families = [
            str(a.get("family") or "").lower()
            for a in (cand.get("authors") or [])
            if isinstance(a, Mapping) and a.get("family")
        ]
        if c_families and any(fam in q_auth_str for fam in c_families):
            score += 12.0

    q_container = query.get("container")
    c_container = str(cand.get("container") or "").strip().lower()
    if (
        q_container
        and c_container
        and float(fuzz.token_set_ratio(str(q_container).lower(), c_container)) >= 75.0
    ):
        score += 8.0

    q_year = query.get("year")
    c_year = cand.get("year")
    if q_year is not None and c_year is not None:
        try:
            if abs(int(q_year) - int(c_year)) <= 1:
                score += 5.0
        except (TypeError, ValueError):
            pass

    return score


def _fetch_work_single(
    client: Any,
    base: str,
    doi: str,
    sources: str | None,
    timeout: float,
    preferred_source: str | None,
) -> tuple[str, dict[str, Any] | None, bool]:
    """Fetch a single DOI from ``GET {base}/works/{doi}``; returns ``(key, cand, ok)``."""
    url = f"{base}/works/{quote(doi, safe='/')}"
    if sources:
        url = f"{url}?sources={quote(sources, safe=',')}"
    try:
        resp = client.get(url, timeout=timeout)
    except Exception:
        return doi.lower(), None, False
    if resp.status_code == 404:
        return doi.lower(), None, True
    if resp.status_code != 200:
        return doi.lower(), None, False
    try:
        payload = resp.json()
    except Exception:
        return doi.lower(), None, False
    return doi.lower(), _pick_candidate(payload, preferred_source), True


def resolver_works(
    dois: Sequence[str],
    *,
    sources: str | None = None,
    timeout: float = 10.0,
    base_url: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Look up *dois* in ``bibr-resolver``; returns ``{doi_lower: Candidate}`` for hits.

    Tries ``POST /works/batch`` first when ``len(dois) >= 2`` and caches 404/405
    unsupported responses to avoid repeated probes, falling back to concurrent
    ``GET /works/{doi}`` requests. Network errors or 5xx degrade gracefully by
    returning only the hits obtained (empty dict if unreachable).
    """
    base = resolver_url() if base_url is None else base_url.strip().rstrip("/")
    if not base or not dois:
        return {}
    unique = list(dict.fromkeys(d for d in dois if isinstance(d, str) and d))
    if not unique:
        return {}

    from metacheck import http

    client = http.client()
    preferred = sources.split(",")[0].strip().lower() if sources else "crossref"
    found: dict[str, dict[str, Any]] = {}

    with _CAPS_LOCK:
        try_batch = _BATCH_WORKS_OK.get(base, True)

    remaining = unique
    if try_batch and len(unique) >= 2:
        batch_failed = False
        batch_unsupported = False
        for start in range(0, len(unique), _WORKS_BATCH_SIZE):
            chunk = unique[start : start + _WORKS_BATCH_SIZE]
            body: dict[str, Any] = {"dois": chunk}
            if sources:
                body["sources"] = sources.split(",")
            try:
                resp = client.post(f"{base}/works/batch", json=body, timeout=timeout)
            except Exception:
                batch_failed = True
                break
            if resp.status_code in (404, 405):
                with _CAPS_LOCK:
                    _BATCH_WORKS_OK[base] = False
                batch_unsupported = True
                break
            if resp.status_code != 200:
                batch_failed = True
                break
            with _CAPS_LOCK:
                _BATCH_WORKS_OK[base] = True
            try:
                data = resp.json()
            except Exception:
                batch_failed = True
                break
            if isinstance(data, Mapping):
                results_map = data.get("results") or data.get("works")
                if isinstance(results_map, Mapping):
                    for k, v in results_map.items():
                        cand = _pick_candidate(v, preferred)
                        if cand is not None:
                            key = str(cand.get("doi") or k).lower()
                            found[key] = cand
                            found[str(k).lower()] = cand
                elif isinstance(results_map, list):
                    for entry in results_map:
                        cand = _pick_candidate(entry, preferred)
                        if cand is not None and cand.get("doi"):
                            found[str(cand["doi"]).lower()] = cand
            elif isinstance(data, list):
                for entry in data:
                    cand = _pick_candidate(entry, preferred)
                    if cand is not None and cand.get("doi"):
                        found[str(cand["doi"]).lower()] = cand

        if not batch_unsupported:
            return found
        if batch_failed:
            return found
        remaining = [d for d in unique if d.lower() not in found]

    if not remaining:
        return found

    if len(remaining) == 1:
        key, cand, _ = _fetch_work_single(client, base, remaining[0], sources, timeout, preferred)
        if cand is not None:
            found[key] = cand
        return found

    workers = min(_SINGLE_WORKS_CONCURRENCY, len(remaining))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [
            pool.submit(_fetch_work_single, client, base, d, sources, timeout, preferred)
            for d in remaining
        ]
        for fut in futs:
            key, cand, _ = fut.result()
            if cand is not None:
                found[key] = cand
    return found


def _build_search_payload(
    query: Mapping[str, Any] | str, *, limit: int, sources: str | None
) -> dict[str, Any]:
    payload: dict[str, Any] = {"limit": int(limit)}
    if sources:
        payload["sources"] = sources.split(",")
    if isinstance(query, Mapping):
        title = query.get("title")
        if title is not None and str(title).strip():
            payload["title"] = str(title).strip()
        year = query.get("year")
        if year is not None:
            try:
                payload["year"] = int(year)
            except (TypeError, ValueError):
                pass
        loc: dict[str, str] = {}
        if query.get("volume") is not None and str(query["volume"]).strip():
            loc["volume"] = str(query["volume"]).strip()
        if query.get("first_page") is not None and str(query["first_page"]).strip():
            loc["first_page"] = str(query["first_page"]).strip()
        if loc:
            payload["locator"] = loc
    elif isinstance(query, str) and query.strip():
        payload["title"] = query.strip()
    return payload


def _extract_search_list(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [dict(c) for c in payload if isinstance(c, Mapping)]
    if isinstance(payload, Mapping):
        for key in ("candidates", "results", "items"):
            val = payload.get(key)
            if isinstance(val, list):
                return [dict(c) for c in val if isinstance(c, Mapping)]
    return []


def _fetch_search_single(
    client: Any, base: str, payload: dict[str, Any], timeout: float
) -> list[dict[str, Any]] | None:
    if "title" not in payload and "locator" not in payload:
        return []
    try:
        resp = client.post(f"{base}/search", json=payload, timeout=timeout)
    except Exception:
        return None
    if resp.status_code != 200:
        return None
    try:
        return _extract_search_list(resp.json())
    except Exception:
        return None


def resolver_search(
    queries: Sequence[Mapping[str, Any] | str],
    *,
    limit: int = 5,
    sources: str | None = None,
    timeout: float = 15.0,
    base_url: str | None = None,
) -> list[list[dict[str, Any]] | None] | None:
    """Search *queries* in ``bibr-resolver``.

    Returns a list aligned with *queries* where each element is a list of
    ``Candidate`` dicts (or ``None`` if that query failed), or ``None`` if the
    resolver is unconfigured or completely unreachable.
    """
    base = resolver_url() if base_url is None else base_url.strip().rstrip("/")
    if not base:
        return None
    if not queries:
        return []

    from metacheck import http

    client = http.client()
    payloads = [_build_search_payload(q, limit=limit, sources=sources) for q in queries]

    with _CAPS_LOCK:
        try_batch = _BATCH_SEARCH_OK.get(base, True)

    if try_batch and len(payloads) >= 2:
        out: list[list[dict[str, Any]] | None] = []
        unsupported = False
        failed = False
        for start in range(0, len(payloads), _SEARCH_BATCH_SIZE):
            chunk = payloads[start : start + _SEARCH_BATCH_SIZE]
            try:
                resp = client.post(f"{base}/search/batch", json={"queries": chunk}, timeout=timeout)
            except Exception:
                failed = True
                break
            if resp.status_code in (404, 405):
                with _CAPS_LOCK:
                    _BATCH_SEARCH_OK[base] = False
                unsupported = True
                break
            if resp.status_code != 200:
                failed = True
                break
            with _CAPS_LOCK:
                _BATCH_SEARCH_OK[base] = True
            try:
                data = resp.json()
            except Exception:
                failed = True
                break
            rows = data.get("results") if isinstance(data, Mapping) else data
            if not isinstance(rows, list) or len(rows) != len(chunk):
                failed = True
                break
            out.extend(_extract_search_list(row) for row in rows)
        if not unsupported:
            return None if failed else out

    if len(payloads) == 1:
        one = _fetch_search_single(client, base, payloads[0], timeout)
        return None if one is None else [one]

    workers = min(_SINGLE_SEARCH_CONCURRENCY, len(payloads))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [pool.submit(_fetch_search_single, client, base, p, timeout) for p in payloads]
        results = [f.result() for f in futs]
    if all(r is None for r in results):
        return None
    return results
