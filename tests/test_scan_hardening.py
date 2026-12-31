"""Scans that meet hostile names, broken files, limits and repeats."""
import os
import shutil

import pytest

from hermes_organizer import watcher, workspace
from hermes_organizer.indexer import DriveFile, list_local_images
from hermes_organizer.ocr import OcrResult, VisionDailyLimit, VisionError
from hermes_organizer.watcher import (
    scan_drive_sample,
    scan_local_folder,
    watch_loop,
)
from test_plugin import _call, _load_plugin

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RECEIPT = os.path.join(REPO_ROOT, "mock_samples", "IMG_0042_receipt.png")
LOGO = os.path.join(REPO_ROOT, "samples", "drive", "logo.jpg")


class Indexer:
    """A Drive folder whose files are all the mock receipt."""

    def __init__(self, files):
        self.files, self.saved = files, []

    def list_folder_images(self, folder_id, limit=None):
        return self.files if limit is None else self.files[:limit]

    def download(self, file_id, dest):
        self.saved.append(dest)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copyfile(RECEIPT, dest)
        return dest

    def find_child(self, *a, **k):
        return None


def _f(file_id, name, modified="2026-11-12T20:45:45Z"):
    return DriveFile(file_id=file_id, name=name, mime_type="image/png",
                     modified_time=modified, size_bytes=10)


def _scan(files, tmp_path, **kwargs):
    indexer = Indexer(files)
    kwargs.setdefault("limit", 50)
    results = scan_drive_sample(indexer, str(tmp_path / "dl"),
                                folder_id="abc", **kwargs)
    return results, indexer.saved


@pytest.mark.parametrize("name", [
    "../../evil.png", "/etc/cron.d/evil.png", "..\\..\\evil.png",
    "C:\\Windows\\evil.png", "a/b/c.png", "..", "\x00.png", "con|:?.png"])
def test_a_drive_name_cannot_leave_the_download_folder(name, tmp_path):
    _results, [saved] = _scan([_f("id1", name)], tmp_path)
    folder = os.path.realpath(tmp_path / "dl")
    assert os.path.dirname(os.path.realpath(saved)) == folder


def test_files_sharing_a_name_keep_their_own_copy(tmp_path):
    files = [_f("id1", "IMG.png"), _f("id2", "IMG.png"), _f("id3", "img.PNG")]
    results, saved = _scan(files, tmp_path)
    assert len({s.lower() for s in saved}) == 3
    assert os.path.basename(saved[0]) == "IMG.png"
    assert [r.metadata.file_id for r in results] == ["id1", "id2", "id3"]


def test_an_unreadable_file_is_reported_not_swallowed(tmp_path):
    shutil.copy(RECEIPT, tmp_path / "ok.png")
    (tmp_path / "broken.png").write_bytes(b"not an image")
    skipped = []
    results = scan_local_folder(
        str(tmp_path), on_skip=lambda *a: skipped.append(a))
    assert [r.metadata.original_name for r in results] == ["ok.png"]
    assert [name for name, _why in skipped] == ["broken.png"]


def test_scan_tool_fails_loudly_when_nothing_could_be_read(tmp_path):
    folder = tmp_path / "in"
    folder.mkdir()
    (folder / "broken.png").write_bytes(b"not an image")
    out = _call(_load_plugin().tools, "organizer_scan", {
        "folder": str(folder), "vision": "off",
        "proposals_path": str(tmp_path / "p.json")})
    assert out["status"] == "error"
    assert "1 file(s) could not be read" in out["error"]
    assert not (tmp_path / "p.json").exists()


def test_scan_tool_missing_folder_is_an_error(tmp_path):
    out = _call(_load_plugin().tools, "organizer_scan",
                {"folder": str(tmp_path / "nope"), "vision": "off"})
    assert out["status"] == "error" and "There is no folder" in out["error"]


def test_scan_tool_sends_the_agent_an_excerpt_only(tmp_path, monkeypatch):
    folder = tmp_path / "in"
    folder.mkdir()
    shutil.copy(RECEIPT, folder / "a.png")
    long_text = "receipt total subtotal cashier " * 30
    monkeypatch.setattr(watcher, "extract_text", lambda p, o: OcrResult(
        long_text, "stub", len(long_text)))
    out = _call(_load_plugin().tools, "organizer_scan", {
        "folder": str(folder), "vision": "off",
        "report_path": str(tmp_path / "scan.json")})
    assert len(out["results"][0]["extracted_text"]) <= 161
    saved = (tmp_path / "scan.json").read_text()
    assert long_text[:600] not in saved
    assert long_text[:160] in saved


# --- the vision allowance runs out mid-batch ---

class Vision:
    model = "stub"

    def __init__(self, *outcomes):
        self.outcomes, self.calls = list(outcomes), []

    def available(self):
        return True

    def extract(self, path):
        self.calls.append(path)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return OcrResult(outcome, "stub", len(outcome))


