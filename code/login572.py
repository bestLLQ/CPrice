#!/usr/bin/env python3
"""得物 5.72.0 短信登录（版本对齐 5.72，不复用 6.3 登录）。

流程：
  send    POST /api/v1/app/user/ice/user/sendCaptcha?newSign=<sign>
          明文 URL-encoded，信封加密，sks 1,adwx
  485     自动 app_call -> 识别（type5 走 DeepSeek）-> app_verify -> 重发短信
  submit  POST /api/v1/app/user_core/users/unionLogin
          明文 JSON，sks 0,adw2，带 rtk 头

用法：
  python login572.py send   --phone 13283896007
  python login572.py submit --phone 13283896007 --code 6048
  可选 --profile/--state 指定设备画像与登录态缓存。
"""
import argparse
import base64
import gzip
import json
import logging
import os
import re
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
# Dev layout: getMoney/5.72.0/code -> repo root is two levels up.
# Frozen layout: <app>/code572 -> repo root does not exist; SDK is optional.
_REPO = HERE.parent.parent
ROOT = _REPO if (_REPO / "5.72.0").is_dir() else Path(os.environ.get("DEWU_REPO_ROOT") or _REPO)
SDK = ROOT / "6.3.0" / "dist" / "dewu_sdk_630"
for p in (str(HERE), str(SDK)):
    if os.path.isdir(p) and p not in sys.path:
        sys.path.insert(0, p)
if SDK.is_dir():
    os.environ.setdefault("SZ_RT_DUMP", str(SDK / "data" / "runtime_dump"))

from Crypto.Cipher import AES  # noqa: E402
from Crypto.Util.Padding import pad  # noqa: E402

from dewu572.crypto.envelope import b64url_enc  # noqa: E402
from dewu572.crypto.resp import decrypt_response  # noqa: E402
from dewu572.crypto.sign import NEWSIGN_KEY, make_new_sign  # noqa: E402
from dewu572.device import new_adi, new_ltk, new_shumeiid, new_skc  # noqa: E402
from dewu572.native import encrypt, x32_suffix  # noqa: E402

logger = logging.getLogger("cprice.captcha.login")

BASE = "https://app.dewu.com"
SEND_PATH = "/api/v1/app/user/ice/user/sendCaptcha"
LOGIN_PATH = "/api/v1/app/user_core/users/unionLogin"


def default_data_dir():
    """Where the desktop app keeps device_profile.json / session.json."""
    env = (os.environ.get("CPRICE_DATA_DIR") or "").strip()
    if env:
        return Path(env)
    try:
        from platformdirs import user_data_dir
        return Path(user_data_dir("CPrice", "CPrice"))
    except Exception:
        return ROOT / "5.72.0" / "device"


VERSION = "5.72.0"
APP_BUILD = "5.72.0.10"
# captcha 过码 bav 必须与业务版本一致（5.72.0），不能走 5.83.0，
# 否则与业务请求签名/设备指纹版本不一致会被风控拦截。
CAPTCHA_BAV = VERSION
# 已实弹验证的 captcha dss 基线（真机抓包值），按机型逐台维护：
# KB2000 是唯一有全链路成功样本的机型（dss=3.0 -> viewport 360x800）。
# 其余机型没有实测样本，一律用各自画像的 screen_width/height/density
# 独立计算 dss（见 captcha_screen），不套用 KB2000 的像素/密度。
# 新机型实弹验证通过后再往这张表里加基线。
CAPTCHA_DSS_BASELINE = {"KB2000": "1080,2400,3.0"}
USERNAME_KEY = b"mobile0123456789"
ALT = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"


# ---------------- 设备 / 登录态 ----------------

def load_profile(path):
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    for k in ("uuid", "oaid", "shumeiid_fingerprint", "sk"):
        if not d.get(k):
            raise SystemExit("device_profile 缺少 %s" % k)
    return d


def load_state(path):
    p = Path(path)
    if not p.is_file():
        return {}
    try:
        state = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def header_value(headers, *names):
    """Return a response header case-insensitively, joining repeats for cookies."""
    wanted = {str(name).lower() for name in names}
    items = headers.items() if hasattr(headers, "items") else (headers or [])
    for key, value in items:
        if str(key).lower() not in wanted:
            continue
        if isinstance(value, (list, tuple)):
            return ", ".join(str(item) for item in value)
        return str(value or "")
    return ""


