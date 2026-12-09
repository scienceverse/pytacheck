"""Port of metacheck's tests/testthat/test-import-add-xml.R: add_xml() complements a paper with
another XML version of the same article (fixtures: tests/readers/make_add_xml_fixtures.py)."""

from __future__ import annotations

import shutil
import warnings
from pathlib import Path

import pandas as pd
import pytest

import metacheck as mc
from metacheck.io.add_xml import add_xml
from metacheck.papers.validate import paper_validate

FIX = Path(__file__).resolve().parent / "fixtures" / "add_xml"
PMC = FIX / "pmc" / "paper1.xml"
PUBLISHER = FIX / "publisher" / "paper1.xml"


def col(df: pd.DataFrame, name: str) -> list[object]:
    return [None if not isinstance(v, list) and pd.isna(v) else v for v in df[name].tolist()]


def quiet_read(path: Path | list[Path]) -> object:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return mc.read(path)


def test_add_xml_fills_what_a_paper_lacks(capsys: pytest.CaptureFixture[str]) -> None:
    # the publisher's version first: PubMed Central's fills it
    p = quiet_read(PUBLISHER)
    assert p.bib["doi"].isna().all()
    filled = add_xml(p, PMC)

    # text and what the paper had are unchanged
    pd.testing.assert_frame_equal(filled.text, p.text)
    assert col(filled.info, "ethics_statement") == ["Approved by board B."]
    assert col(filled.author, "orcid")[1] == col(p.author, "orcid")[1]
    assert len(filled.bib) == 2

    # references matched on title and year, in another order
    assert col(filled.bib, "doi") == ["10.1234/tj.2021.2", "10.1234/tj.2020.1"]
    assert col(filled.bib, "pmid") == [None, "111"]
    assert list(filled.funding["award_ids"].iloc[0]) == ["T-1"]
    assert len(filled.funding) == 2

    comp = filled.complement
    assert list(comp.columns) == ["table", "id", "column", "file"]
    # the path: the two versions have the same file name
    assert (comp["file"] == PMC.as_posix()).all()
    assert ((comp["table"] == "bib") & (comp["column"] == "doi")).sum() == 2
    assert paper_validate(filled)

    # PubMed Central's version first: the publisher's fills it
    p2 = add_xml(quiet_read(PMC), PUBLISHER)
    assert col(p2.info, "license_url") == ["https://creativecommons.org/licenses/by/4.0/"]
    assert col(p2.info, "ai_statement") == ["No AI was used."]
    assert col(p2.info, "ethics_statement") == ["Approved by board A."]
    assert "0000-0001-2345-6789" in col(p2.author, "orcid")[0]
    assert "0000-0002-1825-0097" in col(p2.author, "orcid")[1]
    assert col(p2.funding, "funder_doi")[0] == "10.13039/501100001659"
    assert col(p2.funding, "funder") == ["Test Foundation", "Second Fund"]
    assert col(p2.bib, "volume") == [None, "7"]
    assert ((p2.complement["table"] == "funding") & p2.complement["column"].isna()).any()

    # a second time adds nothing
    again = add_xml(p2, PUBLISHER)
    assert len(again.complement) == len(p2.complement)
    pd.testing.assert_frame_equal(again.funding, p2.funding)

    # a paper list: matched on paper_id, from files, from papers read, from a folder
    papers = quiet_read([PMC, FIX / "pmc" / "paper2.xml"])
    capsys.readouterr()
    both = add_xml(papers, [PUBLISHER, FIX / "unmatched" / "paper9.xml"])
    assert "1 of 2 XML files match no paper_id" in capsys.readouterr().err
    assert col(both["paper1"].info, "ai_statement") == ["No AI was used."]
    # a paper no file matches has an empty complement table
    assert len(both["paper2"].complement) == 0
    from_read = add_xml(papers, quiet_read(PUBLISHER))
    pd.testing.assert_frame_equal(
        from_read["paper1"].complement.iloc[:, :3], both["paper1"].complement.iloc[:, :3]
    )
    assert (from_read["paper1"].complement["file"] == "paper1.xml").all()
    from_dir = add_xml(papers, FIX / "publisher")
    pd.testing.assert_frame_equal(from_dir["paper1"].complement, both["paper1"].complement)


def test_add_xml_supplement_only_to_a_paper_that_lists_none() -> None:
    none, one_, other = (FIX / d / "p.xml" for d in ("supp_a", "supp_b", "supp_c"))
    if len(quiet_read(one_).supplement) != 1:
        pytest.skip("the made-up supplement is not read")
    # a paper without supplementary files gets the other version's, once each
    assert col(add_xml(quiet_read(none), other).supplement, "file_name") == [
        "sup-0001.docx",
        "sup-0002.csv",
    ]
    # a paper that lists files keeps its list
    assert col(add_xml(quiet_read(one_), other).supplement, "file_name") == ["s001.docx"]
    # a third version adds nothing to what the second gave
    assert len(add_xml(quiet_read(none), [one_, other]).supplement) == 1


def test_add_xml_does_not_fill_from_another_article() -> None:
    p = quiet_read(FIX / "other" / "a.xml")
    with pytest.warns(UserWarning, match="is not the article of paper 'a'"):
        out = add_xml(p, FIX / "other" / "b.xml")
    for name in list(p.keys()):  # Paper's own iteration is not over its names
        a, b = out[name], p[name]
        if isinstance(b, pd.DataFrame):
            pd.testing.assert_frame_equal(a, b)
        else:
            assert a == b
    assert len(out.complement) == 0
    assert list(out.complement.columns) == ["table", "id", "column", "file"]


def test_add_xml_always_gives_a_complement_table(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    a = FIX / "other" / "a.xml"
    p = quiet_read(a)

    def empty_log(x: object) -> bool:
        return isinstance(x.complement, pd.DataFrame) and len(x.complement) == 0

    # a file read() cannot read
    with pytest.warns(UserWarning, match="Could not read bad.xml"):
        out = add_xml(p, FIX / "other" / "bad.xml")
    assert empty_log(out)

    # no file at all
    assert empty_log(add_xml(p, []))

    # a paper list: a paper no file matches, and a file that matches no paper
    pl = quiet_read([a, FIX / "other" / "b.xml"])
    capsys.readouterr()
    out = add_xml(pl, FIX / "unmatched" / "paper9.xml")
    assert "1 of 1 XML files match no paper_id" in capsys.readouterr().err
    assert all(empty_log(x) for x in out)
    assert isinstance(out, mc.PaperList)

    # one paper of the list filled: the other still has its (empty) table
    a2 = tmp_path / "a.xml"
    shutil.copy(a, a2)
    out = add_xml(pl, a2)
    assert all(isinstance(x.complement, pd.DataFrame) for x in out)


def test_add_xml_needs_a_paper() -> None:
    with pytest.raises(ValueError, match="paper must be a paper or paperlist object"):
        add_xml("x", PMC)
    with pytest.raises(ValueError, match="xml must be file paths"):
        add_xml(quiet_read(PMC), 3)
