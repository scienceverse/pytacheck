"""Reports: run modules on a paper and write the results (port of ``R/report.R``).

metacheck builds a Quarto document from ``inst/templates/_report.qmd`` and
renders it with Quarto (and R, for the table chunks). pytacheck produces the
same document (:func:`report_qmd`) and renders it itself, so reports need
neither R nor Quarto:

* ``output_format="html"``: a self-contained HTML page (inline CSS/JS) laid
  out like the Quarto report (``renderer="quarto"`` renders the ``.qmd``
  with Quarto instead, when it is installed);
* ``output_format="qmd"``: the Quarto document metacheck writes, with each
  table as a raw HTML block instead of metacheck's R chunk, so Quarto renders
  it without R;
* ``output_format="md"``: plain (GitHub-flavoured) Markdown.
"""

from __future__ import annotations

import contextlib
import contextvars
import datetime as _dt
import html as _html
import os
import re
import shutil
import subprocess
import sys
import tempfile
import warnings
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, as_completed, wait
from contextvars import copy_context
from dataclasses import dataclass, replace
from functools import cache
from importlib import resources
from pathlib import Path
from types import ModuleType
from typing import Any, cast

from metacheck._r.regex import gsub, regextract_all, sub
from metacheck.core.errors import StaleDocumentError
from metacheck.core.scope import (
    check_mutation,
    mutation_check_enabled,
    note_module,
    running_module,
    trusted_scope,
)
from metacheck.module import (
    SECTION_LEVELS,
    ModuleOutput,
    module_find,
    module_info,
    module_run,
    split_ref,
)
from metacheck.papers.ids import resolve
from metacheck.papers.model import Paper, PaperList, is_paper_list
from metacheck.report.blocks import (
    ReportTable,
    _check_report_type,
    _report_inert_code,
    _report_is_brief,
    _report_is_static,
    _report_type_state,
    collapse_section,
)
from metacheck.report.blocks import report_type as _report_type
from metacheck.report.emojis import emojis
from metacheck.report.render import (
    TableSlots,
    _asset,
    fold_markdown,
    html_page,
    markdown_to_gfm,
    render_blocks,
    static_markdown,
    static_table_chunk,
    table_chunk,
    table_gfm,
)
from metacheck.stats.helpers import _stat_html_escape

__all__ = [
    "DEFAULT_MODULES",
    "ReportList",
    "ReportOutput",
    "module_report",
    "render_module_outputs",
    "report",
    "report_module_run",
    "report_progress",
    "report_qmd",
    "report_repository",
]

#: The modules ``report()`` runs by default, in metacheck's order (``ref_accuracy`` is
#: not one of them since metacheck 0.4: it needs a lookup of every reference).
DEFAULT_MODULES: tuple[str, ...] = (
    "prereg_check",
    "funding_check",
    "coi_check",
    "power",
    "repo_check",
    "code_check",
    "data_check",
    "codebook_check",
    "scale_check",
    "stat_check",
    "stat_p_exact",
    "stat_p_nonsig",
    "stat_effect_size",
    "marginal",
    "ref_replication",
    "ref_retraction",
    "ref_pubpeer",
    "ref_summary",
    "peer_review",
)

#: Every module metacheck ships (``inst/modules``). A module named here that
#: pytacheck has not ported yet is skipped with a warning instead of stopping
#: the whole report.
_UPSTREAM_MODULES = frozenset(
    {
        "all_p_values",
        "all_urls",
        "author_check",
        "code_check",
        "codebook_check",
        "coi_check",
        "data_check",
        "ethics_check",
        "figure_table_refs",
        "funding_check",
        "license_check",
        "marginal",
        "open_practices",
        "peer_review",
        "power",
        "prereg_check",
        "psychds_check",
        "ref_accuracy",
        "ref_consistency",
        "ref_miscitation",
        "ref_pubpeer",
        "ref_replication",
        "ref_retraction",
        "ref_summary",
        "reg_check",
        "repo_check",
        "reproducibility_check",
        "scale_check",
        "stat_check",
        "stat_effect_size",
        "stat_p_exact",
        "stat_p_nonsig",
        "tortured_phrases",
    }
)

_OUTPUT_FORMATS = ("html", "qmd", "md")
_BAD_TRAFFIC_LIGHTS = ("na", "fail")


# ---------------------------------------------------------------------------
# Result containers
# ---------------------------------------------------------------------------


class ReportOutput(dict[str, ModuleOutput]):
    """Module outputs of a report, by module (``report_module_run()``'s list).

    ``paper`` is the paper the modules ran on (R keeps it as an attribute)
    and ``save_path`` where :func:`report` wrote the report. ``str()`` and
    ``os.fspath()`` give the saved path.
    """

    def __init__(
        self,
        items: Iterable[tuple[str, ModuleOutput]] | Mapping[str, ModuleOutput] = (),
        paper: Any = None,
        save_path: str | None = None,
    ) -> None:
        super().__init__(items)
        self.paper = paper
        self.save_path = save_path

    @property
    def files(self) -> dict[str, str | bytes]:
        """The files the modules handed back, by file name (``{}`` when none did)."""
        from metacheck.module import module_files

        return module_files(self)

    def __str__(self) -> str:
        return self.save_path if self.save_path is not None else self.__repr__()

    def __fspath__(self) -> str:
        if self.save_path is None:
            raise TypeError("this report has not been saved")
        return self.save_path

    def __repr__(self) -> str:
        lines = [f"{m.title}: {m.summary_text}" for m in self.values()]
        where = f"\nsaved to {self.save_path}" if self.save_path else ""
        return "\n".join(lines) + where


class ReportList(dict[str, "ReportOutput | None"]):
    """Reports for a paper list, by paper ID (``None`` where a report failed).

    ``save_path`` maps paper IDs to the saved files; ``str()`` lists them.
    """

    @property
    def save_path(self) -> dict[str, str | None]:
        return {k: (v.save_path if v is not None else None) for k, v in self.items()}

    def __str__(self) -> str:
        return "\n".join(p for p in self.save_path.values() if p)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _flatten(report: Any) -> list[Any]:
    """A module's ``report`` as a flat list of blocks (R ``c()`` of a character vector)."""
    if report is None:
        return []
    if isinstance(report, str | ReportTable):
        return [report]
    if isinstance(report, Iterable):
        out: list[Any] = []
        for item in report:
            out.extend(_flatten(item) if not isinstance(item, str | ReportTable) else [item])
        return out
    return [str(report)]


def _block_text(block: Any) -> Any:
    """A block for comparing with the summary text (a table equals only itself)."""
    if isinstance(block, ReportTable):
        return ("table", id(block))
    return "NA" if block is None else str(block)


def _is_int_like(x: Any) -> bool:
    if isinstance(x, bool):
        return True
    if isinstance(x, int | float):
        return float(x).is_integer()
    return False


def _as_text(x: Any) -> str:
    """R ``paste()`` of a scalar (numbers as R prints them)."""
    from metacheck._r.base import as_character

    if isinstance(x, str):
        return x
    if isinstance(x, bool):
        return "TRUE" if x else "FALSE"
    value = as_character(x)
    return "NA" if value is None else str(value)


def _all_equal(summary: list[Any], blocks: list[Any], summary_is_null: bool) -> bool:
    """R ``all(module_output$summary_text == report)`` (vectors recycled).

    ``NULL == report`` is ``logical(0)``, and ``all()`` of that is ``TRUE``.
    """
    if summary_is_null or not summary or not blocks:
        return True
    a = [_block_text(b) for b in summary]
    b = [_block_text(x) for x in blocks]
    n = max(len(a), len(b))
    return all(a[i % len(a)] == b[i % len(b)] for i in range(n))


def _header_level(header: Any) -> int | None:
    """``header`` as a heading level (R compares numbers and number strings alike)."""
    if isinstance(header, str):
        return int(header) if header in {"0", "1", "2", "3", "4", "5", "6"} else None
    if _is_int_like(header):
        return int(header)
    return None


def _strip_email(author: str) -> str:
    """An author line without its emails: roxygen's ``Name (\\email{email})`` or ``Name <email>``.

    metacheck's greedy ``gsub("\\s*\\(.*email\\{.+\\})", "", author)`` removed
    everything from the first email on, so a line naming two authors
    (``stat_p_exact``) kept only the first name (U6); each email is removed
    on its own here.
    """
    a = gsub(r"\s*\([^()]*email\{[^{}]*\}\)", "", author)
    return re.sub(r"\s*<[^<>]*@[^<>]*>", "", a)


def _label(module: Any) -> str:
    """The name a module's output is filed under (R: the ``modules`` entry itself)."""
    if isinstance(module, str | os.PathLike):
        return os.fspath(module)
    from metacheck.module import spec_of

    spec = spec_of(module) or module
    return str(getattr(spec, "name", module))


def _module_output_list(module_output: Any) -> list[ModuleOutput]:
    if isinstance(module_output, ModuleOutput):
        return [module_output]
    if isinstance(module_output, Mapping):
        return list(module_output.values())
    return list(module_output)


# ---------------------------------------------------------------------------
# module_report()
# ---------------------------------------------------------------------------

#: Port of ``.module_no_chapter``: metacheck's modules with no chapter in its
#: online manual (utility listings and early-stage modules).
_NO_CHAPTER = frozenset({"all_urls", "all_p_values", "ref_miscitation"})
_MANUAL_CHAPTER = "https://www.scienceverse.org/metacheck_book/chapters/mod-{}.html"


