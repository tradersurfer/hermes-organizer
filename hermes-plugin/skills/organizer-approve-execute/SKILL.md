---
name: organizer-approve-execute
description: Record the user's approval for exact files, preview the plan, then rename and move them.
---
# Organizer Approve & Execute

Use `organizer_approve` then `organizer_execute`. The gates are the point; never work around them. The user can do all of this in the Organizer page instead.

- Show the user the exact plan first: every file's old name -> proposed name (or that it keeps its name), and the destination folder. Quote the approval back with its exact items, scope, and destination.
- A spoken yes counts like a typed one, but only to an exact list. In a voice chat, say the old and new name of each file for up to five files; for more, ask the user to tick them on the Organizer page. If you are not sure what they said, ask again.
- Call `organizer_approve` ONLY after the user approved those exact items in this conversation. It records the approval; it never invents one. Never edit, copy, or backfill an approvals file to satisfy a gate.
- If the user approved only some files, pass `batch_proposals_path` too, and give the returned `proposals_path` to `organizer_execute`. A run needs every proposal in its file approved.
- A re-scan changes the proposals, the hashes change, and the old approval is refused as stale. Approval binds to ONE scan's proposals: never re-scan between approval and execution.
- `organizer_execute` is a dry-run by default. Read the dry-run plan and check it matches the approved plan exactly (same files, same names, same folder, zero refusals) before passing `execute: true`.
- Pass `execute: true` only after the user's explicit yes on that exact plan. A casual ack or reaction is never a yes.
- A call with `execute: true` (a run, or an undo with `organizer_rollback`) opens Hermes's own approval prompt, listing every old name, new name and folder. Only the user can answer it. Tell them it is coming. If they say no, nothing changed: do not retry by another route, and ask what they want instead.
- Never do any part of this with another tool: no renames, moves or deletes through a Drive connector or the terminal. They skip the approval prompt, and undo cannot reverse them.
- If any item is missing, changed, renamed, or outside the approved folder, stop that item and report it. Do not execute the rest on a guess.
- If a run stops partway, the error says how many files were already changed. Report that number, and do not re-run until the user has seen it.
- If the result has a `warning`, an approved file was open in another program and was not moved. The others were. Tell the user which file, and do not move it another way.
- On Drive, `inside` in the dry run says where the new folders go: the scanned folder, unless the user named another place. Pass `root_folder_id` only when they did.
- With `place: "computer"` these are real files on the user's own computer. Name the folder when you ask for their yes, and leave `log_path` out: each folder has its own log.
- Nothing is ever deleted. Every executed change is written to the execution log and verified live afterwards.
