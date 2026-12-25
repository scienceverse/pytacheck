"""Python side of ``parity/cases/sync_06124_behaverse.yaml`` (twin of ``bh_helpers.R``)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from metacheck.datacheck import behaverse
from metacheck.datacheck.behaverse_validate import behaverse_validate

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "tests" / "behaverse" / "data"

#: the times of a Response row that metacheck leaves in the milliseconds of the file (Inquisit,
#: jsPsych, E-Prime) and pytacheck converts to seconds: compared by cases of their own
TIMES = {"response_time", "stimulus_onset"}


def bh_path(name: str) -> Path:
    """A file in ``data/``, or one of another folder by its path in the repository."""
    return ROOT / name if "/" in name else DATA / name


def bh_no_times(doc: dict[str, Any]) -> dict[str, Any]:
    rows = [{k: v for k, v in r.items() if k not in TIMES} for r in doc["Response"]]
    return doc | {"Response": rows}


def bh_docs(
    name: str, study_name: str = "unknown", times: bool = False
) -> dict[str, dict[str, Any]]:
    docs = behaverse.convert_behaverse(bh_path(name), study_name)
    return docs if times else {key: bh_no_times(doc) for key, doc in docs.items()}


def bh_report(text: str) -> list[str]:
    """What ``print()`` shows of the check of a document."""
    return repr(behaverse_validate(json.loads(text))).splitlines()


def bh_eprime(name: str) -> dict[str, Any]:
    """What metacheck's reader of E-Prime files returns, which has no levels."""
    parsed = behaverse._bh_parse_eprime(bh_path(name))
    return {"header": parsed["header"], "trials": parsed["trials"]}
