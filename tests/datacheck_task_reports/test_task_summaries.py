"""The summary columns of a task, and what the authors' scripts say (port of metacheck's
test-task-summaries.R, and faults of it that are fixed).

The part of test-task-summaries.R about the RO-Crate belongs to the tests of the crate. The deposits in
``fixtures/`` are written by ``make_fixtures.py``.
"""

from __future__ import annotations

import time
import tracemalloc
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from metacheck.datacheck._task_grouping import _repo_metadata_tasks
from metacheck.datacheck._task_roles import _TASK_STD_COLS, CodeWords
from metacheck.datacheck.task_summaries import (
    TaskCode,
    _Exclusion,
    _task_code_bounds,
    _task_code_files,
    _task_code_is_experiment,
    _task_code_words,
    _task_id_key,
    _task_named_in_code,
    _task_rule_code,
    _task_summaries,
)

FIXTURES = Path(__file__).parent / "fixtures"


def summaries(folder: Path, **kwargs: Any) -> list[dict[str, Any]]:
    files = sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())
    tasks = _repo_metadata_tasks(folder, files, **kwargs)
    assert len(tasks) == 1
    return tasks[0].get("summaries") or []


def test_the_summary_columns_of_a_task_and_how_they_were_made() -> None:
    by_column = {s["column"]: s for s in summaries(FIXTURES / "stroop")}
    assert set(by_column) == {
        "rt_congruent",
        "rt_incongruent_trimmed",
        "error_pct",
        "accuracy_incongruent",
        "n_errors",
        "median_s",
        "stroop_effect",
    }
    congruent = by_column["rt_congruent"]
    assert congruent["participant_column"] == "pp"
    assert congruent["condition"] == "congruency == 'congruent'"
    assert congruent["exclusion"] == "none"
    assert congruent["agreement"] == 1
    trimmed = by_column["rt_incongruent_trimmed"]
    assert trimmed["exclusion"] == "response times 0 to 3000 ms"
    assert trimmed["code"] == ["analysis.R:3"]
    assert by_column["error_pct"]["form"] == "as the percentage of errors"
    assert by_column["median_s"]["statistic"] == "median"
    effect = by_column["stroop_effect"]
    assert effect["statistic"] == "difference"
    assert effect["difference"] in (
        "incongruent minus congruent",
        "congruent minus incongruent",
    )


def test_no_table_is_searched_without_summaries() -> None:
    assert summaries(FIXTURES / "stroop", summaries=False) == []


def test_means_over_the_correct_trials_are_not_labelled_as_over_all_trials() -> None:
    """The two differ by less than the 1% within which a stored value agrees (#915)."""
    by_column = {s["column"]: s for s in summaries(FIXTURES / "correct_trials")}
    assert by_column["rt_all"]["trials"] == "all"
    assert by_column["rt_correct"]["trials"] == "correct"
    assert by_column["rt_correct"]["agreement"] == 1


def test_a_difference_the_other_way_round_in_another_unit() -> None:
    """Incongruent minus congruent, in seconds and in percent: the usual form of an effect."""
    found = {s["column"]: s for s in summaries(FIXTURES / "effects")}
    for column, measure, form in (
        ("effect_s", "response time", "in seconds, with the opposite sign"),
        ("effect_pct_correct", "accuracy", "as a percentage, with the opposite sign"),
    ):
        s = found[column]
        assert (s["measure"], s["statistic"], s["form"]) == (measure, "difference", form)
        assert s["difference"] == "congruent minus incongruent"
        assert (s["exclusion"], s["agreement"]) == ("none", 1)


def test_small_numbers_are_no_count_that_is_0_for_everyone() -> None:
    """No participant has a trial without a response, and 0 is within half a trial of any small number."""
    found = {s["column"]: s for s in summaries(FIXTURES / "effects")}
    assert set(found) == {"effect_s", "effect_pct_correct", "error_rate"}
    errors = found["error_rate"]
    assert (errors["measure"], errors["statistic"]) == ("accuracy", "proportion")
    assert (errors["form"], errors["agreement"]) == ("as the share of errors", 1)


