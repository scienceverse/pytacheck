"""Helper for the ``scale_check`` built-in module (port of ``R/scale-check.R``)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from metacheck._values import as_int, as_str, is_missing

if TYPE_CHECKING:
    import pandas as pd

__all__ = ["_scale_check_result"]

_NA_REPLACE = {
    "scales_n": 0,
    "scales_recognised_n": 0,
    "scales_not_recognised_n": 0,
    "rating_files_no_scale_n": 0,
}


def _first_paper_id(paper: Any, *dfs: Any) -> str | None:
    """First paper_id from *paper* or fallback data frames (port of ``.first_paper_id()``)."""
    import pandas as pd

    from metacheck.papers.tables import paper_id

    ids: list[str] = list(paper_id(paper)) if paper is not None else []
    for df in dfs:
        if ids:
            break
        if isinstance(df, pd.DataFrame) and "paper_id" in df.columns:
            seen: list[str] = []
            for v in df["paper_id"].tolist():
                s = as_str(v)
                if s is not None and s not in seen:
                    seen.append(s)
            ids = seen
    return ids[0] if ids else None


def _col_chr(df: pd.DataFrame, col: str, n: int) -> list[str | None]:
    if col not in df.columns:
        return [None] * n
    return [as_str(v) for v in df[col].tolist()]


def _scale_check_result(paper: Any, found: Mapping[str, Any]) -> dict[str, Any]:
    """Assemble the output dict of the ``scale_check`` module.

    Port of ``R/scale-check.R::.scale_check_result()``. *found* holds
    ``codebook_check``'s scale results (``scale_groups``, ``scale_report``,
    ``scales_osd``, ``scale_unassigned``, ``scale_groups_dropped``).
    """
    import pandas as pd

    groups = found.get("scale_groups")
    unassigned = found.get("scale_unassigned")
    raw_lines = found.get("scale_report")
    lines: list[Any] = list(raw_lines) if raw_lines is not None else []

    # codebook_check's note that it found no set of columns, which it gives
    # without an LLM, is no finding
    drop_idx: set[int] = set()
    for idx, item in enumerate(lines):
        if isinstance(item, str) and item.startswith(
            "No set of columns in the data files was recognised as a scale"
        ):
            drop_idx.add(idx)
            if idx > 0 and lines[idx - 1] == "#### Scales":
                drop_idx.add(idx - 1)
    if drop_idx:
        lines = [item for idx, item in enumerate(lines) if idx not in drop_idx]

    n_groups = len(groups) if isinstance(groups, pd.DataFrame) else 0
    n_left = len(unassigned) if isinstance(unassigned, pd.DataFrame) else 0

    table = pd.DataFrame(
        {
            "paper_id": pd.Series([], dtype="string"),
            "source_file": pd.Series([], dtype="string"),
            "abbreviation": pd.Series([], dtype="string"),
            "n_columns": pd.Series([], dtype="Int64"),
            "scale": pd.Series([], dtype="string"),
            "confidence": pd.Series([], dtype="string"),
            "scale_source": pd.Series([], dtype="string"),
            "recognised": pd.Series([], dtype="boolean"),
        }
    )
    n_named = 0
    n_unsure = 0
    n_topic = 0
    n_orphan = 0

    if n_groups > 0:
        assert isinstance(groups, pd.DataFrame)
        g_scale = _col_chr(groups, "scale", n_groups)
        g_conf = _col_chr(groups, "confidence", n_groups)
        g_src = _col_chr(groups, "scale_source", n_groups)
        g_file = _col_chr(groups, "source_file", n_groups)
        g_pref = _col_chr(groups, "prefix", n_groups)

        named = [s is not None and s != "" for s in g_scale]
        unsure = [nm and c in ("medium", "low") for nm, c in zip(named, g_conf, strict=True)]
        # named after what the paper says is measured, not an instrument (#850)
        topic = [
            nm and not un and src == "topic"
            for nm, un, src in zip(named, unsure, g_src, strict=True)
        ]
        if "paper_id" in groups.columns:
            pids_col: list[str | None] = _col_chr(groups, "paper_id", n_groups)
        else:
            pid0 = _first_paper_id(paper, groups)
            pids_col = [pid0] * n_groups

        # a score whose scale has no set of item columns (as codebook_check reports it)
        if "totals_only" in groups.columns:
            totals = [
                (not is_missing(t) and bool(t)) and nm
                for t, nm in zip(groups["totals_only"].tolist(), named, strict=True)
            ]
        else:
            totals = [False] * n_groups
        have_items = {
            (pid, s.lower())
            for pid, s, t, nm in zip(pids_col, g_scale, totals, named, strict=True)
            if not t and nm and s is not None
        }
        orphan = [
            t and (s is None or (pid, s.lower()) not in have_items)
            for pid, t, s in zip(pids_col, totals, g_scale, strict=True)
        ]

        if "n_columns" in groups.columns:
            n_cols_list = [as_int(v) for v in groups["n_columns"].tolist()]
        elif "columns" in groups.columns:
            n_cols_list = [len(c) if c is not None else 0 for c in groups["columns"].tolist()]
        else:
            n_cols_list = [None] * n_groups

        recognised = [
            nm and not un and not tp and not orp
            for nm, un, tp, orp in zip(named, unsure, topic, orphan, strict=True)
        ]
        table = pd.DataFrame(
            {
                "paper_id": pd.Series(
                    [pd.NA if v is None else v for v in pids_col], dtype="string"
                ),
                "source_file": pd.Series(
                    [pd.NA if v is None else v for v in g_file], dtype="string"
                ),
                "abbreviation": pd.Series(
                    [pd.NA if v is None else v for v in g_pref], dtype="string"
                ),
                "n_columns": pd.Series(
                    [pd.NA if v is None else v for v in n_cols_list], dtype="Int64"
                ),
                "scale": pd.Series([pd.NA if v is None else v for v in g_scale], dtype="string"),
                "confidence": pd.Series(
                    [pd.NA if v is None else v for v in g_conf], dtype="string"
                ),
                "scale_source": pd.Series(
                    [pd.NA if v is None else v for v in g_src], dtype="string"
                ),
                "recognised": pd.Series(recognised, dtype="boolean"),
            }
        )
        n_named = sum(named)
        n_unsure = sum(unsure)
        n_topic = sum(tp and not orp for tp, orp in zip(topic, orphan, strict=True))
        n_orphan = sum(orphan)

    n_unnamed = n_groups - n_named
    could_be = n_unnamed + n_unsure + n_topic + n_orphan + n_left

    def s_pl(n: int) -> str:
        return "" if n == 1 else "s"

    if n_groups == 0 and n_left == 0:
        tl = "info" if lines else "na"
        summary_text = "We found no columns in the shared data that could be the items of a scale."
    elif could_be == 0:
        tl = "green"
        summary_text = (
            f"We found {n_groups:d} scale{s_pl(n_groups)} in the shared data, "
            "each matched to a named instrument."
        )
    else:
        tl = "yellow"
        what: list[str] = []
        if n_unnamed > 0:
            what.append(f"{n_unnamed:d} set{s_pl(n_unnamed)} of columns that we could not name")
        if n_unsure > 0:
            what.append(f"{n_unsure:d} scale{s_pl(n_unsure)} named with medium or low confidence")
        if n_topic > 0:
            what.append(
                f"{n_topic:d} scale{s_pl(n_topic)} named after what "
                f"{'it' if n_topic == 1 else 'they'} measure{'s' if n_topic == 1 else ''}, "
                "not after an instrument"
            )
        if n_orphan > 0:
            what.append(f"{n_orphan:d} score{s_pl(n_orphan)} without item columns")
        if n_left > 0:
            what.append(f"{n_left:d} file{s_pl(n_left)} with rating columns in no scale")
        n_found = n_groups - n_unnamed
        summary_text = (
            f"We found {n_found:d} scale{s_pl(n_found)} in the shared data, and columns that "
            f"could be a scale but were not recognised as one: {', '.join(what)}."
        )

    ids: list[str | None] = []
    seen_ids: set[str | None] = set()
    for v in table["paper_id"].tolist():
        key = None if is_missing(v) else str(v)
        if key not in seen_ids:
            seen_ids.add(key)
            ids.append(key)
    has_unassigned_pids = (
        isinstance(unassigned, pd.DataFrame)
        and len(unassigned) > 0
        and "paper_id" in unassigned.columns
    )
    if has_unassigned_pids:
        assert isinstance(unassigned, pd.DataFrame)
        for v in unassigned["paper_id"].tolist():
            key = None if is_missing(v) else str(v)
            if key not in seen_ids:
                seen_ids.add(key)
                ids.append(key)
    if not ids:
        ids = [_first_paper_id(paper, groups)]

    tbl_pids = [None if is_missing(v) else str(v) for v in table["paper_id"].tolist()]
    tbl_rec = [bool(v) if not is_missing(v) else False for v in table["recognised"].tolist()]

    if n_groups > 0:
        scales_n = [float(sum(1 for p in tbl_pids if p == pid)) for pid in ids]
        scales_rec = [
            float(sum(1 for p, r in zip(tbl_pids, tbl_rec, strict=True) if p == pid and r))
            for pid in ids
        ]
    else:
        scales_n = [0.0] * len(ids)
        scales_rec = [0.0] * len(ids)
    scales_not_rec = [a - b for a, b in zip(scales_n, scales_rec, strict=True)]

    if has_unassigned_pids:
        assert isinstance(unassigned, pd.DataFrame)
        u_pids = [None if is_missing(v) else str(v) for v in unassigned["paper_id"].tolist()]
        rating_no_scale = [sum(1 for p in u_pids if p == pid) for pid in ids]
    else:
        rating_no_scale = [n_left] * len(ids)

    summary_table = pd.DataFrame(
        {
            "paper_id": pd.Series([pd.NA if v is None else v for v in ids], dtype="string"),
            "scales_n": pd.Series(scales_n, dtype="float64"),
            "scales_recognised_n": pd.Series(scales_rec, dtype="float64"),
            "scales_not_recognised_n": pd.Series(scales_not_rec, dtype="float64"),
            "rating_files_no_scale_n": pd.Series(rating_no_scale, dtype="Int64"),
        }
    )

    return {
        "table": table,
        "scales_osd": found.get("scales_osd"),
        "scale_unassigned": unassigned,
        "scale_groups_dropped": found.get("scale_groups_dropped"),
        "summary_table": summary_table,
        "na_replace": dict(_NA_REPLACE),
        "traffic_light": tl,
        "report": lines,
        "summary_text": summary_text,
    }
