"""Port of metacheck's ``tests/testthat/test-prereg-ictrp.R``."""

from __future__ import annotations

import json
from pathlib import Path
from unittest import mock

import pandas as pd
import pytest

import metacheck as pc
from metacheck import utils
from metacheck.prereg import readers
from metacheck.prereg.ictrp import (
    _ictrp_date,
    _ictrp_index,
    _ictrp_key,
    _prereg_ictrp_report,
    ictrp_info,
)
from metacheck.prereg.readers import (
    _prereg_session_clear,
    _prereg_snapshot_file,
    _read_rds_frame,
)
from tests.fair.rds_writer import write_table_rds

pa = pytest.importorskip("pyarrow")
pq = pytest.importorskip("pyarrow.parquet")


def _ictrp_test_snapshot(root: Path) -> Path:
    cols = {
        "Export_date": ["2026-12-17 05:01:48"] * 6,
        "TrialID": [
            "ACTRN12624000206527",
            "ChiCTR2400081437",
            "JPRN-jRCTs041230161",
            "NL-OMON57607",
            "NL-OMON99999",
            "ChiCTR2000099999",
        ],
        "Source_Register": ["ANZCTR", "ChiCTR", "JPRN", "NL-OMON", "NL-OMON", "ChiCTR"],
        "web_address": [
            "https://anzctr.org.au/ACTRN12624000206527.aspx",
            "https://www.chictr.org.cn/showproj.html?proj=222111",
            "https://jrct.mhlw.go.jp/latest-detail/jRCTs041230161",
            "https://onderzoekmetmensen.nl/en/trial/57607",
            None,
            None,
        ],
        "Public_title": [
            "The Helpful Activities Before It is Time for Bed (HABITS) Study",
            "Observation of Life Enhancer probiotic capsules",
            "Pilot trial of Codonopsis lanceolata",
            "Pelvic Floor Muscle Physiotherapy effect on Stress urine Incontinence",
            "A made-up Dutch trial",
            "A made-up Chinese trial",
        ],
        "Date_registration": [
            "01/03/2024",
            "2024-03-01",
            "01/03/2024",
            "2024-03-01",
            "15/06/2015",
            "1990-01-01",
        ],
        "Date_registration3": [
            "20240301",
            "20240301",
            "20240301",
            "20240301",
            "20150615",
            "19900101",
        ],
        "Date_enrollement": [
            "09/03/2024",
            "2024-03-01",
            "09/05/2024",
            "2024-03-19",
            "March 1, 2015",
            "2020-05-01",
        ],
        "Prospective_registration": ["Yes", "Yes", "Yes", "Yes", "No", "No"],
        "Target_size": ["72", "Control:50;Probiotics:50;", "8", "80", "1,500", None],
        "Primary_outcome": [
            "Total sleep time (minutes)",
            "cure rate of infection",
            "Safety",
            "<p>Muscle strain:<br /><br>o Before PFMT<br /><br>o After PFMT</p>",
            None,
            None,
        ],
        "Secondary_ID": ["Nil known", None, "Nil known", "NL85627.100.24", "NTR4321; NL4321", None],
        "Contact_Firstname": ["Rachael Taylor", "Cheng Jiajing", "Yasuhito", None, None, None],
        "Contact_Lastname": [None, None, "Imai", None, None, None],
        "Contact_Affiliation": [
            None,
            "Shanghai Fourth People's Hospital",
            "Mie University Hospital",
            "Selecteer",
            None,
            None,
        ],
        "Contact_Email": [
            "rachael.taylor@otago.ac.nz",
            "chengjiajing1963@163.com",
            "imaiya@med.mie-u.ac.jp",
            None,
            None,
            None,
        ],
        "Ethics_review_status": ["Approved", "Approved", "Approval", "Approved", None, None],
        "Last_Refreshed_on": [
            "1 June 2026",
            "4 March 2024",
            "29 June 2026",
            "8 September 2025",
            None,
            None,
        ],
        "ids": [
            "ACTRN12624000206527",
            "ChiCTR2400081437",
            "jRCTs041230161",
            "NL-OMON57607",
            "NL-OMON99999; NTR4321; NL4321",
            "ChiCTR2000099999",
        ],
    }
    write_table_rds(root / "ictrp" / "ictrp.rds", cols)
    return root


