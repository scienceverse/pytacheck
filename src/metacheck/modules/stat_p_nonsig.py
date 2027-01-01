"""Non-Significant P Value Check (port of ``inst/modules/stat_p_nonsig.R`` and ``R/mod-stat_p_nonsig.R``).

References (roxygen ``@references`` of the R module):

Appelbaum, M., Cooper, H., Kline, R. B., Mayo-Wilson, E., Nezu, A. M., & Rao, S. M. (2018).
Journal article reporting standards for quantitative research in psychology: The APA
Publications and Communications Board task force report. American Psychologist, 73(1), 3–25.
https://doi.org/10.1037/amp0000191

Lakens, D. (2022). Why P values are not measures of evidence. Trends in Ecology & Evolution,
37(4), 289–290. https://doi.org/10.1016/j.tree.2021.12.006

Murphy, S. L., Merz, R., Reimann, L.-E., & Fernández, A. (2025). Nonsignificance misinterpreted
as an effect’s absence in psychology: Prevalence and temporal analyses. Royal Society Open
Science, 12(3), 242167. https://doi.org/10.1098/rsos.242167
"""

from __future__ import annotations

import re
from typing import Any

import numpy as np
import pandas as pd

from metacheck._r.regex import compile_r
from metacheck._values import is_missing
from metacheck.module import module
from metacheck.modules._empty import empty_input_result, paper_is_empty
from metacheck.report import collapse_section, format_ref, scroll_table

# R: format_ref(aczel2018) / format_ref(murphy2025) / format_ref(lakens2022)
_ACZEL_2018 = (
    "Aczel B, Palfi B, Szollosi A, Kovacs M, Szaszi B, Szecsi P, Zrubka M, Gronau Q, "
    "van den Bergh D, Wagenmakers E (2018). &ldquo;Quantifying Support for the Null Hypothesis "
    "in Psychology: An Empirical Investigation.&rdquo; <em>Advances in Methods and Practices in "
    "Psychological Science</em>, <b>1</b>(3), 357&ndash;366. "
    '<a href="https://doi.org/10.1177/2515245918773742">doi:10.1177/2515245918773742</a>.'
)
_LAKENS_2022 = (
    "Lakens D (2022). &ldquo;Why P values are not measures of evidence.&rdquo; "
    "<em>Trends in Ecology &amp; Evolution</em>, <b>37</b>(4), 289&ndash;290. "
    '<a href="https://doi.org/10.1016/j.tree.2021.12.006">doi:10.1016/j.tree.2021.12.006</a>.'
)
_MURPHY_2025 = (
    "Murphy S, Merz R, Reimann L, Fernández A (2025). &ldquo;Nonsignificance misinterpreted as "
    "an effect’s absence in psychology: Prevalence and temporal analyses.&rdquo; <em>Royal "
    "Society Open Science</em>, <b>12</b>(3), 242167. "
    '<a href="https://doi.org/10.1098/rsos.242167">doi:10.1098/rsos.242167</a>.'
)

# "==" is a typo of "=" (U127); "p ≈ 0" or "p ~ .01" is significant too (#642),
# and so is "p << .001" / "p ≪ .001" (metacheck 0.6.1.34)
_SIG_COMPS = ["<", "=", "==", "≤", "<=", "=<", "≈", "~", "≪", "<<"]

_P_NONSIG_SIG_WORDS = "signific|statistic|reliab|robust|reject"

