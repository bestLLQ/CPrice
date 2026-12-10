"""5.72 HTTP 客户端：会话头 + newSign + 信封 + 响应解密。"""
import gzip
import json
import logging
import os
import shutil
import threading
import time
from dataclasses import dataclass, field

from .crypto.sign import sign_body, uuid_from_jwt
from .crypto.envelope import build_envelope
from .crypto.resp import decrypt_response

HOST = "https://app.dewu.com"

SKIP = {"host", "content-length", "accept-encoding", "connection", "content-type"}

# curl 的 -w 输出必须能和响应体区分开。放在最后并用 rfind 解析，
# 这样即使响应体里出现同名文本也不会误判。
_HTTP_CODE_MARK = "\n__CPRICE_HTTP_CODE__"

# Windows 上每次 subprocess 都会做一次 PATH 搜索；缓存 curl 绝对路径可省掉
# 每个请求的查找开销（100 个商品就是几百次）。
_CURL_BIN = shutil.which("curl") or "curl"

logger = logging.getLogger(__name__)


def _timing_enabled() -> bool:
    """分阶段耗时日志开关（CPRICE_DEBUG_TIMING=1）。

    Windows 上「请求巨慢」主要来自 PRF 加解密：Unicorn 被禁用时会退回
    纯 Python（1 KB 约 5 秒）。打开后 cprice.log 会直接给出
    encrypt / curl / decrypt 各段耗时，便于一眼定位瓶颈。
    """
    return os.environ.get("CPRICE_DEBUG_TIMING") == "1"


def jwt_payload(token: str) -> dict:
    """解析 X-Auth-Token 的 JWT payload（失败返回空 dict）。"""
    import base64
    try:
        t = token[7:] if token.lower().startswith("bearer ") else token
        payload = t.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001 - 坏 token 不应中断会话构造
        return {}


# 本机公网 IPv4 缓存（真机 5.72 请求头带 ipvx；按 proxy 分桶缓存 10 分钟，
# 切换代理或网络后自动刷新，避免 ipvx 与真实出口 IP 长期失配）。
_PUBLIC_IP_TTL = 600.0
_public_ip_cache: str = ""
_public_ip_probed = False  # 供单测 conftest.py 禁用真实外网探测
_public_ip_by_proxy: dict[str, tuple[float, str]] = {}
_IP_PROBE_URLS = (
    "https://api.ipify.org",
    "https://ifconfig.me/ip",
)


def _is_ipv4(text: str) -> bool:
    parts = text.split(".")
    return len(parts) == 4 and all(x.isdigit() and 0 <= int(x) <= 255 for x in parts)


def _probe_ipv4(proxy: str = "", timeout: int = 4) -> tuple[str, str]:
    """Return ``(ipv4, error_message)`` through *proxy* (or direct when empty)."""
    last_err = ""
    for url in _IP_PROBE_URLS:
        cmd = [_CURL_BIN, "-sS", "-4", "-m", str(timeout), url]
        if proxy:
            cmd[1:1] = ["-x", proxy]
        try:
            text, err = _curl_text_with_err(cmd, timeout=timeout + 3)
        except Exception as exc:  # noqa: BLE001
            last_err = str(exc)
            continue
        ip = (text or "").strip()
        if _is_ipv4(ip):
            return ip, ""
        last_err = err or f"非 IPv4 响应: {ip[:60]!r}"
    return "", last_err or "出口 IP 探测失败"


def _public_ipv4(proxy: str = "") -> str:
    if _public_ip_probed:
        return _public_ip_cache if isinstance(_public_ip_cache, str) else ""
    key = (proxy or "").strip()
    now = time.monotonic()
    cached = _public_ip_by_proxy.get(key)
    if cached and now - cached[0] < _PUBLIC_IP_TTL:
        return cached[1]
    ip, _err = _probe_ipv4(proxy=key, timeout=3)
    _public_ip_by_proxy[key] = (now, ip)
    if ip:
        logger.info("detected public ipv4 for ipvx header (proxy=%s): %s",
                    "on" if key else "direct", ip)
    return ip


