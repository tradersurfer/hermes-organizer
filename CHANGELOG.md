# Changelog

## 0.5.0 (2026-12-30)

From a real test run on Hermes Cloud on 2026-12-29.

### What files are called and where they go

- **A picture that is only about crypto is no longer filed as a Crypto Transaction.** It takes a real one: a filled order, a transaction ID, "you sent 0.01 BTC", or two lines of a receipt such as a fee and a status. News, charts and memes go to human review, with the reason. The 0.60 threshold is unchanged.
- **A file with a clear name keeps it** and gets only a folder. Names from cameras, phones and apps (`IMG_0042`, `Screenshot 2026-11-11`, `image (3)`, random IDs), and names that only say the kind of document (`receipt.png`), still get a new one.
- **Files from a Google Drive folder stay inside it.** The new folders used to be made at the top of My Drive. The approval prompt and the preview say where they go. `root_folder_id` (or `--root`) still picks another place, and `root` is the top of My Drive. Proposals from an older version still go to My Drive.
- An approval no longer matches if the proposals now name another Drive folder.
- Fixed: "nda", "w2" and "deed" in a file name counted inside ordinary words, so "Monday" and "standard" pointed to Contract.

### What a scan tells you

- **A scan says what it did not look at.** Files of a type it does not read (AVIF, video, code) are counted and named. Before, they were dropped without a word.
- **A Drive scan says when its limit left files out.** It takes 10 unless told otherwise, and used to stop there silently.
- **A look-only scan cannot be approved.** The page shows why instead of tick boxes that lead to a refusal, and no longer calls the place Drive.
- **A Windows path on a hosted Hermes gets a real answer:** the folder is on another computer. It used to say "give a full path" to someone who just had.
- **The agent is told, in the skills and the tool itself,** to scan the folder the user named, not a look-alike or copies, and never to rename, move or delete with another tool.
- **When Drive is not signed in for the Organizer,** the agent now explains that Hermes's own Drive connector is a separate sign-in, gives the user the two ways on, and is told not to look for another key or token.
- **The agent is told to stay with the Organizer's tools:** not to read the plugin's code, Hermes's data folder or its sign-in files.
- The page says when the date in a new name is only when the file was saved, and when a file has the same contents as another.
- **The command line says what a scan left out**, the same way the plugin does: unread types, unreadable files, nested leftovers, hidden files, skipped links, and Drive or local limits.
- **The Organizer page shows `not_read` and `not_scanned`**, not only the tool JSON.
- **A case-only name clash gets `_2` at scan time**, using the same case-folded key the local executor uses, so one clash no longer freezes the whole run.
- **Month-year dates such as `October 2026` are read** from the document.

### Command line and first run

- A missing or bad folder prints one sentence and how to pass `--dir`, not a traceback.
- A CLI run moves only the approved files. Unapproved files are skipped.
- After execute and verify, local folders are printed as real paths, not `dir-...` ids.
- An undo preview is a dry-run: it does not say REFUSED, and it exits 0.
- A look-only CLI scan writes `look_only` in the proposals file and does not invite approval.
- Held-back reasons and duplicates show on the CLI.
- OCR text is not printed unless `--verbose` is set. Durable reports keep a short excerpt only.
- `--help` matches the current version, 0.5.0. An empty folder says what to try next. The cover no longer says LIVE PANE.
- **A file another program has open no longer stops the other approved files.** On Windows, a file held with a lock could not be read before the run, and the whole batch was refused with `Execution refused:`. Now that file is skipped and the preview and the run both say `SKIPPED (file is in use): <name> — nothing changed for it`. The other approved files move, are checked afterwards, and are written to the execution log, so undo still puts them back. A real run that skipped a file this way exits 1, to show it was partial. The same goes for a file that can be read but not renamed while it is open, which is how many Windows programs hold a file: it passed the preview and then stopped the run partway. The Organizer page and the agent name the files that were skipped. Other read errors still refuse the whole run, and a folder that may not be changed still stops it, as before.

### Drive sign-in and private folders

- Drive still needs the Organizer's own Hermes sign-in. The docs and the agent now say that this is one sign-in, done once with `hermes auth add hermes-organizer:google-drive`. A Drive connector already in Hermes is a different grant and cannot be reused.
- Scans and report image folders stay out of the plugin's install folder and its data folder. The skills say so.

### Tests

- GitHub Actions runs the suite on Python 3.11, 3.12 and 3.13 on Linux, and on Python 3.12 on Windows.
- Two tests that failed on Windows now behave there: the data-folder link test skips when Windows will not create a link without extra rights, and the redirect test checks that the redirect target never receives the key, even if Windows drops the connection before the refusal arrives.

