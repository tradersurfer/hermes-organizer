"""Set up a pretend Google Drive to try the live page on.

Writes 10 mock images and a demo Drive holding them into the Organizer's
data folder, then scans that Drive so the page has something to show.
No network, no Google account, no real files.

    python demo/seed_demo.py --data-dir <folder>

Then start Hermes with these two set, and open the Organizer page:

    ORGANIZER_DATA_DIR=<folder>
    ORGANIZER_DRIVE_CHANNEL=demo

While the demo channel is on, every rename and undo changes one JSON file
in that folder (demo-drive.json) and nothing else. Run this again to start
over.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from demo_flow import load_tools, make_samples, use_hermes_python  # noqa: E402

INBOX = "demo-inbox"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data-dir", required=True,
                    help="Folder for the demo. Use an empty one.")
    args = ap.parse_args()
    use_hermes_python()
    data_dir = os.path.abspath(args.data_dir)
    state_path = os.path.join(data_dir, "demo-drive.json")
    if (os.path.isdir(data_dir) and os.listdir(data_dir)
            and not os.path.exists(state_path)):
        print(f"{data_dir} is not empty and is not a demo folder. "
              "Pick an empty folder.", file=sys.stderr)
        return 2
    os.makedirs(data_dir, exist_ok=True)
    os.environ["ORGANIZER_DATA_DIR"] = data_dir
    os.environ["ORGANIZER_DRIVE_CHANNEL"] = "demo"

    images = os.path.join(data_dir, "demo-files")
    files = [{"id": INBOX, "name": "Unsorted",
              "mimeType": "application/vnd.google-apps.folder",
              "parents": ["root"]}]
    for n, name in enumerate(make_samples(images), 1):
        files.append({
            "id": f"demo-file-{n:02d}", "name": name,
            "mimeType": "image/png", "parents": [INBOX],
            "modifiedTime": "2026-11-12T20:45:45.149Z",
            "local_path": os.path.join(images, name),
        })
    with open(state_path, "w", encoding="utf-8") as fh:
        json.dump({"files": files, "next_id": 100}, fh, indent=2)

    out = json.loads(load_tools().organizer_scan(
        {"drive_folder_id": INBOX, "vision": "off", "limit": 50}))
    if out["status"] != "success":
        print(out["error"], file=sys.stderr)
        return 1
    print(f"Demo ready in {data_dir}: {out['files_scanned']} files scanned, "
          f"{out['classified']} with a suggestion.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
