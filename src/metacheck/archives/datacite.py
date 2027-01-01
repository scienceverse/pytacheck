"""Optional discovery of deposits through DataCite (port of ``R/repo-datacite.R``, metacheck #786).

Two lookups, both off by default in ``repo_check``:

* :func:`unknown_doi_links`: a DOI in the text whose prefix no finder knows may be a dataset;
  DataCite gives the address it is registered with.
* :func:`datacite_related_deposits`: DataCite is asked for the datasets and software that name
  the paper's own DOI.

Only a repository ``repo_check`` knows how to read or list can become a row of its results.
"""

from __future__ import annotations

import re
import warnings
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import pandas as pd

from metacheck._values import field, is_missing

__all__ = ["DataciteLookupWarning", "datacite_related_deposits", "unknown_doi_links"]


class DataciteLookupWarning(UserWarning):
    """A DataCite lookup that failed: *paper_ids* are the papers it concerns, *doi* the DOI asked
    for (``None`` when there was none)."""

    def __init__(self, message: str, paper_ids: Sequence[Any] = (), doi: str | None = None) -> None:
        super().__init__(message)
        self.paper_ids = list(paper_ids)
        self.doi = doi


#: What to do with a failed lookup: warn (a direct call), or note it (``repo_check``)
_Problem = Callable[[DataciteLookupWarning], None]


def _warn(problem: DataciteLookupWarning) -> None:
    warnings.warn(problem, stacklevel=3)


def _datacite_problem(
    report: _Problem, paper_ids: Sequence[Any], doi: str | None, why: str
) -> None:
    """Port of ``.datacite_problem()``: tell *report* about a failed lookup.

    A direct call warns. The module also records the affected papers and the DOI in
    ``lookup_errors``, including when there were no deposits to check.
    """
    lead = "DataCite lookup failed." if doi is None else f"DataCite lookup failed for {doi} -"
    report(DataciteLookupWarning(f"{lead} {why}", paper_ids, doi))


def _frame(rows: Sequence[Mapping[str, Any]], dtypes: Mapping[str, str]) -> pd.DataFrame:
    return pd.DataFrame({c: pd.Series([r[c] for r in rows], dtype=t) for c, t in dtypes.items()})


def _text(value: Any) -> str | None:
    """A JSON value as text, ``None`` when it is missing."""
    from metacheck.db.doi import _json_chr

    return _json_chr(value)


_CODE_HOSTS = {
    k: re.compile(rf"^(https?://)?(www[.])?{k}[.]com/", re.IGNORECASE) for k in ("github", "gitlab")
}


def _route_deposit_urls(urls: Sequence[Any], report: _Problem = _warn) -> pd.DataFrame:
    """Port of ``.route_deposit_urls()``: the repository each address is at.

    One row per address that a repository finder, CRAN's, ICPSR's or the re3data registry
    recognises: ``address`` (as given), ``href`` (as the finder writes it) and ``repo_type``.
    """
    from metacheck.archives import handle
    from metacheck.archives.cran import cran_links
    from metacheck.archives.icpsr import icpsr_links
    from metacheck.archives.ownership import _own_reference_paper
    from metacheck.archives.registry import _registry_match_hosts

    distinct = list(dict.fromkeys(str(u) for u in urls if not is_missing(u) and str(u) != ""))
    n = len(distinct)
    href = list(distinct)
    kind: list[str | None] = [None] * n
    if n:
        q = _own_reference_paper("route", distinct)
        ids = pd.Series(range(1, n + 1), dtype="Int64")
        text = pd.Series(distinct, dtype="string")
        q["url"] = pd.DataFrame({"url_id": ids, "href": text, "link_text": text, "text_id": ids})
        # These are addresses, not prose. Read as prose, a Figshare slug with "github" in it
        # would be a GitHub owner and repository.
        q["text"] = q["text"].assign(text=pd.Series([""] * n, dtype="string"))
        finders = {**handle._repo_link_finders(), "icpsr": icpsr_links, "cran": cran_links}
        for k, finder in finders.items():
            try:
                x = finder(q)
            except Exception as exc:
                _datacite_problem(report, [], None, f"{k} link finder: {exc}")
                continue
            if x is None or not len(x):
                continue
            first: dict[int, Any] = {}
            for tid, h in zip(x["text_id"].tolist(), x["href"].tolist(), strict=True):
                if not is_missing(tid):
                    first.setdefault(int(tid) - 1, h)
            host = _CODE_HOSTS.get(k)
            for i, h in first.items():
                if kind[i] is not None or is_missing(h):
                    continue
                if host is None or host.search(distinct[i]):
                    href[i], kind[i] = str(h), k
        # Each address on its own: registry_links() groups the deposits on one host, which
        # would lose the second paper of a paper list.
        left = [i for i in range(n) if kind[i] is None]
        for i, row in zip(left, _registry_match_hosts([distinct[i] for i in left]), strict=True):
            if row is not None:
                kind[i] = "registry"
    return _frame(
        [
            {"address": a, "href": h, "repo_type": k}
            for a, h, k in zip(distinct, href, kind, strict=True)
            if k is not None
        ],
        {"address": "string", "href": "string", "repo_type": "string"},
    )


