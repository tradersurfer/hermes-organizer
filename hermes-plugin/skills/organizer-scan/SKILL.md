---
name: organizer-scan
description: Scan a folder with the Hermes Organizer and propose clean names and folders. Read-only.
---
# Organizer Scan

Use `organizer_scan` to read and classify a folder. It proposes; it never renames, moves, or deletes.

- **Scan the folder the user named, or stop and ask.** "This computer" is the one Hermes runs on. A hosted Hermes (Hermes Cloud) cannot open a folder on the user's laptop. If you cannot reach the folder, say so and ask what they want. A folder elsewhere with the same name is not proof that it is the same folder: ask before you use it.
- **Never scan copies in place of the real files.** Do not download or copy files to scan them here: the names would be for the copies, and the copies cannot be moved. If the user asks for that anyway, say in your answer that you scanned copies and where they are.
- **Never rename, move or delete the user's files with another tool** (a Drive connector, the terminal), and never offer to. Only `organizer_execute` shows them every change first and can be undone. If the Organizer cannot do it, say so and stop. That includes duplicates: name them, and leave deleting to the user.
- **These tools are all you need.** Do not read the plugin's code, list Hermes's own data folder, open its sign-in files, scan the Organizer's install folder or its data folder, or look for another way in when a tool refuses. What a tool returned is the whole answer: tell the user what it said, and ask.
- **Drive has one Organizer sign-in.** A Drive connector that already works in Hermes is a different grant and cannot be reused. The Organizer's own sign-in is `hermes auth add hermes-organizer:google-drive`, once. After that, Drive scans use that grant. If a scan says Drive is not signed in, say so with the choices in `what_now`, and stop.

- Scan a Google Drive folder with `drive_folder_id`, or a folder on this computer with `folder` (its full path). Both can be organized. If the result has `look_only`, files there can be scanned but not moved; tell the user why.
- Files move only inside the folder that was scanned, on this computer and on Drive. For a big one, pass `limit` to take the newest files. A Drive scan takes 10 unless you pass `limit`. `not_scanned` says how many are left.
- Say what was not looked at: `not_read` names files of a type the Organizer does not read, and `files_not_read` counts them. Do not work out names for them yourself.
- A file whose name is already clear keeps it, and only a folder is proposed: `proposed_filename` is then the same as the original name. Say "keeps its name", and do not suggest a different one.
- `held_back` says why a file went to review although its words matched well. A picture that is only about crypto goes there: Crypto Transaction is for real transactions. Pass the reason on.
- `date_from: "file"` means the date in the new name, or the year in the folder, is when the file was saved, not a date read in it. Say so if the user is choosing by date.
- Leave `report_path` and `proposals_path` out. The scan saves both where the Organizer page shows them and returns the paths. Use `organizer_propose` only to rebuild a proposals file from an older scan report.
- The user can just say it, typed or by voice: "clean up my downloads", "organize my screenshots", "sort this Drive folder". Never ask them for a command. Pass `Downloads`, `Desktop`, `Documents` or `Pictures` as `folder`.
- Speech gets misheard: "dry folder" is usually "Drive folder". If a folder does not exist, ask which one they mean in one short question.
- In a voice chat, keep it short: how many files, two or three of the new names, and that the full list is on the Organizer page in the left menu. Do not read out every name, path or file ID.
- Vision is a second opinion only: `vision: "auto"` (default) uses it on review and thin-text files, `"off"` is OCR-only, `"always"` uses it on every file. With no provider credentials the scan runs OCR-only and says so. That is normal, not an error.
- If the result has a `warning`, tell the user. It means some files did not get their second look, for example because the provider's free daily allowance ran out.
- Files below 0.60 confidence go to human review with no proposed filename. Do not guess a name for them; show them to the user.
- For a repeated or scheduled scan, pass `only_new: true`.
- Never lower the threshold, never weaken keywords to chase a bad scan, and never present a proposal as a result. A proposal is a suggestion until the user approves it.
