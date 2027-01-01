"""Tests for RO-Crate parts, ``results=``, ``downloads``, ``failed``, ``name=``,
nested ``.archive_members``, Windows-safe ``.osd`` paths, ``dateModified``, and
lossless ``$paper`` / ``$osd`` JSON serialization.

Port of the 0.6.1.2 additions in ``tests/testthat/test-repo-file-metadata.R``.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

import metacheck as mc
from metacheck import __version__
from metacheck.fair.repo_file_metadata import (
    _repo_metadata_addresses,
    _repo_metadata_downloads,
    _repo_metadata_from_results,
    _repo_metadata_roots,
    repo_file_metadata,
)
from metacheck.fair.rocrate import _rocrate_scales
from metacheck.fair.rocrate_parts import (
    _rocrate_part,
    _rocrate_part_set,
    _rocrate_parts_info,
    _rocrate_parts_new,
    _rocrate_parts_read,
    _rocrate_parts_save,
)
from metacheck.modules._codebook import OsdDefinition
from metacheck.papers.io import demofile
from metacheck.papers.io import test_paper as make_paper
from metacheck.report.report import report_module_run
from metacheck.repro.tables import _decode, _encode
from metacheck.utils import local_options


def _crate_untimed(crate: dict[str, Any]) -> dict[str, Any]:
    out = json.loads(json.dumps(crate))
    for entity in out.get("@graph", []):
        if entity.get("@id") == "./":
            entity.pop("dateModified", None)
    return out


def _root_of(path: str | Path) -> dict[str, Any]:
    graph = json.loads(Path(path).read_text(encoding="utf-8"))["@graph"]
    return next(e for e in graph if e.get("@id") == "./")


def test_tables_lossless_paper_and_osd_round_trip() -> None:
    """repro/tables.py preserves Paper and OsdDefinition (including attrs) without pickle."""
    p = make_paper(["Participants completed the SWLS."])
    p.info["title"] = pd.Series(["Test Title"], dtype="string")
    p.extra["note"] = "kept"

    osd = OsdDefinition(
        osd_version="1.1.0",
        definition={"scale_info": {"name": "SWLS", "code": "swls"}, "items": []},
        translations={"default": {}},
    )
    osd.attrs["code"] = "swls"
    osd.attrs["orphan_total"] = False
    osd.attrs["occasion"] = "W1"

    encoded = _encode({"paper": p, "osd": osd})
    raw_json = json.dumps(encoded)
    assert "$paper" in raw_json and "$osd" in raw_json
    decoded = _decode(json.loads(raw_json))

    p2 = decoded["paper"]
    assert p2.paper_id == p.paper_id
    assert p2.title == "Test Title"
    assert p2.extra["note"] == "kept"
    pd.testing.assert_frame_equal(p2.text, p.text)

    osd2 = decoded["osd"]
    assert isinstance(osd2, OsdDefinition)
    assert dict(osd2) == dict(osd)
    assert osd2.attrs == osd.attrs


def test_nested_archive_members_in_paper_downloads_are_described(tmp_path: Path) -> None:
    full = tmp_path / "dl"
    inside = (
        full
        / "doi.org_10.5281_zenodo.1"
        / ".archive_members"
        / "zenodo.org_files_all.zip.contents"
        / "data"
    )
    inside.mkdir(parents=True)
    pd.DataFrame({"id": list(range(1, 13)), "score": [*range(1, 12), np.nan]}).to_csv(
        inside / "scores.csv", index=False
    )
    osf = full / "osf.io_abcde"
    osf.mkdir()
    pd.DataFrame({"age": list(range(20, 30))}).to_csv(osf / "ages.csv", index=False)

    assert _repo_metadata_roots(str(full)) == [
        "",
        "doi.org_10.5281_zenodo.1/.archive_members/zenodo.org_files_all.zip.contents",
    ]
    assert _repo_metadata_roots(str(osf)) == [""]

    out = tmp_path / "out"
    crate_path = repo_file_metadata(full, out, quiet=True)
    root = _root_of(crate_path)
    assert re.match(
        r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$", root["dateModified"]
    )

    graph = json.loads(Path(crate_path).read_text(encoding="utf-8"))["@graph"]
    by_id = {e["@id"]: e for e in graph}
    csv = by_id[
        "doi.org_10.5281_zenodo.1/.archive_members/zenodo.org_files_all.zip.contents/data/scores.csv"
    ]
    assert csv["caseQuantity"] == 12
    assert csv["metacheck:variableCount"] == 2
    vars_ = [e for e in graph if e.get("@type") == "PropertyValue"]
    assert {v["name"] for v in vars_} == {"id", "score", "age"}


def test_osd_paths_avoid_windows_reserved_and_case_clashes() -> None:
    def rec(code: str, items: list[str]) -> dict[str, Any]:
        return {
            "osd_version": "1.1.0",
            "definition": {
                "scale_info": {"name": code, "code": code},
                "items": [{"id": i} for i in items],
            },
        }

    vars_: dict[str, Any] = {"entities": [], "ids": [], "file": []}
    scales = [
        {"file": "a.csv", "items": ["x1", "x2"], ".osd": rec("CON", ["x1", "x2"])},
        {"file": "b.csv", "items": ["y1", "y2"], ".osd": rec("com1", ["y1", "y2"])},
        {"file": "c.csv", "items": ["z1", "z2"], ".osd": rec("Anx", ["z1", "z2"])},
        {"file": "d.csv", "items": ["w1", "w2"], ".osd": rec("ANX", ["w1", "w2"])},
    ]
    got = _rocrate_scales(scales, {}, vars_, taken="openscales/anx/ANX.osd")
    assert list(got["osd_files"]) == [
        "openscales/CON_/CON_.osd",
        "openscales/com1_/com1_.osd",
        "openscales/Anx-2/Anx-2.osd",
        "openscales/ANX-3/ANX-3.osd",
    ]
    # a code that only begins with a reserved name is left alone
    got2 = _rocrate_scales(
        [{"file": "a.csv", "items": ["x1", "x2"], ".osd": rec("console", ["x1", "x2"])}],
        {},
        vars_,
    )
    assert list(got2["osd_files"]) == ["openscales/console/console.osd"]


def test_rocrate_parts_crud_and_persistence(tmp_path: Path) -> None:
    p = _rocrate_parts_new("a repository")
    assert p["name"] == "a repository"
    assert len(_rocrate_parts_info(p)) == 0
    assert _rocrate_part(p, "files") is None

    p = _rocrate_part_set(p, "files", pd.DataFrame({"path": ["a.csv"]}))
    p = _rocrate_part_set(p, "something new", [1, "two"])
    assert _rocrate_part(p, "files")["path"].tolist() == ["a.csv"]
    info = _rocrate_parts_info(p)
    assert info["part"].tolist() == ["files", "something new"]
    assert re.match(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T", info["made"].iat[0])

    path = tmp_path / "sub" / "parts.json"
    _rocrate_parts_save(p, path)
    loaded = _rocrate_parts_read(path)
    assert loaded is not None
    assert _rocrate_part(loaded, "files")["path"].tolist() == ["a.csv"]
    assert _rocrate_part(loaded, "something new") == [1, "two"]
    assert not (tmp_path / "sub" / "parts.json.tmp").exists()

    p = _rocrate_part_set(p, "files", None)
    assert _rocrate_parts_info(p)["part"].tolist() == ["something new"]
    _rocrate_parts_save(p, path)
    loaded2 = _rocrate_parts_read(path)
    assert loaded2 is not None and _rocrate_part(loaded2, "files") is None

    assert _rocrate_parts_read(None) is None
    assert _rocrate_parts_read(tmp_path / "none.json") is None
    bad = tmp_path / "bad.json"
    bad.write_text("[1, 2, 3]", encoding="utf-8")
    assert _rocrate_parts_read(bad) is None


def test_rocrate_parts_save_atomic_concurrent_and_cleans_up_on_replace_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Concurrent saves must use unique temp files, and replace failures must leave target intact."""
    import concurrent.futures
    import os

    target = tmp_path / "parts.json"
    initial = _rocrate_part_set(_rocrate_parts_new("init"), "v", 0)
    _rocrate_parts_save(initial, target)

    def writer(i: int) -> None:
        p = _rocrate_part_set(_rocrate_parts_new(f"w{i}"), "v", i)
        _rocrate_parts_save(p, target)

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        futs = [pool.submit(writer, i) for i in range(24)]
        for f in futs:
            f.result()

    # Final file is valid JSON and no temp files remain
    final = _rocrate_parts_read(target)
    assert final is not None
    assert isinstance(_rocrate_part(final, "v"), int)
    assert [p.name for p in tmp_path.iterdir()] == ["parts.json"]

    # Replace error raises rather than non-atomically overwriting target, and cleans up temp file
    before = target.read_text(encoding="utf-8")

    def fail_replace(_src: Any, _dst: Any) -> None:
        raise OSError("simulated replace failure")

    monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(OSError, match="simulated replace failure"):
        _rocrate_parts_save(_rocrate_part_set(_rocrate_parts_new("bad"), "v", 999), target)
    assert target.read_text(encoding="utf-8") == before
    assert [p.name for p in tmp_path.iterdir()] == ["parts.json"]


