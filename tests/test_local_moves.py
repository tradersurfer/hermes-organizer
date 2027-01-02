"""Real renames and moves in a folder on this computer.

These run on real files in a temporary folder. The rules under test: only
what was approved moves, nothing is ever overwritten or deleted, nothing
leaves the folder, and undo puts everything back.
"""
import json
import os
import shutil

import pytest

from hermes_organizer import execution as ex
from hermes_organizer import local_drive, workspace
from hermes_organizer.local_drive import LocalWriter
from hermes_organizer.proposals import load_proposals
from test_dashboard import _run, api, data_dir  # noqa: F401

from test_dashboard import MOCK_DIR  # noqa: E402


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    monkeypatch.delenv("ORGANIZER_DRIVE_CHANNEL", raising=False)


@pytest.fixture()
def tools(api, data_dir):  # noqa: F811
    return api._load_tools()[0]


@pytest.fixture()
def downloads(tmp_path_factory):
    folder = tmp_path_factory.mktemp("home") / "Downloads"
    folder.mkdir()
    for name in ("IMG_0042_receipt.png", "IMG_0043_invoice.png",
                 "IMG_0099_contract.png"):
        shutil.copy2(os.path.join(MOCK_DIR, name), folder / name)
    (folder / "notes.txt").write_text("not an image")
    return folder


def _tree(folder):
    return {str(p.relative_to(folder)).replace(os.sep, "/"): p.read_bytes()
            for p in folder.rglob("*") if p.is_file()}


def _scan(tools, folder):
    out = json.loads(tools.organizer_scan(
        {"folder": str(folder), "vision": "off"}))
    assert out["status"] == "success", out
    return out["proposals_path"], load_proposals(out["proposals_path"])


def _approve(tools, path, ids):
    out = json.loads(tools.organizer_approve({
        "proposals_path": path, "approved_file_ids": ids,
        "batch_proposals_path": path.replace("proposals-", "batch-"),
        "approvals_path": path.replace("proposals-", "ok-")}))
    assert out["status"] == "success", out
    return {k: out[k] for k in ("proposals_path", "approvals_path")}


def _all_ids(doc):
    return [e["file_id"] for e in doc["proposals"] if e["proposed_filename"]]


def _tool(tools, name, **args):
    kwargs = {}
    if (name in ("organizer_execute", "organizer_rollback")
            and args.get("execute") is True):
        in_hermes = False
        try:
            in_hermes = bool(tools.settings.bound()) or bool(tools.in_hermes())
        except Exception:
            in_hermes = False
        if not in_hermes:
            # Tests stand in for a person confirming a command-line run.
            kwargs["human_confirmed"] = True
    return json.loads(getattr(tools, name)(args, **kwargs))


def test_the_whole_loop_on_real_files(tools, downloads):
    before = _tree(downloads)
    path, doc = _scan(tools, downloads)
    assert _tree(downloads) == before, "a scan changes nothing"
    paths = _approve(tools, path, _all_ids(doc))
    plan = _tool(tools, "organizer_execute", **paths)
    assert plan["refused"] == [] and len(plan["steps"]) == 3
    assert _tree(downloads) == before, "neither does a preview"
    out = _tool(tools, "organizer_execute", **paths, execute=True)
    assert out["status"] == "success", out
    assert all(v["ok"] for v in out["verification"])
    after = _tree(downloads)
    assert sorted(after.values()) == sorted(before.values())
    assert "Finance/Receipts/2026/2026-10-12_Receipt_CORNER_MARKET.png" in after
    assert "notes.txt" in after and len(after) == 4
    check = _tool(tools, "organizer_verify", log_path=out["log_path"])
    assert (check["verified_ok"], check["total"]) == (3, 3)
    back = _tool(tools, "organizer_rollback", log_path=out["log_path"],
                 execute=True)
    assert back["status"] == "success" and len(back["restored"]) == 3
    assert _tree(downloads) == before


