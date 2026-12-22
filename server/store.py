"""Where a workspace lives between requests.

A workspace is the handful of small JSON files the Organizer core writes
(demo Drive, proposals, approvals, change log). The host may answer each
request on a different machine, so they are loaded before a request and
saved after it. Rows are keyed by a hash of the workspace ID, and the
contents are encrypted with a key made from that ID. The ID is not in the
table, so a copy of the table alone gives away nothing.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import urllib.error
import urllib.request
import zlib

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAX_BYTES = 500_000


class Conflict(Exception):
    """Another request changed this workspace first."""


class StoreError(Exception):
    """Storage did not answer."""


def key_for(workspace_id: str) -> str:
    return hashlib.sha256(workspace_id.encode()).hexdigest()


def _cipher(workspace_id: str) -> AESGCM:
    return AESGCM(hashlib.sha256(b"seal\0" + workspace_id.encode()).digest())


def _seal(workspace_id: str, files: dict) -> dict:
    nonce = os.urandom(12)
    body = zlib.compress(json.dumps(files).encode())
    sealed = base64.b64encode(nonce + _cipher(workspace_id).encrypt(
        nonce, body, key_for(workspace_id).encode())).decode()
    if len(sealed) > MAX_BYTES:
        raise StoreError("this workspace is too large to save")
    return {"sealed": sealed}


def _unseal(workspace_id: str, row: dict) -> dict:
    if "sealed" not in row:
        return row  # saved before contents were encrypted
    raw = base64.b64decode(row["sealed"])
    try:
        body = _cipher(workspace_id).decrypt(
            raw[:12], raw[12:], key_for(workspace_id).encode())
    except InvalidTag as exc:
        raise StoreError("this workspace cannot be opened") from exc
    return json.loads(zlib.decompress(body))


class MemoryStore:
    """For tests and local runs."""

    def __init__(self) -> None:
        self._rows: dict[str, tuple[int, str]] = {}

    def load(self, workspace_id: str):
        row = self._rows.get(key_for(workspace_id))
        return None if row is None else (
            row[0], _unseal(workspace_id, json.loads(row[1])))

    def save(self, workspace_id: str, version: int, files: dict) -> None:
        body = json.dumps(_seal(workspace_id, files))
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
        return None if not row else (
            row["version"], _unseal(workspace_id, row["files"]))

    def save(self, workspace_id: str, version: int, files: dict) -> None:
        if not self._call("tidy_save", {
                "p_key": key_for(workspace_id), "p_version": version,
                "p_files": _seal(workspace_id, files)}):
            raise Conflict


def from_env():
    url = os.environ.get("TIDY_SUPABASE_URL")
    key = os.environ.get("TIDY_SUPABASE_PUBLISHABLE_KEY")
    return SupabaseStore(url, key) if url and key else MemoryStore()
