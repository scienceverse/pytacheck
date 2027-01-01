"""List All URLs: the links bibr extracted, plus URLs written as plain text."""

from __future__ import annotations

import re
from functools import cache
from importlib import resources
from typing import Any
from urllib.parse import urlsplit

import pandas as pd

from metacheck._r.frames import count
from metacheck.module import module

# what a URL's comparison key leaves out: the scheme, "www." and trailing punctuation
_SCHEME = re.compile(r"^(?:doi:|[a-z][a-z0-9+.-]*://)", re.IGNORECASE)
_TRAILING = ".,;:!?'\")]}>"
_INVISIBLE = re.compile(r"[\u00ad\u200b-\u200d\u2060\ufeff]+")
_WRAPPED_HOST = re.compile(r"\b(https?://[\w-]+)[\u00ad\u200b-\u200d\u2060\ufeff]+\s*$", re.I)
_SCRIPT_CONTEXT = re.compile(
    r"\b(?:scripts?|code|files?|python|perl|shell|programs?|software|github|workflows?|"
    r"functions?|commands?|pipelines?)\b",
    re.I,
)
_DOI_AS_HOST = re.compile(r"^(?:https?://)?(10\.\d{4,9}/\S+)$", re.I)
_DOUBLE_RESOLVER = re.compile(r"^https?://(?:dx\.)?doi\.org/(?=https?://)", re.I)
# a link's visible text that is a URL (a link to a local file stands for it)
_LOOKS_LIKE_URL = re.compile(
    r"^(?:https?://|doi:|www\.)|^[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}(?:/|$)", re.IGNORECASE
)
# the columns all_urls() adds to extract_urls()'s, last in its table
_ADDED = ["link_text", "url", "domain", "source"]


@cache
def _tlds() -> frozenset[str]:
    """The top-level domains a host name written without a scheme may end in."""
    raw = resources.files("metacheck.resources").joinpath("data/tlds.txt").read_text("utf-8")
    return frozenset(line.strip().lower() for line in raw.splitlines() if line.strip().isalnum())


def _strip_trailing(url: str) -> str:
    """*url* without trailing sentence punctuation; a closing bracket stays when it is paired."""
    while url and url[-1] in _TRAILING:
        last = url[-1]
        opening = {")": "(", "]": "[", "}": "{", ">": "<"}.get(last)
        if opening is not None and url.count(opening) >= url.count(last):
            break
        url = url[:-1]
    return url


def _cut(url: str) -> str:
    """*url* as written in the text: up to a closing bracket it did not open, without
    trailing punctuation (``https://osf.io/abc).foot_2`` is ``https://osf.io/abc``)."""
    depth = 0
    for i, ch in enumerate(url):
        if ch == "(":
            depth += 1
        elif ch == ")":
            if depth == 0:
                url = url[:i]
                break
            depth -= 1
    return _strip_trailing(url)


def _key(url: str) -> str:
    """A comparison key: no scheme, no ``www.``, no trailing slash or punctuation, lower case."""
    k = _SCHEME.sub("", _strip_trailing(url.strip())).lower()
    k = k.replace("\u2010", "-").replace("\u2011", "-")
    k = k.removeprefix("www.")
    # "doi:10.1234/x" and "https://doi.org/10.1234/x" are one address
    k = re.sub(r"^(?:dx\.)?doi\.org/(?=10\.)", "", k)
    return k.rstrip("/")


def _absolute(url: str) -> str:
    """*url* as a link: ``doi:`` as a doi.org link, ``https://`` added when there is no scheme."""
    url = _strip_trailing(url.strip()).replace("\u2010", "-").replace("\u2011", "-")
    if re.match(r"^(?:doi:|10\.\d{4,9}/)", url, re.IGNORECASE):
        return "https://doi.org/" + re.sub(r"^doi:\s*", "", url, flags=re.IGNORECASE)
    if re.match(r"^[a-z][a-z0-9+.-]*:", url, re.IGNORECASE) and "://" in url[:12]:
        return url
    if re.match(r"^(?:mailto|tel|urn|info):", url, re.IGNORECASE):
        return url
    return "https://" + url


def _domain(url: str) -> str | None:
    """The host of *url* (an absolute link), lower case, without ``www.``."""
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return None
    return host.removeprefix("www.") if host else None


