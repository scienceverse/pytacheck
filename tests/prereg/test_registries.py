"""Port of metacheck's ``tests/testthat/test-prereg-registries.R``."""

from __future__ import annotations

import pandas as pd
import pytest

import metacheck as pc
from metacheck.prereg.registries import _prereg_registries, registration_ids


def test_registration_ids_contract() -> None:
    assert callable(registration_ids)
    with pytest.raises(ValueError, match="paper must be"):
        registration_ids("NCT01234567")

    # nothing found: the columns, no rows
    r = registration_ids(pc.test_paper("We ran a study."))
    assert len(r) == 0
    assert list(r.columns) == [
        "paper_id",
        "id",
        "registry",
        "registry_name",
        "url",
        "read_via",
        "field",
        "role",
        "source",
        "text_id",
        "text",
        "error",
    ]


def test_registry_table_every_example_found_as_itself() -> None:
    reg = _prereg_registries()
    assert len(reg) >= 30
    assert not reg["registry"].duplicated().any()
    for i in range(len(reg)):
        if reg["kind"].iloc[i] != "number":
            continue
        example = str(reg["example"].iloc[i])
        name = str(reg["name"].iloc[i])
        key = str(reg["registry"].iloc[i])
        s = (
            f"Registered in the {name} "
            f"(EudraCT, EGAP, Netherlands Trial Register, Peru): {example}."
        )
        r = registration_ids(pc.test_paper(s))
        assert example in r["id"].tolist(), key
        matched = r.loc[r["id"] == example, "registry"].tolist()
        assert matched[0] == key, key


def test_numbers_in_text_and_links_canonical_form() -> None:
    txt = [
        "The trial was registered at ClinicalTrials.gov (NCT 01234567) and ISRCTN-12345678.",
        "EudraCT number 2004-001234-12; the CTIS number was 2023-501234-12-00.",
        "Registered with ANZCTR (ACTRN12618000123456) and ChiCTR-TRC-12002399.",
        "The review was registered in PROSPERO (CRD42020123456).",
        "The trial was registered at ClinicalTrials.gov (NCT01234567) again.",
    ]
    url = [
        "https://clinicaltrials.gov/study/NCT07654321",
        "https://trialsearch.who.int/Trial2.aspx?TrialID=JPRN-UMIN000012345",
    ]
    r = registration_ids(pc.test_paper(txt, url))
    assert r["id"].tolist() == [
        "NCT01234567",
        "ISRCTN12345678",
        "2004-001234-12",
        "2023-501234-12-00",
        "ACTRN12618000123456",
        "ChiCTR-TRC-12002399",
        "CRD42020123456",
        "NCT07654321",
        "UMIN000012345",
    ]
    assert r["source"].tolist() == ["text"] * 7 + ["link"] * 2
    assert r.loc[r["id"] == "NCT01234567", "text_id"].tolist() == [1]
    assert r.loc[r["id"] == "NCT01234567", "url"].tolist() == [
        "https://clinicaltrials.gov/study/NCT01234567"
    ]
    assert r.loc[r["id"] == "ACTRN12618000123456", "url"].tolist() == [
        "https://www.anzctr.org.au/Trial/Registration/TrialReview.aspx?ACTRN=12618000123456"
    ]
    assert r.loc[r["id"] == "UMIN000012345", "url"].tolist() == [
        "https://trialsearch.who.int/Trial2.aspx?TrialID=JPRN-UMIN000012345"
    ]
    assert r.loc[r["id"] == "NCT01234567", "read_via"].tolist() == ["ctgov"]
    assert r.loc[r["id"] == "CRD42020123456", "field"].tolist() == ["systematic review"]


def test_general_form_counts_only_with_registry_named() -> None:
    def ids(s: str) -> list[str]:
        return registration_ids(pc.test_paper(s))["id"].tolist()

    assert ids("Patients were seen from 2004-001234-12 onwards, see NL7254 and 20150708AA.") == []
    assert ids("EudraCT 2004-001234-12") == ["2004-001234-12"]
    assert ids("Netherlands Trial Register NL7254") == ["NL7254"]
    assert ids("registered with EGAP (20150708AA)") == ["20150708AA"]
    # whole word only
    assert ids("Sample XNCT01234567 and NCT012345678 and DRKS000123456.") == []
    # AEA drops leading zeros
    r = registration_ids(pc.test_paper("AEA RCT Registry AEARCTR-0001234"))
    assert r["url"].tolist() == ["https://www.socialscienceregistry.org/trials/1234"]
    # no address made from the number
    assert pd.isna(registration_ids(pc.test_paper("EUPAS12345"))["url"].iloc[0])