def _module_chapter_link(module: Any) -> str | None:
    """Port of ``.module_chapter_link()``: a sentence linking a module's manual chapter.

    Only metacheck's own modules have a chapter (``mod-<name>.html``, with
    ``_`` as ``-``); metacheck also linked other modules, such as a module
    file of one's own, to a chapter that does not exist.
    """
    if not isinstance(module, str) or module not in _UPSTREAM_MODULES or module in _NO_CHAPTER:
        return None
    url = _MANUAL_CHAPTER.format(module.replace("_", "-"))
    return f"Read more in the [metacheck manual]({url})."


def _report_title_slug(title: Any) -> str:
    """Port of ``.report_title_slug()``: a module title as a heading id (and link target).

    Lower case, spaces as ``-``, and nothing but ``a-z``, ``0-9``, ``_`` and
    ``-``: a title with parentheses (metacheck's ``{#funding-check-(overinclusive)}``)
    is not a valid Pandoc id, so Quarto showed the attribute as text.
    """
    slug = re.sub(r"\s+", "-", str(title).lower())
    return re.sub(r"[^a-z0-9_-]", "", slug)


def _how_it_works_parts(module: Any) -> tuple[list[str] | None, list[str]]:
    """A module's "How It Works" paragraphs and its validation blocks.

    Port of ``.report_how_it_works()``: ``(text, validation)``, where ``text`` is
    the description, details, authors and the link to the manual's chapter
    (``None`` when the module has none of them) and ``validation`` the module's
    validation statement as fenced divs. Used by :func:`module_report` and the
    checklist report.
    """
    validation: list[str] = []
    try:
        info = module_info(module)
        details = info.details or None
        # metacheck's gregexpr() on NULL details errors inside its tryCatch(),
        # which dropped the whole callout, description and authors too (U129)
        found = [] if details is None else regextract_all(r"<validation>.*?</validation>", details)
        if found:
            validation = [
                sub(
                    r"\s*</validation>",
                    "\n:::",
                    sub(r"<validation>\s*", "::: {.validation}\nValidation: ", v),
                )
                for v in found
            ]
        author_ack = None
        if info.author:
            a = [_strip_email(x) for x in info.author]
            if len(a) < 3:
                authors = " and ".join(a)
            else:
                authors = ", ".join(a[:-1]) + " and " + a[-1]
            author_ack = f"This module was developed by {authors}"
        if details is not None:
            details = gsub(r"\s*<validation>.*</validation>\s*", "", details)
        chapter_link = _module_chapter_link(module)
        paragraphs = [
            p
            for p in (info.description or None, details, author_ack, chapter_link)
            if p is not None
        ]
        return (paragraphs or None), validation
    except Exception:
        return None, validation


def _how_it_works(module: Any) -> tuple[str | None, list[str]]:
    """The "How It Works" callout and validation blocks for a module."""
    paragraphs, validation = _how_it_works_parts(module)
    if paragraphs is None:
        return None, validation
    return cast(str, collapse_section(paragraphs, "How It Works", callout="note")), validation


def _module_report_blocks(module_output: ModuleOutput, header: Any = 3) -> list[Any]:
    tl = module_output.traffic_light if module_output.traffic_light is not None else "info"
    tl_symbol = emojis.get(f"tl_{tl}")
    title = module_output.title
    level = _header_level(header)
    head: list[str]
    # an undefined traffic light has no emoji (metacheck 0.4 keeps the heading, with
    # the blank where the emoji would be; its earlier sprintf() with NULL lost it: U128)
    symbol = "" if tl_symbol is None else tl_symbol
    if header is None:
        head = [""]
    elif level == 0:
        head = [f"{symbol} {title}"]
    elif level is not None and 1 <= level <= 6:
        head = [f"{'#' * level} {symbol} {title} {{#{_report_title_slug(title)} .{tl}}}"]
    else:
        head = [_as_text(header)]

    summary_text = module_output.summary_text
    # without a summary text the summary line is "..." and the report still shows
    summary = _flatten(summary_text) if summary_text is not None else ["..."]
    report = module_output.report if module_output.report is not None else summary_text
    blocks: list[Any] | None = _flatten(report)
    if blocks is not None and all(isinstance(b, str) and b == "" for b in blocks):
        blocks = None
    # a failed module's report is its error message, plain text: as markdown,
    # "<haven_labelled>" was taken as an HTML tag and left out of the page
    if module_output.traffic_light == "fail" and blocks is not None:
        blocks = [_stat_html_escape(b) if isinstance(b, str) else b for b in blocks]

    hiw, validation = _how_it_works(module_output.module)

    # no <div> inside <details>: Pandoc cannot follow a raw <div> left open
    # around fenced divs (metacheck dropped it too)
    pre: str | None = "<details><summary>View detailed feedback</summary>"
    post: str | None = "</details>"
    if blocks is None or (summary_text is not None and _all_equal(summary, blocks, False)):
        pre = post = None
        blocks = None
    elif not any(isinstance(b, ReportTable) for b in blocks) and (
        len("\n\n".join(_block_text(b) for b in blocks)) < 300
    ):
        # a short report is shown open; a report with a table always folds
        # (metacheck measures the R chunk, whose code is long but for the
        # smallest tables; D75)
        pre = post = None

    out: list[Any] = [*head, *summary]
    if pre is not None:
        out.append(pre)
    out.extend(blocks or [])
    if post is not None:
        out.append(post)
    if hiw is not None:
        out.append(hiw)
    out.extend(validation)
    return out


def module_report(module_output: ModuleOutput, header: Any = 3) -> str:
    """Port of ``module_report()``: the report text for one module's output.

    ``header`` is the heading level (1-6), ``0`` for an unmarked title,
    ``None`` for no heading, or a string to use as the heading. Tables are
    written as raw HTML blocks (D75). The text is in the form of the session's
    :func:`~metacheck.report.blocks.report_type`: under ``"checklist"`` (the
    default) callouts fold in ``<details>`` boxes, in the static reports they
    are open, and in the others they are Quarto callouts.
    """
    blocks = _module_report_blocks(module_output, header)
    rt = _report_type()
    if rt == "checklist":
        return fold_markdown(render_blocks(blocks, static_table_chunk))
    if _report_is_static(rt):
        return static_markdown(render_blocks(blocks, static_table_chunk))
    return render_blocks(blocks, table_chunk)


# ---------------------------------------------------------------------------
# report_module_run()
# ---------------------------------------------------------------------------


def _paper_summary_table(paper: Any) -> Any:
    import pandas as pd

    pid = getattr(paper, "paper_id", None) if isinstance(paper, Paper) else None
    if pid is None:
        return pd.DataFrame()
    return pd.DataFrame({"paper_id": pd.Series([pid], dtype="string")})


_REPORT_PROGRESS: contextvars.ContextVar[Callable[[dict[str, Any]], None] | None] = (
    contextvars.ContextVar("metacheck_report_progress", default=None)
)


@contextlib.contextmanager
def report_progress(callback: Callable[[dict[str, Any]], None]) -> Iterator[None]:
    """Emit structured per-module progress events while :func:`report_module_run` runs.

    Each event is a dict with ``event`` in ``{"module_start", "module_complete",
    "module_error"}``, ``module`` (label), ``completed`` (count finished so far),
    ``total`` (module count), plus ``status``, ``output`` (the :class:`ModuleOutput`),
    and ``error`` (when failed). Exceptions raised by *callback* are suppressed so a
    progress listener never aborts a check run.
    """
    token = _REPORT_PROGRESS.set(callback)
    try:
        yield
    finally:
        _REPORT_PROGRESS.reset(token)


def _emit_report_progress(event: dict[str, Any]) -> None:
    callback = _REPORT_PROGRESS.get()
    if callback is not None:
        with contextlib.suppress(Exception):
            callback(event)


#: Upstream modules each built-in module may read via ``get_prev_outputs()``.
#: Edges are kept only for upstream modules that appear earlier in ``modules``.
#: Any module not listed here (packs, local files, callables) acts as a barrier
#: waiting for all earlier modules.
_BUILTIN_MODULE_DEPS: dict[str, frozenset[str]] = {
    "ai_disclosure_check": frozenset(),
    "all_p_values": frozenset(),
    "all_urls": frozenset(),
    "author_check": frozenset(),
    "code_check": frozenset({"repo_check", "data_check"}),
    "codebook_check": frozenset({"repo_check", "code_check", "data_check"}),
    "coi_check": frozenset(),
    "data_check": frozenset({"repo_check", "codebook_check"}),
    "ethics_check": frozenset(
        {"power", "stat_p_exact", "stat_check", "repo_check", "data_check", "prereg_check"}
    ),
    "figure_table_refs": frozenset(),
    "funding_check": frozenset(),
    "license_check": frozenset(),
    "marginal": frozenset(),
    "open_practices": frozenset(),
    "peer_review": frozenset(),
    "power": frozenset(),
    "prereg_check": frozenset(),
    "psychds_check": frozenset({"data_check", "codebook_check"}),
    "ref_accuracy": frozenset(),
    "ref_consistency": frozenset(),
    "ref_miscitation": frozenset(),
    "ref_pubpeer": frozenset(),
    "ref_replication": frozenset(),
    "ref_retraction": frozenset(),
    "ref_summary": frozenset({"ref_accuracy", "ref_pubpeer", "ref_replication", "ref_retraction"}),
    "reg_check": frozenset({"prereg_check"}),
    "repo_check": frozenset(),
    "reproducibility_check": frozenset({"repo_check", "data_check", "code_check"}),
    "scale_check": frozenset({"repo_check", "code_check", "data_check", "codebook_check"}),
    "stat_check": frozenset(),
    "stat_effect_size": frozenset(),
    "stat_p_exact": frozenset(),
    "stat_p_nonsig": frozenset(),
    "tortured_phrases": frozenset(),
}


