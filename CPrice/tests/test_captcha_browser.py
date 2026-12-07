"""485 过码浏览器选择：系统 Edge/Chrome 优先 → 缓存 chromium → 后台下载。"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for p in (str(ROOT), str(ROOT.parent / "code")):
    if p not in sys.path:
        sys.path.insert(0, p)

import pytest

from captcha import page as _page_module

_REAL_CANDIDATES = _page_module._system_browser_candidates


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    from captcha import page
    monkeypatch.setattr(page, "_BROWSER_READY", False)
    monkeypatch.setattr(page, "_DOWNLOAD_THREAD", None)
    # 默认无系统浏览器，各测试自行注入；避免结果依赖跑测试的机器装了什么。
    monkeypatch.setattr(page, "_system_browser_candidates", lambda: [])
    yield


def _fake_edge(tmp_path):
    exe = tmp_path / "msedge.exe"
    exe.write_bytes(b"MZ")
    return ("msedge", exe)


def test_prefers_system_edge(tmp_path, monkeypatch):
    from captcha import page

    edge = _fake_edge(tmp_path)
    monkeypatch.setattr(page, "_system_browser_candidates", lambda: [edge])
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "_MEI_junk"))
    extra = page._ensure_browser()
    assert extra["channel"] == "msedge"
    assert os.path.normpath(extra["executable_path"]) == os.path.normpath(str(edge[1]))
    assert page._BROWSER_READY
    # 系统浏览器不依赖 playwright 缓存目录，hook 注入的临时目录应被清掉。
    assert "PLAYWRIGHT_BROWSERS_PATH" not in os.environ


def test_system_browser_beats_cached_chromium(tmp_path, monkeypatch):
    from captcha import page

    cache = tmp_path / "ms-playwright"
    (cache / "chromium-1255").mkdir(parents=True)
    monkeypatch.setattr(page, "_default_browsers_dir", lambda: cache)
    edge = _fake_edge(tmp_path)
    monkeypatch.setattr(page, "_system_browser_candidates", lambda: [edge])
    extra = page._ensure_browser()
    assert extra["channel"] == "msedge"


def test_uses_cached_chromium_without_system_browser(tmp_path, monkeypatch):
    from captcha import page

    cache = tmp_path / "ms-playwright"
    (cache / "chromium_headless_shell-1255").mkdir(parents=True)
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "empty"))
    monkeypatch.setattr(page, "_default_browsers_dir", lambda: cache)
    extra = page._ensure_browser()
    assert extra == {}
    assert os.environ["PLAYWRIGHT_BROWSERS_PATH"] == str(cache)
    assert page._BROWSER_READY


def test_sync_install_when_nothing_available(tmp_path, monkeypatch):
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
        seen["env"] = kw.get("env")
        (cache / "chromium-1255").mkdir(parents=True)
        return R()

    monkeypatch.setattr(page.subprocess, "run", fake_run)
    extra = page._ensure_browser()
    assert extra == {}
    assert seen["cmd"] == ["node", "cli.js", "install", "chromium"]
    assert seen["env"]["PLAYWRIGHT_BROWSERS_PATH"] == str(cache)
    assert page._BROWSER_READY


def test_install_failure_raises_clear_error(tmp_path, monkeypatch):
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


def test_prefer_chromium_skips_system_browser(tmp_path, monkeypatch):
    """系统浏览器 launch 失败后的兜底：强制走缓存/下载 chromium。"""
    from captcha import page

    cache = tmp_path / "ms-playwright"
    (cache / "chromium-1255").mkdir(parents=True)
    monkeypatch.setattr(page, "_default_browsers_dir", lambda: cache)
    edge = _fake_edge(tmp_path)
    monkeypatch.setattr(page, "_system_browser_candidates", lambda: [edge])
    extra = page._ensure_browser(prefer_chromium=True)
    assert extra == {}
    assert os.environ["PLAYWRIGHT_BROWSERS_PATH"] == str(cache)


def test_prefetch_starts_background_download(tmp_path, monkeypatch):
    from captcha import page

    cache = tmp_path / "ms-playwright"
    monkeypatch.setattr(page, "_default_browsers_dir", lambda: cache)
    started = []

    def fake_install(dest):
        started.append(dest)
        (dest / "chromium-1255").mkdir(parents=True)

    monkeypatch.setattr(page, "_install_chromium", fake_install)
    page.prefetch_browser()
    assert page._DOWNLOAD_THREAD is not None
    page._DOWNLOAD_THREAD.join(timeout=5)
    assert started == [cache]
    assert page._BROWSER_READY


def test_prefetch_noop_with_system_browser(tmp_path, monkeypatch):
    from captcha import page

    edge = _fake_edge(tmp_path)
    monkeypatch.setattr(page, "_system_browser_candidates", lambda: [edge])
    monkeypatch.setattr(page, "_install_chromium",
                        lambda dest: pytest.fail("有系统浏览器时不应下载"))
    page.prefetch_browser()
    assert page._DOWNLOAD_THREAD is None


def test_prefetch_noop_with_cached_chromium(tmp_path, monkeypatch):
    from captcha import page

    cache = tmp_path / "ms-playwright"
    (cache / "chromium-1255").mkdir(parents=True)
    monkeypatch.setattr(page, "_default_browsers_dir", lambda: cache)
    monkeypatch.setattr(page, "_install_chromium",
                        lambda dest: pytest.fail("已有缓存时不应下载"))
    page.prefetch_browser()
    assert page._DOWNLOAD_THREAD is None


def test_ensure_waits_for_background_download(tmp_path, monkeypatch):
    from captcha import page

    cache = tmp_path / "ms-playwright"
    monkeypatch.setattr(page, "_default_browsers_dir", lambda: cache)

    def slow_install(dest):
        time.sleep(0.2)
        (dest / "chromium-1255").mkdir(parents=True)

    monkeypatch.setattr(page, "_install_chromium", slow_install)
    page.prefetch_browser()
    monkeypatch.setattr(page, "_install_chromium",
                        lambda dest: pytest.fail("应等待后台下载而不是重复下载"))
    extra = page._ensure_browser()
    assert extra == {}
    assert os.environ["PLAYWRIGHT_BROWSERS_PATH"] == str(cache)


def test_system_candidates_windows_paths(monkeypatch, tmp_path):
    """Windows 候选路径解析：Edge 优先于 Chrome，且只返回真实存在的 exe。"""
    from captcha import page

    pf = tmp_path / "PF"
    pf86 = tmp_path / "PF86"
    local = tmp_path / "Local"
    edge = pf86 / "Microsoft" / "Edge" / "Application" / "msedge.exe"
    chrome = pf / "Google" / "Chrome" / "Application" / "chrome.exe"
    edge.parent.mkdir(parents=True)
    edge.write_bytes(b"MZ")
    chrome.parent.mkdir(parents=True)
    chrome.write_bytes(b"MZ")
    monkeypatch.setattr(page.os, "name", "nt")
    monkeypatch.setattr(page.sys, "platform", "win32")
    # autouse fixture 把它替换成了空 stub，这里恢复真实实现。
    monkeypatch.setattr(page, "_system_browser_candidates", _REAL_CANDIDATES)
    monkeypatch.setenv("PROGRAMFILES", str(pf))
    monkeypatch.setenv("PROGRAMFILES(X86)", str(pf86))
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    cands = [(ch, os.path.normpath(exe)) for ch, exe in page._system_browser_candidates()]
    assert cands == [("msedge", os.path.normpath(str(edge))),
                     ("chrome", os.path.normpath(str(chrome)))]
