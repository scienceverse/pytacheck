"""Which paragraphs set out a power analysis of the study itself (port of ``R/mod-power.R``, part 3).

With a language model, a paragraph is first classified, and only then are its values read. The model
does not say "this is a power analysis": it quotes the deciding sentence and answers two fields,
whose study the power is about and what the paragraph does with it, and the verdict follows by rule
(:func:`verdict`). Before the paragraph the model gets facts about the whole manuscript that are
counted by rules (:func:`facts`), which lets it tell a methods paper from an empirical one.
"""

from __future__ import annotations

from typing import Any, NamedTuple

import pandas as pd

from metacheck._values import as_str
from metacheck.llm.types import Schema, type_enum, type_object, type_string
from metacheck.modules._ask import ask_fields
from metacheck.modules._power_rules import rule_type
from metacheck.modules._power_text import SIGNS, has, points, rx, squeeze
from metacheck.papers.tables import as_paper_list
from metacheck.text.study_sections import study_paragraphs

__all__ = [
    "PROMPT",
    "Classified",
    "answer_type",
    "classify",
    "facts",
    "is_caption",
    "is_clear",
    "studies_of",
    "verdict",
]

_WHOSE = ("own_study", "other_studies", "methods_or_example", "none")
_ROLES = ("set_out", "refers_back", "remark", "none")


def answer_type() -> Schema:
    """The fields of the classification (``.power_classify_type()``)."""
    return type_object(
        quote=type_string(
            "The exact words of the one sentence that most clearly describes a calculation or "
            "simulation of statistical power, or an empty string if the paragraph has none."
        ),
        whose_study=type_enum(
            _WHOSE,
            "own_study: the empirical study whose data the authors collect or analyse in this "
            "manuscript; other_studies: other people's studies, a study that is replicated, "
            "the studies of a review, or a future study; methods_or_example: the manuscript "
            "studies the power of methods or designs, or is teaching text or a hypothetical "
            "example; none: no calculation or simulation of power.",
        ),
        role=type_enum(
            _ROLES,
            "set_out: this paragraph is where the power analysis is described; refers_back: it "
            "only mentions, comments on or uses a power analysis described elsewhere, or is a "
            "caption, table note or computer code; remark: a remark about power without a "
            "calculation; none: nothing about statistical power.",
        ),
        explanation=type_string("One sentence on why."),
    )