def test_ictrp_info_contract() -> None:
    assert callable(ictrp_info)
    with pytest.raises(ValueError, match="id must be"):
        ictrp_info([1])

    r = ictrp_info([])
    assert len(r) == 0
    assert list(r.columns[:2]) == ["id", "url"]

    r2 = ictrp_info(["ACTRN12624000206527", "NCT01234567"])
    assert r2["error"].tolist() == [
        "no WHO ICTRP snapshot (see ?ictrp_info)",
        "not a WHO ICTRP number",
    ]

    assert _ictrp_key(
        [
            "ACTRN 12624000206527",
            "JPRN-UMIN000050952",
            "JPRN-jRCTs041230161",
            "KCT0001234",
            "NCT01234567",
            "",
        ]
    ) == ["ACTRN12624000206527", "UMIN000050952", "jRCTs041230161", "KCT0001234", None, None]


def test_ictrp_date_formats() -> None:
    assert _ictrp_date(
        [
            "20240301",
            "2024-03-01",
            "2024/3/1",
            "01/03/2024",
            "01-03-2024",
            "March 1, 2024",
            "1 March 2024",
            "01/01/1900",
            "soon",
            None,
        ]
    ) == ["2024-03-01"] * 7 + [None, None, None]
    assert _ictrp_date("2024-03-01 " + "note " * 50) == "2024-03-01"


def test_ictrp_info_reads_trials_from_local_rds_snapshot(tmp_path: Path) -> None:
    snap_dir = _ictrp_test_snapshot(tmp_path)
    with utils.local_options({"metacheck.snapshot.dir": str(snap_dir)}):
        r = ictrp_info(
            [
                "ACTRN12624000206527",
                "jRCTs041230161",
                "NL-OMON57607",
                "NTR4321",
                "ChiCTR2000099999",
                "ChiCTR2400081437",
                "ACTRN12699999999999",
                "nonsense",
            ]
        )
        assert [None if pd.isna(v) else v for v in r["error"].tolist()] == [
            None,
            None,
            None,
            None,
            None,
            None,
            "not found on WHO ICTRP",
            "not a WHO ICTRP number",
        ]
        assert r["id"].iloc[:4].tolist() == [
            "ACTRN12624000206527",
            "jRCTs041230161",
            "NL-OMON57607",
            "NTR4321",
        ]
        assert r["ictrp_id"].iloc[1] == "JPRN-jRCTs041230161"
        assert r["ictrp_id"].iloc[3] == "NL-OMON99999"
        assert r["url"].iloc[0] == "https://anzctr.org.au/ACTRN12624000206527.aspx"
        assert r["url"].iloc[3] == "https://trialsearch.who.int/Trial2.aspx?TrialID=NTR4321"
        assert pd.isna(r["url"].iloc[7])
        assert r["source_register"].iloc[:3].tolist() == ["ANZCTR", "JPRN", "NL-OMON"]
        assert r["date_registered"].iloc[:4].tolist() == [
            "2024-03-01",
            "2024-03-01",
            "2024-03-01",
            "2015-06-15",
        ]
        assert [r["date_start"].iloc[0], r["date_start"].iloc[3]] == ["2024-03-09", "2015-03-01"]
        assert [bool(x) for x in r["registered_prospectively"].iloc[:4].tolist()] == [
            True,
            True,
            True,
            False,
        ]
        assert r["days_registered_after_start"].iloc[3] == 106
        assert pd.isna(r["date_registered"].iloc[4])
        assert bool(r["registered_prospectively"].iloc[4]) is False
        assert r["prospective_who"].iloc[4] == "No"
        assert [r["sample_size"].iloc[0], r["sample_size"].iloc[3], r["sample_size"].iloc[5]] == [
            72,
            1500,
            50,
        ]
        assert [None if pd.isna(v) else v for v in r["contact"].iloc[:3].tolist()] == [
            "Rachael Taylor, rachael.taylor@otago.ac.nz",
            "Yasuhito Imai, Mie University Hospital, imaiya@med.mie-u.ac.jp",
            None,
        ]
        assert r["primary_outcomes"].iloc[2] == "Muscle strain:\no Before PFMT\no After PFMT"
        assert r["date_processed"].iloc[0] == "2026-12-17 05:01:48"
        assert {"secondary_ids", "ethics_approval", "date_last_update"} <= set(r.columns)

        # table input
        tbl = pd.DataFrame(
            {
                "paper_id": ["a", "a", "b"],
                "id": ["ACTRN12624000206527", "NCT01234567", "NTR4321"],
                "registry": ["anzctr", "ctgov", "ntr"],
                "read_via": ["ictrp", "ctgov", "ictrp"],
            }
        )
        r_tbl = ictrp_info(tbl)
        assert r_tbl["paper_id"].tolist() == ["a", "b"]
        assert r_tbl["registry"].tolist() == ["anzctr", "ntr"]
        assert r_tbl["error"].isna().all()

        report = _prereg_ictrp_report(r_tbl, list_=True)
        assert (
            "registrations were read from the WHO International Clinical Trials Registry Platform "
            "(ICTRP) (data processed by WHO ICTRP on 2026-12-17)" in report[0]
        )


