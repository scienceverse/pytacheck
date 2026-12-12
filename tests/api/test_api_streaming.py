"""Extended paper modules, package-module separation, and NDJSON streaming on /paper/check."""

from __future__ import annotations

import orjson
import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

import metacheck as pc
from metacheck.api.app import available_modules, create_app
from metacheck.report import report_module_run, report_progress

EXTENDED_PAPER_MODULES = (
    "all_p_values",
    "coi_check",
    "open_practices",
    "ethics_check",
    "funding_check",
    "prereg_check",
)


@pytest.fixture(scope="module")
def client() -> TestClient:
    return TestClient(create_app())


@pytest.fixture(scope="module")
def offline_paper_json() -> bytes:
    """Demo paper copy with external URLs neutralized so prereg_check runs offline cleanly."""
    doc = orjson.loads(pc.demofile("json").read_bytes())
    doc["url"] = []
    for row in doc["text"]:
        if isinstance(row.get("text"), str):
            for host in ("osf.io/", "aspredicted.org/"):
                row["text"] = row["text"].replace(f"https://{host}", "https://example.invalid/")
                row["text"] = row["text"].replace(f"http://{host}", "http://example.invalid/")
                row["text"] = row["text"].replace(host, "example.invalid/")
    return orjson.dumps(doc)


def upload(data: bytes, name: str = "paper.json") -> dict:
    return {"file": (name, data, "application/json")}


def _parse_ndjson(body: bytes) -> list[dict]:
    lines = [line for line in body.splitlines() if line.strip()]
    return [orjson.loads(line) for line in lines]


def test_paper_modules_expose_extended_and_exclude_package_modules(
    client: TestClient, offline_paper_json: bytes
) -> None:
    mods = client.get("/paper/modules").json()["modules"]
    assert mods == available_modules()
    for mod in EXTENDED_PAPER_MODULES:
        assert mod in mods, f"{mod} missing from GET /paper/modules"
    assert "data_check" not in mods
    assert "code_check" not in mods

    for pkg_mod in ("data_check", "code_check"):
        r_check = client.post(
            "/paper/check",
            files=upload(offline_paper_json),
            data={"modules": pkg_mod, "report": "false"},
        )
        assert r_check.status_code == 400
        assert f"Invalid modules: {pkg_mod}" in r_check.json()["error"]

        r_single = client.post(
            "/paper/module",
            files=upload(offline_paper_json),
            data={"name": pkg_mod},
        )
        assert r_single.status_code == 400
        assert "not found" in r_single.json()["error"]


