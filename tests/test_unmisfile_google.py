"""Real-Drive mode, against a stand-in for Google.

The stand-in follows the documented drive.file rule: this app sees only the
files the person picked and the ones it made. Everything else answers 404.
"""
import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

pytest.importorskip("starlette")
from starlette.testclient import TestClient  # noqa: E402

from server import google  # noqa: E402
from server.app import create_app  # noqa: E402
from server.store import MemoryStore, StoreError  # noqa: E402
from tests.test_unmisfile_server import BASE, approve, call, rpc  # noqa: E402

IMAGES = sorted((Path(__file__).parents[1] / "server/demo_files").glob("*.*g"))
HOME = "their-own-folder"


class FakeGoogle:
    def __init__(self):
        self.files = {f"img{i}": {
            "id": f"img{i}", "name": p.name, "mimeType": "image/png",
            "parents": [HOME], "trashed": False, "bytes": p.read_bytes()}
            for i, p in enumerate(IMAGES[:3])}
        self.files["secret"] = {
            "id": "secret", "name": "tax return.png", "mimeType": "image/png",
            "parents": [HOME], "trashed": False, "bytes": b"x"}
        self.seen = {"img0", "img1", "img2"}
        self.calls, self.hide_parents, self.signed_in = [], False, True
        self.fail_update_of = self.go_silent_after = None
        self.silent = False
        self.refreshed = self.revoked = 0

    def http(self, method, url, headers, data, timeout):
        parts = urlsplit(url)
        q = {k: v[0] for k, v in parse_qs(parts.query).items()}
        self.calls.append((method, parts.path, q))
        assert method in ("GET", "POST", "PATCH"), "never a delete"

        def reply(status, doc):
            body = doc if isinstance(doc, bytes) else json.dumps(doc).encode()
            return google.Response(status, {}, body)

        if self.silent:
            raise google.HTTPError("timed out")
        if url == google.TOKEN:
            form = {k: v[0] for k, v in parse_qs(data.decode()).items()}
            if not self.signed_in:
                return reply(400, {"error": "invalid_grant"})
            if form["grant_type"] == "refresh_token":
                self.refreshed += 1
                return reply(200, {"access_token": "at2", "expires_in": 3600})
            assert form["code"] == "good-code"
            return reply(200, {"access_token": "at1", "refresh_token": "rt1",
                               "expires_in": 3600, "scope": google.SCOPE})
        if url == google.REVOKE:
            self.revoked += 1
            return reply(200, {})
        if not self.signed_in:
            return reply(401, {"error": "unauthorized"})
        body = json.loads(data) if data else {}
        file_id = parts.path.removeprefix("/drive/v3/files").strip("/")
        if method == "POST":
            new = {"id": f"made{len(self.files)}", "trashed": False, **body}
            if new["parents"] == ["root"]:
                new["parents"] = ["the-root"]
            self.files[new["id"]] = new
            self.seen.add(new["id"])
            return reply(200, self.show(new))
        if not file_id:
            return reply(200, {"files": [
                self.show(f) for f in self.files.values()
                if f["id"] in self.seen and self.match(f, q["q"])]})
        f = self.files.get(file_id)
        if f is None or file_id not in self.seen:
            return reply(404, {"error": "notFound"})
        if q.get("alt") == "media":
            return reply(200, f["bytes"])
        if method == "PATCH":
            if self.fail_update_of == file_id:
                return reply(403, {"error": "insufficientFilePermissions"})
            f["name"] = body.get("name", f["name"])
            gone = set(q.get("removeParents", "").split(","))
            f["parents"] = [p for p in f["parents"] if p not in gone] + [
                p for p in q.get("addParents", "").split(",") if p]
            if self.go_silent_after == file_id:
                self.silent = True
                raise google.HTTPError("timed out")
        return reply(200, self.show(f))

    def show(self, f):
        out = {k: v for k, v in f.items() if k != "bytes"}
        if self.hide_parents and HOME in f["parents"]:
            out.pop("parents")
        return out

    @staticmethod
    def match(f, query):
        parent = re.search(r"'([^']+)' in parents", query)
        parent = parent and parent[1].replace("root", "the-root")
        name = re.search(r"name = '([^']+)'", query)
        kind = re.search(r"mimeType = '([^']+)'", query)
        return ((not parent or parent in f["parents"])
                and (not name or f["name"] == name[1])
                and (not kind or f["mimeType"] == kind[1]))

    def shape(self):
        return {i: (f["name"], tuple(f["parents"]))
                for i, f in self.files.items() if i.startswith("img")}


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setenv("UNMISFILE_GOOGLE_CLIENT_ID", "client")
    monkeypatch.setenv("UNMISFILE_GOOGLE_CLIENT_SECRET", "hush")
    fake = FakeGoogle()
    monkeypatch.setattr(google, "_http", fake.http)
    monkeypatch.setattr("time.sleep", lambda s: None)
    return fake


