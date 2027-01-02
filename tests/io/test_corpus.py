"""Port of tests/testthat/test-import-papers.R, plus the RDS reader."""

from __future__ import annotations

import re
import struct
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pandas as pd
import pytest
import respx

import metacheck as pc
from metacheck.io import corpus
from metacheck.io.corpus import (
    _papers_cache_dir,
    _papers_release_assets,
    _read_rds,
    papers_available,
    papers_load,
    papers_metadata,
    papers_remove,
)
from parity.canonical import canonical
from parity.compare import Options, compare
from tests.io.conftest import IO_FIXTURES, api

DOWNLOAD = re.compile(r"https://github\.com/scienceverse/retagtest/releases/download/.*")


def _serve(path: Path):
    return lambda _request: httpx.Response(200, content=path.read_bytes())


def test_cache_dir() -> None:
    assert _papers_cache_dir().parts[-2:] == ("metacheck", "papers")


def test_papers_available(cache_dir: Path) -> None:
    with api("apis"):
        avail = papers_available("scienceverse/papers")
    assert list(avail.columns) == ["name", "tag", "size_mb", "cached"]
    assert set(avail["name"]) == {"bmcmed", "plosmed", "collabra", "jdm"}
    assert (avail["size_mb"] > 0).all()
    assert avail["cached"].dtype == "boolean"
    # tags follow the {corpus}-{date} convention
    assert all(re.match(r"^[a-z]+-\d{4}-\d{2}-\d{2}$", t) for t in avail["tag"])


def test_papers_available_reflects_cache_state(cache_dir: Path) -> None:
    with api("apis"):
        avail = papers_available("scienceverse/papers")
        assert not avail["cached"].any()
        (cache_dir / "jdm.rds").touch()
        avail2 = papers_available("scienceverse/papers")
    cached = dict(zip(avail2["name"], avail2["cached"], strict=True))
    assert bool(cached["jdm"]) is True
    assert bool(cached["bmcmed"]) is False


def test_release_assets_newest_retag() -> None:
    with api("apis_papers_retag"):
        assets = _papers_release_assets("scienceverse/retagtest")
    demo = assets[assets["name"] == "demo.rds"]
    # demo-2026-06-18 was superseded by demo-2026-06-20: only the newer one is kept
    assert len(demo) == 1
    assert demo["tag"].iloc[0] == "demo-2026-06-20"
    assert demo["size"].iloc[0] == 2000
    # other family unaffected, non-rds assets excluded, empty releases add nothing
    assert "other.rds" in list(assets["name"])
    assert "manifest.csv" not in list(assets["name"])
    assert len(assets) == 2


def test_release_assets_no_releases() -> None:
    with api("apis_papers_empty"):
        assets = _papers_release_assets("scienceverse/norealeases")
    assert len(assets) == 0
    assert list(assets.columns) == ["name", "tag", "size", "download_url", "api_url"]


def test_release_assets_unreachable_repo() -> None:
    with api("apis_papers_404"), pytest.raises(RuntimeError, match="GitHub API error"):
        _papers_release_assets("scienceverse/doesnotexist12345")


def test_papers_load_downloads(cache_dir: Path) -> None:
    rds = IO_FIXTURES / "fake_paperlist.rds"
    with api("apis_papers_retag", routes={("GET", DOWNLOAD): _serve(rds)}):
        result = papers_load("demo", repo="scienceverse/retagtest")
    assert result == {"info": {"title": ["fake paper"]}}
    assert not list(cache_dir.iterdir())  # not cached by default


def test_papers_load_returns_paperlist(cache_dir: Path) -> None:
    rds = IO_FIXTURES / "papers_small.rds"
    with api("apis_papers_retag", routes={("GET", DOWNLOAD): _serve(rds)}):
        result = papers_load("other", repo="scienceverse/retagtest")
    assert isinstance(result, pc.PaperList)
    assert result.names == ["0956797613520608", "0956797614522816", "to_err_is_human"]


def test_papers_load_caches(cache_dir: Path) -> None:
    rds = IO_FIXTURES / "fake_paperlist.rds"
    with api("apis_papers_retag", routes={("GET", DOWNLOAD): _serve(rds)}):
        result = papers_load("demo", repo="scienceverse/retagtest", cache=True)
    cache_path = cache_dir / "demo.rds"
    assert cache_path.exists()
    assert result == {"info": {"title": ["fake paper"]}}

    # a second call reuses the cached file without any request
    with api() as router:
        result2 = papers_load("demo", repo="scienceverse/retagtest", cache=True)
    assert router.calls.call_count == 0
    assert result2 == result


