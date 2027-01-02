"""Tests for package acquisition provenance and incomplete coverage reporting."""

from __future__ import annotations

import hashlib
import zipfile
from pathlib import Path
from typing import Any

import pytest

from metacheck.datapackage import (
    AcquisitionProvenance,
    FetchedArchive,
    RepositoryLink,
    check_package,
    open_link,
    open_package,
)
from metacheck.datapackage.files import acquisition_report_block, check_files, files_report

SAMPLE = {
    "README.md": "# Study\n\nContact: a@example.org\n\nFiles: data/survey.csv, code/run.R\n",
    "data/survey.csv": "id,value\n1,10\n2,20\n",
    "code/run.R": "x <- read.csv('data/survey.csv')\n",
}


def _make_folder(tmp_path: Path) -> Path:
    root = tmp_path / "pkg"
    for rel, text in SAMPLE.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")  # as in the zip, also on Windows
    return root


def _make_zip(tmp_path: Path, name: str = "pkg.zip", *, wrapper: str = "pkg") -> Path:
    path = tmp_path / name
    with zipfile.ZipFile(path, "w") as zf:
        for rel, text in SAMPLE.items():
            zf.writestr(f"{wrapper}/{rel}" if wrapper else rel, text)
    return path


def test_identical_normalized_contents_match_manifest_and_findings_across_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _make_folder(tmp_path)
    archive = _make_zip(tmp_path, "local.zip", wrapper="study-wrapper")
    remote_zip = _make_zip(tmp_path, "remote.zip", wrapper="owner-repo-abc123")

    def fake_fetch(link: RepositoryLink, dest: Path, **_kwargs: Any) -> FetchedArchive:
        target = dest / "repo.zip"
        target.write_bytes(remote_zip.read_bytes())
        return FetchedArchive(
            path=target,
            link=link,
            size=target.stat().st_size,
            ref="main",
            requested_ref="v1.0",
        )

    monkeypatch.setattr("metacheck.datapackage._remote.fetch_archive_info", fake_fetch)

    with open_package(folder) as p_dir:
        prov_dir = p_dir.provenance()
        f_dir, c_dir = check_files(p_dir)

    with open_package(archive) as p_zip:
        prov_zip = p_zip.provenance()
        f_zip, c_zip = check_files(p_zip)

    with open_link("https://github.com/owner/repo/tree/v1.0") as p_rem:
        prov_rem = p_rem.provenance()
        f_rem, c_rem = check_files(p_rem)

    assert prov_dir.source_kind == "folder"
    assert prov_zip.source_kind == "archive"
    assert prov_rem.source_kind == "remote"
    assert prov_rem.repository_kind == "github"
    assert prov_rem.requested_ref == "v1.0"
    assert prov_rem.resolved_ref == "main"
    assert prov_zip.archive_sha256 == hashlib.sha256(archive.read_bytes()).hexdigest()
    assert prov_rem.archive_sha256 == hashlib.sha256(remote_zip.read_bytes()).hexdigest()
    assert prov_dir.wrapper == ""
    assert prov_zip.wrapper == "study-wrapper"
    assert prov_rem.wrapper == "owner-repo-abc123"

    # Normalized manifests and substantive findings are identical across all three acquisition modes
    assert prov_dir.manifest_files == prov_zip.manifest_files == prov_rem.manifest_files == 3
    assert prov_dir.manifest_sha256 == prov_zip.manifest_sha256 == prov_rem.manifest_sha256
    assert c_dir.to_dict("records") == c_zip.to_dict("records") == c_rem.to_dict("records")
    assert f_dir.to_dict("records") == f_zip.to_dict("records") == f_rem.to_dict("records")