def _is_bare_host(text: str) -> bool:
    """Whether a text match is a host name with nothing that marks it as a link."""
    lower = text.lower()
    return not (
        lower.startswith(("http://", "https://", "doi:", "www.")) or "/" in lower.rstrip("/")
    )


def _repair(text: str, sentence: str, at: int) -> str | None:
    """A text match as the URL it is, or ``None`` when it is code or a dotted name.

    A host name that starts with a letter the regular expression does not read
    (``naïve.org``) gets it back, as does a scheme it does not read (``ftp://``), and the match is cut at a closing bracket it did
    not open. A match with a scheme, ``doi:``, ``www.`` or a path is kept. A bare
    host name (``osf.io``, ``pwr.t.test``, ``is.na``) is kept only when it ends in a
    top-level domain, is not called as a function (``is.na(x)``) and is not the
    end of a path or DOI (``xyz.abc`` of ``doi:10.5555/xyz.abc``). A bare IPv4
    address is left out: in papers it is a version number (``1.9.12.31``).
    """
    before = sentence[:at] if at > 0 else ""
    after = sentence[at + len(text) :] if at >= 0 else ""
    # A discretionary break can leave the match inside a hostname. Only
    # restore the prefix when the text still carries both the scheme and
    # the invisible line-break marker.
    wrapped = _WRAPPED_HOST.search(before)
    if wrapped and not _SCHEME.match(text):
        text = wrapped[1] + text
        before = before[: wrapped.start()]
    if before and (before[-1].isalnum() or before[-1] in "_-\u2010\u2011"):
        start = len(before)
        while start > 0 and (before[start - 1].isalnum() or before[start - 1] in "_-.\u2010\u2011"):
            start -= 1
        text = before[start:] + text
        before = before[:start]
    scheme = re.search(r"\b[a-z][a-z0-9+.-]*://$", before, re.IGNORECASE)
    if scheme and not _SCHEME.match(text):  # a scheme the regular expression does not read (ftp)
        text = scheme.group(0) + text
        before = before[: scheme.start()]
    text = _cut(_INVISIBLE.sub("", text))
    text = re.sub(r"^doi:\s*(?=https?://(?:dx\.)?doi\.org/)", "", text, flags=re.I)
    if not before.strip():
        text = re.sub(r"^\d{1,3}(?=www\.)", "", text, flags=re.I)
    # A lost space after sentence punctuation can look like another TLD.
    base, dot, last = text.rpartition(".")
    if (
        dot
        and re.fullmatch(r"[A-Z][a-z]{2,}", last)
        and last.lower() not in _tlds()
        and base.rsplit(".", 1)[-1].lower() in _tlds()
        and "." in base
        and "/" not in _SCHEME.sub("", base)
    ):
        text = base
    # A slash in a DOI suffix does not make the suffix a second URL
    # (10.1234/OSF.IO/AB12). The reader already supplies the DOI itself.
    if not _SCHEME.match(text) and re.search(r"\b10\.\d{4,9}/[^\s]*$", before):
        return None
    if not _is_bare_host(text):
        return text
    host = text.rstrip("/").split(":", 1)[0]
    if "." not in host or ".." in host or re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", host):
        return None
    if (
        host.rsplit(".", 1)[-1].lower() not in _tlds()
        or "_" in host
        or host.lower() == "et.al"
        or host in {"B.Sc", "M.Sc", "D.Sc", "Co.Ltd"}
        or after.startswith("(")
        or re.match(r"\.?[-−]\d|\s*<\s*-|\s*=\s*\w+\$", after)
        or re.fullmatch(r"\d+[kmu]?[NWJ]\.(?:mm|cm|m|kg|s)", host)
        or (
            re.fullmatch(r"(?:[A-Z]\.)+[A-Z][a-zA-Z]*", host)
            and re.search(r"\b[A-Z]\.(?:[A-Z]\.|,)", before + " " + after)
        )
        or before.endswith("/")
        or re.search(r"@(?:[\w.-]+\.)?\s*$", before)
        or (
            host.lower().endswith((".py", ".pl", ".sh", ".md")) and _SCRIPT_CONTEXT.search(sentence)
        )
        or (
            host.lower().endswith(".zip")
            and re.search(r"\b(?:file|data)\s+\w+\s*:\s*$", before, re.I)
        )
    ):
        return None
    return text


