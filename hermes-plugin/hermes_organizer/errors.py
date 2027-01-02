"""Error types shared by the Drive channel, the indexer and the executor.

They live here, not in execution.py, so the read-only side can raise and
catch them without importing the write path. execution.py re-exports
every name, so ``from hermes_organizer.execution import GateRefused``
keeps working.
"""
from __future__ import annotations

import re


class ExecutionError(RuntimeError):
    """Base class for execution failures."""


class GateRefused(ExecutionError):
    """A safety gate refused the run. Nothing was written."""


# Backwards-compatible name for the v0.1 stub's exception.
ExecutionDisabled = GateRefused


class LocalFileError(ExecutionError):
    """One file on this computer could not be moved. Nothing happened to
    it, and the others are not affected."""


class FileInUse(LocalFileError):
    """Another program has this file open, so Windows would not rename it.
    It is still where it was, under its old name."""


class WriteScopeError(ExecutionError):
    """Drive refused the write (HTTP 403): the connected Drive token
    has no write scope. Reconnect Google Drive with write access."""


class DriveTimeoutError(ExecutionError):
    """A Drive call ended with its outcome unknown (timeout, dropped
    connection, or a 5xx on a write). The request may still have applied
    server-side: re-fetch the file and compare live state before deciding
    anything. Never assume this means 'not applied'."""


class DriveCliError(RuntimeError):
    """The Drive channel failed; carries the raw error text."""

    def __init__(self, message: str, stderr: str = "") -> None:
        super().__init__(message)
        self.stderr = stderr


class DriveAuthError(DriveCliError):
    """Drive is not connected, or its sign-in expired."""


class FileChanged(DriveCliError):
    """The file is still there, but it is not what was scanned."""


def is_not_found(exc: Exception) -> bool:
    """True when Drive said the file does not exist (or is not visible).

    Only a real 404 counts. A network or sign-in failure is not proof
    that a file is gone, and must never be reported as if it were.
    """
    text = f"{exc} {getattr(exc, 'stderr', '')}"
    return re.search(r"\b404\b|not\s?found", text, re.I) is not None
