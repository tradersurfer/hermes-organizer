"""A file another program holds open does not stop the other approved files.

On Windows a file opened with no sharing cannot be opened or renamed by
anyone else. Before, the pre-flight read of that one file raised
PermissionError, the plan treated it as "this computer could not be
read", and the whole batch was refused. Now that file is skipped with a
clear line, and the other approved files move, are verified, and can be
undone. The lock is simulated by making reads of one file raise
PermissionError, which works the same on every system.
"""
import json
import os
import subprocess
import sys

import pytest

from hermes_organizer import execution as ex
from hermes_organizer import local_drive
from test_dashboard import _run, api, data_dir  # noqa: F401
from test_local_moves import (  # noqa: F401
    _all_ids, _approve, _scan, _tool, _tree, downloads, quiet, tools)

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _lock(monkeypatch, marker):
    real = local_drive._sha256

    def locked(path):
        if marker in os.path.basename(str(path)):
            raise PermissionError(13, "in use", str(path))
        return real(path)
    monkeypatch.setattr(local_drive, "_sha256", locked)


def _name(doc, marker):
    return next(e for e in doc["proposals"] if marker in e["original_name"])


def test_a_locked_file_is_skipped_and_the_others_move(tools, downloads,
                                                     monkeypatch):
    before = _tree(downloads)
    path, doc = _scan(tools, downloads)
    ids = _all_ids(doc)
    assert len(ids) == 3
    paths = _approve(tools, path, ids)
    locked = _name(doc, "0099")["original_name"]
    _lock(monkeypatch, "0099")

    preview = _tool(tools, "organizer_execute", **paths)
    assert preview["refused"] == []
    assert len(preview["steps"]) == 2
    assert {"file_id": _name(doc, "0099")["file_id"],
            "original_name": locked,
            "reason": ex.IN_USE_REASON} in preview["skipped"]
    assert _tree(downloads) == before, "a preview changes nothing"

    out = _tool(tools, "organizer_execute", **paths, execute=True)
    assert out["status"] == "success", out
    assert sorted(r["original_name"] for r in out["executed"]) == sorted(
        e["original_name"] for e in doc["proposals"]
        if e["file_id"] in ids and e["original_name"] != locked)
    assert all(v["ok"] for v in out["verification"])
    assert any(s["original_name"] == locked and s["reason"] == ex.IN_USE_REASON
               for s in out["skipped"])
    after = _tree(downloads)
    assert locked in after and after[locked] == before[locked]
    assert sorted(after.values()) == sorted(before.values()), "nothing deleted"

    # The moved files are in the log, so undo puts them back. The lock
    # can stay: the locked file was never moved.
    back = _tool(tools, "organizer_rollback", log_path=out["log_path"],
                 execute=True)
    assert back["status"] == "success" and len(back["restored"]) == 2, back
    assert _tree(downloads) == before


def test_a_lock_that_is_gone_lets_the_file_move_next_time(tools, downloads,
                                                         monkeypatch):
    path, doc = _scan(tools, downloads)
    paths = _approve(tools, path, _all_ids(doc))
    with monkeypatch.context() as m:
        _lock(m, "0099")
        out = _tool(tools, "organizer_execute", **paths, execute=True)
    assert out["status"] == "success"
    # Still locked files are never touched; once free, a new scan moves it.
    assert (downloads / _name(doc, "0099")["original_name"]).exists()


def test_other_read_failures_still_refuse_the_whole_run(tools, downloads,
                                                       monkeypatch):
    """Only a permission/in-use error is per file. Any other read error
    keeps the old behaviour: the run is refused before any write."""
    before = _tree(downloads)
    path, doc = _scan(tools, downloads)
    paths = _approve(tools, path, _all_ids(doc))
    real = local_drive._sha256

    def broken(p):
        if "0099" in os.path.basename(str(p)):
            raise OSError(5, "I/O error")
        return real(p)
    monkeypatch.setattr(local_drive, "_sha256", broken)
    out = _tool(tools, "organizer_execute", **paths, execute=True)
    assert out["status"] == "error"
    assert "could not be read" in out["error"]
    assert _tree(downloads) == before


def _cli(args, env):
    return subprocess.run([sys.executable, os.path.join(REPO, "run_execute.py"),
                           *args], cwd=REPO, env=env, capture_output=True,
                          text=True, timeout=120)


def test_the_command_line_says_skipped_and_exits_1_when_partial(
        tools, downloads, monkeypatch, tmp_path):
    path, doc = _scan(tools, downloads)
    paths = _approve(tools, path, _all_ids(doc))
    locked = _name(doc, "0099")["original_name"]
    site = tmp_path / "site"
    site.mkdir()
    (site / "sitecustomize.py").write_text(
        "import os\n"
        "from hermes_organizer import local_drive\n"
        "_real = local_drive._sha256\n"
        "def _locked(p):\n"
        "    if '0099' in os.path.basename(str(p)):\n"
        "        raise PermissionError(13, 'in use', str(p))\n"
        "    return _real(p)\n"
        "local_drive._sha256 = _locked\n",
        encoding="utf-8")
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(site), REPO, env.get("PYTHONPATH", "")])
    base = ["--proposals", paths["proposals_path"],
            "--approvals", paths["approvals_path"]]
    dry = _cli(base, env)
    assert dry.returncode == 0, dry.stdout + dry.stderr
    assert f"SKIPPED (file is in use): {locked}" in dry.stdout
    # --yes stands in for the person at the terminal in this test.
    run = _cli([*base, "--execute", "--yes"], env)
    assert run.returncode == 1, run.stdout + run.stderr
    assert f"SKIPPED (file is in use): {locked}" in run.stdout
    assert "Executed 2 file(s)." in run.stdout
    assert "All executed files verified ok." in run.stdout
    assert "Partial: 1 approved file(s)" in run.stdout
    assert (downloads / locked).exists()
