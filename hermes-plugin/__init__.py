"""Hermes Organizer — Hermes plugin registration.

Registers 7 tools, 3 bundled skills and one automation blueprint. The
flow is scan -> propose -> approve -> execute -> verify, with rollback.
Registration makes no network calls, reads no credentials and writes no
files. This plugin does not auto-approve anything, and organizer_execute
is a dry-run unless the caller passes execute: true after the user's
explicit yes.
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
    """Read the plugin's settings from the host.

    A missing or unreadable setting keeps the default and never breaks
    registration. confidence_threshold is locked at 0.60 in the core and
    is never read from settings.
    """
    get_config = getattr(ctx, "get_config", None)
    if not callable(get_config):
        return
    try:
        provider = get_config("vision_provider", tools.CONFIG["vision_provider"])
    except Exception:  # noqa: BLE001 - settings must never break registration
        logger.debug("Hermes Organizer: settings unreadable; defaults kept.")
        return
    if isinstance(provider, str) and provider:
        tools.CONFIG["vision_provider"] = provider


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
