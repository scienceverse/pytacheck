"""metacheck bugs fixed in the GitHub and Zenodo ports (docs/UPSTREAM_ISSUES.md).

The parity cases of these fixes are marked ``known_divergence``; these tests
pin the fixed behaviour.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import httpx
import pandas as pd
import pytest
import respx

from metacheck.archives import github
from metacheck.archives.github import github_files, github_languages
from metacheck.archives.zenodo import _zenodo_info

JSON = {"Content-Type": "application/json"}


@pytest.fixture
def gh(monkeypatch: pytest.MonkeyPatch) -> Iterator[respx.MockRouter]:
    """GitHub answered by respx; every repository exists, no token."""
    monkeypatch.setattr(github, "_github_token", lambda: None)
    with respx.mock(assert_all_called=False) as router:
        router.head(url__startswith="https://github.com/").mock(return_value=httpx.Response(200))
        yield router


def _entry(path: str, kind: str = "file") -> dict[str, Any]:
    return {
        "name": path.rsplit("/", 1)[-1],
        "path": path,
        "type": kind,
        "size": 10,
        "download_url": None if kind == "dir" else f"https://raw.example/{path}",
    }


def test_github_files_passes_dir_on_for_several_repositories(gh: respx.MockRouter) -> None:
    # U48: metacheck lists each repository from its root
    api = "https://api.github.com/repos"
    gh.get(f"{api}/o/a/contents/data").mock(
        return_value=httpx.Response(200, json=[_entry("data/x.csv")], headers=JSON)
    )
    gh.get(f"{api}/o/b/contents/data").mock(
        return_value=httpx.Response(200, json=[_entry("data/y.csv")], headers=JSON)
    )
    gh.route().mock(return_value=httpx.Response(404, json={"message": "Not Found"}, headers=JSON))
    out = github_files(["o/a", "o/b"], dir="data")
    assert out["path"].tolist() == ["data/x.csv", "data/y.csv"]
    # none can be listed: the repositories as given (metacheck 0.5; the join failed)
    none = github_files(["o/c", "o/d"])
    assert list(none.columns) == ["repo"]
    assert none["repo"].tolist() == ["o/c", "o/d"]


def test_github_files_single_file_and_empty_listings(gh: respx.MockRouter) -> None:
    # U48: a file path is listed as one object and an empty folder as [];
    # metacheck fails on both
    api = "https://api.github.com/repos/o/a/contents"
    gh.get(f"{api}/README.md").mock(
        return_value=httpx.Response(200, json=_entry("README.md"), headers=JSON)
    )
    gh.get(f"{api}/empty").mock(return_value=httpx.Response(200, json=[], headers=JSON))
    one = github_files("o/a", dir="README.md")
    assert one["path"].tolist() == ["README.md"]
    assert one["type"].tolist() == ["text"]
    empty = github_files("o/a", dir="empty")
    assert len(empty) == 0
    assert "path" in empty.columns


def test_github_languages_error_body_is_no_languages(gh: respx.MockRouter) -> None:
    # U48: metacheck reads the error body as languages named after its fields
    api = "https://api.github.com/repos"
    gh.get(f"{api}/o/a/languages").mock(
        return_value=httpx.Response(
            403,
            json={"message": "API rate limit exceeded", "documentation_url": "x"},
            headers=JSON,
        )
    )
    gh.get(f"{api}/o/b/languages").mock(
        return_value=httpx.Response(200, json={"R": 1200, "Python": 30}, headers=JSON)
    )
    # an error answer gives one row without a language, as a repository with none does
    none = github_languages("o/a")
    assert none["repo"].tolist() == ["o/a"]
    assert pd.isna(none["language"].iloc[0]) and pd.isna(none["bytes"].iloc[0])
    both = github_languages(["o/a", "o/b"])
    assert both["repo"].tolist() == ["o/a", "o/b", "o/b"]
    assert both["language"].tolist()[1:] == ["R", "Python"]


def test_zenodo_string_license() -> None:
    # U34: older records give the licence as a plain string; metacheck's
    # `metadata$license$id` fails on it
    body = {
        "id": 42,
        "doi": "10.5281/zenodo.42",
        "metadata": {"title": "Old record", "license": "cc-by"},
        "files": [],
    }
    resp = httpx.Response(
        200,
        json=body,
        headers=JSON,
        request=httpx.Request("GET", "https://zenodo.org/api/records/42"),
    )
    info = _zenodo_info("42", resp=resp)
    assert info["license"].tolist() == ["cc-by"]
    assert info["title"].tolist() == ["Old record"]


@pytest.mark.parametrize("fn", ["github_links", "gitlab_links", "zenodo_links"])
def test_links_of_an_empty_paper_list(fn: str) -> None:
    # U79: text_search() of an empty paper list is a typed empty table (metacheck 0.4.3.x),
    # so the (empty) link table has the columns of a non-empty one: github_links() and
    # gitlab_links() select href, text_id and paper_id; zenodo_links() keeps link_text
    import metacheck as pc

    links = getattr(pc, fn)(pc.PaperList([]))
    assert len(links) == 0
    cols = ["href", "link_text"] if fn == "zenodo_links" else ["href"]
    assert list(links.columns[: len(cols) + 2]) == [*cols, "text_id", "paper_id"]
    assert str(links["href"].dtype) == "string"


def test_links_of_a_12x_paper() -> None:
    # U196: a 12.x paper's url table starts with url_id; the links are searched
    # in href (metacheck searched the first column and found none)
    from pathlib import Path

    import metacheck as pc

    tei = Path(__file__).parents[1] / "io" / "fixtures" / "edge_body.tei.xml"
    paper = pc.read(tei)
    assert list(pc.paper_table(paper, "url").columns[:2]) == ["url_id", "href"]
    links = pc.github_links(paper)
    assert links["href"].tolist() == ["https://github.com/a/b"]
    assert links["paper_id"].tolist() == ["edge_body.tei"]
    older = pc.github_links(pc.read(tei, schema_version=None))
    assert older["href"].tolist() == links["href"].tolist()
    assert older["text_id"].tolist() == links["text_id"].tolist()

    # a gitlab link in the same place
    urls = pc.paper_table(paper, "url")
    paper.url = urls.assign(href=urls["href"].str.replace("github.com", "gitlab.com"))
    assert pc.gitlab_links(paper)["href"].tolist() == ["https://gitlab.com/a/b"]
