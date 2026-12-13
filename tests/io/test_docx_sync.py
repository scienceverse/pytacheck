"""Port of upstream #831, #832, #834 tests from ``tests/testthat/test-import-docx.R``."""

from __future__ import annotations

import base64
import json
import zipfile
import zlib
from pathlib import Path

import pytest
from lxml import etree

from metacheck.io import docx as d
from metacheck.io.xml_blocks import (
    _blk_h,
    _blk_is_reference_entry,
    _blk_p,
    _blk_reference_list_end,
    _blk_reference_shaped,
    _blocks_to_bibr12,
    _jats_from_blocks,
    _xml_read_plain,
)

ROOT = Path(__file__).resolve().parents[2]
DOCX_FIXTURES = ROOT / "upstream" / "metacheck" / "tests" / "testthat" / "fixtures" / "docx"
W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'

pytestmark = pytest.mark.filterwarnings("ignore")


def _synthetic_docx(tmp_path: Path, body: str) -> Path:
    doc = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document {W}>'
        f"<w:body>{body}</w:body></w:document>"
    )
    out = tmp_path / "synthetic.docx"
    base = DOCX_FIXTURES / "zotero_citations.docx"
    with zipfile.ZipFile(out, "w") as z:
        with zipfile.ZipFile(base) as src:
            for info in src.infolist():
                if info.filename != "word/document.xml":
                    z.writestr(info, src.read(info.filename))
        z.writestr("word/document.xml", doc.encode("utf-8"))
    return out


def _read_plain(tmp_path: Path, name: str, xml: str):
    p = tmp_path / name
    p.write_text(xml, encoding="utf-8")
    return _xml_read_plain(p).getroot()


# -- #831: citations crossing inline tags & malformed-XML error message --------------


def test_docx_cite_author_year_crossing_bold_or_link_gives_well_formed_xml() -> None:
    refs = d._fallback_parse_reference_list(
        [
            "Long, B., & Konkle, T. (2017). A familiar-size Stroop effect. Cognition, 168, 234-242.",
            "Silk, J. B. (2002). Using the F-word in primatology. Behaviour, 139, 421-446.",
        ]
    )

    def xref(rid: str, text: str) -> str:
        return f'<xref ref-type="bibr" rid="{rid}">{text}</xref>'

    def cite(text: str) -> str:
        return d._docx_cite_author_year([_blk_p(text)], refs)[0]["text"]

    def well_formed(text: str) -> None:
        etree.fromstring(f"<p>{text}</p>".encode())

    # the bracket is bold, the citation is not (umzsk_v1): the closing tag stays outside
    out = cite("limits<bold> (</bold>Long &amp; Konkle, 2017). More")
    assert out == f"limits<bold> (</bold>{xref('r1', 'Long &amp; Konkle, 2017')}). More"
    well_formed(out)

    # bold ends inside the citation (yvs2j_v1): closed before it, opened again inside
    out = cite("<bold>Scale (DBT-WCCL</bold>; Long &amp; Konkle, 2017)")
    assert out == (
        f"<bold>Scale (</bold>{xref('r1', '<bold>DBT-WCCL</bold>; Long &amp; Konkle, 2017')})"
    )
    well_formed(out)

    # a link begins inside the citation and ends after it (Paperpile, vgwqt_v2):
    # closed at the citation's end, opened again after it
    out = cite(
        'friends (e.g., <ext-link href="a">Silk, 2002</ext-link>; '
        'but see <ext-link href="b">Long &amp; Konkle, 2017)</ext-link> next'
    )
    assert out == (
        "friends ("
        + xref(
            "r2 r1",
            'e.g., <ext-link href="a">Silk, 2002</ext-link>; '
            'but see <ext-link href="b">Long &amp; Konkle, 2017</ext-link>',
        )
        + '<ext-link href="b">)</ext-link> next'
    )
    well_formed(out)

    # brackets inside a link's address are not a citation
    text = 'see <ext-link href="https://x.org/a_(Silk_2002)">a page</ext-link>'
    assert cite(text) == text


