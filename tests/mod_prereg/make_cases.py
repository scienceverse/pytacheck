"""Generate parity/cases/mod_prereg.yaml (run from anywhere; then regenerate goldens).

python tests/mod_prereg/make_cases.py
python -m parity generate --area mod_prereg
"""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]

APIS = "upstream/metacheck/tests/testthat/apis"
LOCAL = "tests/mod_prereg/mocks"
PSY = "upstream/metacheck/tests/testthat/fixtures/psychsci/"
PSYCHSCI = [
    PSY + "0956797613520608.json",
    PSY + "0956797614522816.json",
    PSY + "0956797614527830.json",
]
DEMO_JSON = "upstream/metacheck/inst/demos/to_err_is_human.json"


def rstr(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def rvec(xs):
    return "c(" + ", ".join(rstr(x) for x in xs) + ")" if xs else "character(0)"


def r_paper(spec):
    parts = []
    if spec.get("demo"):
        parts.append("demopaper()")
    if spec.get("read"):
        parts.append(f"read({rvec(spec['read'])})")
    for p in spec.get("papers", []):
        text = f", {rvec(p['text'])}" if p.get("text") else ""
        made = f"tp({rvec(p.get('url', []))}, {rstr(p['id'])}{text})"
        if p.get("info"):
            sets = "; ".join(f"p$info${k} <- {rstr(v)}" for k, v in p["info"].items())
            made = f"(function(p) {{ {sets}; p }})({made})"
        parts.append(made)
    if spec.get("paperlist") or len(parts) > 1:
        return "paperlist(" + ", ".join(parts) + ")"
    return parts[0]


def r_expr(spec):
    d = LOCAL if spec.get("mock") == "local" else APIS
    run = f'module_run({r_paper(spec)}, "prereg_check")'
    if spec.get("report"):
        run = f"pc_mask_report(module_report({run}))"
    # aspredicted_info() first looks its host up in DNS, which httptest2 does not
    # record: without this line the goldens depend on the network of the machine
    run = f'testthat::with_mocked_bindings({run}, online = function(...) TRUE, .package = "metacheck")'
    return (
        "(function() { .r <- httptest2::get_current_redactor(); "
        "httptest2::set_redactor(function(req) { req$url <- "
        'gsub("[?&]page(%5[Bb]size%5[Dd]|\\\\[size\\\\])=100", "", req$url); '
        'req$url <- gsub("(/v2/guids/[^/?&]+/?(?:[?][^&]*)?)[?&]embed=bibliographic_contributors$", '
        '"\\\\1", req$url, perl = TRUE); req }); '
        'Sys.setenv(TESTTHAT = "true"); '
        'on.exit({ httptest2::set_redactor(.r); Sys.unsetenv("TESTTHAT") }); '
        "tp <- function(url, id, text = LETTERS) { p <- test_paper(text, url); p$paper_id <- id; p }; "
        f"httptest2::with_mock_dir({rstr(d)}, {run}) }})()"
    )


def osf(*ids):
    return [f"https://osf.io/{i}" for i in ids]


def one(url, pid, text=None):
    p = {"url": url if isinstance(url, list) else [url], "id": pid}
    if text:
        p["text"] = text
    return {"papers": [p]}


CASES = [
    # --- metacheck's recordings: every template in the testthat tests
    ("demo", "OSF Preregistration and AsPredicted links in the demo paper", {"demo": True}),
    ("oer", "Open-Ended Registration", one(osf("5xysn"), "p_oer")),
    (
        "oer.claimed",
        "Open-Ended Registration in an article that says it was preregistered (counted, #324)",
        one(osf("5xysn"), "p_oer", ["All studies were preregistered."]),
    ),
    ("prc", "Prereg Challenge (pages format)", one(osf("jez3g"), "p_prc")),
    (
        "osf_pr_28",
        "older OSF Preregistration (pages format, qN keys)",
        one(osf("g59u6"), "p_g59u6"),
    ),
    ("osf_pr_31", "OSF Preregistration with uploaded files", one(osf("7qcxa"), "p_7qcxa")),
    ("osf_pre", "OSF-Standard Pre-Data Collection Registration", one(osf("dr42m"), "p_dr42m")),
    ("prap", "AsPredicted-on-OSF template", one(osf("7v28u"), "p_7v28u")),
    ("rrbrandt", "Replication Recipe", one(osf("vzb48"), "p_vzb48")),
    ("prsp", "van 't Veer & Giner-Sorolla (dedicated extractor)", one(osf("r5bme"), "p_r5bme")),
    (
        "prsp_files",
        "van 't Veer & Giner-Sorolla with an uploaded file",
        one(osf("wrh4x"), "p_wrh4x"),
    ),
    ("blocks", "current OSF Preregistration (blocks format)", one(osf("9h2pj"), "p_9h2pj")),
    (
        "schema_unreachable",
        "registration whose schema cannot be fetched",
        one(osf("a6y7r"), "p_a6y7r"),
    ),
    (
        "many",
        "more than 10 registrations in one paper",
        one(
            osf(
                "bdvxs",
                "wrh4x",
                "trwb4",
                "z2bsa",
                "jez3g",
                "9bg3z",
                "7qcxa",
                "a6y7r",
                "4v3sg",
                "hwu9x",
                "yab8q",
            ),
            "p_many",
        ),
    ),
    (
        "many.claimed",
        "more than 10 registrations, the article says they were preregistered (11 counted, #324)",
        one(
            osf(
                "bdvxs",
                "wrh4x",
                "trwb4",
                "z2bsa",
                "jez3g",
                "9bg3z",
                "7qcxa",
                "a6y7r",
                "4v3sg",
                "hwu9x",
                "yab8q",
            ),
            "p_many",
            ["All studies were preregistered."],
        ),
    ),
    (
        "paperlist",
        "a paper list: one OSF and one AsPredicted paper",
        {
            "papers": [
                {"url": osf("48ncu"), "id": "paper_a"},
                {"url": ["https://aspredicted.org/by8i8v.pdf"], "id": "paper_b"},
            ]
        },
    ),
    (
        "psychsci_demo",
        "a paper list where only some papers have links",
        {"read": [*PSYCHSCI, DEMO_JSON]},
    ),
    # --- traffic light "na"
    ("no_links", "no links at all", one([], "p_none", ["No links here.", "Nor here."])),
    ("no_links.paperlist", "no links in any paper of a list", {"read": PSYCHSCI}),
    ("no_registrations", "an OSF project link, not a registration", one(osf("pngda"), "p_node")),
    (
        "no_registrations.many",
        "OSF links of every other type (and an invalid one)",
        one([*osf("pngda", "629bx", "xp5cy", "75qgk", "4i578"), "https://osf.io/abc"], "p_types"),
    ),
    ("inaccessible", "an OSF link that cannot be read", one(osf("3cz2e"), "p_inacc")),
    (
        "fetch_fails",
        "a registration that type-checks but cannot be fetched",
        one(osf("8c3kb"), "p_fetch"),
    ),
    (
        "inaccessible.mixed",
        "one readable registration and two unreadable links",
        one(osf("48ncu", "3cz2e", "8c3kb"), "p_mixed"),
    ),
    # --- AsPredicted
    (
        "aspredicted_only",
        "only an AsPredicted link (R errors: osf_type(character(0)))",
        one(["https://aspredicted.org/by8i8v.pdf"], "p_ap"),
    ),
    (
        "aspredicted.multiple",
        "two AsPredicted links collapse into one row",
        one(
            [
                "https://aspredicted.org/by8i8v.pdf",
                "https://aspredicted.org/ve2qn.pdf",
                *osf("pngda"),
            ],
            "p_ap2",
        ),
    ),
    (
        "aspredicted.blind",
        "blinded and short AsPredicted links with an OSF registration",
        one(
            [
                "https://aspredicted.org/blind.php?x=nq4xa3",
                "https://aspredicted.org/Y2F_6B7",
                *osf("48ncu"),
            ],
            "p_ap3",
        ),
    ),
    (
        "aspredicted.unreachable",
        "an AsPredicted page that cannot be fetched (R errors)",
        one(["https://aspredicted.org/zzzzz.pdf", *osf("48ncu")], "p_ap4"),
    ),
    (
        "aspredicted.paperlist",
        "AsPredicted links of different papers collapse into one row too",
        {
            "papers": [
                {"url": ["https://aspredicted.org/by8i8v.pdf", *osf("48ncu")], "id": "paper_a"},
                {"url": ["https://aspredicted.org/ve2qn.pdf", *osf("5xysn")], "id": "paper_b"},
            ]
        },
    ),
    # --- links that do not join back to their paper
    (
        "duplicate_links",
        "the same registration as a link and in the text",
        one(osf("48ncu"), "p_dup", ["The preregistration is at osf.io/48ncu."]),
    ),
    (
        "unjoined_links",
        "http:// and upper-case links do not join back to the paper",
        one(["http://osf.io/48ncu", "https://OSF.io/48NCU/"], "p_http"),
    ),
    # --- synthetic recordings (tests/mod_prereg/mocks)
    (
        "synthetic.withdrawn",
        "a withdrawn registration",
        {**one(osf("wdrwn"), "p_wdrwn"), "mock": "local"},
    ),
    (
        "synthetic.blocks",
        "blocks schema: reserved/repeated/unlabelled fields, slugs, files",
        {**one(osf("blkss"), "p_blkss"), "mock": "local"},
    ),
    (
        "synthetic.pages",
        "pages schema: long titles, questions, sub-keys, nested answers",
        {**one(osf("pagss"), "p_pagss"), "mock": "local"},
    ),
    (
        "synthetic.prsp",
        "prsp: $ partial matching, vectors and data frames pasted together",
        {**one(osf("prspx"), "p_prspx"), "mock": "local"},
    ),
    (
        "synthetic.common_only",
        "no responses / no schema link: only the common fields",
        {**one(osf("emptr", "nosch"), "p_common"), "mock": "local"},
    ),
    (
        "synthetic.paperlist",
        "several synthetic registrations across a paper list",
        {
            "papers": [
                {"url": osf("blkss", "wdrwn"), "id": "p_one"},
                {"url": osf("pagss"), "id": "p_two"},
                {"url": ["https://example.org"], "id": "p_three"},
            ],
            "mock": "local",
        },
    ),
    # --- module_report() prose (R code chunks masked)
    ("report.demo", "module_report() of the demo paper", {"demo": True, "report": True}),
    (
        "report.mixed",
        "module_report() with inaccessible links",
        {**one(osf("48ncu", "3cz2e", "8c3kb"), "p_mixed"), "report": True},
    ),
    (
        "report.inaccessible",
        "module_report() when every link is inaccessible",
        {**one(osf("3cz2e"), "p_inacc"), "report": True},
    ),
    (
        "report.no_links",
        "module_report() without links",
        {**one([], "p_none", ["No links here."]), "report": True},
    ),
]


def said(pid, *sentences, report=False):
    """A test paper of these sentences (OSF links in the text), on the synthetic recordings."""
    spec = {"papers": [{"url": [], "id": pid, "text": list(sentences)}], "mock": "local"}
    if report:
        spec["report"] = True
    return spec


# metacheck 0.5 (#749, #324): a linked project's registrations, a project the
# article calls registered, an Open-Ended Registration counted only when the
# article says the study was preregistered, and what the article itself says
# (tests/testthat/test-module-prereg.R)
CASES += [
    (
        "project.registration",
        "the article links the project; the registration made from it is read",
        said(
            "p_proj",
            "The review was registered with the Open Science Framework (https://osf.io/projr/).",
        ),
    ),
    (
        "project.and_registration",
        "the project and its registration both linked: counted once, as linked",
        said(
            "p_both",
            "We preregistered the study (https://osf.io/prjrg).",
            "Files are at https://osf.io/projr.",
        ),
    ),
    (
        "project.without_registration",
        "the article calls a project without a registration registered: yellow",
        said(
            "p_noreg",
            "The protocol was prospectively registered online on OSF (https://osf.io/projn/).",
        ),
    ),
    (
        "project.data_only",
        "a project linked for data is not flagged",
        said("p_data", "All data are available at https://osf.io/projn/."),
    ),
    (
        "project.denied",
        "a project the article says was not registered is not flagged",
        said("p_denied", "The review was not registered (see https://osf.io/projn/ for the data)."),
    ),
    (
        "statements.not_preregistered",
        "the article says the study was not preregistered (no links)",
        said("p_notpre", "This study was not preregistered."),
    ),
    (
        "statements.sentences",
        "sentences that do and do not deny the preregistration, a paper each",
        {
            "papers": [
                {"url": [], "id": f"p_s{k}", "text": [s] if isinstance(s, str) else list(s)}
                for k, s in enumerate(
                    [
                        "A review protocol was not pre-registered for this review.",
                        "The review protocol was not registered.",
                        "None of the experiments was preregistered.",
                        "The study wasn\u2019t preregistered.",
                        "There was no preregistration for this study.",
                        "This was a non-preregistered study.",
                        "We preregistered the hypotheses.",
                        "Participants were not registered at the clinic.",
                        "We ran a study.",
                        "The plan was preregistered, and there were no deviations from the preregistration.",
                        "From our sample of 60 participants, none met the pre-registered exclusion criteria.",
                        "These results were not confirmed by our preregistered analyses.",
                        ("The study was preregistered.", "These analyses were not preregistered."),
                    ]
                )
            ],
            "mock": "local",
        },
    ),
    (
        "open_ended.not_counted",
        "an Open-Ended Registration in an article that denies preregistration is not counted",
        said(
            "p_oe_no",
            "The design and analysis plans for the experiments were not preregistered.",
            "Data are at https://osf.io/opend.",
        ),
    ),
    (
        "open_ended.data",
        "an Open-Ended Registration linked for data is not counted",
        said("p_oe_data", "The data are stored at https://osf.io/opend."),
    ),
    (
        "open_ended.claimed_link",
        "the sentence with the Open-Ended Registration says it was preregistered: counted",
        said("p_oe_link", "The hypotheses were preregistered at https://osf.io/opend."),
    ),
    (
        "open_ended.claimed_elsewhere",
        "the article says the study was preregistered: the Open-Ended Registration counts",
        said("p_oe_else", "We preregistered the hypotheses.", "Materials: https://osf.io/opend."),
    ),
    (
        "statements.paperlist",
        "a list of papers: what each says, one row each",
        {
            "papers": [
                {"url": [], "id": "p_l1", "text": ["This study was not preregistered."]},
                {
                    "url": [],
                    "id": "p_l2",
                    "text": ["The protocol was registered on OSF (https://osf.io/projr)."],
                },
                {
                    "url": [],
                    "id": "p_l3",
                    "text": [
                        "The protocol was prospectively registered on OSF (https://osf.io/projn)."
                    ],
                },
            ],
            "mock": "local",
        },
    ),
    (
        "report.project",
        "module_report(): a registration read from the linked project",
        said(
            "p_proj",
            "The review was registered with the Open Science Framework (https://osf.io/projr/).",
            report=True,
        ),
    ),
    (
        "report.without_registration",
        "module_report(): a project called registered, without a registration",
        said(
            "p_noreg",
            "The protocol was prospectively registered online on OSF (https://osf.io/projn/).",
            report=True,
        ),
    ),
    (
        "report.not_preregistered",
        "module_report(): the article says the study was not preregistered",
        said("p_notpre", "This study was not preregistered.", report=True),
    ),
    (
        "statements.registered_report.article_type",
        "the article type a publisher's XML declares is Registered Report",
        {
            "papers": [
                {
                    "url": [],
                    "id": "p_rr_type",
                    "text": ["We ran a study."],
                    "info": {"article_type": "Registered Report"},
                }
            ],
            "mock": "local",
        },
    ),
    (
        "statements.registered_report.title",
        "the title names a Registered Report",
        {
            "papers": [
                {
                    "url": [],
                    "id": "p_rr_title",
                    "text": ["We ran a study."],
                    "info": {"title": "Registered report: Ego depletion and the Stroop task"},
                }
            ],
            "mock": "local",
        },
    ),
    (
        "statements.registered_report.paperlist",
        "a list: a Registered Report by article type, one by title, and an ordinary article",
        {
            "papers": [
                {
                    "url": [],
                    "id": "p_rr_type",
                    "text": ["We ran a study."],
                    "info": {"article_type": "Registered Report"},
                },
                {
                    "url": [],
                    "id": "p_rr_title",
                    "text": ["This study was not preregistered."],
                    "info": {"title": "Registered report: Ego depletion and the Stroop task"},
                },
                {
                    "url": [],
                    "id": "p_rr_none",
                    "text": ["We ran a study."],
                    "info": {"article_type": "research-article", "title": "A study"},
                },
            ],
            "mock": "local",
        },
    ),
    (
        "report.registered_report",
        "module_report(): the article is a Registered Report",
        {
            "papers": [
                {
                    "url": [],
                    "id": "p_rr_type",
                    "text": ["We ran a study."],
                    "info": {"article_type": "Registered Report"},
                }
            ],
            "mock": "local",
            "report": True,
        },
    ),
    (
        "report.registered_report_paperlist",
        "module_report() of a list: the articles that are Registered Reports",
        {
            "papers": [
                {
                    "url": [],
                    "id": "p_rr_type",
                    "text": ["We ran a study."],
                    "info": {"article_type": "Registered Report"},
                },
                {
                    "url": [],
                    "id": "p_rr_title",
                    "text": ["We ran a study."],
                    "info": {"title": "Registered report: Ego depletion and the Stroop task"},
                },
                {"url": [], "id": "p_rr_none", "text": ["We ran a study."]},
            ],
            "mock": "local",
            "report": True,
        },
    ),
    (
        "report.paperlist_statements",
        "module_report() of a list: the articles that say they were not preregistered",
        {
            "papers": [
                {"url": [], "id": "p_l1", "text": ["This study was not preregistered."]},
                {"url": [], "id": "p_l2", "text": ["The study was not pre-registered."]},
                {"url": [], "id": "p_l3", "text": ["We ran a study."]},
            ],
            "mock": "local",
            "report": True,
        },
    ),
]

cases = [
    # plain module cases (no HTTP: papers without links return before any request)
    {
        "id": "prereg_check.module.no_links",
        "note": "module_run() directly: a paper list without links",
        "module": "prereg_check",
        "args": {"paper": {"$read": PSYCHSCI}},
    },
    {
        "id": "prereg_check.module.no_links_test_paper",
        "note": "module_run() directly: a test paper without links",
        "module": "prereg_check",
        # a fixed paper_id (test_paper() makes a random one) keeps the golden stable
        "args": {
            "paper": {
                "$expr": {
                    "r": '(function() { p <- test_paper(c("Nothing to see.", "No OSF here.")); '
                    'p$paper_id <- "p_plain"; p })()',
                    "py": '__import__("tests.mod_prereg.parity_support", fromlist=["_"])'
                    '.tp([], "p_plain", ["Nothing to see.", "No OSF here."])',
                }
            }
        },
    },
]
for cid, note, spec in CASES:
    py_args = {k: v for k, v in spec.items() if k != "papers"}
    if spec.get("papers"):
        py_args["papers"] = spec["papers"]
    cases.append(
        {
            "id": f"prereg_check.{cid}",
            "note": note,
            "r": "identity",
            "py": "tests.mod_prereg.parity_support.run_prereg",
            "args": {"x": {"$expr": {"r": r_expr(spec), "py": "None"}}},
            "py_drop": ["x"],
            "py_args": py_args,
        }
    )

header = (
    "# Parity cases for the prereg_check module (inst/modules/prereg_check.R).\n"
    '# Generated; each case runs module_run(<paper>, "prereg_check") on recorded API\n'
    "# responses: metacheck's (upstream .../testthat/apis, with its page[size] redactor)\n"
    "# or synthetic ones (tests/mod_prereg/mocks). Python side:\n"
    "# tests/mod_prereg/parity_support.py::run_prereg.\n"
)
with open(ROOT / "parity" / "cases" / "mod_prereg.yaml", "w", encoding="utf-8") as f:
    f.write(header)

    class Dumper(yaml.SafeDumper):
        def ignore_aliases(self, data):
            return True

    Dumper.add_representer(
        str, lambda d, v: d.represent_scalar("tag:yaml.org,2002:str", v, style='"')
    )
    yaml.dump(
        {"area": "mod_prereg", "cases": cases},
        f,
        Dumper=Dumper,
        sort_keys=False,
        allow_unicode=True,
        width=10000,
    )
print(len(cases))
