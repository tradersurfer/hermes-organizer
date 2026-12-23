"""The dashboard backend under real use: partial approvals, two clicks at
once, live progress, and staying out of the gateway's way."""
import asyncio
import json
import os
import threading

import pytest

from hermes_organizer import board, workspace
from hermes_organizer import execution as ex
from test_dashboard import (  # noqa: F401
    _FakeWebSocket,
    _seed_proposals,
    api,
    data_dir,
)
from test_plugin import _fake_drive


@pytest.fixture()
def seeded(api, data_dir, tmp_path, monkeypatch):  # noqa: F811
    """Two proposals on a fake Drive. Returns (api, fake, name, ids)."""
    name, ids = _seed_proposals(api, tmp_path)
    assert len(ids) == 2
    doc = json.loads((tmp_path / name).read_text())
    fake = _fake_drive(monkeypatch, [{
        "id": e["file_id"], "name": e["original_name"],
        "mimeType": "image/png", "parents": ["demo-src"],
    } for e in doc["proposals"]])
    # One request a second is for real Drive.
    monkeypatch.setattr(ex.RateLimiter, "wait", lambda self: None)
    return api, fake, name, ids


def _run(coro):
    return asyncio.run(coro)


def _approve(api_mod, name, ids):
    out = _run(api_mod.post_approve({"proposals_file": name,
                                     "approved_file_ids": ids}))
    assert out["status"] == "success", out
    return {"proposals_file": out["proposals_file"],
            "approvals_file": out["approvals_file"]}


def _status(api_mod):
    out = _run(api_mod.get_board())
    assert out["status"] == "success", out
    return {r["file_id"]: r["status"] for r in out["rows"]}, out


def test_part_of_a_scan_can_be_approved_and_run(seeded):
    api_mod, fake, name, ids = seeded
    batch = _approve(api_mod, name, ids[:1])
    statuses, view = _status(api_mod)
    assert statuses == {ids[0]: "approved", ids[1]: "proposed"}
    assert view["file"] == name  # the batch does not replace the scan
    assert [b["waiting"] for b in view["batches"]] == [1]
    out = _run(api_mod.post_execute({**batch, "execute": True}))
    assert out["status"] == "success", out
    assert [r["file_id"] for r in out["executed"]] == ids[:1]
    assert fake.state[ids[1]]["parents"] == ["demo-src"]
    statuses, view = _status(api_mod)
    assert statuses == {ids[0]: "verified", ids[1]: "proposed"}
    assert (view["batches"], view["undoable"]) == ([], 1)


def test_undo_uses_up_the_approval(seeded):
    api_mod, _fake, name, ids = seeded
    batch = _approve(api_mod, name, ids[:1])
    _run(api_mod.post_execute({**batch, "execute": True}))
    log = {"log_file": "execution-log.jsonl"}
    assert _run(api_mod.post_rollback({**log, "execute": True}))[
        "status"] == "success"
    statuses, view = _status(api_mod)
    assert statuses[ids[0]] == "restored"
    # The old approval is not offered again: undo was the owner's last word.
    assert view["batches"] == [] and view["undoable"] == 0
    _approve(api_mod, name, ids[:1])
    statuses, view = _status(api_mod)
    assert statuses[ids[0]] == "approved"
    assert len(view["batches"]) == 1


