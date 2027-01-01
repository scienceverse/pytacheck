"""DataONE member nodes (port of ``R/archive-dataone.R``).

DataONE is a federation of independently run repositories ("member nodes")
that all run Metacat and expose the same REST API, each at its own base path.
Links are recognised against the verified hosts in :data:`DATAONE_HOSTS`
(by host name, or for bare DOIs by the host's DOI prefix), and
:func:`dataone_info` reads each dataset's EML metadata document from its own
member node.

This module also holds the small XML helpers (``xml2::read_xml()``,
``xml_find_first()``, ``xml_text()``) that the FSD port shares.
"""

from __future__ import annotations

import functools
import warnings
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, cast

import pandas as pd

from metacheck._r import regexec, sub, trimws
from metacheck._values import field, is_missing

if TYPE_CHECKING:
    from lxml import etree

__all__ = ["DATAONE_HOSTS", "dataone_info", "dataone_links"]

#: R ``.dataone_hosts()``: verified member nodes, in R's order (``doi_prefix``
#: ``None`` where the node has no DOI prefix of its own on record).
DATAONE_HOSTS: tuple[dict[str, str | None], ...] = (
    {"host": "arcticdata.io", "api_base": "/metacat/d1/mn/v2/", "doi_prefix": "10.18739"},
    {"host": "knb.ecoinformatics.org", "api_base": "/knb/d1/mn/v2/", "doi_prefix": "10.5063"},
    {"host": "metacat.tfri.gov.tw", "api_base": "/metacat/d1/mn/v2/", "doi_prefix": None},
    {"host": "smithsonian.dataone.org", "api_base": "/metacat/d1/mn/v2/", "doi_prefix": None},
    {"host": "data.piscoweb.org", "api_base": "/metacat/d1/mn/v2/", "doi_prefix": "10.6085"},
)


def _dataone_hosts() -> list[dict[str, str | None]]:
    """Port of R/archive-dataone.R::.dataone_hosts(): the verified member nodes.

    Each entry has ``host``, ``api_base`` (the node's REST API path) and
    ``doi_prefix`` (``None`` when unknown).
    """
    return [dict(h) for h in DATAONE_HOSTS]


def _escape_dots(x: str) -> str:
    """R ``gsub("\\\\.", "\\\\\\\\.", x)``: escape the dots of a host or DOI prefix."""
    return x.replace(".", r"\.")


@functools.cache
def _dataone_host_regex() -> str:
    """Port of R/archive-dataone.R::.dataone_host_regex(): any member node host, as a regex."""
    return "|".join(_escape_dots(str(h["host"])) for h in DATAONE_HOSTS)


@functools.cache
def _doi_regex() -> str:
    """The known DOI prefixes, as a regex alternation (R: ``doi_regex`` in dataone_links())."""
    return "|".join(_escape_dots(str(h["doi_prefix"])) for h in DATAONE_HOSTS if h["doi_prefix"])


def dataone_links(paper: Any) -> pd.DataFrame:
    """Port of R/archive-dataone.R::dataone_links(): DataONE links in papers.

    Hyperlinks from the paper's (or paper list's) ``url`` table naming a known
    member node or one of their DOI prefixes, plus bare mentions in the text
    (a member node's ``view/doi:...`` or ``#view/doi:...`` landing page, a DOI
    under a known prefix, or a legacy KNB docid such as ``knb.1404.1``).
    Trailing slashes are stripped and duplicate rows dropped;
    ``dataone_url``, ``dataone_host`` and ``dataone_pid`` columns are added.
    """
    from metacheck.archives.dataverse import _collect_links, _string_series, _url_rows

    host_regex = _dataone_host_regex()
    doi_regex = _doi_regex()
    found_href = _url_rows(paper, f"{host_regex}|{doi_regex}")
    # KNB's own landing pages use a "#view/doi:..." fragment; older KNB datasets
    # are cited by their Metacat docid alone ("knb.1404.1"), which is their PID
    bare_regex = (
        f"(?:https?://)?(?:{host_regex})/(?:#?view|catalog/view)/doi:[^\\s\"'<>)]+"
        f"|(?:https?://)?(?:doi\\.org/)?(?:{doi_regex})/[A-Za-z0-9._/-]+"
        f"|{_KNB_DOCID}"
    )
    literals = [f"{h['host']}/" for h in DATAONE_HOSTS]
    literals += [f"{h['doi_prefix']}/" for h in DATAONE_HOSTS if h["doi_prefix"]]
    # a docid has no "/": every candidate row holds one of the literals instead
    other = _scan_links(paper, bare_regex, [*literals, "knb."], anchor=None)
    links = _collect_links([found_href, other])
    urls = links["href"].tolist()
    links["dataone_url"] = links["href"]
    links["dataone_host"] = _string_series([_host_one(u) for u in urls])
    links["dataone_pid"] = _string_series([_pid_one(u) for u in urls])
    return links


