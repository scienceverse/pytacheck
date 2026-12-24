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

from metacheck._r.base import as_character, r_sort_key, signif
from metacheck._values import as_float, as_int, is_missing, is_true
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
from metacheck.fair.rocrate_parts import (
    _rocrate_part,
    _rocrate_part_set,
    _rocrate_parts_new,
    _rocrate_parts_read,
    _rocrate_parts_save,
)
from metacheck.fair.rocrate_tasks import _rocrate_paper_tasks, _rocrate_tasks

__all__ = ["repo_file_metadata"]


def _s(x: Any) -> str | None:
    if x is None or (not isinstance(x, list | tuple | dict) and is_missing(x)):
        return None
    return str(x)


def _message(*parts: Any) -> None:
    from metacheck.archives import _message as message

    message(*parts)


def _repo_metadata_run_checks(
    path: str,
    paper: Any = None,
    scales: bool = False,
    deposit_files: Sequence[str] | None = None,
) -> Any:
    """repo_check, data_check (describing the files only) and codebook_check on the folder
    *path*, as ``report_repository()`` runs them (``.repo_metadata_run_checks()``). ``None`` when
    the run stops."""
    from metacheck.papers.io import test_paper
    from metacheck.report.report import report_module_run
    from metacheck.utils import local_options

    use_scales = is_true(scales)
    args: dict[str, dict[str, Any]] = {
        "repo_check": {"local_path": path, "local_only": True},
        "data_check": {"local_only": True, "describe_only": True},
        "codebook_check": {
            "local_only": True,
            "extract_scales": use_scales,
            "extract_tasks": False,  # the tasks are described from the files themselves
            "deposit_files": deposit_files,
        },
    }
    target_paper = (paper if paper is not None else test_paper()) if use_scales else test_paper()
    try:
        # each table is described, also the many that are alike, of which data_check reads three
        with local_options({"metacheck.sample_similar": False}):
            return report_module_run(target_paper, list(args), args=args)
    except Exception:
        return None


def _repo_metadata_roots(full: str) -> list[str]:
    """The folders of a cache folder the checks are run on, relative to it: the folder itself
    ("") and the unpacked contents of each downloaded archive
    ("<folder>/.archive_members/<name>.contents"), which repo_check does not look into
    (``.repo_metadata_roots()``)."""
    inside: list[str] = []
    for d, _dirs, _files in os.walk(full):
        rel = os.path.relpath(d, full).replace(os.sep, "/")
        if rel == ".":
            continue
        if os.path.basename(os.path.dirname(rel)) == ".archive_members" and rel.endswith(
            ".contents"
        ):
            inside.append(rel)
    return ["", *sorted(inside, key=r_sort_key)]


def _licence_from_meta(meta: Any, named: bool = False) -> Any:
    if not isinstance(meta, pd.DataFrame) or "license" not in meta.columns:
        return None
    if named and "repo_url" in meta.columns:
        out: dict[str, str] = {}
        for r, lic in zip(meta["repo_url"].tolist(), meta["license"].tolist(), strict=True):
            rs, ls = _s(r), _s(lic)
            if rs is not None and ls is not None:
                out[rs] = ls
        return out if out else None
    vals = [s for s in (_s(x) for x in meta["license"].tolist()) if s]
    return vals if vals else None


def _licence_to_pairs(lic: Any) -> list[tuple[str | None, str]]:
    if lic is None:
        return []
    if isinstance(lic, str):
        return [(None, lic)] if lic else []
    if isinstance(lic, Mapping):
        out: list[tuple[str | None, str]] = []
        for k, v in lic.items():
            vs = _s(v)
            if vs:
                ks = _s(k)
                out.append((ks if ks else None, vs))
        return out
    out = []
    for item in lic:
        if isinstance(item, tuple | list) and len(item) == 2:
            ks, vs = _s(item[0]), _s(item[1])
            if vs:
                out.append((ks if ks else None, vs))
        else:
            vs = _s(item)
            if vs:
                out.append((None, vs))
    return out


