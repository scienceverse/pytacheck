"""Tight integration with bibr, the ScienceVerse extraction pipeline.

bibr turns PDF/DOCX/HTML/ePub papers into bibr export schema 12.x/13.x, the
schemas pytacheck reads natively. With ``pip install "metacheck[bibr]"`` it runs
in-process: extraction results are read straight into native 12.x/13.x
:class:`~metacheck.papers.Paper` objects (see :func:`metacheck.papers.from_bibr`
and :mod:`metacheck.io.bibr12`), exactly as the same export read from JSON,
without writing a file. ``paper_write()`` saves such a paper as a 12.0 or 13.0 file.

Without the extra, :func:`chew` raises an error explaining how to install
it; a remote bibr server can still be used through ``convert_bibr()``.
"""

from __future__ import annotations

import atexit
import contextlib
import functools
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from os import PathLike
from pathlib import Path
from typing import Any

from metacheck.papers.io import from_bibr
from metacheck.papers.model import Paper, PaperList

__all__ = [
    "BibrNotInstalledError",
    "CallbackProgress",
    "CliBibrProgress",
    "bibr_available",
    "bibr_version",
    "chew",
    "close_chewer",
    "open_chewer",
    "warm_chewer",
]

#: Ordered bibr local-pipeline stage names (matches ``bibr.pipeline.progress.STAGES``).
BIBR_STAGES: tuple[str, ...] = (
    "validate",
    "docx",
    "jats",
    "html",
    "layout",
    "ocr",
    "parse",
    "extract",
    "enrich",
    "export",
)

_STAGE_LABELS: dict[str, str] = {
    "validate": "Checking file",
    "docx": "Reading DOCX",
    "jats": "Reading JATS XML",
    "html": "Reading HTML/ePub",
    "layout": "Analyzing layout",
    "ocr": "Reading text (OCR)",
    "parse": "Structuring content",
    "extract": "Extracting metadata",
    "enrich": "Looking up references",
    "export": "Writing output",
}


class CallbackProgress:
    """Adapt bibr's ``ProgressTracker`` protocol into ``(fraction, text)`` callbacks.

    Compatible with :class:`metacheck.app.progress.Steps` and any ``(fraction, text)``
    callback. Interpolates stage progress and per-region OCR counts smoothly across
    ``[0.0, 1.0]`` without requiring ``bibr`` to be imported.
    """

    def __init__(
        self,
        callback: Callable[[float, str], None],
        *,
        stages: Sequence[str] | None = None,
        prefix: str = "Extracting with bibr: ",
    ) -> None:
        self._cb = callback
        self._stages = tuple(stages) if stages is not None else BIBR_STAGES
        self._index = {s: i for i, s in enumerate(self._stages)}
        self._total = max(1, len(self._stages))
        self._prefix = prefix
        self._current_idx = 0
        self._current_label = ""
        self._ocr_total = 0
        self._ocr_done = 0

    def _emit(self, fraction: float, text: str) -> None:
        clamped = min(max(fraction, 0.0), 1.0)
        self._cb(clamped, f"{self._prefix}{text}")

    def stage_start(self, name: str, detail: str = "") -> None:
        idx = self._index.get(name)
        if idx is None:
            idx = self._current_idx
        else:
            self._current_idx = idx
        label = _STAGE_LABELS.get(name, name.replace("_", " ").title())
        self._current_label = label
        suffix = f" — {detail}" if detail else ""
        # Start fraction slightly above 0 on stage 1+ so callers see real progress
        frac = (idx + 0.1) / self._total
        self._emit(frac, f"{label}{suffix} ({idx + 1}/{self._total})")

    def stage_end(self, name: str) -> None:
        idx = self._index.get(name, self._current_idx)
        label = _STAGE_LABELS.get(name, name.replace("_", " ").title())
        frac = (idx + 1) / self._total
        self._emit(frac, f"{label} ({idx + 1}/{self._total})")

    def ocr_start(self, total_regions: int) -> None:
        self._ocr_total = max(0, int(total_regions))
        self._ocr_done = 0
        if self._ocr_total > 0:
            idx = self._index.get("ocr", self._current_idx)
            self._current_idx = idx
            label = _STAGE_LABELS["ocr"]
            self._current_label = label
            self._emit(idx / self._total, f"{label} (0/{self._ocr_total} regions)")

    def ocr_region_done(self) -> None:
        if self._ocr_total <= 0:
            return
        self._ocr_done = min(self._ocr_done + 1, self._ocr_total)
        idx = self._index.get("ocr", self._current_idx)
        frac = (idx + self._ocr_done / self._ocr_total) / self._total
        label = self._current_label or _STAGE_LABELS["ocr"]
        self._emit(frac, f"{label} ({self._ocr_done}/{self._ocr_total} regions)")

    def ocr_end(self) -> None:
        if self._ocr_total > 0:
            idx = self._index.get("ocr", self._current_idx)
            frac = (idx + 1) / self._total
            label = self._current_label or _STAGE_LABELS["ocr"]
            self._emit(frac, f"{label} ({self._ocr_total}/{self._ocr_total} regions)")
        self._ocr_total = 0
        self._ocr_done = 0


