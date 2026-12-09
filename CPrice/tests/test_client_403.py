"""403/HTTP 状态与请求节流的回归测试。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for p in (str(ROOT), str(ROOT.parent / "code")):
    if p not in sys.path:
        sys.path.insert(0, p)


def _jwt(payload=None):
    import base64

    payload = payload or {"uuid": "a" * 32, "exp": 1999999999}
    raw = json.dumps(payload, separators=(",", ":")).encode()
    enc = base64.urlsafe_b64encode(raw).decode().rstrip("=")
    return "Bearer header." + enc + ".sig"


def test_post_returns_real_http_status(monkeypatch):
    from dewu572 import client

    class Result:
        returncode = 0
        stdout = b'{"code":403,"msg":"request rejected"}\n__CPRICE_HTTP_CODE__403'
        stderr = b""

    monkeypatch.setattr("subprocess.run", lambda *a, **k: Result())
    s = client.Session(jwt_uuid="a" * 32)
    status, raw = s.post("/api/test", {"x": 1}, sign=False, encrypt=False)
    assert status == 403
    assert raw == b'{"code":403,"msg":"request rejected"}'


def test_post_transport_failure_is_not_200(monkeypatch):
    from dewu572 import client

    class Result:
        returncode = 6
        stdout = b""
        stderr = b"Could not resolve host"

    monkeypatch.setattr("subprocess.run", lambda *a, **k: Result())
    s = client.Session(jwt_uuid="a" * 32)
    status, raw = s.post("/api/test", {"x": 1}, sign=False, encrypt=False)
    assert status == 0
    assert json.loads(raw)["code"] == 0


def test_failure_kind_does_not_treat_403_as_banned():
    from dewu572.client import failure_kind

    assert failure_kind(403, {"code": 403, "msg": "请求已拒绝"}) == "forbidden"
    assert failure_kind(403, {"code": 403, "msg": "操作过于频繁"}) == "rate_limited"
    assert failure_kind(403, {"code": 403, "msg": "当前设备环境存在异常"}) == "device_rejected"
    assert failure_kind(401, {"code": 401}) == "auth_expired"
    assert failure_kind(0, {}) == "transport"


def test_call_cools_down_and_retries_403_once(monkeypatch):
    from dewu572 import client

    monkeypatch.setenv("CPRICE_MIN_REQUEST_INTERVAL", "0")
    monkeypatch.setenv("CPRICE_403_COOLDOWN", "0")
    client.PACER.reset()
    responses = [
        (403, '{"code":403,"msg":"请求已拒绝","error":true}'.encode("utf-8")),
        (200, b'{"code":200,"data":{"ok":true}}'),
    ]
    seen = []

    def fake_post(self, path, body, **kwargs):
        seen.append(path)
        return responses.pop(0)

    monkeypatch.setattr(client.Session, "post", fake_post)
    monkeypatch.setattr(client, "decrypt_response",
                        lambda raw: (json.loads(raw), "json"))
    try:
        result = client.Session(jwt_uuid="a" * 32).call("/api/test", {})
    finally:
        client.PACER.reset()
    assert len(seen) == 2
    assert result["http"] == 200
    assert result["body"]["code"] == 200


def test_call_refreshes_sk_and_retries_403(monkeypatch):
    """HTTP 403 触发一次设备 SK 恢复，并用新 SK 重试。"""
    from dewu572 import client

    monkeypatch.setenv("CPRICE_MIN_REQUEST_INTERVAL", "0")
    monkeypatch.setenv("CPRICE_403_COOLDOWN", "0")
    client.PACER.reset()
    client.set_device_recovery(lambda: "N" * 92)
    client._device_recovery_at = 0.0
    responses = [
        (403, '{"code":403,"msg":"当前设备环境存在异常"}'.encode("utf-8")),
        (200, b'{"code":200,"data":{"ok":true}}'),
    ]
    sk_seen = []

    def fake_post(self, path, body, **kwargs):
        sk_seen.append(self.headers.get("SK"))
        return responses.pop(0)

    monkeypatch.setattr(client.Session, "post", fake_post)
    monkeypatch.setattr(client, "decrypt_response",
                        lambda raw: (json.loads(raw), "json"))
    try:
        session = client.Session(jwt_uuid="a" * 32)
        session.headers["SK"] = "O" * 92
        result = session.call("/api/test", {})
    finally:
        client.set_device_recovery(None)
        client._device_recovery_at = 0.0
        client.PACER.reset()

    assert len(sk_seen) == 2
    assert sk_seen == ["O" * 92, "N" * 92]
    assert result["http"] == 200


def test_from_device_reuses_skc_and_sends_cookie(monkeypatch, tmp_path):
    from dewu572 import client

    token = _jwt()
    session = {
        "uuid": "a" * 32, "oaid": "b" * 16, "sk": "s" * 92,
        "skc": "c" * 21, "adi_pool": ["Z" * 43 + "="],
        "ltk_suffix": "abc123",
        "shumeiid": "20260101000000" + "d" * 48,
        "x_auth_token": token, "login_token": "login-token",
    }
    from backend import identity

    sf = tmp_path / "session.json"
    pf = tmp_path / "device_profile.json"
    profile = identity.new_profile()
    profile["sk"] = "s" * 92
    profile["sk_source"] = "mint"
    profile["sk_issued_at"] = 1
    sf.write_text(json.dumps(session), encoding="utf-8")
    pf.write_text(json.dumps(profile), encoding="utf-8")
    s = client.Session.from_device(str(sf), str(pf))
    assert s.headers["skc"] == "c" * 21
    assert s.headers["Cookie"] == "duToken=login-token"
    assert len(s.headers["ltk"]) == 41


def test_from_device_recasts_legacy_42char_skc(tmp_path):
    """旧副本写入的 42 位 skc 会被服务端格式校验拒成 403，必须重铸为 21 位并回写。"""
    from dewu572 import client

    token = _jwt()
    session = {
        "uuid": "a" * 32, "oaid": "b" * 16, "sk": "s" * 92,
        "skc": "c" * 42, "adi_pool": ["Z" * 43 + "="],
        "ltk_suffix": "abc123",
        "shumeiid": "20260101000001" + "d" * 48,
        "x_auth_token": token, "login_token": "login-token",
    }
    from backend import identity

    sf = tmp_path / "session.json"
    pf = tmp_path / "device_profile.json"
    profile = identity.new_profile()
    profile["sk"] = "s" * 92
    profile["sk_source"] = "mint"
    profile["sk_issued_at"] = 1
    profile["shumeiid"] = "20260101000000" + "d" * 48
    sf.write_text(json.dumps(session), encoding="utf-8")
    pf.write_text(json.dumps(profile), encoding="utf-8")

    s = client.Session.from_device(str(sf), str(pf))
    assert len(s.headers["skc"]) == 21
    assert s.headers["skc"] != "c" * 42
    # shumeiid 对齐设备画像（安装级固定指纹）
    assert s.headers["shumeiid"] == profile["shumeiid"]
    # 回写会话：下次启动直接复用合法 21 位，不再重铸
    saved = json.loads(sf.read_text(encoding="utf-8"))
    assert saved["skc"] == s.headers["skc"]
    assert saved["shumeiid"] == profile["shumeiid"]
    s2 = client.Session.from_device(str(sf), str(pf))
    assert s2.headers["skc"] == s.headers["skc"]


def test_plaintext_403_keeps_server_message(monkeypatch):
    """403 错误页是明文，解密失败时也必须保留服务端 msg。"""
    from dewu572 import client

    monkeypatch.setenv("CPRICE_MIN_REQUEST_INTERVAL", "0")
    monkeypatch.setenv("CPRICE_403_COOLDOWN", "0")
    client.PACER.reset()
    calls = []

    def fake_post(self, path, body, **kwargs):
        calls.append(path)
        return 403, '{"code":403,"msg":"请求已拒绝"}'.encode("utf-8")

    def boom(raw):
        raise ValueError("decrypt failed")

    monkeypatch.setattr(client.Session, "post", fake_post)
    monkeypatch.setattr(client, "decrypt_response", boom)
    try:
        result = client.Session(jwt_uuid="a" * 32).call("/api/test", {})
    finally:
        client.PACER.reset()

    assert result["http"] == 403
    assert result["body"]["msg"] == "请求已拒绝"
    assert result["body"]["_error_kind"] == "forbidden"
    assert result["body"]["_http_status"] == 403
    assert len(calls) == 2  # 403 冷却后只重试一次


def test_raise_if_blocked_covers_transport_and_5xx():
    from backend import dewu_bridge

    for status in (0, 302, 401, 403, 429, 500, 502):
        try:
            dewu_bridge._raise_if_blocked(
                {"_http_status": status, "code": 0, "msg": "x"}, "测试")
        except RuntimeError:
            continue
        raise AssertionError(f"HTTP {status} 应被当作错误抛出")

    # 普通业务响应（没有 HTTP 元数据）不能误报。
    dewu_bridge._raise_if_blocked({"code": 200, "data": []}, "测试")


def test_post_uses_cached_curl_and_fast_flags(monkeypatch):
    from dewu572 import client

    seen = {}

    class Result:
        returncode = 0
        stdout = b'{"code":200}\n__CPRICE_HTTP_CODE__200'
        stderr = b""

    def fake_run(cmd, **kwargs):
        seen["cmd"] = cmd
        seen["kwargs"] = kwargs
        return Result()

    monkeypatch.setattr("subprocess.run", fake_run)
    client.Session(jwt_uuid="a" * 32).post("/api/test", {}, sign=False, encrypt=False)
    cmd = seen["cmd"]
    assert cmd[0] == client._CURL_BIN
    assert "--connect-timeout" in cmd and "--tcp-nodelay" in cmd


def test_pacer_interval_override(monkeypatch):
    from dewu572 import client

    monkeypatch.setenv("CPRICE_MIN_REQUEST_INTERVAL", "1.2")
    client.PACER.reset()
    assert client.PACER.interval == 1.2
    client.PACER.set_interval(2.5)
    assert client.PACER.interval == 2.5
    client.PACER.reset()


def test_apply_pacing_uses_settings_gap(monkeypatch):
    from backend import db, dewu_bridge
    from dewu572 import client

    monkeypatch.setattr(db, "get_settings", lambda: {"request_gap_seconds": 4.0})
    try:
        assert dewu_bridge._apply_pacing() == 4.0
        assert client.PACER.interval == 2.0
    finally:
        client.PACER.reset()
