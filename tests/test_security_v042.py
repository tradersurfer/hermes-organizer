"""Security fixes in 0.4.2: paths stay in the scanned folder, a person
confirms MCP and command-line writes, Drive IDs are checked, and a
local rename never overwrites.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys

import pytest

from hermes_organizer import execution as ex
from hermes_organizer import local_drive, workspace
from hermes_organizer.execution import DriveWriter
from hermes_organizer.indexer import DriveIndexer
from hermes_organizer.local_drive import LocalWriter
from hermes_organizer.proposals import load_proposals, proposal_hash
from test_dashboard import MOCK_DIR, api, data_dir  # noqa: F401
from test_local_moves import (  # noqa: F401
    _all_ids, _approve, _scan, _tool, _tree, downloads, tools)


REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        digest.update(fh.read())
    return digest.hexdigest()


def _index_file(root):
    key = local_drive._key(os.path.realpath(str(root)))
    return os.path.join(workspace.data_dir(), f"local-index-{key}.json")


def test_a_tampered_index_cannot_move_a_file_from_outside(
        tools, downloads):  # noqa: F811
    """Rewrite the index so a scanned file is said to live next door."""
    path, doc = _scan(tools, downloads)
    entry = next(e for e in doc["proposals"] if "0042" in e["original_name"])
    secrets = downloads.parent / "Secrets"
    secrets.mkdir()
    outside = secrets / entry["original_name"]
    shutil.copy2(downloads / entry["original_name"], outside)
    outside_before = outside.read_bytes()
    inside_before = _tree(downloads)

    index_path = _index_file(downloads)
    with open(index_path, encoding="utf-8") as fh:
        index = json.load(fh)
    record = index["files"][entry["file_id"]]
    record["path"] = f"../Secrets/{entry['original_name']}"
    record["sha256"] = _sha256(outside)
    with open(index_path, "w", encoding="utf-8") as fh:
        json.dump(index, fh)

    for item in doc["proposals"]:
        if item["file_id"] == entry["file_id"]:
            item["proposal_hash"] = proposal_hash(
                item["file_id"], item["proposed_filename"],
                item["target_folder_path"], item["original_name"],
                item.get("source_folder_ids"))
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh)

    paths = _approve(tools, path, [entry["file_id"]])
    out = _tool(tools, "organizer_execute", **paths, execute=True)
    assert out["status"] == "error"
    assert outside.read_bytes() == outside_before
    assert outside.exists()
    assert _tree(downloads) == inside_before


@pytest.mark.parametrize("bad", [
    "../Secrets/x.png", "/etc/passwd", "foo/../../x.png",
    "foo/./x.png", "foo//x.png", "..",
])
def test_locate_refuses_paths_that_leave_the_folder(downloads, bad):
    _scan_writer = LocalWriter(str(downloads))
    with pytest.raises(ex.ExecutionError):
        _scan_writer._full(bad)


def test_locate_refuses_a_link_that_leads_out(downloads, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside")
    target = outside / "secret.png"
    shutil.copy2(downloads / "IMG_0042_receipt.png", target)
    link = downloads / "escape.png"
    try:
        os.symlink(target, link)
    except OSError:
        pytest.skip("links need extra rights here")
    drive = LocalWriter(str(downloads))
    with pytest.raises(ex.ExecutionError):
        drive._full("escape.png")


def test_rollback_refuses_a_tampered_index(tools, downloads):  # noqa: F811
    path, doc = _scan(tools, downloads)
    paths = _approve(tools, path, _all_ids(doc))
    out = _tool(tools, "organizer_execute", **paths, execute=True)
    assert out["status"] == "success", out
    moved = _tree(downloads)

    index_path = _index_file(downloads)
    with open(index_path, encoding="utf-8") as fh:
        index = json.load(fh)
    file_id = next(iter(index["files"]))
    name = os.path.basename(index["files"][file_id]["path"])
    secrets = downloads.parent / "Secrets"
    secrets.mkdir(exist_ok=True)
    decoy = secrets / name
    decoy.write_bytes(b"not the moved file")
    index["files"][file_id]["path"] = f"../Secrets/{name}"
    index["files"][file_id]["sha256"] = _sha256(decoy)
    with open(index_path, "w", encoding="utf-8") as fh:
        json.dump(index, fh)

    back = _tool(tools, "organizer_rollback", log_path=out["log_path"],
                 execute=True)
    assert decoy.read_bytes() == b"not the moved file"
    assert back.get("failed") or back.get("missing") or back["status"] == "error"


def test_tools_refuse_a_real_run_without_human_confirmation(
        tools, downloads):  # noqa: F811
    path, doc = _scan(tools, downloads)
    paths = _approve(tools, path, _all_ids(doc))
    before = _tree(downloads)
    out = json.loads(tools.organizer_execute({**paths, "execute": True}))
    assert out["status"] == "error" and "confirm" in out["error"]
    assert _tree(downloads) == before


def test_cli_execute_without_yes_or_a_terminal_is_refused(downloads, tmp_path):
    env = {**os.environ, "ORGANIZER_DATA_DIR": str(tmp_path)}
    subprocess.run(
        [sys.executable, os.path.join(REPO_ROOT, "run_scan.py"),
         "--dir", str(downloads), "--vision", "off",
         "--proposals", "p.json", "--audit-log", "audit.jsonl"],
        check=True, cwd=tmp_path, env=env, capture_output=True)
    doc = json.loads((tmp_path / "p.json").read_text())
    for entry in doc["proposals"]:
        entry["approved"] = True
    (tmp_path / "a.json").write_text(json.dumps(doc))
    before = _tree(downloads)
    proc = subprocess.run(
        [sys.executable, os.path.join(REPO_ROOT, "run_execute.py"),
         "--proposals", "p.json", "--approvals", "a.json", "--execute"],
        cwd=tmp_path, env=env, capture_output=True, text=True)
    assert proc.returncode != 0
    assert "confirm" in (proc.stderr + proc.stdout).lower()
    assert _tree(downloads) == before


def test_find_child_and_root_reject_bad_drive_ids():
    writer = DriveWriter()
    writer._run = lambda args: {"files": []}
    with pytest.raises(ValueError, match="invalid Drive folder ID"):
        writer.find_child("root' in parents or 'x", "a.jpg")
    with pytest.raises(ValueError, match="invalid Drive folder ID"):
        writer.list_children("abc/def")
    indexer = DriveIndexer()
    indexer._run = lambda args: {"files": []}
    with pytest.raises(ValueError, match="invalid Drive folder ID"):
        indexer.find_child("no spaces allowed", "a.jpg")
    planned = ex.plan(
        {"proposals": []}, {"proposals": []},
        writer, root_folder_id="bad id")
    assert planned["refused"]
    with pytest.raises(ex.ExecutionError, match="invalid Drive folder ID"):
        ex.resolve_folder(writer, "/Work/", "bad id", create=False)


def test_exclusive_rename_does_not_overwrite(tools, downloads):  # noqa: F811
    source = downloads / "IMG_0042_receipt.png"
    target = downloads / "taken.png"
    target.write_text("already here")
    with pytest.raises(OSError):
        local_drive._rename_exclusive(str(source), str(target))
    assert target.read_text() == "already here"
    assert source.exists()
    path, doc = _scan(tools, downloads)
    entry = next(e for e in doc["proposals"] if "0042" in e["original_name"])
    drive = LocalWriter(os.path.realpath(str(downloads)))
    with pytest.raises(ex.ExecutionError, match="already"):
        drive.update_file(entry["file_id"], name="taken.png")
    assert target.read_text() == "already here"
    assert source.exists()
    assert path
