"""Proposals + approvals files for Hermes Organizer v0.7.0.

The scan produces OrganizerResult entries (metadata.file_id,
original_name, proposed_filename, target_folder_path, confidence,
subcategory). This module turns them into a proposals file the user
can approve, and reads back the approvals file they edited.

Flow:
  1. run_scan.py --proposals proposals.json writes one entry per
     scanned file, each with ``proposal_hash`` (SHA-256 of the whole
     operation: the file, its name and folder now, its new name and
     folder) and ``approved: false``.
  2. The user copies proposals.json to approvals.json and flips
     ``approved`` to true on the entries they accept. They must not
     edit the proposed filename or folder — the hash catches that.
  3. run_execute.py loads both files. An entry executes only when
     the approvals entry matches the proposals entry by file_id, has
     ``approved: true``, and its ``proposal_hash`` equals the hash
     recomputed from the proposals entry. A re-scan changes the
     proposal (new filename/folder/date), the hash changes, and the
     old approval is refused as stale — never silently executed.

Files the scan could not classify (confidence < 0.60) have
``proposed_filename: null`` and ``proposal_hash: null``; they can
never be approved and the executor reports them as skipped.
"""
from __future__ import annotations

import copy
import hashlib
import json
from datetime import datetime, timezone

from .workspace import write_json

PROPOSALS_VERSION = 1


def proposal_hash(file_id: str, proposed_filename: str | None,
                  target_folder_path: str | None,
                  original_name: str | None = None,
                  source_folder_ids=None) -> str | None:
    """Hash binding one approval to one whole operation: which file, what
    it is called and where it is now, and what it becomes and where it goes.

    None when there is no proposal to bind (human-review entries).
    The separator (NUL) cannot appear in a Drive file ID, filename,
    or folder path, so the hash is unambiguous. Without a recorded source
    folder (a local file, or a scan from before 0.3.0) the hash covers
    the file, its new name and its new folder.
    """
    if not proposed_filename:
        return None
    parts = [file_id, proposed_filename, target_folder_path or ""]
    if source_folder_ids is not None:
        parts += [original_name or "", *sorted(source_folder_ids)]
    material = "\0".join(parts)
    return hashlib.sha256(material.encode("utf-8", "surrogatepass")).hexdigest()


def build_proposals(results, source: str = "", store: dict | None = None,
                    look_only: str | None = None,
                    drive_root: str | None = None,
                    not_read: list | None = None,
                    not_scanned: int | None = None) -> dict:
    """One entry per scan result, approvals defaulting to false.

    ``store`` names the folder on this computer the files are in; without
    it they are on Google Drive. ``look_only`` is the reason files here can
    be scanned but never moved; nothing in such a scan can be approved.
    ``drive_root`` is the Drive folder that was scanned: the new folders go
    inside it. Without it (a sweep, or a file from before this was
    recorded) they go in My Drive."""
    entries = []
    for r in results:
        proposed = r.proposed_filename
        entries.append({
            "file_id": r.metadata.file_id,
            "original_name": r.metadata.original_name,
            "proposed_filename": proposed,
            "target_folder_path": r.target_folder_path,
            "source_folder_ids": r.metadata.source_folder_ids,
            "subcategory": r.visual_classification.subcategory,
            "confidence": r.visual_classification.confidence,
            "proposal_hash": proposal_hash(
                r.metadata.file_id, proposed, r.target_folder_path,
                r.metadata.original_name, r.metadata.source_folder_ids,
            ),
            "date_from": r.date_from,
            "held_back": r.visual_classification.held_back,
            "duplicate_of": r.duplicate_of,
            "approved": False,
        })
    return {
        "version": PROPOSALS_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": source,
        **({"store": store} if store else {}),
        **({"look_only": look_only} if look_only else {}),
        **({"drive_root": drive_root} if drive_root else {}),
        **({"not_read": list(not_read)} if not_read else {}),
        **({"not_scanned": not_scanned} if not_scanned else {}),
        "proposals": entries,
    }


def write_proposals(results, path: str, source: str = "",
                    store: dict | None = None,
                    look_only: str | None = None,
                    drive_root: str | None = None,
                    not_read: list | None = None,
                    not_scanned: int | None = None) -> dict:
    """Write the proposals file for a scan. Returns the document."""
    doc = build_proposals(results, source=source, store=store,
                          look_only=look_only, drive_root=drive_root,
                          not_read=not_read, not_scanned=not_scanned)
    write_json(path, doc)
    return doc


def root_for(doc: dict, named: str | None = None) -> str:
    """The Drive folder a run's target paths start from: the one named for
    this run, else the folder that was scanned, else My Drive."""
    return named or doc.get("drive_root") or "root"


def approvable_ids(doc: dict, file_ids) -> set[str]:
    """Check that every ID names a proposal that can be approved.

    Raises ValueError for an unknown ID or a human-review entry: an
    approval is for an exact proposal, never a guess at one.
    """
    if doc.get("look_only"):
        raise ValueError(
            "Files in this scan can be looked at but not moved: "
            f"{doc['look_only']}. To move files, scan the folder they "
            "really live in")
    by_id = {e["file_id"]: e for e in doc["proposals"]}
    wanted = set(file_ids)
    if not wanted:
        raise ValueError(
            "Nothing to approve: pass the exact file IDs the user approved."
        )
    for file_id in sorted(wanted):
        entry = by_id.get(file_id)
        if entry is None:
            raise ValueError(
                f"approval for unknown file ID {file_id!r}: it is not in "
                "the proposals file"
            )
        if entry.get("proposed_filename") is None:
            raise ValueError(
                f"{entry.get('original_name', file_id)!r} has no proposal "
                "(human review) and can never be approved"
            )
    return wanted


