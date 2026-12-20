"""Python parity helpers for tortured_phrases and db-pps (twin of parity_helpers.R)."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]


def tp_fixture_csv() -> str:
    return str(ROOT / "tests" / "mod_tortured_phrases" / "fixtures" / "pps_sample.csv")


def tp_seed_pps(source_kind: str = "pps", date_str: str = "2026-04-01") -> Any:
    import metacheck.db.pps as pps

    d = tempfile.mkdtemp(prefix="pps_py_")
    os.environ["METACHECK_DATA_DIR"] = d
    df = pps._pps_read_csv(tp_fixture_csv())
    df.attrs["date"] = dt.date.fromisoformat(date_str)
    urls = {
        "pps": pps.PPS_TORTURED_URL,
        "snapshot": "https://raw.githubusercontent.com/scienceverse/snapshots/data/databases/pps/tortured.csv",
        "backup": "https://raw.githubusercontent.com/scienceverse/problematic-paper-screener-backup/main/data/tortured.csv",
    }
    df.attrs["source"] = urls[source_kind]
    pps._write_pps(df, Path(d) / pps._PPS_FILENAME)
    with pps._CACHE_LOCK:
        pps._CACHE_SIG = None
        pps._CACHE_VAL = None
    return df


def tp_paper(texts: list[str], id: str = "p1", source_kind: str = "pps") -> Any:
    import metacheck as pc

    tp_seed_pps(source_kind=source_kind)
    p = pc.test_paper(texts)
    p.info["paper_id"] = id
    p.text["paper_id"] = id
    return p


def tp_paperlist(papers_spec: dict[str, list[str]], source_kind: str = "pps") -> Any:
    import metacheck as pc

    tp_seed_pps(source_kind=source_kind)
    ps = []
    for pid, texts in papers_spec.items():
        p = pc.test_paper(texts)
        p.info["paper_id"] = pid
        p.text["paper_id"] = pid
        ps.append(p)
    return pc.PaperList(ps)


def tp_report_tables(texts: list[str], id: str = "p1", source_kind: str = "pps") -> list[Any]:
    import metacheck as pc
    from metacheck.report.blocks import ReportTable

    p = tp_paper(texts, id=id, source_kind=source_kind)
    mo = pc.module_run(p, "tortured_phrases")
    rep = mo.report if isinstance(mo.report, list) else [mo.report]
    return [b.data for b in rep if isinstance(b, ReportTable)]
