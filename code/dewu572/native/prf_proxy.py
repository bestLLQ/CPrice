# -*- coding: utf-8 -*-
"""Client side of the isolated Unicorn PRF worker.

``WorkerPRF`` mirrors the small API surface of :mod:`dewu_prf` (``encrypt`` /
``decrypt`` / ``compute_plaintext``) but forwards every call to a long-lived
child process running :mod:`dewu572.native.prf_worker`.

Design goals
------------
* Speed: one worker per app run, so Unicorn's ~5-10 ms per call stays.
* Safety: a native crash inside the worker only closes a pipe; the parent
  degrades to the pure-Python backend instead of dying.
* Transparency: the caller sees plain ``bytes`` in / ``bytes`` out.
"""
from __future__ import annotations

import atexit
import base64
import json
import logging
import os
import struct
import subprocess
import sys
import threading
import time

logger = logging.getLogger(__name__)

_HEADER = struct.Struct(">I")

# First call has to boot a fresh interpreter (and, in a PyInstaller onefile
# build, unpack the bundle), so give it a generous budget; later calls are
# milliseconds.
_START_TIMEOUT = float(os.environ.get("CPRICE_PRF_WORKER_START_TIMEOUT") or 120.0)

# After a crash we keep using pure Python for this long, then try Unicorn
# again (a one-off failure such as memory pressure should not cost speed
# for the rest of the session).
_RETRY_COOLDOWN = float(os.environ.get("CPRICE_PRF_WORKER_RETRY") or 600.0)


