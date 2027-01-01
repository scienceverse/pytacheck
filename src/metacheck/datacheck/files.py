"""data_check helpers, part 1: files.

Port of ``R/data_check_helpers.R`` (from the top of the file through
``.read_rdata_isolated()``, ``rscript_path()`` and ``.detect_likert_scale()``):

* file classification -- :func:`data_classify_files`, :func:`data_format`,
  ``.is_r_package_file()``, ``.data_doc_role()`` and the extension registry;
* manifests -- :func:`data_is_manifest`, ``.data_check_write_manifest()`` and
  :func:`manifest_merge` (written in jsonlite's layout);
* study grouping -- :func:`data_group_llm`, :func:`data_study_roster` and the
  deterministic ``.data_group_*`` passes;
* text classification -- :func:`text_peek`, :func:`txt_classify_content` and
  the delimiter / header sniffers;
* reading data files -- :func:`data_read_head` (fread-, readxl-, readODS-,
  haven- and readRDS-faithful readers live in the ``_files_*`` submodules).

Data frames read from files follow these conventions (R -> pandas):
character -> ``string``; integer -> ``Int64``; double -> ``float64``;
logical -> ``boolean``; factor -> ``category``; ``Date``/``IDate`` ->
``object`` column of :class:`datetime.date`; ``POSIXct`` -> UTC
``datetime64`` (converted to the column's ``tzone`` when R had one);
bit64 ``integer64`` -> ``Int64``. Known limits of these types: a ``Date``
holds whole days, so a fractional R ``Date`` (an SPSS date carrying a time of
day) is floored and a date outside years 1-9999 becomes ``None``; an ODS
date-time outside pandas' ``Timestamp`` range (years 1677-2262) becomes
``NaT``. So out-of-range values count as missing here, and fractional dates
on the same day count as one distinct value (R's ``unique()`` tells them
apart, although its ``as.character()`` shows the floored day too). Per-column
R attributes that matter
downstream (haven's ``label``, ``labels``, ``na_values``, ``na_range``,
``format.*``, ``display_width``, plus ``class``, ``tzone`` and ``units``) are
kept in ``df.attrs["col_attrs"][column]`` exactly as R's ``attributes()``
would show them after reading -- so e.g. ``head()`` on an ``.rds`` frame
drops the ``label`` of an unclassed column, as in R. ``labels`` is a list of
``(label text, code)`` pairs (R's named vector ``c(label = code)``, repeated
label texts included); pyreadstat reports SPSS/Stata value labels as
``{code: label}``, so a label set that repeats a code keeps only one of them
(haven writes such sets itself: string value labels in a ``.dta`` all get
code 0).
The per-column Latin-1 repair counts of ``.utf8_repair_df()`` are in
``df.attrs["utf8_repaired"]``.
"""

from __future__ import annotations

import copy
import datetime as dt
import functools
import json
import math
import os
import re
import shutil
import sys
import threading
import warnings
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, cast

import numpy as np
import pandas as pd

from metacheck._env import env_get
from metacheck._r.base import plural, slashed, trimws
from metacheck._r.regex import gregexpr_all, grepl, gsub, regexec, strsplit, sub
from metacheck._values import as_float, is_missing
from metacheck.datacheck._files_registry import EXT_REGISTRY
from metacheck.datacheck._strings import RAW_STRING, file_ext
from metacheck.fileinfo.category import is_readme_name

__all__ = [
    "data_classify_files",
    "data_format",
    "data_group_llm",
    "data_is_manifest",
    "data_read_head",
    "data_study_roster",
    "manifest_merge",
    "rscript_path",
    "text_peek",
    "txt_classify_content",
]

# -----------------------------------------------------------------------------
# File-type crosswalk and the extension registry
# -----------------------------------------------------------------------------

#: R: .data_check_types
_DATA_CHECK_TYPES = ("data", "code", "documentation", "materials", "output", "unknown")

#: R: .file_type_crosswalk (metacheck::file_types$type -> data_check type)
_FILE_TYPE_CROSSWALK = {
    "data": "data",
    "code": "code",
    "stats": "code",
    "exec": "materials",
    "config": "materials",
    "audio": "materials",
    "video": "materials",
    "image": "materials",
    "3D": "materials",
    "font": "materials",
    "book": "documentation",
    "slide": "documentation",
    "text": "documentation",
    "web": "documentation",
    "archive": "unknown",
    # a questionnaire saved by a survey program (Triple-S .sss, ...) is what the participant
    # saw; a Qualtrics .qsf and a LimeSurvey .lss are documentation by their own rule in
    # the registry, because parse_qsf() and parse_lss() read them as a codebook
    "survey": "materials",
    "experiment": "materials",  # PsychoPy / OpenSesame / Inquisit / E-Prime files
    "reference": "documentation",  # .bib, .csl, CITATION.cff
    "typesetting": "documentation",  # LaTeX styles and sources
}

#: R: .fixed_ext_type -- format-locked data_check type by extension
_FIXED_EXT_TYPE: dict[str, str] = {
    ext: dtype for ext, dtype, _r, _l, _m in EXT_REGISTRY if dtype is not None
}

#: R: .readable_extensions -- every extension data_read_head() can read
_READABLE_EXTENSIONS: tuple[str, ...] = tuple(ext for ext, _t, ok, _l, _m in EXT_REGISTRY if ok)

#: R: .data_check_llm_batch
_DATA_CHECK_LLM_BATCH = 50

#: R: .data_group_seed (``8675309L``)
_DATA_GROUP_SEED = 8675309

#: R: .blob_row_min_bytes
_BLOB_ROW_MIN_BYTES = 4096

#: R: .data_check_col_types
_DATA_CHECK_COL_TYPES = (
    "continuous",
    "binary",
    "categorical",
    "ordinal",
    "likert",
    "date",
    "id",
    "text",
    "continuous_comma_decimal",
    "continuous_outliers_excluded",
    "empty",
    "constant",
    "unknown",
)

#: R: .CODE_READ_FNS -- functions whose first quoted argument names a data file
_CODE_READ_FNS = "|".join(
    (
        "read_csv2?",
        r"read\.csv2?",
        "read_tsv",
        "read_delim",
        r"read\.delim",
        "read_table2?",
        r"read\.table",
        "readRDS",
        "read_rds",
        "read_excel",
        "read_xlsx",
        "read_xls",
        "read_sav",
        "read_dta",
        "read_sas",
        "read_spss",
        "fread",
        "read_json",
        "fromJSON",
        "read_feather",
        "read_parquet",
        "write_csv2?",
        r"write\.csv2?",
        "write_tsv",
        "write_delim",
        "saveRDS",
        "write_rds",
        "write_xlsx",
        "write_sav",
        "write_dta",
        "write_feather",
        "write_parquet",
        "load",
        "save",
    )
)


@functools.cache
def ext_registry() -> pd.DataFrame:
    """R's ``.ext_registry`` as a data frame (ext, data_type, readable, code_lang, mime)."""
    cols = list(zip(*EXT_REGISTRY, strict=True))
    return pd.DataFrame(
        {
            "ext": pd.Series(cols[0], dtype="string"),
            "data_type": pd.Series(cols[1], dtype="string"),
            "readable": pd.Series(cols[2], dtype="boolean"),
            "code_lang": pd.Series(cols[3], dtype="string"),
            "mime": pd.Series(cols[4], dtype="string"),
        }
    )


# -----------------------------------------------------------------------------
# small base-R helpers
# -----------------------------------------------------------------------------


def _as_list(x: Any) -> list[Any]:
    """An R vector argument as a Python list (``None`` -> empty)."""
    if x is None:
        return []
    if isinstance(x, str):
        return [x]
    if isinstance(x, pd.Series | pd.Index):
        return [None if is_missing(v) else v for v in x.tolist()]
    if isinstance(x, Iterable):
        return [None if is_missing(v) else v for v in x]
    return [None if is_missing(x) else x]


def _tolower(s: str) -> str:
    """R's ``tolower()``: ``towlower()`` per character.

    Unlike ``str.lower()`` it maps ``İ`` to ``i`` (not ``i`` + a combining dot)
    and has no final-sigma rule.
    """
    if s.isascii():
        return s.lower()
    return "".join("i" if c == "\u0130" else c.lower() for c in s)


def _toupper(s: str) -> str:
    """R's ``toupper()``: ``towupper()`` per character (``ß`` stays ``ß``)."""
    if s.isascii():
        return s.upper()
    return "".join(u if len(u := c.upper()) == 1 else c for c in s)


def _r_basename(path: str) -> str:
    """R ``basename()`` (trailing slashes are dropped first)."""
    stripped = slashed(path).rstrip("/")
    if not stripped:
        return ""
    return stripped.rsplit("/", 1)[-1]


def _r_dirname(path: str) -> str:
    """R ``dirname()``."""
    if path == "":
        return ""
    stripped = path.rstrip("/")
    if not stripped:
        return "/"
    if "/" not in stripped:
        return "."
    head = stripped.rsplit("/", 1)[0].rstrip("/")
    return head if head else "/"


def _file_ext(x: str | None) -> str | None:
    """``tools::file_ext()`` of one name: the trailing alphanumeric extension, or ``""``.

    ``None`` (``NA``) stays ``None``; a name that is not valid UTF-8 has no
    extension. Vectors go through :func:`metacheck.datacheck._strings.file_ext`,
    which also raises where R's ``substring()`` does.
    """
    if x is None:
        return None
    return file_ext([x])[0]


def _as_logical(x: Any) -> bool | None:
    """R ``as.logical()`` of one value (``None`` for NA)."""
    if is_missing(x):
        return None
    if isinstance(x, bool | np.bool_):
        return bool(x)
    if isinstance(x, int | float | np.integer | np.floating):
        return bool(x)
    if isinstance(x, str):
        if x in ("TRUE", "true", "T", "True"):
            return True
        if x in ("FALSE", "false", "F", "False"):
            return False
    return None


def _hex_float(h: str) -> float | None:
    mant, _, exp = h.partition("p")
    whole, _, frac = mant.partition(".")
    if not whole and not frac:
        return None
    v = float(int(whole or "0", 16))
    for i, c in enumerate(frac, 1):
        v += int(c, 16) / 16**i
    if exp:
        v *= 2.0 ** int(exp)
    return v


def _r_as_character(x: Any) -> str | None:
    """R ``as.character()`` of one value, including dates and times."""
    from metacheck._r.base import as_character

    if is_missing(x):
        return None
    if isinstance(x, pd.Timestamp | dt.datetime):
        from metacheck.datacheck._files_rdata import posixct_as_character

        return posixct_as_character(x)
    if isinstance(x, dt.date):
        return x.isoformat()
    return as_character(x)


def _series_as_character(col: pd.Series) -> list[str | None]:
    """``as.character(col)`` for a data-frame column."""
    if isinstance(col.dtype, pd.CategoricalDtype):
        return [None if is_missing(v) else str(v) for v in col.tolist()]
    return [_r_as_character(v) for v in col.tolist()]


# -----------------------------------------------------------------------------
# Classification
# -----------------------------------------------------------------------------


def _file_category(file_name: list[str | None]) -> list[str | None]:
    from metacheck.fileinfo.category import file_category

    out = file_category(list(file_name))
    col = out["file_category"] if isinstance(out, pd.DataFrame) else out
    return [None if is_missing(v) else str(v) for v in _as_list(col)]


def _filetype(file_name: list[str | None]) -> list[str | None]:
    from metacheck.fileinfo.category import filetype

    out = filetype(list(file_name))
    if isinstance(out, dict):
        out = list(out.values())
    return [None if is_missing(v) else str(v) for v in _as_list(out)]


#: Metadata files that are documentation whatever their folder or extension says.
_METADATA_JSON = frozenset({"ro-crate-metadata.json", "dataset_description.json"})

_KEYWORD_RULES = (
    ("documentation", "readme"),
    ("documentation", "code[ _.-]?book"),
    ("documentation", "pre[ _-]?reg(istration)?"),
    ("materials", "materials|stimuli|stimulus"),
    ("data", "data"),
    ("code", "code|script"),
    ("output", "output|results"),
)


#: Text-document formats the "data" name keyword never turns into data (see
#: :func:`data_classify_files`). A web page or Markdown file is a document too:
#: "data_report.html", a knitted report, was classed as data for the word in its
#: name (metacheck 0.4.4.8, #648 K8d).
_DOCUMENT_EXTS = frozenset({"doc", "docx", "odt", "pdf", "rtf", "html", "htm", "md"})

#: Folders that by convention hold other people's software (R:
#: ``.others_code_folder_pat``).
_OTHERS_CODE_FOLDER_PAT = (
    r"(^|/)(node_modules|bower_components|vendor|vendored|third[_ -]?party|external|extern|"
    r"site-packages|dist-packages|ados?|[a-z0-9]+_ados?|toolboxes)/"
)

#: A folder named after a release of a program, in small letters (R:
#: ``.release_folder_pat``).
_RELEASE_FOLDER_RX = re.compile(r"^[a-z][a-z0-9_.]*-v?[0-9]+(?:[.][0-9]+)+$")


def _is_others_code_path(
    path: Sequence[str | None],
    is_code: Sequence[bool | None] | None = None,
    group: Sequence[str | None] | None = None,
) -> list[bool]:
    """Whether each path is code by others that a deposit bundles (``.is_others_code_path()``).

    A folder that by convention holds other people's software (``node_modules``,
    ``vendor``, Stata's ``ado`` folders, MATLAB ``toolboxes``), a folder named
    after a release of a program (``"jspsych-6.3.1/"``), or minified JavaScript
    (``.min.js``) is not the authors' own code (metacheck 0.4.4.8, #648 K5). A
    folder named after a release counts only when the repository (``group``)
    also holds code (``is_code``) outside it: the authors' own code released from
    GitHub unpacks into such a folder as well (0.4.4.10). ``is_code`` ``None``
    counts every path as code, ``group`` ``None`` every path as one repository.
    """
    n = len(path)
    p = ["" if v is None else v.replace("\\", "/") for v in path]
    out = [
        bool(re.search(_OTHERS_CODE_FOLDER_PAT, x, re.IGNORECASE))
        or bool(re.search(r"[.]min[.]js$", x, re.IGNORECASE))
        for x in p
    ]
    folders: list[list[str]] = []
    release: list[str | None] = []
    for x in p:
        parts = _tolower(x).split("/") if x else []
        if parts and parts[-1] == "":  # R's strsplit() drops a trailing empty piece
            parts.pop()
        dirs = parts[:-1]
        folders.append(dirs)
        hit = [d for d in dirs if _RELEASE_FOLDER_RX.match(d)]
        release.append(hit[-1] if hit else None)
    cand = [i for i in range(n) if not out[i] and release[i] is not None]
    if not cand:
        return out
    code = [True] * n if is_code is None else [v is True for v in is_code]
    grp = [""] * n if group is None else ["" if is_missing(g) else str(g) for g in group]
    own = [code[i] and not out[i] for i in range(n)]  # code that may be the authors' own
    keys = list(dict.fromkeys((grp[i], release[i]) for i in cand))
    for g, r in keys:
        idx = [i for i in cand if grp[i] == g and release[i] == r]
        others = [i for i in range(n) if own[i] and grp[i] == g]
        hit_any = any(r not in folders[j] for j in others)
        for i in idx:
            out[i] = hit_any
    return out


_GIS_RX = (
    r"\.(shp|shx|prj|cpg|sbn|sbx|gpkg|geojson|tfw|tifw|ovr|nc|grd|gri|bil|vrt|kml|kmz)$"
    r"|\.aux\.xml$"
)


def _is_geotiff(path: Sequence[str | None]) -> list[bool]:
    """Which ``.tif``/``.tiff`` files in a listing are GIS rasters rather than images.

    Port of ``.is_geotiff()``: those in a folder that also holds a GIS file (a
    shapefile part, a world file, a GDAL sidecar, another raster format). Judged
    per folder, so a deposit's ``photos/`` folder keeps its images while its
    ``maps/`` folder counts as data. When only base names are given, the whole
    listing counts as one folder.
    """
    p = [None if x is None else _tolower(x.replace("\\", "/")) for x in path]
    dirs = [None if x is None else _r_dirname(x) for x in p]
    gis = grepl(_GIS_RX, p)
    gis_dirs = {d for d, g in zip(dirs, gis, strict=True) if g}
    tif = grepl(r"\.tiff?$", p)
    return [bool(t) and d in gis_dirs for t, d in zip(tif, dirs, strict=True)]


def _tok(pattern: str) -> str:
    return f"(^|[/_. -])({pattern})($|[/_. -])"