def _datacite_key(urls: Sequence[Any]) -> list[str | None]:
    """Port of ``.datacite_key()``: one key for a record's DOI and its landing page.

    :func:`~metacheck.archives.ownership._own_key` with the record numbers the repository readers
    take from an address. Only these lookups use it, so that the other checks stay as they are.
    """
    from metacheck.archives.cran import _cran_pkg_of
    from metacheck.archives.dataverse import _dataverse_parse
    from metacheck.archives.dryad import _dryad_doi
    from metacheck.archives.figshare import _figshare_id
    from metacheck.archives.fourtu import _researchdata4tu_id
    from metacheck.archives.icpsr import _icpsr_doi_of
    from metacheck.archives.mendeley import _mendeley_id
    from metacheck.archives.ownership import _own_key
    from metacheck.archives.zenodo import _zenodo_id

    key = _own_key(urls)
    # each reader only for its own addresses, as some also take a number alone
    for pattern, parse, prefix in (
        (r"^datadryad[.]org/", _dryad_doi, ""),
        (r"^zenodo[.]org/", _zenodo_id, "10.5281/zenodo."),
        (
            r"^(([^/]+[.])?figshare[.]com/articles/|10[.]6084/m9[.]figshare[.])",
            _figshare_id,
            "10.6084/m9.figshare.",
        ),
        (r"persistentid=doi", lambda u: _dataverse_parse(u)["doi"].tolist()[0], ""),
        (r"^(data[.]4tu[.]nl|10[.]4121)/", _researchdata4tu_id, "10.4121/"),
        (r"^(data[.]mendeley[.]com|10[.]17632)/", _mendeley_id, "10.17632/"),
        (r"^(openicpsr[.]org|icpsr[.]umich[.]edu)/", _icpsr_doi_of, ""),
        (r"^cran[.]r-project[.]org/", _cran_pkg_of, "10.32614/cran.package."),
    ):
        for i, k in enumerate(key):
            if k is not None and re.search(pattern, k):
                found = parse(k)
                if not is_missing(found) and str(found) != "":
                    key[i] = prefix + str(found).lower()
    return key


_DOI_TOKEN = re.compile(r"""\b10\.\d{4,9}/[^\s<>"',;?]+""")


def _datacite_mentions(strings: Sequence[Any]) -> list[tuple[int, str]]:
    """Port of ``.datacite_mentions()``: the DOIs in *strings*, as (index, DOI in small letters).

    Whole DOIs, both for finding a deposit and for finding its sentences: a DOI may be the
    beginning of another deposit's DOI.
    """
    from metacheck.db.doi import doi_clean, doi_valid_format

    found = [
        (i, m.group(0))
        for i, s in enumerate(strings)
        if not is_missing(s)
        for m in _DOI_TOKEN.finditer(str(s))
    ]
    clean = [None if is_missing(d) else str(d).lower() for d in doi_clean([d for _, d in found])]
    valid = doi_valid_format(clean)
    return [
        (i, d) for (i, _), d, ok in zip(found, clean, valid, strict=True) if ok and d is not None
    ]


