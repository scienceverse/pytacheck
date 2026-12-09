"""metacheck 0.5 (#752, #756, D-8, D-9, D-15): archive members under names every system allows,
members from the root, other people's software, empty zips and the zip-listing cache
(test-zip-peek.R, test-tar-peek.R)."""

from __future__ import annotations

import io
import tarfile
from pathlib import Path

import pandas as pd

from metacheck.archives import zip_peek as zp
from metacheck.archives.tar_peek import _tar_list_file, _tar_num, _tar_peek
from metacheck.archives.zip_peek import (
    _archive_disk_path,
    _archive_keep,
    _expand_tar,
    _expand_zip,
    _unzip_all,
    _zip_member_path,
    zip_peek,
)
from metacheck.archives.zip_peek_cache import (
    _zip_peek_cache_lookup,
    _zip_peek_cache_path,
    _zip_peek_cache_put,
)
from metacheck.utils import local_options
from tests.repo_download.test_unzip_all import _zip_bytes

MEMBERS = [
    ("Code/a.R", b"a <- 1\n"),
    ("Code/V|V updated.R", b"v <- 2\n"),
    ("Code/V_V updated.R", b"u <- 3\n"),
    ("Box/ /paper.Rmd", b"rmd\n"),
    ("Code/what?.csv", b"id,x\n1,2\n"),
    ("Code/z.R", b"z <- 4\n"),
]
NAMES = [n for n, _ in MEMBERS]


def _row(f: Path) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "repo_url": ["r"],
            "file_name": [f.name],
            "file_path": [f.name],
            "file_location": [str(f)],
            "data_type": ["archive"],
        }
    )


def _tar_bytes(compress: bool = False) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(
        fileobj=buf, mode="w:gz" if compress else "w", format=tarfile.USTAR_FORMAT
    ) as tf:
        for name, data in MEMBERS:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _check_rows(rows: pd.DataFrame, label: str) -> None:
    paths = rows["file_path"].tolist()
    assert sorted(paths) == sorted(f"{label}/{n}" for n in NAMES)
    assert all(Path(p).exists() for p in rows["file_location"])
    assert "unpack_failed" not in rows.attrs

    def by(n: str) -> str:
        return Path(rows["file_location"][rows["file_path"] == f"{label}/{n}"].iloc[0]).read_text()

    name_of = dict(zip(rows["file_path"], rows["file_name"], strict=True))
    assert name_of[f"{label}/Code/V|V updated.R"] == "V|V updated.R"
    assert by("Code/V|V updated.R") == "v <- 2\n"
    assert by("Code/V_V updated.R") == "u <- 3\n"
    assert by("Box/ /paper.Rmd") == "rmd\n"
    assert by("Code/what?.csv") == "id,x\n1,2\n"
    types = dict(zip(rows["file_path"], rows["data_type"], strict=True))
    assert types[f"{label}/Code/what?.csv"] == "data"


def test_archive_disk_path_changes_names_not_every_system_allows() -> None:
    assert _archive_disk_path(
        ["a/V|V.R", "a/V_V.R", "a/v?v.R", "b/ /x.R", "t. /x", "ok/d.csv"]
    ) == ["a/V_V_2.R", "a/V_V.R", "a/v_v_3.R", "b/_/x.R", "t/x", "ok/d.csv"]
    assert _archive_disk_path([None, "sub\\win.csv"]) == [None, "sub/win.csv"]


