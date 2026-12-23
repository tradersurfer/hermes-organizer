"""A pretend Google Drive, for demos and for trying the page safely.

Answers the same four verbs as the real channel. State lives in memory,
or in one JSON file (``demo-drive.json`` in the data folder) when the
``demo`` channel is on, so the agent tools and the dashboard backend see
the same Drive. It never opens a network connection.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import threading

from . import workspace
from .errors import DriveAuthError, DriveCliError

FOLDER_MIME = "application/vnd.google-apps.folder"
STATE_FILE = "demo-drive.json"

_LOCK = threading.Lock()


def _unescape(value: str) -> str:
    return value.replace("\\'", "'").replace("\\\\", "\\")


class DemoDrive:
    """In-memory Drive; saved to ``path`` after each write when given."""

    def __init__(self, files: list[dict], path: str | None = None,
                 next_id: int = 100) -> None:
        self.state = {f["id"]: dict(f) for f in files}
        self.writes: list[tuple] = []
        self._path = path
        self._next = next_id

    @classmethod
    def open_default(cls) -> "DemoDrive":
        """The file-backed demo Drive in the data folder."""
        path = os.path.join(workspace.data_dir(), STATE_FILE)
        try:
            with open(path, encoding="utf-8") as fh:
                doc = json.load(fh)
        except FileNotFoundError as exc:
            raise DriveAuthError(
                f"The demo Drive is not set up: {path} is missing. "
                "Run demo/seed_demo.py first."
            ) from exc
        return cls(doc["files"], path=path, next_id=doc.get("next_id", 100))

    def save(self) -> None:
        if self._path:
            workspace.write_json(self._path, {
                "files": list(self.state.values()), "next_id": self._next,
            })

    def run(self, args: list[str]) -> dict:
        """Answer one ``files <verb>`` call."""
        with _LOCK:
            return self._run(args)

    def _run(self, args: list[str]) -> dict:
        verb = args[1]
        params = (json.loads(args[args.index("--params") + 1])
                  if "--params" in args else {})
        body = (json.loads(args[args.index("--json") + 1])
                if "--json" in args else {})
        if verb == "get":
            return dict(self._file(params["fileId"]))
        if verb == "list":
            return {"files": self._matches(params["q"])}
        self.writes.append((verb, params, body))
        if verb == "create":
            new_id = f"demo-folder-{self._next}"
            self._next += 1
            self.state[new_id] = {
                "id": new_id, "name": body["name"],
                "mimeType": FOLDER_MIME, "parents": list(body["parents"]),
            }
            self.save()
            return {"id": new_id}
        if verb == "update":
            f = self._file(params["fileId"])
            if "name" in body:
                f["name"] = body["name"]
            for parent in filter(None, params.get("addParents", "").split(",")):
                if parent not in f["parents"]:
                    f["parents"].append(parent)
            gone = params.get("removeParents", "").split(",")
            f["parents"] = [p for p in f["parents"] if p not in gone]
            self.save()
            return dict(f)
        raise DriveCliError(f"demo Drive has no verb {verb!r}")

    def _file(self, file_id: str) -> dict:
        f = self.state.get(file_id)
        if f is None:
            raise DriveCliError("not found", stderr="404 Not Found")
        return f

    def _matches(self, query: str) -> list[dict]:
        parent = re.search(r"'([^']+)' in parents", query)
        name = re.search(r"name = '((?:[^'\\]|\\.)*)'", query)
        mime = re.search(r"mimeType = '([^']*)'", query)
        images = "mimeType contains 'image/'" in query
        out = []
        for f in self.state.values():
            if parent and parent.group(1) not in f.get("parents", []):
                continue
            if name and f["name"] != _unescape(name.group(1)):
                continue
            if mime and f.get("mimeType") != mime.group(1):
                continue
            if images and not f.get("mimeType", "").startswith("image/"):
                continue
            out.append({k: v for k, v in f.items() if k != "local_path"})
        return out

    def download(self, file_id: str, dest_path: str) -> str:
        source = self._file(file_id).get("local_path")
        if not source or not os.path.isfile(source):
            raise DriveCliError("demo file has no content",
                                stderr="404 Not Found")
        shutil.copyfile(source, dest_path)
        return dest_path
