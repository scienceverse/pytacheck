"""Port of metacheck's tests/testthat/test-import-docx.R: reading Word .docx files."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pandas as pd
import pytest

import metacheck as mc
from metacheck.io import docx as d
from metacheck.io.jats import _all, _first
from metacheck.io.xml import _xml_read_grobid
from metacheck.io.xml_blocks import (
    _blk_fig,
    _blk_h,
    _blk_heading_kind,
    _blk_list,
    _blk_note,
    _blk_p,
    _blk_table,
    _jats_from_blocks,
    _xml_read_plain,
)
from metacheck.papers.validate import paper_validate

ROOT = Path(__file__).resolve().parents[2]
DOCX = ROOT / "upstream" / "metacheck" / "tests" / "testthat" / "fixtures" / "docx"
W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
M = 'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"'
REL = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'

pytestmark = pytest.mark.filterwarnings("ignore")


def docxfile(name: str) -> Path:
    return DOCX / name


def col(df: pd.DataFrame, name: str) -> list[object]:
    return [None if not isinstance(v, list) and pd.isna(v) else v for v in df[name].tolist()]


def one(df: pd.DataFrame, name: str, i: int = 0) -> object:
    return col(df, name)[i]


def body_of(tmp_path: Path, txt: str) -> object:
    f = tmp_path / "body.xml"
    f.write_text(txt + "\n", encoding="utf-8")
    return _xml_read_plain(f)


def make_docx(out: Path, parts: dict[str, str], base: Path | None = None) -> Path:
    """A .docx file: the parts of *base* (if any), with *parts* added or replaced."""
    with zipfile.ZipFile(out, "w") as z:
        if base is not None:
            with zipfile.ZipFile(base) as src:
                for info in src.infolist():
                    if info.filename not in parts:
                        z.writestr(info, src.read(info.filename))
        for name, txt in parts.items():
            z.writestr(name, txt.encode("utf-8"))
    return out


def base_part(name: str) -> str:
    with zipfile.ZipFile(docxfile("zotero_citations.docx")) as z:
        return z.read(name).decode("utf-8")


def synthetic_docx(tmp_path: Path, body: str) -> Path:
    """A Word file whose body is *body*, built on the Zotero fixture's other parts."""
    doc = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document {W}>'
        f"<w:body>{body}</w:body></w:document>"
    )
    return make_docx(
        tmp_path / "synthetic.docx", {"word/document.xml": doc}, docxfile("zotero_citations.docx")
    )


def test_zotero_docx() -> None:
    p = mc.read(docxfile("zotero_citations.docx"))
    assert isinstance(p, mc.Paper)
    assert paper_validate(p)
    b = p.bib
    assert len(b) == 3
    assert (b["bib_type"] == "journal_article").all()
    assert {"10.1007/s00382-013-1683-2", "10.5194/gmd-9-3751-2016", "10.1002/2016gl069961"} <= set(
        b["doi"]
    )
    hit = p.text[p.text["text"].str.contains("Geophys. Res. Lett", regex=False)]
    assert len(hit) == 1
    types = dict(zip(p.section["section_id"], p.section["section_type"], strict=True))
    assert types[hit["section_id"].iloc[0]] == "references"


def test_mendeley_docx() -> None:
    p = mc.read(docxfile("mendeley_citations.docx"))
    assert isinstance(p, mc.Paper)
    assert len(p.bib) == 4
    assert "10.1145/1929887.1929902" in set(p.bib["doi"])
    hit = p.text[p.text["text"].str.contains("ACM Inroads", regex=False)]
    assert len(hit) == 1
    types = dict(zip(p.section["section_id"], p.section["section_type"], strict=True))
    assert types[hit["section_id"].iloc[0]] == "references"


def test_docx_publication_type() -> None:
    assert d._docx_publication_type("article-journal") == "article-journal"
    assert d._docx_publication_type("Journal Article") == "article-journal"
    assert d._docx_publication_type("JournalArticle") == "article-journal"
    assert d._docx_publication_type("book-section") == "book"
    assert d._docx_publication_type(None) is None
    assert d._docx_publication_type("patent") is None


def test_docx_ref_to_element_citation() -> None:
    ref = {
        "authors": [{"family": "Smith", "given": "A. B.", "literal": None}],
        "title": "A study of tests",
        "source": "Test Journal",
        "year": "2020",
        "volume": "3",
        "issue": "1",
        "fpage": "1",
        "lpage": "10",
        "doi": "10.1234/tj.2020.1",
        "url": None,
        "publication_type": "article-journal",
    }
    cit = _xml_read_plain(None, txt=d._docx_ref_to_element_citation(ref, "r1")).getroot()
    assert cit.get("id") == "r1"
    el = _first(cit, ".//element-citation")
    assert el.get("publication-type") == "article-journal"
    assert _first(el, ".//surname").text == "Smith"
    assert _first(el, ".//pub-id").text == "10.1234/tj.2020.1"