# The question that classifies a paragraph. The examples are invented. Metacheck tested it with
# gpt-oss:120b on 500 hand-coded paragraphs that were not used to write it; see the validation in
# the power module.
PROMPT = """\
<task>
You check one paragraph of a scientific manuscript for a power analysis that the authors report for their own study. You quote the deciding sentence and classify it in two fields; whether the paragraph counts as a power analysis follows from your answers.
</task>

<input>
The input starts with facts about the whole manuscript that were counted by rules (its title; how many p-values and test results it reports; how often it speaks of participants and of simulations; how many separate studies its headings name; which study the paragraph is in). Then follows the heading of the section and one paragraph. The paragraph can contain minor typos and can be cut off.
</input>

<definition>
A power analysis is a calculation or simulation about the statistical power of hypothesis tests. There are three kinds. A priori: the sample size needed for a wanted power. Sensitivity: the power, or the smallest detectable effect size, for a sample size that is given. Post hoc: the power computed from the effect size that was observed, including 'observed power' or 'power = .83' printed next to a test result.
Any part can be missing: the sample size, the effect size, the alpha level, the power, the test, the software. The numbers can also be somewhere else (a supplement, an appendix, a table, a preregistration, a linked file, an earlier study of the same manuscript).
</definition>

<whose_study>
own_study: the power analysis is about the empirical study whose data the authors collect or analyse in this manuscript, including each of several studies or experiments in it, and a planned study in a preregistered plan or registered report.
other_studies: the power of other people's studies; of an original study that the authors replicate; of the studies in a review, meta-analysis, survey or replication project; or of a study that is only proposed for the future. Also when the authors computed it themselves: the power of the replications in a replication project, the power that a p-curve or meta-analysis estimates for a set of studies, the median power of a literature, the sample size a future study would need.
methods_or_example: the manuscript itself studies the power or error rates of statistical methods, tests, models or designs (by simulation or otherwise), or the text is teaching material, general advice, or a worked or hypothetical example ('imagine', 'suppose', 'Researcher A'). Signs of this: the power of a method, estimator, model, test, index or measure is reported, not that of the study's hypothesis test; power is compared across simulated conditions, sample sizes, numbers of items, waves or clusters ('power rose from .50 at N = 50 to .99 at N = 200'); the text speaks of 'the simulations', 'scenarios' or 'true effects'. A simulation that the authors of an empirical study run to choose or to judge the sample size of that study is own_study.
none: the paragraph has no calculation or simulation of statistical power: power in another sense (physical power, spectral power, social power, explanatory power), a sample size justified without any statement about power, or nothing about power.
</whose_study>

<role>
set_out: this paragraph is the place where the authors describe the power analysis: what was calculated or simulated, or its kind, its software or method, one of its inputs, or the sample size that came out of it or was recruited because of it. This is usually in the Method section (Participants, Sample size, Design, Analysis), in a plan, or in a supplement section about power. A post hoc or sensitivity analysis that the authors carry out and describe in the Results or Discussion is also set_out. It is set_out when the numbers are elsewhere but the paragraph tells one of these things: 'Informed by a simulation-based power analysis (see preregistration), we recruited 26 participants'; 'We used the same power analysis as in Experiment 1, leading to N = 100'; 'An a priori power analysis in G*Power determined the sample size; details are in the supplement'. A short statement is set_out too when it gives the sample size that was chosen and says it was chosen for power ('we set the sample at 150 participants to achieve adequate power', 'we planned to recruit 400 participants, providing adequate power to detect a medium-sized effect'), or when it names the software or kind of the analysis ('Power calculations were performed using G*Power 3', 'A sensitivity power analysis was conducted'). A sample size taken from a rule of thumb or from earlier studies is set_out only when the authors say they chose it for the power it gives.
refers_back: the paragraph only mentions, comments on or uses a number of a power analysis that is described elsewhere. Examples: a Discussion or Limitations paragraph ('the effect was smaller than the effect size assumed in our power analysis', 'although the sample size was determined a priori with G*Power, ...', 'the difference was below the smallest effect we had 80% power to detect'); a deviation ('the final sample was smaller than the a priori power analysis required'); the caption, title or note of a table or figure, also when the table shows the power of the study; computer code; an item in a list of analyses, deviations or supplementary files.
remark: a remark about power without a calculation: 'the study may have been underpowered', 'given the high statistical power of our sample', 'a larger sample would increase power', 'we aimed to power our studies for small-to-medium effects', 'future studies need more participants', a bare 'a power analysis was conducted' or 'the sample size was based on a power analysis' with no kind, software, input or number, or a statement that no power analysis was done.
none: nothing about statistical power.
</role>

<examples>
Heading 'Participants': 'An a priori power analysis in G*Power (d = 0.5, alpha = .05, power = .80) indicated that 128 participants were needed.' -> own_study, set_out
Heading 'Participants': 'With 60 participants we had 80% power to detect effects of dz = 0.37.' -> own_study, set_out
Heading 'Method': 'The sample size was based on a power analysis reported in the preregistration (https://osf.io/abcde), which indicated 90 participants.' -> own_study, set_out
Heading 'Experiment 2, Participants': 'As in Experiment 1, the power analysis called for 80 participants.' -> own_study, set_out
Heading 'Results': 'The interaction was significant, F(1, 38) = 5.2, p = .028, partial eta squared = .12, observed power = .61.' -> own_study, set_out
Heading 'Results': 'A sensitivity analysis showed that our sample of 210 could detect correlations of r = .19 with 80% power.' -> own_study, set_out
Heading 'Participants': 'We tested 20 participants per group, as earlier work in our lab showed that this gives sufficient power.' -> own_study, set_out
Heading 'Participants': 'We tested 20 participants per group, as in earlier work in our lab.' -> none, none
Heading 'Participants': 'The sample size was determined by a power analysis.' -> own_study, remark
Heading 'Participants': 'No power analysis was conducted; we recruited as many participants as possible.' -> own_study, remark
Heading 'Limitations': 'Our sample was smaller than the 128 participants required by the a priori power analysis, so the study may be underpowered.' -> own_study, refers_back
Heading 'Discussion': 'The observed effect (d = 0.17) was smaller than the smallest effect size of interest defined in our power analysis.' -> own_study, refers_back
Heading 'Table 3': 'Power of the primary test for each scenario, from 200 simulated data sets per scenario.' -> own_study, refers_back
Heading 'Deviations from the preregistration': 'The power analysis assumed a Poisson distribution, but the model was fitted with a negative binomial distribution.' -> own_study, refers_back
Heading 'Introduction': 'The original study (N = 40) had only 35% power to detect the effect it reported.' -> other_studies, set_out
Heading 'Results': 'The replications had on average 92% power to detect the original effect sizes.' -> other_studies, set_out
Heading 'Simulation study': 'With 50 clusters, the likelihood-ratio test reached 80% power for a slope of 0.3, against 62% for the Wald test.' -> methods_or_example, set_out
Heading 'Sample size planning': 'Imagine a researcher who expects d = 0.4; she would need 100 participants per group for 80% power.' -> methods_or_example, set_out
Heading 'Results': 'For the two largest coefficients, power increased from .50 at N = 50 to .99 at N = 200 across the simulated conditions.' -> methods_or_example, set_out
Heading 'Figure 5': 'Power of the difference test computed with the new function for a sample of 40 participants and 100 trials.' -> methods_or_example, refers_back
Heading 'Participants': 'We set the sample at 150 participants to achieve adequate power.' -> own_study, set_out
Heading 'Statistical analysis': 'Power calculations were performed using G*Power 3.' -> own_study, set_out
Heading 'EEG analysis': 'Alpha power (8-12 Hz) was computed over posterior electrodes.' -> none, none
</examples>

<manuscript_facts>
Use the facts about the manuscript only for the field whose_study. A manuscript that reports no p-values and no test results of its own, and that speaks of simulations often or is about a statistical method, a tool, sample size planning or research practices, is most likely a methods paper: power in it is 'methods_or_example', unless the paragraph plainly describes the authors' own collection of data from participants. A manuscript with many test results and participants is an empirical paper: a power analysis for its sample is 'own_study'. The facts never decide the role, and they are counts by rules that can be wrong: when the paragraph itself is clear, the paragraph wins.
</manuscript_facts>

<steps>
Work in this order. 1. Look for a sentence about a calculation or simulation of statistical power, or about a sample size chosen for power; quote the one that says most. If there is none, answer an empty quote, 'none' and 'none'. 2. Decide whose study it concerns. 3. Decide what the paragraph does: set_out, refers_back or remark. Use the heading: the same words can be set_out under 'Participants' and refers_back under 'Discussion' or 'Limitations'.
</steps>

<answer>
Answer each field, in this order: quote, whose_study, role, explanation (one sentence).
</answer>"""