def test_record_links_by_registry_record_number() -> None:
    txt = [
        "Chinese Clinical Trial Registry, http://www.chictr.org.cn/showproj.aspx?proj=40996.",
        "We registered the protocol in PROSPERO (https://www.crd.york.ac.uk/PROSPERO/display_record.php?RecordID=88609).",
        "Registered at ANZCTR (http://www.anzctr.org.au/TrialSearch.aspx?searchTxt=12618000609257&isBasic=True).",
        "Australian New Zealand Clinical Trials Registry https://anzctr.org.au/Trial/Registration/TrialReview.aspx?ACTRN=12610000338066",
        "ANZCTR: https://www.anzctr.org.au/Trial/Registration/TrialReview.aspx?id=336603.",
        "AEA RCT Registry: AEARCTR-0001234.",
    ]
    url = ["https://www.socialscienceregistry.org/trials/1234"]
    r = registration_ids(pc.test_paper(txt, url))
    assert r["id"].tolist() == [
        "ChiCTR record 40996",
        "PROSPERO record 88609",
        "ACTRN12618000609257",
        "ACTRN12610000338066",
        "ANZCTR record 336603",
        "AEARCTR-0001234",
    ]
    assert r["registry"].tolist() == ["chictr", "prospero", "anzctr", "anzctr", "anzctr", "aea"]
    assert r["url"].iloc[0] == "http://www.chictr.org.cn/showproj.aspx?proj=40996"
    assert (
        r["url"].iloc[1] == "https://www.crd.york.ac.uk/PROSPERO/display_record.php?RecordID=88609"
    )
    assert (
        registration_ids(pc.test_paper("See chictr.org.cn/showproj.aspx?proj=1"))["url"].iloc[0]
        == "https://chictr.org.cn/showproj.aspx?proj=1"
    )
    assert (
        r["url"].iloc[2]
        == "https://www.anzctr.org.au/Trial/Registration/TrialReview.aspx?ACTRN=12618000609257"
    )
    assert sum(x == "AEARCTR-0001234" for x in r["id"].tolist()) == 1
    assert (
        registration_ids(pc.test_paper("See HTTP://WWW.CHICTR.ORG.CN/showproj.aspx?proj=12866"))[
            "id"
        ].iloc[0]
        == "ChiCTR record 12866"
    )


def test_paperlist_each_number_with_its_paper() -> None:
    p1 = pc.test_paper("We ran a study.")
    p2 = pc.test_paper("Registered at NCT01234567 and DRKS00012345.")
    p3 = pc.test_paper("Registered at NCT01234567.")
    ps = pc.PaperList([p1, p2, p3])
    r = registration_ids(ps)
    assert r["id"].tolist() == ["NCT01234567", "DRKS00012345", "NCT01234567"]
    assert r["paper_id"].tolist() == [ps.names[1], ps.names[1], ps.names[2]]


def test_role_own_registration_vs_mentioned() -> None:
    def role(s: str) -> list[str]:
        return registration_ids(pc.test_paper(s))["role"].tolist()

    for s in [
        "The trial was registered with ClinicalTrials.gov (NCT01234567).",
        "ClinicalTrials.gov, number NCT01234567.",
        "NCT01234567, ClinicalTrials.gov.",
        "Trial registration: ISRCTN12345678",
        "The review protocol was registered in PROSPERO (CRD42020123456).",
        "We conducted a 2-centre, parallel arm randomised clinical trial in Melbourne (ACTRN12618000123456).",
        "In this trial (NCT01234567), adults were randomised to two arms.",
        "https://clinicaltrials.gov/ct2/show/NCT01234567.",
    ]:
        assert role(s) == ["registration"], s

    for s in [
        "A previous phase II trial (NCT01234567) found a large effect.",
        "Several phase 1 trials are ongoing (NCT03008122, NCT02952833).",
        "KEYNOTE-671 (NCT03425643) showed a 42% reduction in risk.",
    ]:
        assert all(x == "mentioned" for x in role(s)), s

    # mentioned once and called the registration elsewhere -> registration
    r = registration_ids(
        pc.test_paper(
            [
                "The design followed our pilot (NCT01234567) closely.",
                "Trial registration: ClinicalTrials.gov NCT01234567.",
            ]
        )
    )
    assert r["role"].tolist() == ["registration"]

    # in a section on registration
    p = pc.test_paper(
        "ClinicalTrials.gov NCT01234567 (first posted 2020-01-01; recruitment began in May 2020 in 12 hospitals)."
    )
    txt_df = p["text"].copy()
    txt_df["section_id"] = pd.Series([1], dtype="Int64")
    p["text"] = txt_df
    sec_df = p["section"].copy()
    sec_df["header"] = pd.Series(["Trial registration"], dtype="string")
    p["section"] = sec_df
    assert registration_ids(p)["role"].tolist() == ["registration"]
