"""Fixtures for the ports of metacheck 0.4.4.40 to 0.5.2.26 (lane L7, text)."""

from __future__ import annotations

from pathlib import Path

import metacheck as pc

# A paper read from a JATS file with one table (a p column, a cell with a p-value written
# out) and its notes, and one figure caption: the XML of helper.R's jats_736() (metacheck
# #736). The parity cases read the same file.
JATS_736 = Path(__file__).parent / "fixtures" / "jats_736.xml"


def jats_736() -> pc.Paper:
    return pc.read(str(JATS_736))
