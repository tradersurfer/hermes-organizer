"""Renames and moves inside one folder on this computer.

``LocalWriter`` stands where ``DriveWriter`` does, so a local folder goes
through the same plan, approval, check and undo as Google Drive. It adds
what a plain file system does not give:

- An ID per file. A path stops naming a file the moment it moves, so a
  scan gives each file an ID and keeps an index of where it is now.
- Proof that a file is still the one that was scanned. Its contents are
  compared with the scan before every step; an edited or swapped file is
  left alone.
- Limits. Files only move inside the scanned folder, never through a
  link, never onto a name that is taken. System folders are read-only
  here.

There is no call in this module that removes a file or a folder.
"""
from __future__ import annotations

import base64
import ctypes
import ctypes.util
import errno
import hashlib
import json
import os
import re
import sys
import threading
import unicodedata

from . import drive_channel, workspace
from .errors import (
    DriveCliError,
    DriveTimeoutError,
    ExecutionError,
    FileChanged,
    FileInUse,
    LocalFileError,
)
from .execution import DRIVE_FOLDER_MIME, DriveWriter

KIND = "local"
ROOT_ID = "root"

# One index file per folder; every change reads, edits and saves it.
_INDEX_LOCK = threading.RLock()

_BAD_CHARS = re.compile(r'[\x00-\x1f<>:"/\\|?*]')
_WINDOWS_DEVICES = re.compile(r"(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?", re.I)
_SYSTEM_FOLDERS = ("/bin", "/boot", "/dev", "/etc", "/lib", "/lib64", "/proc",
                   "/sbin", "/sys", "/usr", "/System", "/Library",
                   "/Applications", "/private/etc")


# ---------------------------------------------------------------- folders


def _same_or_inside(path: str, parent: str) -> bool:
    path, parent = os.path.normcase(path), os.path.normcase(parent)
    return path == parent or path.startswith(parent.rstrip(os.sep) + os.sep)


def _hermes_homes() -> list[str]:
    """Every folder where Hermes keeps its own files: the active
    profile's home and, for a named profile, the Hermes root above it
    (which holds every other profile). ``HERMES_HOME`` only ever adds a
    folder to protect; it never removes one."""
    homes = []
    try:
        from hermes_constants import get_hermes_home
        home = str(get_hermes_home())
    except ImportError:
        home = None
    if home:
        homes.append(home)
        parent = os.path.dirname(os.path.abspath(home))
        if os.path.basename(parent) == "profiles":
            homes.append(os.path.dirname(parent))
    if os.environ.get("HERMES_HOME"):
        homes.append(os.environ["HERMES_HOME"])
    return homes


def why_not(folder: str) -> str | None:
    """Why files in this folder may be looked at but not moved, or None."""
    real = os.path.realpath(folder)
    if os.path.dirname(real) == real:
        return "it is the top of a drive"
    system = list(_SYSTEM_FOLDERS) if os.name != "nt" else [
        os.environ[k] for k in ("SystemRoot", "ProgramFiles",
                                "ProgramFiles(x86)", "ProgramData")
        if os.environ.get(k)]
    if any(_same_or_inside(real, os.path.realpath(p)) for p in system):
        return "it belongs to the operating system"
    if any(_same_or_inside(real, os.path.realpath(h))
           for h in _hermes_homes()):
        return "it is where Hermes keeps its own files"
    return None


def folder_path(root: str, folder: str) -> str:
    """The folder a person can open, from a local folder ID."""
    rel = _folder_rel(folder)
    return os.path.join(root, rel) if rel else root


def folder_id(rel: str) -> str:
    """The ID of a folder, from its path inside the scanned one."""
    if not rel:
        return ROOT_ID
    packed = base64.urlsafe_b64encode(os.fsencode(rel)).decode("ascii")
    return "dir-" + packed.rstrip("=")


def _folder_rel(folder: str) -> str:
    if folder == ROOT_ID:
        return ""
    if not folder.startswith("dir-"):
        raise LocalFileError(f"{folder!r} is not a folder in this scan")
    packed = folder[4:]
    return os.fsdecode(base64.urlsafe_b64decode(
        packed + "=" * (-len(packed) % 4)))


def _check_name(name: str) -> None:
    """Refuse a name that is not one plain name on every system."""
    if (not name or name in (".", "..") or _BAD_CHARS.search(name)
            or name[-1] in " ." or _WINDOWS_DEVICES.fullmatch(name)
            or len(os.fsencode(name)) > 240):
        raise LocalFileError(f"{name!r} cannot be used as a name here")


def _sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _held_open(exc: OSError) -> bool:
    """Did Windows refuse because another program has the file open?

    Only its two answers that mean exactly that count: a sharing violation
    (32) and a lock violation (33). A plain "access denied" can be the
    folder's own permissions, which would stop every file, so it does not.
    """
    return getattr(exc, "winerror", None) in (32, 33)


