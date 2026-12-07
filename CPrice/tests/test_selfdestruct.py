"""BANNED response -> self-destruct regression tests."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for p in (str(ROOT), str(ROOT.parent / "code")):
    if p not in sys.path:
        sys.path.insert(0, p)


def test_banned_payload_detection():
    from dewu572.banned import is_banned_payload

    assert is_banned_payload("BANNED")
    assert is_banned_payload(b"BANNED")
    assert is_banned_payload({"code": "BANNED"})
    assert is_banned_payload({"code": 200, "msg": "request banned"})
    assert is_banned_payload({"errorCode": "BANNED_DEVICE"})
    assert is_banned_payload({"http": 200, "kind": "plaintext", "body": b"BANNED"})
    assert is_banned_payload({"data": {"msg": "BANNED by risk control"}})
    assert is_banned_payload({"raw": "BANNED"})

    # Product content and ordinary errors must never trigger a wipe.
    assert not is_banned_payload({"code": 200, "msg": "ok", "data": {"productList": [{"title": "BANNED TEE"}]}})
    assert not is_banned_payload({"code": 403, "msg": "forbidden"})
    assert not is_banned_payload({"title": "BANNED"})
    assert not is_banned_payload({"body": {"code": 200, "data": []}})


def test_session_call_invokes_guard(monkeypatch):
    from dewu572 import banned, client

    hits: list[dict] = []
    banned.set_guard(lambda obj: hits.append(obj))
    try:
        monkeypatch.setattr(client.Session, "post", lambda self, *a, **k: (200, b"{}"))
        monkeypatch.setattr(client, "decrypt_response", lambda raw: ({"code": "BANNED"}, "json"))
        client.Session().call("/api/test", {})
    finally:
        banned.set_guard(None)
    # call() 会就地补充 _error_kind，供上层展示；核心断言是 BANNED 被拦截。
    assert len(hits) == 1 and hits[0]["code"] == "BANNED"


def test_install_registers_guard():
    from backend import selfdestruct
    from dewu572 import banned

    old = banned._guard
    monkeypatch_installed = selfdestruct._installed
    try:
        banned.set_guard(None)
        selfdestruct._installed = False
        selfdestruct.install()
        assert banned._guard is selfdestruct._on_banned
    finally:
        banned.set_guard(old)
        selfdestruct._installed = monkeypatch_installed


def test_dev_mode_self_destruct_never_deletes_files(monkeypatch, tmp_path):
    from backend import selfdestruct

    data = tmp_path / "data"
    data.mkdir()
    victim = data / "session.json"
    victim.write_text('{"uuid":"secret"}', encoding="utf-8")

    exits: list[int] = []
    monkeypatch.setattr(selfdestruct, "data_dir", lambda: data)
    monkeypatch.setattr(selfdestruct, "is_frozen", lambda: False)
    monkeypatch.setattr(selfdestruct.os, "_exit", lambda code: exits.append(code))
    monkeypatch.setattr(selfdestruct, "_triggered", False)

    selfdestruct.self_destruct(level="app")
    selfdestruct.self_destruct(level="app")  # idempotent

    assert victim.exists()
    assert exits == [0]


def test_frozen_self_destruct_wipes_bundle_and_keeps_data(monkeypatch, tmp_path):
    from backend import selfdestruct

    data = tmp_path / "data"
    (data / "img_cache").mkdir(parents=True)
    (data / "session.json").write_text('{"uuid":"secret"}', encoding="utf-8")
    (data / "cprice.db").write_bytes(b"sqlite")
    (data / "img_cache" / "a.jpg").write_bytes(b"jpeg")

    app_dir = tmp_path / "CPrice.app"
    macos = app_dir / "Contents" / "MacOS"
    macos.mkdir(parents=True)
    exe = macos / "CPrice"
    exe.write_bytes(b"binary")
    (app_dir / "Contents" / "Info.plist").write_text("plist", encoding="utf-8")

    exits: list[int] = []
    monkeypatch.setattr(selfdestruct, "data_dir", lambda: data)
    monkeypatch.setattr(selfdestruct, "is_frozen", lambda: True)
    monkeypatch.setattr(selfdestruct.sys, "executable", str(exe))
    monkeypatch.setattr(selfdestruct.sys, "platform", "darwin")
    monkeypatch.setattr(selfdestruct.os, "_exit", lambda code: exits.append(code))
    monkeypatch.setattr(selfdestruct, "_triggered", False)

    selfdestruct.self_destruct(level="app")

    assert data.exists()
    assert (data / "session.json").exists()
    assert (data / "cprice.db").exists()
    assert not app_dir.exists()
    assert exits == [0]


def test_inspect_response_triggers_destruct(monkeypatch):
    from backend import selfdestruct

    calls: list[str] = []
    monkeypatch.setattr(selfdestruct, "self_destruct", lambda level="app", reason="BANNED": calls.append(level))

    assert selfdestruct.inspect_response({"code": "BANNED"}) is True
    assert selfdestruct.inspect_response({"code": 200, "data": []}) is False
    assert calls == ["app"]


def test_shred_dir_removes_symlinked_directories(tmp_path):
    from backend.selfdestruct import _shred_dir

    real = tmp_path / "real"
    real.mkdir()
    (real / "payload.bin").write_bytes(b"x")

    bundle = tmp_path / "Fake.app" / "Contents"
    (bundle / "Frameworks").mkdir(parents=True)
    (bundle / "Frameworks" / "Python.framework").symlink_to(real, target_is_directory=True)
    (bundle / "Info.plist").write_text("plist", encoding="utf-8")

    _shred_dir(tmp_path / "Fake.app")

    assert not (tmp_path / "Fake.app").exists()
    assert (real / "payload.bin").exists()  # only the link is removed