def test_skipped_archive_members_and_truncated_remote_mark_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = tmp_path / "partial.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("README.md", "# Study\n")
        zf.writestr("../escape.txt", "bad")

    with open_package(archive) as pkg:
        prov = pkg.provenance()
        assert prov.incomplete is True
        assert prov.skipped_members == ("../escape.txt",)
        findings, checklist = check_files(pkg)
        blocks = files_report(pkg, findings, checklist)
        rendered = "\n".join(str(b) for b in blocks)
        assert "Incomplete package coverage" in rendered
        assert "../escape.txt" in rendered

    def fake_truncated_fetch(link: RepositoryLink, dest: Path, **_kwargs: Any) -> FetchedArchive:
        target = dest / "zenodo.zip"
        with zipfile.ZipFile(target, "w") as zf:
            zf.writestr("a.csv", "x\n1\n")
        return FetchedArchive(
            path=target,
            link=link,
            size=target.stat().st_size,
            truncated_files=50,
            declared_files=120,
            fetched_files=50,
            skipped_remote=("external-link.csv",),
        )

    monkeypatch.setattr("metacheck.datapackage._remote.fetch_archive_info", fake_truncated_fetch)
    with open_link("https://zenodo.org/records/12345") as pkg:
        prov = pkg.provenance()
        assert isinstance(prov, AcquisitionProvenance)
        assert prov.incomplete is True
        assert prov.truncated_files == 50
        assert prov.declared_files == 120
        assert prov.fetched_files == 50
        assert prov.skipped_remote == ("external-link.csv",)
        lines = "\n".join(prov.summary_lines())
        assert "50 of 120" in lines
        assert "external-link.csv" in lines
        assert acquisition_report_block(pkg)


def test_acquisition_report_block_always_mode_and_run_record_remote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = _make_zip(tmp_path)

    def fake_fetch(link: RepositoryLink, dest: Path, **_kwargs: Any) -> FetchedArchive:
        target = dest / "repo.zip"
        target.write_bytes(archive.read_bytes())
        return FetchedArchive(
            path=target,
            link=link,
            size=target.stat().st_size,
            ref="main",
            requested_ref=None,
        )

    monkeypatch.setattr("metacheck.datapackage._remote.fetch_archive_info", fake_fetch)

    with open_package(archive) as pkg:
        assert acquisition_report_block(pkg) == []
        blocks = acquisition_report_block(pkg, always=True)
        assert "Package source and coverage" in "\n".join(str(b) for b in blocks)

    chain = check_package(
        "https://github.com/owner/repo",
        modules=["datapackage::package_files"],
        credentials=False,
    )
    assert chain.run_record is not None
    acq = chain.run_record.package["acquisition"]
    assert acq["source_kind"] == "remote"
    assert acq["repository_kind"] == "github"
    assert acq["resolved_ref"] == "main"
    assert acq["incomplete"] is False


def test_provenance_escapes_html_markdown_and_surrogates_and_avoids_digest_collisions(
    tmp_path: Path,
) -> None:
    import io
    import tarfile

    import pandas as pd

    from metacheck.datapackage._open import OpenedPackage, _manifest_digest
    from metacheck.provenance import RunRecord
    from metacheck.report.render import markdown_to_html

    # 1. HTML tags and Markdown headings in skipped members cannot inject markup.
    pkg = OpenedPackage(
        source="sim",
        root=tmp_path,
        archive=True,
        skipped=("../<b>data</b>", "item\n\n## next heading", "../bad\udcfe.txt"),
    )
    rendered = markdown_to_html(str(acquisition_report_block(pkg)[0]))
    assert "<b>data</b>" not in rendered
    assert "<h2" not in rendered

    # 2. Lone surrogates serialize cleanly to UTF-8 JSON inside RunRecord.
    rec = RunRecord(
        created="2026-12-14T00:00:00Z",
        version="0.4.0",
        r_reference={},
        python="3.14",
        platform="linux",
        package={"acquisition": pkg.provenance().as_dict()},
    )
    assert rec.to_json().encode("utf-8")

    # 3. Manifest digest does not collide when filenames contain tabs/newlines.
    df1 = pd.DataFrame(
        {"rel": ["a", "b"], "size": [1, 2], "link": [False, False], "in_base": [True, True]}
    )
    df2 = pd.DataFrame({"rel": ["a\t1\t0\nb"], "size": [2], "link": [False], "in_base": [True]})
    assert _manifest_digest(df1)[1] != _manifest_digest(df2)[1]

    # 4. Benign tar root "./" directory entry is not recorded as an incomplete skipped member.
    tar_path = tmp_path / "rootdot.tar"
    with tarfile.open(tar_path, "w") as tf:
        root_dir = tarfile.TarInfo("./")
        root_dir.type = tarfile.DIRTYPE
        tf.addfile(root_dir)
        finfo = tarfile.TarInfo("./README.md")
        data = b"# Study\n"
        finfo.size = len(data)
        tf.addfile(finfo, io.BytesIO(data))
    with open_package(tar_path) as opened:
        prov = opened.provenance()
        assert prov.skipped_members == ()
        assert prov.incomplete is False
