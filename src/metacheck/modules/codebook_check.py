"""Codebook Check (port of ``inst/modules/codebook_check.R``).

The helpers (LLM tiers, scale / task matchers, prefix groups, paradata
filter, OSD export) live in :mod:`metacheck.modules._codebook`.
"""

from __future__ import annotations

import math
import os
import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import replace
from itertools import compress
from typing import Any

from metacheck._values import is_true
from metacheck.module import module

_NA_REPLACE_EMPTY = {
    "column_n": 0,
    "matched_n": 0,
    "unmatched_n": 0,
    "clean_n": 0,
    "conflicted_n": 0,
    "codebook_var_n": 0,
    "unused_var_n": 0,
}

_NA_REPLACE = {
    **_NA_REPLACE_EMPTY,
    "scale_blocks_n": 0,
    "scale_named_n": 0,
    "scale_unnamed_n": 0,
    "task_files_n": 0,
    "task_named_n": 0,
    "task_paper_only_n": 0,
    "trial_tasks_n": 0,
    "trial_tasks_unnamed_n": 0,
}

# Documentation ROLES carrying codebook-like content worth parsing.
_CODEBOOK_ROLES = ("codebook", "readme")
# Data formats with embedded variable/value labels.
_HAVEN_EXTS = ("sav", "dta", "sas7bdat")
_LABELLED_EXTS = (*_HAVEN_EXTS, "jasp", "omv")

_INTRO = (
    "This module checks whether each extracted data column is documented in a codebook or "
    "README, and flags documented variables that never appear in the data."
)


@module(
    title="Codebook Check",
    description="""
        This module checks whether the data columns in a repository are documented in
        a codebook or README. It locates codebook/readme files, extracts the variable
        definitions they contain, matches those definitions against the data columns
        extracted by `data_check`, and reports documentation coverage: how many data
        columns are documented, and which documented variables are never used.
    """,
    details="""
        The Codebook Check module consumes the columns and file classification
        produced by `data_check` (and, transitively, `repo_check`). Files classified
        as `codebook` or `readme` are parsed with `parse_codebook()`, which reads
        structured tables (CSV/TSV/Excel/ODS, or a table in a Markdown file, with a
        variable-name column and a label column), JSON files that give each variable
        a name and a label, embedded labels in SPSS, Stata, SAS, JASP and jamovi
        files, and Qualtrics (.qsf) and LimeSurvey (.lss) survey files. Plain text
        (txt/docx/pdf/rtf/odt) gives definitions only with `llm_use(TRUE)`. Embedded haven labels from data files
        are also harvested directly.

        Each data column is then matched against the parsed variable definitions with
        `match_column_labels()`, using normalised-name matching with experiment-group
        scoping, haven-label priority, and rule-based label-equivalence merging.
        Columns that survey or experiment software probably added, such as
        `StartDate`, and that no codebook describes are not counted.

        Beyond the variable label, the module harvests the DDI-style per-variable
        properties a source supplies: the **value labels / code list** (the
        1="Strongly disagree"…5="Strongly agree" mapping — from SPSS/Stata value
        labels and from a codebook "values"/"coding" column), the **missing-value
        scheme** (which codes denote missingness, from haven declared missings and
        labels that read as "refused"/"n/a"), and **question text**
        when present. These are carried onto the matched
        data columns and exported into the Psych-DS `variableMeasured` (as a
        schema.org code list plus namespaced `metacheck:` fields).

        The module defaults to **rules-only** when `llm_use(FALSE)`. When
        `llm_use(TRUE)`, three optional LLM tiers run: parsing unstructured codebook
        text that the rules could not handle, fuzzy-matching still-unlabelled columns
        to still-unmatched codebook variables, and merging conflicting label
        definitions into a single canonical label.

        The language model steps that FIND scales (the instruments the paper names,
        matching groups of columns to them, and scales the model makes up from the
        columns) are blocked for now, whatever `llm_use()` or the `llm` argument
        says: measured on 2026-12-13, the model found scales no better than the
        rules. Naming the scales the rules found still uses the model, with
        `llm_use(TRUE)`, `llm = TRUE` or `llm_scale_names = TRUE`.

        **Finding and naming scales: what works.** What authors can do so that
        the scales in their data are found and named (`extract_scales = TRUE`),
        with how often each worked on 1,361 scales labelled by hand in 303 shared
        data files (measured 2026-12-13 with `scale_method = "rule"` and no LLM;
        the selection rule's weights were fitted on these files, so the rates are
        somewhat optimistic; scienceverse-database,
        work/scale_eval/35_best_practices.R):

        - Name the item columns of a scale with one shared start and the item
          number (`DASS_1` to `DASS_21`, `pi1` to `pi7`). Such scales were found
          84% of the time, other scales 43%.
        - Give the wording of each item: as variable labels in the data file
          (SPSS .sav, Stata .dta, jamovi .omv, JASP .jasp), in a codebook, or in
          the Qualtrics .qsf file. With numbered columns, 94% of the scales were
          found, against 78% without the wording.
        - Define the instrument in the paper with its abbreviation ("the
          Depression Anxiety Stress Scales (DASS-21)"), and begin the item columns
          with that same abbreviation. This is the surest way to have metacheck
          name a scale without an LLM: 81% of such scales with numbered columns were found and
          named correctly, 25% of those without numbered columns (16 scales), and
          1% or less of the scales the paper gives no abbreviation for. With the
          item wording as well, 10 of 10 scales (in 4 data files) were found and
          named, too few to promise it.
        - A subscale's columns can add its name after the abbreviation
          (`DASS_Stress_1`): an English word there is added to the scale's name
          ("Depression Anxiety Stress Scales: Stress"). Not measured yet.
        - Without the paper's abbreviation, a scale is named, with low confidence,
          by the English words its column names begin with
          (`National_Identification_1`: "National Identification"); 9% of all
          scales were found and named correctly that way.

        <validation>This module has not been validated. All checks in the codebook_check module have unknown error rates. Carefully evaluate the output of this module. You can help improve this module by reporting an issue on GitHub.</validation>
    """,
    keywords=["results"],
    author=["Daniel Lakens <D.Lakens@tue.nl>"],
    params={
        "paper": "a paper object or paperlist object, or NULL to check local files only "
        "(see [test_paper()])",
        "local_path": "optional path to a local directory, passed through to `data_check` / "
        "`repo_check` when their output is not already available",
        "local_only": "if TRUE, skip online repository lookups (see `repo_check`)",
        "extract_scales": "if TRUE, also identify psychometric scales and behavioural tasks "
        "represented in the data (column-prefix grouping, dictionary/manuscript matching, and "
        "-- with `llm_use(TRUE)` -- an LLM fallback for unmatched blocks), and report them in "
        'a "Scales"/"Tasks" section. This part of the module is experimental and has not been '
        "validated, so it defaults to FALSE; set TRUE to opt in.",
        "extract_tasks": "if TRUE, also find the experimental tasks in the trial-level data files "
        "(one row per trial, with a response time or an accuracy column), as [repo_file_metadata()] "
        "does for the RO-Crate, name them from the names of their files and from the paper, and "
        'report them in the "Tasks" section with feedback on how the files are named: files that do '
        "not say which task they hold, files of one folder that their names keep apart, files with "
        "the same trials as another, and files in which only a column tells tasks apart. Only the "
        "files that `data_check` has on disk are read, so the report gives no numbers of "
        "participants or trials. Experimental and not validated, as `extract_scales`, whose value "
        "is the default.",
        "scale_method": "how the groups of columns that are scales are chosen (only relevant "
        'when `extract_scales = TRUE`): "rule" (the default) judges every set of columns that '
        "the names, answers, labels, scripts, jamovi files and stored scores propose with "
        "weights fitted on 500 labelled data files, and keeps the likely scales that do not "
        'overlap; "groups" keeps the groups by name prefix and the scripts, without those that '
        "have too few complete rows or an alpha below .3.",
        "codebook_max_calls": "the maximum number of LLM calls a single tier will make "
        "(default 40): the number of 100-line text blocks per unstructured codebook file, "
        "the number of requests that match unlabelled columns to codebook variables (one per "
        "50 columns by 50 variables) or merge conflicting labels, and the number of distinct "
        "survey layouts sent for scale identification (only relevant when "
        "`extract_scales = TRUE`). This is an upfront gate: if a tier would need more calls "
        "than this, the whole tier is skipped (not truncated) with a message naming "
        "`codebook_max_calls` and the number needed.",
        "model": "the LLM model name (`provider/model`, for example `groq/openai/gpt-oss-20b`) used only when `llm_use(TRUE)`",
        "params": "a named list passed to `llm()`, used only when `llm_use(TRUE)`",
        "llm_scale_names": "use the LLM to name the scales found (from the paper, the item "
        "wording and the column names) also when `llm_use()` is FALSE, so that this is the "
        "only step of this and the other checks that uses it (default FALSE; with "
        "`llm_use(TRUE)` the scales are named with it anyway). The default is taken from "
        "`options(metacheck.llm.scale_names = )`, so that a run of several checks "
        "(repo_file_metadata(), for one) can set it.",
        "deposit_files": "names (or paths) of files of the deposit that are known from elsewhere "
        "and are not among the files checked: a repository's full list of files, when only the "
        "files that were downloaded are checked (as [repo_file_metadata()] does). Only the names "
        "are used, by the scale steps (`extract_scales = TRUE`): whether the deposit has a "
        "document whose name suggests a questionnaire, materials or a codebook is one of the "
        "signs the selection rule weighs. Default NULL.",
        "scale_report": "if FALSE, the scales found (`extract_scales = TRUE`) are returned but "
        "the sections about them are left out of this module's report: the `scale_check` module, "
        "which reports them, asks for that. Default TRUE.",
        "llm": "whether this check may use the language model (TRUE or FALSE). The default copies "
        "the global setting `llm_use()`; give TRUE or FALSE to set it for this check only. A "
        "check that this check starts itself gets the same value",
    },
)
def codebook_check(
    paper: Any,
    local_path: str | os.PathLike[str] | None = None,
    local_only: bool = False,
    extract_scales: bool = False,
    extract_tasks: bool | None = None,
    scale_method: str = "rule",
    codebook_max_calls: int = 40,
    model: Any = None,
    params: Mapping[str, Any] | None = None,
    llm_scale_names: bool | None = None,
    deposit_files: Any = None,
    scale_report: bool = True,
    llm: bool | None = None,
) -> dict[str, Any]:
    """Port of ``inst/modules/codebook_check.R::codebook_check()``.

    Checks whether the data columns found by ``data_check`` are documented in
    a codebook, README or embedded (SPSS/Stata/SAS/JASP/jamovi) labels, and
    reports coverage, conflicting definitions, unused documented variables,
    values outside a documented range and duplicated column names. With
    ``extract_scales=True`` (experimental, off by default) it also reports the
    scale / task inventory (chosen via *scale_method*, named from the
    manuscript, the ``scales`` / ``tasks`` dictionaries, column names, or an
    LLM), and, unless ``extract_tasks=False``, the experimental tasks in the
    trial-level files. *model* defaults to :func:`~metacheck.llm_model`.
    """
    import contextlib

    from metacheck.datacheck.scale_evidence import _scale_structure
    from metacheck.module import (
        _chain_with_prev,
        _module_llm_set,
        get_prev_outputs,
        module_run,
        use_setting,
    )
    from metacheck.utils import _context_options, get_option, match_arg

    scale_method = match_arg(scale_method, ("rule", "groups"))
    offline_mode = bool(use_setting("offline", False))
    effective_local_only = bool(local_only) or offline_mode
    llm_explicit = _module_llm_set(llm)
    if offline_mode or llm_explicit is False:
        llm_scale_names = False
    elif llm_scale_names is None:
        llm_scale_names = is_true(get_option("metacheck.llm.scale_names", False))
    else:
        llm_scale_names = is_true(llm_scale_names)

    params = dict(params or {})
    columns_df = get_prev_outputs("data_check", "table")
    structure_df = get_prev_outputs("data_check", "structure")
    previews = get_prev_outputs("data_check", "previews")
    doc_sheets = get_prev_outputs("data_check", "doc_sheets")
    mo: Any = None
    if columns_df is None or structure_df is None:
        kwargs: dict[str, Any] = {"local_only": effective_local_only}
        if local_path is not None:
            kwargs = {"local_path": local_path, "local_only": effective_local_only}
        if llm is not None:
            kwargs["llm"] = llm
        mo = module_run(_chain_with_prev(paper), "data_check", **kwargs)
        columns_df = mo.table
        structure_df = mo.get("structure")
        previews = mo.get("previews")
        doc_sheets = mo.get("doc_sheets")

    # What the scale steps know of the deposit's files besides the data: where
    # the authors' scripts are on disk, also when only code_check downloaded
    # them, and the names of the files that were not checked.
    scale_structure_df = _scale_structure(
        structure_df, get_prev_outputs("code_check", "table"), deposit_files
    )

    # repositories data_check refused for their number of files (#706)
    count_refused = get_prev_outputs("data_check", "count_refused")
    if count_refused is None and mo is not None:
        count_refused = mo.get("count_refused")

    if columns_df is None or len(columns_df) == 0:
        return _empty_summary(
            paper,
            columns_df,
            structure_df,
            # (`--offline` leaves out data_check, which needs the network)
            "We did not look for data files, because the network is switched off."
            if offline_mode and mo is not None and local_path is None
            else "We found no extracted data columns to check against a codebook.",
            count_refused,
            extract_scales=extract_scales is True,
        )
    llm_ctx: Any = (
        _context_options({"metacheck.llm.use": False}) if offline_mode else contextlib.nullcontext()
    )
    with llm_ctx:
        return _codebook_check(
            paper,
            columns_df,
            structure_df,
            previews,
            codebook_max_calls,
            model,
            params,
            extract_scales=extract_scales is True,
            extract_tasks=(extract_scales if extract_tasks is None else extract_tasks) is True,
            doc_sheets=doc_sheets,
            scale_method=scale_method,
            llm_scale_names=llm_scale_names,
            scale_structure_df=scale_structure_df,
            scale_report=is_true(scale_report),
        )