def test_repo_file_metadata_parts_round_trip_and_unknown_part_kept(tmp_path: Path) -> None:
    repo = demofile("repo")
    out = tmp_path / "out1"
    parts = tmp_path / "kept" / "crate-parts.json"
    p = make_paper(["x"])
    p.info["title"] = pd.Series(["A test paper"], dtype="string")
    first_path = repo_file_metadata(
        repo, out, paper=p, parts=parts, quiet=True, url="https://example.org/repository"
    )
    first = json.loads(Path(first_path).read_text(encoding="utf-8"))
    assert parts.is_file()
    info = _rocrate_parts_info(_rocrate_parts_read(parts))
    assert {"repo_check", "data_check", "codebook_check", "files", "url", "paper"} <= set(
        info["part"].tolist()
    )
    assert set(info["metacheck"].tolist()) == {str(__version__)}

    # Rewrite from parts alone (checks=False, no repo_dir)
    out2 = tmp_path / "out2"
    second_path = repo_file_metadata(output_dir=out2, parts=parts, checks=False, quiet=True)
    second = json.loads(Path(second_path).read_text(encoding="utf-8"))
    assert _crate_untimed(second) == _crate_untimed(first)

    # Replace paper when rewriting from parts
    p2 = make_paper(["x"])
    p2.info["title"] = pd.Series(["Another title"], dtype="string")
    third_path = repo_file_metadata(
        output_dir=out2, parts=parts, checks=False, paper=p2, quiet=True
    )
    root_third = _root_of(third_path)
    root_first = _root_of(first_path)
    assert root_third["name"] == "Another title"
    assert root_third["hasPart"] == root_first["hasPart"]
    assert root_third["variableMeasured"] == root_first["variableMeasured"]
    assert root_third["url"] == "https://example.org/repository"
    assert _rocrate_part(_rocrate_parts_read(parts), "paper").title == "Another title"

    # Unknown part preserved across checks=True re-run
    custom = _rocrate_part_set(_rocrate_parts_read(parts) or {}, "from elsewhere", "kept")
    _rocrate_parts_save(custom, parts)
    repo_file_metadata(repo, tmp_path / "out3", parts=parts, quiet=True)
    assert _rocrate_part(_rocrate_parts_read(parts), "from elsewhere") == "kept"

    # Validation errors
    with pytest.raises(ValueError, match="path of one file"):
        repo_file_metadata(repo, out, parts=1, quiet=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="file of parts"):
        repo_file_metadata(output_dir=out, checks=False, quiet=True)
    with pytest.raises(ValueError, match="file of parts"):
        repo_file_metadata(output_dir=out, parts=tmp_path / "none.json", checks=False)
    with pytest.raises(ValueError, match="not a folder"):
        repo_file_metadata(output_dir=out, checks=True, quiet=True)


