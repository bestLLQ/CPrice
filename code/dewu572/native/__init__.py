"""libdusanwa PRF 0xe268 / 0xe908 backend selection.

Unicorn is fast, but its native DLL/emulation layer can raise an access
violation on some Windows PyInstaller builds. Python cannot intercept that
kind of failure, so Windows defaults to the pure-Python implementation and
only uses Unicorn when explicitly requested with ``DEWU_USE_UNICORN=1``.
"""
from __future__ import annotations

import logging
import os
import sys
from collections.abc import Mapping

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import dewu_prf as _py_prf  # noqa: E402
import dewu_x32 as x32  # noqa: E402

logger = logging.getLogger(__name__)


def _env_flag(environ: Mapping[str, str], name: str) -> bool | None:
    raw = str(environ.get(name) or "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return None


def _should_use_unicorn(
    *,
    platform: str | None = None,
    available: bool | None = None,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Return whether the native Unicorn backend is safe to load.

    ``available``/``platform``/``environ`` are injectable for tests. The
    default remains Unicorn on macOS/Linux for performance; Windows is always
    opt-in because an Unicorn access violation terminates the whole app.
    """
    env = os.environ if environ is None else environ
    override = _env_flag(env, "DEWU_USE_UNICORN")
    if override is not None:
        return override and (available is None or available)
    if available is False:
        return False
    current = sys.platform if platform is None else platform
    return not current.startswith(("win", "cygwin", "msys"))


def _load_backend():
    available = os.path.isfile(os.path.join(_HERE, "libdusanwa_runtime.so"))
    if not _should_use_unicorn(available=available):
        logger.info("PRF backend: pure-python (native Unicorn disabled)")
        return _py_prf, "python"
    try:
        import dewu_prf_unicorn as native_prf  # noqa: E402

        logger.info("PRF backend: unicorn")
        return native_prf, "unicorn"
    except Exception:  # noqa: BLE001 - missing/broken optional backend
        logger.exception("Unicorn PRF backend failed to load; using pure Python")
        return _py_prf, "python"


prf, PRF_BACKEND = _load_backend()


def pad8(b: bytes) -> bytes:
    n = 8 - (len(b) % 8)
    return b + bytes([n]) * n


unpad = _py_prf.unpad


def encrypt(plaintext: bytes, iv16: bytes) -> bytes:
    """Business request encryption: return cipher||iv16."""
    return prf.encrypt(plaintext, iv16)


def decrypt_request(raw_cipher: bytes) -> bytes:
    """raw_cipher = cipher||iv16 -> PKCS7-padded plaintext."""
    return prf.compute_plaintext(raw_cipher[:-16], raw_cipher[-16:], len(raw_cipher) - 16)


def decrypt_response_body(cipher_body: bytes, iv16: bytes) -> bytes:
    return prf.compute_plaintext(cipher_body, iv16, len(cipher_body))


x32_suffix = x32.x32_suffix

__all__ = [
    "PRF_BACKEND",
    "prf",
    "pad8",
    "unpad",
    "encrypt",
    "decrypt_request",
    "decrypt_response_body",
    "x32_suffix",
]