#: a legacy KNB Metacat docid (scope.identifier.revision), matched on the literal
#: "knb." prefix only
_KNB_DOCID = r"\bknb\.[0-9]+\.[0-9]+\b"
#: a whole URL that is a KNB docid (case-sensitive, as in R)
_KNB_DOCID_ONLY = r"^knb\.[0-9]+\.[0-9]+$"


@functools.lru_cache(maxsize=64)
def _literal_scanner(lits: tuple[str, ...]) -> Any:
    from metacheck._scan import MultiScanner

    return MultiScanner(lits, ignore_case=True)


def _scan_links(
    paper: Any, pattern: str, literals: Sequence[str], anchor: str | None = "/"
) -> pd.DataFrame:
    """``text_search(paper, pattern, return = "match", perl = TRUE) |>
    select(href = text, any_of(c("text_id", "paper_id")))``, searching only candidate text.

    Every match of *pattern* (searched caselessly, as ``text_search()`` does)
    must contain *anchor* (a character with no case, e.g. ``"/"``) and one of
    the ASCII *literals*. Only the text rows that contain both are handed to
    the regex engine: the same result as searching every row, without running
    the pattern over every sentence of a corpus.
    """
    from metacheck._dtypes import STRING as _STRING_DTYPE
    from metacheck._dtypes import empty_frame
    from metacheck.archives.dataverse import _link_matches
    from metacheck.core.doc import Doc
    from metacheck.papers.model import Paper

    try:
        from metacheck.text.search import sentence_table, text_search
    except ImportError:  # pragma: no cover - search everything instead
        return _link_matches(paper, pattern)
    if isinstance(paper, str | pd.DataFrame):
        return _link_matches(paper, pattern)

    lits = tuple(dict.fromkeys(x.casefold() for x in literals))
    scanner = _literal_scanner(lits)

    # Fast path for a single Paper: scan Doc.text directly without copying the sentence frame.
    from metacheck._r.regex import fold
    from metacheck.text.table_text import with_table_lines

    if isinstance(paper, Paper):
        raw_text = paper._tables.get("text")
        if not (isinstance(raw_text, pd.DataFrame) and (raw_text.columns == "text").sum() > 1):
            doc = Doc.of(paper, tables=with_table_lines)
            if "text" not in doc.missing:
                texts = doc.text
                if anchor is not None:
                    cand = [i for i, t in enumerate(texts) if t is not None and anchor in t]
                    if cand:
                        if any((t := texts[i]) is not None and not t.isascii() for i in cand):
                            folded_map = [
                                t if (t is None or t.isascii()) else fold(t) for t in texts
                            ]
                            keep = scanner.row_hits(folded_map, cand)
                        else:
                            keep = scanner.row_hits(texts, cand)
                    else:
                        keep = []
                else:
                    if any(t is not None and not t.isascii() for t in texts):
                        folded_map = [t if (t is None or t.isascii()) else fold(t) for t in texts]
                        keep = scanner.row_hits(folded_map)
                    else:
                        keep = scanner.row_hits(texts)
                if not keep:
                    from metacheck._r.regex import detector

                    detector(pattern, True, True, False)
                    cols = [c for c in ("text_id", "paper_id") if c in doc.columns]
                    spec: list[tuple[str, Any]] = [("href", _STRING_DTYPE)]
                    for c in cols:
                        if c == "paper_id":
                            spec.append((c, _STRING_DTYPE))
                        elif doc._join is not None and doc._frame is None:
                            spec.append((c, doc._join.text.column(c).dtype))
                        else:
                            spec.append((c, doc.frame()[c].dtype))
                    return empty_frame(tuple(spec))
                found: pd.DataFrame = text_search(
                    doc.take(keep), pattern, return_="match", perl=True
                )
                sel_cols: list[str] = [
                    "text",
                    *(c for c in ("text_id", "paper_id") if c in found.columns),
                ]
                return found.loc[:, sel_cols].rename(columns={"text": "href"})

    frame, is_vector = sentence_table(paper, tables=True)
    if is_vector or "text" not in frame.columns:
        return _link_matches(paper, pattern)

    texts = frame["text"].tolist()
    if anchor is not None:
        cand = [i for i, t in enumerate(texts) if isinstance(t, str) and anchor in t]
        keep = scanner.row_hits(texts, cand) if cand else []
    else:
        cand = [i for i, t in enumerate(texts) if isinstance(t, str)]
        keep = scanner.row_hits(texts, cand) if cand else []
    if not keep:
        from metacheck._r.regex import detector

        detector(pattern, True, True, False)
        cols = [c for c in ("text_id", "paper_id") if c in frame.columns]
        data: dict[str, Any] = {"href": pd.Series([], dtype=_STRING_DTYPE)}
        for c in cols:
            data[c] = frame[c].iloc[0:0].reset_index(drop=True)
        return pd.DataFrame(data)
    found = text_search(frame.iloc[keep], pattern, return_="match", perl=True)
    sel_cols2: list[str] = ["text", *(c for c in ("text_id", "paper_id") if c in found.columns)]
    return found.loc[:, sel_cols2].rename(columns={"text": "href"})


