"""Google Drive for the hosted app, plugged in underneath the core.

The person picks files on Google's own screen. That screen signs them in
and gives this app the ``drive.file`` permission: the files they picked,
plus the folders this app makes. Nothing else in their Drive is reachable.

The core already knows how to reach Drive through a signed-in request
helper that Hermes provides. This module supplies the same helper, so the
core runs here unchanged.
"""
from __future__ import annotations

import json
import os
import sys
import time
import types
import urllib.error
import urllib.request
from urllib.parse import parse_qs, quote, urlencode, urlsplit

AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
REVOKE = "https://oauth2.googleapis.com/revoke"
FILES = "https://www.googleapis.com/drive/v3/files"
SCOPE = "https://www.googleapis.com/auth/drive.file"
FOLDER = "application/vnd.google-apps.folder"
MAX_PICK = 20
PICKED = "picked"            # stands for "the files the person picked"
NO_BASE = "unmisfile-none"   # stands for our folder before it exists
BASE_NAME = "Unmisfile"
_FIELDS = "id,name,mimeType,parents,modifiedTime,size,trashed"

# The connection of the request being served. service.py sets it under its
# lock, so two people's requests can never share one.
_current: dict | None = None


class NotSignedIn(Exception):
    """Google no longer accepts this sign-in."""


class HTTPError(Exception):
    """The connection failed. The core treats httpx's error of this name as
    "a write may have landed, check before retrying", which is the safe
    reading here too."""


HTTPError.__module__ = "httpx"


class Response:
    def __init__(self, status: int, headers: dict, body: bytes) -> None:
        self.status, self.headers, self.body = status, headers, body
        self.text = body.decode("utf-8", "replace")

    def json(self):
        return json.loads(self.body)


def client() -> tuple[str, str] | None:
    pair = (os.environ.get("UNMISFILE_GOOGLE_CLIENT_ID"),
            os.environ.get("UNMISFILE_GOOGLE_CLIENT_SECRET"))
    return pair if all(pair) else None


def enabled() -> bool:
    return client() is not None


def _http(method, url, headers, data, timeout) -> Response:
    request = urllib.request.Request(url, data=data, headers=headers,
                                     method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as r:
            return Response(r.status, dict(r.headers), r.read())
    except urllib.error.HTTPError as exc:
        return Response(exc.code, dict(exc.headers), exc.read())
    except (urllib.error.URLError, OSError) as exc:
        raise HTTPError(type(exc).__name__) from None


# --------------------------------------------------------------- sign-in


def auth_url(redirect_uri: str, state: str) -> str:
    return AUTH + "?" + urlencode({
        "client_id": client()[0], "redirect_uri": redirect_uri,
        "response_type": "code", "scope": SCOPE, "state": state,
        "access_type": "offline", "prompt": "consent",
        "trigger_onepick": "true", "allow_multiple": "true",
        "mimetypes": "image/png,image/jpeg,image/webp"})


def _token(fields: dict) -> dict:
    client_id, secret = client()
    reply = _http("POST", TOKEN, {
        "Content-Type": "application/x-www-form-urlencoded"}, urlencode({
            "client_id": client_id, "client_secret": secret, **fields,
        }).encode(), 20)
    if reply.status != 200:
        raise NotSignedIn
    doc = reply.json()
    out = {"access": doc["access_token"],
           "expires": time.time() + int(doc.get("expires_in", 0)) - 60}
    if doc.get("refresh_token"):
        out["refresh"] = doc["refresh_token"]
    if "scope" in doc and SCOPE not in doc["scope"].split():
        raise NotSignedIn
    return out


def exchange(code: str, redirect_uri: str) -> dict:
    return _token({"grant_type": "authorization_code", "code": code,
                   "redirect_uri": redirect_uri})


def revoke(connection: dict) -> None:
    token = connection.get("refresh") or connection.get("access")
    if token:
        _http("POST", REVOKE, {
            "Content-Type": "application/x-www-form-urlencoded"},
            urlencode({"token": token}).encode(), 20)


def use(connection: dict | None) -> None:
    global _current
    _current = connection


# ------------------------------------------------ what the core calls


def _send(method: str, url: str, body=None, timeout: float = 60) -> Response:
    now = _current
    if not now or not now.get("access"):
        raise NotSignedIn("Connect Google Drive first.")
    if time.time() >= now.get("expires", 0):
        if not now.get("refresh"):
            raise NotSignedIn("The Google sign-in ended.")
        now.update(_token({"grant_type": "refresh_token",
                           "refresh_token": now["refresh"]}))
    headers = {"Authorization": f"Bearer {now['access']}"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()
    return _http(method, url, headers, data, timeout)


def credentialed_provider_request(_oauth_id, method, url, *, json=None,
                                  timeout=60) -> Response:
    if method == "GET" and url.startswith(FILES + "?"):
        query = parse_qs(urlsplit(url).query).get("q", [""])[0]
        if f"'{NO_BASE}' in parents" in query:
            return _listing([])
        if f"'{PICKED}' in parents" in query:
            return _picked()
    return _send(method, url, json, timeout)


def _listing(files: list) -> Response:
    return Response(200, {}, json.dumps({"files": files}).encode())


def _picked() -> Response:
    """The picked files, read one by one: this permission cannot list the
    folder they are in."""
    files = []
    for file_id in _current["picked"]:
        reply = _send("GET", f"{FILES}/{quote(file_id, safe='')}?"
                      + urlencode({"fields": _FIELDS}))
        if reply.status == 404:
            continue
        if reply.status != 200:
            return reply
        doc = reply.json()
        if not doc.get("trashed") and doc["mimeType"].startswith("image/"):
            files.append(doc)
    return _listing(files)


def base_folder(create: bool) -> str:
    """This app's own top folder. Everything it files goes inside, because
    it cannot see folders the person made."""
    reply = _send("GET", FILES + "?" + urlencode({
        "q": f"name = '{BASE_NAME}' and 'root' in parents and "
             f"mimeType = '{FOLDER}' and trashed = false",
        "fields": "files(id)"}))
    if reply.status == 200 and reply.json().get("files"):
        return reply.json()["files"][0]["id"]
    if reply.status != 200:
        raise NotSignedIn if reply.status == 401 else HTTPError(
            f"HTTP {reply.status}")
    if not create:
        return NO_BASE
    made = _send("POST", FILES + "?fields=id", {
        "name": BASE_NAME, "mimeType": FOLDER, "parents": ["root"]})
    if made.status != 200:
        raise HTTPError(f"HTTP {made.status}")
    return made.json()["id"]


def install() -> None:
    """Put the helper where the core looks for Hermes's."""
    package = types.ModuleType("hermes_cli")
    package.__path__ = []
    module = types.ModuleType("hermes_cli.plugin_provider_requests")
    module.credentialed_provider_request = credentialed_provider_request
    module.ProviderNotSignedIn = NotSignedIn
    package.plugin_provider_requests = module
    sys.modules.setdefault("hermes_cli", package)
    sys.modules["hermes_cli.plugin_provider_requests"] = module
