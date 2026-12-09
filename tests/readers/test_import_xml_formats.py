"""Port of metacheck's tests/testthat/test-import-xml-formats.R: the readers for XML formats
other than JATS, Elsevier and Wiley; each test writes a small made-up file in the format."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

import metacheck as mc
from metacheck.io.formats import read_xml_fulltext, xml_format
from metacheck.papers.validate import paper_validate

pytestmark = pytest.mark.filterwarnings("ignore")

BODY = " ".join(["The participants completed the task, t(38) = 2.50, p = .017."] * 3)


def write(tmp_path: Path, txt: str | bytes, name: str = "case.xml") -> Path:
    f = tmp_path / name
    if isinstance(txt, bytes):
        f.write_bytes(txt)
    else:
        f.write_text(txt + "\n", encoding="utf-8")
    return f


def one(df: pd.DataFrame, name: str, i: int = 0) -> object:
    v = df[name].iloc[i]
    return None if not isinstance(v, list) and pd.isna(v) else v


def col(df: pd.DataFrame, name: str) -> list[object]:
    return [None if not isinstance(v, list) and pd.isna(v) else v for v in df[name].tolist()]


@pytest.mark.parametrize(
    ("txt", "fmt"),
    [
        (
            '<!DOCTYPE article PUBLIC "-//OASIS//DTD DocBook XML V4.1.2//EN" "x.dtd"><article/>',
            "docbook",
        ),
        ('<article xmlns="http://pkp.sfu.ca"><id/></article>', "ojs"),
        ("<book-part-wrapper><book-meta/></book-part-wrapper>", "bits"),
        ('<doc sps="1.6"><doctitle>x</doctitle></doc>', "scielo_sps"),
        ("<TaggedPDF-doc><P>x</P></TaggedPDF-doc>", "taggedpdf"),
        ('<pkg:package xmlns:pkg="http://schemas.microsoft.com/office/2006/xmlPackage"/>', "word"),
        (
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body/></w:document>',
            "word",
        ),
        (
            '<office:document xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"/>',
            "odf",
        ),
        ("<ArticleSet><Article/></ArticleSet>", "pubmed"),
        ("<PubmedArticleSet><PubmedArticle/></PubmedArticleSet>", "pubmed"),
        ('<doi_batch xmlns="http://www.crossref.org/schema/4.4.2"/>', "crossref"),
        ('<pdf2xml producer="poppler"><page/></pdf2xml>', "pdf2xml"),
        ("<h1>404 Not Found</h1>", "html"),
        ("<Error><Code>AccessDenied</Code></Error>", "error_response"),
        ('<br /> <b>Notice</b>: x <?xml version="1.0"?><article/>', "junk_prefix"),
        ("<revista><titulo>x</titulo></revista>", "unknown"),
        (
            '<records schema="http://doaj.org/static/doaj/doajArticles.xsd"><record/></records>',
            "doaj",
        ),
        ("<xml><records><record><ref-type>17</ref-type></record></records></xml>", "endnote"),
        ("<XML><ISCJOURNAL/></XML>", "isc"),
        ("<document><page><par><line>x</line></par></page></document>", "ocr_lines"),
        ("<root><segment>x</segment></root>", "segments"),
        ("<Aps><Page/></Aps>", "aps"),
        ('<Workbook xmlns="urn:schemas-microsoft-com:office:spreadsheet"/>', "spreadsheet"),
    ],
)
def test_xml_format(tmp_path: Path, txt: str, fmt: str) -> None:
    assert xml_format(write(tmp_path, txt))["format"] == fmt


def test_xml_format_not_xml(tmp_path: Path) -> None:
    png = write(tmp_path, bytes([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A]), "png.xml")
    assert xml_format(png)["format"] == "not_xml"
    with pytest.raises(Exception, match="not an XML file: a png"):
        read_xml_fulltext(png)
    pdf = write(tmp_path, "%PDF-1.5", "pdf.xml")
    assert xml_format(pdf)["format"] == "pdf"


@pytest.mark.parametrize(
    ("txt", "what"),
    [
        ("<h1>404 Not Found</h1>", "error page"),
        (
            "<Error><Code>AccessDenied</Code><Message>Access denied.</Message></Error>",
            "error message from a server",
        ),
        (
            "<library><book><title>1984</title><author>George Orwell</author></book></library>",
            "holds no article text",
        ),
    ],
)
def test_files_that_are_no_article(tmp_path: Path, txt: str, what: str) -> None:
    with pytest.raises(Exception, match=what):
        read_xml_fulltext(write(tmp_path, txt))


def test_text_before_the_declaration(tmp_path: Path) -> None:
    f = write(
        tmp_path,
        "<br /> <b>Notice</b>: Undefined index in x.php<br />\n"
        '<?xml version="1.0"?><article><front><article-meta><title-group>'
        "<article-title>A JATS article</article-title></title-group></article-meta></front>"
        f"<body><p>{BODY}</p></body></article>",
        "notice.xml",
    )
    p = mc.read(f)
    assert one(p.info, "title") == "A JATS article"
    assert one(p.info, "file_name") == "notice.xml"
    assert {"t", "p"} <= set(p.eq["lhs"])


def test_docbook(tmp_path: Path) -> None:
    p = mc.read(
        write(
            tmp_path,
            '<!DOCTYPE article PUBLIC "-//OASIS//DTD DocBook XML V4.5//EN" "x.dtd"><article>'
            "<articleinfo><title>A DocBook article</title><author><firstname>Ada</firstname>"
            "<surname>Byron</surname></author><abstract><para>We test DocBook.</para></abstract>"
            "<keywordset><keyword>DocBook</keyword></keywordset></articleinfo>"
            f"<sect1><title>Method</title><para>{BODY}"
            "<footnote><para>A note.</para></footnote></para>"
            "<itemizedlist><listitem><para>First point.</para></listitem></itemizedlist>"
            '<sect2><title>Data</title><para>The data are at <ulink url="https://osf.io/abcde">OSF</ulink>.</para></sect2></sect1>'
            "<bibliography><bibliomixed>Smith, A. (2020). A study. Test Journal, 3, 1-10. "
            "https://doi.org/10.1234/tj.2020.1</bibliomixed></bibliography>"
            "</article>",
        )
    )
    assert paper_validate(p)
    assert one(p.info, "title") == "A DocBook article"
    assert col(p.author, "family") == ["Byron"]
    assert one(p.info, "abstract") == "We test DocBook."
    assert {"Method", "Data"} <= set(col(p.section, "header"))
    assert "First point." in set(p.text["text"])
    assert "https://osf.io/abcde" in set(p.url["href"])
    assert len(p.footnote) == 1
    assert col(p.bib, "doi") == ["10.1234/tj.2020.1"]
    assert p.extraction["producer"]["name"] == "docbook"


def test_word_xml(tmp_path: Path) -> None:
    w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    p = mc.read(
        write(
            tmp_path,
            '<pkg:package xmlns:pkg="http://schemas.microsoft.com/office/2006/xmlPackage">'
            '<pkg:part pkg:name="/word/document.xml"><pkg:xmlData>'
            f"<w:document {w} "
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><w:body>'
            '<w:p><w:pPr><w:pStyle w:val="Title"/></w:pPr><w:r><w:t>A Word article</w:t></w:r></w:p>'
            '<w:p><w:pPr><w:pStyle w:val="Ttulo1"/></w:pPr><w:r><w:t>Methods</w:t></w:r></w:p>'
            f'<w:p><w:r><w:t xml:space="preserve">{BODY} </w:t></w:r>'
            "<w:r><w:rPr><w:i/></w:rPr><w:t>Rana</w:t></w:r>"
            '<w:hyperlink r:id="rId5"><w:r><w:t>OSF</w:t></w:r></w:hyperlink></w:p>'
            '<w:p><w:pPr><w:numPr><w:ilvl w:val="0"/></w:numPr></w:pPr><w:r><w:t>First point.</w:t></w:r></w:p>'
            "<w:tbl><w:tr><w:tc><w:p><w:r><w:t>M</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>SD</w:t></w:r></w:p>"
            "</w:tc></w:tr></w:tbl>"
            "</w:body></w:document></pkg:xmlData></pkg:part>"
            f'<pkg:part pkg:name="/word/styles.xml"><pkg:xmlData><w:styles {w}>'
            '<w:style w:styleId="Ttulo1"><w:name w:val="heading 1"/></w:style></w:styles></pkg:xmlData></pkg:part>'
            '<pkg:part pkg:name="/word/_rels/document.xml.rels"><pkg:xmlData>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId5" Target="https://osf.io/abcde"/></Relationships></pkg:xmlData></pkg:part>'
            "</pkg:package>",
        )
    )
    assert paper_validate(p)
    assert one(p.info, "title") == "A Word article"
    assert "Methods" in set(col(p.section, "header"))
    assert {"t", "p"} <= set(p.eq["lhs"])
    assert "https://osf.io/abcde" in set(p.url["href"])
    assert "First point." in set(p.text["text"])
    assert len(p.table) == 1
    assert p.extraction["producer"]["name"] == "word"


def test_opendocument(tmp_path: Path) -> None:
    p = mc.read(
        write(
            tmp_path,
            '<office:document xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
            'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
            'xmlns:xlink="http://www.w3.org/1999/xlink"><office:body><office:text>'
            '<text:h text:outline-level="1">An OpenDocument article</text:h>'
            '<text:h text:outline-level="2">Results</text:h>'
            f'<text:p>{BODY} See <text:a xlink:href="https://osf.io/abcde">OSF</text:a>.'
            "<text:note><text:note-citation>1</text:note-citation><text:note-body><text:p>A note.</text:p>"
            "</text:note-body></text:note></text:p>"
            "</office:text></office:body></office:document>",
        )
    )
    assert paper_validate(p)
    assert one(p.info, "title") == "An OpenDocument article"
    assert "Results" in set(col(p.section, "header"))
    assert "https://osf.io/abcde" in set(p.url["href"])
    assert len(p.footnote) == 1


def test_web_page_with_citation_meta_tags(tmp_path: Path) -> None:
    p = mc.read(
        write(
            tmp_path,
            '<html><head><title>Page</title><meta name="citation_title" content="A web article"/>'
            '<meta name="citation_author" content="Byron, Ada"/><meta name="citation_doi" content="10.1234/web.1"/>'
            '<meta name="citation_reference" content="Smith, A. (2020). A study. https://doi.org/10.1234/tj.2020.1"/>'
            f"</head><body><nav>Menu</nav><h2>Results</h2><p>{BODY}</p>"
            "<h2>References</h2><p>Smith 2020</p></body></html>",
            "page.xml",
        )
    )
    assert paper_validate(p)
    assert one(p.info, "title") == "A web article"
    assert one(p.info, "doi") == "10.1234/web.1"
    assert col(p.author, "family") == ["Byron"]
    assert not p.text["text"].str.contains("Menu").any()
    assert col(p.bib, "doi") == ["10.1234/tj.2020.1"]


def test_acrobat_tagged_pdf(tmp_path: Path) -> None:
    p = mc.read(
        write(
            tmp_path,
            "<TaggedPDF-doc><Part><H1>A tagged PDF article</H1><Sect><H2>RESUMEN</H2>"
            f"<P>Probamos el formato.</P></Sect><Sect><H2>Method</H2><P>{BODY}</P>"
            "<L><LI><Lbl>1</Lbl><LBody>First point.</LBody></LI></L></Sect>"
            "<Sect><H2>Referencias</H2><P>Smith, A. (2020). A study. https://doi.org/10.1234/tj.2020.1</P></Sect>"
            "</Part></TaggedPDF-doc>",
        )
    )
    assert paper_validate(p)
    assert one(p.info, "title") == "A tagged PDF article"
    assert one(p.info, "abstract") == "Probamos el formato."
    assert col(p.bib, "doi") == ["10.1234/tj.2020.1"]
    assert "First point." in set(p.text["text"])


def test_pubmed_and_crossref_records(tmp_path: Path) -> None:
    p = mc.read(
        write(
            tmp_path,
            "<ArticleSet><Article><Journal><JournalTitle>Test Journal</JournalTitle><Volume>2</Volume>"
            "<PubDate><Year>2024</Year><Month>06</Month></PubDate></Journal>"
            '<ArticleTitle>A PubMed record</ArticleTitle><ELocationID EIdType="doi">10.1234/pm.1</ELocationID>'
            "<AuthorList><Author><FirstName>Ada</FirstName><LastName>Byron</LastName>"
            "<Affiliation>Test University</Affiliation></Author></AuthorList>"
            f"<Abstract>{BODY}</Abstract></Article></ArticleSet>",
        )
    )
    assert one(p.info, "title") == "A PubMed record"
    assert one(p.info, "doi") == "10.1234/pm.1"
    assert one(p.info, "journal") == "Test Journal"
    assert col(p.affiliation, "text") == ["Test University"]
    assert "t(38) = 2.50" in one(p.info, "abstract")
    with pytest.warns(UserWarning, match="holds 2 articles"):
        mc.read(
            write(
                tmp_path,
                "<ArticleSet><Article><ArticleTitle>One</ArticleTitle></Article>"
                "<Article><ArticleTitle>Two</ArticleTitle></Article></ArticleSet>",
                "two.xml",
            )
        )

    # PubMed's own record (efetch): the journal's name is <Title> (E-2)
    p = mc.read(
        write(
            tmp_path,
            '<?xml version="1.0" ?><!DOCTYPE PubmedArticleSet PUBLIC "-//NLM//DTD PubMedArticle, 1st January 2025//EN" '
            '"https://dtd.nlm.nih.gov/ncbi/pubmed/out/pubmed_250101.dtd"><PubmedArticleSet><PubmedArticle>'
            '<MedlineCitation Status="MEDLINE" Owner="NLM"><PMID Version="1">25837523</PMID>'
            '<Article PubModel="Electronic-eCollection"><Journal><ISSN IssnType="Electronic">1932-6203</ISSN>'
            '<JournalIssue CitedMedium="Internet"><Volume>10</Volume><Issue>4</Issue>'
            "<PubDate><Year>2015</Year><Month>Apr</Month><Day>2</Day></PubDate></JournalIssue>"
            "<Title>PloS one</Title><ISOAbbreviation>PLoS One</ISOAbbreviation></Journal>"
            "<ArticleTitle>Sample size planning in psychological research.</ArticleTitle>"
            "<Pagination><StartPage>e0123456</StartPage><MedlinePgn>e0123456</MedlinePgn></Pagination>"
            '<Abstract><AbstractText Label="BACKGROUND" NlmCategory="BACKGROUND">Many studies are underpowered.'
            '</AbstractText><AbstractText Label="METHODS" NlmCategory="METHODS">We surveyed 100 articles.'
            "</AbstractText></Abstract>"
            '<AuthorList CompleteYN="Y"><Author ValidYN="Y"><LastName>Doe</LastName><ForeName>Jane</ForeName>'
            "<Initials>J</Initials><AffiliationInfo><Affiliation>University of Example, Eindhoven, The Netherlands."
            "</Affiliation></AffiliationInfo></Author>"
            '<Author ValidYN="Y"><LastName>Roe</LastName><ForeName>Richard</ForeName><Initials>R</Initials></Author>'
            "</AuthorList><Language>eng</Language></Article>"
            '<KeywordList Owner="NOTNLM"><Keyword MajorTopicYN="N">power</Keyword></KeywordList></MedlineCitation>'
            '<PubmedData><ArticleIdList><ArticleId IdType="pubmed">25837523</ArticleId>'
            '<ArticleId IdType="pmc">PMC4383902</ArticleId>'
            '<ArticleId IdType="doi">10.1371/journal.pone.0123456</ArticleId></ArticleIdList>'
            "<ReferenceList><Reference><Citation>Smith A. A study. J Test. 2020. doi: 10.1234/tj.2020.1</Citation>"
            "</Reference></ReferenceList></PubmedData></PubmedArticle></PubmedArticleSet>",
            "efetch.xml",
        )
    )
    assert paper_validate(p)
    assert p.extraction["producer"]["name"] == "pubmed"
    assert one(p.info, "title") == "Sample size planning in psychological research."
    assert one(p.info, "journal") == "PloS one"
    assert col(p.author, "family") == ["Doe", "Roe"]
    assert col(p.author, "given") == ["Jane", "Richard"]
    assert col(p.affiliation, "text") == ["University of Example, Eindhoven, The Netherlands."]
    assert one(p.info, "doi") == "10.1371/journal.pone.0123456"
    assert one(p.info, "pmid") == "25837523"
    assert one(p.info, "pmcid") == "PMC4383902"
    assert one(p.info, "published") == "2015"
    assert one(p.info, "published_date") == "2015-04-02"
    assert [one(p.info, c) for c in ("volume", "issue", "first_page")] == ["10", "4", "e0123456"]
    assert (
        one(p.info, "abstract")
        == "BACKGROUND: Many studies are underpowered. METHODS: We surveyed 100 articles."
    )
    assert list(one(p.info, "keywords")) == ["power"]
    assert col(p.bib, "doi") == ["10.1234/tj.2020.1"]

    p = mc.read(
        write(
            tmp_path,
            '<doi_batch xmlns="http://www.crossref.org/schema/4.4.2" xmlns:jats="http://www.ncbi.nlm.nih.gov/JATS1">'
            "<body><journal><journal_metadata><full_title>Test Journal</full_title></journal_metadata>"
            "<journal_article><titles><title>A Crossref record</title></titles>"
            '<contributors><person_name contributor_role="author"><given_name>Ada</given_name>'
            "<surname>Byron</surname></person_name></contributors>"
            f"<jats:abstract><jats:p>{BODY}</jats:p></jats:abstract>"
            "<doi_data><doi>10.1234/cr.1</doi></doi_data>"
            "<citation_list><citation><unstructured_citation>Smith, A. (2020). A study. "
            "https://doi.org/10.1234/tj.2020.1</unstructured_citation></citation></citation_list>"
            "</journal_article></journal></body></doi_batch>",
            "crossref.xml",
        )
    )
    assert paper_validate(p)
    assert one(p.info, "title") == "A Crossref record"
    assert one(p.info, "doi") == "10.1234/cr.1"
    assert col(p.author, "family") == ["Byron"]
    assert col(p.bib, "doi") == ["10.1234/tj.2020.1"]


def test_ojs_export_without_a_file(tmp_path: Path) -> None:
    p = mc.read(
        write(
            tmp_path,
            '<article xmlns="http://pkp.sfu.ca" locale="en_US"><publication locale="en_US">'
            '<id type="doi">10.1234/ojs.1</id><title locale="en_US">An OJS article</title>'
            f'<abstract locale="en_US">&lt;p&gt;{BODY}&lt;/p&gt;</abstract>'
            "<keywords><keyword>OJS</keyword></keywords>"
            "<authors><author><givenname>Ada</givenname><familyname>Byron</familyname>"
            "<affiliation>Test University</affiliation></author></authors></publication></article>",
        )
    )
    assert paper_validate(p)
    assert one(p.info, "title") == "An OJS article"
    assert one(p.info, "doi") == "10.1234/ojs.1"
    assert list(one(p.info, "keywords")) == ["OJS"]
    assert one(p.info, "abstract").startswith("The participants")


def test_pdf2xml_lines_join_into_paragraphs(tmp_path: Path) -> None:
    p = mc.read(
        write(
            tmp_path,
            '<pdf2xml producer="poppler"><page number="1">'
            '<fontspec id="0" size="20"/><fontspec id="1" size="10"/>'
            '<text top="100" left="50" width="300" height="20" font="0">A poppler article</text>'
            '<text top="150" left="50" width="300" height="10" font="1">The participants com-</text>'
            '<text top="162" left="50" width="300" height="10" font="1">pleted the task, t(38) = 2.50,</text>'
            '<text top="174" left="50" width="300" height="10" font="1">p = .017, as expected.</text>'
            "</page></pdf2xml>",
        )
    )
    assert one(p.info, "title") == "A poppler article"
    assert "The participants completed the task, t(38) = 2.50, p = .017, as expected." in set(
        p.text["text"]
    )


def test_journal_own_format(tmp_path: Path) -> None:
    p = mc.read(
        write(
            tmp_path,
            "<revista><revista>Revista de Pruebas</revista><titulo>Un artículo de prueba</titulo>"
            "<autor>Ada Byron, Ben Berg</autor><doi>https://doi.org/10.1234/own.1</doi>"
            "<resumen>Resumen: Probamos el formato propio de una revista con suficiente texto.</resumen>"
            f"<texto>{BODY}</texto><texto>{BODY}</texto><texto>{BODY}</texto>"
            "<referencias>Smith, A. (2020). A study. https://doi.org/10.1234/tj.2020.1</referencias></revista>",
        )
    )
    assert paper_validate(p)
    assert one(p.info, "title") == "Un artículo de prueba"
    assert col(p.author, "family") == ["Byron", "Berg"]
    assert one(p.info, "doi") == "10.1234/own.1"
    assert one(p.info, "abstract").startswith("Probamos")
    assert col(p.bib, "doi") == ["10.1234/tj.2020.1"]