### Public repository

- Removed internal agent handoff and planning notes from the public tree.
- Added CONTRIBUTING.md and SECURITY.md.
- `.gitignore` now keeps handoff and review briefs, and local secret files, out of the repository.

## 0.4.2

Security fixes. Nothing changes in how files are read, named, or approved.

- A record of a folder on this computer can no longer point a move at a file outside that folder. Paths that leave the folder, absolute paths, and links that lead out are refused on every look-up, rename, and undo.
- A real run or undo from the MCP server or the command line now needs a person to confirm it. The MCP host asks; if it cannot, the run is refused. The command line asks in the terminal, or takes `--yes` when you type that yourself. Dry-run is still the default. There is no tool an agent can call to answer for you.
- Drive folder IDs are checked before they go into a search, including the folder a run starts from.
- A local rename no longer replaces a file that appears at the destination at the last moment.

## 0.4.1

A small release: the one thing Teknium asked for when he approved 0.4.0, and what we found while checking it. Nothing changes in how files are read, approved, moved or undone.

- **`VISION_API_KEY` is no longer read.** It was an undocumented stand-in for the Gemini key, and Teknium asked for it to go when he approved NousResearch/hermes-agent#174458. If you used it, save the same key as `GEMINI_API_KEY`. Until you do, scans run on OCR alone and the scan tells you to set `GEMINI_API_KEY`.
- A new test fails if the code ever reads a key that `plugin.yaml` does not list.
- **Fixed: `run_scan.py` stopped with an error on its default settings.** Since 0.4.0 vision is off until you turn it on, but the command line still tried to start it. A plain scan now runs on OCR alone and says so. A vision setting that cannot be used no longer stops a scan either. The plugin inside Hermes never had this problem.
- **The docs now name every environment variable the plugin looks at.** `GEMINI_MODEL` and `CLOUDFLARE_MODEL` pick the model on the command line and were missing from the plugin README. It also said the plugin reads no environment variable inside Hermes. No setting comes from one, but it does look at `HERMES_HOME` and the names of Windows's system folders, to know which folders to leave alone. A new test fails if one is ever left out.
- The cover image shows the current version.

## 0.4.0

Teknium's review of NousResearch/hermes-agent#174458, and what we found while fixing it.

### Only you can say yes

- **Every real run and every undo from chat opens Hermes's own approval prompt**, with each old name, new name and folder. Before, an agent could record an approval itself and then run it.
- The prompt is read from the plan that will run, not from the approvals file, so it cannot say one thing while the run does another.
- One yes covers one run. If the files behind it change while the prompt is open, the run is refused. "Always allow" does not carry over to a later run.
- No file is ever hidden behind "and 12 more". A run of more than 25 files goes in smaller batches, or on the Organizer page.
- A file renamed since the scan is refused, and an undo leaves alone a file you renamed after the run.
- If you turn Hermes's approvals off completely (`/yolo`, or `approvals.mode: off`), Hermes does not ask for any tool, this one included.

### Safer by default

- The tools write only inside the plugin's data folder. Paths outside it, `..`, and links that lead out are refused.
- Google Drive works only through Hermes's sign-in. The `hatch_gws_cli` route is gone.
- A vision key is only ever sent to its own provider. Redirects are refused.
- Nothing is loaded from outside the package. The `/opt/muse` helper is gone.
- **Vision is off until you turn it on** in the plugin's settings. A key you set up for something else no longer starts it.
- Settings are read for the profile that is running. Inside Hermes the plugin reads none from environment variables.
- Working copies from a Drive scan are removed once they are read.

### Text reading

- `rapidocr` 3.10.1 replaces `rapidocr-onnxruntime`, which does not support Python 3.13 or later. The models come with the package and are checked against fixed SHA-256 values before they load.
- It keeps the spaces between words in fonts where the old one dropped them.

### If you are updating

- Using Cloudflare or Gemini? Set `vision_provider` in the plugin's settings. It is `off` now.
- `ORGANIZER_DATA_DIR` and `ORGANIZER_DRIVE_CHANNEL` do nothing inside Hermes any more.
- Fixed: updating the plugin while Hermes was running left the Organizer page with "The Organizer's backend is off" until a gateway restart. The page now loads the updated engine itself.

## 0.3.1

