"""Trial-level data as Behaverse documents (``metacheck.datacheck.behaverse``).

Port of metacheck's ``tests/testthat/test-behaverse.R``, with tests of what pytacheck does
differently. Its tests of the detectors, ``text_peek()`` and the scale grouping are in
``tests/datacheck_checks/test_formats_blocks.py``, ``tests/datacheck_files/test_text_sniff.py``
and ``tests/mod_codebook/test_codebook_check.py``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

import metacheck
from metacheck import behaverse_validate, convert_behaverse
from metacheck.datacheck import behaverse as bh
from metacheck.datacheck.files import data_classify_files

DATA = Path(__file__).parent / "data"


def one(path: Path, **kwargs: Any) -> dict[str, Any]:
    """The only document of a file, which the schema accepts."""
    docs = convert_behaverse(path, **kwargs)
    assert len(docs) == 1
    doc = next(iter(docs.values()))
    assert behaverse_validate(doc)["valid"]
    return doc


def column(doc: dict[str, Any], field: str) -> list[Any]:
    return [row.get(field) for row in doc["Response"]]


def write(path: Path, *lines: str, encoding: str = "utf-8") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes("\n".join([*lines, ""]).encode(encoding))
    return path


# -- behaverse_validate() --------------------------------------------------------------


def trialdata() -> dict[str, Any]:
    """A small valid document, with the 13 fields that a Response row needs."""
    return {
        "Instrument": [
            {"instrument_id": "psqi", "timeline_id": "psqi", "block_id": "psqi", "name": "PSQI"}
        ],
        "Response": [
            {
                "response_id": "1",
                "study_name": "s",
                "agent_id": "001",
                "session_id": 1,
                "instrument_id": "psqi",
                "multitask_type": "single_task",
                "block_index": 1,
                "block_type": "questionnaire",
                "transformation_name": "identity",
                "trial_index": "1",
                "trial_start_datetime": "1970-01-01T00:00:00Z",
                "stimulus_id": 1,
                "stimulus_type": "question",
                "response_numeric": 3,
                "response_time": 5.2,
            }
        ],
    }


def codes(doc: Any) -> list[str]:
    return [i["code"] for i in behaverse_validate(doc)["issues"]]


def test_validate_accepts_a_valid_document(tmp_path: Path) -> None:
    result = behaverse_validate(trialdata())
    assert result["valid"]
    assert result["summary"] == {"n_errors": 0, "n_warnings": 0, "n_tables": 0}
    assert repr(result) == "✓ VALID Behaverse trial document (0 errors, 0 warnings)"
    text = json.dumps(trialdata())
    assert behaverse_validate(text)["valid"]
    assert behaverse_validate(write(tmp_path / "doc.json", text))["valid"]


def test_validate_finds_missing_fields_and_wrong_types() -> None:
    doc = trialdata()
    del doc["Response"][0]["agent_id"]
    doc["Response"][0]["session_id"] = "one"
    result = behaverse_validate(doc)
    assert not result["valid"]
    assert [i["reason"] for i in result["issues"]] == [
        'Table "Response": row missing required field agent_id.',
        'Table "Response": field "session_id" has the wrong type (expected integer).',
    ]
    assert result["summary"] == {"n_errors": 2, "n_warnings": 0, "n_tables": 1}


def test_validate_reports_an_issue_of_several_rows_once() -> None:
    doc = trialdata()
    doc["Response"] = [{**doc["Response"][0], "correct": "yes"}] * 3
    result = behaverse_validate(doc)
    assert len(result["issues"]) == 3
    assert repr(result).splitlines() == [
        "✗ INVALID Behaverse trial document (3 errors, 0 warnings)",
        '  [ERROR]  FieldTypeMismatch: Table "Response": field "correct" has the wrong type '
        "(expected boolean/null).",
    ]


@pytest.mark.parametrize(
    ("doc", "code"),
    [
        ({"Response": {"response_id": "1"}}, "TableNotArray"),
        ({"Response": [1, 2]}, "TableNotArray"),
        ({}, "TrialDataInvalid"),
        ([1, 2], "TrialDataInvalid"),
        (5, "TrialDataInvalid"),
        ('{"Response": [', "JsonInvalid"),
        ("no_such_file.json", "JsonInvalid"),
    ],
)
def test_validate_rejects_what_is_no_document(doc: Any, code: str) -> None:
    result = behaverse_validate(doc)
    assert [i["code"] for i in result["issues"]] == [code]
    assert not result["valid"]


def test_validate_numbers_of_numpy_and_missing_values() -> None:
    row = trialdata()["Response"][0]
    frame = pd.DataFrame([row | {"score": float("nan")}])
    assert codes({"Response": frame.to_dict("records")}) == []
    assert codes({"Response": [row | {"session_id": True}]}) == ["FieldTypeMismatch"]
    assert codes({"Response": [row], "Option": None}) == []  # the schema allows null


# -- convert_behaverse() ---------------------------------------------------------------


def test_convert_a_table_with_behaverse_columns() -> None:
    docs = convert_behaverse(DATA / "behaverse.csv", study_name="sleep")
    assert list(docs) == ["bfi2", "psqi"]
    psqi = docs["psqi"]
    assert behaverse_validate(psqi)["valid"]
    assert psqi["Instrument"][0]["name"] == "PSQI"
    assert column(psqi, "agent_id") == ["007", "007", "008"]
    assert column(psqi, "response_time") == [5.21, 3.4, None]
    assert column(psqi, "response_description") == ["Once a week", "Not at all", None]
    assert column(psqi, "study_name") == ["sleep"] * 3
    assert column(docs["bfi2"], "instrument_repetition") == [2]


def test_convert_keeps_every_behaverse_field_of_the_file() -> None:
    doc = one(DATA / "behaverse_full.csv")
    assert column(doc, "response_id") == ["r-101", "r-102"]
    assert column(doc, "study_name") == ["sleep and memory"] * 2
    assert column(doc, "session_id") == [2, 2]
    assert column(doc, "block_index") == [3, 3]
    assert column(doc, "stimulus_id") == [12, 14]
    assert column(doc, "trial_start_datetime")[1] == "2024-03-05T10:15:03Z"
    assert column(doc, "stimulus_onset") == [0.5, 0.5]
    assert column(doc, "correct") == [True, False]
    assert column(one(DATA / "behaverse_full.csv", study_name="x"), "study_name") == ["x"] * 2


def test_convert_inquisit() -> None:
    docs = convert_behaverse(DATA / "stroop.iqdat")
    assert list(docs) == ["practice", "stroop_test"]
    doc = docs["stroop_test"]
    assert behaverse_validate(doc)["valid"]
    assert doc["Instrument"] == [
        {
            "instrument_id": "stroop_test",
            "timeline_id": "stroop_test",
            "block_id": "stroop_test",
            "name": "Stroop_Test",
        }
    ]
    assert column(doc, "agent_id") == ["07"] * 3
    assert column(doc, "trial_index") == ["1", "2", "3"]
    assert column(doc, "response_time") == [0.712, 0.4335, 0]  # seconds
    assert column(doc, "stimulus_onset") == [0.5, 0.501, 0.5]
    assert column(doc, "correct") == [True, True, False]


def test_convert_inquisit_columns() -> None:
    assert list(convert_behaverse(DATA / "no_blockcode.iqdat")) == ["unknown"]
    doc = one(DATA / "other_case.iqdat")
    assert column(doc, "agent_id") == ["4", "4"]
    assert column(doc, "response_time") == [0.402, 0.377]


def test_convert_jspsych_by_task() -> None:
    docs = convert_behaverse(DATA / "online.csv")
    assert list(docs) == ["flanker", "stroop"]
    assert all(behaverse_validate(d)["valid"] for d in docs.values())
    assert column(docs["flanker"], "response_id") == ["5", "6"]
    assert column(docs["flanker"], "stimulus_description") == ["<<<><<<", ">>>>>>>"]
    # the last row has no task: it belongs to that of the first
    assert column(docs["stroop"], "response_time") == [None, 8.9076, 0.6124, 0.733, 6.2]


def test_convert_jspsych_without_task(tmp_path: Path) -> None:
    path = write(
        tmp_path / "j1_stroop-data.csv",
        "trial_type,trial_index,rt,response,stimulus",
        "html,0,,,+",
        "html,1,500,left,word",
        "html,2,-1,,word",
    )
    doc = one(path)
    assert doc["Instrument"][0]["instrument_id"] == "html"
    assert doc["Instrument"][0]["name"] == "j1_stroop"
    assert column(doc, "response_time") == [None, 0.5, None]


def test_convert_keeps_responses_as_they_are() -> None:
    assert column(one(DATA / "space_bar.csv"), "response_description") == [" ", "j"]
    assert column(one(DATA / "keys_t_f.csv"), "response_description") == ["T", "F"]


@pytest.mark.parametrize("name", ["semicolon.csv", "tabs.tsv", "trailing_comma.csv"])
def test_convert_reads_other_forms_of_csv(name: str) -> None:
    doc = one(DATA / name)
    assert column(doc, "agent_id") == ["p1", "p1"]
    assert column(doc, "response_time") == [0.6124, 0.701]
    assert column(doc, "response_description") == ["f", "j"]


def test_convert_reads_row_names_and_encodings(tmp_path: Path) -> None:
    doc = one(DATA / "latin1.csv")
    assert column(doc, "stimulus_description") == ["house", "café", "tree"]
    lines = ["", "trial_type,trial_index,rt,subject", "1,key,0,300,é1", "2,key,1,310,é1"]
    doc = one(write(tmp_path / "x.csv", *lines, encoding="utf-16"))
    assert column(doc, "agent_id") == ["é1", "é1"]
    assert column(doc, "response_time") == [0.3, 0.31]


def test_convert_rows_longer_than_the_names(tmp_path: Path) -> None:
    docs = convert_behaverse(DATA / "long_row.iqdat")
    assert list(docs) == ["gonogo"]
    assert column(docs["gonogo"], "trial_index") == ["1", "2", "3", "4", "5", "6", "7"]
    # names of rows before the first column, and a last column with a blank cell
    lines = ["subject,trial_type,trial_index,rt,correct", "1,s1,key,0,300,", "2,s1,key,1,310,true"]
    doc = one(write(tmp_path / "x.csv", *lines))
    assert column(doc, "agent_id") == ["s1", "s1"]
    assert column(doc, "correct") == [None, True]
    # two cells without a name: they come after the columns with a name
    lines = [
        "rt,trial_type,trial_index,subject,correct",
        "300,key,0,s1,true,x,y",
        "310,key,1,s2,false",
    ]
    doc = one(write(tmp_path / "y.csv", *lines))
    assert column(doc, "agent_id") == ["s1", "s2"]
    assert column(doc, "response_time") == [0.3, 0.31]
    assert column(doc, "correct") == [True, False]


def test_convert_a_file_with_an_empty_byte(tmp_path: Path) -> None:
    """A program that broke off can leave a byte of 0 in the text."""
    lines = ["trial_type,trial_index,rt,subject", *(f"key,{k},{300 + k},s1" for k in range(100))]
    path = write(tmp_path / "x.csv", *lines)
    path.write_bytes(path.read_bytes().replace(b"key,90,", b"key\0,90,"))
    assert len(one(path)["Response"]) == 100


def test_convert_a_quote_that_never_closes(tmp_path: Path) -> None:
    lines = ["trial_type,trial_index,rt,response", 'key,0,300,"', "key,1,310,j"]
    doc = one(write(tmp_path / "x.csv", *lines))
    assert column(doc, "trial_index") == ["0", "1"]


def test_convert_returns_nothing_for_other_files(tmp_path: Path) -> None:
    assert convert_behaverse(write(tmp_path / "plain.csv", "id,score", "1,2")) == {}
    assert convert_behaverse(write(tmp_path / "header.csv", "trial_type,trial_index,rt")) == {}
    assert convert_behaverse(write(tmp_path / "notes.txt", "Some notes.")) == {}
    assert convert_behaverse(write(tmp_path / "empty.csv")) == {}
    binary = tmp_path / "naming.edat2"
    binary.write_bytes(bytes(range(256)) * 20)
    assert convert_behaverse(binary) == {}
    with pytest.raises(FileNotFoundError, match="no_such_file"):
        convert_behaverse(tmp_path / "no_such_file.csv")


# -- E-Prime ---------------------------------------------------------------------------


def test_convert_eprime_export() -> None:
    doc = one(DATA / "words-3-1.txt")
    assert doc["Instrument"][0]["instrument_id"] == "words"
    assert column(doc, "agent_id") == ["3", "3"]
    assert column(doc, "response_time") == [0.651, 0.81]  # RTTime - OnsetTime, then RT
    assert column(doc, "block_index") == [1, 2]
    assert column(doc, "stimulus_type") == ["word", "nonword"]
    assert column(doc, "correct") == [True, False]


def test_convert_eprime_leaves_out_block_and_session_frames() -> None:
    doc = one(DATA / "naming-7-1.txt")
    assert column(doc, "stimulus_description") == ["cat.png", "house.png"]
    # the response of the picture, not of the fixation cross; 0 is E-Prime's "no response"
    assert column(doc, "response_time") == [0.532, None]
    assert column(doc, "response_description") == ["1", None]
    assert column(doc, "correct") == [True, False]
    assert column(doc, "session_id") == [2, 2]


def test_convert_eprime_without_a_trial(tmp_path: Path) -> None:
    header = ["*** Header Start ***", "Experiment: naming", "*** Header End ***"]
    frame = ["\t*** LogFrame Start ***", "\tClock: 1", "\t*** LogFrame End ***"]
    assert convert_behaverse(write(tmp_path / "a.txt", *header)) == {}
    assert convert_behaverse(write(tmp_path / "b.txt", *header, "\tLevel: 1", *frame)) == {}
    # a session frame with a response of its own is a trial
    frame.insert(1, "\tRating.RT: 700")
    assert column(
        one(write(tmp_path / "c.txt", *header, "\tLevel: 1", *frame)), "response_time"
    ) == [0.7]


def test_parse_eprime_keeps_every_frame() -> None:
    parsed = bh._bh_parse_eprime(DATA / "naming-7-1.txt")
    assert parsed["header"]["Subject"] == "7"
    assert parsed["levels"] == [3, 3, 2, 1]
    assert [t.get("image") for t in parsed["trials"]] == ["cat.png", "house.png", None, None]


# -- keys and files --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "key"),
    [
        ("BFI-2", "bfi_2"),
        ("x_bfi2", "bfi2"),
        (" Memory (recall) ", "memory_recall"),
        ("色词测验", "色词测验"),
        ("Größe", "größe"),
        ("--", "unknown"),
        ("", "unknown"),
        (None, "unknown"),
        (12, "12"),
    ],
)
def test_instrument_key(name: Any, key: str) -> None:
    assert bh._bh_instrument_key(name) == key


def test_inquisit_data_is_read_and_binary_eprime_is_not() -> None:
    files = ["gen_1_49.iqdat", "naming-264-1.edat2", "run.edat"]
    assert list(data_classify_files(files)) == ["data", "materials", "materials"]


def test_exports() -> None:
    assert {"convert_behaverse", "behaverse_validate", "read_iqx"} <= set(metacheck.__all__)
