"""Write tests/readers/fixtures/add_xml: versions of made-up articles for add_xml().

The files of metacheck's tests/testthat/test-import-add-xml.R (its ``jats_version()``):
two XML versions of one article, as PubMed Central and a publisher give them.

Run: uv run python tests/readers/make_add_xml_fixtures.py
"""

from __future__ import annotations

from pathlib import Path

OUT = Path(__file__).resolve().parent / "fixtures" / "add_xml"


def jats_version(
    folder: str,
    name: str,
    doi: str = "10.1234/abc",
    meta: str = "",
    authors: str = "",
    back: str = "",
    refs: str = "",
) -> Path:
    """Port of the test file's ``jats_version()``: a small JATS article."""
    path = OUT / folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        '<article xmlns:xlink="http://www.w3.org/1999/xlink"><front><article-meta>'
        f'<article-id pub-id-type="doi">{doi}</article-id>'
        "<title-group><article-title>Two versions of one article</article-title></title-group>"
        f"<contrib-group>{authors}</contrib-group>{meta}"
        "</article-meta></front>"
        f"<body><sec><title>Intro</title><p>The text of {name}.</p></sec></body>"
        f"<back>{back}<ref-list>{refs}</ref-list></back></article>\n",
        encoding="utf-8",
    )
    return path


def author(family: str, given: str, orcid: str | None = None) -> str:
    oid = (
        ""
        if orcid is None
        else f'<contrib-id contrib-id-type="orcid">https://orcid.org/{orcid}</contrib-id>'
    )
    return (
        f'<contrib contrib-type="author"><name><surname>{family}</surname>'
        f"<given-names>{given}</given-names></name>{oid}</contrib>"
    )


def fn(title: str, text: str) -> str:
    return f'<fn fn-type="other"><title>{title}</title><p>{text}</p></fn>'


def supp(*files: str) -> str:
    media = "".join(
        f'<supplementary-material><media xlink:href="{f}"/></supplementary-material>' for f in files
    )
    return f"<sec><title>Supplements</title>{media}</sec>"


def main() -> None:
    jats_version(
        "pmc",
        "paper1.xml",
        authors=author("Smith", "Anna") + author("Jones", "Bob", "0000-0002-1825-0097"),
        meta=(
            "<funding-group><award-group><funding-source>Test Foundation</funding-source>"
            "<award-id>T-1</award-id></award-group></funding-group>"
        ),
        back=f"<fn-group>{fn('Ethics', 'Approved by board A.')}</fn-group>",
        refs=(
            '<ref id="r1"><element-citation publication-type="journal">'
            "<person-group><name><surname>Bee</surname><given-names>A</given-names></name></person-group>"
            "<article-title>A study of tests</article-title><source>Test Journal</source>"
            '<year>2020</year><pub-id pub-id-type="doi">10.1234/tj.2020.1</pub-id>'
            '<pub-id pub-id-type="pmid">111</pub-id></element-citation></ref>'
            '<ref id="r2"><element-citation publication-type="journal">'
            "<article-title>Another study</article-title><source>Test Journal</source>"
            '<year>2021</year><pub-id pub-id-type="doi">10.1234/tj.2021.2</pub-id>'
            "</element-citation></ref>"
        ),
    )
    jats_version(
        "publisher",
        "paper1.xml",
        authors=author("Smith", "Anna B.", "0000-0001-2345-6789")
        + author("Jones", "Bob", "0000-0009-9999-9999"),
        meta=(
            '<permissions><license xlink:href="https://creativecommons.org/licenses/by/4.0/">'
            "<license-p>CC BY</license-p></license></permissions>"
            "<funding-group><award-group><funding-source><institution-wrap>"
            "<institution>Test Foundation</institution>"
            '<institution-id institution-id-type="doi">10.13039/501100001659</institution-id>'
            "</institution-wrap></funding-source></award-group>"
            "<award-group><funding-source>Second Fund</funding-source></award-group></funding-group>"
        ),
        back=(
            f"<fn-group>{fn('Ethics', 'Approved by board B.')}"
            f"{fn('Artificial Intelligence', 'No AI was used.')}</fn-group>"
        ),
        refs=(
            '<ref id="r1"><element-citation publication-type="journal">'
            "<article-title>Another study</article-title><source>Test Journal</source>"
            "<year>2021</year><volume>7</volume></element-citation></ref>"
            '<ref id="r2"><element-citation publication-type="journal">'
            "<article-title>A study of tests</article-title><source>Test Journal</source>"
            "<year>2020</year></element-citation></ref>"
        ),
    )
    # a paper list: a second paper, and a file that matches no paper_id
    jats_version("pmc", "paper2.xml", doi="10.1234/other")
    jats_version("unmatched", "paper9.xml", doi="10.1234/nine")
    # another article, and a file that is not XML
    jats_version("other", "a.xml", doi="10.1234/abc")
    jats_version(
        "other",
        "b.xml",
        doi="10.1234/xyz",
        back=f"<fn-group>{fn('Ethics', 'Approved.')}</fn-group>",
    )
    bad = OUT / "other" / "bad.xml"
    bad.write_text("not XML at all\n", encoding="utf-8")
    # supplementary files: none, one, and the same file under another name plus one listed twice
    jats_version("supp_a", "p.xml")
    jats_version("supp_b", "p.xml", back=supp("s001.docx"))
    jats_version("supp_c", "p.xml", back=supp("sup-0001.docx", "sup-0002.csv", "sup-0002.csv"))


if __name__ == "__main__":
    main()