def _pid(paper: Any, *dfs: Any) -> Any:
    """``.pid()``: the first paper id, from the paper or else the tables."""
    from metacheck.modules._codebook import _unique, _vals
    from metacheck.papers.tables import paper_id

    try:
        ids: list[Any] = list(paper_id(paper)) if paper is not None else []
    except Exception:
        ids = []
    for df in dfs:
        if ids:
            break
        v = _vals(df, "paper_id")
        if v is not None:
            ids = _unique(v)
    return ids[0] if ids else None


def _empty_summary(
    paper: Any,
    columns_df: Any,
    structure_df: Any,
    text: str,
    count_refused: Any = None,
    extract_scales: bool = False,
) -> dict[str, Any]:
    """``empty_summary()``: the ``na`` result when there are no data columns (yellow, naming
    them, when data_check refused a repository for its number of files, #706)."""
    import pandas as pd

    from metacheck.modules._codebook import _unique, _vals
    from metacheck.modules._count_refused import _count_refused_note

    refused_note = _count_refused_note(text, count_refused)

    struct_pids = _vals(structure_df, "paper_id")
    pids = _unique(struct_pids) if struct_pids else []
    if not pids:
        pids = [_pid(paper, columns_df, structure_df)]
    n = len(pids)
    summary = pd.DataFrame({"paper_id": pd.Series(pids, dtype="string")})
    for col in _NA_REPLACE_EMPTY:
        summary[col] = pd.Series([0.0] * n, dtype="float64")
    return {
        "table": columns_df if columns_df is not None else pd.DataFrame(),
        "summary_table": summary,
        "na_replace": dict(_NA_REPLACE_EMPTY),
        "traffic_light": refused_note["traffic_light"] if refused_note else "na",
        "summary_text": refused_note["summary_text"] if refused_note else text,
        "scales_extracted": bool(extract_scales),
        "report": [],
    }


def _file_exists(p: Any) -> bool:
    return p is not None and p != "" and os.path.exists(str(p))


def _file_ext(x: Any) -> str:
    from metacheck.datacheck.files import _file_ext as fe

    return (fe(str(x)) or "") if x is not None else ""


def _fmt_g(x: Any) -> str:
    """``sprintf("%g", x)``."""
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "NA"
    v = float(x)
    if math.isinf(v):
        return "Inf" if v > 0 else "-Inf"
    return f"{v:g}"