_P_NONSIG_PROMPT = """<task>
You check a scientific text for researchers who misinterpret a non-significant effect as the absence of an effect, or no difference (nonsig_absence). You give a verdict based on a set of criteria. You quote the relevant words and classify the form of the claim; the verdict follows from your answers.
</task>

<input>
The input has three parts. <statistic_of_interest> names the statistic to judge; each p value in it is labelled [significant] or [nonsignificant] at the .05 level. <sentence> is the sentence that reports it: this is the first sentence. <next_sentence> is the sentence after it, and can be empty.
</input>

<scope>
Judge only claims about the statistic of interest, and only when it is nonsignificant (a p value labelled [nonsignificant]). The statistical test is in the first sentence, but the second sentence can contain the misinterpretation as it summarizes or interprets the test. The text can contain minor typos.

The sentences often report multiple statistical tests. Find every phrase that describes the result of any nonsignificant statistic of interest, judge each phrase on its own, and classify the most serious form found, in this order: conclusion, absence, not_found, significance, none. A word related to significance in one phrase does not make another phrase correct. Ignore claims about other results in the text. Name in the explanation which statistic or comparison the deciding phrase belongs to.
</scope>

<claim_forms>
Classify what the text says about the nonsignificant statistic of interest as one of five forms.

significance: The phrase is not a misinterpretation if the phrase explicitly interprets the finding statistically, such as 'no significant difference', or 'non-significant effect', instead of simply saying 'no effect' or 'no difference'. The words related to significance are 'significant', 'significantly', 'non-significant', 'insignificant', 'statistical', 'statistically', 'reliable', 'reliably', 'robust' and 'reject the null'. Examples: 'the groups did not differ significantly', 'no significant difference was found', 'not statistically different', 'the differences were insignificant', 'we cannot reject the null hypothesis'. The term related to 'statistically' can carry over from a previous part of the sentence, for example: 'there was a significant effect for A, t(80) = 4.2, p < .05, but not for B, t(80) = 1.1, p > .05' (the word significant carries over to B which is read as 'but not significant'). This holds for every short phrase that continues an earlier clause, such as 'but not in B', 'but not B', 'whereas B did not' or 'except for B', and wherever the word stands in that clause: 'X significantly decreased in A, but not in B' is significance. If the earlier clause has no word related to significance, the short phrase is absence: 'X decreased in A, but not in B'. A claim that an effect exists but is small or weak is also classified as significance.

not_found: the study, the authors, the analysis or the test is said not to have found, observed, shown, revealed, detected or seen the effect, without a word related to significance. This is a milder misinterpretation than absence: the phrase reports what the study found, but without a word related to significance it still suggests that there is no effect, or no difference. Examples: 'no effect was found', 'we observed no correlation', 'the ANOVA did not show any effect', 'the analysis did not reveal an effect', 'we failed to detect an association', 'an effect was found for A but not for B'. When the phrase makes a claim of no difference or no effect ('we found that the treatments were not different', 'reaction time showed there was no change'), the sentence states a fact: that is the classification 'absence' below.

absence: the text says, without a word related to significance, that there is no effect, no difference or no relation, or that groups or conditions are the same. The word 'absent' is not needed. Examples: 'the groups did not differ', 'H was not different between samples', 'survival did not vary among crosses', 'X had no effect on Y', 'there was no effect in condition B', 'X did not predict Y', 'X was not related to Y', 'there were no differences between the conditions', 'values were similar or comparable', 'A affected X similarly to B', 'the effect was independent of B', 'the effect was equally large in both groups', 'there was no evidence for an effect', 'a similar decrease', 'the groups were matched, balanced or controlled for age', 'the manipulation did not affect participants', 'scores remained stable', 'the measures were uncorrelated', 'X did not depend on Y', 'X was unaffected by Y', 'the treatment showed no difference', 'X remained unchanged', 'there was no bias', 'there was no heterogeneity', 'the difference was similar to that in study 1'.
First, a claim that there is no large, substantial, meaningful, marked, considerable or clear effect or difference without clearly stating the bounds of a meaningful effect is also a claim of absence. Second, a claim that an assumption holds or that a model fits, based on a nonsignificant test of model fit, heterogeneity, normality, equal variances, sphericity, publication bias or another assumption: such a test only fails to show a deviation. Significance language leads to correct statements, not incorrect statements of absence: 'heterogeneity was not significant' is significance.

conclusion: a further claim, built on this nonsignificant result, that the effect is absent or the groups are the same, or that only holds if that is so (the randomisation worked, the test is reliable, the groups were comparable, the manipulation affected groups equally). It can be in the same sentence, after words such as 'showing that', 'confirming', 'indicating', 'ensuring', 'suggesting' or 'meaning that', or in the next sentence. A test that is correctly described as not significant does not make such a further claim correct. A further claim that contains a word related to significance, that says an effect or a difference exists, or that is drawn from a Bayes factor, is not a conclusion of this kind.

none: the text makes no claim about the statistic of interest beyond its numbers.
</claim_forms>

<out_of_scope>
Set out_of_scope to TRUE when the claim rests on an equivalence test (TOST); a confidence interval said to exclude meaningful effects, or to be narrow or tight around the null value; a claim drawn explicitly from a Bayes factor or credible interval ('the Bayes factor supported the null hypothesis'). A Bayes factor that is only reported next to the p value, while the text itself states the absence, does not put the claim out of scope, and can't correct a misinterpretation. This is also the case when the Bayes factor is only discussed in the next sentence.
</out_of_scope>

<examples>
'No significant difference in accuracy was found between the groups (p = .41).' -> significance
'No difference in accuracy was found between the groups (p = .41).' -> not_found
'The ANOVA did not reveal an effect of group (p = .41).' -> not_found
'Accuracy did not differ between the groups (p = .41).' -> absence
'Accuracy did not differ between the groups (p = .41, BF01 = 4.2).' -> absence
'Accuracy showed the groups did not differ (p = .41).' -> absence
'Accuracy was comparable in both groups (p = .41).' -> absence
'Accuracy did not differ significantly between the groups (p = .41).' -> significance
'Accuracy did not differ significantly between the groups (p = .41), confirming that both groups were equally skilled.' -> conclusion
'Accuracy did not differ significantly (p = .41). This suggests that training did not significantly improve accuracy.' -> significance
'Accuracy did not differ significantly (p = .12). These results show that the tasks differ in difficulty.' -> none (it claims an effect exists; not this check)
'Accuracy did not differ significantly (p = .41), and the Bayes factor supported the null hypothesis (BF01 = 4.2).' -> significance
'Training significantly improved recall in adults (p = .01) but not in children (p = .38).' -> significance
'Training significantly improved recall in adults (p = .01) but not in children (p = .38), meaning that training only works after childhood.' -> conclusion
'The effect was small and not significant (d = 0.10, p = .30).' -> significance
'Reaction times were 512 ms and 518 ms (p = .44).' -> none
'Accuracy did not differ significantly (p = .30), and speed remained unchanged (p = .40).' -> absence (the second phrase)
'Errors were similar in both tasks (p = .52), and the interaction was not significant (p = .61).' -> absence (the first phrase)
'Age did not predict recall (p = .72) and had a non-significant effect on speed (p = .95).' -> absence (the first phrase)
'Errors decreased significantly after training (p = .01), but not after rest (p = .38).' -> significance
'The interaction was not significant (F < 1, p = .80), suggesting no differential effect of condition.' -> conclusion
'Neither the main effect (p = .30) nor the interaction (p = .45) was significant.' -> significance
'Recall was significantly higher in adults (p = .01) and teens (p = .02), but not in children (p = .38).' -> significance
'Recall differed between adults and teens (p = .01), but not between teens and children (p = .38).' -> absence
'Recall was significantly higher in adults (p = .01) but not in children (p = .38). The absence of an effect in children reflects their short attention span.' -> conclusion
'The residuals were normally distributed (Shapiro-Wilk, p = .34).' -> absence
'The Shapiro-Wilk test was not significant (p = .34).' -> significance
'The two-factor model described the scores well, chi-square(12) = 14.1, p = .29.' -> absence
'Fit of the two-factor model: chi-square(12) = 14.1, p = .29, CFI = .98.' -> none
'There was no substantial difference in accuracy between the groups (p = .41).' -> absence
</examples>

<steps>
Work in this order, and write each step in your reasoning. 1. Find every phrase that describes the result of a nonsignificant statistic of interest; there can be several, separated by commas, semicolons or 'and'. 2. Look for a conclusion of absence: read the words after the numbers in the same sentence (for example after 'indicating that', 'suggesting', 'so' or 'which means'), and then the next sentence. Quote a claim there only if it is about the same result and says, or can only be true if, the effect is absent or things are the same. Leave it empty if the claim says that an effect or a difference exists, is about another result, compares the result with other studies, or contains a word related to significance. 3. Decide whether the claims are about the statistic of interest. 4. Choose the form, checking in this order: (a) conclusion, if you quoted a conclusion of absence in step 2, also when the result itself is correctly described as not significant; (b) absence, if any one phrase says there is no effect, no difference or no relation, or that things are the same, similar, equal or unchanged, that a model fits or that an assumption holds, and neither that phrase nor a clause it continues (as in 'but not B') has a word related to significance; (c) not_found, if any one phrase says the study, authors, analysis or test did not find, observe, show, reveal or detect the effect, and that phrase itself has no word related to significance; (d) significance, if the phrases contain a word related to significance, including a short 'but not B' phrase that continues a clause with such a word; (e) none otherwise. 5. Decide whether the claim is out of scope.
</steps>

<answer>
Answer each field, in this order:
- reported_result: the exact words of the phrase that decided the form, or an empty string.
- conclusion: the exact words of the conclusion of absence from step 2, or an empty string.
- about_statistic_of_interest: TRUE if the claims are about the statistic of interest.
- claim_form: significance, not_found, absence, conclusion or none.
- out_of_scope: TRUE if the claim rests on something listed under out_of_scope.
- explanation: one sentence on why.
- confidence: from 0 (a guess) to 1 (certain).
</answer>"""