def _link_target(href: str, link_text: Any, sentence: str = "") -> str | None:
    """The URL a link of bibr's ``url`` table points to, or ``None`` to leave it out.

    Line-wrap whitespace and a trailing period are removed, as bibr's own export
    does. An http(s) link needs a dot in its host (``http://pss`` is a cut-off
    URL). A link to a local file (a converter's temporary path) stands for its
    visible text when that text is a URL. E-mail links are left out, as e-mail
    addresses in the text are.
    """
    url = _INVISIBLE.sub("", "".join(href.split())).rstrip(".")
    # Some converters mechanically prepend http:// to a DOI or an email.
    # Keep a literal URL the authors printed, even if it is broken.
    if (doi := _DOI_AS_HOST.fullmatch(url)) and (not _SCHEME.match(url) or url not in sentence):
        return "https://doi.org/" + doi[1]
    if re.fullmatch(r"https?://[^/:@]+@[^/@]+/?", url, re.I):
        return None
    if url not in sentence:
        url = _DOUBLE_RESOLVER.sub("", url)
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme in ("http", "https", "ftp"):
        return url if "." in parts.netloc else None
    if scheme in ("mailto", "javascript", "data", "vbscript"):
        return None
    if not scheme and re.match(r"^www\.[^/]+\.[^/]+(?:/|$)", url, re.IGNORECASE):
        return _absolute(url)
    if scheme in ("", "file"):
        shown = "".join(link_text.split()) if isinstance(link_text, str) else ""
        return _absolute(shown) if shown and _LOOKS_LIKE_URL.match(shown) else None
    return url


def _table_link_rows(
    paper: Any, table_links: pd.DataFrame, sentences: pd.DataFrame
) -> pd.DataFrame:
    """Table-cell links (bibr 12.5+ ``url.table_id`` with ``text_id`` NA) in sentence-table shape."""
    from metacheck.papers.tables import paper_table

    if not len(table_links):
        return pd.DataFrame()
    out = pd.DataFrame(index=table_links.index)
    for col in sentences.columns:
        out[col] = pd.Series(pd.NA, index=table_links.index, dtype=sentences[col].dtype)
    out["paper_id"] = table_links["paper_id"].astype("string")
    out["text"] = table_links["url"].astype("string")
    out["section_type"] = pd.Series("table", index=table_links.index, dtype="string")

    tables = paper_table(paper, "table")
    if len(tables) and "table_id" in tables.columns:
        tcols = [
            c
            for c in ("paper_id", "table_id", "section_id", "page_number", "label")
            if c in tables.columns
        ]
        meta = table_links.loc[:, ["paper_id", "table_id"]].merge(
            tables.loc[:, tcols].drop_duplicates(["paper_id", "table_id"]),
            on=["paper_id", "table_id"],
            how="left",
        )
        meta.index = table_links.index
        if "section_id" in meta.columns and "section_id" in out.columns:
            out["section_id"] = meta["section_id"].astype(out["section_id"].dtype)
        if "page_number" in meta.columns and "page_number" in out.columns:
            out["page_number"] = meta["page_number"].astype(out["page_number"].dtype)
        if "label" in meta.columns and "header" in out.columns:
            out["header"] = meta["label"].astype("string")

        sections = paper_table(paper, "section")
        if (
            "section_id" in meta.columns
            and len(sections)
            and {"paper_id", "section_id"}.issubset(sections.columns)
        ):
            scols = [
                c
                for c in ("paper_id", "section_id", "header", "section_type")
                if c in sections.columns
            ]
            sec = meta.loc[:, ["paper_id", "section_id"]].merge(
                sections.loc[:, scols].drop_duplicates(["paper_id", "section_id"]),
                on=["paper_id", "section_id"],
                how="left",
            )
            sec.index = table_links.index
            if "header" in sec.columns and "header" in out.columns:
                out["header"] = sec["header"].astype("string").combine_first(out["header"])
            if "section_type" in sec.columns and "section_type" in out.columns:
                out["section_type"] = (
                    sec["section_type"].astype("string").combine_first(out["section_type"])
                )

    return out.assign(
        url=table_links["url"],
        link_text=table_links["link_text"],
        start=table_links["start"],
        source="link",
        from_table=table_links["table_id"],
    )


