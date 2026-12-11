"""Unit tests for CPrice backend core."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def test_custom_product_filter():
    from backend.db import DEFAULT_CUSTOM_KEYWORDS
    from backend.dewu_bridge import is_custom_product

    is_c, reason = is_custom_product({"title": "Nike Air Force 1 私人订制手绘涂鸦"}, DEFAULT_CUSTOM_KEYWORDS)
    assert is_c is True
    assert "定制" in reason or "订制" in reason or "手绘" in reason

    is_c2, _ = is_custom_product({"title": "Nike Air Force 1 07 纯白板鞋", "isCustom": True}, DEFAULT_CUSTOM_KEYWORDS)
    assert is_c2 is True

    is_c3, _ = is_custom_product({"title": "Nike Air Force 1 07 纯白板鞋"}, DEFAULT_CUSTOM_KEYWORDS)
    assert is_c3 is False


def test_extract_categories():
    from backend.dewu_bridge import extract_categories

    screen_resp = {
        "data": {
            "screenViews": [
                {
                    "key": "frontCategoryId",
                    "title": "商品分类",
                    "entries": [
                        {"name": "饰品", "value": "A04", "count": 703},
                        {"name": "包袋", "value": "A05", "count": 680},
                        {"name": "鞋类", "value": "A01", "count": 592},
                    ],
                }
            ]
        }
    }
    cats = extract_categories(screen_resp)
    names = [c["name"] for c in cats]
    assert names == ["全部分类", "饰品", "包袋", "鞋类"]
    assert cats[1]["id"] == "A04"
    assert cats[1]["count"] == 703


def test_api_brands_parse_and_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from fastapi.testclient import TestClient
    from backend.app import app

    client = TestClient(app)
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["ok"] is True

    r2 = client.post("/api/brands/parse", data={"text": "Nike, Adidas\nnike\nNew Balance"})
    assert r2.status_code == 200
    assert r2.json()["brands"] == ["Nike", "Adidas", "New Balance"]

    r3 = client.post("/api/settings", json={"request_gap_seconds": 4.5, "max_pages_per_query": 3})
    assert r3.status_code == 200
    assert r3.json()["settings"]["request_gap_seconds"] == 4.5


def test_sms_send_api_returns_json_and_logs_when_backend_raises(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from fastapi.testclient import TestClient
    from backend import dewu_bridge
    from backend.app import app

    def fail(_phone):
        raise RuntimeError("native backend failed")

    monkeypatch.setattr(dewu_bridge, "send_sms_code", fail)
    client = TestClient(app)
    with caplog.at_level("ERROR", logger="backend.app"):
        response = client.post("/api/auth/sms/send", json={"phone": "13800138000"})

    assert response.status_code == 500
    assert response.json() == {"ok": False, "msg": "native backend failed"}
    assert "SMS verification-code request failed" in caplog.text


def test_auth_bridge_accepts_login572_http_tuple(monkeypatch, tmp_path):
    """login572 returns (status, body, headers); auth bridge must unwrap it."""
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from backend import dewu_bridge

    class FakeLogin:
        @staticmethod
        def send_captcha(_state, _phone):
            return 200, {"code": "200", "msg": "发送成功"}, {"x-test": "1"}

        @staticmethod
        def union_login(_state, _phone, _code):
            return 200, {
                "code": "200",
                "data": {"loginToken": "lt", "token": "xt"},
            }, {}

        @staticmethod
        def union_login_pwd(_state, _phone, _password):
            return 200, {
                "code": "200",
                "data": {"loginToken": "lt", "token": "xt"},
            }, {}

        @staticmethod
        def extract_sid(_obj):
            return ""

    monkeypatch.setitem(sys.modules, "login572", FakeLogin)
    monkeypatch.setattr(dewu_bridge, "_load_or_init_identity", lambda: ({}, {}))
    monkeypatch.setattr(dewu_bridge, "_save_login_result", lambda state, _resp, _phone: state)
    monkeypatch.setattr(dewu_bridge, "auth_status", lambda: {"logged_in": True})

    sent = dewu_bridge.send_sms_code("13800138000")
    assert sent["ok"] is True
    assert sent["raw"]["code"] == "200"

    sms = dewu_bridge.login_sms("13800138000", "1234")
    assert sms["ok"] is True
    assert sms["status"]["logged_in"] is True

    pwd = dewu_bridge.login_password("13800138000", "secret")
    assert pwd["ok"] is True
    assert pwd["status"]["logged_in"] is True


def _fake_login_module(monkeypatch, *, sms_result, pwd_result=None):
    import json

    class FakeLogin:
        VERSION = "5.72.0"

        @staticmethod
        def save_state(path, state):
            Path(path).write_text(json.dumps(state), encoding="utf-8")

        @staticmethod
        def jwt_payload(_token):
            return {"userId": 9001, "userName": "tester", "exp": 1999999999}

        @staticmethod
        def union_login(_state, _phone, _code):
            return sms_result

        @staticmethod
        def union_login_pwd(_state, _phone, _password):
            return pwd_result if pwd_result is not None else sms_result

        @staticmethod
        def extract_sid(_obj):
            return ""

    monkeypatch.setitem(sys.modules, "login572", FakeLogin)
    return FakeLogin


def _jwt_token(payload):
    import base64
    import json

    def enc(value):
        raw = json.dumps(value, separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    return enc({"alg": "none", "typ": "JWT"}) + "." + enc(payload) + "."


def _base_auth_state():
    return {
        "uuid": "a" * 32,
        "oaid": "b" * 16,
        "sk": "s" * 92,
        "skc": "c" * 42,
        "adi": "Z" * 43 + "=",
        "ltk_suffix": "abc123",
        "shumeiid": "20260101000000" + "d" * 48,
    }


def test_sms_login_uses_header_jwt_and_cookie_login_token(monkeypatch, tmp_path):
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from backend import dewu_bridge

    body = {
        "code": 200,
        "msg": "登录成功",
        "data": {"userId": 123, "userName": "alice"},
    }
    headers = {
        "X-Auth-Token": "eyJhbGciOiJub25lIn0.eyJ1c2VySWQiOjEyMywidXNlck5hbWUiOiJhbGljZSIsImV4cCI6MTk5OTk5OTk5OX0.",
        "Set-Cookie": "duToken=header-login-token; Path=/; HttpOnly",
    }
    _fake_login_module(monkeypatch, sms_result=(200, body, headers))
    monkeypatch.setattr(dewu_bridge, "_load_or_init_identity", lambda: (_base_auth_state(), {}))

    result = dewu_bridge.login_sms("13800138000", "1234")

    assert result["ok"] is True
    assert result["status"]["logged_in"] is True
    saved = __import__("json").loads((tmp_path / "session.json").read_text(encoding="utf-8"))
    assert saved["login_token"] == "header-login-token"
    assert saved["x_auth_token"].startswith("Bearer ")
    assert saved["uuid"] == "a" * 32
    assert saved["oaid"] == "b" * 16
    assert saved["sk"] == "s" * 92
    assert saved["skc"] == "c" * 42
    assert saved["adi_pool"] == ["Z" * 43 + "="]
    assert saved["ltk_suffix"] == "abc123"
    assert saved["shumeiid"].startswith("20260101000000")
    assert saved["user_id"] == 123
    assert saved["user_name"] == "alice"
    assert saved["jwt_exp"] == 1999999999
    assert saved["saved_at"] > 0
    assert saved["login_version"] == "5.72.0"


def test_password_login_accepts_nested_login_info(monkeypatch, tmp_path):
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from backend import dewu_bridge

    result_tuple = (
        200,
        {
            "code": "200",
            "data": {
                "loginInfo": {
                    "loginToken": "nested-login-token",
                    "token": _jwt_token({
                        "uuid": "a" * 32,
                        "userId": 456,
                        "userName": "bob",
                        "exp": 1999999999,
                    }),
                    "userId": 456,
                    "userName": "bob",
                }
            },
        },
        {},
    )
    _fake_login_module(monkeypatch, sms_result=result_tuple)
    monkeypatch.setattr(dewu_bridge, "_load_or_init_identity", lambda: (_base_auth_state(), {}))

    result = dewu_bridge.login_password("13800138000", "secret")

    assert result["ok"] is True
    assert result["status"]["logged_in"] is True
    saved = __import__("json").loads((tmp_path / "session.json").read_text(encoding="utf-8"))
    assert saved["login_token"] == "nested-login-token"
    assert saved["x_auth_token"].startswith("Bearer eyJ")
    assert saved["user_id"] == 456
    assert saved["user_name"] == "bob"


def test_login_accepts_response_without_business_code_when_tokens_exist(monkeypatch, tmp_path):
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from backend import dewu_bridge

    token = _jwt_token({"uuid": "a" * 32, "exp": 1999999999})
    result_tuple = (200, {"data": {"loginToken": "lt"}}, {"X-Auth-Token": token})
    _fake_login_module(monkeypatch, sms_result=result_tuple)
    monkeypatch.setattr(dewu_bridge, "_load_or_init_identity", lambda: (_base_auth_state(), {}))

    result = dewu_bridge.login_sms("13800138000", "1234")

    assert result["ok"] is True
    assert result["status"]["logged_in"] is True


def test_saved_session_is_readable_by_dewu_session(monkeypatch, tmp_path):
    import json

    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from backend import dewu_bridge

    token = _jwt_token({"uuid": "a" * 32, "userId": 789, "exp": 1999999999})
    _fake_login_module(
        monkeypatch,
        sms_result=(200, {"code": 200, "data": {}}, {"X-Auth-Token": token, "Set-Cookie": "duToken=lt; Path=/"}),
    )
    monkeypatch.setattr(dewu_bridge, "_load_or_init_identity", lambda: (_base_auth_state(), {}))
    assert dewu_bridge.login_sms("13800138000", "1234")["ok"] is True

    from backend import identity, dewu_bridge as _bridge
    profile = identity.new_profile()
    profile["sk"] = "s" * 92
    profile["sk_source"] = "mint"
    profile["sk_issued_at"] = 1
    profile_path = tmp_path / "device_profile.json"
    profile_path.write_text(json.dumps(profile), encoding="utf-8")

    code_dir = Path(__file__).resolve().parent.parent.parent / "code"
    if str(code_dir) not in sys.path:
        sys.path.insert(0, str(code_dir))
    from dewu572.client import Session

    session = Session.from_device(str(tmp_path / "session.json"), str(profile_path))
    assert session.headers["duloginToken"] == "lt"
    assert session.headers["X-Auth-Token"].startswith("Bearer ")
    assert session.headers["SK"] == "s" * 92
    assert session.jwt_uuid == "a" * 32


def test_expired_jwt_is_not_reported_as_logged_in(monkeypatch, tmp_path):
    import json

    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from backend import dewu_bridge

    state = {
        **_base_auth_state(),
        "login_token": "lt",
        "x_auth_token": "Bearer expired",
        "jwt_exp": 1,
    }
    (tmp_path / "session.json").write_text(json.dumps(state), encoding="utf-8")

    status = dewu_bridge.auth_status()
    assert status["logged_in"] is False
    assert status["session_expired"] is True


def test_non_200_login_never_persists_credentials(monkeypatch, tmp_path):
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from backend import dewu_bridge

    result_tuple = (
        401,
        {"code": 200, "data": {"loginToken": "lt", "token": "xt"}},
        {"X-Auth-Token": "header-jwt"},
    )
    _fake_login_module(monkeypatch, sms_result=result_tuple)
    monkeypatch.setattr(dewu_bridge, "_load_or_init_identity", lambda: (_base_auth_state(), {}))

    result = dewu_bridge.login_sms("13800138000", "1234")

    assert result["ok"] is False
    assert result["status"]["logged_in"] is False
    assert not (tmp_path / "session.json").exists()


def test_non_200_sms_send_is_not_reported_as_success(monkeypatch, tmp_path):
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from backend import dewu_bridge

    class FakeLogin:
        @staticmethod
        def send_captcha(_state, _phone):
            return 429, {"code": 200, "msg": "业务体伪装成功"}, {}

    monkeypatch.setitem(sys.modules, "login572", FakeLogin)
    monkeypatch.setattr(dewu_bridge, "_load_or_init_identity", lambda: ({}, {}))

    result = dewu_bridge.send_sms_code("13800138000")

    assert result["ok"] is False


def test_duplicate_set_cookie_headers_keep_dutoken():
    code_dir = Path(__file__).resolve().parent.parent.parent / "code"
    if str(code_dir) not in sys.path:
        sys.path.insert(0, str(code_dir))
    from login572 import _response_headers

    headers = _response_headers([
        ("Set-Cookie", "first=1; Path=/"),
        ("set-cookie", "duToken=cookie-token; Path=/; HttpOnly"),
        ("Set-Cookie", "last=3; Path=/"),
    ])

    assert headers["Set-Cookie"] == [
        "first=1; Path=/",
        "duToken=cookie-token; Path=/; HttpOnly",
        "last=3; Path=/",
    ]

    from login572 import cookie_value

    assert cookie_value(headers, "duToken") == "cookie-token"


def test_login572_load_state_recovers_from_corrupt_json(tmp_path):
    code_dir = Path(__file__).resolve().parent.parent.parent / "code"
    if str(code_dir) not in sys.path:
        sys.path.insert(0, str(code_dir))
    from login572 import load_state

    path = tmp_path / "session.json"
    path.write_text("{not-json", encoding="utf-8")
    assert load_state(str(path)) == {}

    path.write_text("[]", encoding="utf-8")
    assert load_state(str(path)) == {}


def test_auth_status_derives_expiry_when_saved_exp_missing(monkeypatch, tmp_path):
    import json

    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from backend import dewu_bridge

    state = {
        **_base_auth_state(),
        "login_token": "lt",
        "x_auth_token": "Bearer " + _jwt_token({"uuid": "a" * 32, "exp": 1}),
    }
    (tmp_path / "session.json").write_text(json.dumps(state), encoding="utf-8")

    status = dewu_bridge.auth_status()
    assert status["logged_in"] is False
    assert status["session_expired"] is True


def test_sms_login_api_accepts_login572_tuple(monkeypatch, tmp_path):
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from fastapi.testclient import TestClient
    from backend import dewu_bridge
    from backend.app import app

    token = _jwt_token({"uuid": "a" * 32, "userId": 123, "exp": 1999999999})
    _fake_login_module(
        monkeypatch,
        sms_result=(200, {"code": 200, "data": {}}, {
            "X-Auth-Token": token,
            "Set-Cookie": "duToken=api-login-token; Path=/",
        }),
    )
    monkeypatch.setattr(dewu_bridge, "_load_or_init_identity", lambda: (_base_auth_state(), {}))

    response = TestClient(app).post(
        "/api/auth/login/sms",
        json={"phone": "13800138000", "code": "1234"},
    )

    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert response.json()["status"]["logged_in"] is True


def test_http_485_status_retries_and_unwraps_tuple(monkeypatch):
    from backend import dewu_bridge

    class FakeLogin:
        @staticmethod
        def extract_sid(_obj):
            return "sid-1"

        @staticmethod
        def solve_485(_sid, _state, _prof, **_kw):
            return {"ok": True}

    monkeypatch.setitem(sys.modules, "login572", FakeLogin)
    result = dewu_bridge._handle_485_and_retry(
        (485, {"data": {"sessionId": "sid-1"}}, {}),
        {},
        {},
        lambda: (200, {"code": 200}, {"X-Auth-Token": "jwt"}),
    )

    assert result["code"] == 200
    assert dewu_bridge._response_status(result) == 200
    assert dewu_bridge._extract_login_credentials(result)[0] == "jwt"


def test_login_485_solver_normalizes_tuple_result(monkeypatch):
    """485 过码返回值必须是 dict；tuple 包装不能让登录链路再炸 .get()。"""
    from backend import captcha_guard

    class FakeLogin:
        @staticmethod
        def solve_485(_sid, _state, _prof, **_kw):
            return (200, {"ok": True, "type": 2, "verify": {"code": 1}}, {})

    monkeypatch.setitem(sys.modules, "login572", FakeLogin)
    result = captcha_guard.solve_login_485("sid-1", {}, {})
    assert result["ok"] is True
    assert result["type"] == 2


def test_485_retry_accepts_tuple_solver_result(monkeypatch):
    from backend import captcha_guard, dewu_bridge

    class FakeLogin:
        @staticmethod
        def extract_sid(_obj):
            return "sid-1"

    monkeypatch.setitem(sys.modules, "login572", FakeLogin)
    monkeypatch.setattr(
        captcha_guard,
        "solve_login_485",
        lambda *_args, **_kw: {"ok": True, "type": 2},
    )
    result = dewu_bridge._handle_485_and_retry(
        (485, {"data": {"sessionId": "sid-1"}}, {}),
        {},
        {},
        lambda: (200, {"code": "200"}, {}),
    )
    assert result["code"] == "200"


def test_corrupt_session_shapes_do_not_crash_auth_paths(monkeypatch, tmp_path):
    import json

    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from backend import dewu_bridge

    session_path = tmp_path / "session.json"
    session_path.write_text(json.dumps([]), encoding="utf-8")
    assert dewu_bridge.auth_status()["logged_in"] is False

    dewu_bridge.logout()
    assert json.loads(session_path.read_text(encoding="utf-8")) == {}


def test_485_retry_keeps_response_headers(monkeypatch):
    from backend import dewu_bridge

    class FakeLogin:
        @staticmethod
        def extract_sid(_obj):
            return "sid-1"

        @staticmethod
        def solve_485(_sid, _state, _prof, **_kw):
            return {"ok": True}

    monkeypatch.setitem(sys.modules, "login572", FakeLogin)
    result = dewu_bridge._handle_485_and_retry(
        (200, {"code": "485", "data": {"sessionId": "sid-1"}}, {}),
        {},
        {},
        lambda: (
            200,
            {"code": "200", "data": {}},
            {
                "X-Auth-Token": "jwt-after-retry",
                "Set-Cookie": "duToken=login-after-retry; Path=/",
            },
        ),
    )
    x_tok, login_tok, _data = dewu_bridge._extract_login_credentials(result)
    assert x_tok == "jwt-after-retry"
    assert login_tok == "login-after-retry"
    assert result.http_status == 200
    assert result.headers["X-Auth-Token"] == "jwt-after-retry"


def test_403_retry_unwraps_http_tuple(monkeypatch):
    """login572 的 403 tuple 必须先归一化，再触发 SK 重铸与重试。"""
    from backend import dewu_bridge, identity

    monkeypatch.setattr(identity, "refresh_sk", lambda _reason="": "N" * 92)

    class FakeLogin:
        @staticmethod
        def save_state(_path, _state):
            return None

    monkeypatch.setitem(sys.modules, "login572", FakeLogin)
    state = {"sk": "O" * 92}
    prof = {"sk": "O" * 92}
    result = dewu_bridge._handle_403_and_retry(
        (403, {"code": 403, "msg": "请求已拒绝"}, {}),
        state,
        prof,
        lambda: (200, {"code": "200", "msg": "成功"}, {}),
    )

    assert result["code"] == "200"
    assert result.http_status == 200
    assert state["sk"] == "N" * 92
    assert prof["sk"] == "N" * 92


def test_485_retry_unwraps_http_tuple(monkeypatch):
    from backend import dewu_bridge

    class FakeLogin:
        @staticmethod
        def extract_sid(_obj):
            return "sid-1"

        @staticmethod
        def solve_485(_sid, _state, _prof, **_kw):
            return {"ok": True}

    monkeypatch.setitem(sys.modules, "login572", FakeLogin)
    result = dewu_bridge._handle_485_and_retry(
        (200, {"code": "485", "data": {"sessionId": "sid-1"}}, {}),
        {},
        {},
        lambda: (200, {"code": "200", "msg": "重发成功"}, {}),
    )
    assert result["code"] == "200"
    assert result["msg"] == "重发成功"
    assert result.http_status == 200


def test_sourcing_parsers():
    from backend.sourcing import (
        detect_overseas_region,
        parse_bargain_estimate,
        parse_sold_size,
        parse_stock_limit,
        parse_time_ago_hours,
    )

    assert detect_overseas_region("全球购·欧洲直邮") == "欧洲"
    assert detect_overseas_region("全球购 韩国", 1) == "韩国"
    assert detect_overseas_region("保税直发") == "保税直发"
    assert detect_overseas_region("闪电直发", 2) == ""

    assert parse_time_ago_hours("18小时前") == 18.0
    assert parse_time_ago_hours("254天前") == 254.0 * 24.0
    assert parse_stock_limit("当前规格仅剩2件库存", 5, 5, 5) == 2
    assert parse_stock_limit("仅支持1件", 1, 1, 5) == 1

    # last-sold-list propertiesValues = colour + size, not size alone.
    assert parse_sold_size("白棕色 42.5") == "42.5"
    assert parse_sold_size("白棕色 42.5 码") == "42.5 码"
    assert parse_sold_size("黑色 XL") == "XL"
    assert parse_sold_size("白色 均码") == "均码"
    assert parse_sold_size("42 1/3") == "42 1/3"
    assert parse_sold_size("US 9.5") == "US 9.5"
    assert parse_sold_size("尺码:42.5 颜色:白棕色") == "42.5"

    est = parse_bargain_estimate({
        "suggestPriceGuideInfoDTO": {
            "suggestPrice": 306900,
            "specialPriceDescribes": [
                {"guideType": 2, "specialPriceDescribe": "推荐出价¥3069，24小时内匹配成功"},
            ],
        },
        "maxBuyerPrice": 285500,
    })
    assert est["suggest_price"] == 3069.0
    assert est["is_24h_match"] is True
    assert est["match_hours"] == 24

    # is_24h_match 严格判定：只有明确「24小时内匹配成功」才算；
    # 「预计24小时/预计1天」等预估文案不算（match_hours 仍解析用于展示）。
    cases = [
        ("支付保证金后预计24小时匹配成功", 24, False),
        ("推荐出价¥3069，24小时匹配成功", 24, False),
        ("预计1天匹配成功", 24, False),
        ("预计5天匹配成功", 120, False),
        ("预计22天匹配成功", 528, False),
        ("推荐出价¥3069，24小时内匹配成功", 24, True),
    ]
    for text, expected_hours, expected_24h in cases:
        item = parse_bargain_estimate({
            "suggestPriceGuideInfoDTO": {
                "suggestPrice": 306900,
                "specialPriceDescribes": [
                    {"guideType": 2, "specialPriceDescribe": text},
                ],
            },
        })
        assert item["match_hours"] == expected_hours, text
        assert item["is_24h_match"] is expected_24h, text


def test_last_sold_list_cursor_must_be_empty_string():
    """Regression: lastId=0 makes Dewu return an empty sold/trend payload."""
    import sys
    from pathlib import Path

    code_dir = Path(__file__).resolve().parent.parent.parent / "code"
    if str(code_dir) not in sys.path:
        sys.path.insert(0, str(code_dir))
    from dewu572 import api

    captured = {}

    class FakeSession:
        def base_body(self):
            return {"loginToken": "t", "platform": "android", "v": "5.72.0"}

        def call(self, path, body):
            captured["path"] = path
            captured["body"] = body
            return {"body": {"code": 200, "data": {"list": []}}}

    s = FakeSession()
    api.last_sold_list(s, 1547881, limit=100)
    assert captured["body"]["lastId"] == ""
    assert captured["body"]["spuId"] == 1547881
    assert captured["body"]["historyDay"] == 180

    api.last_sold_list(s, 1547881, limit=100, last_id="abc")
    assert captured["body"]["lastId"] == "abc"

    api.last_sold_list(s, 1547881, limit=100, last_id=0)
    assert captured["body"]["lastId"] == ""


def test_summarize_sold_history_uses_price_trend():
    from backend.sourcing import summarize_sold_history

    sold = {
        "list": [
            {"price": 100000, "formatTime": "1小时前"},
            {"price": 120000, "formatTime": "2小时前"},
            {"price": 90000, "formatTime": "3小时前"},
        ],
        "priceTrendPointList": [
            {"avgPrice": 1000000},
            {"avgPrice": 900000},
            {"avgPrice": 800000},
        ],
    }
    h = summarize_sold_history(sold)
    assert h["sold_count"] == 3
    assert h["sold_100_hours"] == 3.0
    assert h["hist_max"] == 10000.0
    assert h["hist_min"] == 8000.0
    assert h["hist_avg"] == 9000.0
    assert h["low_30d"] == 8000.0
    assert h["low_180d"] == 8000.0


def test_apply_history_to_row_refreshes_signals():
    from backend.sourcing import apply_history_to_row

    row = {
        "mode": "overseas",
        "overseas_price": 100.0,
        "signals": ["海外少库存(2件)", "近30天最低"],
    }
    apply_history_to_row(row, {
        "sold_count": 100, "sold_100_text": "5小时前", "sold_100_hours": 5.0,
        "hist_max": 200.0, "hist_min": 90.0, "hist_avg": 150.0,
        "low_30d": 100.0, "low_180d": 95.0,
    })
    assert row["sold_count"] == 100
    assert row["sold_100_hours"] == 5.0
    assert row["hist_max"] == 200.0
    assert row["is_30d_low"] is True
    assert row["is_180d_low"] is False
    assert "近30天最低" in row["signals"] and "海外少库存(2件)" in row["signals"]


def test_first_run_device_identity_is_generated_once(tmp_path, monkeypatch):
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from backend import identity

    monkeypatch.setattr(identity, "mint_sk", lambda prof=None: "9" * 92)
    p1 = identity.ensure_profile()
    assert len(p1["uuid"]) == 16
    assert len(p1["oaid"]) == 64
    assert len(p1["shumeiid_fingerprint"]) == 48
    assert p1["shumeiid"] == p1["shumeiid_ts"] + p1["shumeiid_fingerprint"]
    assert p1["sk"] == "9" * 92
    assert p1["sk_source"] == "mint"
    assert p1["identity_version"] == identity.IDENTITY_VERSION
    assert identity.profile_problems(p1) == []

    spec = {d["device_trait"]: d for d in identity.catalog_devices()}[p1["device_trait"]]
    for key in identity.SPEC_FIELDS:
        assert p1[key] == spec[key]

    p2 = identity.ensure_profile()
    assert p2 == p1  # stable across normal restarts

    p3 = identity.ensure_profile(force=True)
    assert p3["uuid"] != p1["uuid"]
    assert p3["oaid"] != p1["oaid"]
    assert p3["shumeiid"] != p1["shumeiid"]
    assert p3["sk"] == "9" * 92


def test_legacy_profile_keeps_identity_and_login_binding(tmp_path, monkeypatch):
    """升级不轮换设备：旧 uuid/oaid/shumeiid/SK 保留，登录态不失效。"""
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from backend import identity
    from backend.paths import profile_file

    old_uuid = "0123456789abcdef"
    old_oaid = "A" * 64
    old_fp = "B" * 48
    profile_file().write_text(json.dumps({
        "uuid": old_uuid,
        "oaid": old_oaid,
        "shumeiid_fingerprint": old_fp,
        "shumeiid_ts": "20240101000000",
        "shumeiid": "20240101000000" + old_fp,
        "sk": "8" * 92,
        "sk_source": "existing",
        "device_trait": "KB2000",
        "device_brand": "OnePlus",
        "android_version": "14",
        "build_id": "UKQ1.230924.001",
        "identity_version": 1,
    }), encoding="utf-8")
    monkeypatch.setattr(identity, "mint_sk", lambda prof=None: "6" * 92)

    prof = identity.ensure_profile()
    assert prof["uuid"] == old_uuid
    assert prof["oaid"] == old_oaid
    assert prof["shumeiid_fingerprint"] == old_fp
    assert prof["shumeiid"] == "20240101000000" + old_fp
    assert prof["sk"] == "8" * 92
    assert prof["sk_source"] == "existing"
    assert prof["identity_version"] == 2
    assert identity.profile_problems(prof) == []


def test_auth_status_exposes_masked_device_and_reset_rotates(tmp_path, monkeypatch):
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from backend import dewu_bridge, identity
    from backend.paths import session_file

    monkeypatch.setattr(identity, "mint_sk", lambda prof=None: "7" * 92)
    prof = identity.ensure_profile()
    status = dewu_bridge.auth_status()
    assert status["device_ready"] is True
    assert status["device_model"] == prof["device_trait"]
    assert "sk" not in status  # never expose the full token

    session_file().write_text(
        '{"phone":"13800138000","login_token":"t","x_auth_token":"Bearer x",'
        '"uuid":"' + prof["uuid"] + '"}',
        encoding="utf-8",
    )
    assert dewu_bridge.auth_status()["logged_in"] is True

    res = dewu_bridge.reset_device()
    assert res["ok"] is True
    assert res["device_sk_source"] == "mint"
    assert res["logged_in"] is False
    assert res["phone"] == "138****8000"
    assert res["uuid_prefix"] != prof["uuid"][:8]
    state = session_file().read_text(encoding="utf-8")
    assert "login_token" not in state and "x_auth_token" not in state


def test_sold_history_detail_keeps_color_specs_and_skus_independent():
    from backend.sourcing import _build_sold_history_detail

    detail = _build_sold_history_detail(12345, {
        "list": [
            {"price": 100000, "propertiesValues": "蓝色 XL", "skuId": 101, "formatTime": "1小时前"},
            {"price": 110000, "propertiesValues": "黑色 XL", "skuId": 102, "formatTime": "2小时前"},
            {"price": 120000, "propertiesValues": "蓝色  XL", "skuId": 101, "formatTime": "3小时前"},
            # Same text label but distinct skuId must still stay separated.
            {"price": 130000, "propertiesValues": "经典黑 42", "skuId": 201, "formatTime": "4小时前"},
            {"price": 140000, "propertiesValues": "经典黑 42", "skuId": 202, "formatTime": "5小时前"},
        ],
    })
    recs = detail["records"]
    assert recs[0]["spec_label"] == "蓝色 XL"
    assert recs[1]["spec_label"] == "黑色 XL"
    assert recs[0]["spec_key"] != recs[1]["spec_key"]
    assert recs[0]["spec_key"] == recs[2]["spec_key"]
    assert recs[3]["spec_key"] != recs[4]["spec_key"]
    assert "SKU 201" in recs[3]["spec_label"]
    assert "SKU 202" in recs[4]["spec_label"]


def test_diagnostics_logs_endpoint_returns_tail_and_prf(tmp_path, monkeypatch):
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    log_dir = tmp_path / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / "cprice.log").write_text("line1\nline2\nline3\n", encoding="utf-8")
    (log_dir / "crash.log").write_text("crash-a\n", encoding="utf-8")

    from fastapi.testclient import TestClient
    from backend.app import app

    client = TestClient(app)
    resp = client.get("/api/diagnostics/logs?lines=20")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["lines"] == ["line1", "line2", "line3"]
    assert body["crash_lines"] == ["crash-a"]
    assert "backend" in body["prf"]


def test_analyze_spu_sourcing_caches_bargain_list_and_history(monkeypatch):
    from backend import dewu_bridge, sourcing
    from dewu572 import api

    sourcing._history_cache.clear()
    calls = {"query_sku_price_list": 0, "last_sold_list": 0}

    monkeypatch.setattr(dewu_bridge, "get_session", lambda: object())
    monkeypatch.setattr(dewu_bridge, "_extract_channels", lambda sess, spu_id, gap: {
        "article_number": "ART-1",
        "sku_table": [
            {"sku_id": 11, "size": "蓝色 XL", "normal_price": 500.0, "normal_income": 460.0},
            {"sku_id": 12, "size": "黑色 XL", "normal_price": 520.0, "normal_income": 480.0},
        ],
    })
    monkeypatch.setattr(api, "detail_v5", lambda sess, spu_id: {"body": {"code": 200, "data": {"detail": {"articleNumber": "ART-1"}}}})
    monkeypatch.setattr(api, "sku_selector", lambda sess, spu_id, scene="BUY": {
        "body": {"code": 200, "data": {"skuList": [
            {"skuId": 11, "skuProp": "蓝色 XL"},
            {"skuId": 12, "skuProp": "黑色 XL"},
        ]}}
    })

    def fake_last_sold(sess, spu_id, limit=100, history_day=180, sku_id=0, **kw):
        calls["last_sold_list"] += 1
        calls.setdefault("sku_ids", []).append(sku_id)
        spec = {11: "蓝色 XL", 12: "黑色 XL"}.get(sku_id, "蓝色 XL")
        return {"body": {"code": 200, "data": {"list": [
            {"price": 50000, "propertiesValues": spec, "skuId": sku_id or 11, "formatTime": "1小时前"},
        ]}}}

    def fake_buy_layer(sess, sid, spu_id, num=5):
        return {"body": {"code": 200, "data": {"tradeChannelInfoList": []}}}

    def fake_query_price(sess, spu_id, sid):
        calls["query_sku_price_list"] += 1
        return {"body": {"code": 200, "data": {"skuPriceList": [
            {"skuId": 11, "suggestPriceGuideInfoDTO": {"suggestPrice": 40000}},
            {"skuId": 12, "suggestPriceGuideInfoDTO": {"suggestPrice": 41000}},
        ]}}}

    monkeypatch.setattr(api, "last_sold_list", fake_last_sold)
    monkeypatch.setattr(api, "buy_layer_multi", fake_buy_layer)
    monkeypatch.setattr(api, "query_sku_price_list", fake_query_price)

    rows = sourcing.analyze_spu_sourcing(999, {"title": "Test"}, max_skus=2)
    assert len(rows) == 2
    assert rows[0]["bargain_suggest"] == 400.0
    assert rows[1]["bargain_suggest"] == 410.0
    # Second SKU reused the cached skuPriceList from the first call.
    assert calls["query_sku_price_list"] == 1
    # 近100件按每个 SKU 各查一次（弹窗与行内统计同源）。
    assert calls["sku_ids"] == [11, 12]
    # Clicking "查看近100件" hits _history_cache without calling last_sold_list again.
    detail = sourcing.fetch_sold_history_detail(999, limit=100, history_day=180, sku_id=11)
    assert len(detail["records"]) == 1
    assert detail["sku_id"] == 11
    detail2 = sourcing.fetch_sold_history_detail(999, limit=100, history_day=180, sku_id=12)
    assert detail2["records"][0]["spec"] == "黑色 XL"
    assert calls["last_sold_list"] == 2


def test_sold_history_detail_queries_selected_sku(monkeypatch):
    """弹窗按选中行 SKU 查近100件：透传 skuId、缓存按 (spu,sku) 隔离。"""
    from backend import dewu_bridge, sourcing
    from dewu572 import api

    sourcing._history_cache.clear()
    captured = {}

    monkeypatch.setattr(dewu_bridge, "get_session", lambda: object())

    def fake_last_sold(sess, spu_id, **kwargs):
        captured.update(kwargs)
        return {"body": {"code": 200, "data": {"list": [
            {"price": 50000, "propertiesValues": "黑色 XL", "skuId": kwargs.get("sku_id"),
             "formatTime": "1小时前"},
        ]}}}

    monkeypatch.setattr(api, "last_sold_list", fake_last_sold)

    detail = sourcing.fetch_sold_history_detail(123, sku_id=456)
    assert captured["sku_id"] == 456
    assert captured["limit"] == 100
    assert captured["history_day"] == 180
    assert detail["sku_id"] == 456
    assert len(detail["records"]) == 1

    # 同一 (spu, sku) 命中缓存，不再打上游；换 SKU 则重新查询。
    sourcing.fetch_sold_history_detail(123, sku_id=456)
    assert captured["sku_id"] == 456
    sourcing.fetch_sold_history_detail(123, sku_id=789)
    assert captured["sku_id"] == 789


def test_refresh_history_for_rows_per_sku(monkeypatch):
    """行内近100件统计同样按 SKU 查询，同 (spu,sku) 去重、不同 SKU 独立。"""
    from backend import dewu_bridge, sourcing
    from dewu572 import api

    sourcing._history_cache.clear()
    calls = []

    monkeypatch.setattr(dewu_bridge, "get_session", lambda: object())

    def fake_last_sold(sess, spu_id, limit=100, history_day=180, sku_id=0, **kw):
        calls.append((spu_id, sku_id))
        price = 50000 if sku_id == 11 else 60000
        return {"body": {"code": 200, "data": {"list": [
            {"price": price, "skuId": sku_id, "formatTime": "2小时前"},
        ]}}}

    monkeypatch.setattr(api, "last_sold_list", fake_last_sold)
    monkeypatch.setattr(api, "query_sku_price_list", lambda *a, **k: {"body": {"code": 200, "data": {}}})
    monkeypatch.setattr(api, "detail_v5", lambda *a, **k: {"body": {"code": 200, "data": {"detail": {}}}})

    rows = [
        {"spu_id": 1, "sku_id": 11, "mode": "overseas", "signals": []},
        {"spu_id": 1, "sku_id": 11, "mode": "overseas", "signals": []},
        {"spu_id": 1, "sku_id": 12, "mode": "overseas", "signals": []},
    ]
    stat = sourcing.refresh_history_for_rows(rows)
    assert calls == [(1, 11), (1, 12)]
    assert stat["spus"] == 1 and stat["skus"] == 2
    assert rows[0]["sold_count"] == 1
    assert rows[2]["hist_max"] == 600.0
    # 弹窗缓存已预热：点「查看」不再发请求。
    before = len(calls)
    detail = sourcing.fetch_sold_history_detail(1, sku_id=12)
    assert detail["records"][0]["price"] == 600.0
    assert len(calls) == before


def test_task_start_accepts_user_request_gap(monkeypatch):
    """启动请求可带用户自定间隔：写入全局设置并同步 PACER。"""
    from backend import app as app_module, db

    saved = {}
    monkeypatch.setattr(db, "save_settings", lambda data: saved.update(data) or data)
    monkeypatch.setattr(db, "clear_pricing_data", lambda **kw: {"deleted_products": 0, "deleted_tasks": 0})
    monkeypatch.setattr(db, "clear_sourcing_data", lambda **kw: {"deleted_items": 0, "deleted_tasks": 0})
    monkeypatch.setattr(db, "create_task", lambda *a, **kw: {"id": "t1"})
    monkeypatch.setattr(db, "create_sourcing_task", lambda *a, **kw: {"id": "s1"})
    monkeypatch.setattr(app_module.dewu_bridge, "auth_status", lambda: {"logged_in": True})
    monkeypatch.setattr(app_module.threading, "Thread", lambda **kw: type("T", (), {"start": lambda self: None})())

    req = app_module.TaskStartReq(brands=["Nike"], request_gap_seconds=2.5)
    out = app_module.api_task_start(req)
    assert out["ok"] is True
    assert saved["request_gap_seconds"] == 2.5

    saved.clear()
    req2 = app_module.SourcingStartReq(keyword="nike", request_gap_seconds=2.0)
    out2 = app_module.api_sourcing_start(req2)
    assert out2["ok"] is True
    assert saved["request_gap_seconds"] == 2.0

    # 不传间隔时不覆盖全局设置
    saved.clear()
    app_module.api_task_start(app_module.TaskStartReq(brands=["Nike"]))
    assert "request_gap_seconds" not in saved


def test_clear_pricing_data_and_keep_current_task(tmp_path, monkeypatch):
    """开始新核价任务清空旧品牌核价数据；keep_task_id 保留当前任务。"""
    from backend import db, paths

    monkeypatch.setattr(paths, "db_file", lambda: tmp_path / "t.db")
    db.init_db()
    db.create_task("old1", ["Nike"], [])
    db.upsert_product("old1", {"spu_id": 1, "brand": "Nike", "title": "旧商品"})
    db.create_task("new1", ["Adidas"], [])
    db.upsert_product("new1", {"spu_id": 2, "brand": "Adidas", "title": "新商品"})

    out = db.clear_pricing_data(keep_task_id="new1")
    assert out["deleted_products"] == 1 and out["deleted_tasks"] == 1
    assert db.get_task("old1") is None
    assert db.get_task("new1") is not None
    assert [p["spu_id"] for p in db.query_products(include_custom=True)] == [2]

    out = db.clear_pricing_data()
    assert out["deleted_products"] == 1 and out["deleted_tasks"] == 1
    assert db.query_products(include_custom=True) == []


def test_clear_sourcing_data_and_keep_current_task(tmp_path, monkeypatch):
    """开始新扫描清空旧找货数据；keep_task_id 保留当前任务。"""
    from backend import db, paths

    monkeypatch.setattr(paths, "db_file", lambda: tmp_path / "t.db")
    db.init_db()
    db.create_sourcing_task("old1", "overseas", "旧关键词")
    db.upsert_sourcing_item("old1", {"spu_id": 1, "sku_id": 11})
    db.upsert_sourcing_item("old1", {"spu_id": 1, "sku_id": 12})
    db.create_sourcing_task("new1", "overseas", "新关键词")
    db.upsert_sourcing_item("new1", {"spu_id": 2, "sku_id": 21})

    out = db.clear_sourcing_data(keep_task_id="new1")
    assert out["deleted_items"] == 2 and out["deleted_tasks"] == 1
    assert db.get_sourcing_task("old1") is None
    assert db.get_sourcing_task("new1") is not None
    assert len(db.query_sourcing_items()) == 1

    out = db.clear_sourcing_data()
    assert out["deleted_items"] == 1 and out["deleted_tasks"] == 1
    assert db.query_sourcing_items() == []


def test_sourcing_items_backfills_profit_blocks_for_legacy_rows(monkeypatch, tmp_path):
    """旧扫描行没有三大价差字段时，/api/sourcing/items 读取即补算（0 上游请求）。"""
    from backend import app as app_module, db

    monkeypatch.setattr(db, "query_sourcing_items", lambda **kw: [{
        "spu_id": 1, "sku_id": 11, "task_id": "t",
        "dom_lightning_income": 500.0,
        "overseas_price": 400.0,
        "dom_lightning_price": 450.0,
        "bargain_suggest": 420.0,
        # 旧数据：没有任何 *_spread / eu_buy_price 字段
    }])
    out = app_module.api_sourcing_items()
    r = out["items"][0]
    assert r["eu_buy_price"] == 400.0
    assert r["eu_spread"] == 100.0 and r["eu_profit_pct"] == 25.0
    assert r["dom_lightning_buy_price"] == 450.0
    assert r["lightning_spread"] == 50.0
    assert r["bargain_spread"] == 80.0
    assert r["spread"] == 100.0


def test_compute_profit_blocks_three_sections():
    from backend.sourcing import compute_profit_blocks

    out = compute_profit_blocks({
        "dom_lightning_income": 500.0,
        "eu_buy_price": 400.0,
        "dom_lightning_buy_price": 450.0,
        "bargain_suggest": 520.0,
    })
    assert out["eu_spread"] == 100.0
    assert out["eu_profit_pct"] == 25.0
    assert out["lightning_spread"] == 50.0
    assert out["lightning_profit_pct"] == round(50.0 / 450.0 * 100, 2)
    assert out["bargain_spread"] == -20.0
    assert out["bargain_profit_pct"] == round(-20.0 / 520.0 * 100, 2)
    # spread / profit_pct keep the best block for legacy filters/sorting.
    assert out["spread"] == 100.0
    assert out["profit_pct"] == 25.0


def test_compute_profit_blocks_missing_inputs_yield_none():
    from backend.sourcing import compute_profit_blocks

    out = compute_profit_blocks({"dom_lightning_income": None, "eu_buy_price": 400.0})
    for key in ("eu_spread", "eu_profit_pct", "lightning_spread", "bargain_spread", "spread", "profit_pct"):
        assert out[key] is None

    out = compute_profit_blocks({"dom_lightning_income": 500.0})
    assert out["eu_spread"] is None and out["spread"] is None

    # Only bargain available → max falls back to the bargain block (even negative).
    out = compute_profit_blocks({"dom_lightning_income": 500.0, "bargain_suggest": 550.0})
    assert out["bargain_spread"] == -50.0
    assert out["spread"] == -50.0


def test_analyze_spu_sourcing_profit_blocks_europe_and_lightning(monkeypatch):
    from backend import dewu_bridge, sourcing
    from dewu572 import api

    sourcing._history_cache.clear()

    monkeypatch.setattr(dewu_bridge, "get_session", lambda: object())
    monkeypatch.setattr(dewu_bridge, "_extract_channels", lambda sess, spu_id, gap: {
        "article_number": "ART-2",
        "sku_table": [
            {"sku_id": 21, "size": "42.5", "normal_price": 520.0, "normal_income": 480.0,
             "lightning_price": 540.0, "lightning_income": 500.0},
        ],
    })
    monkeypatch.setattr(api, "detail_v5", lambda sess, spu_id: {"body": {"code": 200, "data": {"detail": {"articleNumber": "ART-2"}}}})
    monkeypatch.setattr(api, "sku_selector", lambda sess, spu_id, scene="BUY": {
        "body": {"code": 200, "data": {"skuList": [{"skuId": 21, "skuProp": "42.5"}]}}
    })
    monkeypatch.setattr(api, "last_sold_list", lambda sess, spu_id, limit=100, history_day=180, sku_id=0, **kw: {
        "body": {"code": 200, "data": {"list": [
            {"price": 50000, "propertiesValues": "42.5", "skuId": 21, "formatTime": "1小时前"},
        ]}}
    })
    monkeypatch.setattr(api, "buy_layer_multi", lambda sess, sid, spu_id, num=5: {
        "body": {"code": 200, "data": {"tradeChannelInfoList": [
            {"tradeType": 3, "tradeDesc": "欧洲直发", "details": [{"price": 40000}, {"price": 42000}]},
            {"tradeType": 3, "tradeDesc": "全球购·韩国", "details": [{"price": 38000}]},
            {"tradeType": 2, "tradeDesc": "闪电直发", "details": [{"price": 45000}]},
            {"tradeType": 0, "tradeDesc": "普通发货", "details": [{"price": 46000}]},
        ]}}
    })
    monkeypatch.setattr(api, "query_sku_price_list", lambda sess, spu_id, sid: {
        "body": {"code": 200, "data": {"skuPriceList": [
            {"skuId": 21, "suggestPriceGuideInfoDTO": {"suggestPrice": 52000}},
        ]}}
    })

    rows = sourcing.analyze_spu_sourcing(888, {"title": "Blocks"}, max_skus=1)
    assert len(rows) == 1
    r = rows[0]
    # 板块1：不限欧洲，取全部海外渠道最低价（韩国 380 < 欧洲 400），带实际地区。
    assert r["eu_buy_price"] == 380.0
    assert r["overseas_region"] == "韩国"
    assert r["overseas_region_label"] == "韩国"
    assert r["eu_spread"] == 120.0
    assert r["eu_profit_pct"] == round(120.0 / 380.0 * 100, 2)
    # 售完涨：最低价渠道（韩国）只有 1 档 → 无同渠道第2件，回退国内 460→450 排序后无涨。
    # 国内 ranks=[460]，海外 ranks=[380]（跨渠道不再混算）。
    assert r["next_price_jump"] is None
    # 板块2：闪电直发买家渠道最低价。
    assert r["dom_lightning_buy_price"] == 450.0
    assert r["lightning_spread"] == 50.0
    # 板块3：推荐还价 520 vs 闪电到手 500 → 负价差。
    assert r["bargain_spread"] == -20.0
    assert r["spread"] == 120.0 and r["profit_pct"] == round(120.0 / 380.0 * 100, 2)


def test_fetch_product_pricing_sold_trend_uses_spu_100(monkeypatch):
    from backend import dewu_bridge
    from dewu572 import api

    captured = {}

    monkeypatch.setattr(dewu_bridge, "get_session", lambda: object())
    monkeypatch.setattr(dewu_bridge, "_extract_channels", lambda sess, spu_id, gap: {
        "normal_price": 500.0, "sku_table": [],
    })
    monkeypatch.setattr(api, "detail_v5", lambda sess, spu_id, sku_id=0, property_value_id=0: {
        "body": {"code": 200, "data": {"detail": {"title": "T", "authPrice": 60000}}}
    })

    def fake_last_sold(sess, spu_id, **kwargs):
        captured.update(kwargs)
        return {"body": {"code": 200, "data": {"list": [
            {"price": 50000 + i * 100, "formatTime": f"{i}小时前"} for i in range(100)
        ]}}}

    monkeypatch.setattr(api, "last_sold_list", fake_last_sold)

    out = dewu_bridge.fetch_product_pricing(777, {"propertyValueId": 123, "skuId": 21})
    # 纯 SPU 维度：limit=100、180 天窗口，且不带 pvId 单尺码过滤。
    assert captured["limit"] == 100
    assert captured["history_day"] == 180
    assert "property_value_id" not in captured
    assert len(out["trend_points"]) == 100


def test_compute_profit_blocks_region_label_fallbacks():
    """板块1地区标签：overseas_region > 渠道名推断 > regions列表 > 「海外」。"""
    from backend.sourcing import compute_profit_blocks

    base = {"dom_lightning_income": 500.0, "eu_buy_price": 400.0}
    out = compute_profit_blocks({**base, "overseas_region": "日本", "overseas_channel": "欧洲直发"})
    assert out["overseas_region_label"] == "日本"
    out = compute_profit_blocks({**base, "overseas_channel": "全球购·韩国"})
    assert out["overseas_region_label"] == "韩国"
    out = compute_profit_blocks({**base, "overseas_regions": ["美国", "欧洲"]})
    assert out["overseas_region_label"] == "美国"
    out = compute_profit_blocks(base)
    assert out["overseas_region_label"] == "海外"
    out = compute_profit_blocks({"dom_lightning_income": 500.0})
    assert out["overseas_region_label"] == ""


def test_analyze_spu_sourcing_jump_within_same_region_channel(monkeypatch):
    """售完涨按同渠道第1→第2件算；最低价渠道是美国时不再混用欧洲渠道价格。"""
    from backend import dewu_bridge, sourcing
    from dewu572 import api

    sourcing._history_cache.clear()
    monkeypatch.setattr(dewu_bridge, "get_session", lambda: object())
    monkeypatch.setattr(dewu_bridge, "_extract_channels", lambda sess, spu_id, gap: {
        "article_number": "ART-3",
        "sku_table": [
            {"sku_id": 31, "size": "42", "normal_price": 520.0, "normal_income": 480.0,
             "lightning_price": 540.0, "lightning_income": 500.0},
        ],
    })
    monkeypatch.setattr(api, "detail_v5", lambda sess, spu_id: {"body": {"code": 200, "data": {"detail": {"articleNumber": "ART-3"}}}})
    monkeypatch.setattr(api, "sku_selector", lambda sess, spu_id, scene="BUY": {
        "body": {"code": 200, "data": {"skuList": [{"skuId": 31, "skuProp": "42"}]}}
    })
    monkeypatch.setattr(api, "last_sold_list", lambda sess, spu_id, limit=100, history_day=180, sku_id=0, **kw: {
        "body": {"code": 200, "data": {"list": []}}
    })
    monkeypatch.setattr(api, "buy_layer_multi", lambda sess, sid, spu_id, num=5: {
        "body": {"code": 200, "data": {"tradeChannelInfoList": [
            {"tradeType": 3, "tradeDesc": "欧洲直发", "details": [{"price": 30000}, {"price": 90000}]},
            {"tradeType": 3, "tradeDesc": "全球购·美国", "details": [{"price": 35000}, {"price": 38000}]},
        ]}}
    })
    monkeypatch.setattr(api, "query_sku_price_list", lambda sess, spu_id, sid: {
        "body": {"code": 200, "data": {"skuPriceList": []}}
    })

    rows = sourcing.analyze_spu_sourcing(999, {"title": "Jump"}, max_skus=1)
    r = rows[0]
    # 最低海外渠道 = 欧洲 300（跨渠道最低），售完涨用同渠道第2件 900 → +600，
    # 不能拿美国渠道的 380 混算。
    assert r["eu_buy_price"] == 300.0
    assert r["overseas_region_label"] == "欧洲"
    assert r["next_price_jump"] == 600.0


def test_looks_like_article_number():
    from backend.sourcing import article_number_matches, looks_like_article_number

    assert looks_like_article_number("DD1391-100")
    assert looks_like_article_number("ab1234")
    assert looks_like_article_number("112418806-3")
    assert looks_like_article_number("FZ5602")
    assert not looks_like_article_number("始祖鸟 外套")
    assert not looks_like_article_number("Canada Goose")
    assert not looks_like_article_number("Nike")          # 纯字母品牌不算货号
    assert not looks_like_article_number("42")            # 太短（尺码）不算
    assert not looks_like_article_number("DD1391-100 黑")  # 带空格不算

    item = {"articleNumber": "dd1391-100", "articleNumbers": ["CW2288-111"]}
    assert article_number_matches("DD1391-100", item)      # 主货号忽略大小写
    assert article_number_matches("cw2288-111", item)      # 辅助货号也算
    assert not article_number_matches("DD1391-101", item)  # 不精确匹配不要


def test_sourcing_worker_article_mode_ignores_max_spus(monkeypatch):
    """货号输入：只取精确匹配款、忽略 max_spus/价格/定制过滤；未命中则任务失败提示。"""
    import threading
    from backend import app as app_module, db, dewu_bridge, sourcing

    calls = []
    monkeypatch.setattr(db, "get_settings", lambda: {})
    monkeypatch.setattr(db, "update_sourcing_task", lambda tid, **kw: calls.append(kw))
    monkeypatch.setattr(db, "upsert_sourcing_item", lambda tid, row: None)
    monkeypatch.setattr(app_module, "_check_sourcing_ctrl", lambda tid, sleep_sec=0.0: False)
    monkeypatch.setattr(app_module, "_LOCK", threading.Lock())

    page0 = [
        {"spuId": 1, "articleNumber": "DD1391-999", "title": "相似款"},
        {"spuId": 2, "articleNumber": "DD1391-100", "title": "目标款", "minSalePrice": 100},
        {"spuId": 3, "articleNumber": "dd1391-100", "title": "目标款另一配色", "minSalePrice": 99999},
    ]
    monkeypatch.setattr(dewu_bridge, "search_brand_page", lambda kw, cat, page=0, limit=20: page0 if page == 0 else [])
    analyzed = []
    monkeypatch.setattr(sourcing, "analyze_spu_sourcing",
                        lambda spu_id, it, **kw: analyzed.append(spu_id) or [])

    req = app_module.SourcingStartReq(keyword="DD1391-100", mode="overseas",
                                      max_spus=1, min_price=1000, max_price=2000)
    app_module._run_sourcing_worker("t_article", req)
    # 两个精确命中 SPU 都分析（无视 max_spus=1 与价格区间），相似款 1 被排除。
    assert analyzed == [2, 3]
    assert any(c.get("status") == "done" for c in calls)

    # 未命中：任务失败并给出提示，不分析任何相似款。
    calls.clear(); analyzed.clear()
    monkeypatch.setattr(dewu_bridge, "search_brand_page", lambda kw, cat, page=0, limit=20: [
        {"spuId": 9, "articleNumber": "OTHER-1", "title": "别的款"},
    ])
    app_module._run_sourcing_worker("t_article2", req)
    assert analyzed == []
    fail = next(c for c in calls if c.get("status") == "failed")
    assert "DD1391-100" in fail["error_msg"]


def test_parse_bargain_estimate_24h_wording_variants():
    """「24小时内匹配成功」判定的各种官方文案：≤24小时/1天算，>24不算。"""
    from backend.sourcing import parse_bargain_estimate

    def item(text):
        return {"suggestPriceGuideInfoDTO": {
            "suggestPrice": 300000,
            "specialPriceDescribes": [{"guideType": 2, "specialPriceDescribe": text}],
        }}

    # 严格口径：只有官方明确「24小时内匹配成功」才算，预估文案一律不算。
    assert parse_bargain_estimate(item("推荐出价¥3000，24小时内匹配成功"))["is_24h_match"]
    assert not parse_bargain_estimate(item("支付保证金后预计24小时匹配成功"))["is_24h_match"]
    assert not parse_bargain_estimate(item("预计1天匹配成功"))["is_24h_match"]
    assert not parse_bargain_estimate(item("预计12小时内匹配成功"))["is_24h_match"]
    assert not parse_bargain_estimate(item("预计48小时匹配成功"))["is_24h_match"]
    assert not parse_bargain_estimate(item("预计5天内匹配成功"))["is_24h_match"]
    assert not parse_bargain_estimate(item(""))["is_24h_match"]


def test_bargain_backfill_refetches_rows_missing_match_info(monkeypatch):
    """老行有 bargain_suggest 但没有 match_hours/is_24h_match → 补拉一次并回填。"""
    from backend import dewu_bridge, sourcing
    from dewu572 import api

    sourcing._history_cache.clear()
    monkeypatch.setattr(dewu_bridge, "get_session", lambda: object())
    monkeypatch.setattr(dewu_bridge, "_unwrap", lambda resp: resp)
    monkeypatch.setattr(dewu_bridge, "_raise_if_blocked", lambda resp, scope: None)
    # 历史刷新部分直接跳过：last_sold_list 返回空。
    monkeypatch.setattr(api, "last_sold_list", lambda sess, spu_id, limit=100, history_day=180, sku_id=0, **kw: {
        "code": 200, "data": {"list": []}})
    monkeypatch.setattr(api, "detail_v5", lambda sess, spu_id: {"code": 200, "data": {"detail": {}}})
    calls = []

    def fake_q(sess, spu_id, sid):
        calls.append((spu_id, sid))
        return {"code": 200, "data": {"skuPriceList": [{
            "skuId": sid,
            "suggestPriceGuideInfoDTO": {
                "suggestPrice": 300000,
                "specialPriceDescribes": [{"guideType": 2, "specialPriceDescribe": "24小时内匹配成功"}],
            },
        }]}}

    monkeypatch.setattr(api, "query_sku_price_list", fake_q)
    rows = [
        {"spu_id": 1, "sku_id": 11, "article_numbers": [], "bargain_suggest": 2900.0},  # 缺匹配信息 → 补拉
        {"spu_id": 1, "sku_id": 12, "article_numbers": [], "bargain_suggest": 2800.0,
         "match_hours": 48, "is_24h_match": False},  # 已有 → 不重复拉
    ]
    sourcing.refresh_history_for_rows(rows)
    assert calls == [(1, 11)]
    assert rows[0]["is_24h_match"] is True
    assert rows[0]["match_hours"] == 24


def test_sourcing_items_reclassifies_legacy_loose_24h_rows(monkeypatch):
    """旧数据宽松口径把「预计24小时」标成 is_24h_match：读取时严格重判为 False。"""
    from backend import app as app_module, db

    monkeypatch.setattr(db, "query_sourcing_items", lambda **kw: [
        {"spu_id": 1, "sku_id": 11, "is_24h_match": True,
         "bargain_estimate": "支付保证金后预计24小时匹配成功", "match_hours": 24,
         "signals": ["24h内匹配成功", "近30天最低"], "eu_spread": 1.0, "overseas_region_label": "欧洲"},
        {"spu_id": 2, "sku_id": 22, "is_24h_match": True,
         "bargain_estimate": "推荐出价¥3069，24小时内匹配成功", "match_hours": 24,
         "signals": ["24h内匹配成功"], "eu_spread": 1.0, "overseas_region_label": "欧洲"},
    ])
    rows = app_module.api_sourcing_items()["items"]
    assert rows[0]["is_24h_match"] is False
    assert rows[0]["signals"] == ["近30天最低"]
    assert rows[0]["bargain_estimate"] == "支付保证金后预计24小时匹配成功"  # 文案原样保留
    assert rows[1]["is_24h_match"] is True
    assert "24h内匹配成功" in rows[1]["signals"]


def test_settings_no_sourcing_rules_or_weights(tmp_path, monkeypatch):
    from backend import db, paths

    monkeypatch.setattr(paths, "db_file", lambda: tmp_path / "t.db")
    cfg = db.get_settings()
    assert "sourcing_rules" not in cfg
    assert "sourcing_score_weights" not in cfg
    saved = db.save_settings({"request_gap_seconds": 2.5})
    assert "sourcing_rules" not in saved
    assert "sourcing_score_weights" not in saved


def test_summarize_and_apply_low_price_windows():
    from backend.sourcing import apply_history_to_row, summarize_sold_history

    # 180 daily points: oldest 90 days = 100, days -90..-31 = 120, days -30..-8 = 140, last 7 days = 160
    pts = (
        [{"avgPrice": 10000}] * 90
        + [{"avgPrice": 12000}] * 60
        + [{"avgPrice": 14000}] * 23
        + [{"avgPrice": 16000}] * 7
    )
    h = summarize_sold_history({"list": [], "priceTrendPointList": pts})
    assert h["low_7d"] == 160.0
    assert h["low_30d"] == 140.0
    assert h["low_90d"] == 120.0
    assert h["low_180d"] == 100.0

    row = {"mode": "overseas", "overseas_price": 120.0, "signals": []}
    apply_history_to_row(row, h)
    assert row["is_7d_low"] is True
    assert row["is_30d_low"] is True
    assert row["is_90d_low"] is True
    assert row["is_180d_low"] is False
    assert row["signals"][0] == "近90天最低"

    row2 = {"mode": "overseas", "overseas_price": 159.0, "signals": ["近90天最低"]}
    apply_history_to_row(row2, h)
    assert row2["is_7d_low"] is True
    assert row2["is_30d_low"] is False
    assert row2["signals"] == ["近7天最低"]


def test_size_sort_key_and_split_color_size():
    from backend.sourcing import size_sort_key, split_color_size

    sizes = ["43", "42 1/3", "42", "44.5", "40"]
    assert sorted(sizes, key=size_sort_key) == ["40", "42", "42 1/3", "43", "44.5"]
    letters = ["XL", "S", "L", "M", "XXL", "XS"]
    assert sorted(letters, key=size_sort_key) == ["XS", "S", "M", "L", "XL", "XXL"]
    assert split_color_size("蓝色 / XL") == ("蓝色", "XL")
    assert split_color_size("白棕色 42.5") == ("白棕色", "42.5")


def test_summarize_sold_history_min_and_recent_counts():
    from backend.sourcing import summarize_sold_history

    h = summarize_sold_history({"list": [
        {"price": 50000, "formatTime": "1小时前"},
        {"price": 42000, "formatTime": "3天前"},
        {"price": 46000, "formatTime": "10天前"},
        {"price": 48000, "formatTime": "40天前"},
    ]})
    # 安全边际基准 = 近100件成交里的最低成交价（用户确认）
    assert h["sold_min"] == 420.0
    assert h["latest_sold_hours"] == 1.0
    assert h["sold_7d_count"] == 2
    assert h["sold_30d_count"] == 3
    assert h["sold_100_hours"] == 40 * 24


def test_apply_history_safety_margin_uses_sold_min():
    from backend.sourcing import apply_history_to_row

    row = {"mode": "overseas", "overseas_price": 400.0, "signals": []}
    apply_history_to_row(row, {"sold_min": 420.0, "low_30d": None, "low_180d": None})
    assert row["safety_margin"] == 20.0
    assert row["sold_min"] == 420.0
    row2 = {"mode": "overseas", "signals": []}
    apply_history_to_row(row2, {"sold_min": None})
    assert row2["safety_margin"] is None


def _car_test_mocks(monkeypatch, *, deal_list, channels, sku_table=None):
    from backend import dewu_bridge, sourcing
    from dewu572 import api

    sourcing._history_cache.clear()
    monkeypatch.setattr(dewu_bridge, "get_session", lambda: object())
    monkeypatch.setattr(dewu_bridge, "_extract_channels", lambda sess, spu_id, gap: {
        "article_number": "CAR-1",
        "sku_table": sku_table or [
            {"sku_id": 31, "size": "42", "normal_price": 400.0, "normal_income": 370.0,
             "lightning_price": 420.0, "lightning_income": 390.0},
            {"sku_id": 32, "size": "43", "normal_price": 550.0, "normal_income": 510.0},
            {"sku_id": 33, "size": "44", "normal_price": 560.0, "normal_income": 520.0},
        ],
    })
    monkeypatch.setattr(api, "detail_v5", lambda sess, spu_id: {"body": {"code": 200, "data": {"detail": {"articleNumber": "CAR-1"}}}})
    monkeypatch.setattr(api, "sku_selector", lambda sess, spu_id, scene="BUY": {
        "body": {"code": 200, "data": {"skuList": [
            {"skuId": 31, "skuProp": "42"}, {"skuId": 32, "skuProp": "43"}, {"skuId": 33, "skuProp": "44"},
        ]}}
    })
    monkeypatch.setattr(api, "last_sold_list", lambda sess, spu_id, limit=100, history_day=180, sku_id=0, **kw: {
        "body": {"code": 200, "data": {"list": deal_list}}
    })
    monkeypatch.setattr(api, "buy_layer_multi", lambda sess, sid, spu_id, num=10: {
        "body": {"code": 200, "data": {"tradeChannelInfoList": channels}}
    })
    monkeypatch.setattr(api, "query_sku_price_list", lambda sess, spu_id, sid: {
        "body": {"code": 200, "data": {"skuPriceList": [{"skuId": sid, "suggestPriceGuideInfoDTO": {"suggestPrice": 38000}}]}}
    })


def test_analyze_spu_sourcing_car_types_break_and_size_dip(monkeypatch):
    """车1断层车（闪电库存1件+成交快）与车3码数断层车（42码比邻码低≥20%且库存≤4）。"""
    from backend import sourcing

    _car_test_mocks(
        monkeypatch,
        deal_list=[{"price": 50000, "formatTime": "2天前", "orderSubTypeName": "普通发货"}],
        channels=[
            {"tradeType": 2, "tradeDesc": "闪电直发", "details": [{"price": 43000}]},  # 只有1件→库存1
            {"tradeType": 0, "tradeDesc": "普通发货", "details": [{"price": 41000}] * 10},
        ],
    )
    rows = sourcing.analyze_spu_sourcing(777, {"title": "Car"}, mode="overseas", max_skus=3)
    r42 = next(r for r in rows if r["sku_id"] == 31)
    # 闪电库存1件 ≤ break_stock_max=1，近100件耗时48h ≤ 720h → 断层车
    assert "断层车" in r42["car_types"]
    assert r42["lightning_stock"] == 1
    assert r42["normal_stock"] is None  # 10件齐全 → 不限库存
    # 42码400 vs 邻码(43=550)均价550 → 凹陷27.27% ≥ 20%，库存1 ≤ 4 → 码数断层车
    assert r42["neighbor_avg"] == 550.0
    assert r42["size_dip_pct"] >= 20
    assert "码数断层车" in r42["car_types"]
    assert not any(s.startswith("尺码凹陷") for s in r42["signals"])
    # 43码550 处于42(400)与44(560)之间偏高端 → 无凹陷
    r43 = next(r for r in rows if r["sku_id"] == 32)
    assert r43["size_dip_gap"] is None
    # 10件逐件报价与规格矩阵
    assert r42["normal_buy_ranks"] == [410.0] * 10
    assert r42["lightning_buy_ranks"] == [430.0]
    assert "42" in [c["size"] for c in r42["spec_matrix"][""]]
    # overseas 模式参考买价 = 买家最低 dom_buy_1st 410（无海外渠道）→ 500−410=90
    assert r42["sold_min"] == 500.0
    assert r42["safety_margin"] == 90.0


def test_analyze_spu_sourcing_car2_lightning_gap_high_side_deal(monkeypatch):
    """车2闪普价差车：买家价差≥20% 且高价侧(闪电)近7天有成交。"""
    from backend import sourcing

    _car_test_mocks(
        monkeypatch,
        deal_list=[{"price": 62000, "formatTime": "1天前", "orderSubTypeName": "闪电直发"}],
        channels=[
            {"tradeType": 2, "tradeDesc": "闪电直发", "details": [{"price": 65000}] * 10},
            {"tradeType": 0, "tradeDesc": "普通发货", "details": [{"price": 50000}] * 10},
        ],
    )
    rows = sourcing.analyze_spu_sourcing(778, {"title": "Car2"}, max_skus=1)
    r = rows[0]
    assert r["lightning_normal_gap"] == 150.0  # 买家价 650−500
    assert r["lightning_normal_gap_pct"] == 30.0
    assert "闪普价差车" in r["car_types"]


def test_analyze_spu_sourcing_car2_requires_high_side_deal(monkeypatch):
    """高价侧近N天无成交（只有普通侧成交）→ 不算闪普价差车。"""
    from backend import sourcing

    _car_test_mocks(
        monkeypatch,
        deal_list=[{"price": 50000, "formatTime": "1天前", "orderSubTypeName": "普通发货"}],
        channels=[
            {"tradeType": 2, "tradeDesc": "闪电直发", "details": [{"price": 65000}] * 10},
            {"tradeType": 0, "tradeDesc": "普通发货", "details": [{"price": 50000}] * 10},
        ],
    )
    rows = sourcing.analyze_spu_sourcing(779, {"title": "Car2b"}, max_skus=1)
    assert rows[0]["lightning_normal_gap_pct"] == 30.0
    assert "闪普价差车" not in rows[0]["car_types"]


def test_fetch_bargain_records_parses_deals_and_queue(monkeypatch):
    from backend import dewu_bridge, sourcing
    from dewu572 import api

    monkeypatch.setattr(dewu_bridge, "get_session", lambda: object())
    monkeypatch.setattr(api, "query_sku_record", lambda sess, sku_id, spu_id=None: {
        "body": {"code": 200, "data": {
            "wantBuyRangeTipsText": "还价排队说明",
            "dealBuyRangeList": [
                {"wantBuyPrice": 35000, "dealBuyTimeDesc": "22天前", "createTime": "2026-11-01",
                 "orderCreateTime": "2026-11-02", "matchCostTimeLabel": "耗时2小时"},
                {"wantBuyPrice": 36000, "dealBuyTimeDesc": "3小时前"},
            ],
            "wantBuyRangeList": [
                {"wantBuyPrice": 34000, "wantBuyNum": 3, "label": "第1名"},
            ],
        }}
    })
    out = sourcing.fetch_bargain_records(123, 456)
    assert out["spu_id"] == 123 and out["sku_id"] == 456
    assert out["tips"] == "还价排队说明"
    assert out["deals"][0]["price"] == 350.0
    assert out["deals"][0]["deal_hours_ago"] == 22 * 24
    assert out["deals"][0]["match_cost_label"] == "耗时2小时"
    assert out["deals"][1]["deal_hours_ago"] == 3.0
    assert out["queue"][0]["price"] == 340.0 and out["queue"][0]["num"] == 3


def test_sourcing_items_exposes_created_at(tmp_path, monkeypatch):
    from backend import db, paths

    monkeypatch.setattr(paths, "db_file", lambda: tmp_path / "t2.db")
    db.init_db()
    db.upsert_sourcing_item("src_x", {"spu_id": 1, "sku_id": 11, "title": "T"})
    rows = db.query_sourcing_items()
    assert rows[0]["created_at"] > 0


def test_sourcing_start_preserves_history_unless_clear_history(tmp_path, monkeypatch):
    """普通扫描永久保留历史数据并按 (spu_id, sku_id) 去重累加；仅 clear_history=True 时清空旧数据。"""
    from backend import app as app_module, db, paths

    monkeypatch.setattr(paths, "db_file", lambda: tmp_path / "t3.db")
    monkeypatch.setattr(app_module.dewu_bridge, "auth_status", lambda: {"logged_in": True})
    monkeypatch.setattr(app_module.threading, "Thread", lambda **kw: type("T", (), {"start": lambda self: None})())

    db.init_db()
    db.create_sourcing_task("old1", "overseas", "旧词")
    db.upsert_sourcing_item("old1", {"spu_id": 1, "sku_id": 11, "title": "旧款"})

    # 1) 默认 clear_history=False：不清空历史数据
    out1 = app_module.api_sourcing_start(app_module.SourcingStartReq(keyword="新词"))
    assert out1["ok"] is True
    assert len(db.query_sourcing_items()) == 1

    # 2) 不同 task 写入不同 SKU 累加；写入同 (spu_id, sku_id) 覆盖不重复
    db.upsert_sourcing_item("new2", {"spu_id": 2, "sku_id": 22, "title": "新款"})
    db.upsert_sourcing_item("new2", {"spu_id": 1, "sku_id": 11, "title": "旧款已更新"})
    items = db.query_sourcing_items()
    assert len(items) == 2
    by_key = {(x["spu_id"], x["sku_id"]): x["title"] for x in items}
    assert by_key[(1, 11)] == "旧款已更新"
    assert by_key[(2, 22)] == "新款"

    # 3) clear_history=True（刷新数据）：清空全部历史数据后再建新任务
    out2 = app_module.api_sourcing_start(app_module.SourcingStartReq(keyword="刷新词", clear_history=True))
    assert out2["ok"] is True
    assert db.query_sourcing_items() == []
