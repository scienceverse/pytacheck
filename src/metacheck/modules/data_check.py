"""Data Check (port of ``inst/modules/data_check.R``).

The module's local helpers (file tree, report tabsets, careless responding,
Qualtrics metadata, the issue cells and the spreadsheet inspectors) live in
:mod:`metacheck.modules._data_check`.
"""

from __future__ import annotations

import math
import os
import re
import time
import warnings
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import pandas as pd

from metacheck._r import grepl, plural, r_round
from metacheck._values import as_str, is_true
from metacheck.archives._useless import is_useless_file
from metacheck.archives.download import (
    _budget_free,
    _cap_report,
    _download_failed_text,
    _failed_counts,
    _repo_budget,
    _repo_disk_bytes,
)
from metacheck.archives.zip_peek import _in_download_folder, _unzip_failed_text
from metacheck.codecheck.core import _in_installed_software_rows, _in_renv_folder
from metacheck.module import module
from metacheck.modules import _data_check as h
from metacheck.modules._count_refused import _repos_over_count
from metacheck.report.blocks import _cap_num
from metacheck.report.file_tree import file_tree_block
from metacheck.utils import _lfs_pointer_size, _lfs_pointer_text

_INTRO = (
    "This module classifies repository files and, for tabular data files available "
    "locally, extracts each column's type and summary statistics."
)


def _dv_intro(careless: bool) -> str:
    tail = (
        "spreadsheet formatting, and careless responding"
        if careless
        else "and spreadsheet formatting"
    )
    return (
        "This module runs automated data-quality checks (empty columns, SPSS filter variables, "
        "category casing, stray whitespace, numbers stored as text, problematic and colliding "
        f"column names, mixed text encodings, personal information, {tail}) on the extracted "
        "data files."
    )


_FILE_PROMPT = " ".join(
    [
        "Classify each file into one type:",
        "documentation, materials, output, unknown.",
        "Return one result per numbered input line, echoing its index and the",
        "best single type as `value`. Use 'unknown' when uncertain.",
    ]
)
_FILE_LEVELS = ("documentation", "materials", "output", "unknown")

_CONCEPT_LEVELS = (
    "reaction_time",
    "accuracy",
    "age",
    "gender",
    "race",
    "likert",
    "condition",
    "id",
    "date",
    "timestamp",
    "measure",
    "other",
)
_CONCEPT_PROMPT = " ".join(
    [
        "Each line describes one column of a psychology dataset. Say what the",
        "column MEASURES (its concept), independent of how it is stored. Use",
        "exactly one of:",
        ", ".join(_CONCEPT_LEVELS),
        ".",
        "'likert' = a rating-scale item; 'measure' = a substantive numeric",
        "measurement with no more specific concept; 'other' when unsure.",
        "Return one {index, value} per numbered line, echoing its index.",
    ]
)

#: Data files on disk with the same columns are all read when they are no more than this
_FEW_FILES = 50
_FEW_BYTES = 50 * 1024**2

_CHECK_PHRASE = {
    "Out-of-range values": "with values outside the column's apparent range (likely data-entry errors)",
    "Miscoded missing": "with miscoded missing values",
    "Constant": "with a single constant value",
    "Empty column": "with no observed values (entirely empty)",
    "SPSS filter variable": 'holding an SPSS "Select Cases" filter (analyses may have used only a subset of rows)',
    "Case issues": "with inconsistent category casing",
    "Whitespace": "with leading/trailing whitespace",
    "Numeric as text": "with numeric values stored as text",
    "Problematic column name": "whose name contains file-illegal characters or is excessively long",
    "Colliding column names": "whose names become identical when special characters are removed",
    "Mixed encoding": "with values in a legacy (non-UTF-8) encoding",
    "Needs an R package": "whose values cannot be read without a particular R package",
    "Personal info (values)": "whose values look like personal information",
    "Personal info (column name)": "whose name suggests personal information",
    "Geographic coordinates": "that look like geographic coordinates",
    "Free-text (may hold PII)": "of free text that may contain personal detail",
}

_PII_CHECKS = ("Personal info (values)", "Personal info (column name)", "Free-text (may hold PII)")
_PII_NOTE = (
    "\n\n**About the personal-information flags.** These are pattern "
    "matches, not confirmed disclosures, and they are tuned to over-report "
    "rather than miss something. Expect false positives:\n\n"
    "- **Column names** are matched against identifying words in English "
    "and other European languages (`email`, `telefoonnummer`, "
    "`geboortedatum`, ...). A column called `email` or `surname` flags "
    "whatever it holds, also when it is empty or already anonymised; a word "
    "for a phone number, an IP address or a date of birth flags only when a "
    "value looks like one.\n"
    "- **Values** are matched against the shape of an identifier. An IP "
    "address pattern also matches a version string or a dotted numeric "
    "code; a card-number pattern requires both a real issuer prefix and a "
    "checksum, but a long numeric ID can still coincide.\n"
    "- **Free text** is flagged when a column holds long, mostly-distinct "
    "prose and at least 10% of its values are in the first person — the "
    "shape open-ended answers take — or at least five such answers stand "
    'among short ones like "no", half of them in the first person. Most '
    "such columns contain no names at all.\n\n"
    "A flag means *look at this column*. Where the data is already "
    "de-identified (an `email` or `surname` column reading `Anonymized`), "
    "no action is needed."
)

_ID_COL_RE = r"(?i)(^id$|\bparticipant|\bsubject\b|\brespond|_id$|\bprolific|\bmturk|\bworker)"

_NA_REPLACE = {
    "data_file_n": 0,
    "column_n": 0,
    "empty_col_n": 0,
    "flagged_n": 0,
    "spreadsheet_file_n": 0,
    "spreadsheet_flagged_file_n": 0,
    "key_n": 0,
}


# -----------------------------------------------------------------------------
# small helpers
# -----------------------------------------------------------------------------


def _str_series(values: Sequence[Any], index: Any = None) -> pd.Series:
    return pd.Series(list(values), index=index, dtype="string")


def _lgl(values: Sequence[Any]) -> list[bool]:
    return [bool(v) for v in values]


def _paper_ids(paper: Any) -> list[str]:
    if paper is None:
        return []
    from metacheck.papers.tables import paper_id

    try:
        return list(paper_id(paper))
    except Exception:
        return []


def _pids_all(paper: Any, files: pd.DataFrame | None = None) -> list[Any]:
    """Port of ``.pids_all()``: every paper's id, with the files' ids as fallback."""
    ids: list[Any] = _paper_ids(paper)
    if not ids and files is not None and "paper_id" in files.columns:
        ids = h._unique(h._col(files, "paper_id") or [])
    if not ids:
        ids = [getattr(paper, "paper_id", None)]
    return ids


def _pid(paper: Any, files: pd.DataFrame | None = None) -> Any:
    """Port of ``.pid()``: the first paper id (see :func:`_pids_all`)."""
    return _pids_all(paper, files)[0]


def _set(df: pd.DataFrame, name: str, values: Sequence[Any], dtype: Any = "string") -> None:
    """``df$name <- values`` (in place; keeps the column's position when it exists)."""
    if dtype is object:
        s = pd.Series(list(values), index=df.index, dtype=object)
    else:
        s = pd.Series(list(values), index=df.index, dtype=dtype)
    df[name] = s


def _summarise_by(
    keys: Sequence[Any], values: Sequence[Any], fn: Any
) -> tuple[list[Any], list[Any]]:
    """``summarise(<fn>(values), .by = key)``: groups in first-appearance order."""
    groups: dict[Any, list[Any]] = {}
    for k, v in zip(keys, values, strict=True):
        groups.setdefault(k, []).append(v)
    return list(groups), [fn(v) for v in groups.values()]


def _frame_by(name: str, keys: Sequence[Any], values: Sequence[Any]) -> pd.DataFrame:
    return pd.DataFrame(
        {"paper_id": _str_series(keys), name: pd.Series(list(values), dtype="Int64")}
    )


def _left_join(x: pd.DataFrame, y: pd.DataFrame) -> pd.DataFrame:
    """``dplyr::left_join(x, y, by = "paper_id")`` (``y`` has unique keys here)."""
    y = y.copy()
    y["paper_id"] = y["paper_id"].astype("string")
    out = x.merge(y, on="paper_id", how="left", sort=False)
    return out.reset_index(drop=True)


def _merge_all(x: pd.DataFrame, y: pd.DataFrame) -> pd.DataFrame:
    """Base ``merge(x, y, by = "paper_id", all = TRUE, sort = FALSE)``.

    Matched rows in ``x``'s order, then ``x``-only rows, then ``y``-only rows.
    """
    xk = [None if h._na(v) else v for v in x["paper_id"].tolist()]
    yk = [None if h._na(v) else v for v in y["paper_id"].tolist()]
    ypos: dict[Any, list[int]] = {}
    for j, k in enumerate(yk):
        ypos.setdefault(k, []).append(j)
    pairs: list[tuple[int | None, int | None]] = []
    x_only: list[tuple[int | None, int | None]] = []
    used_y: set[int] = set()
    for i, k in enumerate(xk):
        if k in ypos:
            for j in ypos[k]:
                pairs.append((i, j))
                used_y.add(j)
        else:
            x_only.append((i, None))
    y_only: list[tuple[int | None, int | None]] = [
        (None, j) for j in range(len(yk)) if j not in used_y
    ]
    order = pairs + x_only + y_only
    xrest = [c for c in x.columns if c != "paper_id"]
    yrest = [c for c in y.columns if c != "paper_id"]
    data: dict[str, pd.Series] = {
        "paper_id": _str_series(
            [xk[i] if i is not None else yk[j] for i, j in order]  # type: ignore[index]
        )
    }

    def take(df: pd.DataFrame, col: str, idx: list[int | None]) -> pd.Series:
        s = df[col]
        vals = [s.iloc[i] if i is not None else None for i in idx]
        dtype: Any = s.dtype
        if pd.api.types.is_integer_dtype(dtype) or pd.api.types.is_bool_dtype(dtype):
            dtype = "Int64" if pd.api.types.is_integer_dtype(dtype) else "boolean"
        try:
            return pd.Series(vals, dtype=dtype)
        except (TypeError, ValueError):
            return pd.Series(vals, dtype=object)

    for c in xrest:
        data[c] = take(x, c, [i for i, _ in order])
    for c in yrest:
        data[c] = take(y, c, [j for _, j in order])
    return pd.DataFrame(data)


def _eq_true(x: Any) -> bool:
    """``x == TRUE`` in an ``if ()`` (``TRUE``, ``1``, ``"TRUE"``)."""
    if isinstance(x, str):
        return x == "TRUE"
    try:
        return bool(x == True)  # noqa: E712 - R's `== TRUE` compares values
    except (TypeError, ValueError):
        return False


def _is_numeric_vec(x: Any) -> bool:
    """R ``is.numeric()`` of a data-frame column."""
    from metacheck.datacheck._kinds import NUMERIC, kind

    return kind(x) == NUMERIC


def _sample_values(df: pd.DataFrame, j: int) -> str:
    """``paste(head(as.character(col[!is.na(col)]), 5), collapse = " | ")``.

    Only the first five non-missing cells are written out; as_text_head() takes the
    column-wide decisions (an integer column beyond R's range prints as doubles) from
    the whole column, so the text is the same as writing every cell.
    """
    from metacheck.datacheck._kinds import as_text_head

    col = df.iloc[:, j]
    if h._is_integer64(df, j):
        v = [str(int(x)) for x in col.dropna().iloc[:5].tolist()]
    else:
        v = [s for s in as_text_head(col, 5) if s is not None]
    return "" if not v else " | ".join(v[:5])


# -----------------------------------------------------------------------------
# the module
# -----------------------------------------------------------------------------


@module(
    title="Data Check",
    description="""
        This module classifies the files in a repository into semantic types
        (data, code, documentation, materials, output, unknown) and, for tabular data files, extracts each column's type and summary
        statistics.
    """,
    details="""
        The Data Check module consumes the file list produced by `repo_check` (or
        any files added via `local_path`). Each file is classified with rule-based
        heuristics layered over metacheck's `file_category()` and `file_types`: a
        fixed extension (such as `.sav` or `.R`) wins first, then a README /
        codebook file name, then any other data or code extension (such as `.csv`),
        then a word in the name or folder (such as `Materials/`), then an extension
        crosswalk. For every file classified
        as tabular `data` that is available locally, the module reads the whole file,
        describes each column with `data_col_facets()` and computes summary statistics
        for numeric columns. Every sheet of a spreadsheet that holds a table is read:
        a file with several such sheets has its columns under `source_file =
        "file.xlsx [sheet]"`, and the `sheet` column names the sheet of any
        spreadsheet with several sheets; a sheet of notes or a codebook is treated
        as documentation when the file has another table. A column whose name or
        values point to personal information (coordinates aside) or open answers is
        described and counted, but the table holds no values or statistics of it.
        Following DDI, a column is described by orthogonal facets
        rather than a single type: `representation` (numeric/text/datetime/code/empty — how
        it is stored), `measurement_level` (nominal/ordinal/interval/ratio, "continuous" for interval or ratio, "empty", "constant" and "unknown"),
        `concept` (what it measures: reaction_time/age/gender/likert/id/…), `role`
        (identifier/measure/condition/timestamp/design), `unit`, and a `quality` state
        (ok/empty/constant). Concepts are detected by name+value rules (the demographic
        concepts via `data_check_demographic()`); when `llm_use(TRUE)` the model fills
        concepts and measurement levels the rules left blank. Qualtrics
        survey exports are recognised (`data_check_is_qualtrics()`): their extra
        header rows are stripped so columns type correctly, and the reserved
        response-metadata columns (StartDate, Duration, Finished, ...) are tagged.

        The module's language model steps (file types, column concepts and
        measurement levels, study groups) are blocked for now, whatever `llm_use()`
        or the `llm` argument says: they do not add enough to run them currently
        (#893), so everything described below as done with `llm_use(TRUE)` is done
        by the rules alone.

        The module defaults to **rules-only** when `llm_use(FALSE)`: a column
        whose level the rules cannot tell (a few whole numbers, say, which can be a
        rating, a category code or a count) has `measurement_level` `unknown`. When
        `llm_use(TRUE)`, ambiguous columns and unresolved file types (`unknown`) are
        sent to `llm()` for optional refinement. Data, code, documentation and
        materials files are assigned a study group (`ex1`, `pilot2`, ...), also
        without an LLM, so that multi-study repositories can be recognised (used by
        `psychds_check`); a README or licence for the whole repository has none
        (`NA`), and an output or a file of unknown type may have none.

        Column extraction requires files to be readable from disk. Data files
        that `repo_check` lists on OSF/GitHub/etc. are downloaded first (see
        `download`). A file that was not downloaded (`file_location` is `NA`) is
        classified but not column-extracted; pass `local_path` to point at a
        downloaded copy of the repository.

        For a paper whose repository is on Dryad, this means column extraction
        never happens unless a Dryad API key is set: Dryad requires one to
        download file bytes, even from a fully public dataset (dataset listing
        and metadata do not need one). Without a key, every Dryad file stays
        classified but un-downloaded, column_n is 0, and a warning naming Dryad
        and `?dryad_pat`/`?dryad_auth` is included among the download failures.
        A one-time session message is also shown (see repo_check) the first time
        a Dryad dataset is encountered with no key set.

        Every downloaded text file the authors wrote (code, settings, survey
        definitions such as Qualtrics `.qsf` files, documentation, outputs) is
        searched for keys: API keys, access tokens and private keys, which let
        anyone who downloads the file use a paid service at the authors' cost. Of a
        tabular data file only the column names and first 3 rows of the table as
        read are searched: its values come from participants, but a key the authors
        set for a whole survey (as embedded data in a Qualtrics survey flow) is
        exported in every response. The search
        uses the rules of the secret scanner betterleaks
        (https://github.com/betterleaks/betterleaks, MIT licence) of high and medium
        confidence. A key found turns the traffic light red; the report and the
        `keys` table give its file, line and type, and only its beginning. Other
        files over 25 MB and binary files are not searched. A key is never tested
        with its provider. Every module's result has any whole key replaced by
        "\\[key removed\\]" (see `module_run()`).

        <validation>This module has not been validated. All checks in the data_check module have unknown error rates. Carefully evaluate the output of this module. You can help improve this module by reporting an issue on GitHub.</validation>
    """,
    keywords=["results"],
    requires=["network", "llm"],
    author=["Daniel Lakens <D.Lakens@tue.nl>", "Levi Baruch"],
    params={
        "paper": "a paper object or paperlist object, or NULL to check local\n"
        "files only (see [test_paper()])",
        "local_path": "optional path to a local directory. When provided, all\n"
        "files in it (recursively) are added to the file list alongside any files\n"
        "found via `repo_check`, and give the module local copies to column-extract.",
        "local_only": "if TRUE, skip online repository lookups (see `repo_check`)",
        "download": "what to download from online repositories (OSF/GitHub/Zenodo)\n"
        'into the shared cache: `"data"` (the default), `"all"`, or `FALSE`/`"none"`.',
        "skip_types": "an optional character vector of `data_type`s never to\n"
        'download even under `download = "all"`.',
        "peek_zips": "if TRUE, look inside each `.zip` (via an HTTP range request)\n"
        "and only fetch zips that contain actual data or a codebook. A\n"
        "downloaded zip is also unpacked, and its files are classified and\n"
        "listed as their own rows. On by default. Of 10 or more similar data\n"
        "files, zips, or single compressed files in one folder, 3 are sampled\n"
        "first; when these agree, the others are neither downloaded nor read.\n"
        "Of the data files that are on disk (a local folder, or the files\n"
        "unpacked from a downloaded zip) every one is read, except in a group of\n"
        "more than 50 files, or of more than 50 MB, with the same columns, sheets\n"
        "and a similar size, wherever they lie: the first rows of each are read,\n"
        "and 3 are read in full and described\n"
        "(`options(metacheck.sample_similar = FALSE)` reads every file).",
        "max_file_size": "largest single file to download, in MB (default 100).",
        "max_download_size": "largest total download per repository, in MB (default 500).\n"
        "Time is limited too: downloading one repository may take 15 minutes\n"
        "(`options(metacheck.max_download_time = )`), and reading one paper's data\n"
        "files 15 minutes (`options(metacheck.max_read_time = )`). All\n"
        "repositories of one paper together may take twice the time for one, and\n"
        "the search for keys in the files gets the time that reading the data\n"
        "left, and at least a third of it.",
        "max_files_per_repo": "largest file COUNT a single repository may have\n"
        "before it is refused outright (default 100,000; `Inf` for no cap), before\n"
        "data_check looks at its files one by one (#702).",
        "max_previews_size": "largest total size in memory, in MB, of the tables\n"
        "data_check keeps after reading them (default 1000), for its data-quality\n"
        "checks, the report's data preview and later modules (returned as\n"
        "`previews`). Each file is still read whole and its columns are described\n"
        "from all its rows; a table that would take the kept tables over this size\n"
        "is kept with its first 1000 rows only, and is listed in `previews_partial`.\n"
        "(An .xlsx or .ods sheet too large to read whole is read in blocks of\n"
        "rows, see option `metacheck.xlsx_max_sheet_mb`. A file of 50 MB or more,\n"
        "option `metacheck.memory_guard_mb`, is read in a separate process that\n"
        "is stopped when less memory than option `metacheck.memory_reserve_gb` is\n"
        "left free (by default 10 percent of the memory, of the computer or of a\n"
        "container's limit, at least 2 GB but at most a quarter of it); the file is\n"
        "then named in the report and listed in `memory_stopped`.)\n"
        "Set `Inf` for no limit.",
        "osf_max_requests": "the largest number of requests to the OSF for listing one OSF project,\n"
        "passed to `repo_check()` when this module runs it (default 50; `Inf` for no limit). A\n"
        "project listed only in part is named in a warning before anything is downloaded.",
        "cache": "if `TRUE`, keep downloaded files in a persistent on-disk cache.",
        "skip_on_api_limit": "if `TRUE`, a 429 that carries a confirmed\n"
        "rate-limit-exhausted signal skips that file instead of waiting. Also\n"
        "forwarded to `repo_check` and to the zip-peeking step (`peek_zips`).",
        "manifest": "optional path to write a per-paper file manifest as JSON.",
        "plot_distributions": "if TRUE, draw a distribution plot for each numeric\n"
        "column and embed it in the report.",
        "max_facets": "the most distribution panels to draw in one plot when\n"
        "`plot_distributions = TRUE`.",
        "careless": "if TRUE, respondents of survey data are screened for\n"
        "careless responding (straightlining in a block of rating items, in files\n"
        "with an identifier), and listed in `careless`. FALSE (default): not\n"
        "screened, as it takes long on large files and tells little.",
        "describe_only": "if TRUE, return only what describes the files and\n"
        "their columns (`table`, `structure`, `previews`, `doc_sheets`, ...),\n"
        "without the report, the search for keys and the data validation\n"
        "(findings, spreadsheet formatting, careless responding). Used by\n"
        "`repo_file_metadata()`; FALSE (default) runs the whole module.",
        "model": "the LLM model name (`provider/model`, for example `groq/openai/gpt-oss-20b`) used only when\n`llm_use(TRUE)`; unused while the module's language model steps are blocked",
        "params": "a named list passed to `llm()` (e.g., `list(seed = 123)`),\n"
        "used only when `llm_use(TRUE)`",
        "llm": "whether this check may use the language model (TRUE or FALSE). The default copies the global setting `llm_use()`; give TRUE or FALSE to set it for this check only. A check that this check starts itself gets the same value",
        "concepts": "(pytacheck only) how columns the rules leave without a concept get\n"
        'one: `"classifier"` (the default: a local multilingual classifier, see\n'
        '`metacheck.datacheck.concepts`), `"cascade"` (the classifier, with its least\n'
        'confident columns sent to the LLM under `llm_use(TRUE)`), `"llm"` (metacheck:\n'
        'the LLM under `llm_use(TRUE)`, else none) or `"rules"`. `NULL` reads the\n'
        "`metacheck.concepts` option or `METACHECK_CONCEPTS`.",
    },
)
def data_check(
    paper: Any,
    local_path: str | os.PathLike[str] | None = None,
    local_only: bool = False,
    download: Any = "data",
    skip_types: Sequence[str] | str | None = None,
    peek_zips: bool = True,
    max_file_size: float = 100,
    max_download_size: float = 500,
    max_files_per_repo: float = 100000,
    max_previews_size: float = 1000,
    osf_max_requests: float = 50,
    cache: Any = False,
    skip_on_api_limit: bool = False,
    manifest: str | os.PathLike[str] | None = None,
    plot_distributions: bool = False,
    max_facets: int = h.DV_MAX_FACETS,
    careless: bool = False,
    describe_only: bool = False,
    model: str | None = None,
    params: Mapping[str, Any] | None = None,
    llm: bool | None = None,
    *,
    concepts: str | None = None,
) -> dict[str, Any]:
    """Port of inst/modules/data_check.R::data_check().

    Classifies the files listed by ``repo_check`` (read from the chain, or run
    with *local_path* / *local_only* / *cache*), downloads the ones the checks
    read, describes every column of each local tabular data file and runs the
    data-validation checks (column checks, demographics, Qualtrics metadata,
    careless responding, spreadsheet formatting). ``model=None`` means
    ``llm_model()``, R's default.

    Careless responding needs metacheck's suggested ``careless`` package in R;
    pytacheck ports its ``longstring()``/``irv()``, so the screen always runs
    unless the option ``metacheck.careless`` (the old spelling
    ``pytacheck.careless`` also works) is ``False`` (then, as metacheck
    without ``careless``, the report says the check was skipped). The
    distribution figure (``plot_distributions = TRUE``; ggplot2 in R) is
    drawn with matplotlib when it is installed.

    *concepts* (pytacheck only) picks the tier that fills the concepts the rules
    leave blank; its default, ``"classifier"``, runs a local model where
    metacheck asks the LLM (``"llm"`` is metacheck's behaviour). See
    :mod:`metacheck.datacheck.concepts`.

    Dryad lists a dataset's files without an API key but needs one
    (:func:`~metacheck.dryad_pat` or :func:`~metacheck.dryad_auth`) to download
    their contents, even from a public dataset. Without one, every Dryad file
    stays classified but unread (no columns), and its download failure says
    that a key is missing (``HTTP 401 (Dryad requires an API key ...)``).
    """
    from metacheck.datacheck._files_readers import excel_book_cache
    from metacheck.datacheck._kinds import column_cache

    with column_cache(), excel_book_cache():
        return _data_check_body(
            paper,
            local_path=local_path,
            local_only=local_only,
            download=download,
            skip_types=skip_types,
            peek_zips=peek_zips,
            max_file_size=max_file_size,
            max_download_size=max_download_size,
            max_files_per_repo=max_files_per_repo,
            max_previews_size=max_previews_size,
            osf_max_requests=osf_max_requests,
            cache=cache,
            skip_on_api_limit=skip_on_api_limit,
            manifest=manifest,
            plot_distributions=plot_distributions,
            max_facets=max_facets,
            careless=careless,
            describe_only=describe_only,
            model=model,
            params=params,
            llm=llm,
            concepts=concepts,
        )


