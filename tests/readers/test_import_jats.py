"""Port of metacheck's tests/testthat/test-import-jats.R: reading JATS, Elsevier and Wiley XML."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest
from lxml import etree

import metacheck as mc
from metacheck.io.formats import read_xml_fulltext, xml_format
from metacheck.io.jats import (
    _jats_back_type,
    _jats_bibl,
    _jats_cals_tables,
    _jats_table_grid,
    _jats_table_tei,
    _statement_heading,
)
from metacheck.papers.validate import paper_validate

ROOT = Path(__file__).resolve().parents[2]
FORMATS = ROOT / "upstream" / "metacheck" / "tests" / "testthat" / "fixtures" / "formats"
DEMO_XML = ROOT / "upstream" / "metacheck" / "inst" / "demos" / "to_err_is_human.xml"

pytestmark = pytest.mark.filterwarnings("ignore")


def fmt(name: str) -> Path:
    return FORMATS / name


def write(tmp_path: Path, txt: str, name: str = "case.xml") -> Path:
    f = tmp_path / name
    f.write_text(txt + "\n", encoding="utf-8")
    return f


def one(df: pd.DataFrame, col: str, i: int = 0) -> object:
    v = df[col].iloc[i]
    return None if not isinstance(v, list) and pd.isna(v) else v


def col(df: pd.DataFrame, name: str) -> list[object]:
    return [None if not isinstance(v, list) and pd.isna(v) else v for v in df[name].tolist()]


@pytest.fixture(scope="module")
def jats() -> mc.Paper:
    return mc.read(fmt("jats_cases.xml"))


@pytest.fixture(scope="module")
def wiley() -> mc.Paper:
    return mc.read(fmt("wiley_cases.xml"))


@pytest.fixture(scope="module")
def elsevier() -> mc.Paper:
    return mc.read(fmt("elsevier_cases.xml"))


@pytest.fixture(scope="module")
def europepmc() -> mc.Paper:
    return mc.read(fmt("europepmc_cases.xml"))


def test_xml_format(tmp_path: Path) -> None:
    assert xml_format(DEMO_XML)["format"] == "tei"
    assert xml_format(fmt("apa.xml"))["format"] == "jats"
    assert xml_format(fmt("published.cermine.xml"))["format"] == "jats"
    assert xml_format(fmt("jats_cases.xml"))["format"] == "jats"
    assert "JATS" in xml_format(fmt("jats_cases.xml"))["doctype"]
    assert xml_format(fmt("elsevier_cases.xml"))["format"] == "elsevier"
    assert xml_format(fmt("wiley_cases.xml"))["format"] == "wiley"
    assert xml_format(fmt("preprint.pdf.tei.xml"))["format"] == "tei"

    other = write(tmp_path, '<?xml version="1.0"?><!-- <article> --><dataset><a/></dataset>')
    f = xml_format(other)
    assert f["format"] == "unknown"
    assert f["root"] == "dataset"
    with pytest.raises(Exception, match="dataset"):
        read_xml_fulltext(other)
    # metacheck's read() warns and gives no paper; pytacheck's read() raises
    with pytest.raises(Exception, match="not an XML format metacheck reads"):
        mc.read(other)


def test_jats_in_pmc_articleset(tmp_path: Path) -> None:
    """#741: JATS wrapped in efetch's <pmc-articleset>."""
    lines = fmt("jats_cases.xml").read_text(encoding="utf-8").splitlines()
    decl = [x for x in lines if x.startswith("<?xml")]
    rest = [x for x in lines if not x.startswith("<?xml")]
    wrapped = write(tmp_path, "\n".join([*decl, "<pmc-articleset>", *rest, "</pmc-articleset>"]))
    assert xml_format(wrapped)["format"] == "jats"
    p = mc.read(wrapped)
    assert isinstance(p, mc.Paper)
    assert col(p.author, "family") == ["Smith", "Jones"]
    assert col(p.bib, "bib_type")[:2] == ["journal_article", "book"]


def test_article_journal_is_a_journal_article(tmp_path: Path) -> None:
    """#740: publication-type="article-journal"."""
    f = write(
        tmp_path,
        "<article><front><article-meta><title-group>"
        "<article-title>Test</article-title></title-group></article-meta></front>"
        '<back><ref-list><ref id="r1"><element-citation publication-type="article-journal">'
        '<person-group person-group-type="author"><name><surname>Lee</surname>'
        "<given-names>D</given-names></name></person-group>"
        "<article-title>An earlier study</article-title><source>Earlier Journal</source>"
        "<year>2020</year><volume>10</volume><fpage>11</fpage><lpage>20</lpage>"
        "</element-citation></ref></ref-list></back></article>",
    )
    assert col(mc.read(f).bib, "bib_type") == ["journal_article"]


def test_jats_table_grid() -> None:
    table = etree.fromstring(
        '<table><thead><tr><th rowspan="2">Group</th><th colspan="2">Score &amp; <italic>SD</italic></th></tr>'
        "<tr><th>M</th><th>  SD  </th></tr></thead>"
        "<tbody><tr><td>A</td><td>p &lt; .05</td><td/></tr></tbody></table>"
    )
    grid = _jats_table_grid(table, {})
    assert grid == [
        ["Group", "Score & SD", "Score & SD"],
        ["Group", "M", "SD"],
        ["A", "p < .05", ""],
    ]
    assert _jats_table_tei(table, {}) == (
        "<table><row><cell>Group</cell><cell>Score &amp; SD</cell><cell>Score &amp; SD</cell></row>"
        "<row><cell>Group</cell><cell>M</cell><cell>SD</cell></row>"
        "<row><cell>A</cell><cell>p &lt; .05</cell><cell></cell></row></table>"
    )
    assert _jats_table_grid(etree.fromstring("<table/>"), {}) == []
    assert _jats_table_tei(etree.fromstring("<table/>"), {}) == ""


def test_funder_identifier_does_not_absorb_the_institution_name(tmp_path: Path) -> None:
    f = write(
        tmp_path,
        "<article><front><article-meta><title-group>"
        "<article-title>Test</article-title></title-group></article-meta></front>"
        "<body><sec><title>Funding</title><p><funding-source><institution-wrap>"
        '<institution-id institution-id-type="ror">https://ror.org/00abc1234</institution-id>'
        "<institution>Example Research Institute</institution>"
        "</institution-wrap></funding-source></p></sec></body></article>",
    )
    paper = mc.read(f)
    assert "https://ror.org/00abc1234 Example Research Institute" in col(paper.text, "text")
    assert mc.module_run(paper, "all_urls").table["url"].tolist() == ["https://ror.org/00abc1234"]


def test_structured_reference_text(tmp_path: Path) -> None:
    f = write(
        tmp_path,
        "<article><front><article-meta><title-group>"
        "<article-title>Test</article-title></title-group></article-meta></front>"
        '<back><ref-list><ref id="r1"><element-citation publication-type="journal">'
        '<person-group person-group-type="author"><name><surname>Smith</surname>'
        "<given-names>Doug M.</given-names></name><name><surname>O'Brien &amp; Sons</surname>"
        "<given-names>Rosie</given-names></name><collab>The Team</collab></person-group>"
        "<article-title>An earlier study</article-title><source>Earlier Journal</source>"
        "<year>2020</year><volume>10</volume></element-citation></ref></ref-list></back></article>",
    )
    p = mc.read(f)
    assert (
        "Doug M. Smith, Rosie O'Brien & Sons, The Team. (2020). An earlier study"
        in col(p.text, "text")[-1]
    )


def test_nlm_citation_type() -> None:
    def ref(attr: str) -> etree._Element:
        return etree.fromstring(
            f'<ref id="r1"><citation {attr}><person-group person-group-type="author">'
            "<name><surname>Smith</surname><given-names>J</given-names></name></person-group>"
            "<article-title>A title</article-title><source>Psychological Science</source>"
            "<year>2010</year></citation></ref>"
        )

    for attr in ('citation-type="journal"', 'publication-type="journal"'):
        assert '<title level="j">Psychological Science</title>' in _jats_bibl(ref(attr), "b0")


