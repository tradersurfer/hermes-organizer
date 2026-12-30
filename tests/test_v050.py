"""v0.5.0: leftover files, case-only clashes, CLI wording, and private folders."""
import json
import os
import shutil
import subprocess
import sys

from PIL import Image

from conftest import MOCK_DIR, REPO_ROOT
from hermes_organizer.indexer import list_local_images
from hermes_organizer.naming import deduplicate_filenames
from hermes_organizer.proposals import match_approvals, proposal_hash


def _png(path):
    Image.new("RGB", (24, 24), (9, 9, 9)).save(path)


def test_listing_names_hidden_symlink_and_nested_images(tmp_path):
    folder = tmp_path / "in"
    folder.mkdir()
    _png(folder / "top.png")
    _png(folder / ".hidden.png")
    nested = folder / "old"
    nested.mkdir()
    _png(nested / "nested.png")
    (folder / "notes.txt").write_text("x")
    link = folder / "alias.png"
    try:
        link.symlink_to(folder / "top.png")
    except OSError:
        link = None
    left = []
    names = [f.name for f in list_local_images(str(folder), left.append)]
    assert names == ["top.png"]
    joined = " ".join(left)
    assert "notes.txt" in joined
    assert ".hidden.png (hidden)" in joined
    assert "old/ (1 image(s) in a subfolder)" in joined
    if link is not None:
        assert "alias.png (symlink)" in joined


def test_case_only_clash_gets_a_suffix():
    pairs = [("Board Lunch.png", "/Finance/")]
    existing = [("board lunch.png", "/Finance/")]
    assert deduplicate_filenames(pairs, existing) == [
        ("Board Lunch_2.png", "/Finance/")]


def test_partial_approval_keeps_the_approved_file():
    first = {"file_id": "a", "original_name": "a.png",
             "proposed_filename": "A.png", "target_folder_path": "/X/"}
    second = {"file_id": "b", "original_name": "b.png",
              "proposed_filename": "B.png", "target_folder_path": "/Y/"}
    first["proposal_hash"] = proposal_hash("a", "A.png", "/X/", "a.png", None)
    second["proposal_hash"] = proposal_hash("b", "B.png", "/Y/", "b.png", None)
    proposals = {"proposals": [first, second]}
    approvals = {"proposals": [
        {**first, "approved": True},
        {**second, "approved": False},
    ]}
    approved, problems = match_approvals(proposals, approvals)
    assert problems == []
    assert [e["file_id"] for e in approved] == ["a"]


def _cli(tmp_path, *args, ok=None):
    env = {**os.environ, "ORGANIZER_DATA_DIR": str(tmp_path),
           "HOME": str(tmp_path)}
    proc = subprocess.run(
        [sys.executable, os.path.join(REPO_ROOT, "run_scan.py"), *args],
        capture_output=True, text=True, cwd=tmp_path, env=env, timeout=120)
    if ok is not None:
        assert proc.returncode == ok, proc.stdout + proc.stderr
    return proc


def test_cli_missing_folder_is_plain_language(tmp_path):
    proc = _cli(tmp_path, "--dir", str(tmp_path / "nope"), ok=2)
    assert "was not found" in proc.stderr
    assert "--dir" in proc.stderr
    assert "Traceback" not in proc.stderr + proc.stdout


def test_cli_scan_names_unread_and_nested_files(tmp_path):
    folder = tmp_path / "Downloads"
    folder.mkdir()
    shutil.copy2(os.path.join(MOCK_DIR, "IMG_0042_receipt.png"), folder)
    (folder / "notes.txt").write_text("skip")
    nested = folder / "old"
    nested.mkdir()
    _png(nested / "nested.png")
    proc = _cli(tmp_path, "--dir", str(folder), "--vision", "off",
                "--report", "scan.json", ok=0)
    assert "notes.txt" in proc.stdout
    assert "subfolder" in proc.stdout
    assert "text:" not in proc.stdout
    report = json.loads((tmp_path / "scan.json").read_text())
    assert any("notes.txt" in name for name in report["not_read"])


def test_cli_look_only_does_not_invite_approval(tmp_path):
    folder = tmp_path / "pixmaps"
    folder.mkdir()
    shutil.copy2(os.path.join(MOCK_DIR, "IMG_0042_receipt.png"), folder)
    # Pretend this is a system folder by scanning /usr if it exists;
    # otherwise mark look-only through a Hermes home.
    home = tmp_path / "hermes-home"
    cache = home / "cache"
    cache.mkdir(parents=True)
    shutil.copy2(os.path.join(MOCK_DIR, "IMG_0042_receipt.png"), cache)
    env_home = str(home)
    env = {**os.environ, "ORGANIZER_DATA_DIR": str(tmp_path),
           "HOME": str(tmp_path), "HERMES_HOME": env_home}
    proc = subprocess.run(
        [sys.executable, os.path.join(REPO_ROOT, "run_scan.py"),
         "--dir", str(cache), "--vision", "off",
         "--proposals", "look.json", "--report", "look-scan.json"],
        capture_output=True, text=True, cwd=tmp_path, env=env, timeout=120)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "look only" in proc.stdout
    assert "setting approved to true" not in proc.stdout
    doc = json.loads((tmp_path / "look.json").read_text())
    assert doc.get("look_only")


def test_help_version_matches_the_plugin():
    proc = subprocess.run(
        [sys.executable, os.path.join(REPO_ROOT, "run_execute.py"), "--help"],
        capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0
    assert "v0.4.2" in proc.stdout
    assert "v0.7.0" not in proc.stdout


def test_plugin_data_folder_is_not_scanned(tmp_path, monkeypatch):
    from test_plugin import _load_plugin

    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("ORGANIZER_DATA_DIR", str(data))
    tools = _load_plugin().tools
    out = json.loads(tools.organizer_scan({
        "folder": str(data), "vision": "off"}))
    assert out["status"] == "error"
    assert "data folder" in out["error"]
