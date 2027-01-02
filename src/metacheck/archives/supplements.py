"""Supplementary files a publisher hosts with the article (port of ``R/publisher-supplements.R``).

A publisher's XML lists the article's supplementary files (the paper's ``supplement`` table,
bibr export schema 12.6): appendices, extra tables and figures, and sometimes the data and code.
They are not in a repository, but they are files the authors shared with the paper, so
repo_check lists them as one more place with files, and data_check and code_check read the ones
that can be downloaded.

The XML gives a file's name, seldom its web address. The address is the one the XML gives (PLOS
and Ubiquity give each file a DOI); else PubMed Central's copy, when the article is there; else
unknown (Wiley and SAGE refuse requests that do not come from a browser: these files are listed
with the page a reader can get them from, and not downloaded).
"""

from __future__ import annotations

import re
import urllib.parse
from collections.abc import Sequence
from typing import Any, cast

import pandas as pd

from metacheck._values import is_missing

__all__ = ["figure_files", "supplement_files", "supplement_links"]


def _s(x: Any) -> str | None:
    """One cell as text, ``None`` when missing."""
    if x is None or is_missing(x):
        return None
    if hasattr(x, "item"):
        x = x.item()
    if isinstance(x, float) and x.is_integer():
        return str(int(x))
    return str(x)


def _table(paper: Any, name: str) -> pd.DataFrame | None:
    from metacheck.papers.tables import paper_table

    try:
        return paper_table(paper, name)
    except Exception:
        return None


def supplement_links(paper: Any) -> pd.DataFrame:
    """Port of R/publisher-supplements.R::supplement_links(): find a paper's supplementary files.

    The papers whose publisher XML lists supplementary files; each gets one link, the
    article's DOI link, which stands for "the supplementary files the publisher hosts with
    this article". Returns a table with the columns ``paper_id`` and ``href``.
    """
    empty = pd.DataFrame(
        {"paper_id": pd.Series([], dtype="string"), "href": pd.Series([], dtype="string")}
    )
    supp = _table(paper, "supplement")
    if not isinstance(supp, pd.DataFrame) or not len(supp) or "paper_id" not in supp.columns:
        return empty
    info = _table(paper, "info")
    from metacheck.papers.tables import _paper_doi, as_paper_list

    ids = list(dict.fromkeys(_s(x) for x in supp["paper_id"].tolist()))
    doi_of: dict[str | None, str | None] = {}
    if isinstance(info, pd.DataFrame) and "doi" in info.columns:
        for pid, d in zip(info["paper_id"].tolist(), info["doi"].tolist(), strict=True):
            doi_of.setdefault(_s(pid), _s(d))
    # Fallback to info_match.doi when info.doi is absent
    try:
        papers: list[Any] = list(as_paper_list(paper))
    except (TypeError, ValueError):
        papers = []
    for p in papers:
        pid_s = _s(p.paper_id)
        if not doi_of.get(pid_s):
            fb = _paper_doi(p)
            if fb:
                doi_of[pid_s] = fb
    keep = [(i, doi_of.get(i)) for i in ids if doi_of.get(i)]
    return pd.DataFrame(
        {
            "paper_id": pd.Series([i for i, _ in keep], dtype="string"),
            "href": pd.Series([f"https://doi.org/{d}" for _, d in keep], dtype="string"),
        }
    )


def _url_encode_reserved(x: str) -> str:
    """``utils::URLencode(x, reserved = TRUE)``."""
    from metacheck.db._utils import url_encode

    return url_encode(x, reserved=True)


def _supplement_page(doi: str, file_name: Any) -> list[str]:
    """The page a reader can get a supplementary file from (``.supplement_page()``).

    Wiley and SAGE host supplementary files at an address made of the article's DOI and the
    file's name; for other publishers it is the article's own page. One page per file name.
    """
    names = [file_name] if isinstance(file_name, str) or file_name is None else list(file_name)
    files = [(_s(f) or "").rsplit("/", 1)[-1] for f in names]
    enc = [_url_encode_reserved(f) for f in files]
    if re.match(r"^10\.(1111|1002)/", doi):
        return [
            "https://onlinelibrary.wiley.com/action/downloadSupplement?doi="
            + _url_encode_reserved(doi)
            + "&file="
            + e
            for e in enc
        ]
    if re.match(r"^10\.1177/", doi):
        return [f"https://journals.sagepub.com/doi/suppl/{doi}/suppl_file/{e}" for e in enc]
    return [f"https://doi.org/{doi}"] * len(files)