def _codebook_check(
    paper: Any,
    columns_df: Any,
    structure_df: Any,
    previews: Any,
    codebook_max_calls: int,
    model: Any,
    params: dict[str, Any],
    extract_scales: bool = False,
    extract_tasks: bool = False,
    doc_sheets: Any = None,
    scale_method: str = "rule",
    llm_scale_names: bool = False,
    scale_structure_df: Any = None,
    scale_report: bool = True,
) -> dict[str, Any]:
    import pandas as pd

    from metacheck._r import bind_rows, r_round, signif
    from metacheck._r.base import as_character, plural
    from metacheck.datacheck.checks import data_check_scale_values
    from metacheck.datacheck.columns import (
        _decode_value_labels,
        _empty_codebook_vars,
        _extract_haven_labels,
        match_column_labels,
        normalize_varname,
        parse_codebook,
    )
    from metacheck.datacheck.scale_candidates import (
        _scale_groups_by_rule,
        _scale_groups_mark_totals,
        _scale_unassigned_items,
    )
    from metacheck.datacheck.scale_evidence import _scale_groups_add_evidence
    from metacheck.datacheck.scale_names import (
        _scale_names_from_columns,
        _scale_names_from_text,
        _scale_names_llm,
        _scale_source_topics,
        _scale_standard_names,
    )
    from metacheck.datacheck.scale_occasions import _osd_merge_occasions
    from metacheck.datacheck.task_check import (
        FoundTasks,
        _task_check_find,
        _task_check_report,
        _task_check_tables,
    )
    from metacheck.datacheck.task_paper import _task_paper_file_words, _task_paper_fit
    from metacheck.llm.cap_prompt import cap_report
    from metacheck.modules import _codebook as cb
    from metacheck.report import scroll_table
    from metacheck.report.blocks import cap_gate_count
    from metacheck.utils import _context_options

    if scale_structure_df is None:
        scale_structure_df = structure_df

    _ok, _vals, _unique, _key, _pstr = cb._ok, cb._vals, cb._unique, cb._key, cb._pstr
    llm_on = cb._llm_use()
    llm_naming = llm_on or is_true(llm_scale_names)
    max_llm_chunks = codebook_max_calls
    gate_msgs: list[str] = []

    # text_scales: instruments named in the manuscript (LLM only); scale and task
    # identification is experimental and off unless extract_scales
    text_scales = cb._identify_scales_text_llm(paper, model, params) if extract_scales else None

    # ── 2. codebook/readme files and labelled data files with a local copy ──
    struct = structure_df if isinstance(structure_df, pd.DataFrame) else pd.DataFrame()
    n_struct = len(struct)
    locs = _vals(struct, "file_location") or [None] * n_struct
    exists = [_file_exists(p) for p in locs]
    if n_struct > 0 and "doc_role" in struct.columns:
        roles = _vals(struct, "doc_role") or []
        cb_idx = [
            i
            for i in range(n_struct)
            if roles[i] in _CODEBOOK_ROLES and locs[i] is not None and locs[i] != "" and exists[i]
        ]
    else:
        cb_idx = []
    if n_struct > 0 and "data_type" in struct.columns and "file_name" in struct.columns:
        dtypes = _vals(struct, "data_type") or []
        fnames = _vals(struct, "file_name") or []
        haven_idx = [
            i
            for i in range(n_struct)
            if dtypes[i] == "data"
            and (_file_ext(fnames[i]).lower() if fnames[i] is not None else "NA") in _LABELLED_EXTS
            and locs[i] is not None
            and exists[i]
        ]
    else:
        haven_idx = []
    s_group = _vals(struct, "group")
    s_pid = _vals(struct, "paper_id")
    s_src = _vals(struct, "source_file")

    # ── 3. parse codebook files (rules, then optional LLM) ───────────────────
    llm_model_used: Any = None
    llm_parse_files = 0
    llm_match_cols = 0
    llm_merge_cols = 0
    parsed_list: list[pd.DataFrame] = []
    for i in cb_idx:
        p = str(locs[i])
        cb_group = s_group[i] if s_group is not None else None
        pv = parse_codebook(p, group=cb_group)
        if isinstance(pv, pd.DataFrame) and len(pv) > 0:
            pv = pv.copy()
            if s_pid is not None:
                pv["paper_id"] = pd.Series([s_pid[i]] * len(pv), index=pv.index, dtype="string")
            parsed_list.append(pv)
        elif isinstance(pv, list) and len(pv) > 0 and llm_on:
            n_chunks = math.ceil(len(pv) / 100)
            gate = cap_gate_count(
                n_chunks,
                "codebook_max_calls",
                max_llm_chunks,
                "text block",
                context=os.path.basename(p),
                action="parse",
            )
            if gate is not None:
                cap_report(gate)
                gate_msgs.append(gate)
            else:
                llm_out = cb.codebook_parse_llm(
                    pv, os.path.basename(p), model, params, max_chunks=max_llm_chunks
                )
                if llm_out is not None and len(llm_out) > 0:
                    llm_model = llm_out.attrs.get("llm_model")
                    llm_out = llm_out.copy()
                    if s_pid is not None:
                        llm_out["paper_id"] = pd.Series(
                            [s_pid[i]] * len(llm_out), index=llm_out.index, dtype="string"
                        )
                    parsed_list.append(llm_out)
                    llm_parse_files += 1
                    if llm_model_used is None:
                        llm_model_used = llm_model

    # A codebook sheet inside a data spreadsheet (a "Data_Dictionary" sheet beside the data):
    # data_check reads the data sheet as the table and sets the other aside as documentation,
    # but the file is data, not a codebook, so it was never parsed, and the module said there
    # was no codebook (#651). Only the sheets set aside are read, as the positional fallback
    # would make definitions of a data sheet's rows.
    n_doc_sheet_files = 0
    if isinstance(doc_sheets, pd.DataFrame) and len(doc_sheets) > 0:
        ds_loc = _vals(doc_sheets, "file_location") or [None] * len(doc_sheets)
        have = {locs[i] for i in cb_idx}
        ds_idx = [
            k
            for k, loc in enumerate(ds_loc)
            if loc is not None and _file_exists(loc) and loc not in have
        ]
        ds_sheet = _vals(doc_sheets, "sheet") or []
        ds_group = _vals(doc_sheets, "group") or [None] * len(doc_sheets)
        ds_pid = _vals(doc_sheets, "paper_id") or [None] * len(doc_sheets)
        # counted with the codebook sources the report says were examined
        n_doc_sheet_files = len(dict.fromkeys(ds_loc[k] for k in ds_idx))
        for loc in dict.fromkeys(ds_loc[k] for k in ds_idx):
            rows = [k for k in ds_idx if ds_loc[k] == loc]
            pv = parse_codebook(
                str(loc),
                group=ds_group[rows[0]],
                sheets=[ds_sheet[k] for k in rows],
            )
            if isinstance(pv, pd.DataFrame) and len(pv) > 0:
                pv = pv.copy()
                pv["paper_id"] = pd.Series(
                    [ds_pid[rows[0]]] * len(pv), index=pv.index, dtype="string"
                )
                parsed_list.append(pv)

    if haven_idx:
        parsed_list += _harvest_labels(
            haven_idx, locs, s_group, s_pid, _extract_haven_labels, s_src
        )

    if parsed_list:
        v = bind_rows(parsed_list)
        cv = _vals(v, "codebook_variable") or [None] * len(v)
        lab = _vals(v, "label") or [None] * len(v)
        grp = _vals(v, "group") or [None] * len(v)
        pid = _vals(v, "paper_id") or [None] * len(v)
        norm = normalize_varname(cv) if cv else []
        # exact duplicates within one paper; the same definition in two papers
        # documents both (R's key has no paper_id, so the second paper's column
        # was reported as undocumented)
        keys = [
            f"{_pstr(a)}\x01{_pstr(b)}\x01{'' if g is None else _pstr(g)}\x01{_pstr(p)}"
            for a, b, g, p in zip(norm, lab, grp, pid, strict=True)
        ]
        seen: set[str] = set()
        keep = []
        for k in keys:
            keep.append(k not in seen)
            seen.add(k)
        codebook_vars_df = v.loc[keep].reset_index(drop=True)
    else:
        codebook_vars_df = _empty_codebook_vars()

    # ── 4. match columns against codebook variables ──────────────────────────
    labels_df = match_column_labels(columns_df, codebook_vars_df)
    labels_df = cb._codebook_label_machinery(labels_df, previews)

    if llm_on and len(codebook_vars_df) > 0:
        merged = cb.codebook_match_llm(
            labels_df, columns_df, codebook_vars_df, model, params, max_calls=codebook_max_calls
        )
        for g in merged.get("gates", ()):
            cap_report(g)
        gate_msgs.extend(merged.get("gates", ()))
        labels_df = merged["labels_df"]
        llm_match_cols = merged["n_matched"]
        llm_merge_cols = merged["n_merged"]
        if llm_model_used is None:
            llm_model_used = merged["model"]

    # ── 4b. psychometric scales ──────────────────────────────────────────────
    labels_df = labels_df.copy()
    n_rows = len(labels_df)
    for col in ("scale", "scale_confidence", "scale_source"):
        labels_df[col] = pd.Series([None] * n_rows, index=labels_df.index, dtype="string")
    n_scale_files = 0
    n_scale_selfgen = 0
    n_tasks_found = 0
    n_task_files = 0
    scale_groups: pd.DataFrame | None = None
    scale_groups_dropped: pd.DataFrame | None = None
    scale_unassigned: pd.DataFrame = _scale_unassigned_items(None, None)
    have_previews = extract_scales and previews is not None and len(previews) > 0

    # The tasks in the files of trials (extract_tasks) are found first: read in full and put
    # together over files, as for the RO-Crate. A file they hold is theirs, and the search for
    # scales and the matcher of column names (stage 2b), which see one file at a time, read only
    # the other tables. A table of trials with 3 or more columns of rating answers stays in the
    # search for scales: a study that asked its participants the same questions many times
    # (experience sampling) has a row per occasion with a response time.
    trial_tasks = _task_check_find(structure_df, paper) if extract_tasks else FoundTasks()
    n_rating = Counter(
        f
        for f, c in zip(
            _vals(columns_df, "source_file") or [], _vals(columns_df, "concept") or [], strict=False
        )
        if c == "likert"
    )
    trial_keys = {
        k
        for k in _task_check_tables(trial_tasks, structure_df, list(previews or {}))
        if n_rating[k] < 3
    }
    scale_input = (
        cb._scale_numbers_from_answers(
            {k: d for k, d in previews.items() if k not in trial_keys},
            columns_df[~columns_df["source_file"].isin(list(trial_keys))]
            if trial_keys
            else columns_df,
        )
        if have_previews
        else {"previews": previews, "columns": columns_df}
    )
    scale_columns_df = scale_input["columns"]
    scale_previews = (
        cb._drop_derived_columns(scale_input["previews"], columns_df) if have_previews else previews
    )
    lkey = [
        _key(f, c)
        for f, c in zip(
            _vals(labels_df, "source_file") or [None] * n_rows,
            _vals(labels_df, "column_name") or [None] * n_rows,
            strict=True,
        )
    ]
    state = {"labels_df": labels_df}

    def apply_scale(sc: pd.DataFrame | None, source: str = "matched") -> None:
        if sc is None or len(sc) == 0:
            return
        ldf = state["labels_df"]
        sc_index: dict[str, int] = {}
        j: int | None
        for j, (f, c) in enumerate(
            zip(_vals(sc, "source_file") or [], _vals(sc, "column_name") or [], strict=True)
        ):
            sc_index.setdefault(_key(f, c), j)
        cur_scale = _vals(ldf, "scale") or []
        cur_conf = _vals(ldf, "scale_confidence") or []
        cur_src = _vals(ldf, "scale_source") or []
        sc_scale = _vals(sc, "scale") or []
        sc_conf = _vals(sc, "confidence") or [None] * len(sc)
        sc_src = _vals(sc, "scale_source")
        changed = False
        for i, k in enumerate(lkey):
            j = sc_index.get(k)
            if j is None or _ok(cur_scale[i]):
                continue
            cur_scale[i] = sc_scale[j]
            cur_conf[i] = sc_conf[j]
            cur_src[i] = sc_src[j] if sc_src is not None else source
            changed = True
        if changed:
            ldf = ldf.copy()
            ldf["scale"] = pd.Series(cur_scale, index=ldf.index, dtype="string")
            ldf["scale_confidence"] = pd.Series(cur_conf, index=ldf.index, dtype="string")
            ldf["scale_source"] = pd.Series(cur_src, index=ldf.index, dtype="string")
            state["labels_df"] = ldf

    # Stage 1: prefix groups, named from the manuscript by the LLM
    if have_previews:
        scale_groups = cb._identify_scales_prefix_llm(
            scale_previews, state["labels_df"], paper, model, params, max_calls=codebook_max_calls
        )
        if scale_groups is not None and len(scale_groups) > 0:
            n_scale_files = len(_unique(_vals(scale_groups, "source_file") or []))
            per_col = [
                cb._scale_rows(r_file, cols, r_scale, r_conf, "manuscript")
                for r_file, cols, r_scale, r_conf in zip(
                    _vals(scale_groups, "source_file") or [],
                    scale_groups["columns"].tolist(),
                    _vals(scale_groups, "scale") or [],
                    _vals(scale_groups, "confidence") or [],
                    strict=True,
                )
                if _ok(r_scale)
            ]
            if per_col:
                apply_scale(bind_rows(per_col))
            if llm_model_used is None:
                llm_model_used = scale_groups.attrs.get("llm_model")

    # Stage 2: dictionary rules matcher
    if have_previews:
        scr = cb._identify_scales_rules(scale_previews, state["labels_df"], paper)
        if scr.attrs.get("n_detected") is not None:
            n_scale_files = max(n_scale_files, scr.attrs["n_detected"])
        apply_scale(scr, source="matched")

    # Stage 2b: behavioural tasks, by the names of the columns of the other tables (one column
    # per condition, "stroop_rt_congruent")
    if have_previews:
        tkr = cb._identify_tasks_rules(scale_previews, state["labels_df"], paper)
        if len(tkr) > 0:
            apply_scale(tkr, source="task_matched")
            # (metacheck counts a task again for every file it is in)
            n_tasks_found = len(_unique(_vals(tkr, "scale") or []))
        n_task_files = tkr.attrs.get("n_detected") or 0
    n_task_files += len({re.sub(r" \[[^]]*\]$", "", k) for k in trial_keys})

    # Stage 3: LLM self-generated construct labels
    # BLOCKED: the LLM steps that find scales do not add enough to run them
    # currently, see _scale_llm_find()
    if cb._scale_llm_find() and have_previews:
        sg = cb._identify_scales_selfgen(
            scale_previews,
            state["labels_df"],
            paper,
            model,
            params,
            columns_df=scale_columns_df,
            text_scales=text_scales,
            max_calls=codebook_max_calls,
        )
        if sg is not None and len(sg) > 0:
            apply_scale(sg, source="self_generated")
            n_scale_selfgen = len(
                _unique(
                    f"{_pstr(f)} {_pstr(s)}"
                    for f, s in zip(
                        _vals(sg, "source_file") or [], _vals(sg, "scale") or [], strict=True
                    )
                )
            )
            if llm_model_used is None:
                llm_model_used = sg.attrs.get("llm_model")
    del n_scale_selfgen  # counted as in R, but not reported

    scales_osd: list[Any] = []
    n_scales_found = 0
    n_scale_unnamed = 0
    tasks_paper_only: list[Any] = []
    n_tasks_paper_only = 0
    labels_df = state["labels_df"]
    l_scale = _vals(labels_df, "scale") or []
    l_file = _vals(labels_df, "source_file") or []
    named = [_ok(sv) for sv in l_scale]
    if extract_scales:
        # Stage 4: propagate to same-prefix siblings
        labels_df = cb._propagate_scale_by_prefix(state["labels_df"])
        assert labels_df is not None

        # Backfill scale_groups from the final labels_df
        if scale_groups is not None and len(scale_groups) > 0 and len(labels_df) > 0:
            scale_groups = _backfill_scale_groups(scale_groups, labels_df, cb)

        # Evidence from authors' scripts and stored score columns
        if have_previews:
            code_files_df: pd.DataFrame | None = None
            if (
                isinstance(scale_structure_df, pd.DataFrame)
                and len(scale_structure_df) > 0
                and all(c in scale_structure_df.columns for c in ("data_type", "file_location"))
            ):
                s_dt = _vals(scale_structure_df, "data_type") or []
                s_fl = _vals(scale_structure_df, "file_location") or []
                s_pi = _vals(scale_structure_df, "paper_id") or [None] * len(scale_structure_df)
                cf_rows = [
                    (s_pi[k], s_fl[k])
                    for k in range(len(scale_structure_df))
                    if s_dt[k] == "code" and s_fl[k] is not None
                ]
                code_files_df = pd.DataFrame(
                    {
                        "paper_id": pd.Series([r[0] for r in cf_rows], dtype="string"),
                        "path": pd.Series([r[1] for r in cf_rows], dtype="string"),
                    }
                )
            scale_groups = _scale_groups_add_evidence(
                scale_groups, scale_previews, scale_columns_df, code_files_df
            )

        scale_groups_all = scale_groups
        scale_groups = cb._scale_groups_filter(scale_groups, scale_previews)
        if have_previews and scale_method == "rule":
            scale_groups = _scale_groups_by_rule(
                scale_groups_all,
                scale_groups,
                scale_input["previews"],
                scale_columns_df,
                labels_df,
                scale_structure_df,
                paper,
            )
        scale_groups_dropped = (
            scale_groups.attrs.get("dropped") if scale_groups is not None else None
        )
        # A chosen set whose columns mostly look like totals or means on their own
        # values is a set of scores, not the items of one scale (#850).
        if have_previews:
            scale_groups = _scale_groups_mark_totals(scale_groups, scale_input["previews"])
            if scale_groups is not None:
                scale_groups.attrs["dropped"] = scale_groups_dropped
        if have_previews:
            scale_groups = _scale_names_from_text(scale_groups, columns_df, paper)
            # a name from the paper that names what is measured, not an
            # instrument, is a topic (#850); the language model may still give
            # the instrument's name
            if (
                isinstance(scale_groups, pd.DataFrame)
                and len(scale_groups) > 0
                and "scale_source" in scale_groups.columns
            ):
                scale_groups = scale_groups.copy()
                scale_groups["scale_source"] = pd.Series(
                    _scale_source_topics(
                        scale_groups["scale"].tolist(),
                        scale_groups["scale_source"].tolist(),
                    ),
                    index=scale_groups.index,
                    dtype="string",
                )
            if llm_naming:
                with _context_options({"metacheck.llm.use": True}):
                    scale_groups = _scale_names_llm(
                        scale_groups,
                        columns_df,
                        labels_df,
                        paper,
                        model,
                        params,
                        max_calls=codebook_max_calls,
                    )
            scale_groups = _scale_names_from_columns(scale_groups)
        if isinstance(scale_groups_dropped, pd.DataFrame) and len(scale_groups_dropped) > 0:
            labels_df = labels_df.copy()
            d_files = _vals(scale_groups_dropped, "source_file") or []
            d_scales = _vals(scale_groups_dropped, "scale") or []
            d_cols = scale_groups_dropped["columns"].tolist()
            lf = _vals(labels_df, "source_file") or []
            lc = _vals(labels_df, "column_name") or []
            ls = _vals(labels_df, "scale") or []
            lsc = _vals(labels_df, "scale_confidence") or []
            lss = _vals(labels_df, "scale_source") or []
            cleared = False
            for j in range(len(scale_groups_dropped)):
                nm = d_scales[j]
                if not _ok(nm):
                    continue
                dset = set(d_cols[j] or ())
                df_j = d_files[j]
                for idx in range(len(labels_df)):
                    if lf[idx] == df_j and lc[idx] in dset and ls[idx] == nm:
                        ls[idx] = None
                        lsc[idx] = None
                        lss[idx] = None
                        cleared = True
            if cleared:
                labels_df["scale"] = pd.Series(ls, index=labels_df.index, dtype="string")
                labels_df["scale_confidence"] = pd.Series(
                    lsc, index=labels_df.index, dtype="string"
                )
                labels_df["scale_source"] = pd.Series(lss, index=labels_df.index, dtype="string")

        # Standardise names against the instrument/task lists and mark topics (#850)
        if (
            isinstance(scale_groups, pd.DataFrame)
            and len(scale_groups) > 0
            and "scale" in scale_groups.columns
        ):
            sg_attrs = dict(scale_groups.attrs)
            scale_groups = scale_groups.copy()
            scale_groups["scale"] = pd.Series(
                _scale_standard_names(scale_groups["scale"].tolist()),
                index=scale_groups.index,
                dtype="string",
            )
            if "scale_source" in scale_groups.columns:
                scale_groups["scale_source"] = pd.Series(
                    _scale_source_topics(
                        scale_groups["scale"].tolist(),
                        scale_groups["scale_source"].tolist(),
                    ),
                    index=scale_groups.index,
                    dtype="string",
                )
            scale_groups.attrs = sg_attrs
        if (
            isinstance(labels_df, pd.DataFrame)
            and len(labels_df) > 0
            and "scale" in labels_df.columns
        ):
            labels_df = labels_df.copy()
            labels_df["scale"] = pd.Series(
                _scale_standard_names(labels_df["scale"].tolist()),
                index=labels_df.index,
                dtype="string",
            )
            if "scale_source" in labels_df.columns:
                labels_df["scale_source"] = pd.Series(
                    _scale_source_topics(
                        labels_df["scale"].tolist(),
                        labels_df["scale_source"].tolist(),
                    ),
                    index=labels_df.index,
                    dtype="string",
                )

        scales_osd = (
            cb._scales_to_osd(scale_groups, scale_columns_df, labels_df)
            if scale_groups is not None and len(scale_groups) > 0
            else []
        )
        scales_osd = cb._osd_add_reliability(scales_osd, scale_input["previews"])
        scales_osd = _osd_merge_occasions(scales_osd)
        if have_previews:
            scale_unassigned = _scale_unassigned_items(
                scale_groups, scale_columns_df, labels_df=labels_df
            )

        # Preserve per-paper attribution across multi-paper runs so scale_check
        # and orphan-score reporting do not collapse every paper onto paper 1.
        file_pid_map: dict[str, str] = {}
        for src_df in (columns_df, structure_df):
            if (
                isinstance(src_df, pd.DataFrame)
                and len(src_df) > 0
                and "source_file" in src_df.columns
                and "paper_id" in src_df.columns
            ):
                for sf, pid_v in zip(
                    _vals(src_df, "source_file") or [],
                    _vals(src_df, "paper_id") or [],
                    strict=True,
                ):
                    if _ok(sf) and _ok(pid_v):
                        file_pid_map.setdefault(_pstr(sf), _pstr(pid_v))
        from metacheck.papers.model import PaperList

        distinct_pids = _unique(file_pid_map.values())
        is_multi_paper = len(distinct_pids) > 1 or (isinstance(paper, PaperList) and len(paper) > 1)
        if is_multi_paper and file_pid_map:
            fallback_pid = _pid(paper, columns_df, structure_df)
            if (
                isinstance(scale_groups, pd.DataFrame)
                and len(scale_groups) > 0
                and "paper_id" not in scale_groups.columns
                and "source_file" in scale_groups.columns
            ):
                sg_attrs = dict(scale_groups.attrs)
                scale_groups = scale_groups.copy()
                scale_groups["paper_id"] = pd.Series(
                    [
                        file_pid_map.get(_pstr(sf), fallback_pid) if _ok(sf) else fallback_pid
                        for sf in (_vals(scale_groups, "source_file") or [])
                    ],
                    index=scale_groups.index,
                    dtype="string",
                )
                scale_groups.attrs = sg_attrs
            if (
                isinstance(scale_unassigned, pd.DataFrame)
                and len(scale_unassigned) > 0
                and "paper_id" not in scale_unassigned.columns
                and "source_file" in scale_unassigned.columns
            ):
                scale_unassigned = scale_unassigned.copy()
                scale_unassigned["paper_id"] = pd.Series(
                    [
                        file_pid_map.get(_pstr(sf), fallback_pid) if _ok(sf) else fallback_pid
                        for sf in (_vals(scale_unassigned, "source_file") or [])
                    ],
                    index=scale_unassigned.index,
                    dtype="string",
                )

        l_scale = _vals(labels_df, "scale") or []
        l_ssrc = _vals(labels_df, "scale_source") or []
        l_file = _vals(labels_df, "source_file") or []
        named = [_ok(s) for s in l_scale]
        n_scales_found = len(_unique(s for s, nm in zip(l_scale, named, strict=True) if nm))
        files_named = _unique(f for f, nm in zip(l_file, named, strict=True) if nm)
        n_scale_unnamed = max(0, n_scale_files - len(files_named))

        raw_tasks = cb._scan_paper_for_tasks(paper)
        tasks_in_paper = _unique(_scale_standard_names(raw_tasks)) if raw_tasks else []
        tasks_in_data = [
            s
            for s, nm, src in zip(l_scale, named, l_ssrc, strict=True)
            if nm and src == "task_matched"
        ]
        of_trials = [t.get(k) for t in trial_tasks for k in ("standard_name", "name_in_paper")]
        if any(map(_ok, of_trials)):
            tasks_in_data += _scale_standard_names([n for n in of_trials if _ok(n)])
        in_data = {str(s).lower() for s in tasks_in_data}
        tasks_paper_only = [t for t in tasks_in_paper if str(t).lower() not in in_data]
        # (a column with the task's name is data of it: "NBack_Acc"; initials of two letters, as
        # "ds" for a digit span task, are too common in the names of columns)
        columns = _unique(_vals(labels_df, "column_name") or []) if tasks_paper_only else []
        in_columns = [
            replace(_task_paper_file_words(_pstr(c), ()), names=frozenset()) for c in columns
        ]
        tasks_paper_only = [
            t for t in tasks_paper_only if not any(_task_paper_fit(w, str(t)) for w in in_columns)
        ]
        n_tasks_paper_only = len(tasks_paper_only)

    # ── 4c. data values the codebook does not allow ──────────────────────────
    sv_rows: list[dict[str, Any]] = []
    if (
        previews is not None
        and len(labels_df) > 0
        and all(c in labels_df.columns for c in ("source_file", "column_name"))
        and "value_labels" in labels_df.columns
    ):
        l_col = _vals(labels_df, "column_name") or []
        l_vl = _vals(labels_df, "value_labels") or []
        l_mv = _vals(labels_df, "missing_values")
        # name -> first position (R's df[[cn]]), per preview, built once
        pos_of: dict[Any, dict[str, int]] = {}
        for i in range(len(labels_df)):
            f, cn = l_file[i], l_col[i]
            if f is None or cn is None or previews.get(f) is None:
                continue
            df_i = previews[f]
            if f not in pos_of:
                first: dict[str, int] = {}
                for col_idx, nm in enumerate(cb._names(df_i)):
                    first.setdefault(nm, col_idx)
                pos_of[f] = first
            col_pos = pos_of[f].get(cn)
            if col_pos is None:
                continue
            valid = _codes_as_numeric(_decode_value_labels(l_vl[i]))
            if len(valid) < 2:
                continue
            x = cb._num_via_chr(df_i.iloc[:, col_pos])
            if all(v is None or math.isnan(v) for v in x):
                continue
            declared = _codes_as_numeric(
                _decode_value_labels(l_mv[i] if l_mv is not None else None)
            )
            # infer=False: when the documented codes explain less than half of the values (probably
            # codes attached to the wrong column), the column is skipped rather than checked
            # against a range guessed from the data (metacheck #480)
            sv = data_check_scale_values(x, declared=declared, valid_values=valid, infer=False)
            if not is_true(sv.get("problem")):
                continue
            values = list(sv.get("values") or [])
            classes = list(sv.get("classes") or [])
            sv_rows.append(
                {
                    "source_file": f,
                    "column": cn,
                    "documented": f"[{_fmt_g(sv.get('lower'))}, {_fmt_g(sv.get('upper'))}]",
                    "n_values": len(values),
                    "values": ", ".join(
                        _pstr(as_character(signif(float(v), 4))) for v in values[:8]
                    ),
                    "kinds": ", ".join(_pstr(c) for c in _unique(classes)),
                }
            )
    scale_violation_df = pd.DataFrame(
        {
            "source_file": pd.Series([r["source_file"] for r in sv_rows], dtype="string"),
            "column": pd.Series([r["column"] for r in sv_rows], dtype="string"),
            "documented": pd.Series([r["documented"] for r in sv_rows], dtype="string"),
            "n_values": pd.Series([r["n_values"] for r in sv_rows], dtype="Int64"),
            "values": pd.Series([r["values"] for r in sv_rows], dtype="string"),
            "kinds": pd.Series([r["kinds"] for r in sv_rows], dtype="string"),
        }
    )

    # ── 5. coverage tallies ──────────────────────────────────────────────────
    l_status = _vals(labels_df, "label_status") or [None] * len(labels_df)
    l_method = _vals(labels_df, "label_method") or [None] * len(labels_df)
    software = [m == "paradata_rule" for m in l_method]
    clean = [s in ("labelled", "llm") and not sw for s, sw in zip(l_status, software, strict=True)]
    conflicted = [s in ("conflicting_definition", "ambiguous_experiment") for s in l_status]
    matched = [a or b for a, b in zip(clean, conflicted, strict=True)]
    n_columns = len(labels_df)
    n_software = sum(software)
    n_counted = n_columns - n_software
    n_matched = sum(matched)
    n_unmatched = n_counted - n_matched
    n_conflicted = sum(conflicted)

    l_pid = _vals(labels_df, "paper_id")
    pid_list = l_pid if l_pid is not None else [None] * n_columns
    coverage: dict[Any, list[int]] = {}
    for pid, m, c, is_conflicted, sw in zip(
        pid_list, matched, clean, conflicted, software, strict=True
    ):
        acc = coverage.setdefault(pid, [0, 0, 0, 0, 0])
        acc[0] += 1
        acc[1] += int(m)
        acc[2] += int(c)
        acc[3] += int(is_conflicted)
        acc[4] += int(sw)

    l_cbvar = _vals(labels_df, "codebook_variable") or [None] * n_columns
    matched_norm_by_paper: dict[Any, set[Any]] = {}
    for pid, m, v in zip(pid_list, matched, l_cbvar, strict=True):
        # a local folder checked without a paper has paper_id NA (#651): NA is a key too
        if not m or v is None:
            continue
        parts = cb._r_strsplit_fixed(str(v), " | ")
        matched_norm_by_paper.setdefault(pid, set()).update(
            normalize_varname(parts) if parts else []
        )

    n_codebook_vars = len(codebook_vars_df)
    cv_pid = _vals(codebook_vars_df, "paper_id") or [None] * n_codebook_vars
    cv_var = _vals(codebook_vars_df, "codebook_variable") or [None] * n_codebook_vars
    if n_codebook_vars > 0:
        cv_norm = normalize_varname(cv_var)
        used_var = [
            nv in matched_norm_by_paper.get(pid, set())
            for nv, pid in zip(cv_norm, cv_pid, strict=True)
        ]
    else:
        used_var = []
    n_unused = sum(not u for u in used_var)
    cb_counts: dict[Any, int] = {}
    unused_counts: dict[Any, int] = {}
    for pid, u in zip(cv_pid, used_var, strict=True):
        cb_counts[pid] = cb_counts.get(pid, 0) + 1
        unused_counts[pid] = unused_counts.get(pid, 0) + int(not u)

    pct_matched = r_round(100 * n_matched / n_counted) if n_counted > 0 else 0

    codebook_misaligned = (
        n_codebook_vars >= 5
        and n_counted > 0
        and pct_matched < 20
        and n_unused >= 0.8 * n_codebook_vars
    )
    misalign_msg: str | None = None
    if codebook_misaligned:
        ex_cb = [v for v, u in zip(cv_var, used_var, strict=True) if not u][:3]
        l_colname = _vals(labels_df, "column_name") or []
        ex_col = [
            c
            for c, m, sw in zip(l_colname, matched, software, strict=True)
            if not m and not sw
        ][:3]
        misalign_msg = (
            f"A codebook was found and parsed ({n_codebook_vars:d} variable definition"
            f"{plural(n_codebook_vars)}), but its variable names do not match the data columns, "
            "so the documentation could not be linked automatically (only "
            f"{int(pct_matched):d}% of columns matched). For example, the codebook documents "
            f"{', '.join(f'`{_pstr(x)}`' for x in ex_cb)} while the data has "
            f"{', '.join(f'`{_pstr(x)}`' for x in ex_col)}. This often means the data holds "
            "computed scores or subscales while the codebook lists the underlying items. To make "
            "the codebook usable automatically, document variables under the exact names used in "
            "the data file (one row per data column), with a label and, for rating items, the "
            "response scale."
        )

    # ── 6. traffic light ─────────────────────────────────────────────────────
    # yellow, not red, until a validation shows people agree with most of its red findings (#695,
    # point 2)
    if n_codebook_vars == 0:
        tl = "yellow"  # no codebook at all
    elif n_unmatched == 0 and n_conflicted == 0:
        tl = "green"  # all matched, all clean
    else:
        tl = "yellow"  # coverage gaps or conflicts
    if len(scale_violation_df) > 0 and tl == "green":
        tl = "yellow"

    # ── 7. report ────────────────────────────────────────────────────────────
    n_doc_files = len(cb_idx) + n_doc_sheet_files
    summary_text: Any
    if n_codebook_vars == 0 and n_doc_files > 0:
        summary_text = (
            f"We found {n_doc_files:d} codebook or README file{plural(n_doc_files)}, "
            f"but could not read variable definitions from {plural(n_doc_files, 'it', 'them')} "
            f"for the {n_columns:d} extracted data column{plural(n_columns)}."
        )
    elif n_codebook_vars == 0:
        summary_text = (
            f"We found no codebook or README documentation for the {n_columns:d} extracted "
            f"data column{plural(n_columns)}."
        )
    else:
        parts_txt = [
            f"We read {n_codebook_vars:d} variable definition{plural(n_codebook_vars)} "
            "from codebook files, README files or the labels in the data files.",
            f"{n_matched:d} of {n_counted:d} data column{plural(n_counted)} ({int(pct_matched):d}%) "
            f"{'is' if n_matched == 1 else 'are'} documented in a codebook; {n_unmatched:d} "
            f"{'is' if n_unmatched == 1 else 'are'} not.",
        ]
        if n_software > 0:
            parts_txt.append(
                f"{n_software:d} column{plural(n_software)} that survey or experiment software "
                f"probably added {'is' if n_software == 1 else 'are'} not counted."
            )
        if n_conflicted > 0:
            parts_txt.append(
                f"{n_conflicted:d} matched column{plural(n_conflicted)} "
                f"{'has' if n_conflicted == 1 else 'have'} a conflicting or ambiguous label "
                "that needs resolution."
            )
        # the number of documented variables that never appear in the data is
        # left out: the report lists them, and the brief report names each one
        # (metacheck 7208868)
        if misalign_msg is not None:
            parts_txt.append(misalign_msg)
        summary_text = "".join(f"\n-  {p}" for p in parts_txt)

    report: list[Any] = [_INTRO]
    n_cb_files = len(cb_idx) + len(haven_idx) + n_doc_sheet_files
    n_files = len(_unique(l_file))
    report.append(
        f"We examined {n_cb_files:d} codebook/README/label source{plural(n_cb_files)} and "
        f"{n_columns:d} data column{plural(n_columns)} across {n_files:d} file{plural(n_files)}."
    )

    if n_codebook_vars == 0:
        if n_doc_files > 0:
            report.append(
                "No variable definitions could be read from the codebook or README files, so no "
                "data columns could be matched. The files may still describe the variables: "
                "without a language model, metacheck reads a table with a column of variable "
                "names and a column of labels (for example a .csv file), but no running text "
                "and no .txt, PDF or Word files."
            )
        else:
            report.append(
                "No codebook or README documentation was found, so no data columns could be "
                "matched to variable definitions."
            )
    else:
        if misalign_msg is not None:
            report.append(f"**{misalign_msg}**")
        doc_state = [
            "yes" if c else ("conflict" if k else ("not counted" if sw else "no"))
            for c, k, sw in zip(clean, conflicted, software, strict=True)
        ]
        label_tbl = pd.DataFrame(
            {
                "source_file": labels_df["source_file"].to_numpy(),
                "Column": labels_df["column_name"].to_numpy(),
                "Documented": doc_state,
                "Label": _col_or_na(labels_df, "label"),
                "Codebook Variable": _col_or_na(labels_df, "codebook_variable"),
                "Source": _col_or_na(labels_df, "label_source"),
                "Status": _col_or_na(labels_df, "label_status"),
            }
        )
        col_keys = [_sort_na_last(c) for c in label_tbl["Column"].tolist()]
        order = sorted(
            range(len(label_tbl)), key=lambda i: (_sort_na_last(doc_state[i]), col_keys[i])
        )
        label_tbl = label_tbl.iloc[order].reset_index(drop=True)
        report.append("#### Column Documentation")
        tabset = cb.codebook_file_tabset(label_tbl)
        if tabset is not None:
            report += tabset

        if n_conflicted > 0:
            sel = [i for i, k in enumerate(conflicted) if k]
            sub_df = labels_df.iloc[sel]
            conflict_tbl = pd.DataFrame(
                {
                    "File": sub_df["source_file"].to_numpy(),
                    "Column": sub_df["column_name"].to_numpy(),
                    "Conflicting Labels": _col_or_na(sub_df, "label"),
                    "Sources": _col_or_na(sub_df, "label_source"),
                    "Issue": _col_or_na(sub_df, "label_status"),
                }
            )
            report += [
                f"#### Conflicting or Ambiguous Definitions\n\n{n_conflicted:d} matched "
                f"column{plural(n_conflicted)} {'has' if n_conflicted == 1 else 'have'} more "
                "than one codebook definition, or a definition scoped to a different "
                "experiment. These are matched to a codebook but need manual resolution before "
                "the label can be trusted.",
                scroll_table(conflict_tbl, maxrows=15),
            ]

        if n_unused > 0:
            sel = [i for i, u in enumerate(used_var) if not u]
            sub_cb = codebook_vars_df.iloc[sel]
            unused_tbl = pd.DataFrame(
                {
                    "Variable": _col_or_na(sub_cb, "codebook_variable"),
                    "Label": _col_or_na(sub_cb, "label"),
                    "Source": _col_or_na(sub_cb, "codebook_source"),
                }
            )
            report += [
                f"#### Documented but Unused Variables\n\n{n_unused:d} documented "
                f"variable{plural(n_unused)} {'was' if n_unused == 1 else 'were'} not matched "
                "to any data column.",
                scroll_table(unused_tbl, maxrows=15),
            ]

    if len(scale_violation_df) > 0:
        nv = scale_violation_df["n_values"].tolist()
        order = sorted(range(len(nv)), key=lambda i: -int(nv[i]))
        svd = scale_violation_df.iloc[order].reset_index(drop=True)
        sv_tbl = pd.DataFrame(
            {
                "File": svd["source_file"],
                "Column": svd["column"],
                "Codebook range": svd["documented"],
                "N values": svd["n_values"],
                "Values found": svd["values"],
                "Kind": svd["kinds"],
            }
        )
        n_sv_cols = len(scale_violation_df)
        n_sv_vals = int(sum(int(x) for x in nv))
        report += [
            "#### Values Outside the Documented Range",
            f"{n_sv_cols:d} column{plural(n_sv_cols)} "
            f"{'contains' if n_sv_cols == 1 else 'contain'} {n_sv_vals:d} value"
            f"{plural(n_sv_vals)} the codebook does not list. The `Kind` column "
            "gives the likely causes: a missing code that was not recoded (a stray -99 "
            "or 999), a keying error (`typo:5`: a 55 where 5 may have been meant), or "
            "unexplained. A value can also be an answer that the codebook leaves out. Only "
            "columns whose codebook documents a value range are checked, so every "
            "row here is a discrepancy between what the authors declared and what "
            "the data contains.",
            scroll_table(sv_tbl, maxrows=20),
        ]

    # ── scales and tasks (only with extract_scales) ──────────────────────────
    scale_lines: list[Any] = []
    if extract_scales:
        scale_lines = _scales_section_report(
            scale_groups,
            cb,
            scale_method=scale_method,
            scale_unassigned=scale_unassigned,
            no_llm_note=not llm_naming and previews is not None and len(previews) > 0,
            text_scales=text_scales,
            matched=_unique(sv for sv, nm in zip(l_scale, named, strict=True) if nm),
        )
        if scale_report:
            report += scale_lines
        if not extract_tasks:
            report += _tasks_section_report(
                cb,
                n_task_files=n_task_files,
                n_tasks_found=n_tasks_found,
                tasks_paper_only=tasks_paper_only,
            )

    # the tasks in the files of trials, with the feedback on the names of the files, and the tasks
    # the paper names without data: apart, as `task_report`, for scale_check, as the scales are
    task_found = _task_check_report(trial_tasks, tasks_paper_only)
    task_lines: list[Any] = task_found["lines"] if extract_tasks else []
    if extract_tasks and n_tasks_found > 0 and not trial_tasks:
        # (metacheck leaves out the tasks the paper names without data here)
        task_lines = [
            "#### Tasks",
            f"The names of the columns in the data files name {n_tasks_found:d} "
            f"task{plural(n_tasks_found)}.",
            *task_lines[1:],
        ]
    if scale_report:
        report += task_lines

    if llm_on and (
        llm_model_used is not None
        or (llm_parse_files + llm_match_cols + llm_merge_cols) > 0
    ):
        who = f"LLM model '{llm_model_used}' " if llm_model_used is not None else "LLM "
        report.append(
            f"{who}reviewed ambiguous cases (parsed {llm_parse_files:d} "
            f"file{plural(llm_parse_files)}, matched {llm_match_cols:d} "
            f"column{plural(llm_match_cols)}, merged {llm_merge_cols:d} "
            f"label{plural(llm_merge_cols)})."
        )

    dup_warnings = cb._codebook_duplicate_name_warnings(previews)
    if dup_warnings:
        report += ["#### Duplicated Column Names", *(f"- {w}" for w in dup_warnings)]
    if gate_msgs:
        report += [f"- {g}" for g in gate_msgs]

    # ── 8. summary table ─────────────────────────────────────────────────────
    # (`%empty_or%`: a labels table with no rows has no paper ids either)
    pids = (_unique(l_pid) if l_pid is not None else []) or [
        _pid(paper, labels_df, columns_df, structure_df)
    ]
    summary = pd.DataFrame({"paper_id": pd.Series(pids, dtype="string")})
    cols_int: dict[str, list[int]] = {
        "column_n": [coverage.get(p, [0, 0, 0, 0, 0])[0] for p in pids],
        "matched_n": [coverage.get(p, [0, 0, 0, 0, 0])[1] for p in pids],
        "unmatched_n": [
            coverage.get(p, [0, 0, 0, 0, 0])[0]
            - coverage.get(p, [0, 0, 0, 0, 0])[4]
            - coverage.get(p, [0, 0, 0, 0, 0])[1]
            for p in pids
        ],
        "clean_n": [coverage.get(p, [0, 0, 0, 0, 0])[2] for p in pids],
        "conflicted_n": [coverage.get(p, [0, 0, 0, 0, 0])[3] for p in pids],
        "codebook_var_n": [cb_counts.get(p, 0) for p in pids],
        "unused_var_n": [unused_counts.get(p, 0) for p in pids],
    }
    for col, vals in cols_int.items():
        summary[col] = pd.Series(vals, dtype="Int64")
    # The column groups the report counts ("We detected 3 column groups"), and those of them
    # without a name: these two counted files (three scales in one file gave scale_blocks_n 1
    # beside a report of 3 groups). Without the inventory of groups the count of files is all
    # there is.
    has_groups = isinstance(scale_groups, pd.DataFrame) and len(scale_groups) > 0
    if has_groups:
        assert scale_groups is not None
        scale_blocks_n = len(scale_groups)
        scale_unnamed_n = sum(1 for s in (_vals(scale_groups, "scale") or []) if not _ok(s))
    else:
        scale_blocks_n, scale_unnamed_n = n_scale_files, n_scale_unnamed
    for col, val in (
        ("scale_blocks_n", scale_blocks_n),
        ("scale_named_n", n_scales_found),
        ("scale_unnamed_n", scale_unnamed_n),
        ("task_files_n", n_task_files),
        ("task_named_n", n_tasks_found),
        ("task_paper_only_n", n_tasks_paper_only),
    ):
        summary[col] = pd.Series([val] * len(summary), dtype="Int64")
    # the tasks in the files of trials, and those that their files do not name
    unnamed = [not nm for nm in task_found["table"]["named"].tolist()]
    for col, tasks_of in (
        ("trial_tasks_n", trial_tasks),
        ("trial_tasks_unnamed_n", list(compress(trial_tasks, unnamed))),
    ):
        n_of = Counter(t["paper_id"] for t in tasks_of)
        summary[col] = pd.Series(
            [n_of[p] for p in pids] if len(pids) > 1 else [len(tasks_of)], dtype="Int64"
        )

    return {
        "table": labels_df,
        "codebook_vars": codebook_vars_df,
        "scale_violations": scale_violation_df,
        "scales_osd": scales_osd,
        "scales_extracted": bool(extract_scales),
        "scale_groups": scale_groups,
        "scale_report": scale_lines,
        "scale_groups_dropped": scale_groups_dropped,
        "scale_unassigned": scale_unassigned,
        # for scale_check: the files with the columns of a task; the tasks in the files of trials
        # (one row per task), the findings on the names of their files, what the report says about
        # them, and how many findings the authors can act on
        "task_files_n": n_task_files,
        "tasks_extracted": bool(extract_tasks),
        "tasks": task_found["table"],
        "task_feedback": task_found["feedback"],
        "task_report": task_lines,
        "task_problems_n": task_found["problems"],
        "summary_table": summary,
        "na_replace": dict(_NA_REPLACE),
        "traffic_light": tl,
        "report": report,
        "summary_text": summary_text,
    }


