"""Generate parity/cases/mod_repo_check.yaml (then regenerate the goldens).

python tests/mod_repo_check/make_cases.py
python -m parity generate --area mod_repo_check

Every case runs ``module_run(<paper>, "repo_check", ...)``. Network cases run
on recorded responses: this area's mocks (``tests/mod_repo_check/mocks``,
see ``make_mocks.py``) and metacheck's own recordings, with metacheck's
``page[size]`` redactor and ``online()`` mocked to ``TRUE`` (R: httptest2 and
``testthat::with_mocked_bindings()``; Python:
``tests/mod_repo_check/parity_support.py``). Local-folder cases use
``tests/mod_repo_check/fixtures`` (see ``make_fixtures.py``) and metacheck's
``fixtures/code_files``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "parity" / "cases" / "mod_repo_check.yaml"

APIS = "upstream/metacheck/tests/testthat/apis"
MOCKS = "tests/mod_repo_check/mocks"
FIX = "tests/mod_repo_check/fixtures/"
CODE_FILES = "upstream/metacheck/tests/testthat/fixtures/code_files"
PSY = "upstream/metacheck/tests/testthat/fixtures/psychsci/"
PSYCHSCI = [
    PSY + f for f in ("0956797613520608.json", "0956797614522816.json", "0956797614527830.json")
]
DEMO_JSON = "upstream/metacheck/inst/demos/to_err_is_human.json"
BIBR12 = "upstream/metacheck/tests/testthat/fixtures/bibr12/"

# the file_location column is never compared in these four cases: R raises an error
# (the nameless ones), or the row count differs (U121), so no column values are compared
NO_TABLE_COMPARE = ["table.file_location"]


def rstr(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def rvec(xs: list[str]) -> str:
    return "c(" + ", ".join(rstr(x) for x in xs) + ")" if xs else "character(0)"


def rval(x: Any) -> str:
    if isinstance(x, bool):
        return "TRUE" if x else "FALSE"
    if isinstance(x, str):
        return rstr(x)
    if isinstance(x, list):
        return rvec(x)
    if x is None:
        return "NULL"
    return repr(x)


def r_paper(spec: dict[str, Any]) -> str:
    if spec.get("nopaper"):
        return "NULL"
    if spec.get("build"):
        return BUILD_R[spec["build"]["name"]](spec["build"])
    parts = []
    if spec.get("read"):
        parts.append(f"read({rvec(spec['read'])})")
    for p in spec.get("papers", []):
        text = f", {rvec(p['text'])}" if p.get("text") else ""
        parts.append(f"tp({rvec(p.get('url', []))}, {rstr(p['id'])}{text})")
    if spec.get("paperlist") or len(parts) > 1:
        return "paperlist(" + ", ".join(parts) + ")"
    return parts[0]


def r_mock_dir(m: str) -> str:
    if m == "local":
        return MOCKS
    if m.startswith("tests/"):
        return m
    return f"upstream/metacheck/tests/testthat/{m}"


def r_expr(spec: dict[str, Any]) -> str:
    args = "".join(f", {k} = {rval(v)}" for k, v in (spec.get("args") or {}).items())
    run = f'module_run({r_paper(spec)}, "repo_check"{args})'
    if spec.get("tables"):
        run = (
            "(function(mo) { rep <- unlist(mo$report); "
            'm <- unlist(regmatches(rep, gregexpr("(?s)(?<=\\ntable <- ).*?(?=\\n\\n# display table)", '
            "rep, perl = TRUE))); "
            "lapply(m, function(s) as.data.frame(eval(parse(text = s)))) })"
            f"({run})"
        )
    elif spec.get("report"):
        run = (
            r'gsub("(?s)\n```\\{r\\}.*?\n```\n", "\n<R-CHUNK>\n", '
            f"module_report({run}), perl = TRUE)"
        )
    dirs = rvec([r_mock_dir(m) for m in (spec.get("mocks") or ["local", "apis"])])
    rbox = RBOX_R[spec["rbox"]](spec) if spec.get("rbox") else ""
    rbox += SCENARIO_R[spec["scenario"]] if spec.get("scenario") else ""
    return (
        "(function() { .r <- httptest2::get_current_redactor(); "
        "httptest2::set_redactor(function(req) { req$url <- "
        'gsub("[?&]page(%5[Bb]size%5[Dd]|\\\\[size\\\\])=100", "", req$url); '
        'req$url <- gsub("(/v2/guids/[^/?&]+/?(?:[?][^&]*)?)[?&]embed=bibliographic_contributors$", '
        '"\\\\1", req$url, perl = TRUE); req }); '
        'Sys.setenv(TESTTHAT = "true"); '
        'on.exit({ httptest2::set_redactor(.r); Sys.unsetenv("TESTTHAT") }); '
        f"{SCENARIO_SETUP_R.get(spec.get('scenario') or '', '')}"
        "tp <- function(url, id, text = LETTERS) { p <- test_paper(text, url); "
        "p$paper_id <- id; p }; "
        f"httptest2:::with_mock_path({dirs}, httptest2::with_mock_api("
        f"testthat::with_mocked_bindings({run}, online = function(...) TRUE{rbox}, "
        '.package = "metacheck")), replace = TRUE) })()'
    )


# --- ResearchBox boxes whose status decides the advice (#621) ---------------------------
# ResearchBox answers need a key (and cannot be replayed to a file in R), so these cases
# mock the two functions repo_check calls, as metacheck's own tests do:
# rbox_file_download() (a data file of the tidy fixture, or the failure) and
# .rbox_box_meta() (licence and status). Python: tests/mod_repo_check/parity_support.py.
RB_BOX = "https://researchbox.org/8285"
RB_PEER = RB_BOX + "&PEER_REVIEW_passcode=NNONJR"
RB_DATA = FIX + "tidy/data/scores.csv"
RB_WHY = (
    "HTTP 404: This box either does not exist or is not public; web page: "
    "not public: ResearchBox asks for a captcha instead of showing the box; "
    "a peer-review link with its passcode is needed"
)
RB_CAPTCHA = "not public: ResearchBox asks for a captcha instead of showing the box"
RB_OTHER = "API rate limit exhausted: try later"
# scenario -> (error text or None for a served box, status)
RBOX = {
    "private": (None, "private"),
    "unknown": (None, None),
    "public": (None, "public"),
    "not_public_api": (RB_WHY, None),
    "not_public_page": (RB_CAPTCHA, None),
    "other_error": (RB_OTHER, None),
}


def _rchr(x: str | None) -> str:
    return "NA_character_" if x is None else rstr(x)


def r_rbox(spec: dict[str, Any]) -> str:
    err, status = RBOX[spec["rbox"]]
    if err is None:
        files = (
            "function(rb_url, ...) data.frame(rb_url = rb_url, name = 'Data/scores.csv', "
            f"file_location = normalizePath({rstr(RB_DATA)}), size = 9, type = 'data', "
            "isdir = FALSE)"
        )
        meta = (
            "function(rb_url, cache = FALSE) data.frame(RB_license = 'CC-BY-4.0', "
            f"RB_status = {_rchr(status)})"
        )
    else:
        files = (
            "function(rb_url, ...) metacheck:::.rbox_no_files(data.frame("
            f"rb_url = rb_url, name = NA_character_, error = {rstr(err)}))"
        )
        meta = 'function(...) stop("no licence request expected")'
    return f", rbox_file_download = {files}, .rbox_box_meta = {meta}"


RBOX_R = dict.fromkeys(RBOX, r_rbox)


# --- stand-ins for metacheck 0.5.2's paths (as metacheck's own tests mock them) -----------
# The publisher's supplementary files (supplement_files(): one S1 data file), the records of
# a GEO series and an R package on CRAN (seq_archive_info(), seq_archive_size(), cran_info():
# found, so a deposit without files and without a listing error, E-11), an LDbase project
# one item of which LDbase could not read (ldbase_info(), files_incomplete: A2-6), and a GitHub
# and a GitLab repository with a symbolic link each (github_tree_files(), gitlab_tree_files():
# #700). Python: tests/mod_repo_check/parity_support.py (_scenario).
SUPP_DOI_URL = "https://doi.org/10.1371/journal.pbio.0000001"
GEO_URL = "https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE149523"
LDBASE_URL = "https://ldbase.org/projects/55d2face-9550-48e2-990f-c04bfe6dded5"
# scenario -> supplementary file (name, size) or None
SUPP_FILES: dict[str, tuple[str, float] | None] = {
    "supp": ("S1_Data.csv", 1000.0),
    "supp_copy": ("scores.csv", 19.0),
}


def _r_supp(name: str, size: float) -> str:
    return (
        ", supplement_files = function(paper, lookup = TRUE, cache = FALSE) { "
        f"s <- data.frame(paper_id = NA_character_, repo_url = {rstr(SUPP_DOI_URL)}, "
        f"file_name = {rstr(name)}, file_path = {rstr(name)}, "
        f"file_url = {rstr(SUPP_DOI_URL + '.s001')}, file_size = {size!r}, "
        'label = "S1 Data", caption = "Raw counts", source = "address in the XML", '
        f"page_url = {rstr(SUPP_DOI_URL)}, holds = NA_character_); "
        "s$paper_id <- paper_id(paper); s }"
    )


R_SEQ_CRAN = (
    ", seq_archive_info = function(seq_url, ...) data.frame(seq_url = seq_url, "
    'accession = "GSE149523", repo_type = "geo", title = "Leaf fungal microbiome", '
    'creators = "Acer Vanwallendael; David Lowry", organisation = "Michigan State University", '
    'publication_date = "2021-05-10", description = "Sequencing of leaf samples", '
    'resource_type = "Dataset", related = NA_character_, error = NA_character_), '
    "seq_archive_size = function(info) data.frame(seq_url = info$seq_url, units = 12L, "
    'unit = "samples", bytes = 5e6), '
    "cran_info = function(cran_url, ...) data.frame(cran_url = cran_url, "
    'package = "leafmicro", title = "Leaf Microbiome Tools", '
    'creators = "Acer Vanwallendael; David Lowry", version = "1.0.0", '
    'publication_date = "2021-05-10", error = NA_character_)'
)

R_LDBASE = (
    ", ldbase_info = function(ldbase_url, ...) { d <- data.frame(ldbase_url = ldbase_url, "
    "doi = NA_character_, license = NA_character_, files_incomplete = TRUE); "
    'd$files <- rep(list(data.frame(file_name = c("data.csv", "analysis.R"), '
    'file_path = c("Study/data.csv", "Study/analysis.R"), '
    'file_url = paste0("https://ldbase.org/f/", 1:2))), nrow(d)); d }'
)


def _r_tree(host: str) -> str:
    raw = "raw/main" if host == "github" else "-/raw/main"
    return (
        f", {host}_tree_files = function(repo) list(gated = FALSE, reason = NA_character_, "
        'default_branch = "main", license = NA_character_, '
        'files = data.frame(repo = repo, clean_repo = "a/b", name = "analysis.R", '
        f'path = "analysis.R", download_url = paste0(repo, "/{raw}/analysis.R"), size = 10, '
        'type = "code"), links = data.frame(path = "data.csv", target = "../big/data.csv", '
        "broken = TRUE))"
    )


# metacheck's local_registry() (tests/testthat/helper-registry.R): four registered repositories
# in place of the re3data table, restored on exit
REGISTRY_ROWS = {
    "id": ["r3d1", "r3d2", "r3d3", "r3d4"],
    "name": [
        "RCSB Protein Data Bank",
        "Cambridge Structural Database",
        "UK Data Service",
        "Example Service",
    ],
    "url": [
        "https://www.rcsb.org/",
        "https://www.ccdc.cam.ac.uk/solutions/software/csd/",
        "https://ukdataservice.ac.uk/",
        "https://www.example.edu/data",
    ],
    "host": ["rcsb.org", "ccdc.cam.ac.uk", "ukdataservice.ac.uk", "example.edu"],
    "path": [None, "/solutions/software/csd", None, "/data"],
    "names": [
        "RCSB Protein Data Bank|Protein Data Bank|RCSB PDB",
        "Cambridge Structural Database|CCDC",
        "UK Data Service|UKDS",
        "",
    ],
    "access": ["open", "open|restricted", "restricted", "open"],
    "type": ["disciplinary"] * 4,
}


def _r_col(xs: list[str | None]) -> str:
    return "c(" + ", ".join("NA" if x is None else rstr(x) for x in xs) + ")"


R_REGISTRY_SETUP = (
    "tbl <- data.frame("
    + ", ".join(f"{k} = {_r_col(v)}" for k, v in REGISTRY_ROWS.items())
    + "); cache <- metacheck:::.repo_registry_cache; old_tbl <- cache$table; "
    'old_rx <- cache$names_rx; assign("table", tbl, envir = cache); '
    'if (exists("names_rx", envir = cache, inherits = FALSE)) rm("names_rx", envir = cache); '
    'on.exit({ if (is.null(old_tbl)) rm("table", envir = cache) else '
    'assign("table", old_tbl, envir = cache); '
    'if (exists("names_rx", envir = cache, inherits = FALSE)) rm("names_rx", envir = cache); '
    'if (!is.null(old_rx)) assign("names_rx", old_rx, envir = cache) }, add = TRUE); '
)

#: R code run before the module (after the redactor's on.exit), per scenario
SCENARIO_SETUP_R = {"registry": R_REGISTRY_SETUP}

SCENARIO_R = {
    "registry": "",
    "supp": _r_supp(*SUPP_FILES["supp"]) + R_SEQ_CRAN,  # type: ignore[misc]
    "supp_copy": _r_supp(*SUPP_FILES["supp_copy"]),  # type: ignore[misc]
    "ldbase_incomplete": R_LDBASE,
    "symlinks": _r_tree("github") + _r_tree("gitlab"),
}

# --- a paper with a reference list (file-sharing links cited as sources, #747) ---------------
REF_LINK = "Lee, T. (2020). Coding manual. https://docs.google.com/document/d/1AbC/edit"


def _r_ref_paper(build: dict[str, Any]) -> str:
    return (
        '(function(citing) { p <- paper("p1"); '
        f"p$text <- data.frame(text = c(citing, {rstr(REF_LINK)}), text_id = 1:2, "
        'paragraph_id = 1:2, section_id = 1:2, paper_id = "p1"); '
        'p$section <- data.frame(section_id = 1:2, header = c("Methods", "References"), '
        'section_type = c("method", "references")); '
        'p$bib <- data.frame(bib_id = "b1", authors = "Lee, T", year = "2020", '
        'title = "Coding manual", doi = NA_character_, text_id = 2L); '
        'p$xref <- data.frame(xref_id = "b1", xref_type = "bibr", contents = "Lee, 2020", '
        "text_id = 1L); p })"
        f"({rstr(build['citing'])})"
    )


BUILD_R = {"ref_paper": _r_ref_paper}


def one(url: list[str] | str, pid: str, text: list[str] | None = None, **kw: Any) -> dict[str, Any]:
    p: dict[str, Any] = {"url": url if isinstance(url, list) else [url], "id": pid}
    if text:
        p["text"] = text
    return {"papers": [p], **kw}


def osf(*ids: str) -> list[str]:
    return [f"https://osf.io/{i}" for i in ids]


def local(
    path: str | list[str],
    pid: str = "p_local",
    url: list[str] | None = None,
    text: list[str] | None = None,
    **args: Any,
) -> dict[str, Any]:
    return {**one(url or [], pid, text), "args": {"local_path": path, **args}}


STUDIES = [
    "We ran three studies.",
    "In Study 1 participants rated faces.",
    "Study 2 replicated Study 1 online.",
    "Study 4 is reported in the supplement.",
]

CASES: list[tuple[str, str, dict[str, Any], dict[str, Any]]] = [
    # --- traffic light "na": no repositories -----------------------------------------
    ("no_links", "no repository links at all", one([], "p_none", ["No repos"]), {}),
    ("no_links.paperlist", "a paper list without repository links", {"read": PSYCHSCI}, {}),
    (
        "local_only.no_path",
        "local_only = TRUE and no local_path: online links are skipped",
        one(osf("629bx"), "p_lo", args={"local_only": True}),
        {},
    ),
    (
        "local_only.many_types",
        "local_only = TRUE skips OSF, GitHub and ResearchBox links",
        one(
            ["osf.io/629bx", "github.com/scienceverse/demo", "https://researchbox.org/4377"],
            "p_lo2",
            args={"local_only": True},
        ),
        {},
    ),
    ("osf.not_linkable", "an OSF user page is not a repository", one(osf("4i578"), "p_user"), {}),
    ("osf.not_found", "an OSF guid that does not exist (404)", one(osf("xxxxx"), "p_404"), {}),
    ("osf.preprint", "an OSF preprint is not a repository", one(osf("xp5cy"), "p_pre"), {}),
    # --- local folders ------------------------------------------------------------------
    ("local.code_files", "metacheck's code_files fixture: green", local(CODE_FILES), {}),
    (
        "local.vector",
        "a vector of local file paths",
        local([f"{CODE_FILES}/analysis.R", f"{CODE_FILES}/README.md"]),
        {},
    ),
    ("local.tidy", "README, data and code: green", local(FIX + "tidy"), {}),
    (
        "local.messy",
        "spaces, special characters, unclassifiable files, E-Prime binaries, a .tar.gz, "
        "study folders and a manuscript naming other studies",
        local(FIX + "messy", text=STUDIES),
        {},
    ),
    (
        "local.roster_extra",
        "the repository separates out a study the manuscript does not name",
        local(
            FIX + "messy",
            "p_extra",
            text=["In Study 1 participants rated faces.", "Study 2 replicated it."],
        ),
        {},
    ),
    (
        "local.roster_missing",
        "the manuscript names studies with no matching files",
        local(
            FIX + "tidy",
            "p_missing",
            text=["Study 1 and Study 2 are reported here.", "Study 3 is in the supplement."],
        ),
        {},
    ),
    (
        "local.roster_missing_one",
        "the manuscript names one study with no matching files",
        local(FIX + "tidy", "p_missing1", text=["Study 1 and Study 2 are reported here."]),
        {},
    ),
    (
        "local.edat_ok",
        "E-Prime files with their .txt exports",
        local(FIX + "edat_ok"),
        {},
    ),
    ("local.zip", "local archives are not peeked (no URL)", local(FIX + "zip_local"), {}),
    (
        "local.unknown_type",
        "a file of an unknown type is not a naming problem; build files and Stata help typed (#648)",
        local(FIX + "unknown_type"),
        {},
    ),
    (
        "local.no_paper",
        "naming problems of a local folder checked without a paper (#650)",
        {"nopaper": True, "args": {"local_path": FIX + "no_paper", "local_only": True}},
        {},
    ),
    ("local.rpkg", "an R package tree is excluded", local(FIX + "rpkg"), {}),
    (
        "local.desc_only",
        "DESCRIPTION without NAMESPACE is kept",
        local(FIX + "desc_only"),
        {},
    ),
    (
        "local.rpkg_root",
        "a root package that is the deposit is kept",
        local(FIX + "rpkg_root"),
        {},
    ),
    ("local.vendored", "a vendored package is excluded", local(FIX + "vendored"), {}),
    (
        "local.missing_path",
        "a local path that does not exist: an empty local repository",
        local(FIX + "does_not_exist"),
        {},
    ),
    (
        "local.paperlist",
        "a paper list with a local path: the local folder belongs to the first paper",
        {
            "papers": [{"url": [], "id": "p_a"}, {"url": [], "id": "p_b"}],
            "args": {"local_path": FIX + "tidy"},
        },
        {},
    ),
    # --- OSF (metacheck's recordings) ------------------------------------------------------
    ("osf.629bx", "OSF project: code, data and a zip, no README", one(osf("629bx"), "p_629bx"), {}),
    (
        "osf.no_files",
        "OSF project without files: an empty repository",
        one(osf("y6a34"), "p_y6a34"),
        {},
    ),
    ("osf.readme_zip", "README and code.zip", one(osf("m4nbv"), "p_m4nbv"), {}),
    (
        "osf.view_only",
        "an OSF view-only link",
        one(["https://osf.io/t9j8e/? view_only=f171281f212f4435917b16a9e581a73b"], "p_vo"),
        {},
    ),
    ("osf.green", "an OSF project with READMEs: green", one(osf("j3gcx"), "p_j3gcx"), {}),
    ("osf.large", "a large OSF project", one(osf("pngda"), "p_pngda"), {}),
    ("osf.components", "an OSF project with components", one(osf("mc45x"), "p_mc45x"), {}),
    ("osf.mjrpy", "OSF project mjrpy", one(osf("mjrpy"), "p_mjrpy"), {}),
    ("osf.msfcn", "OSF project with a naming problem", one(osf("msfcn"), "p_msfcn"), {}),
    ("osf.yt32c", "OSF data project", one(osf("yt32c"), "p_yt32c"), {}),
    ("osf.3cz2e", "OSF project without files", one(osf("3cz2e"), "p_3cz2e"), {}),
    ("osf.not_public", "an OSF node that is not public", one(osf("ybm3c"), "p_ybm3c"), {}),
    ("osf.file_guid", "a link to one OSF file", one(osf("75qgk"), "p_75qgk"), {}),
    ("osf.file_guid2", "a link to another OSF file", one(osf("k6gbt"), "p_k6gbt"), {}),
    ("osf.component", "an OSF data component", one(osf("6nt4v"), "p_6nt4v"), {}),
    (
        "osf.registration",
        "an OSF registration with its source project",
        one(osf("8c3kb"), "p_8c3kb"),
        {},
    ),
    (
        "osf.registration2",
        "an OSF registration whose rows are all removed",
        one(osf("jqkg7"), "p_jqkg7"),
        {},
    ),
    ("osf.invalid_id", "an invalid OSF id", one(osf("abc"), "p_abc"), {}),
    (
        "osf_github",
        "OSF and GitHub (the testthat case)",
        one(["osf.io/629bx", "github.com/scienceverse/demo"], "p_og"),
        {},
    ),
    (
        "osf.badge_excluded",
        "PsychScience badge links (tvyxz) are not repositories",
        one(["https://osf.io/tvyxz/wiki/home/"], "p_badge"),
        {},
    ),
    (
        "osf.local",
        "an OSF project and a local folder",
        local(CODE_FILES, "p_osf_local", url=osf("629bx")),
        {},
    ),
    (
        "osf.local_only",
        "local_only = TRUE with an OSF link and a local folder",
        local(CODE_FILES, "p_osf_lo", url=osf("629bx"), local_only=True),
        {},
    ),
    (
        "osf.no_peek",
        "peek_zips = FALSE",
        one(osf("629bx"), "p_nopeek", args={"peek_zips": False}),
        {},
    ),
    (
        "osf.paperlist",
        "a paper list: two papers share an OSF project, one has none",
        {
            "papers": [
                {"url": osf("629bx"), "id": "paper_a"},
                {"url": osf("629bx", "j3gcx"), "id": "paper_b"},
                {"url": [], "id": "paper_c"},
            ]
        },
        {},
    ),
    ("demo", "the demo paper (OSF and ResearchBox links)", {"read": [DEMO_JSON]}, {}),
    (
        "psychsci_demo",
        "the psychsci fixtures and the demo paper",
        {"read": [*PSYCHSCI, DEMO_JSON]},
        {},
    ),
    # --- bibr export schema 12.0 papers (read natively) ------------------------------------
    (
        "bibr12.preprint",
        "a bibr 12.0 paper with an OSF project",
        {"read": [BIBR12 + "preprint.json"]},
        {},
    ),
    (
        "bibr12.paperlist",
        "bibr 12.0 papers: an OSF project, an invalid OSF id, no links; and a local folder",
        {
            "read": [BIBR12 + f for f in ("preprint.json", "probe_docx.json", "full.json")],
            "args": {"local_path": FIX + "tidy"},
        },
        {},
    ),
    # --- Zenodo (metacheck's recordings) -----------------------------------------------------
    (
        "zenodo.zip",
        "a Zenodo record with one zip",
        one("https://zenodo.org/records/17754445", "p_zen"),
        {},
    ),
    (
        "zenodo.paperlist",
        "two papers, one Zenodo record not found",
        {
            "papers": [
                {"url": ["https://zenodo.org/records/17754445"], "id": "p_z1"},
                {"url": ["https://zenodo.org/records/123456789"], "id": "p_z2"},
            ]
        },
        {},
    ),
    # --- GitHub ------------------------------------------------------------------------------
    (
        "github.demo",
        "a GitHub repository listed by the contents API",
        one("github.com/scienceverse/demo", "p_gh"),
        {},
    ),
    (
        "github.invalid",
        "a GitHub repository that does not exist",
        one("https://github.com/scienceverse/norepo", "p_gh404"),
        {},
    ),
    # --- the report ------------------------------------------------------------------------------
    (
        "report.osf_github",
        "module_report(): OSF and GitHub",
        one(["osf.io/629bx", "github.com/scienceverse/demo"], "p_rep", report=True),
        {},
    ),
    (
        "report.messy",
        "module_report(): the messy local folder",
        local(
            FIX + "messy",
            "p_rep2",
            text=STUDIES,
        )
        | {"report": True},
        {},
    ),
    (
        "tables.osf_github",
        "report tables: OSF and GitHub",
        one(["osf.io/629bx", "github.com/scienceverse/demo"], "p_tab", tables=True),
        {},
    ),
    (
        "tables.messy",
        "report tables: the messy local folder",
        local(FIX + "messy", "p_tab2", text=STUDIES) | {"tables": True},
        {},
    ),
]


# --- platforms without metacheck recordings (tests/mod_repo_check/mocks) ----------------
DV = "https://dataverse.harvard.edu/dataset.xhtml?persistentId=doi:10.7910/DVN/"
PLATFORM: list[tuple[str, str, list[str]]] = [
    (
        "github.tree",
        "GitHub git trees API: README, licence, data, code, a .tar.gz",
        ["https://github.com/gzorg/treerepo"],
    ),
    (
        "github.truncated",
        "a truncated GitHub tree is not listed (gated)",
        ["https://github.com/gzorg/bigrepo"],
    ),
    ("github.empty", "an empty GitHub repository", ["https://github.com/gzorg/emptyrepo"]),
    ("gitlab.project", "a GitLab project in a subgroup", ["https://gitlab.com/gzorg/sub/glproj"]),
    ("gitlab.big", "a GitLab project with a paginated tree", ["https://gitlab.com/gzorg/bigproj"]),
    (
        "gitlab.missing",
        "a GitLab project that does not exist (gated)",
        ["https://gitlab.com/gzorg/missing"],
    ),
    (
        "zenodo.records",
        "two Zenodo records",
        ["https://zenodo.org/records/5550001", "https://zenodo.org/records/5550005"],
    ),
    (
        "zenodo.peek",
        "zip peeking: a listable zip, a non-zip .zip, a .tar.gz, an E-Prime file, a nameless file",
        ["https://zenodo.org/records/5559001"],
    ),
    ("dataverse", "a Dataverse dataset and one that does not exist", [DV + "ABC123", DV + "NOPE"]),
    (
        "figshare",
        "a Figshare article and project",
        [
            "https://doi.org/10.6084/m9.figshare.18093368.v1",
            "https://figshare.com/projects/PERICLES_-_Heritage_values/133332",
        ],
    ),
    (
        "figshare.share_link",
        "a private Figshare share link",
        ["https://figshare.com/s/5e01cc0cae4cf3e2e14f"],
    ),
    (
        "dryad",
        "a Dryad dataset and one that does not exist",
        ["https://doi.org/10.5061/dryad.j1fd7", "https://doi.org/10.5061/dryad.missing"],
    ),
    (
        "reshare",
        "ReShare deposits",
        ["https://doi.org/10.5255/UKDA-SN-854001", "https://doi.org/10.5255/UKDA-SN-854100"],
    ),
    ("researchdata4tu", "a 4TU.ResearchData dataset", ["https://doi.org/10.4121/16766929.v1"]),
    ("mendeley", "a Mendeley Data dataset", ["https://data.mendeley.com/datasets/vjtxybrc28"]),
    (
        "dataone",
        "a DataONE (KNB) dataset",
        ["https://knb.ecoinformatics.org/view/doi:10.5063/F1TIDY"],
    ),
    (
        "dataone.nameless",
        "a DataONE file without a name: the module fails (as in R)",
        ["https://arcticdata.io/catalog/view/doi:10.18739/A2GT5FG86"],
    ),
    (
        "zenodo.publications",
        "Zenodo records that are publications (a paper alone, a preprint with data, a dataset, "
        "no type with a pdf, no type without files): a paper without data is not a repository",
        [f"https://zenodo.org/records/55590{i}" for i in (10, 11, 12, 13, 14)],
    ),
    (
        "zenodo.only_publication",
        "a paper whose only repository link is a publication: no repositories",
        ["https://zenodo.org/records/5559010"],
    ),
    (
        "zenodo.nameless",
        "a Zenodo file without a name: the module fails (as in R)",
        ["https://zenodo.org/records/5559002"],
    ),
    (
        "dspace7",
        "a DSpace 7 item",
        ["https://repository.gatech.edu/entities/publication/bac086e5-c606-474b-af1e-4a6122694af5"],
    ),
    (
        "dspace.psycharchives",
        "a PsychArchives item (metacheck's recordings)",
        ["https://www.psycharchives.org/handle/20.500.12034/17526"],
    ),
    (
        "dspace.bonndoc",
        "a legacy DSpace item without public files",
        ["https://bonndoc.ulb.uni-bonn.de/xmlui/handle/20.500.11811/1234"],
    ),
    (
        "dspace.restricted",
        "a legacy DSpace item with restricted access",
        ["https://bonndoc.ulb.uni-bonn.de/xmlui/handle/20.500.11811/5678"],
    ),
    (
        "researchbox",
        "a ResearchBox box (downloaded and unzipped)",
        ["https://researchbox.org/4377"],
    ),
    (
        "osf.reg_closed_mirror",
        "a registration whose source project is closed; files from the registration",
        ["https://osf.io/regc1"],
    ),
    (
        "osf.reg_closed",
        "a registration whose source project is closed; no files anywhere",
        ["https://osf.io/regc2"],
    ),
    (
        "osf.reg_closed_plural",
        "two closed source projects of each kind",
        [
            "https://osf.io/regc1",
            "https://osf.io/regc2",
            "https://osf.io/regc5",
            "https://osf.io/regc6",
        ],
    ),
    (
        "osf.reg_public_parent",
        "a registration whose public source project holds the files",
        ["https://osf.io/regp3"],
    ),
    (
        "osf.reg_parent_linked",
        "a registration and its source project, both linked",
        ["https://osf.io/regp3", "https://osf.io/parp3"],
    ),
    ("osf.reg_orphan", "a registration without a source project", ["https://osf.io/regor"]),
    ("osf.private", "a private OSF project", ["https://osf.io/privn"]),
]
ALL_PLATFORMS = list(
    dict.fromkeys(
        u
        for cid, _, urls in PLATFORM
        if not cid.endswith(".nameless") and cid != "osf.reg_closed_plural"
        for u in urls
    )
)
PLATFORM_URLS = [urls for _, _, urls in PLATFORM] + [ALL_PLATFORMS]

CASES += [
    (
        cid,
        note,
        one(urls, "p_" + cid.replace(".", "_")),
        NO_TABLE_COMPARE if cid.endswith(".nameless") else {},
    )
    for cid, note, urls in PLATFORM
]
CASES += [
    (
        "all_platforms",
        "every platform in one paper",
        one(ALL_PLATFORMS, "p_all"),
        NO_TABLE_COMPARE,
    ),
    (
        "all_platforms.paperlist",
        "every platform, spread over a paper list",
        {"papers": [{"url": ALL_PLATFORMS[i::3], "id": f"p_all{i}"} for i in range(3)]},
        NO_TABLE_COMPARE,
    ),
    (
        "all_platforms.report",
        "module_report(): every platform",
        one(ALL_PLATFORMS, "p_allrep", report=True),
        {},
    ),
    (
        "all_platforms.tables",
        "report tables: every platform",
        one(ALL_PLATFORMS, "p_alltab", tables=True),
        {},
    ),
    (
        "zenodo.same_record_twice",
        "one Zenodo record linked as a URL and a DOI: duplicate files are dropped",
        one(
            ["https://zenodo.org/records/5550001", "https://doi.org/10.5281/zenodo.5550001"],
            "p_twice",
        ),
        {},
    ),
    (
        "github.shared",
        "a GitHub repository linked by two papers of a list",
        {
            "papers": [
                {"url": ["https://github.com/gzorg/treerepo"], "id": "p_gh_a"},
                {
                    "url": [
                        "https://github.com/gzorg/treerepo",
                        "https://gitlab.com/gzorg/sub/glproj",
                    ],
                    "id": "p_gh_b",
                },
            ]
        },
        {},
    ),
    (
        "osf_license",
        "osf_license = TRUE: one licence found, one lookup failing (NA)",
        one(osf("629bx", "j3gcx"), "p_lic", args={"osf_license": True}),
        {},
    ),
    (
        "cache",
        "cache = TRUE (listings stored in the repository-info cache)",
        one(
            [
                "https://github.com/gzorg/treerepo",
                "https://zenodo.org/records/5550001",
                "https://gitlab.com/gzorg/sub/glproj",
            ],
            "p_cache",
            args={"cache": True},
        ),
        {},
    ),
]

# --- OSF projects read through a view-only link (metacheck 0.4.3.15) ---------------------
VO_KEY = "0123456789abcdef0123456789abcdef"
VO_PRIVATE = f"https://osf.io/vopri/overview?view_only={VO_KEY}"
VO_PUBLIC = f"https://osf.io/vopub/overview?view_only={VO_KEY}"
CASES += [
    (
        "osf.view_only_private",
        "a private project read through a view-only link: named once, yellow",
        one([VO_PRIVATE], "p_vopriv"),
        {},
    ),
    (
        "osf.view_only_both_links",
        "the paper also links the project plainly: that copy is not 'could not check'",
        one([VO_PRIVATE, "https://osf.io/vopri"], "p_vopriv2"),
        {},
    ),
    (
        "osf.view_only_public",
        "a public project read through a view-only link is not named",
        one([VO_PUBLIC], "p_vopub"),
        {},
    ),
    (
        "osf.view_only_paperlist",
        "two papers share a private project's view-only link; a third links a public one",
        {
            "papers": [
                {"url": [VO_PRIVATE], "id": "p_vo_a"},
                {"url": [VO_PRIVATE, "https://osf.io/vopri"], "id": "p_vo_b"},
                {"url": [VO_PUBLIC], "id": "p_vo_c"},
            ]
        },
        {},
    ),
    (
        "report.osf_view_only",
        "module_report(): a private project read through a view-only link",
        one([VO_PRIVATE], "p_voprep", report=True),
        {},
    ),
]

CASES += [
    (
        "researchbox.peer_review_private",
        "a box read through its peer-review link; ResearchBox says it is private",
        one([RB_PEER], "p_rbpriv", rbox="private"),
        {},
    ),
    (
        "researchbox.peer_review_unknown",
        "a peer-review link, status not known (no ResearchBox key): named as private",
        one([RB_PEER], "p_rbunk", rbox="unknown"),
        {},
    ),
    (
        "researchbox.peer_review_public",
        "a peer-review link to a box that is public: not named",
        one([RB_PEER], "p_rbpub", rbox="public"),
        {},
    ),
    (
        "researchbox.plain_public",
        "a plain link to a public box: not named",
        one([RB_BOX], "p_rbplain", rbox="public"),
        {},
    ),
    (
        "researchbox.not_public",
        "a link without passcode to a box ResearchBox does not show (API answer)",
        one([RB_BOX], "p_rbnp", rbox="not_public_api"),
        {},
    ),
    (
        "researchbox.not_public_page",
        "a link without passcode to a box whose web page asks for a captcha",
        one([RB_BOX], "p_rbnp2", rbox="not_public_page"),
        {},
    ),
    (
        "researchbox.passcode_not_public",
        "a link with its passcode that fails the same way: not 'readers cannot open it'",
        one([RB_PEER], "p_rbnp3", rbox="not_public_api"),
        {},
    ),
    (
        "researchbox.other_error",
        "a box that was not served for another reason: no advice",
        one([RB_BOX], "p_rbother", rbox="other_error"),
        {},
    ),
    (
        "researchbox.peer_review_both",
        "the paper links the box with and without its passcode, and an OSF view-only project",
        one([RB_PEER, VO_PRIVATE], "p_rbboth", rbox="private"),
        {},
    ),
    (
        "researchbox.report_private",
        "module_report(): a private box read through its peer-review link",
        one([RB_PEER], "p_rbrep", rbox="private", report=True),
        {},
    ),
    (
        "researchbox.report_not_public",
        "module_report(): a box readers cannot open",
        one([RB_BOX], "p_rbrep2", rbox="not_public_api", report=True),
        {},
    ),
]

# --- DSpace items their host does not know (UPSTREAM_ISSUES U43) -------------------------
# Nothing is recorded for them, so every REST lookup fails on both sides (httptest2
# errors, the Python replay answers 404).
PA_HANDLE = "https://www.psycharchives.org/handle/20.500.12034/"
CASES += [
    (
        cid,
        note,
        one(urls, "p_" + cid.replace(".", "_")),
        {},
    )
    for cid, note, urls in (
        ("dspace.unfound", "a PsychArchives item that does not exist", [PA_HANDLE + "99991"]),
        (
            "dspace.unfound_two",
            "two PsychArchives items that do not exist",
            [PA_HANDLE + "99991", PA_HANDLE + "99992"],
        ),
        (
            "dspace.found_and_unfound",
            "a PsychArchives item and one that does not exist",
            [PA_HANDLE + "17526", PA_HANDLE + "99991"],
        ),
        (
            "dspace7.unfound",
            "a DSpace 7 item that does not exist",
            [
                "https://repository.gatech.edu/entities/publication/"
                "00000000-0000-4000-8000-000000000000"
            ],
        ),
    )
]


# --- file-sharing services, archives listed and not checked, file kinds (#660, #648) ------------
# GEO, CRAN and ICPSR records are not recorded either: every request fails on both sides, so the
# deposit is "unfound" and set aside the same way (the ownership engine decides which are the
# authors' own, on both sides).
DROPBOX = "https://www.dropbox.com/s/abc123/project.zip?dl=0"
CASES += [
    (
        "file_share.dropbox",
        "a link to Dropbox and no repository: yellow, with the warning",
        one(
            [],
            "p_fs1",
            [f"All data and code are available at {DROPBOX}."],
        ),
        {},
    ),
    (
        "file_share.two",
        "two file-sharing services, one of them a hyperlink only",
        one(
            ["https://drive.google.com/drive/folders/1AbC?usp=sharing"],
            "p_fs2",
            [f"Data are at {DROPBOX} and code at https://app.box.com/s/xyz9."],
        ),
        {},
    ),
    (
        "file_share.with_local",
        "a file-sharing link beside a checked local folder: the light is yellow",
        local(FIX + "tidy", "p_fs3", text=[f"Materials are on {DROPBOX}."]),
        {},
    ),
    (
        "file_share.none",
        "no such link: no warning, a zero count",
        one([], "p_fs4", ["Data are at https://osf.io/abcde."]),
        {},
    ),
    (
        "seq.geo_only",
        "a GEO accession and nothing else: set aside, the light is na",
        one([], "p_seq1", ["RNA-seq data are deposited in GEO (GSE149523)."]),
        {},
    ),
    (
        "seq.with_local",
        "a GEO accession beside a checked local folder: only the folder is checked",
        local(FIX + "tidy", "p_seq2", text=["RNA-seq data are deposited in GEO (GSE149523)."]),
        {},
    ),
    (
        "cran.only",
        "a CRAN package: set aside, the light is na",
        one(
            [], "p_cran1", ["Our package is on CRAN: https://CRAN.R-project.org/package=metacheck."]
        ),
        {},
    ),
    (
        "icpsr.only",
        "an openICPSR package: set aside, the light is na",
        one([], "p_icpsr1", ["Data and code: https://doi.org/10.3886/E195681V1."]),
        {},
    ),
    (
        "local.kinds",
        "file kinds decide the counts: an empty README does not count, a .7z and a .jar are "
        "archives, a .log.gz is not; .Rapp.history and .RDataTmp are junk",
        local(FIX + "kinds", "p_kinds"),
        {},
    ),
    # --- metacheck 0.5.2: supplementary files, registry, cited-only shares, listings -------
    (
        "supplement.geo",
        "a GEO deposit beside the publisher's supplementary file: both kept (E-11)",
        one(
            [],
            "p_supp_geo",
            [
                "Data availability. Our sequencing data have been deposited in GEO under accession GSE149523."
            ],
            scenario="supp",
        ),
        {},
    ),
    (
        "supplement.cran",
        "an R package on CRAN beside the publisher's supplementary file (E-11)",
        one(
            [],
            "p_supp_cran",
            [
                "We developed the R package leafmicro, available at "
                "https://CRAN.R-project.org/package=leafmicro."
            ],
            scenario="supp",
        ),
        {},
    ),
    (
        "supplement.only",
        "the publisher's supplementary file and nothing else: the no-repository result",
        one([], "p_supp_only", ["No data were shared."], scenario="supp"),
        {},
    ),
    (
        "supplement.copy",
        "a supplementary file that is also in the linked folder (same name and size): a copy",
        {**local(FIX + "tidy", "p_supp_copy"), "scenario": "supp_copy"},
        {},
    ),
    (
        "registry.named",
        "a repository registered at re3data, named only (#755; metacheck's test registry)",
        one(
            [],
            "p_reg_named",
            [
                "Atomic coordinates have been deposited in the Protein Data Bank under "
                "accession 6JNX."
            ],
            scenario="registry",
        ),
        {},
    ),
    (
        "registry.linked",
        "a repository registered at re3data, linked (#755)",
        one(
            ["https://ukdataservice.ac.uk/study/8000"],
            "p_reg_linked",
            ["The data are held by the UK Data Service at https://ukdataservice.ac.uk/study/8000."],
        ),
        {},
    ),
    (
        "file_share.cited_only",
        "a file-sharing link in the reference list, cited as a source: no warning (#747)",
        {"build": {"name": "ref_paper", "citing": "We coded the answers following Lee (2020)."}},
        {},
    ),
    (
        "file_share.cited_shared",
        "a file-sharing link in the reference list where the citing sentence shares data (#747)",
        {
            "build": {
                "name": "ref_paper",
                "citing": "All data are available on Google Drive (Lee, 2020).",
            }
        },
        {},
    ),
    (
        "ldbase.listing_incomplete",
        "an LDbase project the host could not list in full: partial_repos (A2-6)",
        one(
            [],
            "p_ld_inc",
            [f"Data and code: {LDBASE_URL}"],
            scenario="ldbase_incomplete",
            args={"peek_zips": False},
        ),
        {},
    ),
    (
        "git.symlinks",
        "a GitHub and a GitLab repository with a symbolic link each: both listed (#700)",
        one(
            [],
            "p_symlinks",
            ["Code: https://github.com/a/b and https://gitlab.com/a/b"],
            scenario="symlinks",
        ),
        {},
    ),
]


# cases whose repo_error R fills with its own crash text (a dplyr, match() or
# data.frame() error) where pytacheck says what went wrong: error texts are not
# compared, only whether each row has one (compare: presence, docs/PARITY.md)
REPO_ERROR_PRESENCE = {"osf.invalid_id", "figshare.share_link", "dspace.unfound_two"}


def case(cid: str, note: str, spec: dict[str, Any], ignore: Any) -> dict[str, Any]:
    fn = "run_repo"
    py_args = {
        k: v
        for k, v in spec.items()
        if k
        in (
            "papers",
            "read",
            "paperlist",
            "args",
            "mocks",
            "report",
            "tables",
            "rbox",
            "nopaper",
            "scenario",
            "build",
        )
    }
    out: dict[str, Any] = {
        "id": f"repo_check.{cid}",
        "note": note,
        "r": "identity",
        "py": f"tests.mod_repo_check.parity_support.{fn}",
        "args": {"x": {"$expr": {"r": r_expr(spec), "py": "None"}}},
        "py_drop": ["x"],
        "py_args": py_args,
    }
    if ignore:
        out["compare"] = {"ignore": list(ignore)} if isinstance(ignore, list) else dict(ignore)
    if spec.get("tables") or spec.get("report"):
        out.pop("compare", None)
    if cid in REPO_ERROR_PRESENCE:
        out.setdefault("compare", {})["presence"] = ["gated_repos.repo_error"]
    return out


class _Dumper(yaml.SafeDumper):
    """Double-quote every string (R's YAML reader would turn "yes"/"1.0" into values)."""


_Dumper.add_representer(str, lambda d, s: d.represent_scalar("tag:yaml.org,2002:str", s, style='"'))


def main() -> None:
    data = {
        "area": "mod_repo_check",
        "cases": [case(*c) for c in CASES],
    }
    header = (
        "# Parity cases for the repo_check module (inst/modules/repo_check.R).\n"
        "# Generated by tests/mod_repo_check/make_cases.py -- do not edit by hand.\n"
    )
    text = yaml.dump(data, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=10_000)
    OUT.write_text(header + text, encoding="utf-8")


if __name__ == "__main__":
    main()
