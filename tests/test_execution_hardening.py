"""Execution and rollback when things go wrong partway.

Uses the in-memory FakeDrive from test_execution.py: no live calls.
"""
import json
import os

import pytest

from hermes_organizer import execution as ex
from hermes_organizer.errors import DriveAuthError, DriveCliError
from hermes_organizer.proposals import (
    build_approvals,
    load_proposals,
    match_approvals,
    subset_proposals,
    write_proposals,
)
from test_execution import (  # noqa: F401
    token_for,
    FILE_ID,
    ORIGINAL_NAME,
    PROPOSED_NAME,
    SRC_FOLDER,
    TARGET_PATH,
    _approve,
    _base_files,
    _drive,
    _entry,
    _proposals_doc,
    _two_file_docs,
    _two_files,
)


def _execute(doc, log):
    return ex.execute(doc, _approve(doc), ex.DriveWriter(), str(log),
                      execute=True, write_token=token_for(doc))


def _rollback(log):
    return ex.rollback(str(log), ex.DriveWriter(), execute=True,
                       write_token=token_for(str(log)))


@pytest.fixture()
def log(tmp_path):
    return tmp_path / "log.jsonl"


# --- plan ---

def test_two_files_with_one_target_are_refused_before_any_write(
        monkeypatch, log):
    fake = _drive(monkeypatch, _two_files())
    doc = _proposals_doc([_entry(), _entry(file_id="file-2",
                                           original_name="other.jpg")])
    with pytest.raises(ex.GateRefused, match="two files in this batch"):
        _execute(doc, log)
    assert fake.writes == []


def test_plan_lists_every_folder_it_will_make(monkeypatch, log):
    fake = _drive(monkeypatch)
    doc = _proposals_doc([_entry()])
    planned = ex.plan(doc, _approve(doc), ex.DriveWriter())
    assert planned["new_folders"] == [
        "/Work/", "/Work/Product Photos/", "/Work/Product Photos/2026/"]
    _execute(doc, log)
    assert len([w for w in fake.writes if w[0] == "create"]) == 3


def test_a_sign_in_problem_is_not_reported_as_a_missing_file(monkeypatch):
    _drive(monkeypatch)

    def refuse(self, args):
        raise DriveAuthError("Google Drive is not signed in.")

    monkeypatch.setattr(ex.DriveWriter, "_run", refuse)
    doc = _two_file_docs()
    planned = ex.plan(doc, _approve(doc), ex.DriveWriter())
    assert planned["refused"] == [
        "Drive could not be read: Google Drive is not signed in."]


def test_a_local_scan_is_refused_with_the_real_reason(monkeypatch):
    fake = _drive(monkeypatch)
    doc = _proposals_doc([_entry(file_id="/home/me/IMG_1.jpg")])
    planned = ex.plan(doc, _approve(doc), ex.DriveWriter())
    assert "can only be looked at" in planned["refused"][0]
    assert fake.writes == []


# --- a run that stops partway ---

def test_error_mid_run_reports_and_logs_what_was_done(monkeypatch, log):
    fake = _drive(monkeypatch, _two_files())
    real, updates = fake.fake_run, []

    def fail_second_update(args):
        if args[1] == "update":
            updates.append(args)
            if len(updates) == 2:
                raise DriveCliError("boom", stderr="400 bad request")
        return real(args)

    monkeypatch.setattr(ex.DriveWriter, "_run",
                        lambda self, args: fail_second_update(args))
    with pytest.raises(ex.ExecutionError) as info:
        _execute(_two_file_docs(), log)
    assert [r["file_id"] for r in info.value.report["executed"]] == [FILE_ID]
    logged = [r for r in ex.load_log(str(log)) if "file_id" in r]
    assert [r["file_id"] for r in logged] == [FILE_ID]


