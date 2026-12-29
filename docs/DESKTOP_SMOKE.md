# Desktop smoke check

Five minutes on your own machine, with pretend files. Do this before connecting a real Drive.

**Set up**

1. `hermes plugins install tradersurfer/hermes-organizer/hermes-plugin`, then `hermes plugins enable hermes-organizer`.
2. `hermes gateway restart`, then turn on **Hermes Organizer** in Capabilities → Plugins.
3. In the Organizer page, click **Try the demo**.

Since 0.4.0 no setting comes from an environment variable inside Hermes, so the old `.env` lines (`ORGANIZER_DATA_DIR`, `ORGANIZER_DRIVE_CHANNEL`) do nothing there; remove them if you added them.

**Check**

- [ ] The Organizer page opens from the left menu with a "Demo Drive, no real files" badge and 10 files waiting.
- [ ] Tick 3 files and press **Approve 3 files and preview**. The preview lists 3 files and their new folders. Nothing has moved: `demo-drive.json` still has all 10 in `demo-inbox`.
- [ ] Press **Rename and move 3 files**, then the confirm button. A progress bar runs, then "3 files renamed, moved and checked in Drive".
- [ ] 7 files are still waiting. **Check against Drive** says 3 of 3 match.
- [ ] **Undo…** lists 3 changes. Confirm it. All 10 are waiting again, 3 marked "Undone".
- [ ] In chat, ask Hermes to approve 2 more files and run them. Hermes's approval prompt opens and lists both old names, new names and folders. Say no: nothing moves. Ask again and say yes: both move.
- [ ] Ask Hermes to undo that run. The approval prompt opens again before anything is put back.
- [ ] Turn the plugin off in Capabilities → Plugins. The page goes away and Hermes keeps working.

**Finish:** click **Leave the demo** on the page.

The 0.3.0 steps were run by script in the real Desktop app on Linux on 2026-12-21. The 0.4.0 approval prompt was run the same way on 2026-12-22, on copied files: an agent approved its own plan and ran it, Reject changed nothing, Run moved 3 files, and the undo asked again. Windows and macOS have not been run yet.
