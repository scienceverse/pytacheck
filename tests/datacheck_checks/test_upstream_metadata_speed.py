"""Port of metacheck's tests/testthat/test-repo-metadata-speed.R (metacheck 0.5.2).

Not ported: the blocks on `.json_text()`, `.json_strings()` and `.stats_row()`, which check
that metacheck's hand-written JSON and row builders give byte for byte what jsonlite and
data.frame() give (R internals; pytacheck writes JSON with orjson and its own layout,
metacheck.fair.metadata._json_text, checked through the RO-Crate parity cases).
"""

from __future__ import annotations

import datetime as dt
import json
import warnings
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

import metacheck as pc
from metacheck.datacheck._checks_facets import _parse_frac
from metacheck.datacheck._checks_format import _text_holds_json
from parity.canonical import canonical


def test_the_ro_crate_is_valid_json_that_reads_back_the_same(tmp_path: Path) -> None:
    path = pc.repo_file_metadata(pc.demofile("repo"), tmp_path, quiet=True)
    text = Path(path).read_text(encoding="utf-8")
    crate = json.loads(text)
    assert json.loads(json.dumps(crate)) == crate


def test_text_holds_json_finds_json_saved_as_delimited_text(tmp_path: Path) -> None:
    def write(name: str, text: str, bom: bool = False) -> Path:
        p = tmp_path / name
        p.write_bytes((b"\xef\xbb\xbf" if bom else b"") + text.encode())
        return p

    paths = [
        write("jspsych.txt", '[{"rt":512,"stimulus":"a","trial_type":"html-keyboard-response"}]'),
        write("object.csv", '  {"data": [1, 2, 3]}'),
        write("bom.txt", '\n[ { "a": 1 } ]', bom=True),
        write("table.csv", "id,rt,cond\n1,512,a\n2,430,b\n"),
        write("brace.txt", "{not json} a b c\n1 2 3\n"),
        write("array.tsv", "[1, 2, 3]"),
        write("real.json", '[{"a": 1}]'),
        tmp_path / "gone.txt",
    ]
    assert list(_text_holds_json([str(p) for p in paths])) == [
        True, True, True, False, False, False, False, False,
    ]  # fmt: skip
    assert list(_text_holds_json([])) == []


def _run(paper: object, path: Path | str, **args: object) -> Any:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return pc.module_run(paper, "data_check", local_path=str(path), local_only=True, **args)


def test_data_check_lists_json_saved_as_txt_without_columns_from_it(tmp_path: Path) -> None:
    trials = [{"rt": i, "stimulus": f"s{i}", "key": "f"} for i in range(1, 301)]
    (tmp_path / "sub01.txt").write_text(json.dumps(trials, separators=(",", ":")) + "\n")
    pd.DataFrame({"id": range(1, 6), "rt": [500, 512, 430, 610, 588]}).to_csv(
        tmp_path / "data.csv", index=False
    )
    mo = _run(pc.test_paper("x"), tmp_path)
    sources = [str(s) for s in mo["table"]["source_file"]]
    assert not any("sub01.txt" in s for s in sources)
    assert "data.csv" in {Path(s).name for s in sources}
    assert "sub01.txt" in {Path(str(s)).name for s in mo["structure"]["file_location"]}


def test_data_check_describe_only_describes_as_the_full_run_does() -> None:
    repo = pc.demofile("repo")
    paper = pc.test_paper("x")
    full = _run(paper, repo)
    only = _run(paper, repo, describe_only=True)
    for key in ("table", "structure", "previews", "doc_sheets"):
        assert canonical(only.get(key)) == canonical(full.get(key)), key
    assert only["traffic_light"] == "na"
    assert not only["report"]
    assert list(only["summary_table"]["column_n"]) == list(full["summary_table"]["column_n"])


FMTS = ["%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%d/%m/%Y %H:%M"]


def test_parse_frac_reads_a_long_column_from_a_spread_of_its_values() -> None:
    t0 = dt.datetime(2015, 1, 1)
    ts = [(t0 + dt.timedelta(seconds=360 * i)).strftime("%Y-%m-%d %H:%M:%S") for i in range(50000)]
    assert _parse_frac(ts, FMTS) == 1
    assert _parse_frac(pd.Series(ts, dtype="category"), FMTS) == 1
    assert _parse_frac([f"answer {i}" for i in range(1, 50001)], FMTS) == 0
    # half time stamps and half text, in two blocks: the spread of values sees both
    half = ts[:20000] + [f"note {i}" for i in range(1, 20001)]
    assert _parse_frac(half, FMTS) == pytest.approx(0.5, abs=0.01)
    # weighed by how often each value occurs
    assert _parse_frac(["2020-01-01 10:00:00"] * 9 + ["x"], FMTS) == pytest.approx(0.9)
    # up to _PARSE_FRAC_SAMPLE distinct values: every value is read
    few = ts[:600] + [f"note {i}" for i in range(1, 401)]
    assert _parse_frac(few, FMTS) == pytest.approx(0.6)
    assert _parse_frac([None, "", "2020-01-01 10:00:00"], FMTS) == 1
    assert _parse_frac([None, ""], FMTS) == 0
    assert _parse_frac(list(range(1, 11)), FMTS) == 0