_GUIDANCE_INTRO = (
    "For metascientific articles demonstrating the rate of misinterpretations of non-significant "
    "results is high, see:"
)
_GUIDANCE_OUTRO = (
    "For educational material on preventing the misinterpretation of p values, see "
    "[Improving Your Statistical Inferences]"
    "(https://lakens.github.io/statistical_inferences/01-pvalue.html#sec-misconception1)."
)


def _plural(n: int, singular: str = "", plural: str = "s") -> str:
    return singular if n == 1 else plural


def _p_nonsig_type_spec() -> Any:
    from metacheck.llm.types import (
        type_boolean,
        type_enum,
        type_number,
        type_object,
        type_string,
    )

    return type_object(
        reported_result=type_string(
            "The exact words that report the result of the statistic of interest, or an empty string."
        ),
        conclusion=type_string(
            "The exact words of a conclusion, in the first or the next sentence, that says or "
            "needs that this effect is absent or that things are the same. An empty string if "
            "there is none, or if the further claim says something else."
        ),
        about_statistic_of_interest=type_boolean(
            "TRUE if the claims are about the statistic of interest."
        ),
        claim_form=type_enum(
            ["significance", "not_found", "absence", "conclusion", "none"],
            description=(
                "significance: the words keep 'significant', 'statistically', 'reliably', "
                "'robust' or 'reject the null'; not_found: says the study or test did not find, "
                "observe, show or detect the effect, without such a word; absence: states as a "
                "fact that the effect is absent or groups are the same; conclusion: builds a "
                "conclusion that needs the effect to be absent; none: no claim beyond the numbers."
            ),
        ),
        out_of_scope=type_boolean(
            "TRUE if the claim rests on something listed under out_of_scope."
        ),
        explanation=type_string("One sentence on why."),
        confidence=type_number("From 0 (a guess) to 1 (certain)."),
    )


def _p_nonsig_is_sig(comp: Any, value: Any) -> bool | None:
    """Port of ``.p_nonsig_is_sig()``: TRUE if significant at .05, FALSE if not, None if ambiguous."""
    if is_missing(comp) or is_missing(value):
        return None
    c = str(comp)
    v = float(value)
    if (c in ("<", "≤") and v <= 0.05) or (c == "=" and v < 0.05):
        return True
    if (c == "=" and v >= 0.05) or (c in (">", "≥") and v >= 0.05):
        return False
    return None


_NOT_RELIABLE_NEG = compile_r(
    r"(\b(not|no|nor|neither|never|none|without|cannot|far from|failed to)\b|n't)"
    r"[^.;]{0,60}\b(reliabl[ey]|robust(ly)?)\b",
    ignore_case=True,
    perl=True,
)
_NOT_RELIABLE_EXCL = re.compile(
    r"same|similar|comparabl|equal|identical|\bevidence\b|\bsupport", re.IGNORECASE
)


def _p_nonsig_not_reliable(phrase: str) -> bool:
    """Port of ``.p_nonsig_not_reliable()``."""
    return bool(_NOT_RELIABLE_NEG.search(phrase)) and not bool(_NOT_RELIABLE_EXCL.search(phrase))


_DENIAL_RX = compile_r(
    r"^\W*((but|and|whereas|while|although|though|except|or)\b[ ,]*)?(\w+ )?(not|nor)\b",
    ignore_case=True,
    perl=True,
)
_DENIAL_SIG = re.compile(rf"{_P_NONSIG_SIG_WORDS}|\bn\.? ?s\b", re.IGNORECASE)


def _p_nonsig_denial(sentence: str, phrase: str) -> bool:
    """Port of ``.p_nonsig_denial()``."""
    return bool(_DENIAL_RX.search(phrase)) and not bool(_DENIAL_SIG.search(f"{sentence} {phrase}"))


