"""Model Context Protocol (MCP) tools and stdio server (port of ``R/mcp.R``).

Expose metacheck checks as Model Context Protocol (MCP) tools so AI assistants,
coding agents, and external editorial workflows can call metacheck directly
(#571).

* :func:`metacheck_mcp_tools` returns the four MCP tool definitions wrapping
  ``module_list()``, ``module_info()``, and ``module_run()`` on files or raw
  text.
* :func:`metacheck_mcp_server` runs a JSON-RPC 2.0 MCP server over stdio
  (or any text streams passed via *input* / *output*).

The tool ``metacheck_check_paper`` reads the file with :func:`metacheck.read`,
so it takes a JSON, single-paper ``.bibr`` archive, XML, or Word (``.docx``)
file. A PDF or web page cannot be read directly: convert it first with
:func:`metacheck.convert`. A file that does not exist or cannot be read raises
an error rather than returning an empty result.
"""

from __future__ import annotations

import io
import json
import math
import os
import re
import sys
import warnings
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, TextIO

import numpy as np
import pandas as pd

__all__ = [
    "MCPTool",
    "metacheck_mcp_server",
    "metacheck_mcp_tools",
]

_MCP_PROTOCOL_VERSION = "2024-11-05"

# What each tool does, as the assistant reads it.
_MCP_DESCRIPTIONS: dict[str, str] = {
    "list_modules": "List available metacheck check modules with titles and descriptions.",
    "module_help": "Return documentation and metadata for a metacheck module.",
    "check_paper": (
        "Run one or more metacheck modules on a paper in a local file: a JSON, single-paper .bibr archive, XML or Word (.docx) file. "
        "A PDF or a web page cannot be read; it must first be converted to JSON or .bibr with metacheck's convert()."
    ),
    "check_text": "Run one or more metacheck modules directly on raw manuscript text.",
}

_MCP_PATH_DESCRIPTION = "Path to the manuscript file (.json, .bibr, .xml or .docx)."

_READABLE_EXT_RE = re.compile(r"\.(json|xml|docx|bibr)$", re.IGNORECASE)


def _mcp_tool_name(name: str) -> str:
    """Strip the optional ``metacheck_`` prefix so both prefixed and bare names work."""
    return re.sub(r"^metacheck_", "", name)


def _utf8_safe(text: str) -> str:
    # half an emoji has no UTF-8, and strict JSON readers refuse it as \ud83d too
    return text.encode("utf-8", "replace").decode("utf-8")


def _json_safe(value: Any) -> Any:
    """Convert pandas / numpy / NA values into plain JSON-serialisable Python objects."""
    if value is None or value is pd.NA:
        return None
    if isinstance(value, bool | np.bool_):
        return bool(value)
    if isinstance(value, int | np.integer):
        return int(value)
    if isinstance(value, float | np.floating):
        f = float(value)
        return None if (math.isnan(f) or math.isinf(f)) else f
    if isinstance(value, str):
        return _utf8_safe(value)
    if isinstance(value, pd.DataFrame):
        return [_json_safe(rec) for rec in value.to_dict(orient="records")]
    if isinstance(value, Mapping):
        return {_utf8_safe(str(k)): _json_safe(v) for k, v in value.items()}
    if isinstance(value, list | tuple | np.ndarray):
        return [_json_safe(v) for v in value]
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    return _utf8_safe(str(value))


def _to_json(payload: Any, *, pretty: bool = True) -> str:
    if pretty:
        return json.dumps(_json_safe(payload), indent=2, ensure_ascii=False)
    # a line for the client, in ASCII: it can be written whatever the encoding of the output
    return json.dumps(_json_safe(payload), separators=(",", ":"))


def _mcp_read_paper(path: str) -> Any:
    """Read one paper file for ``metacheck_check_paper``, failing clearly on bad input."""
    from metacheck.io.read import read
    from metacheck.papers.model import Paper

    if not path or not path.strip():
        raise ValueError("'path' is required")
    if os.path.isdir(path):
        raise ValueError(f"Give the path of one file, not of a folder: {path}")
    if not os.path.exists(path):
        raise ValueError(f"There is no file at {path}")
    if not _READABLE_EXT_RE.search(path):
        raise ValueError(
            f"Metacheck reads JSON, .bibr, XML and Word (.docx) files, not {os.path.basename(path)}. "
            "Convert a PDF or a web page first with convert(), and check the "
            "file it saves."
        )

    from metacheck.io.bibr_archive import ArchiveError, inspect_bibr_archive, is_bibr_archive

    if path.lower().endswith(".bibr") or is_bibr_archive(path):
        try:
            insp = inspect_bibr_archive(path)
        except (ArchiveError, ValueError, OSError) as exc:
            raise ValueError(f"Could not read {os.path.basename(path)}: {exc}") from exc
        if insp.papers != 1:
            raise ValueError(
                f"metacheck_check_paper requires a single-paper .bibr archive, "
                f"got {insp.papers} papers in {os.path.basename(path)}"
            )

    warned: list[str] = []
    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            paper = read(path)
        warned = [str(w.message) for w in caught]
    except Exception as exc:
        raise ValueError(f"Could not read {os.path.basename(path)}: {exc}") from exc

    text_tbl = paper.get("text") if isinstance(paper, Paper) else None
    if not isinstance(paper, Paper) or not isinstance(text_tbl, pd.DataFrame) or len(text_tbl) == 0:
        detail = f": {'; '.join(warned)}" if warned else ""
        raise ValueError(f"Could not read {os.path.basename(path)}{detail}")
    return paper


