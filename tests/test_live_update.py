"""An update while Hermes keeps running must bring the new engine too.

Hermes re-imports ``dashboard/plugin_api.py`` after an update and leaves
every other module in ``sys.modules``. The page code must not pick up the
engine the previous version left there.
"""
import importlib.util
import shutil
import sys
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parent.parent / "hermes-plugin"


def _import_api(plugin_dir):
    spec = importlib.util.spec_from_file_location(
        "hermes_dashboard_plugin_hermes-organizer",
        plugin_dir / "dashboard" / "plugin_api.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def installed(tmp_path, monkeypatch):
    """The plugin folder alone, as Hermes installs it."""
    for name in [n for n in sys.modules
                 if n.split(".")[0] in ("hermes_plugin", "hermes_organizer_plugin")]:
        monkeypatch.delitem(sys.modules, name)
    before = set(sys.modules)
    target = tmp_path / "plugins" / "hermes-organizer"
    shutil.copytree(PLUGIN, target,
                    ignore=shutil.ignore_patterns("__pycache__"))
    yield target
    for name in set(sys.modules) - before:
        if name.split(".")[0].startswith("hermes_") and "organizer" in str(
                getattr(sys.modules[name], "__file__", "")):
            sys.modules.pop(name)


def test_page_uses_the_updated_engine_without_a_restart(installed):
    old, err = _import_api(installed)._load_tools()
    assert err is None

    core = installed / "hermes_organizer" / "workspace.py"
    core.write_text(core.read_text(encoding="utf-8")
                    + "\n\ndef added_by_the_update():\n    return True\n",
                    encoding="utf-8")

    new, err = _import_api(installed)._load_tools()
    assert err is None
    assert new.workspace.added_by_the_update()
    assert not hasattr(old.workspace, "added_by_the_update")


def test_one_page_keeps_one_engine(installed):
    api = _import_api(installed)
    assert api._load_tools()[0] is api._load_tools()[0]
