"""Tests for Step 6 modules: forensic_check, prereg_dates, author_screen, duplicate_text (#571)."""

from __future__ import annotations

import httpx
import pandas as pd
import respx

from metacheck import module_run
from metacheck import test_paper as make_test_paper


def test_forensic_check_grim_grimmer_debit_sd_range() -> None:
    p_ok = make_test_paper(text="Participants scored M = 3.00, SD = 0.47, N = 10 on the task.")
    r_ok = module_run(p_ok, "forensic_check")
    assert r_ok["traffic_light"] == "green"
    assert bool(r_ok["table"]["grim"].iloc[0]) is True
    assert bool(r_ok["table"]["grimmer"].iloc[0]) is True

    p_grim = make_test_paper(text="In the small group, M = 3.45, SD = 1.10, N = 12.")
    r_grim = module_run(p_grim, "forensic_check")
    assert r_grim["traffic_light"] == "yellow"
    assert bool(r_grim["table"]["grim"].iloc[0]) is False
    assert int(r_grim["summary_table"]["n_grim_failed"].iloc[0]) == 1

    p_grimmer = make_test_paper(text="Scores averaged M = 3.00, SD = 0.33, N = 10.")
    r_grimmer = module_run(p_grimmer, "forensic_check")
    assert r_grimmer["traffic_light"] == "yellow"
    assert bool(r_grimmer["table"]["grim"].iloc[0]) is True
    assert bool(r_grimmer["table"]["grimmer"].iloc[0]) is False

    p_deb_ok = make_test_paper(text="Binary accuracy was M = 0.50, SD = 0.53, N = 10.")
    assert bool(module_run(p_deb_ok, "forensic_check")["table"]["debit"].iloc[0]) is True

    p_deb_bad = make_test_paper(text="Binary accuracy was M = 0.50, SD = 0.12, N = 10.")
    r_deb_bad = module_run(p_deb_bad, "forensic_check")
    assert r_deb_bad["traffic_light"] == "yellow"
    assert bool(r_deb_bad["table"]["debit"].iloc[0]) is False

    p_sd = make_test_paper(text="Rated on a 1-5 Likert scale, M = 3.00, SD = 3.50, N = 50.")
    r_sd = module_run(p_sd, "forensic_check")
    assert r_sd["traffic_light"] == "yellow"
    assert bool(r_sd["table"]["sd_range"].iloc[0]) is False

    assert (
        module_run(make_test_paper(text="No descriptive stats here."), "forensic_check")[
            "traffic_light"
        ]
        == "na"
    )


def test_prereg_dates_timelines() -> None:
    p_pro = make_test_paper(
        text=[
            "Ethics approval was granted by the institutional review board on December 1, 2023.",
            "The study was preregistered on OSF on January 15, 2024.",
            "Data were collected between March 2024 and May 2024.",
        ]
    )
    r_pro = module_run(p_pro, "prereg_dates")
    assert r_pro["traffic_light"] == "green"
    assert r_pro["summary_table"]["timeline_status"].iloc[0] == "prospective"
    assert bool(r_pro["summary_table"]["ethics_after_data"].iloc[0]) is False

    p_retro = make_test_paper(
        text=[
            "Data were collected from January 1, 2024 to February 20, 2024.",
            "The study was preregistered on 2024-04-10.",
        ]
    )
    r_retro = module_run(p_retro, "prereg_dates")
    assert r_retro["traffic_light"] == "red"
    assert r_retro["summary_table"]["timeline_status"].iloc[0] == "retrospective_after"

    p_during = make_test_paper(
        text=[
            "Data were collected from January 1, 2024 to March 30, 2024.",
            "The protocol was preregistered on February 15, 2024.",
        ]
    )
    r_during = module_run(p_during, "prereg_dates")
    assert r_during["traffic_light"] == "yellow"
    assert r_during["summary_table"]["timeline_status"].iloc[0] == "retrospective_during"

    p_eth = make_test_paper(
        text=[
            "Data were collected in January 2024.",
            "Ethical approval was obtained in April 2024.",
        ]
    )
    r_eth = module_run(p_eth, "prereg_dates")
    assert r_eth["traffic_light"] == "yellow"
    assert bool(r_eth["summary_table"]["ethics_after_data"].iloc[0]) is True

    assert (
        module_run(make_test_paper(text="No dates here."), "prereg_dates")["traffic_light"] == "na"
    )