def test_a_name_taken_after_planning_stops_the_run(monkeypatch, log):
    """The last check before a write. The plan saw a free name; someone
    saves a file under it before the run gets there."""
    folders = [{"id": i, "name": n, "mimeType":
                "application/vnd.google-apps.folder", "parents": [p]}
               for i, n, p in [("w", "Work", "root"),
                               ("pp", "Product Photos", "w"),
                               ("y", "2026", "pp")]]
    fake = _drive(monkeypatch, _base_files() + folders)
    doc = _proposals_doc([_entry()])

    def someone_saves_a_file(done, total, name):
        fake.state["late"] = {"id": "late", "name": PROPOSED_NAME,
                              "mimeType": "image/jpeg", "parents": ["y"]}

    with pytest.raises(ex.GateRefused, match="appeared in"):
        ex.execute(doc, _approve(doc), ex.DriveWriter(), str(log),
                   execute=True, write_token=token_for(doc),
                   on_progress=someone_saves_a_file)
    assert fake.writes == []
    assert fake.state[FILE_ID]["name"] == ORIGINAL_NAME


def test_folders_made_before_a_failure_are_logged(monkeypatch, log):
    fake = _drive(monkeypatch)
    real = fake.fake_run

    def fail_second_folder(args):
        if args[1] == "create" and len(fake.writes) == 1:
            raise DriveCliError("boom", stderr="400")
        return real(args)

    monkeypatch.setattr(ex.DriveWriter, "_run",
                        lambda self, args: fail_second_folder(args))
    with pytest.raises(ex.ExecutionError):
        _execute(_proposals_doc([_entry()]), log)
    assert [r["name"] for r in ex.load_log(str(log))] == ["Work"]


def test_folder_create_timeout_does_not_make_a_second_folder(
        monkeypatch, log):
    fake = _drive(monkeypatch)
    real, timed_out = fake.fake_run, []

    def lose_first_reply(args):
        out = real(args)
        if args[1] == "create" and not timed_out:
            timed_out.append(1)
            raise ex.DriveTimeoutError("timed out")
        return out

    monkeypatch.setattr(ex.DriveWriter, "_run",
                        lambda self, args: lose_first_reply(args))
    _execute(_proposals_doc([_entry()]), log)
    names = [f["name"] for f in fake.state.values()]
    assert names.count("Work") == 1


def test_progress_reports_every_file_and_the_end(monkeypatch, log):
    _drive(monkeypatch, _two_files())
    doc, seen = _two_file_docs(), []
    ex.execute(doc, _approve(doc), ex.DriveWriter(), str(log), execute=True,
               write_token=token_for(doc),
               on_progress=lambda *a: seen.append(a))
    assert seen == [(0, 2, ORIGINAL_NAME), (1, 2, "attachment (8).jpg"),
                    (2, 2, None)]


# --- verify ---

def test_one_missing_file_does_not_hide_the_others(monkeypatch, log):
    fake = _drive(monkeypatch, _two_files())
    _execute(_two_file_docs(), log)
    del fake.state[FILE_ID]
    result = {v["file_id"]: v for v in
              ex.verify_log(str(log), ex.DriveWriter())}
    assert result[FILE_ID]["ok"] is False
    assert result[FILE_ID]["error"] == "file not found on Drive"
    assert result["file-2"]["ok"] is True


# --- rollback ---

def test_rollback_twice_restores_nothing_twice(monkeypatch, log):
    fake = _drive(monkeypatch)
    _execute(_proposals_doc([_entry()]), log)
    assert len(_rollback(log)["restored"]) == 1
    writes = len(fake.writes)
    # The owner renames the file afterwards; a second undo must not touch it.
    fake.state[FILE_ID]["name"] = "my own name.jpg"
    assert _rollback(log)["restored"] == []
    assert len(fake.writes) == writes
    assert fake.state[FILE_ID]["name"] == "my own name.jpg"
    assert ex.verify_log(str(log), ex.DriveWriter()) == []