def test_strip_bibliography(tmp_path: Path) -> None:
    body = body_of(
        tmp_path,
        f"<w:body {W}>"
        "<w:p><w:r><w:t>Some text.</w:t></w:r></w:p>"
        "<w:p><w:r><w:instrText>ADDIN ZOTERO_BIBL {} CSL_BIBLIOGRAPHY</w:instrText></w:r>"
        "<w:r><w:t>Ref one.</w:t></w:r></w:p>"
        "<w:p><w:r><w:t>Ref two.</w:t></w:r></w:p>"
        "</w:body>",
    )
    ps = _all(d._docx_strip_bibliography(body), "./p")
    assert len(ps) == 1
    assert "Some text" in d._word_inline(ps[0])


def test_refs_deduplicate() -> None:
    def ref(
        source: str | None = None,
        title: str | None = None,
        year: str | None = None,
        doi: str | None = None,
    ):
        return {"authors": [], "title": title, "source": source, "year": year, "doi": doi}

    refs = [
        ref("Report one"),
        ref("Report two"),
        ref("Report one"),
        ref(title="Same", year="2000"),
        ref("Elsewhere", title=" same", year="2000"),
        ref(title="A", doi="10.1/X"),
        ref(title="B", doi="10.1/x"),
    ]
    kept = d._docx_refs_deduplicate(refs)
    assert [r["source"] or r["title"] for r in kept] == ["Report one", "Report two", "Same", "A"]


def test_text_after_bibliography(tmp_path: Path) -> None:
    body = body_of(
        tmp_path,
        f"<w:body {W}>"
        "<w:p><w:r><w:t>Some text.</w:t></w:r></w:p>"
        '<w:p><w:r><w:fldChar w:fldCharType="begin"/></w:r>'
        "<w:r><w:instrText>ADDIN ZOTERO_BIBL {} CSL_BIBLIOGRAPHY</w:instrText></w:r>"
        '<w:r><w:fldChar w:fldCharType="separate"/></w:r>'
        "<w:r><w:t>Ref one.</w:t></w:r></w:p>"
        "<w:p><w:r><w:t>Ref two. </w:t></w:r>"
        '<w:r><w:fldChar w:fldCharType="begin"/></w:r>'
        '<w:r><w:instrText>HYPERLINK "https://example.org"</w:instrText></w:r>'
        '<w:r><w:fldChar w:fldCharType="separate"/></w:r>'
        "<w:r><w:t>https://example.org</w:t></w:r>"
        '<w:r><w:fldChar w:fldCharType="end"/></w:r></w:p>'
        '<w:p><w:r><w:t>Ref three.</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r></w:p>'
        "<w:p><w:r><w:t>Appendix text.</w:t></w:r></w:p>"
        "</w:body>",
    )
    # 0-based positions (R: 2:4)
    assert d._docx_bibliography_rows(_all(body, "./p")) == [1, 2, 3]
    ps = _all(d._docx_strip_bibliography(body), "./p")
    assert [d._word_inline(p) for p in ps] == ["Some text.", "Appendix text."]

    # a whole file: an appendix after the Zotero bibliography
    doc = base_part("word/document.xml")
    appendix = (
        '<w:p><w:pPr><w:outlineLvl w:val="0"/></w:pPr><w:r><w:t>Appendix A</w:t></w:r></w:p>'
        "<w:p><w:r><w:t>The full wording of every item of the questionnaire is given here.</w:t></w:r></w:p>"
    )
    doc = doc.replace("<w:sectPr", appendix + "<w:sectPr", 1)
    out = make_docx(
        tmp_path / "out.docx", {"word/document.xml": doc}, docxfile("zotero_citations.docx")
    )
    p = d._docx_to_bibr12(out)
    assert len(p.bib) == 3
    ids = p.section.loc[p.section["header"] == "Appendix A", "section_id"].tolist()
    texts = col(p.text[p.text["section_id"].isin(ids)], "text")
    assert any("full wording of every item" in t for t in texts)


def _math(tmp_path: Path, omml: str) -> str:
    body = body_of(tmp_path, f"<w:body {W} {M}><w:p>{omml}</w:p></w:body>")
    return d._word_inline(_first(body, "./p"))


