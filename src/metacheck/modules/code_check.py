"""Code Check (port of ``inst/modules/code_check.R``).

The per-file analysis loop, the summary table, the version-pinning report and
the manifest merge live in :mod:`metacheck.modules._code_check`; the code
scanners are :mod:`metacheck.codecheck.core`.
"""

from __future__ import annotations

import math
import os
import re
import warnings
from typing import Any, cast

import pandas as pd

from metacheck._values import is_missing
from metacheck.archives.download import _download_failed_text
from metacheck.codecheck.core import _code_missing_files
from metacheck.module import get_prev_outputs, module
from metacheck.modules._code_check import (
    CHECKED_LANGS,
    LISTED_LANGS,
    analyse_files,
    col,
    collected_frame,
    location_series,
    merge_manifests,
    seed_analysis_cols,
    summary_table,
    version_pin_report,
)
from metacheck.modules._count_refused import _count_refused_add, _repos_over_count
from metacheck.report import link, plural, scroll_table

_INTRO = (
    "Below, we describe some best coding practices and give the results of automatic "
    "evaluation of these practices in the code files below. This check may miss things or "
    "produce false positives if your scripts are less typical."
)
_LIBRARY = (
    "Best programming practice is to load all required libraries/imports in one block near "
    "the top of the code."
)
_ABSOLUTE = (
    "Best programming practice is to use relative file paths (e.g., './files') instead of "
    "absolute file paths (e.g., 'C://Lakens/project_dir/files') as these folder names do not "
    "exist on other computers."
)
_SETWD = (
    "Best programming practice is to avoid `setwd()` in analysis code: it hardcodes an "
    "assumption about the working directory (often an absolute path on the author's own "
    "machine), so the code can break when run anywhere else. Keep the working directory as the "
    "caller sets it and use relative paths."
)
_INSTALL = (
    "Best programming practice is to avoid `install.packages()` in analysis code: it installs "
    "software on whoever runs the script without asking, which is at minimum disruptive (an "
    "unexpected install, network access, a package version the author never tested against) "
    "and at worst a security risk if it points at an untrusted repository. Document required "
    "packages instead (a README, or a list of them: an `renv.lock`/`DESCRIPTION` for R, a "
    "`requirements.txt` for Python)."
)
_COMMENTS = (
    "Best programming practice is to add comments to code, to explain what the code does (to "
    "yourself in the future, or peers who want to re-use your code)."
)
_NO_PACKAGES = (
    "No packages/libraries were detected as loaded in the code files. (This check reads R and "
    "Python imports; other languages are not scanned for packages.) Even when no imports are "
    "detected, it is good practice to record the exact package versions the analysis depended "
    'on \u2014 see "Reproducible Environment" below.'
)

# R: col_labels of the table of code files
_COL_LABELS = {
    "file_name": "File Name",
    "percentage_comment": "% Comments",
    "loaded_files_missing": "Missing Files",
    "code_abs_path": "Absolute Paths",
    "library_max_between": "Code Between Libraries",
}


