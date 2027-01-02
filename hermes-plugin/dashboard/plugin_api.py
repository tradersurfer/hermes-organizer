"""Hermes Organizer dashboard backend.

FastAPI router mounted under ``/api/plugins/hermes-organizer/`` by the
Hermes gateway (see the Desktop Plugin SDK docs: a plugin's
``dashboard/manifest.json`` declares ``{"name": "<id>", "api":
"plugin_api.py"}``, and the page reaches it through ``ctx.rest`` /
``ctx.socket``). The page (``desktop/plugin.js``) is the only client.

What this module does:
  - Reads the proposals / approvals / execution-log files the agent
    tools wrote, from one data directory, and serves them as JSON.
  - Approve / plan / execute / rollback / verify go through the
    existing tool handlers (the plugin's tools.py) and the core gates
    (proposals.py + execution.py). Nothing here re-implements approval
    or execution logic, and nothing here touches Drive directly.
  - Runs that work off the event loop. A handler can take minutes
    (one Drive call a second), and this router shares its process with
    the whole gateway.

What it never does:
  - Never reads or writes outside the data directory. Every file
    name is resolved inside it; ``..`` and absolute paths are
    refused, mirroring the ``ctx.rest`` traversal rule.
  - Never accepts credential-like values in a request body, and
    never echoes one.
  - Never deletes anything. There is no delete call in this module.

FastAPI is provided by the Hermes gateway at mount time. When it
cannot be imported (local dev / tests), a minimal stand-in records
routes so the module still imports and the handlers stay testable
with plain async calls. The stand-in is not a server — it only
exists so the handlers can be exercised without the gateway.
"""
from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import json
import os
import sys
import threading
from pathlib import Path

# ---------------------------------------------------------------- FastAPI

try:
    from fastapi import APIRouter, WebSocket  # type: ignore

    _HAVE_FASTAPI = True
except ImportError:  # pragma: no cover - local dev / tests without FastAPI
    _HAVE_FASTAPI = False

    class APIRouter:  # type: ignore[no-redef]
        """Stand-in: records (method, path, handler), serves nothing."""

        def __init__(self) -> None:
            self.routes: list[tuple[str, str, object]] = []

        def _register(self, method: str, path: str):
            def deco(fn):
                self.routes.append((method, path, fn))
                return fn

            return deco

        def get(self, path: str):
            return self._register("GET", path)

        def post(self, path: str):
            return self._register("POST", path)

        def websocket(self, path: str):
            return self._register("WS", path)

    class WebSocket:  # type: ignore[no-redef]
        """Typing placeholder; tests use a fake with the same methods."""


router = APIRouter()

# ---------------------------------------------------------------- paths

_DASHBOARD_DIR = Path(__file__).resolve().parent
_PLUGIN_DIR = _DASHBOARD_DIR.parent
_REPO_ROOT = _PLUGIN_DIR.parent

PLUGIN_ID = "hermes-organizer"


def get_data_dir() -> str:
    """Folder holding proposals / approvals / execution-log files.

    The same rule the tools use, from the same function: the page and
    the tools must look at one folder.
    """
    tools_mod, _err = _load_tools()
    if tools_mod is not None and tools_mod.workspace is not None:
        return tools_mod.workspace.data_dir()
    # The core did not load. Inside Hermes the folder is still this
    # profile's own, never one named by the shared environment.
    try:
        from plugins.plugin_storage import plugin_data_dir
    except ImportError:
        return os.environ.get("ORGANIZER_DATA_DIR") or os.getcwd()
    return str(plugin_data_dir(PLUGIN_ID))


def _safe_path(name: str) -> str:
    """Resolve ``name`` inside the data directory, or refuse it.

    Mirrors the ``ctx.rest`` traversal rule: no absolute paths, no
    ``..`` segments, and the resolved path must stay inside the data
    directory. Returns the absolute path as a string.
    """
    if not isinstance(name, str) or not name:
        raise ValueError("a file name is required")
    if os.path.isabs(name):
        raise ValueError(f"refused absolute path: {name!r}")
    parts = Path(name).parts
    if ".." in parts:
        raise ValueError(f"refused path outside the data directory: {name!r}")
    root = Path(get_data_dir()).resolve()
    target = (root / name).resolve()
    if target != root and root not in target.parents:
        raise ValueError(f"refused path outside the data directory: {name!r}")
    return str(target)


