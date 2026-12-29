"""Negative-control tests for parity/accuracy/expected.yaml gating.

Verifies that severe synthetic regressions in ``all_urls`` and ``all_p_values``
are NOT silently masked by overly broad wildcards in ``expected.yaml``.
"""

from __future__ import annotations

import copy

from parity import accuracy as acc


def _unexplained_for(
    module: str,
    short_input: str,
    mutate_py,
) -> list[acc.Difference]:
    expected = acc.load_expected()
    golden = acc.read_golden(module)
    assert golden is not None
    out = next(
        o for o in acc.select(acc.load_matrix(), [module]) if acc.short(o.input) == short_input
    )
    r_res = golden["outputs"][out.input]
    p_res = copy.deepcopy(r_res)
    mutate_py(p_res["value"])
    scores = acc.Scores()
    diffs = acc.score_output(out, r_res, p_res, scores)
    acc.explain(diffs, expected.entries)
    return [d for d in diffs if d.explained_by is None]


def _set_elem(value: dict, name: str, new_val) -> None:
    idx = value["names"].index(name)
    value["v"][idx] = new_val


def test_expected_yaml_loads_and_validates() -> None:
    expected = acc.load_expected()
    assert expected.entries


def test_wiping_all_urls_table_fails_accuracy_gate() -> None:
    def wipe_table(val: dict) -> None:
        empty_df = {
            "t": "df",
            "nrow": 0,
            "names": ["paper_id", "text", "link_text", "url", "domain", "source"],
            "v": [],
        }
        _set_elem(val, "table", empty_df)
        _set_elem(
            val,
            "summary_table",
            {
                "t": "df",
                "nrow": 1,
                "names": ["paper_id", "urls"],
                "v": [{"t": "chr", "v": ["p"]}, {"t": "int", "v": [0]}],
            },
        )

    unexplained = _unexplained_for("all_urls", "demos/to_err_is_human.xml", wipe_table)
    assert any(d.field == "table" and "py=0" in d.detail for d in unexplained), unexplained
    assert any(d.field == "summary_table.urls" and "py=0" in d.detail for d in unexplained), (
        unexplained
    )


def test_forcing_all_urls_traffic_light_red_fails_accuracy_gate() -> None:
    def force_red(val: dict) -> None:
        _set_elem(val, "traffic_light", {"t": "chr", "v": ["red"]})

    unexplained = _unexplained_for("all_urls", "demos/to_err_is_human.xml", force_red)
    assert any(d.field == "traffic_light" for d in unexplained), unexplained


def test_corrupting_all_p_values_count_to_999_fails_accuracy_gate() -> None:
    def set_999(val: dict) -> None:
        _set_elem(
            val,
            "summary_table",
            {
                "t": "df",
                "nrow": 1,
                "names": ["paper_id", "p_values"],
                "v": [{"t": "chr", "v": ["p"]}, {"t": "int", "v": [999]}],
            },
        )
        _set_elem(val, "summary_text", {"t": "chr", "v": ["Found 999 p-values."]})

    unexplained = _unexplained_for("all_p_values", "problems/0956797617737129.xml", set_999)
    assert any(d.field == "summary_table.p_values" and "999" in d.detail for d in unexplained), (
        unexplained
    )
    assert any(d.field == "summary_text" for d in unexplained), unexplained