def _b64e(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _b64d(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"))


def _code_dir() -> str:
    """Directory that contains the ``dewu572`` package (``code/``)."""
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def worker_command() -> list[str]:
    """Command line used to start the worker in dev and frozen builds."""
    if getattr(sys, "frozen", False):
        # PyInstaller: re-launch ourselves; run.py handles --prf-worker.
        return [sys.executable, "--prf-worker"]
    return [sys.executable, "-u", "-m", "dewu572.native.prf_worker"]


def _worker_env() -> dict[str, str]:
    env = os.environ.copy()
    if not getattr(sys, "frozen", False):
        parts = [_code_dir()] + [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]
        env["PYTHONPATH"] = os.pathsep.join(parts)
    return env


class WorkerPRF:
    """Proxy object that talks to the isolated Unicorn worker."""

    backend = "unicorn-worker"

    def __init__(self, fallback, name: str = "unicorn-worker") -> None:
        self.backend = name
        self._fallback = fallback
        self._proc: subprocess.Popen | None = None
        self._lock = threading.RLock()
        self._retry_at = 0.0
        self._spawns = 0
        atexit.register(self.close)

    # -- lifecycle -----------------------------------------------------
    @property
    def healthy(self) -> bool:
        return self._retry_at == 0.0

    def spawn(self) -> bool:
        """Start the worker and wait for its ready handshake."""
        kwargs: dict = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.DEVNULL,
            "env": _worker_env(),
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        cmd = worker_command()
        try:
            proc = subprocess.Popen(cmd, **kwargs)
        except Exception:  # noqa: BLE001 - launch failure just degrades
            logger.warning("PRF worker could not start; using pure Python", exc_info=True)
            self._degrades()
            return False
        try:
            hello = self._handshake(proc, _START_TIMEOUT)
            if not hello.get("ok"):
                raise RuntimeError(hello.get("error") or "worker refused to start")
        except Exception:  # noqa: BLE001
            logger.warning("PRF worker handshake failed; using pure Python", exc_info=True)
            self._kill(proc)
            self._degrades()
            return False
        self._proc = proc
        self._spawns += 1
        logger.info("PRF worker ready (pid=%s, start #%s)", proc.pid, self._spawns)
        return True

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None:
            self._kill(proc)

    @staticmethod
    def _kill(proc: subprocess.Popen) -> None:
        try:
            if proc.poll() is None:
                proc.kill()
        except Exception:  # noqa: BLE001
            pass
        for stream in (proc.stdin, proc.stdout):
            try:
                if stream is not None:
                    stream.close()
            except Exception:  # noqa: BLE001
                pass

    def _degrades(self) -> None:
        """Fall back to pure Python, retrying Unicorn after a cooldown."""
        if self._retry_at == 0.0:
            logger.warning(
                "PRF backend degraded to pure Python for %.0fs "
                "(Windows requests will be slow meanwhile; see logs above)",
                _RETRY_COOLDOWN)
        self._retry_at = time.monotonic() + _RETRY_COOLDOWN
        self.close()

    # -- wire protocol --------------------------------------------------
    @classmethod
    def _handshake(cls, proc: subprocess.Popen, timeout: float) -> dict:
        """Read the startup hello with a deadline (a hung child must not hang us)."""
        box: dict = {}

        def _read() -> None:
            try:
                box["msg"] = cls._read_message(proc)
            except BaseException as exc:  # noqa: BLE001
                box["err"] = exc

        thread = threading.Thread(target=_read, name="prf-handshake", daemon=True)
        thread.start()
        thread.join(timeout)
        if thread.is_alive():
            raise TimeoutError(f"PRF worker did not start within {timeout:.0f}s")
        if "err" in box:
            raise box["err"]
        return box.get("msg") or {}

    @staticmethod
    def _read_message(proc: subprocess.Popen) -> dict:
        stdout = proc.stdout
        header = stdout.read(_HEADER.size)
        if not header or len(header) != _HEADER.size:
            raise EOFError("PRF worker closed its stdout")
        (length,) = _HEADER.unpack(header)
        if length <= 0 or length > 64 * 1024 * 1024:
            raise ValueError(f"bad frame length: {length}")
        payload = stdout.read(length)
        if not payload or len(payload) != length:
            raise EOFError("PRF worker truncated a reply")
        return json.loads(payload.decode("utf-8"))

    @classmethod
    def _send(cls, proc: subprocess.Popen, obj: dict) -> dict:
        payload = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        proc.stdin.write(_HEADER.pack(len(payload)) + payload)
        proc.stdin.flush()
        return cls._read_message(proc)

    def _call(self, obj: dict) -> bytes:
        """Send one request, restarting the worker once if it crashed."""
        with self._lock:
            if self._retry_at:
                if time.monotonic() < self._retry_at:
                    raise RuntimeError("PRF worker disabled (cooling down)")
                logger.info("PRF worker cooldown elapsed; retrying Unicorn")
                self._retry_at = 0.0
            last_error: Exception | None = None
            for _attempt in range(2):
                if self._proc is None or self._proc.poll() is not None:
                    if self._proc is not None:
                        logger.warning("PRF worker exited; restarting it")
                        self._kill(self._proc)
                        self._proc = None
                    if not self.spawn():
                        raise RuntimeError("PRF worker unavailable")
                try:
                    reply = self._send(self._proc, obj)
                except Exception as exc:  # noqa: BLE001 - likely a crash
                    last_error = exc
                    logger.warning("PRF worker call failed; restarting", exc_info=True)
                    self._kill(self._proc)
                    self._proc = None
                    continue
                if not reply.get("ok"):
                    raise RuntimeError(reply.get("error") or "PRF worker error")
                return _b64d(reply["data"])
            raise last_error or RuntimeError("PRF worker call failed")

    # -- public API (mirrors dewu_prf) ----------------------------------
    def encrypt(self, plaintext: bytes, iv16: bytes) -> bytes:
        try:
            return self._call({"op": "encrypt", "pt": _b64e(plaintext), "iv": _b64e(iv16)})
        except Exception:  # noqa: BLE001 - never break a request over this
            self._degrades()
            return self._fallback.encrypt(plaintext, iv16)

    def compute_plaintext(self, cipher_body: bytes, iv16: bytes, count: int) -> bytes:
        try:
            return self._call({
                "op": "plaintext",
                "cipher": _b64e(cipher_body),
                "iv": _b64e(iv16),
                "count": int(count),
            })
        except Exception:  # noqa: BLE001
            self._degrades()
            return self._fallback.compute_plaintext(cipher_body, iv16, count)

    def decrypt(self, raw_cipher: bytes, iv16: bytes | None = None) -> bytes:
        try:
            msg = {"op": "decrypt", "raw": _b64e(raw_cipher)}
            if iv16 is not None:
                msg["iv"] = _b64e(iv16)
            return self._call(msg)
        except Exception:  # noqa: BLE001
            self._degrades()
            return self._fallback.decrypt(raw_cipher, iv16)

    def compute_keystream(self, keybuf: bytes, iv16: bytes, count: int) -> bytes:
        try:
            return self._call({
                "op": "keystream",
                "keybuf": _b64e(keybuf),
                "iv": _b64e(iv16),
                "count": int(count),
            })
        except Exception:  # noqa: BLE001
            self._degrades()
            return self._fallback.compute_keystream(keybuf, iv16, count)

    compute_ciphertext = compute_keystream

    def captcha_iv(self, uuid_str: str, plaintext: bytes = b"") -> bytes:
        """dusanwa IV emulation for 485 captcha envelopes.

        There is no pure-Python fallback for this one, so failures raise
        instead of degrading: running IVEmu in the Windows main process is
        exactly the access-violation crash we are isolating against.
        """
        try:
            return self._call({
                "op": "captcha_iv",
                "uuid": uuid_str,
                "pt": _b64e(plaintext),
            })
        except Exception:  # noqa: BLE001
            self._degrades()
            logger.warning("captcha IV worker call failed", exc_info=True)
            raise
