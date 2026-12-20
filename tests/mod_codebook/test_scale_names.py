"""Port of ``upstream/metacheck/tests/testthat/test-scale-names.R``."""

from __future__ import annotations

from typing import Any

import pandas as pd
import pytest

import metacheck as pc
from metacheck.datacheck import scale_names as sn
from metacheck.datacheck.scale_names import (
    _acronym_bare_name,
    _acronym_expand_name,
    _acronym_long_form,
    _acronym_pick_name,
    _column_name_parts,
    _column_name_words,
    _common_start,
    _is_en_us_word,
    _scale_items_scored_correct,
    _scale_names_from_columns,
    _scale_names_from_text,
    _scale_names_llm,
    _text_acronym_definitions,
)
from metacheck.papers.model import PaperList


def _na_list(series: pd.Series) -> list[str | None]:
    return [None if pd.isna(v) else str(v) for v in series]


def test_text_acronym_definitions_finds_defined_abbreviations() -> None:
    tx = [
        "We used the Positive and Negative Affect Schedule (PANAS; Watson et al., 1988) and the Montreal Cognitive Assessment (MoCA).",
        "Depression was measured with the Beck Depression Inventory-II [BDI-II], and the PHQ (Patient Health Questionnaire).",
        "the Center for Epidemiologic Studies Depression Scale (CES-D) and the State-Trait Anxiety Inventory (STAI).",
        "a standard deviation (SD = 1.2), see Table 1 (Study 2) and the PANAS (Positive and Negative Affect Schedule).",
    ]
    d = _text_acronym_definitions(tx)
    assert d["base"].tolist() == ["PANAS", "MoCA", "BDI", "CESD", "STAI", "PHQ"]
    assert d["name"].tolist() == [
        "Positive and Negative Affect Schedule",
        "Montreal Cognitive Assessment",
        "Beck Depression Inventory-II",
        "Center for Epidemiologic Studies Depression Scale",
        "State-Trait Anxiety Inventory",
        "Patient Health Questionnaire",
    ]
    assert d["abbreviation"].iat[2] == "BDI-II"
    assert len(_text_acronym_definitions([None, ""])) == 0
    # Letters must be the starts of the words in order.
    assert len(_text_acronym_definitions("the first trial block (XYZ) was")) == 0


def test_scale_names_from_text_names_set_by_column_abbreviation() -> None:
    paper = pc.test_paper(
        [
            "Flexibility was measured with the Acceptance and Action Questionnaire-II [AAQ-II; Bond, 2011].",
            "Distress with the Depression Anxiety Stress Scales (DASS-21). The BIS (Behavioral Inhibition System) and the BIS (Barratt Impulsiveness Scale).",
        ]
    )
    g = pd.DataFrame(
        {
            "source_file": ["f.csv"] * 5,
            "columns": pd.Series(
                [
                    [f"AAQ_{i}" for i in range(1, 8)],
                    [f"DASS_Stress_{i}" for i in (1, 6, 8)],
                    [f"dassAnxiety{i}" for i in range(1, 4)],
                    [f"BIS{i}" for i in range(1, 5)],
                    ["age", "sex"],
                ],
                dtype=object,
            ),
        }
    )
    out = _scale_names_from_text(g, None, paper)
    assert out is not None
    # Input is not mutated.
    assert "scale" not in g.columns

    has_dict = sn._en_us_words() is not None
    sub_s = [": Stress", ": Anxiety"] if has_dict else ["", ""]
    assert _na_list(out["scale"]) == [
        "Acceptance and Action Questionnaire-II",
        f"Depression Anxiety Stress Scales{sub_s[0]}",
        f"Depression Anxiety Stress Scales{sub_s[1]}",
        None,
        None,
    ]
    assert _na_list(out["scale_source"]) == ["manuscript", "manuscript", "manuscript", None, None]

    # A set named before keeps its name; without a paper nothing changes.
    g2 = g.copy()
    g2["scale"] = pd.Series(["Mine", pd.NA, pd.NA, pd.NA, pd.NA], dtype="string")
    out2 = _scale_names_from_text(g2, None, paper)
    assert out2 is not None and out2["scale"].iat[0] == "Mine"
    unchanged = _scale_names_from_text(g2, None, None)
    assert unchanged is not None
    pd.testing.assert_frame_equal(unchanged, g2)


