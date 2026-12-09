"""A description of every file of a downloaded repository, as an RO-Crate (port of
``R/repo-file-metadata.R``).

``repo_file_metadata()`` writes ``ro-crate-metadata.json`` (RO-Crate 1.3): every file with its
path, size, format, SHA-256 hash, where it can be got and what kind of file it is, and for a data
table its number of rows and its variables. The folder is read as ``report_repository()`` reads
one (repo_check, data_check and codebook_check on the folder), and the crate is the one
``FAIR_repo()`` writes (:mod:`metacheck.fair.rocrate`), for the folder as it is.
"""

from __future__ import annotations

import datetime as _dt
import os
import re
import time
from collections.abc import Mapping, Sequence
from typing import Any

import pandas as pd

from metacheck._values import is_missing
from metacheck.fair.rocrate import (
    _repo_metadata_id,
    _repo_metadata_tables,
    _rocrate_context,
    _rocrate_descriptor,
    _rocrate_paper,
    _rocrate_ref,
    _rocrate_references,
    _rocrate_study,
    _rocrate_table_fields,
    _rocrate_variables,
)

__all__ = ["repo_file_metadata"]


def _s(x: Any) -> str | None:
    if x is None or (not isinstance(x, list | tuple | dict) and is_missing(x)):
        return None
    return str(x)


def _message(*parts: Any) -> None:
    from metacheck.archives import _message as message

    message(*parts)


def _repo_metadata_run_checks(path: str) -> Any:
    """repo_check, data_check (describing the files only) and codebook_check on the folder
    *path*, as ``report_repository()`` runs them (``.repo_metadata_run_checks()``). ``None`` when
    the run stops."""
    from metacheck.papers.io import test_paper
    from metacheck.report.report import report_module_run

    args: dict[str, dict[str, Any]] = {
        "repo_check": {"local_path": path, "local_only": True},
        "data_check": {"local_only": True, "describe_only": True},
        "codebook_check": {"local_only": True},
    }
    try:
        return report_module_run(test_paper(), list(args), args=args)
    except Exception:
        return None


def _repo_metadata_roots(full: str) -> list[str]:
    """The folders of a cache folder the checks are run on, relative to it: the folder itself
    ("") and the unpacked contents of each downloaded archive
    (".archive_members/<name>.contents"), which repo_check does not look into
    (``.repo_metadata_roots()``)."""
    from metacheck._r import r_sort_key

    members = os.path.join(full, ".archive_members")
    inside: list[str] = []
    if os.path.isdir(members):
        inside = sorted(
            (d for d in os.listdir(members) if os.path.isdir(os.path.join(members, d))),
            key=r_sort_key,
        )
    return ["", *(f".archive_members/{d}" for d in inside if d.endswith(".contents"))]


