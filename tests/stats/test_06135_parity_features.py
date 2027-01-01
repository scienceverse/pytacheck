"""Focused unit tests for metacheck 0.6.1.34/0.6.1.35 parity features."""

from __future__ import annotations

import pandas as pd
import pytest

import metacheck as pc
from metacheck.module import module_run


def test_stat_p_nonsig_p_le_1_and_much_less_than() -> None:
    paper = pc.test_paper(
        [
            "Impossible p = 1.45 should not be counted as a p-value.",
            "Very small p ≪ .001 is significant, not non-significant.",
            "Boundary p = .12 is non-significant.",
        ]
    )
    out = module_run(paper, "stat_p_nonsig")
    assert out.traffic_light == "yellow"
    assert len(out.table) == 1
    assert out.table["p_value"].iloc[0] == pytest.approx(0.12)


def test_stat_p_nonsig_llm_judging_clear_vs_possible(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_llm(**kwargs: object) -> pd.DataFrame:
        # Mark every judged sentence as misinterpreting non-significance as absence of effect
        df = kwargs["text"].copy()
        n = len(df)
        df["reported_result"] = [
            "did not differ" if "differ" in s else "showed no effect" for s in df["sentence"]
        ]
        df["conclusion"] = [""] * n
        df["about_statistic_of_interest"] = [True] * n
        df["claim_form"] = ["absence"] * n
        df["out_of_scope"] = [False] * n
        df["explanation"] = ["Claims absence of effect from p > .05."] * n
        df["confidence"] = [0.95] * n
        df.attrs["llm"] = {"model": "openai/gpt-4o-mini"}
        return df

    monkeypatch.setattr("metacheck.llm.core.llm", fake_llm)
    monkeypatch.setattr("metacheck.llm.core.llm_model", lambda *a, **k: "openai/gpt-4o-mini")

    # Clear misinterpretation (no significance word in sentence -> red)
    p_clear = pc.test_paper(["Men and women did not differ in height (p = .34)."])
    out_clear = module_run(p_clear, "stat_p_nonsig", llm=True)
    assert out_clear.traffic_light == "red"
    assert out_clear.table["certainty"].iloc[0] == "clear"

    # Possible misinterpretation ("significant" in sentence but after claim so does not carry over -> yellow)
    p_poss = pc.test_paper(
        ["Gender showed no effect (p = .34), whereas age was significant (p = .01)."]
    )
    out_poss = module_run(p_poss, "stat_p_nonsig", llm=True)
    assert out_poss.traffic_light == "yellow"
    assert out_poss.table["certainty"].iloc[0] == "possible"


def test_stat_check_sphericity_corrected_fit_and_permanova() -> None:
    # Greenhouse-Geisser sphericity-corrected F-test where uncorrected df would disagree
    p_gg = pc.test_paper(
        [
            "Greenhouse-Geisser corrections were applied when sphericity was violated. "
            "There was a main effect, F(3, 57) = 3.20, p = .048."
        ]
    )
    out_gg = module_run(p_gg, "stat_check")
    assert out_gg.table is not None and len(out_gg.table) == 1
    assert "correction for sphericity" in str(out_gg.table["note"].iloc[0])

    # Bonferroni-corrected p-value sets corrected_fit=True
    p_bonf = pc.test_paper(["After Bonferroni correction across 4 tests, t(20) = 2.50, p = .085."])
    out_bonf = module_run(p_bonf, "stat_check")
    assert out_bonf.table is not None and len(out_bonf.table) == 1
    assert bool(out_bonf.table["corrected_fit"].iloc[0]) is True

    # PERMANOVA pseudo-F is excluded from parametric statcheck inconsistency checks
    p_perm = pc.test_paper(["PERMANOVA revealed community differences, F(2, 30) = 4.10, p = .001."])
    out_perm = module_run(p_perm, "stat_check")
    assert out_perm.table is None or len(out_perm.table) == 0


def test_ref_consistency_unlinked_hyphenated_surname_and_undated() -> None:
    p = pc.Paper(
        "rc_test",
        info=pd.DataFrame([{"paper_id": "rc_test", "schema_version": "13.0"}]),
        section=pd.DataFrame(
            [
                {"section_id": 1, "header": "Intro", "section_type": "intro"},
                {"section_id": 2, "header": "References", "section_type": "references"},
            ]
        ),
        text=pd.DataFrame(
            [
                {
                    "text_id": 1,
                    "paragraph_id": 1,
                    "section_id": 1,
                    "kind": "body",
                    "text": "Earlier work (Penton-Voak, 2001; Alpha, in press) showed this.",
                },
                {
                    "text_id": 2,
                    "paragraph_id": 2,
                    "section_id": 2,
                    "kind": "reference",
                    "text": "Penton-Voak, I. (2001). Faces. Nature.",
                },
                {
                    "text_id": 3,
                    "paragraph_id": 3,
                    "section_id": 2,
                    "kind": "reference",
                    "text": "Alpha, B. (in press). Forthcoming study. Science.",
                },
            ]
        ),
        bib=pd.DataFrame(
            [
                {
                    "bib_id": 1,
                    "text_id": 2,
                    "doi": None,
                    "authors": "Penton-Voak, I.",
                    "year": "2001",
                },
                {
                    "bib_id": 2,
                    "text_id": 3,
                    "doi": None,
                    "authors": "Alpha, B.",
                    "year": "in press",
                },
            ]
        ),
        xref=pd.DataFrame(
            [
                {
                    "xref_id": 1,
                    "target_id": None,
                    "xref_type": "bib",
                    "contents": "Alpha, in press",
                    "text_id": 1,
                }
            ]
        ),
    )
    out = module_run(p, "ref_consistency")
    assert out.traffic_light == "green"
    assert int(out.summary_table["n_extra"].iloc[0]) == 0
    assert int(out.summary_table["n_missing"].iloc[0]) == 0
    assert int(out.summary_table["n_matched"].iloc[0]) == 3


def test_figure_table_refs_scheme_ranges_and_placement_notes() -> None:
    p = pc.Paper(
        "ftr_test",
        info=pd.DataFrame([{"paper_id": "ftr_test", "schema_version": "13.0"}]),
        section=pd.DataFrame([{"section_id": 1, "header": "Results", "section_type": "results"}]),
        text=pd.DataFrame(
            [
                {
                    "text_id": 1,
                    "paragraph_id": 1,
                    "section_id": 1,
                    "kind": "body",
                    "text": "See Scheme 1 and Figures 1-3 for details.",
                },
                {
                    "text_id": 2,
                    "paragraph_id": 2,
                    "section_id": 1,
                    "kind": "body",
                    "text": "[Insert Table 2 about here]",
                },
            ]
        ),
        figure=pd.DataFrame(
            [
                {"figure_id": 1, "label": "1", "caption": "Scheme 1. Synthesis pathway."},
                {"figure_id": 2, "label": "1", "caption": "Figure 1. First plot."},
                {"figure_id": 3, "label": "2", "caption": "Figure 2. Second plot."},
                {"figure_id": 4, "label": "3", "caption": "Figure 3. Third plot."},
            ]
        ),
        table=pd.DataFrame(
            [{"table_id": 1, "label": "2", "caption": "Table 2. Unreferenced table."}]
        ),
        xref=pd.DataFrame(columns=["xref_id", "target_id", "xref_type", "contents", "text_id"]),
    )
    out = module_run(p, "figure_table_refs")
    # Scheme 1 and Figures 1, 2, 3 are all referenced; Table 2 only has a placement note -> unreferenced!
    assert out.traffic_light == "yellow"
    assert int(out.summary_table["unreferenced"].iloc[0]) == 1
    unref = out.table[out.table["references"] == 0]
    assert unref["kind"].tolist() == ["table"]
    assert unref["label"].tolist() == ["2"]