def test_papers_load_download_error(cache_dir: Path) -> None:
    fail = {("GET", DOWNLOAD): lambda _r: httpx.Response(503)}
    with api("apis_papers_retag", routes=fail), pytest.raises(RuntimeError, match="status 503"):
        papers_load("demo", repo="scienceverse/retagtest")


def test_papers_load_unknown_corpus() -> None:
    with api("apis"), pytest.raises(ValueError, match="not found in releases"):
        papers_load("not_a_real_corpus", repo="scienceverse/papers")


def test_papers_remove(cache_dir: Path) -> None:
    assert papers_remove("jdm") is False
    cache_path = cache_dir / "jdm.rds"
    cache_path.touch()
    assert papers_remove("jdm") is True
    assert not cache_path.exists()


def test_papers_metadata() -> None:
    with api("apis"):
        meta = papers_metadata("jdm")
    assert meta["@type"] == "Dataset"
    assert "Judgment and Decision Making" in meta["dc_title"]
    assert meta["dc_coverage"] == "2006-01-01/2022-12-31"
    # nested dc:provenance object is kept as a nested dict
    assert isinstance(meta["dc_provenance"], dict)
    assert meta["dc_provenance"]["conversion_tool"] == "GROBID 0.8"
    # list-valued fields stay lists
    assert "judgment" in meta["dc_subject"]
    assert len(meta["dc_format"]) > 1
    # colons in the dc:field names are replaced with underscores
    assert not any(":" in k for k in list(meta)[2:])


def test_papers_metadata_unknown_corpus() -> None:
    with api("apis"), pytest.raises(ValueError, match=r"No metadata\.json found"):
        papers_metadata("doesnotexist999")


# versions of a corpus: read from the publisher's XML, or from the PDFs ---------------

LISTED = r"https://api\.github\.com/repos/scienceverse/(papers|other)/releases"
FILES = "https://example.org/"


def _release(name: str, size: int = 1_000_000, **fields: Any) -> dict[str, Any]:
    """A release with one corpus, as GitHub lists it."""
    asset = {"name": f"{name}.rds", "size": size, "browser_download_url": f"{FILES}{name}.rds"}
    return {
        "tag_name": f"{name}-2026-01-01",
        "published_at": "2026-01-01T00:00:00Z",
        "assets": [asset],
        **fields,
    }


