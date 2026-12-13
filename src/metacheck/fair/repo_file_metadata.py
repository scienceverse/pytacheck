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

from metacheck._r.base import as_character, r_round, signif
from metacheck._values import as_float, is_missing, is_true
from metacheck.fair.rocrate import (
    _repo_metadata_id,
    _repo_metadata_tables,
    _rocrate_context,
    _rocrate_descriptor,
    _rocrate_paper,
    _rocrate_ref,
    _rocrate_references,
    _rocrate_scales,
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


def _repo_metadata_run_checks(path: str, paper: Any = None, scales: bool = False) -> Any:
    """repo_check, data_check (describing the files only) and codebook_check on the folder
    *path*, as ``report_repository()`` runs them (``.repo_metadata_run_checks()``). ``None`` when
    the run stops."""
    from metacheck.papers.io import test_paper
    from metacheck.report.report import report_module_run

    use_scales = is_true(scales)
    args: dict[str, dict[str, Any]] = {
        "repo_check": {"local_path": path, "local_only": True},
        "data_check": {"local_only": True, "describe_only": True},
        "codebook_check": {"local_only": True, "extract_scales": use_scales},
    }
    target_paper = (paper if paper is not None else test_paper()) if use_scales else test_paper()
    try:
        return report_module_run(target_paper, list(args), args=args)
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


def _repo_metadata_describe(
    full: str, root: str, paper: Any = None, scales: bool = False
) -> dict[str, Any]:
    """What the checks say about the folder *root* of the repository folder *full*, with every
    path given from the top of the repository (``.repo_metadata_describe()``): ``known``
    (repo_check's file table), ``variables``, ``psychds``, ``rows``, ``licence``, ``scales``,
    and ``unassigned``."""
    from metacheck.fair.metadata import _mo_get, _mo_table

    ops = _repo_metadata_run_checks(os.path.join(full, root) if root else full, paper, scales)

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
    if is_true(scales):
        sc = _repo_metadata_scales(
            _mo_get(ops, "codebook_check", "scales_osd"),
            _mo_table(ops, "data_check"),
            _mo_get(ops, "data_check", "structure"),
            _mo_table(ops, "codebook_check"),
        )
    else:
        sc = {"scales": [], "unassigned": {}}
    sc_scales = [{**s, "file": top(str(s["file"]))} for s in sc["scales"]]
    sc_unassigned = {top(k): v for k, v in sc["unassigned"].items()}
    return {
        "known": known_df,
        "variables": variables,
        "psychds": psychds,
        "rows": rows,
        "licence": licence,
        "scales": sc_scales,
        "unassigned": sc_unassigned,
    }


def _repo_metadata_grim(
    items: Sequence[str],
    cols: pd.DataFrame,
    lik: Any,  # noqa: ARG001 - matches R signature
    evidence: Sequence[Mapping[str, Any]] | None,
) -> dict[str, Any]:
    """What a GRIM test of a scale's mean scores needs (``.repo_metadata_grim()``)."""
    whole: bool | None = None
    if (
        isinstance(cols, pd.DataFrame)
        and len(cols) > 0
        and "whole" in cols.columns
        and "column_name" in cols.columns
    ):
        cname_pos: dict[str, int] = {}
        for idx, cn in enumerate(cols["column_name"].tolist()):
            s = _s(cn)
            if s is not None:
                cname_pos.setdefault(s, idx)
        w_vals = [
            cols["whole"].iat[pos] if (pos := cname_pos.get(it)) is not None else None
            for it in items
        ]
        if w_vals and all(not is_missing(v) for v in w_vals):
            whole = all(bool(v) for v in w_vals)

    how: list[str] = []
    for e in evidence or ():
        if not isinstance(e, Mapping) or e.get("kind") == "reliability":
            continue
        t = str(e.get("text") or "").lower()
        if re.search(r"mean|average|avg", t):
            how.append("mean")
        elif re.search(r"sum|total", t):
            how.append("sum")
    how_uniq = list(dict.fromkeys(how))
    if len(how_uniq) == 1:
        scoring = how_uniq[0]
    elif len(how_uniq) > 1:
        scoring = "mean or sum"
    else:
        scoring = "unknown"

    k = len(items)
    step: float | None = None
    if whole is True and scoring == "sum":
        step = 1.0
    elif whole is True and scoring == "mean" and k > 0:
        step = 1.0 / k
    testable = (
        "no"
        if whole is False
        else ("yes" if whole is True and scoring in ("mean", "sum") else "unknown")
    )
    out: dict[str, Any] = {}
    if whole is not None:
        out["items_whole"] = whole
    out["scoring"] = scoring
    if step is not None:
        out["score_step"] = float(r_round(step, 6))
    out["testable"] = testable
    return out


def _repo_metadata_same_data(
    scales: Sequence[Mapping[str, Any]], cols: pd.DataFrame
) -> list[dict[str, Any]]:
    """Collapse scale records found in exact copies of a data file (``.repo_metadata_same_data()``)."""
    copies = [dict(s) for s in scales]
    if len(copies) < 2:
        for s in copies:
            s.pop(".source", None)
        return copies

    stat_cols = ("n", "n_missing", "mean", "sd")
    has_stats = isinstance(cols, pd.DataFrame) and all(c in cols.columns for c in stat_cols)
    has_vc = isinstance(cols, pd.DataFrame) and "value_counts" in cols.columns
    by_src: dict[str, pd.DataFrame] = {}
    if has_stats and "source_file" in cols.columns:
        for sf, sub_df in cols.groupby("source_file", sort=False, dropna=False):
            sfs = _s(sf)
            if sfs is not None:
                by_src[sfs] = sub_df

    sigs: list[str | None] = []
    for s in copies:
        src = _s(s.get(".source"))
        h = by_src.get(src) if src is not None else None
        if h is None or not has_stats or "column_name" not in h.columns:
            sigs.append(None)
            continue
        pos_map: dict[str, int] = {}
        for idx, cn in enumerate(h["column_name"].tolist()):
            cns = _s(cn)
            if cns is not None:
                pos_map.setdefault(cns, idx)
        items = [str(it) for it in (s.get("items") or ())]
        idxs = [pos_map.get(it) for it in items]
        if any(i is None for i in idxs):
            sigs.append(None)
            continue
        idx_int = [int(i) for i in idxs]  # type: ignore[arg-type]
        v_lists: list[list[float | None]] = []
        for k in stat_cols:
            vals: list[float | None] = []
            for i in idx_int:
                fv = as_float(h[k].iat[i])
                if fv is None or fv != fv:
                    vals.append(None)
                else:
                    vals.append(float(signif(fv, 6)))
            v_lists.append(vals)
        vc = [_s(h["value_counts"].iat[i]) if has_vc else None for i in idx_int]
        n_vals, nm_vals, mean_vals, sd_vals = v_lists
        described = [
            (m is not None and sd is not None) or (v is not None)
            for m, sd, v in zip(mean_vals, sd_vals, vc, strict=True)
        ]
        if (
            any(x is None for x in n_vals)
            or any(x is None for x in nm_vals)
            or not any(x is not None and x > 0 for x in n_vals)
            or not all(described)
        ):
            sigs.append(None)
            continue
        v_strs = [
            ",".join("NA" if x is None else str(as_character(x)) for x in lst) for lst in v_lists
        ]
        vc_str = "\x01".join("NA" if x is None else x for x in vc)
        sigs.append("\x02".join(["\x01".join(items), *v_strs, vc_str]))

    drop = [False] * len(copies)
    for k in list(dict.fromkeys(sig for sig in sigs if sig is not None)):
        at = [i for i, sig in enumerate(sigs) if sig == k]
        if len(at) < 2:
            continue
        named = [i for i in at if copies[i].get("name")]
        keep = named[0] if named else at[0]
        others = [i for i in at if i != keep]
        copies[keep]["same_data"] = list(dict.fromkeys(str(copies[i]["file"]) for i in others))
        for i in others:
            drop[i] = True

    out: list[dict[str, Any]] = []
    for i, s in enumerate(copies):
        if drop[i]:
            continue
        s.pop(".source", None)
        out.append(s)
    return out


def _repo_metadata_scales(
    osd: Sequence[Mapping[str, Any]] | None,
    cols: pd.DataFrame | None,
    structure_df: pd.DataFrame | None,
    labels: pd.DataFrame | None = None,
) -> dict[str, Any]:
    """Scale records per (scale, data file) and unassigned rating columns (``.repo_metadata_scales()``)."""
    from metacheck.datacheck.scale_candidates import _scale_unassigned_items

    none: dict[str, Any] = {"scales": [], "unassigned": {}}
    if not isinstance(cols, pd.DataFrame) or len(cols) == 0:
        return none
    path_of: dict[str, str] = {}
    if isinstance(structure_df, pd.DataFrame) and {"source_file", "file_path"} <= set(
        structure_df.columns
    ):
        for sf, fp in zip(
            structure_df["source_file"].tolist(), structure_df["file_path"].tolist(), strict=True
        ):
            sfs, fps = _s(sf), _s(fp)
            if sfs is not None and fps is not None and sfs not in path_of:
                path_of[sfs] = fps

    def path_for(f: str) -> str:
        return path_of.get(f, f)

    def num(x: Any) -> Any:
        if x is None or is_missing(x):
            return None
        return x

    scales: list[dict[str, Any]] = []
    groups: list[tuple[str, list[str]]] = []
    for o in osd or ():
        d = o.get("definition") if isinstance(o, Mapping) else None
        if not isinstance(d, Mapping):
            continue
        mc = o.get("_metacheck") if isinstance(o, Mapping) else None
        mc_map = mc if isinstance(mc, Mapping) else {}
        items = [
            str(it["id"])
            for it in (d.get("items") or ())
            if isinstance(it, Mapping) and it.get("id") is not None and not is_missing(it.get("id"))
        ]
        if len(items) < 2:
            continue
        rel = mc_map.get("reliability")
        rel_by_file = mc_map.get("reliability_by_file")
        si = d.get("scale_info") if isinstance(d.get("scale_info"), Mapping) else {}
        name = si.get("name")
        lik = d.get("likert_options")
        ref_blk = mc_map.get("reference") if isinstance(mc_map.get("reference"), Mapping) else {}
        src_files = list(dict.fromkeys(str(f) for f in (mc_map.get("source_files") or ()) if f))
        for f in src_files:
            groups.append((f, items))
            here = (
                cols.loc[cols["source_file"] == f]
                if "source_file" in cols.columns
                else cols.iloc[0:0]
            )
            r: Mapping[str, Any] | None = None
            if isinstance(rel_by_file, Mapping) and f in rel_by_file:
                r = rel_by_file[f]
            elif isinstance(rel, Mapping) and rel.get("file") == f:
                r = rel
            has_name = isinstance(name, str) and name != ""
            resp: dict[str, Any] | None = None
            if isinstance(lik, Mapping) and len(lik) > 0:
                resp = {
                    k: v
                    for k, v in (
                        ("points", num(lik.get("points"))),
                        ("min", num(lik.get("min"))),
                        ("max", num(lik.get("max"))),
                        ("source", mc_map.get("response_source")),
                    )
                    if v is not None
                }
                if not resp:
                    resp = None
            rel_out: dict[str, Any] | None = None
            if isinstance(r, Mapping) and len(r) > 0:
                rel_out = {
                    k: v
                    for k, v in (
                        ("n_complete", num(r.get("n_complete"))),
                        ("alpha", num(r.get("alpha"))),
                        ("alpha_standardized", num(r.get("alpha_standardized"))),
                        ("omega_total", num(r.get("omega_total"))),
                        ("mean_r", num(r.get("mean_r"))),
                        ("alpha_as_stored", num(r.get("alpha_as_stored"))),
                        (
                            "item_rest_r",
                            r.get("item_rest_r") if r.get("item_rest_r") else None,
                        ),
                    )
                    if v is not None
                }
                if not rel_out:
                    rel_out = None
            rev_list = list(r.get("reversed") or ()) if isinstance(r, Mapping) else []
            rec_raw: dict[str, Any] = {
                ".source": f,
                "file": path_for(f),
                "name": name if has_name else None,
                "code": si.get("code") if has_name else None,
                "abbreviation": si.get("abbreviation"),
                "name_source": mc_map.get("scale_source"),
                "confidence": mc_map.get("confidence"),
                "items": items,
                "reference_items": num(ref_blk.get("n_items")),
                "response": resp,
                "item_scoring": mc_map.get("item_scoring"),
                "reliability": rel_out,
                "reversed": rev_list if rev_list else None,
                "evidence": mc_map.get("evidence"),
                "rule_p": num(mc_map.get("rule_p")),
                "rule_sources": mc_map.get("rule_sources"),
                "grim": _repo_metadata_grim(items, here, lik, mc_map.get("evidence")),
                ".osd": o,
            }
            scales.append({k: v for k, v in rec_raw.items() if v is not None})

    scales = _repo_metadata_same_data(scales, cols)
    sg = (
        pd.DataFrame(
            {
                "source_file": pd.Series([g[0] for g in groups], dtype="string"),
                "columns": pd.Series([g[1] for g in groups], dtype=object),
            }
        )
        if groups
        else None
    )
    u = _scale_unassigned_items(sg, cols, min_cols=1, labels_df=labels)
    unassigned = {
        path_for(str(sf)): [str(c) for c in ucols]
        for sf, ucols in zip(u["source_file"].tolist(), u["columns"].tolist(), strict=True)
    }
    return {"scales": scales, "unassigned": unassigned}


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


_LICENCE_FILE_RE = re.compile(r"^(LICEN[CS]E|COPYING)([.][A-Za-z]+)?$", re.IGNORECASE)


def _repo_metadata_licence(
    files: pd.DataFrame,
    ids: Sequence[str],
    licence: str
    | Sequence[str]
    | Mapping[str, str]
    | Sequence[tuple[str | None, str]]
    | None = None,
) -> Any:
    """The licence field of the RO-Crate: each repository's licence (``.repo_metadata_licence()``)."""
    from metacheck.archives.download import _repo_cache_rel
    from metacheck.fair.metadata import _FAIR_repo_unknown, _RList

    def key(u: str) -> str:
        return re.sub(r"/+$", "", re.sub(r"^https?://(www[.])?", "", u)).lower()

    whole: list[str] = []
    stated: dict[str, str] = {}
    if isinstance(licence, str):
        if licence:
            whole.append(licence)
    elif isinstance(licence, Mapping):
        for k, v in licence.items():
            vs = _s(v)
            if not vs:
                continue
            ks = _s(k)
            if ks:
                stated.setdefault(key(ks), vs)
            else:
                whole.append(vs)
    elif licence is not None:
        for item in licence:
            if isinstance(item, tuple) and len(item) == 2:
                k, v = item
                vs = _s(v)
                if not vs:
                    continue
                ks = _s(k)
                if ks:
                    stated.setdefault(key(ks), vs)
                else:
                    whole.append(vs)
            else:
                vs = _s(item)
                if vs:
                    whole.append(vs)

    n = len(files)
    paths = [str(p) for p in files["path"].tolist()] if n else []
    repos = (
        [_s(v) for v in files["repo"].tolist()] if (n and "repo" in files.columns) else [None] * n
    )
    is_file = [bool(_LICENCE_FILE_RE.match(os.path.basename(p))) for p in paths]
    depth = [p.count("/") for p in paths]
    repo_folder: list[str | None] = [
        os.path.dirname(str(_repo_cache_rel(r, "x"))) if r is not None else None for r in repos
    ]
    at_top = [
        is_file[i]
        and (
            depth[i] == 0
            or (
                depth[i] == 1
                and repo_folder[i] is not None
                and paths[i].split("/", 1)[0] == repo_folder[i]
            )
        )
        for i in range(n)
    ]

    out: list[Any] = []
    if whole:
        out.extend(dict.fromkeys(whole))

    seen_repos = list(dict.fromkeys(r for r in repos if r is not None))
    for r in seen_repos:
        kr = key(r)
        if kr in stated:
            out.append(stated[kr])
        elif not whole:
            f = [ids[i] for i in range(n) if at_top[i] and depth[i] == 1 and repos[i] == r]
            if f:
                out.append({"@id": f[0]})

    if not out:
        top_files = [ids[i] for i in range(n) if at_top[i] and depth[i] == 0]
        if top_files:
            out.append({"@id": top_files[0]})

    # Deduplicate preserving order (entries may be strings or {"@id": ...} dicts)
    uniq: list[Any] = []
    for item in out:
        if item not in uniq:
            uniq.append(item)
    if not uniq:
        return _FAIR_repo_unknown
    if len(uniq) == 1:
        return uniq[0]
    return _RList(uniq)


def _repo_metadata_write(
    output_dir: str,
    name: str,
    url: Any,
    files: pd.DataFrame,
    variables: Sequence[Mapping[str, Any]],
    rows: Mapping[str, float],
    licence: Any,
    paper: Any = None,
    funding: Mapping[str, Any] | None = None,
    scales: Sequence[Mapping[str, Any]] = (),
    unassigned: Mapping[str, Sequence[str]] | None = None,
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
        _FAIR_repo_write_json,
    )

    paths = [str(p) for p in files["path"].tolist()] if len(files) else []
    ids = _repo_metadata_id(paths)
    vars_ = _rocrate_variables(variables)
    sc = _rocrate_scales(scales, unassigned or {}, vars_, taken=ids)
    vars_["entities"] = sc["variables"]
    rows_of = {_repo_metadata_id(k): v for k, v in rows.items()}
    # each scale's definition in the OpenScales format, as a file beside the crate
    for p, osd_obj in sc["osd_files"].items():
        _FAIR_repo_write_json(osd_obj, os.path.join(output_dir, p))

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
        if sc["by_file"].get(ids[i]):
            e["metacheck:scales"] = _rocrate_ref(sc["by_file"][ids[i]])
        if sc["free"].get(ids[i]):
            e["metacheck:ratingColumnsNotInScale"] = _rocrate_ref(sc["free"][ids[i]])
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
        paper=paper,
    )
    pid = None
    if paper is not None:
        pid = getattr(paper, "id", None) or getattr(paper, "paper_id", None)
    study = _rocrate_study(None, pid)
    licence_field = _repo_metadata_licence(files, ids, licence)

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
    root["hasPart"] = _rocrate_ref([*ids, *sc["osd_files"].keys()])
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
            *sc["osd_entities"],
            *vars_["entities"],
            *sc["entities"],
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