def _supplement_resolve(url: str) -> dict[str, Any]:
    """A file's name and size, from the address its DOI or link leads to (``.supplement_resolve()``).

    Follows the redirects of a HEAD request with SSRF protection (every hop must be a public
    HTTP(S) address): the name is the one the server gives (Content-Disposition), else the last
    part of the final address.
    """
    from metacheck import http

    none: dict[str, Any] = {"file_name": None, "file_size": None}
    try:
        resp = http.safe_request("HEAD", url, follow_redirects=True)
        if resp is None or resp.status_code != 200:
            return none
        cd = resp.headers.get("Content-Disposition") or ""
        m = re.search(r"filename\*?=[^;]+", cd)
        name: str | None
        if m:
            name = re.sub(r"^filename\*?=(UTF-8'')?|[\"']", "", m.group(0))
        else:
            name = re.sub(r"[?#].*$", "", str(resp.url)).rsplit("/", 1)[-1]
        name = urllib.parse.unquote(name)
        if not re.search(r"\.[A-Za-z0-9]{1,6}$", name):
            name = None
        length = resp.headers.get("Content-Length")
        try:
            size = float(length) if length is not None else None
        except ValueError:
            size = None
        return {"file_name": name, "file_size": size}
    except http.UnsafeURLError:
        return {"file_name": None, "file_size": None, "unsafe": True}
    except Exception:
        return none


def _europepmc_supplements(doi: str, cache: bool = False) -> str | None:
    """The PubMed Central id of an article with supplementary files, from Europe PMC
    (``.europepmc_supplements()``); ``None`` when the article is not in PubMed Central, has
    no supplementary files there, or Europe PMC does not answer."""
    from metacheck import http
    from metacheck.archives.info_cache import _repo_info_cache_get, _repo_info_cache_put

    if cache:
        cached = _repo_info_cache_get("europepmc_supplements", doi)
        if isinstance(cached, dict) and "pmcid" in cached:
            return cast("str | None", cached["pmcid"])
    pmcid: str | None
    answered = True
    try:
        resp = http.request(
            "GET",
            "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
            params={"query": f'DOI:"{doi}"', "format": "json", "resultType": "core"},
        )
        # an error, also one with JSON, is no answer, so it is not kept as "no files"
        if resp is None or resp.status_code >= 400:
            raise ConnectionError(doi)
        hit = http.resp_json(resp)
        results = ((hit or {}).get("resultList") or {}).get("result") or []
        found = [
            r
            for r in results
            if isinstance(r, dict)
            and str(r.get("doi") or "").lower() == doi.lower()
            and r.get("pmcid") is not None
            and r.get("hasSuppl") == "Y"
        ]
        pmcid = str(found[0]["pmcid"]) if found else None
    except Exception:
        answered = False
        pmcid = None
    if answered and cache:
        _repo_info_cache_put("europepmc_supplements", doi, {"pmcid": pmcid})
    return pmcid


_SUPP_COLUMNS = {
    "paper_id": "string",
    "repo_url": "string",
    "file_name": "string",
    "file_path": "string",
    "file_url": "string",
    "file_size": "float64",
    "label": "string",
    "caption": "string",
    "source": "string",
    "page_url": "string",
    "holds": "string",
}


def _frame(rows: Sequence[dict[str, Any]], columns: dict[str, str]) -> pd.DataFrame:
    return pd.DataFrame(
        {
            c: pd.Series([r.get(c) for r in rows], dtype=t)
            if t != "float64"
            else pd.Series([r.get(c) for r in rows], dtype="float64")
            for c, t in columns.items()
        }
    )