def _clean_one(x: Any) -> str | None:
    """``trimws(as.character(x))``, ``None`` for ``NA`` or ``""``."""
    from metacheck._r import as_character

    if is_missing(x):
        return None
    s = trimws(x if isinstance(x, str) else as_character(x))
    return None if s is None or s == "" else s


def _host_one(url: Any) -> str | None:
    from metacheck._r import grepl

    u = _clean_one(url)
    if u is None:
        return None
    if grepl(_KNB_DOCID_ONLY, u, perl=True):
        return "knb.ecoinformatics.org"
    # each host's name, then its DOI prefix, in list order: a KNB landing page
    # citing a 10.18739 DOI goes to arcticdata.io, the member node that
    # registered the DOI and holds the dataset (U40 lists this; kept)
    for h in DATAONE_HOSTS:
        if str(h["host"]) in u:
            return str(h["host"])
        prefix = h["doi_prefix"]
        if prefix is not None and grepl(_escape_dots(prefix) + "/", u, perl=True):
            return str(h["host"])
    return None


def _map(x: Any, one: Any) -> Any:
    """R's ``length 0 -> character(0)``, ``length > 1 -> vapply()`` dispatch.

    A string (or other scalar) gives a scalar, a sequence gives a list.
    """
    from metacheck.archives.dataverse import _as_values

    vals, scalar = _as_values(x)
    out = [one(v) for v in vals]
    return out[0] if scalar else out


def _dataone_host(dataone_url: Any) -> Any:
    """Port of R/archive-dataone.R::.dataone_host(): the member node of each URL or DOI.

    A URL naming a known host, or containing a known host's DOI prefix, gives
    that host (hosts are tried in :data:`DATAONE_HOSTS` order, host name
    before prefix); a KNB docid (``knb.1404.1``) gives KNB; anything else
    ``None``.
    """
    return _map(dataone_url, _host_one)


# the marked form allows a slash in the suffix, as the bare form does (a
# PISCO PID such as doi:10.6085/AA/marine_ltm.20.1); metacheck's cannot (U40)
_PID_MARKED = r"doi:(10\.[0-9]+/[A-Za-z0-9._/-]+)"
_PID_BARE = r"(?:doi\.org/)?(10\.[0-9]+/[A-Za-z0-9._/-]+)$"


