"""Set up the practice Drive behind the page's "Try the demo" button.

Makes a new folder inside the data folder with 10 made-up images and a
pretend Drive holding them. No network, no Google account, no real files.
"""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path

from . import workspace
from .demo_drive import FOLDER_MIME, STATE_FILE

INBOX = "demo-inbox"
# In an installed plugin the script sits in demo/, in a checkout in
# mock_samples/. The two files are the same.
_SAMPLES = [Path(__file__).resolve().parent.parent / folder
            / "generate_mock_samples.py" for folder in ("demo", "mock_samples")]


def _make_images(folder: str) -> list[str]:
    # Run here, not in a new Python: inside Hermes that one may lack the
    # packages this process already has.
    spec = importlib.util.spec_from_file_location(
        "hermes_organizer_samples", next(p for p in _SAMPLES if p.is_file()))
    samples = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(samples)
    samples.OUT = folder
    samples.main()
    return sorted(n for n in os.listdir(folder) if n.endswith(".png"))


def create() -> str:
    """Make a fresh practice folder and return its name."""
    name = f"demo-{workspace.stamp()}"
    folder = os.path.join(workspace.base_dir(), name)
    images = os.path.join(folder, "demo-files")
    files = [{"id": INBOX, "name": "Unsorted", "mimeType": FOLDER_MIME,
              "parents": ["root"]}]
    files += [{
        "id": f"demo-file-{n:02d}", "name": image, "mimeType": "image/png",
        "parents": [INBOX], "modifiedTime": "2026-11-12T20:45:45.149Z",
        "local_path": os.path.join(images, image),
    } for n, image in enumerate(_make_images(images), 1)]
    workspace.write_json(os.path.join(folder, STATE_FILE),
                         {"files": files, "next_id": 100})
    return name
