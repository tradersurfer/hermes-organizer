---
name: organizer-verify-rollback
description: Check executed changes against live Drive, and restore original names and folders.
---
# Organizer Verify & Rollback

Use `organizer_verify` after every execution, and `organizer_rollback` when the user wants a change undone.

- `organizer_verify` re-fetches every file in the execution log from Drive and confirms its name and parents match. Success is verified, never assumed. Report the per-file result, including any mismatch, plainly.
- If a file did not verify, stop and report it. Do not re-run the execution to "fix" it, and do not guess at the live state; re-fetch it first.
- `organizer_rollback` restores original names and parents from the execution log. It is a dry-run by default: show what would be restored first, then pass `execute: true` only after the user's yes.
- A rollback covers every change still in force in that log, not just the last run. Say how many files that is.
- Rollback never deletes anything. A file missing from Drive is in `missing`. A file that could not be restored is in `failed` and stays in the log; report both.
- Offer rollback for every real write, and do not move, rename, or delete anything else until the user answers.
