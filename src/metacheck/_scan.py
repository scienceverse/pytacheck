"""Multi-pattern literal scanner backed by optional C Aho-Corasick (:mod:`metacheck._scan_c`).

Falls back transparently to pure Python when the C extension is not built or when
``METACHECK_SCANNER=pure-python`` is set. Every C path is a lossless prefilter or
exact byte-identical literal match.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from metacheck._env import env_get

__all__ = ["MultiScanner", "c_scanner_enabled", "scanner_mode"]

try:
    import metacheck._scan_c as _C  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - pure-Python wheel
    _C = None


def scanner_mode() -> str:
    """Active multi-pattern scanner backend: ``"c"`` or ``"python"``."""
    if _C is None:
        return "python"
    mode = (env_get("SCANNER") or "").strip().lower()
    if mode in ("pure-python", "python", "off", "0", "false"):
        return "python"
    return "c"


def c_scanner_enabled() -> bool:
    """Whether the native C Aho-Corasick scanner is active."""
    return scanner_mode() == "c"


class MultiScanner:
    """Compiled multi-pattern literal matcher (C Aho-Corasick with pure-Python fallback).

    With *ignore_case=True*, ASCII letters A-Z are folded inside the C DFA goto
    table with zero string allocations; non-ASCII patterns work byte-for-byte
    against UTF-8 (callers needing Unicode case-folding pass pre-folded text
    with ``ignore_case=False``).
    """

    __slots__ = ("_cap", "_groups", "_ignore_case", "_n_groups", "_patterns")

    def __init__(
        self,
        patterns: Sequence[str],
        *,
        ignore_case: bool = False,
        groups: Sequence[int] | None = None,
    ) -> None:
        pats = [p.lower() if ignore_case else p for p in patterns]
        self._patterns: tuple[str, ...] = tuple(pats)
        self._ignore_case = ignore_case
        self._groups: tuple[int, ...] | None = None if groups is None else tuple(groups)
        self._n_groups = (max(groups) + 1) if groups else len(pats)
        self._cap: Any = (
            _C.build(pats, ignore_case=ignore_case, groups=groups)
            if (_C is not None and pats)
            else None
        )

    def find_any(self, texts: Sequence[str | None], *, use_groups: bool = False) -> list[int]:
        """Return sorted unique pattern (or group) IDs occurring anywhere in *texts*."""
        if not self._patterns or not texts:
            return []
        if self._cap is not None and c_scanner_enabled() and _C is not None:
            return list(_C.find_any(self._cap, texts, use_groups))
        joined = "\n".join(t for t in texts if isinstance(t, str))
        if not joined:
            return []
        if self._ignore_case:
            joined = joined.lower()
        found: set[int] = set()
        groups = self._groups if use_groups else None
        for i, p in enumerate(self._patterns):
            if p and p in joined:
                found.add(groups[i] if groups is not None else i)
        return sorted(found)

    def row_hits(self, texts: Sequence[str | None], rows: Sequence[int] | None = None) -> list[int]:
        """Return row indices (from *rows*, or all rows) matching at least one pattern."""
        if not self._patterns or not texts:
            return []
        if self._cap is not None and c_scanner_enabled() and _C is not None:
            return list(_C.row_hits(self._cap, texts, rows))
        indices = range(len(texts)) if rows is None else rows
        out: list[int] = []
        pats = self._patterns
        ic = self._ignore_case
        for idx in indices:
            s = texts[idx]
            if not isinstance(s, str) or not s:
                continue
            hay = s.lower() if ic else s
            for p in pats:
                if p and p in hay:
                    out.append(idx)
                    break
        return out
