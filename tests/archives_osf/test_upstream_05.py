"""metacheck 0.4.4.40 to 0.5.2.26 changes to the OSF client.

Port of the tests added to test-archive-osf.R, test-archive-osf-all.R and
test-archive-osf_file_download.R, and of .osf_lookup() (#749), which prereg_check reads.
"""

from __future__ import annotations

import re
import time
import warnings
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from metacheck.archives import osf, osf_all
from metacheck.archives.osf import (
    _osf_error_result,
    _osf_items_before,
    _osf_lookup,
    _osf_record_simplify,
    osf_cache_clear,
    osf_check_id,
    osf_file_download,
    osf_get_all_pages,
    osf_type,
)
from metacheck.utils import local_options

API = "https://api.osf.io/v2"


def test_osf_check_id_and_osf_type_with_no_ids_give_an_empty_vector() -> None:
    assert osf_check_id([]) == []
    assert osf_type([]) == []
    assert osf_type(osf_check_id([])) == []


def _one_page(drop: tuple[int, ...] = ()) -> Any:
    def page(url: str) -> Any:
        m = re.search(r"(?<=[?&]page=)[0-9]+", url)
        p = int(m.group(0)) if m else 1
        if p in drop:
            return _osf_error_result("request_failed")
        next_url = (
            re.sub(r"page=[0-9]+", f"page={p + 1}", url) if "page=" in url else f"{url}?page=2"
        )
        return {
            "data": [{"id": f"id{(p - 1) * 10 + i:04d}"} for i in range(1, 11)],
            "links": {
                "next": next_url if p < 100 else None,
                "meta": {"total": 1000, "per_page": 10},
            },
        }

    return page


def test_osf_get_all_pages_does_not_call_a_listing_short_that_starts_at_a_later_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # the OSF's total counts every page, so pages 2 to 3 of 1000 items (20 items) were reported
    # as "only 20 of the 30 items"
    url = f"{API}/preprints/"
    monkeypatch.setattr(osf, "_osf_get_one_page", _one_page())
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        out = osf_get_all_pages(f"{url}?page=2", 3)
        assert [d["id"] for d in out] == [f"id{i:04d}" for i in range(11, 31)]
        assert out.osf_incomplete is None
        # the last page alone
        out = osf_get_all_pages(f"{url}?page=100")
        assert len(out) == 10
        assert out.osf_incomplete is None
        # from page 1, as before
        assert len(osf_get_all_pages(url, 3)) == 30

    # a page that fails is still reported, with the numbers of what was asked
    monkeypatch.setattr(osf, "_osf_get_one_page", _one_page(drop=(4,)))
    with pytest.warns(UserWarning, match="only 30 of the 40 items"):
        out = osf_get_all_pages(f"{url}?page=2", 5)
    assert out.osf_incomplete == {"expected": 40, "got": 30}


def test_osf_items_before() -> None:
    meta = {"links": {"meta": {"per_page": 10}}}
    assert _osf_items_before(f"{API}/x/?page=3", meta) == 20
    assert _osf_items_before(f"{API}/x/?a=1&page=1", meta) == 0
    assert _osf_items_before(f"{API}/x/", meta) == 0
    assert _osf_items_before(f"{API}/x/?page=3", {}) == 0


def test_the_walk_of_the_nodes_says_so_when_the_components_of_a_node_are_not_listed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # a failed listing was read as "no components", so a whole branch was not downloaded and
    # nothing said so
    from metacheck import http
    from metacheck.archives import osf_helpers

    def no_request(*a: Any, **k: Any) -> Any:
        raise RuntimeError("no web request in this test")

    def pages(url: str, *a: Any, **k: Any) -> Any:
        if "/nodes/abcde/children/" in url:
            return osf.OsfResult(
                [
                    {"id": "child", "attributes": {"title": "Child"}},
                    {"id": "other", "attributes": {"title": "Other"}},
                ]
            )
        if "/nodes/child/children/" in url:
            return _osf_error_result("request_failed")
        return osf.OsfResult()

    monkeypatch.setattr(http, "request", no_request)
    monkeypatch.setattr(osf_helpers, "_osf_tree", lambda *a, **k: None)
    monkeypatch.setattr(osf, "osf_get_all_pages", pages)
    with pytest.warns(UserWarning, match="did not list the components of child"):
        nodes = osf_all._osf_walk_nodes("abcde")
    assert nodes["osf_id"].tolist() == ["abcde", "child", "other"]


