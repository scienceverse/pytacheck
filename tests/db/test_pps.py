"""Tests for the Problematic Paper Screener tortured phrases database.

Ports ``upstream/metacheck/tests/testthat/test-db-pps.R`` with mocked HTTP
(no network access).
"""

from __future__ import annotations

import datetime as dt
import os
from collections.abc import Sequence
from pathlib import Path

import httpx
import pandas as pd
import pytest
import respx

from metacheck.db import pps as pps_db

DEFAULT_FINGERPRINTS = (
    '"preparation data"',
    '"irregular woodland"',
    '"counterfeit consciousness"',
    '"component extraction"',
    '"bosom disease"',
    '"surface highlights" NOT specular',
    '"profound learning" AND "deep learning"',
)
DEFAULT_EXPECTED = (
    "training data",
    "random forest",
    "artificial intelligence",
    "feature extraction",
    "breast cancer",
    "surface features",
    "deep learning",
)


def make_local_pps_list(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    fingerprint: Sequence[str] = DEFAULT_FINGERPRINTS,
    expected: Sequence[str] = DEFAULT_EXPECTED,
    date: dt.date | None = None,
    source: str | None = None,
) -> Path:
    """Write a small tortured-phrases list into an isolated user data directory."""
    monkeypatch.setenv("METACHECK_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("PYTACHECK_DATA_DIR", raising=False)
    df = pd.DataFrame(
        {
            "fingerprint": pd.Series(list(fingerprint), dtype="string"),
            "expected": pd.Series(list(expected), dtype="string"),
            "n_papers": pd.Series([1] * len(fingerprint), dtype="Int64"),
        }
    )
    df.attrs["date"] = dt.date.today() if date is None else date
    if source is not None:
        df.attrs["source"] = source
    return pps_db._write_pps(df, pps_db._pps_path())


def test_exists() -> None:
    assert callable(pps_db.pps_tortured)
    assert callable(pps_db.pps_date)
    assert callable(pps_db.pps_update)


def test_defaults_and_cache_reload(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = make_local_pps_list(tmp_path, monkeypatch, date=dt.date(2026, 12, 11))
    df = pps_db.pps_tortured()
    assert list(df.columns) == ["fingerprint", "expected", "n_papers"]
    assert len(df) == 7
    assert pps_db.pps_date() == dt.date(2026, 12, 11)

    # every fingerprint is split into terms
    terms = pps_db._pps_index().terms
    assert set(terms["fp_id"].tolist()) == set(range(1, 8))

    # callers receive an independent copy
    df.loc[0, "expected"] = "mutated"
    assert pps_db.pps_tortured().loc[0, "expected"] == "training data"

    # a new download in the same place is read again
    small = pps_db.pps_tortured().iloc[:1].copy()
    small.attrs["date"] = dt.date(2026, 12, 11)
    pps_db._write_pps(small, path)
    st = path.stat()
    os.utime(path, (st.st_atime + 5, st.st_mtime + 5))
    assert len(pps_db.pps_tortured()) == 1


def test_downloaded_first_time_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from metacheck.config import verbose

    monkeypatch.setenv("METACHECK_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("PYTACHECK_DATA_DIR", raising=False)
    calls = 0

    def fake_update() -> Path:
        nonlocal calls
        calls += 1
        df = pd.DataFrame(
            {
                "fingerprint": pd.Series(['"preparation data"'], dtype="string"),
                "expected": pd.Series(["training data"], dtype="string"),
                "n_papers": pd.Series([1], dtype="Int64"),
            }
        )
        df.attrs["date"] = dt.date.today()
        return pps_db._write_pps(df, pps_db._pps_path())

    monkeypatch.setattr(pps_db, "pps_update", fake_update)
    old_v = verbose(True)
    try:
        df = pps_db.pps_tortured()
        first_err = capsys.readouterr().err
        assert "only the first time" in first_err
        assert len(df) == 1
        assert calls == 1

        # not downloaded again
        pps_db.pps_tortured()
        assert capsys.readouterr().err == ""
        assert calls == 1
    finally:
        verbose(old_v)


def test_missing_or_incomplete_list_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("METACHECK_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("PYTACHECK_DATA_DIR", raising=False)
    monkeypatch.setattr(
        pps_db, "pps_update", lambda: (_ for _ in ()).throw(RuntimeError("offline"))
    )
    with pytest.raises(RuntimeError, match="offline"):
        pps_db.pps_tortured()

    path = make_local_pps_list(tmp_path, monkeypatch)
    incomplete = pd.DataFrame({"fingerprint": pd.Series(['"a b"'], dtype="string")})
    pps_db._write_pps(incomplete, path)
    with pytest.raises(ValueError, match="not complete"):
        pps_db.pps_tortured()


def test_pps_read_csv(tmp_path: Path) -> None:
    csv_path = tmp_path / "tortured.csv"
    csv_path.write_text(
        "\n".join(
            [
                '"Fingerprint - Tortured Phrase","Expected Text","Nb Retrieved Papers"',
                '"""preparation data""","training data","49,734"',
                '"""surface highlights"" NOT specular","surface features","3,780"',
                '"""a b"" AND (""c"" OR ""d""","nothing","1"',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    with pytest.warns(UserWarning, match="Left out 1 fingerprint"):
        df = pps_db._pps_read_csv(csv_path)
    assert list(df.columns) == ["fingerprint", "expected", "n_papers"]
    assert df["fingerprint"].tolist() == ['"preparation data"', '"surface highlights" NOT specular']
    assert df["n_papers"].tolist() == [49734, 3780]

    # a failed download (an HTML page) is not read as the list
    html_path = tmp_path / "error.csv"
    html_path.write_text("<html><body>Error</body></html>\n", encoding="utf-8")
    with pytest.raises(ValueError, match="not the list of tortured phrases"):
        pps_db._pps_read_csv(html_path)


def test_pps_parse() -> None:
    t = pps_db._pps_parse('"preparation data"')
    assert t["group"].tolist() == [1]
    assert t["term"].tolist() == ["preparation data"]
    assert t["n_words"].tolist() == [2]
    assert pd.isna(t["slop"].iloc[0])

    # NOT, with a quoted phrase or a single word
    t = pps_db._pps_parse('"surface highlights" NOT specular')
    assert t["group"].tolist() == [1, 0]
    assert t["term"].tolist() == ["surface highlights", "specular"]

    # AND with OR in brackets: one group per AND
    t = pps_db._pps_parse(
        '"preformation" AND ("rat" OR "mouse") AND ("final destiny" OR "ultimate destiny")'
    )
    assert t["group"].tolist() == [1, 2, 2, 3, 3]

    # NOT before brackets: every term in them is excluded
    t = pps_db._pps_parse('"a b" NOT ("c" OR "d")')
    assert t["group"].tolist() == [1, 0, 0]

    # words at most n positions apart
    t = pps_db._pps_parse('"extricating highlights"~20 NOT specular')
    assert t["slop"].iloc[0] == 20
    assert pd.isna(t["slop"].iloc[1])

    # punctuation, letter case, curly quotation mark and backslash
    t = pps_db._pps_parse('"Pre-handling (PH)"')
    assert t["term"].tolist() == ["pre handling ( ph )"]
    assert t["n_words"].tolist() == [5]
    assert pps_db._pps_parse('"exactness, review"')["term"].tolist() == ["exactness , review"]
    assert pps_db._pps_parse('"energy productivity\u201d')["term"].tolist() == [
        "energy productivity"
    ]
    assert pps_db._pps_parse(r'"Innovative Work (R\&D)"')["term"].tolist() == [
        "innovative work ( r d )"
    ]

    # forms that cannot be read
    with pytest.raises(ValueError, match="nested brackets"):
        pps_db._pps_parse('"a" AND ("b" OR ("c" OR "d"))')
    with pytest.raises(ValueError, match="AND inside brackets"):
        pps_db._pps_parse('"a" AND ("b" AND "c")')
    with pytest.raises(ValueError, match="Unbalanced"):
        pps_db._pps_parse('"a" AND ("b" OR "c"')
    with pytest.raises(ValueError, match="Unbalanced"):
        pps_db._pps_parse('"a" AND "b" OR "c")')
    with pytest.raises(ValueError, match="Empty term"):
        pps_db._pps_parse('"()"')
    with pytest.raises(ValueError, match="No term"):
        pps_db._pps_parse('NOT "a"')
    with pytest.raises(ValueError, match="Cannot read"):
        pps_db._pps_parse('"a" "b')


def test_pps_words() -> None:
    assert pps_db._pps_words("Material preparation, data collection")[0] == [
        "material",
        "preparation",
        ",",
        "data",
        "collection",
    ]
    assert pps_db._pps_words("self-regulated (SRL) [1]")[0] == [
        "self",
        "-",
        "regulated",
        "(",
        "srl",
        ")",
        "(",
        "1",
        ")",
    ]
    # a dash with a space next to it separates as "|"; an en dash between words is "-"
    assert pps_db._pps_words("profound \u2013 bore")[0] == ["profound", "|", "bore"]
    assert pps_db._pps_words("profound - bore")[0] == ["profound", "|", "bore"]
    assert pps_db._pps_words("sign\u2013to-noise")[0] == ["sign", "-", "to", "-", "noise"]
    assert pps_db._pps_words('acid/base "quoted" e.g. it\'s')[0] == [
        "acid",
        "/",
        "base",
        "quoted",
        "e",
        "g",
        "it",
        "s",
    ]
    assert pps_db._pps_words(["", "A b"])[0] == []


def test_pps_match() -> None:
    fps = [
        '"preparation data"',
        '"data gain"',
        '"surface highlights" NOT specular',
        '"profound learning" AND "deep learning"',
        '"oblivious blind"~3',
        '"china national knowledge internet (CNKI)"',
        '"sign to noise"',
        '"regulated learning"',
        '"exactness, review"',
    ]
    frames = []
    for i, fp in enumerate(fps, start=1):
        t = pps_db._pps_parse(fp)
        t["fp_id"] = pd.Series([i] * len(t), dtype="Int64")
        frames.append(t)
    terms = pd.concat(frames, ignore_index=True)

    def match_text(text: str | list[str], paper_id: str | list[str] = "a") -> pd.DataFrame:
        texts = [text] if isinstance(text, str) else list(text)
        if isinstance(paper_id, str):
            pids = [paper_id] * len(texts)
        else:
            pids = [paper_id[i % len(paper_id)] for i in range(len(texts))]
        df = pd.DataFrame(
            {
                "paper_id": pd.Series(pids, dtype="string"),
                "text": pd.Series(texts, dtype="string"),
            }
        )
        return pps_db._pps_match(df, terms)

    # whole words, in any letter case, within one sentence
    m = match_text(
        [
            "The Preparation-Data were split.",
            "We used metadata gains.",
            "After sample preparation. Data were collected.",
        ]
    )
    assert m["fp_id"].tolist() == [1]
    assert m["row"].tolist() == [1]
    assert m["term"].tolist() == ["preparation data"]

    # NOT and AND apply to the whole paper
    assert len(match_text(["Surface highlights were found.", "These were specular."])) == 0
    assert match_text(["Surface highlights were found.", "Nothing else."])["fp_id"].tolist() == [3]
    assert len(match_text("A profound learning model.")) == 0
    m = match_text(["A profound learning model.", "Also known as deep learning."])
    assert m["fp_id"].tolist() == [4]
    assert m["row"].tolist() == [1]

    # each paper on its own
    m = match_text(["Surface highlights were found.", "These were specular."], ["a", "b"])
    assert m["fp_id"].tolist() == [3]
    assert m["row"].tolist() == [1]

    # words at most 3 positions more apart than the phrase takes up, any order
    assert len(match_text("An oblivious and fully blind test.")) == 1
    assert len(match_text("A blind and oblivious test.")) == 1
    assert len(match_text("An oblivious test that was in the end blind.")) == 0
    # punctuation is not counted for these
    assert len(match_text("An oblivious (and fully, blind) test.")) == 1

    # a phrase does not cross a comma, bracket or dash with a space
    assert (
        len(
            match_text(
                [
                    "Material preparation, data collection.",
                    "Sample preparation (data in Table 1).",
                    "The preparation \u2013 data were lost.",
                ]
            )
        )
        == 0
    )
    # but punctuation in the phrase must be in the text too
    assert match_text("We searched the China National Knowledge Internet (CNKI) too.")[
        "fp_id"
    ].tolist() == [6]
    assert len(match_text("We searched the China National Knowledge Internet CNKI too.")) == 0
    assert match_text("Exactness, review and recall.")["fp_id"].tolist() == [9]
    assert len(match_text("Exactness review and recall.")) == 0

    # a hyphen within the phrase counts as a space; hyphenated outside does not match
    assert match_text("The sign-to-noise ratio was high.")["fp_id"].tolist() == [7]
    assert match_text("The sign\u2013to\u2013noise ratio was high.")["fp_id"].tolist() == [7]
    assert len(match_text("We measured self-regulated learning.")) == 0
    assert len(match_text("A preparation data-set.")) == 0
    assert match_text("A preparation data set.")["fp_id"].tolist() == [1]
    assert match_text("We studied regulated learning.")["fp_id"].tolist() == [8]

    # nothing to search
    assert len(match_text([])) == 0
    assert len(match_text("")) == 0


def test_pps_as_written() -> None:
    assert (
        pps_db._pps_as_written("ddos assault", "We built a DDoS assault detector.")
        == "DDoS assault"
    )
    assert pps_db._pps_as_written("sign to noise", "The sign-to-noise ratio.") == "sign-to-noise"
    assert (
        pps_db._pps_as_written(
            "china national knowledge internet ( cnki )",
            "the China National Knowledge Internet (CNKI), and",
        )
        == "China National Knowledge Internet (CNKI)"
    )
    assert (
        pps_db._pps_as_written("exactness , review", "Exactness, review and F1.")
        == "Exactness, review"
    )
    # the first place where the words are not split by a comma
    assert (
        pps_db._pps_as_written("preparation data", "Preparation, data and the preparation data.")
        == "preparation data"
    )
    # words that are not next to each other: the term, with punctuation as usual
    assert (
        pps_db._pps_as_written("oblivious blind", "An oblivious and blind test.")
        == "oblivious blind"
    )
    assert pps_db._pps_as_written("a ( b )", "nothing") == "a (b)"
    assert pps_db._pps_as_written([], []) == []


def _make_pps_snapshot_dir(
    tmp_path: Path,
    name: str,
    *,
    fingerprints: list[str] | None = None,
    checked: dt.date | None = None,
    prepared: dt.date | None = None,
    md5: str | None = None,
) -> Path:
    import hashlib
    import json

    base = tmp_path / name
    pps_dir = base / "databases" / "pps"
    pps_dir.mkdir(parents=True, exist_ok=True)
    csv_path = pps_dir / "tortured.csv"
    fps = fingerprints if fingerprints is not None else ['"preparation data"']
    df = pd.DataFrame(
        {
            "Fingerprint - Tortured Phrase": fps,
            "Expected Text": ["training data"] * len(fps),
            "Nb Retrieved Papers": ["1,234"] * len(fps),
        }
    )
    df.to_csv(csv_path, index=False)
    c_day = dt.date.today() if checked is None else checked
    p_day = c_day if prepared is None else prepared
    digest = md5 or hashlib.md5(csv_path.read_bytes(), usedforsecurity=False).hexdigest()
    manifest = {
        "databases": {
            "pps": {
                "version": p_day.isoformat(),
                "prepared_at": f"{p_day.isoformat()}T05:00:00Z",
                "checked_at": f"{c_day.isoformat()}T05:00:00Z",
                "files": [{"path": "databases/pps/tortured.csv", "md5": digest}],
            }
        }
    }
    (base / "databases" / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return base


def _make_pps_screener_file(
    tmp_path: Path, name: str, fingerprints: list[str] | None = None
) -> Path:
    path = tmp_path / name
    fps = fingerprints if fingerprints is not None else ['"irregular woodland"']
    df = pd.DataFrame(
        {
            "Fingerprint - Tortured Phrase": fps,
            "Expected Text": ["random forest"] * len(fps),
            "Nb Retrieved Papers": ["7"] * len(fps),
        }
    )
    df.to_csv(path, index=False)
    return path


def _reset_pps_state() -> None:
    with pps_db._CACHE_LOCK:
        pps_db._CACHE_SIG = None
        pps_db._CACHE_VAL = None
    pps_db._pps_check.clear()


def test_pps_update_reads_snapshot_first_and_falls_back_to_screener(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from metacheck.utils import local_options

    copy = _make_pps_snapshot_dir(tmp_path, "snap_ok")
    screener = _make_pps_screener_file(tmp_path, "screener.csv")

    def setup(data_sub: str, sources: list[dict[str, str]]) -> None:
        monkeypatch.setenv("METACHECK_DATA_DIR", str(tmp_path / data_sub))
        monkeypatch.delenv("PYTACHECK_DATA_DIR", raising=False)
        monkeypatch.setattr(pps_db, "_pps_sources", lambda: sources)
        _reset_pps_state()

    with local_options({"metacheck.pps.check": 1}):
        setup(
            "d1",
            [{"kind": "snapshot", "url": str(copy)}, {"kind": "screener", "url": str(screener)}],
        )
        path = pps_db.pps_update()
        df = pps_db._read_pps(path)
        assert df["fingerprint"].tolist() == ['"preparation data"']
        assert df["n_papers"].tolist() == [1234]
        assert "/databases/pps/tortured.csv" in str(df.attrs["source"])

        # unchanged for a month, but checked today -> still used
        old_prep = _make_pps_snapshot_dir(
            tmp_path, "snap_old_prep", prepared=dt.date.today() - dt.timedelta(days=30)
        )
        setup(
            "d2",
            [
                {"kind": "snapshot", "url": str(old_prep)},
                {"kind": "screener", "url": str(screener)},
            ],
        )
        assert pps_db._read_pps(pps_db.pps_update())["fingerprint"].tolist() == [
            '"preparation data"'
        ]

        # unreachable, stale (>7 days), or bad checksum -> falls back to Screener
        stale = _make_pps_snapshot_dir(
            tmp_path, "snap_stale", checked=dt.date.today() - dt.timedelta(days=10)
        )
        bad_md5 = _make_pps_snapshot_dir(tmp_path, "snap_bad_md5", md5="0")
        for idx, bad_src in enumerate(
            [
                {"kind": "snapshot", "url": str(tmp_path / "missing_dir")},
                {"kind": "snapshot", "url": str(stale)},
                {"kind": "snapshot", "url": str(bad_md5)},
            ]
        ):
            setup(f"d_fb_{idx}", [bad_src, {"kind": "screener", "url": str(screener)}])
            df = pps_db._read_pps(pps_db.pps_update())
            assert df["fingerprint"].tolist() == ['"irregular woodland"']
            assert df.attrs["source"] == str(screener)
            assert df.attrs["date"] == dt.date.today()

        # nothing answers -> RuntimeError
        setup(
            "d_none",
            [
                {"kind": "snapshot", "url": str(tmp_path / "missing_dir")},
                {"kind": "screener", "url": str(tmp_path / "none.csv")},
            ],
        )
        with pytest.raises(RuntimeError, match="Could not download"):
            pps_db.pps_update()


def test_pps_daily_check_and_offline_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from metacheck import config
    from metacheck.utils import local_options

    snap1 = _make_pps_snapshot_dir(tmp_path, "s1")
    snap2 = _make_pps_snapshot_dir(tmp_path, "s2", fingerprints=['"bosom disease"'])
    monkeypatch.setenv("METACHECK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("PYTACHECK_DATA_DIR", raising=False)
    _reset_pps_state()

    old_v = config.verbose(True)
    try:
        with local_options({"metacheck.pps.check": 1}):
            monkeypatch.setattr(
                pps_db, "_pps_sources", lambda: [{"kind": "snapshot", "url": str(snap1)}]
            )
            df = pps_db.pps_tortured()
            assert df["fingerprint"].tolist() == ['"preparation data"']
            assert "only the first time" in capsys.readouterr().err

            # Newer list appears: not looked for again today
            monkeypatch.setattr(
                pps_db, "_pps_sources", lambda: [{"kind": "snapshot", "url": str(snap2)}]
            )
            _reset_pps_state()
            assert pps_db.pps_tortured()["fingerprint"].tolist() == ['"preparation data"']

        # With check = 0, looked for at each new session
        with local_options({"metacheck.pps.check": 0}):
            _reset_pps_state()
            assert pps_db.pps_tortured()["fingerprint"].tolist() == ['"bosom disease"']

            # Offline -> keeps existing copy without error
            monkeypatch.setattr(
                pps_db,
                "_pps_sources",
                lambda: [{"kind": "snapshot", "url": str(tmp_path / "no_dir")}],
            )
            _reset_pps_state()
            assert pps_db.pps_tortured()["fingerprint"].tolist() == ['"bosom disease"']
    finally:
        config.verbose(old_v)


def test_pps_screener_http_mocked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("METACHECK_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("PYTACHECK_DATA_DIR", raising=False)
    monkeypatch.setattr(
        pps_db, "_pps_sources", lambda: [{"kind": "screener", "url": pps_db.PPS_TORTURED_URL}]
    )
    _reset_pps_state()
    valid_csv = (
        '"Fingerprint - Tortured Phrase","Expected Text","Nb Retrieved Papers"\n'
        '"""preparation data""","training data","49,734"\n'
    )
    with respx.mock(assert_all_called=False) as mock:
        mock.get(pps_db.PPS_TORTURED_URL).mock(
            return_value=httpx.Response(200, text="<html><body>Error</body></html>")
        )
        with pytest.raises(ValueError, match="not the list of tortured phrases"):
            pps_db._pps_from_screener(pps_db.PPS_TORTURED_URL, None)

    with respx.mock(assert_all_called=False) as mock:
        mock.get(pps_db.PPS_TORTURED_URL).mock(return_value=httpx.Response(200, text=valid_csv))
        path = pps_db.pps_update()
        loaded = pps_db.pps_tortured()
        assert loaded["fingerprint"].tolist() == ['"preparation data"']
        assert loaded["n_papers"].tolist() == [49734]
        assert loaded.attrs["source"] == pps_db.PPS_TORTURED_URL
        assert path.exists()

    with respx.mock(assert_all_called=False) as mock:
        mock.get(pps_db.PPS_TORTURED_URL).mock(return_value=httpx.Response(503))
        assert pps_db._pps_from_screener(pps_db.PPS_TORTURED_URL, None) is None
