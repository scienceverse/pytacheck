"""Tests for measurement occasions of scales (port of ``tests/testthat/test-scale-occasions.R``)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from metacheck.datacheck.scale_occasions import (
    _occasion_marker,
    _occasion_pair,
    _osd_merge_occasions,
    _osd_occasion_views,
)
from metacheck.fair.repo_file_metadata import repo_file_metadata
from metacheck.modules._codebook import OsdDefinition


def _rec(
    ids: list[str],
    name: str = "",
    files: str | list[str] = "d.csv",
    words: list[str] | None = None,
    source: str = "unnamed_block",
) -> OsdDefinition:
    file_list = [files] if isinstance(files, str) else list(files)
    tr = dict(zip(ids, words if words is not None else ids, strict=True))
    mc: dict[str, Any] = {
        "scale_source": source if name else "unnamed_block",
        "source_files": file_list,
        "reliability": {"file": file_list[0], "alpha": 0.8},
    }
    if words is None:
        mc["item_text_from_column_name"] = list(ids)
    return OsdDefinition(
        osd_version="1.1.0",
        definition={
            "scale_info": {"name": name, "code": name.lower() if name else ids[0].lower()},
            "items": [{"id": i, "type": "likert", "text_key": i} for i in ids],
        },
        translations={"default": tr},
        _metacheck=mc,
    )


def test_occasion_marker_finds_single_differing_piece() -> None:
    m = _occasion_marker(["B2I_happy_W1", "B2I_sad_W1"], ["B2I_sad_W3", "B2I_happy_W3"])
    assert m is not None
    assert (m["a"], m["b"], m["word"]) == ("1", "3", "W")

    m_t = _occasion_marker(["T0_pgsi_a", "T0_pgsi_b"], ["T1_pgsi_a", "T1_pgsi_b"])
    assert m_t is not None and m_t["word"] == "T"

    m_time = _occasion_marker(["anx_Time_1_a", "anx_Time_1_b"], ["anx_Time_2_a", "anx_Time_2_b"])
    assert m_time is not None and m_time["word"] == "Time"

    m_pp = _occasion_marker(["Pre_x_1", "Pre_x_2"], ["Post_x_1", "Post_x_2"])
    assert m_pp is not None and (m_pp["a"], m_pp["b"]) == ("Pre", "Post")

    assert _occasion_marker(["PAN_1", "PAN_2"], ["PAN_3", "PAN_5"]) is None
    assert _occasion_marker(["a_W1_x1", "a_W1_x2"], ["b_W2_x1", "b_W2_x2"]) is None
    assert _occasion_marker(["x_W1", "y_W1"], ["x_W2", "y_W2", "z_W2"]) is None
    assert _occasion_marker(["x_W1", "y_W1"], ["x_W1", "y_W2"]) is None
    assert _occasion_marker("x_W1", "x_W2") is None


def test_occasion_pair_joins_by_time_word_or_wording_only() -> None:
    m = _occasion_pair(_rec(["anx1_W1", "anx2_W1"]), _rec(["anx1_W2", "anx2_W2"]))
    assert m is not None and m["timed"] is True
    assert _occasion_pair(_rec(["Pre_x_1", "Pre_x_2"]), _rec(["Post_x_1", "Post_x_2"])) is not None

    got = _osd_merge_occasions([_rec(["post_a", "post_b"]), _rec(["pre_a", "pre_b"])])
    assert [oc["label"] for oc in got[0]["_metacheck"]["occasions"]] == ["pre", "post"]

    assert (
        _occasion_pair(_rec(["win_happy1", "win_happy2"]), _rec(["win_afraid1", "win_afraid2"]))
        is None
    )
    assert _occasion_pair(_rec(["story9_1", "story9_2"]), _rec(["story10_1", "story10_2"])) is None
    assert _occasion_pair(_rec(["Q47_1", "Q47_2"]), _rec(["Q48_1", "Q48_2"])) is None

    w = ["I feel calm", "I feel tense"]
    mw = _occasion_pair(
        _rec(["Q47_1", "Q47_2"], words=w),
        _rec(["Q48_1", "Q48_2"], words=[f"{x} (2)" for x in w]),
    )
    assert mw is not None and mw["timed"] is False

    assert (
        _occasion_pair(
            _rec(["Q47_1", "Q47_2"], words=w),
            _rec(["Q48_1", "Q48_2"], words=["I sleep", "I eat"]),
        )
        is None
    )
    same = ["Rate on a scale of 1 to 7", "Rate on a scale of 1 to 7"]
    assert (
        _occasion_pair(
            _rec(["DSCa_1", "DSCa_2"], words=same),
            _rec(["DSCb_1", "DSCb_2"], words=same),
        )
        is None
    )
    assert (
        _occasion_pair(
            _rec(["Q47_1", "Q47_2"], words=w),
            _rec(["Q48_2", "Q48_1"], words=list(reversed(w))),
        )
        is not None
    )


def test_osd_merge_occasions_merges_into_best_named_record() -> None:
    osds = [
        _rec(["anx1_W1", "anx2_W1", "anx3_W1"], files="w.csv"),
        _rec(["dep1", "dep2", "dep3"]),
        _rec(["anx3_W2", "anx1_W2", "anx2_W2"], name="Anxiety Scale", files="w.csv"),
        _rec(["anx1_W10", "anx2_W10", "anx3_W10"], files="w10.csv"),
        _rec(["anx1_W1", "anx2_W1", "anx3_W1"], files="w_copy.csv"),
    ]
    got = _osd_merge_occasions(osds)
    assert len(got) == 2
    assert got[0] is osds[1]
    m = got[1]
    assert m["definition"]["scale_info"]["name"] == "Anxiety Scale"
    occ = m["_metacheck"]["occasions"]
    assert [oc["label"] for oc in occ] == ["W1", "W2", "W10"]
    assert [it["id"] for it in m["definition"]["items"]] == ["anx3_W2", "anx1_W2", "anx2_W2"]
    assert occ[0]["columns"] == ["anx3_W1", "anx1_W1", "anx2_W1"]
    assert occ[2]["columns"] == ["anx3_W10", "anx1_W10", "anx2_W10"]
    assert set(occ[0]["source_files"]) == {"w.csv", "w_copy.csv"}
    assert occ[2]["source_files"] == ["w10.csv"]

    assert _osd_merge_occasions([osds[1]]) == [osds[1]]
    assert _osd_merge_occasions(osds[:2]) == osds[:2]


def test_same_items_other_file_no_occasion_label() -> None:
    w = ["How much do you identify with your community", "How much do you identify with all humans"]
    osds = [
        _rec(
            ["IWAH1", "IWAH2"],
            name="Identification with All Humanity Scale",
            files="uk.sav",
            words=w,
            source="dictionary",
        ),
        _rec(["Empathy1", "Empathy2"], files="ie.sav", words=w),
    ]
    got = _osd_merge_occasions(osds)
    assert len(got) == 1
    occ = got[0]["_metacheck"]["occasions"]
    assert len(occ) == 2
    assert "label" not in occ[0]
    assert "label" not in occ[1]
    assert occ[1]["columns"] == ["Empathy1", "Empathy2"]

    osds[1]["_metacheck"]["source_files"] = ["uk.sav"]
    occ2 = _osd_merge_occasions(osds)[0]["_metacheck"]["occasions"]
    assert {oc["label"] for oc in occ2} == {"IWAH", "Empathy"}


def test_osd_occasion_views_expands_merged_record() -> None:
    osds = [
        _rec(["anx1_W1", "anx2_W1"]),
        _rec(["anx1_W2", "anx2_W2"], files="w2.csv"),
        _rec(["dep1", "dep2"]),
    ]
    osds[0]["_metacheck"]["reliability"] = {"file": "d.csv", "alpha": 0.7}
    osds[1]["_metacheck"]["reliability"] = {"file": "w2.csv", "alpha": 0.9}
    m = _osd_merge_occasions(osds)
    assert len(m) == 2
    v = _osd_occasion_views(m)
    assert len(v) == 3
    assert [x.attrs.get("occasion") for x in v[:2]] == ["W1", "W2"]
    assert v[2].attrs.get("occasion") is None
    assert v[2] is osds[2]
    assert [it["id"] for it in v[1]["definition"]["items"]] == ["anx1_W2", "anx2_W2"]
    assert v[1]["_metacheck"]["source_files"] == ["w2.csv"]
    assert v[1]["_metacheck"]["reliability"]["alpha"] == 0.9
    assert v[0]["_metacheck"]["reliability"]["alpha"] == 0.7
    assert "occasions" not in v[1]["_metacheck"]
    assert v[0].attrs["osd"] is m[0]
    assert v[1].attrs["osd"] is m[0]


def test_rocrate_describes_each_occasion_with_one_osd_file(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    rng = np.random.default_rng(5)
    n = 90
    f = rng.standard_normal(n)
    d: dict[str, Any] = {"id": list(range(1, n + 1))}
    for w in range(1, 4):
        for i in range(1, 5):
            d[f"W{w}_anx_{i}"] = np.clip(np.rint(3 + f + rng.normal(0, 0.6, n)), 1, 5).astype(int)
    pd.DataFrame(d).to_csv(repo / "panel.csv", index=False)

    out = tmp_path / "out"
    crate_path = repo_file_metadata(repo, out, quiet=True, scales=True)
    graph = json.loads(Path(crate_path).read_text(encoding="utf-8"))["@graph"]
    scales = [e for e in graph if e.get("@type") == "metacheck:Scale"]
    assert len(scales) == 3
    assert {s.get("metacheck:occasion") for s in scales} == {"W1", "W2", "W3"}
    osd_ids = {s["subjectOf"]["@id"] for s in scales}
    assert len(osd_ids) == 1
    osd_files = list((out / "openscales").rglob("*.osd"))
    assert len(osd_files) == 1
    rec = json.loads((out / next(iter(osd_ids))).read_text(encoding="utf-8"))
    assert len(rec["_metacheck"]["occasions"]) == 3

    in_scale_vars = [e for e in graph if "metacheck:inScale" in e]
    assert len(in_scale_vars) == 12
    fx = next(e for e in graph if e.get("@id") == "panel.csv")
    assert "metacheck:ratingColumnsNotInScale" not in fx
    assert all(s["metacheck:reliability"]["alpha"] > 0.7 for s in scales)