def _unknown_doi_mentions(
    paper: Any, known_urls: Sequence[Any] | pd.DataFrame = ()
) -> list[dict[str, Any]]:
    """Port of ``.unknown_doi_mentions()``: the DOIs a paper gives that are no known deposit.

    One dict per paper and DOI: ``paper_id``, ``text_id``, ``doi``. The DOI of a marked link may
    be absent from the text. The reference list is left to the check of the deposits cited there.
    """
    from metacheck.archives import _paper_urls
    from metacheck.db.doi import doi_clean
    from metacheck.papers.tables import paper_table
    from metacheck.text.search import sentence_table

    tx, _ = sentence_table(paper)
    n = len(tx)
    kinds = tx["section_type"].tolist() if "section_type" in tx.columns else [None] * n
    pids = tx["paper_id"].tolist() if "paper_id" in tx.columns else [None] * n
    tids = tx["text_id"].tolist() if "text_id" in tx.columns else [None] * n
    texts = tx["text"].tolist() if "text" in tx.columns else [None] * n
    is_ref = [not is_missing(k) and k == "references" for k in kinds]
    in_refs = {(p, t) for p, t, r in zip(pids, tids, is_ref, strict=True) if r}
    where: list[tuple[Any, Any]] = []
    strings: list[Any] = []
    urls = _paper_urls(paper)
    if len(urls) and {"href", "text_id", "paper_id"} <= set(urls.columns):
        for p, t, h in zip(urls["paper_id"], urls["text_id"], urls["href"], strict=True):
            if (p, t) not in in_refs:
                where.append((p, t))
                strings.append(h)
    for p, t, s, r in zip(pids, tids, texts, is_ref, strict=True):
        if not r:
            where.append((p, t))
            strings.append(s)
    links: dict[tuple[Any, str], Any] = {}
    for i, d in _datacite_mentions(strings):
        links.setdefault((where[i][0], d), where[i][1])
    if not links:
        return []
    info = paper_table(paper, "info", ["doi"])
    own: dict[Any, str] = {}
    if "doi" in info.columns:
        for p, d in zip(info["paper_id"].tolist(), doi_clean(info["doi"].tolist()), strict=True):
            own.setdefault(p, "" if is_missing(d) else str(d).lower())
    # The keys of the ownership step, so that osf.io/5tbm9 also covers
    # doi.org/10.17605/osf.io/5tbm9. The module gives the known links of each paper.
    key = _datacite_key([d for _, d in links])
    known: set[Any]
    if isinstance(known_urls, pd.DataFrame):
        known = _paper_keys(known_urls, "repo_url")
    else:
        known = set(_datacite_key(known_urls))
    by_paper = isinstance(known_urls, pd.DataFrame)
    return [
        {"paper_id": p, "text_id": t, "doi": d}
        for ((p, d), t), k in zip(links.items(), key, strict=True)
        if ((p, k) if by_paper else k) not in known and own.get(p) != d
    ]


def _paper_keys(links: pd.DataFrame | None, column: str) -> set[Any]:
    """The (paper, :func:`_datacite_key`) pairs of a table of links."""
    if links is None or not len(links):
        return set()
    return set(zip(links["paper_id"].tolist(), _datacite_key(links[column].tolist()), strict=True))


_UNKNOWN_COLUMNS = {
    "paper_id": "string",
    "href": "string",
    "repo_type": "string",
    "doi": "string",
    "text_id": "Int64",
}