def test_read_jats(jats: mc.Paper) -> None:
    p = jats
    assert isinstance(p, mc.Paper)
    assert paper_validate(p)
    assert p.paper_id == "jats_cases"
    info = p.info
    assert one(info, "title") == "Reading publisher XML—a test: Cases from many publishers"
    assert one(info, "doi") == "10.1234/jtc.2026.001"
    assert one(info, "journal") == "Journal of Test Cases"
    assert [one(info, c) for c in ("volume", "issue", "first_page", "last_page")] == [
        "12",
        "2",
        "101",
        "120",
    ]
    assert one(info, "published_date") == "2026-03-05"
    assert one(info, "pmid") == "12345678"
    assert one(info, "license_url") == "https://creativecommons.org/licenses/by/4.0/"
    assert one(info, "input_format") == "jats"
    assert one(info, "file_name") == "jats_cases.xml"
    assert list(one(info, "keywords")) == ["JATS", "testing"]
    assert one(info, "abstract") == "We tested whether p values are read."

    assert "Test Foundation" in one(info, "funding_statement")
    assert "osf.io/abcde" in one(info, "data_availability")
    assert "no competing interests" in one(info, "coi_statement")
    types = set(col(p.section, "section_type"))
    assert {
        "funding",
        "data_availability",
        "coi",
        "author_contributions",
        "acknowledgment",
        "references",
    } <= types
    sec = p.section
    assert (sec.loc[sec["header"] == "Funding of Public Goods", "section_type"] != "funding").all()

    assert col(p.author, "family") == ["Smith", "Jones"]
    assert one(p.author, "email") == "anna.smith@example.org"
    assert one(p.author, "orcid") == "https://orcid.org/0000-0002-1825-0097"
    assert col(p.author, "corresponding") == [True, False]  # corresp="yes" (#739)
    assert len(p.affiliation) == 2
    assert one(p.affiliation, "text") == "Department of Psychology, Test University, Netherlands"

    headers = set(col(p.section, "header"))
    assert {"1 Method", "Participants", "Study 1", "Results"} <= headers
    texts = col(p.text, "text")
    assert not any(t.startswith(">") or "<head" in t for t in texts)
    assert col(sec[sec["header"].isna()], "section_type") == ["intro"]

    assert any("10^−5" in t for t in texts)
    assert "A second point." in texts

    x = p.xref
    bib = x[x["xref_type"] == "bib"]
    assert len(bib) == 6
    assert x["target_id"].notna().all()
    assert sorted(x.loc[x["contents"] == "Smith, 2020; Jones et al., 2019", "target_id"]) == [1, 2]
    assert sorted(bib.loc[bib["contents"].isin(["1", "3"]), "target_id"]) == [1, 2, 3]
    assert {"table", "figure", "foot"} <= set(x["xref_type"])

    hrefs = set(col(p.url, "href"))
    assert "https://doi.org/10.17605/OSF.IO/XYZ12" in hrefs
    assert {"https://osf.io/abcde/", "https://test.example.org/"} <= hrefs

    b = p.bib
    assert len(b) == 3
    assert one(b, "doi") == "10.1234/tj.2020.1"
    assert [one(b, c) for c in ("volume", "issue", "first_page", "last_page")] == [
        "3",
        "1",
        "1",
        "10",
    ]
    assert col(b, "bib_type")[:2] == ["journal_article", "book"]
    assert one(b, "authors", 1) == "Jones, C; Brown, D"
    assert col(b, "year") == [2020, 2019, 2018]
    assert one(b, "doi", 2) == "10.1234/sj.2018.4"
    assert any("1–10. 10.1234/tj.2020.1" in t for t in texts)

    assert len(p.table) == 1
    contents = one(p.table, "contents")
    assert list(contents[0]) == ["Group", "Age / M", "Age / SD"]
    assert one(p.table, "header_rows") == 1
    assert list(contents[2]) == ["Old", "68.0", "5.4"]
    assert one(p.table, "caption") == "Table 1 Participants a One value was missing."
    assert len(p.figure) == 1
    assert one(p.figure, "caption") == "Figure 1 Mean scores. Error bars show 95% CIs."
    assert col(p.footnote, "type") == ["corresp", None]
    assert not any("reviewer" in t for t in texts)

    assert {"t", "p"} <= set(p.eq["lhs"])
    assert p.extraction["producer"]["name"] == "jats"
    assert p.extraction["producer"]["version"] == "1.3"
    codes = [w["code"] for w in p.extraction.get("warnings") or []]
    assert "METACHECK_SOURCE_IS_TEI" not in codes


def test_xref_to_missing_float_is_kept(tmp_path: Path) -> None:
    f = write(
        tmp_path,
        "<article><front><article-meta><title-group>"
        "<article-title>Test</article-title></title-group></article-meta></front>"
        '<body><p>See <xref ref-type="table" rid="t99">Table 1</xref> and '
        '<xref ref-type="fig" rid="f99">Figure 1</xref>.</p></body></article>',
    )
    p = mc.read(f)
    assert isinstance(p, mc.Paper)
    assert len(p.table) == 0
    assert len(p.figure) == 0
    assert sorted(p.xref["xref_type"]) == ["figure", "table"]
    assert p.xref["target_id"].isna().all()


def test_pmc_forms(tmp_path: Path) -> None:
    """#743, #744, #745: PubMed Central's forms."""
    f = write(
        tmp_path,
        '<article xmlns:xlink="http://www.w3.org/1999/xlink" '
        'xmlns:ali="http://www.niso.org/schemas/ali/1.0/">'
        '<front><article-meta><article-id pub-id-type="doi">10.1234/abc</article-id>'
        "<title-group><article-title>Test paper</article-title></title-group>"
        "<permissions><license><ali:license_ref>https://creativecommons.org/licenses/by/4.0/"
        "</ali:license_ref><license-p>Open access.</license-p></license></permissions>"
        "</article-meta></front>"
        "<body><sec><title>Intro</title><p>Water is H<sub>2</sub>O.</p></sec></body>"
        "<back><fn-group>"
        '<fn fn-type="other"><p><bold>Ethics:</bold> Approval was granted by the board.</p></fn>'
        '<fn fn-type="other"><p><bold>Artificial Intelligence</bold>: No AI tools were used.</p></fn>'
        '<fn fn-type="other"><title>Funding</title><p>Funded by X.</p></fn>'
        '<fn id="fn1"><p><bold>Note:</bold> an ordinary footnote.</p></fn>'
        "</fn-group><ref-list>"
        '<ref id="r1"><mixed-citation publication-type="journal">'
        "<name><surname>Rhim</surname><given-names>AD</given-names></name>, "
        "<name><surname>Mirek</surname><given-names>ET</given-names></name>, "
        "<etal>et al</etal><article-title>Dissemination of H<sub>2</sub>O</article-title>. "
        "<source>Cell</source>. <year>2012</year>;<volume>148</volume>:<fpage>349</fpage>. "
        '<pub-id pub-id-type="doi">10.1016/j.cell.2011.11.025</pub-id>'
        '<pub-id pub-id-type="pmid">22265420</pub-id>'
        '<pub-id pub-id-type="pmcid">PMC3266542</pub-id></mixed-citation></ref>'
        "</ref-list></back></article>",
    )
    p = mc.read(f)
    assert one(p.info, "license_url") == "https://creativecommons.org/licenses/by/4.0/"
    assert one(p.info, "ethics_statement") == "Approval was granted by the board."
    assert one(p.info, "ai_statement") == "No AI tools were used."
    assert one(p.info, "funding_statement") == "Funded by X."
    texts = col(p.text, "text")
    assert any("Note: an ordinary footnote" in t for t in texts)
    assert [t for t in texts if "Rhim" in t] == [
        "Rhim AD, Mirek ET, et al Dissemination of H2O. Cell. 2012;148:349. "
        "10.1016/j.cell.2011.11.025 22265420 PMC3266542"
    ]
    assert col(p.bib, "doi") == ["10.1016/j.cell.2011.11.025"]


