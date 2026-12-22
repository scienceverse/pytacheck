"""Port of metacheck's tests/testthat/test-archive-registry.R (#755, #660)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pandas as pd
import pytest

from metacheck.archives import registry as rg
from metacheck.archives.registry import registry_links
from metacheck.papers import paper_id
from metacheck.papers.io import test_paper as make_paper
from metacheck.papers.model import PaperList


@pytest.fixture
def local_registry() -> Iterator[pd.DataFrame]:
    """A small list of the shape of the real one (helper-registry.R), in place of it while the
    test runs, so that the tests do not change when the list is refreshed."""
    tbl = pd.DataFrame(
        {
            "id": ["r3d1", "r3d2", "r3d3", "r3d4"],
            "name": [
                "RCSB Protein Data Bank",
                "Cambridge Structural Database",
                "UK Data Service",
                "Example Service",
            ],
            "url": [
                "https://www.rcsb.org/",
                "https://www.ccdc.cam.ac.uk/solutions/software/csd/",
                "https://ukdataservice.ac.uk/",
                "https://www.example.edu/data",
            ],
            "host": ["rcsb.org", "ccdc.cam.ac.uk", "ukdataservice.ac.uk", "example.edu"],
            "path": [None, "/solutions/software/csd", None, "/data"],
            "names": [
                "RCSB Protein Data Bank|Protein Data Bank|RCSB PDB",
                "Cambridge Structural Database|CCDC",
                "UK Data Service|UKDS",
                None,
            ],
            "access": ["open", "open|restricted", "restricted", "open"],
            "type": ["disciplinary"] * 4,
        },
        dtype="string",
    )
    saved = dict(rg._REGISTRY_CACHE)
    rg._REGISTRY_CACHE.clear()
    rg._REGISTRY_CACHE["table"] = tbl
    try:
        yield tbl
    finally:
        rg._REGISTRY_CACHE.clear()
        rg._REGISTRY_CACHE.update(saved)


def test_finds_a_repository_by_its_link_the_host_a_subdomain_and_a_path(local_registry) -> None:
    p = make_paper(
        [
            "Coordinates are at https://www.rcsb.org/structure/6JNX.",
            "See https://files.rcsb.org/download/6JNX.pdb.",
            "The structure is at https://www.ccdc.cam.ac.uk/solutions/software/csd/entry/1.",
            "The university is at https://www.example.edu/about and the data at "
            "https://example.edu/data/12.",
        ],
        [
            "https://www.rcsb.org/structure/6JNX",
            "https://files.rcsb.org/download/6JNX.pdb",
            "https://www.ccdc.cam.ac.uk/solutions/software/csd/entry/1",
            "https://www.example.edu/about",
            "https://example.edu/data/12",
        ],
    )
    links = registry_links(p)
    # one row per repository, the first link of each
    assert links["registry_name"].tolist() == [
        "RCSB Protein Data Bank",
        "Cambridge Structural Database",
        "Example Service",
    ]
    assert links["href"].tolist() == [
        "https://www.rcsb.org/structure/6JNX",
        "https://www.ccdc.cam.ac.uk/solutions/software/csd/entry/1",
        "https://example.edu/data/12",
    ]
    assert not links["named"].any()
    assert links["repo_type"].tolist() == ["registry"] * 3
    # a link elsewhere on a site whose repository is a part of it is no deposit
    assert "https://www.example.edu/about" not in links["href"].tolist()
    other = registry_links(make_paper(None, ["https://www.ccdc.cam.ac.uk/"]))
    assert "https://www.ccdc.cam.ac.uk/" not in other["href"].tolist()
    assert len(registry_links(make_paper(["No repository here."]))) == 0


def test_finds_a_repository_by_its_name_with_an_abbreviation_only_in_capitals(
    local_registry,
) -> None:
    p = make_paper(
        [
            "Atomic coordinates have been deposited in the Protein Data Bank under 6JNX.",
            "The data are available from the UK Data Service (study 8000).",
            "the pdb file was converted with a script.",
            "Crystal data are in the CCDC.",
            "We thank the ccdc team for help.",
        ]
    )
    links = registry_links(p)
    assert links["named"].all()
    # in the order of the sentences
    assert links["registry_name"].tolist() == [
        "RCSB Protein Data Bank",
        "UK Data Service",
        "Cambridge Structural Database",
    ]
    # the repository's address stands in for the link, and the sentence is kept
    pdb = links[links["registry_name"] == "RCSB Protein Data Bank"]
    assert pdb["href"].tolist() == ["https://www.rcsb.org/"]
    assert links["text_id"].tolist() == [1, 2, 4]
    assert pd.isna(links["link"].iloc[0])
    # a name of several words whatever its capitals
    low = registry_links(make_paper(["deposited in the protein data bank."]))
    assert low["registry_name"].tolist() == ["RCSB Protein Data Bank"]
    # a repository without a name that counts is found by its link only
    assert len(registry_links(make_paper(["Data are at the Example Service."]))) == 0


def test_a_link_and_the_name_of_one_repository_give_one_row_the_link_first(
    local_registry,
) -> None:
    p = make_paper(
        ["Coordinates are in the Protein Data Bank (https://www.rcsb.org/structure/6JNX)."],
        ["https://www.rcsb.org/structure/6JNX"],
    )
    links = registry_links(p)
    assert len(links) == 1
    assert not links["named"].iloc[0]
    assert links["href"].tolist() == ["https://www.rcsb.org/structure/6JNX"]
    assert links["access"].tolist() == ["open"]


def test_works_on_a_paper_list_and_gives_each_paper_its_rows(local_registry) -> None:
    p1 = make_paper(["Coordinates are in the Protein Data Bank."])
    p2 = make_paper(["Nothing here."])
    p3 = make_paper(["Data are at the UK Data Service."])
    links = registry_links(PaperList([p1, p2, p3]))
    assert links["paper_id"].tolist() == [paper_id(p1)[0], paper_id(p3)[0]]
    assert links["registry_name"].tolist() == ["RCSB Protein Data Bank", "UK Data Service"]
    with pytest.raises(Exception):  # noqa: B017 - any error, as R stops
        registry_links("bad_arg")


def test_the_real_list_holds_the_repositories_755_missed() -> None:
    import re

    reg = rg._repo_registry()
    assert len(reg) > 1000
    assert {"id", "name", "url", "host", "path", "names", "access"} <= set(reg.columns)
    names = [n for v in reg["names"].dropna() for n in str(v).split("|")]
    # (PDB, three letters, is added by hand, #857)
    one_word = [n for n in names if " " not in n and n != "PDB"]
    # an abbreviation has two capitals or a digit, and four characters or more
    assert all(len(n) >= 4 for n in one_word)
    assert all(len(re.sub("[^A-Z]", "", n)) >= 2 or re.search("[0-9]", n) for n in one_word)
    for w in (
        "Protein Data Bank",
        "Cambridge Crystallographic Data Centre",
        "ClinVar",
        "ProteomeXchange",
        "GenBank",
    ):
        assert any(w in n for n in names), w
    # the repositories other finders read are not on it
    assert (
        not reg["host"]
        .isin(["osf.io", "zenodo.org", "github.com", "figshare.com", "datadryad.org"])
        .any()
    )
    # a name such as "NA" is a name, not a missing value
    assert reg["id"].notna().all()


def test_protein_data_bank_and_pdb_count_as_repository_sharing() -> None:
    """Port of upstream #857 test in test-archive-registry.R."""
    from metacheck.module import module_run

    def shared(text: str) -> Any:
        return (
            module_run(make_paper([text]), "open_practices").summary_table["data_sharing"].iloc[0]
        )

    for sentence in (
        "The data have been deposited in the Protein Data Bank.",
        "All data are available at the Protein Data Bank under accession 7XYZ.",
        "The data have been deposited in the PDB under accession code 7XYZ.",
    ):
        assert shared(sentence) == "repository", sentence
        assert registry_links(make_paper([sentence]))["registry_name"].tolist() == [
            "Worldwide Protein Data Bank"
        ]
    # a longer name still gives its own repository, and only that one
    r = registry_links(make_paper(["The data have been deposited in the RCSB Protein Data Bank."]))
    assert r["registry_name"].tolist() == ["RCSB Protein Data Bank"]
    # reusing a structure is not sharing, and lowercase "pdb" is no name
    assert pd.isna(shared("Structures were downloaded from the Protein Data Bank."))
    assert (
        len(registry_links(make_paper(["Models were saved in the pdb file format and deposited."])))
        == 0
    )
