"""Publisher XML: records of an article's metadata (PubMed, Crossref, DOAJ, EndNote, ISC).

Port of ``R/import-xml-records.R`` (metacheck 0.5.2). Some full-text links give a
record of the article's metadata instead of its text: the XML a publisher sends to
PubMed (``<ArticleSet>``) and PubMed's own records (``<PubmedArticleSet>``), a Crossref
deposit (``<doi_batch>``), a DOAJ record (``<records>``), an EndNote export
(``<xml><records>``) and the Islamic World Science Citation Center's format
(``<XML><ISCJOURNAL>``). They give the title, authors, journal, dates, DOI, keywords,
the abstract (the paper's only text) and often the references. A file can hold
several articles; the first is read, with a warning.
"""

from __future__ import annotations

import os
import warnings
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from metacheck._r import grepl, regextract, strsplit, sub, trimws
from metacheck.io.jats import _all, _attr, _first, _name, _tei_esc, _tei_squish, _text, _xml_text1
from metacheck.io.xml_blocks import _blocks_to_bibr12, _xml_read_plain

if TYPE_CHECKING:
    from metacheck.papers.model import Paper

__all__: list[str] = []

_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def _rec_first(records: Sequence[Any], what: str) -> Any:
    """Port of ``.rec_first()``: the first record, with a warning when there are more."""
    if not records:
        raise ValueError(f"the file holds no {what}")
    if len(records) > 1:
        warnings.warn(f"the file holds {len(records)} {what}s; the first is read", stacklevel=3)
    return records[0]


def _rec_abstract(node: Any) -> list[str]:
    """Port of ``.rec_abstract()``: a record's abstract paragraphs as markup."""
    if node is None:
        return []
    ps = _all(node, ".//p | .//AbstractText")
    if ps:
        txt = []
        for p in ps:
            lab = _attr(p, "Label")
            txt.append(("" if lab is None else f"{lab}: ") + _tei_squish(_text(p)))
    else:
        txt = [_tei_squish(_text(node))]
    return [_tei_esc(t) for t in txt if t]


def _texts(nodes: Sequence[Any]) -> list[str]:
    return [_tei_squish(_text(n)) for n in nodes]


def _root(xml: Any) -> Any:
    return xml.getroot() if hasattr(xml, "getroot") else xml