def supplement_files(paper: Any, lookup: bool = True, cache: bool = False) -> pd.DataFrame:
    """Port of R/publisher-supplements.R::supplement_files(): list a paper's supplementary files.

    The supplementary files a paper's publisher XML lists, each with the web address it can be
    downloaded from, when there is one: the address the XML gives (a file's own DOI), or
    PubMed Central's copy when the article is in PubMed Central (Europe PMC's zip of the files,
    which stands for the files without an address; ``holds`` names them). Files of publishers
    that refuse automatic downloads (Wiley, SAGE) are listed without a download address, with
    the page they are on. *lookup*: ask the web (Europe PMC, and a file's DOI for its name and
    size); *cache*: keep Europe PMC's answers in the lasting cache.
    """
    from metacheck.fileinfo.types import ext_types

    links = supplement_links(paper)
    if not len(links):
        return _frame([], _SUPP_COLUMNS)
    supp = _table(paper, "supplement")
    info = _table(paper, "info")
    assert supp is not None and info is not None
    known_ext = ext_types()

    def has_ext(name: str | None) -> bool:
        return name is not None and "." in name and name.rsplit(".", 1)[-1].lower() in known_ext

    def col(df: pd.DataFrame, name: str, i: int) -> str | None:
        return _s(df[name].iloc[i]) if name in df.columns else None

    out_rows: list[dict[str, Any]] = []
    for pid, href in zip(links["paper_id"].tolist(), links["href"].tolist(), strict=True):
        s = supp[[_s(x) == pid for x in supp["paper_id"].tolist()]].reset_index(drop=True)
        irow = info[[_s(x) == pid for x in info["paper_id"].tolist()]].head(1)
        doi = re.sub(r"^https://doi.org/", "", href)
        names = [col(s, "file_name", j) for j in range(len(s))]
        pages = _supplement_page(doi, names)
        rows = [
            {
                "paper_id": pid,
                "repo_url": href,
                "file_name": names[j],
                "file_path": names[j],
                "file_url": None,
                "file_size": None,
                "label": col(s, "label", j),
                "caption": col(s, "caption", j),
                "source": None,
                "page_url": pages[j],
                "holds": None,
            }
            for j in range(len(s))
        ]
        # 1. the address the XML gives: a web address, or the file's own DOI
        from metacheck import http

        to_resolve: list[tuple[int, str]] = []
        for j, row in enumerate(rows):
            url, fdoi = col(s, "url", j), col(s, "doi", j)
            own = (
                url
                if url is not None and re.match(r"^https?://", url)
                else (f"https://doi.org/{fdoi}" if fdoi is not None else None)
            )
            if own is None:
                continue
            try:
                http.check_public_url(
                    own,
                    resolve=lookup and http._is_real_transport(own),
                )
            except http.UnsafeURLError:
                continue
            row["file_url"] = own
            row["source"] = "address in the XML"
            # a file's DOI does not tell its name ("journal.pone.0230416.s001")
            if not has_ext(row["file_name"]) and lookup:
                to_resolve.append((j, own))
        if to_resolve:
            from metacheck.archives._parallel import map_ordered

            resolved = map_ordered(_supplement_resolve, [u for _, u in to_resolve])
            for (j, _), r in zip(to_resolve, resolved, strict=True):
                if r.get("unsafe"):
                    rows[j]["file_url"] = None
                    rows[j]["source"] = None
                    continue
                if r["file_name"] is not None:
                    rows[j]["file_name"] = rows[j]["file_path"] = r["file_name"]
                rows[j]["file_size"] = r["file_size"]
        # 2. PubMed Central's copy, for the files without an address: Europe PMC gives an
        # article's supplementary files as one zip file, which replaces the files it holds
        todo = [j for j, row in enumerate(rows) if row["file_url"] is None]
        if todo:
            pmcid = col(irow, "pmcid", 0) if len(irow) else None
            if not pmcid and lookup:
                pmcid = _europepmc_supplements(doi, cache=cache)
            if pmcid:
                zip_name = f"{pmcid}_supplementary_files.zip"
                held = [rows[j]["file_name"] for j in todo if rows[j]["file_name"] is not None]
                zip_row = {
                    "paper_id": pid,
                    "repo_url": href,
                    "file_name": zip_name,
                    "file_path": zip_name,
                    "file_url": "https://www.ebi.ac.uk/europepmc/webservices/rest/"
                    f"{pmcid}/supplementaryFiles?includeInlineImage=false",
                    "file_size": None,
                    "label": None,
                    "caption": None,
                    "source": "Europe PMC",
                    "page_url": f"https://europepmc.org/article/PMC/{pmcid}",
                    "holds": "; ".join(held),
                }
                rows = [row for j, row in enumerate(rows) if j not in set(todo)] + [zip_row]
        for row in rows:
            if row["file_url"] is None:
                row["source"] = "no address for automatic download"
        out_rows.extend(rows)
    # a file the XML lists twice (in the text and in the back matter) is one file
    seen: set[tuple[Any, Any]] = set()
    kept = []
    for row in out_rows:
        if not row["file_name"]:
            continue
        key = (row["paper_id"], row["file_name"])
        if key in seen:
            continue
        seen.add(key)
        kept.append(row)
    return _frame(kept, _SUPP_COLUMNS)


