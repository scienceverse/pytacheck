"""Wave 3 tests: deep bibr 12.x/13.0 integration across modules, stats, FAIR, ownership, report & datapackage."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd
import pytest

import metacheck as pc
from metacheck.archives.ownership import _own_paper_facts, _own_reference_links, _own_text_context
from metacheck.archives.supplements import supplement_links
from metacheck.datapackage._open import open_package
from metacheck.datapackage.abstract import _hits as abstract_hits
from metacheck.datapackage.docs import resolve_human_participants
from metacheck.datapackage.readme import draft_readme
from metacheck.fair.metadata import _FAIR_repo_abstract_text, _FAIR_repo_authors, _FAIR_repo_funding
from metacheck.fair.rocrate import _rocrate_paper, _rocrate_references
from metacheck.papers.extraction import (
    enrichment_incomplete,
    extraction_banner_md,
    extraction_issues,
    field_state,
    field_unreliable,
    is_non_english,
    references_incomplete,
)
from metacheck.papers.tables import _paper_abstract, _paper_doi, _paper_notice
from metacheck.report.checklist import checklist_qmd
from metacheck.report.report import report_html, report_markdown, report_qmd
from metacheck.statout.match_table import _table_tests
from metacheck.stats.core import stats
from metacheck.text.extract import _p_extract, extract_eq, extract_p_values
from metacheck.text.extract_tests import extract_tests


def _make_paper(
    texts: list[str] | None = None,
    *,
    paper_id: str = "w3_test",
    info_extra: dict[str, Any] | None = None,
    extraction: dict[str, Any] | None = None,
    tables: dict[str, Any] | None = None,
) -> pc.Paper:
    p = pc.test_paper(texts or ["We ran an experiment."])
    p.paper_id = paper_id
    if info_extra:
        info = p.info.copy()
        for k, v in info_extra.items():
            info[k] = [v]
        p.info = info
    if extraction is not None:
        p["extraction"] = extraction
    if tables:
        for name, df in tables.items():
            p[name] = df
    return p


# ── Pillar 1: Extraction quality, abstention gating & report banner ──────────


def test_extraction_helpers_and_report_banners() -> None:
    clean = _make_paper()
    assert extraction_issues(clean) == []
    assert extraction_banner_md(clean) == ""
    assert not references_incomplete(clean)
    assert not enrichment_incomplete(clean)
    assert not is_non_english(clean)

    degraded = _make_paper(
        info_extra={"language": "de-DE"},
        extraction={
            "validation": {
                "promotable": False,
                "blocking": 1,
                "issues": [
                    {
                        "code": "VAL_BODY_EMPTY",
                        "severity": "error",
                        "blocking": True,
                        "message": "Body text short",
                    }
                ],
            },
            "diagnostics": {
                "text_quality": 0.45,
                "references_complete": False,
                "ref_seg_fallback_used": True,
            },
            "enrichment": {"complete": False, "refs_enriched": 4, "refs_total": 20},
            "fields": {
                "author": {"state": "abstained", "source": None, "issues": []},
                "funding": {"state": "failed", "source": "llm", "issues": []},
            },
            "warnings": [{"code": "OCR_PAGE_FAILED", "message": "Page 3 OCR timed out."}],
        },
        tables={
            "info_match": pd.DataFrame(
                [
                    {
                        "service": "crossref",
                        "score": 0.99,
                        "doi": "10.1234/fallback",
                        "title": "Matched Title",
                    }
                ]
            )
        },
    )
    assert field_state(degraded, "author") == "abstained"
    assert field_unreliable(degraded, "author")
    assert field_unreliable(degraded, "funding")
    assert not field_unreliable(degraded, "title")
    assert references_incomplete(degraded)
    assert enrichment_incomplete(degraded)
    assert is_non_english(degraded)

    codes = {i["code"] for i in extraction_issues(degraded)}
    assert {
        "VALIDATION_BLOCKING",
        "LOW_TEXT_QUALITY",
        "REFERENCES_INCOMPLETE",
        "REF_SEG_FALLBACK",
        "ENRICHMENT_INCOMPLETE",
        "FIELDS_FAILED",
        "FIELDS_ABSTAINED",
        "OCR_PAGE_FAILED",
        "NON_ENGLISH",
    } <= codes

    banner = extraction_banner_md(degraded)
    assert "Extraction Quality Notes" in banner
    assert "45%" in banner
    assert "4/20" in banner

    # Banner & info_match DOI fallback surface in qmd, html, markdown, and checklist reports
    out = pc.module_run(degraded, "marginal")
    qmd = report_qmd(out, degraded)
    html = report_html(out, degraded)
    md = report_markdown(out, degraded)
    chk = checklist_qmd(out, degraded)
    for rendered in (qmd, html, md, chk):
        assert "Extraction Quality Notes" in rendered
        assert "10.1234/fallback" in rendered


def test_author_check_abstention_gating_and_ror_and_role() -> None:
    # Abstained author extraction avoids false yellow blame
    abstained = _make_paper(
        extraction={"fields": {"author": {"state": "abstained", "source": None, "issues": []}}}
    )
    res_na = pc.module_run(abstained, "author_check")
    assert res_na.traffic_light == "na"
    assert "abstained" in res_na.summary_text

    # Declared affiliation.ror & author.role (base schema) are recognized
    good = _make_paper(
        tables={
            "author": pd.DataFrame(
                [
                    {
                        "author_id": 1,
                        "given": "Ada",
                        "family": "Lovelace",
                        "orcid": "0000-0002-1825-0097",
                        "corresponding": True,
                        "email": "ada@example.org",
                        "role": ["Conceptualization", "Methodology"],
                    }
                ]
            ),
            "affiliation": pd.DataFrame(
                [
                    {
                        "affiliation_id": 1,
                        "author_ids": [1],
                        "institution": "Analytical Institute",
                        "ror": "https://ror.org/012345678",
                    }
                ]
            ),
        }
    )
    res_ok = pc.module_run(good, "author_check")
    assert res_ok.traffic_light == "green"
    assert int(res_ok.table["ror_matched"].iloc[0]) == 1
    assert int(res_ok.table["credit_roles"].iloc[0]) == 2


# ── Pillar 2: Stats, p-values, effect sizes & multi-row tables ──────────────


def test_multirow_table_headers_for_p_values_and_match_table() -> None:
    contents = [
        ["Outcome", "Model 1", "Model 1", "Model 2", "Model 2"],
        ["Outcome", "t", "p", "t", "p"],
        ["Reaction time", "2.45", ".018", "3.10", "-.04"],
    ]
    p = _make_paper(
        ["Table 1 shows regression results."],
        tables={
            "table": pd.DataFrame(
                [
                    {
                        "table_id": 1,
                        "section_id": 1,
                        "text_id": 1,
                        "caption": "Regression models",
                        "header_rows": 2,
                        "html": "<table><thead><tr><th>Outcome</th><th colspan='2'>Model 1</th><th colspan='2'>Model 2</th></tr><tr><th>Outcome</th><th>t</th><th>p</th><th>t</th><th>p</th></tr></thead><tbody><tr><td>Reaction time</td><td>2.45</td><td>.018</td><td>3.10</td><td>-.04</td></tr></tbody></table>",
                        "contents": contents,
                    }
                ]
            )
        },
    )
    pv = extract_p_values(p)
    assert any(abs(v - 0.018) < 1e-6 for v in pv["p_value"].dropna().tolist())
    assert "table_cell" in set(pv["place"].tolist())

    # Negative p-value in table cell is caught by _p_extract(negative=True)
    neg = _p_extract(p, negative=True)
    assert any(abs(v - (-0.04)) < 1e-6 for v in neg["p_value"].dropna().tolist())

    # match_table honors header_rows=2 and parses data row 1 (not row 2 header as data!)
    tt = _table_tests(p)
    assert len(tt) == 1
    fams = [c["family"] for c in tt[0]["components"]]
    assert "t" in fams and "p" in fams


def test_footnote_place_and_formatted_text_stats_and_table_statcheck() -> None:
    tx = pd.DataFrame(
        {
            "text_id": pd.Series([1, 2, 3], dtype="Int64"),
            "paragraph_id": pd.Series([1, 2, 3], dtype="Int64"),
            "section_id": pd.Series([1, 1, 1], dtype="Int64"),
            "kind": pd.Series(["body", "body", "footnote"], dtype="string"),
            "text": pd.Series(
                [
                    "The chi-square test was significant, χ2(2) = 12.40, p = 2.0 × 10-3, with partial effect ηp2 = .18.",
                    "Comparison showed F(1, 48) = 9.50, p = .003, R2 = .17, gav = 0.89.",
                    "Note: * p < .05, ** p < .01.",
                ],
                dtype="string",
            ),
            "formatted": pd.Series(
                [
                    "The chi-square test was significant, &chi;<sup>2</sup>(2) = 12.40, <i>p</i> = 2.0 &times; 10<sup>-3</sup>, with partial effect &eta;<sub>p</sub><sup>2</sup> = .18.",
                    "Comparison showed <i>F</i>(1, 48) = 9.50, <i>p</i> = .003, <i>R</i><sup>2</sup> = .17, <i>g</i><sub>av</sub> = 0.89.",
                    None,
                ],
                dtype="string",
            ),
        }
    )
    p = _make_paper(
        tables={
            "text": tx,
            "section": pd.DataFrame(
                {
                    "section_id": pd.Series([1], dtype="Int64"),
                    "header": ["Results"],
                    "section_type": ["results"],
                }
            ),
            "footnote": pd.DataFrame(
                {
                    "footnote_id": pd.Series([1], dtype="Int64"),
                    "label": ["1"],
                    "text_id": pd.Series([3], dtype="Int64"),
                }
            ),
            "table": pd.DataFrame(
                [
                    {
                        "table_id": 1,
                        "section_id": 1,
                        "text_id": 1,
                        "contents": [["Model", "Test"], ["A", "t(28) = 2.50, p = .018"]],
                    }
                ]
            ),
        }
    )
    # Footnote place tagging
    pv = extract_p_values(p)
    fn_rows = pv[pv["text_id"] == 3]
    assert len(fn_rows) >= 1 and set(fn_rows["place"].tolist()) == {"footnote"}
    # Formatted scientific notation 10<sup>-3</sup> parsed cleanly as 0.002
    assert any(abs(v - 0.002) < 1e-6 for v in pv["p_value"].dropna().tolist())

    # Formatted effect sizes (ηp², R², g_av) recovered by extract_eq
    eq = extract_eq(p)
    lhs_vals = set(eq["lhs"].dropna().tolist())
    assert any("ηp" in s or "η" in s for s in lhs_vals)
    assert any("g_av" in s for s in lhs_vals)

    # Inline test in table.contents is checked when include_tables=True
    st = stats(p, include_tables=True)
    assert len(st) >= 2
    assert any("t(28)" in str(r) for r in st["raw"].tolist())


def test_extract_tests_uses_v13_stat_excludes_references_and_keeps_groups() -> None:
    p = _make_paper(
        tables={
            "text": pd.DataFrame(
                {
                    "text_id": pd.Series([1, 2], dtype="Int64"),
                    "paragraph_id": pd.Series([1, 2], dtype="Int64"),
                    "section_id": pd.Series([1, 2], dtype="Int64"),
                    "text": pd.Series(
                        [
                            "Study 1 found t(30) = 2.50, p = .018; Study 2 found t(40) = 3.10, p = .003.",
                            "Smith (2020) reported F(1, 20) = 5.00, p = .037 in the title.",
                        ],
                        dtype="string",
                    ),
                }
            ),
            "section": pd.DataFrame(
                {
                    "section_id": pd.Series([1, 2], dtype="Int64"),
                    "header": ["Results", "References"],
                    "section_type": ["results", "references"],
                }
            ),
            "stat": pd.DataFrame(
                [
                    {
                        "stat_id": 1,
                        "group_id": 1,
                        "text_id": 1,
                        "lhs": "t",
                        "df": "30",
                        "comp": "=",
                        "rhs": "2.50",
                    },
                    {
                        "stat_id": 2,
                        "group_id": 1,
                        "text_id": 1,
                        "lhs": "p",
                        "df": None,
                        "comp": "=",
                        "rhs": ".018",
                    },
                    {
                        "stat_id": 3,
                        "group_id": 2,
                        "text_id": 1,
                        "lhs": "t",
                        "df": "40",
                        "comp": "=",
                        "rhs": "3.10",
                    },
                    {
                        "stat_id": 4,
                        "group_id": 2,
                        "text_id": 1,
                        "lhs": "p",
                        "df": None,
                        "comp": "=",
                        "rhs": ".003",
                    },
                    {
                        "stat_id": 5,
                        "group_id": 3,
                        "text_id": 2,
                        "lhs": "F",
                        "df": "1, 20",
                        "comp": "=",
                        "rhs": "5.00",
                    },
                ]
            ),
        }
    )
    tests = extract_tests(p)
    assert len(tests) == 2
    assert set(tests["text_id"].tolist()) == {1}  # reference row excluded!


# ── Pillar 3: Reference modules ──────────────────────────────────────────────


def test_ref_accuracy_bib_author_in_press_multi_match_and_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from metacheck import utils

    monkeypatch.setattr(utils, "online", lambda *a, **k: False)
    p = _make_paper(
        tables={
            "text": pd.DataFrame(
                {
                    "text_id": pd.Series([1, 2], dtype="Int64"),
                    "paragraph_id": pd.Series([1, 2], dtype="Int64"),
                    "section_id": pd.Series([1, 1], dtype="Int64"),
                    "text": pd.Series(
                        [
                            "World Health Organization (in press). Global report. Health Journal.",
                            "Doe, J. (2020). Real study. Science.",
                        ],
                        dtype="string",
                    ),
                }
            ),
            "section": pd.DataFrame(
                {
                    "section_id": pd.Series([1], dtype="Int64"),
                    "header": ["References"],
                    "section_type": ["references"],
                }
            ),
            "bib": pd.DataFrame(
                [
                    {
                        "bib_id": 1,
                        "text_id": 1,
                        "doi": "10.1000/who",
                        "title": "Global report",
                        "year": 2020,
                        "authors": None,
                        "container": "Health Journal",
                        "is_in_press": True,
                    },
                    {
                        "bib_id": 2,
                        "text_id": 2,
                        "doi": "10.1000/doe",
                        "title": "Real study",
                        "year": 2020,
                        "authors": "Doe, J.",
                        "container": "Science",
                        "is_in_press": False,
                    },
                ]
            ),
            "bib_author": pd.DataFrame(
                [
                    {
                        "bib_author_id": 1,
                        "bib_id": 1,
                        "position": 1,
                        "family": None,
                        "given": None,
                        "literal": "World Health Organization",
                    }
                ]
            ),
            "bib_match": pd.DataFrame(
                [
                    {
                        "bib_id": 1,
                        "service": "datacite",
                        "score": 0.95,
                        "doi": "10.1000/who",
                        "title": "Global report",
                        "year": 2024,
                        "authors": [{"literal": "World Health Organization"}],
                        "container": "Health Journal",
                    },
                    # Lower-priority OpenAlex mismatch comes before Crossref exact match
                    {
                        "bib_id": 2,
                        "service": "openalex",
                        "score": 0.60,
                        "doi": "10.1000/wrong",
                        "title": "Wrong title",
                        "year": 1999,
                        "authors": [{"family": "Wrong"}],
                        "container": "Wrong Journal",
                    },
                    {
                        "bib_id": 2,
                        "service": "crossref",
                        "score": 0.99,
                        "doi": "10.1000/doe",
                        "title": "Real study",
                        "year": 2020,
                        "authors": [{"family": "Doe"}],
                        "container": "Science",
                    },
                ]
            ),
        },
        extraction={
            "enrichment": {
                "complete": False,
                "refs_enriched": 2,
                "refs_total": 5,
                "lookups": [{"bib_id": 99, "outcome": "doi_404", "registration_agency": "none"}],
            },
            "diagnostics": {
                "verification": [{"bib_id": 2, "service": "crossref", "volume": "disagree"}]
            },
        },
    )
    out = pc.module_run(p, "ref_accuracy")
    # WHO: bib_author + literal matched, is_in_press suppressed 2020 vs 2024 mismatch!
    # Doe: Crossref preferred over lower-priority OpenAlex row!
    assert out.traffic_light == "green"
    rep_str = " ".join(
        str(x) for x in (out.report if isinstance(out.report, list) else [out.report])
    )
    assert "did not complete" in rep_str
    assert "Unregistered DOIs" in rep_str
    assert "Locator verification" in rep_str


def test_ref_accuracy_title_search_respects_in_press_and_bib_author(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No-DOI title-search comparison must also honour bib.is_in_press and bib_author."""
    from metacheck import utils
    from metacheck.db import crossref as cr

    monkeypatch.setattr(utils, "online", lambda *a, **k: True)
    p = _make_paper(
        tables={
            "text": pd.DataFrame(
                {
                    "text_id": pd.Series([1], dtype="Int64"),
                    "paragraph_id": pd.Series([1], dtype="Int64"),
                    "section_id": pd.Series([1], dtype="Int64"),
                    "text": pd.Series(
                        ["World Health Organization (in press). Global Health Report. Lancet."],
                        dtype="string",
                    ),
                }
            ),
            "section": pd.DataFrame(
                {
                    "section_id": pd.Series([1], dtype="Int64"),
                    "header": ["References"],
                    "section_type": ["references"],
                }
            ),
            "bib": pd.DataFrame(
                [
                    {
                        "bib_id": 1,
                        "text_id": 1,
                        "doi": None,
                        "title": "Global Health Report",
                        "year": 2020,
                        "authors": None,
                        "container": "Lancet",
                        "is_in_press": True,
                    }
                ]
            ),
            "bib_author": pd.DataFrame(
                [
                    {
                        "bib_author_id": 1,
                        "bib_id": 1,
                        "position": 1,
                        "family": None,
                        "given": None,
                        "literal": "World Health Organization",
                    }
                ]
            ),
        }
    )
    empty_bm = pd.DataFrame(
        columns=["paper_id", "bib_id", "doi", "title", "year", "authors", "container", "score"]
    )
    empty_bm.attrs["looked_up"] = True
    p["bib_match"] = empty_bm

    monkeypatch.setattr(
        cr,
        "crossref_query",
        lambda refs, **_k: pd.DataFrame(
            {
                "ref": pd.array(list(refs), dtype="string"),
                "DOI": pd.array(["10.1000/who2024"], dtype="string"),
                "title": pd.array(["Global Health Report"], dtype="string"),
                "score": pd.array([95.0], dtype="float64"),
                "author": pd.Series([[{"literal": "World Health Organization"}]], dtype="object"),
                "year": pd.array([2024], dtype="Int64"),
                "type": pd.array(["journal-article"], dtype="string"),
                "container-title": pd.array(["Lancet"], dtype="string"),
                "error": pd.array([None], dtype="string"),
            }
        ),
    )
    out = pc.module_run(p, "ref_accuracy", semantic_scholar=False)
    assert bool(out.table["year_mismatch"].iloc[0]) is False
    assert bool(out.table["author_mismatch"].iloc[0]) is False
    assert bool(out.table["incoherent"].iloc[0]) is False