def _mcp_df_to_list(df: Any, max_rows: int = 50) -> dict[str, Any] | None:
    """Convert a DataFrame to a bounded JSON-ready structure (port of ``.mcp_df_to_list()``)."""
    if not isinstance(df, pd.DataFrame):
        return None
    n = len(df)
    sub = df.head(max_rows) if n > max_rows else df
    return {
        "rows": _json_safe(sub),
        "n_rows": int(n),
        "truncated": n > max_rows,
    }


def _mcp_format_output(out: Any, mod_name: str | None = None) -> dict[str, Any]:
    """Extract the compact MCP response dict for one module run (port of ``.mcp_format_output()``)."""
    summary_table = getattr(out, "summary_table", None)
    table = getattr(out, "table", None)
    return {
        "module": getattr(out, "module", None) or mod_name,
        "title": getattr(out, "title", None),
        "traffic_light": getattr(out, "traffic_light", None),
        "summary_text": getattr(out, "summary_text", None),
        "summary_table": _mcp_df_to_list(summary_table)
        if isinstance(summary_table, pd.DataFrame)
        else None,
        "table": _mcp_df_to_list(table) if isinstance(table, pd.DataFrame) else None,
    }


def _mcp_tool_defs() -> list[dict[str, Any]]:
    """JSON-Schema tool definitions returned by ``tools/list`` (port of ``.mcp_tool_defs()``)."""
    return [
        {
            "name": "metacheck_list_modules",
            "description": _MCP_DESCRIPTIONS["list_modules"],
            "inputSchema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
        {
            "name": "metacheck_module_help",
            "description": _MCP_DESCRIPTIONS["module_help"],
            "inputSchema": {
                "type": "object",
                "properties": {
                    "module": {
                        "type": "string",
                        "description": "Module name (e.g. 'funding_check').",
                    }
                },
                "required": ["module"],
                "additionalProperties": False,
            },
        },
        {
            "name": "metacheck_check_paper",
            "description": _MCP_DESCRIPTIONS["check_paper"],
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": _MCP_PATH_DESCRIPTION},
                    "modules": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Module names to run in order.",
                    },
                },
                "required": ["path", "modules"],
                "additionalProperties": False,
            },
        },
        {
            "name": "metacheck_check_text",
            "description": _MCP_DESCRIPTIONS["check_text"],
            "inputSchema": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Manuscript text or excerpt."},
                    "modules": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Module names to run in order.",
                    },
                    "title": {"type": "string", "description": "Optional paper title."},
                },
                "required": ["text", "modules"],
                "additionalProperties": False,
            },
        },
    ]


