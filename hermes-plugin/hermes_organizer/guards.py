"""Refuse credentials in tool arguments and API request bodies.

One rule for every surface (plugin tools, dashboard API, MCP server):
credentials come from the host, never from an argument, and a refused
value is never echoed back.

Two checks:
- an argument NAMED like a credential (api_key, token, password, ...)
- a VALUE shaped like a credential, at any depth: a known key prefix, a
  bearer header, a JWT, or ``password=...`` / ``token: ...`` text.

Ordinary text is not refused. "Approved by the author" and
"/home/me/Authentic Goods/" hold the letters "auth" but are not
credentials.
"""
from __future__ import annotations

import re

_KEY_NAME = re.compile(r"api[_-]?key|token|secret|password|passwd|auth", re.I)

_VALUE_SHAPES = re.compile(
    r"""
    \bbearer\s+[\w.~+/=-]{8,}
    | \bsk-[A-Za-z0-9_-]{4,}
    | \b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{10,}
    | \bgithub_pat_[A-Za-z0-9_]{10,}
    | \bAIza[0-9A-Za-z_-]{20,}
    | \bya29\.[0-9A-Za-z_-]{10,}
    | \bGOCSPX-[0-9A-Za-z_-]{10,}
    | \bxox[abprs]-[0-9A-Za-z-]{10,}
    | \bAKIA[0-9A-Z]{16}\b
    | \beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}
    | -----BEGIN\ [A-Z ]*PRIVATE\ KEY
    | (?:api[_-]?key|access[_-]?token|token|secret|password|passwd)
      \s*[=:]\s*\S+
    """,
    re.I | re.X,
)

_MAX_DEPTH = 8


def _value_looks_secret(value, depth: int = 0) -> bool:
    if isinstance(value, str):
        return _VALUE_SHAPES.search(value) is not None
    if depth >= _MAX_DEPTH:
        return False
    if isinstance(value, dict):
        return any(
            _KEY_NAME.search(str(k)) or _value_looks_secret(v, depth + 1)
            for k, v in value.items()
        )
    if isinstance(value, (list, tuple, set)):
        return any(_value_looks_secret(v, depth + 1) for v in value)
    return False


def credential_problem(args: dict) -> str | None:
    """Why ``args`` must be refused, or None. Never contains the value."""
    for key, value in args.items():
        if _KEY_NAME.search(str(key)):
            return (
                f"Refused: {str(key)[:40]!r} looks like a credential. "
                "Credentials come from the host, never from arguments. "
                "Pass paths and IDs only."
            )
        if _value_looks_secret(value):
            return (
                f"Refused: the value of {str(key)[:40]!r} looks like a "
                "credential. Pass paths and IDs only."
            )
    return None
