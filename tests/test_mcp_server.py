"""The MCP adapter, over its real stdio pipe, against the demo Drive."""
import json
import os
import subprocess
import sys

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Client:
    def __init__(self, data_dir):
        self.proc = subprocess.Popen(
            [sys.executable, os.path.join(REPO_ROOT, "run_mcp.py")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
            env={**os.environ, "ORGANIZER_DATA_DIR": str(data_dir),
                 "ORGANIZER_DRIVE_CHANNEL": "demo"})
        self.n = 0

    def raw(self, line):
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()
        return json.loads(self.proc.stdout.readline())

    def ask(self, method, params=None):
        self.n += 1
        out = self.raw(json.dumps({"jsonrpc": "2.0", "id": self.n,
                                   "method": method, "params": params or {}}))
        assert out["id"] == self.n
        return out

    def tool(self, name, args):
        out = self.ask("tools/call", {"name": name, "arguments": args})
        body = json.loads(out["result"]["content"][0]["text"])
        assert out["result"]["isError"] is (body["status"] != "success")
        return body

    def tool_confirmed(self, name, args, confirm=True):
        """A host that can ask the person, then answer the elicitation."""
        self.n += 1
        call_id = self.n
        self.proc.stdin.write(json.dumps({
            "jsonrpc": "2.0", "id": call_id, "method": "tools/call",
            "params": {"name": name, "arguments": args}}) + "\n")
        self.proc.stdin.flush()
        ask = json.loads(self.proc.stdout.readline())
        assert ask["method"] == "elicitation/create"
        assert "rename and move" in ask["params"]["message"] or \
            "undo the changes" in ask["params"]["message"]
        self.proc.stdin.write(json.dumps({
            "jsonrpc": "2.0", "id": ask["id"],
            "result": {"action": "accept" if confirm else "decline",
                       "content": {"confirm": confirm}}}) + "\n")
        self.proc.stdin.flush()
        out = json.loads(self.proc.stdout.readline())
        assert out["id"] == call_id
        body = json.loads(out["result"]["content"][0]["text"])
        assert out["result"]["isError"] is (body["status"] != "success")
        return body


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    data = tmp_path_factory.mktemp("mcp")
    subprocess.run(
        [sys.executable, os.path.join(REPO_ROOT, "hermes-plugin", "demo",
                                      "seed_demo.py"), "--data-dir", str(data)],
        check=True, stdout=subprocess.DEVNULL)
    c = Client(data)
    c.data = data
    yield c
    c.proc.stdin.close()
    c.proc.wait(10)
    c.proc.stdout.close()


def _drive(client):
    doc = json.loads((client.data / "demo-drive.json").read_text())
    return {f["id"]: f for f in doc["files"]}


def test_handshake_and_tools(client):
    hello = client.ask("initialize", {"protocolVersion": "2025-03-26"})
    assert hello["result"]["protocolVersion"] == "2025-03-26"
    newer = client.ask("initialize", {"protocolVersion": "2099-01-01"})
    assert newer["result"]["protocolVersion"] == "2025-06-18"
    # A notification gets no reply: the next line answers the next request.
    client.proc.stdin.write(
        '{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
    tools = client.ask("tools/list")["result"]["tools"]
    assert len(tools) == 7
    risky = {t["name"] for t in tools if t["annotations"]["destructiveHint"]}
    assert risky == {"organizer_execute", "organizer_rollback"}


def test_bad_input_is_answered_not_fatal(client):
    assert client.raw("not json")["error"]["code"] == -32700
    assert client.raw("[]")["error"]["code"] == -32600
    assert client.ask("nope")["error"]["code"] == -32601
    assert client.ask("tools/call", {"name": "rm"})["error"]["code"] == -32602
    assert client.ask("ping")["result"] == {}


def test_the_gates_hold_over_mcp(client):
    scan = client.tool("organizer_scan", {
        "drive_folder_id": "demo-inbox", "vision": "off"})
    assert scan["files_scanned"] == 10
    before = _drive(client)
    refused = client.tool("organizer_execute", {
        "proposals_path": scan["proposals_path"],
        "approvals_path": scan["proposals_path"], "execute": True})
    assert "nothing approved" in refused["error"]
    assert _drive(client) == before
    file_id = scan["results"][0]["metadata"]["file_id"]
    ok = client.tool("organizer_approve", {
        "proposals_path": scan["proposals_path"],
        "approvals_path": "b-approvals.json",
        "batch_proposals_path": "b.json", "approved_file_ids": [file_id]})
    run = {k: ok[k] for k in ("proposals_path", "approvals_path")}
    assert client.tool("organizer_execute", run)["mode"] == "dry-run"
    assert _drive(client) == before
    # Approving over MCP is not a person's yes. Without a host that can
    # ask, a real run is refused and nothing moves.
    refused = client.tool("organizer_execute", {**run, "execute": True})
    assert refused["status"] == "error"
    assert "confirm" in refused["error"]
    assert _drive(client) == before


def test_mcp_execute_runs_only_after_the_host_asks(tmp_path_factory):
    data = tmp_path_factory.mktemp("mcp-ask")
    subprocess.run(
        [sys.executable, os.path.join(REPO_ROOT, "hermes-plugin", "demo",
                                      "seed_demo.py"), "--data-dir", str(data)],
        check=True, stdout=subprocess.DEVNULL)
    client = Client(data)
    client.data = data
    try:
        hello = client.ask("initialize", {
            "protocolVersion": "2025-03-26",
            "capabilities": {"elicitation": {}}})
        assert hello["result"]["protocolVersion"] == "2025-03-26"
        scan = client.tool("organizer_scan", {
            "drive_folder_id": "demo-inbox", "vision": "off"})
        file_id = scan["results"][0]["metadata"]["file_id"]
        ok = client.tool("organizer_approve", {
            "proposals_path": scan["proposals_path"],
            "approvals_path": "b-approvals.json",
            "batch_proposals_path": "b.json",
            "approved_file_ids": [file_id]})
        run = {k: ok[k] for k in ("proposals_path", "approvals_path")}
        before = _drive(client)
        declined = client.tool_confirmed(
            "organizer_execute", {**run, "execute": True}, confirm=False)
        assert declined["status"] == "error"
        assert _drive(client) == before
        done = client.tool_confirmed(
            "organizer_execute", {**run, "execute": True})
        assert [r["file_id"] for r in done["executed"]] == [file_id]
        changed = [i for i, f in before.items() if _drive(client)[i] != f]
        assert changed == [file_id]
        undo = client.tool_confirmed(
            "organizer_rollback",
            {"log_path": done["log_path"], "execute": True})
        assert undo["status"] == "success"
        restored = _drive(client)[file_id]
        original = before[file_id]
        assert restored["name"] == original["name"]
        assert restored["parents"] == original["parents"]
    finally:
        client.proc.stdin.close()
        client.proc.wait(10)
        client.proc.stdout.close()
