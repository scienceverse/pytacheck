"""The ownership engine against R's goldens, apart from repo_check.

For each repo_check case read from a paper file, R's `ownership` table is the reference: the
citing text of each link in the main text (:func:`_own_text_context`) and, from R's own input
columns, each link's label and reason (:func:`_repo_ownership` then
:func:`_own_preregistrations`, with R's file list `table` and the registrations' source
projects, through which a registration's data are reached). The deposits' README text is not in
the golden table; none of these rows depends on one. The parity cases check the same table as
repo_check() makes it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from metacheck import read
from metacheck.archives.ownership import (
    _own_paper_facts,
    _own_preregistrations,
    _own_text_context,
    _paper_of,
    _repo_ownership,
)

ROOT = Path(__file__).resolve().parents[2]
GOLDEN = ROOT / "parity" / "golden" / "mod_repo_check"
FIX = "upstream/metacheck/tests/testthat/fixtures"
CASES = {
    "repo_check.demo": ["upstream/metacheck/inst/demos/to_err_is_human.json"],
    "repo_check.psychsci_demo": [
        f"{FIX}/psychsci/0956797613520608.json",
        f"{FIX}/psychsci/0956797614522816.json",
        f"{FIX}/psychsci/0956797614527830.json",
        "upstream/metacheck/inst/demos/to_err_is_human.json",
    ],
    "repo_check.bibr12.preprint": [f"{FIX}/bibr12/preprint.json"],
    "repo_check.bibr12.paperlist": [
        f"{FIX}/bibr12/preprint.json",
        f"{FIX}/bibr12/probe_docx.json",
        f"{FIX}/bibr12/full.json",
    ],
}
# a registration's source project (the OSF's `registered_from`; mocks/api.osf.io/v2/guids/48ncu.json),
# under which repo_check lists the registration's files
REG_PARENT = {"https://osf.io/48ncu": "https://osf.io/pngda"}


def _decode(v: dict[str, Any]) -> Any:
    if v.get("t") == "df":
        return pd.DataFrame({n: _decode(c) for n, c in zip(v["names"], v["v"], strict=True)})
    return v["v"]


def _ownership_table(o: Any) -> dict[str, Any] | None:
    if isinstance(o, dict):
        names = o.get("names") or []
        if o.get("t") == "df" and "ownership_reason" in names and "source" in names:
            return o
        o = list(o.values())
    if isinstance(o, list):
        for v in o:
            got = _ownership_table(v)
            if got is not None:
                return got
    return None


def _na(v: Any) -> Any:
    return None if v is None or (isinstance(v, float) and v != v) or v is pd.NA else v


@pytest.mark.parametrize("case", sorted(CASES))
def test_ownership_matches_r(case: str) -> None:
    golden = GOLDEN / f"{case}.json"
    files = [ROOT / f for f in CASES[case]]
    if not golden.exists() or not all(f.exists() for f in files):
        pytest.skip("golden or upstream fixture not available")
    table = _ownership_table(json.loads(golden.read_text()))
    assert table is not None and table["nrow"] > 0
    own = _decode(table)
    gold = json.loads(golden.read_text())
    files_v = gold["value"]["v"][gold["value"]["names"].index("table")] if "value" in gold else None
    r_files = _decode(files_v) if isinstance(files_v, dict) and files_v.get("t") == "df" else None
    paper = read([str(f) for f in files] if len(files) > 1 else str(files[0]))
    for pid in own["paper_id"].unique():
        p = _paper_of(paper, pid)
        exp = own[own["paper_id"] == pid].reset_index(drop=True)
        text = exp[exp["source"] == "text"]
        got = _own_text_context(p, list(dict.fromkeys(text["repo_url"])))
        for _, row in text.iterrows():
            g = got[got["repo_url"] == row["repo_url"]].iloc[0]
            for col in ("context", "sections", "cites_others", "cites_own"):
                a, b = _na(g[col]), _na(row[col])
                assert (bool(a) if b is not None and isinstance(b, bool) else a) == b, (
                    row["repo_url"],
                    col,
                )
        inputs = exp.drop(columns=["ownership", "ownership_group", "ownership_reason"])
        lab = _repo_ownership(inputs, _own_paper_facts(p))
        lab = _own_preregistrations(
            lab,
            r_files if r_files is not None else pd.DataFrame({"repo_url": [], "data_type": []}),
            REG_PARENT,
        )
        assert lab["ownership_reason"].tolist() == exp["ownership_reason"].tolist()
        assert lab["ownership"].tolist() == exp["ownership"].tolist()
        assert lab["ownership_group"].tolist() == exp["ownership_group"].tolist()
