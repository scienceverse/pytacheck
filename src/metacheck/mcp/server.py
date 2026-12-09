"""Stdlib JSON-RPC 2.0 Model Context Protocol (MCP) server over stdio.

Exposes pytacheck's paper and data-package checks as MCP tools so AI editors,
assistants, and editorial workflows (metacheck #571) can call them directly
without extra third-party MCP dependencies.
"""

from __future__ import annotations

import contextlib
import io
import json
import math
import sys
from pathlib import Path
from typing import Any, TextIO

import pandas as pd

PROTOCOL_VERSION = "2024-11-05"

_TOOL_DEFS: list[dict[str, Any]] = [
    {
        "name": "list_modules",
        "description": "List available metacheck / pytacheck check modules with titles and sections.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "include_packs": {
                    "type": "boolean",
                    "description": "Include modules from installed community packs (default false).",
                    "default": False,
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "module_help",
        "description": "Return documentation, description, and parameters for a check module.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "module": {
                    "type": "string",
                    "description": "Module name or pack::module reference (e.g. 'credit_check').",
                },
            },
            "required": ["module"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_presets",
        "description": "List available check presets (built-in and installed packs).",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "check_paper",
        "description": (
            "Run metacheck modules or a preset on a local manuscript file "
            "(JSON, XML, PDF, DOCX, or HTML) and return structured results."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Path to the manuscript file.",
                },
                "modules": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Module names to run in order (overrides preset).",
                },
                "preset": {
                    "type": "string",
                    "description": "Preset name (e.g. 'default', 'replication_research::editorial').",
                },
                "offline": {
                    "type": "boolean",
                    "description": "Skip modules requiring network or LLM access (default false).",
                    "default": False,
                },
                "args": {
                    "type": "object",
                    "description": "Optional per-module parameter overrides {module_name: {param: value}}.",
                },
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "check_text",
        "description": (
            "Run one or more metacheck modules directly on raw manuscript text "
            "(useful for screening excerpts, drafts, or author metadata)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {
                    "type": "string",
                    "description": "Manuscript text or excerpt to check.",
                },
                "modules": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Module names to run (e.g. ['credit_check', 'forensic_check']).",
                },
                "title": {
                    "type": "string",
                    "description": "Optional paper title.",
                },
                "authors": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "given": {"type": "string"},
                            "family": {"type": "string"},
                            "orcid": {"type": "string"},
                            "affiliation": {"type": "string"},
                        },
                    },
                    "description": "Optional list of authors with given/family/orcid/affiliation.",
                },
                "args": {
                    "type": "object",
                    "description": "Optional per-module parameter overrides {module_name: {param: value}}.",
                },
            },
            "required": ["text", "modules"],
            "additionalProperties": False,
        },
    },
    {
        "name": "check_package",
        "description": (
            "Check a research data package (local folder, zip/tar archive, or public "
            "GitHub/GitLab/OSF/Zenodo/4TU repository URL) and return structured findings."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {
                    "type": "string",
                    "description": "Local folder/archive path or public repository URL/DOI.",
                },
                "modules": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Datapackage module names to run.",
                },
                "preset": {
                    "type": "string",
                    "description": "Datapackage preset name (e.g. 'datapackage', 'tue::raps').",
                },
                "offline": {
                    "type": "boolean",
                    "description": "Disallow network/LLM checks (default false).",
                    "default": False,
                },
            },
            "required": ["source"],
            "additionalProperties": False,
        },
    },
]


def _to_jsonable(value: Any, *, max_rows: int = 50) -> Any:
    """Convert pandas/numpy/path objects into clean JSON-serializable structures."""
    if value is None or isinstance(value, bool | str | int):
        return value
    if isinstance(value, float):
        return None if (math.isnan(value) or math.isinf(value)) else value
    if value is pd.NA:
        return None
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, pd.DataFrame):
        truncated = len(value) > max_rows
        sub = value.iloc[:max_rows]
        records = [
            {str(k): _to_jsonable(v, max_rows=max_rows) for k, v in rec.items()}
            for rec in sub.to_dict(orient="records")
        ]
        return {"rows": records, "n_rows": len(value), "truncated": truncated}
    if isinstance(value, pd.Series):
        return [_to_jsonable(v, max_rows=max_rows) for v in value.tolist()[:max_rows]]
    if isinstance(value, dict):
        return {str(k): _to_jsonable(v, max_rows=max_rows) for k, v in value.items()}
    if isinstance(value, list | tuple | set):
        return [_to_jsonable(v, max_rows=max_rows) for v in value]
    # numpy / pandas scalar fallback
    item_fn = getattr(value, "item", None)
    if callable(item_fn):
        with contextlib.suppress(Exception):
            return _to_jsonable(item_fn(), max_rows=max_rows)
    return str(value)


def _format_module_output(out: Any) -> dict[str, Any]:
    res: dict[str, Any] = {
        "module": getattr(out, "module", None),
        "title": getattr(out, "title", None),
        "traffic_light": out.get("traffic_light") if hasattr(out, "get") else None,
        "summary_text": out.get("summary_text") if hasattr(out, "get") else None,
    }
    if hasattr(out, "summary_table") and isinstance(out.summary_table, pd.DataFrame):
        res["summary_table"] = _to_jsonable(out.summary_table)
    tbl = out.get("table") if hasattr(out, "get") else None
    if isinstance(tbl, pd.DataFrame):
        res["table"] = _to_jsonable(tbl)
    return res