def _sort_na_last(x: Any) -> tuple[int, str]:
    """``dplyr::arrange()`` key: C-locale (code point) order, NA last."""
    import pandas as pd

    if x is None or x is pd.NA or (isinstance(x, float) and math.isnan(x)):
        return (1, "")
    return (0, str(x))


def _col_or_na(df: Any, col: str) -> Any:
    import pandas as pd

    if col in df.columns:
        return df[col].to_numpy()
    return pd.Series([None] * len(df), dtype="string").to_numpy()


def _codes_as_numeric(codes: Any) -> list[float]:
    """``as.numeric(names(codes) %||% codes)`` without NA."""
    import pandas as pd

    from metacheck._values import as_float
    from metacheck.modules._codebook import _na, _pstr

    if codes is None:
        return []
    if isinstance(codes, Mapping):
        vals: list[Any] = list(codes.keys())
    elif isinstance(codes, pd.Series):
        vals = list(codes.index)
    else:
        vals = list(codes)
    out = []
    for v in vals:
        if _na(v):
            continue
        if isinstance(v, bool):
            f: float | None = float(v)
        elif isinstance(v, int | float):
            f = float(v)
        else:
            f = as_float(_pstr(v))
        if f is not None and not math.isnan(f):
            out.append(f)
    return out