class CliBibrProgress:
    """Live terminal ``ProgressTracker`` for local bibr runs via :func:`metacheck.utils.pb`."""

    def __init__(self, *, stages: Sequence[str] | None = None) -> None:
        self._stages = tuple(stages) if stages is not None else BIBR_STAGES
        self._index = {s: i for i, s in enumerate(self._stages)}
        self._total = max(1, len(self._stages))
        self._bar: Any = None
        self._ocr_bar: Any = None
        self._done = 0

    def _ensure_bar(self) -> Any:
        if self._bar is None:
            from metacheck.utils import pb

            self._bar = pb(self._total, "bibr: :what [:bar] :current/:total :elapsedfull")
        return self._bar

    def stage_start(self, name: str, detail: str = "") -> None:
        bar = self._ensure_bar()
        label = _STAGE_LABELS.get(name, name.replace("_", " ").title())
        what = f"{label} ({detail})" if detail else label
        bar.tick(0, tokens={"what": what})

    def stage_end(self, name: str) -> None:
        if self._bar is None:
            return
        idx = self._index.get(name)
        target = (idx + 1) if idx is not None else (self._done + 1)
        delta = max(0, min(target, self._total) - self._done)
        self._done += delta
        label = _STAGE_LABELS.get(name, name.replace("_", " ").title())
        if delta > 0:
            self._bar.tick(delta, tokens={"what": label})

    def ocr_start(self, total_regions: int) -> None:
        if total_regions <= 0:
            return
        from metacheck.utils import pb

        self._ocr_bar = pb(int(total_regions), "OCR [:bar] :current/:total regions")
        self._ocr_bar.tick(0)

    def ocr_region_done(self) -> None:
        if self._ocr_bar is not None:
            self._ocr_bar.tick(1)

    def ocr_end(self) -> None:
        self._ocr_bar = None


INSTALL_HINT = (
    'Install the bibr extra to extract papers from documents: pip install "metacheck[bibr]"'
)

# Options passed to Chewer.chew() per call rather than Chewer(...) on construction.
_CALL_OPTIONS = frozenset({"paper_id", "pdf", "pair_pdf", "batch_size", "progress"})

_CHEWER_LOCK = threading.Lock()
_WARM_DEPTH = 0
_WARM_BASE_OPTIONS: dict[str, Any] = {}
_WARM_CHEWER: Any = None
_WARM_MODULE: Any = None
_WARM_KEY: tuple[tuple[str, Any], ...] | None = None


class BibrNotInstalledError(ImportError):
    """bibr is needed but not installed."""


@functools.cache
def bibr_available() -> bool:
    """Whether bibr can be imported."""
    try:
        import bibr  # noqa: F401
    except ImportError:
        return False
    return True


def bibr_version() -> str | None:
    """The installed bibr version, or ``None``."""
    if not bibr_available():
        return None
    from importlib.metadata import version

    return version("bibr")


def _import_bibr() -> Any:
    try:
        import bibr
    except ImportError as exc:
        raise BibrNotInstalledError(INSTALL_HINT) from exc
    return bibr


