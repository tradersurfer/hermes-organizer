"""Teknium's review of NousResearch/hermes-agent#174458 (0.4.0).

1. Only the user approves real changes: a pre_tool_call hook sends every
   real run and undo to Hermes's own approval prompt.
2. The tools write only inside the plugin's data folder.
3. No route to Drive other than Hermes's sign-in.
4. Vision keys never follow a redirect.
5. No code loaded from outside the package.
6. Settings per profile, never the shared environment inside Hermes.
7. An OCR package that runs on Python 3.14, with fixed checksums.

Items 3 to 6 have tests next to the code they cover too
(test_drive_channel, test_vision, test_vision_cloudflare,
test_scan_hardening).
"""
import hashlib
import json
import os
import shutil

import pytest

from hermes_organizer import ocr, settings
from test_local_moves import _approve, _scan, _tool, downloads, tools  # noqa: F401
from test_dashboard import _run, api, data_dir  # noqa: F401
from test_packaging import _Ctx


# ------------------------------------------------------------ 1. approval


def _plugin(api):  # noqa: F811
    import sys

    api._load_tools()
    return sys.modules["hermes_plugin"]


def test_a_dry_run_and_other_tools_are_not_asked_about(tools):  # noqa: F811
    assert tools.approval_request("organizer_scan", {"execute": True}) is None
    assert tools.approval_request("organizer_execute", {}) is None
    assert tools.approval_request(
        "organizer_execute", {"execute": False}) is None
    assert tools.approval_request("organizer_rollback", "{}") is None


def test_a_real_run_asks_with_every_name_and_folder(tools, downloads):  # noqa: F811
    path, doc = _scan(tools, downloads)
    ids = [e["file_id"] for e in doc["proposals"] if e["proposed_filename"]]
    paths = _approve(tools, path, ids[:2])
    ask = tools.approval_request(
        "organizer_execute", {**paths, "execute": True})
    assert ask["action"] == "approve"
    assert "2 files" in ask["message"]
    assert str(downloads) in ask["message"]
    for entry in doc["proposals"]:
        if entry["file_id"] in ids[:2]:
            assert entry["original_name"] in ask["message"]
            assert entry["proposed_filename"] in ask["message"]
            assert entry["target_folder_path"] in ask["message"]
    assert ask["rule_key"].startswith("hermes-organizer:organizer_execute:")
    # A different set of files is a different rule key, so an "always"
    # answer can never carry over to it.
    other = _approve(tools, path, ids[:1])
    other_ask = tools.approval_request(
        "organizer_execute", {**other, "execute": True})
    assert other_ask["rule_key"] != ask["rule_key"]
    # Namespaced tool names are recognised too.
    assert tools.approval_request(
        "hermes-organizer:organizer_execute",
        {**paths, "execute": True})["action"] == "approve"


def test_an_undo_asks_too(tools, downloads):  # noqa: F811
    path, doc = _scan(tools, downloads)
    ids = [e["file_id"] for e in doc["proposals"] if e["proposed_filename"]]
    out = _tool(tools, "organizer_execute",
                **_approve(tools, path, ids), execute=True)
    assert out["status"] == "success", out
    ask = tools.approval_request(
        "organizer_rollback", {"log_path": out["log_path"], "execute": True})
    assert ask["action"] == "approve"
    assert f"undo the changes to {len(ids)} files" in ask["message"]
    assert "back to" in ask["message"]
    assert "IMG_0042_receipt.png" in ask["message"]


def test_a_plan_that_cannot_be_read_is_blocked(tools):  # noqa: F811
    ask = tools.approval_request("organizer_execute", {
        "proposals_path": "missing.json", "approvals_path": "nope.json",
        "execute": True})
    assert ask["action"] == "block"
    ask = tools.approval_request("organizer_execute", {
        "proposals_path": "/etc/passwd", "approvals_path": "x.json",
        "execute": True})
    assert ask["action"] == "block"