def test_only_the_approved_file_moves(tools, downloads):
    before = _tree(downloads)
    path, doc = _scan(tools, downloads)
    one = _all_ids(doc)[0]
    out = _tool(tools, "organizer_execute", **_approve(tools, path, [one]),
                execute=True)
    assert len(out["executed"]) == 1
    assert len(set(before) - set(_tree(downloads))) == 1


@pytest.mark.parametrize("swap", ["edited", "replaced", "gone", "moved"])
def test_a_file_that_is_not_the_one_you_approved_stays_put(
        tools, downloads, swap):
    path, doc = _scan(tools, downloads)
    entry = next(e for e in doc["proposals"] if "0042" in e["original_name"])
    paths = _approve(tools, path, [entry["file_id"]])
    target = downloads / entry["original_name"]
    stat = target.stat()
    if swap == "edited":
        target.write_bytes(target.read_bytes() + b"x")
    elif swap == "replaced":
        # Same name, size and date, different picture.
        data = bytearray(target.read_bytes())
        data[-20] ^= 1
        target.write_bytes(bytes(data))
        os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    elif swap == "gone":
        target.unlink()
    else:
        target.rename(downloads / "elsewhere.png")
    now = _tree(downloads)
    out = _tool(tools, "organizer_execute", **paths, execute=True)
    assert out["status"] == "error" and out.get("executed", []) == []
    assert _tree(downloads) == now


def test_nothing_is_ever_overwritten(tools, downloads):
    path, doc = _scan(tools, downloads)
    entry = next(e for e in doc["proposals"] if "0042" in e["original_name"])
    paths = _approve(tools, path, [entry["file_id"]])
    taken = downloads / entry["target_folder_path"].strip("/") / entry["proposed_filename"]
    taken.parent.mkdir(parents=True)
    taken.write_text("someone else's file")
    now = _tree(downloads)
    assert _tool(tools, "organizer_execute", **paths, execute=True)["status"] == "error"
    assert _tree(downloads) == now

    # Even when it appears at the very last moment, past every check.
    drive = LocalWriter(str(downloads))
    with pytest.raises(ex.ExecutionError, match="already"):
        drive.update_file(entry["file_id"], name=entry["proposed_filename"],
                          add_parents=[local_drive.folder_id(
                              entry["target_folder_path"].strip("/"))],
                          remove_parents=["root"])
    assert _tree(downloads) == now


def test_undo_does_not_overwrite_a_newer_file(tools, downloads):
    path, doc = _scan(tools, downloads)
    out = _tool(tools, "organizer_execute",
                **_approve(tools, path, _all_ids(doc)), execute=True)
    # The old name is in use again: a new download, say.
    (downloads / "IMG_0043_invoice.png").write_text("new download")
    back = _tool(tools, "organizer_rollback", log_path=out["log_path"],
                 execute=True)
    assert len(back["restored"]) == 2 and len(back["failed"]) == 1
    assert "already" in back["failed"][0]["reason"]
    assert (downloads / "IMG_0043_invoice.png").read_text() == "new download"
    (downloads / "IMG_0043_invoice.png").rename(downloads / "mine.png")
    again = _tool(tools, "organizer_rollback", log_path=out["log_path"],
                  execute=True)
    assert len(again["restored"]) == 1, "the rest can still be undone"


def test_a_move_cut_off_before_it_was_noted_is_not_lost(
        tools, downloads, monkeypatch):
    """The rename happened, then the power went: the file must still be found."""
    path, doc = _scan(tools, downloads)
    entry = doc["proposals"][0]
    drive = LocalWriter(str(downloads))
    real, saves = workspace.write_json, []

    def dies_after_rename(where, what):
        saves.append(where)
        if len(saves) == 2:
            raise OSError("power cut")
        return real(where, what)
    monkeypatch.setattr(workspace, "write_json", dies_after_rename)
    with pytest.raises(Exception):
        drive.update_file(entry["file_id"], name="new name.png")
    monkeypatch.setattr(workspace, "write_json", real)
    assert (downloads / "new name.png").exists()
    fresh = LocalWriter(str(downloads))
    assert fresh.get_file(entry["file_id"])["name"] == "new name.png"
    fresh.update_file(entry["file_id"], name=entry["original_name"])
    assert (downloads / entry["original_name"]).exists()


