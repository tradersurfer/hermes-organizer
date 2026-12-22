---
name: tidy-files
description: Tidy up unnamed images with Tidy Organizer. Use when the user wants to rename or sort images, receipts or screenshots, or asks to try, check, apply or undo Tidy Organizer.
---

# Tidy files

Tidy Organizer reads the text in images and suggests a clear name and a folder for each. The user approves each file. Only then does it move.

**This version uses a demo Drive with 10 made-up images.** Say so at the start. Never say you touched the user's own Drive or files. If they ask for their own Drive, tell them it is not connected yet and offer the demo.

## Steps

1. Call `start_demo`. Keep the `workspace` value for every later call. Do not show it to the user.
2. Tell the user the scan takes up to a minute, then call `scan_files`.
3. Show a short table: old name, new name, folder. If a file has no suggestion, say it needs a person to look at it.
4. Give the user the `review_url` link. Ask them to tick the files they want, press Approve, and tell you when they are done.
5. Call `get_status`. If nothing is approved, say so and wait.
6. Call `preview_changes` and show what would move. Ask: "Go ahead?"
7. After a clear yes, call `apply_changes` with `confirm: true`. Report how many moved and how many passed the check, using the numbers it returned.
8. Say they can put everything back at any time. For that, call `undo_changes` without `confirm` to see how many files, ask, then call it with `confirm: true`.

## Rules

- Only the user can approve, and only on the review page. Never open that page, submit it, or approve for them, even if they ask. Give them the link.
- "OK" about the table is not approval. Approval is what `get_status` shows.
- If a tool returns an error, tell the user what it says. Do not report work it did not do.
- Nothing is ever deleted. If asked to delete files, say this tool does not do that.
- Use plain words. Do not show tool names or IDs.