#: Built-in modules declaring ``requires=["network"]``.
_BUILTIN_NETWORK_MODULES: frozenset[str] = frozenset(
    {
        "code_check",
        "data_check",
        "peer_review",
        "prereg_check",
        "psychds_check",
        "ref_accuracy",
        "ref_pubpeer",
        "reg_check",
        "repo_check",
        "reproducibility_check",
        "scale_check",
        "tortured_phrases",
    }
)

#: Built-in modules declaring ``requires=["llm"]``.
_BUILTIN_LLM_MODULES: frozenset[str] = frozenset(
    {
        "data_check",
        "power",
        "psychds_check",
        "reg_check",
    }
)


def _builtin_name(mod: Any) -> str | None:
    if not isinstance(mod, str):
        return None
    if mod in _BUILTIN_MODULE_DEPS:
        return mod
    qualified = split_ref(mod)
    if (
        qualified is not None
        and qualified[0] == "metacheck"
        and qualified[1] in _BUILTIN_MODULE_DEPS
    ):
        return qualified[1]
    return None


def _has_io_module(
    modules: Sequence[Any],
    labels: Sequence[str],
    args: Mapping[str, Mapping[str, Any]],
) -> bool:
    """Whether any selected module performs network or LLM I/O."""
    from metacheck.utils import get_option

    llm_on = get_option("metacheck.llm.use", False) is True
    for mod, label in zip(modules, labels, strict=True):
        mod_args = args.get(label) or {}
        local_only = mod_args.get("local_only") is True
        mod_llm = mod_args.get("llm")
        mod_llm_on = (mod_llm is True) if mod_llm is not None else llm_on
        bname = _builtin_name(mod)
        if bname is not None:
            if bname in _BUILTIN_NETWORK_MODULES and not local_only:
                return True
            if bname in _BUILTIN_LLM_MODULES and (
                (bname == "power" and mod_llm is not False) or mod_llm_on
            ):
                return True
            continue
        try:
            reqs = set(module_find(mod).requires)
        except Exception:
            reqs = set()
        if ("network" in reqs and not local_only) or ("llm" in reqs and mod_llm_on):
            return True
    return False


def _resolve_workers(
    parallel: bool | int | str | None,
    modules: Sequence[Any] = (),
    labels: Sequence[str] = (),
    args: Mapping[str, Mapping[str, Any]] | None = None,
) -> int:
    from metacheck.utils import get_option

    val = get_option("metacheck.parallel", "auto") if parallel is None else parallel
    if val is None or val is False:
        return 1
    if val is True:
        return min(8, max(2, os.cpu_count() or 4))
    if isinstance(val, str) and val.lower() == "auto":
        if len(modules) <= 1:
            return 1
        deps = _module_dag(modules, labels)
        if not any(len(d) < i for i, d in enumerate(deps)):
            return 1
        if not _has_io_module(modules, labels, args or {}):
            return 1
        return min(8, max(4, os.cpu_count() or 4))
    if isinstance(val, int) and val >= 1:
        return int(val)
    raise ValueError("`parallel` must be 'auto', a boolean, or a positive integer")


def _module_dag(modules: Sequence[Any], labels: Sequence[str]) -> list[tuple[int, ...]]:
    """For each module index ``i``, the earlier indices ``j < i`` it must wait for."""
    dep_keys = [_builtin_name(m) or lbl for m, lbl in zip(modules, labels, strict=True)]
    deps: list[tuple[int, ...]] = []
    for i, mod in enumerate(modules):
        builtin_name = _builtin_name(mod)
        if builtin_name is not None:
            wanted = _BUILTIN_MODULE_DEPS[builtin_name]
            deps.append(tuple(j for j in range(i) if dep_keys[j] in wanted))
        else:
            # Unknown / custom / pack module: wait for all earlier modules.
            deps.append(tuple(range(i)))
    return deps


def _merge_summary_table(cur: Any, mod_st: Any, suffix: str) -> Any:
    """Left-join one module's ``summary_table`` columns onto *cur* (matching ``module_run()``)."""
    import pandas as pd

    before = set(cur.columns)
    if (
        len(cur) == 1
        and len(mod_st) == 1
        and cur.index.equals(mod_st.index)
        and (
            (lp := cur["paper_id"].iloc[0]) is not pd.NA
            and (rp := mod_st["paper_id"].iloc[0]) is not pd.NA
            and lp is not None
            and rp is not None
            and str(lp) == str(rp)
        )
    ):
        out = cur.copy(deep=False)
        for col in mod_st.columns:
            if col == "paper_id":
                continue
            target_col = f"{col}{suffix}" if col in before else col
            out[target_col] = mod_st[col]
        return out
    right = mod_st.copy()
    right["paper_id"] = right["paper_id"].astype(pd.StringDtype())
    return cur.merge(right, on="paper_id", how="left", suffixes=("", suffix))


def _run_modules_parallel(
    paper: Any,
    modules: list[Any],
    labels: list[str],
    args: Mapping[str, Mapping[str, Any]],
    bar: Any,
    workers: int,
) -> tuple[dict[str, ModuleOutput], Any]:
    """Execute *modules* respecting their ``get_prev_outputs()`` DAG across threads."""
    import pandas as pd

    n = len(modules)
    deps = _module_dag(modules, labels)
    dependents: list[list[int]] = [[] for _ in range(n)]
    remaining: list[set[int]] = []
    for i, d in enumerate(deps):
        remaining.append(set(d))
        for j in d:
            dependents[j].append(i)

    # Normalise paper once so every worker sees the same resolved PaperList / Paper.
    if isinstance(paper, PaperList):
        run_paper: Any = resolve(paper)
        base_summary = pd.DataFrame({"paper_id": pd.Series(run_paper.names, dtype="string")})
    elif isinstance(paper, Paper):
        run_paper = paper
        base_summary = pd.DataFrame({"paper_id": pd.Series([run_paper.paper_id], dtype="string")})
    elif isinstance(paper, list | tuple) and all(isinstance(p, Paper) for p in paper):
        run_paper = resolve(PaperList(paper))
        base_summary = pd.DataFrame({"paper_id": pd.Series(run_paper.names, dtype="string")})
    elif isinstance(paper, pd.DataFrame):
        run_paper = paper
        base_summary = (
            pd.DataFrame(
                {"paper_id": run_paper["paper_id"].astype("string").reset_index(drop=True)}
            )
            if "paper_id" in run_paper.columns
            else pd.DataFrame()
        )
    else:
        run_paper = paper
        base_summary = pd.DataFrame(
            {"paper_id": pd.Series([getattr(run_paper, "paper_id", None)], dtype="string")}
        )

    completed: list[ModuleOutput | None] = [None] * n
    failed_exc: list[Exception | None] = [None] * n

    def _exec_one(
        idx: int, inp: Any, mod: Any, label: str, mod_args: dict[str, Any]
    ) -> tuple[int, ModuleOutput | None, Exception | None]:
        try:
            with running_module(label):
                return idx, module_run(inp, mod, **mod_args), None
        except StaleDocumentError:
            raise
        except Exception as exc:
            return idx, None, exc

    def _input_for(idx: int) -> Any:
        u = deps[idx]
        if not u:
            return run_paper
        prev_map: dict[str, ModuleOutput] = {}
        for j in u[:-1]:
            mo = completed[j]
            assert mo is not None
            prev_map[mo.module] = replace(mo, paper=None, summary_table=None, prev_outputs={})
        last_mo = completed[u[-1]]
        assert last_mo is not None
        return replace(
            last_mo,
            paper=run_paper,
            summary_table=base_summary.copy(),
            prev_outputs=prev_map,
        )

    in_flight: dict[Future[tuple[int, ModuleOutput | None, Exception | None]], int] = {}
    done_count = 0

    with ThreadPoolExecutor(max_workers=min(workers, n)) as pool:

        def _submit(idx: int) -> None:
            label = labels[idx]
            mod_args = dict(args.get(label) or {})
            mod_args.pop("paper", None)
            mod_args.pop("module", None)
            _emit_report_progress(
                {
                    "event": "module_start",
                    "module": label,
                    "completed": done_count,
                    "total": n,
                }
            )
            ctx = copy_context()
            fut = pool.submit(
                ctx.run, _exec_one, idx, _input_for(idx), modules[idx], label, mod_args
            )
            in_flight[fut] = idx

        for i in range(n):
            if not remaining[i]:
                _submit(i)

        while in_flight:
            done_futs, _ = wait(in_flight, return_when=FIRST_COMPLETED)
            for fut in done_futs:
                i = in_flight.pop(fut)
                try:
                    _, out, exc = fut.result()
                except StaleDocumentError:
                    for pending in in_flight:
                        pending.cancel()
                    raise
                if exc is not None:
                    failed_exc[i] = exc
                    completed[i] = ModuleOutput(
                        module=_builtin_name(modules[i]) or labels[i],
                        title=labels[i],
                        section=None,  # type: ignore[arg-type]
                        table=None,
                        report=str(exc),
                        traffic_light="fail",
                        summary_text="This module failed to run",
                        summary_table=None,
                        paper=run_paper,
                        prev_outputs={},
                    )
                else:
                    completed[i] = out
                note_module(done_count, n, labels[i])
                done_count += 1
                mo_done = completed[i]
                output_copy = (
                    replace(mo_done, prev_outputs={}, paper=None)
                    if isinstance(mo_done, ModuleOutput)
                    else mo_done
                )
                if exc is not None:
                    _emit_report_progress(
                        {
                            "event": "module_error",
                            "module": labels[i],
                            "status": "fail",
                            "completed": done_count,
                            "total": n,
                            "error": str(exc),
                            "output": output_copy,
                        }
                    )
                else:
                    _emit_report_progress(
                        {
                            "event": "module_complete",
                            "module": labels[i],
                            "status": getattr(mo_done, "traffic_light", None) or "info",
                            "completed": done_count,
                            "total": n,
                            "output": output_copy,
                        }
                    )
                bar.tick(tokens={"what": labels[i]})
                for dep_i in dependents[i]:
                    remaining[dep_i].discard(i)
                    if not remaining[dep_i]:
                        _submit(dep_i)
        note_module(n, n, "")

    # Assemble outputs & summary_table in exact input order so results match serial execution.
    outputs: dict[str, ModuleOutput] = {}
    prev_mo: ModuleOutput | None = None
    for i in range(n):
        label = labels[i]
        mo = completed[i]
        assert mo is not None
        if failed_exc[i] is not None:
            warnings.warn(f"Error in {label}", stacklevel=3)
            if prev_mo is not None:
                outputs[prev_mo.module] = replace(prev_mo, prev_outputs={}, paper=None)
                st = (
                    prev_mo.summary_table
                    if prev_mo.summary_table is not None
                    else _paper_summary_table(paper)
                )
            else:
                st = _paper_summary_table(paper)
            prev_mo = replace(mo, summary_table=st)
            continue

        mod_st = mo.summary_table
        if prev_mo is None:
            prev_mo = mo
            continue

        cur_st = (
            prev_mo.summary_table
            if prev_mo.summary_table is not None
            else pd.DataFrame({"paper_id": pd.Series([], dtype="string")})
        )
        extra_cols = (
            [c for c in mod_st.columns if c != "paper_id"]
            if isinstance(mod_st, pd.DataFrame) and "paper_id" in mod_st.columns
            else []
        )
        if extra_cols:
            if "paper_id" not in cur_st.columns:
                warnings.warn(f"Error in {label}", stacklevel=3)
                outputs[prev_mo.module] = replace(prev_mo, prev_outputs={}, paper=None)
                prev_mo = ModuleOutput(
                    module=label,
                    title=label,
                    section=None,  # type: ignore[arg-type]
                    table=None,
                    report="Join columns in `x` must be present in the data.",
                    traffic_light="fail",
                    summary_text="This module failed to run",
                    summary_table=cur_st,
                    paper=run_paper,
                    prev_outputs={},
                )
                continue
            spec = module_find(modules[i])
            suffix = "." + (Path(spec.path).stem if spec.path else spec.name)
            cur_st = _merge_summary_table(cur_st, mod_st, suffix)
        outputs[prev_mo.module] = replace(prev_mo, paper=None, summary_table=None, prev_outputs={})
        prev_mo = replace(mo, summary_table=cur_st)

    assert prev_mo is not None
    outputs[prev_mo.module] = replace(prev_mo, prev_outputs={}, paper=None)
    return outputs, prev_mo.paper