def _logos(tmp_path, n):
    folder = tmp_path / "in"
    folder.mkdir()
    for i in range(n):
        shutil.copy(LOGO, folder / f"{i}.jpg")
    return str(folder)


def test_daily_limit_stops_calls_and_marks_every_missed_file(tmp_path):
    vision = Vision("invoice bill to balance due net 30",
                    VisionDailyLimit("spent"))
    results = scan_local_folder(_logos(tmp_path, 4), vision=vision)
    assert len(vision.calls) == 2  # not once per remaining file
    assert [r.vision_skipped for r in results] == [
        None, "daily-limit", "daily-limit", "daily-limit"]
    assert results[0].visual_classification.subcategory == "Invoice"


def test_other_vision_errors_do_not_stop_the_rest(tmp_path):
    vision = Vision(VisionError("bad reply"),
                    "invoice bill to balance due net 30")
    results = scan_local_folder(_logos(tmp_path, 2), vision=vision)
    assert [r.vision_skipped for r in results] == ["error", None]


def test_scan_tool_says_the_allowance_ran_out(tmp_path, monkeypatch):
    tools = _load_plugin().tools
    vision = Vision(VisionDailyLimit("spent"))
    monkeypatch.setattr(tools, "_vision_bridge", lambda: (vision, None))
    out = _call(tools, "organizer_scan", {
        "folder": _logos(tmp_path, 2),
        "report_path": str(tmp_path / "scan.json")})
    assert out.get("vision_skipped_daily_limit") == 2, out
    assert "2 file(s) were judged on OCR text alone" in out["warning"]


# --- PDFs ---

def _pdf(tmp_path, monkeypatch, rendered):
    folder = tmp_path / "in"
    folder.mkdir()
    (folder / "scan.pdf").write_bytes(b"%PDF-1.4")
    monkeypatch.setattr(watcher, "extract_text",
                        lambda p, o: OcrResult("", "stub", 0))
    monkeypatch.setattr(watcher, "render_pdf_page", lambda p: rendered)
    return str(folder)


def test_scanned_pdf_gets_a_look_at_its_first_page(tmp_path, monkeypatch):
    page = tmp_path / "page.png"
    shutil.copy(RECEIPT, page)
    vision = Vision("invoice bill to balance due net 30")
    [result] = scan_local_folder(_pdf(tmp_path, monkeypatch, str(page)),
                                 vision=vision)
    assert vision.calls == [str(page)]
    assert result.visual_classification.subcategory == "Invoice"
    assert result.proposed_filename.endswith(".pdf")
    assert not page.exists()  # the rendered page is temporary


def test_pdf_that_cannot_be_rendered_stays_on_ocr(tmp_path, monkeypatch):
    vision = Vision()
    [result] = scan_local_folder(_pdf(tmp_path, monkeypatch, None),
                                 vision=vision)
    assert vision.calls == []
    assert result.visual_classification.subcategory == "Requires_Human_Review"


def test_local_files_get_their_real_type(tmp_path):
    for name in ("a.pdf", "b.webp", "c.jpg"):
        (tmp_path / name).write_bytes(b"x")
    assert [f.mime_type for f in list_local_images(str(tmp_path))] == [
        "application/pdf", "image/webp", "image/jpeg"]


# --- repeated scans ---

def test_only_new_files_are_scanned_and_changed_ones_return(tmp_path):
    path = str(tmp_path / "seen.json")

    def run(files):
        seen = workspace.SeenFiles(path)
        results, _ = _scan(files, tmp_path, seen=seen)
        seen.save()
        return [r.metadata.file_id for r in results]

    assert run([_f("a", "a.png"), _f("b", "b.png")]) == ["a", "b"]
    assert run([_f("a", "a.png"), _f("b", "b.png")]) == []
    assert run([_f("a", "a.png", "2026-12-01T00:00:00Z"),
                _f("b", "b.png"), _f("c", "c.png")]) == ["a", "c"]


def test_the_limit_counts_new_files_only(tmp_path):
    seen = workspace.SeenFiles(str(tmp_path / "seen.json"))
    files = [_f(str(i), f"{i}.png") for i in range(4)]
    first, _ = _scan(files, tmp_path, seen=seen, limit=2)
    second, _ = _scan(files, tmp_path, seen=seen, limit=2)
    assert [r.metadata.file_id for r in first + second] == list("0123")


def test_a_file_that_failed_is_tried_again(tmp_path):
    (tmp_path / "broken.png").write_bytes(b"not an image")
    seen = workspace.SeenFiles(str(tmp_path / "seen.json"))
    for _ in range(2):
        skipped = []
        scan_local_folder(str(tmp_path), seen=seen,
                          on_skip=lambda *a, s=skipped: s.append(a))
        assert len(skipped) == 1