def test_two_changes_to_one_file_unwind_to_the_original(monkeypatch, log):
    fake = _drive(monkeypatch)
    _execute(_proposals_doc([_entry()]), log)
    _execute(_proposals_doc([_entry(original_name=PROPOSED_NAME,
                                    proposed_filename="second.jpg")]), log)
    assert fake.state[FILE_ID]["name"] == "second.jpg"
    # Only the newest change can still match Drive.
    [check] = ex.verify_log(str(log), ex.DriveWriter())
    assert check["ok"] and check["expected_name"] == "second.jpg"
    assert len(_rollback(log)["restored"]) == 2
    assert fake.state[FILE_ID]["name"] == ORIGINAL_NAME
    assert fake.state[FILE_ID]["parents"] == [SRC_FOLDER]


def test_an_interrupted_unwind_keeps_the_older_change(monkeypatch, log):
    _drive(monkeypatch)
    _execute(_proposals_doc([_entry()]), log)
    _execute(_proposals_doc([_entry(original_name=PROPOSED_NAME,
                                    proposed_filename="second.jpg")]), log)
    ex.append_log_record(str(log), {"action": "rolled_back",
                                    "restored_file_id": FILE_ID})
    [left] = ex.active_records(ex.load_log(str(log)))
    assert left["new_name"] == PROPOSED_NAME


@pytest.mark.parametrize("mode,restored,failed", [
    ("applied", 1, 0), ("dropped", 0, 1)])
def test_rollback_timeout_is_settled_by_live_state(
        monkeypatch, log, mode, restored, failed):
    fake = _drive(monkeypatch)
    _execute(_proposals_doc([_entry()]), log)
    fake.timeout_on_update = mode
    report = _rollback(log)
    assert (len(report["restored"]), len(report["failed"])) == (
        restored, failed)
    # A failed restore stays in force, so it can be tried again.
    assert len(ex.active_records(ex.load_log(str(log)))) == failed


def test_rollback_does_not_call_an_unreadable_file_missing(monkeypatch, log):
    fake = _drive(monkeypatch)
    _execute(_proposals_doc([_entry()]), log)
    writes = len(fake.writes)

    def offline(self, args):
        raise DriveCliError("Drive is unreachable", stderr="connection reset")

    monkeypatch.setattr(ex.DriveWriter, "_run", offline)
    report = _rollback(log)
    assert report["missing"] == []
    assert len(report["failed"]) == 1
    assert len(fake.writes) == writes


# --- partial approval ---

def test_subset_keeps_hashes_and_runs_alone(monkeypatch, log):
    fake = _drive(monkeypatch, _two_files())
    doc = _two_file_docs()
    batch = subset_proposals(doc, ["file-2"])
    assert batch["proposals"] == [doc["proposals"][1]]
    approvals = build_approvals(batch, ["file-2"], recorded_by="test")
    assert match_approvals(batch, approvals)[1] == []
    # The whole scan can still run: the unapproved file is skipped.
    approved, problems = match_approvals(doc, approvals)
    assert problems == []
    assert [e["file_id"] for e in approved] == ["file-2"]
    ex.execute(batch, approvals, ex.DriveWriter(), str(log), execute=True,
               write_token=token_for(batch))
    assert fake.state[FILE_ID]["name"] == ORIGINAL_NAME
    assert fake.state["file-2"]["name"] != "attachment (8).jpg"


@pytest.mark.parametrize("ids", [[], ["nope"], ["review-1"]])
def test_only_real_proposals_can_be_approved(ids):
    review = {"file_id": "review-1", "original_name": "blurry.jpg",
              "proposed_filename": None,
              "target_folder_path": "/Requires_Human_Review/"}
    doc = _proposals_doc([_entry(), review])
    for build in (lambda: subset_proposals(doc, ids),
                  lambda: build_approvals(doc, ids, recorded_by="test")):
        with pytest.raises(ValueError):
            build()


def test_a_failed_write_leaves_the_old_file_whole(tmp_path, monkeypatch):
    path = tmp_path / "proposals.json"
    write_proposals([], str(path), source="first")
    monkeypatch.setattr(json, "dump", lambda *a, **k: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        write_proposals([], str(path), source="second")
    monkeypatch.undo()
    assert load_proposals(str(path))["source"] == "first"
    assert os.listdir(tmp_path) == ["proposals.json"]