def test_read_docx_citation_crossing_bold_text(tmp_path: Path) -> None:
    def r_(text: str, bold: bool = False) -> str:
        pr = "<w:rPr><w:b/></w:rPr>" if bold else ""
        return f'<w:r>{pr}<w:t xml:space="preserve">{text}</w:t></w:r>'

    def p_(*runs: str, style: str | None = None) -> str:
        ppr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
        return f"<w:p>{ppr}{''.join(runs)}</w:p>"

    out = _synthetic_docx(
        tmp_path,
        "".join(
            [
                p_(r_("A Manuscript Without Fields"), style="Title"),
                p_(r_("Introduction"), style="Heading1"),
                p_(
                    r_("The Stroop Checklist (SC", bold=True),
                    r_("; Long &amp; Konkle, 2017) was used."),
                ),
                p_(r_("References"), style="Heading1"),
                p_(
                    r_(
                        "Long, B., &amp; Konkle, T. (2017). A familiar-size Stroop effect. "
                        "Cognition, 168, 234-242."
                    )
                ),
            ]
        ),
    )
    paper = d._docx_to_bibr12(out)
    assert len(paper.bib) == 1
    assert int((paper.xref["xref_type"] == "bib").sum()) == 1


def test_blocks_to_bibr12_reports_malformed_generated_xml(tmp_path: Path) -> None:
    bad = [_blk_p("<bold>unclosed")]
    with pytest.raises(ValueError, match=r"XML that is not well formed.*fault in metacheck"):
        _blocks_to_bibr12(tmp_path / "x.xml", bad, {"version": "test"}, "test")


# -- #832: EndNote EN.JS.CITE, Paperpile, Citavi, notes, _docx_ref_known -------------


def test_endnote_parse_citation_reads_en_js_cite_flddata() -> None:
    rec = (
        "<EndNote><Cite><Author>Smith</Author><Year>2020</Year>"
        '<record><ref-type name="Journal Article">17</ref-type>'
        "<contributors><authors><author>Smith, Ann</author></authors></contributors>"
        "<titles><title>A title</title><secondary-title>A Journal</secondary-title></titles>"
        "<dates><year>2020</year></dates><pages>1-9</pages>"
        "<electronic-resource-num>10.1/abc</electronic-resource-num>"
        "</record></Cite></EndNote>"
    )
    b64 = base64.b64encode(rec.encode("utf-8")).decode("ascii")
    begin = etree.fromstring(f"<fldChar><fldData>{b64}</fldData></fldChar>".encode())
    x = d._endnote_parse_citation(" ADDIN EN.JS.CITE ", begin)
    assert x is not None
    ref = d._endnote_record_to_ref(d._first(x, ".//Cite/record"))
    assert ref["authors"][0]["family"] == "Smith"
    assert ref["title"] == "A title"
    assert ref["doi"] == "10.1/abc"
    assert d._endnote_parse_citation(" ADDIN EN.JS.OTHER ", begin) is None


def test_paperpile_parse_citation_reads_compressed_json() -> None:
    items = [
        {
            "author": [{"first": "Szabolcs", "last": "Kéri"}],
            "title": "Category learning",
            "journalfull": "Brain Research Reviews",
            "journal": "Brain Res. Rev.",
            "published": {"year": "2003", "month": "9"},
            "volume": "43",
            "issue": "1",
            "pages": "85-109",
            "doi": "10.1016/x",
            "pubtype": "PP_ARTICLE",
            "url": ["http://dx.doi.org/10.1016/x", "https://example.org"],
        },
        {
            "author": [{"collective": "Veritas Health Innovation"}],
            "title": "Covidence",
            "published": {"year": "2026"},
            "pubtype": "PP_MISC",
        },
    ]
    payload = json.dumps(items, ensure_ascii=False).encode("utf-8")
    data = base64.b64encode(zlib.compress(payload)).decode("ascii")
    instr = (
        "ADDIN paperpile_citation <clusterId>U538</clusterId>"
        f"<metadata><citation><id>1</id></citation></metadata><data>{data}</data>"
    )
    parsed = d._paperpile_parse_citation(instr)
    assert parsed is not None
    refs = [d._paperpile_item_to_ref(it) for it in parsed]
    assert len(refs) == 2
    assert refs[0]["authors"][0]["family"] == "Kéri"
    assert refs[0]["source"] == "Brain Research Reviews"
    assert {k: refs[0][k] for k in ("year", "volume", "issue", "fpage", "lpage", "doi", "url")} == {
        "year": "2003",
        "volume": "43",
        "issue": "1",
        "fpage": "85",
        "lpage": "109",
        "doi": "10.1016/x",
        "url": "http://dx.doi.org/10.1016/x",
    }
    assert d._docx_publication_type(refs[0]["publication_type"]) == "article-journal"
    assert refs[1]["authors"][0]["literal"] == "Veritas Health Innovation"
    assert (
        d._paperpile_parse_citation("ADDIN paperpile_citation <data>not base64 zlib</data>") is None
    )
    assert d._paperpile_parse_citation("ADDIN ZOTERO_ITEM CSL_CITATION {}") is None