def data_classify_files(
    file_name: Sequence[str | None] | str,
    file_path: Sequence[str | None] | str | None = None,
    group: Sequence[str | None] | str | None = None,
) -> list[str]:
    """Classify repository files into data_check semantic types.

    Port of ``R/data_check_helpers.R::data_classify_files()``: format-locked
    extensions first, then category keywords anywhere in the (folder) path, then
    metacheck's coarse file-type crosswalk. Returns one of ``"data"``,
    ``"code"``, ``"documentation"``, ``"materials"``, ``"output"`` or
    ``"unknown"`` per file. ``group`` is the repository each file is in: code in a
    folder named after a release of a program (``"jspsych-6.3.1/"``) is material by
    others only when its repository also holds code outside that folder
    (:func:`_is_others_code_path`); ``None`` counts all files as one repository.
    """
    # a name whose bytes are not valid UTF-8 is classified from its Latin-1 reading,
    # as R's .utf8_lines() does, so nothing below fails on it
    names = _utf8_lines(_as_list(file_name))
    n = len(names)
    if n == 0:
        return []
    cat_raw = _file_category(names)
    cat = ["documentation" if c in ("readme", "codebook") else c for c in cat_raw]
    ext = [None if f is None else _tolower(f) for f in file_ext(names)]
    fixed = [_FIXED_EXT_TYPE.get(e) if e else None for e in ext]
    locked = [f if f is not None else c for f, c in zip(fixed, cat, strict=True)]

    if file_path is not None:
        paths = _utf8_lines(_as_list(file_path))
        if len(paths) != n:  # R's ifelse() recycles the path vector
            paths = [paths[i % len(paths)] for i in range(n)] if paths else [None] * n
        path_for_kw = [
            nm if (p is None or p == "") else p for p, nm in zip(paths, names, strict=True)
        ]
    else:
        path_for_kw = list(names)
    path_lc = [None if p is None else _tolower(p) for p in path_for_kw]

    coarse = _filetype(names)
    coarse_first = [None if ci is None else ci.split(";", 1)[0] for ci in coarse]
    types = list(locked)
    claimed = [t is not None for t in locked]
    for rtype, pattern in _KEYWORD_RULES:
        hits = grepl(_tok(pattern), path_lc)
        for i, hit in enumerate(hits):
            # A text document is almost never a data file, so "data" in its name or
            # folder describes what it documents: "Data description.docx" is the
            # deposit's README (#487), and a PDF in "Data/" is not a dataset. It falls
            # through to the crosswalk below, which makes it documentation.
            if rtype == "data" and ext[i] in _DOCUMENT_EXTS:
                continue
            # Media files are never code; "data" can still claim them. Five extensions
            # that file_types lists with the media are not media in a code folder:
            # OpenSCAD programs, machine instructions, module files, subtitles and
            # GPS tracks.
            if (
                rtype == "code"
                and coarse_first[i] in ("image", "audio", "video", "3D", "font")
                and ext[i] not in ("scad", "gcode", "mod", "srt", "gpx")
            ):
                continue
            if hit and fixed[i] is None and not claimed[i]:
                types[i] = rtype
                claimed[i] = True

    # GeoTIFF: a .tif is a photograph or a raster dataset, and the crosswalk below
    # would call it an image (materials). Next to GIS files it is the raster: a
    # land-cover map beside the study's shapefiles (#488). A .tif a keyword rule
    # already placed keeps its type.
    is_tif = [e in ("tif", "tiff") and not c for e, c in zip(ext, claimed, strict=True)]
    if any(is_tif):
        for i, geo in enumerate(_is_geotiff(path_for_kw)):
            if is_tif[i] and geo:
                types[i] = "data"
    # A GDAL sidecar ("map.tif.aux.xml") holds a raster's georeferencing and
    # statistics; its ".xml" extension alone would make it code.
    for i, aux in enumerate(grepl(r"\.aux\.xml$", path_lc)):
        if aux:
            types[i] = "data"

    for i, t in enumerate(types):
        if t is None:
            first = coarse_first[i]
            types[i] = _FILE_TYPE_CROSSWALK.get(first) if first is not None else None
    # metadata files: ro-crate-metadata.json (as metacheck) and Psych-DS's
    # dataset_description.json, which file_types' .json -> "data" (metacheck
    # d52b3fd) would otherwise make a data file (D90)
    for i, nm in enumerate(names):
        if nm is not None and _tolower(_r_basename(nm)) in _METADATA_JSON:
            types[i] = "documentation"
    for i, nm in enumerate(names):
        if nm is None:
            continue
        base_lc = _tolower(_r_basename(nm))
        # A licence file without an extension (LICENSE, LICENCE, COPYING) is the
        # deposit's licence, like LICENSE.md; with no extension nothing above
        # recognised it, and it was "unknown".
        if grepl(r"^(licen[sc]e|copying)$", base_lc):
            types[i] = "documentation"
        # A licence that names what it covers ("LICENSE_code_MIT.txt", "license_data.txt")
        # is a licence too, not code or data for the word in its name (metacheck 0.4.4.8,
        # #648 K8d); only as a text document.
        if grepl(r"^(licen[sc]e|copying)[_. -]", base_lc) and ext[i] in (
            "",
            "txt",
            "md",
            "rst",
            "html",
            "htm",
            "pdf",
            "rtf",
        ):
            types[i] = "documentation"
        # A list of the packages a program needs (requirements.txt, Pipfile) belongs
        # with the code that uses it; as a .txt it was classified as documentation.
        if grepl(
            r"^(requirements|constraints)([_.-][a-z0-9]+)*\.(txt|in)$|^pipfile(\.lock)?$", base_lc
        ):
            types[i] = "code"
        # A file that builds or runs the analysis has a fixed name without an extension
        # (Makefile, Dockerfile, Snakefile, Binder's postBuild), and a project's notices are
        # named like its licence (NOTICE, NEWS, CHANGELOG); all were "unknown" (#648: 290 files
        # in 68 of 563 papers had no extension). Only files nothing else typed
        # ("makefile.txt" stays documentation).
        if types[i] is None:
            if grepl(
                r"^(makefile|gnumakefile|dockerfile|containerfile|snakefile|vagrantfile|justfile"
                r"|postbuild)([_.-][a-z0-9_]+)?$",
                base_lc,
            ):
                types[i] = "code"
            elif grepl(
                r"^(notice|news|changelog|changes|authors|contributors|citation|copyright)$",
                base_lc,
            ):
                types[i] = "documentation"
    out = [t if t is not None else "unknown" for t in types]
    # Code by others that the deposit bundles (a library, a toolbox, Stata packages; see
    # _is_others_code_path()) is material the analysis uses, not the authors' code
    # (#648, K5). Only code: data in such a folder stays data.
    is_code = [t == "code" for t in out]
    for i, others in enumerate(_is_others_code_path(path_for_kw, is_code=is_code, group=group)):
        if is_code[i] and others:
            out[i] = "materials"
    # A single compressed file ("scan.nii.gz", "trials.csv.gz", not a .tar.gz) holds one file,
    # which is what it is (see the crosswalk); as an archive it was "unknown" until data_check
    # opened it. data_check still downloads and opens it by its name (_is_single_compress()).
    from metacheck.archives.zip_peek import _is_single_compress

    gz = [t == "unknown" and g for t, g in zip(out, _is_single_compress(names), strict=True)]
    if any(gz):

        def strip(x: str | None) -> str | None:
            return None if x is None else re.sub(r"\.(gz|bz2|xz)$", "", x, flags=re.IGNORECASE)

        idx = [i for i, g in enumerate(gz) if g]
        inner = data_classify_files(
            [strip(names[i]) for i in idx],
            [strip(path_for_kw[i]) for i in idx] if file_path is not None else None,
        )
        for i, t in zip(idx, inner, strict=True):
            out[i] = t
    return out


def _is_r_package_service_file(path: str) -> bool:
    """Configuration files of an R package's build, test and website services.

    Port of ``.is_r_package_service_file()`` (see :func:`_is_r_package_file` for why
    they are left out of its check).
    """
    base = _tolower(_r_basename(path))
    return base in _R_PACKAGE_SERVICE_FILES or grepl(
        r"(^|/)\.(github|circleci)/", path, ignore_case=True
    )


_R_PACKAGE_SERVICE_FILES = frozenset(
    {
        ".travis.yml",
        "codecov.yml",
        ".codecov.yml",
        "appveyor.yml",
        ".appveyor.yml",
        ".gitlab-ci.yml",
        "_pkgdown.yml",
        ".covrignore",
        ".rbuildignore",
        ".lintr",
    }
)

_PKG_SUBDIRS = ("R", "man", "tests", "vignettes", "data", "inst", "src")


def _is_r_package_file(file_path: Sequence[str | None] | str) -> list[bool]:
    """Files that belong to an R package's own source tree.

    Port of ``.is_r_package_file()``: a folder holding both ``DESCRIPTION`` and
    ``NAMESPACE`` is a package; its own files and standard subdirectories are
    flagged, except that packages are only excluded when real data or code is in the
    repository outside every package, wherever a package sits (metacheck 0.4.4.12, #505:
    a paper's own package one folder down, with nothing beside it, is the deposit).
    """
    fp = _as_list(file_path)
    n = len(fp)
    if n == 0:
        return []
    known = [p is not None and p != "" for p in fp]
    path = [(p if k else "<na>").replace("\\", "/") for p, k in zip(fp, known, strict=True)]
    dirs = [_r_dirname(p) for p in path]
    for i, p in enumerate(path):
        if p == _r_basename(p):
            dirs[i] = "."
    base_uc = [_toupper(_r_basename(p)) for p in path]
    desc = [d for d, k, b in zip(dirs, known, base_uc, strict=True) if k and b == "DESCRIPTION"]
    nsp = {d for d, k, b in zip(dirs, known, base_uc, strict=True) if k and b == "NAMESPACE"}
    pkg_dirs = list(dict.fromkeys(d for d in desc if d in nsp))
    if not pkg_dirs:
        return [False] * n

    def member_of(i: int) -> str | None:
        d = dirs[i]
        for pd_ in pkg_dirs:
            if d == pd_:
                if base_uc[i] in ("DESCRIPTION", "NAMESPACE"):
                    return pd_
                continue
            if pd_ == ".":
                rel: str | None = d
            else:
                prefix = pd_ + "/"
                rel = d[len(prefix) :] if d.startswith(prefix) else None
            if rel is not None:
                first = strsplit(rel, "/", fixed=True)
                if first and first[0] in _PKG_SUBDIRS:
                    return pd_
        return None

    owner = [member_of(i) for i in range(n)]
    is_member = [k and o is not None for k, o in zip(known, owner, strict=True)]
    outside = [i for i in range(n) if not is_member[i] and known[i]]
    # an RStudio project marker ("BaBA.Rproj") is packaging config, not an analysis script
    outside = [i for i in outside if not _tolower(_r_basename(path[i])).endswith(".rproj")]
    # The same holds for the configuration files of a package's build, test and website
    # services (Travis, AppVeyor, CI workflows, codecov, pkgdown, ...): .yml files classify
    # as "code" by extension, so a .travis.yml or codecov.yml next to a root-level package
    # made the package look vendored and discarded all of its real files (#469). They stay
    # in the file list.
    outside = [i for i in outside if not _is_r_package_service_file(path[i])]
    # A README is not data or code, also when written as R Markdown (the README.Rmd from
    # which a package's README.md is made classifies as code by its extension); repo_check
    # counts it as a README (is_readme_name()).
    readme = is_readme_name([_r_basename(path[i]) for i in outside])
    outside = [i for i, r in zip(outside, readme, strict=True) if not r]
    types = data_classify_files([_r_basename(path[i]) for i in outside], [path[i] for i in outside])
    if not any(t in ("data", "code") for t in types):
        # nothing data/code-shaped outside the packages, wherever they sit: the packages ARE
        # the deposit, so none of their files is excluded (#505)
        is_member = [False] * n
    return is_member


def _data_source_keys(
    file_name: Sequence[str | None],
    file_path: Sequence[str | None] | None = None,
    repo: Sequence[str | None] | None = None,
) -> list[str | None]:
    """A name for each file that is unique within one data_check run (``.data_source_keys()``).

    ``data_check`` keeps every table it reads, and every column and finding of
    it, under this name (``source_file``), and ``codebook_check`` looks the tables
    up by it. The file name alone is not unique: a measurement repository can
    hold a ``log.csv`` in every scan folder. The name is the file name when no
    other file has it, so nothing changes for most repositories; else the file's
    path in the repository; and where even that repeats (the same path in two
    repositories), the repository's name in front.
    """

    def repeated(x: Sequence[str | None]) -> list[bool]:
        seen: set[str | None] = set()
        dup: set[str | None] = set()
        for v in x:
            (dup if v in seen else seen).add(v)
        return [v in dup for v in x]

    key: list[str | None] = [None if is_missing(v) else str(v) for v in file_name]
    if file_path is not None:
        path = [None if is_missing(v) else str(v).replace("\\", "/") for v in file_path]
        use = [r and p is not None and p != "" for r, p in zip(repeated(key), path, strict=True)]
        key = [p if u else k for k, p, u in zip(key, path, use, strict=True)]
    if repo is not None:
        rp = [None if is_missing(v) else str(v) for v in repo]
        use = [r and p is not None and p != "" for r, p in zip(repeated(key), rp, strict=True)]
        key = [f"{p}: {k}" if u else k for k, p, u in zip(key, rp, use, strict=True)]
    return _make_unique(key, " #")


def _make_unique(names: Sequence[str | None], sep: str) -> list[str | None]:
    """R ``make.unique(names, sep)``: later duplicates get ``sep`` and a counter."""
    used = {n for n in names if n is not None}
    seen: set[str | None] = set()
    counter: dict[str, int] = {}
    out: list[str | None] = []
    for n in names:
        if n is None or n not in seen:
            seen.add(n)
            out.append(n)
            continue
        i = counter.get(n, 0)
        while True:
            i += 1
            cand = f"{n}{sep}{i}"
            if cand not in used:
                break
        counter[n] = i
        used.add(cand)
        out.append(cand)
    return out


def _data_doc_role(
    file_name: Sequence[str | None] | str, data_type: Sequence[str | None] | None = None
) -> list[str | None]:
    """A documentation file's role: readme, license, codebook or supplemental.

    Port of ``.data_doc_role()``; ``None`` for files that are not documentation.
    *data_type* is the caller's classification of the files when it has one: classifying
    again by the name without the folder could contradict it ("Materials/notes.pdf" is
    materials, "notes.pdf" alone is documentation).
    """
    names = _as_list(file_name)
    if not names:
        return []
    types = list(data_type) if data_type is not None else data_classify_files(names)
    is_doc = [t == "documentation" for t in types]
    cat_raw = _file_category(names)
    exts = file_ext(names)
    descr_re = r"^data(set)?[ _.-]?descriptions?($|[ _.-])"
    # A "Data description" file is the README by its name, in whatever folder it lies, so
    # for these few files the name alone still decides
    is_descr = [nm is not None and bool(grepl(descr_re, _tolower(_r_basename(nm)))) for nm in names]
    descr_doc = [d and dc for d, dc in zip(is_descr, is_doc, strict=True)]
    if data_type is not None and any(is_descr):
        at = [i for i, d in enumerate(is_descr) if d]
        for i, t in zip(at, data_classify_files([names[i] for i in at]), strict=True):
            descr_doc[i] = t == "documentation"
    roles: list[str | None] = []
    for nm, doc, dd, cat, e in zip(names, is_doc, descr_doc, cat_raw, exts, strict=True):
        base = "" if nm is None else _r_basename(nm)
        low = _tolower(base)
        ext = _tolower(e or "")
        if cat == "readme":
            role: str | None = "readme"
        elif low == "ro-crate-metadata.json" or grepl(r"^readme($|\.)", low):
            role = "readme"
        elif dd:
            # "Data description.docx" (title, creators, licence, folder layout and a
            # description of every file) is the deposit's README under another name
            # (#487). Only a documentation file gets the role, so a
            # "data_description.csv" table is not affected.
            role = "readme"
        elif grepl(r"^(licen[sc]e|copying)($|\.)", low):
            role = "license"
        elif cat == "codebook" or ext in ("qsf", "lss"):
            role = "codebook"
        elif doc:
            role = "supplemental"
        else:
            role = None
        roles.append(role)
    return roles


def data_format(ext: Sequence[str | None] | str) -> list[str]:
    """``"tabular"`` when metacheck can read the format as a table, else ``"raw"``.

    Port of ``R/data_check_helpers.R::data_format()``.
    """
    return [
        "tabular" if (e is not None and _tolower(e) in _READABLE_EXTENSIONS) else "raw"
        for e in _as_list(ext)
    ]


def data_is_manifest(
    df: pd.DataFrame | None,
    repo_files: Sequence[str | None] | str,
    threshold: float = 0.8,
    min_exts: int = 2,
) -> bool:
    """Detect a file manifest / table of contents masquerading as tabular data.

    Port of ``R/data_check_helpers.R::data_is_manifest()``: ``True`` when a
    column mostly names other repository files spanning at least *min_exts*
    extensions.
    """
    if df is None or len(df) == 0 or df.shape[1] == 0:
        return False
    files = [f for f in _as_list(repo_files) if f is not None and f != ""]
    if not files:
        return False
    repo_base = {_tolower(_r_basename(str(f).replace("\\", "/"))) for f in files}
    # A column of numbers, dates or logicals is written with digits, signs, "e", ":"
    # and spaces (or TRUE/FALSE/NA/Inf/NaN), so it can only name repository files
    # when one of them is named like that: skip such columns otherwise, without
    # writing out every cell.
    plain_names = any(_PLAIN_RENDER.fullmatch(b) for b in repo_base)
    for j in range(df.shape[1]):
        col = df.iloc[:, j]
        if not plain_names and not _may_hold_text(col):
            continue
        # the non-missing cells bound the number of names n: once the misses leave too
        # few names among them, they leave too few among the n, so stop writing out
        n_upper = int(col.notna().sum())
        vals: list[str] = []
        is_ref: list[bool] = []
        missed = 0
        for v in _column_text(col):
            v = v.strip(_TRIM_WS)
            if v == "":
                continue
            v = _tolower(v)
            hit = _r_basename(v.replace("\\", "/")) in repo_base
            vals.append(v)
            is_ref.append(hit)
            if not hit:
                missed += 1
                if (n_upper - missed) / n_upper < threshold:
                    break
        n = len(vals)
        if not vals or (n_upper - missed) / n_upper < threshold or (n - missed) / n < threshold:
            continue
        exts = set(file_ext([v for v, r in zip(vals, is_ref, strict=True) if r])) - {""}
        if len(exts) >= min_exts:
            return True
    return False


_TRIM_WS = " \t\r\n"  # trimws()'s default whitespace
# R's as.character() of a number, date, time or logical, lower-cased
_PLAIN_RENDER = re.compile(r"[0-9e.+\-: ]*|true|false|na|nan|inf")


_PLAIN_KINDS = frozenset(
    {
        "empty",
        "integer",
        "floating",
        "mixed-integer-float",
        "decimal",
        "boolean",
        "datetime64",
        "datetime",
        "date",
        "timedelta64",
        "timedelta",
        "time",
    }
)


def _may_hold_text(col: pd.Series) -> bool:
    """Whether *col* can hold text: not a numeric, logical or date-time column."""
    kind = pd.api.types.infer_dtype(col, skipna=True)
    return kind not in _PLAIN_KINDS


def _column_text(col: pd.Series) -> Iterator[str]:
    """The non-missing values of ``as.character(col)`` (lazily); text cells as they are."""
    if isinstance(col.dtype, pd.CategoricalDtype):
        yield from (v for v in _series_as_character(col) if v is not None)
        return
    for v in col.tolist():
        if type(v) is str:
            yield v
        else:
            t = _r_as_character(v)
            if t is not None:
                yield t


# -----------------------------------------------------------------------------
# Manifests
# -----------------------------------------------------------------------------


class RNull:
    """R's ``NULL`` inside a list: written as ``null`` (``null = "null"``; it was ``{}``)."""

    _instance: RNull | None = None

    def __new__(cls) -> RNull:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "RNull()"


R_NULL = RNull()


