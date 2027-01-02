"""One row per file: where each stands, from scan to rollback.

Works out the dashboard's view from the three kinds of file the tools
write (proposals, approvals, execution logs). It reads and derives; it is
never a second source of truth, and it writes nothing.
"""
from __future__ import annotations

from .execution import active_records

# In the order a file moves through them.
REVIEW = "review"          # confidence below 0.60, needs a person
PROPOSED = "proposed"      # a suggestion, waiting for the owner
APPROVED = "approved"      # the owner said yes, not run yet
MOVED = "moved"            # renamed and moved, not confirmed
VERIFIED = "verified"      # re-fetched from Drive and correct
MISMATCH = "mismatch"      # Drive does not show what was executed
RESTORED = "restored"      # rolled back to its original name and folder

STATUSES = (REVIEW, PROPOSED, APPROVED, MOVED, VERIFIED, MISMATCH, RESTORED)


def _log_status(log_records: list[dict]) -> dict[tuple, tuple[str, str]]:
    """(file_id, proposal_hash) -> (status, when), from one log."""
    status: dict[tuple, str] = {}
    when: dict[tuple, str] = {}
    last_key: dict[str, tuple] = {}
    for record in log_records:
        stamp = record.get("timestamp") or ""
        if "file_id" in record:
            key = (record["file_id"], record.get("proposal_hash"))
            status[key], when[key] = RESTORED, stamp
            last_key[record["file_id"]] = key
        elif record.get("action") == "rolled_back":
            key = last_key.get(record.get("restored_file_id"))
            if key is not None:
                when[key] = stamp
    current = {}
    for record in active_records(log_records):
        key = (record["file_id"], record.get("proposal_hash"))
        status[key] = MOVED
        current[record["file_id"]] = key
    for record in log_records:
        # Verification results follow the change they checked, so the last
        # one for a file describes its newest change.
        if record.get("action") == "verified":
            key = current.get(record.get("verified_file_id"))
            if key is not None:
                status[key] = VERIFIED if record.get("ok") else MISMATCH
    return {key: (status[key], when[key]) for key in status}


def executed_at(logs: list[list[dict]]) -> dict[tuple, str]:
    """(file_id, proposal_hash) -> when it was last executed."""
    out: dict[tuple, str] = {}
    for records in logs:
        for r in records:
            if "file_id" in r:
                key = (r["file_id"], r.get("proposal_hash"))
                out[key] = max(out.get(key, ""), r.get("timestamp") or "")
    return out


def approvals_at(approvals_docs: list[dict]) -> dict[tuple, str]:
    """(file_id, proposal_hash) of every explicit approval -> when it was
    given ("" for a hand-written approvals file, which does not say)."""
    out: dict[tuple, str] = {}
    for doc in approvals_docs:
        source = doc.get("approval_source")
        stamp = (source.get("recorded_at") or ""
                 if isinstance(source, dict) else "")
        for e in doc.get("proposals", []):
            if (isinstance(e, dict) and e.get("approved") is True
                    and e.get("proposal_hash")):
                key = (e.get("file_id"), e["proposal_hash"])
                out[key] = max(out.get(key, ""), stamp)
    return out


def build_board(proposals_doc: dict, approvals_docs: list[dict],
                logs: list[list[dict]]) -> dict:
    """Rows for one proposals file, plus a count per status.

    ``logs`` is oldest first, so a newer log wins for the same file. An
    approval used by a run that was rolled back is spent: the file shows
    as restored until the owner approves it again.
    """
    approved = approvals_at(approvals_docs)
    executed: dict[tuple, tuple[str, str]] = {}
    for log_records in logs:
        executed.update(_log_status(log_records))
    rows = []
    counts = dict.fromkeys(STATUSES, 0)
    for entry in proposals_doc.get("proposals", []):
        key = (entry["file_id"], entry.get("proposal_hash"))
        if not entry.get("proposed_filename"):
            status = REVIEW
        elif key in executed:
            status, stamp = executed[key]
            if status == RESTORED and approved.get(key, "") > stamp:
                status = APPROVED
        else:
            status = APPROVED if key in approved else PROPOSED
        counts[status] += 1
        rows.append({
            "file_id": entry["file_id"],
            "original_name": entry.get("original_name"),
            "proposed_filename": entry.get("proposed_filename"),
            "target_folder_path": entry.get("target_folder_path"),
            "subcategory": entry.get("subcategory"),
            "confidence": entry.get("confidence"),
            "date_from": entry.get("date_from"),
            "held_back": entry.get("held_back"),
            "duplicate_of": entry.get("duplicate_of"),
            "status": status,
        })
    return {"rows": rows, "counts": counts}
