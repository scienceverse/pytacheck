"""Column description and codebook parsing synchronised with metacheck 0.5.2.26 (from 0.4.4.40).

Mirrors the new tests of tests/testthat/test-data-checks.R (data_col_type, data_col_stats,
.parse_comma_numeric, the 'scoring' column) and tests/testthat/test-codebook-helpers.R
(blank rows, JSON named .csv, the .qsf matrix fallback, the Qualtrics tag per paper and
LimeSurvey .lss files).
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pandas as pd
import pytest

from metacheck.datacheck._columns_labels import (
    _find_coding_instruction_col,
    _find_value_label_col,
)
from metacheck.datacheck._relations import _col_shape_level
from metacheck.datacheck.columns import (
    _parse_comma_texts,
    data_col_stats,
    data_col_type,
    match_column_labels,
    parse_codebook,
    parse_lss,
    parse_qsf,
)
from metacheck.datacheck.files import data_classify_files


def _na(x: object) -> bool:
    return x is None or (isinstance(x, float) and x != x) or x is pd.NA or x is pd.NaT


# -- test-data-checks.R --------------------------------------------------------------


def test_data_col_type_recognises_dates_written_as_year_month_day() -> None:
    d = [dt.date(2024, 1, 1) + dt.timedelta(days=i) for i in range(6)]
    assert data_col_type("when", [x.isoformat() for x in d])["col_type"] == "date"
    assert data_col_type("when", [x.strftime("%Y/%m/%d") for x in d])["col_type"] == "date"
    assert data_col_type("when", [f"{x.isoformat()} 10:00:00" for x in d])["col_type"] == "date"
    assert data_col_type("when", pd.Series(pd.to_datetime(d)))["col_type"] == "date"
    # impossible dates, and numbers, are not asked to be read as dates
    bad = ["2024-13-45", "2024-02-31", "2024-00-10"]
    assert data_col_type("when", bad)["col_type"] != "date"
    assert data_col_type("v", [1.5, 2.5, 3.5])["col_type"] == "continuous"


def _stats(x_for_stats: object, x_raw: object, counts: bool = True) -> dict[str, object]:
    return data_col_stats(x_for_stats, x_raw, counts=counts).iloc[0].to_dict()


def test_data_col_stats_gives_the_facts_about_the_values_of_every_column() -> None:
    # text with few values: each value with its frequency, most frequent first
    s = _stats(None, ["Male", "Female", "Male", None, "Other", "Male"])
    assert s["n"] == 5
    assert s["n_unique"] == 3
    assert s["mode"] == "Male"
    assert s["mode_n"] == 3
    assert json.loads(s["value_counts"]) == {"Male": 3, "Female": 1, "Other": 1}
    assert list(json.loads(s["value_counts"])) == ["Male", "Female", "Other"]
    assert not s["all_different"]
    assert _na(s["whole"])
    # numbers: in ascending order, and whole numbers are recognised
    x = [7, 1, 5, 5, 3, 3, 5]
    s = _stats(x, x)
    assert list(json.loads(s["value_counts"])) == ["1", "3", "5", "7"]
    assert s["whole"]
    assert not _stats([1.5, 2], [1.5, 2])["whole"]
    # every value equally often, and more than once
    assert _stats([1, 2, 3], [1, 2, 3, 1, 2, 3])["equal_counts"]
    assert not _stats([1, 2, 3], [1, 1, 2, 3])["equal_counts"]
    # nothing is copied from an identifier, from a column in which every value
    # differs, or from free text
    ident = _stats(None, ["p1", "p2", "p1"], counts=False)
    assert _na(ident["mode"]) and _na(ident["value_counts"])
    all_diff = _stats(None, ["a", "b", "c"])
    assert all_diff["all_different"]
    assert _na(all_diff["mode"]) and _na(all_diff["value_counts"])
    free = _stats(None, ["word " * 12, "other " * 10] * 3)
    assert _na(free["mode"]) and _na(free["value_counts"])
    # more than 20 distinct values: the most frequent value, no frequencies
    many = _stats(None, [*"abcdefghijklmnopqrstuvwxyz", "a"])
    assert many["mode"] == "a"
    assert _na(many["value_counts"])
    # a blank value has a name, and every kind of column gives the same columns
    blank = _stats(None, ["", "", "x"])
    assert list(json.loads(blank["value_counts"])) == ["(blank)", "x"]
    frames = [
        data_col_stats([1, 2, 3], [1, 2, 3]),
        data_col_stats(None, [None, None]),
        data_col_stats(None, pd.DataFrame({"a": [1, 2]})),
    ]
    assert len(pd.concat(frames)) == 3
    assert all(list(f.columns) == list(frames[0].columns) for f in frames)


def test_parse_comma_numeric_reads_commas_that_can_only_separate_thousands() -> None:
    # "1,200,000" was NA, and "12,500" next to it 12.5
    got = _parse_comma_texts(["1,200,000", "950", "12,500", "3,400.50", None])
    assert got[:4] == [1200000, 950, 12500, 3400.5]
    assert _na(got[4])
    assert _parse_comma_texts(["-1,000,000"]) == [-1e6]
    assert list(data_col_type("income", ["1,200,000", "950", "12,500"])["numeric_values"]) == [
        1200000,
        950,
        12500,
    ]
    # without such a value a comma is a decimal comma, as before
    assert _parse_comma_texts(["1,200", "950", "12,5"]) == [1.2, 950, 12.5]
    assert all(_na(v) for v in _parse_comma_texts(["1,5,3", "1.200,5"]))


def test_a_codebook_column_scoring_is_a_coding_instruction_column_only() -> None:
    cols = ["variable", "label", "scoring"]
    assert _na(_find_value_label_col(cols))
    assert _find_coding_instruction_col(cols) == "scoring"
    # the value-label names still count
    assert _find_value_label_col(["variable", "values", "scoring"]) == "values"
    assert _find_value_label_col(["variable", "Value Labels"]) == "Value Labels"


def test_col_shape_level_with_fewer_than_30_values() -> None:
    few = _col_shape_level(
        pd.DataFrame(
            {
                "representation": ["numeric"],
                "measurement_level": [None],
                "role": ["measure"],
                "n": [10],
                "n_unique": [5],
                "min": [1.0],
                "max": [5.0],
                "whole": [True],
            }
        )
    )
    assert few["shape"].iloc[0] == "too few values"
    assert few["measurement_level"].iloc[0] == "unknown"


# -- test-codebook-helpers.R ----------------------------------------------------------


def test_parse_codebook_leaves_out_blank_rows_of_a_spreadsheet_codebook(tmp_path: Path) -> None:
    pytest.importorskip("openpyxl")
    # an empty cell of a spreadsheet is NA: a blank row became a variable "NA"
    f = tmp_path / "cb.xlsx"
    pd.DataFrame(
        {"Variable": ["age", None, "sex", None], "Label": ["Age in years", None, "Sex", None]}
    ).to_excel(f, index=False)
    cb = parse_codebook(str(f))
    assert cb is not None
    assert cb["codebook_variable"].tolist() == ["age", "sex"]
    assert cb["label"].tolist() == ["Age in years", "Sex"]


def test_parse_codebook_gives_a_json_codebook_named_csv_its_group(tmp_path: Path) -> None:
    js = '[{"name":"age","label":"Age in years"},{"name":"sex","label":"Sex"}]'
    (tmp_path / "cb.json").write_text(js + "\n", encoding="utf-8")
    (tmp_path / "cb.csv").write_text(js + "\n", encoding="utf-8")
    as_json = parse_codebook(str(tmp_path / "cb.json"), group="ex1")
    as_csv = parse_codebook(str(tmp_path / "cb.csv"), group="ex1")
    assert as_json is not None and as_csv is not None
    assert as_json["group"].tolist() == ["ex1", "ex1"]
    assert as_csv["group"].tolist() == as_json["group"].tolist()
    assert as_csv["codebook_variable"].tolist() == as_json["codebook_variable"].tolist()


def test_parse_qsf_gives_a_matrix_row_without_text_the_wording_of_the_question(
    tmp_path: Path,
) -> None:
    f = tmp_path / "s.qsf"
    f.write_text(
        '{"SurveyEntry":{"SurveyName":"Demo"},"SurveyElements":['
        '{"Element":"SQ","Payload":{"QuestionText":"Rate each statement",'
        '"DataExportTag":"M","QuestionType":"Matrix","Selector":"Likert",'
        '"Choices":{"1":{"Display":"I am calm"},"2":{"Display":""}},'
        '"Answers":{"1":{"Display":"No"},"2":{"Display":"Yes"}}}}]}\n',
        encoding="utf-8",
    )
    q = parse_qsf(str(f))
    assert q is not None
    assert q["codebook_variable"].tolist() == ["M_1", "M_2"]
    assert q["label"].tolist() == ["I am calm", "Rate each statement"]


def test_a_qualtrics_question_tag_labels_only_columns_of_its_own_paper() -> None:
    # "Q5" is a question in nearly every Qualtrics survey: the survey file of
    # paper A labelled the columns Q5_1 and Q5_4 of paper B
    cbk = pd.DataFrame(
        {
            "codebook_variable": ["Q5_4"],
            "label": ["I feel calm"],
            "codebook_source": ["survey.qsf"],
            "group": [None],
            "value_labels": ['{"1":"No","2":"Yes"}'],
            "missing_values": [None],
            "question": ["How do you feel?"],
            "coding_instructions": [None],
            "scale_group": ["Q5"],
            "parse_method": ["qsf"],
            "paper_id": ["paperA"],
        }
    )
    cols = pd.DataFrame(
        {
            "paper_id": ["paperA", "paperB", "paperB", "paperA"],
            "source_file": ["a.csv", "b.csv", "b.csv", "a.csv"],
            "column_name": ["Q5_1_1", "Q5_1", "Q5_4", None],
        }
    )
    res = match_column_labels(cols, cbk)
    assert res["label_status"].tolist() == ["labelled", "unlabelled", "unlabelled", "unlabelled"]
    assert res["label_method"].iloc[0] == "qsf_question_tag"
    assert res["label"].iloc[0] == "How do you feel?"
    assert all(_na(v) for v in res["value_labels"].iloc[1:3])


def _lss_tab(name: str, df: pd.DataFrame) -> str:
    fields = "".join(f"<fieldname>{c}</fieldname>" for c in df.columns)
    rows = "".join(
        "<row>"
        + "".join(f"<{c}><![CDATA[{v}]]></{c}>" for c, v in zip(df.columns, r, strict=True))
        + "</row>"
        for r in df.astype(str).itertuples(index=False)
    )
    return f"<{name}><fields>{fields}</fields><rows>{rows}</rows></{name}>"


def lss_demo(path: Path, l10n: bool = False) -> None:
    """A LimeSurvey file with a list question (with "Other"), an array and a multiple
    choice question; *l10n* writes the wording as LimeSurvey 4 and later do (in separate
    tables), otherwise as LimeSurvey 3 and earlier."""
    q = pd.DataFrame(
        {
            "qid": [1, 2, 3],
            "parent_qid": 0,
            "gid": 1,
            "type": ["L", "F", "M"],
            "title": ["country", "calm", "tools"],
            "other": ["Y", "N", "N"],
            "question_order": [1, 2, 3],
            "scale_id": 0,
            "question": [
                "<p>Where do you live?</p>",
                "How do you feel?",
                "Which tools do you use?",
            ],
            "language": "en",
        }
    )
    sq = pd.DataFrame(
        {
            "qid": [4, 5, 6, 7],
            "parent_qid": [2, 2, 3, 3],
            "gid": 1,
            "type": "T",
            "title": ["SQ001", "SQ002", "r", "py"],
            "other": "N",
            "question_order": [1, 2, 1, 2],
            "scale_id": 0,
            "question": ["I feel calm", "I feel tense", "R", "Python"],
            "language": "en",
        }
    )
    an = pd.DataFrame(
        {
            "aid": [1, 2, 3, 4, 5],
            "qid": [1, 1, 2, 2, 2],
            "code": ["NL", "BE", "A1", "A2", "A3"],
            "sortorder": [1, 2, 1, 2, 3],
            "scale_id": 0,
            "answer": ["Netherlands", "Belgium", "Not at all", "Somewhat", "Very"],
            "language": "en",
        }
    )
    if l10n:
        ql = pd.concat([q[["qid", "question", "language"]], sq[["qid", "question", "language"]]])
        al = an[["aid", "answer", "language"]]
        drop = ["question", "answer", "language"]
        parts = [
            _lss_tab("answers", an.drop(columns=["answer", "language"])),
            _lss_tab("answer_l10ns", pd.concat([al[["aid"]].set_axis(["id"], axis=1), al], axis=1)),
            _lss_tab("questions", q.drop(columns=[c for c in drop if c in q])),
            _lss_tab("subquestions", sq.drop(columns=[c for c in drop if c in sq])),
            _lss_tab(
                "question_l10ns", pd.concat([ql[["qid"]].set_axis(["id"], axis=1), ql], axis=1)
            ),
        ]
    else:
        parts = [_lss_tab("answers", an), _lss_tab("questions", q), _lss_tab("subquestions", sq)]
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        "<document>",
        "<LimeSurveyDocType>Survey</LimeSurveyDocType>",
        "<languages><language>en</language></languages>",
        *parts,
        _lss_tab("surveys", pd.DataFrame({"sid": [1], "language": ["en"]})),
        "</document>",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


@pytest.mark.parametrize("l10n", [False, True])
def test_parse_lss_reads_a_limesurvey_file_of_both_forms(tmp_path: Path, l10n: bool) -> None:
    f = tmp_path / "s.lss"
    lss_demo(f, l10n=l10n)
    q = parse_lss(str(f))
    assert q is not None
    assert q["codebook_variable"].tolist() == [
        "country",
        "country_other",
        "calm_SQ001",
        "calm_SQ002",
        "tools_r",
        "tools_py",
    ]
    assert q["label"].tolist() == [
        "Where do you live?",
        "Where do you live?",
        "I feel calm",
        "I feel tense",
        "R",
        "Python",
    ]
    assert q["question"].iloc[2] == "How do you feel?"
    assert q["scale_group"].tolist() == ["country", "country", "calm", "calm", "tools", "tools"]
    vl = q["value_labels"].tolist()
    assert vl[0] == '{"NL":"Netherlands","BE":"Belgium"}'
    assert _na(vl[1])
    assert vl[2] == '{"A1":"Not at all","A2":"Somewhat","A3":"Very"}'
    assert vl[4] == '{"Y":"Yes"}'
    assert set(q["parse_method"]) == {"lss"}
    assert list(q.columns) == [
        "codebook_variable",
        "label",
        "codebook_source",
        "group",
        "value_labels",
        "missing_values",
        "question",
        "coding_instructions",
        "scale_group",
        "parse_method",
    ]
    # the same route as the other codebook formats
    cb = parse_codebook(str(f))
    assert cb is not None
    assert cb["codebook_variable"].tolist() == q["codebook_variable"].tolist()
    assert set(cb["parse_method"]) == {"lss"}


def test_parse_lss_returns_none_for_a_file_that_is_not_a_limesurvey_survey(
    tmp_path: Path,
) -> None:
    assert parse_lss(str(tmp_path / "missing.lss")) is None
    f = tmp_path / "s.lss"
    for text in (
        "not xml at all",
        "<document><LimeSurveyDocType>Label set</LimeSurveyDocType></document>",
        "<document><LimeSurveyDocType>Survey</LimeSurveyDocType></document>",
    ):
        f.write_text(text + "\n", encoding="utf-8")
        assert parse_lss(str(f)) is None, text


def test_a_limesurvey_file_is_a_codebook_that_labels_the_columns(tmp_path: Path) -> None:
    lss_demo(tmp_path / "survey.lss")
    assert data_classify_files("survey.lss") == ["documentation"]
    q = parse_lss(str(tmp_path / "survey.lss"))
    cols = pd.DataFrame(
        {
            "paper_id": "paperA",
            "source_file": "data.csv",
            "column_name": ["country", "calm_SQ001", "tools_python", "age"],
        }
    )
    res = match_column_labels(cols, q)
    assert res["label_status"].tolist() == ["labelled", "labelled", "labelled", "unlabelled"]
    assert res["label"].iloc[1] == "I feel calm"
    # a column the authors renamed gets the question, and no coded answers
    assert res["label_method"].iloc[2] == "lss_question_tag"
    assert res["label"].iloc[2] == "Which tools do you use?"
    assert _na(res["value_labels"].iloc[2])
