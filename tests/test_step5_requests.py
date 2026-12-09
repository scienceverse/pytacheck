"""Tests for Step 5 modules: credit_check and archival_check (#571)."""

from __future__ import annotations

import pandas as pd

from metacheck import module_run
from metacheck import test_paper as make_test_paper
from metacheck.archives.archival import repo_archival_info


def test_credit_check_structured_metadata() -> None:
    p = make_test_paper(text="We conducted a replication study.")
    p["author"] = pd.DataFrame(
        {
            "given": ["Alice", "Bob"],
            "family": ["Smith", "Jones"],
            "credit_roles": [
                ["Conceptualization", "Methodology"],
                ["Software", "Writing - review & editing"],
            ],
        }
    )
    res = module_run(p, "credit_check")
    assert res["traffic_light"] == "green"
    assert bool(res["summary_table"]["consistent"].iloc[0]) is True
    assert int(res["summary_table"]["n_authors_missing_roles"].iloc[0]) == 0
    assert int(res["summary_table"]["n_credited_not_authors"].iloc[0]) == 0


def test_credit_check_author_first_and_role_first() -> None:
    p1 = make_test_paper(
        text=(
            "Author contributions: Alice Smith: Conceptualization (lead), "
            "Formal analysis - supporting. Bob Jones: Software, Writing - review & editing."
        )
    )
    p1["author"] = pd.DataFrame({"given": ["Alice", "Bob"], "family": ["Smith", "Jones"]})
    r1 = module_run(p1, "credit_check")
    assert r1["traffic_light"] == "green"
    assert bool(r1["summary_table"]["consistent"].iloc[0]) is True

    p2 = make_test_paper(
        text="CRediT authorship contribution statement: Conceptualization: A.S., B.J.; Software: B.J."
    )
    p2["author"] = pd.DataFrame({"given": ["Alice", "Bob"], "family": ["Smith", "Jones"]})
    r2 = module_run(p2, "credit_check")
    assert r2["traffic_light"] == "green"
    assert int(r2["summary_table"]["n_authors_with_roles"].iloc[0]) == 2


def test_credit_check_inconsistencies_and_absence() -> None:
    p_miss = make_test_paper(
        text="Author contributions: Alice Smith: Conceptualization, Methodology. Charlie Brown: Validation."
    )
    p_miss["author"] = pd.DataFrame({"given": ["Alice", "Bob"], "family": ["Smith", "Jones"]})
    r_miss = module_run(p_miss, "credit_check")
    assert r_miss["traffic_light"] == "yellow"
    assert bool(r_miss["summary_table"]["consistent"].iloc[0]) is False
    assert int(r_miss["summary_table"]["n_authors_missing_roles"].iloc[0]) == 1
    assert int(r_miss["summary_table"]["n_credited_not_authors"].iloc[0]) == 1
    statuses = set(r_miss["table"]["status"].tolist())
    assert {"missing_role", "not_an_author"} <= statuses

    p_none = make_test_paper(text="This manuscript reports an experiment without roles.")
    p_none["author"] = pd.DataFrame({"given": ["Alice"], "family": ["Smith"]})
    r_none = module_run(p_none, "credit_check")
    assert r_none["traffic_light"] == "red"
    assert bool(r_none["summary_table"]["statement_found"].iloc[0]) is False


def test_repo_archival_info_and_archival_check() -> None:
    info = repo_archival_info(
        [
            "zenodo",
            "researchdata4tu",
            "psycharchives",
            "github",
            "figshare",
            "file_share",
            "osf",
            "osf",
        ],
        [
            "https://zenodo.org/records/12345",
            "https://data.4tu.nl/datasets/abcd",
            "https://psycharchives.org/handle/20.500.12034/1",
            "https://github.com/org/repo",
            "https://figshare.com/articles/dataset/1234",
            "https://drive.google.com/file/d/abc/view",
            "https://osf.io/abc12/",
            "https://osf.io/registrations/xyz99/",
        ],
    )
    assert info["governance"].tolist() == [
        "non_commercial",
        "non_commercial",
        "non_commercial",
        "commercial",
        "commercial",
        "commercial",
        "non_commercial",
        "non_commercial",
    ]
    assert info["archival"].tolist() == [True, True, True, False, True, False, False, True]

    p_green = make_test_paper(
        text="Data archived at https://zenodo.org/records/1234567 and "
        "https://doi.org/10.4121/6ec9e536-afd3-468a-9ca3-8a5b5ad3c199."
    )
    assert module_run(p_green, "archival_check")["traffic_light"] == "green"

    p_red = make_test_paper(
        text="Code is on https://github.com/user/proj and data on "
        "https://drive.google.com/file/d/abc123/view."
    )
    r_red = module_run(p_red, "archival_check")
    assert r_red["traffic_light"] == "red"
    assert int(r_red["summary_table"]["n_meets_standards"].iloc[0]) == 0

    p_mix = make_test_paper(
        text="Development code is at https://github.com/user/proj and archived at "
        "https://zenodo.org/records/999999."
    )
    r_mix = module_run(p_mix, "archival_check")
    assert r_mix["traffic_light"] == "yellow"
    assert int(r_mix["summary_table"]["n_meets_standards"].iloc[0]) == 1

    p_fig = make_test_paper(text="Data at https://figshare.com/articles/dataset/demo/123456.")
    assert (
        module_run(p_fig, "archival_check", require_non_commercial=True)["traffic_light"] == "red"
    )
    assert (
        module_run(p_fig, "archival_check", require_non_commercial=False)["traffic_light"]
        == "green"
    )

    p_empty = make_test_paper(text="No links in this short note.")
    assert module_run(p_empty, "archival_check")["traffic_light"] == "na"