def _pid_one(url: Any) -> str | None:
    from metacheck._r import grepl

    u = _clean_one(url)
    if u is None:
        return None
    if grepl(_KNB_DOCID_ONLY, u, perl=True):
        return u  # a KNB docid is its own PID
    for pattern in (_PID_MARKED, _PID_BARE):
        groups = regexec(pattern, u, perl=True, ignore_case=True)
        if len(groups) >= 2:
            # a DOI does not end in "." or "/": sentence-final punctuation
            # caught in the link is dropped (metacheck keeps it: U40)
            pid = sub("[./]+$", "", str(groups[1]))
            return f"doi:{pid}"
    return None


def _dataone_pid(dataone_url: Any) -> Any:
    """Port of R/archive-dataone.R::.dataone_pid(): DataONE PIDs from URLs or DOIs.

    A KNB docid (``knb.1404.1``) is its own PID. A ``doi:10.xxx/...`` marker
    (as in a landing-page URL) is taken as is; otherwise a DOI at the end of
    the string (in both, the suffix may contain slashes; a trailing ``.`` is
    dropped). A DOI is given in DataONE's ``doi:<prefix>/<suffix>`` form;
    ``None`` where there is no PID.
    """
    return _map(dataone_url, _pid_one)


#: R: ``.dataone_info_cols`` (given, empty, when no record of a call could be read)
DATAONE_INFO_COLS: dict[str, str] = {
    "title": "character",
    "doi": "character",
    "publication_date": "character",
    "authors": "list",
    "license": "character",
    "files": "list",
}


def dataone_info(
    dataone_url: Any, id_col: int | str = 1, pb: Any = None, cache: bool = False
) -> pd.DataFrame:
    """Port of R/archive-dataone.R::dataone_info(): look up DataONE datasets.

    *dataone_url* is a URL/DOI, a sequence of them, or a table whose *id_col*
    (1-based position or name) holds them (e.g. from :func:`dataone_links`).
    Each dataset with a recognised member node and PID has its EML metadata
    fetched from that node (with *cache*, from the on-disk listing cache when
    possible); the input rows are returned with ``dataone_host``,
    ``dataone_pid`` and the dataset's ``title``, ``doi``,
    ``publication_date``, ``authors``, ``license`` and ``files`` (or
    ``error``) added.
    """
    from metacheck._r import bind_rows
    from metacheck.archives import _spinner, _tick
    from metacheck.archives.dataverse import _info_table, _string_series
    from metacheck.archives.info_cache import (
        _repo_info_cache_get,
        _repo_info_cache_put,
        _repo_info_ok,
    )
    from metacheck.utils import left_join

    with _spinner(pb, "DataONE Retrieve") as bar:
        table = _info_table(dataone_url, id_col, "dataone_url", ("dataone_host", "dataone_pid"))
        urls = table["dataone_url"].tolist()
        ids = pd.DataFrame(
            {
                "dataone_url": table["dataone_url"].to_numpy(),
                "dataone_host": _string_series([_host_one(u) for u in urls]),
                "dataone_pid": _string_series([_pid_one(u) for u in urls]),
            }
        )
        if all(isinstance(v, str) or is_missing(v) for v in urls):
            ids["dataone_url"] = ids["dataone_url"].astype("string")
        ids = ids.drop_duplicates()
        ids = ids[ids["dataone_url"].notna().to_numpy()].reset_index(drop=True)
        valid = ids[(ids["dataone_host"].notna() & ids["dataone_pid"].notna()).to_numpy()]
        # one request per dataset, joined to one info row per URL (metacheck
        # fetches a dataset once per URL and the join then repeats rows: U35)
        valid = valid.drop_duplicates(["dataone_host", "dataone_pid"])

        if len(valid) == 0:
            _tick(bar, "No valid DataONE links")
            return left_join(table, ids, by="dataone_url")

        # the hosts that are asked are checked, not dataone.org, which is none of them
        from metacheck.archives.download import _any_host_online

        hosts = [str(h) for h in valid["dataone_host"].tolist()]
        if not _any_host_online(hosts):
            raise ConnectionError(f"{', '.join(dict.fromkeys(hosts))} seems to be offline")

        nv = len(valid)
        _tick(bar, f"Starting DataONE retrieval for {nv} dataset{'' if nv == 1 else 's'}...")
        pairs = list(
            zip(valid["dataone_host"].tolist(), valid["dataone_pid"].tolist(), strict=True)
        )

        def _fetch_one(item: tuple[Any, Any]) -> Any:
            host, pid = item
            ckey = f"{host} {pid}"
            cached = _repo_info_cache_get("dataone", ckey) if cache is True else None
            if cached is not None:
                return cached
            got = _dataone_info(pid, host=host, pb=bar)
            if cache is True and _repo_info_ok(got):
                _repo_info_cache_put("dataone", ckey, got)
            return got

        if len(pairs) > 1:
            from metacheck.archives._parallel import map_ordered

            id_info = map_ordered(_fetch_one, pairs)
        else:
            id_info = [_fetch_one(item) for item in pairs]

        from metacheck.archives.info_cache import _info_same_columns

        # when no record was read, the columns of a read record, empty
        info = _info_same_columns(bind_rows(id_info), DATAONE_INFO_COLS)
        data = left_join(table, ids, by="dataone_url")
        data = left_join(data, info, by=["dataone_host", "dataone_pid"], suffix=("", ".dataone"))
        _tick(bar, "...DataONE retrieval complete!")
        return data