@pytest.mark.parametrize("name", [
    "../out.png", "a/b.png", "a\\b.png", "..", ".", "", "CON.png", "x:y.png",
    "tail. ", "nul", "a\x00b.png"])
def test_names_that_could_leave_the_folder_are_refused(tools, downloads, name):
    path, doc = _scan(tools, downloads)
    before = _tree(downloads)
    drive = LocalWriter(str(downloads))
    with pytest.raises(ex.ExecutionError):
        drive.update_file(doc["proposals"][0]["file_id"], name=name)
    with pytest.raises(ex.ExecutionError):
        drive.create_folder(name, "root")
    assert _tree(downloads) == before


def test_a_link_cannot_carry_a_file_out_of_the_folder(
        tools, downloads, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside")
    try:
        os.symlink(outside, downloads / "Finance", target_is_directory=True)
    except OSError:
        pytest.skip("links need extra rights here")
    path, doc = _scan(tools, downloads)
    entry = next(e for e in doc["proposals"] if "0042" in e["original_name"])
    out = _tool(tools, "organizer_execute",
                **_approve(tools, path, [entry["file_id"]]), execute=True)
    assert out["status"] == "error"
    assert list(outside.iterdir()) == []


def test_a_linked_image_is_not_offered_for_moving(tools, downloads, tmp_path_factory):
    real = tmp_path_factory.mktemp("photos") / "IMG_1_receipt.png"
    shutil.copy2(downloads / "IMG_0042_receipt.png", real)
    try:
        os.symlink(real, downloads / "IMG_9999_receipt.png")
    except OSError:
        pytest.skip("links need extra rights here")
    _path, doc = _scan(tools, downloads)
    assert "IMG_9999_receipt.png" not in {
        e["original_name"] for e in doc["proposals"]}


def test_system_folders_are_look_but_do_not_touch(monkeypatch, tmp_path):
    if os.name == "nt":
        root = os.environ.get("SystemDrive", "C:") + "\\"
        assert local_drive.why_not(root)
        system = os.environ.get("SystemRoot")
        if system:
            assert local_drive.why_not(system)
    else:
        assert local_drive.why_not("/") and local_drive.why_not("/etc")
        assert local_drive.why_not("/usr/share")
    home = tmp_path / "hermes"
    (home / "plugins").mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    assert local_drive.why_not(str(home / "plugins"))
    assert local_drive.why_not(str(home))
    assert local_drive.why_not(str(tmp_path)) is None


def test_drive_and_computer_runs_never_share_a_log(tools, downloads, data_dir):  # noqa: F811
    path, doc = _scan(tools, downloads)
    ids = _all_ids(doc)
    drive_log = data_dir / "execution-log.jsonl"
    drive_log.write_text(json.dumps({
        "file_id": "abc", "original_name": "x", "original_parent_ids": ["p"],
        "new_name": "y", "new_parent_ids": ["q"], "proposal_hash": "h",
        "timestamp": "1"}) + "\n")
    before = _tree(downloads)
    out = _tool(tools, "organizer_execute", **_approve(tools, path, ids[:1]),
                log_path=str(drive_log), execute=True)
    assert out["status"] == "error" and "another log" in out["error"]
    assert _tree(downloads) == before
    out = _tool(tools, "organizer_execute", **_approve(tools, path, ids[:1]),
                execute=True)
    assert out["status"] == "success" and out["log_path"] != str(drive_log)


def test_a_computer_approval_does_nothing_in_another_folder(
        tools, downloads, tmp_path_factory):
    path, doc = _scan(tools, downloads)
    paths = _approve(tools, path, _all_ids(doc))
    twin = tmp_path_factory.mktemp("twin")
    for f in downloads.glob("*.png"):
        shutil.copy2(f, twin / f.name)
    for p in paths.values():
        d = json.load(open(p))
        d["store"]["root"] = str(twin)
        json.dump(d, open(p, "w"))
    before = _tree(twin)
    assert _tool(tools, "organizer_execute", **paths, execute=True)["status"] == "error"
    assert _tree(twin) == before


def test_not_while_the_demo_is_on(api, tools, downloads):  # noqa: F811
    path, doc = _scan(tools, downloads)
    paths = _approve(tools, path, _all_ids(doc))
    before = _tree(downloads)
    _run(api.post_demo({"on": True}))
    for name, args in (("organizer_scan", {"folder": str(downloads)}),
                       ("organizer_execute", {**paths, "execute": True})):
        out = _tool(tools, name, **args)
        assert out["status"] == "error" and "demo" in out["error"].lower()
    assert _tree(downloads) == before


def test_the_pane_runs_it_and_says_computer_not_drive(api, tools, downloads):  # noqa: F811
    _scan(tools, downloads)
    board = _run(api.get_board())
    assert board["place"] == "computer"
    picks = [r["file_id"] for r in board["rows"]][:2]
    batch = _run(api.post_approve({"proposals_file": board["file"],
                                   "approved_file_ids": picks}))
    out = _run(api.post_execute({
        "proposals_file": batch["proposals_file"],
        "approvals_file": batch["approvals_file"], "execute": True}))
    assert out["status"] == "success", out
    board = _run(api.get_board())
    assert board["undoable"] == 2 and board["counts"]["verified"] == 2
    check = _run(api.get_verify(board["log_file"]))
    assert check["verified_ok"] == 2
    back = _run(api.post_rollback({"log_file": board["log_file"], "execute": True}))
    assert len(back["restored"]) == 2


def test_a_denied_rename_stops_the_run_and_the_rest_can_be_undone(
        tools, downloads, monkeypatch):
    """A plain "access denied" can be the whole folder, so the run stops.
    A file that is only open elsewhere is skipped: see
    test_locked_file_partial.py."""
    before = _tree(downloads)
    path, doc = _scan(tools, downloads)
    paths = _approve(tools, path, _all_ids(doc))
    real = local_drive._rename_exclusive

    def busy(src, dst):
        if "0099" in str(src):
            raise PermissionError(13, "in use")
        return real(src, dst)
    monkeypatch.setattr(local_drive, "_rename_exclusive", busy)
    out = _tool(tools, "organizer_execute", **paths, execute=True)
    assert out["status"] == "error" and "another program" in out["error"]
    monkeypatch.setattr(local_drive, "_rename_exclusive", real)
    log = _run_log(tools)
    back = _tool(tools, "organizer_rollback", log_path=log, execute=True)
    assert back["status"] == "success"
    assert _tree(downloads) == before


def _run_log(tools):
    folder = tools.workspace.data_dir()
    return os.path.join(folder, next(
        n for n in os.listdir(folder) if n.startswith("execution-log-")))


def test_there_is_no_delete_in_the_local_channel():
    import inspect
    src = inspect.getsource(local_drive)
    for word in ("remove(", "rmdir", "rmtree", "os.replace", "shutil"):
        assert word not in src
    # unlink is only the second half of an exclusive rename: the new name
    # is created first, then the old name is dropped. Nothing else unlinks.
    assert src.count("unlink") == 2
    assert "os.link(source, target)" in src



def test_a_demo_set_from_outside_also_keeps_off_real_files(
        tools, downloads, monkeypatch):
    path, doc = _scan(tools, downloads)
    paths = _approve(tools, path, _all_ids(doc))
    before = _tree(downloads)
    monkeypatch.setenv("ORGANIZER_DRIVE_CHANNEL", "demo")
    out = _tool(tools, "organizer_execute", **paths, execute=True)
    assert out["status"] == "error" and "demo" in out["error"]
    assert _tree(downloads) == before


def test_a_second_download_of_a_moved_file_is_its_own_file(tools, downloads):
    """Same name, same contents, after the first one moved. Undo must put
    the first back without touching the second."""
    path, doc = _scan(tools, downloads)
    entry = next(e for e in doc["proposals"] if "0042" in e["original_name"])
    out = _tool(tools, "organizer_execute",
                **_approve(tools, path, [entry["file_id"]]), execute=True)
    shutil.copy2(os.path.join(MOCK_DIR, entry["original_name"]), downloads)
    _path, again = _scan(tools, downloads)
    second = next(e for e in again["proposals"]
                  if "0042" in e["original_name"])
    assert second["file_id"] != entry["file_id"]
    assert second["proposed_filename"] != entry["proposed_filename"], \
        "the name in the target folder is taken"
    check = _tool(tools, "organizer_verify", log_path=out["log_path"])
    assert check["verified_ok"] == 1


def test_the_pane_shows_the_log_that_belongs_to_the_scan(
        api, tools, downloads, data_dir):  # noqa: F811
    """A newer Drive log must not turn Undo on Downloads into undo on Drive."""
    path, doc = _scan(tools, downloads)
    out = _tool(tools, "organizer_execute",
                **_approve(tools, path, _all_ids(doc)), execute=True)
    newer = data_dir / "execution-log.jsonl"
    newer.write_text(json.dumps({"file_id": "abc", "new_name": "y"}) + "\n")
    os.utime(newer, (2_000_000_000, 2_000_000_000))
    board = _run(api.get_board())
    assert board["log_file"] == os.path.basename(out["log_path"])


def test_the_command_line_moves_and_undoes(downloads, tmp_path):
    import subprocess
    import sys
    repo = os.path.dirname(MOCK_DIR)
    env = {**os.environ, "ORGANIZER_DATA_DIR": str(tmp_path)}

    def run(script, *args, ok=0):
        proc = subprocess.run(
            [sys.executable, os.path.join(repo, script), *args],
            capture_output=True, text=True, cwd=tmp_path, env=env)
        assert proc.returncode == ok, proc.stdout + proc.stderr
        return proc.stdout

    before = _tree(downloads)
    run("run_scan.py", "--dir", str(downloads), "--vision", "off",
        "--report", "scan.json", "--proposals", "p.json",
        "--audit-log", "audit.jsonl")
    doc = json.loads((tmp_path / "p.json").read_text())
    for e in doc["proposals"]:
        e["approved"] = True
    (tmp_path / "a.json").write_text(json.dumps(doc))
    files = ("--proposals", "p.json", "--approvals", "a.json")
    run("run_execute.py", *files)
    assert _tree(downloads) == before
    run("run_execute.py", *files, "--execute", "--yes")
    assert len(set(before) & set(_tree(downloads))) == 1  # notes.txt
    [log] = tmp_path.glob("execution-log-local-*.jsonl")
    assert "3/3 verified ok" in run("run_execute.py", "--verify", str(log))
    run("run_execute.py", "--rollback", str(log), "--execute", "--yes")
    assert _tree(downloads) == before


# --- the pane's own scan button


def _scan_button(api_mod, monkeypatch, home):
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))

    async def press():
        out = await api_mod.post_scan({"where": "downloads"})
        if api_mod._PANE_SCAN is not None:
            await api_mod._PANE_SCAN
        return out
    api_mod._PANE_SCAN = None
    return _run(press())


