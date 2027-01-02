"""Fast searches of the same sentences for many patterns."""

from __future__ import annotations

from bisect import bisect_right
from functools import lru_cache
from typing import Any

import numpy as np
from numpy.typing import NDArray

from metacheck._r.regex import detector, fold, required_literals
from metacheck.core.doc import bits

__all__ = ["Flags", "Sentences"]

#: a true or false value for each sentence
Flags = NDArray[np.bool_]


@lru_cache(maxsize=512)
def _scanner(words: tuple[str, ...]) -> Any:
    from metacheck._scan import MultiScanner

    return MultiScanner(words, ignore_case=False)


def _rows(mask: int, n: int) -> NDArray[np.intp]:
    return np.fromiter((i for i in bits(mask) if i < n), dtype=np.intp)


class Sentences:
    """Sentences to search with PCRE patterns (``grepl(pattern, x, perl = TRUE)``).

    Most sentences do not hold the words that a pattern needs, and finding those words is much
    faster than the pattern, so a pattern is only tried on the sentences that have them.
    """

    __slots__ = ("_blob", "_folded", "_rows_with", "_starts", "texts")

    def __init__(self, texts: list[str]) -> None:
        self.texts = texts
        self._folded: list[str] | None = None
        self._blob: str | None = None
        self._starts: list[int] = []
        self._rows_with: dict[str, int] = {}

    def _fold(self) -> list[str]:
        """The sentences without differences in case."""
        if self._folded is None:
            self._folded = [s.casefold() if s.isascii() else fold(s) for s in self.texts]
        return self._folded

    def _with_literal(self, piece: str) -> int:
        """The sentences that hold a piece of text, as a bit mask."""
        hit = self._rows_with.get(piece)
        if hit is not None:
            return hit
        if self._blob is None:
            pos = 0
            for s in self._fold():
                self._starts.append(pos)
                pos += len(s) + 1
            self._blob = "\0".join(self._fold())
        out = 0
        pos = self._blob.find(piece)
        while pos != -1:
            row = bisect_right(self._starts, pos) - 1
            out |= 1 << row
            if row + 1 >= len(self._starts):
                break
            pos = self._blob.find(piece, self._starts[row + 1])
        self._rows_with[piece] = out
        return out

    def _candidates(
        self, pattern: str, ignore_case: bool, needs: tuple[str, ...] | None
    ) -> int | None:
        """The sentences that can match, as a bit mask; ``None`` when that is not known."""
        from metacheck._scan import c_scanner_enabled

        scan = c_scanner_enabled()
        if needs and scan:
            return sum(1 << int(r) for r in set(_scanner(needs).row_hits(self.texts)))
        clauses = required_literals(pattern, True, ignore_case)
        if not clauses:
            return None
        out: int = (1 << len(self.texts)) - 1
        for clause in clauses:
            if scan and len(clause) >= 3:
                rows = sum(1 << r for r in set(_scanner(clause).row_hits(self._fold())))
            else:
                rows = 0
                for piece in clause:
                    rows |= self._with_literal(piece)
            out &= rows
            if not out:
                break
        return out

    def has(
        self,
        pattern: str,
        ignore_case: bool = True,
        among: Flags | None = None,
        needs: tuple[str, ...] | None = None,
    ) -> Flags:
        """Which sentences have *pattern*.

        *among* limits the search to some of the sentences. *needs* are words, matched with case, one
        of which is in every match: for a pattern from which they cannot be read.
        """
        # always made, so that the record of the patterns is complete
        det = detector(pattern, ignore_case, True, False)
        out = np.zeros(len(self.texts), dtype=bool)
        rows = np.arange(len(self.texts)) if among is None else np.flatnonzero(among)
        # looking for the words takes longer than trying a few sentences
        if rows.size > 64 or among is None:
            mask = self._candidates(pattern, ignore_case, needs)
            if mask is not None:
                rows = np.intersect1d(rows, _rows(mask, len(self.texts)), assume_unique=True)
        texts = self.texts
        if det.folds and rows.size:
            folded = self._fold()
            out[[i for i in rows.tolist() if det(texts[i], folded[i])]] = True
        else:
            out[[i for i in rows.tolist() if det(texts[i])]] = True
        return out

    def has_each(self, pattern: str, ignore_case: bool = True) -> Flags:
        """As :meth:`has`, for texts that are often repeated, such as headings."""
        det = detector(pattern, ignore_case, True, False)
        known: dict[str, bool] = {}
        for s in self.texts:
            if s not in known:
                known[s] = bool(det(s))
        return np.array([known[s] for s in self.texts], dtype=bool)