def test_proxy(proxy: str = "") -> dict:
    """Test connectivity through *proxy* (or direct when empty) and return egress IPv4."""
    p = (proxy or "").strip()
    if p and "://" not in p:
        p = "http://" + p
    t0 = time.perf_counter()
    ip, err = _probe_ipv4(proxy=p, timeout=8)
    latency_ms = round((time.perf_counter() - t0) * 1000, 1)
    if ip:
        _public_ip_by_proxy[p] = (time.monotonic(), ip)
        return {
            "ok": True,
            "proxy": p,
            "ip": ip,
            "latency_ms": latency_ms,
            "msg": f"{'代理' if p else '直连'}可用，出口 IP：{ip}（{latency_ms} ms）",
        }
    return {
        "ok": False,
        "proxy": p,
        "ip": "",
        "latency_ms": latency_ms,
        "msg": f"{'代理' if p else '直连'}连接失败：{err}",
    }


def _curl_text_with_err(cmd: list, timeout: int = 6) -> tuple[str, str]:
    import subprocess
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(
            subprocess, "CREATE_NO_WINDOW", 0x08000000)
    r = subprocess.run(cmd, capture_output=True, timeout=timeout, **kwargs)
    out = (r.stdout or b"").decode("utf-8", "replace")
    err = (r.stderr or b"").decode("utf-8", "replace").strip()
    if r.returncode != 0:
        return "", err or f"curl exit code {r.returncode}"
    return out, ""


def _curl_text(cmd: list) -> str:
    out, _err = _curl_text_with_err(cmd, timeout=6)
    return out


