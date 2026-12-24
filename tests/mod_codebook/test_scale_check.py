"""Module tests for ``scale_check`` (port of ``tests/testthat/test-module-scale_check.R``)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

import metacheck as mc
from metacheck.datacheck.scale_candidates import _scale_unassigned_items
from metacheck.module import module_run
from metacheck.modules._scale_check import (
    _scale_check_args,
    _scale_check_result,
    _scale_task_advice,
)
from metacheck.report.report import DEFAULT_MODULES, report_module_run
from metacheck.utils import local_options


def _sc_items(root: Path, n: int = 60, prefix: str = "dass_") -> Path:
    rng = np.random.default_rng(11)
    trait = rng.standard_normal(n)
    data: dict[str, Any] = {"id": list(range(1, n + 1))}
    for i in range(1, 8):
        data[f"{prefix}{i}"] = np.clip(np.rint(3 + trait + rng.normal(0, 0.7, n)), 1, 5).astype(int)
    data_dir = root / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    out = data_dir / "survey.csv"
    pd.DataFrame(data).to_csv(out, index=False)
    return out


def _sc_run(
    root: Path,
    modules: list[str],
    codebook: dict[str, Any] | None = None,
    scale: dict[str, Any] | None = None,
    paper: Any = None,
) -> dict[str, Any]:
    return report_module_run(
        paper if paper is not None else mc.test_paper(["x"]),
        modules,
        args={
            "data_check": {"local_path": str(root), "local_only": True},
            "codebook_check": codebook or {},
            "scale_check": scale or {},
        },
    )


def _report_text(mo: Any) -> str:
    return "\n".join(str(x) for x in (mo.get("report") or []))


def test_scale_check_reports_scales_codebook_check_found_before_it(tmp_path: Path) -> None:
    _sc_items(tmp_path)
    with local_options({"metacheck.llm.use": False}):
        ops = _sc_run(
            tmp_path,
            ["data_check", "codebook_check", "scale_check"],
            codebook={"extract_scales": True, "scale_report": False},
        )
    cc = ops["codebook_check"]
    sc = ops["scale_check"]
    assert "#### Scales" not in _report_text(cc)
    assert "#### Scales" in _report_text(sc)
    assert len(sc.table) >= 1
    assert "dass" in [str(x).lower() for x in sc.table["abbreviation"].tolist()]
    assert sc["scales_osd"] == cc["scales_osd"]
    assert len(sc["scales_osd"]) >= 1
    assert sc.traffic_light in ("green", "yellow")
    assert sc.summary_table["scales_n"].iat[0] == len(sc.table)


def test_codebook_check_reports_scales_unless_scale_report_false(tmp_path: Path) -> None:
    _sc_items(tmp_path)
    with local_options({"metacheck.llm.use": False}):
        cc = module_run(
            mc.test_paper(["x"]),
            "codebook_check",
            local_path=str(tmp_path),
            local_only=True,
            extract_scales=True,
        )
        cc_off = module_run(
            mc.test_paper(["x"]),
            "codebook_check",
            local_path=str(tmp_path),
            local_only=True,
        )
    assert "#### Scales" in _report_text(cc)
    assert cc["scales_extracted"] is True
    assert cc_off["scales_extracted"] is False


def test_scale_check_runs_codebook_check_when_scales_not_extracted_before(tmp_path: Path) -> None:
    _sc_items(tmp_path)
    p = mc.test_paper(["x"])
    with local_options({"metacheck.llm.use": False}):
        chain = _sc_run(
            tmp_path,
            ["data_check", "codebook_check", "scale_check"],
            paper=p,
            codebook={"extract_scales": True, "scale_report": False},
        )["scale_check"]
        after = _sc_run(
            tmp_path,
            ["data_check", "codebook_check", "scale_check"],
            paper=p,
            scale={"local_path": str(tmp_path), "local_only": True},
        )["scale_check"]
        alone = _sc_run(
            tmp_path,
            ["scale_check"],
            paper=p,
            scale={"local_path": str(tmp_path), "local_only": True},
        )["scale_check"]
    pd.testing.assert_frame_equal(after.table, chain.table)
    pd.testing.assert_frame_equal(alone.table, chain.table)
    assert alone.traffic_light == chain.traffic_light


def test_unnamed_set_gets_six_bullet_advice(tmp_path: Path) -> None:
    _sc_items(tmp_path, prefix="xq_")
    with local_options({"metacheck.llm.use": False}):
        sc = _sc_run(
            tmp_path,
            ["data_check", "codebook_check", "scale_check"],
            codebook={"extract_scales": True, "scale_report": False},
        )["scale_check"]
    txt = _report_text(sc)
    assert "find and name these scales" in txt
    assert "Number the items, with one shared start" in txt
    assert "Share the script that scores the scales" in txt
    assert "Mark measurement occasions" in txt
    assert "number of items" not in txt


def test_general_advice_when_the_data_hold_no_scale_and_no_task(tmp_path: Path) -> None:
    rng = np.random.default_rng(5)
    (tmp_path / "data").mkdir()
    pd.DataFrame(
        {
            "id": list(range(1, 31)),
            "height": np.rint(rng.normal(170, 10, 30)).astype(int),
            "age": rng.integers(18, 71, 30),
        }
    ).to_csv(tmp_path / "data" / "body.csv", index=False)
    with local_options({"metacheck.llm.use": False}):
        sc = _sc_run(tmp_path, ["data_check", "codebook_check", "scale_check"])["scale_check"]
        # the same when the module runs codebook_check itself
        alone = _sc_run(
            tmp_path, ["scale_check"], scale={"local_path": str(tmp_path), "local_only": True}
        )["scale_check"]
    assert sc.traffic_light == "info"
    assert len(sc.table) == 0
    assert "#### Scales" not in _report_text(sc)
    assert "no scales and no experimental tasks" in sc.summary_text
    assert sc["report"] == alone["report"] == _scale_task_advice()


def test_scale_check_says_nothing_when_no_columns_could_be_scale(tmp_path: Path) -> None:
    rng = np.random.default_rng(5)
    d1 = tmp_path / "task_only"
    (d1 / "data").mkdir(parents=True)
    pd.DataFrame(
        {
            "id": list(range(1, 31)),
            "rt_ms": np.rint(rng.uniform(300, 900, 30)).astype(int),
            "age": rng.integers(18, 71, 30),
        }
    ).to_csv(d1 / "data" / "task.csv", index=False)
    with local_options({"metacheck.llm.use": False}):
        sc = _sc_run(
            d1,
            ["data_check", "codebook_check", "scale_check"],
            codebook={"extract_scales": True, "scale_report": False},
        )["scale_check"]
    # (codebook_check reports that the file has the columns of a task)
    assert sc.traffic_light == "na"
    assert len(sc.table) == 0
    assert sc["report"] == []

    d2 = tmp_path / "empty"
    d2.mkdir()
    with local_options({"metacheck.llm.use": False}):
        none = _sc_run(
            d2,
            ["data_check", "codebook_check", "scale_check"],
            codebook={"extract_scales": True, "scale_report": False},
        )["scale_check"]
    assert none.traffic_light == "na"
    assert none["report"] == []


def test_scale_check_result_traffic_lights_and_summary() -> None:
    groups = pd.DataFrame(
        {
            "source_file": ["s.csv", "s.csv"],
            "prefix": ["dass", "q"],
            "n_columns": [7, 6],
            "scale": ["Depression Anxiety Stress Scales", pd.NA],
            "confidence": ["high", pd.NA],
            "scale_source": ["dictionary", pd.NA],
            "columns": [[f"dass_{i}" for i in range(1, 8)], [f"q{i}" for i in range(1, 7)]],
        }
    )
    none = _scale_unassigned_items(None, None)

    both = _scale_check_result(
        mc.test_paper(["x"]), {"scale_groups": groups, "scale_unassigned": none}
    )
    assert both["traffic_light"] == "yellow"
    assert both["table"]["recognised"].tolist() == [True, False]
    assert "1 set of columns that we could not name" in both["summary_text"]
    assert both["summary_table"]["scales_not_recognised_n"].iat[0] == 1

    named = _scale_check_result(
        mc.test_paper(["x"]), {"scale_groups": groups.iloc[:1].copy(), "scale_unassigned": none}
    )
    assert named["traffic_light"] == "green"

    low_g = groups.iloc[:1].copy()
    low_g.loc[0, "confidence"] = "low"
    unsure = _scale_check_result(
        mc.test_paper(["x"]), {"scale_groups": low_g, "scale_unassigned": none}
    )
    assert unsure["traffic_light"] == "yellow"

    left = pd.DataFrame(
        {"source_file": ["s.csv"], "n": [6], "columns": [[f"v{i}" for i in range(1, 7)]]}
    )
    loose = _scale_check_result(
        mc.test_paper(["x"]), {"scale_groups": None, "scale_unassigned": left}
    )
    assert loose["traffic_light"] == "yellow"
    assert "1 file with rating columns in no scale" in loose["summary_text"]

    assert _scale_check_result(mc.test_paper(["x"]), {})["traffic_light"] == "na"
    with pytest.raises((TypeError, ValueError)):
        _scale_check_result("not_a_paper", {})
    from metacheck.module import ModuleError

    with pytest.raises((ModuleError, ValueError)):
        module_run(mc.test_paper(["x"]), "scale_check", scale_method="bad_arg")


def test_advice_only_for_data_without_scales_and_without_task_files() -> None:
    columns = pd.DataFrame({"column_name": ["id", "height"]})
    none = _scale_unassigned_items(None, None)
    advice = _scale_task_advice()
    named = set(re.findall(r"`[^`]+`", "\n".join(advice)))
    assert {"`rt`", "`correct`", "`DASS_1`"} <= named

    def result(**found: Any) -> dict[str, Any]:
        return _scale_check_result(mc.test_paper(["x"]), {"scale_unassigned": none, **found})

    plain = result(table=columns, task_files_n=0)
    assert (plain["traffic_light"], plain["report"]) == ("info", advice)
    # a file with the columns of a task: no advice
    task = result(table=columns, task_files_n=1)
    assert (task["traffic_light"], task["report"]) == ("na", [])
    # no columns at all: no advice
    assert result(table=columns.iloc[:0])["traffic_light"] == "na"
    # a scale was found: its report, without the general advice
    groups = pd.DataFrame(
        {
            "source_file": ["s.csv"],
            "prefix": ["dass"],
            "n_columns": [7],
            "scale": ["Depression Anxiety Stress Scales"],
            "confidence": ["high"],
            "scale_source": ["dictionary"],
            "columns": [[f"dass_{i}" for i in range(1, 8)]],
        }
    )
    found = result(scale_groups=groups, table=columns)
    assert found["traffic_light"] == "green"
    assert not set(advice) & {str(x) for x in found["report"]}


def test_codebook_check_finds_the_scales_that_scale_check_reports() -> None:
    three = ["data_check", "codebook_check", "scale_check"]
    for_scales = {"extract_scales": True, "scale_report": False}
    mine = {"data_check": {"local_only": True}}
    assert _scale_check_args(three, mine) == {**mine, "codebook_check": for_scales}
    assert mine == {"data_check": {"local_only": True}}  # (the caller's arguments stay as they are)
    # the caller's other arguments are kept, and a value given for extract_scales decides
    kept = _scale_check_args(three, {"codebook_check": {"local_path": "x"}})
    assert kept["codebook_check"] == {**for_scales, "local_path": "x"}
    own = {"codebook_check": {"extract_scales": False}}
    assert _scale_check_args(three, own) == own
    # nothing is set without both modules, or when scale_check comes first
    for modules in (["codebook_check"], ["scale_check"], three[::-1], []):
        assert _scale_check_args(modules, {}) == {}
    # a module can also be named with its pack
    packed = _scale_check_args([f"metacheck::{m}" for m in three], None)
    assert packed == {"metacheck::codebook_check": for_scales}
    # the default modules of report() hold the three, in this order
    at = DEFAULT_MODULES.index("data_check")
    assert list(DEFAULT_MODULES[at : at + 3]) == three


def test_a_run_of_modules_reads_the_data_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from metacheck.modules import codebook_check as cc
    from metacheck.provenance import run_modules

    _sc_items(tmp_path)
    runs: list[bool] = []
    original = cc._codebook_check

    def counted(*args: Any, **kwargs: Any) -> Any:
        runs.append(kwargs["extract_scales"])
        return original(*args, **kwargs)

    monkeypatch.setattr(cc, "_codebook_check", counted)
    local = {"local_path": str(tmp_path), "local_only": True}
    entries = [("data_check", local), ("codebook_check", {}), ("scale_check", {})]
    with local_options({"metacheck.llm.use": False}):
        in_order = run_modules(mc.test_paper(["x"]), entries)
        by_name = _sc_run(tmp_path, [m for m, _ in entries])
    out = {m: op for (m, _), op in zip(entries, in_order, strict=True)}
    assert runs == [True, True]  # (once in each of the two runs)
    for ops in (out, by_name):
        assert "#### Scales" not in _report_text(ops["codebook_check"])
        assert "#### Scales" in _report_text(ops["scale_check"])


def _trials(path: Path, who: int, seed: int | None = None, **columns: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(who if seed is None else seed)
    pd.DataFrame(
        {
            "participant": who,
            "rt": rng.integers(300, 900, 40),
            "correct": [1, 1, 1, 0] * 10,
            "condition": ["a", "b"] * 20,
            **columns,
        }
    ).to_csv(path, index=False)


def _scales_and_tasks_of(root: Path, *sentences: str) -> Any:
    with local_options({"metacheck.llm.use": False}):
        return module_run(
            mc.test_paper(list(sentences) or ["x"]),
            "scale_check",
            local_path=str(root),
            local_only=True,
        )


def test_scale_check_reports_the_tasks_of_the_trial_level_files(tmp_path: Path) -> None:
    """Port of test-task-check.R: the tasks and the names of their files."""
    # files that name their task: nothing to act on
    named, unnamed = tmp_path / "named", tmp_path / "unnamed"
    for i in range(1, 5):
        _trials(named / "data" / "stroop" / f"stroop_sub-{i:02d}.csv", i)
        _trials(unnamed / "data" / f"sub-{i:02d}.csv", i)
    sc = _scales_and_tasks_of(named)
    assert sc.traffic_light == "green"
    assert sc["tasks"]["standard_name"].tolist() == ["Stroop task"]
    assert sc.summary_table[["tasks_n", "task_naming_findings_n"]].iloc[0].tolist() == [1, 0]
    assert "#### Tasks" in _report_text(sc)
    assert "Making scales and tasks findable" not in _report_text(sc)
    assert "We found 1 experimental task in the trial-level data files." in sc.summary_text
    # files that do not: yellow, with the advice
    sc = _scales_and_tasks_of(unnamed)
    assert sc.traffic_light == "yellow"
    assert sc["task_feedback"]["kind"].tolist() == ["no name"]
    assert sc.summary_table[["tasks_n", "task_naming_findings_n"]].iloc[0].tolist() == [1, 1]
    assert "do not say which task they hold" in _report_text(sc)

    # codebook_check finds them only when asked, and reports them itself unless scale_report is False
    def codebook(**args: Any) -> Any:
        with local_options({"metacheck.llm.use": False}):
            return module_run(
                mc.test_paper(["x"]),
                "codebook_check",
                local_path=str(unnamed),
                local_only=True,
                **args,
            )

    cc = codebook()
    assert cc["tasks_extracted"] is False
    assert len(cc["tasks"]) == 0
    cc = codebook(extract_tasks=True)
    assert cc["scales_extracted"] is False
    assert cc.summary_table[["trial_tasks_n", "trial_tasks_unnamed_n"]].iloc[0].tolist() == [1, 1]
    assert "#### Tasks" in _report_text(cc)
    assert "#### Tasks" not in _report_text(codebook(extract_tasks=True, scale_report=False))
    # with the scales, unless extract_tasks is False
    assert codebook(extract_scales=True)["tasks_extracted"] is True
    assert codebook(extract_scales=True, extract_tasks=False)["tasks_extracted"] is False


def test_the_tasks_of_the_paper_that_the_data_lack_are_always_listed(tmp_path: Path) -> None:
    # the columns name the Stroop task, in three files that are not files of trials
    for k in range(1, 4):
        rng = np.random.default_rng(k)
        (tmp_path / "data").mkdir(exist_ok=True)
        pd.DataFrame(
            {
                "id": range(1, 31),
                "stroop_rt_congruent": rng.integers(300, 900, 30),
                "stroop_rt_incongruent": rng.integers(300, 900, 30),
                "stroop_acc": rng.random(30).round(2),
            }
        ).to_csv(tmp_path / "data" / f"study{k}.csv", index=False)
    sc = _scales_and_tasks_of(
        tmp_path, "Participants completed a Stroop task and an n-back task in each study."
    )
    text = _report_text(sc)
    assert "The names of the columns in the data files name 1 task." in text
    assert "1 task named in the manuscript has no matching data" in text
    assert "n-back" in text


def test_a_task_that_a_column_names_does_not_lack_data(tmp_path: Path) -> None:
    rng = np.random.default_rng(1)
    pd.DataFrame(
        {
            "id": range(1, 41),
            "Stroop_RT": rng.integers(300, 900, 40),
            "Flanker_RT": rng.integers(300, 900, 40),
            "NBack_Acc": rng.random(40).round(2),
        }
    ).to_csv(tmp_path / "summary.csv", index=False)
    text = "Participants did a Stroop task, an n-back task and a visual search task."
    sc = _scales_and_tasks_of(tmp_path, text)
    listed = _report_text(sc).split("no matching data")[1]
    assert "visual search" in listed.lower()
    assert "n-back" not in listed.lower()
    assert "stroop" not in listed.lower()


def test_tasks_are_counted_for_the_paper_they_belong_to(tmp_path: Path) -> None:
    from metacheck.module import ModuleOutput

    # paper a: a task whose files name it; paper b: one whose files do not; paper c: a scale
    paths = []
    for i in range(1, 5):
        paths += [("a", f"stroop/stroop_sub-{i:02d}.csv"), ("b", f"data/sub-{i:02d}.csv")]
        _trials(tmp_path / "a" / f"stroop/stroop_sub-{i:02d}.csv", i)
        _trials(tmp_path / "b" / f"data/sub-{i:02d}.csv", i, seed=i + 10)
    _sc_items(tmp_path / "c")
    paths.append(("c", "data/survey.csv"))
    papers = [mc.test_paper(["x"]) for _ in "abc"]
    for p, paper_id in zip(papers, "abc", strict=True):
        p.paper_id = paper_id
    listing = pd.DataFrame(
        {
            "paper_id": [p for p, _ in paths],
            "repo_url": [f"local_{p}" for p, _ in paths],
            "file_name": [f.rsplit("/", 1)[-1] for _, f in paths],
            "file_path": [f for _, f in paths],
            "file_type": "data",
            "file_location": [str(tmp_path / p / f) for p, f in paths],
        }
    )
    repo = ModuleOutput(
        module="repo_check",
        title="Repository Check",
        section="openness",
        table=listing,
        paper=mc.PaperList(papers),
        summary_table=pd.DataFrame({"paper_id": list("abc")}),
    )
    with local_options({"metacheck.llm.use": False}):
        data = module_run(repo, "data_check", local_only=True)
        codebook = module_run(data, "codebook_check", extract_scales=True, scale_report=False)
        sc = module_run(codebook, "scale_check")
    counts = codebook.summary_table.set_index("paper_id")
    assert counts.loc[list("abc"), "trial_tasks_n"].tolist() == [1, 1, 0]
    assert counts.loc[list("abc"), "trial_tasks_unnamed_n"].tolist() == [0, 1, 0]
    counts = sc.summary_table.set_index("paper_id")
    assert counts.loc[list("abc"), "tasks_n"].tolist() == [1, 1, 0]
    assert counts.loc[list("abc"), "task_naming_findings_n"].tolist() == [0, 1, 0]
    assert counts.loc[list("abc"), "scales_n"].tolist() == [0, 0, 1]
    assert "We found 2 experimental tasks" in sc.summary_text


def test_report_counts_only_paper_or_dictionary_as_matched(tmp_path: Path) -> None:
    """Port of test-module-scale_check.R (#859)."""
    rng = np.random.default_rng(1)
    n = 200
    f1 = rng.standard_normal(n)
    f2 = rng.standard_normal(n)

    def item(f: Any, k: int) -> Any:
        return np.clip(np.rint((k + 1) / 2 + f + rng.normal(0, 0.8, n)), 1, k).astype(int)

    d: dict[str, Any] = {
        "id": [f"p{i:03d}" for i in range(1, n + 1)],
        "age": rng.integers(18, 66, n),
    }
    for i in range(1, 6):
        d[f"SWLS_{i}"] = item(f1, 7)
    for i in range(1, 7):
        d[f"belong_{i}"] = item(f2, 5)
    (tmp_path / "data").mkdir()
    pd.DataFrame(d).to_csv(tmp_path / "data" / "survey.csv", index=False)
    paper = mc.test_paper(
        [
            "Participants completed the Satisfaction With Life Scale (SWLS) and six items on belonging."
        ]
    )
    with local_options({"metacheck.llm.use": False}):
        mo = module_run(paper, "scale_check", local_path=str(tmp_path), local_only=True)
    belong = mo.table["abbreviation"] == "belong"
    assert mo.table.loc[belong, "scale_source"].tolist() == ["column_names"]
    assert "look like scales; 1 was matched to a named instrument" in _report_text(mo)


def test_set_named_after_what_it_measures_is_a_topic(tmp_path: Path) -> None:
    """Port of test-module-scale_check.R (#850)."""
    rng = np.random.default_rng(2)
    n = 200
    f1 = rng.standard_normal(n)
    f2 = rng.standard_normal(n)

    def item(f: Any, k: int) -> Any:
        return np.clip(np.rint((k + 1) / 2 + f + rng.normal(0, 0.8, n)), 1, k).astype(int)

    d: dict[str, Any] = {"id": [f"p{i:03d}" for i in range(1, n + 1)]}
    for i in range(1, 6):
        d[f"SWLS_{i}"] = item(f1, 7)
    for i in range(1, 7):
        d[f"ai_{i}"] = item(f2, 5)
    (tmp_path / "data").mkdir()
    pd.DataFrame(d).to_csv(tmp_path / "data" / "survey.csv", index=False)
    paper = mc.test_paper(
        [
            "Participants completed the Satisfaction With Life Scale (SWLS) and "
            "six items on their trust in artificial intelligence (AI)."
        ]
    )
    with local_options({"metacheck.llm.use": False}):
        mo = module_run(paper, "scale_check", local_path=str(tmp_path), local_only=True)
    ai = mo.table["abbreviation"] == "ai"
    assert mo.table.loc[ai, "scale"].tolist() == ["artificial intelligence"]
    assert mo.table.loc[ai, "scale_source"].tolist() == ["topic"]
    assert mo.table.loc[ai, "recognised"].tolist() == [False]
    assert mo.traffic_light == "yellow"
    assert "1 scale named after what it measures, not after an instrument" in mo.summary_text
    assert "look like scales; 1 was matched to a named instrument" in _report_text(mo)
    by_name = {
        o["definition"]["scale_info"]["name"]: o["_metacheck"]["scale_source"]
        for o in mo["scales_osd"]
    }
    assert by_name["artificial intelligence"] == "topic"


def test_report_repository_data_check_then_scale_check_stays_local(tmp_path: Path) -> None:
    """report_repository(..., modules=['data_check', 'scale_check']) must keep local_path/local_only."""
    from metacheck.report.report import report_repository

    _sc_items(tmp_path)
    out_qmd = tmp_path / "repo_report.qmd"
    with local_options({"metacheck.llm.use": False}):
        res = report_repository(
            tmp_path,
            output_file=str(out_qmd),
            output_format="qmd",
            modules=["data_check", "scale_check"],
        )
    sc = res["scale_check"]
    assert sc.traffic_light in ("green", "yellow")
    assert len(sc.table) >= 1


def test_scale_check_have_items_does_not_leak_across_papers() -> None:
    """Item columns for PANAS in paper A must not mark totals-only PANAS in paper B as recognised."""
    p_a = mc.test_paper(["Paper A."])
    p_a.paper_id = "paper_a"
    p_b = mc.test_paper(["Paper B."])
    p_b.paper_id = "paper_b"
    plist = mc.PaperList([p_a, p_b])

    groups = pd.DataFrame(
        {
            "paper_id": ["paper_a", "paper_b"],
            "source_file": ["a.csv", "b.csv"],
            "prefix": ["panas", "panas_total"],
            "n_columns": [10, 1],
            "scale": ["PANAS", "PANAS"],
            "confidence": ["high", "high"],
            "scale_source": ["dictionary", "dictionary"],
            "totals_only": [False, True],
            "columns": [[f"panas_{i}" for i in range(1, 11)], ["panas_total"]],
        }
    )
    none = _scale_unassigned_items(None, None)
    res = _scale_check_result(plist, {"scale_groups": groups, "scale_unassigned": none})
    assert res["table"]["recognised"].tolist() == [True, False]
    assert res["traffic_light"] == "yellow"
    st = res["summary_table"].set_index("paper_id")
    assert st.loc["paper_a", "scales_not_recognised_n"] == 0
    assert st.loc["paper_b", "scales_not_recognised_n"] == 1


def test_offline_codebook_check_says_that_it_did_not_look_for_data(tmp_path: Path) -> None:
    from metacheck.module import use

    paper = mc.test_paper("The data are at https://osf.io/abcde.")
    with use(offline=True), local_options({"metacheck.llm.use": False}):
        out = module_run(paper, "codebook_check")
        assert out.traffic_light == "na"
        assert out.summary_text == (
            "We did not look for data files, because the network is switched off."
        )
        # a folder is looked into
        (tmp_path / "notes.txt").write_text("No data.\n")
        out = module_run(paper, "codebook_check", local_path=str(tmp_path))
        assert "We found no extracted data columns" in out.summary_text


def test_offline_blocks_chained_remote_downloads_and_scale_naming_llm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Offline and explicit llm=False must block remote downloads and scale-naming LLM calls."""
    from metacheck.module import ModuleOutput, use

    # 1. Chained repo_check output with an undownloaded remote CSV must not call download_repo_files
    dl_calls: list[Any] = []

    def fail_download(*_a: Any, **_k: Any) -> Any:
        dl_calls.append(True)
        raise AssertionError("download_repo_files must not run while offline")

    monkeypatch.setattr("metacheck.archives.download.download_repo_files", fail_download)
    paper = mc.test_paper(["Data at https://osf.io/abcde."])
    remote_tbl = pd.DataFrame(
        {
            "paper_id": pd.Series([paper.paper_id], dtype="string"),
            "repo_url": pd.Series(["https://osf.io/abcde"], dtype="string"),
            "file_name": pd.Series(["data.csv"], dtype="string"),
            "file_path": pd.Series(["data.csv"], dtype="string"),
            "file_url": pd.Series(["https://files.osf.io/v1/remote/data.csv"], dtype="string"),
            "file_size": pd.Series([1234.0], dtype="float64"),
            "file_type": pd.Series(["data"], dtype="string"),
            "file_location": pd.Series([pd.NA], dtype="string"),
        }
    )
    repo_out = ModuleOutput(
        module="repo_check",
        title="Repository Check",
        section="openness",
        table=remote_tbl,
        paper=paper,
        summary_table=pd.DataFrame({"paper_id": pd.Series([paper.paper_id], dtype="string")}),
    )
    with use(offline=True):
        module_run(repo_out, "codebook_check")
        module_run(repo_out, "scale_check")
    assert dl_calls == []

    # 2. metacheck.llm.scale_names=True must NOT call _scale_names_llm when llm=False or offline
    _sc_items(tmp_path)
    llm_calls: list[Any] = []

    def fail_scale_llm(*_a: Any, **_k: Any) -> Any:
        llm_calls.append(True)
        raise AssertionError("_scale_names_llm must not run under llm=False or offline=True")

    monkeypatch.setattr("metacheck.datacheck.scale_names._scale_names_llm", fail_scale_llm)
    with local_options({"metacheck.llm.use": False, "metacheck.llm.scale_names": True}):
        module_run(
            mc.test_paper(["x"]),
            "codebook_check",
            local_path=str(tmp_path),
            local_only=True,
            extract_scales=True,
            llm=False,
        )
        with use(offline=True):
            module_run(
                mc.test_paper(["x"]),
                "scale_check",
                local_path=str(tmp_path),
                local_only=True,
            )
    assert llm_calls == []


def test_multipaper_codebook_to_scale_check_preserves_paper_attribution(tmp_path: Path) -> None:
    """End-to-end codebook_check -> scale_check on a PaperList attributes scales and unassigned files per paper."""
    from metacheck.module import ModuleOutput

    rng = np.random.default_rng(7)
    n = 120
    f1 = rng.standard_normal(n)
    f2 = rng.standard_normal(n)

    def item(f: Any, k: int) -> Any:
        return np.clip(np.rint((k + 1) / 2 + f + rng.normal(0, 0.7, n)), 1, k).astype(int)

    # Paper A has SWLS items (a_swls.csv) + an unassigned rating file (a_extra.csv)
    df_a = pd.DataFrame({"id": range(1, n + 1), **{f"SWLS_{i}": item(f1, 7) for i in range(1, 6)}})
    df_a_extra = pd.DataFrame(
        {"id": range(1, n + 1), **{f"xcol{i}": rng.integers(1, 6, n) for i in range(1, 7)}}
    )
    # Paper B has PANAS items (b_panas.csv)
    df_b = pd.DataFrame(
        {"id": range(1, n + 1), **{f"PANAS_{i}": item(f2, 5) for i in range(1, 11)}}
    )

    p_a = mc.test_paper(["Participants completed the Satisfaction With Life Scale (SWLS)."])
    p_a.paper_id = "paper_a"
    p_b = mc.test_paper(
        ["Participants completed the Positive and Negative Affect Schedule (PANAS)."]
    )
    p_b.paper_id = "paper_b"
    plist = mc.PaperList([p_a, p_b])

    fa = tmp_path / "a_swls.csv"
    fa_extra = tmp_path / "a_extra.csv"
    fb = tmp_path / "b_panas.csv"
    df_a.to_csv(fa, index=False)
    df_a_extra.to_csv(fa_extra, index=False)
    df_b.to_csv(fb, index=False)

    repo_tbl = pd.DataFrame(
        {
            "paper_id": pd.Series(["paper_a", "paper_a", "paper_b"], dtype="string"),
            "repo_url": pd.Series(["local_a", "local_a", "local_b"], dtype="string"),
            "file_name": pd.Series(["a_swls.csv", "a_extra.csv", "b_panas.csv"], dtype="string"),
            "file_path": pd.Series(["a_swls.csv", "a_extra.csv", "b_panas.csv"], dtype="string"),
            "file_type": pd.Series(["data", "data", "data"], dtype="string"),
            "file_location": pd.Series([str(fa), str(fa_extra), str(fb)], dtype="string"),
        }
    )
    repo_out = ModuleOutput(
        module="repo_check",
        title="Repository Check",
        section="openness",
        table=repo_tbl,
        paper=plist,
        summary_table=pd.DataFrame({"paper_id": pd.Series(["paper_a", "paper_b"], dtype="string")}),
    )
    with local_options({"metacheck.llm.use": False}):
        dc = module_run(repo_out, "data_check", local_only=True)
        cb = module_run(dc, "codebook_check", extract_scales=True, scale_report=False)
        sc = module_run(cb, "scale_check")

    assert "paper_id" in cb["scale_groups"].columns
    st = sc.summary_table.set_index("paper_id")
    assert st.loc["paper_a", "scales_n"] >= 1
    assert st.loc["paper_b", "scales_n"] >= 1
    assert set(sc.table["paper_id"].dropna().tolist()) == {"paper_a", "paper_b"}
    # Paper B has no unassigned rating file, so its count must stay 0 even if Paper A has one
    assert int(st.loc["paper_b", "rating_files_no_scale_n"]) == 0
