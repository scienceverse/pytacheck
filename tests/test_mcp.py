"""Tests for the stdlib JSON-RPC 2.0 MCP server (#571)."""

from __future__ import annotations

import io
import json
from pathlib import Path

from metacheck.cli import build_parser
from metacheck.mcp import MCPServer


def test_mcp_initialize_list_and_tool_calls(tmp_path: Path) -> None:
    server = MCPServer()

    # initialize
    init = server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init is not None
    assert init["result"]["serverInfo"]["name"] == "metacheck"
    assert "tools" in init["result"]["capabilities"]

    # notifications/initialized -> no reply
    assert server.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None

    # ping
    ping = server.handle_message({"jsonrpc": "2.0", "id": 2, "method": "ping"})
    assert ping == {"jsonrpc": "2.0", "id": 2, "result": {}}

    # tools/list
    listed = server.handle_message({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    assert listed is not None
    tool_names = {t["name"] for t in listed["result"]["tools"]}
    assert {
        "list_modules",
        "module_help",
        "list_presets",
        "check_paper",
        "check_text",
        "check_package",
    } <= tool_names

    # tools/call: list_modules
    r_mods = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "list_modules", "arguments": {}},
        }
    )
    assert r_mods is not None
    assert r_mods["result"]["isError"] is False
    mods_data = json.loads(r_mods["result"]["content"][0]["text"])
    mod_names = {m["name"] for m in mods_data["modules"]}
    assert {
        "funding_check",
        "coi_check",
        "marginal",
        "repo_check",
    } <= mod_names

    # tools/call: module_help
    r_help = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "module_help", "arguments": {"module": "funding_check"}},
        }
    )
    assert r_help is not None
    help_data = json.loads(r_help["result"]["content"][0]["text"])
    assert help_data["name"] == "funding_check"
    assert "Funding" in help_data["title"]

    # tools/call: check_text with chained modules and authors
    r_text = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {
                "name": "check_text",
                "arguments": {
                    "text": (
                        "This research was funded by NWO grant 123. "
                        "The difference was marginally significant, p = .07."
                    ),
                    "authors": [{"given": "Alice", "family": "Smith"}],
                    "modules": ["funding_check", "marginal"],
                },
            },
        }
    )
    assert r_text is not None
    assert r_text["result"]["isError"] is False
    text_data = json.loads(r_text["result"]["content"][0]["text"])
    assert len(text_data["results"]) == 2
    assert text_data["results"][0]["traffic_light"] == "green"
    assert text_data["results"][1]["traffic_light"] == "red"

    # tools/call: check_package on a minimal local folder
    pkg = tmp_path / "demo_pkg"
    pkg.mkdir()
    (pkg / "README.md").write_text("# Demo Package\n\nLicense: MIT\n", encoding="utf-8")
    (pkg / "data.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    r_pkg = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {
                "name": "check_package",
                "arguments": {"source": str(pkg), "modules": ["package_docs"], "offline": True},
            },
        }
    )
    assert r_pkg is not None
    assert r_pkg["result"]["isError"] is False
    pkg_data = json.loads(r_pkg["result"]["content"][0]["text"])
    assert len(pkg_data["results"]) == 1

    # unknown tool -> JSON-RPC -32601
    r_unk = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 8,
            "method": "tools/call",
            "params": {"name": "no_such_tool", "arguments": {}},
        }
    )
    assert r_unk is not None
    assert r_unk["error"]["code"] == -32601


def test_mcp_stdio_loop_and_cli_subcommand() -> None:
    req_lines = (
        "\n".join(
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                "{not-valid-json",
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
            ]
        )
        + "\n"
    )
    in_buf = io.StringIO(req_lines)
    out_buf = io.StringIO()

    rc = MCPServer().serve_stdio(stdin=in_buf, stdout=out_buf)
    assert rc == 0
    responses = [json.loads(line) for line in out_buf.getvalue().splitlines() if line.strip()]
    assert len(responses) == 3
    assert responses[0]["id"] == 1
    assert responses[1]["error"]["code"] == -32700
    assert responses[2]["id"] == 2

    # CLI subcommand parser registers `mcp`
    ns = build_parser().parse_args(["mcp"])
    assert ns.command == "mcp"
