"""Unit tests for CPrice backend core."""
from __future__ import annotations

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


def test_485_retry_unwraps_http_tuple(monkeypatch):
    from backend import dewu_bridge

    class FakeLogin:
        @staticmethod
        def extract_sid(_obj):
            return "sid-1"

        @staticmethod
        def solve_485(_sid, _state, _prof):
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


def test_sourcing_parsers():
    from backend.sourcing import (
        detect_overseas_region,
        parse_bargain_estimate,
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

    monkeypatch.setattr(identity, "mint_sk", lambda: "9" * 92)
    p1 = identity.ensure_profile()
    assert len(p1["uuid"]) == 16
    assert len(p1["oaid"]) == 64
    assert len(p1["shumeiid_fingerprint"]) == 48
    assert p1["shumeiid"] == p1["shumeiid_ts"] + p1["shumeiid_fingerprint"]
    assert p1["sk"] == "9" * 92
    assert p1["sk_source"] == "mint"
    assert p1["device_trait"] and p1["device_brand"]

    p2 = identity.ensure_profile()
    assert p2["uuid"] == p1["uuid"]
    assert p2["oaid"] == p1["oaid"]
    assert p2["sk"] == p1["sk"]

    p3 = identity.ensure_profile(force=True)
    assert p3["uuid"] != p1["uuid"]
    assert p3["oaid"] != p1["oaid"]
    assert p3["sk"] == "9" * 92


def test_legacy_profile_is_backfilled(tmp_path, monkeypatch):
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from backend import identity
    from backend.paths import profile_file

    profile_file().write_text(
        '{"uuid":"0123456789abcdef","oaid":"' + "A" * 64 + '","sk":"' + "8" * 92 + '"}',
        encoding="utf-8",
    )
    prof = identity.ensure_profile()
    assert prof["shumeiid_fingerprint"]
    assert prof["shumeiid"].endswith(prof["shumeiid_fingerprint"])
    assert prof["device_trait"]
    assert prof["sk_source"] == "existing"
    assert prof["uuid"] == "0123456789abcdef"


def test_auth_status_exposes_masked_device_and_reset_rotates(tmp_path, monkeypatch):
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from backend import dewu_bridge, identity
    from backend.paths import session_file

    monkeypatch.setattr(identity, "mint_sk", lambda: "7" * 92)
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
    assert res["logged_in"] is False
    assert res["phone"] == "138****8000"
    assert res["uuid_prefix"] != prof["uuid"][:8]
    state = session_file().read_text(encoding="utf-8")
    assert "login_token" not in state and "x_auth_token" not in state
