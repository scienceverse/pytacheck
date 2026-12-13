"""Page numbers and opt-in PDF bounding-box highlights for bibr ``Paper`` objects.

Maps sentences (``text_id``) and floats (``figure_id`` / ``table_id``) to their
1-based PDF ``page_number`` and, when bibr was run with
``include_region_meta=True``, to PDF bounding boxes from
``extraction.text_regions``, ``extraction.float_parts``, and
``extraction.pages``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import pandas as pd

from metacheck.papers.model import Paper, PaperList

__all__ = [
    "attach_page_numbers",
    "float_page_map",
    "float_regions",
    "page_number_map",
    "pdf_highlights",
    "region_map",
]


def _papers(paper: Any) -> list[Paper]:
    if isinstance(paper, Paper):
        return [paper]
    if isinstance(paper, PaperList):
        return list(paper)
    if isinstance(paper, list | tuple) and all(isinstance(p, Paper) for p in paper):
        return list(paper)
    return []


def _as_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        if pd.isna(value):
            return None
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        if pd.isna(value):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _valid_bbox(bbox: Any) -> list[float] | None:
    if not isinstance(bbox, list | tuple) or len(bbox) != 4:
        return None
    vals = [_as_float(v) for v in bbox]
    if any(v is None for v in vals):
        return None
    return [float(v) for v in vals if v is not None]


def _norm_bbox(
    bbox: list[float] | None, width: float | None, height: float | None
) -> list[float] | None:
    if bbox is None or width is None or height is None or width <= 0 or height <= 0:
        return None
    x0, y0, x1, y1 = bbox
    return [
        round(x0 / width, 6),
        round(y0 / height, 6),
        round(x1 / width, 6),
        round(y1 / height, 6),
    ]


def _page_dims(paper: Paper) -> dict[int, tuple[float, float]]:
    """Map 1-based ``page_number`` -> ``(width, height)`` in PDF points from ``extraction.pages``."""
    ext = paper.get("extraction")
    if not isinstance(ext, Mapping):
        return {}
    pages = ext.get("pages")
    if not isinstance(pages, list):
        return {}
    dims: dict[int, tuple[float, float]] = {}
    for row in pages:
        if not isinstance(row, Mapping):
            continue
        pn = _as_int(row.get("page_number"))
        w = _as_float(row.get("width"))
        h = _as_float(row.get("height"))
        if pn is not None and w is not None and h is not None and w > 0 and h > 0:
            dims[pn] = (w, h)
    return dims


def page_number_map(paper: Any) -> dict[tuple[str, int], int]:
    """Map ``(paper_id, text_id)`` -> 1-based ``page_number``.

    Reads ``text.page_number`` first and falls back to
    ``extraction.text_regions[].page_number`` when present.
    """
    out: dict[tuple[str, int], int] = {}
    for p in _papers(paper):
        pid = str(p.paper_id)
        tx = p.get("text")
        if (
            isinstance(tx, pd.DataFrame)
            and len(tx)
            and {"text_id", "page_number"} <= set(tx.columns)
        ):
            for tid_raw, pn_raw in zip(
                tx["text_id"].tolist(), tx["page_number"].tolist(), strict=True
            ):
                tid = _as_int(tid_raw)
                pn = _as_int(pn_raw)
                if tid is not None and pn is not None:
                    out.setdefault((pid, tid), pn)
        ext = p.get("extraction")
        if isinstance(ext, Mapping):
            tr = ext.get("text_regions")
            if isinstance(tr, list):
                for row in tr:
                    if not isinstance(row, Mapping):
                        continue
                    tid = _as_int(row.get("text_id"))
                    pn = _as_int(row.get("page_number"))
                    if tid is not None and pn is not None:
                        out.setdefault((pid, tid), pn)
    return out


def float_page_map(paper: Any) -> dict[tuple[str, str, int], int]:
    """Map ``(paper_id, kind, float_id)`` (``kind`` in ``"figure"``/``"table"``) -> ``page_number``."""
    out: dict[tuple[str, str, int], int] = {}
    text_pages = page_number_map(paper)
    for p in _papers(paper):
        pid = str(p.paper_id)
        for kind, id_col in (("figure", "figure_id"), ("table", "table_id")):
            df = p.get(kind)
            if not isinstance(df, pd.DataFrame) or not len(df) or id_col not in df.columns:
                continue
            pns = df["page_number"].tolist() if "page_number" in df.columns else [None] * len(df)
            tids = df["text_id"].tolist() if "text_id" in df.columns else [None] * len(df)
            for fid_raw, pn_raw, tid_raw in zip(df[id_col].tolist(), pns, tids, strict=True):
                fid = _as_int(fid_raw)
                if fid is None:
                    continue
                pn = _as_int(pn_raw)
                if pn is None:
                    tid = _as_int(tid_raw)
                    if tid is not None:
                        pn = text_pages.get((pid, tid))
                if pn is not None:
                    out.setdefault((pid, kind, fid), pn)
        ext = p.get("extraction")
        if isinstance(ext, Mapping):
            fparts = ext.get("float_parts")
            if isinstance(fparts, list):
                for row in fparts:
                    if not isinstance(row, Mapping):
                        continue
                    otype = row.get("object_type")
                    oid = _as_int(row.get("object_id"))
                    pn = _as_int(row.get("page_number"))
                    if isinstance(otype, str) and oid is not None and pn is not None:
                        out.setdefault((pid, otype, oid), pn)
    return out


def region_map(paper: Any) -> dict[tuple[str, int], dict[str, Any]]:
    """Map ``(paper_id, text_id)`` -> PDF region metadata (``page_number``, ``bbox``, ``norm_bbox``).

    Populated when bibr was run with ``include_region_meta=True``.
    """
    out: dict[tuple[str, int], dict[str, Any]] = {}
    for p in _papers(paper):
        pid = str(p.paper_id)
        ext = p.get("extraction")
        if not isinstance(ext, Mapping):
            continue
        tr = ext.get("text_regions")
        if not isinstance(tr, list):
            continue
        dims = _page_dims(p)
        for row in tr:
            if not isinstance(row, Mapping):
                continue
            tid = _as_int(row.get("text_id"))
            if tid is None:
                continue
            pn = _as_int(row.get("page_number"))
            bbox = _valid_bbox(row.get("bbox"))
            pw, ph = dims.get(pn, (None, None)) if pn is not None else (None, None)
            out[(pid, tid)] = {
                "page_number": pn,
                "bbox": bbox,
                "page_width": pw,
                "page_height": ph,
                "norm_bbox": _norm_bbox(bbox, pw, ph),
                "region_type": row.get("region_type"),
            }
    return out


def float_regions(paper: Any) -> dict[tuple[str, str, int], list[dict[str, Any]]]:
    """Map ``(paper_id, object_type, object_id)`` -> list of PDF highlight boxes from ``extraction.float_parts``."""
    out: dict[tuple[str, str, int], list[dict[str, Any]]] = {}
    for p in _papers(paper):
        pid = str(p.paper_id)
        ext = p.get("extraction")
        if not isinstance(ext, Mapping):
            continue
        fparts = ext.get("float_parts")
        if not isinstance(fparts, list):
            continue
        dims = _page_dims(p)
        for row in fparts:
            if not isinstance(row, Mapping):
                continue
            otype = row.get("object_type")
            oid = _as_int(row.get("object_id"))
            if not isinstance(otype, str) or oid is None:
                continue
            pn = _as_int(row.get("page_number"))
            bbox = _valid_bbox(row.get("bbox"))
            pw, ph = dims.get(pn, (None, None)) if pn is not None else (None, None)
            out.setdefault((pid, otype, oid), []).append(
                {
                    "part_index": _as_int(row.get("part_index")),
                    "page_number": pn,
                    "bbox": bbox,
                    "page_width": pw,
                    "page_height": ph,
                    "norm_bbox": _norm_bbox(bbox, pw, ph),
                }
            )
    return out


def attach_page_numbers(
    table: pd.DataFrame, paper: Any, *, include_bbox: bool = False
) -> pd.DataFrame:
    """Return a copy of *table* with ``page_number`` (and optional ``bbox``/``norm_bbox``) attached.

    Matches rows using ``text_id`` (or ``first_text_id``), or ``kind`` + ``float_id``
    for float tables. Leaves existing ``page_number`` values intact when already populated.
    """
    if not isinstance(table, pd.DataFrame):
        raise TypeError("table must be a pandas DataFrame")
    out = table.copy()
    if len(out) == 0:
        if "page_number" not in out.columns:
            out["page_number"] = pd.Series([], dtype="Int64")
        if include_bbox:
            out["bbox"] = pd.Series([], dtype=object)
            out["norm_bbox"] = pd.Series([], dtype=object)
        return out

    papers = _papers(paper)
    default_pid = str(papers[0].paper_id) if len(papers) == 1 else ""
    pids = (
        [str(v) if not pd.isna(v) else default_pid for v in out["paper_id"].tolist()]
        if "paper_id" in out.columns
        else [default_pid] * len(out)
    )
    t_pages = page_number_map(paper)
    f_pages = float_page_map(paper)
    regions = region_map(paper) if include_bbox else {}
    f_regs = float_regions(paper) if include_bbox else {}

    tid_col = (
        "text_id"
        if "text_id" in out.columns
        else "first_text_id"
        if "first_text_id" in out.columns
        else None
    )
    has_floats = {"kind", "float_id"} <= set(out.columns)
    existing_pn = out["page_number"].tolist() if "page_number" in out.columns else [None] * len(out)
    tids = out[tid_col].tolist() if tid_col is not None else [None] * len(out)
    kinds = out["kind"].tolist() if has_floats else [None] * len(out)
    fids = out["float_id"].tolist() if has_floats else [None] * len(out)

    pages: list[int | None] = []
    bboxes: list[list[float] | None] = []
    norm_bboxes: list[list[float] | None] = []
    for pid, pn_cur, tid_raw, kind_raw, fid_raw in zip(
        pids, existing_pn, tids, kinds, fids, strict=True
    ):
        pn = _as_int(pn_cur)
        bbox: list[float] | None = None
        nbbox: list[float] | None = None
        tid = _as_int(tid_raw)
        if pn is None and has_floats and isinstance(kind_raw, str):
            fid = _as_int(fid_raw)
            if fid is not None:
                pn = f_pages.get((pid, kind_raw, fid))
                if include_bbox:
                    parts = f_regs.get((pid, kind_raw, fid))
                    if parts:
                        bbox = parts[0]["bbox"]
                        nbbox = parts[0]["norm_bbox"]
        if tid is not None:
            if pn is None:
                pn = t_pages.get((pid, tid))
            if include_bbox and bbox is None:
                reg = regions.get((pid, tid))
                if reg is not None:
                    bbox = reg["bbox"]
                    nbbox = reg["norm_bbox"]
        pages.append(pn)
        if include_bbox:
            bboxes.append(bbox)
            norm_bboxes.append(nbbox)

    out["page_number"] = pd.Series(pages, index=out.index, dtype="Int64")
    if include_bbox:
        out["bbox"] = pd.Series(bboxes, index=out.index, dtype=object)
        out["norm_bbox"] = pd.Series(norm_bboxes, index=out.index, dtype=object)
    return out


def _snippet(row: Mapping[Any, Any]) -> str | None:
    for col in ("text", "raw", "statement", "caption", "reference", "href", "label"):
        val = row.get(col)
        if isinstance(val, str) and val.strip():
            s = " ".join(val.split())
            return s if len(s) <= 200 else s[:199] + "…"
    return None


def pdf_highlights(output: Any, paper: Any) -> list[dict[str, Any]]:
    """Build JSON-serializable PDF highlight annotations from module output(s) and *paper*.

    Accepts a single :class:`~metacheck.module.ModuleOutput`, a :class:`~metacheck.report.ReportOutput`,
    a sequence of module outputs, or a ``DataFrame`` containing ``text_id`` / ``float_id``.
    Includes ``page_number`` whenever available and ``bbox`` / ``norm_bbox`` / page dimensions
    when *paper* was extracted with ``include_region_meta=True``.
    """
    from metacheck.module import ModuleOutput

    def _extract_item(
        obj: Any, fallback_name: str | None = None
    ) -> tuple[str | None, str | None, pd.DataFrame] | None:
        if isinstance(obj, ModuleOutput):
            tbl = obj.get("table")
            if isinstance(tbl, pd.DataFrame):
                name = str(obj.module) if obj.module else fallback_name
                return (name, obj.traffic_light, tbl)
        elif isinstance(obj, Mapping):
            tbl = obj.get("table")
            if isinstance(tbl, pd.DataFrame):
                name = str(obj["module"]) if obj.get("module") else fallback_name
                tl_v = str(obj["traffic_light"]) if obj.get("traffic_light") else None
                return (name, tl_v, tbl)
        return None

    items: list[tuple[str | None, str | None, pd.DataFrame]] = []
    if isinstance(output, pd.DataFrame):
        items.append((None, None, output))
    elif (single := _extract_item(output)) is not None:
        items.append(single)
    elif isinstance(output, Mapping):
        nested = (
            output["module_output"] if isinstance(output.get("module_output"), Mapping) else output
        )
        for k, v in nested.items():
            found = _extract_item(v, fallback_name=str(k))
            if found is not None:
                items.append(found)
    elif isinstance(output, Sequence) and not isinstance(output, str | bytes):
        for elem in output:
            found = _extract_item(elem)
            if found is not None:
                items.append(found)

    papers = _papers(paper)
    default_pid = str(papers[0].paper_id) if len(papers) == 1 else ""
    t_pages = page_number_map(paper)
    f_pages = float_page_map(paper)
    regions = region_map(paper)
    f_regs = float_regions(paper)
    dims_by_pid = {str(p.paper_id): _page_dims(p) for p in papers}

    highlights: list[dict[str, Any]] = []
    for mod_name, tl, df in items:
        if not len(df):
            continue
        for r in df.to_dict("records"):
            pid_raw = r.get("paper_id")
            pid = str(pid_raw) if pid_raw is not None and not pd.isna(pid_raw) else default_pid
            tid = _as_int(r.get("text_id") if "text_id" in r else r.get("first_text_id"))
            kind = r.get("kind") if isinstance(r.get("kind"), str) else None
            fid = _as_int(r.get("float_id")) if kind else None

            pn = _as_int(r.get("page_number"))
            bbox: list[float] | None = None
            nbbox: list[float] | None = None
            pw: float | None = None
            ph: float | None = None

            if kind and fid is not None:
                if pn is None:
                    pn = f_pages.get((pid, kind, fid))
                parts = f_regs.get((pid, kind, fid))
                if parts:
                    pn = pn or parts[0]["page_number"]
                    bbox = parts[0]["bbox"]
                    nbbox = parts[0]["norm_bbox"]
                    pw = parts[0]["page_width"]
                    ph = parts[0]["page_height"]
            if tid is not None:
                if pn is None:
                    pn = t_pages.get((pid, tid))
                reg = regions.get((pid, tid))
                if reg is not None and bbox is None:
                    pn = pn or reg["page_number"]
                    bbox = reg["bbox"]
                    nbbox = reg["norm_bbox"]
                    pw = reg["page_width"]
                    ph = reg["page_height"]
            if pn is None and bbox is None:
                continue
            if pn is not None and (pw is None or ph is None):
                pw, ph = dims_by_pid.get(pid, {}).get(pn, (None, None))
            highlights.append(
                {
                    "paper_id": pid,
                    "module": mod_name,
                    "traffic_light": tl,
                    "page_number": pn,
                    "bbox": bbox,
                    "norm_bbox": nbbox,
                    "page_width": pw,
                    "page_height": ph,
                    "text_id": tid,
                    "snippet": _snippet(r),
                }
            )
    return highlights