def test_equations(tmp_path: Path) -> None:
    body = body_of(
        tmp_path,
        f"<w:body {W} {M}>"
        '<w:p><w:r><w:t xml:space="preserve">the equation </w:t></w:r>'
        "<m:oMath><m:f><m:fPr/><m:num><m:r><m:t>a</m:t></m:r></m:num>"
        "<m:den><m:r><m:t>b</m:t></m:r></m:den></m:f></m:oMath></w:p></w:body>",
    )
    inl = d._word_inline(_first(body, "./p"))
    assert "<inline-formula>" in inl
    assert "mfrac" in inl
    assert not inl.startswith("<?xml")
    # a radical with no visible degree is a square root; with one it is mroot
    sq = _math(
        tmp_path,
        "<m:oMath><m:rad><m:radPr/><m:deg/><m:e><m:r><m:t>x</m:t></m:r></m:e></m:rad></m:oMath>",
    )
    assert "<msqrt>" in sq
    assert "mroot" not in sq
    root = _math(
        tmp_path,
        "<m:oMath><m:rad><m:radPr/><m:deg><m:r><m:t>3</m:t></m:r></m:deg>"
        "<m:e><m:r><m:t>x</m:t></m:r></m:e></m:rad></m:oMath>",
    )
    assert "<mroot>" in root


def test_tables_merged_cells(tmp_path: Path) -> None:
    body = body_of(
        tmp_path,
        f"<w:body {W}><w:tbl>"
        '<w:tr><w:tc><w:tcPr><w:gridSpan w:val="2"/></w:tcPr><w:p><w:r><w:t>Header</w:t></w:r></w:p></w:tc></w:tr>'
        "<w:tr><w:tc><w:p><w:r><w:t>A1</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>B1</w:t></w:r></w:p></w:tc></w:tr>"
        "</w:tbl></w:body>",
    )
    grid = d._docx_table_grid(_first(body, ".//tbl"), {})
    assert grid[0] == ["Header", "Header"]
    assert grid[1] == ["A1", "B1"]


def test_table_inside_a_cell(tmp_path: Path) -> None:
    def para(t: str) -> str:
        return f"<w:p><w:r><w:t>{t}</w:t></w:r></w:p>"

    def cell(inner: str) -> str:
        return f"<w:tc>{inner}</w:tc>"

    def tbl(*rows: str) -> str:
        return "<w:tbl>" + "".join(f"<w:tr>{r}</w:tr>" for r in rows) + "</w:tbl>"

    inner = tbl(cell(para("inner 1")) + cell(para("inner 2")))
    body = body_of(
        tmp_path,
        f"<w:body {W}>"
        + tbl(
            cell(para("outer A")) + cell(para("outer B") + inner),
            cell(para("outer C")) + cell(para("outer D")),
        )
        + para("Some text between the two tables.")
        + tbl(
            cell(para("second 1")) + cell(para("second 2")),
            cell(para("second 3")) + cell(para("second 4")),
        )
        + "</w:body>",
    )
    blocks = d._docx_body_blocks(body.getroot(), {}, {}, {}, None)
    tables = [b for b in blocks if b["type"] == "table"]
    assert len(tables) == 2
    assert [list(r) for r in tables[0]["rows"]] == [
        ["outer A", "outer B inner 1 inner 2"],
        ["outer C", "outer D"],
    ]
    assert [list(r) for r in tables[1]["rows"]] == [
        ["second 1", "second 2"],
        ["second 3", "second 4"],
    ]


def test_synthetic_docx(tmp_path: Path) -> None:
    ns = f"{W} {M} {REL}"
    body = (
        '<w:p><w:pPr><w:pStyle w:val="Title"/></w:pPr><w:r><w:t>A Synthetic Test Manuscript Title</w:t></w:r></w:p>'
        '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Results</w:t></w:r></w:p>'
        '<w:p><w:r><w:t xml:space="preserve">The effect was significant. See </w:t></w:r>'
        '<w:r><w:footnoteReference w:id="2"/></w:r>'
        '<w:hyperlink r:id="rIdHL"><w:r><w:t>our repository</w:t></w:r></w:hyperlink>'
        "<w:r><w:t>.</w:t></w:r></w:p>"
        '<w:tbl><w:tr><w:tc><w:tcPr><w:gridSpan w:val="2"/></w:tcPr><w:p><w:r><w:t>Header spans two</w:t></w:r></w:p></w:tc></w:tr>'
        "<w:tr><w:tc><w:p><w:r><w:t>A1</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>B1</w:t></w:r></w:p></w:tc></w:tr></w:tbl>"
    )
    doc = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document {ns}>'
        f"<w:body>{body}</w:body></w:document>"
    )
    fn = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:footnotes {ns}>'
        '<w:footnote w:id="-1" w:type="separator"><w:p/></w:footnote>'
        '<w:footnote w:id="0" w:type="continuationSeparator"><w:p/></w:footnote>'
        '<w:footnote w:id="2"><w:p><w:r><w:t>A footnote.</w:t></w:r></w:p></w:footnote>'
        "</w:footnotes>"
    )
    rels = base_part("word/_rels/document.xml.rels").replace(
        "</Relationships>",
        '<Relationship Id="rIdHL" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" '
        'Target="https://example.org/repo" TargetMode="External"/></Relationships>',
        1,
    )
    out = make_docx(
        tmp_path / "out.docx",
        {"word/document.xml": doc, "word/footnotes.xml": fn, "word/_rels/document.xml.rels": rels},
        docxfile("zotero_citations.docx"),
    )
    p = d._docx_to_bibr12(out)
    assert one(p.info, "title") == "A Synthetic Test Manuscript Title"
    assert len(p.footnote) == 1
    assert len(p.table) == 1
    assert list(one(p.table, "contents")[0]) == ["Header spans two / A1", "Header spans two / B1"]
    assert "https://example.org/repo" in set(p.url["href"])