def test_the_pane_scans_downloads_with_one_click(
        api, tools, downloads, monkeypatch):  # noqa: F811
    before = _tree(downloads)
    out = _scan_button(api, monkeypatch, downloads.parent)
    assert out["status"] == "success", out
    board = _run(api.get_board())
    assert board["place"] == "computer" and len(board["rows"]) == 3
    assert _tree(downloads) == before


def test_the_scan_button_says_when_there_is_no_downloads_folder(
        api, tools, data_dir, tmp_path_factory, monkeypatch):  # noqa: F811
    out = _scan_button(api, monkeypatch, tmp_path_factory.mktemp("bare"))
    assert out["status"] == "error" and "Downloads" in out["error"]


def test_the_scan_button_takes_no_other_folder(api, data_dir):  # noqa: F811
    for body in ({"where": "/etc"}, {"folder": "/etc"}, {}, None):
        assert _run(api.post_scan(body))["status"] == "error"


def test_a_limit_takes_the_newest_files(tools, downloads):
    for age, name in enumerate(("IMG_0099_contract.png",
                                "IMG_0042_receipt.png",
                                "IMG_0043_invoice.png")):
        os.utime(downloads / name, (1_700_000_000 - age, 1_700_000_000 - age))
    out = json.loads(tools.organizer_scan(
        {"folder": str(downloads), "vision": "off", "limit": 2}))
    assert {r["metadata"]["original_name"] for r in out["results"]} == {
        "IMG_0099_contract.png", "IMG_0042_receipt.png"}
    assert out["not_scanned"] == 1


