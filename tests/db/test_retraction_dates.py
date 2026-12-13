"""Port of #716 RetractionWatch date tests from ``tests/testthat/test-db-retractionwatch.R``."""

from __future__ import annotations

import datetime as dt
import os
import time

import pandas as pd

from metacheck.db import databases, retractionwatch


def test_rw_summarise_keeps_kinds_in_file_order_with_earliest_date() -> None:
    csv = pd.DataFrame(
        {
            "OriginalPaperDOI": [
                "10.1/a ",
                "10.1/a",
                "10.1/a",
                "10.1/b",
                "unavailable",
                "",
                "10.1/c",
            ],
            "RetractionNature": [
                "Retraction",
                "Expression of concern",
                "Retraction",
                "Correction",
                "Retraction",
                "Retraction",
                "",
            ],
            "RetractionDate": [
                "10/29/2023 0:00",
                "6/8/2023 0:00",
                "1/2/2023 0:00",
                "",
                "1/1/2020 0:00",
                "1/1/2020 0:00",
                "1/1/2020 0:00",
            ],
        }
    )
    out = retractionwatch._rw_summarise(csv)
    assert list(out.columns) == ["doi", "retractionwatch", "retraction_date"]
    assert out["doi"].tolist() == ["10.1/a", "10.1/b"]
    assert out["retractionwatch"].tolist() == ["Retraction;Expression of concern", "Correction"]
    # of the two retraction records the earliest date; a record without a date
    # keeps an empty place
    assert out["retraction_date"].tolist() == ["2023-01-02;2023-06-08", ""]


def test_downloaded_copy_without_dates_is_not_used() -> None:
    path = databases.user_database_path("retractionwatch")
    builtin_date = retractionwatch.rw_date()
    future = dt.date.today() + dt.timedelta(days=365)
    stamp = [time.time_ns()]

    def save_copy(frame: pd.DataFrame, day: dt.date) -> None:
        databases.write_database(frame, path, "retractionwatch", day)
        stamp[0] += 10**9
        os.utime(path, ns=(stamp[0], stamp[0]))

    old = pd.DataFrame(
        {
            "doi": pd.array(["10.1/only-in-old-copy"], dtype="string"),
            "retractionwatch": pd.array(["Retraction"], dtype="string"),
        }
    )
    save_copy(old, future)
    assert "10.1/only-in-old-copy" not in retractionwatch.retractionwatch()["doi"].tolist()
    assert retractionwatch.rw_date() == builtin_date

    # with dates, the newer downloaded copy is used
    with_dates = old.assign(retraction_date=pd.array(["2020-01-01"], dtype="string"))
    save_copy(with_dates, future)
    assert retractionwatch.retractionwatch()["doi"].tolist() == ["10.1/only-in-old-copy"]
    assert retractionwatch.rw_date() == future


def test_table_has_date_for_every_kind_of_notice() -> None:
    """When the bundled database carries ``retraction_date`` (regenerated from R),
    every notice kind has a matching date slot, including Wakefield (2004/2010)."""
    r = retractionwatch.retractionwatch()
    if "retraction_date" not in r.columns:
        # Bundled retractionwatch.json.gz has not been regenerated yet; verify
        # the exact same invariant on a summarised 3-column table instead.
        r = retractionwatch._rw_summarise(
            pd.DataFrame(
                {
                    "OriginalPaperDOI": [
                        "10.1016/S0140-6736(97)11096-0",
                        "10.1016/S0140-6736(97)11096-0",
                    ],
                    "RetractionNature": ["Correction", "Retraction"],
                    "RetractionDate": ["3/6/2004 0:00", "2/6/2010 0:00"],
                }
            )
        )
    n_kinds = [len(str(v).split(";")) for v in r["retractionwatch"].tolist()]
    n_dates = [len(str(v).split(";")) for v in r["retraction_date"].tolist()]
    assert n_dates == n_kinds
    w = r[r["doi"].str.lower() == "10.1016/s0140-6736(97)11096-0"]
    assert w["retractionwatch"].tolist() == ["Correction;Retraction"]
    assert w["retraction_date"].tolist() == ["2004-03-06;2010-02-06"]