def test_grid_before(tmp_path: Path) -> None:
    body = body_of(
        tmp_path,
        f"<w:body {W}><w:tbl>"
        "<w:tr><w:tc><w:p><w:r><w:t>A</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>B</w:t></w:r></w:p></w:tc></w:tr>"
        '<w:tr><w:trPr><w:gridBefore w:val="1"/></w:trPr>'
        "<w:tc><w:p><w:r><w:t>only-B</w:t></w:r></w:p></w:tc></w:tr>"
        "</w:tbl></w:body>",
    )
    grid = d._docx_table_grid(_first(body, ".//tbl"), {})
    assert grid[0] == ["A", "B"]
    assert grid[1] == ["", "only-B"]


def test_vml_figure(tmp_path: Path) -> None:
    body = body_of(
        tmp_path,
        f'<w:body {W} xmlns:v="urn:schemas-microsoft-com:vml">'
        '<w:p><w:r><w:pict><v:shape><v:imagedata r-id="rId1"/></v:shape></w:pict></w:r></w:p>'
        '<w:p><w:pPr><w:pStyle w:val="Caption1"/></w:pPr><w:r><w:t>Figure 1. A legacy image.</w:t></w:r></w:p>'
        "</w:body>",
    )
    styles = _xml_read_plain(
        None,
        txt=f'<w:styles {W}><w:style w:styleId="Caption1"><w:name w:val="Caption"/></w:style></w:styles>',
    )
    caption_id = d._docx_style_id_for_name(styles, "Caption")
    blocks = d._docx_body_blocks(body.getroot(), {}, {}, {}, caption_id)
    figs = [b for b in blocks if b["type"] == "fig"]
    assert len(figs) == 1
    assert "A legacy image" in figs[0]["caption"]


def test_soft_hyphen(tmp_path: Path) -> None:
    body = body_of(
        tmp_path,
        f"<w:body {W}>"
        '<w:p><w:r><w:t xml:space="preserve">co</w:t></w:r><w:r><w:softHyphen/></w:r>'
        "<w:r><w:t>operate</w:t></w:r></w:p></w:body>",
    )
    assert d._word_inline(_first(body, "./p")) == "co­operate"


def test_document_part_at_another_path(tmp_path: Path) -> None:
    out = make_docx(
        tmp_path / "out.docx",
        {
            "_rels/.rels": (
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
                'Target="/word/document2.xml"/></Relationships>'
            ),
            "word/document2.xml": (
                f"<w:document {W}><w:body><w:p><w:r><w:t>Found at a renamed path.</w:t></w:r></w:p>"
                "</w:body></w:document>"
            ),
        },
    )
    parts = d._docx_read_parts(out)
    assert parts["document"] is not None
    assert "Found at a renamed path" in "".join(parts["document"].itertext())


def test_authors_from_core_properties(tmp_path: Path) -> None:
    """Quarto: authors from docProps/core.xml's dc:creator when the body names none."""
    out = make_docx(
        tmp_path / "out.docx",
        {
            "word/document.xml": (
                f"<w:document {W}><w:body><w:p><w:r><w:t>No author is named in the body text.</w:t></w:r></w:p>"
                "</w:body></w:document>"
            ),
            "docProps/core.xml": (
                '<?xml version="1.0" encoding="UTF-8"?><cp:coreProperties '
                'xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
                'xmlns:dc="http://purl.org/dc/elements/1.1/">'
                "<dc:creator>Jane Doe; John Smith</dc:creator></cp:coreProperties>"
            ),
        },
    )
    p = d._docx_to_bibr12(out)
    assert col(p.author, "given") == ["Jane", "John"]
    assert col(p.author, "family") == ["Doe", "Smith"]


