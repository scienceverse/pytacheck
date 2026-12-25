"""Helpers of the parity cases in parity/cases/sync_06124_scales.yaml (R: scale_parity.R)."""

from __future__ import annotations

import contextlib
import io
import json
import shutil
import tempfile
from collections.abc import Mapping, Sequence
from itertools import cycle, islice
from pathlib import Path
from typing import Any

import pandas as pd

import metacheck as mc
from metacheck._r.base import r_sort_key
from metacheck.archives.similar_files import _data_similar_on_disk
from metacheck.datacheck import scale_candidates
from metacheck.datacheck.task_check import _task_check_report
from metacheck.modules._scale_check import _scale_check_result
from metacheck.report.report import report_module_run

REPOS = Path("tests/mod_codebook/fixtures/repos_scales")


def _paper(paper_id: str, *text: str) -> Any:
    paper = mc.test_paper(list(text))
    paper.paper_id = paper_id
    return paper


def result(
    scales: Sequence[str | None] = (),
    tasks: Sequence[str | None] = (),
    paper_only: Sequence[str] = (),
    columns: int = 2,
    task_files: int = 0,
    left: int = 0,
    papers: Sequence[str] = ("p1",),
) -> dict[str, Any]:
    """What scale_check reports: ``None`` in *scales* and *tasks* is a set or a task without a name.

    *paper_only* are tasks only the paper names, *columns* the columns in the data files, *task_files*
    the files with the columns of a task, *left* the files with rating columns left over. The first
    set, task and file are those of the first of *papers*, and so on.
    """

    def of(n: int) -> list[str]:
        return list(islice(cycle(papers), n))

    groups = None
    if scales:
        named = [s is not None for s in scales]
        prefix = ["dass", "q", "swls"][: len(scales)]
        groups = pd.DataFrame(
            {
                "paper_id": of(len(scales)),
                "source_file": "survey.csv",
                "prefix": prefix,
                "n_columns": 7,
                "scale": pd.array([s or pd.NA for s in scales], dtype="string"),
                "confidence": pd.array(["high" if k else pd.NA for k in named], dtype="string"),
                "scale_source": pd.array(
                    ["dictionary" if k else pd.NA for k in named], dtype="string"
                ),
                "columns": [[f"{p}_{i}" for i in range(1, 8)] for p in prefix],
            }
        )
    unassigned = scale_candidates._scale_unassigned_items(None, None)
    if left:
        unassigned = pd.DataFrame(
            {
                "paper_id": of(left),
                "source_file": [f"extra{i}.csv" for i in range(1, left + 1)],
                "n": 6,
                "columns": [[f"v{i}" for i in range(1, 7)]] * left,
            }
        )
    records = []
    for i, (task, paper_id) in enumerate(zip(tasks, of(len(tasks)), strict=True), start=1):
        folder = "data" if task is None else task.lower()
        record: dict[str, Any] = {
            "files": [f"{folder}{i}/s{k}.csv" for k in range(1, 4)],
            "response_time_column": "rt",
            "accuracy_column": "correct",
            "repo_url": f"https://osf.io/abc{i}",
            "paper_id": paper_id,
        }
        if task is not None:
            record |= {
                "name": task.lower(),
                "name_source": "the names of the files",
                "standard_name": f"{task} task",
                "standard_name_confidence": "high",
            }
        records.append(record)
    found = _task_check_report(records, paper_only)
    of_paper = [_paper(p, "x") for p in papers]
    out = _scale_check_result(
        of_paper[0] if len(papers) == 1 else mc.PaperList(of_paper),
        {
            "scale_groups": groups,
            "scale_unassigned": unassigned,
            "scale_report": ["#### Scales", "The sets."] if scales else None,
            "table": pd.DataFrame({"column_name": [f"c{i}" for i in range(columns)]}),
            "task_files_n": task_files,
            "tasks": found["table"],
            "task_feedback": found["feedback"],
            "task_report": found["lines"],
            "task_problems_n": found["problems"],
        },
    )
    keep = ("table", "tasks", "task_feedback", "summary_table", "traffic_light", "report")
    return {k: out[k] for k in (*keep, "summary_text")}