def test_repo_file_metadata_results_checks_failed_and_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import metacheck.report.report as rep_mod

    repo = tmp_path / "repo"
    shutil.copytree(demofile("repo"), repo)

    by_folder = json.loads(
        Path(repo_file_metadata(repo, tmp_path / "out_folder", quiet=True)).read_text(
            encoding="utf-8"
        )
    )
    args = {
        "repo_check": {"local_path": str(repo), "local_only": True},
        "data_check": {"local_only": True, "describe_only": True},
        "codebook_check": {"local_only": True},
    }
    results = report_module_run(make_paper(["x"]), list(args), args=args)

    # No check should run when results= is given
    def fail_if_called(*_a: Any, **_kw: Any) -> Any:
        raise AssertionError("a check ran")

    monkeypatch.setattr(rep_mod, "report_module_run", fail_if_called)
    from_res = json.loads(
        Path(repo_file_metadata(repo, tmp_path / "out_res", results=results, quiet=True)).read_text(
            encoding="utf-8"
        )
    )
    assert _crate_untimed(from_res) == _crate_untimed(by_folder)
    assert "metacheck:checksFailed" not in _root_of(tmp_path / "out_res" / "ro-crate-metadata.json")

    with pytest.raises(ValueError, match="results of repo_check"):
        repo_file_metadata(repo, tmp_path / "out_bad", results="none", quiet=True)  # type: ignore[arg-type]

    # Check that failed is recorded in crate and parts
    res_fail = {
        "repo_check": results["repo_check"],
        "data_check": results["data_check"],
        "codebook_check": {"traffic_light": "fail", "table": None},
    }
    parts = tmp_path / "parts_fail.json"
    p_fail = repo_file_metadata(
        repo, tmp_path / "out_fail", results=res_fail, parts=parts, quiet=True
    )
    assert _root_of(p_fail)["metacheck:checksFailed"] == ["codebook_check"]
    assert _rocrate_part(_rocrate_parts_read(parts), "codebook_check")[0]["failed"] is True
    p_fail2 = repo_file_metadata(
        output_dir=tmp_path / "out_fail2", parts=parts, checks=False, quiet=True
    )
    assert _root_of(p_fail2)["metacheck:checksFailed"] == ["codebook_check"]

    # All checks failed when report_module_run raises
    parts_all = tmp_path / "parts_all_fail.json"
    p_all = repo_file_metadata(repo, tmp_path / "out_all_fail", parts=parts_all, quiet=True)
    assert _root_of(p_all)["metacheck:checksFailed"] == [
        "codebook_check",
        "data_check",
        "repo_check",
    ]
    assert _rocrate_part(_rocrate_parts_read(parts_all), "data_check")[0]["failed"] is True

    # name= overrides folder name and is kept/updated in parts
    # (not monkeypatch.undo(), which also drops the settings of tests/conftest.py: data_check then
    # downloaded its concept model)
    monkeypatch.setattr(rep_mod, "report_module_run", report_module_run)
    parts_nm = tmp_path / "parts_nm.json"
    r1 = _root_of(
        repo_file_metadata(repo, tmp_path / "out_nm1", name="abc12_v1", parts=parts_nm, quiet=True)
    )
    assert r1["name"] == "abc12_v1"
    assert "repository abc12_v1," in r1["description"]
    assert (
        _root_of(
            repo_file_metadata(
                output_dir=tmp_path / "out_nm2", parts=parts_nm, checks=False, quiet=True
            )
        )["name"]
        == "abc12_v1"
    )
    assert (
        _root_of(
            repo_file_metadata(
                output_dir=tmp_path / "out_nm3",
                parts=parts_nm,
                checks=False,
                name="other",
                quiet=True,
            )
        )["name"]
        == "other"
    )
    with pytest.raises(ValueError, match="one name"):
        repo_file_metadata(repo, tmp_path / "out_nm4", name=["a", "b"], quiet=True)  # type: ignore[arg-type]