def _data_check_body(
    paper: Any,
    local_path: str | os.PathLike[str] | None = None,
    local_only: bool = False,
    download: Any = "data",
    skip_types: Sequence[str] | str | None = None,
    peek_zips: bool = True,
    max_file_size: float = 100,
    max_download_size: float = 500,
    max_files_per_repo: float = 100000,
    max_previews_size: float = 1000,
    osf_max_requests: float = 50,
    cache: Any = False,
    skip_on_api_limit: bool = False,
    manifest: str | os.PathLike[str] | None = None,
    plot_distributions: bool = False,
    max_facets: int = h.DV_MAX_FACETS,
    careless: bool = False,
    describe_only: bool = False,
    model: str | None = None,
    params: Mapping[str, Any] | None = None,
    llm: bool | None = None,
    *,
    concepts: str | None = None,
) -> dict[str, Any]:
    from metacheck.datacheck.concepts import concept_mode
    from metacheck.datacheck.files import _data_llm_classify
    from metacheck.module import get_prev_outputs
    from metacheck.utils import match_arg

    if download is True:
        download = "data"
    elif download is False:
        download = "none"
    else:
        from metacheck._r import as_character

        arg = (
            download
            if isinstance(download, str)
            else (None if download is None else as_character(download))
        )
        if arg is None:
            raise ValueError("'arg' should be one of “data”, “all”, “none”")
        download = match_arg(arg, ["data", "all", "none"])
    params = dict(params or {})
    concept_tier = concept_mode(concepts)
    if model is None:
        from metacheck.llm.core import llm_model

        model = llm_model()

    # -- 1. the file list from repo_check ---------------------------------------
    from metacheck.module import use_setting

    offline_mode = bool(use_setting("offline", False))
    effective_local_only = bool(local_only) or offline_mode
    effective_download = "none" if offline_mode else download

    all_files = get_prev_outputs("repo_check", "table")
    listing_gated = get_prev_outputs("repo_check", "gated_repos")
    tree_naming_issues = get_prev_outputs("repo_check", "naming_issues")
    # Files that do not belong in a repository, which repo_check leaves out of its table;
    # the file tree marks them (junk: remove / keep only on purpose).
    tree_useless = get_prev_outputs("repo_check", "useless_files")
    # OSF projects repo_check listed only in part (`osf_max_requests`); warned about below, before
    # anything is downloaded
    listing_partial = get_prev_outputs("repo_check", "partial_repos")
    if all_files is None:
        from metacheck.module import module_run

        rc_args: dict[str, Any] = {}
        if local_path is not None:
            rc_args["local_path"] = local_path
        mo = module_run(
            paper,
            "repo_check",
            **rc_args,
            local_only=effective_local_only,
            cache=cache,
            osf_max_requests=osf_max_requests,
            skip_on_api_limit=skip_on_api_limit,
            max_file_size=max_file_size,
            max_download_size=max_download_size,
            llm=llm,
        )
        listing_partial = mo.get("partial_repos")
        all_files = mo.table
        if all_files is None:
            all_files = pd.DataFrame(
                {
                    "file_name": _str_series([]),
                    "repo_url": _str_series([]),
                    "file_location": _str_series([]),
                }
            )
        listing_gated = mo.get("gated_repos")
        tree_naming_issues = mo.get("naming_issues")
        tree_useless = mo.get("useless_files")
    all_files = all_files.copy().reset_index(drop=True)
    # Repositories with more files than max_files_per_repo are refused here, before the steps below
    # that take time for every file (#702)
    count_refused = _repos_over_count(all_files, max_files_per_repo)
    if len(count_refused):
        for m in count_refused["message"].tolist():
            _cap_report(m)
        all_files = all_files[~all_files["repo_url"].isin(count_refused["repo_url"])].reset_index(
            drop=True
        )
    if download != "none" and len(all_files) > 0:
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

    # -- 2. classify every file --------------------------------------------------
    if len(all_files) == 0:
        manifest_path = None
        if manifest is not None:
            from metacheck.datacheck.files import _data_check_write_manifest

            empty_files = pd.DataFrame(
                {
                    "file_name": _str_series([]),
                    "file_path": _str_series([]),
                    "repo_url": _str_series([]),
                    "file_url": _str_series([]),
                    "file_size": pd.Series([], dtype="float64"),
                    "data_type": _str_series([]),
                    "data_format": _str_series([]),
                    "file_location": _str_series([]),
                }
            )
            manifest_path = _data_check_write_manifest(
                manifest,
                empty_files,
                [],
                None,
                paper_id=_pids_all(paper, all_files),
                download=download,
                max_file_size=max_file_size,
                max_download_size=max_download_size,
                skip_types=skip_types,
            )
        out: dict[str, Any] = {
            "table": all_files,
            "structure": all_files,
            # yellow when a repository was not listed in full: its data may exist unseen (#681)
            # (and when a repository was refused for its number of files, #702)
            "traffic_light": (
                "na" if not_listed["summary"] is None and not len(count_refused) else "yellow"
            ),
            "summary_text": (
                "We found no files to analyse."
                if not_listed["summary"] is None and not len(count_refused)
                else "".join(
                    f"\n-  {x}"
                    for x in (
                        "We found no files to analyse.",
                        *([not_listed["summary"]] if not_listed["summary"] is not None else []),
                        *count_refused["message"].tolist(),
                    )
                )
            ),
            "gated_repos": listing_gated,
            "partial_repos": listing_partial,
            "count_refused": count_refused,
            "manifest_path": manifest_path,
            "summary_table": pd.DataFrame(
                {
                    "paper_id": _str_series([_pid(paper, all_files)]),
                    "data_file_n": pd.Series([0.0]),
                    "column_n": pd.Series([0.0]),
                }
            ),
        }
        if not_listed["report"] is not None:
            out["report"] = not_listed["report"]
        return out

    state = _classify(
        all_files, paper, model, params, False if offline_mode else _data_llm_classify()
    )
    state["concepts"] = concept_tier
    state["concept_model_used"] = None
    state["max_previews_size"] = max_previews_size
    all_files = state["all_files"]

    # -- 2c. download what the checks read ----------------------------------------
    dl = _download(
        all_files,
        download=effective_download,
        skip_types=skip_types,
        peek_zips=peek_zips,
        max_file_size=max_file_size,
        max_download_size=max_download_size,
        max_files_per_repo=max_files_per_repo,
        cache=cache,
        skip_on_api_limit=skip_on_api_limit,
        count_refused=count_refused,
    )
    all_files = dl["all_files"]
    want = dl["want"]

    # Every table, column and finding below is kept under `source_file`, a name unique
    # within this run: the file name, or its path where several files share a name (a
    # log.csv in every scan folder), so no same-named file is silently dropped (see
    # _data_source_keys()).
    from metacheck.datacheck.files import _data_source_keys

    _set(
        all_files,
        "source_file",
        _data_source_keys(
            h._col(all_files, "file_name") or [],
            h._col(all_files, "file_path"),
            h._col(all_files, "repo_name") or h._col(all_files, "repo_url"),
        ),
    )

    # -- 3./4. select local tabular files, extract columns --------------------------
    ex = _extract(all_files, paper, model, params, state)
    all_files = ex["all_files"]
    columns_df = ex["columns_df"]
    file_previews = ex["previews"]
    previews_partial = ex["previews_partial"]
    memory_stopped = ex["memory_stopped"]
    n_columns = len(columns_df) if columns_df is not None else 0

    # Only the description of the files and their columns (repo_file_metadata()): nothing
    # below changes `columns_df`, `all_files`, the previews or the documentation sheets, so
    # they are returned as they are, without the report, the keys search and the data
    # validation, which read every file again.
    if describe_only:
        return {
            "table": columns_df if columns_df is not None else pd.DataFrame(),
            "structure": all_files,
            "previews": file_previews,
            "previews_partial": previews_partial,
            "outlined_tables": _empty_outlined_tables(),
            "memory_stopped": memory_stopped,
            "gated_repos": listing_gated,
            "partial_repos": listing_partial,
            "count_refused": count_refused,
            "group_no_evidence": state["group_no_evidence"],
            "doc_sheets": ex["doc_sheets"],
            "traffic_light": "na",
            "report": [],
            "summary_text": "Files and columns described only (describe_only = TRUE).",
            "summary_table": pd.DataFrame(
                {
                    "paper_id": _str_series([_pid(paper, all_files)]),
                    "data_file_n": pd.Series([ex["n_extracted"]], dtype="int64"),
                    "column_n": pd.Series([n_columns], dtype="int64"),
                }
            ),
        }

    # -- 5. reporting -----------------------------------------------------------
    data_type = h._col(all_files, "data_type") or []
    counts = dict.fromkeys(_data_check_types(), 0)
    for t in data_type:
        if t in counts:
            counts[t] += 1
    n_files = len(all_files)
    # no files left: every file was an archive that could not be opened (#703)
    summary_files = (
        f"We classified {n_files:d} file{plural(n_files)}: "
        + ", ".join(f"{n:d} {t}" for t, n in counts.items() if n > 0)
        + "."
        if n_files
        else "We found no files to analyse."
    )
    n_tabular_all = ex["n_tabular_all"]
    n_no_local = ex["n_no_local"]
    # the files columns were read from: .RData files and unreadable files were counted too
    # ("extracted 2 columns from 3 of them", metacheck U99); a file with several sheets
    # counts once
    if columns_df is not None and "source_file" in columns_df.columns:
        n_extracted = ex["n_extracted"]
    else:
        n_extracted = ex["n_data_files"] - len(ex["manifest_files"]) - len(ex["non_tabular"])
    summary_data = (
        (
            f"We found {n_tabular_all:d} tabular data file{plural(n_tabular_all)} and extracted "
            f"{n_columns:d} column{plural(n_columns)} from {n_extracted:d} of them."
        )
        if n_files
        else None
    )

    study_grp = h._col(all_files, "group") or [None] * n_files
    doc_role = h._col(all_files, "doc_role") or [None] * n_files
    studies = h._unique([g for g in study_grp if g is not None])
    n_root = sum(1 for g, r in zip(study_grp, doc_role, strict=True) if g is None and r == "readme")
    ref_by = all_files["referenced_by"].tolist() if "referenced_by" in all_files else []
    n_reused = sum(1 for r in ref_by if isinstance(r, list | tuple) and len(r) > 0)
    summary_studies: list[str] = []
    if studies:
        from metacheck._r import r_sorted

        root_txt = (
            f", plus {n_root:d} collection-level file{plural(n_root)} (README/ro-crate metadata)"
            if n_root > 0
            else ""
        )
        reused_txt = (
            f", and {n_reused:d} file{plural(n_reused)} reused across studies "
            "(referenced, not duplicated)"
            if n_reused > 0
            else ""
        )
        summary_studies = [
            f"We grouped the files into {len(studies):d} study group{plural(len(studies))} "
            f"({', '.join(r_sorted(studies))}){root_txt}{reused_txt}."
        ]
    unresolved = state["group_unresolved"]
    summary_ungrouped = (
        [
            f"The study-group step did not get an answer for {len(unresolved):d} "
            f"file{plural(len(unresolved))} (the model request failed); "
            f"{'it was' if len(unresolved) == 1 else 'they were'} grouped by the fallback "
            "rules instead."
        ]
        if unresolved
        else []
    )
    gated_repos = dl["gated_repos"]
    gate_msgs = (
        list(h._col(gated_repos, "message") or []) if isinstance(gated_repos, pd.DataFrame) else []
    )
    summary_omitted = ["\n\n".join(h._dquote_free(m) for m in gate_msgs)] if gate_msgs else []
    # Data files / archives taken to be like a sampled one (#864, see 2c)
    from metacheck.archives.zip_peek import _is_readable_archive

    sim_col = h._col(all_files, "similar_to") or [None] * n_files
    arch_vec = _is_readable_archive(h._col(all_files, "file_name") or [None] * n_files)
    on_disk: list[bool] = ex["alike_on_disk"]
    alike = [
        (i, sim_col[i])
        for i in range(n_files)
        if sim_col[i] is not None and data_type[i] == "data" and not arch_vec[i]
    ]
    n_similar = sum(not on_disk[i] for i, _ in alike)
    n_similar_groups = len({like for i, like in alike if not on_disk[i]})
    n_alike_disk = len(alike) - n_similar
    n_alike_disk_groups = len({like for i, like in alike if on_disk[i]})
    n_zip_similar = dl["n_zip_similar"]
    n_zip_similar_groups = dl["n_zip_similar_groups"]
    n_gz_similar = dl["n_gz_similar"]
    n_gz_similar_groups = dl["n_gz_similar_groups"]
    summary_similar: list[str] = []
    if n_similar > 0:
        summary_similar.append(
            f"{n_similar:d} data file{plural(n_similar)} "
            f"{'was' if n_similar == 1 else 'were'} not read. "
            f"{'It belongs' if n_similar == 1 else 'They belong'} to "
            f"{'a group' if n_similar_groups == 1 else f'{n_similar_groups:d} groups'} "
            "of many data files of the same kind and similar size in one folder; we read "
            "3 of each group, and as these had the same columns, we took the others to "
            "have the same."
        )
    if n_alike_disk > 0:
        summary_similar.append(
            f"{n_alike_disk:d} data file{plural(n_alike_disk)} "
            f"{'was' if n_alike_disk == 1 else 'were'} not read in full. "
            f"{'It belongs' if n_alike_disk == 1 else 'They belong'} to "
            f"{'a group' if n_alike_disk_groups == 1 else f'{n_alike_disk_groups:d} groups'} "
            "of many data files of the same kind and similar size with the same columns; we "
            "read 3 of each group in full."
        )
    if n_zip_similar > 0:
        summary_similar.append(
            f"{n_zip_similar:d} ZIP file{plural(n_zip_similar)} "
            f"{'was' if n_zip_similar == 1 else 'were'} not downloaded. "
            f"{'It belongs' if n_zip_similar == 1 else 'They belong'} to "
            f"{'a group' if n_zip_similar_groups == 1 else f'{n_zip_similar_groups:d} groups'} "
            "of many ZIP files of the same kind and similar size in one folder; we "
            "downloaded 3 of each group, and as these held the same (tables with the same "
            "columns, other files of the same kind), we took the others to hold the same."
        )
    if n_gz_similar > 0:
        summary_similar.append(
            f"{n_gz_similar:d} compressed file{plural(n_gz_similar)} (.gz, .bz2 or .xz) "
            f"{'was' if n_gz_similar == 1 else 'were'} not downloaded. "
            f"{'It belongs' if n_gz_similar == 1 else 'They belong'} to "
            f"{'a group' if n_gz_similar_groups == 1 else f'{n_gz_similar_groups:d} groups'} "
            "of many compressed files of the same kind and similar size in one folder; we "
            "downloaded and unpacked 3 of each group, and as these held the same (a table "
            "with the same columns, or another file of the same kind), we took the others "
            "to hold the same."
        )
    summary_nolocal = []
    if n_no_local > 0:
        tail = (
            "This can happen for private repositories or failed downloads; you can also pass "
            "`local_path` to point at a local copy."
            if download != "none"
            else 'Set `download = "data"`, or pass `local_path` to point at a local copy, '
            "to analyse them."
        )
        summary_nolocal = [
            f"{n_no_local:d} tabular data file{plural(n_no_local)} could not be read because "
            f"{'it was' if n_no_local == 1 else 'they were'} not downloaded. {tail}"
        ]
    workspace = h._unique(ex["workspace_files"])
    summary_workspace = []
    if workspace:
        n_ws = len(workspace)
        summary_workspace = [
            f"{n_ws:d} R workspace file{plural(n_ws)} (`.RData`/`.rda`/`.rds`) contain"
            f"{'s' if n_ws == 1 else ''} no reusable tabular data — only fitted models or "
            "saved session objects. Opening such files usually needs R, and often the packages "
            "that made the objects. Share the underlying data as CSV (or a documented "
            "`.sav`/`.dta`) with a codebook so it can be reused without R: "
            f"{', '.join(h._dquote_free(w) for w in workspace)}."
        ]
    non_tab: dict[str, Any] = ex["non_tabular"]
    summary_nontabular = []
    if non_tab:
        n_nt = len(non_tab)
        summary_nontabular = [
            f"{n_nt:d} file{plural(n_nt)} read as a table but {'is' if n_nt == 1 else 'are'} "
            "not a usable rectangular dataset ("
            + "; ".join(f"{k}: {h._dquote_free(v)}" for k, v in non_tab.items())
            + "). No columns were extracted. Share the "
            "underlying data as a plain rectangular table (one header row, one column per "
            "variable) with a codebook: " + ", ".join(non_tab) + "."
        ]
    trial = h._unique(ex["trial_level_files"])
    summary_trial = []
    if trial:
        n_tl = len(trial)
        # a trial-level file that is not read as a table is said to be unchecked
        n_unread = len(
            h._unique(
                [
                    nm
                    for nm, t, tb in zip(
                        h._col(all_files, "file_name") or [],
                        ex["is_trial"],
                        ex["is_tab"],
                        strict=False,
                    )
                    if t and not tb
                ]
            )
        )
        summary_trial = [
            f"{n_tl:d} trial-level data file{plural(n_tl)} (E-Prime / Inquisit / jsPsych / "
            f"Behaverse) {'was' if n_tl == 1 else 'were'} recognised. These are "
            "per-participant records of a behavioural task; they are checked like other "
            "data files when we can read them as a table."
            + (
                f" {n_unread:d} of them {'is' if n_unread == 1 else 'are'} in a format we "
                f"cannot read as a table, so {'it was' if n_unread == 1 else 'they were'} "
                "not checked."
                if n_unread > 0
                else ""
            )
        ]

    report: list[Any] = [_INTRO]
    # files whose download failed: the checks below did not see them (metacheck #667)
    failed_text = _download_failed_text(dl["failed_files"])
    report.extend(failed_text["report"] or [])
    report.extend(not_listed["report"] or [])
    unpack_text = _unzip_failed_text(dl["unpack_failed"])
    lfs_report, lfs_summary = ex["lfs_text"]
    report.extend(unpack_text["report"] or [])
    report.extend(lfs_report or [])
    tree_block = file_tree_block(all_files, tree_naming_issues, tree_useless)
    if tree_block is not None:
        report.extend(tree_block)
    if file_previews:
        report.append("#### Data Files")
        report.extend(h.data_file_tabset(file_previews, previews_partial=previews_partial) or [])
        if len(previews_partial) > 0:
            n_part = len(previews_partial)
            report.append(
                f"{n_part:d} table{plural(n_part)} could not be kept whole in memory, where all "
                f"kept tables together may take {_cap_num(max_previews_size)} MB "
                f"(`max_previews_size`): {', '.join(previews_partial['source_file'].tolist())}. "
                "The columns are described from all rows, but the data-quality checks below, "
                "and later modules, saw only the first 1000 rows of "
                f"{'this table' if n_part == 1 else 'these tables'}."
            )
    time_stopped = ex["time_stopped"]
    if time_stopped:
        n_late = len(time_stopped)
        report.append(
            f"{n_late:d} data file{plural(n_late, ' was', 's were')} not read, because the "
            f"{_cap_num(r_round(ex['read_limit'] / 60.0, 1))} minutes for reading the data "
            "files of one paper were used up: the columns and the data-quality checks below "
            "describe the files read before that. Raise `options(metacheck.max_read_time = )` "
            "to read more."
        )
    if len(memory_stopped) > 0:
        n_stop = len(memory_stopped)
        it_them = "it" if n_stop == 1 else "them"
        report.append(
            f"{n_stop:d} file{plural(n_stop)} could not be checked, because reading {it_them} "
            f"was stopped before the computer ran out of memory. Check {it_them} on a computer "
            "with more memory, or share the data in smaller files (an old .xls file is read "
            "whole; the sheets of an .xlsx or .ods file are read in blocks of rows)."
        )
        for sf, reason in zip(
            memory_stopped["source_file"].tolist(),
            memory_stopped["reason"].tolist(),
            strict=True,
        ):
            report.append(f"- {sf}: {reason}")
    if n_columns > 0:
        assert columns_df is not None
        report.extend(_descriptives_report(columns_df))
    # (no sentence while the LLM classifications are blocked, see
    # _data_llm_classify(), #893)
    if _data_llm_classify():
        n_groups = len({g for g in study_grp if g is not None})
        model_used = state["llm_model_used"]
        who = f"LLM model '{model_used}' " if model_used is not None else "LLM "
        report.append(
            f"{who}reviewed ambiguous cases ({state['llm_file_updates']:d} "
            f"file{plural(state['llm_file_updates'])}, {ex['llm_col_updates']:d} "
            f"column{plural(ex['llm_col_updates'])}) and assigned study groups "
            f"({n_groups:d} study group{plural(n_groups)} detected)."
        )
        # items the model gave no usable answer for, also when asked again (#673)
        n_un_cols = len(ex["llm_col_unanswered"])
        n_un_files = len(state["llm_file_unanswered"])
        if n_un_cols + n_un_files > 0:
            what = " and ".join(
                p
                for p in (
                    f"{n_un_cols:d} column{plural(n_un_cols)}" if n_un_cols else None,
                    f"{n_un_files:d} file{plural(n_un_files)}" if n_un_files else None,
                )
                if p is not None
            )
            report[-1] += (
                f" The model gave no usable answer for {what}, also when asked again in "
                "smaller batches; the rules alone classified "
                f"{'it' if n_un_cols + n_un_files == 1 else 'them'}."
            )
    if state["concept_model_used"] is not None:
        n_clf = ex["concept_col_updates"]
        report.append(
            f"The local concept classifier ('{state['concept_model_used']}') assigned concepts "
            f"to {n_clf:d} column{plural(n_clf)} the rules left open."
        )

    # -- 5c. keys in the files (metacheck #607) ----------------------------------------
    key_found, key_block, summary_keys, n_late = _keys_in_files(
        all_files, file_previews, cache, ex["key_time"]
    )
    if n_late:
        report.append(
            f"{n_late} file{plural(n_late, ' was', 's were')} not searched for keys (such as API "
            "keys), because the time for it was used up; the smallest files were searched first. "
            "Raise `options(metacheck.max_read_time = )` to search more."
        )
    report[1:1] = key_block

    # -- 6. traffic light + summary table ------------------------------------------
    tl = "na" if n_tabular_all == 0 else "yellow" if n_no_local > 0 else "green"
    # a key in the files is worse than anything about the data
    if len(key_found) > 0:
        tl = "red"
    summary_table = _summary_table(all_files, columns_df, n_columns, ex, paper)
    summary_table["key_n"] = _key_counts(key_found, summary_table["paper_id"].tolist())
    # files whose download failed, per paper (metacheck #667)
    summary_table["files_failed"] = pd.Series(
        _failed_counts(dl["failed_files"], summary_table["paper_id"].tolist()), dtype="int64"
    )
    # columns and files the model gave no usable answer for, per paper (#673); NA when the
    # model was not used, so a run without it does not read as one without failures
    for col, pids in (
        ("llm_cols_unanswered", ex["llm_col_unanswered"]),
        ("llm_files_unanswered", state["llm_file_unanswered"]),
    ):
        summary_table[col] = _count_by_paper(pids, summary_table["paper_id"].tolist())
    parts = [
        *([failed_text["summary"]] if failed_text["summary"] else []),
        *([not_listed["summary"]] if not_listed["summary"] else []),
        *([unpack_text["summary"]] if unpack_text["summary"] else []),
        *([lfs_summary] if lfs_summary else []),
        *summary_keys,
        summary_files,
        *([summary_data] if summary_data is not None else []),
        *summary_similar,
        *summary_studies,
        *summary_ungrouped,
        *summary_nolocal,
        *summary_omitted,
        *summary_workspace,
        *summary_nontabular,
        *summary_trial,
    ]
    summary_text = "".join(f"\n-  {p}" for p in parts)

    # -- 6b. manifest --------------------------------------------------------------
    manifest_path = None
    if manifest is not None:
        from metacheck.datacheck.files import _data_check_write_manifest

        manifest_path = _data_check_write_manifest(
            manifest,
            all_files,
            want,
            gated_repos,
            paper_id=_pid(paper, all_files),
            download=download,
            max_file_size=max_file_size,
            max_download_size=max_download_size,
            skip_types=skip_types,
            oversize=dl["oversize_files"],
            failed=dl["failed_files"],
            zip_peek=dl["zip_peek_reason"],
            model=model,
            concept_model=state["concept_model_used"],
        )

    # == DATA VALIDATION ===========================================================
    dv = _validate(
        previews=file_previews,
        scale_blocks=ex["scale_blocks"],
        structure_df=all_files,
        columns_df=columns_df,
        plot_distributions=plot_distributions,
        max_facets=max_facets,
        careless=careless,
        rds_workspace_files=ex["rds_workspace_files"],
        r_object_files=ex["r_object_files"],
        n_tabular_all=n_tabular_all,
        n_sampled_out=n_similar + n_zip_similar + n_gz_similar,
        n_alike_disk=n_alike_disk,
        paper_ids=_summary_paper_ids(summary_table),
    )
    rank = {"na": 0, "green": 1, "yellow": 2, "red": 3}
    both = [t for t in (tl, dv["traffic_light"]) if t in rank]
    final_tl = max(both, key=lambda t: rank[t]) if both else "na"
    # at least yellow when a repository was listed only in part or not at all: files went
    # unchecked, so neither "no issues" nor "nothing to check" holds (#681); also when an archive,
    # or files in one, could not be unpacked (#703), or a file is a Git LFS pointer (#700)
    if (
        not_listed["summary"] is not None
        or unpack_text["summary"] is not None
        or lfs_summary is not None
    ) and final_tl in ("na", "green"):
        final_tl = "yellow"

    dv_summary = dv["summary_table"]
    dv_summary = dv_summary.loc[:, [c for c in dv_summary.columns if c != "column_n"]]
    res_out: dict[str, Any] = {
        "table": columns_df if columns_df is not None else pd.DataFrame(),
    }
    if file_previews:
        # files whose download failed and those left out as too large, for RO-Crate
        # (present in the main return, omitted in empty() when there are no previews)
        res_out["download_failed"] = dl["failed_files"]
        res_out["download_oversize"] = dl["oversize_files"]
    res_fields: dict[str, Any] = {
        "findings": dv["findings"],
        # the early return (no readable table) has neither, as in metacheck's empty()
        **{k: dv[k] for k in ("careless", "demographics") if k in dv},
        "qualtrics": dv["qualtrics"],
        "structure": all_files,
        "previews": file_previews,
        # tables kept with their first rows only (max_previews_size, #733)
        "previews_partial": previews_partial,
        # tables described only in outline (metacheck.data_max_cols, #908)
        "outlined_tables": _empty_outlined_tables(),
        # files whose reading was stopped before the computer ran out of memory
        "memory_stopped": memory_stopped,
        "gated_repos": listing_gated,
        "partial_repos": listing_partial,
        # repos refused for their number of files (max_files_per_repo), whose rows `structure`
        # no longer has: the later checks name them (#706)
        "count_refused": count_refused,
        "manifest_path": manifest_path,
        "group_no_evidence": state["group_no_evidence"],
        "summary_table": _merge_all(summary_table, dv_summary),
        "na_replace": dict(_NA_REPLACE),
        "traffic_light": final_tl,
        "report": report + dv["report"],
        "summary_text": f"{summary_text} {dv['summary_text']}",
        # one row per key found in the repository's files: file, line, type and
        # only the beginning of the key
        "keys": key_found,
        # sheets of notes or a codebook beside the data in a spreadsheet, which codebook_check
        # reads (#651)
        "doc_sheets": ex["doc_sheets"],
    }
    res_out.update(res_fields)
    return res_out