def _coerce_modules_arg(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        return [raw] if raw.strip() else []
    if isinstance(raw, list | tuple):
        return [str(m) for m in raw if m is not None and str(m).strip()]
    return [str(raw)]


def _mcp_run_tool(name: str, args: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Execute one MCP tool by name (port of ``.mcp_run_tool()``)."""
    from metacheck.module import module_info, module_list, module_run, use
    from metacheck.papers.io import test_paper

    asked = name
    tool = _mcp_tool_name(name)
    params = dict(args or {})

    # Never load local Python module files or untrusted project path packs from
    # client-supplied MCP module names (same trust boundary as api/app.py).
    with use(allow_local=False):
        if tool == "list_modules":
            mods_df = module_list()
            cols = [c for c in ("name", "title", "description", "section") if c in mods_df.columns]
            sub = mods_df.loc[:, cols]
            return {"modules": _json_safe(sub), "count": len(sub)}

        if tool == "module_help":
            mod = str(params.get("module") or "")
            if not mod.strip():
                raise ValueError("'module' is required")
            info = module_info(mod)
            return {
                "name": mod,
                "title": info.title or mod,
                "description": info.description or "",
                "details": info.details or "",
                "keywords": list(info.keywords or ()),
            }

        if tool == "check_paper":
            path = str(params.get("path") or "")
            mods = _coerce_modules_arg(params.get("modules"))
            if not mods:
                raise ValueError("'modules' must be a non-empty list of module names")
            paper = _mcp_read_paper(path)
            cur: Any = paper
            res: list[dict[str, Any]] = []
            for m in mods:
                cur = module_run(cur, m)
                res.append(_mcp_format_output(cur, m))
            return {"path": path, "results": res}

        if tool == "check_text":
            txt = _utf8_safe(str(params.get("text") or ""))
            mods = _coerce_modules_arg(params.get("modules"))
            title = _utf8_safe(str(params.get("title") or "Draft Manuscript"))
            if not mods:
                raise ValueError("'modules' must be a non-empty list of module names")
            paper = test_paper(text=txt)
            if title.strip() and isinstance(paper.info, pd.DataFrame) and len(paper.info):
                info_df = paper.info.copy()
                info_df["title"] = pd.Series([title], index=info_df.index, dtype="string")
                paper.info = info_df
            cur = paper
            res = []
            for m in mods:
                cur = module_run(cur, m)
                res.append(_mcp_format_output(cur, m))
            return {"results": res}

    raise ValueError(f"Unknown tool: {asked}")


def _mcp_handle_request(msg: Mapping[str, Any]) -> dict[str, Any] | None:
    """Handle one decoded JSON-RPC 2.0 message (port of ``.mcp_handle_request()``).

    Returns a response dict, or ``None`` for ``notifications/*`` messages.
    """
    msg_id = msg.get("id")
    method = str(msg.get("method") or "")
    params = msg.get("params")
    if not isinstance(params, Mapping):
        params = {}

    if method.startswith("notifications/"):
        return None

    if method == "initialize":
        try:
            from metacheck._version import __version__ as ver
        except Exception:
            ver = "0.0.0"
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": _MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "metacheck", "version": ver},
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": _mcp_tool_defs()}}

    if method == "tools/call":
        tname = params.get("name")
        targs = params.get("arguments")
        if not isinstance(tname, str) or not tname:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32602, "message": "Invalid tools/call params"},
            }
        if targs is not None and not isinstance(targs, Mapping):
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32602, "message": "Invalid tools/call arguments"},
            }
        try:
            payload = _mcp_run_tool(tname, targs or {})
            txt = _to_json(payload, pretty=True)
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": txt}],
                    "isError": False,
                },
            }
        except Exception as exc:
            err_msg = str(exc)
            if err_msg.startswith("Unknown tool:"):
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32601, "message": err_msg},
                }
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": f"Error: {err_msg}"}],
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


@dataclass(frozen=True)
class MCPTool:
    """One callable MCP tool definition returned by :func:`metacheck_mcp_tools`."""

    name: str
    description: str
    input_schema: dict[str, Any]
    handler: Callable[..., str]

    def __call__(self, **kwargs: Any) -> str:
        return self.handler(**kwargs)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
        }


def metacheck_mcp_tools() -> list[MCPTool]:
    """Return MCP tool definitions wrapping metacheck checks (port of ``metacheck_mcp_tools()``).

    Returns four :class:`MCPTool` objects (``metacheck_list_modules``,
    ``metacheck_module_help``, ``metacheck_check_paper``, ``metacheck_check_text``)
    whose ``name``, ``description``, and ``input_schema`` match the built-in stdio
    server and whose ``handler`` (or calling the tool directly) returns pretty
    JSON text.
    """
    defs = {d["name"]: d for d in _mcp_tool_defs()}

    def _list_modules() -> str:
        return _to_json(_mcp_run_tool("list_modules"), pretty=True)

    def _module_help(module: str) -> str:
        return _to_json(_mcp_run_tool("module_help", {"module": module}), pretty=True)

    def _check_paper(path: str, modules: list[str]) -> str:
        return _to_json(
            _mcp_run_tool("check_paper", {"path": path, "modules": modules}), pretty=True
        )

    def _check_text(text: str, modules: list[str], title: str = "Draft Manuscript") -> str:
        return _to_json(
            _mcp_run_tool("check_text", {"text": text, "modules": modules, "title": title}),
            pretty=True,
        )

    handlers: dict[str, Callable[..., str]] = {
        "metacheck_list_modules": _list_modules,
        "metacheck_module_help": _module_help,
        "metacheck_check_paper": _check_paper,
        "metacheck_check_text": _check_text,
    }
    return [
        MCPTool(
            name=name,
            description=defs[name]["description"],
            input_schema=defs[name]["inputSchema"],
            handler=handlers[name],
        )
        for name in (
            "metacheck_list_modules",
            "metacheck_module_help",
            "metacheck_check_paper",
            "metacheck_check_text",
        )
    ]


def metacheck_mcp_server(
    input: TextIO | None = None,
    output: TextIO | None = None,
) -> int:
    """Start a metacheck Model Context Protocol (MCP) server over stdio.

    Port of ``R/mcp.R::metacheck_mcp_server()``. Reads newline-delimited
    JSON-RPC 2.0 requests from *input* (defaults to ``sys.stdin``) and writes
    JSON-RPC 2.0 responses to *output* (defaults to ``sys.stdout``).

    Returns ``0`` on clean EOF.
    """
    if input is None and isinstance(sys.stdin, io.TextIOWrapper):
        # JSON-RPC is UTF-8, which is not what a pipe has on every system
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    con_in = sys.stdin if input is None else input
    con_out = sys.stdout if output is None else output

    def _emit(obj: Mapping[str, Any]) -> None:
        con_out.write(_to_json(obj, pretty=False) + "\n")
        con_out.flush()

    for raw_line in con_in:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception as exc:
            _emit(
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
            )
            continue
        if not isinstance(msg, Mapping):
            continue
        resp = _mcp_handle_request(msg)
        if resp is not None:
            _emit(resp)
    return 0