def _prefetch_pubpeer(
    paper: Any,
    modules: Sequence[Any],
    args: Mapping[str, Mapping[str, Any]],
) -> None:
    """Coalesce PubPeer DOIs across ref_pubpeer, peer_review, and PaperList into one POST."""
    from metacheck import http
    from metacheck.db.pubpeer import _URL, pubpeer_comments
    from metacheck.papers import paper_table, ref_table
    from metacheck.utils import get_option

    labels = {_label(m) for m in modules}
    want_ref = "ref_pubpeer" in labels
    want_pr = (
        "peer_review" in labels and (args.get("peer_review") or {}).get("lookup", True) is not False
    )
    if not (want_ref or want_pr):
        return
    # Single paper with only one PubPeer-calling module already makes 1 POST on its own.
    is_list = is_paper_list(paper)
    if not is_list and not (want_ref and want_pr):
        return
    url = str(get_option("metacheck.pubpeer.url", _URL) or _URL)
    if http._REQUEST_MEMO.get() is None or not http._is_real_transport(url):
        return
    import contextlib

    with contextlib.suppress(Exception):
        dois: list[str] = []
        if want_ref:
            try:
                rt = ref_table(paper)
                if "doi" in rt.columns:
                    dois.extend(str(d) for d in rt["doi"].dropna().tolist() if str(d))
            except Exception:
                bib = paper_table(paper, "bib")
                if "doi" in bib.columns:
                    dois.extend(str(d) for d in bib["doi"].dropna().tolist() if str(d))
        if want_pr:
            from metacheck.papers.tables import _paper_doi

            papers = list(paper) if is_list else [paper]
            for p in papers:
                d = _paper_doi(p)
                if not d:
                    info = getattr(p, "info", None)
                    if info is not None and "doi" in info.columns and len(info) > 0:
                        raw = info["doi"].iloc[0]
                        if raw is not None and not _is_na(raw) and str(raw):
                            d = str(raw)
                if d:
                    dois.append(d)
        uniq = list(dict.fromkeys(d.lower() for d in dois if d))
        if uniq:
            pubpeer_comments(uniq)


def report_module_run(
    paper: Any,
    modules: str | Sequence[Any],
    args: Mapping[str, Mapping[str, Any]] | None = None,
    *,
    parallel: bool | int | str | None = None,
) -> ReportOutput:
    """Port of ``report_module_run()``: run modules in order and sort them by section.

    Each module runs on the previous one's output (so modules can use
    :func:`~metacheck.module.get_prev_outputs`). A module that errors is
    recorded as a ``"fail"`` output, with a warning, and the chain goes on.
    ``args`` maps module names to extra arguments for them. Every module accepts
    an ``llm`` argument (``True`` or ``False``) controlling whether that module
    may use the language model; its default copies :func:`~metacheck.llm.llm_use`.
    A later module that reads an earlier module's result uses it as it was made.
    When ``codebook_check`` comes before ``scale_check`` it runs with
    ``extract_scales=True`` and ``scale_report=False``, so that the data files are read
    once and ``scale_check`` reports the scales; a value for ``extract_scales`` in
    ``args`` decides this instead.

    By default (``parallel="auto"``, configurable via option ``metacheck.parallel``),
    independent modules run concurrently across a thread pool whenever the selected
    DAG contains network- or LLM-bound modules that can overlap, while pure-offline
    chains stay serial. Pass ``parallel=True`` (or an integer worker count ``>= 2``)
    to force parallel execution, or ``parallel=False`` to force serial execution.
    All ``get_prev_outputs()`` dependencies, deterministic output ordering, and
    ``summary_table`` merging are preserved, and identical metadata GET/HEAD
    requests are coalesced across modules for the duration of the run.

    Each paper's tables are read once per run, so a module must not edit a paper
    in place (the modules after it would not see the edit); with
    ``METACHECK_CHECK_MUTATION=1`` such an edit raises
    :class:`~metacheck.core.errors.StaleDocumentError` before the next module.
    """
    from metacheck import http
    from metacheck.modules._scale_check import _scale_check_args
    from metacheck.utils import local_options, pb

    modules = [modules] if isinstance(modules, str | os.PathLike) else list(modules)
    if not modules:
        # R fails here too (its progress bar, or `module_output[[op$module]]`)
        raise ValueError("No modules to run: `modules` is empty")
    labels = [_label(m) for m in modules]
    args = _scale_check_args(modules, args, labels)
    workers = _resolve_workers(parallel, modules, labels, args)
    bar = pb(len(modules), ":what [:bar] :current/:total :elapsedfull")
    # When the code will run, the first module that downloads fetches what the run needs
    # as well, so no host is asked for the repository twice (R's report_module_run();
    # metacheck.archives.download._download_for_run())
    for_run = (
        {"metacheck.download_for_run": True}
        if "reproducibility_check" in modules
        and (args.get("reproducibility_check") or {}).get("execute") is True
        else {}
    )
    use_parallel = (
        workers > 1
        and len(modules) > 1
        and not isinstance(paper, ModuleOutput)
        and not mutation_check_enabled()
        and len(set(labels)) == len(labels)
    )
    # a run session shares download clocks, budgets, file memos and module memos;
    # a trusted scope builds each paper's Doc once for all the modules;
    # a request session coalesces identical metadata GET/HEAD calls across modules
    from metacheck.module import run_session

    with run_session(), trusted_scope(), http._request_session(), local_options(for_run):
        try:
            _prefetch_pubpeer(paper, modules, args)
            bar.tick(0, tokens={"what": "Running modules"})
            if use_parallel:
                outputs, out_paper = _run_modules_parallel(
                    paper, modules, labels, args, bar, workers
                )
            else:
                op: Any = paper
                ran: str | None = None
                for done, module in enumerate(modules):
                    label = labels[done]
                    check_mutation(ran)  # the module before edited a paper in place (CI check)
                    note_module(done, len(modules), label)
                    _emit_report_progress(
                        {
                            "event": "module_start",
                            "module": label,
                            "completed": done,
                            "total": len(modules),
                        }
                    )
                    bar.tick(0, tokens={"what": label})
                    mod_args = dict(args.get(label) or {})
                    mod_args.pop("paper", None)
                    mod_args.pop("module", None)
                    error_message: str | None = None
                    try:
                        with running_module(label):
                            op = module_run(op, module, **mod_args)
                    except StaleDocumentError:
                        raise
                    except Exception as exc:
                        error_message = str(exc)
                        warnings.warn(f"Error in {label}", stacklevel=2)
                        prev: dict[str, ModuleOutput] = {}
                        if isinstance(op, ModuleOutput):
                            prev = dict(op.prev_outputs or {})
                            prev[op.module] = replace(op, prev_outputs={}, paper=None)
                        summary_table = (
                            op.summary_table
                            if isinstance(op, ModuleOutput) and op.summary_table is not None
                            else _paper_summary_table(paper)
                        )
                        op = ModuleOutput(
                            module=label,
                            title=label,
                            section=None,  # type: ignore[arg-type]  # R's failed output has no section
                            table=None,
                            report=str(exc),
                            traffic_light="fail",
                            summary_text="This module failed to run",
                            summary_table=summary_table,
                            paper=paper,
                            prev_outputs=prev,
                        )
                    output_copy = (
                        replace(op, prev_outputs={}, paper=None)
                        if isinstance(op, ModuleOutput)
                        else op
                    )
                    if error_message is not None:
                        _emit_report_progress(
                            {
                                "event": "module_error",
                                "module": label,
                                "status": "fail",
                                "completed": done + 1,
                                "total": len(modules),
                                "error": error_message,
                                "output": output_copy,
                            }
                        )
                    else:
                        _emit_report_progress(
                            {
                                "event": "module_complete",
                                "module": label,
                                "status": getattr(op, "traffic_light", None) or "info",
                                "completed": done + 1,
                                "total": len(modules),
                                "output": output_copy,
                            }
                        )
                    bar.tick(tokens={"what": label})
                    ran = label
                check_mutation(ran)
                note_module(len(modules), len(modules), "")
                if not isinstance(op, ModuleOutput):
                    return ReportOutput(paper=op)
                outputs = dict(op.prev_outputs or {})
                outputs[op.module] = replace(op, prev_outputs={}, paper=None)
                out_paper = op.paper
        finally:
            bar.terminate()

    def rank(mo: ModuleOutput) -> int:
        # factor(sections, section_levels): unknown/missing sections sort last
        return (
            SECTION_LEVELS.index(mo.section)
            if mo.section in SECTION_LEVELS
            else len(SECTION_LEVELS)
        )

    ordered = sorted(outputs.items(), key=lambda kv: rank(kv[1]))
    return ReportOutput(ordered, paper=out_paper)


