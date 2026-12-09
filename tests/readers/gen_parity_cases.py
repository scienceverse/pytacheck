"""Write parity/cases/readers.yaml: the readers of publishers' XML and Word files.

Run: uv run python tests/readers/gen_parity_cases.py
Goldens: uv run python -m parity generate --area readers
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
UP = "upstream/metacheck"
FORMATS = f"{UP}/tests/testthat/fixtures/formats"
OUT = ROOT / "parity" / "cases" / "readers.yaml"
OUT_REVIEW = ROOT / "parity" / "cases" / "readers_review.yaml"
FIX = "tests/readers/fixtures/formats"

# realistic papers and metacheck's own test articles (parity/corpus.toml: formats/**)
XML = [
    "apa.xml",
    "jats_cases.xml",
    "europepmc_cases.xml",
    "quarto_jats.xml",
    "preprint.cermine.xml",
    "published.cermine.xml",
    "elsevier_cases.xml",
    "wiley_cases.xml",
]
# every file of fixtures/formats: its format
FORMAT_FILES = [
    "apa.xml",
    "elsevier_cases.xml",
    "europepmc_cases.xml",
    "jats_cases.xml",
    "preprint.cermine.xml",
    "preprint.pdf.tei.xml",
    "published.cermine.xml",
    "published.pdf.tei.xml",
    "quarto_jats.xml",
    "wiley_cases.xml",
]
# Word files: metacheck's test documents (citation managers) and its demo paper
DOCX = [
    f"{UP}/tests/testthat/fixtures/docx/zotero_citations.docx",
    f"{UP}/tests/testthat/fixtures/docx/mendeley_citations.docx",
    f"{UP}/inst/demos/to_err_is_human.docx",
]
# metacheck's demo paper as Grobid's TEI (read() of the TEI path, also add_xml()'s other version)
DEMO_XML = [f"{UP}/inst/demos/to_err_is_human.xml"]
# what both sides name differently on purpose: the converter (pytacheck names itself)
IGNORE = ["extraction.converter", "extraction.completed_at"]
# the same in each paper of a paper list (add_xml() cases)
IGNORE_LIST = IGNORE + [f"{p}.{x}" for p in ("paper1", "paper2", "a", "b") for x in IGNORE]


def q(x: object) -> str:
    return json.dumps(x, ensure_ascii=False)


def case(
    id_: str, r: str, py: str, args: dict[str, object], compare: dict[str, object] | None = None
) -> str:
    lines = [
        f"- {q('id')}: {q(id_)}",
        f"  {q('r')}: {q(r)}",
        f"  {q('py')}: {q(py)}",
        f"  {q('args')}:",
    ]
    for k, v in args.items():
        lines.append(f"    {q(k)}: {q(v)}")
    if compare:
        lines.append(f"  {q('compare')}: {q(compare)}")
    return "\n".join(lines)


def main() -> None:
    out = [
        "# Readers of publishers' XML and Word files (metacheck 0.5.2: R/import-jats.R,",
        "# R/import-jats-extras.R, ...). Written by tests/readers/gen_parity_cases.py;",
        "# goldens: python -m parity generate --area readers",
        f"{q('area')}: {q('readers')}",
        f"{q('cases')}:",
    ]
    out.append("# .xml_format(): the format of each file of fixtures/formats")
    for f in FORMAT_FILES:
        stem = f.removesuffix(".xml")
        out.append(
            case(
                f".xml_format.{stem}",
                ".xml_format",
                "metacheck.io.formats.xml_format",
                {"path": {"$file": f"{FORMATS}/{f}"}},
            )
        )
    out.append("# read() of a publisher's XML: the whole paper (bibr export schema 12.6)")
    for f in XML:
        stem = f.removesuffix(".xml")
        out.append(
            case(
                f"read.{stem}",
                "read",
                "metacheck.read",
                {"file_path": {"$file": f"{FORMATS}/{f}"}},
                {"ignore": IGNORE},
            )
        )
    out.append("# read() of other XML papers and of Word files")
    for f in DEMO_XML + DOCX:
        stem = Path(f).name.replace(".", "_")
        out.append(
            case(
                f"read.{stem}",
                "read",
                "metacheck.read",
                {"file_path": {"$file": f}},
                {"ignore": IGNORE},
            )
        )
    out.append(
        "# add_xml(): metacheck's demo paper, its Word version complemented by its TEI version and back"
    )
    demo_docx, demo_xml = f"{UP}/inst/demos/to_err_is_human.docx", DEMO_XML[0]
    for id_, paper, xml in (
        ("docx_from_xml", demo_docx, demo_xml),
        ("xml_from_docx", demo_xml, demo_docx),
        ("xml_from_itself", demo_xml, demo_xml),
    ):
        out.append(
            case(
                f"add_xml.to_err_is_human.{id_}",
                "add_xml",
                "metacheck.io.add_xml.add_xml",
                {"paper": {"$paper": paper}, "xml": {"$file": xml}},
                {"ignore": IGNORE_LIST},
            )
        )
    OUT.write_text("\n".join(out) + "\n", encoding="utf-8")


def review() -> None:
    """Tier 2: the made-up files of metacheck's test-import-xml-formats.R, one per reader."""
    out = [
        "# Readers of other XML formats: the small made-up files of metacheck's",
        "# tests/testthat/test-import-xml-formats.R (tests/readers/fixtures/formats).",
        "# Written by tests/readers/gen_parity_cases.py",
        f"{q('area')}: {q('readers_review')}",
        f"{q('cases')}:",
    ]
    files = sorted(p.name for p in (ROOT / FIX).iterdir())
    out.append("# .xml_format() of every file")
    for f in files:
        out.append(
            case(
                f".xml_format.{f.removesuffix('.xml')}",
                ".xml_format",
                "metacheck.io.formats.xml_format",
                {"path": {"$file": f"{FIX}/{f}"}},
            )
        )
    refused = ("fmt_html404.xml", "fmt_error.xml", "fmt_png.xml", "library.xml")
    out.append("# .read_xml_fulltext() of files that are refused (read() only warns about them)")
    for f in refused:
        out.append(
            case(
                f".read_xml_fulltext.{f.removesuffix('.xml')}",
                ".read_xml_fulltext",
                "metacheck.io.formats.read_xml_fulltext",
                {"fp": {"$file": f"{FIX}/{f}"}},
            )
        )
    out.append("# read() of the files that hold an article")
    for f in files:
        if f.startswith("fmt_") or f in refused:
            continue
        out.append(
            case(
                f"read.{f.removesuffix('.xml')}",
                "read",
                "metacheck.read",
                {"file_path": {"$file": f"{FIX}/{f}"}},
                {"ignore": IGNORE},
            )
        )
    out.extend(add_xml_review())
    out.extend(docx_review())
    OUT_REVIEW.write_text("\n".join(out) + "\n", encoding="utf-8")