def _empty_outlined_tables() -> pd.DataFrame:
    """Empty ``outlined_tables`` frame matching R's 0.6.1.35 schema (#908)."""
    return pd.DataFrame(
        {
            "paper_id": pd.Series([], dtype="string"),
            "source_file": pd.Series([], dtype="string"),
            "n_rows": pd.Series([], dtype="int64"),
            "n_cols": pd.Series([], dtype="int64"),
            "found_cols": pd.Series([], dtype="int64"),
            "described_cols": pd.Series([], dtype="int64"),
            "column_types": pd.Series([], dtype="string"),
            "column_names": pd.Series([], dtype=object),
        }
    )


def _count_by_paper(pids: Sequence[Any], paper_ids: list[Any]) -> pd.Series:
    """Items per paper (``count_by_paper()``), ``NA`` for every paper when the model was not used."""
    from metacheck.datacheck.files import _data_llm_classify

    if not _data_llm_classify():
        return pd.Series([pd.NA] * len(paper_ids), dtype="Int64")
    if len(paper_ids) == 1:
        return pd.Series([len(pids)], dtype="Int64")
    return pd.Series([sum(1 for p in pids if p == i) for i in paper_ids], dtype="Int64")


def _keys_in_files(
    all_files: pd.DataFrame,
    previews: Mapping[str, pd.DataFrame],
    cache: Any,
    time_limit: float = math.inf,
) -> tuple[pd.DataFrame, list[Any], list[str], int]:
    """Section 5c: the keys in the files, the report block about them, the summary sentence and
    how many files were not searched because *time_limit* was used up.

    The files on disk of the kinds in which authors keep keys are searched, for at most
    *time_limit* seconds, for a key (an API key, an access token, a private key):
    anyone who downloads it can use the service at the authors' cost. code_check's downloads are searched too, as they are kept in the same
    place. The report shows only the beginning of a key, and ``module_run()``
    removes any whole key from every module's result. Of a tabular data file,
    only the column names and first rows of the table as read are searched: a
    key the authors set for a whole survey is in every response, a key a
    participant typed is not looked for.
    """
    from metacheck.keys import _KEY_MAX_BYTES as max_bytes
    from metacheck.keys import KeySeen, _key_scan_repo_files, _key_scan_tables
    from metacheck.report import scroll_table

    seen = KeySeen()
    found, not_searched = _key_scan_repo_files(
        all_files, cache=cache, seen=seen, time_limit=time_limit
    )
    late = not_searched["reason"] == "no time"
    n_late = int(late.sum())
    not_searched = not_searched[~late]
    found = found.assign(row=pd.Series([pd.NA] * len(found), dtype="Int64"))
    tab = _key_scan_tables(previews, seen=seen)
    if len(tab) > 0:
        src = h._col(all_files, "source_file") or h._col(all_files, "file_name") or []
        pid_col = h._col(all_files, "paper_id")
        url_col = h._col(all_files, "repo_url")
        at = []
        for t in tab["table"].tolist():
            base = re.sub(r" \[[^\]]*\]$", "", t)
            at.append(src.index(base) if base in src else None)
        added = pd.DataFrame(
            {
                "paper_id": _str_series(
                    [pid_col[i] if pid_col and i is not None else None for i in at]
                ),
                "repo_url": _str_series(
                    [url_col[i] if url_col and i is not None else None for i in at]
                ),
                "file": tab["table"],
                "line": pd.Series([pd.NA] * len(tab), dtype="Int64"),
                "key": tab["key"],
                "rule": tab["rule"],
                "shown": tab["shown"],
                "row": tab["row"],
            }
        )
        found = pd.concat([found, added], ignore_index=True) if len(found) else added
    n_key = len(found)
    if n_key == 0:
        return found, [], [], n_late
    # n_key counts places; a key repeated in a file or in several files (a survey's
    # key in every response) is one key
    n_keys = found["key"].nunique()
    n_key_files = len(
        {(_nz(u), _nz(f)) for u, f in zip(found["repo_url"], found["file"], strict=True)}
    )
    summary = (
        f"**We found {n_keys:d} key{plural(n_keys)}** (such as an API key or an access token) in "
        f"{n_key_files:d} file{plural(n_key_files)}. Anyone who downloads "
        f"{'this file' if n_key_files == 1 else 'these files'} can use the service at the "
        "authors' cost."
    )
    # one row per key and file, with the lines it is on
    groups: dict[tuple[Any, Any, Any], list[int]] = {}
    for i, (kk, u, f) in enumerate(
        zip(found["key"], found["repo_url"], found["file"], strict=True)
    ):
        groups.setdefault((int(kk), _nz(u) or "", f), []).append(i)
    rows = []
    from metacheck._r.base import r_sort_key

    # the order of R's split() levels: the key varies fastest, the file slowest
    for (kk, _u, f), idx in sorted(
        groups.items(), key=lambda kv: (r_sort_key(kv[0][2]), r_sort_key(kv[0][1]), kv[0][0])
    ):
        g = found.iloc[idx]
        lines = [v for v in g["line"].tolist() if not h._na(v)]
        if not lines:
            # a data table's rows (0: its column names)
            where = [
                "column names" if r == 0 else f"row {r}"
                for r in sorted({int(r) for r in g["row"].tolist() if not h._na(r)})
            ]
        else:
            where = [f"line {n}" for n in sorted({int(v) for v in lines})]
        rows.append(
            {
                "File": f,
                "Where": ", ".join(where[:5]) + (", ..." if len(where) > 5 else ""),
                "Key": kk,
                "Type of key": g["rule"].iloc[0],
                "Beginning": g["shown"].iloc[0],
            }
        )
    tbl = pd.DataFrame(rows)
    tbl = _order_by_key_and_file(tbl)
    n_skip = len(not_searched)
    block: list[Any] = [
        "#### Keys in the repository",
        summary,
        scroll_table(tbl),
        "Revoke each key with its provider and make a new one, then remove it from the files. "
        "Deleting the file or the line does not remove the key: GitHub keeps every earlier "
        "version of a repository, and the OSF keeps earlier versions of a file. "
        "Metacheck shows only the beginning of each key, and does not test whether it still works.",
    ]
    if n_skip:
        block.append(
            f"{n_skip:d} file{plural(n_skip)} over {round(max_bytes / 1024**2):d} MB "
            f"{plural(n_skip, 'was', 'were')} not searched for keys."
        )
    return found, block, [summary], n_late


def _nz(v: Any) -> Any:
    return None if h._na(v) else v


def _order_by_key_and_file(tbl: pd.DataFrame) -> pd.DataFrame:
    """``tbl[order(tbl$Key, tbl$File), ]`` (stable; text in R's collation)."""
    from metacheck._r.base import r_sort_key

    order = sorted(
        range(len(tbl)), key=lambda i: (tbl["Key"].iloc[i], r_sort_key(tbl["File"].iloc[i]))
    )
    return tbl.iloc[order].reset_index(drop=True)


def _key_counts(found: pd.DataFrame, paper_ids: Sequence[Any]) -> pd.Series:
    """``key_n``: the distinct keys per paper (a key in several places counts once).

    One paper whose id is unknown (local files only) has all the keys found.
    """
    if len(paper_ids) == 1:
        return pd.Series([found["key"].nunique()], dtype="Int64")
    pairs: dict[Any, set[int]] = {}
    for p, k in zip(found["paper_id"].tolist(), found["key"].tolist(), strict=True):
        if not h._na(p):
            pairs.setdefault(p, set()).add(int(k))
    return pd.Series(
        [len(pairs.get(None if h._na(p) else p, ())) for p in paper_ids], dtype="Int64"
    )


def _summary_paper_ids(summary_table: pd.DataFrame) -> list[Any]:
    """The ``paper_id`` column of the file-level summary table."""
    return list(h._col(summary_table, "paper_id") or [])


def _data_check_types() -> tuple[str, ...]:
    from metacheck.datacheck.files import _DATA_CHECK_TYPES

    return tuple(_DATA_CHECK_TYPES)


# -----------------------------------------------------------------------------
# 2. classification and study groups
# -----------------------------------------------------------------------------


