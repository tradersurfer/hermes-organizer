"""The plugin must work from an install, not only from this checkout.

Hermes publishes only the hermes-plugin/ subfolder. v0.1.2 left the core
outside it: the validator passed and every tool call failed.
"""
import ast
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys

import yaml

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN_DIR = os.path.join(REPO_ROOT, "hermes-plugin")

from test_plugin import _load_plugin  # noqa: E402


def _builder():
    spec = importlib.util.spec_from_file_location(
        "build_plugin_core",
        os.path.join(REPO_ROOT, "scripts", "build_plugin_core.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _installed(tmp_path):
    """The plugin folder alone, in a plugins directory, as Hermes leaves it."""
    dest = tmp_path / "plugins" / "hermes-organizer"
    shutil.copytree(PLUGIN_DIR, dest,
                    ignore=shutil.ignore_patterns("__pycache__"))
    return dest


def _run(code, cwd, **env):
    proc = subprocess.run(
        [sys.executable, "-c", code], cwd=cwd, text=True, capture_output=True,
        timeout=300, env={**os.environ, "PYTHONPATH": "", **env})
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


_LOAD = """
import importlib, importlib.util, json, sys
plugin = {plugin!r}
spec = importlib.util.spec_from_file_location(
    "organizer_installed", plugin + "/__init__.py",
    submodule_search_locations=[plugin])
pkg = importlib.util.module_from_spec(spec)
sys.modules["organizer_installed"] = pkg
spec.loader.exec_module(pkg)
tools = importlib.import_module("organizer_installed.tools")
"""


def test_bundled_core_matches_the_source():
    assert _builder().stale() == []


def test_installed_plugin_scans_without_the_repository(tmp_path):
    plugin = _installed(tmp_path)
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    shutil.copy(os.path.join(REPO_ROOT, "mock_samples",
                             "IMG_0042_receipt.png"), inbox)
    out = _run(_LOAD.format(plugin=str(plugin)) + f"""
out = json.loads(tools.organizer_scan(
    {{"folder": {str(inbox)!r}, "vision": "off"}}))
print(json.dumps({{"status": out["status"], "n": out.get("classified"),
                  "core": tools._execution.__file__,
                  "path": sys.path}}))
""", tmp_path)
    assert out["status"] == "success"
    assert out["n"] == 1
    assert out["core"].startswith(str(plugin))
    # The plugin has its own tools.py and schemas.py. On sys.path they
    # would replace Hermes's top-level `tools` package.
    assert str(plugin) not in out["path"]
    assert str(plugin.parent) not in out["path"]


def test_installed_plugin_ignores_a_neighbour_named_like_the_core(tmp_path):
    plugin = _installed(tmp_path)
    neighbour = plugin.parent / "hermes_organizer"
    neighbour.mkdir()
    (neighbour / "__init__.py").write_text("raise SystemExit('wrong core')")
    out = _run(_LOAD.format(plugin=str(plugin))
               + "print(json.dumps(tools._execution.__file__))", tmp_path)
    assert out.startswith(str(plugin))


def test_installed_dashboard_uses_the_installed_core(tmp_path):
    plugin = _installed(tmp_path)
    data = tmp_path / "data"
    data.mkdir()
    out = _run(f"""
import asyncio, importlib.util, json
spec = importlib.util.spec_from_file_location(
    "api", {str(plugin / 'dashboard' / 'plugin_api.py')!r})
api = importlib.util.module_from_spec(spec); spec.loader.exec_module(api)
print(json.dumps(asyncio.run(api.get_board())))
""", tmp_path, ORGANIZER_DATA_DIR=str(data), ORGANIZER_DRIVE_CHANNEL="demo")
    assert out["status"] == "success"
    assert out["data_dir"] == str(data)


def test_demo_runs_from_an_install(tmp_path):
    plugin = _installed(tmp_path)
    proc = subprocess.run(
        [sys.executable, str(plugin / "demo" / "demo_flow.py")],
        cwd=tmp_path, capture_output=True, text=True, timeout=300)
    assert proc.returncode == 0, proc.stderr
    assert "DEMO OK" in proc.stdout


class _Ctx:
    def __init__(self, settings=None):
        self.settings = settings or {}
        self.tools, self.skills, self.blueprints = [], {}, {}
        self.hooks = {}

    def register_hook(self, name, callback, **kwargs):
        self.hooks.setdefault(name, []).append(callback)

    def get_config(self, key, default=None):
        return self.settings.get(key, default)

    def register_tool(self, name, toolset, schema, handler):
        self.tools.append(name)

    def register_skill(self, name, path, description=""):
        self.skills[name] = path

    def register_automation_blueprint(self, key, **fields):
        self.blueprints[key] = fields


def test_register_provides_the_three_skills():
    ctx = _Ctx()
    _load_plugin().register(ctx)
    assert set(ctx.skills) == {
        "organizer-scan", "organizer-approve-execute",
        "organizer-verify-rollback"}
    for name, path in ctx.skills.items():
        front = path.read_text(encoding="utf-8").split("---")[1]
        assert yaml.safe_load(front)["name"] == name


def test_settings_are_read_per_call_from_the_host():
    """Teknium's review, item 6: the host's settings are read at the
    moment of each call, so each profile gets its own."""
    plugin = _load_plugin()
    values = {"vision_provider": "gemini"}
    plugin.register(_Ctx(values))
    try:
        assert plugin.tools.settings.vision_provider() == "gemini"
        values["vision_provider"] = "off"
        assert plugin.tools.settings.vision_provider() == "off"
    finally:
        plugin.tools.settings.bind(None)


def test_register_adds_the_approval_hook():
    plugin = _load_plugin()
    ctx = _Ctx()
    plugin.register(ctx)
    try:
        assert "pre_tool_call" in ctx.hooks
        assert plugin.tools.APPROVAL_HOOK_REGISTERED
    finally:
        plugin.tools.settings.bind(None)


def test_scheduled_scan_cannot_approve_or_execute():
    ctx = _Ctx()
    _load_plugin().register(ctx)
    prompt = ctx.blueprints["scan-new-files"]["prompt_template"]
    assert "Do not call organizer_approve, organizer_execute" in prompt


def test_drive_sign_in_is_declared_for_google_only():
    with open(os.path.join(PLUGIN_DIR, "plugin.yaml"), encoding="utf-8") as fh:
        manifest = yaml.safe_load(fh)
    [client] = manifest["oauth"]
    from hermes_organizer.drive_channel import OAUTH_ID

    assert client["id"] == OAUTH_ID
    assert client["hosts"] == ["www.googleapis.com"]
    declared = {e["name"] for e in manifest["optional_env"]}
    assert {client["client_id_env"], client["client_secret_env"]} <= declared


def test_every_surface_names_the_same_version():
    with open(os.path.join(PLUGIN_DIR, "plugin.yaml"), encoding="utf-8") as fh:
        version = yaml.safe_load(fh)["version"]
    for path, line in {
        "hermes-plugin/README.md": f"- **Version:** {version} ",
        "hermes-plugin/desktop/plugin.js": f"live page (v{version})",
        "run_mcp.py": f'"version": "{version}"',
    }.items():
        with open(os.path.join(REPO_ROOT, path), encoding="utf-8") as fh:
            assert line in fh.read(), path


def _environment_names(path):
    """Every environment variable a file reads by name. A name that is not
    written out where it is read is returned as ``<dynamic>``."""
    with open(path, encoding="utf-8") as fh:
        tree = ast.parse(fh.read())

    def is_environ(node):
        return isinstance(node, ast.Attribute) and node.attr == "environ"

    for node in ast.walk(tree):
        key = None
        if isinstance(node, ast.Subscript) and is_environ(node.value):
            key = node.slice
        elif isinstance(node, ast.Call) and node.args and isinstance(
                node.func, ast.Attribute) and (
                (node.func.attr == "get" and is_environ(node.func.value))
                or node.func.attr == "getenv"):
            key = node.args[0]
        if key is not None:
            yield key.value if isinstance(key, ast.Constant) else "<dynamic>"


def test_the_readme_names_every_environment_variable():
    """The README once said the plugin reads none inside Hermes, while the
    folder check looked at HERMES_HOME. What it reads, it says."""
    from hermes_organizer import settings

    read, dynamic = set(), set()
    for folder in ("hermes_organizer", "dashboard"):
        for name in os.listdir(os.path.join(PLUGIN_DIR, folder)):
            if name.endswith(".py"):
                names = set(_environment_names(
                    os.path.join(PLUGIN_DIR, folder, name)))
                if "<dynamic>" in names:
                    dynamic.add(name)
                read |= names - {"<dynamic>"}
    # The three places that read a name from a list: the settings below,
    # the keys (checked against plugin.yaml in test_vision.py), and
    # Windows's system folders.
    assert dynamic == {"settings.py", "credentials.py", "local_drive.py"}
    read |= {env_name for env_name, _default in settings.DEFAULTS.values()}
    read |= {"SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"}
    assert {"HERMES_HOME", "ORGANIZER_DATA_DIR", "CLOUDFLARE_MODEL"} <= read
    with open(os.path.join(PLUGIN_DIR, "README.md"), encoding="utf-8") as fh:
        named = set(re.findall(r"`([^`\s=]+)(?:=[^`]*)?`", fh.read()))
    assert read <= named, sorted(read - named)


def test_no_personal_details_in_the_repository():
    """A public README once carried the owner's name and email."""
    listed = subprocess.run(["git", "ls-files"], cwd=REPO_ROOT, text=True,
                            capture_output=True)
    if listed.returncode:
        import pytest
        pytest.skip("not a git checkout")
    for name in listed.stdout.splitlines():
        path = os.path.join(REPO_ROOT, name)
        if name.endswith(".png") or not os.path.isfile(path):
            continue
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        assert "@" + "gmail.com" not in text, name