# ---------------------------------------------------------------------------
# report_qmd()
# ---------------------------------------------------------------------------


@cache
def _template_lines(name: str = "_report.qmd") -> tuple[str, ...]:
    text = (
        resources.files("metacheck.report").joinpath("templates", name).read_text(encoding="utf-8")
    )
    lines = re.split(r"\r\n|\r|\n", text)
    if lines and lines[-1] == "":
        lines.pop()
    return tuple(lines)


def _template_head(static: bool) -> str:
    """The template up to its demo part: ``_report_simple.Rmd`` for a static report."""
    lines = _template_lines("_report_simple.Rmd" if static else "_report.qmd")
    return "\n".join(lines[: lines.index("<!-- Demo -->")])


def _fill(template: str, values: Sequence[str]) -> str:
    """Fill the ``%s`` slots of *template* in order, as ``sprintf()`` does (a ``%``
    in the template's CSS needs no escaping, and a ``%s`` in a value stays as it is)."""
    parts = template.split("%s")
    if len(parts) - 1 < len(values):
        raise ValueError(f"the template has {len(parts) - 1} slots for {len(values)} values")
    out = [parts[0]]
    for i, part in enumerate(parts[1:]):
        out.append(values[i] if i < len(values) else "%s")
        out.append(part)
    return "".join(out)


_CONTROL_BREAK_RE = re.compile(r"[\r\n\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u0085\u2028\u2029]+")


def _single_line(text: str) -> str:
    """Collapse line breaks and control characters so metadata cannot break YAML or HTML blocks."""
    return _CONTROL_BREAK_RE.sub(" ", text)


def _doi_markdown(doi: str) -> str:
    """Format a paper DOI as a Markdown link safe against HTML/Markdown/URL injection."""
    from urllib.parse import quote

    clean = _single_line(doi).strip()
    if not clean:
        return ""
    href = f"https://doi.org/{quote(clean, safe='/:._-')}"
    label = (
        clean.replace("\\", "&#92;")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("[", "&#91;")
        .replace("]", "&#93;")
    )
    return f"DOI: [{label}]({href})"


def _report_version() -> str:
    from metacheck._version import UPSTREAM, __version__

    return f"{UPSTREAM['version']} (pytacheck {__version__})"


def _info_values(paper: Any, column: str) -> list[Any] | None:
    info = getattr(paper, "info", None) if paper is not None else None
    if info is None or not hasattr(info, "columns") or column not in info.columns:
        return None
    return cast("list[Any]", info[column].tolist())


def _is_na(x: Any) -> bool:
    import pandas as pd

    try:
        return x is None or bool(pd.isna(x))
    except (TypeError, ValueError):
        return False


#: The legend of a brief report, in its info box (R: report_qmd()'s legend_items).
_LEGEND = (
    "Legend: ⚠️ possible problems detected; \U0001f50d something to check; "
    "✅️ no problems detected; ℹ️ informational only; ⬜ not applicable; ☠️ check failed."
)
_NOTHING_FLAGGED = (
    '<li class="mc-summary-row">Nothing flagged -- no modules reported a red, yellow, '
    "or fail status.</li>"
)


@dataclass
class _SummaryRow:
    """One module in the report's summary."""

    tl: str
    symbol: str  # "" for a traffic light without an emoji
    title: str
    slug: str
    text: str  # the one-line summary ("" when the summary is a list)
    items: str  # the summary when it is a markdown list (else "")
    todo: list[str]  # a brief report's to-do items

    def html(self, link: bool, rendered: bool = True) -> str:
        """The row as metacheck writes it: raw HTML, then its lists as markdown.

        *rendered* turns the markdown of its title and text into HTML, for the pages
        pytacheck renders itself (raw HTML is not read as markdown there); a qmd keeps
        them as written, as metacheck's does, and Quarto renders them.
        """
        from metacheck.report.render import _render_inline

        title = _render_inline(self.title) if rendered else self.title
        if link:
            title = f'<a href="#{self.slug}">{title}</a>'
        if not self.text:
            text = ""
        elif rendered:
            text = _render_inline(self.text.replace("\n", " "))
        else:
            text = self.text
        row = (
            f'<li class="mc-summary-row {self.tl}"><span class="mc-summary-icon">{self.symbol}'
            f'</span><span class="mc-summary-body"><span class="mc-summary-title">{title}</span>'
            f'<span class="mc-summary-text">{text}</span></span></li>'
        )
        for block in (self.items, "\n".join(self.todo)):
            if block:
                row += f"\n\n::: {{.mc-summary-todo}}\n{block}\n:::\n\n"
        return row

    def gfm(self, link: bool) -> str:
        """The row as a plain markdown bullet, its lists nested under it."""
        symbol = f"{self.symbol} " if self.symbol else ""
        title = f"[{self.title}](#{self.slug})" if link else f"**{self.title}**"
        text = f": {self.text}" if self.text else ""
        lines = [f"- {symbol}{title}{text}"]
        for block in (self.items, "\n".join(self.todo)):
            if block:
                lines += ["    " + line if line else "" for line in block.split("\n")]
        return "\n".join(lines)


def _summary_row(mo: ModuleOutput, brief: bool) -> _SummaryRow:
    from metacheck.report.brief import _brief_summary_text, flagged_bullets

    tl = mo.traffic_light if mo.traffic_light is not None else "info"
    emoji = emojis.get(f"tl_{tl}")
    summary_text = mo.summary_text if mo.summary_text is not None else ""
    if not isinstance(summary_text, str):
        summary_text = " ".join("NA" if s is None else str(s) for s in _flatten(summary_text))
    if brief:
        summary_text = _brief_summary_text(str(mo.module), summary_text)
    # a summary that starts with a line break is a markdown list: it goes
    # under the row instead of into its one line
    is_list = summary_text[:1] == "\n"
    return _SummaryRow(
        tl=tl,
        # an undefined traffic light has no emoji (metacheck's sprintf() with
        # NULL dropped the whole line; U128)
        symbol="" if emoji is None else emoji,
        title=str(mo.title),
        slug=_report_title_slug(mo.title),
        text="" if is_list else summary_text,
        items=summary_text.strip(" \t\r\n") if is_list else "",
        todo=flagged_bullets(mo) if brief else [],
    )