@module(
    title="Code Check",
    description="""
        This module retrieves information from repositories checked by repo_check about code files (R, Python, SAS, SPSS, Stata, Mplus, MATLAB).
    """,
    details="""
        The Code Check module checks R (also R Markdown and Quarto), Python (also Jupyter notebooks), SAS, SPSS, Stata, Mplus, and MATLAB files, using regular expressions to check the code; JASP files are listed but not read. The language of a Quarto document or a notebook is read from the downloaded file (its engine or kernel), not from its extension; with `download = FALSE`, an online notebook counts as Python and an online Quarto document as R. The regular expression search will detect the number of comments, the lines at which libraries/imports are loaded, attempts to detect absolute paths to files, `setwd()` and `install.packages()` calls, and lists files that are loaded, and checks if these files are in the repository; R code is also parsed. The module will return suggestions to improve the code if there are no comments, if libraries/imports are loaded with more than 3 lines between them, if files that are loaded are not in the repository, if absolute file paths, `setwd()` or `install.packages()` are found, and if R code cannot be parsed.

        The regular expressions can miss information in code files, or falsely detect parts of the code as a fixed file path. Libraries/imports might be loaded in one block, even if there are more than 3 intermittent lines. The module was tried out internally on papers published in Psychological Science, but has not been formally validated. There might be valid reasons why some loaded files can\u2019t be shared, but the module can\u2019t evaluate these reasons, and always gives a warning.

        The module also checks whether the repository pins the R/package versions the analysis actually depended on: an `renv.lock` file (parsed for the R version and every locked package + its version/source), a `sessionInfo()`/`sessioninfo::session_info()` text dump (matched by filename \u2014 `sessionInfo.txt`/`session_info.txt` and similar, or embedded in a README or an R script), or a `groundhog::groundhog.library()`/`checkpoint::checkpoint()` date-pin call in the code (a bare `library(groundhog)`/`library(checkpoint)` does not count \u2014 the pinning call itself must be present). For Python code, it looks for a list of packages by file name (such as `requirements.txt`, `environment.yml`, `Pipfile.lock`, `poetry.lock`, `uv.lock` or `pyproject.toml`). When R or Python code has no such record, the report flags it as a reproducibility gap: package versions may drift between when the analysis was run and any later reproduction attempt. For code in other languages, the report asks to state the software version in the README.

        If you want to extend the package to perform additional checks on code files, or make the checks work on other types of code files, reach out to the Metacheck development team.

        Checking code requires downloading its file contents. For a paper whose
        repository is on Dryad, this never succeeds unless a Dryad API key is
        set: Dryad requires one to download file bytes, even from a fully public
        dataset (listing the repository's files does not need one). Without a
        key, every Dryad-hosted code file is listed but unchecked, and the
        reason, which names Dryad and `?dryad_pat`, is given in the report and, with
        `manifest`, among the download failures recorded there.

        <validation>This module has not been validated. All checks in the code_check module have unknown error rates. Carefully evaluate the output of this module. You can help improve this module by reporting an issue on GitHub.</validation>
    """,
    keywords=["results"],
    requires=["network"],
    author=[
        "Daniel Lakens <D.Lakens@tue.nl>",
        "Raphael Merz <r.t.p.merz@tue.nl>",
    ],
    params={
        "paper": "a paper object or paperlist object, or NULL to check local files only "
        "(see [test_paper()])",
        "local_path": "optional path to a local directory. When provided, all files in that "
        "directory (recursively) are added to the file list alongside any files found via "
        "`repo_check`.",
        "local_only": "if TRUE, skip online repository lookups (see `repo_check`)",
        "download": "if TRUE (default), download the code files to be checked from online "
        "repositories so they are read locally. Set FALSE to stream each file from its URL "
        "instead.",
        "max_file_size": "largest single file to download, in MB (default 100). A file over this "
        "is skipped on its own; the rest of the repository is still downloaded. Set `Inf` for "
        "no cap.",
        "max_download_size": "largest total download per repository, in MB (default 500), used "
        "as a budget: files already in the cache count first, then missing files are added while "
        "they fit: code, readmes and codebooks first, then tabular data, then the rest, the "
        "smallest first within each. A file whose size cannot be found out is "
        "downloaded only up to `max_file_size` or what is left of the budget, whichever is "
        "smaller, and left out if it is larger. Set `Inf` for no cap.",
        "max_files_per_repo": "largest file COUNT a single repository may have before it is "
        "refused outright (default 100,000; `Inf` for no cap). Such a repository is refused "
        "before code_check looks at its files one by one (#702). See [download_repo_files()]'s "
        "own parameter of the same name.",
        "max_code_size": "largest code file to analyse, in MB (default 5). A larger file is "
        "listed with the reason but not read: a script of 800,000 lines kept code_check busy "
        "for 16 minutes (#700). Set `Inf` for no limit.",
        "osf_max_requests": "the largest number of requests to the OSF for listing one OSF project, "
        "passed to `repo_check()` when this module runs it (default 50; `Inf` for no limit). A "
        "project listed only in part is named in a warning before anything is downloaded, because "
        "files in folders not yet opened are not downloaded either.",
        "cache": "if TRUE, keep downloaded files in a persistent on-disk cache (see "
        "[repo_cache_dir()]) so they are reused on later runs. If FALSE (the default), "
        "download to a temporary directory discarded when the session ends. Clear the cache "
        "with [repo_cache_clear()].",
        "skip_on_api_limit": "if TRUE, a 429 that carries a confirmed rate-limit-exhausted "
        "signal (e.g. Dryad's per-day quota) skips that file instead of waiting out the "
        "host's own reset. Default FALSE (always wait for a confirmed reset) -- see "
        "[download_repo_files()]'s own parameter of the same name. Also forwarded to "
        "`repo_check()` and to `.code_expand_zip()`'s own zip-peeking step, both of which make "
        "the same kind of request and can hit the same rate limit.",
        "manifest": "optional path to a metacheck manifest directory or `*.manifest.json` "
        "file. When given, the distinct packages loaded across the paper's code are merged "
        "into the manifest's `code$packages` section, and any code file this module tried and "
        "failed to download (after retries) is recorded in `code$files_failed` (`file_name`, "
        "`repo_url`, `file_url`, `error` per file -- the `file_url` is a direct link to fetch "
        "it manually) (see [manifest_merge()]), preserving any `files`/`provenance` written by "
        "`data_check`. A directory resolves to `<paper_id>.manifest.json` inside it; the "
        "manifest is created if it does not yet exist.",
        "llm": "whether this check may use the language model (TRUE or FALSE); the default "
        "copies the global setting `llm_use()`. This check calls no model itself, so the value "
        "has no effect yet",
    },
)
def code_check(
    paper: Any,
    local_path: str | os.PathLike[str] | None = None,
    local_only: bool = False,
    download: bool = True,
    max_file_size: float = 100,
    max_download_size: float = 500,
    max_files_per_repo: float = 100000,
    max_code_size: float = 5,
    osf_max_requests: float = 50,
    cache: bool = False,
    skip_on_api_limit: bool = False,
    manifest: str | os.PathLike[str] | None = None,
    llm: bool | None = None,
) -> dict[str, Any]:
    """Port of ``inst/modules/code_check.R::code_check()``.

    Checks the code files (R, R Markdown, Quarto, Python and notebooks, SAS,
    SPSS, Stata, Mplus, MATLAB; JASP files are listed but not read) of the
    paper's repositories -- from ``data_check``'s ``structure`` or
    ``repo_check``'s ``table`` earlier in the chain, else a fresh
    ``repo_check`` run -- for comments, absolute paths, ``setwd()`` and
    ``install.packages()`` calls, scattered library loading, loaded files
    missing from the repository, R parse errors, loaded packages, and whether
    the R/package environment is pinned (``renv.lock``, ``sessionInfo()``,
    ``groundhog``/``checkpoint``).

    Dryad needs an API key (:func:`~metacheck.dryad_pat` or
    :func:`~metacheck.dryad_auth`) to download file contents, even from a
    public dataset: without one, Dryad-hosted code files are listed but not
    checked, and their download failure says that a key is missing.
    """
    from metacheck.codecheck.core import (
        _code_env_pinned,
        _code_expand_html,
        _code_expand_mplus,
        _code_expand_smcl,
        _code_expand_spv,
        _code_expand_zip,
        _code_predownload,
        _in_others_code_folder,
        _in_renv_folder,
        _version_pin_scan,
        code_packages,
    )

    # data_check's structure is a superset of repo_check's table (archives
    # expanded); a local_path forces a fresh repo_check
    all_files: pd.DataFrame | None = None
    if local_path is None:
        all_files = get_prev_outputs("data_check", "structure")
        if all_files is None:
            all_files = get_prev_outputs("repo_check", "table")
    # OSF projects repo_check listed only in part (`osf_max_requests`); warned about below,
    # before anything is downloaded
    listing_partial = (
        get_prev_outputs("repo_check", "partial_repos") if local_path is None else None
    )
    # repositories repo_check found but could not list (#501); named in the report with the ones
    # above (metacheck #681)
    listing_gated = get_prev_outputs("repo_check", "gated_repos") if local_path is None else None
    # the authors' own deposits in sequence and expression archives (#660)
    archive_deposits = (
        get_prev_outputs("repo_check", "archive_deposits") if local_path is None else None
    )
    if all_files is None:
        from metacheck.module import module_run, use_setting

        effective_local_only = bool(local_only) or bool(use_setting("offline", False))

        # skip_on_api_limit is forwarded too: repo_check's own zip peeking can
        # hit the same rate limit as a download (metacheck issue #427)
        if local_path is not None:
            mo = module_run(
                paper,
                "repo_check",
                local_path=local_path,
                local_only=effective_local_only,
                cache=cache,
                osf_max_requests=osf_max_requests,
                skip_on_api_limit=skip_on_api_limit,
                max_file_size=max_file_size,
                max_download_size=max_download_size,
                llm=llm,
            )
        else:
            mo = module_run(
                paper,
                "repo_check",
                local_only=effective_local_only,
                cache=cache,
                osf_max_requests=osf_max_requests,
                skip_on_api_limit=skip_on_api_limit,
                max_file_size=max_file_size,
                max_download_size=max_download_size,
                llm=llm,
            )
        listing_partial = mo.get("partial_repos")
        listing_gated = mo.get("gated_repos")
        archive_deposits = mo.get("archive_deposits")
        all_files = mo.table
        if all_files is None:
            all_files = pd.DataFrame(
                {
                    "file_name": pd.Series([], dtype="string"),
                    "repo_url": pd.Series([], dtype="string"),
                }
            )
    all_files = all_files.reset_index(drop=True).copy()
    all_files.attrs = {}
    # Repositories with more files than max_files_per_repo are refused here, before the steps
    # below that take time for every file (metacheck #702)
    from metacheck.archives.download import _cap_report

    own_refused = _repos_over_count(all_files, max_files_per_repo)
    for m in own_refused["message"].tolist():
        _cap_report(m)
    # data_check's `structure` no longer has the rows of a repository it refused, so the count
    # above cannot see it: its refusal is taken over, without a second warning (#706)
    count_refused = cast(
        pd.DataFrame,
        _count_refused_add(
            own_refused,
            get_prev_outputs("data_check", "count_refused") if local_path is None else None,
        ),
    )
    if len(count_refused) > 0:
        all_files = all_files.loc[~all_files["repo_url"].isin(count_refused["repo_url"])].copy()
        all_files = all_files.reset_index(drop=True)
        all_files.attrs = {}
    if download is True and len(all_files) > 0:
        from metacheck.llm.cap_prompt import _cap_report_partial

        _cap_report_partial(
            listing_partial, all_files["repo_url"].tolist() if "repo_url" in all_files else []
        )
    # repositories listed only in part or not at all: the checks below do not see all their files,
    # which the report and summary say (metacheck #681)
    from metacheck.archives.download import _repos_not_listed_text

    not_listed = _repos_not_listed_text(
        listing_partial,
        listing_gated,
        all_files["repo_url"].tolist() if "repo_url" in all_files else [],
    )

    def set_language(df: pd.DataFrame) -> pd.DataFrame:
        df["language"] = pd.Series(_file_name_languages(df), index=df.index, dtype="string")
        return df

    set_language(all_files)
    # each repository's whole listing, before the expand steps add archive members: the catch-up
    # download counts with it too, and makes its choice of files for the budget from it (#699)
    listing = all_files.copy()

    # one download pass for everything the steps below might need
    # (the repositories refused above for their number of files first)
    predl_gated: list[pd.DataFrame | None] = (
        [count_refused[["repo_url", "message"]]] if len(count_refused) > 0 else []
    )
    failed_parts: list[pd.DataFrame | None] = []
    if download is True:
        all_files = _code_predownload(
            all_files,
            max_file_size,
            max_download_size,
            cache,
            skip_on_api_limit,
            max_files_per_repo,
        )
        predl_gated.append(all_files.attrs.get("gated"))
        failed_parts.append(all_files.attrs.get("failed"))
        all_files = all_files.copy()
        all_files.attrs = {}

    # rendered outputs whose code can be recovered (.spv, .smcl, .out, .html)
    # and unexpanded remote .zip archives
    size_args = (max_file_size, max_download_size, cache, skip_on_api_limit, max_files_per_repo)
    for pattern, expand in (
        (r"\.spv$", _code_expand_spv),
        (r"\.smcl$", _code_expand_smcl),
        (r"\.out$", _code_expand_mplus),
        (r"\.html?$", _code_expand_html),
    ):
        if _any_name(all_files, pattern):
            all_files = set_language(expand(all_files, *size_args).reset_index(drop=True))
    if _any_name(all_files, r"\.zip$"):
        all_files = set_language(
            _code_expand_zip(
                all_files,
                skip_on_api_limit,
                cache,
                max_download_size=max_download_size,
                max_file_size=max_file_size,
                max_files_per_repo=max_files_per_repo,
            ).reset_index(drop=True)
        )
    all_files.attrs = {}

    # A notebook (.ipynb) or Quarto document (.qmd) declares its language INSIDE the file, which
    # code_lang() above could not read from the bare file name: every notebook came out "Python"
    # and every Quarto document "R", R notebooks and Python/Julia documents included. Read it
    # again from the downloaded copy, so an R notebook is checked as R and a Julia notebook is not
    # checked (or run by reproducibility_check) as Python (metacheck #480).
    all_files = _language_from_copy(all_files)

    ## find relevant code files ----
    language = col(all_files, "language")
    # renv's own files (renv/activate.R, renv/library/) are not the paper's code; see
    # _in_renv_folder(); nor is code by others the deposit bundles, such as Stata packages in
    # extra_ados/ (#648; see _is_others_code_path())
    relevant = [
        lang in LISTED_LANGS and not r and not o
        for lang, r, o in zip(
            language,
            _in_renv_folder(all_files),
            _in_others_code_folder(all_files),
            strict=True,
        )
    ]
    code_files = all_files.loc[relevant].reset_index(drop=True)
    code_langs = col(code_files, "language")
    lang_parts = [f"{sum(1 for x in code_langs if x == lang)} {lang}" for lang in LISTED_LANGS]
    summary_code = (
        f"We found {', '.join(lang_parts[:-1])}, and {lang_parts[-1]} code "
        f"file{plural(len(code_files))}."
    )
    is_checked = [lang in CHECKED_LANGS for lang in code_langs]
    checked_files = code_files.loc[is_checked].reset_index(drop=True)

    # no relevant code files found ----
    if len(code_files) == 0:
        from metacheck.papers.tables import paper_id

        # paper = None (local files only) is one paper of unknown id
        pids: list[Any] = [None] if paper is None else list(paper_id(paper))
        out: dict[str, Any] = {
            "table": code_files,
            # yellow when a repository was not listed in full: its code may exist unseen (#681)
            # (also when one was refused for its number of files, #702, which is said here too)
            "traffic_light": (
                "na" if not_listed["summary"] is None and len(count_refused) == 0 else "yellow"
            ),
            "summary_text": (
                summary_code
                if not_listed["summary"] is None and len(count_refused) == 0
                else "".join(
                    f"\n-  {x}"
                    for x in (
                        summary_code,
                        *([not_listed["summary"]] if not_listed["summary"] is not None else []),
                        *count_refused["message"].tolist(),
                    )
                )
            ),
            "summary_table": pd.DataFrame(
                {
                    "paper_id": pd.Series(pids, dtype="string"),
                    "code_n": pd.Series([0.0] * len(pids), dtype="float64"),
                }
            ),
            "na_replace": {"code_n": 0},
            # for reproducibility_check, which names them too (#706)
            "count_refused": count_refused,
        }
        if not_listed["report"] is not None:
            out["report"] = not_listed["report"]
        return out

    from metacheck.module import use_setting

    offline_mode = bool(use_setting("offline", False))
    effective_download = False if offline_mode else download
    # Why a row was left out by a download limit (None for the others), from the download below:
    # such a file is not read from the web instead (#699)
    limit_refused: list[str | None] = [None] * len(checked_files)
    # download the code files the pre-pass could not classify yet
    if effective_download is True and "file_url" in checked_files.columns:
        need_dl = _need_download(checked_files)
        if any(need_dl):
            from metacheck.archives.download import download_repo_files

            dl = download_repo_files(
                checked_files.loc[need_dl].reset_index(drop=True),
                max_file_size=max_file_size,
                max_download_size=max_download_size,
                max_files_per_repo=max_files_per_repo,
                # the repository's whole listing, as in the pre-pass: its file count and the
                # choice of files for the budget (#699); R once counted only its code files, so
                # a refused repository was reported twice with different counts (U88)
                repo_listing=listing,
                cache=cache,
                skip_on_api_limit=skip_on_api_limit,
            )
            checked_files = _set_file_location(checked_files, need_dl, dl)
            refused_dl = getattr(dl, "attrs", {}).get("limit_refused")
            if refused_dl is not None and len(refused_dl) > 0:
                refused_vals = [None if is_missing(v) else str(v) for v in refused_dl.tolist()]
                k = 0
                for i, m in enumerate(need_dl):
                    if m:
                        limit_refused[i] = refused_vals[k % len(refused_vals)]
                        k += 1
            predl_gated.append(getattr(dl, "attrs", {}).get("gated"))
            failed_parts.append(getattr(dl, "attrs", {}).get("failed"))

    # repositories refused by the size caps: each refusal once
    gated = _bind(predl_gated)
    if gated is not None and len(gated) > 0 and "message" in gated.columns:
        for m in dict.fromkeys(col(gated, "message")):
            summary_code = f"{summary_code} {'NA' if m is None else m}"
            warnings.warn("NA" if m is None else str(m), stacklevel=2)

    # Check code ----
    rows, r_text_by_paper = analyse_files(
        checked_files,
        limit_refused=limit_refused,
        max_file_size=max_file_size,
        skip_on_api_limit=skip_on_api_limit,
        max_code_size=max_code_size,
    )
    if not rows:
        # nothing analysed (every repository gated, or no file locations)
        code_files = seed_analysis_cols(code_files)
    else:
        from metacheck._r.frames import bind_rows

        collected = collected_frame(checked_files, rows)
        unchecked = code_files.loc[[not c for c in is_checked]]
        code_files = bind_rows([collected, unchecked]).reset_index(drop=True)
    # which of the files each code file reads are missing: decided once every script of the paper
    # has been read, as another script may make them (#648)
    code_files = _code_missing_files(code_files, all_files)
    checked = code_files["checked"].astype("boolean").fillna(False)
    code_files["checked"] = checked.astype("boolean")

    ## code files not checked, each with the reason (#700) ----
    not_checked = _not_checked_table(code_files, all_files)
    n_nc = len(not_checked)
    summary_not_checked = (
        f"{n_nc} code file{plural(n_nc)} {plural(n_nc, 'was', 'were')} not checked; the report "
        f"names {plural(n_nc, 'it', 'them')} and says why."
        if n_nc
        else None
    )
    report_not_checked = (
        [
            "#### Code files not checked",
            f"We did not check {n_nc} code file{plural(n_nc)}, for the reason given with each:",
            scroll_table(not_checked, maxrows=5),
        ]
        if n_nc
        else []
    )

    # Reporting ----
    names = col(code_files, "file_name")
    has = code_files.columns.__contains__

    def nums(c: str) -> list[float | None]:
        return [None if v is None else float(v) for v in col(code_files, c)] if has(c) else []

    def which(c: str, cond: Any) -> list[int]:
        return [i for i, v in enumerate(nums(c)) if v is not None and not math.isnan(v) and cond(v)]

    ## library ----
    library_issue = [names[i] for i in which("library_max_between", lambda v: v > 3)]
    if not library_issue:
        report_library = (
            f"{_LIBRARY} In all code files, libraries/imports were loaded in one block."
        )
        summary_library = "All libraries/imports were loaded in one block."
    else:
        # R: "In %d code files" whatever the count (UPSTREAM_ISSUES U82)
        n = len(library_issue)
        report_library = (
            f"{_LIBRARY} In {n} code file{plural(n)}, libraries/imports were at multiple "
            "places (i.e., with more than 3 non-comment lines in between)."
        )
        summary_library = (
            f"Libraries/imports were loaded in multiple places in {', '.join(library_issue)}."
        )

    ## absolute paths ----
    abs_rows = which("code_abs_path", lambda v: v > 0)
    absolute_issues = [names[i] for i in abs_rows]
    report_table_absolute = None
    if not absolute_issues:
        report_absolute = f"{_ABSOLUTE} No absolute file paths were found in any of the code files."
    else:
        n = len(absolute_issues)
        report_absolute = (
            f"{_ABSOLUTE} The following absolute file paths were found in {n} code "
            f"file{plural(n)}. However, some of these may be false positives, such as a path "
            "inside a Docker container, or a piece of a path that the code adds to a folder. "
        )
        report_table_absolute = _subtable(
            code_files,
            abs_rows,
            {"file_name": "File name", "absolute_paths": "Absolute paths found"},
        )

    ## setwd() ----
    setwd_rows = which("code_setwd", lambda v: v > 0)
    setwd_issues = [names[i] for i in setwd_rows]
    report_table_setwd = None
    if not setwd_issues:
        report_setwd = f"{_SETWD} No `setwd()` calls were found in any of the code files."
        summary_setwd = "No setwd() calls were found."
    else:
        n = len(setwd_issues)
        report_setwd = f"{_SETWD} `setwd()` calls were found in {n} code file{plural(n)}."
        summary_setwd = "setwd() calls were found."
        report_table_setwd = _subtable(
            code_files, setwd_rows, {"file_name": "File name", "setwd_calls": "setwd() calls found"}
        )

    ## install.packages() ----
    install_rows = which("code_install_packages", lambda v: v > 0)
    install_packages_issues = [names[i] for i in install_rows]
    report_table_install_packages = None
    if not install_packages_issues:
        report_install_packages = (
            f"{_INSTALL} No `install.packages()` calls were found in any of the code files."
        )
        summary_install_packages = "No install.packages() calls were found."
    else:
        n = len(install_packages_issues)
        report_install_packages = (
            f"{_INSTALL} `install.packages()` calls were found in {n} code file{plural(n)}."
        )
        summary_install_packages = "install.packages() calls were found."
        report_table_install_packages = _subtable(
            code_files,
            install_rows,
            {
                "file_name": "File name",
                "install_packages_calls": "install.packages() calls found",
            },
        )

    ## Comments ----
    pct = nums("percentage_comment")
    n_analysed = sum(1 for v in pct if v is not None and not math.isnan(v))
    zero_rows = which("percentage_comment", lambda v: v == 0)
    comment_issue = [names[i] for i in zero_rows]
    if has("has_docstring"):
        docs = col(code_files, "has_docstring")
        n_docstring_only = sum(
            1 for i in zero_rows if code_langs_of(code_files, i) == "Python" and docs[i] is True
        )
    else:
        n_docstring_only = 0
    if n_analysed == 0:
        report_comments = f"{_COMMENTS} None of the files found could be checked for comments."
        summary_comments = "No code files could be checked for comments."
    elif not comment_issue:
        report_comments = f"{_COMMENTS} All your code files had comments."
        summary_comments = "All your code files had comments."
    else:
        docstring_note = ""
        if n_docstring_only > 0:
            k = n_docstring_only
            docstring_note = (
                f" Note: this percentage counts only `#` comments; {k} of these Python "
                f"file{plural(k)} {plural(k, 'is', 'are')} documented via docstrings "
                '(`"""..."""`), which are not counted as comments here since they are string '
                "literals, not comment syntax."
            )
        n = len(comment_issue)
        has_doc = any(
            isinstance(nm, str) and bool(re.search(r"\.(?:rmd|qmd|ipynb)$", nm, re.I))
            for nm in comment_issue
        )
        document_note = (
            " In R Markdown, Quarto and notebook files, only comments inside the code are "
            "counted, not the text around it."
            if has_doc
            else ""
        )
        report_comments = (
            f"{_COMMENTS} {n} code file{plural(n)} had no comments: {', '.join(comment_issue)}."
            f"{docstring_note}{document_note}"
        )
        summary_comments = f"{n} code file{plural(n)} ({', '.join(comment_issue)}) had no comments."

    ## Missing files ----
    missing_rows = which("loaded_files_missing", lambda v: v > 0)
    missingfiles_issue = [names[i] for i in missing_rows]
    report_table_files_missing = None
    # Only the code files that were read count for "all present": a file that did not parse or
    # was not downloaded was not looked at (#648, "all files present" for code the check could
    # not look at, 7 preprints)
    n_read = sum(1 for v in nums("loaded_files_missing") if v is not None and not math.isnan(v))
    n_code = len(code_files)
    if not missingfiles_issue:
        if n_read == 0:
            report_missingfiles = (
                "We could not read any code file, so we could not check which files the code loads."
            )
        elif n_read == n_code:
            report_missingfiles = (
                "All files that the code loads by name (web addresses left out) were present in "
                "the repository."
            )
        else:
            report_missingfiles = (
                f"All files loaded by name (web addresses left out) in the {n_read:d} of "
                f"{n_code:d} code files we could read were present in the repository."
            )
    else:
        # a file that several scripts of a paper load is one missing file (known by its name alone)
        by_pid_missing: dict[str, set[str]] = {}
        pids_col = col(code_files, "paper_id")
        missing_names_col = col(code_files, "loaded_files_missing_names")
        for pid_v, mn_v in zip(pids_col, missing_names_col, strict=True):
            if mn_v is None or str(mn_v) == "":
                continue
            bucket = by_pid_missing.setdefault(str(pid_v), set())
            for part in str(mn_v).split(", "):
                if part:
                    bucket.add(part.lower())
        n_missing = sum(len(s) for s in by_pid_missing.values())
        k = len(missingfiles_issue)
        report_missingfiles = (
            f"The scripts load files, but {k} script{plural(k)} loaded {n_missing} "
            f"file{plural(n_missing)} that could not be automatically identified in the "
            "same repository as the script (a file you share in another repository is listed here too)."
            # a file may be in a folder that was not listed (#681)
            + (
                ""
                if not_listed["report"] is None
                else " This may be because a repository was listed only in part or not at all (see "
                "Repositories not listed in full above)."
            )
            + " Check whether the following files are available, so that others can run your code:"
        )
        report_table_files_missing = _subtable(
            code_files,
            missing_rows,
            {"file_name": "File name", "loaded_files_missing_names": "Missing Files"},
        )
    # files not in the deposit that code of the paper may download or unpack
    fetched: list[str] = []
    if has("loaded_files_fetched_names"):
        for v in col(code_files, "loaded_files_fetched_names"):
            if v is not None and str(v) != "":
                fetched.extend(x for x in re.split(r",[ \t\r\n\f\v]*", str(v)) if x != "")
    fetched = list(dict.fromkeys(fetched))
    if fetched:
        k = len(fetched)
        fetched_text = (
            f"{k:d} file{plural(k)} the code reads {plural(k, 'is', 'are')} not in the "
            "repository, but the code downloads or unpacks files without naming them (such as "
            "<code>osf_download()</code> or <code>unzip()</code>), so "
            f"{plural(k, 'it', 'they')} may be made by it and {plural(k, 'is', 'are')} not "
            f"counted as missing: {', '.join(fetched[:10])}."
        )
        if not missingfiles_issue:
            report_missingfiles = re.sub(r"^All files", "All other files", report_missingfiles)
        report_missingfiles = f"{report_missingfiles} {fetched_text}"
    # Files the code reads are missing, and the authors deposited raw data in a sequence or
    # expression archive (#660): in 16 papers (13 BES, 3 medRxiv) the missing files were never
    # the archive's own files, and in 11 they included tables a processing pipeline makes from
    # them (OTU, ASV and count tables, alignments, genotype files). File names cannot tell which
    # ones, so the sentence is conditional.
    if missingfiles_issue and isinstance(archive_deposits, pd.DataFrame) and len(archive_deposits):
        paper_ids = col(code_files, "paper_id")
        ids = list(dict.fromkeys(paper_ids[i] for i in missing_rows))
        ad = archive_deposits
        if ids and "paper_id" in ad.columns:
            ad = ad[ad["paper_id"].isin(ids)]
        if len(ad):
            arch = "; ".join(
                f"{a}: {c}"
                for a, c in zip(ad["archive"].tolist(), ad["accession"].tolist(), strict=True)
            )
            standalone = archive_deposits.attrs.get("standalone") is True
            lead = (
                f"This check includes raw data in {arch}."
                if standalone
                else f"The paper deposited raw data in {arch}."
            )
            report_missingfiles = (
                f"{report_missingfiles} {lead} If some of these "
                "files were made from those raw data by a processing pipeline (for example OTU, "
                "ASV or count tables, alignments, or genotype files), deposit them as well, so "
                "the analysis can be rerun without the pipeline."
            )

    ## table of code file links ----
    report_table = _files_table(code_files)

    ## Parsable code ----
    parse_flags = col(code_files, "parse_error")
    parse_issues = sum(1 for v in parse_flags if v is True)
    report_table_parse = None
    if parse_issues == 0:
        report_parse = (
            "All R-type code files (.R, .Rmd, .qmd) could be read in. There were no parsing issues."
        )
    else:
        report_parse = (
            "We encountered parsing issues when trying to read in R-type code files. The "
            f"following errors were found in {parse_issues} code file{plural(parse_issues)} "
            "(for .Rmd, .qmd and notebook files, the line number counts the lines of R code "
            "taken out of the file, not the lines of the file itself):"
        )
        report_table_parse = _subtable(
            code_files,
            [i for i, v in enumerate(parse_flags) if v is True],
            {"file_name": "File name", "parse_error_msg": "Error Message"},
        )

    ## Packages / dependencies ----
    all_packages = code_packages(col(code_files, "packages")) if has("packages") else []
    if not all_packages:
        report_packages = _NO_PACKAGES
    else:
        k = len(all_packages)
        report_packages = (
            f"The code files load {k} distinct package{plural(k)}/librar"
            f"{'y' if k == 1 else 'ies'}: {', '.join(all_packages)}. These are the names found "
            "in the source (no version information is available from static analysis)."
        )

    ## Reproducible environment (version pinning) ----
    # the names stay the file names: a record pasted into a script is reported under its file
    code_text_list = [pair for paper_texts in r_text_by_paper.values() for pair in paper_texts]
    version_pin, pin_locations = _version_pin_scan(
        all_files,
        code_text_list=code_text_list,
        max_file_size=max_file_size,
        max_download_size=max_download_size,
        cache=cache,
        skip_on_api_limit=skip_on_api_limit,
        max_files_per_repo=max_files_per_repo,
    )
    all_files = _splice_locations(all_files, pin_locations)
    report_version_pin, summary_version_pin, report_table_version_pin = version_pin_report(
        version_pin, col(code_files, "language")
    )
    env_pinned = _code_env_pinned(version_pin, col(code_files, "language"))

    # code files whose download failed: not checked (metacheck #667)
    failed_files = _bind(failed_parts)
    if failed_files is not None and len(failed_files) > 0:
        f_repos = col(failed_files, "repo_url")
        f_names = col(failed_files, "file_name")
        seen_failed: set[str] = set()
        keep_failed: list[bool] = []
        for r, nm in zip(f_repos, f_names, strict=True):
            failed_key = f"{'NA' if r is None else r} {'NA' if nm is None else nm}"
            if failed_key in seen_failed:
                keep_failed.append(False)
            else:
                seen_failed.add(failed_key)
                keep_failed.append(True)
        failed_files = failed_files.loc[keep_failed].reset_index(drop=True)

    ## manifest: packages and failed downloads, one file per paper ----
    if manifest is not None:
        merge_manifests(manifest, code_files, paper, all_packages, failed_files)

    failed_text = _download_failed_text(failed_files)
    report = [
        _INTRO,
        *(failed_text["report"] or []),
        *(not_listed["report"] or []),
        scroll_table(report_table, maxrows=5),
        *report_not_checked,
        "#### Code Comments",
        report_comments,
        "#### Missing Files",
        report_missingfiles,
        scroll_table(report_table_files_missing, maxrows=5),
        "#### Absolute Paths",
        report_absolute,
        scroll_table(report_table_absolute, maxrows=5),
        "#### Working Directory (setwd)",
        report_setwd,
        scroll_table(report_table_setwd, maxrows=5),
        "#### Package Installation (install.packages)",
        report_install_packages,
        scroll_table(report_table_install_packages, maxrows=5),
        "#### Libraries / Imports",
        report_library,
        "#### Packages / Dependencies",
        report_packages,
        "#### Reproducible Environment",
        report_version_pin,
        scroll_table(report_table_version_pin, maxrows=10),
        "#### Parsable code",
        report_parse,
        scroll_table(report_table_parse),
    ]

    # traffic_light: green only when something was analysed and nothing was found
    if n_analysed == 0:
        tl = "na"
    elif (
        not missingfiles_issue
        and not comment_issue
        and not absolute_issues
        and not setwd_issues
        and not install_packages_issues
        and not library_issue
        and parse_issues == 0
        and env_pinned
    ):
        tl = "green"
    else:
        tl = "yellow"
    # at least yellow when a repository was listed only in part or not at all: files went
    # unchecked, so neither "no issues" nor "nothing to check" holds (#681)
    if not_listed["summary"] is not None and tl in ("na", "green"):
        tl = "yellow"

    summary = summary_table(
        code_files,
        all_files,
        r_text_by_paper,
        version_pin,
        max_file_size=max_file_size,
        max_download_size=max_download_size,
        cache=cache,
        skip_on_api_limit=skip_on_api_limit,
        max_files_per_repo=max_files_per_repo,
        failed_files=failed_files,
    )

    # the summary names what to fix; missing files, absolute paths and parse
    # errors are listed file by file in the report (and the brief report), the
    # package count is information, and setwd()/install.packages() are named
    # only when found (metacheck 7208868)
    summary_text = "".join(
        f"\n-  {s}"
        for s in (
            summary_code,
            *([failed_text["summary"]] if failed_text["summary"] else []),
            *([not_listed["summary"]] if not_listed["summary"] else []),
            *([summary_not_checked] if summary_not_checked else []),
            summary_comments,
            *([summary_setwd] if setwd_issues else []),
            *([summary_install_packages] if install_packages_issues else []),
            summary_library,
            *summary_version_pin,
        )
    )

    code_files.attrs = {}
    return {
        "table": code_files,
        "summary_table": summary,
        "na_replace": {"code_n": 0},
        "traffic_light": tl,
        "report": report,
        "summary_text": summary_text,
        "version_pin": version_pin,
        # repositories refused for their number of files, for reproducibility_check (#706)
        "count_refused": count_refused,
        # the code files whose download failed (repo_url, file_name, error), which
        # the report names; for the RO-Crate (repo_file_metadata(results = ))
        "download_failed": failed_files,
    }


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _not_checked_table(code_files: pd.DataFrame, all_files: pd.DataFrame) -> pd.DataFrame:
    """The code files not checked, each with the reason (``File``, ``Reason``; metacheck #700).

    Before, such a file was in the table with empty cells, or not at all: a file over a limit,
    one that could not be read or is no code, a JASP file, and code in a language metacheck
    recognises but does not check (Julia, jamovi, NetLogo).
    """
    from metacheck.codecheck.core import _in_others_code_folder, _in_renv_folder

    def shown_path(df: pd.DataFrame) -> list[str | None]:
        names = col(df, "file_name")
        paths = col(df, "file_path") if "file_path" in df.columns else names
        return [
            nm if p is None or str(p) == "" else str(p) for p, nm in zip(paths, names, strict=True)
        ]

    errs = col(code_files, "error")
    langs = col(code_files, "language")
    reasons: list[str | None] = [
        e
        if e is not None
        else (
            "JASP files are listed, not checked: a .jasp file is a binary archive"
            if lg == "JASP"
            else None
        )
        for e, lg in zip(errs, langs, strict=True)
    ]
    others = [
        lang is not None and lang not in LISTED_LANGS and not r and not o
        for lang, r, o in zip(
            col(all_files, "language"),
            _in_renv_folder(all_files),
            _in_others_code_folder(all_files),
            strict=True,
        )
    ]
    other_lang = all_files.loc[others]
    shown = shown_path(code_files)
    files = [f for f, r in zip(shown, reasons, strict=True) if r is not None]
    why = [r for r in reasons if r is not None]
    files += shown_path(other_lang)
    why += [f"{lg} code is recognised, but not checked" for lg in col(other_lang, "language")]
    table = pd.DataFrame(
        {"File": pd.Series(files, dtype="string"), "Reason": pd.Series(why, dtype="string")}
    )
    return table.drop_duplicates().reset_index(drop=True)