def test_extended_paper_modules_run_on_paper_check(
    client: TestClient, offline_paper_json: bytes
) -> None:
    r = client.post(
        "/paper/check",
        files=upload(offline_paper_json),
        data={"modules": ",".join(EXTENDED_PAPER_MODULES), "report": "false"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body["modules_run"]) == set(EXTENDED_PAPER_MODULES)
    for mod in EXTENDED_PAPER_MODULES:
        assert mod in body["results"]
        assert body["results"][mod]["traffic_light"] != "fail"


def test_report_progress_emits_start_complete_and_error(monkeypatch: pytest.MonkeyPatch) -> None:
    paper = pc.demopaper()
    events: list[dict] = []
    real_module_run = pc.module.module_run

    def flaky(op: object, mod: object, **kwargs: object) -> object:
        if mod == "stat_check":
            raise RuntimeError("boom")
        return real_module_run(op, mod, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr("metacheck.report.report.module_run", flaky)
    with report_progress(events.append):
        out = report_module_run(paper, ["marginal", "stat_check", "all_p_values"])

    assert set(out) == {"marginal", "stat_check", "all_p_values"}
    assert [(e["event"], e["module"], e["completed"], e["total"]) for e in events] == [
        ("module_start", "marginal", 0, 3),
        ("module_complete", "marginal", 1, 3),
        ("module_start", "stat_check", 1, 3),
        ("module_error", "stat_check", 2, 3),
        ("module_start", "all_p_values", 2, 3),
        ("module_complete", "all_p_values", 3, 3),
    ]
    assert events[3]["status"] == "fail" and events[3]["error"] == "boom"

    # A failing callback never aborts report_module_run.
    def bad_callback(_ev: dict) -> None:
        raise ValueError("listener broke")

    with report_progress(bad_callback):
        out_ok = report_module_run(paper, ["marginal"])
    assert "marginal" in out_ok


@pytest.mark.parametrize("trigger", ["query", "accept", "form"])
def test_paper_check_ndjson_streaming_matches_json_contract(
    client: TestClient, offline_paper_json: bytes, trigger: str
) -> None:
    selected = "marginal,all_p_values,coi_check,ethics_check"
    plain = client.post(
        "/paper/check",
        files=upload(offline_paper_json),
        data={"modules": selected, "report": "false"},
    )
    assert plain.status_code == 200
    assert plain.headers["content-type"].startswith("application/json")
    expected = plain.json()

    url = "/paper/check?stream=ndjson" if trigger == "query" else "/paper/check"
    headers = {"Accept": "application/x-ndjson"} if trigger == "accept" else {}
    data = {"modules": selected, "report": "false"}
    if trigger == "form":
        data["stream"] = "ndjson"

    streamed = client.post(url, files=upload(offline_paper_json), data=data, headers=headers)
    assert streamed.status_code == 200, streamed.text
    assert streamed.headers["content-type"].startswith("application/x-ndjson")
    events = _parse_ndjson(streamed.content)
    assert events[-1]["event"] == "complete"
    assert events[-1]["completed"] == 4
    assert events[-1]["total"] == 4
    assert events[-1]["result"] == expected

    # Note: ethics_check is always ordered last in _run_modules
    starts = [e for e in events if e["event"] == "module_start"]
    completes = [e for e in events if e["event"] == "module_complete"]
    assert len(starts) == 4 and len(completes) == 4
    assert starts[-1]["module"] == "ethics_check"
    assert [e["completed"] for e in starts] == [0, 1, 2, 3]
    assert [e["completed"] for e in completes] == [1, 2, 3, 4]
    for comp in completes:
        assert comp["status"] == expected["results"][comp["module"]]["traffic_light"]
        for key in ("module", "title", "table", "summary_text", "report", "traffic_light"):
            assert comp["result"][key] == expected["results"][comp["module"]][key]


def test_paper_check_ndjson_module_error_continues_run(
    client: TestClient, offline_paper_json: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_module_run = pc.module.module_run

    def flaky(op: object, mod: object, **kwargs: object) -> object:
        if mod == "stat_check":
            raise RuntimeError("module blew up")
        return real_module_run(op, mod, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr("metacheck.report.report.module_run", flaky)
    r = client.post(
        "/paper/check?stream=ndjson",
        files=upload(offline_paper_json),
        data={"modules": "marginal,stat_check,all_p_values", "report": "false"},
    )
    assert r.status_code == 200, r.text
    events = _parse_ndjson(r.content)
    by_mod = {
        (e["event"], e["module"]): e
        for e in events
        if e["event"] in ("module_complete", "module_error")
    }
    assert ("module_complete", "marginal") in by_mod
    assert ("module_error", "stat_check") in by_mod
    assert by_mod[("module_error", "stat_check")]["error"] == "module blew up"
    assert by_mod[("module_error", "stat_check")]["status"] == "fail"
    assert ("module_complete", "all_p_values") in by_mod
    assert events[-1]["event"] == "complete"
    assert events[-1]["result"]["results"]["stat_check"]["traffic_light"] == "fail"


def test_paper_check_ndjson_validation_errors(
    client: TestClient, offline_paper_json: bytes
) -> None:
    bad_stream = client.post(
        "/paper/check?stream=xml",
        files=upload(offline_paper_json),
        data={"modules": "marginal"},
    )
    assert bad_stream.status_code == 400
    assert "Invalid stream format" in bad_stream.json()["error"]

    bad_mod = client.post(
        "/paper/check?stream=ndjson",
        files=upload(offline_paper_json),
        data={"modules": "data_check"},
    )
    assert bad_mod.status_code == 400
    assert "Invalid modules: data_check" in bad_mod.json()["error"]

    bad_json = client.post(
        "/paper/check?stream=ndjson",
        files=upload(b"{broken"),
        data={"modules": "marginal"},
    )
    assert bad_json.status_code == 400