def test_footnotes_of_type_other(tmp_path: Path) -> None:
    f = write(
        tmp_path,
        '<article xmlns:xlink="http://www.w3.org/1999/xlink"><front><article-meta>'
        "<title-group><article-title>End notes</article-title></title-group>"
        '<contrib-group><contrib contrib-type="author"><name><surname>Smith</surname>'
        "<given-names>Anna</given-names></name></contrib></contrib-group>"
        '<author-notes><fn fn-type="other"><p>Anna Smith is now in Leiden.</p></fn></author-notes>'
        "</article-meta></front>"
        "<body><sec><title>Intro</title><p>The text.</p></sec></body>"
        "<back><fn-group>"
        '<fn fn-type="other"><title>Authors\' Note</title><p>The data are at '
        '<ext-link xlink:href="https://osf.io/epf3x/">https://osf.io/epf3x/</ext-link>.</p></fn>'
        '<fn fn-type="other"><p><bold>Supplemental Material:</bold> The code is at '
        "github.com/someone/project.</p></fn>"
        '<fn fn-type="other"><p><bold>ORCID iD:</bold> Anna Smith '
        '<ext-link xlink:href="https://orcid.org/0000-0002-1825-0097">'
        "https://orcid.org/0000-0002-1825-0097</ext-link></p></fn>"
        '<fn fn-type="other"><label>1</label><p>A numbered remark.</p></fn>'
        '<fn fn-type="other"><p>This article is a direct submission.</p></fn>'
        "</fn-group></back></article>",
    )
    p = mc.read(f)
    assert paper_validate(p)

    def sec_of(words: str) -> pd.DataFrame:
        ids = p.text.loc[p.text["text"].str.contains(words, regex=False), "section_id"].tolist()
        return p.section[p.section["section_id"].isin(ids)]

    note = sec_of("The data are at")
    assert col(note, "header") == ["Authors' Note"]
    assert col(note, "section_type") == ["appendix"]
    supp = sec_of("The code is at")
    assert col(supp, "header") == ["Supplemental Material"]
    assert col(supp, "section_type") == ["appendix"]
    assert any("osf.io/epf3x" in h for h in mc.osf_links(p)["href"])
    assert any("github.com/someone/project" in h for h in mc.github_links(p)["href"])
    texts = col(p.text, "text")
    assert any("A numbered remark." in t for t in texts)
    assert any("This article is a direct submission." in t for t in texts)
    assert "1" not in col(p.section, "header")
    # nothing is left out: the authors' ORCIDs and a note about an author
    assert col(sec_of("0000-0002-1825-0097"), "header") == ["ORCID iD"]
    types = dict(zip(_notes(p), col(p.footnote, "type"), strict=True))
    assert types["Anna Smith is now in Leiden."] == "other"


def _notes(p: mc.Paper) -> list[object]:
    """The text of every footnote."""
    text = dict(zip(p.text["text_id"], p.text["text"], strict=True))
    return [text[i] for i in p.footnote["text_id"]]


def test_every_author_note_is_kept_with_its_type(tmp_path: Path) -> None:
    """#972"""
    url = "https://doi.org/10.6084/m9.figshare.c.4764620"
    f = write(
        tmp_path,
        '<article xmlns:xlink="http://www.w3.org/1999/xlink"><front><article-meta>'
        "<title-group><article-title>Author notes</article-title></title-group>"
        '<contrib-group><contrib contrib-type="author"><name><surname>Smith</surname>'
        "<given-names>Anna</given-names></name>"
        "<bio><title>Anna Smith</title><p>She studies frogs.</p></bio></contrib>"
        "<aff><institution>Test University</institution><corresp>inside@example.org</corresp></aff>"
        "</contrib-group><author-notes>"
        '<corresp id="cor1"><label>*</label>Write to <email>smith@example.org</email></corresp>'
        '<fn fn-type="other"><p>Electronic supplementary material is available online at '
        f'<uri xlink:href="{url}">{url}</uri>.</p></fn>'
        '<fn fn-type="equal"><p>Both contributed equally.</p></fn>'
        '<fn fn-type="present-address"><p>Present address: Leiden.</p></fn>'
        '<fn fn-type="current-aff"><title>Now at</title><p>Utrecht.</p></fn>'
        '<fn fn-type="deceased"><p>Died in 2025.</p></fn>'
        '<fn fn-type="corresp"><p>Write to Smith.</p></fn>'
        '<fn fn-type="edited-by"><p>Edited by: Eve Handler</p></fn>'
        '<fn custom-type="reviewer"><p>Reviewed by: Rob Judge</p></fn>'
        "<fn><p>A note without a type.</p></fn>"
        '<fn fn-type="conflict"><p>No conflicts exist.</p></fn>'
        "</author-notes></article-meta></front>"
        "<body><sec><title>Intro</title><p>The text.</p></sec></body>"
        # a biography at the end of the article, and one with only a photograph
        "<back><bio><p>Bob Jones is a professor.</p></bio>"
        '<bio><graphic xlink:href="photo.jpg"/></bio></back>'
        # the notes of a peer review are not the article's
        '<sub-article><front-stub><author-notes><fn fn-type="other"><p>Not this one.</p></fn>'
        "</author-notes></front-stub></sub-article></article>",
    )
    p = mc.read(f)
    assert paper_validate(p)
    notes = dict(zip(_notes(p), col(p.footnote, "type"), strict=True))
    assert list(notes.items()) == [
        ("Anna Smith: She studies frogs.", "bio"),
        ("Write to smith@example.org", "corresp"),
        (f"Electronic supplementary material is available online at {url}.", "other"),
        ("Both contributed equally.", "equal"),
        ("Present address: Leiden.", "present-address"),
        ("Now at: Utrecht.", "current-aff"),
        ("Died in 2025.", "deceased"),
        ("Write to Smith.", "corresp"),
        ("Edited by: Eve Handler", "edited-by"),
        ("Reviewed by: Rob Judge", "reviewer"),
        ("A note without a type.", None),
        ("Bob Jones is a professor.", "bio"),
    ]
    assert one(p.footnote, "label", 1) == "*"
    # each note is in the text once
    texts = col(p.text, "text")
    assert [texts.count(note) for note in notes] == [1] * len(notes)

    assert any("figshare.c.4764620" in h for h in mc.figshare_links(p)["href"])
    # the editor and the reviewer are still contributors, the conflict a statement
    assert col(p.contributor, "literal") == ["Eve Handler", "Rob Judge"]
    assert "No conflicts exist" in one(p.info, "coi_statement")

    # the type is metacheck's own: in its paper object, not in a bibr export
    own = mc.read(mc.paper_write(p, "own", tmp_path, schema_version=None))
    assert col(own.footnote, "type") == list(notes.values())
    for version in ("12.0", "13.0"):
        out = mc.paper_write(p, f"v{version}", tmp_path, schema_version=version)
        exported = json.loads(Path(out).read_text(encoding="utf-8"))["footnote"]
        assert len(exported) == 12
        assert "type" not in exported[0]


def test_note_with_line_breaks_between_its_parts(tmp_path: Path) -> None:
    """The space between two elements of a note is kept (metacheck joins "Edited by:" to the name)."""
    f = write(
        tmp_path,
        '<article xmlns:xlink="http://www.w3.org/1999/xlink"><front><article-meta>'
        "<title-group><article-title>A</article-title></title-group><author-notes>"
        '<fn fn-type="edited-by"><p>\n<bold>Edited by:</bold>\n<italic>Eve Handler</italic></p></fn>'
        "</author-notes></article-meta></front>"
        "<body><sec><title>Intro</title><p>The text.</p></sec></body></article>",
    )
    assert _notes(mc.read(f)) == ["Edited by: Eve Handler"]