def test_prereg_check_reads_ictrp_from_local_snapshot(tmp_path: Path) -> None:
    from tests.prereg.conftest import report_text

    snap_dir = _ictrp_test_snapshot(tmp_path)
    with utils.local_options({"metacheck.snapshot.dir": str(snap_dir)}):
        p = pc.test_paper(
            "The trial was registered in the Japan Registry of Clinical Trials (jRCTs041230161) "
            "before the first participant was enrolled."
        )
        mo = pc.module_run(p, "prereg_check")
    assert mo.summary_table["registrations_other"].tolist() == [1]
    assert mo.summary_table["registered_after_start"].tolist() == [0]
    assert mo.registration_info["title"].tolist() == ["Pilot trial of Codonopsis lanceolata"]
    report = report_text(mo)
    assert (
        "registration was read from the WHO International Clinical Trials Registry Platform"
        in report
    )
    assert "cannot read yet" not in report


def _ictrp_online_snapshot(root: Path) -> Path:
    for r in ("pactr", "omon", "crosswalk"):
        (root / "registries" / r).mkdir(parents=True, exist_ok=True)

    def trial(
        ident: str, ictrp_id: str, registry: str, title: str, registered: str, start: str
    ) -> pd.DataFrame:
        return pd.DataFrame(
            {
                "id": [ident],
                "registry": [registry],
                "source": ["ictrp"],
                "title": [title],
                "date_registered": [registered],
                "date_start": [start],
                "registered_prospectively": [registered <= start],
                "sample_size": [120],
                "ictrp_id": [ictrp_id],
                "registry_url": pd.Series([None], dtype="string"),
                "source_register": [registry.upper()],
                "prospective_who": ["Yes"],
                "date_processed": ["2026-12-17 05:01:48"],
                "snapshot_date": ["2026-12-17"],
            }
        )

    pq.write_table(
        pa.Table.from_pandas(
            trial(
                "PACTR202510891836729",
                "PACTR202510891836729",
                "pactr",
                "An online African trial",
                "2025-10-01",
                "2025-11-01",
            ),
            preserve_index=False,
        ),
        root / "registries" / "pactr" / "PACTR2025.parquet",
    )
    pq.write_table(
        pa.Table.from_pandas(
            trial(
                "NL-OMON99999",
                "NL-OMON99999",
                "omon",
                "An online Dutch trial",
                "2015-06-15",
                "2015-03-01",
            ),
            preserve_index=False,
        ),
        root / "registries" / "omon" / "NL-OMON.parquet",
    )
    pq.write_table(
        pa.Table.from_pandas(
            pd.DataFrame(
                {
                    "key": ["NTR4321", "NTR5555"],
                    "key_registry": ["ntr", "ntr"],
                    "registry": ["omon", "ctgov"],
                    "id": ["NL-OMON99999", "NCT01234567"],
                }
            ),
            preserve_index=False,
        ),
        root / "registries" / "crosswalk" / "ntr.parquet",
    )
    manifest = {
        "registries": {
            "pactr": {
                "prefix_length": 9,
                "files": [{"path": "registries/pactr/PACTR2025.parquet"}],
            },
            "omon": {
                "prefix_length": 7,
                "files": [{"path": "registries/omon/NL-OMON.parquet"}],
            },
        },
        "crosswalk": [{"path": "registries/crosswalk/ntr.parquet"}],
    }
    (root / "registries" / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return root


def test_ictrp_info_reads_trials_from_online_snapshots(tmp_path: Path) -> None:
    online_dir = _ictrp_online_snapshot(tmp_path / "online")
    read_files: list[str] = []
    orig_file = _prereg_snapshot_file

    def spy_file(base: str, rel: str, quick: bool = False) -> bytes | None:
        read_files.append(rel)
        return orig_file(base, rel, quick=quick)

    with (
        utils.local_options(
            {"metacheck.snapshot.dir": None, "metacheck.snapshot.url": str(online_dir)}
        ),
        mock.patch.object(readers, "_prereg_snapshot_file", side_effect=spy_file),
    ):
        _prereg_session_clear()
        r = ictrp_info(
            [
                "PACTR202510891836729",
                "NTR4321",
                "NTR5555",
                "PACTR202599999999999",
                "ACTRN12624000206527",
            ]
        )
        assert [None if pd.isna(v) else v for v in r["error"].tolist()] == [
            None,
            None,
            "not found on WHO ICTRP",
            "not found on WHO ICTRP",
            "not found on WHO ICTRP",
        ]
        assert r["title"].iloc[:2].tolist() == ["An online African trial", "An online Dutch trial"]
        assert r["id"].iloc[1] == "NTR4321"
        assert r["ictrp_id"].iloc[1] == "NL-OMON99999"
        assert [bool(x) for x in r["registered_prospectively"].iloc[:2].tolist()] == [True, False]
        assert pd.api.types.is_integer_dtype(r["sample_size"])
        assert r["sample_size"].iloc[0] == 120
        assert (
            r["url"].iloc[0]
            == "https://trialsearch.who.int/Trial2.aspx?TrialID=PACTR202510891836729"
        )
        assert sorted(read_files) == sorted(
            [
                "registries/manifest.json",
                "registries/pactr/PACTR2025.parquet",
                "registries/crosswalk/ntr.parquet",
                "registries/omon/NL-OMON.parquet",
            ]
        )

        # prereg_check report from online snapshot
        paper = pc.test_paper(
            "The trial was registered with the Pan African Clinical Trials Registry (PACTR202510891836729)."
        )
        mo = pc.module_run(paper, "prereg_check")
        report = "\n".join(str(b) for b in mo.report)
        assert "read from the WHO International Clinical Trials Registry Platform" in report
        assert "data processed by WHO ICTRP on 2026-12-17" in report
        assert mo.summary_table["registered_after_start"].tolist() == [0]

    # local snapshot goes first
    local_dir = _ictrp_test_snapshot(tmp_path / "local")
    with utils.local_options(
        {"metacheck.snapshot.dir": str(local_dir), "metacheck.snapshot.url": str(online_dir)}
    ):
        _prereg_session_clear()
        assert ictrp_info("PACTR202510891836729")["error"].iloc[0] == "not found on WHO ICTRP"

    # online snapshots off, no local one
    with utils.local_options({"metacheck.snapshot.dir": None, "metacheck.snapshot.url": False}):
        _prereg_session_clear()
        assert (
            ictrp_info("PACTR202510891836729")["error"].iloc[0]
            == "no WHO ICTRP snapshot (see ?ictrp_info)"
        )


def test_ictrp_info_reads_trials_from_a_snapshot_in_parquet(tmp_path: Path) -> None:
    rds = _ictrp_test_snapshot(tmp_path) / "ictrp" / "ictrp.rds"
    ids = [
        "ACTRN12624000206527",
        "jRCTs041230161",
        "NL-OMON57607",
        "NTR4321",
        "ChiCTR2000099999",
        "ACTRN12699999999999",
    ]
    with utils.local_options({"metacheck.snapshot.dir": str(tmp_path)}):
        from_rds = ictrp_info(ids)
        table = _read_rds_frame(rds)
        assert table is not None
        rds.unlink()
        table.sort_values("TrialID").to_parquet(rds.with_suffix(".parquet"), index=False)
        _prereg_session_clear()
        with mock.patch.object(readers, "_read_rds_frame", side_effect=AssertionError("read")):
            from_parquet = ictrp_info(ids)
            # and again in the same session, for another paper
            other = ictrp_info(["ChiCTR2400081437", "NTR4321"])
    pd.testing.assert_frame_equal(from_parquet, from_rds)
    assert from_parquet["ictrp_id"].iloc[3] == "NL-OMON99999"
    assert other["ictrp_id"].tolist() == ["ChiCTR2400081437", "NL-OMON99999"]


def test_a_number_of_several_trials_leads_to_the_trial_whose_own_it_is() -> None:
    index = _ictrp_index(
        pd.DataFrame(
            {
                "TrialID": ["JPRN-C1", "JPRN-jRCTs041230161", "NL-OMON123", "NL-OMON456", "XX-1"],
                "ids": [
                    "NTR1234",  # its own id is no number that is read from ICTRP
                    "jRCTs041230161; NL-OMON456",
                    "NL-OMON123; NTR1234; NTR9999",
                    "NL-OMON456; NTR9999",
                    None,
                ],
            }
        )
    )
    assert index == {
        "NTR1234": 2,
        "jRCTs041230161": 1,
        "NL-OMON456": 3,
        "NL-OMON123": 2,
        "NTR9999": 2,
    }
