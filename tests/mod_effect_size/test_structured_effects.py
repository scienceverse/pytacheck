"""Reconcile printed effects with bibr's structured readings of the same sentence."""

from __future__ import annotations

import pandas as pd
import pytest

import metacheck as pc


def _effect_table(p):
    return pc.module_run(p, "stat_effect_size").table


def _stat(lhs, rhs, *, comp="=", start=None, text_id=1):
    return {"text_id": text_id, "lhs": lhs, "comp": comp, "rhs": rhs, "start": start}


@pytest.mark.parametrize("source", ["stat", "eq"])
@pytest.mark.parametrize("plain", ["η2 p", "η²P", "η2_p", "η2 ₚ", "ηₚ²", "η_p^2"])
def test_stacked_scripts_count_once_and_each_test_keeps_its_effect(source, plain):
    p = pc.test_paper(f"F(1, 20) = 5, {plain} = .20 and t(24) = 3, d = .60.")
    p.text["formatted"] = [
        "F(1, 20) = 5, <i>η</i><sup>2</sup> <i><sub>p</sub></i> = .20 and t(24) = 3, d = .60."
    ]
    p[source] = pd.DataFrame([_stat(plain, ".20"), _stat("d", ".60")])
    assert _effect_table(p)["es"].tolist() == ["ηp² = .20", "d = .60"]


@pytest.mark.parametrize("old_export", [True, False])
def test_raised_decimal_stats_match_their_printed_occurrence(old_export):
    s = "F(2, 45) = 3⋅41, adjusted R2 = 0⋅10, F(2, 45) = 3, R2 = 0."
    p = pc.test_paper(s)
    p.text["formatted"] = [s.replace("R2", "R<sup>2</sup>")]
    test = "3" if old_export else "3⋅41"
    effect = "0" if old_export else "0⋅10"
    p["stat"] = pd.DataFrame(
        [
            {**_stat("F", test, start=0), "df": "(2, 45)", "end": s.index(test) + len(test)},
            {**_stat("R2", effect, start=s.index("R2")), "end": s.index(effect) + len(effect)},
            {**_stat("F", "3", start=s.rindex("F")), "df": "(2, 45)", "end": s.rindex("3") + 1},
            {**_stat("R2", "0", start=s.rindex("R2")), "end": s.rindex("0") + 1},
        ]
    )
    out = _effect_table(p)
    assert out["test_text"].tolist() == ["F(2, 45) = 3.41", "F(2, 45) = 3"]
    assert out["es"].tolist() == ["adjusted R² = 0.10", "R² = 0"]


@pytest.mark.parametrize(
    "markup",
    ["η<sub>G</sub><sup>2</sup>", "η<sup>2</sup><sub>G</sub>", "ηG<sup>2</sup>"],
)
def test_generalized_eta_has_the_same_name_in_both_script_orders(markup):
    p = pc.test_paper("F(1, 24) = 6, ηp2 = .20, ηG2 = .14.")
    p.text["formatted"] = [f"F(1, 24) = 6, η<sub>p</sub><sup>2</sup> = .20, {markup} = .14."]
    p["stat"] = pd.DataFrame([_stat("η2 p", ".20"), _stat("η2 G", ".14")])
    assert _effect_table(p)["es"].tolist() == ["ηp² = .20; ηG² = .14"]


def test_word_order_variants_do_not_collapse_other_effects_or_comparisons():
    p = pc.test_paper(
        "F(1, 20) = 5, ηp² = .20, η² = .20, ηG² = .20, ωp² = .20; F(1, 20) = 6, ηp² < .20."
    )
    p["stat"] = pd.DataFrame(
        [
            _stat("η2 p", ".20"),
            _stat("η2", ".20"),
            _stat("η2 G", ".20"),
            _stat("ω² p", ".20"),
            _stat("η2 p", ".20", comp="<"),
        ]
    )
    assert _effect_table(p)["es"].tolist() == [
        "ηp² = .20; η² = .20; ηG² = .20; ωp² = .20",
        "ηp² < .20",
    ]


def test_same_value_at_different_positions_counts_twice_but_a_repeated_offset_counts_once():
    from metacheck.modules.stat_effect_size import _merge_structured_stats

    p = pc.test_paper("F(1, 20) = 5, ηp² = .20, and F(2, 40) = 5, ηp² = .20.")
    p["stat"] = pd.DataFrame(
        [
            _stat("η2 p", ".20", start=15),
            _stat("ηp2", ".20", start=15),
            _stat("η2 p", ".20", start=44),
        ]
    )
    assert _effect_table(p)["es"].tolist() == ["ηp² = .20", "ηp² = .20"]
    # A third, separate printed occurrence survives structured-row deduplication.
    p["stat"] = pd.concat([p["stat"], pd.DataFrame([_stat("η2p", ".20", start=60)])])
    merged = _merge_structured_stats(p, pc.extract_eq(p), pc.text_search(p, "[0-9]"))
    assert (merged["lhs"] == "ηp²").sum() == 3


@pytest.mark.parametrize("symbol", ["𝜂", "η"])
def test_mathematical_letters_and_literal_subscript_in_a_structured_only_reading(symbol):
    p = pc.test_paper(f"F(1, 20) = 5, {symbol}2 ₚ = .20.")
    p.text["formatted"] = [f"F(1, 20) = 5, {symbol}<sup>2</sup> ₚ = .20."]
    p["stat"] = pd.DataFrame([_stat("η2 ₚ", ".20")])
    out = _effect_table(p)
    assert out["es"].tolist() == ["ηp² = .20"]
    assert out["eta_coherence_assumption"].tolist() == ["partial_eta_squared"]


