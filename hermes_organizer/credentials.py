"""Where vision keys come from.

Inside Hermes every key is read through ``agent.secret_scope.get_secret``
(plugin catalog rule 11), which honours the active agent profile. Outside
Hermes (the standalone CLI, tests) the same names are read from the
environment. Nothing here logs, stores or echoes a value.
"""
from __future__ import annotations

import os


def in_hermes() -> bool:
    """True when this process is Hermes (its secret scope imports)."""
    try:
        from agent.secret_scope import get_secret  # noqa: F401
    except ImportError:
        return False
    return True


def get_credential(name: str) -> str | None:
    """Value of ``name``, or None when it is not set.

    When Hermes serves several profiles and no profile is bound to this
    call, its secret scope refuses the read. That refusal stands: the
    answer is None (OCR-only), never a fallback to the environment, which
    could hold another profile's key.
    """
    try:
        from agent.secret_scope import get_secret
    except ImportError:
        return os.environ.get(name) or None
    try:
        return get_secret(name) or None
    except RuntimeError:
        return None
