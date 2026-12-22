"""The three gates suggested on the RFC (NousResearch/hermes-agent
#174459): approvals cover where a file is, write tokens name what they
are for, and a refused undo leaves a trace."""
import json

import pytest

from hermes_organizer import execution as ex
from hermes_organizer.proposals import build_proposals, proposal_hash
from hermes_organizer.watcher import _build_result
from test_execution import (
    FILE_ID, ORIGINAL_NAME, PROPOSED_NAME, SRC_FOLDER, TARGET_PATH,
    _approve, _base_files, _drive, _entry, _proposals_doc, token_for)


def _bound(**overrides):
    entry = _entry(source_folder_ids=[SRC_FOLDER], **overrides)
    entry["proposal_hash"] = proposal_hash(
        entry["file_id"], entry["proposed_filename"],
        entry["target_folder_path"], entry["original_name"],
        entry["source_folder_ids"])
    return entry


def _go(doc, tmp_path, **kw):
    return ex.execute(doc, _approve(doc), ex.DriveWriter(),
                      str(tmp_path / "log.jsonl"), execute=True, **kw)


def test_a_scan_records_where_each_file_is():
    class F:
        file_id, name, mime_type = "f1", "IMG_1.png", "image/png"
        size_bytes = modified_time = None
        parents = ["b", "a"]
    result = _build_result(F, "INVOICE #1 BALANCE DUE $5 BILL TO DUE DATE", "x")
    entry = build_proposals([result])["proposals"][0]
    assert entry["source_folder_ids"] == ["a", "b"]
    here = entry["proposal_hash"]
    args = [entry[k] for k in ("file_id", "proposed_filename",
                               "target_folder_path", "original_name")]
    assert here == proposal_hash(*args, ["b", "a"])
    assert here != proposal_hash(*args, ["elsewhere"])
    assert here != proposal_hash(*args[:3], "renamed.png", ["a", "b"])


@pytest.mark.parametrize("change", [
    {"parents": ["another-folder"]}, {"name": "renamed since.jpg"}])
def test_a_file_that_changed_since_the_yes_needs_a_new_yes(
        monkeypatch, tmp_path, change):
    files = _base_files()
    files[0].update(change)
    fake = _drive(monkeypatch, files)
    doc = _proposals_doc([_bound()])
    with pytest.raises(ex.GateRefused, match="since it was scanned"):
        _go(doc, tmp_path, write_token=token_for(doc))
    assert fake.writes == []


def test_editing_the_source_folder_breaks_the_approval(monkeypatch, tmp_path):
    fake = _drive(monkeypatch)
    doc = _proposals_doc([_bound()])
    approvals = _approve(doc)
    for forged in (["other"], None):
        doc["proposals"][0]["source_folder_ids"] = forged
        if forged is None:
            del doc["proposals"][0]["source_folder_ids"]
        with pytest.raises(ex.GateRefused, match="hash mismatch"):
            ex.execute(doc, approvals, ex.DriveWriter(),
                       str(tmp_path / "l"), execute=True,
                       write_token=token_for(approvals))
    assert fake.writes == []


def test_the_loop_still_runs_after_an_undo(monkeypatch, tmp_path):
    fake = _drive(monkeypatch)
    doc = _proposals_doc([_bound()])
    log = str(tmp_path / "log.jsonl")
    for _ in range(2):
        assert len(_go(doc, tmp_path, write_token=token_for(doc))["executed"]) == 1
        assert fake.state[FILE_ID]["name"] == PROPOSED_NAME
        ex.rollback(log, ex.DriveWriter(), execute=True,
                    write_token=token_for(log))
        assert fake.state[FILE_ID]["name"] == ORIGINAL_NAME


def test_a_token_works_only_for_the_files_it_names(monkeypatch, tmp_path):
    second = {**_base_files()[0], "id": "file-2", "name": "b.jpg"}
    fake = _drive(monkeypatch, _base_files() + [second])
    one = _proposals_doc([_bound()])
    both = _proposals_doc([_bound(), _bound(
        file_id="file-2", original_name="b.jpg", proposed_filename="b2.jpg")])
    with pytest.raises(ex.GateRefused, match="does not cover"):
        _go(both, tmp_path, write_token=token_for(one))
    assert fake.writes == [], "not even the file it does name"
    with pytest.raises(ex.GateRefused, match="does not cover"):
        _go(one, tmp_path, write_token=ex.mint_write_token([]))
    with pytest.raises(TypeError):
        ex.mint_write_token()
    _go(both, tmp_path, write_token=token_for(both))
    log = str(tmp_path / "log.jsonl")
    writes = len(fake.writes)
    with pytest.raises(ex.GateRefused, match="does not cover"):
        ex.rollback(log, ex.DriveWriter(), execute=True,
                    write_token=token_for(one))
    assert len(fake.writes) == writes


def test_a_refused_undo_is_on_the_record(monkeypatch, tmp_path):
    fake = _drive(monkeypatch)
    doc = _proposals_doc([_bound()])
    log = str(tmp_path / "log.jsonl")
    _go(doc, tmp_path, write_token=token_for(doc))
    ex.rollback(log, ex.DriveWriter(), execute=True, write_token=token_for(log))
    writes = len(fake.writes)
    again = ex.rollback(log, ex.DriveWriter(), execute=True,
                        write_token=token_for(log))
    assert again["restored"] == [] and "already undone" in again["refused"][0]
    with pytest.raises(ex.GateRefused):
        ex.rollback(log, ex.DriveWriter(), execute=True)
    with open(log, encoding="utf-8") as fh:
        records = [json.loads(line) for line in fh]
    refused = [r for r in records if r.get("action") == "undo_refused"]
    assert len(refused) == 2 and all(r["reason"] and r["timestamp"] for r in refused)
    assert ex.active_records(records) == [] and len(fake.writes) == writes
    # A preview is not a refusal.
    ex.rollback(log, ex.DriveWriter())
    with open(log, encoding="utf-8") as fh:
        assert len(fh.readlines()) == len(records)


def test_files_scanned_by_an_older_version_still_work(monkeypatch, tmp_path):
    fake = _drive(monkeypatch)
    doc = _proposals_doc([_entry()])  # no source folder recorded
    _go(doc, tmp_path, write_token=token_for(doc))
    assert fake.state[FILE_ID]["name"] == PROPOSED_NAME
    assert TARGET_PATH
