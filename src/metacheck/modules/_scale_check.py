"""Helpers for the ``scale_check`` built-in module (port of ``R/scale-check.R``)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from metacheck._values import as_int, as_str, is_missing

if TYPE_CHECKING:
    import pandas as pd

__all__ = ["_scale_check_args", "_scale_check_result", "_scale_task_advice"]

_NA_REPLACE = {
    "scales_n": 0,
    "scales_recognised_n": 0,
    "scales_not_recognised_n": 0,
    "rating_files_no_scale_n": 0,
    "tasks_n": 0,
    "task_naming_findings_n": 0,
}

_NO_ITEMS = "We found no data columns in which to look for scales and experimental tasks."

#: What makes the items of a scale and the trials of a task findable, for data files in which
#: neither was found (:func:`_scale_task_advice`).
_SCALE_TASK_ADVICE = (
    "#### Making scales and tasks findable",
    "We found no questionnaire scales and no experimental tasks in the shared data files. "
    "If the data do hold them, they are stored or named in a way that we do not recognise. "
    "The following lets metacheck (and anyone reusing the data) find them.",
    "**Scales:**\n"
    "- **Number the items, with one shared start**, and keep a scale's columns next to each other: "
    "`DASS_1`, `DASS_2`, ... `DASS_21`.\n"
    "- **Define the instrument in the paper with its abbreviation, and begin the column names with "
    "it.**\n"
    "- **Give the wording of each item**, as variable labels or in a codebook, or share the script "
    "that scores the scales.",
    "**Experimental tasks:**\n"
    "- **Share the data of the single trials**, one row per trial, and not only the averages per "
    "participant. The file that the experiment program wrote (PsychoPy, jsPsych, Inquisit, E-Prime, "
    "OpenSesame, Gorilla, lab.js) is read as it is, but of E-Prime only the text file (.txt), "
    "not .edat or .edat2.\n"
    "- **Store them as a table with one header row of column names**, in a csv, tsv or Excel file. "
    "A file without column names, a table with one column per participant, or data stored only as a "
    "list in an R or MATLAB file are often not read as trials.\n"
    "- **Name the response time column `rt`**, or `response_time` or `reaction_time`, and use it "
    "for the time of one answer. Do not use these names for averages, totals or transformed times "
    "(`mean_rt`, `log_rt`).\n"
    "- **Name the column that says whether the answer was right `correct` or `accuracy`**, with 1 "
    "for right and 0 for wrong. A column of points, a score or a share of right answers is not read "
    "as right and wrong.\n"
    "- **Add a column that names the participant** (`participant`, `subject`), or store one file "
    "per participant, all in one folder and with the same columns.\n"
    "- **Give each condition a column of its own, with words as values**: a column `condition` or "
    "`congruency` with `congruent` and `incongruent`, not 1 and 2.\n"
    "- **Name the task** in the file name or in a column `task` (`stroop_sub01.csv`), with the "
    "name the paper uses, and mark the practice trials in a column (`practice`).\n"
    "- **Share the experiment program and the analysis script.** The columns the script groups by, "
    "and the variables of a PsychoPy Builder program (.psyexp), tell metacheck which columns are "
    "the conditions.",
)


def _scale_task_advice() -> list[str]:
    """The lines of the report with the general advice (port of ``.scale_task_advice()``)."""
    return list(_SCALE_TASK_ADVICE)


def _scale_check_args(
    modules: Sequence[Any],
    args: Mapping[str, Mapping[str, Any]] | None = None,
    labels: Sequence[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """The module arguments of a run in which ``codebook_check`` comes before ``scale_check``.

    Port of ``R/scale-check.R::.scale_check_args()``. ``codebook_check`` then finds the scales in its
    own run (``extract_scales``) and leaves their report to ``scale_check``, so the data files are read
    once: without this, ``scale_check`` finds no scale results and runs ``codebook_check`` a second
    time. An ``extract_scales`` that the caller gave is kept, and so are the other arguments. *args*
    maps the *labels* of the modules (by default the names they were given by) to their arguments.
    """
    from metacheck.report.report import _builtin_name, _label

    out = {label: dict(given or {}) for label, given in (args or {}).items()}
    names = [_builtin_name(m) for m in modules]
    if "codebook_check" not in names or "scale_check" not in names:
        return out
    at = names.index("codebook_check")
    if at > names.index("scale_check"):
        return out
    label = labels[at] if labels is not None else _label(modules[at])
    given = out.get(label) or {}
    if given.get("extract_scales") is None:
        out[label] = {"extract_scales": True, "scale_report": False, **given}
    return out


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


def _task_problem_papers(feedback: Any, of_tasks: Sequence[str | None]) -> list[str | None]:
    """The paper of each finding on naming that the authors can act on (see ``_task_check_report()``)."""
    if feedback is None:
        return []
    return [
        of_tasks[int(k) - 1]
        for kind, k in zip(feedback["kind"], feedback["task"], strict=True)
        if kind in ("no name", "split by name")
    ]


def _scale_check_result(paper: Any, found: Mapping[str, Any]) -> dict[str, Any]:
    """Assemble the output dict of the ``scale_check`` module.

    Port of ``R/scale-check.R::.scale_check_result()``. *found* holds
    ``codebook_check``'s scale results (``scale_groups``, ``scale_report``,
    ``scales_osd``, ``scale_unassigned``, ``scale_groups_dropped``), its
    ``table`` (one row per column of the data files) and ``task_files_n`` (how
    many files have the columns of a task), and the tasks of the trial-level
    files (``tasks``, ``task_feedback``, ``task_report``, ``task_problems_n``).

    Data with neither a scale nor a task get general advice ("info"). Tasks
    whose files do not name them, or that only the names of their files keep
    apart, make the result yellow; tasks without such findings make a result
    without scales green.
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

    # the tasks in the trial-level files, and the findings on their file names
    tasks = found.get("tasks")
    n_tasks = len(tasks) if isinstance(tasks, pd.DataFrame) else 0
    n_task_problems = as_int(found.get("task_problems_n")) or 0
    task_lines: list[Any] = list(found.get("task_report") or [])
    columns = found.get("table")
    n_columns = len(columns) if isinstance(columns, pd.DataFrame) else 0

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
        # data in which no scale and no task was recognised: how to make them findable
        # (the paper may also describe instruments whose items are not in the data)
        advise = n_columns > 0 and n_tasks == 0 and not as_int(found.get("task_files_n"))
        if advise:
            lines += _scale_task_advice()
        tl = "info" if lines else "na"
        summary_text = (
            "We found no scales and no experimental tasks in the shared data. If the data hold "
            "them, the report says how to make them findable."
            if advise
            else _NO_ITEMS
        )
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
        n_ok = int(table["recognised"].fillna(False).sum()) if len(table) else 0
        summary_text = (
            f"We recognised {n_ok:d} scale{s_pl(n_ok)} in the shared data, and found columns that "
            f"could be a scale but were not recognised as one: {', '.join(what)}."
        )

    # the tasks, under the scales
    lines += task_lines
    if n_tasks > 0:
        summary_text += (
            f" We found {n_tasks:d} experimental task{s_pl(n_tasks)} in the trial-level data files"
        )
        if n_task_problems > 0:
            tl = "yellow"
            summary_text += (
                ", and the names of some of their files do not say which task they hold or keep "
                "the files of one task apart"
            )
        elif tl in ("na", "info"):
            tl = "green"
        summary_text += "."
    elif task_lines and tl == "na":
        tl = "info"

    # per paper, also for one with rating columns in no scale or with tasks only
    def paper_ids(df: Any) -> list[str | None]:
        return _col_chr(df, "paper_id", len(df)) if isinstance(df, pd.DataFrame) else []

    of_scales = paper_ids(table)
    has_paper = isinstance(unassigned, pd.DataFrame) and "paper_id" in unassigned.columns
    of_left = paper_ids(unassigned) if has_paper else []
    of_tasks = [p or _first_paper_id(paper, groups) for p in paper_ids(tasks)]
    of_problems = _task_problem_papers(found.get("task_feedback"), of_tasks)
    ids = list(dict.fromkeys([*of_scales, *of_left, *of_tasks]))
    ids = ids or [_first_paper_id(paper, groups)]

    def per_paper(of: Sequence[str | None]) -> list[int]:
        n = Counter(of)
        return [n[p] for p in ids]

    scales_n = pd.Series(per_paper(of_scales), dtype="float64")
    scales_rec = pd.Series(
        per_paper(
            [p for p, r in zip(of_scales, table["recognised"].tolist(), strict=True) if r is True]
        ),
        dtype="float64",
    )
    one = len(ids) == 1
    summary_table = pd.DataFrame(
        {
            "paper_id": pd.Series([pd.NA if v is None else v for v in ids], dtype="string"),
            "scales_n": scales_n,
            "scales_recognised_n": scales_rec,
            "scales_not_recognised_n": scales_n - scales_rec,
            "rating_files_no_scale_n": pd.Series(
                per_paper(of_left) if has_paper else [n_left] * len(ids), dtype="Int64"
            ),
            "tasks_n": pd.Series(per_paper(of_tasks), dtype="Int64"),
            "task_naming_findings_n": pd.Series(
                [n_task_problems] if one else per_paper(of_problems), dtype="Int64"
            ),
        }
    )

    return {
        "table": table,
        "scales_osd": found.get("scales_osd"),
        "scale_unassigned": unassigned,
        "scale_groups_dropped": found.get("scale_groups_dropped"),
        "tasks": tasks,
        "task_feedback": found.get("task_feedback"),
        "summary_table": summary_table,
        "na_replace": dict(_NA_REPLACE),
        "traffic_light": tl,
        "report": lines,
        "summary_text": summary_text,
    }
