"""A compact archive of the downloaded-repository file cache (port of ``R/repo-archive.R``).

The cache keeps every file as it was downloaded, which is what the modules read but takes far
more space than the data needs. The archive holds each data or code file once: an archive file
(.zip, tar) is unpacked and its files are stored, never the archive itself.

An archive of one repository is a folder with

- ``contents.tsv``: one row per file of the repository: its path, size, SHA-256 hash and class,
  whether it is stored, and where;
- ``block_0001.zst`` ...: the stored files, written one after another and compressed together
  with zstd (``.xz`` when compressed with xz), so that small and similar files share a
  compression stream;
- ``ro-crate-metadata.json`` (optional): a description of every file and of the variables in
  the data tables (see :func:`metacheck.fair.repo_file_metadata.repo_file_metadata`).

The forms a file is stored in (column ``form``): ``plain``; ``gzip`` (a gzip-wrapped file stored
without its wrapping, when wrapping it again gives the file back byte for byte);
``gzip-content`` (one that cannot be wrapped identically, restored with the same content);
``mat-content`` (a MATLAB file stored with its variables decompressed); ``tif-content`` (a .tif
grid without its compression; metacheck does it through GDAL, with the sf package: pytacheck has
no GDAL, so it never stores a .tif in this form, as metacheck without sf, and restores one an
archive of metacheck's holds as a valid .tif without compression).

zstd needs the optional `zstandard` package (metacheck: the 'archive' package); without it the
default compression is xz (:mod:`lzma`, in the standard library), and zstd asked for by name
stops. A 7-Zip or RAR file is unpacked by metacheck with the 'archive' package; pytacheck stores
it whole, as metacheck does without that package.
"""

from __future__ import annotations

import contextlib
import csv
import io
import lzma
import os
import re
import shutil
import tempfile
import time
import warnings
import zipfile
import zlib
from collections.abc import Sequence
from typing import Any, cast

import pandas as pd

__all__ = ["repo_archive_pack", "repo_archive_unpack", "repo_cache_archive"]

# File extensions that are images, sound or video. These are never stored. .tif/.tiff is
# decided per file by _tif_is_map_grid(): a grid of measurements with coordinates is data.
_archive_media_ext = (
    "png", "jpg", "jpeg", "gif", "bmp", "svg", "eps", "ps", "ico", "webp", "heic",
    "nef", "cr2", "arw", "dng", "raw", "psd", "ai",
    "wav", "mp3", "flac", "ogg", "m4a", "aac", "wma", "aif", "aiff",
    "mp4", "avi", "mov", "mkv", "wmv", "webm", "m4v", "mpg", "mpeg",
)  # fmt: skip

# The types of file_types that are a picture, sound, video, font or 3D model.
_archive_media_types = ("image", "audio", "video", "font", "3D")

_MB = 1024.0**2
_CONTENTS_COLUMNS = (
    "path", "size", "type", "keep", "reason", "sha256", "form", "block", "offset",
    "stored_size", "gz_level", "gz_header", "content_sha256", "tif_compression",
)  # fmt: skip
_CHR = {"path", "type", "reason", "sha256", "form", "gz_header", "content_sha256",
        "tif_compression"}  # fmt: skip
_INT = {"block", "gz_level"}
_NUM = {"size", "offset", "stored_size"}


def _message(*parts: Any) -> None:
    from metacheck.utils import message

    message(*parts)


def _file_ext(paths: Sequence[str]) -> list[str]:
    from metacheck.archives.zip_peek import _file_ext as fe

    return fe(list(paths))


def _sha256(paths: Sequence[str]) -> list[str | None]:
    from metacheck.repro.provenance import _sha256_file

    return _sha256_file(list(paths)) if len(paths) else []


def _sha256_raw(b: bytes) -> str:
    import hashlib

    return hashlib.sha256(b).hexdigest()


def _classify(paths: Sequence[str]) -> list[str]:
    from metacheck.datacheck.files import data_classify_files

    if not len(paths):
        return []
    return list(data_classify_files([os.path.basename(p) for p in paths], file_path=list(paths)))


def _archive_left_out(path: Sequence[str], type_: Sequence[str]) -> list[bool]:
    """Whether a file is left out because of what it is: a file of the class "materials" that is
    a picture, sound, video, font or 3D model (``.archive_left_out()``)."""
    from metacheck.fileinfo.types import file_types

    ft = file_types()
    by_ext: dict[str, str] = {}
    for e, t in zip(ft["ext"].tolist(), ft["type"].tolist(), strict=True):
        by_ext.setdefault(str(e), str(t))
    return [
        t == "materials" and by_ext.get(e.lower()) in _archive_media_types
        for e, t in zip(_file_ext(path), type_, strict=True)
    ]


# ---- .tif files ---------------------------------------------------------------------------