@pytest.fixture
def store():
    return MemoryStore()


@pytest.fixture
def web(store):
    return TestClient(create_app(store, BASE), base_url=BASE)


def connect(web, ws, picked="img0,img1,img2", code="good-code", state=None):
    go = web.get(f"/connect/{ws}/go", follow_redirects=False)
    asked = {k: v[0] for k, v in
             parse_qs(urlsplit(go.headers["location"]).query).items()}
    assert ws not in go.headers["location"]
    assert asked["scope"] == google.SCOPE
    return web.get("/google/callback", follow_redirects=False, params={
        "state": state or asked["state"], "code": code,
        "picked_file_ids": picked})


@pytest.fixture
def ready(web, fake):
    ws = call(web, "connect_drive")[0]["workspace"]
    done = connect(web, ws)
    assert (done.status_code, done.headers["location"]) == (303, f"/review/{ws}")
    status, failed = call(web, "scan_files", workspace=ws)
    assert not failed, status
    items = [{"file_id": f["file_id"], "proposal": f["proposal"]}
             for f in status["files"] if f["new_name"]]
    assert items
    return ws, items, status


def test_off_until_google_is_set_up(web):
    names = [t["name"] for t in rpc(web, "tools/list")["result"]["tools"]]
    assert "connect_drive" not in names
    assert web.get("/connect/tw_x").status_code == 404
    assert web.get("/connect/tw_x/go").status_code == 404


def test_the_whole_loop_and_back(web, fake, ready):
    ws, items, status = ready
    before = fake.shape()
    assert status["demo"] is False and "secret" not in json.dumps(status)
    assert all(m == "GET" or "token" in p for m, p, _ in fake.calls)
    assert all(f["folder"].startswith("/Unmisfile/")
               for f in status["files"] if f["new_name"])
    assert approve(web, ws, items).status_code == 200
    out, failed = call(web, "preview_changes", workspace=ws)
    assert not failed and len(out["would_change"]) == len(items)
    assert fake.shape() == before and not any(
        m == "PATCH" for m, *_ in fake.calls)
    out, failed = call(web, "apply_changes", workspace=ws, confirm=True)
    assert not failed, out
    after = fake.shape()
    assert sum(after[i] != before[i] for i in before) == len(items)
    assert [f["name"] for f in fake.files.values()].count("Unmisfile") == 1
    out, failed = call(web, "undo_changes", workspace=ws, confirm=True)
    assert not failed, out
    assert fake.shape() == before


def test_the_link_alone_cannot_approve_or_look(web, fake, store, ready):
    ws, items, _ = ready
    other = TestClient(web.app, base_url=BASE)
    assert approve(other, ws, items).status_code == 409
    assert other.get(f"/review/{ws}/state").status_code == 409
    assert connect(other, ws).status_code == 400
    assert other.post(f"/review/{ws}/disconnect", json={},
                      headers={"Origin": BASE}).status_code == 409
    assert not call(web, "get_status", workspace=ws)[1]
    assert web.get(f"/review/{ws}/state").json()["connected"] is True


def test_a_sign_in_that_did_not_start_here_is_refused(web, fake):
    ws = call(web, "connect_drive")[0]["workspace"]
    assert connect(web, ws, state="made-up").status_code == 400
    assert connect(web, ws, picked="").status_code == 400
    out, failed = call(web, "scan_files", workspace=ws)
    assert failed and "not connected" in json.dumps(out)


def test_secrets_never_leave_and_the_table_is_sealed(web, store, ready):
    ws, _, status = ready
    page = web.get(f"/review/{ws}/state").text
    table = repr(store.__dict__)
    for secret in ("at1", "rt1", "hush"):
        assert secret not in json.dumps(status) and secret not in page
        assert f'"{secret}"' not in table
    assert ws not in table and IMAGES[0].name not in table