def _classify(
    all_files: pd.DataFrame, paper: Any, model: Any, params: dict[str, Any], use_llm: bool
) -> dict[str, Any]:
    from metacheck.archives.zip_peek import _is_zip
    from metacheck.datacheck.files import (
        _data_doc_role,
        _data_group_from_path,
        _llm_classify_batched,
        data_classify_files,
        data_format,
        data_group_llm,
    )

    n = len(all_files)
    names = h._col(all_files, "file_name") or [None] * n
    paths = h._col(all_files, "file_path")
    rc_type = h._col(all_files, "data_type")
    data_type = list(data_classify_files(names, paths, group=h._col(all_files, "repo_url")))
    # A zip repo_check did not open because a sample of its group was
    # (similar_to, #864) keeps the type repo_check gave it, that of the
    # sample's files; by its name alone it is "unknown".
    sim_col = h._col(all_files, "similar_to") or [None] * n
    is_zip_vec = _is_zip(names)
    sim_zip = [s is not None and z for s, z in zip(sim_col, is_zip_vec, strict=True)]
    if any(sim_zip) and rc_type is not None:
        for i in range(n):
            if sim_zip[i] and rc_type[i] is not None:
                data_type[i] = rc_type[i]
    # A file in a folder of installed software (node_modules, site-packages, renv/library) is the
    # software's own, also when it reads as data or documentation (a package's package.json, README
    # or test .csv): materials, which are not downloaded (#920).
    data_type = [
        "materials" if sw else t
        for t, sw in zip(data_type, _in_installed_software_rows(all_files), strict=True)
    ]
    _set(all_files, "data_type", data_type)
    doc_role = list(_data_doc_role(names, data_type))
    _set(all_files, "doc_role", doc_role)
    ext = [h._file_ext(nm) for nm in names]
    fmt = data_format(ext)
    _set(
        all_files,
        "data_format",
        [
            None if sz else (f if t == "data" else None)
            for t, f, sz in zip(data_type, fmt, sim_zip, strict=True)
        ],
    )
    _set(all_files, "group", [None] * n)
    _set(all_files, "referenced_by", [None] * n, dtype=object)

    llm_file_updates = 0
    llm_model_used: str | None = None
    # files the model gave no usable answer for, also when asked again (#673): the paper
    # each belongs to, for the report and summary_table
    llm_file_unanswered: list[Any] = []
    if use_llm:
        amb = [i for i, t in enumerate(data_type) if t == "unknown"]
        if amb:
            texts = []
            for i in amb:
                fname = names[i]
                e = h._file_ext(fname)
                texts.append(
                    f"file_name: {h._dquote_free(fname)}\nextension: "
                    f"{'NA' if e is None else (e if e != '' else 'none')}"
                )
            pred = _llm_classify_batched(
                texts,
                _FILE_PROMPT,
                value_desc="Best single semantic file type",
                valid=_FILE_LEVELS,
                model=model,
                params=params,
                phase="Classifying file types",
            )
            llm_model_used = pred.attrs.get("llm_model")
            f_pid = h._col(all_files, "paper_id") or [None] * n
            llm_file_unanswered = [f_pid[amb[k - 1]] for k in pred.attrs.get("llm_unanswered", [])]
            vals = [None if h._na(v) else v for v in pred.tolist()]
            ok = [v is not None for v in vals]
            if any(ok):
                for i, v in zip(amb, vals, strict=True):
                    if v is not None:
                        data_type[i] = v
                _set(all_files, "data_type", data_type)
                llm_file_updates = sum(ok)

    # 2b. study groups: the collection-level readme / licence gets none
    # Without a file_path column R's path vector is zero-length, so indexing it by the readme and
    # licence rows gives NA for each: the path names no study, and those rows are root (#702).
    pfg: list[str | None] = (
        [None] * n
        if paths is None
        else [nm if (p is None or p == "") else p for p, nm in zip(paths, names, strict=True)]
    )
    # (the path is read only for the readme and licence rows: for every file it took 14 minutes in
    # a repository of 369,548 files, #702)
    is_root = [r is not None and r in ("readme", "license") for r in doc_role]
    at = [i for i, r in enumerate(is_root) if r]
    from_path = _data_group_from_path([pfg[i] for i in at])
    study_rx = grepl(
        "study[-_]?[0-9]|/ex[0-9]|/pilot[0-9]",
        [None if pfg[i] is None else str(pfg[i]).lower() for i in at],
    )
    for i, fp, st in zip(at, from_path, study_rx, strict=True):
        is_root[i] = fp is None and not bool(st)
    sel = [i for i, r in enumerate(is_root) if not r]
    grp = data_group_llm(
        all_files.iloc[sel].reset_index(drop=True), model=model, params=params, paper=paper
    )
    group_no_evidence = False
    group_unresolved: list[Any] = []
    roster_check = None
    if grp is not None:
        group = [None] * n
        ref_by: list[Any] = [None] * n
        group_by_repo = [False] * n
        g_vals = [None if h._na(v) else v for v in grp["group"].tolist()]
        r_vals = grp["referenced_by"].tolist()
        br_vals = (
            [is_true(v) for v in grp["by_repo"].tolist()]
            if "by_repo" in grp.columns
            else [False] * len(sel)
        )
        for k, i in enumerate(sel):
            group[i] = g_vals[k]
            ref_by[i] = r_vals[k]
            group_by_repo[i] = br_vals[k]
        _set(all_files, "group", group)
        _set(all_files, "referenced_by", ref_by, dtype=object)
        _set(all_files, "group_by_repo", group_by_repo, dtype="boolean")
        # the study-group model is reported like the file-type one (R reads
        # `grp$model`, a column that does not exist, so it never was)
        if llm_model_used is None:
            llm_model_used = grp.attrs.get("model")
        roster_check = grp.attrs.get("roster_check")
        group_unresolved = list(grp.attrs.get("unresolved") or [])
        group_no_evidence = is_true(grp.attrs.get("no_evidence"))
    return {
        "all_files": all_files,
        "llm_file_updates": llm_file_updates,
        "llm_file_unanswered": llm_file_unanswered,
        "llm_model_used": llm_model_used,
        "group_unresolved": group_unresolved,
        "group_no_evidence": group_no_evidence,
        "roster_check": roster_check,
    }


# -----------------------------------------------------------------------------
# 2c. downloads, archive expansion, content reclassification
# -----------------------------------------------------------------------------


def _download(
    all_files: pd.DataFrame,
    download: str,
    skip_types: Any,
    peek_zips: bool,
    max_file_size: float,
    max_download_size: float,
    max_files_per_repo: float,
    cache: Any,
    skip_on_api_limit: bool,
    count_refused: pd.DataFrame | None = None,
) -> dict[str, Any]:
    from metacheck.archives.download import _download_for_run, _run_download_want
    from metacheck.archives.similar_files import (
        _archive_data_signature,
        _data_sample_similar,
        _is_sampled_kind,
        _sample_similar_on,
        _similar_plan,
    )
    from metacheck.archives.zip_peek import (
        _archive_dest,
        _expand_compressed,
        _expand_tar,
        _expand_zip,
        _is_readable_archive,
        _is_single_compress,
        _is_tar_archive,
        _is_zip,
    )

    n = len(all_files)
    names = h._col(all_files, "file_name") or [None] * n
    data_type = h._col(all_files, "data_type") or [None] * n
    doc_role = h._col(all_files, "doc_role") or [None] * n
    data_format = h._col(all_files, "data_format") or [None] * n
    txt_iq = grepl("[.](txt|iqdat)$", names, ignore_case=True)
    if download == "all":
        want = [True] * n
    elif download == "data":
        want = [
            (t == "data" and f == "tabular")
            or (t == "documentation" and r in ("codebook", "readme"))
            or bool(x)
            for t, f, r, x in zip(data_type, data_format, doc_role, txt_iq, strict=True)
        ]
    else:
        want = [False] * n
    if skip_types is None:
        never_fetch: list[str] = ["materials", "unknown"]
    else:
        never_fetch = [skip_types] if isinstance(skip_types, str) else list(skip_types)
    if never_fetch:
        # An archive pytacheck can open is typed "unknown" until it is opened, so
        # `want` is still False for it here: keep_archive must turn it on, not
        # just survive the type filter (metacheck e4b74e1, #456; U220).
        # With download = "none" nothing is opened, so nothing is turned on.
        # (not one in a renv folder: the source of an R package, not data, which the budget's
        # choice of files leaves out as well, see _budget_counted())
        keep_archive = (
            [
                a and not r
                for a, r in zip(
                    _is_readable_archive(names), _in_renv_folder(all_files), strict=True
                )
            ]
            if download != "none"
            else [False] * n
        )
        want = [
            (w and t not in never_fetch) or bool(k)
            for w, t, k in zip(want, data_type, keep_archive, strict=True)
        ]
    # not the files of installed software, also with download = "all" or skip_types = [] (#920)
    want = [
        w and not sw for w, sw in zip(want, _in_installed_software_rows(all_files), strict=True)
    ]

    # A zip repo_check did not open because a sample of its group was
    # (similar_to, #864) is downloaded only when that sample holds a file the
    # checks read.
    zip_peek_reason: list[Any] = [None] * n
    # archives a sample stands for (#864, below), which are not unpacked either
    sampled_out: list[bool] = [False] * n
    similar_to: list[Any] = list(h._col(all_files, "similar_to") or [None] * n)
    archive_url_col = h._col(all_files, "archive_url") or [None] * n
    archive_member_col = h._col(all_files, "archive_member") or [None] * n
    is_zip_names = _is_zip(names)
    sim_zip_want = [
        w and z and s is not None for w, z, s in zip(want, is_zip_names, similar_to, strict=True)
    ]
    for src in h._unique([similar_to[i] for i in range(n) if sim_zip_want[i]]):
        mem = [
            i for i in range(n) if archive_url_col[i] == src and archive_member_col[i] is not None
        ]
        if not any(want[i] for i in mem):
            for i in range(n):
                if sim_zip_want[i] and similar_to[i] == src:
                    want[i] = False
                    zip_peek_reason[i] = (
                        "zip skipped: like the zip sampled from its group, "
                        "which holds no file the checks read (#864)"
                    )

    # Downloads the 0-based rows idx of all_files for a sample (a file already
    # on disk is not downloaded again); returns their file_location, None where failed.
    def fetch_sample(idx: list[int]) -> list[str | None]:
        from metacheck.archives.download import download_repo_files
        from metacheck.utils import local_options

        locs_cur = h._col(all_files, "file_location") or [None] * len(all_files)
        loc_out: list[str | None] = [locs_cur[i] for i in idx]
        need = [
            j
            for j, loc_j in enumerate(loc_out)
            if not h._has_value(loc_j) or not h._file_exists(loc_j)
        ]
        if need:
            need_rows = [idx[j] for j in need]
            with local_options({"metacheck.verbose": False}):
                dl_res = download_repo_files(
                    all_files.iloc[need_rows].reset_index(drop=True),
                    max_file_size=max_file_size,
                    max_download_size=max_download_size,
                    max_files_per_repo=max_files_per_repo,
                    repo_listing=all_files,
                    cache=cache,
                    skip_on_api_limit=skip_on_api_limit,
                )
            got = h._col(dl_res, "file_location") if dl_res is not None else [None] * len(need)
            for j, g in zip(need, got or [None] * len(need), strict=True):
                loc_out[j] = g
        return loc_out

    # Many data files of one kind in one folder: sample 3 first (#864).
    if download != "none" and _sample_similar_on() and n > 0:
        file_url_cur = h._col(all_files, "file_url") or [None] * n
        remote = [
            h._has_value(file_url_cur[i])
            or (archive_url_col[i] is not None and archive_member_col[i] is not None)
            for i in range(n)
        ]
        sampled_kind = _is_sampled_kind(all_files)
        cand = [
            i
            for i in range(n)
            if want[i] and remote[i] and sampled_kind[i] and similar_to[i] is None
        ]
        if len(cand) >= 10:
            sim = _data_sample_similar(all_files, cand, fetch_sample)
            locs_cur = list(h._col(all_files, "file_location") or [None] * n)
            changed_loc = False
            for i in range(n):
                if sim["location"][i] is not None:
                    locs_cur[i] = sim["location"][i]
                    changed_loc = True
                if sim["similar_to"][i] is not None:
                    similar_to[i] = sim["similar_to"][i]
                    want[i] = False
            if changed_loc:
                _set(all_files, "file_location", locs_cur)
    if any(s is not None for s in similar_to):
        _set(all_files, "similar_to", similar_to)

    # When the code will run, the files to give the run at first are fetched too (see
    # _run_download_want()); code_check, which runs first in a chain, has usually fetched them
    # already, and download_repo_files() then finds them on disk. A file taken to be like the
    # sampled ones above is not.
    if download != "none" and _download_for_run():
        for_run = _run_download_want(all_files, max_download_size, sampled=True)
        want = [w or r for w, r in zip(want, for_run, strict=True)]

    file_url = h._col(all_files, "file_url")
    if is_true(peek_zips) and download != "none" and file_url is not None:
        from metacheck.archives.zip_peek import _zip_local_source, zip_decision

        # a zip already on disk (inside a ResearchBox, whose file_url is the box's
        # web page) is read from the file, and a size the listing gave saves the
        # peek a HEAD request
        zip_src = _zip_local_source(all_files)
        zip_size = h._col(all_files, "file_size") or [None] * n
        archive_size = h._col(all_files, "archive_size") or [None] * n

        is_zip = [
            w and bool(z) and h._has_value(u)
            for w, z, u in zip(
                want, grepl("[.]zip$", names, ignore_case=True), file_url, strict=True
            )
        ]
        for i, z in enumerate(is_zip):
            if not z:
                continue
            src = file_url[i] if zip_src[i] is None else zip_src[i]
            src_size = zip_size[i]
            if similar_to[i] is not None:
                src = similar_to[i]
                hit_idx = next((k for k, u in enumerate(archive_url_col) if u == src), None)
                src_size = archive_size[hit_idx] if hit_idx is not None else None
            d = zip_decision(
                src,
                skip_types=skip_types if skip_types is not None else "materials",
                cache=cache,
                skip_on_api_limit=skip_on_api_limit,
                size=src_size,
            )
            if h._is_false(d.get("worth")):
                want[i] = False
                zip_peek_reason[i] = f"zip skipped: {h._dquote_free(d.get('reason'))}"

    # Sample similar zips (from repo_check's similar_to) and single compressed
    # files (.gz, .bz2, .xz) before downloading them all (#864).
    n_zip_similar = 0
    n_zip_similar_groups = 0
    n_gz_similar = 0
    n_gz_similar_groups = 0
    if download != "none" and _sample_similar_on() and n > 0:
        file_url0 = h._col(all_files, "file_url") or [None] * n
        has_url0 = [h._has_value(u) for u in file_url0]
        mfs0 = max_file_size if max_file_size is not None else math.inf
        mds0 = max_download_size if max_download_size is not None else math.inf
        max_bytes0 = mfs0 * 1024 * 1024 if math.isfinite(mfs0) else math.inf
        zbudgets: dict[Any, Any] = {}

        def archive_sigs(idx: list[int]) -> list[str | None]:
            loc = fetch_sample(idx)
            locs_cur = list(h._col(all_files, "file_location") or [None] * len(all_files))
            for pos, loc_val in zip(idx, loc, strict=True):
                locs_cur[pos] = loc_val
            _set(all_files, "file_location", locs_cur)
            out_sigs: list[str | None] = []
            for pos, loc_val in zip(idx, loc, strict=True):
                row1 = all_files.iloc[[pos]].reset_index(drop=True)
                repo = (h._col(row1, "repo_url") or [None])[0]
                left = math.inf
                counted = (
                    loc_val is not None and _in_download_folder(str(loc_val)) and repo is not None
                )
                if counted:
                    if repo not in zbudgets:
                        zbudgets[repo] = _repo_budget(
                            repo,
                            all_files,
                            cache=cache,
                            max_file_size=mfs0,
                            max_download_size=mds0,
                        )
                    left = _budget_free(zbudgets[repo])
                held = _repo_disk_bytes(_archive_dest(str(loc_val))) if counted else 0
                sig = _archive_data_signature(
                    loc_val,
                    row1,
                    skip_types=skip_types if skip_types is not None else "materials",
                    max_bytes=max_bytes0,
                    max_total=left,
                )
                if counted:
                    zbudgets[repo].disk = (
                        zbudgets[repo].disk + _repo_disk_bytes(_archive_dest(str(loc_val))) - held
                    )
                out_sigs.append(sig)
            return out_sigs

        zcand = (
            [
                i
                for i in range(n)
                if want[i] and similar_to[i] is not None and is_zip_names[i] and has_url0[i]
            ]
            if is_true(peek_zips)
            else []
        )
        if len(zcand) >= 10:
            like = _similar_plan(all_files, zcand, archive_sigs)
            zskip = [lk is not None for lk in like]
            for i, sk in enumerate(zskip):
                if sk:
                    want[i] = False
                    sampled_out[i] = True
                    zip_peek_reason[i] = (
                        "zip skipped: like the zips sampled from its group, "
                        "which hold the same (#864)"
                    )
            n_zip_similar = sum(zskip)
            n_zip_similar_groups = len({like[i] for i in range(n) if zskip[i]})

        remote0 = [
            has_url0[i] or (archive_url_col[i] is not None and archive_member_col[i] is not None)
            for i in range(n)
        ]
        is_gz_vec = _is_single_compress(names)
        in_renv = _in_renv_folder(all_files)
        gcand = [
            i
            for i in range(n)
            if want[i] and similar_to[i] is None and is_gz_vec[i] and not in_renv[i] and remote0[i]
        ]
        if len(gcand) >= 10:
            like = _similar_plan(all_files, gcand, archive_sigs)
            gskip = [lk is not None for lk in like]
            fpaths0 = h._col(all_files, "file_path") or [None] * n
            addr0 = [
                file_url0[i]
                if file_url0[i] is not None
                else (fpaths0[i] if fpaths0[i] is not None else names[i])
                for i in range(n)
            ]
            for i, sk in enumerate(gskip):
                if sk:
                    want[i] = False
                    similar_to[i] = addr0[like[i]]  # type: ignore[index]
                    sampled_out[i] = True
                    zip_peek_reason[i] = (
                        "compressed file skipped: like the files sampled from "
                        "its group, which hold the same (#864)"
                    )
            n_gz_similar = sum(gskip)
            n_gz_similar_groups = len({like[i] for i in range(n) if gskip[i]})
            if any(s is not None for s in similar_to):
                _set(all_files, "similar_to", similar_to)

    # (the repositories refused above for their number of files first)
    gated_repos = (
        count_refused[["repo_url", "message"]].reset_index(drop=True)
        if count_refused is not None and len(count_refused)
        else None
    )
    oversize_files = None
    failed_files = None
    # members of zips that could not be unpacked (_expand_zip(), #680)
    unpack_failed = None
    if download != "none":
        locs = h._col(all_files, "file_location")
        if file_url is not None and locs is not None:
            archive_url = h._col(all_files, "archive_url")
            archive_member = h._col(all_files, "archive_member")
            has_target = [
                h._has_value(file_url[i])
                or (
                    archive_url is not None
                    and h._has_value(archive_url[i])
                    and archive_member is not None
                    and archive_member[i] is not None
                )
                for i in range(n)
            ]
            need_dl = [
                w and not h._has_value(loc) and t
                for w, loc, t in zip(want, locs, has_target, strict=True)
            ]
            if any(need_dl):
                from metacheck.archives.download import download_repo_files

                rows = [i for i, d in enumerate(need_dl) if d]
                # The FULL listing (its file count per repository), not just the need_dl subset:
                # download_repo_files()'s max_files_per_repo gate needs it to catch an oversized
                # repo whose still-needed rows fall under the cap. The same listing gives the
                # choice of files for the budget, the same choice code_check makes (#699).
                res = download_repo_files(
                    all_files.iloc[rows].reset_index(drop=True),
                    max_file_size=max_file_size,
                    max_download_size=max_download_size,
                    max_files_per_repo=max_files_per_repo,
                    repo_listing=all_files,
                    cache=cache,
                    skip_on_api_limit=skip_on_api_limit,
                )
                new_locs = list(locs)
                got = h._col(res, "file_location") if res is not None else None
                for k, i in enumerate(rows):
                    new_locs[i] = got[k] if got is not None else None
                _set(all_files, "file_location", new_locs)
                if res is not None:
                    from metacheck._r import bind_rows

                    gd = res.attrs.get("gated")
                    if gd is not None:
                        gated_repos = (
                            gd
                            if gated_repos is None
                            else bind_rows([gated_repos, gd]).reset_index(drop=True)
                        )
                    oversize_files = res.attrs.get("oversize_skipped")
                    failed_files = res.attrs.get("failed")

        # .out that is not a genuine Mplus output -> unknown
        locs = h._col(all_files, "file_location")
        if locs is not None:
            from metacheck.statout.mplus import _mplus_is_genuine_output

            data_type = h._col(all_files, "data_type") or [None] * n
            is_out = grepl(r"\.out$", names, ignore_case=True)
            changed = False
            for i in range(n):
                if (
                    data_type[i] == "output"
                    and is_out[i]
                    and h._has_value(locs[i])
                    and h._file_exists(locs[i])
                    and not _mplus_is_genuine_output(locs[i])
                ):
                    data_type[i] = "unknown"
                    changed = True
            if changed:
                _set(all_files, "data_type", data_type)

            # expand downloaded archives (zip only with peek_zips)
            # Archives inside an unpacked archive are opened in turn, up to three levels deep,
            # within the same limits: zips inside zips were not opened (#700). Each pass opens only
            # the archives the pass before unpacked, as the archives it opens leave the file list.
            for _archive_level in range(3):
                n = len(all_files)
                names = h._col(all_files, "file_name") or [None] * n
                locs = h._col(all_files, "file_location") or [None] * n
                # An archive in a renv folder is the source of an R package renv keeps, not data, and
                # is not unpacked; nor an archive a sample stands for that is on disk from an earlier
                # run (#864).
                on_disk = [
                    h._has_value(loc) and h._file_exists(loc) and not r and not so
                    for loc, r, so in zip(
                        locs, _in_renv_folder(all_files), sampled_out, strict=True
                    )
                ]
                zips = _is_zip(names)
                tars = _is_tar_archive(names)
                gzs = _is_single_compress(names)
                da_zip = [i for i in range(n) if is_true(peek_zips) and on_disk[i] and zips[i]]
                da_tar = [i for i in range(n) if on_disk[i] and tars[i]]
                da_gz = [i for i in range(n) if on_disk[i] and gzs[i]]
                da = da_zip + da_tar + da_gz
                if not da:
                    break
                if da:
                    st = skip_types if skip_types is not None else "materials"
                    # The per-file limit also holds for a file inside an archive (metacheck
                    # #472): the download limits saw only the archive's own, compressed size,
                    # so a 74 MB .gz could become a 1.2 GB copy in the cache. An inner file
                    # over the limit is not unpacked, and is listed with the files too large
                    # to download.
                    mfs = max_file_size if max_file_size is not None else math.inf
                    max_bytes = mfs * 1024 * 1024 if math.isfinite(mfs) else math.inf
                    # The files unpacked into a repository's download folder count for its budget too
                    # (#699): the budget saw only the archive's packed size, and osf.io/nugzb held
                    # 61 MB under a 50 MB budget. Each archive may use what is left after the
                    # repository's choice of files (_repo_budget()), the same choice
                    # download_repo_files() made above, so the files code_check still has to download
                    # keep their room. An archive of the user's own (not in a download folder) is
                    # unpacked elsewhere and not limited.
                    budgets: dict[Any, Any] = {}
                    extracted = []
                    for i in da:
                        row1 = all_files.iloc[[i]].reset_index(drop=True)
                        repo = (h._col(row1, "repo_url") or [None])[0]
                        bud = None
                        if _in_download_folder(str(locs[i])) and repo is not None:
                            if repo not in budgets:
                                budgets[repo] = _repo_budget(
                                    repo,
                                    all_files,
                                    cache=cache,
                                    max_file_size=mfs,
                                    max_download_size=(
                                        max_download_size
                                        if max_download_size is not None
                                        else math.inf
                                    ),
                                )
                            bud = budgets[repo]
                        left = math.inf if bud is None else _budget_free(bud)
                        # What the unpacking adds is counted in the archive's own folder,
                        # as for the sampled archives above (#839).
                        held = (
                            _repo_disk_bytes(_archive_dest(str(locs[i]))) if bud is not None else 0
                        )
                        if i in da_zip:
                            rows_x = _expand_zip(
                                locs[i], row1, skip_types=st, max_bytes=max_bytes, max_total=left
                            )
                        elif i in da_tar:
                            rows_x = _expand_tar(
                                locs[i], row1, skip_types=st, max_bytes=max_bytes, max_total=left
                            )
                        else:
                            rows_x = _expand_compressed(
                                locs[i], row1, skip_types=st, max_bytes=max_bytes, max_total=left
                            )
                        if bud is not None:
                            bud.disk = (
                                bud.disk + _repo_disk_bytes(_archive_dest(str(locs[i]))) - held
                            )
                        nb = rows_x.attrs.get("over_budget") if rows_x is not None else None
                        if nb is not None and len(nb) > 0:
                            from metacheck._r import bind_rows

                            msg = (
                                f"Repository {repo} exceeds the {_cap_num(max_download_size)} MB "
                                "per-repository budget: unpacked the smallest files from "
                                f"{row1['file_name'].iloc[0]} up to the cap, {len(nb)} "
                                f"file{plural(len(nb))} omitted. Raise `max_download_size` to "
                                "include more."
                            )
                            _cap_report(msg)
                            add_g = pd.DataFrame(
                                {
                                    "repo_url": pd.Series([repo], dtype="string"),
                                    "message": pd.Series([msg], dtype="string"),
                                }
                            )
                            gated_repos = (
                                add_g
                                if gated_repos is None
                                else bind_rows([gated_repos, add_g]).reset_index(drop=True)
                            )
                        ov = rows_x.attrs.get("oversize") if rows_x is not None else None
                        if ov is not None and len(ov) > 0:
                            from metacheck._r import bind_rows

                            repo_of = h._col(row1, "repo_url") or [None]
                            add = pd.DataFrame(
                                {
                                    "repo_url": pd.Series([repo_of[0]] * len(ov), dtype="string"),
                                    "file_name": ov["file_name"]
                                    .astype("string")
                                    .reset_index(drop=True),
                                    "file_size": ov["file_size"].reset_index(drop=True),
                                }
                            )
                            oversize_files = (
                                add
                                if oversize_files is None
                                else bind_rows([oversize_files, add]).reset_index(drop=True)
                            )
                        uf = rows_x.attrs.get("unpack_failed") if rows_x is not None else None
                        if uf is not None and len(uf) > 0:
                            from metacheck._r import bind_rows

                            unpack_failed = (
                                uf
                                if unpack_failed is None
                                else bind_rows([unpack_failed, uf]).reset_index(drop=True)
                            )
                        if rows_x is not None and len(rows_x) > 0:
                            extracted.append(rows_x)
                    drop = set(da)
                    keep_rows = [i for i in range(n) if i not in drop]
                    all_files = all_files.iloc[keep_rows].reset_index(drop=True)
                    want = [want[i] for i in keep_rows]
                    # keep the zip-peek reasons aligned with the rows (R does not,
                    # so the manifest can give a file another file's reason)
                    zip_peek_reason = [zip_peek_reason[i] for i in keep_rows]
                    sampled_out = [sampled_out[i] for i in keep_rows]
                    if extracted:
                        from metacheck._r import bind_rows

                        added = bind_rows(extracted)
                        # Rows unpacked from an archive are copies of the archive's row: a
                        # zip repo_check took from a sample that is downloaded after all
                        # has its files read like any other (#864).
                        if "similar_to" in added.columns:
                            _set(added, "similar_to", [None] * len(added))
                        all_files = bind_rows([all_files, added]).reset_index(drop=True)
                        want = want + [True] * len(added)
                        zip_peek_reason = zip_peek_reason + [None] * len(added)
                        sampled_out = sampled_out + [False] * len(added)
                    # Files that do not belong in a repository (__MACOSX/, "._" files,
                    # .DS_Store, .Rproj.user/, ...; see useless_file_kind()) are left out, as
                    # repo_check does for the zips it opens: a "._" copy of a .csv would
                    # otherwise be read as data.
                    n = len(all_files)
                    names = h._col(all_files, "file_name") or [None] * n
                    fpaths = h._col(all_files, "file_path") or names
                    sysf = is_useless_file(
                        [p if p is not None else nm for p, nm in zip(fpaths, names, strict=True)]
                    )
                    if any(sysf):
                        keep_rows = [i for i in range(n) if not sysf[i]]
                        all_files = all_files.iloc[keep_rows].reset_index(drop=True)
                        want = [want[i] for i in keep_rows]
                        zip_peek_reason = [zip_peek_reason[i] for i in keep_rows]
                        sampled_out = [sampled_out[i] for i in keep_rows]
                        n = len(all_files)
                        names = h._col(all_files, "file_name") or [None] * n

            # reclassify downloaded .txt files from their content
            from metacheck.datacheck.files import txt_classify_content

            locs = h._col(all_files, "file_location") or [None] * n
            data_type = h._col(all_files, "data_type") or [None] * n
            doc_role = h._col(all_files, "doc_role") or [None] * n
            data_format = h._col(all_files, "data_format") or [None] * n
            is_txt = grepl("[.]txt$", names, ignore_case=True)
            changed = False
            for i in range(n):
                if not (
                    is_txt[i]
                    and (
                        data_type[i] == "unknown"
                        or (data_type[i] == "documentation" and doc_role[i] == "supplemental")
                    )
                    and h._has_value(locs[i])
                    and h._file_exists(locs[i])
                ):
                    continue
                try:
                    ct = txt_classify_content(locs[i])
                except Exception:
                    ct = None
                if ct == "data":
                    from metacheck.datacheck.files import data_format as fmt_of

                    data_type[i] = "data"
                    data_format[i] = fmt_of(["txt"])[0]
                    changed = True
            if changed:
                _set(all_files, "data_type", data_type)
                _set(all_files, "data_format", data_format)
    return {
        "all_files": all_files,
        "want": want,
        "gated_repos": gated_repos,
        "oversize_files": oversize_files,
        "failed_files": failed_files,
        "unpack_failed": unpack_failed,
        "zip_peek_reason": zip_peek_reason,
        "n_zip_similar": n_zip_similar,
        "n_zip_similar_groups": n_zip_similar_groups,
        "n_gz_similar": n_gz_similar,
        "n_gz_similar_groups": n_gz_similar_groups,
    }