def test_accuracy_d176_and_d177_pinned_values() -> None:
    """Pin the exact D176 recovered tests and D177 diagnostic notes covered by expected.yaml."""
    root = Path(__file__).resolve().parents[2]
    preprint = pc.read(root / "upstream/metacheck/tests/testthat/fixtures/bibr12/preprint.json")
    es = pc.module_run(preprint, "stat_effect_size")
    assert es.summary_table["ttests_with_es"].tolist() == [49]
    assert len(es.table) == 121
    t_rows = es.table[es.table["test"] == "t-test"]
    by_text_id = set(zip(t_rows["text_id"].tolist(), t_rows["test_text"].tolist(), strict=True))
    assert (285, "t(97) = -3.37") in by_text_id
    assert (422, "t(491) = -2.79") in by_text_id

    expected_diag = {
        "PMC4383902.json": "6 of 23 inline citation candidate(s) were not linked",
        "preprint.json": "120 of 258 inline citation candidate(s) were not linked",
    }
    for name, needle in expected_diag.items():
        p = pc.read(root / "upstream/metacheck/tests/testthat/fixtures/bibr12" / name)
        rc = pc.module_run(p, "ref_consistency")
        rep = "\n".join(str(x) for x in (rc.report if isinstance(rc.report, list) else [rc.report]))
        assert needle in rep


