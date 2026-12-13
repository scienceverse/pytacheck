"""Codebook file parsing (part of :mod:`metacheck.datacheck.columns`).

Port of ``parse_codebook()`` and its file-format back-ends in
``R/data_check_helpers.R``: delimited text (``utils::read.delim()`` via
:mod:`metacheck.datacheck._files_delim`), JSON, markdown pipe tables,
Excel / OpenDocument spreadsheets (every sheet), haven / JASP / jamovi
embedded labels, Qualtrics ``.qsf``, and plain-text extraction of docx / pdf /
rtf / odt for the LLM tier.

PDF text is read with poppler's ``pdftotext -layout`` (what ``pdftools``
wraps), found on ``PATH``, via ``$PYTACHECK_PDFTOTEXT``, or next to
``$PYTACHECK_RSCRIPT``: that is the parity engine. Without it ``pypdf``'s
layout mode (the ``data`` extra) is used, whose text can differ on some PDFs.
"""

from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, cast

import pandas as pd

from metacheck._env import env_get
from metacheck._r.base import slashed, trimws
from metacheck._r.frames import bind_rows
from metacheck._r.regex import grep, gsub, strsplit, sub
from metacheck.datacheck._columns_labels import (
    _cb_is_definition_line,
    _chr,
    _chr_vec,
    _encode_value_labels,
    _extract_codebook_positional,
    _extract_haven_labels,
    _extract_structured_codebook,
    _find_codebook_cols,
    _json_loads,
    _json_scalar_chr,
    _JsonObject,
    _missing_from_value_labels,
    _na,
    _tolower,
    _unlist_scalars,
    _valid_utf8,
    _vl_split_pairs,
    chr_frame,
)

# -----------------------------------------------------------------------------
# Small R emulations
# -----------------------------------------------------------------------------


def _file_ext(path: str) -> str:
    """``tools::file_ext()`` (``""`` for a path that is not valid UTF-8)."""
    from metacheck.datacheck._strings import file_ext1

    return file_ext1(path)


def _basename(path: str | os.PathLike[str]) -> str:
    """R ``basename()`` (trailing separators removed first)."""
    s = slashed(os.fspath(path)).rstrip("/")
    return s.rsplit("/", 1)[-1] if s else ""


def _split_lines(data: bytes) -> list[bytes]:
    """Lines as R ``readLines()`` splits them (LF, CRLF, CR; NUL ends a line)."""
    out: list[bytes] = []
    i, n = 0, len(data)
    start = 0
    while i < n:
        c = data[i]
        if c == 0x0A or c == 0x0D:
            out.append(data[start:i])
            if c == 0x0D and i + 1 < n and data[i + 1] == 0x0A:
                i += 1
            start = i + 1
        i += 1
    if start < n:
        out.append(data[start:])
    return [ln.split(b"\0", 1)[0] for ln in out]


def _read_lines_bytes(path: str | os.PathLike[str], n: int = -1) -> list[bytes]:
    data = Path(path).read_bytes()
    if data[:3] == b"\xef\xbb\xbf":
        data = data[3:]
    lines = _split_lines(data)
    return lines if n < 0 else lines[:n]


def _read_lines(path: str | os.PathLike[str], n: int = -1) -> list[str]:
    """R ``readLines(path, warn = FALSE)`` in a UTF-8 locale (bytes kept as-is)."""
    return [ln.decode("utf-8", "surrogateescape") for ln in _read_lines_bytes(path, n)]


def _read_utf8_lines(path: str | os.PathLike[str], n: int = -1) -> list[str]:
    """``.utf8_lines(readLines(path, warn = FALSE))``: invalid UTF-8 lines read as Latin-1.

    A text codebook in an older encoding no longer stops the string operations that follow
    (metacheck 0.4.4.18).
    """
    from metacheck.datacheck.files import _utf8_lines

    return cast(list[str], _utf8_lines(_read_lines(path, n)))


def _seq_len(n: float) -> range:
    """R ``seq_len(n)`` as 0-based indices (a negative or NA *n* is an error)."""
    if n != n or n < 0:
        raise ValueError("argument must be coercible to non-negative integer")
    return range(int(n))


def _r_split(s: str, sep: str = "\n") -> list[str]:
    """``strsplit(s, sep)[[1]]`` for a literal separator (no trailing empty piece)."""
    return [p for p in strsplit(s, sep, fixed=True) if p is not None]


# -----------------------------------------------------------------------------
# Markdown pipe tables
# -----------------------------------------------------------------------------

_RX_MD_RULE = "^[[:space:]]*[|][[:space:]:-]*[-][[:space:]:|-]*$"


def _md_cells(x: str) -> list[str]:
    x = sub("^[[:space:]]*[|]", "", x)
    x = sub("[|][[:space:]]*$", "", x)
    return [trimws(p) for p in strsplit(x, "[|]") if p is not None]


def _extract_markdown_codebook(
    path: str | os.PathLike[str], src: str, observed: Any = None
) -> pd.DataFrame | None:
    """Parse a GitHub-flavoured markdown pipe table into a codebook.

    Port of ``.extract_markdown_codebook()``: every separator rule whose
    preceding row is a codebook header starts a table, read until the first
    line without a ``|``.
    """
    try:
        raw = _read_lines_bytes(path)
    except OSError:
        return None
    if not raw:
        return None
    from metacheck.datacheck.files import _utf8_lines

    # `iconv(ln, to = "UTF-8", sub = "")` of lines made valid by .utf8_lines() changes nothing
    ln = cast(list[str], _utf8_lines([b.decode("utf-8", "surrogateescape") for b in raw]))
    rules = [i for i in grep(_RX_MD_RULE, ln) if i > 0]
    if not rules:
        return None
    out: list[pd.DataFrame] = []
    for i in rules:
        hdr = [h for h in _md_cells(ln[i - 1]) if h != ""]
        if len(hdr) < 2 or _find_codebook_cols(hdr) is None:
            continue
        body: list[list[str | None]] = []
        j = i + 1
        while j < len(ln) and "|" in ln[j]:
            rw: list[str | None] = list(_md_cells(ln[j]))
            if any(c != "" for c in rw if c is not None):
                rw = (rw + [None] * len(hdr))[: len(hdr)]
                body.append(rw)
            j += 1
        if not body:
            continue
        cols = {k: pd.Series(["" if r[k] is None else r[k] for r in body], dtype="string")
                for k in range(len(hdr))}  # fmt: skip
        df = pd.DataFrame(cols)
        df.columns = pd.Index(hdr, dtype=object)
        one = _extract_structured_codebook(df, src, observed)
        if one is not None and len(one) > 0:
            out.append(one)
    if not out:
        return None
    return bind_rows(out)


