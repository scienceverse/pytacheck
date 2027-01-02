"""StatCheck (port of ``inst/modules/stat_check.R``)."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from metacheck._r.regex import compile_r, grepl
from metacheck.module import module
from metacheck.report import collapse_section, format_ref, scroll_table
from metacheck.stats.core import (
    _SPHERICITY_WORDS,
    _TWO_SIDED_WORDS,
    _non_ref_text_rows,
    _paper_names_correction,
    _paper_says_one_sided,
    _stat_bound_or_variance_fits,
    _stat_corrected_fits,
    _stat_one_sided_fits,
    _stat_sentence,
    _stat_sphericity_fits,
)
from metacheck.stats.helpers import _zero_counts

# R: format_ref(Nuijten2017) / format_ref(Nuijten2024), rendered by R's bibentry html style.
_NUIJTEN_2017 = (
    "Nuijten M, van Assen M, Hartgerink C, Epskamp S, Wicherts J (2017). "
    "&ldquo;The validity of the tool &quot;statcheck&quot; in discovering statistical "
    "reporting inconsistencies.&rdquo; "
    '<a href="https://doi.org/10.31234/osf.io/tcxaj">doi:10.31234/osf.io/tcxaj</a>, Preprint.'
)
_NUIJTEN_2024 = (
    "Nuijten M, Wicherts J (2024). "
    "&ldquo;Implementing statcheck during peer review is related to a steep decline in "
    "statistical-reporting inconsistencies.&rdquo; "
    "<em>Advances in Methods and Practices in Psychological Science</em>, <b>7</b>(2), "
    "25152459241258945. "
    '<a href="https://doi.org/10.1177/25152459241258945">doi:10.1177/25152459241258945</a>.'
)

_NO_STATS = (
    "No detectable t- or F-tests. StatCheck currently only detects statistics written in APA "
    "format."
)
_NO_VALIDATED_REPORT = (
    "No t-tests or F-tests to check were detected.\n\n"
    "The accuracy of StatCheck has only been validated for *t*-tests and *F*-tests. "
    "Tests in a sentence about equivalence testing or permutation tests are left out."
)
_RED_REPORT = (
    "We detected possible errors in *t*-tests or *F*-tests: the reported p-value does not fit "
    "the test statistic and the degrees of freedom, or it is given as p = .000. We only check "
    "*t*-tests and *F*-tests, because the accuracy of StatCheck has only been validated for "
    "these tests."
)
_EQUIVALENCE_OR_PERM = (
    r"\bequivalence\s+(?:tests?|testing|bounds?|margins?|intervals?|ranges?)\b|\bTOST\b"
    r"|\btwo\s+one[- ]sided\s+tests?\b"
    r"|\bpermutation(?:al)?\s+(?:t[- ]?)?(?:tests?|testing|(?:M?AN|ANC)OVAs?|multivariate)\b"
    r"|\bPERMANOVAs?\b"
)
_SPHERICITY_NOTE = (
    "The paper mentions a correction for sphericity. If this p-value was corrected, it is "
    "larger than the recomputed one and can be right."
)
_LABELS = {
    "raw": "Text",
    "computed_p": "Recomputed p",
    "note": "Note",
    "section": "Section",
    "text": "Sentence",
}


def _fmt_computed_p(v: float) -> str:
    if v < 0.00001:
        return "< 0.00001"
    s = f"{v:.5f}".rstrip("0").rstrip(".")
    return s if s else "0"


def _correction_text(table: pd.DataFrame, errors: np.ndarray, paper: Any) -> list[str]:
    """What the report says when a flagged p can be one corrected for multiple comparisons.

    A paper with a flagged p above statcheck's names such a correction (#992). The flag stays.
    """
    too_high = errors & (table["reported_p"] > table["computed_p"]).fillna(False).to_numpy(bool)
    flagged = {str(pid) for pid in table.loc[too_high, "paper_id"].tolist()}
    if not flagged:
        return []
    named = {p: n for p, n in _paper_names_correction(paper).items() if p in flagged}
    if not named:
        return []
    methods = list(dict.fromkeys(name for names in named.values() for name in names))
    several = table["paper_id"].nunique(dropna=False) > 1
    return [
        ("At least one paper" if several else "This paper")
        + " mentions a correction for multiple comparisons"
        + (f" ({', '.join(methods)})" if methods else "")
        + ". StatCheck recomputes p-values without such a correction, so a corrected p-value is "
        "listed here even when it is right. This can explain only reported p-values that are "
        "higher than the recomputed ones."
    ]


@module(
    title="StatCheck",
    description="Check consistency of p-values and test statistics",
    details="""
        The Statcheck module runs Statcheck. Statcheck uses regular expressions to find text that matches a predefined pattern, and so identifies statistical tests reported in APA style. More information on the package can be found at <https://github.com/cran/statcheck>. The module only returns Statcheck results for t-tests and F-tests, as these are the only tests which have been validated, see <https://osf.io/preprints/psyarxiv/tcxaj_v1/>.

        Statcheck was developed by Michèle Nuijten and Sacha Epskamp.

        Statcheck considers p = 0.000 an error, as you should report p < 0.001. Furthermore, p < 0.03 is an error if the p-value was 0.031, and one should simply report exact p-values (p = 0.031). When the sentence of a test says it is one-sided ("one-tailed", "one-sided" or "directional"), a p-value that fits a one-sided test counts as consistent (statcheck's `OneTailedTxt` setting; #695). When the paper mentions a one-sided test or a directional hypothesis anywhere outside its reference list (other than to say that it had none), this holds for all its t-tests and its F-tests with 1 numerator degree of freedom whose own sentence does not say "two-tailed", and in both directions: a p-value counts as consistent when it is half the two-sided p, or 1 minus that half for an effect against the predicted direction. As "p > .05" fits the second value for every test, it counts there only when the sentence of the test says it is one-sided. A test in a sentence with a phrase such as "equivalence test", "TOST" or "two one-sided tests" is left out, as the p-value of an equivalence test does not test the difference. A test in a sentence that names a permutation test or PERMANOVA is left out as well, as its p-value is not found from the t or F distribution. An equivalence test described in other words can still be flagged. A statistic written with "<" or ">" is read as a bound, and in a sentence about equal variances an F-test's two-sided p (twice the smaller tail) counts as consistent. A p-value that is larger than the recomputed one counts as consistent when the sentence of the test names a correction for several tests or for sphericity, such as Tukey, Bonferroni, Holm or Greenhouse-Geisser (also by its epsilon, "ε = .78"). When only another sentence names one for sphericity, an F-test whose p-value it could explain is still flagged, with a note. When only another sentence names one for multiple comparisons, a p-value that is higher than the recomputed one is still flagged, as Statcheck computes the uncorrected p-value, and the report says so. For more information, see [StatCheck](https://statcheck.io/).

        Statcheck reads tests in APA style. The module also reads them with a capital P or a semicolon before the p-value, with a mean square error between the test and its p-value ("F(1, 28) = 7.80, MSE = 0.02, p = .009"), and with the degrees of freedom as a subscript ("F1,97 = 7.80") or after the value ("F = 11.12, df = 1/87"). The report shows these tests in APA style, next to their sentence as it is in the paper.

        This module checks the statistical results in the running text of the manuscript and in the rows of its tables. A table row is read as one line of text, in which a value below a heading that names a statistic is written as in a sentence ("t = 5.25, p < .001"); see `text_search()`. A test in a table whose degrees of freedom stand in another column or row than its value is not checked. The validation below was done before tables were read.

        <validation>In a sample of 685 tests with 34 instances of inconsistent reporting, Statcheck correctly detected 34 of them, and incorrectly identified 26. Therefore 0% of true instances were missed, and 43% of detections were false positives. These figures are for Statcheck itself. They were measured before this module added its rules for one-sided tests, equivalence tests, bounds, tests of equal variances and corrected p-values, so the module's own error rates can differ. See <https://osf.io/preprints/psyarxiv/tcxaj_v1/> for more details of the validation.</validation>
    """,
    keywords=["results"],
    author=[
        "Daniel Lakens <D.Lakens@tue.nl>",
        "Lisa DeBruine <lisa.debruine@glasgow.ac.uk>",
    ],
    params={
        "paper": "a paper object or paperlist object",
        "llm": "whether this check may use the language model (TRUE or FALSE); the default copies the global setting `llm_use()`. This check calls no model itself, so the value has no effect yet",
    },
)
def stat_check(paper: Any, llm: bool | None = None) -> dict[str, Any]:  # noqa: ARG001
    from metacheck.stats.core import stats

    # detailed table of results ----
    stat_table = stats(paper, OneTailedTxt=True)

    # handle no stats
    if len(stat_table) == 0:
        return {
            "summary_table": _zero_counts(
                paper, statcheck_found=0, statcheck_errors=0, statcheck_decision_errors=0
            ),
            "table": pd.DataFrame(),
            "traffic_light": "na",
            "report": _NO_STATS,
            "summary_text": _NO_STATS,
        }

    # We only select t-tests and F-tests for now,
    # as statcheck is only validated for these tests.
    keep = stat_table["test_type"].isin(["t", "F"]).fillna(False).to_numpy(dtype=bool)
    table = stat_table.loc[keep].reset_index(drop=True)

    # Exclude equivalence tests (TOST) and permutation tests / PERMANOVA
    if "text" in table.columns:
        texts = ["" if pd.isna(t) else str(t) for t in table["text"]]
    else:
        texts = [""] * len(table)
    excluded = grepl(_EQUIVALENCE_OR_PERM, texts, ignore_case=True, perl=True)
    table = table.loc[~np.asarray(excluded, dtype=bool)].reset_index(drop=True)

    if len(table):
        from metacheck._dtypes import BOOL as _BOOL_DTYPE
        from metacheck._dtypes import INT64 as _INT64_DTYPE
        from metacheck._dtypes import STRING as _STRING_DTYPE

        is_error = (table["error"] == True).to_numpy(dtype=bool)  # noqa: E712
        fit = np.zeros(len(table), dtype=bool)
        if is_error.any():
            one_sided = _paper_says_one_sided(paper)
            sentences = _stat_sentence(table)
            two_rx = compile_r(_TWO_SIDED_WORDS, ignore_case=True, perl=True)
            in_paper = np.array(
                [
                    (not pd.isna(pid))
                    and bool(one_sided.get(str(pid), False))
                    and two_rx.search(sent) is None
                    for pid, sent in zip(table["paper_id"].tolist(), sentences, strict=True)
                ],
                dtype=bool,
            )
            check_one = is_error & in_paper
            if check_one.any():
                sub_fits = _stat_one_sided_fits(table.loc[check_one])
                fit[check_one] = [f is True for f in sub_fits]
        table["one_sided_fit"] = pd.array(fit, dtype=_BOOL_DTYPE)
        if fit.any():
            table.loc[fit, ["error", "decision_error"]] = False
            is_error = (table["error"] == True).to_numpy(dtype=bool)  # noqa: E712

        # Bounds ("<", ">") and F-tests for equal variances (#695, point 6)
        bfit = np.zeros(len(table), dtype=bool)
        if is_error.any():
            sub_bfits = _stat_bound_or_variance_fits(table.loc[is_error])
            bfit[is_error] = [f is True for f in sub_bfits]
        table["bound_or_variance_fit"] = pd.array(bfit, dtype=_BOOL_DTYPE)
        if bfit.any():
            table.loc[bfit, ["error", "decision_error"]] = False
            is_error = (table["error"] == True).to_numpy(dtype=bool)  # noqa: E712

        # Multiplicity / sphericity corrections named in the test's own sentence
        cfit = np.zeros(len(table), dtype=bool)
        if is_error.any():
            sub_cfits = _stat_corrected_fits(table.loc[is_error])
            cfit[is_error] = [f is True for f in sub_cfits]
        table["corrected_fit"] = pd.array(cfit, dtype=_BOOL_DTYPE)
        if cfit.any():
            table.loc[cfit, ["error", "decision_error"]] = False
            is_error = (table["error"] == True).to_numpy(dtype=bool)  # noqa: E712

        # Where only another sentence names a sphericity correction, keep error with note
        notes: list[str | None] = [None] * len(table)
        if is_error.any():
            tx = _non_ref_text_rows(paper)
            sph_pids: set[str] = set()
            if isinstance(tx, pd.DataFrame) and len(tx) and "text" in tx.columns:
                sph_rx = compile_r(_SPHERICITY_WORDS, ignore_case=True, perl=True)
                for pid, txt in zip(tx["paper_id"].tolist(), tx["text"].tolist(), strict=True):
                    if not pd.isna(txt) and sph_rx.search(str(txt)) is not None:
                        sph_pids.add(str(pid))
            if sph_pids:
                sph_fits = _stat_sphericity_fits(table)
                for i in range(len(table)):
                    if is_error[i] and str(table["paper_id"].iloc[i]) in sph_pids and sph_fits[i]:
                        notes[i] = _SPHERICITY_NOTE
        table["note"] = pd.Series(notes, index=table.index, dtype=_STRING_DTYPE)

    # no validated stats
    if len(table) == 0:
        return {
            "summary_table": _zero_counts(
                paper, statcheck_found=0, statcheck_errors=0, statcheck_decision_errors=0
            ),
            "table": pd.DataFrame(),
            "traffic_light": "na",
            "report": _NO_VALIDATED_REPORT,
            "summary_text": "No t-tests or F-tests to check were detected",
        }

    # summary output for paperlists ----
    groups = table.groupby("paper_id", sort=False, dropna=False)
    sizes = groups.size()
    summary_table = pd.DataFrame(
        {
            "paper_id": pd.Series(list(sizes.index), dtype=_STRING_DTYPE),
            "statcheck_found": pd.array(sizes.to_numpy(), dtype=_INT64_DTYPE),
            "statcheck_errors": pd.array(groups["error"].sum().to_numpy(), dtype=_INT64_DTYPE),
            "statcheck_decision_errors": pd.array(
                groups["decision_error"].sum().to_numpy(), dtype=_INT64_DTYPE
            ),
        }
    )

    # determine the traffic light ----
    errors = table["error"].fillna(False).to_numpy(dtype=bool)
    tl = "red" if errors.any() else "green"

    if tl == "green":
        report: Any = "We detected no errors in t-tests or F-tests."
        summary_text = report
    else:
        n_errors = int(errors.sum())
        summary_text = (
            f"{n_errors:d} possible error{'' if n_errors == 1 else 's'} in t-tests or F-tests"
        )

        # report_table ----
        err_rows = table.loc[errors]
        has_note = "note" in err_rows.columns and bool(err_rows["note"].notna().any())
        wanted = ["raw", "computed_p", *(["note"] if has_note else []), "section", "text"]
        cols = [c for c in wanted if c in table.columns]
        report_table = err_rows.loc[:, cols].reset_index(drop=True)
        report_table["computed_p"] = [_fmt_computed_p(float(v)) for v in report_table["computed_p"]]
        report_table.columns = [_LABELS[c] for c in cols]

        guidance = [
            "For metascientific research on the validity of statcheck, and its usefulness to "
            "prevent statistical reporting errors, see:",
            str(format_ref(_NUIJTEN_2017)),
            str(format_ref(_NUIJTEN_2024)),
        ]
        report = [
            _RED_REPORT,
            *_correction_text(table, errors, paper),
            scroll_table(report_table, colwidths=["10em", None, None, None], maxchars=1000),
            collapse_section(guidance),
        ]

    # return a list ----
    return {
        "table": table,
        "summary_table": summary_table,
        "na_replace": 0,
        "traffic_light": tl,
        "summary_text": summary_text,
        "report": report,
    }
