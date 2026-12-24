"""Helpers for the parity cases in ``parity/cases/sync_06124_refs.yaml``.

The Python twin of ``tests/mod_ref_db/without_text.R``: papers whose references are not
linked to the text, and what the reports show of them.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pandas as pd

import metacheck as pc

FIXTURES = Path(__file__).resolve().parents[2] / "upstream/metacheck/tests/testthat/fixtures"


def fixture(*names: str) -> Any:
    """metacheck's test papers, read as metacheck's ``read()`` reads them."""
    paths = [FIXTURES / n for n in names]
    return pc.read(paths[0] if len(paths) == 1 else paths, schema_version=None)


def unlinked(p: Any, bib_id: Sequence[int] | None = None) -> Any:
    """*p* without the link between these references (default: all) and its text."""
    bib = p["bib"]
    drop = [bib_id is None or b in bib_id for b in bib["bib_id"].tolist()]
    text_id = [
        None if d or pd.isna(t) else int(t)
        for d, t in zip(drop, bib["text_id"].tolist(), strict=True)
    ]
    p["bib"] = bib.assign(text_id=pd.array(text_id, dtype="Int64"))
    return p


def shown(p: Any) -> pd.DataFrame:
    """Each reference as the report of a reference check shows it."""
    from metacheck.report.blocks import _ref_shown

    refs = pc.ref_table(p)
    return refs.loc[:, ["paper_id", "bib_id"]].assign(shown=_ref_shown(refs["text"], refs, p))


def listed(id: str = "listed", text: str = "Body.", **columns: Sequence[Any]) -> Any:
    """A paper whose references have no text, with these columns in its bib table."""
    p = pc.test_paper(text)
    p.paper_id = id
    bib = pd.DataFrame(
        {
            k: pd.array(list(v), dtype="Int64" if any(isinstance(x, int) for x in v) else "string")
            for k, v in columns.items()
        }
    )
    p["bib"] = bib.assign(
        bib_id=pd.array(range(1, len(bib) + 1), dtype="Int64"),
        text_id=pd.array([None] * len(bib), dtype="Int64"),
    )
    return p


def partly_known(id: str = "partly") -> Any:
    """References with different parts of their details, down to none."""
    return listed(
        doi=["10.1/a", "https://doi.org/10.1/b", None, None, "10.1/e", None],
        authors=["Smith, J.", "Smith, J.", "The Archive", None, "", None],
        year=[2016, None, 2015, 2014, None, None],
        title=["A title?", "Another title.", None, None, None, None],
        container=["Journal", None, None, "Book", None, None],
        id=id,
    )


def odd_details() -> Any:
    """Details as PDF files give them (see the R twin)."""
    return listed(
        doi=["doi: 10.1000/ABC.", "https://dx.doi.org/10.1000/x y", "n/a", " ", "10.1000/(a)b)"],
        authors=["  Müller, K. ", "O\u2019Brien, T.; Lee, S et al", "李, 明", "Anonymous,", "WHO"],
        year=["2019a", "in press", "n.d.", "", "1998"],
        title=[
            "What\n  works?",
            "Is it \u201creal\u201d?\u201d",
            "Wait!",
            "<i>E. coli</i> at p < .05",
            "Part 1:",
        ],
        container=["J. Test.", "Proc.  of\tTests", None, "NA", "Bulletin (WHO)"],
    )


def cites_replication(
    title: str,
    authors: str,
    container: str | None = "Evolutionary Psychology",
    text: str | None = None,
) -> Any:
    """The demo paper with one more reference, without a DOI: the replication that FLoRA has
    of the paper's second reference, by these details (and this text, if any)."""
    p = pc.demopaper()
    bib = p["bib"]
    text_id = None
    if text is not None:
        rows = p["text"]
        row = rows.loc[(rows["text_id"] == bib["text_id"].iloc[0]).to_numpy(dtype=bool)]
        text_id = int(rows["text_id"].max()) + 1
        p["text"] = pd.concat([rows, row.assign(text_id=text_id, text=text)], ignore_index=True)
    cited = bib.iloc[[0]].copy()
    values = {
        "bib_id": 6,
        "text_id": pd.NA if text_id is None else text_id,
        "doi": pd.NA,
        "title": title,
        "authors": authors,
        "container": pd.NA if container is None else container,
        "year": 2019,
    }
    for col, value in values.items():
        cited[col] = pd.array([value], dtype=bib[col].dtype)
    p["bib"] = pd.concat([bib, cited], ignore_index=True)
    return p


def the_replication() -> dict[str, Any]:
    """The title and the reference of that replication in FLoRA."""
    f = pc.FLoRA()
    f = f.loc[(f["doi_o"] == "10.1037/0003-066x.54.6.408").fillna(False).to_numpy(dtype=bool)]
    return {"title": f["title_r"].iloc[0], "ref": f["apa_ref_r"].iloc[0], "n": len(f)}


def matched(
    p: Any, bib_id: Sequence[int], doi: Sequence[str | None], service: str = "crossref"
) -> Any:
    """*p* with matched records for its references (``bib_match``)."""
    p["bib_match"] = pd.DataFrame(
        {
            "bib_id": pd.array(list(bib_id), dtype="Int64"),
            "service": pd.array([service] * len(bib_id), dtype="string"),
            "doi": pd.array(list(doi), dtype="string"),
        }
    )
    return p


def report_tables_of(p: Any, modules: Sequence[str]) -> list[pd.DataFrame]:
    """The data of the report tables of the last module of a chain."""
    from metacheck import utils
    from metacheck.report.blocks import ReportTable

    saved = utils.online
    utils.online = lambda *_a, **_k: False  # type: ignore[assignment]
    try:
        out = p
        for m in modules:
            out = pc.module_run(out, m)
    finally:
        utils.online = saved
    blocks = out.report if isinstance(out.report, list) else [out.report]
    return [b.data for b in blocks if isinstance(b, ReportTable)]
