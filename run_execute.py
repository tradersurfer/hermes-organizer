#!/usr/bin/env python3
"""CLI: execute approved Hermes Organizer proposals (v0.5.0).

Default is DRY-RUN: prints exactly what would happen (rename X -> Y,
move A -> B, folders that would be created) with zero
writes. Pass --execute to perform it.

Usage:
  # 1. Scan (read-only) and emit a proposals file:
  python run_scan.py --drive --folder <folder_id> --limit 20 \\
      --report sample_reports/scan.json \\
      --proposals sample_reports/proposals.json

  #    or a folder on this computer: python run_scan.py --dir <folder> ...

  # 2. Approve: copy proposals to approvals and set approved to true
  #    on the entries you accept. Do not edit filenames or folders —
  #    the proposal hash catches that and the run is refused.
  cp sample_reports/proposals.json sample_reports/approvals.json

  # 3. Dry-run (default): shows the plan, writes nothing.
  python run_execute.py --proposals sample_reports/proposals.json \\
      --approvals sample_reports/approvals.json --log execution-log.jsonl

  # 4. Execute for real (needs --execute; refuses without it). A person
  #    confirms in the terminal, or passes --yes themselves.
  python run_execute.py --proposals sample_reports/proposals.json \\
      --approvals sample_reports/approvals.json --log execution-log.jsonl \\
      --execute

  # 5. Roll back from the execution log (dry-run unless --execute).
  python run_execute.py --rollback execution-log.jsonl [--execute] [--yes]

  # 6. Verify a past execution log against live Drive (read-only).
  python run_execute.py --verify execution-log.jsonl

Exit codes: 0 ok; 1 refused (gates, hash mismatch, collision,
verification mismatch) or error; 2 bad arguments / unreadable files.
A real run is also 1 when it is partial: an approved file was in use
by another program, so it was skipped (nothing changed for it) while
the other approved files were moved and verified.
Nothing is ever deleted. The scan path (run_scan.py) never writes.
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from hermes_organizer import execution, local_drive, workspace  # noqa: E402
from hermes_organizer.proposals import (  # noqa: E402
    load_approvals, load_proposals, root_for)


def _place_name(drive, folder_id) -> str:
    """A folder a person can open. Local IDs stay in the log file."""
    if isinstance(folder_id, (list, tuple)):
        return ", ".join(_place_name(drive, item) for item in folder_id)
    store = getattr(drive, "store", None)
    if store and isinstance(folder_id, str):
        try:
            return local_drive.folder_path(store["root"], folder_id)
        except Exception:  # noqa: BLE001 - printing must not hide the run
            return str(folder_id)
    return str(folder_id)


def _print_plan(planned: dict) -> None:
    if planned["refused"]:
        print("REFUSED — nothing would happen:")
        for problem in planned["refused"]:
            print(f"  - {problem}")
    for step in planned["steps"]:
        print(
            f"  rename+move: {step['original_name']!r} -> "
            f"{step['proposed_filename']!r} in {step['target_folder_path']}"
        )
    for folder in planned["new_folders"]:
        print(f"  create folder: {folder}")
    for item in planned["skipped"]:
        if item["reason"] == execution.IN_USE_REASON:
            print(f"  SKIPPED (file is in use): {item['original_name']} "
                  "— nothing changed for it")
            continue
        print(f"  skip: {item['original_name']!r} ({item['reason']})")
    if not planned["refused"] and not planned["steps"]:
        print("  (nothing to do — every file is skipped)")


def _print_verification(verification: list[dict], drive) -> int:
    bad = 0
    for entry in verification:
        status = "ok" if entry["ok"] else "MISMATCH"
        if not entry["ok"]:
            bad += 1
        print(
            f"  [{status}] {entry['expected_name']!r}: "
            f"{drive.place} now shows {entry['actual_name']!r} in "
            f"{_place_name(drive, entry['actual_parents'])}"
        )
    return bad


def _human_confirmed(args, what: str) -> bool:
    """A real write needs a person: --yes typed by them, or a yes at
    the terminal. A pipe or a script is not a person."""
    if args.yes:
        return True
    if not sys.stdin.isatty():
        return False
    print(f"This will {what}. Nothing is deleted.")
    try:
        answer = input("Type yes to continue: ")
    except EOFError:
        return False
    return answer.strip().lower() == "yes"


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Hermes Organizer v0.5.0 — execute approved proposals"
    )
    ap.add_argument("--proposals", default=None,
                    help="Proposals file from run_scan.py --proposals")
    ap.add_argument("--approvals", default=None,
                    help="Approvals file (copy of proposals with approved=true)")
    ap.add_argument("--dry-run", action="store_true",
                    help="Print the plan only (this is also the default)")
    ap.add_argument("--execute", action="store_true",
                    help="Perform the renames + moves for real")
    ap.add_argument("--yes", action="store_true",
                    help="Confirm a real run or undo. Type this yourself; "
                    "without it the command asks in the terminal")
    ap.add_argument("--rollback", default=None,
                    help="Execution log (JSONL) to restore from")
    ap.add_argument("--verify", default=None,
                    help="Execution log (JSONL) to check against the files now")
    ap.add_argument("--log", default=None,
                    help="Execution log path (default execution-log.jsonl, "
                    "or one per folder for files on this computer)")
    ap.add_argument("--root", default=None,
                    help="Drive folder ID to make the new folders in; 'root' "
                    "is the top of My Drive. Default: the folder that was "
                    "scanned, or My Drive for an older proposals file")
    args = ap.parse_args()

    if args.verify:
        try:
            drive = local_drive.writer_for(local_drive.store_of_log(
                execution.load_log(args.verify)))
            verification = execution.verify_log(args.verify, drive)
        except (OSError, ValueError, execution.ExecutionError) as exc:
            print(f"ERROR: cannot verify {args.verify}: {exc}", file=sys.stderr)
            return 2
        print(f"Verification of {args.verify}:")
        bad = _print_verification(verification, drive)
        print(f"{len(verification) - bad}/{len(verification)} verified ok.")
        return 1 if bad else 0

    if args.rollback:
        try:
            records = execution.load_log(args.rollback)
            drive = local_drive.writer_for(local_drive.store_of_log(records))
            if args.execute and not _human_confirmed(args, "undo these changes"):
                print("REFUSED: a real undo needs a person to confirm it. "
                      "Nothing was restored.", file=sys.stderr)
                return 1
            token = (execution.mint_write_token(execution.hashes_of(
                execution.active_records(records)))
                if args.execute else None)
            report = execution.rollback(
                args.rollback, drive, execute=args.execute,
                write_token=token,
            )
        except execution.ExecutionError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        except OSError as exc:
            print(f"ERROR: cannot read {args.rollback}: {exc}", file=sys.stderr)
            return 2
        if not args.execute:
            print("Dry-run — nothing was restored:")
            for item in report.get("would_restore", []):
                print(
                    f"  would restore: {item['file_id']} -> "
                    f"{item['restore_name']!r} in "
                    f"{_place_name(drive, item['restore_parent_ids'])}"
                )
            if not report.get("would_restore"):
                print("  (nothing to restore)")
            print("\nRe-run with --execute to put these files back.")
            return 0
        if report.get("refused"):
            for problem in report["refused"]:
                print(f"REFUSED: {problem}")
            return 1
        for item in report["restored"]:
            print(
                f"  restored: {item['file_id']} -> "
                f"{item['restored_name']!r}"
            )
        for item in report["missing"]:
            print(f"  missing: {item['file_id']} ({item['reason']})")
        for item in report["failed"]:
            print(f"  not restored: {item['original_name']!r} "
                  f"({item['reason']})")
        print(f"Rollback complete: {len(report['restored'])} restored, "
              f"{len(report['missing'])} missing, "
              f"{len(report['failed'])} not restored.")
        return 1 if report["failed"] else 0

    if not args.proposals or not args.approvals:
        ap.error("--proposals and --approvals are required "
                 "(or use --rollback / --verify)")
    try:
        proposals_doc = load_proposals(args.proposals)
        approvals_doc = load_approvals(args.approvals)
        drive = local_drive.writer_for(proposals_doc.get("store"))
    except (OSError, ValueError, execution.ExecutionError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    root = root_for(proposals_doc, args.root)
    log_path = args.log or (
        local_drive.log_name(drive.store["root"]) if drive.store
        else workspace.DEFAULT_LOG)
    if args.execute:
        if not _human_confirmed(args, "rename and move these files"):
            print("REFUSED: a real run needs a person to confirm it. "
                  "Nothing was renamed or moved.", file=sys.stderr)
            return 1
        # The runtime gate: only --execute on the command line mints
        # the per-call write token rollback()/execute() require.
        token = execution.mint_write_token(execution.hashes_of(
            e for e in approvals_doc["proposals"]
            if e["approved"] and e.get("proposal_hash")))
        try:
            report = execution.execute(
                proposals_doc, approvals_doc, drive, log_path,
                execute=True, write_token=token,
                root_folder_id=root,
            )
        except execution.ExecutionError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        for record in report["executed"]:
            print(
                f"  executed: {record['original_name']!r} -> "
                f"{record['new_name']!r} in "
                f"{_place_name(drive, record['new_parent_ids'])}"
            )
        for folder_id in report["folders_created"]:
            print(f"  created folder: {_place_name(drive, folder_id)}")
        for item in report["skipped"]:
            if item["reason"] == execution.IN_USE_REASON:
                print(f"  SKIPPED (file is in use): {item['original_name']} "
                      "— nothing changed for it")
                continue
            print(f"  skip: {item['original_name']!r} ({item['reason']})")
        print(f"\nExecuted {len(report['executed'])} file(s). "
              f"Log: {log_path}")
        print(f"Verification (read again from {drive.place}):")
        bad = _print_verification(report["verification"], drive)
        if bad:
            print(f"WARNING: {bad} file(s) did not verify — see above. "
                  "The log still records what was attempted; use "
                  "--rollback to undo.")
            return 1
        print("All executed files verified ok.")
        in_use = [item["original_name"] for item in report["skipped"]
                  if item["reason"] == execution.IN_USE_REASON]
        if in_use:
            print(f"Partial: {len(in_use)} approved file(s) were in use by "
                  "another program and not moved: "
                  + ", ".join(repr(n) for n in in_use)
                  + ". Close whatever has them open, scan again and "
                  "approve them to move them.")
            return 1
        return 0

    planned = execution.plan(
        proposals_doc, approvals_doc, drive, root_folder_id=root
    )
    print("Dry-run — nothing was renamed, moved, or created:")
    _print_plan(planned)
    if planned["refused"]:
        return 1
    print("\nRe-run with --execute to perform this plan.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
