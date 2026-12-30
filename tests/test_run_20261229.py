"""What a real run on Hermes Cloud got wrong on 2026-12-29.

The files are made up to match what that run met. OCR is
replaced by fixed text, so these tests are about what a scan does with the
text and what it tells the user, not about reading pictures.
"""
import json
import os
import time

import pytest
from PIL import Image

from hermes_organizer import classifier, ocr, workspace
from hermes_organizer.demo_drive import FOLDER_MIME
from test_dashboard import _run, api, data_dir  # noqa: F401

TEXT = {
    "gold btc (1).png": "SUISSE\nOUNCE\nBitcoin\nBTC",
    "gold btc (2).png": "BTC",
    "bitcoin buying.jpg":
        "Bitcoin buying\nBTC held\nexchange balance",
    "two companies.webp": "Two\ncompanies",
}
UNREAD = ["a picture.avif", "code.jsx", "index.txt", "video.mp4"]
KINDS = {".png": "PNG", ".jpg": "JPEG", ".webp": "WEBP"}
MIMES = {".png": "image/png", ".jpg": "image/jpeg", ".webp": "image/webp",
         ".avif": "image/avif", ".jsx": "text/javascript",
         ".txt": "text/plain", ".mp4": "video/mp4"}
WINDOWS = r"C:\Users\me\Downloads\Pictures\to sort"


@pytest.fixture()
def tools(api, monkeypatch):  # noqa: F811
    def read(self, path):
        text = TEXT.get(os.path.basename(path), "")
        return ocr.OcrResult(text=text, engine="fixed", char_count=len(text))

    module = api._load_tools()[0]
    for core in {ocr, module.VisionBridge.__module__}:
        core = core if core is ocr else __import__("sys").modules[core]
        monkeypatch.setattr(core.LocalOcr, "extract", read)
    return module


def _fill(folder, extra=0):
    folder.mkdir(parents=True)
    names = [*TEXT, *(f"extra-{n:02d}.png" for n in range(extra))]
    for n, name in enumerate(names):
        Image.new("RGB", (32, 32), (n, 9, 9)).save(
            folder / name, KINDS[os.path.splitext(name)[1]])
    for name in UNREAD:
        (folder / name).write_text(name)
    saved = time.mktime((2026, 4, 14, 12, 0, 0, 0, 0, -1))
    for name in os.listdir(folder):
        os.utime(folder / name, (saved, saved))
    return folder


def _drive(data_dir, folder, monkeypatch):  # noqa: F811
    files = [{"id": "in", "name": "Unsorted", "mimeType": FOLDER_MIME,
              "parents": ["root"]},
             {"id": "sub", "name": "a folder", "mimeType": FOLDER_MIME,
              "parents": ["in"]}]
    files += [{"id": f"f{n}", "name": name, "parents": ["in"],
               "mimeType": MIMES[os.path.splitext(name)[1]],
               "modifiedTime": "2026-04-14T16:00:00Z",
               "local_path": str(folder / name)}
              for n, name in enumerate(sorted(os.listdir(folder)))]
    workspace.write_json(str(data_dir / "demo-drive.json"), {"files": files})
    monkeypatch.setenv("ORGANIZER_DRIVE_CHANNEL", "demo")


def _scan(tools, **args):
    return json.loads(tools.organizer_scan(args))


def test_a_local_scan_names_the_files_it_does_not_read(tools, tmp_path):
    out = _scan(tools, folder=str(_fill(tmp_path / "in")))
    assert out["files_scanned"] == len(TEXT)
    assert (out["files_not_read"], out["not_read"]) == (4, UNREAD)
    assert "4 file(s) were not looked at" in out["warning"]
    with open(out["report_path"], encoding="utf-8") as fh:
        assert json.load(fh)["not_read"] == UNREAD


def test_a_folder_it_reads_in_full_has_no_warning(tools, tmp_path):
    folder = _fill(tmp_path / "in")
    for name in UNREAD:
        (folder / name).unlink()
    out = _scan(tools, folder=str(folder))
    assert out["warning"] is None and "not_read" not in out


def test_a_drive_scan_says_what_its_limit_and_its_types_left_out(
        tools, tmp_path, data_dir, monkeypatch):  # noqa: F811
    _drive(data_dir, _fill(tmp_path / "in", extra=9), monkeypatch)
    out = _scan(tools, drive_folder_id="in")
    assert (out["files_scanned"], out["not_scanned"]) == (10, 3)
    assert set(UNREAD) <= set(out["not_read"])
    assert any("subfolder" in name for name in out["not_read"])
    assert "3 more file(s)" in out["warning"]
    out = _scan(tools, drive_folder_id="in", limit=50)
    assert out["files_scanned"] == 13 and "not_scanned" not in out


