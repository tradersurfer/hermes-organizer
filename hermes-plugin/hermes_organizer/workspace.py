"""The folder the tools write to and the dashboard pane reads from.

Both sides must agree on it, or the pane stays empty while the tools
work. In order:

1. ``ORGANIZER_DATA_DIR``, when set.
2. Inside Hermes: ``<HERMES_HOME>/plugin-data/hermes-organizer/``, the
   per-plugin folder that survives plugin updates.
3. Otherwise the current directory (the standalone CLI).
"""
from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone

PLUGIN_NAME = "hermes-organizer"
ACTIVITY_FILE = "organizer-activity.json"
SEEN_FILE = "organizer-seen.json"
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


def data_dir() -> str:
    """The shared data folder."""
    return (os.environ.get("ORGANIZER_DATA_DIR")
            or _hermes_data_dir() or os.getcwd())


def is_managed() -> bool:
    """True when there is a dedicated data folder (not just the cwd)."""
    return bool(os.environ.get("ORGANIZER_DATA_DIR") or _hermes_data_dir())


def resolve(path: str) -> str:
    """Put a bare file name in the data folder; leave real paths alone.

    An agent that passes ``proposals.json`` means "the usual place". Left
    to the process's working directory, the pane would never see it.
    """
    if not path or not is_managed():
        return path
    if os.path.isabs(path) or os.path.dirname(path):
        return path
    return os.path.join(data_dir(), path)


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
    """Live progress of one scan or execution, for the pane.

    Reporting must never break the work it reports on, so write errors
    are swallowed here and only here. Without a data folder there is no
    pane to report to, and nothing is written.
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