def _explain(exc: OSError) -> str:
    if isinstance(exc, FileExistsError):
        return "something with that name is already there"
    if isinstance(exc, PermissionError):
        return ("another program has it open, or this folder may not be "
                "changed. Close it and try again")
    if exc.errno == errno.EXDEV:
        return "the new folder is on another drive"
    return str(exc.strerror or exc)


def _outside() -> LocalFileError:
    return LocalFileError(
        "that path is outside the folder that was scanned, and files "
        "are only moved inside it")


def _check_rel(rel: str) -> None:
    """Refuse an index path that is not a plain relative path."""
    if not isinstance(rel, str) or not rel:
        raise _outside()
    if (os.path.isabs(rel) or rel.startswith(("/", "\\"))
            or (len(rel) >= 2 and rel[1] == ":")
            or "\\" in rel or "\x00" in rel):
        raise _outside()
    parts = rel.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise _outside()


_AT_FDCWD = -100
_RENAME_NOREPLACE = 1
_RENAME_EXCL = 0x00000004


def _rename_exclusive(source: str, target: str) -> None:
    """Rename ``source`` to ``target`` without replacing a file that is
    already there. Linux and macOS ``os.rename`` would overwrite."""
    if os.name == "nt":
        os.rename(source, target)
        return
    if sys.platform == "darwin":
        _renamex_np(source, target)
        return
    try:
        _renameat2(source, target)
        return
    except OSError as exc:
        if exc.errno not in (errno.ENOSYS, errno.EINVAL, errno.ENOTSUP):
            raise
    _link_then_drop_source(source, target)


def _renameat2(source: str, target: str) -> None:
    libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6",
                       use_errno=True)
    if not hasattr(libc, "renameat2"):
        raise OSError(errno.ENOSYS, "renameat2 is not available")
    libc.renameat2.argtypes = [
        ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p,
        ctypes.c_uint]
    libc.renameat2.restype = ctypes.c_int
    rc = libc.renameat2(
        _AT_FDCWD, os.fsencode(source), _AT_FDCWD, os.fsencode(target),
        _RENAME_NOREPLACE)
    if rc != 0:
        err = ctypes.get_errno()
        if err == errno.EEXIST:
            raise FileExistsError(err, os.strerror(err), target)
        raise OSError(err, os.strerror(err), target)


def _renamex_np(source: str, target: str) -> None:
    libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.dylib",
                       use_errno=True)
    if not hasattr(libc, "renamex_np"):
        _link_then_drop_source(source, target)
        return
    libc.renamex_np.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    libc.renamex_np.restype = ctypes.c_int
    rc = libc.renamex_np(os.fsencode(source), os.fsencode(target), _RENAME_EXCL)
    if rc != 0:
        err = ctypes.get_errno()
        if err == errno.EEXIST:
            raise FileExistsError(err, os.strerror(err), target)
        raise OSError(err, os.strerror(err), target)


def _link_then_drop_source(source: str, target: str) -> None:
    """Exclusive create of the new name, then drop the old one.

    ``os.link`` fails if ``target`` already exists, so a file that
    appears between the check and the move is never overwritten.
    """
    os.link(source, target)
    try:
        os.unlink(source)
    except OSError:
        try:
            os.unlink(target)
        except OSError:
            pass
        raise


# ------------------------------------------------------------------ index


def _key(root: str) -> str:
    return hashlib.sha256(os.fsencode(os.path.normcase(root))).hexdigest()[:16]


def _index_path(root: str) -> str:
    return os.path.join(workspace.data_dir(), f"local-index-{_key(root)}.json")


def log_name(root: str) -> str:
    """The execution log for one folder, kept apart from Drive's."""
    return f"execution-log-local-{_key(root)}.jsonl"


def _load_index(root: str) -> dict:
    """What earlier scans recorded. A damaged index is an error: guessing
    would lose the way back for files that already moved."""
    try:
        with open(_index_path(root), encoding="utf-8") as fh:
            doc = json.load(fh)
        if doc["root"] != root or not isinstance(doc["files"], dict):
            raise ValueError("it describes another folder")
        return doc
    except FileNotFoundError:
        return {"version": 1, "root": root, "files": {}}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ExecutionError(
            f"The record of this folder could not be read: {exc}") from exc


