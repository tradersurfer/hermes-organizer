"""Hermes Organizer plugin — demo flow.

Runs the whole loop against MOCK samples only:
  scan -> propose -> approve -> dry-run execute -> execute -> verify
  -> rollback (dry-run) -> HTML report.

No network, no credentials, no real Drive. Vision is off (local OCR
only). The Drive is an in-memory fake; the only writes are to a temp
dir this script creates. Run from the plugin root:
  python demo/demo_flow.py

The approval in step 3 is a DEMO fixture — it stands in for the
user's yes so the loop can run end to end. In real use the agent
must only approve after the user's explicit yes on the exact items.
"""
from __future__ import annotations

import glob
import importlib.util
import json
import os
import subprocess
import sys
import tempfile

DEMO_DIR = os.path.dirname(os.path.abspath(__file__))
PLUGIN_DIR = os.path.dirname(DEMO_DIR)


def hermes_python(plugin_dir=PLUGIN_DIR):
    """The Python of the Hermes environment that has the OCR package, or
    None. Hermes installs plugin packages there, not next to the plugin."""
    home = os.path.dirname(os.path.dirname(os.path.abspath(plugin_dir)))
    found = []
    for venv in glob.glob(os.path.join(
            glob.escape(home), "installs", "*", "environments", "*", "venv")):
        root = glob.escape(venv)
        has_ocr = any(glob.glob(os.path.join(root, *lib, "site-packages",
                                             "rapidocr_onnxruntime"))
                      for lib in (("lib", "python*"), ("Lib",)))
        for exe in (os.path.join(venv, "bin", "python"),
                    os.path.join(venv, "Scripts", "python.exe")):
            if has_ocr and os.path.exists(exe):
                found.append(exe)
    return max(found, default=None,
               key=lambda exe: os.path.getmtime(os.path.dirname(os.path.dirname(exe))))


def use_hermes_python():
    """Run this script again in Hermes's environment when this Python has
    no OCR package. Does nothing when it does, or when there is none."""
    if (importlib.util.find_spec("rapidocr_onnxruntime")
            or os.environ.get("HERMES_ORGANIZER_DEMO_RERUN")):
        return
    python = hermes_python()
    if python:
        raise SystemExit(subprocess.call(
            [python, *sys.argv],
            env={**os.environ, "HERMES_ORGANIZER_DEMO_RERUN": "1"}))


def load_tools():
    """Load the plugin package by path (its folder name has a hyphen) and
    return its tools module. Works from a checkout and from an install."""
    spec = importlib.util.spec_from_file_location(
        "hermes_plugin",
        os.path.join(PLUGIN_DIR, "__init__.py"),
        submodule_search_locations=[PLUGIN_DIR],
    )
    pkg = importlib.util.module_from_spec(spec)
    sys.modules["hermes_plugin"] = pkg
    spec.loader.exec_module(pkg)
    return importlib.import_module("hermes_plugin.tools")


def make_samples(folder):
    """Generate the 10 mock images into ``folder``; returns their names."""
    subprocess.run(
        [sys.executable, os.path.join(DEMO_DIR, "generate_mock_samples.py"),
         folder], check=True, stdout=subprocess.DEVNULL)
    return sorted(f for f in os.listdir(folder) if f.endswith(".png"))


def _call(tools, fn_name, args):
    """Call a tool handler and parse its JSON. Raises on error status."""
    raw = getattr(tools, fn_name)(args)
    payload = json.loads(raw)
    if payload.get("status") != "success":
        raise RuntimeError(f"{fn_name} failed: {payload.get('error')}")
    return payload


