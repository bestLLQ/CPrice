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

import json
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

# ---------------- remote kill switch ----------------
def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name) or default)
    except (TypeError, ValueError):
        return default


CONFIG_CHECK_URL = (os.environ.get("CPRICE_CONFIG_URL") or "http://www.arch7.top:7788/api/config").strip()
WATCHDOG_INTERVAL = _env_float("CPRICE_WATCHDOG_INTERVAL", 300.0)
WATCHDOG_TIMEOUT = _env_float("CPRICE_WATCHDOG_TIMEOUT", 10.0)
_watchdog_started = False
_watchdog_lock = threading.Lock()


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
            sub = os.path.join(root, name)
            if os.path.islink(sub):
                try:
                    os.unlink(sub)  # PyInstaller .app bundles use symlinked dirs
                except OSError:
                    pass
                continue
            try:
                os.rmdir(sub)
            except OSError:
                pass
    try:
        os.rmdir(root_path)
    except OSError:
        pass
    if os.path.exists(root_path):
        # Last-resort cleanup for leftover empty dirs / symlinks.
        import shutil

        shutil.rmtree(root_path, ignore_errors=True)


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


def _stop_prf_worker() -> None:
    """Close the isolated Unicorn worker before deleting the executable.

    The worker is a second instance of ``CPrice.exe``; while it is alive
    Windows refuses to delete the file, which would leave the app behind.
    """
    try:
        from dewu572 import native

        closer = getattr(native.prf, "close", None)
        if callable(closer):
            closer()
    except Exception:  # noqa: BLE001 - shutdown must never block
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
        _stop_prf_worker()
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


# ---------------- remote config watchdog ----------------
def watchdog_enabled() -> bool:
    """Production (frozen) builds are guarded by default.

    Source mode stays free of the remote kill switch unless CPRICE_WATCHDOG=1,
    so local development and CI never wipe themselves when offline.
    """
    raw = (os.environ.get("CPRICE_WATCHDOG") or "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return is_frozen()


def is_config_allowed(url: str | None = None, timeout: float | None = None) -> bool:
    """Only HTTP 200 + {"ok": true, "content": "OK"} permits the app to run."""
    import urllib.request

    target = url or CONFIG_CHECK_URL
    wait = WATCHDOG_TIMEOUT if timeout is None else timeout
    try:
        with urllib.request.urlopen(target, timeout=wait) as resp:
            if getattr(resp, "status", 200) != 200:
                return False
            raw = resp.read(65536).decode("utf-8", "replace")
        data = json.loads(raw)
        return (
            isinstance(data, dict)
            and data.get("ok") is True
            and isinstance(data.get("content"), str)
            and data["content"].strip() == "OK"
        )
    except Exception:  # noqa: BLE001 - offline / timeout / 404 / 500 / bad JSON = deny
        return False


def start_watchdog() -> bool:
    """Check the config endpoint immediately, then poll every 5 minutes."""
    global _watchdog_started
    with _watchdog_lock:
        if _watchdog_started:
            return False
        if not watchdog_enabled():
            return False
        _watchdog_started = True
    if not is_config_allowed():
        self_destruct(level="app", reason="watchdog")
        return False
    threading.Thread(target=_watchdog_loop, name="cprice-watchdog", daemon=True).start()
    return True


def _watchdog_loop() -> None:
    while True:
        time.sleep(WATCHDOG_INTERVAL)
        if not is_config_allowed():
            self_destruct(level="app", reason="watchdog")
            return