def _option_key(opts: Mapping[str, Any]) -> tuple[tuple[str, Any], ...] | None:
    """Hashable cache key for pipeline options, or ``None`` if any value is unhashable."""
    items = tuple(sorted(opts.items()))
    try:
        hash(items)
    except TypeError:
        return None
    return items


def open_chewer(**options: Any) -> None:
    """Enable a process-wide warm :class:`bibr.Chewer` (lazy until first :func:`chew`).

    Calls nest: each :func:`open_chewer` must be paired with :func:`close_chewer`.
    Used by long-lived servers (e.g. the FastAPI lifespan) so local extraction
    models stay warm across requests instead of reloading on every call.
    """
    global _WARM_DEPTH, _WARM_BASE_OPTIONS
    with _CHEWER_LOCK:
        if _WARM_DEPTH == 0:
            _WARM_BASE_OPTIONS = dict(options)
        _WARM_DEPTH += 1


def close_chewer(*, force: bool = False) -> None:
    """Release the warm :class:`bibr.Chewer` when the last :func:`open_chewer` ends."""
    global _WARM_DEPTH, _WARM_BASE_OPTIONS, _WARM_CHEWER, _WARM_MODULE, _WARM_KEY
    chewer = None
    with _CHEWER_LOCK:
        if force:
            _WARM_DEPTH = 0
        elif _WARM_DEPTH > 0:
            _WARM_DEPTH -= 1
        if _WARM_DEPTH == 0:
            chewer = _WARM_CHEWER
            _WARM_CHEWER = None
            _WARM_MODULE = None
            _WARM_KEY = None
            _WARM_BASE_OPTIONS = {}
    if chewer is not None:
        close = getattr(chewer, "close", None)
        if callable(close):
            close()


atexit.register(close_chewer, force=True)


@contextlib.contextmanager
def warm_chewer(**options: Any) -> Iterator[None]:
    """Keep a warm :class:`bibr.Chewer` alive for all matching :func:`chew` calls in scope."""
    open_chewer(**options)
    try:
        yield
    finally:
        close_chewer()


def _get_warm_chewer(bibr_mod: Any, pipeline_opts: Mapping[str, Any]) -> Any:
    """Return the active warm ``Chewer`` if enabled and matching *pipeline_opts*."""
    global _WARM_CHEWER, _WARM_MODULE, _WARM_KEY
    with _CHEWER_LOCK:
        if _WARM_DEPTH <= 0 or not hasattr(bibr_mod, "Chewer"):
            return None
        key = _option_key(pipeline_opts)
        if key is None:
            return None
        if _WARM_CHEWER is not None and _WARM_MODULE is bibr_mod and key == _WARM_KEY:
            return _WARM_CHEWER
        base_key = _option_key(_WARM_BASE_OPTIONS)
        if _WARM_CHEWER is None and key == base_key:
            _WARM_CHEWER = bibr_mod.Chewer(**dict(pipeline_opts))
            _WARM_MODULE = bibr_mod
            _WARM_KEY = key
            return _WARM_CHEWER
        return None


def _invoke_bibr(
    target: Any,
    *,
    progress: Any = None,
    chewer: Any = None,
    options: Mapping[str, Any],
) -> Any:
    """Call bibr via an explicit/warm ``Chewer``, one-shot ``Chewer`` (for progress), or ``chew``."""
    call_opts: dict[str, Any] = {k: v for k, v in options.items() if k in _CALL_OPTIONS}
    pipeline_opts: dict[str, Any] = {k: v for k, v in options.items() if k not in _CALL_OPTIONS}
    if progress is not None:
        call_opts["progress"] = progress
    if chewer is not None:
        return chewer.chew(target, **call_opts)
    bibr = _import_bibr()
    warm = _get_warm_chewer(bibr, pipeline_opts)
    if warm is not None:
        return warm.chew(target, **call_opts)
    if "progress" in call_opts and hasattr(bibr, "Chewer"):
        with bibr.Chewer(**pipeline_opts) as session:
            return session.chew(target, **call_opts)
    return bibr.chew(target, **{**pipeline_opts, **call_opts})