# -----------------------------------------------------------------------------
# 3./4. column extraction
# -----------------------------------------------------------------------------


def _excel_sheets(path: str) -> list[str]:
    """``readxl::excel_sheets(path)`` (``character(0)`` on error)."""
    from metacheck.datacheck import _files_readers as readers

    try:
        book, close_after = readers._open_excel_book(path)
        try:
            return [str(s) for s in book.sheet_names]
        finally:
            if close_after and isinstance(book, readers._XlsxBook):
                book.close()
    except Exception:
        return []


def _facets(df: pd.DataFrame) -> tuple[list[dict[str, Any]], list[list[int]]]:
    """The facets of each column of *df*, and its scale blocks (which _careless() uses)."""
    from metacheck.datacheck._colattrs import col_attrs_at
    from metacheck.datacheck.checks import _detect_scale_blocks, data_col_facets

    names = [str(c) for c in df.columns]
    blocks = _detect_scale_blocks(df)
    scale_cols = {names[j] for b in blocks for j in b}
    cls = [
        # by position, as R's data_col_facets(names(df)[j], df[[j]]): a repeated
        # column name must not pick up the other column's class
        data_col_facets(
            names[j],
            df.iloc[:, j],
            in_scale_block=names[j] in scale_cols,
            col_class=col_attrs_at(df, j).get("class", []),
        )
        for j in range(df.shape[1])
    ]
    return cls, blocks


def _file_columns(
    f: dict[str, Any],
    df: pd.DataFrame,
    cls: list[dict[str, Any]],
    pid_fallback: Any,
    source_file: Any,
    sheet: Any = None,
    blocks: list[list[int]] | None = None,
) -> pd.DataFrame:
    """The per-column rows of one table (a file, or one sheet of a spreadsheet): the
    ``data.frame(...)`` of step 4."""
    from metacheck.datacheck._relations import _table_relations
    from metacheck.datacheck.checks import (
        _qualtrics_is_display_order,
        _qualtrics_tag_cols,
        data_check_is_qualtrics,
    )
    from metacheck.datacheck.columns import _col_stats, _plain_number, _stats_frame

    names = [str(c) for c in df.columns]
    p = len(names)

    def getf(field: str) -> list[Any]:
        return [None if h._na(c.get(field)) else c.get(field) for c in cls]

    is_numeric = [is_true(c.get("is_numeric")) for c in cls]
    concept = getf("concept")
    file_is_qualtrics = bool(data_check_is_qualtrics(df))
    if file_is_qualtrics:
        qtags = _qualtrics_tag_cols(names)
        concept = [q if q is not None else c for c, q in zip(concept, qtags, strict=True)]
        qdo = [bool(v) for v in _qualtrics_is_display_order(names)]
    else:
        qdo = [False] * p

    stats = []
    for j in range(p):
        c = cls[j]
        x_for_stats = c.get("numeric_values")
        if x_for_stats is None and is_true(c.get("ambiguous")) and is_true(c.get("is_numeric")):
            x_for_stats = df.iloc[:, j]
        # A number column with one or two distinct values has statistics too (the mean of a
        # 0/1 column is the proportion of ones); an identifier has none, and its values are
        # not copied.
        identifier = c.get("role") == "identifier"
        if x_for_stats is None and not identifier and _plain_number(df.iloc[:, j]):
            x_for_stats = df.iloc[:, j]
        stats.append(_col_stats(x_for_stats, df.iloc[:, j], counts=not identifier))
    stats_mat = _stats_frame(stats)
    # what the columns say about each other: codes that pair with a text column, scores of
    # item blocks, and the unit of the table
    relations = _table_relations(df, cls, stats, blocks or [])

    rep_counts = df.attrs.get("utf8_repaired") or {}
    utf8_fixed = [int(rep_counts[nm]) if nm in rep_counts else 0 for nm in names]

    data: dict[str, pd.Series] = {}
    pid = f.get("paper_id", "__absent__")
    data["paper_id"] = _str_series([pid_fallback if pid == "__absent__" else pid] * p)
    # a listing without repo_url (local files) gives NA (R fails building the frame)
    data["repo_url"] = _str_series([f.get("repo_url")] * p)
    data["source_file"] = _str_series([source_file] * p)
    data["sheet"] = _str_series([sheet] * p)
    data["group"] = _str_series([f.get("group")] * p)
    data["column_name"] = _str_series(names)
    for field in ("representation", "measurement_level"):
        data[field] = _str_series(getf(field))
    data["concept"] = _str_series(concept)
    for field in ("role", "unit", "quality", "parse_note"):
        data[field] = _str_series(getf(field))
    data["ambiguous"] = pd.Series([is_true(c.get("ambiguous")) for c in cls], dtype="boolean")
    data["free_text"] = pd.Series([is_true(c.get("free_text")) for c in cls], dtype="boolean")
    data["is_numeric"] = pd.Series(is_numeric, dtype="boolean")
    data["is_qualtrics"] = pd.Series([file_is_qualtrics] * p, dtype="boolean")
    data["qualtrics_display_order"] = pd.Series(qdo, dtype="boolean")
    from metacheck.datacheck._checks_pii import (
        data_check_pii_freetext,
        data_check_pii_name,
        data_check_pii_values,
    )

    def _is_personal(col_name: str, col: pd.Series) -> bool:
        try:
            if is_true(data_check_pii_values(col).get("problem")):
                return True
            if is_true(data_check_pii_freetext(col).get("problem")):
                return True
            if is_true(data_check_pii_name(col_name, col).get("problem")):
                vals = [str(v) for v in col.dropna().tolist() if str(v).strip()]
                return any(
                    any(ch.isalpha() for ch in v) or sum(ch.isdigit() for ch in v) >= 5
                    for v in vals
                )
        except Exception:
            return False
        return False

    personal = [_is_personal(names[j], df.iloc[:, j]) for j in range(p)]
    data["sample_values"] = _str_series(
        ["" if personal[j] else _sample_values(df, j) for j in range(p)]
    )
    data["utf8_repaired"] = pd.Series(utf8_fixed, dtype="Int64")
    # columns data_read_head could only read as their plain stored values, because their
    # values need an R package ("Period, from the R package lubridate")
    s4 = df.attrs.get("s4_converted") or {}
    data["needs_package"] = _str_series([str(s4[nm]) if nm in s4 else "" for nm in names])
    return pd.concat([pd.DataFrame(data), stats_mat, relations], axis=1)


def _frame_mb(df: pd.DataFrame) -> float:
    """A table's size in memory, in MB (R: ``object.size(df) / 1e6``)."""
    try:
        return float(df.memory_usage(deep=True).sum()) / 1e6
    except Exception:
        return 0.0


def _read_time_limit_secs() -> float:
    """Seconds allowed for reading one paper's data files (``metacheck.max_read_time``)."""
    try:
        from metacheck.archives.download import _read_time_limit

        return float(_read_time_limit())
    except ImportError:
        from metacheck._values import as_float
        from metacheck.utils import get_option

        raw = get_option("metacheck.max_read_time", 15)
        minutes = None if isinstance(raw, bool) else as_float(raw)
        if minutes is None or math.isnan(minutes) or minutes < 0:
            minutes = 15.0
        return float(minutes) * 60.0


