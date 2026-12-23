"""Hermes Organizer — Hermes plugin registration.

Registers 7 tools, 3 bundled skills, one automation blueprint and one
``pre_tool_call`` hook. The flow is scan -> propose -> approve -> execute
-> verify, with rollback. Registration makes no network calls, reads no
credentials and writes no files.

organizer_execute and organizer_rollback are dry runs unless called with
execute: true, and every such real run first goes through Hermes's own
approval prompt (the hook below), which shows the user every old name,
new name and folder. The agent cannot answer that prompt, so it cannot
rename, move or undo anything on its own, even after calling
organizer_approve itself.
"""
from __future__ import annotations

import logging
from pathlib import Path

from . import schemas, tools

logger = logging.getLogger(__name__)

_TOOLSET = "hermes-organizer"

_TOOLS = [
    ("organizer_scan", schemas.ORGANIZER_SCAN, tools.organizer_scan),
    ("organizer_propose", schemas.ORGANIZER_PROPOSE, tools.organizer_propose),
    ("organizer_approve", schemas.ORGANIZER_APPROVE, tools.organizer_approve),
    ("organizer_execute", schemas.ORGANIZER_EXECUTE, tools.organizer_execute),
    ("organizer_verify", schemas.ORGANIZER_VERIFY, tools.organizer_verify),
    ("organizer_rollback", schemas.ORGANIZER_ROLLBACK, tools.organizer_rollback),
    ("organizer_report", schemas.ORGANIZER_REPORT, tools.organizer_report),
]

_SKILLS = {
    "organizer-scan": "Scan a folder and propose clean names and folders.",
    "organizer-approve-execute":
        "Record the user's approval, dry-run, then rename and move.",
    "organizer-verify-rollback":
        "Check executed changes against Drive, and undo them.",
}


def _apply_settings(ctx) -> None:
    """Point the core's settings at the host's, read per call.

    ``ctx.get_config`` reads the active profile's config each time it is
    called, so nothing is cached here: two profiles on one gateway keep
    their own settings. Without it (minimal hosts) the defaults stand,
    and vision stays off. confidence_threshold is locked at 0.60 in the
    core and is never read from settings.
    """
    if tools.settings is None:
        return
    get_config = getattr(ctx, "get_config", None)
    tools.settings.bind(get_config if callable(get_config) else None)


def _pre_tool_call(tool_name: str = "", args=None, **_kwargs):
    """Ask the user before every real run or undo; see tools.approval_request.

    Hooks must never raise into Hermes: an unexpected error blocks the
    call (fail closed) instead of letting it through unasked.
    """
    try:
        return tools.approval_request(tool_name, args)
    except Exception:  # noqa: BLE001 - fail closed
        if tools._bare_tool_name(tool_name) in tools.APPROVAL_TOOLS:  # noqa: SLF001
            return {"action": "block", "message": (
                "Hermes Organizer could not prepare the approval prompt, so "
                "nothing ran. Nothing was renamed or moved.")}
        return None


def _register_blueprint(ctx) -> None:
    """A scheduled look at new files. It scans and reports; it cannot
    approve, and nothing moves until the user says so."""
    ctx.register_automation_blueprint(
        "scan-new-files",
        title="Look for new files to organize",
        description="On a schedule, scan one Google Drive folder for new "
                    "files and propose names. Nothing is renamed or moved.",
        category="productivity",
        schedule_template="{minute} {hour} * * *",
        prompt_template=(
            "Call organizer_scan with drive_folder_id {folder_id}, limit 50 "
            "and only_new true. Then tell me in one or two sentences how "
            "many new files have a proposal, how many need my review, and "
            "any warning the scan returned. Do not call organizer_approve, "
            "organizer_execute or organizer_rollback: I approve in the "
            "Organizer page or in chat."
        ),
        slots=[
            {"name": "folder_id", "type": "text",
             "label": "Google Drive folder ID", "default": "root"},
            {"name": "time", "type": "time", "label": "What time?",
             "default": "08:20"},
        ],
        tags=["files", "drive"],
    )


def register(ctx) -> None:
    _apply_settings(ctx)
    if callable(getattr(ctx, "register_hook", None)):
        ctx.register_hook("pre_tool_call", _pre_tool_call)
        tools.APPROVAL_HOOK_REGISTERED = True
    for name, schema, handler in _TOOLS:
        ctx.register_tool(name=name, toolset=_TOOLSET, schema=schema, handler=handler)
    # Older Hermes versions, and minimal hosts, may lack these two.
    if hasattr(ctx, "register_skill"):
        for name, description in _SKILLS.items():
            ctx.register_skill(
                name, Path(__file__).parent / "skills" / name / "SKILL.md",
                description)
    if hasattr(ctx, "register_automation_blueprint"):
        _register_blueprint(ctx)
    logger.info("Hermes Organizer: registered %d tools.", len(_TOOLS))