def test_the_averages_of_the_cells_of_two_conditions() -> None:
    """A design with two conditions and no further factor, in seconds; the script leaves out times over
    1 s in one of the tables."""
    found = summaries(FIXTURES / "cueing")
    cells = {s["column"]: s["condition"] for s in found if s["file"] == "cell_means.csv"}
    assert cells == {
        **{
            f"{validity}_{soa}": f"validity == '{validity}' & soa == '{soa}'"
            for validity in ("valid", "invalid")
            for soa in (100, 300, 800)
        },
        "soa_300": "soa == '300'",
    }
    # the rows of a long table are chosen by the condition, not by a measure ("pct_correct == '87.5'")
    long = {(s["row_filter"], s["column"]): s for s in found if s["file"] == "long_means.csv"}
    assert set(long) == {
        (f"cue == '{cue}'", column)
        for cue in ("valid", "invalid")
        for column in ("mean_rt", "mean_rt_ms", "pct_correct")
    }
    for (_, column), s in long.items():
        # (a bound on the response times is not about a percentage of all trials)
        only_fast = column == "mean_rt_ms"
        assert s["exclusion"] == ("response times 0 to 1000 ms" if only_fast else "none")
        assert s.get("code") == (["analysis.R:2"] if only_fast else None)


def test_the_averages_of_a_block() -> None:
    """The block is a standard column of the trials, and one that authors average over."""
    found = {s["column"]: s for s in summaries(FIXTURES / "blocks")}
    for b in (1, 2, 3):
        rt, accuracy = found[f"rt_block{b}"], found[f"accuracy_block{b}"]
        assert (rt["measure"], accuracy["measure"]) == ("response time", "accuracy")
        for s in (rt, accuracy):
            assert (s["condition"], s["trials"]) == (f"block == '{b}'", "all")
            assert (s["exclusion"], s["agreement"]) == ("none", 1)


def script(folder: Path, name: str, *lines: str) -> str:
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join([*lines, ""]), encoding="utf-8")
    return str(path)


def test_the_exclusion_bounds_of_a_script(tmp_path: Path) -> None:
    path = script(
        tmp_path,
        "analysis.R",
        "d <- d %>% filter(rt > 200, rt < 4000)",
        "d2 <- subset(d, RT_sec >= 0.05)",
        "d <- d[abs(scale(d$rt)) < 2.5, ]",
        "x <- between(d$latency, 150, 3000)",
        "m <- mean(age > 18)",
    )
    found = _task_code_bounds([path], ["RT_sec"])
    assert set(found.bounds) == {200, 4000, 0.05, 150, 3000}
    assert found.sd == (2.5,)
    assert found.where.loc[found.where["number"] == 150, "line"].tolist() == [4]
    nothing = _task_code_bounds([])
    assert (nothing.bounds, nothing.sd, len(nothing.where)) == ((), (), 0)


@pytest.mark.parametrize(
    ("name", "line", "bounds", "sd"),
    [
        # the digits of a name are no bound
        ("a.R", "d <- subset(d, key_resp_2.rt < 3)", (3,), ()),
        ("a.R", "d <- subset(d, abs(scale(rt_2)) < 3.5)", (), (3.5,)),
        ("a.R", "d <- subset(d, rt < 1e4)", (10000,), ()),
        ("a.R", 'd <- d[d[["rt"]] > 180, ]', (180,), ()),
        ("a.py", "df = df[df.rt > 0.25]", (0.25,), ()),
        ("a.py", "df = df[df['response_time'] < 4.5]", (4.5,), ()),
        # "rt" inside another word is no response time
        ("a.R", "plot(sort(participants$age), sd = 1.5)", (), ()),
        ("a.R", "m <- mean.rt < 300", (), ()),
    ],
)
def test_statements_about_response_times(
    tmp_path: Path, name: str, line: str, bounds: tuple[float, ...], sd: tuple[float, ...]
) -> None:
    found = _task_code_bounds([script(tmp_path, name, line)], ["key_resp_2.rt"])
    assert (found.bounds, found.sd) == (bounds, sd)


def test_identifiers_of_participants_are_made_comparable() -> None:
    assert _task_id_key(["Sub-01", "s002.csv", " 7 "], "number") == ["1", "2", "7"]
    assert _task_id_key(["P01_2020-01-05.csv"], "plain") == ["p01_2020-01-05"]
    assert _task_id_key(["data/P01_x.csv"], "digits") == ["1"]
    # a number is the same participant as its text
    assert _task_id_key([100000.0, 12, None, "anna"], "digits") == ["100000", "12", None, None]


