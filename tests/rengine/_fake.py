"""What the stand-in Rscript of conftest.py says, for the tests that check it."""

from __future__ import annotations

#: the commit the stand-in names (``metacheck_commit``)
FAKE_COMMIT = "c0ffee" * 6 + "abcd"
#: what the stand-in's secret file holds; no message may ever show it
SECRET = "TOP-SECRET-7f3a"