def test_only_new_with_nothing_new_keeps_the_pending_proposals(
        tmp_path, monkeypatch):
    data, inbox = tmp_path / "data", tmp_path / "in"
    data.mkdir()
    inbox.mkdir()
    shutil.copy(RECEIPT, inbox / "a.png")
    monkeypatch.setenv("ORGANIZER_DATA_DIR", str(data))
    args = {"folder": str(inbox), "vision": "off", "only_new": True}
    tools = _load_plugin().tools
    first = _call(tools, "organizer_scan", args)
    again = _call(tools, "organizer_scan", args)
    assert os.path.dirname(first["proposals_path"]) == str(data)
    assert again["files_scanned"] == 0 and again["proposals_path"] is None
    assert len(list(data.glob("proposals-*.json"))) == 1


def test_watch_loop_survives_a_failed_round():
    rounds, errors, sleeps = [], [], []

    def scan_once():
        rounds.append(1)
        if len(rounds) == 1:
            raise RuntimeError("offline")

    polls = watch_loop(scan_once, 60, max_polls=3, on_error=errors.append,
                       sleep=sleeps.append)
    assert (polls, len(rounds), len(errors), sleeps) == (3, 3, 1, [60, 60])


def test_watch_loop_stops_when_asked():
    assert watch_loop(lambda: None, 60, should_stop=lambda: True,
                      sleep=lambda s: None) == 0
    with pytest.raises(ValueError):
        watch_loop(lambda: None, 0)


# --- workspace ---

def test_bare_names_go_to_the_data_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("ORGANIZER_DATA_DIR", str(tmp_path))
    root = os.path.realpath(tmp_path)
    assert workspace.resolve("p.json") == os.path.join(root, "p.json")
    assert workspace.resolve("sub/p.json") == os.path.join(root, "sub", "p.json")
    assert workspace.resolve(str(tmp_path / "p.json")) == os.path.join(root, "p.json")


@pytest.mark.parametrize("bad", [
    "/etc/passwd", "../config.yaml", "sub/../../config.yaml", "..",
    "a\\..\\..\\b", "", "x\x00y"])
def test_paths_outside_the_data_folder_are_refused(tmp_path, monkeypatch, bad):
    """Teknium's review, item 2."""
    monkeypatch.setenv("ORGANIZER_DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "data").mkdir()
    with pytest.raises(workspace.OutsideDataFolder):
        workspace.resolve(bad)


def test_a_link_out_of_the_data_folder_is_refused(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    (tmp_path / "hermes").mkdir()
    try:
        os.symlink(tmp_path / "hermes", data / "out", target_is_directory=True)
    except OSError:
        pytest.skip("links need extra rights here")
    monkeypatch.setenv("ORGANIZER_DATA_DIR", str(data))
    with pytest.raises(workspace.OutsideDataFolder):
        workspace.resolve("out/config.yaml")


def test_the_tools_refuse_to_write_outside_the_data_folder(tmp_path, monkeypatch):
    """A report or proposals path aimed at Hermes's config is refused, and
    nothing is written there."""
    data = tmp_path / "data"
    data.mkdir()
    target = tmp_path / "config.yaml"
    target.write_text("keep: me\n", encoding="utf-8")
    monkeypatch.setenv("ORGANIZER_DATA_DIR", str(data))
    tools = _load_plugin().tools
    folder = _logos(tmp_path, 1)
    for args in ({"folder": folder, "vision": "off",
                  "report_path": str(target)},
                 {"folder": folder, "vision": "off",
                  "proposals_path": "../config.yaml"},
                 {"drive_folder_id": "root", "vision": "off",
                  "download_dir": str(tmp_path)}):
        out = _call(tools, "organizer_scan", args)
        assert out["status"] == "error", out
    out = _call(tools, "organizer_report", {
        "scan_report": "scan.json", "out_path": str(target)})
    assert out["status"] == "error"
    assert target.read_text(encoding="utf-8") == "keep: me\n"


def test_the_agent_cannot_turn_vision_on(tmp_path):
    out = _call(_load_plugin().tools, "organizer_scan", {
        "folder": _logos(tmp_path, 1), "vision_provider": "gemini"})
    assert out["status"] == "error"
    assert "setting" in out["error"]


def test_a_quiet_run_is_shown_as_stalled(tmp_path, monkeypatch):
    monkeypatch.setenv("ORGANIZER_DATA_DIR", str(tmp_path))
    workspace.Activity("scan").update(done=3, total=9)
    assert workspace.read_activity()["phase"] == "running"
    monkeypatch.setattr(workspace, "STALE_AFTER_SECONDS", -1)
    assert workspace.read_activity()["phase"] == "stalled"
