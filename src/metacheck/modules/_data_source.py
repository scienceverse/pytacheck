"""Where did a paper's data come from? (port of ``R/data-source.R``, #695 point 18).

ethics_check asks for an ethics statement when the authors collected data from people or animals
themselves (now or in an earlier study of their own), or analyse records about individual people
that they obtained for this study. It does not ask for one when the paper has no data about people
(a review, simulation, commentary, theory, tutorial, coding of published papers, or figures about
groups), or analyses an open resource that any researcher can use (UK Biobank, NHANES, a dataset
another team shared). :func:`_data_source` sorts each paper into one of these by weighing signs in
its text, and in the results of other modules when they ran first.

Metacheck made the rule from 954 PsyArXiv and medRxiv preprints, and revised it in December 2026 on
journal articles, which it had taken for studies with people when they were about companies, plants,
insects or old books. It was then used once on 2,100 articles drawn at random from 51,081 of 34
collections, labelled by language-model readers. In the 2,013 that are in English, 1,264 of 1,331
articles with the authors' own data or obtained records (95%) were judged to need a statement (the
earlier rule: 86%), and 549 of 672 others (82%) to need none (earlier: 53%); 472 of the 535 articles
reported as lacking a statement (88%) lacked one, and 472 of the 498 that lacked one (95%) were
reported. ``R/data-source.R`` describes the signs and the test in full.

What the signs mean:

* own collection: consent given, people recruited, paid or sent through a recruitment platform, a
  sample description, what the participants did, interviews, animals housed, and a "Participants"
  heading. Each counts only in a sentence that is not about someone else's study and not in the
  future tense (a protocol, counted separately), and that names people or animals with a backbone,
  or stands under a heading about participants: samples, plants and companies are also "recruited",
  "aged" or "surveyed". Not in the acknowledgements, the author contributions or the funding;
* other living things: a paper about insects, plants, microbes or cell lines also writes of
  "adults", "females" and "animals"; there only words that nobody uses for those count;
* how often the paper names people: a paper that hardly names participants or patients is about
  something else; one that names them throughout its method is a study with them;
* paper type, named in the title or abstract, or declared by the publisher: such a paper needs more
  own-collection signs before it counts as collecting data;
* existing data, open resources, obtained records, and figures about groups or things.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple

import numpy as np
import pandas as pd

from metacheck._r import grepl
from metacheck._values import as_str
from metacheck.modules import _data_source_words as W
from metacheck.modules._patterns import rx
from metacheck.modules._sentences import Flags, Sentences

__all__: list[str] = []

_OPEN_PATTERN = "|".join(W.OPEN_RESOURCES)


def _literal(pattern: str) -> str:
    """A word that is in every match of the pattern for an open resource, in the same case.

    Each has a name or an abbreviation outside its optional groups.
    """
    rest = re.sub(r"\([^)]*\)\??|\\[a-zA-Z][+*?]?|[\w.-][?*]", " ", pattern)
    words: list[str] = re.findall(r"[A-Za-z0-9]{2,}", rest)
    return max(words, key=len)


_OPEN_NAMES = tuple(dict.fromkeys(map(_literal, W.OPEN_RESOURCES)))
#: the words a named dataset ends in
_NAMED_ENDS = (
    *("Study", "Survey", "Cohort", "Biobank", "Registry", "Initiative", "Consortium"),
    *("study", "cohort", "release", "wave", "participants", "data", "dataset"),
)


def _ds_has(pattern: str, x: Sequence[Any], ignore_case: bool = True) -> np.ndarray:
    """``grepl(pattern, x, perl = TRUE)`` that keeps going when one text cannot be searched
    (R's ``.ds_has()``/``.search_kept()``); a missing text is searched as ""."""
    if len(x) == 0:
        return np.zeros(0, dtype=bool)
    texts = [
        "" if t is None or t is pd.NA or (isinstance(t, float) and t != t) else str(t) for t in x
    ]
    return np.array(grepl(pattern, texts, ignore_case=ignore_case, perl=True), dtype=bool)


def _ds_count(flag: Any, pid: Any, ids: Sequence[str]) -> np.ndarray:
    """The number of true values per paper, in the order of *ids*."""
    out = np.zeros(len(ids), dtype=int)
    if len(flag) == 0:
        return out
    pos = {p: i for i, p in enumerate(ids)}
    for f, p in zip(np.asarray(flag, dtype=int), pid, strict=True):
        i = pos.get(p)
        if i is not None:
            out[i] += int(f)
    return out


def _ds_module_table(
    prev: Mapping[str, Mapping[str, Any]], module: str, item: str, ids: Sequence[str]
) -> pd.DataFrame | None:
    """A module's table, with every row given a paper_id (``.ds_module_table()``)."""
    x = (prev.get(module) or {}).get(item)
    if not isinstance(x, pd.DataFrame) or len(x) == 0:
        return None
    x = x.copy()
    if len(ids) == 1:
        x["paper_id"] = ids[0]
    elif "paper_id" not in x.columns:
        return None
    x["paper_id"] = x["paper_id"].astype(object).map(lambda v: None if pd.isna(v) else str(v))
    return x


def _ds_col(x: pd.DataFrame, name: str) -> list[Any]:
    """``as.character(x[[name]] %||% NA)``."""
    if name not in x.columns:
        return [None] * len(x)
    return [None if pd.isna(v) else str(v) for v in x[name].tolist()]


def _ds_module_signs(
    prev: Mapping[str, Mapping[str, Any]], ids: Sequence[str], paper: Any = None
) -> dict[str, np.ndarray]:
    """Counts from the results of other modules, per paper (``.ds_module_signs()``)."""
    zero = np.zeros(len(ids), dtype=int)
    names = (
        "power_n",
        "power_apriori",
        "p_n",
        "test_n",
        "dep_earlier_text",
        "dep_others_text",
        "dep_earlier",
        "people_cols",
        "id_cols",
        "sim_cols",
        "material_files",
        "sim_files",
        "prereg_people",
    )
    out = {k: zero.copy() for k in names}

    pw = _ds_module_table(prev, "power", "table", ids)
    if pw is not None:
        out["power_n"] = _ds_count(np.ones(len(pw), dtype=bool), pw["paper_id"], ids)
        kind = [(v or "").lower() if v is not None else "" for v in _ds_col(pw, "power_type")]
        out["power_apriori"] = _ds_count(
            [k in ("apriori", "a priori", "a-priori") for k in kind], pw["paper_id"], ids
        )
    # p-values: from stat_p_exact, or found here when it did not run
    p: Any
    if prev.get("stat_p_exact") is not None:
        p = _ds_module_table(prev, "stat_p_exact", "table", ids)
    else:
        p = None
        if paper is not None:
            from metacheck.text.extract import extract_p_values

            try:
                p = extract_p_values(paper)
            except Exception:  # R: tryCatch(extract_p_values(paper), error = function(e) NULL)
                p = None
        if isinstance(p, pd.DataFrame) and len(p) and len(ids) == 1:
            p = p.copy()
            p["paper_id"] = ids[0]
    if isinstance(p, pd.DataFrame) and len(p) and "paper_id" in p.columns:
        out["p_n"] = _ds_count(
            np.ones(len(p), dtype=bool),
            [None if pd.isna(v) else str(v) for v in p["paper_id"]],
            ids,
        )
    st = _ds_module_table(prev, "stat_check", "table", ids)
    if st is not None:
        out["test_n"] = _ds_count(np.ones(len(st), dtype=bool), st["paper_id"], ids)

    own = _ds_module_table(prev, "repo_check", "ownership", ids)
    own_urls: set[Any] = set()
    if own is not None and {"ownership", "repo_url"} <= set(own.columns):
        text_src = np.array([s == "text" for s in _ds_col(own, "source")])
        own_kind = np.array(_ds_col(own, "ownership"), dtype=object)
        out["dep_earlier_text"] = _ds_count(
            (own_kind == "own_earlier_data") & text_src, own["paper_id"], ids
        )
        out["dep_others_text"] = _ds_count(
            (own_kind == "others_data") & text_src, own["paper_id"], ids
        )
        out["dep_earlier"] = _ds_count(own_kind == "own_earlier_data", own["paper_id"], ids)
        own_urls = set(own["repo_url"][own_kind == "own_this"].tolist())
    files = _ds_module_table(prev, "repo_check", "table", ids)
    if files is not None and "repo_url" in files.columns:
        files = files[files["repo_url"].isin(own_urls)]
        fname = _ds_col(files, "file_name")
        fpath = [p_ if p_ else n for p_, n in zip(_ds_col(files, "file_path"), fname, strict=True)]
        out["material_files"] = _ds_count(_ds_has(W.FILE_MATERIAL, fname), files["paper_id"], ids)
        out["sim_files"] = _ds_count(_ds_has(W.FILE_SIM, fpath), files["paper_id"], ids)
    cols = _ds_module_table(prev, "data_check", "table", ids)
    if cols is not None and "repo_url" in cols.columns:
        cols = cols[cols["repo_url"].isin(own_urls)]
        concept = [c or "" for c in _ds_col(cols, "concept")]
        cname = _ds_col(cols, "column_name")
        out["people_cols"] = _ds_count(
            [c in W.HUMAN_CONCEPTS or c.startswith("qualtrics") for c in concept],
            cols["paper_id"],
            ids,
        )
        out["id_cols"] = _ds_count(_ds_has(W.COL_ID, cname), cols["paper_id"], ids)
        out["sim_cols"] = _ds_count(_ds_has(W.COL_SIM, cname), cols["paper_id"], ids)
    pre = _ds_module_table(prev, "prereg_check", "table", ids)
    # only what prereg_check counts as a preregistration: not an Open-Ended Registration the
    # article does not call one (#324)
    if pre is not None and "counted" in pre.columns:
        counted = [isinstance(v, bool | np.bool_) and bool(v) for v in pre["counted"].tolist()]
        pre = pre[counted].reset_index(drop=True)
    if pre is not None:
        drop = ("link", "id", "ia_url", "paper_id", "via_project", "counted")
        keep = [c for c in pre.columns if c not in drop]
        txt = []
        for r in range(len(pre)):
            vals: list[str] = []
            for c in keep:
                v = pre[c].iloc[r]
                items = v if isinstance(v, (list, tuple, np.ndarray)) else [v]
                vals.extend(str(i) for i in items if not (i is None or pd.isna(i)) and str(i) != "")
            txt.append(" ".join(vals))
        out["prereg_people"] = _ds_count(_ds_has(W.PREREG_PEOPLE, txt), pre["paper_id"], ids)
    return out


#: the signs in words, for the report
_SIGN_WORDS = {
    "consent": "consent",
    "recruit": "recruitment",
    "pay": "payment or a recruitment platform",
    "sample": "a sample description",
    "procedure": "what participants did",
    "interview": "interviews or focus groups",
    "animal": "animals kept, caught or handled",
    "survey": "a questionnaire or survey",
    "specimen": "samples taken from people or animals",
}

_UNDER_PEOPLE = r"participant|subjects|patients|respondents|recruit"
_PLATFORM = r"(?-i:Prolific|MTurk|Mechanical\s+Turk|CloudResearch)"
_INTERVIEW = r"interviews?|interviewed|focus\s+groups?"
_QUESTIONNAIRE = r"questionnaire|respondent|online\s+survey"
_SPECIMEN = r"\b(teeth|molars|premolars|donors?|blood|serum|saliva)\b"
_DEPOSITED = r"\b(deposited|accession)\b"
COMMON_ENGLISH = r"\b(the|of|and|was|were|is|are|with)\b"
_CREDIT_TYPES = frozenset(
    {"acknowledgment", "author_contributions", "funding", "coi", "data_availability"}
)


class _Papers:
    """The sentences of some papers, and a count of sentences for each paper."""

    def __init__(self, sent: pd.DataFrame, ids: Sequence[str]) -> None:
        self.ids = list(ids)
        at = {p: i for i, p in enumerate(self.ids)}
        rows, self.paper = [], np.zeros(0, dtype=np.intp)
        papers = []
        for row, p in enumerate(map(as_str, sent["paper_id"].tolist()) if len(sent) else ()):
            if p in at:
                rows.append(row)
                papers.append(at[p])
        self.sent = sent.iloc[rows].reset_index(drop=True)
        self.paper = np.array(papers, dtype=np.intp)
        self.text = self.column("text")
        self.header = self.column("header")
        self.section_type = self.column("section_type")
        self.sentences = Sentences(self.text)
        self.headers = Sentences(self.header)

    def column(self, name: str) -> list[str]:
        if name not in self.sent.columns:
            return [""] * len(self.sent)
        return [as_str(v) or "" for v in self.sent[name].tolist()]

    def count(self, flag: np.ndarray) -> np.ndarray:
        """The number of true values for each paper."""
        out = np.bincount(self.paper[flag], minlength=len(self.ids))
        return np.asarray(out).astype(int, copy=False)


class _Signs:
    """The signs in the text of some papers: counts for each paper, and flags per sentence."""

    def __init__(self, p: _Papers, titles: list[str], types: list[str]) -> None:
        self.counts: dict[str, np.ndarray] = {}
        self._sentences(p, titles)
        self._kinds(p)
        self._sources(p, titles)
        self._language(p)
        self._title_and_headings(p, titles, types)

    def _sentences(self, p: _Papers, titles: list[str]) -> None:
        """Each sentence: whose study it is about, when, and whether it names people or animals."""
        has, count = p.sentences.has, p.count
        self.abstract = np.array(
            [
                s == "abstract" or h.strip().lower() == "abstract"
                for s, h in zip(p.section_type, p.header, strict=True)
            ],
            dtype=bool,
        )
        parts: list[list[str]] = [[] for _ in p.ids]
        for i in np.flatnonzero(self.abstract).tolist():
            parts[p.paper[i]].append(p.text[i])
        self.title_abstract = [f"{t} . {' '.join(a)}" for t, a in zip(titles, parts, strict=True)]

        self.first = has(W.FIRST)
        self.others = has(W.OTHERS, ignore_case=False)
        self.named = has(W.NAMED, ignore_case=False, needs=_NAMED_ENDS)
        self.future = has(W.FUTURE)
        self.no_recruit = has(W.NO_RECRUIT)
        self.method = p.headers.has_each(W.HEAD_METHOD)
        # not in the acknowledgements, the author contributions, the funding, and the statement on
        # the availability of the authors' own data
        self.credit = p.headers.has_each(W.HEAD_CREDIT) | np.array(
            [s in _CREDIT_TYPES for s in p.section_type], dtype=bool
        )
        # a part about the data or the method; open-resource wording also counts in the abstract
        self.source = p.headers.has_each(W.HEAD_SOURCE) & ~self.credit

        # a sign counts in a sentence about people or animals, outside the parts that thank people
        # or say who did what
        human = has(W.HUMAN)
        vertebrate = has(W.VERTEBRATE)
        unit = has(W.UNIT)
        # in a paper about insects, plants or cells, only the words that nobody uses for those
        species = has(W.SPECIES, among=vertebrate)
        species &= ~has(W.REAGENT, among=species)
        self.other_life = has(W.OTHER_LIFE)
        other_life = count(self.other_life)
        ta = self.title_abstract
        other_paper = (other_life >= 10) & (
            (other_life > 3 * count((unit | species) & ~self.others))
            | (_ds_has(W.OTHER_LIFE, ta) & ~_ds_has(W.SPECIES, ta) & ~_ds_has(W.HUMAN, ta))
        )
        loose = other_paper[p.paper]
        self.human = np.where(loose, unit, human)
        self.vertebrate = np.where(loose, species, vertebrate)
        body = ~self.others & ~self.credit
        source = ~self.others & self.source
        self.counts.update(
            unit=count(unit & body),
            unit_src=count(unit & source),
            human=count(self.human & body),
            human_src=count(self.human & source),
            vert=count(species & body),
            vert_src=count(self.vertebrate & ~self.others & (self.source | self.method)),
            vert_ta=_ds_has(W.SPECIES, ta).astype(int),
            other_life=other_life,
        )

    def _kinds(self, p: _Papers) -> None:
        """The signs of the authors' own collection of data."""
        has = p.sentences.has
        possible = ~self.no_recruit & ~self.credit & ~has(r"\bsimulat")
        under = p.headers.has_each(_UNDER_PEOPLE)
        person = self.human | under
        alive = person | self.vertebrate
        vert_paper = (self.counts["vert"] >= 8) & (self.counts["vert_ta"] > 0)

        def counts_for(kind: str, hit: Flags) -> Flags:
            """The sentences with the words of a kind that are about people or animals."""
            if kind == "consent":
                return hit & ~has(W.NOT_CONSENT, among=hit)
            if kind == "recruit":
                # not the people who coded the data
                return hit & person & ~has(W.HELPERS, among=hit)
            if kind == "pay":
                return hit & (person | has(_PLATFORM, among=hit))
            if kind in ("sample", "procedure"):
                return hit & alive
            if kind == "interview":
                return hit & (person | has(_INTERVIEW, among=hit))
            if kind == "animal":
                # a paper about one species often gives only its Latin name
                named = self.vertebrate | (vert_paper[p.paper] & ~self.other_life)
                return hit & named & ~has(W.NOT_SPECIMEN, among=hit)
            if kind == "survey":
                # "surveys were conducted at 40 plots", "tissue was taken from the leaf"
                return hit & (person | has(_QUESTIONNAIRE, among=hit))
            if kind == "specimen":
                about = self.human | self.vertebrate | has(_SPECIMEN, among=hit)
                return hit & about & ~has(W.NOT_SPECIMEN, among=hit)
            return hit

        self.own = np.zeros(len(p.text), dtype=bool)
        for kind, pattern in W.KINDS.items():
            hit = has(pattern) & possible
            if kind == "animal":
                hit |= has(W.ANIMAL_SUBJECT, among=self.vertebrate & possible)
            hit = counts_for(kind, hit)
            others = self.others
            if kind in ("recruit", "pay"):
                others = others & ~has(W.OURS, among=hit & others)
            about_others = others | (self.named & ~self.first)
            if kind == "recruit":
                about_others = about_others | (has(W.COHORT, among=hit) & ~self.first)
            hit = hit & ~about_others
            own = hit & ~self.future
            self.counts[f"{kind}_own"] = p.count(own)
            self.counts[f"{kind}_meth"] = p.count(own & self.method)
            self.counts[f"{kind}_first"] = p.count(own & self.first)
            self.counts[f"{kind}_fut"] = p.count(hit & self.future)
            if kind in W.PEOPLE_KINDS:
                self.own |= own

    def _sources(self, p: _Papers, titles: list[str]) -> None:
        """The signs of existing data, open resources, records, and papers without such data."""
        has, count = p.sentences.has, p.count
        # not a deposit the authors made: "deposited in the Gene Expression Omnibus"
        self.open = has(_OPEN_PATTERN, ignore_case=False, needs=_OPEN_NAMES) & ~self.credit
        self.open &= ~has(_DEPOSITED, among=self.open)
        self.public = has(W.PUBLIC)
        # said of software, not of data: looked for again without these words
        for i in np.flatnonzero(has(W.PUBLIC_TOOL)).tolist():
            rest = rx(W.PUBLIC_TOOL).sub(" ", p.text[i])
            self.public[i] = rx(W.PUBLIC).search(rest) is not None
        self.public &= ~has(W.NOT_PUBLIC, among=self.public)
        self.public &= self.source | self.abstract
        self.records = has(W.RECORDS)
        self.existing = has(W.EXISTING) & ~self.others
        self.earlier = has(W.EARLIER)
        self.aggregate = has(W.AGGREGATE)
        # not "No datasets were generated or analysed during the current study", which authors
        # choose from a list when they share nothing
        self.no_data = has(W.NO_DATA) & ~self.credit
        self.named_source = self.named & ~self.others & self.source
        self.counts.update(
            future=count(self.future),
            aggregate=count(self.aggregate),
            individual=count(has(W.INDIVIDUAL) & ~self.others),
            museum=count(has(W.MUSEUM) & ~self.others),
            public_src=count(self.public),
            open_src=count(self.open & (self.source | self.abstract)),
            open_any=count(self.open),
            open_title=_ds_has(_OPEN_PATTERN, titles, ignore_case=False).astype(int),
            records=count(self.records),
            no_recruit=count(self.no_recruit),
            no_data=count(self.no_data),
            earlier=count(self.earlier),
            existing=count(self.existing),
            existing_src=count(self.existing & self.source),
            named_src=count(self.named_source),
            **{f"{kind}_body": count(has(pattern)) for kind, pattern in W.BODY.items()},
        )

    def _language(self, p: _Papers) -> None:
        """The length of each text, and whether it is in another language than English."""
        length = np.array([len(t) for t in p.text], dtype=int)
        n = len(p.ids)
        # A row of a table is no sentence. Metacheck counts them, so that an English article with
        # long tables is taken for one in another language.
        in_table = np.array([v == "table_cell" for v in p.column("place")], dtype=bool)
        sentence = (length >= 40) & ~in_table
        n_sentence = p.count(sentence)
        # fewer than half of its sentences hold one of the most common English words (95% or more
        # do in an English article)
        english = p.count(sentence & p.sentences.has(COMMON_ENGLISH))
        self.counts.update(
            n_chars=np.bincount(p.paper, weights=length, minlength=n).astype(int, copy=False),
            n_sent=np.bincount(p.paper, minlength=n).astype(int, copy=False),
            other_language=((n_sentence >= 10) & (english < n_sentence / 2)).astype(int),
        )

    def _title_and_headings(self, p: _Papers, titles: list[str], types: list[str]) -> None:
        ta = self.title_abstract

        def flag(pattern: str, x: list[str], ignore_case: bool = True) -> np.ndarray:
            return _ds_has(pattern, x, ignore_case=ignore_case)

        kind = {k: flag(pattern, ta) for k, pattern in W.TYPE.items()}
        comment = flag(W.COMMENT_TITLE, titles)
        review_title = flag(W.REVIEW_TITLE, titles)
        declared_comment = flag(W.DECLARED["comment"], types)
        kind["review"] |= review_title | (flag(W.DECLARED["review"], types) & ~declared_comment)
        flags = {
            **{f"{k}_ta": v for k, v in kind.items()},
            "declared_comment": declared_comment & ~comment,
            "comment_title": comment | declared_comment,
            "review_title": review_title | flag(W.TYPE["review"], titles),
            "case_ta": flag(W.CASE, ta),
            "existing_ta": flag(W.EXISTING, ta),
            "named_ta": flag(W.NAMED, ta, ignore_case=False),
        }
        self.counts.update({k: v.astype(int) for k, v in flags.items()})
        heads: list[dict[str, None]] = [{} for _ in p.ids]
        for h, i in zip(p.header, p.paper.tolist(), strict=True):
            if h:
                heads[i][h] = None
        for name, pattern, ignore_case in (
            ("head_participants", W.HEAD_PARTICIPANTS, True),
            ("head_method", W.HEAD_METHOD, True),
            ("named_head", W.NAMED, False),
        ):
            self.counts[name] = np.array(
                [int(flag(pattern, list(h), ignore_case).sum()) for h in heads], dtype=int
            )


class _Decision(NamedTuple):
    """The class of each paper, and what it rested on (``.ds_rule()``)."""

    out: np.ndarray
    review: np.ndarray
    comment: np.ndarray
    open: np.ndarray
    future_n: np.ndarray
    own_mod: np.ndarray
    few: np.ndarray
    silent: np.ndarray


def _rule(d: Mapping[str, np.ndarray]) -> _Decision:
    """Where the data came from, decided from the counts of the signs (``.ds_rule()``)."""

    def kinds(suffix: str, ks: Sequence[str] = W.PEOPLE_KINDS) -> np.ndarray:
        return np.sum([d[k + suffix] > 0 for k in ks], axis=0)

    def some(*names: str) -> np.ndarray:
        """Whether a paper has any of these signs."""
        return np.any([d[n] > 0 for n in names], axis=0)

    # a heading such as "Sample" or "Procedure" also stands in papers about companies or plants
    head = some("head_participants") & (some("unit", "vert_src") | (d["human_src"] >= 3))
    people = kinds("_own") + head
    own_n = people + some("generic_own") + some("power_n") + some("people_cols")
    meth_n = kinds("_meth") + head
    first_n = kinds("_first", ("consent", "recruit", "interview"))
    contact = some("recruit_own", "pay_own", "consent_own")
    future_n = kinds("_fut")
    results = some("p_n", "test_n")
    # many empirical papers write that they began with a literature review, and a "review" of
    # patient records is no review of studies
    review = (some("review_ta") | (some("literature_ta") & (people < 2))) & ~(
        some("existing_src") & some("individual") & results
    )
    method = some("tutorial_ta", "simulation_ta")
    # "we argue" is also said in the abstract of an empirical paper
    comment = some("comment_title", "commentary_ta") | (some("argue_ta") & (people == 0) & ~results)
    typed = review | method | comment
    typed_body = (
        (d["review_body"] >= 2) | (d["simulation_body"] >= 3) | some("theory_body", "papers_body")
    )
    bare = ~some("head_method", "consent_own", "sample_own", "procedure_first") & ~results
    # animals handled, in a paper that names them throughout
    handled = some("animal_own") & (d["vert"] >= 10)
    # the own-collection evidence the paper type asks for
    own_ok = np.where(
        review,
        (first_n >= 1) & (own_n >= 3),
        np.where(
            method | comment, contact & (own_n >= 2), (people >= 1) & ((own_n >= 2) | (meth_n >= 1))
        ),
    ).astype(bool)
    # a paper that reports an experiment, survey or trial of its own beside its review, simulation
    # or argument: many signs, in the method part
    strong = (
        (meth_n >= 3)
        | (contact & (meth_n >= 2))
        | ((people >= 2) & (d["unit_src"] >= 5))
        | ((people >= 3) & (d["unit"] >= 20))
    )
    # a review named in the title describes the participants of its studies
    own_ok |= typed & (
        (strong & (~some("review_title") | (first_n >= 1)))
        | (d["interview_meth"] >= 2)
        | (d["survey_meth"] >= 2)
        | (some("head_participants") & (d["procedure_meth"] >= 2))
    )
    out = np.full(len(people), "uncertain", dtype=object)
    out[typed & ~own_ok] = "none"
    out[~typed & (typed_body | bare) & (own_n <= 1) & (d["unit_src"] < 5) & ~handled] = "none"
    out[own_ok] = "own"
    # existing data: strong signs win unless the authors recruited or paid people themselves; weak
    # signs decide only when nothing else did
    ex_strong = some(
        "existing_ta", "existing_src", "no_recruit", "dep_others_text", "named_ta", "named_head"
    ) | (d["named_src"] >= 2)
    ex_weak = some("existing", "earlier", "dep_earlier_text")
    # a paper named after an open resource says who that resource recruited
    own_contact = (
        (some("recruit_own") & ~(some("open_title") & ~some("recruit_meth")))
        | some("pay_own")
        | ((d["animal_own"] >= 3) & some("animal_meth"))
    )
    out[ex_strong & ~own_contact & ~typed] = "existing"
    out[ex_weak & ~typed & (out == "uncertain")] = "existing"
    out[ex_weak & ~typed & (out == "none") & (some("sample_own") | results)] = "existing"
    # figures about groups or things, or the paper's statement that it has no data, overrule all but
    # the authors' own contact with people (or two of the signs in the method: a study of their own
    # beside the figures)
    groups = (
        (d["aggregate"] >= 2)
        & ~some("individual")
        & (d["unit"] < 10)
        & ~((people >= 2) & (meth_n >= 2))
    )
    out[
        (groups | some("no_data"))
        & ~contact
        & ~strong
        & (d["unit_src"] < 5)
        & ~(some("survey_own") & (people >= 2))
    ] = "none"
    out[(d["aggregate"] >= 2) & some("individual") & ~contact & ~typed & (out == "none")] = (
        "existing"
    )
    # the other modules: a preregistration about participants, an a-priori power analysis,
    # participant-number columns or study materials in the authors' own deposit, t- or F-tests, or an
    # earlier deposit of their own
    own_mod = np.sum(
        [
            d[n] > 0
            for n in (
                "prereg_people",
                "power_apriori",
                "id_cols",
                "material_files",
                "test_n",
                "dep_earlier",
            )
        ],
        axis=0,
    )
    told = (own_mod >= 1) & (people >= 1)
    out[(out == "existing") & told & ~some("existing_ta", "no_recruit")] = "own"
    out[(out == "uncertain") & told] = "own"
    out[(out == "uncertain") & (own_mod == 0) & some("sim_cols", "sim_files")] = "none"
    # protocols: collection in the future tense and no results
    planned = (future_n >= 1) | (some("protocol_ta") & (d["future"] >= 2))
    out[planned & ~results & (out != "own")] = "own"
    # open resources and obtained records (named once, it is not the source: "a sample matched to
    # the American Community Survey")
    open_ = (
        some("open_title")
        | (
            some("open_src")
            & (
                (d["open_any"] >= 2)
                | (people == 0)
                | ((out == "existing") & ~some("recruit_own", "sample_own"))
            )
        )
        | (d["open_any"] >= 3)
    )
    # beside an open resource, the authors' own animals or participants (unless the resource is
    # named throughout and no sentence says "we": then these say how the resource was made)
    own_too = some(
        "consent_meth",
        "procedure_meth",
        "interview_meth",
        "animal_own",
        "specimen_own",
        "survey_meth",
    ) & ~(
        (d["open_any"] >= 5)
        & ~some("animal_own", "specimen_own", "survey_first", "procedure_first")
        & (first_n == 0)
    )
    records = some("records")
    out[(out == "own") & open_ & ~own_contact & ~own_too & ~records] = "open_resource"
    ex = out == "existing"
    out[ex & records] = "existing_records"
    ex &= ~records
    # a public dataset beside participants who gave consent for this study: the public data do not
    # decide (a well-known resource named throughout does)
    beside = ex & some("public_src") & ~open_ & some("consent_own")
    out[beside] = np.where(own_ok[beside], "own", "existing_unclear")
    ex &= ~beside
    out[ex] = np.where((some("public_src") | open_)[ex], "open_resource", "existing_unclear")
    # papers about people name them often: existing data in a paper that hardly does are about
    # companies, regions, texts, plants or the weather (not when the method gives the age or sex of
    # a sample, and there are results)
    few = (
        ~(some("sample_meth") & results)
        & (d["n_sent"] >= 30)
        & (d["unit"] <= 2)
        & (d["human_src"] <= 4)
        & ~some("individual", "specimen_own")
        & ~contact
        & ~(some("animal_own") & (d["vert"] >= 5))
    )
    hardly = few | ((d["n_sent"] >= 30) & (people == 0) & (d["unit"] <= 3) & ~some("unit_src"))
    out[(out == "existing_unclear") & hardly & (d["vert_src"] < 2)] = "none"
    out[(out == "uncertain") & few & (people <= 1) & (d["vert_src"] < 2) & ~some("animal_own")] = (
        "none"
    )
    # animals from a museum: nobody caught them for the study
    out[
        np.isin(out, ["own", "existing_unclear", "uncertain"])
        & (d["museum"] >= 3)
        & ~contact
        & ~some("animal_own")
        & (d["unit"] <= 2)
        & (some("vert_ta") | (d["vert"] > d["human"]))
    ] = "none"
    # and one that names participants or patients throughout its method is a study with them
    throughout = (d["unit"] >= 6) & (d["unit_src"] >= 3)
    out[
        (out == "uncertain")
        & throughout
        & ~typed
        & ((own_n > 0) | results | ((d["unit"] >= 10) & (d["unit_src"] >= 6)))
    ] = "own"
    # animals handled, in a paper that names them throughout
    out[(out == "uncertain") & some("animal_own") & (d["vert"] >= 5)] = "own"
    # one sign that they collected data, and results of tests: a study with people or animals; no
    # sign and no results: a text about people (an age or a percentage of women alone can be about
    # anyone, as in the introduction: it must be in the method, or in a text that names
    # participants)
    thin = (people == 1) & (
        (some("sample_own") & ~some("sample_meth") & (d["unit"] < 8))
        | (
            (d["animal_own"] == 1)
            & ~some("animal_meth", "vert_ta")
            & (d["vert_src"] < 2)
            & (d["vert"] < 5)
        )
    )
    out[(out == "own") & thin & (own_n <= 2) & (own_mod == 0)] = "uncertain"
    out[
        (out == "uncertain")
        & (((people >= 1) & results & ~thin) | (d["animal_own"] >= 2) | some("animal_meth"))
    ] = "own"
    out[
        (out == "uncertain")
        & some("vert_ta")
        & results
        & (
            (d["vert_src"] >= 5)
            | ((d["vert"] >= 10) & some("generic_own", "animal_own"))
            | (d["vert"] >= 20)
        )
    ] = "own"
    silent = (
        (out == "uncertain")
        & (people - thin == 0)
        & ~results
        & ~some("individual")
        & (d["unit_src"] <= 2)
        & (d["n_sent"] >= 30)
    )
    out[silent] = "none"
    # a case report is about a patient of the authors (some journals publish these as letters)
    out[some("case_ta") & (~comment | (some("declared_comment") & (d["unit"] >= 5)))] = "own"
    # the signs are English words
    out[some("other_language")] = "other_language"
    return _Decision(out, review, comment, open_, future_n, own_mod, few, silent)


def _reasons(d: Mapping[str, np.ndarray], rule: _Decision, i: int) -> list[str]:
    """What the decision about paper *i* rested on, in words.

    Only the signs behind the class the paper got, so that outweighed signs are not listed as
    reasons.
    """

    def some(*names: str) -> bool:
        return any(d[n][i] > 0 for n in names)

    def told(*reasons: tuple[bool, str]) -> list[str]:
        return [words for given, words in reasons if given]

    people = [_SIGN_WORDS[k] for k in W.PEOPLE_KINDS if some(f"{k}_own")]
    people += told((some("head_participants"), "a Participants or Procedure heading"))
    existing = told(
        (some("existing_ta", "existing_src", "existing"), "existing-data wording"),
        (some("earlier", "dep_earlier_text"), "an earlier study"),
        (some("named_ta", "named_src", "named_head"), "a named study, survey or cohort"),
        (some("no_recruit"), "a statement that nobody was recruited"),
    )
    kind = told(
        (rule.review[i], "a review or meta-analysis named in the title or abstract"),
        (some("tutorial_ta"), "a tutorial or software paper named in the title or abstract"),
        (some("simulation_ta"), "a simulation study named in the title or abstract"),
        (rule.comment[i], "a commentary"),
        (d["review_body"][i] >= 2, "a literature search"),
        (d["simulation_body"][i] >= 3, "simulations"),
        (some("theory_body"), "theorems or proofs"),
        (some("papers_body"), "coding of published papers"),
        (d["aggregate"][i] >= 2 and not some("individual"), "figures about groups or things"),
        (some("no_data"), "a statement that there are no data"),
        (
            some("sim_cols", "sim_files") and rule.own_mod[i] == 0,
            "simulation files in the authors' deposit",
        ),
        (rule.few[i], "a text that hardly names participants or patients"),
        (
            rule.silent[i],
            "no sign that the authors collected data and no statistical results",
        ),
    )
    reasons = {
        "own": people
        + told(
            (rule.future_n[i] > 0, "collection in the future tense"),
            (
                rule.own_mod[i] > 0,
                "results of other modules (preregistration, power analysis, tests or shared data)",
            ),
        ),
        "existing_records": [*existing, "signs of records obtained for this study"],
        "existing_unclear": existing + people,
        "open_resource": told(
            (rule.open[i], "a well-known open resource"),
            (some("public_src"), "wording that the data are openly available"),
        ),
        "none": kind,
        "uncertain": people + existing + kind,
    }
    return reasons.get(rule.out[i], [])


_TYPE_WORDS = "|".join(pattern for kind, pattern in W.TYPE.items() if kind != "protocol")


def _evidence(p: _Papers, s: _Signs, out: np.ndarray) -> pd.DataFrame:
    """The sentences behind each decision, with what they are a ``sign`` of."""
    cls = out[p.paper]
    existing = np.isin(cls, ["existing_records", "existing_unclear"])
    sign = np.full(len(cls), None, dtype=object)
    sign[(cls == "own") & (s.own | s.future)] = "own"
    sign[existing & (s.existing | s.earlier | s.no_recruit | s.named_source)] = "existing"
    sign[(cls == "existing_records") & s.records] = "records"
    sign[(cls == "open_resource") & (s.open | s.public)] = "open"
    none = cls == "none"
    kind = p.sentences.has(_TYPE_WORDS, among=none & s.abstract)
    sign[none & (s.no_data | s.aggregate | kind)] = "none"
    keep = np.flatnonzero([v is not None for v in sign])
    evidence = p.sent.iloc[keep].reset_index(drop=True)
    evidence["sign"] = pd.Series(sign[keep].tolist(), dtype="string")
    return evidence


def _data_source(
    sent: pd.DataFrame,
    ids: Sequence[str],
    info: pd.DataFrame | None = None,
    prev: Mapping[str, Mapping[str, Any]] | None = None,
    paper: Any = None,
    forced_none: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Port of ``.data_source()``: sort each paper by where its data came from.

    *sent* is ``text_search(paper)`` (every sentence, with ``paper_id``, ``text``, ``header`` and
    ``section_type``), *ids* the paper IDs, *info* a table with ``paper_id``, ``title`` and
    ``article_type``, *prev* the results of the modules that ran before, and *paper* the paper (its
    p-values are found in the text when ``stat_p_exact`` did not run). *forced_none* maps the IDs
    of papers that bibr classifies as a type without data from participants to the type's name
    (D85): they are sorted as ``none``.

    Returns a dict with ``summary`` (one row per paper: ``paper_id``, ``data_source``,
    ``needs_ethics``, ``signs``), ``evidence`` (the sentences behind the decision, with a ``sign``
    column) and ``features``.

    ``data_source`` is ``own`` (the authors collected the data, now or earlier, or will: a
    protocol), ``existing_records`` (existing records obtained for this study),
    ``existing_unclear`` (existing data, neither open nor obtained wording), ``open_resource``,
    ``none`` (no data about people), ``uncertain``, ``other_language`` (an article that is not in
    English) or ``no_text``. ``needs_ethics`` is true for the first three, false for
    ``open_resource`` and ``none``, and missing otherwise.
    """
    forced_none = forced_none or {}
    p = _Papers(sent, ids)

    def told(name: str) -> list[str]:
        """What the info tables say about each paper."""
        known: dict[str, str] = {}
        if isinstance(info, pd.DataFrame) and name in info.columns:
            for pid, v in zip(info["paper_id"].tolist(), info[name].tolist(), strict=True):
                known.setdefault(str(pid), as_str(v) or "")
        return [known.get(i, "") for i in p.ids]

    signs = _Signs(p, told("title"), told("article_type"))
    d = {**signs.counts, **_ds_module_signs(prev or {}, p.ids, paper)}
    rule = _rule(d)
    out = rule.out
    # D85: a paper bibr classifies as a review, commentary, erratum, ... collects no data from
    # participants, whatever its sentences about participants say
    forced = [i in forced_none for i in p.ids]
    out[np.array(forced, dtype=bool)] = "none"
    out[d["n_chars"] == 0] = "no_text"

    reasons = [_reasons(d, rule, i) for i in range(len(p.ids))]
    for i, pid in enumerate(p.ids):
        if forced[i] and out[i] == "none":
            reasons[i].append(f"a paper type bibr classifies as {forced_none[pid]}")
    needs = {"own": True, "existing_records": True, "existing_unclear": True} | {
        "open_resource": False,
        "none": False,
    }
    summary = pd.DataFrame(
        {
            "paper_id": pd.Series(p.ids, dtype="string"),
            "data_source": pd.Series(out.tolist(), dtype="string"),
            "needs_ethics": pd.Series([needs.get(o) for o in out], dtype="boolean"),
            "signs": pd.Series(["; ".join(r) for r in reasons], dtype="string"),
        }
    )
    features = pd.DataFrame({**d, "paper_id": p.ids})
    return {"summary": summary, "evidence": _evidence(p, signs, out), "features": features}
