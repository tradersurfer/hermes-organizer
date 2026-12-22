#!/usr/bin/env python3
"""MCP server: the Organizer's 7 tools for Claude Code and other MCP hosts.

Speaks the Model Context Protocol over stdio, one JSON message per line,
with no extra dependency. Every call goes to the same handlers the Hermes
plugin uses (hermes-plugin/tools.py), so the gates are the same ones:
per-item approval, matching hashes, dry-run by default.

    claude mcp add hermes-organizer -- python /path/to/run_mcp.py

The tools that can change files are marked as such, so a host that asks
before running a tool can ask before those.
"""
from __future__ import annotations

import contextlib
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PLUGIN = ROOT / "hermes-plugin"

# Newest first. A client asking for something else is offered the newest.
PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")

_CHANGES_DRIVE = {"organizer_execute", "organizer_rollback"}
_READ_ONLY = {"organizer_verify"}

INSTRUCTIONS = (
    "Organizes unnamed images in Google Drive or in a folder on this "
    "computer. Order: organizer_scan, show "
    "the user every old name, new name and folder, organizer_approve with "
    "only the file IDs they approved, organizer_execute as a dry-run, then "
    "organizer_execute with execute: true after they confirm that exact "
    "plan. Never approve on the user's behalf, and never re-scan between "
    "approval and execution."
)


def _load_plugin():
    """The plugin package, loaded by path (its folder has a hyphen)."""
    spec = importlib.util.spec_from_file_location(
        "hermes_plugin", PLUGIN / "__init__.py",
        submodule_search_locations=[str(PLUGIN)])
    package = importlib.util.module_from_spec(spec)
    sys.modules["hermes_plugin"] = package
    spec.loader.exec_module(package)
    return package


class Server:
    """Answers one decoded JSON-RPC message at a time."""

    def __init__(self) -> None:
        plugin = _load_plugin()
        self._handlers = {name: fn for name, _schema, fn in plugin._TOOLS}
        self._tools = [self._describe(schema)
                       for _name, schema, _fn in plugin._TOOLS]

    @staticmethod
    def _describe(schema: dict) -> dict:
        name = schema["name"]
        return {
            "name": name,
            "description": schema["description"],
            "inputSchema": schema["parameters"],
            "annotations": {
                "readOnlyHint": name in _READ_ONLY,
                "destructiveHint": name in _CHANGES_DRIVE,
            },
        }

    def handle(self, message) -> dict | None:
        """The response to send, or None when none is due."""
        if not isinstance(message, dict) or "method" not in message:
            if isinstance(message, dict) and "id" in message:
                return None  # a reply to a request this server never made
            return _error(None, -32600, "Invalid request")
        if "id" not in message:
            return None  # a notification
        request_id, method = message["id"], message["method"]
        params = message.get("params") or {}
        if not isinstance(params, dict):
            return _error(request_id, -32602, "params must be an object")
        if method == "initialize":
            asked = params.get("protocolVersion")
            return _result(request_id, {
                "protocolVersion": (asked if asked in PROTOCOL_VERSIONS
                                    else PROTOCOL_VERSIONS[0]),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "hermes-organizer", "version": "0.3.0"},
                "instructions": INSTRUCTIONS,
            })
        if method == "ping":
            return _result(request_id, {})
        if method == "tools/list":
            return _result(request_id, {"tools": self._tools})
        if method == "tools/call":
            return self._call(request_id, params)
        return _error(request_id, -32601, f"Method not found: {method}")

    def _call(self, request_id, params: dict) -> dict:
        handler = self._handlers.get(params.get("name"))
        if handler is None:
            return _error(request_id, -32602,
                          f"Unknown tool: {params.get('name')}")
        # stdout carries the protocol. A library that prints would corrupt
        # it, so anything printed during a call goes to stderr.
        with contextlib.redirect_stdout(sys.stderr):
            text = handler(params.get("arguments") or {})
        return _result(request_id, {
            "content": [{"type": "text", "text": text}],
            "isError": json.loads(text).get("status") != "success",
        })


def _result(request_id, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _error(request_id, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": request_id,
            "error": {"code": code, "message": message}}


def main() -> int:
    server = Server()
    # UTF-8 on both ends: Windows would otherwise use a legacy code page.
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            response = server.handle(json.loads(line))
        except ValueError:
            response = _error(None, -32700, "Parse error")
        if response is not None:
            sys.stdout.write(json.dumps(response) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