def test_scale_names_from_text_adds_subscale_from_column_names() -> None:
    if sn._en_us_words() is None:
        pytest.skip("no US-English dictionary available")
    paper = pc.test_paper("Validating the Big Five Aspect Scales (BFAS) in German.")
    g = pd.DataFrame(
        {
            "source_file": ["f.csv"] * 3,
            "columns": pd.Series(
                [
                    [f"bfas_compassion_{i:02d}" for i in range(1, 11)],
                    [f"bfas_xqz_{i:02d}" for i in range(1, 4)],
                    ["bfas_intellect_01", "bfas_openness_01"],
                ],
                dtype=object,
            ),
        }
    )
    out = _scale_names_from_text(g, None, paper)
    assert out is not None
    assert _na_list(out["scale"]) == [
        "Big Five Aspect Scales: Compassion",
        "Big Five Aspect Scales",
        "Big Five Aspect Scales",
    ]


def test_scale_names_from_text_finds_later_abbreviation_and_no_punctuation() -> None:
    paper = pc.test_paper(
        [
            "Gambling was measured with the Problem Gambling Severity Index (PGSI).",
            "Depression with the Center for Epidemiologic Studies Depression Scale (CES-D).",
            "Avoidance with the Situational Pathogen Avoidance Scale (SPA; Makhanova, 2021).",
            "Higher Situational Pathogen Avoidance (SPA) scores mean more avoidance.",
            "Means and standard deviations (SD) are given; trust in artificial intelligence (AI) was rated.",
        ]
    )
    g = pd.DataFrame(
        {
            "source_file": ["f.csv"] * 5,
            "columns": pd.Series(
                [
                    [f"T0_pgsi_{w}" for w in ("chasing", "tolerance", "health")],
                    [f"CES.D_{i}_index" for i in range(1, 5)],
                    [f"SPA{i:02d}" for i in range(1, 6)],
                    [f"asd_sd_{i}" for i in range(1, 4)],
                    [f"trust_ai_0{i}" for i in range(1, 4)],
                ],
                dtype=object,
            ),
        }
    )
    out = _scale_names_from_text(g, None, paper)
    assert out is not None
    # A later part of 2 letters (sd, ai) is not taken for the abbreviation.
    assert _na_list(out["scale"]) == [
        "Problem Gambling Severity Index",
        "Center for Epidemiologic Studies Depression Scale",
        "Situational Pathogen Avoidance Scale",
        None,
        None,
    ]
    assert (
        _acronym_pick_name(
            ["Situational Pathogen Avoidance", "Situational Pathogen Avoidance Scale"]
        )
        == "Situational Pathogen Avoidance Scale"
    )
    assert (
        _acronym_pick_name(["Behavioral Inhibition System", "Barratt Impulsiveness Scale"]) is None
    )
    p = _column_name_parts("CES.D_1_index")
    assert "cesd" in p["start"]
    assert _column_name_parts("cognpre_MFC1")["later"] == ["mfc"]
    # A name beginning with its own abbreviation: later parts are codes.
    assert _column_name_parts("AGQ2_PAG")["later"] == []


def test_scale_names_from_columns_names_set_by_english_words() -> None:
    if sn._en_us_words() is None:
        pytest.skip("no US-English dictionary available")
    g = pd.DataFrame(
        {
            "source_file": ["f.csv"] * 5,
            "columns": pd.Series(
                [
                    [f"National_Identification_{i}" for i in range(1, 4)],
                    [f"lwai_ac{i}" for i in range(1, 4)],
                    [f"POLKNOW_Q{i}" for i in range(1, 4)],
                    [f"item_{i}" for i in range(1, 4)],
                    [f"jobDemands{i}" for i in range(1, 4)],
                ],
                dtype=object,
            ),
        }
    )
    out = _scale_names_from_columns(g)
    assert out is not None
    assert "scale" not in g.columns
    assert _na_list(out["scale"]) == ["National Identification", None, None, None, "Job Demands"]
    assert _na_list(out["scale_source"]) == ["column_names", None, None, None, "column_names"]
    assert out["confidence"].iat[0] == "low"


