# Hermes Organizer for Hermes

Finds unnamed images in your Downloads folder or Google Drive, proposes a clean name and folder for each, and renames and moves only the ones you approve. Every change is checked afterwards and can be undone. Nothing is ever deleted.

- **Version:** 0.5.0 (what changed: the repository's CHANGELOG).
- **A live page in Hermes Desktop**, in the left menu: what needs your OK, what is approved, what is done, and progress while it runs.
- **Seven tools** your agent can use: scan, propose, approve, execute, verify, rollback, report.
- **Three skills** that teach it the safe order, and one Automation Blueprint that looks for new files on a schedule.

## Turn it on

```bash
hermes plugins install tradersurfer/hermes-organizer/hermes-plugin
hermes plugins enable hermes-organizer
hermes gateway restart
```

Then in Hermes Desktop: **Capabilities → Plugins → Hermes Organizer → on** (Hermes Market → Plugins in the redesigned interface). **Organizer** appears in the left menu. It opens when you click it and takes no room otherwise. Right-click it to open it beside a chat, and close it there like any tab.

**There are two switches, and both start off.** `plugins enable` adds the plugin to `plugins.enabled` in `config.yaml`, which loads its Python: the tools and the page's backend. The Desktop toggle shows the page. If the page says its backend is off, the first switch is the one that is missing. The restart matters too: Hermes loads the OCR package only when it starts.

## Just ask

Type it or say it in voice chat: "Clean up my downloads", "Organize the screenshots on my desktop", "Put those files back". There are no commands to learn. When a scan you asked for in chat is done, Hermes shows a note with a button to the Organizer page.

**If Hermes says it has no scan tool,** the plugin is on but its tools are not in that chat's tool list. Run `hermes tools`, switch on `hermes-organizer`, and start a new chat.

## Organize a folder on your computer

No Google account and no keys. Open the Organizer page and click **Scan my Downloads folder**. It reads the 50 newest images and PDFs on the computer Hermes runs on and suggests names. Tick the ones you want, look at the preview, confirm. For any other folder, ask Hermes: "Scan C:\Users\me\Pictures\Phone and propose names."

In chat, Hermes shows you the plan and asks before anything moves: every real run and every undo opens Hermes's own approval prompt with each old name, new name and folder. Your agent cannot answer that prompt for you.

**Using Hermes Cloud?** "The computer Hermes runs on" is then a server, not your laptop. It cannot open `C:\Users\...`, and says so. Ask a Hermes that runs on the laptop, or scan a Google Drive folder.

- Files stay inside the folder you scanned: `Downloads/IMG_0042.jpg` goes to `Downloads/Finance/Receipts/2026/`. The same goes for a Google Drive folder.
- **A file that already has a clear name keeps it** and gets only a folder. `IMG_0042.jpg`, `Screenshot 2026-11-11.png` and `image (3).png` get a new name; `kitchen remodel quote.pdf` does not.
- **A picture that is only about bitcoin or crypto** (news, a chart, a meme) goes to you for review. Only a real transaction, like a filled order or a receipt with a fee, is filed under Crypto Transactions.
- A name that is taken is never overwritten.
- A file you edited, replaced or moved since the scan is left alone.
- **Undo** puts files back under their old names. The folders it made stay, empty. A file you edited after it moved is not put back.
- Links and hidden files are skipped. System folders, the top of a drive and Hermes's own folder can be scanned but not changed.

## Try it without touching your files

**On the page (one click):** open the Organizer page and click **Try the demo**. It makes 10 images with invented text in a pretend Drive on your own computer and reads them, so you can approve, move, check and undo. A "Demo Drive" badge shows while it is on. Click **Leave the demo** to go back. Your own scans, approvals and logs stay in their own folder the whole time, and a demo approval cannot run on your real files. Each start makes a fresh demo; old ones stay in the data folder until you remove them.

**In chat, step by step** (the same loop, with the approval prompt):

1. Turn the demo on from the page, then ask Hermes: "Scan the demo Drive and show me the proposals."
2. Pick two files: "Approve the receipt and the invoice."
3. "Preview the run." Nothing moves; Hermes lists each change.
4. "Run it." Hermes's approval prompt opens with both old names, new names and folders. Answer yes.
5. "Check the run," then "Undo it." The undo asks you again, the same way.

**In a terminal:** `python demo/demo_flow.py` runs the whole loop with no Hermes and no Google account. It keeps everything in a temporary folder.

## Connect Google Drive

Hermes does the signing in. The plugin never sees your token.

**Already connected Drive in Hermes?** That connector is a different sign-in. Hermes keeps one grant per plugin, and the Organizer cannot reuse the connector's. The Organizer has one sign-in of its own: after the Google client is in place, run `hermes auth add hermes-organizer:google-drive` once. Later Drive scans use that grant and do not ask again. If you would rather not set Drive up, scan a folder on your computer: that needs no sign-in at all.

1. In [Google Cloud Console](https://console.cloud.google.com/), create a project, enable the **Google Drive API**, and create an OAuth client of type **Desktop app**. Add yourself as a test user on the consent screen. While the consent screen is in "Testing", Google ends the sign-in after 7 days; publish it to "In production" to stay signed in.
2. Put the client in your Hermes `.env`:

   ```
   HERMES_ORGANIZER_GOOGLE_CLIENT_ID=...
   HERMES_ORGANIZER_GOOGLE_CLIENT_SECRET=...
   ```
3. In your own terminal: `hermes auth add hermes-organizer:google-drive`

It asks for full Drive access. Google's narrower `drive.file` permission covers only files an app created or files you pick one by one in Google's own file picker. It cannot scan a folder, which is what this plugin does.

## Optional: a vision model

**You do not need one, and it is off until you turn it on.** Scans use on-device OCR only, and nothing is sent anywhere. A vision model helps with pictures that have little text, like product photos. A key you set up for something else never turns it on.

To turn it on, set the plugin's `vision_provider` setting (Plugins → Hermes Organizer → Settings, or `plugins.entries.hermes-organizer.settings.vision_provider` in `config.yaml`) and add the key to Hermes:

| `vision_provider` | Keys in Hermes | Free allowance |
|---|---|---|
| `cloudflare` | `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ACCOUNT_ID` | about 250 images a day |
| `gemini` | `GEMINI_API_KEY` | about 10 requests a minute |

Each key goes only to its own provider: a redirect is refused before anything follows it. If the daily allowance runs out during a scan, the scan finishes on OCR alone and tells you how many files missed their second look.

## The gates

- **Approval is per file.** There is no approve-all, on any surface.
- **Approval is for one exact proposal.** A new scan makes new proposals, and an old approval no longer matches.
- **Execute and undo preview by default.** They write only with `execute: true`, and only a real `true` counts. On the page that is a preview, then a second click.
- **You confirm every real run and every undo yourself.** In chat, Hermes's approval prompt shows each old name, new name and folder before anything moves. The agent cannot answer it. One yes covers one run, "always" included, and only if the files behind it have not changed since the prompt opened. A run of more than 25 files is split or done on the page, so no name is ever hidden. On the page, your own click is the yes. Over MCP the host asks; if it cannot, the run is refused. On the command line the terminal asks, or you type `--yes` yourself.
- **One run at a time.** A second one is refused, not queued.
- **Undo uses up the approval.** After an undo, the file waits for a new yes.
- **The threshold is locked at 0.60.** The setting is shown so you can see it; changing it does nothing.

An approval ties to one whole operation by a hash: the file, its name and folder now, its new name and its new folder. If any of those change, it needs a new yes. The pass that allows a write names the exact changes it is good for. A refused undo is written to the log too. It does not stop a program that can already write files in your Hermes folder from writing an approvals file itself. The repository's ARCHITECTURE.md approval trust model explains the limits.

**If you turn Hermes's approvals off** (`/yolo`, or `approvals.mode: off`), Hermes asks about nothing, this plugin included. Smart approvals still ask.

## What it touches

- **Network:** Google Drive (list, read, create folder, rename and move) through Hermes's sign-in, and nothing else for Drive. Only when you turn vision on: the images it needs a second look at go to Cloudflare or Google Gemini. No telemetry. The OCR models ship inside the `rapidocr` package; only if one were missing would it be fetched once from RapidOCR's official source and kept only when its fixed checksum matches.
- **Files:** reads the folders you ask it to scan. Renames and moves only the files you approve, inside the folder you scanned. Everything else it writes (scan reports, proposals, approvals, logs, Drive working copies, HTML reports) goes in its data folder, `<profile home>/plugin-data/hermes-organizer/`; a path outside it is refused, including `..` and links that lead out.
- **No files outside Hermes:** inside Hermes it reads no file in your home folder. (The standalone command line, outside Hermes, can read a Cloudflare account ID from `~/.config/hermes-organizer/cloudflare_account_id`.)
- **What is in those files:** a record of which scanned file is where now, so undo can find it. Scan reports contain the text read from your images, which can include personal details. They stay on your machine. Your agent, and so your model provider, sees a short excerpt of each.
- **Commands:** none inside Hermes: the tools and the page start no other program and load no code from outside the plugin's folder. The two scripts in `demo/`, which you run by hand, start Python.
- **Dependencies:** `pydantic`, `rapidocr` 3.10.1 and `onnxruntime`, which run on Python 3.8 to 3.14. The three OCR models inside `rapidocr` are checked against SHA-256 values fixed in the plugin before they load. Nothing binary ships in this repository.

## Settings

Settings belong to each Hermes profile. Inside Hermes none of them comes from an environment variable. The plugin looks at `HERMES_HOME`, and on Windows at the names of the system's own folders (`SystemRoot`, `ProgramFiles`, `ProgramFiles(x86)`, `ProgramData`), only to know which folders it must leave alone.

| Setting | Default | |
|---|---|---|
| `vision_provider` | `off` | `cloudflare` or `gemini` turns vision on |
| `gemini_model` | `gemini-3.5-flash` | used only with `gemini` |
| `cloudflare_model` | `@cf/meta/llama-3.2-11b-vision-instruct` | used only with `cloudflare` |
| `approval_required` | on | shown for transparency; always on |
| `confidence_threshold` | `0.60` | shown for transparency; locked |

Outside Hermes (the command line, tests), `ORGANIZER_DATA_DIR` moves the data folder, `ORGANIZER_DRIVE_CHANNEL=demo` picks the demo Drive, and three variables stand in for the settings: `VISION_PROVIDER` (`off` unless you set it to `cloudflare` or `gemini`), `GEMINI_MODEL` and `CLOUDFLARE_MODEL`, with the same defaults as above.

## Limits

- A scan covers the files directly in a folder, not the folders inside it.
- Drive scans cover images, not PDFs, and read 10 unless you ask for more. The scan says how many are left.
- Only PNG, JPG, WebP and (on your computer) PDF files are read. The scan names the others it found.
- Against a remote Hermes, the live socket may be unavailable; the page then refreshes every 5 seconds.