def _link_rows(
    paper: Any,
    sentences: pd.DataFrame,
    context: dict[tuple[Any, Any], Any],
    *,
    with_furniture: bool = False,
) -> pd.DataFrame:
    """Links on sentences and table cells, and optionally running headers and footers."""
    from metacheck.papers.tables import paper_table

    links = paper_table(paper, "url")
    if not len(links) or "href" not in links.columns:
        return pd.DataFrame()
    has_text = (
        links["text_id"].notna()
        if "text_id" in links.columns
        else pd.Series(False, index=links.index)
    )
    has_table = (
        links["table_id"].notna()
        if "table_id" in links.columns
        else pd.Series(False, index=links.index)
    )
    furniture = (
        (links["where"] == "furniture").fillna(False) & ~has_text & ~has_table
        if with_furniture and "where" in links.columns
        else pd.Series(False, index=links.index)
    )
    links = links.loc[links["href"].notna() & (has_text | has_table | furniture)]
    if not len(links):
        return pd.DataFrame()
    for col in ("link_text", "start", "end"):
        if col not in links.columns:
            links = links.assign(**{col: pd.Series(pd.NA, index=links.index, dtype="object")})
    url = [
        _link_target(
            str(r.href),
            r.link_text,
            str(context.get((r.paper_id, getattr(r, "text_id", None)), "")),
        )
        for r in links.itertuples(index=False)
    ]
    links = links.assign(url=pd.Series(url, index=links.index, dtype="object")).loc[
        [u is not None for u in url]
    ]
    if not len(links):
        return pd.DataFrame()

    parts: list[pd.DataFrame] = []
    text_mask = (
        links["text_id"].notna()
        if "text_id" in links.columns
        else pd.Series(False, index=links.index)
    )
    if text_mask.any() and len(sentences):
        keep = ["paper_id", "text_id", "url", "link_text", "start", "end"]
        rows = links.loc[text_mask, keep].merge(sentences, on=["paper_id", "text_id"], how="inner")
        if len(rows):
            rows = _whole_links(rows)
            parts.append(rows.assign(text=rows["url"], source="link"))

    if "table_id" in links.columns:
        table_mask = ~text_mask & links["table_id"].notna()
        if table_mask.any():
            parts.append(_table_link_rows(paper, links.loc[table_mask], sentences))

    if furniture.any():
        extra = links.loc[furniture.reindex(links.index), ["paper_id", "url", "link_text", "start"]]
        if len(extra):
            blank = sentences.iloc[:0].reindex(extra.index)
            parts.append(
                blank.assign(
                    paper_id=extra["paper_id"],
                    url=extra["url"],
                    link_text=extra["link_text"],
                    start=extra["start"],
                    text=extra["url"],
                    source="link",
                    section_type="furniture",
                )
            )
    if not parts:
        return pd.DataFrame()
    return parts[0] if len(parts) == 1 else pd.concat(parts, ignore_index=True)


def _whole_links(rows: pd.DataFrame) -> pd.DataFrame:
    """The links of *rows* (with their sentence's ``text``) made whole.

    A reader that finds the URLs in a PDF's text cuts one that a line break split
    before a hyphen into two links (``https://CRAN.R`` and
    ``https://-project.org/package=x`` of "https://CRAN.R -project.org/package=x"):
    a link whose address starts with a hyphen, right after another link with at
    most a space between them, is joined to it. Of two links found at the same
    place where one is the other with text glued after a closing bracket it did
    not open (``https://osf.io/abc).2``), the longer one is left out.
    """
    if not len(rows):
        return rows
    url = rows["url"].astype("object").tolist()
    start = [None if pd.isna(s) else int(s) for s in rows["start"]]
    end = [None if pd.isna(e) else int(e) for e in rows["end"]]
    where = list(zip(rows["paper_id"], rows["text_id"], strict=True))
    sentence = [s if isinstance(s, str) else "" for s in rows["text"].astype("object")]
    at = {(where[i], start[i], u) for i, u in enumerate(url) if start[i] is not None}
    drop: set[int] = set()
    for i, u in enumerate(url):
        scheme = _SCHEME.match(u)
        if start[i] is None or scheme is None:
            continue
        cut = scheme.group(0) + _cut(u[scheme.end() :])
        if cut != u and (where[i], start[i], cut) in at:
            drop.add(i)
    placed = [i for i in range(len(url)) if i not in drop and start[i] is not None]
    placed = [i for i in placed if end[i] is not None]
    placed.sort(key=lambda i: (str(where[i][0]), str(where[i][1]), start[i]))
    prev: int | None = None
    for i in placed:
        scheme = _SCHEME.match(url[i])
        piece = url[i][scheme.end() :] if scheme else url[i]
        if (
            prev is not None
            and where[prev] == where[i]
            and piece.startswith("-")
            and end[prev] <= start[i] <= end[prev] + 1  # type: ignore[operator]
            and not sentence[i][end[prev] : start[i]].strip()
        ):
            url[prev] = url[prev] + piece
            end[prev] = end[i]
            drop.add(i)
            continue
        prev = i
    rows = rows.assign(
        url=pd.Series(url, index=rows.index, dtype="object"),
        end=pd.Series(end, index=rows.index, dtype="Int64"),
    )
    return rows.iloc[[i for i in range(len(url)) if i not in drop]]


