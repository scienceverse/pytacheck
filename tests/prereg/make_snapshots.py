"""Write the made-up snapshots in ``tests/prereg/snapshots/``.

    python tests/prereg/make_snapshots.py

``local/<registry>/<registry>.rds`` and ``.parquet`` hold the same table, as a user has it on
their computer: R without the arrow package and Python without pyarrow read the first, the
others the second. ``online/`` has the layout of the online snapshots, with R data files in
place of the Parquet files (``replay.R`` and ``parity_support.py`` read them). No study in
them exists.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pandas as pd

from metacheck.prereg.readers import _prereg_registry_fields
from tests.fair.rds_writer import write_table_rds

FOLDER = Path(__file__).resolve().parent / "snapshots"

ICTRP = [
    {
        "TrialID": "ACTRN12699000000101",
        "Source_Register": "ANZCTR",
        "web_address": "https://anzctr.org.au/ACTRN12699000000101.aspx",
        "Public_title": "Short walks and sleep",
        "Date_registration": "01/03/2024",
        "Date_registration3": "20240301",
        "Date_enrollement": "09/03/2024",
        "Prospective_registration": "Yes",
        "Target_size": "72",
        "Primary_outcome": "Total sleep time (minutes)",
        "Secondary_ID": "Nil known",
        "Contact_Firstname": "Ann Example",
        "Contact_Email": "ann@example.org",
        "ids": "ACTRN12699000000101",
    },
    {
        "TrialID": "CTRI/2099/01/000102",
        "Source_Register": "CTRI",
        "Public_title": "Yoga and back pain",
        "Date_registration": "15-06-2023",
        "Date_registration3": "20230615",
        "Date_enrollement": "01-06-2023",
        "Prospective_registration": "No",
        "Target_size": "120",
        "Primary_outcome": "Pain on a scale from 0 to 10",
        "ids": "CTRI/2099/01/000102",
    },
    {
        "TrialID": "ChiCTR2499000103",
        "Source_Register": "ChiCTR",
        "Public_title": "Tea and attention",
        "Date_registration": "2024-03-01",
        "Date_registration3": "20240301",
        "Date_enrollement": "2024-03-01",
        "Prospective_registration": "Yes",
        "Target_size": "Control:50;Tea:50;",
        "ids": "ChiCTR2499000103",
    },
    # its own id is no number metacheck knows
    {
        "TrialID": "JPRN-C990000104",
        "Source_Register": "JPRN",
        "Public_title": "Names a Dutch number, comes first",
        "Date_registration": "2014/02/03",
        "Date_registration3": "20140203",
        "Date_enrollement": "2014/02/01",
        "Secondary_ID": "NTR99003",
        "ids": "NTR99003",
    },
    {
        "TrialID": "JPRN-jRCTs099240105",
        "Source_Register": "JPRN",
        "Public_title": "Ginseng and fatigue, names a Dutch trial",
        "Date_registration": "01/03/2024",
        "Date_registration3": "20240301",
        "Date_enrollement": "09/05/2024",
        "Prospective_registration": "Yes",
        "Target_size": "8",
        "Contact_Firstname": "Bo",
        "Contact_Lastname": "Example",
        "Contact_Affiliation": "Example Hospital",
        "Secondary_ID": "NL-OMON99006",
        "ids": "jRCTs099240105; NL-OMON99006",
    },
    {
        "TrialID": "KCT9900106",
        "Source_Register": "CRiS",
        "Public_title": "No date of registration",
        "Date_registration": "1990-01-01",
        "Date_registration3": "19900101",
        "Date_enrollement": "2020-05-01",
        "Prospective_registration": "No",
        "ids": "KCT9900106",
    },
    {
        "TrialID": "NL-OMON99003",
        "Source_Register": "NL-OMON",
        "Public_title": "Has the Dutch number",
        "Date_registration": "2014-02-03",
        "Date_registration3": "20140203",
        "Date_enrollement": "2014-03-01",
        "Secondary_ID": "NTR99003",
        "ids": "NL-OMON99003; NTR99003",
    },
    {
        "TrialID": "NL-OMON99004",
        "Source_Register": "NL-OMON",
        "Public_title": "Standing desks at school",
        "Date_registration": "15/06/2015",
        "Date_registration3": "20150615",
        "Date_enrollement": "March 1, 2015",
        "Prospective_registration": "No",
        "Target_size": "1,500",
        "Primary_outcome": "<p>Strength:<br />o Before<br />o After</p>",
        "Contact_Affiliation": "Selecteer",
        "Secondary_ID": "NTR99004; NL99004",
        "ids": "NL-OMON99004; NTR99004; NL99004",
    },
    {
        "TrialID": "NL-OMON99005",
        "Source_Register": "NL-OMON",
        "Public_title": "Names the number of the trial before it",
        "Date_registration": "2016-02-03",
        "Date_registration3": "20160203",
        "Date_enrollement": "2016-03-01",
        "Secondary_ID": "NTR99004",
        "ids": "NL-OMON99005; NTR99004",
    },
    {
        "TrialID": "NL-OMON99006",
        "Source_Register": "NL-OMON",
        "Public_title": "Is named by a Japanese trial",
        "Date_registration": "2024-03-01",
        "Date_registration3": "20240301",
        "Date_enrollement": "2024-03-19",
        "Prospective_registration": "Yes",
        "Target_size": "80",
        "ids": "NL-OMON99006",
    },
    # a trial without a number metacheck knows
    {
        "TrialID": "XX-1",
        "Source_Register": "Example",
        "Public_title": "Cannot be found",
        "Date_registration": "2024-03-01",
        "Date_registration3": "20240301",
    },
]

CTGOV = [
    {
        "id": "NCT99999901",
        "title": "Registered before it started",
        "date_registered": "2020-01-05",
        "date_start": "2020-02-01",
        "date_start_type": "ACTUAL",
        "sample_size": 40,
        "primary_outcomes": "Sleep\nMood",
        "has_results": True,
        "registered_prospectively": True,
        "days_registered_after_start": -27,
    },
    {
        "id": "NCT99999903",
        "title": "Registered after it started",
        "date_registered": "2021-03-01",
        "date_start": "2021-01-01",
        "eligibility_healthy_volunteers": False,
        "registered_prospectively": False,
        "days_registered_after_start": 59,
    },
    {
        "id": "NCT99999905",
        "title": "Started in the month of registration",
        "date_registered": "2021-03-20",
        "date_start": "2021-03",
    },
]

PROSPERO = [
    {
        "id": "CRD42019990101",
        "title": "Naps and memory",
        "primary_outcomes": "Recall",
        "primary_outcomes_registered": "Recall",
        "date_registered": "2019-01-10",
        "date_first_posted": "2019-01-20",
        "date_start": "2019-02-01",
        "versions": 1,
        "version_current": "1.0",
        "review_stage_at_registration": "not started",
        "data_extraction_started_at_registration": False,
        "registered_prospectively": True,
        "days_registered_after_start": -22,
    },
    {
        "id": "CRD42019990102",
        "title": "Not submitted, read from its day of publication",
        "date_registered": "2016-11-29",
        "date_first_posted": "2016-11-29",
        "date_start": "2016-09-01",
        "versions": 2,
        "version_current": "2.0",
        "registered_prospectively": False,
        "days_registered_after_start": 89,
        "changed_since_registration": "title; funding",
    },
]

ONLINE = {
    "CRD42019990": [
        {"id": "CRD42019990201", "title": "An online review", "date_registered": "2019-02-12"},
        {"id": "CRD42019990202", "title": "Another review", "date_registered": "2019-03-01"},
    ],
    "CRD42019991": [
        {"id": "CRD42019991203", "title": "In the next file", "date_registered": "2019-04-02"},
    ],
}


def table(rows: Sequence[Mapping[str, Any]], columns: Sequence[str] = ()) -> dict[str, list[Any]]:
    names = list(dict.fromkeys([*columns, *(name for row in rows for name in row)]))
    return {name: [row.get(name) for row in rows] for name in names}


def text_columns(registry: str) -> list[str]:
    fields = _prereg_registry_fields(registry)
    given = fields["path"].fillna("") != ""  # the registry has the item
    return fields.loc[given & (fields["type"] == "character"), "field"].tolist()


def write_local(registry: str, columns: Mapping[str, list[Any]]) -> None:
    path = FOLDER / "local" / registry / f"{registry}.rds"
    write_table_rds(path, columns)
    frame = pd.DataFrame(
        {
            # whole numbers and TRUE/FALSE stay what they are beside a missing value
            name: pd.array(values, dtype=None if set(values) != {None} else "string")
            for name, values in columns.items()
        }
    )
    frame.to_parquet(path.with_suffix(".parquet"), index=False, row_group_size=2)


def main() -> None:
    write_local("ictrp", {"Export_date": ["2026-12-17 05:01:48"] * len(ICTRP), **table(ICTRP)})
    for registry, rows in (("ctgov", CTGOV), ("prospero", PROSPERO)):
        # every text item, also the ones without a value; the others only with one, as a column
        # without any value would be written as text
        columns = table(rows, text_columns(registry))
        write_local(registry, {**columns, "snapshot_date": ["2026-12-17"] * len(rows)})

    files = []
    for name, rows in ONLINE.items():
        columns = {**table(rows), "registry": ["prospero"] * len(rows)}
        write_table_rds(FOLDER / "online" / "registries" / "prospero" / f"{name}.rds", columns)
        files.append({"path": f"registries/prospero/{name}.parquet", "records": len(rows)})
    manifest = {
        "topic": "registries",
        "registries": {"prospero": {"registry": "prospero", "prefix_length": 11, "files": files}},
    }
    (FOLDER / "online" / "registries" / "manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