def _extract(
    all_files: pd.DataFrame, paper: Any, model: Any, params: dict[str, Any], state: dict[str, Any]
) -> dict[str, Any]:
    from metacheck.archives.similar_files import _data_similar_on_disk, _sample_similar_on
    from metacheck.datacheck._memory_guard import OutOfMemoryWarning
    from metacheck.datacheck._read_file import _data_read_file, _file_facts_get
    from metacheck.datacheck._relations import _col_answer_order, _col_shape_level
    from metacheck.datacheck.checks import (
        _bh_is_trial_level_file,
        _tabular_usable,
        _text_holds_json,
        data_check_is_qualtrics,
        data_strip_qualtrics_header,
    )
    from metacheck.datacheck.columns import _find_codebook_cols
    from metacheck.datacheck.files import (
        _data_llm_classify,
        _is_one_line_text,
        _rds_is_workspace,
        _sheet_is_notes,
        data_is_manifest,
    )

    n = len(all_files)
    names = h._col(all_files, "file_name") or [None] * n
    keys = h._col(all_files, "source_file") or names  # the run's unique file names
    data_type = h._col(all_files, "data_type") or [None] * n
    data_format = h._col(all_files, "data_format") or [None] * n
    locs = h._col(all_files, "file_location")
    similar_to: list[Any] = h._col(all_files, "similar_to") or [None] * n
    alike_on_disk = [False] * n
    is_tab = [t == "data" and f == "tabular" for t, f in zip(data_type, data_format, strict=True)]
    if locs is None:
        # R: every file_location-based vector is zero-length without the column
        has_local: list[bool] = []
        is_lfs = [False] * n
        lfs_text: tuple[list[str] | None, str | None] = (None, None)
        is_trial: list[bool] = []
        n_tabular_all = 0
        n_no_local = 0
        data_rows: list[int] = []
        trial_level_files: list[Any] = []
    else:
        has_local = [h._has_value(loc) and h._file_exists(loc) for loc in locs]
        # A Git LFS pointer stands in for a file that was not deposited: it is not read as data (a
        # 134-byte text read as the CSV it names), and the report names it (#700)
        lfs_size = [math.nan] * n
        at = [i for i in range(n) if has_local[i]]
        for i, sz in zip(at, _lfs_pointer_size([locs[i] for i in at]), strict=True):
            lfs_size[i] = sz
        is_lfs = [sz == sz for sz in lfs_size]
        has_local = [hl and not lf for hl, lf in zip(has_local, is_lfs, strict=True)]
        fpaths = h._col(all_files, "file_path") or names
        lfs_text = _lfs_pointer_text(
            [
                (fp if fp is not None else nm)
                for fp, nm, lf in zip(fpaths, names, is_lfs, strict=True)
                if lf
            ],
            [sz for sz, lf in zip(lfs_size, is_lfs, strict=True) if lf],
        )

        def trial(p: Any) -> bool:
            try:
                return is_true(_bh_is_trial_level_file(p))
            except Exception:
                return False

        # A delimited-text file that holds JSON (a jsPsych result saved as .txt) is no
        # table: it is neither screened nor read as one.
        json_text = _text_holds_json(
            [loc if hl else None for loc, hl in zip(locs, has_local, strict=True)]
        )
        is_json_text = [hl and js for hl, js in zip(has_local, json_text, strict=True)]
        is_trial = [
            hl and not js and trial(loc)
            for hl, js, loc in zip(has_local, is_json_text, locs, strict=True)
        ]
        trial_level_files = [nm for nm, t in zip(names, is_trial, strict=True) if t]
        # A trial-level file that data_read_head() can read gets the checks of any other
        # data file (DC-3); the label "trial_level" is kept only for one that is not read
        # as a table (an .iqdat), where the manifest said "raw".
        if any(t and not tb for t, tb in zip(is_trial, is_tab, strict=True)):
            data_format = [
                "trial_level" if t and not tb else f
                for f, t, tb in zip(data_format, is_trial, is_tab, strict=True)
            ]
            _set(all_files, "data_format", data_format)
        # Many data files with the same columns that are on disk already (a folder of the user's
        # own, the files unpacked from a downloaded zip) are not all read in full and described:
        # the first rows of each are read, and of a large group with the same columns 3 are read.
        if _sample_similar_on():
            candidates = [
                i
                for i in range(n)
                if is_tab[i] and has_local[i] and not is_json_text[i] and similar_to[i] is None
            ]
            like = _data_similar_on_disk(
                all_files, candidates, all_of=_FEW_FILES, all_bytes=_FEW_BYTES
            )
            alike_on_disk = [s is not None for s in like]
            if any(alike_on_disk):
                similar_to = [
                    s if s is not None else x for x, s in zip(similar_to, like, strict=True)
                ]
                _set(all_files, "similar_to", similar_to)
        is_similar = [s is not None for s in similar_to]
        # A file taken to be like a sampled one (similar_to, #864) is not read,
        # also when on disk, and is not counted as unread.
        data_rows = [
            i
            for i in range(n)
            if is_tab[i] and has_local[i] and not is_json_text[i] and not is_similar[i]
        ]
        n_tabular_all = sum(is_tab)
        n_no_local = sum(
            1
            for t, hl, lf, sim in zip(is_tab, has_local, is_lfs, is_similar, strict=True)
            if t and not hl and not lf and not sim
        )

    manifest_files: list[Any] = []
    # Sheets of notes or a codebook that a data spreadsheet holds beside its data, set aside
    # below as documentation: one row per sheet. Returned as `doc_sheets`, so codebook_check
    # reads them (#651).
    doc_sheets: list[dict[str, Any]] = []
    workspace_files: list[Any] = []
    rds_workspace_files: list[Any] = []
    # .rds and .RData files whose R object is not a data frame (#826, #843)
    r_object_files: dict[Any, dict[str, Any]] = {}
    non_tabular: dict[str, Any] = {}
    previews: dict[str, pd.DataFrame] = {}
    # the size in memory of the tables kept so far, in MB, and the tables kept with their
    # first rows only once they would exceed `max_previews_size` (#733)
    max_previews_size = float(state.get("max_previews_size", 1000))
    previews_mb = 0.0
    previews_partial: list[dict[str, Any]] = []
    # files whose reading was stopped before the computer ran out of memory
    memory_stopped: list[dict[str, Any]] = []
    memory_stopped_seen: set[Any] = set()
    # files not read because the time for reading one paper's data files was used up (#839)
    time_stopped: list[Any] = []
    read_limit = _read_time_limit_secs()
    read_spent: dict[str, float] = {}
    scale_blocks: dict[str, list[list[int]]] = {}
    columns_df: pd.DataFrame | None = None
    llm_col_updates = 0
    # columns the model gave no usable answer for, also when asked again (#673): the paper
    # each belongs to
    llm_col_unanswered: list[Any] = []
    concept_col_updates = 0
    n_extracted = 0
    # the full reads by file basename, before Qualtrics header stripping: the concept
    # classifier's value sample comes from the first read holding the column (as the
    # training data was collected)
    raw_reads: dict[Any, list[pd.DataFrame]] = {}
    keep_reads = state["concepts"] in ("classifier", "cascade")

    if data_rows:
        from metacheck._r import bind_rows

        records: list[dict[str, Any]] = all_files.to_dict("records")  # type: ignore[assignment]
        pid_fallback = _pid(paper, all_files)
        per_file = []
        for i in data_rows:
            f = {
                k: (None if not isinstance(v, list) and h._na(v) else v)
                for k, v in records[i].items()
            }
            fname: Any = f.get("file_name")
            skey: Any = f.get("source_file", fname)
            read_key = f"paper:{'NA' if f.get('paper_id') is None else f['paper_id']}"
            if math.isfinite(read_limit) and read_spent.get(read_key, 0.0) > read_limit:
                time_stopped.append(skey)
                continue
            read_t0 = time.monotonic()
            try:
                loc = str(f["file_location"])
                # the file, all its sheets, read once (.data_read_file())
                with warnings.catch_warnings(record=True) as caught:
                    warnings.simplefilter("always")
                    read = _data_read_file(loc)
                for w in caught:
                    if isinstance(w.message, OutOfMemoryWarning):
                        if skey not in memory_stopped_seen:
                            memory_stopped_seen.add(skey)
                            memory_stopped.append(
                                {
                                    "paper_id": None
                                    if f.get("paper_id") is None
                                    else str(f["paper_id"]),
                                    "source_file": skey,
                                    "reason": str(w.message),
                                }
                            )
                    else:
                        warnings.warn(w.message, w.category, stacklevel=2)
                df = read["tables"][0]
                if df is not None and keep_reads:
                    raw_reads.setdefault(os.path.basename(loc), []).append(df)
                # .rds files that are R workspaces, made with save() rather than saveRDS():
                # readRDS() cannot open them (Lakens/tue_datamanager_check#5, item 3)
                f_ext = h._file_ext(fname)
                rds_ws = f_ext == "rds" and _rds_is_workspace(loc)
                if rds_ws:
                    rds_workspace_files.append(skey)
                robj = (
                    _file_facts_get(loc, "r_object") if f_ext in ("rds", "rdata", "rda") else None
                )
                if robj is not None and (
                    robj.get("inside") is True
                    or bool(robj.get("missing"))
                    or robj.get("where") is None
                ):
                    r_object_files[skey] = robj
                if df is None or df.shape[1] == 0:
                    # An R file that yielded no table is an analysis workspace or a saved
                    # model, not reusable shared data — record it for a sharing
                    # recommendation; one whose object needs a package that is not
                    # installed is reported as that instead (#826).
                    if (
                        rds_ws
                        or f_ext in ("rdata", "rda")
                        or (f_ext == "rds" and robj is not None and not robj.get("missing"))
                    ):
                        workspace_files.append(skey)
                    # a long text on one line is set aside as no table (#908)
                    if _is_one_line_text(loc):
                        non_tabular[skey] = "one long text on a single line, not a table"
                    continue

                # Compare against every other file in the repo, not itself.
                other_files = [
                    nm for nm, k in zip(names, keys, strict=True) if k is None or k != skey
                ]

                def prepare_table(
                    d: pd.DataFrame, other_files: list[Any] = other_files
                ) -> dict[str, Any]:
                    """What one table (a file, or one sheet of a spreadsheet) is, before its
                    columns are extracted."""
                    if data_is_manifest(d, other_files):
                        return {"manifest": True}
                    if data_check_is_qualtrics(d):
                        d = data_strip_qualtrics_header(d)
                    # a table without rows has nothing to describe, and is not usable
                    if len(d) == 0:
                        return {
                            "manifest": False,
                            "df": d,
                            "cls": [],
                            "usable": _tabular_usable([], d),
                        }
                    cls_, blocks_ = _facets(d)
                    return {
                        "manifest": False,
                        "df": d,
                        "cls": cls_,
                        "blocks": blocks_,
                        "usable": _tabular_usable(cls_, d),
                    }

                first = prepare_table(df)
                sheets = read["sheets"] or []
                if len(sheets) < 2:
                    # Skip a file manifest / table-of-contents, or a file that holds no usable
                    # table.
                    if first["manifest"]:
                        manifest_files.append(skey)
                        continue
                    if not is_true(first["usable"].get("usable")):
                        non_tabular[skey] = first["usable"].get("reason")
                        continue
                    tables = [first]
                    table_sheets: list[Any] = [None]
                else:
                    # Every sheet of a spreadsheet is read, not just the first (metacheck #555).
                    # A sheet of notes or a codebook is documentation: it counts as a table only
                    # when the file holds no other (#379 looked further only when the first sheet
                    # failed).
                    prepared = [first]
                    for d2 in read["tables"][1:]:
                        if d2 is not None and keep_reads:
                            raw_reads.setdefault(os.path.basename(loc), []).append(d2)
                        prepared.append(
                            {"manifest": False}
                            if d2 is None or d2.shape[1] == 0
                            else prepare_table(d2)
                        )
                    is_table = [is_true((p.get("usable") or {}).get("usable")) for p in prepared]
                    notes = _sheet_is_notes(sheets)
                    is_doc = [
                        bool(nt)
                        or (
                            p.get("df") is not None
                            and _find_codebook_cols([str(c) for c in p["df"].columns]) is not None
                        )
                        for nt, p in zip(notes, prepared, strict=True)
                    ]
                    keep = [
                        k
                        for k, (t, d) in enumerate(zip(is_table, is_doc, strict=True))
                        if t and not d
                    ]
                    if not keep:
                        keep = [k for k, t in enumerate(is_table) if t][:1]
                    set_aside = [k for k, d in enumerate(is_doc) if d and k not in keep]
                    if set_aside and keep:
                        doc_sheets.extend(
                            {
                                "paper_id": None
                                if f.get("paper_id") is None
                                else str(f["paper_id"]),
                                "source_file": f.get("source_file"),
                                "file_location": f.get("file_location"),
                                "sheet": sheets[k],
                                "group": None if f.get("group") is None else str(f["group"]),
                            }
                            for k in set_aside
                        )
                    if not keep:
                        if first["manifest"]:
                            manifest_files.append(skey)
                        else:
                            non_tabular[skey] = (first["usable"].get("reason")) or (
                                "the file has no data rows or columns"
                            )
                        continue
                    tables = [prepared[k] for k in keep]
                    table_sheets = [sheets[k] for k in keep]

                # A file with one table keeps its own name; each table of a file with several is
                # named "file [sheet]", as the codebook sheets of a spreadsheet are, so columns
                # with one name on two sheets stay apart.
                table_keys = (
                    [f"{skey} [{sh}]" for sh in table_sheets] if len(tables) > 1 else [skey]
                )
                for tb, tkey in zip(tables, table_keys, strict=True):
                    # Every table kept whole stayed in memory until the module ended, so a
                    # deposit of many large tables ran out of memory (#733). The columns are
                    # still described from the whole table.
                    d_full = tb["df"]
                    kept = d_full
                    df_mb = _frame_mb(d_full)
                    if previews_mb + df_mb > max_previews_size and len(d_full) > 1000:
                        kept = d_full.head(1000)
                        previews_partial.append(
                            {
                                # (R: f$paper_id %||% .pid(): an NA id stays NA)
                                "paper_id": pid_fallback
                                if "paper_id" not in f
                                else (None if f["paper_id"] is None else str(f["paper_id"])),
                                "source_file": tkey,
                                "n_rows": len(d_full),
                                "kept_rows": len(kept),
                            }
                        )
                        df_mb = _frame_mb(kept)
                    previews_mb += df_mb
                    previews[tkey] = kept
                    scale_blocks[tkey] = tb["blocks"]
                per_file.append(
                    bind_rows(
                        [
                            _file_columns(
                                f,
                                tb["df"],
                                tb["cls"],
                                pid_fallback,
                                tkey,
                                tsheet,
                                tb.get("blocks"),
                            )
                            for tb, tkey, tsheet in zip(
                                tables, table_keys, table_sheets, strict=True
                            )
                        ]
                    )
                )
                n_extracted += 1
            finally:
                read_spent[read_key] = read_spent.get(read_key, 0.0) + (time.monotonic() - read_t0)
        columns_df = bind_rows(per_file).reset_index(drop=True) if per_file else pd.DataFrame()

        header_sig: list[str] | None = None
        if len(columns_df) > 0:
            src = [str(s) for s in columns_df["source_file"].tolist()]
            cols = [str(c) for c in columns_df["column_name"].tolist()]
            by_file: dict[str, set[str]] = {}
            for s, c in zip(src, cols, strict=True):
                by_file.setdefault(s, set()).add(c)
            sig = {s: "\r".join(sorted(v)) for s, v in by_file.items()}
            header_sig = [sig[s] for s in src]

        if manifest_files:
            mset = set(manifest_files)
            doc_role = h._col(all_files, "doc_role") or [None] * n
            for k, nm in enumerate(keys):
                if nm in mset:
                    data_type[k] = "documentation"
                    doc_role[k] = "supplemental"
                    data_format[k] = None
            _set(all_files, "data_type", data_type)
            _set(all_files, "doc_role", doc_role)
            _set(all_files, "data_format", data_format)
            is_tab = [
                t == "data" and f == "tabular" for t, f in zip(data_type, data_format, strict=True)
            ]
            n_tabular_all = sum(is_tab)
            # (not a Git LFS pointer, which has its own line in the summary)
            n_no_local = sum(
                1
                for t, hl, lf, sim in zip(is_tab, has_local, is_lfs, is_similar, strict=True)
                if t and not hl and not lf and not sim
            )

        tier = state["concepts"]
        clf = None
        if len(columns_df) > 0 and tier in ("classifier", "cascade"):
            from metacheck.datacheck.concepts import load_classifier

            clf = load_classifier()
            if clf is None:
                tier = "llm"
        if clf is not None:
            cascade = tier == "cascade" and _data_llm_classify()
            concept_col_updates, llm_col_updates, model_used = _model_concepts(
                columns_df, header_sig, raw_reads, clf, cascade, model, params, llm_col_unanswered
            )
            state["concept_model_used"] = clf.name
            if model_used is not None and state["llm_model_used"] is None:
                state["llm_model_used"] = model_used
        elif len(columns_df) > 0 and _data_llm_classify() and tier == "llm":
            llm_col_updates, model_used = _llm_concepts(
                columns_df, header_sig, model, params, unanswered=llm_col_unanswered
            )
            if state["llm_model_used"] is None:
                state["llm_model_used"] = model_used

        if len(columns_df) > 0:
            rep = [None if h._na(v) else v for v in columns_df["representation"].tolist()]
            isnum = [is_true(v) for v in columns_df["is_numeric"].tolist()]
            rep = [
                ("numeric" if nm else "text") if r is None else r
                for r, nm in zip(rep, isnum, strict=True)
            ]
            columns_df["representation"] = _str_series(rep)
            # the order of the answers of text columns, from the table itself
            # (codes, numbers in the answers, batteries of items), before the level
            columns_df = _col_answer_order(columns_df)
            # The shape of the values, and the level and role that follow from it: a level no
            # rule decided is "unknown" (it was "ratio" for every number).
            columns_df = _col_shape_level(columns_df)
            columns_df = columns_df.drop(columns=["free_text", "ambiguous", "is_numeric"])

    # tabular_usable / non_tabular_reason / not_read_reason
    _set(all_files, "tabular_usable", [True] * n, dtype="boolean")
    reasons = [non_tabular.get(nm) if nm in non_tabular else None for nm in keys]
    if non_tabular:
        _set(all_files, "tabular_usable", [nm not in non_tabular for nm in keys], dtype="boolean")
    _set(all_files, "non_tabular_reason", reasons)

    not_read: list[str | None] = [None] * n
    mem_set = {r["source_file"] for r in memory_stopped}
    time_set = set(time_stopped)
    time_msg = (
        f"it was not read, because the {_cap_num(r_round(read_limit / 60.0, 1))} minutes "
        "for reading the data files of one paper were used up "
        "(options(metacheck.max_read_time))"
    )
    for k_idx, sk in enumerate(keys):
        if sk in mem_set:
            not_read[k_idx] = (
                "reading it was stopped because the computer that ran the check "
                "had too little free memory"
            )
        if sk in time_set:
            not_read[k_idx] = time_msg
    for sf, k_info in r_object_files.items():
        if k_info.get("where") is not None:
            continue
        why = h.r_object_not_read(k_info)
        for k_idx, sk in enumerate(keys):
            if sk == sf:
                not_read[k_idx] = why
    _set(all_files, "not_read_reason", not_read)
    return {
        "all_files": all_files,
        "columns_df": columns_df,
        "previews": previews,
        "previews_partial": pd.DataFrame(
            {
                "paper_id": _str_series([r["paper_id"] for r in previews_partial]),
                "source_file": _str_series([r["source_file"] for r in previews_partial]),
                "n_rows": pd.Series([r["n_rows"] for r in previews_partial], dtype="int64"),
                "kept_rows": pd.Series([r["kept_rows"] for r in previews_partial], dtype="int64"),
            }
        ),
        "memory_stopped": pd.DataFrame(
            {
                "paper_id": _str_series([r["paper_id"] for r in memory_stopped]),
                "source_file": _str_series([r["source_file"] for r in memory_stopped]),
                "reason": _str_series([r["reason"] for r in memory_stopped]),
            }
        ),
        "time_stopped": time_stopped,
        "read_limit": read_limit,
        # the search for keys gets what reading the data files left of each paper's time, and at
        # least a third of that time
        "key_time": sum(
            max(read_limit / 3, read_limit - read_spent.get(k, 0.0))
            for k in dict.fromkeys(
                f"paper:{as_str(p) or 'NA'}"
                for p in h._col(all_files, "paper_id") or [None] * len(all_files)
            )
        ),
        "scale_blocks": scale_blocks,
        "n_tabular_all": n_tabular_all,
        "n_no_local": n_no_local,
        "lfs_text": lfs_text,
        # rows taken to be like another file that is on disk with them
        "alike_on_disk": alike_on_disk,
        "n_data_files": len(data_rows),
        "n_extracted": n_extracted,
        "manifest_files": manifest_files,
        "doc_sheets": pd.DataFrame(
            {
                c: pd.Series([r[c] for r in doc_sheets], dtype="string")
                for c in ("paper_id", "source_file", "file_location", "sheet", "group")
            }
        ),
        "workspace_files": workspace_files,
        "rds_workspace_files": rds_workspace_files,
        "r_object_files": r_object_files,
        "non_tabular": non_tabular,
        "trial_level_files": trial_level_files,
        "is_tab": is_tab,
        "is_trial": is_trial,
        "llm_col_updates": llm_col_updates,
        "llm_col_unanswered": llm_col_unanswered,
        "concept_col_updates": concept_col_updates,
    }


def _concept_gaps(
    columns_df: pd.DataFrame, header_sig: list[str] | None
) -> tuple[list[bool], list[int]]:
    """Which rows are in the first file of their header signature, and which of those
    rows the concept tier reviews (no concept yet, or an ambiguous column)."""
    src = [str(s) for s in columns_df["source_file"].tolist()]
    if header_sig is not None:
        first_file: dict[str, str] = {}
        for s, sg in zip(src, header_sig, strict=True):
            first_file.setdefault(sg, s)
        rep_file = [first_file[sg] == s for s, sg in zip(src, header_sig, strict=True)]
    else:
        rep_file = [True] * len(src)
    concept = [None if h._na(v) else v for v in columns_df["concept"].tolist()]
    ambiguous = [is_true(v) for v in columns_df["ambiguous"].tolist()]
    gap_idx = [i for i in range(len(src)) if (concept[i] is None or ambiguous[i]) and rep_file[i]]
    return rep_file, gap_idx


def _llm_concepts(
    columns_df: pd.DataFrame,
    header_sig: list[str] | None,
    model: Any,
    params: dict[str, Any],
    only: set[int] | None = None,
    answers: dict[int, str | None] | None = None,
    unanswered: list[Any] | None = None,
) -> tuple[int, Any]:
    """The LLM concept tier (in place): fill concepts the rules left blank.

    *only* (the cascade) restricts it to those rows and leaves copying the concepts to
    files with the same header to the caller; *answers* collects the LLM's valid
    answer per row (``None`` when it gave none).
    """
    from metacheck.datacheck.files import _llm_classify_batched

    rep_file, gap_idx = _concept_gaps(columns_df, header_sig)
    if only is not None:
        gap_idx = [i for i in gap_idx if i in only]
    if not gap_idx:
        return 0, None
    concept = [None if h._na(v) else v for v in columns_df["concept"].tolist()]
    cname = columns_df["column_name"].tolist()
    samples = columns_df["sample_values"].tolist()
    isnum = columns_df["is_numeric"].tolist()
    texts = [
        f"column_name: {h._dquote_free(None if h._na(cname[i]) else cname[i])}\n"
        f"sample_values: {h._dquote_free(None if h._na(samples[i]) else samples[i])}\n"
        f"is_numeric: {'TRUE' if is_true(isnum[i]) else 'FALSE'}"
        for i in gap_idx
    ]
    pred = _llm_classify_batched(
        texts,
        _CONCEPT_PROMPT,
        value_desc="Best single concept",
        valid=_CONCEPT_LEVELS,
        model=model,
        params=params,
        phase="Classifying column concepts",
    )
    model_used = pred.attrs.get("llm_model")
    if unanswered is not None:
        c_pid = columns_df["paper_id"].tolist() if "paper_id" in columns_df.columns else None
        for k in pred.attrs.get("llm_unanswered", []):
            unanswered.append(
                None if c_pid is None or h._na(c_pid[gap_idx[k - 1]]) else c_pid[gap_idx[k - 1]]
            )
    vals = [None if h._na(v) else v for v in pred.tolist()]
    updates = 0
    for k, i in enumerate(gap_idx):
        v = vals[k]
        if answers is not None:
            answers[i] = v
        if v is not None and v not in ("measure", "other") and concept[i] is None:
            concept[i] = v
            updates += 1
    columns_df["concept"] = _str_series(concept)
    if only is None:
        _share_concepts(columns_df, header_sig, rep_file)
    return updates, model_used


def _share_concepts(
    columns_df: pd.DataFrame, header_sig: list[str] | None, rep_file: list[bool]
) -> None:
    """Copy the concept and level of each column in the first file of a header signature
    to the same column of the other files with that signature, where theirs is blank."""
    if header_sig is not None and not all(rep_file):
        src = [str(s) for s in columns_df["source_file"].tolist()]
        cols = [str(c) for c in columns_df["column_name"].tolist()]
        key = [f"{sg}\r{c}" for sg, c in zip(header_sig, cols, strict=True)]
        rep_pos: dict[str, int] = {}
        for pos, (kk, r) in enumerate(zip(key, rep_file, strict=True)):
            if r and kk not in rep_pos:
                rep_pos[kk] = pos
        for facet in ("concept", "measurement_level"):
            vals_f = [None if h._na(v) else v for v in columns_df[facet].tolist()]
            new = list(vals_f)
            for i in range(len(src)):
                if rep_file[i] or vals_f[i] is not None:
                    continue
                j = rep_pos.get(key[i])
                if j is not None and vals_f[j] is not None:
                    new[i] = vals_f[j]
            columns_df[facet] = _str_series(new)