# ---------------------------------------------------------------------------
# XML helpers (xml2 idioms), shared with the FSD port
# ---------------------------------------------------------------------------


def _resp_body_string(resp: Any) -> str | None:
    """``httr2::resp_body_string(resp)``: the body as text.

    The body is read as ``readBin(body, character())`` does (up to the first
    NUL byte) and converted from the response's charset (UTF-8 when the
    ``Content-Type`` names none) with ``iconv()``: bytes that are not valid in
    that encoding give ``None`` (R's ``NA``). An empty body and an unknown
    charset are errors, as in R.
    """
    import codecs

    content: bytes = resp.content
    if not content:
        raise ValueError("Can't retrieve empty body.")
    content = content.split(b"\x00", 1)[0]
    encoding = resp.charset_encoding or "UTF-8"
    try:
        codec = codecs.lookup(encoding).name
    except LookupError:
        raise ValueError(f"unsupported conversion from '{encoding}' to 'UTF-8'") from None
    try:
        return content.decode(codec)
    except UnicodeDecodeError:
        return None


def _read_xml(text: str | None) -> etree._Element:
    """``xml2::read_xml(x)`` of a string (``read_xml.character()``); returns the root element.

    As in xml2, a string with markup is parsed as UTF-8 whatever its XML
    declaration says, blank nodes are dropped (``NOBLANKS``) and only a fatal
    libxml2 error fails (non-fatal ones, e.g. an undeclared namespace prefix,
    are warnings). ``NA`` is an error, and a string without ``<`` or ``>``
    is taken as a file path, which the callers never have: an error too.
    """
    from metacheck.io.xml import read_xml

    if text is None:
        raise ValueError("`x` must be a single string, not a character `NA`.")
    if "<" not in text and ">" not in text:
        raise FileNotFoundError(f"'{text}' does not exist in current working directory.")
    return read_xml(text).getroot()


def _local_name(node: etree._Element) -> str:
    """``xml2::xml_name()`` of an element: its name without namespace.

    An element whose prefix was never declared keeps its qualified name
    (``"eml:eml"``), as libxml2 stores it.
    """
    tag = node.tag
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[1] if tag.startswith("{") else tag


def _find_first(node: etree._Element, xpath: str) -> etree._Element | None:
    """``xml2::xml_find_first()``: the first matching element (``None``: R's ``xml_missing``)."""
    hits = node.xpath(xpath)
    return cast("etree._Element", hits[0]) if isinstance(hits, list) and hits else None


def _xml_text(node: etree._Element | None) -> str | None:
    """``xml2::xml_text()``: an element's string value (``None`` for a missing node)."""
    if node is None:
        return None
    return str(node.xpath("string()"))


def _text_of(node: etree._Element, xpath: str) -> str | None:
    """``xml_text(xml_find_first(node, xpath))``."""
    return _xml_text(_find_first(node, xpath))


def _local(name: str) -> str:
    """An XPath step matching any element with local name *name* (R: ``*[local-name()=...]``)."""
    return f".//*[local-name()='{name}']"