DOCX_FIX = "tests/readers/fixtures/docx"
_W_NS = (
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
)


def synthetic_docx() -> str:
    """Write the made-up .docx of test-import-docx.R ("read - a synthetic .docx: title,
    table, footnote, hyperlink, equation"): metacheck's zotero_citations.docx with a new
    body (a title, a heading, a footnote, link words around a hyperlink, a merged table
    cell) and a footnotes part. Returns its path from the repository root."""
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
    head = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    document = f"{head}<w:document {_W_NS}><w:body>{body}</w:body></w:document>\n"
    footnotes = (
        f"{head}<w:footnotes {_W_NS}>"
        '<w:footnote w:id="-1" w:type="separator"><w:p/></w:footnote>'
        '<w:footnote w:id="0" w:type="continuationSeparator"><w:p/></w:footnote>'
        '<w:footnote w:id="2"><w:p><w:r><w:t>A footnote.</w:t></w:r></w:p></w:footnote>'
        "</w:footnotes>\n"
    )
    link = (
        '<Relationship Id="rIdHL" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" '
        'Target="https://example.org/repo" TargetMode="External"/></Relationships>'
    )
    src = ROOT / UP / "tests/testthat/fixtures/docx/zotero_citations.docx"
    rel = f"{DOCX_FIX}/synthetic.docx"
    out = ROOT / rel
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
        parts = {n: zin.read(n) for n in zin.namelist()}
        rels = parts["word/_rels/document.xml.rels"].decode("utf-8")
        parts["word/_rels/document.xml.rels"] = rels.replace("</Relationships>", link, 1).encode()
        parts["word/document.xml"] = document.encode()
        parts["word/footnotes.xml"] = footnotes.encode()
        for name, data in parts.items():
            zout.writestr(zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0)), data)
    return rel