@dataclass
class _ReportParts:
    report_type: str
    subtitle: str
    version: str
    date: str
    doi_text: str
    rows: list[_SummaryRow]
    body: list[Any]  # section titles and module report blocks (tables as blocks)
    extraction_banner: str = ""

    @property
    def brief(self) -> bool:
        return _report_is_brief(self.report_type)

    @property
    def static(self) -> bool:
        return _report_is_static(self.report_type)

    def summary(self, rendered: bool = True) -> str:
        """The summary in metacheck's markup (raw HTML rows; qmd and HTML pages)."""
        rows = [r.html(link=not self.brief, rendered=rendered) for r in self.rows]
        if self.brief and not rows:
            rows = [_NOTHING_FLAGGED]
        return '## Summary\n\n<ul class="mc-summary">\n\n{}\n\n</ul>\n\n'.format("\n\n".join(rows))

    def summary_gfm(self) -> str:
        rows = [r.gfm(link=not self.brief) for r in self.rows]
        if self.brief and not rows:
            rows = ["Nothing flagged -- no modules reported a red, yellow, or fail status."]
        return "## Summary\n\n{}\n\n".format("\n".join(rows))

    def body_text(self, table: Callable[[ReportTable], str]) -> str:
        text = render_blocks(self.body, table)
        if not self.brief:  # (R collapses blank lines only in the module sections)
            text = re.sub(r"\n{3,}", "\n\n", text)
        if self.static:
            text = static_markdown(text)
        return text

    def info_lines(self) -> list[str]:
        """The version, date and DOI lines of the report's info box."""
        lines = [
            f"[Metacheck](http://www.scienceverse.org/metacheck) version {self.version}",
            f"Report Created: {self.date}",
        ]
        doi = f"{self.doi_text} <!-- doi, if exists -->".strip()
        return [*lines, doi]

    def legend_box(self, info: Sequence[str] | None = None) -> str:
        """A brief report's box: version, date and DOI, then the legend."""
        lines = "  \n".join(info if info is not None else self.info_lines())
        return f"::: {{.legend}}\n{lines}\n\n---\n\n{_LEGEND}\n:::"

    def head(self) -> str:
        """The template's head (YAML, style and introduction) with its slots filled."""
        # a backslash is escaped as well as a quotation mark ("\\sigma" in a title),
        # and line breaks/control chars collapsed so a title cannot break YAML
        # frontmatter or the static banner's HTML block.
        clean_subtitle = _single_line(self.subtitle)
        subtitle = re.sub(r'(["\\])', r"\\\1", clean_subtitle)
        if self.static:
            banner = _html.escape(clean_subtitle, quote=False)
            values = [subtitle, banner, self.version, self.date, self.doi_text]
        else:
            values = [subtitle, self.version, self.date, self.doi_text]
        head = _fill(_template_head(self.static), values)
        if not self.brief:
            return head
        # Split off YAML frontmatter before matching </style> so a title containing
        # "</style>" cannot match inside the YAML header.
        fm = re.match(r"\A---\n.*?\n---\n", head, flags=re.S)
        yaml_prefix = fm.group(0) if fm else ""
        rest = head[len(yaml_prefix) :]
        # a brief report keeps the YAML, the style (and the banner of a simple
        # report), then the version, date and legend in one box
        found = re.search(r"::: ?\{#info\}\n(.*?)\n:::", rest, flags=re.S)
        info = [x.strip() for x in found.group(1).strip().split("\n")] if found else None
        if self.static:
            rest = re.sub(r"(</style>\n.*?<!-- End Banner -->\n).*$", r"\1", rest, flags=re.S)
            rest += '\n<div class="mc-page">\n'
        else:
            rest = re.sub(r"(</style>\n).*$", r"\1", rest, flags=re.S)
        head = f"{yaml_prefix}{rest}\n\n{self.legend_box(info)}"
        # its only section is the summary: no table of contents
        return head.replace("toc: true", "toc: false", 1)

    def text(self, table: Callable[[ReportTable], str]) -> str:
        parts = [self.head()]
        if self.extraction_banner:
            parts.append(self.extraction_banner)
        parts.extend([self.summary(rendered=False), self.body_text(table)])
        # R pastes its closing div (empty unless the template is static) and a last
        # newline, each after a blank line
        closing_div = "\n\n</div>\n" if self.static else ""  # closes <div class="mc-page">
        return "\n\n".join([*parts, closing_div, "\n"])


def _report_parts(
    module_output: Any,
    paper: Any = None,
    report_type: str = "full",
    version: str | None = None,
) -> _ReportParts:
    # metacheck's default `paper = list()` always failed (`nrow(paper$author) > 0`),
    # and a paper whose info lacks a title or DOI lost the report header
    # (`ifelse(logical(0), ...)`); here they are just left out (U128)
    from metacheck.papers.extraction import extraction_banner_md
    from metacheck.papers.tables import _paper_doi, _paper_info_fallback
    from metacheck.report.brief import FEEDBACK, FLAGGED_LIGHTS, validation_table

    outputs = _module_output_list(module_output)
    brief = _report_is_brief(report_type)
    titles = _info_values(paper, "title")
    subtitle = ("" if _is_na(titles[0]) else str(titles[0])) if titles else ""
    if not subtitle:
        fb_title = _paper_info_fallback(paper, "title")
        if fb_title is not None:
            subtitle = str(fb_title)
    from metacheck.report.inert import inert_blocks

    dois = _info_values(paper, "doi")
    doi = dois[0] if dois else None
    if _is_na(doi) or doi == "":
        doi = _paper_doi(paper)
    doi_text = "" if _is_na(doi) or doi == "" else _doi_markdown(str(doi))
    banner = extraction_banner_md(paper)
    if banner:
        banner = inert_blocks(banner)

    # a brief report lists only what needs attention, and has no module sections
    # (and a module that asks to stay, whatever its light: ``brief=True`` in its output,
    # as reproducibility_check does when it ran code)
    shown = (
        [mo for mo in outputs if mo.traffic_light in FLAGGED_LIGHTS or mo.get("brief") is True]
        if brief
        else outputs
    )
    rows = [_summary_row(mo, brief) for mo in shown]
    body: list[Any] = []
    if brief:
        # (R pastes an empty validation block when nothing is flagged)
        body.append(validation_table(shown) if shown else "")
        body.append(FEEDBACK)
    else:
        for sec in SECTION_LEVELS:
            section_op = [
                mo
                for mo in outputs
                if mo.section == sec and mo.traffic_light not in _BAD_TRAFFIC_LIGHTS
            ]
            if not section_op:
                continue
            body.append(f"## {sec[:1].upper()}{sec[1:]} Modules")
            for mo in section_op:
                body.extend(_module_report_blocks(mo))
    return _ReportParts(
        report_type=report_type,
        subtitle=subtitle,
        version=version or _report_version(),
        date=_dt.date.today().isoformat(),
        doi_text=doi_text,
        rows=rows,
        body=body,
        extraction_banner=banner,
    )


def _resolve_report_type(
    report_type: str | Sequence[str] | None, renderer: str = "pytacheck"
) -> str:
    """*report_type*, or the session's :func:`~metacheck.report.blocks.report_type` when ``None``.

    Quarto cannot render the default, static report, so it gets a full one unless a type is asked.
    """
    if report_type is not None:
        return _check_report_type(report_type)
    return "full" if renderer == "quarto" and not _report_type_state else _report_type()


def report_qmd(
    module_output: Any,
    paper: Any = None,
    tables: str = "html",
    report_type: str | Sequence[str] | None = None,
    *,
    version: str | None = None,
) -> str:
    """Port of ``report_qmd()``: the Quarto report for module output.

    Each table is a raw HTML block, and a report with tables ends with their
    styles and pagination script, so Quarto alone renders the document.
    metacheck writes R chunks, which need R and metacheck to render (D75);
    ``tables`` takes only ``"html"``.

    ``report_type`` (default: :func:`~metacheck.report.blocks.report_type`)
    ``"brief"`` keeps only the flagged modules, with their to-do items. A
    simple report (``"simple"``, ``"simple_brief"``) is an R Markdown
    document for Pandoc (``_report_simple.Rmd``, as metacheck writes it):
    static tables, callouts open, tabs as headings, and no script. A checklist
    report (``"checklist"``) has its own template and layout
    (:func:`~metacheck.report.checklist.checklist_qmd`).
    """
    if tables != "html":
        raise ValueError(
            "'tables' should be 'html': the R table chunks of metacheck's .qmd are not written"
        )
    rt = _resolve_report_type(report_type)
    if rt == "checklist":
        from metacheck.report.checklist import checklist_qmd

        return checklist_qmd(module_output, paper, version=version)
    parts = _report_parts(module_output, paper, rt, version)
    if parts.static:
        return cast(str, _report_inert_code(parts.text(static_table_chunk), quarto=False))
    text = parts.text(table_chunk)
    if any(isinstance(b, ReportTable) for b in parts.body):
        text = (
            text
            + "\n```{=html}\n<style>\n"
            + _asset("report.css").split("/* tables (DataTables look) */", 1)[-1]
            + "\n</style>\n<script>\n"
            + _asset("report.js")
            + "\n</script>\n```\n"
        )
    # Nothing quoted from the paper or its files is run when the page is built
    # (#854): the title in the YAML header, module texts, and Quarto shortcodes.
    return cast(str, _report_inert_code(text, quarto=True))


def _intro_markdown(parts: _ReportParts) -> str:
    """The template's introduction (after its ``<style>``), with shortcodes filled in."""
    if parts.brief:
        return parts.legend_box()
    body = _template_head(False).split("</style>", 1)[-1]
    body = body.replace("{{< meta metacheck.version >}}", parts.version)
    body = body.replace("{{< meta metacheck.report-created >}}", parts.date)
    return body.replace("%s <!-- doi, if exists -->", parts.doi_text)


def _simple_html(parts: _ReportParts) -> str:
    """A simple report's page: static, with no script (``_report_simple.Rmd``)."""
    from metacheck._version import __version__
    from metacheck.report.render import simple_page

    head = parts.head()
    # Strip YAML frontmatter first so a subtitle containing <style> or </style>
    # cannot split the template's style block or leak raw HTML into intro.
    body_head = re.sub(r"\A---\n.*?\n---\n", "", head, count=1, flags=re.S)
    css = body_head.split("<style>", 1)[-1].split("</style>", 1)[0]
    intro = body_head.split("</style>", 1)[-1]
    toc = "" if parts.brief else "<!-- TOC -->"
    slots = TableSlots(static=True)
    body_parts = [intro, toc]
    if parts.extraction_banner:
        body_parts.append(parts.extraction_banner)
    body_parts.extend([parts.summary(), parts.body_text(slots), "</div>"])
    body = "\n\n".join(body_parts)
    title = f"Metacheck Report – {parts.subtitle}" if parts.subtitle else "Metacheck Report"
    return simple_page(
        title=title, css=css, body_md=body, tables=slots, generator=f"pytacheck {__version__}"
    )