def test_two_executes_at_once_do_not_share_authorization(
        seeded, monkeypatch):
    """Tier 2 item 10. The first run is held mid-write while a second
    arrives: it is turned away, and no token is minted for it."""
    api_mod, fake, name, ids = seeded
    first = _approve(api_mod, name, ids[:1])
    second = _approve(api_mod, name, ids[1:])
    minted = []
    real_mint = ex.mint_write_token
    monkeypatch.setattr(ex, "mint_write_token",
                        lambda covers: minted.append(real_mint(covers)) or minted[-1])
    writing, release = threading.Event(), threading.Event()
    real_update = ex.DriveWriter.update_file

    def held(self, *args, **kwargs):
        writing.set()
        assert release.wait(20)
        return real_update(self, *args, **kwargs)

    monkeypatch.setattr(ex.DriveWriter, "update_file", held)

    async def both():
        running = asyncio.create_task(
            api_mod.post_execute({**first, "execute": True}))
        assert await asyncio.to_thread(writing.wait, 20)
        refused = await api_mod.post_execute({**second, "execute": True})
        undo = await api_mod.post_rollback(
            {"log_file": "execution-log.jsonl", "execute": True})
        busy = (await api_mod.get_board())["busy"]
        release.set()
        return await running, refused, undo, busy

    done, refused, undo, busy = _run(both())
    assert done["status"] == "success"
    assert refused["status"] == undo["status"] == "error"
    assert "still going" in refused["error"]
    assert busy is True
    assert len(minted) == 1 and minted[0].spent
    assert fake.state[ids[1]]["parents"] == ["demo-src"]
    # Not lost: it runs once the first is done.
    monkeypatch.setattr(ex.DriveWriter, "update_file", real_update)
    assert _run(api_mod.post_execute({**second, "execute": True}))[
        "status"] == "success"
    assert len(minted) == 2 and minted[0] is not minted[1]


def test_a_long_run_does_not_block_the_gateway(seeded, monkeypatch):
    api_mod, _fake, name, ids = seeded
    batch = _approve(api_mod, name, ids[:1])
    started, release = threading.Event(), threading.Event()
    real_plan = ex.plan

    def slow_plan(*args, **kwargs):
        started.set()
        assert release.wait(20)
        return real_plan(*args, **kwargs)

    monkeypatch.setattr(ex, "plan", slow_plan)

    async def scenario():
        planning = asyncio.create_task(api_mod.post_plan(batch))
        # The loop must keep running while the handler works. If it were
        # blocked, this wait could never be reached.
        while not started.is_set():
            await asyncio.sleep(0.01)
        state = await asyncio.wait_for(api_mod.get_state(), 10)
        release.set()
        return state, await planning

    state, planned = _run(scenario())
    assert state["status"] == planned["status"] == "success"


@pytest.mark.parametrize("value", ["true", "false", 1, "yes", None, []])
def test_only_a_real_true_executes(seeded, value):
    api_mod, fake, name, ids = seeded
    batch = _approve(api_mod, name, ids[:1])
    assert _run(api_mod.post_execute({**batch, "execute": value}))[
        "status"] == "error"
    assert _run(api_mod.post_rollback(
        {"log_file": "execution-log.jsonl", "execute": value}))[
        "status"] == "error"
    assert fake.writes == []