def is_caption(text: str, header: str | None) -> bool:
    """Whether a paragraph is the caption or a note of a table or figure.

    It never sets out a power analysis, also when the table shows the power of the study. Such a
    paragraph starts with the number of a table or figure, or its heading is only that
    (``.power_is_caption()``).
    """
    starts = r"^\s*(Table|Fig(ure)?\.?|Supplementary (Table|Figure))\s*[A-Z]?\d"
    only = r"^\s*(Table|Fig(ure)?\.?)\s*[A-Z]?\d+\.?\s*$"
    return bool(rx(starts, False).search(text) or rx(only, False).search(header or ""))


_COMPONENTS = ("power_value_near", "sample_value", "software", "effect_value", "alpha")


def is_clear(text: str, header: str | None, section_type: str | None) -> bool:
    """Whether the wording leaves no doubt that a paragraph sets out a power analysis of the study.

    The model's judgement is then not needed: in the Method section, 10 points or more, a type that
    the rules can read, a power value next to the word power or the words "power analysis", two or
    more of the components (power, sample size, software, effect size, alpha level), and no sign of
    a replication or of other studies. On 500 hand-coded paragraphs that were not used to write this
    rule, it accepted 113 paragraphs and all 113 were power analyses (``.power_is_clear()``).
    """
    if section_type != "method" or is_caption(text, header):
        return False
    text = squeeze(text)

    def sign(name: str) -> bool:
        return has(SIGNS[name][1], text)

    return (
        points(text, header) >= 10
        and (sign("power_value_near") or sign("power_analysis"))
        and sum(map(sign, _COMPONENTS)) >= 2
        and not sign("replication")
        and not sign("other_studies")
        and rule_type(text) in ("apriori", "sensitivity", "several", "posthoc")
    )