def test_citavi_parse_citation_reads_base64_json_and_resolves_refs() -> None:
    x = {
        "$id": "1",
        "Entries": [
            {
                "$id": "2",
                "PageRange": {"$id": "3", "OriginalString": "4"},
                "Reference": {
                    "$id": "4",
                    "Authors": [
                        {
                            "$id": "5",
                            "LastName": "Smith",
                            "FirstName": "Ann",
                            "MiddleName": "B.",
                        }
                    ],
                    "Title": "First",
                    "Year": "2020",
                    "Doi": "10.1/a",
                    "Periodical": {"$id": "6", "Name": "J Test"},
                    "PageRange": "<sp>\r\n  <n>1</n>\r\n</sp>\r\n<ep>\r\n  <n>9</n>\r\n</ep>\r\n<os>1-9</os>",
                    "Volume": "3",
                    "Number": "2",
                    "ReferenceType": "JournalArticle",
                },
            },
            {
                "$id": "7",
                "Reference": {
                    "$id": "8",
                    "Authors": [{"$ref": "5"}],
                    "Title": "A chapter",
                    "ReferenceType": "Contribution",
                    "ParentReference": {
                        "$id": "9",
                        "Title": "The Book",
                        "Year": "[In press] 2024",
                    },
                },
            },
        ],
    }
    b64 = base64.b64encode(json.dumps(x).encode("utf-8")).decode("ascii")
    parsed = d._citavi_parse_citation(f"ADDIN CitaviPlaceholder{{{b64}}}")
    assert parsed is not None
    refs = [d._citavi_reference_to_ref(r) for r in parsed]
    assert len(refs) == 2
    assert {k: refs[0]["authors"][0][k] for k in ("family", "given")} == {
        "family": "Smith",
        "given": "Ann B.",
    }
    assert {
        k: refs[0][k]
        for k in ("title", "source", "year", "volume", "issue", "fpage", "lpage", "doi")
    } == {
        "title": "First",
        "source": "J Test",
        "year": "2020",
        "volume": "3",
        "issue": "2",
        "fpage": "1",
        "lpage": "9",
        "doi": "10.1/a",
    }
    # the second entry's author is a copy of the first's, written as {"$ref": "5"}
    assert refs[1]["authors"][0]["family"] == "Smith"
    assert {k: refs[1][k] for k in ("source", "year")} == {"source": "The Book", "year": "2024"}
    assert d._docx_publication_type(refs[1]["publication_type"]) == "book"
    assert d._citavi_parse_citation("ADDIN CitaviPlaceholder{bm90IGpzb24=}") is None


def test_docx_starts_bibliography_recognises_paperpile_and_citavi() -> None:
    for instr in (
        " ADDIN paperpile_bibliography ",
        " ADDIN CITAVI.BIBLIOGRAPHY ",
        " ADDIN citavi bibliography ",
    ):
        p = etree.fromstring(f"<p><r><instrText>{instr}</instrText></r></p>".encode())
        assert d._docx_starts_bibliography(p) is True


def test_docx_refs_extract_all_reads_citation_fields_in_footnotes(tmp_path: Path) -> None:
    def zot(title: str) -> str:
        return (
            'ADDIN ZOTERO_ITEM CSL_CITATION {"citationItems":[{"itemData":'
            f'{{"type":"article-journal","title":"{title}",'
            '"author":[{"family":"Doe","given":"J"}],"issued":{"date-parts":[[2019]]}}}]}'
        )

    def field(title: str) -> str:
        return (
            '<w:r><w:fldChar w:fldCharType="begin"/></w:r>'
            f"<w:r><w:instrText>{zot(title)}</w:instrText></w:r>"
            '<w:r><w:fldChar w:fldCharType="separate"/></w:r>'
            "<w:r><w:t>(Doe, 2019)</w:t></w:r>"
            '<w:r><w:fldChar w:fldCharType="end"/></w:r>'
        )

    doc = _read_plain(
        tmp_path,
        "doc.xml",
        f"<w:document {W}><w:body><w:p>{field('In the text')}</w:p></w:body></w:document>",
    )
    notes = _read_plain(
        tmp_path,
        "notes.xml",
        f'<w:footnotes {W}><w:footnote w:id="1"><w:p>{field("Only in a note")}</w:p>'
        "</w:footnote></w:footnotes>",
    )
    refs = d._docx_refs_extract_all(doc, notes=[notes, None])
    assert [r["title"] for r in refs] == ["In the text", "Only in a note"]
    assert len(d._docx_refs_extract_all(doc)) == 1