def _harvest_labels(
    haven_idx: list[int],
    locs: list[Any],
    s_group: list[Any] | None,
    s_pid: list[Any] | None,
    extract: Any,
    s_src: list[Any] | None = None,
) -> list[Any]:
    """Embedded variable / value labels of labelled data files (haven, JASP, jamovi).

    Named like data_check's tables: ``source_file`` is the file name, or its path where several
    files share a name (``s_src``); the base name when the structure has no such column.
    """
    import pandas as pd

    from metacheck.datacheck._columns_codebook import _import_data
    from metacheck.datacheck.files import _utf8_repair_df

    try:
        import pyreadstat  # noqa: F401

        have_haven = True
    except ImportError:  # pragma: no cover - pyreadstat is a dependency
        have_haven = False
    out = []
    for i in haven_idx:
        p = str(locs[i])
        file_group = s_group[i] if s_group is not None else None
        ext = _file_ext(p).lower()
        try:
            if ext in _HAVEN_EXTS:
                df = _haven_labels_frame(p, ext) if have_haven else None
            elif ext in ("jasp", "omv"):
                df = _import_data(p, ext)
            else:
                df = None
        except Exception:
            df = None
        if df is None:
            continue
        src = s_src[i] if s_src is not None else os.path.basename(p)
        # labels in another encoding (an older Stata or SPSS file) repaired first: the
        # extractor's text patterns stop on them (_utf8_repair_df())
        res = extract(_utf8_repair_df(df), src, group=file_group)
        if res is None:
            continue
        res = res.copy()
        res["parse_method"] = pd.Series(["haven"] * len(res), index=res.index, dtype="string")
        if s_pid is not None:
            res["paper_id"] = pd.Series([s_pid[i]] * len(res), index=res.index, dtype="string")
        out.append(res)
    return out


