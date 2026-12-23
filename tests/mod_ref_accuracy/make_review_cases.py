"""Write ``parity/cases/mod_ref_accuracy_review.yaml`` (the adversarial-review cases).

Each case edits the demo paper with the helpers in ``tests/mod_ref_accuracy/edits.R``
(R) and ``tests/mod_ref_accuracy/edits.py`` (Python, bound to ``E`` below), aimed at
branches the first round of cases did not reach: character years parsed by
``as.numeric()``, character author records, extreme argument values, DOI URLs,
missing record DOIs, line breaks in report tables, incompatible join keys (a dplyr
error), unsorted paper lists and odd cross-references.

    .venv/bin/python tests/mod_ref_accuracy/make_review_cases.py
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "parity" / "cases" / "mod_ref_accuracy_review.yaml"

R_PRE = 'source(file.path(root, "tests/mod_ref_accuracy/edits.R")); '
PY_WRAP = '(lambda E: {})(__import__("tests.mod_ref_accuracy.edits", fromlist=["x"]))'

SUGGEST_R = 'ra_demo(list(list("bib", 1L, "doi", ""), list("bib", 5L, "doi", ""), list("bib_match", 4L, "title", ""), list("bib_match", 4L, "score", 0.618)))'
SUGGEST_PY = "E.ra_demo([('bib', 1, 'doi', ''), ('bib', 5, 'doi', ''), ('bib_match', 4, 'title', ''), ('bib_match', 4, 'score', 0.618)])"

# (id, module, R paper expression, Python paper expression, extra args, report tables?)
CASES: list[tuple[str, str, str, str, dict[str, Any], bool]] = [
    # ---- ref_accuracy -------------------------------------------------------
    (
        "ref_accuracy.year.character",
        "ref_accuracy",
        'ra_setcol(ra_demo(), "bib", "year", c("2025", "１９９０", "0x7DE", "0x1.f8p10", " 2021\\n"))',
        "E.ra_setcol(E.ra_demo(), 'bib', 'year', ['2025', '１９９０', '0x7DE', '0x1.f8p10', ' 2021\\n'], 'string')",
        {},
        True,
    ),
    (
        "ref_accuracy.year.character_ws",
        "ref_accuracy",
        'ra_setcol(ra_demo(), "bib", "year", c("2025", "1990 ", " 2014", "2018\\f", "in press"))',
        "E.ra_setcol(E.ra_demo(), 'bib', 'year', ['2025', '1990 ', ' 2014', '2018\\f', 'in press'], 'string')",
        {},
        False,
    ),
    (
        "ref_accuracy.authors.character_column",
        "ref_accuracy",
        'ra_setcol(ra_demo(), "bib_match", "authors", c("Eagly, A; Wood, W", "Nobody, X", NA))',
        "E.ra_setcol(E.ra_demo(), 'bib_match', 'authors', ['Eagly, A; Wood, W', 'Nobody, X', None], 'string')",
        {},
        True,
    ),
    (
        "ref_accuracy.min_mismatches_0",
        "ref_accuracy",
        "ra_demo()",
        "E.ra_demo()",
        {"min_mismatches": 0},
        True,
    ),
    (
        "ref_accuracy.max_authors_negative",
        "ref_accuracy",
        'ra_demo(list(list("bib", 2L, "authors", "Nobody, X")))',
        "E.ra_demo([('bib', 2, 'authors', 'Nobody, X')])",
        {"max_authors": -1},
        True,
    ),
    (
        "ref_accuracy.max_authors_0",
        "ref_accuracy",
        'ra_demo(list(list("bib", 2L, "authors", "Nobody, X")))',
        "E.ra_demo([('bib', 2, 'authors', 'Nobody, X')])",
        {"max_authors": 0},
        False,
    ),
    (
        "ref_accuracy.max_authors_fractional",
        "ref_accuracy",
        'ra_demo(list(list("bib", 4L, "doi", "10.1177/2515245918770963"), list("bib", 4L, "authors", "Nobody, X"), list("bib", 2L, "authors", "Nobody, X")))',
        "E.ra_demo([('bib', 4, 'doi', '10.1177/2515245918770963'), ('bib', 4, 'authors', 'Nobody, X'), ('bib', 2, 'authors', 'Nobody, X')])",
        {"max_authors": -1.5},
        True,
    ),
    (
        "ref_accuracy.max_authors_fractional_small",
        "ref_accuracy",
        'ra_demo(list(list("bib", 4L, "doi", "10.1177/2515245918770963"), list("bib", 4L, "authors", "Nobody, X"), list("bib", 2L, "authors", "Nobody, X")))',
        "E.ra_demo([('bib', 4, 'doi', '10.1177/2515245918770963'), ('bib', 4, 'authors', 'Nobody, X'), ('bib', 2, 'authors', 'Nobody, X')])",
        {"max_authors": -0.5},
        True,
    ),
    (
        "ref_accuracy.max_authors_inf",
        "ref_accuracy",
        'ra_demo(list(list("bib", 4L, "doi", "10.1177/2515245918770963"), list("bib", 4L, "authors", "Lakens, D; Scheel, A")))',
        "E.ra_demo([('bib', 4, 'doi', '10.1177/2515245918770963'), ('bib', 4, 'authors', 'Lakens, D; Scheel, A')])",
        {"max_authors": float("inf")},
        True,
    ),
    (
        "ref_accuracy.title_similarity_1",
        "ref_accuracy",
        "ra_demo()",
        "E.ra_demo()",
        {"title_similarity": 1.0},
        True,
    ),
    (
        "ref_accuracy.year_tolerance_negative",
        "ref_accuracy",
        "ra_demo()",
        "E.ra_demo()",
        {"year_tolerance": -1},
        True,
    ),
    (
        "ref_accuracy.suggest.boundary",
        "ref_accuracy",
        SUGGEST_R,
        SUGGEST_PY,
        {"suggest_score": 61.8},
        True,
    ),
    (
        "ref_accuracy.suggest.zero",
        "ref_accuracy",
        'ra_demo(list(list("bib", 1L, "doi", ""), list("bib", 5L, "doi", ""), list("bib_match", 4L, "title", ""), list("bib_match", 4L, "doi", "")))',
        "E.ra_demo([('bib', 1, 'doi', ''), ('bib', 5, 'doi', ''), ('bib_match', 4, 'title', ''), ('bib_match', 4, 'doi', '')])",
        {"suggest_score": 0},
        True,
    ),
    (
        "ref_accuracy.doi.url",
        "ref_accuracy",
        'ra_demo(list(list("bib", 1L, "doi", "https://doi.org/10.5281/zenodo.2669586"), list("bib", 3L, "doi", "HTTPS://doi.org/10.1177/0956797614520714")))',
        "E.ra_demo([('bib', 1, 'doi', 'https://doi.org/10.5281/zenodo.2669586'), ('bib', 3, 'doi', 'HTTPS://doi.org/10.1177/0956797614520714')])",
        {},
        True,
    ),
    (
        "ref_accuracy.doi.record_missing",
        "ref_accuracy",
        'ra_demo(list(list("bib_match", 3L, "doi", NA), list("bib", 3L, "title", "Zzz totally different"), list("bib_match", 4L, "doi", ""), list("bib", 4L, "doi", "10.1177/2515245918770963"), list("bib", 4L, "year", 2010L)))',
        "E.ra_demo([('bib_match', 3, 'doi', None), ('bib', 3, 'title', 'Zzz totally different'), ('bib_match', 4, 'doi', ''), ('bib', 4, 'doi', '10.1177/2515245918770963'), ('bib', 4, 'year', 2010)])",
        {},
        True,
    ),
    (
        "ref_accuracy.report.line_breaks",
        "ref_accuracy",
        'ra_text(ra_text(ra_demo(list(list("bib", 3L, "title", "Zzz"), list("bib", 5L, "doi", ""))), 32L, "Gino, F.\\nEvil genius.\\n"), 34L, "Line one\\nline two")',
        "E.ra_text(E.ra_text(E.ra_demo([('bib', 3, 'title', 'Zzz'), ('bib', 5, 'doi', '')]), 32, 'Gino, F.\\nEvil genius.\\n'), 34, 'Line one\\nline two')",
        {},
        True,
    ),
    (
        "ref_accuracy.authors.metacharacters",
        "ref_accuracy",
        'ra_demo(list(list("bib_match", 2L, "authors", data.frame(given = c("A", "B", "C", "D", "E"), family = c("O\'Brien (Jr.)", "Smith+Jones", "Ng.", "[x]", "-"))), list("bib", 2L, "authors", "O’Brien (Jr.), A; Smith+Jones, B; Ng., C; [x], D"), list("bib_match", 3L, "authors", data.frame(given = c("F", "S"), family = c("Gino", "Wilter.muth")))))',
        "E.ra_demo([('bib_match', 2, 'authors', [{'given': g, 'family': f} for g, f in zip('ABCDE', [\"O'Brien (Jr.)\", 'Smith+Jones', 'Ng.', '[x]', '-'])]), ('bib', 2, 'authors', 'O’Brien (Jr.), A; Smith+Jones, B; Ng., C; [x], D'), ('bib_match', 3, 'authors', [{'given': 'F', 'family': 'Gino'}, {'given': 'S', 'family': 'Wilter.muth'}])])",
        {},
        True,
    ),
    (
        "ref_accuracy.journal.whitespace",
        "ref_accuracy",
        'ra_demo(list(list("bib", 2L, "container", "\\t"), list("bib", 3L, "container", " "), list("bib_match", 4L, "container", "Psychological Science"), list("bib", 4L, "doi", "10.1177/2515245918770963"), list("bib", 4L, "container", "Adv. Methods  Pract.\\nPsychol. Sci.")))',
        "E.ra_demo([('bib', 2, 'container', '\\t'), ('bib', 3, 'container', ' '), ('bib_match', 4, 'container', 'Psychological Science'), ('bib', 4, 'doi', '10.1177/2515245918770963'), ('bib', 4, 'container', 'Adv. Methods  Pract.\\nPsychol. Sci.')])",
        {},
        False,
    ),
    (
        "ref_accuracy.title.empty_after_normalising",
        "ref_accuracy",
        'ra_demo(list(list("bib", 2L, "title", "—?!"), list("bib_match", 3L, "title", "<i></i>"), list("bib", 4L, "doi", "10.1177/2515245918770963"), list("bib_match", 4L, "title", "<b>")))',
        "E.ra_demo([('bib', 2, 'title', '—?!'), ('bib_match', 3, 'title', '<i></i>'), ('bib', 4, 'doi', '10.1177/2515245918770963'), ('bib_match', 4, 'title', '<b>')])",
        {},
        False,
    ),
    (
        "ref_accuracy.authors.cited_missing",
        "ref_accuracy",
        'ra_demo(list(list("bib", 2L, "authors", NA), list("bib", 3L, "authors", "   ")))',
        "E.ra_demo([('bib', 2, 'authors', None), ('bib', 3, 'authors', '   ')])",
        {},
        True,
    ),
    # references without a text_id are shown by their details (U282)
    (
        "ref_accuracy.without_text",
        "ref_accuracy",
        'ra_demo(list(list("bib", 1L, "text_id", NA), list("bib", 4L, "text_id", NA)))',
        "E.ra_demo([('bib', 1, 'text_id', None), ('bib', 4, 'text_id', None)])",
        {},
        True,
    ),
    (
        "ref_accuracy.paperlist.unsorted",
        "ref_accuracy",
        'paperlist(ra_demo(paper_id = "zeta"), ra_demo(list(list("bib", 2L, "container", "Other Journal")), paper_id = "Alpha"), ra_test_paper("No refs.", "beta"), ra_demo(drop = "bib_match", paper_id = "_first"))',
        "pc.PaperList([E.ra_demo(paper_id='zeta'), E.ra_demo([('bib', 2, 'container', 'Other Journal')], paper_id='Alpha'), E.ra_test_paper('No refs.', 'beta'), E.ra_demo(drop=['bib_match'], paper_id='_first')])",
        {},
        True,
    ),
    (
        "ref_accuracy.bib_match.extra_rows",
        "ref_accuracy",
        "ra_match_copy(ra_match_copy(ra_demo(), 2L, 99L), 3L, NA_integer_)",
        "E.ra_match_copy(E.ra_match_copy(E.ra_demo(), 2, 99), 3, None)",
        {},
        False,
    ),
    (
        "ref_accuracy.bib_match.double_key",
        "ref_accuracy",
        'ra_setcol(ra_demo(), "bib_match", "bib_id", c(2, 3, 4))',
        "E.ra_setcol(E.ra_demo(), 'bib_match', 'bib_id', [2.0, 3.0, 4.0], 'float64')",
        {},
        False,
    ),
    (
        "ref_accuracy.error.no_score",
        "ref_accuracy",
        'ra_setcol(ra_demo(), "bib_match", "score", NULL)',
        "E.ra_setcol(E.ra_demo(), 'bib_match', 'score', None)",
        {},
        False,
    ),
    (
        "ref_accuracy.error.character_key",
        "ref_accuracy",
        'ra_setcol(ra_demo(), "bib_match", "bib_id", c("2", "3", "4"))',
        "E.ra_setcol(E.ra_demo(), 'bib_match', 'bib_id', ['2', '3', '4'], 'string')",
        {},
        False,
    ),
    (
        "ref_accuracy.error.no_text",
        "ref_accuracy",
        'ra_demo(drop = "text")',
        "E.ra_demo(drop=['text'])",
        {},
        False,
    ),
    (
        "ref_accuracy.single_reference",
        "ref_accuracy",
        'ra_set(ra_keep(ra_demo(), "bib", 3L), "bib", 3L, "container", "Other Journal")',
        "E.ra_set(E.ra_keep(E.ra_demo(), 'bib', [3]), 'bib', 3, 'container', 'Other Journal')",
        {},
        True,
    ),
    (
        "ref_accuracy.single_reference_no_doi",
        "ref_accuracy",
        'ra_keep(ra_keep(ra_demo(list(list("bib", 5L, "doi", ""))), "bib", 5L), "bib_match", 4L)',
        "E.ra_keep(E.ra_keep(E.ra_demo([('bib', 5, 'doi', '')]), 'bib', [5]), 'bib_match', [4])",
        {},
        True,
    ),
    # ---- ref_consistency ----------------------------------------------------
    (
        "ref_consistency.error.character_target_id",
        "ref_consistency",
        'ra_setcol(ra_demo(), "xref", "target_id", c("3", "1", "1", NA, "2"))',
        "E.ra_setcol(E.ra_demo(), 'xref', 'target_id', ['3', '1', '1', None, '2'], 'string')",
        {},
        False,
    ),
    (
        "ref_consistency.error.character_text_id",
        "ref_consistency",
        'ra_setcol(ra_demo(), "xref", "text_id", c("4", "8", "17", "25", "25"))',
        "E.ra_setcol(E.ra_demo(), 'xref', 'text_id', ['4', '8', '17', '25', '25'], 'string')",
        {},
        False,
    ),
    (
        "ref_consistency.error.no_xref",
        "ref_consistency",
        'ra_demo(drop = "xref")',
        "E.ra_demo(drop=['xref'])",
        {},
        False,
    ),
    (
        "ref_consistency.error.no_text",
        "ref_consistency",
        'ra_demo(drop = "text")',
        "E.ra_demo(drop=['text'])",
        {},
        False,
    ),
    (
        "ref_consistency.double_key",
        "ref_consistency",
        'ra_setcol(ra_demo(), "xref", "target_id", c(3, 1, 1, NA, 2))',
        "E.ra_setcol(E.ra_demo(), 'xref', 'target_id', [3.0, 1.0, 1.0, None, 2.0], 'float64')",
        {},
        True,
    ),
    (
        "ref_consistency.na_with_xrefs",
        "ref_consistency",
        'ra_xrefs(c(NA, 2L), c("(Ghost 2020)", "(Eagly 1999)"), paper = ra_demo(empty = "bib"))',
        "E.ra_xrefs([None, 2], ['(Ghost 2020)', '(Eagly 1999)'], paper=E.ra_demo(empty=['bib']))",
        {},
        True,
    ),
    (
        "ref_consistency.contents_na",
        "ref_consistency",
        "ra_xrefs(c(1L, NA), c(NA, NA))",
        "E.ra_xrefs([1, None], [None, None])",
        {},
        True,
    ),
    (
        "ref_consistency.xref_type_na",
        "ref_consistency",
        'ra_xrefs(c(NA, NA), c("(X)", "(Y)"), xref_type = NA)',
        "E.ra_xrefs([None, None], ['(X)', '(Y)'], xref_type=None)",
        {},
        False,
    ),
    (
        "ref_consistency.text_missing",
        "ref_consistency",
        'ra_xrefs(c(NA), c("(Ghost)"), text_id = 9999L)',
        "E.ra_xrefs([None], ['(Ghost)'], text_id=9999)",
        {},
        True,
    ),
    (
        "ref_consistency.paperlist.unsorted",
        "ref_consistency",
        'paperlist(ra_xrefs(c(NA), c("(Ghost)"), paper = ra_demo(paper_id = "zeta")), ra_demo(paper_id = "Alpha"), ra_demo(drop = "bib_match", paper_id = "beta"), ra_demo(paper_id = "_first"))',
        "pc.PaperList([E.ra_xrefs([None], ['(Ghost)'], paper=E.ra_demo(paper_id='zeta')), E.ra_demo(paper_id='Alpha'), E.ra_demo(drop=['bib_match'], paper_id='beta'), E.ra_demo(paper_id='_first')])",
        {},
        True,
    ),
    (
        "ref_consistency.paperlist.no_bib_match",
        "ref_consistency",
        'paperlist(ra_demo(drop = "bib_match", paper_id = "zeta"), ra_xrefs(c(NA), c("(Ghost)"), paper = ra_demo(drop = "bib_match", paper_id = "Alpha")))',
        "pc.PaperList([E.ra_demo(drop=['bib_match'], paper_id='zeta'), E.ra_xrefs([None], ['(Ghost)'], paper=E.ra_demo(drop=['bib_match'], paper_id='Alpha'))])",
        {},
        False,
    ),
    (
        "ref_consistency.duplicate_match",
        "ref_consistency",
        "ra_demo(dup_match = c(3L, 4L))",
        "E.ra_demo(dup_match=[3, 4])",
        {},
        False,
    ),
    (
        "ref_consistency.single_reference",
        "ref_consistency",
        'ra_keep(ra_demo(), "bib", 1L)',
        "E.ra_keep(E.ra_demo(), 'bib', [1])",
        {},
        True,
    ),
    (
        "ref_consistency.paperlist.all_empty_bib",
        "ref_consistency",
        'paperlist(ra_demo(empty = "bib", paper_id = "a"), ra_xrefs(c(NA), c("(Ghost)"), paper = ra_demo(empty = "bib", paper_id = "b")))',
        "pc.PaperList([E.ra_demo(empty=['bib'], paper_id='a'), E.ra_xrefs([None], ['(Ghost)'], paper=E.ra_demo(empty=['bib'], paper_id='b'))])",
        {},
        False,
    ),
]


_FIX = "upstream/metacheck/tests/testthat/fixtures/"
_XML = [
    _FIX + "debruine/" + f
    for f in ("debruine-child.xml", "debruine-fret.xml", "debruine-sex.xml", "debruine-tnl.xml")
] + [
    _FIX + "formats/" + f
    for f in (
        "apa.xml",
        "preprint.pdf.tei.xml",
        "published.pdf.tei.xml",
        "preprint.cermine.xml",
        "published.cermine.xml",
    )
]

# cases on real imported papers (no edits)
PLAIN_CASES: list[dict[str, Any]] = [
    {
        "id": "ref_consistency.xml_fixtures",
        "module": "ref_consistency",
        "args": {"paper": {"$read": _XML}},
    },
    {
        "id": "ref_accuracy.xml_fixtures",
        "module": "ref_accuracy",
        "args": {"paper": {"$read": _XML}},
    },
    {
        "id": "ref_accuracy.problems_203020",
        "module": "ref_accuracy",
        "args": {"paper": {"$paper": _FIX + "problems/203020.json"}},
    },
    {
        "id": "ref_consistency.problems_203020",
        "module": "ref_consistency",
        "args": {"paper": {"$paper": _FIX + "problems/203020.json"}},
    },
    {
        "id": "ref_consistency.bibr_golden",
        "module": "ref_consistency",
        "args": {
            "paper": {
                "$paper": "upstream/metacheck/tests/testthat/fixtures/formats/bibr10_to_err_is_human.json"
            }
        },
    },
    {
        "id": "ref_accuracy.bibr_golden",
        "module": "ref_accuracy",
        "args": {
            "paper": {
                "$paper": "upstream/metacheck/tests/testthat/fixtures/formats/bibr10_to_err_is_human.json"
            }
        },
    },
] + [
    # module_help() text: title, usage with defaults, @param texts (R keeps
    # their roxygen line breaks), details
    {
        "id": f"{m}.module_help",
        "r": "identity",
        "py": "copy.copy",
        "args": {
            "x": {
                "$expr": {
                    "r": f'paste(capture.output(print(module_help("{m}"))), collapse = "\\n")',
                    "py": f'pc.module_help("{m}")',
                }
            }
        },
    }
    for m in ("ref_accuracy", "ref_consistency")
]


def _r_args(args: dict[str, Any]) -> str:
    """Extra module arguments as R code (``, name = value``)."""
    out = []
    for k, v in args.items():
        if isinstance(v, int):
            out.append(f", {k} = {v}L")
        elif isinstance(v, float) and math.isinf(v):
            out.append(f", {k} = {'-' if v < 0 else ''}Inf")
        else:
            out.append(f", {k} = {v!r}")
    return "".join(out)


def _py_value(v: Any) -> str:
    """A Python literal for *v* (``float("inf")`` has no literal)."""
    return f"float({str(v)!r})" if isinstance(v, float) and math.isinf(v) else repr(v)


def _yaml_value(v: Any) -> Any:
    """A case argument; R's YAML reader turns ``.inf`` into NA, so pass infinities as code."""
    if isinstance(v, float) and math.isinf(v):
        return {"$expr": {"r": f"{'-' if v < 0 else ''}Inf", "py": _py_value(v)}}
    return v