def unknown_doi_links(paper: Any, known_urls: Sequence[Any] | pd.DataFrame = ()) -> pd.DataFrame:
    """Port of ``R/repo-datacite.R::unknown_doi_links()``: deposits linked by a DOI with an unknown prefix.

    Checks the DOIs in the text and its links, except the paper's own DOI, known deposits and
    DOIs registered elsewhere (Crossref, say). When the registration agency is unknown, DataCite
    is asked all the same. Publications, and addresses outside the supported repositories and
    re3data, are left out. A failed lookup warns, and the other results are kept.

    *known_urls*: the addresses or DOIs already found, or a table with ``paper_id`` and
    ``repo_url`` for a paper list. Returns ``paper_id``, ``href`` (the address the DOI leads to),
    ``repo_type``, ``doi`` and ``text_id``.
    """
    return _unknown_doi_links(paper, known_urls, _warn)


def _unknown_doi_links(
    paper: Any, known_urls: Sequence[Any] | pd.DataFrame, report: _Problem
) -> pd.DataFrame:
    from metacheck.archives import repo_kind
    from metacheck.db import crossref

    none = _frame([], _UNKNOWN_COLUMNS)
    links = _unknown_doi_mentions(paper, known_urls)
    if not links:
        return none
    # doi.org answers up to 20 DOIs in one request
    ra = crossref.doi_ra(list(dict.fromkeys(r["doi"] for r in links)))
    todo = [
        str(d)
        for d, agency, exists in zip(ra["doi"], ra["ra"], ra["exists"], strict=True)
        if (is_missing(exists) or bool(exists)) and (is_missing(agency) or agency == "DataCite")
    ]
    if not todo:
        return none
    address: dict[str, str] = {}
    for rec in repo_kind._repo_doi_records(todo):
        if rec["in_datacite"] is None:
            papers = [r["paper_id"] for r in links if r["doi"] == rec["doi"]]
            _datacite_problem(report, papers, rec["doi"], "no usable response")
        elif (
            rec["in_datacite"] is True
            and repo_kind._publication_one(rec["resource_type"]) is not True
            and rec["url"] is not None
        ):
            address[rec["doi"]] = rec["url"]
    if not address:
        return none
    routed = _route_deposit_urls(list(address.values()), report)
    at = {a: (h, k) for a, h, k in routed.itertuples(index=False)}
    out: dict[tuple[Any, str], dict[str, Any]] = {}
    for r in links:
        hit = at.get(address.get(r["doi"], ""))
        if hit is not None:
            out.setdefault((r["paper_id"], hit[0]), {**r, "href": hit[0], "repo_type": hit[1]})
    return _frame(list(out.values()), _UNKNOWN_COLUMNS)


_RESOLVER_RX = re.compile(r"^https?://(dx[.])?doi[.]org/10[.]", re.IGNORECASE)
_ZENODO_DOI_RX = re.compile(r"^10[.]5281/zenodo[.][0-9]+$")