def test_quarto_abstract_title_style(tmp_path: Path) -> None:
    out = make_docx(
        tmp_path / "out.docx",
        {
            "word/document.xml": (
                f"<w:document {W}><w:body>"
                '<w:p><w:pPr><w:pStyle w:val="Title"/></w:pPr><w:r><w:t>The Real Title</w:t></w:r></w:p>'
                '<w:p><w:pPr><w:pStyle w:val="AbstractTitle"/></w:pPr><w:r><w:t>Abstract</w:t></w:r></w:p>'
                '<w:p><w:pPr><w:pStyle w:val="Abstract"/></w:pPr><w:r><w:t>The abstract\'s own text.</w:t></w:r></w:p>'
                '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Introduction</w:t></w:r></w:p>'
                "<w:p><w:r><w:t>Body text, not part of the abstract.</w:t></w:r></w:p>"
                "</w:body></w:document>"
            ),
            "word/styles.xml": (
                f"<w:styles {W}>"
                '<w:style w:styleId="Title" w:type="paragraph"><w:name w:val="Title"/></w:style>'
                '<w:style w:styleId="AbstractTitle" w:type="paragraph"><w:name w:val="Abstract Title"/></w:style>'
                '<w:style w:styleId="Abstract" w:type="paragraph"><w:name w:val="Abstract"/></w:style>'
                '<w:style w:styleId="Heading1" w:type="paragraph"><w:name w:val="heading 1"/></w:style>'
                "</w:styles>"
            ),
        },
    )
    p = d._docx_to_bibr12(out)
    assert one(p.info, "title") == "The Real Title"
    assert one(p.info, "abstract") == "The abstract's own text."


def test_headings_made_by_hand(tmp_path: Path) -> None:
    def para(text: str, bold: bool = False, centred: bool = False, style: str | None = None) -> str:
        return (
            "<w:p><w:pPr>"
            + (f'<w:pStyle w:val="{style}"/>' if style else "")
            + ('<w:jc w:val="center"/>' if centred else "")
            + "</w:pPr><w:r>"
            + ("<w:rPr><w:b/></w:rPr>" if bold else "")
            + f"<w:t>{text}</w:t></w:r></w:p>"
        )

    doc = (
        f"<w:document {W}><w:body>"
        + para("A Study of Headings Made by Hand", bold=True, centred=True)
        + para("Jane Doe", centred=True)
        + para("Abstract", bold=True)
        + para("The abstract's own text is one sentence long.")
        + para("Introduction", style="Heading2")
        + para(
            "The introduction is not part of the abstract, although its heading has a lower level."
        )
        + para("Method", centred=True)
        + para("Forty people took part in the study, which lasted an hour.")
        + para("Results", bold=True)
        + para("The effect was large and in the direction that was predicted.")
        + para(
            "A whole sentence in bold, which is too long to be a heading because it ends in a full stop.",
            bold=True,
        )
        + para("Daftar Pustaka", bold=True)
        + para("Doe, J. (2020). A first article about headings. Journal of Tests, 1(2), 3-4.")
        + para("Smith, J. (2021). A second article about headings. Journal of Tests, 2(3), 5-6.")
        + "</w:body></w:document>"
    )
    styles = (
        f"<w:styles {W}>"
        '<w:style w:styleId="Heading2" w:type="paragraph"><w:name w:val="heading 2"/></w:style>'
        "</w:styles>"
    )
    out = make_docx(tmp_path / "out.docx", {"word/document.xml": doc, "word/styles.xml": styles})
    p = d._docx_to_bibr12(out)
    assert one(p.info, "input_format") == "docx"
    assert one(p.info, "title") == "A Study of Headings Made by Hand"
    assert one(p.info, "abstract") == "The abstract's own text is one sentence long."
    headers = [h for h in col(p.section, "header") if h is not None]
    assert {"Introduction", "Method", "Results"} <= set(headers)
    assert not any("Jane Doe" in h or "whole sentence" in h for h in headers)
    assert any("whole sentence in bold" in t for t in p.text["text"])
    assert len(p.bib) == 2


def test_reference_heading_in_other_languages() -> None:
    for h in (
        "References",
        "REFERENCES CITED",
        "Daftar Pustaka",
        "Kaynakça",
        "Bibliographie",
        "Literaturverzeichnis",
        "参考文献",
        "Список литературы",
    ):
        assert _blk_heading_kind(h) == "references", h
    assert _blk_heading_kind("Abstrak") == "abstract"
    assert _blk_heading_kind("Kata Kunci:") == "keywords"
    assert _blk_heading_kind("Pendahuluan") is None