def test_links_in_table_cells(tmp_path: Path) -> None:
    f = write(
        tmp_path,
        '<article xmlns:xlink="http://www.w3.org/1999/xlink"><front><article-meta>'
        "<title-group><article-title>Table links</article-title></title-group>"
        "</article-meta></front>"
        "<body><sec><title>Methods</title><p>The text.</p>"
        '<table-wrap id="keyresource"><label>Key resources table</label><table>'
        "<thead><tr><th>Resource</th><th>Source</th></tr></thead><tbody>"
        '<tr><td>Software</td><td><ext-link xlink:href="https://github.com/someone/project">'
        "the code</ext-link></td></tr>"
        '<tr><td>Data</td><td><ext-link xlink:href="https://osf.io/epf3x/">https://osf.io/epf3x/'
        "</ext-link></td></tr>"
        '<tr><td>Paper</td><td><ext-link ext-link-type="pmid" xlink:href="17510286">17510286'
        "</ext-link></td></tr>"
        "</tbody></table></table-wrap>"
        '<table-wrap id="t1"><label>Table 1</label><caption><p>Scores, see '
        '<ext-link xlink:href="https://zenodo.org/records/123456">the data</ext-link>.</p></caption>'
        "<table><tbody><tr><td><uri>https://zenodo.org/records/123456</uri></td></tr></tbody></table>"
        "</table-wrap></sec></body></article>",
    )
    p = mc.read(f)
    assert paper_validate(p)
    key = p.text.loc[p.text["text"] == "Key resources table", "text_id"].tolist()
    assert one(p.table, "text_id") == key[0]
    cell = p.url[p.url["text_id"] == key[0]]
    assert col(cell, "href") == ["https://github.com/someone/project", "https://osf.io/epf3x/"]
    assert col(cell, "link_text") == ["the code", None]
    assert cell["start"].isna().all()
    assert any("someone/project" in h for h in mc.github_links(p)["href"])
    assert any("osf.io/epf3x" in h for h in mc.osf_links(p)["href"])
    assert sum("zenodo.org/records/123456" in h for h in p.url["href"]) == 1

    # Elsevier's and Wiley's forms are read the same way
    x = fmt("elsevier_cases.xml").read_text(encoding="utf-8")
    x = x.replace(
        "<entry>M</entry>",
        '<entry>M <ce:inter-ref xlink:href="https://github.com/els/cell" xlink:type="simple">code</ce:inter-ref></entry>',
        1,
    )
    e = write(tmp_path, x, "e.xml")
    assert "https://github.com/els/cell" in set(mc.read(e).url["href"])
    x = fmt("wiley_cases.xml").read_text(encoding="utf-8")
    x = x.replace(
        '<entry colname="col2">12.1</entry>',
        '<entry colname="col2">12.1 <url href="https://zenodo.org/records/123456">data</url></entry>',
        1,
    )
    w = write(tmp_path, x, "w.xml")
    assert "https://zenodo.org/records/123456" in set(mc.read(w).url["href"])


def test_box_with_sections(tmp_path: Path) -> None:
    f = write(
        tmp_path,
        '<article xmlns:xlink="http://www.w3.org/1999/xlink"><front><article-meta>'
        "<title-group><article-title>Boxes</article-title></title-group>"
        "</article-meta></front>"
        "<body><sec><title>Intro</title><p>Before the box.</p>"
        "<boxed-text><label>Box 1</label><caption><title>Recommendations</title></caption>"
        "<sec><title>For funders</title><p>Explain the project, see "
        '<ext-link xlink:href="https://doi.org/10.5281/zenodo.16810770">'
        "https://doi.org/10.5281/zenodo.16810770</ext-link>.</p>"
        "<sec><title>In detail</title><p>A deeper point.</p></sec></sec>"
        "</boxed-text>"
        "<boxed-text><p>A plain box.</p></boxed-text>"
        "<p>After the box, rp2 = .12. The code is at "
        '<ext-link xlink:href="https://github.com/ajrp2/ss_classifier">'
        "https://github.com/ajrp2/ss_classifier</ext-link> and http://R2.amc.nl.</p>"
        "</sec></body></article>",
    )
    p = mc.read(f)
    assert paper_validate(p)
    assert {"Box 1 Recommendations", "For funders", "In detail"} <= set(col(p.section, "header"))

    def sec_of(words: str) -> list[object]:
        ids = p.text.loc[p.text["text"].str.contains(words, regex=False), "section_id"].tolist()
        heads = dict(zip(p.section["section_id"], p.section["header"], strict=True))
        return [heads[i] for i in ids]

    assert sec_of("Explain the project") == ["For funders"]
    assert sec_of("A deeper point.") == ["In detail"]
    assert sec_of("A plain box.") == ["Intro"]
    hrefs = set(p.url["href"])
    assert "https://doi.org/10.5281/zenodo.16810770" in hrefs
    texts = col(p.text, "text")
    after = [t for t in texts if "After the box" in t]
    assert "rp² = .12" in after[0]
    assert "https://github.com/ajrp2/ss_classifier" in hrefs
    assert any("https://github.com/ajrp2/ss_classifier" in t for t in texts)
    assert any("http://R2.amc.nl" in t for t in texts)


def test_jats_variants_apa_and_cermine() -> None:
    p = mc.read(fmt("apa.xml"))
    assert paper_validate(p)
    assert one(p.info, "doi") == "10.1037/emo0001047"
    assert len(p.bib) == 78
    assert len(p.xref) > 100
    assert p.xref.loc[p.xref["xref_type"] == "bib", "target_id"].notna().all()
    assert len(p.affiliation) == 2
    assert one(p.figure, "caption").startswith("Figure 1 ")

    p = mc.read(fmt("published.cermine.xml"))
    assert paper_validate(p)
    assert "Inferring Benign and Malicious Envy" in one(p.info, "title")
    assert len(p.bib) > 50


def test_read_elsevier(elsevier: mc.Paper) -> None:
    p = elsevier
    assert paper_validate(p)
    info = p.info
    assert one(info, "title") == "An Elsevier test article"
    assert one(info, "doi") == "10.1016/j.test.2026.100001"
    assert one(info, "journal") == "Journal of Elsevier Tests"
    assert one(info, "issn") == "1234-5678"
    assert one(info, "published_date") == "2026-06-30"
    assert one(info, "pmid") == "87654321"
    assert one(info, "input_format") == "xml"
    assert one(info, "abstract") == "We test reading Elsevier XML."
    assert list(one(info, "keywords")) == ["Elsevier", "XML"]
    assert "osf.io/fghij" in one(info, "data_availability")
    assert "no competing interests" in one(info, "coi_statement")
    assert "Example Council" in one(info, "funding_statement")

    assert col(p.author, "family") == ["Lee", "Moss"]
    assert one(p.author, "email") == "dana.lee@example.org"
    assert list(one(p.affiliation, "author_ids")) == [1, 2]
    assert {"1 Introduction", "2 Method", "2.1 Participants"} <= set(col(p.section, "header"))
    assert any("t(48) = 2.10, p = .041" in t for t in col(p.text, "text"))

    x = p.xref
    assert sorted(x.loc[x["xref_type"] == "bib", "target_id"]) == [1, 1, 2]
    assert {"table", "figure"} <= set(x["xref_type"])
    assert col(p.url, "href") == ["https://osf.io/fghij/"]

    b = p.bib
    assert col(b, "bib_type")[:2] == ["journal_article", "book_chapter"]
    assert one(b, "doi") == "10.1234/ej.2020.10"
    assert one(b, "container", 1) == "The Edited Book"
    assert one(b, "editors", 1) == "Editor, F."
    assert col(b, "year") == [2020, 2021, 1999]
    assert "Lee, D., 2020. An earlier study. Earlier Journal 10 (2), 11–20." in col(p.text, "text")

    assert list(one(p.table, "contents")[0]) == ["Group", "Score / M", "Score / SD"]
    assert one(p.table, "caption").endswith("Scores range from 1 to 5.")
    # the notes in the header, then the footnote of the text
    assert col(p.footnote, "type") == ["corresp", "edited-by", None]
    assert "Corresponding author." in col(p.text, "text")
    assert p.extraction["producer"]["name"] == "elsevier"


def _with(x: str, before: str, new: str) -> str:
    """*x* with *new* written before the first *before*."""
    assert before in x
    return x.replace(before, new + before, 1)