def cookie_value(headers, name):
    """Extract a cookie value from one or more ``Set-Cookie`` header values."""
    cookies = header_value(headers, "Set-Cookie", "set-cookie")
    match = re.search(
        r"(?:^|[;,])\s*" + re.escape(name) + r"=([^;,\s]+)",
        cookies,
        re.IGNORECASE,
    )
    if not match:
        return ""
    return urllib.parse.unquote(match.group(1).strip("\"'"))


def save_state(path, st):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass


def _profile_required(profile, key):
    value = profile.get(key)
    if value is None or str(value).strip() == "":
        raise ValueError(f"设备画像缺少 {key}，请点击“重建设备身份”重新生成")
    return value


def hardware_hint(soc):
    """Map the catalog SoC / platform string to Dewu's ``dhw`` hint."""
    name = str(soc or "").strip().lower()
    if name.startswith(("sm", "msm", "sdm", "snapdragon", "qualcomm")):
        return "qcom"
    if name.startswith(("mt", "dimensity")):
        return "mtk"
    if name.startswith("exynos"):
        return "exynos"
    if name.startswith(("tensor", "google")):
        return "google"
    if name.startswith("kirin"):
        return "kirin"
    return ""


def captcha_screen(profile):
    """Return ``dss`` (w,h,density) for the captcha SDK from a profile."""
    for key in ("screen_width", "screen_height", "screen_dpi"):
        value = profile.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            raise ValueError(f"设备画像缺少 {key}，请点击“重建设备身份”重新生成")
    density = profile.get("screen_density")
    if isinstance(density, bool) or not isinstance(density, (int, float)):
        density = round(float(profile["screen_dpi"]) / 160.0, 3)
    return "%d,%d,%s" % (
        int(profile["screen_width"]), int(profile["screen_height"]), density)


def captcha_dss(profile):
    """captcha 专用 dss：优先实弹验证基线，未实测机型回退画像密度。"""
    baseline = CAPTCHA_DSS_BASELINE.get(str(profile.get("device_trait") or ""))
    if baseline:
        return baseline
    return captcha_screen(profile)


def profile_device_hints(profile):
    """从设备画像抽取按机型独立计算的硬件指纹字段。

    只用于浏览器侧（webview UA / navigator / WebGL / screen）；
    app_call / app_verify 的明文按白名单取字段，这些额外键不会外发。
    soc/ram/机型/系统版本/build_id 必填：缺失直接报错，
    不允许静默回退 KB2000 的 GPU/内存/UA。
    """
    hints = {}
    for key in ("soc", "ram_gb", "android_version", "build_id"):
        hints[key] = _profile_required(profile, key)
    for key in ("screen_width", "screen_height", "screen_dpi", "screen_density"):
        value = profile.get(key)
        if value not in (None, ""):
            hints[key] = value
    return hints


def new_identity(profile):
    uuid = profile["uuid"]
    oaid = profile["oaid"]
    fp = profile["shumeiid_fingerprint"]
    edk = bytes(b ^ 0x08 for b in (
        ("duimei=&duuuid=%s&oaid=%s" % (uuid, oaid)).encode()
    )).hex().upper()
    suffix = "".join(secrets.choice(ALT) for _ in range(6))
    return {
        "uuid": uuid,
        "oaid": oaid,
        "sk": profile["sk"],
        # Reuse the install-local Shumei id (timestamp + fingerprint) so the
        # device stays stable across restarts instead of getting a new ts.
        "shumeiid": str(profile.get("shumeiid") or new_shumeiid(fp)),
        "skc": new_skc(21),
        "ltk_suffix": suffix,
        "adi": new_adi(),
        "edk": edk,
        "device_trait": _profile_required(profile, "device_trait"),
        "device_brand": _profile_required(profile, "device_brand"),
        "android_version": str(_profile_required(profile, "android_version")),
        "build_id": _profile_required(profile, "build_id"),
    }


def android_ua(ident):
    return "Dalvik/2.1.0 (Linux; U; Android %s; %s Build/%s)/duapp/5.72.0(android;%s)" % (
        ident["android_version"], ident["device_trait"], ident["build_id"],
        ident["android_version"])