def test_scale_items_scored_correct_marks_binary_scored_items() -> None:
    cdf = pd.DataFrame(
        {
            "source_file": ["f.csv"] * 15,
            "column_name": [
                *[f"POLKNOW_Q{i}_corr" for i in (7, 8, 9)],
                *[f"acc{i}" for i in range(1, 4)],
                *[f"yes{i}" for i in range(1, 4)],
                *[f"r{i}" for i in range(1, 4)],
                *[f"k{i}" for i in range(1, 4)],
            ],
            "min": [0] * 15,
            "max": [1] * 9 + [1, 5, 5] + [1] * 3,
        }
    )
    lab = pd.DataFrame(
        {
            "source_file": ["f.csv"] * 3,
            "column_name": [f"k{i}" for i in range(1, 4)],
            "label": pd.Series(["Item 1 (1 = correct)", pd.NA, pd.NA], dtype="string"),
        }
    )

    def sc(cols: str | list[str], labels: pd.DataFrame | None = None) -> bool:
        return _scale_items_scored_correct(cols, "f.csv", cdf, labels)

    assert sc([f"POLKNOW_Q{i}_corr" for i in (7, 8, 9)]) is True
    assert sc([f"acc{i}" for i in range(1, 4)]) is True
    assert sc([f"yes{i}" for i in range(1, 4)]) is False  # 0/1, but nothing says correct
    assert sc([f"r{i}" for i in range(1, 4)]) is False  # not 0/1
    assert sc([f"k{i}" for i in range(1, 4)]) is False
    assert sc([f"k{i}" for i in range(1, 4)], lab) is True  # codebook says correct
    assert sc("acc1") is False


def test_scale_names_llm_names_sets_and_verifies_paper_grounding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[str] = []

    def fake_llm(text: pd.DataFrame, text_col: str, **_: Any) -> pd.DataFrame:
        sent.append(str(text[text_col].iat[0]))
        return pd.DataFrame(
            {
                "sets.id": [f"S{i}" for i in range(1, 7)],
                "sets.name": [
                    "Acceptance and Action Questionnaire (AAQ)",
                    "political knowledge",
                    "",
                    "Effort-Reward Imbalance Scale",
                    "FFMQ",
                    "lit_",
                ],
                "sets.subscale": [
                    "Avoidance",
                    "",
                    "",
                    "",
                    "Observing",
                    "information literacy",
                ],
                "sets.named_in": [
                    "paper",
                    "column names",
                    "none",
                    "paper",
                    "paper",
                    "column names",
                ],
                "sets.confidence": ["high", "medium", "low", "high", "high", "low"],
            }
        )

    monkeypatch.setattr(sn, "_llm", fake_llm)
    monkeypatch.setattr(sn, "_llm_use", lambda: True)

    cols_lists = [
        [f"AAQ_{i}" for i in range(1, 4)],
        [f"POLKNOW_{i}" for i in range(1, 4)],
        [f"x{i}" for i in range(1, 4)],
        [f"DASS_{i}" for i in range(1, 4)],
        [f"ERI_{i}" for i in range(1, 4)],
        [f"FFMQ_{i}" for i in range(1, 4)],
        [f"lit_{i}" for i in range(1, 4)],
    ]
    g = pd.DataFrame(
        {
            "source_file": ["f.csv"] * 7,
            "prefix": ["AAQ", "POLKNOW", "x", "DASS", "ERI", "FFMQ", "lit"],
            "scale": pd.Series(
                [pd.NA, pd.NA, pd.NA, "Depression Anxiety Stress Scales", pd.NA, pd.NA, pd.NA],
                dtype="string",
            ),
            "scale_source": pd.Series(
                [pd.NA, pd.NA, pd.NA, "manuscript", pd.NA, pd.NA, pd.NA],
                dtype="string",
            ),
            "columns": pd.Series(cols_lists, dtype=object),
        }
    )
    all_cols = [c for cl in cols_lists for c in cl]
    cdf = pd.DataFrame(
        {
            "source_file": ["f.csv"] * len(all_cols),
            "column_name": all_cols,
            "min": [1, 1, 1, 0, 0, 0, 1, 1, 1, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1],
            "max": [7, 7, 7, 1, 1, 1, 5, 5, 5, 3, 3, 3, 5, 5, 5, 5, 5, 5, 5, 5, 5],
        }
    )
    lab = pd.DataFrame(
        {
            "source_file": ["f.csv"],
            "column_name": ["AAQ_1"],
            "label": ["I am afraid of my feelings"],
        }
    )
    paper = pc.test_paper(
        [
            "Flexibility was measured with the Acceptance and Action Questionnaire, seven items.",
            "Mindfulness was measured with the Five Facet Mindfulness Questionnaire (FFMQ).",
            "The FFMQ subscale Observing had eight items.",
        ]
    )

    out = _scale_names_llm(g, cdf, lab, paper)
    assert out is not None
    # Input not mutated.
    assert pd.isna(g["scale"].iat[0])

    # Paper name not in text sent (ERI) is dropped; subscale not in text (Avoidance) dropped;
    # abbreviation defined in paper expands to full name (FFMQ); column name (lit_) dropped.
    assert _na_list(out["scale"]) == [
        "Acceptance and Action Questionnaire (AAQ)",
        "political knowledge",
        None,
        "Depression Anxiety Stress Scales",
        None,
        "Five Facet Mindfulness Questionnaire: Observing",
        None,
    ]
    assert _na_list(out["scale_source"]) == [
        "manuscript",
        "self_generated",
        None,
        "manuscript",
        None,
        "manuscript",
        None,
    ]
    assert "item_scoring" not in out.columns
    assert len(sent) == 1
    assert (
        "S1: 3 columns: AAQ_1, AAQ_2, AAQ_3; answers 1 to 7; item wording: I am afraid" in sent[0]
    )
    assert "DASS_1" not in sent[0]
    assert len(out.attrs["llm_answers"]) == 1

    # With the language model off nothing changes.
    monkeypatch.setattr(sn, "_llm_use", lambda: False)
    off = _scale_names_llm(g, cdf, lab, paper)
    assert off is not None
    pd.testing.assert_frame_equal(off, g)


