"""What is said about the power analyses of a paper (port of ``R/mod-power.R``, part 4).

Each power analysis is judged on its own (Daniel Lakens, 28 December 2026):

* red: a clear power analysis that does not state the alpha level, the power or the effect size, and
  a power analysis classified as post-hoc. A missing power or effect size is red only when the
  values were read with the model: on 995 read paragraphs a value that the module with the model
  called missing was missing in 99% (alpha level), 98% (power) and 94% (effect size); for the rules
  alone in 96%, 76% and 78%;
* yellow: what is recommended and not held against the authors, and what the rules alone could not
  find;
* green: none of these.

The statistical test and the software never change the light.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from typing import Any, NamedTuple

import pandas as pd

from metacheck._r import plural
from metacheck._values import as_str, is_true
from metacheck.modules._power_classify import is_clear
from metacheck.modules._power_text import fill, has
from metacheck.papers.tables import as_paper_list
from metacheck.text.study_sections import study_label, study_sections

__all__ = [
    "NONE_PATTERN",
    "Judged",
    "Studies",
    "findings",
    "guidance",
    "judge",
    "none_stated",
    "per_study",
    "per_study_text",
    "summary",
]


def _and(x: Sequence[str]) -> str:
    """ "a", "a and b", "a, b and c" (``.power_and()``)."""
    return "".join(x) if len(x) < 2 else f"{', '.join(x[:-1])} and {x[-1]}"


# per study ----


class Studies(NamedTuple):
    """The separate studies of a paper, and those in whose text no power analysis was found."""

    named: list[str]
    without: list[str]
    #: the number of power analyses in a part of the paper that belongs to no single study
    general: int


def _codes(studies: Iterable[Any]) -> list[str]:
    """The single studies that are named in a column of study codes."""
    codes = (code for s in map(as_str, studies) if s is not None for code in s.split("+"))
    return list(dict.fromkeys(codes))


def per_study(paper: Any, table: pd.DataFrame) -> dict[str, Studies]:
    """For each paper with two or more numbered studies and a power analysis: its studies.

    *table* is the table of reported power analyses, with the column ``study``. A power analysis in
    a part of the paper that belongs to no single study may cover several studies.

    Metacheck checked this on 241 studies of 75 papers, read by automated readers who did not see
    the module's result: the readers agreed on 226 studies, and of the 116 studies in which the
    module found no power analysis, they found none in 109 (``.power_per_study()``).
    """
    out: dict[str, Studies] = {}
    ids = table["paper_id"].tolist()
    studies = table["study"].tolist()
    for one in as_paper_list(paper):
        paper_id = str(one.paper_id)
        rows = [s for s, i in zip(studies, ids, strict=True) if i == paper_id]
        if not rows:
            continue
        named = [c for c in _codes(study_sections(one)["study"].tolist()) if c.startswith("ex")]
        found = _codes(rows)
        # "Study 3" with parts "Study 3a" and "Study 3b" is not a study next to its parts: a power
        # analysis in its own text holds for each part
        parts = {
            c: [p for p in named if len(p) == len(c) + 1 and p.startswith(c) and p[-1].isalpha()]
            for c in named
        }
        for code in list(found):
            found += parts.get(code, [])
        named = [c for c in named if not parts[c]]
        if len(named) >= 2:
            out[paper_id] = Studies(
                named,
                [c for c in named if c not in found],
                sum(as_str(s) is None for s in rows),
            )
    return out


def per_study_text(studies: Studies) -> str | None:
    """What the report says about the studies of one paper (``.power_per_study_text()``).

    ``None`` when every study has a power analysis.
    """
    if not studies.without:
        return None
    without = _and([study_label(c) for c in studies.without])
    found = _and([study_label(c) for c in studies.named if c not in studies.without])
    text = [f"The headings of the manuscript name {len(studies.named)} separate studies."]
    if found:
        text.append(
            f"We found a power analysis in the text of {found}, and none in the text of {without}."
        )
    else:
        text.append(f"We found no power analysis in the text of {without}.")
    if studies.general:
        n = studies.general
        text.append(
            f"{n} power {plural(n, 'analysis is', 'analyses are')} reported in a part of the "
            "manuscript that belongs to no single study; if "
            f"{plural(n, 'it covers', 'they cover')} several studies, state which."
        )
    text.append(
        "For each study, readers need to know how its sample size was decided. If a power analysis "
        "of an earlier study also holds for a later one, say so where the later study is described; "
        "if the sample size was decided in another way, explain how."
    )
    return " ".join(text)


# no power analysis ----

#: Wording that says that no power analysis was carried out for the study: "no (a priori) power
#: analysis was conducted", "we did not conduct a power analysis", "the sample size was determined by
#: feasibility rather than by a power analysis", "we had no basis for a power analysis". The same for
#: a sample size calculation (``.power_none_pattern()``).
NONE_PATTERN = fill(
    r"\bno\s+(?:formal\s+|a[- ]?priori\s+|prior\s+|explicit\s+|new\s+|statistical\s+)*<what>\b"
    r"|\b(?:did|do|could|was|were)\s*(?:not|n't)\s+(?:\w+\s+){0,3}?(?:conduct|perform|carry\s+out|run|do|use"
    r"|undertake|calculate|compute|make|able\s+to\s+(?:conduct|perform|run))\s+(?:\w+[- ]){0,5}?<what>"
    r"|<what>\s+(?:\([^)]*\)\s+)?(?:was|were|has\s+been|had\s+been)\s+not\s+(?:\w+\s+){0,2}?"
    r"(?:<done>|possible|feasible)"
    r"|\bwithout\s+(?:an?\s+)?(?:\w+[- ]){0,2}?<what>"
    r"|\brather\s+than\s+(?:by\s+|on\s+|from\s+)?(?:an?\s+)?(?:\w+[- ]){0,2}?<what>"
    r"|\bnot\s+(?:base|determine)\w*\s+(?:\w+\s+){0,5}?(?:on|by|through|using|via)\s+(?:an?\s+)?"
    r"(?:\w+[- ]){0,3}?<what>"
    r"|\bno\s+basis\s+for\s+(?:an?\s+)?(?:\w+[- ]){0,2}?<what>"
    r"|\bsample\s+size\s+was\s+not\s+(?:determined|planned|calculated)\s+(?:a[- ]?priori|in\s+advance|beforehand)"
    r"|\bno\s+statistical\s+methods\s+were\s+used\s+to\s+pre-?determine",
    what=r"(?:power[- ](?:analys[ie]s|calculations?|computations?|estimations?)"
    r"|sample[- ]size\s+(?:calculations?|estimations?|planning))",
    done="(?:conducted|performed|carried|run|done|undertaken|made|used|calculated|computed)",
)
# text that speaks to the reader or about researchers in general, which is advice ("if you did not
# perform an a priori power analysis, ...")
_ADVICE = r"\byou(?:r)?\b|\bresearchers\b|\brespondents\b|\bstudies\s+(?:that|which|in)\b"


def none_stated(text: str) -> bool:
    """Whether a paragraph says that no power analysis was carried out (``.power_none_stated()``)."""
    return has(NONE_PATTERN, text) and not has(_ADVICE, text)


# the light of each power analysis ----


class Judged(NamedTuple):
    """What is said about one power analysis (a row of ``.power_judge()``)."""

    clear: bool
    #: what is missing and held against the authors
    missing: list[str]
    #: what the rules alone did not find in a clear power analysis
    not_found: list[str]
    #: what a briefly described power analysis does not give
    brief: list[str]
    posthoc: bool
    sensitivity: bool
    type_grey: bool
    type_unknown: bool
    n_none: bool
    n_unclear: bool
    no_measure: bool
    no_test: bool
    no_software: bool
    #: whether the alpha level, the power and the effect size were all found
    complete: bool

    @property
    def light(self) -> str:
        if self.missing or self.posthoc:
            return "red"
        recommended = (
            self.not_found,
            self.brief,
            self.type_grey,
            self.type_unknown,
            self.n_none,
            self.n_unclear,
            self.no_measure,
        )
        return "yellow" if any(recommended) else "green"


def judge(table: pd.DataFrame) -> list[Judged]:
    """Judge each power analysis of *table* (``.power_judge()``).

    The column ``read_by`` says how the values of a row were read: ``"model"`` or ``"rules"``.
    """
    return [
        _judge(dict(zip(table.columns, row, strict=True))) for row in table.itertuples(index=False)
    ]


def _judge(row: dict[str, Any]) -> Judged:
    def none(name: str) -> bool:
        return (as_str(row.get(name)) or "unknown") == "unknown"

    clear = is_clear(row["text"], as_str(row["header"]), as_str(row["section_type"]))
    core = {
        "the alpha level": none("alpha_level"),
        "the power": none("power"),
        "the effect size": none("effect_size"),
    }
    absent = [name for name, is_absent in core.items() if is_absent]
    kind = as_str(row.get("power_type"))
    # for a post-hoc power analysis nothing else is asked: adding values to it does not make it
    # useful
    posthoc = kind == "posthoc"
    held = [n for n in absent if row["read_by"] == "model" or n == "the alpha level"]
    ask = clear and not posthoc
    type_grey = is_true(row.get("type_unclear"))
    return Judged(
        clear=clear,
        missing=held if ask else [],
        not_found=[n for n in absent if n not in held] if ask else [],
        brief=absent if not clear and not posthoc else [],
        posthoc=posthoc,
        sensitivity=kind == "sensitivity",
        type_grey=type_grey,
        type_unknown=none("power_type") and not type_grey,
        n_none=none("sample_size") and not posthoc,
        n_unclear=as_str(row.get("sample_size_is")) == "unclear" and not posthoc,
        no_measure=not none("effect_size") and none("effect_size_metric") and not posthoc,
        no_test=none("statistical_test") and not posthoc,
        no_software=none("software") and not posthoc,
        complete=not absent,
    )


def findings(judged: list[Judged], llm: bool) -> tuple[list[str], list[str], list[str]]:
    """The findings as text, one sentence for each: red, yellow and recommended.

    *llm* says whether the check ran with the model (``.power_judge_text()``).
    """
    n = len(judged)

    def whose(i: int) -> str:
        return "the power analysis" if n == 1 else f"power analysis {i}"

    def who(i: int) -> str:
        return "The power analysis" if n == 1 else f"Power analysis {i}"

    def each(text: Callable[[int, Judged], str | None]) -> list[str]:
        found = (text(i, j) for i, j in enumerate(judged, 1))
        return [t for t in found if t is not None]

    def count(which: list[bool], text: str) -> list[str]:
        k = sum(which)
        return [f"For {k} power {plural(k, 'analysis', 'analyses')} {text}"] if k else []

    share = "24 of 40 (60%)" if llm else "20 of 29 (69%)"
    red = each(
        lambda i, j: f"{who(i)} does not state {_and(j.missing)}." if j.missing else None
    ) + each(
        lambda i, j: (
            (
                f"{who(i)} has been classified as a post-hoc power analysis: the power for the effect "
                "size that was observed. Calculating observed power is [almost never useful]"
                "(https://lakens.github.io/statistical_inferences/08-samplesizejustification.html#sec-posthocpower). "
                "This part of the check makes more mistakes than the rest: in our validation "
                f"{share} of the power analyses that it classified as post-hoc were post-hoc "
                "according to independent readers, and most of the others were sensitivity power "
                "analyses. We flag it nevertheless, because this mistake is difficult to detect and "
                "important to prevent. If you performed a sensitivity power analysis, label it as such "
                "explicitly."
            )
            if j.posthoc
            else None
        )
    )

    def brief(i: int, j: Judged) -> str | None:
        if not j.brief:
            return None
        names = " or ".join(_and([b.removeprefix("the ") for b in j.brief]).split(" and "))
        one = len(j.brief) == 1
        return (
            f"{who(i)} is described briefly, and we found no {names}. If "
            f"{'this value is' if one else 'these values are'} reported elsewhere (a "
            "preregistration, a supplement, an earlier study), say where. Otherwise, please add "
            f"{'it' if one else 'them'}."
        )

    yellow = [
        *each(
            lambda i, j: (
                (
                    f"We could not find {_and(j.not_found)} of {whose(i)}. The rules do not read every "
                    "wording, so please check that "
                    f"{'it is' if len(j.not_found) == 1 else 'they are'} stated."
                )
                if j.not_found
                else None
            )
        ),
        *each(brief),
        *each(
            lambda i, j: (
                (
                    f"We could not find the sample size of {whose(i)}. Please check that the sample size "
                    "that the power analysis gave, or the sample size it was computed for, is stated."
                )
                if j.n_none
                else None
            )
        ),
        *count(
            [j.n_unclear for j in judged],
            "we could not tell whether the sample size is the total sample size or the sample size "
            "per group. Please clarify this.",
        ),
        *each(
            lambda i, j: (
                (
                    f"For {whose(i)} the effect size is given without its measure (for example Cohen's d, "
                    "Cohen's f or a correlation). Please name the measure."
                )
                if j.no_measure
                else None
            )
        ),
        *count(
            [j.type_grey for j in judged],
            "we could not tell the type: the statement gives a sample size and the power it "
            "provides, but not whether the sample size was derived from the power analysis "
            "(a-priori) or was already fixed when the power was computed (sensitivity). Please "
            "state which of the two it is.",
        ),
        *count(
            [j.type_unknown for j in judged],
            "we could not tell the type. This is easily solved by stating explicitly whether the "
            "power analysis is 'a-priori' or a 'sensitivity' analysis.",
        ),
    ]
    recommend = [
        *each(
            lambda i, j: (
                (
                    f"The statistical test is not named for {whose(i)}. Naming the test that the power "
                    'analysis was computed for (for example "an independent samples t-test") lets '
                    "readers repeat the calculation."
                )
                if j.no_test
                else None
            )
        ),
        *each(
            lambda i, j: (
                (
                    f"The software used for {whose(i)} is not named. Naming the program or package, with "
                    "its version, lets readers repeat the calculation."
                )
                if j.no_software
                else None
            )
        ),
    ]
    if any(j.sensitivity for j in judged):
        recommend.append(
            "You reported a sensitivity power analysis. The effect size that a study can detect is "
            "most informative when it is compared with a [smallest effect size of interest]"
            "(https://lakens.github.io/statistical_inferences/09-equivalencetest.html#sec-sesoi): "
            "explain which effect sizes would be large enough to matter, and whether the study "
            "could detect them."
        )
    return red, yellow, recommend


def summary(judged: list[Judged]) -> str:
    """The line that sums up the findings of one or more papers (``.power_judge_summary()``)."""
    n = len(judged)
    missing = sum(bool(j.missing) for j in judged)
    posthoc = sum(j.posthoc for j in judged)
    yellow = sum(j.light == "yellow" for j in judged)
    green = all(j.light == "green" for j in judged)
    text = [f"We found {n} power {plural(n, 'analysis', 'analyses')}."]
    if n == 1:
        if missing:
            text.append(f"It does not state {_and(judged[0].missing)}.")
        if posthoc:
            text.append("It was classified as post-hoc.")
        if yellow:
            text.append("We recommend additions.")
        if green:
            text.append("It states the alpha level, the power and the effect size.")
        return " ".join(text)
    if missing:
        text.append(
            f"{missing} {plural(missing, 'does', 'do')} not state the alpha level, the power or "
            "the effect size."
        )
    if posthoc:
        text.append(f"{posthoc} {plural(posthoc, 'was', 'were')} classified as post-hoc.")
    if yellow:
        text.append(f"For {yellow} we recommend additions.")
    if green:
        text.append("All state the alpha level, the power and the effect size.")
    return " ".join(text)


def guidance(llm: bool) -> list[str]:
    """What a power analysis must and should state, and wordings that the check reads.

    Each wording was tested with the rules (``.power_guidance()``).
    """
    reads = (
        "This check reads the values with a language model and fixed rules, which cannot "
        "detect every wording. Reporting each value unambiguously helps the check, and your "
        "readers, to find all important information. Wordings that are read reliably:"
        if llm
        else "This check reads the values by fixed rules, and the rules cannot detect every "
        "wording. Reporting each value unambiguously helps the rules, and your readers, to "
        "find all important information. Wordings that the rules read:"
    )
    wordings = [
        (
            '- **Type:** "An a priori power analysis was performed." or "A sensitivity power '
            'analysis was performed."'
        ),
        '- **Alpha level:** "We used an alpha level of 0.05."',
        '- **Power:** "The desired power was 80%."',
        '- **Effect size and its measure:** "The effect size was Cohen\'s d = 0.5."',
        (
            '- **Sample size:** "The required total sample size was 128 participants (64 per '
            'group)."'
        ),
        (
            '- **Statistical test:** "The power analysis was computed for an independent '
            'samples t-test."'
        ),
        '- **Software:** "The power analysis was performed in G*Power 3.1."',
    ]
    return [
        "A power analysis can only be interpreted and repeated when it states the alpha level, "
        "the power and the effect size. We also recommend stating the type of power analysis, "
        "the sample size and whether it is the total or the number per group, the measure of "
        "the effect size, the statistical test and the software. In addition, it is "
        "recommended to make the power analysis reproducible (by sharing the code, or a "
        "screenshot, of the power analysis), and to give good arguments for why the study was "
        "designed to detect an effect of this size.",
        reads,
        "\n".join(wordings),
        "In one sentence, for an a priori power analysis:",
        "> An a priori power analysis for an independent samples t-test, conducted in G*Power "
        "3.1, indicated that a total sample size of 128 participants (64 per group) is "
        "required to detect an effect size of Cohen's d = 0.5 with 80% power at an alpha level "
        "of 0.05.",
        "And for a sensitivity power analysis:",
        "> A sensitivity power analysis for a paired t-test, conducted with the pwr package in "
        "R, indicated that with a total sample size of 90 participants and an alpha level of "
        "0.05, the study had 80% power to detect an effect size of Cohen's d = 0.3.",
    ]