def test_elsevier_keeps_every_author_note(tmp_path: Path) -> None:
    """#972: the notes Elsevier's article DTD allows in the header and at the end."""
    x = fmt("elsevier_cases.xml").read_text(encoding="utf-8")
    x = _with(
        x,
        "</ce:author-group>",
        '<ce:footnote id="fnA"><ce:label>1</ce:label><ce:note-para>These authors contributed '
        "equally.</ce:note-para></ce:footnote>",
    )
    x = x.replace(
        "<ja:head>",
        "<ja:head><ce:article-footnote><ce:label>\u2606</ce:label><ce:note-para>The data are at "
        '<ce:inter-ref xlink:href="https://osf.io/epf3x/">https://osf.io/epf3x/</ce:inter-ref>.'
        "</ce:note-para></ce:article-footnote>",
        1,
    )
    x = _with(
        x,
        "</ja:tail>",
        '<ce:biography><ce:link locator="fx1"/><ce:simple-para>Dana Lee is a professor.'
        "</ce:simple-para></ce:biography>",
    )
    p = mc.read(write(tmp_path, x))
    notes = _notes(p)
    assert {
        "These authors contributed equally.",
        "The data are at https://osf.io/epf3x/.",
        "Dana Lee is a professor.",
    } <= set(notes)
    assert col(p.footnote, "type")[notes.index("Dana Lee is a professor.")] == "bio"
    assert len(set(notes)) == len(notes)
    assert any("osf.io/epf3x" in h for h in mc.osf_links(p)["href"])

    # a short article (an editorial) has another header element
    for part in ("head", "tail"):
        x = x.replace(f"<ja:{part}>", f"<ja:simple-{part}>")
        x = x.replace(f"</ja:{part}>", f"</ja:simple-{part}>")
    p2 = mc.read(write(tmp_path, x))
    assert col(p2.author, "family") == col(p.author, "family")
    assert col(p2.footnote, "type") == col(p.footnote, "type")


def test_elsevier_without_text(tmp_path: Path) -> None:
    f = write(
        tmp_path,
        '<full-text-retrieval-response xmlns="http://www.elsevier.com/xml/svapi/article/dtd" '
        'xmlns:prism="http://prismstandard.org/namespaces/basic/2.0/"><coredata>'
        "<prism:doi>10.1016/x</prism:doi></coredata></full-text-retrieval-response>",
    )
    with pytest.raises(Exception, match="no article text"):
        read_xml_fulltext(f)


def test_read_wiley(wiley: mc.Paper) -> None:
    p = wiley
    assert paper_validate(p)
    info = p.info
    assert one(info, "title") == "A test of reading Wiley XML"
    assert one(info, "doi") == "10.1111/tst.10101"
    assert one(info, "journal") == "Journal of Wiley Tests"
    assert one(info, "issn") == "1234-5678"
    assert [one(info, c) for c in ("volume", "issue", "first_page", "last_page")] == [
        "12",
        "3",
        "301",
        "312",
    ]
    assert one(info, "published_date") == "2026-02-01"
    assert one(info, "license_url") == "http://creativecommons.org/licenses/by/4.0/"
    assert one(info, "language") == "en"
    assert one(info, "input_format") == "xml"
    assert list(one(info, "keywords")) == ["Wiley", "in situ testing"]
    assert one(info, "abstract") == "We test whether Wiley XML is read. It is."

    assert "Dryad" in one(info, "data_availability")
    assert "no conflict of interest" in one(info, "coi_statement")
    assert "TRC-1" in one(info, "funding_statement")
    types = set(col(p.section, "section_type"))
    assert {
        "intro",
        "method",
        "results",
        "acknowledgment",
        "coi",
        "data_availability",
        "author_contributions",
        "funding",
        "references",
    } <= types
    texts = col(p.text, "text")
    # "contributed equally" is a note about the authors, not a statement
    notes = _notes(p)
    equal = [t for t in texts if "contributed equally" in t]
    assert len(equal) == 1
    # the notes in the header, then the footnote of the text
    assert col(p.footnote, "type") == ["corresp", "handling-editor", "equal", None]
    assert notes[2] == equal[0]
    assert notes[:2] == ["Ada Byron; Email: ada.byron@example.org", "Handling Editor: Cleo Handler"]

    assert col(p.author, "family") == ["Byron", "van der Berg"]
    assert one(p.author, "email") == "ada.byron@example.org"
    assert one(p.author, "orcid") == "https://orcid.org/0000-0002-1825-0097"
    assert (
        one(p.affiliation, "text")
        == "Department of Testing, Test University, Eindhoven, The Netherlands"
    )
    assert list(one(p.affiliation, "author_ids")) == [1, 2]
    assert one(p.affiliation, "text", 1) == "Other University, Bristol, UK"
    assert list(one(p.affiliation, "author_ids", 1)) == [2]
    assert col(p.contributor, "family") == ["Handler"]
    assert list(one(p.contributor, "role")) == ["Editor"]

    assert "x <- 1 y <- 2" in texts
    assert "H1 Tadpoles hide more when predators are near." in texts
    assert "1" not in texts
    eq = p.eq
    assert ((eq["lhs"] == "F") & (eq["rhs"] == "6.25")).any()
    assert {"t", "p"} <= set(eq["lhs"])

    x = p.xref
    bib = x[x["xref_type"] == "bib"]
    assert col(bib, "target_id") == [1, 2, 3]
    assert col(bib, "contents") == ["Smith, 2020", "Jones & Lee, 2019", "Byron, 2026"]
    assert "Earlier work tested this (Smith, 2020; Jones & Lee, 2019), as Figure 1 shows." in texts
    assert {"figure", "table"} <= set(x["xref_type"])
    assert {"https://github.com/example/test", "https://doi.org/10.5061/dryad.test"} <= set(
        p.url["href"]
    )

    b = p.bib
    assert col(b, "bib_type") == ["journal_article", "book_chapter", "dataset"]
    assert [one(b, "doi", 0), one(b, "doi", 2)] == ["10.1234/tj.2020.1", "10.5061/dryad-test"]
    assert one(b, "editors", 1) == "Editor, E."
    assert one(b, "container", 1) == "The Book of Tests"
    assert col(b, "year") == [2020, 2019, 2026]

    assert list(one(p.table, "contents")[0]) == ["Treatment", "Hiding (s) / M", "Hiding (s) / SD"]
    assert one(p.table, "caption") == "Table 1 Hiding time by treatment a Predator cue added."
    assert one(p.figure, "caption") == "Figure 1 Mean hiding time of R. dalmatina per treatment."
    assert p.extraction["producer"]["name"] == "wiley"


def test_wiley_note_without_a_paragraph(tmp_path: Path) -> None:
    """A note in the header whose words are in no paragraph."""
    x = _with(
        fmt("wiley_cases.xml").read_text(encoding="utf-8"),
        '<note type="handlingEditor"',
        '<note numbered="no"><b>Correction:</b> added on 2 July 2021.</note>',
    )
    texts = col(mc.read(write(tmp_path, x)).text, "text")
    assert "Correction: added on 2 July 2021." in texts


def test_wiley_bibr126(wiley: mc.Paper) -> None:
    p = wiley
    info = p.info
    assert one(info, "schema_version") == "12.6"
    assert one(info, "article_type") == "research-article"
    assert [one(info, c) for c in ("received_date", "revised_date", "accepted_date")] == [
        "2025-09-01",
        "2025-12-15",
        "2026-01-10",
    ]
    assert one(info, "copyright_holder") == "The Authors"
    assert one(info, "copyright_year") == 2026
    assert [one(info, c) for c in ("word_count", "figure_count", "table_count", "page_count")] == [
        4000,
        1,
        1,
        12,
    ]
    assert col(p.subject, "scheme") == ["heading", "toc-heading", "subject"]
    assert col(p.subject, "term") == ["RESEARCH ARTICLE", "Test methods", "Test ecology"]
    assert col(p.related, "relation") == ["peer_review"]
    assert one(p.related, "doi") is None
    assert col(p.review, "url") == ["https://publons.com/publon/10.1111/tst.10101"]
    assert col(p.supplement, "file_name") == ["tst10101-sup-0001-Appendix.pdf"]
    assert col(p.supplement, "media_type") == ["application/pdf"]
    assert col(p.supplement, "caption") == ["Appendix S1. Extra analyses."]
    assert col(p.funding, "funder") == ["Test Research Council"]
    assert col(p.funding, "funder_doi") == ["10.13039/501100000270"]
    assert list(one(p.funding, "award_ids")) == ["TRC-1", "TRC-2"]


def test_statement_heading() -> None:
    assert _statement_heading("Declaration of Competing Interest") == "conflict"
    assert _statement_heading("CRediT authorship contribution statement") == "contribution"
    assert _statement_heading("AUTHORS' CONTRIBUTIONS") == "contribution"
    assert _statement_heading("Authors’ contributions") == "contribution"
    assert _statement_heading("Data availability") == "availability"
    assert _statement_heading("Funding.") == "funding"
    assert _statement_heading("Funding of public goods") is None
    assert _statement_heading("Results") is None


