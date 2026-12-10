"""社区浏览预热回归测试：只做浏览、不轮换身份、不阻塞启动。"""
from __future__ import annotations

import json
from typing import Any

from backend import community_warmup as warm


class FakeSession:
    def __init__(self) -> None:
        self.headers = {
            "duloginToken": "token", "skc": "123456789012345678901234567890123456",
            "User-Agent": "duapp/5.72.0(android;14)",
        }
        self.jwt_uuid = "u" * 32
        self.proxy = ""


def test_should_run_respects_six_hour_window(monkeypatch, tmp_path):
    monkeypatch.setattr(warm, "_state_file", lambda: tmp_path / "warm.json")
    assert warm.should_run(None) is True
    assert warm.should_run(0) is True
    assert warm.should_run(int(__import__("time").time()) - 100) is False
    assert warm.should_run(int(__import__("time").time()) - 7 * 3600) is True


def test_run_steps_uses_three_visible_requests_without_rotation(monkeypatch):
    calls: list[tuple[str, str, dict[str, Any], bool]] = []

    def fake_http(session, method, path, fields, form=False):
        calls.append((method, path, dict(fields), form))
        if path == warm.SEARCH_USERS_PATH:
            return 200, {"data": {"list": [{"userInfo": {"userId": 42}}]}}
        return 200, {"_warmup_decoded": "scheme0"}

    monkeypatch.setattr(warm, "_http", fake_http)
    assert warm._run_steps(FakeSession()) is True
    assert [item[0] for item in calls] == ["POST", "GET", "GET"]
    assert [item[1] for item in calls] == [
        warm.SEARCH_USERS_PATH,
        warm.PROFILE_VISIT_PATH,
        warm.USER_CONTENTS_PATH,
    ]
    assert calls[0][3] is True
    assert calls[1][2]["userId"] == "42"


def test_warmup_once_records_failure(monkeypatch, tmp_path):
    monkeypatch.setattr(warm, "_state_file", lambda: tmp_path / "warm.json")
    monkeypatch.setattr(warm, "_run_steps", lambda session: False)
    state = warm.warmup_once(FakeSession())
    assert state["ok"] is False
    assert json.dumps(state, ensure_ascii=False)