def test_the_code_files_with_the_analysis(tmp_path: Path) -> None:
    analysis = script(
        tmp_path,
        "analysis/analysis.R",
        "d <- read.csv('data.csv')",
        "d <- d[d$rt > 200, ]",
        "t.test(rt ~ cond, d)",
    )
    script(tmp_path, "copy/analysis.R", *Path(analysis).read_text().splitlines())
    in_python = script(
        tmp_path,
        "analysis/analysis.py",
        "import pandas as pd",
        "d = pd.read_csv('data.csv')",
        "d = d[d.rt > 200]",
        "print(d.groupby('cond').rt.mean())",
    )
    # an experiment PsychoPy's Builder wrote, and two written by hand
    builder = script(
        tmp_path,
        "task_lastrun.py",
        "#!/usr/bin/env python",
        '"""',
        "This experiment was created using PsychoPy3 Experiment Builder (v2023.2.2),",
        '"""',
        "from psychopy import visual",
    )
    by_hand = script(
        tmp_path,
        "run_experiment.py",
        "from psychopy import visual, event, core",
        "win = visual.Window()",
        "keys = event.waitKeys()",
        "win.flip()",
    )
    matlab = script(
        tmp_path, "run_block.m", "Screen('OpenWindow', 0);", "KbWait;", "Screen('Flip', w);"
    )
    script(tmp_path, "node_modules/helper.R", "x <- 1")
    assert all(map(_task_code_is_experiment, (builder, by_hand, matlab)))
    assert not any(map(_task_code_is_experiment, (analysis, in_python)))
    paths = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file())
    kept = _task_code_files(tmp_path, paths)
    assert sorted(Path(p).name for p in kept) == ["analysis.R", "analysis.py"]
    # no more than `max_bytes` of code are read
    assert len(_task_code_files(tmp_path, paths, max_bytes=100)) == 1
    assert _task_code_files(tmp_path, []) == []


def test_a_column_a_script_works_with(tmp_path: Path) -> None:
    path = script(
        tmp_path,
        "analysis.R",
        "d <- read.csv('data.csv')",
        "aggregate(rt ~ Cue.Type + `set size`, d, mean)",
        'd$group == "young adults"',
    )
    words = _task_code_words([path])
    assert {"cue.type", "set size", "young adults"} <= words.words
    assert "cue.type" in words.groupings
    assert _task_named_in_code("Cue Type", words.words)
    assert _task_named_in_code("set size", words.words)
    assert not _task_named_in_code("colour", words.words)
    assert not _task_named_in_code("x", ())


# -- the search itself, on tables in memory -------------------------------------------

COLUMNS = {".participant": "participant", ".rt": "rt", ".correct": "correct"}


