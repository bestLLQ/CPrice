#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Isolated Unicorn PRF worker (child process).

Why a separate process?
    On some Windows PyInstaller builds the Unicorn emulator raises a native
    access violation that kills the whole interpreter; Python cannot catch
    it.  Running Unicorn in a disposable child keeps the desktop app alive:
    if the child dies we just fall back to pure Python (or restart it).

Protocol (binary, little helper functions below):
    request  = 4-byte big-endian length + UTF-8 JSON
    response = 4-byte big-endian length + UTF-8 JSON

Usage:
    python -m dewu572.native.prf_worker     (dev)
    CPrice.exe --prf-worker                 (frozen build)
"""
from __future__ import annotations

import base64
import json
import os
import struct
import sys

_HEADER = struct.Struct(">I")
_MAX_FRAME = 64 * 1024 * 1024


def _b64e(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _b64d(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"))


def _read_exact(fd: int, n: int) -> bytes:
    chunks = []
    remaining = n
    while remaining > 0:
        chunk = os.read(fd, remaining)
        if not chunk:
            raise EOFError("stdin closed")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise OSError("stdout closed")
        view = view[written:]


def _read_message(fd: int) -> dict:
    raw_len = _read_exact(fd, _HEADER.size)
    (length,) = _HEADER.unpack(raw_len)
    if length <= 0 or length > _MAX_FRAME:
        raise ValueError(f"bad frame length: {length}")
    return json.loads(_read_exact(fd, length).decode("utf-8"))


def _write_message(fd: int, obj: dict) -> None:
    payload = json.dumps(obj, separators=(",", ":")).encode("utf-8")
    _write_all(fd, _HEADER.pack(len(payload)) + payload)


def _call(prf, msg: dict) -> dict:
    op = msg.get("op")
    if op == "ping":
        return {"ok": True, "backend": "unicorn", "pid": os.getpid()}
    if op == "encrypt":
        return {"ok": True, "data": _b64e(prf.encrypt(_b64d(msg["pt"]), _b64d(msg["iv"])))}
    if op == "plaintext":
        count = int(msg["count"])
        return {"ok": True, "data": _b64e(
            prf.compute_plaintext(_b64d(msg["cipher"]), _b64d(msg["iv"]), count))}
    if op == "keystream":
        count = int(msg["count"])
        return {"ok": True, "data": _b64e(
            prf.compute_keystream(_b64d(msg["keybuf"]), _b64d(msg["iv"]), count))}
    if op == "decrypt":
        iv = msg.get("iv")
        return {"ok": True, "data": _b64e(
            prf.decrypt(_b64d(msg["raw"]), _b64d(iv) if iv else None))}
    if op == "captcha_iv":
        # Lazy import: IV resources are only needed for 485 captcha solving,
        # and a missing dump must never break the business PRF handshake.
        from captcha._vendor.dusanwa_iv_emu import iv_for as _iv_for

        iv = _iv_for(msg["uuid"], _b64d(msg.get("pt") or ""))
        if iv is None:
            return {"ok": False, "error": "IV emulation returned None (runtime_dump incomplete)"}
        return {"ok": True, "data": _b64e(iv)}
    return {"ok": False, "error": f"unknown op: {op!r}"}


def main() -> int:
    """Serve PRF calls on stdin/stdout until the parent closes the pipe."""
    # Never use sys.stdout: windowed PyInstaller builds set it to None even
    # when a pipe is attached.  Raw fd 0/1 always map to the pipes we get.
    in_fd, out_fd = 0, 1
    if os.name == "nt":  # framing is binary; no CRLF translation
        try:
            import msvcrt

            msvcrt.setmode(in_fd, os.O_BINARY)
            msvcrt.setmode(out_fd, os.O_BINARY)
        except Exception:  # noqa: BLE001
            pass

    # Importing unicorn may itself abort on a broken build; the parent sees
    # EOF and transparently falls back to the pure-Python implementation.
    try:
        import dewu_prf_unicorn as prf  # noqa: E402
        prf._ensure_loaded()
    except BaseException as exc:  # noqa: BLE001 - must report, never raise
        try:
            _write_message(out_fd, {"ok": False, "error": f"unicorn unavailable: {exc!r}"})
        except Exception:  # noqa: BLE001
            pass
        return 1

    _write_message(out_fd, {"ok": True, "ready": True, "backend": "unicorn"})

    while True:
        try:
            msg = _read_message(in_fd)
        except EOFError:
            return 0
        except Exception as exc:  # noqa: BLE001 - malformed frame ends the worker
            try:
                _write_message(out_fd, {"ok": False, "error": f"bad request: {exc!r}"})
            except Exception:  # noqa: BLE001
                pass
            return 2

        if msg.get("op") == "bye":
            return 0
        try:
            reply = _call(prf, msg)
        except BaseException as exc:  # noqa: BLE001 - one bad call must not kill us
            reply = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        try:
            _write_message(out_fd, reply)
        except Exception:  # noqa: BLE001 - parent gone
            return 3


if __name__ == "__main__":
    sys.exit(main())