# --- said out loud, not typed


@pytest.mark.parametrize("said", [
    "Downloads", "downloads", "my downloads", "My Downloads folder",
    "the downloads folder"])
def test_a_folder_can_be_named_the_way_people_say_it(
        tools, downloads, monkeypatch, said):
    monkeypatch.setenv("HOME", str(downloads.parent))
    monkeypatch.setenv("USERPROFILE", str(downloads.parent))
    out = json.loads(tools.organizer_scan({"folder": said, "vision": "off"}))
    assert out["status"] == "success", out
    assert out["files_scanned"] == 3
    assert str(downloads) in out["source"]


def test_a_misheard_folder_says_what_would_work(tools, downloads, monkeypatch):
    monkeypatch.setenv("HOME", str(downloads.parent))
    monkeypatch.setenv("USERPROFILE", str(downloads.parent))
    out = json.loads(tools.organizer_scan({"folder": "dry", "vision": "off"}))
    assert out["status"] == "error" and "Downloads" in out["error"]


def test_a_real_path_still_means_that_path(tools, downloads, monkeypatch):
    monkeypatch.setenv("HOME", "/nowhere")
    out = json.loads(tools.organizer_scan(
        {"folder": str(downloads), "vision": "off"}))
    assert out["files_scanned"] == 3


def test_the_tools_can_be_found_by_plain_words(tools):
    """Hermes picks a tool by its description, so it has to hold the words
    people say. Nobody should need a command."""
    from hermes_plugin import schemas
    text = schemas.ORGANIZER_SCAN["description"].lower()
    for words in ("clean up", "organize", "rename", "downloads",
                  "screenshots", "drive"):
        assert words in text
    assert "undo" in schemas.ORGANIZER_ROLLBACK["description"].lower()


def test_a_file_saved_in_the_evening_keeps_that_days_date(
        tools, downloads, monkeypatch):
    """8 PM in New York is already tomorrow in UTC."""
    import time
    if not hasattr(time, "tzset"):
        pytest.skip("the time zone cannot be changed here")
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    try:
        photo = downloads / "IMG_0103_product.png"
        shutil.copy2(os.path.join(MOCK_DIR, photo.name), photo)
        evening = 1_797_987_600  # 2026-12-22, 8:00 PM in New York
        os.utime(photo, (evening, evening))
        _path, doc = _scan(tools, downloads)
        entry = next(e for e in doc["proposals"]
                     if e["original_name"] == photo.name)
        assert entry["proposed_filename"].startswith("2026-12-22_")
    finally:
        monkeypatch.undo()
        time.tzset()