def test_jats_bibr126(jats: mc.Paper, tmp_path: Path) -> None:
    p = jats
    info = p.info
    assert one(info, "schema_version") == "12.6"
    assert one(info, "article_type") == "research-article"
    assert [one(info, c) for c in ("received_date", "revised_date", "accepted_date")] == [
        "2025-10-01",
        "2026-01",
        "2026-02-02",
    ]
    assert one(info, "copyright_holder") == "The Authors"
    assert one(info, "copyright_year") == 2026
    assert [one(info, "word_count"), one(info, "ref_count")] == [2500, 3]
    assert one(info, "significance_statement") == "This matters for everyone who reads XML."
    assert one(info, "open_practices_statement") == "All data and materials are on OSF."
    assert one(info, "ai_statement") == "No generative AI was used."

    assert col(p.subject, "scheme") == ["heading", "open-science-badge", "research-organism"]
    assert one(p.subject, "code", 1) == "open-data"
    assert col(p.related, "relation") == ["preprint"]
    assert col(p.related, "doi") == ["10.31234/osf.io/abcde"]

    assert col(p.contributor, "family") == ["Editor", "Reviewer"]
    assert list(one(p.contributor, "role")) == ["Academic Editor"]
    assert "Editor" not in col(p.author, "family")

    assert col(p.review, "review_type") == ["referee_report", "author_response"]
    assert one(p.review, "doi") == "10.1234/jtc.2026.001.r001"
    assert list(one(p.review, "contributor_ids")) == [2]
    assert col(p.review_text, "text") == [
        "The reviewer liked it.",
        "We thank the reviewer.",
        "We changed the analysis.",
    ]
    texts = col(p.text, "text")
    assert not any("reviewer liked" in t for t in texts)
    assert not any("Texto traducido" in t for t in [*col(p.review_text, "text"), *texts])

    assert col(p.supplement, "file_name") == ["s1_data.csv"]
    assert col(p.supplement, "media_type") == ["text/csv"]
    assert col(p.supplement, "doi") == ["10.1234/jtc.2026.001.s001"]

    assert col(p.funding, "funder") == ["Test Foundation"]
    assert col(p.funding, "funder_doi") == ["10.13039/501100001659"]
    assert list(one(p.funding, "award_ids")) == ["TF-123"]
    assert list(one(p.funding, "recipients")) == ["Anna B. Smith"]

    assert list(one(p.author, "credit_roles")) == [
        "https://credit.niso.org/contributor-roles/conceptualization/"
    ]
    assert one(p.affiliation, "ror") == "https://ror.org/02c2kyt77"
    assert "ror.org" not in one(p.affiliation, "text")
    assert col(p.figure, "alt_text") == ["A bar chart of two means."]
    assert col(p.table, "header_rows") == [1]
    assert col(p.bib, "relation") == [None, None, "supplements"]

    # written as a 12.6 export, and read back the same
    out = mc.paper_write(p, "jats", tmp_path, "12.0")
    x = json.loads(Path(out).read_text(encoding="utf-8"))
    assert x["schema_version"] == "12.6"
    assert {"subject", "review", "review_text"} <= set(x)
    back = mc.read(out)
    assert col(back.review_text, "text") == col(p.review_text, "text")
    assert col(back.funding, "funder_doi") == col(p.funding, "funder_doi")


def test_elsevier_bibr126(elsevier: mc.Paper) -> None:
    p = elsevier
    assert one(p.info, "article_type") == "research-article"
    assert [one(p.info, c) for c in ("received_date", "revised_date", "accepted_date")] == [
        "2025-07-11",
        "2026-03-01",
        "2026-03-28",
    ]
    assert col(p.subject, "scheme") == ["jel"]
    assert col(p.subject, "term") == ["C93"]
    assert col(p.contributor, "literal") == ["Frank Editor"]
    assert list(one(p.author, "credit_roles")) == [
        "https://credit.niso.org/contributor-roles/formal-analysis/"
    ]
    sec = p.section
    assert col(sec[sec["header"] == "2 Method"], "section_type") == ["method"]


def test_plain_text_links_and_mathml(jats: mc.Paper) -> None:
    p = jats
    hrefs = set(p.url["href"])
    assert {"https://osf.io/qwert1", "https://www.example.org"} <= hrefs
    assert not any("e.g" in h or "Fig" in h for h in hrefs)
    u = p.url[p.url["href"] == "https://osf.io/qwert1"].iloc[0]
    row = p.text.loc[p.text["text_id"] == u["text_id"], "text"].iloc[0]
    assert row[int(u["start"]) : int(u["end"])] == "osf.io/qwert1"
    assert col(p.bib, "url") == [None, "https://books.example.org/tests", None]
    e = p.eq[p.eq["lhs"].str.contains(r"^P\(|^N$", regex=True)]
    assert ((e["lhs"] == "P(β > 0)") & (e["comp"] == "=") & (e["rhs"] == ".97")).any()
    assert ((e["lhs"] == "N") & (e["comp"] == "=") & (e["rhs"] == "40")).any()
    assert "0)" not in set(p.eq["rhs"])


def test_quarto_jats() -> None:
    p = mc.read(fmt("quarto_jats.xml"))
    assert one(p.info, "title") == "A Quarto Test Article"
    assert col(p.author, "family") == ["Doe", "Smith"]
    assert col(p.author, "corresponding") == [True, False]
    assert one(p.author, "email") == "jane.doe@example.edu"
    assert one(p.info, "abstract").startswith("This is the abstract")
    assert col(p.bib, "doi") == ["10.1234/example.2020.001"]
    assert len(p.table) == 1
    assert len(p.eq) == 1


def test_quarto_abstract_without_p(tmp_path: Path) -> None:
    """E-3: an abstract of one paragraph, written without <p>, is kept."""
    f = write(
        tmp_path,
        "\n".join(
            [
                '<?xml version="1.0" encoding="utf-8" ?>',
                '<article xmlns:mml="http://www.w3.org/1998/Math/MathML" '
                'xmlns:xlink="http://www.w3.org/1999/xlink" dtd-version="1.2" article-type="other">',
                "<front>",
                "<article-meta>",
                "<title-group>",
                "<article-title>A Quarto Test Article</article-title>",
                "</title-group>",
                "<contrib-group>",
                '<contrib contrib-type="author">',
                "<name>",
                "<surname>Doe</surname>",
                "<given-names>Jane</given-names>",
                "</name>",
                "<string-name>Jane Doe</string-name>",
                "</contrib>",
                "</contrib-group>",
                "<history></history>",
                "<abstract>",
                "This is the one-paragraph abstract of the test article. It describes a",
                "<italic>short</italic> study.",
                "</abstract>",
                "</article-meta>",
                "</front>",
                "<body>",
                '<sec id="introduction">',
                "  <title>Introduction</title>",
                "  <p>This is the introduction text of the paper.</p>",
                "</sec>",
                "</body>",
                "<back>",
                "</back>",
                "</article>",
            ]
        ),
    )
    p = mc.read(f)
    assert (
        one(p.info, "abstract")
        == "This is the one-paragraph abstract of the test article. It describes a short study."
    )
    ab = p.section.loc[p.section["section_type"] == "abstract", "section_id"].tolist()
    assert col(p.text[p.text["section_id"].isin(ab)], "text") == [
        "This is the one-paragraph abstract of the test article.",
        "It describes a short study.",
    ]
    assert sum("one-paragraph abstract" in t for t in p.text["text"]) == 1


def test_springer_nature_access_rights(tmp_path: Path) -> None:
    """#753: access rights are no funding statement; a section in the ethics section keeps its type."""
    f = write(
        tmp_path,
        "<article><front><journal-meta><journal-title-group><journal-title>A Journal</journal-title>"
        "</journal-title-group></journal-meta><article-meta>"
        "<title-group><article-title>A paper from Springer Nature</article-title></title-group>"
        "<custom-meta-group>"
        "<custom-meta><meta-name>article-grants-type</meta-name><meta-value>OpenChoice</meta-value></custom-meta>"
        "<custom-meta><meta-name>metadata-grant</meta-name><meta-value>OpenAccess</meta-value></custom-meta>"
        "<custom-meta><meta-name>Data Availability</meta-name><meta-value>All data are in the paper.</meta-value>"
        "</custom-meta></custom-meta-group></article-meta></front>"
        "<body><sec><title>Introduction</title><p>The text of the paper.</p></sec></body>"
        '<back><sec sec-type="ethics-statement">'
        '<sec sec-type="COI-statement"><title>Competing interests</title>'
        "<p>The authors declare no competing interests.</p></sec>"
        "<sec><title>Ethics approval</title><p>The board approved the study.</p></sec>"
        "</sec></back></article>",
    )
    p = mc.read(f)
    assert one(p.info, "funding_statement") is None
    assert not any("grant" in str(h) for h in p.section["header"].dropna())
    assert one(p.info, "coi_statement") == "The authors declare no competing interests."
    assert one(p.info, "ethics_statement") == "The board approved the study."
    assert one(p.info, "data_availability") == "All data are in the paper."


