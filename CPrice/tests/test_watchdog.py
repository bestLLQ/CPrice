"""Remote config watchdog tests: 200 OK / BANNED / 404 / 500 / offline / 5 min."""
from __future__ import annotations

import io
import json
import sys
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for p in (str(ROOT), str(ROOT.parent / "code")):
    if p not in sys.path:
        sys.path.insert(0, p)


class _FakeResp:
    def __init__(self, payload: bytes, status: int = 200):
        self._buf = io.BytesIO(payload)
        self.status = status

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


@pytest.fixture(autouse=True)
def _reset_watchdog(monkeypatch):
    from backend import selfdestruct

    selfdestruct._watchdog_started = False
    yield
    selfdestruct._watchdog_started = False


def test_config_allowed_only_on_200_ok():
    from backend import selfdestruct

    payload = json.dumps({"ok": True, "content": "OK"}).encode()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("urllib.request.urlopen", lambda *a, **k: _FakeResp(payload, 200))
        assert selfdestruct.is_config_allowed() is True


@pytest.mark.parametrize("body", [
    {"ok": True, "content": "BANNED"},
    {"ok": True, "content": "OTHER"},
    {"ok": True, "content": ""},
    {"ok": False, "content": "OK"},
    {"ok": False, "message": "配置文件不存在", "content": ""},
])
def test_config_denied_on_non_ok_payload(body):
    from backend import selfdestruct

    payload = json.dumps(body).encode()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("urllib.request.urlopen", lambda *a, **k: _FakeResp(payload, 200))
        assert selfdestruct.is_config_allowed() is False


def test_config_denied_on_http_404_and_500():
    from backend import selfdestruct

    err404 = urllib.error.HTTPError(selfdestruct.CONFIG_CHECK_URL, 404, "Not Found", {}, None)
    err500 = urllib.error.HTTPError(selfdestruct.CONFIG_CHECK_URL, 500, "Server Error", {}, None)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("urllib.request.urlopen", lambda *a, **k: (_ for _ in ()).throw(err404))
        assert selfdestruct.is_config_allowed() is False
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("urllib.request.urlopen", lambda *a, **k: (_ for _ in ()).throw(err500))
        assert selfdestruct.is_config_allowed() is False


def test_config_denied_on_network_error_and_bad_json():
    from backend import selfdestruct

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("urllib.request.urlopen", lambda *a, **k: (_ for _ in ()).throw(urllib.error.URLError("down")))
        assert selfdestruct.is_config_allowed() is False
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("urllib.request.urlopen", lambda *a, **k: _FakeResp(b"not-json", 200))
        assert selfdestruct.is_config_allowed() is False


def test_start_watchdog_destructs_immediately_when_denied(monkeypatch):
    from backend import selfdestruct

    calls: list[str] = []
    monkeypatch.setattr(selfdestruct, "watchdog_enabled", lambda: True)
    monkeypatch.setattr(selfdestruct, "is_config_allowed", lambda *a, **k: False)
    monkeypatch.setattr(selfdestruct, "self_destruct", lambda level="app", reason="": calls.append(reason))
    monkeypatch.setattr(selfdestruct.threading, "Thread", lambda *a, **k: pytest.fail("thread must not start"))

    assert selfdestruct.start_watchdog() is False
    assert calls == ["watchdog"]


def test_start_watchdog_spawns_thread_when_allowed(monkeypatch):
    from backend import selfdestruct

    started: list[bool] = []

    class _Thread:
        def __init__(self, *a, **k):
            pass

        def start(self):
            started.append(True)

    monkeypatch.setattr(selfdestruct, "watchdog_enabled", lambda: True)
    monkeypatch.setattr(selfdestruct, "is_config_allowed", lambda *a, **k: True)
    monkeypatch.setattr(selfdestruct.threading, "Thread", _Thread)

    assert selfdestruct.start_watchdog() is True
    assert started == [True]


def test_watchdog_disabled_in_source_mode(monkeypatch):
    from backend import selfdestruct

    monkeypatch.delenv("CPRICE_WATCHDOG", raising=False)
    monkeypatch.setattr(selfdestruct, "is_frozen", lambda: False)
    assert selfdestruct.watchdog_enabled() is False

    monkeypatch.setenv("CPRICE_WATCHDOG", "1")
    assert selfdestruct.watchdog_enabled() is True


def test_watchdog_checks_every_5_minutes_and_destructs(monkeypatch):
    from backend import selfdestruct

    assert selfdestruct.WATCHDOG_INTERVAL == 300.0
    sleeps: list[float] = []
    calls: list[str] = []
    results = iter([True, False])

    monkeypatch.setattr(selfdestruct.time, "sleep", lambda sec: sleeps.append(sec))
    monkeypatch.setattr(selfdestruct, "is_config_allowed", lambda *a, **k: next(results))
    monkeypatch.setattr(selfdestruct, "self_destruct", lambda level="app", reason="": calls.append(reason))

    selfdestruct._watchdog_loop()
    assert sleeps == [300.0, 300.0]
    assert calls == ["watchdog"]
