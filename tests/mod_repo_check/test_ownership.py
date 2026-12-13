"""Whose deposit is each link? Port of metacheck's tests/testthat/test-repo-ownership.R (#634).

Offline: every test builds the link's text and the deposit's record by hand.
"""

from __future__ import annotations

import datetime as dt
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
    _own_key,
    _own_mark_publications,
    _own_names_author,
    _own_not_this,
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
