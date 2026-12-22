"""How the Organizer reaches Google Drive.

Every Drive call in the codebase is one of four verbs (``files get``,
``files list``, ``files update``, ``files create``) plus a media
download. This module carries them over one of three channels:

``cli``     the local ``hatch_gws_cli`` command (local development)
``hermes``  Hermes's own Google sign-in, declared under ``oauth:`` in the
            plugin manifest. Hermes attaches the token; this code never
            holds one.
``demo``    a pretend Drive in one JSON file, for trying the whole loop
            with no Google account.

``auto`` (the default) uses the CLI when it is installed, otherwise
Hermes. ``ORGANIZER_DRIVE_CHANNEL`` overrides it.

There is no verb that removes a file, on any channel: a request for any
other verb is refused before it reaches the network.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from urllib.parse import quote, urlencode

from . import workspace
from .errors import (
    DriveAuthError,
    DriveCliError,
    DriveTimeoutError,
)

DRIVE_CLI = "/opt/hatch/bin/hatch_gws_cli"
OAUTH_ID = "google-drive"
SIGN_IN_COMMAND = f"hermes auth add hermes-organizer:{OAUTH_ID}"

CHANNELS = ("auto", "cli", "hermes", "demo")
READ_VERBS = frozenset({"get", "list"})
WRITE_VERBS = frozenset({"update", "create"})

_API = "https://www.googleapis.com/drive/v3/files"
_CALL_TIMEOUT = 120
_DOWNLOAD_TIMEOUT = 300
_MAX_ATTEMPTS = 4
_RATE_LIMIT_REASONS = ("rateLimitExceeded", "userRateLimitExceeded")


def _hermes_request():
    """Hermes's signed-in request helper, or None outside Hermes."""
    try:
        from hermes_cli.plugin_provider_requests import (
            credentialed_provider_request,
        )
    except ImportError:
        return None
    return credentialed_provider_request


def channel_name() -> str:
    """The channel in use: ``cli``, ``hermes`` or ``demo``."""
    if workspace.demo_on():
        return "demo"
    choice = (os.environ.get("ORGANIZER_DRIVE_CHANNEL") or "auto").strip().lower()
    if choice not in CHANNELS:
        raise ValueError(
            f"unknown ORGANIZER_DRIVE_CHANNEL {choice!r} - use one of: "
            + ", ".join(CHANNELS)
        )
    if choice != "auto":
        return choice
    if not os.path.exists(DRIVE_CLI) and _hermes_request() is not None:
        return "hermes"
    return "cli"


def _verb(args: list[str]) -> str:
    verb = args[1] if len(args) > 1 and args[0] == "files" else ""
    if verb not in READ_VERBS | WRITE_VERBS:
        raise ValueError(
            f"Drive verb {' '.join(args[:2])!r} is not allowed: this tool "
            "only lists, reads, creates folders, and renames or moves."
        )
    return verb


def call(args: list[str], timeout: float = _CALL_TIMEOUT) -> dict:
    """Run one Drive call and return its JSON response."""
    _verb(args)
    channel = channel_name()
    if channel == "hermes":
        return _hermes_call(args, timeout)
    if channel == "demo":
        from .demo_drive import DemoDrive

        return DemoDrive.open_default().run(args)
    return _cli_call(args, timeout)


def download(file_id: str, dest_path: str) -> str:
    """Save a working copy of one file. The original is untouched."""
    os.makedirs(os.path.dirname(dest_path) or ".", exist_ok=True)
    channel = channel_name()
    if channel == "hermes":
        body = _hermes_send(
            "GET", f"{_API}/{quote(file_id, safe='')}?alt=media", None,
            _DOWNLOAD_TIMEOUT, writes=False,
        ).body
        with open(dest_path, "wb") as fh:
            fh.write(body)
        return dest_path
    if channel == "demo":
        from .demo_drive import DemoDrive

        return DemoDrive.open_default().download(file_id, dest_path)
    _run_cli(
        ["files", "get", "--params",
         json.dumps({"fileId": file_id, "alt": "media"}),
         "--output", dest_path],
        _DOWNLOAD_TIMEOUT,
    )
    return dest_path


# ------------------------------------------------------------------ cli


