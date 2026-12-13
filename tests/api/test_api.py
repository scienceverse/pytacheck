"""The FastAPI port of metacheck's plumber API (tests mirror test-plumber-*.R)."""

from __future__ import annotations

import orjson
import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

import metacheck as pc
from metacheck.api.app import create_app, parse_bool


@pytest.fixture(scope="module")
def client() -> TestClient:
    return TestClient(create_app())


@pytest.fixture(scope="module")
def demo_json() -> bytes:
    return pc.demofile("json").read_bytes()


def upload(data: bytes, name: str = "paper.json") -> dict:
    return {"file": (name, data, "application/json")}


def test_health(client: TestClient) -> None:
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"  # plain JSON: scalars are not boxed (D79)


def test_modules(client: TestClient) -> None:
    body = client.get("/paper/modules").json()
    assert "marginal" in body["modules"]
    assert body["count"] == len(body["modules"])


def test_info_default_fields(client: TestClient, demo_json: bytes) -> None:
    rows = client.post("/paper/info", files=upload(demo_json)).json()
    assert rows[0]["title"] == "To Err is Human: An Empirical Investigation"
    assert rows[0]["paper_id"] == "to_err_is_human"
    # D79: every column is present, missing cells are null
    assert list(rows[0]) == ["paper_id", "title", "keywords", "doi", "description"]
    assert rows[0]["description"] is None


def test_authors_and_references(client: TestClient, demo_json: bytes) -> None:
    authors = client.post("/paper/authors", files=upload(demo_json)).json()
    assert [a["family"] for a in authors] == ["Lakens", "Debruine", "Werner"]
    refs = client.post("/paper/references", files=upload(demo_json)).json()
    assert len(refs) == 5
    xrefs = client.post("/paper/cross-references", files=upload(demo_json)).json()
    assert len(xrefs) == 5


def test_search(client: TestClient, demo_json: bytes) -> None:
    r = client.post("/paper/search", files=upload(demo_json), data={"pattern": "significant"})
    assert r.status_code == 200
    assert all("significant" in row["text"].lower() for row in r.json())
    missing = client.post("/paper/search", files=upload(demo_json))
    assert missing.status_code == 400
    assert missing.json() == {"error": "Query parameter 'pattern' is required"}


def test_search_section(client: TestClient, demo_json: bytes) -> None:
    # U2: metacheck forwards `section` to text_search(), which fails ("unused argument")
    def search(**data: str) -> list[dict]:
        r = client.post("/paper/search", files=upload(demo_json), data=data)
        assert r.status_code == 200
        return r.json()

    everywhere = search(pattern="significant")
    assert {row["section_type"] for row in everywhere} == {"abstract", "method"}
    method = search(pattern="significant", section="method")
    assert method == [row for row in everywhere if row["section_type"] == "method"]
    assert search(pattern="significant", section="Method") == method
    both = search(pattern="significant", section="abstract, method", **{"return": "paragraph"})
    assert [row["section_type"] for row in both] == ["abstract", "method", "method"]
    assert search(pattern="significant", section="results") == []
    # the references are searched when asked for
    refs = search(pattern="Psych", section="references")
    assert refs and {row["section_type"] for row in refs} == {"references"}


def test_module_and_check(client: TestClient, demo_json: bytes) -> None:
    r = client.post("/paper/module", files=upload(demo_json), data={"name": "marginal"})
    assert r.status_code == 200
    expected = pc.module_run(pc.demopaper(), "marginal").traffic_light
    assert r.json()["traffic_light"] == expected
    bad = client.post("/paper/module", files=upload(demo_json), data={"name": "nope"})
    assert bad.status_code == 400
    check = client.post(
        "/paper/check", files=upload(demo_json), data={"modules": "marginal", "report": "false"}
    ).json()
    assert check["modules_run"] == ["marginal"]
    assert check["results"]["marginal"]["traffic_light"] == expected
    assert check["report_html"] == ""
    assert isinstance(check["metacheck_version"], str)
    # /paper/module runs the module with module_run(): the fields of /paper/check first,
    # without the copy of the paper
    body = r.json()
    assert list(body)[:7] == [
        "module",
        "title",
        "table",
        "summary_table",
        "summary_text",
        "report",
        "traffic_light",
    ]
    assert "paper" not in body and "prev_outputs" not in body


