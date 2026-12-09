"""Readers of publishers' full-text XML and Word files (metacheck 0.5.2).

The entry points :mod:`metacheck.io.read` calls: :func:`xml_format` (the format of an
XML file), :func:`read_xml_fulltext` (an XML file in whichever format it is, port of
``.read_xml_fulltext()`` in ``R/import-read.R``) and :func:`docx_to_bibr12` (a Word
file).
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from metacheck.papers.model import Paper

__all__ = ["docx_to_bibr12", "read_xml_fulltext", "xml_format"]

# format -> (module, reader)
_READERS = {
    "jats": ("metacheck.io.jats", "_jats_to_bibr12"),
    "elsevier": ("metacheck.io.elsevier", "_elsevier_to_bibr12"),
    "wiley": ("metacheck.io.wiley", "_wiley_to_bibr12"),
    "bits": ("metacheck.io.xml_formats", "_bits_to_bibr12"),
    "docbook": ("metacheck.io.xml_formats", "_docbook_to_bibr12"),
    "ojs": ("metacheck.io.xml_formats", "_ojs_to_bibr12"),
    "scielo_sps": ("metacheck.io.xml_text", "_scielo_to_bibr12"),
    "taggedpdf": ("metacheck.io.xml_text", "_taggedpdf_to_bibr12"),
    "word": ("metacheck.io.docx", "_word_to_bibr12"),
    "odf": ("metacheck.io.xml_formats", "_odf_to_bibr12"),
    "html": ("metacheck.io.xml_formats", "_html_to_bibr12"),
    "pubmed": ("metacheck.io.xml_records", "_pubmed_to_bibr12"),
    "crossref": ("metacheck.io.xml_records", "_crossref_to_bibr12"),
    "doaj": ("metacheck.io.xml_records", "_doaj_to_bibr12"),
    "endnote": ("metacheck.io.xml_records", "_endnote_to_bibr12"),
    "isc": ("metacheck.io.xml_records", "_isc_to_bibr12"),
    "pdf2xml": ("metacheck.io.xml_text", "_pdf2xml_to_bibr12"),
    "ocr_lines": ("metacheck.io.xml_text", "_ocr_lines_to_bibr12"),
    "segments": ("metacheck.io.xml_text", "_segments_to_bibr12"),
    "aps": ("metacheck.io.xml_text", "_aps_to_bibr12"),
    "spreadsheet": ("metacheck.io.xml_text", "_spreadsheet_to_bibr12"),
    "pdf": ("metacheck.io.xml_formats", "_pdf_to_bibr12"),
}


def xml_format(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Port of ``.xml_format()``: ``{"format", "root", "doctype"}`` of an XML file."""
    from metacheck.io.jats import _xml_format

    return _xml_format(path)


def read_xml_fulltext(fp: str | os.PathLike[str]) -> Paper:
    """Port of ``.read_xml_fulltext()``: an XML full-text file in whichever format it is.

    Grobid's TEI is read as before; JATS, Elsevier's and Wiley's XML, BITS,
    DocBook, OJS exports, SciELO's markup, Acrobat's tagged PDF, Word's and
    OpenDocument's XML, web pages, metadata records (PubMed, Crossref, DOAJ,
    EndNote, ISC) and the output of PDF, OCR and typesetting tools each by their
    reader; a PDF with an .xml name by Grobid; any other XML as a journal's own
    format when it holds an article's text. A file that is not XML and an error
    message from a server are refused.
    """
    import importlib

    fp = os.fspath(fp)
    fmt = xml_format(fp)
    kind = fmt["format"]
    if kind == "tei":
        from metacheck.io.grobid import _grobid_to_bibr

        return _grobid_to_bibr(fp)
    if kind in _READERS:
        module, name = _READERS[kind]
        reader = getattr(importlib.import_module(module), name)
        return reader(fp)  # type: ignore[no-any-return]
    if kind == "junk_prefix":
        from metacheck.io.xml_formats import _xml_without_prefix

        return _xml_without_prefix(fp, read_xml_fulltext)
    if kind == "not_xml":
        raise ValueError(f"not an XML file: a {fmt['root']} with an .xml name")
    if kind == "error_response":
        from metacheck.io.jats import _tei_squish, _text
        from metacheck.io.xml_blocks import _xml_read_plain

        raise ValueError(
            "an error message from a server, not an article: "
            + _tei_squish(_text(_xml_read_plain(fp).getroot()))[:200]
        )
    # any other XML: read as a journal's own format when it holds an article's text
    from metacheck.io.xml_formats import _generic_xml_to_bibr12

    return _generic_xml_to_bibr12(fp, fmt)


def docx_to_bibr12(path: str | os.PathLike[str]) -> Paper:
    """Port of ``.docx_to_bibr12()``: a Word (.docx) file as a paper."""
    from metacheck.io.docx import _docx_to_bibr12

    return _docx_to_bibr12(path)
