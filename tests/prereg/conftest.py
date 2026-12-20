"""Shared fixtures for ``tests/prereg/``."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from metacheck import utils
from metacheck.prereg.readers import _prereg_session_clear
from metacheck.report import ReportTable


def report_text(mo: Any) -> str:
    """Flatten every text block and ReportTable cell in *mo.report* (like R's ``unlist``)."""
    parts: list[str] = []
    blocks = mo.report if isinstance(mo.report, list) else [mo.report]
    for b in blocks:
        if isinstance(b, ReportTable):
            for col in b.data.columns:
                parts.extend(str(v) for v in b.data[col].tolist())
        else:
            parts.append(str(b))
    return "\n".join(parts)


@pytest.fixture(autouse=True)
def _prereg_test_options() -> Iterator[None]:
    """Turn off online snapshots by default (snapshot tests turn them on with a temp folder)."""
    _prereg_session_clear()
    with utils.local_options(
        {
            "metacheck.snapshot.url": False,
            "metacheck.snapshot.dir": None,
            "metacheck.prereg.wait": 0,
        }
    ):
        yield
    _prereg_session_clear()
