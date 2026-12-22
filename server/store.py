"""Where a workspace lives between requests.

A workspace is the handful of small JSON files the Organizer core writes
(demo Drive, proposals, approvals, change log). The host may answer each
request on a different machine, so they are loaded before a request and
saved after it. Rows are keyed by a hash of the workspace ID: reading the
table does not give anyone a usable ID.
"""
from __future__ import annotations

import hashlib
import json
import os
import urllib.error
import urllib.request

MAX_BYTES = 500_000


class Conflict(Exception):
    """Another request changed this workspace first."""


class StoreError(Exception):
    """Storage did not answer."""


def key_for(workspace_id: str) -> str:
    return hashlib.sha256(workspace_id.encode()).hexdigest()


class MemoryStore:
    """For tests and local runs."""

    def __init__(self) -> None:
        self._rows: dict[str, tuple[int, str]] = {}

    def load(self, workspace_id: str):
        row = self._rows.get(key_for(workspace_id))
        return None if row is None else (row[0], json.loads(row[1]))

    def save(self, workspace_id: str, version: int, files: dict) -> None:
        body = _encode(files)
        key = key_for(workspace_id)
        if self._rows.get(key, (0, ""))[0] != version:
            raise Conflict
        self._rows[key] = (version + 1, body)


class SupabaseStore:
    """Two database functions, called with the project's publishable key.

    The functions are the only way in: the table itself is not reachable
    with that key, and there is no call that lists workspaces.
    """

    def __init__(self, url: str, publishable_key: str) -> None:
        self._url, self._key = url.rstrip("/"), publishable_key

    def _call(self, function: str, args: dict):
        request = urllib.request.Request(
            f"{self._url}/rest/v1/rpc/{function}",
            data=json.dumps(args).encode(),
            headers={"apikey": self._key, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                return json.loads(response.read() or b"null")
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            raise StoreError(f"storage call {function} failed") from exc

    def load(self, workspace_id: str):
        row = self._call("tidy_load", {"p_key": key_for(workspace_id)})
        return None if not row else (row["version"], row["files"])

    def save(self, workspace_id: str, version: int, files: dict) -> None:
        _encode(files)
        if not self._call("tidy_save", {
                "p_key": key_for(workspace_id), "p_version": version,
                "p_files": files}):
            raise Conflict


def _encode(files: dict) -> str:
    body = json.dumps(files)
    if len(body) > MAX_BYTES:
        raise StoreError("this workspace is too large to save")
    return body


def from_env():
    url = os.environ.get("TIDY_SUPABASE_URL")
    key = os.environ.get("TIDY_SUPABASE_PUBLISHABLE_KEY")
    return SupabaseStore(url, key) if url and key else MemoryStore()
