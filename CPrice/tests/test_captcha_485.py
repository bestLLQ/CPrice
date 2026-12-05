"""485 自动过码钩子 + DeepSeek 设置的回归测试（全部 mock，不出网）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for p in (str(ROOT), str(ROOT.parent / "code")):
    if p not in sys.path:
        sys.path.insert(0, p)


def _body_485(sid="sid-abc"):
    return json.dumps({"code": 485, "msg": "需要验证",
                       "data": {"sessionId": sid, "type": "3", "no": "1"}}).encode()


def _setup(monkeypatch, responses):
    from dewu572 import client

    monkeypatch.setenv("CPRICE_MIN_REQUEST_INTERVAL", "0")
    monkeypatch.setenv("CPRICE_403_COOLDOWN", "0")
    client.PACER.reset()

    def fake_post(self, path, body, **kwargs):
        return responses.pop(0)

    monkeypatch.setattr(client.Session, "post", fake_post)
    monkeypatch.setattr(client, "decrypt_response",
                        lambda raw: (json.loads(raw), "json"))
    return client


def test_call_485_solves_and_retries(monkeypatch):
    responses = [
        (200, _body_485()),
        (200, b'{"code":200,"data":{"ok":true}}'),
    ]
    client = _setup(monkeypatch, responses)
    seen = []

    def hook(session, body):
        seen.append(body["data"]["sessionId"])
        return True

    client.set_captcha_recovery(hook)
    try:
        result = client.Session(jwt_uuid="a" * 32).call("/api/test", {})
    finally:
        client.set_captcha_recovery(None)
        client.PACER.reset()
    assert seen == ["sid-abc"]
    assert result["http"] == 200
    assert result["body"]["code"] == 200
    assert not responses


def test_call_485_caps_at_three_attempts(monkeypatch):
    responses = [(200, _body_485()) for _ in range(6)]
    client = _setup(monkeypatch, responses)
    calls = []
    client.set_captcha_recovery(lambda session, body: calls.append(1) or True)
    try:
        result = client.Session(jwt_uuid="a" * 32).call("/api/test", {})
    finally:
        client.set_captcha_recovery(None)
        client.PACER.reset()
    # 初次请求 + 3 次过码重试 = 4 次业务请求；钩子恰好被调用 3 次。
    assert len(calls) == 3
    assert len(responses) == 2
    assert result["body"]["code"] == 485
    assert result["body"]["_error_kind"] == "captcha_required"


def test_call_485_hook_failure_stops(monkeypatch):
    responses = [(200, _body_485()), (200, b'{"code":200}')]
    client = _setup(monkeypatch, responses)
    client.set_captcha_recovery(lambda session, body: False)
    try:
        result = client.Session(jwt_uuid="a" * 32).call("/api/test", {})
    finally:
        client.set_captcha_recovery(None)
        client.PACER.reset()
    assert result["body"]["code"] == 485
    assert len(responses) == 1  # 失败后不再重试


def test_call_485_without_hook_returns_error(monkeypatch):
    responses = [(200, _body_485())]
    client = _setup(monkeypatch, responses)
    client.set_captcha_recovery(None)
    try:
        result = client.Session(jwt_uuid="a" * 32).call("/api/test", {})
    finally:
        client.PACER.reset()
    assert result["body"]["_error_kind"] == "captcha_required"


def test_deepseek_settings_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from backend import db

    saved = db.save_settings({"deepseek": {
        "enabled": True, "api_key": "sk-test", "model": "deepseek-flash",
        "base_url": "https://api.deepseek.com", "timeout": 30,
    }})
    assert saved["deepseek"]["enabled"] is True
    assert saved["deepseek"]["api_key"] == "sk-test"
    got = db.get_settings()
    assert got["deepseek"]["timeout"] == 30
    # 其它字段不受影响
    assert got["request_gap_seconds"] >= 0.5


def test_vlm_config_from_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from backend import captcha_guard

    assert captcha_guard.vlm_config_from_settings({"enabled": False}) is None
    assert captcha_guard.vlm_config_from_settings({"enabled": True, "api_key": ""}) is None
    cfg = captcha_guard.vlm_config_from_settings({
        "enabled": True, "api_key": "sk-x", "base_url": "https://api.deepseek.com",
        "model": "deepseek-flash", "timeout": 25,
    })
    assert cfg is not None and cfg.configured
    assert cfg.provider == "deepseek"
    assert cfg.endpoint == "https://api.deepseek.com/chat/completions"
    assert cfg.timeout == 25


def test_type3_vlm_parse():
    from captcha.vlm import _parse_type3
    from captcha.errors import VlmError

    words, order, conf, _ = _parse_type3(
        '```json\n{"words": ["苹果", "汽车"], "order": [4, 1], "confidence": 0.9}\n```')
    assert words == ["苹果", "汽车"]
    assert order == [4, 1]
    assert conf == 0.9
    for bad in ('{"words":["a"],"order":[0,1]}',
                '{"words":["a"],"order":[6]}',
                '{"words":["a","b"],"order":[2,2]}',
                'not json'):
        try:
            _parse_type3(bad)
        except VlmError:
            pass
        else:
            raise AssertionError(f"should reject: {bad}")


def test_test_deepseek_mock(tmp_path, monkeypatch):
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from backend import captcha_guard
    import captcha.vlm as vlm

    seen = {}

    def fake_post(url, payload, headers, timeout):
        seen["url"] = url
        seen["auth"] = headers.get("Authorization")
        return {"model": payload["model"], "choices": [{"message": {"content": "ok"}}]}

    monkeypatch.setattr(vlm, "_post_json", fake_post)
    out = captcha_guard.test_deepseek({
        "enabled": True, "api_key": "sk-y", "model": "deepseek-flash",
        "base_url": "https://api.deepseek.com", "timeout": 10,
    })
    assert out["ok"] is True
    assert seen["url"] == "https://api.deepseek.com/chat/completions"
    assert seen["auth"] == "Bearer sk-y"
    assert captcha_guard.test_deepseek({"enabled": False})["ok"] is False
