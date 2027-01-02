"""Execution layer for Hermes Organizer v0.7.0.

Turns approved proposals into real Drive renames + moves — and only
then. The scan path (run_scan.py) never imports this module for
writing; run_execute.py is the only entry point that does.

Flow:
  scan -> proposals file -> user approves (copy + flip approved) ->
  execute (dry-run by default) -> verify -> rollback if needed.

Gates — execution refuses unless ALL hold:
  1. The caller passes ``execute=True`` AND a fresh, single-use
     write token minted by ``mint_write_token()`` at the approved
     moment (run_execute.py --execute, or the plugin's
     organizer_execute / organizer_rollback with execute: true).
     There is no module-global flag: each token authorizes exactly
     one call, so two concurrent calls can never share
     authorization. A call without a token, or with a spent token,
     is refused with zero writes.
  2. A valid approvals file exists; every actionable proposal is
     approved with a ``proposal_hash`` matching the proposals file
     (see proposals.py — a re-scan makes old approvals stale).
  3. The target name does not already exist in the target folder
     (checked by listing the folder before each rename; the namer's
     dedup suffix only handles collisions *within* one scan).
  4. Never delete. There is no delete call in this module, anywhere
     in the codebase, or in any test helper. Rollback restores names
     and parents; it never removes a file.

Drive calls go through drive_channel: the local CLI in development, or
Hermes's own Google sign-in when installed as a plugin. The token's
write scope cannot be checked up front, so a 403 on a write is a clean
refusal: WriteScopeError tells the user to reconnect Drive with write
access.

Every executed change is appended to a JSONL execution log
(write-through, one record per change, before moving to the next
file) so a crash mid-batch still leaves a rollback trail. After
execution, each file is re-fetched by ID and its name + parents
compared against the plan — success is verified, never assumed.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone

from . import drive_channel
from .errors import (  # noqa: F401 - re-exported, callers import them here
    DriveAuthError,
    DriveCliError,
    DriveTimeoutError,
    ExecutionDisabled,
    ExecutionError,
    FileChanged,
    FileInUse,
    GateRefused,
    LocalFileError,
    WriteScopeError,
    is_not_found,
)
from .indexer import (
    DRIVE_LIST_MAX_PAGE_SIZE,
    DriveIndexer,
    RateLimiter,
    _escape_query_value,
    _fetch_all_pages,
    check_drive_id,
)
from .proposals import match_approvals, proposal_hash

_MINT_KEY = object()  # module-private: only mint_write_token() can build a token


class WriteToken:
    """Per-call write authorization.

    Minted by ``mint_write_token()`` at the exact moment the caller
    holds the user's approval to write. Single-use: ``execute()`` /
    ``rollback()`` spend the token on entry, so one token authorizes
    exactly one write call. Tokens are independent objects — two
    concurrent calls hold different tokens and neither can observe
    the other's authorization. There is deliberately no
    module-global flag to race on (the old WRITE_ENABLED global was
    removed for exactly that hazard: in a multi-request gateway two
    requests could interleave on the shared flag).
    """

    __slots__ = ("_spent", "covers")

    def __init__(self, key: object, covers=()) -> None:
        if key is not _MINT_KEY:
            raise TypeError(
                "WriteToken must be minted via mint_write_token()"
            )
        self._spent = False
        self.covers = frozenset(covers)

    @property
    def spent(self) -> bool:
        """True once this token has authorized a call."""
        return self._spent

    def _spend(self) -> None:
        self._spent = True


def _name_of(entry: dict) -> str:
    """What a token calls one change: its proposal hash. Logs from early
    versions have none, so those go by file ID."""
    return entry.get("proposal_hash") or entry["file_id"]


def hashes_of(entries) -> set[str]:
    """The changes a token for these proposals or log records covers."""
    return {_name_of(e) for e in entries}


def mint_write_token(covers) -> WriteToken:
    """Mint a fresh single-use write token for one execute()/rollback() call.

    ``covers`` names every change it is good for (see ``hashes_of``). A
    run holding any other change is refused before its first write.

    Call this only at the approved moment: run_execute.py --execute,
    or the plugin's organizer_execute / organizer_rollback with
    execute: true after the user's yes. Minting a token does not
    write anything — it only creates the per-call authorization the
    write path requires alongside execute=True.
    """
    return WriteToken(_MINT_KEY, covers)


def _require_write_token(token: object) -> WriteToken:
    """Validate a token and spend it, or refuse with zero writes.

    Returns the spent token. A missing token, a non-token, or an
    already-spent token raises GateRefused.
    """
    if not isinstance(token, WriteToken) or token.spent:
        raise GateRefused(
            "Write refused: pass execute=True with a fresh write token "
            "(mint one with mint_write_token() at the approved moment, "
            "e.g. run_execute.py --execute). A token authorizes exactly "
            "one call; reuse and cross-call sharing are refused. "
            "Dry-run is the default; nothing was written."
        )
    token._spend()
    return token


def _require_covered(token: WriteToken, entries, what: str) -> None:
    """Refuse the whole run when the token does not name every change."""
    outside = [e["original_name"] for e in entries
               if _name_of(e) not in token.covers]
    if outside:
        raise GateRefused(
            f"{what} refused: the write token does not cover "
            + ", ".join(repr(n) for n in outside)
            + ". A token is good only for the changes it was made for; "
            "nothing was written."
        )


DRIVE_FOLDER_MIME = "application/vnd.google-apps.folder"


@dataclass
class DriveWriter:
    """The Drive write channel (rate-limited, JSON in and out).

    ``write_calls`` counts files update/create calls so tests
    and dry-run audits can prove zero writes happened.
    """

    # What people call this place, and how a log records it. A folder on
    # this computer has its own writer (see local_drive.LocalWriter).
    place = "Drive"
    store = None

    rate_per_sec: float = 1.0
    write_calls: int = 0
    _limiter: RateLimiter = field(default_factory=RateLimiter, init=False)

    def __post_init__(self) -> None:
        self._limiter = RateLimiter(self.rate_per_sec)

    def _run(self, args: list[str]) -> dict:
        self._limiter.wait()
        return drive_channel.call(args)

    @staticmethod
    def name_key(name: str) -> str:
        """Two names with one key cannot both be in one folder."""
        return name

    def get_file(self, file_id: str) -> dict:
        """Read-only metadata fetch (id, name, mimeType, parents)."""
        data = self._run(["files", "get", "--params", json.dumps({
            "fileId": file_id,
            "fields": "id,name,mimeType,parents",
        })])
        return data

    def find_child(self, parent_id: str, name: str,
                   mime_type: str | None = None) -> dict | None:
        """First non-trashed child of ``parent_id`` with this name.

        A name-equality query puts every match on page 1, so
        limit=1 is complete: if a match exists, the first page
        holds it.
        """
        check_drive_id(parent_id)
        q = (
            f"'{parent_id}' in parents and "
            f"name = '{_escape_query_value(name)}' and trashed=false"
        )
        if mime_type:
            q += f" and mimeType = '{mime_type}'"
        files = _fetch_all_pages(self._run, {
            "q": q,
            "fields": "files(id,name,mimeType,parents),nextPageToken",
        }, page_size=10, limit=1)
        return files[0] if files else None

    def list_children(self, folder_id: str) -> list[dict]:
        """Non-trashed direct children (id, name, parents).

        Paginated to the end: a collision on a later page is still
        seen by _check_collision.
        """
        check_drive_id(folder_id)
        return _fetch_all_pages(self._run, {
            "q": f"'{folder_id}' in parents and trashed=false",
            "fields": "files(id,name,mimeType,parents),nextPageToken",
        }, page_size=DRIVE_LIST_MAX_PAGE_SIZE)

    def create_folder(self, name: str, parent_id: str) -> str:
        """Create a folder; returns its Drive ID. Counts as a write."""
        try:
            data = self._run(["files", "create", "--params", json.dumps({
                "ignoreDefaultVisibility": True,
            }), "--json", json.dumps({
                "name": name,
                "mimeType": DRIVE_FOLDER_MIME,
                "parents": [parent_id],
            })])
        except DriveCliError as exc:
            raise _translate_write_error(exc) from exc
        self.write_calls += 1
        return data["id"]

    def update_file(self, file_id: str, name: str | None = None,
                    add_parents: list[str] | None = None,
                    remove_parents: list[str] | None = None) -> dict:
        """Rename and/or move in one files.update call. Counts as a write."""
        params: dict = {"fileId": file_id}
        if add_parents:
            params["addParents"] = ",".join(add_parents)
        if remove_parents:
            params["removeParents"] = ",".join(remove_parents)
        args: list[str] = ["files", "update", "--params", json.dumps(params)]
        if name is not None:
            args += ["--json", json.dumps({"name": name})]
        try:
            data = self._run(args)
        except DriveCliError as exc:
            raise _translate_write_error(exc) from exc
        self.write_calls += 1
        return data


def _translate_write_error(exc: DriveCliError) -> ExecutionError:
    """A 403 on a write means the token has no write scope — say so
    plainly instead of surfacing a raw API error."""
    if isinstance(exc, DriveAuthError):
        return ExecutionError(str(exc))
    if "403" in exc.stderr or "insufficientPermissions" in exc.stderr:
        return WriteScopeError(
            "Drive refused the write (HTTP 403): the connected Google "
            "Drive token has no write scope. Reconnect Google Drive "
            "with write access, then retry. Nothing was changed by "
            "this call."
        )
    return ExecutionError(f"Drive write failed: {exc}")


def _split_folder_path(path: str) -> list[str]:
    return [seg for seg in path.strip("/").split("/") if seg]


def resolve_folder(drive: DriveWriter | DriveIndexer, path: str, root_id: str = "root",
                   create: bool = True, on_create=None,
                   ) -> tuple[str | None, list[dict], list[str]]:
    """Resolve ``/Work/Product Photos/2026/`` to a Drive folder ID.

    Walks each segment from ``root_id``; a missing segment is created
    when ``create`` is True. Returns (folder_id, created,
    would_create): folder_id is None when create is False and a
    segment is missing, and would_create lists the full paths that
    would have been created (dry-run reporting). ``created`` is a
    list of {"folder_id", "name", "parent_id"} dicts, so callers can
    log folder creation (rollback needs the IDs; folders are never
    deleted, but the trail must exist). ``on_create`` is called with
    each one the moment it exists, so a run that stops halfway down a
    path still leaves a record of the folders it made.

    ``drive`` may be a DriveWriter (execution) or a DriveIndexer
    (scan-time, read-only): with create=False only find_child is
    called, so no write channel is ever involved.
    """
    parent_id = root_id
    created: list[dict] = []
    would_create: list[str] = []
    prefix = "/"
    # Local folder IDs are "root" or "dir-…" (base64url). Drive IDs use
    # the same alphabet. Anything else is refused before a query is built.
    if not isinstance(root_id, str) or not root_id:
        raise ExecutionError(f"invalid folder ID: {root_id!r}")
    try:
        check_drive_id(root_id)
    except ValueError as exc:
        raise ExecutionError(str(exc)) from exc
    for segment in _split_folder_path(path):
        child = drive.find_child(parent_id, segment, DRIVE_FOLDER_MIME)
        if child is not None:
            parent_id = child["id"]
            prefix = f"{prefix}{segment}/"
            continue
        if not create:
            would_create.append(f"{prefix}{segment}/")
            return None, created, would_create
        folder = {"folder_id": _create_folder(drive, segment, parent_id),
                  "name": segment, "parent_id": parent_id}
        created.append(folder)
        if on_create is not None:
            on_create(folder)
        folder_id = folder["folder_id"]
        parent_id = folder_id
        prefix = f"{prefix}{segment}/"
    return parent_id, created, []


def _create_folder(drive: DriveWriter, name: str, parent_id: str) -> str:
    """Create one folder. After a timeout, look before giving up: the
    folder may exist, and a retry would make a second one."""
    try:
        return drive.create_folder(name, parent_id)
    except DriveTimeoutError:
        child = drive.find_child(parent_id, name, DRIVE_FOLDER_MIME)
        if child is None:
            raise
        return child["id"]


def append_log_record(log_path: str, record: dict) -> None:
    """Write-through: one JSON line per executed change."""
    os.makedirs(os.path.dirname(os.path.abspath(log_path)), exist_ok=True)
    with open(log_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")


def load_log(log_path: str) -> list[dict]:
    """Read an execution log (JSONL) back, newest last."""
    records: list[dict] = []
    with open(log_path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                records.append(json.loads(line))
    return records


def active_records(records: list[dict]) -> list[dict]:
    """File changes in a log that are still in force, in log order.

    A change that was rolled back later in the same log is no longer in
    force. A file executed again after a rollback is.
    """
    active: list[dict] = []
    for record in records:
        if record.get("action") == "rolled_back":
            # One marker undoes one change: the newest for that file.
            for i in range(len(active) - 1, -1, -1):
                if active[i]["file_id"] == record.get("restored_file_id"):
                    del active[i]
                    break
        elif "file_id" in record:
            active.append(record)
    return active


def _latest_per_file(records: list[dict]) -> list[dict]:
    """The last record per file: the only one live Drive can still match."""
    latest = {r["file_id"]: r for r in records if "file_id" in r}
    return [r for r in records
            if "file_id" in r and latest[r["file_id"]] is r]


def _is_local_path(file_id: str) -> bool:
    """An ID is letters, digits, _ and -. Anything with a path separator
    came from a look-only scan of a folder on this computer."""
    return "/" in file_id or "\\" in file_id


def _check_collision(drive: DriveWriter, folder_id: str, name: str,
                     own_id: str) -> str | None:
    """Name already used in the target folder by a *different* file?

    Returns the colliding file's ID, or None when the name is free
    (or already belongs to this file itself).
    """
    for child in drive.list_children(folder_id):
        if (drive.name_key(child["name"]) == drive.name_key(name)
                and child["id"] != own_id):
            return child["id"]
    return None


IN_USE_REASON = "file is in use"


def _in_use(exc: BaseException) -> bool:
    """True when a file on this computer could not be opened because
    another program holds it (a Windows sharing lock) or access to it
    is denied. Only that one file is affected."""
    cause = exc.__cause__
    return isinstance(cause, PermissionError)


def in_use_names(skipped: list[dict]) -> list[str]:
    """The approved files a plan or run left alone because they were open."""
    return [s["original_name"] for s in skipped
            if s["reason"] == IN_USE_REASON]


def plan(proposals_doc: dict, approvals_doc: dict, drive: DriveWriter,
         root_folder_id: str = "root") -> dict:
    """Dry-run plan: everything execute() would do, zero write calls.

    Reads only (files get/list). Refusals are returned in the plan
    instead of raised, so the CLI can print exactly what blocks the
    run. Steps carry the fresh Drive state they were planned against;
    execute() re-checks that state before each write.
    """
    approved, problems = match_approvals(proposals_doc, approvals_doc)
    approved_ids = {e["file_id"] for e in approved}
    skipped = []
    for e in proposals_doc["proposals"]:
        if e.get("proposed_filename") is None:
            skipped.append({
                "file_id": e["file_id"],
                "original_name": e["original_name"],
                "reason": "human review — no proposal to execute",
            })
        elif e["file_id"] not in approved_ids:
            skipped.append({
                "file_id": e["file_id"],
                "original_name": e["original_name"],
                "reason": "not approved",
            })
    result: dict = {
        "refused": list(problems),
        "steps": [],
        "skipped": skipped,
        "folders_to_create": [],
        "new_folders": [],
    }
    if problems:
        return result
    try:
        check_drive_id(root_folder_id)
    except ValueError as exc:
        result["refused"].append(str(exc))
        return result
    folders_seen: set[str] = set()
    targets_seen: dict[tuple[str, str], str] = {}
    for entry in approved:
        file_id = entry["file_id"]
        target = (entry["target_folder_path"],
                  drive.name_key(entry["proposed_filename"]))
        if target in targets_seen:
            # Caught here, before any write. Left to execute(), the
            # second file would stop the run after the first had moved.
            result["refused"].append(
                f"{entry['original_name']!r}: two files in this batch "
                f"would both become {entry['proposed_filename']!r} in "
                f"{entry['target_folder_path']} (the other is "
                f"{targets_seen[target]!r})"
            )
            continue
        targets_seen[target] = entry["original_name"]
        if _is_local_path(file_id):
            result["refused"].append(
                f"{entry['original_name']!r}: this came from a folder scan "
                "that can only be looked at. To move files, scan the folder "
                "they really live in"
            )
            continue
        try:
            current = drive.get_file(file_id)
        except FileChanged:
            result["refused"].append(
                f"{entry['original_name']!r}: its contents changed since it "
                "was scanned. Scan again and approve what it is now"
            )
            continue
        except (DriveCliError, ExecutionError) as exc:
            if _in_use(exc):
                # One file another program holds open (Windows refuses to
                # open it for anyone else). Nothing can be checked or
                # moved for it, so it is left alone and the other
                # approved files go ahead.
                result["skipped"].append({
                    "file_id": file_id,
                    "original_name": entry["original_name"],
                    "reason": IN_USE_REASON,
                })
                continue
            if not is_not_found(exc):
                # Sign-in or network trouble: the same for every file.
                result["refused"].append(
                    f"{drive.place[0].upper()}{drive.place[1:]} could not "
                    f"be read: {exc}")
                break
            result["refused"].append(
                f"{entry['original_name']!r}: file {file_id} not found "
                f"on {drive.place} — re-run the scan"
            )
            continue
        current_parents = list(current.get("parents", []))
        target_id, created, would_create = resolve_folder(
            drive, entry["target_folder_path"], root_folder_id, create=False
        )
        for label in would_create:
            if label not in folders_seen:
                folders_seen.add(label)
                result["folders_to_create"].append(label)
            # folders_to_create names the first missing folder on each
            # path. Nothing can exist below it, so new_folders lists
            # every folder the run will really make.
            path = label
            below = _split_folder_path(entry["target_folder_path"])[
                len(_split_folder_path(label)):]
            for segment in [None, *below]:
                path = path if segment is None else f"{path}{segment}/"
                if path not in result["new_folders"]:
                    result["new_folders"].append(path)
        already_placed = (
            target_id is not None
            and set(current_parents) == {target_id}
            and current.get("name") == entry["proposed_filename"]
        )
        if already_placed:
            result["skipped"].append({
                "file_id": file_id,
                "original_name": entry["original_name"],
                "reason": "already renamed and in the target folder",
            })
            continue
        source = entry.get("source_folder_ids")
        if current.get("name") != entry["original_name"] or (
                source is not None and set(current_parents) != set(source)):
            # The yes was for a file with this name in this folder.
            result["refused"].append(
                f"{entry['original_name']!r}: it was moved or renamed on "
                f"{drive.place} since it was scanned — scan again and approve what "
                "it is now"
            )
            continue
        if target_id is not None:
            collider = _check_collision(
                drive, target_id, entry["proposed_filename"], file_id
            )
            if collider is not None:
                result["refused"].append(
                    f"{entry['original_name']!r}: target name "
                    f"{entry['proposed_filename']!r} already exists in "
                    f"{entry['target_folder_path']} (file {collider}) — "
                    "rename it in the proposals file first"
                )
                continue
        result["steps"].append({
            "file_id": file_id,
            "original_name": current.get("name", entry["original_name"]),
            "original_parent_ids": current_parents,
            "proposed_filename": entry["proposed_filename"],
            "target_folder_path": entry["target_folder_path"],
            "target_folder_id": target_id,
            "proposal_hash": proposal_hash(
                file_id, entry["proposed_filename"],
                entry["target_folder_path"], entry["original_name"],
                source,
            ),
        })
    if result["refused"]:
        # A collision anywhere blocks the whole run: no partial writes.
        result["steps"] = []
    return result


def execute(proposals_doc: dict, approvals_doc: dict, drive: DriveWriter,
            log_path: str, *, execute: bool = False,
            write_token: WriteToken | None = None,
            root_folder_id: str = "root", on_progress=None) -> dict:
    """Perform the approved plan. Refuses unless the gates all hold.

    Requires ``execute=True`` AND a fresh ``write_token`` minted by
    ``mint_write_token()``. Returns a report with executed,
    skipped, verification, and the log path. Raises GateRefused /
    WriteScopeError before or during the run; executed files stay
    logged either way, and an error raised mid-run carries the report
    so far as ``exc.report``.

    ``on_progress(done, total, name)`` is called before each file and
    once at the end.
    """
    if not execute:
        raise GateRefused(
            "Execution refused: pass execute=True with --execute on the "
            "command line. Dry-run is the default; nothing was written."
        )
    token = _require_write_token(write_token)
    planned = plan(proposals_doc, approvals_doc, drive, root_folder_id)
    if planned["refused"]:
        raise GateRefused(
            "Execution refused:\n- " + "\n- ".join(planned["refused"])
        )
    _require_covered(token, planned["steps"], "Execution")
    _require_own_log(log_path, drive)
    report: dict = {
        "executed": [],
        "skipped": planned["skipped"],
        "folders_created": [],
        "verification": [],
        "log_path": log_path,
    }
    try:
        _run_steps(planned["steps"], drive, log_path, root_folder_id,
                   report, on_progress)
    except (ExecutionError, DriveCliError) as exc:
        error = exc if isinstance(exc, ExecutionError) else ExecutionError(
            f"{drive.place[0].upper()}{drive.place[1:]} failed mid-run: "
            f"{exc}. Run stopped; "
            f"{len(report['executed'])} file(s) already executed are in "
            "the log."
        )
        error.report = report  # type: ignore[attr-defined]
        if error is exc:
            raise
        raise error from exc
    report["verification"] = verify_records(report["executed"], drive)
    for entry in report["verification"]:
        append_log_record(log_path, {
            "action": "verified",
            "verified_file_id": entry["file_id"],
            "ok": entry["ok"],
            "timestamp": _now(),
        })
    return report


def _require_own_log(log_path: str, drive: DriveWriter) -> None:
    """One log holds the changes of one place. An undo reads the log to
    know where to work, so two places in one log could not be undone."""
    if not os.path.exists(log_path):
        return
    if any(r.get("store") != drive.store
           for r in load_log(log_path) if "file_id" in r):
        raise GateRefused(
            "Execution refused: this log holds changes made somewhere else. "
            "Use another log file. Nothing was changed."
        )


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _run_steps(steps: list[dict], drive: DriveWriter, log_path: str,
               root_folder_id: str, report: dict, on_progress) -> None:
    """Perform planned steps one at a time, logging each as it lands."""

    def folder_created(folder: dict) -> None:
        # Folders are never deleted, but their creation is part of the
        # audit trail, so log it like a change.
        report["folders_created"].append(folder["folder_id"])
        append_log_record(log_path, {
            "action": "folder_created", **folder, "timestamp": _now(),
        })

    for index, step in enumerate(steps):
        if on_progress is not None:
            on_progress(index, len(steps), step["original_name"])
        try:
            record = _run_step(step, drive, root_folder_id, folder_created,
                               len(report["executed"]))
        except FileInUse:
            # Many programs let others read a file they have open but not
            # rename it, so the plan could not see this coming. The file is
            # untouched and says nothing about the others.
            report["skipped"].append({
                "file_id": step["file_id"],
                "original_name": step["original_name"],
                "reason": IN_USE_REASON,
            })
            continue
        append_log_record(log_path, record)
        report["executed"].append(record)
    if on_progress is not None:
        on_progress(len(steps), len(steps), None)


def _run_step(step: dict, drive: DriveWriter, root_folder_id: str,
              folder_created, already_done: int) -> dict:
    """Rename and move one file. Returns its log record."""
    file_id = step["file_id"]
    # Re-check fresh state right before the write: the file may have
    # moved or been renamed since the plan was built.
    try:
        current = drive.get_file(file_id)
    except DriveCliError as exc:
        if _in_use(exc):  # opened by another program since the plan
            raise FileInUse(str(exc)) from exc
        raise
    if (current.get("name") != step["original_name"]
            or set(current.get("parents", []))
            != set(step["original_parent_ids"])):
        raise GateRefused(
            f"{step['original_name']!r}: {drive.place} changed since "
            "the plan was built — re-run the scan and re-approve. "
            f"({already_done} file(s) already executed; "
            "see the execution log.)"
        )
    target_id = step["target_folder_id"]
    if target_id is None:
        target_id, _created, _ = resolve_folder(
            drive, step["target_folder_path"], root_folder_id,
            create=True, on_create=folder_created,
        )
    collider = _check_collision(
        drive, target_id, step["proposed_filename"], file_id
    )
    if collider is not None:
        raise GateRefused(
            f"{step['original_name']!r}: target name "
            f"{step['proposed_filename']!r} appeared in "
            f"{step['target_folder_path']} after planning "
            f"(file {collider}) — run aborted before this write."
        )
    applied = _update_and_confirm(
        drive, file_id, current_name=step["original_name"],
        current_parents=step["original_parent_ids"],
        name=step["proposed_filename"], parents=[target_id],
    )
    if not applied:
        raise ExecutionError(
            f"{step['original_name']!r}: files.update timed out and live "
            "Drive state does not match the plan — state unknown. Run "
            "stopped; no further files were touched. Verify this file by "
            "hand before re-running."
        )
    return {
        "file_id": file_id,
        "original_name": step["original_name"],
        "original_parent_ids": step["original_parent_ids"],
        "new_name": step["proposed_filename"],
        "new_parent_ids": [target_id],
        "proposal_hash": step["proposal_hash"],
        "timestamp": _now(),
        **({"store": drive.store} if drive.store else {}),
    }


def _update_and_confirm(drive: DriveWriter, file_id: str, *,
                        current_name: str, current_parents: list[str],
                        name: str, parents: list[str]) -> bool:
    """One rename+move call, sending only what differs.

    The update may apply server-side while the call hangs (seen live
    2026-11-13), so a timeout is settled by re-fetching the file. Returns
    False when it timed out and the change did not land.
    """
    add = [p for p in parents if p not in current_parents]
    remove = [p for p in current_parents if p not in parents]
    try:
        drive.update_file(
            file_id, name=name if name != current_name else None,
            add_parents=add or None, remove_parents=remove or None,
        )
    except DriveTimeoutError:
        try:
            live = drive.get_file(file_id)
        except (DriveCliError, ExecutionError):
            return False
        return (live.get("name") == name
                and set(live.get("parents", [])) == set(parents))
    return True


def verify_records(records: list[dict], drive: DriveWriter) -> list[dict]:
    """Re-fetch each executed file by ID; confirm name + parents.

    Returns one entry per record: ok flag plus expected vs actual.
    Never assumes success. A file that cannot be read is a failed entry
    with the reason, so one missing file does not hide the others.
    """
    out: list[dict] = []
    for record in _latest_per_file(records):
        try:
            current = drive.get_file(record["file_id"])
        except (DriveCliError, ExecutionError) as exc:
            out.append({
                "file_id": record["file_id"],
                "ok": False,
                "expected_name": record["new_name"],
                "actual_name": None,
                "expected_parents": sorted(record["new_parent_ids"]),
                "actual_parents": [],
                "error": (f"file not found on {drive.place}" if is_not_found(exc)
                          else f"could not be read: {exc}"),
            })
            continue
        actual_name = current.get("name")
        actual_parents = sorted(current.get("parents", []))
        expected_parents = sorted(record["new_parent_ids"])
        ok = (
            actual_name == record["new_name"]
            and actual_parents == expected_parents
        )
        out.append({
            "file_id": record["file_id"],
            "ok": ok,
            "expected_name": record["new_name"],
            "actual_name": actual_name,
            "expected_parents": expected_parents,
            "actual_parents": actual_parents,
        })
    return out


def verify_log(log_path: str, drive: DriveWriter) -> list[dict]:
    """Verify every change still in force in a log against live Drive."""
    return verify_records(active_records(load_log(log_path)), drive)


def rollback(log_path: str, drive: DriveWriter, *,
             execute: bool = False,
             write_token: WriteToken | None = None) -> dict:
    """Restore original names + parents from an execution log.

    Runs in reverse log order (last change undone first). Dry-run by
    default: returns the restore plan with zero write calls. With
    ``execute=True`` it performs the restores — and requires a fresh
    ``write_token`` minted by ``mint_write_token()``. Never deletes
    anything; a file missing from Drive is reported and skipped,
    not an error that aborts the rest. Each restore is logged, so
    running rollback twice restores nothing twice. A restore whose
    outcome is unknown, or a file that cannot be read, goes in
    ``failed`` and stays in force in the log.
    """
    records = active_records(load_log(log_path))
    report: dict = {
        "restored": [],
        "missing": [],
        "failed": [],
        "refused": [],
        "log_path": log_path,
    }
    if not execute:
        report["would_restore"] = [
            {
                "file_id": r["file_id"],
                "restore_name": r["original_name"],
                "restore_parent_ids": r["original_parent_ids"],
            }
            for r in reversed(records)
        ]
        return report

    def refused(reason: str) -> str:
        # Kept with the changes themselves: someone reading the log later
        # should see the undo that was turned down, not only the ones
        # that ran.
        append_log_record(log_path, {
            "action": "undo_refused", "reason": reason, "timestamp": _now()})
        return reason

    try:
        token = _require_write_token(write_token)
        _require_covered(token, records, "Undo")
    except GateRefused as exc:
        refused(str(exc))
        raise
    if not records:
        report["refused"].append(refused(
            "Nothing to undo: every change in this log was already undone."))
        return report
    for record in reversed(records):
        file_id = record["file_id"]

        def failed(reason: str) -> None:
            report["failed"].append({
                "file_id": file_id,
                "original_name": record["original_name"],
                "reason": reason,
            })

        try:
            current = drive.get_file(file_id)
        except (DriveCliError, ExecutionError) as exc:
            if is_not_found(exc):
                report["missing"].append({
                    "file_id": file_id,
                    "original_name": record["original_name"],
                    "reason": f"file not found on {drive.place} — cannot restore",
                })
            else:
                failed(f"could not be read: {exc}")
            continue
        name = record["original_name"]
        parents = record["original_parent_ids"]
        current_parents = list(current.get("parents", []))
        if current.get("name") not in (name, record["new_name"]):
            # The yes was for the name in the log.
            failed("it was renamed again after the run, so it was left as "
                   "it is")
            continue
        if (current.get("name") != name
                or set(current_parents) != set(parents)):
            try:
                done = _update_and_confirm(
                    drive, file_id, current_name=current.get("name"),
                    current_parents=current_parents,
                    name=name, parents=parents,
                )
            except LocalFileError as exc:
                # One file in the way says nothing about the others.
                failed(str(exc))
                continue
            if not done:
                failed("the restore timed out and did not land - check "
                       "this file by hand")
                continue
        append_log_record(log_path, {
            "action": "rolled_back",
            "restored_file_id": file_id,
            "restored_name": name,
            "timestamp": _now(),
        })
        report["restored"].append({
            "file_id": file_id,
            "restored_name": name,
            "restored_parent_ids": parents,
        })
    return report