def _pubmed_to_bibr12(xml_path: str | os.PathLike[str]) -> Paper:
    """Port of ``.pubmed_to_bibr12()``: a PubMed record (a publisher's ``<ArticleSet>`` or
    PubMed's own ``<PubmedArticleSet>``) as a paper."""
    root = _root(_xml_read_plain(xml_path))
    a = _rec_first(_all(root, "//Article"), "article")
    rec = _first(a, "ancestor::PubmedArticle")
    j = _first(a, "./Journal")
    ji = _first(j, "./JournalIssue")
    if ji is None:
        ji = j
    pd_ = _first(ji, "./PubDate")
    dp = [_xml_text1(pd_, "./Year"), _xml_text1(pd_, "./Month"), _xml_text1(pd_, "./Day")]
    # PubMed writes the month as a word ("Apr"), or only a range ("2015 Apr-Jun")
    m3 = dp[1][:3].lower()
    if m3 in _MONTHS:
        dp[1] = f"{_MONTHS.index(m3) + 1:02d}"
    medline = _xml_text1(pd_, "./MedlineDate")
    if not dp[0] and grepl("^[0-9]{4}", medline):
        dp = [medline[:4], "", ""]
    date = "-".join(x for x in dp if x)
    authors = [
        {
            "given": str(
                trimws(
                    f"{_xml_text1(au, './FirstName | ./ForeName')} {_xml_text1(au, './MiddleName')}"
                )
            ),
            "family": _xml_text1(au, "./LastName"),
            "literal": _xml_text1(au, "./CollectiveName"),
            "orcid": _xml_text1(au, "./Identifier[@Source='ORCID']"),
            "affs": _texts(_all(au, "./Affiliation | ./AffiliationInfo/Affiliation")),
        }
        for au in _all(a, "./AuthorList/Author")
    ]

    def first_of(xpath_a: str, xpath_rec: str) -> str:
        return _xml_text1(a, xpath_a) or _xml_text1(rec, xpath_rec)

    doi = first_of(
        "./ELocationID[@EIdType='doi'] | ./ArticleIdList/ArticleId[@IdType='doi']",
        "./PubmedData/ArticleIdList/ArticleId[@IdType='doi']",
    )
    pmid = first_of("./ArticleIdList/ArticleId[@IdType='pubmed']", "./MedlineCitation/PMID")
    pmcid = first_of(
        "./ArticleIdList/ArticleId[@IdType='pmc']",
        "./PubmedData/ArticleIdList/ArticleId[@IdType='pmc']",
    )
    kw = _texts(
        _all(a, ".//Object[@Type='keyword']/Param[@Name='value'] | .//Keyword")
        + _all(rec, "./MedlineCitation/KeywordList/Keyword")
    )
    refs = [
        _tei_esc(x)
        for x in _texts(
            _all(a, ".//ReferenceList/Reference/Citation")
            + _all(rec, "./PubmedData/ReferenceList/Reference/Citation")
        )
    ]
    ids = (f'<article-id pub-id-type="pmid">{_tei_esc(pmid)}</article-id>' if pmid else "") + (
        f'<article-id pub-id-type="pmc">{_tei_esc(pmcid)}</article-id>' if pmcid else ""
    )
    meta = {
        "title": _xml_text1(a, "./ArticleTitle"),
        "authors": authors,
        "abstract": _rec_abstract(_first(a, "./Abstract")),
        "keywords": kw,
        "doi": doi,
        "journal": _xml_text1(j, "./JournalTitle | ./Title"),
        "issn": _xml_text1(j, "./Issn | ./ISSN"),
        "publisher": _xml_text1(j, "./PublisherName"),
        "volume": _xml_text1(ji, "./Volume"),
        "issue": _xml_text1(ji, "./Issue"),
        "fpage": _xml_text1(a, "./FirstPage | ./Pagination/StartPage"),
        "lpage": _xml_text1(a, "./LastPage | ./Pagination/EndPage"),
        "date": date,
        "language": _xml_text1(a, "./Language"),
        "refs": refs,
        "extra_meta": ids,
        "version": "pubmed",
    }
    return _blocks_to_bibr12(xml_path, [], meta, "pubmed")


