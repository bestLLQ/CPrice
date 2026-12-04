"""Regression tests for PyInstaller windowed (console=False) startup."""
from __future__ import annotations

import sys
import threading
import logging
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def test_ensure_stdio_redirects_none_streams(monkeypatch, tmp_path):
    import run

    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    monkeypatch.setattr(sys, "stdin", None)
    old = run._STDIO_STREAM
    try:
        run._ensure_stdio()
        assert sys.stdout is not None
        assert sys.stderr is sys.stdout
        assert sys.stdout.isatty() is False
        sys.stdout.write("stdio-ok\n")
        sys.stdout.flush()
        assert (tmp_path / "logs" / "cprice.log").is_file()
    finally:
        if run._STDIO_STREAM is not None and not run._STDIO_STREAM.closed:
            run._STDIO_STREAM.close()
        run._STDIO_STREAM = old


def test_uvicorn_config_survives_missing_console(monkeypatch):
    import run

    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)

    # Default uvicorn log_config would instantiate ColourizedFormatter and
    # crash on sys.stdout.isatty(); our config must skip it entirely.
    cfg = run._uvicorn_config(object(), 9999)
    assert cfg.log_config is None
    assert cfg.access_log is False


def test_crash_logging_uses_dedicated_file(monkeypatch, tmp_path):
    import run

    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    seen: dict[str, object] = {}
    monkeypatch.setattr(run.faulthandler, "enable", lambda **kwargs: seen.update(kwargs))
    old_stream = run._CRASH_LOG_STREAM
    old_path = run._CRASH_LOG_PATH
    old_installed = run._HOOKS_INSTALLED
    old_sys_hook = sys.excepthook
    old_thread_hook = getattr(threading, "excepthook", None)
    run._CRASH_LOG_STREAM = None
    run._CRASH_LOG_PATH = None
    try:
        path = run._setup_crash_logging()
        assert path == tmp_path / "logs" / "crash.log"
        assert path.is_file()
        assert "CPrice crash log opened" in path.read_text(encoding="utf-8")
        assert seen["all_threads"] is True
        assert seen["file"] is run._CRASH_LOG_STREAM
    finally:
        if run._CRASH_LOG_STREAM is not None and not run._CRASH_LOG_STREAM.closed:
            run._CRASH_LOG_STREAM.close()
        run._CRASH_LOG_STREAM = old_stream
        run._CRASH_LOG_PATH = old_path
        run._HOOKS_INSTALLED = old_installed
        sys.excepthook = old_sys_hook
        if old_thread_hook is not None:
            threading.excepthook = old_thread_hook


def test_configure_logging_always_creates_cprice_log(monkeypatch, tmp_path):
    import run

    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    root = logging.getLogger()
    old_handlers = list(root.handlers)
    old_level = root.level
    try:
        path = run._configure_logging()
        assert path == tmp_path / "logs" / "cprice.log"
        logging.getLogger("cprice.test").error("log-file-ok")
        for handler in root.handlers:
            handler.flush()
        assert "log-file-ok" in path.read_text(encoding="utf-8")
    finally:
        for handler in root.handlers:
            if handler not in old_handlers:
                handler.close()
        root.handlers = old_handlers
        root.setLevel(old_level)
