"""Port of ``upstream/metacheck/tests/testthat/test-scale-evidence.R``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from metacheck.datacheck.scale_evidence import (
    _code_measurement_models,
    _code_name_vector,
    _code_score_statements,
    _code_statement_columns,
    _code_statements_of,
    _code_target,
    _code_words,
    _code_written_sums,
    _scale_groups_add_evidence,
    _score_of_columns,
)


def _na_list(series: pd.Series) -> list[str | None]:
    return [None if pd.isna(v) else str(v) for v in series]


def test_code_score_statements_reads_r_spss_and_stata_scripts(tmp_path: Path) -> None:
    (tmp_path / "a.R").write_text(
        "\n".join(
            [
                "library(dplyr)",
                "# Financial actions",
                'dat$act <- rowMeans(dat[, c("ACT1_1", "ACT1_2")], na.rm = TRUE)',
                'items <- c("rse1", "rse2",',
                '  "rse3", "rse4")',
                "psych::alpha(dat[, items])",
                'dat <- dat %>% mutate(bsc = rowMeans(select(., starts_with("bsc"))))',
                "dat$tot <- dat$a1 + dat$a2 + dat$a3",
                "x <- mean(dat$age)",
                'dat$p <- rowMeans(dat[, paste0("pp", 1:3)])',
                "dat$o <-",
                "  transmute(dat, o_1, o_2) %>%",
                "  apply(., 1, mean, na.rm = TRUE)",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (tmp_path / "b.sps").write_text(
        "\n".join(
            [
                "COMPUTE awe = MEAN(ManipC_1, ManipC_2).",
                "COMPUTE hz = MEAN(h1 TO",
                "  h3).",
                "RELIABILITY /VARIABLES=q1 q2 q3.",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (tmp_path / "c.do").write_text(
        "\n".join(
            [
                "egen eng = rowmean(Understand_English Speak_English)",
                "egen t = rowtotal(x1-x4)",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    st = _code_score_statements([tmp_path / "a.R", tmp_path / "b.sps", tmp_path / "c.do"])
    nm = [
        "id",
        "age",
        "ACT1_1",
        "ACT1_2",
        "rse1",
        "rse2",
        "rse3",
        "rse4",
        "bsc1",
        "bsc2",
        "bsc3",
        "a1",
        "a2",
        "a3",
        "pp1",
        "pp2",
        "pp3",
        "o_1",
        "o_2",
        "ManipC_1",
        "ManipC_2",
        "h1",
        "h2",
        "h3",
        "q1",
        "q2",
        "q3",
        "Understand_English",
        "Speak_English",
        "x1",
        "x2",
        "x3",
        "x4",
    ]
    cols = [_code_statement_columns(st.iloc[[i]], nm, st.attrs["sets"]) for i in range(len(st))]
    assert _na_list(st["target"]) == [
        "act",
        None,
        "bsc",
        "tot",
        "x",
        "p",
        "o",
        "awe",
        "hz",
        None,
        "eng",
        "t",
    ]
    assert [st["kind"].iat[1], st["kind"].iat[9]] == ["reliability", "reliability"]
    assert st["comment"].iat[0] == "Financial actions"
    assert cols == [
        ["ACT1_1", "ACT1_2"],
        [f"rse{i}" for i in range(1, 5)],
        [f"bsc{i}" for i in range(1, 4)],
        [f"a{i}" for i in range(1, 4)],
        ["age"],
        [f"pp{i}" for i in range(1, 4)],
        ["o_1", "o_2"],
        ["ManipC_1", "ManipC_2"],
        [f"h{i}" for i in range(1, 4)],
        [f"q{i}" for i in range(1, 4)],
        ["Understand_English", "Speak_English"],
        [f"x{i}" for i in range(1, 5)],
    ]

    # A reversed copy counts as the item it copies; the stored score is no item.
    st2 = _code_score_statements(tmp_path / "a.R").iloc[[0]].copy()
    st2["words"] = pd.Series([[*st2["words"].iat[0], "act"]], dtype=object, index=st2.index)
    assert _code_statement_columns(st2, ["ACT1_1", "ACT1_2", "act"]) == ["ACT1_1", "ACT1_2"]
    assert _code_statement_columns(
        st2,
        ["ACT1_1", "ACT1_2_orig"],
        copy_of={"ACT1_2": "ACT1_2_orig"},
    ) == ["ACT1_1"]
    assert _code_statement_columns(
        st2,
        ["ACT1_1", "ACT1_2", "ACT1_2_orig"],
        copy_of={"ACT1_2": "ACT1_2_orig"},
    ) == ["ACT1_1", "ACT1_2_orig"]


def test_code_score_statements_excludes_row_summaries_unless_rowwise(tmp_path: Path) -> None:
    (tmp_path / "a.R").write_text(
        "\n".join(
            [
                "acc <- dat |> group_by(id, age) |> summarize(m = mean(correct))",
                "tab <- aggregate(rt ~ cond, data = dat, FUN = mean)",
                "dat <- dat |> rowwise() |> mutate(s = mean(c_across(s1:s3)))",
                "dat <- dat |> mutate(t = (t1 + t2) / 2) |> group_by(g) |> summarise(mt = mean(t))",
                'dat$u <- rowMeans(dat[, c("u1", "u2")])',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (tmp_path / "b.sps").write_text(
        "AGGREGATE /OUTFILE=* /BREAK=id /m = MEAN(rt).\n",
        encoding="utf-8",
    )
    st = _code_score_statements([tmp_path / "a.R", tmp_path / "b.sps"])
    nm = ["id", "age", "correct", "rt", "cond", "s1", "s2", "s3", "t1", "t2", "u1", "u2"]
    cols = [_code_statement_columns(st.iloc[i], nm, st.attrs["sets"]) for i in range(len(st))]
    assert _na_list(st["target"]) == ["s", "t", "u"]
    assert cols == [["s1", "s2", "s3"], ["t1", "t2"], ["u1", "u2"]]


def test_code_score_statements_python_pandas_rowwise_and_ipynb(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text(
        "\n".join(
            [
                "df.groupby('id').agg({'rt': 'mean'})",
                "df['score'] = df[['q1', 'q2', 'q3']].mean(axis=1)",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    nb = {
        "cells": [
            {"cell_type": "markdown", "source": ["# ignore mean(x1, x2)"]},
            {
                "cell_type": "code",
                "source": ["df['tot'] = df[['p1', 'p2']].sum(axis=1)\n"],
            },
        ]
    }
    (tmp_path / "b.ipynb").write_text(json.dumps(nb), encoding="utf-8")
    st = _code_score_statements([tmp_path / "a.py", tmp_path / "b.ipynb"])
    nm = ["id", "rt", "q1", "q2", "q3", "p1", "p2", "score", "tot"]
    cols = [_code_statement_columns(st.iloc[i], nm, st.attrs["sets"]) for i in range(len(st))]
    assert _na_list(st["target"]) == ["score", "tot"]
    assert cols == [["q1", "q2", "q3"], ["p1", "p2"]]


def test_code_score_statements_sprintf_sequences_and_two_directive_guard(tmp_path: Path) -> None:
    (tmp_path / "a.R").write_text(
        "\n".join(
            [
                'dat$s <- rowMeans(dat[, sprintf("s%d", 1:3)])',
                'say(paste(sprintf("I%d=%d", 0:3, sapply(0:3, f)), collapse = ", "))',
                'dat$t <- rowMeans(dat[, sprintf("t%d_%s", 1:3, "a")])',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    st = _code_score_statements(tmp_path / "a.R")
    nm = ["s1", "s2", "s3", "t1_a", "t2_a", "t3_a"]
    cols = [_code_statement_columns(st.iloc[i], nm, st.attrs["sets"]) for i in range(len(st))]
    assert _na_list(st["target"]) == ["s", "t"]
    assert cols[0] == ["s1", "s2", "s3"]
    assert cols[1] == []


def test_code_score_statements_written_sums_and_lavaan_measurement_models(tmp_path: Path) -> None:
    (tmp_path / "a.R").write_text(
        "\n".join(
            [
                "dat <- dat %>% mutate(",
                "  sd = (moving + socializing + friends) / 3,",
                "  tot = a1 + a2, n = n() , same = x == y + z)",
                "i <- i + 1",
                "model <- 'AS =~ as_1 + as_2 + as_3",
                "  # a comment line",
                "  GR =~ 1*gr_1 + NA*gr_2 + gr_3",
                "  + gr_4",
                "  AS ~~ GR'",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (tmp_path / "c.do").write_text(
        "\n".join(
            [
                "replace eng = (u_eng + s_eng)/2 if wave == 1",
                "gen pos = p1 + p2 + p3",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (tmp_path / "b.sps").write_text(
        "COMPUTE awe = (m_1 + m_2 + m_3) / 3.\n",
        encoding="utf-8",
    )
    st = _code_score_statements([tmp_path / "a.R", tmp_path / "c.do", tmp_path / "b.sps"])
    nm = [
        "moving",
        "socializing",
        "friends",
        "a1",
        "a2",
        "x",
        "y",
        "z",
        "as_1",
        "as_2",
        "as_3",
        "gr_1",
        "gr_2",
        "gr_3",
        "gr_4",
        "u_eng",
        "s_eng",
        "p1",
        "p2",
        "p3",
        "m_1",
        "m_2",
        "m_3",
        "i",
    ]
    cols = [_code_statement_columns(st.iloc[i], nm, st.attrs["sets"]) for i in range(len(st))]
    assert _na_list(st["target"]) == ["sd", "tot", "AS", "GR", "eng", "pos", "awe"]
    assert _na_list(st["kind"]) == [
        "score",
        "score",
        "measurement model",
        "measurement model",
        "score",
        "score",
        "score",
    ]
    assert st["line"].iloc[2:4].tolist() == [5, 7]
    assert cols == [
        ["moving", "socializing", "friends"],
        ["a1", "a2"],
        ["as_1", "as_2", "as_3"],
        ["gr_1", "gr_2", "gr_3", "gr_4"],
        ["u_eng", "s_eng"],
        ["p1", "p2", "p3"],
        ["m_1", "m_2", "m_3"],
    ]


def test_scale_groups_add_evidence_adds_pairs_new_groups_and_splits(tmp_path: Path) -> None:
    rng = np.random.default_rng(1)
    n = 80

    def it(f: np.ndarray) -> np.ndarray:
        return np.rint(np.clip(4 + f + rng.standard_normal(n), 1, 7))

    f1, f2, f3, f4 = (rng.standard_normal(n) for _ in range(4))
    df = pd.DataFrame(
        {
            "act_1": it(f1),
            "act_2": it(f1),
            "Confidence_stock": it(f2),
            "Calmness_stock": it(f2),
            "Boldness_stock": it(f2),
            "bfi_1": it(f3),
            "bfi_2": it(f3),
            "bfi_3": it(f3),
            "bfi_4": it(f4),
            "bfi_5": it(f4),
            "bfi_6": it(f4),
        }
    )
    script = tmp_path / "a.R"
    script.write_text(
        "\n".join(
            [
                'dat$temp <- rowMeans(dat[, c("Confidence_stock", "Calmness_stock", "Boldness_stock")])',
                'dat$ext <- rowMeans(dat[, paste0("bfi_", 1:3)])',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    sg = pd.DataFrame(
        {
            "source_file": pd.Series(["f.csv"], dtype="string"),
            "prefix": pd.Series(["bfi"], dtype="string"),
            "scale": pd.Series([pd.NA], dtype="string"),
            "confidence": pd.Series([pd.NA], dtype="string"),
            "scale_source": pd.Series([pd.NA], dtype="string"),
            "n_columns": pd.Series([6], dtype="Int64"),
            "max_item": pd.Series([6], dtype="Int64"),
            "totals_only": pd.Series([False], dtype="boolean"),
            "columns": pd.Series([[f"bfi_{i}" for i in range(1, 7)]], dtype=object),
        }
    )
    sg_cols_before = list(sg["columns"].iat[0])
    cdf = pd.DataFrame(
        {
            "paper_id": ["p"] * len(df.columns),
            "source_file": ["f.csv"] * len(df.columns),
            "column_name": list(df.columns),
            "role": pd.Series([pd.NA] * len(df.columns), dtype="string"),
            "copy_of": pd.Series([pd.NA] * len(df.columns), dtype="string"),
            "score_of": pd.Series(
                ["mean of 2 items: act_1 and act_2"] + [pd.NA] * 10, dtype="string"
            ),
        }
    )
    out = _scale_groups_add_evidence(
        sg,
        {"f.csv": df},
        cdf,
        pd.DataFrame({"paper_id": ["p"], "path": [str(script)]}),
    )

    # Input DataFrame must not be mutated.
    assert sg["columns"].iat[0] == sg_cols_before
    assert "evidence" not in sg.columns

    got = {" ".join(sorted(c)) for c in out["columns"]}
    assert got == {
        "bfi_1 bfi_2 bfi_3",
        "bfi_4 bfi_5 bfi_6",
        "Boldness_stock Calmness_stock Confidence_stock",
        "act_1 act_2",
    }
    act_idx = next(i for i, c in enumerate(out["columns"]) if "act_1" in c)
    assert out["evidence"].iat[act_idx][0]["source"] == "score column"
    calm_idx = next(i for i, c in enumerate(out["columns"]) if "Calmness_stock" in c)
    assert out["evidence"].iat[calm_idx][0]["target"] == "temp"


def test_scale_groups_add_evidence_reads_scripts_without_paper_id(tmp_path: Path) -> None:
    rng = np.random.default_rng(1)
    df = pd.DataFrame(
        {
            "id": range(1, 21),
            "a1": rng.integers(1, 6, size=20),
            "a2": rng.integers(1, 6, size=20),
            "a3": rng.integers(1, 6, size=20),
        }
    )
    script = tmp_path / "s.R"
    script.write_text('df$s <- rowMeans(df[, c("id", "a1", "a2", "a3")])\n', encoding="utf-8")

    # Columns table as produced by data_check on a local directory without a paper (paper_id = NA).
    cdf = pd.DataFrame(
        {
            "paper_id": pd.Series([pd.NA] * 4, dtype="string"),
            "source_file": pd.Series(["x.csv"] * 4, dtype="string"),
            "column_name": pd.Series(["id", "a1", "a2", "a3"], dtype="string"),
            "role": pd.Series(["identifier", "measure", "measure", "measure"], dtype="string"),
            "copy_of": pd.Series([pd.NA] * 4, dtype="string"),
            "score_of": pd.Series([pd.NA] * 4, dtype="string"),
        }
    )
    cf = pd.DataFrame(
        {
            "paper_id": pd.Series([pd.NA], dtype="string"),
            "path": pd.Series([str(script)], dtype="string"),
        }
    )
    sg = _scale_groups_add_evidence(None, {"x.csv": df}, cdf, cf)
    assert len(sg) == 1
    assert list(sg["columns"].iat[0]) == ["a1", "a2", "a3"]
    assert sg["evidence"].iat[0][0]["source"] == "script"
    assert sg["evidence"].iat[0][0]["file"] == "s.R"


def test_internal_evidence_helpers() -> None:
    assert _score_of_columns("mean of 2 items: a and b", ["id", "a", "x", "b"]) == ["a", "b"]
    assert _score_of_columns("sum of 3 items: a to c", ["id", "a", "b", "c", "d"]) == [
        "a",
        "b",
        "c",
    ]
    assert _score_of_columns("bad string", ["a", "b"]) == []

    assert _code_name_vector('items <- c("a1", "a2", "a3")') == ["a1", "a2", "a3"]
    assert _code_name_vector("items = ['x1', 'x2']") == ["x1", "x2"]
    assert _code_name_vector('items <- paste0("q", 1:3)') == ["q1", "q2", "q3"]
    assert _code_name_vector("x <- a + b") == []

    assert _code_target('dat$act <- rowMeans(dat[, c("a", "b")])') == "act"
    assert _code_target("COMPUTE awe = MEAN(a, b).") == "awe"
    assert _code_target("psych::alpha(dat)") is None

    ws = _code_written_sums("df$s <- (df$a1 + df$a2) / 2")
    assert len(ws) == 1 and ws[0]["target"] == "s" and ws[0]["words"] == ["a1", "a2"]

    mm = _code_measurement_models(["F1 =~ x1 + 1*x2", "  + x3"])
    assert len(mm) == 1 and mm[0]["target"] == "F1" and mm[0]["items"] == ["x1", "x2", "x3"]

    st = _code_statements_of(["# my comment", "x <- a +", "  b"], "r")
    assert len(st) == 1 and st[0]["comment"] == "my comment" and st[0]["line"] == 2

    w = _code_words('rowMeans(select(., contains("mood"), paste("m", 1:2, sep = "")))', "r")
    assert "mood" in w["contains"]
    assert w["sequences"] == [{"names": ["m1", "m2"]}]


def test_code_score_only_counts_excludes_comparisons_and_counts(tmp_path: Path) -> None:
    """Port of test-scale-evidence.R: .code_score_only_counts."""
    from metacheck.datacheck.scale_evidence import _code_score_only_counts

    p = tmp_path / "a.R"
    p.write_text(
        "\n".join(
            [
                "share_agree <- mean(agree$sentence_tobii == agree$sentence_corrected)",
                "n_miss <- sum(is.na(dat$q1))",
                'n_q <- sum(grepl("^q", names(dat)))',
                "hits <- dat %>% filter(sum(q1 > 3) > 0)",
                "dat$m <- mean(c(dat$q1, dat$q2), na.rm = TRUE)",
                'dat$s <- rowSums(dat[, c("q1", "q2")] == 1)',
                "dat <- dat |> mutate(t = mean(c(q1, q2))) |> select(id, t)",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    st = _code_score_statements([p])
    assert st["target"].tolist() == ["m", "s", "t"]
    assert _code_score_only_counts("x <- mean(a$p == a$q)") is True
    assert _code_score_only_counts("x <- sum(a %in% c(1, 2))") is True
    assert _code_score_only_counts("x <- mean(c(a, b))") is False
    assert _code_score_only_counts("x <- sum(a == 1) + mean(c(a, b))") is False
    assert _code_score_only_counts("COMPUTE x = MEAN(a, b).") is False
    assert _code_score_only_counts("x <- y") is False


def test_code_score_statements_dedup_memo_budget_and_empty_ipynb(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Port of test-scale-evidence.R: copies, session memo, max_total, and #891 notebooks."""
    import metacheck.datacheck.scale_evidence as se
    from metacheck.module import run_session

    script = '# Financial actions\ndat$act <- rowMeans(dat[, c("ACT1_1", "ACT1_2")])\n'
    paths = []
    for folder in ("1A", "1B", "2A"):
        (tmp_path / folder).mkdir()
        fp = tmp_path / folder / "score.R"
        fp.write_text(script, encoding="utf-8")
        paths.append(str(fp))
    other = tmp_path / "other.R"
    other.write_text(script.replace("ACT1_2", "ACT1_9"), encoding="utf-8")
    paths.append(str(other))

    assert se._same_file_before(paths) == [False, True, True, False]
    assert se._same_file_before([]) == []
    st = _code_score_statements(paths)
    assert st["code_file"].tolist() == [paths[0], paths[3]]
    assert st["target"].tolist() == ["act", "act"]
    st2 = _code_score_statements(paths, max_files=2)
    assert st2["code_file"].tolist() == [paths[0], paths[3]]

    # Session memoisation and set cancellation across files
    fa = tmp_path / "a.R"
    fb = tmp_path / "b.R"
    fa.write_text(
        'items <- c("rse1", "rse2")\ndat$rse <- rowMeans(dat[, items])\n', encoding="utf-8"
    )
    fb.write_text(
        'items <- 3\nmore <- c("k1", "k2")\ndat$k <- rowMeans(dat[, more])\n', encoding="utf-8"
    )
    pair = [str(fa), str(fb)]
    plain = _code_score_statements(pair)
    assert plain["target"].tolist() == ["rse", "k"]
    assert plain.attrs["sets"] == {"more": ["k1", "k2"]}
    assert _code_score_statements([pair[0]]).attrs["sets"] == {"items": ["rse1", "rse2"]}

    n_read = 0
    real_fn = se._code_file_statements

    def counting(p: str) -> dict[str, Any]:
        nonlocal n_read
        n_read += 1
        return real_fn(p)

    monkeypatch.setattr(se, "_code_file_statements", counting)
    with run_session():
        first = _code_score_statements(pair)
        again = _code_score_statements(pair)
    assert n_read == 2
    pd.testing.assert_frame_equal(first, plain)
    pd.testing.assert_frame_equal(again, plain)

    # max_total keeps smallest scripts in original order
    big = tmp_path / "big.R"
    small = tmp_path / "small.R"
    tiny = tmp_path / "tiny.R"
    big.write_text(
        'dat$a <- rowMeans(dat[, c("a1", "a2")])\n' + "# generated\n" * 200, encoding="utf-8"
    )
    small.write_text('dat$b <- rowMeans(dat[, c("b1", "b2")])\n', encoding="utf-8")
    tiny.write_text('dat$c <- rowMeans(dat[, c("c1", "c2")])\n', encoding="utf-8")
    p3 = [str(big), str(small), str(tiny)]
    assert _code_score_statements(p3)["target"].tolist() == ["a", "b", "c"]
    room = small.stat().st_size + tiny.stat().st_size + 10
    assert _code_score_statements(p3, max_total=room)["target"].tolist() == ["b", "c"]
    assert _code_score_statements(p3, max_size=1000, max_total=room)["target"].tolist() == [
        "b",
        "c",
    ]
    assert len(_code_score_statements(p3, max_total=0)) == 0

    # #891: empty / markdown-only notebooks do not fail; code notebook still read
    nb_empty = tmp_path / "empty.ipynb"
    nb_text = tmp_path / "text.ipynb"
    nb_code = tmp_path / "code.ipynb"
    nb_empty.write_text(
        '{"cells": [], "metadata": {}, "nbformat": 4, "nbformat_minor": 5}', encoding="utf-8"
    )
    nb_text.write_text(
        '{"cells": [{"cell_type": "markdown", "source": ["# Notes"]}], "metadata": {}, "nbformat": 4, "nbformat_minor": 5}',
        encoding="utf-8",
    )
    nb_code.write_text(
        json.dumps(
            {
                "cells": [
                    {
                        "cell_type": "code",
                        "source": ['df$wb <- rowMeans(df[, c("wb_1", "wb_2", "wb_3")])'],
                    }
                ],
                "metadata": {},
                "nbformat": 4,
                "nbformat_minor": 5,
            }
        ),
        encoding="utf-8",
    )
    assert len(_code_score_statements([nb_empty, nb_text])) == 0
    st_nb = _code_score_statements([nb_empty, nb_code])
    assert len(st_nb) == 1
    assert {"wb_1", "wb_2", "wb_3"} <= set(st_nb["words"].iat[0])