def trials(n: int = 12, each: int = 24, seed: int = 3) -> pd.DataFrame:
    """The trials of *n* participants with the standard columns, a few of them very slow."""
    rng = np.random.default_rng(seed)
    who = np.repeat(np.arange(1, n + 1), each)
    condition = np.tile(["a", "b"], n * each // 2)
    rt = rng.normal(500, 50, n)[who - 1] + 70 * (condition == "b") + rng.normal(0, 50, n * each)
    rt[np.arange(0, n * each, each) + rng.integers(0, each, n)] = 4000 + rng.uniform(0, 500, n)
    correct = (rng.uniform(size=n * each) > 0.1).astype(float)
    d = pd.DataFrame(
        {"participant": who, "condition": condition, "rt": rt, "correct": correct}, dtype=object
    ).convert_dtypes()
    standard = {".participant": who.astype(str), ".rt": rt, ".correct": correct}
    return d.assign(**{c: standard.get(c, pd.NA) for c in _TASK_STD_COLS})


def means(d: pd.DataFrame, **columns: pd.Series) -> pd.DataFrame:
    """A table with a row per participant: the means of *columns* over the trials."""
    by = pd.DataFrame(columns).groupby(d["participant"]).mean()
    return by.reset_index().rename(columns={"participant": "id"})


def test_bounds_and_sds_of_the_scripts_are_told_apart(tmp_path: Path) -> None:
    """``rt < 3`` states the bound of 3000 ms, and is no evidence for "beyond 3 SD"."""
    bound = _Exclusion("response times 0 to 3000 ms", (3000.0,))
    sd = _Exclusion("beyond 3 SD of the participant's mean removed", (), 3.0)

    def stated(line: str) -> list[list[str]]:
        code = _task_code_bounds([script(tmp_path, "a.R", line)])
        return [_task_rule_code(bound, code), _task_rule_code(sd, code)]

    assert stated("d <- subset(d, rt < 3)") == [["a.R:1"], []]
    assert stated("d <- subset(d, abs(scale(rt)) < 3)") == [[], ["a.R:1"]]


def test_a_large_bound_is_written_out(tmp_path: Path) -> None:
    d = trials()
    rt = d["rt"].where(d["rt"] < 4000, d["rt"] * 50)
    d = d.assign(**{"rt": rt, ".rt": rt})
    table = means(d, m=d["rt"].where(d["rt"] <= 100_000))
    code = _task_code_bounds([script(tmp_path, "a.R", "d <- subset(d, rt < 100000)")])
    (found,) = _task_summaries(d, COLUMNS, None, {"m.csv": table}, code)
    assert found["exclusion"] == "response times 0 to 100000 ms"
    assert found["code"] == ["a.R:1"]


def test_the_bounds_of_the_scripts_are_tried_for_the_cells_of_two_conditions(
    tmp_path: Path,
) -> None:
    """Without them a mean of one cell was taken for the median of a whole condition."""
    d = trials(each=48)
    d["soa"] = pd.array(np.tile([100, 100, 500, 500], len(d) // 4), dtype="Int64")
    cell = (d["condition"] == "a") & (d["soa"] == 500)
    fast = d["rt"].between(200, 1500)
    table = means(d, a_500=d["rt"].where(cell & fast))
    code = _task_code_bounds([script(tmp_path, "a.R", "d <- subset(d, rt > 200 & rt < 1500)")])
    (found,) = _task_summaries(d, COLUMNS, None, {"m.csv": table}, code)
    assert (found["condition"], found["statistic"]) == ("condition == 'a' & soa == '500'", "mean")
    assert found["exclusion"] == "response times 200 to 1500 ms"
    assert (found["code"], found["agreement"]) == (["a.R:1"], 1)


def test_the_rule_with_both_bounds_of_the_script_goes_first(tmp_path: Path) -> None:
    """The bounds 0, 100, 150 and 200 ms leave the same trials: the script says which it was."""
    d = trials()
    table = means(d, m=d["rt"].where(d["rt"] <= 2000))
    for line, said in (
        ("d <- subset(d, rt > 200 & rt < 2000)", "response times 200 to 2000 ms"),
        ("d <- subset(d, rt > 150 & rt < 2000)", "response times 150 to 2000 ms"),
        ("d <- subset(d, rt < 2000)", "response times 0 to 2000 ms"),
    ):
        code = _task_code_bounds([script(tmp_path, "a.R", line)])
        (found,) = _task_summaries(d, COLUMNS, None, {"m.csv": table}, code)
        assert found["exclusion"] == said


def test_tables_about_other_people_have_no_summaries() -> None:
    d = trials()
    table = means(d, m=d["rt"])
    assert len(_task_summaries(d, COLUMNS, None, {"m.csv": table}, TaskCode())) == 1
    assert _task_summaries(d, COLUMNS, None, {"m.csv": table.assign(id=table["id"] + 100)}) == []
    assert _task_summaries(d, COLUMNS, None, {"m.csv": table.drop(columns="m")}) == []
    assert _task_summaries(d, COLUMNS, None, {}) == []


def test_two_tasks_share_what_is_known_of_the_tables() -> None:
    d = trials()
    tables = {"m.csv": means(d, m=d["rt"])}
    cache: dict[Any, Any] = {}
    first = _task_summaries(d, COLUMNS, None, tables, TaskCode(words=CodeWords()), cache)
    assert cache
    assert _task_summaries(d, COLUMNS, None, tables, cache=cache) == first


def test_a_long_table_that_names_the_participants_takes_little_memory() -> None:
    """Every trial of another task, with the values of no participant in it: the values of all rules are
    not made for each of its rows."""
    d = trials(n=40)
    rows = 60_000
    rng = np.random.default_rng(1)
    long = pd.DataFrame({"participant": rng.integers(1, 41, rows), "x": rng.normal(500, 50, rows)})
    tables = {"long.csv": long, "m.csv": means(d, m=d["rt"])}
    tracemalloc.start()
    try:
        found = _task_summaries(d, COLUMNS, None, tables)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert [s["file"] for s in found] == ["m.csv"]
    assert peak < 50e6


def test_the_search_takes_linear_time() -> None:
    def seconds(times: int) -> float:
        d = trials(n=40, each=60 * times)
        table = means(d, m=d["rt"])
        # (a table of another kind with many rows and columns)
        rng = np.random.default_rng(1)
        other = pd.DataFrame(rng.normal(size=(3000 * times, 10))).add_prefix("x")
        start = time.perf_counter()
        assert len(_task_summaries(d, COLUMNS, None, {"m.csv": table, "o.csv": other})) == 1
        return time.perf_counter() - start

    seconds(1)
    assert min(seconds(8) for _ in range(2)) < 24 * max(min(seconds(1) for _ in range(3)), 0.02)
