"""Tests for bibr export schema 13.x reading, writing, validation, and serve optimizations."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import orjson
import pandas as pd
import pytest

import metacheck as pc
from metacheck.io import bibr12, bibr_convert

FIXTURES = Path(__file__).parent / "fixtures"
V13_FULL = FIXTURES / "bibr_13_0_full.json"
V13_XML = FIXTURES / "bibr_13_0_publisher_xml.json"
V12_1 = FIXTURES / "bibr_12_1_full.json"


@pytest.fixture
def log_entries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    path = tmp_path / "log.jsonl"
    monkeypatch.setenv("PYTACHECK_LOG", str(path))
    monkeypatch.setattr(bibr12, "_LOGGED_VALUES", set())

    def entries() -> list[dict[str, Any]]:
        if not path.exists():
            return []
        return [orjson.loads(line) for line in path.read_bytes().splitlines() if line.strip()]

    return entries


@pytest.mark.parametrize("fixture", [V13_FULL, V13_XML])
def test_v13_read_validate_and_roundtrip(fixture: Path, tmp_path: Path, log_entries) -> None:
    paper = pc.read(fixture)
    assert isinstance(paper, pc.Paper)
    assert paper.info["schema_version"].tolist() == ["13.0"]
    assert bibr12.is_bibr12(paper)
    assert bibr12._bibr12_paper_ids(paper) == [str(paper.paper_id)]
    assert pc.paper_validate(paper)
    assert log_entries() == []
    assert {"stat", "equation", "bib_author"} <= set(paper.keys())
    assert "kind" in paper.text.columns

    # schema_version="auto" writes strict 13.0 for a v13 paper
    out_path = pc.paper_write(paper, save_path=tmp_path, schema_version="auto")
    assert isinstance(out_path, Path)
    written = orjson.loads(out_path.read_bytes())
    assert written["schema_version"] == "13.0"
    assert "eq" not in written
    assert "stat" in written
    assert "equation" in written
    assert "bib_author" in written
    assert len(written) == 28

    # Round-trip through pc.read()
    re_read = pc.read(out_path)
    assert re_read.info["schema_version"].tolist() == ["13.0"]
    pd.testing.assert_frame_equal(re_read.stat, paper.stat)
    pd.testing.assert_frame_equal(re_read.equation, paper.equation)
    pd.testing.assert_frame_equal(re_read.bib_author, paper.bib_author)
    pd.testing.assert_frame_equal(re_read.text, paper.text)

    # schema_version=None saves paper object and reads back without v10 downgrade
    obj_path = pc.paper_write(
        paper, file_name=f"{fixture.stem}_obj", save_path=tmp_path, schema_version=None
    )
    assert isinstance(obj_path, Path)
    re_obj = pc.read(obj_path)
    assert re_obj.info["schema_version"].tolist() == ["13.0"]
    pd.testing.assert_frame_equal(re_obj.stat, paper.stat)
    pd.testing.assert_frame_equal(re_obj.bib_author, paper.bib_author)


def test_v13_url_location_roundtrip_and_downgrade(tmp_path: Path) -> None:
    sample = orjson.loads(V13_FULL.read_bytes())
    sample["url"] = [{"url_id": 1, "href": "https://example.org/home", "where": "furniture"}]
    path = tmp_path / "input.json"
    path.write_bytes(orjson.dumps(sample))
    paper = pc.read(path)
    assert paper.url["where"].tolist() == ["furniture"]
    for version in ("13.0", "12.0"):
        output = bibr12.write_bibr12(
            paper, tmp_path / f"{version}.json", target_version=version, allow_downgrade=True
        )
        link = orjson.loads(output.read_bytes())["url"][0]
        assert link["href"] == "https://example.org/home"
        if version == "13.0":
            assert link["where"] == "furniture"
        else:
            assert "where" not in link


def test_v13_stat_mirrored_to_eq_and_modules() -> None:
    paper = pc.read(V13_FULL)
    assert len(paper.stat) > 0
    assert len(paper.eq) == len(paper.stat)
    assert paper.stat["df"].iloc[0] == "(28)"
    assert paper.eq["df"].iloc[0] == "(28)"
    assert paper.eq["eq_id"].tolist() == paper.stat["stat_id"].tolist()
    assert len(paper.bib_author) == 2
    assert set(paper.text["kind"].dropna()) <= {
        "body",
        "abstract",
        "caption",
        "footnote",
        "reference",
    }

    tests = pc.extract_tests(paper)
    assert len(tests) > 0

    rc = pc.module_run(paper, "ref_consistency")
    assert rc is not None


def test_v13_equation_and_upgrade_from_v12(tmp_path: Path) -> None:
    paper = pc.read(V13_FULL)
    paper["equation"] = pd.DataFrame(
        {
            "equation_id": pd.Series([1], dtype="Int64"),
            "label": pd.Series(["(1)"], dtype="string"),
            "latex": pd.Series(["E = mc^2"], dtype="string"),
            "section_id": pd.Series([1], dtype="Int64"),
            "paragraph_id": pd.Series([1], dtype="Int64"),
            "text_id": pd.Series([pd.NA], dtype="Int64"),
            "page_number": pd.Series([1], dtype="Int64"),
        }
    )
    eq_path = pc.paper_write(paper, file_name="with_eq", save_path=tmp_path, schema_version="13.0")
    re_eq = pc.read(eq_path)
    assert pc.paper_validate(re_eq)
    assert re_eq.equation["latex"].tolist() == ["E = mc^2"]

    # Upgrade a 12.0 paper to strict 13.0
    p12_raw = orjson.loads(V12_1.read_bytes())
    p12_raw["schema_version"] = "12.0"
    p12 = pc.from_bibr(p12_raw)
    v13_path = pc.paper_write(p12, file_name="upgraded", save_path=tmp_path, schema_version="13.0")
    upgraded = orjson.loads(Path(v13_path).read_bytes())
    assert upgraded["schema_version"] == "13.0"
    assert len(upgraded) == 28
    assert all(
        r["kind"] in {"body", "abstract", "caption", "footnote", "reference"}
        for r in upgraded["text"]
    )
    assert all(r["xref_type"] not in {"foot", "supplementary"} for r in upgraded["xref"])
    assert "fields" in upgraded["extraction"]


def test_convert_bibr_v13_tables_diagnostics_and_bulk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf1 = tmp_path / "a.pdf"
    pdf2 = tmp_path / "b.pdf"
    pdf1.write_bytes(b"%PDF-1.4\n1")
    pdf2.write_bytes(b"%PDF-1.4\n2")
    out_dir = tmp_path / "out"

    sample = orjson.loads(V13_FULL.read_bytes())
    sample_bytes = orjson.dumps(sample)
    calls: list[tuple[str, str, dict[str, Any]]] = []

    class FakeResp:
        def __init__(self, status_code: int, content: bytes, headers: dict[str, str] | None = None):
            self.status_code = status_code
            self.content = content
            self.headers = headers or {}
            self.text = content.decode("utf-8", errors="replace")

    job_counter = 0

    def fake_request(method: str, url: str, **kwargs: Any) -> FakeResp:
        nonlocal job_counter
        calls.append((method, url, kwargs))
        if url.endswith("/papers/extract") or "/papers/extract?" in url:
            return FakeResp(200, sample_bytes)
        if url.endswith("/papers/jobs"):
            job_counter += 1
            return FakeResp(
                202,
                orjson.dumps(
                    {
                        "job_id": f"j{job_counter}",
                        "status": "queued",
                        "status_url": f"/papers/jobs/j{job_counter}",
                    }
                ),
            )
        if url.endswith("/papers/jobs/status"):
            jids = kwargs["json"]["job_ids"]
            return FakeResp(
                200,
                orjson.dumps(
                    {"jobs": {jid: {"job_id": jid, "status": "succeeded"} for jid in jids}}
                ),
            )
        if url.endswith("/papers/jobs/results"):
            jids = kwargs["json"]["job_ids"]
            lines = (
                b"\n".join(orjson.dumps({"job_id": jid, "result": sample}) for jid in jids) + b"\n"
            )
            return FakeResp(200, lines)
        return FakeResp(404, b"{}")

    monkeypatch.setattr("metacheck.http.request", fake_request)
    monkeypatch.setattr("metacheck.http.sleep", lambda _s: None)
    monkeypatch.setattr(bibr_convert, "_zstd_available", lambda: False)

    # Single selfhosted with tables + include_diagnostics
    p_single = bibr_convert.convert_bibr(
        pdf1,
        save_path=out_dir,
        backend="selfhosted",
        api_url="http://127.0.0.1:8000",
        include_diagnostics=True,
        tables=["metadata", "bib"],
    )
    assert Path(p_single).is_file()
    method, url, kw = calls[0]
    assert method == "POST"
    assert "tables=metadata,bib" in url
    assert ("include_diagnostics", (None, "true")) in kw["files"]

    # Bulk multi-file with POST /papers/jobs/status and /papers/jobs/results
    calls.clear()
    res = bibr_convert.convert_bibr(
        [pdf1, pdf2],
        save_path=out_dir / "bulk",
        backend="bibr",
        api_url="http://127.0.0.1:8000",
        bulk=True,
        tables=["metadata"],
    )
    assert len(res) == 2
    assert all(p is not None and Path(p).is_file() for p in res)
    urls = [u for _, u, _ in calls]
    assert any(u.endswith("/papers/jobs/status") for u in urls)
    assert any(u.endswith("/papers/jobs/results") for u in urls)


def test_rengine_paper_file_downgrades_v13_for_older_r(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from metacheck import rengine

    paper = pc.read(V13_FULL)

    # Older R metacheck (< 0.5.2.40): downgrades v13 -> strict 12.0 with eq & foot/supplementary
    monkeypatch.setattr(rengine, "_r_supports_v13", lambda _exe=None: False)
    p12_path = rengine.paper_file(paper, tmp_path / "old_r")
    d12 = orjson.loads(p12_path.read_bytes())
    assert d12["schema_version"] == "12.0"
    assert "eq" in d12 and len(d12["eq"]) == len(paper.stat)
    assert "stat" not in d12
    assert all("kind" not in row for row in d12["text"])
    assert all(row["xref_type"] not in {"footnote", "supplement"} for row in d12["xref"])

    # Newer R metacheck (>= 0.5.2.40): writes native 13.0
    monkeypatch.setattr(rengine, "_r_supports_v13", lambda _exe=None: True)
    p13_path = rengine.paper_file(paper, tmp_path / "new_r")
    d13 = orjson.loads(p13_path.read_bytes())
    assert d13["schema_version"] == "13.0"
    assert "stat" in d13 and "eq" not in d13