def test_downloads_missing_not_downloaded_unlisted_and_from_results(tmp_path: Path) -> None:
    # _repo_metadata_from_results path placement
    full = tmp_path / "dl"
    (full / "osf.io_abcde" / "data").mkdir(parents=True)
    read_here = full / "osf.io_abcde" / "data" / "read here.csv"
    read_here.write_text("a,b\n1,2\n", encoding="utf-8")
    listing = pd.DataFrame(
        {
            "repo_url": [
                "https://osf.io/abcde",
                "https://osf.io/abcde",
                "https://github.com/a/b",
                "https://osf.io/abcde",
            ],
            "file_path": ["data/read here.csv", "code/run.R", "README.md", "all.zip"],
            "file_url": [None, None, None, "https://osf.io/download/all.zip"],
            "provider": ["osfstorage", "github", None, "osfstorage"],
            "archive_member": [None, None, None, "inside/x.csv"],
            "file_location": [str(read_here), None, None, None],
        }
    )
    res_place = {
        "repo_check": {
            "table": listing,
            "repo_metadata": pd.DataFrame(
                {"repo_url": ["https://osf.io/abcde"], "license": ["CC-BY-4.0"]}
            ),
        },
        "data_check": {"structure": listing},
    }
    got = _repo_metadata_from_results(res_place, str(full))
    expected_paths = [
        "osf.io_abcde/data/read here.csv",
        "osf.io_abcde/_storage_github/code/run.R",
        "github.com_a_b/README.md",
        "osf.io_abcde/.archive_members/osf.io_download_all.zip.contents/inside/x.csv",
    ]
    assert got["repo_check"]["table"]["file_path"].tolist() == expected_paths
    assert got["data_check"]["structure"]["file_path"].tolist() == expected_paths
    assert got["repo_check"]["licence"] == {"https://osf.io/abcde": "CC-BY-4.0"}
    assert got["repo_check"]["root"] == ""
    assert got["codebook_check"]["scales"] is False

    # downloads (incomplete + missing) and not_downloaded / unlisted / notRead
    full2 = tmp_path / "dl2"
    (full2 / "osf.io_abcde" / "data").mkdir(parents=True)
    (full2 / "osf.io_abcde" / "data" / "d.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    (full2 / "osf.io_abcde" / "left.csv").write_text("old\n", encoding="utf-8")
    arc_dir = full2 / "osf.io_abcde" / ".archive_members" / "osf.io_download_all.zip.contents"
    arc_dir.mkdir(parents=True)
    (arc_dir / "in.csv").write_text("x\n", encoding="utf-8")

    listing2 = pd.DataFrame(
        {
            "repo_url": ["https://osf.io/abcde"] * 4,
            "file_path": ["data/d.csv", "docs/manual.pdf", "big.sav", "all.zip"],
            "file_name": ["d.csv", "manual.pdf", "big.sav", "all.zip"],
            "file_size": [8, 1234, 5e9, 99],
            "file_url": [
                None,
                "https://osf.io/download/m",
                None,
                "https://osf.io/download/all.zip",
            ],
            "data_type": ["data", "documentation", "data", "archive"],
            "provider": ["osfstorage"] * 4,
            "archive_member": [None] * 4,
        }
    )
    paths = [
        "osf.io_abcde/.archive_members/osf.io_download_all.zip.contents/in.csv",
        "osf.io_abcde/data/d.csv",
        "osf.io_abcde/left.csv",
    ]
    where = _repo_metadata_addresses(paths, listing2)
    assert where.attrs["listed"] == [True, True, False]
    nd = where.attrs["not_downloaded"]
    assert nd["path"].tolist() == [
        "osf.io_abcde/docs/manual.pdf",
        "osf.io_abcde/big.sav",
        "osf.io_abcde/all.zip",
    ]
    assert nd["unpacked"].tolist() == [False, False, True]
    assert (
        "not_downloaded"
        not in _repo_metadata_addresses("osf.io_abcde/data/d.csv", listing2.iloc[:1]).attrs
    )

    # downloads summary + RO-Crate file entries
    results_dl: dict[str, Any] = {
        "repo_check": {"table": listing2},
        "data_check": {
            "structure": pd.DataFrame(
                {
                    "repo_url": ["https://osf.io/abcde"],
                    "file_path": ["data/d.csv"],
                    "not_read_reason": ["encrypted file"],
                }
            ),
            "download_failed": pd.DataFrame(
                {
                    "repo_url": ["https://osf.io/abcde"] * 2,
                    "file_name": ["b.csv", "a.csv"],
                    "error": [
                        "Failed to perform HTTP request.\nCaused by error in `curl`:\n! Timeout was reached",
                        None,
                    ],
                }
            ),
            "download_oversize": pd.DataFrame(
                {
                    "repo_url": ["https://osf.io/abcde"],
                    "file_name": ["big.sav"],
                    "file_size": [5e9],
                }
            ),
        },
        "code_check": {
            "download_failed": pd.DataFrame(
                {
                    "repo_url": ["https://osf.io/abcde"],
                    "file_name": ["a.csv"],
                    "error": ["HTTP 404 Not Found."],
                }
            )
        },
    }
    dl_got = _repo_metadata_downloads(results_dl)
    assert dl_got is not None
    assert dl_got["missing"]["file_name"].tolist() == ["a.csv", "b.csv", "big.sav"]
    assert dl_got["missing"]["reason"].tolist() == [
        "download failed: no reason given",
        "download failed: Timeout was reached",
        "larger than the size limit for downloads",
    ]

    def entries(path: str | Path) -> dict[str, dict[str, Any]]:
        g = json.loads(Path(path).read_text(encoding="utf-8"))["@graph"]
        return {Path(e["@id"]).name: e for e in g if e.get("@type") == "File"}

    parts_dl = tmp_path / "parts_dl.json"
    p_dl = repo_file_metadata(
        full2, tmp_path / "out_dl", results=results_dl, quiet=True, parts=parts_dl
    )
    f = entries(p_dl)
    assert set(f) == {"d.csv", "left.csv", "in.csv", "manual.pdf", "big.sav", "all.zip"}
    assert "metacheck:downloaded" not in f["d.csv"]
    assert "metacheck:inRepositoryList" not in f["d.csv"]
    assert f["d.csv"]["metacheck:notRead"] == "encrypted file"
    assert f["manual.pdf"]["metacheck:downloaded"] is False
    assert f["manual.pdf"]["metacheck:notDownloadedReason"] == "not downloaded for the checks"
    assert f["manual.pdf"]["contentSize"] == "1234"
    assert f["manual.pdf"]["contentUrl"] == "https://osf.io/download/m"
    assert "sha256" not in f["manual.pdf"]
    assert (
        f["big.sav"]["metacheck:notDownloadedReason"] == "larger than the size limit for downloads"
    )
    assert "its files were unpacked" in f["all.zip"]["metacheck:notDownloadedReason"]
    assert f["left.csv"]["metacheck:inRepositoryList"] is False
    assert f["left.csv"]["url"] == "https://osf.io/abcde"

    # Rewritten from parts alone
    again = entries(
        repo_file_metadata(
            output_dir=tmp_path / "out_dl2", parts=parts_dl, checks=False, quiet=True
        )
    )
    assert again == f

    # Incomplete listing: unlisted file is NOT flagged
    results_dl["repo_check"]["partial_repos"] = pd.DataFrame(
        {"repo_url": ["https://osf.io/abcde"], "files_listed": [4], "reason": ["request limit"]}
    )
    p_part = repo_file_metadata(full2, tmp_path / "out_dl3", results=results_dl, quiet=True)
    root_part = _root_of(p_part)
    assert root_part["metacheck:repositoriesIncomplete"] == [
        {
            "url": "https://osf.io/abcde",
            "metacheck:filesListed": 4,
            "metacheck:reason": "request limit",
        }
    ]
    part_f = entries(p_part)
    assert "metacheck:inRepositoryList" not in part_f["left.csv"]
    assert part_f["left.csv"]["url"] == "https://osf.io/abcde"


def test_total_only_scale_is_marked_in_rocrate(tmp_path: Path) -> None:
    """Port of test-repo-file-metadata.R (#850)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    rng = np.random.default_rng(4)
    n = 120
    f = rng.standard_normal(n)

    def tot(k: int) -> Any:
        return np.rint(3 * k + 4 * f + rng.normal(0, 3, n)).astype(int)

    pd.DataFrame(
        {
            "id": list(range(1, n + 1)),
            "parent_distress": tot(12),
            "child_interaction": tot(12),
            "difficult_child": tot(12),
        }
    ).to_csv(repo / "x.csv", index=False)
    (repo / "s.R").write_text(
        'df$psi_total <- rowSums(df[, c("parent_distress", "child_interaction", "difficult_child")])\n',
        encoding="utf-8",
    )
    with local_options({"metacheck.llm.use": False}):
        crate_path = repo_file_metadata(
            repo, tmp_path / "out", paper=mc.test_paper(["x"]), quiet=True, scales=True
        )
    graph = json.loads(Path(crate_path).read_text(encoding="utf-8"))["@graph"]
    scales = [e for e in graph if e.get("@type") == "metacheck:Scale"]
    assert len(scales) == 1
    assert scales[0]["metacheck:totalOnly"] is True
