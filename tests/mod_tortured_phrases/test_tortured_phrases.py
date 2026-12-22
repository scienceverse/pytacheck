"""Tests for the tortured_phrases module.

Ports ``upstream/metacheck/tests/testthat/test-module-tortured_phrases.R``
without any network access.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from pathlib import Path

import pandas as pd
import pytest

import metacheck as pc
from metacheck.db import pps as pps_db

DEFAULT_FINGERPRINTS = (
    '"preparation data"',
    '"irregular woodland"',
    '"counterfeit consciousness"',
    '"component extraction"',
    '"bosom disease"',
    '"surface highlights" NOT specular',
    '"profound learning" AND "deep learning"',
)
DEFAULT_EXPECTED = (
    "training data",
    "random forest",
    "artificial intelligence",
    "feature extraction",
    "breast cancer",
    "surface features",
    "deep learning",
)


def _local_pps_list(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    fingerprint: Sequence[str] = DEFAULT_FINGERPRINTS,
    expected: Sequence[str] = DEFAULT_EXPECTED,
    date: dt.date | None = None,
    source: str | None = None,
) -> Path:
    monkeypatch.setenv("METACHECK_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("PYTACHECK_DATA_DIR", raising=False)
    df = pd.DataFrame(
        {
            "fingerprint": pd.Series(list(fingerprint), dtype="string"),
            "expected": pd.Series(list(expected), dtype="string"),
            "n_papers": pd.Series([1] * len(fingerprint), dtype="Int64"),
        }
    )
    df.attrs["date"] = dt.date.today() if date is None else date
    if source is not None:
        df.attrs["source"] = source
    return pps_db._write_pps(df, pps_db._pps_path())


def _report_text(report: object) -> str:
    if isinstance(report, list):
        parts: list[str] = []
        for item in report:
            inner = getattr(item, "blocks", None)
            if inner is not None:
                parts.append(_report_text(list(inner)))
            else:
                data = getattr(item, "data", None)
                if isinstance(data, pd.DataFrame):
                    parts.append(" ".join(str(c) for c in data.columns))
                else:
                    parts.append(str(item))
        return " ".join(parts)
    return str(report)


def test_tortured_phrases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, demo: pc.Paper) -> None:
    module = "tortured_phrases"
    mods = pc.module_list()["name"].tolist()
    assert module in mods
    info = pc.module_info(module)
    assert info.title == "Tortured Phrases"
    assert info.keywords == ("general",)
    assert info.requires == ("network",)

    _local_pps_list(tmp_path, monkeypatch)

    mo = pc.module_run(demo, module)
    assert mo.traffic_light == "green"
    assert len(mo.table) == 0

    # no relevant text
    mo = pc.module_run(pc.test_paper(["We used the training data."]), module)
    assert mo.traffic_light == "green"
    assert mo.summary_text == "No sentences include words in the 'tortured phrases' database."

    # 1 phrase: green, but listed
    txt = [
        "We trained the model on the preparation data.",
        "Again, the preparation data were used.",
    ]
    mo = pc.module_run(pc.test_paper(txt), module)
    assert mo.traffic_light == "green"
    assert mo.table["text"].tolist() == txt
    assert mo.summary_table["tortured_phrases"].tolist() == [1]
    assert (
        mo.summary_text
        == "We found 2 sentences that include words in the 'tortured phrases' database."
    )
    assert "usually an ordinary use" in mo.report[0]
    assert "These sentences contain 1 phrase from the database." in mo.report[0]

    # a phrase across a comma is not counted
    mo = pc.module_run(
        pc.test_paper(["Material preparation, data collection and analysis were done by AB."]),
        module,
    )
    assert len(mo.table) == 0
    assert mo.summary_text == "No sentences include words in the 'tortured phrases' database."

    # 2 to 4 phrases: yellow
    txt = [
        "We trained the model on the preparation data.",
        "The irregular woodland classifier was best.",
        "Again, the preparation data were used.",
    ]
    mo = pc.module_run(pc.test_paper(txt), module)
    assert mo.traffic_light == "yellow"
    assert mo.table["text"].tolist() == txt
    assert mo.table["tortured_phrase"].tolist() == [
        "preparation data",
        "irregular woodland",
        "preparation data",
    ]
    assert mo.table["expected"].tolist() == ["training data", "random forest", "training data"]
    # different phrases are counted, not sentences
    assert mo.summary_table["tortured_phrases"].tolist() == [2]
    assert (
        mo.summary_text
        == "We found 3 sentences that include words in the 'tortured phrases' database."
    )

    # 5 or more phrases: red
    txt = [
        "We trained the model on the preparation data.",
        "The irregular woodland classifier was best.",
        "Counterfeit consciousness is growing.",
        "We used a component extraction step.",
        "The bosom disease cases were treated.",
    ]
    mo = pc.module_run(pc.test_paper(txt), module)
    assert mo.traffic_light == "red"
    assert mo.summary_table["tortured_phrases"].tolist() == [5]
    assert "5 or more such phrases" in mo.report[0]

    # fingerprints with NOT and AND
    mo = pc.module_run(
        pc.test_paper(["The surface highlights were found.", "They were specular."]),
        module,
    )
    assert mo.traffic_light == "green"
    assert len(mo.table) == 0

    mo = pc.module_run(pc.test_paper(["A profound learning model."]), module)
    assert mo.traffic_light == "green"
    assert len(mo.table) == 0

    mo = pc.module_run(
        pc.test_paper(["A profound learning model.", "Deep learning is used."]),
        module,
    )
    assert mo.table["tortured_phrase"].tolist() == ["profound learning"]

    def named_paper(sentences: list[str], pid: str) -> pc.Paper:
        p = pc.test_paper(sentences)
        p["paper_id"] = pid
        return p

    # each paper of a list on its own
    p1 = named_paper(
        ["We trained the model on the preparation data.", "The irregular woodland was best."],
        "a",
    )
    p2 = named_paper(["We used the training data."], "b")
    mo = pc.module_run(pc.PaperList([p1, p2]), module)
    assert mo.traffic_light == "yellow"
    assert set(mo.table["paper_id"].tolist()) == {"a"}
    b_row = mo.summary_table[mo.summary_table["paper_id"] == "b"]
    assert b_row["tortured_phrases"].tolist() == [0]

    # 1 phrase in each of two papers is still green
    p1 = named_paper(["We trained the model on the preparation data."], "a")
    p2 = named_paper(["Counterfeit consciousness is growing."], "b")
    mo = pc.module_run(pc.PaperList([p1, p2]), module)
    assert mo.traffic_light == "green"
    assert (
        mo.summary_text
        == "We found 2 sentences that include words in the 'tortured phrases' database."
    )
    assert "no more than 1 per paper" in mo.report[0]


def test_counts_sentences_and_writes_phrases_as_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _local_pps_list(tmp_path, monkeypatch)
    # one sentence with two phrases is one sentence
    txt = ["The Preparation Data and the IRREGULAR woodland were used.", "Nothing here."]
    mo = pc.module_run(pc.test_paper(txt), "tortured_phrases")
    assert mo.table["tortured_phrase"].tolist() == ["Preparation Data", "IRREGULAR woodland"]
    assert mo.traffic_light == "yellow"
    assert (
        mo.summary_text
        == "We found 1 sentence that includes words in the 'tortured phrases' database."
    )
    assert "This sentence contains 2 different phrases from the database." in mo.report[0]
    assert "Phrase in the Database" in _report_text(mo.report)

    # a hyphen in the text is kept
    mo = pc.module_run(pc.test_paper(["We used Preparation-Data."]), "tortured_phrases")
    assert mo.table["tortured_phrase"].tolist() == ["Preparation-Data"]


def test_writes_punctuation_as_usual(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _local_pps_list(
        tmp_path,
        monkeypatch,
        fingerprint=[
            '"china national knowledge internet (CNKI)"',
            '"exactness, review"',
            '"acid/base"',
        ],
        expected=[
            "China National Knowledge Infrastructure",
            "precision, recall",
            "acid/base",
        ],
    )
    txt = [
        "We searched the China National Knowledge Internet (CNKI).",
        "We report exactness, review and F1.",
        "The acid/base balance.",
    ]
    mo = pc.module_run(pc.test_paper(txt), "tortured_phrases")
    assert mo.table["tortured_phrase"].tolist() == [
        "China National Knowledge Internet (CNKI)",
        "exactness, review",
        "acid/base",
    ]
    assert mo.traffic_light == "yellow"


def test_fails_when_list_cannot_be_downloaded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("METACHECK_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("PYTACHECK_DATA_DIR", raising=False)
    monkeypatch.setattr(
        pps_db, "pps_update", lambda: (_ for _ in ()).throw(RuntimeError("offline"))
    )
    mo = pc.module_run(pc.test_paper(["The preparation data."]), "tortured_phrases")
    assert mo.traffic_light == "fail"
    assert "could not be downloaded" in mo.summary_text

    # an empty paper does not need the list
    mo = pc.module_run(pc.test_paper([]), "tortured_phrases")
    assert mo.traffic_light == "na"


def test_report_says_where_list_came_from(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _local_pps_list(tmp_path, monkeypatch)
    paper = pc.test_paper(["We trained the model on the preparation data."])

    mo = pc.module_run(paper, "tortured_phrases")
    report = _report_text(mo.report)
    assert "from the Problematic Paper Screener. New tortured phrases" in report
    assert "backup" not in report
    assert "daily copy" not in report

    # metacheck's daily copy in the online snapshots
    df = pps_db._read_pps(path)
    df.attrs["source"] = (
        "https://raw.githubusercontent.com/scienceverse/snapshots/data/databases/pps/tortured.csv"
    )
    pps_db._write_pps(df, path)
    mo = pc.module_run(paper, "tortured_phrases")
    report = _report_text(mo.report)
    assert (
        "from metacheck's [daily copy](https://github.com/scienceverse/snapshots) "
        "of the Problematic Paper Screener's list"
    ) in report

    # a list an older metacheck got from the former backup
    df.attrs["source"] = (
        "https://raw.githubusercontent.com/scienceverse/problematic-paper-screener-backup/main/data/tortured.csv"
    )
    pps_db._write_pps(df, path)
    mo = pc.module_run(paper, "tortured_phrases")
    report = _report_text(mo.report)
    assert "its former [backup on GitHub]" in report


def test_does_not_mutate_input_paper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _local_pps_list(tmp_path, monkeypatch)
    paper = pc.test_paper(["We trained the model on the preparation data."])
    before = paper.copy()
    pc.module_run(paper, "tortured_phrases")
    assert paper == before
