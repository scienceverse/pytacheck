"""``report_style=checklist`` on ``POST /paper/check`` (fake R and real R)."""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

import metacheck as pc
from metacheck import rengine
from metacheck.api.app import create_app

SIX = ["power", "marginal", "stat_check", "stat_effect_size", "stat_p_exact", "stat_p_nonsig"]
ANSWER = Path(__file__).resolve().parent / "data" / "r_six_modules.json"


def upload() -> dict:
    return {"file": ("paper.json", pc.demofile("json").read_bytes(), "application/json")}


@pytest.fixture
def client(fake_r: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.delenv("METACHECK_API_ENGINE", raising=False)
    return TestClient(create_app())


@pytest.fixture
def real_r(monkeypatch: pytest.MonkeyPatch) -> rengine.REngineInfo:
    monkeypatch.delenv("METACHECK_API_ENGINE", raising=False)
    monkeypatch.setattr(rengine, "_INFO", {})
    try:
        return rengine.info()
    except rengine.REngineError as exc:
        pytest.skip(f"R metacheck cannot run here: {exc}")


@pytest.fixture
def isolated(real_r: rengine.REngineInfo) -> rengine.Isolation:
    iso = rengine.isolation()
    if not (iso.on and rengine._is_root()):
        pytest.skip(
            "needs root, METACHECK_R_RUN_USER, METACHECK_R_RUN_DIR and an Rscript that drops to "
            "the run user (ci/r-engine/run-tests.sh)"
        )
    return iso


# -- validation (fake R / Python) -----------------------------------------------------


def test_checklist_validation_rejects_python_engine(client: TestClient) -> None:
    r = client.post(
        "/paper/check",
        files=upload(),
        data={"engine": "python", "modules": "marginal", "report_style": "checklist"},
    )
    assert r.status_code == 400
    assert "engine=r" in r.json()["error"]

    # default engine is python: also rejected
    r_default = client.post(
        "/paper/check",
        files=upload(),
        data={"modules": "marginal", "report_style": "checklist"},
    )
    assert r_default.status_code == 400
    assert "engine=r" in r_default.json()["error"]


def test_checklist_validation_rejects_report_false(client: TestClient) -> None:
    r = client.post(
        "/paper/check",
        files=upload(),
        data={
            "engine": "r",
            "modules": "marginal",
            "report": "false",
            "report_style": "checklist",
        },
    )
    assert r.status_code == 400
    assert "report=true" in r.json()["error"]


@pytest.mark.parametrize("engine", ["python", "r"])
def test_unknown_report_style_returns_400(client: TestClient, engine: str) -> None:
    r = client.post(
        "/paper/check",
        files=upload(),
        data={"engine": engine, "modules": "marginal", "report_style": "quarto"},
    )
    assert r.status_code == 400
    assert "Invalid report_style: quarto" in r.json()["error"]


def test_report_style_used_for_default_and_report_false(client: TestClient) -> None:
    py_with = client.post(
        "/paper/check", files=upload(), data={"engine": "python", "modules": "marginal"}
    )
    assert py_with.status_code == 200
    assert py_with.json()["report_style_used"] == "pytacheck"

    py_without = client.post(
        "/paper/check",
        files=upload(),
        data={"engine": "python", "modules": "marginal", "report": "false"},
    )
    assert py_without.status_code == 200
    assert py_without.json()["report_html"] == ""
    assert "report_style_used" not in py_without.json()

    r_with = client.post(
        "/paper/check",
        files=upload(),
        data={"engine": "r", "modules": "marginal", "report_style": "pytacheck"},
    )
    assert r_with.status_code == 200
    assert r_with.json()["report_style_used"] == "pytacheck"

    r_without = client.post(
        "/paper/check",
        files=upload(),
        data={"engine": "r", "modules": "marginal", "report": "false"},
    )
    assert r_without.status_code == 200
    assert r_without.json()["report_html"] == ""
    assert "report_style_used" not in r_without.json()


# -- checklist success & fallback (fake R) --------------------------------------------


def test_checklist_success_with_fake_r(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen_path = tmp_path / "seen.json"
    monkeypatch.setenv("FAKE_R_SEEN", str(seen_path))
    monkeypatch.setenv("METACHECK_R_CHECKLIST_MAX_BYTES", "2097152")

    r = client.post(
        "/paper/check",
        files=upload(),
        data={
            "engine": "r",
            "modules": "marginal,stat_check",
            "report": "true",
            "report_style": "checklist",
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["report_style_used"] == "checklist"
    assert body["chain"] is False
    assert body["modules_run"] == ["marginal", "stat_check"]
    assert "mc-main" in body["report_html"]
    assert "Checklist for paper.json" in body["report_html"]
    assert "<script" not in body["report_html"].lower()
    # structured module outputs and table blocks stay intact
    assert body["results"]["marginal"]["table"] == [
        {"text": "a", "p": 0.04},
        {"text": None, "p": None},
    ]
    assert body["results"]["marginal"]["report"][1] == [{"x": "cell"}]

    seen = json.loads(seen_path.read_text(encoding="utf-8"))
    assert seen["request"]["report_style"] == "checklist"
    assert seen["request"]["checklist_max_bytes"] == 2097152
    assert seen["request"]["chain"] is False


@pytest.mark.parametrize("mode", ["fail", "empty", "oversize", "r_oversize"])
def test_checklist_fallback_to_pytacheck_layout(
    client: TestClient,
    mode: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("FAKE_R_CHECKLIST_MODE", mode)
    monkeypatch.setenv("METACHECK_R_CHECKLIST_MAX_BYTES", "2048")

    with caplog.at_level(logging.WARNING, logger="pytacheck.api"):
        r = client.post(
            "/paper/check",
            files=upload(),
            data={
                "engine": "r",
                "modules": "marginal,stat_check",
                "report": "true",
                "report_style": "checklist",
            },
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["report_style_used"] == "pytacheck"
    assert "<html" in body["report_html"].lower()
    assert "9.9.9 (R metacheck on R 4.5.3" in body["report_html"]
    assert body["results"]["marginal"]["table"] == [
        {"text": "a", "p": 0.04},
        {"text": None, "p": None},
    ]
    assert any("falling back to pytacheck layout" in rec.getMessage() for rec in caplog.records)


def test_rengine_run_checklist_helpers(fake_r: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    r_run = rengine.run(
        pc.demofile("json"),
        ["marginal"],
        chain=False,
        report_style="checklist",
        report_max_bytes=4096,
    )
    assert r_run.report_html is not None and "mc-main" in r_run.report_html
    assert r_run.report_error is None
    assert r_run.report_seconds == pytest.approx(0.125)

    monkeypatch.setenv("FAKE_R_CHECKLIST_MODE", "oversize")
    over = rengine.run(
        pc.demofile("json"),
        ["marginal"],
        chain=False,
        report_style="checklist",
        report_max_bytes=1024,
    )
    assert over.report_html is None
    assert over.report_error is not None and "exceeds cap (1024 bytes)" in over.report_error

    with pytest.raises(ValueError, match="Invalid report_style"):
        rengine.run(pc.demofile("json"), ["marginal"], report_style="bogus")

    monkeypatch.setenv("METACHECK_R_CHECKLIST_MAX_BYTES", "not-a-number")
    assert rengine.checklist_max_bytes() == rengine.CHECKLIST_MAX_BYTES
    monkeypatch.setenv("METACHECK_R_CHECKLIST_MAX_BYTES", "-10")
    assert rengine.checklist_max_bytes() == rengine.CHECKLIST_MAX_BYTES


# -- real R checklist tests -----------------------------------------------------------


@pytest.mark.r
def test_real_r_paper_check_renders_checklist_report(
    real_r: rengine.REngineInfo, capsys: pytest.CaptureFixture[str]
) -> None:
    client = TestClient(create_app())
    t0 = time.perf_counter()
    r = client.post(
        "/paper/check",
        files=upload(),
        data={
            "engine": "r",
            "modules": ",".join(SIX),
            "report": "true",
            "report_style": "checklist",
        },
    )
    elapsed = time.perf_counter() - t0
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["engine"] == "r"
    assert body["chain"] is False
    assert body["modules_run"] == SIX
    assert body["report_style_used"] == "checklist"

    page = body["report_html"]
    html_bytes = len(page.encode("utf-8"))
    assert html_bytes > 0
    assert "<html" in page.lower()
    assert "mc-main" in page or 'class="counts"' in page
    assert "<table" in page.lower()
    assert "<details" in page.lower()
    assert "<script" not in page.lower()
    assert "```{r" not in page and "pytacheck-r-table" not in page
    # the run's folder (where R read its copy of the paper) is not named on the page
    assert "metacheck-r-" not in page

    # Checks tables and lights stay intact and agree with the recorded R answer
    answer = {
        name: {
            "traffic_light": body["results"][name]["traffic_light"],
            "summary_text": body["results"][name]["summary_text"],
            "rows": len(body["results"][name]["table"] or []),
        }
        for name in SIX
    }
    assert all(a["traffic_light"] != "fail" for a in answer.values()), answer
    recorded = json.loads(ANSWER.read_text(encoding="utf-8"))
    if recorded["metacheck_commit"] == body["engine_build"]["metacheck_commit"]:
        assert answer == recorded["results"]

    # Measure standalone rengine.run() checklist render seconds as well
    r_run = rengine.run(
        pc.demofile("json"),
        SIX,
        chain=False,
        report_style="checklist",
        timeout=240,
    )
    assert r_run.report_html is not None
    assert "<script" not in r_run.report_html.lower()
    assert r_run.report_seconds is not None and r_run.report_seconds >= 0

    with capsys.disabled():
        print(
            f"\n[r-checklist] total_api_s={elapsed:.2f} "
            f"render_s={r_run.report_seconds:.2f} "
            f"html_bytes={html_bytes}"
        )


@pytest.mark.r
def test_real_r_checklist_falls_back_when_size_cap_exceeded(
    real_r: rengine.REngineInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("METACHECK_R_CHECKLIST_MAX_BYTES", "128")
    client = TestClient(create_app())
    r = client.post(
        "/paper/check",
        files=upload(),
        data={
            "engine": "r",
            "modules": "marginal,stat_check",
            "report": "true",
            "report_style": "checklist",
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["report_style_used"] == "pytacheck"
    assert "<html" in body["report_html"].lower()
    assert "R metacheck on R" in body["report_html"]
    assert body["results"]["marginal"]["traffic_light"] != "fail"
    assert body["results"]["stat_check"]["traffic_light"] != "fail"


@pytest.mark.r_root
def test_real_r_checklist_renders_under_isolation(isolated: rengine.Isolation) -> None:
    client = TestClient(create_app())
    r = client.post(
        "/paper/check",
        files=upload(),
        data={
            "engine": "r",
            "modules": ",".join(SIX),
            "report": "true",
            "report_style": "checklist",
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["engine_build"]["isolated"] is True
    assert body["report_style_used"] == "checklist"
    page = body["report_html"]
    assert "<html" in page.lower()
    assert "<script" not in page.lower()
    assert "```{r" not in page and "pytacheck-r-table" not in page
    assert isolated.run_dir is not None
    assert str(isolated.run_dir) not in page and "metacheck-r-" not in page
    for name in isolated.users:
        assert rengine._of_user(rengine._run_user(name).uid) == []