def test_a_file_whose_name_windows_does_not_allow_is_unpacked_under_another_name(
    tmp_path: Path,
) -> None:
    # Two ResearchBox backups on Zenodo hold "Code/V|V updated sensitivity analyses.R" and an
    # Rmd in a folder named " " (#752)
    z = tmp_path / "names.zip"
    z.write_bytes(_zip_bytes([{"name": n.encode(), "data": d} for n, d in MEMBERS]))
    res = _unzip_all(str(z), str(tmp_path / "out"))
    assert res is not None and not res["path"].isna().any()
    path = dict(zip(res["name"], res["path"], strict=True))
    assert Path(path["Code/V|V updated.R"]).name == "V_V updated_2.R"
    assert Path(path["Code/V|V updated.R"]).read_text() == "v <- 2\n"
    assert Path(path["Code/V_V updated.R"]).read_text() == "u <- 3\n"

    _check_rows(_expand_zip(str(z), _row(z)), "names.zip")
    # a second run finds the files it unpacked
    _check_rows(_expand_zip(str(z), _row(z)), "names.zip")

    for name, compress in (("names.tar", False), ("names.tar.gz", True)):
        t = tmp_path / name
        t.write_bytes(_tar_bytes(compress))
        if not compress:
            listing = _tar_list_file(str(t))
            assert listing is not None and sorted(listing["name"]) == sorted(NAMES)
        _check_rows(_expand_tar(str(t), _row(t)), name)


def test_a_zip_member_whose_name_starts_with_a_slash_is_written_inside_the_folder(
    tmp_path: Path,
) -> None:
    # ResearchBox box 7922 stores two zips as "/raw_data.zip": never unpacked (#756)
    z = tmp_path / "rooted.zip"
    z.write_bytes(
        _zip_bytes(
            [
                {"name": b"/raw_data.csv", "data": b"r\n1\n"},
                {"name": b"a.csv", "data": b"a\n"},
                {"name": b"../evil.txt", "data": b"evil\n"},
                {"name": b"C:/drive.txt", "data": b"d\n"},
            ]
        )
    )
    ex = tmp_path / "out"
    res = _unzip_all(str(z), str(ex))
    assert res is not None
    path = dict(zip(res["name"], res["path"], strict=True))
    assert Path(path["/raw_data.csv"]).resolve() == (ex / "raw_data.csv").resolve()
    assert (ex / "raw_data.csv").read_text() == "r\n1\n"
    assert (ex / "a.csv").exists()
    # a ".." folder or a drive letter still leads outside
    assert pd.isna(path["../evil.txt"]) and pd.isna(path["C:/drive.txt"])
    ex2 = tmp_path / "out2"
    _unzip_all(str(z), str(ex2), files=["/raw_data.csv"])
    assert [p.name for p in ex2.iterdir()] == ["raw_data.csv"]
    assert [_zip_member_path(n) for n in ("/a/b.csv", "\\x.csv", "c.csv")] == [
        "a/b.csv",
        "x.csv",
        "c.csv",
    ]


def test_many_members_named_one_by_one_are_all_unpacked(tmp_path: Path) -> None:
    names = [f"f{i:03d}.csv" for i in range(1, 301)]
    z = tmp_path / "many.zip"
    z.write_bytes(_zip_bytes([{"name": n.encode(), "data": n.encode() + b"\n"} for n in names]))
    ex = tmp_path / "ex"
    res = _unzip_all(str(z), str(ex), files=names[:250])
    assert res is not None and not res["path"].isna().any()
    assert sorted(p.name for p in ex.iterdir()) == names[:250]
    assert (ex / "f007.csv").read_text() == "f007.csv\n"


def test_other_peoples_software_in_an_archive_is_not_unpacked() -> None:
    name = [
        "exp/node_modules/lodash/index.js",
        "exp/node_modules/lodash/package.json",
        "exp/node_modules/lodash/README.md",
        "exp/site-packages/pkg/data.csv",
        "exp/vendor/lib.js",
        "exp/external/survey.csv",
        "exp/src/experiment.js",
        "exp/src/stimuli.json",
        "data/raw.csv",
        "exp/node_modules/inner.zip",
    ]
    assert _archive_keep(name, "materials") == [
        False, False, False, False, False, True, True, True, True, False,
    ]  # fmt: skip