def test_search_without_namespaces() -> None:
    doc = _xml_read_plain(
        None, txt='<w:a xmlns:w="urn:x"><w:b w:val="1"/><w:b w:val="2"><w:c/></w:b></w:a>'
    )
    assert [b.get("w-val") for b in _all(doc, ".//b")] == ["1", "2"]
    assert _first(doc, ".//b[c]").get("w-val") == "2"
    assert _first(doc, ".//none") is None
    assert _all(doc, ".//none") == []


def test_reference_list_found_in_lists_tables_and_subheadings() -> None:
    def n_refs(blocks: list[dict]) -> tuple[int, object]:
        xml = _xml_read_plain(
            None, txt=_jats_from_blocks(blocks, {"title": "A title that is long enough"})
        )
        return len(_all(xml, "//ref")), xml

    def texts(xml: object, xpath: str) -> list[str]:
        return ["".join(n.itertext()) for n in _all(xml, xpath)]

    ref1 = "Doe, J. (2020). A first article about headings. Journal of Tests, 1, 3-4."
    ref2 = "Smith, J. (2021). A second article about headings. Journal of Tests, 2, 5-6."
    text = _blk_p("A paragraph of the body that is not a reference at all.")

    items = {"type": "list", "ordered": True, "items": ["A point of the conclusion", "References"]}
    n, xml = n_refs([_blk_h("Conclusion", 1), text, items, _blk_p(ref1), _blk_p(ref2)])
    assert n == 2
    assert texts(xml, "//list-item") == ["A point of the conclusion"]

    refs_table = _blk_table([["[1]", ref1], ["[2]", ref2]])
    other_table = _blk_table([["Group", "Mean"], ["A", "1.5"]])
    n, xml = n_refs([_blk_h("Method", 1), text, _blk_h("References", 1), refs_table, other_table])
    assert n == 2
    assert "[1]" not in texts(xml, "//ref")[0]
    assert len(_all(xml, "//table-wrap")) == 1

    n, xml = n_refs(
        [
            _blk_h("References", 1),
            _blk_h("Journals", 1),
            _blk_p(ref1),
            _blk_h("Books", 1),
            _blk_p(ref2),
            _blk_h("Appendix", 1),
            text,
        ]
    )
    assert n == 2
    assert texts(xml, "//sec/title") == ["Appendix"]

    n, xml = n_refs(
        [_blk_h("References", 1), _blk_p(ref1), _blk_note("The text of a footnote.", "1")]
    )
    assert n == 1
    assert len(_all(xml, "//fn")) == 1


def test_title_style_below_the_text_is_a_heading() -> None:
    blocks = [
        {"type": "title", "text": "The Title of the Paper"},
        _blk_p("Text of the paper."),
        {"type": "title", "text": "References"},
        _blk_p("Doe, J. (2020). An article."),
    ]
    assert [b["type"] for b in d._word_hand_headings(blocks)] == ["title", "p", "h", "p"]


def test_web_address_after_astral_character(tmp_path: Path) -> None:
    tei = tmp_path / "t.xml"
    tei.write_text(
        '<TEI xmlns="http://www.tei-c.org/ns/1.0"><text><body><div><p>The letter \U0001d6fd and \U0001d6fc, '
        'see <ref type="url" target="https://osf.io/abc12">https://osf.io/abc12</ref> for the data.</p>'
        "</div></body></text></TEI>\n",
        encoding="utf-8",
    )
    xml = _xml_read_grobid(tei, pdf_repairs=False)
    ref = _first(xml, "//ref")
    assert ref.get("target") == "https://osf.io/abc12"
    assert "".join(ref.itertext()) == "https://osf.io/abc12"


def test_bold_switched_off(tmp_path: Path) -> None:
    """I-14: bold or italic that is switched off is not read as on."""

    def run(prop: str) -> str:
        return f"<w:p><w:r><w:rPr>{prop}</w:rPr><w:t>word</w:t></w:r></w:p>"

    props = [
        "<w:b/>",
        '<w:b w:val="true"/>',
        '<w:b w:val="off"/>',
        '<w:b w:val="0"/>',
        '<w:b w:val="false"/>',
        '<w:i w:val="off"/>',
        '<w:i w:val="none"/>',
        "",
    ]
    body = body_of(tmp_path, f"<w:body {W}>" + "".join(run(x) for x in props) + "</w:body>")
    ps = _all(body, "./p")
    assert [d._word_inline(p) for p in ps] == [
        "<bold>word</bold>",
        "<bold>word</bold>",
        *["word"] * 6,
    ]
    assert d._word_on(_first(ps[0], "./r/rPr/b")) is True
    assert d._word_on(_first(ps[2], "./r/rPr/b")) is False
    assert d._word_on(_first(ps[7], "./r/rPr/b")) is None


