"""The files the code names and the program records left out (metacheck 0.6.1.36-0.6.2.30).

Port of the tests added to ``test-reproducibility_check.R``, ``test-similar-files.R`` and
``test-module-reproducibility_check.R``.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from metacheck.archives import download
from metacheck.archives.similar_files import _program_record
from metacheck.repro.core import _repro_plan_names, repro_rewrite_paths, repro_write_scripts
from metacheck.repro.layout import (
    _repro_archive_text,
    _repro_code_folders,
    _repro_fetchable,
    _repro_leave_out_records,
    _repro_lists_files,
    _repro_named_files,
    _repro_needs_left_out,
    _repro_not_downloaded,
    _repro_not_downloaded_text,
    _repro_run_folders,
)
from metacheck.utils import local_options


def listing(paths: Sequence[str], **cols: Any) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "file_name": [p.rpartition("/")[2] for p in paths],
            "file_path": list(paths),
            "file_url": "u",
            "file_location": pd.array([None] * len(paths), dtype="string"),
            **cols,
        }
    )


def which(x: Sequence[bool]) -> list[int]:
    return [i for i, v in enumerate(x) if v]


# -- .repro_named_files() ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "found"),
    [
        # not the image: a folder does not bring in media
        ('f <- list.files("../data/raw/")', [2]),
        ("for f in os.listdir('data/raw'):", [2]),
        ('np.load(f"{i}.npy")', [1]),
        ('load(sprintf("%03d.mat", i))', [0]),
        ('read_edf(paste0(id, ".edf"))', [5]),
        # folders the code makes, or the whole repository
        (['dir.create("data")', "list.files()", 'list.files("./")'], []),
        # a folder kept in a variable, in code that lists a folder
        (['RAW = ROOT / "data" / "raw"', "for f in RAW.iterdir():"], [2]),
        (['raw <- "data/raw"', "f <- list.files(raw, full.names = TRUE)"], [2]),
        ('RAW = ROOT / "data" / "raw"', []),
    ],
)
def test_named_files_by_folder_and_by_names_put_together(code: Any, found: list[int]) -> None:
    s = listing(
        ["x/1.mat", "x/2.npy", "data/raw/s1/3.json", "data/raw/a.png", "y/b.fif", "z/4.edf"]
    )
    assert which(_repro_named_files(s, code)) == found


def test_named_files_of_other_deposits_by_name_only() -> None:
    s = listing(["data/raw/s1/3.json"])
    assert not any(_repro_named_files(s, 'list.files("data/raw")', by_extension=False))


def test_code_folders() -> None:
    code = [
        'glob.glob("d3/**/x*.json")',
        "d = dir('D4\\\\sub')",
        'list.files(path = here::here("d5"))',
        'Path("d6/x.csv")',
    ]
    assert _repro_code_folders(code) == ["d3", "d4/sub", "d5"]


@pytest.mark.parametrize(
    ("code", "found"),
    [
        ('gpd.read_file(DATA / "regions.gdb")', [5, 6]),
        ("load('results')", [7]),
        ("load m/results", [7]),
        # to_crs() converts, it does not save
        ('geo = gpd.read_file(RAW / "tracts.geojson").to_crs(3857)', [9]),
        ('geo.to_file(OUT / "tracts.geojson")', []),
        # at the end of a sentence in a comment
        ("# the areas are in tracts.geojson.", [9]),
    ],
)
def test_named_files_finds_data_sets_and_names_without_extension(
    code: str, found: list[int]
) -> None:
    assert which(_repro_named_files(DATA_SETS, code)) == found


DATA_SETS = listing(
    [
        *("gis/roads.dbf", "gis/roads.shx", "gis/rivers.dbf", "other/roads.dbf", "gis/roads.png"),
        *("a.zip/regions.gdb/a001.gdbtable", "a.zip/regions.gdb/a001.atx", "m/results.mat"),
        *("m/other.mat", "x/tracts.geojson"),
    ],
    repo_url="https://zenodo.org/records/1",
)


@pytest.mark.parametrize(("location", "found"), [("x/roads.shp", [0, 1]), (None, [0, 1, 10])])
def test_named_files_finds_the_parts_of_a_shapefile(location: str | None, found: list[int]) -> None:
    # also when the .shp was downloaded already
    shp = listing(["gis/roads.shp"], repo_url="https://zenodo.org/records/1")
    shp["file_location"] = pd.array([location], dtype="string")
    s = pd.concat([DATA_SETS, shp], ignore_index=True)
    assert which(_repro_named_files(s, 'st_read("gis/roads.shp")')) == found


# -- similar tables are sampled before a run ------------------------------------------------


@pytest.fixture
def tables() -> pd.DataFrame:
    paths = [*(f"data/sub-{i:02d}.csv" for i in range(1, 13)), "all.csv", "a.R", "config.json"]
    return listing(paths, file_size=1000, repo_url="https://zenodo.org/records/1")


def test_similar_tables_are_sampled_before_a_run(tables: pd.DataFrame) -> None:
    want = download._run_download_want
    assert want(tables) == [True] * 15
    assert want(tables, sampled=True) == [False] * 12 + [True] * 3
    # not when every file is to be read, nor from an archive that brings them all
    with local_options({"metacheck.sample_similar": False}):
        assert want(tables, sampled=True) == [True] * 15
    assert want(tables.assign(repo_url="https://github.com/a/b"), sampled=True) == [True] * 15
    # fewer than ten are no group
    assert want(tables.iloc[3:], sampled=True) == [True] * 12


@pytest.mark.parametrize("by_extension", [True, False])
@pytest.mark.parametrize(
    "code",
    [
        "f <- list.files(folder)",
        "for f in os.listdir(p):",
        "p.iterdir()",
        "f <- list.files()",
        "d <- arrow::open_dataset(folder)",
        "files = dir(fullfile(p, 'x'));",
    ],
)
def test_similar_tables_are_fetched_when_the_code_lists_files(
    tables: pd.DataFrame, code: str, by_extension: bool
) -> None:
    # three of them are on disk after data_check's look: a script that lists files would take the
    # three for all, whichever way
    on_disk = [0, 5, 11, 12, 13, 14]
    tables.loc[on_disk, "file_location"] = "x"
    rest = [i for i in range(12) if i not in on_disk]
    assert which(_repro_named_files(tables, code, by_extension)) == rest


def test_similar_tables_are_not_fetched_when_the_code_lists_nothing(tables: pd.DataFrame) -> None:
    tables.loc[[0, 5, 11, 12, 13, 14], "file_location"] = "x"
    assert not any(_repro_named_files(tables, "d <- read.csv('all.csv')"))
    assert which(_repro_named_files(tables, "d <- read.csv('data/sub-04.csv')")) == [3]
    assert not _repro_lists_files(["dir.create('out'); globals(); x$dir <- 1"])


# -- .program_record() ----------------------------------------------------------------------

SHA = "1165c1e6" * 8
HASH = "f62f0441c8c1903d87ac88a4c6c2c14ab4f5d926f957372a362e89e5d6211f61"


@pytest.mark.parametrize(
    ("kind", "name", "lines"),
    [
        # the log of an AI assistant, and of a program
        (
            "log",
            "x.jsonl",
            [
                '{"type":"user","message":{"role":"user","content":"Read the data"}}',
                '{"type":"assistant","uuid":"a","message":{"role":"assistant","usage":'
                '{"input_tokens":3}}}',
                '{"type":"assistant","uuid":"b","message":{"role":"assistant"},"durationMs":12}',
            ],
        ),
        (
            "log",
            "x.jsonl",
            [
                '{"level":"info","time":1785186618,"message":"started"}',
                '{"level":"error","time":1785186619,"message":"no such file"}',
            ],
        ),
        (
            "log",
            "x.jsonl",
            [
                '{"timestamp":"2026-10-06T00:12:01Z","type":"session_meta","payload":{"id":"a1"}}',
                '{"timestamp":"2026-10-06T00:12:02Z","type":"event_msg","payload":'
                '{"model_context_window":258400}}',
            ],
        ),
        # lists of files
        (
            "file list",
            "x.json",
            [f'{{"files":[{{"path":"data/a.csv","sha256":"{HASH}","size":12}}]}}'],
        ),
        (
            "file list",
            "x.json",
            ['{"readonly":[{"source":"/opt/x/data/a.csv","target":"data/a.csv"}]}'],
        ),
        # data: trials, the events of an experiment, a conversation, posts, stimuli
        (
            None,
            "x.json",
            ['[{"trial_type":"stroop","rt":512},{"trial_type":"survey","response":"yes"}]'],
        ),
        (
            None,
            "x.jsonl",
            ['{"event":"trial_started","time":1.2}', '{"event":"response","key":"f","time":1.9}'],
        ),
        (None, "x.json", ['[{"type":"user","text":"Hello"},{"type":"assistant","text":"Hi"}]']),
        (
            None,
            "x.jsonl",
            [
                '{"id":1,"created_at":"2026-01-02","text":"a post"}',
                '{"id":2,"created_at":"2026-01-03","text":"a reply","reply_to":1}',
            ],
        ),
        (
            None,
            "x.json",
            ['[{"image":"img/a.png","condition":"old"},{"image":"img/b.png","condition":"new"}]'],
        ),
        # a log or a list of files with a measured value
        (
            None,
            "x.jsonl",
            ['{"type":"item.completed","score":0.81}', '{"type":"turn.completed","text":"x"}'],
        ),
        (
            None,
            "x.json",
            [
                '{"files":[{"path":"a.wav","md5":"0123456789abcdef0123456789abcdef",'
                '"loudness":61.2}]}'
            ],
        ),
        # the settings or the result of one run: a script may count them
        (None, "x.json", ['{"session_id":"R023","status":"byte_identical","exit_code":0}']),
        # not JSON, not complete, empty
        (None, "x.csv", ["a,b", "1,2"]),
        (None, "x.jsonl", ['{"type":"item.completed"']),
        (None, "x.jsonl", []),
        # checksums
        ("checksums", "x.sha256", [f"{SHA}  data/a.csv", f"{SHA} *b c.csv"]),
        ("checksums", "x.md5", ["0a1b2c3d" * 4]),
        ("checksums", "x.sha256", [f"SHA256 (a.csv) = {SHA}"]),
        (None, "x.sha256", [f"{SHA}  a.csv", "a,b"]),
        # checksums under another extension are not looked at
        (None, "x.txt", [SHA]),
        # the logs of programs
        (
            "log",
            "x.log",
            [
                "2026-09-08T00:28:22.577609Z ERROR codex_core::tools::router: verification failed",
                '    "rings": 34, 0.21',
                "2026-09-08T00:28:23Z  INFO done",
            ],
        ),
        (
            "log",
            "x.log",
            [
                "2026-09-08 10:00:01,123 - root - INFO - reading a.csv",
                "2026-09-08 10:00:02,001 - root - WARNING - slow",
            ],
        ),
        (None, "x.log", ["[2026-09-08 10:00:01] [error] no such file"]),
        # PsychoPy, Presentation, a table
        (
            None,
            "x.log",
            ["12.5893 \tWARNING \tUser requested fullscreen with size [2560 1440]"],
        ),
        (None, "x.log", ["5.25 \tEXP \tCreated window1", "6.79 \tDATA \tKeypress: f"]),
        (None, "x.log", ["2026-01-02 10:00:01 INFO start", "2026-01-02 10:00:02 DATA Keypress: f"]),
        (None, "x.log", ["Scenario - dp_emo", "49\t601\tPicture\tinst\t17053185"]),
        (None, "x.log", ["subject,date,rt", "1,2020-11-16,512"]),
        # results: a value in an entry, or a table below it
        (None, "x.log", ["2026-01-02 10:00:01 INFO epoch 3 loss=0.23"]),
        (None, "x.log", ["2026-01-02 10:00:01 INFO accuracy 0.81"]),
        (None, "x.log", ["2026-01-02 10:00:01 INFO results", "a 12 13"]),
    ],
)
def test_program_record(tmp_path: Path, kind: str | None, name: str, lines: list[str]) -> None:
    f = tmp_path / name
    f.write_text("".join(f"{x}\n" for x in lines), encoding="utf-8")
    assert _program_record(str(f)) == kind


def test_program_record_of_a_file_that_is_not_there(tmp_path: Path) -> None:
    assert _program_record(str(tmp_path / "none.json")) is None
    assert _program_record(None) is None


# -- .repro_leave_out_records() -------------------------------------------------------------

LOG = """\
{"type":"thread.started","thread_id":"a1"}
{"type":"item.completed","item":{"id":"item_0","type":"agent_message","text":"I read the files"}}
{"type":"item.completed","item":{"id":"item_1","exit_code":0,"command":"ls"}}
{"type":"turn.completed","usage":{"input_tokens":512,"output_tokens":31}}
"""
TRIAL = (
    '[{"trial_type":"html-keyboard-response","rt":512,"response":"f"},'
    '{"trial_type":"survey","rt":803}]\n'
)


class Fetch:
    """Gives each file asked for its text, and keeps which were asked for."""

    def __init__(self, folder: Path, text_of: Callable[[int], str]) -> None:
        self.folder = folder
        self.text_of = text_of
        self.asked: list[int] = []

    def __call__(self, rows: list[int]) -> list[str | None]:
        self.asked += rows
        out: list[str | None] = []
        for i in rows:
            f = self.folder / f"{i}_x.jsonl"
            f.write_text(self.text_of(i), encoding="utf-8")
            out.append(str(f))
        return out


@pytest.fixture
def runs() -> pd.DataFrame:
    """Twelve logs, twelve data files, and one log of another repository"""
    return listing(
        [
            *(f"runs/{i:02d}/events.jsonl" for i in range(1, 13)),
            *(f"data/sub-{i:02d}_task.json" for i in range(1, 13)),
            "other/events.jsonl",
        ],
        repo_url=["https://github.com/a/b"] * 24 + ["https://osf.io/abcde"],
    )


@pytest.fixture
def fetch(tmp_path: Path) -> Fetch:
    return Fetch(tmp_path, lambda i: TRIAL if 12 <= i < 24 else LOG)


@pytest.fixture
def left_out(runs: pd.DataFrame, fetch: Fetch) -> pd.DataFrame:
    return _repro_leave_out_records(runs, [True] * 25, fetch)


def test_logs_are_left_out_and_nothing_else(left_out: pd.DataFrame, fetch: Fetch) -> None:
    # three files of each group are looked at
    assert sorted(fetch.asked) == [0, 5, 11, 12, 17, 23]
    # the logs are left out, the three that were fetched too
    assert which(left_out["left_out"].notna()) == list(range(12))
    assert left_out["file_location"].iloc[:12].isna().all()
    assert "12 files such as events.jsonl, logs" in left_out["left_out"].iloc[0]
    # nor are they fetched later; the data and the one log of another repository are
    assert which(_repro_fetchable(left_out)) == [i for i in range(12, 25) if i not in (12, 17, 23)]


def test_all_are_kept_when_one_is_no_such_record(runs: pd.DataFrame, tmp_path: Path) -> None:
    logs = runs.iloc[:12]
    mixed = Fetch(tmp_path, lambda i: TRIAL if i == 5 else LOG)
    assert "left_out" not in _repro_leave_out_records(logs, [True] * 12, mixed)
    # or cannot be fetched
    out = _repro_leave_out_records(logs, [True] * 12, lambda rows: [None] * len(rows))
    assert "left_out" not in out


def test_files_that_are_not_looked_at(runs: pd.DataFrame, fetch: Fetch) -> None:
    # fewer than 10 files, files in an archive, and files the code does not name
    pd.testing.assert_frame_equal(
        _repro_leave_out_records(runs.iloc[:9], [True] * 9, fetch), runs.iloc[:9]
    )
    z = runs.assign(archive_member=runs["file_path"])
    pd.testing.assert_frame_equal(_repro_leave_out_records(z, [True] * 25, fetch), z)
    pd.testing.assert_frame_equal(_repro_leave_out_records(runs, [False] * 25, fetch), runs)
    with local_options({"metacheck.sample_similar": False}):
        pd.testing.assert_frame_equal(_repro_leave_out_records(runs, [True] * 25, fetch), runs)
    assert fetch.asked == []


def test_empty_files_are_not_looked_at(runs: pd.DataFrame, fetch: Fetch) -> None:
    # the sample comes from the others
    logs = runs.iloc[:12].assign(file_size=[0] * 10 + [50, 50])
    out = _repro_leave_out_records(logs, [True] * 12, fetch)
    assert "logs" in out["left_out"].iloc[0]
    assert fetch.asked == [10, 11]
    fetch.asked = []
    out = _repro_leave_out_records(logs.assign(file_size=0), [True] * 12, fetch)
    assert "12 files such as events.jsonl, which are empty" in out["left_out"].iloc[0]
    assert fetch.asked == []


CODE = {
    "name.py": ['x = open(run / "events.jsonl")'],
    "folder.py": ['os.listdir("runs/01")'],
    "ext.py": ['glob("*.jsonl")'],
    "comment.py": ["# reads events.jsonl", "x = 1"],
    "save.py": ['df.to_json("events.jsonl")'],
    "data.py": ['glob("data/*.json")'],
    "above.py": ['ROOT = Path("runs"); pd.read_csv(ROOT / "x.csv")'],
}


def test_scripts_that_need_the_files_left_out(runs: pd.DataFrame, left_out: pd.DataFrame) -> None:
    # as in R, the one log of another repository has the extension but not the repository
    need = _repro_needs_left_out(left_out, CODE, "Python")
    assert need["script"].tolist() == ["name.py", "folder.py", "ext.py"]
    assert set(need["file"]) == {left_out["left_out"].iloc[0]}
    assert len(_repro_needs_left_out(runs, CODE, "Python")) == 0
    # a pattern of an extension that other files have too says nothing
    other = left_out.copy()
    other.loc[12, "file_name"] = "answers.jsonl"
    need = _repro_needs_left_out(other, CODE, "Python")
    assert need["script"].tolist() == ["name.py", "folder.py"]
    assert "12 files such as events.jsonl" in (_repro_not_downloaded_text(need) or "")


def test_a_script_that_stops_on_a_file_left_out_names_the_group_once(
    left_out: pd.DataFrame,
) -> None:
    runs_done = pd.DataFrame(
        {
            "file_name": ["a.R"],
            "outcome": ["errored"],
            "error": ["cannot open file 'events.jsonl': No such file or directory"],
            "stderr": [""],
        }
    )
    got = _repro_not_downloaded(runs_done, left_out.iloc[:12])
    assert got["file"].tolist() == [left_out["left_out"].iloc[0]]
    assert got["size"].isna().all()


# -- names prepared once, and nothing written without time ----------------------------------


def test_rewrite_paths_gives_the_same_with_the_names_prepared() -> None:
    """repro_rewrite_paths gives the same with the names of the plan prepared (#839)"""
    plan = pd.DataFrame(
        {
            "file_name": ["d.csv", "d.csv", "Relative cover.csv", "t.csv"],
            "target_path": ["ex1/d.csv", "ex2/d.csv", "ex1/Relative cover.csv", "ex1/t.csv"],
            "current_path": ["./ex1/d.csv", "./ex2/d.csv", "ex1/Relative cover.csv", "ex1/t.csv"],
            "original_target": [None, None, None, "ex1/t.xlsx"],
        }
    )
    code = [
        'read.csv("ex2/d.csv")',
        'read.csv("relative_cover.csv")',
        'read_excel("t.xlsx")',
        'read.csv("no.csv")',
    ]
    prepared = repro_rewrite_paths(code, "ex1/a.R", plan, plan_names=_repro_plan_names(plan))
    pd.testing.assert_frame_equal(prepared, repro_rewrite_paths(code, "ex1/a.R", plan))
    target = dict(zip(prepared["ref"], prepared["target"], strict=True))
    assert target["ex2/d.csv"] == "ex2/d.csv"
    assert target["relative_cover.csv"] == "ex1/Relative cover.csv"
    # a plan without the optional columns
    names = _repro_plan_names(pd.DataFrame({"file_name": ["A/B c.CSV"], "target_path": ["x"]}))
    assert names["base"] == ["b c.csv"]
    assert names["current"] == [None]
    assert names["orig_ext"] == [""]


def test_run_folders_of_scripts_that_name_no_path() -> None:
    """.repro_run_folders runs a script from its own folder when no script names a path (#839)"""
    plan = pd.DataFrame(
        {"file_name": ["a.R", "b.R"], "target_path": ["Top/a.R", "x/y/b.R"]}
    ).assign(current_path=["Top/a.R", "x/y/b.R"])
    got = _repro_run_folders(
        ["Top/a.R", "x/y/b.R"],
        {"a.R": ["x <- 1"], "b.R": ["y <- 1"]},
        plan,
        pd.DataFrame({"file_name": ["a.R", "b.R"]}),
    )
    assert got == ["Top", "x/y"]


def test_archive_text_counts_names_between_quotes_or_slashes() -> None:
    s = pd.DataFrame(
        {
            "file_name": ["P01.json"],
            "file_path": ["behaviour_data/P01.json"],
            "file_path_deposit": ["behaviour_data.zip/behaviour_data/P01.json"],
        }
    )
    # a name counts only between quotes or slashes, whatever its case, and also when it holds a
    # quote itself (#839)
    assert _repro_archive_text(s, [["x <- 'my behaviour_data'; behaviour_data <- 1"]]) == ""
    assert "only inside" in _repro_archive_text(s, [["f <- 'C:\\\\study\\\\P01.json'"]])
    own = "author's data.csv"
    s = pd.DataFrame(
        {"file_name": [own], "file_path": [own], "file_path_deposit": [f"d.zip/{own}"]}
    )
    assert "only inside `d.zip`" in _repro_archive_text(s, [[f'read.csv("{own}")']])


def test_write_scripts_without_writing(tmp_path: Path) -> None:
    """repro_write_scripts(write = FALSE) gives the same columns and writes nothing"""
    code = {"a.R": ["setwd('C:/me')"], "b.R": ["x <- 1"]}
    no = repro_write_scripts(code, {}, None, tmp_path, write=False)
    assert os.listdir(tmp_path) == []
    yes = repro_write_scripts(code, {}, None, tmp_path)
    assert no.dtypes.to_dict() == yes.dtypes.to_dict()
    assert no["setwd_removed"].tolist() == [0, 0]
    assert no["script_path"].isna().all()
    assert len(repro_write_scripts({}, {}, None, tmp_path, write=False)) == 0