def _repo_metadata_checked(
    full: str,
    root: str,
    paper: Any = None,
    scales: bool = False,
    deposit_files: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Run the checks on *root* of *full* and return per-check parts (``.repo_metadata_checked()``)."""
    from metacheck.fair.metadata import _mo_get, _mo_table

    ops = _repo_metadata_run_checks(
        os.path.join(full, root) if root else full, paper, scales, deposit_files
    )

    def failed(check: str) -> bool:
        if not isinstance(ops, Mapping) or ops.get(check) is None:
            return True
        return bool(_mo_get(ops, check, "traffic_light") == "fail")

    return {
        "repo_check": {
            "root": root,
            "table": _mo_table(ops, "repo_check"),
            "licence": _licence_from_meta(_mo_get(ops, "repo_check", "repo_metadata"), named=False),
            "failed": failed("repo_check"),
        },
        "data_check": {
            "root": root,
            "table": _mo_table(ops, "data_check"),
            "structure": _mo_get(ops, "data_check", "structure"),
            "failed": failed("data_check"),
        },
        "codebook_check": {
            "root": root,
            "table": _mo_table(ops, "codebook_check"),
            "scales_osd": _mo_get(ops, "codebook_check", "scales_osd"),
            "scales": is_true(scales),
            "failed": failed("codebook_check"),
        },
    }


def _repo_metadata_from_results(results: Mapping[str, Any], full: str) -> dict[str, Any]:
    """Build per-check parts from checks that already ran on a paper (``.repo_metadata_from_results()``)."""
    from metacheck.archives.download import _case_clash_rename, _repo_cache_rel
    from metacheck.fair.metadata import _FAIR_repo_is_web, _mo_get, _mo_table

    full_norm = os.path.realpath(os.fspath(full)).replace(os.sep, "/").rstrip("/")
    top = full_norm.lower() + "/"

    def placed(tbl: Any) -> Any:
        if (
            not isinstance(tbl, pd.DataFrame)
            or len(tbl) == 0
            or not {"repo_url", "file_path"} <= set(tbl.columns)
        ):
            return tbl
        out_tbl = tbl.copy()
        m = len(out_tbl)

        def col(name: str) -> list[str | None]:
            return (
                [_s(v) for v in out_tbl[name].tolist()] if name in out_tbl.columns else [None] * m
            )

        repo = col("repo_url")
        fp = col("file_path")
        fn = col("file_name")
        rel = [fn[i] if fp[i] is None else fp[i] for i in range(m)]
        path = list(rel)
        arch_mem = col("archive_member")
        arch_url = col("archive_url")
        file_url = col("file_url")
        provider = col("provider")

        member = [repo[i] is not None and arch_mem[i] is not None for i in range(m)]
        own = [
            repo[i] is not None
            and rel[i] is not None
            and not member[i]
            and bool(_FAIR_repo_is_web(repo[i]))
            for i in range(m)
        ]
        own_idx = [i for i in range(m) if own[i]]
        if own_idx:
            renamed = _case_clash_rename([repo[i] for i in own_idx], [rel[i] for i in own_idx])
            for i, rn in zip(own_idx, renamed, strict=True):
                path[i] = str(_repo_cache_rel(repo[i], rn, provider[i]))
        for i in range(m):
            if member[i]:
                arc = file_url[i] if arch_url[i] is None else arch_url[i]
                key = re.sub(r"[^A-Za-z0-9._-]+", "_", re.sub(r"^https?://", "", arc or ""))
                folder = os.path.dirname(str(_repo_cache_rel(repo[i], "x")))
                path[i] = f"{folder}/.archive_members/{key}.contents/{arch_mem[i]}"

        loc = col("file_location")
        for i in range(m):
            loc_i = loc[i]
            if loc_i is not None:
                norm = os.path.realpath(loc_i).replace(os.sep, "/")
                if norm.lower().startswith(top):
                    path[i] = norm[len(top) :]

        out_tbl["file_path"] = pd.Series(
            [pd.NA if p is None else _tidy(p) for p in path],
            dtype="string",
            index=out_tbl.index,
        )
        return out_tbl

    meta = _mo_get(results, "repo_check", "repo_metadata")
    licence = _licence_from_meta(meta, named=True)
    osd = _mo_get(results, "scale_check", "scales_osd")
    if osd is None:
        osd = _mo_get(results, "codebook_check", "scales_osd")

    structure_df = placed(_mo_get(results, "data_check", "structure"))
    cols = _mo_table(results, "data_check")
    if (
        isinstance(cols, pd.DataFrame)
        and len(cols) > 0
        and isinstance(structure_df, pd.DataFrame)
        and {"source_file", "file_path"} <= set(structure_df.columns)
        and "source_file" in cols.columns
    ):
        sf_to_path: dict[str, str] = {}
        for sf, fp_v in zip(
            structure_df["source_file"].tolist(), structure_df["file_path"].tolist(), strict=True
        ):
            sfs, fps = _s(sf), _s(fp_v)
            if sfs is not None and fps is not None:
                sf_to_path.setdefault(sfs, fps)
        col_paths = [
            sf_to_path.get(sfs, sfs) if (sfs := _s(v)) is not None else ""
            for v in cols["source_file"].tolist()
        ]
        uniq_sorted = sorted(set(col_paths), key=r_sort_key)
        rank = {p: idx for idx, p in enumerate(uniq_sorted)}
        order = sorted(range(len(cols)), key=lambda i: (rank[col_paths[i]], i))
        cols = cols.iloc[order].reset_index(drop=True)

    def failed(check: str) -> bool:
        return bool(_mo_get(results, check, "traffic_light") == "fail")

    return {
        "repo_check": {
            "root": "",
            "table": placed(_mo_table(results, "repo_check")),
            "licence": licence,
            "failed": failed("repo_check"),
        },
        "data_check": {
            "root": "",
            "table": cols,
            "structure": structure_df,
            "failed": failed("data_check"),
        },
        "codebook_check": {
            "root": "",
            "table": _mo_table(results, "codebook_check"),
            "scales_osd": osd,
            "scales": osd is not None,
            "failed": failed("codebook_check"),
        },
        "downloads": _repo_metadata_downloads(results),
    }


def _repo_metadata_downloads(results: Mapping[str, Any]) -> dict[str, Any] | None:
    """What a run on a paper says is missing from the downloads (``.repo_metadata_downloads()``)."""
    from metacheck.archives.download import _download_failed_reason
    from metacheck.fair.metadata import _mo_get

    def valid_df(x: Any, req_cols: Sequence[str]) -> pd.DataFrame | None:
        if isinstance(x, pd.DataFrame) and len(x) > 0 and set(req_cols) <= set(x.columns):
            return x
        return None

    partial = valid_df(_mo_get(results, "repo_check", "partial_repos"), ("repo_url", "reason"))
    incomplete: pd.DataFrame | None = None
    if partial is not None:
        fl_vals = (
            [as_int(v) for v in partial["files_listed"].tolist()]
            if "files_listed" in partial.columns
            else [None] * len(partial)
        )
        p_df = pd.DataFrame(
            {
                "repo_url": pd.Series(
                    [pd.NA if (s := _s(v)) is None else s for v in partial["repo_url"].tolist()],
                    dtype="string",
                ),
                "files_listed": pd.Series(
                    [pd.NA if v is None else v for v in fl_vals], dtype="Int64"
                ),
                "reason": pd.Series(
                    [pd.NA if (s := _s(v)) is None else s for v in partial["reason"].tolist()],
                    dtype="string",
                ),
            }
        )
        incomplete = p_df.drop_duplicates(subset=["repo_url"]).reset_index(drop=True)

    missing_rows: list[tuple[str | None, str | None, str]] = []
    for check in ("data_check", "code_check"):
        f = valid_df(_mo_get(results, check, "download_failed"), ("repo_url", "file_name"))
        if f is not None:
            errs = f["error"].tolist() if "error" in f.columns else [None] * len(f)
            reasons = _download_failed_reason(errs)
            for r, fn, rsn in zip(
                f["repo_url"].tolist(), f["file_name"].tolist(), reasons, strict=True
            ):
                missing_rows.append((_s(r), _s(fn), f"download failed: {rsn}"))
    ov = valid_df(_mo_get(results, "data_check", "download_oversize"), ("repo_url", "file_name"))
    if ov is not None:
        for r, fn in zip(ov["repo_url"].tolist(), ov["file_name"].tolist(), strict=True):
            missing_rows.append((_s(r), _s(fn), "larger than the size limit for downloads"))

    missing: pd.DataFrame | None = None
    if missing_rows:
        seen_keys: set[tuple[str | None, str | None]] = set()
        deduped: list[tuple[str | None, str | None, str]] = []
        for r, fn, rsn in missing_rows:
            k = (r, fn)
            if k not in seen_keys:
                seen_keys.add(k)
                deduped.append((r, fn, rsn))
        deduped.sort(key=lambda row: (r_sort_key(row[0] or ""), r_sort_key(row[1] or "")))
        missing = pd.DataFrame(
            {
                "repo_url": pd.Series(
                    [pd.NA if row[0] is None else row[0] for row in deduped], dtype="string"
                ),
                "file_name": pd.Series(
                    [pd.NA if row[1] is None else row[1] for row in deduped], dtype="string"
                ),
                "reason": pd.Series([row[2] for row in deduped], dtype="string"),
            }
        )

    if incomplete is None and missing is None:
        return None
    return {"incomplete": incomplete, "missing": missing}


def _repo_metadata_describe(
    root: str,
    repo: Mapping[str, Any] | None = None,
    data: Mapping[str, Any] | None = None,
    codebook: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """What the checks say about the folder *root* of a repository folder, with every path given
    from the top of the repository (``.repo_metadata_describe()``)."""
    repo_m = repo or {}
    data_m = data or {}
    cb_m = codebook or {}
    scales = is_true(cb_m.get("scales"))

    def top(path: str) -> str:
        return f"{root}/{path}" if root else path

    known = repo_m.get("table")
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
        data_m.get("table"),
        data_m.get("structure"),
        cb_m.get("table"),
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

    not_read: dict[str, str] = {}
    st = data_m.get("structure")
    if isinstance(st, pd.DataFrame) and {"file_path", "not_read_reason"} <= set(st.columns):
        for fp, why in zip(st["file_path"].tolist(), st["not_read_reason"].tolist(), strict=True):
            fps, whys = _s(fp), _s(why)
            if fps is not None and whys is not None:
                not_read[top(fps)] = whys

    licence = _licence_to_pairs(repo_m.get("licence"))
    if scales:
        sc = _repo_metadata_scales(
            cb_m.get("scales_osd"),
            data_m.get("table"),
            data_m.get("structure"),
            cb_m.get("table"),
        )
    else:
        sc = {"scales": [], "unassigned": {}}
    sc_scales = [{**s, "file": top(str(s["file"]))} for s in sc["scales"]]
    if len(sc_scales) > 1:
        of_file = [_s(s.get("file")) or "" for s in sc_scales]
        uniq_files = sorted(set(of_file), key=r_sort_key)
        f_rank = {f: idx for idx, f in enumerate(uniq_files)}
        sc_scales = [
            sc_scales[i]
            for i in sorted(range(len(sc_scales)), key=lambda i: (f_rank[of_file[i]], i))
        ]
    sc_unassigned = {top(k): v for k, v in sc["unassigned"].items()}
    return {
        "known": known_df,
        "variables": variables,
        "psychds": psychds,
        "rows": rows,
        "not_read": not_read,
        "licence": licence,
        "scales": sc_scales,
        "unassigned": sc_unassigned,
    }


def _repo_metadata_scoring(evidence: Sequence[Mapping[str, Any]] | None) -> str | None:
    """How a scale's items were made into a score: ``"mean"``, ``"sum"``, ``"mean or sum"``, or ``None``.

    Port of ``R/repo-file-metadata.R::.repo_metadata_scoring()``.
    """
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
        return how_uniq[0]
    if len(how_uniq) > 1:
        return "mean or sum"
    return None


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
    from metacheck.datacheck.scale_occasions import _osd_occasion_views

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
    # a scale measured on several occasions: one view per occasion, all pointing
    # to the scale's one parent record
    for o in _osd_occasion_views(osd):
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
        si_raw = d.get("scale_info")
        si: Mapping[str, Any] = si_raw if isinstance(si_raw, Mapping) else {}
        name = si.get("name")
        lik = d.get("likert_options")
        ref_raw = mc_map.get("reference")
        ref_blk: Mapping[str, Any] = ref_raw if isinstance(ref_raw, Mapping) else {}
        src_files = list(dict.fromkeys(str(f) for f in (mc_map.get("source_files") or ()) if f))
        o_attrs = getattr(o, "attrs", {}) or {}
        occasion = o_attrs.get("occasion")
        parent_osd = o_attrs.get("osd") if o_attrs.get("osd") is not None else o
        for f in src_files:
            groups.append((f, items))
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
                "total_only": True if mc_map.get("kind") == "scale_total_only" else None,
                "reliability": rel_out,
                "reversed": rev_list if rev_list else None,
                "evidence": mc_map.get("evidence"),
                "rule_p": num(mc_map.get("rule_p")),
                "rule_sources": mc_map.get("rule_sources"),
                "scored_as": _repo_metadata_scoring(mc_map.get("evidence")),
                "occasion": occasion,
                ".osd": parent_osd,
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
    paths: str | Sequence[str], listing: Any = None, url: Any = None
) -> pd.DataFrame:
    """Where each file of a repository folder can be got (``.repo_metadata_addresses()``).

    Returns a DataFrame with columns ``file``, ``repo``, ``archive``, plus
    ``attrs["listed"]`` (boolean list) and ``attrs["not_downloaded"]`` (DataFrame
    of listed files absent from *paths*, or absent when none).
    """
    from metacheck.archives.download import _case_clash_rename, _repo_cache_rel

    path_list = [paths] if isinstance(paths, str) else list(paths)
    n = len(path_list)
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

    def place(repo_u: str, rel_p: str, storage: str | None = None) -> str:
        return _tidy(str(_repo_cache_rel(repo_u, rel_p, storage)))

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
    file_size = col("file_size")
    data_type = col("data_type")
    clean_paths = [_tidy(p) for p in path_list]
    paths_set = set(clean_paths)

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
    for p in clean_paths:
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
    folder: list[str | None] = [None] * n
    for k, p in enumerate(clean_paths):
        mt = re.search(r"(^|/)[.]archive_members/(.+?)[.]contents/", p)
        if mt:
            folder[k] = mt.group(2)
            if mt.group(2) in keys:
                out["archive"][k] = archives[keys.index(mt.group(2))]

    # any other file: the repository whose folder it is in
    repos = list(dict.fromkeys(r for r in repo if r is not None))
    folders = [os.path.dirname(place(r, "x")) for r in repos]
    for k, p in enumerate(clean_paths):
        if at[k] is not None or "/" not in p:
            continue
        top_dir = p.split("/", 1)[0]
        if top_dir in folders:
            out["repo"][k] = repos[folders.index(top_dir)]

    df = frame()
    df.attrs["listed"] = [at[k] is not None or folder[k] is not None for k in range(n)]

    plain = [None if f is None else _tidy(f) for f in rel]
    in_folders = any(p in paths_set for p in in_repo if p is not None) or not any(
        p in paths_set for p in plain if p is not None
    )
    would_be = [
        in_repo[i] if (in_folders and in_repo[i] is not None) else plain[i] for i in range(m)
    ]
    seen_wb: set[str | None] = set()
    absent_idx: list[int] = []
    for i in range(m):
        wb = would_be[i]
        is_dup = wb in seen_wb
        seen_wb.add(wb)
        if (
            own[i]
            and wb is not None
            and (in_repo[i] is None or in_repo[i] not in paths_set)
            and (plain[i] is None or plain[i] not in paths_set)
            and not is_dup
        ):
            absent_idx.append(i)
    if absent_idx:
        folder_set = {fk for fk in folder if fk is not None}

        def key_of(u: str) -> str:
            return re.sub(r"[^A-Za-z0-9._-]+", "_", re.sub(r"^https?://", "", u))

        unpacked_vals = [
            (u := file_url[i]) is not None and key_of(u) in folder_set for i in absent_idx
        ]
        df.attrs["not_downloaded"] = pd.DataFrame(
            {
                "path": pd.Series([would_be[i] for i in absent_idx], dtype="string"),
                "name": pd.Series(
                    [os.path.basename(plain[i] or "") for i in absent_idx], dtype="string"
                ),
                "size": pd.Series(
                    [
                        float("nan") if (fv := as_float(file_size[i])) is None else fv
                        for i in absent_idx
                    ],
                    dtype="float64",
                ),
                "type": pd.Series(
                    [pd.NA if data_type[i] is None else data_type[i] for i in absent_idx],
                    dtype="string",
                ),
                "url": pd.Series(
                    [pd.NA if file_url[i] is None else file_url[i] for i in absent_idx],
                    dtype="string",
                ),
                "repo": pd.Series(
                    [pd.NA if repo[i] is None else repo[i] for i in absent_idx],
                    dtype="string",
                ),
                "unpacked": pd.Series(unpacked_vals, dtype="boolean"),
            }
        )
    return df


def _has(x: Any) -> bool:
    return x is not None and not is_missing(x) and str(x) != ""


_LICENCE_FILE_RE = re.compile(r"^(LICEN[CS]E|COPYING)([.][A-Za-z]+)?$", re.IGNORECASE)


#: A licence given as its page at Creative Commons or SPDX
_LICENCE_PAGE_RE = re.compile(
    r"https?://(?:www\.)?(?:creativecommons\.org/(?:licenses|publicdomain)/(?P<cc>[a-z-]+)/(?P<version>\d\.\d)"
    r"|spdx\.org/licenses/(?P<spdx>[a-z0-9.+-]+?)(?:\.html|\.json)?$)"
)


def _licence_key(name: str) -> str:
    """The *name* of a licence as it is compared with others.

    Platforms name one licence in different ways: GitHub "MIT" and Zenodo "mit-license", GitHub
    "CC-BY-4.0" and Zenodo "cc-by-4.0". Names are compared in small letters, without a last word
    "license" and without spaces, dashes and underscores. The long names of the OSF ("CC-By
    Attribution 4.0 International") and an address (Dryad's
    "https://spdx.org/licenses/CC0-1.0.html") are compared as the licence they stand for.
    """
    from metacheck.archives.zenodo_upload import _zenodo_license_id

    key = name.lower()
    if page := _LICENCE_PAGE_RE.match(key):
        key = page["spdx"] or f"cc-{page['cc']}-{page['version']}".replace("cc-zero", "cc0")
    elif osf := _zenodo_license_id(name):
        # (the OSF does not say "or later", which Zenodo's id for its GPL adds)
        key = osf.removesuffix("-or-later")
    return re.sub(r"[ _-]", "", re.sub(r"[ _-]*licen[cs]e$", "", key))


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
    for k, v in _licence_to_pairs(licence):
        if k:
            stated.setdefault(key(k), v)
        else:
            whole.append(v)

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

    # one licence that two platforms name differently is written once, as it was found first
    found: dict[str, Any] = {}
    for item in out:
        found.setdefault(item["@id"] if isinstance(item, dict) else _licence_key(item), item)
    uniq = list(found.values())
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
    downloads: Mapping[str, Any] | None = None,
    failed: Sequence[str] = (),
    tasks: Sequence[Mapping[str, Any]] = (),
    paper_tasks: pd.DataFrame | None = None,
) -> str:
    """Write ``ro-crate-metadata.json`` into *output_dir* (``.repo_metadata_write()``).

    *tasks* are the experimental tasks in the trial-level files (``_repo_metadata_tasks()``),
    *paper_tasks* those the paper names (``_task_paper_tasks()``)."""
    from metacheck import __version__
    from metacheck.fair.metadata import (
        _FAIR_repo_authors,
        _FAIR_repo_doi_url,
        _FAIR_repo_encoding_format,
        _FAIR_repo_info,
        _FAIR_repo_keywords,
        _FAIR_repo_write_json,
        _RList,
    )

    paths = [str(p) for p in files["path"].tolist()] if len(files) else []
    ids = _repo_metadata_id(paths)
    vars_ = _rocrate_variables(variables)
    sc = _rocrate_scales(scales, unassigned or {}, vars_, taken=ids)
    vars_["entities"] = sc["variables"]
    task_entities, tasks_of = _rocrate_tasks(tasks, ids)
    rows_of = {_repo_metadata_id(k): v for k, v in rows.items()}
    # each scale's definition in the OpenScales format, as a file beside the crate
    for p, osd_obj in sc["osd_files"].items():
        _FAIR_repo_write_json(osd_obj, os.path.join(output_dir, p))

    def fcol(c: str) -> list[Any]:
        if c not in files.columns:
            return [None] * len(files)
        return [None if is_missing(v) else v for v in files[c].tolist()]

    (
        size,
        sha,
        furl,
        frepo,
        farch,
        ftype,
        stored,
        reason,
        downloaded,
        why,
        unlisted,
        not_read,
    ) = (
        fcol(c)
        for c in (
            "size",
            "sha256",
            "url",
            "repo",
            "archive",
            "type",
            "stored",
            "reason",
            "downloaded",
            "why",
            "unlisted",
            "not_read",
        )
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
        if ids[i] in tasks_of:
            e["metacheck:tasks"] = _rocrate_ref(tasks_of[ids[i]])
        if stored[i] is not None:
            e["metacheck:stored"] = bool(stored[i])
        if reason[i] is not None:
            e["metacheck:notStoredReason"] = reason[i]
        if downloaded[i] is False:
            e["metacheck:downloaded"] = False
            if why[i] is not None:
                e["metacheck:notDownloadedReason"] = why[i]
        if unlisted[i] is True:
            e["metacheck:inRepositoryList"] = False
        if not_read[i] is not None:
            e["metacheck:notRead"] = not_read[i]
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
    root["dateModified"] = _dt.datetime.now(_dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    root["author"] = pl["author"]
    root["license"] = licence_field
    if pl["funding"] is not None:
        root["funding"] = pl["funding"]
    if url_s is not None:
        root["url"] = url_s
    root["hasPart"] = _rocrate_ref([*ids, *sc["osd_files"].keys()])
    if isinstance(downloads, Mapping):
        inc = downloads.get("incomplete")
        if isinstance(inc, pd.DataFrame) and len(inc) > 0:
            inc_items: list[dict[str, Any]] = []
            for idx in range(len(inc)):
                item: dict[str, Any] = {"url": _s(inc["repo_url"].iat[idx])}
                fl_val = (
                    as_int(inc["files_listed"].iat[idx]) if "files_listed" in inc.columns else None
                )
                if fl_val is not None:
                    item["metacheck:filesListed"] = fl_val
                item["metacheck:reason"] = _s(inc["reason"].iat[idx])
                inc_items.append({k: v for k, v in item.items() if v is not None})
            root["metacheck:repositoriesIncomplete"] = _RList(inc_items)
        miss = downloads.get("missing")
        if isinstance(miss, pd.DataFrame) and len(miss) > 0:
            miss_items = [
                {
                    "name": _s(miss["file_name"].iat[idx]),
                    "url": _s(miss["repo_url"].iat[idx]),
                    "metacheck:reason": _s(miss["reason"].iat[idx]),
                }
                for idx in range(len(miss))
            ]
            root["metacheck:filesNotDownloaded"] = _RList(miss_items)
    if failed:
        root["metacheck:checksFailed"] = _RList(sorted({str(x) for x in failed}, key=r_sort_key))
    named = _rocrate_paper_tasks(paper_tasks)
    if named is not None:
        root["metacheck:tasksNamedInPaper"] = named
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
            *task_entities,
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
        from metacheck.fair.metadata import _FAIR_repo_merge_description

        desc = _FAIR_repo_merge_description(theirs, desc)
    path = os.path.join(output_dir, "dataset_description.json")
    fm._FAIR_repo_write_json(desc, path)
    return path


def _list_all_files(full: str) -> list[str]:
    """``list.files(full, recursive = TRUE, all.files = TRUE, no.. = TRUE)``: every file below
    *full*, hidden ones too, relative to it, in R's order."""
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


def _repo_metadata_from_parts(
    parts: Mapping[str, Any],
    output_dir: str,
    psychds: bool = False,
    own: str | None = None,
    quiet: bool = True,
) -> str:
    """Write ``ro-crate-metadata.json`` into *output_dir* from stored parts (``.repo_metadata_from_parts()``)."""
    from metacheck.datacheck._task_names import _task_standard_names
    from metacheck.datacheck.files import data_classify_files
    from metacheck.datacheck.task_paper import _task_paper_tasks

    def part(nm: str) -> Any:
        return _rocrate_part(parts, nm)

    def of_root(check: str, root: str) -> Mapping[str, Any] | None:
        for k in part(check) or ():
            if isinstance(k, Mapping) and k.get("root") == root:
                return k
        return None

    roots: list[str] = []
    seen_roots: set[str] = set()
    for check in ("repo_check", "data_check", "codebook_check"):
        for k in part(check) or ():
            r = str(k.get("root") or "") if isinstance(k, Mapping) else ""
            if r not in seen_roots:
                seen_roots.add(r)
                roots.append(r)

    found = [
        _repo_metadata_describe(
            root,
            of_root("repo_check", root),
            of_root("data_check", root),
            of_root("codebook_check", root),
        )
        for root in roots
    ]

    files_in = part("files")
    files = files_in.copy() if isinstance(files_in, pd.DataFrame) else pd.DataFrame()
    url = part("url")
    paper = part("paper")
    n = len(files)

    path = [str(p) for p in files["path"].tolist()] if n else []
    ftype: list[str | None] = (
        [_s(v) for v in files["type"].tolist()] if (n and "type" in files.columns) else [None] * n
    )
    furl: list[str | None] = [None] * n

    known_frames = [f["known"] for f in found if isinstance(f["known"], pd.DataFrame)]
    known = pd.concat(known_frames, ignore_index=True) if known_frames else None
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

    where = _repo_metadata_addresses(path, part("listing"), url)
    wfile = [_s(v) for v in where["file"].tolist()]
    furl = [wfile[i] if wfile[i] is not None else furl[i] for i in range(n)]
    frepo = [_s(v) for v in where["repo"].tolist()]
    farch = [_s(v) for v in where["archive"].tolist()]

    downloads = part("downloads")
    listed = where.attrs.get("listed")
    part_listed: set[str] = set()
    if isinstance(downloads, Mapping):
        inc = downloads.get("incomplete")
        if isinstance(inc, pd.DataFrame) and "repo_url" in inc.columns:
            part_listed = {s for v in inc["repo_url"].tolist() if (s := _s(v)) is not None}

    unlisted: list[bool] = [False] * n
    if isinstance(listed, list) and len(listed) == n:
        unlisted = [
            (not bool(listed[i])) and frepo[i] is not None and (frepo[i] not in part_listed)
            for i in range(n)
        ]

    files["type"] = pd.Series([pd.NA if v is None else v for v in ftype], dtype="string")
    files["url"] = pd.Series([pd.NA if v is None else v for v in furl], dtype="string")
    files["repo"] = pd.Series([pd.NA if v is None else v for v in frepo], dtype="string")
    files["archive"] = pd.Series([pd.NA if v is None else v for v in farch], dtype="string")
    files["unlisted"] = pd.Series(unlisted, dtype="boolean")
    files["downloaded"] = pd.Series([pd.NA] * n, dtype="boolean")
    files["why"] = pd.Series([pd.NA] * n, dtype="string")
    if "stored" not in files.columns:
        files["stored"] = pd.Series([pd.NA] * n, dtype="boolean")
    if "reason" not in files.columns:
        files["reason"] = pd.Series([pd.NA] * n, dtype="string")

    extra = where.attrs.get("not_downloaded")
    if isinstance(extra, pd.DataFrame) and len(extra) > 0:
        missing_map: dict[tuple[str | None, str | None], str] = {}
        if isinstance(downloads, Mapping):
            miss_df = downloads.get("missing")
            if isinstance(miss_df, pd.DataFrame) and len(miss_df) > 0:
                for r, fn, rsn in zip(
                    miss_df["repo_url"].tolist(),
                    miss_df["file_name"].tolist(),
                    miss_df["reason"].tolist(),
                    strict=True,
                ):
                    rsns = _s(rsn)
                    if rsns is not None:
                        missing_map.setdefault((_s(r), _s(fn)), rsns)

        ex_order = sorted(
            range(len(extra)), key=lambda i: r_sort_key(_s(extra["path"].iat[i]) or "")
        )
        ex_rows = extra.iloc[ex_order].reset_index(drop=True)
        ex_why: list[str] = []
        for idx in range(len(ex_rows)):
            unp = ex_rows["unpacked"].iat[idx]
            if not is_missing(unp) and bool(unp):
                ex_why.append(
                    "an archive: its files were unpacked and are described, the archive itself was not kept"
                )
            else:
                known_why = missing_map.get(
                    (_s(ex_rows["repo"].iat[idx]), _s(ex_rows["name"].iat[idx]))
                )
                ex_why.append(
                    known_why if known_why is not None else "not downloaded for the checks"
                )
        m_ex = len(ex_rows)
        add_df = pd.DataFrame(
            {
                "path": ex_rows["path"],
                "size": ex_rows["size"],
                "sha256": pd.Series([pd.NA] * m_ex, dtype="string"),
                "type": ex_rows["type"],
                "stored": pd.Series([pd.NA] * m_ex, dtype="boolean"),
                "reason": pd.Series([pd.NA] * m_ex, dtype="string"),
                "url": ex_rows["url"],
                "repo": ex_rows["repo"],
                "archive": pd.Series([pd.NA] * m_ex, dtype="string"),
                "unlisted": pd.Series([False] * m_ex, dtype="boolean"),
                "downloaded": pd.Series([False] * m_ex, dtype="boolean"),
                "why": pd.Series(ex_why, dtype="string"),
            }
        )
        files = pd.concat([files, add_df[list(files.columns)]], ignore_index=True)

    all_paths = [str(p) for p in files["path"].tolist()] if len(files) else []
    all_types = [_s(v) for v in files["type"].tolist()] if len(files) else []
    no_type = [i for i, t in enumerate(all_types) if t is None]
    if no_type:
        classes = data_classify_files(
            [os.path.basename(all_paths[i]) for i in no_type],
            file_path=[all_paths[i] for i in no_type],
        )
        for i, c in zip(no_type, classes, strict=True):
            all_types[i] = c
        files["type"] = pd.Series(
            [pd.NA if v is None else v for v in all_types], dtype="string", index=files.index
        )

    not_read_map: dict[str, str] = {}
    for f in found:
        not_read_map.update(f.get("not_read") or {})
    files["not_read"] = pd.Series(
        [pd.NA if (v := not_read_map.get(p)) is None else v for p in all_paths],
        dtype="string",
        index=files.index,
    )

    variables = [v for f in found for v in f["variables"]]
    rows: dict[str, float] = {}
    for f in found:
        rows.update(f["rows"])
    all_licence = [
        *_licence_to_pairs(part("licence")),
        *(pair for f in found for pair in _licence_to_pairs(f["licence"])),
    ]
    all_scales = [s for f in found for s in f["scales"]]
    all_unassigned: dict[str, list[str]] = {k: v for f in found for k, v in f["unassigned"].items()}
    failed = [
        check
        for check in ("repo_check", "data_check", "codebook_check")
        if any(is_true(k.get("failed")) for k in (part(check) or ()) if isinstance(k, Mapping))
    ]
    # the part holds the tasks as the files give them; they are named here, from the paper the
    # crate is written with
    found_tasks = part("tasks")
    tasks = _task_standard_names(found_tasks or [], paper)
    paper_tasks = None if found_tasks is None or paper is None else _task_paper_tasks(paper)
    os.makedirs(output_dir, exist_ok=True)
    crate_name = str(parts.get("name") or "")
    out_path = _repo_metadata_write(
        output_dir,
        crate_name,
        url,
        files,
        variables,
        rows=rows,
        licence=all_licence,
        paper=paper,
        funding=part("funding"),
        scales=all_scales,
        unassigned=all_unassigned,
        downloads=downloads,
        failed=failed,
        tasks=tasks,
        paper_tasks=paper_tasks,
    )
    if is_true(psychds):
        pd_path = _repo_metadata_write_psychds(
            output_dir,
            crate_name,
            [v for f in found for v in f["psychds"]],
            paper,
            own=own,
        )
        if not quiet:
            _message("Wrote the variables with Psych-DS's names to ", pd_path)
    if not quiet:
        _message(f"Described {len(files)} files and {len(variables)} variables in {out_path}")
    return out_path


def repo_file_metadata(
    repo_dir: str | os.PathLike[str] | None = None,
    output_dir: str | os.PathLike[str] | None = None,
    url: str | None = None,
    contents: pd.DataFrame | None = None,
    paper: Any = None,
    psychds: bool = False,
    quiet: bool = False,
    listing: pd.DataFrame | None = None,
    licence: str | Sequence[str] | Mapping[str, str] | None = None,
    scales: bool = False,
    parts: str | os.PathLike[str] | None = None,
    checks: bool = True,
    results: Mapping[str, Any] | None = None,
    name: str | None = None,
    tasks: bool = False,
) -> str:
    """Port of R/repo-file-metadata.R::repo_file_metadata(): describe the files of a repository.

    Writes ``ro-crate-metadata.json`` (RO-Crate 1.3) into *output_dir*: every file of the
    folder *repo_dir* with its path, size, format, SHA-256 hash, where it can be got and its
    class (data, code, ...), and for a data table its number of rows and its variables.

    With *parts*, each source of information is stored so a later call with ``checks=False``
    can rewrite the crate without reading the repository files. With *results*, pre-computed
    results from ``report_module_run()`` or ``report()`` are reused directly.

    With *tasks*, the experimental tasks (a Stroop task, a go/no-go task) in the trial-by-trial
    files that jsPsych, Inquisit, E-Prime and Behaverse write are found and each is described as
    a ``metacheck:Task``: its files, the number of participants and of trials, the columns of the
    response time, the accuracy and the condition, the mean and standard deviation of the
    participants' response times and accuracy (overall and per condition), and their split-half
    reliability. It reads every such file in full. The columns of the folder's other tables that
    hold the participants' averages of a task (a mean response time per condition, a percentage
    of errors) are listed as its ``metacheck:summaryColumns``: each is compared with the averages
    of the trials under rules for excluding outlying trials (bounds and standard deviations, also
    those the scripts state), and listed when at least 70% of the participants agree and the
    correlation is at least .9, with the rule that agrees best (``metacheck:trialExclusion``). A
    task whose name, files or folders carry the name of a task in the dictionary of tasks
    (:func:`~metacheck.datacheck.tasks.tasks`) also gets that name as ``metacheck:standardName``,
    with the task's page in the Cognitive Atlas when it has one (``sameAs``) and
    ``metacheck:nameConfidence`` ("high" when *paper* has the full name, else "medium"). A task
    whose columns fit certain tasks (a condition "congruent" fits a Stroop, a Simon and a flanker
    task) gets the fitting name that *paper* uses in at least two sentences. The files PsychoPy
    saves of one session (a file with every trial, a workbook and a file per loop) count once, and
    a task links to the PsychoPy program that wrote it (``metacheck:program``) when the deposit
    holds it.

    The tasks can be added on their own: with ``checks=False`` and ``tasks=True``, only the tasks
    are found in the files of *repo_dir* (the files the parts list), and the rest of the
    description is kept as the parts hold it. The tasks are named from *paper* when it is given,
    else from the paper the parts hold.
    """
    from metacheck.datacheck._task_grouping import _repo_metadata_tasks
    from metacheck.fair.metadata import _file_size, _mo_table
    from metacheck.repro.provenance import _sha256_file

    licence_pairs = _validate_licence(licence)
    if parts is not None and not isinstance(parts, str | os.PathLike):
        raise ValueError("`parts` must be the path of one file")
    if paper is not None and not _is_paper(paper):
        raise TypeError("`paper` must be a single paper object (see read())")
    if name is not None and not isinstance(name, str):
        raise ValueError("`name` must be one name")
    if results is not None and not (
        isinstance(results, Mapping) and ("repo_check" in results or "data_check" in results)
    ):
        raise ValueError(
            "`results` must be the results of repo_check and data_check, as report_module_run() returns them"
        )
    if output_dir is None:
        raise TypeError("`output_dir` is required")
    output_dir_s = os.fspath(output_dir)

    def step(what: str, fn: Any) -> Any:
        t0 = time.monotonic()
        out = fn()
        if not quiet:
            _message(f"{what}: {time.monotonic() - t0:.1f} s")
        return out

    def find_tasks(folder: str, paths: Sequence[str]) -> Any:
        """The experimental tasks in the trial-level files of the folder."""
        return step("tasks in the trial-level files", lambda: _repo_metadata_tasks(folder, paths))

    own: str | None = None
    if is_true(checks):
        if not isinstance(repo_dir, str | os.PathLike) or not os.path.isdir(repo_dir):
            raise ValueError(f"`repo_dir` is not a folder: {repo_dir}")
        full = os.path.realpath(os.fspath(repo_dir)).replace(os.sep, "/")
        own = os.path.join(full, "dataset_description.json")
        p = _rocrate_parts_read(parts) or _rocrate_parts_new()
        p["name"] = name if name is not None else os.path.basename(full)

        deposit_files: list[str] | None = None
        if isinstance(listing, pd.DataFrame) and len(listing) > 0:
            n_lst = len(listing)
            named = (
                [_s(v) for v in listing["file_name"].tolist()]
                if "file_name" in listing.columns
                else [None] * n_lst
            )
            pathed = (
                [_s(v) for v in listing["file_path"].tolist()]
                if "file_path" in listing.columns
                else [None] * n_lst
            )
            bns = [
                os.path.basename(raw.replace("\\", "/"))
                for i in range(n_lst)
                if (raw := (pathed[i] if named[i] is None else named[i])) is not None
            ]
            deposit_files = list(dict.fromkeys(bns))

        if results is not None:
            if listing is None:
                listing = _mo_table(results, "repo_check")
            checked = [_repo_metadata_from_results(results, full)]
        else:
            checked = [
                step(
                    f"checks on {root if root else 'the folder'}",
                    lambda root=root: _repo_metadata_checked(
                        full, root, paper, scales, deposit_files
                    ),
                )
                for root in _repo_metadata_roots(full)
            ]

        for check in ("repo_check", "data_check", "codebook_check"):
            p = _rocrate_part_set(p, check, [c[check] for c in checked])
        if results is not None:
            p = _rocrate_part_set(p, "downloads", checked[0]["downloads"])

        def ccol(c: str, n: int) -> list[Any]:
            if isinstance(contents, pd.DataFrame) and c in contents.columns:
                return [None if is_missing(v) else v for v in contents[c].tolist()]
            return [None] * n

        has_contents = isinstance(contents, pd.DataFrame) and len(contents) > 0
        if has_contents:
            assert contents is not None
            n = len(contents)
            path = [str(x) for x in contents["path"].tolist()]
            size = ccol("size", n)
            sha = [_s(v) for v in ccol("sha256", n)]
            reasons = [_s(v) or "" for v in ccol("reason", n)]
            mine = [
                not re.match(
                    r"^(installed software|not for a repository|archive: its files|changed while)",
                    r,
                )
                for r in reasons
            ]
            need = [
                i
                for i in range(n)
                if sha[i] is None and mine[i] and os.path.exists(os.path.join(full, path[i]))
            ]
            if need:
                hashed = step(
                    "hashes of the files not stored",
                    lambda: _sha256_file([os.path.join(full, path[i]) for i in need]),
                )
                for i, h in zip(need, hashed, strict=True):
                    sha[i] = h
            ftype = [_s(v) for v in ccol("type", n)]
            keep = ccol("keep", n)
            form = ccol("form", n)
            stored: list[Any] = [bool(keep[i]) and form[i] != "unreadable" for i in range(n)]
            reason: list[str | None] = [_s(v) for v in ccol("reason", n)]
        else:
            path = _list_all_files(full)
            n = len(path)
            size = [_file_size(os.path.join(full, x)) for x in path]  # None: a link to nothing
            sha = step("hashes", lambda: _sha256_file([os.path.join(full, x) for x in path]))
            ftype = [None] * n
            stored = [None] * n
            reason = [None] * n
        reason = [r if r else None for r in reason]
        files = pd.DataFrame(
            {
                "path": pd.Series(path, dtype="string"),
                "size": pd.Series(size, dtype="float64"),
                "sha256": pd.Series(sha, dtype="string"),
                "type": pd.Series([pd.NA if v is None else v for v in ftype], dtype="string"),
                "stored": pd.Series([pd.NA if v is None else v for v in stored], dtype="boolean"),
                "reason": pd.Series([pd.NA if v is None else v for v in reason], dtype="string"),
            }
        )
        p = _rocrate_part_set(p, "files", files)
        p = _rocrate_part_set(p, "tasks", find_tasks(full, path) if is_true(tasks) else None)
        p = _rocrate_part_set(p, "url", url)
        p = _rocrate_part_set(p, "listing", listing)
        p = _rocrate_part_set(p, "licence", licence_pairs if licence is not None else None)
        p = _rocrate_part_set(p, "paper", paper)
    else:
        p_read = _rocrate_parts_read(parts)
        if p_read is None or _rocrate_part(p_read, "files") is None:
            raise ValueError(
                "With `checks = FALSE`, `parts` must be the file of parts an earlier call wrote"
            )
        p = p_read
        if isinstance(repo_dir, str | os.PathLike) and os.path.isdir(repo_dir):
            own = os.path.join(
                os.path.realpath(os.fspath(repo_dir)).replace(os.sep, "/"),
                "dataset_description.json",
            )
        if url is not None:
            p = _rocrate_part_set(p, "url", url)
        if listing is not None:
            p = _rocrate_part_set(p, "listing", listing)
        if licence is not None:
            p = _rocrate_part_set(p, "licence", licence_pairs)
        if paper is not None:
            p = _rocrate_part_set(p, "paper", paper)
        if name is not None:
            p["name"] = name
        # the tasks alone, found in the files of the folder that the parts list: a description
        # made without them gets them without running the checks
        if is_true(tasks):
            if not isinstance(repo_dir, str | os.PathLike) or not os.path.isdir(repo_dir):
                raise ValueError(
                    "With `checks = FALSE`, `tasks = TRUE` needs `repo_dir`, the folder of the "
                    "repository's files"
                )
            listed = _rocrate_part(p, "files")["path"].tolist()
            p = _rocrate_part_set(p, "tasks", find_tasks(os.path.realpath(repo_dir), listed))

    # the funding the paper states, as FAIR_repo() finds it
    if paper is not None:
        from metacheck.fair.metadata import _FAIR_repo_funding
        from metacheck.module import module_run

        try:
            fc = module_run(paper, "funding_check")
        except Exception:
            fc = None
        p = _rocrate_part_set(p, "funding", _FAIR_repo_funding(paper, {"funding_check": fc}))
    elif is_true(checks):
        p = _rocrate_part_set(p, "funding", None)

    out_path = _repo_metadata_from_parts(p, output_dir_s, psychds=psychds, own=own, quiet=quiet)
    if parts is not None:
        _rocrate_parts_save(p, parts)
    return out_path
