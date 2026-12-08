
from __future__ import annotations



DEFAULT_PHONE = "13284546646"



DEFAULT_UUID = "152ccbca2a112f3b"
DEFAULT_OAID = (
    "F2B89E3D3C2E429AA5C5F71B30B35A93"
    "5c354605bc43b52e2a38b845b1f37b99"
)
DEFAULT_SHUMEIID_FINGERPRINT = (
    "aaea7ad2c1c35abbf9ac5b84b9f3fff3f1a0c4f1193f7cc0"
)
DEFAULT_SHUMEIID = "20260712191850" + DEFAULT_SHUMEIID_FINGERPRINT
DEFAULT_IPVX = "117.147.29.114"
DEFAULT_GUEST_JWT = (
    "Bearer eyJhbGciOiJSUzI1NiJ9."
    "eyJpYXQiOjE3ODk5OTM0MzIsImV4cCI6MTgyMTUyOTQzMiwiaXNzIjoiMTUyY2NiY2EyYTExMmYzYiIsInN1YiI6IjE1MjJjYmNhMmExMTJmM2IiLCJ1dWlkIjoiMTUyY2NiY2EyYTExMmYzYiIsInVzZXJJZCI6Mjg5MjI5OTUzMiwidXNlck5hbWUiOiLlvpfniallci1EM0M0WTZQNCIsImlzR3Vlc3QiOnRydWV9."
    "eY_h5pSIb3qYll-SM-1R-OGSyu_5rON4-7g2iCWcSkm4EELFggzpjc419L9Xsobpi1eEAXmj0wbqYr5Th_MJd556Dt3Oqg9VndWPL1fJE0BCB_Qk-j64rO_5zi_1-EwdWNrttCz03gnqdFV_qsXpOyOn2xjCDnu1ECdkbHSE3_9QXuiEgIf2ajjNV5RgBTHHg6WNGT8Wgzkyj0KRPGj84PSSqhY30QLAaL5LQemuvvqP5jkrScQADLjmcURs8GkKE-hJPBo0z0LcW6CMZDXo3c5PdcnCcxmTkkjIwtxilwP7aSdHlW8GTvC9JBKw7peITTF3p33BFg4WM_L2ruhpTA"
)

BASE_URL = "https://app.dewu.com"
SEND_CAPTCHA_PATH = "/api/v1/app/user/ice/user/sendCaptcha"
APP_CALL_PATH = "/api/app/risk-stone-captcha/captcha/app_call"
APP_VERIFY_PATH = "/api/app/risk-stone-captcha/captcha/app_verify"
CAPTCHA_PAGE_URL = "https://davstatic.dewu.com/captcha.html"

APP_VERSION = "5.83.0"
CAPTCHA_SDK_VERSION = "1.3.1.250613"
SLIDE_IMG_W = 260
SLIDE_IMG_H = 160

# 机型字段一律来自当前设备画像，缺失即报错；
# 严禁静默回退 KB2000——回退出来的设备与 app_call/业务请求自相矛盾，
# 比直接失败更糟（会被风控判「校验失败」）。


def _device_model_android_build(dev: dict) -> tuple[str, str, str]:
    model = str(dev.get("dme") or dev.get("device_trait") or "").strip()
    android = str(dev.get("android_version") or "").strip()
    build_id = str(dev.get("build_id") or "").strip()
    missing = [k for k, v in (("dme/device_trait", model),
                              ("android_version", android),
                              ("build_id", build_id)) if not v]
    if missing:
        raise ValueError(
            "captcha 设备信息缺少 %s：请传入完整设备画像，"
            "不允许回退写死的 KB2000" % ", ".join(missing))
    return model, android, build_id


def app_ua_for_device(device: dict | None = None) -> str:
    dev = device or {}
    explicit = str(dev.get("app_ua") or "").strip()
    if explicit:
        return explicit
    model, android, build_id = _device_model_android_build(dev)
    return f"Dalvik/2.1.0 (Linux; U; Android {android}; {model} Build/{build_id})"


def webview_ua_for_device(device: dict | None = None) -> str:
    dev = device or {}
    explicit = str(dev.get("webview_ua") or "").strip()
    if explicit:
        return explicit
    model, android, build_id = _device_model_android_build(dev)
    return (
        f"Mozilla/5.0 (Linux; Android {android}; {model} Build/{build_id}; wv) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 "
        "Chrome/74.0.3729.185 Mobile Safari/537.36"
    )

CAPTCHA_TYPES = {
    0: "横向滑块",
    1: "横向滑块",
    2: "旋转题",
    3: "顺序点选",
    4: "全选图片",
    5: "识别拖动题",
    6: "排序题",
}
SUPPORTED_TYPES = frozenset({0, 1, 2, 3, 5})

# 仅协议常量可给默认值；设备身份字段（dss/bav/dme/dbra/dhw/iaid）
# 必须由调用方按当前画像传入，缺失即报错，不回退 KB2000。
DEVICE_PLACEHOLDER = {
    "a": "1",
    "bcn": "dewu",
    "dss": "",
    "bav": "",
    "bcv": CAPTCHA_SDK_VERSION,
    "webp": "1",
    "dme": "",
    "dbra": "",
    "nabi": "arm64-v8a",
    "dhw": "",
    "dsb": "4296",
    "iaid": "",
    "mf": "3,1,0,0",
    "lism": "0",
    "lisr": "0",
    "lish": "0",
    "bssm": "",
    "dtu": "myapp",
    "lang": "zh",
    "platform": "android",
    "dbs_prefix": "100,4356,334,5,2",
}