def test_ref_consistency_incomplete_gating_and_citation_linking() -> None:
    p = _make_paper(
        info_extra={"ref_count": 10},
        extraction={
            "diagnostics": {
                "references_complete": False,
                "citation_linking": {
                    "candidates": [
                        {"accepted": False, "rejection_reasons": ["unknown_bib_id"]},
                        {"accepted": True, "rejection_reasons": []},
                    ]
                },
            }
        },
        tables={
            "text": pd.DataFrame(
                {
                    "text_id": pd.Series([1, 2], dtype="Int64"),
                    "paragraph_id": pd.Series([1, 2], dtype="Int64"),
                    "section_id": pd.Series([1, 2], dtype="Int64"),
                    "text": pd.Series(
                        ["Some text.", "Smith, A. (2020). Uncited work."], dtype="string"
                    ),
                }
            ),
            "section": pd.DataFrame(
                {
                    "section_id": pd.Series([1, 2], dtype="Int64"),
                    "header": ["Intro", "References"],
                    "section_type": ["intro", "references"],
                }
            ),
            "bib": pd.DataFrame(
                [{"bib_id": 1, "text_id": 2, "doi": None, "authors": "Smith, A.", "year": "2020"}]
            ),
            "xref": pd.DataFrame(
                {
                    "xref_id": pd.Series([], dtype="Int64"),
                    "target_id": pd.Series([], dtype="Int64"),
                    "xref_type": pd.Series([], dtype="string"),
                    "contents": pd.Series([], dtype="string"),
                    "text_id": pd.Series([], dtype="Int64"),
                }
            ),
        },
    )
    out = pc.module_run(p, "ref_consistency")
    assert out.traffic_light == "info"  # downgraded from yellow because references_complete=False
    rep_str = " ".join(str(x) for x in out.report)
    assert "flagged as incomplete" in rep_str
    assert "declares 10 references" in rep_str
    assert "Citation linking diagnostics" in rep_str