def subset_proposals(doc: dict, file_ids) -> dict:
    """A proposals document holding only these files, unchanged.

    A run needs every proposal in its file approved, so approving part of
    a scan means running a smaller file. The entries (and so their
    hashes) are copied as they are.
    """
    wanted = approvable_ids(doc, file_ids)
    out = {k: v for k, v in doc.items() if k != "proposals"}
    out["proposals"] = [copy.deepcopy(e) for e in doc["proposals"]
                        if e["file_id"] in wanted]
    return out


def build_approvals(doc: dict, file_ids, *, recorded_by: str,
                    note: str = "", proposals_file: str = "") -> dict:
    """An approvals document for exactly these files, with provenance.

    Call this only with IDs the owner approved. Every other entry stays
    ``approved: false``.
    """
    wanted = approvable_ids(doc, file_ids)
    out = copy.deepcopy(doc)
    items = []
    for entry in out["proposals"]:
        entry["approved"] = entry["file_id"] in wanted
        if entry["approved"]:
            items.append(f"{entry['original_name']} -> "
                         f"{entry['target_folder_path']}"
                         f"{entry['proposed_filename']}")
    out["approval_source"] = {
        "recorded_by": recorded_by,
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "note": note,
        "proposals_file": proposals_file,
        "items": items,
    }
    return out


def load_proposals(path: str) -> dict:
    """Load and structurally validate a proposals file."""
    with open(path, "r", encoding="utf-8") as fh:
        doc = json.load(fh)
    if not isinstance(doc, dict) or doc.get("version") != PROPOSALS_VERSION:
        raise ValueError(
            f"{path}: not a v{PROPOSALS_VERSION} proposals file "
            "(missing or wrong 'version')"
        )
    entries = doc.get("proposals")
    if not isinstance(entries, list):
        raise ValueError(f"{path}: 'proposals' must be a list")
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict) or not entry.get("file_id"):
            raise ValueError(f"{path}: every proposal needs a file_id")
        if entry["file_id"] in seen:
            raise ValueError(
                f"{path}: duplicate file_id {entry['file_id']!r}"
            )
        seen.add(entry["file_id"])
    return doc


def load_approvals(path: str) -> dict:
    """Load and structurally validate an approvals file.

    Same schema as a proposals file: the user copies the proposals
    file and flips ``approved`` to true. An entry without a boolean
    ``approved`` field is invalid — silence is not approval.
    """
    doc = load_proposals(path)
    for entry in doc["proposals"]:
        if not isinstance(entry.get("approved"), bool):
            raise ValueError(
                f"{path}: entry {entry.get('file_id')!r} has no boolean "
                "'approved' field — silence is not approval"
            )
    return doc


def match_approvals(proposals_doc: dict, approvals_doc: dict
                    ) -> tuple[list[dict], list[str]]:
    """Match approvals against proposals.

    Returns (approved_entries, problems). ``approved_entries`` are the
    proposals entries the user approved with a matching hash, in
    proposals order. ``problems`` are human-readable reasons the run
    must be refused (unknown file, hash mismatch, not approved).
    Review entries (no proposal) are never in approved_entries and
    never in problems — the caller reports them as skipped.
    """
    proposals = {e["file_id"]: e for e in proposals_doc["proposals"]}
    approvals = {e["file_id"]: e for e in approvals_doc["proposals"]}
    problems: list[str] = []
    approved: list[dict] = []
    if proposals_doc.get("drive_root") != approvals_doc.get("drive_root"):
        # The paths would mean other folders than the ones approved.
        return [], ["the approval was given for a different Drive folder "
                    "than these proposals name; stale approval refused"]
    for file_id, entry in approvals.items():
        if file_id not in proposals:
            problems.append(
                f"{entry.get('original_name', file_id)!r}: approval for "
                "a file that is not in the proposals file — stale approval"
            )
    for file_id, entry in proposals.items():
        if entry.get("proposed_filename") is None:
            continue  # human review — nothing to approve, reported as skipped
        decision = approvals.get(file_id)
        if decision is None or not decision.get("approved"):
            # Unapproved files are skipped, not a reason to refuse the
            # ones the person did approve. A run with none approved is
            # refused below.
            continue
        expected = proposal_hash(
            file_id, entry["proposed_filename"], entry["target_folder_path"],
            entry.get("original_name"), entry.get("source_folder_ids"),
        )
        if decision.get("proposal_hash") != expected:
            problems.append(
                f"{entry['original_name']!r}: proposal_hash mismatch — "
                "the proposal changed since approval (re-scan?); "
                "stale approval refused"
            )
            continue
        approved.append(entry)
    if not approved and not problems:
        problems.append("nothing approved")
    return approved, problems
