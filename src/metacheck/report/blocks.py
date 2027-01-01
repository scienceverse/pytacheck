"""Report building blocks used by modules (port of ``R/report-helpers.R``).

A module's ``report`` is a list of blocks: markdown strings (Quarto
flavoured, e.g. the ``:::`` callouts made by :func:`collapse_section`) and
:class:`ReportTable` objects made by :func:`scroll_table`. metacheck emits
an R code chunk for each table and relies on Quarto + DT to render it;
pytacheck keeps the table as data and renders it itself (see
:mod:`metacheck.report.render`), so reports need neither R nor Quarto.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from metacheck._r.base import plural
from metacheck._values import is_missing

__all__ = [
    "REPORT_TYPES",
    "ReportTable",
    "cap_gate_count",
    "collapse_section",
    "format_ref",
    "link",
    "plural",
    "report_table",
    "report_type",
    "scroll_table",
]

#: The kinds of report :func:`report_type` names: how much a report shows
#: (every module, or only what needs attention) times how it is rendered
#: (interactive, or static with no script).
REPORT_TYPES = ("full", "brief", "simple", "simple_brief", "checklist")

_report_type_state: dict[str, str] = {}


def _check_report_type(value: Any) -> str:
    """*value* as a report type (case-insensitive; the first of a sequence)."""
    if not isinstance(value, str) and isinstance(value, Sequence) and len(value) > 0:
        value = value[0]
    rt = str(value).lower() if isinstance(value, str) else None
    if rt not in REPORT_TYPES:
        raise ValueError(
            "The report_type must be one of 'full', 'brief', 'simple', 'simple_brief', or 'checklist'."
        )
    return rt


def report_type(report_type: str | Sequence[str] | None = None) -> str:
    """Get or set the default type of report (port of ``report_type()``).

    * ``"full"``: every module with its details, as an interactive page
      (paginated tables, tabs, a light/dark switch).
    * ``"simple"``: the same content as a static page with no script at all
      (every table row shown, tabs as headings, callouts open), safe to send
      by email: mail clients and scanners flag pages that carry scripts.
    * ``"brief"``: a to-do list: only the modules flagged red, yellow or
      failed, each with the specific things to fix, then how those modules
      were validated.
    * ``"simple_brief"``: the brief report as a static page.
    * ``"checklist"`` (the default): the report laid out by check instead of by module:
      every check of every module is sorted into to fix, to check, decide
      by hand, for information, fine and not applicable, and each check that
      needs work says what was found and what to do on separate lines. It is
      static too, in the colours and font of metacheck's website
      (:func:`metacheck.report.checklist.checklist_html`).

    A module gives its checks as a ``checks`` table in its output, one row per
    check, with the columns ``status`` (``"fix"``, ``"improve"``, ``"decide"``
    for deciding by hand, ``"info"``, ``"fine"`` or ``"na"`` for not
    applicable), ``title``, ``found`` and ``todo`` (markdown), and optionally
    ``why`` and ``note`` (markdown), ``section`` (a label shown next to the
    title), ``details`` (markdown, for example a
    :func:`~metacheck.report.blocks.scroll_table`) and ``details_title`` (the
    line that unfolds it). A module without ``checks`` is shown as one check:
    its traffic light gives the result (red: to fix, yellow: to check, green:
    fine), its summary text what was found and its report the folded details.
    A module can also give ``intro`` (a paragraph shown at the top), ``logo``
    (the path of an image shown next to metacheck's logo) and
    ``checklist_section`` (markdown): a section of its own, under its title,
    after the results and before "More detail", with its report folded at the
    end; its check then links to that section instead of folding the report.
    When ``data_check`` or ``repo_check`` ran, the repository's file tree
    follows in a section "Files in the repository", shown open.

    With no argument, returns the current setting; with one, sets it for the
    session and returns it. :func:`~metacheck.report.report.report` and the
    other report writers use it when their own ``report_type`` is ``None``.
    metacheck's modules also read it while they run, to write tabs or plain
    headings; pytacheck decides that when the report is rendered, so a
    module's output is the same for every report type.
    """
    if report_type is None:
        return _report_type_state.get("value", "checklist")
    rt = _check_report_type(report_type)
    _report_type_state["value"] = rt
    return rt


def _report_is_static(report_type: str) -> bool:
    """Port of ``.report_is_static()``: a report with no script (simple, simple_brief, checklist)."""
    return report_type in ("simple", "simple_brief", "checklist")


def _report_is_brief(report_type: str) -> bool:
    """Port of ``.report_is_brief()``: only the flagged modules (brief, simple_brief)."""
    return report_type in ("brief", "simple_brief")


def _report_file_tabs(files: Sequence[Any]) -> tuple[list[Any], str | None]:
    """Port of ``.report_file_tabs()``: the files that get their own table in a report.

    At most ``metacheck.report_max_file_tabs`` (default 20) files, in their order, so that the
    report's size does not grow with the number of files in a deposit (1,190 data files gave a
    report of 2,398 tables that pandoc could not turn into HTML within an hour; metacheck
    0.4.4.19). The module's output still has every file. Returns the files to show and the
    line telling the reader that only part is shown (``None`` when all are shown). An unusable
    setting (not one whole number of 1 or more) falls back to 20.
    """
    n_max = _report_limit_option("metacheck.report_max_file_tabs", 20)
    shown = list(files)[:n_max]
    note = f"*Showing the first {n_max:d} of {len(files):d} files.*" if len(files) > n_max else None
    return shown, note


@dataclass
class ReportTable:
    """A table block in a module report (what ``scroll_table()`` produces)."""

    data: pd.DataFrame
    colwidths: Any = "auto"
    maxrows: int = 2
    escape: bool = False
    column: str = "body"
    options: dict[str, Any] = field(default_factory=dict)
    # the line under the table telling what the report leaves out of it
    # (``_report_table_limits()``), None when the table is shown whole
    note: str | None = None

    def to_canonical(self, encode: Callable[[Any], dict[str, Any]]) -> dict[str, Any]:
        """Parity encoding: the table's column names and rows, as *encode* (the
        parity encoder) writes a data frame. Widths, page length, escaping and
        placement only change how the table looks, so they are left out. The note under a
        shortened table is text of the report, as in R (a line after the table's chunk)."""
        table = {"t": "report_table", "table": encode(self.data)}
        if self.note is None:
            return table
        return {"t": "list", "names": None, "v": [table, encode(self.note)]}

    def column_defs(self) -> list[dict[str, Any]]:
        """DataTables ``columnDefs`` for the widths (``report_table()``)."""
        widths = self.colwidths
        if isinstance(widths, str) and widths == "auto":
            return []
        if not isinstance(widths, list | tuple):
            widths = [widths]
        from metacheck.report.render import _column_defs

        return _column_defs(widths)

    def __bool__(self) -> bool:
        return len(self.data) > 0 and self.data.shape[1] > 0


def _report_limit_option(name: str, default: int) -> int:
    """Port of ``.report_limit_option()``: a whole number from a report setting, or
    *default* when the setting is not one number of at least 1."""
    from metacheck.utils import get_option

    raw = get_option(name, default)
    if raw is None or isinstance(raw, list | tuple | dict | set):
        return default
    try:
        n = int(float(raw))
    except (TypeError, ValueError, OverflowError):
        return default
    return n if n >= 1 else default


_LINK = re.compile(r"<a\b", re.IGNORECASE)
_HTML_OR_ENT = re.compile(
    r"<(?:del|ins|b|i|em|strong|span|code|br|sub|sup)\b"
    r"|&(?:#[0-9]+|#x[0-9A-Fa-f]+|[A-Za-z][A-Za-z0-9]+);",
    re.IGNORECASE,
)
_HTML_TAG_RE = re.compile(r"</?[A-Za-z][A-Za-z0-9:-]*(?:\s[^<>]*)?/?>")
_HTML_ENT_RE = re.compile(r"&(?:#[0-9]+|#x[0-9A-Fa-f]+|[A-Za-z][A-Za-z0-9]+);")
_HTML_OPEN_NAME = re.compile(r"^<\s*([A-Za-z][A-Za-z0-9:-]*)")
_HTML_CLOSE_NAME = re.compile(r"^</\s*([A-Za-z][A-Za-z0-9:-]*)")
_VOID_TAGS = frozenset({"br", "hr", "img", "wbr"})


def _report_cut_html(s: str, max_chars: int) -> tuple[str, bool]:
    """Port of ``.report_cut_html()``: truncate HTML/entity text cleanly to *max_chars* visible chars."""
    tags: list[str] = []
    texts: list[str] = []
    pos = 0
    for m in _HTML_TAG_RE.finditer(s):
        texts.append(s[pos : m.start()])
        tags.append(m.group(0))
        pos = m.end()
    texts.append(s[pos:])

    out: list[str] = []
    stack: list[str] = []
    vis = 0
    cut = False

    for i, txt in enumerate(texts):
        if txt:
            ents: list[str] = []
            plains: list[str] = []
            epos = 0
            for em in _HTML_ENT_RE.finditer(txt):
                plains.append(txt[epos : em.start()])
                ents.append(em.group(0))
                epos = em.end()
            plains.append(txt[epos:])

            for k, p in enumerate(plains):
                np = len(p)
                if vis + np > max_chars:
                    keep = max_chars - vis
                    if keep > 0:
                        out.append(p[:keep])
                    vis = max_chars
                    cut = True
                    break
                if np > 0:
                    out.append(p)
                    vis += np
                if k < len(ents):
                    if vis + 1 > max_chars:
                        cut = True
                        break
                    out.append(ents[k])
                    vis += 1
            if cut:
                break
        if i < len(tags):
            tg = tags[i]
            out.append(tg)
            if tg.startswith("</"):
                cm = _HTML_CLOSE_NAME.match(tg)
                if cm:
                    nm = cm.group(1).lower()
                    for idx in range(len(stack) - 1, -1, -1):
                        if stack[idx] == nm:
                            del stack[idx]
                            break
            elif not tg.endswith("/>"):
                om = _HTML_OPEN_NAME.match(tg)
                if om:
                    nm = om.group(1).lower()
                    if nm not in _VOID_TAGS:
                        stack.append(nm)

    if not cut:
        return s, False
    close_tags = "".join(f"</{nm}>" for nm in reversed(stack))
    return "".join(out) + "\u2026" + close_tags, True


def _report_cut_cell(x: str, keys: Sequence[Any], max_chars: int) -> str:
    """Port of ``.report_cut_cell()``: cut a long cell around a sibling cell's key (#846)."""
    length = len(x)
    clean_keys = [k.strip() for k in keys if isinstance(k, str) and not is_missing(k)]
    clean_keys = [k for k in clean_keys if 3 <= len(k) < length]
    for k in clean_keys:
        at = x.find(k)
        if at < 0:
            continue
        kl = len(k)
        if at + kl <= max_chars:
            break
        start = max(0, at - (max_chars - min(kl, max_chars)) // 2)
        end = min(length, start + max_chars)
        start = max(0, end - max_chars)
        prefix = "\u2026" if start > 0 else ""
        suffix = "\u2026" if end < length else ""
        return f"{prefix}{x[start:end]}{suffix}"
    return x[:max_chars] + "\u2026"


def _report_table_limits(
    table: pd.DataFrame, max_chars: int | float | None = None
) -> tuple[pd.DataFrame, str | None]:
    """Port of ``.report_table_limits()``: what a report shows of a table.

    At most ``metacheck.report_max_rows`` (100) rows and ``metacheck.report_max_cols`` (100)
    columns, and each text cell cut to ``metacheck.report_max_cell_chars`` (300) characters
    followed by "…", so a report's size does not grow with the size of a deposit's files (a
    data preview of 100 rows by 1,190 columns, a list of 13,562 codebook variables and survey
    answers of several thousand characters per cell gave reports of 15 to 25 MB of markdown
    that could not be turned into HTML within the server's 15 minutes; metacheck 0.4.4.36).
    A module that shows sentences or paragraphs of the paper sets a higher number of characters
    (*max_chars*, the *maxchars* of :func:`scroll_table`): these add little to a report, and
    readers need them whole (#957, #936); a higher option is used instead.
    A cell holding a link (``<a ...>``) is left whole, as a cut link breaks the page. Only the
    report is shortened: the module's own output keeps every row, column and character. The
    brief report's to-do list reads its tables back from the report, so it lists at most this
    many rows per table. Returns the table and the line telling the reader what is left out
    (``None`` when the table is shown whole).
    """
    max_rows = _report_limit_option("metacheck.report_max_rows", 100)
    max_cols = _report_limit_option("metacheck.report_max_cols", 100)
    max_chars = max(max_chars or 0, _report_limit_option("metacheck.report_max_cell_chars", 300))
    n_rows, n_cols = table.shape
    if n_cols > max_cols:
        table = table.iloc[:, :max_cols]
    if n_rows > max_rows:
        table = table.iloc[:max_rows]
    table = table.copy()
    cut = False
    text_cols = [
        j
        for j in range(table.shape[1])
        if (
            isinstance(table.iloc[:, j].dtype, pd.CategoricalDtype)
            or table.iloc[:, j].dtype == object
            or pd.api.types.is_string_dtype(table.iloc[:, j].dtype)
        )
    ]
    uncut: dict[int, list[Any]] = {}
    for j in text_cols:
        s = table.iloc[:, j]
        uncut[j] = (
            s.astype(object).tolist() if isinstance(s.dtype, pd.CategoricalDtype) else s.tolist()
        )
    for j in text_cols:
        s = table.iloc[:, j]
        categorical = isinstance(s.dtype, pd.CategoricalDtype)
        values = list(uncut[j])
        changed = False
        for i, v in enumerate(values):
            if not isinstance(v, str) or len(v) <= max_chars:
                continue
            if _LINK.search(v):
                continue
            if _HTML_OR_ENT.search(v):
                new_v, did_cut = _report_cut_html(v, int(max_chars))
                if did_cut:
                    values[i] = new_v
                    changed = True
                    cut = True
            else:
                keys = [uncut[o][i] for o in text_cols if o != j]
                values[i] = _report_cut_cell(v, keys, int(max_chars))
                changed = True
                cut = True
        if changed:
            keep = s.dtype if pd.api.types.is_string_dtype(s.dtype) and not categorical else None
            table.isetitem(j, pd.Series(values, index=s.index, dtype=keep).array)
    shown = [
        *([f"the first {max_rows:d} of {n_rows:d} rows"] if n_rows > max_rows else []),
        *([f"the first {max_cols:d} of {n_cols:d} columns"] if n_cols > max_cols else []),
    ]
    note = [
        *([f"Showing {' and '.join(shown)}."] if shown else []),
        *([f"Cells longer than {int(max_chars):d} characters are cut (\u2026)."] if cut else []),
    ]
    return table, (f"*{' '.join(note)}*" if note else None)


def scroll_table(
    table: Any,
    colwidths: Any = "auto",
    maxrows: int = 2,
    escape: bool = False,
    column: str = "body",
    maxchars: int | float | None = None,
) -> ReportTable | str:
    """A scrollable/paginated table block for a report.

    Vectors become a one-column table with an empty header; an empty table
    gives ``""`` (as in R). Line breaks in text cells become ``<br>``. Text cells longer than
    *maxchars* characters (default: the option ``metacheck.report_max_cell_chars``, 300) are
    cut; set it higher for a table of sentences from the paper.
    """
    if table is None:
        return ""
    if not isinstance(table, pd.DataFrame):
        values = (
            [table] if isinstance(table, str) or not isinstance(table, Iterable) else list(table)
        )
        table = pd.DataFrame({"": values})
    if len(table) == 0 or table.shape[1] == 0:
        return ""
    # the rows, columns and characters the report shows (_report_table_limits()); cut before
    # line breaks become <br>, so no <br> is cut in two
    n_cols = table.shape[1]
    table, note = _report_table_limits(table, maxchars)
    # widths for columns left out are dropped with them
    if (
        table.shape[1] < n_cols
        and isinstance(colwidths, list | tuple)
        and len(colwidths) > table.shape[1]
    ):
        colwidths = list(colwidths)[: table.shape[1]]
    table = table.copy()
    for i in range(table.shape[1]):
        # every text column, factors included (metacheck's `table[[col]]` loop
        # skipped blank names, i.e. a vector's column, repeated names and
        # factors; U131)
        s = table.iloc[:, i]
        if isinstance(s.dtype, pd.CategoricalDtype):
            cats = s.cat.categories
            if cats.dtype == object or pd.api.types.is_string_dtype(cats.dtype):
                new_cats = [c.replace("\n", "<br>") if isinstance(c, str) else c for c in cats]
                if len(set(new_cats)) == len(new_cats):
                    table.isetitem(i, s.cat.rename_categories(new_cats))
                else:
                    values = [v.replace("\n", "<br>") if isinstance(v, str) else v for v in s]
                    table.isetitem(i, pd.Series(values, index=s.index, dtype="category"))
            continue
        if pd.api.types.is_string_dtype(s.dtype) or s.dtype == object:
            values = [v.replace("\n", "<br>") if isinstance(v, str) else v for v in s.tolist()]
            keep = s.dtype if pd.api.types.is_string_dtype(s.dtype) and s.dtype != object else None
            table.isetitem(i, pd.Series(values, index=s.index, dtype=keep))
    return ReportTable(
        table, colwidths=colwidths, maxrows=maxrows, escape=escape, column=column, note=note
    )


_CALLOUTS = ("tip", "note", "warning", "important", "caution")


def collapse_section(
    text: str | Sequence[Any] | ReportTable,
    title: str = "Learn More",
    callout: str = "tip",
    collapse: bool = True,
) -> str | list[Any]:
    """A collapsible Quarto callout block around *text* (paragraphs joined).

    When *text* contains table blocks (``collapse_section(scroll_table(x))``
    in R), the callout is returned as a list of blocks — its opening fence,
    the items, and its closing fence — which joined with blank lines is the
    text R produces.
    """
    if callout not in _CALLOUTS:
        raise ValueError(f"'arg' should be one of {', '.join(repr(c) for c in _CALLOUTS)}")
    head = (
        f'::: {{.callout-{callout} title="{title}" collapse="{"true" if collapse else "false"}"}}'
    )
    items = _flat_blocks(text)
    if any(isinstance(t, ReportTable) for t in items):
        return [head, *items, ":::\n"]
    body = "\n\n".join(_as_text(t) for t in items)
    return f"{head}\n\n{body}\n\n:::\n"


def _flat_blocks(x: Any) -> list[Any]:
    if isinstance(x, str | ReportTable) or not isinstance(x, Iterable):
        return [x]
    out: list[Any] = []
    for item in x:
        out.extend(_flat_blocks(item))
    return out


def _as_text(x: Any) -> str:
    from metacheck._r.base import as_character

    if x is None:
        return "NA"
    if isinstance(x, str):
        return x
    value = as_character(x)
    return "NA" if value is None else str(value)


def link(url: Any, text: Any = None, new_window: bool = True, type: str = "") -> Any:
    """HTML link(s) (``link()``); vectorised over *url*/*text*; ``NA`` urls give ``None``."""
    from metacheck._r.regex import gsub

    scalar = isinstance(url, str) or url is None
    urls = [url] if scalar else list(url)
    if type == "doi":
        # a missing DOI stays missing (metacheck's sprintf() linked it to
        # "https://doi.org/NA"; U8)
        urls = [
            None if is_missing(u) else "https://doi.org/" + gsub(r"https?://doi.org/", "", u)
            for u in urls
        ]
    # R's default `text = url` is only evaluated now, after the doi rewrite
    texts = urls if text is None else ([text] if isinstance(text, str) else list(text))
    nw = " target='_blank'" if new_window else ""
    out: list[str | None] = []
    n = max(len(urls), len(texts))
    for i in range(n):
        u = urls[i % len(urls)]
        t = texts[i % len(texts)]
        if is_missing(u):
            out.append(None)
            continue
        shown = gsub(r"^https?://", "", "NA" if is_missing(t) else str(t))
        out.append(f"<a href='{u}'{nw}>{shown}</a>")
    return out[0] if scalar and len(out) == 1 else out


def format_ref(bib: str | Sequence[str]) -> str | list[str]:
    """Formatted reference(s).

    metacheck formats R ``bibentry`` objects with R's own bibstyle engine.
    pytacheck modules store the HTML R produced for each fixed reference
    (so reports match metacheck exactly) and pass those strings here; the
    result is tidied the same way (newlines/``<p>`` removed, trimmed).
    """

    def tidy(s: str) -> str:
        return s.replace("\n", " ").replace("<p>", " ").replace("</p>", " ").strip()

    if isinstance(bib, str):
        return tidy(bib)
    return [tidy(b) for b in bib]


def _cap_num(x: float | None) -> str:
    """Port of ``.cap_num()``: a number for a cap message (never scientific)."""
    if is_missing(x):
        return "unknown"
    v = float(x)  # type: ignore[arg-type]
    if math.isinf(v):
        return "Inf"
    # isTRUE(all.equal(x, round(x))): mean relative difference <= 1.5e-8
    # (absolute when |x| itself is that small)
    r = round(v)
    diff = abs(v - r)
    if (diff / abs(v) if abs(v) > 1.5e-8 else diff) <= 1.5e-8:
        return str(int(r))
    return f"{v:.1f}"


def cap_gate_count(
    n_needed: int | None,
    param: str,
    current: float,
    unit: str = "item",
    context: str | None = None,
    action: str = "process",
) -> str | None:
    """Explain that *n_needed* items exceed the ``param`` cap, or ``None`` when within it."""
    if (
        n_needed is None
        or (isinstance(n_needed, float) and math.isnan(n_needed))
        or n_needed <= current
    ):
        return None
    where = f" for {context}" if context else ""
    return (
        f"{n_needed:d} {unit}{plural(n_needed)}{where} exceed{'s' if n_needed == 1 else ''} "
        f"the `{param}` cap of {_cap_num(current)}. "
        f"Set `{param} >= {n_needed:d}` to {action} them; {context if context else 'this unit'} was skipped."
    )


_INERT_CHUNK_RE = re.compile(r"(?m)^([\t >]*`{3,})(?=\s*\{[a-zA-Z0-9_])")
_INERT_INLINE_RE = re.compile(r"`(?=r[ #]|\{[a-zA-Z0-9_])")
_INERT_SC_CLOSE_RE = re.compile(
    r"(?<!\{\{< meta metacheck\.version )(?<!\{\{< meta metacheck\.report-created )>\}\}"
)
_INERT_SC_OPEN_RE = re.compile(r"\{\{<(?! meta metacheck\.(?:version|report-created) >\}\})")


def _report_inert_shortcodes(x: Any) -> Any:
    """Port of ``.report_inert_shortcodes()``: escape Quarto shortcodes except own meta (#854)."""

    def _one(s: str) -> str:
        if "{{<" not in s:
            return s
        s = _INERT_SC_CLOSE_RE.sub(">}}}", s)
        return _INERT_SC_OPEN_RE.sub("{{{<", s)

    if isinstance(x, str):
        return _one(x)
    return [_one(v) if isinstance(v, str) else v for v in x]


def _report_inert_code(x: Any, quarto: bool = False) -> Any:
    """Port of ``.report_inert_code()``: defang knitr chunks/inline code and Quarto shortcodes (#854)."""
    zw = "\u200b"

    def _one(s: str) -> str:
        s = _INERT_CHUNK_RE.sub(r"\1" + zw, s)
        s = _INERT_INLINE_RE.sub("`" + zw, s)
        return _report_inert_shortcodes(s) if quarto else s

    if isinstance(x, str):
        return _one(x)
    return [_one(v) if isinstance(v, str) else v for v in x]


def _ref_checked_text(n_doi: int, n_all: int) -> str:
    """Port of ``.ref_checked_text()``: opening sentence for DOI reference checks (#716)."""
    n_doi_i = int(n_doi)
    n_all_i = max(int(n_all), n_doi_i)
    if n_all_i == n_doi_i:
        return (
            f"We checked {n_doi_i:d} reference{plural(n_doi_i)} with "
            f"{plural(n_doi_i, 'a DOI', 'DOIs')}."
        )
    return f"We checked {n_doi_i:d} of {n_all_i:d} references; {n_all_i - n_doi_i:d} had no DOI."


def _ref_lookup_failed_text(paper: Any, refs: pd.DataFrame) -> str:
    """Port of ``.ref_lookup_failed_text()``: the references that could not be searched for (#541).

    A reference without a DOI is not checked. When ``add_bib_match()`` could not search for its
    DOI, the report read as if it had been searched for, and a retracted article cited without
    its DOI was missed. *refs* has the ``paper_id``, ``bib_id`` and ``doi`` of
    :func:`~metacheck.papers.tables.ref_table`. Gives ``""`` when no search failed.
    """
    from metacheck._r.base import as_character
    from metacheck.papers.tables import as_paper_list

    def key(paper_id: Any, bib_id: Any) -> tuple[Any, Any]:
        # an ID can be a number in one table and text in the other
        return as_character(paper_id), as_character(bib_id)

    failed: set[tuple[Any, Any]] = set()
    for p in as_paper_list(paper):
        if p._raw_records("bib_match") is not None:
            continue  # as read from the paper's file, which holds no failed searches
        bib_match = p.bib_match
        if isinstance(bib_match, pd.DataFrame):
            failed.update(key(p.paper_id, b) for b in bib_match.attrs.get("failed_bib_ids") or [])
    if not failed:
        return ""
    unchecked = {
        key(p, b)
        for p, b, doi in zip(refs["paper_id"], refs["bib_id"], refs["doi"], strict=True)
        if is_missing(doi) or doi == ""
    }
    n = len(failed & unchecked)
    if n == 0:
        return ""
    return (
        f" For {n:d} reference{plural(n)} without a DOI, the search for the DOI in Crossref "
        f"failed, so {plural(n, 'it was', 'they were')} not checked. Look up the references "
        "again and repeat this check."
    )


def _ref_shown(text: pd.Series, refs: pd.DataFrame, paper: Any) -> pd.Series:
    """Port of ``.ref_shown()``: the references as the report of a reference check shows them.

    *text* has the text of each row of *refs* (whose ``paper_id`` and ``bib_id`` say which
    reference it is). A reference without text (see :func:`~metacheck.papers.tables.ref_table`)
    is shown by what the paper's bib table has of "Authors (year). Title. Container.
    https://doi.org/...": an empty cell would not say which reference the row is about. A
    reference with none of these is shown by the DOI in *refs*, which was matched to it, and
    stays missing without one.
    """
    from metacheck._r.base import as_character, trimws
    from metacheck._r.regex import gsub
    from metacheck.db.doi import doi_clean
    from metacheck.papers.tables import paper_table

    shown = text.tolist()
    gaps = [i for i, t in enumerate(shown) if is_missing(t) or not trimws(t)]
    if not gaps:
        return text
    bib = paper_table(paper, "bib")
    if len(bib) == 0:  # without columns when the reference list could not be read
        return text

    def keys(df: pd.DataFrame) -> list[tuple[Any, Any]]:
        # an ID can be a number in one table and text in the other
        return [
            (as_character(p), as_character(b))
            for p, b in zip(df["paper_id"].tolist(), df["bib_id"].tolist(), strict=True)
        ]

    row_of: dict[tuple[Any, Any], int] = {}
    for j, key in enumerate(keys(bib)):
        row_of.setdefault(key, j)
    ref_keys = keys(refs)
    checked = refs["doi"].tolist() if "doi" in refs.columns else [None] * len(refs)
    details_of = {
        col: bib[col].tolist()
        for col in ("authors", "year", "title", "container", "doi")
        if col in bib.columns
    }

    def known(col: str, row: int) -> str:
        value = as_character(details_of[col][row]) if col in details_of else None
        return "" if value is None else str(trimws(value))

    def ended(part: str) -> str:
        return part if not part or part[-1] in ".?!" else f"{part}."

    for i in gaps:
        row = row_of.get(ref_keys[i])
        if row is None:
            continue
        year, doi = known("year", row), doi_clean(known("doi", row))
        parts = [
            ended(trimws(f"{known('authors', row)} {f'({year})' if year else ''}")),
            ended(known("title", row)),
            ended(known("container", row)),
            f"https://doi.org/{doi}" if doi else "",
        ]
        details = trimws(gsub(r"\s+", " ", " ".join(parts)))
        if not details:
            matched = doi_clean(as_character(checked[i]) or "")
            details = f"https://doi.org/{matched}" if matched else ""
        if details:
            shown[i] = details
    return pd.Series(shown, index=text.index, dtype=text.dtype)


def report_table(
    table: Any,
    colwidths: Any = "auto",
    maxrows: int = 2,
    escape: bool = False,
    static: bool | None = None,
) -> Any:
    """Port of ``report_table()``: the table widget of a report (a :class:`~metacheck.report.render.DataTable`).

    ``static=None`` follows :func:`report_type`: a simple report's table is
    static (every row, no script).
    """
    from metacheck.report.render import report_table as _report_table

    return _report_table(table, colwidths=colwidths, maxrows=maxrows, escape=escape, static=static)