def every_file(repo: str) -> dict[str, Any]:
    """data_check of a deposit with few and small files, all of which are read."""
    out = mc.module_run(
        mc.test_paper("x"), "data_check", local_path=str(REPOS / repo), local_only=True
    )
    return {k: out[k] for k in ("table", "summary_table", "traffic_light", "summary_text")}


def run(repo: str, text: Sequence[str], codebook: Mapping[str, Any] | None = None) -> Any:
    """The three modules of a report in one run."""
    local = {"local_path": str(REPOS / repo), "local_only": True}
    args = {"data_check": local, "scale_check": local}
    if codebook is not None:
        args["codebook_check"] = dict(codebook)
    modules = ["data_check", "codebook_check", "scale_check"]
    ops = report_module_run(_paper("p1", *text), modules, args)
    return {
        m: {
            "traffic_light": ops[m]["traffic_light"],
            "summary_text": ops[m]["summary_text"],
            "summary_table": ops[m]["summary_table"],
            "headings": [str(x) for x in ops[m]["report"] if str(x).startswith("####")],
        }
        for m in modules[1:]
    }


def similar(
    repo: str, papers: Sequence[str] = ("p1",), rows: Sequence[int] | None = None, **limits: Any
) -> pd.DataFrame:
    """Which files of a deposit are taken to be like another one, for papers that share it."""
    folder = REPOS / repo
    paths = sorted(
        (p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()), key=r_sort_key
    )
    files = pd.DataFrame(
        {
            "paper_id": [p for p in papers for _ in paths],
            "repo_url": "https://osf.io/abcde",
            "file_name": [Path(p).name for _ in papers for p in paths],
            "file_path": [p for _ in papers for p in paths],
            "file_location": [str(folder / p) for _ in papers for p in paths],
            "file_url": pd.array([pd.NA] * len(papers) * len(paths), dtype="string"),
        }
    )
    like = _data_similar_on_disk(files, range(len(files)) if rows is None else rows, **limits)
    files["similar_to"] = pd.array(like, dtype="string")
    return files[["paper_id", "file_path", "similar_to"]]


CODE = [
    'dat$act <- rowmeans(dat[, c("act1_1", "act1_2")])',
    "x = df.item1.mean()",
    "y <- foo.bar..baz",
    "theta_mu[1] <- item10 + item_1.",
    "compute hz = mean(h1 to h3).",
    "a. <- 2",
    "df['my col'] = 1",
]


def uses(names: Sequence[str], compressed: bool = False) -> list[bool]:
    """Whether the code uses each name, also with a line of 20,000 letters as in compressed code."""
    lines = [*CODE, "a" * 20_000] if compressed else CODE
    index = scale_candidates._code_name_index(lines)
    return [scale_candidates._code_uses_name(x, index, "\n".join(lines)) for x in names]


def scores(kind: str, decimals: int | None = None, wrong: int = 0) -> dict[str, str | None]:
    """Which column is the mean or the sum of the items, as stored or with one item reversed."""
    items = pd.read_csv(REPOS / "both/data/survey.csv").drop(columns="id").astype(float)
    y = items.sum(axis=1) if kind == "sum" else items.mean(axis=1)
    if decimals is not None:
        y = y.round(decimals)
    y.iloc[:wrong] = 99
    if kind == "reversed":
        items.iloc[:, 2] = 6 - items.iloc[:, 2]
    others = pd.DataFrame({"age": range(1, len(y) + 1), "score": y, "half": y / 2})
    return scale_candidates._stored_score_of(
        items, others, [0, 7 if decimals is None else decimals, 7]
    )


def crate(repo: str) -> dict[str, int]:
    """How many variables the RO-Crate of a folder gives for each of its tables."""
    with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
        folder = Path(tmp) / repo
        shutil.copytree(REPOS / repo, folder)
        mc.repo_file_metadata(folder, output_dir=Path(tmp) / "metadata", quiet=True)
        written = next((Path(tmp) / "metadata").rglob("*crate*json"))
        graph = json.loads(written.read_text("utf-8"))["@graph"]
    tables = {e["@id"]: e for e in graph if e["@id"].endswith(".csv")}
    return {k: len(tables[k].get("metacheck:variables", ())) for k in sorted(tables)}
