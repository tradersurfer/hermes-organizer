---
name: organizer-scan
description: Scan a folder with the Hermes Organizer and propose clean names and folders. Read-only.
---
# Organizer Scan

Use `organizer_scan` to read and classify a folder. It proposes; it never renames, moves, or deletes.

- Scan a Google Drive folder with `drive_folder_id`, or a folder on this computer with `folder` (its full path). Both can be organized. If the result has `look_only`, files there can be scanned but not moved; tell the user why.
- In a folder on this computer, files move only inside that folder. For a big one, pass `limit` to take the newest files; `not_scanned` says how many are left.
- Leave `report_path` and `proposals_path` out. The scan saves both where the Organizer pane shows them and returns the paths. Use `organizer_propose` only to rebuild a proposals file from an older scan report.
- Vision is a second opinion only: `vision: "auto"` (default) uses it on review and thin-text files, `"off"` is OCR-only, `"always"` uses it on every file. With no provider credentials the scan runs OCR-only and says so. That is normal, not an error.
- If the result has a `warning`, tell the user. It means some files did not get their second look, for example because the provider's free daily allowance ran out.
- Files below 0.60 confidence go to human review with no proposed filename. Do not guess a name for them; show them to the user.
- For a repeated or scheduled scan, pass `only_new: true`.
- Never lower the threshold, never weaken keywords to chase a bad scan, and never present a proposal as a result. A proposal is a suggestion until the user approves it.
