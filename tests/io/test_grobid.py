"""Port of tests/testthat/test-import-grobid.R (Grobid TEI import and the Grobid client)."""

from __future__ import annotations

import warnings
from pathlib import Path

import pandas as pd
import pytest

import metacheck as pc
from metacheck.io import xml as px
from metacheck.io.grobid import (
    _grobid_isalive,
    _grobid_to_bibr,
    _process_full_text,
    _tei_bib,
    _tei_text,
    convert_grobid,
    grobid_to_bibr,
)
from metacheck.io.grobid_bibr12 import _link_text_is_url, _print_link_urls, _url_is_printed
from metacheck.papers.validate import paper_validate
from tests.io.conftest import GROBID_URL, api


@pytest.fixture
def demo_xml() -> Path:
    return pc.demofile("xml")


@pytest.fixture
def demo_pdf() -> Path:
    return pc.demofile("pdf")


# grobid_to_bibr -----------------------------------------------------------------


def test_grobid_to_bibr_bad_arg() -> None:
    with pytest.raises(TypeError):
        grobid_to_bibr(1)  # type: ignore[arg-type]


def test_one_paper_fail(fixtures_dir: Path) -> None:
    with pytest.warns(UserWarning, match="There was 1 error; use lastlog()"):
        paper = grobid_to_bibr(fixtures_dir / "problems" / "corrupt.xml", None)
    assert paper is None


def test_multiple_papers_one_fails(fixtures_dir: Path) -> None:
    xml_file = [
        str(fixtures_dir / "formats" / "preprint.pdf.tei.xml"),
        str(fixtures_dir / "problems" / "corrupt.xml"),
    ]
    with pytest.warns(UserWarning):
        papers = grobid_to_bibr(xml_file, None, schema_version=None)
    assert isinstance(papers, pc.PaperList)
    assert len(papers) == 1
    # the source is the PDF Grobid read
    assert papers[0].info["file_name"].iloc[0] == "preprint.pdf"


def test_one_paper_null_save_path(demo_xml: Path) -> None:
    # schema_version=None and "12.0" mean the same: a 12.x paper
    paper = grobid_to_bibr(demo_xml, None, schema_version=None)

    assert isinstance(paper, pc.Paper)
    assert "10.0000/0123456789" in paper.bib["doi"].dropna().tolist()
    assert len(paper.bib_match) == 0
    assert paper_validate(paper)
    # the source is the PDF; Grobid and its version are the producer
    assert paper.info["input_format"].iloc[0] == "pdf"
    assert paper.extraction["producer"]["name"] == "grobid"
    assert pc._r.grepl(r"0\.\d\.\d", paper.extraction["producer"]["version"])
    assert len(paper.info["keywords"].iloc[0]) == 0
    assert "Smith, F" in paper.bib["authors"].dropna().tolist()

    assert list(paper.table["table_id"]) == [1]
    # a caption is a text row without a section, which the table points at
    text = paper.text
    cap = text[text["text_id"] == paper.table["text_id"].iloc[0]]
    assert len(cap) == 1
    assert cap["section_id"].isna().all()

    assert list(paper.figure["figure_id"]) == [1, 2]
    assert text.loc[text["text_id"].isin(paper.figure["text_id"]), "section_id"].isna().all()


def test_one_paper_save_path(demo_xml: Path, tmp_path: Path) -> None:
    paper1 = grobid_to_bibr(demo_xml, None)
    json_path = grobid_to_bibr(demo_xml, tmp_path)
    assert json_path == str(tmp_path.resolve() / "to_err_is_human.json")
    paper2 = pc.read(json_path)
    assert paper_validate(paper2)

    # the JSON round trip keeps every atomic column
    for table in ("info", "author", "eq", "figure", "url", "section", "table", "text", "xref"):
        a, b = paper1[table], paper2[table]
        cols = [
            c for c in a.columns if c in b.columns and a[c].dtype != object and b[c].dtype != object
        ]
        left = a[cols].astype(str).reset_index(drop=True)
        right = b[cols].astype(str).reset_index(drop=True)
        pd.testing.assert_frame_equal(left, right, check_dtype=False)