def _model_concepts(
    columns_df: pd.DataFrame,
    header_sig: list[str] | None,
    raw_reads: Mapping[Any, Sequence[pd.DataFrame]],
    clf: Any,
    cascade: bool,
    model: Any,
    params: dict[str, Any],
    unanswered: list[Any] | None = None,
) -> tuple[int, int, Any]:
    """The local classifier's concept tier (in place; pytacheck only).

    It fills the blanks the LLM tier would review; ``measure`` and ``other`` leave a
    concept blank, as they do from the LLM. With *cascade* the rows below the confidence
    threshold go to the LLM, and keep the classifier's answer where the LLM gives none.
    Returns the columns the classifier filled, those the LLM filled and the LLM's model.
    """
    from metacheck.datacheck.concepts import concept_threshold

    rep_file, gap_idx = _concept_gaps(columns_df, header_sig)
    if not gap_idx:
        return 0, 0, None
    concept = [None if h._na(v) else v for v in columns_df["concept"].tolist()]
    todo = [i for i in gap_idx if concept[i] is None]
    preds = clf.predict(_concept_texts(columns_df, todo, raw_reads))
    threshold = concept_threshold() if cascade else None
    low: dict[int, str] = {}
    n_clf = 0
    for i, (label, conf) in zip(todo, preds, strict=True):
        if threshold is not None and conf < threshold:
            low[i] = label
        elif label not in ("measure", "other"):
            concept[i] = label
            n_clf += 1
    columns_df["concept"] = _str_series(concept)
    n_llm, model_used = 0, None
    if low:
        answers: dict[int, str | None] = {}
        n_llm, model_used = _llm_concepts(
            columns_df,
            header_sig,
            model,
            params,
            only=set(low),
            answers=answers,
            unanswered=unanswered,
        )
        concept = [None if h._na(v) else v for v in columns_df["concept"].tolist()]
        for i, label in low.items():
            if answers.get(i) is None and concept[i] is None and label not in ("measure", "other"):
                concept[i] = label
                n_clf += 1
        columns_df["concept"] = _str_series(concept)
    _share_concepts(columns_df, header_sig, rep_file)
    return n_clf, n_llm, model_used


def _concept_texts(
    columns_df: pd.DataFrame, rows: Sequence[int], raw_reads: Mapping[Any, Sequence[pd.DataFrame]]
) -> list[str]:
    """The concept classifier's input for *rows* of the column table."""
    from metacheck.datacheck.concepts import concept_text

    n = len(columns_df)
    src = columns_df["source_file"].tolist()
    names = [None if h._na(c) else str(c) for c in columns_df["column_name"].tolist()]
    in_file: dict[Any, list[int]] = {}
    for i, f in enumerate(src):
        in_file.setdefault(None if h._na(f) else f, []).append(i)
    pos = {i: k for idx in in_file.values() for k, i in enumerate(idx)}
    stat = {
        k: columns_df[k].tolist() if k in columns_df.columns else [None] * n
        for k in ("n", "n_missing", "n_unique", "min", "max", "mean", "sd")
    }
    rep = columns_df["representation"].tolist()
    isnum = columns_df["is_numeric"].tolist()
    samples = columns_df["sample_values"].tolist()
    sheet = columns_df["sheet"].tolist() if "sheet" in columns_df.columns else [None] * n
    texts = []
    for i in rows:
        f = None if h._na(src[i]) else src[i]
        # the full reads are kept by file: a table of a file with several is "file [sheet]"
        read_key = os.path.basename(str(f))
        sh = None if h._na(sheet[i]) else str(sheet[i])
        if sh is not None and read_key.endswith(f" [{sh}]"):
            read_key = read_key[: -len(f" [{sh}]")]
        sib = [str(names[r]) for r in in_file[f]]
        k = pos[i]
        stats: dict[str, Any] = {key: None if h._na(v[i]) else v[i] for key, v in stat.items()}
        r = None if h._na(rep[i]) else rep[i]
        # the representation data_check reports (blank ones become numeric/text afterwards)
        stats["representation"] = (
            r if r is not None else ("numeric" if is_true(isnum[i]) else "text")
        )
        texts.append(
            concept_text(
                h._dquote_free(names[i]),
                None if f is None else str(f),
                sib[max(0, k - 3) : k] + sib[k + 1 : k + 3],
                stats,
                _raw_values(raw_reads.get(read_key), names[i]),
                h._dquote_free(None if h._na(samples[i]) else samples[i]),
            )
        )
    return texts


def _raw_values(frames: Sequence[pd.DataFrame] | None, name: str | None) -> list[str] | None:
    """The value sample of column *name* from the first full read that has it."""
    from metacheck.datacheck.concepts import sample_values

    if not frames or name is None:
        return None
    for df in frames:
        for j, c in enumerate(df.columns):
            if str(c) == name:
                return sample_values(h.col_chr(df, j))
    return None


# -----------------------------------------------------------------------------
# 5. descriptives and summary table
# -----------------------------------------------------------------------------


def _descriptives_report(columns_df: pd.DataFrame) -> list[Any]:
    def num(col: str) -> list[float | None]:
        return [None if h._na(v) else float(v) for v in columns_df[col].tolist()]

    def txt(col: str, coalesce: bool = False) -> list[Any]:
        vals = [None if h._na(v) else v for v in columns_df[col].tolist()]
        return ["" if (coalesce and v is None) else v for v in vals]

    n = num("n")
    n_missing = num("n_missing")
    rows = [None if a is None or b is None else a + b for a, b in zip(n, n_missing, strict=True)]
    pct = [
        None if r is None or m is None else (r_round(100 * m / r, 1) if r > 0 else None)
        for r, m in zip(rows, n_missing, strict=True)
    ]

    def rnd(col: str) -> list[float | None]:
        return [None if v is None or math.isnan(v) else r_round(v, 3) for v in num(col)]

    desc = pd.DataFrame(
        {
            "source_file": _str_series(txt("source_file")),
            "Column": _str_series(txt("column_name")),
            "Representation": _str_series(txt("representation")),
            "Level": _str_series(txt("measurement_level", True)),
            "Concept": _str_series(txt("concept", True)),
            "Role": _str_series(txt("role", True)),
            "Unit": _str_series(txt("unit", True)),
            "Rows": pd.Series(rows, dtype="float64").astype("Int64"),
            "% Missing": pd.Series(pct, dtype="float64"),
            "N Unique": pd.Series(num("n_unique"), dtype="float64").astype("Int64"),
            "Mean": pd.Series(rnd("mean"), dtype="float64"),
            "SD": pd.Series(rnd("sd"), dtype="float64"),
            "Min": pd.Series(rnd("min"), dtype="float64"),
            "Max": pd.Series(rnd("max"), dtype="float64"),
        }
    )
    cols = desc["Column"].tolist()
    order = sorted(
        range(len(desc)),
        key=lambda i: (
            pct[i] is None,
            -(pct[i] or 0.0),
            h._c_key(None if h._na(cols[i]) else cols[i]),
        ),
    )
    desc = desc.iloc[order].reset_index(drop=True)

    n_missing_cols = sum(1 for v in n_missing if v is not None and v > 0)
    quality = [None if h._na(v) else str(v).lower() for v in columns_df["quality"].tolist()]
    empty_cols = sum(1 for q in quality if q == "empty")
    empty_note = (
        f" {empty_cols:d} column{plural(empty_cols)} {'is' if empty_cols == 1 else 'are'} "
        "empty (no values in any row); store data without empty columns."
        if empty_cols > 0
        else ""
    )
    return [
        "#### Descriptives Overview\n\nWe found "
        f"{n_missing_cols:d} column{plural(n_missing_cols)} with at least one missing value."
        f"{empty_note}",
        *(h.desc_file_tabset(desc) or []),
    ]


def _summary_table(
    all_files: pd.DataFrame,
    columns_df: pd.DataFrame | None,
    n_columns: int,
    ex: dict[str, Any],
    paper: Any,
) -> pd.DataFrame:
    n = len(all_files)
    af_pid = h._col(all_files, "paper_id")
    if n_columns > 0 and columns_df is not None:
        cpid = [None if h._na(v) else v for v in columns_df["paper_id"].tolist()]
        rep = [None if h._na(v) else v for v in columns_df["representation"].tolist()]
        counts: dict[tuple[Any, Any], int] = {}
        for k in zip(cpid, rep, strict=True):
            counts[k] = counts.get(k, 0) + 1
        keys = sorted(counts, key=lambda k: (h._c_key(k[0]), h._c_key(k[1])))
        pids = h._unique([k[0] for k in keys])
        reps = h._unique([k[1] for k in keys])
        wide: dict[str, pd.Series] = {"paper_id": _str_series(pids)}
        for r in reps:
            wide[f"col_{'NA' if r is None else r}"] = pd.Series(
                [counts.get((p, r), 0) for p in pids], dtype="Int64"
            )
        coltype_wide = pd.DataFrame(wide)
    else:
        coltype_wide = pd.DataFrame({"paper_id": _str_series([_pid(paper, all_files)])})

    if af_pid is None:
        raise ValueError("object 'paper_id' not found")
    # every tabular data file, a trial-level one too (it is checked like the others)
    k1, v1 = _summarise_by(af_pid, list(ex["is_tab"]), sum)
    data_file_n = _frame_by("data_file_n", k1, v1)
    if n_columns > 0 and columns_df is not None:
        cpid = [None if h._na(v) else v for v in columns_df["paper_id"].tolist()]
        k2, v2 = _summarise_by(cpid, [1] * len(cpid), len)
        column_n = _frame_by("column_n", k2, v2)
        quality = [
            None if h._na(v) else str(v).lower() == "empty" for v in columns_df["quality"].tolist()
        ]
        k3, v3 = _summarise_by(cpid, quality, lambda v: sum(1 for x in v if x))
        empty_n = _frame_by("empty_col_n", k3, v3)
    else:
        column_n = _frame_by("column_n", [], [])
        empty_n = _frame_by("empty_col_n", [], [])
    # no rows left (every file was an archive that could not be opened): every paper's id (#703)
    ids = h._unique(af_pid) if n > 0 else _pids_all(paper, all_files)
    st = pd.DataFrame({"paper_id": _str_series(ids)})
    for y in (data_file_n, column_n, empty_n, coltype_wide):
        st = _left_join(st, y)
    for c in ("data_file_n", "column_n", "empty_col_n"):
        st[c] = st[c].astype("Int64").fillna(0)
    return st


# -----------------------------------------------------------------------------
# DATA VALIDATION
# -----------------------------------------------------------------------------


def _validate(
    previews: dict[str, pd.DataFrame],
    scale_blocks: dict[str, list[list[int]]],
    structure_df: pd.DataFrame,
    columns_df: pd.DataFrame | None,
    plot_distributions: bool,
    max_facets: int,
    careless: bool = False,
    rds_workspace_files: Sequence[Any] = (),
    r_object_files: Mapping[Any, Mapping[str, Any]] | None = None,
    n_tabular_all: int = 0,
    n_sampled_out: int = 0,
    n_alike_disk: int = 0,
    paper_ids: Sequence[Any] = (),
) -> dict[str, Any]:
    from metacheck._r import bind_rows
    from metacheck.module import get_prev_outputs

    labels_df = get_prev_outputs("codebook_check", "table")
    sp = h.dv_spreadsheet_findings(structure_df)
    sp_df: pd.DataFrame = sp["findings"]
    n_sp_files = sp["n_files"]
    # File-level findings, like the spreadsheet ones, made from the raw files: a
    # space-separated .csv reads as one column of text and never yields a usable
    # preview to check; an .rds workspace is one readRDS() cannot open
    sc_df = h.dv_space_csv_findings(structure_df)
    rds_df = h.dv_rds_workspace_findings(rds_workspace_files)
    r_obj_df = h.dv_r_object_findings(r_object_files or {})

    if not previews:
        # The early return for a repository with no readable tabular data (all code/PDFs/
        # images, or every data file unreadable or not a usable table): it skips the
        # data-quality checks, but gives the same shape as the main return, with the file-
        # level findings (spreadsheet formatting, space-separated .csv, .rds workspaces,
        # R objects that are not tables).
        text = "We found no readable tabular data files to validate."
        file_findings = bind_rows([sp_df, sc_df, rds_df, r_obj_df]).reset_index(drop=True)
        if len(sp_df) > 0:
            text = f"{text} {h.dv_spreadsheet_summary_text(sp_df, n_sp_files)}"
        if len(sc_df) > 0:
            text = f"{text} {h.dv_space_csv_summary_text(sc_df)}"
        if len(r_obj_df) > 0:
            text = f"{text} {h.dv_r_object_summary_text(r_obj_df)}"
        dv_report: list[Any] = []
        if len(sp_df) > 0:
            dv_report += h.dv_spreadsheet_report(sp_df, n_sp_files)
        if len(sc_df) > 0:
            dv_report += ["#### Space-separated .csv files", h.dv_space_csv_summary_text(sc_df)]
        if len(r_obj_df) > 0:
            dv_report += ["#### R files that are not tables", h.dv_r_object_summary_text(r_obj_df)]
        sp_files_by_paper, sp_flagged_by_paper = _spreadsheet_counts(structure_df, sp_df)
        ids = h._unique([None if h._na(v) else v for v in paper_ids])
        dv_summary = pd.DataFrame({"paper_id": _str_series(ids)})
        for y in (sp_files_by_paper, sp_flagged_by_paper):
            dv_summary = _left_join(dv_summary, y)
        for c in ("spreadsheet_file_n", "spreadsheet_flagged_file_n"):
            dv_summary[c] = dv_summary[c].astype("Int64").fillna(0)
        dv_summary["flagged_n"] = pd.Series([0] * len(ids), dtype="Int64")
        # Yellow also when tabular data files were found but none could be read: not one
        # column was checked, so green (the light for having found and fetched the files)
        # would read as "the data passed" (metacheck #480). With no data files at all there
        # is nothing to check, and the light stays as it is.
        return {
            "findings": file_findings,
            "qualtrics": pd.DataFrame(),
            "summary_table": dv_summary,
            "traffic_light": "yellow" if len(file_findings) > 0 or n_tabular_all > 0 else "na",
            "summary_text": text,
            "report": dv_report,
        }

    labels = _label_lookup(labels_df)

    # -- 2. per-column checks ------------------------------------------------------
    findings, plot_specs = _column_findings(previews, labels, columns_df)

    # -- 2a. demographics ------------------------------------------------------------
    demo_df = _demographics(previews, columns_df)

    # -- 2a2. Qualtrics metadata -------------------------------------------------------
    from metacheck.datacheck.checks import data_check_is_qualtrics

    qualtrics_specs = []
    for file, df in previews.items():
        if df is None or df.shape[1] == 0 or not data_check_is_qualtrics(df):
            continue
        s = h.dv_qualtrics_summary(df)
        s["source_file"] = file
        qualtrics_specs.append(s)

    # -- 2b. careless responding -------------------------------------------------------
    car = _careless(previews, columns_df, labels_df, scale_blocks, careless=careless)
    careless_df: pd.DataFrame = car["careless"]

    findings_df = _findings_df(findings)
    findings_df = bind_rows([findings_df, sp_df, sc_df, rds_df, r_obj_df]).reset_index(drop=True)
    n_columns = (
        len(columns_df) if columns_df is not None else sum(d.shape[1] for d in previews.values())
    )
    col_mask = [not h._na(v) for v in findings_df["column"].tolist()]
    column_findings = findings_df.loc[col_mask].reset_index(drop=True)
    cf_src = [None if h._na(v) else v for v in column_findings["source_file"].tolist()]
    cf_col = [None if h._na(v) else v for v in column_findings["column"].tolist()]
    cf_chk = [None if h._na(v) else v for v in column_findings["check"].tolist()]
    cf_keys = [
        f"{h._dquote_free(s)} {h._dquote_free(c)}" for s, c in zip(cf_src, cf_col, strict=True)
    ]
    n_flagged = len(set(cf_keys))

    # per-paper counts
    file_to_paper: dict[Any, Any] = {}
    if columns_df is not None and len(columns_df) > 0:
        for src_f, p in zip(
            columns_df["source_file"].tolist(), columns_df["paper_id"].tolist(), strict=True
        ):
            key_f = None if h._na(src_f) else src_f
            if key_f not in file_to_paper:
                file_to_paper[key_f] = None if h._na(p) else p
    if n_columns > 0 and columns_df is not None:
        cpid = [None if h._na(v) else v for v in columns_df["paper_id"].tolist()]
        k, v = _summarise_by(cpid, [1] * len(cpid), len)
        column_n_dv = _frame_by("column_n", k, v)
    else:
        column_n_dv = _frame_by("column_n", [], [])
    if len(column_findings) > 0:
        k, v = _summarise_by([file_to_paper.get(s) for s in cf_src], cf_keys, lambda x: len(set(x)))
        flagged_by_paper = _frame_by("flagged_n", k, v)
    else:
        flagged_by_paper = _frame_by("flagged_n", [], [])
    sp_files_by_paper, sp_flagged_by_paper = _spreadsheet_counts(structure_df, sp_df)

    # per-check tally (distinct columns per check, most first; ties by name, C locale)
    distinct = h._unique(list(zip(cf_src, cf_col, cf_chk, strict=True)))
    tally: dict[Any, int] = {}
    for _, _, c in distinct:
        tally[c] = tally.get(c, 0) + 1
    check_counts = sorted(
        sorted(tally.items(), key=lambda kv: h._c_key(kv[0])), key=lambda kv: -kv[1]
    )

    # -- 3. traffic light ------------------------------------------------------------
    frac = n_flagged / n_columns if n_columns > 0 else 0
    dv_tl = "green" if n_flagged == 0 else "yellow" if frac < 0.25 else "red"
    if len(careless_df) > 0 and dv_tl == "green":
        dv_tl = "yellow"
    if len(sp_df) > 0 and dv_tl == "green":
        dv_tl = "yellow"
    # Same for a .csv separated by spaces, whose columns could not be checked, for an
    # .rds file that readRDS() cannot open, and for an R file whose table lies inside
    # another object or that needs an R package that is not installed (#826).
    if len(sc_df) > 0 and dv_tl == "green":
        dv_tl = "yellow"
    if len(rds_df) > 0 and dv_tl == "green":
        dv_tl = "yellow"
    if len(r_obj_df) > 0 and dv_tl == "green":
        dv_tl = "yellow"

    # -- 4. report ------------------------------------------------------------------
    if n_flagged == 0:
        dv_text = (
            f"We ran automated data-quality checks on {n_columns:d} column{plural(n_columns)} "
            "and found no issues."
        )
    else:
        parts = []
        for chk, n in check_counts:
            phrase = _CHECK_PHRASE.get(chk, f"flagged by {h._dquote_free(chk).lower()}")
            parts.append(f"{n:d} column{plural(n)} {phrase}")
        dv_text = (
            f"We ran automated data-quality checks on {n_columns:d} column{plural(n_columns)}; "
            f"{n_flagged:d} column{plural(n_flagged)} {'has' if n_flagged == 1 else 'have'} "
            f"at least one potential issue ({'; '.join(parts)})."
        )
    if len(careless_df) > 0:
        n_car = len(careless_df)
        n_short = sum(1 for v in careless_df["short_scale_only"].tolist() if is_true(v))
        dv_text += (
            f" {n_car:d} survey respondent{plural(n_car)} {'was' if n_car == 1 else 'were'} "
            "flagged for possible careless responding"
            + (
                f" ({n_short:d} of them only via short-scale straightlining, which can be "
                "normal answering)"
                if n_short > 0
                else ""
            )
            + "."
        )
    if len(demo_df) > 0:
        from metacheck._r import r_sorted

        kinds = r_sorted(h._unique(h._col(demo_df, "demographic") or []))
        dv_text += (
            f" We detected demographic column{plural(len(kinds))} for "
            f"{', '.join(k[:1].upper() + k[1:] for k in kinds)}."
        )
    if qualtrics_specs:
        n_q = len(qualtrics_specs)
        n_drop = sum(int(s.get("n_drop") or 0) for s in qualtrics_specs)
        dv_text += (
            f" {n_q:d} file{plural(n_q)} {'is' if n_q == 1 else 'are'} a Qualtrics survey export"
            + (
                f" ({n_drop:d} row{plural(n_drop)} "
                + (
                    "looks like a preview or unfinished response"
                    if n_drop == 1
                    else "look like previews or unfinished responses"
                )
                + " to review)"
                if n_drop > 0
                else ""
            )
            + "."
        )
    if len(sp_df) > 0:
        dv_text = f"{dv_text} {h.dv_spreadsheet_summary_text(sp_df, n_sp_files)}"
    if len(sc_df) > 0:
        dv_text = f"{dv_text} {h.dv_space_csv_summary_text(sc_df)}"
    if len(rds_df) > 0:
        dv_text = f"{dv_text} {h.dv_rds_workspace_summary_text(rds_df)}"
    if len(r_obj_df) > 0:
        dv_text = f"{dv_text} {h.dv_r_object_summary_text(r_obj_df)}"

    report: list[Any] = [
        _dv_intro(is_true(careless)),
        f"We examined {n_columns:d} column{plural(n_columns)} across {len(previews):d} data "
        f"table{plural(len(previews))}.",
    ]
    if n_sampled_out > 0:
        report.append(
            f"Not every file was opened: {n_sampled_out:d} file{plural(n_sampled_out)} "
            f"belong{'s' if n_sampled_out == 1 else ''} to groups of many similar files in one "
            "folder, and opening all of them would take too long. We opened a sample of each "
            "group; the column counts and the traffic light are based on the files opened."
        )
    if n_alike_disk > 0:
        report.append(
            f"Not every file was read in full: {n_alike_disk:d} file{plural(n_alike_disk)} "
            f"belong{'s' if n_alike_disk == 1 else ''} to groups of many files with the same columns "
            "and a similar size, and reading all of them would take too long. We read a sample of "
            "each group; the column counts and the traffic light are based on the files read."
        )
    all_issue = bind_rows([column_findings, sp_df, sc_df]).reset_index(drop=True)
    if len(all_issue) > 0:
        report.extend(_issues_section(all_issue))
    if plot_specs and _eq_true(plot_distributions):
        if h.plotting_available():
            report.extend(
                [
                    "#### Distributions",
                    h.data_validate_dist_facets(plot_specs, max_facets=max_facets),
                ]
            )
        else:
            report.append("*Install the `matplotlib` package to see the distribution histograms.*")
    if qualtrics_specs:
        report.extend(h.dv_qualtrics_report(qualtrics_specs, len(previews)))
    if len(sp_df) > 0:
        report.extend(h.dv_spreadsheet_report(sp_df, n_sp_files))
    report.extend(car["report"])

    # -- 5. summary table --------------------------------------------------------------
    ids = h._unique(
        [None if h._na(v) else v for v in column_n_dv["paper_id"].tolist()]
        + [None if h._na(v) else v for v in sp_files_by_paper["paper_id"].tolist()]
    )
    if not ids:
        # (R: %empty_or% .pid(columns_df), the run's first paper)
        ids = [None if h._na(v) else v for v in list(paper_ids)[:1]]
    dv_summary = pd.DataFrame({"paper_id": _str_series(ids)})
    for y in (column_n_dv, flagged_by_paper, sp_files_by_paper, sp_flagged_by_paper):
        dv_summary = _left_join(dv_summary, y)
    for c in ("column_n", "flagged_n", "spreadsheet_file_n", "spreadsheet_flagged_file_n"):
        dv_summary[c] = dv_summary[c].astype("Int64").fillna(0)

    if qualtrics_specs:
        qualtrics_df = pd.DataFrame(
            {
                "source_file": _str_series([s["source_file"] for s in qualtrics_specs]),
                "n_rows": pd.Series([s["n_rows"] for s in qualtrics_specs], dtype="Int64"),
                "n_drop": pd.Series([s["n_drop"] for s in qualtrics_specs], dtype="Int64"),
                "median_seconds": pd.Series(
                    [s["median_seconds"] for s in qualtrics_specs], dtype="float64"
                ),
                "n_fast": pd.Series([s["n_fast"] for s in qualtrics_specs], dtype="Int64"),
                "date_min": _str_series([s["date_min"] for s in qualtrics_specs]),
                "date_max": _str_series([s["date_max"] for s in qualtrics_specs]),
                "pii_fields": _str_series([", ".join(s["pii_fields"]) for s in qualtrics_specs]),
            }
        )
    else:
        qualtrics_df = pd.DataFrame()

    return {
        "findings": findings_df,
        "careless": careless_df,
        "demographics": demo_df,
        "qualtrics": qualtrics_df,
        "summary_table": dv_summary,
        "traffic_light": dv_tl,
        "summary_text": dv_text,
        "report": report,
    }