def test_a_look_only_scan_cannot_be_approved(
        api, tools, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    monkeypatch.setitem(TEXT, "gold btc (1).png",
                        "Bitcoin\nBTC\nYou bought $50.00 of bitcoin")
    out = _scan(tools, folder=str(_fill(tmp_path / "home" / "cache")))
    assert out["classified"] and "look_only" in out
    board = _run(api.get_board())
    assert board["place"] == "computer"
    assert "Hermes keeps its own files" in board["look_only"]
    ids = [r["file_id"] for r in board["rows"] if r["status"] == "proposed"]
    said = _run(api.post_approve({"proposals_file": board["file"],
                                  "approved_file_ids": ids}))
    assert said["status"] == "error"
    assert "looked at but not moved" in said["error"]
    # Rebuilding the proposals from the report does not lose the reason.
    again = json.loads(tools.organizer_propose({
        "scan_report": out["report_path"], "proposals_path": "again.json"}))
    with open(again["proposals_path"], encoding="utf-8") as fh:
        assert json.load(fh)["look_only"]


def test_the_page_never_offers_a_look_only_scan_for_approval():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "hermes-plugin", "desktop", "plugin.js"),
              encoding="utf-8") as fh:
        page = fh.read()
    assert "board && board.look_only ? [] : rows.filter" in page
    assert "g.key === 'waiting' && !board.look_only" in page


@pytest.mark.skipif(os.name == "nt", reason="the folder may be real there")
@pytest.mark.parametrize("path", [WINDOWS, r"\\server\share\x", "D:/photos"])
def test_a_windows_path_on_another_machine_is_explained(tools, path):
    said = _scan(tools, folder=path)["error"]
    assert "Windows computer" in said and "ask what they want" in said
    assert "give a full path" not in said


def test_a_missing_folder_here_still_gets_the_old_help(tools, tmp_path):
    assert "There is no folder" in _scan(
        tools, folder=str(tmp_path / "nope"))["error"]


def test_a_date_from_the_file_is_marked(
        api, tools, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setitem(TEXT, "IMG_0001.png", "Receipt\nsubtotal\ntotal")
    folder = _fill(tmp_path / "in")
    Image.new("RGB", (32, 32), "red").save(folder / "IMG_0002.png")
    monkeypatch.setitem(TEXT, "IMG_0002.png",
                        "Receipt\nsubtotal\ntotal 03/02/2026")
    out = _scan(tools, folder=str(folder))
    where = {r["metadata"]["original_name"]: (r["date_from"],
                                              r["proposed_filename"])
             for r in out["results"]}
    assert where["IMG_0002.png"][0] == "text"
    source, name = where["IMG_0001.png"]
    assert source == "file" and name.startswith("2026-04-14")
    assert where["gold btc (2).png"] == (None, None)
    rows = {r["original_name"]: r for r in _run(api.get_board())["rows"]}
    assert rows["IMG_0001.png"]["date_from"] == "file"


def test_the_page_gets_files_with_the_same_contents(
        api, tools, tmp_path):  # noqa: F811
    folder = _fill(tmp_path / "in")
    (folder / "gold btc (3).png").write_bytes(
        (folder / "gold btc (2).png").read_bytes())
    _scan(tools, folder=str(folder))
    rows = {r["original_name"]: r for r in _run(api.get_board())["rows"]}
    assert rows["gold btc (3).png"]["duplicate_of"] == "gold btc (2).png"
    assert rows["gold btc (2).png"]["duplicate_of"] is None


def test_a_drive_that_is_not_signed_in_says_to_stop(tools, monkeypatch):
    def refuse(*_a, **_k):
        raise tools.drive_channel.DriveAuthError("Google Drive is not signed in.")

    monkeypatch.setattr(tools, "scan_drive_sample", refuse)
    out = _scan(tools, drive_folder_id="abc")
    assert out["status"] == "error" and "stop" in out["what_now"]
    # A connector that works in Hermes is a different sign-in (problem 12).
    assert "separate sign-in" in out["what_now"]
    assert "needs no sign-in" in out["what_now"]
    assert "Do not look for another" in out["what_now"]


@pytest.mark.parametrize("name", [
    "Monday notes.png", "calendar.png", "standard form.png",
    "indeed.png", "new2.png"])
def test_short_signals_do_not_hide_in_ordinary_words(name):
    found = classifier.classify(name, "")
    assert found.confidence == 0 and found.signals == []


@pytest.mark.parametrize("name", [
    "nda.pdf", "Acme_NDA_signed.pdf", "MutualNDA.pdf", "2 NDAs.pdf"])
def test_a_real_nda_still_counts(name):
    assert classifier.classify(name, "").best_guess == "Contract"


def test_the_agent_is_told_not_to_go_around_the_organizer(tools):
    skills = os.path.join(tools._PLUGIN_DIR, "skills")
    with open(os.path.join(skills, "organizer-scan", "SKILL.md"),
              encoding="utf-8") as fh:
        scan = fh.read()
    assert "Never scan copies" in scan
    assert "with another tool" in scan and "never offer to" in scan
    # Problem 15: it read the plugin's code and listed Hermes's own files.
    assert "Do not read the plugin's code" in scan