def _crossref_to_bibr12(xml_path: str | os.PathLike[str]) -> Paper:
    """Port of ``.crossref_to_bibr12()``: a Crossref deposit (``<doi_batch>``) as a paper."""
    xml = _xml_read_plain(xml_path)
    root = _root(xml)
    items = _all(
        root,
        "//body//*[titles and doi_data][not(ancestor::citation_list)]"
        "[not(self::journal_issue) and not(self::journal_metadata) and not(self::proceedings_metadata)]",
    )
    a = _rec_first(items, "article")
    journal = _first(a, "ancestor::journal/journal_metadata")
    issue = _first(a, "ancestor::journal/journal_issue")

    def date_of(node: Any) -> str:
        pd_ = _first(node, "./publication_date")
        p = [_xml_text1(pd_, "./year"), _xml_text1(pd_, "./month"), _xml_text1(pd_, "./day")]
        for k in (1, 2):
            if p[k]:
                try:
                    p[k] = f"{int(p[k]):02d}"
                except ValueError:
                    p[k] = "NA"
        return "-".join(x for x in p if x and x != "NA")

    date = date_of(a) or date_of(issue)
    people = _all(
        a,
        "./contributors/person_name[@contributor_role='author' or not(@contributor_role)] | "
        "./contributors/organization[@contributor_role='author']",
    )
    authors = [
        {
            "given": _xml_text1(p, "./given_name"),
            "family": _xml_text1(p, "./surname"),
            "literal": _tei_squish(_text(p)) if _name(p) == "organization" else "",
            "orcid": _xml_text1(p, "./ORCID"),
            "affs": _texts(_all(p, "./affiliation | ./affiliations//institution_name")),
        }
        for p in people
    ]
    refs = []
    for c in _all(a, "./citation_list/citation"):
        u = _xml_text1(c, "./unstructured_citation")
        if u:
            refs.append(_tei_esc(u))
            continue
        parts = [
            _xml_text1(c, "./author"),
            _xml_text1(c, "./cYear"),
            _xml_text1(c, "./article_title | ./series_title | ./volume_title"),
            _xml_text1(c, "./journal_title"),
            _xml_text1(c, "./volume"),
            _xml_text1(c, "./first_page"),
        ]
        doi = _xml_text1(c, "./doi")
        pieces = [x for x in parts if x] + ([f"https://doi.org/{doi}"] if doi else [])
        refs.append(_tei_esc(". ".join(pieces)))
    meta = {
        "title": _xml_text1(a, "./titles/title"),
        "subtitle": _xml_text1(a, "./titles/subtitle"),
        "authors": authors,
        "abstract": _rec_abstract(_first(a, "./abstract")),
        "doi": _xml_text1(a, "./doi_data/doi"),
        "journal": _xml_text1(journal, "./full_title"),
        "issn": _xml_text1(journal, "./issn[@media_type='electronic'] | ./issn"),
        "volume": _xml_text1(issue, "./journal_volume/volume"),
        "issue": _xml_text1(issue, "./issue"),
        "fpage": _xml_text1(a, "./pages/first_page"),
        "lpage": _xml_text1(a, "./pages/last_page"),
        "date": date,
        "license_url": _xml_text1(a, ".//program/license_ref | .//license_ref"),
        "refs": [r for r in refs if r],
        "language": _attr(a, "language") or "",
        "version": "crossref-" + (_attr(root, "version") or "unknown"),
    }
    return _blocks_to_bibr12(xml_path, [], meta, "crossref")


def _doaj_to_bibr12(xml_path: str | os.PathLike[str]) -> Paper:
    """Port of ``.doaj_to_bibr12()``: a DOAJ article record (``<records>``) as a paper."""
    root = _root(_xml_read_plain(xml_path))
    r = _rec_first(_all(root, "//record"), "article")
    aff: dict[str, str] = {}
    for f in _all(r, "./affiliationsList/affiliationName"):
        aff.setdefault(_attr(f, "affiliationId") or "NA", _tei_squish(_text(f)))
    authors = []
    for au in _all(r, "./authors/author"):
        aid = _xml_text1(au, "./affiliationId")
        authors.append(
            {
                "literal": _xml_text1(au, "./name"),
                "email": _xml_text1(au, "./email"),
                "orcid": _xml_text1(au, "./orcid_id"),
                "affs": [aff[aid]] if aid and aid in aff else [],
            }
        )
    meta = {
        "title": _xml_text1(r, "./title"),
        "authors": authors,
        "abstract": _rec_abstract(_first(r, "./abstract")),
        "keywords": _texts(_all(r, "./keywords/keyword")),
        "doi": _xml_text1(r, "./doi"),
        "journal": _xml_text1(r, "./journalTitle"),
        "issn": _xml_text1(r, "./eissn") or _xml_text1(r, "./issn"),
        "publisher": _xml_text1(r, "./publisher"),
        "volume": _xml_text1(r, "./volume"),
        "issue": _xml_text1(r, "./issue"),
        "fpage": _xml_text1(r, "./startPage"),
        "lpage": _xml_text1(r, "./endPage"),
        "date": _xml_text1(r, "./publicationDate"),
        "language": _xml_text1(r, "./language"),
        "version": "doaj",
    }
    return _blocks_to_bibr12(xml_path, [], meta, "doaj")


