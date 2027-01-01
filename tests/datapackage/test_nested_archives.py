"""Tests for bounded nested-archive inventory, safe README hints, and archive rule accounting."""

from __future__ import annotations

import io
import stat
import tarfile
import zipfile
from pathlib import Path

import pytest

from metacheck.datapackage import open_package
from metacheck.datapackage.docs import check_docs
from metacheck.datapackage.files import (
    acquisition_report_block,
    check_files,
    files_summary_text,
)


def _make_tar(path: Path, mode: str, members: dict[str, bytes]) -> None:
    with tarfile.open(path, mode) as tf:  # type: ignore[call-overload]
        for name, data in members.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))


def test_nested_archive_readme_rejects_unsafe_hidden_symlink_and_exe_members(
    tmp_path: Path,
) -> None:
    pkg_dir = tmp_path / "adversarial"
    pkg_dir.mkdir()
    zpath = pkg_dir / "bundle.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("README.exe", b"MZ\x90\x00")
        zf.writestr(".secret/README.md", b"# Secret\n")
        zf.writestr("../README.md", b"# Escape\n")
        zf.writestr("__MACOSX/._README.md", b"junk")
        sym = zipfile.ZipInfo("README.md")
        sym.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(sym, b"/etc/passwd")
        zf.writestr("data/table.csv", b"a,b\n1,2\n")

    with open_package(pkg_dir) as pkg:
        inv = pkg.nested_archives()
        assert len(inv) == 1
        arc = inv[0]
        assert arc.status == "ok"
        assert arc.n_files == 2  # README.exe and data/table.csv (safe non-junk regular files)
        assert arc.n_skipped == 4  # .secret, .., __MACOSX, symlink
        assert arc.readmes == ()

        docs = check_docs(pkg)
        assert "readme-in-archive" not in set(docs.findings["rule"])
        row = docs.checklist.set_index("item").loc["readme_present"]
        assert row["status"] == "fail"
        assert "bundle.zip" not in row["detail"]


def test_nested_archive_ranks_package_readme_above_vendor_and_marks_contents_unchecked(
    tmp_path: Path,
) -> None:
    pkg_dir = tmp_path / "specimiq"
    pkg_dir.mkdir()
    with zipfile.ZipFile(pkg_dir / "code.zip", "w") as zf:
        zf.writestr("node_modules/lib/README.md", b"# Vendor\n")
        zf.writestr("SpecimIQ-1.0.0/README.txt", b"Plain readme\n")
        zf.writestr("SpecimIQ-1.0.0/README.md", b"# Main README\n")
        zf.writestr("SpecimIQ-1.0.0/run.py", b"print(1)\n")

    with open_package(pkg_dir) as pkg:
        inv = pkg.nested_archives()
        assert len(inv) == 1
        assert inv[0].readmes[0].member == "SpecimIQ-1.0.0/README.md"

        docs = check_docs(pkg)
        assert "readme-in-archive" in set(docs.findings["rule"])
        row = docs.checklist.set_index("item").loc["readme_present"]
        assert row["status"] == "fail"
        assert "SpecimIQ-1.0.0/README.md" in row["detail"]
        assert "code.zip" in row["detail"]
        assert "contents unchecked" in row["detail"]


def test_unreadable_and_encrypted_nested_archives_reported_distinctly(tmp_path: Path) -> None:
    pkg_dir = tmp_path / "broken"
    pkg_dir.mkdir()
    (pkg_dir / "corrupt.zip").write_bytes(b"PK\x03\x04not a real zip")

    # Build a synthetic encrypted-bit ZIP header (flag bit 0x1)
    enc = pkg_dir / "locked.zip"
    with zipfile.ZipFile(enc, "w") as zf:
        zf.writestr("README.md", b"# Locked\n")
    raw = bytearray(enc.read_bytes())
    # Set general purpose bit flag bit 0 in both local file header (offset 6) and central dir
    raw[6] |= 0x01
    cd_idx = raw.find(b"PK\x01\x02")
    assert cd_idx > 0
    raw[cd_idx + 8] |= 0x01
    enc.write_bytes(bytes(raw))

    with open_package(pkg_dir) as pkg:
        by_rel = {a.rel: a for a in pkg.nested_archives()}
        assert by_rel["corrupt.zip"].status == "unreadable"
        assert by_rel["locked.zip"].status == "encrypted"
        assert by_rel["locked.zip"].readmes == ()

        findings, _ = check_files(pkg)
        arc_rows = findings[findings["rule"] == "nested-archive"].set_index("path")
        assert "could not be inspected" in arc_rows.loc["corrupt.zip", "detail"]
        assert "password-protected" in arc_rows.loc["locked.zip", "detail"]

        docs = check_docs(pkg)
        row = docs.checklist.set_index("item").loc["readme_present"]
        assert "could not be inspected" in row["detail"]