def main() -> int:
    use_hermes_python()
    tools = load_tools()
    execution = tools._execution
    demo_drive = importlib.import_module(
        execution.__name__.rpartition(".")[0] + ".demo_drive")
    DriveWriter = execution.DriveWriter

    tmp = tempfile.mkdtemp(prefix="hermes-organizer-demo-")
    print("HERMES ORGANIZER PLUGIN — demo flow (mock samples only)")
    print(f"work dir: {tmp}")

    mock_dir = os.path.join(tmp, "mocks")
    mocks = make_samples(mock_dir)
    print(f"[0] mock samples: {len(mocks)}")

    # [1] scan (local folder, OCR only — vision off, no credentials)
    scan = _call(tools, "organizer_scan", {
        "folder": mock_dir,
        "vision": "off",
        "report_path": os.path.join(tmp, "scan.json"),
    })
    print(f"[1] SCAN: {scan['files_scanned']} files, "
          f"{scan['classified']} classified, "
          f"{scan['flagged_for_review']} flagged — {scan['vision_note']}")
    assert scan["files_scanned"] == len(mocks)

    # [2] propose
    proposed = _call(tools, "organizer_propose", {
        "scan_report": os.path.join(tmp, "scan.json"),
        "proposals_path": os.path.join(tmp, "proposals.json"),
    })
    print(f"[2] PROPOSE: {proposed['entries']} entries -> "
          f"{proposed['proposals_path']}")

    # [3] approve (DEMO fixture approval — stands in for the user's yes)
    with open(os.path.join(tmp, "proposals.json"), encoding="utf-8") as fh:
        proposals_doc = json.load(fh)
    actionable = [e["file_id"] for e in proposals_doc["proposals"]
                  if e["proposed_filename"]]
    approved = _call(tools, "organizer_approve", {
        "proposals_path": os.path.join(tmp, "proposals.json"),
        "approvals_path": os.path.join(tmp, "approvals.json"),
        "approved_file_ids": actionable,
        "note": "DEMO fixture approval — not a real user approval.",
    })
    print(f"[3] APPROVE (demo fixture): {approved['approved_count']} of "
          f"{approved['total_entries']} entries")

    # Demo Drive seeded from the scan: every mock file lives in demo-src.
    files = [{
        "id": e["file_id"], "name": e["original_name"],
        "mimeType": "image/png", "parents": ["demo-src"],
    } for e in proposals_doc["proposals"]]
    fake = demo_drive.DemoDrive(files)
    real_run = DriveWriter._run
    DriveWriter._run = lambda self, args: fake.run(args)
    try:
        # [4] dry-run execute — zero writes, plan matches the approval
        planned = _call(tools, "organizer_execute", {
            "proposals_path": os.path.join(tmp, "proposals.json"),
            "approvals_path": os.path.join(tmp, "approvals.json"),
            "log_path": os.path.join(tmp, "execution-log.jsonl"),
        })
        assert planned["mode"] == "dry-run", planned
        assert not planned["refused"], planned["refused"]
        assert len(planned["steps"]) == len(actionable), planned
        assert fake.writes == [], f"dry-run wrote: {fake.writes}"
        print(f"[4] DRY-RUN: {len(planned['steps'])} steps, "
              f"{len(planned['skipped'])} skipped, "
              f"{len(planned['new_folders'])} new folders, "
              "0 writes")

        # [5] execute for real (against the demo Drive only)
        report = _call(tools, "organizer_execute", {
            "proposals_path": os.path.join(tmp, "proposals.json"),
            "approvals_path": os.path.join(tmp, "approvals.json"),
            "log_path": os.path.join(tmp, "execution-log.jsonl"),
            "execute": True,
        })
        assert len(report["executed"]) == len(actionable), report
        assert all(v["ok"] for v in report["verification"]), report
        print(f"[5] EXECUTE: {len(report['executed'])} executed, "
              f"verification {len(report['verification'])}/"
              f"{len(report['verification'])} ok, "
              f"writes: {len(fake.writes)}")

        # [6] verify the log (read-only)
        verified = _call(tools, "organizer_verify", {
            "log_path": os.path.join(tmp, "execution-log.jsonl"),
        })
        assert verified["verified_ok"] == verified["total"] > 0, verified
        print(f"[6] VERIFY: {verified['verified_ok']}/"
              f"{verified['total']} ok")

        # [7] rollback, dry-run only — restores are listed, nothing written
        writes_before = len(fake.writes)
        rolled = _call(tools, "organizer_rollback", {
            "log_path": os.path.join(tmp, "execution-log.jsonl"),
        })
        assert rolled["mode"] == "dry-run", rolled
        assert len(rolled["would_restore"]) == len(actionable), rolled
        assert len(fake.writes) == writes_before
        print(f"[7] ROLLBACK (dry-run): {len(rolled['would_restore'])} "
              "would restore, 0 new writes")

        # [8] HTML report
        rendered = _call(tools, "organizer_report", {
            "scan_report": os.path.join(tmp, "scan.json"),
            "image_dir": mock_dir,
            "out_path": os.path.join(tmp, "report.html"),
        })
        print(f"[8] REPORT: {rendered['files']} files -> "
              f"{rendered['out_path']}")
    finally:
        # Restore the stubbed Drive channel. There is no write flag
        # to reset: write authorization is per-call (minted tokens),
        # so nothing lingers after the demo.
        DriveWriter._run = real_run

    print("DEMO OK — full loop on mocks, no network, no credentials, "
          "no real Drive writes.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