def test_ref_retraction_skips_own_notice_target() -> None:
    p = _make_paper(
        extraction={"enrichment": {"complete": False, "refs_enriched": 1, "refs_total": 3}},
        tables={
            "text": pd.DataFrame(
                {
                    "text_id": pd.Series([1], dtype="Int64"),
                    "paragraph_id": pd.Series([1], dtype="Int64"),
                    "section_id": pd.Series([1], dtype="Int64"),
                    "text": pd.Series(["Target retracted article."], dtype="string"),
                }
            ),
            "bib": pd.DataFrame([{"bib_id": 1, "text_id": 1, "doi": "10.1037/a0012345"}]),
            "related": pd.DataFrame(
                [
                    {
                        "related_id": 1,
                        "relation": "retracts",
                        "doi": "10.1037/a0012345",
                        "url": None,
                        "title": "Target",
                    }
                ]
            ),
        },
    )
    # Even if RetractionWatch returned that DOI, notice target is filtered out
    from unittest.mock import patch

    fake_rw = pd.DataFrame(
        {
            "doi": ["10.1037/a0012345"],
            "retractionwatch": ["Retraction"],
            "retraction_date": ["2020-01-01"],
        }
    )
    with patch("metacheck.modules.ref_retraction._rw_entries", return_value=fake_rw):
        out = pc.module_run(p, "ref_retraction")
    assert out.traffic_light == "na"
    assert len(out.table) == 0
    assert "incomplete" in str(out.report)