def _haven_labels_frame(path: str, ext: str) -> Any:
    """``as.data.frame(haven::read_sav/read_dta/read_sas(path, n_max = 0L))``.

    Labels only, as the R module reads them: a zero-row frame whose column
    attributes carry the variable and value labels (the value labels as
    ``(label, code)`` pairs in file order, as
    :func:`metacheck.datacheck._columns_codebook._haven_frame` keeps them).
    """
    from metacheck.datacheck._files_readers import read_stat_file

    return read_stat_file(path, ext, 0)


def _backfill_scale_groups(scale_groups: Any, labels_df: Any, cb: Any) -> Any:
    """Copy each unnamed group's column-level name (source, confidence) back from labels_df."""
    import pandas as pd

    _ok, _vals, _key = cb._ok, cb._vals, cb._key
    lk: dict[str, int] = {}
    for i, (f, c) in enumerate(
        zip(
            _vals(labels_df, "source_file") or [],
            _vals(labels_df, "column_name") or [],
            strict=True,
        )
    ):
        lk.setdefault(_key(f, c), i)
    l_scale = _vals(labels_df, "scale") or []
    l_src = _vals(labels_df, "scale_source")
    l_conf = _vals(labels_df, "scale_confidence")
    g_scale = _vals(scale_groups, "scale") or []
    g_src = _vals(scale_groups, "scale_source")
    g_conf = _vals(scale_groups, "confidence")
    g_file = _vals(scale_groups, "source_file") or []
    changed = False
    for i, cols in enumerate(scale_groups["columns"].tolist()):
        if _ok(g_scale[i]):
            continue
        idx = [lk[k] for k in (_key(g_file[i], c) for c in cols) if k in lk]
        nm = [l_scale[j] for j in idx if _ok(l_scale[j])]
        if not nm:
            continue
        g_scale[i] = nm[0]
        changed = True
        if l_src is not None and g_src is not None:
            ss = [l_src[j] for j in idx if _ok(l_src[j])]
            if ss:
                g_src[i] = ss[0]
        if l_conf is not None and g_conf is not None:
            cf = [l_conf[j] for j in idx if _ok(l_conf[j])]
            if cf:
                g_conf[i] = cf[0]
    if not changed:
        return scale_groups
    attrs = dict(scale_groups.attrs)
    out = scale_groups.copy()
    out["scale"] = pd.Series(g_scale, index=out.index, dtype="string")
    if g_src is not None:
        out["scale_source"] = pd.Series(g_src, index=out.index, dtype="string")
    if g_conf is not None:
        out["confidence"] = pd.Series(g_conf, index=out.index, dtype="string")
    out.attrs = attrs
    return out