def _repo_metadata_describe(full: str, root: str) -> dict[str, Any]:
    """What the checks say about the folder *root* of the repository folder *full*, with every
    path given from the top of the repository (``.repo_metadata_describe()``): ``known``
    (repo_check's file table), ``variables``, ``psychds``, ``rows`` and ``licence``."""
    from metacheck.fair.metadata import _mo_get, _mo_table

    ops = _repo_metadata_run_checks(os.path.join(full, root) if root else full)

    def top(path: str) -> str:
        return f"{root}/{path}" if root else path

    known = _mo_table(ops, "repo_check")
    known_df = None
    if isinstance(known, pd.DataFrame) and len(known):

        def kcol(name: str) -> list[Any]:
            return (
                [_s(v) for v in known[name].tolist()]
                if name in known.columns
                else [None] * len(known)
            )

        known_df = pd.DataFrame(
            {
                "path": [top(p) if p is not None else None for p in kcol("file_path")],
                "type": kcol("data_type"),
                "url": kcol("file_url"),
            }
        )
    described = _repo_metadata_tables(
        _mo_table(ops, "data_check"),
        _mo_get(ops, "data_check", "structure"),
        _mo_table(ops, "codebook_check"),
    )

    def at_top(vs: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for v in vs:
            v = dict(v)
            f = v.get("metacheck:sourceFile")
            if f is not None:
                v["metacheck:sourceFile"] = top(f)
            out.append(v)
        return out

    variables = at_top(described["variables"])
    psychds = at_top(getattr(described["variables"], "psychds", []) or [])
    rows = {top(k): v for k, v in described["rows"].items()}
    meta = _mo_get(ops, "repo_check", "repo_metadata")
    licence: list[str] = []
    if isinstance(meta, pd.DataFrame) and "license" in meta.columns:
        licence = [s for s in (_s(x) for x in meta["license"].tolist()) if s]
    return {
        "known": known_df,
        "variables": variables,
        "psychds": psychds,
        "rows": rows,
        "licence": licence,
    }


def _tidy(p: str) -> str:
    return re.sub(r"^/+", "", p.replace("\\", "/"))


def _web(x: str | None) -> str | None:
    return x if x is not None and re.match(r"^https?://", x) else None


def _repo_metadata_addresses(
    paths: Sequence[str], listing: Any = None, url: Any = None
) -> pd.DataFrame:
    """Where each file of a repository folder can be got (``.repo_metadata_addresses()``).

    ``file`` (the address of the file itself), ``repo`` (the address of its repository) and
    ``archive`` (for a file unpacked from a downloaded archive, that archive's address), each
    ``None`` when not known. *listing* is the table of files of the repositories (repo_check's
    table, or a platform's list of files); *url* the address of the repository when the folder
    holds one. A file is found in the listing by the place ``download_repo_files()`` stores it
    at (the folder of its repository and its path, or its path alone); a file from an archive by
    the folder its archive was unpacked in; any other file gets the repository whose folder it
    is in. An address that is not a web address is left out.
    """
    from metacheck.archives.download import _case_clash_rename, _repo_cache_rel

    n = len(paths)
    one = _s(url) if url is not None and not isinstance(url, list | tuple) else None
    if one == "":
        one = None
    out: dict[str, list[str | None]] = {
        "file": [None] * n,
        "repo": [one] * n,
        "archive": [None] * n,
    }

    def frame() -> pd.DataFrame:
        return pd.DataFrame({k: pd.Series(v, dtype="string") for k, v in out.items()})

    if not isinstance(listing, pd.DataFrame) or not len(listing) or not n:
        return frame()
    m = len(listing)

    def col(name: str) -> list[str | None]:
        return [_s(v) for v in listing[name].tolist()] if name in listing.columns else [None] * m

    def place(repo: str, rel: str, storage: str | None = None) -> str:
        return _tidy(str(_repo_cache_rel(repo, rel, storage)))

    repo = col("repo_url")
    for i, r in enumerate(repo):
        if r is not None and re.match(r"^[A-Za-z0-9-]+([.][A-Za-z0-9-]+)+/", r):
            repo[i] = "https://" + r
    repo = [_web(r) for r in repo]
    repo = [one if r is None else r for r in repo]
    fpath, fname = col("file_path"), col("file_name")
    rel = [fname[i] if fpath[i] is None else fpath[i] for i in range(m)]
    file_url = [_web(x) for x in col("file_url")]
    archive_url = [_web(x) for x in col("archive_url")]
    provider = col("provider")
    member = col("archive_member")
    paths = [_tidy(p) for p in paths]

    # a file of the listing, at the place it was downloaded to
    own = [rel[i] is not None and member[i] is None for i in range(m)]
    own_idx = [i for i in range(m) if own[i]]
    if own_idx:
        renamed = _case_clash_rename([repo[i] for i in own_idx], [rel[i] for i in own_idx])
        for i, r in zip(own_idx, renamed, strict=True):
            rel[i] = r
    in_repo = [
        place(r, f, pv) if o and r is not None and f is not None else None
        for o, r, f, pv in zip(own, repo, rel, provider, strict=True)
    ]
    first_in: dict[str, int] = {}
    for i, p in enumerate(in_repo):
        if p is not None:
            first_in.setdefault(p, i)
    first_rel: dict[str, int] = {}
    for i, (o, f) in enumerate(zip(own, rel, strict=True)):
        if o and f is not None:
            first_rel.setdefault(_tidy(f), i)
    at: list[int | None] = []
    for p in paths:
        a = first_in.get(p)
        if a is None:
            a = first_rel.get(p)
        at.append(a)
    for k, a in enumerate(at):
        if a is not None:
            out["file"][k] = file_url[a]
            out["repo"][k] = repo[a]

    # a file from an archive: the address of the archive it was unpacked from
    archives = list(dict.fromkeys(x for x in [*file_url, *archive_url] if x is not None))
    keys = [re.sub(r"[^A-Za-z0-9._-]+", "_", re.sub(r"^https?://", "", a)) for a in archives]
    for k, p in enumerate(paths):
        mt = re.search(r"(^|/)[.]archive_members/(.+?)[.]contents/", p)
        if mt and mt.group(2) in keys:
            out["archive"][k] = archives[keys.index(mt.group(2))]

    # any other file: the repository whose folder it is in
    repos = list(dict.fromkeys(r for r in repo if r is not None))
    folders = [os.path.dirname(place(r, "x")) for r in repos]
    for k, p in enumerate(paths):
        if at[k] is not None or "/" not in p:
            continue
        top = p.split("/", 1)[0]
        if top in folders:
            out["repo"][k] = repos[folders.index(top)]
    return frame()


def _has(x: Any) -> bool:
    return x is not None and not is_missing(x) and str(x) != ""


def _repo_metadata_write(
    output_dir: str,
    name: str,
    url: Any,
    files: pd.DataFrame,
    variables: Sequence[Mapping[str, Any]],
    rows: Mapping[str, float],
    licence: Sequence[str],
    paper: Any = None,
    funding: Mapping[str, Any] | None = None,
) -> str:
    """Write ``ro-crate-metadata.json`` into *output_dir* (``.repo_metadata_write()``).

    *files* has one row per file: ``path`` (from the top of the repository), ``size``,
    ``sha256``, ``type``, ``url``, ``stored`` and ``reason``, and may have ``repo`` and
    ``archive``. Returns the path of the file.
    """
    from metacheck import __version__
    from metacheck.fair.metadata import (
        _FAIR_repo_authors,
        _FAIR_repo_doi_url,
        _FAIR_repo_encoding_format,
        _FAIR_repo_info,
        _FAIR_repo_keywords,
        _FAIR_repo_unknown,
        _FAIR_repo_write_json,
    )

    vars_ = _rocrate_variables(variables)
    rows_of = {_repo_metadata_id(k): v for k, v in rows.items()}
    paths = [str(p) for p in files["path"].tolist()] if len(files) else []
    ids = _repo_metadata_id(paths)

    def fcol(c: str) -> list[Any]:
        if c not in files.columns:
            return [None] * len(files)
        return [None if is_missing(v) else v for v in files[c].tolist()]

    size, sha, furl, frepo, farch, ftype, stored, reason = (
        fcol(c) for c in ("size", "sha256", "url", "repo", "archive", "type", "stored", "reason")
    )
    file_entities = []
    for i, p in enumerate(paths):
        e: dict[str, Any] = {"@id": ids[i], "@type": "File", "name": os.path.basename(p)}
        enc = _FAIR_repo_encoding_format(p)
        if enc is not None:
            e["encodingFormat"] = enc
        if size[i] is not None:
            e["contentSize"] = str(int(size[i]))
        if sha[i] is not None:
            e["sha256"] = sha[i]
        if _has(furl[i]):
            e["contentUrl"] = furl[i]
        if _has(frepo[i]):
            e["url"] = frepo[i]
        if _has(farch[i]):
            e["metacheck:archiveUrl"] = farch[i]
        if ftype[i] is not None:
            e["metacheck:dataType"] = ftype[i]
        e.update(_rocrate_table_fields(ids[i], vars_, rows_of))
        if stored[i] is not None:
            e["metacheck:stored"] = bool(stored[i])
        if reason[i] is not None:
            e["metacheck:notStoredReason"] = reason[i]
        file_entities.append(e)

    # the paper, when there is one, and how the study was run, as FAIR_repo() writes them
    title = _FAIR_repo_info(paper, "title")
    doi_url = _FAIR_repo_doi_url(paper)
    pl = _rocrate_paper(
        _FAIR_repo_authors(paper),
        doi_url,
        title,
        funding,
        references=_rocrate_references(paper, doi_url),
    )
    pid = None
    if paper is not None:
        pid = getattr(paper, "id", None) or getattr(paper, "paper_id", None)
    study = _rocrate_study(None, pid)
    # the licence the repository states, else its LICENSE file at the top
    licence_file = [
        ids[i]
        for i, p in enumerate(paths)
        if "/" not in p and re.match(r"^LICEN[CS]E", os.path.basename(p), flags=re.IGNORECASE)
    ]
    licence = [x for x in licence if x]
    licence_field: Any
    if licence:
        licence_field = licence[0]
    elif licence_file:
        licence_field = {"@id": licence_file[0]}
    else:
        licence_field = _FAIR_repo_unknown

    url_s = _s(url) if url is not None else None
    root: dict[str, Any] = {
        "@id": "./",
        "@type": "Dataset",
        "name": title if title is not None else name,
        "description": f"The files of the repository {name}"
        + (f" ({url_s})" if url_s is not None else "")
        + f", as downloaded and described by metacheck {__version__}.",
    }
    kw = _FAIR_repo_keywords(_FAIR_repo_info(paper, "keywords"))
    if kw is not None:
        root["keywords"] = kw
    if pl["citation"] is not None:
        root["citation"] = pl["citation"]
    root["datePublished"] = _dt.date.today().strftime("%Y-%m-%d")
    root["author"] = pl["author"]
    root["license"] = licence_field
    if pl["funding"] is not None:
        root["funding"] = pl["funding"]
    if url_s is not None:
        root["url"] = url_s
    root["hasPart"] = _rocrate_ref(ids)
    if vars_["ids"]:
        root["variableMeasured"] = _rocrate_ref(vars_["ids"])
    about = [*study["about"], *_rocrate_ref([c["@id"] for c in pl["credit"]])]
    if about:
        root["about"] = about
    crate = {
        "@context": _rocrate_context(),
        "@graph": [
            _rocrate_descriptor(),
            root,
            *file_entities,
            *vars_["entities"],
            *pl["paper_entity"],
            *pl["grant"],
            *pl["funders"],
            *study["design"],
            *study["lifecycle"],
            *pl["credit"],
            *pl["author_entities"],
            *pl["contacts"],
            *pl["reference_entities"],
        ],
    }
    path = os.path.join(output_dir, "ro-crate-metadata.json")
    _FAIR_repo_write_json(crate, path)
    return path


def _repo_metadata_write_psychds(
    output_dir: str,
    name: str,
    psychds: Sequence[dict[str, Any]],
    paper: Any = None,
    own: str | None = None,
) -> str:
    """Write the variables as a Psych-DS ``dataset_description.json`` into *output_dir*
    (``.repo_metadata_write_psychds()``); the repository's own one at its top (*own*) is
    completed as ``FAIR_repo()`` completes it. Returns its path."""
    from metacheck import _json
    from metacheck.fair import metadata as fm

    title = fm._FAIR_repo_info(paper, "title")
    title = name if title is None else title
    desc = fm._FAIR_repo_dataset_description(paper, title, "", list(psychds))
    theirs = None
    if own is not None and os.path.isfile(own):
        try:
            with open(own, encoding="utf-8") as fh:
                theirs = _json.loads(fh.read())
        except Exception:
            theirs = None
    if isinstance(theirs, dict) and theirs:
        # imported here, not at the top, so that only a folder with its own description needs it
        from metacheck.fair.metadata import _FAIR_repo_merge_description

        desc = _FAIR_repo_merge_description(theirs, desc)
    path = os.path.join(output_dir, "dataset_description.json")
    fm._FAIR_repo_write_json(desc, path)
    return path


def _list_all_files(full: str) -> list[str]:
    """``list.files(full, recursive = TRUE, all.files = TRUE, no.. = TRUE)``: every file below
    *full*, hidden ones too, relative to it, in R's order."""
    from metacheck._r import r_sort_key

    out: list[str] = []
    for d, _dirs, names in os.walk(full):
        rel = os.path.relpath(d, full).replace(os.sep, "/")
        out.extend(f if rel == "." else f"{rel}/{f}" for f in names)
    return sorted(out, key=r_sort_key)


def _is_paper(x: Any) -> bool:
    from metacheck.papers.model import is_paper

    return is_paper(x)


def repo_file_metadata(
    repo_dir: str | os.PathLike[str],
    output_dir: str | os.PathLike[str],
    url: str | None = None,
    contents: pd.DataFrame | None = None,
    paper: Any = None,
    psychds: bool = False,
    quiet: bool = False,
    listing: pd.DataFrame | None = None,
) -> str:
    """Port of R/repo-file-metadata.R::repo_file_metadata(): describe the files of a repository.

    Writes ``ro-crate-metadata.json`` (RO-Crate 1.3) into *output_dir*: every file of the
    folder *repo_dir* with its path, size, format, SHA-256 hash, where it can be got and its
    class (data, code, ...), and for a data table its number of rows and its variables (type,
    level of measurement, value labels, missing-value codes, summary statistics, example values
    and the label a codebook gives it). The folder is read as ``report_repository()`` reads it
    (repo_check, data_check and codebook_check on the folder and on the unpacked contents of
    each downloaded archive in it), nothing is downloaded.

    *url*: the address the repository was downloaded from. *contents*: the list of contents
    :func:`repo_archive_pack` returned for the folder (each file is then marked as stored in
    the archive or not, with the reason, and its stored hash is used). *paper*: the paper the
    files belong to (its title, authors, citation, funding and references are added).
    *psychds*: also write the variables to a Psych-DS ``dataset_description.json``. *listing*:
    the table of files of the repositories the folder was downloaded from (``file_path`` and
    any of ``repo_url``, ``file_url`` and ``archive_url``), which gives each file its
    download address. Returns the path of the file written.
    """
    from metacheck.datacheck.files import data_classify_files
    from metacheck.repro.provenance import _sha256_file

    if not isinstance(repo_dir, str | os.PathLike) or not os.path.isdir(repo_dir):
        raise ValueError(f"`repo_dir` is not a folder: {repo_dir}")
    if paper is not None and not _is_paper(paper):
        raise TypeError("`paper` must be a single paper object (see read())")
    full = os.path.realpath(os.fspath(repo_dir)).replace(os.sep, "/")
    output_dir = os.fspath(output_dir)

    def step(what: str, fn: Any) -> Any:
        t0 = time.monotonic()
        out = fn()
        if not quiet:
            _message(f"{what}: {time.monotonic() - t0:.1f} s")
        return out

    found = [
        step(
            f"checks on {root if root else 'the folder'}",
            lambda root=root: _repo_metadata_describe(full, root),
        )
        for root in _repo_metadata_roots(full)
    ]

    def ccol(c: str, n: int) -> list[Any]:
        if isinstance(contents, pd.DataFrame) and c in contents.columns:
            return [None if is_missing(v) else v for v in contents[c].tolist()]
        return [None] * n

    has_contents = isinstance(contents, pd.DataFrame) and len(contents) > 0
    if has_contents:
        assert contents is not None
        n = len(contents)
        path = [str(p) for p in contents["path"].tolist()]
        size = ccol("size", n)
        sha = [_s(v) for v in ccol("sha256", n)]
        reasons = [_s(v) or "" for v in ccol("reason", n)]
        own = [
            not re.match(
                r"^(installed software|not for a repository|archive: its files|changed while)", r
            )
            for r in reasons
        ]
        need = [
            i
            for i in range(n)
            if sha[i] is None and own[i] and os.path.exists(os.path.join(full, path[i]))
        ]
        if need:
            hashed = step(
                "hashes of the files not stored",
                lambda: _sha256_file([os.path.join(full, path[i]) for i in need]),
            )
            for i, h in zip(need, hashed, strict=True):
                sha[i] = h
        ftype = [_s(v) for v in ccol("type", n)]
    else:
        path = _list_all_files(full)
        n = len(path)
        size = [os.path.getsize(os.path.join(full, p)) for p in path]
        sha = step("hashes", lambda: _sha256_file([os.path.join(full, p) for p in path]))
        ftype = [None] * n

    known_frames = [f["known"] for f in found if isinstance(f["known"], pd.DataFrame)]
    known = pd.concat(known_frames, ignore_index=True) if known_frames else None
    furl: list[str | None] = [None] * n
    if known is not None:
        first: dict[str, int] = {}
        for i, p in enumerate(known["path"].tolist()):
            if p is not None:
                first.setdefault(p, i)
        ktype, kurl = known["type"].tolist(), known["url"].tolist()
        for i, p in enumerate(path):
            a = first.get(p)
            if a is not None:
                if _s(ktype[a]) is not None:
                    ftype[i] = _s(ktype[a])
                furl[i] = _s(kurl[a])
    # where each file can be got: its own address, its repository's and its archive's
    where = _repo_metadata_addresses(path, listing, url)
    wfile = [_s(v) for v in where["file"].tolist()]
    furl = [wfile[i] if wfile[i] is not None else furl[i] for i in range(n)]
    no_type = [i for i in range(n) if ftype[i] is None]
    if no_type:
        classes = data_classify_files(
            [os.path.basename(path[i]) for i in no_type], file_path=[path[i] for i in no_type]
        )
        for i, c in zip(no_type, classes, strict=True):
            ftype[i] = c

    # whether a compact archive holds the file
    stored: list[Any] = [None] * n
    reason: list[str | None] = [None] * n
    if has_contents:
        keep = ccol("keep", n)
        form = ccol("form", n)
        stored = [bool(keep[i]) and form[i] != "unreadable" for i in range(n)]
        reason = [_s(v) for v in ccol("reason", n)]
    reason = [r if r else None for r in reason]

    files = pd.DataFrame(
        {
            "path": pd.Series(path, dtype="string"),
            "size": pd.Series(size, dtype="float64"),
            "sha256": pd.Series(sha, dtype="string"),
            "type": pd.Series(ftype, dtype="string"),
            "url": pd.Series(furl, dtype="string"),
            "repo": where["repo"],
            "archive": where["archive"],
            "stored": pd.Series(stored, dtype="boolean"),
            "reason": pd.Series(reason, dtype="string"),
        }
    )

    # the funding the paper states, as FAIR_repo() finds it
    funding = None
    if paper is not None:
        from metacheck.fair.metadata import _FAIR_repo_funding
        from metacheck.module import module_run

        try:
            fc = module_run(paper, "funding_check")
        except Exception:
            fc = None
        funding = _FAIR_repo_funding(paper, {"funding_check": fc})

    variables = [v for f in found for v in f["variables"]]
    rows: dict[str, float] = {}
    for f in found:
        rows.update(f["rows"])
    licence = [x for f in found for x in f["licence"]]
    os.makedirs(output_dir, exist_ok=True)
    out = _repo_metadata_write(
        output_dir,
        os.path.basename(full),
        url,
        files,
        variables,
        rows=rows,
        licence=licence,
        paper=paper,
        funding=funding,
    )
    if psychds:
        pd_path = _repo_metadata_write_psychds(
            output_dir,
            os.path.basename(full),
            [v for f in found for v in f["psychds"]],
            paper,
            own=os.path.join(full, "dataset_description.json"),
        )
        if not quiet:
            _message("Wrote the variables with Psych-DS's names to ", pd_path)
    if not quiet:
        _message(f"Described {n} files and {len(variables)} variables in {out}")
    return out