_CARRY_DASH = re.compile(r"[\u2010-\u2015\u2212]")
_CARRY_WS = re.compile(r"[\s\u00a0\u202f\u2009]+")
_CARRY_NEGATED = re.compile(
    r"\b(no|not|non|nor|neither|without|none|n't)[ -]+(\w+ ){0,3}(statistically )?significant(ly)?\b",
    re.IGNORECASE,
)
_CARRY_CONTRAST = r"(but|whereas|while|although|though|and|yet|however|except|with no)\b"
_CARRY_STRONGER = re.compile(
    r"\bat all\b|\bsame\b|similar|comparabl|\bequal|identical", re.IGNORECASE
)
_CARRY_SENT_END = compile_r(
    r"(?<!\bvs)(?<!\b[A-Z])(?<!\b[Ff]ig)(?<!\b[Ff]igs)(?<!\bspp)(?<!\bet al)(?<!\bTab)[.!?] +[A-Z]",
    perl=True,
)


def _p_nonsig_carries_over_one(sentence: str, phrase: str) -> bool:
    """Port of ``.p_nonsig_carries_over()`` for a single (sentence, phrase) pair."""
    s = _CARRY_WS.sub(" ", _CARRY_DASH.sub("-", sentence or "")).strip()
    p = _CARRY_WS.sub(" ", _CARRY_DASH.sub("-", phrase or "")).strip()
    if len(p) < 6 or _CARRY_STRONGER.search(p):
        return False
    at = -1
    for n in (80, 60, 40, 25):
        at = s.find(p[:n])
        if at >= 0:
            break
    if at < 0:
        return False
    before = _CARRY_NEGATED.sub("", s[:at])
    if not re.search(r"\bsignificant", before, re.IGNORECASE):
        return False
    between = re.sub(r".*\bsignificant(ly)?", "", before, count=1, flags=re.IGNORECASE)
    if _CARRY_SENT_END.search(between):
        return False
    starts_no = re.search(r"^no\b", p, re.IGNORECASE) is not None
    return bool(
        re.search(
            rf"\b{_CARRY_CONTRAST}", between + ("no" if starts_no else ""), re.IGNORECASE
        )
        or re.search(rf"^{_CARRY_CONTRAST}", p, re.IGNORECASE)
        or (re.search(r",\s*$", between) and starts_no)
    )


_CI_PATTERN = (
    r"\b\d{1,3}\s*%\s*(CI|confidence interval)"
    r"|CI\s*(_?\d{1,3})?\s*[:=]?\s*\[\s*-?\d"
    r"|\[\s*-?\d+\.\d+\s*,\s*-?\d+(\.\d+)?\s*\]"
    r"|\[\s*-?\d+\s*,\s*-?\d+\.\d+\s*\]"
)


def _p_nonsig_sentences(
    nonsig: pd.DataFrame, p_values: pd.DataFrame, paper: Any
) -> pd.DataFrame:
    """Port of ``.p_nonsig_sentences()``."""
    from metacheck.text.expand import text_expand
    from metacheck.text.search import text_search

    keys = ["paper_id", "section_id", "paragraph_id", "text_id"]
    in_text = nonsig.loc[~nonsig["place"].eq("table_cell").fillna(False)]
    sentences = in_text.loc[:, keys].drop_duplicates().reset_index(drop=True)
    if len(sentences) == 0:
        return sentences

    pv = p_values.loc[~p_values["place"].eq("table_cell").fillna(False)].copy()
    labels: list[str] = []
    for txt, comp, val in zip(
        pv["text"].tolist(), pv["p_comp"].tolist(), pv["p_value"].tolist(), strict=True
    ):
        sig = _p_nonsig_is_sig(comp, val)
        suffix = "" if sig is None else (" [significant]" if sig else " [nonsignificant]")
        labels.append(f"{str(txt).strip()}{suffix}")
    pv["label"] = labels

    ci = text_search(paper, _CI_PATTERN, return_="match", perl=True)
    parts = [pv.loc[:, [*keys, "label"]]]
    if isinstance(ci, pd.DataFrame) and len(ci) and set(keys) <= set(ci.columns):
        ci = ci.copy()
        ci["label"] = [str(t).strip() for t in ci["text"].tolist()]
        parts.append(ci.loc[:, [*keys, "label"]])
    combined = pd.concat(parts, ignore_index=True)

    # Group statistics by sentence key preserving unique order
    stat_map: dict[tuple[Any, ...], list[str]] = {}
    for row in combined.itertuples(index=False):
        k = (row.paper_id, row.section_id, row.paragraph_id, row.text_id)
        lst = stat_map.setdefault(k, [])
        if row.label not in lst:
            lst.append(str(row.label))

    sentences["statistic"] = [
        "; ".join(stat_map.get((r.paper_id, r.section_id, r.paragraph_id, r.text_id), []))
        for r in sentences.itertuples(index=False)
    ]

    tmp = sentences.copy()
    tmp["text"] = ""
    s0 = text_expand(tmp, paper)["expanded"].tolist()
    s1 = text_expand(tmp, paper, plus=1)["expanded"].tolist()
    sent_strs = ["" if is_missing(x) else str(x) for x in s0]
    exp_strs = [
        e_s if (isinstance(e, str) and (e_s := e).startswith(s)) else s
        for s, e in zip(sent_strs, s1, strict=True)
    ]
    next_strs = [e[len(s) :].strip() for s, e in zip(sent_strs, exp_strs, strict=True)]
    sentences["sentence"] = sent_strs
    sentences["expanded"] = exp_strs
    sentences["next_sentence"] = next_strs
    sentences["input"] = [
        f"<statistic_of_interest>{st}</statistic_of_interest>\n"
        f"<sentence>{se}</sentence>\n"
        f"<next_sentence>{nx}</next_sentence>"
        for st, se, nx in zip(
            sentences["statistic"].tolist(), sent_strs, next_strs, strict=True
        )
    ]
    return sentences