def test_fallback_reference_parser() -> None:
    """#766: a reference that ends in a DOI link or a web address keeps its fields."""
    r = d._fallback_parse_one_reference(
        "MacLeod, C. M. (1991). Half a century of research on the Stroop effect: An integrative review. "
        "Psychological Bulletin, 109(2), 163–203. https://doi.org/10.1037/0033-2909.109.2.163"
    )
    assert r["authors"][0]["family"] == "MacLeod"
    assert r["authors"][0]["given"] == "C. M."
    assert r["year"] == "1991"
    assert r["title"] == "Half a century of research on the Stroop effect: An integrative review"
    assert r["source"] == "Psychological Bulletin"
    assert [r["volume"], r["issue"], r["fpage"], r["lpage"]] == ["109", "2", "163", "203"]
    assert r["doi"] == "10.1037/0033-2909.109.2.163"
    assert r["url"] is None
    r = d._fallback_parse_one_reference(
        "Lakens, D. (2013). Calculating and reporting effect sizes to facilitate cumulative science: "
        "A practical primer for t-tests and ANOVAs. Frontiers in Psychology, 4. https://doi.org/10.3389/fpsyg.2013.00863"
    )
    assert r["source"] == "Frontiers in Psychology"
    assert r["volume"] == "4"
    assert r["fpage"] is None
    assert r["doi"] == "10.3389/fpsyg.2013.00863"
    r = d._fallback_parse_one_reference(
        "Champely, S. (2020). Pwr: Basic functions for power analysis. https://doi.org/10.32614/CRAN.package.pwr"
    )
    assert r["title"] == "Pwr: Basic functions for power analysis"
    assert r["source"] is None
    assert r["doi"] == "10.32614/CRAN.package.pwr"
    r = d._fallback_parse_one_reference(
        "Hortensius, R., Schutter, D. J. L. G., & Gelder, B. de. (2016). Personal distress, but not sympathy, "
        "predicts the negative influence of bystanders on responding to an emergency. "
        "Cognitive, Affective, & Behavioral Neuroscience. https://doi.org/10.3758/s13415-014-0326-3"
    )
    assert [a["family"] for a in r["authors"]] == ["Hortensius", "Schutter", "Gelder"]
    assert r["title"] == (
        "Personal distress, but not sympathy, predicts the negative influence of bystanders on responding to an emergency"
    )
    assert r["source"] == "Cognitive, Affective, & Behavioral Neuroscience"
    r = d._fallback_parse_one_reference(
        "Doe, J. (2019). A web page about things. Some Site. https://example.org/things"
    )
    assert r["source"] == "Some Site"
    assert r["doi"] is None
    assert r["url"] == "https://example.org/things"
    r = d._fallback_parse_one_reference("Roe, R. (2018). A report. doi:10.1000/xyz123.")
    assert r["title"] == "A report"
    assert r["doi"] == "10.1000/xyz123"
    r = d._fallback_parse_one_reference(
        "Smith, A. B., & Jones, C. (2001). A study of tests. Test Journal, 3(1), 1-10."
    )
    assert [r["source"], r["volume"], r["issue"], r["fpage"], r["lpage"]] == [
        "Test Journal",
        "3",
        "1",
        "1",
        "10",
    ]
    r = d._fallback_parse_one_reference("Some words without a year")
    assert r["title"] is None
    assert r["raw_text"] == "Some words without a year"


def test_zotero_citations_are_xrefs() -> None:
    """#767."""
    p = mc.read(docxfile("zotero_citations.docx"))
    x = p.xref[p.xref["xref_type"] == "bib"]
    assert len(x) == 3
    assert set(x["target_id"]) == set(p.bib["bib_id"])
    assert not p.text["text"].str.contains("ZOTERO|CSL_CITATION").any()
    assert mc.module_run(p, "ref_consistency").traffic_light == "green"


def test_mendeley_citations_are_xrefs() -> None:
    """#767."""
    p = mc.read(docxfile("mendeley_citations.docx"))
    x = p.xref[p.xref["xref_type"] == "bib"]
    assert len(x) == 3
    assert set(x["target_id"]) == set(p.bib["bib_id"].iloc[1:])
    assert "Seo, 2019" in x["contents"].iloc[0]