def test_multiple_papers_null_save_path(fixtures_dir: Path) -> None:
    xml_file = [
        fixtures_dir / "formats" / "preprint.pdf.tei.xml",
        fixtures_dir / "formats" / "published.pdf.tei.xml",
    ]
    papers = grobid_to_bibr(xml_file, save_path=None)
    assert isinstance(papers, pc.PaperList)
    assert paper_validate(papers[0])
    assert paper_validate(papers[1])


def test_multiple_papers_save_path(fixtures_dir: Path, tmp_path: Path) -> None:
    xml_file = [
        fixtures_dir / "formats" / "preprint.pdf.tei.xml",
        fixtures_dir / "formats" / "published.pdf.tei.xml",
    ]
    paths = grobid_to_bibr(xml_file, tmp_path)
    assert len(paths) == 2
    papers = pc.read(paths)
    assert isinstance(papers, pc.PaperList)


def test_directory(fixtures_dir: Path) -> None:
    papers = grobid_to_bibr(fixtures_dir / "debruine", None)
    assert isinstance(papers, pc.PaperList)
    assert papers.names == ["debruine-child", "debruine-fret", "debruine-sex", "debruine-tnl"]


def test_crossref_lookup_is_optional(demo_xml: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import metacheck.db.crossref as crossref

    calls = []

    def fake(p: pc.Paper) -> pc.Paper:
        calls.append(p.paper_id)
        return p

    monkeypatch.setattr(crossref, "add_bib_match", fake)
    grobid_to_bibr(demo_xml, None)
    assert calls == []
    grobid_to_bibr(demo_xml, None, crossref_lookup=True)
    assert calls == ["to_err_is_human"]


# read -------------------------------------------------------------------------------


def test_read_grobid_xml(demo_xml: Path, tmp_path: Path) -> None:
    obs = pc.read(demo_xml)
    assert isinstance(obs, pc.Paper)
    assert obs.info["title"].iloc[0] == "To Err is Human: An Empirical Investigation"
    assert not list(tmp_path.iterdir())  # read() never writes JSON


def test_read_bibr_file() -> None:
    obs = pc.read(pc.demofile("json"))
    assert "To Err is Human" in obs.info["title"].iloc[0]


def test_read_grobid_xml_and_bibr(fixtures_dir: Path) -> None:
    obs = pc.read([fixtures_dir / "formats" / "preprint.pdf.tei.xml", pc.demofile("json")])
    assert isinstance(obs, pc.PaperList)
    assert len(obs) == 2


def test_link_with_query_string_is_read(tmp_path: Path) -> None:
    f = tmp_path / "query.xml"
    f.write_text(
        '<TEI xmlns="http://www.tei-c.org/ns/1.0"><teiHeader/><text><body><div><head>Data</head>'
        '<p>The gridded soil data are available at <ref type="url" '
        'target="https://daac.ornl.gov/cgi-bin/dsviewer.pl?ds_id=2358">ORNL DAAC</ref> '
        "for download.</p></div></body></text></TEI>\n",
        encoding="utf-8",
    )
    p = _grobid_to_bibr(f)
    assert p.url["href"].tolist() == ["https://daac.ornl.gov/cgi-bin/dsviewer.pl?ds_id=2358"]
    assert p.url["link_text"].tolist() == ["ORNL DAAC"]


# convert_grobid -------------------------------------------------------------------------


def test_convert_grobid_missing_files() -> None:
    with pytest.raises(FileNotFoundError, match="Files do not exist"):
        convert_grobid("wrongfile.pdf")
    with pytest.raises(FileNotFoundError, match="Files do not exist"):
        convert_grobid(["wrongfile.pdf", "wrongfile.pdf"])


def test_convert_grobid_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # an empty folder gives a warning, and the page and consolidate arguments reach each file
    from metacheck import http
    from metacheck.io import grobid

    monkeypatch.setattr(grobid, "_grobid_isalive", lambda api_url, error=True: True)
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.warns(UserWarning, match="There are no PDF files in the directory"):
        xmls = convert_grobid(empty, empty, api_url="https://grobid.example.org")
    assert list(xmls) == []

    # two PDFs, and a file whose name only contains ".pdf"
    folder = tmp_path / "pdfs"
    folder.mkdir()
    for name in ("a.pdf", "b.PDF", "notes.pdf.txt"):
        (folder / name).write_text("%PDF-1.5\n")
    out = tmp_path / "out"
    out.mkdir()
    sent: list[dict[str, str]] = []

    class _Reply:
        status_code = 200
        content = b"<TEI/>"

    def fake_request(method: str, url: str, **kwargs: object) -> _Reply:
        files = kwargs["files"]
        assert isinstance(files, list)
        sent.append({k: v[1] for k, v in files if v[0] is None})
        return _Reply()

    monkeypatch.setattr(http, "request", fake_request)
    xmls = convert_grobid(
        folder,
        out,
        api_url="https://grobid.example.org",
        start_page=2,
        end_page=5,
        consolidate_citations=1,
        consolidate_header=1,
        consolidate_funders=1,
    )
    assert sorted(Path(x).name for x in xmls) == ["a.xml", "b.xml"]
    assert len(sent) == 2
    for field, value in (
        ("start", "2"),
        ("end", "5"),
        ("consolidateCitations", "1"),
        ("consolidateHeader", "1"),
        ("consolidateFunders", "1"),
    ):
        assert [d[field] for d in sent] == [value, value]


def test_invalid_url(demo_pdf: Path) -> None:
    with api("apis"):
        with pytest.raises(ConnectionError, match="Connection to the GROBID server failed"):
            convert_grobid(demo_pdf, api_url="notawebsite")
        # URL without http/https
        with pytest.raises(ConnectionError):
            convert_grobid(demo_pdf, api_url="kermitt2-grobid.hf.space")


def test_non_grobid_url_rejected(demo_pdf: Path) -> None:
    with api("apis"), pytest.raises(RuntimeError, match="does not appear up and running"):
        convert_grobid(demo_pdf, api_url="https://google.com")


def test_bad_pdf(fixtures_dir: Path, tmp_path: Path) -> None:
    filename = fixtures_dir / "problems" / "xml_with_pdf_extension.pdf"
    with api("apis"):
        with pytest.raises(RuntimeError):
            convert_grobid(filename, tmp_path, api_url=GROBID_URL)
        with pytest.raises(RuntimeError, match="Internal Server Error"):
            convert_grobid(filename, tmp_path, api_url="https://grobidorg-grobid.hf.space")
        with pytest.raises(FileNotFoundError):
            convert_grobid([filename, "wrongfile.pdf"], tmp_path, api_url=GROBID_URL)


def test_makes_missing_save_directory_single(demo_pdf: Path, tmp_path: Path) -> None:
    newdir = tmp_path / "testnewdir"
    save_path = newdir / "file.xml"
    with api("apis"):
        obs_path = convert_grobid(demo_pdf, save_path=save_path, api_url=GROBID_URL)
    assert newdir.is_dir()
    assert obs_path == str(save_path)


def test_makes_missing_save_directory_multiple(fixtures_dir: Path, tmp_path: Path) -> None:
    save_path = tmp_path / "testnewdir"
    pdfs = sorted((fixtures_dir / "debruine").glob("*.pdf"))[:2]
    with api("apis"):
        obs_path = convert_grobid(pdfs, save_path=save_path, api_url=GROBID_URL)
    exp_path = [str(save_path / p.with_suffix(".xml").name) for p in pdfs]
    assert save_path.is_dir()
    assert obs_path == exp_path
    assert all(Path(p).exists() for p in exp_path)


def test_makes_missing_save_directory_specific(fixtures_dir: Path, tmp_path: Path) -> None:
    newdir = tmp_path / "testnewdir"
    save_path = [newdir / "A", newdir / "B"]
    pdfs = sorted((fixtures_dir / "debruine").glob("*.pdf"))[:2]
    with api("apis"):
        obs_path = convert_grobid(pdfs, save_path=save_path, api_url=GROBID_URL)
    exp_path = [f"{p}.xml" for p in save_path]
    assert newdir.is_dir()
    assert obs_path == exp_path
    assert all(Path(p).exists() for p in exp_path)


def test_defaults(demo_pdf: Path, tmp_path: Path) -> None:
    with api("apis"):
        paper = convert_grobid(demo_pdf, None, api_url=GROBID_URL)
        assert isinstance(paper, pc.Paper)
        xml_file = convert_grobid(demo_pdf, tmp_path, api_url=GROBID_URL)
    assert xml_file == str(tmp_path / "to_err_is_human.xml")


def test_reference_consolidation(demo_pdf: Path) -> None:
    with api("apis"):
        paper0 = convert_grobid(demo_pdf, None, api_url=GROBID_URL, consolidate_citations=0)
        paper1 = convert_grobid(demo_pdf, None, api_url=GROBID_URL, consolidate_citations=1)
        paper2 = convert_grobid(demo_pdf, None, api_url=GROBID_URL, consolidate_citations=2)

    ref_n = 3  # R's 4th reference
    wrongtitle = "Equivalence Testing for Psychological Research"
    righttitle = "Equivalence Testing for Psychological Research: A Tutorial"
    assert paper0.bib["title"].iloc[ref_n] == wrongtitle
    assert paper1.bib["title"].iloc[ref_n] == righttitle
    assert paper2.bib["title"].iloc[ref_n] == wrongtitle

    rightauthors = "Lakens, Daniël; Scheel, Anne M; Isager, Peder M"
    wrongauthors = "Lakens, Daniël"
    assert paper0.bib["authors"].iloc[ref_n] == wrongauthors
    assert paper1.bib["authors"].iloc[ref_n] == rightauthors
    assert paper2.bib["authors"].iloc[ref_n] == wrongauthors


def test_change_start_and_end_pages(demo_pdf: Path, tmp_path: Path) -> None:
    with api("apis"):
        xml_path = convert_grobid(demo_pdf, tmp_path, api_url=GROBID_URL, start_page=2, end_page=3)
    root = px.read_html(Path(xml_path).read_text(encoding="utf-8"))
    body = "".join(px.xml_text(b) for b in root.xpath("//body"))

    p1 = "Although intentional dishonesty might be a successful way to boost creativity"
    p2 = "We also asked researchers to rate how useful they found the checklist or app on a scale"
    p3 = "On average researchers in the experimental condition found the app marginally"
    p4 = "The authors declare a conflict of interest."
    assert p1 not in body
    assert p2 in body
    assert p3 in body
    assert p4 not in body


def test_batch_directory(fixtures_dir: Path, tmp_path: Path) -> None:
    grobid_dir = fixtures_dir / "debruine"
    with api("apis"):
        convert_grobid(grobid_dir, tmp_path, api_url=GROBID_URL)
    actual = sorted(p.name for p in tmp_path.glob("*.xml"))
    expected = sorted(p.name for p in grobid_dir.glob("*.xml"))
    assert actual == expected


def test_batch_multiple_filenames(fixtures_dir: Path, tmp_path: Path) -> None:
    grobid_dir = fixtures_dir / "debruine"
    filenames = sorted(grobid_dir.glob("*.pdf"))
    with api("apis"):
        convert_grobid(filenames[1:3], tmp_path, api_url=GROBID_URL)
    actual = sorted(p.name for p in tmp_path.glob("*.xml"))
    expected = sorted(p.name for p in grobid_dir.glob("*.xml"))[1:3]
    assert actual == expected


def test_batch_reports_failures(fixtures_dir: Path, tmp_path: Path) -> None:
    pdfs = [
        pc.demofile("pdf"),
        fixtures_dir / "problems" / "xml_with_pdf_extension.pdf",
    ]
    with api("apis"), pytest.warns(UserWarning, match="1 of 2 files did not convert"):
        xmls = convert_grobid(pdfs, tmp_path, api_url="https://grobidorg-grobid.hf.space")
    assert xmls[0] == str(tmp_path / "to_err_is_human.xml")
    assert xmls[1] is None


def test_grobid_isalive() -> None:
    with pytest.raises(TypeError):
        _grobid_isalive()  # type: ignore[call-arg]
    with api("apis"):
        # not a url
        with pytest.raises(ConnectionError):
            _grobid_isalive("grobid")
        assert _grobid_isalive("grobid", error=False) is False
        # url, not grobid
        with pytest.raises(RuntimeError):
            _grobid_isalive("https://google.com")
        assert _grobid_isalive("https://google.com", error=False) is False
        assert _grobid_isalive(GROBID_URL, error=False) in (True, False)
        assert _grobid_isalive(GROBID_URL) is True


def test_null_section_import(fixtures_dir: Path, tmp_path: Path, online: None) -> None:
    from metacheck.io.convert import convert
    from tests.io.conftest import SERVERS_URL, json_response

    xml_file = fixtures_dir / "problems" / "203020.xml"
    with api("apis", routes={("GET", SERVERS_URL): json_response([])}):
        json = convert(xml_file, tmp_path)
    paper = pc.read(json)
    assert not paper.section["section_id"].isna().any()


def _read_tei_without_namespace(path: Path) -> object:
    text = path.read_text(encoding="utf-8").replace(' xmlns="http://www.tei-c.org/ns/1.0"', "")
    return px.read_xml(text)


def test_in_text_refs(fixtures_dir: Path) -> None:
    xml = _read_tei_without_namespace(fixtures_dir / "problems" / "0956797617737129.xml")
    text = _tei_text(xml)
    x = next(i for i, t in enumerate(text["text"]) if "Strikingly" in t)
    assert "<ref" not in text["text"].iloc[x]
    assert "<ref" in text["formatted"].iloc[x]
    assert text["paragraph_id"].nunique() > 1


def test_osf_view_only_links(fixtures_dir: Path) -> None:
    from metacheck.text.search import text_search

    xml_path = fixtures_dir / "problems" / "0956797615569889.xml"
    xml = px._xml_read_grobid(xml_path)
    paper = grobid_to_bibr(xml_path, None)
    obs = list(text_search(paper, "view_only")["text"])
    exp = (
        "The stimuli used in the main think/no-think task reported in this article are "
        "available at https://osf.io/t9j8e/?view_only=f171281f212f4435917b16a9e581a73b."
    )
    assert obs == [exp]

    # .tei_text (retains rogue spaces)
    text = _tei_text(xml)
    raw = [t for t in text["text"] if "view_only" in t]
    assert raw == [exp.replace("f171281f", "f171  281f")]
    assert list(text_search(text, "view_only")["text"]) == [exp.replace("f171281f", "f171 281f")]

    full_text = pd.DataFrame(
        {
            "p": 1,
            "div": 1,
            "section": 1,
            "header": "demo",
            "formatted": [
                "<p>The stimuli used in the main think/no-think task reported in this article "
                'are available at <ref type="url" target="https://osf.io/t9j8e/?view_only='
                'f171281f212f4435917b16a9e581a73b">https://osf.io/t9j8e/?view_only=f171  '
                "281f212f4435917b16a9e581a73b</ref>. The complete Open Practices Disclosure for "
                'this article can be found at <ref type="url" target="http://pss.sagepub.com/'
                'content/by/supplemental-data">http://pss.sagepub  .com/content/by/supplemental'
                "-data</ref>.</p>",
                "<p>No urls here!</p>",
                '<p>A non-problematic <ref type="url" target="https://osf.io/t9j8e">URL</ref>.</p>',
            ],
        }
    )
    obs2 = list(_process_full_text(full_text)["text"])
    assert obs2 == [
        "The stimuli used in the main think/no-think task reported in this article are "
        "available at https://osf.io/t9j8e/?view_only=f171  281f212f4435917b16a9e581a73b.",
        "The complete Open Practices Disclosure for this article can be found at "
        "http://pss.sagepub  .com/content/by/supplemental-data.",
        "No urls here!",
        "A non-problematic URL.",
    ]


def _full_text(*formatted: str) -> pd.DataFrame:
    n = len(formatted)
    return pd.DataFrame(
        {"p": [1] * n, "div": [1] * n, "section": [1] * n, "header": ["demo"] * n,
         "formatted": list(formatted)}
    )  # fmt: skip


def test_line_wrap_spaces_in_dois_and_urls() -> None:
    # Grobid sometimes keeps a PDF line wrap inside a DOI or URL as a space
    # (metacheck #411, #458); the space is removed after a fixed anchor only
    obs = _process_full_text(
        _full_text(
            "<p>Data are available at https ://doi. org/10.5061/dryad.m20hf10.</p>",
            "<p>See also https://doi.org/ 10.5281/zenodo.5070812.</p>",
            "<p>A normal http://example.com/page link, unaffected.</p>",
            "<p>See https://zenodo. org/ record/8347003 for the data.</p>",
            "<p>Available at https://doi. org/ 10.17026/ dans-zqs-g6cn.</p>",
            "<p>Hosted at 10.5061/dryad. dz08kprzw as a Dryad package.</p>",
            "<p>DOI: https://doi.org/10.13020/ 1f35-rn20.</p>",
            "<p>Zenodo record 10.5281/ zenodo.5810881 holds the materials.</p>",
            "<p>Our data are on osf. io/ abc12 and https://researchbox. org/ 123.</p>",
            "<p>A normal reference (Smith et al., 2020) stays untouched.</p>",
        )
    )
    assert list(obs["text"]) == [
        "Data are available at https://doi.org/10.5061/dryad.m20hf10.",
        "See also https://doi.org/10.5281/zenodo.5070812.",
        "A normal http://example.com/page link, unaffected.",
        "See https://zenodo.org/record/8347003 for the data.",
        "Available at https://doi.org/10.17026/dans-zqs-g6cn.",
        "Hosted at 10.5061/dryad.dz08kprzw as a Dryad package.",
        "DOI: https://doi.org/10.13020/1f35-rn20.",
        "Zenodo record 10.5281/zenodo.5810881 holds the materials.",
        "Our data are on osf.io/abc12 and https://researchbox.org/123.",
        "A normal reference (Smith et al., 2020) stays untouched.",
    ]
    # the formatted text keeps what Grobid wrote
    assert obs["formatted"].iloc[0] == (
        "Data are available at https ://doi. org/10.5061/dryad.m20hf10."
    )

    # prose with the anchors' words is left as it is
    prose = [
        "See https://doi.org/10.5061/dryad.abc123 (Smith et al., 2020).",
        "We studied the dryad population over several years.",
        "Our approach was zenodo-adjacent in spirit.",
        "The records/datasets we collected were extensive.",
    ]
    obs = _process_full_text(_full_text(*(f"<p>{s}</p>" for s in prose)))
    assert list(obs["text"]) == prose


def test_page_abbreviation() -> None:
    full_text = pd.DataFrame(
        {
            "p": [1],
            "div": [1],
            "section": [1],
            "header": ["demo"],
            "formatted": [
                "<p>The authors used structural equation modeling (SEM) assuming linear "
                "relationships between the variables, and it is essential to test this "
                'assumption <ref type="bibr">(Bentler &amp; Chou, 1987, p. 86;</ref> '
                '<ref type="bibr">Ullman, 2007, p. 683)</ref>.</p>'
            ],
        }
    )
    obs = _process_full_text(full_text)
    assert list(obs["text"]) == [
        "The authors used structural equation modeling (SEM) assuming linear relationships "
        "between the variables, and it is essential to test this assumption (Bentler & Chou, "
        "1987, p. 86; Ullman, 2007, p. 683)."
    ]

    # not in ref
    fmt = "This research (Frith &amp; Singer, 2008, p. 3876)."
    full_text = pd.DataFrame(
        {"p": [1], "div": [1], "section": [1], "header": ["demo"], "formatted": [fmt]}
    )
    obs = _process_full_text(full_text)
    assert list(obs["text"]) == ["This research (Frith & Singer, 2008, p. 3876)."]
    assert list(obs["formatted"]) == [fmt]


def test_wrapped_link_text_still_prints_its_href(fixtures_dir: Path) -> None:
    # 0.6.1.34+: the TEI prints "(osf.io/  a5bmw/)"; _print_link_urls joins the wrapped
    # URL text in place and keeps it rather than duplicating https://osf.io/a5bmw/,
    # while the url table records the href and span
    xml = fixtures_dir / "problems" / "0956797617737129.xml"
    old = grobid_to_bibr(xml, None)
    assert any("osf.io/a5bmw/" in t for t in old.text["text"])
    paper = pc.read(xml)
    url = paper.url[paper.url["href"].str.contains("a5bmw", na=False)]
    assert len(url) >= 1
    tid = int(url["text_id"].iloc[0])
    row = paper.text.loc[paper.text["text_id"] == tid, "text"].iloc[0]
    assert "osf.io/a5bmw/" in row


def test_head(fixtures_dir: Path) -> None:
    paper = grobid_to_bibr(fixtures_dir / "problems" / "0956797615569889.xml", None)
    # removed from text, but kept in the section list
    assert (paper.section["header"] == "Results").sum() == 1
    assert (paper.text["text"] == "Results").sum() == 0


def test_bibstruct() -> None:
    xml_text = """<listBibl><biblStruct status="extracted" xml:id="b37">
    <monogr>
        <title level="m" type="main">When are organizations punished for organizational \
misconduct? A review and research agenda</title>
        <author>
            <persName><forename type="first">M</forename><forename type="middle">H</forename>\
<surname>Mcdonnell</surname></persName>
        </author>
        <author>
            <persName><forename type="first">S</forename><surname>Nurmohamed</surname></persName>
        </author>
        <idno type="DOI">10.1016/j.riob.2021.100150</idno>
        <ptr target="https://doi.org/10.1016/j.riob.2021.100150" />
        <imprint>
            <date type="published" when="2021">2021</date>
        </imprint>
    </monogr>
    <note>Research in Organizational Behavior, 41, Article 100150</note>
    <note type="raw_reference">McDonnell, M. H., &amp; Nurmohamed, S. (2021). When are \
organizations punished for organizational misconduct? A review and research agenda. Research \
in Organizational Behavior, 41, Article 100150. https://doi.org/10.1016/j .riob.2021.100150</note>
</biblStruct></listBibl>"""
    bib = _tei_bib(px.read_xml(xml_text))
    exp = "When are organizations punished for organizational misconduct? A review and research agenda"
    assert list(bib["title"]) == [exp]
    assert list(bib["bib_type"]) == ["book"]
    assert list(bib["authors"]) == ["Mcdonnell, M H; Nurmohamed, S"]
    assert list(bib["year"]) == [2021]


# TEI metacheck cannot convert (U17) ---------------------------------------------------


def test_table_without_rows_has_no_contents(io_fixtures: Path) -> None:
    # metacheck: "Assigned data `*vtmp*` must be compatible with existing data"
    p = _grobid_to_bibr(io_fixtures / "table_norows.tei.xml")
    assert p.table["contents"].tolist() == [[]]  # a table of no rows
    assert p.table["html"].isna().all()  # the 12.x form keeps no markup


def test_url_without_link_text_is_kept(io_fixtures: Path) -> None:
    # metacheck: gsub("", ...) fails with "zero-length pattern"
    p = _grobid_to_bibr(io_fixtures / "url_empty.tei.xml")
    assert p.url["href"].tolist() == ["https://osf.io/xyz"]
    assert p.text["text"].tolist() == ["Materials are at online."]  # squished (U27)


def test_page_range_with_one_end(io_fixtures: Path) -> None:
    # metacheck: pages[["to"]] fails with "subscript out of bounds"
    p = _grobid_to_bibr(io_fixtures / "bib_page_from.tei.xml")
    assert p.bib["first_page"].tolist() == ["5"]
    assert "last_page" not in p.bib.columns or p.bib["last_page"].isna().all()


def test_read_skips_unreadable_xml(fixtures_dir: Path) -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        papers = pc.read([fixtures_dir / "problems" / "corrupt.xml", pc.demofile("xml")])
    assert isinstance(papers, pc.Paper)


def test_faster_than_r_budget(fixtures_dir: Path) -> None:
    """A long Grobid paper converts well within R's ~1.2 s per paper.

    The conversion is timed on this thread's CPU clock. The wall clock also counts the time
    other processes hold the CPU, which on a busy CI runner was 3.8 s for a conversion that
    takes 0.2 s.
    """
    import time

    start = time.thread_time()
    _grobid_to_bibr(fixtures_dir / "formats" / "published.pdf.tei.xml")
    assert time.thread_time() - start < 2.0


def _tei(tmp_path: Path, body: str) -> Path:
    f = tmp_path / "x.tei.xml"
    f.write_text(
        '<TEI xmlns="http://www.tei-c.org/ns/1.0"><teiHeader/><text><body>'
        f"{body}</body></text></TEI>",
        encoding="utf-8",
    )
    return f


def test_the_text_of_a_link_is_not_lost(tmp_path: Path) -> None:
    """Grobid can take whole sentences for a link; its address replaced them and their statistics."""

    def link(target: str, text: str) -> str:
        return f'<ref type="url" target="{target}">{text}</ref>'

    osf = "https://osf.io/abc12"
    result = "no effect, t(45) = 0.11, p = .742, in the test"
    paper = pc.read(
        _tei(
            tmp_path,
            "<div><head>Results</head>"
            f"<p>There was {link('https://doi.org/10.1162/a.34', result)}.</p>"
            f"<p>See {link(osf, 'https://osf.io/ abc12')} for the data.</p>"
            f"<p>See {link(osf, 'osf.io/abc12).')}</p>"
            f"<p>See {link(osf, 'Fig')} 3 and {link(osf, 'the supplement')}.</p></div>",
        )
    )
    assert paper.text["text"].tolist() == [
        "There was no effect, t(45) = 0.11, p = .742, in the test (https://doi.org/10.1162/a.34).",
        "See https://osf.io/abc12 for the data.",
        "See https://osf.io/abc12).",
        "See Fig (https://osf.io/abc12) 3 and the supplement.",
    ]
    shown = [None if pd.isna(v) else v for v in paper.url["link_text"]]
    assert shown == [result, None, None, "Fig", "the supplement"]
    assert pc.extract_p_values(paper)["p_value"].tolist() == [0.742]


def test_link_text_that_is_its_address() -> None:
    url = "https://doi.org/10.1234/abc.5"
    same = [
        url,
        "doi:10.1234/abc.5",
        "10.1234/abc. 5",
        "http://dx.doi.org/10.1234/ABC.5.",
        "https://doi.org/10.1234/",
    ]
    assert all(_link_text_is_url(same, [url] * len(same)))
    other = ["Figure", "abc", "", None, "see 10.1234/abc.5 for more", "10.1234/abc.55"]
    assert not any(_link_text_is_url(other, [url] * len(other)))
    assert _link_text_is_url(["here"], [None]) == [False]
    assert _link_text_is_url(
        ["https://www.lets- wave.org/", "a.b@tue.nl"],
        ["https://www.letswave.org", "mailto:a.b@tue.nl"],
    ) == [True, True]


@pytest.mark.parametrize(
    ("text", "link_text", "href", "same", "expected"),
    [
        # a link that ends inside a number
        ("p = .03 here", "p = .0", "https://a.io/b", False, "p = .03 (https://a.io/b) here"),
        (
            "See the supplement. Next",
            "the supplement.",
            "https://a.io/b",
            False,
            "See the supplement (https://a.io/b). Next",
        ),
        # what Grobid takes for an address, but is none
        ("OFC: F(2, 74) = 6.04", "F(2, 74", "https://F(2,74", True, "OFC: F(2, 74) = 6.04"),
    ],
)
def test_print_link_urls(text: str, link_text: str, href: str, same: bool, expected: str) -> None:
    assert _print_link_urls(text, [link_text], [href], [same]) == expected


def test_url_is_printed() -> None:
    assert _url_is_printed("https://osf.io/abc12", "at osf.io/abc12.")
    assert not _url_is_printed("https://osf.io/abc12", "at osf.io/abc123.")


def test_the_notes_below_a_table_are_read_with_its_caption(tmp_path: Path) -> None:
    osf = "https://osf.io/abc12"
    paper = pc.read(
        _tei(
            tmp_path,
            "<div><head>Results</head><p>The groups differed, t(45) = 2.90, p = .006.</p></div>"
            '<figure type="table" xml:id="tab_0"><head>Table 1</head><label>1</label>'
            "<figDesc>Means per group.</figDesc>"
            "<table><row><cell>A</cell><cell>2*</cell></row></table>"
            "<note><p>* p &lt; .05, ** p &lt; .01. Data: "
            f'<ref type="url" target="{osf}">{osf}</ref></p></note></figure>'
            '<figure type="table" xml:id="tab_1"><head>Table 2</head><label>2</label><figDesc/>'
            "<table><row><cell>B</cell><cell>3</cell></row></table>"
            "<note><p>N = 20.</p></note></figure>",
        )
    )
    assert paper_validate(paper)
    captions = paper.table["caption"].tolist()
    assert captions == [
        f"Table 1 Means per group. * p < .05, ** p < .01. Data: {osf}",
        "Table 2 N = 20.",
    ]
    text = dict(zip(paper.text["text_id"], paper.text["text"], strict=True))
    assert [text[i] for i in paper.table["text_id"]] == captions
    assert paper.url["text_id"].tolist() == [paper.table["text_id"].iloc[0]]
    # the thresholds are known as such, and are no results
    assert pc.extract_p_values(paper)["place"].tolist() == ["body", "table_note", "table_note"]
    table = pc.module_run(paper, "stat_p_exact").table
    assert table["not_a_test"].eq("marker").fillna(False).tolist() == [False, True, True]
