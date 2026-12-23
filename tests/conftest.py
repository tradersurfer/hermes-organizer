"""Fixture files the suite needs that are not in the repository.

Several tests read images and reports that are gitignored: the generated
mock PNGs, one private Drive photo, and one local scan report. Without
them a fresh clone fails. Generate stand-ins when they are missing; real
local files are never overwritten.
"""
import json
import os
import subprocess
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

MOCK_DIR = os.path.join(REPO_ROOT, "mock_samples")
LOGO_JPG = os.path.join(REPO_ROOT, "samples", "drive", "logo.jpg")
FRESH_SCAN = os.path.join(REPO_ROOT, "sample_reports", "mock-scan-fresh.json")


def _make_logo(path):
    """A photo OCR can read a little of and the classifier cannot place."""
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (640, 320), "white")
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.load_default(size=64)
    except TypeError:  # Pillow < 10.1
        font = ImageFont.load_default()
    draw.text((60, 110), "NORTHWIND", fill="black", font=font)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    img.save(path, "JPEG", quality=90)


def _make_scan_report(path):
    from hermes_organizer.watcher import scan_local_folder

    results = scan_local_folder(MOCK_DIR)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"source": "mock samples",
                   "results": [r.model_dump() for r in results]}, fh)


def pytest_configure(config):
    if not any(n.endswith(".png") for n in os.listdir(MOCK_DIR)):
        subprocess.run(
            [sys.executable,
             os.path.join(MOCK_DIR, "generate_mock_samples.py")], check=True)
    if not os.path.exists(LOGO_JPG):
        _make_logo(LOGO_JPG)
    if not os.path.exists(FRESH_SCAN):
        _make_scan_report(FRESH_SCAN)


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _data_folder(tmp_path, monkeypatch):
    """Each test's files live in its own data folder.

    The tools write only inside the Organizer's data folder (Teknium's
    review of NousResearch/hermes-agent#174458), so a test that hands them
    ``tmp_path`` paths needs ``tmp_path`` to be that folder. A test that
    sets ORGANIZER_DATA_DIR itself still wins. Settings start unbound, so
    they come from the (test's) environment.
    """
    monkeypatch.setenv("ORGANIZER_DATA_DIR", str(tmp_path))
    from hermes_organizer import settings

    settings.bind(None)
    yield
    settings.bind(None)