def _merge(links: pd.DataFrame, found: pd.DataFrame, positions: list[int]) -> pd.DataFrame:
    """bibr's links, and the text matches that are not one of them.

    At the same position in a sentence a text match is the same URL as a link
    when their keys are equal, or one starts with the other (a URL cut by a line break or a
    space), except that a bare host name (``AsPredicted.org``) is not the same
    URL as a link to a page on it. A link whose URL is printed takes the printed
    form as its ``text``; one printed longer than bibr read it (a line break
    inside the URL) also takes the longer URL.

    A URL found in a row of a table is compared with the links in the cells of
    that table too (``from_table``), which have no place of their own. The link
    that matches gets the place of the row, once: the same URL in another row
    is a link of its own.
    """
    keep: list[int] = []
    text = links["text"].astype("object").tolist()
    url = links["url"].astype("object").tolist()
    shown = links["link_text"].astype("object").tolist()
    starts = links["start"].tolist()
    ends: list[Any] = links["end"].tolist() if "end" in links.columns else [None] * len(links)
    by_sentence: dict[tuple[Any, Any], list[int]] = {}
    for i, (pid, tid) in enumerate(zip(links["paper_id"], links["text_id"], strict=True)):
        if not pd.isna(tid):
            by_sentence.setdefault((pid, tid), []).append(i)
    by_table: dict[tuple[Any, Any], list[int]] = {}
    if "from_table" in links.columns:
        for i, (pid, table) in enumerate(zip(links["paper_id"], links["from_table"], strict=True)):
            if not pd.isna(table):
                by_table.setdefault((pid, table), []).append(i)
    row_of: dict[int, int] = {}  # the link's place: the row of *found*
    for j, row in enumerate(found.itertuples(index=False)):
        written = str(row.text)
        k = _key(written)
        same = None
        table = getattr(row, "table_id", None)
        in_table = (
            by_table.get((row.paper_id, table), []) if by_table and not pd.isna(table) else []
        )
        for i in [*by_sentence.get((row.paper_id, row.text_id), []), *in_table]:
            if i in row_of:
                continue
            # Compare the occupied text, not the length of the destination.
            # A four-letter label can point at a long path also printed nearby.
            if positions[j] >= 0 and not pd.isna(starts[i]):
                start = int(starts[i])
                label = shown[i] if isinstance(shown[i], str) and shown[i] else url[i]
                end = int(ends[i]) if not pd.isna(ends[i]) else start + len(label)
                if positions[j] + len(written) <= start or positions[j] >= end:
                    continue
            lk = _key(url[i])
            if k == lk or (
                isinstance(shown[i], str)
                and k == _key(shown[i])
                and _LOOKS_LIKE_URL.match(shown[i])
            ):
                same = i
                break
            # A record and a file inside it can both occur in one sentence.
            # Use prefix matching only as a fallback at the same occurrence.
            if same is not None:
                continue
            if (
                k.startswith(lk)
                or (lk.startswith(k) and not _is_bare_host(written))
                or (k.startswith("-") and lk.endswith(k))  # the part after a joined line break
            ):
                same = i
        if same in in_table:
            row_of[same] = j
        if same is None:
            keep.append(j)
        elif (
            isinstance(shown[same], str)
            and shown[same]
            and (k != _key(url[same]) or k != _key(shown[same]))
        ):
            # A longer path under a labelled link (e.g. "Open Science Framework" ->
            # https://osf.io/ beside printed https://osf.io/abcde) is a separate URL,
            # unless the label itself is a prefix of the printed token (glued word).
            if k.startswith(_key(url[same]) + "/") and not k.startswith(_key(shown[same])):
                keep.append(j)
            continue
        elif len(k) > len(_key(url[same])):
            text[same] = written
            url[same] = _absolute(written)
        elif k == _key(url[same]):
            text[same] = written
    links = links.assign(
        text=pd.Series(text, index=links.index, dtype="string"),
        url=pd.Series(url, index=links.index, dtype="string"),
    )
    if row_of:
        links = links.reset_index(drop=True)
        for col in (set(found.columns) & set(links.columns)) - {"text", "source", *_ADDED}:
            values = links[col].astype("object").tolist()
            for i, j in row_of.items():
                values[i] = found[col].iloc[j]
            links[col] = pd.Series(values, dtype=found[col].dtype)
    extra = found.iloc[keep].assign(
        start=pd.array([positions[i] if positions[i] >= 0 else None for i in keep], dtype="Int64")
    )
    return pd.concat([x for x in (links, extra) if len(x)], ignore_index=True)


