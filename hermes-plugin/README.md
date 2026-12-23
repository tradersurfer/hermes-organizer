# Hermes Organizer for Hermes

Finds unnamed images in your Downloads folder or Google Drive, proposes a clean name and folder for each, and renames and moves only the ones you approve. Every change is checked afterwards and can be undone. Nothing is ever deleted.

- **Version:** 0.3.1 (what changed: the repository's CHANGELOG).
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

- Files stay inside the folder you scanned: `Downloads/IMG_0042.jpg` goes to `Downloads/Finance/Receipts/2026/`.
- A name that is taken is never overwritten.
- A file you edited, replaced or moved since the scan is left alone.
- **Undo** puts files back under their old names. The folders it made stay, empty. A file you edited after it moved is not put back.
- Links and hidden files are skipped. System folders, the top of a drive and Hermes's own folder can be scanned but not changed.

## Try it without touching your files

Open the Organizer page and click **Try the demo**. It makes 10 images with invented text in a pretend Drive on your own computer and reads them, so you can approve, move, check and undo. A "Demo Drive" badge shows while it is on.

Click **Leave the demo** to go back. Your own scans, approvals and logs stay in their own folder the whole time, and a demo approval cannot run on your real files. Each start makes a fresh demo; old ones stay in the data folder until you remove them.

`demo/demo_flow.py` runs the whole loop in a terminal instead.

## Connect Google Drive

Hermes does the signing in. The plugin never sees your token.

1. In [Google Cloud Console](https://console.cloud.google.com/), create a project, enable the **Google Drive API**, and create an OAuth client of type **Desktop app**. Add yourself as a test user on the consent screen. While the consent screen is in "Testing", Google ends the sign-in after 7 days; publish it to "In production" to stay signed in.
2. Put the client in your Hermes `.env`:

   ```
   HERMES_ORGANIZER_GOOGLE_CLIENT_ID=...
   HERMES_ORGANIZER_GOOGLE_CLIENT_SECRET=...
   ```
3. In your own terminal: `hermes auth add hermes-organizer:google-drive`

It asks for full Drive access. Google's narrower `drive.file` permission covers only files an app created or files you pick one by one in Google's own file picker. It cannot scan a folder, which is what this plugin does.

## Optional: a vision model

**You do not need one.** With no keys, scans use on-device OCR only. A vision model helps with pictures that have little text, like product photos.

| Provider | Set in Hermes `.env` | Free allowance |
|---|---|---|
| Cloudflare Workers AI (default) | `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ACCOUNT_ID` | about 250 images a day |
| Gemini | `GEMINI_API_KEY`, and set `vision_provider` to `gemini` | about 10 requests a minute |

If the daily allowance runs out during a scan, the scan finishes on OCR alone and tells you how many files missed their second look.

## The gates

- **Approval is per file.** There is no approve-all, on any surface.
- **Approval is for one exact proposal.** A new scan makes new proposals, and an old approval no longer matches.
- **Execute and undo preview by default.** They write only with `execute: true`, and only a real `true` counts. On the page that is a preview, then a second click.
- **One run at a time.** A second one is refused, not queued.
- **Undo uses up the approval.** After an undo, the file waits for a new yes.
- **The threshold is locked at 0.60.** The setting is shown so you can see it; changing it does nothing.

An approval ties to one whole operation by a hash: the file, its name and folder now, its new name and its new folder. If any of those change, it needs a new yes. The pass that allows a write names the exact changes it is good for. A refused undo is written to the log too. It does not stop a program that can already write files in your Hermes folder from writing an approvals file itself. The repository's ARCHITECTURE.md section 6 explains the limits.

## What it touches

- **Network:** Google Drive (list, read, create folder, rename and move) through Hermes's sign-in. With a vision key, the images it needs a second look at go to Cloudflare or Google Gemini. No telemetry.
- **Files:** reads the folders you ask it to scan. Renames and moves only the files you approve, inside the folder you scanned. Writes to its data folder, `<HERMES_HOME>/plugin-data/hermes-organizer/`, and to paths you name. Drive scans keep working copies of the images in a temporary folder.
- **One file outside Hermes:** if you use Cloudflare for vision, it can read your account ID (not a secret) from `~/.config/hermes-organizer/cloudflare_account_id`.
- **What is in those files:** a record of which scanned file is where now, so undo can find it. Scan reports contain the text read from your images, which can include personal details. They stay on your machine. Your agent, and so your model provider, sees a short excerpt of each.
- **Commands:** if a `hatch_gws_cli` command is installed (a development setup), Drive calls use it instead of Hermes's sign-in.
- **Dependencies:** `pydantic` and `rapidocr-onnxruntime`, which includes its OCR models. Nothing binary ships in this repository.

## Settings

| Setting | Default | |
|---|---|---|
| `vision_provider` | `cloudflare` | or `gemini` |
| `approval_required` | on | shown for transparency; always on |
| `confidence_threshold` | `0.60` | shown for transparency; locked |

Two environment variables: `ORGANIZER_DATA_DIR` moves the data folder. `ORGANIZER_DRIVE_CHANNEL` picks how Drive is reached: `auto` (default), `hermes`, `cli` or `demo`.

## Limits

- A scan covers the files directly in a folder, not the folders inside it.
- Drive scans cover images, not PDFs.
- Against a remote Hermes, the live socket may be unavailable; the page then refreshes every 5 seconds.