def test_a_file_google_gives_no_folder_for_is_never_moved(web, fake, ready):
    ws, items, _ = ready
    fake.hide_parents = True
    before = fake.shape()
    approve(web, ws, items)
    for tool in ("preview_changes", "apply_changes"):
        args = {"confirm": True} if tool == "apply_changes" else {}
        out, failed = call(web, tool, workspace=ws, **args)
        assert failed and "Nothing was changed" in json.dumps(out)
    assert fake.shape() == before
    assert not any(f["name"] == "Unmisfile" for f in fake.files.values())


def test_a_run_google_stops_halfway_can_still_be_undone(web, fake, ready):
    ws, items, _ = ready
    before = fake.shape()
    approve(web, ws, items)
    fake.fail_update_of = items[-1]["file_id"]
    out, failed = call(web, "apply_changes", workspace=ws, confirm=True)
    assert failed
    fake.fail_update_of = None
    assert fake.shape() != before
    out, failed = call(web, "undo_changes", workspace=ws, confirm=True)
    assert not failed, out
    assert fake.shape() == before


def test_an_expired_token_is_renewed_and_an_ended_sign_in_is_said(
        web, fake, ready, monkeypatch):
    ws, items, _ = ready
    approve(web, ws, items)
    now = google.time.time()
    monkeypatch.setattr(google.time, "time", lambda: now + 7200)
    assert not call(web, "preview_changes", workspace=ws)[1]
    assert fake.refreshed
    fake.signed_in = False
    out, failed = call(web, "preview_changes", workspace=ws)
    assert failed and "connect" in json.dumps(out).lower()


def test_disconnect_takes_the_sign_in_away(web, fake, ready):
    ws, items, _ = ready
    out = web.post(f"/review/{ws}/disconnect", json={},
                   headers={"Origin": BASE}).json()
    assert out["connected"] is False and fake.revoked == 1
    assert call(web, "scan_files", workspace=ws)[1]


def test_more_than_twenty_picks_are_counted_not_hidden(web, fake):
    ws = call(web, "connect_drive")[0]["workspace"]
    connect(web, ws, picked=",".join(["img0", "img1", "img2"]
                                     + [f"x{i}" for i in range(22)]))
    status = web.get(f"/review/{ws}/state").json()
    assert (status["picked"], status["left_out"]) == (20, 5)


def test_undo_survives_the_server_being_cut_off_mid_run(
        web, fake, store, ready):
    """The history is saved before the first file moves, not after the last."""
    ws, items, _ = ready
    before = fake.shape()
    approve(web, ws, items)
    save, moved = store.save, []

    def cut_off(*args):
        if fake.shape() != before:
            moved.append(1)
            raise StoreError("gone")
        return save(*args)
    store.save = cut_off
    assert call(web, "apply_changes", workspace=ws, confirm=True)[1]
    assert moved and fake.shape() != before
    store.save = save
    assert call(web, "scan_files", workspace=ws)[1]
    out, failed = call(web, "undo_changes", workspace=ws, confirm=True)
    assert not failed, out
    assert fake.shape() == before


def test_a_move_google_never_confirmed_can_be_undone(web, fake, ready):
    ws, items, _ = ready
    before = fake.shape()
    approve(web, ws, items)
    fake.go_silent_after = items[0]["file_id"]
    out, failed = call(web, "apply_changes", workspace=ws, confirm=True)
    assert failed and fake.shape() != before
    fake.go_silent_after, fake.silent = None, False
    out, failed = call(web, "undo_changes", workspace=ws, confirm=True)
    assert not failed, out
    assert fake.shape() == before


def test_nothing_moves_if_the_history_cannot_be_saved(web, fake, store, ready):
    ws, items, _ = ready
    before = fake.shape()
    approve(web, ws, items)

    def down(*args):
        raise StoreError("down")
    store.save = down
    out, failed = call(web, "apply_changes", workspace=ws, confirm=True)
    assert failed and "Nothing was changed" in out["error"]
    assert fake.shape() == before


def test_privacy_page_covers_drive_once_it_is_on(fake, store):
    on = TestClient(create_app(store, BASE), base_url=BASE)
    text = on.get("/privacy").text
    assert "cannot reach your Google Drive" not in text
    assert "Limited Use" in text and "<!--" not in text
