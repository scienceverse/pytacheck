"""Port of the #755 block of metacheck's tests/testthat/test-module-open-practices.R:
open_practices counts a repository registered at re3data, named or linked, as sharing in a
repository."""

from __future__ import annotations

from collections.abc import Iterator, Sequence

import pandas as pd
import pytest

import metacheck as pc
from metacheck.archives import registry as rg

DOI = "10.1371/journal.pbio.3001234"


@pytest.fixture
def local_registry() -> Iterator[pd.DataFrame]:
    """The small list of helper-registry.R's ``local_registry()``, in place of the real one
    while the test runs (as in tests/archives_services/test_registry.py)."""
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


def _with_doi(p: pc.Paper) -> pc.Paper:
    info = p.info.copy()
    info["doi"] = pd.array([DOI], dtype="string")
    p.info = info
    return p


def own(text: str, url: Sequence[str] = ()) -> pc.ModuleOutput:
    return pc.module_run(_with_doi(pc.test_paper([text], url=url)), "open_practices")


def data_open(mo: pc.ModuleOutput) -> bool:
    return bool(mo.summary_table["data_open"].iloc[0])


def test_a_named_repository_counts_as_sharing_in_a_repository(local_registry) -> None:
    # named: before, only the words of the module's own list counted
    mo = own(
        "Atomic coordinates and structure factors have been deposited in the Protein Data Bank "
        "under accession codes 6JNX and 6JNY."
    )
    assert data_open(mo)
    assert mo.summary_table["data_sharing"].iloc[0] == "repository"
    # named by an abbreviation, with its capitals
    assert data_open(own("Crystallographic data have been deposited with the CCDC under 1234567."))


def test_a_linked_repository_on_a_host_no_other_finder_reads(local_registry) -> None:
    mo = own(
        "Data are available at https://www.rcsb.org/structure/6JNX.",
        url=["https://www.rcsb.org/structure/6JNX"],
    )
    assert data_open(mo)
    assert mo.summary_table["data_sharing"].iloc[0] == "repository"


def test_the_statement_decides_a_deposit_named_in_it_is_a_repository(local_registry) -> None:
    p = pc.test_paper(
        [
            "Data availability",
            "Data supporting the findings are available from the corresponding author upon "
            "reasonable request. Atomic coordinates have been deposited in the Protein Data Bank "
            "under 6JNX.",
        ]
    )
    se = p.section.copy()
    se["section_type"] = "data_availability"
    p.section = se
    mo = pc.module_run(_with_doi(p), "open_practices")
    assert mo.summary_table["data_statement_kind"].iloc[0] == "repository"
    assert data_open(mo)
    assert mo.traffic_light != "red"


def test_without_a_repository_or_with_its_data_used_it_is_not_shared(local_registry) -> None:
    # a sentence without a repository is as before
    assert not data_open(own("Data are available from the authors upon reasonable request."))
    # a named repository counts when the data were put there, not when the authors used its data
    assert not data_open(own("Figures contain a base map and data from the Protein Data Bank."))
    assert not data_open(own("Structures were obtained from the Protein Data Bank."))
    assert data_open(own("Structures are available at the Protein Data Bank under 6JNX."))
