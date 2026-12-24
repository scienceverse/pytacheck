"""Every way to load and remove the corpora of a made-up repository.

For the parity cases papers_load.versions, papers_load.said.* and papers_remove.versions
(parity/cases/sync_06124_reading.yaml); the R twin is tests/io/corpus_cases.R. A downloaded
corpus holds two "papers" (or as many as corpus_message() asks for): the name of its file. A
cached one holds "cached <name>" twice.
"""

from __future__ import annotations

import contextlib
import functools
import itertools
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest import mock

import pandas as pd

from metacheck.io import corpus

FILES = ["joc", "joc_xml", "joc_xml_publisher", "jdm", "hssc_xml", "glasgow"]
FILES.append("glasgow_xml_europepmc")
NAMES = ["joc", "jdm", "hssc", "glasgow", "old", "nope", "joc_xml", "joc_xml_publisher"]
NAMES += ["glasgow_xml_europepmc", "old_xml"]
CACHED = ["", "joc", "joc joc_xml", "joc_xml_publisher", "jdm hssc_xml", "old"]
CACHED += ["old old_xml_publisher", "glasgow glasgow_xml_europepmc"]


@contextlib.contextmanager
def _repository(offline: list[bool], papers: int = 2) -> Iterator[tuple[Path, list[str]]]:
    """The made-up repository: the cache folder and the messages. Files are plain text here."""
    said: list[str] = []
    assets = corpus._release_assets_frame(
        [(f"{n}.rds", "x-2026-01-01", 1_000_000, f"https://example.org/{n}", None) for n in FILES]
    )

    def listed(_repo: str) -> pd.DataFrame:
        if offline[0]:
            raise ConnectionError("Could not reach GitHub API: offline")
        return assets

    with (
        tempfile.TemporaryDirectory() as tmp,
        mock.patch.multiple(
            corpus,
            _papers_cache_dir=lambda: Path(tmp),
            _papers_release_assets=listed,
            _download_asset=lambda entry, path: path.write_text(entry["name"][:-4]),
            _read_rds=lambda path: [Path(path).read_text()] * papers,
            _message=lambda text: said.append(text.replace(tmp, "<dir>")),
        ),
    ):
        yield Path(tmp), said


def _fill(folder: Path, cached: str) -> None:
    for file in folder.iterdir():
        file.unlink()
    for name in cached.split():
        (folder / f"{name}.rds").write_text(f"cached {name}")


def _row(call: Callable[[], Any], folder: Path, said: list[str]) -> list[Any]:
    """What *call* gives (None when it fails), the files that are cached then, the messages."""
    said.clear()
    value = None
    with contextlib.suppress(ValueError, ConnectionError):
        value = call()
    return [value, " ".join(sorted(f.stem for f in folder.iterdir())), "\n".join(said)]


def corpus_loads() -> pd.DataFrame:
    rows = []
    offline = [False]
    with _repository(offline) as (folder, said):
        for name, version, cached, how, offline[0] in itertools.product(
            NAMES, ["xml", "grobid"], CACHED, ["download", "cache", "overwrite"], [False, True]
        ):
            _fill(folder, cached)
            load = functools.partial(
                corpus.papers_load,
                name,
                cache=how != "download",
                overwrite=how == "overwrite",
                version=version,
            )
            value, kept, text = _row(load, folder, said)
            loaded = value[0] if value else None
            rows.append((name, version, cached, how, offline[0], loaded, kept, text))
    columns = ["name", "version", "cached", "how", "offline", "loaded", "kept", "said"]
    return pd.DataFrame(rows, columns=columns)


def corpus_message(papers: int, repo: str) -> str:
    """What ``papers_load("joc")`` says for a corpus of so many papers in this repository."""
    with _repository([False], papers) as (_, said):
        corpus.papers_load("joc", repo=repo)
        return "\n".join(said)


def corpus_removes() -> pd.DataFrame:
    rows = []
    with _repository([False]) as (folder, said):
        for name, cached in itertools.product(NAMES, CACHED):
            _fill(folder, cached)
            remove = functools.partial(corpus.papers_remove, name)
            rows.append((name, cached, *_row(remove, folder, said)))
    return pd.DataFrame(rows, columns=["name", "cached", "removed", "kept", "said"])