_LICENSE_NOTICE = re.compile(
    r"\b(?:to (?:view|see) a copy of (?:this|the) licen[cs]e"
    r"|(?:this|the) (?:article|work|paper) is (?:distributed|licen[cs]ed)"
    r"|open[ -]access article|distributed under the terms|licensee)\b",
    re.I,
)
_CITATION_NOTICE = re.compile(
    r"(?:citation\s*:|(?:(?:how to )?cite this (?:article|paper)|please cite as|originally published in"
    r"|the complete bibliographic information|when linking to this article)\b)",
    re.I,
)
_VERSION_HISTORY = re.compile(
    r"\b(?:reviewed preprint|preprint posted|sent for review|version of record"
    r"|editorial history of this (?:article|paper))\b",
    re.I,
)
_AUTHOR_SECTION = re.compile(
    r"^(?:author\s+)?orcid(?:s| i[dD]s?)?$|^(?:corresponding authors?|authors?"
    r"(?: affiliations?)?|correspondence(?: to)?)$",
    re.I,
)
_FIGURE_DOI = re.compile(r"(?:\.[gt]\d{3}|/(?:fig|table)-\d+)$")


def _publication_link(
    url: str, shown: Any, sentence: str, doi: str, kind: str, header: str
) -> bool:
    """Is this a publication credit or locator outside the article's main text?

    PDF layouts can put a publisher's citation instructions, licensing
    notice and figure permalinks in the same sections as the article.
    Preserve links on descriptive words, including self links to supplements.
    """
    key = _key(_absolute(url))
    if (
        re.match(r"^\s*(?:reviewed|edited|handled) by\s*:", sentence, re.I)
        and re.search(r"/(?:people|profiles?|editors?|reviewers?)/[^/]+", key)
        and isinstance(shown, str)
        and shown.strip()
        and _key(shown) != key
    ):
        return True
    if re.fullmatch(r"orcid\.org/\d{4}-\d{4}-\d{4}-\d{3}[\dx]", key):
        return bool(_AUTHOR_SECTION.fullmatch(header.strip().rstrip(":"))) or (
            kind == "footnote" and bool(re.search(r"\be-?mail\b|@", sentence, re.I))
        )
    match = re.match(r"^(?:dx\.)?doi\.org/(.+)$", key) or re.match(r"^(10\.\d{4,9}/.+)$", key)
    if match and _VERSION_HISTORY.search(header + " " + sentence):
        # A publication history may link dates to preprint versions, plus
        # separate DOIs for each reviewer report and the authors' replies.
        if isinstance(shown, str) and re.fullmatch(r"\d{1,2}\s+[A-Za-z]+\s+\d{4}", shown.strip()):
            return True
        if (
            doi
            and match[1].startswith(doi)
            and (match[1] == doi or re.match(r"\.\d+(?:\.|$)", match[1][len(doi) :]))
        ):
            return True
    if (
        isinstance(shown, str)
        and shown.strip()
        and _key(shown) != key
        and not re.search(r"^(?:https?://|www\.|(?:doi:\s*)?10\.\d{4,9}/)", shown, re.I)
    ):
        return False
    if key.startswith("creativecommons.org/"):
        return kind != "caption" and bool(_LICENSE_NOTICE.search(sentence))
    if re.search(r"/(?:reprints|[\w-]*permissions)\b", key):
        return bool(
            re.search(r"\breprints? and permissions?|article reuse guidelines", sentence, re.I)
        )
    if not match:
        return bool(
            _CITATION_NOTICE.match(sentence.lstrip())
            or re.search(r"\barticle reuse guidelines\b", sentence, re.I)
            or (doi and doi in sentence.casefold() and re.search(r"\bURL\s*:", sentence, re.I))
        )
    target = match[1]
    if not doi or not target.startswith(doi):
        return False
    suffix = target[len(doi) :]
    if suffix:
        return bool(_FIGURE_DOI.fullmatch(suffix))
    locator = re.sub(
        r"^(?:doi:\s*)?(?:https?://)?(?:(?:dx\.)?doi\.org/)?", "", sentence.strip(), flags=re.I
    )
    return locator.rstrip(" .").casefold() == target or bool(
        _CITATION_NOTICE.match(sentence.lstrip())
        or _CITATION_NOTICE.match(header.lstrip())
        or re.search(r"\bpublished (?:by|in|online)\b|©", sentence, re.I)
        or re.match(
            r"(?:first published|latest published|published, .*papers in press)\b",
            sentence.lstrip(),
            re.I,
        )
    )