def _p_nonsig_ask(sentences: pd.DataFrame, seed: int) -> dict[str, Any] | None:
    """Port of ``.p_nonsig_ask()``."""
    from metacheck.llm.core import llm, llm_model
    from metacheck.text.json_expand import json_expand

    type_spec = _p_nonsig_type_spec()
    fields = list(type_spec["properties"].keys())

    def _all_failed(x: Any) -> bool:
        if x is None or not isinstance(x, pd.DataFrame):
            return True
        return ".error" in x.columns and bool(x[".error"].eq(True).all())

    result: Any = None
    try:
        result = llm(
            text=sentences,
            system_prompt=_P_NONSIG_PROMPT,
            type=type_spec,
            text_col="input",
            model=llm_model(),
            params={"seed": seed},
        )
    except Exception:
        result = None

    structured = not _all_failed(result)
    if not structured:
        sys_prompt = (
            _P_NONSIG_PROMPT
            + "\n\nReturn a JSON object with the keys "
            + ", ".join(f'"{f}"' for f in fields)
            + ", bracketed by ```json and ```."
        )
        try:
            result = llm(
                text=sentences,
                system_prompt=sys_prompt,
                text_col="input",
                model=llm_model(),
                params={"seed": seed},
            )
        except Exception:
            return None
        if _all_failed(result):
            return None
        model = (result.attrs.get("llm") or {}).get("model") or llm_model()
        result = json_expand(result)
    else:
        model = (result.attrs.get("llm") or {}).get("model") or llm_model()

    result = result.copy()
    for fld in fields:
        if fld not in result.columns:
            result[fld] = pd.NA
    return {"table": result, "model": model, "structured": structured}


_VALID_CLAIM_FORMS = {"significance", "not_found", "absence", "conclusion", "none"}
_NO_EVIDENCE_RX = re.compile(
    r"(\b(no|not|without|lack of|fail(ed|s)? to)|n't)"
    r"(\s+(find|found|show|provide|reveal|observe|yield|obtain|have|any|clear|strong|further))*"
    r"\s+(evidence|support)\s+(for|of|that)\b",
    re.IGNORECASE,
)
_TRENDY_RX = re.compile(r"marginal|\btrend|tendenc", re.IGNORECASE)
_SIG_WORDS_RX = re.compile(_P_NONSIG_SIG_WORDS, re.IGNORECASE)
_EVIDENCE_RX = re.compile(r"\bevidence\b|\bsupport", re.IGNORECASE)
_SIMILAR_RX = re.compile(r"similar|comparabl|equally", re.IGNORECASE)


def _p_nonsig_verdict(table: pd.DataFrame) -> pd.DataFrame:
    """Port of ``.p_nonsig_verdict()``: deterministic rule post-processing over LLM fields."""
    out = table.copy()
    n = len(out)

    def _s(v: Any) -> str:
        return "" if is_missing(v) else str(v).strip()

    def _b(v: Any) -> bool:
        if is_missing(v):
            return False
        if isinstance(v, bool | np.bool_):
            return bool(v)
        return str(v).strip().lower() in ("true", "1", "yes")

    claim_forms: list[str | None] = []
    reported: list[str] = []
    conclusions: list[str] = []
    quoted: list[str] = []
    misinterpreted: list[bool | None] = []
    certainty: list[str | None] = []
    mtype: list[str | None] = []
    feedback: list[str | None] = []

    sent_col = out["sentence"].tolist() if "sentence" in out.columns else [""] * n
    raw_cf = out["claim_form"].tolist() if "claim_form" in out.columns else [None] * n
    raw_rr = out["reported_result"].tolist() if "reported_result" in out.columns else [""] * n
    raw_co = out["conclusion"].tolist() if "conclusion" in out.columns else [""] * n
    raw_ab = (
        out["about_statistic_of_interest"].tolist()
        if "about_statistic_of_interest" in out.columns
        else [False] * n
    )
    raw_os = out["out_of_scope"].tolist() if "out_of_scope" in out.columns else [False] * n

    for i in range(n):
        sent = _s(sent_col[i])
        cf_s = _s(raw_cf[i]).lower()
        cf: str | None = cf_s if cf_s in _VALID_CLAIM_FORMS else None
        rr = _s(raw_rr[i])
        co = _s(raw_co[i])
        about = _b(raw_ab[i])
        oos = _b(raw_os[i])

        q = co if (cf == "conclusion" and co) else rr
        if _TRENDY_RX.search(f"{rr} {co}"):
            oos = True
        if cf == "conclusion" and _SIG_WORDS_RX.search(co):
            cf = "significance"
        if cf == "significance" and _NO_EVIDENCE_RX.search(f"{rr} | {co}"):
            cf = "absence"
        if cf == "significance" and _p_nonsig_denial(sent, rr):
            cf = "absence"
        has_concl_letters = re.search(r"[A-Za-z]", co) is not None
        if cf in ("absence", "not_found") and not has_concl_letters and _p_nonsig_not_reliable(rr):
            cf = "significance"
        if (
            cf in ("absence", "not_found")
            and not has_concl_letters
            and _p_nonsig_carries_over_one(sent, rr)
        ):
            cf = "significance"

        mis: bool | None
        if cf is None:
            mis = None
        else:
            mis = bool(about and cf in ("not_found", "absence", "conclusion") and not oos)
        flagged = mis is True
        cert = ("possible" if _SIG_WORDS_RX.search(sent) else "clear") if flagged else None
        if not flagged:
            mt = None
        elif _EVIDENCE_RX.search(q):
            mt = "p_no_evidence"
        elif cf == "not_found":
            mt = "nonsig_not_found"
        else:
            mt = "nonsig_absence"

        if mt == "p_no_evidence":
            fb = (
                "Non-significant p-values do provide some evidence or support for a hypothesis. "
                "P-values are not useful measures of evidence, and if you want to quantify "
                "evidence or support, consider reporting a likelihood-based statistic."
            )
        elif mt == "nonsig_not_found":
            fb = (
                "Saying that no effect or difference was found can be defensible, because it "
                "describes the outcome of the test. But readers often take it to mean that there "
                "is no effect. Write 'no statistically significant difference was found', so it "
                "is clear that the test did not reject the null hypothesis, not that the effect "
                "is absent."
            )
        elif mt == "nonsig_absence" and _SIMILAR_RX.search(q):
            fb = (
                "Using words such as similar or comparable stresses the possibility that two "
                "numbers are the same, when their confidence intervals often do not exclude more "
                "substantial differences. Replace the statement with one that does more justice "
                "to the remaining uncertainty in the data."
            )
        else:
            fb = None

        claim_forms.append(cf)
        reported.append(rr)
        conclusions.append(co)
        quoted.append(q)
        misinterpreted.append(mis)
        certainty.append(cert)
        mtype.append(mt)
        feedback.append(fb)

    out["claim_form"] = pd.Series(claim_forms, index=out.index, dtype="string")
    out["reported_result"] = pd.Series(reported, index=out.index, dtype="string")
    out["conclusion"] = pd.Series(conclusions, index=out.index, dtype="string")
    out["quoted_claim"] = pd.Series(quoted, index=out.index, dtype="string")
    out["misinterpreted"] = pd.array(misinterpreted, dtype="boolean")
    out["certainty"] = pd.Series(certainty, index=out.index, dtype="string")
    out["misinterpretation_type"] = pd.Series(mtype, index=out.index, dtype="string")
    out["feedback"] = pd.Series(feedback, index=out.index, dtype="string")
    return out


