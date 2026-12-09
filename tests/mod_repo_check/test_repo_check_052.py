"""repo_check tests of metacheck 0.5.2 (test-module-repo_check.R, test-file-share.R).

Ported with the same stand-ins as metacheck's tests, with the ownership engine connected to
repo_check (metacheck #634): the authors' own archive and CRAN deposits are listed
(`archive_deposits`, `*_own_n`, their report blocks), and a preregistration is not checked as the
paper's deposit (#747).
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

import metacheck as pc
from metacheck.papers.model import Paper
from tests.mod_repo_check.parity_support import mocked

pytestmark = pytest.mark.filterwarnings("ignore::UserWarning")


def _run(paper: Any, **kwargs: Any) -> pc.ModuleOutput:
    with mocked():
        return pc.module_run(paper, "repo_check", **kwargs)


def _report(mo: pc.ModuleOutput) -> str:
    return " ".join(str(x) for x in _all_blocks(mo.report))


def _summary(mo: pc.ModuleOutput) -> str:
    s = mo.summary_text
    return " ".join(s) if isinstance(s, list) else str(s)


# -- E-11: an archive or CRAN deposit beside the publisher's supplementary files ------------

DOI_URL = "https://doi.org/10.1371/journal.pbio.0000001"


@pytest.fixture
def supplement(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, bool]]:
    """Stand in for ``supplement_files()``: one supplementary file (S1_Data.csv), or none."""
    from metacheck.archives import cran, seq, supplements

    state = {"with_supp": True}

    def files(paper: Any, lookup: bool = True, cache: bool = False) -> pd.DataFrame:
        supp = pd.DataFrame(
            {
                "paper_id": [paper.paper_id],
                "repo_url": [DOI_URL],
                "file_name": ["S1_Data.csv"],
                "file_path": ["S1_Data.csv"],
                "file_url": [DOI_URL + ".s001"],
                "file_size": [1000.0],
                "label": ["S1 Data"],
                "caption": ["Raw counts"],
                "source": ["address in the XML"],
                "page_url": [DOI_URL],
                "holds": [None],
            }
        )
        return supp if state["with_supp"] else supp.iloc[0:0]

    def seq_info(urls: Any, *args: Any, **kwargs: Any) -> pd.DataFrame:
        urls = [urls] if isinstance(urls, str) else list(urls)
        return pd.DataFrame(
            {
                "seq_url": urls,
                "accession": ["GSE149523"] * len(urls),
                "repo_type": ["geo"] * len(urls),
                "title": ["Leaf fungal microbiome"] * len(urls),
                "creators": ["Acer Vanwallendael; David Lowry"] * len(urls),
                "organisation": ["Michigan State University"] * len(urls),
                "publication_date": ["2021-05-10"] * len(urls),
                "description": ["Sequencing of leaf samples"] * len(urls),
                "resource_type": ["Dataset"] * len(urls),
                "related": [None] * len(urls),
                "error": [None] * len(urls),
            }
        )

    def cran_info(urls: Any, *args: Any, **kwargs: Any) -> pd.DataFrame:
        urls = [urls] if isinstance(urls, str) else list(urls)
        return pd.DataFrame(
            {
                "cran_url": urls,
                "package": ["leafmicro"] * len(urls),
                "title": ["Leaf Microbiome Tools"] * len(urls),
                "creators": ["Acer Vanwallendael; David Lowry"] * len(urls),
                "version": ["1.0.0"] * len(urls),
                "publication_date": ["2021-05-10"] * len(urls),
                "error": [None] * len(urls),
            }
        )

    # the archive and CRAN records are found (R's test mocks seq_archive_info() and
    # cran_info() too): a deposit without a listing error and without files
    monkeypatch.setattr(supplements, "supplement_files", files)
    monkeypatch.setattr(seq, "seq_archive_info", seq_info)
    monkeypatch.setattr(cran, "cran_info", cran_info)
    yield state


def _supp_paper(text: str) -> Paper:
    p = pc.test_paper([text])
    p.info["doi"] = "10.1371/journal.pbio.0000001"
    p.info["title"] = "Host genotype controls ecological change in the leaf fungal microbiome"
    # the authors, whose names the archive and CRAN records give (R's test sets them too)
    p.author = pd.DataFrame(
        {
            "paper_id": [p.paper_id] * 2,
            "author_id": [1, 2],
            "family": ["Vanwallendael", "Lowry"],
            "given": ["Acer", "David"],
        }
    )
    return p


@pytest.mark.parametrize("with_supp", [True, False])
def test_an_archive_deposit_beside_the_publishers_supplementary_files_is_listed(
    supplement: dict[str, bool], with_supp: bool
) -> None:
    # R: "an archive or CRAN deposit beside the publisher's supplementary files is listed (E-11)"
    supplement["with_supp"] = with_supp
    geo = _supp_paper(
        "Data availability. Our sequencing data have been deposited in GEO under accession "
        "GSE149523."
    )
    mo = _run(geo, references=False, peek_zips=False)
    st = mo.summary_table
    assert st["archive_own_n"].tolist() == [1]
    assert st["supplement_n"].tolist() == [int(with_supp)]
    assert st["repo_n"].tolist() == [0]
    assert mo.archive_deposits["accession"].tolist() == ["GSE149523"]
    assert "Sequence and expression archives" in _report(mo)
    # the GEO deposit is listed: not the no-repository result
    assert "We found no links to repositories" not in _report(mo)
    assert "GEO: GSE149523" in _summary(mo)
    assert mo.traffic_light == "na"
    if with_supp:
        assert "Supplementary files hosted by the publisher" in _report(mo)
        assert mo.supplement_files["file_name"].tolist() == ["S1_Data.csv"]
        assert "S1_Data.csv" in mo.table["file_name"].tolist()


def test_a_cran_package_beside_the_publishers_supplementary_files_is_listed(
    supplement: dict[str, bool],
) -> None:
    cran = _supp_paper(
        "We developed the R package leafmicro, available at "
        "https://CRAN.R-project.org/package=leafmicro."
    )
    mo = _run(cran, references=False, peek_zips=False)
    assert mo.summary_table["cran_own_n"].tolist() == [1]
    assert mo.summary_table["supplement_n"].tolist() == [1]
    assert "R packages on CRAN" in _report(mo)
    assert "We found no links to repositories" not in _report(mo)
    assert "Supplementary files hosted by the publisher" in _report(mo)


# -- #747: a preregistration is not the paper's deposit --------------------------------------


def _reg_mock(file: str, ftype: str) -> Any:
    """Stand in for ``osf_info()``: a registration under a preregistration template, one file."""

    def info(osf_url: str, *args: Any, **kwargs: Any) -> pd.DataFrame:
        return pd.DataFrame(
            {
                "osf_url": [osf_url] * 2,
                "osf_id": ["abcde", "f1"],
                "osf_type": ["registrations", "files"],
                "parent": [None, None],
                "kind": [None, "file"],
                "public": pd.array([True, True], dtype="boolean"),
                "name": ["Hypotheses of the study", file],
                "path": [None, f"/{file}"],
                "download_url": [None, "https://osf.io/download/f1"],
                "size": [None, 10.0],
                "filetype": [None, ftype],
                "provider": [None, "osfstorage"],
                "template": ["OSF Preregistration", None],
            }
        )

    return info


def test_repo_check_does_not_check_a_preregistration_as_the_papers_deposit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # R: "repo_check does not check a preregistration as the paper's deposit (#747)"
    from metacheck.archives import osf

    paper = pc.test_paper(["The hypotheses were preregistered: https://osf.io/abcde."])
    monkeypatch.setattr(osf, "osf_info", _reg_mock("prereg.pdf", "text"))
    mo = _run(paper, peek_zips=False)
    assert mo.ownership["ownership"].tolist() == ["preregistration"]
    assert mo.ownership["osf_template"].tolist() == ["OSF Preregistration"]
    assert mo.traffic_light == "na"
    assert len(mo.table) == 0
    assert mo.summary_table["repo_own"].tolist() == [0]
    assert "We did not check 1 linked preregistration or protocol" in _summary(mo)
    rep = _report(mo)
    assert "Preregistrations and protocols" in rep
    assert "a preregistration or protocol, not a deposit" in rep
    assert "Deposits we did not check" not in rep

    # a data file reached through it: the paper's deposit, checked as before
    monkeypatch.setattr(osf, "osf_info", _reg_mock("data.csv", "data"))
    mo = _run(paper, peek_zips=False)
    assert mo.ownership["ownership"].tolist() == ["own_this"]
    assert mo.table["file_name"].tolist() == ["data.csv"]
    assert "Preregistrations and protocols" not in _report(mo)


def test_supplementary_files_alone_are_the_no_repository_result(
    supplement: dict[str, bool],
) -> None:
    mo = _run(_supp_paper("No data were shared."), peek_zips=False)
    assert mo.summary_table["supplement_n"].tolist() == [1]
    assert "We found no links to repositories" in _report(mo)
    assert "Supplementary files hosted by the publisher" in _report(mo)


# -- A2-6: a listing its host could not give in full -----------------------------------------

LDBASE = "https://ldbase.org/projects/55d2face-9550-48e2-990f-c04bfe6dded5"


def _fake_ldbase(monkeypatch: pytest.MonkeyPatch, incomplete: bool) -> None:
    from metacheck.archives import ldbase

    def info(urls: Any, *args: Any, **kwargs: Any) -> pd.DataFrame:
        urls = [urls] if isinstance(urls, str) else list(urls)
        files = pd.DataFrame(
            {
                "file_name": ["data.csv", "analysis.R"],
                "file_path": ["Study/data.csv", "Study/analysis.R"],
                "file_url": [f"https://ldbase.org/f/{i}" for i in (1, 2)],
            }
        )
        return pd.DataFrame(
            {
                "ldbase_url": urls,
                "doi": [None] * len(urls),
                "license": [None] * len(urls),
                "error": [None] * len(urls),
                "files_incomplete": [incomplete] * len(urls),
                "files": [files] * len(urls),
            }
        )

    monkeypatch.setattr(ldbase, "ldbase_info", info)


def test_a_listing_the_host_could_not_give_in_full_is_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_ldbase(monkeypatch, incomplete=True)
    paper = pc.test_paper([f"Data and code: {LDBASE}"])
    mo = _run(paper, peek_zips=False)
    assert mo.partial_repos["repo_url"].tolist() == [LDBASE]
    assert mo.partial_repos["reason"].tolist() == ["listing incomplete"]
    assert mo.partial_repos["files_listed"].tolist() == [2]
    r = "\n".join(x for x in mo.report if isinstance(x, str))
    assert "Partly Listed Repositories" in r
    assert "The host could not list every file of" in r
    assert "because the host could not list every file" in _summary(mo)
    assert "osf_max_requests" not in r

    # a complete listing is not named
    _fake_ldbase(monkeypatch, incomplete=False)
    mo = _run(paper, peek_zips=False)
    assert len(mo.partial_repos) == 0


def test_the_texts_of_a_listing_the_host_could_not_give_in_full() -> None:
    from metacheck.archives.download import _repos_not_listed_text
    from metacheck.llm.cap_prompt import _cap_report_partial

    partial = pd.DataFrame(
        {
            "paper_id": ["p"],
            "repo_url": [LDBASE],
            "files_listed": pd.Series([2], dtype="Int64"),
            "reason": ["listing incomplete"],
        }
    )
    x = _repos_not_listed_text(partial, None, [])
    assert "the host could not list every file (2 files listed)" in x["report"][2]
    assert "the host could not list every file" in x["summary"]
    assert "request limit" not in " ".join([*x["report"], x["summary"]])
    with pytest.warns(UserWarning) as got:
        _cap_report_partial(partial, [LDBASE])
    msgs = [str(w.message) for w in got]
    assert len(msgs) == 1
    assert "the host could not list every file" in msgs[0]
    assert "osf_max_requests" not in msgs[0]


# -- #700 and A1-18b: GitLab listings ----------------------------------------------------------


def _fake_gitlab(monkeypatch: pytest.MonkeyPatch, names: list[str], links: bool) -> None:
    from metacheck.archives import gitlab

    def tree(repo: str) -> dict[str, Any]:
        files = pd.DataFrame(
            {
                "repo": [repo] * len(names),
                "clean_repo": ["a/b"] * len(names),
                "name": names,
                "path": names,
                "download_url": [f"https://gitlab.com/a/b/-/raw/main/{n}" for n in names],
                "size": [10.0] * len(names),
                "type": ["code" if n.endswith(".R") else None for n in names],
            }
        )
        out: dict[str, Any] = {
            "gated": False,
            "reason": None,
            "default_branch": "main",
            "license": None,
            "files": files,
        }
        if links:
            out["links"] = pd.DataFrame(
                {"path": ["data.csv"], "target": ["../big/data.csv"], "broken": [True]}
            )
        return out

    monkeypatch.setattr(gitlab, "gitlab_tree_files", tree)


def test_repo_check_reports_the_symbolic_links_of_a_gitlab_repository(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_gitlab(monkeypatch, ["analysis.R"], links=True)
    mo = _run(pc.test_paper(["Our code is at https://gitlab.com/a/b"]))
    assert mo.symlinks["path"].tolist() == ["data.csv"]
    assert mo.symlinks["repo_url"].tolist() == ["https://gitlab.com/a/b"]
    assert mo.table["file_path"].tolist() == ["analysis.R"]
    assert "We left out 1 symbolic link" in _report(mo)


def test_a_file_without_a_known_extension_is_other_in_the_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_gitlab(monkeypatch, ["analysis.R", "model.joblib"], links=False)
    mo = _run(pc.test_paper(["Our code is at https://gitlab.com/a/b"]))
    types = dict(zip(mo.table["file_name"], mo.table["file_type"], strict=True))
    assert types["analysis.R"] == "code"
    assert pd.isna(types["model.joblib"])
    tables = [str(x) for x in _all_blocks(mo.report) if "model.joblib" in str(x)]
    assert tables
    assert any("other" in t for t in tables)
    assert not any('"NA"' in t for t in tables)


def _all_blocks(x: Any) -> Iterator[Any]:
    if isinstance(x, str):
        yield x
    elif isinstance(x, list | tuple):
        for item in x:
            yield from _all_blocks(item)
    else:
        from metacheck.report.blocks import ReportTable

        if isinstance(x, ReportTable):
            yield x.data.to_csv(index=False)
        else:
            yield x


# -- K-8: OSF registrations and README counts --------------------------------------------------


def _osf_frame(rows: list[dict[str, Any]]) -> pd.DataFrame:
    return pd.DataFrame(rows)


def _fake_osf_k8(monkeypatch: pytest.MonkeyPatch) -> None:
    from metacheck.archives import osf

    def info(osf_url: str, *args: Any, **kwargs: Any) -> pd.DataFrame:
        if "bbbbb" in osf_url:
            return _osf_frame(
                [
                    {
                        "osf_url": osf_url,
                        "osf_id": "bbbbb",
                        "osf_type": "registrations",
                        "parent": "ccccc",
                        "kind": None,
                        "public": True,
                        "name": None,
                        "path": None,
                        "download_url": None,
                        "size": None,
                        "filetype": None,
                        "provider": None,
                    }
                ]
            )
        gid = osf_url.rsplit("/", 1)[-1]
        f = f"data_{gid}.csv"
        return _osf_frame(
            [
                {
                    "osf_url": osf_url,
                    "osf_id": gid,
                    "osf_type": "nodes",
                    "parent": None,
                    "kind": None,
                    "public": True,
                    "name": None,
                    "path": None,
                    "download_url": None,
                    "size": None,
                    "filetype": None,
                    "provider": None,
                },
                {
                    "osf_url": osf_url,
                    "osf_id": gid + "f",
                    "osf_type": "files",
                    "parent": None,
                    "kind": "file",
                    "public": True,
                    "name": f,
                    "path": "/" + f,
                    "download_url": "https://osf.io/download/" + f,
                    "size": 10.0,
                    "filetype": "data",
                    "provider": "osfstorage",
                },
            ]
        )

    monkeypatch.setattr(osf, "osf_info", info)


def test_an_osf_project_with_one_file_next_to_a_registration_is_listed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_osf_k8(monkeypatch)
    paper = pc.test_paper(["Data: https://osf.io/aaaaa", "Preregistration: https://osf.io/bbbbb"])
    mo = _run(paper, peek_zips=False)
    assert set(mo.table["file_name"]) == {"data_aaaaa.csv", "data_ccccc.csv"}
    errors = mo.gated_repos["repo_error"].dropna().astype(str) if len(mo.gated_repos) else []
    assert not any("row names" in e for e in errors)


def test_a_registrations_source_project_belongs_to_the_paper_that_links_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_osf_k8(monkeypatch)
    a = pc.test_paper(["Data: https://osf.io/aaaaa"])
    b = pc.test_paper(["Data: https://osf.io/bbbbb"])
    a.paper_id, b.paper_id = "paperA", "paperB"
    mo = _run(pc.PaperList([a, b]), peek_zips=False)
    t = mo.table
    assert t.loc[t["repo_url"] == "https://osf.io/ccccc", "paper_id"].tolist() == ["paperB"]
    assert t.loc[t["repo_url"] == "https://osf.io/aaaaa", "paper_id"].tolist() == ["paperA"]
    st = mo.summary_table.set_index("paper_id")
    assert st.loc[["paperA", "paperB"], "files_n"].tolist() == [1, 1]


def test_the_readme_count_leaves_out_useless_files(tmp_path: Path) -> None:
    (tmp_path / "__MACOSX").mkdir()
    (tmp_path / "data.csv").write_text("x,y\n1,2\n")
    (tmp_path / "__MACOSX" / "._README.md").write_text("junk\n")
    mo = _run(pc.test_paper(), local_path=str(tmp_path), local_only=True)
    assert "We found 0 README files" in _summary(mo)
    assert mo.summary_table["files_readme"].tolist() == [0]


def test_two_papers_linking_one_partly_listed_project_get_a_row_each(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from metacheck.archives import osf

    def info(osf_url: str, *args: Any, **kwargs: Any) -> pd.DataFrame:
        d = pd.DataFrame(
            {
                "osf_url": [osf_url] * 3,
                "osf_id": ["abcde", "f1", "f2"],
                "osf_type": ["nodes", "files", "files"],
                "parent": [None] * 3,
                "kind": [None, "file", "file"],
                "public": [True] * 3,
                "name": ["A study", "data.csv", "README.md"],
                "path": [None, "/data.csv", "/README.md"],
                "download_url": [
                    None,
                    "https://osf.io/download/fghij",
                    "https://osf.io/download/fghik",
                ],
                "size": [None, 10.0, 5.0],
                "filetype": [None, "data", "text"],
                "provider": [None, "osfstorage", "osfstorage"],
            }
        )
        d["listing_cut"] = True
        return d

    monkeypatch.setattr(osf, "osf_info", info)
    a = pc.test_paper(["Data: https://osf.io/abcde"])
    b = pc.test_paper(["Data: https://osf.io/abcde"])
    a.paper_id, b.paper_id = "paperA", "paperB"
    mo = _run(pc.PaperList([a, b]), peek_zips=False)
    assert set(mo.partial_repos["paper_id"]) == {"paperA", "paperB"}
    assert mo.partial_repos["files_listed"].tolist() == [2, 2]


# -- K-13: a platform that fails; a record's files ----------------------------------------------


def test_a_platform_that_fails_keeps_the_reason_a_link_already_has(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from metacheck.archives import figshare

    def fail(*args: Any, **kwargs: Any) -> pd.DataFrame:
        raise RuntimeError("Figshare seems to be offline")

    monkeypatch.setattr(figshare, "figshare_info", fail)
    share = "https://figshare.com/s/0123456789abcdef0123"
    art = "https://figshare.com/articles/dataset/x/99999999"
    mo = _run(pc.test_paper([f"Data: {share}", f"Code: {art}"]))
    why = dict(zip(mo.gated_repos["repo_url"], mo.gated_repos["repo_error"], strict=True))
    assert "private share link" in why[share]
    assert why[art] == "Figshare seems to be offline"


def test_the_files_of_a_record_are_listed_with_its_link_name_address_and_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from metacheck.archives import zenodo

    def info(urls: Any, *args: Any, **kwargs: Any) -> pd.DataFrame:
        urls = [urls] if isinstance(urls, str) else list(urls)
        files = [
            {
                "key": f,
                "size": 1000,
                "links": {"self": f"https://zenodo.org/api/records/1234567/files/{f}/content"},
            }
            for f in ("data.csv", "prog.R", "notes")
        ]
        return pd.DataFrame(
            {
                "zenodo_url": urls,
                "zenodo_id": ["1234567"] * len(urls),
                "title": ["Data for the study"] * len(urls),
                "resource_type": ["dataset"] * len(urls),
                "doi": ["10.5281/zenodo.1234567"] * len(urls),
                "license": ["cc-by-4.0"] * len(urls),
                "error": [None] * len(urls),
                "files": [files] * len(urls),
            }
        )

    monkeypatch.setattr(zenodo, "zenodo_info", info)
    mo = _run(pc.test_paper(["Data: https://doi.org/10.5281/zenodo.1234567"]), peek_zips=False)
    t = mo.table
    assert set(t["file_name"]) == {"data.csv", "prog.R", "notes"}
    assert t["repo_url"].unique().tolist() == ["https://doi.org/10.5281/zenodo.1234567"]
    assert t.loc[t["file_name"] == "prog.R", "file_url"].tolist() == [
        "https://zenodo.org/api/records/1234567/files/prog.R/content"
    ]
    assert t["file_size"].unique().tolist() == [1000]


# -- #755: a repository registered at re3data ---------------------------------------------------


@pytest.fixture
def registry() -> Iterator[None]:
    """metacheck's ``local_registry()`` (helper-registry.R): four registered repositories."""
    from metacheck.archives import registry as reg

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
                "",
            ],
            "access": ["open", "open|restricted", "restricted", "open"],
            "type": ["disciplinary"] * 4,
        }
    )
    saved = dict(reg._REGISTRY_CACHE)
    reg._REGISTRY_CACHE.clear()
    reg._REGISTRY_CACHE["table"] = tbl
    try:
        yield
    finally:
        reg._REGISTRY_CACHE.clear()
        reg._REGISTRY_CACHE.update(saved)