def report_html(
    module_output: Any,
    paper: Any = None,
    report_type: str | Sequence[str] | None = None,
    *,
    version: str | None = None,
    include_highlights: bool = False,
) -> str:
    """The report as a self-contained HTML page (no R or Quarto needed).

    A simple report (``report_type="simple"`` or ``"simple_brief"``) is a
    static page with no script at all, safe to send by email. So is a checklist
    report (``report_type="checklist"``, :func:`~metacheck.report.checklist.checklist_html`).
    With ``include_highlights=True``, embeds a JSON script block
    (``<script type="application/json" id="mc-pdf-highlights">``) holding page
    numbers and PDF bounding boxes (from bibr's ``include_region_meta=True``)
    for interactive PDF viewers.
    """
    from metacheck.report.inert import inert_page

    rt = _resolve_report_type(report_type)
    if rt == "checklist":
        from metacheck.report.checklist import checklist_html

        page = checklist_html(module_output, paper, version=version)
    else:
        page = inert_page(
            _module_output_list(module_output),
            lambda outputs: _html_page_of(_report_parts(outputs, paper, rt, version)),
        )
    if include_highlights and paper is not None:
        import json

        from metacheck.papers.locations import pdf_highlights

        hl = pdf_highlights(module_output, paper)
        if hl:
            # Escape "<" as "\u003c" so neither "</script>" nor "<!--" can ever
            # interact with the HTML script-data parser while remaining valid JSON.
            payload = json.dumps(hl, ensure_ascii=False).replace("<", "\\u003c")
            tag = f'<script type="application/json" id="mc-pdf-highlights">{payload}</script>\n'
            if "</body>" in page:
                before, after = page.rsplit("</body>", 1)
                page = f"{before}{tag}</body>{after}"
            else:
                page = page + "\n" + tag
    return page


def _html_page_of(parts: _ReportParts) -> str:
    from metacheck._version import __version__

    if parts.static:
        return _simple_html(parts)
    slots = TableSlots()
    body_parts = [parts.extraction_banner] if parts.extraction_banner else []
    body_parts.extend([parts.summary(), parts.body_text(slots)])
    body = "\n\n".join(body_parts)
    return html_page(
        title="Metacheck Report",
        subtitle=parts.subtitle,
        intro_md=_intro_markdown(parts),
        body_md=body,
        tables=slots,
        generator=f"pytacheck {__version__}",
        toc=not parts.brief,
    )


def report_markdown(
    module_output: Any,
    paper: Any = None,
    report_type: str | Sequence[str] | None = None,
    *,
    version: str | None = None,
) -> str:
    """The report as plain (GitHub-flavoured) Markdown."""
    rt = _resolve_report_type(report_type)
    if rt == "checklist":
        from metacheck.report.checklist import checklist_markdown

        return checklist_markdown(module_output, paper, version=version)
    parts = _report_parts(module_output, paper, rt, version)
    intro = _intro_markdown(parts)
    title = "# Metacheck Report\n\n"
    if parts.subtitle:
        title += f"**{parts.subtitle}**\n\n"
    md_parts = [title + intro]
    if parts.extraction_banner:
        md_parts.append(parts.extraction_banner)
    md_parts.extend([parts.summary_gfm(), parts.body_text(table_gfm)])
    text = "\n\n".join(md_parts)
    return markdown_to_gfm(text).strip() + "\n"


def render_module_outputs(
    module_output: Any,
    paper: Any,
    output_format: str = "html",
    report_type: str | Sequence[str] | None = None,
    *,
    version: str | None = None,
) -> str:
    """The report text for module outputs that have already been computed.

    The REST API's ``/paper/check`` uses this (metacheck's plumber
    ``render_report_html()``: ``report_qmd()`` rendered to one self-contained
    page) so the report reuses the results instead of re-running modules.
    ``module_output`` is a :class:`ReportOutput`, a mapping or a list of
    :class:`~metacheck.module.ModuleOutput`; ``output_format`` is ``"html"``,
    ``"qmd"`` or ``"md"``; ``report_type`` is as for :func:`report`. ``version`` replaces
    the versions the report names (the outputs of the R engine name R metacheck's, see
    :func:`metacheck.rengine.report_version`).
    """
    fmt = output_format.lower()
    if fmt == "html":
        return report_html(module_output, paper, report_type, version=version)
    if fmt == "qmd":
        return report_qmd(module_output, paper, report_type=report_type, version=version)
    if fmt == "md":
        return report_markdown(module_output, paper, report_type, version=version)
    raise ValueError("The output_format must be either 'html', 'qmd' or 'md'.")


# ---------------------------------------------------------------------------
# report()
# ---------------------------------------------------------------------------


def _check_modules(modules: Sequence[Any]) -> list[Any]:
    """R: ``sapply(modules, module_find)``; unported metacheck modules are skipped."""
    from metacheck.log import logger
    from metacheck.module import ModuleError

    kept = []
    for m in modules:
        try:
            module_find(m)
        except ModuleError:
            if isinstance(m, str) and m in _UPSTREAM_MODULES:
                logger("report", {"module": m, "error": "module not available in pytacheck"})
                warnings.warn(
                    f"The module '{m}' is not available in pytacheck yet and was skipped",
                    stacklevel=3,
                )
                continue
            raise
        kept.append(m)
    return kept


def _write(text: str, path: str) -> None:
    # R write() adds a final newline
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text + "\n")


def _report_move(
    src: str | os.PathLike[str],
    dst: str | os.PathLike[str],
    rename: Callable[[str, str], Any] = os.replace,
) -> None:
    """Port of ``.report_move()``: move the rendered report to *dst*, also to another disk.

    A rename cannot cross file systems (a server whose output folders are on a
    storage volume), so when it fails the file is copied and the original
    removed. ``rename`` is replaceable in tests.
    """
    try:
        if rename(str(src), str(dst)) is not False:
            return
    except OSError:
        pass
    if not os.path.exists(src):
        raise FileNotFoundError(f"The rendered report was not found ({src}).")
    try:
        shutil.copyfile(src, dst)
    except OSError as err:
        raise OSError(f"The report could not be saved as {dst}.") from err
    os.unlink(src)


