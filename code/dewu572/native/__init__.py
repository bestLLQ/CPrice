"""libdusanwa PRF 0xe268 / 0xe908 backend selection.

Three backends exist, picked at import time:

``unicorn``
    In-process Unicorn emulation.  Fastest (~5-10 ms per 1 KB), used on
    macOS/Linux where the emulator is stable.
``unicorn-worker``
    Unicorn running in an isolated child process.  Windows PyInstaller
    builds can raise a native access violation inside Unicorn that kills the
    whole interpreter, which Python cannot catch.  Keeping it in a child
    means a crash only closes a pipe; the parent falls back to pure Python
    (or restarts the worker) and the app keeps running.
``python``
    Pure-Python ARM64 interpreter.  200-500x slower (2-5 s per KB) and only
    kept as a safety net.

Environment overrides:
    ``DEWU_USE_UNICORN=1|0``    force the in-process Unicorn backend on/off
    ``CPRICE_PRF_WORKER=0``     disable the isolated worker on Windows
"""
from __future__ import annotations

import logging
import os
import sys
from collections.abc import Mapping

_HERE = os.path.dirname(os.path.abspath(__file__))


def _find_native_data_dir(*, here: str | None = None,
                          meipass: str | None = None) -> str:
    """Locate emulator data outside the PYZ in frozen builds.

    ``code/`` is bundled as the ``code572`` data directory, while this package
    may be imported from the PYZ archive.  In that case ``__file__`` points at
    a path without ``libdusanwa_runtime.so`` and the backend silently degrades
    to pure Python on Windows.  Prefer the real data directory.
    """
    base = _HERE if here is None else here
    root = getattr(sys, "_MEIPASS", "") if meipass is None else meipass
    candidates = [base]
    if root:
        candidates += [
            os.path.join(root, "code572", "dewu572", "native"),
            os.path.join(root, "dewu572", "native"),
        ]
    for candidate in candidates:
        if (os.path.isfile(os.path.join(candidate, "e268_insns.json"))
                and os.path.isfile(os.path.join(
                    candidate, "libdusanwa_runtime.so"))):
            return candidate
    return base


_NATIVE_DATA_DIR = _find_native_data_dir()
# Consumed by dewu_prf / dewu_prf_unicorn / _prf_runner at import time.
os.environ.setdefault("SZ_PRF_DATA_DIR", _NATIVE_DATA_DIR)
for _path in (_NATIVE_DATA_DIR, _HERE):
    if _path and _path not in sys.path:
        sys.path.insert(0, _path)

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


def _worker_allowed(environ: Mapping[str, str] | None = None) -> bool:
    env = os.environ if environ is None else environ
    raw = str(env.get("CPRICE_PRF_WORKER") or "").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _forced_backend(environ: Mapping[str, str] | None = None) -> str:
    """``CPRICE_PRF_BACKEND=unicorn|worker|python`` overrides auto-selection."""
    env = os.environ if environ is None else environ
    return str(env.get("CPRICE_PRF_BACKEND") or "").strip().lower()


def _direct_unicorn():
    try:
        import dewu_prf_unicorn as native_prf  # noqa: E402

        logger.info("PRF backend: unicorn")
        return native_prf, "unicorn"
    except Exception:  # noqa: BLE001 - missing/broken optional backend
        logger.exception("Unicorn PRF backend failed to load; using pure Python")
        return _py_prf, "python"


def _worker_backend():
    try:
        from .prf_proxy import WorkerPRF

        logger.info("PRF backend: unicorn-worker (isolated subprocess)")
        return WorkerPRF(_py_prf), "unicorn-worker"
    except Exception:  # noqa: BLE001
        logger.exception("PRF worker proxy unavailable; using pure Python")
        return _py_prf, "python"


def _load_backend():
    available = os.path.isfile(os.path.join(_NATIVE_DATA_DIR, "libdusanwa_runtime.so"))
    if not available:
        logger.info("PRF backend: pure-python (runtime dump missing)")
        return _py_prf, "python"

    wanted = _forced_backend()
    if wanted in ("worker", "unicorn-worker"):
        return _worker_backend()
    if wanted == "unicorn":
        return _direct_unicorn()
    if wanted == "python":
        logger.info("PRF backend: pure-python (CPRICE_PRF_BACKEND=python)")
        return _py_prf, "python"

    if _env_flag(os.environ, "DEWU_USE_UNICORN") is False:
        logger.info("PRF backend: pure-python (DEWU_USE_UNICORN=0)")
        return _py_prf, "python"

    if _should_use_unicorn(available=available):
        return _direct_unicorn()

    # Windows: isolate Unicorn in a child process so a native access
    # violation cannot terminate the desktop app.
    if _worker_allowed():
        return _worker_backend()

    logger.info("PRF backend: pure-python (native Unicorn disabled)")
    return _py_prf, "python"


prf, PRF_BACKEND = _load_backend()


def warmup() -> bool:
    """Start the isolated worker ahead of the first request (Windows only).

    Spawning costs a second or two in a PyInstaller onefile build; doing it
    on a background thread at app startup keeps the first search snappy.
    """
    spawn = getattr(prf, "spawn", None)
    if callable(spawn):
        try:
            return bool(spawn())
        except Exception:  # noqa: BLE001 - warmup is best effort
            logger.exception("PRF worker warmup failed")
    return False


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