def headers_for(ident, ts, sks, login_token="", rtk=False):
    h = {
        "ltk": new_ltk(ident["ltk_suffix"]),
        "app_build": APP_BUILD,
        "cookieToken": login_token,
        "webua": android_ua(ident),
        "duplatform": "android",
        "appId": "duapp",
        "duchannel": "myapp",
        "humeChannel": "",
        "duv": VERSION,
        "duloginToken": login_token,
        "dudeviceTrait": ident["device_trait"],
        "dudeviceBrand": ident["device_brand"],
        "timestamp": ts,
        "shumeiid": ident["shumeiid"],
        "User-Agent": "duapp/5.72.0(android;%s)" % ident["android_version"],
        "isRoot": "0", "emu": "0", "isProxy": "0",
        "SK": ident["sk"],
        "edk": ident["edk"],
        "dps": "1", "sks": sks,
        "skc": ident["skc"],
        "adi": ident["adi"],
    }
    if rtk:
        h["rtk"] = "".join(secrets.choice(ALT) for _ in range(28))
    return h


# ---------------- HTTP ----------------

def http_post(path, headers, body, content_type, timeout=25):
    headers = dict(headers)
    headers["Content-Type"] = content_type
    data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
    headers["Content-Length"] = str(len(data))
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method="POST")
    try:
        resp = urllib.request.urlopen(req, timeout=timeout)
        status, raw, rh = resp.status, resp.read(), _response_headers(resp.headers)
    except urllib.error.HTTPError as exc:
        status, raw, rh = exc.code, exc.read(), _response_headers(exc.headers)
    if raw[:2] == b"\x1f\x8b":
        try:
            raw = gzip.decompress(raw)
        except OSError:
            pass
    try:
        obj = json.loads(raw)
    except Exception:
        obj = {"raw": raw.decode(errors="replace")}
    if isinstance(obj, dict) and isinstance(obj.get("data"), str) and len(obj["data"]) > 64:
        try:
            dec, _kind = decrypt_response(raw)
            if isinstance(dec, (dict, list)):
                obj = dec
            elif isinstance(dec, bytes):
                try:
                    obj = json.loads(dec)
                except Exception:
                    obj = {"raw": dec.decode(errors="replace"), "_kind": _kind}
        except Exception as exc:
            obj = {"raw": raw.decode(errors="replace"), "_decrypt_error": str(exc)}
    if not isinstance(obj, dict):
        obj = {"raw": repr(obj)}
    try:
        from dewu572.banned import check_banned
        check_banned(obj)
    except ImportError:
        pass
    if os.environ.get("DEWU_LOGIN_DEBUG"):
        Path("/tmp/dewu_login_raw.json").write_bytes(raw)
    return status, obj, rh


def _response_headers(headers):
    """Convert urllib headers to a dict without dropping repeated fields.

    ``dict(HTTPMessage)`` keeps only one ``Set-Cookie`` entry.  Dewu login
    responds with several cookies on some accounts, and ``duToken`` may not be
    the first one, so repeated headers are retained as a list instead.
    """
    out = {}
    canonical = {}
    if headers is None:
        return out
    items = headers.items() if hasattr(headers, "items") else headers
    for key, value in items:
        name = str(key)
        lowered = name.lower()
        actual = canonical.get(lowered)
        text = str(value)
        if actual is None:
            canonical[lowered] = name
            out[name] = text
        else:
            current = out[actual]
            if isinstance(current, list):
                current.append(text)
            else:
                out[actual] = [current, text]
    return out


def envelope_raw(plaintext):
    eu = _uuid4()
    raw = encrypt(plaintext, os.urandom(16))
    md5hex = _md5(raw + x32_suffix(eu)).hexdigest().upper()
    meta = ("param\x1f%s\x1eversion\x1f1\x1eplatform\x1fandroid\x1eec\x1f1" % eu).encode()
    data = b64url_enc(md5hex.encode() + b"." + base64.b64encode(meta) + b"." + raw)
    return {"data": data}


def _uuid4():
    import uuid
    return str(uuid.uuid4())


def _md5(b):
    import hashlib
    return hashlib.md5(b)


def make_password(plain):
    import hashlib
    return hashlib.md5((plain + "du").encode()).hexdigest()


def make_user_name(phone):
    return AES.new(USERNAME_KEY, AES.MODE_ECB).encrypt(
        pad(phone.encode(), 16)).hex() + "_1"


def _concat(fields):
    return "".join(k + ("" if fields[k] == "" else str(fields[k]))
                   for k in sorted(fields) if fields[k] is not None)


# ---------------- 发送验证码 ----------------

