"""What the plugin can do, on top of the unchanged Organizer core.

There is deliberately no function here that lets the assistant approve:
approve() is called by the review page only, and the tools in mcp.py do
not include it.
"""
from __future__ import annotations

import contextlib
import glob
import hashlib
import hmac
import importlib.util
import json
import os
import re
import secrets
import sys
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

from . import google
from .store import Conflict, StoreError, key_for

ROOT = Path(__file__).resolve().parent.parent
DEMO_FILES = Path(__file__).resolve().parent / "demo_files"
INBOX = "demo-inbox"
DRIVE_FILE = "google.json"  # kept out of the core's folder
_ID = re.compile(r"tw_[A-Za-z0-9_-]{43}")
# The core finds its data folder through the process environment, so one
# request at a time uses it.
_LOCK = threading.Lock()


SIGNED_OUT = ("Google Drive is not connected any more. Give the user "
              "connect_url from get_status to connect again.")
CUT_OFF = ("Some files may have moved, but the result could not be saved. "
           "Check the status. undo_changes puts everything back.")
NO_HOME = ("Google did not say which folder {name} is in, so undo could not "
           "put it back. Nothing was changed.")


class Problem(Exception):
    """Something the user can act on, in plain words."""


def _load_tools():
    folder = ROOT / "hermes-plugin"
    spec = importlib.util.spec_from_file_location(
        "tidy_core", folder / "__init__.py",
        submodule_search_locations=[str(folder)])
    package = importlib.util.module_from_spec(spec)
    sys.modules["tidy_core"] = package
    spec.loader.exec_module(package)
    return importlib.import_module("tidy_core.tools")


tools = _load_tools()
board = importlib.import_module(
    tools.workspace.__name__.rpartition(".")[0] + ".board")
# The core waits a second between Drive calls to stay under Google's limit.
# The demo Drive is a local file, so here that wait would only time out the
# assistant. Real Drive allows far more than this app sends: it is capped at
# 20 files a run, and the core backs off when Google asks it to.
importlib.import_module(
    board.__name__.rpartition(".")[0] + ".indexer"
).RateLimiter.wait = lambda self: None
google.install()


def _call(name: str, args: dict, **kwargs) -> dict:
    with contextlib.redirect_stdout(sys.stderr):
        out = json.loads(getattr(tools, name)(args, **kwargs))
    if out.get("status") != "success":
        if "sign-in" in (out.get("error") or "") or "signed in" in (
                out.get("error") or ""):
            raise Problem(SIGNED_OUT)
        raise Problem(out.get("error") or "That did not work.")
    return out


