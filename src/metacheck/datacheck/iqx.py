"""Inquisit experiment scripts, ``.iqx`` (port of ``R/iqx.R``).

An ``.iqx`` file defines a task: its stimuli, instructions, trials and blocks. The ``.iqdat``
file beside it holds the responses. :func:`read_iqx` takes the description and the wording of
the items from the script; it does not interpret the trials, blocks or expressions.
"""

from __future__ import annotations

import math
import ntpath
import os
import re
from collections.abc import Iterator
from typing import Any

from metacheck._r import trimws

__all__ = ["read_iqx"]

_TITLE = re.compile(r"\s*title\s*:(.*)", re.IGNORECASE)
_ELEMENT = re.compile(r"\s*<[a-z]", re.IGNORECASE)
_MANUAL_TAG = re.compile(r"</?usermanual\b[^<>]*>", re.IGNORECASE)
_RULE = re.compile(r"[*_=-]+")
_DATA_FILE = re.compile(r'/\s*file\s*=\s*"([^"\n]+\.iqdat)"', re.IGNORECASE)
#: a quoted value; ``~`` is Inquisit's escape character, so ``~"`` does not end the text
_VALUE = re.compile(r'=\s*"((?:~.|[^"~])*)"', re.DOTALL)
_TEMPLATE = re.compile(r"<%[^>]*%>")


def read_iqx(path: str | os.PathLike[str]) -> dict[str, Any]:
    """The description and item wording of an Inquisit script (port of ``read_iqx()``).

    Returns a dict:

    * ``title``: the script's ``title:`` line, else the first line of its leading comment;
    * ``description``: the leading comment (its first eight lines, without the decoration);
    * ``items``: the texts of the ``<item>`` elements, each once;
    * ``data_file``: the ``.iqdat`` file that the ``<data>`` element names;
    * ``stem``: the script's file name without its extension, with which the names of its data
      files start.

    The leading comment is the text above the first element, else that of a ``<usermanual>``
    element at the top of the script. What the script does not say is ``None``. Raises
    ``FileNotFoundError`` for a missing file and ``ValueError`` for one without text.
    """
    from metacheck.datacheck.files import text_peek

    file = os.fspath(path)
    if not os.path.exists(file):
        raise FileNotFoundError(f"File not found: {file}")
    lines = text_peek(file, math.inf)
    if not any(lines):
        raise ValueError(f"{os.path.basename(file)!r} has no text that can be read.")

    titles = (trimws(m[1]) for m in map(_TITLE.match, lines) if m)
    title = next((t for t in titles if t), None)
    comment = _leading_comment(lines)
    text = "\n".join(lines)
    data = _DATA_FILE.search("\n".join(_elements(text, "data")))
    return {
        "title": title or (comment[0] if comment else None),
        "description": " ".join(comment[:8]) or None,
        "items": _items(text),
        "data_file": ntpath.basename(data[1]) if data else None,
        "stem": os.path.splitext(os.path.basename(file))[0],
    }


def _leading_comment(lines: list[str]) -> list[str]:
    """The lines of prose above the first element, without rules and borders of asterisks.

    Nothing for a script without an element, whose comment cannot be told from its code."""
    out: list[str] = []
    for line in lines:
        if _MANUAL_TAG.search(line):
            if out:
                return out
            line = _MANUAL_TAG.sub("", line)
        if _ELEMENT.match(line):
            return out
        prose = trimws(line)
        if not _RULE.fullmatch(prose):
            prose = trimws(prose.strip("*"))
            if prose and not _TITLE.match(prose):
                out.append(prose)
    return []


def _elements(text: str, name: str) -> Iterator[str]:
    """What stands in each ``<name ...> ... </name>`` of a script."""
    inside = False
    pieces = re.split(rf"(<{name}\b[^<>]*>|</{name}\s*>)", text, flags=re.IGNORECASE)
    for body, tag in zip(pieces[::2], [*pieces[1::2], ""], strict=True):
        if inside and tag.startswith("</"):
            yield body
        inside = bool(tag) and not tag.startswith("</")


def _items(text: str) -> list[str]:
    """The wording in the ``<item>`` elements, without empty values and lone ``<% ... %>`` tokens."""
    values = (
        trimws(v.replace('~"', '"')) for e in _elements(text, "item") for v in _VALUE.findall(e)
    )
    return list(dict.fromkeys(v for v in values if v and not _TEMPLATE.fullmatch(v)))
