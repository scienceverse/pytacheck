"""Tests for metacheck.mcp (port of tests/testthat/test-mcp.R)."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import orjson
import pandas as pd
import pytest

import metacheck as pc
from metacheck.mcp import (
    MCPTool,
    _mcp_df_to_list,
    _mcp_handle_request,
    _mcp_tool_defs,
    metacheck_mcp_server,
    metacheck_mcp_tools,
)


def test_metacheck_mcp_tools_definitions_and_calls() -> None:
    tools = metacheck_mcp_tools()
    assert isinstance(tools, list)
    assert len(tools) == 4
    assert all(isinstance(t, MCPTool) for t in tools)

    names = [t.name for t in tools]
    assert names == [
        "metacheck_list_modules",
        "metacheck_module_help",
        "metacheck_check_paper",
        "metacheck_check_text",
    ]

    # Built-in JSON-RPC tool definitions match MCPTool definitions
    builtin = _mcp_tool_defs()
    assert [d["name"] for d in builtin] == names
    assert [d["description"] for d in builtin] == [t.description for t in tools]
    assert [d["inputSchema"] for d in builtin] == [t.input_schema for t in tools]
    assert [t.to_dict() for t in tools] == builtin

    # Calling tools directly returns valid JSON
    by_name = {t.name: t for t in tools}
    listed = json.loads(by_name["metacheck_list_modules"]())
    assert listed["count"] == len(listed["modules"])
    mod_names = {m["name"] for m in listed["modules"]}
    assert {"funding_check", "coi_check", "marginal", "repo_check"} <= mod_names

    help_out = json.loads(by_name["metacheck_module_help"](module="marginal"))
    assert help_out["name"] == "marginal"
    assert "Marginal" in help_out["title"]

    txt_out = json.loads(
        by_name["metacheck_check_text"](
            text="The effect was marginally significant, p = .07.",
            modules=["marginal"],
            title="Test Draft",
        )
    )
    assert txt_out["results"][0]["module"] == "marginal"
    assert txt_out["results"][0]["traffic_light"] == "red"


def test_mcp_jsonrpc_handler_lifecycle_and_calls() -> None:
    init = _mcp_handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init is not None
    assert init["result"]["serverInfo"]["name"] == "metacheck"
    assert init["result"]["protocolVersion"] == "2024-11-05"

    assert _mcp_handle_request({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None

    ping = _mcp_handle_request({"jsonrpc": "2.0", "id": 10, "method": "ping"})
    assert ping == {"jsonrpc": "2.0", "id": 10, "result": {}}

    listed = _mcp_handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert listed is not None
    tool_names = [t["name"] for t in listed["result"]["tools"]]
    assert tool_names == [
        "metacheck_list_modules",
        "metacheck_module_help",
        "metacheck_check_paper",
        "metacheck_check_text",
    ]

    r_mods = _mcp_handle_request(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "list_modules", "arguments": {}},
        }
    )
    assert r_mods is not None
    assert r_mods["result"]["isError"] is False
    mods_parsed = json.loads(r_mods["result"]["content"][0]["text"])
    mod_names = {m["name"] for m in mods_parsed["modules"]}
    assert {"funding_check", "coi_check", "marginal", "repo_check"} <= mod_names

    r_txt = _mcp_handle_request(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "check_text",
                "arguments": {
                    "text": "The effect was marginally significant, p = .07.",
                    "modules": ["marginal"],
                },
            },
        }
    )
    assert r_txt is not None
    assert r_txt["result"]["isError"] is False
    txt_parsed = json.loads(r_txt["result"]["content"][0]["text"])
    assert txt_parsed["results"][0]["traffic_light"] == "red"


def test_mcp_prefixed_and_bare_tool_names_and_errors() -> None:
    def call(name: str, arguments: object = None) -> dict:
        resp = _mcp_handle_request(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )
        assert resp is not None
        return resp

    assert call("metacheck_module_help", {"module": "marginal"})["result"]["isError"] is False
    assert call("module_help", {"module": "marginal"})["result"]["isError"] is False

    bad = call("metacheck_no_such_tool", {})
    assert bad["error"]["code"] == -32601
    assert bad["error"]["message"] == "Unknown tool: metacheck_no_such_tool"

    bad_method = _mcp_handle_request({"jsonrpc": "2.0", "id": 9, "method": "bogus/method"})
    assert bad_method is not None
    assert bad_method["error"]["code"] == -32601

    bad_params = _mcp_handle_request(
        {"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {}}
    )
    assert bad_params is not None
    assert bad_params["error"]["code"] == -32602

    bad_args = call("list_modules", ["not", "a", "mapping"])
    assert bad_args["error"]["code"] == -32602


def test_check_paper_errors_for_unreadable_files_and_checks_docx(tmp_path: Path) -> None:
    def check(path: str) -> dict:
        resp = _mcp_handle_request(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "metacheck_check_paper",
                    "arguments": {"path": path, "modules": ["marginal"]},
                },
            }
        )
        assert resp is not None
        return resp

    def text_of(resp: dict) -> str:
        return resp["result"]["content"][0]["text"]

    r = check(str(tmp_path / "missing.docx"))
    assert r["result"]["isError"] is True
    assert "There is no file at" in text_of(r)

    r = check(str(pc.demofile("pdf")))
    assert r["result"]["isError"] is True
    assert "Convert a PDF or a web page first with convert()" in text_of(r)

    r = check(str(tmp_path))
    assert r["result"]["isError"] is True
    assert "not of a folder" in text_of(r)

    notpaper = tmp_path / "notpaper.json"
    notpaper.write_text('{"a": 1}\n', encoding="utf-8")
    r = check(str(notpaper))
    assert r["result"]["isError"] is True
    assert "Could not read" in text_of(r)

    r = check("")
    assert r["result"]["isError"] is True
    assert "'path' is required" in text_of(r)

    r = check(str(pc.demofile("docx")))
    assert r["result"]["isError"] is False
    out = json.loads(text_of(r))
    assert out["results"][0]["module"] == "marginal"
    assert out["results"][0]["traffic_light"] == "yellow"  # no p from .05 to .10


def test_mcp_stdio_server_loop_and_parse_error() -> None:
    con_in = io.StringIO(
        "\n".join(
            [
                "",
                '{"jsonrpc":"2.0","id":1,"method":"ping"}',
                '{"jsonrpc":"2.0","method":"notifications/initialized"}',
                "{bad json",
            ]
        )
        + "\n"
    )
    con_out = io.StringIO()
    rc = metacheck_mcp_server(input=con_in, output=con_out)
    assert rc == 0
    lines = [line for line in con_out.getvalue().splitlines() if line.strip()]
    assert len(lines) == 2
    first = json.loads(lines[0])
    assert first["id"] == 1
    assert first["result"] == {}
    second = json.loads(lines[1])
    assert second["error"]["code"] == -32700


@pytest.mark.parametrize("encoding", ["ascii", "cp1252", "utf-8"])
def test_mcp_stdio_server_survives_any_text_and_encoding(
    monkeypatch: pytest.MonkeyPatch, encoding: str
) -> None:
    """The pipes of a server the client starts may not be UTF-8, and half an emoji has none, so
    a strict JSON reader refuses it in the answer."""
    call = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "metacheck_check_text",
            "arguments": {
                "text": "The café effect was marginally significant (p = .07) \ud83d.",
                "modules": ["marginal"],
            },
        },
    }
    lines = [
        json.dumps(call, ensure_ascii=False).encode("utf-8", "surrogatepass"),  # raw, not UTF-8
        json.dumps(call, ensure_ascii=False).replace("\ud83d", r"\ud83d").encode(),
        b'{"jsonrpc":"2.0","id":2,"method":"ping"}',
    ]
    stdin = io.TextIOWrapper(io.BytesIO(b"\n".join(lines) + b"\n"), encoding=encoding)
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding=encoding))
    assert metacheck_mcp_server() == 0
    answers = [orjson.loads(line) for line in raw.getvalue().splitlines()]
    assert [a["id"] for a in answers] == [1, 1, 2]
    for answer in answers[:2]:
        assert answer["result"]["isError"] is False
        assert "café" in answer["result"]["content"][0]["text"]


def test_to_json_sanitizes_dict_keys_and_fallback_str() -> None:
    from metacheck.mcp import _to_json

    class _BadStr:
        def __str__(self) -> str:
            return "obj_\ud83d_val"

    compact = _to_json({"bad_\ud83d_key": "x", "nested": _BadStr()}, pretty=False)
    parsed = orjson.loads(compact)
    assert parsed == {"bad_?_key": "x", "nested": "obj_?_val"}

    df = pd.DataFrame([["v_\ud83d"]], columns=pd.Index(["col_\ud83d"], dtype=object), dtype=object)
    pretty = _to_json({"bad_\ud83d_key": df}, pretty=True)
    parsed_pretty = orjson.loads(pretty)
    assert parsed_pretty == {"bad_?_key": [{"col_?": "v_?"}]}


def test_mcp_df_to_list_truncates() -> None:
    df = pd.DataFrame({"x": list(range(60))})
    res = _mcp_df_to_list(df, max_rows=50)
    assert res is not None
    assert res["n_rows"] == 60
    assert res["truncated"] is True
    assert len(res["rows"]) == 50
    assert _mcp_df_to_list("not a df") is None


def test_mcp_refuses_local_python_modules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MCP tools must not invoke the local Python module loader (allow_local=False)."""
    marker = tmp_path / "executed.txt"
    evil = tmp_path / "evil_mod.py"
    evil.write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran', encoding='utf-8')\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    for tool, arguments in (
        ("metacheck_module_help", {"module": str(evil)}),
        ("metacheck_module_help", {"module": "evil_mod"}),
        ("metacheck_check_text", {"text": "Hello.", "modules": [str(evil)]}),
        ("metacheck_check_text", {"text": "Hello.", "modules": ["evil_mod"]}),
        (
            "metacheck_check_paper",
            {"path": str(pc.demofile("docx")), "modules": [str(evil)]},
        ),
    ):
        resp = _mcp_handle_request(
            {
                "jsonrpc": "2.0",
                "id": 42,
                "method": "tools/call",
                "params": {"name": tool, "arguments": arguments},
            }
        )
        assert resp is not None
        assert resp["result"]["isError"] is True, (tool, arguments)
        assert not marker.exists(), f"{tool} executed local file {evil}"