class ExtractionError(RuntimeError):
    """bibr could not read a file of a batch. *error_code* is bibr's word for why, as on the
    exception it raises for a file on its own."""

    def __init__(self, message: str, error_code: str | None = None) -> None:
        super().__init__(message)
        self.error_code = error_code


def _result_to_paper(
    item: Any,
    fallback_path: str | PathLike[str] | None,
    include_images: bool,
) -> Paper:
    """Convert one bibr ``Result`` into a native 12.x :class:`Paper`."""
    if not getattr(item, "ok", True) or not hasattr(item, "data"):
        src = getattr(item, "path", fallback_path) or ""
        err = getattr(item, "error", item)
        raise ExtractionError(
            f"bibr failed to extract {src}: {err}", getattr(item, "error_code", None)
        )
    paper = from_bibr(item.data, include_images=include_images)
    if paper.paper_id is None:
        src = getattr(item, "path", None) or fallback_path
        if src:
            paper.paper_id = Path(str(src)).stem
    return paper


def _chew_batch(
    paths: Sequence[str | PathLike[str]],
    *,
    include_images: bool = False,
    progress: Any = None,
    chewer: Any = None,
    **options: Any,
) -> list[tuple[Path, Paper | Exception]]:
    """Extract *paths* in one bibr batch call, returning order-aligned ``(path, paper | error)``."""
    opts = dict(options)
    if include_images:
        opts.setdefault("figure_images", True)
    path_list = [Path(p) for p in paths]
    raw = _invoke_bibr([str(p) for p in path_list], progress=progress, chewer=chewer, options=opts)
    items = raw if isinstance(raw, list) else [raw]
    out: list[tuple[Path, Paper | Exception]] = []
    for src, item in zip(path_list, items, strict=True):
        try:
            out.append((src, _result_to_paper(item, src, include_images)))
        except Exception as exc:
            out.append((src, exc))
    return out


def chew(
    path: str | PathLike[str] | Sequence[str | PathLike[str]],
    include_images: bool = False,
    *,
    progress: Any = None,
    chewer: Any = None,
    **options: Any,
) -> Paper | PaperList:
    """Extract paper(s) with bibr and return pytacheck paper objects.

    The papers are native bibr 12.x papers (their ``info`` table says
    ``schema_version`` 12.x), as :func:`metacheck.read` returns for bibr's
    JSON export. An export in any other schema version raises metacheck's
    error. ``options`` are passed to ``bibr.chew()`` / ``bibr.Chewer`` (e.g.
    ``refs="llm"``, ``pages="1-10"``, ``ocr=...``). ``progress`` forwards a
    ``bibr.pipeline.progress.ProgressTracker`` when using a ``Chewer``, and
    ``chewer`` allows reusing an explicit ``bibr.Chewer`` instance. Figure
    images are requested from bibr only when *include_images* is true. Failed
    files in a batch are skipped and logged.
    """
    opts = dict(options)
    if include_images:
        opts.setdefault("figure_images", True)
    single_path: str | PathLike[str] | None
    batch_paths: list[str | PathLike[str]] | None
    if isinstance(path, str | PathLike):
        single_path = path
        batch_paths = None
        target: Any = str(path)
    else:
        single_path = None
        batch_paths = list(path)
        target = [str(p) for p in batch_paths]
    result = _invoke_bibr(target, progress=progress, chewer=chewer, options=opts)
    if isinstance(result, list):
        from metacheck.log import logger

        papers: list[Paper] = []
        for idx, item in enumerate(result):
            fallback = (
                batch_paths[idx] if batch_paths is not None and idx < len(batch_paths) else None
            )
            if getattr(item, "ok", True) and hasattr(item, "data"):
                papers.append(_result_to_paper(item, fallback, include_images))
            else:
                logger(
                    "chew",
                    {
                        "file": str(getattr(item, "path", fallback or "")),
                        "error": str(getattr(item, "error", item)),
                    },
                )
        return PaperList(papers)
    return _result_to_paper(result, single_path, include_images)
