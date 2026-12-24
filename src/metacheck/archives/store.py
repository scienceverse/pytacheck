"""Which downloaded files to keep, to run the checks again without downloading (port of
``R/repo-store.R``)."""

from __future__ import annotations

import os
from collections.abc import Iterator

import numpy as np
import pandas as pd

__all__ = ["repo_files_to_store"]


def _folders(path: str) -> Iterator[str]:
    """The folders *path* lies in, the innermost first."""
    while path := path.rpartition("/")[0]:
        yield path


def _file_size(path: str) -> float:
    try:
        return float(os.path.getsize(path))
    except OSError:  # (a link to nothing)
        return np.nan


def _code_lines(path: str) -> list[str]:
    from metacheck.codecheck.core import code_read

    try:
        return code_read(path)
    except Exception:  # (a file that cannot be read names nothing)
        return []


def repo_files_to_store(dir: str | os.PathLike[str]) -> pd.DataFrame:
    """Choose the downloaded files to store (port of ``repo_files_to_store()``).

    Which files of a folder of downloads are needed to run metacheck's checks on them again
    without downloading anything: the files a check downloads, and the files the code reads. The
    folder is the session folder of downloads (the option ``metacheck.repo_cache.session_dir``) or
    the downloaded-repository cache (:func:`~metacheck.archives.download.repo_cache_dir`), with a
    folder per repository. Left out are:

    * images, sound, video and documents that the code does not name, other than readmes and
      codebooks. They come with a repository that is downloaded as one archive (GitHub, GitLab,
      Dryad, a GitHub repository connected to an OSF project) or with an archive in a repository;
      from a host that sends files one by one they are downloaded only when the code names them. A
      name in a call that saves a file does not count, as the code makes that file itself
      (``ggsave("Figure1.png")``).
    * files a program adds (macOS's ``__MACOSX`` copies, ``.DS_Store``, version control) and
      installed software (``node_modules``, ``site-packages``, ``renv/library`` and similar
      folders), which no check reads, as
      :func:`~metacheck.archives.archive_pack.repo_archive_pack` leaves them out.
    * the whole copy of an archive in ``.archive_members/`` when the files unpacked from it are there
      (``.archive_members/<name>.contents/``): a later run uses the unpacked files and does not need
      the copy. A copy from which nothing was unpacked is kept.
    * the files unpacked into ``<archive>.contents/`` from an archive that is there itself: a later
      run unpacks the archive again, where without it the archive would be downloaded again.

    Nothing is removed: the function only says which files to store.

    Returns a data frame with one row per file: ``path`` (relative to *dir*), ``size`` (bytes),
    ``store`` (``True`` for a file to store) and ``reason`` (why a file is left out; missing for a
    file to store).
    """
    from metacheck.archives._useless import useless_file_kind
    from metacheck.archives.archive_pack import _list_files
    from metacheck.archives.download import _MEDIA_RX
    from metacheck.archives.zip_peek import _in_installed_software_folder
    from metacheck.codecheck.core import code_lang
    from metacheck.datacheck.files import _data_doc_role
    from metacheck.repro.layout import _repro_code_names

    if not isinstance(dir, str | os.PathLike) or not os.path.isdir(dir):
        raise ValueError("`dir` must be a folder")
    top = os.fspath(dir)
    paths = _list_files(top)

    names = [p.rpartition("/")[2] for p in paths]
    kinds = useless_file_kind(paths)
    software = _in_installed_software_folder(paths)

    # the archives that are there with files unpacked from them (an archive that could not be
    # unpacked leaves an empty folder)
    with_files: set[str] = set()
    for p in paths:
        for folder in _folders(p):
            if folder in with_files:
                break
            with_files.add(folder)
    archives = {
        p
        for p, kind, installed in zip(paths, kinds, software, strict=True)
        if f"{p}.contents" in with_files and kind is None and not installed
    }
    copies = {a for a in archives if os.path.basename(os.path.dirname(a)) == ".archive_members"}
    of_stored = {f"{a}.contents" for a in archives - copies}

    reasons: list[str | None] = []
    for p, kind, installed in zip(paths, kinds, software, strict=True):
        if p in copies:
            why = "a copy of an archive whose unpacked files are stored"
        elif of_stored and any(f in of_stored for f in _folders(p)):
            why = "unpacked from an archive that is stored"
        elif kind is not None:
            why = f"not for a repository ({kind})"
        elif installed:
            why = "installed software (a folder such as node_modules)"
        else:
            why = None
        reasons.append(why)

    media = [i for i, why in enumerate(reasons) if why is None and _MEDIA_RX.search(names[i])]
    roles = _data_doc_role([names[i] for i in media])
    media = [i for i, r in zip(media, roles, strict=True) if r not in ("readme", "codebook")]
    if media:
        # the code of all files, those of a stored archive's unpacked folder too
        code = [
            line
            for p, lang, kind, installed in zip(
                paths, code_lang(names), kinds, software, strict=True
            )
            if lang is not None and kind is None and not installed
            for line in _code_lines(os.path.join(top, p))
        ]
        for i, named in zip(media, _repro_code_names([names[i] for i in media], code), strict=True):
            if not named:
                reasons[i] = "image, sound, video or document the code does not read"

    return pd.DataFrame(
        {
            "path": pd.array(paths, dtype="string"),
            "size": np.array([_file_size(os.path.join(top, p)) for p in paths], dtype="float64"),
            "store": np.array([why is None for why in reasons], dtype=bool),
            "reason": pd.array(reasons, dtype="string"),
        }
    )
