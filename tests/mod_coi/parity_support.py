"""Python side of the statement parity cases (coi_check, funding_check, ethics_check).

R builds the same papers in the case's ``$expr``::

    {p <- test_paper(text); p$paper_id <- id; p$info$coi_statement <- "None."; p}
"""

from __future__ import annotations

from typing import Any

import pandas as pd

import metacheck as pc


def statement_paper(text: Any, paper_id: str | None = None, **info: Any) -> Any:
    """``test_paper(text)`` with *paper_id* and the given ``info`` fields set."""
    p = pc.test_paper(text)
    if paper_id is not None:
        p["paper_id"] = paper_id
    if info:
        tab = p.info.copy()
        for name, value in info.items():
            tab[name] = pd.Series([value] * len(tab), dtype=object)
        p["info"] = tab
    return p


def statement_papers(specs: list[dict[str, Any]]) -> Any:
    """A paper list of :func:`statement_paper` papers, one per spec (its keyword arguments)."""
    return pc.PaperList([statement_paper(**spec) for spec in specs])