# ── Pillar 4: Structured metadata, match tables, ownership, FAIR, datapackage ─


def test_notice_related_and_statements_and_licenses_and_peer_review() -> None:
    # _paper_notice detects related(retracts)
    retraction_notice = _make_paper(
        tables={
            "related": pd.DataFrame(
                [
                    {
                        "related_id": 1,
                        "relation": "retracts",
                        "doi": "10.1000/orig",
                        "url": None,
                        "title": None,
                    }
                ]
            )
        }
    )
    assert _paper_notice(retraction_notice)[retraction_notice.paper_id] == "a retraction notice"

    # funding_check: info_match.funder (context only, #861) + section_type == "funding"
    f_paper = _make_paper(
        ["We ran a study."],
        info_extra={"doi": "10.1234/abc"},
        tables={
            "info_match": pd.DataFrame(
                [
                    {
                        "service": "crossref",
                        "doi": "10.1234/abc",
                        "score": 1.0,
                        "funder": [
                            {"name": "ERC", "doi": "10.13039/501100000781", "award": ["12345"]}
                        ],
                    }
                ]
            )
        },
    )
    f_out = pc.module_run(f_paper, "funding_check")
    assert f_out.traffic_light == "red"
    assert int(f_out.summary_table["funder_n"].iloc[0]) == 0
    assert f_out.matched_funders["funder"].tolist() == ["ERC"]

    # open_practices: info.open_practices_statement + author.role + info_match license_spdx
    op_paper = _make_paper(
        ["We studied memory."],
        info_extra={
            "doi": "10.1234/abc",
            "open_practices_statement": "All data are openly available at https://osf.io/xyz99/.",
        },
        tables={
            "author": pd.DataFrame(
                [{"author_id": 1, "given": "A", "family": "B", "role": ["Writing"]}]
            ),
            "info_match": pd.DataFrame(
                [
                    {
                        "service": "crossref",
                        "score": 1.0,
                        "doi": "10.1234/abc",
                        "license_spdx": "CC-BY-4.0",
                    }
                ]
            ),
        },
    )
    op_out = pc.module_run(op_paper, "open_practices")
    assert bool(op_out.summary_table["data_open"].iloc[0])
    assert bool(op_out.summary_table["contributions"].iloc[0])
    assert bool(op_out.summary_table["license_open"].iloc[0])

    # license_check: copyright_statement, info_match, and url CC badge
    lc_cp = _make_paper(info_extra={"copyright_statement": "© 2025 Author. All rights reserved."})
    assert pc.module_run(lc_cp, "license_check").traffic_light == "yellow"

    lc_im = _make_paper(
        info_extra={"doi": "10.1234/abc"},
        tables={
            "info_match": pd.DataFrame(
                [
                    {
                        "service": "crossref",
                        "score": 1.0,
                        "doi": "10.1234/abc",
                        "license_spdx": "CC-BY-4.0",
                    }
                ]
            )
        },
    )
    lc_im_out = pc.module_run(lc_im, "license_check")
    assert lc_im_out.traffic_light == "info"
    assert lc_im_out.table["found_by"].iloc[0] == "match"

    lc_url = _make_paper(
        tables={
            "url": pd.DataFrame(
                [
                    {
                        "url_id": 1,
                        "href": "https://creativecommons.org/licenses/by/4.0/",
                        "link_text": None,
                        "text_id": 1,
                    }
                ]
            )
        }
    )
    assert pc.module_run(lc_url, "license_check").traffic_light == "green"

    # peer_review: related(relation == "peer_review")
    pr_paper = _make_paper(
        tables={
            "related": pd.DataFrame(
                [
                    {
                        "related_id": 1,
                        "relation": "peer_review",
                        "doi": "10.1000/rev1",
                        "url": None,
                        "title": "Reviewer 1",
                    }
                ]
            )
        }
    )
    pr_out = pc.module_run(pr_paper, "peer_review", lookup=False)
    assert pr_out.traffic_light == "info"
    assert "related" in set(pr_out.table["source"].tolist())

    # coi_check: section_type == "coi"
    coi_paper = _make_paper(
        tables={
            "text": pd.DataFrame(
                {
                    "text_id": pd.Series([1], dtype="Int64"),
                    "paragraph_id": pd.Series([1], dtype="Int64"),
                    "section_id": pd.Series([1], dtype="Int64"),
                    "text": pd.Series(["The authors report nothing to declare."], dtype="string"),
                }
            ),
            "section": pd.DataFrame(
                {
                    "section_id": pd.Series([1], dtype="Int64"),
                    "header": ["Notes"],
                    "section_type": ["coi"],
                }
            ),
        }
    )
    assert pc.module_run(coi_paper, "coi_check").traffic_light == "green"

    # ethics_check: section_type == "ethics"
    eth_paper = _make_paper(
        tables={
            "text": pd.DataFrame(
                {
                    "text_id": pd.Series([1, 2], dtype="Int64"),
                    "paragraph_id": pd.Series([1, 2], dtype="Int64"),
                    "section_id": pd.Series([1, 2], dtype="Int64"),
                    "text": pd.Series(
                        [
                            "We recruited 80 human participants for an experiment.",
                            "Approved under protocol 42.",
                        ],
                        dtype="string",
                    ),
                }
            ),
            "section": pd.DataFrame(
                {
                    "section_id": pd.Series([1, 2], dtype="Int64"),
                    "header": ["Methods", "Committee"],
                    "section_type": ["method", "ethics"],
                }
            ),
        }
    )
    assert pc.module_run(eth_paper, "ethics_check").traffic_light == "green"

    # prereg_check: open_practices_statement + Registered Report subject
    pre_paper = _make_paper(
        ["We tested our hypothesis."],
        info_extra={
            "open_practices_statement": "This study was preregistered before data collection."
        },
        tables={
            "subject": pd.DataFrame(
                [
                    {
                        "subject_id": 1,
                        "scheme": "article-type",
                        "term": "Registered Report",
                        "code": None,
                    }
                ]
            )
        },
    )
    from metacheck.modules.prereg_check import _prereg_statements

    pre_out = pc.module_run(pre_paper, "prereg_check")
    assert bool(pre_out.summary_table["registered_report"].iloc[0])
    assert _prereg_statements(pre_paper)["prereg_claim"] == [True]