def test_scale_structure_fills_code_locations_and_appends_deposit_files(tmp_path: Path) -> None:
    """Port of test-scale-evidence.R: .scale_structure."""
    from metacheck.datacheck.scale_candidates import _scale_file_features
    from metacheck.datacheck.scale_evidence import _scale_structure

    script = tmp_path / "score.R"
    script.write_text("x <- 1\n", encoding="utf-8")
    sdf = pd.DataFrame(
        {
            "repo_url": ["https://osf.io/abcde"] * 3,
            "file_path": ["data.csv", "code/score.R", "code/gone.R"],
            "file_name": ["data.csv", "score.R", "gone.R"],
            "data_type": ["data", "code", "code"],
            "file_location": [str(tmp_path / "data.csv"), pd.NA, pd.NA],
        }
    )
    code_tbl = pd.DataFrame(
        {
            "repo_url": ["https://osf.io/abcde"] * 2,
            "file_path": ["code/score.R", "code/gone.R"],
            "file_location": [str(script), str(tmp_path / "not there.R")],
        }
    )
    got = _scale_structure(sdf, code_tbl, ["docs/Supplementary Materials.docx", "data.csv", None])
    assert got is not None
    assert got["file_location"].iloc[:2].tolist() == [str(tmp_path / "data.csv"), str(script)]
    assert pd.isna(got["file_location"].iat[2])
    assert got["file_name"].tolist() == [
        "data.csv",
        "score.R",
        "gone.R",
        "Supplementary Materials.docx",
    ]
    assert all(pd.isna(got.loc[3, c]) for c in got.columns if c != "file_name")

    pd.testing.assert_frame_equal(_scale_structure(sdf), sdf)
    pd.testing.assert_frame_equal(_scale_structure(sdf, code_tbl.iloc[:0]), sdf)
    assert _scale_structure(None, code_tbl, "a.docx") is None

    sdf2 = sdf.copy()
    sdf2.loc[1, "file_location"] = str(tmp_path / "own.R")
    assert _scale_structure(sdf2, code_tbl)["file_location"].iat[1] == str(tmp_path / "own.R")
    assert _scale_file_features(sdf.iloc[:0], "", got["file_name"].tolist())["docs"] is True
    assert _scale_file_features(sdf.iloc[:0], "", sdf["file_name"].tolist())["docs"] is False