def send_captcha(ident, phone, cc=86):
    ts = str(int(time.time() * 1000))
    user = make_user_name(phone)
    sign = make_new_sign(_concat({
        "cipherParam": "mobile", "countryCode": str(cc), "loginToken": "",
        "mobile": user, "msgType": "0", "platform": "android",
        "riskTypeId": "1", "timestamp": ts, "typeId": "1",
        "uuid": ident["uuid"], "v": VERSION,
    }))
    plain = ("msgType=0&typeId=1&riskTypeId=1&mobile=%s&countryCode=%s"
             "&cipherParam=mobile&sign=%s" % (user, cc, sign))
    body = urllib.parse.urlencode(envelope_raw(plain.encode())).encode()
    headers = headers_for(ident, ts, "1,adwx")
    return http_post(SEND_PATH + "?newSign=" + sign, headers, body,
                     "application/x-www-form-urlencoded; charset=utf-8")


# ---------------- 485 -> 验证码 ----------------

def captcha_runs_dir():
    """Writable directory for captcha snapshots (works in frozen apps)."""
    env = (os.environ.get("DEWU_CAPTCHA_RUNS") or "").strip()
    if env:
        return Path(env)
    dev = ROOT / "5.72.0" / "code" / "captcha_runs"
    try:
        dev.mkdir(parents=True, exist_ok=True)
        if os.access(dev, os.W_OK):
            return dev
    except Exception:
        pass
    import tempfile
    d = Path(tempfile.gettempdir()) / "dewu_captcha_runs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def solve_485(sid, ident, ident_profile, vlm_config=None, vlm_mode="auto"):
    try:
        from captcha.api import app_call
        from captcha.flow import solve_challenge
        from captcha.models import parse_challenge, verify_succeeded
        from captcha.vlm import VlmConfig, local_config_path
    except Exception as exc:
        raise RuntimeError(
            "缺少验证码组件 captcha（可选依赖：pip install playwright "
            "&& python -m playwright install chromium）"
        ) from exc

    soc = str(_profile_required(ident_profile, "soc"))
    dev = {
        "a": "1", "bcn": "dewu", "dss": captcha_dss(ident_profile),
        "bav": CAPTCHA_BAV, "bcv": "1.3.1.250613", "webp": "1",
        "dme": ident["device_trait"], "dbra": ident["device_brand"],
        "nabi": "arm64-v8a", "dhw": hardware_hint(soc), "dsb": "4296",
        "iaid": ident["uuid"], "mf": "3,1,0,0",
        "lism": "0", "lisr": "0", "lish": "0", "bssm": "",
        "dtu": "myapp", "lang": "zh", "platform": "android",
    }
    # 按当前画像机型独立计算浏览器指纹（GPU/内存/UA），不再写死 KB2000。
    dev.update(profile_device_hints(ident_profile))
    from captcha.errors import CaptchaError, ChallengeExpired
    from captcha.models import unwrap_response

    ua = headers_for(ident, "", "1,adwx")["User-Agent"]
    # app_call 与 app_verify 同 UA，避免会话内 UA 漂移被风控识别。
    dev["app_ua"] = ua

    def _fetch():
        resp, _info = app_call(sid, ident["sk"], dev, type_value="0", ua=ua)
        if resp.get("code") != 1:
            logger.warning("登录 485 app_call 失败: %s",
                           json.dumps(resp, ensure_ascii=False)[:200])
        return resp

    resp = _fetch()
    if resp.get("code") != 1:
        return {"ok": False, "resp": resp}
    if vlm_config is None:
        path = local_config_path()
        vlm_config = VlmConfig.from_env(config_path=path if path.is_file() else None)
    base = captcha_runs_dir() / ("login_" + time.strftime("%H%M%S"))
    vr, ctype = {}, None
    # 实测：每个会话第一次 app_verify 固定回「请求异常，请重新校验」并下发新题，
    # 需在同一 session 内继续作答，固定最多 3 次。
    for attempt in range(1, 4):
        try:
            ch = parse_challenge(resp)
        except ChallengeExpired:
            logger.info("登录 485 题目已过期，重新拉题 (第%d/3次)", attempt)
            resp = _fetch()
            if resp.get("code") != 1:
                break
            continue
        ctype = ch.type
        workdir = base / f"a{attempt}"
        logger.info("登录 485 题型 type=%s(%s) 第%d/3次 bav=%s dss=%s",
                    ch.type, ch.type_name, attempt, dev["bav"], dev["dss"])
        result = solve_challenge(
            ch, sk=ident["sk"], device=dev, submit=True,
            workdir=workdir,
            vlm_mode=vlm_mode,
            vlm_config=vlm_config,
            ua=ua,
        )
        try:
            workdir.mkdir(parents=True, exist_ok=True)
            (workdir / "result.json").write_text(
                json.dumps(result.public(full_d=True), ensure_ascii=False,
                           indent=2), encoding="utf-8")
        except Exception as exc:
            logger.warning("登录 485 result.json 落盘失败: %s", exc)
        page = getattr(result, "page", None) or {}
        logger.info("登录 485 解答 type=%s solution=%s d_source=%s d_len=%s",
                    ch.type, json.dumps(result.solution, ensure_ascii=False),
                    page.get("d_source"), getattr(result, "d_len", None))
        vr = result.response or {}
        ok = verify_succeeded(vr)
        logger.info("登录 485 verify %s 第%d/3次 code=%s msg=%s",
                    "通过" if ok else "未通过", attempt, vr.get("code"), vr.get("msg"))
        if ok:
            return {"ok": True, "type": ctype, "verify": vr}
        msg = str(vr.get("msg") or "")
        if "存在异常" in msg:
            logger.warning("登录 485 触发风控话术（%s），停止重试", msg)
            break
        if vr.get("code") == 0 and ("过期" in msg or "expired" in msg.lower()):
            resp = _fetch()
            if resp.get("code") != 1:
                break
            continue
        try:
            nd = unwrap_response(vr)
        except CaptchaError:
            nd = None
        if isinstance(nd, dict) and (nd.get("bgImage") or nd.get("image")
                                     or nd.get("bgList")):
            logger.info("登录 485 服务端下发新题，同会话继续作答(no=%s)", nd.get("no"))
            nd.setdefault("sessionId", sid)
            resp = {"code": 1, "data": nd}
            continue
        break
    return {"ok": False, "type": ctype, "verify": vr}