def test_docx_cite_author_year() -> None:
    """#767: citations by author and year become cross-references."""
    refs = d._fallback_parse_reference_list(
        [
            "Hortensius, R., Schutter, D. J. L. G., & Gelder, B. de. (2016). Personal distress. "
            "Cognitive, Affective, & Behavioral Neuroscience. https://doi.org/10.3758/s13415-014-0326-3",
            "Long, B., & Konkle, T. (2017). A familiar-size Stroop effect. Cognition, 168, 234-242.",
            "Konkle, T. (2017a). Another paper. Journal, 1, 1-2.",
        ]
    )
    blocks = [
        _blk_p("Interference arises (Long &amp; Konkle, 2017)."),
        _blk_p(
            "Used in an emergency (Hortensius et al., 2016). Long and Konkle (2017) agree; Konkle (2017a) too "
            "(see Smith, 2017; Long &amp; Konkle, 2017)."
        ),
        _blk_p("The year alone (2017), Long (2016) and MacLeod (1991) are not cited."),
        _blk_h("Long (2017) in a heading", 2),
        _blk_list(["in a list (Konkle, 2017a)", "not here"]),
    ]
    out = d._docx_cite_author_year(blocks, refs)

    def xref(rid: str, text: str) -> str:
        return f'<xref ref-type="bibr" rid="{rid}">{text}</xref>'

    assert out[0]["text"] == f"Interference arises ({xref('r2', 'Long &amp; Konkle, 2017')})."
    assert out[1]["text"] == (
        f"Used in an emergency ({xref('r1', 'Hortensius et al., 2016')}). "
        f"{xref('r2', 'Long and Konkle (2017)')} agree; {xref('r3', 'Konkle (2017a)')} too ("
        f"{xref('r2', 'see Smith, 2017; Long &amp; Konkle, 2017')})."
    )
    assert out[2]["text"] == blocks[2]["text"]
    assert out[3]["text"] == blocks[3]["text"]
    assert out[4]["items"][0] == f"in a list ({xref('r3', 'Konkle, 2017a')})"
    assert out[4]["items"][1] == "not here"
    assert d._docx_cite_author_year(blocks, [{"authors": [], "year": None}]) == blocks


def test_docx_without_citation_fields(tmp_path: Path) -> None:
    """#766, #767: references under the heading are parsed, citations found."""

    def p_(text: str, style: str | None = None) -> str:
        sty = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
        return f'<w:p>{sty}<w:r><w:t xml:space="preserve">{text}</w:t></w:r></w:p>'

    out = synthetic_docx(
        tmp_path,
        p_("A Manuscript Without Fields", "Title")
        + p_("Introduction", "Heading1")
        + p_("Stroop-like interference arises for familiar size (Long &amp; Konkle, 2017).")
        + p_("Hortensius et al. (2016) studied bystanders. A result was significant (p = 0.03).")
        + p_("References", "Heading1")
        + p_(
            "Hortensius, R., Schutter, D. J. L. G., &amp; Gelder, B. de. (2016). Personal distress, but not "
            "sympathy, predicts the negative influence of bystanders on responding to an emergency. Cognitive, "
            "Affective, &amp; Behavioral Neuroscience. https://doi.org/10.3758/s13415-014-0326-3"
        )
        + p_(
            "Long, B., &amp; Konkle, T. (2017). A familiar-size Stroop effect in the absence of basic-level "
            "recognition. Cognition, 168, 234–242. https://doi.org/10.1016/j.cognition.2017.06.025"
        ),
    )
    p = d._docx_to_bibr12(out)
    assert col(p.bib, "title") == [
        "Personal distress, but not sympathy, predicts the negative influence of bystanders on responding to an emergency",
        "A familiar-size Stroop effect in the absence of basic-level recognition",
    ]
    assert col(p.bib, "doi") == ["10.3758/s13415-014-0326-3", "10.1016/j.cognition.2017.06.025"]
    assert col(p.bib, "year") == [2016, 2017]
    x = p.xref[p.xref["xref_type"] == "bib"]
    assert len(x) == 2
    assert set(x["contents"]) == {"Long & Konkle, 2017", "Hortensius et al. (2016)"}
    assert set(x["target_id"]) == set(p.bib["bib_id"])
    assert p.text["text"].str.contains("Behavioral Neuroscience").sum() == 1
    assert mc.module_run(p, "ref_consistency").traffic_light == "green"


def test_docx_reference_blocks() -> None:
    blocks = [
        _blk_h("Results", 1),
        _blk_p("text"),
        _blk_h("References", 1),
        _blk_p("A (2001). B."),
        _blk_h("Journals", 2),
        _blk_list(["C (2002). D."]),
        _blk_fig("a figure"),
        _blk_h("Appendix", 1),
        _blk_p("more"),
    ]
    # 0-based positions (R: c(4, 6))
    assert d._docx_reference_blocks(blocks) == [3, 5]
    assert d._docx_reference_blocks(blocks[:2]) == []
    assert d._docx_reference_blocks([_blk_h("References", 1)]) == []