def _spreadsheet_counts(
    structure_df: pd.DataFrame | None, sp_df: pd.DataFrame
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Per paper: spreadsheets examined, and spreadsheets with a finding."""
    xl_rows = h._spreadsheet_rows(structure_df)
    if xl_rows:
        assert structure_df is not None
        spid = h._col(structure_df, "paper_id") or [None] * len(structure_df)
        k, v = _summarise_by([spid[i] for i in xl_rows], [1] * len(xl_rows), len)
        sp_files_by_paper = _frame_by("spreadsheet_file_n", k, v)
    else:
        sp_files_by_paper = _frame_by("spreadsheet_file_n", [], [])
    sp_file_to_paper: dict[Any, Any] = {}
    if structure_df is not None and len(structure_df) > 0:
        for nm_f, p in zip(
            h._col(structure_df, "source_file") or h._col(structure_df, "file_name") or [],
            h._col(structure_df, "paper_id") or [],
            strict=False,
        ):
            if nm_f not in sp_file_to_paper:
                sp_file_to_paper[nm_f] = p
    if len(sp_df) > 0:
        sp_src = h._col(sp_df, "source_file") or []
        k, v = _summarise_by(
            [sp_file_to_paper.get(s) for s in sp_src], sp_src, lambda x: len(set(x))
        )
        sp_flagged_by_paper = _frame_by("spreadsheet_flagged_file_n", k, v)
    else:
        sp_flagged_by_paper = _frame_by("spreadsheet_flagged_file_n", [], [])
    return sp_files_by_paper, sp_flagged_by_paper


def _label_lookup(labels_df: Any) -> dict[tuple[Any, Any], Any]:
    """``label_of()``: (source_file, column_name) -> documented label (first hit)."""
    if not isinstance(labels_df, pd.DataFrame) or not all(
        c in labels_df.columns for c in ("source_file", "column_name", "label")
    ):
        return {}
    status = h._col(labels_df, "label_status")
    if status is None:
        return {}
    out: dict[tuple[Any, Any], Any] = {}
    for s, c, lbl, st in zip(
        h._col(labels_df, "source_file") or [],
        h._col(labels_df, "column_name") or [],
        h._col(labels_df, "label") or [],
        status,
        strict=True,
    ):
        if st in ("labelled", "llm") and (s, c) not in out:
            out[(s, c)] = lbl
    return out


def _cols_of_table(
    columns_df: pd.DataFrame | None, fields: tuple[str, ...]
) -> Callable[[Any, list[str]], list[dict[str, Any]] | None]:
    """``cols_of_table()``: the rows of ``columns_df`` that describe the columns of one table,
    in the order of that table's columns, as dicts of *fields*.

    They are looked up once for a table and then used by position, so that two columns with
    one name each get their own row (by name, the second column got the row of the first);
    when the rows are not one per column in the same order, each column gets the first row of
    its name. ``None`` without a column table.
    """
    by_file: dict[Any, list[dict[str, Any]]] = {}
    if columns_df is not None and all(
        c in columns_df.columns for c in ("source_file", "column_name")
    ):
        cols = {f: h._col(columns_df, f) or [None] * len(columns_df) for f in fields}
        for i, (s, c) in enumerate(
            zip(
                h._col(columns_df, "source_file") or [],
                h._col(columns_df, "column_name") or [],
                strict=True,
            )
        ):
            by_file.setdefault(s, []).append({"column_name": c, **{f: cols[f][i] for f in fields}})

    def of(file: Any, names: list[str]) -> list[dict[str, Any]] | None:
        if columns_df is None:
            return None
        rows = by_file.get(file, [])
        if [r["column_name"] for r in rows] == names:
            return rows
        first: dict[Any, dict[str, Any]] = {}
        for r in rows:
            first.setdefault(r["column_name"], r)
        return [first.get(nm, {}) for nm in names]

    return of


def _column_findings(
    previews: dict[str, pd.DataFrame],
    labels: dict[tuple[Any, Any], Any],
    columns_df: pd.DataFrame | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    from metacheck.datacheck.checks import (
        data_check_case_issues,
        data_check_colname,
        data_check_colname_collisions,
        data_check_empty,
        data_check_numeric_in_text,
        data_check_pii_freetext,
        data_check_pii_geo,
        data_check_pii_name,
        data_check_pii_values,
        data_check_spss_filter,
        data_check_whitespace,
    )

    findings: list[dict[str, Any]] = []
    plot_specs: list[dict[str, Any]] = []
    cols_of_table = _cols_of_table(columns_df, ("needs_package", "utf8_repaired"))
    for file, df in previews.items():
        if df is None or df.shape[1] == 0:
            continue
        names = [str(c) for c in df.columns]
        coll = data_check_colname_collisions(names)
        file_cols = cols_of_table(file, names)
        # by position: df[[name]] is the first column of that name, so the second of two
        # columns with one name was never checked
        for j, col in enumerate(names):
            x = df.iloc[:, j]
            lbl = labels.get((file, col))
            fc = file_cols[j] if file_cols is not None else {}
            finds: dict[str, str] = {}
            numeric = _is_numeric_vec(x)
            if numeric:
                import numpy as np

                vals = pd.to_numeric(x, errors="coerce").astype("float64").to_numpy()
                v = vals[~np.isnan(vals)]
                if v.size >= 4 and np.unique(v).size > 1:
                    plot_specs.append(
                        {
                            "file": file,
                            "col": col,
                            "values": v[:5000].tolist(),
                            "lower": None,
                            "upper": None,
                        }
                    )
            else:
                nt = data_check_numeric_in_text(x)
                if nt["problem"]:
                    finds["Numeric as text"] = nt["message"]
                else:
                    cc = data_check_case_issues(x)
                    if cc["problem"]:
                        finds["Case issues"] = cc["message"]
                ws = data_check_whitespace(x)
                if ws["problem"]:
                    finds["Whitespace"] = ws["message"]
            emp = data_check_empty(x)
            if emp["problem"]:
                finds["Empty column"] = emp["message"]
            fl = data_check_spss_filter(col, x)
            if fl["problem"]:
                finds["SPSS filter variable"] = fl["message"]
            cn = data_check_colname(col)
            if cn["problem"]:
                finds["Problematic column name"] = cn["message"]
            if coll.get(col) is not None:
                finds["Colliding column names"] = coll[col]
            # Values that need an R package to be read: anyone without that package cannot
            # use the file, so it is a reproducibility problem
            # (Lakens/tue_datamanager_check#4, item 8a).
            pkg_need = fc.get("needs_package")
            if pkg_need is not None and not h._na(pkg_need) and str(pkg_need) != "":
                finds["Needs an R package"] = (
                    f"This column holds values of type {pkg_need}, so the file cannot be read "
                    "without that package. metacheck read the plain stored numbers to "
                    "continue. Share the data in an open format such as CSV, with this column "
                    "as plain numbers or text."
                )
            n_enc = fc.get("utf8_repaired")
            if n_enc is not None and not h._na(n_enc) and n_enc > 0:
                n_enc = int(n_enc)
                finds["Mixed encoding"] = (
                    f"{n_enc:d} value{plural(n_enc)} {'is' if n_enc == 1 else 'are'} not valid "
                    "UTF-8 (bytes from a legacy encoding such as Latin-1/Windows-1252, e.g. a "
                    "mis-encoded accent or apostrophe); metacheck re-interpreted "
                    f"{'it' if n_enc == 1 else 'them'} as Latin-1 to continue. Such characters "
                    "corrupt silently when the file is opened on another system. Re-save the "
                    "file with UTF-8 encoding: in Excel use 'Save As > CSV UTF-8 (Comma "
                    'delimited)\'; in R, write.csv(..., fileEncoding = "UTF-8"); in SPSS, '
                    "'Save as type: CSV' with Encoding 'UTF-8'."
                )
            pv = data_check_pii_values(x)
            if pv["problem"]:
                finds["Personal info (values)"] = pv["message"]
            # with the values, which confirm a word such as "phone" or "ip" (#648)
            pn = data_check_pii_name(col, x)
            if pn["problem"]:
                finds["Personal info (column name)"] = pn["message"]
            pg = data_check_pii_geo(col, x, sibling_names=names)
            if pg["problem"]:
                finds["Geographic coordinates"] = pg["message"]
            if not numeric:
                pf = data_check_pii_freetext(x)
                if pf["problem"]:
                    finds["Free-text (may hold PII)"] = pf["message"]
            for chk, detail in finds.items():
                findings.append(
                    {
                        "source_file": file,
                        "column": col,
                        "label": lbl,
                        "check": chk,
                        "detail": detail,
                    }
                )
    return findings, plot_specs


def _findings_df(findings: list[dict[str, Any]]) -> pd.DataFrame:
    cols = ("source_file", "column", "label", "check", "detail")
    return pd.DataFrame({c: pd.Series([f.get(c) for f in findings], dtype="string") for c in cols})


def _demographics(
    previews: dict[str, pd.DataFrame], columns_df: pd.DataFrame | None
) -> pd.DataFrame:
    from metacheck.datacheck.checks import data_check_demographic

    tagged = columns_df is not None and all(
        c in columns_df.columns for c in ("source_file", "column_name", "concept")
    )
    cols_of_table = _cols_of_table(columns_df if tagged else None, ("concept",))
    rows = []
    for file, df in previews.items():
        if df is None or df.shape[1] == 0:
            continue
        names = [str(c) for c in df.columns]
        file_cols = cols_of_table(file, names)
        for j, col in enumerate(names):
            if file_cols is not None:
                v = file_cols[j].get("concept")
                kind = None if v is None or h._na(v) or v == "" else v
            else:
                kind = data_check_demographic(col, df.iloc[:, j])
            if kind is not None and kind not in ("age", "gender", "race"):
                kind = None
            if kind is not None:
                rows.append((file, col, kind))
    return pd.DataFrame(
        {
            "source_file": _str_series([r[0] for r in rows]),
            "column": _str_series([r[1] for r in rows]),
            "demographic": _str_series([r[2] for r in rows]),
        }
    )


def _careless(
    previews: dict[str, pd.DataFrame],
    columns_df: pd.DataFrame | None,
    labels_df: Any,
    scale_blocks: dict[str, list[list[int]]] | None = None,
    *,
    careless: bool = False,
) -> dict[str, Any]:
    """Careless-responding scores per file; *scale_blocks* are the blocks _facets()
    found in each preview (they are detected again where missing)."""
    from metacheck._r import bind_rows, grep
    from metacheck.datacheck.checks import (
        _detect_scale_blocks,
        _scale_block_range,
        _scale_name_prefix,
    )

    avail = h._careless_available()
    specs: list[pd.DataFrame] = []
    n_files = 0
    scored = 0
    skipped = 0
    roles_ok = columns_df is not None and all(
        c in columns_df.columns for c in ("source_file", "column_name", "role")
    )
    lab_ok = isinstance(labels_df, pd.DataFrame) and all(
        c in labels_df.columns for c in ("source_file", "column_name", "scale")
    )
    for file, df in previews.items() if is_true(careless) else ():
        if df is None or df.shape[1] < h.DV_CARELESS_MIN_ITEMS or len(df) < h.DV_CARELESS_MIN_ROWS:
            skipped += 1
            continue
        known = (scale_blocks or {}).get(file)
        blocks = known if known is not None else _detect_scale_blocks(df)
        # Only blocks of at least DV_CARELESS_MIN_ITEMS items can flag anyone (the
        # straightlining floor is that many items -- see dv_careless_block()), so the
        # minimum applies to each BLOCK; a file whose blocks are all shorter is not counted
        # as screened (metacheck #480).
        blocks = [b for b in blocks if len(b) >= h.DV_CARELESS_MIN_ITEMS]
        if not blocks:
            skipped += 1
            continue
        names = [str(c) for c in df.columns]
        id_col = None
        if roles_ok:
            assert columns_df is not None
            idc = [
                c
                for s, c, r in zip(
                    h._col(columns_df, "source_file") or [],
                    h._col(columns_df, "column_name") or [],
                    h._col(columns_df, "role") or [],
                    strict=True,
                )
                if s == file and r == "identifier"
            ]
            idc = [c for c in idc if c in names]
            if idc:
                id_col = idc[0]
        if id_col is None:
            hit = grep(_ID_COL_RE, names, perl=True)
            if hit:
                id_col = names[hit[0]]
        if id_col is None:
            skipped += 1
            continue
        n_files += 1
        if not avail:
            skipped += 1
            continue
        scored += 1
        ids = h.col_chr(df, names.index(id_col))  # df[[id_col]]: the first of that name
        for cols in blocks:
            block = df.iloc[:, list(cols)]
            scale = _scale_block_range(block)
            prefix = _scale_name_prefix(names[cols[0]])
            if lab_ok:
                block_names = {names[j] for j in cols}
                for s, c, sc in zip(
                    h._col(labels_df, "source_file") or [],
                    h._col(labels_df, "column_name") or [],
                    h._col(labels_df, "scale") or [],
                    strict=True,
                ):
                    if s == file and c in block_names and sc is not None and sc != "":
                        prefix = sc
                        break
            try:
                res = h.dv_careless_block(block, ids, scale, prefix)
            except Exception:
                res = None
            if res is not None and len(res) > 0:
                res["source_file"] = _str_series([file] * len(res))
                specs.append(res)
    note = None
    if n_files > 0 and not avail:
        note = (
            # R: "%d file%s contain" (UPSTREAM_ISSUES U82)
            f"{n_files:d} file{plural(n_files)} contain{'s' if n_files == 1 else ''} survey data "
            "with an identifier, but careless-response checks were skipped because the "
            "`careless` package is not "
            'installed. Install it with `install.packages("careless")` to screen for '
            "straightlining and other careless responding."
        )
    if specs:
        block_df = bind_rows(specs).reset_index(drop=True)
    else:
        block_df = pd.DataFrame(
            {
                "source_file": _str_series([]),
                "scale": _str_series([]),
                "respondent": _str_series([]),
                "longstring": pd.Series([], dtype="Int64"),
                "irv": pd.Series([], dtype="float64"),
                "reason": _str_series([]),
                "n_items": pd.Series([], dtype="Int64"),
                "straight_cut": pd.Series([], dtype="Int64"),
                "scale_range": _str_series([]),
            }
        )
    careless_df = h.dv_careless_by_respondent(block_df)

    report: list[Any] = []
    if len(careless_df) > 0:
        from metacheck.report import scroll_table

        n_car = len(careless_df)
        short = [is_true(v) for v in careless_df["short_scale_only"].tolist()]
        n_short = sum(short)
        car_tbl = pd.DataFrame(
            {
                "Respondent": careless_df["respondent"],
                "Blocks flagged": careless_df["n_blocks_flagged"],
                "Scales": careless_df["scales"],
                "Longest run": careless_df["threshold"],
                "Short-scale only": _str_series(["yes" if s else "no" for s in short]),
            }
        )
        report = [
            "#### Careless Responding",
            # R: "%d distinct respondent%s were" and "**%d were flagged" (UPSTREAM_ISSUES U82)
            f"{n_car:d} distinct respondent{plural(n_car)} {'was' if n_car == 1 else 'were'} "
            "flagged for **straightlining**: giving the same answer for at least 80% of the "
            "items in a multi-item scale of "
            f"{h.DV_CARELESS_MIN_ITEMS:d} items or more. One respondent can be flagged in several "
            "scales; the table below is **one row per person**, and the *Longest run* column "
            "gives the run that triggered the strongest flag, so you can check it against the "
            "raw data.",
        ]
        if n_short > 0:
            report.append(
                f"Of these, **{n_short:d} {'was' if n_short == 1 else 'were'} flagged *only* by "
                "short-scale straightlining** (a "
                f"run of identical answers on a scale of {h.DV_SHORT_SCALE_MAX:d} items or "
                "fewer). On a short, one-directional scale, answering consistently is often "
                "normal, coherent responding rather than carelessness — treat these as weak "
                "signals and inspect the actual responses before excluding anyone."
            )
        report += [
            "These are prompts to inspect those rows, not definitive judgements.",
            scroll_table(car_tbl, maxrows=20),
            h.dv_careless_coverage_text(scored, skipped),
        ]
    elif note is not None:
        report = ["#### Careless Responding", note]
    elif scored > 0 or skipped > 0:
        report = [
            "#### Careless Responding",
            f"No respondent was flagged for straightlining in the {scored:d} file"
            f"{plural(scored)} that could be screened."
            if scored > 0
            else "No file could be screened for careless responding.",
            h.dv_careless_coverage_text(scored, skipped),
        ]
    return {"careless": careless_df, "report": report}


def _issues_section(all_issue: pd.DataFrame) -> list[Any]:
    from metacheck.report import scroll_table

    src = [None if h._na(v) else v for v in all_issue["source_file"].tolist()]
    col = [None if h._na(v) else v for v in all_issue["column"].tolist()]
    lbl = [None if h._na(v) else v for v in all_issue["label"].tolist()]
    chk = [None if h._na(v) else v for v in all_issue["check"].tolist()]
    det = [None if h._na(v) else v for v in all_issue["detail"].tolist()]
    # a space-separated .csv has neither a column nor a sheet: its cell reads "(whole file)"
    display = [
        c if c is not None else l_ if l_ is not None else "(whole file)"
        for c, l_ in zip(col, lbl, strict=True)
    ]
    order = sorted(range(len(src)), key=lambda i: (h._c_key(src[i]), h._c_key(display[i])))
    groups: dict[tuple[Any, Any], list[int]] = {}
    for i in order:
        groups.setdefault((src[i], display[i]), []).append(i)
    files, cols, issues = [], [], []
    for (s, d), idx in groups.items():
        files.append(s)
        cols.append(d)
        issues.append(h.dv_issue_cell([chk[i] for i in idx], [det[i] for i in idx]))
    tbl = pd.DataFrame(
        {"File": _str_series(files), "Column": _str_series(cols), "Issues": _str_series(issues)}
    )
    n = len(tbl)
    note = _PII_NOTE if any(c in _PII_CHECKS for c in chk) else ""
    return [
        "#### Issues Identified",
        f"{n:d} file/column combination{plural(n)} {'has' if n == 1 else 'have'} at least one "
        f"issue.{note}",
        scroll_table(tbl, maxrows=20, escape=False),
    ]