def docx_review() -> list[str]:
    """Tier 2: read() of the made-up .docx of test-import-docx.R (the .docx zip reader)."""
    out = ["# read() of a made-up Word .docx: a footnote, link words, a merged table cell"]
    out.append(
        case(
            "read.docx_synthetic",
            "read",
            "metacheck.read",
            {"file_path": {"$file": synthetic_docx()}},
            {"ignore": IGNORE},
        )
    )
    return out


ADD_XML = "tests/readers/fixtures/add_xml"
ADD_XML_PY = "metacheck.io.add_xml.add_xml"


def _paths(*rel: str) -> dict[str, object]:
    """Several file paths: a character vector in R, a list in Python."""
    r = "file.path(root, c(" + ", ".join(f"'{p}'" for p in rel) + "))"
    py = (
        "__import__('tests.readers._parity_helpers', fromlist=['x']).paths("
        + ", ".join(repr(p) for p in rel)
        + ")"
    )
    return {"$expr": {"r": r, "py": py}}


def add_xml_review() -> list[str]:
    """Tier 2: add_xml() on the made-up versions of test-import-add-xml.R
    (tests/readers/make_add_xml_fixtures.py)."""
    f = {
        k: f"{ADD_XML}/{v}"
        for k, v in {
            "pmc": "pmc/paper1.xml",
            "pmc2": "pmc/paper2.xml",
            "pub": "publisher/paper1.xml",
            "nine": "unmatched/paper9.xml",
            "a": "other/a.xml",
            "b": "other/b.xml",
            "bad": "other/bad.xml",
            "s_none": "supp_a/p.xml",
            "s_one": "supp_b/p.xml",
            "s_other": "supp_c/p.xml",
        }.items()
    }
    papers = {"$read": [f["pmc"], f["pmc2"]]}
    specs: list[tuple[str, dict[str, object]]] = [
        # one paper filled from another version, both ways
        ("publisher_from_pmc", {"paper": {"$paper": f["pub"]}, "xml": {"$file": f["pmc"]}}),
        ("pmc_from_publisher", {"paper": {"$paper": f["pmc"]}, "xml": {"$file": f["pub"]}}),
        # a second time adds nothing
        (
            "again",
            {
                "paper": {
                    "$call": {
                        "r": "add_xml",
                        "py": ADD_XML_PY,
                        "args": {"paper": {"$paper": f["pmc"]}, "xml": {"$file": f["pub"]}},
                    }
                },
                "xml": {"$file": f["pub"]},
            },
        ),
        # a paper list: matched on paper_id, from files, a folder or a paper read
        ("paperlist.files", {"paper": papers, "xml": _paths(f["pub"], f["nine"])}),
        ("paperlist.folder", {"paper": papers, "xml": {"$file": f"{ADD_XML}/publisher"}}),
        ("paperlist.paper", {"paper": papers, "xml": {"$paper": f["pub"]}}),
        (
            "paperlist.unmatched",
            {"paper": {"$read": [f["a"], f["b"]]}, "xml": {"$file": f["nine"]}},
        ),
        # supplementary files: added only to a paper that lists none, once each
        ("supplement.none", {"paper": {"$paper": f["s_none"]}, "xml": {"$file": f["s_other"]}}),
        ("supplement.one", {"paper": {"$paper": f["s_one"]}, "xml": {"$file": f["s_other"]}}),
        (
            "supplement.third",
            {"paper": {"$paper": f["s_none"]}, "xml": _paths(f["s_one"], f["s_other"])},
        ),
        # nothing filled: another article, a file read() cannot read, no file
        ("other_article", {"paper": {"$paper": f["a"]}, "xml": {"$file": f["b"]}}),
        ("unreadable", {"paper": {"$paper": f["a"]}, "xml": {"$file": f["bad"]}}),
        ("no_file", {"paper": {"$paper": f["a"]}, "xml": {"$chr": []}}),
        # not a paper
        ("not_a_paper", {"paper": {"$chr": ["x"]}, "xml": {"$file": f["pmc"]}}),
    ]
    out = ["# add_xml(): a paper complemented by another XML version of the same article"]
    for id_, args in specs:
        out.append(case(f"add_xml.{id_}", "add_xml", ADD_XML_PY, args, {"ignore": IGNORE_LIST}))
    return out


if __name__ == "__main__":
    review()
    main()
