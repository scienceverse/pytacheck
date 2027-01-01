"""What the rules of the power check read in a text, against R metacheck.

``fixtures/rules.json`` has every text of R's own tests of the check, with the values that R
reads in it (written by ``make_rules.R``).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from metacheck._values import as_str
from metacheck.modules import _power_report, _power_rules, _power_text

CASES: list[dict[str, Any]] = json.loads(
    (Path(__file__).parent / "fixtures" / "rules.json").read_text(encoding="utf-8")
)


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["text"][:40])
def test_the_rules_read_what_r_reads(case: dict[str, Any]) -> None:
    text = case["text"]
    assert _power_text.points(text, None) == case["points"]
    assert _power_rules.rule_type(text) == case["type"]
    assert _power_report.none_stated(text) == case["none_stated"]
    assert len(_power_rules.split_analyses(text)) == case["parts"]
    assert _power_text.plain(text) == case.get("plain", text)
    assert _power_text.number_words(text) == case.get("words", text)
    table = _power_rules.rules_table(pd.DataFrame({"text": [text]}))
    got = {c: [as_str(v) for v in table[c]] for c in case["table"]}
    assert got == case["table"]