def _file_name_languages(df: pd.DataFrame) -> list[str | None]:
    """The code language of each row of a file listing, from its file name.

    :func:`~metacheck.codecheck.code_lang` of the bare name, which is what R does before the
    files are downloaded: a notebook is ``"Python"`` and a Quarto document ``"R"`` until
    :func:`_language_from_copy` reads the language the file declares.
    """
    from metacheck.codecheck.core import code_lang

    return [None if n is None else code_lang(str(n)) for n in col(df, "file_name")]


def _language_from_copy(df: pd.DataFrame) -> pd.DataFrame:
    """The language of each notebook and Quarto document, read from its local copy.

    ``code_lang(file_location)`` for the ``.ipynb`` and ``.qmd`` rows whose copy exists: an R
    notebook is checked as R, and a Julia notebook is not checked (or run) as Python (metacheck
    #480). Without a copy the provisional language of the file name stays.
    """
    import re

    from metacheck.codecheck.core import code_lang

    names = col(df, "file_name")
    locs = col(df, "file_location")
    langs = col(df, "language")
    changed = False
    for i, (name, loc) in enumerate(zip(names, locs, strict=True)):
        if name is None or loc is None or str(loc) == "":
            continue
        if re.search(r"\.(ipynb|qmd)$", str(name), re.IGNORECASE) and os.path.exists(str(loc)):
            langs[i] = code_lang(str(loc))
            changed = True
    if changed:
        df = df.copy()
        df["language"] = pd.Series(langs, index=df.index, dtype="string")
    return df


