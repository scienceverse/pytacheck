"""Inquisit scripts (``metacheck.datacheck.iqx``), port of metacheck's ``test-iqx.R``.

What a script adds to a document is tested in ``test_behaverse.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from metacheck import read_iqx

DATA = Path(__file__).parent / "data"


def script(tmp_path: Path, *lines: str, encoding: str = "utf-8") -> Path:
    path = tmp_path / "gen.iqx"
    path.write_bytes("\r\n".join(lines).encode(encoding))
    return path


def test_title_description_items_and_data_file() -> None:
    assert read_iqx(DATA / "wordpairs.iqx") == {
        "title": "Word Pair Task",
        "description": "Learn pairs of words, then recall the second word of each pair. "
        "Written for a course on memory.",
        "items": ["ocean", "garden", "Which word went with this one?"],
        "data_file": "wordpairs_raw.iqdat",
        "stem": "wordpairs",
    }


def test_the_leading_comment_gives_the_title() -> None:
    out = read_iqx(DATA / "flowers.iqx")
    assert out["title"] == "Flowers and Insects"
    assert out["description"] == "Flowers and Insects A short test of implicit attitudes."
    assert out["data_file"] is None


def test_only_items_are_wording(tmp_path: Path) -> None:
    out = read_iqx(
        script(
            tmp_path,
            "<item statements>",
            '/ 1 = "Niffites are direct"',
            "</item>",
            "<text ref>",
            '/ items = "statements"',
            "</text>",
            encoding="utf-16",
        )
    )
    assert out["items"] == ["Niffites are direct"]
    assert out["title"] is None
    assert out["description"] is None


def test_escaped_quotes_and_folders() -> None:
    out = read_iqx(DATA / "escapes.iqx")
    assert out["title"] == "Press the right key"
    assert out["items"] == ['Press "E" for words and "I" for pictures.', "house"]
    assert out["data_file"] == "keys.iqdat"


def test_user_manual_and_summary_data() -> None:
    out = read_iqx(DATA / "manual.iqx")
    assert out["title"] == "Go/No-Go Task"
    assert out["description"] == ("Go/No-Go Task Press the space bar for green circles only.")
    assert out["data_file"] == "gonogo_raw.iqdat"


def test_files_that_cannot_be_read(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        read_iqx(tmp_path / "no_such.iqx")
    with pytest.raises(ValueError, match="no text"):
        read_iqx(script(tmp_path))


def test_many_items_that_never_close(tmp_path: Path) -> None:
    out = read_iqx(script(tmp_path, *["<item a", '/ 1 = "'] * 20_000))
    assert out["items"] == []