def _jsonable(x: Any) -> Any:
    """*x* with the values ``json.dumps()`` cannot write replaced, as jsonlite writes them.

    ``None`` and ``pd.NA`` (R's ``NA``), :data:`R_NULL` (R's ``NULL``) and
    non-finite numbers give ``None`` (``null``), numpy scalars give Python
    ones, a double with no fraction (below 1e17) is written as an integer, and
    any other object as its text. metacheck 0.4.3.7 writes with
    ``null = "null", digits = NA`` (U62): a null stays ``null`` and a fraction
    keeps its precision, as here (its shortest round-trip form).
    """
    if x is None or x is pd.NA or isinstance(x, RNull):
        return None
    if isinstance(x, dict):
        return {str(k): _jsonable(v) for k, v in x.items()}
    if isinstance(x, list | tuple):
        return [_jsonable(v) for v in x]
    if isinstance(x, bool | np.bool_):
        return bool(x)
    if isinstance(x, int | np.integer):
        return int(x)
    if isinstance(x, float | np.floating):
        f = float(x)  # a numpy float's repr() is "np.float64(...)"
        if not math.isfinite(f):
            return None
        return int(f) if f == int(f) and abs(f) < 1e17 else f
    return str(x)


def manifest_merge(path: str | os.PathLike[str], patch: dict[str, Any]) -> str:
    """Merge top-level keys into a metacheck manifest, preserving the others.

    Port of ``R/data_check_helpers.R::manifest_merge()``: reads any existing
    ``*.manifest.json``, replaces each key in *patch* wholesale (an
    :data:`R_NULL` value -- R's ``NULL`` -- removes the key; ``None`` is R's
    ``NA`` and is written as ``null``) and writes it back in jsonlite's
    layout (two-space indent). JSON ``null`` values already in the file stay
    ``null`` (as is a ``NULL`` inside a list), and numbers keep their full
    precision (metacheck 0.4.3.7; before, every re-merge turned a null into
    ``{}`` and ``0.000012345`` into ``0``).
    """
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    existing: Any = {}
    if p.exists():
        try:
            existing = json.loads(p.read_text(encoding="utf-8-sig"))  # a BOM is skipped
        except (ValueError, OSError):
            existing = {}
    if not isinstance(existing, dict):  # a top-level array or scalar is not a manifest
        existing = {}
    for name, value in patch.items():
        if isinstance(value, RNull):
            existing.pop(name, None)
        else:
            existing[name] = value
    p.write_text(
        json.dumps(_jsonable(existing), indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return str(p)


_DDI_MAPPING = {
    "provenance.software": "docDscr/citation/prodStmt/software (@version)",
    "provenance.prod_date": "docDscr/citation/prodStmt/prodDate",
    "files[].file_name": "fileDscr/fileTxt/fileName",
    "files[].file_url": "fileDscr/@URI",
    "files[].data_type": "fileDscr/fileTxt/fileCont",
    "files[].status": "fileDscr/fileTxt/ProcStat",
    "files[].skip_reason": "fileDscr/notes",
}


def _col(df: pd.DataFrame | None, name: str) -> list[Any] | None:
    if df is None or name not in df.columns:
        return None
    return [None if is_missing(v) else v for v in df[name].tolist()]


def _remote_size(url: str) -> float | None:
    try:
        from metacheck.archives.download import _remote_size as remote_size
    except ImportError:  # pragma: no cover - archives port not available
        return None
    v = remote_size(url)
    return None if is_missing(v) else float(v)


def _llm_use() -> bool:
    try:
        from metacheck.llm.core import llm_use
    except ImportError:  # pragma: no cover - llm port not available
        return False
    return bool(llm_use())


def _llm_model() -> str | None:
    try:
        from metacheck.llm.core import llm_model
    except ImportError:  # pragma: no cover - llm port not available
        return None
    return llm_model()


def _provenance(
    generated: str, model: str | None, concept_model: str | None = None
) -> dict[str, Any]:
    """The manifest's ``provenance`` block, describing the software that ran.

    metacheck records its own version and R's; pytacheck records itself, the
    metacheck release it ports and Python's version, and the local concept
    classifier when it ran (*concept_model*).
    """
    import platform

    from metacheck._version import UPSTREAM, __version__

    llm = (
        {"used": True, "model": model if model is not None else _llm_model()}
        if _data_llm_classify()
        else {"used": False}
    )
    out: dict[str, Any] = {
        "software": {
            "name": "pytacheck",
            "version": __version__,
            "port_of": f"metacheck {UPSTREAM['version']} ({UPSTREAM['commit'][:12]})",
        },
        "python_version": f"Python {platform.python_version()}",
        "platform": f"{platform.machine()}-{sys.platform}",
        "prod_date": generated,
        "llm": llm,
    }
    if concept_model is not None:
        out["concept_classifier"] = {"used": True, "model": concept_model}
    out["ddi_mapping"] = dict(_DDI_MAPPING)
    return out


def _data_check_write_manifest(
    manifest: str | os.PathLike[str],
    files: pd.DataFrame,
    want: Sequence[Any] | Any,
    gated: pd.DataFrame | None,
    paper_id: Sequence[str | None] | str | None,
    download: str,
    max_file_size: float | None,
    max_download_size: float | None,
    skip_types: Sequence[str] | str | None = None,
    oversize: pd.DataFrame | None = None,
    failed: pd.DataFrame | None = None,
    zip_peek: Sequence[str | None] | None = None,
    model: str | None = None,
    concept_model: str | None = None,
) -> list[str]:
    """Write one ``*.manifest.json`` per paper recording every repository file.

    Port of ``.data_check_write_manifest()``: whether each file was downloaded,
    why not (intentional policy skips vs unintentional failures), sizes (a
    HEAD probe for wanted files the listing left unsized) and provenance.
    Returns the written paths.
    """
    n = len(files)
    want_l = _as_list(want)
    if not want_l:
        want_l = [False] * n
    elif len(want_l) != n:
        want_l = [want_l[i % len(want_l)] for i in range(n)]
    want_b = [_as_logical(w) is True for w in want_l]  # as.logical(); NA -> FALSE

    loc = _col(files, "file_location") or [None] * n
    downloaded = [bool(v) and os.path.exists(str(v)) for v in loc]
    gated_urls = set(_col(gated, "repo_url") or []) if gated is not None and len(gated) else set()

    sizes = _col(files, "file_size") or [None] * n
    file_size: list[float | None] = []
    for i in range(n):
        on_disk = os.path.getsize(str(loc[i])) if downloaded[i] else None
        v = sizes[i]
        file_size.append(
            float(on_disk) if on_disk is not None else as_float(v)  # as.numeric()
        )
    urls = _col(files, "file_url") or [None] * n
    for i in range(n):
        if file_size[i] is None and want_b[i] and urls[i] and not downloaded[i]:
            file_size[i] = _remote_size(str(urls[i]))

    dtype = _col(files, "data_type") or [None] * n
    zp = list(zip_peek) if zip_peek is not None else []
    if len(zp) != n:
        zp = (zp + [None] * n)[:n]

    def paste_key(r: Any, f: Any) -> str:
        return f"{'NA' if is_missing(r) else r} {'NA' if is_missing(f) else f}"

    over_key = (
        {paste_key(r, f) for r, f in zip(oversize["repo_url"], oversize["file_name"], strict=True)}
        if oversize is not None and len(oversize)
        else set()
    )
    fail_err: dict[str, str] = {}
    if failed is not None and len(failed):
        for r, f, e in zip(failed["repo_url"], failed["file_name"], failed["error"], strict=True):
            fail_err.setdefault(
                paste_key(r, f), "NA" if is_missing(e) else str(e).split("\n", 1)[0]
            )
    skip = _as_list(skip_types)
    has_repo = "repo_url" in files.columns
    repo_urls = _col(files, "repo_url") or [None] * n
    names = _col(files, "file_name") or [None] * n

    archive_url = _col(files, "archive_url") or [None] * n
    in_archive = [not is_missing(u) and str(u) != "" for u in archive_url]
    restricted = [_as_logical(v) is True for v in (_col(files, "file_restricted") or [None] * n)]
    similar = _col(files, "similar_to") or [None] * n

    reason: list[str | None] = [None] * n
    intentional: list[bool | None] = [None] * n
    for i in range(n):
        if downloaded[i]:
            continue
        # paste(NULL, name) is just the name
        key = paste_key(repo_urls[i], names[i]) if has_repo else f"{names[i]}"
        url = urls[i]
        if download == "none":
            reason[i], intentional[i] = 'download = "none"', True
        elif skip and dtype[i] in skip:
            reason[i] = (
                f"excluded type '{'NA' if dtype[i] is None else dtype[i]}' (linked, not mirrored)"
            )
            intentional[i] = True
        elif zp[i]:
            reason[i], intentional[i] = zp[i], True
        elif not want_b[i] and similar[i] is not None:
            # many files of one kind, of which a sample was read (#864)
            reason[i] = "like the files sampled from its group, which had the same columns (#864)"
            intentional[i] = True
        elif not want_b[i]:
            reason[i] = 'not a data/codebook/README file (use download = "all")'
            intentional[i] = True
        elif restricted[i]:
            reason[i], intentional[i] = "access restricted by the depositor", True
        elif key in over_key:
            from metacheck.report.blocks import _cap_num

            reason[i] = (
                f"exceeds max_file_size ({_cap_num(max_file_size)} MB): skipped by the per-file cap"
            )
            intentional[i] = True
        elif key in fail_err:
            reason[i] = "download failed: " + fail_err[key]
            intentional[i] = False
        elif not url and not in_archive[i]:
            # A file inside an archive never has a URL of its own, so this says
            # nothing about it: it is fetched through its archive.
            reason[i], intentional[i] = "no download URL in the listing", False
        elif has_repo and repo_urls[i] in gated_urls:
            reason[i], intentional[i] = "repository refused by the size caps", True
        else:
            reason[i], intentional[i] = "download failed", False
    status = [
        "downloaded" if d else ("skipped" if it is True else "failed")
        for d, it in zip(downloaded, intentional, strict=True)
    ]

    generated = dt.datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")
    provenance = _provenance(generated, model, concept_model)

    pid_arg = _as_list(paper_id)
    if "paper_id" in files.columns and n > 0:
        pids = _col(files, "paper_id") or []
        all_pids = list(dict.fromkeys(pids))
    else:
        first = pid_arg[0] if pid_arg else None
        pids = [first] * n
        all_pids = list(dict.fromkeys(pid_arg)) if n == 0 else [first]
        if not all_pids:
            all_pids = [None]

    file_path = _col(files, "file_path")
    provider = _col(files, "provider")
    data_format_col = _col(files, "data_format")
    paths: list[str] = []
    for pid in all_pids:
        idx = [i for i in range(n) if pids[i] == pid] if n > 0 else []
        if not str(manifest).lower().endswith(".json"):
            Path(manifest).mkdir(parents=True, exist_ok=True)
            label = pid if pid else "manifest"
            path = f"{manifest}/{label}.manifest.json"  # file.path() just pastes
        else:
            path = str(manifest)
            Path(path).parent.mkdir(parents=True, exist_ok=True)

        entries = []
        for i in idx:
            entry: dict[str, Any] = {
                "file_name": names[i],
                "file_path": file_path[i] if file_path is not None else names[i],
            }
            if "repo_url" in files.columns:
                entry["repo_url"] = repo_urls[i]
            entry["file_url"] = urls[i]
            if provider is not None and provider[i] is not None:
                entry["provider"] = provider[i]
            if file_size[i] is not None:
                entry["file_size"] = file_size[i]
            entry["data_type"] = dtype[i]
            entry["data_format"] = data_format_col[i] if data_format_col is not None else None
            entry["downloaded"] = downloaded[i]
            entry["status"] = status[i]
            if not downloaded[i]:
                entry["skip_reason"] = reason[i]
                entry["skip_intentional"] = intentional[i]
            entries.append(entry)
        unint = [i for i in idx if not downloaded[i] and intentional[i] is False]
        intent = [i for i in idx if not downloaded[i] and intentional[i] is True]
        doc: dict[str, Any] = {
            "paper_id": pid,
            "generated": generated,
            "download": download,
        }
        if skip:
            doc["skip_types"] = list(skip)
        doc["caps"] = {
            # no cap / no repository URL: null (metacheck writes R's NULL as {})
            "max_file_size_mb": max_file_size,
            "max_download_size_mb": max_download_size,
        }
        doc["provenance"] = provenance
        doc["n_files"] = len(idx)
        doc["n_downloaded"] = sum(downloaded[i] for i in idx)
        doc["not_downloaded"] = {
            "intentional_n": len(intent),
            "unintentional_n": len(unint),
            "unintentional_files": [
                {
                    "file_name": names[i],
                    "repo_url": repo_urls[i] if has_repo else None,
                    "reason": reason[i],
                }
                for i in unint
            ],
            "rerun_recommended": len(unint) > 0,
        }
        doc["files"] = entries
        manifest_merge(path, doc)
        paths.append(path)
    return paths


# -----------------------------------------------------------------------------
# Study grouping
# -----------------------------------------------------------------------------


def _llm(*args: Any, **kwargs: Any) -> Any:
    """Call ``metacheck.llm.core.llm()`` (a hook tests can replace)."""
    from metacheck.llm.core import llm

    return llm(*args, **kwargs)


def _llm_schema(field: str, index_desc: str, value: str, value_desc: str) -> dict[str, Any]:
    """The object-wrapped array schema (ellmer ``type_object(<field> = type_array(...))``)."""
    return {
        "type": "object",
        "properties": {
            field: {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "index": {"type": "integer", "description": index_desc},
                        value: {"type": "string", "description": value_desc},
                    },
                    "required": ["index", value],
                },
            }
        },
        "required": [field],
    }


def _as_integer(x: Any) -> int | None:
    """R ``as.integer()`` of one value (truncates doubles; NA when not a number)."""
    if is_missing(x):
        return None
    if isinstance(x, bool):
        return int(x)
    if isinstance(x, int):
        return x
    v = as_float(x)
    if v is None or not math.isfinite(v) or abs(v) >= 2**31:
        return None
    return int(v)


def _llm_response_model(resp: Any) -> str | None:
    info = getattr(resp, "attrs", {}).get("llm") if resp is not None else None
    if isinstance(info, dict):
        model = info.get("model")
        return None if is_missing(model) else model
    return None


def _data_llm_classify() -> bool:
    """Whether repo_check / data_check LLM classification steps run (#893).

    Port of ``R/data-study-grouping.R::.data_llm_classify()``: blocked for now
    (returns ``False`` regardless of ``llm_use()`` or a module's ``llm``
    argument). To re-enable them, return ``_llm_use()`` here.
    """
    return False