def test_ownership_supplements_and_fair_rocrate_integration() -> None:
    p = _make_paper(
        info_extra={
            "abstract": "Declared abstract from bibr metadata.",
            "published_date": "2024-03-15",
            "language": "en",
            "license_spdx": "CC-BY-4.0",
            "pmid": "12345678",
        },
        tables={
            "info_match": pd.DataFrame(
                [
                    {
                        "service": "crossref",
                        "score": 0.99,
                        "doi": "10.1234/own",
                        "title": "Matched Paper",
                    }
                ]
            ),
            "author": pd.DataFrame(
                [
                    {
                        "author_id": 1,
                        "given": None,
                        "family": None,
                        "literal": "Open Science Consortium",
                        "orcid": None,
                        "corresponding": False,
                        "email": None,
                    },
                    {
                        "author_id": 2,
                        "given": "Jane",
                        "family": "Doe",
                        "literal": None,
                        "orcid": "0000-0002-1825-0097",
                        "corresponding": True,
                        "email": "jane@uni.edu",
                    },
                ]
            ),
            "affiliation": pd.DataFrame(
                [
                    {
                        "affiliation_id": 1,
                        "author_ids": [2],
                        "institution": "Test University",
                        "ror": "https://ror.org/099999999",
                    }
                ]
            ),
            "funding": pd.DataFrame(
                [
                    {
                        "funding_id": 1,
                        "funder": "NWO",
                        "award_ids": ["016.Vidi.189"],
                        "funder_doi": None,
                    }
                ]
            ),
            "funding_match": pd.DataFrame(
                [
                    {
                        "funding_id": 1,
                        "service": "ror",
                        "service_id": "https://ror.org/04jsz6e67",
                        "funder_doi": "10.13039/501100003246",
                    }
                ]
            ),
            "supplement": pd.DataFrame(
                [{"supplement_id": 1, "label": "S1", "file_name": "data.csv"}]
            ),
            "text": pd.DataFrame(
                {
                    "text_id": pd.Series([1, 2], dtype="Int64"),
                    "paragraph_id": pd.Series([1, 2], dtype="Int64"),
                    "section_id": pd.Series([1, 2], dtype="Int64"),
                    "text": pd.Series(
                        ["Our data are deposited here.", "Dataset deposit."], dtype="string"
                    ),
                }
            ),
            "section": pd.DataFrame(
                {
                    "section_id": pd.Series([1, 2], dtype="Int64"),
                    "header": ["Data Availability", "References"],
                    "section_type": ["data_availability", "references"],
                }
            ),
            "url": pd.DataFrame(
                [
                    {
                        "url_id": 1,
                        "href": "https://osf.io/abc12/",
                        "link_text": "here",
                        "text_id": 1,
                        "table_id": None,
                    }
                ]
            ),
            "bib": pd.DataFrame(
                [
                    {
                        "bib_id": 1,
                        "text_id": 2,
                        "doi": None,
                        "url": "https://zenodo.org/records/1234567",
                        "authors": "Doe, J.",
                        "year": 2023,
                        "title": "Dataset",
                    }
                ]
            ),
            "bib_match": pd.DataFrame(
                [
                    {
                        "bib_id": 1,
                        "service": "datacite",
                        "score": 0.98,
                        "doi": "10.5281/zenodo.1234567",
                        "title": "Dataset",
                        "year": 2023,
                        "authors": [{"literal": "Open Science Consortium"}],
                    }
                ]
            ),
        },
    )

    assert _paper_doi(p) == "10.1234/own"
    assert _paper_abstract(p) == "Declared abstract from bibr metadata."

    # ownership.py: declared date (not max bib year!), abstract, ROR, anchor-text url context, bib.url
    facts = _own_paper_facts(p)
    assert facts["year"] == 2024.0
    assert str(facts["date"]) == "2024-03-15"
    assert facts["doi"] == "10.1234/own"
    assert "Declared abstract" in facts["abstract"]
    assert "https://ror.org/099999999" in facts["affiliations"]

    ctx = _own_text_context(p, ["https://osf.io/abc12/"])
    assert "deposited here" in str(ctx["context"].iloc[0])

    ref_links = _own_reference_links(p)
    assert len(ref_links) >= 1

    # supplements.py: uses info_match.doi fallback
    slinks = supplement_links(p)
    assert list(slinks["href"]) == ["https://doi.org/10.1234/own"]

    # FAIR + RO-Crate: abstract fallback, literal consortium author, ROR funder @id, ScholarlyArticle metadata, DataCite referenceSource
    assert "Declared abstract" in _FAIR_repo_abstract_text(p)
    au_df = _FAIR_repo_authors(p)
    assert "Open Science Consortium" in au_df["name"].tolist()
    funding = _FAIR_repo_funding(p, {})
    assert funding is not None and funding["funder_ids"] == ["https://ror.org/04jsz6e67"]
    refs = _rocrate_references(p, "https://doi.org/10.1234/own")
    assert refs["entities"][0]["metacheck:referenceSource"] == "DataCite"
    assert "Open Science Consortium" in refs["entities"][0]["author"]
    pl = _rocrate_paper(
        au_df, "https://doi.org/10.1234/own", "Matched Paper", funding, references=refs, paper=p
    )
    pe = pl["paper_entity"][0]
    assert pe["datePublished"] == "2024-03-15"
    assert pe["inLanguage"] == "en"
    assert pe["license"] == "CC-BY-4.0"
    assert "pubmed" in pe["sameAs"]
    assert pl["funders"][0]["@id"] == "https://ror.org/04jsz6e67"


