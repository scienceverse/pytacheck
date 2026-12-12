"""Loopback tests for workflow-level online optimizations in pytacheck."""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

import metacheck as pc
from metacheck import http
from metacheck.archives.osf import _osf_lookup, _osf_lookup_target_url, osf_cache_clear
from metacheck.archives.osf_helpers import _osf_info
from metacheck.io.grobid import convert_grobid, grobid_to_bibr
from metacheck.papers import PaperList
from metacheck.papers import test_paper as make_test_paper
from metacheck.report import report
from metacheck.utils import local_options


class _LoopbackState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.counts: dict[str, int] = {}
        self.active = 0
        self.peak = 0

    def inc(self, key: str) -> None:
        with self.lock:
            self.counts[key] = self.counts.get(key, 0) + 1

    def enter(self) -> None:
        with self.lock:
            self.active += 1
            if self.active > self.peak:
                self.peak = self.active

    def leave(self) -> None:
        with self.lock:
            self.active -= 1


def _start_server() -> tuple[ThreadingHTTPServer, str, _LoopbackState]:
    state = _LoopbackState()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def _send(
            self,
            status: int,
            body: bytes,
            ctype: str = "application/json",
            headers: dict[str, str] | None = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if body:
                self.wfile.write(body)

        def do_GET(self) -> None:
            base = f"http://127.0.0.1:{self.server.server_port}"
            route, _, qstr = self.path.partition("?")
            state.enter()
            try:
                if route.startswith("/v2/guids/"):
                    gid = route.strip("/").split("/")[-1]
                    state.inc(f"osf_guid_{gid}")
                    time.sleep(0.03)
                    if gid.startswith("reg"):
                        loc = f"{base}/v2/registrations/{gid}/"
                    elif gid.startswith("fil"):
                        loc = f"{base}/v2/files/{gid}/"
                    else:
                        loc = f"{base}/v2/nodes/{gid}/"
                    self._send(302, b"", "text/plain", {"Location": loc})
                elif route.startswith("/v2/nodes/") and route.rstrip("/").count("/") == 3:
                    gid = route.strip("/").split("/")[-1]
                    state.inc(f"osf_node_{gid}")
                    time.sleep(0.04)
                    payload = {
                        "data": {
                            "id": gid,
                            "type": "nodes",
                            "attributes": {
                                "title": f"Node {gid}",
                                "public": True,
                                "date_created": "2024-01-01T00:00:00",
                                "date_modified": "2024-01-02T00:00:00",
                                "description": "desc",
                                "category": "project",
                                "tags": [],
                            },
                            "links": {
                                "html": f"https://osf.io/{gid}/",
                                "self": f"{base}/v2/nodes/{gid}/",
                            },
                            "relationships": {
                                "files": {
                                    "links": {"related": {"href": f"{base}/v2/nodes/{gid}/files/"}}
                                },
                                "children": {
                                    "links": {
                                        "related": {"href": f"{base}/v2/nodes/{gid}/children/"}
                                    }
                                },
                                "root": {"data": {"id": gid, "type": "nodes"}},
                            },
                            "embeds": {
                                "registrations": {"data": [], "links": {"meta": {"total": 0}}},
                                "bibliographic_contributors": {
                                    "data": [
                                        {
                                            "embeds": {
                                                "users": {
                                                    "data": {
                                                        "attributes": {
                                                            "full_name": "Ada Lovelace",
                                                            "family_name": "Lovelace",
                                                            "social": {},
                                                        }
                                                    }
                                                }
                                            }
                                        }
                                    ],
                                    "links": {"meta": {"total": 1}},
                                },
                            },
                        }
                    }
                    self._send(200, json.dumps(payload).encode())
                elif route.rstrip("/") == "/v2/nodes":
                    self._send(200, b'{"data":[]}')
                elif route.rstrip("/").endswith(("/files", "/children")):
                    self._send(200, b'{"data":[],"links":{"meta":{"total":0,"per_page":10}}}')
                elif route.startswith("/v2/files/"):
                    gid = route.strip("/").split("/")[-1]
                    state.inc(f"osf_file_{gid}")
                    if "embed=" in qstr:
                        self._send(400, b'{"errors":[{"detail":"not embeddable"}]}')
                    else:
                        payload = {
                            "data": {
                                "id": gid,
                                "type": "files",
                                "attributes": {
                                    "name": "data.csv",
                                    "kind": "file",
                                    "materialized_path": "/data.csv",
                                    "size": 42,
                                    "provider": "osfstorage",
                                },
                                "links": {
                                    "download": f"{base}/dl/{gid}",
                                    "html": f"https://osf.io/{gid}/",
                                },
                            }
                        }
                        self._send(200, json.dumps(payload).encode())
                elif route == "/api/isalive":
                    state.inc("grobid_alive")
                    self._send(200, b"true", "text/plain")
                else:
                    self._send(404, b'{"error":"not found"}')
            finally:
                state.leave()

        def do_POST(self) -> None:
            clen = int(self.headers.get("Content-Length", "0") or 0)
            if clen:
                self.rfile.read(clen)
            route, _, _ = self.path.partition("?")
            state.enter()
            try:
                if route == "/pubpeer":
                    state.inc("pubpeer")
                    time.sleep(0.05)
                    payload = {
                        "feedbacks": [
                            {
                                "id": "10.1000/ref1",
                                "total_comments": 1,
                                "url": "https://pubpeer.com/publications/R1",
                                "users": ["Commenter"],
                            }
                        ]
                    }
                    self._send(200, json.dumps(payload).encode())
                elif route == "/api/processFulltextDocument":
                    state.inc("grobid_proc")
                    time.sleep(0.08)
                    self._send(200, b"<TEI/>", "application/xml")
                else:
                    self._send(404, b'{"error":"not found"}')
            finally:
                state.leave()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, f"http://127.0.0.1:{srv.server_port}", state


def test_osf_lookup_target_url_same_origin_and_embeds() -> None:
    api = "https://api.osf.io/v2"
    assert (
        _osf_lookup_target_url("https://api.osf.io/v2/nodes/abcde/", api)
        == "https://api.osf.io/v2/nodes/abcde/?embed=registrations&embed=bibliographic_contributors"
    )
    assert (
        _osf_lookup_target_url("https://api.osf.io/v2/files/f1/", api)
        == "https://api.osf.io/v2/files/f1/"
    )
    assert _osf_lookup_target_url("https://evil.example.com/v2/nodes/abcde/", api) is None


def test_osf_lookup_deduplicates_with_osf_info() -> None:
    srv, base, state = _start_server()
    osf_cache_clear()
    try:
        with local_options(
            {
                "metacheck.osf.api": f"{base}/v2",
                "metacheck.osf.delay": 0,
                "metacheck.osf.cache": True,
            }
        ):
            r_node = _osf_lookup("abcde")
            r_file = _osf_lookup("fil01")
            assert r_node["type"] == "nodes"
            assert r_file["type"] == "files"
            counts_after_lookup = dict(state.counts)
            assert counts_after_lookup["osf_guid_abcde"] == 1
            assert counts_after_lookup["osf_node_abcde"] == 1
            assert counts_after_lookup["osf_file_fil01"] == 1

            info = _osf_info(["abcde", "fil01"])
            assert list(info["osf_type"]) == ["nodes", "files"]
            assert info["contributors"].iloc[0] == "Ada Lovelace"
            # ZERO extra OSF HTTP calls when repo_check calls _osf_info()!
            assert state.counts == counts_after_lookup
    finally:
        osf_cache_clear()
        srv.shutdown()


def test_report_paperlist_coalesces_pubpeer_and_deduplicates_osf(tmp_path: Path) -> None:
    srv, base, state = _start_server()
    osf_cache_clear()
    try:
        demo = pc.demopaper()
        base_bib = demo.bib.iloc[[0]].copy()
        base_bib["doi"] = "10.1000/ref1"

        papers = []
        for idx, osf_id in enumerate(("abcde", "fghij"), start=1):
            p = make_test_paper(text=f"Data at https://osf.io/{osf_id}.")
            p.paper_id = f"p{idx}"
            p.info = p.info.copy()
            p.info["paper_id"] = f"p{idx}"
            b = base_bib.copy()
            b["text_id"] = p.text["text_id"].iloc[0]
            p.bib = b
            p.bib_match = p.bib_match.iloc[0:0].copy()
            papers.append(p)

        out_files = [tmp_path / "p1.qmd", tmp_path / "p2.qmd"]
        with local_options(
            {
                "metacheck.osf.api": f"{base}/v2",
                "metacheck.osf.delay": 0,
                "metacheck.osf.cache": True,
                "metacheck.pubpeer.url": f"{base}/pubpeer",
            }
        ):
            res = report(
                PaperList(papers),
                modules=["prereg_check", "repo_check", "ref_pubpeer"],
                output_file=out_files,
                output_format="qmd",
            )

        assert len(res) == 2
        assert all(f.exists() for f in out_files)
        assert state.counts["pubpeer"] == 1
        assert state.counts["osf_guid_abcde"] == 1
        assert state.counts["osf_node_abcde"] == 1
        assert state.counts["osf_guid_fghij"] == 1
        assert state.counts["osf_node_fghij"] == 1
    finally:
        osf_cache_clear()
        srv.shutdown()


def test_convert_grobid_parallel_and_grobid_to_bibr_chunking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    srv, base, state = _start_server()
    try:
        in_dir = tmp_path / "pdfs"
        out_dir = tmp_path / "xmls"
        in_dir.mkdir()
        out_dir.mkdir()
        pdfs = []
        for i in range(4):
            f = in_dir / f"doc{i}.pdf"
            f.write_text("%PDF-1.5\n", encoding="utf-8")
            pdfs.append(f)

        xmls = convert_grobid(pdfs, out_dir, api_url=base)
        assert len(xmls) == 4
        assert all(x is not None and Path(x).exists() for x in xmls)
        assert state.counts["grobid_alive"] == 1
        assert state.counts["grobid_proc"] == 4
        assert 2 <= state.peak <= 3
    finally:
        srv.shutdown()

    # grobid_to_bibr batches add_bib_match across multiple XMLs
    xml_demo = pc.demofile("xml")
    f1 = tmp_path / "a.xml"
    f2 = tmp_path / "b.xml"
    f1.write_bytes(Path(xml_demo).read_bytes())
    f2.write_bytes(Path(xml_demo).read_bytes())

    calls: list[int] = []

    def fake_add_bib_match(paper: Any, *args: Any, **kwargs: Any) -> Any:
        calls.append(len(paper) if isinstance(paper, PaperList) else 1)
        return paper

    monkeypatch.setattr("metacheck.db.crossref.add_bib_match", fake_add_bib_match)
    out = grobid_to_bibr([f1, f2], save_path=None, crossref_lookup=True)
    assert calls == [2]
    assert len(out) == 2
    assert all("__mc_grobid_" not in p.paper_id for p in out)
    http.close_client()