# -----------------------------------------------------------------------------
# JSON codebooks
# -----------------------------------------------------------------------------


def _json_field(entry: Any, names_want: list[str]) -> str | None:
    """Port of ``.json_field()``: first non-empty scalar among candidate field names."""
    if not isinstance(entry, _JsonObject):
        return None
    lowered = [_tolower(k) for k in entry.names()]
    for w in names_want:
        if w not in lowered:
            continue
        v = entry[lowered.index(w)][1]
        if v is None or isinstance(v, list):
            continue
        s = _json_scalar_chr(v)
        s = None if s is None else cast(str, trimws(s))
        if s is not None and s != "":
            return s
    return None


def _json_value_labels(vl: Any) -> str | None:
    """Port of ``.json_value_labels()``: a JSON codebook's value-label field as JSON.

    Accepts ``[{"name": "1", "label": "Male"}, ...]``, ``{"1": "Male"}`` and
    ``["1 = Male", ...]``; an empty per-entry label falls back to the code.
    """
    if vl is None or (isinstance(vl, list) and len(vl) == 0):
        return None
    if isinstance(vl, _JsonObject) and not any(isinstance(v, list) for v in vl.values_()):
        return _encode_value_labels(vl.names(), _unlist_scalars(vl.values_()))
    items = vl.values_() if isinstance(vl, _JsonObject) else vl if isinstance(vl, list) else [vl]
    codes: list[str] = []
    labs: list[str] = []
    for v in items:
        if isinstance(v, list):
            cd = _json_field(v, ["name", "value", "code", "level"])
            lb = _json_field(v, ["label", "meaning", "text"])
            if cd is None:
                continue
            codes.append(cd)
            labs.append(cd if lb is None else lb)
        elif v is not None:
            pr = _vl_split_pairs(_json_scalar_chr(v))  # type: ignore[arg-type]
            if pr is not None and pr["lhs"]:
                codes += pr["lhs"]
                labs += pr["rhs"]
    if not codes:
        return None
    return _encode_value_labels(codes, labs)


def _read_json_file(path: str | os.PathLike[str]) -> Any:
    """``jsonlite::fromJSON(path, simplifyVector = FALSE)`` (a UTF-8 BOM is tolerated)."""
    text = Path(path).read_bytes().decode("utf-8", "surrogateescape")
    if text.startswith("\ufeff"):
        text = text[1:]
    return _json_loads(text)


_JSON_CONTAINERS = ("variableMeasured", "variables", "columns", "fields", "codebook", "items")


def _extract_json_codebook(path: str | os.PathLike[str], src: str) -> pd.DataFrame | None:
    """Parse a JSON codebook (an array of per-variable objects, or a wrapper object).

    Port of ``.extract_json_codebook()``; field names are matched leniently.
    """
    try:
        j = _read_json_file(path)
    except (ValueError, OSError):
        return None
    if j is None:
        return None
    if isinstance(j, _JsonObject) and j:
        names = [_tolower(k) for k in j.names()]
        for k in _JSON_CONTAINERS:
            if _tolower(k) in names:
                val = j[names.index(_tolower(k))][1]
                if isinstance(val, list):
                    j = val
                    break
    if not isinstance(j, list) or len(j) == 0:
        return None
    items = j.values_() if isinstance(j, _JsonObject) else j
    entries = [e for e in items if isinstance(e, _JsonObject)]
    if len(entries) < 2:
        return None
    var = [_json_field(e, ["name", "variable", "variable_name", "varname", "column", "id"])
           for e in entries]  # fmt: skip
    lab = [_json_field(e, ["label", "description", "title", "variable_label", "definition"])
           for e in entries]  # fmt: skip
    itm = [_json_field(e, ["item_text", "question", "question_text", "wording", "prompt"])
           for e in entries]  # fmt: skip
    lab = [i if lb is None and i is not None else lb for lb, i in zip(lab, itm, strict=True)]
    keep = [v is not None and v != "" and lb is not None and lb != ""
            for v, lb in zip(var, lab, strict=True)]  # fmt: skip
    if sum(keep) < 2:
        return None
    vl_keys = ("value_label", "value_labels", "values", "levels", "categories")
    vl: list[str | None] = []
    for e in entries:
        f = [k for k in e.names() if _tolower(k) in vl_keys]
        if not f:
            vl.append(None)
            continue
        val = next(v for k, v in e if k == f[0])
        vl.append(_json_value_labels(val))
    idx = [i for i, k in enumerate(keep) if k]
    kept_vl = [vl[i] for i in idx]
    return chr_frame(
        {
            "codebook_variable": [var[i] for i in idx],
            "label": [lab[i] for i in idx],
            "codebook_source": src,
            "group": None,
            "value_labels": kept_vl,
            "missing_values": [_missing_from_value_labels(v) for v in kept_vl],
            "question": [itm[i] for i in idx],
            "coding_instructions": None,
        },
        len(idx),
    )


# -----------------------------------------------------------------------------
# Spreadsheets (Excel / OpenDocument)
# -----------------------------------------------------------------------------


def _unlist_row(df: pd.DataFrame, k: int) -> list[str | None]:
    """``as.character(unlist(df[k, ]))``: NA stays NA, numbers as R prints them."""
    return [_chr(v) for v in df.iloc[k].tolist()]