def test_docx_ref_known_matches_typed_entries_already_in_citation_manager() -> None:
    known = [
        {
            "authors": [{"family": "Long", "given": "B."}],
            "title": "A familiar-size Stroop effect",
            "year": "2017",
            "doi": "10.1016/j.cognition.2017.06.025",
        },
        {
            "authors": [{"family": "World Health Organization", "given": None}],
            "title": "Suicide",
            "year": "2025",
            "doi": None,
        },
        {"authors": [], "title": "OSF", "year": None, "doi": None},
        {
            "authors": [{"family": "Silk", "given": "J. B."}],
            "title": "Using the F-word in primatology",
            "year": "2002",
            "doi": None,
        },
    ]
    typed = d._fallback_parse_reference_list(
        [
            # the same DOI
            "Long, B., & Konkle, T. (2017). Another rendering of the title. Cognition, 168, 234-242. "
            "https://doi.org/10.1016/j.cognition.2017.06.025",
            # a short title the parser cannot split
            "World Health Organization. (2025, March 25). Suicide. "
            "https://www.who.int/news-room/fact-sheets/detail/suicide",
            "19. OSF. Accessed March 14, 2024. https://osf.io/",
            # same author and year, similar title
            "Silk, J. B. (2002). Using the 'F-word' in primatology. Behaviour, 139, 421-446.",
            # not in the citation manager
            "World Health Organization. (2021). Suicide worldwide in 2019. WHO.",
            "Bernstein, E. M., & Putnam, F. W. (1986). Development, reliability, and validity of a "
            "dissociation scale. Journal of Nervous and Mental Disease, 174, 727-735.",
            "Silk, J. B. (2002). The form and function of reconciliation in primates. "
            "Annual Review of Anthropology, 31, 21-44.",
            "Nosek, B. A. (2015). Promoting an open research culture. Science, 348, 1422-1425. "
            "https://osf.io/abc",
        ]
    )
    assert d._docx_ref_known(typed, known) == [
        True,
        True,
        True,
        True,
        False,
        False,
        False,
        False,
    ]


def test_read_docx_citation_manager_and_unmarked_reference_list_lists_each_once(
    tmp_path: Path,
) -> None:
    def zot(family: str, title: str, year: int) -> str:
        return (
            'ADDIN ZOTERO_ITEM CSL_CITATION {"citationItems":[{"itemData":'
            f'{{"type":"article-journal","title":"{title}",'
            f'"author":[{{"family":"{family}","given":"A"}}],'
            f'"issued":{{"date-parts":[[{year}]]}}}}]}}'
        )

    def field(family: str, title: str, year: int) -> str:
        return (
            '<w:r><w:fldChar w:fldCharType="begin"/></w:r>'
            f'<w:r><w:instrText xml:space="preserve">{zot(family, title, year)}</w:instrText></w:r>'
            '<w:r><w:fldChar w:fldCharType="separate"/></w:r>'
            f"<w:r><w:t>({family}, {year})</w:t></w:r>"
            '<w:r><w:fldChar w:fldCharType="end"/></w:r>'
        )

    def p_(*runs: str, style: str | None = None) -> str:
        ppr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
        return f"<w:p>{ppr}{''.join(runs)}</w:p>"

    def t_(text: str) -> str:
        return f'<w:r><w:t xml:space="preserve">{text}</w:t></w:r>'

    out = _synthetic_docx(
        tmp_path,
        "".join(
            [
                p_(t_("A Manuscript"), style="Title"),
                p_(t_("Introduction"), style="Heading1"),
                p_(
                    t_("Interference arises "),
                    field("Long", "A familiar-size Stroop effect", 2017),
                    t_(" and more "),
                    field("Silk", "Using the F-word in primatology", 2002),
                    t_("."),
                ),
                p_(t_("References"), style="Heading1"),
                # typed by hand (or a Mendeley Cite list, which no field marks): two
                # entries the manager has, one it does not
                p_(t_("Long, A. (2017). A familiar-size Stroop effect. Cognition, 168, 234-242.")),
                p_(
                    t_(
                        "Nosek, B. A. (2015). Promoting an open research culture. Science, 348, 1422-1425."
                    )
                ),
                p_(
                    t_("Silk, A. (2002). Using the F-word in primatology. Behaviour, 139, 421-446.")
                ),
            ]
        ),
    )
    paper = d._docx_to_bibr12(out)
    assert len(paper.bib) == 3
    assert set(paper.bib["title"]) == {
        "A familiar-size Stroop effect",
        "Using the F-word in primatology",
        "Promoting an open research culture",
    }
    assert int((paper.xref["xref_type"] == "bib").sum()) == 2


