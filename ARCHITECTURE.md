# Hermes Organizer — Architecture

How the current code is put together, and what the approval model does and does not protect against. For what changed in each release, see [CHANGELOG.md](CHANGELOG.md). Earlier build notes are in [docs/HISTORY.md](docs/HISTORY.md).

## How it works today

```
                 hermes-plugin/tools.py  (7 handlers)
   Hermes agent ──►        │         ◄── run_mcp.py (MCP hosts)
   Desktop pane ──► dashboard/plugin_api.py ──►│
   run_scan.py / run_execute.py ───────────────┤
                                               ▼
   watcher ─► ocr ─► classifier ─► naming ─► proposals ─► execution ─► drive_channel
   (scan)                                    (approve)    (the only     (cli | hermes | demo)
                                                           writer)
```

| Module | Job |
|---|---|
| `watcher.py` | Scan loop, second-opinion rules, repeated scans |
| `ocr.py`, `prompts.py` | On-device OCR, vision providers, PDF first page |
| `taxonomy.py`, `classifier.py` | Keyword rules, locked 0.60 threshold |
| `naming.py` | Document date, topic, duplicate suffixes |
| `proposals.py` | Hashes, approvals, partial batches |
| `execution.py` | Plan, execute, verify, undo |
| `local_drive.py` | The same writes for a folder on this computer |
| `drive_channel.py` | How a Drive call travels, and what each failure means |
| `board.py` | Where each file stands, derived from the files on disk |
| `workspace.py` | The shared data folder, live progress, files already seen |
| `guards.py`, `credentials.py`, `errors.py` | Refuse secrets in arguments; read keys from the host; error types |

**The files are the state.** Proposals, approvals and execution logs are plain JSON in one data folder. The tools write them. The pane derives its view from them and holds no state of its own.

**Data folder:** `ORGANIZER_DATA_DIR`, else `<HERMES_HOME>/plugin-data/hermes-organizer/` inside Hermes, else the working directory. Tools and pane call the same function for it.

**Why there are two copies of the core.** Hermes installs only the `hermes-plugin/` folder, so the core has to be inside it. The source is `hermes_organizer/` at the root; `scripts/build_plugin_core.py` generates the plugin's copy, and a test fails when they differ. The installed copy is imported relatively. The plugin's folder must never go on `sys.path`: its `tools.py` would replace Hermes's own `tools` package.

**Drive channel.** Four verbs exist: get, list, update, create. Any other is refused before it reaches a channel. Failures are sorted by what they prove:

| What happened | Read | Write |
|---|---|---|
| Rate limit (429, or 403 with a rate-limit reason) | retry | retry: it was rejected before it ran |
| 5xx or dropped connection | retry | never resent: re-fetch the file and compare |
| 401, not signed in | stop, name the sign-in command | same |
| 404 | file is gone | file is gone |

**Vision allowance.** When the provider's daily allowance runs out mid-scan, the scan stops calling it and finishes on OCR. Every file that missed its second look is marked `vision_skipped: "daily-limit"`, and the tool result, command line and pane say how many. It does not pause: OCR results are still useful, the 0.60 threshold still holds, and a re-scan after the reset picks up the rest.

**Folders on this computer.** `local_drive.LocalWriter` stands where `DriveWriter` does, so planning, gates, checks and undo are the same code. A proposals file or log records its folder under `store`, and that alone picks the writer; one log never mixes places. A scan gives each file an ID and keeps an index of where it is, because a path stops naming a file once it moves. The contents are compared with the scan before every step. Each rename is written to the index before it happens, so a run that was cut off still finds the file. Moves stay inside the scanned folder, never go through a link, and never land on a taken name. The check for a taken name and the rename are two steps, so another program creating that exact name in between could still be overwritten on Linux and macOS; Windows refuses.