def _supplement_copies(supp: pd.DataFrame, repo_files: Any, listed: Any = None) -> pd.DataFrame:
    """Mark the supplementary files that are also in one of the paper's repositories
    (``.supplement_copies()``).

    A supplementary file is a copy when a file of a repository of the same paper has the same
    name (upper and lower case alike) and, where both sizes are known, the same size. Europe
    PMC's zip of an article's supplementary files is a copy when every file the XML lists for
    it is. Returns *supp* (a copy) with the column ``copy_of``: the address of the repository
    that holds the same file, ``None`` when none does.
    """
    out = supp.copy()
    out["copy_of"] = pd.Series([None] * len(out), dtype="string", index=out.index)
    if not len(out) or not isinstance(repo_files, pd.DataFrame) or not len(repo_files):
        return out

    def key(x: Any) -> str | None:
        v = _s(x)
        return None if v is None else v.rsplit("/", 1)[-1].lower()

    r_paper = [_s(x) for x in repo_files["paper_id"].tolist()]
    r_key = [key(x) for x in repo_files["file_name"].tolist()]
    r_size = (
        [None if is_missing(x) else float(x) for x in repo_files["file_size"].tolist()]
        if "file_size" in repo_files.columns
        else [None] * len(repo_files)
    )
    r_url = [_s(x) for x in repo_files["repo_url"].tolist()]

    def same_file(paper: str | None, name: Any, size: Any) -> str | None:
        k = key(name)
        hits = [i for i in range(len(r_paper)) if r_paper[i] == paper and r_key[i] == k]
        if size is not None and not is_missing(size) and hits:
            hits = [i for i in hits if r_size[i] is None or r_size[i] == float(size)]
        return r_url[hits[0]] if hits else None

    has_listed = isinstance(listed, pd.DataFrame) and "holds" in listed.columns
    sizes = out["file_size"].tolist() if "file_size" in out.columns else [None] * len(out)
    copies: list[str | None] = []
    for j in range(len(out)):
        pid = _s(out["paper_id"].iloc[j])
        name = out["file_name"].iloc[j]
        c = same_file(pid, name, sizes[j])
        held: list[str] = []
        if has_listed:
            for lp, lf, lh in zip(
                listed["paper_id"].tolist(),
                listed["file_name"].tolist(),
                listed["holds"].tolist(),
                strict=True,
            ):
                if _s(lp) == pid and _s(lf) == _s(name) and _s(lh) is not None:
                    held.extend(str(lh).split("; "))
        if c is None and held:
            found = [same_file(pid, h, None) for h in held]
            if all(f is not None for f in found):
                c = found[0]
        copies.append(c)
    out["copy_of"] = pd.Series(copies, dtype="string", index=out.index)
    return out


_FIG_COLUMNS = {
    "paper_id": "string",
    "figure_id": "Int64",
    "file_name": "string",
    "file_url": "string",
    "label": "string",
    "caption": "string",
    "source": "string",
    "page_url": "string",
}


