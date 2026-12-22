"""The demo scripts must run with any Python on the machine: Hermes keeps
the OCR package in an environment of its own that nobody finds by hand."""
import importlib.util
import os

import pytest

DEMO = os.path.join(os.path.dirname(__file__), "..", "hermes-plugin", "demo",
                    "demo_flow.py")


@pytest.fixture
def demo():
    spec = importlib.util.spec_from_file_location("demo_flow_under_test", DEMO)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _env(home, name, python, lib, with_ocr=True):
    venv = home / "installs" / "abc" / "environments" / name / "venv"
    exe = venv / python
    exe.parent.mkdir(parents=True)
    exe.write_text("")
    site = venv / lib
    site.mkdir(parents=True)
    if with_ocr:
        (site / "rapidocr_onnxruntime").mkdir()
    return str(exe)


@pytest.mark.parametrize("python,lib", [
    ("bin/python", "lib/python3.14/site-packages"),
    ("Scripts/python.exe", "Lib/site-packages"),
])
def test_finds_the_hermes_environment_that_has_ocr(demo, tmp_path, python, lib):
    _env(tmp_path, "without", python, lib, with_ocr=False)
    wanted = _env(tmp_path, "with", python, lib)
    plugin = tmp_path / "plugins" / "hermes-organizer"
    assert demo.hermes_python(str(plugin)) == wanted


def test_a_checkout_has_no_hermes_environment(demo, tmp_path):
    assert demo.hermes_python(str(tmp_path / "repo" / "hermes-plugin")) is None


def test_reruns_itself_there_only_when_ocr_is_missing(demo, monkeypatch):
    runs = []
    monkeypatch.setattr(demo, "hermes_python", lambda: "/hermes/python")
    monkeypatch.setattr(demo.subprocess, "call",
                        lambda cmd, **kw: runs.append((cmd, kw)) or 7)
    monkeypatch.setattr(demo.sys, "argv", ["seed_demo.py", "--data-dir", "x"])

    monkeypatch.setattr(demo.importlib.util, "find_spec", lambda _n: object())
    demo.use_hermes_python()
    assert runs == []

    monkeypatch.setattr(demo.importlib.util, "find_spec", lambda _n: None)
    monkeypatch.delenv("HERMES_ORGANIZER_DEMO_RERUN", raising=False)
    with pytest.raises(SystemExit) as stop:
        demo.use_hermes_python()
    assert stop.value.code == 7
    assert runs[0][0] == ["/hermes/python", "seed_demo.py", "--data-dir", "x"]

    # Never twice: the second run would loop.
    monkeypatch.setenv("HERMES_ORGANIZER_DEMO_RERUN", "1")
    demo.use_hermes_python()
    assert len(runs) == 1