def _datacite_candidate(item: Any, doi: str) -> dict[str, Any] | None:
    """Port of ``.datacite_candidate()``: the deposit one DataCite record is, if it names *doi*.

    DataCite searches the identifiers of a whole record, so the direction and the DOI are checked
    on the *same* relation. A deposit that cites the paper ("Cites", "References") does not show
    that the paper uses the deposit. ``None`` when the record is no such deposit; an error when it
    cannot be read.
    """
    from metacheck.db.doi import doi_clean, doi_valid_format

    a = item["attributes"]
    kind = _text(field(a, "types", "resourceTypeGeneral"))
    dep = _text(item.get("id"))
    if kind is None or dep is None or not doi_valid_format(dep):
        raise ValueError("Missing resource type or invalid DOI.")
    dep = dep.lower()
    related = a.get("relatedIdentifiers")
    if kind not in ("Dataset", "Software") or dep == doi or not related:
        return None
    relations = []
    for r in related:
        ident = _text(r.get("relatedIdentifier"))
        target = doi_clean(ident)
        id_type = _text(r.get("relatedIdentifierType"))
        relations.append(
            {
                "target": None if is_missing(target) else str(target).lower(),
                "relation": _text(r.get("relationType")),
                "type": _text(r.get("resourceTypeGeneral")),
                "is_doi": id_type == "DOI"
                or (id_type == "URL" and bool(_RESOLVER_RX.search(ident or ""))),
            }
        )
    relations = [r for r in relations if r["is_doi"]]
    accepted = {"IsCitedBy", "IsReferencedBy", "IsSupplementTo"}
    # Some repositories mark a whole bibliography as supplements (10.24435/materialscloud:3k-4e).
    # A supplement to several articles does not by itself say whose deposit it is.
    articles = {
        r["target"]
        for r in relations
        if r["relation"] == "IsSupplementTo" and r["type"] == "JournalArticle"
    }
    if len(articles) > 1:
        accepted.discard("IsSupplementTo")
    hit = next(
        (r["relation"] for r in relations if r["target"] == doi and r["relation"] in accepted), None
    )
    if hit is None:
        return None
    titles = a.get("titles")
    # Zenodo registers a DOI for a deposit and one for each of its versions. They are one
    # deposit only where DataCite says so.
    zenodo = [
        r
        for r in relations
        if dep.startswith("10.5281/zenodo.") and _ZENODO_DOI_RX.search(str(r["target"] or ""))
    ]
    parent = {r["target"] for r in zenodo if r["relation"] == "IsVersionOf"}
    return {
        "doi": doi,
        "deposit_doi": dep,
        "landing": _text(a.get("url")),
        "title": _text(titles[0].get("title")) if titles else None,
        "resource_type": kind,
        "relation": hit,
        "concept": parent.pop() if len(parent) == 1 else dep,
        "versions": [r["target"] for r in zenodo if r["relation"] == "HasVersion"],
        "created": _text(a.get("created")) or "",
    }


_PAGE_SIZE = 100
_MAX_PAGES = 100


def _datacite_pages(papers_of: Mapping[str, Sequence[Any]], report: _Problem) -> list[Any]:
    """Port of ``.datacite_pages()``: the deposits that name each paper's DOI, over all pages.

    *papers_of*: the papers of each DOI. Each DOI is asked for once, and the DOIs with more pages
    are asked together for the next one. Numbered pages reach the first 10,000 records.
    """
    from metacheck import http
    from metacheck.db._utils import url_encode
    from metacheck.db.doi import _json_int

    pending = list(papers_of)
    rows: list[dict[str, Any]] = []
    page = 0
    while pending:
        page += 1
        queries = [
            url_encode(f'relatedIdentifiers.relatedIdentifier:"{d}"', reserved=True)
            for d in pending
        ]
        failed = None
        responses: Sequence[Any] = []
        try:
            responses = http.batch_query(
                [
                    f"https://api.datacite.org/dois?query={q}"
                    "&resource-type-id=dataset,software&disable-facets=true"
                    f"&page%5Bsize%5D={_PAGE_SIZE}&page%5Bnumber%5D={page}"
                    for q in queries
                ],
                msg=None,
            )
        except Exception as exc:
            failed = str(exc)
        more: list[str] = []
        for i, d in enumerate(pending):
            ids = papers_of[d]
            if failed is not None:
                _datacite_problem(report, ids, d, f"page {page} {failed}")
                continue
            resp = responses[i] if i < len(responses) else None
            if resp is None or resp.status_code != 200:
                why = "no response" if resp is None else f"HTTP {resp.status_code}"
                _datacite_problem(report, ids, d, f"page {page} {why}")
                continue
            try:
                body = http.resp_json(resp, check_type=False)
            except Exception:  # not JSON
                body = None
            data = body.get("data") if isinstance(body, dict) else None
            if not isinstance(body, dict) or not isinstance(data, list):
                _datacite_problem(report, ids, d, f"invalid response on page {page}")
                continue
            # A record that cannot be read does not take the good ones of this or an earlier
            # page with it, nor those of another paper.
            for item in data:
                try:
                    row = _datacite_candidate(item, d)
                except Exception:
                    _datacite_problem(report, ids, d, f"invalid record on page {page}")
                    continue
                if row is not None:
                    rows.append(row)
            meta, links = body.get("meta"), body.get("links")
            if not isinstance(meta, dict | list | None) or not isinstance(
                links, dict | list | None
            ):
                _datacite_problem(report, ids, d, f"invalid pagination on page {page}")
                continue
            total = _json_int(field(meta, "total"), 0) or 0
            again = (
                (_json_int(field(meta, "totalPages"), 0) or 0) > page
                or bool(_text(field(links, "next")))
                or total > page * _PAGE_SIZE
            )
            # DataCite can count a record and not send it. Without a further page to read, that
            # would look like a search that found nothing.
            short = not again and total > (page - 1) * _PAGE_SIZE + len(data)
            if short or (again and (page >= _MAX_PAGES or not data)):
                _datacite_problem(report, ids, d, f"incomplete results after page {page}")
                again = False
            if again:
                more.append(d)
        pending = more
    return rows