def _scales_report(sg: Any, cb: Any, scale_method: str = "rule") -> list[Any]:
    """The "Scales" report section: the scale-group inventory, orphan totals, guidance."""
    import pandas as pd

    from metacheck._r.base import plural
    from metacheck.report import scroll_table

    _ok, _vals, _pstr = cb._ok, cb._vals, cb._pstr
    n = len(sg)
    scale = _vals(sg, "scale") or [None] * n
    conf = _vals(sg, "confidence") or [None] * n
    src = _vals(sg, "scale_source") or [None] * n
    max_item = _vals(sg, "max_item") or [None] * n
    inv_tbl = pd.DataFrame(
        {
            "File": sg["source_file"].to_numpy(),
            "Abbrev": sg["prefix"].to_numpy(),
            "Columns": sg["n_columns"].to_numpy(),
            "Max item": ["?" if m is None else cb._max_item_str(m) for m in max_item],
            "Scale": [s if _ok(s) else "— not matched to a named scale —" for s in scale],
            "Confidence": ["" if c is None else c for c in conf],
            "Source": ["" if s is None else s for s in src],
        }
    )
    n_named = sum(_ok(s) for s in scale)
    # matched to a named instrument: a name from the paper or the dictionary,
    # not one made from the column names, a topic, or by the LLM (#859)
    n_matched = sum(
        _ok(s) and ss in ("dictionary", "matched", "task_matched", "manuscript")
        for s, ss in zip(scale, src, strict=True)
    )
    how = (
        "judged from their names, answers, labels and the authors' scripts"
        if scale_method == "rule"
        else "by shared abbreviation"
    )
    out: list[Any] = [
        "#### Scales",
        f"We detected {n:d} column group{plural(n)} ({how}) that "
        f"{'looks like a scale' if n == 1 else 'look like scales'}; "
        f"{n_matched:d} {'was' if n_matched == 1 else 'were'} matched to a named instrument "
        "from the paper text or dictionary. Groups we could not name are listed too: we could "
        "not link them to an instrument named in the paper or in the dictionary. "
        "Identified scales are exported in the OpenScales OSD structure.",
        scroll_table(inv_tbl, maxrows=40),
    ]
    if "totals_only" in sg.columns:
        tots = _vals(sg, "totals_only") or [None] * n
        tot = [bool(t) if t is not None else False for t in tots]
        tot = [t and _ok(s) for t, s in zip(tot, scale, strict=True)]
        sg_pids = _vals(sg, "paper_id") if "paper_id" in sg.columns else [None] * n
        have_items = {
            (pid, _pstr(s).lower())
            for pid, s, t in zip(sg_pids or [None] * n, scale, tot, strict=True)
            if not t and _ok(s)
        }
        orphan = [
            t and (pid, _pstr(s).lower()) not in have_items
            for pid, t, s in zip(sg_pids or [None] * n, tot, scale, strict=True)
        ]
        if any(orphan):
            files = _vals(sg, "source_file") or [None] * n
            cols = sg["columns"].tolist()
            lines = [
                f"- **{_pstr(scale[j])}** (columns `{'`, `'.join(_pstr(c) for c in list(cols[j])[:6])}` "
                f"in {_pstr(files[j])})"
                for j in range(n)
                if orphan[j]
            ]
            out += [
                "**Scale totals without item-level data.** For the following, we identified "
                "what looks like the total or average score, but found **no individual item "
                "columns**. The items may not be shared, or are labelled differently. Consider "
                "sharing the item-level data, or labelling items clearly, so the scale can be "
                "verified:",
                *lines,
            ]
    n_unnamed = n - n_named
    n_low = sum(c in ("medium", "low") for c in conf)
    n_topic = sum(ss == "topic" for ss in src)
    if n_unnamed > 0 or n_low > 0 or n_topic > 0:
        out.append(
            "To let metacheck (and anyone reusing the data) find and name these scales:"
            "\n- **Number the items, with one shared start**, and keep a scale's columns next to "
            "each other: `DASS_1`, `DASS_2`, ... `DASS_21`. Scales named this way were found 84% "
            "of the time, other scales 43%."
            "\n- **Define the instrument in the paper with its abbreviation, and begin the column "
            'names with it**: "the Depression Anxiety Stress Scales (DASS-21)" with columns '
            "`DASS_1`, `DASS_2`, .... Scales whose abbreviation the paper does not define were "
            "named correctly 1% of the time or less."
            "\n- **Give the wording of each item**: as variable labels in an SPSS, Stata, jamovi "
            "or JASP file, in a codebook table with a column of variable names and a column of "
            "labels, or in the Qualtrics (.qsf) or LimeSurvey (.lss) survey file."
            "\n- **Share the script that scores the scales.** metacheck reads R, R Markdown, "
            "Quarto, Python, SPSS and Stata scripts in the deposit. A line that averages or sums "
            "columns (`rowMeans()` or `rowSums()` in R, `COMPUTE ... = MEAN(...)` in SPSS, `egen "
            "... = rowmean()` in Stata, `.mean(axis=1)` in pandas), a reliability test "
            "(`alpha()`, `omega()`, SPSS `RELIABILITY`) or a factor model (`F =~ a + b + c` in "
            "lavaan) tells it that those columns are the items of one scale. The columns can be "
            "named one by one, as a range (`a:b`, `a TO b`) or with `starts_with()`. A mean or "
            "sum that only compares or counts, such as `mean(x == 1)`, is not taken as a score. "
            "The line also tells metacheck whether the scale is scored as a mean or a sum. In a "
            "jamovi (.omv) file, the columns a computed variable's formula uses (`MEAN(a, b, c)`) "
            "count in the same way."
            "\n- **Or store each scale score in the data**, as the exact mean or sum of its "
            "items: a column that equals the mean or sum of other columns in at least 95% of the "
            "complete rows tells metacheck that those columns are its items, also when some items "
            "are reversed."
            "\n- **Mark measurement occasions in the column names**, with T and a number "
            "(`T1_anx_1`, `T2_anx_1`), with wave or session and a number (`wave1_anx_1`), or with "
            "pre, post or baseline (`anx_1_pre`, `anx_1_post`). metacheck then knows these are "
            "one scale answered at several times, not two scales. A bare number (`anx1_1`, "
            "`anx2_1`) can as well number different questions, so it is not read as a time."
        )
    return out


