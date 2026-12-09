"""tests/testthat/test-repo-file-metadata.R and test-repo-archive.R (metacheck 0.5.2.26): the
sheets of a spreadsheet (#789), psychds = TRUE, FAIR_repo()'s cited works, and the gzip form of
a file named NA (#777).

The psychds test needs lane L10's port of 0.5.2's FAIR_repo helpers
(``_FAIR_repo_variable_measured``, which writes metacheck:levelEvidence, and
``_FAIR_repo_merge_description``); it is xfail until those are in metacheck.fair.metadata."""

from __future__ import annotations

import inspect
import json
import shutil
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from metacheck.fair.repo_file_metadata import repo_file_metadata


def _vm_ported() -> bool:
    from metacheck.fair import metadata

    return "levelEvidence" in inspect.getsource(metadata._FAIR_repo_variable_measured)


def _merge_ported() -> bool:
    from metacheck.fair import metadata

    return hasattr(metadata, "_FAIR_repo_merge_description")


@pytest.fixture(autouse=True)
def _no_llm():
    from metacheck.llm.core import llm_use

    old = llm_use()
    llm_use(False)
    yield
    llm_use(old)


def _graph(path: str | Path) -> list[dict[str, Any]]:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)["@graph"]


def _types(e: dict[str, Any]) -> str:
    t = e.get("@type")
    return "+".join(t) if isinstance(t, list) else str(t)


def test_the_variables_of_sheets_link_to_their_spreadsheet(tmp_path: Path) -> None:
    """#789: every variable links to a file of the crate, with its sheet; the file counts them."""
    pytest.importorskip("openpyxl")
    repo = tmp_path / "repo"
    (repo / "data").mkdir(parents=True)
    with pd.ExcelWriter(repo / "data" / "scores.xlsx") as w:
        pd.DataFrame({"id": [1, 2, 3], "score": [4.0, 5.0, 6.0]}).to_excel(
            w, sheet_name="young", index=False
        )
        pd.DataFrame({"id": [4, 5, 6, 7], "score": [17.0, 18.0, 19.0, 20.0]}).to_excel(
            w, sheet_name="old", index=False
        )
    pd.DataFrame({"rt": [500, 510]}).to_excel(repo / "data" / "one.xlsx", index=False)
    out = tmp_path / "out"
    out.mkdir()
    graph = _graph(repo_file_metadata(str(repo), str(out), quiet=True))
    ids = [e["@id"] for e in graph]
    by_id = dict(zip(ids, graph, strict=True))
    variables = [e for e in graph if _types(e) == "PropertyValue"]
    src = [(v.get("metacheck:sourceFile") or {}).get("@id") for v in variables]
    sheet = [v.get("metacheck:sheet") for v in variables]
    name = [v["name"] for v in variables]

    assert all(s in ids for s in src)
    mine = [s == "data/scores.xlsx" for s in src]
    assert sorted(f"{sh} {n}" for sh, n, m in zip(sheet, name, mine, strict=True) if m) == [
        "old id",
        "old score",
        "young id",
        "young score",
    ]
    file = by_id["data/scores.xlsx"]
    assert file["metacheck:variableCount"] == 4
    assert {e["@id"] for e in file["metacheck:variables"]} == {
        v["@id"] for v, m in zip(variables, mine, strict=True) if m
    }
    # the sheets have their own number of rows, so the file has none
    assert "caseQuantity" not in file
    ex = {
        (sh, n): v.get("metacheck:sampleValues") or ""
        for v, sh, n, m in zip(variables, sheet, name, mine, strict=True)
        if m
    }
    assert "17" in ex[("old", "score")]
    assert "17" not in ex[("young", "score")]

    one = by_id["data/one.xlsx"]
    assert one["metacheck:variableCount"] == 1
    assert one["caseQuantity"] == 2
    assert [sh for sh, s in zip(sheet, src, strict=True) if s == "data/one.xlsx"] == [None]


