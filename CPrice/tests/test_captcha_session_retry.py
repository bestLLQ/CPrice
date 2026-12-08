"""485 会话内换题重试回归（全 mock，不出网）。

实测：每个 session 第一次 app_verify 固定回「请求异常，请重新校验」并下发
新题，必须在同一会话内续答（固定最多 3 次），而不是失败一次就放弃。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
for p in (str(ROOT), str(ROOT.parent / "code")):
    if p not in sys.path:
        sys.path.insert(0, p)


def _challenge(no="1", tag="t1"):
    return {"sessionId": "sid-abc", "no": no, "type": "0",
            "bgImage": f"https://img/{tag}-bg.webp",
            "image": f"https://img/{tag}-piece.webp"}


def _call_resp(no="1", tag="t1"):
    return {"code": 1, "data": _challenge(no, tag)}


def _fail(msg="请求异常，请重新校验", new=None, code=-1):
    out = {"code": code, "msg": msg}
    if new is not None:
        out["data"] = json.dumps(new, ensure_ascii=False)
    return out


def _setup(monkeypatch, tmp_path, verify_responses):
    """mock 掉网络/身份/识题，只保留会话循环逻辑。"""
    import captcha.api as api
    import captcha.flow as flow
    import login572
    from backend import captcha_guard

    calls = {"app_call": [], "solve": [], "dev": []}

    def fake_app_call(sid, sk, dev, **kw):
        calls["app_call"].append(kw)
        calls["dev"].append(dict(dev))
        return _call_resp(no=kw.get("no", "1"), tag=f"call{len(calls['app_call'])}"), {}

    def fake_solve(ch, **kw):
        calls["solve"].append(ch)
        calls["dev"].append(dict(kw.get("device") or {}))
        calls.setdefault("solve_kw", []).append(kw)
        return SimpleNamespace(response=verify_responses.pop(0), type=ch.type,
                               solution={}, d_len=0, page={})

    monkeypatch.setattr(api, "app_call", fake_app_call)
    monkeypatch.setattr(flow, "solve_challenge", fake_solve)
    monkeypatch.setattr(login572, "load_state",
                        lambda *_a, **_k: {"uuid": "u" * 32, "sk": "sk-x", "user_id": 1})
    monkeypatch.setattr(login572, "captcha_dss", lambda *_a: "1080,2400,3.0")
    monkeypatch.setattr(login572, "hardware_hint", lambda *_a: "hint")
    monkeypatch.setattr(login572, "android_ua", lambda *_a: "ua-test")
    monkeypatch.setattr(captcha_guard, "_identity", lambda: (
        {"uuid": "u" * 32, "sk": "sk-x", "user_id": 1},
        {"device_trait": "KB2000", "device_brand": "OnePlus", "soc": "SM8250",
         "ram_gb": 12, "android_version": "14", "build_id": "UKQ1.230924.001"},
    ))
    monkeypatch.setattr(captcha_guard, "effective_vlm_config", lambda: None)
    monkeypatch.setattr(captcha_guard, "_runs_dir", lambda: tmp_path)
    return captcha_guard, calls


_BODY = {"code": 485, "data": {"sessionId": "sid-abc", "type": "0", "no": "1"}}


def test_business_first_reject_then_new_challenge_passes(monkeypatch, tmp_path):
    guard, calls = _setup(monkeypatch, tmp_path, [
        _fail(new=_challenge(no="2", tag="t2")),
        {"code": 1, "msg": "验证成功", "isAly": -1},
    ])
    out = guard.solve_business_485(dict(_BODY), sk="sk-x", ua="ua-test")
    assert out["ok"] is True
    assert len(calls["app_call"]) == 1  # 同会话，不重新 app_call
    assert len(calls["solve"]) == 2
    assert calls["solve"][1].no == "2"
    assert calls["solve"][1].session_id == "sid-abc"
    assert Path(out["workdir"]).name == "a2"


def test_business_dev_matches_proven_baseline(monkeypatch, tmp_path):
    """bav 跟随业务版本 5.72.0；dss 用 KB2000 实弹基线 3.0。"""
    guard, calls = _setup(monkeypatch, tmp_path, [
        {"code": 1, "msg": "验证成功"},
    ])
    out = guard.solve_business_485(dict(_BODY), sk="sk-x", ua="ua-test")
    assert out["ok"] is True
    assert calls["dev"], "应记录到 dev 参数"
    for dev in calls["dev"]:
        assert dev["bav"] == "5.72.0"
        assert dev["dss"] == "1080,2400,3.0"


def test_captcha_dss_kb2000_baseline():
    """KB2000 画像密度 2.625 会改 viewport 导致答案被判错，须用实弹基线 3.0。"""
    import login572

    prof = {"device_trait": "KB2000", "screen_width": 1080,
            "screen_height": 2400, "screen_dpi": 420, "screen_density": 2.625}
    assert login572.captcha_dss(prof) == "1080,2400,3.0"
    assert login572.captcha_screen(prof) == "1080,2400,2.625"
    other = dict(prof, device_trait="Pixel 8")
    assert login572.captcha_dss(other) == "1080,2400,2.625"


def test_business_caps_at_three_verifies(monkeypatch, tmp_path):
    fails = [_fail(new=_challenge(no=str(i), tag=f"t{i}")) for i in range(2, 6)]
    guard, calls = _setup(monkeypatch, tmp_path, fails)
    out = guard.solve_business_485(dict(_BODY), sk="sk-x", ua="ua-test")
    assert out["ok"] is False
    assert len(calls["solve"]) == 3  # 固定 3 次封顶
    assert len(calls["app_call"]) == 1


def test_business_expired_refetches_same_session(monkeypatch, tmp_path):
    guard, calls = _setup(monkeypatch, tmp_path, [
        {"code": 0, "msg": "请求已过期"},
        {"code": 1, "msg": "验证成功"},
    ])
    out = guard.solve_business_485(dict(_BODY), sk="sk-x", ua="ua-test")
    assert out["ok"] is True
    assert len(calls["app_call"]) == 2
    assert calls["app_call"][1]["no"] == "1"


def test_business_risk_message_stops_immediately(monkeypatch, tmp_path):
    guard, calls = _setup(monkeypatch, tmp_path, [
        _fail(msg="您的请求存在异常", new=_challenge(no="2"), code=0),
        {"code": 1, "msg": "验证成功"},
    ])
    out = guard.solve_business_485(dict(_BODY), sk="sk-x", ua="ua-test")
    assert out["ok"] is False
    assert len(calls["solve"]) == 1


def test_business_fail_without_new_challenge_breaks(monkeypatch, tmp_path):
    guard, calls = _setup(monkeypatch, tmp_path, [
        {"code": -1, "msg": "校验失败"},
        {"code": 1, "msg": "验证成功"},
    ])
    out = guard.solve_business_485(dict(_BODY), sk="sk-x", ua="ua-test")
    assert out["ok"] is False
    assert len(calls["solve"]) == 1


def test_business_new_challenge_as_dict_data(monkeypatch, tmp_path):
    # data 未二次序列化（直接 dict）也应能续答
    guard, calls = _setup(monkeypatch, tmp_path, [
        {"code": -1, "msg": "校验失败", "data": _challenge(no="2", tag="t2")},
        {"code": 1, "msg": "验证成功"},
    ])
    out = guard.solve_business_485(dict(_BODY), sk="sk-x", ua="ua-test")
    assert out["ok"] is True
    assert len(calls["solve"]) == 2


def test_login_first_reject_then_new_challenge_passes(monkeypatch, tmp_path):
    import captcha.api as api
    import captcha.flow as flow
    import login572

    calls = {"app_call": 0, "solve": [], "dev": []}

    def fake_app_call(sid, sk, dev, **kw):
        calls["app_call"] += 1
        calls["dev"].append(dict(dev))
        return _call_resp(tag=f"call{calls['app_call']}"), {}

    responses = [
        _fail(new=_challenge(no="2", tag="t2")),
        {"code": 1, "msg": "验证成功"},
    ]

    def fake_solve(ch, **kw):
        calls["solve"].append(ch)
        calls["dev"].append(dict(kw.get("device") or {}))
        return SimpleNamespace(response=responses.pop(0), type=ch.type,
                               solution={}, d_len=0, page={},
                               public=lambda **_k: {})

    monkeypatch.setattr(api, "app_call", fake_app_call)
    monkeypatch.setattr(flow, "solve_challenge", fake_solve)
    monkeypatch.setattr(login572, "captcha_dss", lambda *_a: "1080,2400,3.0")
    monkeypatch.setattr(login572, "hardware_hint", lambda *_a: "hint")
    monkeypatch.setattr(login572, "headers_for", lambda *_a, **_k: {"User-Agent": "ua"})
    monkeypatch.setattr(login572, "captcha_runs_dir", lambda: tmp_path)
    monkeypatch.setattr(login572, "_profile_required", lambda *_a: "sd865")
    ident = {"uuid": "u" * 32, "sk": "sk-x", "device_trait": "KB2000",
             "device_brand": "OnePlus"}
    out = login572.solve_485(
        "sid-abc", ident,
        {"soc": "SM8250", "ram_gb": 12, "android_version": "14",
         "build_id": "UKQ1.230924.001"},
        vlm_config=SimpleNamespace(configured=False))
    assert out["ok"] is True
    assert calls["app_call"] == 1
    assert len(calls["solve"]) == 2
    assert calls["solve"][1].no == "2"
    for dev in calls["dev"]:
        assert dev["bav"] == "5.72.0"
        assert dev["dss"] == "1080,2400,3.0"


def test_business_verify_ua_matches_call(monkeypatch, tmp_path):
    """app_verify 与 app_call 必须同 UA（同会话同设备），不能回退 KB2000。"""
    guard, calls = _setup(monkeypatch, tmp_path, [
        {"code": 1, "msg": "验证成功"},
    ])
    out = guard.solve_business_485(dict(_BODY), sk="sk-x", ua="ua-test")
    assert out["ok"] is True
    kw = calls["solve_kw"][0]
    assert kw["ua"] == "ua-test"
    assert kw["device"]["app_ua"] == "ua-test"


def test_identity_fills_device_fields_from_profile(monkeypatch, tmp_path):
    """session.json 缺机型字段时用画像补齐，android_ua(st) 不能 KeyError。"""
    import login572
    from backend import captcha_guard

    prof = {"device_trait": "Pixel 8", "device_brand": "Google",
            "android_version": "14", "build_id": "AP2A.240905.003",
            "soc": "Tensor G3", "ram_gb": 8}
    pf = tmp_path / "device_profile.json"
    pf.write_text(json.dumps(prof), encoding="utf-8")
    sf = tmp_path / "session.json"
    sf.write_text(json.dumps({"uuid": "u" * 32}), encoding="utf-8")
    monkeypatch.setattr(captcha_guard, "profile_file", lambda: str(pf))
    monkeypatch.setattr(captcha_guard, "session_file", lambda: str(sf))
    st, p2 = captcha_guard._identity()
    assert st["device_trait"] == "Pixel 8"
    ua = login572.android_ua(st)
    assert "Pixel 8 Build/AP2A.240905.003" in ua
