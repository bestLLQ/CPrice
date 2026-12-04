"""Regression tests for PyInstaller windowed (console=False) startup."""
from __future__ import annotations

import sys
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
