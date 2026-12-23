"""The plugin's settings, read for the profile that is running.

Inside Hermes every setting comes from the plugin's own settings
(``ctx.get_config``), read at the moment of the call. Hermes reads them
from the active profile's config, so two profiles on one gateway each get
their own. Environment variables are NOT consulted inside Hermes: every
profile served by one gateway process shares them.

Outside Hermes (the standalone command line, the MCP server, tests) the
same settings come from environment variables, because there is no
profile and no settings file.

Nothing here reads a secret. Keys go through ``credentials.py``.
"""
from __future__ import annotations

import os
from typing import Any, Callable

# setting name -> (environment variable used outside Hermes, default)
DEFAULTS: dict[str, tuple[str, Any]] = {
    # Vision is off until the user turns it on (Teknium's review of
    # NousResearch/hermes-agent#174458): a key set up for something else
    # must not start sending images anywhere.
    "vision_provider": ("VISION_PROVIDER", "off"),
    "gemini_model": ("GEMINI_MODEL", "gemini-3.5-flash"),
    "cloudflare_model": ("CLOUDFLARE_MODEL",
                         "@cf/meta/llama-3.2-11b-vision-instruct"),
}

VISION_PROVIDERS = ("off", "cloudflare", "gemini")

_reader: Callable[[str, Any], Any] | None = None


def bind(reader: Callable[[str, Any], Any] | None) -> None:
    """Called by the Hermes plugin's register() with ``ctx.get_config``.

    ``None`` unbinds (tests, the standalone command line).
    """
    global _reader
    _reader = reader


def _in_hermes() -> bool:
    from .credentials import in_hermes  # noqa: PLC0415 - avoids a cycle

    return in_hermes()


def bound() -> bool:
    """True when settings come from Hermes, not the environment."""
    return _reader is not None


def get(name: str) -> Any:
    """The current value of one setting, for the profile that is running.

    A setting Hermes cannot read keeps its default: a broken settings file
    must never turn something on.
    """
    env_name, default = DEFAULTS[name]
    if _reader is None and _in_hermes():
        # A copy of the plugin loaded without register() (for instance by
        # the dashboard): defaults, never the shared environment.
        return default
    if _reader is not None:
        try:
            value = _reader(name, default)
        except Exception:  # noqa: BLE001 - settings never break a tool call
            return default
        return default if value in (None, "") else value
    value = os.environ.get(env_name)
    return default if value in (None, "") else value


def vision_provider() -> str:
    """``off``, ``cloudflare`` or ``gemini``. Anything else reads as off."""
    value = str(get("vision_provider")).strip().lower()
    return value if value in VISION_PROVIDERS else "off"
