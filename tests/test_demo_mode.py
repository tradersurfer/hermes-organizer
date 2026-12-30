"""The pane's "Try the demo" button: a practice Drive that can never mix
with the real one."""
import asyncio
import json
import os
import time

import pytest

from hermes_organizer import drive_channel, indexer, workspace
from hermes_organizer.errors import DriveCliError
from test_dashboard import _pane_source, _run, api, data_dir  # noqa: F401


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    monkeypatch.delenv("ORGANIZER_DRIVE_CHANNEL", raising=False)


@pytest.fixture()
def tools(api, data_dir):  # noqa: F811
    return api._load_tools()[0]


def _board(api):
    return _run(api.get_board())


def _start(api):
    async def go():
        out = await api.post_demo({"on": True})
        while api._DEMO_SCAN is not None and not api._DEMO_SCAN.done():
            await asyncio.sleep(0.05)
        return out
    return _run(go())


def test_one_click_gives_a_scanned_demo(api, data_dir, tools):  # noqa: F811
    (data_dir / "proposals-real.json").write_text('{"proposals": []}')
    before = sorted(p.name for p in data_dir.iterdir())
    out = _start(api)
    assert out["status"] == "success", out
    board = _board(api)
    assert (board["channel"], board["demo"]) == ("demo", True)
    assert board["counts"]["proposed"] == 10
    # The real files are all still there, untouched and out of the demo.
    assert set(before) <= {p.name for p in data_dir.iterdir()}
    assert "proposals-real.json" not in board["proposals_files"]


def test_leaving_goes_back_to_the_real_files(api, data_dir, tools):  # noqa: F811
    (data_dir / "proposals-real.json").write_text('{"proposals": []}')
    _start(api)
    demo_folder = workspace.data_dir()
    assert _run(api.post_demo({"on": False}))["status"] == "success"
    board = _board(api)
    assert board["demo"] is False and board["channel"] != "demo"
    assert board["file"] == "proposals-real.json"
    assert os.path.isdir(demo_folder), "nothing is deleted"
    # Starting again gives a fresh one, not the old one half done.
    _start(api)
    assert workspace.data_dir() != demo_folder


def test_the_whole_loop_works_in_the_demo(api, data_dir, tools):  # noqa: F811
    _start(api)
    board = _board(api)
    picks = [r["file_id"] for r in board["rows"]][:3]
    batch = _run(api.post_approve({"proposals_file": board["file"],
                                   "approved_file_ids": picks}))
    args = {k: batch[k] for k in ("proposals_file", "approvals_file")}
    started = time.monotonic()
    out = _run(api.post_execute({**args, "execute": True}))
    assert out["status"] == "success", out
    assert len(out["executed"]) == 3 and all(v["ok"] for v in out["verification"])
    assert time.monotonic() - started < 5, "a pretend Drive needs no pauses"
    back = _run(api.post_rollback({"log_file": _board(api)["log_file"],
                                   "execute": True}))
    assert len(back["restored"]) == 3


def test_a_demo_approval_does_nothing_on_the_real_drive(  # noqa: F811
        api, data_dir, tools, monkeypatch):
    _start(api)
    board = _board(api)
    out = json.loads(tools.organizer_approve({
        "proposals_path": os.path.join(workspace.data_dir(), board["file"]),
        "approved_file_ids": [board["rows"][0]["file_id"]],
        "approvals_path": str(data_dir / "a.json"), "note": "x"}))
    proposals = os.path.join(workspace.data_dir(), board["file"])
    _run(api.post_demo({"on": False}))
    calls = []

    def real(args, timeout=0):
        calls.append(args[1])
        raise DriveCliError("404 notFound: File not found")
    monkeypatch.setattr(drive_channel, "_hermes_call", real)
    monkeypatch.setattr(drive_channel, "channel_name", lambda: "hermes")
    out = json.loads(tools.organizer_execute({
        "proposals_path": proposals, "approvals_path": out["approvals_path"],
        "execute": True}, human_confirmed=True))
    assert out["status"] == "error" and out.get("executed", []) == []
    assert not set(calls) & {"update", "create"}


def test_the_switch_waits_for_a_run_to_finish(api, data_dir, tools):  # noqa: F811
    assert api._RUN_LOCK.acquire(blocking=False)
    try:
        out = _run(api.post_demo({"on": True}))
    finally:
        api._RUN_LOCK.release()
    assert out["status"] == "error" and not workspace.demo_on()
    # A run started from chat holds no lock here, but it reports itself.
    live = workspace.Activity("execute")
    live.update(done=1, total=5, current="x.png")
    out = _run(api.post_demo({"on": True}))
    assert out["status"] == "error" and not workspace.demo_on()


@pytest.mark.parametrize("bad", ["true", 1, None, "yes"])
def test_only_a_real_true_or_false_switches(api, data_dir, tools, bad):  # noqa: F811
    assert _run(api.post_demo({"on": bad}))["status"] == "error"
    assert not workspace.demo_on()


def test_the_agent_is_told_it_is_a_demo(api, data_dir, tools):  # noqa: F811
    _start(api)
    out = json.loads(tools.organizer_scan(
        {"drive_folder_id": "demo-inbox", "vision": "off", "limit": 1}))
    assert "demo" in out["demo_drive"].lower()
    _run(api.post_demo({"on": False}))
    assert "demo_drive" not in json.loads(tools._ok({}))


def test_a_broken_switch_file_means_the_real_drive(data_dir):  # noqa: F811
    for text in ("", "[]", '{"on": true}', '{"on": true, "folder": "../up"}',
                 '{"on": true, "folder": "demo-missing"}'):
        (data_dir / workspace.DEMO_FILE).write_text(text)
        assert not workspace.demo_on()
        assert workspace.data_dir() == str(data_dir)


def test_real_drive_still_waits_between_calls(monkeypatch):
    slept = []
    monkeypatch.setattr(indexer.time, "sleep", slept.append)
    limiter = indexer.RateLimiter()
    limiter.wait()
    limiter.wait()
    assert slept


def test_the_pane_offers_the_demo_and_a_way_out():
    src = _pane_source()
    assert "Try the demo" in src and "Leave the demo" in src
    assert "'/demo'" in src


def test_install_line_works_in_the_desktop_app_too():
    """Desktop's installer reads owner/repo/folder, not owner/repo#folder."""
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    for name in ("README.md", "hermes-plugin/README.md", "docs/DESKTOP_SMOKE.md"):
        text = (root / name).read_text("utf-8")
        assert "tradersurfer/hermes-organizer/hermes-plugin" in text
        assert "hermes-organizer#hermes-plugin" not in text
