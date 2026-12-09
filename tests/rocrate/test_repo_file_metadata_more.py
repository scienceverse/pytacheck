"""More of tests/testthat/test-repo-file-metadata.R (metacheck 0.5.2): the description written
beside a compact archive, the list of contents (#763), the fields left for the authors and a
paper without a DOI."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

from metacheck.archives.archive_pack import repo_archive_pack, repo_archive_unpack
from metacheck.fair.repo_file_metadata import repo_file_metadata
from metacheck.fair.rocrate import _repo_metadata_ddi_terms

PNG = bytes([0x89, 0x50, 0x4E, 0x47, *range(1, 41)])


@pytest.fixture(autouse=True)
def _no_llm():
    from metacheck.llm.core import llm_use

    old = llm_use()
    llm_use(False)
    yield
    llm_use(old)


def _graph(path: str | Path) -> dict[str, dict[str, Any]]:
    with open(path, encoding="utf-8") as fh:
        return {e["@id"]: e for e in json.load(fh)["@graph"]}


def _ids(x: Any) -> list[str]:
    """Every @id referred to anywhere inside *x*."""
    out: list[str] = []
    if isinstance(x, dict):
        for k, v in x.items():
            if k == "@id" and isinstance(v, str):
                out.append(v)
            else:
                out += _ids(v)
    elif isinstance(x, list):
        for v in x:
            out += _ids(v)
    return out


def test_repo_archive_pack_writes_the_description(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "values.csv").write_text("a,b\n" + "".join(f"{i},{i / 7:.4f}\n" for i in range(1, 21)))
    (repo / "figure.png").write_bytes(PNG)
    with zipfile.ZipFile(repo / "code.zip", "w") as zf:
        zf.writestr("analysis.R", "x <- 1\n")
    arc = tmp_path / "archive"
    x = repo_archive_pack(repo, arc, metadata=True, compression="xz", quiet=True)
    assert (arc / "ro-crate-metadata.json").exists()
    g = _graph(arc / "ro-crate-metadata.json")
    assert g["values.csv"]["metacheck:stored"] is True
    assert g["figure.png"]["metacheck:stored"] is False
    assert g["figure.png"]["metacheck:notStoredReason"] == "image, sound or video"
    # the file inside the downloaded archive is described too
    member = g["code.zip.contents/analysis.R"]
    assert member["metacheck:stored"] is True
    assert member["sha256"] == x.loc[x["path"] == "code.zip.contents/analysis.R", "sha256"].iloc[0]
    # the archive still restores, with the description beside it
    res = repo_archive_unpack(arc, tmp_path / "back", quiet=True)
    assert res["restored"].all()


def test_the_list_of_contents_is_used_and_its_hashes_reused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import metacheck.repro.provenance as prov

    repo = tmp_path / "repo"
    (repo / "node_modules" / "pkg").mkdir(parents=True)
    (repo / "values.csv").write_text("a\n1\n2\n3\n4\n5\n")
    (repo / "figure.png").write_bytes(PNG)
    (repo / "node_modules" / "pkg" / "package.json").write_text("{}\n")
    ct = repo_archive_pack(repo, tmp_path / "archive", metadata=False, compression="xz", quiet=True)
    assert not ct.loc[ct["path"] == "node_modules/pkg/package.json", "keep"].iloc[0]
    # the stored file's hash comes from the list, the picture is hashed, the installed
    # software is not
    hashed: list[str] = []

    def counting(paths: list[str]) -> list[str]:
        hashed.extend(paths)
        return ["0"] * len(paths)

    monkeypatch.setattr(prov, "_sha256_file", counting)
    out = tmp_path / "out"
    repo_file_metadata(str(repo), str(out), contents=ct)
    assert "checks on the folder" in capsys.readouterr().err
    assert [Path(p).name for p in hashed] == ["figure.png"]
    g = _graph(out / "ro-crate-metadata.json")
    assert g["values.csv"]["sha256"] == ct.loc[ct["path"] == "values.csv", "sha256"].iloc[0]
    soft = g["node_modules/pkg/package.json"]
    assert "sha256" not in soft
    assert soft["metacheck:stored"] is False
    assert "installed software" in soft["metacheck:notStoredReason"]


def test_without_a_paper_the_fields_for_the_authors(tmp_path: Path) -> None:
    from metacheck.fair.rocrate import _rocrate_study_terms
    from metacheck.papers.io import demofile

    path = repo_file_metadata(str(demofile("repo")), str(tmp_path), quiet=True)
    with open(path, encoding="utf-8") as fh:
        crate = json.load(fh)
    g = {e["@id"]: e for e in crate["@graph"]}
    root = g["./"]
    assert root["author"] == "unknown"
    # the repository's LICENSE file, as FAIR_repo() gives it
    assert root["license"]["@id"] == "LICENSE"
    assert {e["@id"] for e in root["about"]} == {
        "#study-design",
        "#lifecycle-collection",
        "#lifecycle-processing",
    }
    assert g["#lifecycle-collection"]["obtainedDate"] == ["unknown"]
    assert g["#lifecycle-processing"]["description"] == "unknown"
    assert g["#study-design"]["dataCollectionMethodology"] == ["unknown"]
    # every term used is declared, and every @id referred to is described
    context = crate["@context"][1]
    names = {k for e in crate["@graph"] for k in e}
    used = names & (set(_repo_metadata_ddi_terms) | set(_rocrate_study_terms))
    assert used <= set(context)
    assert set(_ids(crate["@graph"])) - set(g) == {"https://w3id.org/ro/crate/1.3"}
    assert not (tmp_path / "dataset_description.json").exists()


def test_a_paper_with_references_but_no_doi_is_the_entity_paper(tmp_path: Path) -> None:
    from metacheck.papers.io import demofile
    from tests.rocrate.parity_helpers import rc_paper

    path = repo_file_metadata(
        str(demofile("repo")), str(tmp_path), paper=rc_paper("refs_nodoi"), quiet=True
    )
    g = _graph(path)
    assert g["./"]["citation"]["@id"] == "#paper"
    assert len(g["#paper"]["citation"]) == 3