def _as_numeric_quiet(x: str | None) -> float:
    """``suppressWarnings(as.numeric(x))`` of a string (``NaN`` for ``NA``)."""
    import math

    from metacheck.archives.dataverse import _as_numeric

    if x is None:
        return math.nan
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return _as_numeric(x)


def _dataone_object_size(host: str, api_base: str, pid: str) -> float:
    """Port of R/archive-dataone.R::.dataone_object_size(): one object's size in bytes.

    The ``Content-Length`` of a ``HEAD`` request to the member node's
    ``<api_base>object/<pid>``; ``NaN`` (R's ``NA``) when the request fails,
    the status is not 200 or the header is missing or not a number.
    """
    import math

    from metacheck import http
    from metacheck.archives.dataverse import _url_encode_reserved

    url = f"https://{host}{api_base}object/{_url_encode_reserved(pid)}"
    try:
        resp = http.request("HEAD", url, max_tries=1)
    except Exception:
        return math.nan
    if resp is None or resp.status_code != 200:
        return math.nan
    return _as_numeric_quiet(resp.headers.get("Content-Length"))


def _dataone_package_sizes(host: str, api_base: str, pid: str) -> dict[str, float]:
    """Port of R/archive-dataone.R::.dataone_package_sizes(): sizes of a package's objects.

    One query to the member node's Solr index for every object the metadata
    document *pid* documents
    (``<api_base>query/solr/?q=isDocumentedBy:"<pid>"&fl=id,fileName,size``),
    instead of one ``HEAD`` request per file. Returns ``{object id: size}``,
    empty when the node has no Solr endpoint or the query fails (one try,
    30 s at most: some nodes refuse the connection or take seconds).
    """
    from metacheck import http
    from metacheck.archives.dataverse import _as_numeric, _elements, _url_encode_reserved

    query = 'isDocumentedBy:"' + pid.replace('"', '\\"') + '"'
    url = (
        f"https://{host}{api_base}query/solr/?q={_url_encode_reserved(query)}"
        "&fl=id,fileName,size&rows=1000&wt=json"
    )
    try:
        resp = http.request(
            "GET", url, headers={"Accept": "application/json"}, max_tries=1, timeout=30
        )
        rec = None if resp is None or resp.status_code != 200 else http.resp_json(resp)
    except Exception:
        rec = None
    sizes: dict[str, float] = {}
    for doc in _elements(field(rec, "response", "docs")):
        doc_id = field(doc, "id")
        if isinstance(doc_id, str | int | float) and not isinstance(doc_id, bool):
            size = field(doc, "size")
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                sizes[str(doc_id)] = _as_numeric(size) if size is not None else float("nan")
    return sizes