def code_langs_of(df: pd.DataFrame, i: int) -> Any:
    v = df["language"].iloc[i] if "language" in df.columns else None
    return None if is_missing(v) else v


def _any_name(df: pd.DataFrame, pattern: str) -> bool:
    from metacheck._r.regex import grepl

    names = col(df, "file_name")
    return any(grepl(pattern, names, ignore_case=True)) if names else False


def _bind(parts: list[pd.DataFrame | None]) -> pd.DataFrame | None:
    """``dplyr::bind_rows()`` of the download attributes (``None`` when there are none)."""
    frames = [p for p in parts if isinstance(p, pd.DataFrame)]
    if not frames:
        return None
    from metacheck._r.frames import bind_rows

    return bind_rows(frames)


def _need_download(files: pd.DataFrame) -> list[bool]:
    """Rows without a local copy that have a ``file_url`` or an archive member to fetch."""

    def has_value(values: list[Any]) -> list[bool]:
        return [v is not None and str(v) != "" for v in values]

    has_url = has_value(col(files, "file_url"))
    if "archive_url" in files.columns and "archive_member" in files.columns:
        member = [v is not None for v in col(files, "archive_member")]
        has_archive = [
            a and m for a, m in zip(has_value(col(files, "archive_url")), member, strict=True)
        ]
    else:
        has_archive = [False] * len(files)
    if "file_location" not in files.columns:
        return []
    empty = [v is None or str(v) == "" for v in col(files, "file_location")]
    return [e and (u or a) for e, u, a in zip(empty, has_url, has_archive, strict=True)]