_RELATED_COLUMNS = {
    "paper_id": "string",
    "href": "string",
    "repo_type": "string",
    "deposit_doi": "string",
    "title": "string",
    "resource_type": "string",
    "relation": "string",
}


def datacite_related_deposits(paper: Any) -> pd.DataFrame:
    """Port of ``R/repo-datacite.R::datacite_related_deposits()``: deposits linked to a paper in DataCite.

    The datasets and software that name the paper's exact DOI with ``IsCitedBy``,
    ``IsReferencedBy`` or ``IsSupplementTo``. A supplement to several journal articles is
    ambiguous, and that relation is not used. Of the versions of one Zenodo deposit, the matching
    one registered last is kept. ``repo_check`` prefers a link in the paper over all versions found
    this way, and decides whose deposit each one is. Only supported repositories and those in
    re3data are given. A page that fails, or a result of over 10,000 records, warns, and what was
    read is kept.

    Returns ``paper_id``, ``href``, ``repo_type``, ``deposit_doi``, ``title``, ``resource_type``
    and ``relation``.
    """
    return _datacite_related(paper, None, _warn)


def _datacite_related(paper: Any, known: pd.DataFrame | None, report: _Problem) -> pd.DataFrame:
    """Port of ``.datacite_related()``: :func:`datacite_related_deposits` without the *known* links."""
    from metacheck.archives import repo_kind
    from metacheck.db.doi import doi_clean, doi_valid_format
    from metacheck.papers.tables import paper_id, paper_table

    none = _frame([], _RELATED_COLUMNS)
    info = paper_table(paper, "info", ["doi"])
    pids = info["paper_id"].tolist() if len(info) else []
    dois = doi_clean(info["doi"].tolist()) if "doi" in info.columns else [None] * len(pids)
    own = [
        (p, str(d).lower())
        for p, d in zip(pids, dois, strict=True)
        if not is_missing(d) and doi_valid_format(str(d))
    ]
    with_doi = {p for p, _ in own}
    missing = [p for p in paper_id(paper) if p not in with_doi]
    if missing:
        why = "No valid paper DOI for the reverse lookup."
        _datacite_problem(report, missing, None, why)
    if not own:
        return none
    papers_of: dict[str, list[Any]] = {}
    for p, d in own:
        papers_of.setdefault(d, []).append(p)
    found: dict[tuple[str, str], dict[str, Any]] = {}
    for row in _datacite_pages(papers_of, report):
        found.setdefault((row["doi"], row["deposit_doi"]), row)
    if not found:
        return none
    # Some finders ask for the DOI's record again; this answer holds it already.
    for row in found.values():
        if row["landing"]:
            repo_kind._DOI_CACHE[row["deposit_doi"]] = {
                "url": row["landing"],
                "resource_type": row["resource_type"],
                "in_datacite": True,
            }
        row["doi_url"] = f"https://doi.org/{row['deposit_doi']}"
    # the DOI where a finder knows it, else the landing page
    for address in ("doi_url", "landing"):
        left = [row for row in found.values() if "href" not in row and row[address]]
        routed = _route_deposit_urls([row[address] for row in left], report)
        at = {a: (h, k) for a, h, k in routed.itertuples(index=False)}
        for row in left:
            hit = at.get(row[address])
            if hit is not None:
                row["href"], row["repo_type"] = hit
    out = [
        {**row, "paper_id": p}
        for p, d in own
        for row in found.values()
        if row["doi"] == d and "href" in row
    ]
    # A version linked in the paper stands for all versions, also for a later one that names the
    # paper. Decided for each paper apart.
    seen = _paper_keys(known, "repo_url")
    linked = {
        (r["paper_id"], r["concept"])
        for r in out
        if any((r["paper_id"], k) in seen for k in (r["concept"], r["deposit_doi"], *r["versions"]))
    }
    out = [r for r in out if (r["paper_id"], r["concept"]) not in linked]
    # A matching version before the deposit's own DOI, which leads to the latest version. The
    # creation times are in UTC.
    out.sort(key=lambda r: (r["concept"] != r["deposit_doi"], r["created"]), reverse=True)
    kept: dict[tuple[Any, str], dict[str, Any]] = {}
    for r in out:
        kept.setdefault((r["paper_id"], r["concept"]), r)
    return _frame(list(kept.values()), _RELATED_COLUMNS)


