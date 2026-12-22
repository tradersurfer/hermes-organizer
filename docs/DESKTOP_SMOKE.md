# Desktop smoke check

Five minutes on your own machine, with pretend files. Do this before connecting a real Drive.

**Set up**

1. `hermes plugins install tradersurfer/hermes-organizer#hermes-plugin`, then `hermes plugins enable hermes-organizer`.
2. Make the demo files (needs Python with `pydantic`, `pillow` and `rapidocr-onnxruntime`):
   `python <HERMES_HOME>/plugins/hermes-organizer/demo/seed_demo.py --data-dir <an empty folder>`
3. Add to Hermes's `.env`: `ORGANIZER_DATA_DIR=<that folder>` and `ORGANIZER_DRIVE_CHANNEL=demo`.
4. `hermes gateway restart`, then turn on **Hermes Organizer** in Capabilities → Plugins.

`<HERMES_HOME>` is `~/.hermes` on macOS and Linux, and `%LOCALAPPDATA%\hermes` on Windows.

**Check**

- [ ] The pane opens beside your sessions with a "Demo Drive, no real files" badge and 10 files waiting.
- [ ] Tick 3 files and press **Approve 3 files and preview**. The preview lists 3 files and their new folders. Nothing has moved: `demo-drive.json` still has all 10 in `demo-inbox`.
- [ ] Press **Rename and move 3 files**, then the confirm button. A progress bar runs, then "3 files renamed, moved and checked in Drive".
- [ ] 7 files are still waiting. **Check against Drive** says 3 of 3 match.
- [ ] **Undo…** lists 3 changes. Confirm it. All 10 are waiting again, 3 marked "Undone".
- [ ] Turn the plugin off in Capabilities → Plugins. The pane goes away and Hermes keeps working.

**Finish:** remove the two `.env` lines and restart the gateway.

This was run with these steps, by script, in the real Desktop app on Linux on 2026-12-21. Windows and macOS have not been run yet.