def extract_sid(obj):
    d = obj.get("data") or {}
    if isinstance(d, dict):
        sid = d.get("sessionId") or d.get("sessionID")
        if sid:
            return sid
        inner = d.get("data")
        if isinstance(inner, dict):
            return inner.get("sessionId") or inner.get("sessionID")
    return ""


# ---------------- unionLogin ----------------

def union_login(ident, phone, code, cc=86):
    ts = str(int(time.time() * 1000))
    user = make_user_name(phone)
    sign = make_new_sign(_concat({
        "cipherParam": "userName", "code": code, "countryCode": str(cc),
        "loginToken": "", "platform": "android", "timestamp": ts,
        "type": "code", "userName": user, "uuid": ident["uuid"], "v": VERSION,
    }))
    plain = {
        "cipherParam": "userName", "code": code, "countryCode": cc,
        "loginToken": "", "newSign": sign, "platform": "android",
        "timestamp": ts, "type": "code", "userName": user, "v": VERSION,
    }
    headers = headers_for(ident, ts, "0,adw2", rtk=True)
    return http_post(LOGIN_PATH, headers, plain, "application/json; charset=utf-8")


def union_login_pwd(ident, phone, password_plain, cc=86):
    """密码登录：type=pwd，password=MD5(明文+'du')，不加密、不带 sks/skc/adi。"""
    ts = str(int(time.time() * 1000))
    user = make_user_name(phone)
    password = make_password(password_plain)
    sign = make_new_sign(_concat({
        "cipherParam": "userName", "countryCode": str(cc), "loginToken": "",
        "password": password, "platform": "android", "timestamp": ts,
        "type": "pwd", "userName": user, "uuid": ident["uuid"], "v": VERSION,
    }))
    plain = {
        "cipherParam": "userName", "countryCode": cc, "loginToken": "",
        "newSign": sign, "password": password, "platform": "android",
        "timestamp": ts, "type": "pwd", "userName": user, "v": VERSION,
    }
    headers = headers_for(ident, ts, "0,adw2")
    for k in ("sks", "skc", "adi"):
        headers.pop(k, None)
    headers["isProxy"] = "0"
    return http_post(LOGIN_PATH, headers, plain, "application/json; charset=utf-8")


def jwt_payload(token):
    t = token[7:] if token.lower().startswith("bearer ") else token
    try:
        p = t.split(".")[1]
        p += "=" * (-len(p) % 4)
        return json.loads(base64.urlsafe_b64decode(p))
    except Exception:
        return {}