def test_the_hook_is_registered_and_fails_closed(api, monkeypatch):  # noqa: F811
    plugin = _plugin(api)
    ctx = _Ctx()
    plugin.register(ctx)
    hook = ctx.hooks["pre_tool_call"][0]

    def broken(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(plugin.tools, "approval_request", broken)
    assert hook(tool_name="organizer_execute",
                args={"execute": True})["action"] == "block"
    assert hook(tool_name="organizer_scan", args={}) is None


def test_inside_hermes_without_the_hook_chat_runs_are_refused(
        tools, downloads, monkeypatch):  # noqa: F811
    path, doc = _scan(tools, downloads)
    ids = [e["file_id"] for e in doc["proposals"] if e["proposed_filename"]]
    paths = _approve(tools, path, ids)
    monkeypatch.setattr(tools, "APPROVAL_HOOK_REGISTERED", False)
    settings.bind(lambda key, default: default)
    before = sorted(p.name for p in downloads.rglob("*"))
    out = _tool(tools, "organizer_execute", **paths, execute=True)
    assert out["status"] == "error" and "page" in out["error"]
    assert sorted(p.name for p in downloads.rglob("*")) == before
    # The pane's own button is the user's yes.
    out = json.loads(tools.organizer_execute(
        {**paths, "execute": True}, approved_in_pane=True))
    assert out["status"] == "success", out


# --------------------------------------------------- 6. settings per profile


def test_inside_hermes_unbound_settings_are_defaults_not_env(monkeypatch):
    monkeypatch.setenv("VISION_PROVIDER", "gemini")
    monkeypatch.setattr(settings, "_in_hermes", lambda: True)
    settings.bind(None)
    assert settings.vision_provider() == "off"


def test_a_broken_settings_reader_never_turns_vision_on():
    def broken(key, default):
        raise OSError("config unreadable")

    settings.bind(broken)
    assert settings.vision_provider() == "off"
    settings.bind(lambda key, default: "everything")
    assert settings.vision_provider() == "off"


def test_the_page_keeps_to_the_profile_folder_when_the_core_fails(
        api, monkeypatch, tmp_path):  # noqa: F811
    import sys
    import types

    storage = types.ModuleType("plugins.plugin_storage")
    storage.plugin_data_dir = lambda name: tmp_path / "profile" / name
    package = types.ModuleType("plugins")
    package.__path__ = []
    monkeypatch.setitem(sys.modules, "plugins", package)
    monkeypatch.setitem(sys.modules, "plugins.plugin_storage", storage)
    monkeypatch.setenv("ORGANIZER_DATA_DIR", "/shared-by-every-profile")
    monkeypatch.setattr(api, "_load_tools", lambda: (None, "broken"))
    assert api.get_data_dir() == str(
        tmp_path / "profile" / "hermes-organizer")


# ------------------------------------------------------- 7. OCR checksums


def test_the_packaged_models_match_their_fixed_checksums():
    paths = ocr.verified_model_paths()
    assert set(paths) == {"det", "cls", "rec"}
    for task, (name, sha256, url) in ocr.OCR_MODELS.items():
        assert os.path.basename(paths[task]) == name
        assert url.startswith(
            "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/")
        with open(paths[task], "rb") as fh:
            assert hashlib.sha256(fh.read()).hexdigest() == sha256


def test_a_changed_model_is_never_loaded(tmp_path, monkeypatch):
    folder = tmp_path / "models"
    folder.mkdir()
    real = ocr.verified_model_paths()
    for task, path in real.items():
        shutil.copy2(path, folder / os.path.basename(path))
    (folder / ocr.OCR_MODELS["rec"][0]).write_bytes(b"not the model")
    monkeypatch.setattr(ocr, "_packaged_models_dir", lambda: str(folder))
    with pytest.raises(ocr.OcrUnavailable, match="checksum"):
        ocr.verified_model_paths()


def test_a_missing_model_is_fetched_into_the_data_folder_and_checked(
        tmp_path, monkeypatch):
    folder = tmp_path / "models"
    folder.mkdir()
    real = ocr.verified_model_paths()
    for task in ("det", "cls"):
        shutil.copy2(real[task], folder / os.path.basename(real[task]))
    monkeypatch.setattr(ocr, "_packaged_models_dir", lambda: str(folder))
    asked = []

    class Reply:
        def __init__(self, body):
            self._body = [body, b""]

        def read(self, n=-1):
            return self._body.pop(0)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(url, timeout=None):
        asked.append(url)
        return Reply(b"tampered")

    monkeypatch.setattr(ocr.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(ocr.OcrUnavailable, match="checksum"):
        ocr.verified_model_paths()
    assert asked == [ocr.OCR_MODELS["rec"][2]]
    assert not (tmp_path / "ocr-models" / ocr.OCR_MODELS["rec"][0]).exists()
    with open(real["rec"], "rb") as fh:
        good = fh.read()
    monkeypatch.setattr(ocr.urllib.request, "urlopen",
                        lambda url, timeout=None: Reply(good))
    paths = ocr.verified_model_paths()
    assert paths["rec"] == os.path.join(
        os.path.realpath(tmp_path), "ocr-models", ocr.OCR_MODELS["rec"][0])


def test_ocr_keeps_the_spaces_between_words():
    """The old engine dropped spaces with some fonts (the three macOS
    failures in the first validation of #174458)."""
    from test_dashboard import MOCK_DIR

    text = ocr.LocalOcr().extract(
        os.path.join(MOCK_DIR, "IMG_0042_receipt.png")).text
    assert "CORNER MARKET" in text