def _tif_directory(path: str) -> dict[int, float | None] | None:
    """The tags of the first image directory of a .tif file (``.tif_directory()``): a value for
    a tag that holds one short or long whole number, ``None`` for the others; ``None`` when *path*
    is not a TIFF file or cannot be read."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(16)
            if len(head) < 8:
                return None
            if head[:2] == b"II":
                order = "little"
            elif head[:2] == b"MM":
                order = "big"
            else:
                return None

            def num(x: bytes) -> int:
                return int.from_bytes(x, order)  # type: ignore[arg-type]

            magic = num(head[2:4])
            if magic == 42:
                fh.seek(num(head[4:8]))
                n = num(fh.read(2))
                entry = 12
            elif magic == 43 and len(head) >= 16:
                fh.seek(num(head[8:16]))
                n = num(fh.read(8))
                entry = 20
            else:
                return None
            if n < 1 or n > 4096:
                return None
            d = fh.read(n * entry)
        n = len(d) // entry
        at = entry - (4 if entry == 12 else 8)
        out: dict[int, float | None] = {}
        for i in range(n):
            e = d[i * entry : (i + 1) * entry]
            typ = num(e[2:4])
            val = num(e[at : at + 2]) if typ == 3 else num(e[at : at + 4]) if typ == 4 else None
            out[num(e[0:2])] = val
        return out
    except Exception:
        return None


def _tif_is_map_grid(path: str) -> bool:
    """Whether a .tif file is a grid of measurements with coordinates (a GeoTIFF or a file
    written by GDAL) and not a picture (``.tif_is_map_grid()``)."""
    tags = _tif_directory(path) or {}
    return any(t in tags for t in (33550, 33922, 34264, 34735, 42112, 42113))


# ---- which files ----------------------------------------------------------------------------


def _archive_is_7z_rar(source: str) -> bool:
    try:
        with open(source, "rb") as fh:
            magic = fh.read(6)
    except OSError:
        return False
    return magic in (bytes([0x37, 0x7A, 0xBC, 0xAF, 0x27, 0x1C]), b"Rar!\x1a\x07")


def _archive_is_unpackable(source: str, rel: str) -> bool:
    """Whether *source* (path *rel* in the repository) is an archive that is unpacked instead of
    stored: a zip named .zip or downloaded into ``.archive_members``, or a tar archive
    (``.archive_is_unpackable()``). A 7-Zip or RAR file is stored whole (no 'archive' package)."""
    from metacheck.archives.zip_peek import _is_tar_archive

    try:
        size = os.path.getsize(source)
    except OSError:
        return False
    if size < 22:
        return False
    if _is_tar_archive([rel])[0]:
        return True
    if _archive_is_7z_rar(source):
        return False
    named_zip = bool(re.search(r"\.zip$", rel, re.IGNORECASE)) or (
        os.path.basename(os.path.dirname(rel)) == ".archive_members"
    )
    if not named_zip:
        return False
    try:
        with open(source, "rb") as fh:
            return fh.read(4) == b"PK\x03\x04"
    except OSError:
        return False


def _archive_maybe_archive(rel: Sequence[str]) -> list[bool]:
    """Whether a file can be an archive by its name (``.archive_maybe_archive()``)."""
    from metacheck.archives.zip_peek import _is_tar_archive

    if not len(rel):
        return []
    ext = [e.lower() for e in _file_ext(rel)]
    tar = _is_tar_archive(list(rel))
    return [
        t
        or e in ("zip", "7z", "rar")
        or e == ""
        or os.path.basename(os.path.dirname(r)) == ".archive_members"
        for r, e, t in zip(rel, ext, tar, strict=True)
    ]


def _archive_not_stored(rel: Sequence[str]) -> list[bool]:
    """A file a program adds or one in a folder of installed software (``.archive_not_stored()``)."""
    from metacheck.archives._useless import useless_file_kind
    from metacheck.archives.zip_peek import _in_installed_software_folder

    if not len(rel):
        return []
    kind = useless_file_kind(list(rel))
    soft = _in_installed_software_folder(list(rel))
    return [k is not None or bool(s) for k, s in zip(kind, soft, strict=True)]


def _archive_member_wanted(path: Sequence[str]) -> list[bool]:
    """Whether a member of an archive may be stored or must be opened to decide
    (``.archive_member_wanted()``, #771)."""
    if not len(path):
        return []
    ext = [e.lower() for e in _file_ext(path)]
    type_ = _classify(path)
    never = _archive_not_stored(path)
    maybe = _archive_maybe_archive(path)
    left = _archive_left_out(path, type_)
    return [
        ((m or e in ("tif", "tiff")) and not nv)
        or (not nv and e not in _archive_media_ext and not lo)
        for e, nv, m, lo in zip(ext, never, maybe, left, strict=True)
    ]


def _list_files(d: str) -> list[str]:
    """``list.files(d, recursive = TRUE, all.files = TRUE, no.. = TRUE)``."""
    from metacheck._r import r_sort_key

    out = [
        os.path.relpath(os.path.join(root, n), d).replace(os.sep, "/")
        for root, _dirs, names in os.walk(d)
        for n in names
    ]
    return sorted(out, key=r_sort_key)


def _archive_check_written(members: Sequence[str], written: Sequence[str]) -> None:
    """Stop unless every member of an archive is a file of its own on disk (#777)."""

    def fold(x: str) -> str:
        return x.lower() if os.name == "nt" else x

    if len(set(members)) < len(members):
        raise RuntimeError("a name appears twice")
    m = [fold(x) for x in members]
    if len(set(m)) < len(m):
        raise RuntimeError("two names differ only in case")
    w = {fold(x) for x in written}
    if not all(x in w for x in m):
        raise RuntimeError("not every file could be unpacked")


def _archive_free_space(d: str) -> float | None:
    try:
        return float(shutil.disk_usage(d).free)
    except OSError:
        return None


def _archive_check_room(source: str, d: str, nbytes: float | None) -> None:
    """Stop when *d* has not room for *nbytes* (the archive's size times eight when unknown)."""
    if nbytes is None:
        nbytes = os.path.getsize(source) * 8.0
    free = _archive_free_space(d)
    if free is not None and nbytes > free:
        raise RuntimeError(
            f"not enough room to unpack: {nbytes / 1024**3:.1f} GB needed, {free / 1024**3:.1f} GB free in {d}"
        )


def _archive_unpack_to(source: str, rel: str, d: str) -> pd.DataFrame | str:
    """Unpack the archive *source* into the new folder *d* (``.archive_unpack_to()``): a data
    frame with ``path``, ``source`` (``None`` for a member of a zip that is not unpacked because it
    would not be stored) and ``size``; or a string, why the archive is stored whole."""
    import tarfile

    from metacheck.archives.zip_peek import (
        _archive_disk_path,
        _is_tar_archive,
        _unzip_all,
        _zip_member_path,
        _zip_names,
        _zip_unsafe_path,
    )

    os.makedirs(d, exist_ok=True)
    listed: pd.DataFrame | None = None
    try:
        if _is_tar_archive([rel])[0]:
            with tarfile.open(source) as tf:
                members = tf.getmembers()
                names = [m.name for m in members]
                if any(
                    re.search(r"(^|/)\.\.(/|$)", n) or re.match(r"^(/|[A-Za-z]:)", n) for n in names
                ):
                    raise RuntimeError("unsafe name")
                # only regular files, never links: a link to a file elsewhere on the computer would
                # put that file in the archive that is made. An archive with a link is stored whole.
                if any(not (m.isfile() or m.isdir()) for m in members):
                    raise RuntimeError("it is a link or not in the archive")
                files = [m.name for m in members if m.isfile()]
                _archive_check_room(source, d, None)
                tf.extractall(d, members=members, filter="data")
            _archive_check_written(files, _list_files(d))
        else:
            try:
                zf = zipfile.ZipFile(source)
            except Exception as e:
                raise RuntimeError("not a zip") from e
            with zf:
                infos = zf.infolist()
                all_names = _zip_names(zf)
            keep = [k for k, n in enumerate(all_names) if not n.endswith("/")]
            names = [all_names[k] for k in keep]
            lengths = [float(infos[k].file_size) for k in keep]
            member = _zip_member_path(names)
            if any(_zip_unsafe_path(m) for m in member):
                raise RuntimeError("a path leads outside the folder")
            disk = [str(p) for p in _archive_disk_path(member)]
            wanted = _archive_member_wanted(disk)
            _archive_check_room(
                source, d, sum(n for n, w in zip(lengths, wanted, strict=True) if w)
            )
            want_names = [n for n, w in zip(names, wanted, strict=True) if w]
            got = _unzip_all(source, d, files=want_names)
            if got is None or got["path"].isna().any():
                raise RuntimeError("not every file could be unpacked")
            _archive_check_written(
                [p for p, w in zip(disk, wanted, strict=True) if w], _list_files(d)
            )
            path_of = dict(zip(got["name"].tolist(), got["path"].tolist(), strict=True))
            src: list[str | None] = [None] * len(disk)
            size: list[float] = list(lengths)
            for k, (n, w) in enumerate(zip(names, wanted, strict=True)):
                if w:
                    s = src[k] = str(path_of[n])
                    size[k] = float(os.path.getsize(s))
            listed = pd.DataFrame({"path": disk, "source": src, "size": size})
    except Exception as e:
        shutil.rmtree(d, ignore_errors=True)
        return str(e) or "could not be unpacked"
    if listed is not None:
        return listed
    written = _list_files(d)
    return pd.DataFrame(
        {
            "path": written,
            "source": [os.path.join(d, w) for w in written],
            "size": [float(os.path.getsize(os.path.join(d, w))) for w in written],
        }
    )


def _size(path: str | None) -> float | None:
    """``file.size()``: missing for a file that cannot be read (a broken link)."""
    if path is None:
        return None
    try:
        return float(os.path.getsize(path))
    except OSError:
        return None


def _archive_select(repo_dir: str, tmp_dir: str) -> tuple[pd.DataFrame, list[str]]:
    """The files of one repository folder and what is done with each (``.archive_select()``):
    ``path``, ``size``, ``type``, ``keep``, ``reason``, ``source``; and the folders written under *tmp_dir*,
    which the caller removes."""
    from metacheck.archives._useless import useless_file_kind
    from metacheck.archives.zip_peek import _in_installed_software_folder

    rel = _list_files(repo_dir)
    path = list(rel)
    source: list[str | None] = [os.path.join(repo_dir, r) for r in rel]
    size: list[float | None] = [_size(s) for s in source]
    reason = [""] * len(path)
    tmp: list[str] = []
    failed: dict[str, str] = {}
    tried: set[str] = set()
    for _depth in range(3):
        todo = [p for p, r in zip(path, reason, strict=True) if r == "" and p not in tried]
        todo = [
            p
            for p, m, n in zip(
                todo, _archive_maybe_archive(todo), _archive_not_stored(todo), strict=True
            )
            if m and not n
        ]
        todo = [p for p in todo if _archive_is_unpackable(str(source[path.index(p)]), p)]
        if not todo:
            break
        for p in todo:
            tried.add(p)
            d = tempfile.mkdtemp(prefix="archive_", dir=tmp_dir)
            os.rmdir(d)
            members = _archive_unpack_to(str(source[path.index(p)]), p, d)
            if isinstance(members, str):
                failed[p] = members
                continue
            tmp.append(d)
            reason[path.index(p)] = "archive: its files are stored instead"
            new_path = [p + ".contents/" + m for m in members["path"].tolist()]
            new_src = members["source"].tolist()
            new_size = members["size"].tolist()
            where = {q: k for k, q in enumerate(path)}
            drop: set[int] = set()
            add: list[int] = []
            for j, q in enumerate(new_path):
                have = where.get(q)
                if have is None:
                    add.append(j)
                elif new_size[j] is not None and size[have] != new_size[j]:
                    # a copy cut short by an interrupted unpack (#777)
                    drop.add(have)
                    add.append(j)
            keep_idx = [k for k in range(len(path)) if k not in drop]
            path = [path[k] for k in keep_idx] + [new_path[j] for j in add]
            source = [source[k] for k in keep_idx] + [
                None if pd.isna(new_src[j]) else new_src[j] for j in add
            ]
            size = [size[k] for k in keep_idx] + [new_size[j] for j in add]
            reason = [reason[k] for k in keep_idx] + [""] * len(add)

    n = len(path)
    type_ = _classify(path)
    ext = [e.lower() for e in _file_ext(path)]
    unpacked = [r != "" for r in reason]
    left = _archive_left_out(path, type_)
    keep = [not lo and not u for lo, u in zip(left, unpacked, strict=True)]
    for k in range(n):
        if not keep[k] and not unpacked[k]:
            reason[k] = "image, sound, video, font or 3D model"
    kind = useless_file_kind(path) if n else []
    junk = [not u and k is not None for u, k in zip(unpacked, kind, strict=True)]
    for k in range(n):
        if junk[k]:
            keep[k] = False
            reason[k] = f"not for a repository ({kind[k]})"
    inst = _in_installed_software_folder(path) if n else []
    soft = [not u and not j and bool(s) for u, j, s in zip(unpacked, junk, inst, strict=True)]
    for k in range(n):
        if soft[k]:
            keep[k] = False
            reason[k] = "installed software (a folder such as node_modules)"
        if ext[k] in ("tif", "tiff") and not unpacked[k] and not junk[k] and not soft[k]:
            grid = source[k] is not None and _tif_is_map_grid(str(source[k]))
            keep[k] = grid
            reason[k] = "" if grid else "picture (.tif without coordinates)"
            if grid and type_[k] == "materials":
                type_[k] = "data"
    for k in range(n):
        if ext[k] in _archive_media_ext and not unpacked[k] and not junk[k] and not soft[k]:
            keep[k] = False
            reason[k] = "image, sound or video"
    for p, why in failed.items():
        if p in path:
            reason[path.index(p)] = "archive: stored whole, " + why
    out = pd.DataFrame(
        {
            "path": pd.Series(path, dtype=object),
            "size": pd.Series(size, dtype="float64"),
            "type": pd.Series(type_, dtype=object),
            "keep": pd.Series(keep, dtype=bool),
            "reason": pd.Series(reason, dtype=object),
            "source": pd.Series(source, dtype=object),
        }
    )
    return out, tmp


# ---- gzip and MATLAB files ------------------------------------------------------------------


def _gz_header_length(b: bytes) -> int | None:
    """Number of bytes of the gzip header at the start of *b* (RFC 1952), ``None`` when *b* does
    not start with one (``.gz_header_length()``)."""
    if len(b) < 18 or b[0] != 0x1F or b[1] != 0x8B:
        return None
    flags = b[3]
    p: int | None = 10

    def zero_after(p: int) -> int | None:
        z = b.find(b"\x00", p, min(len(b), p + 65536))
        return None if z < 0 else z + 1

    if flags & 4:
        p = 10 + 2 + b[10] + 256 * b[11]
    if p is not None and flags & 8:
        p = zero_after(p)
    if p is not None and flags & 16:
        p = zero_after(p)
    if p is not None and flags & 2:
        p += 2
    if p is None or p + 8 >= len(b):
        return None
    return p


def _gunzip_raw(b: bytes) -> bytes:
    """The content of gzip-wrapped bytes (the first member)."""
    d = zlib.decompressobj(wbits=31)
    try:
        return d.decompress(b)
    except zlib.error:
        return b""


def _gzip_raw(content: bytes, level: int = 6) -> bytes:
    """*content* wrapped in gzip at *level* as R's ``gzfile()`` writes it: a 10-byte header (R's
    own; only the bytes after it are compared), raw deflate (zlib; R's gzio uses memLevel 9, MAX_MEM_LEVEL), CRC-32 and
    length."""
    c = zlib.compressobj(level, zlib.DEFLATED, -15, 9)
    body = c.compress(content) + c.flush()
    head = bytes([0x1F, 0x8B, 8, 0, 0, 0, 0, 0, 0, 3])
    tail = (zlib.crc32(content) & 0xFFFFFFFF).to_bytes(4, "little") + (
        len(content) & 0xFFFFFFFF
    ).to_bytes(4, "little")
    return head + body + tail


def _gz_rebuild(header: bytes, content: bytes, level: int) -> bytes:
    return header + _gzip_raw(content, level)[10:]


def _archive_gz_unwrap(
    path: str, rewrap: str = "exact", max_size: float = 32 * _MB
) -> dict[str, Any] | None:
    """Take the gzip wrapping off *path* (``.archive_gz_unwrap()``): ``content``, ``header``, ``level``
    and ``exact``, or ``None``."""
    try:
        size = os.path.getsize(path)
    except OSError:
        return None
    if size < 18 or size > max_size:
        return None
    try:
        with open(path, "rb") as fh:
            b = fh.read()
        h = _gz_header_length(b)
        if h is None:
            return None
        content = _gunzip_raw(b)
        if not content:
            return None
        header, body = b[:h], b[h:]
        again = b""
        for level in (6, 9):
            again = _gzip_raw(content, level)[10:]
            if again == body:
                return {"content": content, "header": header, "level": level, "exact": True}
        if rewrap == "content" and again[-8:] == body[-8:]:
            return {"content": content, "header": header, "level": 6, "exact": False}
        return None
    except Exception:
        return None


def _mat_recode(b: bytes, decompress: bool) -> bytes | None:
    """The variables of a MATLAB version 5 file decompressed (or compressed again), or ``None``
    (``.mat_recode()``)."""
    if len(b) < 136 or b[:10] != b"MATLAB 5.0":
        return None
    order = "big" if b[126:128] == b"MI" else "little"
    parts = [b[:128]]
    pos = 128
    found = False
    while pos < len(b):
        if pos + 8 > len(b):
            return None
        typ = int.from_bytes(b[pos : pos + 4], order)  # type: ignore[arg-type]
        n = int.from_bytes(b[pos + 4 : pos + 8], order)  # type: ignore[arg-type]
        if pos + 8 + n > len(b):
            return None
        body = b[pos + 8 : pos + 8 + n]
        if typ == 15:
            try:
                new = zlib.decompress(body, 47) if decompress else zlib.compress(body, 6)
            except zlib.error:
                return None
            if len(new) >= 2**32:
                return None
            parts.append(b[pos : pos + 4] + len(new).to_bytes(4, order) + new)  # type: ignore[arg-type]
            found = True
        else:
            parts.append(b[pos : pos + 8 + n])
        pos += 8 + n
    if not found:
        return None
    return b"".join(parts)


def _archive_mat_unwrap(path: str, max_size: float = 64 * _MB) -> dict[str, Any] | None:
    try:
        if os.path.getsize(path) > max_size:
            return None
        with open(path, "rb") as fh:
            content = _mat_recode(fh.read(), decompress=True)
        if content is None:
            return None
        once = _mat_recode(content, decompress=False)
        again = None if once is None else _mat_recode(once, decompress=True)
        if again != content:
            return None
        return {"content": content}
    except Exception:
        return None


def _copy_stream(src: Any, dst: Any, n: float = float("inf")) -> int:
    done = 0
    while done < n:
        chunk = src.read(int(min(n - done, 16 * _MB)))
        if not chunk:
            break
        dst.write(chunk)
        done += len(chunk)
    return done


def _archive_gz_stream(path: str, tmp_dir: str) -> dict[str, Any] | None:
    """Take the gzip wrapping off a large file without holding it in memory
    (``.archive_gz_stream()``): ``file`` and ``size``, or ``None``."""
    try:
        size = os.path.getsize(path)
    except OSError:
        return None
    if size < 18:
        return None
    fd, out = tempfile.mkstemp(prefix="content_", dir=tmp_dir)
    os.close(fd)
    try:
        with open(path, "rb") as fh:
            magic = fh.read(2)
            fh.seek(size - 4)
            recorded = int.from_bytes(fh.read(4), "little")
        if magic != b"\x1f\x8b":
            raise ValueError("not gzip")
        n = 0
        with open(path, "rb") as raw, open(out, "wb") as to:
            d = zlib.decompressobj(wbits=31)
            while True:
                chunk = raw.read(int(16 * _MB))
                if not chunk:
                    break
                piece = d.decompress(chunk)
                to.write(piece)
                n += len(piece)
                if d.eof:
                    break
        if n % 2**32 != recorded:
            raise ValueError("length differs")
        return {"file": out, "size": n}
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(out)
        return None


def _archive_unwrap(path: str, rewrap: str, tmp_dir: str) -> dict[str, Any] | None:
    """The stored form of *path* when it is not stored as it is (``.archive_unwrap()``)."""
    gz = _archive_gz_unwrap(path, rewrap=rewrap)
    if gz is not None:
        gz["form"] = "gzip" if gz["exact"] else "gzip-content"
        return gz
    if rewrap == "content":
        with contextlib.suppress(OSError):
            if os.path.getsize(path) > 32 * _MB:
                big = _archive_gz_stream(path, tmp_dir)
                if big is not None:
                    big["form"] = "gzip-content"
                    return big
        # (.tif: metacheck takes the compression off through GDAL, with sf; pytacheck has none)
        if re.search(r"\.mat$", path, re.IGNORECASE):
            mat = _archive_mat_unwrap(path)
            if mat is not None:
                mat["form"] = "mat-content"
                return mat
    return None


def _archive_content_hash(path: str, form: str, tmp_dir: str) -> str | None:
    """SHA-256 hash of the content of a restored file of a "-content" form."""
    if form == "tif-content":
        return None
    if form == "gzip-content":
        got = _archive_gz_stream(path, tmp_dir)
        if got is None:
            return None
        try:
            return _sha256([got["file"]])[0]
        finally:
            os.unlink(got["file"])
    try:
        with open(path, "rb") as fh:
            content = _mat_recode(fh.read(), decompress=True)
    except OSError:
        return None
    return None if content is None else _sha256_raw(content)


# ---- blocks ---------------------------------------------------------------------------------


def _archive_xz_level(level: int, nbytes: float) -> int:
    """Levels above 6 only for a block larger than 8 MB (``.archive_xz_level()``)."""
    return 6 if level > 6 and nbytes <= 8 * _MB else int(level)


def _archive_contents_file(archive_dir: str) -> str:
    return os.path.join(archive_dir, "contents.tsv")


def _archive_block_file(archive_dir: str, block: int, compression: str | None = None) -> str:
    stem = os.path.join(archive_dir, f"block_{int(block):04d}.")
    if compression is None:
        for ext in ("zst", "xz"):
            if os.path.exists(stem + ext):
                return stem + ext
        raise FileNotFoundError(f"Block {block} is missing from {archive_dir}")
    return stem + ("zst" if compression == "zstd" else "xz")


def _zstandard() -> Any:
    try:
        import zstandard  # type: ignore[import-not-found]
    except ImportError:
        return None
    return zstandard


_ZSTD_ADVICE = "install the zstandard package (pip install zstandard)"


class _Block:
    """An open block, to write or to read; zstd through the optional ``zstandard`` package,
    xz through :mod:`lzma`."""

    def __init__(self, path: str, mode: str, level: int = 3) -> None:
        self._raw: Any = None
        if path.endswith(".zst"):
            zstd = _zstandard()
            if zstd is None:
                raise RuntimeError(
                    f"The zstandard package is needed for zstd blocks: {_ZSTD_ADVICE}, "
                    'or use compression = "xz"'
                )
            self._raw = open(path, mode)  # noqa: SIM115
            if mode == "wb":
                self.stream = zstd.ZstdCompressor(level=int(level), threads=-1).stream_writer(
                    self._raw, closefd=False
                )
            else:
                self.stream = zstd.ZstdDecompressor().stream_reader(self._raw, closefd=False)
        elif mode == "wb":
            # (CRC-32, as R's xzfile() writes it)
            self.stream = lzma.open(path, "wb", preset=int(level), check=lzma.CHECK_CRC32)  # noqa: SIM115
        else:
            self.stream = lzma.open(path, "rb")  # noqa: SIM115

    def write(self, b: bytes) -> None:
        self.stream.write(b)

    def read(self, n: int) -> bytes:
        return cast("bytes", self.stream.read(n))

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.stream.close()
        if self._raw is not None:
            self._raw.close()


def _read_bytes(con: Any, n: float) -> bytes:
    out = io.BytesIO()
    _copy_stream(con, out, n)
    return out.getvalue()


def _archive_skip(con: Any, n: float) -> int:
    done = 0
    while done < n:
        chunk = con.read(int(min(n - done, 16 * _MB)))
        if not chunk:
            break
        done += len(chunk)
    return done


# ---- the list of contents -------------------------------------------------------------------


def _r_num(v: Any) -> str:
    """A number as R's ``write.table()`` writes it (15 significant digits)."""
    if v is None or (isinstance(v, float) and v != v):
        return "NA"
    f = float(v)
    if f == int(f) and abs(f) < 1e15:
        return str(int(f))
    return format(f, ".15g")


def _write_contents(x: pd.DataFrame, path: str) -> None:
    """``utils::write.table(x, path, sep = "\t", quote = TRUE, qmethod = "double", row.names =
    FALSE, na = "NA")``."""

    def cell(col: str, v: Any) -> str:
        if v is None or (not isinstance(v, str) and pd.isna(v)):
            return "NA"
        if col in _CHR:
            return '"' + str(v).replace('"', '""') + '"'
        if col == "keep":
            return "TRUE" if bool(v) else "FALSE"
        return _r_num(v)

    lines = ["\t".join('"' + c + '"' for c in _CONTENTS_COLUMNS)]
    rows = x[list(_CONTENTS_COLUMNS)].itertuples(index=False, name=None)
    lines += [
        "\t".join(cell(c, v) for c, v in zip(_CONTENTS_COLUMNS, r, strict=True)) for r in rows
    ]
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write("\n".join(lines) + "\n")


def _archive_read_contents(archive_dir: str) -> pd.DataFrame:
    """The list of contents of an archive (``.archive_read_contents()``). A file named "NA" keeps
    its name; in the other columns "NA" is missing."""
    f = _archive_contents_file(archive_dir)
    if not os.path.exists(f):
        raise FileNotFoundError(f"No list of contents (contents.tsv) in {archive_dir}")
    with open(f, encoding="utf-8", newline="") as fh:
        rows = list(csv.reader(fh, delimiter="\t", quotechar='"', doublequote=True))
    head, body = rows[0], rows[1:]
    cols: dict[str, list[Any]] = {h: [] for h in head}
    for r in body:
        for h, v in zip(head, r, strict=True):
            if h == "path":
                cols[h].append(v)
            elif v == "NA":
                cols[h].append(None)
            elif h == "keep":
                cols[h].append(v == "TRUE")
            elif h in _INT or h in _NUM:
                cols[h].append(float(v))
            else:
                cols[h].append(v)
    x = pd.DataFrame({h: pd.Series(v, dtype=object) for h, v in cols.items()})
    for h in head:
        if h in _NUM:
            x[h] = pd.to_numeric(x[h], errors="coerce").astype("float64")
        elif h in _INT:
            x[h] = pd.array([None if v is None else int(v) for v in cols[h]], dtype="Int64")
        elif h == "keep":
            x[h] = x[h].astype(bool)
    return x


# ---- pack, unpack ---------------------------------------------------------------------------


def repo_archive_pack(
    repo_dir: str | os.PathLike[str],
    archive_dir: str | os.PathLike[str],
    rewrap: str = "content",
    compression: str | None = None,
    level: int | None = None,
    block_size: float = 64,
    tmp_dir: str | os.PathLike[str] | None = None,
    metadata: bool = False,
    quiet: bool = False,
) -> pd.DataFrame:
    """Store a downloaded repository as a compact archive (port of ``repo_archive_pack()``).

    Writes the files of one repository folder of the downloaded-repository cache to a list of
    contents and a few files compressed with zstd (or xz). Images, sound, video, fonts and 3D
    models are left out, and so are files a program adds (``__MACOSX``, ``.DS_Store``, version
    control) and installed software (``node_modules`` and similar folders); every other file is
    stored, and :func:`repo_archive_unpack` restores it. *repo_dir* is only read.

    An archive (a ``.zip`` or tar file) is never stored itself: its files are stored at the path
    ``<archive>.contents/<file>``. A file wrapped in gzip is stored without its wrapping when
    wrapping it again gives back the original file byte for byte; one that does not is stored by
    its content (*rewrap* ``"content"``, the default; also MATLAB ``.mat`` files) or as it is
    (``"exact"``).

    *compression*: ``"zstd"`` (the default; needs the optional ``zstandard`` package, else the
    default falls back to xz with a message and ``"zstd"`` given by name stops) or ``"xz"``. *level*:
    3 by default. *block_size*: files are compressed together until a block holds this many MB.
    *tmp_dir*: where archives are unpacked while it runs. *metadata*: also write
    ``ro-crate-metadata.json`` (see :func:`~metacheck.fair.repo_file_metadata.repo_file_metadata`).

    Returns the list of contents: one row per file, with ``path``, ``size``, ``type``, ``keep``,
    ``reason``, ``sha256``, ``form``, ``block``, ``offset``, ``stored_size``, ``gz_level``,
    ``gz_header``, ``content_sha256``, ``tif_compression``.
    """
    from metacheck.archives.cache import _metacheck_dir_size

    if rewrap not in ("content", "exact"):
        raise ValueError('\'arg\' should be one of "content", "exact"')
    asked = compression is not None
    compression = compression or "zstd"
    if compression not in ("zstd", "xz"):
        raise ValueError('\'arg\' should be one of "zstd", "xz"')
    if compression == "zstd" and _zstandard() is None:
        if asked:
            raise RuntimeError(
                f"The zstandard package is needed to compress with zstd: {_ZSTD_ADVICE}, "
                'or use compression = "xz"'
            )
        if not quiet:
            _message(
                "The zstandard package is not installed: compressing with xz, which is slower "
                f"(for zstd, {_ZSTD_ADVICE})"
            )
        compression = "xz"
    if level is None:
        level = 3
    repo_dir = os.fspath(repo_dir)
    archive_dir = os.fspath(archive_dir)
    tmp_dir = os.fspath(tmp_dir) if tmp_dir is not None else tempfile.gettempdir()
    if not os.path.isdir(repo_dir):
        raise ValueError(f"`repo_dir` is not a folder: {repo_dir}")
    if os.path.isdir(archive_dir) and os.listdir(archive_dir):
        raise ValueError(f"`archive_dir` is not empty: {archive_dir}")
    os.makedirs(archive_dir, exist_ok=True)

    x, tmp = _archive_select(repo_dir, tmp_dir)
    try:
        return _pack(x, repo_dir, archive_dir, rewrap, compression, int(level), block_size,
                     tmp_dir, metadata, quiet, _metacheck_dir_size)  # fmt: skip
    finally:
        for d in tmp:
            shutil.rmtree(d, ignore_errors=True)


def _pack(
    x: pd.DataFrame,
    repo_dir: str,
    archive_dir: str,
    rewrap: str,
    compression: str,
    level: int,
    block_size: float,
    tmp_dir: str,
    metadata: bool,
    quiet: bool,
    dir_size: Any,
) -> pd.DataFrame:
    from metacheck._r import r_sort_key

    n = len(x)
    full = x["source"].tolist()
    keep = x["keep"].tolist()
    reason = x["reason"].tolist()
    path = x["path"].tolist()
    size = x["size"].tolist()
    sha: list[str | None] = [None] * n
    kept = [i for i in range(n) if keep[i]]
    for i, h in zip(kept, _sha256([full[i] for i in kept]), strict=True):
        sha[i] = h
    form: list[str | None] = [None] * n
    block_of: list[int | None] = [None] * n
    offset: list[float | None] = [None] * n
    stored_size: list[float | None] = [None] * n
    gz_level: list[int | None] = [None] * n
    gz_header: list[str | None] = [None] * n
    content_sha: list[str | None] = [None] * n
    unreadable = [keep[i] and sha[i] is None for i in range(n)]
    for i in range(n):
        if unreadable[i]:
            form[i] = "unreadable"
    ext = [e.lower() for e in _file_ext(path)]
    todo = [i for i in range(n) if keep[i] and not unreadable[i]]
    todo.sort(key=lambda i: (r_sort_key(ext[i]), r_sort_key(path[i])))

    state: dict[str, Any] = {"con": None, "block": 0, "in_block": 0.0, "started": 0.0}

    def close_block() -> None:
        if state["con"] is None:
            return
        state["con"].close()
        state["con"] = None
        if not quiet:
            s = time.monotonic() - state["started"]
            mb = state["in_block"] / _MB
            _message(
                f"block {state['block']}: {mb:.1f} MB in {s:.1f} s ({mb / max(s, 0.05):.0f} MB/s)"
            )

    limit = block_size * _MB
    changed = [False] * n
    try:
        for k, i in enumerate(todo):
            gz = _archive_unwrap(full[i], rewrap, tmp_dir)
            if gz is None:
                stored = float(size[i])
            elif gz.get("file") is None:
                stored = float(len(gz["content"]))
            else:
                stored = float(gz["size"])
            if state["con"] is None or (
                state["in_block"] > 0 and state["in_block"] + stored > limit
            ):
                close_block()
                state["block"] += 1
                ahead_all: list[float] = []
                tot = 0.0
                for v in [stored] + [float(size[j]) for j in todo[k + 1 :]]:
                    tot += v
                    ahead_all.append(tot)
                ahead = max([ahead_all[0]] + [a for a in ahead_all[1:] if a <= limit])
                lv = _archive_xz_level(level, ahead) if compression == "xz" else level
                state["con"] = _Block(
                    _archive_block_file(archive_dir, state["block"], compression), "wb", lv
                )
                state["in_block"] = 0.0
                state["started"] = time.monotonic()
            con = state["con"]
            block_of[i] = state["block"]
            offset[i] = state["in_block"]
            stored_size[i] = stored
            # exactly so many bytes go into the block, whatever the file holds by now (#777)
            written = 0
            if gz is None:
                form[i] = "plain"
                with open(full[i], "rb") as src:
                    written = _copy_stream(src, con, stored)
            else:
                form[i] = gz["form"]
                if gz.get("header") is not None:
                    gz_level[i] = gz["level"]
                    gz_header[i] = gz["header"].hex()
                if gz.get("file") is None:
                    content_sha[i] = _sha256_raw(gz["content"])
                    con.write(gz["content"])
                    written = len(gz["content"])
                else:
                    content_sha[i] = gz.get("content_hash") or _sha256([gz["file"]])[0]
                    with open(gz["file"], "rb") as src:
                        written = _copy_stream(src, con, stored)
                    os.unlink(gz["file"])
            if written < stored:
                con.write(bytes(int(stored - written)))
            now = None
            with contextlib.suppress(OSError):
                now = os.path.getsize(full[i])
            if written != stored or (gz is None and now is not None and now != stored):
                changed[i] = True
                keep[i] = False
                reason[i] = "changed while it was packed"
            state["in_block"] += stored
    finally:
        close_block()

    out = pd.DataFrame(
        {
            "path": pd.Series(path, dtype=object),
            "size": pd.Series(size, dtype="float64"),
            "type": pd.Series(x["type"].tolist(), dtype=object),
            "keep": pd.Series(keep, dtype=bool),
            "reason": pd.Series(reason, dtype=object),
            "sha256": pd.Series(sha, dtype=object),
            "form": pd.Series(form, dtype=object),
            "block": pd.array(block_of, dtype="Int64"),
            "offset": pd.Series(offset, dtype="float64"),
            "stored_size": pd.Series(stored_size, dtype="float64"),
            "gz_level": pd.array(gz_level, dtype="Int64"),
            "gz_header": pd.Series(gz_header, dtype=object),
            "content_sha256": pd.Series(content_sha, dtype=object),
            "tif_compression": pd.Series([None] * n, dtype=object),
        }
    )
    contents = _archive_contents_file(archive_dir)
    # written whole under another name first (#777)
    _write_contents(out, contents + ".part")
    os.replace(contents + ".part", contents)

    def some(flags: list[bool]) -> str:
        return ", ".join([p for p, f in zip(path, flags, strict=True) if f][:3])

    nu, nc = sum(unreadable), sum(changed)
    if nu:
        warnings.warn(
            f"{nu} file{'s' if nu > 1 else ''} of {repo_dir} could not be read and "
            f"{'are' if nu > 1 else 'is'} not in the archive: {some(unreadable)}",
            stacklevel=3,
        )
    if nc:
        warnings.warn(
            f"{nc} file{'s' if nc > 1 else ''} of {repo_dir} changed while being packed and "
            f"{'are' if nc > 1 else 'is'} not in the archive: {some(changed)}",
            stacklevel=3,
        )
    if not quiet:
        stored_now = [keep[i] and not unreadable[i] for i in range(n)]

        def mb(b: float) -> str:
            return f"{round(b / _MB, 1):.1f}"

        _message(
            f"{os.path.basename(repo_dir.rstrip('/' + chr(92)))}: {n} files "
            f"({mb(sum(s for s in size if s == s))} MB); {sum(stored_now)} stored "
            f"({mb(sum(size[i] for i in range(n) if stored_now[i]))} MB); "
            f"archive {mb(dir_size(archive_dir))} MB"
        )
    if metadata:
        from metacheck.fair.repo_file_metadata import repo_file_metadata

        repo_file_metadata(repo_dir, archive_dir, contents=out, quiet=quiet)
    return out


def repo_archive_unpack(
    archive_dir: str | os.PathLike[str],
    dest_dir: str | os.PathLike[str],
    verify: bool = True,
    quiet: bool = False,
) -> pd.DataFrame:
    """Restore a repository from a compact archive (port of ``repo_archive_unpack()``).

    Writes the files stored by :func:`repo_archive_pack` back to *dest_dir*, with their original
    paths, and compares the SHA-256 hash of every restored file with the recorded hash.

    Returns one row per stored file: ``path``, ``form``, ``restored`` (the file was written whole),
    ``identical`` (byte for byte the original; missing with ``verify=False``) and
    ``content_identical`` (for a file restored from its content: whether its content is the
    original's).
    """
    import gzip

    from metacheck.archives.zip_peek import _zip_unsafe_path

    archive_dir = os.fspath(archive_dir)
    dest_dir = os.fspath(dest_dir)
    x = _archive_read_contents(archive_dir)
    x = x[x["keep"] & x["block"].notna()].reset_index(drop=True)
    paths = [p.replace("\\", "/") for p in x["path"].tolist()]
    bad = [p for p in paths if _zip_unsafe_path(p)]
    if bad:
        raise ValueError(f"The list of contents has a path outside the archive: {bad[0]}")
    os.makedirs(dest_dir, exist_ok=True)
    n = len(x)
    forms = x["form"].tolist()
    restored = [False] * n
    identical: list[bool | None] = [None] * n
    content_identical: list[bool | None] = [None] * n
    blocks = [int(b) for b in x["block"].tolist()]
    offsets = [float(o) for o in x["offset"].tolist()]
    stored = [float(s) for s in x["stored_size"].tolist()]
    headers = x["gz_header"].tolist()
    levels = x["gz_level"].tolist()
    content_sha = x["content_sha256"].tolist()

    for b in sorted(set(blocks)):
        rows = sorted((i for i in range(n) if blocks[i] == b), key=lambda i: offsets[i])
        block_file = _archive_block_file(archive_dir, b)
        con = _Block(block_file, "rb")
        pos: float | None = 0.0
        try:
            for i in rows:
                # each file starts at its recorded offset (#777)
                if pos is None or pos > offsets[i]:
                    con.close()
                    con = _Block(block_file, "rb")
                    pos = 0.0
                if pos < offsets[i]:
                    pos += _archive_skip(con, offsets[i] - pos)
                if pos != offsets[i]:
                    pos = None
                    continue
                target = os.path.join(dest_dir, paths[i])
                os.makedirs(os.path.dirname(target) or dest_dir, exist_ok=True)
                ok = False
                try:
                    f = forms[i]
                    if f in ("plain", "tif-content"):
                        # (a .tif grid without its compression: pytacheck cannot put it back)
                        with open(target, "wb") as dst:
                            taken = _copy_stream(con, dst, stored[i])
                        ok = taken == stored[i]
                    elif f == "gzip-content" and headers[i] is None:
                        # a large gzip-wrapped file: its content goes to a new wrapping
                        with gzip.GzipFile(target, "wb", compresslevel=6, mtime=0) as dst:
                            taken = _copy_stream(con, dst, stored[i])
                        if verify:
                            content_identical[i] = (
                                _archive_content_hash(target, f, dest_dir) == content_sha[i]
                            )
                        ok = taken == stored[i]
                    else:
                        content = _read_bytes(con, stored[i])
                        taken = len(content)
                        if f == "mat-content":
                            new = _mat_recode(content, decompress=False)
                            if new is None:
                                raise ValueError("not a MATLAB file")
                            with open(target, "wb") as dst:
                                dst.write(new)
                        else:
                            with open(target, "wb") as dst:
                                dst.write(
                                    _gz_rebuild(
                                        bytes.fromhex(str(headers[i])), content, int(levels[i])
                                    )
                                )
                        if (
                            verify
                            and (f.endswith("-content") or f == "gzip")
                            and content_sha[i] is not None
                        ):
                            content_identical[i] = (
                                _archive_content_hash(
                                    target, "gzip-content" if f == "gzip" else f, dest_dir
                                )
                                == content_sha[i]
                            )
                        ok = taken == stored[i]
                except Exception:
                    ok = False
                restored[i] = ok
                pos = offsets[i] + stored[i] if ok else None
        finally:
            con.close()

    if verify:
        got = _sha256([os.path.join(dest_dir, p) for p in paths])
        identical = [
            g is not None and g == s for g, s in zip(got, x["sha256"].tolist(), strict=True)
        ]
    out = pd.DataFrame(
        {
            "path": pd.Series(paths, dtype=object),
            "form": pd.Series(forms, dtype=object),
            "restored": pd.Series(restored, dtype=bool),
            "identical": pd.Series(identical, dtype="boolean"),
            "content_identical": pd.Series(content_identical, dtype="boolean"),
        }
    )
    if not quiet:
        if verify:
            exact = sum(1 for v in identical if v is True)
            rewrapped = sum(
                1
                for v, c in zip(identical, content_identical, strict=True)
                if v is not True and c is True
            )
            _message(
                f"{sum(restored)} files restored: {exact} byte for byte identical to the original, "
                f"{rewrapped} with identical content compressed anew, "
                f"{n - exact - rewrapped} differ"
            )
        else:
            _message(f"{sum(restored)} files restored (not compared with the originals)")
    return out


def repo_cache_archive(
    archive_dir: str | os.PathLike[str],
    cache_dir: str | os.PathLike[str] | None = None,
    repos: Sequence[str] | None = None,
    **kwargs: Any,
) -> pd.DataFrame:
    """Store the downloaded-repository cache as compact archives (port of
    ``repo_cache_archive()``).

    Runs :func:`repo_archive_pack` for every repository folder of the cache (*cache_dir*, by
    default :func:`~metacheck.archives.download.repo_cache_dir`) and writes one archive folder per
    repository under *archive_dir*. A repository that already has an archive is skipped; one
    whose archive has no list of contents is archived anew. A repository that cannot be archived
    is warned about and the run goes on.

    Returns one row per repository: ``repo``, ``files``, ``stored``, ``bytes``, ``bytes_stored``,
    ``bytes_archive`` and ``error``.
    """
    from metacheck._r import r_sort_key
    from metacheck.archives.cache import _metacheck_dir_size

    if cache_dir is None:
        from metacheck.archives.download import repo_cache_dir

        cache_dir = repo_cache_dir()
    archive_dir = os.fspath(archive_dir)
    cache_dir = os.fspath(cache_dir)
    if repos is None:
        repos = sorted(
            (d for d in os.listdir(cache_dir) if os.path.isdir(os.path.join(cache_dir, d))),
            key=r_sort_key,
        ) if os.path.isdir(cache_dir) else []  # fmt: skip
    rows: list[dict[str, Any]] = []
    for repo in repos:
        target = os.path.join(archive_dir, repo)
        finished = os.path.exists(_archive_contents_file(target))
        if not finished and os.path.isdir(target):
            shutil.rmtree(target, ignore_errors=True)
        try:
            x = (
                _archive_read_contents(target)
                if finished
                else repo_archive_pack(os.path.join(cache_dir, repo), target, **kwargs)
            )
        except Exception as e:
            warnings.warn(f"{repo}: {e}", stacklevel=2)
            shutil.rmtree(target, ignore_errors=True)
            rows.append(
                {
                    "repo": repo,
                    "files": None,
                    "stored": None,
                    "bytes": None,
                    "bytes_stored": None,
                    "bytes_archive": None,
                    "error": str(e),
                }
            )
            continue
        st = x["keep"] & x["block"].notna()
        rows.append(
            {
                "repo": repo,
                "files": len(x),
                "stored": int(st.sum()),
                "bytes": float(x["size"].sum(skipna=True)),
                "bytes_stored": float(x["size"][st].sum(skipna=True)),
                "bytes_archive": _metacheck_dir_size(target),
                "error": None,
            }
        )
    out = pd.DataFrame(rows, columns=["repo", "files", "stored", "bytes", "bytes_stored",
                                      "bytes_archive", "error"])  # fmt: skip
    out["files"] = pd.array(out["files"].tolist(), dtype="Int64")
    out["stored"] = pd.array(out["stored"].tolist(), dtype="Int64")
    for c in ("bytes", "bytes_stored", "bytes_archive"):
        out[c] = out[c].astype("float64")
    return out