@pytest.mark.parametrize("qualifier", ["adjusted", "adj", "Adj."])
@pytest.mark.parametrize("second", [".2", ".21"])
def test_adjustment_attaches_only_to_its_occurrence_across_formatted_text(qualifier, second):
    plain = f"F(1, 20) = 5, R2 = .2, {qualifier} R2 = {second}."
    p = pc.test_paper(plain)
    p.text["formatted"] = [plain.replace("R2", "<i>R</i><sup>2</sup>")]
    p["stat"] = pd.DataFrame([_stat("R2", ".2"), _stat(f"{qualifier} R2", second)])
    assert _effect_table(p)["es"].tolist() == [f"R² = .2; adjusted R² = {second}"]


@pytest.mark.parametrize(
    ("markup", "lhs"),
    [
        ("R<sup>2</sup><sub>adj</sub>", "R2_adj"),
        ("R<sub>adj</sub><sup>2</sup>", "Radj2"),
        ("R<sup>2</sup><sub>adj</sub>", "R2"),
    ],
)
def test_adjusted_subscript_is_neither_duplicated_nor_checked_as_plain_r_squared(markup, lhs):
    p = pc.test_paper("F(1, 20) = 5, R2adj = .14.")
    p.text["formatted"] = [f"F(1, 20) = 5, {markup} = .14."]
    p["stat"] = pd.DataFrame([_stat(lhs, ".14")])
    out = _effect_table(p)
    assert out["es"].tolist() == ["adjusted R² = .14"]
    assert out["eta_coherence"].tolist() == ["indeterminate"]


def test_plain_and_partial_eta_can_share_a_value_without_sharing_a_qualifier():
    p = pc.test_paper("F(1, 20) = 4, η2 = .20, and F(1, 20) = 5, partial η2 = .20.")
    p["stat"] = pd.DataFrame([_stat("η2", ".20"), _stat("partial η2", ".20")])
    out = _effect_table(p)
    assert out["es"].tolist() == ["η2 = .20", "partial η2 = .20"]
    assert out["eta_coherence"].tolist() == ["indeterminate", "match_under_assumptions"]


def test_signed_tests_and_effects_are_checked_once_and_keep_the_printed_sentence():
    text = "An effect, t(28) = –2.15, p = .04, d = –0.80."
    p = pc.test_paper(text)
    p["stat"] = pd.DataFrame([{**_stat("t", "–2.15"), "df": "28"}, _stat("d", "–0.80")])
    out = _effect_table(p)
    assert out["text"].tolist() == [text]
    assert out["test_text"].tolist() == ["t(28) = -2.15"]
    assert out["es"].tolist() == ["d = -0.80"]
    assert out["d_coherence"].tolist() == ["match_under_assumptions"]


@pytest.mark.parametrize(("sign", "display"), [("–", "-"), ("—", "—")])
def test_a_recovered_negative_effect_does_not_move_a_positive_one_with_the_same_digits(
    sign, display
):
    text = f"B = {sign}0.28, t = {sign}0.51, B = 0.32, t = 0.98, B = 0.28, t = 0.76."
    p = pc.test_paper(text)
    p["stat"] = pd.DataFrame(
        [
            _stat(lhs, value, start=text.index(f"{lhs} = {value}"))
            for lhs, value in [
                ("B", sign + "0.28"),
                ("B", "0.32"),
                ("B", "0.28"),
                ("t", sign + "0.51"),
            ]
        ]
    )
    out = _effect_table(p)
    assert out["es"].tolist() == [f"B = {display}0.28", "B = 0.32", "B = 0.28"]


def test_a_stale_offset_never_reorders_already_parsed_effects():
    text = "F(1, 20) = 5, 𝜂2 ₚ = .20, t(24) = 3, p = .02, d = .60, t(24) = .1, d = .02."
    p = pc.test_paper(text)
    p["stat"] = pd.DataFrame(
        [
            _stat("η2 ₚ", ".20", start=text.index("𝜂")),
            _stat("d", ".60", start=text.index("d =")),
            _stat("d", ".02", start=text.index("p =")),
        ]
    )
    assert _effect_table(p)["es"].tolist() == ["ηp² = .20", "d = .60", "d = .02"]


def test_exponent_markup_deduplication_preserves_sign_and_scale():
    from metacheck.modules.stat_effect_size import _merge_structured_stats

    p = pc.test_paper("β = −2.71 × 10−2, t = −3.21.")
    p.text["formatted"] = ["<i>β</i> = −2.71 × 10<sup>−2</sup>, <i>t</i> = −3.21."]
    p["stat"] = pd.DataFrame([_stat("β", "−2.71 × 10−2")])
    assert _effect_table(p)["es"].tolist() == ["β = -2.71 × 10^-2"]
    # These are other values, even after folding presentation differences.
    p["stat"] = pd.DataFrame([_stat("β", "−2.71 × 10+2"), _stat("β", "−2.71 × 102")])
    merged = _merge_structured_stats(p, pc.extract_eq(p), pc.text_search(p, "[0-9]"))
    assert (merged["lhs"] == "β").sum() == 3


def test_a_number_after_a_decimal_needs_printed_superscript_evidence_to_be_a_note():
    p = pc.test_paper("F(1, 20) = 5, ηp2 = .20.3")
    p.text["formatted"] = ["F(1, 20) = 5, ηp<sup>2</sup> = .20.<sup>3</sup>"]
    p["stat"] = pd.DataFrame([_stat("ηp2", ".20")])
    assert _effect_table(p)["es"].tolist() == ["ηp² = .20"]
    assert p.text["text"].iloc[0].endswith(".20.3")
    p.text["formatted"] = ["F(1, 20) = 5, ηp<sup>2</sup> = .20.3"]
    assert ".20.3" in _effect_table(p)["es"].iloc[0]
