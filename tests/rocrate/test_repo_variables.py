"""tests/testthat/test-repo-file-metadata.R (metacheck 0.5.2): how the variables of a table
are described (level, counts, frequencies, shape, the evidence for a level) and a table without
column names. The variables are described by FAIR_repo()'s _FAIR_repo_variable_measured()
(lane L10's port of 0.5.2's version); until it writes metacheck:levelEvidence these are xfail."""

from __future__ import annotations

import inspect
import json
import random
from pathlib import Path
from typing import Any

import pytest

from metacheck.fair.repo_file_metadata import repo_file_metadata


def _vm_ported() -> bool:
    from metacheck.fair import metadata

    return "levelEvidence" in inspect.getsource(metadata._FAIR_repo_variable_measured)


needs_vm = pytest.mark.xfail(
    not _vm_ported(), reason="0.5.2's _FAIR_repo_variable_measured (lane L10) not ported yet"
)


@pytest.fixture(autouse=True)
def _no_llm():
    from metacheck.llm.core import llm_use

    old = llm_use()
    llm_use(False)
    yield
    llm_use(old)


def _write_csv(path: Path, cols: dict[str, list[Any]], header: bool = True) -> None:
    def cell(v: Any) -> str:
        return f'"{v}"' if isinstance(v, str) else str(v)

    names = list(cols)
    rows = zip(*cols.values(), strict=True)
    lines = ([",".join(f'"{n}"' for n in names)] if header else []) + [
        ",".join(cell(v) for v in r) for r in rows
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _read(out: Path) -> tuple[dict[str, Any], dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    crate = json.loads((out / "ro-crate-metadata.json").read_text(encoding="utf-8"))
    g = crate["@graph"]
    by_id = {e["@id"]: e for e in g}
    v = {
        e["name"]: e
        for e in g
        if e.get("@type") == "PropertyValue" and e.get("metacheck:sourceFile") is not None
    }
    return crate, by_id, v


@needs_vm
def test_every_variable_has_a_level_counts_and_frequencies(tmp_path: Path) -> None:
    rng = random.Random(2)
    n = 60
    words = ["this", "study", "was", "long", "and", "rather", "interesting", "to", "do"]
    repo = tmp_path / "repo"
    (repo / "data").mkdir(parents=True)
    _write_csv(
        repo / "data" / "study.csv",
        {
            "pid": [f"P{i:03d}" for i in range(1, n + 1)],
            "sex": rng.choices(["female", "male", "other"], [0.5, 0.4, 0.1], k=n),
            "children": [rng.randint(0, 4) for _ in range(n)],
            "score": [round(rng.gauss(0, 1), 2) for _ in range(n)],
            "comment": [" ".join(rng.choices(words, k=12)) for _ in range(n)],
        },
    )
    out = tmp_path / "out"
    repo_file_metadata(str(repo), str(out), quiet=True)
    crate, _, v = _read(out)
    # no variable is without a level or without its counts
    assert all(e.get("classificationLevel") is not None for e in v.values())
    assert all(e["summaryStatistic"].get("n_unique") is not None for e in v.values())
    # text categories: every value with how often it occurs
    sex = v["sex"]
    assert sex["classificationLevel"] == "nominal"
    assert set(sex["categoryStatistic"]) == {"female", "male", "other"}
    assert sum(sex["categoryStatistic"].values()) == n
    cats = sex["categoryStatistic"]
    assert sex["summaryStatistic"]["mode"] == max(cats, key=lambda k: cats[k])
    assert set(sex["valuePattern"].split("|")) == {"female", "male", "other"}
    # a few whole numbers: frequencies and statistics, the level not known
    ch = v["children"]
    assert ch["classificationLevel"] == "unknown"
    assert ch["metacheck:shape"] == "few whole numbers"
    assert "metacheck:levelEvidence" not in ch
    assert sum(ch["categoryStatistic"].values()) == n
    assert ch["summaryStatistic"].get("mean") is not None
    # decimals: interval or ratio, with what that rests on
    assert v["score"]["classificationLevel"] == "continuous"
    assert v["score"]["metacheck:levelEvidence"] == "numbers with decimals or many values"
    # the values of an identifier and of free text are not copied
    for name in ("pid", "comment"):
        e = v[name]
        assert "categoryStatistic" not in e
        assert "mode" not in e["summaryStatistic"]
        assert "metacheck:sampleValues" not in e
        assert "valuePattern" not in e
    assert v["pid"]["metacheck:role"] == "identifier"
    assert v["comment"]["metacheck:shape"] == "free text"
    # the DDI name for the frequencies is declared
    assert crate["@context"][1]["categoryStatistic"] == "ddi:CategoryStatistic"


@needs_vm
def test_ordered_text_is_ordinal_and_a_table_without_names_has_no_variables(
    tmp_path: Path,
) -> None:
    rng = random.Random(4)
    n = 60
    repo = tmp_path / "repo"
    (repo / "data").mkdir(parents=True)
    agree = ["Strongly disagree", "Disagree", "Agree", "Strongly agree", "Prefer not to say"]
    _write_csv(
        repo / "data" / "survey.csv",
        {
            "pid": [f"P{i:03d}" for i in range(1, n + 1)],
            "age_group": rng.choices(["18-25", "26-35", "36-50", "65+"], k=n),
            "agree": rng.choices(agree, k=n),
            "colour": rng.choices(["red", "green", "blue"], k=n),
        },
    )
    # a file without a header row: data_check names its columns col_1, col_2, ...
    _write_csv(
        repo / "data" / "matrix.csv",
        {f"V{j}": [round(rng.gauss(0, 1), 3) for _ in range(n)] for j in range(1, 5)},
        header=False,
    )
    out = tmp_path / "out"
    repo_file_metadata(str(repo), str(out), quiet=True)
    _, by_id, v = _read(out)
    assert v["age_group"]["classificationLevel"] == "ordinal"
    assert v["age_group"]["metacheck:levelEvidence"] == "ranges of numbers"
    assert v["agree"]["classificationLevel"] == "ordinal"
    assert v["agree"]["metacheck:levelEvidence"] == "ordered answer words"
    assert v["colour"]["classificationLevel"] == "nominal"
    # the table with names: its kind and unit, on the file
    survey = by_id["data/survey.csv"]
    assert survey["metacheck:tableKind"] == "one row per unit"
    assert survey["metacheck:unitVariable"] == "pid"
    # the table without: the file is described, its columns are not
    dat = by_id["data/matrix.csv"]
    assert dat["metacheck:tableKind"] == "no column names"
    assert dat["metacheck:columnCount"] == 4
    assert dat["caseQuantity"] == n
    assert "metacheck:variables" not in dat
    assert not any(name.startswith("col_") for name in v)