def test_run_modules_runs_one_chain_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    from metacheck.api.app import _run_modules
    from metacheck.module import ModuleOutput

    ran: list = []

    def fake(paper: object, modules: list, args: dict | None = None) -> dict:
        ran.append((list(modules), args))
        return {
            m: ModuleOutput(module=m, title=m, section=None if m == "marginal" else "method")  # type: ignore[arg-type]
            for m in modules
        }

    monkeypatch.setattr("metacheck.report.report.report_module_run", fake)
    out = _run_modules(
        None,
        [("ethics_check", {}), ("marginal", {"x": 1}), ("code_check", {}), ("repo_check", {})],
    )
    # repo_check first, then the file checks, ethics_check last (R-12)
    assert ran == [
        (["repo_check", "code_check", "marginal", "ethics_check"], {"marginal": {"x": 1}})
    ]
    # a module without a section (it failed) gets "general"
    assert out["marginal"].section == "general" and out["repo_check"].section == "method"


def _spy_module(seen: list) -> object:
    """A module_run() that records the key options it runs under."""
    from metacheck.module import ModuleOutput
    from metacheck.utils import get_option

    def run(_paper: object, name: str, *_a: object, **_k: object) -> ModuleOutput:
        seen.append(
            {
                "github": get_option("metacheck.github.pat"),
                "osf": get_option("metacheck.osf.pat"),
                "shared": get_option("metacheck.keys.shared"),
            }
        )
        return ModuleOutput(module=name, title=name, section="general", traffic_light="na")

    return run