**Repeated scans poll.** Drive's `changes.watch` needs a public HTTPS address and channels that must be renewed. A poll with `only_new` costs one listing. Inside Hermes the bundled Automation Blueprint schedules it; outside, `run_scan.py --watch`. Either way it only proposes.

**The execution log** is append-only JSONL. Records with a `file_id` are changes. Records with an `action` are `folder_created`, `verified` or `rolled_back`. A `rolled_back` record cancels the newest change for that file, so undoing twice restores nothing twice, and verify checks only changes still in force.

## Approval trust model — what the hash does and does not protect

- **The approvals file is trusted input.** It is written only by the owner: by hand (copy the proposals file and flip `approved`), by `organizer_approve` after the owner's explicit yes in chat, or by the dashboard pane after the owner's clicks in the pane. The dashboard backend does not write approvals itself: it passes the owner's clicks to `organizer_approve`, which records which surface they came from.
- **Part of a scan is approved as its own batch.** Every proposal in a proposals file must be approved for it to run, so approving some files copies those entries, unchanged, into a smaller proposals file with its own approvals file.
- **An undo uses up the approval.** The pane does not offer an approval again once a run has used it, even after a rollback: the undo was the owner's last word. The core does not enforce this for a command typed by hand.
- **`proposal_hash` binds an approval to its exact proposal** (SHA-256 of file_id + proposed filename + target folder path, NUL-joined). A re-scan changes the proposals, the hashes change, and old approvals are refused as stale (hash mismatch). Review entries (no proposed filename) can never be approved. `match_approvals()` refuses the whole run unless every actionable proposal has an explicit `approved: true` entry with a matching hash.
- **The hash does NOT protect against someone who can write the approvals file.** `proposal_hash` is deterministic and public, so a writer can compute a matching hash for any proposal they invent. The protection against that is provenance, not cryptography: only the owner writes approvals, and every execution is logged (execution-log JSONL) with the proposal hash of each change, so any write is attributable to the approvals file that authorized it.
- **Write authorization is per-call, not a shared flag.** `execute()` / `rollback()` require a fresh single-use token minted by `mint_write_token()` at the approved moment (run_execute.py `--execute`, or the plugin handlers with `execute: true`). The token is spent on entry, so one token authorizes exactly one call and two concurrent calls can never share authorization.
- **A second confirmation channel the agent cannot answer (0.4.0).** The agent can call `organizer_approve` itself, so an approvals file alone never proved that the owner said yes. Since 0.4.0 the plugin registers a `pre_tool_call` hook: every `organizer_execute` and `organizer_rollback` call with `execute: true` from chat is escalated to Hermes's own human-approval gate, which shows every old name, new name and folder (for an undo, every change it will reverse). Hermes fails closed: no answer, a denial or a broken gate blocks the call. The prompt is built from the proposals the run acts on, never from names in the approvals file. The hook keeps a digest of what it showed for that call, and the run spends it and must match it, so files edited while the prompt is open, and calls that skipped the hook, change nothing. The rule key is new every time, so an "always" answer never covers a later run. A plan that cannot be read, would be refused, or is too long to show in full (25 files) is blocked with the reason. Hermes skips every approval when its user turns approvals off (`/yolo`, `approvals.mode: off`); a plugin cannot override that. The Desktop pane's own buttons are the owner's yes and do not pass through the hook. Inside Hermes, if the hook could not be registered, real runs from chat are refused and the pane is the only way to run.
- **If a deployment needs stronger non-repudiation still** (signed approvals), that is future work — the current design documents the boundary instead of pretending the hash covers it.
- **Listing completeness:** every Drive list call is paginated (nextPageToken loop) with pageSize at the API maximum (1000). The token is only returned when requested in `fields` (Drive partial responses omit it otherwise), so every call site asks for it explicitly — verified live 2026-11-21 with a two-page round-trip against the real CLI (pageSize 5, then the returned token, 5 new files, zero overlap). A listing that exceeds the page cap raises rather than silently truncating.