def test_author_screen_offline_and_online() -> None:
    p = make_test_paper(text="A short replication paper.")
    p["author"] = pd.DataFrame(
        {
            "given": ["Alice", "Bob"],
            "family": ["Smith", "Jones"],
            "orcid": ["0000-0001-2345-6789", None],
        }
    )

    assert module_run(p, "author_screen")["traffic_light"] == "na"

    rw_clean = pd.DataFrame(
        {
            "Author": ["Someone Else; Another Person"],
            "OriginalPaperDOI": ["10.1234/other"],
            "Title": ["Unrelated paper"],
            "RetractionNature": ["Retraction"],
        }
    )
    assert module_run(p, "author_screen", rw_authors=rw_clean)["traffic_light"] == "green"

    rw_hit = pd.DataFrame(
        {
            "Author": ["Alice Smith; Co Author"],
            "OriginalPaperDOI": ["10.1234/retracted"],
            "Title": ["Prior retracted study"],
            "RetractionNature": ["Retraction"],
        }
    )
    r_hit = module_run(p, "author_screen", rw_authors=rw_hit)
    assert r_hit["traffic_light"] == "yellow"
    assert r_hit["table"]["match_type"].iloc[0] == "name_only"
    assert "homonyms" in r_hit["summary_text"].lower()

    p_orc = make_test_paper(text="A paper.")
    p_orc["author"] = pd.DataFrame(
        {"given": ["Alice"], "family": ["Smith"], "orcid": ["0000-0001-2345-6789"]}
    )
    with respx.mock(assert_all_called=False) as mock:
        mock.get(url__regex=r"https://api\.openalex\.org/works.*").mock(
            return_value=httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "doi": "https://doi.org/10.1016/S0140-6736(97)11096-0",
                            "title": "Prior retracted work",
                        }
                    ]
                },
            )
        )
        r_oa = module_run(p_orc, "author_screen", online_lookup=True, check_pubpeer=False)
    assert r_oa["traffic_light"] == "yellow"
    assert r_oa["table"]["match_type"].iloc[0] == "orcid"
    assert r_oa["table"]["source"].iloc[0] == "retractionwatch"


def test_duplicate_text_internal_and_europe_pmc() -> None:
    p_clean = make_test_paper(
        text=[
            "Participants completed a computerized lexical decision task measuring reaction times across sixty English words.",
            "Statistical analyses were conducted using hierarchical Bayesian linear mixed effects models with weakly informative priors.",
        ]
    )
    r_clean = module_run(p_clean, "duplicate_text")
    assert r_clean["traffic_light"] == "green"
    assert int(r_clean["summary_table"]["n_internal_duplicates"].iloc[0]) == 0

    dup_sent = (
        "Participants completed a computerized lexical decision task measuring reaction times "
        "across sixty English words in a quiet room."
    )
    p_dup = make_test_paper(
        text=[
            dup_sent,
            "Statistical analyses were conducted using hierarchical Bayesian linear mixed effects models with weakly informative priors.",
            dup_sent,
        ]
    )
    r_dup = module_run(p_dup, "duplicate_text")
    assert r_dup["traffic_light"] == "yellow"
    assert int(r_dup["summary_table"]["n_internal_duplicates"].iloc[0]) == 1
    assert r_dup["table"]["match_type"].iloc[0] == "internal"
    assert float(r_dup["table"]["similarity"].iloc[0]) >= 0.99

    with respx.mock(assert_all_called=False) as mock:
        mock.get(url__regex=r"https://www\.ebi\.ac\.uk/europepmc/.*").mock(
            return_value=httpx.Response(
                200,
                json={
                    "resultList": {
                        "result": [
                            {
                                "doi": "10.9999/external.paper",
                                "title": "External Published Study",
                            }
                        ]
                    }
                },
            )
        )
        r_ext = module_run(p_clean, "duplicate_text", check_online=True, max_queries=1)
    assert r_ext["traffic_light"] == "yellow"
    assert int(r_ext["summary_table"]["n_external_matches"].iloc[0]) == 1
    assert r_ext["table"]["external_doi"].iloc[0] == "10.9999/external.paper"
