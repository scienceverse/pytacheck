"""Open a data package: a folder as it is, an archive extracted to a private folder.

A data package is the folder (or the zip or tar archive of it) a researcher
hands in with a paper: data, code, documentation. :func:`open_package` turns
either into an :class:`OpenedPackage` whose files the package checks list with
:mod:`metacheck.datapackage._listing`.

Archives are extracted safely. A member whose path is absolute or climbs out
with ``..``, is too long or too deep, or repeats an earlier name, a link and a
device file are skipped (and listed in ``OpenedPackage.skipped``). An archive is
refused when it holds more than ``max_files`` members, expands to more than
``max_bytes``, expands to more than ``max_ratio`` times its own size (a zip
bomb), is encrypted, or does not fit on the disk. What is written is counted as
it is written, so a header that lies about its sizes cannot get past the
limits, and a tar is read as a stream, so that a compressed tar is never
unpacked just to be counted. After unpacking, the files that are themselves
zip containers (a nested zip, an ``.xlsx``, an ``.ods``) or gzip, bzip2 or xz
streams are looked at too, because the checks open them later: one that
expands past the same limits refuses the package (see :func:`_scan_nested`).

Most zips of a folder hold that one folder at the top. Its name is not part of
the package's structure, so the checks count folder depth and layout from
inside it (``OpenedPackage.base``). Files next to it, such as macOS's
``__MACOSX`` folder, are still listed. A folder the user chose is never
stepped into: what they picked is the package.
"""

from __future__ import annotations

import bz2
import contextlib
import gzip
import hashlib
import html
import json
import lzma
import os
import re
import shutil
import stat
import tarfile
import tempfile
import zipfile
import zlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import IO, Any, cast

from metacheck.datapackage._limits import setting

__all__ = [
    "ARCHIVE_SUFFIXES",
    "MAX_BYTES",
    "MAX_DEPTH",
    "MAX_FILES",
    "MAX_RATIO",
    "PACKAGE_ERROR_CODES",
    "AcquisitionProvenance",
    "NestedArchiveInfo",
    "NestedArchiveReadme",
    "OpenedPackage",
    "PackageError",
    "is_archive",
    "open_package",
    "unpack_package",
]