# -- #834: trailing content after the reference list stays in the paper --------------


def test_blk_reference_list_end_stops_at_last_reference() -> None:
    assert _blk_is_reference_entry(
        [
            "Long, B. (2017). A title. Cognition, 168, 234-242.",
            "Smith, J. (n.d.). A page.",
            "Doe, J. (in press). Title.",
            "A report. https://doi.org/10.1234/abc",
            "Table 1. Descriptive statistics for 2010 to 2020",
            "Figure 2: Ratings across Terwee et al. (2007) criteria.",
            "Appendix A: Call for research proposals for 2025",
            "Note. M = mean.",
            "Competing interests The authors declare none.",
        ]
    ) == [True, True, True, True, False, False, False, False, False]

    refs = [
        "Long, B. (2017). A title. Cognition, 168, 234-242.",
        "Silk, J. B. (2002). Another. Behaviour, 139, 421-446.",
    ]
    assert (
        _blk_reference_list_end([*refs, "Table 1", "Descriptive Statistics", "Note. M = mean."])
        == 2
    )
    assert _blk_reference_list_end(["Table 1", "Note. M = mean."]) == 0

    # a reference without a year (software, a web page) right after the list:
    # its parts are separated by full stops, or it has a part in brackets
    numbered = [
        "16. Smith J. A title. Journal. 2020;1:1-2.",
        "17. Doe J. Another. Journal. 2021;2:3-4.",
        "18. Chang W, et al. shiny: Web Application Framework for R. R package documentation. "
        "Available from: https://x.org/",
        "19. DHIS2. DHIS2 documentation. Oslo: University of Oslo.",
        "Table 1. Characteristics",
    ]
    assert _blk_reference_list_end(numbered) == 4
    assert (
        _blk_reference_list_end([*refs, "OSF. Accessed March 14. https://osf.io/", "Table 1"]) == 3
    )
    assert (
        _blk_reference_list_end(
            [
                *refs,
                "the International Classification of Functioning (ICF): Exposure draft. "
                "World Health Organization.",
                "Figure 1",
            ]
        )
        == 3
    )

    # prose, a note and a statement are not references, even with brackets
    assert _blk_reference_shaped(
        [
            "Texts were translated with the help of ChatGPT (GPT-5 and GPT4) to ensure consistency.",
            "Note. BMI = Body Mass Index; DSD = Differences in Sex Development.",
            "Competing interests The authors declare none.",
        ]
    ) == [False, False, False]

    # a web address further down does not stretch the list
    assert (
        _blk_reference_list_end([*refs, "Contact: the authors", "https://sites.google.com/view/x"])
        == 2
    )


def test_jats_from_blocks_and_docx_reference_blocks_keep_trailing_content() -> None:
    blocks = [
        _blk_h("Introduction", 1),
        _blk_p("Text."),
        _blk_h("References", 1),
        _blk_p("Long, B. (2017). A title. Cognition, 168, 234-242."),
        _blk_p("Silk, J. B. (2002). Another. Behaviour, 139, 421-446."),
        _blk_p("Table 1. Participant characteristics (N = 43)."),
        _blk_p("Figure 1. The design of the study."),
    ]
    jats = _jats_from_blocks(blocks)
    x = etree.fromstring(jats.encode("utf-8"))
    assert len(x.xpath("//ref-list/ref")) == 2
    body_text = "".join(x.xpath("//body//text()"))
    assert "Table 1. Participant characteristics" in body_text
    # 0-based indices 3 and 4 (R's 4:5)
    assert d._docx_reference_blocks(blocks) == [3, 4]

    # with a citation manager's references and nothing under the heading that
    # looks like a reference, nothing there is taken for a reference
    no_refs = [blocks[0], blocks[1], blocks[2], blocks[5], blocks[6]]
    jats2 = _jats_from_blocks(no_refs, {"extra_refs": ['<ref id="r1"><element-citation/></ref>']})
    x2 = etree.fromstring(jats2.encode("utf-8"))
    assert len(x2.xpath("//ref-list/ref")) == 1
    body_text2 = "".join(x2.xpath("//body//text()"))
    assert "Figure 1. The design" in body_text2
