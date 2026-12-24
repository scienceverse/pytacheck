"""Python side of the cases with snapshots in ``parity/cases/sync_06124_registries.yaml``.

The R side is ``replay.R``, the tables are written by ``make_snapshots.py``.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any
from unittest import mock

import pandas as pd

import metacheck as pc
from metacheck.prereg import ctgov, prospero, readers
from metacheck.prereg.ictrp import ictrp_info
from metacheck.utils import local_options
from tests.mod_prereg.parity_support import plist, tp

SNAPSHOTS = Path(__file__).resolve().parent / "snapshots"
READERS: dict[str, Callable[..., pd.DataFrame]] = {
    "ctgov": ctgov.ctgov_info,
    "ictrp": ictrp_info,
    "prospero": prospero.prospero_info,
}


def link_without_address() -> Any:
    """A paper that names two trials and has a link without an address."""
    paper = pc.test_paper(
        "The trials were registered (NCT99999901, NCT99999903).",
        ["https://clinicaltrials.gov/study/NCT99999901", "https://example.org"],
    )
    paper["url"].loc[1, "href"] = None
    return paper


@contextlib.contextmanager
def _not_asked(**options: Any) -> Iterator[list[str]]:
    """No registry is asked: the numbers that would be are kept, and never found."""
    asked: list[str] = []

    def prospero_fetch(id: str) -> str:
        asked.append(id)
        return "not found on PROSPERO"

    def ctgov_fetch(ids: Sequence[str]) -> dict[str, Any]:
        asked.extend(ids)
        return {}

    readers._prereg_session_clear()
    with (
        local_options({"metacheck.prereg.wait": 0, "metacheck.snapshot.url": False, **options}),
        mock.patch.object(prospero, "_prospero_fetch", prospero_fetch),
        mock.patch.object(ctgov, "_ctgov_fetch", ctgov_fetch),
    ):
        yield asked
    readers._prereg_session_clear()


def read_local(
    registry: str,
    ids: Sequence[str | None] | Mapping[str, Sequence[str]],
    folder: str | Path = SNAPSHOTS / "local",
) -> dict[str, Any]:
    """``<registry>_info()`` with the snapshots a user has on their computer."""
    given = pd.DataFrame(ids) if isinstance(ids, Mapping) else ids
    with _not_asked(**{"metacheck.snapshot.dir": str(folder)}) as asked:
        return {"info": READERS[registry](given), "asked": asked}


def check_local(papers: Mapping[str, str]) -> Any:
    """``prereg_check`` on test papers (id -> text) with the same snapshots."""
    made = [tp([], paper_id, [text]) for paper_id, text in papers.items()]
    with _not_asked(**{"metacheck.snapshot.dir": str(SNAPSHOTS / "local")}):
        return pc.module_run(made[0] if len(made) == 1 else plist(*made), "prereg_check")


def read_online(registry: str, ids: Sequence[str]) -> dict[str, Any]:
    """``<registry>_info()`` with the online snapshots, as R data files (see ``replay.R``)."""
    from metacheck.datacheck._files_rdata import r_frame_to_pandas, read_rds

    folder = SNAPSHOTS / "online"
    files: list[str] = []

    def part(rel: str, key: Callable[..., Any], *_: Any, **__: Any) -> pd.DataFrame:
        files.append(rel)
        table = r_frame_to_pandas(read_rds((folder / rel).with_suffix(".rds")))
        return table.assign(key=pd.Series(key(table["id"].tolist()), dtype="string"))

    manifest = json.loads((folder / "registries" / "manifest.json").read_text(encoding="utf-8"))
    with (
        _not_asked(
            **{"metacheck.snapshot.dir": None, "metacheck.snapshot.url": str(folder)}
        ) as asked,
        mock.patch.object(readers, "_prereg_snapshot_manifest", lambda **_: manifest),
        mock.patch.object(readers, "_prereg_snapshot_part", part),
    ):
        return {"info": READERS[registry](ids), "asked": asked, "files": files}
