"""metacheck 0.5.2 tests of the reference modules (tests/testthat/test-module-ref.R)."""

from __future__ import annotations

import re
import warnings

import pandas as pd
import pytest

import metacheck as pc
import metacheck.db.replications as replications
import metacheck.papers.tables as tables
from metacheck.db.replications import FLoRA
from metacheck.report.blocks import ReportTable

SICI = "10.1002/(sici)1099-0771(199806)11:2<107::aid-bdm292>3.0.co;2-y"


def _refs(paper, doi, text):
    return lambda _paper: pd.DataFrame(
        {
            "paper_id": paper["paper_id"],
            "bib_id": list(range(1, len(doi) + 1)),
            "doi": pd.Series(doi, dtype="string"),
            "text": text,
        }
    )


def _run(monkeypatch, paper, doi, text):
    monkeypatch.setattr(tables, "ref_table", _refs(paper, doi, text))
    return pc.module_run(paper, "ref_replication")


def _fake_flora() -> pd.DataFrame:
    n = 7
    return pd.DataFrame(
        {
            "doi_o": [
                "10.1/orig",
                "10.1/orig",
                "10.1/orig",
                SICI,
                "10.1/twin",
                "10.1/twin",
                "10.1/asch",
            ],
            "apa_ref_o": ["Original"] * n,
            "doi_r": [
                "10.2/rep1",
                "10.2/rep2",
                "10.2/rep4",
                "10.2/rep3",
                "10.2/twin1",
                "10.2/twin2",
                "10.2/nauts",
            ],
            "apa_ref_r": [
                "Rep 1",
                "Jones, A., & Lee, B. (2021). A replication of the original effect in a new sample. J.",
                "Rep 4",
                "Rep 3",
                "Brown, A. (2020). Reproduction of a twin study in management science. M.",
                "Kim, B. (2021). Reproduction of a twin study in management science. M.",
                "Nauts, S. (2014). Forming Impressions of Personality. Social Psychology.",
            ],
            "url_r": [None] * n,
            "title_r": [
                "Rep one",
                "A replication of the original effect in a new sample",
                "Rep four",
                "Rep three",
                "Reproduction of a twin study in management science",
                "Reproduction of a twin study in management science",
                "Forming Impressions of Personality",
            ],
            "alt_identifier_r": ["10.3/pre1, 10.3/pre2"] + [None] * (n - 1),
            "outcome": ["failed"] * n,
            "outcome_quote": [None] * n,
            "type": ["replication"] * n,
        }
    ).astype("string")


def test_ref_replication_keeps_the_individual_reports_url(monkeypatch: pytest.MonkeyPatch) -> None:
    fl = FLoRA()
    has_url = fl["apa_ref_r"].str.contains(r"available at https?://\S+$", regex=True, na=False)
    row = fl[has_url].iloc[0]
    report_url = re.sub(r".*available at (https?://\S+)$", r"\1", row["apa_ref_r"])
    p = pc.test_paper("x")
    mo = _run(monkeypatch, p, [row["doi_o"]], ["original"])
    refs = mo.table.loc[mo.table["replication_doi"] == row["doi_r"], "replication_ref"]
    assert any(str(r).endswith(report_url) for r in refs)
    report = " ".join(x.data.to_csv() if isinstance(x, ReportTable) else str(x) for x in mo.report)
    assert f"href='{report_url}'" in report