class Service:
    def __init__(self, store, base_url: str = "") -> None:
        self.store, self.base_url = store, base_url.rstrip("/")
        self._drive: dict | None = None  # the open workspace's connection

    # ------------------------------------------------------- workspaces

    @contextlib.contextmanager
    def _open(self, workspace_id: str, write: bool):
        """The workspace's files in a temporary data folder."""
        if not isinstance(workspace_id, str) or not _ID.fullmatch(workspace_id):
            raise Problem("Unknown workspace. Start with start_demo.")
        row = self.store.load(workspace_id)
        if row is None:
            raise Problem("This demo has expired. Start a new one with "
                          "start_demo.")
        version, files = row
        drive = json.loads(files.pop(DRIVE_FILE, "null"))
        with _LOCK, tempfile.TemporaryDirectory(prefix="tidy-") as folder:
            _unpack(folder, files)
            before = dict(os.environ)
            os.environ["ORGANIZER_DATA_DIR"] = folder
            os.environ["ORGANIZER_DRIVE_CHANNEL"] = (
                "demo" if drive is None else "hermes")
            self._drive, self._version = drive, version
            self._started = False
            google.use(drive)
            try:
                yield folder
            except google.NotSignedIn:
                raise Problem(SIGNED_OUT) from None
            except google.HTTPError:
                raise Problem("Google Drive did not answer. Check the "
                              "status, then try again.") from None
            finally:
                started = self._started
                google.use(None)
                for key in ("ORGANIZER_DATA_DIR", "ORGANIZER_DRIVE_CHANNEL"):
                    os.environ.pop(key, None)
                    if key in before:
                        os.environ[key] = before[key]
                try:
                    if write:
                        # Saved even after a failure: a run that stopped
                        # partway has a log, and undo needs it.
                        self._checkpoint(workspace_id, folder)
                except (Problem, StoreError):
                    if started:
                        raise Problem(CUT_OFF) from None
                    raise
                finally:
                    self._drive = None

    def _checkpoint(self, workspace_id: str, folder: str) -> None:
        files = _pack(folder)
        if self._drive is not None:
            files[DRIVE_FILE] = json.dumps(self._drive)
        self._save(workspace_id, self._version, files)
        self._version += 1

    def _save(self, workspace_id, version, files):
        try:
            self.store.save(workspace_id, version, files)
        except Conflict:
            raise Problem("Something else changed this workspace at the "
                          "same moment. Check the status, then try again."
                          ) from None

    def review_url(self, workspace_id: str) -> str:
        return f"{self.base_url}/review/{workspace_id}"

    # ------------------------------------------------------------ tools

    def start_demo(self) -> dict:
        workspace_id = "tw_" + secrets.token_urlsafe(32)
        names = sorted(p.name for p in DEMO_FILES.glob("*.png"))
        files = [{"id": INBOX, "name": "Unsorted", "parents": ["root"],
                  "mimeType": "application/vnd.google-apps.folder"}]
        files += [{"id": f"demo-file-{n:02d}", "name": name,
                   "mimeType": "image/png", "parents": [INBOX],
                   "modifiedTime": "2026-11-12T20:45:45.149Z",
                   "local_path": name} for n, name in enumerate(names, 1)]
        self._save(workspace_id, 0, {"demo-drive.json": json.dumps(
            {"files": files, "next_id": 100})})
        return {"workspace": workspace_id, "demo": True, "files": names,
                "next": "Call scan_files with this workspace."}

    def scan_files(self, workspace_id: str) -> dict:
        with self._open(workspace_id, write=True) as folder:
            if _active_logs(folder):
                raise Problem("Some files are already moved. Undo them "
                              "before scanning again.")
            if self._drive is not None and not self._drive.get("access"):
                raise Problem("Google Drive is not connected yet. Give the "
                              "user connect_url from get_status.")
            # Working copies stay inside this folder, which is removed when
            # the request ends.
            _call("organizer_scan", {
                "drive_folder_id": INBOX if self._drive is None
                else google.PICKED, "vision": "off", "limit": 50,
                "download_dir": os.path.join(folder, "copies")})
            return self._status(workspace_id, folder)

    def get_status(self, workspace_id: str) -> dict:
        with self._open(workspace_id, write=False) as folder:
            return self._status(workspace_id, folder)

    def preview_changes(self, workspace_id: str) -> dict:
        with self._open(workspace_id, write=False) as folder:
            plan = self._plan(self._pending(folder))
            return {"moved": False, "would_change": [
                self._step(s) for s in plan["steps"]],
                "new_folders": [self._shown(p) for p in plan["new_folders"]],
                "next": "Show this to the user. Call apply_changes only "
                        "after they say yes to this exact list."}

    def apply_changes(self, workspace_id: str, confirm=False) -> dict:
        if confirm is not True:
            raise Problem("Nothing was changed. Pass confirm: true after "
                          "the user says yes to the preview.")
        with self._open(workspace_id, write=True) as folder:
            args = self._pending(folder)
            plan = self._plan(args)
            if self._drive is None:
                out = _call("organizer_execute", {**args, "execute": True})
            else:
                out = self._apply_real(workspace_id, folder, args, plan)
            checked = out["verification"]
            return {"changed": len(out["executed"]),
                    "checked_ok": sum(1 for v in checked if v["ok"]),
                    "undo": "Call undo_changes to put them back.",
                    **self._status(workspace_id, folder)}

    def _apply_real(self, workspace_id, folder, args, plan) -> dict:
        """Write the undo history first, then move the files.

        The core logs each move as it lands, in a folder that is gone if the
        server is cut off. So every planned move is saved as if it had
        landed. Undo checks each file and leaves the ones that never moved.
        """
        now = datetime.now(timezone.utc).isoformat()
        planned = [{
            "file_id": s["file_id"], "original_name": s["original_name"],
            "original_parent_ids": s["original_parent_ids"],
            "new_name": s["proposed_filename"], "new_parent_ids": [],
            "proposal_hash": s["proposal_hash"], "timestamp": now,
        } for s in plan["steps"]]
        early = args["log_path"].replace(".jsonl", "-started.jsonl")
        _append(early, planned)
        self._checkpoint(workspace_id, folder)
        self._started = True
        try:
            return _call("organizer_execute", {
                **args, "execute": True,
                "root_folder_id": google.base_folder(create=True)})
        except Problem:
            # The first file without a log line is the one the run stopped
            # on. It may have moved, so undo has to know about it.
            log = args["log_path"]
            done = {r.get("file_id") for r in _records(log)} \
                if os.path.exists(log) else set()
            _append(log, [p for p in planned if p["file_id"] not in done][:1])
            raise
        finally:
            os.remove(early)

    def _plan(self, args: dict) -> dict:
        """The dry run. Refuses the whole batch if any file could not be
        moved, or could not be put back afterwards."""
        if self._drive is not None:
            args = {**args,
                    "root_folder_id": google.base_folder(create=False)}
        plan = _call("organizer_execute", args)
        if plan["refused"]:
            raise Problem("Nothing was changed. " + " ".join(plan["refused"]))
        for step in plan["steps"]:
            if not step["original_parent_ids"]:
                raise Problem(NO_HOME.format(name=step["original_name"]))
        return plan

    def undo_changes(self, workspace_id: str, confirm=False) -> dict:
        with self._open(workspace_id, write=confirm is True) as folder:
            logs = _active_logs(folder)
            if not logs:
                raise Problem("There is nothing to undo.")
            out = _call("organizer_rollback", {
                "log_path": logs[-1], "execute": confirm is True})
            if confirm is not True:
                return {"restored": 0, "would_restore": len(
                    out.get("would_restore", [])),
                    "next": "Pass confirm: true after the user says yes."}
            return {"restored": len(out["restored"]),
                    **self._status(workspace_id, folder)}

    # ------------------------------------------------------ real Drive

    def connect_drive(self) -> dict:
        if not google.enabled():
            raise Problem("Google Drive is not available yet. Offer the "
                          "demo instead.")
        workspace_id = "tw_" + secrets.token_urlsafe(32)
        self._save(workspace_id, 0,
                   {DRIVE_FILE: json.dumps({"picked": []})})
        return {"workspace": workspace_id, "demo": False,
                "connect_url": self.connect_url(workspace_id),
                "next": "Give the user connect_url. They sign in to Google "
                        "and pick up to 20 images. Then call scan_files."}

    def connect_url(self, workspace_id: str) -> str:
        return f"{self.base_url}/connect/{workspace_id}"

    def finish_connect(self, workspace_id: str, code: str, picked: list,
                       owner: str | None) -> str:
        """Save the sign-in and tie the workspace to this browser."""
        picked = [p for p in picked if re.fullmatch(r"[A-Za-z0-9_-]+", p)]
        if not picked:
            raise Problem("No images were picked. Go back and choose some.")
        with self._open(workspace_id, write=True) as folder:
            drive = self._drive
            if drive is None:
                raise Problem("This is a demo. It cannot be connected.")
            if drive.get("owner"):
                self._check(owner)
            if _active_logs(folder):
                raise Problem("Some files are already moved. Undo them "
                              "before picking more.")
            tokens = google.exchange(code, self.redirect_uri)
            owner = owner if drive.get("owner") else secrets.token_urlsafe(32)
            drive.update(tokens, picked=picked[:google.MAX_PICK],
                         left_out=max(0, len(picked) - google.MAX_PICK),
                         owner=hashlib.sha256(owner.encode()).hexdigest())
            return owner

    @property
    def redirect_uri(self) -> str:
        return f"{self.base_url}/google/callback"

    @staticmethod
    def cookie(workspace_id: str) -> str:
        return "um_owner_" + key_for(workspace_id)[:16]

    def _check(self, owner: str | None) -> None:
        """Real files answer only to the browser that signed in to Google.
        Having the link is not enough, for an assistant or anyone else."""
        if self._drive is None:
            return
        sent = hashlib.sha256((owner or "").encode()).hexdigest()
        if not hmac.compare_digest(sent, self._drive.get("owner") or ""):
            raise Problem("Open this page in the same browser you used to "
                          "connect Google Drive.")

    def page_status(self, workspace_id: str, owner: str | None) -> dict:
        with self._open(workspace_id, write=False) as folder:
            self._check(owner)
            return self._status(workspace_id, folder)

    def disconnect(self, workspace_id: str, owner: str | None) -> dict:
        with self._open(workspace_id, write=True) as folder:
            self._check(owner)
            if self._drive is not None:
                google.revoke(self._drive)
                for key in ("access", "refresh", "expires"):
                    self._drive.pop(key, None)
            return self._status(workspace_id, folder)

    # ------------------------------------------------- review page only

    def approve(self, workspace_id: str, items,
                owner: str | None = None) -> dict:
        """Record the owner's ticks. Each item names the file and the
        proposal shown on the page, so a newer scan cannot swap what was
        approved."""
        wanted = {}
        for item in items if isinstance(items, list) else []:
            if isinstance(item, dict):
                wanted[str(item.get("file_id"))] = item.get("proposal")
        if not wanted:
            raise Problem("Tick at least one file first.")
        with self._open(workspace_id, write=True) as folder:
            self._check(owner)
            path = _latest(folder, "proposals-*.json")
            if path is None:
                raise Problem("There is nothing to approve yet.")
            rows = {r["file_id"]: r
                    for r in self._status(workspace_id, folder)["files"]}
            for file_id, proposal in wanted.items():
                row = rows.get(file_id)
                if row is None or row["proposal"] != proposal:
                    raise Problem("The suggestions changed since this page "
                                  "loaded. Reload it and look again.")
                if row["status"] not in ("proposed", "restored", "approved"):
                    raise Problem(f"{row['old_name']} cannot be approved "
                                  "right now.")
            stamp = tools.workspace.stamp()
            _call("organizer_approve", {
                "proposals_path": path,
                "batch_proposals_path": f"batch-{stamp}.json",
                "approvals_path": f"approvals-{stamp}.json",
                "approved_file_ids": sorted(wanted),
            }, recorded_by="review page (owner)")
            return self._status(workspace_id, folder)

    # ---------------------------------------------------------- reading

    @staticmethod
    def _pending(folder: str) -> dict:
        """The newest approval that has not been run."""
        approvals = _latest(folder, "approvals-*.json")
        if approvals is None:
            raise Problem("Nothing is approved yet. Send the user to the "
                          "review page.")
        stamp = os.path.basename(approvals)[len("approvals-"):-len(".json")]
        log = os.path.join(folder, f"log-{stamp}.jsonl")
        if _all(folder, f"log-{stamp}*.jsonl"):
            raise Problem("The approved files are already done. To move "
                          "more, the user approves them on the review page.")
        return {"proposals_path": os.path.join(folder, f"batch-{stamp}.json"),
                "approvals_path": approvals, "log_path": log}

    def _shown(self, path: str | None) -> str | None:
        """Real files go inside this app's own top folder."""
        return path if self._drive is None or not path \
            else f"/{google.BASE_NAME}{path}"

    def _step(self, step: dict) -> dict:
        return {"old_name": step.get("original_name"),
                "new_name": step.get("proposed_filename"),
                "folder": self._shown(step.get("target_folder_path"))}

    def _status(self, workspace_id: str, folder: str) -> dict:
        out = {"demo": self._drive is None,
               "review_url": self.review_url(workspace_id)}
        if self._drive is None:
            out["drive"] = _listing(
                _read(os.path.join(folder, "demo-drive.json"))["files"])
        else:
            out.update(connected=bool(self._drive.get("access")),
                       connect_url=self.connect_url(workspace_id),
                       picked=len(self._drive["picked"]),
                       left_out=self._drive.get("left_out", 0))
        path = _latest(folder, "proposals-*.json")
        if path is None:
            return {**out, "scanned": False, "files": [], "counts": {},
                    "next": "Call scan_files." if out.get("connected", True)
                    else "Give the user connect_url."}
        doc = _read(path)
        hashes = {e["file_id"]: e.get("proposal_hash")
                  for e in doc["proposals"]}
        view = board.build_board(
            doc, [_read(p) for p in _all(folder, "approvals-*.json")],
            [_records(p) for p in _all(folder, "log-*.jsonl")])
        files = [{
            "file_id": r["file_id"], "old_name": r["original_name"],
            "new_name": r["proposed_filename"],
            "folder": self._shown(r["target_folder_path"]), "kind": r["subcategory"],
            "sure_percent": round((r["confidence"] or 0) * 100),
            "status": r["status"], "proposal": hashes[r["file_id"]],
        } for r in view["rows"]]
        counts = {k: v for k, v in view["counts"].items() if v}
        return {**out, "scanned": True, "files": files, "counts": counts,
                "next": _next(counts)}