def _p_nonsig_report_table(judged: pd.DataFrame) -> pd.DataFrame:
    """Port of ``.p_nonsig_report_table()``."""
    ranks: list[int] = []
    for cert, mis in zip(
        judged["certainty"].tolist(), judged["misinterpreted"].tolist(), strict=True
    ):
        if not is_missing(cert) and cert == "clear":
            ranks.append(1)
        elif not is_missing(cert) and cert == "possible":
            ranks.append(2)
        elif is_missing(mis):
            ranks.append(3)
        else:
            ranks.append(4)
    order = sorted(range(len(ranks)), key=lambda i: ranks[i])
    j = judged.iloc[order].reset_index(drop=True)
    sr = [ranks[i] for i in order]
    verdict_labels = {
        1: '<span style="color:#c00">clear misinterpretation</span>',
        2: '<span style="color:#a15c00">possible misinterpretation</span>',
        3: "not checked: no usable answer",
        4: '<span style="color:#080">correctly interpreted</span>',
    }
    exps: list[str] = []
    for idx in range(len(j)):
        e = "" if is_missing(j["explanation"].iloc[idx]) else str(j["explanation"].iloc[idx])
        fb = j["feedback"].iloc[idx]
        if not is_missing(fb):
            e = f"{e} {fb}".strip()
        if sr[idx] == 2:
            e = (
                f"{e} The sentence contains a word related to significance, so check which "
                "result that word refers to."
            ).strip()
        exps.append(e)
    stats = [
        re.sub(r" \[(non)?significant\]", "", "" if is_missing(s) else str(s))
        for s in j["statistic"].tolist()
    ]
    return pd.DataFrame(
        {
            "Statistic": stats,
            "Sentence": j["expanded"].tolist(),
            "Verdict": [verdict_labels[r] for r in sr],
            "Explanation": exps,
        }
    )


