"""GitLab.com projects (port of ``R/archive-gitlab.R``).

Only gitlab.com is recognised: a self-hosted GitLab instance cannot be told
apart from any institutional website by its URL. :func:`gitlab_links` finds
links in papers, :func:`gitlab_repo` checks a project exists, and
:func:`gitlab_tree_files` lists a project's files (following the paginated
tree endpoint), its licence and default branch, with file sizes filled in by
batched GraphQL ``repository.blobs(paths: [...])`` queries.

Every query string is built into the URL by hand (not added as parameters):
the project's ``namespace%2Fproject`` path segment must reach GitLab
percent-encoded exactly as written.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any

import pandas as pd

from metacheck._values import as_float, field, field_or_value, is_missing

__all__ = ["gitlab_links", "gitlab_pat", "gitlab_repo", "gitlab_tree_files"]

#: R: ``gitlab_regex`` in gitlab_links()
_GITLAB_REGEX = r"(?:https?://)?gitlab\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*"
#: GraphQL complexity budget: 94 paths is GitLab's limit, 90 leaves a margin
_BLOB_BATCH = 90


def gitlab_links(paper: Any) -> pd.DataFrame:
    """Port of R/archive-gitlab.R::gitlab_links(): GitLab.com links in papers.

    Hyperlinks to ``gitlab.com/namespace/project`` in the paper's ``url``
    table, plus bare ``owner/repo`` mentions within ten words of "gitlab" in
    sentences with no GitLab URL (and no ``gitlab.io``). Returns ``href``,
    ``text_id`` and ``paper_id``.
    """
    from metacheck.archives.github import _host_links

    return _host_links(
        paper, "gitlab", _GITLAB_REGEX, repo_of=_gitlab_repo_path, bare_filter=_gitlab_bare_filter
    )


def _gitlab_bare_filter(other: pd.DataFrame) -> pd.DataFrame:
    """As github_links() (#634): not "and/or", and not a name that is a number
    ("doi.org/10.5281", "488 nm/50 mW")."""
    from metacheck._r import grepl

    href = other["href"].tolist()
    keep = [
        not a and not b
        for a, b in zip(
            grepl(r"/[0-9.]+$", href),
            grepl(r"^(?i:and/or)$", href, perl=True),
            strict=True,
        )
    ]
    return other.loc[keep].reset_index(drop=True)


def gitlab_repo(repo: Any) -> Any:
    """Port of R/archive-gitlab.R::gitlab_repo(): the ``namespace/project`` path.

    Strips a leading ``gitlab.com/`` URL and a trailing ``.git``, keeps every
    remaining path segment (GitLab groups nest), and checks the project
    exists with a ``HEAD`` request. ``None`` when it does not. Several
    projects give a list aligned with the input.
    """
    from metacheck import http
    from metacheck.archives.github import _as_list, _is_vector, _perform

    if repo is None:
        return None
    if _is_vector(repo):
        items = _as_list(repo)
        if not items:
            return None
        if len(items) > 1:
            from metacheck.archives._parallel import map_ordered

            return map_ordered(gitlab_repo, items)
        repo = items[0]
    path = _gitlab_repo_path(repo)
    if path is None:
        return None

    resp = _perform("HEAD", f"https://gitlab.com/{path}")
    if resp.status_code != 200:
        # any status but 404 says nothing about the project (#974)
        reason = http.unread_reason(resp)
        if reason != "unfound":
            http.unread_warning(path, reason, "gitlab.com")
        return None
    return path


def _gitlab_repo_path(repo: Any) -> str | None:
    """The ``namespace/project`` path of a GitLab URL or bare mention, without a request.

    Port of R/archive-gitlab.R::.gitlab_repo_path(). :func:`gitlab_repo` adds a
    ``HEAD`` request to the gitlab.com page; the API's own 404 for the project
    gives the same answer. ``None`` when there is no valid path (single values
    only).
    """
    from metacheck._r import as_character, grepl, sub, trimws
    from metacheck.archives.github import _as_list, _is_vector

    if _is_vector(repo):
        items = _as_list(repo)
        if len(items) != 1:
            return None
        repo = items[0]
    if repo is None or is_missing(repo):
        return None

    # GitLab groups nest, so every path segment is kept (GitHub has exactly two)
    path = repo if isinstance(repo, str) else as_character(repo)
    path = sub(r"^(?:https?://)?(?:www\.)?gitlab\.com/", "", path, ignore_case=True, perl=True)
    path = sub(r"\.git/?$", "", path)
    path = sub("/+$", "", path)
    path = trimws(path)
    if not path or not grepl(r"^[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)+$", path):
        return None
    return str(path)


def _gitlab_project_id(path: str) -> str:
    """Port of R/archive-gitlab.R::.gitlab_project_id(): the URL-encoded project path."""
    from metacheck.archives.github import _url_encode

    return _url_encode(path, reserved=True)


def _gitlab_config(headers: dict[str, str] | None = None) -> dict[str, str]:
    """Port of R/archive-gitlab.R::.gitlab_config(): GitLab API request headers.

    metacheck's ``User-Agent``, plus ``PRIVATE-TOKEN`` when :func:`gitlab_pat`
    is set. R modifies an httr2 request; here the headers are returned.
    """
    out = dict(headers or {})
    out["User-Agent"] = "scienceverse/metacheck"
    from metacheck.archives.api_keys import key_use

    try:
        pat = key_use("gitlab", check=_gitlab_key_check)
    except Exception:
        pat = ""
    if pat:
        out["PRIVATE-TOKEN"] = pat
    return out


def _gitlab_key_check(key: str) -> bool | None:
    """A token GitLab refuses answers 401 even for a public project, such as GitLab's own
    (project 278964, gitlab-org/gitlab)."""
    from metacheck.archives.api_keys import key_check_request

    return key_check_request("https://gitlab.com/api/v4/projects/278964", {"PRIVATE-TOKEN": key})


def _gitlab_limit(resp: Any) -> str | None:
    """The message for a response refused because GitLab's limit was reached (recorded, see
    ``key_limit_reached``), or ``None`` for any other response (and for no response).

    GitLab answers 429 with the end of the limit in ``RateLimit-Reset`` (seconds since 1970)
    and the wait in ``Retry-After``.
    """
    import datetime as dt

    from metacheck._values import as_int
    from metacheck.archives.api_keys import key_limit_reached

    if resp is None or resp.status_code != 429:
        return None
    reset = as_int(resp.headers.get("ratelimit-reset"))
    wait = as_int(resp.headers.get("retry-after"))
    until: Any = None
    if reset is not None:
        until = dt.datetime.fromtimestamp(reset, dt.UTC)
    elif wait is not None:
        until = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=wait)
    return key_limit_reached("gitlab", until)


def gitlab_pat(pat: Any = None) -> Any:
    """Port of R/archive-gitlab.R::gitlab_pat(): set or get the GitLab API token.

    With no argument, returns the token (the ``metacheck.gitlab.pat`` option,
    else the ``GITLAB_PAT`` environment variable; ``""`` when unset). With a
    string, sets the option for the session and returns it. Optional for
    public projects (it only raises GitLab's rate limit).
    """
    return _gitlab_pat(pat)


def _gitlab_pat(pat: Any = None) -> Any:
    """Port of R/archive-gitlab.R::.gitlab_pat()."""
    from metacheck.utils import get_option, options

    opt = "metacheck.gitlab.pat"
    if pat is None:
        value = get_option(opt)
        return os.environ.get("GITLAB_PAT", "") if value is None else value
    if not isinstance(pat, str):
        # R accepts any character vector of length one
        from metacheck.archives.github import _as_list, _is_vector

        values = _as_list(pat) if _is_vector(pat) else []
        if len(values) == 1 and isinstance(values[0], str):
            pat = values[0]
    if not isinstance(pat, str):
        raise ValueError("Set gitlab_pat with a single string containing your GitLab token")
    options({opt: pat})
    return pat


def _unset() -> dict[str, Any]:
    return {
        "gated": True,
        "reason": "invalid or inaccessible GitLab repository",
        "files": None,
        "default_branch": None,
        "license": None,
    }


def gitlab_tree_files(repo: Any) -> dict[str, Any]:
    """Port of R/archive-gitlab.R::gitlab_tree_files(): a project's files, licence and branch.

    Returns a dict with ``gated`` (``True`` only when the project cannot be
    listed at all), ``reason``, ``files`` (``repo``, ``clean_repo``,
    ``name``, ``path``, ``download_url``, ``size``, ``type``; ``None`` when
    the tree could not be fetched), ``default_branch`` and ``license`` (the
    licence key GitLab detected, e.g. ``"mit"``). A project the API does not
    find (404) is reported as invalid or inaccessible; any other failed
    metadata request as GitLab's answer.
    """
    from metacheck import http
    from metacheck.archives.github import (
        _as_list,
        _body_json,
        _empty_or,
        _filter_blobs,
        _is_vector,
        _perform,
        _repo_links,
        _tree_files_table,
        _url_encode,
        _url_encode_paths,
    )

    # the path only: the metadata request below answers 404 for a project that
    # does not exist or cannot be seen, so no HEAD goes to gitlab.com first
    clean_repo = _gitlab_repo_path(repo)
    if clean_repo is None:
        if _is_vector(repo) and len(_as_list(repo)) > 1:
            # R: `!is.na(repo) && grepl(...)` on several addresses
            raise ValueError(f"'length = {len(_as_list(repo))}' in coercion to 'logical(1)'")
        # A single path segment ("gitlab.com/somegroup") is a user or group page, which lists
        # projects but names none of them (the same case as a GitHub account address, #485).
        item = _as_list(repo)[0] if _is_vector(repo) else repo
        out = _unset()
        if isinstance(item, str) and re.search(
            r"^(?:https?://)?(?:www\.)?gitlab\.com/[A-Za-z0-9_.-]+/?[.,;:)]*$",
            item.strip(),
            re.IGNORECASE,
        ):
            out["reason"] = "links to a GitLab user or group, not to a specific repository"
        return out
    proj_id = _gitlab_project_id(clean_repo)

    # 1. project metadata; license=true is needed for the licence object
    try:
        meta_resp = _perform(
            "GET",
            f"https://gitlab.com/api/v4/projects/{proj_id}?license=true",
            headers=_gitlab_config(),
        )
    except Exception:
        meta_resp = None
    limit = _gitlab_limit(meta_resp)
    if limit is not None:
        out = _unset()
        out["reason"] = limit
        return out
    if meta_resp is None or meta_resp.status_code != 200:
        # GitLab answers 404 for a project that does not exist or is private; anything else says
        # nothing about the project (#974)
        out = _unset()
        reason = http.unread_reason(meta_resp)
        if reason == "unreachable":
            out["reason"] = "GitLab did not answer"
        elif reason != "unfound":
            out["reason"] = f"GitLab answered {reason}"
        return out

    meta = _body_json(meta_resp)
    default_branch = field(meta, "default_branch")
    if default_branch is None:
        default_branch = "main"
    license_key = _empty_or(field_or_value(field(meta, "license"), "key"))

    # 2. the file tree, 100 entries a page
    entries: list[Any] = []
    page = 1
    while True:
        try:
            tree_resp = _perform(
                "GET",
                f"https://gitlab.com/api/v4/projects/{proj_id}/repository/tree"
                f"?recursive=true&per_page=100&page={page}",
                headers=_gitlab_config(),
            )
        except Exception:
            tree_resp = None
        # a listing that GitLab's limit stopped part way is not listed at all, rather than
        # listed with only its first pages
        limit = _gitlab_limit(tree_resp)
        if limit is not None:
            return {
                "gated": True,
                "reason": limit,
                "files": None,
                "default_branch": default_branch,
                "license": license_key,
            }
        if tree_resp is None or tree_resp.status_code != 200:
            # GitLab answers 404 for a project without files. No answer, any other status, or a
            # later page that fails says nothing about the files: not listed, rather than listed
            # in part or as empty
            failed = page > 1 or tree_resp is None or tree_resp.status_code != 404
            return {
                "gated": failed,
                "reason": "GitLab did not send the whole file list" if failed else None,
                "files": None,
                "default_branch": default_branch,
                "license": license_key,
            }
        page_entries = _body_json(tree_resp)
        if not page_entries:
            break
        # c(all_entries, page_entries): a JSON object adds its values
        entries.extend(
            page_entries.values()
            if isinstance(page_entries, dict)
            else page_entries
            if isinstance(page_entries, list)
            else [page_entries]
        )
        next_page = tree_resp.headers.get("x-next-page")
        if next_page is None or next_page == "":
            break
        page = int(float(next_page))

    blobs = _filter_blobs(entries)
    # Symbolic links (mode 120000) are left out of the files and returned as `links`, with
    # their targets, as in github_tree_files() (metacheck #700): a link's address serves the
    # path it points to, not the file's content.
    is_link = [field(x, "mode") == "120000" for x in blobs]
    link_paths = [_empty_or(field(x, "path"), "") for x, k in zip(blobs, is_link, strict=True) if k]
    blobs = [x for x, k in zip(blobs, is_link, strict=True) if not k]
    paths = [_empty_or(field(x, "path"), "") for x in blobs]
    raw_base = f"https://gitlab.com/{clean_repo}/-/raw/{_url_encode(default_branch)}/"
    # file sizes via batched GraphQL (the REST tree has none); no request without files
    sizes = _gitlab_blob_sizes(clean_repo, paths) if paths else pd.Series([], dtype="float64")
    size: list[float | None] = [None] * len(paths)
    if len(sizes) > 0:
        lookup: dict[Any, float] = {}
        for key, value in zip(sizes.index.tolist(), sizes.tolist(), strict=True):
            if key is not None and key not in lookup:
                lookup[key] = value
        # sizes[paths]: "" never matches a name in R
        size = [lookup.get(p) if p != "" else None for p in paths]
    files_df = _tree_files_table(repo, clean_repo, paths, raw_base=raw_base, size=size)

    links = None
    if link_paths:
        links = _repo_links(
            link_paths,
            all_paths=[_empty_or(field(x, "path"), "") for x in entries],
            raw_urls=[raw_base + p for p in _url_encode_paths(link_paths)],
        )
    return {
        "gated": False,
        "reason": None,
        "files": files_df,
        "default_branch": default_branch,
        "license": license_key,
        "links": links,
    }


def _graphql_body(clean_repo: str, batch: list[str]) -> bytes:
    """The JSON body httr2's ``req_body_json(list(query = ...))`` sends."""
    from metacheck._r import gsub

    quoted = ",".join(f'"{p}"' for p in gsub('"', r'\\"', batch))
    query = (
        f'query {{ project(fullPath: "{clean_repo}") {{ repository {{ '
        f"blobs(paths: [{quoted}]) {{ nodes {{ path size }} }} }} }} }}"
    )
    return json.dumps({"query": query}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _gitlab_blob_sizes(clean_repo: str, paths: list[str]) -> pd.Series:
    """Port of R/archive-gitlab.R::.gitlab_blob_sizes(): file sizes by path.

    One GraphQL ``repository.blobs(paths: [...])`` query per 90 paths (the
    query-complexity budget). Returns sizes indexed by path (R: a named
    numeric vector); failed batches contribute nothing.
    """
    from metacheck.archives.github import _empty_or

    if not paths:
        return pd.Series([], dtype="float64")
    keys: list[Any] = []
    values: list[float | None] = []
    for start in range(0, len(paths), _BLOB_BATCH):
        nodes = _blob_batch(clean_repo, paths[start : start + _BLOB_BATCH])
        for n in nodes:
            values.append(as_float(_empty_or(field(n, "size"))))
            keys.append(_empty_or(field(n, "path")))
    return pd.Series(values, index=keys, dtype="float64")


def _blob_batch(clean_repo: str, batch: list[str]) -> list[Any]:
    """One GraphQL ``blobs(paths:)`` query: its ``nodes``, or none when the request failed.

    A query over GitLab's complexity budget comes back HTTP 200 with
    ``errors`` and no data, which also gives no nodes.
    """
    from metacheck.archives.github import _body_json, _perform

    try:
        resp = _perform(
            "POST",
            "https://gitlab.com/api/graphql",
            content=_graphql_body(clean_repo, batch),
            headers=_gitlab_config({"Content-Type": "application/json"}),
        )
        if resp.status_code != 200:
            return []
        res = _body_json(resp)
    except Exception:
        return []
    nodes = field(res, "data", "project", "repository", "blobs", "nodes")
    if isinstance(nodes, dict):
        return list(nodes.values())
    return list(nodes) if isinstance(nodes, list) else []