# What is counted in a manuscript for the model.
_COUNTED = {
    "p": r"\bp\s*[<=>≤]\s*0?\.\d+|\bp\s*s?\s*<\s*\.0",
    "tests": r"\b[tFrzQ]\s*\(\s*\d[\d,. ]*\)\s*[=<>]|χ\s*2?\s*\(|chi-?square|\bBF\s*(?:10|01)?\s*[=<>]|\b95\s?%\s*C[Ir]",
    "participants": r"\bparticipants?\b|\bsubjects?\b|\bpatients?\b|\brespondents?\b|\bstudents\b|\bchildren\b|\binfants\b|\bathletes\b|\bvolunteers\b|\bplayers\b",
    "simulation": r"\bsimulat\w+|monte\s?carlo|data[- ]generating|\breplications\s+per|\bper\s+cell\b|true\s+(?:effect|parameter|value)|type\s+I\s+error\s+rate",
}
_NOT_BODY = {
    "references",
    "acknowledgment",
    "funding",
    "author_contributions",
    "data_availability",
    "coi",
}


class _Known(NamedTuple):
    """The facts about one manuscript."""

    title: str
    counts: dict[str, int]
    n_studies: int


def _paper_facts(paper: Any, studies: pd.DataFrame) -> _Known:
    """A paper's title, its number of separate studies, and what its body text mentions.

    The body text is the text without the reference list and the statements after it
    (``.power_paper_facts()``).
    """
    types = dict(
        zip(
            paper.section["section_id"].tolist(),
            map(as_str, paper.section["section_type"].tolist()),
            strict=True,
        )
    )
    text = paper.text
    paragraphs: dict[tuple[Any, Any], list[str]] = {}
    for section, paragraph, line in zip(
        text["section_id"].tolist(),
        text["paragraph_id"].tolist(),
        map(as_str, text["text"].tolist()),
        strict=True,
    ):
        if line is not None and types.get(section) not in _NOT_BODY:
            paragraphs.setdefault((section, paragraph), []).append(line)
    joined = [" ".join(lines) for lines in paragraphs.values()]
    titles = (
        [as_str(t) or "" for t in paper.info["title"].tolist()] if "title" in paper.info else []
    )
    codes = {code for study in studies["study"].dropna() for code in study.split("+")}
    return _Known(
        " ".join(titles).strip()[:120],
        {
            name: sum(len(rx(pattern).findall(p)) for p in joined)
            for name, pattern in _COUNTED.items()
        },
        len(codes),
    )


def _place(table: pd.DataFrame, studies: pd.DataFrame, rows: list[int]) -> list[str | None]:
    """The study of each of the paragraphs *rows* of *table*."""
    of = {
        (section, paragraph): as_str(study)
        for section, paragraph, study in zip(
            studies["section_id"].tolist(),
            studies["paragraph_id"].tolist(),
            studies["study"].tolist(),
            strict=True,
        )
    }
    section, paragraph = table["section_id"].tolist(), table["paragraph_id"].tolist()
    return [of.get((section[i], paragraph[i])) for i in rows]


def _by_paper(paper: Any, table: pd.DataFrame) -> list[tuple[Any, list[int]]]:
    """Each paper that *table* has rows of, with the positions of these rows."""
    ids = table["paper_id"].tolist()
    found = [
        (one, [i for i, v in enumerate(ids) if v == one.paper_id]) for one in as_paper_list(paper)
    ]
    return [(one, rows) for one, rows in found if rows]