def test_europepmc_editors(europepmc: mc.Paper, tmp_path: Path) -> None:
    """E-1: editors in a group typed as editors are contributors, not authors."""
    p = europepmc
    assert col(p.author, "family") == ["Doe", "Roe"]
    assert col(p.contributor, "family") == ["Editorson", "Senior", "Reviewer"]
    assert list(one(p.contributor, "role")) == ["Reviewing Editor"]
    assert list(one(p.contributor, "role", 1)) == ["editor"]
    assert col(p.affiliation, "text") == [
        "Department of Testing, University of Example, Eindhoven, Netherlands"
    ]

    f = write(
        tmp_path,
        "<article><front><article-meta><title-group><article-title>Test</article-title></title-group>"
        "<contrib-group><contrib><name><surname>Lee</surname><given-names>Dana</given-names></name></contrib>"
        '<contrib contrib-type="author"><name><surname>Kim</surname><given-names>Jo</given-names></name></contrib>'
        '<contrib contrib-type="editor"><name><surname>Park</surname><given-names>Ed</given-names></name></contrib>'
        "</contrib-group></article-meta></front>"
        "<body><p>The text.</p></body></article>",
    )
    p = mc.read(f)
    assert col(p.author, "family") == ["Lee", "Kim"]
    assert col(p.contributor, "family") == ["Park"]


def test_europepmc_statement_groups(europepmc: mc.Paper, tmp_path: Path) -> None:
    """E-6: a statement in a group under the statement's heading is that statement."""
    p = europepmc
    assert one(p.info, "coi_statement") == "No competing interests declared."
    sec, text = p.section, p.text
    coi = sec.loc[sec["header"] == "Competing interests", "section_id"].tolist()
    assert len(coi) == 1
    assert col(sec[sec["section_id"] == coi[0]], "section_type") == ["coi"]
    assert col(text[text["section_id"].isin(coi)], "text") == ["No competing interests declared."]
    con = sec.loc[sec["header"] == "Author contributions", "section_id"].tolist()
    assert len(con) == 1
    assert col(sec[sec["section_id"] == con[0]], "section_type") == ["author_contributions"]
    assert col(text[text["section_id"].isin(con)], "text") == [
        "Conceptualization, Writing - original draft.",
        "Formal analysis.",
    ]
    notes = set(text.loc[text["text_id"].isin(p.footnote["text_id"]), "text"])
    assert not notes & {"No competing interests declared.", "Formal analysis."}

    f = write(
        tmp_path,
        "<article><front><article-meta><title-group><article-title>Test</article-title></title-group>"
        "</article-meta></front><body><sec><title>Methods</title><p>We ran a study.</p>"
        '<fn-group><fn id="fn1"><p>The task is described elsewhere.</p></fn></fn-group></sec></body></article>',
    )
    p = mc.read(f)
    assert col(p.text[p.text["text_id"].isin(p.footnote["text_id"])], "text") == [
        "The task is described elsewhere."
    ]
    assert one(p.info, "coi_statement") is None


def test_europepmc_licence_link(europepmc: mc.Paper, tmp_path: Path) -> None:
    """E-5: a licence given only as a link in its text is the licence."""
    p = europepmc
    assert one(p.info, "license_url") == "https://creativecommons.org/licenses/by/4.0/"
    assert one(p.info, "license").startswith("This article is distributed under the terms")
    f = write(
        tmp_path,
        '<article xmlns:xlink="http://www.w3.org/1999/xlink"><front><article-meta>'
        "<title-group><article-title>Test</article-title></title-group>"
        '<permissions><license><license-p>See the <ext-link xlink:href="https://www.example.org/terms">'
        "terms of use</ext-link>.</license-p></license></permissions></article-meta></front>"
        "<body><p>The text.</p></body></article>",
    )
    assert one(mc.read(f).info, "license_url") is None


def test_transparency_section(tmp_path: Path) -> None:
    """#750: a section titled Transparency is no data statement; a labelled footnote inside it is."""
    f = write(
        tmp_path,
        '<article><front><article-meta><article-id pub-id-type="doi">10.1234/abc</article-id>'
        "<title-group><article-title>Test paper</article-title></title-group>"
        "</article-meta></front>"
        "<body><sec><title>Intro</title><p>We ran a study.</p></sec></body>"
        "<back><sec><title>Transparency</title>"
        "<p><italic>Action Editor:</italic> A. Editor</p>"
        "<p><italic>Author Contributions</italic></p><p>A. Author designed the study.</p>"
        "<fn-group>"
        '<fn fn-type="conflict"><label>Declaration of Conflicting Interests</label><p>None declared.</p></fn>'
        "<fn><label>Open Practices</label><p>All data have been made publicly available via Zenodo.</p></fn>"
        "</fn-group></sec></back></article>",
    )
    p = mc.read(f)
    sec = p.section

    def type_of(header: str) -> list[object]:
        return col(sec[sec["header"] == header], "section_type")

    assert type_of("Transparency") == ["appendix"]
    assert type_of("Open Practices") == ["data_availability"]
    assert (
        one(p.info, "data_availability") == "All data have been made publicly available via Zenodo."
    )
    assert one(p.info, "coi_statement") == "None declared."
    assert _jats_back_type("", "Transparency and Openness") == "availability"
    assert _jats_back_type("", "Research Transparency Statement") == "availability"
    assert _jats_back_type("", "Transparency statement") == "annex"


def jats_736(tmp_path: Path) -> mc.Paper:
    """Port of helper.R's jats_736(): one table with its notes and one figure (#736)."""
    f = write(
        tmp_path,
        "<article><front><article-meta><title-group>"
        "<article-title>Test</article-title></title-group></article-meta></front>"
        "<body><sec><title>Results</title>"
        "<p>The groups differed, t(40) = 2.10, p = .042. Means with different subscripts differ at p &lt; .05 here.</p>"
        '<table-wrap id="t1"><label>Table 1</label><caption><p>Regressions</p></caption>'
        "<table><thead><tr><th>Predictor</th><th>b</th><th><italic>p</italic></th><th>Note</th></tr></thead>"
        "<tbody><tr><td>Age</td><td>0.21**</td><td>.004</td><td>p = .12 in Study 2</td></tr>"
        "<tr><td>Sex</td><td>0.05</td><td>&lt; .001</td><td>n = 1</td></tr>"
        "<tr><td>Income</td><td>0.02</td><td>n.s.</td><td/></tr></tbody></table>"
        "<table-wrap-foot><fn><p>Note: Robust standard errors.</p></fn>"
        "<fn><label>**</label><p><italic>p</italic> &lt; .01. ***<italic>p</italic> &lt; .001.</p></fn>"
        "<fn><label>a</label><p>Means with different subscripts differ at <italic>p</italic> &lt; .05.</p></fn>"
        "</table-wrap-foot></table-wrap>"
        '<fig id="f1"><label>Figure 1</label><caption><p>Scores by group. Differences are significant at '
        "p &lt; .05 (two-tailed).</p></caption></fig>"
        "</sec></body></article>",
    )
    return mc.read(f)


def test_table_note_keeps_its_label(tmp_path: Path) -> None:
    """#736: a table note keeps its label, the marker of a significance note."""
    p = jats_736(tmp_path)
    assert (
        "Note: Robust standard errors. ** p < .01. ***p < .001. a Means with different subscripts differ at p < .05."
        in one(p.table, "caption")
    )