def _extract_spreadsheet_codebook(
    sheets: Callable[[], list[str]],
    read: Callable[[str | None, bool], pd.DataFrame | None],
    src: str,
    observed: Any,
    header_lookahead: float,
    only: Sequence[str] | None = None,
) -> pd.DataFrame | None:
    """Parse a multi-sheet spreadsheet codebook, format-agnostically.

    Port of ``.extract_spreadsheet_codebook()``: per sheet, the named-header
    parser, then a header-row lookahead, then the positional fallback.
    *sheets* returns the sheet names; ``read(sheet, header)`` one sheet
    (``sheet = None`` is the default sheet). *only* names the sheets to read
    (``parse_codebook()``'s ``sheets``).
    """
    from metacheck.datacheck._memory_guard import OutOfMemoryError

    try:
        sh_names: list[str | None] = list(sheets())
    except OutOfMemoryError:
        raise
    except Exception:
        sh_names = []
    # only the sheets asked for (parse_codebook()'s `sheets`)
    if only is not None:
        keep = set(only)
        sh_names = list(dict.fromkeys(n for n in sh_names if n in keep))
        if not sh_names:
            return None
    if not sh_names:
        sh_names = [None]
    parsed: list[pd.DataFrame] = []
    for sh in sh_names:
        try:
            df = read(sh, True)
        except OutOfMemoryError:
            raise
        except Exception:
            df = None
        if df is None:
            continue
        ssrc = src if sh is None else f"{src} [{sh}]"
        one = _extract_structured_codebook(df, ssrc, observed)
        if one is None:
            try:
                hdrless = read(sh, False)
            except OutOfMemoryError:
                raise
            except Exception:
                hdrless = None
            if hdrless is not None and len(hdrless) > 1:
                for k in _seq_len(min(len(hdrless) - 1, header_lookahead)):
                    hdr = [trimws(v) for v in _unlist_row(hdrless, k)]
                    if _find_codebook_cols(hdr) is None:
                        continue
                    sub_df = hdrless.iloc[k + 1 :].reset_index(drop=True)
                    sub_df.columns = pd.Index(hdr, dtype=object)
                    one = _extract_structured_codebook(sub_df, ssrc, observed)
                    if one is not None:
                        break
        if one is None:
            one = _extract_codebook_positional(df, ssrc)
        if one is not None and len(one) > 0:
            parsed.append(one)
    return bind_rows(parsed) if parsed else None


def _excel_sheets(path: str) -> list[str]:
    from metacheck.datacheck._files_readers import _XlsBook, _XlsxBook

    book = _XlsBook(path) if path.lower().endswith(".xls") else _XlsxBook(path)
    try:
        return list(book.sheet_names)
    finally:
        zf = getattr(book, "zf", None)
        if zf is not None:
            zf.close()


def _ods_root(path: str) -> Any:
    from lxml import etree

    parser = etree.XMLParser(huge_tree=True)
    if path.lower().endswith(".fods"):
        return etree.parse(path, parser=parser).getroot()
    with zipfile.ZipFile(path) as zf:
        return etree.fromstring(zf.read("content.xml"), parser=parser)


def _ods_tables(path: str) -> list[Any]:
    from metacheck.datacheck._files_readers import _OFFICE_NS, _t

    root = _ods_root(path)
    body = root.find(f"{{{_OFFICE_NS}}}body")
    if body is None:
        raise ValueError(f"{path} is not a correct ODS file")
    return list(body.iterfind(f"{{{_OFFICE_NS}}}spreadsheet/{_t('table')}"))


def _ods_sheets(path: str) -> list[str]:
    """``readODS::list_ods_sheets()``."""
    from metacheck.datacheck._files_readers import _t

    return [str(t.get(_t("name")) or "") for t in _ods_tables(path)]


def _read_ods_sheet(path: str, sheet: str | None, col_names: bool) -> pd.DataFrame:
    """``readODS::read_ods(path, sheet, col_names, .name_repair = "unique_quiet")``."""
    from metacheck.datacheck._files_readers import (
        _minty_convert,
        _ods_cell_value,
        _ods_rows,
        _t,
        vec_as_names_unique,
    )

    tables = _ods_tables(path)
    if sheet is None:
        idx = 0
    else:
        names = [str(t.get(_t("name")) or "") for t in tables]
        if sheet not in names:
            raise ValueError(f"No sheet found with name '{sheet}'")
        idx = names.index(sheet)
    if idx >= len(tables):
        return pd.DataFrame()
    rows = _ods_rows(tables[idx], 1, -1)
    width = max((len(r) for r in rows), default=0)
    if width * len(rows) == 0:
        return pd.DataFrame()
    grid = [[_ods_cell_value(c) for c in r] + [""] * (width - len(r)) for r in rows]
    if len(grid) == 1 and col_names:
        final = [s.strip() for s in vec_as_names_unique(list(grid[0]))]
        final = vec_as_names_unique(final)
        out = pd.DataFrame({j: pd.Series([], dtype="string") for j in range(len(final))})
        out.columns = pd.Index(final, dtype=object)
        return out
    header = grid[0] if col_names else [""] * len(grid[0])
    data = grid[1:] if col_names else grid
    names_ = vec_as_names_unique(header)
    cols = [[r[j] for r in data] for j in range(len(header))]
    series = (
        [_minty_convert(c, 1000) for c in cols]
        if data
        else [pd.Series(c, dtype="string") for c in cols]
    )
    names_ = vec_as_names_unique([s.strip() for s in names_])
    out = pd.DataFrame(dict(enumerate(series)))
    out.columns = pd.Index(names_, dtype=object)
    return out


# -----------------------------------------------------------------------------
# PDF / rich text
# -----------------------------------------------------------------------------


def _pdftotext() -> str | None:
    """The ``pdftotext`` executable (PATH, ``$PYTACHECK_PDFTOTEXT``, next to Rscript)."""
    exe = env_get("PDFTOTEXT")
    if exe and Path(exe).exists():
        return exe
    found = shutil.which("pdftotext")
    if found:
        return found
    rscript = env_get("RSCRIPT")
    if rscript:
        cand = Path(rscript).parent / "pdftotext"
        if cand.exists():
            return str(cand)
    return None