def test_a_stopped_run_says_how_far_it_got(seeded, monkeypatch):
    api_mod, _fake, name, ids = seeded
    batch = _approve(api_mod, name, ids)
    real, calls = ex.DriveWriter.update_file, []

    def fail_second(self, *args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise ex.ExecutionError("Drive write failed")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(ex.DriveWriter, "update_file", fail_second)
    out = _run(api_mod.post_execute({**batch, "execute": True}))
    assert (out["status"], out["executed_count"]) == ("error", 1)
    statuses, view = _status(api_mod)
    assert sorted(statuses.values()) == ["approved", "moved"]
    assert view["activity"]["phase"] == "failed"
    assert "Stopped after 1 file(s)" in view["activity"]["note"]


def test_batch_paths_cannot_overwrite_the_scan(seeded, tmp_path):
    api_mod, _fake, name, ids = seeded
    tools = api_mod._load_tools()[0]
    before = (tmp_path / name).read_bytes()
    path = str(tmp_path / name)
    for args in ({"approvals_path": path},
                 {"approvals_path": str(tmp_path / "a.json"),
                  "batch_proposals_path": path}):
        out = json.loads(tools.organizer_approve(
            {"proposals_path": path, "approved_file_ids": ids[:1], **args}))
        assert out["status"] == "error"
    assert (tmp_path / name).read_bytes() == before


def test_the_agent_cannot_sign_as_the_page(seeded, tmp_path):
    api_mod, _fake, name, ids = seeded
    tools = api_mod._load_tools()[0]
    tools.organizer_approve({
        "proposals_path": str(tmp_path / name),
        "approvals_path": str(tmp_path / "x-approvals.json"),
        "approved_file_ids": ids[:1], "recorded_by": "Organizer page"})
    doc = json.loads((tmp_path / "x-approvals.json").read_text())
    assert "in chat" in doc["approval_source"]["recorded_by"]
    batch = _approve(api_mod, name, ids[:1])
    doc = json.loads((tmp_path / batch["approvals_file"]).read_text())
    assert "Organizer page" in doc["approval_source"]["recorded_by"]


def test_socket_pushes_when_a_file_changes(api, data_dir, monkeypatch):  # noqa: F811
    monkeypatch.setattr(api, "_WATCH_SECONDS", 0.02)

    class Socket(_FakeWebSocket):
        async def receive_text(self):
            await asyncio.sleep(30)

    async def scenario():
        ws = Socket([])
        task = asyncio.create_task(api.events(ws))
        while not ws.sent:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.1)
        quiet = len(ws.sent)
        workspace.Activity("scan").update(done=1, total=2)
        for _ in range(300):
            if len(ws.sent) > quiet:
                break
            await asyncio.sleep(0.01)
        task.cancel()
        return quiet, len(ws.sent)

    quiet, after = _run(scenario())
    assert quiet == 1  # nothing changed, nothing sent
    assert after >= 2


def test_board_says_when_drive_does_not_match():
    doc = {"proposals": [{"file_id": "f", "proposal_hash": "h",
                          "proposed_filename": "a.jpg"}]}
    log = [{"file_id": "f", "proposal_hash": "h", "timestamp": "1"},
           {"action": "verified", "verified_file_id": "f", "ok": False}]
    assert board.build_board(doc, [], [log])["counts"]["mismatch"] == 1


def test_pane_offers_no_way_to_approve_everything():
    """Approval is per file, on every surface."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for folder, _dirs, names in os.walk(os.path.join(root, "hermes-plugin")):
        for name in names:
            if name.endswith((".py", ".js")):
                with open(os.path.join(folder, name), encoding="utf-8") as fh:
                    source = fh.read().lower()
                for phrase in ("approve_all", "approveall", "select all"):
                    assert phrase not in source, (name, phrase)


@pytest.mark.parametrize("bad", ["../secret.json", "sub/../../secret.json",
                                 "link/secret.json"])
def test_files_outside_the_data_folder_stay_unread(api, tmp_path,  # noqa: F811
                                                   monkeypatch, bad):
    """The file exists and is valid, so only the path guard stops it."""
    data = tmp_path / "data"
    (data / "sub").mkdir(parents=True)
    (tmp_path / "secret.json").write_text('{"proposals": [], "pin": "4417"}')
    try:
        (data / "link").symlink_to(tmp_path, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are not available")
    monkeypatch.setenv("ORGANIZER_DATA_DIR", str(data))
    for call in (api.get_proposals(bad), api.get_approvals(bad),
                 api.get_log(bad), api.get_board(bad)):
        out = _run(call)
        assert out["status"] == "error"
        assert "4417" not in json.dumps(out)
        assert "outside the data directory" in out["error"]


@pytest.mark.parametrize("value", ["true", "false", 1])
def test_the_tools_too_execute_only_on_a_real_true(seeded, tmp_path, value):
    api_mod, fake, name, ids = seeded
    batch = _approve(api_mod, name, ids[:1])
    tools = api_mod._load_tools()[0]
    out = json.loads(tools.organizer_execute({
        "proposals_path": str(tmp_path / batch["proposals_file"]),
        "approvals_path": str(tmp_path / batch["approvals_file"]),
        "execute": value}))
    assert "must be true or false" in out["error"]
    out = json.loads(tools.organizer_rollback(
        {"log_path": str(tmp_path / "log.jsonl"), "execute": value}))
    assert "must be true or false" in out["error"]
    assert fake.writes == []