def test_one_project_that_stops_with_an_error_does_not_stop_the_others(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def download_all(osf_id: str, download_to: str, **kw: Any) -> pd.DataFrame:
        if osf_id == "fghij":
            raise RuntimeError("disk full")
        return pd.DataFrame(
            {"folder": [osf_id], "osf_project": [osf_id], "files": [1], "downloaded": [True]}
        )

    monkeypatch.setattr(osf, "osf_type", lambda guid: ["nodes"] * len(guid))
    monkeypatch.setattr(osf_all, "_osf_download_all", download_all)
    with pytest.warns(UserWarning, match="fghij resulted in an error"):
        dl = osf_file_download(
            ["abcde", "fghij", "klmno"], str(tmp_path), mode="all", metadata=False
        )
    assert dl["osf_project"].tolist() == ["abcde", "klmno"]


def _guid_answer(data: dict[str, Any]) -> dict[str, Any]:
    return {"data": data}


def test_osf_lookup_reads_a_registration_and_a_projects_registrations_in_one_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []
    reg = {
        "id": "reg01",
        "type": "registrations",
        "attributes": {"title": "Prereg", "registration_supplement": "OSF Preregistration"},
        "embeds": {"registrations": {"data": []}},
    }
    node = {
        "id": "abcde",
        "type": "nodes",
        "attributes": {"title": "Project"},
        "embeds": {
            "registrations": {
                "data": [{"id": "r1", "type": "registrations", "embeds": {"x": 1}}],
                "links": {"meta": {"total": 2}},
            }
        },
    }

    def page(url: str) -> Any:
        asked.append(url)
        if "/guids/reg01/" in url:
            return _guid_answer(reg)
        if "/guids/abcde/" in url:
            return _guid_answer(node)
        if "/nodes/abcde/registrations/" in url:
            return {"data": [{"id": "r1", "type": "registrations"}, {"id": "r2"}]}
        if "/guids/fil01/" in url:
            out = _osf_error_result("request_failed")
            out.osf_status = 400
            return out
        if "/guids/gone1/" in url:
            return _osf_error_result("gone")
        return _osf_error_result("request_failed")

    monkeypatch.setattr(osf, "_osf_get_one_page", page)
    monkeypatch.setattr(osf, "osf_type", lambda guid: "files")
    with local_options({"metacheck.osf.cache": True, "metacheck.osf.delay": 0}):
        osf_cache_clear()
        try:
            r = _osf_lookup("https://osf.io/reg01")
            assert r["type"] == "registrations"
            assert r["info"]["id"] == "reg01"
            assert "embeds" not in r["info"]
            assert asked == [f"{API}/guids/reg01/?embed=registrations"]

            # a project with more registrations than the answer embeds is asked for the list
            p = _osf_lookup("https://osf.io/abcde/?view_only=0123abcdef")
            assert p["type"] == "nodes"
            assert [x["id"] for x in p["registrations"]] == ["r1", "r2"]
            assert asked[1:] == [
                f"{API}/guids/abcde/?embed=registrations&view_only=0123abcdef",
                f"{API}/nodes/abcde/registrations/?view_only=0123abcdef",
            ]

            # a file: the OSF calls the request wrong (400) and the type is asked alone
            assert _osf_lookup("fil01")["type"] == "files"
            # a refused id is inaccessible; a failed request says nothing and is not kept
            assert _osf_lookup("gone1")["type"] == "inaccessible"
            assert _osf_lookup("fail1")["type"] == "unreachable"
            n = len(asked)
            _osf_lookup("fail1")
            assert len(asked) > n
            # the answers that were given are kept for the session
            n = len(asked)
            assert _osf_lookup("https://osf.io/reg01/")["type"] == "registrations"
            assert len(asked) == n
            # no valid id
            assert _osf_lookup(None)["type"] is None
        finally:
            osf_cache_clear()


def test_osf_lookup_keeps_what_one_token_sees_from_the_others(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """On a server the senders' own tokens take turns in one process."""
    asked: list[str] = []
    public = False
    now = [1000.0]

    def page(url: str, simplify: bool = True) -> Any:
        from metacheck.archives.osf_helpers import osf_pat

        asked.append(url)
        if osf_pat() != "the owner's" and not public:
            return _osf_error_result("forbidden")
        return _guid_answer({"id": "abcde", "type": "nodes", "attributes": {"title": "Private"}})

    def lookup(token: str) -> Any:
        with local_options({"metacheck.osf.pat": token}):
            return _osf_lookup("https://osf.io/abcde")["type"]

    monkeypatch.setattr(osf, "_osf_get_one_page", page)
    clock = SimpleNamespace(**{**vars(time), "monotonic": lambda: now[0]})
    monkeypatch.setattr(osf, "time", clock)
    with local_options({"metacheck.osf.cache": True, "metacheck.osf.delay": 0}):
        osf_cache_clear()
        try:
            # each sender gets the answer to a request with their own token, in either order
            assert lookup("the owner's") == "nodes"
            assert lookup("") == "inaccessible"
            assert lookup("another") == "inaccessible"
            assert lookup("the owner's") == "nodes"
            assert len(asked) == 3
            # a refusal is not asked again at once, as one paper names a link more than once
            assert lookup("") == "inaccessible"
            assert len(asked) == 3
            # the project is made public: seen once the refusal is as old as a listing may be
            public = True
            now[0] += 299
            assert lookup("") == "inaccessible"
            now[0] += 2
            assert lookup("") == "nodes"
        finally:
            osf_cache_clear()


def test_osf_record_simplify_drops_the_embedded_records() -> None:
    assert _osf_record_simplify({"id": "a", "embeds": {"b": 1}, "attributes": {}}) == {
        "id": "a",
        "attributes": {},
    }


def test_local_files_leaves_out_installed_software_such_as_node_modules(tmp_path: Path) -> None:
    # (#763)
    from metacheck.archives.local import local_files

    (tmp_path / "node_modules" / "pkg").mkdir(parents=True)
    (tmp_path / "node_modules" / "pkg" / "package.json").write_text("{}\n")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "a.cpython-312.pyc").write_bytes(b"x")
    (tmp_path / "analysis.R").write_text("x <- 1\n")
    f = local_files(str(tmp_path), recursive=True)
    # a file that does not belong in a repository (__pycache__) stays, for repo_check
    assert sorted(f["file_name"].tolist()) == ["a.cpython-312.pyc", "analysis.R"]


def test_osf_info_the_result_kept_for_the_session_depends_on_id_col(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # a table with two link columns: id_col = 2 returned what was kept for id_col = 1
    def info(osf_id: Any, *a: Any, **k: Any) -> pd.DataFrame:
        ids = osf_id if isinstance(osf_id, list) else [osf_id]
        return pd.DataFrame(
            {"osf_id": ids, "name": [f"project {i}" for i in ids], "osf_type": "nodes"}
        )

    links = pd.DataFrame({"first": ["https://osf.io/abcde"], "second": ["https://osf.io/fghij"]})
    with local_options({"metacheck.osf.cache": True}):
        osf_cache_clear()
        try:
            from metacheck.archives import osf_helpers

            monkeypatch.setattr(osf_helpers, "_osf_info", info)
            by_first = osf.osf_info(links, id_col=1)
            by_second = osf.osf_info(links, id_col=2)
            assert by_first["osf_id"].tolist() == ["abcde"]
            assert by_second["osf_id"].tolist() == ["fghij"]

            # the same question again is answered from what was kept
            def asked_again(*a: Any, **k: Any) -> Any:
                raise RuntimeError("asked again")

            monkeypatch.setattr(osf_helpers, "_osf_info", asked_again)
            again = osf.osf_info(links, id_col="second")
            assert again["osf_id"].tolist() == ["fghij"]
        finally:
            osf_cache_clear()


def test_a_refused_add_on_folder_does_not_stop_the_download(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from metacheck.archives import osf_helpers

    api = osf._api()
    parse_real = osf_helpers._osf_parse_response

    def pages(url: str, *a: Any, **k: Any) -> Any:
        if url.endswith("/files/"):
            return osf.OsfResult(
                [
                    {"id": "p", "attributes": {"provider": "osfstorage"}},
                    {"id": "q", "attributes": {"provider": "github"}},
                ]
            )
        if url.endswith("/files/github/"):
            return osf.OsfResult([{"id": "x"}])
        # the listing of the folder "sub" is refused
        return _osf_error_result("forbidden")

    def parse(resp: Any, *a: Any, **k: Any) -> Any:
        if isinstance(resp, list) and len(resp) == 1 and resp[0].get("id") == "x":
            return pd.DataFrame(
                {
                    "osf_id": ["d1"],
                    "kind": ["folder"],
                    "files": [f"{api}/nodes/abcde/files/github/sub/"],
                    "download_url": [None],
                    "path": ["/sub/"],
                    "name": ["sub"],
                }
            )
        return parse_real(resp, *a, **k)

    monkeypatch.setattr(osf, "osf_get_all_pages", pages)
    monkeypatch.setattr(osf_helpers, "_osf_parse_response", parse)
    res = osf_all._osf_download_addons("abcde", str(tmp_path))
    assert res == {"files": 0, "bytes": 0}
