"""Tidy Organizer: the web server Claude and ChatGPT connect to."""
import json

import pytest

pytest.importorskip("starlette")
from starlette.testclient import TestClient  # noqa: E402

from server.app import create_app  # noqa: E402
from server.store import MemoryStore, key_for  # noqa: E402

BASE = "https://tidy.test"


@pytest.fixture
def store():
    return MemoryStore()


@pytest.fixture
def web(store):
    return TestClient(create_app(store, BASE), base_url=BASE)


def rpc(web, method, params=None):
    return web.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method,
                                  "params": params or {}}).json()


def call(web, name, **args):
    result = rpc(web, "tools/call", {"name": name, "arguments": args})["result"]
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    return result["structuredContent"], result["isError"]


def approve(web, ws, items, origin=BASE):
    return web.post(f"/review/{ws}/approve", json={"items": items},
                    headers={"Origin": origin})


def in_inbox(status):
    return [f["name"] for f in status["drive"] if f["folder"] == "Unsorted"]


@pytest.fixture
def scanned(web):
    ws = call(web, "start_demo")[0]["workspace"]
    status, failed = call(web, "scan_files", workspace=ws)
    assert not failed, status
    return ws, status


def test_the_assistant_has_no_way_to_approve(web):
    tools = rpc(web, "tools/list")["result"]["tools"]
    assert [t["name"] for t in tools] == [
        "start_demo", "scan_files", "get_status", "preview_changes",
        "apply_changes", "undo_changes"]
    for hint in ("readOnlyHint", "destructiveHint", "openWorldHint"):
        assert all(isinstance(t["annotations"][hint], bool) for t in tools)
    reply = rpc(web, "tools/call", {"name": "approve", "arguments": {}})
    assert reply["error"]["code"] == -32602


def test_whole_loop(web, scanned):
    ws, status = scanned
    assert status["counts"] == {"proposed": 10}
    assert status["review_url"] == f"{BASE}/review/{ws}"
    out, failed = call(web, "apply_changes", workspace=ws, confirm=True)
    assert failed and "approved" in out["error"]

    picks = status["files"][:3]
    assert approve(web, ws, [{"file_id": f["file_id"],
                              "proposal": f["proposal"]} for f in picks]
                   ).json()["counts"] == {"proposed": 7, "approved": 3}
    plan, _ = call(web, "preview_changes", workspace=ws)
    assert {p["new_name"] for p in plan["would_change"]} == {
        f["new_name"] for f in picks}
    assert len(in_inbox(call(web, "get_status", workspace=ws)[0])) == 10

    # Only a real true counts.
    for no in (False, "true", 1):
        out, failed = call(web, "apply_changes", workspace=ws, confirm=no)
        assert failed
    assert len(in_inbox(call(web, "get_status", workspace=ws)[0])) == 10

    done, failed = call(web, "apply_changes", workspace=ws, confirm=True)
    assert not failed and done["changed"] == done["checked_ok"] == 3
    assert done["counts"] == {"proposed": 7, "verified": 3}
    assert len(in_inbox(done)) == 7
    out, failed = call(web, "apply_changes", workspace=ws, confirm=True)
    assert failed and "already done" in out["error"]
    assert call(web, "scan_files", workspace=ws)[1]

    assert call(web, "undo_changes", workspace=ws)[0]["would_restore"] == 3
    assert len(in_inbox(call(web, "get_status", workspace=ws)[0])) == 7
    back, _ = call(web, "undo_changes", workspace=ws, confirm=True)
    assert back["restored"] == 3 and len(in_inbox(back)) == 10
    assert back["counts"] == {"proposed": 7, "restored": 3}
    assert call(web, "undo_changes", workspace=ws, confirm=True)[1]
    # An undo uses up the approval.
    assert call(web, "apply_changes", workspace=ws, confirm=True)[1]


def test_approval_needs_the_page_and_what_it_showed(web, scanned):
    ws, status = scanned
    f = status["files"][0]
    good = [{"file_id": f["file_id"], "proposal": f["proposal"]}]
    assert approve(web, ws, good, origin="https://evil.test").status_code == 403
    assert web.post(f"/review/{ws}/approve", json={"items": good}
                    ).status_code == 403
    for bad in ([], None, [{"file_id": f["file_id"], "proposal": "x"}],
                [{"file_id": "nope", "proposal": f["proposal"]}]):
        assert approve(web, ws, bad).status_code == 409
    assert call(web, "get_status", workspace=ws)[0]["counts"] == {"proposed": 10}
    assert approve(web, ws, good).status_code == 200


def test_workspaces_are_separate_and_ids_are_not_stored(web, store, scanned):
    ws, _ = scanned
    other = call(web, "start_demo")[0]["workspace"]
    assert call(web, "get_status", workspace=other)[0]["scanned"] is False
    assert ws not in json.dumps(list(store._rows)) + json.dumps(
        [r[1] for r in store._rows.values()])
    assert key_for(ws) in store._rows
    for bad in ("tw_nope", "../../etc", "", None, "tw_" + "a" * 43):
        out, failed = call(web, "get_status", workspace=bad)
        assert failed and "start_demo" in out["error"]


def test_two_changes_at_once_do_not_overwrite_each_other(store):
    from server.store import Conflict
    store.save("w", 0, {"a": "1"})
    store.save("w", 1, {"a": "2"})
    with pytest.raises(Conflict):
        store.save("w", 1, {"a": "3"})
    assert store.load("w") == (2, {"a": "2"})


def test_protocol_basics(web):
    hello = rpc(web, "initialize", {"protocolVersion": "2025-06-18"})["result"]
    assert hello["protocolVersion"] == "2025-06-18"
    assert "demo" in hello["instructions"]
    assert web.post("/mcp", json={"jsonrpc": "2.0",
                                  "method": "notifications/initialized"}
                    ).status_code == 202
    assert web.post("/mcp", content=b"{").status_code == 400
    assert web.get("/mcp").status_code == 405
    page = web.get("/review/anything")
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]


def test_a_full_apply_is_quick_enough_for_a_chat(web, scanned):
    """Assistants give up on a slow tool; ten files once took 110 seconds."""
    import time
    ws, status = scanned
    approve(web, ws, [{"file_id": f["file_id"], "proposal": f["proposal"]}
                      for f in status["files"]])
    started = time.monotonic()
    done, _ = call(web, "apply_changes", workspace=ws, confirm=True)
    assert done["checked_ok"] == 10
    assert time.monotonic() - started < 10


def test_site_pages_and_packages_agree(web):
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    for path in ("/", "/privacy", "/terms", "/support"):
        assert web.get(path).status_code == 200
    assert web.get("/.well-known/openai-apps-challenge").status_code == 404

    def load(name):
        return json.loads((root / name).read_text(encoding="utf-8"))
    ours = load("openai/plugin.json")
    ui = ours["extensions"]["com.openai"]["interface"]
    assert len(ui["displayName"]) <= 30 and len(ui["shortDescription"]) <= 30
    for icon in (ui["logo"], ui["composerIcon"]):
        assert (root / "openai" / icon).is_file()
    assert (load("claude/.mcp.json")["mcpServers"]["tidy-organizer"]["url"]
            == load("openai/mcp.json")["url"] == ui["websiteURL"] + "mcp")
    from server.mcp import VERSION
    assert (VERSION == ours["version"]
            == load("claude/.claude-plugin/plugin.json")["version"])
    skill = (root / "claude/skills/tidy-files/SKILL.md").read_text("utf-8")
    assert skill == (root / "openai/skills/tidy-files/SKILL.md").read_text("utf-8")
    assert "hermes" not in skill.lower()