def test_a_repository_registered_at_re3data_is_set_aside(registry: None) -> None:
    named = pc.test_paper(
        ["Atomic coordinates have been deposited in the Protein Data Bank under accession 6JNX."]
    )
    mo = _run(named, peek_zips=False)
    assert mo.traffic_light == "na"
    assert mo.summary_table["repo_n"].tolist() == [0]
    assert "We found no links to repositories" not in _report(mo)
    assert len(mo.table) == 0

    linked = pc.test_paper(
        ["The data are held by the UK Data Service at https://ukdataservice.ac.uk/study/8000."],
        ["https://ukdataservice.ac.uk/study/8000"],
    )
    mo = _run(linked, peek_zips=False)
    assert mo.traffic_light == "na"

    none = _run(pc.test_paper(["No data were shared."]), peek_zips=False)
    assert "We found no links to repositories" in _report(none)
    assert "registered at re3data.org" in _report(none)


# -- #747: a file-sharing link in the reference list ------------------------------------------


def _ref_paper(citing: str) -> Paper:
    text = pd.DataFrame(
        {
            "text": [
                citing,
                "Lee, T. (2020). Coding manual. https://docs.google.com/document/d/1AbC/edit",
            ],
            "text_id": pd.Series([1, 2], dtype="Int64"),
            "paragraph_id": pd.Series([1, 2], dtype="Int64"),
            "section_id": pd.Series([1, 2], dtype="Int64"),
            "paper_id": ["p1", "p1"],
        }
    )
    section = pd.DataFrame(
        {
            "section_id": pd.Series([1, 2], dtype="Int64"),
            "header": ["Methods", "References"],
            "section_type": ["method", "references"],
        }
    )
    bib = pd.DataFrame(
        {
            "bib_id": ["b1"],
            "authors": ["Lee, T"],
            "year": ["2020"],
            "title": ["Coding manual"],
            "doi": [None],
            "text_id": pd.Series([2], dtype="Int64"),
        }
    )
    xref = pd.DataFrame(
        {
            "xref_id": ["b1"],
            "xref_type": ["bibr"],
            "contents": ["Lee, 2020"],
            "text_id": pd.Series([1], dtype="Int64"),
        }
    )
    return Paper("p1", text=text, section=section, bib=bib, xref=xref)


