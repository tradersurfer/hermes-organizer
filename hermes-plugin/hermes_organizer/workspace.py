"""The folder the tools write to and the dashboard page reads from.

Both sides must agree on it, or the page stays empty while the tools
work. In order:

1. ``ORGANIZER_DATA_DIR``, when set.
2. Inside Hermes: ``<HERMES_HOME>/plugin-data/hermes-organizer/``, the
   per-plugin folder that survives plugin updates.
3. Otherwise the current directory (the standalone CLI).

While the page's demo is on, both use a practice folder inside it.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timezone

PLUGIN_NAME = "hermes-organizer"
ACTIVITY_FILE = "organizer-activity.json"
SEEN_FILE = "organizer-seen.json"
DEMO_FILE = "organizer-demo.json"
DEFAULT_LOG = "execution-log.jsonl"

# A run that has not reported for this long is shown as stalled, not live.
STALE_AFTER_SECONDS = 600


def _hermes_data_dir() -> str | None:
    try:
        from plugins.plugin_storage import plugin_data_dir
    except ImportError:
        return None
    try:
        return str(plugin_data_dir(PLUGIN_NAME))
    except OSError:
        return None


def base_dir() -> str:
    """The data folder for real files."""
    return (os.environ.get("ORGANIZER_DATA_DIR")
            or _hermes_data_dir() or os.getcwd())


def _demo_folder() -> str | None:
    """The practice folder when the demo is on.

    Anything unexpected in the switch file means "off": a damaged file
    must never point the tools somewhere else.
    """
    base = base_dir()
    try:
        with open(os.path.join(base, DEMO_FILE), encoding="utf-8") as fh:
            doc = json.load(fh)
        name = doc["folder"] if doc.get("on") is True else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    if not isinstance(name, str) or not re.fullmatch(r"demo-[0-9-]+", name):
        return None
    folder = os.path.join(base, name)
    return folder if os.path.isdir(folder) else None


def demo_on() -> bool:
    """True while the page's demo is on. The data folder and the Drive
    channel both follow this one answer, so practice files and real ones
    are never mixed."""
    return _demo_folder() is not None


def set_demo(folder: str | None) -> None:
    """Turn the demo on for a folder made by ``demo_mode``, or off."""
    write_json(os.path.join(base_dir(), DEMO_FILE),
               {"on": folder is not None, "folder": folder})


def data_dir() -> str:
    """The shared data folder: the practice one while the demo is on."""
    return _demo_folder() or base_dir()


def is_managed() -> bool:
    """True when there is a dedicated data folder (not just the cwd)."""
    return bool(os.environ.get("ORGANIZER_DATA_DIR") or _hermes_data_dir())


def resolve(path: str) -> str:
    """Put a bare file name in the data folder; leave real paths alone.

    An agent that passes ``proposals.json`` means "the usual place". Left
    to the process's working directory, the page would never see it.
    """
    if not path or not is_managed():
        return path
    if os.path.isabs(path) or os.path.dirname(path):
        return path
    return os.path.join(data_dir(), path)


_HOME_FOLDERS = ("Downloads", "Desktop", "Documents", "Pictures")


def named_folder(said: str) -> str:
    """The full path for a folder named the way people say it.

    "my downloads" and "the Downloads folder" mean the one in the user's
    home. Anything else is taken as a path.
    """
    words = re.sub(r"\b(my|the|folder)\b", " ", said.lower()).split()
    for name in _HOME_FOLDERS:
        if words == [name.lower()] and not os.path.dirname(said):
            return os.path.join(os.path.expanduser("~"), name)
    return os.path.abspath(os.path.expanduser(said))


def stamp() -> str:
    """Sortable timestamp for generated file names."""
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")[:-3]


def write_json(path: str, doc: dict) -> None:
    """Write a JSON file atomically: a reader sees the old file or the
    new one, never half of one."""
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".organizer-", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=2)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class Activity:
    """Live progress of one scan or execution, for the page.

    Reporting must never break the work it reports on, so write errors
    are swallowed here and only here. Without a data folder there is no
    page to report to, and nothing is written.
    """

    def __init__(self, kind: str) -> None:
        self._path = (os.path.join(data_dir(), ACTIVITY_FILE)
                      if is_managed() else None)
        self._doc: dict = {
            "kind": kind, "phase": "running", "done": 0, "total": None,
            "current": None, "note": None,
            "started_at": datetime.now(timezone.utc).isoformat(),
        }

    def update(self, **fields) -> None:
        self._doc.update(fields)
        self._doc["updated_at"] = datetime.now(timezone.utc).isoformat()
        if self._path is None:
            return
        try:
            write_json(self._path, self._doc)
        except OSError:
            pass

    def finish(self, note: str | None = None) -> None:
        self.update(phase="done", current=None, note=note)

    def fail(self, note: str) -> None:
        self.update(phase="failed", current=None, note=note[:300])


def read_activity(folder: str | None = None) -> dict | None:
    """The last reported activity, marked ``stalled`` when it went quiet."""
    path = os.path.join(folder or data_dir(), ACTIVITY_FILE)
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        if not isinstance(doc, dict):
            return None
        updated = datetime.fromisoformat(doc["updated_at"])
        age = (datetime.now(timezone.utc) - updated).total_seconds()
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if doc.get("phase") == "running" and age > STALE_AFTER_SECONDS:
        doc["phase"] = "stalled"
    return doc


class SeenFiles:
    """Which files an earlier scan already covered, unchanged since.

    Lets a scheduled scan look at new files only. A file counts as new
    again when its modified time or size changes.
    """

    def __init__(self, path: str) -> None:
        self._path = path
        try:
            with open(path, encoding="utf-8") as fh:
                doc = json.load(fh)
            self._seen = dict(doc["files"])
        except (OSError, ValueError, KeyError, TypeError):
            self._seen = {}

    @staticmethod
    def _fingerprint(f) -> str:
        return f"{f.modified_time or ''}|{f.size_bytes or ''}"

    def is_new(self, f) -> bool:
        return self._seen.get(f.file_id) != self._fingerprint(f)

    def mark(self, f) -> None:
        self._seen[f.file_id] = self._fingerprint(f)

    def save(self) -> None:
        write_json(self._path, {"version": 1, "files": self._seen})
