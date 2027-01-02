# Desktop smoke check

Five minutes on your own machine, with pretend files. Do this before connecting a real Drive.

**Set up**

1. `hermes plugins install tradersurfer/hermes-organizer/hermes-plugin`, then `hermes plugins enable hermes-organizer`.
   That installs the released version. To check one that is not released yet, add `--ref <full commit ID>` to the install line, and `--force` if the plugin is already installed.
2. `hermes gateway restart`, then turn on **Hermes Organizer** in Capabilities → Plugins.
3. In the Organizer page, click **Try the demo**.

Since 0.4.0 no setting comes from an environment variable inside Hermes, so the old `.env` lines (`ORGANIZER_DATA_DIR`, `ORGANIZER_DRIVE_CHANNEL`) do nothing there; remove them if you added them.

**Check**

- [ ] The Organizer page opens from the left menu with a "Demo Drive, no real files" badge and 10 files waiting.
- [ ] Tick 3 files and press **Approve 3 files and preview**. The preview lists 3 files and their new folders. Nothing has moved: `demo-drive.json` still has all 10 in `demo-inbox`.
- [ ] Press **Rename and move 3 files**, then the confirm button. A progress bar runs, then "3 files moved and checked in Drive".
- [ ] 7 files are still waiting. **Check against Drive** says 3 of 3 match.
- [ ] **Undo…** lists 3 changes. Confirm it. All 10 are waiting again, 3 marked "Undone".
- [ ] In chat, ask Hermes to approve 2 more files and run them. Hermes's approval prompt opens and lists both old names, new names and folders. Say no: nothing moves. Ask again and say yes: both move.
- [ ] Ask Hermes to undo that run. The approval prompt opens again before anything is put back.
- [ ] Turn the plugin off in Capabilities → Plugins. The page goes away and Hermes keeps working.

**New in 0.5.0**

Leave the demo first. Make a new folder inside Downloads, such as `organizer-test`, with made-up files only:

- a receipt picture named `IMG_0042.png` and an invoice picture named `IMG_0043.png`. `python hermes-plugin/demo/generate_mock_samples.py <folder>` makes pictures with invented text to copy from;
- a copy of the invoice named `kitchen remodel invoice 1042.png`;
- a picture of a made-up bitcoin headline, with no order or receipt in it;
- any small file ending in `.mp4`, and a subfolder with one picture in it.

Ask Hermes in chat to scan that folder by its full path, then open the Organizer page.

- [ ] `kitchen remodel invoice 1042.png` says "Keeps its name" and gets only a folder. The `IMG_` files get new names.
- [ ] The bitcoin picture waits for review and says it shows no actual transaction.
- [ ] The page says which files were not looked at: the `.mp4` and the subfolder.
- [ ] Approve only some of the files and run them. The others stay where they are.
- [ ] Undo that run. Every file is back under its old name.
- [ ] **Windows only: a file open in another program.** Scan the folder again and approve two or more files. In PowerShell, hold one open: `$f = [IO.File]::Open("<full path>", "Open", "Read", "Read")`. Run the batch. The page names that file as open in another program, it has not moved, and the others have. Let go with `$f.Close()`, then undo.

**Finish:** click **Leave the demo** on the page.

The 0.3.0 steps were run by script in the real Desktop app on Linux on 2026-12-21. The 0.4.0 approval prompt was run the same way on 2026-12-22, on copied files: an agent approved its own plan and ran it, Reject changed nothing, Run moved 3 files, and the undo asked again. The 0.5.0 steps, Windows and macOS have not been run yet.
