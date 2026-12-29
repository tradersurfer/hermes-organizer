"""run_scan.py as someone runs it: from a terminal, in their own folder.

Vision has been off by default since 0.4.0, and the script still tried to
start it, so a plain scan ended in a traceback. The rule under test: a
vision setting may turn vision off, never stop a scan.
"""
import json
import os
import shutil
import subprocess
import sys

import pytest

from conftest import MOCK_DIR, REPO_ROOT

VISION_VARS = ("VISION_PROVIDER", "GEMINI_API_KEY", "GEMINI_MODEL",
               "CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID",
               "CLOUDFLARE_MODEL")


def _scan(tmp_path, *args, **settings):
    folder = tmp_path / "Downloads"
    folder.mkdir()
    shutil.copy2(os.path.join(MOCK_DIR, "IMG_0042_receipt.png"), folder)
    env = {k: v for k, v in os.environ.items() if k not in VISION_VARS}
    env.update(settings, ORGANIZER_DATA_DIR=str(tmp_path), HOME=str(tmp_path))
    proc = subprocess.run(
        [sys.executable, os.path.join(REPO_ROOT, "run_scan.py"),
         "--dir", str(folder), "--proposals", "proposals.json", *args],
        capture_output=True, text=True, cwd=tmp_path, env=env, timeout=300)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    [entry] = json.loads((tmp_path / "proposals.json").read_text())["proposals"]
    assert entry["proposed_filename"], "the scan found no name"
    report = json.loads(
        (tmp_path / "sample_reports" / "scan.json").read_text())
    assert report["vision_used_count"] == 0
    return proc.stdout, report


@pytest.mark.parametrize("args", [(), ("--vision", "always")])
def test_a_scan_with_no_settings_runs_on_ocr_alone(tmp_path, args):
    out, report = _scan(tmp_path, *args)
    assert "Vision: off" in out
    assert "VISION_PROVIDER" in out
    assert report["vision_mode"] == "off"


def test_a_key_alone_does_not_turn_vision_on(tmp_path):
    out, report = _scan(tmp_path, GEMINI_API_KEY="not-a-real-key")
    assert "Vision: off" in out
    assert "not-a-real-key" not in out
    assert report["vision_mode"] == "off"


def test_a_provider_with_no_key_says_which_key_to_set(tmp_path):
    out, _report = _scan(tmp_path, VISION_PROVIDER="gemini")
    assert "GEMINI_API_KEY" in out


def test_a_setting_that_cannot_be_used_does_not_stop_the_scan(tmp_path):
    out, report = _scan(tmp_path, VISION_PROVIDER="cloudflare",
                        CLOUDFLARE_API_TOKEN="not-a-real-token",
                        CLOUDFLARE_ACCOUNT_ID="wrong")
    assert "Vision: off" in out
    assert "CLOUDFLARE_ACCOUNT_ID must be 32 hex characters" in out
    assert "not-a-real-token" not in out
    assert report["vision_mode"] == "off"