def register(folder: str, results: list) -> tuple[list, dict | None, str | None]:
    """Give scanned files the IDs a later move needs.

    Returns (results, store, reason). ``store`` goes in the proposals file
    and names this folder as the place to change; it is None, with the
    reason, when files here may only be looked at.
    """
    reason = why_not(folder)
    if reason:
        return results, None, reason
    root = os.path.realpath(folder)
    out = []
    with _INDEX_LOCK:
        index = _load_index(root)
        files = index["files"]
        for result in results:
            meta = result.metadata
            rel, sha = meta.original_name, meta.content_hash
            base = "local-" + hashlib.sha256("\0".join(
                (_key(root), rel, sha)).encode("utf-8", "surrogatepass")
            ).hexdigest()[:32]
            # A second download of a file that already moved has the same
            # name and contents. It is another file, so it gets another ID.
            file_id, n = base, 1
            while files.get(file_id, {"path": rel})["path"] != rel:
                n += 1
                file_id = f"{base}-{n}"
            files.setdefault(file_id, {
                "path": rel, "next": None, "name": rel, "sha256": sha,
                "mimeType": meta.mime_type})
            out.append(result.model_copy(update={
                "metadata": meta.model_copy(update={
                    "file_id": file_id, "source_folder_ids": [ROOT_ID]})}))
        workspace.write_json(_index_path(root), index)
    return out, {"kind": KIND, "root": root}, None


# ----------------------------------------------------------------- writer