def _scales_section_report(
    scale_groups: Any,
    cb: Any,
    *,
    scale_method: str = "rule",
    scale_unassigned: Any = None,
    no_llm_note: bool,
    text_scales: Any,
    matched: list[Any],
) -> list[Any]:
    """The "Scales" report section (returned as ``scale_report`` for ``scale_check``)."""
    _pstr = cb._pstr
    report: list[Any] = []
    if scale_groups is not None and len(scale_groups) > 0:
        report += _scales_report(scale_groups, cb, scale_method=scale_method)
    elif no_llm_note:
        report += [
            "#### Scales",
            "No set of columns in the data files was recognised as a scale.",
        ]
    if scale_unassigned is not None and len(scale_unassigned) > 0:
        u_files = cb._vals(scale_unassigned, "source_file") or []
        u_n = cb._vals(scale_unassigned, "n") or []
        u_cols = scale_unassigned["columns"].tolist()
        u_lines = [
            f"- {_pstr(u_files[j])}: {int(u_n[j]):d} columns ("
            f"`{'`, `'.join(_pstr(c) for c in list(u_cols[j])[:6])}`"
            f"{', ...' if len(u_cols[j]) > 6 else ''})"
            for j in range(len(scale_unassigned))
        ]
        report += [
            "**Rating columns in no scale.** Each file below holds five or more "
            "columns of ratings that we could not place in a scale. If they are the items "
            "of scales, name each item with the scale's abbreviation and its "
            "number (for example `bfi_1`, `bfi_2`), or add a codebook that lists "
            "the items of each scale:",
            *u_lines,
        ]
    report += cb._scale_text_report(text_scales, matched=matched)
    return report


def _tasks_section_report(
    cb: Any,
    *,
    n_task_files: int,
    n_tasks_found: int,
    tasks_paper_only: list[Any],
) -> list[Any]:
    """The "Tasks" report section (``extract_scales=True`` only)."""
    from metacheck._r.base import plural

    _pstr = cb._pstr
    report: list[Any] = []
    n_tasks_paper_only = len(tasks_paper_only)
    if n_task_files > 0 or n_tasks_paper_only > 0:
        task_lines: list[str] = []
        if n_task_files > 0:
            found = (
                f"{n_tasks_found:d} distinct task{plural(n_tasks_found)} "
                f"{'was' if n_tasks_found == 1 else 'were'}"
                if n_tasks_found > 0
                else "None could be"
            )
            task_lines.append(
                f"{n_task_files:d} data file{plural(n_task_files)} "
                f"contain{'s' if n_task_files == 1 else ''} columns that look like a behavioural "
                "task (reaction times, accuracy, or a block of correct/incorrect items). "
                f"{found} named to a known task."
            )
        if n_tasks_paper_only > 0:
            task_lines.append(
                f"**{n_tasks_paper_only:d} task{plural(n_tasks_paper_only)} named in the "
                f"manuscript {'has' if n_tasks_paper_only == 1 else 'have'} no matching data.** "
                "The trial-level data may not be shared, may live in a file we could not read, "
                "or may use column names we did not recognise. Sharing trial-level data (one "
                "row per trial, with condition, response time and accuracy) would let the task "
                "be verified:"
            )
            task_lines += [f"- {_pstr(t)}" for t in tasks_paper_only]
        if task_lines:
            report += ["#### Tasks", *task_lines]
    return report