def test_acronym_expand_name_gives_full_name() -> None:
    defs = _text_acronym_definitions(
        [
            "We used the Patient Health Questionnaire (PHQ-9).",
            "Mindfulness: Five Facet Mindfulness Questionnaire (FFMQ).",
        ]
    )
    assert _acronym_expand_name("FFMQ", defs) == "Five Facet Mindfulness Questionnaire"
    assert (
        _acronym_expand_name("ffmq: Observing", defs)
        == "Five Facet Mindfulness Questionnaire: Observing"
    )
    assert _acronym_expand_name("PHQ\u20119", defs) == "Patient Health Questionnaire"
    assert _acronym_expand_name("PHQ", defs) == "Patient Health Questionnaire"
    assert _acronym_expand_name("BDI-II", defs) == "BDI-II"
    assert _acronym_expand_name("mindfulness", defs) == "mindfulness"
    assert _acronym_expand_name("FFMQ", None) == "FFMQ"


def test_scale_names_helpers_and_paper_list() -> None:
    assert _common_start(["bfas_compassion_01", "bfas_compassion_02"]) == "bfas_compassion"
    assert _common_start(["q1", "q2"]) == "q"
    assert _common_start([]) == ""
    assert (
        _acronym_bare_name("Short Form of the Situational Pathogen Avoidance Scale")
        == "of the situational pathogen avoidance"
    )
    assert (
        _acronym_long_form("MoCA", "the Montreal Cognitive Assessment")
        == "Montreal Cognitive Assessment"
    )

    if sn._en_us_words() is not None:
        assert _is_en_us_word("Compassion") is True
        assert _is_en_us_word("xqz") is False
        assert _column_name_words("National_Identification_") == ["National", "Identification"]
        assert _column_name_words("POLKNOW_Q") == []

    p1 = pc.test_paper("We administered the Rosenberg Self-Esteem Scale (RSES).")
    p1.paper_id = "p1"
    p2 = pc.test_paper("We administered the Beck Anxiety Inventory (BAI).")
    p2.paper_id = "p2"
    plist = PaperList([p1, p2])
    g = pd.DataFrame(
        {
            "source_file": ["f1.csv", "f2.csv"],
            "columns": pd.Series([["rses_1", "rses_2"], ["bai_1", "bai_2"]], dtype=object),
        }
    )
    cdf = pd.DataFrame({"source_file": ["f1.csv", "f2.csv"], "paper_id": ["p1", "p2"]})
    out = _scale_names_from_text(g, cdf, plist)
    assert out is not None
    assert _na_list(out["scale"]) == ["Rosenberg Self-Esteem Scale", "Beck Anxiety Inventory"]


