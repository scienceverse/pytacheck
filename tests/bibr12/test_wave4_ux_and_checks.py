"""Wave 4 tests: page locations & PDF highlights, live ProgressTracker, ai_disclosure_check,
figure/table accessibility & completeness, and BibTeX/RIS/CSL-JSON reference export."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pandas as pd

import metacheck as pc
from metacheck import cli
from metacheck.app import bibr as app_bibr
from metacheck.app import checks as app_checks
from metacheck.app import progress as app_progress
from metacheck.io.bibr import CallbackProgress, CliBibrProgress
from metacheck.papers.citations import (
    expand_page_range,
    export_references,
    paper_to_bibtex,
    paper_to_csl_json,
    paper_to_ris,
)
from metacheck.papers.locations import (
    attach_page_numbers,
    float_page_map,
    float_regions,
    page_number_map,
    pdf_highlights,
    region_map,
)
from metacheck.report.report import report_html


def _make_paper(
    texts: list[str] | None = None,
    *,
    paper_id: str = "w4_test",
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


# ── Pillar 1: Page numbers & opt-in include_region_meta PDF highlighting ─────


def test_page_locations_and_pdf_highlights_and_html_embed() -> None:
    p = _make_paper(
        tables={
            "text": pd.DataFrame(
                {
                    "text_id": pd.Series([1, 2], dtype="Int64"),
                    "paragraph_id": pd.Series([1, 2], dtype="Int64"),
                    "section_id": pd.Series([1, 1], dtype="Int64"),
                    "page_number": pd.Series([2, 4], dtype="Int64"),
                    "text": pd.Series(
                        [
                            "The effect was marginally significant (p = .07).",
                            "See Figure 1 for the plot.",
                        ],
                        dtype="string",
                    ),
                }
            ),
            "section": pd.DataFrame(
                {
                    "section_id": pd.Series([1], dtype="Int64"),
                    "header": ["Results"],
                    "section_type": ["results"],
                }
            ),
            "figure": pd.DataFrame(
                [
                    {
                        "figure_id": 1,
                        "label": "1",
                        "text_id": 2,
                        "caption": "Figure 1. Outcome plot.",
                        "page_number": 5,
                    }
                ]
            ),
        },
        extraction={
            "pages": [
                {"page_number": 2, "width": 600.0, "height": 800.0},
                {"page_number": 5, "width": 600.0, "height": 800.0},
            ],
            "text_regions": [
                {
                    "text_id": 1,
                    "page_number": 2,
                    "bbox": [60.0, 200.0, 540.0, 240.0],
                    "region_type": "text",
                }
            ],
            "float_parts": [
                {
                    "object_type": "figure",
                    "object_id": 1,
                    "part_index": 1,
                    "page_number": 5,
                    "bbox": [120.0, 100.0, 480.0, 400.0],
                }
            ],
        },
    )

    assert page_number_map(p) == {("w4_test", 1): 2, ("w4_test", 2): 4}
    assert float_page_map(p) == {("w4_test", "figure", 1): 5}
    rmap = region_map(p)
    assert rmap[("w4_test", 1)]["norm_bbox"] == [0.1, 0.25, 0.9, 0.3]
    freg = float_regions(p)
    assert freg[("w4_test", "figure", 1)][0]["norm_bbox"] == [0.2, 0.125, 0.8, 0.5]

    mo = pc.module_run(p, "marginal")
    enriched = attach_page_numbers(mo.table, p, include_bbox=True)
    assert enriched["page_number"].tolist() == [2]
    assert enriched["bbox"].tolist() == [[60.0, 200.0, 540.0, 240.0]]
    assert enriched["norm_bbox"].tolist() == [[0.1, 0.25, 0.9, 0.3]]

    # Top-level exports resolve
    assert pc.attach_page_numbers is attach_page_numbers
    assert pc.pdf_highlights is pdf_highlights

    # pdf_highlights works on ModuleOutput and ReportOutput (including float_parts!)
    rep_out = pc.report_module_run(p, ["marginal", "figure_table_refs"])
    hl = pdf_highlights(rep_out, p)
    by_mod = {h["module"]: h for h in hl}
    assert by_mod["marginal"]["page_number"] == 2
    assert by_mod["marginal"]["norm_bbox"] == [0.1, 0.25, 0.9, 0.3]
    assert by_mod["figure_table_refs"]["page_number"] == 5
    assert by_mod["figure_table_refs"]["bbox"] == [120.0, 100.0, 480.0, 400.0]

    # Opt-in include_highlights embeds JSON script block; default omits it
    html_plain = report_html(rep_out, p)
    assert 'id="mc-pdf-highlights"' not in html_plain
    html_hl = report_html(rep_out, p, include_highlights=True)
    m = re.search(
        r'<script type="application/json" id="mc-pdf-highlights">(.*?)</script>',
        html_hl,
        re.DOTALL,
    )
    assert m is not None
    embedded = json.loads(m.group(1))
    assert any(item["module"] == "marginal" and item["page_number"] == 2 for item in embedded)


# ── Pillar 2: Live ProgressTracker in app & CLI ──────────────────────────────


def test_callback_progress_and_app_steps_and_cli_progress(tmp_path: Path) -> None:
    now = [100.0]
    steps = app_progress.Steps(
        "paper.pdf",
        [("read", "Read"), ("extract", "Extract"), ("checks", "Checks")],
        {"extract": app_progress.NO_BAR["bibr"]},
        clock=lambda: now[0],
    )
    # Remote polling with fraction=0.0 stays a moving bar (fraction=None)
    steps(0.0, "Extracting with bibr: waiting in its queue")
    assert steps.steps[1].fraction is None
    assert "Waiting in its queue" in steps.steps[1].detail

    # Live bibr ProgressTracker drives smooth fraction > 0 and OCR region counts!
    tracker = app_progress.bibr_progress_tracker(
        steps, stages=["validate", "layout", "ocr", "parse", "export"]
    )
    assert isinstance(tracker, CallbackProgress)
    tracker.stage_start("layout")
    assert steps.steps[1].fraction is not None and 0.2 <= steps.steps[1].fraction < 0.4
    assert "Analyzing layout" in steps.steps[1].detail

    tracker.ocr_start(4)
    tracker.ocr_region_done()
    tracker.ocr_region_done()
    assert "2/4 regions" in steps.steps[1].detail
    assert steps.steps[1].fraction is not None and abs(steps.steps[1].fraction - 0.5) < 1e-6
    tracker.ocr_end()
    tracker.stage_end("export")
    assert steps.steps[1].fraction == 1.0

    # CliBibrProgress handles the full stage/OCR lifecycle cleanly
    cli_prog = CliBibrProgress(stages=["validate", "ocr", "export"])
    cli_prog.stage_start("validate", "paper.pdf")
    cli_prog.stage_end("validate")
    cli_prog.ocr_start(2)
    cli_prog.ocr_region_done()
    cli_prog.ocr_region_done()
    cli_prog.ocr_end()
    cli_prog.stage_end("export")

    # app_bibr.chew_pdf forwards CallbackProgress into io.bibr.chew
    ticks: list[tuple[float, str]] = []
    fake_paper = _make_paper(paper_id="local_pdf")

    def fake_chew(path: Any, **kwargs: Any) -> pc.Paper:
        prog = kwargs.get("progress")
        assert isinstance(prog, CallbackProgress)
        prog.stage_start("layout")
        prog.stage_end("layout")
        return fake_paper

    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    with patch("metacheck.io.bibr.chew", side_effect=fake_chew):
        written = app_bibr.chew_pdf(
            pdf, tmp_path / "out", progress=lambda f, t: ticks.append((f, t))
        )
    assert written.exists()
    assert len(ticks) == 2 and ticks[-1][0] > 0.0


def test_cli_read_include_region_meta_flag(tmp_path: Path) -> None:
    seen_opts: list[Any] = []
    fake_paper = _make_paper(paper_id="cli_pdf")

    def fake_read(path: Any, *, bibr_options: Any = None, **kwargs: Any) -> pc.Paper:
        seen_opts.append(bibr_options)
        return fake_paper

    out_json = tmp_path / "out.json"
    with patch("metacheck.io.read.read", side_effect=fake_read):
        rc = cli.main(
            ["read", str(tmp_path / "x.pdf"), "--include-region-meta", "-o", str(out_json)]
        )
    assert rc == 0
    assert out_json.exists()
    assert seen_opts and seen_opts[0]["include_region_meta"] is True


# ── Pillar 3: ai_disclosure_check & figure/table accessibility/completeness ──


def test_ai_disclosure_check_cascade_and_registration() -> None:
    # Registered in module_list, status_table, and app.checks
    assert "ai_disclosure_check" in pc.module_list()["name"].tolist()
    assert "ai_disclosure_check" in app_checks.FAST_OFFLINE

    # 1. bibr info.ai_statement (declared use)
    p_used = _make_paper(
        info_extra={
            "ai_statement": "During manuscript preparation, we used ChatGPT (GPT-4) to improve readability."
        }
    )
    r_used = pc.module_run(p_used, "ai_disclosure_check")
    assert r_used.traffic_light == "green"
    assert r_used.table["found_by"].iloc[0] == "bibr"
    assert r_used.table["ai_use"].iloc[0] == "used"
    assert "ChatGPT" in str(r_used.table["tools"].iloc[0])
    assert "GPT-4" in str(r_used.table["tools"].iloc[0])

    # 2. Dedicated section ("Use of AI") declaring non-use
    p_none = _make_paper(
        tables={
            "text": pd.DataFrame(
                {
                    "text_id": pd.Series([1], dtype="Int64"),
                    "paragraph_id": pd.Series([1], dtype="Int64"),
                    "section_id": pd.Series([1], dtype="Int64"),
                    "page_number": pd.Series([7], dtype="Int64"),
                    "text": pd.Series(
                        ["No generative AI tools were used in writing this paper."], dtype="string"
                    ),
                }
            ),
            "section": pd.DataFrame(
                {
                    "section_id": pd.Series([1], dtype="Int64"),
                    "header": ["Use of AI"],
                    "section_type": ["appendix"],
                }
            ),
        }
    )
    r_none = pc.module_run(p_none, "ai_disclosure_check")
    assert r_none.traffic_light == "green"
    assert r_none.table["found_by"].iloc[0] == "section"
    assert r_none.table["ai_use"].iloc[0] == "none"
    assert int(r_none.table["page_number"].iloc[0]) == 7

    # 3. Running-text passing mention without formal disclosure -> info
    p_mention = _make_paper(
        ["Participants interacted with ChatGPT during the conversational task."]
    )
    r_mention = pc.module_run(p_mention, "ai_disclosure_check")
    assert r_mention.traffic_light == "info"
    assert r_mention.table["ai_use"].iloc[0] == "mentioned"
    assert not bool(r_mention.summary_table["ai_disclosed"].iloc[0])

    # 4. Paper with no AI disclosure or tool mention -> na
    p_clean = _make_paper(["Reaction times were analyzed with linear mixed models."])
    r_clean = pc.module_run(p_clean, "ai_disclosure_check")
    assert r_clean.traffic_light == "na"
    assert len(r_clean.table) == 0


def test_figure_table_refs_accessibility_completeness_and_extra_elements() -> None:
    p = _make_paper(
        info_extra={"figure_count": 3, "table_count": 1},
        tables={
            "text": pd.DataFrame(
                {
                    "text_id": pd.Series([1, 2], dtype="Int64"),
                    "paragraph_id": pd.Series([1, 2], dtype="Int64"),
                    "section_id": pd.Series([1, 1], dtype="Int64"),
                    "page_number": pd.Series([3, 4], dtype="Int64"),
                    "text": pd.Series(
                        ["See Figure 1, Table 1, and Equation 1.", "Figure 2 caption."],
                        dtype="string",
                    ),
                }
            ),
            "section": pd.DataFrame(
                {
                    "section_id": pd.Series([1], dtype="Int64"),
                    "header": ["Results"],
                    "section_type": ["results"],
                }
            ),
            "figure": pd.DataFrame(
                [
                    {
                        "figure_id": 1,
                        "label": "1",
                        "text_id": 1,
                        "caption": "Fig 1",
                        "page_number": 3,
                        "alt_text": "Bar chart of reaction times.",
                    },
                    {
                        "figure_id": 2,
                        "label": "2",
                        "text_id": 2,
                        "caption": "Fig 2",
                        "page_number": 4,
                        "alt_text": None,
                    },
                ]
            ),
            "table": pd.DataFrame(
                [
                    {
                        "table_id": 1,
                        "label": "1",
                        "text_id": 1,
                        "caption": "Table 1",
                        "page_number": 3,
                    }
                ]
            ),
            "supplement": pd.DataFrame(
                [{"supplement_id": 1, "label": "S1", "caption": "Extra tables"}]
            ),
            "footnote": pd.DataFrame([{"footnote_id": 1, "label": "1", "text_id": 2}]),
            "equation": pd.DataFrame(
                [
                    {"equation_id": 1, "label": "(1)", "latex": "y = a + bx"},
                    {"equation_id": 2, "label": None, "latex": "x > 0"},  # unlabeled -> skipped
                ]
            ),
            "xref": pd.DataFrame(
                [
                    {"xref_id": 1, "target_id": 1, "xref_type": "figure", "text_id": 1},
                    {"xref_id": 2, "target_id": 2, "xref_type": "figure", "text_id": 1},
                    {"xref_id": 3, "target_id": 1, "xref_type": "table", "text_id": 1},
                    {"xref_id": 4, "target_id": 1, "xref_type": "equation", "text_id": 1},
                ]
            ),
        },
    )
    out = pc.module_run(p, "figure_table_refs")
    assert out.traffic_light == "green"
    assert out.table["page_number"].tolist() == [3, 4, 3]
    assert out.table["has_alt_text"].tolist()[:2] == [True, False]
    comp = out["completeness"]
    assert comp["alt_text_present"] == 1
    assert comp["alt_text_missing"] == 1
    assert comp["count_mismatches"] == [
        {"paper_id": "w4_test", "kind": "figure", "declared": 3, "extracted": 2}
    ]
    # Supplement S1 & Footnote 1 unreferenced; labeled Equation (1) referenced; unlabeled skipped
    extra = out["extra_elements"]
    assert len(extra) == 3
    assert comp["extra_unreferenced"] == 2
    assert "Accessibility" in out.report
    assert "Completeness" in out.report
    assert "Other unreferenced elements" in out.report


# ── Pillar 4: BibTeX / RIS / CSL-JSON reference export & CLI refs ───────────


def test_reference_export_bibtex_ris_csl_json_and_cli(tmp_path: Path, capsys: Any) -> None:
    assert expand_page_range("1267", "89") == ("1267", "1289")
    assert expand_page_range("e01234", "e01234") == ("e01234", None)

    p = _make_paper(
        tables={
            "bib": pd.DataFrame(
                [
                    {
                        "bib_id": 1,
                        "bib_type": "journal_article",
                        "authors": "Müller, A.; Doe, J. et al.",
                        "title": "A 100% Fast & Accurate Study",
                        "container": "Journal of Testing",
                        "year": 2020,
                        "volume": "12",
                        "issue": "3",
                        "first_page": "1267",
                        "last_page": "89",
                        "doi": "https://doi.org/10.1234/first",
                    },
                    {
                        "bib_id": 2,
                        "bib_type": "report",
                        "authors": None,
                        "title": "Global Health Report",
                        "container": None,
                        "year": 2020,
                        "publisher": "WHO Press",
                        "doi": None,
                        "url": "https://who.int/report",
                    },
                ]
            ),
            "bib_author": pd.DataFrame(
                [
                    {
                        "bib_author_id": 1,
                        "bib_id": 1,
                        "position": 1,
                        "family": "Müller",
                        "given": "A.",
                        "literal": None,
                    },
                    {
                        "bib_author_id": 2,
                        "bib_id": 1,
                        "position": 2,
                        "family": "Doe",
                        "given": "J.",
                        "literal": None,
                    },
                    {
                        "bib_author_id": 3,
                        "bib_id": 2,
                        "position": 1,
                        "family": None,
                        "given": None,
                        "literal": "World Health Organization",
                    },
                ]
            ),
            "bib_match": pd.DataFrame(
                [
                    {
                        "bib_id": 2,
                        "service": "crossref",
                        "score": 0.99,
                        "doi": "10.9999/who.2020",
                        "title": "Global Health Report (Verified)",
                        "year": 2020,
                        "authors": [{"literal": "World Health Organization"}],
                    }
                ]
            ),
        }
    )

    bib_printed = paper_to_bibtex(p, prefer="printed")
    assert "@article{Muller2020," in bib_printed
    assert r"A 100\% Fast \& Accurate Study" in bib_printed
    assert "pages = {1267--1289}" in bib_printed
    assert "and others" in bib_printed
    assert "author = {{World Health Organization}}" in bib_printed
    assert "10.9999/who.2020" not in bib_printed  # printed mode does not inject matched DOI

    bib_record = paper_to_bibtex(p, prefer="record")
    assert "doi = {10.9999/who.2020}" in bib_record
    assert "Global Health Report (Verified)" in bib_record

    ris = paper_to_ris(p, prefer="printed")
    assert "TY  - JOUR" in ris
    assert "AU  - Müller, A." in ris
    assert "SP  - 1267" in ris and "EP  - 1289" in ris
    assert "TY  - RPRT" in ris and "AU  - World Health Organization" in ris

    csl = paper_to_csl_json(p, prefer="record")
    assert len(csl) == 2
    assert csl[0]["type"] == "article-journal"
    assert csl[0]["page"] == "1267-1289"
    assert csl[0]["DOI"] == "10.1234/first"
    assert csl[1]["DOI"] == "10.9999/who.2020"
    assert csl[1]["author"] == [{"literal": "World Health Organization"}]

    # export_references auto-infers format from path suffix and writes files
    ris_path = tmp_path / "out.ris"
    written_ris = export_references(p, path=ris_path)
    assert ris_path.read_text(encoding="utf-8") == written_ris and "TY  - JOUR" in written_ris

    csl_path = tmp_path / "out.json"
    export_references(p, path=csl_path, prefer="record")
    assert len(json.loads(csl_path.read_text(encoding="utf-8"))) == 2

    # CLI `pytacheck refs` to stdout and file
    paper_json = tmp_path / "paper.json"
    pc.paper_write(p, paper_json.stem, paper_json.parent)
    rc = cli.main(["refs", str(paper_json), "-f", "bibtex"])
    assert rc == 0
    assert "@article{Muller2020," in capsys.readouterr().out

    out_bib = tmp_path / "refs.bib"
    rc2 = cli.main(["refs", str(paper_json), "-o", str(out_bib), "--prefer", "record"])
    assert rc2 == 0
    assert "10.9999/who.2020" in out_bib.read_text(encoding="utf-8")

    # Extended fields: editors, pmid, arxiv, is_in_press, $, verbatim URL/DOI, check_note
    p_ext = _make_paper(
        tables={
            "bib": pd.DataFrame(
                [
                    {
                        "bib_id": 1,
                        "bib_type": "conference_paper",
                        "authors": "Smith, J.",
                        "editors": "Lee, K.",
                        "title": "Cost is $50 & Rising",
                        "container": "Proc. Conf.",
                        "year": None,
                        "is_in_press": True,
                        "pmid": "12345678",
                        "arxiv": "2601.00001",
                        "doi": "10.1000/a{b}",
                        "url": "https://example.org/p?a=1&b=2",
                        "note": "Printed note",
                    }
                ]
            ),
            "bib_check": pd.DataFrame(
                [
                    {
                        "bib_id": 1,
                        "service": "crossref",
                        "status": "doi_unregistered",
                    }
                ]
            ),
        }
    )
    bib_ext = paper_to_bibtex(p_ext)
    assert "@inproceedings{Smithinpress," in bib_ext
    assert r"Cost is \$50 \& Rising" in bib_ext
    assert "editor = {Lee, K.}" in bib_ext
    assert "booktitle = {Proc. Conf.}" in bib_ext
    assert "doi = {10.1000/a%7Bb%7D}" in bib_ext
    assert "eprint = {2601.00001}" in bib_ext
    assert "pubstate = {inpress}" in bib_ext
    assert "doi.org says the printed DOI does not exist" in bib_ext
    assert "doi.org says the printed DOI does not exist" not in paper_to_bibtex(
        p_ext, check_note=False
    )
    ris_ext = paper_to_ris(p_ext)
    assert "ED  - Lee, K." in ris_ext
    assert "N1  - PMID: 12345678" in ris_ext
    assert "N1  - arXiv: 2601.00001" in ris_ext
    csl_ext = paper_to_csl_json(p_ext)
    assert csl_ext[0]["status"] == "in press"
    assert csl_ext[0]["PMID"] == "12345678"
    assert csl_ext[0]["citation-key"] == "Smithinpress"