def test_datapackage_animal_filter_and_readme_paper_prefill(tmp_path: Path) -> None:
    # Animal-only study is NOT falsely flagged as human_participants=True
    mice = _make_paper(
        ["Adult male C57BL/6 mice were housed in cages and sacrificed after perfusion."],
        info_extra={
            "ethics_statement": "All animal experiments were approved by the IACUC under ARRIVE guidelines."
        },
    )
    people, src = resolve_human_participants(None, mice)
    assert people is False and src == "paper"
    assert (
        abstract_hits(
            "Adult male C57BL/6 mice were housed in cages and sacrificed after perfusion."
        )
        is None
    )

    # Human study with ethics_statement IS detected as True
    humans = _make_paper(
        ["We analyzed response times."],
        info_extra={
            "ethics_statement": "Approved by the Institutional Review Board; all participants gave written informed consent."
        },
    )
    people_h, src_h = resolve_human_participants(None, humans)
    assert people_h is True and src_h == "paper"

    # Non-empirical review paper_type gives False
    review = _make_paper(
        ["Previous studies recruited participants."],
        info_extra={"paper_type": "review"},
    )
    assert resolve_human_participants(None, review) == (False, "paper")

    # draft_readme pre-fills from a real Paper, while stand-in papers stay placeholder-only
    (tmp_path / "data.csv").write_text("id,score\n1,10\n2,20\n", encoding="utf-8")
    real_paper = _make_paper(
        info_extra={
            "title": "Stroop Timing Study",
            "abstract": "We measured reaction times across 120 adults.",
            "doi": "10.1234/stroop",
            "journal": "Journal of Testing",
            "published_date": "2025-01-10",
            "license_spdx": "CC-BY-4.0",
        },
        tables={
            "author": pd.DataFrame(
                [
                    {
                        "author_id": 1,
                        "given": "Ada",
                        "family": "Lovelace",
                        "orcid": "0000-0002-1825-0097",
                        "corresponding": True,
                        "email": "ada@example.org",
                    }
                ]
            )
        },
    )
    stand_in = pc.paper()
    stand_in.info = pd.DataFrame({"title": ["my_folder"]})
    with open_package(tmp_path) as pkg:
        draft_with = draft_readme(pkg, paper=real_paper)
        draft_stand_in = draft_readme(pkg, paper=stand_in)
    assert "# Stroop Timing Study" in draft_with.text
    assert "We measured reaction times across 120 adults." in draft_with.text
    assert "Ada Lovelace" in draft_with.text
    assert "ada@example.org" in draft_with.text
    assert "CC-BY-4.0" in draft_with.text
    assert "# <" in draft_stand_in.text


