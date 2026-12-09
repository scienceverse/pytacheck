"""Tests for Grobid footnote/endnote link extraction (upstream parity with metacheck#809)."""

from __future__ import annotations

from pathlib import Path

from metacheck.archives.fourtu import researchdata4tu_links
from metacheck.archives.zenodo import zenodo_links
from metacheck.io.grobid_bibr12 import _grobid_to_bibr12


def test_grobid_footnotes_and_endnotes_repair_split_dois(tmp_path: Path) -> None:
    tei = (
        '<TEI xmlns="http://www.tei-c.org/ns/1.0"><teiHeader><fileDesc>'
        "<titleStmt><title>Storied Statistics</title></titleStmt>"
        "<sourceDesc><biblStruct><analytic><title>Storied Statistics</title>"
        "</analytic></biblStruct></sourceDesc>"
        "</fileDesc></teiHeader><text><body><div><head>Intro</head><p>See footnote 1.</p></div>"
        '<note place="foot" n="1">4TU.ResearchData dataset. '
        "https://doi.org/10.4121/6ec9e536-afd3- 468a-9ca3-8a5b5ad3c199.</note>"
        '<note place="end" n="2">Supplementary code at '
        "https://doi.org/10.5281/zenodo.13136174.</note>"
        "</body></text></TEI>"
    )
    path = tmp_path / "footnote.tei.xml"
    path.write_text(tei, encoding="utf-8")
    paper = _grobid_to_bibr12(str(path))
    links_4tu = researchdata4tu_links(paper)
    assert any("6ec9e536-afd3-468a-9ca3-8a5b5ad3c199" in str(u) for u in links_4tu["href"])
    links_zen = zenodo_links(paper)
    assert any("13136174" in str(u) for u in links_zen["href"])
