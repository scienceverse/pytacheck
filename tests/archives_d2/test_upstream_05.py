"""metacheck 0.4.4.40 to 0.5.2.26 changes to ldbase_info() (A2-6).

Port of the test added to test-archive-ldbase.R.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from metacheck import utils
from metacheck.archives import ldbase as ld
from metacheck.archives.ldbase import _read_html, ldbase_info
from metacheck.utils import local_options

PROJ = _read_html(
    "<html><body><h1>Project: P</h1><ul><li class='project-tree-view-item-current'>"
    "<a href='/datasets/11111111-1111-1111-1111-111111111111'>a</a>"
    "<a href='/datasets/22222222-2222-2222-2222-222222222222'>b</a></li></ul></body></html>"
)
ITEM = _read_html(
    "<html><body><h1>Dataset: D1</h1><div class='field--name-field-file-upload'>"
    "<a href='/system/files/d1.csv'>f</a></div></body></html>"
)
UNTITLED = _read_html(
    "<html><body><div class='field--name-field-file-upload'>"
    "<a href='/system/files/d2.csv'>f</a></div></body></html>"
)
URL = "https://ldbase.org/projects/09609d82-c45f-4442-8c0c-d136191bdc50"


def test_ldbase_info_warns_and_marks_a_project_of_which_an_item_page_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(utils, "online", lambda *a, **k: True)

    def first(url: str) -> Any:
        if "projects" in url:
            return PROJ
        return ITEM if "1111" in url else "HTTP 500"

    def second(url: str) -> Any:
        if "projects" in url:
            return PROJ
        return ITEM if "1111" in url else UNTITLED

    with local_options({"metacheck.repo_info_cache.dir": str(tmp_path)}):
        # the second item's page fails
        monkeypatch.setattr(ld, "_ldbase_get", first)
        with pytest.warns(UserWarning, match="1 of 2 items"):
            x = ldbase_info(URL, cache=True)
        assert bool(x["files_incomplete"].iloc[0]) is True
        assert x["files"].iloc[0]["file_name"].tolist() == ["d1.csv"]

        # the incomplete listing was not stored: the next run reads the pages again; an item
        # without a title gets a folder named after its address
        monkeypatch.setattr(ld, "_ldbase_get", second)
        x = ldbase_info(URL, cache=True)
        assert bool(x["files_incomplete"].iloc[0]) is False
        assert x["files"].iloc[0]["file_path"].tolist() == [
            "D1/d1.csv",
            "22222222-2222-2222-2222-222222222222/d2.csv",
        ]


def test_researchdata4tu_info_sends_the_4tu_token_not_the_figshare_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # (A2-2)
    import httpx

    from metacheck.archives import figshare
    from metacheck.archives.fourtu import researchdata4tu_info
    from metacheck.utils import get_option

    sent: list[str | None] = []

    def query(url: str, req_func: Any = None, *a: Any, **k: Any) -> httpx.Response:
        spec = req_func({"method": "GET", "url": url, "headers": {}})
        sent.append(spec["headers"].get("Authorization"))
        return httpx.Response(
            200,
            json={"title": "t", "doi": "10.4121/1", "files": []},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(utils, "online", lambda *a, **k: True)
    monkeypatch.setattr(figshare, "_query", query)
    with local_options(
        {
            "metacheck.figshare.pat": "FIGSHARE-SECRET",
            "metacheck.researchdata4tu.pat": "4TU-SECRET",
        }
    ):
        info = researchdata4tu_info("https://doi.org/10.4121/16766929.v1")
        assert sent and set(sent) == {"token 4TU-SECRET"}
        assert info["title"].tolist() == ["t"]
        # the Figshare token is back in place afterwards
        assert get_option("metacheck.figshare.pat") == "FIGSHARE-SECRET"
