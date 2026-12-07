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


# --- 485 captcha emulation routed through the worker -----------------------

CAPTCHA_IV_VECTORS = [
    ("8f69cefd-ea7c-4493-9357-912963f631a8", "1266049d9034eeed0a9a4a7eb4c1e15d"),
    ("64d27285-042e-4392-85fb-bcd77e2ec91d", "b2bb671b5bec0af080cd9345c93bb14b"),
    ("c121fc1b-abca-4ee3-821d-801305be08d9", "242fd0b8757cbd8b85bdaf677f5ff34c"),
]


def test_worker_captcha_iv_known_vectors(proxy):
    for uuid_str, expected_hex in CAPTCHA_IV_VECTORS:
        iv = proxy.captcha_iv(uuid_str)
        assert iv.hex() == expected_hex, uuid_str


def test_worker_captcha_iv_failure_raises(proxy, monkeypatch):
    # No pure-Python fallback exists for IV emulation: it must raise, never
    # run Unicorn in the caller's (Windows main) process.
    def boom(obj):
        raise RuntimeError("worker unavailable")

    monkeypatch.setattr(proxy, "_call", boom)
    with pytest.raises(RuntimeError):
        proxy.captcha_iv(CAPTCHA_IV_VECTORS[0][0])


def test_captcha_cipher_matches_worker_prf(proxy):
    # captcha/_vendor/prf_unicorn and the business worker PRF share the same
    # native runtime: outputs must be byte-identical so routing is lossless.
    from captcha._vendor import prf_unicorn as cap_prf

    iv = bytes.fromhex(CAPTCHA_IV_VECTORS[0][1])
    for size in (8, 16, 64, 300):
        buf = os.urandom(size - size % 8 or 8)
        assert cap_prf.compute_keystream(buf, iv, len(buf)) == proxy.compute_keystream(buf, iv, len(buf))


def test_bridge_routes_to_worker_on_windows(monkeypatch):
    from captcha._vendor import bridge

    calls = {}

    class FakePrf:
        def compute_keystream(self, keybuf, iv16, count):
            calls["keystream"] = (keybuf, iv16, count)
            return b"\x01" * count

        def compute_plaintext(self, body, iv16, count):
            calls["plaintext"] = (body, iv16, count)
            return b"\x02" * count

        def captcha_iv(self, uuid_str, plaintext=b""):
            calls["iv"] = (uuid_str, plaintext)
            return bytes.fromhex(CAPTCHA_IV_VECTORS[0][1])

    class FakeNative:
        PRF_BACKEND = "unicorn-worker"
        prf = FakePrf()

    monkeypatch.setattr(bridge, "_IS_WINDOWS", True)
    monkeypatch.setattr(bridge, "_native", lambda: FakeNative)

    iv = bytes.fromhex(CAPTCHA_IV_VECTORS[0][1])
    assert bridge.compute_keystream(b"abcdefgh", iv, 8) == b"\x01" * 8
    assert calls["keystream"] == (b"abcdefgh", iv, 8)
    assert bridge.compute_plaintext(b"abcdefgh", iv, 8) == b"\x02" * 8
    assert bridge.iv_for(CAPTCHA_IV_VECTORS[0][0], b"pt") == iv
    assert calls["iv"] == (CAPTCHA_IV_VECTORS[0][0], b"pt")


def test_bridge_windows_without_worker_raises(monkeypatch):
    from captcha._vendor import bridge

    monkeypatch.setattr(bridge, "_IS_WINDOWS", True)
    monkeypatch.setattr(bridge, "_native", lambda: None)
    with pytest.raises(RuntimeError):
        bridge.compute_keystream(b"abcdefgh", b"\x00" * 16, 8)
    with pytest.raises(RuntimeError):
        bridge.iv_for(CAPTCHA_IV_VECTORS[0][0])


def test_bridge_inprocess_matches_known_vector(monkeypatch):
    # Non-Windows path stays in-process and still produces correct IVs.
    from captcha._vendor import bridge

    monkeypatch.setattr(bridge, "_IS_WINDOWS", False)
    uuid_str, expected_hex = CAPTCHA_IV_VECTORS[0]
    assert bridge.iv_for(uuid_str).hex() == expected_hex


def test_captcha_envelope_end_to_end():
    from captcha._vendor.envelope import build_captcha_data

    uuid_str, iv_hex = CAPTCHA_IV_VECTORS[0]
    data, meta = build_captcha_data(b'{"a":1}', uuid_str=uuid_str)
    assert meta["uuid"] == uuid_str
    assert meta["iv"] == iv_hex
    assert data and meta["md5"]