def _next(counts: dict) -> str:
    if counts.get("approved"):
        return "The user approved files. Call preview_changes."
    if counts.get("proposed") or counts.get("restored"):
        return ("Give the user review_url. Only they can approve, on that "
                "page. Then call get_status.")
    return "Nothing is waiting."


def _read(path: str) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _records(path: str) -> list[dict]:
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def _append(path: str, records: list[dict]) -> None:
    with open(path, "a", encoding="utf-8") as fh:
        fh.writelines(json.dumps(r) + "\n" for r in records)


def _all(folder: str, pattern: str) -> list[str]:
    return sorted(glob.glob(os.path.join(glob.escape(folder), pattern)))


def _latest(folder: str, pattern: str) -> str | None:
    return (_all(folder, pattern) or [None])[-1]


def _active_logs(folder: str) -> list[str]:
    return [p for p in _all(folder, "log-*.jsonl")
            if tools._execution.active_records(_records(p))]


def _listing(files: list[dict]) -> list[dict]:
    """Every file with the folder it is in right now."""
    by_id = {f["id"]: f for f in files}

    def path(folder_id):
        parts = []
        while folder_id in by_id:
            parts.insert(0, by_id[folder_id]["name"])
            folder_id = by_id[folder_id]["parents"][0]
        return " / ".join(parts)

    return [{"name": f["name"], "folder": path(f["parents"][0])}
            for f in files if "folder" not in f["mimeType"]]


def _pack(folder: str) -> dict:
    files = {}
    for path in _all(folder, "*.json*"):
        name = os.path.basename(path)
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        if name == "demo-drive.json":
            doc = json.loads(text)
            for f in doc["files"]:
                if "local_path" in f:
                    f["local_path"] = os.path.basename(f["local_path"])
            text = json.dumps(doc)
        elif name.startswith("scan-"):
            continue  # the full text of every image; nothing here needs it
        files[name] = text
    return files


def _unpack(folder: str, files: dict) -> None:
    for name, text in files.items():
        if os.path.basename(name) != name:
            raise Problem("This workspace is damaged.")
        if name == "demo-drive.json":
            doc = json.loads(text)
            for f in doc["files"]:
                if "local_path" in f:
                    f["local_path"] = str(
                        DEMO_FILES / os.path.basename(f["local_path"]))
            text = json.dumps(doc)
        with open(os.path.join(folder, name), "w", encoding="utf-8") as fh:
            fh.write(text)