def _render_quarto(qmd_text: str, output_file: str) -> None:
    quarto = shutil.which("quarto")
    if quarto is None:
        raise RuntimeError("Quarto is not installed (https://quarto.org)")
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "report.qmd"
        src.write_text(qmd_text + "\n", encoding="utf-8")
        res = subprocess.run(  # noqa: S603 - quarto from PATH, our own temp file
            [quarto, "render", str(src), "--to", "html", "--quiet"],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0:
            raise RuntimeError((res.stderr or res.stdout or "quarto render failed").strip())
        _report_move(Path(tmp) / "report.html", output_file)


def _report_temp_message(path: Any) -> None:
    """Say where a report without a file name went: the temporary folder."""
    from metacheck.utils import message

    paths = path.values() if isinstance(path, Mapping) else path
    shown = [path] if isinstance(path, str | os.PathLike) else list(paths)
    message(
        "The report is in the temporary folder, which is removed when the system "
        "cleans it:\n" + "\n".join(str(p) for p in shown if p is not None),
        "\nGive `output_file` to save it somewhere else.",
    )


def report(
    paper: Any,
    modules: str | Sequence[Any] = DEFAULT_MODULES,
    output_file: str | os.PathLike[str] | Sequence[str | os.PathLike[str]] | None = None,
    output_format: str | Sequence[str] = "html",
    args: Mapping[str, Mapping[str, Any]] | None = None,
    renderer: str = "pytacheck",
    report_type: str | Sequence[str] | None = None,
    *,
    parallel: bool | int | str | None = None,
) -> ReportOutput | ReportList:
    """Port of ``report()``: run modules on a paper and write a report.

    Parameters
    ----------
    paper:
        A paper, or a paper list (one report per paper).
    modules:
        Modules to run (built-in names or paths), in order.
    output_file:
        Where to save the report. Without it the report is named
        ``<paper_id>_report.<format>`` and written to the temporary folder, and a
        message says where; give a path to keep it.
        For a paper list, one path per paper, or one path whose file name is
        prefixed with each paper ID and ``_`` (``report.html`` gives
        ``<paper_id>_report.html``).
    output_format:
        ``"html"`` (default), ``"qmd"`` or ``"md"``.
    args:
        Extra module arguments by module name, e.g.
        ``{"power": {"seed": 8675309}}``. Every module accepts ``llm``
        (``True`` or ``False``) to override :func:`~metacheck.llm.llm_use` for
        that module only. ``codebook_check`` before ``scale_check`` finds the
        scales for it (see :func:`report_module_run`).
    renderer:
        For HTML: ``"pytacheck"`` (built in, the default) or ``"quarto"``
        (render the ``.qmd`` with an installed Quarto).
    report_type:
        ``"checklist"``, ``"full"``, ``"brief"``, ``"simple"`` or
        ``"simple_brief"`` (see :func:`~metacheck.report.blocks.report_type`,
        whose setting ``None`` uses; ``"checklist"`` unless it was changed).
        ``"checklist"`` sorts every check by its result (to fix, to check,
        decide by hand, for information, fine, not applicable) and lists the
        repository's files; ``"full"`` is an interactive page with a section
        for every module; ``"simple"`` is the same as a static page with no
        script, to send by email; ``"brief"`` lists only what needs
        attention. A static report is always rendered
        by pytacheck (Quarto's HTML carries scripts).

    Returns
    -------
    The module outputs (:class:`ReportOutput`), with the report's path in
    ``save_path``; for a paper list, a :class:`ReportList`. If rendering
    fails, the ``.qmd`` is saved instead, with a warning.
    """
    from metacheck.log import logger
    from metacheck.utils import pb

    fmt = str(output_format if isinstance(output_format, str) else output_format[0]).lower()
    if fmt not in _OUTPUT_FORMATS:
        raise ValueError("The output_format must be either 'html', 'qmd' or 'md'.")
    if renderer not in ("pytacheck", "quarto"):
        raise ValueError("The renderer must be either 'pytacheck' or 'quarto'.")
    rt = _resolve_report_type(report_type, renderer)
    # no file name given: the report goes to the temporary folder, and a message says where
    default_file = output_file is None
    if renderer == "quarto" and _report_is_static(rt):
        raise ValueError(
            f"A '{rt}' report is rendered by pytacheck (renderer='pytacheck'): "
            "Quarto's HTML always carries scripts."
        )
    module_list = [modules] if isinstance(modules, str | os.PathLike) else list(modules)
    module_list = _check_modules(module_list)

    if isinstance(paper, list | tuple) and paper and all(isinstance(p, Paper) for p in paper):
        paper = PaperList(paper)
    if is_paper_list(paper) and len(paper) == 1:
        paper = paper[0]
    elif is_paper_list(paper):
        papers = resolve(list(paper), stacklevel=3)  # F6: one report file per paper
        bar = pb(len(papers), ":what [:bar] :current/:total :elapsedfull")
        bar.tick(0, tokens={"what": "Creating reports"})
        if output_file is None:
            files: list[Any] = [os.path.join(tempfile.gettempdir(), f"_report.{fmt}")]
        elif isinstance(output_file, str | os.PathLike):
            files = [output_file]
        else:
            files = list(output_file)
        if len(files) != len(papers):
            first = os.fspath(files[0])
            base = os.path.basename(first)
            folder = os.path.dirname(first) or "."
            # "<id>_report.html" from the default "_report.html"; a given name
            # gets a separator (metacheck pasted "<id>report.html"; U130)
            sep = "" if base[:1] in ("_", "-", ".") else "_"
            files = [os.path.join(folder, f"{p.paper_id}{sep}{base}") for p in papers]
        from metacheck import http

        out = ReportList()
        use_paper_pool = (
            len(papers) > 1
            and parallel is not False
            and not (fmt == "html" and renderer == "quarto")
            and not mutation_check_enabled()
        )
        with http._request_session():
            _prefetch_pubpeer(PaperList(papers), module_list, args or {})
            if use_paper_pool:
                max_w = min(4, len(papers))

                def _run_one_paper(pair: tuple[Paper, str]) -> ReportOutput | None:
                    p_i, of_i = pair
                    try:
                        return report(
                            p_i, module_list, of_i, fmt, args, renderer, rt, parallel=parallel
                        )  # type: ignore[return-value]
                    except Exception as exc:
                        logger("report", {"paper": p_i.paper_id, "error": str(exc)})
                        warnings.warn(f"Error in {p_i.paper_id}:\n{exc}", stacklevel=2)
                        return None

                pairs = list(zip(papers, files, strict=True))
                results_list: list[ReportOutput | None] = [None] * len(pairs)
                with ThreadPoolExecutor(max_workers=max_w) as pool:
                    futs = {
                        pool.submit(copy_context().run, _run_one_paper, pair): idx
                        for idx, pair in enumerate(pairs)
                    }
                    for fut in as_completed(futs):
                        idx = futs[fut]
                        results_list[idx] = fut.result()
                        bar.tick(tokens={"what": str(papers[idx].paper_id)})
                for p, r in zip(papers, results_list, strict=True):
                    out[str(p.paper_id)] = r
            else:
                for p, of in zip(papers, files, strict=True):
                    try:
                        rep_out: ReportOutput | None = report(
                            p, module_list, of, fmt, args, renderer, rt, parallel=parallel
                        )  # type: ignore[assignment]
                    except Exception as exc:
                        logger("report", {"paper": p.paper_id, "error": str(exc)})
                        warnings.warn(f"Error in {p.paper_id}:\n{exc}", stacklevel=2)
                        rep_out = None
                    bar.tick(tokens={"what": str(p.paper_id)})
                    out[str(p.paper_id)] = rep_out
        if default_file:
            _report_temp_message([r.save_path for r in out.values() if r is not None])
        return out

    if output_file is None:
        if not isinstance(paper, Paper):
            # R fails evaluating the default (paste0(paper$paper_id, ...)) here
            raise TypeError(
                "The paper argument must be a paper object (e.g., created with `read()`)"
            )
        output_file = os.path.join(tempfile.gettempdir(), f"{paper.paper_id}_report.{fmt}")
    if not isinstance(output_file, str | os.PathLike):
        output_file = next(iter(output_file))
    output_file = os.fspath(output_file)

    # check the output_file is writable before running the modules: opened and closed
    # without writing, and removed again if it did not exist (a word written here stayed
    # behind as the report when rendering failed)
    existed = os.path.exists(output_file)
    try:
        with open(output_file, "a", encoding="utf-8"):
            pass
    except OSError as exc:
        raise ValueError("The output_file is not a valid path.") from exc
    if not existed:
        os.remove(output_file)

    if not isinstance(paper, Paper):
        raise TypeError("The paper argument must be a paper object (e.g., created with `read()`)")

    module_output = (
        report_module_run(paper, module_list, args, parallel=parallel)
        if parallel is not None
        else report_module_run(paper, module_list, args)
    )

    if fmt == "qmd":
        _write(report_qmd(module_output, paper, report_type=rt), output_file)
        save_path = output_file
    elif fmt == "md":
        _write(report_markdown(module_output, paper, rt).rstrip("\n"), output_file)
        save_path = output_file
    else:
        try:
            if renderer == "quarto":
                _render_quarto(report_qmd(module_output, paper, report_type=rt), output_file)
            else:
                _write(report_html(module_output, paper, rt), output_file)
            save_path = output_file
        except Exception as exc:
            # save the qmd on render error and return its path
            output_qmd = re.sub(r"\.html$", "", output_file) + ".qmd"
            _write(report_qmd(module_output, paper, report_type=rt), output_qmd)
            logger(
                "quarto render",
                {"paper": paper.paper_id, "quarto": output_qmd, "error": str(exc)},
            )
            warnings.warn(
                f"There was an error rendering your report:\n{exc}"
                f"\n\nSee the following for the quarto file:\n{output_qmd}",
                stacklevel=2,
            )
            save_path = output_qmd

    module_output.save_path = save_path
    if default_file:
        _report_temp_message(save_path)
    return module_output


def report_repository(
    path: str | os.PathLike[str],
    output_file: str | os.PathLike[str] | None = None,
    output_format: str | Sequence[str] = "html",
    modules: Sequence[str] = ("repo_check", "code_check", "data_check", "codebook_check"),
    args: Mapping[str, Mapping[str, Any]] | None = None,
    renderer: str = "pytacheck",
    report_type: str | Sequence[str] | None = None,
    *,
    parallel: bool | int | str | None = None,
) -> ReportOutput | ReportList:
    """Port of ``report_repository()``: a report for a local repository folder.

    The first module is told where the files are (``local_path``,
    ``local_only=True``); the rest reuse its results. The paper is an empty
    stand-in named after the folder. ``report_type`` is as for :func:`report`.
    Without ``output_file`` the report is named after the folder
    (``<folder>_report.<format>``) and written to the temporary folder, with a
    message saying where.
    """
    from metacheck.papers.io import test_paper

    fmt = str(output_format if isinstance(output_format, str) else output_format[0]).lower()
    if not isinstance(path, str | os.PathLike) or _is_na(path):
        raise ValueError("`path` must be a single path to a repository folder")
    if not os.path.isdir(path):
        raise FileNotFoundError(
            f"No folder found at {os.fspath(path)}.\nCheck the path, or download the "
            "repository first with osf_file_download()."
        )
    full_path = Path(path).resolve().as_posix()
    default_file = output_file is None
    if output_file is None:
        output_file = os.path.join(
            tempfile.gettempdir(), f"{os.path.basename(full_path)}_report.{fmt}"
        )
    modules = [modules] if isinstance(modules, str | os.PathLike) else list(modules)
    new_args: dict[str, dict[str, Any]] = {k: dict(v) for k, v in (args or {}).items()}
    first = str(modules[0])
    new_args[first] = {**new_args.get(first, {}), "local_path": full_path, "local_only": True}
    for m in modules[1:]:
        ms = str(m)
        if ms == "scale_check" or ms.endswith("::scale_check"):
            new_args[ms] = {
                **new_args.get(ms, {}),
                "local_path": full_path,
                "local_only": True,
            }

    paper = test_paper()
    import pandas as pd

    info = paper.info.copy()
    info["title"] = pd.Series([os.path.basename(full_path)], dtype="string")
    paper.info = info
    res = report(
        paper=paper,
        modules=modules,
        output_file=output_file,
        output_format=fmt,
        args=new_args,
        renderer=renderer,
        report_type=report_type,
        parallel=parallel,
    )
    if default_file:
        _report_temp_message(getattr(res, "save_path", None))
    return res


class _CallableReportModule(ModuleType):
    """This submodule, callable as :func:`report` (``metacheck.report.report(paper)``)."""

    def __call__(self, *args: Any, **kwargs: Any) -> ReportOutput | ReportList:
        return report(*args, **kwargs)


sys.modules[__name__].__class__ = _CallableReportModule