def test_module_uses_the_senders_own_keys_for_that_request_only(
    client: TestClient, demo_json: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    from metacheck.utils import get_option, options

    old = options({"metacheck.github.pat": None, "metacheck.osf.pat": "server-osf"})
    seen: list = []
    try:
        monkeypatch.setattr("metacheck.module.module_run", _spy_module(seen))
        data = {"name": "marginal", "key_github": " my-gh ", "key_osf": ""}
        r = client.post("/paper/module", files=upload(demo_json), data=data)
        assert r.status_code == 200
        # the sender's key replaces the server's; an empty field keeps the server's
        assert seen[0] == {"github": "my-gh", "osf": "server-osf", "shared": True}
        # and it is gone when the request ends
        assert get_option("metacheck.github.pat") is None
        assert get_option("metacheck.osf.pat") == "server-osf"
        r = client.post("/paper/module", files=upload(demo_json), data={"name": "marginal"})
        assert r.status_code == 200
        assert seen[1]["github"] is None
    finally:
        options(old)


def test_a_net_client_may_send_content_type_before_content_disposition(
    client: TestClient, demo_json: bytes
) -> None:
    # .NET's MultipartFormDataContent writes a part's Content-Type first (#498)
    boundary = "----NetBoundary"
    head = (
        f"--{boundary}\r\nContent-Type: application/json\r\n"
        f'Content-Disposition: form-data; name="file"; filename="paper.json"\r\n\r\n'
    )
    tail = (
        f"\r\n--{boundary}\r\nContent-Type: text/plain\r\n"
        f'Content-Disposition: form-data; name="name"\r\n\r\nmarginal'
        f"\r\n--{boundary}--\r\n"
    )
    r = client.post(
        "/paper/module",
        content=head.encode() + demo_json + tail.encode(),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    assert r.status_code == 200, r.text
    assert "traffic_light" in r.json()


def test_upload_validation(client: TestClient, demo_json: bytes) -> None:
    assert client.post("/paper/authors").status_code == 400
    too_many = client.post(
        "/paper/authors", files=[("file", ("a.json", demo_json)), ("file", ("b.json", demo_json))]
    )
    assert too_many.json() == {"error": "Please upload only one file at a time."}
    broken = client.post("/paper/authors", files=upload(b"{not json"))
    assert broken.status_code == 400


def test_parse_bool() -> None:
    assert parse_bool("Yes") is True
    assert parse_bool("0") is False
    assert parse_bool("maybe", default=False) is False
    assert parse_bool(None) is True


def test_default_modules_and_parse_modules_all(
    client: TestClient, demo_json: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Port of test-plumber-helpers.R: API defaults are report()'s defaults, 'all' is every module."""
    from metacheck.api.app import (
        _PACKAGE_ONLY_MODULES,
        _check_selection,
        _r_selection,
        available_modules,
        default_modules,
        parse_modules,
    )
    from metacheck.module import ModuleOutput
    from metacheck.report.report import DEFAULT_MODULES

    expected_default = [m for m in DEFAULT_MODULES if m not in _PACKAGE_ONLY_MODULES]
    assert default_modules() == expected_default
    assert parse_modules(None) == expected_default
    assert parse_modules("") == expected_default

    # opt-in / non-default modules are excluded from defaults, but exposed in available_modules
    avail = available_modules()
    for mod in ("author_check", "license_check", "figure_table_refs", "tortured_phrases"):
        assert mod not in parse_modules(None)
        assert mod in avail

    # modules=all (any case) selects every available paper module
    assert parse_modules("all") == avail
    assert parse_modules("ALL") == avail
    assert parse_modules("power, tortured_phrases") == ["power", "tortured_phrases"]

    # _check_selection uses report() defaults when modules and preset are omitted
    monkeypatch.delenv("METACHECK_PRESET", raising=False)
    monkeypatch.delenv("PYTACHECK_PRESET", raising=False)
    assert [m for m, _ in _check_selection({})] == expected_default
    assert [m for m, _ in _check_selection({"modules": "all"})] == avail

    # _r_selection uses report() defaults for R modules and supports modules=all
    r_avail = ["marginal", "stat_check", "tortured_phrases", "author_check"]
    monkeypatch.setattr("metacheck.api.app._r_modules", lambda: r_avail)
    assert [m for m, _ in _r_selection({})] == ["stat_check", "marginal"]
    assert [m for m, _ in _r_selection({"modules": "all"})] == r_avail
    assert [m for m, _ in _r_selection({"modules": "ALL"})] == r_avail

    # /paper/check with omitted modules runs default_modules(); with modules=all runs all available
    ran: list[list[str]] = []

    def fake_run(_paper: object, entries: list, **_kwargs: object) -> dict:
        names = [str(ref) for ref, _ in entries]
        ran.append(names)
        return {
            m: ModuleOutput(module=m, title=m, section="general", traffic_light="green")
            for m in names
        }

    monkeypatch.setattr("metacheck.api.app._run_modules", fake_run)
    r_default = client.post("/paper/check", files=upload(demo_json), data={"report": "false"})
    assert r_default.status_code == 200, r_default.text
    assert r_default.json()["modules_run"] == expected_default

    r_all = client.post(
        "/paper/check",
        files=upload(demo_json),
        data={"modules": "all", "report": "false"},
    )
    assert r_all.status_code == 200, r_all.text
    assert r_all.json()["modules_run"] == avail
    assert ran == [expected_default, avail]


def test_plain_json_values() -> None:
    """D79: full-precision numbers, null for missing and non-finite values, every column."""
    import numpy as np
    import pandas as pd

    from metacheck.api.app import _json

    frame = pd.DataFrame(
        {
            "x": [0.123456789012, np.nan, np.inf],
            "n": pd.array([1, None, 3], dtype="Int64"),
            "s": pd.array(["a", None, "c"], dtype="string"),
            "b": pd.array([True, None, False], dtype="boolean"),
            "l": [[1, 2], [], None],
        }
    )
    body = {"table": frame, "none": None, "scalar": np.float64(2.5), "big": 1e300}
    assert orjson.loads(_json(body).body) == {
        "table": [
            {"x": 0.123456789012, "n": 1, "s": "a", "b": True, "l": [1, 2]},
            {"x": None, "n": None, "s": None, "b": None, "l": []},
            {"x": None, "n": 3, "s": "c", "b": False, "l": None},
        ],
        "none": None,
        "scalar": 2.5,
        "big": 1e300,
    }


def test_paper_check_batch(client: TestClient, demo_json: bytes) -> None:
    # Missing files -> 400
    assert client.post("/paper/check/batch").status_code == 400
    # engine=r -> 400
    r_eng = client.post(
        "/paper/check/batch",
        files=[("file", ("a.json", demo_json))],
        data={"modules": "stat_check", "engine": "r"},
    )
    assert r_eng.status_code == 400
    # Valid 2-paper batch on Python engine
    r = client.post(
        "/paper/check/batch",
        files=[("file", ("a.json", demo_json)), ("file", ("b.json", demo_json))],
        data={"modules": "stat_check,funding_check", "report": "false"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["engine"] == "python"
    assert body["paper_count"] == 2
    assert len(body["papers"]) == 2
    assert body["modules_run"] == ["stat_check", "funding_check"]
    assert set(body["results"]) == {"stat_check", "funding_check"}
    assert body["report_html"] == ""
    assert body["report_style_used"] is None