def _validate_licence(licence: Any) -> list[tuple[str | None, str]]:
    """Validate *licence* (``str``, sequence of ``str``, or mapping of repo URL -> ``str``)."""
    if licence is None:
        return []
    if isinstance(licence, str):
        return [(None, licence)] if licence else []
    if isinstance(licence, Mapping):
        pairs: list[tuple[str | None, str]] = []
        for k, v in licence.items():
            if not isinstance(v, str) or (k is not None and not isinstance(k, str)):
                raise ValueError("`licence` must be a character vector")
            if v:
                pairs.append((k or None, v))
        return pairs
    if isinstance(licence, Sequence) and not isinstance(licence, bytes | bytearray):
        pairs = []
        for v in licence:
            if not isinstance(v, str):
                raise ValueError("`licence` must be a character vector")
            if v:
                pairs.append((None, v))
        return pairs
    raise ValueError("`licence` must be a character vector")


def repo_file_metadata(
    repo_dir: str | os.PathLike[str],
    output_dir: str | os.PathLike[str],
    url: str | None = None,
    contents: pd.DataFrame | None = None,
    paper: Any = None,
    psychds: bool = False,
    quiet: bool = False,
    listing: pd.DataFrame | None = None,
    licence: str | Sequence[str] | Mapping[str, str] | None = None,
    scales: bool = False,
) -> str:
    """Port of R/repo-file-metadata.R::repo_file_metadata(): describe the files of a repository.

    Writes ``ro-crate-metadata.json`` (RO-Crate 1.3) into *output_dir*: every file of the
    folder *repo_dir* with its path, size, format, SHA-256 hash, where it can be got and its
    class (data, code, ...), and for a data table its number of rows and its variables (type,
    level of measurement, value labels, missing-value codes, summary statistics, example values
    and the label a codebook gives it). With ``scales=True``, scales detected by
    ``codebook_check`` are described as ``metacheck:Scale`` entities and written as
    ``openscales/<code>/<code>.osd`` (OSD 1.1.0) files beside the crate.

    *url*: the address the repository was downloaded from. *contents*: the list of contents
    :func:`repo_archive_pack` returned for the folder (each file is then marked as stored in
    the archive or not, with the reason, and its stored hash is used). *paper*: the paper the
    files belong to (its title, authors, citation, funding and references are added, and with
    ``scales=True`` its text helps name scales). *psychds*: also write the variables to a
    Psych-DS ``dataset_description.json``. *listing*: the table of files of the repositories
    the folder was downloaded from. *licence*: the stated licence(s) for the folder or keyed by
    repository URL. *scales*: whether to detect and describe scales. Returns the path written.
    """
    from metacheck.datacheck.files import data_classify_files
    from metacheck.repro.provenance import _sha256_file

    licence_pairs = _validate_licence(licence)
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
            lambda root=root: _repo_metadata_describe(full, root, paper, scales),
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
    found_licence: list[tuple[str | None, str]] = [(None, x) for f in found for x in f["licence"]]
    all_scales = [s for f in found for s in f["scales"]]
    all_unassigned: dict[str, list[str]] = {k: v for f in found for k, v in f["unassigned"].items()}
    os.makedirs(output_dir, exist_ok=True)
    out = _repo_metadata_write(
        output_dir,
        os.path.basename(full),
        url,
        files,
        variables,
        rows=rows,
        licence=[*licence_pairs, *found_licence],
        paper=paper,
        funding=funding,
        scales=all_scales,
        unassigned=all_unassigned,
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
