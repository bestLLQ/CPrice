"""captcha SDK.

Lazy attribute access (PEP 562): importing ``captcha._vendor.*`` inside the
isolated PRF worker child must NOT drag in flow/page (Playwright, CV stack);
only real users of solve_challenge/solve_response pay that import cost.
"""
from __future__ import annotations

from .constants import DEFAULT_PHONE

__all__ = ["DEFAULT_PHONE", "solve_challenge", "solve_response"]


def __getattr__(name):
    if name in ("solve_challenge", "solve_response"):
        from . import flow

        return getattr(flow, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
