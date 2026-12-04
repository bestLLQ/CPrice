"""Isolated Unicorn PRF worker: correctness, speed and crash fallback."""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CODE = ROOT.parent / "code"
for path in (str(ROOT), str(CODE)):
    if path not in sys.path:
        sys.path.insert(0, path)

unicorn = pytest.importorskip("unicorn")


@pytest.fixture()
def proxy():
    from dewu572.native import _py_prf
    from dewu572.native.prf_proxy import WorkerPRF

    worker = WorkerPRF(_py_prf)
    try:
        yield worker
    finally:
        worker.close()


def test_worker_matches_pure_python(proxy):
    from dewu572.native import _py_prf

    iv = os.urandom(16)
    for size in (16, 256, 1500):
        plaintext = os.urandom(size)
        expected = _py_prf.encrypt(plaintext, iv)
        actual = proxy.encrypt(plaintext, iv)
        assert actual == expected
        assert proxy.compute_plaintext(
            expected[:-16], expected[-16:], len(expected) - 16
        ) == _py_prf.compute_plaintext(
            expected[:-16], expected[-16:], len(expected) - 16
        )


def test_worker_is_much_faster_than_pure_python(proxy):
    from dewu572.native import _py_prf

    iv = os.urandom(16)
    plaintext = os.urandom(512)

    start = time.perf_counter()
    expected = _py_prf.encrypt(plaintext, iv)
    pure_seconds = time.perf_counter() - start

    start = time.perf_counter()
    assert proxy.encrypt(plaintext, iv) == expected
    worker_seconds = time.perf_counter() - start

    if not proxy.healthy:
        pytest.skip("Unicorn crashed in this environment; worker fell back")

    # Pure Python is 200-500x slower; require at least a 10x win to stay
    # robust on noisy CI machines (worker startup is included above).
    assert worker_seconds < pure_seconds / 10


def test_worker_restarts_after_child_exit(proxy):
    iv = os.urandom(16)
    first = proxy.encrypt(b"hello world", iv)
    proxy._kill(proxy._proc)  # simulate an access violation / crash
    proxy._proc = None
    assert proxy.encrypt(b"hello world", iv) == first


def test_crash_degrades_to_pure_python(monkeypatch):
    from dewu572.native import _py_prf
    from dewu572.native.prf_proxy import WorkerPRF

    worker = WorkerPRF(_py_prf)
    monkeypatch.setattr(worker, "spawn", lambda: False)
    iv = os.urandom(16)
    expected = _py_prf.encrypt(b"fallback payload", iv)
    assert worker.encrypt(b"fallback payload", iv) == expected
    assert worker.healthy is False
    # Calls keep working through the fallback backend.
    assert worker.encrypt(b"fallback payload", iv) == expected


def test_windows_selects_worker_backend(monkeypatch):
    from dewu572 import native

    monkeypatch.setattr(native.sys, "platform", "win32")
    monkeypatch.delenv("DEWU_USE_UNICORN", raising=False)
    monkeypatch.delenv("CPRICE_PRF_WORKER", raising=False)
    monkeypatch.delenv("CPRICE_PRF_BACKEND", raising=False)
    module, name = native._load_backend()
    assert name == "unicorn-worker"
    assert module.backend == "unicorn-worker"
    module.close()


def test_windows_worker_can_be_disabled(monkeypatch):
    from dewu572 import native

    monkeypatch.setattr(native.sys, "platform", "win32")
    monkeypatch.delenv("DEWU_USE_UNICORN", raising=False)
    monkeypatch.delenv("CPRICE_PRF_BACKEND", raising=False)
    monkeypatch.setenv("CPRICE_PRF_WORKER", "0")
    module, name = native._load_backend()
    assert name == "python"


def test_worker_command_is_runnable():
    from dewu572.native.prf_proxy import worker_command

    cmd = worker_command()
    assert cmd
    assert cmd[0] == sys.executable


def test_explicit_backend_override(monkeypatch):
    from dewu572 import native

    monkeypatch.setenv("CPRICE_PRF_BACKEND", "python")
    module, name = native._load_backend()
    assert name == "python"

    monkeypatch.setenv("CPRICE_PRF_BACKEND", "worker")
    module, name = native._load_backend()
    assert name == "unicorn-worker"
    module.close()


def test_diagnostics_endpoint_reports_backend():
    from fastapi.testclient import TestClient

    from backend.app import app

    with TestClient(app) as client:
        res = client.get("/api/diagnostics/prf")
    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is True, body
    assert body["backend"] in {"unicorn", "unicorn-worker"}
    if body["healthy"]:
        # 1 KB roundtrip through Unicorn is a few tens of ms at most.
        assert body["roundtrip_ms"] < 2000, body