_ERROR_COLUMNS = {"paper_id": "string", "doi": "string", "lookup": "string", "repo_error": "string"}


def _repo_lookup(
    paper: Any, known: pd.DataFrame, reverse: bool, skip_on_api_limit: bool
) -> tuple[pd.DataFrame | None, pd.DataFrame]:
    """Port of ``.repo_lookup()``: one of the two lookups, for ``repo_check``.

    Returns the links not in *known* (``None`` when the lookup failed as a whole) and the failures
    (``paper_id``, ``doi``, ``lookup``, ``repo_error``), apart from the repositories whose files
    could not be read: a failed lookup is no deposit, and does not count as one.
    """
    from metacheck import http
    from metacheck.papers.tables import paper_id

    errors: list[dict[str, Any]] = []
    lookup = "datacite_reverse" if reverse else "resolve_unknown_dois"

    def note(problem: DataciteLookupWarning) -> None:
        # a finder that failed concerns every paper
        errors.extend(
            {"paper_id": p, "doi": problem.doi, "lookup": lookup, "repo_error": str(problem)}
            for p in problem.paper_ids or paper_id(paper)
        )

    links: pd.DataFrame | None = None
    try:
        with http.skip_on_api_limit(http.skipping_api_limits() or skip_on_api_limit is True):
            links = (
                _datacite_related(paper, known, note)
                if reverse
                else _unknown_doi_links(paper, known, note)
            )
    except Exception as exc:
        _datacite_problem(note, paper_id(paper), None, str(exc))
    if links is not None and len(links):
        seen = _paper_keys(known, "repo_url")
        pids = links["paper_id"].tolist()
        keys = _datacite_key(links["href"].tolist())
        dois = _datacite_key(links["deposit_doi"].tolist()) if reverse else keys
        keep = []
        given: set[Any] = set()
        for p, k, d in zip(pids, keys, dois, strict=True):
            keep.append((p, k) not in given and not {(p, k), (p, d)} & seen)
            given.add((p, k))
        links = links[keep].reset_index(drop=True)
    return links, _frame(errors, _ERROR_COLUMNS)


def _repo_report_lookups(result: dict[str, Any], errors: pd.DataFrame | None) -> dict[str, Any]:
    """Port of ``.repo_report_lookups()``: add the failed lookups to ``repo_check``'s result.

    *errors* is ``None`` when neither lookup was asked for.
    """
    if errors is None:
        return result
    result["lookup_errors"] = errors
    if not len(errors):
        return result
    details = list(
        dict.fromkeys(
            f"{k} - {e}" for k, e in zip(errors["lookup"], errors["repo_error"], strict=True)
        )
    )
    report = result.get("report")
    if report is None:
        report = [result["summary_text"]]
    elif isinstance(report, str):
        report = [report]
    result["report"] = [
        *report,
        "#### Incomplete DataCite lookups",
        *(f"- {d}" for d in details),
    ]
    result["summary_text"] = "\n- ".join([result["summary_text"], *details])
    return result