#: Archive types :func:`open_package` extracts (lower-case name endings).
ARCHIVE_SUFFIXES = (".zip", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz")

#: Default limits for an extracted archive.
MAX_BYTES = 20 * 1024**3
MAX_FILES = 200_000
#: An archive that expands to more than this many times its own size is refused, but only once
#: it expands to more than ``RATIO_FLOOR`` (a small file of zeros is harmless). Text and tables
#: compress 5 to 50 times; a zip bomb a thousand times and more.
MAX_RATIO = 250.0
RATIO_FLOOR = 256 * 1024**2
#: Folders deep, and the longest path and path part (in bytes) of a member that is unpacked.
MAX_DEPTH = 40
MAX_PATH = 1024
MAX_NAME = 255
#: A file inside the package that is a zip container (a nested zip, an ``.xlsx``) may expand
#: to this much at most (and to no more than ``max_bytes``): the checks read such a file into
#: memory.
MAX_NESTED = 1024**3
#: The most of a gzip, bzip2 or xz file inside the package that is decompressed to see how far
#: it expands, and the most of all of them together.
PROBE_BYTES = 128 * 1024**2
PROBE_BUDGET = 2 * 1024**3
PROBE_FLOOR = 32 * 1024**2
FREE_MARGIN = 64 * 1024**2

#: Top-level entries ignored when deciding whether an archive holds a single
#: wrapper folder (they are still listed and reported).
_WRAPPER_IGNORED = frozenset({"__MACOSX", ".DS_Store", "Thumbs.db", "desktop.ini"})

#: A single top-level folder with one of these names is a part of the package,
#: not a wrapper around it, so it is not stepped into.
_COMPONENT_NAMES = frozenset(
    {
        "data",
        "raw",
        "processed",
        "code",
        "codes",
        "script",
        "scripts",
        "src",
        "analysis",
        "docs",
        "doc",
        "documentation",
        "materials",
        "figures",
        "output",
        "outputs",
        "results",
    }
)


#: Machine-readable error codes carried by :class:`PackageError`.
PACKAGE_ERROR_CODES: frozenset[str] = frozenset(
    {
        "not_found",
        "private",
        "too_large",
        "not_archive",
        "host_limit",
        "unreachable",
        "refused_link",
        "unpack_limit",
    }
)


class PackageError(Exception):
    """A path or link that cannot be opened as a data package."""

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code


def _clean_utf8(text: str) -> str:
    """Replace lone surrogates so metadata serializes cleanly to UTF-8 JSON."""
    return text.encode("utf-8", "replace").decode("utf-8")


def _safe_inline(text: str) -> str:
    """Escape a filename or ref for single-line Markdown/HTML report bullets."""
    cleaned = _clean_utf8(text)
    collapsed = re.sub(r"[\r\n\t\x00-\x1f\x7f]+", " ", cleaned).strip()
    return html.escape(collapsed, quote=False).replace("`", "'")


def _is_root_dir_entry(name: str) -> bool:
    """Whether an archive directory entry refers only to the archive root (e.g. ``./``)."""
    if name.startswith(("/", "\\")):
        return False
    parts = [p for p in name.replace("\\", "/").split("/") if p]
    return not parts or all(p == "." for p in parts)


#: Maximum members inspected in one nested archive inventory scan.
_NESTED_INVENTORY_MAX_MEMBERS = 20_000
#: Extensions accepted as candidate README documents inside nested archives (rejects executables).
_NESTED_README_EXTS = frozenset(
    {
        "",
        "md",
        "markdown",
        "txt",
        "rst",
        "text",
        "pdf",
        "docx",
        "doc",
        "odt",
        "rtf",
        "html",
        "htm",
        "org",
    }
)
_NESTED_README_STEM = re.compile(r"^(?:read[ _-]?me|lees[ _-]?mij)(?:[ _.-].*)?$", re.IGNORECASE)
_NESTED_JUNK_NAMES = frozenset({"__macosx", ".ds_store", "thumbs.db", "desktop.ini"})
_NESTED_JUNK_ENDINGS = (".tmp", ".bak", ".swp", ".part", ".crdownload")
_NESTED_VENDOR_DIRS = frozenset({"node_modules", "vendor", "site-packages", "venv", ".venv"})


@dataclass(frozen=True)
class NestedArchiveReadme:
    """A candidate README discovered by filename inside a nested archive (contents unchecked)."""

    archive: str
    member: str
    ext: str
    depth: int


@dataclass(frozen=True)
class NestedArchiveInfo:
    """Bounded inventory summary of one archive file sitting inside a data package."""

    rel: str
    suffix: str
    compressed: bool
    status: str  # "ok", "encrypted", "unreadable", or "limit_exceeded"
    n_files: int = 0
    n_skipped: int = 0
    readmes: tuple[NestedArchiveReadme, ...] = ()
    detail: str = ""


def _archive_suffix(name: str) -> str:
    """Longest matching archive suffix from :data:`ARCHIVE_SUFFIXES`, or ``""``."""
    low = name.lower()
    for suffix in sorted(ARCHIVE_SUFFIXES, key=len, reverse=True):
        if low.endswith(suffix):
            return suffix
    return ""


def _is_nested_junk(parts: tuple[str, ...]) -> bool:
    for part in parts:
        low = part.lower()
        if (
            part.startswith((".", "~$", ".~lock", ".#"))
            or low in _NESTED_JUNK_NAMES
            or part.endswith("~")
            or low.endswith(_NESTED_JUNK_ENDINGS)
        ):
            return True
    return False


def _readme_ext_rank(ext: str) -> int:
    return {"md": 0, "markdown": 0, "txt": 1, "": 1}.get(
        ext, 2 if ext in ("rst", "text", "org") else 3
    )


def _match_nested_readme(archive_rel: str, member_rel: str) -> NestedArchiveReadme | None:
    parts = PurePosixPath(member_rel).parts
    if not parts:
        return None
    name = parts[-1]
    stem = name.rsplit(".", 1)[0] if "." in name.lstrip(".") else name
    ext = name.rsplit(".", 1)[1].lower() if "." in name.lstrip(".") else ""
    if ext not in _NESTED_README_EXTS:
        return None
    if not _NESTED_README_STEM.match(stem):
        return None
    return NestedArchiveReadme(
        archive=archive_rel,
        member=member_rel,
        ext=ext,
        depth=len(parts) - 1,
    )


def _rank_nested_readmes(candidates: list[NestedArchiveReadme]) -> tuple[NestedArchiveReadme, ...]:
    def key(item: NestedArchiveReadme) -> tuple[int, int, int, str]:
        parts = PurePosixPath(item.member).parts[:-1]
        in_vendor = 1 if any(p.lower() in _NESTED_VENDOR_DIRS for p in parts) else 0
        return (in_vendor, item.depth, _readme_ext_rank(item.ext), item.member.casefold())

    return tuple(sorted(candidates, key=key))


def _inspect_nested_zip(path: Path, rel: str, suffix: str) -> NestedArchiveInfo:
    from metacheck.archives.zip_peek import _zip_name

    try:
        packed = path.stat().st_size
        with zipfile.ZipFile(path) as zf:
            infos = zf.infolist()
    except (zipfile.BadZipFile, OSError, EOFError, NotImplementedError, RuntimeError):
        return NestedArchiveInfo(
            rel=rel,
            suffix=suffix,
            compressed=True,
            status="unreadable",
            detail="archive could not be opened",
        )
    if len(infos) > _NESTED_INVENTORY_MAX_MEMBERS:
        return NestedArchiveInfo(
            rel=rel,
            suffix=suffix,
            compressed=True,
            status="limit_exceeded",
            detail=f"more than {_NESTED_INVENTORY_MAX_MEMBERS:,} members",
        )
    declared = sum(i.file_size for i in infos)
    limits = _Limits()
    if declared > limits.nested_bytes or limits.over_ratio(declared, packed):
        return NestedArchiveInfo(
            rel=rel,
            suffix=suffix,
            compressed=True,
            status="limit_exceeded",
            detail="declared unpacked size exceeds inspection limits",
        )
    if any(i.flag_bits & 0x1 for i in infos):
        return NestedArchiveInfo(
            rel=rel,
            suffix=suffix,
            compressed=True,
            status="encrypted",
            detail="password-protected archive",
        )
    n_files = 0
    n_skipped = 0
    readmes: list[NestedArchiveReadme] = []
    seen: set[str] = set()
    for info in infos:
        if info.is_dir():
            continue
        name = _zip_name(info)
        member_rel = _safe_relpath(name)
        mode = info.external_attr >> 16
        mode_type = stat.S_IFMT(mode)
        if (
            member_rel is None
            or mode_type not in (0, stat.S_IFREG)
            or member_rel in seen
            or not _unpackable(member_rel, limits)
        ):
            n_skipped += 1
            continue
        seen.add(member_rel)
        parts = PurePosixPath(member_rel).parts
        if _is_nested_junk(parts):
            n_skipped += 1
            continue
        n_files += 1
        hit = _match_nested_readme(rel, member_rel)
        if hit is not None:
            readmes.append(hit)
    return NestedArchiveInfo(
        rel=rel,
        suffix=suffix,
        compressed=True,
        status="ok",
        n_files=n_files,
        n_skipped=n_skipped,
        readmes=_rank_nested_readmes(readmes),
    )


def _inspect_nested_tar(path: Path, rel: str, suffix: str) -> NestedArchiveInfo:
    compressed = suffix != ".tar"
    n_files = 0
    n_skipped = 0
    seen: set[str] = set()
    readmes: list[NestedArchiveReadme] = []
    limits = _Limits()
    members = 0
    declared = 0
    try:
        try:
            packed = path.stat().st_size
        except OSError:
            packed = 0
        with open(path, "rb") as raw:
            counting = _Counting(raw)
            with tarfile.open(fileobj=counting, mode="r|*") as tf:  # type: ignore[call-overload]
                for m in tf:
                    members += 1
                    if members > _NESTED_INVENTORY_MAX_MEMBERS:
                        return NestedArchiveInfo(
                            rel=rel,
                            suffix=suffix,
                            compressed=compressed,
                            status="limit_exceeded",
                            detail=f"more than {_NESTED_INVENTORY_MAX_MEMBERS:,} members",
                        )
                    if m.isdir():
                        continue
                    member_rel = _safe_relpath(m.name)
                    if (
                        member_rel is None
                        or not m.isfile()
                        or member_rel in seen
                        or not _unpackable(member_rel, limits)
                    ):
                        n_skipped += 1
                        continue
                    seen.add(member_rel)
                    declared += m.size
                    denom = packed if packed > 0 else counting.count
                    if declared > limits.nested_bytes or (
                        compressed and denom > 0 and limits.over_ratio(declared, denom)
                    ):
                        return NestedArchiveInfo(
                            rel=rel,
                            suffix=suffix,
                            compressed=compressed,
                            status="limit_exceeded",
                            detail="declared unpacked size exceeds inspection limits",
                        )
                    parts = PurePosixPath(member_rel).parts
                    if _is_nested_junk(parts):
                        n_skipped += 1
                        continue
                    n_files += 1
                    hit = _match_nested_readme(rel, member_rel)
                    if hit is not None:
                        readmes.append(hit)
    except (tarfile.TarError, OSError, EOFError, lzma.LZMAError, zlib.error):
        return NestedArchiveInfo(
            rel=rel,
            suffix=suffix,
            compressed=compressed,
            status="unreadable",
            detail="archive could not be opened",
        )
    return NestedArchiveInfo(
        rel=rel,
        suffix=suffix,
        compressed=compressed,
        status="ok",
        n_files=n_files,
        n_skipped=n_skipped,
        readmes=_rank_nested_readmes(readmes),
    )


def _scan_nested_archives(pkg: OpenedPackage) -> tuple[NestedArchiveInfo, ...]:
    files = pkg.files()
    if not len(files):
        return ()
    out: list[NestedArchiveInfo] = []
    for rel, path_str, name, in_base, hidden, link in zip(
        files["rel"].tolist(),
        files["path"].tolist(),
        files["name"].tolist(),
        files["in_base"].tolist(),
        files["hidden"].tolist(),
        files["link"].tolist(),
        strict=True,
    ):
        if not bool(in_base) or bool(hidden) or bool(link):
            continue
        suffix = _archive_suffix(str(name))
        if not suffix:
            continue
        full = pkg.root / str(path_str)
        if suffix == ".zip":
            out.append(_inspect_nested_zip(full, str(rel), suffix))
        else:
            out.append(_inspect_nested_tar(full, str(rel), suffix))
    return tuple(out)


@dataclass(frozen=True)
class AcquisitionProvenance:
    """How a data package was obtained and whether the inspected file set is complete.

    Captured when opening a folder, unpacking an archive, or downloading from a
    remote repository so reports and run records can explain differences between
    a local upload and a repository link (different versions, wrapper folders,
    skipped archive members, or truncated remote listings).
    """

    source_kind: str  # "folder", "archive", or "remote"
    source: str
    repository_kind: str | None = None
    requested_ref: str | None = None
    resolved_ref: str | None = None
    archive_size: int | None = None
    archive_sha256: str | None = None
    wrapper: str = ""
    skipped_members: tuple[str, ...] = ()
    declared_files: int | None = None
    fetched_files: int | None = None
    truncated_files: int | None = None
    skipped_remote: tuple[str, ...] = ()
    manifest_files: int = 0
    manifest_sha256: str | None = None

    @property
    def incomplete(self) -> bool:
        """Whether part of the source archive or remote deposit was not inspected."""
        if self.skipped_members or self.truncated_files is not None or self.skipped_remote:
            return True
        return (
            self.declared_files is not None
            and self.fetched_files is not None
            and self.fetched_files < self.declared_files
        )

    def as_dict(self) -> dict[str, Any]:
        """JSON-serializable representation for run records and diagnostics."""
        out: dict[str, Any] = {
            "source_kind": self.source_kind,
            "source": _clean_utf8(self.source),
            "wrapper": _clean_utf8(self.wrapper),
            "incomplete": self.incomplete,
            "manifest_files": self.manifest_files,
            "manifest_sha256": self.manifest_sha256,
        }
        if self.repository_kind is not None:
            out["repository_kind"] = self.repository_kind
        if self.requested_ref is not None:
            out["requested_ref"] = _clean_utf8(self.requested_ref)
        if self.resolved_ref is not None:
            out["resolved_ref"] = _clean_utf8(self.resolved_ref)
        if self.archive_size is not None:
            out["archive_size"] = self.archive_size
        if self.archive_sha256 is not None:
            out["archive_sha256"] = self.archive_sha256
        if self.skipped_members:
            out["skipped_members"] = [_clean_utf8(m) for m in self.skipped_members]
        if self.declared_files is not None:
            out["declared_files"] = self.declared_files
        if self.fetched_files is not None:
            out["fetched_files"] = self.fetched_files
        if self.truncated_files is not None:
            out["truncated_files"] = self.truncated_files
        if self.skipped_remote:
            out["skipped_remote"] = [_clean_utf8(m) for m in self.skipped_remote]
        return out

    def summary_lines(self) -> list[str]:
        """Short human-readable provenance and coverage notes for reports."""
        lines: list[str] = []
        if self.source_kind == "remote":
            repo = _safe_inline(self.repository_kind or "remote repository")
            ref = self.resolved_ref or self.requested_ref
            ref_part = f" (version/ref `{_safe_inline(ref)}`)" if ref else ""
            size_part = f", {_size(self.archive_size)}" if self.archive_size is not None else ""
            lines.append(f"Acquired from {repo}{ref_part}{size_part}.")
        elif self.source_kind == "archive":
            size_part = f" ({_size(self.archive_size)})" if self.archive_size is not None else ""
            lines.append(f"Unpacked from a local archive{size_part}.")
        else:
            lines.append("Inspected directly from a local folder.")
        if self.wrapper:
            lines.append(
                f"Single top-level archive folder `{_safe_inline(self.wrapper)}/` was stepped into."
            )
        if self.truncated_files is not None:
            if self.declared_files is not None:
                lines.append(
                    f"Incomplete remote coverage: only the first {self.truncated_files} of "
                    f"{self.declared_files} repository files were fetched."
                )
            else:
                lines.append(
                    f"Incomplete remote coverage: the repository download was capped at "
                    f"{self.truncated_files} files."
                )
        elif (
            self.declared_files is not None
            and self.fetched_files is not None
            and self.fetched_files < self.declared_files
        ):
            lines.append(
                f"Incomplete remote coverage: fetched {self.fetched_files} of "
                f"{self.declared_files} repository files."
            )
        if self.skipped_remote:
            shown = ", ".join(f"`{_safe_inline(m)}`" for m in self.skipped_remote[:5])
            more = (
                f" and {len(self.skipped_remote) - 5} more" if len(self.skipped_remote) > 5 else ""
            )
            lines.append(
                f"Incomplete remote coverage: {len(self.skipped_remote)} repository "
                f"entr{'y was' if len(self.skipped_remote) == 1 else 'ies were'} not downloadable "
                f"({shown}{more})."
            )
        if self.skipped_members:
            shown = ", ".join(f"`{_safe_inline(m)}`" for m in self.skipped_members[:5])
            more = (
                f" and {len(self.skipped_members) - 5} more"
                if len(self.skipped_members) > 5
                else ""
            )
            lines.append(
                f"Incomplete archive extraction: skipped {len(self.skipped_members)} unsafe or "
                f"unsupported archive member{'' if len(self.skipped_members) == 1 else 's'} "
                f"({shown}{more})."
            )
        return lines


def _sha256_file(path: Path) -> str | None:
    """Hex SHA-256 of *path* read in 1 MiB chunks, or ``None`` if unreadable."""
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            while chunk := fh.read(1 << 20):
                h.update(chunk)
    except OSError:
        return None
    return h.hexdigest()


def _manifest_digest(files: Any) -> tuple[int, str]:
    """Deterministic count and SHA-256 over the normalized ``in_base`` file listing."""
    if not len(files):
        return 0, hashlib.sha256(b"").hexdigest()
    in_base = files.loc[files["in_base"].astype(bool)]
    entries = sorted(
        (str(rel), int(size), bool(link))
        for rel, size, link in zip(in_base["rel"], in_base["size"], in_base["link"], strict=True)
    )
    h = hashlib.sha256()
    for rel, size, link in entries:
        h.update((json.dumps([rel, size, link], ensure_ascii=True) + "\n").encode("ascii"))
    return len(entries), h.hexdigest()


@dataclass
class OpenedPackage:
    """A data package ready to be listed.

    ``root`` is the folder on disk that holds everything (for an archive, the
    private folder it was extracted to). ``base`` is the folder the package's
    structure starts in, relative to ``root`` (``""`` for ``root`` itself, or
    the archive's single wrapper folder). ``source`` is what the user gave: a
    path, or a link (``remote``), in which case ``label`` is the repository's name.
    """

    source: str
    root: Path
    base: str = ""
    archive: bool = False
    skipped: tuple[str, ...] = ()
    label: str = ""
    remote: bool = False
    repository_kind: str | None = None
    requested_ref: str | None = None
    resolved_ref: str | None = None
    archive_size: int | None = None
    archive_sha256: str | None = None
    declared_files: int | None = None
    fetched_files: int | None = None
    truncated_files: int | None = None
    skipped_remote: tuple[str, ...] = ()
    _cache: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @property
    def base_dir(self) -> Path:
        """The folder the package's structure starts in."""
        return self.root / self.base if self.base else self.root

    @property
    def name(self) -> str:
        """A name for the package: the repository's, the wrapper folder's, else the folder's or archive's."""
        if self.label:
            return self.label
        if self.base:
            return PurePosixPath(self.base).name
        if not self.archive:
            return self.root.name  # resolved, so "." gives the folder's own name
        name = Path(self.source).name
        low = name.lower()
        for suffix in sorted(ARCHIVE_SUFFIXES, key=len, reverse=True):
            if low.endswith(suffix):
                return name[: -len(suffix)] or name
        return name

    def files(self) -> Any:
        """Every file of the package (see :func:`~metacheck.datapackage.list_files`)."""
        if "files" not in self._cache:
            from metacheck.datapackage._listing import list_files

            self._cache["files"] = list_files(self.root, base=self.base)
        return self._cache["files"]

    def dirs(self) -> Any:
        """Every folder of the package (see :func:`~metacheck.datapackage.list_dirs`)."""
        if "dirs" not in self._cache:
            from metacheck.datapackage._listing import list_dirs

            self._cache["dirs"] = list_dirs(self.root, base=self.base, files=self.files())
        return self._cache["dirs"]

    def provenance(self) -> AcquisitionProvenance:
        """Acquisition provenance and coverage metadata for this opened package."""
        if "provenance" not in self._cache:
            count, digest = _manifest_digest(self.files())
            source_kind = "remote" if self.remote else ("archive" if self.archive else "folder")
            source = (
                self.source if self.remote else os.path.abspath(os.path.expanduser(self.source))
            )
            self._cache["provenance"] = AcquisitionProvenance(
                source_kind=source_kind,
                source=source,
                repository_kind=self.repository_kind,
                requested_ref=self.requested_ref,
                resolved_ref=self.resolved_ref,
                archive_size=self.archive_size,
                archive_sha256=self.archive_sha256,
                wrapper=self.base,
                skipped_members=self.skipped,
                declared_files=self.declared_files,
                fetched_files=self.fetched_files,
                truncated_files=self.truncated_files,
                skipped_remote=self.skipped_remote,
                manifest_files=count,
                manifest_sha256=digest,
            )
        return cast("AcquisitionProvenance", self._cache["provenance"])

    def nested_archives(self) -> tuple[NestedArchiveInfo, ...]:
        """Bounded inventory of archive files contained inside this package (cached)."""
        if "nested_archives" not in self._cache:
            self._cache["nested_archives"] = _scan_nested_archives(self)
        return cast("tuple[NestedArchiveInfo, ...]", self._cache["nested_archives"])


def is_archive(path: str | os.PathLike[str]) -> bool:
    """Whether *path* names an archive type :func:`open_package` extracts."""
    low = os.fspath(path).lower()
    return any(low.endswith(s) for s in ARCHIVE_SUFFIXES)


@dataclass(frozen=True)
class _Limits:
    """The limits of one extraction (see :func:`open_package`)."""

    max_bytes: int = MAX_BYTES
    max_files: int = MAX_FILES
    max_ratio: float = MAX_RATIO
    max_depth: int = MAX_DEPTH
    #: called as the extraction goes (see :func:`unpack_package`); what it raises stops it
    check: Callable[[], None] | None = field(default=None, compare=False, repr=False)

    def tick(self) -> None:
        if self.check is not None:
            self.check()

    def too_many(self) -> PackageError:
        return PackageError(
            f"The archive holds more than {self.max_files:,} files", code="unpack_limit"
        )

    def too_big(self) -> PackageError:
        return PackageError(
            f"The archive is bigger than {_size(self.max_bytes)} when extracted",
            code="unpack_limit",
        )

    def bomb(self, what: str, produced: int, packed: int) -> PackageError:
        return PackageError(
            f"{what} expands to {_size(produced)} from {_size(packed)}, more than "
            f"{self.max_ratio:g} times its own size. That is what a zip bomb looks like, so it "
            "was not unpacked. If it is a real package, give its folder instead.",
            code="unpack_limit",
        )

    def over_ratio(self, produced: int, packed: int) -> bool:
        """Whether *produced* bytes from *packed* is a zip bomb's ratio (and large enough to matter)."""
        return produced > RATIO_FLOOR and produced > self.max_ratio * max(packed, 1)

    @property
    def nested_bytes(self) -> int:
        return min(self.max_bytes, MAX_NESTED)


def _size(n: float) -> str:
    """A byte count for a message: ``512 B``, ``3.2 MB``, ``20 GB``."""
    for unit, step in (("GB", 1024**3), ("MB", 1024**2), ("KB", 1024)):
        if n >= step:
            value = n / step
            return (
                f"{value:.0f} {unit}"
                if value >= 10
                else f"{value:.1f}".removesuffix(".0") + f" {unit}"
            )
    return f"{int(n)} B"


def _archive_limits(
    max_bytes: int | None = None,
    max_files: int | None = None,
    max_ratio: float | None = None,
    max_depth: int | None = None,
    check: Callable[[], None] | None = None,
) -> _Limits:
    return _Limits(
        setting("PACKAGE_MAX_UNPACKED", MAX_BYTES, "size") if max_bytes is None else max_bytes,
        setting("PACKAGE_MAX_FILES", MAX_FILES) if max_files is None else max_files,
        setting("PACKAGE_MAX_RATIO", MAX_RATIO, "float") if max_ratio is None else max_ratio,
        setting("PACKAGE_MAX_DEPTH", MAX_DEPTH) if max_depth is None else max_depth,
        check,
    )


def unpack_package(
    path: str | os.PathLike[str],
    dest: str | os.PathLike[str],
    *,
    max_bytes: int | None = None,
    max_files: int | None = None,
    max_ratio: float | None = None,
    max_depth: int | None = None,
    check: Callable[[], None] | None = None,
) -> OpenedPackage:
    """Unpack the archive at *path* directly into the existing or new folder *dest*.

    Applies the same safety guards and limits as :func:`open_package` (path traversal, links,
    device files, bytes, files, ratio, depth and nested bombs), without creating a temporary
    folder of its own: the caller owns *dest* and removes it when done. *check* is called
    before each member is unpacked, after each MiB written and before each file the nested
    check reads; what it raises stops the unpacking (a time limit, a client that went away).
    It should raise something other than an :class:`OSError`, which reads as a failure to
    unpack and becomes a :class:`PackageError`.
    """
    p = Path(path).expanduser()
    if not p.exists():
        raise PackageError(f"No folder or archive found at {os.fspath(path)}", code="not_found")
    if not p.is_file() or not is_archive(p):
        raise PackageError(
            f"{p.name} is neither a folder nor an archive "
            f"({', '.join(ARCHIVE_SUFFIXES)}). Give the package's folder, or a zip of it.",
            code="not_archive",
        )
    limits = _archive_limits(max_bytes, max_files, max_ratio, max_depth, check)
    target = Path(dest)
    target.mkdir(parents=True, exist_ok=True)
    skipped = _extract(p, target, limits)
    _scan_nested(target, limits)
    return OpenedPackage(
        source=os.fspath(path),
        root=target,
        base=_wrapper(target),
        archive=True,
        skipped=tuple(skipped),
        archive_size=p.stat().st_size,
        archive_sha256=_sha256_file(p),
    )


@contextlib.contextmanager
def open_package(
    path: str | os.PathLike[str],
    *,
    max_bytes: int | None = None,
    max_files: int | None = None,
    max_ratio: float | None = None,
    max_depth: int | None = None,
) -> Iterator[OpenedPackage]:
    """Open the folder or archive at *path* as a data package.

    A folder is used in place. An archive (:data:`ARCHIVE_SUFFIXES`) is
    extracted to a private temporary folder that is removed when the ``with``
    block ends. Raises :class:`PackageError` for a missing path, a file that is
    not a supported archive, or an archive over the limits: more than
    *max_files* members, more than *max_bytes* once extracted, more than
    *max_ratio* times its own size once extracted (a zip bomb; small archives
    are exempt), or members more than *max_depth* folders deep (those are
    skipped, not refused). A file inside the archive that is a zip container or
    a compressed stream is held to the same limits. A limit that is not given
    is the ``METACHECK_PACKAGE_*`` setting, or else the default (see
    :mod:`metacheck.datapackage._limits`).
    """
    p = Path(path).expanduser()
    if p.is_dir():
        yield OpenedPackage(source=os.fspath(path), root=p.resolve())
        return
    if not p.exists():
        raise PackageError(f"No folder or archive found at {os.fspath(path)}", code="not_found")
    if not is_archive(p):
        raise PackageError(
            f"{p.name} is neither a folder nor an archive "
            f"({', '.join(ARCHIVE_SUFFIXES)}). Give the package's folder, or a zip of it.",
            code="not_archive",
        )
    tmp = Path(tempfile.mkdtemp(prefix="metacheck-package-"))
    try:
        dest = tmp / "package"
        yield unpack_package(
            path,
            dest,
            max_bytes=max_bytes,
            max_files=max_files,
            max_ratio=max_ratio,
            max_depth=max_depth,
        )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _wrapper(root: Path) -> str:
    """The single top-level folder of an extracted archive, or ``""``."""
    entries = [e for e in os.scandir(root) if e.name not in _WRAPPER_IGNORED]
    if len(entries) != 1 or not entries[0].is_dir(follow_symlinks=False):
        return ""
    name = entries[0].name
    return "" if name.lower() in _COMPONENT_NAMES else name


def _safe_relpath(name: str) -> str | None:
    """A member name as a relative POSIX path, or ``None`` if it is unsafe.

    Backslashes count as separators (zips made on Windows use them). Absolute
    paths, drive letters and ``..`` components are unsafe.
    """
    rel = name.replace("\\", "/")
    if rel.startswith("/") or (len(rel) > 1 and rel[1] == ":"):
        return None
    parts = [part for part in rel.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        return None
    return "/".join(parts)


def _unpackable(rel: str, limits: _Limits) -> bool:
    """Whether a member's path is one to unpack: not too long, not too deep, no control characters.

    Such a path is what a file system refuses or a program trips over, so the member is skipped
    and listed, like an unsafe one.
    """
    parts = rel.split("/")
    if len(parts) > limits.max_depth or len(rel.encode("utf-8", "replace")) > MAX_PATH:
        return False
    if any(len(part.encode("utf-8", "replace")) > MAX_NAME for part in parts):
        return False
    return not any(ord(ch) < 32 or ord(ch) == 127 for ch in rel)


def _extract(archive: Path, dest: Path, limits: _Limits) -> list[str]:
    low = archive.name.lower()
    try:
        if low.endswith(".zip"):
            return _extract_zip(archive, dest, limits)
        return _extract_tar(archive, dest, limits)
    except (zipfile.BadZipFile, tarfile.TarError, EOFError, lzma.LZMAError, zlib.error) as exc:
        raise PackageError(
            f"{archive.name} cannot be read as an archive: {exc}", code="not_archive"
        ) from exc
    except NotImplementedError as exc:  # a zip compression method the standard library lacks
        raise PackageError(
            f"{archive.name} uses a compression method that is not supported", code="not_archive"
        ) from exc
    except OSError as exc:  # no space left, a name the file system refuses, a name used twice
        raise PackageError(
            f"{archive.name} cannot be unpacked: {exc.strerror or exc}", code="unpack_limit"
        ) from exc


def _check_space(dest: Path, needed: int) -> None:
    """Refuse an archive that cannot fit: better now than half way through."""
    try:
        free = shutil.disk_usage(dest).free
    except OSError:
        return
    if needed + FREE_MARGIN > free:
        raise PackageError(
            f"The archive expands to {_size(needed)}, and there is only {_size(free)} of free "
            "space to unpack it in",
            code="unpack_limit",
        )


def _extract_zip(archive: Path, dest: Path, limits: _Limits) -> list[str]:
    from metacheck.archives.zip_peek import _zip_name

    skipped: list[str] = []
    packed = archive.stat().st_size
    with zipfile.ZipFile(archive) as zf:
        infos = zf.infolist()
        if len(infos) > limits.max_files:
            raise limits.too_many()
        declared = sum(i.file_size for i in infos)
        if declared > limits.max_bytes:
            raise limits.too_big()
        if limits.over_ratio(declared, packed):
            raise limits.bomb("The archive", declared, packed)
        if any(i.flag_bits & 0x1 for i in infos):
            raise PackageError(
                "The archive is password-protected, and an encrypted package cannot be checked. "
                "Give an unencrypted copy.",
                code="not_archive",
            )
        _check_space(dest, declared)
        written = 0
        seen: set[str] = set()
        for info in infos:
            limits.tick()
            name = _zip_name(info)
            if info.is_dir() and _is_root_dir_entry(name):
                continue
            rel = _safe_relpath(name)
            mode = info.external_attr >> 16
            if rel is None or stat.S_ISLNK(mode) or not _unpackable(rel, limits) or rel in seen:
                skipped.append(name)
                continue
            seen.add(rel)
            out = dest / rel
            if info.is_dir():
                out.mkdir(parents=True, exist_ok=True)
                continue
            out.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(out, "wb") as dst:
                # the declared sizes were checked; count what is really written too
                while chunk := src.read(1 << 20):
                    written += len(chunk)
                    if written > limits.max_bytes:
                        raise limits.too_big()
                    dst.write(chunk)
                    limits.tick()
    return skipped


class _Counting:
    """A file that counts the bytes read from it: how much of a compressed tar is used so far."""

    def __init__(self, raw: IO[bytes]) -> None:
        self.raw = raw
        self.count = 0

    def read(self, size: int = -1) -> bytes:
        data = self.raw.read(size)
        self.count += len(data)
        return data

    def __getattr__(self, name: str) -> Any:
        return getattr(self.raw, name)


def _extract_tar(archive: Path, dest: Path, limits: _Limits) -> list[str]:
    """Unpack a tar as a stream, counting members, bytes and the ratio as they go by."""
    from metacheck.archives.tar_peek import _utf8_names

    skipped: list[str] = []
    _check_space(dest, 0)
    members = 0
    declared = 0
    written = 0
    seen: set[str] = set()
    with open(archive, "rb") as raw:
        counting = _Counting(raw)
        with tarfile.open(fileobj=counting, mode="r|*") as tf:  # type: ignore[call-overload]
            for m in tf:
                limits.tick()
                members += 1
                if members > limits.max_files:
                    raise limits.too_many()
                name = _utf8_names([m.name])[0]
                if m.isdir() and _is_root_dir_entry(name):
                    continue
                rel = _safe_relpath(name)
                if (
                    rel is None
                    or not (m.isfile() or m.isdir())
                    or not _unpackable(rel, limits)
                    or rel in seen
                ):
                    skipped.append(name)
                    continue
                seen.add(rel)
                out = dest / rel
                if m.isdir():
                    out.mkdir(parents=True, exist_ok=True)
                    continue
                declared += m.size  # a sparse file's size is what it expands to
                if declared > limits.max_bytes:
                    raise limits.too_big()
                out.parent.mkdir(parents=True, exist_ok=True)
                src = tf.extractfile(m)
                if src is None:
                    skipped.append(name)
                    continue
                with src, open(out, "wb") as dst:
                    while chunk := src.read(1 << 20):
                        written += len(chunk)
                        if written > limits.max_bytes:
                            raise limits.too_big()
                        if limits.over_ratio(written, counting.count):
                            raise limits.bomb("The archive", written, counting.count)
                        dst.write(chunk)
                        limits.tick()
        _check_space(dest, 0)
    return skipped


# -- what is inside the package -------------------------------------------------------------


def _scan_nested(root: Path, limits: _Limits) -> None:
    """Refuse a package that holds a nested bomb: a file that expands past the limits when the checks read it.

    The checks open a file inside the package as a zip when it is an ``.xlsx``, ``.ods`` or
    ``.docx`` (they read its parts into memory), and as a gzip, bzip2 or xz stream when it is an
    ``.rds`` or ``.RData``. A small file of either kind can expand to many gigabytes, so the
    extractor looks at them, by what they start with (not by their name): the sizes a zip says
    it holds are read from its listing (nothing is unpacked), and a stream is decompressed up to
    ``PROBE_BYTES``, and no more than ``PROBE_BUDGET`` for all of them. Only a package that was
    unpacked from an archive is looked at: a folder is the person's own.
    """
    budget = PROBE_BUDGET
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            limits.tick()
            path = Path(dirpath) / name
            try:
                packed = path.stat().st_size
                if packed < 18:
                    continue
                with open(path, "rb") as fh:
                    head = fh.read(6)
            except OSError:
                continue
            rel = path.relative_to(root).as_posix()
            if head[:4] in (b"PK\x03\x04", b"PK\x05\x06"):
                _check_nested_zip(path, rel, packed, limits)
            elif budget > 0 and (
                head[:2] == b"\x1f\x8b" or head[:3] == b"BZh" or head[:6] == b"\xfd7zXZ\x00"
            ):
                budget -= _probe_stream(path, rel, head, limits)


def _check_nested_zip(path: Path, rel: str, packed: int, limits: _Limits) -> None:
    try:
        with zipfile.ZipFile(path) as zf:
            infos = zf.infolist()
    except (zipfile.BadZipFile, OSError, EOFError):
        return  # the checks that read it say it is damaged
    declared = sum(i.file_size for i in infos)
    if len(infos) > limits.max_files:
        raise PackageError(
            f"{rel} is itself an archive with more than {limits.max_files:,} files",
            code="unpack_limit",
        )
    if declared > limits.nested_bytes:
        raise PackageError(
            f"{rel} is itself an archive that expands to {_size(declared)}, more than the "
            f"{_size(limits.nested_bytes)} the checks open, so the package was not checked. "
            "Give the package's folder instead.",
            code="unpack_limit",
        )
    if limits.over_ratio(declared, packed):
        raise limits.bomb(rel, declared, packed)


def _probe_stream(path: Path, rel: str, head: bytes, limits: _Limits) -> int:
    """Decompress the start of a gzip, bzip2 or xz file; the bytes that came out."""

    def opener(stream: Any) -> Any:
        if head[:2] == b"\x1f\x8b":
            return gzip.GzipFile(fileobj=stream)
        return bz2.BZ2File(stream) if head[:3] == b"BZh" else lzma.LZMAFile(stream)

    produced = 0
    try:
        with open(path, "rb") as raw:
            counting = _Counting(raw)
            with opener(counting) as stream:
                while produced < PROBE_BYTES and (chunk := stream.read(1 << 20)):
                    produced += len(chunk)
                    if produced > PROBE_FLOOR and produced > limits.max_ratio * max(
                        counting.count, 1
                    ):
                        raise limits.bomb(rel, produced, counting.count)
    except (OSError, EOFError, lzma.LZMAError, zlib.error):
        pass  # a damaged stream: the checks that read it say so
    return produced