def test_jats_untitled_section_with_sec_type_does_not_crash_on_na(tmp_path: Path) -> None:
    """Untitled opening <p> yields header=pd.NA; matching sec-type must not raise TypeError."""
    f = write(
        tmp_path,
        "<article><front><article-meta><title-group>"
        "<article-title>NA header check</article-title></title-group></article-meta></front>"
        "<body><p>Opening paragraph with no section title.</p>"
        '<sec sec-type="methods"><title>Design</title><p>We recruited 50 participants.</p></sec>'
        "</body></article>",
    )
    p = mc.read(f)
    assert paper_validate(p)
    assert p.section["header"].isna().any()
    design = p.section[p.section["header"] == "Design"]
    assert col(design, "section_type") == ["method"]


def test_elsevier_box_is_read_where_the_text_refers_to_it(
    elsevier: mc.Paper, tmp_path: Path
) -> None:
    def box(box_id: str, label: str, title: str, body: str) -> str:
        return (
            f'<ce:textbox id="{box_id}"><ce:label>{label}</ce:label><ce:caption><ce:simple-para>'
            f"{title}</ce:simple-para></ce:caption><ce:textbox-body><ce:sections>{body}"
            "</ce:sections></ce:textbox-body></ce:textbox>"
        )

    x = fmt("elsevier_cases.xml").read_text(encoding="utf-8")
    x = _with(x, "</ce:para>", '<ce:float-anchor refid="b1"/>')
    x = _with(
        x,
        "</ce:floats>",
        box(
            "b1",
            "Box 1",
            "A box without sections",
            "<ce:para>The first box, p = .012.</ce:para>",
        )
        + box(
            "b2",
            "Box 2",
            "A box with sections",
            "<ce:section><ce:section-title>Inside</ce:section-title>"
            "<ce:para>The second box.</ce:para></ce:section>"
            '<ce:para><ce:display><ce:figure id="figI"><ce:label>Fig. I</ce:label><ce:caption>'
            "<ce:simple-para>A figure in a box.</ce:simple-para></ce:caption></ce:figure>"
            "</ce:display></ce:para>",
        ),
    )
    p = mc.read(write(tmp_path, x))
    assert paper_validate(p)
    texts = col(p.text, "text")
    assert set(col(elsevier.text, "text")) <= set(texts)
    assert sum("The first box, p = .012." in t for t in texts) == 1
    headers = dict(zip(p.section["section_id"], p.section["header"], strict=True))
    assert headers[p.text["section_id"].iloc[texts.index("The second box.")]] == "Inside"
    assert any("A box with sections" in str(h) for h in headers.values())
    # a figure in a box is a figure, and its caption stands once in the text
    assert len(p.figure) == len(elsevier.figure) + 1
    assert sum("A figure in a box." in t for t in texts) == 1


def test_wiley_letter(wiley: mc.Paper, tmp_path: Path) -> None:
    x = fmt("wiley_cases.xml").read_text(encoding="utf-8")
    x = _with(x, "</body>", "</letter>")
    head, body = x.split("<body", 1)
    tag, rest = body.split(">", 1)
    p = mc.read(write(tmp_path, f'{head}<body{tag}><letter xml:id="l1">{rest}'))
    assert col(p.text, "text") == col(wiley.text, "text")
    assert col(p.section, "header") == col(wiley.section, "header")


def test_jats_cals_table(tmp_path: Path) -> None:
    """A table in the OASIS (CALS) model, as Taylor & Francis writes it, is read with its cells."""
    f = write(
        tmp_path,
        '<article xmlns:oasis="http://www.niso.org/standards/z39-96/ns/oasis-exchange/table" '
        'xmlns:xlink="http://www.w3.org/1999/xlink" '
        'xmlns:mml="http://www.w3.org/1998/Math/MathML">'
        "<front><article-meta><title-group><article-title>Test</article-title></title-group>"
        "</article-meta></front>"
        '<body><sec><title>Results</title><p>See <xref ref-type="table" rid="t0001">Table 1</xref>.'
        '</p><table-wrap id="t0001"><label>Table 1. </label><caption><p>Group means.</p></caption>'
        '<oasis:table frame="topbot"><oasis:tgroup cols="3">'
        '<oasis:colspec colnum="1" colname="col1"/><oasis:colspec colnum="2" colname="col2"/>'
        '<oasis:colspec colnum="3" colname="col3"/>'
        '<oasis:thead><oasis:row><oasis:entry colname="col1">Group</oasis:entry>'
        '<oasis:entry namest="col2" nameend="col3">Score &amp; <italic>SD</italic></oasis:entry>'
        "</oasis:row></oasis:thead>"
        '<oasis:tbody><oasis:row><oasis:entry morerows="1" colname="col1">Athletes</oasis:entry>'
        '<oasis:entry colname="col2">t(38) = 2.10</oasis:entry>'
        '<oasis:entry colname="col3">p = .042</oasis:entry></oasis:row>'
        '<oasis:row><oasis:entry colname="col2"><mml:math><mml:mi>x</mml:mi></mml:math>'
        '</oasis:entry><oasis:entry colname="col3">'
        '<ext-link xlink:href="https://osf.io/abcde">data</ext-link></oasis:entry></oasis:row>'
        "</oasis:tbody></oasis:tgroup></oasis:table>"
        "<table-wrap-foot><fn><p>Note. A note.</p></fn></table-wrap-foot></table-wrap></sec></body>"
        "</article>",
    )
    p = mc.read(f)
    assert len(p.table) == 1
    assert [list(row) for row in one(p.table, "contents")] == [
        ["Group", "Score & SD", "Score & SD"],
        ["Athletes", "t(38) = 2.10", "p = .042"],
        ["Athletes", "x", "data"],
    ]
    assert one(p.table, "header_rows") == 1
    assert "https://osf.io/abcde" in col(p.url, "href")
    assert len(mc.text_search(p, "p = .042")) == 1
    # a file without such a table is not changed
    xml = "<article><body><table-wrap><table><tr><td>a</td></tr></table></table-wrap></body></article>"
    x = etree.fromstring(xml)
    _jats_cals_tables(x)
    assert etree.tostring(x, encoding="unicode") == xml


def test_elsevier_formula_in_the_text_is_read_on_one_line(
    elsevier: mc.Paper, tmp_path: Path
) -> None:
    """Elsevier prints MathML with its parts on lines of their own, without an element around it."""

    def math(*parts: str) -> str:
        lines = []
        for part in parts:
            el = "mn" if part[0].isdigit() else "mi" if part[0].isalpha() else "mo"
            lines.append(f"  <mml:{el}>{part.replace('<', '&lt;')}</mml:{el}>\n")
        return f'<mml:math altimg="si1.svg"><mml:mrow>\n{"".join(lines)}</mml:mrow></mml:math>'

    t_test = math("t", "(", "202", ")", "=", "6", ".", "66")
    x = _with(
        fmt("elsevier_cases.xml").read_text(encoding="utf-8"),
        "</ce:para>",
        f" The groups differed, {t_test}, {math('p', '<', '.', '0001')}. The next sentence.",
    )
    p = mc.read(write(tmp_path, x))
    assert paper_validate(p)
    texts = col(p.text, "text")
    assert "The groups differed, t(202) = 6.66, p < .0001." in texts
    assert "The next sentence." in texts
    found = mc.extract_p_values(p)["p_value"].tolist()
    assert len(found) == len(mc.extract_p_values(elsevier)) + 1
    assert 0.0001 in found


def test_elsevier_math_element_with_running_text(tmp_path: Path) -> None:
    """As in articles of about 2002 to 2004: straight in the text, and in a formula element."""
    old = (
        '<math altimg="si9.gif">F(2,84)=9.40,<ce:hsp sp="0.35"/>p&lt;.001<ce:hsp sp="0.35"/>'
        "(d<inf>1</inf>=.18)</math>"
    )
    x = _with(
        fmt("elsevier_cases.xml").read_text(encoding="utf-8"),
        "</ce:para>",
        f" The first effect, {old}, was large. The second effect, <ce:formula>{old}</ce:formula>, "
        "was too.",
    )
    texts = col(mc.read(write(tmp_path, x)).text, "text")
    assert "The first effect, F(2,84)=9.40, p<.001 (d1=.18), was large." in texts
    assert "The second effect, F(2,84)=9.40, p<.001 (d1=.18), was too." in texts
