"""Process-wide BANNED response detection.

Dewu may reject a request with a plain-text ``BANNED`` body or with JSON such
as ``{"code": "BANNED", "msg": "..."}``.  The protocol layer calls
:func:`check_banned` for every response; the desktop backend registers a guard
that wipes local state and exits the process.

Only status-like fields are inspected so a normal product whose title happens
to contain the word "BANNED" can never trigger a wipe.
"""
from __future__ import annotations

from typing import Any, Callable

# Fields that describe the result of an RPC rather than product content.
_STATUS_KEYS = {
    "code", "status", "statuscode", "status_code",
    "msg", "message", "errmsg", "errormsg", "error_msg", "error_message",
    "error", "errorcode", "error_code", "reason", "detail",
}
# Envelope fields that may carry the actual upstream response.
_WRAPPER_KEYS = {"body", "data", "response", "result", "raw"}
_TOKEN = "BANNED"
_MAX_DEPTH = 6

_guard: Callable[[Any], None] | None = None


def set_guard(fn: Callable[[Any], None] | None) -> None:
    """Register the process-wide callback invoked on a BANNED response."""
    global _guard
    _guard = fn


def _text_has_token(value: Any) -> bool:
    if isinstance(value, (bytes, bytearray)):
        try:
            value = bytes(value).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            return False
    if isinstance(value, str):
        return _TOKEN in value.upper()
    return False


def is_banned_payload(obj: Any, _depth: int = 0) -> bool:
    """Return True when *obj* is an upstream BANNED rejection."""
    if _depth > _MAX_DEPTH:
        return False
    if _text_has_token(obj):
        return True
    if isinstance(obj, dict):
        for key, value in obj.items():
            name = str(key).lower()
            if name in _STATUS_KEYS and _text_has_token(value):
                return True
            if name in _WRAPPER_KEYS and is_banned_payload(value, _depth + 1):
                return True
        return False
    if isinstance(obj, (list, tuple)):
        # Only plain-text items; never walk product lists (avoids false hits on
        # merchant/product fields while still catching ["BANNED"]).
        return any(_text_has_token(item) for item in obj[:50])
    return False


def check_banned(obj: Any) -> bool:
    """Detect a BANNED response and invoke the registered guard once."""
    if not is_banned_payload(obj):
        return False
    guard = _guard
    if guard is not None:
        guard(obj)
    return True