def _run_tool(name: str, arguments: dict[str, Any]) -> Any:
    if name == "list_modules":
        from metacheck.module import module_list

        include_packs = bool(arguments.get("include_packs", False))
        df = module_list(pack="*" if include_packs else None)
        cols = [c for c in ("name", "title", "description", "section") if c in df.columns]
        items = _to_jsonable(df[cols], max_rows=500)["rows"]
        return {"modules": items, "count": len(items)}

    if name == "module_help":
        from metacheck.module import module_find

        mod = str(arguments.get("module") or "").strip()
        if not mod:
            raise ValueError("'module' is required")
        spec = module_find(mod)
        return {
            "name": spec.name,
            "title": spec.title,
            "description": spec.description,
            "details": spec.details,
            "section": spec.section,
            "keywords": list(spec.keywords),
            "params": dict(spec.params),
            "arg_defaults": _to_jsonable(spec.arg_defaults),
        }

    if name == "list_presets":
        from metacheck.presets import preset_list

        return _to_jsonable(preset_list(), max_rows=200)

    if name == "check_paper":
        from metacheck.io.read import read
        from metacheck.presets import select
        from metacheck.provenance import run_modules

        path = str(arguments.get("path") or "").strip()
        if not path:
            raise ValueError("'path' is required")
        modules = arguments.get("modules")
        preset = arguments.get("preset")
        offline = bool(arguments.get("offline", False))
        mod_args = arguments.get("args") or {}

        paper = read(path)
        sel = select(
            modules=modules,
            preset=preset,
            args=mod_args,
            use_config=False,
            offline=True if offline else None,
        )
        chain = run_modules(paper, sel)
        return {
            "path": path,
            "results": [_format_module_output(out) for out in chain],
        }

    if name == "check_text":
        from metacheck import test_paper
        from metacheck.module import module_run

        text = str(arguments.get("text") or "")
        modules = arguments.get("modules")
        if not isinstance(modules, list) or not modules:
            raise ValueError("'modules' must be a non-empty list of module names")
        title = arguments.get("title")
        authors = arguments.get("authors")
        mod_args = arguments.get("args") or {}

        paper = test_paper(text=text)
        if title and isinstance(paper.get("info"), pd.DataFrame) and len(paper["info"]) > 0:
            paper["info"].loc[paper["info"].index[0], "title"] = str(title)
        if isinstance(authors, list) and authors:
            paper["author"] = pd.DataFrame(authors)

        results: list[dict[str, Any]] = []
        current: Any = paper
        for m in modules:
            m_name = str(m)
            kwargs = mod_args.get(m_name, {}) if isinstance(mod_args, dict) else {}
            current = module_run(current, m_name, **kwargs)
            results.append(_format_module_output(current))
        return {"results": results}

    if name == "check_package":
        from metacheck.datapackage import check_package

        source = str(arguments.get("source") or "").strip()
        if not source:
            raise ValueError("'source' is required")
        modules = arguments.get("modules")
        preset = arguments.get("preset")
        offline = bool(arguments.get("offline", False))
        chain = check_package(
            source,
            preset=preset,
            modules=modules,
            offline=True if offline else None,
        )
        return {
            "source": source,
            "results": [_format_module_output(out) for out in chain],
            "files": sorted(chain.files.keys()) if hasattr(chain, "files") else [],
        }

    raise KeyError(f"Unknown tool: {name}")


class MCPServer:
    """Minimal JSON-RPC 2.0 MCP server exposing metacheck / pytacheck tools."""

    def __init__(self, *, name: str = "pytacheck", version: str | None = None) -> None:
        if version is None:
            from metacheck import __version__

            version = __version__
        self.name = name
        self.version = version

    def handle_message(self, message: dict[str, Any]) -> dict[str, Any] | None:
        """Process one decoded JSON-RPC 2.0 request and return a response dict (or None)."""
        msg_id = message.get("id")
        method = message.get("method")
        params = message.get("params") or {}

        # Notifications have no id and expect no response
        if method == "notifications/initialized" or (
            isinstance(method, str) and method.startswith("notifications/")
        ):
            return None

        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": self.name, "version": self.version},
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": _TOOL_DEFS}}

        if method == "tools/call":
            tool_name = params.get("name")
            arguments = params.get("arguments") or {}
            if not isinstance(tool_name, str) or not isinstance(arguments, dict):
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32602, "message": "Invalid tools/call params"},
                }
            # Redirect stdout during tool calls so libraries never corrupt JSON-RPC framing
            buf = io.StringIO()
            try:
                with contextlib.redirect_stdout(buf):
                    payload = _run_tool(tool_name, arguments)
                text = json.dumps(payload, ensure_ascii=False, indent=2)
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [{"type": "text", "text": text}],
                        "isError": False,
                    },
                }
            except KeyError as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32601, "message": str(exc)},
                }
            except Exception as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [{"type": "text", "text": f"Error: {exc}"}],
                        "isError": True,
                    },
                }

        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def serve_stdio(
        self,
        stdin: TextIO | None = None,
        stdout: TextIO | None = None,
    ) -> int:
        """Run the newline-delimited JSON-RPC 2.0 loop over stdin/stdout."""
        in_stream = sys.stdin if stdin is None else stdin
        out_stream = sys.stdout if stdout is None else stdout

        for raw_line in in_stream:
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError as exc:
                err_resp = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
                out_stream.write(json.dumps(err_resp, ensure_ascii=False) + "\n")
                out_stream.flush()
                continue
            if not isinstance(msg, dict):
                continue
            resp = self.handle_message(msg)
            if resp is not None:
                out_stream.write(json.dumps(resp, ensure_ascii=False) + "\n")
                out_stream.flush()
        return 0


def serve_stdio(stdin: TextIO | None = None, stdout: TextIO | None = None) -> int:
    """Start the pytacheck MCP server on stdio."""
    return MCPServer().serve_stdio(stdin=stdin, stdout=stdout)