# ---------------- CLI ----------------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=("send", "submit", "pwd"))
    ap.add_argument("--phone", default="")
    ap.add_argument("--password", default="")
    ap.add_argument("--account", help="account.json（[{phone,password}]）")
    ap.add_argument("--cc", type=int, default=86)
    ap.add_argument("--code", default="")
    data = default_data_dir()
    ap.add_argument("--profile", default=str(data / "device_profile.json"))
    ap.add_argument("--state", default=str(data / "login_state.json"))
    ap.add_argument("--out", default=str(data / "session.json"))
    ap.add_argument("--no-captcha", action="store_true", help="遇到 485 不自动过验证")
    ap.add_argument("--resend", action="store_true", help="485 通过后自动重发短信")
    a = ap.parse_args()

    if a.account:
        acc = json.loads(Path(a.account).read_text(encoding="utf-8"))
        rec = acc[0] if isinstance(acc, list) else acc
        a.phone = a.phone or str(rec.get("phone") or "").strip()
        a.password = a.password or str(rec.get("password") or "").strip()
    if not a.phone:
        raise SystemExit("缺少 --phone 或 --account")

    profile = load_profile(a.profile)
    st = load_state(a.state)
    if not st.get("identity"):
        st["identity"] = new_identity(profile)
    ident = st["identity"]
    st["phone"] = a.phone
    save_state(a.state, st)

    if a.action == "send":
        for attempt in (1, 2):
            status, obj, rh = send_captcha(ident, a.phone, a.cc)
            print("[send %d] http=%s code=%s msg=%s" % (attempt, status, obj.get("code"), obj.get("msg")))
            if status == 200 and obj.get("code") == 200:
                print("[+] 短信已发出，phone=%s" % a.phone)
                return 0
            sid = extract_sid(obj)
            if status == 485 and sid and not a.no_captcha:
                print("[485] sid=%s，尝试自动过验证 ..." % sid[:20])
                res = solve_485(sid, ident, profile)
                print("[captcha] ok=%s type=%s verify=%s" % (
                    res.get("ok"), res.get("type"),
                    json.dumps(res.get("verify"), ensure_ascii=False)[:160]))
                if not res.get("ok"):
                    return 3
                continue
            print(json.dumps(obj, ensure_ascii=False)[:400])
            return 2
        return 2

    if a.action == "pwd":
        if not a.password:
            raise SystemExit("pwd 需要 --password 或 --account")
        status, obj, rh = union_login_pwd(ident, a.phone, a.password, a.cc)
    else:
        if not a.code:
            raise SystemExit("submit 需要 --code")
        status, obj, rh = union_login(ident, a.phone, a.code, a.cc)
    print("[login] http=%s code=%s msg=%s" % (status, obj.get("code"), obj.get("msg")))
    token = header_value(rh, "X-Auth-Token", "x-auth-token")
    data = obj.get("data") or {}
    login_token = ""
    if isinstance(data, dict):
        login_info = data.get("loginInfo") or {}
        if not isinstance(login_info, dict):
            login_info = {}
        login_token = (login_info.get("loginToken") or login_info.get("duToken")
                       or data.get("loginToken") or data.get("duToken") or "")
    if not login_token:
        login_token = cookie_value(rh, "duToken")
    if not token or not login_token:
        print(json.dumps(obj, ensure_ascii=False)[:500])
        return 4
    payload = jwt_payload(token)
    session = {
        "login_token": login_token,
        "x_auth_token": token if token.lower().startswith("bearer ") else "Bearer " + token,
        "uuid": ident["uuid"],
        "oaid": ident["oaid"],
        "sk": ident["sk"],
        "skc": ident["skc"],
        "adi_pool": [ident["adi"]],
        "adi_prefix_b64": _b64url_prefix(ident["adi"]),
        "ltk_suffix": ident["ltk_suffix"],
        "shumeiid": ident["shumeiid"],
        "user_id": payload.get("userId", 0),
        "user_name": payload.get("userName", ""),
        "jwt_exp": payload.get("exp", 0),
        "saved_at": int(time.time()),
        "login_version": VERSION,
    }
    Path(a.out).write_text(json.dumps(session, ensure_ascii=False, indent=2), encoding="utf-8")
    print("[+] 登录成功 user_id=%s uuid=%s" % (session["user_id"], session["uuid"]))
    print("[+] session -> %s" % a.out)
    return 0


def _b64url_prefix(adi):
    raw = base64.urlsafe_b64decode(adi + "=" * (-len(adi) % 4))
    return base64.urlsafe_b64encode(raw[:16]).decode().rstrip("=")


if __name__ == "__main__":
    sys.exit(main())