@pytest.mark.xfail(
    not (_vm_ported() and _merge_ported()),
    reason="0.5.2's _FAIR_repo_variable_measured / _FAIR_repo_merge_description (lane L10) "
    "not ported yet",
)
def test_psychds_writes_the_variables_with_psychds_names(tmp_path: Path) -> None:
    from metacheck.papers.io import demofile

    out = tmp_path / "out"
    out.mkdir()
    graph = _graph(repo_file_metadata(str(demofile("repo")), str(out), psychds=True, quiet=True))
    with open(out / "dataset_description.json", encoding="utf-8") as fh:
        desc = json.load(fh)
    import re

    assert re.match(r"^https://schema.org/?$", desc["@context"])
    variables = [e for e in graph if e.get("@type") == "PropertyValue"]
    assert len(desc["variableMeasured"]) == len(variables)
    assert {v["name"] for v in desc["variableMeasured"]} == {v["name"] for v in variables}
    # the demo repository's own dataset_description.json is completed: its authors' text is
    # kept, first, and the variables it did not list are added
    with open(Path(demofile("repo")) / "dataset_description.json", encoding="utf-8") as fh:
        own = json.load(fh)
    assert desc["name"] == own["name"]
    assert desc["creator"] == own["creator"]
    first = desc["variableMeasured"][: len(own["variableMeasured"])]
    assert [{k: v[k] for k in o} for v, o in zip(first, own["variableMeasured"], strict=True)] == (
        own["variableMeasured"]
    )
    assert desc["@context"] == own["@context"]
    assert all("metacheck:measurementLevel" in v for v in first)
    # schema.org's names and metacheck's, not DDI's
    keys = {k for v in desc["variableMeasured"] for k in v}
    assert not keys & {"classificationLevel", "summaryStatistic", "codeList", "concept"}
    assert "metacheck:measurementLevel" in keys
    assert all(
        v["metacheck:sourceFile"] in ("data/raw/stroop_raw.csv", "data/stroop_data.csv")
        for v in desc["variableMeasured"]
    )


def test_fair_repo_writes_the_cited_works_as_repo_file_metadata(tmp_path: Path) -> None:
    from metacheck.fair.repo import FAIR_repo
    from metacheck.papers.io import demofile
    from tests.rocrate.parity_helpers import rc_paper

    out = tmp_path / "out"
    FAIR_repo(str(demofile("repo")), output_dir=str(out), paper=rc_paper("refs"))
    by_id = {e["@id"]: e for e in _graph(out / "ro-crate-metadata.json")}
    assert {e["@id"] for e in by_id["https://doi.org/10.1234/own"]["citation"]} == {
        "https://doi.org/10.18637/jss.v067.i01",
        "#reference-2",
    }
    lme4 = by_id["https://doi.org/10.18637/jss.v067.i01"]
    assert lme4["metacheck:referenceSource"] == "Crossref"


def test_gzip_form_keeps_its_content_hash_and_a_file_named_na_its_name(tmp_path: Path) -> None:
    """#777. The last part of the R test (no SHA-256 backend stops the packing) has no
    counterpart: Python always has hashlib (D171)."""
    import re

    from metacheck.archives.archive_pack import (
        _archive_read_contents,
        repo_archive_pack,
        repo_archive_unpack,
    )

    rds = Path(__file__).resolve().parent / "fixtures" / "archive_repo" / "data" / "mtcars.rds"
    repo = tmp_path / "repo"
    repo.mkdir()
    shutil.copy(rds, repo / "NA")  # saveRDS(): a gzip file R wrote
    (repo / "a.csv").write_text("x\n")
    arc = tmp_path / "archive"
    x = repo_archive_pack(str(repo), str(arc), quiet=True)
    row = x[x["path"] == "NA"].iloc[0]
    assert row["form"] == "gzip"
    assert re.fullmatch(r"[0-9a-f]{64}", row["content_sha256"])
    back = _archive_read_contents(str(arc))
    assert set(back["path"]) == {"NA", "a.csv"}
    assert pd.isna(back.loc[back["path"] == "a.csv", "gz_header"].iloc[0])
    dest = tmp_path / "dest"
    dest.mkdir()
    res = repo_archive_unpack(str(arc), str(dest), quiet=True)
    assert all(res["identical"])
    assert bool(res.loc[res["path"] == "NA", "content_identical"].iloc[0])
    assert (dest / "NA").read_bytes() == rds.read_bytes()