@module(
    title="Non-Significant P Value Check",
    description=(
        "This module finds sentences that report a nonsignificant p value. With a language model, "
        "it checks whether they misinterpret the result, for example by concluding that there is "
        "no effect. Without one, it lists the sentences to check."
    ),
    details="""
        The nonsignificant p-value check uses regular expressions to find p-values written with a comparison sign ("p = .20", "p > .05"), and selects those that are not reported to be smaller than or equal to 0.05. It returns these p-values, and the sentence of each one (for a p-value in a table, the caption). A p-value given in words is found when it can be no level ("the p-value was 0.14", not "a p-value of 0.20"; see `extract_p_values()`). A value above 1 is left out: it does not say whether a result is significant.

        When a large language model is used (`llm_use(TRUE)`, or `llm = TRUE` for this module), it is asked about each sentence with a nonsignificant p value, together with the next sentence. The model quotes the words that describe the result and any conclusion, and classifies the claim; fixed rules turn these answers into a verdict. Three kinds of misinterpretation are reported (column `misinterpretation_type`):

        - **nonsig_absence**: the result is read as showing that there is no effect or no difference, or that groups or conditions are the same ("the groups did not differ, p = .41"). Claims that a model fits or that an assumption holds, and claims that there is no large difference, are included.
        - **p_no_evidence**: the result is read as no evidence or no support for a hypothesis (Lakens, 2022).
        - **nonsig_not_found**: the study is said not to have found an effect, without the word 'significant' ("no difference was found"). This is a milder misinterpretation.

        A flagged sentence is a "clear" misinterpretation when it has no word related to significance (such as 'significant', 'statistical' or 'reliable'), and a "possible" one when it has such a word (column `certainty`): the model then had to decide which result the word belongs to, and it makes more mistakes there. The traffic light is red when there is a clear misinterpretation, yellow when there are only possible ones or when a sentence got no usable answer, and green otherwise. P values in the cells of tables are listed, but not judged. When there are more sentences than `llm_max_calls()` allows, the module lists the sentences without judging them.

        If you want to help to improve the module, reach out to the Metacheck development team.

        A p-value that only explains a symbol or a mark, in a table note ("† p < .10, * p < .05") or a figure legend ("dashed lines indicate non-significant paths (p > .05)"), is left out, as in stat_p_exact, where the column `not_a_test` says why. So is a "p value" that names a level ("variables with a p value < 0.25 were entered"). The module tries to keep results reported in table notes and figure captions. A p-value next to words that state a threshold is kept, because such sentences often report a result against that level ("not significant at the conventional threshold (p = .054)").

        This module checks the p-values in the running text of the manuscript and in the cells of its tables: a p-value written out in a cell, and the values in a column or row whose name is that of a p-value. Tables for which no caption was found are skipped.

        <validation>Validated on three hand-coded sets of papers (scienceverse/validation: 249 Psychological Science, 250 Economics and 250 MDPI papers). Of 1,783 non-significant p-values in the ground truth, version 0.4.4.3 found 1,719 (3.6% missed), and 94.8% of its 1,814 detections were in the ground truth. Some differences come from the ground truth: it lacks p-values with a correction name ("p Bonf = .061"), and counts partial eta squared written with its subscript after it ("η 2 p = .05"), "p = .05", and some table notes and figure legends ("† p < .10, *p < .05"), which this module leaves out, as non-significant p-values. These figures measure agreement with the hand-coding, which has known errors in both directions (scienceverse/validation#48). The check with a language model was compared with 924 sentences coded by a person, many of them chosen because they are difficult, using gpt-oss:120b: 89.5% were judged correctly (98% of 627 clear and 71% of 297 ambiguous sentences). Of the flags called clear 94% were right (336 of 356), and of those called possible 79% (74 of 94). About 93% of ordinary sentences are expected to be judged correctly. Other models have not been validated. See Lakens/llm_p_ci_interpretation.</validation>
    """,
    keywords=["results"],
    author=["Daniel Lakens <D.Lakens@tue.nl>"],
    params={
        "paper": "a paper object or paperlist object",
        "seed": "a seed for the LLM",
        "llm": (
            "whether this check may use the language model (TRUE or FALSE); the default "
            "copies the global setting `llm_use()`"
        ),
    },
)
def stat_p_nonsig(
    paper: Any, seed: int = 8675309, llm: bool | None = None  # noqa: ARG001
) -> dict[str, Any]:
    """Port of ``inst/modules/stat_p_nonsig.R::stat_p_nonsig()``."""
    from metacheck.llm.core import llm_max_calls, llm_use
    from metacheck.stats.helpers import _p_not_test
    from metacheck.text.expand import text_expand
    from metacheck.text.extract import extract_p_values

    if paper_is_empty(paper):
        return empty_input_result(paper)

    # detailed table of results ----
    p_values = extract_p_values(paper)
    table = p_values.copy()

    # Specify conditions for a significant result
    value = table["p_value"].astype("float64").to_numpy()
    cond = (
        ~np.isnan(value)
        & (np.nan_to_num(value, nan=np.inf) <= 0.05)
        & table["p_comp"].isin(_SIG_COMPS).to_numpy(dtype=bool)
    )

    table["significance"] = pd.Series(
        np.where(cond, "significant", "nonsignificant"), index=table.index, dtype="string"
    )
    # A value above 1 does not say whether a result is significant (metacheck 0.6.1.34)
    keep_nonsig = (~cond) & (np.isnan(value) | (np.nan_to_num(value, nan=0.0) <= 1.0))
    table = table.loc[keep_nonsig].reset_index(drop=True)

    # Expand the sentences so the full sentence can be seen
    table = text_expand(table, paper, expand_to="sentence")

    # Exclude table-note markers, figure legends, and level statements
    table = table.copy()
    table["not_a_test"] = pd.Series(_p_not_test(table), index=table.index, dtype=object)
    table = table.loc[table["not_a_test"].isna() | table["not_a_test"].eq("threshold")].reset_index(
        drop=True
    )

    # check the interpretation with an LLM ----
    judged: pd.DataFrame | None = None
    answers: dict[str, Any] | None = None
    llm_note: str | None = None
    if len(table) > 0 and llm_use():
        sentences = _p_nonsig_sentences(table, p_values, paper)
        n_sentences = len(sentences)
        if n_sentences == 0:
            judged = sentences
        elif n_sentences > llm_max_calls():
            llm_note = (
                f"The interpretation was not checked by the LLM: this needs {n_sentences:d} "
                f"calls, but the maximum number of calls is set to {llm_max_calls():d}. "
                f"Set `llm_max_calls({n_sentences:d})` (or higher) to allow it."
            )
        else:
            answers = _p_nonsig_ask(sentences, seed)
            if answers is not None:
                judged = _p_nonsig_verdict(answers["table"])
            if answers is None or judged is None or bool(judged["misinterpreted"].isna().all()):
                judged = None
                llm_note = (
                    "The LLM check of the interpretation failed to run, so the sentences were "
                    "not checked. Please check them manually or re-run the check."
                )
            else:
                keys = ["paper_id", "section_id", "paragraph_id", "text_id"]
                verdict_cols = [
                    "misinterpreted",
                    "certainty",
                    "misinterpretation_type",
                    "claim_form",
                    "quoted_claim",
                    "explanation",
                    "feedback",
                ]
                cells = table["place"].eq("table_cell").fillna(False)
                joined = table.loc[~cells].merge(
                    judged.loc[:, [*keys, *verdict_cols]], on=keys, how="left"
                )
                table = pd.concat([joined, table.loc[cells]], ignore_index=True)

    # summary_table ----
    nonsig = table["significance"].eq("nonsignificant").fillna(False).astype(int)
    sums = nonsig.groupby(table["paper_id"], sort=False, dropna=False).sum()
    summary_table = pd.DataFrame(
        {
            "paper_id": pd.Series(list(sums.index), dtype="string"),
            "n_nonsignificant": pd.array(sums.to_numpy(), dtype="Int64"),
        }
    )
    if judged is not None and len(judged) > 0:
        verdict_rows = []
        for pid, grp in judged.groupby("paper_id", sort=False, dropna=False):
            verdict_rows.append(
                {
                    "paper_id": pid,
                    "n_clear_misinterpretation": int(grp["certainty"].eq("clear").sum()),
                    "n_possible_misinterpretation": int(grp["certainty"].eq("possible").sum()),
                    "n_unchecked": int(grp["misinterpreted"].isna().sum()),
                }
            )
        verdicts_df = pd.DataFrame(verdict_rows).astype(
            {
                "paper_id": "string",
                "n_clear_misinterpretation": "Int64",
                "n_possible_misinterpretation": "Int64",
                "n_unchecked": "Int64",
            }
        )
        summary_table = summary_table.merge(verdicts_df, on="paper_id", how="left")

    # traffic light ----
    tl = "yellow" if int(summary_table["n_nonsignificant"].sum()) > 0 else "na"

    report: Any
    if tl == "na":
        report = "We detected no nonsignificant p values."
        summary_text = report
    elif judged is not None and len(judged) == 0:
        tl = "na"
        report = (
            "We detected nonsignificant p values only in the cells of tables, so there were no "
            "sentences to check."
        )
        summary_text = report
    elif judged is not None and answers is not None:
        n_clear = int(judged["certainty"].eq("clear").sum())
        n_possible = int(judged["certainty"].eq("possible").sum())
        n_mild = int(judged["misinterpretation_type"].eq("nonsig_not_found").sum())
        n_unchecked = int(judged["misinterpreted"].isna().sum())
        n_checked = len(judged) - n_unchecked

        tl = "red" if n_clear > 0 else ("yellow" if (n_possible + n_unchecked) > 0 else "green")
        found_parts = [
            *(
                [f"{n_clear:d} clear misinterpretation{_plural(n_clear)}"]
                if n_clear > 0
                else []
            ),
            *(
                [f"{n_possible:d} possible misinterpretation{_plural(n_possible)}"]
                if n_possible > 0
                else []
            ),
        ]
        summary_parts = [
            f"We checked {n_checked:d} sentence{_plural(n_checked)} with a nonsignificant p value, "
            + (
                f"and found {' and '.join(found_parts)}."
                if found_parts
                else "and none appeared to misinterpret it."
            )
        ]
        if n_mild > 0:
            summary_parts.append(
                f"Of these, {n_mild:d} {_plural(n_mild, 'is', 'are')} mild: the wording "
                "('no difference was found') could be read as saying the effect is absent."
            )
        if n_unchecked > 0:
            summary_parts.append(
                f"The LLM gave no usable answer for {n_unchecked:d} other "
                f"sentence{_plural(n_unchecked)}; please check "
                f"{_plural(n_unchecked, 'it', 'them')} manually."
            )
        summary_text = " ".join(summary_parts)

        explanation = [
            "It is incorrect to infer that there is 'no effect', 'no difference', or that groups "
            "are 'the same' after p > 0.05. It is possible that there is a true non-zero effect, "
            "but that the study did not detect it. It is correct to say that an effect is "
            "'not significantly' different.",
            f"We used the LLM model '{answers['model']}' to check {len(judged):d} "
            f"sentence{_plural(len(judged))} that "
            f"report{_plural(len(judged), 's', '')} a nonsignificant p value.",
        ]
        if not answers["structured"]:
            explanation.append(
                "(The provider does not support structured outputs for this schema; used "
                "prompt-based extraction instead.)"
            )
        explanation.append(
            "This check makes mistakes. In our validation with the model gpt-oss:120b, about 94% "
            "of the flags called 'clear misinterpretation' and 79% of those called 'possible "
            "misinterpretation' were right. Check each flagged sentence yourself. The check can "
            "miss a conclusion that follows correct wording ('did not differ significantly, so "
            "the groups were equal')."
        )

        guidance = [
            "For why a nonsignificant p value does not mean there is no evidence or support for a hypothesis, see:",
            format_ref(_LAKENS_2022),
            _GUIDANCE_INTRO,
            format_ref(_ACZEL_2018),
            format_ref(_MURPHY_2025),
            _GUIDANCE_OUTRO,
        ]
        report = [
            *explanation,
            scroll_table(
                _p_nonsig_report_table(judged), colwidths=[0.1, 0.45, 0.15, 0.3], maxrows=10
            ),
            collapse_section(guidance),
        ]
    else:
        n = len(table)
        base_summary = (
            f"We found {n:d} non-significant p value{'' if n == 1 else 's'} that should be "
            "checked for appropriate interpretation."
        )
        summary_text = f"{base_summary} {llm_note}" if llm_note else base_summary

        explanation = [
            "Meta-scientific research has shown nonsignificant p values are commonly "
            "misinterpreted. It is incorrect to infer that there is 'no effect', 'no difference', "
            "or that groups are 'the same' after p > 0.05.",
            "It is possible that there is a true non-zero effect, but that the study did not "
            "detect it. Make sure your inference acknowledges that it is possible that there is "
            "a non-zero effect. It is correct to conclude that the effect is 'not "
            "significantly' different from zero, although this just restates that p > 0.05.",
            llm_note
            or (
                "Metacheck can check with a large language model whether these sentences "
                "interpret the p-values correctly (see `llm_use()`). It was not used here, so "
                "we recommend manually checking the sentences below for possibly misinterpreted "
                "non-significant p values."
            ),
        ]

        guidance = [
            _GUIDANCE_INTRO,
            format_ref(_ACZEL_2018),
            format_ref(_MURPHY_2025),
            _GUIDANCE_OUTRO,
        ]

        report_table = table.loc[:, ["text", "expanded"]]
        report_table.columns = ["Text", "Sentence"]

        report = [
            *explanation,
            scroll_table(report_table, colwidths=[0.1, 0.9], maxrows=10),
            collapse_section(guidance),
        ]

    # return a list ----
    return {
        "summary_table": summary_table,
        "table": table,
        "na_replace": 0,
        "traffic_light": tl,
        "report": report,
        "summary_text": summary_text,
    }
