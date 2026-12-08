"""验证码浏览器指纹按机型独立计算的回归（全 mock，不出网）。

设备身份从 25 台真机 catalog 随机生成，navigator/WebGL/屏幕参数必须
跟随当前画像，不能全部写死 KB2000 的像素/GPU/内存。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for p in (str(ROOT), str(ROOT.parent / "code")):
    if p not in sys.path:
        sys.path.insert(0, p)


def test_env_shim_kb2000_keeps_proven_baseline():
    from captcha.page import _env_shim

    js = _env_shim({"dme": "KB2000", "soc": "SM8250", "ram_gb": 12})
    assert '"Adreno (TM) 640"' in js  # 实弹成功样本 renderer
    assert '"Qualcomm"' in js
    assert "return 8;" in js  # 12GB -> Chrome deviceMemory 上限桶 8
    # screen 不覆写：WebView 的 screen.width 本来就是 CSS 像素，
    # Playwright viewport 已给出正确值，物理像素覆写反而穿帮。
    assert "defineProperty(screen" not in js


def test_env_shim_per_device_gpu():
    from captcha.page import _env_shim

    cases = [
        ({"dme": "PJD110", "soc": "SM8650", "ram_gb": 16},
         '"Qualcomm"', '"Adreno (TM) 750"'),
        ({"dme": "SM-S9210", "soc": "SM8650", "ram_gb": 8},
         '"Qualcomm"', '"Adreno (TM) 750"'),
        ({"dme": "PHZ110", "soc": "MT6989", "ram_gb": 12},
         '"ARM"', '"Immortalis-G720 MC12"'),
        ({"dme": "ALN-AL00", "soc": "Kirin9000s", "ram_gb": 12},
         '"Huawei"', '"Maleoon 910"'),
        ({"dme": "SM-A5560", "soc": "Exynos1480", "ram_gb": 8},
         '"Samsung"', '"Xclipse 530"'),
        ({"dme": "Pixel 8", "soc": "Tensor G3", "ram_gb": 8},
         '"ARM"', '"Mali-G715"'),
    ]
    for info, vendor, renderer in cases:
        js = _env_shim(info)
        assert vendor in js and renderer in js, info
        assert '"Adreno (TM) 640"' not in js, info  # 不能再用 KB2000 的 GPU


def test_device_memory_buckets():
    from captcha.page import _device_memory_gb

    assert _device_memory_gb({"ram_gb": 12}) == 8
    assert _device_memory_gb({"ram_gb": 3}) == 2
    assert _device_memory_gb({"ram_gb": 1.5}) == 1
    assert _device_memory_gb({}) == 8


def test_captcha_dss_per_device_density():
    """只有 KB2000 有实弹基线，其它机型按各自画像密度独立计算。"""
    import login572

    pjd = {"device_trait": "PJD110", "screen_width": 1440,
           "screen_height": 3168, "screen_dpi": 560, "screen_density": 3.5}
    assert login572.captcha_dss(pjd) == "1440,3168,3.5"
    s21 = {"device_trait": "SM-S9210", "screen_width": 1080,
           "screen_height": 2340, "screen_dpi": 450, "screen_density": 2.812}
    assert login572.captcha_dss(s21) == "1080,2340,2.812"


def test_profile_device_hints_only_profile_fields():
    import login572

    prof = {"device_trait": "Pixel 8", "soc": "Tensor G3", "ram_gb": 8,
            "screen_width": 1080, "screen_height": 2400, "screen_dpi": 420,
            "screen_density": 2.625, "android_version": "14",
            "build_id": "AP1A.240405.002", "uuid": "u" * 32, "sk": "secret"}
    hints = login572.profile_device_hints(prof)
    assert hints["soc"] == "Tensor G3" and hints["ram_gb"] == 8
    assert hints["build_id"] == "AP1A.240405.002"
    assert "uuid" not in hints and "sk" not in hints


def test_profile_device_hints_missing_fields_raise():
    """soc/ram/系统版本/build_id 缺失必须报错，不允许浏览器侧回退默认。"""
    import pytest
    import login572

    with pytest.raises(ValueError):
        login572.profile_device_hints({"device_trait": "Pixel 8"})


def test_hints_not_leaked_to_verify_plaintext():
    """画像透传字段只用于浏览器侧，app_verify 明文按白名单取字段。"""
    from captcha.track import build_click_verify_plaintext
    import login572

    dev = {"dme": "Pixel 8", "dbra": "Google", "dss": "1080,2400,2.625",
           "bav": "5.72.0", "dhw": "google", "iaid": "u" * 32}
    dev.update(login572.profile_device_hints(
        {"soc": "Tensor G3", "ram_gb": 8, "android_version": "14",
         "build_id": "AP1A.240405.002"}))
    pt = build_click_verify_plaintext("sid", "sk", "d", {}, device=dev)
    assert "soc" not in pt and "ram_gb" not in pt and "build_id" not in pt


def test_no_kb2000_fallback_anywhere():
    """设备字段缺失必须报错，严禁静默回退写死的 KB2000。"""
    import pytest
    from captcha.constants import app_ua_for_device, webview_ua_for_device
    from captcha.track import _app_verify_device
    from captcha.offline_d import build_env_data
    from captcha.flow import _viewport_for_device

    with pytest.raises(ValueError):
        app_ua_for_device({})
    with pytest.raises(ValueError):
        webview_ua_for_device({"dme": "Pixel 8"})  # 缺 android/build
    with pytest.raises(ValueError):
        _app_verify_device({"dme": "Pixel 8", "dbra": "Google"})
    with pytest.raises(ValueError):
        _app_verify_device(None)
    with pytest.raises(ValueError):
        build_env_data(ua="", width=384, height=832, dpr=2.812)
    with pytest.raises(ValueError):
        _viewport_for_device({})
    # 显式给了画像就正常生成，且不含 KB2000
    ua = app_ua_for_device({"dme": "Pixel 8", "android_version": "14",
                            "build_id": "AP2A.240905.003"})
    assert "Pixel 8" in ua and "KB2000" not in ua


def test_verify_device_uses_given_profile_not_placeholder():
    """app_verify 明文的设备字段全部来自传入画像，无 KB2000 占位值。"""
    from captcha.track import _app_verify_device

    dev = {"dme": "SM-S9210", "dbra": "samsung", "dss": "1080,2340,2.812",
           "bav": "5.72.0", "dhw": "qcom", "iaid": "f" * 32}
    out = _app_verify_device(dev)
    assert out["dme"] == "SM-S9210" and out["dbra"] == "samsung"
    assert out["dss"] == "1080,2340,2.812" and out["iaid"] == "f" * 32
    assert "KB2000" not in json.dumps(out)


def test_webview_ua_follows_profile():
    from captcha.constants import webview_ua_for_device

    ua = webview_ua_for_device({"dme": "Pixel 8", "android_version": "14",
                                "build_id": "AP1A.240405.002"})
    assert "Pixel 8 Build/AP1A.240405.002" in ua
    assert "KB2000" not in ua


def test_run_page_passes_device_info(monkeypatch):
    """solve_challenge 的设备信息必须透传到 CaptchaPage（页面指纹同源）。"""
    import captcha.flow as flow
    from captcha.models import parse_challenge

    seen = {}

    class FakePage:
        def __init__(self, **kw):
            seen.update(kw)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def open_challenge(self, *a):
            pass

        def drag_slide(self, gap, **kw):
            from captcha.page import PageDragResult
            track = [{"t": 0, "x": 0.0, "y": 0.0},
                     {"t": 60, "x": 50.0, "y": 0.0},
                     {"t": 120, "x": 100.0, "y": 0.0}]
            return PageDragResult(d="d", track=track, start_x=0.0, start_y=0.0,
                                  end_x=1.0, end_y=0.0, dist=1.0,
                                  dsf=3.0, xys=None, payload=None)

    monkeypatch.setattr(flow, "CaptchaPage", FakePage)
    monkeypatch.setattr(flow, "find_gap", lambda *a: (100.0, 0.9, None))
    monkeypatch.setattr(flow, "piece_alpha_offset", lambda *a: 0.0)
    tiny = ("data:image/webp;base64,aGk=")
    ch = parse_challenge({"sessionId": "s", "no": "1", "type": "0",
                          "bgImage": tiny, "image": tiny})
    dev = {"dme": "SM-S9210", "dbra": "samsung", "dss": "1080,2340,2.812",
           "bav": "5.72.0", "dhw": "qcom", "iaid": "u" * 32,
           "soc": "SM8650", "ram_gb": 8,
           "android_version": "14", "build_id": "UP1A.231005.007"}
    flow.solve_challenge(ch, sk="sk", device=dev, submit=False)
    assert seen["device_info"]["soc"] == "SM8650"
    assert seen["viewport"] == (384, 832)


def test_verify_uses_same_ua_as_call(monkeypatch):
    """app_verify 必须与 app_call 同 UA，不能回退写死 KB2000 的 Dalvik UA。"""
    import captcha.flow as flow
    from captcha.models import parse_challenge

    seen = {}

    class FakePage:
        def __init__(self, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def open_challenge(self, *a):
            pass

        def drag_slide(self, gap, **kw):
            from captcha.page import PageDragResult
            track = [{"t": 0, "x": 0.0, "y": 0.0},
                     {"t": 60, "x": 50.0, "y": 0.0},
                     {"t": 120, "x": 100.0, "y": 0.0}]
            return PageDragResult(d="d", track=track, start_x=0.0, start_y=0.0,
                                  end_x=1.0, end_y=0.0, dist=1.0,
                                  dsf=3.0, xys=None, payload=None)

    def fake_verify(pt, sk, *, ua, transport):
        seen["ua"] = ua
        return {"code": 1, "msg": "验证成功"}, {}

    monkeypatch.setattr(flow, "CaptchaPage", FakePage)
    monkeypatch.setattr(flow, "find_gap", lambda *a: (100.0, 0.9, None))
    monkeypatch.setattr(flow, "piece_alpha_offset", lambda *a: 0.0)
    monkeypatch.setattr(flow, "app_verify", fake_verify)
    tiny = "data:image/webp;base64,aGk="
    ch = parse_challenge({"sessionId": "s", "no": "1", "type": "0",
                          "bgImage": tiny, "image": tiny})
    dev = {"dme": "Pixel 8", "dbra": "Google", "dss": "1080,2400,2.625",
           "bav": "5.72.0", "dhw": "google", "iaid": "u" * 32,
           "android_version": "14", "build_id": "AP2A.240905.003"}
    call_ua = "duapp/5.72.0(android;14)"
    flow.solve_challenge(ch, sk="sk", device=dev, submit=True, ua=call_ua)
    assert seen["ua"] == call_ua
    # 不传 ua 时也应跟随画像机型，而不是 KB2000。
    flow.solve_challenge(ch, sk="sk", device=dev, submit=True)
    assert "Pixel 8 Build/AP2A.240905.003" in seen["ua"]
    assert "KB2000" not in seen["ua"]


def test_offline_env_follows_device_when_page_data_missing(monkeypatch):
    """页面没吐 env 时，离线 d 的环境数据按当前设备生成，不回退 KB2000。"""
    import captcha.flow as flow
    from captcha.models import parse_challenge

    seen = {}

    class FakePage:
        def __init__(self, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def open_challenge(self, *a):
            pass

        def drag_slide(self, gap, **kw):
            from captcha.page import PageDragResult
            track = [{"t": 0, "x": 0.0, "y": 0.0},
                     {"t": 120, "x": 100.0, "y": 0.0}]
            return PageDragResult(
                d="d", track=track, start_x=0.0, start_y=0.0,
                end_x=1.0, end_y=0.0, dist=1.0, dsf=2.812,
                xys=None,
                payload={"x": 100, "xys": "t=0,e=s,x=0,y=0,s=0,p=1"})

    def fake_offline(payload, **kw):
        seen["env"] = json.loads(kw["data"])
        return "offline-d"

    monkeypatch.setattr(flow, "CaptchaPage", FakePage)
    monkeypatch.setattr(flow, "find_gap", lambda *a: (100.0, 0.9, None))
    monkeypatch.setattr(flow, "piece_alpha_offset", lambda *a: 0.0)
    monkeypatch.setattr(flow, "build_offline_d", fake_offline)
    tiny = "data:image/webp;base64,aGk="
    ch = parse_challenge({"sessionId": "s", "no": "1", "type": "0",
                          "bgImage": tiny, "image": tiny})
    dev = {"dme": "SM-S9210", "dbra": "samsung", "dss": "1080,2340,2.812",
           "bav": "5.72.0", "dhw": "qcom", "iaid": "u" * 32,
           "android_version": "14", "build_id": "UP1A.231005.007"}
    flow.solve_challenge(ch, sk="sk", device=dev, submit=False)
    env = seen["env"]
    assert env["dbw"] == 384 and env["dbh"] == 832  # SM-S9210 viewport
    assert env["dpr"] == 2.812
    assert "SM-S9210" in env["dua"] and "KB2000" not in env["dua"]