def test_tar_variants_detected_independent_of_formats_catalogue_and_counts_stay_accurate(
    tmp_path: Path,
) -> None:
    pkg_dir = tmp_path / "archives"
    pkg_dir.mkdir()
    _make_tar(pkg_dir / "plain.tar", "w", {"a.csv": b"x\n1\n"})
    _make_tar(pkg_dir / "gz.tar.gz", "w:gz", {"b.csv": b"x\n2\n"})
    _make_tar(pkg_dir / "bz2.tar.bz2", "w:bz2", {"c.csv": b"x\n3\n"})
    _make_tar(pkg_dir / "xz.tar.xz", "w:xz", {"d.csv": b"x\n4\n"})
    (pkg_dir / "bad name.csv").write_text("x\n1\n", encoding="utf-8")

    # Minimal formats catalogue that lists only csv (so tar/tar.gz/tar.bz2/tar.xz are unlisted)
    minimal_formats = {
        "name": "Minimal",
        "source": "",
        "formats": {"csv": {"level": "preferred", "label": "CSV"}},
    }

    with open_package(pkg_dir) as pkg:
        findings, checklist = check_files(
            pkg,
            formats=minimal_formats,
            severity={"nested-archive": "suggestion"},
        )
        arc_rows = findings[findings["rule"] == "nested-archive"].set_index("path")
        assert set(arc_rows.index) == {"plain.tar", "gz.tar.gz", "bz2.tar.bz2", "xz.tar.xz"}
        # Uncompressed .tar is NOT described as compressed
        assert arc_rows.loc["plain.tar", "detail"].startswith("Archive (.tar)")
        assert arc_rows.loc["gz.tar.gz", "detail"].startswith("Compressed archive (.tar.gz)")
        assert arc_rows.loc["bz2.tar.bz2", "detail"].startswith("Compressed archive (.tar.bz2)")
        assert arc_rows.loc["xz.tar.xz", "detail"].startswith("Compressed archive (.tar.xz)")

        # Overriding nested-archive to suggestion warns on file_formats WITHOUT inflating non-preferred count
        fmt_row = checklist.set_index("item").loc["file_formats"]
        assert fmt_row["status"] == "warn"
        assert "not in a preferred format" not in fmt_row["detail"]
        assert "4 nested archives not unpacked" in fmt_row["detail"]

        # Summary mentions nested archives even when other findings (spaces in bad name.csv) exist
        summary = files_summary_text(findings, checklist, len(pkg.files()))
        assert "4 nested archives not unpacked" in summary
        assert "non-preferred" not in summary

        # acquisition_report_block(always=True) exposes nested archive count cleanly
        rendered = "\n".join(str(b) for b in acquisition_report_block(pkg, always=True))
        assert "4 nested archives" in rendered


def test_nested_archive_edge_cases_fifo_unsupported_zip_targz_ratio_and_problem_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import random

    from metacheck.datapackage import _open as op

    # 1. ZIP member with non-regular POSIX mode (FIFO) is skipped, never claimed as README.
    fifo_zip = tmp_path / "fifo.zip"
    with zipfile.ZipFile(fifo_zip, "w") as zf:
        ti = zipfile.ZipInfo("README.md")
        ti.external_attr = (stat.S_IFIFO | 0o600) << 16
        zf.writestr(ti, "")
    info = op._inspect_nested_zip(fifo_zip, "fifo.zip", ".zip")
    assert info.status == "ok"
    assert info.n_files == 0
    assert info.n_skipped == 1
    assert info.readmes == ()

    # 2. Unsupported ZIP version raising NotImplementedError returns unreadable, not a crash.
    def fail_zip(*_args: object, **_kwargs: object) -> None:
        raise NotImplementedError("unsupported ZIP version")

    monkeypatch.setattr(op.zipfile, "ZipFile", fail_zip)
    bad = op._inspect_nested_zip(fifo_zip, "fifo.zip", ".zip")
    assert bad.status == "unreadable"
    monkeypatch.undo()

    # 3. Normal incompressible .tar.gz does not false-trigger ratio limit during header scan.
    targz = tmp_path / "random.tar.gz"
    payload = random.Random(123).randbytes(128 * 1024)
    with tarfile.open(targz, "w:gz") as tf:
        ti = tarfile.TarInfo("data.bin")
        ti.size = len(payload)
        tf.addfile(ti, io.BytesIO(payload))
    orig_limits = op._Limits
    monkeypatch.setattr(op, "RATIO_FLOOR", 16384)
    monkeypatch.setattr(op, "_Limits", lambda: orig_limits(max_ratio=5))
    tar_info = op._inspect_nested_tar(targz, "random.tar.gz", ".tar.gz")
    assert tar_info.status == "ok"
    assert tar_info.n_files == 1
    monkeypatch.undo()

    # 4. When nested-archive severity is overridden to problem, summary does not say "No problems".
    pkg_dir = tmp_path / "prob_pkg"
    pkg_dir.mkdir()
    with zipfile.ZipFile(pkg_dir / "bundle.zip", "w") as zf:
        zf.writestr("a.csv", "x\n1\n")
    only_zip = {
        "name": "minimal",
        "source": "",
        "formats": {"zip": {"level": "preferred", "label": "ZIP"}},
    }
    with open_package(pkg_dir) as pkg:
        findings, checklist = check_files(
            pkg, formats=only_zip, severity={"nested-archive": "problem"}
        )
        summary = files_summary_text(findings, checklist, len(pkg.files()))
        assert checklist.set_index("item").loc["file_formats", "status"] == "fail"
        assert "No problems found" not in summary
        assert "1 nested archive not unpacked" in summary