def _set_file_location(
    files: pd.DataFrame, mask: list[bool], dl: pd.DataFrame | None
) -> pd.DataFrame:
    """``files$file_location[mask] <- dl$file_location``."""
    out = files.copy()
    locs = out["file_location"].astype(object).tolist()
    new = [] if dl is None or "file_location" not in dl.columns else dl["file_location"].tolist()
    if not new:
        # R: a zero-length replacement leaves NA in every masked row
        new = [None]
    k = 0
    for i, m in enumerate(mask):
        if m:
            v = new[k % len(new)]
            locs[i] = None if is_missing(v) else v
            k += 1
    out["file_location"] = location_series(locs, out.index, files["file_location"])
    return out


def _splice_locations(all_files: pd.DataFrame, locations: dict[int, Any]) -> pd.DataFrame:
    """Copy the pinning files' resolved locations back into *all_files*.

    *locations* maps row positions to local paths (empty paths are skipped),
    so later per-paper checks download nothing again. R matches the files by
    name, which puts every location of a repeated name (two READMEs) into
    that name's first row (UPSTREAM_ISSUES U89).
    """
    if not locations:
        return all_files
    out = all_files.copy()
    like = out["file_location"] if "file_location" in out.columns else None
    locs = like.astype(object).tolist() if like is not None else [None] * len(out)
    for pos, loc in locations.items():
        if not is_missing(loc) and str(loc) == "":
            continue
        locs[pos] = None if is_missing(loc) else loc
    out["file_location"] = location_series(locs, out.index, like)
    return out