@pytest.fixture
def versions(cache_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    """Two repositories, each with a corpus in both versions (joc), one with only a version from the
    PDFs (jdm) and one with only a version from XML (hssc). Every download is a corpus of one
    paper: the name of its file. ``said`` holds the messages."""
    names = ["joc", "joc_xml", "joc_xml_publisher", "jdm", "hssc_xml"]
    said: list[str] = []
    monkeypatch.setattr(corpus, "_message", said.append)

    def download(request: httpx.Request) -> httpx.Response:
        name = request.url.path.removeprefix("/").removesuffix(".rds")
        return httpx.Response(200, content=_strsxp((0, name.encode())))

    with respx.mock(assert_all_called=False) as router:
        listed = router.get(url__regex=LISTED).respond(json=[_release(n) for n in names])
        files = router.get(url__startswith=FILES).mock(side_effect=download)
        yield SimpleNamespace(listed=listed, files=files, dir=cache_dir, said=said)


def _cached(versions: SimpleNamespace) -> list[str]:
    return sorted(p.stem for p in versions.dir.iterdir())


def test_papers_load_gives_the_xml_version_when_there_is_one(versions: SimpleNamespace) -> None:
    assert papers_load("joc") == ["joc_xml"]
    assert papers_load("hssc") == ["hssc_xml"]
    assert papers_load("jdm") == ["jdm"]
    # the version from the PDFs, and versions asked for by their full name
    assert papers_load("joc", version="grobid") == ["joc"]
    assert papers_load("joc_xml") == ["joc_xml"]
    assert papers_load("joc_xml_publisher") == ["joc_xml_publisher"]
    assert _cached(versions) == []


@pytest.mark.parametrize(
    ("name", "version", "says"),
    [
        ("hssc", "grobid", "'hssc' has no version from PDFs, only from XML"),
        ("joc_xml", "grobid", "the name of the corpus, 'joc'"),
        ("glasgow_xml_europepmc", "grobid", "the name of the corpus, 'glasgow'"),
        ("nope", "xml", "'nope' not found in releases of scienceverse/papers. Available: joc, "),
        ("joc", "pdf", 'version must be "xml" or "grobid"'),
    ],
)
def test_papers_load_says_what_is_wrong(
    versions: SimpleNamespace, name: str, version: str, says: str
) -> None:
    with pytest.raises(ValueError, match=re.escape(says)):
        papers_load(name, version=version)
    assert not versions.files.called


def test_papers_load_says_which_version_it_loaded(versions: SimpleNamespace) -> None:
    from_xml = "1 paper, read from the publisher's XML."
    hint = ' The version from the PDFs can hold more papers: papers_load("joc", version="grobid").'
    # nothing to point to: no version from the PDFs, or a version chosen by name
    for name, last in {
        "joc": f"Loaded joc_xml: {from_xml}{hint}",
        "hssc": f"Loaded hssc_xml: {from_xml}",
        "joc_xml": f"Loaded joc_xml: {from_xml}",
        "jdm": "Loaded jdm: 1 paper.",
    }.items():
        papers_load(name)
        assert versions.said[-1] == last


def test_a_file_with_a_single_paper_is_one_paper(versions: SimpleNamespace) -> None:
    corpus._papers_version_message("demo", pc.demopaper())
    assert versions.said == ["Loaded demo: 1 paper."]


def test_the_version_from_the_pdfs_is_in_the_repository_asked_for(
    versions: SimpleNamespace,
) -> None:
    # metacheck's sentence leaves out the repository, so its call looks in scienceverse/papers
    papers_load("joc", repo="scienceverse/other")
    assert versions.said[-1] == (
        "Loaded joc_xml: 1 paper, read from the publisher's XML. The version from the PDFs can "
        'hold more papers: papers_load("joc", repo="scienceverse/other", version="grobid").'
    )


def test_a_cached_version_from_the_pdfs_is_not_given_as_the_xml_version(
    versions: SimpleNamespace,
) -> None:
    assert papers_load("joc", version="grobid", cache=True) == ["joc"]
    assert _cached(versions) == ["joc"]
    # joc.rds is cached, but there is an XML version
    assert papers_load("joc", cache=True) == ["joc_xml"]
    assert _cached(versions) == ["joc", "joc_xml"]

    # both are cached now: neither needs the list of releases
    versions.listed.reset()
    assert papers_load("joc", cache=True) == ["joc_xml"]
    assert papers_load("joc_xml", cache=True) == ["joc_xml"]
    assert papers_load("joc", version="grobid", cache=True) == ["joc"]
    assert versions.listed.call_count == 0
    papers_load("joc", cache=True, overwrite=True)
    assert versions.listed.call_count == 1


def test_a_cached_corpus_is_used_without_an_xml_version_or_the_internet(
    versions: SimpleNamespace,
) -> None:
    for name in ("jdm", "joc", "old"):  # "old" is not in the repository (any more)
        (versions.dir / f"{name}.rds").write_bytes(_strsxp((0, f"cached {name}".encode())))
    assert papers_load("jdm", cache=True) == ["cached jdm"]
    assert papers_load("old", cache=True) == ["cached old"]
    assert not versions.files.called

    versions.listed.mock(side_effect=httpx.ConnectError("offline"))
    versions.said.clear()
    assert papers_load("joc", cache=True) == ["cached joc"]
    assert versions.said[0].startswith("Could not look for an XML version of joc: Could not reach")
    for options in ({}, {"cache": True, "overwrite": True}):
        with pytest.raises(ConnectionError, match="Could not reach GitHub API"):
            papers_load("joc", **options)


def test_papers_remove_deletes_every_version_or_the_one_named(versions: SimpleNamespace) -> None:
    for name in ("joc", "joc_xml", "joc_xml_publisher", "jdm"):
        (versions.dir / f"{name}.rds").touch()
    assert papers_remove("joc_xml_publisher") is True
    assert _cached(versions) == ["jdm", "joc", "joc_xml"]
    assert papers_remove("joc") is True
    assert versions.said[-1] == "Removed cached corpus: joc_xml, joc"
    assert _cached(versions) == ["jdm"]


def test_release_assets_reads_every_page_and_leaves_out_drafts() -> None:
    draft = _release("c104", draft=True, published_at=None)
    pages = [[_release(f"c{i}") for i in range(1, 101)]]
    pages.append([*(_release(f"c{i}", draft=False) for i in range(101, 104)), draft])

    def page(request: httpx.Request) -> httpx.Response:
        assert request.url.params["per_page"] == "100"
        return httpx.Response(200, json=pages[int(request.url.params["page"]) - 1])

    with respx.mock() as router:
        listed = router.get(url__regex=LISTED).mock(side_effect=page)
        assets = _papers_release_assets()
    assert sorted(assets["name"]) == sorted(f"c{i}.rds" for i in range(1, 104))
    assert listed.call_count == 2


def test_release_assets_when_the_last_page_is_full() -> None:
    full = [_release(f"c{i}") for i in range(100)]
    with respx.mock() as router:
        listed = router.get(url__regex=LISTED).mock(
            side_effect=[httpx.Response(200, json=full), httpx.Response(200, json=[])]
        )
        assert len(_papers_release_assets()) == 100
    assert listed.call_count == 2


# readRDS ----------------------------------------------------------------------------


def test_read_rds_paperlist_equals_json(fixtures_dir: Path) -> None:
    """A corpus RDS gives the same papers as reading the source files.

    papers_small_05.rds is metacheck 0.5.2.26's ``read()`` of these files (12.x papers;
    papers_small.rds, from metacheck 0.4, holds the older form and stays for the parity
    cases that read it).
    """
    papers = _read_rds(IO_FIXTURES / "papers_small_05.rds")
    fx = fixtures_dir / "psychsci"
    direct = pc.read(
        [fx / "0956797613520608.json", fx / "0956797614522816.json", pc.demofile("xml")]
    )
    # pytacheck's conversion of the TEI fixes metacheck bugs (U16, U17, U28), so
    # only the JSON papers are compared in full
    assert direct.names == papers.names
    # the older-form JSON papers are converted on reading: converter and time differ;
    # papers_small_05.rds was written by 0.5.2.26 before 0.6.x added text.kind, footnote.type and
    # empty bib_author / equation / stat tables to every paper
    for pid in ("0956797613520608", "0956797614522816"):
        assert direct[pid]["text"]["kind"].isna().all()
        for tbl in ("bib_author", "equation", "stat"):
            assert len(direct[pid][tbl]) == 0
        direct[pid]["text"] = direct[pid]["text"].drop(columns=["kind"])
        assert direct[pid]["footnote"]["type"].isna().all()
        direct[pid]["footnote"] = direct[pid]["footnote"].drop(columns=["type"])
        if "where" in direct[pid]["url"].columns:
            assert direct[pid]["url"]["where"].isna().all()
            direct[pid]["url"] = direct[pid]["url"].drop(columns=["where"])
    ignore = (
        {"to_err_is_human"}
        | {
            f"{p}.extraction.{k}"
            for p in ("0956797613520608", "0956797614522816")
            for k in ("converter", "completed_at")
        }
        | {
            f"{p}.{tbl}"
            for p in ("0956797613520608", "0956797614522816")
            for tbl in ("bib_author", "equation", "stat")
        }
    )
    problems = compare(canonical(direct), canonical(papers), Options(ignore=ignore))
    assert problems == []


@pytest.mark.parametrize("name", ["demopaper_v2.rds", "edge_paperlist.rds"], ids=["xz-v2", "bzip2"])
def test_read_rds_compressions(name: str) -> None:
    obj = _read_rds(IO_FIXTURES / name)
    assert isinstance(obj, pc.Paper | pc.PaperList)


def test_read_rds_generic_objects() -> None:
    obj = _read_rds(IO_FIXTURES / "misc_objects.rds")
    assert obj["a"] == [1, 2, 3]
    assert isinstance(obj["b"], pd.Series)
    assert list(obj["b"].index) == ["x", "y"]
    assert obj["f"] == ["lo", "hi", None, "lo"] or list(obj["f"])[2] is pd.NA
    assert obj["s"] == ["é", None]
    assert list(obj["df"].columns) == ["n", "d"]
    assert str(obj["df"]["d"].iloc[0]) == "2020-01-01"
    assert obj["e"] == []


def test_read_rds_rejects_other_files(tmp_path: Path) -> None:
    f = tmp_path / "text.rds"
    f.write_bytes(b"this is not an R serialisation\n")
    with pytest.raises(ValueError, match=r"unknown input format"):
        _read_rds(f)


def test_read_rds_ascii_stream_equals_xdr() -> None:
    data = IO_FIXTURES.parent.parent / "datacheck_files" / "data"
    pd.testing.assert_frame_equal(
        _read_rds(data / "study_ascii.rds"), _read_rds(data / "study.rds")
    )


def _strsxp(*cells: tuple[int, bytes]) -> bytes:
    """An XDR (version 2) stream holding one character vector of ``(levels, bytes)`` cells."""
    body = struct.pack(">ii", 16, len(cells))
    for levels, raw in cells:
        body += struct.pack(">ii", 9 | (levels << 12), len(raw)) + raw
    return b"X\n" + struct.pack(">iii", 2, 0x00040000, 0x00020300) + body


def test_read_rds_text_is_valid_utf8(tmp_path: Path) -> None:
    """Bytes that are not UTF-8 read as U+FFFD; latin1-marked text reads as latin-1."""
    f = tmp_path / "text.rds"
    f.write_bytes(_strsxp((0, b"a\xffb"), (4, b"caf\xe9"), (8, "caf\u00e9".encode()), (0, b"")))
    got = _read_rds(f)
    assert got == ["a\ufffdb", "caf\u00e9", "caf\u00e9", ""]
    assert all(type(v) is str for v in got)


# -- private corpora (metacheck 0.4.3.27, #369) ----------------------------------------

PRIVATE = "scienceverse/papers_private"
RELEASES = f"https://api.github.com/repos/{PRIVATE}/releases"
ASSET_API = f"https://api.github.com/repos/{PRIVATE}/releases/assets/101"
ASSET_PUBLIC = f"https://github.com/{PRIVATE}/releases/download/glasgow-2026-11-01/glasgow.rds"


def _releases_body() -> list[dict]:
    return [
        {
            "tag_name": "glasgow-2026-11-01",
            "published_at": "2026-11-01T10:00:00Z",
            "assets": [
                {
                    "name": "glasgow.rds",
                    "size": 1200,
                    "browser_download_url": ASSET_PUBLIC,
                    "url": ASSET_API,
                }
            ],
        }
    ]


@pytest.fixture
def token(monkeypatch: pytest.MonkeyPatch) -> str:
    from metacheck.archives import api_keys
    from metacheck.utils import local_options

    monkeypatch.setattr(api_keys, "key_check_request", lambda *a, **k: True)
    with local_options({"metacheck.github.pat": "secret-token"}):
        yield "secret-token"


def test_release_assets_have_the_api_url_and_use_the_token(token: str) -> None:
    with respx.mock() as router:
        route = router.get(RELEASES).mock(return_value=httpx.Response(200, json=_releases_body()))
        assets = _papers_release_assets(PRIVATE)
    assert route.calls.last.request.headers["authorization"] == f"token {token}"
    assert assets["api_url"].tolist() == [ASSET_API]
    assert assets["download_url"].tolist() == [ASSET_PUBLIC]


def test_a_private_corpus_is_downloaded_through_the_api_with_the_token(
    cache_dir: Path, token: str
) -> None:
    rds = IO_FIXTURES / "papers_small.rds"
    with respx.mock() as router:
        router.get(RELEASES).mock(return_value=httpx.Response(200, json=_releases_body()))
        asset = router.get(ASSET_API).mock(
            return_value=httpx.Response(200, content=rds.read_bytes())
        )
        result = papers_load("glasgow", repo=PRIVATE)
    assert isinstance(result, pc.PaperList)
    req = asset.calls.last.request
    assert req.headers["authorization"] == f"token {token}"
    assert req.headers["accept"] == "application/octet-stream"


def test_a_public_link_is_used_without_a_token(cache_dir: Path, monkeypatch) -> None:
    from metacheck.archives import api_keys
    from metacheck.utils import local_options

    monkeypatch.setattr(api_keys, "key_get", lambda service: "")
    rds = IO_FIXTURES / "papers_small.rds"
    with local_options({"metacheck.github.pat": ""}), respx.mock() as router:
        router.get(RELEASES).mock(return_value=httpx.Response(200, json=_releases_body()))
        public = router.get(ASSET_PUBLIC).mock(
            return_value=httpx.Response(200, content=rds.read_bytes())
        )
        papers_load("glasgow", repo=PRIVATE)
    assert public.called
    assert "authorization" not in public.calls.last.request.headers


def test_a_404_says_to_set_a_github_token() -> None:
    with respx.mock() as router:
        router.get(RELEASES).mock(return_value=httpx.Response(404, json={"message": "Not Found"}))
        with pytest.raises(RuntimeError, match=r"If the repository is private, set a GitHub token"):
            _papers_release_assets(PRIVATE)


def test_metadata_is_read_with_the_token(token: str) -> None:
    url = f"https://raw.githubusercontent.com/{PRIVATE}/main/glasgow/metadata.json"
    with respx.mock() as router:
        route = router.get(url).mock(return_value=httpx.Response(200, json={"dc:title": "Glasgow"}))
        meta = papers_metadata("glasgow", repo=PRIVATE)
    assert meta == {"dc_title": "Glasgow"}
    assert route.calls.last.request.headers["authorization"] == f"token {token}"