def test_a_valid_zip_without_files_is_listed_as_empty_not_as_damaged(tmp_path: Path) -> None:
    ez = tmp_path / "empty.zip"
    ez.write_bytes(b"PK\x05\x06" + bytes(18))
    zp._ZIP_PEEK_CACHE.clear()
    listed = zip_peek(str(ez))
    assert listed is not None and len(listed) == 0
    row = pd.DataFrame({"file_name": ["empty.zip"], "file_path": ["empty.zip"], "repo_url": ["r"]})
    out = _expand_zip(str(ez), row)
    assert len(out) == 0 and "unpack_failed" not in out.attrs
    # a zip cut off before its end is still reported
    good = _zip_bytes([{"name": b"x.csv", "data": b"a,b\n1,2\n"}])
    cut = tmp_path / "cut.zip"
    cut.write_bytes(good[:-30])
    zp._ZIP_PEEK_CACHE.clear()
    assert zip_peek(str(cut)) is None
    assert _expand_zip(str(cut), row).attrs["unpack_failed"]["reason"].tolist() == [
        "it is damaged or incomplete"
    ]
    zp._ZIP_PEEK_CACHE.clear()


def test_the_cache_entry_tells_a_stored_failure_from_no_entry(tmp_path: Path, monkeypatch) -> None:
    from metacheck.archives import tar_peek as tp

    with local_options({"metacheck.zip_peek_cache.dir": str(tmp_path)}):
        assert _zip_peek_cache_lookup("https://x.example/none.zip") == (False, None)
        _zip_peek_cache_put("https://x.example/failed.zip", None)
        assert _zip_peek_cache_lookup("https://x.example/failed.zip") == (True, None)
        listing = pd.DataFrame({"name": ["a"], "size": [1.0]})
        _zip_peek_cache_put("https://x.example/ok.zip", listing)
        hit, got = _zip_peek_cache_lookup("https://x.example/ok.zip")
        assert hit
        pd.testing.assert_frame_equal(got, listing)
        Path(_zip_peek_cache_path("https://x.example/broken.zip")).write_bytes(bytes(range(1, 11)))
        assert _zip_peek_cache_lookup("https://x.example/broken.zip") == (False, None)

        # a stored listing and a stored failure are returned without any request
        def no_request(*a: object, **k: object) -> None:
            raise AssertionError("no request expected")

        monkeypatch.setattr(zp, "_open_zip", no_request)
        zp._ZIP_PEEK_CACHE.clear()
        tp._TAR_PEEK_CACHE.clear()
        try:
            pd.testing.assert_frame_equal(zip_peek("https://x.example/ok.zip", cache=True), listing)
            assert zip_peek("https://x.example/failed.zip", cache=True) is None
            _zip_peek_cache_put("tar:https://x.example/ok.tar", listing)
            pd.testing.assert_frame_equal(
                _tar_peek("https://x.example/ok.tar", size=10, cache=True), listing
            )
        finally:
            zp._ZIP_PEEK_CACHE.clear()
            tp._TAR_PEEK_CACHE.clear()


def test_tar_num_reads_the_digits_before_the_first_null_byte(tmp_path: Path) -> None:
    # a file whose bytes where a tar keeps its checksum are not text
    h = bytearray(b"A" * 1024)
    h[148:156] = bytes([0x3A, 0xD5, 0x31, 0xBA, 0x27, 0x25, 0xFC, 0x09])
    p = tmp_path / "x.tar"
    p.write_bytes(bytes(h))
    assert _tar_list_file(str(p)) is None
    assert _tar_num(b"0000644\0") == 420
    assert _tar_num(b"00000000012 ") == 10
    assert _tar_num(b"   17 \0") == 15
    assert _tar_num(b"123\x00456") == 83
    assert _tar_num(bytes(12)) == 0
    assert _tar_num(bytes([0x80, 0, 0, 0, 2, 0, 0, 0, 0, 0, 0, 0])) == 2 * 256**7