def _list_data_files() -> dict:
    """Proposals / approvals / execution-log files in the data dir."""
    root = Path(get_data_dir())
    if not root.is_dir():
        return {"proposals": [], "approvals": [], "logs": []}
    return {
        "proposals": sorted(p.name for p in root.glob("*proposals*.json")),
        "approvals": sorted(p.name for p in root.glob("*approvals*.json")),
        "logs": sorted(p.name for p in root.glob("execution-log*.jsonl")),
    }


def _latest(files: list[str]) -> str | None:
    """Most recently modified file name, or None when there is none."""
    if not files:
        return None
    root = Path(get_data_dir())
    return max(files, key=lambda n: (root / n).stat().st_mtime).replace("\\", "/")


def _read_json(name: str) -> dict:
    with open(_safe_path(name), encoding="utf-8") as fh:
        doc = json.load(fh)
    if not isinstance(doc, dict):
        raise ValueError(f"{name}: expected a JSON object at the top level")
    return doc


def _read_jsonl(name: str) -> list[dict]:
    records: list[dict] = []
    with open(_safe_path(name), encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                records.append(json.loads(line))
    return records


def _summarize(doc: dict) -> dict:
    """Counts the page shows for one proposals/approvals document."""
    entries = doc.get("proposals", []) if isinstance(doc, dict) else []
    actionable = [e for e in entries if e.get("proposed_filename")]
    return {
        "entries": len(entries),
        "actionable": len(actionable),
        "approved": sum(1 for e in actionable if e.get("approved") is True),
        "flagged_for_review": len(entries) - len(actionable),
        "look_only": bool(doc.get("look_only")) if isinstance(doc, dict) else False,
    }


# ---------------------------------------------------------------- tools

_TOOLS = None
_TOOLS_ERROR: str | None = None


def _load_tools():
    """Load the plugin's tools module. Returns (module, error).

    The plugin directory may be hyphenated, so it is loaded by path.
    Cached after the first load. ``hermes_plugin`` is a generic name:
    when another plugin already holds it, this one uses its own.

    After an update Hermes re-imports this file but leaves the engine it
    loaded in ``sys.modules``. So the first load here always reads the
    engine from disk, and never reuses one an older version left behind.
    """
    global _TOOLS, _TOOLS_ERROR
    if _TOOLS is not None:
        return _TOOLS, None
    if _TOOLS_ERROR is not None:
        return None, _TOOLS_ERROR
    init = _PLUGIN_DIR / "__init__.py"
    try:
        name = "hermes_plugin"
        loaded = sys.modules.get(name)
        if loaded is not None and Path(
                getattr(loaded, "__file__", None) or "").resolve() != init:
            name = "hermes_organizer_plugin"
        for stale in [n for n in list(sys.modules)  # imports run concurrently
                      if n == name or n.startswith(name + ".")]:
            sys.modules.pop(stale, None)
        spec = importlib.util.spec_from_file_location(
            name, init, submodule_search_locations=[str(_PLUGIN_DIR)])
        pkg = importlib.util.module_from_spec(spec)
        sys.modules[name] = pkg
        spec.loader.exec_module(pkg)
        _TOOLS = importlib.import_module(f"{name}.tools")
        return _TOOLS, None
    except Exception as exc:  # noqa: BLE001 - degraded, never crash the API
        _TOOLS_ERROR = f"Organizer tools unavailable: {exc}"
        return None, _TOOLS_ERROR


def _refuse_credentials(body: dict) -> None:
    """Refuse credential-like keys or values in a request body.

    The tool handlers' own rule. Credentials come from the host, never
    from a request, and are never echoed back.
    """
    if not isinstance(body, dict):
        raise ValueError("request body must be a JSON object")
    tools_mod, err = _load_tools()
    if tools_mod is None or tools_mod._CORE is None:
        raise ValueError(err or tools_mod._CORE_ERROR)
    problem = tools_mod.credential_problem(body)
    if problem:
        raise ValueError(problem)


def _call_tool(name: str, args: dict, **kwargs) -> dict:
    """Call one tool handler and parse its JSON."""
    tools_mod, err = _load_tools()
    if tools_mod is None:
        return {"status": "error", "error": err}
    try:
        raw = getattr(tools_mod, name)(args, **kwargs)
        payload = json.loads(raw)
        return payload if isinstance(payload, dict) else {
            "status": "error", "error": f"{name} returned non-object JSON"}
    except Exception as exc:  # noqa: BLE001 - handlers never raise; be safe
        return {"status": "error", "error": f"{name} failed: {exc}"}


# One file-changing run at a time. This lock keeps two runs from
# interleaving; it grants nothing. Permission to write is the core's
# single-use token, minted inside the handler for that one call.
_RUN_LOCK = threading.Lock()

_BUSY = {
    "status": "error",
    "error": "Another run is still going. Wait for it to finish, then "
             "try again. Nothing was changed by this request.",
}


async def _call_writer(name: str, args: dict) -> dict:
    """Call a handler that may change files, one at a time, off the loop."""

    def work() -> dict:
        if not args.get("execute"):
            return _call_tool(name, args)
        if not _RUN_LOCK.acquire(blocking=False):
            return dict(_BUSY)
        try:
            # The pane's own button press is the user's yes for this run.
            return _call_tool(name, args, approved_in_pane=True)
        finally:
            _RUN_LOCK.release()

    return await asyncio.to_thread(work)


def _execute_flag(body: dict) -> bool:
    """Only a real JSON ``true`` executes."""
    value = body.get("execute", False)
    if not isinstance(value, bool):
        raise ValueError("'execute' must be true or false")
    return value


def _broadcast(event: str, payload: dict) -> None:
    """Push a plugin event to connected desktop clients, if possible.

    Uses the documented gateway door (``hermes_cli.plugin_events``);
    outside the gateway the import fails and this is a silent no-op.
    The socket + polling in the page stay the primary feed either way.
    """
    try:
        from hermes_cli.plugin_events import broadcast_plugin_event
    except Exception:
        return
    try:
        broadcast_plugin_event(PLUGIN_ID, event, payload)
    except Exception:
        pass


# ---------------------------------------------------------------- reads


def _read_all(names: list[str], read) -> list:
    """Every readable file, oldest first. An unreadable one is skipped
    here and reported by the endpoint that names it."""
    root = Path(get_data_dir())
    out = []
    for name in sorted(names, key=lambda n: (root / n).stat().st_mtime):
        with contextlib.suppress(OSError, ValueError):
            out.append(read(name))
    return out


def _latest_doc(files: list[str]) -> dict | None:
    latest = _latest(files)
    if latest is None:
        return None
    try:
        doc = _read_json(latest)
    except (OSError, ValueError) as exc:
        return {"file": latest, "error": str(exc)}
    return {"file": latest, "summary": _summarize(doc), "doc": doc}


def _build_state() -> dict:
    files = _list_data_files()
    log = _latest(files["logs"])
    latest_log = None
    if log:
        try:
            records = _read_jsonl(log)
            latest_log = {
                "file": log,
                "records": len(records),
                "executed": sum(1 for r in records if "file_id" in r),
            }
        except (OSError, ValueError) as exc:
            latest_log = {"file": log, "error": str(exc)}
    return {
        "status": "success",
        "data_dir": get_data_dir(),
        "files": files,
        "latest": {
            "proposals": _latest_doc(files["proposals"]),
            "approvals": _latest_doc(files["approvals"]),
            "log": latest_log,
        },
    }


@router.get("/state")
async def get_state() -> dict:
    """Whole dashboard state in one call: file lists + latest docs."""
    return await asyncio.to_thread(_build_state)


def _open_batches(approvals: list[str], logs: list[list[dict]],
                  board) -> list[dict]:
    """Approved batches not finished yet, newest first. A run after the
    approval uses it up, even when that run is undone later."""
    root = Path(get_data_dir())
    executed = board.executed_at(logs)
    out = []
    for name in sorted(approvals, reverse=True,
                       key=lambda n: (root / n).stat().st_mtime):
        try:
            doc = _read_json(name)
            source = doc.get("approval_source") or {}
            proposals = str(source.get("proposals_file") or "")
            wanted = board.approvals_at([doc])
            if not proposals or not Path(_safe_path(proposals)).is_file():
                continue
        except (OSError, ValueError, AttributeError):
            continue
        waiting = [k for k, given in wanted.items()
                   if k not in executed or executed[k] < given]
        if waiting:
            out.append({"proposals_file": proposals, "approvals_file": name,
                        "files": len(wanted), "waiting": len(waiting),
                        "approved_at": source.get("recorded_at")})
    return out


def _log_store(name: str) -> dict | None:
    """The place a log's changes were made in; None is Google Drive."""
    with contextlib.suppress(OSError, ValueError, AttributeError):
        for record in _read_jsonl(name):
            if "file_id" in record:
                return record.get("store")
    return None


def _latest_log_of(logs: list[str], store: dict | None) -> str | None:
    """The newest log of one place, so Check and Undo work on the files
    the page is showing."""
    return _latest([n for n in logs if _log_store(n) == store])


def _build_board(file: str | None) -> dict:
    tools_mod, err = _load_tools()
    if tools_mod is None or tools_mod._CORE is None:
        return {"status": "error", "error": err or tools_mod._CORE_ERROR}
    files = _list_data_files()
    chosen = file or _latest(files["proposals"])
    logs = _read_all(files["logs"], _read_jsonl)
    approvals = _read_all(files["approvals"], _read_json)
    out: dict = {
        "status": "success",
        "data_dir": get_data_dir(),
        "channel": tools_mod.drive_channel.channel_name(),
        "demo": tools_mod.workspace.demo_on(),
        "activity": tools_mod.workspace.read_activity(),
        "busy": _RUN_LOCK.locked(),
        "file": chosen,
        "proposals_files": files["proposals"],
        "log_file": _latest(files["logs"]),
        "generated_at": None, "source": None, "rows": [],
        "counts": dict.fromkeys(tools_mod.board.STATUSES, 0),
        "batches": _open_batches(files["approvals"], logs, tools_mod.board),
        "undoable": 0,
    }
    store = None
    if chosen:
        doc = _read_json(chosen)
        store = doc.get("store")
        out["log_file"] = _latest_log_of(files["logs"], store)
    elif out["log_file"]:
        store = _log_store(out["log_file"])
    # Why nothing in this scan can be approved, or None.
    out["look_only"] = doc.get("look_only") if chosen else None
    out["not_read"] = list(doc.get("not_read") or []) if chosen else []
    out["not_scanned"] = int(doc.get("not_scanned") or 0) if chosen else 0
    out["place"] = "computer" if store or out["look_only"] else "drive"
    if out["log_file"]:
        with contextlib.suppress(OSError, ValueError):
            out["undoable"] = len(tools_mod.board.active_records(
                _read_jsonl(out["log_file"])))
    if chosen:
        out.update(tools_mod.board.build_board(doc, approvals, logs))
        out["generated_at"] = doc.get("generated_at")
        out["source"] = doc.get("source")
    return out


@router.get("/board")
async def get_board(file: str | None = None) -> dict:
    """Everything the page draws: one row per file with its status, the
    approved batches waiting to run, and the live activity."""
    try:
        return await asyncio.to_thread(_build_board, file)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {"status": "error", "error": str(exc)}


@router.get("/files")
async def get_files() -> dict:
    """Names of the proposals / approvals / execution-log files."""
    return {"status": "success", "data_dir": get_data_dir(),
            "files": _list_data_files()}


@router.get("/proposals")
async def get_proposals(file: str) -> dict:
    """One proposals document, by file name inside the data dir."""
    try:
        doc = _read_json(file)
    except (OSError, ValueError) as exc:
        return {"status": "error", "error": str(exc)}
    return {"status": "success", "file": file,
            "summary": _summarize(doc), "doc": doc}


@router.get("/approvals")
async def get_approvals(file: str) -> dict:
    """One approvals document, by file name inside the data dir."""
    try:
        doc = _read_json(file)
    except (OSError, ValueError) as exc:
        return {"status": "error", "error": str(exc)}
    return {"status": "success", "file": file,
            "summary": _summarize(doc), "doc": doc}


@router.get("/log")
async def get_log(file: str) -> dict:
    """One execution log (JSONL), by file name inside the data dir."""
    try:
        records = _read_jsonl(file)
    except (OSError, ValueError) as exc:
        return {"status": "error", "error": str(exc)}
    return {"status": "success", "file": file,
            "records": len(records), "entries": records}


@router.get("/verify")
async def get_verify(log: str) -> dict:
    """Re-fetch every file in an execution log; confirm name + parents.

    Read-only (live Drive reads through the tools handler).
    """
    try:
        log_path = _safe_path(log)
    except ValueError as exc:
        return {"status": "error", "error": str(exc)}
    return await asyncio.to_thread(
        _call_tool, "organizer_verify", {"log_path": log_path})


# ---------------------------------------------------------------- actions


@router.post("/approve")
async def post_approve(body: dict) -> dict:
    """Record the user's approval for exact proposal entries.

    The page must only call this after the user approved the exact
    items shown, in the page. Unlisted entries stay unapproved.

    With ``approvals_file`` the approval is recorded against the whole
    proposals file. Without it, the approved entries become their own
    batch: a proposals file holding only them and its approvals file,
    which is what makes approving part of a scan runnable.
    """
    try:
        _refuse_credentials(body)
        args = {
            "proposals_path": _safe_path(body["proposals_file"]),
            "approved_file_ids": body.get("approved_file_ids") or [],
            "note": body.get("note", "approved in the Organizer page"),
        }
        if body.get("approvals_file"):
            args["approvals_path"] = _safe_path(body["approvals_file"])
        else:
            tools_mod, _err = _load_tools()
            # Named so the proposals list keeps showing whole scans only.
            stem = f"approved-batch-{tools_mod.workspace.stamp()}"
            args["batch_proposals_path"] = _safe_path(f"{stem}.json")
            args["approvals_path"] = _safe_path(f"{stem}-approvals.json")
    except (KeyError, ValueError) as exc:
        return {"status": "error", "error": str(exc)}
    out = await asyncio.to_thread(
        _call_tool, "organizer_approve", args,
        recorded_by="organizer_approve (user clicks in the Organizer page)")
    if out.get("status") == "success":
        out["proposals_file"] = os.path.basename(out["proposals_path"])
        out["approvals_file"] = os.path.basename(out["approvals_path"])
        _broadcast("approvals.updated",
                   {"approvals_file": out["approvals_file"],
                    "approved_count": out.get("approved_count")})
    return out


@router.post("/plan")
async def post_plan(body: dict) -> dict:
    """Dry-run the approved plan: steps, refusals, skips. Zero writes."""
    try:
        _refuse_credentials(body)
        args = {
            "proposals_path": _safe_path(body["proposals_file"]),
            "approvals_path": _safe_path(body["approvals_file"]),
        }
    except (KeyError, ValueError) as exc:
        return {"status": "error", "error": str(exc)}
    return await asyncio.to_thread(_call_tool, "organizer_execute", args)


@router.post("/execute")
async def post_execute(body: dict) -> dict:
    """Dry-run by default; executes only when ``execute`` is true.

    The page must only send ``execute: true`` after the user
    confirmed the exact dry-run plan shown. Every gate in the core
    still applies (approvals + hash match + free target name).
    """
    try:
        _refuse_credentials(body)
        proposals_path = _safe_path(body["proposals_file"])
        approvals_path = _safe_path(body["approvals_file"])
        # Left out, the tool picks the log that belongs to these files.
        log = ({"log_path": _safe_path(body["log_file"])}
               if body.get("log_file") else {})
        do_execute = _execute_flag(body)
    except (KeyError, ValueError) as exc:
        return {"status": "error", "error": str(exc)}
    out = await _call_writer("organizer_execute", {
        "proposals_path": proposals_path,
        "approvals_path": approvals_path,
        **log,
        "execute": do_execute,
    })
    if out.get("mode") == "executed":
        _broadcast("execution.updated",
                   {"log_path": out.get("log_path"),
                    "executed": len(out.get("executed", []))})
    return out


@router.post("/rollback")
async def post_rollback(body: dict) -> dict:
    """Dry-run the restore plan by default; restores on execute: true.

    Never deletes anything; a missing file is reported and
    skipped.
    """
    try:
        _refuse_credentials(body)
        log_path = _safe_path(body["log_file"])
        do_execute = _execute_flag(body)
    except (KeyError, ValueError) as exc:
        return {"status": "error", "error": str(exc)}
    out = await _call_writer("organizer_rollback", {
        "log_path": log_path,
        "execute": do_execute,
    })
    if out.get("mode") == "executed":
        _broadcast("rollback.updated",
                   {"log_path": log_path,
                    "restored": len(out.get("restored", []))})
    return out


# The demo's first scan, kept so it is not dropped while it runs.
_DEMO_SCAN = None


def _switch_demo(on: bool) -> dict:
    """Swap practice files for real ones, or back. Refuses mid-run."""
    tools_mod, err = _load_tools()
    if tools_mod is None or tools_mod._CORE is None:
        return {"status": "error", "error": err or tools_mod._CORE_ERROR}
    if not _RUN_LOCK.acquire(blocking=False):
        return dict(_BUSY)
    try:
        activity = tools_mod.workspace.read_activity() or {}
        if activity.get("phase") == "running":
            return dict(_BUSY)
        demo_mode = importlib.import_module(
            tools_mod.workspace.__name__.rpartition(".")[0] + ".demo_mode")
        tools_mod.workspace.set_demo(demo_mode.create() if on else None)
        return {"status": "success", "demo": on, "folder_id": demo_mode.INBOX}
    except (OSError, ImportError) as exc:
        return {"status": "error",
                "error": f"The demo could not be set up: {exc}"}
    finally:
        _RUN_LOCK.release()


@router.post("/demo")
async def post_demo(body: dict) -> dict:
    """Turn the demo on or off. On makes a fresh practice Drive and starts
    reading it; the page shows the progress like any other scan. Real
    files, approvals and logs stay where they are."""
    global _DEMO_SCAN
    on = body.get("on") if isinstance(body, dict) else None
    if not isinstance(on, bool):
        return {"status": "error", "error": "'on' must be true or false"}
    out = await asyncio.to_thread(_switch_demo, on)
    if out["status"] == "success" and on:
        _DEMO_SCAN = asyncio.ensure_future(asyncio.to_thread(
            _call_tool, "organizer_scan",
            {"drive_folder_id": out["folder_id"], "vision": "off"}))
    return out


# A first scan from the page reads this many files, newest first. There is
# no stop button, and a full Downloads folder can take an hour to read.
_PANE_SCAN_LIMIT = 50
_PANE_SCAN = None


def _check_scan() -> dict:
    """The Downloads folder, when a scan may start now."""
    tools_mod, err = _load_tools()
    if tools_mod is None or tools_mod._CORE is None:
        return {"status": "error", "error": err or tools_mod._CORE_ERROR}
    activity = tools_mod.workspace.read_activity() or {}
    if _RUN_LOCK.locked() or activity.get("phase") == "running":
        return dict(_BUSY)
    folder = tools_mod.workspace.named_folder("Downloads")
    if not os.path.isdir(folder):
        return {"status": "error",
                "error": "There is no Downloads folder in the usual place. "
                         "Ask Hermes to scan a folder by its full path."}
    return {"status": "success", "folder": folder}


@router.post("/scan")
async def post_scan(body: dict) -> dict:
    """Read the newest files in Downloads and propose names. Read-only,
    and text recognition runs on this computer: nothing is sent anywhere.

    Downloads is the only choice. Any other folder goes through the agent,
    so a request to this backend can never name a path.
    """
    global _PANE_SCAN
    if not isinstance(body, dict) or body != {"where": "downloads"}:
        return {"status": "error", "error": "'where' must be \"downloads\""}
    if _PANE_SCAN is not None and not _PANE_SCAN.done():
        return dict(_BUSY)
    out = await asyncio.to_thread(_check_scan)
    if out["status"] == "success":
        _PANE_SCAN = asyncio.ensure_future(asyncio.to_thread(
            _call_tool, "organizer_scan",
            {"folder": out["folder"], "vision": "off",
             "limit": _PANE_SCAN_LIMIT}))
    return out


# ---------------------------------------------------------------- live feed


# How often the socket looks for changed files.
_WATCH_SECONDS = 1.5


def _data_signature() -> tuple:
    """Changes whenever a file in the data directory does."""
    try:
        with os.scandir(get_data_dir()) as entries:
            return tuple(sorted(
                (e.name, e.stat().st_mtime_ns, e.stat().st_size)
                for e in entries
                if e.is_file() and not e.name.startswith(".")))
    except OSError:
        return ()


@router.websocket("/events")
async def events(websocket: WebSocket) -> None:
    """Live feed for the page: a state snapshot on connect, on request
    (``{"refresh": true}``), and whenever a data file changes.

    The socket is an accelerator over polling, never a replacement —
    it is a no-op on OAuth remotes, so the page polls every 5 s
    either way.
    """

    async def send_state() -> None:
        await websocket.send_text(json.dumps(
            {"type": "state", "state": await get_state()}))

    await websocket.accept()
    receiving = None
    try:
        signature = await asyncio.to_thread(_data_signature)
        await send_state()
        receiving = asyncio.ensure_future(websocket.receive_text())
        while True:
            done, _ = await asyncio.wait({receiving}, timeout=_WATCH_SECONDS)
            if done:
                raw = receiving.result()  # raises when the client left
                receiving = asyncio.ensure_future(websocket.receive_text())
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(msg, dict) and msg.get("refresh"):
                    await send_state()
                continue
            current = await asyncio.to_thread(_data_signature)
            if current != signature:
                signature = current
                await send_state()
    except Exception:  # noqa: BLE001 - the client disconnected
        return
    finally:
        if receiving is not None:
            receiving.cancel()