def _run_cli(args: list[str], timeout: float) -> str:
    try:
        proc = subprocess.run(
            [DRIVE_CLI, "drive"] + args,
            capture_output=True, text=True, timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        # Seen live 2026-11-13: files update applied server-side while the
        # CLI call itself hung past 120s. A timeout is UNKNOWN state, not
        # failure, so callers must verify.
        raise DriveTimeoutError(
            f"Drive CLI timed out after {timeout:.0f}s: "
            f"{' '.join(args[:2])} "
            "(the change may still have applied - verify live state)"
        ) from exc
    except FileNotFoundError as exc:
        raise DriveAuthError(
            "Google Drive is not connected on this machine. In Hermes, "
            f"sign in with `{SIGN_IN_COMMAND}` from your own terminal."
        ) from exc
    if proc.returncode != 0:
        raise DriveCliError(
            f"Drive CLI failed: {proc.stderr.strip()[:300]}",
            stderr=proc.stderr,
        )
    return proc.stdout


def _cli_call(args: list[str], timeout: float) -> dict:
    return json.loads(_run_cli(args, timeout))


# --------------------------------------------------------------- hermes


def _option(args: list[str], name: str) -> dict:
    return json.loads(args[args.index(name) + 1]) if name in args else {}


def _query(params: dict) -> str:
    pairs = {
        k: ("true" if v is True else "false" if v is False else v)
        for k, v in params.items()
    }
    return f"?{urlencode(pairs)}" if pairs else ""


def _hermes_call(args: list[str], timeout: float) -> dict:
    """Translate a CLI-shaped call into the Drive v3 REST call."""
    verb = _verb(args)
    params = _option(args, "--params")
    body = _option(args, "--json")
    if verb in ("get", "update"):
        file_id = quote(str(params.pop("fileId")), safe="")
        url = f"{_API}/{file_id}{_query(params)}"
    else:
        url = f"{_API}{_query(params)}"
    method = {"get": "GET", "list": "GET",
              "update": "PATCH", "create": "POST"}[verb]
    response = _hermes_send(
        method, url, body if verb in WRITE_VERBS else None,
        timeout, writes=verb in WRITE_VERBS,
    )
    return response.json()


def _is_timeout_or_transport(exc: Exception) -> bool:
    """An httpx network error, recognised without importing httpx."""
    return any(c.__name__ == "HTTPError" and c.__module__.startswith("httpx")
               for c in type(exc).__mro__)


def _backoff(attempt: int, headers: dict | None = None) -> None:
    delay = float(2 ** attempt)
    lowered = {k.lower(): v for k, v in (headers or {}).items()}
    try:
        delay = min(float(lowered["retry-after"]), 60.0)
    except (KeyError, ValueError):
        pass
    time.sleep(delay)


def _hermes_send(method: str, url: str, body: dict | None,
                 timeout: float, *, writes: bool):
    """One signed-in request, with retries that are safe for its kind.

    A rate limit (429, or 403 with a rate-limit reason) was rejected
    before it did anything, so it is always retried. Any other failure of
    a READ is retried too. A WRITE that ends in a 5xx or a dropped
    connection may have applied: it is never resent, and is reported as
    unknown so the caller checks live state.
    """
    send = _hermes_request()
    if send is None:
        raise DriveAuthError(
            "The Hermes Drive channel only works inside Hermes."
        )
    from hermes_cli.plugin_provider_requests import ProviderNotSignedIn

    for attempt in range(_MAX_ATTEMPTS):
        last = attempt == _MAX_ATTEMPTS - 1
        try:
            response = send(OAUTH_ID, method, url, json=body, timeout=timeout)
        except ProviderNotSignedIn as exc:
            raise DriveAuthError(f"Google Drive is not signed in. {exc}") from None
        except PermissionError as exc:
            raise DriveAuthError(f"Hermes refused the Drive request: {exc}") from None
        except Exception as exc:  # noqa: BLE001 - sorted by kind below
            if not _is_timeout_or_transport(exc):
                # Hermes's AuthError: a missing client ID, a refused
                # client, or a failed token refresh. Its text is safe.
                raise DriveAuthError(f"Google Drive sign-in failed: {exc}") from None
            if writes:
                raise DriveTimeoutError(
                    f"The Drive connection dropped during {method} "
                    f"({type(exc).__name__}): the change may still have "
                    "applied - verify live state"
                ) from None
            if last:
                raise DriveCliError(
                    f"Drive is unreachable ({type(exc).__name__})"
                ) from None
            _backoff(attempt)
            continue
        status = response.status
        if 200 <= status < 300:
            return response
        text = response.text[:500]
        rate_limited = status == 429 or (
            status == 403 and any(r in text for r in _RATE_LIMIT_REASONS)
        )
        if status >= 500 and writes:
            raise DriveTimeoutError(
                f"Drive answered HTTP {status} to {method}: the change may "
                "still have applied - verify live state"
            )
        if (rate_limited or status >= 500) and not last:
            _backoff(attempt, response.headers)
            continue
        if status == 401:
            raise DriveAuthError(
                "Google rejected the Drive sign-in (HTTP 401). Sign in "
                f"again with `{SIGN_IN_COMMAND}`."
            )
        if rate_limited:
            raise DriveCliError(
                "Drive rate limit reached; wait a few minutes and retry",
                stderr="429 rate limit",
            )
        raise DriveCliError(
            f"Drive request failed (HTTP {status})",
            stderr=f"{status} {text}",
        )
    raise AssertionError("unreachable")  # pragma: no cover
