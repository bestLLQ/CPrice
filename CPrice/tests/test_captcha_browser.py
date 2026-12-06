"""冻结版 playwright 浏览器路径修正与自动下载的回归测试（mock，不出网）。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for p in (str(ROOT), str(ROOT.parent / "code")):
    if p not in sys.path:
        sys.path.insert(0, p)

import pytest


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    from captcha import page
    monkeypatch.setattr(page, "_BROWSER_READY", False)
    yield
    monkeypatch.setattr(page, "_BROWSER_READY", False)


def test_uses_default_cache_when_meipass_empty(tmp_path, monkeypatch):
    from captcha import page

    meipass = tmp_path / "_MEI000027242" / "playwright" / "driver" / "package" / ".local-browsers"
    meipass.mkdir(parents=True)
    cache = tmp_path / "ms-playwright"
    (cache / "chromium_headless_shell-1255").mkdir(parents=True)
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(meipass))
    monkeypatch.setattr(page, "_default_browsers_dir", lambda: cache)
    page._ensure_browser()
    import os
    assert os.environ["PLAYWRIGHT_BROWSERS_PATH"] == str(cache)
    assert page._BROWSER_READY


def test_keeps_existing_bundled_browsers(tmp_path, monkeypatch):
    from captcha import page

    bundled = tmp_path / "bundled"
    (bundled / "chromium-1255").mkdir(parents=True)
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(bundled))
    page._ensure_browser()
    import os
    assert os.environ["PLAYWRIGHT_BROWSERS_PATH"] == str(bundled)


def test_auto_install_when_missing(tmp_path, monkeypatch):
    from captcha import page

    cache = tmp_path / "ms-playwright"
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "empty"))
    monkeypatch.setattr(page, "_default_browsers_dir", lambda: cache)
    monkeypatch.setattr(page, "_driver_cli", lambda: ("node", "cli.js", {}))
    seen = {}

    class R:
        returncode = 0
        stdout = b""
        stderr = b""

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        (cache / "chromium-1255").mkdir(parents=True)
        return R()

    monkeypatch.setattr(page.subprocess, "run", fake_run)
    page._ensure_browser()
    assert seen["cmd"] == ["node", "cli.js", "install", "chromium"]
    assert page._BROWSER_READY


def test_auto_install_failure_raises_clear_error(tmp_path, monkeypatch):
    from captcha import page
    from captcha.errors import PageBridgeError

    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "empty"))
    monkeypatch.setattr(page, "_default_browsers_dir", lambda: tmp_path / "cache")
    monkeypatch.setattr(page, "_driver_cli", lambda: ("node", "cli.js", {}))

    class R:
        returncode = 1
        stdout = b""
        stderr = b"download failed: ETIMEDOUT"

    monkeypatch.setattr(page.subprocess, "run", lambda *a, **k: R())
    with pytest.raises(PageBridgeError) as ei:
        page._ensure_browser()
    assert "chromium" in str(ei.value)
    assert "ETIMEDOUT" in str(ei.value)


def test_prefers_embedded_browsers_in_frozen(tmp_path, monkeypatch):
    """冻结版：安装包内嵌 playwright_browsers/ 优先于 env / 系统缓存。"""
    from captcha import page

    base = tmp_path / "_MEI000027242"
    embedded = base / "playwright_browsers"
    (embedded / "chromium_headless_shell-1255").mkdir(parents=True)
    bad = base / "playwright" / "driver" / "package" / ".local-browsers"
    bad.mkdir(parents=True)
    cache = tmp_path / "ms-playwright"
    (cache / "chromium-1255").mkdir(parents=True)
    monkeypatch.setattr(sys, "_MEIPASS", str(base), raising=False)
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(bad))
    monkeypatch.setattr(page, "_default_browsers_dir", lambda: cache)
    page._ensure_browser()
    import os
    assert os.environ["PLAYWRIGHT_BROWSERS_PATH"] == str(embedded)
    assert page._BROWSER_READY


def test_frozen_macos_app_resources_layout(tmp_path, monkeypatch):
    """macOS .app：浏览器在 Contents/Resources/playwright_browsers（_MEIPASS=Frameworks）。"""
    from captcha import page

    contents = tmp_path / "CPrice.app" / "Contents"
    frameworks = contents / "Frameworks"
    frameworks.mkdir(parents=True)
    embedded = contents / "Resources" / "playwright_browsers"
    (embedded / "chromium-1243").mkdir(parents=True)
    monkeypatch.setattr(sys, "_MEIPASS", str(frameworks), raising=False)
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(frameworks / "playwright/driver/package/.local-browsers"))
    page._ensure_browser()
    import os
    assert os.environ["PLAYWRIGHT_BROWSERS_PATH"] == str(embedded)