def figure_files(paper: Any, lookup: bool = True, cache: bool = False) -> pd.DataFrame:
    """Port of R/publisher-supplements.R::figure_files(): list the image files of a paper's figures.

    A figure in a publisher's XML names its image file (``paper.figure.image_file``), which the
    publisher hosts next to the article. Each is resolved as :func:`supplement_files` resolves a
    supplementary file: PubMed Central's copy when the article is there (Europe PMC is asked
    once per paper), else no address. Returns a row per figure that names an image file.
    """
    empty = _frame([], _FIG_COLUMNS)
    fig = _table(paper, "figure")
    if not isinstance(fig, pd.DataFrame) or not len(fig) or "image_file" not in fig.columns:
        return empty
    fig = fig[[bool(_s(x)) for x in fig["image_file"].tolist()]].reset_index(drop=True)
    if not len(fig):
        return empty
    info = _table(paper, "info")
    if not isinstance(info, pd.DataFrame) or "doi" not in info.columns:
        return empty
    doi_of: dict[str | None, str | None] = {}
    for pid, d in zip(info["paper_id"].tolist(), info["doi"].tolist(), strict=True):
        doi_of.setdefault(_s(pid), _s(d))
    pmcid_of: dict[str | None, str | None] = {}
    asked: set[str | None] = set()

    def col(name: str, j: int) -> Any:
        return fig[name].iloc[j] if name in fig.columns else None

    rows = []
    for j in range(len(fig)):
        pid = _s(col("paper_id", j))
        d = doi_of.get(pid)
        image = _s(col("image_file", j))
        fid = col("figure_id", j)
        row = {
            "paper_id": pid,
            "figure_id": None if is_missing(fid) else int(fid),
            "file_name": image,
            "file_url": None,
            "label": _s(col("label", j)),
            "caption": _s(col("caption", j)),
            "source": None,
            "page_url": _supplement_page(d, image)[0] if d is not None else None,
        }
        if not d:
            row["source"] = "no address for automatic download"
            rows.append(row)
            continue
        pmcid = pmcid_of.get(pid)
        if pmcid is None and lookup and pid not in asked:
            asked.add(pid)
            pmcid = _europepmc_supplements(d, cache=cache)
            pmcid_of[pid] = pmcid
        if pmcid:
            row["file_url"] = (
                f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pmcid}"
                "/supplementaryFiles?includeInlineImage=true"
            )
            row["source"] = "Europe PMC"
            row["page_url"] = f"https://europepmc.org/article/PMC/{pmcid}"
        else:
            row["source"] = "no address for automatic download"
        rows.append(row)
    seen: set[tuple[Any, Any, Any]] = set()
    kept = []
    for row in rows:
        k = (row["paper_id"], row["figure_id"], row["file_name"])
        if k not in seen:
            seen.add(k)
            kept.append(row)
    return _frame(kept, _FIG_COLUMNS)


def _supplement_report(supp: Any) -> dict[str, Any]:
    """repo_check's report on the supplementary files (``.supplement_report()``).

    Returns ``summary`` (one sentence, or ``None`` without files) and ``report`` (the report
    section, or ``None``).
    """
    from metacheck._r import plural
    from metacheck.report.blocks import scroll_table

    if not isinstance(supp, pd.DataFrame) or not len(supp):
        return {"summary": None, "report": None}
    n = len(supp)
    copy = [_s(x) is not None for x in supp["copy_of"].tolist()]
    paths = (
        [_s(x) for x in supp["file_path"].tolist()] if "file_path" in supp.columns else [None] * n
    )
    urls = [_s(x) for x in supp["file_url"].tolist()]
    no_address = [
        urls[i] is None and not copy[i] and not re.search(r"[.]zip/", paths[i] or "")
        for i in range(n)
    ]
    ftypes = [_s(x) or "other" for x in supp["file_type"].tolist()]
    from metacheck._r import r_sort_key

    counts: dict[str, int] = {}
    for t in ftypes:
        counts[t] = counts.get(t, 0) + 1
    types = ", ".join(f"{counts[t]} {t}" for t in sorted(counts, key=r_sort_key))
    n_copy, n_noaddr = sum(copy), sum(no_address)
    parts = [f"The publisher hosts {n} supplementary file{plural(n)} with the article ({types})."]
    if n_copy:
        verb = plural(n_copy, "is", "are")
        parts.append(
            f"{n_copy} of them {verb} also in a repository the paper links to, "
            f"and {verb} not checked a second time."
        )
    if n_noaddr:
        parts.append(
            f"{n_noaddr} could not be downloaded automatically: "
            "the publisher's website refuses automatic downloads."
        )
    pages = [_s(x) for x in supp["page_url"].tolist()]
    copies = [_s(x) for x in supp["copy_of"].tolist()]
    shown = pd.DataFrame(
        {
            "File": [
                p if pages[i] is None else f"<a href='{pages[i]}' target='_blank'>{p}</a>"
                for i, p in enumerate(p if p is not None else "NA" for p in paths)
            ],
            "Type": [_s(x) or "" for x in supp["file_type"].tolist()],
            "Status": [
                f"also in {copies[i]}"
                if copy[i]
                else (
                    "not downloaded: the publisher refuses automatic downloads"
                    if no_address[i]
                    else "checked"
                )
                for i in range(n)
            ],
        }
    )
    summary = " ".join(parts)
    return {
        "summary": summary,
        "report": [
            "#### Supplementary files hosted by the publisher",
            summary,
            "Files a publisher hosts get no DOI of their own and cannot be found or cited "
            "apart from the article. Data and code are easier to find and reuse in a "
            "repository such as Zenodo or the OSF.",
            scroll_table(shown, maxrows=10),
        ],
    }