def _atomic_write_json(path: str, obj: dict) -> None:
    tmp = str(path) + f".{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def load_headers(path: str) -> dict:
    raw = open(path, "rb").read().decode("latin1")
    head = raw.split("\r\n\r\n")[0]
    h = {}
    for line in head.split("\r\n")[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            h[k.strip()] = v.strip()
    return h


def failure_kind(status: int, obj) -> str:
    """把 HTTP/业务错误码归因为可操作的类别，避免把 403 一律当成封号。"""
    body = obj if isinstance(obj, dict) else {}
    code = str(body.get("code") if body.get("code") is not None else "")
    msg = str(body.get("msg") or body.get("message") or body.get("error") or "")
    try:
        http = int(status or 0)
    except (TypeError, ValueError):
        http = 0

    if http == 0:
        return "transport"
    if code == "485" or http == 485:
        return "captcha_required"
    if code == "BANNED" or "BANNED" in msg.upper():
        return "banned"
    if http == 401 or code == "401":
        return "auth_expired"
    if http == 429 or code == "429" or "频繁" in msg or "稍后" in msg:
        return "rate_limited"
    if http == 403 or code == "403":
        if "设备" in msg or "环境" in msg:
            return "device_rejected"
        return "forbidden"
    if http != 200:
        return "http_error"
    if code not in ("", "0", "200"):
        return "business_error"
    return ""


def failure_message(status: int, obj) -> str:
    """返回带 HTTP 状态和归因的中文错误信息，供后端直接展示。"""
    body = obj if isinstance(obj, dict) else {}
    code = body.get("code")
    msg = str(body.get("msg") or body.get("message") or "").strip()
    kind = failure_kind(status, body)
    detail = f"HTTP {status}" + (f" / code={code}" if code is not None else "")
    if msg:
        detail += f" / {msg}"
    hints = {
        "transport": "网络请求失败，请检查本机网络或代理",
        "captcha_required": "得物要求过码，请完成验证码后重试",
        "banned": "接口返回 BANNED，设备环境已被拒绝",
        "auth_expired": "登录已过期，请重新登录",
        "rate_limited": "请求过于频繁，已触发风控冷却，请 60~90 秒后再试",
        "device_rejected": "设备环境异常，请重建身份或重新登录",
        "forbidden": "403 是新设备身份无信誉的敏感端点风控（实测与参数无关、换 IP 无效）：新铸身份即使登录成功，搜索/详情等敏感接口默认 403，需社区浏览行为养号并经过天级时间才放行（老身份 KB2000 对照全 200）。不是参数错误，也不是账号被封；反复重试无益",
        "http_error": "上游接口返回异常状态",
        "business_error": "业务请求失败",
    }
    hint = hints.get(kind)
    return f"{detail}（{hint}）" if hint else detail


def _coerce_body(obj) -> dict:
    if isinstance(obj, dict):
        return obj
    if isinstance(obj, (bytes, bytearray)):
        text = bytes(obj).decode("utf-8", "replace").strip()
    else:
        text = str(obj or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass
    return {"msg": text[:500]}


class RequestPacer:
    """进程级请求节流器，所有 Session 实例共享。

    100 条商品补全时如果按 0.25s 连续发请求，会达到约 4 req/s，
    得物服务端会直接返回 403「请求已拒绝」。这里做两件事：
    1. 全进程任意两次上游请求至少间隔 ``CPRICE_MIN_REQUEST_INTERVAL`` 秒；
    2. 命中 403/429 后进入 ``CPRICE_403_COOLDOWN`` 秒冷却，再自动重试一次。
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._next_at = 0.0
        self._cooldown_until = 0.0
        self._interval_override: float | None = None

    @staticmethod
    def _env_float(name: str, default: float) -> float:
        try:
            return max(0.0, float(os.environ.get(name) or default))
        except (TypeError, ValueError):
            return default

    @property
    def interval(self) -> float:
        if self._interval_override is not None:
            return self._interval_override
        return self._env_float("CPRICE_MIN_REQUEST_INTERVAL", 1.2)

    def set_interval(self, seconds: float) -> None:
        """由后端按「请求间隔」设置统一节流，避免 sleep + PACER 双重等待。"""
        try:
            value = max(0.0, float(seconds))
        except (TypeError, ValueError):
            return
        with self._lock:
            self._interval_override = value

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            target = max(now, self._next_at, self._cooldown_until)
            self._next_at = target + self.interval
        delay = target - now
        if delay > 0:
            time.sleep(delay)

    def cool_down(self, seconds: float | None = None) -> float:
        sec = self._env_float("CPRICE_403_COOLDOWN", 75.0) if seconds is None else seconds
        with self._lock:
            self._cooldown_until = max(self._cooldown_until, time.monotonic() + sec)
        return sec

    def reset(self) -> None:
        with self._lock:
            self._next_at = 0.0
            self._cooldown_until = 0.0
            self._interval_override = None


PACER = RequestPacer()

# HTTP 403 时的设备恢复钩子（由 CPrice 后端注册）。
# 403 很可能来自 SK 与本机指纹不匹配；
# 钩子会重新铸造 SK 并返回给 Session 重试一次。
_device_recovery = None
_device_recovery_at = 0.0
DEVICE_RECOVERY_COOLDOWN = 300.0


def set_device_recovery(fn) -> None:
    """Register ``fn() -> new_sk`` used once per cool-down on HTTP 403."""
    global _device_recovery
    _device_recovery = fn


# HTTP/业务 485 时的验证码自动通过钩子（由 CPrice 后端注册）。
# 钩子拿到当前 Session 与 485 响应体，负责 app_call -> 识题 -> app_verify，
# 成功后返回 True，Session 会重放原业务请求。
_captcha_recovery = None
# 用户要求：每次请求最多自动过码并重试 3 次，防止风控放大。
CAPTCHA_MAX_ATTEMPTS = 3


def set_captcha_recovery(fn) -> None:
    """Register ``fn(session, body) -> bool`` used on code/HTTP 485."""
    global _captcha_recovery
    _captcha_recovery = fn


@dataclass
class Session:
    headers: dict = field(default_factory=dict)
    jwt_uuid: str = ""
    proxy: str = ""
    ltk_suffix: str = ""

    @classmethod
    def from_request_file(cls, path: str) -> "Session":
        h = load_headers(path)
        tok = h.get("X-Auth-Token") or h.get("x-auth-token") or ""
        return cls(headers=h, jwt_uuid=uuid_from_jwt(tok) if tok else "")

    @classmethod
    def from_device(cls, session_path: str, profile_path: str = None,
                    proxy: str = None) -> "Session":
        """用短信登录产物 session.json + device_profile.json 构造 5.72 会话。"""
        import os
        from .device import new_skc, new_ltk
        st = json.load(open(session_path, encoding="utf-8"))
        prof = {}
        if profile_path and os.path.exists(profile_path):
            prof = json.load(open(profile_path, encoding="utf-8"))
        def _required(key):
            value = str(prof.get(key) or "").strip()
            if not value:
                raise RuntimeError(
                    f"设备画像缺少 {key}，请点击“重建设备身份”重新生成"
                )
            return value

        model = _required("device_trait")
        brand = _required("device_brand")
        android = _required("android_version")
        build = _required("build_id")
        uuid = st["uuid"]
        oaid = st.get("oaid", "")
        edk = bytes(b ^ 0x08 for b in (
            ("duimei=&duuuid=%s&oaid=%s" % (uuid, oaid)).encode()
        )).hex().upper()
        token = st.get("x_auth_token") or ""
        login_token = st.get("login_token") or ""
        adi_pool = st.get("adi_pool") or [st.get("adi", "")]
        # 会话里保存的 skc 必须原样复用。真机抓包两种合法长度：
        # sks=0,adw2（明文通道）配 21 位会话常量；sks=1,adwx（加密通道）
        # 配 36 位。21/36 位都合法，绝不能重铸——2026-12-10 A/B 实测：
        # 服务端把 skc 内容与会话绑定，换新 skc 立刻 403，换回原值立刻 200。
        # 只有缺失或 42 位等旧副本坏格式才修复。
        skc = str(st.get("skc") or st.get("skc_signed") or "").strip()
        if len(skc) not in (21, 36):
            if skc:
                logger.warning(
                    "session skc 长度 %d 非法（旧副本格式），重铸为 21 位并回写会话",
                    len(skc))
            skc = new_skc(21)
            st["skc"] = skc
            try:
                _atomic_write_json(session_path, st)
            except OSError:
                logger.warning("回写 session skc 失败（不影响本次请求）", exc_info=True)
        # shumeiid 以设备画像为准（安装级固定指纹）；会话里若被旧副本
        # 现场生成过不同时间戳，这里对齐回画像，避免同设备两套指纹。
        prof_sm = str(prof.get("shumeiid") or "").strip()
        sess_sm = str(st.get("shumeiid") or "").strip()
        if prof_sm and sess_sm != prof_sm:
            st["shumeiid"] = prof_sm
            try:
                _atomic_write_json(session_path, st)
            except OSError:
                pass
        # SK 必须与登录时服务端签进 JWT 的那一枚一致（真机全程如此）。
        # 历史上 403→refresh_sk 会把 header SK 换成新铸值而 JWT 不变，
        # 造成 SK≠JWT.SK 的失配。这里以 JWT.SK 为准并回写修复历史损坏。
        sk = str(prof.get("sk") or st.get("sk") or "")
        jwt_sk = str(jwt_payload(token).get("SK") or "")
        if jwt_sk and sk != jwt_sk:
            logger.warning(
                "SK 与登录 JWT 内嵌 SK 不一致（历史 403 重铸副作用），"
                "已回退为 JWT.SK 并回写画像/会话")
            sk = jwt_sk
            st["sk"] = sk
            try:
                _atomic_write_json(session_path, st)
            except OSError:
                logger.warning("回写 session sk 失败", exc_info=True)
            if profile_path and os.path.exists(profile_path):
                try:
                    prof["sk"] = sk
                    prof["sk_source"] = "jwt"
                    _atomic_write_json(profile_path, prof)
                except OSError:
                    logger.warning("回写 profile sk 失败", exc_info=True)
        import secrets
        from .device import ALT
        ltk_suffix = str(st.get("ltk_suffix") or "").strip()
        if len(ltk_suffix) != 6:
            ltk_suffix = "".join(secrets.choice(ALT) for _ in range(6))
            st["ltk_suffix"] = ltk_suffix
            try:
                _atomic_write_json(session_path, st)
            except OSError:
                pass
        proxy = (proxy if proxy is not None else os.environ.get("DEWU_PROXY", "")).strip()
        headers = {
            "ltk": new_ltk(ltk_suffix),
            "app_build": "5.72.0.10",
            "cookieToken": login_token,
            "webua": ("Dalvik/2.1.0 (Linux; U; Android %s; %s Build/%s)"
                      "/duapp/5.72.0(android;%s)" % (android, model, build, android)),
            "duplatform": "android",
            "appId": "duapp",
            "duchannel": "myapp",
            "humeChannel": "",
            "duv": "5.72.0",
            "duloginToken": login_token,
            "dudeviceTrait": model,
            "dudeviceBrand": brand,
            "shumeiid": str(prof.get("shumeiid") or st.get("shumeiid") or ""),
            "User-Agent": "duapp/5.72.0(android;%s)" % android,
            "X-Auth-Token": token,
            "isRoot": "0", "emu": "0", "isProxy": "0",
            "SK": sk,
            "edk": edk,
            "dps": "1", "sks": "1,adwx",
            "skc": skc,
            "adi": adi_pool[0] if adi_pool else "",
            "ipvx": _public_ipv4(proxy),
            "Cookie": ("duToken=" + login_token) if login_token else "",
        }
        return cls(headers=headers, jwt_uuid=uuid_from_jwt(token), proxy=proxy, ltk_suffix=ltk_suffix)

    def base_body(self) -> dict:
        h = self.headers
        return {
            "loginToken": h.get("duloginToken") or h.get("cookieToken", ""),
            "platform": "android",
            "v": h.get("duv", "5.72.0"),
        }

    def _headers(self, body_len: int, ts: str = None) -> dict:
        out = {}
        for k, v in self.headers.items():
            if k.lower() in SKIP or v == "":
                continue
            out[k] = v
        # skc 必须原样发送会话常量，绝不能每请求现生成！
        # 2026-12-10 A/B 实测（KB2000 会话，detailV5，间隔 5s）：
        #   固定会话 skc(36位) → 200；每请求换新 36 位 skc → 403「请求已拒绝」；
        #   换回固定 skc → 立刻恢复 200。
        # 结论：服务端把 skc 内容与会话绑定（记录首次值），陌生 skc 直接拒。
        # 真机 adwx 每请求 skc 不同是因为真机 skc 由服务端可校验的 VMP 算法
        # 派生；我们离线随机值只有「会话内固定」这一种被服务端接受的用法。
        if self.ltk_suffix:
            from .device import new_ltk
            out["ltk"] = new_ltk(self.ltk_suffix)
        out["Content-Type"] = "application/json; charset=utf-8"
        out["Content-Length"] = str(body_len)
        out["Accept-Encoding"] = "gzip"
        out["timestamp"] = ts or str(int(time.time() * 1000))
        return out

    def post(self, path: str, body: dict, sign: bool = True, encrypt: bool = True):
        import subprocess
        timing = _timing_enabled()
        t_start = time.perf_counter()
        body = dict(body)
        ts = str(int(time.time() * 1000))
        body["timestamp"] = ts
        if sign:
            body["newSign"] = sign_body(body, self.jwt_uuid)
        payload = json.dumps(
            build_envelope(body) if encrypt else body,
            separators=(",", ":")).encode()
        t_build = time.perf_counter() - t_start
        cmd = [_CURL_BIN, "-sS", "-m", "30", "--connect-timeout", "10",
               "--tcp-nodelay", "--compressed",
               "-w", _HTTP_CODE_MARK + "%{http_code}"]
        if self.proxy:
            cmd += ["-x", self.proxy]
        cmd += ["-X", "POST", HOST + path, "--data-binary", "@-"]
        for k, v in self._headers(len(payload), ts).items():
            if v != "":
                cmd += ["-H", "%s: %s" % (k, v)]
        run_kwargs = {}
        if os.name == "nt":
            # 不弹控制台窗口；PyInstaller windowed 构建下尤其明显。
            run_kwargs["creationflags"] = getattr(
                subprocess, "CREATE_NO_WINDOW", 0x08000000)
        t_post = time.perf_counter()
        r = subprocess.run(cmd, input=payload, capture_output=True, **run_kwargs)
        t_curl = time.perf_counter() - t_post
        if timing or t_build >= 0.4 or t_curl >= 2.0:
            logger.info(
                "dewu timing %s encrypt=%.2fs curl=%.2fs payload=%dB",
                path, t_build, t_curl, len(payload),
            )
        raw = r.stdout or b""
        status = 0
        mark = _HTTP_CODE_MARK.encode()
        idx = raw.rfind(mark)
        if idx >= 0:
            status_bytes = raw[idx + len(mark):].strip()
            raw = raw[:idx]
            if raw.endswith(b"\n"):
                raw = raw[:-1]
            try:
                status = int(status_bytes or b"0")
            except ValueError:
                status = 0

        if r.returncode != 0:
            err = (r.stderr or b"").decode("utf-8", "replace").strip()
            msg = err or f"curl exit code {r.returncode}"
            return 0, json.dumps(
                {"code": 0, "msg": "网络请求失败: " + msg, "error": True},
                ensure_ascii=False).encode()
        if raw[:2] == b"\x1f\x8b":
            try:
                raw = gzip.decompress(raw)
            except OSError:
                pass
        return status, raw

    def _recover_device_sk(self) -> bool:
        global _device_recovery_at
        fn = _device_recovery
        if not callable(fn):
            return False
        now = time.time()
        if now - _device_recovery_at < DEVICE_RECOVERY_COOLDOWN:
            return False
        try:
            sk = str(fn() or "").strip()
        except Exception:  # noqa: BLE001 - recovery must never mask the 403
            logger.exception("device SK recovery failed")
            return False
        if not sk:
            return False
        _device_recovery_at = now
        self.headers["SK"] = sk
        logger.warning("HTTP 403 -> refreshed device SK, retrying once")
        return True

    def call(self, path: str, body: dict, encrypt: bool = True):
        timing = _timing_enabled()
        t_call = time.perf_counter()
        decrypt_seconds = 0.0
        status = 0
        raw = b""
        obj: dict = {}
        kind = "json"
        kind_error = ""
        # 403/429 最常见原因是短时间请求过多。冷却后只重试一次；仍失败则把
        # 明确错误交给上层，避免 100 条任务继续打出几百个必然失败的请求。
        pacer_seconds = 0.0
        captcha_attempts = 0
        rate_retry_done = False
        while True:
            t_wait = time.perf_counter()
            PACER.wait()
            pacer_seconds += time.perf_counter() - t_wait
            status, raw = self.post(path, body, encrypt=encrypt)
            if status == 0:
                obj, kind = _coerce_body(raw), "transport-error"
            else:
                t_decrypt = time.perf_counter()
                try:
                    obj, kind = decrypt_response(raw)
                except Exception as exc:  # noqa: BLE001
                    # 403/429 等错误页通常是明文 JSON，解密必然失败。
                    # 先尝试直接解析明文，保留服务端真实 msg，而不是报
                    # “响应解密失败”掩盖 403 原因。
                    parsed = _coerce_body(raw)
                    if not parsed:
                        parsed = {"code": status, "msg": f"响应解密失败: {exc}",
                                  "error": True}
                    obj, kind = parsed, "decode-error"
                decrypt_seconds += time.perf_counter() - t_decrypt
                obj = _coerce_body(obj)

            from .banned import check_banned
            check_banned(obj)
            kind_error = failure_kind(status, obj)

            # 485：先自动过验证码再重放业务请求，固定最多 3 次。
            if kind_error == "captcha_required":
                fn = _captcha_recovery
                if not callable(fn):
                    logger.warning("dewu %s 485 captcha required but no recovery hook", path)
                    break
                captcha_attempts += 1
                if captcha_attempts > CAPTCHA_MAX_ATTEMPTS:
                    logger.warning(
                        "dewu %s 485 captcha still required after %d attempts, giving up",
                        path, CAPTCHA_MAX_ATTEMPTS,
                    )
                    break
                logger.warning(
                    "dewu %s 485 captcha required -> auto solve attempt %d/%d",
                    path, captcha_attempts, CAPTCHA_MAX_ATTEMPTS,
                )
                try:
                    solved = bool(fn(self, obj))
                except Exception:  # noqa: BLE001 - 过码失败不能掩盖 485 本身
                    logger.exception("dewu %s captcha auto-solve crashed", path)
                    solved = False
                if not solved:
                    logger.warning("dewu %s captcha auto-solve failed (attempt %d)",
                                   path, captcha_attempts)
                    break
                logger.info("dewu %s captcha solved, retrying business request", path)
                continue

            # 403 处理原则（2026-12 实测定性）：
            # - 普通 403「请求已拒绝」是账号×端点级风控冷却，与 SK/skc/设备
            #   参数无关。重铸 SK 反而造成 header SK ≠ JWT.SK 的永久失配，
            #   所以只做冷却后重试一次，绝不重铸。
            # - 只有服务端明说「设备/环境异常」才走 SK 恢复钩子。
            # - BANNED/401 不重试。
            recover_device = status == 403 and kind_error == "device_rejected"
            retryable = kind_error == "rate_limited" or status == 403
            if status == 403:
                server_msg = str(obj.get("msg") or obj.get("message") or "")
                logger.warning(
                    "dewu %s http=403 (%s) 服务端msg=%r%s",
                    path, kind_error, server_msg,
                    "（新身份无信誉风控：与参数无关、换 IP 无效，需养号+天级时间；老身份对照正常）"
                    if kind_error == "forbidden" else "",
                )
            if not rate_retry_done and retryable:
                rate_retry_done = True
                if recover_device:
                    # 重铸失败时也保留原来的“冷却后重试一次”，
                    # 避免误伤纯网络/代理导致的 403。
                    self._recover_device_sk()
                cd = PACER.cool_down()
                logger.warning(
                    "dewu %s http=%s (%s) -> cooling down %.0fs before retry",
                    path, status, kind_error, cd,
                )
                continue
            break

        total_seconds = time.perf_counter() - t_call
        if timing or decrypt_seconds >= 0.4 or total_seconds >= 2.5:
            prf_info = ""
            try:
                from . import native as _native
                prf_info = f" prf={_native.PRF_BACKEND}(healthy={getattr(_native.prf, 'healthy', True)})"
            except Exception:
                pass
            log_fn = logger.warning if (decrypt_seconds >= 0.4 or total_seconds >= 2.5) else logger.info
            log_fn(
                "dewu timing %s http=%s wait=%.2fs decrypt=%.2fs total=%.2fs%s",
                path, status, pacer_seconds, decrypt_seconds, total_seconds, prf_info,
            )
        if isinstance(obj, dict):
            if status not in (0, 200):
                obj.setdefault("_http_status", status)
            if kind_error:
                obj.setdefault("_error_kind", kind_error)
        return {"http": status, "kind": kind, "body": obj}