def _article_rows(
    table: pd.DataFrame, paper: Any, context: dict[tuple[Any, Any], Any]
) -> pd.DataFrame:
    if not len(table):
        return table
    from metacheck.papers.tables import paper_table

    info = paper_table(paper, "info")
    dois = {
        row.paper_id: doi.strip().casefold()
        for row in info.itertuples(index=False)
        if isinstance(doi := getattr(row, "doi", None), str)
    }
    keep = [
        not _publication_link(
            str(row.text if pd.isna(row.url) else row.url),
            row.link_text,
            str(context.get((row.paper_id, row.text_id), "")),
            dois.get(row.paper_id, ""),
            str(getattr(row, "kind", "")),
            str(getattr(row, "header", "")),
        )
        for row in table.itertuples(index=False)
    ]
    return table.loc[keep].reset_index(drop=True)


@module(
    title="List All URLs",
    description="List all the URLs in the main text.",
    details="""
        Lists the links bibr extracted from the document (including links whose
        visible text is not the URL), and URLs written as plain text that are not
        links, found with a regular expression. Dotted names that are not URLs
        (`pwr.t.test`, `is.na(x)`) are left out. The default scope includes
        table cells and links on words, including supplementary files. The
        article scope omits author ORCID lists, reviewer and editor profiles,
        publication history, citation instructions, licensing notices and the
        article's own figure and table identifiers. The with_furniture scope
        also lists links in running headers and footers recorded by bibr.
    """,
    keywords=["general"],
    author=["Daniel Lakens <D.Lakens@tue.nl>"],
    params={
        "paper": "a paper object or paperlist object",
        "use_bibr": "whether to list the links bibr extracted too, and to leave out dotted names that are not URLs; without it the table is that of `extract_urls()`",
        "scope": "main (default), article (omit publication notices), or with_furniture (add running headers and footers)",
        "llm": "whether this check may use the language model (TRUE or FALSE); the default copies the global setting `llm_use()`. This check calls no model itself, so the value has no effect yet",
    },
)
def all_urls(
    paper: Any,
    scope: str = "main",
    use_bibr: bool = True,
    llm: bool | None = None,  # noqa: ARG001
) -> dict[str, Any]:
    """List every URL in the main text of *paper* (a paper or paper list).

    One row per URL, in document order: the links in bibr's ``url`` table
    (``source`` ``"link"``, with their ``link_text``), then the URLs written as
    plain text that are not links (``source`` ``"text"``, found by
    :func:`~metacheck.text.extract.extract_urls`, without dotted names whose
    last part is not a top-level domain or that are called as functions).
    ``text`` is the URL as written, ``url`` the link it stands for (``doi:``
    as a doi.org link, ``https://`` added when there is no scheme) and
    ``domain`` its host. The summary table counts the URLs per paper; the
    traffic light is ``"info"`` when any URL was found and ``"na"`` otherwise.
    """
    from metacheck.text.extract import extract_urls
    from metacheck.text.search import text_search

    if scope not in ("main", "article", "with_furniture"):
        raise ValueError("scope must be 'main', 'article' or 'with_furniture'")
    if not use_bibr:
        table = extract_urls(paper)
        return {
            "table": table,
            "summary_table": count(table, "paper_id", name="urls"),
            "na_replace": 0,
            "traffic_light": "info" if len(table) else "na",
        }
    sentences = text_search(paper)
    context = (
        sentences.drop_duplicates(["paper_id", "text_id"])
        .set_index(["paper_id", "text_id"])["text"]
        .to_dict()
    )
    found = extract_urls(paper)
    positions = []
    if len(found):
        # A domain can occur both inside a DOI and independently. Check
        # the context of this occurrence, even if a previous one was cut.
        cursor: dict[tuple[Any, Any], int] = {}
        repaired = []
        for row in found.itertuples(index=False):
            key = row.paper_id, row.text_id
            sentence, token = str(context.get(key, "")), str(row.text)
            at = sentence.find(token, cursor.get(key, 0))
            if at >= 0:
                cursor[key] = at + len(token)
            cleaned = _repair(token, sentence, at)
            repaired.append(cleaned)
            if cleaned is not None:
                positions.append(at)
        found = found.assign(text=pd.Series(repaired, index=found.index, dtype="string"))
        found = found.loc[[t is not None for t in repaired]].reset_index(drop=True)

    links = _link_rows(paper, sentences, context, with_furniture=scope == "with_furniture")
    found = found.assign(source="text")
    table = _merge(links, found, positions) if len(links) else found
    if "url" not in table.columns:
        table = table.assign(url=pd.Series(pd.NA, index=table.index, dtype="object"))
    if "link_text" not in table.columns:
        table = table.assign(link_text=pd.Series(pd.NA, index=table.index, dtype="object"))
    if "start" not in table.columns:
        table = table.assign(start=pd.Series(pd.NA, index=table.index, dtype="object"))
    if scope == "article":
        table = _article_rows(table, paper, context)

    # document order: paper, sentence, then where the URL starts in the sentence
    order = {pid: i for i, pid in enumerate(dict.fromkeys(sentences["paper_id"]))}

    def _at(r: Any) -> int:
        if not pd.isna(r.start):
            return int(r.start)
        if pd.isna(r.text_id):
            return 0
        s = str(context.get((r.paper_id, r.text_id), ""))
        at = s.find(str(r.link_text if isinstance(r.link_text, str) else r.text))
        return at if at >= 0 else len(s)

    table = table.assign(
        _p=[order.get(p, len(order)) for p in table["paper_id"]],
        _at=[_at(r) for r in table.itertuples(index=False)],
    )
    table = table.sort_values(["_p", "text_id", "_at"], kind="stable").reset_index(drop=True)
    urls = [
        _absolute(str(t)) if pd.isna(u) else str(u)
        for t, u in zip(table["text"], table["url"], strict=True)
    ]
    table = table.assign(
        text=table["text"].astype("string"),
        link_text=table["link_text"].astype("string"),
        url=pd.Series(urls, dtype="string"),
        domain=pd.Series([_domain(u) for u in urls], dtype="string"),
        source=table["source"].astype("string"),
    )
    columns = [c for c in found.columns if c not in _ADDED] + _ADDED
    table = table.loc[:, columns]

    from metacheck.report import scroll_table

    n_urls = len(table)
    summary_text = (
        "We found no URLs."
        if n_urls == 0
        else f"We found {n_urls} possible URL{'' if n_urls == 1 else 's'}."
    )
    return {
        "table": table,
        "summary_table": count(table, "paper_id", name="urls"),
        "na_replace": 0,
        "traffic_light": "info" if n_urls else "na",
        "summary_text": summary_text,
        "report": scroll_table(pd.DataFrame({"URL": table["url"]}), escape=True),
    }