class LocalWriter(DriveWriter):
    """The write channel for one scanned folder on this computer."""

    place = "this computer"

    def __init__(self, root: str) -> None:
        super().__init__()
        reason = why_not(root)
        if reason:
            raise ExecutionError(f"Files in {root} are not moved: {reason}.")
        if os.path.realpath(root) != root or not os.path.isdir(root):
            raise ExecutionError(
                f"The folder {root} is not there any more. Is a drive "
                "unplugged?")
        self.root = root
        self.store = {"kind": KIND, "root": root}

    def _run(self, args: list[str]) -> dict:
        raise ExecutionError("a local run never calls Google Drive")

    @staticmethod
    def name_key(name: str) -> str:
        # Windows and macOS treat A.png and a.png as one file, and macOS
        # has two spellings of an accented letter.
        return unicodedata.normalize("NFC", name).casefold()

    # -- where things are

    def _folder(self, folder: str) -> str:
        """The real path of a folder ID, checked to be a plain folder
        inside the scanned one with no link on the way."""
        rel = _folder_rel(folder)
        path = self.root
        for part in rel.split("/") if rel else []:
            _check_name(part)
            path = os.path.join(path, part)
        if os.path.normcase(os.path.realpath(path)) != os.path.normcase(path):
            raise LocalFileError(
                f"{path} is a link to somewhere else, and files are only "
                "moved inside the folder that was scanned")
        if not os.path.isdir(path):
            raise LocalFileError(f"{path} is not a folder")
        return path

    def _full(self, rel: str) -> str:
        """The path of ``rel`` inside the scanned folder.

        ``..``, absolute paths, and any path whose real location (after
        following links) is outside the scanned folder are refused.
        """
        _check_rel(rel)
        path = os.path.join(self.root, *rel.split("/"))
        real_root = os.path.realpath(self.root)
        real = os.path.realpath(path)
        if not _same_or_inside(real, real_root):
            raise _outside()
        parent = os.path.realpath(os.path.dirname(path))
        if not _same_or_inside(parent, real_root):
            raise _outside()
        return path

    def _locate(self, entry: dict) -> str:
        """Where the file is now. ``next`` is set only while a rename is
        under way, so a run that was cut off is found on either side."""
        changed = False
        for rel in (entry["path"], entry.get("next")):
            if not rel:
                continue
            path = self._full(rel)
            if os.path.islink(path) or not os.path.isfile(path):
                continue
            try:
                if _sha256(path) == entry["sha256"]:
                    return rel
            except OSError as exc:
                raise DriveCliError(
                    f"{path} could not be opened: {_explain(exc)}") from exc
            changed = True
        if changed:
            raise FileChanged(
                "its contents changed since it was scanned")
        raise DriveCliError("file not found in the scanned folder")

    def _entry(self, index: dict, file_id: str) -> dict:
        entry = index["files"].get(file_id)
        if entry is None:
            raise DriveCliError("file not found in the scanned folder")
        return entry

    # -- reads

    def get_file(self, file_id: str) -> dict:
        with _INDEX_LOCK:
            entry = self._entry(_load_index(self.root), file_id)
            rel = self._locate(entry)
        parent, _, name = rel.rpartition("/")
        return {"id": file_id, "name": name, "mimeType": entry["mimeType"],
                "parents": [folder_id(parent)]}

    def find_child(self, parent_id: str, name: str,
                   mime_type: str | None = None) -> dict | None:
        same = [c for c in self.list_children(parent_id)
                if self.name_key(c["name"]) == self.name_key(name)]
        if not same:
            return None
        child = next((c for c in same if c["name"] == name), same[0])
        if mime_type and child["mimeType"] != mime_type:
            raise LocalFileError(
                f"{name!r} is needed as a folder, but a file or a link with "
                "that name is in the way")
        return child

    def list_children(self, folder: str) -> list[dict]:
        path, rel = self._folder(folder), _folder_rel(folder)
        with _INDEX_LOCK:
            known = {e["path"]: i
                     for i, e in _load_index(self.root)["files"].items()}
        out = []
        with os.scandir(path) as entries:
            for e in entries:
                child = f"{rel}/{e.name}" if rel else e.name
                is_folder = e.is_dir(follow_symlinks=False)
                out.append({
                    "id": folder_id(child) if is_folder
                    else known.get(child, f"file {child}"),
                    "name": e.name, "parents": [folder],
                    "mimeType": DRIVE_FOLDER_MIME if is_folder else "file"})
        return sorted(out, key=lambda c: c["name"])

    # -- writes

    def create_folder(self, name: str, parent_id: str) -> str:
        _check_name(name)
        parent, rel = self._folder(parent_id), _folder_rel(parent_id)
        try:
            os.mkdir(os.path.join(parent, name))
        except OSError as exc:
            raise LocalFileError(
                f"the folder {name!r} could not be made: "
                f"{_explain(exc)}") from exc
        self.write_calls += 1
        return folder_id(f"{rel}/{name}" if rel else name)

    def update_file(self, file_id: str, name: str | None = None,
                    add_parents: list[str] | None = None,
                    remove_parents: list[str] | None = None) -> dict:
        """Rename and/or move one file, in one step."""
        with _INDEX_LOCK:
            index = _load_index(self.root)
            entry = self._entry(index, file_id)
            here = self._locate(entry)
            parent, _, current = here.rpartition("/")
            name = current if name is None else name
            if name != entry["name"]:
                # Its own old name is always allowed: that is the way back.
                _check_name(name)
            if add_parents:
                parent = _folder_rel(add_parents[0])
            target_folder = self._folder(folder_id(parent))
            there = f"{parent}/{name}" if parent else name
            source, target = self._full(here), os.path.join(target_folder, name)
            if not _same_or_inside(os.path.realpath(os.path.dirname(target)),
                                   os.path.realpath(self.root)):
                raise _outside()
            self._refuse_if_taken(source, target, name)

            # Written down first, so a run cut off right after the rename
            # still knows where the file went.
            entry.update(path=here, next=there)
            try:
                workspace.write_json(_index_path(self.root), index)
            except OSError as exc:
                raise LocalFileError(
                    f"the move could not be recorded, so it was not made: "
                    f"{_explain(exc)}") from exc
            try:
                # Same file, different case: exclusive rename would see
                # the name as taken. That is the way to change only case.
                if (os.path.lexists(target)
                        and os.path.normpath(source).casefold()
                        == os.path.normpath(target).casefold()
                        and os.path.samefile(source, target)):
                    os.rename(source, target)
                else:
                    _rename_exclusive(source, target)
            except OSError as exc:
                error = FileInUse if _held_open(exc) else LocalFileError
                raise error(
                    f"{current!r} could not be moved: "
                    f"{_explain(exc)}") from exc
            self.write_calls += 1
            entry.update(path=there, next=None)
            try:
                workspace.write_json(_index_path(self.root), index)
            except OSError as exc:
                raise DriveTimeoutError(
                    f"{current!r} was moved, but the record of it could not "
                    f"be finished: {_explain(exc)}") from exc
        return {"id": file_id, "name": name, "parents": [folder_id(parent)]}

    @staticmethod
    def _refuse_if_taken(source: str, target: str, name: str) -> None:
        """A rename replaces what is there on Linux and macOS, so look
        first. Changing only upper or lower case finds the file itself."""
        if not os.path.lexists(target):
            return
        if (os.path.normpath(source).casefold()
                == os.path.normpath(target).casefold()
                and os.path.samefile(source, target)):
            return
        raise LocalFileError(
            f"{name!r} is already there, and nothing is ever overwritten")


# -------------------------------------------------------- choosing a writer


def refuse_in_demo() -> None:
    """Practice runs promise that no real file is touched."""
    if drive_channel.channel_name() == "demo":
        raise ExecutionError(
            "The demo is on, and it never touches real files. Leave the "
            "demo in the Organizer page first.")


def writer_for(store: dict | None) -> DriveWriter:
    """The writer for a proposals file or log: this computer or Drive."""
    if not store:
        return DriveWriter()
    if store.get("kind") != KIND or not isinstance(store.get("root"), str):
        raise ExecutionError("This file names a place that is not known here.")
    refuse_in_demo()
    return LocalWriter(store["root"])


def store_of_log(records: list[dict]) -> dict | None:
    """The one place a log's changes were made in."""
    stores = {json.dumps(r.get("store"), sort_keys=True)
              for r in records if "file_id" in r}
    if len(stores) > 1:
        raise ExecutionError(
            "This log mixes changes from more than one place.")
    return json.loads(stores.pop()) if stores else None
