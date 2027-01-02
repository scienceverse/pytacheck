"""Whose deposit is each link? Port of metacheck's tests/testthat/test-repo-ownership.R (#634).

Offline: every test builds the link's text and the deposit's record by hand.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from metacheck._r import r_sorted  # noqa: F401 - imported for parity with the module
from metacheck.archives import ownership as own
from metacheck.archives.ownership import (
    _own_citations,
    _own_classify,
    _own_dep_type,
    _own_facts,
    _own_fam_keys,
    _own_in_ref_list,
    _own_key,
    _own_mark_publications,
    _own_names_author,
    _own_not_this,
    _own_org_match,
    _own_paper_facts,
    _own_people_author,
    _own_preprint_link,
    _own_prereg_reasons,
    _own_prereg_said,
    _own_preregistrations,
    _own_pub_reason,
    _own_reference_links,
    _own_title_names_repo,
    _repo_ownership,
    _repo_readme_from_listing,
    _repo_readme_text,
    _repo_readme_utf8,
)
from metacheck.papers.io import paper as empty_paper
from metacheck.utils import _meta_related

PF: dict[str, Any] = {
    "title": "Memory for faces in older adults and their caregivers",
    "doi": "10.1234/abcd.5678",
    "family": ["Smith", "Wonder", "Okafor"],
    "full": ["Anna Smith", "Ben Wonder", "Chidi Okafor"],
    "orcids": ["0000-0002-1825-0097"],
    "affiliations": ["Allen Institute for Neural Dynamics", "University of Glasgow"],
    "year": 2023,
    "date": dt.date(2023, 7, 1),
    "abstract": "",
}


def frame(**cols: Any) -> pd.DataFrame:
    r"""\`\`data.frame(...)\`\`: scalars recycled to the longest column."""
    n = max((len(v) for v in cols.values() if isinstance(v, list)), default=1)
    return pd.DataFrame({k: v if isinstance(v, list) else [v] * n for k, v in cols.items()})


def own1(pf: dict[str, Any] | None = None, **cols: Any) -> pd.DataFrame:
    return _repo_ownership(frame(**cols), PF if pf is None else pf)


def test_preprint_server_record_is_a_publication() -> None:
    x = own1(
        source="reference",
        repo_url="osf.io/v7xpg",
        repo_type="osf",
        ref_text="Beffara, B. (2019). A blind protocol for sequential analyses. PsyArXiv. https://doi.org/10.31234/osf.io/v7xpg",
        citing="We used custom-written scripts (Beffara, 2019).",
    )
    assert x["ownership"].tolist() == ["not_data"]
    assert x["ownership_group"].tolist() == ["not_data"]
    assert _own_preprint_link("osf.io/v7xpg", x["ref_text"].tolist()) == [True]
    assert _own_preprint_link("https://doi.org/10.1101/2020.01.01.123456") == [True]
    assert _own_preprint_link("https://osf.io/abcde", "Smith (2020). Data. OSF.") == [False]


def test_deposit_naming_the_papers_doi_is_own() -> None:
    x = own1(
        source="text",
        repo_url="https://doi.org/10.5281/zenodo.1",
        repo_type="zenodo",
        context="Data are at https://doi.org/10.5281/zenodo.1.",
        dep_related="isSupplementTo:https://doi.org/10.1234/abcd.5678",
        listed=True,
        n_files=4,
    )
    assert x["ownership"].tolist() == ["own_this"]


def test_deposit_of_another_paper_by_others() -> None:
    x = own1(
        source="text",
        repo_url="https://doi.org/10.5061/dryad.x",
        repo_type="dryad",
        context="We reanalysed the data of a published study (https://doi.org/10.5061/dryad.x).",
        dep_creators="Maria Garcia; Tom Lee",
        dep_related="primary_article:https://doi.org/10.9999/other.1",
        dep_type="Dataset",
        listed=True,
        n_files=5,
        has_data=True,
    )
    assert x["ownership"].tolist() == ["others_data"]
    assert x["ownership_group"].tolist() == ["others"]


def test_widely_used_tool_and_lab_account() -> None:
    x = own1(
        source="text",
        repo_url="https://github.com/crsh/papaja",
        repo_type="github",
        context="Analyses used papaja (https://github.com/crsh/papaja).",
        gh_stars="400",
        listed=True,
        n_files=50,
    )
    assert x["ownership"].tolist() == ["others_code"]
    y = own1(
        source="text",
        repo_url="https://github.com/WonderLab/facemem",
        repo_type="github",
        context="Code is at https://github.com/WonderLab/facemem.",
        gh_stars="400",
        listed=True,
        n_files=5,
    )
    assert y["ownership_group"].tolist() == ["own"]
    z = own1(
        source="text",
        repo_url="https://github.com/AllenNeuralDynamics/voxel",
        repo_type="github",
        context="Hardware was controlled with a library (https://github.com/AllenNeuralDynamics/voxel).",
        gh_stars="400",
        listed=True,
        n_files=50,
    )
    assert z["ownership_group"].tolist() == ["own"]


def test_data_available_from_the_creator() -> None:
    x = own1(
        source="reference",
        repo_url="https://doi.org/10.5281/zenodo.2",
        repo_type="zenodo",
        ref_text="Robert Koch-Institut. 7-Tage-Inzidenz der COVID-19-Faelle. Zenodo https://doi.org/10.5281/zenodo.2 (2024).",
        ref_year="2024",
        citing="The incidence data are available from the Robert Koch Institute [26].",
        dep_creators="Robert Koch-Institut",
        dep_type="Dataset",
        dep_date="2024-08-01",
        listed=True,
        n_files=4,
    )
    assert x["ownership"].tolist() == ["others_data"]
    # the same sentence without naming the source is the paper's own statement
    y = own1(
        source="reference",
        repo_url="https://doi.org/10.5281/zenodo.3",
        repo_type="zenodo",
        ref_text="Smith, A. Data for: memory for faces. Zenodo https://doi.org/10.5281/zenodo.3 (2023).",
        ref_authors="Smith, A",
        ref_year="2023",
        citing="All data are available on Zenodo [12].",
        dep_type="Dataset",
        listed=True,
        n_files=4,
    )
    assert y["ownership"].tolist() == ["own_this"]


def test_paper_without_title_or_doi() -> None:
    p = empty_paper("p1")
    p["info"] = pd.DataFrame(
        {"title": pd.Series([], dtype="string"), "doi": pd.Series([], dtype="string")}
    )
    f = _own_paper_facts(p)
    assert f["title"] is None and f["doi"] is None
    x = _repo_ownership(
        frame(
            source="text",
            repo_url="https://doi.org/10.5281/zenodo.1",
            repo_type="zenodo",
            context="Data are on Zenodo.",
            dep_related="isSupplementTo:10.1/x",
        ),
        f,
    )
    assert x["ownership_group"].tolist() == ["own"]


def test_an_institute_below_the_university_is_an_affiliation() -> None:
    p = empty_paper("p1")
    p["author"] = frame(author_id=[1, 2], given=["Anna", "Ben"], family=["Smith", "Wonder"])
    p["affiliation"] = pd.DataFrame(
        {
            "affiliation_id": [1, 2],
            "text": [
                "Donders Institute, Radboud University, Nijmegen, The Netherlands",
                "Karolinska Institutet, Stockholm, Sweden",
            ],
            "institution": ["Radboud University", "Karolinska Institutet"],
            "department": ["Donders Institute", None],
            "author_ids": [[1], [2]],
        }
    )
    f = _own_paper_facts(p)
    assert f["affiliations"] == [
        "Radboud University",
        "Karolinska Institutet",
        "Donders Institute",
    ]
    assert _own_org_match("Donders Institute", f["affiliations"]) is True
    # the city is no affiliation: this is another university
    assert _own_org_match("Stockholm University", f["affiliations"]) is False
    # a record that names only the institute that submitted it
    x = _repo_ownership(
        frame(
            source="text",
            repo_url="https://www.ncbi.nlm.nih.gov/bioproject/PRJNA1",
            repo_type="sra",
            context="The sequences are in PRJNA1.",
            dep_type="Dataset",
            dep_org="Donders Institute",
        ),
        f,
    )
    assert x["ownership_group"].tolist() == ["own"]


def test_empty_table_gets_the_columns() -> None:
    x = _repo_ownership(pd.DataFrame({"source": [], "repo_url": [], "repo_type": []}), PF)
    assert {"ownership", "ownership_group", "ownership_reason"} <= set(x.columns)
    assert len(x) == 0


def test_dep_type() -> None:
    assert _own_dep_type(
        ["zenodo", "zenodo", "zenodo", "figshare", "figshare", "dryad", "github"],
        ["publication", "software", "dataset", "journal contribution", "dataset", None, None],
        ["preprint", None, None, None, None, None, None],
    ) == ["Preprint", "Software", "Dataset", "JournalArticle", "Dataset", "Dataset", None]
    # InvenioRDM's combined types (#636)
    assert _own_dep_type(
        ["zenodo", "zenodo", "zenodo"], ["publication-article", "dataset", "image-figure"]
    ) == ["JournalArticle", "Dataset", "Image"]


def test_meta_related() -> None:
    assert (
        _meta_related(
            [
                {"relation": "isSupplementTo", "identifier": "10.1/a"},
                {"relation": "cites", "identifier": ""},
            ],
            "relation",
            "identifier",
        )
        == "isSupplementTo:10.1/a"
    )
    assert _meta_related(None, "relation", "identifier") is None


def test_own_facts_counts_files_and_reads_the_record() -> None:
    links = frame(
        paper_id="p1",
        repo_url=["https://osf.io/abcde", "https://github.com/a/b"],
        repo_type=["osf", "github"],
    )
    meta = frame(
        repo_url="https://github.com/a/b",
        title="a/b",
        creators="a",
        published="2020-01-02",
        stars=3,
        forks=0,
        readme="# b\ninstall.packages('b')",
    )
    files = frame(
        repo_url="https://github.com/a/b",
        file_name=["DESCRIPTION", "x.R"],
        file_path=["DESCRIPTION", "R/x.R"],
        data_type=["other", "code"],
    )
    od = frame(
        repo_url="https://osf.io/abcde",
        title="Faces",
        category="project",
        osf_type="nodes",
        creators="Anna Smith",
        published="2022-05-01",
    )
    x = _own_facts(empty_paper("p1"), links, meta, files, od)
    assert x["n_files"].tolist() == [0, 2]
    assert x["pkg_layout"].tolist() == [False, True]
    assert x["has_code"].tolist() == [False, True]
    assert x["osf_contributors"].tolist() == ["Anna Smith", pd.NA]
    # a code host's owner is not counted as the deposit's creators
    assert pd.isna(x["dep_creators"].iloc[1])
    assert x["dep_date"].tolist() == ["2022-05-01", "2020-01-02"]
    assert x["gh_stars"].tolist() == [pd.NA, "3"]
    # the OSF's family names and number of contributors (#682)
    od2 = frame(
        repo_url="https://osf.io/abcde",
        title="Faces",
        category="project",
        osf_type="nodes",
        creators="Anna van Smith",
        creator_families="van Smith",
        n_creators="12",
        published="2022-05-01",
    )
    y = _own_facts(empty_paper("p1"), links.iloc[[0]], None, None, od2)
    assert y["dep_creator_families"].tolist() == ["van Smith"]
    assert y["dep_n_creators"].tolist() == ["12"]


def test_readme_from_listing(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    def fake(url: str, n: int = 20000) -> str:
        asked.append(url)
        return "text"

    monkeypatch.setattr(own, "_repo_readme_text", fake)
    files = frame(
        path=["docs/README.md", "README.txt", "README.md", "R/x.R"],
        download_url=["u/docs", "u/txt", "u/md", "u/x"],
    )
    assert _repo_readme_from_listing(files) == "text"
    assert asked == ["u/md"]
    # GitLab's listing has the same columns; a repository without a README, or without a
    # listing, asks nothing
    assert _repo_readme_from_listing(files.iloc[[0, 3]]) is None
    assert _repo_readme_from_listing(None) is None
    assert asked == ["u/md"]


def test_readme_that_is_not_utf8_is_read_not_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Port of test-repo-ownership.R: 'a README that is not UTF-8 is read, not an error
    (medrxiv_metacheck#8)'."""
    import httpx

    from metacheck import http

    # "Code by M<fc>ller" in Latin-1
    latin1 = b"Code by M\xfcller"
    s = _repo_readme_utf8(latin1)
    assert s == "Code by M\u00fcller"
    assert s[:5] == "Code "
    # UTF-8 stays as it is
    utf8 = b"Code by M\xc3\xbcller"
    assert _repo_readme_utf8(utf8) == "Code by M\u00fcller"
    # UTF-8 cut in the middle of its last character: that character is dropped,
    # and the rest is not read as Latin-1
    cut = b"M\xc3\xbcller \xc3"
    assert _repo_readme_utf8(cut, cut=True) == "M\u00fcller "
    # Without cut=True, invalid UTF-8 falls back to Latin-1 and stays valid UTF-8
    fallback = _repo_readme_utf8(cut)
    assert fallback is not None
    fallback.encode("utf-8")
    assert _repo_readme_utf8(b"") == ""

    # End-to-end through _repo_readme_text at the 300 kB cut boundary
    big = b"a" * 299_999 + b"\xc3\xbc"
    monkeypatch.setattr(
        http,
        "request",
        lambda m, u, **k: httpx.Response(200, content=big, request=httpx.Request(m, u)),
    )
    assert _repo_readme_text("https://example.org/README.md", n=300_005) == "a" * 299_999
    monkeypatch.setattr(
        http,
        "request",
        lambda m, u, **k: httpx.Response(200, content=latin1, request=httpx.Request(m, u)),
    )
    assert _repo_readme_text("https://example.org/README.md") == "Code by M\u00fcller"


def _ref_paper(
    texts: list[str],
    sections: list[int],
    headers: list[str],
    types: list[str],
    bib: dict[str, Any],
    xref: dict[str, Any],
) -> Any:
    p = empty_paper("p1")
    n = len(texts)
    p["text"] = pd.DataFrame(
        {
            "text": texts,
            "text_id": list(range(1, n + 1)),
            "paragraph_id": list(range(1, n + 1)),
            "section_id": sections,
            "paper_id": ["p1"] * n,
        }
    )
    p["section"] = pd.DataFrame(
        {"section_id": list(range(1, len(headers) + 1)), "header": headers, "section_type": types}
    )
    p["bib"] = frame(**bib)
    p["xref"] = frame(**xref)
    return p


def test_reference_links_finds_deposits_cited_only_in_the_reference_list() -> None:
    p = _ref_paper(
        [
            "We used the data of Lee (2020).",
            "Our code is at https://github.com/a/b.",
            "Lee, T. (2020). Survey data. Zenodo. https://doi.org/10.5281/zenodo.123",
        ],
        [1, 1, 2],
        ["Methods", "References"],
        ["method", "references"],
        {
            "bib_id": "b1",
            "authors": "Lee, T",
            "year": "2020",
            "title": "Survey data",
            "doi": None,
            "text_id": 3,
        },
        {"xref_id": "b1", "xref_type": "bibr", "contents": "Lee (2020)", "text_id": 1},
    )
    r = _own_reference_links(p, exclude=["https://github.com/a/b"])
    assert len(r) == 1
    assert r["repo_type"].tolist() == ["zenodo"]
    assert r["citing"].tolist() == ["We used the data of Lee (2020)."]
    assert r["ref_authors"].tolist() == ["Lee, T"]


def test_doi_in_a_reference_and_as_a_link_is_one_deposit() -> None:
    k = _own_key(["10.6084/m9.figshare.29094266"])[0]
    assert _own_key(
        [
            "10.6084/m9.figshare.29094266",
            "https://doi.org/10.6084/M9.figshare.29094266",
            "doi.org/10.6084/m9.figshare.29094266/",
        ]
    ) == [k, k, k]
    assert k != _own_key(["10.6084/m9.figshare.c.8754103"])[0]
    p = _ref_paper(
        [
            "All scripts are available from Figshare [74].",
            "Yang S. 2025 IGPC. Figshare. (doi:10.6084/m9.figshare.29094266)",
        ],
        [1, 2],
        ["Data accessibility", "References"],
        ["availability", "references"],
        {
            "bib_id": "b74",
            "authors": "Yang, S",
            "year": "2025",
            "title": "",
            "doi": "10.6084/m9.figshare.29094266",
            "text_id": 2,
        },
        {"xref_id": "b74", "xref_type": "bibr", "contents": "[74]", "text_id": 1},
    )
    r = _own_reference_links(p)
    assert r["repo_url"].tolist() == ["https://doi.org/10.6084/m9.figshare.29094266"]
    # the lookup's record, under either form, marks the same row
    out = own1(
        source="reference", repo_url=r["repo_url"].tolist()[0], repo_type="figshare", context=None
    )
    assert _own_mark_publications(out, ["10.6084/m9.figshare.29094266"])["ownership"].tolist() == [
        "not_data"
    ]


def test_link_ignored_as_a_publication_is_not_a_deposit() -> None:
    out = own1(
        source="text",
        repo_url=["https://repo.example/handle/1/2", "https://osf.io/abcde"],
        repo_type=["dspace7", "osf"],
        context=["Our earlier paper.", "Data are at osf.io/abcde."],
    )
    m = _own_mark_publications(out, ["https://repo.example/handle/1/2"])
    assert m["ownership"].tolist() == ["not_data", out["ownership"].tolist()[1]]
    assert m["ownership_reason"].tolist()[0] == _own_pub_reason
    assert _own_mark_publications(out, []) is out


def test_reference_without_a_listing() -> None:
    # written as a deposit (a repository's name, a version): its authors decide
    x = own1(
        source="reference",
        repo_url="https://github.com/smithlab/facetool",
        repo_type="github",
        ref_text="Smith, A. & Lee, T. Facetool: a platform for face stimuli. GitHub repository, smithlab/facetool: v0.0.1 (2023).",
        ref_authors="Smith, A; Lee, T",
        ref_year="2023",
    )
    assert x["ownership_group"].tolist() == ["own"]
    y = own1(
        source="reference",
        repo_url="https://swh.example/x",
        repo_type="ckan",
        ref_text="Smith, A. 2023. Macroeco. swh:1:rev:3d0e. Software Heritage.",
        ref_authors="Smith, A",
        ref_year="2023",
    )
    assert y["ownership_group"].tolist() == ["own"]
    # an article's reference without such a mark is still a publication
    z = own1(
        source="reference",
        repo_url="https://data.example.org/dataset/x",
        repo_type="ckan",
        ref_text="Smith, A. (2023). Faces in memory. Journal of Memory, 12(3), 45-60.",
        ref_authors="Smith, A",
        ref_year="2023",
    )
    assert z["ownership"].tolist() == ["not_data"]
    # the link itself is no mark: every OSF link names the OSF
    w = own1(
        source="reference",
        repo_url="https://osf.io/5qkm3",
        repo_type="osf",
        ref_text="Smith, A. (2018). Word segmentation from text. Preprint. Retrieved from https://osf.io/5qkm3/",
        ref_authors="Smith, A",
        ref_year="2018",
    )
    assert w["ownership"].tolist() == ["not_data"]
    # an OSF project is a deposit whatever its category
    v = own1(
        source="reference",
        repo_url="https://osf.io/4g7fv",
        repo_type="osf",
        ref_text="Smith, A. (2016). Competitive reaction time task. https://doi.org/10.17605/OSF.IO/4G7FV",
        ref_authors="Smith, A",
        ref_year="2016",
        osf_type="nodes",
        osf_category="instrumentation",
    )
    assert v["ownership_group"].tolist() == ["own"]


def test_data_statement_in_the_reference_list() -> None:
    x = own1(
        source="reference",
        repo_url="https://doi.org/10.5061/dryad.abc",
        repo_type="dryad",
        ref_text="data is located in a permanent Dryad repository https://doi.org/10.5061/dryad.abc.",
        dep_type="Dataset",
        listed=False,
        n_files=0,
    )
    assert x["ownership"].tolist() == ["own_this"]
    assert x["ownership_reason"].tolist() == ["the reference is the paper's own data statement"]


def test_github_account_name() -> None:
    old: dict[str, Any] = {
        "source": "text",
        "repo_url": "https://github.com/AnWier/nanotool",
        "repo_type": "github",
        "context": "See more information in https://github.com/AnWier/nanotool.",
        "dep_date": "2018-01-01",
        "listed": True,
        "n_files": 40,
        "has_code": True,
    }
    assert own1(**old)["ownership"].tolist() == ["others_code"]
    assert own1(**old, gh_owner_name="Ben Wonder")["ownership"].tolist() == ["own_earlier_code"]
    assert own1(**old, gh_owner_name="Smith & Okafor Computational Lab")[
        "ownership_group"
    ].tolist() == ["own"]
    assert own1(**old, gh_owner_name="Maria Garcia")["ownership"].tolist() == ["others_code"]


def test_paper_facts_from_the_text() -> None:
    p = empty_paper("p1")
    p["info"] = frame(title="Selecting fitted models under epistemic uncertainty", doi=None)
    texts = [
        "Selecting fitted models under epistemic uncertainty Alexandre René 1,2,3 & André Longtin 3, 4, 5 Fitting models to data is important.",
        "Correspondence and requests for materials should be addressed to Maria Okafor.",
        "We thank the reviewers.",
    ]
    p["text"] = frame(
        text=texts, text_id=[1, 2, 3], paragraph_id=[1, 2, 3], section_id=1, paper_id="p1"
    )
    pf2 = _own_paper_facts(p)
    assert set(pf2["family"]) == {"René", "Longtin", "Okafor"}
    assert set(pf2["full"]) == {"Alexandre René", "André Longtin", "Maria Okafor"}
    # no names in the text: none made up
    p["text"] = frame(
        text=[
            "Selecting fitted models under epistemic uncertainty Fitting models to data is important.",
            "Correspondence should be addressed to the corresponding author.",
            "We thank the reviewers.",
        ],
        text_id=[1, 2, 3],
        paragraph_id=[1, 2, 3],
        section_id=1,
        paper_id="p1",
    )
    assert _own_paper_facts(p)["family"] == []


def test_reference_links_github_name_alone() -> None:
    p = _ref_paper(
        [
            "We used Prop3D [1].",
            "Draizen, E. J. Prop3D: a platform for protein structures. GitHub repository, bouralab/Prop3D: v0.0.1 (2024).",
        ],
        [1, 2],
        ["Methods", "References"],
        ["method", "references"],
        {
            "bib_id": "b1",
            "authors": "Draizen, E J",
            "year": "2024",
            "title": "Prop3D",
            "doi": None,
            "text_id": 2,
        },
        {"xref_id": "b1", "xref_type": "bibr", "contents": "1", "text_id": 1},
    )
    r = _own_reference_links(p)
    assert r["repo_url"].tolist() == ["https://github.com/bouralab/Prop3D"]
    # the same repository linked in the text is not looked up twice
    assert len(_own_reference_links(p, exclude=["http://github.com/bouralab/Prop3D"])) == 0


def test_family_names_with_particles() -> None:
    assert (
        _own_names_author("Marcel A.L.M. van Assen; Melissa Lewis", family=["Van Lissa"]) is False
    )
    assert _own_names_author("Melissa Lewis", family=["Van Lissa"]) is False
    assert _own_names_author("Marcel A.L.M. van Assen", family=["Van Lissa"]) is False
    assert _own_people_author("Marcel A.L.M. van Assen; Melissa Lewis", ["Van Lissa"]) is False
    assert _own_people_author("Melissa Lewis", ["Van Lissa"]) is False
    assert _own_people_author("Caspar J. van Lissa", ["Van Lissa"]) is True
    assert _own_people_author("Van Lissa, C.; Lee, T.", ["Van Lissa"]) is True
    assert _own_names_author("cjvanlissa", ["Van Lissa"], inside=True) is True
    assert _own_names_author("rbmvanaert", ["Van Aert"], inside=True) is True
    assert _own_people_author("Heene, M.", ["Moritz Heene"]) is True
    assert _own_people_author("Hecker, L.", ["Hecker -Orcid"]) is True
    assert _own_people_author("Przybylski, A.", ["Przybyl- Ski"]) is True
    assert _own_fam_keys(["Van 't Veer", "De Bruin", "Van Der"]) == ["veer", "bruin", "vander"]
    assert _own_people_author("Gabriel García Márquez", ["García Márquez"]) is True
    assert _own_people_author("García, G.", ["García Márquez"]) is True
    assert _own_people_author("García Lopez", ["García Márquez"]) is False
    assert _own_people_author("Smith AB; Lee C", ["Smith"]) is True
    assert _own_people_author("Lissa Brown", ["Van Lissa"], families="Brown") is False
    assert _own_names_author("Changes made", ["Chang"], inside=True) is True
    assert _own_names_author("Changes made", ["Chang"]) is False
    assert _own_people_author(None, ["Smith"]) is None


def test_old_osf_project_with_many_contributors() -> None:
    pf2 = dict(PF)
    pf2["family"] = ["Hoijtink", "De Bruin", "Duken", "Flores", "Frankenhuis", "Van Lissa"]
    pf2["full"] = ["Herbert Hoijtink", "Caspar J. Van Lissa"]
    pf2["year"] = 2025
    pf2["date"] = dt.date(2025, 7, 1)
    ten = (
        "Christopher Jon Anderson; Joanna Anderson; Marcel A.L.M. van Assen; Peter Raymond Attridge; "
        "Angela Attwood; Jordan Axt; Molly Babel; Melissa Lewis; Erica Baranski; Michael Barnett-Cowan"
    )
    row: dict[str, Any] = {
        "source": "text",
        "repo_url": "https://osf.io/ezcuj",
        "repo_type": "osf",
        "context": "The Reproducibility Project (https://osf.io/ezcuj) replicated 100 studies.",
        "osf_type": "nodes",
        "osf_category": "project",
        "dep_date": "2012-10-08",
        "dep_creators": ten,
        "osf_contributors": ten,
        "listed": True,
        "n_files": 1756,
        "has_data": True,
        "has_code": True,
    }

    def rpp(**kw: Any) -> pd.DataFrame:
        return own1(pf2, **{**row, **kw})

    x = rpp(
        dep_n_creators="270",
        dep_creator_families="Anderson; van Assen; Attridge; Attwood; Axt; Babel; Lewis; Baranski; Barnett-Cowan",
    )
    assert x["ownership"].tolist() == ["others_data"]
    assert x["ownership_reason"].tolist() == [
        "an OSF project more than 5 years older than the paper, without a paper author"
    ]
    assert rpp()["ownership"].tolist() == ["others_data"]
    y = rpp(
        dep_date="2025-01-01", dep_n_creators="30", context="Materials are at https://osf.io/ezcuj."
    )
    assert y["ownership"].tolist() == ["own_this"]
    z = rpp(
        dep_date="2025-01-01", dep_n_creators="10", context="Materials are at https://osf.io/ezcuj."
    )
    assert z["ownership"].tolist() == ["others_data"]
    w = rpp(
        dep_n_creators="270",
        osf_contributors=ten + " ; Caspar J. van Lissa",
        dep_creators=ten + " ; Caspar J. van Lissa",
    )
    assert w["ownership_group"].tolist() == ["own"]


def test_title_names_repo() -> None:
    def t(h: str, title: str) -> bool:
        return _own_title_names_repo([h], ["github"], title)[0]

    assert t(
        "https://github.com/vixen-project/vixen",
        "ViXeN: An open-source package for managing multimedia data",
    )
    assert t(
        "https://github.com/duke-malaria-collaboratory/bistro_pipeline",
        "bistro: An R package for vector bloodmeal identification",
    )
    assert t(
        "https://github.com/OpenFeeder/mechanics",
        "The OpenFeeder: A flexible automated RFID feeder",
    )
    assert not t("https://github.com/faircloth-lab/phyluce", "Phylogenomics of birds")
    assert not t("https://github.com/someone/data-analysis", "Data analysis of a bird study")
    assert _own_title_names_repo(
        ["https://doi.org/10.5281/zenodo.1"], ["zenodo"], "Zenodo data"
    ) == [False]
    pf = {
        "title": "ViXeN: An open-source package for managing multimedia data",
        "doi": "10.1111/2041-210X.12892",
        "family": ["Ramachandran"],
        "full": ["Prabhu Ramachandran"],
        "orcids": [],
        "affiliations": [],
        "year": 2018,
        "date": dt.date(2018, 1, 1),
        "abstract": "",
    }
    o = own1(
        pf,
        source="text",
        repo_url="https://github.com/vixen-project/vixen",
        repo_type="github",
        context="ViXeN is a tool available at https://github.com/vixen-project/vixen.",
        dep_date="2012-01-01",
    )
    assert o["ownership"].tolist() == ["own_this"]


def test_last_change_decides_earlier_work() -> None:
    pf = {
        "title": "Trait variation across a lineage of plants",
        "doi": "10.1111/1365-2745.12759",
        "family": ["Bentlage", "Smith"],
        "full": ["Bastian Bentlage", "Jo Smith"],
        "orcids": [],
        "affiliations": [],
        "year": 2017,
        "date": dt.date(2017, 5, 1),
        "abstract": "",
    }

    def o(updated: str | None) -> str:
        return own1(
            pf,
            source="text",
            repo_url="https://github.com/bastodian/Dimensions",
            repo_type="github",
            context="The data and pipelines supporting the transcriptomics results are on Github.",
            dep_date="2012-11-28",
            dep_updated=updated,
            gh_owner_name="Bastian Bentlage",
        )["ownership"].tolist()[0]

    assert o("2016-10-05") == "own_this"
    assert o("2013-01-05") == "own_earlier_code"
    assert o(None) == "own_earlier_code"


def test_citations_both_forms() -> None:
    from types import SimpleNamespace

    old = SimpleNamespace(
        xref=pd.DataFrame(
            {"xref_id": [2, 0, 5], "xref_type": ["bibr", "foot", "bibr"], "text_id": [4, 8, 9]}
        )
    )
    got = _own_citations(old)
    assert got["bib_id"].tolist() == [2, 5] and got["text_id"].tolist() == [4, 9]
    v12 = SimpleNamespace(
        xref=pd.DataFrame(
            {
                "xref_id": [1, 2, 3],
                "target_id": [7, 1, None],
                "xref_type": ["bib", "figure", "bib"],
                "text_id": [4, 8, 9],
            }
        )
    )
    got = _own_citations(v12)
    assert got["bib_id"].tolist() == [7] and got["text_id"].tolist() == [4]
    assert len(_own_citations(SimpleNamespace(xref=None))) == 0


def test_every_preprint_server_is_known() -> None:
    x = own1(
        source="text",
        repo_url="https://zenodo.org/records/123",
        repo_type="zenodo",
        dep_related=[
            "IsSupplementTo: 10.31234/osf.io/abcde",
            "IsSupplementTo: 10.35542/osf.io/abcde",
            "IsSupplementTo: 10.1016/j.cognition.2019.01.001",
        ],
        context="Data are at zenodo.",
    )
    assert x["ownership"].tolist() == ["own_this", "own_this", "others_data"]
    assert all(
        _own_preprint_link(
            [
                "https://doi.org/10.35542/osf.io/abcde",
                "https://doi.org/10.2139/ssrn.1234567",
                "https://doi.org/10.20944/preprints202001.0001.v1",
            ]
        )
    )
    assert all(
        _own_preprint_link(
            [
                "https://doi.org/10.31234/sb2cy_v1",
                "https://doi.org/10.26434/chemrxiv-2024-abcde",
                "https://doi.org/10.31223/X5ABCD",
                "https://doi.org/10.36227/techrxiv.1234567.v1",
                "https://doi.org/10.7287/peerj.preprints.1234v1",
            ]
        )
    )
    assert not any(
        _own_preprint_link(
            [
                "https://doi.org/10.1016/j.cognition.2019.01.001",
                "https://doi.org/10.17605/OSF.IO/ABCDE",
            ]
        )
    )
    assert _own_preprint_link(
        "https://osf.io/sb2cy", "Smith (2026). A study. PsyArXiv. https://doi.org/10.31234/sb2cy_v1"
    ) == [True]
    assert _own_preprint_link(
        "https://osf.io/sb2cy", "Smith (2026). Data. https://doi.org/10.17605/osf.io/sb2cy"
    ) == [False]


@pytest.mark.parametrize("fam", ["Smith", "Li", "Wu"])
def test_readme_accompanies_the_paper_with_a_short_family_name(fam: str) -> None:
    pf = {**PF, "family": [fam]}
    x = own1(
        pf,
        source="text",
        repo_url="https://github.com/someone/proj",
        repo_type="github",
        readme="This repository accompanies the paper. Run pip install -r requirements.txt first.",
        context="See https://github.com/someone/proj.",
    )
    assert x["ownership"].tolist() == ["own_this"]


def test_capital_letters_in_the_host() -> None:
    x = own1(
        source="text",
        repo_type="github",
        context="Code is at the link.",
        repo_url=["https://github.com/smith2023/tools", "https://GitHub.com/smith2023/tools"],
    )
    assert x["ownership_reason"].tolist()[1] == x["ownership_reason"].tolist()[0]
    assert x["ownership"].tolist()[1] == x["ownership"].tolist()[0]


def test_prereg_said() -> None:
    yes = [
        "The design and analysis of this study were pre-registered (https://osf.io/abcde).",
        "The study protocol can be accessed on the Open Science Framework.",
        "The hypotheses were preregistered prior to data collection: https://osf.io/abcde.",
    ]
    no = [
        "The preregistration, data and analysis code are available at https://osf.io/abcde.",
        "Materials and the preregistration: https://osf.io/abcde.",
        "This study was not preregistered; data are at https://osf.io/abcde.",
        "The study was not pre-registered (https://osf.io/abcde).",
        "See https://osf.io/abcde.",
        None,
    ]
    assert all(_own_prereg_said(yes))
    assert not any(_own_prereg_said(no))


def test_preregistrations() -> None:
    o = frame(
        paper_id="p1",
        source="text",
        repo_type="osf",
        repo_url=[
            "https://osf.io/reg01",
            "https://osf.io/reg02",
            "https://osf.io/reg03",
            "https://osf.io/proj4",
            "https://osf.io/proj5",
            "https://osf.io/reg06",
        ],
        osf_type=[
            "registrations",
            "registrations",
            "registrations",
            "nodes",
            "nodes",
            "registrations",
        ],
        osf_template=[
            "OSF Preregistration",
            "Open-Ended Registration",
            "Open-Ended Registration",
            None,
            None,
            "AsPredicted Preregistration",
        ],
        context=[
            "See https://osf.io/reg01.",
            "See https://osf.io/reg02.",
            "The study was preregistered (https://osf.io/reg03).",
            "The protocol is on https://osf.io/proj4.",
            "Data are on https://osf.io/proj5.",
            "Preregistration: https://osf.io/reg06.",
        ],
        ownership="own_this",
        ownership_group="own",
        ownership_reason="x",
    )
    files = frame(
        repo_url=["https://osf.io/reg01", "https://osf.io/par06"],
        file_name=["prereg.pdf", "data.csv"],
        data_type=["text", "data"],
    )
    r = _own_preregistrations(o, files, {"https://osf.io/reg06": "https://osf.io/par06"})
    assert r["ownership"].tolist() == [
        "preregistration",
        "own_this",
        "preregistration",
        "preregistration",
        "own_this",
        "own_this",
    ]
    assert r["ownership_group"].tolist()[0] == "not_data"
    assert [r["ownership_reason"].tolist()[i] for i in (0, 2)] == [
        _own_prereg_reasons["template"],
        _own_prereg_reasons["said"],
    ]
    # only the paper's own links in the text are looked at
    o2 = o.assign(ownership="others_data")
    assert _own_preregistrations(o2, files)["ownership"].tolist() == o2["ownership"].tolist()
    o3 = o.assign(source="reference")
    assert _own_preregistrations(o3, files)["ownership"].tolist() == o3["ownership"].tolist()


def test_not_this_sets_aside_a_preregistration() -> None:
    o = frame(
        paper_id="p1",
        source="text",
        repo_url=["https://osf.io/reg01", "https://osf.io/reg02", "https://osf.io/proj1"],
        ownership=["preregistration", "preregistration", "own_this"],
    )
    out = _own_not_this(
        o,
        {
            "https://osf.io/reg01": "https://osf.io/proj1",
            "https://osf.io/reg02": "https://osf.io/proj2",
        },
    )
    assert set(out["repo_url"]) == {
        "https://osf.io/reg01",
        "https://osf.io/reg02",
        "https://osf.io/proj2",
    }


def test_classify_orders_papers_as_split_does() -> None:
    x = frame(
        paper_id=["b", "a", "b"],
        source="text",
        repo_url=["https://osf.io/aaaaa", "https://osf.io/bbbbb", "https://osf.io/ccccc"],
        repo_type="osf",
    )
    out = _own_classify(None, x)
    assert out["paper_id"].tolist() == ["a", "b", "b"]


def test_own_keep_all_relabels_text_linked_deposits_for_standalone() -> None:
    from metacheck.archives.ownership import _own_keep_all

    own = frame(
        paper_id="p1",
        source=["text", "text", "text", "text", "text", "reference"],
        repo_url=[
            "https://github.com/org/tool",
            "https://zenodo.org/records/13136174",
            "https://osf.io/reg01",
            "https://zenodo.org/records/999",
            "https://osf.io/preprint",
            "https://github.com/other/ref",
        ],
        ownership=[
            "others_code",
            "own_earlier_data",
            "preregistration",
            "own_this",
            "not_data",
            "others_code",
        ],
        ownership_group=["others", "own", "not_data", "own", "not_data", "others"],
        ownership_reason=[
            "a tool by others",
            "earlier",
            "template",
            "this paper",
            "a publication",
            "ref by others",
        ],
    )
    kept = _own_keep_all(own)
    assert kept["ownership"].tolist() == [
        "own_this",
        "own_this",
        "own_this",
        "own_this",
        "not_data",
        "others_code",
    ]
    assert kept["ownership_group"].tolist() == ["own", "own", "own", "own", "not_data", "others"]
    assert kept["ownership_reason"].tolist()[:4] == ["checked on its own, without a paper"] * 4
    assert kept["ownership_reason"].tolist()[4:] == ["a publication", "ref by others"]
    assert len(_own_not_this(kept)) == 0
    assert len(_own_keep_all(own.iloc[0:0])) == 0


def test_repo_check_rejects_invalid_check_ownership_values() -> None:
    import metacheck as mc
    from metacheck.module import ModuleError, module_run

    p = mc.test_paper(["No repositories here."])
    for bad in (None, 1, "TRUE", [True, False]):
        with pytest.raises((ModuleError, ValueError), match="check_ownership"):
            module_run(p, "repo_check", local_only=True, check_ownership=bad)


def test_repo_check_check_ownership_false_keeps_repos_and_omits_whose_deposits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import metacheck as mc
    from metacheck.archives import github, ownership, zenodo
    from metacheck.module import module_run

    gh_url = "https://github.com/org/analysis-pkg"
    zn_url = "https://zenodo.org/records/13136174"
    p = mc.test_paper([f"{gh_url} {zn_url}"])
    p.info["title"] = "Unrelated Manuscript Title"

    def fake_gh_tree(url: str, **_: Any) -> dict[str, Any]:
        return {
            "gated": False,
            "files": pd.DataFrame(
                {
                    "repo": [url],
                    "name": ["run.R"],
                    "path": ["run.R"],
                    "download_url": [f"{url}/run.R"],
                    "size": [100.0],
                    "type": ["file"],
                }
            ),
            "license": "MIT",
            "info": {"owner": "org", "description": "analysis package"},
        }

    def fake_zn_info(urls: Any, **_: Any) -> pd.DataFrame:
        url_list = [urls] if isinstance(urls, str) else list(urls)
        return pd.DataFrame(
            {
                "zenodo_url": url_list,
                "zenodo_id": ["13136174"] * len(url_list),
                "doi": ["10.5281/zenodo.13136174"] * len(url_list),
                "license": ["CC-BY-4.0"] * len(url_list),
                "resource_type": ["dataset"] * len(url_list),
                "files": [
                    [{"key": "data.csv", "size": 200, "links": {"self": f"{u}/files/data.csv"}}]
                    for u in url_list
                ],
            }
        )

    def fake_own(paper: Any, links: pd.DataFrame, *_: Any, **__: Any) -> pd.DataFrame:
        return pd.DataFrame(
            {
                "paper_id": [paper.paper_id, paper.paper_id],
                "source": ["text", "text"],
                "repo_url": [gh_url, zn_url],
                "ownership": ["others_code", "others_data"],
                "ownership_group": ["others", "others"],
                "ownership_reason": ["tool by others", "unrelated record"],
            }
        )

    monkeypatch.setattr("metacheck.utils.online", lambda *a, **k: True)
    monkeypatch.setattr(github, "github_tree_files", fake_gh_tree)
    monkeypatch.setattr(github, "_github_owner_names", lambda owners, **_: [None] * len(owners))
    monkeypatch.setattr(ownership, "_repo_readme_from_listing", lambda *a, **k: None)
    monkeypatch.setattr(zenodo, "zenodo_info", fake_zn_info)
    monkeypatch.setattr(ownership, "_own_classify", fake_own)

    # Default check_ownership=True sets both deposits aside
    rc_true = module_run(p, "repo_check", references=False, peek_zips=False)
    assert len(rc_true["table"]) == 0
    assert len(rc_true["table_not_checked"]) == 2
    assert any("Whose Deposits" in str(x) for x in rc_true["report"])

    # Standalone check_ownership=False keeps both and omits Whose Deposits
    rc_false = module_run(p, "repo_check", references=False, peek_zips=False, check_ownership=False)
    assert len(rc_false["table"]) == 2
    assert set(rc_false["table"]["repo_url"]) == {gh_url, zn_url}
    assert len(rc_false["table_not_checked"]) == 0
    assert rc_false["ownership"]["ownership"].tolist() == ["own_this", "own_this"]
    assert rc_false["ownership"]["ownership_reason"].tolist() == [
        "checked on its own, without a paper",
        "checked on its own, without a paper",
    ]
    assert not any("Whose Deposits" in str(x) for x in rc_false["report"])


def test_repo_check_standalone_vs_paper_wording_for_cran(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import metacheck as mc
    from metacheck.archives import cran, ownership
    from metacheck.module import module_run

    cran_url = "https://CRAN.R-project.org/package=dplyr"
    p = mc.test_paper([cran_url], url=cran_url)

    def fake_cran_info(urls: Any, **_: Any) -> pd.DataFrame:
        url_list = [urls] if isinstance(urls, str) else list(urls)
        return pd.DataFrame(
            {
                "cran_url": url_list,
                "package": ["dplyr"] * len(url_list),
                "title": ["A Grammar of Data Manipulation"] * len(url_list),
                "authors": ["Hadley Wickham"] * len(url_list),
                "version": ["1.1.4"] * len(url_list),
                "publication_date": ["2023-11-17"] * len(url_list),
                "description": ["A fast, consistent tool."] * len(url_list),
                "doi": ["10.32614/CRAN.package.dplyr"] * len(url_list),
                "license": ["MIT"] * len(url_list),
                "error": [None] * len(url_list),
            }
        )

    monkeypatch.setattr("metacheck.utils.online", lambda *a, **k: True)
    monkeypatch.setattr(cran, "cran_info", fake_cran_info)
    monkeypatch.setattr(
        ownership,
        "_own_classify",
        lambda paper, x, *_, **__: pd.DataFrame(
            {
                "paper_id": [paper.paper_id],
                "source": ["text"],
                "repo_url": [cran_url],
                "repo_type": ["cran"],
                "ownership": ["others_code"],
                "ownership_group": ["others"],
                "ownership_reason": ["CRAN package by others"],
            }
        ),
    )

    rc = module_run(p, "repo_check", references=False, peek_zips=False, check_ownership=False)
    rep = " ".join(str(x) for x in rc["report"])
    assert "The paper's own R" not in rep
    assert "The paper's own R" not in rc["summary_text"]
    assert "This check includes an R package on CRAN" in rep
    assert "This check includes an R package on CRAN" in rc["summary_text"]
    assert "a package is not an analysis repository" in rep

    # With check_ownership=True and own_this: keeps the paper's wording
    monkeypatch.setattr(
        ownership,
        "_own_classify",
        lambda paper, x, *_, **__: pd.DataFrame(
            {
                "paper_id": [paper.paper_id],
                "source": ["text"],
                "repo_url": [cran_url],
                "repo_type": ["cran"],
                "ownership": ["own_this"],
                "ownership_group": ["own"],
                "ownership_reason": ["the authors' package"],
            }
        ),
    )
    rc_paper = module_run(p, "repo_check", references=False, peek_zips=False)
    rep2 = " ".join(str(x) for x in rc_paper["report"])
    assert "The paper's own R package is on CRAN" in rep2
    assert "a package is not the paper's analysis" in rep2
    assert "This check includes" not in rep2


def test_standalone_wording_nested_archive_path_and_file_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import re

    import metacheck as mc
    from metacheck.archives import github, osf, ownership, researchbox, seq
    from metacheck.archives import zip_peek as zp
    from metacheck.module import module_run
    from metacheck.report.file_tree import file_tree_block

    # 1. File tree: strips view_only query tokens, labels group_by_repo as repo N,
    # and accepts empty lists from JSON (#868)
    ft_tbl = pd.DataFrame(
        {
            "repo_url": ["https://osf.io/abcde/?view_only=SUPER_SECRET_TOKEN"],
            "file_path": ["data/results.csv"],
            "file_name": ["results.csv"],
            "data_type": ["data"],
        }
    )
    ft = file_tree_block(ft_tbl)
    assert ft is not None
    assert not any("SUPER_SECRET_TOKEN" in str(x) for x in ft)
    assert any("https://osf.io/abcde/" in str(x) for x in ft)

    grp_tbl = pd.DataFrame(
        {
            "repo_url": ["my_study", "my_study"],
            "file_name": ["a.csv", "b.csv"],
            "file_path": ["a.csv", "b.csv"],
            "data_type": ["data", "data"],
            "doc_role": [None, None],
            "group": ["ex2", "ex2"],
            "group_by_repo": [True, False],
        }
    )
    tree = str(file_tree_block(grp_tbl)[3])
    assert re.search(r"a\.csv\s+\U0001F4CA data\s+repo 2", tree)
    assert re.search(r"b\.csv\s+\U0001F4CA data\s+ex2", tree)

    expected = file_tree_block(ft_tbl)
    assert file_tree_block(ft_tbl, [], []) == expected

    # 2. Private ResearchBox box in standalone mode does not assume a public preprint
    rb_url = "https://researchbox.org/999"
    p_rb = mc.test_paper([rb_url], url=rb_url)

    def fake_rb(urls: Any, **_: Any) -> pd.DataFrame:
        url_list = [urls] if isinstance(urls, str) else list(urls)
        df = pd.DataFrame(
            {
                "rb_url": pd.Series([], dtype="string"),
                "name": pd.Series([], dtype="string"),
                "file_location": pd.Series([], dtype="string"),
                "size": pd.Series([], dtype="float64"),
                "isdir": pd.Series([], dtype="boolean"),
            }
        )
        df.attrs["failed"] = pd.DataFrame(
            {
                "rb_url": url_list,
                "name": [None] * len(url_list),
                "error": ["does not exist or is not public"] * len(url_list),
            }
        )
        return df

    monkeypatch.setattr("metacheck.utils.online", lambda *a, **k: True)
    monkeypatch.setattr(researchbox, "rbox_file_download", fake_rb)
    rc_rb = module_run(p_rb, "repo_check", references=False, peek_zips=False, check_ownership=False)
    rep_rb = " ".join(str(x) for x in rc_rb["report"])
    assert "As the preprint is public" not in rep_rb
    assert "As the preprint is public" not in rc_rb["summary_text"]
    assert "does not exist or is not public, so it could not be opened" in rep_rb

    # 3. Private OSF view-only project in standalone mode
    osf_vo_url = "https://osf.io/abcde/?view_only=SUPER_SECRET_TOKEN"
    p_osf_vo = mc.test_paper([osf_vo_url], url=osf_vo_url)
    monkeypatch.setattr(
        osf,
        "osf_info",
        lambda urls, **_: pd.DataFrame(
            {
                "osf_url": [osf_vo_url],
                "osf_id": ["abcde?view_only=SUPER_SECRET_TOKEN"],
                "osf_type": ["nodes"],
                "public": [False],
                "title": ["Private Study"],
                "category": ["project"],
                "kind": ["file"],
                "name": ["data.csv"],
                "path": ["data.csv"],
                "size": [100.0],
                "download_url": [
                    "https://files.osf.io/v1/resources/abcde/providers/osfstorage/data.csv"
                ],
                "filetype": ["data"],
            }
        ),
    )
    rc_osf_vo = module_run(
        p_osf_vo, "repo_check", references=False, peek_zips=False, check_ownership=False
    )
    rep_vo = " ".join(str(x) for x in rc_osf_vo["report"])
    assert "As the preprint is public" not in rep_vo
    assert "As the preprint is public" not in rc_osf_vo["summary_text"]
    assert "Make the OSF project public when you are ready to share it openly" in rep_vo
    assert (
        "Make the OSF project public when you are ready to share it openly"
        in rc_osf_vo["summary_text"]
    )

    # 4. Standalone sequence deposit propagates standalone flag into code_check
    script_dir = tmp_path / "seq_scripts"
    script_dir.mkdir()
    (script_dir / "run.R").write_text("df <- read.csv('counts_matrix.csv')\n", encoding="utf-8")
    p_seq_only = mc.test_paper(["GSE123456"])
    monkeypatch.setattr(
        seq,
        "seq_archive_info",
        lambda urls, **_: pd.DataFrame(
            {
                "repo_url": list(urls) if not isinstance(urls, str) else [urls],
                "accession": ["GSE123456"],
                "archive": ["GEO"],
                "title": ["RNA-seq"],
                "creators": ["Someone"],
            }
        ),
    )
    monkeypatch.setattr(
        seq,
        "seq_archive_size",
        lambda urls, **_: pd.DataFrame(
            {
                "repo_url": list(urls) if not isinstance(urls, str) else [urls],
                "units": [2],
                "unit": ["samples"],
                "bytes": [1024.0],
            }
        ),
    )
    rc_geo = module_run(
        p_seq_only, "repo_check", references=False, peek_zips=False, check_ownership=False
    )
    assert rc_geo["archive_deposits"].attrs.get("standalone") is True
    rc_seq = module_run(
        p_seq_only, "repo_check", local_path=str(script_dir), local_only=True, check_ownership=False
    )
    rc_seq.extras["archive_deposits"] = rc_geo["archive_deposits"]
    cc = module_run(rc_seq, "code_check", local_only=True)
    cc_rep = " ".join(str(x) for x in cc["report"])
    assert "The paper deposited raw data" not in cc_rep
    assert "The paper deposited raw data" not in cc["summary_text"]
    assert "This check includes raw data in GEO: GSE123456" in cc_rep

    # 5. HTTP-peeked nested archive preserves parent directory in archive_file_path
    gh_zip_url = "https://github.com/example/nested-zip"
    p_zip = mc.test_paper([gh_zip_url], url=gh_zip_url)
    monkeypatch.setattr(
        github,
        "github_tree_files",
        lambda url, **_: {
            "files": pd.DataFrame(
                {
                    "repo": [url],
                    "name": ["bundle.zip"],
                    "path": ["data/bundle.zip"],
                    "download_url": [f"{url}/raw/main/data/bundle.zip"],
                    "size": [500.0],
                    "type": ["file"],
                }
            ),
            "license": "MIT",
            "info": {"owner": "example", "description": "nested archive"},
        },
    )
    monkeypatch.setattr(github, "_github_owner_names", lambda owners, **_: [None] * len(owners))
    monkeypatch.setattr(ownership, "_repo_readme_from_listing", lambda *a, **k: None)
    monkeypatch.setattr(
        zp,
        "zip_peek",
        lambda url, **_: pd.DataFrame({"name": ["raw.csv"], "size": [123.0]}),
    )
    rc_zip = module_run(
        p_zip, "repo_check", references=False, peek_zips=True, check_ownership=False
    )
    assert len(rc_zip["table"]) == 1
    assert rc_zip["table"]["archive_file_path"].iloc[0] == "data/bundle.zip"
    assert rc_zip["table"]["archive_member"].iloc[0] == "raw.csv"


SPACY = {
    "source": "text",
    "repo_url": "https://doi.org/10.5281/zenodo.1212303",
    "repo_type": "zenodo",
    "context": "Zenodo. https://doi.org/10.5281/zenodo.1212303",
    "sections": "data_availability:References",
    "dep_title": "explosion/spaCy: v3.7.2",
    "dep_creators": "Ines Montani; Matthew Honnibal",
    "dep_type": "Software",
    "dep_related": "isSupplementTo:https://github.com/explosion/spaCy/tree/v3.7.2",
    "dep_date": "2022-10-16",
    "listed": True,
    "n_files": 1722,
    "has_code": True,
    "file_paper_words": 11,
}


def test_a_link_only_under_the_reference_lists_heading_is_a_reference() -> None:
    """a link that stands only under the reference list's heading is a reference (EdArXiv dbm8w_v1)

    spaCy's Zenodo record, cited as software: the conversion found no reference list and gave its
    lines the type of the data availability statement.
    """
    assert own1(**SPACY, pkg_layout=True)["ownership"].tolist() == ["others_code"]
    x = own1(**SPACY, pkg_layout=False)
    assert x["ownership_group"].tolist() == ["others"]
    assert x["ownership_reason"].tolist() == ["a link in the reference list, by others"]
    # the same link in the data availability statement as well is presented as the paper's own
    both = "data_availability:Data availability statement | data_availability:References"
    x = own1(**{**SPACY, "sections": both}, pkg_layout=False)
    assert x["ownership_group"].tolist() == ["own"]


@pytest.mark.parametrize(
    ("date", "ownership", "reason"),
    [
        (
            "2023-05-01",
            "own_this",
            "a link in the reference list by the authors, from about the paper's time",
        ),
        (None, "own_earlier_code", "an older link in the reference list by the authors"),
    ],
)
def test_the_authors_own_record_in_their_reference_list(
    date: str | None, ownership: str, reason: str
) -> None:
    x = own1(
        source="text",
        repo_url="https://doi.org/10.5281/zenodo.2",
        repo_type="zenodo",
        context="Zenodo. https://doi.org/10.5281/zenodo.2",
        sections="data_availability:7. References",
        dep_title="Analysis code",
        dep_creators="Smith, Anna",
        dep_type="Software",
        dep_date=date,
        listed=True,
        n_files=12,
        has_code=True,
    )
    assert x["ownership"].tolist() == [ownership]
    assert x["ownership_reason"].tolist() == [reason]


def test_in_ref_list() -> None:
    sections = [
        "references:References",
        "intro:Preferences of readers",
        "method:Method | references:Bibliography",
        None,
    ]
    assert _own_in_ref_list(sections) == [True, False, False, False]


@pytest.mark.parametrize(
    "heading",
    [
        *("References", "7. References", "VII. References", "R E F E R E N C E S"),
        *("Reference list", "References and Notes", "Bibliography", "Literature Cited"),
        # metacheck's rule misses these
        *("References cited", "REFERENCES:", "Cited references", "List of References"),
        *("6 | References", "6 | REFERENCES:", "Notes and references"),
        *("References.", "Literaturverzeichnis", "Referencias bibliográficas", "参考文献"),
    ],
)
def test_headings_of_a_reference_list(heading: str) -> None:
    assert _own_in_ref_list([f"data_availability:{heading}"]) == [True]
    assert _own_in_ref_list([f"other:{heading} | NA:{heading}"]) == [True]
    assert _own_in_ref_list([f"other:{heading} | results:3 | Results"]) == [False]


@pytest.mark.parametrize(
    "heading",
    ["Leadership preferences", "Reference group", "Data: references to code", ""],
)
def test_headings_that_only_hold_the_word(heading: str) -> None:
    assert _own_in_ref_list([f"method:{heading}"]) == [False]


def test_zenodos_copy_of_a_github_release_by_others() -> None:
    """Zenodo's copy of a GitHub release by others is others' code, unless presented as the paper's
    own"""

    def release(context: str, sections: str) -> pd.DataFrame:
        return own1(
            source="text",
            repo_url="https://doi.org/10.5281/zenodo.7199437",
            repo_type="zenodo",
            context=context,
            sections=sections,
            dep_title="rspeer/wordfreq: v3.0",
            dep_creators="Robyn Speer",
            dep_type="Software",
            dep_date="2022-09-26",
            dep_related="isSupplementTo:https://github.com/rspeer/wordfreq/tree/v3.0.2",
            listed=True,
            n_files=98,
            has_code=True,
            file_paper_words=4,
        )

    x = release(
        "Word frequencies came with wordfreq (https://doi.org/10.5281/zenodo.7199437).",
        "method:Method",
    )
    assert x["ownership"].tolist() == ["others_code"]
    x = release(
        "Our code is available at https://doi.org/10.5281/zenodo.7199437.",
        "data_availability:Data availability",
    )
    assert x["ownership_group"].tolist() == ["own"]


def test_a_reverse_match_needs_evidence_for_this_paper() -> None:
    """A deposit only DataCite links to the paper (#786)."""
    x = own1(
        source="datacite",
        repo_type="dryad",
        repo_url="https://doi.org/10.5061/dryad.x",
        dep_creators=["B Smith", None, None, None, None],
        dep_date=["2050-01-01", None, None, None, None],
        dep_title=[None, None, PF["title"], None, PF["title"]],
        readme=[None, "This accompanies the paper.", None, "Cites 10.1234/abcd.56789", None],
        dep_related=[
            None,
            "article:10.1234/abcd.5678",
            "primary_article:10.5555/other",
            None,
            None,
        ],
    )
    assert x["ownership"].tolist() == [
        "unconfirmed",
        "unconfirmed",
        "others_data",
        "unconfirmed",
        "own_this",
    ]


def test_general_words_and_citations_do_not_outweigh_another_primary_article() -> None:
    x = own1(
        source="datacite",
        repo_type=["osf", "github", "zenodo"],
        repo_url=[
            "https://osf.io/abcde",
            "https://github.com/lab/test",
            "https://doi.org/10.5281/zenodo.1",
        ],
        dep_creators=[None, None, "Anna Smith"],
        dep_date="2023-01-01",
        dep_description=["Data for the paper", None, None],
        readme=[None, "Code to reproduce the study", None],
        dep_related=[None, None, "isSupplementTo:10.5555/other | isCitedBy:10.1234/abcd.5678"],
    )
    assert x["ownership"].tolist() == ["unconfirmed", "others_code", "own_earlier_data"]


def test_a_preprint_does_not_displace_the_primary_article() -> None:
    x = own1(
        source="datacite",
        repo_type="zenodo",
        repo_url="https://doi.org/10.5281/zenodo.5",
        dep_related=[
            "IsSupplementTo:10.1101/preprint | IsSupplementTo:10.1234/abcd.5678",
            "IsSupplementTo:10.1101/preprint | IsCitedBy:10.1234/abcd.5678",
            "IsSupplementTo:10.1234/abcd.5678 | IsSupplementTo:10.2222/other",
        ],
    )
    assert x["ownership"].tolist() == ["own_this", "unconfirmed", "unconfirmed"]
