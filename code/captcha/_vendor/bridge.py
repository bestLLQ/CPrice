"""Route captcha Unicorn emulation to a safe backend.

On Windows (especially PyInstaller builds) running Unicorn inside the main
process raises native access violations that corrupt the captcha envelope
(verify then fails with code=-1).  The business PRF already isolates Unicorn
in a child process (dewu572.native.prf_proxy); this module routes the captcha
PRF keystream/plaintext and the dusanwa IV emulation through that same worker.

On macOS/Linux we keep the fast in-process Unicorn path unchanged.
"""
from __future__ import annotations

import logging
import os

logger = logging.getLogger("cprice.captcha")

_IS_WINDOWS = os.name == "nt"
_logged_backend = False


def _local_prf():
    from . import prf_unicorn as _P

    return _P


def _native():
    """The dewu572.native module (shared worker singleton), or None."""
    try:
        from dewu572 import native

        return native
    except Exception:  # noqa: BLE001 - captcha package may be used standalone
        return None


def _log_backend_once(desc: str) -> None:
    global _logged_backend
    if not _logged_backend:
        _logged_backend = True
        logger.info("captcha 加密后端 -> %s", desc)


def compute_keystream(keybuf: bytes, iv16: bytes, count: int) -> bytes:
    if not _IS_WINDOWS:
        return _local_prf().compute_keystream(keybuf, iv16, count)
    native = _native()
    if native is None:
        raise RuntimeError(
            "Windows 下 captcha 加密需要 dewu572.native 子进程 worker，当前不可用"
        )
    _log_backend_once(str(native.PRF_BACKEND))
    return native.prf.compute_keystream(keybuf, iv16, count)


def compute_plaintext(cipher_body: bytes, iv16: bytes, count: int) -> bytes:
    if not _IS_WINDOWS:
        return _local_prf().compute_plaintext(cipher_body, iv16, count)
    native = _native()
    if native is None:
        raise RuntimeError(
            "Windows 下 captcha 解密需要 dewu572.native 子进程 worker，当前不可用"
        )
    return native.prf.compute_plaintext(cipher_body, iv16, count)


def iv_for(uuid_str: str, plaintext: bytes = b"") -> bytes:
    """dusanwa IV emulation.  Windows: always inside the worker child."""
    if not _IS_WINDOWS:
        from .dusanwa_iv_emu import iv_for as _iv_for

        iv = _iv_for(uuid_str, plaintext)
    else:
        native = _native()
        captcha_iv = getattr(getattr(native, "prf", None), "captcha_iv", None)
        if callable(captcha_iv):
            iv = captcha_iv(uuid_str, plaintext)
        elif native is not None and native.PRF_BACKEND == "unicorn":
            # Explicit opt-in to in-process Unicorn (DEWU_USE_UNICORN=1).
            from .dusanwa_iv_emu import iv_for as _iv_for

            iv = _iv_for(uuid_str, plaintext)
        else:
            raise RuntimeError(
                "Windows 下 IV 仿真必须在子进程 worker 中执行，"
                "当前 worker 不可用（详见 PRF worker 日志）"
            )
    if iv is None:
        raise RuntimeError("IV 仿真失败: captcha/_vendor/resources/runtime_dump 不完整")
    return iv
