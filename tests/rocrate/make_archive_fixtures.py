"""Write the Python-made files of tests/rocrate/fixtures/archive_repo (run once; the R-made
files, .rds, .RData and the gzip file R writes, come from the testthat helper make_repo() of
test-repo-archive.R, run in R)."""

from __future__ import annotations

import io
import os
import struct
import tarfile
import zipfile
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent / "fixtures" / "archive_repo"


def _gz_stored(content: bytes) -> bytes:
    """gzip bytes R does not write: the content in a stored (not compressed) deflate block."""
    n = len(content)
    block = bytes([1]) + struct.pack("<HH", n, n ^ 0xFFFF) + content
    tail = struct.pack("<II", zlib.crc32(content) & 0xFFFFFFFF, n)
    return bytes([0x1F, 0x8B, 8, 0, 0, 0, 0, 0, 0, 3]) + block + tail


def _zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            info = zipfile.ZipInfo(name, date_time=(2024, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, data)
    return buf.getvalue()


def _tif(tags: dict[int, int]) -> bytes:
    """A little-endian TIFF with one image directory of SHORT tags."""
    entries = sorted(tags.items())
    head = b"II" + struct.pack("<HI", 42, 8)
    d = struct.pack("<H", len(entries))
    for tag, value in entries:
        d += struct.pack("<HHIHH", tag, 3, 1, value, 0)
    return head + d + struct.pack("<I", 0) + bytes(64)


def _mat() -> bytes:
    """A MATLAB 5 file with one compressed variable (type 15)."""
    header = b"MATLAB 5.0 MAT-file, written for a test".ljust(116, b" ") + bytes(8)
    header += struct.pack("<H", 0x0100) + b"IM"
    inner = struct.pack("<II", 14, 48) + bytes(range(48))
    body = zlib.compress(inner, 6)
    return header + struct.pack("<II", 15, len(body)) + body


def main() -> None:
    d = HERE

    def w(rel: str, b: bytes) -> None:
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_bytes(b)

    w("data/empty.csv", b"")
    w("figure1.png", bytes([0x89, 0x50, 0x4E, 0x47, *range(1, 51)]))
    w("sound.wav", bytes((i * 37) % 256 for i in range(500)))
    w("odd.csv.gz", _gz_stored(b"some text " * 50))
    a = b"x,y\n1,2\n3,4\n"
    b = b"speed,dist\n4,2\n7,4\n"
    w("deposit.zip", _zip({"a.csv": a, "b.csv": b, "plot.png": bytes(range(1, 61))}))
    w("deposit.zip.contents/a.csv", a)
    inner = _zip({"inner.csv": b"k,v\n1,one\n"})
    w("outer.zip", _zip({"inner.zip": inner}))
    w("broken.zip", b"PK\x03\x04" + bytes([7] * 100))
    w("slash.zip", _zip({"/raw/data.csv": b"q\n1\n"}))
    w("__MACOSX/._data.csv", b"mac")
    w("Thumbs.db", b"thumbs")  # (.DS_Store and .Rhistory are in .gitignore)
    w("node_modules/pkg/index.js", b"module.exports = 1;\n")
    w("grid.tif", _tif({256: 2, 257: 2, 259: 1, 33550: 1}))
    w("photo.tif", _tif({256: 2, 257: 2, 259: 1}))
    w("model.mat", _mat())
    w("NA", b"a file named NA\n")
    w("box.7z", bytes([0x37, 0x7A, 0xBC, 0xAF, 0x27, 0x1C]) + bytes(40))
    tb = io.BytesIO()
    with tarfile.open(fileobj=tb, mode="w") as tf:
        data = b"t,u\n1,2\n"
        info = tarfile.TarInfo("tables/t.csv")
        info.size = len(data)
        info.mtime = 0
        tf.addfile(info, io.BytesIO(data))
    w("bundle.tar", tb.getvalue())
    os.utime(d, None)


if __name__ == "__main__":
    main()