def test_a_file_sharing_link_in_the_reference_list_counts_only_when_shared_there() -> None:
    from metacheck.archives.file_share import _file_share_cited_only, file_share_links

    src = _ref_paper("We coded the answers following Lee (2020).")
    fs = file_share_links(src)
    assert len(fs) == 1
    assert _file_share_cited_only(src, fs) == [True]
    assert _run(src).summary_table["file_share_n"].tolist() == [0]

    own = _ref_paper("All data are available on Google Drive (Lee, 2020).")
    assert _file_share_cited_only(own, file_share_links(own)) == [False]
    assert _run(own).summary_table["file_share_n"].tolist() == [1]

    txt = pc.test_paper(["Data are on https://drive.google.com/drive/folders/1AbC."])
    assert _file_share_cited_only(txt, file_share_links(txt)) == [False]


# -- #636: a publication's zip is read inside before the record is called a publication ------


def test_a_publications_zipped_citation_file_is_no_data(monkeypatch: pytest.MonkeyPatch) -> None:
    # R (inst/modules/repo_check.R, "Publications"): a record whose type says publication and
    # whose only file that may hold data is a zip (three at most) is read inside, one range
    # request per zip, also when peek_zips is FALSE (zenodo.7430682: a 1 kB zip of the report's
    # .bib and .ris beside its PDFs); a zip that cannot be read keeps the record a deposit
    from metacheck.archives import zip_peek as zp
    from metacheck.modules import _repo_check as rc

    url = "https://zenodo.org/records/7430682"
    files = pd.DataFrame(
        {
            "repo_url": [url, url],
            "file_name": ["report.pdf", "citation.zip"],
            "file_type": ["text", "archive"],
            "file_url": [f"{url}/files/report.pdf", f"{url}/files/citation.zip"],
            "file_size": [5e5, 1e3],
        }
    )
    members: dict[str, list[str] | None] = {"names": ["report.bib", "report.ris"]}
    seen: list[dict[str, Any]] = []

    def peek(u: str, *args: Any, **kwargs: Any) -> pd.DataFrame | None:
        seen.append({"url": u, **kwargs})
        names = members["names"]
        return None if names is None else pd.DataFrame({"name": names})

    monkeypatch.setattr(zp, "zip_peek", peek)
    kinds = ["text", "archive"]
    got = rc._publication_zip_kinds(url, kinds, [files], True, True)
    assert "archive" not in got
    assert not any(k in ("data", "code", "stats") for k in got)
    assert seen == [
        {"url": f"{url}/files/citation.zip", "cache": True, "skip_on_api_limit": True, "size": 1e3}
    ]
    # a zip with data in it: the record holds data
    members["names"] = ["counts.csv"]
    assert "data" in rc._publication_zip_kinds(url, kinds, [files], False, False)
    # a zip that cannot be read keeps the record as it was (a deposit)
    members["names"] = None
    assert rc._publication_zip_kinds(url, kinds, [files], False, False) == kinds
    # a data file beside the zip: nothing is read
    seen.clear()
    assert rc._publication_zip_kinds(url, ["data", "archive"], [files], False, False) == [
        "data",
        "archive",
    ]
    assert seen == []
