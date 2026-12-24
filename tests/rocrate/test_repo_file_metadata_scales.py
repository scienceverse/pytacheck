"""Port of upstream #807, #825, 7aa239f1, and 017a89ab tests for repo_file_metadata and RO-Crate."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from metacheck.archives.download import _repo_cache_rel
from metacheck.fair.metadata import _FAIR_repo_variable_measured
from metacheck.fair.repo_file_metadata import (
    _repo_metadata_same_data,
    repo_file_metadata,
)
from metacheck.fair.rocrate import _rocrate_scales
from metacheck.modules import _codebook as cbc
from metacheck.papers.io import test_paper as _test_paper
from metacheck.utils import local_options


def _read_graph(path: str | os.PathLike[str]) -> list[dict[str, Any]]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return list(data["@graph"])


def _type_str(entity: dict[str, Any]) -> str:
    t = entity.get("@type")
    if isinstance(t, list):
        return "+".join(str(x) for x in t)
    return str(t or "")


def test_each_repository_licence_stated_else_license_file(tmp_path: Path) -> None:
    gh = "https://github.com/u/r"
    zen = "https://zenodo.org/records/123"
    listing = pd.DataFrame(
        {"repo_url": [gh, gh, zen], "file_path": ["LICENSE", "run.R", "data.csv"]}
    )
    repo = tmp_path / "repo"
    repo.mkdir()

    def put(rel: str, text: str = "a,b\n1,2\n") -> None:
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    gh_dir = os.path.dirname(str(_repo_cache_rel(gh, "x")))
    zen_dir = os.path.dirname(str(_repo_cache_rel(zen, "x")))
    put(f"{gh_dir}/LICENSE", "MIT License\n")
    put(f"{gh_dir}/run.R", "x <- 1\n")
    put(f"{gh_dir}/sub/LICENSE", "a licence of a part, not of the repository\n")
    put(f"{zen_dir}/data.csv")

    counter = [0]

    def root_licence(**kwargs: Any) -> Any:
        counter[0] += 1
        out_dir = tmp_path / f"out_{counter[0]}"
        g = _read_graph(repo_file_metadata(repo, out_dir, listing=listing, quiet=True, **kwargs))
        root = next(e for e in g if e.get("@id") == "./")
        return root["license"]

    gh_file = {"@id": f"{gh_dir}/LICENSE"}
    assert root_licence() == gh_file
    assert root_licence(licence={"https://zenodo.org/records/123/": "cc-by-4.0"}) == [
        gh_file,
        "cc-by-4.0",
    ]
    assert root_licence(licence={"http://github.com/u/r": "MIT"}) == "MIT"
    assert root_licence(licence="cc-by-4.0") == "cc-by-4.0"

    def both(github: str, zenodo: str) -> Any:
        return root_licence(licence={gh: github, zen: zenodo})

    # one licence spelled differently by two platforms: once, as found first
    assert both("MIT", "mit-license") == "MIT"
    assert both("CC-BY-4.0", "cc-by-4.0") == "CC-BY-4.0"
    # two licences stay two
    assert both("MIT", "cc-by-4.0") == ["MIT", "cc-by-4.0"]
    # the long names of the OSF, and an address
    assert both("CC-BY-4.0", "CC-By Attribution 4.0 International") == "CC-BY-4.0"
    assert both("GPL-3.0", "GNU General Public License (GPL) 3.0") == "GPL-3.0"
    assert both("CC0-1.0", "https://spdx.org/licenses/CC0-1.0.html") == "CC0-1.0"
    assert both("CC-BY-SA-4.0", "https://creativecommons.org/licenses/by/4.0/") == [
        "CC-BY-SA-4.0",
        "https://creativecommons.org/licenses/by/4.0/",
    ]

    with pytest.raises(ValueError, match="licence"):
        repo_file_metadata(repo, tmp_path / "out_err", licence=1, quiet=True)  # type: ignore[arg-type]

    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "data.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    g = _read_graph(repo_file_metadata(plain, tmp_path / "out_plain", quiet=True))
    assert next(e for e in g if e.get("@id") == "./")["license"] == "unknown"


def test_fair_variable_measured_copy_and_answer_order_and_set() -> None:
    cols = pd.DataFrame(
        {
            "source_file": ["d.csv", "d.csv"],
            "column_name": ["q1", "q1_r"],
            "representation": ["text", "numeric"],
            "measurement_level": ["ordinal", "ordinal"],
            "value_counts": ['{"Often": 5, "Never": 2, "Sometimes": 3}', '{"1": 5, "3": 2}'],
            "answer_order": [None, None],
            "answer_set": [4, None],
            "copy_of": [None, "q1"],
            "copy_how": [None, "reversed"],
            "min": [None, 1],
            "max": [None, 3],
        }
    )
    labels = pd.DataFrame(
        {
            "source_file": ["d.csv"],
            "column_name": ["q1"],
            "value_labels": ['{"1": "Never", "2": "Sometimes", "3": "Often"}'],
            "label": ["Frequency"],
            "label_status": ["labelled"],
        }
    )
    vm = _FAIR_repo_variable_measured(cols, labels)
    by_name = {v["name"]: v for v in vm}
    assert by_name["q1"]["metacheck:answerOrder"] == "the codes of the codebook"
    assert by_name["q1"]["metacheck:answerSet"] == 4
    assert list(by_name["q1"]["metacheck:categoryStatistics"].keys()) == [
        "Never",
        "Sometimes",
        "Often",
    ]
    assert by_name["q1_r"]["metacheck:copyOf"] == "q1"
    assert by_name["q1_r"]["metacheck:copyHow"] == "reversed"


def test_scales_described_with_items_unassigned_and_osd_files(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    rng = np.random.default_rng(3)
    n = 60
    f1 = rng.standard_normal(n)
    f2 = rng.standard_normal(n)

    def lik(f: np.ndarray) -> np.ndarray:
        return np.clip(np.rint(3.0 + f + rng.normal(0, 0.6, n)), 1.0, 5.0).astype(int)

    df = pd.DataFrame(
        {
            "id": list(range(1, n + 1)),
            "panas_1": lik(f1),
            "panas_2": lik(f1),
            "panas_3": 6 - lik(f1),
            "panas_4": lik(f1),
            "b1": lik(f2),
            "b2": lik(f2),
            "b3": lik(f2),
            "q_a": lik(rng.standard_normal(n)),
            "q_b": lik(rng.standard_normal(n)),
            "q_c": lik(rng.standard_normal(n)),
        }
    )
    df["b_mean"] = df[["b1", "b2", "b3"]].mean(axis=1)
    df.to_csv(repo / "x.csv", index=False)
    (repo / "s.R").write_text(
        'df$b <- rowMeans(df[, c("b1", "b2", "b3")])\n'
        'df$p <- rowMeans(df[, c("panas_1", "panas_2", "panas_3", "panas_4")])\n',
        encoding="utf-8",
    )
    paper = _test_paper(
        ["We measured affect with the Positive and Negative Affect Schedule (PANAS)."]
    )
    out = tmp_path / "out"
    with local_options({"metacheck.llm.use": False}):
        graph = _read_graph(repo_file_metadata(repo, out, paper=paper, quiet=True, scales=True))

    by_id = {e["@id"]: e for e in graph}
    scales = [e for e in graph if _type_str(e) == "metacheck:Scale"]
    assert len(scales) == 2
    items_list = [s["metacheck:itemNames"] for s in scales]
    p_idx = items_list.index(["panas_1", "panas_2", "panas_3", "panas_4"])
    b_idx = items_list.index(["b1", "b2", "b3"])

    sp = scales[p_idx]
    assert sp["name"] == "Positive and Negative Affect Schedule"
    assert sp["metacheck:sourceFile"]["@id"] == "x.csv"
    pv_by_name = {e["name"]: e["@id"] for e in graph if _type_str(e) == "PropertyValue"}
    assert [it["@id"] for it in sp["metacheck:items"]] == [
        pv_by_name[f"panas_{i}"] for i in range(1, 5)
    ]
    assert sp["metacheck:reliability"]["alpha"] > 0.7
    assert sp["metacheck:reversedItems"] == ["panas_3"]
    assert sp["metacheck:scoredAs"] == "mean"
    assert "metacheck:grim" not in sp
    assert sp["metacheck:selectionProbability"] >= 0.3

    sb = scales[b_idx]
    assert "name" not in sb
    assert "metacheck:instrumentCode" not in sb
    assert "score column" in [e["source"] for e in sb["metacheck:evidence"]]

    fx = by_id["x.csv"]
    assert {x["@id"] for x in fx["metacheck:scales"]} == {sp["@id"], sb["@id"]}
    assert {x["@id"] for x in fx["metacheck:ratingColumnsNotInScale"]} == {
        pv_by_name["q_a"],
        pv_by_name["q_b"],
        pv_by_name["q_c"],
    }
    vb2 = by_id[pv_by_name["b2"]]
    assert vb2["metacheck:inScale"][0]["@id"] == sb["@id"]

    osd_paths = [s["subjectOf"]["@id"] for s in scales]
    for k, osd_rel in enumerate(osd_paths):
        assert re.match(r"^openscales/([^/]+)/\1[.]osd$", osd_rel)
        osd_file = out / osd_rel
        assert osd_file.is_file()
        rec = json.loads(osd_file.read_text(encoding="utf-8"))
        assert cbc._osd_problems(rec) == []
        assert osd_file.parent.name == rec["definition"]["scale_info"]["code"]
        fe = by_id[osd_rel]
        assert fe["@type"] == "File"
        assert "OpenScales" in fe["conformsTo"]["@id"]
        assert fe["about"][0]["@id"] == scales[k]["@id"]
    root_parts = {x["@id"] for x in by_id["./"]["hasPart"]}
    assert set(osd_paths) <= root_parts

    # Default scales=False writes no scale entities and no openscales folder
    out2 = tmp_path / "out2"
    graph2 = _read_graph(repo_file_metadata(repo, out2, paper=paper, quiet=True))
    assert not any(_type_str(e) == "metacheck:Scale" for e in graph2)
    assert not (out2 / "openscales").exists()
    fx2 = next(e for e in graph2 if e["@id"] == "x.csv")
    assert "metacheck:scales" not in fx2
    assert "metacheck:ratingColumnsNotInScale" not in fx2


def test_scale_found_in_two_files_has_reliability_in_each_and_one_osd(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    rng = np.random.default_rng(4)

    def make(n: int) -> pd.DataFrame:
        f = rng.standard_normal(n)

        def lik() -> np.ndarray:
            return np.clip(np.rint(3.0 + f + rng.normal(0, 0.6, n)), 1.0, 5.0).astype(int)

        return pd.DataFrame(
            {
                "id": list(range(1, n + 1)),
                "anx_1": lik(),
                "anx_2": lik(),
                "anx_3": lik(),
                "anx_4": lik(),
            }
        )

    make(80).to_csv(repo / "study1.csv", index=False)
    make(50).to_csv(repo / "study2.csv", index=False)
    with local_options({"metacheck.llm.use": False}):
        graph = _read_graph(repo_file_metadata(repo, tmp_path / "out", quiet=True, scales=True))
    by_id = {e["@id"]: e for e in graph}
    scales = [e for e in graph if _type_str(e) == "metacheck:Scale"]
    by_file = {s["metacheck:sourceFile"]["@id"]: s for s in scales}
    assert set(by_file) == {"study1.csv", "study2.csv"}
    assert by_file["study1.csv"]["metacheck:reliability"]["nComplete"] == 80
    assert by_file["study2.csv"]["metacheck:reliability"]["nComplete"] == 50
    assert all(s["metacheck:reliability"]["alpha"] > 0.7 for s in scales)

    osds = list(dict.fromkeys(s["subjectOf"]["@id"] for s in scales))
    assert len(osds) == 1
    fe = by_id[osds[0]]
    assert {x["@id"] for x in fe["about"]} == {s["@id"] for s in scales}


def test_osd_file_gets_disambiguated_code_when_path_is_taken() -> None:
    def rec(code: str, items: list[str]) -> dict[str, Any]:
        return {
            "osd_version": "1.1.0",
            "definition": {
                "scale_info": {"name": code, "code": code},
                "items": [{"id": i} for i in items],
            },
        }

    vars_empty = {"entities": [], "ids": [], "file": []}
    scales = [
        {"file": "a.csv", "items": ["x1", "x2"], ".osd": rec("anx", ["x1", "x2"])},
        {"file": "b.csv", "items": ["y1", "y2"], ".osd": rec("anx", ["y1", "y2"])},
        {"file": "c.csv", "items": ["z1", "z2"], ".osd": rec("a b/c", ["z1", "z2"])},
    ]
    got = _rocrate_scales(scales, {}, vars_empty, taken="openscales/anx/anx.osd")
    assert list(got["osd_files"]) == [
        "openscales/anx-2/anx-2.osd",
        "openscales/anx-3/anx-3.osd",
        "openscales/a_b_c/a_b_c.osd",
    ]
    assert [o["definition"]["scale_info"]["code"] for o in got["osd_files"].values()] == [
        "anx-2",
        "anx-3",
        "a_b_c",
    ]
    assert [e["subjectOf"]["@id"] for e in got["entities"]] == list(got["osd_files"])


def test_scale_in_copies_of_one_data_file_is_described_once(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "original").mkdir(parents=True)
    rng = np.random.default_rng(4)
    f = rng.standard_normal(80)

    def lik() -> np.ndarray:
        return np.clip(np.rint(3.0 + f + rng.normal(0, 0.6, 80)), 1.0, 5.0).astype(int)

    d = pd.DataFrame(
        {
            "id": list(range(1, 81)),
            "anx_1": lik(),
            "anx_2": lik(),
            "anx_3": lik(),
            "anx_4": lik(),
        }
    )
    d.to_csv(repo / "study.csv", index=False)
    d.to_csv(repo / "original" / "study.csv", index=False)
    d2 = d.copy()
    d2["anx_1"] = lik()
    d2.to_csv(repo / "study_b.csv", index=False)

    with local_options({"metacheck.llm.use": False}):
        graph = _read_graph(repo_file_metadata(repo, tmp_path / "out", quiet=True, scales=True))
    scales = [e for e in graph if _type_str(e) == "metacheck:Scale"]
    assert len(scales) == 2
    files = [s["metacheck:sourceFile"]["@id"] for s in scales]
    assert "study_b.csv" in files
    copy_s = next(s for s in scales if s["metacheck:sourceFile"]["@id"] != "study_b.csv")
    same = [x["@id"] for x in copy_s["metacheck:sameDataIn"]]
    assert {copy_s["metacheck:sourceFile"]["@id"], *same} == {
        "study.csv",
        "original/study.csv",
    }
    b_s = next(s for s in scales if s["metacheck:sourceFile"]["@id"] == "study_b.csv")
    assert "metacheck:sameDataIn" not in b_s


def test_scales_of_text_answers_are_copies_only_when_value_counts_match() -> None:
    def rec(src: str) -> dict[str, Any]:
        return {"file": src, "items": ["q1", "q2", "q3"], ".source": src}

    cols = pd.DataFrame(
        {
            "source_file": ["a.csv"] * 3 + ["b.csv"] * 3 + ["c.csv"] * 3,
            "column_name": ["q1", "q2", "q3"] * 3,
            "n": [50] * 9,
            "n_missing": [0] * 9,
            "mean": [float("nan")] * 9,
            "sd": [float("nan")] * 9,
            "value_counts": [
                '{"Yes":30,"No":20}',
                '{"Yes":30,"No":20}',
                '{"Yes":30,"No":20}',
                '{"Yes":30,"No":20}',
                '{"Yes":30,"No":20}',
                '{"Yes":30,"No":20}',
                '{"Yes":20,"No":30}',
                '{"Yes":30,"No":20}',
                '{"Yes":30,"No":20}',
            ],
        }
    )
    got = _repo_metadata_same_data([rec("a.csv"), rec("b.csv"), rec("c.csv")], cols)
    assert [g["file"] for g in got] == ["a.csv", "c.csv"]
    assert got[0]["same_data"] == ["b.csv"]

    cols_no_vc = cols.copy()
    cols_no_vc["value_counts"] = None
    got2 = _repo_metadata_same_data([rec("a.csv"), rec("b.csv"), rec("c.csv")], cols_no_vc)
    assert len(got2) == 3