def test_flattened_bibr_header_keeps_first_result_in_every_module() -> None:
    for version in ("12.7", "12.10", "13", 13, "13.0", "14.0"):
        p = _make_paper(
            ["Table 1. Regression models."],
            info_extra={"schema_version": version},
            tables={
                "table": pd.DataFrame(
                    [
                        {
                            "table_id": 1,
                            "section_id": 1,
                            "text_id": 1,
                            "caption": "Regression models",
                            "header_rows": 2,
                            "contents": [
                                ["Variable", "Model / t", "Model / p"],
                                ["Speed", "2.45", ".018"],
                                ["Accuracy", "1.25", ".214"],
                            ],
                        }
                    ]
                )
            },
        )
        assert extract_p_values(p)["p_value"].tolist() == [0.018, 0.214]
        assert len(_table_tests(p)) == 2
        assert p.table["header_rows"].tolist() == [2]


def test_the_columns_below_the_title_p_value_hold_p_values() -> None:
    p = _make_paper(
        ["Table 1. Effect of cutting height."],
        info_extra={"schema_version": "13.0"},
        tables={
            "table": pd.DataFrame(
                [
                    {
                        "table_id": 1,
                        "section_id": 1,
                        "text_id": 1,
                        "caption": "Effect of cutting height",
                        "header_rows": 2,
                        "contents": [
                            ["Item", "Height / 1", "P-value / Cut", "P-value / Linear"],
                            ["Dry matter", "249.3", "0.017", "<0.001"],
                            ["Protein", "89.6", "0.405", "0.003"],
                        ],
                    }
                ]
            )
        },
    )
    x = extract_p_values(p)
    assert x["p_value"].tolist() == [0.017, 0.001, 0.405, 0.003]
    assert x["p_comp"].tolist() == ["=", "<", "=", "="]
    assert len(_table_tests(p)) == 2


def test_header_depth_handles_int_ids_duplicate_ids_and_unflattened_jats() -> None:
    from metacheck.papers.model import PaperList

    # 1. Integer paper_id in PaperList still resolves flattened bibr headers.
    p_int = _make_paper(
        ["Table 1. Results."],
        info_extra={"schema_version": "13.0"},
        tables={
            "table": pd.DataFrame(
                [
                    {
                        "table_id": 1,
                        "section_id": 1,
                        "text_id": 1,
                        "caption": "Results",
                        "header_rows": 2,
                        "contents": [["Var", "M / p"], ["X", ".011"]],
                    }
                ]
            )
        },
    )
    p_int["paper_id"] = 123
    pv_int = extract_p_values(PaperList([p_int]))
    assert pv_int["p_value"].tolist() == [0.011]

    # 2. Duplicate paper_id with mixed schemas aligns by row position, not by ID.
    p_raw = _make_paper(
        ["Table 1. Raw."],
        info_extra={"schema_version": "12.5"},
        tables={
            "table": pd.DataFrame(
                [
                    {
                        "table_id": 1,
                        "section_id": 1,
                        "text_id": 1,
                        "caption": "Raw",
                        "header_rows": 2,
                        "contents": [
                            ["Var", "Model"],
                            ["Var", "p"],
                            ["X", ".021"],
                        ],
                    }
                ]
            )
        },
    )
    p_raw["paper_id"] = "dup"
    p_flat = _make_paper(
        ["Table 1. Flat."],
        info_extra={"schema_version": "13.0"},
        tables={
            "table": pd.DataFrame(
                [
                    {
                        "table_id": 1,
                        "section_id": 1,
                        "text_id": 1,
                        "caption": "Flat",
                        "header_rows": 2,
                        "contents": [
                            ["Var", "Model / p"],
                            ["X", ".032"],
                        ],
                    }
                ]
            )
        },
    )
    p_flat["paper_id"] = "dup"
    pv_dup = extract_p_values(PaperList([p_raw, p_flat]))
    assert sorted(pv_dup["p_value"].dropna().tolist()) == [0.021, 0.032]

    # 3. JATS-extras fallback: schema_version=12.6 with unflattened contents matching HTML <tr> count.
    p_jats_unflat = _make_paper(
        ["Table 1. Unflattened JATS fallback."],
        info_extra={"schema_version": "12.6"},
        tables={
            "table": pd.DataFrame(
                [
                    {
                        "table_id": 1,
                        "section_id": 1,
                        "text_id": 1,
                        "caption": "Unflattened JATS fallback",
                        "header_rows": 2,
                        "html": (
                            "<table><thead><tr><th>Var</th><th>Model</th></tr>"
                            "<tr><th>Var</th><th>p</th></tr></thead>"
                            "<tbody><tr><td>X</td><td>.043</td></tr></tbody></table>"
                        ),
                        "contents": [
                            ["Var", "Model"],
                            ["Var", "p"],
                            ["X", ".043"],
                        ],
                    }
                ]
            )
        },
    )
    assert extract_p_values(p_jats_unflat)["p_value"].tolist() == [0.043]
    assert len(_table_tests(p_jats_unflat)) == 1


def test_read_bibr12_repairs_legacy_pdfium_ufffe_in_tables(tmp_path) -> None:
    import json

    from metacheck.io.bibr12 import read_bibr12

    payload = {
        "schema_version": "12.7",
        "metadata": {"title": "Legacy hyphen"},
        "text": [{"text_id": 1, "section_id": 1, "text": "Table 1."}],
        "table": [
            {
                "table_id": 1,
                "section_id": 1,
                "text_id": 1,
                "html": "<table><tr><th>p\ufffevalue</th></tr></table>",
                "contents": [["well\ufffebeing", "p\ufffevalue"], ["\u22122", ".041"]],
            }
        ],
    }
    path = tmp_path / "legacy_ufffe.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    p = read_bibr12(path)
    assert p.table["html"].iloc[0] == "<table><tr><th>p-value</th></tr></table>"
    assert p.table["contents"].iloc[0] == [["well-being", "p-value"], ["\u22122", ".041"]]
    assert extract_p_values(p)["p_value"].tolist() == [0.041]
