"""Helpers for the long patterns of the text modules."""

from __future__ import annotations

import functools
import re
from typing import Any

from metacheck._r.regex import compile_r

__all__ = ["fill", "has", "rx"]


@functools.cache
def rx(pattern: str, ignore_case: bool = True) -> Any:
    """A compiled PCRE pattern, which ignores case by default."""
    return compile_r(pattern, ignore_case=ignore_case, perl=True)


def has(pattern: str, text: str) -> bool:
    """Whether *pattern* is in *text*, in any case."""
    return rx(pattern).search(text) is not None


def fill(pattern: str, **parts: str) -> str:
    """Put the named *parts* in the places of a pattern that are written as ``<name>``."""
    return re.sub(r"<([a-z_0-9]+)>", lambda m: parts.get(m.group(1), m.group()), pattern)