# cases of which only the report tables are compared: what ref_accuracy finds for references
# without text is compared in mod_ref_accuracy (ref_accuracy.green.no_report)
TABLES_ONLY = {"ref_accuracy.without_text"}

# a note on a case, written after its id
NOTES: dict[str, str] = {
    "ref_consistency.error.character_target_id": (
        "both stop: in a bibr 12.x paper a citation's target_id is its bib_id, and a character one does not join the integer bib_id (_align_key keeps dplyr's join rule, as for a character text_id; this case was error.character_xref_id before metacheck 0.5.2)"
    ),
}


def build() -> dict[str, Any]:
    cases: list[dict[str, Any]] = []
    for cid, module, r_code, py_code, args, tables in CASES:
        cases.append(
            {
                "id": cid,
                **({"note": NOTES[cid]} if cid in NOTES else {}),
                "module": module,
                "args": {
                    "paper": {"$expr": {"r": R_PRE + r_code, "py": PY_WRAP.format(py_code)}},
                    **{k: _yaml_value(v) for k, v in args.items()},
                },
            }
        )
        if tables:
            py_args = "".join(f", {k}={_py_value(v)}" for k, v in args.items())
            cases.append(
                {
                    "id": cid.replace(module + ".", module + ".report_tables.", 1),
                    "r": "identity",
                    "py": "copy.copy",
                    "args": {
                        "x": {
                            "$expr": {
                                "r": R_PRE
                                + f'ra_report_tables(module_run({r_code}, "{module}"{_r_args(args)}))',
                                "py": PY_WRAP.format(
                                    f"E.ra_report_tables(pc.module_run({py_code}, "
                                    f"{module!r}{py_args}))"
                                ),
                            }
                        }
                    },
                }
            )
    cases = [case for case in cases if case["id"] not in TABLES_ONLY]
    return {"area": "mod_ref_accuracy_review", "cases": cases + PLAIN_CASES}


def main() -> None:
    header = (
        "# Adversarial-review parity cases for the ref_accuracy and ref_consistency modules.\n"
        "# Generated by tests/mod_ref_accuracy/make_review_cases.py (edit that, not this).\n"
    )
    body = yaml.dump(build(), default_style='"', allow_unicode=True, sort_keys=False, width=100000)
    OUT.write_text(header + body, encoding="utf-8")
    print(f"wrote {OUT.relative_to(ROOT)} ({len(build()['cases'])} cases)")


if __name__ == "__main__":
    main()
