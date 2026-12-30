#!/usr/bin/env python3
"""MCP server: the Organizer's 7 tools for Claude Code and other MCP hosts.

Speaks the Model Context Protocol over stdio, one JSON message per line,
with no extra dependency. Every call goes to the same handlers the Hermes
plugin uses (hermes-plugin/tools.py), so the gates are the same ones:
per-item approval, matching hashes, dry-run by default.

    claude mcp add hermes-organizer -- python /path/to/run_mcp.py

The tools that can change files are marked as such. A real execute or
rollback also asks the host to confirm with the person, through MCP
elicitation. If the host cannot ask, the run is refused. There is no
tool an agent can call to answer that question.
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
        self._plugin = plugin
        self._handlers = {name: fn for name, _schema, fn in plugin._TOOLS}
        self._tools = [self._describe(schema)
                       for _name, schema, _fn in plugin._TOOLS]
        self._client_caps: dict = {}
        self._elicit_n = 0
        self._stdin = sys.stdin
        self._stdout = sys.stdout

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
            caps = params.get("capabilities") or {}
            self._client_caps = caps if isinstance(caps, dict) else {}
            return _result(request_id, {
                "protocolVersion": (asked if asked in PROTOCOL_VERSIONS
                                    else PROTOCOL_VERSIONS[0]),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "hermes-organizer", "version": "0.4.2"},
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
        name = params.get("name")
        handler = self._handlers.get(name)
        if handler is None:
            return _error(request_id, -32602,
                          f"Unknown tool: {name}")
        args = params.get("arguments") or {}
        kwargs = {}
        if (name in _CHANGES_DRIVE and isinstance(args, dict)
                and args.get("execute") is True):
            refusal = self._confirm_with_human(name, args)
            if refusal:
                text = json.dumps({"status": "error", "error": refusal})
                return _result(request_id, {
                    "content": [{"type": "text", "text": text}],
                    "isError": True,
                })
            kwargs["human_confirmed"] = True
        # stdout carries the protocol. A library that prints would corrupt
        # it, so anything printed during a call goes to stderr.
        with contextlib.redirect_stdout(sys.stderr):
            text = handler(args, **kwargs)
        return _result(request_id, {
            "content": [{"type": "text", "text": text}],
            "isError": json.loads(text).get("status") != "success",
        })

    def _confirm_with_human(self, name: str, args: dict) -> str | None:
        """Ask the person through the host, or refuse. Never an agent."""
        tools = self._plugin.tools
        ask = tools.approval_request(name, args)
        if ask is None:
            return ("This run could not be shown for confirmation, so "
                    "nothing was renamed or moved.")
        if ask.get("action") == "block":
            return ask.get("message") or (
                "This run was refused. Nothing was renamed or moved.")
        if "elicitation" not in self._client_caps:
            return ("This MCP host cannot ask you to confirm a real run "
                    "or undo, so nothing was renamed or moved. Use a host "
                    "that supports elicitation, the Organizer page in "
                    "Hermes Desktop, or the command line.")
        if not self._elicit(ask.get("message") or "Confirm this run?"):
            return ("The run was not confirmed, so nothing was renamed "
                    "or moved.")
        return None

    def _elicit(self, message: str) -> bool:
        """One elicitation round-trip. Anything other than a clear yes
        is a no."""
        self._elicit_n += 1
        req_id = f"elicit-{self._elicit_n}"
        self._stdout.write(json.dumps({
            "jsonrpc": "2.0",
            "id": req_id,
            "method": "elicitation/create",
            "params": {
                "message": message,
                "requestedSchema": {
                    "type": "object",
                    "properties": {
                        "confirm": {
                            "type": "boolean",
                            "title": "Yes, do this",
                            "description": "Only a person should answer.",
                        },
                    },
                    "required": ["confirm"],
                },
            },
        }) + "\n")
        self._stdout.flush()
        while True:
            line = self._stdin.readline()
            if not line:
                return False
            try:
                reply = json.loads(line)
            except ValueError:
                return False
            if not isinstance(reply, dict) or reply.get("id") != req_id:
                return False
            result = reply.get("result") or {}
            if result.get("action") != "accept":
                return False
            content = result.get("content") or {}
            return content.get("confirm") is True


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