def _endnote_to_bibr12(xml_path: str | os.PathLike[str]) -> Paper:
    """Port of ``.endnote_to_bibr12()``: an EndNote XML export (``<xml><records>``)."""
    root = _root(_xml_read_plain(xml_path))
    r = _rec_first(_all(root, "//records/record"), "record")
    authors = []
    for au in _all(r, "./contributors/authors/author"):
        a = _tei_squish(_text(au))
        if "," in a:
            authors.append(
                {
                    "family": str(trimws(sub(",.*$", "", a))),
                    "given": str(trimws(sub("^[^,]*,", "", a))),
                }
            )
        else:
            authors.append({"literal": a})
    doi = regextract("10\\.[0-9]{4,9}/\\S+", _xml_text1(r, "./electronic-resource-num"))
    pages = strsplit(_xml_text1(r, "./pages"), "\\s*[-\u2013]\\s*")
    meta = {
        "title": _xml_text1(r, "./titles/title"),
        "authors": authors,
        "abstract": _rec_abstract(_first(r, "./abstract")),
        "keywords": _texts(_all(r, "./keywords/keyword")),
        "doi": doi or "",
        "journal": _xml_text1(r, "./periodical/full-title")
        or _xml_text1(r, "./titles/secondary-title"),
        "issn": _xml_text1(r, "./isbn"),
        "volume": _xml_text1(r, "./volume"),
        "issue": _xml_text1(r, "./number"),
        "fpage": pages[0] if pages else "",
        "lpage": pages[1] if len(pages) > 1 else "",
        "date": _xml_text1(r, "./dates/year"),
        "language": _xml_text1(r, "./language"),
        "version": "endnote",
    }
    return _blocks_to_bibr12(xml_path, [], meta, "endnote")


def _isc_to_bibr12(xml_path: str | os.PathLike[str]) -> Paper:
    """Port of ``.isc_to_bibr12()``: the ISC's format (``<XML><ISCJOURNAL>``) as a paper."""
    from metacheck._r import gsub

    root = _root(_xml_read_plain(xml_path))
    j = _first(root, "//ISCJOURNAL")
    a = _rec_first(_all(root, "//ARTICLES/ARTICLE"), "article")

    # the English parts (TitleE, NameE) when there are, else the others
    def pick(node: Any, en: str, other: str) -> str:
        return _xml_text1(node, en) or _xml_text1(node, other)

    authors = [
        {
            "given": str(
                trimws(f"{pick(au, './NameE', './Name')} {pick(au, './MidNameE', './MidName')}")
            ),
            "family": pick(au, "./FamilyE", "./Family"),
            "email": _xml_text1(au, "./EMAILS/Email"),
            "affs": _texts(_all(au, "./Organizations/Organization")),
        }
        for au in _all(a, "./AUTHORS/AUTHOR")
    ]
    abs_txt = [
        x for x in (_xml_text1(n, "./CONTENT") for n in _all(a, "./ABSTRACTS/ABSTRACT")) if x
    ]
    # the DOI next to the article, or inside it
    doi = _xml_text1(a, "./DOI") or _xml_text1(a, "preceding-sibling::DOI[1]")
    meta = {
        "title": pick(a, "./TitleE", "./TitleF"),
        "authors": authors,
        "abstract": [_tei_esc(str(gsub("<[^>]+>", " ", abs_txt[0])))] if abs_txt else [],
        "keywords": _texts(_all(a, "./KEYWORDS/KEYWORD/KeyText")),
        "doi": doi,
        "volume": _xml_text1(j, "./VOL"),
        "issue": _xml_text1(j, "./NO"),
        "date": _xml_text1(j, "./YEAR"),
        "fpage": _xml_text1(a, "./PAGES/PAGE/FPAGE"),
        "lpage": _xml_text1(a, "./PAGES/PAGE/TPAGE"),
        "refs": [
            _tei_esc(x)
            for x in _texts(_all(a, "./REFRENCES/REFRENCE/REF | ./REFERENCES/REFERENCE/REF"))
        ],
        "version": "isc",
    }
    return _blocks_to_bibr12(xml_path, [], meta, "isc")
