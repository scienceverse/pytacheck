"""Psych-DS Check (port of ``inst/modules/psychds_check.R``).

The module compares a repository's files (as classified by ``data_check``)
with the Psych-DS 1.5 dataset layout: which required items are present,
which files would have to move, the target file tree, and suggestions.
It only *checks*; nothing on disk is changed.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from typing import Any

import pandas as pd

from metacheck._r import plural, r_sort_key
from metacheck._values import as_str
from metacheck.datacheck.psychds import (
    _backslash_to_slash,
    _is_true,
    _paste,
    _tolower,
    file_plan,
    plan_table,
)
from metacheck.module import module
from metacheck.report import scroll_table

_NA_REPLACE = {
    "required_met": 0.0,
    "required_missing": 0.0,
    "recommended_met": 0.0,
    "recommended_missing": 0.0,
    "misplaced_n": 0.0,
}

_EMPTY_TEXT = "We found no repository files to check for Psych-DS compliance."
_COMPLIANT_TEXT = "This repository already contains the files required for a Psych-DS dataset."
_MISSING_SPAN = '<span style="color:#c0392b">'
_TREE_INTRO = (
    "The tree below shows the Psych-DS layout this repository should have. Files in "
    f"{_MISSING_SPAN}red</span> are missing (`dataset_description.json` is required, `README` "
    "and `CHANGES` are recommended); files annotated *(move from ...)* or *(save as CSV from "
    "...)* exist but are in another place or format."
)
# (item, detail) of the required / recommended Psych-DS items, in R's order
_REQUIRED = (
    (
        "dataset_description.json",
        "Root metadata file describing the dataset (required).",
    ),
    (
        "data/ directory with data files",
        "At least one machine-readable data file under data/ (required).",
    ),
    (
        "describable variables (variableMeasured)",
        "Data files must have columns that can be read, so that variableMeasured can list them "
        "(required). This check does not read dataset_description.json, so it cannot say whether "
        "they are listed there.",
    ),
)
_RECOMMENDED = (
    ("README", "A README at the repository root (recommended)."),
    ("CHANGES", "A CHANGES file logging dataset versions (recommended)."),
    (
        "variable descriptions",
        "Codebook descriptions for variables improve reuse (recommended; see codebook_check).",
    ),
)


# -- the target tree ---------------------------------------------------------------


def _esc(x: str) -> str:
    x = x.replace("&", "&amp;")
    x = x.replace("<", "&lt;")
    return x.replace(">", "&gt;")


def psychds_tree_html(nodes: pd.DataFrame | None) -> str:
    """Render target paths as an HTML ``<pre>`` tree.

    Port of the module-local ``psychds_tree_html()`` in
    ``inst/modules/psychds_check.R``. *nodes* has columns ``path``,
    ``status`` (``"present"``, ``"move"``, ``"missing"`` or
    ``"present-scaffold"``) and ``note``. Missing leaves are shown in red and
    moved leaves carry their note; directories come first, then names in
    case-insensitive order.
    """
    # a file with neither name nor path has no place in the tree
    if nodes is not None and len(nodes):
        has_path = [as_str(v) not in (None, "") for v in nodes["path"].tolist()]
        nodes = nodes[has_path]
    if nodes is None or len(nodes) == 0:
        return ""
    paths = [as_str(v) for v in nodes["path"].tolist()]
    statuses = [as_str(v) for v in nodes["status"].tolist()]
    notes = (
        [as_str(v) for v in nodes["note"].tolist()]
        if "note" in nodes.columns
        else [""] * len(paths)
    )
    # nodes[!duplicated(nodes$path), ]
    seen: set[Any] = set()
    keep: list[int] = []
    for i, p in enumerate(paths):
        if p not in seen:
            seen.add(p)
            keep.append(i)
    norm = [_backslash_to_slash(paths[i]) for i in keep]
    # strsplit(norm, "/", fixed = TRUE), empty components dropped. An empty
    # path fails R's vapply(subset, x[[1]]) before anything is drawn; an NA
    # path is a top-level head whose `status_of[[NA]]` lookup fails later on.
    keys = [p for p in norm if p is not None]
    parts_list = [[s for s in p.split("/") if s] for p in keys]
    if len(keys) < len(norm) or not all(parts_list):
        raise IndexError("subscript out of bounds")
    # setNames(...)[[full]]: the first element with that name
    status_of: dict[str, str | None] = {}
    note_of: dict[str, str | None] = {}
    for p, i in zip(keys, keep, strict=True):
        status_of.setdefault(p, statuses[i])
        note_of.setdefault(p, notes[i])

    lines: list[str] = []

    def walk(subset: list[list[str]], parents: str, prefix: str = "") -> None:
        # the tails under each head, heads in order of first appearance
        tails_of: dict[str, list[list[str]]] = {}
        for x in subset:
            tails_of.setdefault(x[0], []).append(x[1:])
        has_child = {h: any(tails) for h, tails in tails_of.items()}
        # order(!has_child, tolower(order_heads)): directories first, stable
        order_heads = sorted(tails_of, key=lambda h: (not has_child[h], r_sort_key(_tolower(h))))
        n_heads = len(order_heads)
        for i, h in enumerate(order_heads):
            is_last = i == n_heads - 1
            child_exists = has_child[h]
            branch = "└── " if is_last else "├── "
            next_prefix = prefix + ("    " if is_last else "│   ")

            full = f"{parents}/{h}" if parents else h
            label = h + ("/" if child_exists else "")
            st = status_of.get(full, "")
            note = note_of.get(full, "")

            if st == "missing":
                styled = f"{_MISSING_SPAN}{_esc(label)}  ← missing</span>"
            elif st == "move" and note != "":
                # nzchar(NA) is TRUE and sprintf() prints an NA note as "NA"
                styled = f'{_esc(label)} <span style="color:#b9770e">({_esc(_paste(note))})</span>'
            else:
                styled = _esc(label)

            lines.append(_esc(prefix) + branch + styled)
            if child_exists:
                walk([t for t in tails_of[h] if t], full, next_prefix)

    walk(parts_list, "")
    return '<pre style="line-height:1.4">\n' + "\n".join(lines) + "\n</pre>"


# -- the module --------------------------------------------------------------------


def _pid(paper: Any, *dfs: pd.DataFrame | None) -> str | None:
    """R ``.pid()``: the paper's (first) ID, else the first ``paper_id`` of *dfs*.

    ``paper = None`` (local files only) takes the ID from *dfs* (R's
    ``paper_id(NULL)`` stops the module).
    """
    from metacheck.papers.tables import paper_id

    ids: list[Any] = list(paper_id(paper)) if paper is not None else []
    for df in dfs:
        if len(ids) > 0:
            break
        if isinstance(df, pd.DataFrame) and "paper_id" in df.columns:
            ids = list(dict.fromkeys(as_str(v) for v in df["paper_id"].tolist()))
    return None if len(ids) == 0 else as_str(ids[0])


_COUNT_NAMES = (
    "required_met",
    "required_missing",
    "recommended_met",
    "recommended_missing",
    "misplaced_n",
)


def _summary(rows: Sequence[tuple[str | None, Sequence[int]]]) -> pd.DataFrame:
    """One summary row per ``(paper_id, counts)``."""
    data: dict[str, Any] = {"paper_id": pd.array([r[0] for r in rows], dtype="string")}
    for k, name in enumerate(_COUNT_NAMES):
        data[name] = pd.array([r[1][k] for r in rows], dtype="Int64")
    return pd.DataFrame(data)


def _subset(df: Any, pid: str) -> Any:
    """The rows of *df* that belong to paper *pid* (``df`` itself without a ``paper_id``)."""
    if not isinstance(df, pd.DataFrame) or "paper_id" not in df.columns:
        return df
    keep = [as_str(v) == pid for v in df["paper_id"].tolist()]
    return df.loc[keep].reset_index(drop=True)


def _data_check_outputs(
    paper: Any,
    local_path: Any,
    local_only: bool,
    model: Any,
    params: Mapping[str, Any] | None,
    cache: Any,
    skip_on_api_limit: bool,
    llm: bool | None = None,
) -> tuple[Any, Any, Any, Any]:
    """``structure``/``table``/``group_no_evidence``/``count_refused`` of a chained or fresh
    ``data_check``."""
    from metacheck.module import get_prev_outputs, module_run

    structure_df = get_prev_outputs("data_check", "structure")
    columns_df = get_prev_outputs("data_check", "table")
    group_no_evidence = get_prev_outputs("data_check", "group_no_evidence")
    # repositories data_check refused for their number of files (#706)
    count_refused = get_prev_outputs("data_check", "count_refused")
    mo: Any = None
    if structure_df is None:
        # data_check did not run earlier in this chain: run it now, forwarding
        # this call's own cache/skip_on_api_limit/llm settings
        if model is None:
            from metacheck.llm.core import llm_model

            model = llm_model()
        args: dict[str, Any] = {}
        if local_path is not None:
            args["local_path"] = local_path
        args.update(
            local_only=local_only,
            model=model,
            params=dict(params or {}),
            cache=cache,
            skip_on_api_limit=skip_on_api_limit,
            llm=llm,
        )
        mo = module_run(paper, "data_check", **args)
        structure_df = mo.get("structure")
        columns_df = mo.table
        group_no_evidence = mo.get("group_no_evidence")
    if count_refused is None and mo is not None:
        count_refused = mo.get("count_refused")
    return structure_df, columns_df, group_no_evidence, count_refused


@module(
    title="Psych-DS Check",
    description="""
        This module checks how close a repository is to the
        [Psych-DS](https://psych-ds.github.io/) machine-readable dataset standard. It
        reports which required files are missing, which existing files are in the
        wrong place, shows the file tree the repository *should* have (with missing
        items highlighted), and gives concrete suggestions for reaching compliance.
    """,
    details="""
        Psych-DS 1.5 expects, at minimum, a root `dataset_description.json` metadata
        file, a `data/` directory, and at least one `*_data.csv` file; it recommends
        a `README`, a `CHANGES` file, and conventional subdirectories (`analysis/`,
        `materials/`, `documentation/`). This module
        compares those
        expectations against the repository's actual files, using the classification
        and columns from `data_check` and the variable documentation from
        `codebook_check`.

        Each repository file is mapped to its Psych-DS destination by type: data →
        `data/` (a file already named like `study-1_data.csv` keeps its name, others
        become `study-<name>_data.csv`), code → `analysis/`, materials → `materials/`,
        documentation (codebooks included) → `documentation/`, unknown → `unknown/` (a
        visible junk drawer for files `data_check` could not place at all — rename
        the file to include a data/code/materials/output/documentation keyword to
        get it classified). The readme (`doc_role == "readme"`), licence,
        `CHANGES` and `dataset_description.json` go to the dataset root. The module then
        renders the target tree, marking files that are **present**, **missing**
        (required but absent — shown in red), or **misplaced** (present but at the
        wrong path — shown at the target location annotated with their current
        location).

        `data_check` assigns every file except the collection-level root README/
        `ro-crate-metadata.json` to exactly one study group — deterministically
        where path/repository/code-reference evidence allows, and via an LLM only
        for the residual cases (see `data_group_llm()`). A multi-study repository is
        modelled with a `study-<group>/` directory per study (each a complete
        Psych-DS dataset); only the root readme and ro-crate metadata sit at the
        collection root beside them. When no evidence at all names a study (no
        path/repository split and no LLM), a single-rooted tree is shown together
        with a note that subgrouping could not be detected. A materials or
        documentation file genuinely reused across studies is still owned by
        exactly one study; a future converter could write the others a reference
        to it (not a copy) instead of duplicating it. The plan itself is
        `psychds_file_plan()`, which `reproducibility_check` uses too.

        This module only *checks* compliance; it does not modify the repository.
        Generating a compliant copy is not yet implemented.
    """,
    keywords=["results"],
    requires=["network", "llm"],
    author=["Daniel Lakens <D.Lakens@tue.nl>"],
    params={
        # line breaks as in the roxygen block, which module_help() prints
        "paper": "a paper object or paperlist object, or NULL to check local\n"
        "files only (see [test_paper()])",
        "local_path": "optional path to a local directory, passed through to\n"
        "`data_check` / `repo_check` when their output is not already available",
        "local_only": "if TRUE, skip online repository lookups (see `repo_check`)",
        "model": "the LLM model name (`provider/model`, for example `groq/openai/gpt-oss-20b`) used only when\n`llm_use(TRUE)`",
        "params": "a named list passed to `llm()`, used only when `llm_use(TRUE)`",
        "llm": "whether this check may use the language model (TRUE or FALSE). The default copies the global setting `llm_use()`; give TRUE or FALSE to set it for this check only. A check that this check starts itself gets the same value",
    },
)
def psychds_check(
    paper: Any,
    local_path: str | os.PathLike[str] | None = None,
    local_only: bool = False,
    model: str | None = None,
    params: Mapping[str, Any] | None = None,
    cache: Any = False,
    skip_on_api_limit: bool = False,
    llm: bool | None = None,
) -> dict[str, Any]:
    """Port of inst/modules/psychds_check.R::psychds_check().

    Reads ``data_check``'s ``structure``/``table``/``group_no_evidence`` from
    the current chain (running ``data_check`` with *local_path*,
    *local_only*, *model*, *params*, *cache*, *skip_on_api_limit* and *llm*
    when it has not run yet) and ``codebook_check``'s ``table`` when available.
    ``model=None`` means ``llm_model()``, R's default.
    """
    from metacheck.module import get_prev_outputs

    # 1. Inputs from data_check (+ codebook_check for documentation) ----------
    structure_df, columns_df, group_no_evidence, count_refused = _data_check_outputs(
        paper, local_path, local_only, model, params, cache, skip_on_api_limit, llm=llm
    )
    no_evidence = _is_true(group_no_evidence)
    labels_df = get_prev_outputs("codebook_check", "table")

    if structure_df is None or len(structure_df) == 0:
        return _empty(_EMPTY_TEXT, _pid(paper, structure_df, columns_df), count_refused)

    # One paper's files are checked by _check_one(); a paper list is checked paper by paper.
    # Checked together, a list got one summary row for the first paper and 0 for the others
    # (U113).
    from metacheck.papers.model import is_paper_list
    from metacheck.papers.tables import paper_id

    all_ids = [str(as_str(v)) for v in paper_id(paper)] if is_paper_list(paper) else []
    by_paper = (
        len(all_ids) > 1
        and "paper_id" in structure_df.columns
        and any(as_str(v) in all_ids for v in structure_df["paper_id"].tolist())
    )
    if not by_paper:
        return _check_one(
            structure_df, columns_df, labels_df, no_evidence, _pid(paper, structure_df, columns_df)
        )

    # each paper from its own files, codebook columns and labels
    per: list[dict[str, Any]] = []
    for pid in all_ids:
        own = _subset(structure_df, pid)
        if len(own) == 0:
            per.append(_empty(_EMPTY_TEXT, pid, count_refused))
        else:
            per.append(
                _check_one(own, _subset(columns_df, pid), _subset(labels_df, pid), no_evidence, pid)
            )

    tables = []
    for pid, res in zip(all_ids, per, strict=True):
        tb = res["table"]
        if len(tb):
            tb = tb.copy()
            tb["paper_id"] = pd.array([pid] * len(tb), dtype="string")
            tables.append(tb)
    table = pd.concat(tables, ignore_index=True) if tables else pd.DataFrame()
    summary_table = pd.concat([res["summary_table"] for res in per], ignore_index=True)
    lights = [res["traffic_light"] for res in per]
    n_green = sum(x == "green" for x in lights)
    summary_text = (
        f"Of {len(per):d} papers, {n_green:d} already contain{plural(n_green, 's', '')} the "
        "files required for a Psych-DS dataset, "
        f"{sum(x == 'yellow' for x in lights):d} could be converted, "
        f"{sum(x == 'red' for x in lights):d} could not be converted yet, and "
        f"{sum(x == 'na' for x in lights):d} had no repository files to check."
    )
    # one section per paper; its own headings one level down
    report: list[Any] = []
    for pid, res in zip(all_ids, per, strict=True):
        r = res.get("report", res["summary_text"])
        r = [r] if isinstance(r, str) else list(r)
        report.append(f"#### Paper {pid}")
        report += [re.sub(r"^#### ", "##### ", x) if isinstance(x, str) else x for x in r]

    return {
        "table": table,
        "summary_table": summary_table,
        "na_replace": dict(_NA_REPLACE),
        "traffic_light": "info",
        "report": report,
        "summary_text": summary_text,
    }


def _empty(text: str, pid: str | None, count_refused: Any = None) -> dict[str, Any]:
    """The result of a paper with no repository files to check (yellow, naming them, when
    data_check refused a repository for its number of files, #706)."""
    from metacheck.modules._count_refused import _count_refused_note

    refused_note = _count_refused_note(text, count_refused)
    return {
        "table": pd.DataFrame(),
        "summary_table": _summary([(pid, [0] * 5)]),
        "na_replace": dict(_NA_REPLACE),
        "traffic_light": refused_note["traffic_light"] if refused_note else "na",
        "summary_text": refused_note["summary_text"] if refused_note else text,
    }


def _check_one(
    structure_df: pd.DataFrame,
    columns_df: Any,
    labels_df: Any,
    no_evidence: bool,
    pid: str | None,
) -> dict[str, Any]:
    """The Psych-DS check of one paper's repository files (``check_one()`` in the R module)."""
    a = _assess(structure_df, columns_df, labels_df)
    n_files = a["n_files"]
    req_met, rec_met = a["req_met"], a["rec_met"]
    n_req_missing, n_rec_missing, n_misplaced = (
        a["n_req_missing"], a["n_rec_missing"], a["n_misplaced"]
    )  # fmt: skip
    has_dataset_desc, describable = a["has_dataset_desc"], a["describable"]
    n_documented = a["n_documented"]
    study_groups, multi_study = a["study_groups"], a["multi_study"]
    target_path, current_path, misplaced = a["target_path"], a["current_path"], a["misplaced"]
    is_excluded = a["is_excluded"]

    # 6. Build the required-vs-present tree ------------------------------------
    node_path: list[str | None] = []
    node_status: list[str | None] = []
    node_note: list[str | None] = []
    to_csv = a["to_csv"]
    for ex, tp, m, c, csv in zip(
        is_excluded, target_path, misplaced, current_path, to_csv, strict=True
    ):
        if ex:  # a file with no name has no place in the tree
            continue
        node_path.append(tp)
        node_status.append("move" if m else "present")
        prefix_note = "save as CSV from " if csv else "move from "
        node_note.append(f"{prefix_note}{_paste(c)}" if m else "")

    def scaffold(prefix: str = "", is_dataset: bool = True) -> list[tuple[str, bool]]:
        rows = [
            (f"{prefix}README", not a["has_readme"]),
            (f"{prefix}CHANGES", not a["has_changes"]),
        ]
        if is_dataset:
            lacks = a["lacks_desc"](prefix) if multi_study else not has_dataset_desc
            rows.insert(0, (f"{prefix}dataset_description.json", lacks))
        return rows

    if multi_study:
        scaffold_rows = [r for g in study_groups for r in scaffold(f"study-{g}/")]
        scaffold_rows += scaffold("", is_dataset=False)
    else:
        scaffold_rows = scaffold("")
    # only missing scaffolding is shown (present files already appear as files)
    for path, missing in scaffold_rows:
        if missing:
            node_path.append(path)
            node_status.append("missing")
            node_note.append("")
    tree_nodes = pd.DataFrame(
        {
            "path": pd.array(node_path, dtype="string"),
            "status": pd.array(node_status, dtype="string"),
            "note": pd.array(node_note, dtype="string"),
        }
    )
    tree_html = psychds_tree_html(tree_nodes)

    # 7. Suggestions ------------------------------------------------------------
    req_status = a["req_status"]
    rec_items = a["rec_items"]
    suggestions: list[str] = [
        f"**Add** {item} — {detail}"
        for (item, detail), st in zip(_REQUIRED, req_status, strict=True)
        if st == "missing"
    ]
    if n_misplaced > 0:
        mv = [i for i, m in enumerate(misplaced) if m]
        for i in mv[:5]:
            if to_csv[i]:
                suggestions.append(
                    f"**Save** the table in `{_paste(current_path[i])}` as a CSV file, "
                    f"`{_paste(target_path[i])}`, and keep the original next to it."
                )
            else:
                suggestions.append(
                    f"**Move** `{_paste(current_path[i])}` → `{_paste(target_path[i])}`."
                )
        if len(mv) > 5:
            more = len(mv) - 5
            suggestions.append(f"...and {more:d} more file{plural(more)} to relocate.")
    if a["labels_known"] and describable and n_documented < a["n_counted"]:
        suggestions.append(
            f"**Document** the {a['n_counted'] - n_documented:d} of {a['n_counted']:d} data "
            f"column{plural(a['n_counted'])} without a codebook description (see codebook_check)."
        )
    suggestions += [
        f"**Add** {item} — {detail}"
        for (item, detail), met in zip(rec_items, rec_met, strict=True)
        if not met
    ]

    # 8. Report -------------------------------------------------------------------
    if a["compliant"]:
        summary_text = _COMPLIANT_TEXT
    else:
        n_req = len(req_met)
        parts = [
            f"{sum(req_met):d} of {n_req:d} required Psych-DS item{plural(n_req)} present; "
            f"{n_req_missing:d} missing."
        ]
        if n_misplaced > 0:
            parts.append(
                f"{n_misplaced:d} file{plural(n_misplaced)} "
                f"{plural(n_misplaced, 'is', 'are')} not where the suggested Psych-DS layout "
                f"puts {plural(n_misplaced, 'it', 'them')}."
            )
        if n_rec_missing > 0:
            parts.append(f"{n_rec_missing:d} recommended item{plural(n_rec_missing)} missing.")
        # R: paste("\n- ", x = parts, collapse = "") -- sep = " " adds a second space
        summary_text = "".join(f"\n-  {p}" for p in parts)

    groups_text = (
        f" across {len(study_groups):d} study group{plural(len(study_groups))}"
        if study_groups
        else ""
    )
    report: list[Any] = [
        "This module checks the repository against the Psych-DS dataset standard. "
        f"We examined {n_files:d} file{plural(n_files)}{groups_text}."
    ]

    checklist = pd.DataFrame(
        {
            "Requirement": [item for item, _ in (*_REQUIRED, *rec_items)],
            "Level": ["required"] * len(_REQUIRED) + ["recommended"] * len(rec_items),
            "Status": [*req_status, *("present" if m else "missing" for m in rec_met)],
            "Detail": [detail for _, detail in (*_REQUIRED, *rec_items)],
        }
    )
    report += ["#### Compliance Checklist", scroll_table(checklist, maxrows=10)]
    report += ["#### Target Psych-DS Structure", _TREE_INTRO, tree_html]

    if no_evidence:
        from metacheck.datacheck.files import _data_llm_classify
        from metacheck.llm.core import llm_use

        # (neither LLM remark while data_check's LLM study grouping is
        # blocked, see _data_llm_classify(), #893)
        show_llm = _data_llm_classify() and not llm_use()
        report.append(
            "*Study subgrouping could not be detected: no file path or "
            "repository split names a study"
            + (", and no LLM was used" if show_llm else "")
            + ". Every file was placed in a single default study (`ex1`) rather "
            "than from real evidence. If this repository contains multiple "
            "studies, name the study in the file or folder names "
            "(`study1/`, `study-2_data.csv`)"
            + (" or run with `llm_use(TRUE)`" if show_llm else "")
            + " so a multi-study Psych-DS layout can be modelled.*"
        )

    if suggestions:
        report += ["#### Suggestions", "\n".join(f"- {s}" for s in suggestions)]

    # 9. Summary table + return ----------------------------------------------------
    table = a["table"]
    return {
        "table": table,
        "summary_table": _summary([(pid, a["counts"])]),
        "na_replace": dict(_NA_REPLACE),
        "traffic_light": a["traffic_light"],
        "report": report,
        "summary_text": summary_text,
    }


def _make_unique_r(items: list[str]) -> list[str]:
    """Port of R ``make.unique(x, sep = "")``."""
    seen: dict[str, int] = {}
    out: list[str] = []
    for s in items:
        if s not in seen:
            seen[s] = 0
            out.append(s)
        else:
            n = seen[s] + 1
            cand = f"{s}{n}"
            while cand in seen:
                n += 1
                cand = f"{s}{n}"
            seen[s] = n
            seen[cand] = 0
            out.append(cand)
    return out


def _assess(structure_df: pd.DataFrame, columns_df: Any, labels_df: Any) -> dict[str, Any]:
    """Target paths, compliance items and counts of one set of repository files."""
    from metacheck.datacheck.psychds import _plan_relative_paths, _plan_strip_archive

    # 2.-3. Each file's current and target path (psychds_file_plan())
    plan = file_plan(structure_df)
    pt = plan_table(structure_df, plan)
    n_files = len(structure_df)
    names, doc_role, is_data = plan.names, plan.doc_role, plan.is_data
    current_path = list(plan.current_path)
    orig_target = list(plan.target_path)
    target_path: list[str | None] = []
    for dt, cp, tp in zip(plan.data_type, current_path, orig_target, strict=True):
        if tp is None:
            target_path.append(None)
            continue
        tp2 = re.sub(r"^((?:study-[^/]+/)?)outputs/", r"\1results/", tp)
        stays = dt in ("unknown", None) or (
            tp2.startswith("results/") and bool(re.match(r"^results/", cp or "", re.IGNORECASE))
        )
        target_path.append(cp if stays else tp2)

    # Collision numbering (make.unique) matching R psychds_check.R
    keys = [f"{_paste(c)} {_paste(t)}" for c, t in zip(current_path, target_path, strict=True)]
    seen_k: set[str] = set()
    at: list[int] = []
    for i, (t, k) in enumerate(zip(target_path, keys, strict=True)):
        if t is not None and k not in seen_k:
            seen_k.add(k)
            at.append(i)
    at.sort(key=lambda i: current_path[i] != target_path[i])
    stems = [re.sub(r"(_data)?(\.[^./]*)?$", "", target_path[i] or "") for i in at]
    tails = [(target_path[i] or "")[len(st) :] for i, st in zip(at, stems, strict=True)]
    uniq = _make_unique_r([f"{tl}|{st}" for tl, st in zip(tails, stems, strict=True)])
    numbered = [u[len(tl) + 1 :] + tl for u, tl in zip(uniq, tails, strict=True)]
    key_to_tp: dict[str, str | None] = {}
    for idx_pos, i in enumerate(at):
        tp_i = target_path[i] or ""
        num_i = numbered[idx_pos]
        for_top = bool(re.match(r"^(?:study-[^/]+/)?[^/]+$", tp_i))
        new_tp = current_path[i] if (num_i != tp_i and for_top) else num_i
        target_path[i] = new_tp
        key_to_tp[keys[i]] = new_tp
    target_path = [key_to_tp.get(k, t) for k, t in zip(keys, target_path, strict=True)]
    misplaced = [
        (c != t) and (st == "move" or t != ot)
        for c, t, st, ot in zip(
            current_path, target_path, pt["status"].tolist(), orig_target, strict=True
        )
    ]

    # 4. Required / recommended compliance items ---------------------------------
    file_names_lc = [_tolower(n) for n in names]
    has_data_files = any(is_data)
    full_lc = [(_tolower((c or "").replace("\\", "/")) or "") for c in current_path]
    in_archive: list[str] = []
    path_lc: list[str] = []
    for fl in full_lc:
        stripped = _plan_strip_archive(fl) or ""
        arch = fl[: len(fl) - len(stripped)]
        if re.match(r"^(?:[^/]+/)?data/", arch):
            arch = ""
        in_archive.append(arch)
        path_lc.append(fl[len(arch) :])
    in_data_dir = [bool(re.match(r"^(?:[^/]+/)?data/", pl)) for pl in path_lc]
    has_data_dir = any(d and ind for d, ind in zip(is_data, in_data_dir, strict=True))

    repo_urls = (
        [as_str(v) or "" for v in structure_df["repo_url"].tolist()]
        if "repo_url" in structure_df.columns
        else [""] * n_files
    )
    place = [f"{r} {a}" for r, a in zip(repo_urls, in_archive, strict=True)]
    own_folder = [f"{p} {re.sub(r'[^/]*$', '', pl)}" for p, pl in zip(place, path_lc, strict=True)]
    data_top = [
        p + " " + re.sub(r"^((?:[^/]+/)??)data/.*$", r"\1", pl)
        for p, pl in zip(place, path_lc, strict=True)
    ]
    data_top_set = {
        dt for dt, d, ind in zip(data_top, is_data, in_data_dir, strict=True) if d and ind
    }
    rel_cur = _plan_relative_paths(current_path)
    at_top = [
        (rc is not None and "/" not in rc)
        or (tp is not None and bool(re.match(r"^(?:study-[^/]+/)?[^/]+$", tp)))
        or (of in data_top_set)
        for rc, tp, of in zip(rel_cur, target_path, own_folder, strict=True)
    ]
    is_desc = [
        top and fn == "dataset_description.json"
        for top, fn in zip(at_top, file_names_lc, strict=True)
    ]
    has_dataset_desc = any(is_desc)
    has_readme = any(
        top and r == "readme" and fn not in ("dataset_description.json", "ro-crate-metadata.json")
        for top, r, fn in zip(at_top, doc_role, file_names_lc, strict=True)
    )
    has_changes = any(f is not None and re.match(r"^changes(\.|$)", f) for f in file_names_lc)

    n_columns = len(columns_df) if isinstance(columns_df, pd.DataFrame) else 0
    describable = n_columns > 0
    n_not_read = (
        0
        if describable or "file_location" not in structure_df.columns
        else sum(
            1
            for d, fl in zip(is_data, structure_df["file_location"].tolist(), strict=True)
            if d and as_str(fl) is None
        )
    )
    not_read = n_not_read > 0

    labels_known = labels_df is not None
    n_software = (
        sum(as_str(m) == "paradata_rule" for m in labels_df["label_method"].tolist())
        if isinstance(labels_df, pd.DataFrame) and "label_method" in labels_df.columns
        else 0
    )
    n_counted = n_columns - n_software
    if isinstance(labels_df, pd.DataFrame) and "label_status" in labels_df.columns:
        n_documented = (
            sum(as_str(s) in ("labelled", "llm") for s in labels_df["label_status"].tolist())
            - n_software
        )
    else:
        n_documented = 0

    rec_items = list(_RECOMMENDED[:2])
    if labels_known:
        rec_items.append(_RECOMMENDED[2])
    req_met = [has_dataset_desc, has_data_dir, describable]
    rec_met = [has_readme, has_changes, *([n_documented > 0] if labels_known else [])]
    req_status = ["present" if m else "missing" for m in req_met]
    if not_read:
        req_status[2] = "not checked"
    n_req_missing = sum(s == "missing" for s in req_status)
    n_rec_missing = sum(not m for m in rec_met)
    n_misplaced = sum(1 for m in misplaced if m)

    # 5. Traffic light ----------------------------------------------------------
    desc_folders = {of for of, dsc in zip(own_folder, is_desc, strict=True) if dsc}
    valid = [
        d
        and ind
        and (dt in desc_folders)
        and (pl == (_plan_strip_archive(pl) or ""))
        and (nm is not None and bool(re.match(r"^([a-z]+-[a-zA-Z0-9]+_)+data\.(csv|tsv)$", nm)))
        for d, ind, dt, pl, nm in zip(is_data, in_data_dir, data_top, path_lc, names, strict=True)
    ]
    valid_tops = {dt for dt, v in zip(data_top, valid, strict=True) if v}
    in_complete = [
        d and ind and (dt in valid_tops)
        for d, ind, dt in zip(is_data, in_data_dir, data_top, strict=True)
    ]
    groups_in_complete = {g for g, ic in zip(plan.groups, in_complete, strict=True) if ic}
    with_data = (
        [g for g, d in zip(plan.groups, is_data, strict=True) if d and g is not None]
        if plan.multi_study
        else []
    )
    compliant = all(req_met) and any(valid) and all(g in groups_in_complete for g in with_data)
    if compliant:
        tl = "green"
    elif has_data_files and (describable or not_read):
        tl = "yellow"
    else:
        tl = "red"

    to_csv = [
        bool(conv) and bool(tp is not None and tp.endswith(".csv"))
        for conv, tp in zip(plan.needs_convert, target_path, strict=True)
    ]

    def lacks_desc(prefix: str) -> bool:
        own = [g is not None and f"study-{g}/" == prefix for g in plan.groups]
        own_data_tops = {
            dt
            for dt, d, ind, o in zip(data_top, is_data, in_data_dir, own, strict=True)
            if d and ind and o
        }
        return not any(
            dsc and (o or of in own_data_tops)
            for dsc, o, of in zip(is_desc, own, own_folder, strict=True)
        )

    return {
        "plan": plan,
        "table": pt,
        "n_files": n_files,
        "study_groups": plan.study_groups,
        "multi_study": plan.multi_study,
        "current_path": current_path,
        "target_path": target_path,
        "is_excluded": plan.is_excluded,
        "misplaced": misplaced,
        "to_csv": to_csv,
        "has_dataset_desc": has_dataset_desc,
        "has_readme": has_readme,
        "has_changes": has_changes,
        "describable": describable,
        "n_columns": n_columns,
        "n_counted": n_counted,
        "n_documented": n_documented,
        "labels_known": labels_known,
        "rec_items": rec_items,
        "req_met": req_met,
        "rec_met": rec_met,
        "req_status": req_status,
        "n_req_missing": n_req_missing,
        "n_rec_missing": n_rec_missing,
        "n_misplaced": n_misplaced,
        "compliant": compliant,
        "lacks_desc": lacks_desc,
        "counts": [sum(req_met), n_req_missing, sum(rec_met), n_rec_missing, n_misplaced],
        "traffic_light": tl,
    }
