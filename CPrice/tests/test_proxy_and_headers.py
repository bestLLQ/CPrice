"""Regression tests for proxy settings, per-request ltk refresh, and skc preservation."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for p in (str(ROOT), str(ROOT.parent / "code")):
    if p not in sys.path:
        sys.path.insert(0, p)


def test_proxy_setting_persists_and_tests_via_api(tmp_path, monkeypatch):
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from fastapi.testclient import TestClient
    from backend import app as app_mod, dewu_bridge
    from dewu572 import client as client_mod

    c = TestClient(app_mod.app)
    r0 = c.get("/api/settings")
    assert r0.status_code == 200
    assert r0.json()["settings"]["proxy"] == ""

    r1 = c.post("/api/settings", json={"proxy": "socks5h://u:p@1.2.3.4:1080"})
    assert r1.status_code == 200
    assert r1.json()["settings"]["proxy"] == "socks5h://u:p@1.2.3.4:1080"
    assert dewu_bridge.configured_proxy() == "socks5h://u:p@1.2.3.4:1080"

    seen: list[str] = []

    def fake_probe(proxy="", timeout=4):
        seen.append(proxy)
        return "203.0.113.9", ""

    monkeypatch.setattr(client_mod, "_probe_ipv4", fake_probe)
    r2 = c.post("/api/settings/proxy/test", json={})
    assert r2.status_code == 200
    body = r2.json()
    assert body["ok"] is True
    assert body["ip"] == "203.0.113.9"
    assert seen == ["socks5h://u:p@1.2.3.4:1080"]

    r3 = c.post("/api/settings", json={"proxy": ""})
    assert r3.status_code == 200
    assert r3.json()["settings"]["proxy"] == ""


def test_session_refreshes_41char_ltk_and_uses_proxy_ipvx(tmp_path, monkeypatch):
    from dewu572 import client as client_mod

    monkeypatch.setattr(client_mod, "_public_ip_probed", False)
    client_mod._public_ip_by_proxy.clear()
    probed: list[str] = []

    def fake_probe(proxy="", timeout=4):
        probed.append(proxy)
        return ("198.51.100.7" if proxy else "192.0.2.1"), ""

    monkeypatch.setattr(client_mod, "_probe_ipv4", fake_probe)

    prof = tmp_path / "device_profile.json"
    sess = tmp_path / "session.json"
    prof.write_text(json.dumps({
        "device_trait": "PJH110",
        "device_brand": "OPPO",
        "android_version": "14",
        "build_id": "UKQ1.230924.001",
        "sk": "9" * 92,
        "shumeiid": "20261111032859" + "a" * 48,
    }), encoding="utf-8")
    import base64
    jwt_body = base64.urlsafe_b64encode(
        json.dumps({"uuid": "0123456789abcdef", "SK": "9" * 92}).encode()
    ).decode().rstrip("=")
    sess.write_text(json.dumps({
        "uuid": "0123456789abcdef",
        "oaid": "A" * 64,
        "sk": "9" * 92,
        "skc": "VAiI4nOwsQA4Qw1yGA774",
        "ltk_suffix": "",  # missing suffix should be repaired to 6 chars
        "adi": "yyWiuqaEuaWjLKthEtyPW6EFQI_HLK1-LCo6wsdtMTI=",
        "login_token": "tok",
        "x_auth_token": f"Bearer eyJ0eXAiOiJKV1QifQ.{jwt_body}.sig",
    }), encoding="utf-8")

    s = client_mod.Session.from_device(str(sess), str(prof), proxy="http://127.0.0.1:7890")
    assert len(s.ltk_suffix) == 6
    assert s.headers["ipvx"] == "198.51.100.7"
    assert probed == ["http://127.0.0.1:7890"]

    h1 = s._headers(100, ts="1000")
    h2 = s._headers(100, ts="2000")
    assert len(h1["ltk"]) == 41
    assert len(h2["ltk"]) == 41
    assert h1["ltk"][34:40] == s.ltk_suffix
    assert h2["ltk"][34:40] == s.ltk_suffix
    assert h1["ltk"] != h2["ltk"]


def test_community_warmup_preserves_36char_skc():
    from backend.community_warmup import _plaintext_headers

    class _Sess:
        headers = {
            "skc": "a" * 35 + "4",
            "SK": "9" * 92,
            "duloginToken": "tok",
        }

    h = _plaintext_headers(_Sess(), body_len=0, ts="123456")
    assert h["skc"] == "a" * 35 + "4"
    assert h["sks"] == "0,adw2"