def _llm_classify_batched(
    item_texts: Sequence[str],
    system_prompt: str,
    value_desc: str,
    valid: Sequence[str] | None = None,
    batch_size: int = _DATA_CHECK_LLM_BATCH,
    model: str | None = None,
    params: dict[str, Any] | None = None,
    phase: str | None = None,
) -> pd.Series:
    """Classify items with an LLM in index-mapped batches.

    Port of ``.llm_classify_batched()``: each batch sends a numbered listing and
    maps the returned ``{index, value}`` pairs back by index, so dropped or
    reordered answers never misalign. Returns a string Series aligned with
    *item_texts* (``NA`` where no valid value came back) whose
    ``attrs["llm_model"]`` is the model the provider reported.

    A batch whose answer was cut off at the length limit is asked again with four times
    the limit, unless the caller set ``max_tokens`` itself (metacheck 0.4.4.16, #673: a
    reasoning model can spend the whole limit reasoning before it answers); what is
    still unanswered is asked ONCE more at half the batch size, as ``.llm_assign_groups()``
    does. ``attrs["llm_unanswered"]`` holds the 1-based positions of the items no request
    gave a usable value for, and one warning reports their count.
    """
    items = list(item_texts)
    n = len(items)
    out: list[str | None] = [None] * n
    model_used: str | None = None
    unanswered: list[int] = []  # items no request (or retry) gave a usable value
    if n:
        type_spec = _llm_schema("results", "The item's number in the list", "value", value_desc)
        params = dict(params or {})
        # The answer's length limit: the caller's own, else the session's, else llm()'s
        # default. A cut-off answer is asked again with four times it: the answer for 50
        # items needs about a fifth of 4,096.
        from metacheck.llm.core import llm_max_tokens

        own = params.get("max_tokens")
        limit = own if own is not None else (llm_max_tokens() or 4096)
        raised = {**params, "max_tokens": limit * 4}

        resolved_model = model if model is not None else _llm_model()

        def ask(
            rows: list[int], prm: dict[str, Any]
        ) -> tuple[dict[int, str | None], list[int], bool, str | None]:
            """Ask about one batch; the answered map, items left without a usable value,
            whether the answer was cut off at the length limit, and model name. llm()'s own
            note on a failed answer is not shown: the item is asked again, and what is still
            unanswered at the end is counted and reported once."""
            listing = "\n".join(  # paste(): NA is "NA"
                f"{k}. {'NA' if is_missing(items[r]) else _r_as_character(items[r])}"
                for k, r in enumerate(rows, 1)
            )
            try:
                with warnings.catch_warnings():
                    warnings.filterwarnings("ignore", message=r"Note \(not fatal\)")
                    resp = _llm(
                        text=pd.DataFrame({"text": [listing]}),
                        text_col="text",
                        system_prompt=system_prompt,
                        type=type_spec,
                        model=resolved_model,
                        params=dict(prm),
                        phase=phase,
                    )
            except Exception:
                resp = None
            cut = (
                isinstance(resp, pd.DataFrame)
                and ".error_msg" in resp.columns
                and any("max_tokens" in str(m) for m in resp[".error_msg"].tolist())
            )
            resp = _strip_llm_wrapper(resp, "results")
            if (
                not isinstance(resp, pd.DataFrame)
                or len(resp) == 0
                or not {"index", "value"} <= set(resp.columns)
            ):
                return {}, rows, cut, None
            batch_model = _llm_response_model(resp)
            idx = [_as_integer(v) for v in resp["index"].tolist()]
            vals = [
                None if is_missing(v) else _tolower(str(_r_as_character(v)).strip(" \t\r\n"))
                for v in resp["value"].tolist()
            ]
            got: set[int] = set()
            answers: dict[int, str | None] = {}
            for i, v in zip(idx, vals, strict=True):
                good = i is not None and 1 <= i <= len(rows) and (v is None or v != "")
                if valid is not None:
                    good = good and v in list(valid)
                if good and i is not None:
                    answers[rows[i - 1]] = v
                    got.add(i)
            return (
                answers,
                [r for k, r in enumerate(rows, 1) if k not in got],
                bool(cut),
                batch_model,
            )

        def _run_batch(rows: list[int]) -> tuple[dict[int, str | None], list[int], str | None]:
            ans, left, cut, bmodel = ask(rows, params)
            # cut off at the length limit: once more with the higher limit, unless the
            # caller set the limit itself
            if cut and left and own is None:
                ans2, left, cut, bmodel2 = ask(left, raised)
                ans.update(ans2)
                if bmodel is None:
                    bmodel = bmodel2
            # ONE retry at half the batch size, as .llm_assign_groups() does: a shorter
            # list is less to reason about and a shorter answer
            if len(left) > 1:
                size = -(-len(left) // 2)
                halves = [left[k : k + size] for k in range(0, len(left), size)]
                new_left: list[int] = []
                for h in halves:
                    ans_h, left_h, _, bmodel_h = ask(h, params)
                    ans.update(ans_h)
                    if bmodel is None:
                        bmodel = bmodel_h
                    new_left.extend(left_h)
                left = new_left
            return ans, left, bmodel

        from metacheck.archives._parallel import map_ordered
        from metacheck.llm.core import _llm_workers

        batches = [
            list(range(start, min(start + batch_size, n))) for start in range(0, n, batch_size)
        ]
        w = _llm_workers(resolved_model)
        batch_results = (
            map_ordered(_run_batch, batches, workers=min(w, len(batches)))
            if w > 1 and len(batches) > 1
            else [_run_batch(b) for b in batches]
        )
        for ans, left, bmodel in batch_results:
            for r_idx, v in ans.items():
                out[r_idx] = v
            if model_used is None and bmodel is not None:
                model_used = bmodel
            unanswered.extend(left)
        if unanswered:
            k = len(unanswered)
            warnings.warn(
                f"{phase if phase is not None else 'LLM classification'}: {k} of {n} "
                f"item{plural(n)} got no usable answer from the model, also when asked again "
                f"in smaller batches, and {'was' if k == 1 else 'were'} left to the rules.",
                stacklevel=2,
            )
    s = pd.Series(out, dtype="string")
    s.attrs["llm_model"] = model_used
    s.attrs["llm_unanswered"] = sorted({r + 1 for r in unanswered})
    return s


def data_group_llm(
    files: pd.DataFrame | None,
    model: str | None = None,
    params: dict[str, Any] | None = None,
    batch_size: int = _DATA_CHECK_LLM_BATCH,
    paper: Any = None,
) -> pd.DataFrame | None:
    """Assign a study group (``ex1``, ``ex2a``, ``pilot1``, ...) to each file.

    Port of ``R/data-study-grouping.R::data_group_llm()``: deterministic passes
    (source repository, study names in paths, data files referenced by
    scripts) first, the LLM only for what they leave unresolved, then fallbacks
    so every placeable file gets a real study, and relabelling from the
    manuscript's study roster. Returns a frame with ``group``, ``referenced_by``
    and ``by_repo`` (one row per file; ``by_repo`` is ``True`` when the group
    rests on the repository split alone) whose ``attrs`` hold ``model``,
    ``roster``, ``roster_check``, ``no_evidence`` and ``unresolved``; ``None``
    for empty input. *model* defaults to ``llm_model()``.
    """
    return _data_group_llm_impl(files, model, params, batch_size, paper)


_STUDY_ONE = "[0-9]{1,2}[a-z]?"
_STUDY_SEP = r"\s*(?:,|;|&|\band\b|\bor\b|-|\u2013|\u2014|\bto\b|\bthrough\b)\s*(?:(?:and|or)\s+)?"
_STUDY_MENTION_RX = re.compile(
    rf"(?i)\b(?:(?:study|experiment|pilot)[ ._-]?{_STUDY_ONE}"
    rf"|(?:studies|experiments|pilots)[ ._-]?{_STUDY_ONE}(?:{_STUDY_SEP}{_STUDY_ONE})+)\b"
)
_STUDY_ONE_RX = re.compile(_STUDY_ONE)
_STUDY_OPENED_RX = re.compile(r"\([^()]*$")
_STUDY_AFTER_PCT_OR_DEC_RX = re.compile(r"^\s?%|^[.,][0-9]")
_STUDY_AFTER_CITED_RX = re.compile(
    r"^\s*,?\s*(?i:of|in|from|by)\s+(?i:the\s+)?[A-Z][^.;()]{0,60}?(?:\bet al|\(?(?:19|20)[0-9]{2})"
)
_STUDY_BEFORE_CITED_RX = re.compile(
    r"(?i)(?:\bet al\.?|\b(?:19|20)[0-9]{2}[a-z]?\)?)\s*[,;:]?\s*\(?\s*$|\b(?:their|his|her)\s+$"
)
_STUDY_BEFORE_PILOT_RX = re.compile(r"(?i)\bpilot\s+$")
_STUDY_RANGE_RX = re.compile(r"^[0-9]+\s*(?:-|\u2013|\u2014|to\b|through\b)")


def _data_study_mentions(text: Sequence[str | None] | str) -> pd.DataFrame:
    """Every mention of a numbered study in *text* (port of ``.data_study_mentions()``).

    Returns a DataFrame with columns ``word`` (``"study"``/``"experiment"``/``"pilot"``),
    ``num`` (int > 0), ``letter`` (sub-study suffix) and ``capital`` (bool).
    """
    empty = pd.DataFrame(
        {
            "word": pd.Series([], dtype="string"),
            "num": pd.Series([], dtype="int64"),
            "letter": pd.Series([], dtype="string"),
            "capital": pd.Series([], dtype="boolean"),
        }
    )
    items = [str(t) for t in _as_list(text) if t is not None and str(t) != ""]
    if not items:
        return empty
    words_out: list[str] = []
    nums_out: list[int] = []
    letters_out: list[str] = []
    caps_out: list[bool] = []
    for s in items:
        for m in _STUDY_MENTION_RX.finditer(s):
            start, end = m.start(), m.end()
            hit = s[start:end]
            before = s[max(0, start - 40) : start]
            after = s[end : end + 91]
            opened = bool(_STUDY_OPENED_RX.search(before))
            if (
                _STUDY_AFTER_PCT_OR_DEC_RX.search(after)
                or (after.startswith(")") and not opened)
                or _STUDY_AFTER_CITED_RX.search(after)
                or _STUDY_BEFORE_CITED_RX.search(before)
            ):
                continue
            capital = bool(hit and "A" <= hit[0] <= "Z")
            is_pilot = bool(_STUDY_BEFORE_PILOT_RX.search(before))
            hit_lc = _tolower(hit)
            word = sub("^(stud|experiment|pilot).*$", r"\1", hit_lc)
            if word == "stud":
                word = "study"
            if is_pilot:
                word = "pilot"
            is_plural = bool(re.match(r"^(studies|experiments|pilots)", hit_lc))
            rest = sub("^[a-z]+[ ._-]?", "", hit_lc)
            nums_raw = _STUDY_ONE_RX.findall(rest)
            ns = [int(sub("[a-z]$", "", x)) for x in nums_raw]
            ls = [sub("^[0-9]+", "", x) for x in nums_raw]
            if (
                is_plural
                and len(nums_raw) == 2
                and all(lv == "" for lv in ls)
                and ns[1] > ns[0]
                and ns[1] - ns[0] <= 8
                and _STUDY_RANGE_RX.search(rest)
            ):
                ns = list(range(ns[0], ns[1] + 1))
                ls = [""] * len(ns)
            for n_val, l_val in zip(ns, ls, strict=True):
                if n_val > 0:
                    words_out.append(word)
                    nums_out.append(n_val)
                    letters_out.append(l_val)
                    caps_out.append(capital)
    if not words_out:
        return empty
    return pd.DataFrame(
        {
            "word": pd.Series(words_out, dtype="string"),
            "num": pd.Series(nums_out, dtype="int64"),
            "letter": pd.Series(letters_out, dtype="string"),
            "capital": pd.Series(caps_out, dtype="boolean"),
        }
    )


def _data_study_roster_text(
    text: Sequence[str | None] | str,
    words: Sequence[str] | str = ("study", "experiment", "pilot"),
) -> list[str]:
    """The study roster for *words* extracted from *text* (``.data_study_roster_text()``)."""
    m = _data_study_mentions(text)
    if len(m) == 0:
        return []
    if isinstance(words, str):
        words = (words,)
    want_words = {_tolower(str(w)) for w in words}
    m_words = m["word"].tolist()
    m_nums = m["num"].tolist()
    m_letters = m["letter"].tolist()
    m_caps = [bool(c) for c in m["capital"].tolist()]
    n_rows = len(m_words)
    keep = [False] * n_rows
    for want_pilot in (True, False):
        idx = [i for i in range(n_rows) if (m_words[i] == "pilot") == want_pilot]
        have = {m_nums[i] for i in idx}
        last = 0
        while (last + 1) in have:
            last += 1
        counts: dict[int, int] = {}
        for i in idx:
            if m_caps[i] and m_nums[i] < 10:
                counts[m_nums[i]] = counts.get(m_nums[i], 0) + 1
        often = {num for num, cnt in counts.items() if cnt >= 2}
        for i in idx:
            if m_nums[i] <= last or (last > 0 and m_nums[i] in often):
                keep[i] = True
    codes: list[str] = []
    for i in range(n_rows):
        if keep[i] and m_words[i] in want_words:
            prefix = "pilot" if m_words[i] == "pilot" else "ex"
            codes.append(f"{prefix}{m_nums[i]}{m_letters[i]}")
    codes = list(dict.fromkeys(codes))
    if not codes:
        return []
    return _data_group_sort(codes)


def data_study_roster(
    paper: Any, words: Sequence[str] | str = ("study", "experiment", "pilot")
) -> list[str]:
    """The studies a paper names (``Experiment 1`` -> ``ex1``), as group codes.

    Port of ``R/data-study-grouping.R::data_study_roster()``. *words* are the words that name a
    study (study, experiment and pilot by default); give one word to learn which numbers the
    paper uses for that word only (used to read short labels such as ``E1A`` in file names).
    """
    from metacheck.papers.model import is_paper

    if not is_paper(paper):
        return []
    if isinstance(words, str):
        words = (words,)
    try:
        from metacheck.text.search import text_search

        hits = text_search(
            paper,
            r"\b(?:stud(?:y|ies)|experiments?|pilots?)[ ._-]?[0-9]",
            return_="sentence",
            ignore_case=True,
            perl=True,
        )
    except Exception:
        return []
    if hits is None or len(hits) == 0:
        return []
    return _data_study_roster_text(_as_list(hits["text"]), words)


def _data_group_sort(codes: Sequence[str]) -> list[str]:
    """Order study codes by number, then sub-study letter (``.data_group_sort()``)."""
    codes = list(codes)
    if not codes:
        return codes
    nums = [_as_integer(sub(r"^(ex|pilot)([0-9]{1,2})[a-z]?$", r"\2", c)) for c in codes]
    sufs = [sub(r"^(ex|pilot)[0-9]{1,2}([a-z]?)$", r"\2", c) for c in codes]
    order = sorted(
        range(len(codes)),
        key=lambda i: (nums[i] is None, nums[i] or 0, sufs[i]),
    )
    return [codes[i] for i in order]


def _data_group_check_roster(groups: Sequence[str | None], roster: Sequence[str]) -> dict[str, Any]:
    """Compare a file grouping to the manuscript roster (``.data_group_check_roster()``)."""
    found = list(dict.fromkeys(g for g in groups if g is not None))
    roster = list(roster)
    return {
        "roster": roster,
        "found": found,
        "missing": [r for r in dict.fromkeys(roster) if r not in found],
        "extra": [f for f in found if f not in roster],
        "agrees": len(roster) > 0 and set(roster) == set(found),
    }


def _read_text_lines(path: str | os.PathLike[str]) -> list[str]:
    """``readLines(path)``: lines split on LF / CRLF / CR, NUL-truncated."""
    raw = Path(path).read_bytes()
    lines = _split_lines(raw)
    return [ln.split(b"\0", 1)[0].decode("utf-8", "surrogateescape") for ln in lines]


def _split_lines(raw: bytes) -> list[bytes]:
    """Split bytes into lines like an R text connection (no trailing empty line)."""
    if not raw:
        return []
    text = raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    lines = text.split(b"\n")
    if lines and lines[-1] == b"":
        lines.pop()
    return lines


def _has_invalid_utf8(s: str) -> bool:
    """Whether a ``surrogateescape``-decoded string held bytes that are not UTF-8."""
    if s.isascii():
        return False
    try:
        s.encode("utf-8")
    except UnicodeEncodeError:  # the lone surrogates standing for invalid bytes
        return True
    return False


def _data_code_refs(path: str | None, max_bytes: float = 2e6) -> list[str]:
    """Basenames (lowercased) of the data files a script reads or writes.

    Port of ``.data_code_refs()``.
    """
    if path is None or path == "" or not os.path.exists(path):
        return []
    try:
        size = os.path.getsize(path)
    except OSError:
        return []
    if size > max_bytes:
        return []
    try:
        # lines that are not valid UTF-8 are read as Latin-1 (in R an 8-bit
        # script stops the whole study-grouping pass)
        txt = "\n".join(s or "" for s in _utf8_lines(_read_text_lines(path)))
    except OSError:
        return []
    if not txt:
        return []
    pat = "(?:" + _CODE_READ_FNS + ")\\s*\\([^)\"']*[\"']([^\"']+)[\"']"
    matches = [
        txt[s - 1 : s - 1 + n] for s, n in gregexpr_all(pat, txt, ignore_case=True, perl=True)
    ]
    if not matches:
        return []
    refs = sub("^.*?[\"']([^\"']+)[\"'].*$", r"\1", matches)
    refs = [r for r, ok in zip(refs, grepl(r"\.[A-Za-z0-9]{1,6}$", refs), strict=True) if ok]
    return list(dict.fromkeys(_tolower(_r_basename(r.replace("\\", "/"))) for r in refs))


# The number must end there and not run on into a code (metacheck 0.4.4.8, #648 K7):
# "study104" (an id) was study 10, "study03032026" (a date) study 3 and "STUDY-20-00338" (a
# protocol number) study 20. Five digits or more after it make a protocol or record number,
# not a year ("study2_2019.csv" stays study 2) and not a date of eight digits, the year first
# or last ("study1_20230512.csv" stays study 1; 0.4.4.10).
_DM = "(?:(?:0[1-9]|[12][0-9]|3[01])(?:0[1-9]|1[0-2])|(?:0[1-9]|1[0-2])(?:0[1-9]|[12][0-9]|3[01]))"
_DATE8 = "(?:(?:19|20)[0-9]{2}" + _DM + "|" + _DM + "(?:19|20)[0-9]{2})(?![0-9])"
_NUM_END = "(?![0-9])(?![ ._-]?(?!" + _DATE8 + ")[0-9]{5,})"
_EX_PAT = (
    "(?:experiment|study|(?<![a-z])expt?|(?<![a-z])ex)[ ._-]?([0-9]{1,2})"
    + _NUM_END
    + "([a-z](?![a-z]))?"
)
# a pilot named before its study word, "Pilot Study 1A", is a pilot, not study 1A
_PILOT_STUDY_PAT = (
    "(?<![a-z])pilot[ ._-]?(?:study|experiment|expt?)?[ ._-]?([0-9]{1,2})"
    + _NUM_END
    + "([a-z](?![a-z]))?"
)
_PILOT_PAT = "(?<![a-z])pilot[ ._-]?([0-9]{1,2})?"
_STUDY_PREFILTER = re.compile("pilot|(?:experiment|study|(?<![a-z])expt?|(?<![a-z])ex)[ ._-]?[0-9]")


def _data_group_from_path(paths: Sequence[str | None]) -> list[str | None]:
    """A study group named by a file's own path, or ``None`` (``.data_group_from_path()``)."""
    plist = _as_list(paths)
    # Only a path with "pilot", or a study word followed by a digit, can match one of the patterns
    # below; one test finds those, and each distinct one is read once. Before, every path went
    # through the patterns one part at a time: 14 minutes for 369,548 files, four times per paper
    # (#702).
    out: list[str | None] = [None] * len(plist)
    todo: dict[str, str | None] = {}
    for i, path in enumerate(plist):
        if path is None or path == "":
            continue
        if path not in todo:
            low = _tolower(path)
            todo[path] = _data_group_of_path(low) if _STUDY_PREFILTER.search(low) else None
        out[i] = todo[path]
    return out


def _data_group_of_path(low: str) -> str | None:
    """The study group of one path in lower case: its parts from the innermost out."""
    for part in reversed(strsplit(low, "/", fixed=True)):
        m = regexec(_PILOT_STUDY_PAT, part, perl=True)
        if m:
            return str("pilot" + m[1] + m[2])
        m = regexec(_EX_PAT, part, perl=True)
        if m:
            return str("ex" + m[1] + m[2])
        m = regexec(_PILOT_PAT, part, perl=True)
        if m:
            return str("pilot" + (m[1] if m[1] else "1"))
    return None


def _data_group_from_short_label(
    paths: Sequence[str | None], paper: Any = None
) -> list[str | None]:
    """Port of ``.data_group_from_short_label()``: a one-letter study label in a file path.

    "Shift_E1A.csv" (Experiment 1A) or "df_s1.csv" (Study 1) is read as a study code, or
    ``None`` (#648). One letter is ambiguous: "s1" is also session 1, subject 1 or
    supplementary file 1, and "e1" an electrode. So a letter is read as a study only when the
    paper itself settles it:

    * E stands for "experiment" and S for "study", and the paper names numbered studies with
      that word;
    * every label with that letter in the deposit is a study the paper names (one s9 in a paper
      with Studies 1 and 2 means the letter counts something else, and then no file is placed by
      it);
    * for S, the paper names no numbered session and does not use S<n> itself ("Table S1", "S2
      Fig" label supplementary material).

    The filename is searched first, then its folders from the innermost out, as in
    :func:`_data_group_from_path`; a file extension is never read as a label.
    """
    from metacheck.papers.model import is_paper

    paths = _as_list(paths)
    out: list[str | None] = [None] * len(paths)
    if not paths or paper is None or not is_paper(paper):
        return out

    def label_of(letter: str) -> list[str | None]:
        tok = f"(?<![a-z0-9]){letter}([0-9]{{1,2}})([a-z]?)(?![a-z0-9])"
        labels: list[str | None] = []
        for path in paths:
            found: str | None = None
            if path is not None and path != "":
                parts = strsplit(_tolower(gsub("\\\\", "/", path)), "/", fixed=True)
                if parts:
                    parts[-1] = sub(r"^(.+?)\.[A-Za-z0-9]+$", r"\1", parts[-1])
                for part in reversed(parts):
                    m = regexec(tok, part, perl=True)
                    if m:
                        found = f"ex{int(m[1])}{m[2]}"
                        break
            labels.append(found)
        return labels

    try:
        text = " ".join("" if t is None else str(t) for t in paper.text["text"].tolist())
    except Exception:
        text = ""
    for letter, word in (("e", "experiment"), ("s", "study")):
        lab = label_of(letter)
        if all(x is None for x in lab):
            continue
        if letter == "s" and grepl(
            r"(?i)\bsessions? ?[0-9]|\bS[0-9]{1,2}[a-z]?\b", text, perl=True
        ):
            continue
        roster = data_study_roster(paper, words=(word,))
        if not roster or not all(x in roster for x in lab if x is not None):
            continue
        out = [o if o is not None else x for o, x in zip(out, lab, strict=True)]
    return out


def _data_group_normalize(x: Sequence[Any]) -> list[str | None]:
    """Normalize LLM-returned study codes; anything off-scheme is ``None``."""
    out: list[str | None] = []
    for v in _as_list(x):
        if v is None:
            out.append(None)
            continue
        s = _tolower(str(_r_as_character(v)).strip(" \t\r\n"))
        s = gsub("[ ._-]", "", s)
        s = sub("^(experiment|study|expt|exp)(?=[0-9])", "ex", s, perl=True)
        if s == "pilot":
            s = "pilot1"
        out.append(s if grepl("^(ex|pilot)[0-9]{1,2}[a-z]?$", s) else None)
    return out


def _strip_llm_wrapper(df: Any, wrapper: str) -> Any:
    """Drop the ``<wrapper>.`` prefix ellmer puts on object-wrapped array fields."""
    if df is None or not isinstance(df, pd.DataFrame):
        return df
    pref = wrapper + "."
    names = [str(c) for c in df.columns]
    if any(c.startswith(pref) for c in names):
        df = df.copy(deep=False)
        df.columns = [c.replace(pref, "", 1) if c.startswith(pref) else c for c in names]
    return df


def _data_group_from_repo(
    repo: Sequence[str | None], paths: Sequence[str | None], mirror_overlap: float = 0.9
) -> list[str | None]:
    """A base study per source repository (``.data_group_from_repo()``)."""
    paths = _as_list(paths)
    n = len(paths)
    if n == 0:
        return []
    repos = [None if (r is None or r == "") else str(r) for r in _as_list(repo)]
    distinct = list(dict.fromkeys(r for r in repos if r is not None))
    if len(distinct) < 2:
        return [None] * n
    base = [None if p is None else _tolower(_r_basename(str(p).replace("\\", "/"))) for p in paths]
    files_of = {
        r: list(dict.fromkeys(b for b, rr in zip(base, repos, strict=True) if rr == r))
        for r in distinct
    }
    slot_of: dict[str, int | None] = dict.fromkeys(distinct)
    next_slot = 0
    for r in distinct:
        merged: int | None = None
        for prev in distinct:
            if prev == r or slot_of[prev] is None:
                continue
            a, b = set(files_of[r]), set(files_of[prev])
            union = len(a | b)
            if union > 0 and len(a & b) / union >= mirror_overlap:
                merged = slot_of[prev]
                break
        if merged is not None:
            slot_of[r] = merged
        else:
            next_slot += 1
            slot_of[r] = next_slot
    if max(v for v in slot_of.values() if v is not None) < 2:
        return [None] * n
    return [None if r is None else f"ex{slot_of[r]}" for r in repos]


def _data_group_label(
    group: Sequence[str | None] | pd.Series | str | None,
    by_repo: Sequence[Any] | pd.Series | bool | None = None,
) -> Any:
    """Report label for a group: ``"repo N"`` when it rests on the repository alone.

    Port of ``R/data-study-grouping.R::.data_group_label()``. Accepts either a
    sequence/Series of group codes (returning a list of ``str | None``) or a
    single group code string (returning ``str | None``).
    """
    if isinstance(group, str) or group is None:
        if by_repo is True and isinstance(group, str):
            return sub("^ex", "repo ", group)
        return group
    grps = _as_list(group)
    if by_repo is None:
        return grps
    if isinstance(by_repo, bool):
        flags = [by_repo] * len(grps)
    else:
        raw = _as_list(by_repo)
        flags = [_as_logical(v) is True for v in raw]
        if len(flags) == 1 and len(grps) > 1:
            flags = flags * len(grps)
    return [
        sub("^ex", "repo ", str(g)) if (br and g is not None) else g
        for g, br in zip(grps, flags, strict=True)
    ]


_GROUP_PROMPT = " ".join(
    (
        "You are grouping the files of a psychology research repository by study.",
        "Many repositories contain multiple studies (Experiment 1, Study 2a, a",
        "pilot, ...). Assign each numbered file to a study group using these codes:",
        "'ex1','ex2','ex2a',... for experiments/studies, 'pilot1','pilot2',... for",
        "pilots. Infer groups from folder names and filenames. EVERY file belongs",
        "to exactly one study -- there is no 'shared' option. If the whole",
        "repository is a single study, put every file in 'ex1'. If a file (e.g. a",
        "shared codebook or a materials file) genuinely serves multiple studies,",
        "assign it to whichever single study it is most closely associated with by",
        "folder or filename, or to the first study by number if there is no such",
        "association.",
        "Return one entry per input file, in the same order.",
    )
)

_PLACEABLE = ("data", "documentation", "materials", "code")


def _data_group_llm_impl(
    files: pd.DataFrame | None,
    model: str | None = None,
    params: dict[str, Any] | None = None,
    batch_size: int = 30,
    paper: Any = None,
) -> pd.DataFrame | None:
    """Port of ``.data_group_llm_impl()`` (see :func:`data_group_llm`)."""
    if files is None or len(files) == 0:
        return None
    params = dict(params or {})
    if params.get("seed") is None:
        params["seed"] = _DATA_GROUP_SEED
    names = _col(files, "file_name") or [None] * len(files)
    raw_paths = _col(files, "file_path") if "file_path" in files.columns else names
    paths = [
        (nm if (p is None or p == "") else p)
        for p, nm in zip(raw_paths or names, names, strict=True)
    ]
    paths = [None if p is None else str(p).replace("\\", "/") for p in paths]
    n = len(paths)
    if "repo_url" in files.columns:
        repo = _col(files, "repo_url") or [None] * n
    elif "repo_name" in files.columns:
        repo = _col(files, "repo_name") or [None] * n
    else:
        repo = [None] * n

    if "data_type" in files.columns:
        dtype = [None if v is None else _tolower(str(v)) for v in (_col(files, "data_type") or [])]
    else:
        dtype = [None] * n
    send = [True] * n if all(d is None for d in dtype) else [d in _PLACEABLE for d in dtype]

    repo_grp = _data_group_from_repo(repo, paths)
    multi_repo = any(g is not None for g in repo_grp)
    group: list[str | None] = list(repo_grp)

    pre = _data_group_from_path(paths)
    # A one-letter label ("Shift_E1A", "df_s1") counts only where the paper's own study names
    # confirm it (see _data_group_from_short_label()).
    short = _data_group_from_short_label(paths, paper)
    pre = [p if p is not None else sh for p, sh in zip(pre, short, strict=True)]
    fixed = [send[i] and pre[i] is not None for i in range(n)]
    for i in range(n):
        if fixed[i]:
            group[i] = pre[i]

    loc = _col(files, "file_location") if "file_location" in files.columns else [None] * n
    loc = loc or [None] * n
    is_code = [d in ("code", "materials") for d in dtype]
    script_i = [i for i in range(n) if is_code[i] and group[i] is not None and loc[i] is not None]
    referenced_by: list[list[str] | None] = [None] * n
    if script_i:
        base_of = [None if p is None else _tolower(_r_basename(p)) for p in paths]
        for si in script_i:
            refs = _data_code_refs(str(loc[si]))
            if not refs:
                continue
            hit = [b in refs for b in base_of]
            if not any(hit):
                continue
            gsi = group[si]
            for i in range(n):
                if hit[i] and group[i] is None:
                    group[i] = gsi
            for i in range(n):
                if hit[i] and group[i] is not None and group[i] != gsi:
                    cur = referenced_by[i] or []
                    referenced_by[i] = list(dict.fromkeys([*cur, gsi]))  # type: ignore[list-item]

    send = [
        send[i] and pre[i] is None and (not multi_repo or repo_grp[i] is None) and group[i] is None
        for i in range(n)
    ]
    type_spec = _llm_schema(
        "assignments", "The file's number in the list", "group", "Study group code: ex1/ex2a/pilot1"
    )
    used_model: str | None = None
    resolved_model = model if model is not None else _llm_model()

    def ask_batch(rows: list[int]) -> tuple[dict[int, str], list[int], str | None]:
        listing = "\n".join(
            f"{k}. {'NA' if paths[r] is None else paths[r]}" for k, r in enumerate(rows, 1)
        )
        try:
            resp = _llm(
                text=pd.DataFrame({"text": [listing]}),
                text_col="text",
                system_prompt=_GROUP_PROMPT,
                type=type_spec,
                model=resolved_model,
                params=params,
                phase="Assigning study groups",
            )
        except Exception:
            resp = None
        resp = _strip_llm_wrapper(resp, "assignments")
        if (
            not isinstance(resp, pd.DataFrame)
            or len(resp) == 0
            or not {"index", "group"} <= set(resp.columns)
        ):
            return {}, rows, None
        idx = [_as_integer(v) for v in resp["index"].tolist()]
        grp = _data_group_normalize(resp["group"].tolist())
        ok_idx = []
        updates: dict[int, str] = {}
        for i, g in zip(idx, grp, strict=True):
            if i is not None and 1 <= i <= len(rows) and g is not None:
                updates[rows[i - 1]] = g
                ok_idx.append(i)
        bmodel = _llm_response_model(resp)
        answered = set(ok_idx)
        return updates, [rows[k - 1] for k in range(1, len(rows) + 1) if k not in answered], bmodel

    def _run_group_batch(rows: list[int]) -> tuple[dict[int, str], list[int], str | None]:
        updates, left, bmodel = ask_batch(rows)
        if len(left) > 1:
            k = max(1, len(left) // 2)
            chunks = [left[j : j + k] for j in range(0, len(left), k)]
            new_left: list[int] = []
            for chunk in chunks:
                upd_c, left_c, bmodel_c = ask_batch(chunk)
                updates.update(upd_c)
                if bmodel is None:
                    bmodel = bmodel_c
                new_left.extend(left_c)
            left = new_left
        return updates, left, bmodel

    # With LLM use switched off (or while LLM classifications are blocked, see
    # _data_llm_classify(), #893), nothing is sent; the files go straight to the
    # fallback rules below.
    send_rows = [i for i in range(n) if send[i]] if _data_llm_classify() else []
    unresolved: list[int] = []
    if send_rows:
        from metacheck.archives._parallel import map_ordered
        from metacheck.llm.core import _llm_workers

        batches = [
            send_rows[start : start + batch_size] for start in range(0, len(send_rows), batch_size)
        ]
        w = _llm_workers(resolved_model)
        batch_results = (
            map_ordered(_run_group_batch, batches, workers=min(w, len(batches)))
            if w > 1 and len(batches) > 1
            else [_run_group_batch(b) for b in batches]
        )
        for updates, left, bmodel in batch_results:
            for r_idx, g in updates.items():
                group[r_idx] = g
            if used_model is None and bmodel is not None:
                used_model = bmodel
            unresolved.extend(left)

    is_placeable = [d in _PLACEABLE for d in dtype]
    study_codes = list(
        dict.fromkeys(g for g in group if g is not None and grepl("^(ex|pilot)[0-9]", g))
    )
    no_evidence = len(study_codes) == 0
    if any(p and g is None for p, g in zip(is_placeable, group, strict=True)):
        for i in range(n):
            if is_placeable[i] and group[i] is None and repo_grp[i] is not None:
                group[i] = repo_grp[i]
        fill: str | None = None
        if len(study_codes) == 1:
            fill = study_codes[0]
        elif len(study_codes) == 0:
            fill = "ex1"
        else:
            fill = _data_group_sort(study_codes)[0]
        for i in range(n):
            if is_placeable[i] and group[i] is None:
                group[i] = fill

    roster = data_study_roster(paper) if paper is not None else []
    if roster:
        found = list(dict.fromkeys(g for g in group if g is not None))
        already = [f for f in found if f in roster]
        to_name = [f for f in found if f not in roster]
        avail = [r for r in dict.fromkeys(roster) if r not in already]
        if to_name and len(to_name) == len(avail):
            mapping = dict(zip(to_name, avail, strict=True))
            group = [mapping.get(g, g) if g is not None else None for g in group]
            referenced_by = [
                None if r is None else [mapping.get(x, x) for x in r] for r in referenced_by
            ]

    # Per group: "repo N" when a repository placed the group and no file's own
    # path named its study. Files without a repository don't count.
    repo_only = {
        g for g, rg in zip(group, repo_grp, strict=True) if rg is not None and g is not None
    } - {g for g, fx in zip(group, fixed, strict=True) if fx}
    by_repo = [g is not None and g in repo_only for g in group]

    out = pd.DataFrame({"group": pd.Series(group, dtype="string")})
    out["referenced_by"] = pd.Series(referenced_by, dtype=object)
    out["by_repo"] = pd.Series(by_repo, dtype="boolean")
    out.attrs["model"] = used_model
    out.attrs["roster"] = list(roster)
    # A group that rests on the repository alone names no study, so it is left
    # out of the comparison with the paper. With one present, no study of the
    # paper is reported as without files.
    roster_check = _data_group_check_roster(
        [g for g, br in zip(group, by_repo, strict=True) if not br], roster
    )
    if any(by_repo):
        roster_check["missing"] = []
        roster_check["agrees"] = False
    out.attrs["roster_check"] = roster_check
    out.attrs["no_evidence"] = no_evidence
    out.attrs["unresolved"] = [paths[i] for i in sorted(set(unresolved))]
    return out


# -----------------------------------------------------------------------------
# Text sniffing
# -----------------------------------------------------------------------------


def _split_text_lines(txt: str) -> list[str]:
    """``strsplit(txt, "\r\n|\n|\r")[[1]]``: no trailing empty piece."""
    parts = re.split(r"\r\n|\n|\r", txt)
    if parts and parts[-1] == "":
        parts.pop()
    return parts


def _utf8_lines(x: Sequence[str | None]) -> list[str | None]:
    """Reinterpret invalid-UTF-8 lines as Latin-1 (``.utf8_lines()``).

    Strings carry invalid bytes as surrogate escapes (``surrogateescape``).
    """
    out: list[str | None] = []
    for s in x:
        if s is not None and _has_invalid_utf8(s):
            s = s.encode("utf-8", "surrogateescape").decode("latin-1")
        out.append(s)
    return out


def _latin1_fix(s: str) -> str:
    return s.encode("utf-8", "surrogateescape").decode("latin-1") if _has_invalid_utf8(s) else s


def _iconv_utf16(raw: bytes, enc: str) -> str | None:
    """glibc ``iconv(list(raw), from = enc, to = "UTF-8")``: ``None`` for R's ``NA``.

    A conversion error is ``NA``, and so is a result holding a NUL character
    (R cannot make a string with an embedded nul).
    """
    try:
        if enc == "UTF-16":
            if raw[:2] == b"\xff\xfe":
                out = raw[2:].decode("utf-16-le")
            elif raw[:2] == b"\xfe\xff":
                out = raw[2:].decode("utf-16-be")
            else:
                out = raw.decode("utf-16-be")
        else:
            out = raw.decode("utf-16-le" if enc == "UTF-16LE" else "utf-16-be")
    except UnicodeDecodeError:
        return None
    return None if "\0" in out else out


def _valid_utf8(b: bytes) -> bool:
    try:
        b.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def text_peek(path: str | os.PathLike[str] | None, n: float = 20) -> list[str]:
    """The first *n* lines of a text file, tolerating BOMs and UTF-16.

    Port of ``R/data_check_helpers.R::text_peek()``: returns ``[]`` for a
    missing, empty or unreadable file. Lines that are not valid UTF-8 are
    read as Latin-1 (in R, splitting such text into lines fails before its
    Latin-1 repair is reached, so an 8-bit file cannot be peeked at all).
    """
    if path is None or isinstance(path, list | tuple):
        return []
    p = Path(path)
    if not p.exists() or p.is_dir():
        return []
    size = p.stat().st_size
    if size == 0:
        return []
    want = min(size, 65536) if math.isfinite(n) else size
    try:
        with p.open("rb") as fh:
            raw = fh.read(want)
    except OSError:
        return []
    if not raw:
        return []
    txt: str | None = None
    nul = [i for i, b in enumerate(raw[:1000]) if b == 0]
    if nul:
        # Without a byte order mark "UTF-16" is read as big-endian, which gave Chinese
        # characters for the little-endian text Windows writes. In text of mostly English
        # letters the empty byte is the second of each pair when the text is little-endian.
        has_bom = len(raw) >= 2 and raw[0] in (254, 255) and raw[0] + raw[1] == 509
        if has_bom:
            encs: tuple[str, ...] = ("UTF-16", "UTF-16LE", "UTF-16BE")
        elif sum(i % 2 == 1 for i in nul) / len(nul) >= 0.5:
            encs = ("UTF-16LE", "UTF-16BE")
        else:
            encs = ("UTF-16BE", "UTF-16LE")
        for enc in encs:
            t = _iconv_utf16(raw, enc)
            if t:
                txt = t
                break
    if txt is None:
        # rawToChar() drops trailing nuls and fails (NA) on an embedded one. A file that starts as
        # text is text, also when a program that broke off left a nul further down.
        raw = raw.rstrip(b"\0")
        if b"\0" in raw:
            if nul:
                return []
            raw = raw.replace(b"\0", b"")
        # Only part of the file was read, so it can end inside a character of more than
        # one byte, which made the whole text invalid UTF-8: that character is left out.
        if size > len(raw) and not _valid_utf8(raw):
            for k in (1, 2, 3):
                if _valid_utf8(raw[:-k]):
                    raw = raw[:-k]
                    break
        txt = raw.decode("utf-8", "surrogateescape")
    txt = txt.removeprefix("﻿")
    lines = _utf8_lines(_split_text_lines(txt))
    return [s for s in lines if s is not None][: int(n) if math.isfinite(n) else None]


_TEXT_TABLES = frozenset({"csv", "txt", "tsv", "dat", "tab", "table", "iqdat"})


def _is_one_line_text(path: str | os.PathLike[str] | None, n: int = 100_000) -> bool:
    """Whether a text file is one long text instead of a table (port of ``.is_one_line_text()``).

    Its first *n* bytes hold no line break and no comma, semicolon, tab or vertical bar.
    Collections of texts (books, transcripts) are sometimes written on one line. That line was
    taken for the header of a table with a single column, whose name was the whole text: up to
    196 million characters, for which every step that works on column names took so long that
    data_check did not finish in two hours (#908). A file smaller than *n* bytes is never one: it
    is read fast enough. A null byte counts as a break, because a UTF-16 file has one in each of
    its separators.
    """
    if path is None or _tolower(_file_ext(str(path)) or "") not in _TEXT_TABLES:
        return False
    try:
        if os.path.getsize(path) < n:
            return False
        with open(path, "rb") as file:
            start = file.read(n)
    except OSError:
        return False
    return re.search(rb"[\n\r\t,;|\x00]", start) is None


def txt_classify_content(path: str | os.PathLike[str]) -> str | None:
    """Classify a downloaded ``.txt`` file from its content.

    Port of ``R/data_check_helpers.R::txt_classify_content()``: ``"data"`` for
    an E-Prime export or a delimited table with a header row, else ``None``
    (keep the name-based classification).
    """
    if _is_one_line_text(path):
        return None
    head_lines = text_peek(path, n=30)
    if not head_lines:
        return None
    if any(grepl(r"^\*\*\*\s*Header Start", head_lines)) or (
        any(grepl("^(Experiment|Subject):", head_lines)) and any(grepl("^LevelName:", head_lines))
    ):
        return "data"
    try:
        sep: str | None = _sniff_delimiter(path)
    except Exception:
        sep = None
    if sep is not None:
        rows = [ln for ln in head_lines if trimws(ln) != ""]
        rows = [ln for ln in rows if not trimws(ln).startswith("#")]
        if len(rows) >= 2:
            counts = [len(strsplit(ln, sep, fixed=True)) for ln in rows[:5]]
            # strsplit() drops empty cells at the end of a row, so a table whose rows end
            # in empty cells had rows of different lengths and was not recognised: the fields
            # are also counted with those cells (#631, from #470). Either count may be the
            # same on every row: some files end only their header, or only their rows, with
            # a delimiter. With the cells at the end, the first line must still name two
            # columns without them, so program code or a list ending in ";" or "," is not
            # taken for a table. Or a table written with row names (.row_names_header()).
            counts_all = [_count_fields(ln, sep) for ln in rows[:5]]

            def _same(k: list[int]) -> bool:
                return len(set(k)) == 1 and k[0] >= 2

            consistent = (
                _same(counts)
                or (_same(counts_all) and counts[0] >= 2)
                or _row_names_header(path, sep) is not None
            )
            if consistent:
                try:
                    hdr = _detect_header(path, sep)
                except Exception:
                    hdr = False
                if hdr is True:
                    return "data"
    return None


class _LineReader:
    """``readLines(con, n = 1)`` on a text connection, one line at a time.

    Lines end at LF, CRLF or CR; a NUL truncates its line; invalid UTF-8 is
    reinterpreted as Latin-1 (``.utf8_lines()``). The file is read lazily in
    chunks, so sniffing a large file costs only its first lines.
    """

    _CHUNK = 65536

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.fh = Path(path).open("rb")  # noqa: SIM115 - closed at eof / on delete
        self.buf = b""
        self.eof = False
        if self.fh.read(2) in (b"\xff\xfe", b"\xfe\xff"):
            # UTF-16, which the reader decodes (U217): its first lines are what a sniffer sees
            self.fh.seek(0)
            raw = self.fh.read(16 * self._CHUNK)
            self.buf = raw.decode("utf-16", errors="replace").encode("utf-8", "surrogatepass")
            self.eof = True
            self.close()
        else:
            self.fh.seek(0)

    def __del__(self) -> None:
        self.close()

    def close(self) -> None:
        fh = getattr(self, "fh", None)
        if fh is not None and not fh.closed:
            fh.close()

    def _fill(self) -> None:
        chunk = self.fh.read(self._CHUNK)
        if chunk:
            self.buf += chunk
        else:
            self.eof = True
            self.close()

    def next(self, strip_bom: bool = True) -> str | None:
        """The next line (``None`` at the end).

        R's ``readLines()`` drops a UTF-8 byte-order mark from the start of the
        first line each call returns (in a UTF-8 locale): *strip_bom* is that
        first-line-of-the-call rule.
        """
        while True:
            k_n = self.buf.find(b"\n")
            k_r = self.buf.find(b"\r", 0, k_n if k_n != -1 else len(self.buf))
            k = k_r if k_r != -1 else k_n
            if k != -1 and not (k == len(self.buf) - 1 and self.buf[k] == 13 and not self.eof):
                line = self.buf[:k]
                skip = 2 if self.buf[k : k + 2] == b"\r\n" else 1
                self.buf = self.buf[k + skip :]
                break
            if self.eof:
                if not self.buf:
                    return None
                line, self.buf = self.buf, b""
                break
            self._fill()
        if strip_bom and line[:3] == b"\xef\xbb\xbf":
            line = line[3:]
        return _latin1_fix(line.split(b"\0", 1)[0].decode("utf-8", "surrogateescape"))


_CANDIDATES = (",", ";", "\t", "|")


def _sniff_delimiter(path: str | os.PathLike[str]) -> str:
    """The field delimiter of the first non-blank, non-comment line (``.sniff_delimiter()``)."""
    reader = _LineReader(path)

    def next_line() -> str | None:
        # the next line that is not blank or a comment, of at most 10 lines
        line: str | None = None
        for _ in range(10):
            line = reader.next()
            if line is None:
                break
            stripped = trimws(line)
            if stripped != "" and not stripped.startswith("#"):
                break
        return line

    line = next_line()
    if line is None:
        return ","
    counts = _separators(line, _CANDIDATES)
    if max(counts) == 0:
        return ","
    # a delimiter that occurs as often in the next line is preferred: a comma in one column
    # name of a tab-separated file does not make it a csv
    second = next_line()
    if second is not None:
        same = [
            c > 0 and s == c for c, s in zip(counts, _separators(second, _CANDIDATES), strict=True)
        ]
        if any(same):
            counts = [c if s else 0 for c, s in zip(counts, same, strict=True)]
    return _CANDIDATES[counts.index(max(counts))]


def _separators(line: str, candidates: tuple[str, ...]) -> list[int]:
    """How often each of *candidates* separates fields in *line*: one inside a quoted field
    does not count.

    A quote opens a field only at the start of one and closes it at the next quote that a
    candidate or the line end follows (the rule of ``_files_delim``); any other quote is text.
    """
    cls = "".join(re.escape(c) for c in candidates)
    fields = re.compile(f'(?:"(?:[^"]|"")*"(?=[{cls}]|$)|[^{cls}]*)([{cls}])?')
    counts = dict.fromkeys(candidates, 0)
    for m in fields.finditer(line):
        if m[1]:
            counts[m[1]] += 1
    return list(counts.values())


def _delimiter(path: str | os.PathLike[str], ext: str) -> str:
    """The separator to read *path* with.

    The sniffed one, except that a ``.tsv`` file is read with a tab (R's rule). The exception: a
    ``.tsv`` file in which none of the first 100 lines (the lines in which the table is looked
    for) holds a tab outside quoted text can only be read as one column with a tab, so the
    sniffed separator is taken when it splits every non-blank line of them into the same number
    of fields (comma-separated text with a ``.tsv`` name, D72).
    """
    if ext != "tsv":
        return _sniff_delimiter(path)
    reader = _LineReader(path)
    lines: list[str] = []
    for _ in range(100):
        line = reader.next()
        if line is None:
            break
        lines.append(line)
    reader.close()
    if any(_separators(line, _CANDIDATES)[2] for line in lines):  # a tab outside quotes
        return "\t"
    sep = _sniff_delimiter(path)
    rows = [ln for ln in lines if trimws(ln) != "" and not trimws(ln).startswith("#")]
    counts = {_separators(ln, _CANDIDATES)[_CANDIDATES.index(sep)] for ln in rows}
    return sep if sep != "\t" and len(counts) == 1 and 0 not in counts else "\t"


_NUMLIKE = frozenset({"NA", "NAN", "NULL", "INF", "-INF", "+INF"})


def _detect_header(path: str | os.PathLike[str], sep: str) -> bool:
    """Whether a delimited file has a header row (``.detect_header()``).

    Headerless when its first two non-comment rows are both all-numeric.
    """
    reader = _LineReader(path)
    lines: list[str] = []
    while len(lines) < 2:
        line = reader.next()
        if line is None:
            break
        stripped = trimws(line)
        if stripped != "" and not stripped.startswith("#"):
            lines.append(line)
    if len(lines) < 2:
        return True

    def split_row(line: str) -> list[str]:
        return list(trimws(gsub('^"|"$', "", strsplit(line, sep, fixed=True))))

    def is_num(x: str) -> bool:
        if x == "":
            return True
        if _toupper(x) in _NUMLIKE:
            return True
        v = as_float(x)
        return v is not None and not math.isnan(v)

    def all_num(toks: list[str]) -> bool:
        return len(toks) > 0 and all(is_num(t) for t in toks)

    return not (all_num(split_row(lines[0])) and all_num(split_row(lines[1])))


def _count_fields(line: str, sep: str) -> int:
    """Top-level fields in a line, outside double quotes (``.count_fields()``)."""
    if line == "":
        return 0
    in_quote = False
    fields = 1
    for ch in line:
        if ch == '"':
            in_quote = not in_quote
        elif not in_quote and ch == sep:
            fields += 1
    return fields


def _read_head_lines(path: str | os.PathLike[str], n: int) -> list[str]:
    """Read up to *n* lines from *path* as UTF-8/Latin-1 (``readLines(path, n = n)``)."""
    try:
        reader = _LineReader(path)
    except OSError:
        return []
    lines: list[str] = []
    try:
        for i in range(n):
            line = reader.next(strip_bom=(i == 0))
            if line is None:
                break
            lines.append(line)
    except OSError:
        return lines
    finally:
        reader.close()
    return lines


def _first_line_fields(path: str | os.PathLike[str], sep: str) -> int:
    """The number of fields of the first non-empty, non-comment line (0 when none).

    Port of ``R/data-read.R::.first_line_fields()``.
    """
    lines = _read_head_lines(path, 20)
    kept = [ln for ln in lines if trimws(ln) != "" and not trimws(ln).startswith("#")]
    if not kept:
        return 0
    return _count_fields(kept[0], sep)


def _row_names_header(path: str | os.PathLike[str], sep: str) -> int | None:
    """1-based line number of the header of a table written with row names, else ``None``.

    Port of ``R/data-read.R::.row_names_header()`` (#631): R's ``write.table()`` writes
    row names as a first column without a name, so the header has exactly one field fewer
    than every row. Not triggered when every row ends in a delimiter, or when a title
    line with one delimiter stands above the real header.
    """
    lines = _read_head_lines(path, 30)
    keep = [
        i for i, ln in enumerate(lines, 1) if trimws(ln) != "" and not trimws(ln).startswith("#")
    ]
    if len(keep) < 3:
        return None
    n = [_count_fields(lines[i - 1], sep) for i in keep]
    if n[0] < 2 or not all(k == n[0] + 1 for k in n[1:]):
        return None
    if all(lines[i - 1].strip(" \r").endswith(sep) for i in keep[1:]):
        return None

    def has_number(line: str) -> bool:
        cells = [gsub('^"|"$', "", tok).strip(" \t\r\n") for tok in strsplit(line, sep, fixed=True)]
        for cell in cells:
            if cell == "":
                continue
            v = as_float(cell)
            if v is not None and not math.isnan(v):
                return True
        return False

    if not has_number(lines[keep[1] - 1]) and has_number(lines[keep[2] - 1]):
        return None
    return keep[0]


def _read_row_names_table(
    path: str | os.PathLike[str], sep: str, header_line: int, nmax: float
) -> pd.DataFrame | None:
    """Read a table written with row names (``.row_names_header()``) with its header.

    Port of ``R/data-read.R::.read_row_names_table()``: reads rows without a header from
    the line after *header_line* and names the columns ``["row_names", *header]``.
    """
    import csv
    import io

    from metacheck.datacheck._files_delim import read_delim

    try:
        lines = _read_head_lines(path, header_line)
        if len(lines) < header_line:
            return None
        hdr_line = lines[header_line - 1]
        hdr_df = pd.read_csv(
            io.StringIO(hdr_line + "\n"),
            sep=sep,
            header=None,
            dtype=str,
            keep_default_na=False,
            na_values=[],
            quoting=csv.QUOTE_MINIMAL,
        )
        hdr_names = [str(v) for v in hdr_df.iloc[0].tolist()]
        df = read_delim(path, sep=sep, header=False, nrows=nmax, skip=header_line)
        if df.shape[1] != len(hdr_names) + 1:
            return None
        _set_names(df, ["row_names", *hdr_names])
        return df
    except Exception:
        return None


def _is_single_field_blob(path: str | os.PathLike[str], sep: str) -> bool:
    """A single huge value under a single header -- not a table (``.is_single_field_blob()``)."""
    try:
        reader = _LineReader(path)
        first2 = [ln for ln in (reader.next(), reader.next(strip_bom=False)) if ln is not None]
    except OSError:
        return False
    if len(first2) < 2:
        return False
    header, row1 = first2
    return (
        _count_fields(header, sep) <= 1
        and _count_fields(row1, sep) <= 1
        and len(row1.encode("utf-8", "surrogateescape")) >= _BLOB_ROW_MIN_BYTES
    )


# -----------------------------------------------------------------------------
# Reading data files
# -----------------------------------------------------------------------------


def _read_delim_fast(
    path: str | os.PathLike[str], sep: str, header: bool, n_rows: float = math.inf
) -> pd.DataFrame:
    """Read a delimited file the way ``data.table::fread()`` does (``.read_delim_fast()``).

    pandas' C parser splits the text and ``_files_delim`` types the columns. A file it
    cannot split is read again as ``utils::read.delim()`` would (every line a row, short
    lines padded), with a Latin-1 retry for invalid UTF-8.
    """
    from metacheck.datacheck._files_delim import read_delim

    df: pd.DataFrame | None = None
    try:
        df = read_delim(path, sep=sep, header=header, nrows=n_rows)
    except (ValueError, OSError):  # tryCatch(fread(...), error = NULL)
        df = None
    if df is not None:
        # A header with more fields than the data rows (PsychoPy writes such files):
        # with header = TRUE and no fill, fread skips the header line and takes the
        # first data row for the column names (#805). Read again with fill, which
        # keeps the header. Not always with fill: a title line above a table would
        # then become the header.
        if header and df.shape[1] > 0 and _first_line_fields(path, sep) > df.shape[1]:
            try:
                filled = read_delim(path, sep=sep, header=True, nrows=n_rows, fill=True)
            except (ValueError, OSError):
                filled = None
            if filled is not None:
                df = filled
        # A header with one field fewer than the rows (R's write.table() with row
        # names): fread skips the header line here too, and the first row of values
        # became the column names (#631). Read the rows on their own and give them
        # the header's names.
        if header and df.shape[1] > 1:
            header_line = _row_names_header(path, sep)
            if header_line is not None:
                named = _read_row_names_table(path, sep, header_line, n_rows)
                if named is not None:
                    df = named
        return df

    df = read_delim(path, sep=sep, header=header, nrows=n_rows, fill=True)
    # re-read as Latin-1 only when a text cell is not valid UTF-8 (metacheck's
    # is.na(iconv(col, "UTF-8", "UTF-8")) is also TRUE for an NA cell, so a
    # valid UTF-8 file with an empty cell is re-read and "é" becomes "Ã©")
    has_invalid = any(
        isinstance(df.iloc[:, j].dtype, pd.StringDtype)
        and any(isinstance(v, str) and _has_invalid_utf8(v) for v in df.iloc[:, j].tolist())
        for j in range(df.shape[1])
    )
    if has_invalid:
        df = read_delim(path, sep=sep, header=header, nrows=n_rows, encoding="latin1", fill=True)
    if header and "row_names" not in df.columns:
        header_line = _row_names_header(path, sep)
        if header_line is not None:
            named = _read_row_names_table(path, sep, header_line, n_rows)
            if named is not None:
                df = named
    return df


def _flatten_cell(v: Any, limit: int) -> str:
    """``paste(utils::head(unlist(e), limit), collapse = "; ")`` (``None`` is NULL)."""
    if v is None:
        return ""
    items = _unlist(v)[:limit]
    return "; ".join("NA" if s is None else s for s in items)


def _unlist(v: Any) -> list[str | None]:
    if isinstance(v, dict):
        v = list(v.values())
    if isinstance(v, np.ndarray):
        v = v.tolist()
    if isinstance(v, list | tuple):
        out: list[str | None] = []
        for e in v:
            out.extend(_unlist(e))
        return out
    return [_r_as_character(v)]


def _set_names(df: pd.DataFrame, names: list[str]) -> None:
    """``names(df) <- names``, carrying ``attrs["col_attrs"]`` over by position."""
    from metacheck.datacheck._colattrs import rename_col_attrs

    old = list(df.columns)
    df.columns = pd.Index(names, dtype=object)
    col_attrs = df.attrs.get("col_attrs")
    if col_attrs or getattr(col_attrs, "positional", None):  # a ColAttrs may key no name
        df.attrs["col_attrs"] = rename_col_attrs(cast(Mapping[str, Any], col_attrs), old, names)


def _utf8_repair_df(df: pd.DataFrame | None) -> pd.DataFrame | None:
    """Coerce a just-read data frame to valid UTF-8, names first, then values.

    Port of ``.utf8_repair_df()``: list columns are flattened to text; invalid
    UTF-8 names and values are reinterpreted as Latin-1, and the per-column
    repair counts are recorded in ``df.attrs["utf8_repaired"]``.
    """
    if df is None:
        return None
    if df.shape[1] > 0:
        for j in range(df.shape[1]):
            col = df.iloc[:, j]
            if col.dtype != object or not any(
                issubclass(tp, list | tuple | dict | np.ndarray)
                for tp in set(map(type, col.tolist()))
            ):
                continue
            flat = [_flatten_cell(v, 20) for v in col.tolist()]
            df = df.copy(deep=False) if df is not None else df
            df.isetitem(j, pd.array(flat, dtype=RAW_STRING))
    names = [str(c) for c in df.columns]
    if any(_has_invalid_utf8(nm) for nm in names):
        fixed = []
        for j, nm in enumerate(names, 1):
            if _has_invalid_utf8(nm):
                nm = _latin1_fix(nm) or f"col_{j}"
            fixed.append(nm)
        df = df.copy(deep=False)
        _set_names(df, fixed)
    if df.shape[1] > 0:
        repaired: dict[str, int] = {}
        for j in range(df.shape[1]):
            col = df.iloc[:, j]
            name = str(df.columns[j])
            if isinstance(col.dtype, pd.CategoricalDtype):
                cats = [str(c) for c in col.cat.categories]
                bad = [_has_invalid_utf8(c) for c in cats]
                if any(bad):
                    df = df.copy(deep=False)
                    df.isetitem(j, col.cat.rename_categories([_latin1_fix(c) for c in cats]).array)
                    repaired[name] = sum(bad)
            elif isinstance(col.dtype, pd.StringDtype) or col.dtype == object:
                if isinstance(col.dtype, pd.StringDtype) and not _has_invalid_utf8(
                    "".join(col.dropna().tolist())  # a lone surrogate stays one when joined
                ):
                    continue
                vals = col.tolist()
                bad = [isinstance(v, str) and _has_invalid_utf8(v) for v in vals]
                if any(bad):
                    new = [_latin1_fix(v) if b else v for v, b in zip(vals, bad, strict=True)]
                    df = df.copy(deep=False)
                    df.isetitem(j, pd.Series(new, index=df.index, dtype=col.dtype).array)
                    repaired[name] = sum(bad)
        if repaired:
            df.attrs["utf8_repaired"] = repaired
        df = _utf8_repair_labels(df)
    return _default_strings(df)


def _utf8_repair_labels(df: pd.DataFrame) -> pd.DataFrame:
    """The variable and value labels (``col_attrs`` ``label`` / ``labels``) as valid UTF-8.

    Part of ``.utf8_repair_df()`` (metacheck 0.4.4.15): an older Stata file (version 13 and
    earlier) or SPSS file stores them in its own encoding, haven gives them as stored, and
    codebook_check searches them with text patterns, which stop on text that is not valid UTF-8.
    The names and the codes of the value labels are repaired, the codes only when text.
    """
    from metacheck.datacheck._colattrs import ColAttrs, col_attrs_at

    if not isinstance(df.attrs.get("col_attrs"), Mapping):
        return df
    per: list[dict[str, Any]] = []
    changed = False
    for j in range(df.shape[1]):
        a = dict(col_attrs_at(df, j))
        lab = a.get("label")
        if isinstance(lab, str) and _has_invalid_utf8(lab):
            a["label"] = _latin1_fix(lab)
            changed = True
        vl = a.get("labels")
        if isinstance(vl, list | tuple) and vl:
            fixed = [
                tuple(_latin1_fix(x) if isinstance(x, str) else x for x in pair)
                if isinstance(pair, tuple)
                else pair
                for pair in vl
            ]
            if fixed != list(vl):
                a["labels"] = fixed
                changed = True
        per.append(a)
    if changed:
        df = df.copy(deep=False)
        df.attrs["col_attrs"] = ColAttrs(list(df.columns), per)
    return df


def _default_strings(df: pd.DataFrame) -> pd.DataFrame:
    """*df* with its repaired ``RAW_STRING`` columns in pandas' default string dtype."""
    default = pd.StringDtype()
    if default.storage == RAW_STRING.storage:  # no pyarrow: they are the same
        return df
    raw = [j for j, dtype in enumerate(df.dtypes) if dtype == RAW_STRING]
    if raw:
        df = df.copy(deep=False)
        for j in raw:
            df.isetitem(j, df.iloc[:, j].astype(default).array)
    return df


def _checks_fn(name: str) -> Callable[..., Any] | None:
    """A data_check helper from :mod:`metacheck.datacheck.checks` (if ported yet)."""
    try:
        from metacheck.datacheck import checks
    except ImportError:
        return None
    return getattr(checks, name, None)


def _is_qualtrics(df: pd.DataFrame) -> bool:
    fn = _checks_fn("data_check_is_qualtrics")
    return bool(fn(df)) if fn is not None else False


def _strip_qualtrics(df: pd.DataFrame) -> pd.DataFrame:
    fn = _checks_fn("data_strip_qualtrics_header")
    return fn(df) if fn is not None else df


def _promote_header(df: pd.DataFrame, raw_rows: list[list[str | None]]) -> dict[str, Any]:
    fn = _checks_fn("data_promote_header_row")
    if fn is None:
        return {"df": df, "promoted": 0}
    return dict(fn(df, raw_rows=raw_rows))


def _raw_rows(raw: pd.DataFrame) -> list[list[str | None]]:
    """``lapply(seq_len(nrow(raw)), function(i) as.character(raw[i, , drop = TRUE]))``.

    ``raw[i, , drop = TRUE]`` of a one-column frame is a vector, whose
    ``as.character()`` keeps every ``NA``; of a wider frame it is a list, whose
    ``as.character()`` keeps a character ``NA`` but turns any other ``NA``
    into ``"NA"`` (a date is its day number, a date-time its seconds).
    """
    from metacheck.datacheck._kinds import row_texts

    return row_texts(raw)


_DATA_READ_CACHE_LOCK = threading.Lock()
_DATA_READ_CACHE_MAX_BYTES = 128 * 1024 * 1024
_BINARY_FULL_READ_EXTS = frozenset(
    ("sav", "dta", "sas7bdat", "por", "rds", "rda", "rdata", "jasp", "omv")
)


def _clone_cached_df(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy(deep=True)
    if df.attrs:
        try:
            out.attrs = copy.deepcopy(df.attrs)
        except Exception:
            out.attrs = dict(df.attrs)
    return out


def data_read_head(
    path: str | os.PathLike[str], n_rows: float = 5, sheet: str | int | None = None
) -> pd.DataFrame | None:
    """Read the head of a data file regardless of format.

    Port of ``R/data-read.R::data_read_head()``: delimited text (``.csv``,
    ``.txt``, ``.tsv``, ``.dat``, ``.tab``, ``.table``; delimiter and header
    detected, Qualtrics header rows stripped, misplaced headers promoted), Excel,
    OpenDocument, SPSS/Stata/SAS, JASP/jamovi and R data files. ``n_rows = math.inf``
    reads everything; *sheet* selects a spreadsheet sheet (name or 1-based index).
    Files at or above ``metacheck.memory_guard_mb`` are read in a watched child
    process. Returns ``None`` on failure or for an unsupported format (with a
    warning when reading failed).
    """
    from metacheck.core.scope import derived_cache
    from metacheck.datacheck._memory_guard import (
        OutOfMemoryError,
        _memory_guard_needed,
        _run_memory_guarded,
        _warn_out_of_memory,
    )

    path = str(path)
    ext = _tolower(_file_ext(path) or "")
    if _is_one_line_text(path):  # no table (#908)
        return None
    # a large file is read in a separate process that is stopped before the
    # computer runs out of memory (.run_memory_guarded())
    if _memory_guard_needed(path):
        try:
            return _run_memory_guarded(
                data_read_head,
                (path, n_rows, sheet),
                what=_r_basename(path),
            )
        except OutOfMemoryError as exc:
            _warn_out_of_memory(exc)
            return None
        except Exception as exc:
            warnings.warn(f"Could not read {_r_basename(path)}: {exc}", stacklevel=2)
            return None

    from metacheck.datacheck import _files_readers as readers

    run_cache = derived_cache()
    cache_id: tuple[str, int, int, str | int | None] | None = None
    if run_cache is not None:
        try:
            st = os.stat(path)
            cache_id = (os.path.realpath(path), st.st_mtime_ns, st.st_size, sheet)
        except OSError:
            cache_id = None
        if cache_id is not None:
            with _DATA_READ_CACHE_LOCK:
                raw_bucket = run_cache.get("_data_read_head")
                if isinstance(raw_bucket, dict):
                    hit = raw_bucket.get((*cache_id, n_rows))
                    if isinstance(hit, pd.DataFrame):
                        return _clone_cached_df(hit)
                    if math.isfinite(n_rows) and ext in _BINARY_FULL_READ_EXTS:
                        full_hit = raw_bucket.get((*cache_id, math.inf))
                        if isinstance(full_hit, pd.DataFrame):
                            return _clone_cached_df(full_hit.iloc[: int(n_rows)])

    try:
        df: pd.DataFrame | None
        if ext in ("csv", "txt", "tsv", "dat", "tab", "table"):
            sep = _delimiter(path, ext)
            hdr = _detect_header(path, sep)
            if _is_single_field_blob(path, sep):
                return None
            df = _read_delim_fast(path, sep=sep, header=hdr, n_rows=n_rows)
            if not hdr and df is not None and df.shape[1] > 0:
                _set_names(df, [f"col_{j}" for j in range(1, df.shape[1] + 1)])
            df = _utf8_repair_df(df)
            if df is not None and _is_qualtrics(df):
                df = _strip_qualtrics(df)
            if df is not None and len(df) >= 1:
                try:
                    raw = _utf8_repair_df(
                        _read_delim_fast(
                            path, sep=sep, header=False, n_rows=readers.HEADER_SCAN_ROWS
                        )
                    )
                except Exception:
                    raw = None
                if raw is not None and len(raw) >= 2:
                    df = _promote_header(df, _raw_rows(raw))["df"]
        elif ext in ("xlsx", "xls", "ods", "fods"):
            df = readers.read_sheet_head(
                path,
                ext,
                n_rows,
                sheet,
                is_qualtrics=_is_qualtrics,
                strip_qualtrics=_strip_qualtrics,
                promote=lambda d, raw: _promote_header(d, _raw_rows(_utf8_repair_df(raw))),  # type: ignore[arg-type]
            )
        elif ext in ("sav", "dta", "sas7bdat", "por"):
            df = readers.read_stat_file(path, ext, n_rows)
        elif ext in ("jasp", "omv"):
            df = readers.read_jasp_omv(path, ext, n_rows)
        elif ext == "rds":
            # made with save(), not saveRDS(): readRDS() refuses it ("unknown input
            # format"), load() opens it (Lakens/tue_datamanager_check#5, item 3)
            if _rds_is_workspace(path):
                df = _read_rdata_isolated(path, n_rows)
            else:
                from metacheck.datacheck._files_rdata import (
                    RObject,
                    is_data_frame,
                    r_frame_to_pandas,
                    read_rds,
                )

                namespaces: list[str] = []
                obj = read_rds(path, namespaces=namespaces)
                # is_s4 first: an S4 class built on data.frame goes through
                # _rds_object_table() so data_check records its class/package (#826)
                if isinstance(obj, RObject) and not obj.is_s4 and is_data_frame(obj):
                    df = r_frame_to_pandas(obj, n_rows, subset=False, plain=True)
                else:
                    df = _rds_object_table(obj, path, namespaces, n_rows=n_rows)
        elif ext in ("rda", "rdata"):
            df = _read_rdata_isolated(path, n_rows)
        else:
            df = None
        df = _utf8_repair_df(df)
        # only on a whole file: the first rows alone cannot show a column is empty
        if df is not None and not math.isfinite(n_rows):
            df = _drop_trailing_blank_cols(df)
        if df is not None and run_cache is not None and cache_id is not None:
            try:
                nbytes = int(df.memory_usage(index=True, deep=False).sum())
            except Exception:
                nbytes = 0
            with _DATA_READ_CACHE_LOCK:
                used_raw = run_cache.get("_data_read_head_bytes", 0)
                used = used_raw if isinstance(used_raw, int) else 0
                if used + nbytes <= _DATA_READ_CACHE_MAX_BYTES:
                    bucket_out = run_cache.setdefault("_data_read_head", {})
                    if isinstance(bucket_out, dict):
                        bucket_out[(*cache_id, n_rows)] = _clone_cached_df(df)
                        run_cache["_data_read_head_bytes"] = used + nbytes
        return df
    except OutOfMemoryError as exc:
        _warn_out_of_memory(exc)
        return None
    except Exception as exc:
        msg = str(exc)
        if "time limit" in msg.lower():
            raise
        warnings.warn(f"Could not read {_r_basename(path)}: {msg}", stacklevel=2)
        return None


def _drop_trailing_blank_cols(df: pd.DataFrame) -> pd.DataFrame:
    """Port of ``.drop_trailing_blank_cols()``: leave out the columns at the right end of a table
    that have neither a name (one the reader invented, see ``_is_placeholder_name()``) nor any
    value.

    A spreadsheet saved with every column it can hold (16,384 in Excel) gave a CSV of 16,383
    fields, of which about 140 had a name, and data_check reported 16,296 empty columns for that
    one file (#695, point 31). Only from the right end, and only while both hold: a column with a
    name or a value, and every column left of it, stays. ``df.attrs["blank_cols_dropped"]`` is the
    number left out.
    """
    from metacheck.datacheck._checks_format import _is_placeholder_name

    ncol = df.shape[1]
    if ncol < 2:
        return df

    def blank(j: int) -> bool:
        col = df.iloc[:, j]
        if col.dtype == object or isinstance(col.dtype, pd.StringDtype | pd.CategoricalDtype):
            na = col.isna().to_numpy()
            txt = col.astype(object).where(~col.isna(), "").astype(str).str.strip(" \t\r\n")
            return bool(((txt == "").to_numpy() | na).all())
        return bool(col.isna().all())

    nms = [str(c) for c in df.columns]
    keep_to = ncol
    while keep_to > 1 and _is_placeholder_name(nms[keep_to - 1])[0] and blank(keep_to - 1):
        keep_to -= 1
    if keep_to == ncol:
        return df
    attrs = dict(df.attrs)
    out = df.iloc[:, :keep_to].copy()
    out.attrs = attrs
    col_attrs = attrs.get("col_attrs")
    if isinstance(col_attrs, dict):
        kept = set(nms[:keep_to])
        out.attrs["col_attrs"] = {k: v for k, v in col_attrs.items() if k in kept}
    out.attrs["blank_cols_dropped"] = ncol - keep_to
    return out


def _rds_is_workspace(path: str | os.PathLike[str]) -> bool:
    """Whether an ``.rds`` file is really an R workspace (``.rds_is_workspace()``).

    Made with ``save()`` rather than ``saveRDS()``: after decompressing (gzip,
    bzip2, xz or none) it starts with ``RDX`` / ``RDA`` / ``RDB`` and a format
    version, where a ``saveRDS()`` file starts with ``X\\n`` or ``A\\n``
    (Lakens/tue_datamanager_check#5, item 3).
    """
    import bz2
    import gzip
    import lzma

    try:
        with open(path, "rb") as fh:
            head = fh.read(6)
        opener: Any = (
            gzip.open
            if head[:2] == b"\x1f\x8b"
            else bz2.open
            if head[:3] == b"BZh"
            else lzma.open
            if head[:6] == b"\xfd7zXZ\x00"
            else open
        )
        with opener(path, "rb") as fh:
            magic = fh.read(4)
    except (OSError, EOFError, lzma.LZMAError):
        return False
    return len(magic) == 4 and re.fullmatch(rb"RD[XAB][23]", magic) is not None


def _csv_is_space_separated(path: str | os.PathLike[str] | None) -> bool:
    """Does a ``.csv`` look separated by spaces rather than commas (``.csv_is_space_separated()``)?

    ``_sniff_delimiter()`` never considers a space, so such a file reads as one
    column of text and none of its columns are checked. This only decides
    whether to warn the author; the file is not re-read with spaces as the
    separator, which could misread a one-column file of phrases ("red house").
    It is therefore strict: the first lines (up to 6, comments and blank lines
    skipped) hold none of the delimiters ``_sniff_delimiter()`` knows, each
    splits on spaces into the same number (>= 3) of fields, and at least one
    value below the first line is a number.
    """
    if path is None or not os.path.exists(path):
        return False
    try:
        with open(path, "rb") as fh:
            raw = fh.read(65536)
    except OSError:
        return False
    text = raw.decode("utf-8", "surrogateescape")
    lines = _utf8_lines(_split_text_lines(text)[:20])
    stripped = [(ln or "").strip(" \t\r\n") for ln in lines]
    kept = [ln for ln in stripped if ln != "" and not ln.startswith("#")][:6]
    if len(kept) < 2 or any(re.search(r"[,;\t|]", ln) for ln in kept):
        return False
    fields = [re.split(" +", ln) for ln in kept]
    n = [len(f) for f in fields]
    if n[0] < 3 or any(k != n[0] for k in n):
        return False
    nums = [as_float(v) for f in fields[1:] for v in f]
    return any(v is not None and not math.isnan(v) for v in nums)


def _data_file_sheets(path: str | os.PathLike[str]) -> list[str] | None:
    """The sheets of a spreadsheet (``.xlsx``, ``.xls``, ``.ods``, ``.fods``), else ``None``.

    ``None`` too for a file that cannot be read (``.data_file_sheets()``).
    """
    from metacheck.datacheck._memory_guard import OutOfMemoryError, _warn_out_of_memory
    from metacheck.datacheck._spreadsheet_blocks import _excel_sheets_safe, _ods_sheets_safe

    path = str(path)
    ext = _tolower(_file_ext(path) or "")
    try:
        if ext in ("xlsx", "xls"):
            return _excel_sheets_safe(path)
        if ext in ("ods", "fods"):
            return _ods_sheets_safe(path)
    except OutOfMemoryError as exc:
        _warn_out_of_memory(exc)
        return None
    except Exception:
        return None
    return None


def _sheet_is_notes(sheet: Sequence[str | None]) -> list[bool]:
    """Whether a sheet's name says it holds notes or a codebook rather than data."""
    return list(
        grepl(
            r"^(read ?me|notes?|legend|info(rmation)?|meta ?data|about|description|code ?book|(data )?dictionary)$",
            [None if s is None else s.strip(" \t\r\n").lower() for s in sheet],
        )
    )


_R_MODEL_CLASSES: frozenset[str] = frozenset(
    {
        "lm",
        "glm",
        "mlm",
        "merMod",
        "lmerMod",
        "glmerMod",
        "nlmerMod",
        "brmsfit",
        "stanfit",
        "stanreg",
        "gam",
        "lavaan",
        "rfsrc",
        "randomForest",
        "train",
        "nls",
        "coxph",
        "survreg",
        "MCMCglmm",
        "glmmTMB",
        "betareg",
        "polr",
        "clm",
        "clmm",
        "htest",
        "aov",
        "Arima",
        "mira",
        "mipo",
    }
)


def _r_object_tables(
    obj: Any,
    where: str = "",
    top: int = 0,
    max_nodes: int = 10000,
    max_depth: int = 8,
) -> dict[str, list[dict[str, Any]]]:
    """Tables, classes and fitted models inside a deserialized R object (``#826``).

    Port of ``R/data-read.R::.r_object_tables()`` operating directly on
    :class:`~metacheck.datacheck._files_rdata.RObject` trees (or a Python
    list/dict of them) without invoking R. Returns ``{"tables": [...],
    "classes": [...], "models": [...]}`` with ``tables`` ranked best-first.
    """
    from metacheck._r.base import r_sort_key
    from metacheck.datacheck._files_rdata import (
        BCODESXP,
        BUILTINSXP,
        CHARSXP,
        CLOSXP,
        DOTSXP,
        ENVSXP,
        EXPRSXP,
        EXTPTRSXP,
        INTSXP,
        LANGSXP,
        LGLSXP,
        MISSINGARG_SXP,
        NILSXP,
        PERSISTSXP,
        PROMSXP,
        REALSXP,
        SPECIALSXP,
        STRSXP,
        SYMSXP,
        UNBOUNDVALUE_SXP,
        VECSXP,
        WEAKREFSXP,
        RObject,
        _row_names_len,
        _strvec,
    )

    skip_types = frozenset(
        {
            NILSXP,
            ENVSXP,
            CLOSXP,
            BUILTINSXP,
            SPECIALSXP,
            SYMSXP,
            LANGSXP,
            EXPRSXP,
            EXTPTRSXP,
            WEAKREFSXP,
            BCODESXP,
            PROMSXP,
            CHARSXP,
            DOTSXP,
            UNBOUNDVALUE_SXP,
            MISSINGARG_SXP,
            PERSISTSXP,
        }
    )
    matrix_types = frozenset({LGLSXP, INTSXP, REALSXP, STRSXP})

    tables: list[dict[str, Any]] = []
    classes: list[dict[str, Any]] = []
    models: list[dict[str, Any]] = []
    n = 0

    def visit(x: Any, where_: str, depth: int) -> None:
        nonlocal n
        n += 1
        if n > max_nodes or depth > max_depth:
            return
        if isinstance(x, dict):
            x = RObject(
                VECSXP,
                list(x.values()),
                {"names": RObject(STRSXP, [str(k) for k in x])},
            )
        elif isinstance(x, list | tuple):
            x = RObject(VECSXP, list(x))
        if not isinstance(x, RObject) or x.type in skip_types:
            return
        att = x.attrs
        cls_obj = att.get("class")
        cls_names: list[str] = []
        if isinstance(cls_obj, RObject) and cls_obj.type == STRSXP:
            cls_names = [c for c in (cls_obj.value or []) if c is not None]
        if cls_names:
            pkg_obj = cls_obj.attrs.get("package") if isinstance(cls_obj, RObject) else None
            pkg_vec = _strvec(pkg_obj) if pkg_obj is not None else []
            pkg = pkg_vec[0] if pkg_vec and pkg_vec[0] is not None else None
            classes.append({"class": cls_names[0], "package": pkg, "where": where_})

        # fitted model: a class in _R_MODEL_CLASSES, or a call in a "call" slot/element
        calls: list[Any] = [v for k, v in att.items() if k.lower() == "call"]
        if x.type == VECSXP and "names" in att:
            nm_vec = _strvec(att["names"])
            for j, nm in enumerate(nm_vec):
                if nm is not None and nm.lower() == "call":
                    if j < len(x.value or []):
                        calls.append(x.value[j])
                    break
        if any(c in _R_MODEL_CLASSES for c in cls_names) or any(
            isinstance(c, RObject) and c.type == LANGSXP for c in calls
        ):
            models.append({"where": where_, "depth": depth})
            return

        dim_obj = att.get("dim")
        dim_vals = (
            [int(v) for v in dim_obj.value]
            if isinstance(dim_obj, RObject) and dim_obj.type == INTSXP and dim_obj.value is not None
            else None
        )
        if (
            x.type == VECSXP
            and "row.names" in att
            and "names" in att
            and (dim_vals is None or len(dim_vals) != 2)
        ):
            nr = _row_names_len(att["row.names"])
            nc = len(_strvec(att["names"]))
            if nr > 0 and nc > 0:
                tables.append(
                    {
                        "value": x,
                        "where": where_,
                        "kind": "data frame",
                        "depth": depth,
                        "rows": nr,
                        "cols": nc,
                    }
                )
            return

        if x.type in matrix_types and dim_vals is not None and len(dim_vals) == 2:
            if dim_vals[0] > 0 and dim_vals[1] > 0:
                tables.append(
                    {
                        "value": x,
                        "where": where_,
                        "kind": "matrix",
                        "depth": depth,
                        "rows": dim_vals[0],
                        "cols": dim_vals[1],
                    }
                )
            return

        if x.is_s4:
            for slot in att:
                if slot != "class":
                    visit(att[slot], f"{where_}@{slot}", depth + 1)
        if x.type == VECSXP:
            nm_obj = att.get("names")
            elt_names = _strvec(nm_obj) if nm_obj is not None else None
            for j, elt in enumerate(x.value or []):
                part = (
                    f"${elt_names[j]}"
                    if (
                        elt_names is not None
                        and j < len(elt_names)
                        and elt_names[j] is not None
                        and elt_names[j] != ""
                    )
                    else f"[[{j + 1}]]"
                )
                visit(elt, f"{where_}{part}", depth + 1)

    visit(obj, where, 0)
    if tables:
        tables.sort(
            key=lambda t: (
                t["kind"] != "data frame",
                t["depth"] > top,
                -float(t["rows"]) * float(t["cols"]),
                r_sort_key(t["where"]),
            )
        )
    return {"tables": tables, "classes": classes, "models": models}


def _r_object_table(found: Mapping[str, Any], *, n_rows: float = math.inf) -> pd.DataFrame | None:
    """Convert one table found by :func:`_r_object_tables` to a plain DataFrame.

    Port of ``R/data-read.R::.r_object_table()``: data frames drop columns whose
    row count disagrees with ``row.names`` (counting S4 columns from their stored
    structure); matrices become data frames of their columns (``V1``, ``V2``, ...
    when unnamed). Returns ``None`` when no valid columns remain.
    """
    from metacheck.datacheck._files_rdata import (
        INTSXP,
        NA_INTEGER,
        STRSXP,
        VECSXP,
        RObject,
        _row_names_len,
        _strvec,
        r_frame_to_pandas,
    )

    x = found.get("value")
    if not isinstance(x, RObject):
        return None
    att = x.attrs
    if found.get("kind") == "matrix":
        dim_obj = att.get("dim")
        if not isinstance(dim_obj, RObject) or dim_obj.value is None or len(dim_obj.value) != 2:
            return None
        nr, nc = int(dim_obj.value[0]), int(dim_obj.value[1])
        if nr <= 0 or nc <= 0 or x.value is None or len(x.value) < nr * nc:
            return None
        dn = att.get("dimnames")
        col_names: list[str] = []
        if isinstance(dn, RObject) and dn.type == VECSXP and dn.value and len(dn.value) >= 2:
            cn = _strvec(dn.value[1])
            if len(cn) == nc:
                col_names = [f"V{j + 1}" if (c is None or c == "") else c for j, c in enumerate(cn)]
        if not col_names:
            col_names = [f"V{j + 1}" for j in range(nc)]
        cols = [RObject(x.type, x.value[j * nr : (j + 1) * nr]) for j in range(nc)]
        df_robj = RObject(
            VECSXP,
            cols,
            {
                "names": RObject(STRSXP, col_names),
                "row.names": RObject(INTSXP, np.array([NA_INTEGER, -nr], dtype=np.int32)),
                "class": RObject(STRSXP, ["data.frame"]),
            },
        )
        return r_frame_to_pandas(df_robj, n_rows, subset=False, plain=True)

    y = list(x.value or [])
    rn = att.get("row.names")
    nr = _row_names_len(rn)

    def col_rows(v: Any) -> int:
        if not isinstance(v, RObject):
            return 0
        dim = v.attrs.get("dim")
        if (
            isinstance(dim, RObject)
            and dim.type == INTSXP
            and dim.value is not None
            and len(dim.value) >= 1
        ):
            return int(dim.value[0])
        v_rn = v.attrs.get("row.names")
        if v_rn is not None and (v.is_s4 or "data.frame" in v.classes):
            return _row_names_len(v_rn)
        return len(v)

    keep_idx = [j for j, v in enumerate(y) if col_rows(v) == nr]
    if not keep_idx:
        return None
    nm_all = _strvec(att.get("names"))
    nm_padded: list[str | None] = (nm_all + [None] * len(y))[: len(y)]
    kept_names = [
        f"V{j + 1}" if (nm_padded[j] is None or nm_padded[j] == "") else str(nm_padded[j])
        for j in keep_idx
    ]
    plain_df = RObject(
        VECSXP,
        [y[j] for j in keep_idx],
        {
            "names": RObject(STRSXP, kept_names),
            "row.names": rn,
            "class": RObject(STRSXP, ["data.frame"]),
        },
    )
    return r_frame_to_pandas(plain_df, n_rows, subset=False, plain=True)


_MISSING_NS_RX = re.compile(r"(?<=namespace .)[A-Za-z0-9.]+(?=. is not available)")
_BARE_PKG_RX = re.compile(r"^[A-Za-z0-9.]+$")


def _r_object_info(
    found: Mapping[str, Any],
    warnings: Sequence[str] = (),
    chosen: Mapping[str, Any] | None = None,
    workspace: bool = False,
) -> dict[str, Any]:
    """Metadata ``data_check`` records for a non-data-frame R object (``#826``, ``#843``).

    Port of ``R/data-read.R::.r_object_info()``. Computes missing packages
    without invoking R by treating any package outside
    :data:`~metacheck.datacheck._files_rdata._STANDARD_R_PACKAGES` as missing.
    """
    from metacheck.datacheck._files_rdata import _STANDARD_R_PACKAGES

    classes = list(found.get("classes") or ())
    root = [k for k in classes if k.get("where") == ""]
    outer = root[0] if (root and not workspace) else {"class": None, "package": None}

    pkgs: list[str] = []
    for k in classes:
        p = k.get("package")
        if p is not None and str(p) != "":
            pkgs.append(str(p))
    for w in warnings:
        if not w:
            continue
        m = _MISSING_NS_RX.search(str(w))
        if m:
            pkgs.append(m.group(0))
        elif _BARE_PKG_RX.match(str(w)):
            pkgs.append(str(w))

    missing = list(dict.fromkeys(p for p in pkgs if p not in _STANDARD_R_PACKAGES))
    inside = chosen is not None and (
        not workspace or chosen.get("kind") == "matrix" or int(chosen.get("depth") or 0) > 1
    )
    where_val = None if chosen is None else re.sub(r"^\$", "", str(chosen.get("where") or ""))
    return {
        "class": outer.get("class"),
        "package": outer.get("package"),
        "where": where_val,
        "kind": None if chosen is None else chosen.get("kind"),
        "n_tables": len(found.get("tables") or ()),
        "missing": missing,
        "inside": inside,
        "workspace": bool(workspace),
    }


def _rds_object_table(
    obj: Any,
    path: str | os.PathLike[str],
    warnings: Sequence[str] = (),
    *,
    n_rows: float = math.inf,
) -> pd.DataFrame | None:
    """Best table inside an ``.rds`` object that is not a plain data frame (``#826``).

    Port of ``R/data-read.R::.rds_object_table()``: records what was found via
    :func:`~metacheck.datacheck._read_file._file_facts_put` under ``"r_object"``.
    """
    from metacheck.datacheck._read_file import _file_facts_put

    found = _r_object_tables(obj)
    chosen: dict[str, Any] | None = None
    df: pd.DataFrame | None = None
    for t in found["tables"]:
        df = _r_object_table(t, n_rows=n_rows)
        if df is not None:
            chosen = t
            break
    _file_facts_put(path, "r_object", _r_object_info(found, warnings, chosen))
    return df


def _read_rdata_isolated(path: str | os.PathLike[str], n_rows: float = 5) -> pd.DataFrame | None:
    """The best table in an ``.RData``/``.rda`` workspace (head of *n_rows*).

    Port of ``R/data-read.R::.read_rdata_isolated()``: searches every top-level
    workspace object with :func:`_r_object_tables` (``top = 1``, so a workspace
    data frame always beats a table nested inside another object, and the largest
    wins ties) and stores the R-object metadata in per-file facts (``#826``).
    Nothing is evaluated because the serialization format is parsed directly.
    """
    from metacheck._r.base import r_sort_key
    from metacheck.datacheck._files_rdata import STRSXP, VECSXP, RObject, read_rdata
    from metacheck.datacheck._read_file import _file_facts_put

    found: dict[str, list[dict[str, Any]]] = {"tables": [], "classes": [], "models": []}
    chosen: dict[str, Any] | None = None
    df: pd.DataFrame | None = None
    try:
        pairs = read_rdata(os.fspath(path))
        # load() into an environment overwrites duplicate names; as.list() drops
        # dot-prefixed hidden objects and orders by name
        bindings = {k: v for k, v in pairs if not k.startswith(".")}
        ordered_names = sorted(bindings, key=r_sort_key)
        objs = RObject(
            VECSXP,
            [bindings[k] for k in ordered_names],
            {"names": RObject(STRSXP, ordered_names)},
        )
        found = _r_object_tables(objs, top=1)
        for t in found["tables"]:
            try:
                cand = _r_object_table(t, n_rows=n_rows)
            except Exception:
                cand = None
            if cand is not None:
                chosen = t
                df = cand
                break
    except Exception:
        return None
    _file_facts_put(
        path,
        "r_object",
        _r_object_info(found, chosen=chosen, workspace=True),
    )
    return df


def rscript_path() -> str | None:
    """Path to an ``Rscript`` executable (``rscript_path()``).

    R returns the running installation's Rscript. pytacheck has no R of its
    own: this is ``$METACHECK_RSCRIPT``, ``$PYTACHECK_RSCRIPT`` or the first ``Rscript`` on ``PATH``
    (``None`` when there is none). pytacheck itself never needs it.
    """
    env = env_get("RSCRIPT")
    if env:
        return env
    return shutil.which("Rscript.exe" if sys.platform == "win32" else "Rscript")


# -----------------------------------------------------------------------------
# Likert scale detection
# -----------------------------------------------------------------------------


def _likert_values(x: Any) -> np.ndarray:
    """The finite numeric values of *x* (R: ``x[!is.na(x) & is.finite(x)]``) as doubles.

    Strings and missing values are dropped; numeric arrays and Series take a
    vectorised path.
    """
    arr: np.ndarray | None = None
    if isinstance(x, pd.Series):
        if pd.api.types.is_numeric_dtype(x.dtype) or pd.api.types.is_bool_dtype(x.dtype):
            arr = x.to_numpy(dtype=float, na_value=np.nan)
    elif isinstance(x, np.ndarray | list | tuple):
        try:
            a = np.asarray(x)
        except (TypeError, ValueError, OverflowError):
            a = None
        if a is not None and a.dtype.kind in "biuf":
            arr = a.astype(float, copy=False).ravel()
    if arr is None:
        arr = np.array(
            [float(v) for v in _as_list(x) if v is not None and not isinstance(v, str)],
            dtype=float,
        )
    finite: np.ndarray = arr[np.isfinite(arr)]
    return finite


def _detect_likert_scale(
    x: Any,
    max_levels: int = 23,
    min_core: int = 3,
    min_coverage: float = 0.90,
    common_frac: float = 0.01,
) -> dict[str, Any] | None:
    """Detect a Likert / rating scale in a numeric column and infer its range.

    Port of ``.detect_likert_scale()``: the dense consecutive core around the
    modal level, the floor anchored to 0/1, and everything outside the accepted
    range returned as ``suspects``. ``None`` when the column is not a scale.
    """
    vals = _likert_values(x)
    if vals.size < 20:
        return None
    if bool(np.any(vals != np.round(vals))):
        return None
    # as.integer(round(x)): beyond .Machine$integer.max the value becomes NA,
    # which still counts in n but is no level and never a suspect
    xs = vals[np.abs(vals) <= 2147483647].astype(np.int64)
    levels, counts_arr = np.unique(xs, return_counts=True)
    u = [int(v) for v in levels]
    if len(u) < 2 or len(u) > max_levels:
        return None
    counts = dict(zip(u, (int(c) for c in counts_arr), strict=True))
    lv = u
    cnt = [counts[v] for v in lv]
    n = int(vals.size)
    mode_i = cnt.index(max(cnt))
    common_floor = max(common_frac * n, 2)
    is_common = [c >= common_floor for c in cnt]
    lo = hi = lv[mode_i]

    def extend(direction: int) -> None:
        nonlocal lo, hi
        while True:
            cand = [p for p in lv if p > hi] if direction > 0 else [p for p in lv if p < lo]
            if not cand:
                break
            nxt = min(cand) if direction > 0 else max(cand)
            gap = abs(nxt - (hi if direction > 0 else lo))
            ni = lv.index(nxt)
            if gap == 1 or (is_common[ni] and -11 <= nxt <= 11):
                if direction > 0:
                    hi = nxt
                else:
                    lo = nxt
            else:
                break

    extend(+1)
    extend(-1)
    if hi - lo + 1 < min_core:
        return None
    floor_inferred: list[int] = []
    natural_floor = 0 if 0 in counts else 1
    if natural_floor < lo <= natural_floor + 2 and natural_floor >= -11:
        floor_inferred = [v for v in range(natural_floor, lo) if v not in counts]
        lo = natural_floor
    if lo < -11 or hi > 11:
        return None
    coverage = int(np.count_nonzero((xs >= lo) & (xs <= hi))) / n
    if coverage < min_coverage:
        return None
    suspects = [v for v in u if not lo <= v <= hi]
    levels_present = [v for v in range(lo, hi + 1) if v in counts]
    inf = ""
    if floor_inferred:
        inf = (
            f"; inferred the unobserved floor value{plural(len(floor_inferred))} "
            f"{', '.join(str(v) for v in floor_inferred)} to make it a {natural_floor}-based scale"
        )
    note = (
        f"Detected a {lo}-{hi} rating scale (levels observed: "
        f"{', '.join(str(v) for v in levels_present)}{inf})."
    )
    return {
        "lo": lo,
        "hi": hi,
        "levels_present": levels_present,
        "coverage": coverage,
        "suspects": suspects,
        "floor_inferred": floor_inferred,
        "note": note,
    }
