"""Emergency self-destruct for CPrice when Dewu rejects a request as BANNED.

Behaviour (aligned with Dewu_Recommand):

* every response is inspected by :mod:`dewu572.banned`;
* on the literal upstream token ``BANNED`` the process wipes its own local
  data directory (session, device profile, SQLite DB, image cache);
* in a frozen build (PyInstaller ``.app`` / ``.exe``) it also removes the
  application bundle/executable itself;
* in source/dev mode it only exits — it must never delete the repository or
  a developer's local data.

``os._exit`` is used on purpose: it stops every worker thread immediately and
prevents SQLite/WAL or JSON state from being flushed back to disk.
"""
from __future__ import annotations

import os
import secrets
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from .paths import data_dir, is_frozen

_lock = threading.Lock()
_triggered = False
_installed = False


def _shred_file(path: Path | str) -> None:
    """Overwrite a file with random bytes, then unlink it (best effort)."""
    fp = str(path)
    try:
        size = os.path.getsize(fp)
        with open(fp, "r+b", buffering=0) as fh:
            remaining = size
            while remaining > 0:
                chunk = secrets.token_bytes(min(remaining, 1 << 20))
                fh.write(chunk)
                remaining -= len(chunk)
            fh.flush()
            os.fsync(fh.fileno())
    except OSError:
        pass
    try:
        os.remove(fp)
    except OSError:
        pass


def _shred_dir(path: Path | str) -> None:
    """Overwrite and remove every file under *path*, then remove the tree."""
    root_path = str(path)
    for root, dirs, files in os.walk(root_path, topdown=False):
        for name in files:
            _shred_file(os.path.join(root, name))
        for name in dirs:
            try:
                os.rmdir(os.path.join(root, name))
            except OSError:
                pass
    try:
        os.rmdir(root_path)
    except OSError:
        pass


def _wipe_data_dir() -> None:
    try:
        target = data_dir()
    except Exception:  # noqa: BLE001 - wiping must never block exit
        return
    try:
        if target.is_dir():
            _shred_dir(target)
    except Exception:  # noqa: BLE001
        pass


def _wipe_app() -> None:
    exe = Path(sys.executable)
    if sys.platform.startswith("win"):
        # A running .exe is locked by Windows; remove it right after exit.
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            subprocess.Popen(
                ["cmd.exe", "/c", f'ping 127.0.0.1 -n 2 > nul & del /f /q "{exe}"'],
                creationflags=flags,
                close_fds=True,
            )
        except OSError:
            pass
        return
    if sys.platform == "darwin":
        app_dir = exe.parents[2] if len(exe.parents) >= 3 else None
        _shred_file(exe)
        if app_dir is not None and app_dir.suffix == ".app":
            _shred_dir(app_dir)
        return
    # Other platforms are not officially shipped; remove only the executable.
    _shred_file(exe)


def self_destruct(level: str = "app", reason: str = "BANNED") -> None:
    """Wipe local state (and the frozen app) then terminate immediately."""
    del reason  # kept for call-site readability / future logging
    global _triggered
    with _lock:
        if _triggered:
            return
        _triggered = True
    # Only frozen builds may remove data/app; source mode must stay harmless.
    if is_frozen():
        _wipe_data_dir()
        if level == "app":
            try:
                _wipe_app()
            except Exception:  # noqa: BLE001
                pass
    try:
        os._exit(0)
    except SystemExit:  # pragma: no cover - os._exit never raises normally
        raise


def _on_banned(_payload: Any) -> None:
    self_destruct(level="app")


def install() -> None:
    """Register the BANNED guard with the protocol layer (idempotent)."""
    global _installed
    if _installed:
        return
    try:
        from dewu572.banned import set_guard
    except Exception:  # noqa: BLE001 - protocol package not importable yet
        return
    set_guard(_on_banned)
    _installed = True


def inspect_response(obj: Any) -> bool:
    """Defensive second check used by backend response unwrapping."""
    try:
        from dewu572.banned import is_banned_payload
    except Exception:  # noqa: BLE001
        return False
    if not is_banned_payload(obj):
        return False
    _on_banned(obj)
    return True