def studies_of(paper: Any, table: pd.DataFrame) -> list[str | None]:
    """The study each paragraph of *table* belongs to.

    Missing when the manuscript names no separate studies, or the paragraph belongs to no single one.
    """
    out: list[str | None] = [None] * len(table)
    for one, rows in _by_paper(paper, table):
        for i, study in zip(rows, _place(table, study_paragraphs(one), rows), strict=True):
            out[i] = study
    return out


def facts(paper: Any, table: pd.DataFrame) -> tuple[list[str], list[str | None]]:
    """For each paragraph the facts about its manuscript as the model reads them, and its study.

    Port of ``.power_facts()``.
    """
    out = ["Facts about the manuscript: not available."] * len(table)
    study: list[str | None] = [None] * len(table)
    for one, rows in _by_paper(paper, table):
        studies = study_paragraphs(one)
        known = _paper_facts(one, studies)
        elsewhere = (
            "a section that belongs to no single study"
            if known.n_studies > 1
            else "the only study or no study"
        )
        for i, code in zip(rows, _place(table, studies, rows), strict=True):
            study[i] = code
            out[i] = (
                f"Facts about the manuscript. Title: {known.title}. "
                f"p-values: {known.counts['p']}. Test results: {known.counts['tests']}. "
                f"Mentions of participants: {known.counts['participants']}. "
                f"Mentions of simulation: {known.counts['simulation']}. "
                f"Separate studies named in headings: {known.n_studies}. "
                f"The paragraph is in: {f'study {code}' if code else elsewhere}."
            )
    return out, study


class Classified(NamedTuple):
    """The paragraphs with the model's answers."""

    #: the paragraphs with ``whose_study``, ``role``, ``quote``, ``explanation`` and ``unanswered``
    table: pd.DataFrame
    model: str
    structured: bool


def classify(potential_power: pd.DataFrame, known: list[str], seed: Any) -> Classified | None:
    """Ask the model to classify each paragraph (``.power_classify()``).

    *known* holds the facts about the manuscript of each paragraph. ``None`` when no paragraph got
    an answer.
    """
    questions = potential_power.copy()
    questions["input"] = [
        # a longer paragraph is cut: the model's answers were tested on that length
        f"{about}\n\nSection heading: {as_str(header) or '(none)'}\n\n{text[:6000]}"
        for about, header, text in zip(
            known, questions["header"].tolist(), questions["text"].tolist(), strict=True
        )
    ]
    answers = ask_fields(
        questions, PROMPT, answer_type(), seed, phase="Classifying paragraphs about power"
    )
    if answers is None:
        return None

    def choice(field: str, choices: tuple[str, ...]) -> pd.Series:
        said = [(as_str(v) or "").strip().lower() for v in answers.table[field].tolist()]
        return pd.Series([v if v in choices else None for v in said], dtype="string")

    table = potential_power.reset_index(drop=True)
    table["whose_study"] = choice("whose_study", _WHOSE)
    table["role"] = choice("role", _ROLES)
    for field in ("quote", "explanation"):
        table[field] = pd.Series([as_str(v) for v in answers.table[field].tolist()], dtype="string")
    table["unanswered"] = (table["whose_study"].isna() | table["role"].isna()).astype("boolean")
    return Classified(table, answers.model, answers.structured)


def verdict(table: pd.DataFrame, points_sure: int) -> list[str | None]:
    """The verdict on each classified paragraph (``.power_verdict()``).

    * ``"clear"``: the wording leaves no doubt (:func:`is_clear`), whatever the model answered;
    * ``"set_out"``: the model says that the paragraph sets out a power analysis of the authors' own
      study, and it is no caption;
    * ``"unchecked"``: the model gave no usable answer, and the wording alone says that the
      paragraph reports a power analysis (*points_sure* points or more);
    * ``None``: no power analysis is reported.
    """
    out: list[str | None] = []
    row: Any
    for row in table.itertuples():
        header = as_str(row.header)
        if is_clear(row.text, header, as_str(row.section_type)):
            out.append("clear")
        elif is_caption(row.text, header):
            out.append(None)
        elif row.unanswered:
            out.append("unchecked" if row.points >= points_sure else None)
        elif row.whose_study == "own_study" and row.role == "set_out":
            out.append("set_out")
        else:
            out.append(None)
    return out
