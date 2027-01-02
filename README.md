# Hermes Organizer

![Hermes Organizer, a community plugin for Hermes Agent](docs/images/cover.png)

**Project website:** [Hermes Organizer](https://hermes-organizer-site.vercel.app) · [Source repository](https://github.com/tradersurfer/hermes-organizer)

Finds the unnamed images piling up in your Downloads folder or Google Drive (`IMG_0042.jpg`, `attachment (9).jpg`, `Screenshot_2026-…`), works out what each one is, and proposes a clean name and folder. You approve the ones you want. It renames and moves exactly those, checks the result, and can put everything back.

It runs as a [Hermes](https://github.com/NousResearch/hermes-agent) plugin with a live Desktop page, as an MCP server, or from the command line.

![The Organizer page in Hermes Desktop, previewing three changes](docs/images/pane-preview.png)

## What it will never do

- **Move anything you did not approve.** Approval is per file. There is no approve-all.
- **Delete anything.** There is no delete call in the code, on any path.
- **Guess.** Below 60% confidence a file gets no proposed name and goes to your review list.
- **Lose track.** Every change is logged before the next one starts, then checked against the real files. Undo works from that log.

## How a file moves

```
scan  →  propose  →  you approve  →  preview  →  you confirm  →  rename + move  →  check  →  (undo)
```

1. **Read.** On-device OCR reads the text. If that is not enough, an optional vision model describes the picture. Vision only ever adds a second opinion.
2. **Classify.** Keywords decide, not a language model: weighted keyword hits in the text and the filename are added up per category, and the highest total wins.
3. **Propose.** `2026-10-12_Receipt_CORNER_MARKET.png` in `/Finance/Receipts/2026/`. Names already taken in the destination get `_2`, `_3`.
4. **Approve.** Your yes is tied to one exact proposal. If a new scan changes the proposal, the old yes no longer counts.
5. **Run.** Each file's state is re-checked right before its change, and the run stops if anything moved in the meantime.

## Install as a Hermes plugin

```bash
hermes plugins install tradersurfer/hermes-organizer/hermes-plugin
hermes plugins enable hermes-organizer
hermes gateway restart
```

Then turn on the page: Hermes Desktop → **Capabilities → Plugins → Hermes Organizer** (Hermes Market → Plugins in the redesigned interface). **Organizer** appears in the left menu. It opens when you click it; right-click it to open it beside a chat.

You can also just ask, typed or by voice: "clean up my downloads". There are no commands to learn.

> **Two switches, both off by default.** `plugins enable` turns on the tools and the page's backend. The Desktop toggle turns on the page. With only one on, the page is missing or says its backend is off.

**OCR only is a complete setup, and the default.** With no keys and no settings, everything works on the text it can read, and nothing is sent anywhere. Vision is off until you turn it on. Vision keys, Google sign-in and trying it without a Google account are covered in the [plugin README](hermes-plugin/README.md).

## Use it from Claude Code or another MCP host

```bash
claude mcp add hermes-organizer -- python /path/to/hermes-organizer/run_mcp.py
```

The same seven tools and the same gates. A real run or undo asks you through the host; if the host cannot ask, nothing moves. Folders on your computer work right away. Google Drive needs Hermes's own sign-in, so it works only inside Hermes; over MCP there is the demo Drive (`ORGANIZER_DRIVE_CHANNEL=demo`).

## Use it from the command line

Python 3.11 to 3.14 with pip.

```bash
python -m venv .venv && .venv/bin/pip install -r requirements.txt

# Scan a local folder, or a Drive folder by ID. Read-only.
.venv/bin/python run_scan.py --dir ~/Downloads --proposals proposals.json
# A missing folder prints how to pass --dir, not a traceback.
.venv/bin/python run_scan.py --folder <drive-folder-id> --limit 50 --proposals proposals.json

# Keep looking for new files every hour. Still read-only.
.venv/bin/python run_scan.py --folder <drive-folder-id> --watch 3600 --proposals proposals.json

# Approve: copy the file, set "approved": true on the entries you accept.
# Files left false are skipped; the approved ones still run.
cp proposals.json approvals.json

# Preview, then run, check, and undo.
.venv/bin/python run_execute.py --proposals proposals.json --approvals approvals.json
.venv/bin/python run_execute.py --proposals proposals.json --approvals approvals.json --execute
.venv/bin/python run_execute.py --verify execution-log.jsonl
.venv/bin/python run_execute.py --rollback execution-log.jsonl --execute
```

A real `--execute` asks you to type `yes`, unless you pass `--yes` yourself. Dry-run stays the default.

For a folder on your computer the log is `execution-log-local-<id>.jsonl`; the run prints its name.

A CLI run moves only the files marked approved. Leave the rest false to skip them. The page and the tools do the same by writing a smaller batch.

## What it recognizes

| Category | Types |
|---|---|
| Financial | Receipt, Invoice, Tax Document, Bank Statement, Credit Report, Crypto Transaction |
| Legal & Personal Identity | Contract, ID Documentation, Property Record |
| Technical & Work Assets | Architecture Diagram, Whiteboard Brainstorm, Code Screenshot, Domain Research, Brand Assets, Product Photo |

A file that already has a clear name keeps it and gets only a folder. Crypto Transaction is for real transactions: news, charts and memes about crypto go to human review.

## Limits

- Files move only inside the folder that was scanned, on your computer or on Drive, and only those directly in it: `Downloads/IMG_0042.jpg` goes to `Downloads/Finance/Receipts/2026/`. System folders, the top of a drive and Hermes's own folder can be scanned but not changed.
- Undo leaves the folders it made, empty. It will not put back a file you edited after it moved.
- Drive scans cover images. PDFs are read in local scans, and need `pdf2image` and poppler.
- OCR and the category keywords are English.
- Scheduled scans poll. Drive's push notifications need a public web address, which a laptop does not have.

## Layout

```
hermes_organizer/        the core: scan, classify, name, approve, execute, undo
hermes-plugin/           the Hermes plugin: tools, skills, Desktop page, demo
  hermes_organizer/      generated copy of the core, so an install is complete
run_scan.py              command line: scan and propose (never changes a file)
run_execute.py           command line: preview, execute, verify, undo
run_mcp.py               MCP server
scripts/build_plugin_core.py   refreshes the generated files
tests/                   pytest suite
```

Edit the core in `hermes_organizer/`, then run `python scripts/build_plugin_core.py`. A test fails if you forget.

```bash
.venv/bin/pip install pytest pyyaml && .venv/bin/python -m pytest tests -q
```

## More

- [ARCHITECTURE.md](ARCHITECTURE.md): how it works, and what the approval model does and does not protect against
- [CHANGELOG.md](CHANGELOG.md) · [docs/HISTORY.md](docs/HISTORY.md)
- [CONTRIBUTING.md](CONTRIBUTING.md) · [docs/REVIEW_RULES.md](docs/REVIEW_RULES.md) · [SECURITY.md](SECURITY.md)

MIT license.