def _subtable(df: pd.DataFrame, rows: list[int], labels: dict[str, str]) -> pd.DataFrame:
    """``df[rows, names(labels)]`` with the columns renamed to *labels*."""
    out = df.iloc[rows][list(labels)].reset_index(drop=True)
    out.columns = list(labels.values())
    return out


def _files_table(code_files: pd.DataFrame) -> pd.DataFrame:
    """The report's table of code files, with links and formatted comment percentages."""
    cols = [c for c in (*_COL_LABELS, "file_url", "file_path") if c in code_files.columns]
    table = code_files.loc[:, cols].drop_duplicates().reset_index(drop=True)
    # A file without a web address (a local folder) is shown by its path in the folder: link()
    # gives NA without an address, which left the column empty, and a path tells apart same-named
    # files (__init__.py in every package).
    names = col(table, "file_name")
    paths = col(table, "file_path") if "file_path" in table.columns else names
    shown = [n if p is None or str(p) == "" else p for p, n in zip(paths, names, strict=True)]
    urls = col(table, "file_url") if "file_url" in table.columns else [None] * len(table)
    linked = link(urls, names)
    table["file_name"] = pd.Series(
        [s if lk is None else lk for lk, s in zip(linked, shown, strict=True)], dtype="string"
    )
    table = table.drop(columns=[c for c in ("file_url", "file_path") if c in table.columns])
    if "percentage_comment" in table.columns:
        table["percentage_comment"] = pd.Series(
            [
                "" if v is None or math.isnan(float(v)) else f"{float(v) * 100:.0f}%"
                for v in col(table, "percentage_comment")
            ],
            dtype="string",
        )
    table.columns = [_COL_LABELS[c] for c in table.columns]
    return table
