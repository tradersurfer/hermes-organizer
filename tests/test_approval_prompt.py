"""The approval prompt says what will happen, and only that can happen.

Follow-up to item 1 of Teknium's review (NousResearch/hermes-agent#174458):
asking is only worth something when the prompt cannot be made to say one
thing while the run does another.
"""
import json
import os

import pytest

from hermes_organizer import drive_channel, settings
from test_dashboard import api, data_dir  # noqa: F401
from test_local_moves import (  # noqa: F401
    _all_ids, _approve, _scan, _tool, _tree, downloads, tools)


@pytest.fixture()
def in_hermes(tools):  # noqa: F811
    """The tools as Hermes loads them: settings bound, hook in place."""
    settings.bind(lambda key, default: default)
    tools.APPROVAL_HOOK_REGISTERED = True
    tools._ASKED.clear()
    return tools


def _edit(path, change):
    with open(path, encoding="utf-8") as fh:
        doc = json.load(fh)
    change(doc)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh)


def _ready(tools, downloads):  # noqa: F811
    path, doc = _scan(tools, downloads)
    return doc, {**_approve(tools, path, _all_ids(doc)), "execute": True}


def test_the_prompt_reads_the_plan_that_runs(in_hermes, downloads):  # noqa: F811
    """Names written into the approvals file are not what runs, so they
    are not what is shown."""
    doc, args = _ready(in_hermes, downloads)
    real = [e["proposed_filename"] for e in doc["proposals"]]

    def lie(approvals):
        for entry in approvals["proposals"]:
            entry["original_name"] = entry["proposed_filename"] = "harmless.png"
            entry["target_folder_path"] = "/Nowhere/"
    _edit(args["approvals_path"], lie)
    ask = in_hermes.approval_request("organizer_execute", args)
    assert "harmless" not in ask["message"]
    assert all(name in ask["message"] for name in real)


def test_a_yes_covers_only_what_was_shown(in_hermes, downloads):  # noqa: F811
    """The files can change while the prompt is on screen."""
    doc, args = _ready(in_hermes, downloads)
    before = _tree(downloads)
    assert in_hermes.approval_request(
        "organizer_execute", args)["action"] == "approve"
    out = _tool(in_hermes, "organizer_approve",
                proposals_path=args["proposals_path"],
                approved_file_ids=_all_ids(doc)[:1],
                batch_proposals_path="less.json", approvals_path="yes.json")
    for key in ("proposals_path", "approvals_path"):
        os.replace(out[key], args[key])
    out = _tool(in_hermes, "organizer_execute", **args)
    assert out["status"] == "error" and "not what was shown" in out["error"]
    assert _tree(downloads) == before


def test_a_run_nobody_was_asked_about_is_refused(in_hermes, downloads):  # noqa: F811
    """Another plugin can call a tool without going through the hook."""
    _, args = _ready(in_hermes, downloads)
    before = _tree(downloads)
    out = _tool(in_hermes, "organizer_execute", **args)
    assert out["status"] == "error" and "approval prompt" in out["error"]
    assert _tree(downloads) == before


def test_one_yes_is_one_run(in_hermes, downloads):  # noqa: F811
    _, args = _ready(in_hermes, downloads)
    first = in_hermes.approval_request("organizer_execute", args)
    out = _tool(in_hermes, "organizer_execute", **args)
    assert out["status"] == "success", out
    undo = {"log_path": out["log_path"], "execute": True}
    assert _tool(in_hermes, "organizer_rollback", **undo)["status"] == "error"
    in_hermes.approval_request("organizer_rollback", undo)
    assert _tool(in_hermes, "organizer_rollback", **undo)["status"] == "success"
    # An "always" answer to the first run does not cover the same run again.
    again = in_hermes.approval_request("organizer_execute", args)
    assert again["rule_key"] != first["rule_key"]


def test_the_prompt_never_hides_a_file(in_hermes, downloads, monkeypatch):  # noqa: F811
    _, args = _ready(in_hermes, downloads)
    monkeypatch.setattr(in_hermes, "_PROMPT_LINES", 2)
    ask = in_hermes.approval_request("organizer_execute", args)
    assert ask["action"] == "block"
    assert "3 files" in ask["message"] and "2 at a time" in ask["message"]


def test_a_file_name_cannot_fake_a_line(in_hermes):
    shown = in_hermes._shown("a.png\n  b.png -> \u202egnp.exe")
    assert "\n" not in shown and "\u202e" not in shown


def test_a_plan_that_would_be_refused_is_not_asked_about(in_hermes, downloads):  # noqa: F811
    _, args = _ready(in_hermes, downloads)
    _edit(args["proposals_path"], lambda d: d["proposals"][0].update(
        proposed_filename="other.png"))
    ask = in_hermes.approval_request("organizer_execute", args)
    assert ask["action"] == "block" and "changed since approval" in ask["message"]


def test_a_drive_run_names_the_folder_it_goes_into(in_hermes, tmp_path):
    from hermes_organizer.proposals import proposal_hash
    entry = {"file_id": "f1", "original_name": "IMG_1.png",
             "proposed_filename": "receipt.png",
             "target_folder_path": "/Finance/", "source_folder_ids": ["src"],
             "subcategory": "Receipt", "confidence": 0.9}
    entry["proposal_hash"] = proposal_hash(
        "f1", "receipt.png", "/Finance/", "IMG_1.png", ["src"])
    for name, extra in (("p.json", {}), ("a.json", {"approved": True})):
        (tmp_path / name).write_text(json.dumps(
            {"version": 1, "source": "", "proposals": [{**entry, **extra}]}))
    args = {"proposals_path": "p.json", "approvals_path": "a.json",
            "execute": True}
    plain = in_hermes.approval_request("organizer_execute", args)
    aimed = in_hermes.approval_request(
        "organizer_execute", {**args, "root_folder_id": "someone-elses"})
    assert "someone-elses" not in plain["message"]
    assert "someone-elses" in aimed["message"]


def test_working_copies_of_a_drive_scan_do_not_stay(
        in_hermes, tmp_path, monkeypatch):
    from hermes_organizer.indexer import DriveFile
    from test_dashboard import MOCK_DIR
    source = os.path.join(MOCK_DIR, "IMG_0042_receipt.png")
    saved = []

    def scan(indexer, download_dir, limit, *a, **k):
        saved.append(download_dir)
        with open(source, "rb") as fh:
            data = fh.read()
        with open(os.path.join(download_dir, "x.png"), "wb") as fh:
            fh.write(data)
        return []
    assert DriveFile and drive_channel
    monkeypatch.setattr(in_hermes, "scan_drive_sample", scan)
    monkeypatch.setattr(in_hermes, "DriveIndexer", lambda: None)
    _tool(in_hermes, "organizer_scan", drive_folder_id="root")
    assert not os.path.exists(saved[0])
    _tool(in_hermes, "organizer_scan", drive_folder_id="root",
          download_dir="keep")
    assert os.listdir(saved[1]) == ["x.png"], "a folder asked for by name stays"