def _pdf_text(path: str | os.PathLike[str]) -> list[str] | None:
    """``pdftools::pdf_text()``: one string per page (``None`` on failure)."""
    exe = _pdftotext()
    if exe is not None:
        try:
            res = subprocess.run(  # noqa: S603 - fixed argument list, no shell
                [exe, "-layout", "-enc", "UTF-8", "-q", os.fspath(path), "-"],
                capture_output=True,
                check=False,
                timeout=300,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if res.returncode != 0:
            return None
        pages = res.stdout.decode("utf-8", "replace").split("\f")
        if pages and pages[-1] == "":
            pages = pages[:-1]
        return pages
    try:
        from pypdf import PdfReader
    except ImportError:  # pragma: no cover - optional dependency
        return None
    try:
        reader = PdfReader(os.fspath(path))
        return [p.extract_text(extraction_mode="layout") + "\n" for p in reader.pages]
    except Exception:
        return None


def _nonblank_lines(text: str) -> list[str]:
    return [ln for ln in _r_split(text, "\n") if trimws(ln) != ""]


def _pdf_codebook_lines(
    path: str | os.PathLike[str], probe_pages: int = 5, min_defs: int = 5, max_pages: int = 60
) -> list[str]:
    """Decide whether a PDF is worth sending to the LLM, and return its lines if so.

    Port of ``.pdf_codebook_lines()``: at most *max_pages* pages, and one of the
    first *probe_pages* pages must hold at least *min_defs* definition-looking
    lines. Returns the non-blank lines, or ``[]`` (R ``character(0)``).
    """
    pages = _pdf_text(path)
    if not pages:
        return []
    if len(pages) > max_pages:
        return []
    n_def = []
    for t in pages[:probe_pages]:
        ln = _nonblank_lines(t)
        n_def.append(sum(_cb_is_definition_line(ln)) if ln else 0)
    if max([0, *n_def]) < min_defs:
        return []
    return _nonblank_lines("\n".join(pages))


_RTF_HIDDEN = re.compile(r"\{\\(fonttbl|colortbl|stylesheet|info|pict|\*)")
_RTF_PAR = re.compile(r"\\(par|line)\b ?")
_RTF_TAB = re.compile(r"\\tab\b ?")
_RTF_HEX = re.compile(r"\\'[0-9a-fA-F]{2}")
_RTF_UNI = re.compile(r"\\u-?[0-9]+ ?.?")
_RTF_WORD = re.compile(r"\\[a-zA-Z]+-?[0-9]* ?")


def _rtf_int_to_utf8(num: int) -> str:
    """``intToUtf8(num)``: ``"NA"`` (pasted from an ``NA_character_``) for a surrogate, a value
    above U+10FFFF or a negative one; nothing for zero."""
    if num == 0:
        return ""
    if num < 0 or 0xD800 <= num <= 0xDFFF or num > 0x10FFFF:
        return "NA"
    return chr(num)


def _strip_rtf(text: str) -> str:
    """The text of an RTF document, line by line.

    Port of ``R/data_check_helpers.R::.strip_rtf()`` (metacheck 0.4.3.7, U215): hidden groups
    (font and colour tables, stylesheet, info, pictures, ``\\*`` groups) are dropped, ``\\par``
    and ``\\line`` are line breaks, ``\\'hh`` (Windows-1252) and ``\\uN`` characters are decoded,
    and escaped braces and backslashes are kept as characters. Text that is not valid UTF-8 is an
    error, as in R.
    """
    if not _valid_utf8(text):
        raise ValueError("input string 1 is invalid in this locale")
    # hidden groups: the group ends where the braces balance, counted without regard to escapes
    while True:
        m = _RTF_HIDDEN.search(text)
        if m is None:
            break
        depth = 0
        end = len(text) - m.start()
        for i, ch in enumerate(text[m.start() :], start=1):
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            if depth == 0:
                end = i
                break
        text = text[: m.start()] + text[m.start() + end :]
    # protect escaped characters
    text = text.replace("\\\\", "\x01").replace("\\{", "\x02").replace("\\}", "\x03")
    text = _RTF_PAR.sub("\n", text)
    text = _RTF_TAB.sub("\t", text)
    # \'hh: one Windows-1252 byte
    while True:
        m = _RTF_HEX.search(text)
        if m is None:
            break
        byte = int(text[m.start() + 2 : m.start() + 4], 16)
        if byte == 0:
            raise ValueError("embedded nul in string: '\\0'")
        try:
            ch = bytes([byte]).decode("cp1252")
        except UnicodeDecodeError:
            ch = ""  # undefined in Windows-1252: iconv() gives NA, which is dropped
        text = text[: m.start()] + ch + text[m.end() :]
    # \uN with its one-character fallback (often "?")
    while True:
        m = _RTF_UNI.search(text)
        if m is None:
            break
        num: int | None = int(re.match(r"\\u(-?[0-9]+)", m.group(0)).group(1))  # type: ignore[union-attr]
        if num is not None and abs(num) > 2147483647:
            num = None  # as.integer() is NA
        if num is not None and num < 0:
            num += 65536
        ch = "" if num is None else _rtf_int_to_utf8(num)
        text = text[: m.start()] + ch + text[m.end() :]
    text = text.replace("\\~", " ")  # non-breaking space
    text = re.sub(r"\\[-_]", "", text)  # optional hyphen
    text = _RTF_WORD.sub("", text)  # other control words
    text = re.sub(r"\\.", "", text, flags=re.DOTALL)  # other control symbols
    text = re.sub(r"[{}]", "", text)
    text = text.replace("\x01", "\\").replace("\x02", "{").replace("\x03", "}")
    lines = [re.sub(r"[ \t]+", " ", ln).strip(" \t\r\n") for ln in text.split("\n")]
    return "\n".join(ln for ln in lines if ln)


_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _run_content_text(el: Any, name: str) -> str:
    """officer's ``run_content_text`` of one run child (``NA`` -> ``""``)."""
    if name == "t" or name == "instrText":
        return "".join(el.itertext())
    if name == "noBreakHyphen":
        return "-"
    if name in ("br", "cr"):
        return "\n"
    if name == "tab":
        return "\t"
    if name == "sym":
        return next((v for k, v in el.attrib.items() if k.endswith("}char") or k == "char"), "")
    return ""  # softHyphen, delText, drawing, footnoteReference, ...


def _docx_orphan_copies(root: Any, doc_index: dict[Any, int]) -> int:
    """How many table rows an orphan run (one with no ``doc_index``) is joined to.

    officer's ``infotbl_tables_compute()`` renumbers each row's cells by their
    column span and then ``tidyr::complete()``s table x row x cell: every
    missing combination is a row with an ``NA`` ``doc_index``, and dplyr joins
    ``NA`` to ``NA``, so a run whose ``doc_index`` is ``NA`` becomes one
    "table cell" per missing combination.
    """
    w = f"{{{_W}}}"
    tbl_index = {t: i + 1 for i, t in enumerate(root.iter(f"{w}tbl"))}
    tr_index = {t: i + 1 for i, t in enumerate(root.iter(f"{w}tr"))}
    tc_index = {t: i + 1 for i, t in enumerate(root.iter(f"{w}tc"))}
    rows: list[tuple[int, int, int, Any, int]] = []
    for p in root.iter(f"{w}p"):
        tc = p.getparent()
        tr = tc.getparent() if tc is not None and tc.tag == f"{w}tc" else None
        tbl = tr.getparent() if tr is not None and tr.tag == f"{w}tr" else None
        if tbl is None or tbl.tag != f"{w}tbl":
            continue
        span_el = tc.find(f"{w}tcPr/{w}gridSpan")
        span = "1" if span_el is None else span_el.get(f"{w}val")
        rows.append((tbl_index[tbl], tr_index[tr], tc_index[tc], span, doc_index[p]))
    if not rows:
        return 0
    rows.sort(key=lambda r: (r[0], r[1], r[2], r[4]))
    combos: set[tuple[Any, Any, Any]] = set()
    prev_key = None
    prev_span: Any = "1"
    prev_cell: Any = None
    consecutive = 0
    cum: Any = 0
    for t, r, c, span, _ in rows:
        if (t, r) != prev_key:
            prev_key, prev_span, prev_cell, consecutive, cum = (t, r), "1", None, 0, 0
        try:
            add = int(prev_span) - 1
        except (TypeError, ValueError):
            add = None
        cum = None if cum is None or add is None else cum + add
        if c != prev_cell:
            consecutive += 1
            prev_cell = c
        combos.add((t, r, None if cum is None else consecutive + cum))
        prev_span = span
    n_t = len({k[0] for k in combos})
    n_r = len({k[1] for k in combos})
    n_c = len({k[2] for k in combos})
    return n_t * n_r * n_c - len(combos)


def _docx_text(path: str | os.PathLike[str]) -> str:
    """``officer::docx_summary(read_docx(path))$text`` joined as ``.extract_rich_text()`` does.

    One entry per paragraph (runs' ``w:t`` text, tabs, breaks, hyphens, field
    codes): body paragraphs in document order, then table-cell paragraphs.
    officer's quirks are kept: within a run, contents are ordered by their
    document-wide index compared as *text* (so ``"10"`` sorts before ``"9"``),
    and runs outside any paragraph (e.g. in an inline content control) are
    joined to the missing table cells that ``tidyr::complete()`` invents.
    """
    from lxml import etree

    with zipfile.ZipFile(path) as zf:
        root = etree.fromstring(
            zf.read("word/document.xml"), parser=etree.XMLParser(huge_tree=True)
        )
    p_tag, r_tag, rpr_tag = f"{{{_W}}}p", f"{{{_W}}}r", f"{{{_W}}}rPr"
    doc_index = {p: i + 1 for i, p in enumerate(root.iter(p_tag))}
    run_index = {r: i + 1 for i, r in enumerate(root.iter(r_tag))}
    in_cell = set(cast(list[Any], root.xpath("//w:tbl/w:tr/w:tc/w:p", namespaces={"w": _W})))
    cell_idx = {doc_index[p] for p in in_cell}
    items: list[tuple[bool, int, int, str, str]] = []
    k = 0
    for el in root.iter():
        if not isinstance(el.tag, str) or el.tag == rpr_tag:
            continue
        run = el.getparent()
        if run is None or run.tag != r_tag:
            continue
        k += 1
        parent = run.getparent()
        gp = parent.getparent() if parent is not None else None
        if parent is not None and parent.tag == p_tag:
            di = doc_index[parent]
        elif gp is not None and gp.tag == p_tag:
            di = doc_index[gp]
        else:
            di = 0  # NA
        text = _run_content_text(el, etree.QName(el).localname)
        items.append((di == 0, di, run_index[run], str(k), text))
    items.sort(key=lambda it: it[:4])  # dplyr::arrange(doc_index, run_index, "<index>")
    pieces: dict[int, list[str]] = {}
    for _, di, _, _, text in items:
        pieces.setdefault(di, []).append(text)
    par = [k for k in pieces if k != 0 and k not in cell_idx]
    tbl = [k for k in pieces if k != 0 and k in cell_idx]
    texts = ["".join(pieces[k]) for k in par]
    orphan = "".join(pieces[0]) if 0 in pieces else None
    copies = _docx_orphan_copies(root, doc_index) if orphan is not None else 0
    if orphan is not None and copies == 0:
        texts.append(orphan)
    texts += ["".join(pieces[k]) for k in tbl]
    if orphan is not None:
        texts += [orphan] * copies
    return "\n".join(t for t in texts if trimws(t) != "")


def _odt_text(path: str | os.PathLike[str]) -> str:
    with tempfile.TemporaryDirectory() as tmp:
        try:
            with zipfile.ZipFile(path) as zf:
                if "content.xml" not in zf.namelist():
                    return ""
                zf.extract("content.xml", tmp)
            xml_path = Path(tmp) / "content.xml"
            if not xml_path.exists():
                return ""
            raw = "\n".join(_read_lines(xml_path))
        except Exception:
            return ""
        if not _valid_utf8(raw):  # R's gsub() errors -> tryCatch(..., "")
            return ""
        txt = gsub("<[^>]+>", " ", raw)
        for a, b in (
            ("&amp;", "&"),
            ("&lt;", "<"),
            ("&gt;", ">"),
            ("&apos;", "'"),
            ("&quot;", '"'),
        ):
            txt = txt.replace(a, b)
        return cast(str, trimws(gsub(r"\s+", " ", txt)))


def _extract_rich_text(path: str | os.PathLike[str], ext: str) -> str:
    """Port of ``.extract_rich_text()``: plain text of a docx / rtf / odt file (a PDF is
    read by ``.pdf_codebook_lines()``).

    Returns ``""`` on any failure.
    """
    try:
        if ext == "docx":
            return _docx_text(path)
        if ext == "rtf":
            return _strip_rtf("\n".join(_read_utf8_lines(path)))
        if ext == "odt":
            return _odt_text(path)
    except Exception:
        return ""
    return ""


# -----------------------------------------------------------------------------
# Delimited text
# -----------------------------------------------------------------------------

_WIDE_STATS = frozenset({"mean", "sd", "se", "min", "max", "median", "n"})


def _is_character(s: pd.Series) -> bool:
    return pd.api.types.is_string_dtype(s.dtype) or (
        s.dtype == object and all(isinstance(v, str) or _na(v) for v in s.tolist())
    )


def _row_as_character(df: pd.DataFrame, k: int) -> list[str | None]:
    """``as.character(df[k, ])``: a character NA stays NA, any other NA is ``"NA"``."""
    out: list[str | None] = []
    for j in range(df.shape[1]):
        col = df.iloc[:, j]
        v = col.iloc[k]
        if _na(v):
            out.append(None if _is_character(col) else "NA")
        else:
            out.append(_chr(v))
    return out


def _format_real(vals: list[Any], digits: int = 7) -> list[str]:
    """R ``format()`` of a double vector (``formatReal()``, ``scipen = 0``).

    Every element gets the common layout R picks for the whole vector: fixed
    notation with the most decimals any element needs to show *digits*
    significant digits, unless scientific notation (with the most significant
    digits any element needs) is narrower; right-justified to a common width.
    """
    fin: list[float] = []
    neg = 0
    mxsl = mxrgt = mxns = 0
    mxe, mne = -(10**9), 10**9
    width_other = 0  # NA, NaN, Inf
    for v in vals:
        if _na(v):  # a NaN in a float64 column is R's NA (read.delim's "NA")
            width_other = max(width_other, 2)
            continue
        x = float(v)
        if math.isinf(x):
            width_other = max(width_other, 4 if x < 0 else 3)
            continue
        fin.append(x)
        if x == 0:
            kp, nsig, widens, is_neg = 0, 1, False, False
        else:
            mant, exp_ = f"{abs(x):.{digits - 1}e}".split("e")
            kp = int(exp_)
            nsig = len(mant.replace(".", "").rstrip("0")) or 1
            # R's roundingwidens: the fixed display does not round up to 10^kp
            fuzz = 0.5 / 10.0 ** min(max(digits - kp, 0), 22)
            widens = 0 < kp <= 22 and abs(x) < 10.0**kp - fuzz
            is_neg = x < 0
        neg = max(neg, int(is_neg))
        left = kp + 1 - int(widens)
        mxsl = max(mxsl, int(is_neg) + (left if left > 0 else 1))
        mxrgt = max(mxrgt, max(nsig - kp - 1, 0))
        mxe, mne = max(mxe, kp), min(mne, kp)
        mxns = max(mxns, nsig)
    if not fin:
        return [_format_other(v).rjust(width_other) for v in vals]
    e = 1 if mxe < 100 and mne > -100 else 2
    d_sci = mxns - 1
    w_sci = neg + (d_sci > 0) + d_sci + 4 + e
    w_fix = mxsl + mxrgt + (mxrgt != 0)
    fixed = w_fix <= w_sci
    w = max(w_fix if fixed else w_sci, width_other)
    out = []
    for v in vals:
        if _na(v):
            out.append("NA".rjust(w))
            continue
        x = float(v) + 0.0  # R prints -0 as 0
        if math.isinf(x):
            out.append(_format_other(x).rjust(w))
        elif fixed:
            out.append(f"{x:.{mxrgt}f}".rjust(w))
        else:
            out.append(f"{x:.{d_sci}e}".rjust(w))
    return out


def _format_other(v: Any) -> str:
    if _na(v):
        return "NA"
    return "Inf" if float(v) > 0 else "-Inf"


def _format_column(col: pd.Series) -> list[str | None]:
    """A non-character column as ``as.matrix()`` of a mixed data frame shows it.

    ``as.matrix.data.frame()`` turns a logical column into ``as.character()``
    (no padding) and ``format()``s any other one as a whole (so an ``NA``
    still counts as ``"NA"`` for the common width) before putting the ``NA``
    back.
    """
    vals = col.tolist()
    miss = [_na(v) for v in vals]
    if pd.api.types.is_bool_dtype(col.dtype):
        return [None if m else ("TRUE" if v else "FALSE") for v, m in zip(vals, miss, strict=True)]
    if pd.api.types.is_integer_dtype(col.dtype):
        txt = ["NA" if m else str(int(v)) for v, m in zip(vals, miss, strict=True)]
    else:
        txt = _format_real(vals)
    width = max((len(t) for t in txt), default=0)
    return [None if m else t.rjust(width) for t, m in zip(txt, miss, strict=True)]


def _transpose_wide(raw: pd.DataFrame) -> pd.DataFrame:
    """The wide-format (stats-as-rows) transposition of ``parse_codebook()``."""
    var_names = _row_as_character(raw, 0)
    stat_names = _chr_vec(raw.iloc[:, 0])
    rest = raw.iloc[:, 1:]
    numeric = all(
        pd.api.types.is_numeric_dtype(rest.iloc[:, j].dtype) for j in range(rest.shape[1])
    )
    if numeric:
        mat = [
            [None if _na(v) else v for v in rest.iloc[:, j].tolist()] for j in range(rest.shape[1])
        ]
        mk: Callable[[list[Any]], pd.Series] = lambda v: pd.Series(v, dtype="float64")  # noqa: E731
    else:
        mat = [
            _chr_vec(rest.iloc[:, j])
            if _is_character(rest.iloc[:, j])
            else _format_column(rest.iloc[:, j])
            for j in range(rest.shape[1])
        ]
        mk = lambda v: pd.Series(v, dtype="string")  # noqa: E731
    nrow = len(mat)
    ncol = len(raw)
    tcols = [mk([mat[r][c] for r in range(nrow)]) for c in range(ncol)]
    out = pd.DataFrame({0: pd.Series(var_names[1:], dtype="string")})
    for c in range(ncol):
        out[c + 1] = tcols[c].values
        if not numeric:
            out[c + 1] = out[c + 1].astype("string")
    tnames = (stat_names[1:] + [None] * ncol)[:ncol]  # R pads short names with NA
    out.columns = pd.Index(["variable", *tnames], dtype=object)
    return out


def _read_delim_codebook(path: str, sep: str, encoding: str | None) -> pd.DataFrame | None:
    """``read.delim(path, sep, header = FALSE, check.names = FALSE, fileEncoding)``."""
    from metacheck.datacheck._files_delim import read_delim

    try:
        if encoding == "UTF-8-BOM":
            data = Path(path).read_bytes()[3:]
            with tempfile.TemporaryDirectory() as tmp:
                p = Path(tmp) / "codebook.txt"
                p.write_bytes(data)
                return read_delim(p, sep, False, fill=True)
        return read_delim(path, sep, False, encoding=encoding, fill=True)
    except Exception:
        return None


def _has_invalid_utf8(df: pd.DataFrame) -> bool:
    """``any(is.na(iconv(col, "UTF-8", "UTF-8")))`` over the character columns."""
    for j in range(df.shape[1]):
        col = df.iloc[:, j]
        if not _is_character(col):
            continue
        if not _valid_utf8("".join(v for v in col.tolist() if isinstance(v, str))):
            return True
    return False


def _parse_delimited(path: str, ext: str, src: str, observed: Any, header_lookahead: float) -> Any:
    from metacheck.datacheck.files import _delimiter

    try:
        h = [trimws(x) for x in _read_utf8_lines(path, 5)]
        h = [x for x in h if x != ""]
        first = h[0][:1] if h else ""
    except Exception:
        first = ""
    if first in ("[", "{"):
        jres = _extract_json_codebook(path, src)
        if jres is not None:
            jres = jres.copy()
            jres["parse_method"] = pd.Series(["structured"] * len(jres), dtype="string")
            return ("return", jres)
    sep = _delimiter(path, ext)
    try:
        b = Path(path).read_bytes()[:3]
    except OSError:
        b = b""
    enc = "UTF-8-BOM" if b == b"\xef\xbb\xbf" else None
    raw = _read_delim_codebook(path, sep, enc)
    if raw is None or len(raw) == 0:
        return None
    if _has_invalid_utf8(raw):
        raw = _read_delim_codebook(path, sep, "latin1")
    if raw is None or len(raw) == 0:
        return None
    col1 = [_tolower(trimws(v)) if v is not None else None for v in _chr_vec(raw.iloc[:, 0])]
    col1 = [v for v in col1 if v is None or v != ""]
    if col1 and sum(v in _WIDE_STATS for v in col1 if v is not None) / len(col1) >= 0.5:
        raw = _transpose_wide(raw)
    header_row = None
    for k in _seq_len(min(len(raw), header_lookahead)):
        hdr = [trimws(v) for v in _row_as_character(raw, k)]
        if _find_codebook_cols(hdr) is not None:
            header_row = k
            break
    if header_row is None:
        return None
    names = [trimws(v) for v in _row_as_character(raw, header_row)]
    nrow = len(raw)
    if header_row + 1 < nrow:
        df = raw.iloc[header_row + 1 :]
    else:
        # R: raw[seq(n + 1, n), ] is an all-NA row followed by the header row
        na_row = pd.DataFrame(
            {j: pd.Series([None], dtype=raw.iloc[:, j].dtype) for j in range(raw.shape[1])}
        )
        last = raw.iloc[[header_row]].copy()
        last.columns = range(raw.shape[1])  # type: ignore[assignment]  # stubs omit range
        df = pd.concat([na_row, last], ignore_index=True)
    df = df.reset_index(drop=True).copy()
    df.columns = pd.Index(names, dtype=object)
    return _extract_structured_codebook(df, src, observed)


# -----------------------------------------------------------------------------
# parse_codebook()
# -----------------------------------------------------------------------------


def _haven_frame(path: str, ext: str) -> pd.DataFrame:
    """``as.data.frame(haven::read_sav/read_dta/read_sas(path))`` with its column attributes.

    Value labels are ``(label, code)`` pairs in file order, so several codes
    labelled alike ("Missing") are all kept, as haven keeps them.
    """
    from metacheck.datacheck._files_readers import read_stat_file

    return read_stat_file(path, ext, math.inf)


def _import_data(path: str, ext: str) -> pd.DataFrame | None:
    """``import_jasp(path)$data`` / ``import_omv(path)$data`` (``None`` on error)."""
    try:
        if ext == "jasp":
            from metacheck.statout.jasp import import_jasp as importer
        else:
            from metacheck.statout.omv import import_omv as importer
        res = importer(path)
    except Exception:
        return None
    df = res.get("data") if isinstance(res, Mapping) else getattr(res, "data", None)
    return df if isinstance(df, pd.DataFrame) else None


def _dispatch(
    path: str,
    ext: str,
    src: str,
    observed: Any,
    header_lookahead: float,
    only: Sequence[str] | None = None,
) -> Any:
    """The ``switch(ext, ...)`` of ``parse_codebook()``: ``(kind, result)``."""
    if ext == "json":
        return ("value", _extract_json_codebook(path, src))
    if ext in ("md", "markdown", "rmd", "qmd"):
        return ("value", _extract_markdown_codebook(path, src, observed))
    if ext in ("csv", "tsv", "dat"):
        res = _parse_delimited(path, ext, src, observed, header_lookahead)
        if isinstance(res, tuple):
            return res
        return ("value", res)
    if ext in ("ods", "fods"):
        from metacheck.datacheck._spreadsheet_blocks import _ods_sheets_safe, _read_ods_safe

        return ("value", _extract_spreadsheet_codebook(
            sheets=lambda: _ods_sheets_safe(path),
            read=lambda sh, header: _read_ods_safe(
                path, sheet=1 if sh is None else sh, col_names=header
            ),
            src=src, observed=observed, header_lookahead=header_lookahead, only=only,
        ))  # fmt: skip
    if ext in ("xlsx", "xls"):
        from metacheck.datacheck._spreadsheet_blocks import _excel_sheets_safe, _read_excel_safe

        return ("value", _extract_spreadsheet_codebook(
            sheets=lambda: _excel_sheets_safe(path),
            read=lambda sh, header: _read_excel_safe(path, sheet=sh, col_names=header),
            src=src, observed=observed, header_lookahead=header_lookahead, only=only,
        ))  # fmt: skip
    if ext in ("sav", "dta", "sas7bdat"):
        # labels in another encoding repaired (_utf8_repair_df()), as when the file is read
        # as data
        from metacheck.datacheck.files import _utf8_repair_df

        res = _extract_haven_labels(
            cast(pd.DataFrame, _utf8_repair_df(_haven_frame(path, ext))), src
        )
        return ("haven", res)
    if ext in ("jasp", "omv"):
        df = _import_data(path, ext)
        return ("haven", None if df is None else _extract_haven_labels(df, src))
    if ext == "qsf":
        from metacheck.datacheck._columns_qsf import parse_qsf

        return ("value", parse_qsf(path))
    if ext == "lss":
        # a LimeSurvey survey-structure file, read in the same way
        from metacheck.datacheck._columns_qsf import parse_lss

        return ("value", parse_lss(path))
    if ext == "pdf":
        return ("value", _pdf_codebook_lines(path))
    if ext in ("docx", "rtf", "odt"):
        text = _extract_rich_text(path, ext)
        if len(trimws(text)) < 10:
            return ("value", None)
        return ("value", _r_split(text, "\n"))
    return ("value", None)


def parse_codebook(
    path: str | os.PathLike[str],
    header_lookahead: int = 5,
    observed: Mapping[str, Any] | None = None,
    group: str | None = None,
    sheets: Sequence[str] | None = None,
) -> pd.DataFrame | list[str] | None:
    """Parse a codebook file into variable definitions.

    Port of ``R/data_check_helpers.R::parse_codebook()``: a rule-based reader
    for structured tables (CSV/TSV/Excel/ODS with a variable-name and a label
    column, wide-format transposition, header-row lookahead), JSON and
    markdown codebooks, embedded haven / JASP / jamovi labels and Qualtrics
    ``.qsf`` files. Rich-text formats (docx/pdf/rtf/odt) and files without
    structured definitions give their text lines (for the LLM tier).

    *observed* maps a variable name to a sample of its data values (resolves
    text-coded value labels); *group* scopes the definitions to one study. For a
    spreadsheet, *sheets* names the sheets to read (``None``, the default, reads
    every sheet): a codebook sheet inside a data spreadsheet is read alone (#651), as the
    other sheets hold data, which the positional fallback would turn into made-up definitions.

    Returns a data frame of variable definitions, a list of text lines, or
    ``None``.
    """
    p = os.fspath(path)
    if not Path(p).exists():
        return None
    ext = _tolower(_file_ext(p)) or ""
    src = _basename(p)
    obs = observed or {}
    from metacheck.datacheck._memory_guard import OutOfMemoryError, _warn_out_of_memory

    try:
        kind, result = _dispatch(p, ext, src, obs, header_lookahead, sheets)
    except OutOfMemoryError as exc:
        _warn_out_of_memory(exc)
        kind, result = "value", None
    except Exception:
        kind, result = "value", None
    if kind == "return":
        # (a JSON codebook saved as .csv leaves here; it gets its group too)
        if (
            isinstance(result, pd.DataFrame)
            and "group" in result.columns
            and group is not None
            and not _na(group)
            and group != ""
        ):
            result = result.copy()
            result["group"] = pd.Series([group] * len(result), dtype="string")
        return result  # type: ignore[no-any-return]
    if isinstance(result, list):
        return result
    if isinstance(result, pd.DataFrame) and len(result) > 0:
        result = result.copy()
        if "parse_method" not in result.columns or result["parse_method"].isna().all():
            method = "haven" if kind == "haven" else "structured"
            result["parse_method"] = pd.Series([method] * len(result), dtype="string")
        if "group" in result.columns and group is not None and not _na(group) and group != "":
            result["group"] = pd.Series([group] * len(result), dtype="string")
        return result
    # No structured definitions: raw lines, so the caller can try the LLM. Not for a binary
    # format, whose "lines" are the bytes of a zip or of a statistics program's file (an .xlsx
    # whose sheets held no definitions gave "PK\003\004..." to the LLM, #651).
    if ext in ("xlsx", "xls", "ods", "sav", "dta", "sas7bdat", "jasp", "omv", "zip"):
        return None
    try:
        return _read_utf8_lines(p)
    except OSError:
        return None
