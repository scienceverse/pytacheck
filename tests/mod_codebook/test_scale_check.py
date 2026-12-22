"""Module tests for ``scale_check`` (port of ``tests/testthat/test-module-scale_check.R``)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

import metacheck as mc
from metacheck.datacheck.scale_candidates import _scale_unassigned_items
from metacheck.module import module_run
from metacheck.modules._scale_check import _scale_check_result
from metacheck.report.report import report_module_run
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
    assert sc.traffic_light == "na"
    assert len(sc.table) == 0
    assert "#### Scales" not in _report_text(sc)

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