def _dataone_info(pid: Any, host: Any, pb: Any = None) -> pd.DataFrame:
    """Port of R/archive-dataone.R::.dataone_info(): one dataset from one member node.

    Fetches ``<api_base>object/<pid>`` (the dataset's science metadata) and
    parses it as EML. Returns a one-row table: ``dataone_host``,
    ``dataone_pid`` and either ``error`` (``"unknown_host"``, ``"unfound"``
    with a warning, or ``"unsupported_metadata_format"`` for anything that is
    not an EML document) or ``title``, ``doi``, ``publication_date``,
    ``authors``, ``license`` and ``files``: one record (``key``, ``size``,
    ``pid``) per data entity (``dataTable``, ``otherEntity``,
    ``spatialVector``, ``spatialRaster``), read from its first
    ``<physical>``; for an entity without one, the ``entityName``, the PID its
    ``urn-uuid-`` id stands for and its size, from one Solr query for the
    whole package (:func:`_dataone_package_sizes`), else from a ``HEAD``
    request per file (:func:`_dataone_object_size`).
    """
    import math

    from metacheck import http
    from metacheck.archives import _spinner, _tick
    from metacheck.archives.dataverse import (
        _cell,
        _list_cell,
        _paste,
        _query,
        _url_encode_reserved,
    )

    with _spinner(pb) as bar:
        _tick(bar, f"* Retrieving info from DataONE {_paste(host)} ({_paste(pid)})...")
        obj: dict[str, pd.Series] = {"dataone_host": _cell(host), "dataone_pid": _cell(pid)}

        api_base = None
        for h in DATAONE_HOSTS:
            if isinstance(host, str) and h["host"] == host:
                api_base = h["api_base"]
        if api_base is None:
            obj["error"] = _cell("unknown_host")
            return pd.DataFrame(obj)

        epid = _url_encode_reserved(_paste(pid))
        obj_url = f"https://{host}{api_base}object/{epid}"
        resp = _query(obj_url, lambda spec: spec)
        if resp is None or resp.status_code != 200:
            reason = http.unread_reason(resp)
            http.unread_warning(_paste(pid), reason, _paste(host))
            obj["error"] = _cell(reason)
            return pd.DataFrame(obj)

        # R: body <- tryCatch(resp_body_string(resp), error = NULL);
        #    doc <- tryCatch(read_xml(body %||% ""), error = NULL)
        try:
            body: str | None = _resp_body_string(resp)
        except Exception:
            body = ""
        try:
            doc = _read_xml(body)
        except Exception:
            doc = None
        if doc is None or _local_name(doc) != "eml":
            obj["error"] = _cell("unsupported_metadata_format")
            return pd.DataFrame(obj)

        title = _text_of(doc, _local("title"))
        authors = [
            _creator_name(cr) for cr in cast("list[etree._Element]", doc.xpath(_local("creator")))
        ]
        pub_date = _text_of(doc, _local("pubDate"))
        license_ = _text_of(doc, _local("intellectualRights"))

        files: list[dict[str, Any]] = []
        unsized: list[tuple[int, str]] = []  # files without <physical> that have a PID
        entities = cast(
            "list[etree._Element]",
            doc.xpath(
                ".//*[local-name()='dataTable' or local-name()='otherEntity' or "
                "local-name()='spatialVector' or local-name()='spatialRaster']"
            ),
        )
        for e in entities:
            p = _find_first(e, _local("physical"))
            if p is not None:
                name = _text_of(p, _local("objectName"))
                size = _text_of(p, _local("size"))
                url = _text_of(p, _local("url"))
                file_pid = None if url is None else sub("^.*/", "", url)
                files.append(
                    {
                        "key": name,
                        "size": _as_numeric_quiet(size),
                        "pid": file_pid if file_pid else None,
                    }
                )
                continue
            # an entity without <physical> (a bare name/type pair, as some KNB
            # records list): its "urn-uuid-<uuid>" id is the object's PID, and
            # its size is looked up below; any other id is not a PID
            raw_id = e.get("id")
            pid_ = (
                sub("^urn-uuid-", "urn:uuid:", raw_id)
                if raw_id is not None and raw_id.startswith("urn-uuid-")
                else None
            )
            files.append({"key": _text_of(e, _local("entityName")), "size": math.nan, "pid": pid_})
            if pid_ is not None:
                unsized.append((len(files) - 1, pid_))

        # the sizes the metadata does not give: one Solr query for the whole
        # package (metacheck 0.3.3; one HEAD request per file before), and a
        # HEAD request for a file the query did not answer for
        if unsized:
            sizes = _dataone_package_sizes(str(host), str(api_base), _paste(pid))
            for j, file_pid in unsized:
                bytes_ = sizes.get(file_pid, math.nan)
                if math.isnan(bytes_):
                    bytes_ = _dataone_object_size(str(host), str(api_base), file_pid)
                files[j]["size"] = bytes_

        obj["title"] = _cell(title)
        obj["doi"] = _cell(pid)
        obj["publication_date"] = _cell(pub_date)
        obj["authors"] = _list_cell(authors)
        obj["license"] = _cell(license_)
        obj["files"] = _list_cell(files)
        return pd.DataFrame(obj)


def _creator_name(creator: etree._Element) -> str | None:
    """One EML ``<creator>``: the given name and surname, else the organisation.

    A missing name part is left out (metacheck pastes R's ``NA`` in, giving
    ``"NA Smith"``, and ``"NA NA"`` for an organisation: U40).
    """
    given = _text_of(creator, _local("givenName"))
    surname = _text_of(creator, _local("surName"))
    org = _text_of(creator, _local("organizationName"))
    parts = [trimws(x) for x in (given, surname) if x is not None]
    full = " ".join(str(x) for x in parts if x)
    if full:
        return full
    org = None if org is None else trimws(org)
    return str(org) if org else None
