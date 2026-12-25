"""Port of tests/testthat/test-repo-file-metadata.R (the parts that do not depend on how
``FAIR_repo``'s variables are described: those are compared with R by parity/cases/rocrate.yaml)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from metacheck.fair.repo_file_metadata import _repo_metadata_addresses, repo_file_metadata
from metacheck.fair.rocrate import _repo_metadata_ddi_terms, _repo_metadata_id

HERE = Path(__file__).resolve().parent


@pytest.fixture(autouse=True)
def _no_llm():
    from metacheck.llm.core import llm_use

    old = llm_use()
    llm_use(False)
    yield
    llm_use(old)


def _crate(path: str) -> dict[str, Any]:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _by_id(graph: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {e["@id"]: e for e in graph}


def test_describes_every_file(tmp_path: Path) -> None:
    from metacheck.papers.io import demofile
    from metacheck.repro.provenance import _sha256_file

    repo = str(demofile("repo"))
    path = repo_file_metadata(repo, str(tmp_path), url="https://example.org/repository", quiet=True)
    assert os.path.basename(path) == "ro-crate-metadata.json"
    crate = _crate(path)
    g = _by_id(crate["@graph"])
    assert g["ro-crate-metadata.json"]["conformsTo"]["@id"] == "https://w3id.org/ro/crate/1.3"
    root = g["./"]
    assert {"@type", "name", "description", "datePublished", "license"} <= set(root)
    assert root["url"] == "https://example.org/repository"
    files = sorted(p.relative_to(repo).as_posix() for p in Path(repo).rglob("*") if p.is_file())
    assert sorted(i for i, e in g.items() if e["@type"] == "File") == files
    assert sorted(e["@id"] for e in root["hasPart"]) == files
    csv = g["data/raw/stroop_raw.csv"]
    assert csv["sha256"] == _sha256_file(os.path.join(repo, "data/raw/stroop_raw.csv"))[0]
    assert csv["encodingFormat"] == "text/csv"
    assert csv["metacheck:dataType"] == "data"
    assert csv["caseQuantity"] == 131
    mine = [
        e
        for e in g.values()
        if e["@type"] == "PropertyValue"
        and e["metacheck:sourceFile"]["@id"] == "data/raw/stroop_raw.csv"
    ]
    assert len(mine) == csv["metacheck:variableCount"]
    assert root["author"] == "unknown"
    assert root["license"] == {"@id": "LICENSE"}
    context = crate["@context"][1]
    used = {k for e in crate["@graph"] for k in e} & set(_repo_metadata_ddi_terms)
    assert used <= set(context)
    assert not (tmp_path / "dataset_description.json").exists()


def test_a_path_with_a_space(tmp_path: Path) -> None:
    g = _by_id(
        _crate(repo_file_metadata(str(HERE / "fixtures/spaces"), str(tmp_path), quiet=True))[
            "@graph"
        ]
    )
    f = g["my%20data/file%20one.csv"]
    assert f["name"] == "file one.csv"
    assert f["caseQuantity"] == 3
    assert f["metacheck:variableCount"] == 2


def test_files_unpacked_from_an_archive(tmp_path: Path) -> None:
    g = _by_id(
        _crate(
            repo_file_metadata(str(HERE / "fixtures/archive_members"), str(tmp_path), quiet=True)
        )["@graph"]
    )
    csv = g[".archive_members/download-1.contents/project/scores.csv"]
    assert csv["caseQuantity"] == 12
    assert csv["metacheck:variableCount"] == 2
    assert csv["metacheck:dataType"] == "data"


def test_with_a_paper(tmp_path: Path) -> None:
    from metacheck.papers.io import demofile
    from tests.rocrate.parity_helpers import rc_paper

    g = _by_id(
        _crate(
            repo_file_metadata(
                str(demofile("repo")), str(tmp_path), paper=rc_paper("authors"), quiet=True
            )
        )["@graph"]
    )
    root = g["./"]
    assert root["name"] == "A test paper"
    assert root["citation"]["@id"] == "https://doi.org/10.1234/abc"
    assert {e["@id"] for e in root["author"]} == {
        "https://orcid.org/0000-0001-2345-6789",
        "#author-2",
    }
    assert g["mailto:ann@x.org"]["contactType"] == "corresponding author"
    with pytest.raises(TypeError):
        repo_file_metadata(str(demofile("repo")), str(tmp_path), paper="not a paper")


def test_the_works_a_paper_cites(tmp_path: Path) -> None:
    from metacheck.papers.io import demofile
    from tests.rocrate.parity_helpers import rc_paper

    g = _by_id(
        _crate(
            repo_file_metadata(
                str(demofile("repo")), str(tmp_path), paper=rc_paper("refs"), quiet=True
            )
        )["@graph"]
    )
    art = g["https://doi.org/10.1234/own"]
    assert {e["@id"] for e in art["citation"]} == {
        "https://doi.org/10.18637/jss.v067.i01",
        "#reference-2",
    }
    lme4 = g["https://doi.org/10.18637/jss.v067.i01"]
    assert lme4["name"] == "Fitting Linear Mixed-Effects Models Using lme4"
    assert lme4["author"] == ["Bates, Douglas", "M\u00e4chler, Martin"]
    assert lme4["metacheck:referenceSource"] == "Crossref"
    assert lme4["pagination"] == "1-48"
    assert g["#reference-2"]["@type"] == "Report"


def test_a_link_to_a_file_that_is_not_there(tmp_path: Path) -> None:
    """The clones that git-annex and DataLad make have links in the place of the data."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "README.md").write_bytes(b"The data.\n")
    (repo / "bold.nii.gz").symlink_to("../.git/annex/objects/bold.nii.gz")
    crate = _crate(repo_file_metadata(str(repo), str(tmp_path / "out"), quiet=True))
    files = _by_id(crate["@graph"])
    assert files["README.md"]["contentSize"] == "10"
    assert not {"contentSize", "sha256"} & set(files["bold.nii.gz"])


def test_a_folder_without_files(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "empty").mkdir(parents=True)
    crate = _crate(repo_file_metadata(str(repo), str(tmp_path / "out"), quiet=True))
    types = [e["@type"] for e in crate["@graph"]]
    assert "File" not in types
    assert "Dataset" in types
    # no variables, so nothing refers to one (U271)
    assert "variableMeasured" not in _by_id(crate["@graph"])["./"]


def test_addresses() -> None:
    bare = {
        "repo_url": ["osf.io/abcde"],
        "file_path": ["data/survey.csv"],
        "file_url": ["https://osf.io/download/f1/"],
    }
    import pandas as pd

    out = _repo_metadata_addresses(["osf.io_abcde/data/survey.csv"], pd.DataFrame(bare))
    assert out["repo"].tolist() == ["https://osf.io/abcde"]
    none = _repo_metadata_addresses(["a.csv"], None, "https://example.org/r")
    assert none["repo"].tolist() == ["https://example.org/r"]
    assert none["file"].isna().all()


def test_repo_metadata_id() -> None:
    assert _repo_metadata_id(["a b/c.csv", "x\\y.csv", "caf\u00e9.csv"]) == [
        "a%20b/c.csv",
        "x/y.csv",
        "caf%C3%A9.csv",
    ]