- **The Organizer is a page in the left menu**, not a pane docked beside your chats. The pane could not be closed. The page opens when you click it, and a right-click opens it beside a chat.
- **Plain words are enough, typed or spoken.** "Clean up my downloads" works; Downloads, Desktop, Documents and Pictures can be named without a path. In a voice chat the agent keeps it short and points to the page for the full list.
- A scan you asked for in chat ends with a note and a button to the page.
- A folder that does not exist, often a misheard one, gets a useful answer.
- Fixed: no text was read from palette PNGs, a common format for screenshots and web images. See-through images and sideways photos are handled too.
- Fixed: a file saved in the evening could get the next day's date.

## 0.3.0

### New

- **Files on your own computer can be renamed and moved**, not just scanned. Same steps as Google Drive: approve, preview, confirm, check, undo. Click **Scan my Downloads folder** in the pane, or give Hermes any other folder. Files stay inside the folder you scanned, a taken name is never overwritten, and a file that changed after the scan is left alone. No Google account needed.
- **Try the demo** from the pane, with one click. Before, it took a terminal command, two lines in `.env` and a restart. Demo files and real ones are kept in separate folders, and a demo approval cannot run on a real Drive.
- **An approval covers the whole operation**, including the file's name and folder right now. If the file is moved or renamed in Drive after your yes, that yes no longer counts.
- **A write token names the changes it is good for.** A run or undo holding anything else is refused before its first write.
- **Refused undos are logged**, next to the changes that ran.

The last three come from BrandonDucar's review of NousResearch/hermes-agent#174459.

### Fixed

- The install line in the README failed in Hermes Desktop's installer, which reads `owner/repo/folder`, not `owner/repo#folder`. The new one works in both.
- The command-line undo did not say when a file could not be put back.
- The demo no longer waits a second between calls to its pretend Drive.
- Demo images use Arial on Windows and macOS, which on-device OCR reads better than the fallback font.
- The README names the one file read outside Hermes, and describes Google's `drive.file` permission correctly.

## 0.2.0

**v0.1.2 did not work when installed.** Hermes installs only the plugin's folder, and the core lived outside it, so every tool answered "core package not found". Hermes's validator did not catch it. This version ships the core inside the plugin.

### New

- **Google Drive through Hermes's own sign-in** (`hermes auth add hermes-organizer:google-drive`). Hermes keeps the token; the plugin never sees it. The local command-line channel still works.
- **Rebuilt Desktop pane.** What needs you, what is approved, what is done and what needs a look, with live progress while a scan or run is going. Checked in the real Desktop app.
- **Approve part of a scan.** Tick the files you want; they run as their own batch. Before, approving 3 of 10 made the run refuse.
- **MCP server** (`run_mcp.py`) with the same seven tools and gates.
- **Scheduled scans** for new files only: an Automation Blueprint in Hermes, `--watch` on the command line. They propose and never move anything.
- **Demo Drive**: try the whole loop with no Google account.
- Scanned PDFs in local folders get a vision look at their first page.

### Fixed

- The pane could not approve anything until an approvals file already existed, and jumped back to the newest scan every 5 seconds.
- The pane's live socket was refused by the real gateway.
- A long run blocked the whole gateway while it worked.
- The three skills and the `vision_provider` setting were never registered with Hermes.
- A file name containing slashes or `..` could write its working copy outside the download folder.
- A scan where no file could be read reported success with 0 files.
- Undoing twice wrote to Drive twice. An undo that timed out was not checked. A file Drive could not read was reported as missing.
- Two files headed for the same name were caught only after the first had moved.
- One missing file stopped verification of all the others.
- The preview left out most of the folders it would create.
- Folder names like "Authors" were refused as credentials. Keys inside lists and text now are refused.
- "DOB 01/15/1990 Issued 03/02/2026" skipped both dates. Labels in other languages, after the date, or garbled by OCR are now recognized.
- `taxonomy_rules.json` was missing keywords in 11 of 15 categories. It is now generated.
- The test suite failed on a fresh clone.

### Changed

- When the vision provider's daily allowance runs out mid-scan, the scan stops calling it, finishes on OCR, and says how many files missed their second look.
- Needs Hermes 0.22.3 or newer, for the Google sign-in.
- The demo scripts start from any Python 3 and find the packages Hermes installed.
- Vision keys are read through Hermes's secret scope.
- Tools send the agent a short excerpt of the text read from each image. The report file keeps all of it.
- An undo uses up the approval: the pane asks again before moving that file.

The 0.60 threshold, the scoring, the category rules and the approval gates are unchanged.

## 0.1.2

- A single-use write token per call replaces the shared write flag.
- Approve-all removed.
- Every Drive listing follows all pages.
- Vision keys became optional.

## 0.1.1

- Desktop pane. Proposed names avoid names already in the destination folder.

## 0.1.0

- First public release.

Earlier build notes: [docs/HISTORY.md](docs/HISTORY.md).