def test_scale_name_key_standard_names_topics_and_dash_abbreviations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Port of test-scale-names.R (#850 and dash abbreviations)."""
    from metacheck.datacheck.columns import _osd_code_and_provenance
    from metacheck.datacheck.scale_names import (
        _is_dash_abbreviation,
        _scale_name_is_topic,
        _scale_name_key,
        _scale_source_topics,
        _scale_standard_names,
        _text_dash_abbreviations,
    )

    assert _scale_name_key("Big Five Aspects Scale") == _scale_name_key("big five aspect scales")
    assert _scale_name_key("Generalized Self Efficacy Scale") == _scale_name_key(
        "Generalized Self-Efficacy Scale"
    )
    assert _scale_name_key("Patient Health Questionnaire 8") == _scale_name_key(
        "Patient Health Questionnaire-8"
    )
    assert _scale_name_key("Raven's Matrices") == _scale_name_key("Ravens Matrices")
    assert _scale_name_key("Short Grit Scale version") == _scale_name_key("Short Grit Scale")
    assert _scale_name_key("Big Five Inventory-2") != _scale_name_key("Big Five Inventory")
    assert _scale_name_key("Revised Life Orientation Test") != _scale_name_key(
        "Life Orientation Test"
    )
    assert _scale_name_key("Perceived Stress Scale") == "perceived stress scale"
    assert _scale_name_key([None, ""]) == [None, ""]

    custom_dict = [
        pd.DataFrame(
            {
                "name": [
                    "Social Dominance Orientation",
                    "Generalized Self-Efficacy Scale",
                    "Big Five Inventory",
                    "boston naming test",
                    "Boston Naming Test",
                ]
            }
        )
    ]
    assert _scale_standard_names(
        [
            "social dominance orientation",
            "Generalized Self Efficacy Scale",
            "Big Five Inventory-2",
            "Depression Anxiety Stress Scales: Stress",
            None,
            "",
        ],
        custom_dict,
    ) == [
        "Social Dominance Orientation",
        "Generalized Self-Efficacy Scale",
        "Big Five Inventory-2",
        "Depression Anxiety Stress Scales: Stress",
        None,
        "",
    ]
    assert _scale_standard_names("boston naming tests", custom_dict) == "Boston Naming Test"
    assert _scale_standard_names([], custom_dict) == []
    assert (
        _scale_standard_names("Alcohol Use Disorders Identification test")
        == "Alcohol Use Disorders Identification Test"
    )

    # _osd_code_and_provenance matches normalised name and records topics
    d1 = pd.DataFrame(
        {
            "name": ["Generalized Self-Efficacy Scale"],
            "acronym": ["GSE"],
            "code": ["GSE"],
            "source": ["curated"],
        }
    )
    assert (
        _osd_code_and_provenance("generalized self efficacy scales", "gse", "manuscript", d1)[
            "source"
        ]
        == "dictionary"
    )
    assert (
        _osd_code_and_provenance("Generalized Efficacy Scale", "gse", "manuscript", d1)["source"]
        == "manuscript"
    )
    cp_topic = _osd_code_and_provenance(
        "artificial intelligence", "ai", "topic", pd.DataFrame({"name": []})
    )
    assert cp_topic["source"] == "topic"
    assert "NOT a recognised instrument" in cp_topic["provenance"]

    assert _scale_name_is_topic(
        [
            "artificial intelligence",
            "attention deficit hyperactivity disorder",
            "cardiac output: Base",
        ]
    ) == [True, True, True]
    assert _scale_name_is_topic(
        [
            "Big Five Aspect Scales: Compassion",
            "Beck Depression Inventory-II",
            "Sibling Type Questionnaire",
            "Power of Food Scale",
        ]
    ) == [False, False, False, False]
    assert _scale_name_is_topic("Social Dominance Orientation") is False
    assert _scale_name_is_topic("social dominance orientations") is False
    assert _scale_name_is_topic([None, ""]) == [False, False]

    assert _scale_source_topics(
        [
            "artificial intelligence",
            "artificial intelligence",
            "Need Scale",
            None,
            "artificial intelligence",
        ],
        ["manuscript", "self_generated", "manuscript", "manuscript", None],
    ) == ["topic", "self_generated", "manuscript", "manuscript", None]
    assert _scale_source_topics([], []) == []

    # _scale_names_llm replaces a topic only with an instrument named in the paper
    def fake_llm(**_kwargs: Any) -> pd.DataFrame:
        return pd.DataFrame(
            {
                "sets.id": ["S1", "S2", "S3"],
                "sets.name": [
                    "General Attitudes towards Artificial Intelligence Scale",
                    "attitudes to AI",
                    "attention deficit hyperactivity disorder",
                ],
                "sets.subscale": ["", "", ""],
                "sets.named_in": ["paper", "column names", "paper"],
                "sets.confidence": ["high", "high", "high"],
            }
        )

    monkeypatch.setattr(sn, "_llm", fake_llm)
    monkeypatch.setattr(sn, "_llm_use", lambda: True)
    g_top = pd.DataFrame(
        {
            "source_file": ["f.csv"] * 3,
            "prefix": ["AI", "AT", "ADHD"],
            "scale": [
                "artificial intelligence",
                "artificial intelligence",
                "attention deficit hyperactivity disorder",
            ],
            "scale_source": ["topic"] * 3,
            "confidence": ["high"] * 3,
            "columns": [
                [f"ai_{i}" for i in range(1, 4)],
                [f"at_{i}" for i in range(1, 4)],
                [f"adhd_{i}" for i in range(1, 4)],
            ],
        }
    )
    cdf_top = pd.DataFrame(
        {
            "source_file": ["f.csv"] * 9,
            "column_name": [c for cols in g_top["columns"] for c in cols],
            "min": [1] * 9,
            "max": [5] * 9,
        }
    )
    paper_top = pc.test_paper(
        [
            "Attitudes were measured with the General Attitudes towards Artificial Intelligence Scale.",
            "Symptoms of attention deficit hyperactivity disorder (ADHD) were reported by parents.",
        ]
    )
    out_llm = _scale_names_llm(g_top, cdf_top, None, paper_top)
    assert out_llm is not None
    assert _na_list(out_llm["scale"]) == [
        "General Attitudes towards Artificial Intelligence Scale",
        "artificial intelligence",
        "attention deficit hyperactivity disorder",
    ]
    assert _na_list(out_llm["scale_source"]) == ["manuscript", "topic", "topic"]

    # Dash abbreviations
    paper_dash = pc.test_paper(
        [
            "Depression with the Quick Inventory of Depressive Symptomatology (QIDS); here the QIDS-SR16.",
            "Motor signs with the Movement Disorders Society-Unified Parkinson's Disease Rating Scale (MDS-UPDRS).",
            "Autonomic symptoms with the SCOPA-AUT; trust in artificial intelligence (AI) with the WADD-AI.",
        ]
    )
    g_dash = pd.DataFrame(
        {
            "source_file": ["f.csv"] * 5,
            "columns": [
                [f"t1_qidssr16_{i}" for i in range(1, 17)],
                [f"updrs{i}_score" for i in range(1, 4)],
                ["scopa_gi", "scopa_ur", "scopa_cv"],
                [f"wadd_{i}" for i in range(1, 4)],
                [f"Q{i}" for i in range(1, 4)],
            ],
        }
    )
    out_dash = _scale_names_from_text(g_dash, None, paper_dash)
    assert out_dash is not None
    assert _na_list(out_dash["scale"]) == [
        "Quick Inventory of Depressive Symptomatology",
        "Movement Disorders Society-Unified Parkinson's Disease Rating Scale",
        "SCOPA-AUT",
        "WADD-AI",
        None,
    ]
    assert _na_list(out_dash["scale_source"]) == ["manuscript"] * 4 + [None]

    paper_conflict = pc.test_paper(["We used the SCOPA-AUT and the SCOPA-COG."])
    out_conf = _scale_names_from_text(g_dash.iloc[[2]], None, paper_conflict)
    assert out_conf is not None and pd.isna(out_conf["scale"].iat[0])

    ab = _text_dash_abbreviations(
        [
            "The QIDS-SR16 and QIDS-SR16, the COVID-19 and Hyposmia-DEB.",
            "Items SDR2-SDR4 were reversed.",
        ]
    )
    assert [t["token"] for t in ab] == ["QIDS-SR16"]
    assert ab[0]["keys"] == ["qidssr", "qids"]
    assert _scale_name_is_topic(["TABS-R", "COVID-19", "SDR2-SDR4", "sense of coherence"]) == [
        False,
        True,
        True,
        True,
    ]
    assert _is_dash_abbreviation(
        ["MDS-UPDRS", "QIDS-C16", "DSM-5-TR", "Q1-Q5", "SDR2-SDR4", None]
    ) == [
        True,
        True,
        True,
        False,
        False,
        False,
    ]