def test_ref_replication_counts_a_replication_cited_by_any_of_its_dois(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fl = FLoRA()
    rpp = fl[
        (fl["doi_r"] == "10.1126/science.aac4716")
        & fl["alt_identifier_r"].str.match(r"^10\.17605/[^,]+$", na=False)
    ]
    counts = rpp["doi_o"].value_counts()
    orig = sorted(counts[counts >= 2].index)[0]
    rows = rpp[rpp["doi_o"] == orig]
    report_doi = str(rows["alt_identifier_r"].iloc[0])
    p = pc.test_paper("x")
    mo = _run(monkeypatch, p, [orig, report_doi.lower()], ["original", "report"])
    alts = mo.table["replication_alt"].dropna().tolist()
    assert rows["alt_identifier_r"].iloc[0] not in alts
    assert rows["alt_identifier_r"].iloc[1] in alts

    # the citing paper is a preprint listed in alt_identifier_r
    alt = fl["alt_identifier_r"]
    pick = (
        alt.str.match(r"^10\.31234/", na=False)
        & ~alt.str.contains(",", na=False)
        & fl["doi_r"].notna()
    )
    row = fl[pick].iloc[0]
    p["info"]["doi"] = "https://doi.org/" + row["alt_identifier_r"]
    mo = _run(monkeypatch, p, [row["doi_o"]], ["original"])
    assert row["doi_r"] not in mo.table["replication_doi"].dropna().tolist()


def test_ref_replication_matches_identifiers_and_titles_as_flora_writes_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p = pc.test_paper("x")
    monkeypatch.setattr(replications, "FLoRA", _fake_flora)
    mo = _run(
        monkeypatch,
        p,
        [
            "10.1/orig",
            "10.3/PRE2",
            None,
            SICI,
            "https://doi.org/10.1002/(sici)1099-0771(199806)11:2%3C107::aid-bdm292%3E3.0.co;2-y",
        ],
        [
            "original",
            "preprint",
            "Jones, A. & Lee, B. (2021). A Replication of the Original Effect in a New Sample. Journal of Tests, 1.",
            "Hsee",
            "Hsee again",
        ],
    )
    # rep1 is cited as its second alternative identifier; rep2 by its title and first author
    assert set(mo.table["replication_doi"]) == {"10.2/rep4", "10.2/rep3"}
    # an original cited twice, once percent-encoded, is one original with one replication
    assert (mo.table["replication_doi"] == "10.2/rep3").sum() == 2
    assert "We found 2 replications for 2 originals" in mo.summary_text
    assert mo.summary_table["replications"].tolist() == [2]

    # two reproductions with one title: the cited one is found by its first author
    mo = _run(
        monkeypatch,
        p,
        ["10.1/twin", None, None],
        [
            "original",
            "Brown, A. (2020). Reproduction of a twin study in management science. M.",
            "Lee, C. (2019). Reproduction of a twin study in management science. Working paper.",
        ],
    )
    assert mo.table["replication_doi"].tolist() == ["10.2/twin2"]

    # another version of the replication (a preprint with its own DOI) counts
    mo = _run(
        monkeypatch,
        p,
        ["10.1/orig", "10.31234/osf.io/abcde"],
        [
            "original",
            "Jones, A. (2020). A replication of the original effect in a new sample. PsyArXiv.",
        ],
    )
    assert "10.2/rep2" not in mo.table["replication_doi"].tolist()

    # the paper is the replication, with a DOI FLoRA does not list
    p["info"]["title"] = "A Replication of the Original Effect in a New Sample"
    p["info"]["doi"] = "10.5/published"
    mo = _run(monkeypatch, p, ["10.1/orig"], ["original"])
    assert "10.2/rep2" not in mo.table["replication_doi"].tolist()

    # a replication titled like its original is not cited by citing the original
    mo = _run(
        monkeypatch,
        p,
        ["10.1/asch"],
        ["Asch, S. E. (1946). Forming impressions of personality. JASP, 41, 258."],
    )
    assert mo.table["replication_doi"].tolist() == ["10.2/nauts"]


def test_reference_modules_run_on_a_paper_whose_reference_list_could_not_be_read() -> None:
    p = pc.test_paper("x")
    p["bib"] = pd.DataFrame({"bib_id": pd.Series([], dtype="Int64")})
    rt = tables.ref_table(p)
    assert len(rt) == 0
    assert list(rt.columns) == ["paper_id", "bib_id", "doi", "text"]
    assert pc.module_run(p, "ref_replication").traffic_light == "na"


def test_ref_accuracy_compares_dois_without_their_link(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("metacheck.utils.online", lambda *_a, **_k: False)
    p = pc.demopaper()
    bib = p["bib"]
    has_doi = [not pd.isna(d) and d != "" for d in bib["doi"]]
    ok = bib["bib_id"].isin(p["bib_match"]["bib_id"]) & pd.Series(has_doi, index=bib.index)
    k = ok[ok].index[0]
    bid = bib.loc[k, "bib_id"]

    def mismatch(paper):
        t = pc.module_run(paper, "ref_accuracy").table
        return t.loc[t["bib_id"] == bid, "doi_mismatch"].iloc[0]

    assert not mismatch(p)
    p["bib"].loc[k, "doi"] = "https://doi.org/" + str(bib.loc[k, "doi"]).upper()
    assert not mismatch(p)
    p["bib"].loc[k, "doi"] = "https://doi.org/10.1234/another"
    assert mismatch(p)

    # a year that is no number ("in press") is not a mismatch, and gives no warning
    p = pc.demopaper()
    p["bib"]["year"] = p["bib"]["year"].astype("string")
    p["bib"].loc[k, "year"] = "in press"
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        t = pc.module_run(p, "ref_accuracy").table
    assert t.loc[t["bib_id"] == bid, "year_mismatch"].iloc[0] is not True


def test_ref_miscitation_without_a_cited_listed_paper() -> None:
    paper = pc.demopaper()
    db = pd.DataFrame({"doi": ["10.1234/not.cited"], "reftext": ["Ref"], "warning": ["Warn"]})
    mo = pc.module_run(paper, "ref_miscitation", db=db)
    assert mo.traffic_light == "na"
    assert len(mo.table) == 0

    # two references with the same DOI: the lowest bib_id is reported
    test_doi = "10.1037/0003-066x.54.6.408"
    paper["bib"].loc[paper["bib"]["bib_id"].isin([2, 4]), "doi"] = test_doi
    db = pd.DataFrame({"doi": [test_doi], "reftext": ["Ref"], "warning": ["Warn"]})
    mo = pc.module_run(paper, "ref_miscitation", db=db)
    assert mo.summary_table[f"miscite_{test_doi}"].tolist() == [2]
