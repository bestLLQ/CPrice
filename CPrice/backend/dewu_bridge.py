"""Bridge between CPrice FastAPI backend and 5.72.0/code (login572 + dewu572)."""
from __future__ import annotations

import base64
import json
import re
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any

from .paths import code_572_dir, profile_file, session_file

_CODE_DIR = str(code_572_dir())
if _CODE_DIR not in sys.path:
    sys.path.insert(0, _CODE_DIR)

# Fallback Dewu top-level categories when search response does not expose a facet tree.
FALLBACK_CATEGORIES = [
    {"id": "all", "name": "全部分类", "param_key": ""},
    {"id": "shoes", "name": "鞋类", "param_key": "catNames"},
    {"id": "clothes", "name": "服饰", "param_key": "catNames"},
    {"id": "bags", "name": "箱包", "param_key": "catNames"},
    {"id": "accessories", "name": "配饰", "param_key": "catNames"},
    {"id": "watches", "name": "手表", "param_key": "catNames"},
    {"id": "digital", "name": "数码", "param_key": "catNames"},
    {"id": "beauty", "name": "美妆", "param_key": "catNames"},
    {"id": "sports", "name": "运动户外", "param_key": "catNames"},
]


def _ensure_profile(force: bool = False) -> dict[str, Any]:
    """First run: generate a brand-new device identity + mint an SK for it."""
    from . import identity

    prof = identity.ensure_profile(force=force)
    # Validate the same keys login572 relies on.
    for k in ("uuid", "oaid", "shumeiid_fingerprint", "sk"):
        if not prof.get(k):
            raise RuntimeError(f"设备身份缺少 {k}（profile: {profile_file()}）")
    return prof


def _load_or_init_identity() -> tuple[dict[str, Any], dict[str, Any]]:
    import login572

    prof = _ensure_profile()
    sf = session_file()
    state = login572.load_state(str(sf))
    if not isinstance(state, dict):
        state = {}
    # No identity yet, or the device was regenerated -> fresh session identity.
    if not state.get("uuid") or state.get("uuid") != prof["uuid"]:
        phone = str(state.get("phone") or "")
        state = login572.new_identity(prof)
        if phone:
            state["phone"] = phone
        login572.save_state(str(sf), state)
    # SK 以登录 JWT 内嵌值为准（服务端登录时签发的即真机全程使用的那枚）。
    # 历史上「403→refresh_sk」会把画像 SK 换成新铸值而 JWT 不变，造成
    # header SK ≠ JWT.SK 的失配；这里发现不一致就回退到 JWT.SK。
    jwt_sk = ""
    try:
        from dewu572.client import jwt_payload

        jwt_sk = str(jwt_payload(str(state.get("x_auth_token") or "")).get("SK") or "")
    except Exception:
        jwt_sk = ""
    if jwt_sk and prof.get("sk") != jwt_sk:
        import logging

        prof["sk"] = jwt_sk
        prof["sk_source"] = "jwt"
        identity.save_profile(prof)
        state["sk"] = jwt_sk
        login572.save_state(str(sf), state)
        logging.getLogger("cprice.auth").warning(
            "画像 SK 与登录 JWT.SK 不一致（历史 403 重铸副作用），已回退为 JWT.SK")
    elif state.get("sk") != prof.get("sk"):
        state["sk"] = prof["sk"]
        login572.save_state(str(sf), state)
    # 真机实测两种合法 skc：adw2 明文通道 21 位、adwx 加密通道 36 位。
    # 21/36 位都必须原样保留；只有 42 位等旧副本坏格式才修复成 21 位。
    changed = False
    skc = str(state.get("skc") or "").strip()
    if len(skc) not in (21, 36):
        import logging

        from dewu572.device import new_skc

        logging.getLogger("cprice.auth").warning(
            "会话 skc 长度 %d 非法（旧副本格式），重铸为 21 位", len(skc))
        state["skc"] = new_skc(21)
        changed = True
    prof_sm = str(prof.get("shumeiid") or "").strip()
    if prof_sm and str(state.get("shumeiid") or "") != prof_sm:
        state["shumeiid"] = prof_sm
        changed = True
    if changed:
        login572.save_state(str(sf), state)
        logging.getLogger("cprice.auth").info(
            "已修正会话签名头格式（skc 合法长度 / shumeiid 对齐设备画像），设备身份保持不变")
    return state, prof


class _HTTPResponse(dict):
    """Decoded response body plus HTTP metadata used by the auth flow."""

    def __init__(self, body: dict[str, Any], status: int | None = None,
                 headers: dict[str, Any] | None = None):
        super().__init__(body)
        self.http_status = status
        self.headers = headers or {}


def _header_value(headers: dict[str, Any], *names: str) -> str:
    """Read an HTTP header case-insensitively, including repeated values."""
    wanted = {name.lower() for name in names}
    for key, value in (headers or {}).items():
        if str(key).lower() not in wanted:
            continue
        if isinstance(value, (list, tuple)):
            return ", ".join(str(item) for item in value)
        return str(value or "")
    return ""


def _response_body(result: Any) -> _HTTPResponse:
    """Normalize ``login572.http_post`` output while preserving response headers.

    ``login572`` returns ``(http_status, body, headers)`` while older bridge
    call sites assumed a plain dictionary.  The returned dict remains backward
    compatible, with HTTP metadata available as ``http_status`` and ``headers``
    attributes (never serialized to the frontend).
    """
    if isinstance(result, _HTTPResponse):
        return result
    if isinstance(result, dict):
        return _HTTPResponse(dict(result))
    if isinstance(result, tuple):
        status = result[0] if len(result) >= 1 else None
        body = result[1] if len(result) >= 2 else {}
        headers = result[2] if len(result) >= 3 and isinstance(result[2], dict) else {}
        try:
            status_int = int(status) if status is not None else None
        except (TypeError, ValueError):
            status_int = None
        if isinstance(body, dict):
            decoded = dict(body)
            if status_int not in (None, 200):
                decoded["_http_status"] = status_int
            return _HTTPResponse(decoded, status_int, dict(headers))
        return _HTTPResponse({
            "_http_status": status_int,
            "raw": body.decode("utf-8", "replace") if isinstance(body, (bytes, bytearray)) else repr(body),
        }, status_int, dict(headers))
    return _HTTPResponse({"raw": repr(result)})


def _as_response_dict(value: Any) -> _HTTPResponse:
    """Normalize historical tuple / non-dict auth responses."""
    if isinstance(value, _HTTPResponse):
        return value
    if isinstance(value, tuple):
        return _response_body(value)
    if isinstance(value, dict):
        return _HTTPResponse(dict(value))
    return _HTTPResponse({"ok": False, "raw": repr(value)})


def _response_status(resp: dict[str, Any]) -> int | None:
    status = getattr(resp, "http_status", None)
    if status is not None:
        return status
    raw = resp.get("_http_status")
    try:
        return int(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None


def _extract_login_credentials(resp: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    """Extract ``X-Auth-Token`` and ``duToken`` from body and response headers.

    Real unionLogin responses commonly expose the JWT in ``X-Auth-Token`` and
    the login token through ``Set-Cookie: duToken=...``.  The CLI login path
    already supports both; the bridge must preserve the same behavior.
    """
    data = resp.get("data") or {}
    if not isinstance(data, dict):
        data = {}
    login_info = data.get("loginInfo") or {}
    if not isinstance(login_info, dict):
        login_info = {}

    headers = getattr(resp, "headers", {}) or {}
    x_tok = _header_value(headers, "X-Auth-Token", "x-auth-token")
    if not x_tok:
        x_tok = str(
            login_info.get("token")
            or login_info.get("xAuthToken")
            or data.get("token")
            or data.get("xAuthToken")
            or data.get("authToken")
            or resp.get("token")
            or ""
        )

    login_tok = str(
        login_info.get("loginToken")
        or login_info.get("duToken")
        or data.get("loginToken")
        or data.get("duToken")
        or data.get("duloginToken")
        or resp.get("loginToken")
        or ""
    )
    if not login_tok:
        cookie = _header_value(headers, "Set-Cookie", "set-cookie")
        match = re.search(r"(?:^|[;,]\s*)duToken=([^;,\s]+)", cookie, re.IGNORECASE)
        if match:
            login_tok = urllib.parse.unquote(match.group(1).strip('"\''))
    if not login_tok:
        login_tok = _header_value(headers, "duToken")

    return x_tok.strip(), login_tok.strip(), data


def _log_login_result(kind: str, resp: dict[str, Any], ok: bool) -> None:
    """登录链路诊断日志：只记录状态/业务码/服务端消息，不落任何凭据。"""
    import logging

    log = logging.getLogger("cprice.auth")
    status = _response_status(resp)
    code = resp.get("code")
    msg = str(resp.get("msg") or "")[:200]
    x_tok, login_tok, _data = _extract_login_credentials(resp)
    detail = (f"{kind}登录结果: ok={ok} http={status} code={code} msg={msg!r} "
              f"xAuthToken={'有' if x_tok else '无'} loginToken={'有' if login_tok else '无'}")
    if ok:
        log.info(detail)
    else:
        log.warning(detail)


def _login_fail_msg(resp: dict[str, Any], ok: bool, ok_msg: str) -> str:
    """登录/发码失败时给出可操作的提示，尤其是 789 风控。"""
    if ok:
        return resp.get("msg") or ok_msg
    code = str(resp.get("code") or "")
    server_msg = str(resp.get("msg") or "").strip()
    if code == "789":
        return ("触发风控校验(789)：新设备首次登录请改用【短信验证码】登录；"
                "若短信登录也返回789，说明验证过于频繁，请24小时后再试")
    return server_msg or "登录失败"


def _login_ok(resp: dict[str, Any]) -> bool:
    status = _response_status(resp)
    if status not in (None, 200):
        return False
    code = resp.get("code")
    if code not in (None, "") and str(code) != "200":
        return False
    x_tok, login_tok, _data = _extract_login_credentials(resp)
    return bool(x_tok and login_tok)


def _b64url_prefix(adi: str) -> str:
    try:
        raw = base64.urlsafe_b64decode(adi + "=" * (-len(adi) % 4))
        return base64.urlsafe_b64encode(raw[:16]).decode().rstrip("=")
    except Exception:
        return ""


def _save_login_result(state: dict[str, Any], resp: dict[str, Any], phone: str) -> dict[str, Any]:
    import login572

    x_tok, login_tok, data = _extract_login_credentials(resp)
    if not x_tok or not login_tok:
        return state
    if not x_tok.lower().startswith("bearer "):
        x_tok = "Bearer " + x_tok

    login_info = data.get("loginInfo") or {}
    if not isinstance(login_info, dict):
        login_info = {}
    try:
        jwt_info = login572.jwt_payload(x_tok) or {}
    except Exception:
        jwt_info = {}

    identity = state.get("identity") if isinstance(state.get("identity"), dict) else state
    adi = str(identity.get("adi") or state.get("adi") or "")
    adi_pool = state.get("adi_pool")
    if not isinstance(adi_pool, list) or not adi_pool:
        adi_pool = [adi] if adi else []
    now = int(time.time())
    state.update({
        "phone": phone,
        "user_id": (
            login_info.get("userId") or data.get("userId")
            or jwt_info.get("userId") or state.get("user_id", "")
        ),
        "user_name": (
            login_info.get("userName") or data.get("userName")
            or jwt_info.get("userName") or state.get("user_name", "")
        ),
        "login_token": login_tok,
        "x_auth_token": x_tok,
        "uuid": identity.get("uuid") or state.get("uuid", ""),
        "oaid": identity.get("oaid") or state.get("oaid", ""),
        "sk": identity.get("sk") or state.get("sk", ""),
        "skc": identity.get("skc") or state.get("skc", ""),
        "adi": adi,
        "adi_pool": adi_pool,
        "adi_prefix_b64": _b64url_prefix(adi) or state.get("adi_prefix_b64", ""),
        "ltk_suffix": identity.get("ltk_suffix") or state.get("ltk_suffix", ""),
        "shumeiid": identity.get("shumeiid") or state.get("shumeiid", ""),
        "jwt_exp": jwt_info.get("exp", 0),
        "saved_at": now,
        "logged_in_at": now,
        "login_version": getattr(login572, "VERSION", "5.72.0"),
    })
    login572.save_state(str(session_file()), state)
    maybe_start_community_warmup()
    return state


def maybe_start_community_warmup() -> None:
    """登录态存在时，后台做社区浏览预热（新身份 403 需要行为信誉）。

    绝不重建/轮换设备，也不会阻塞登录或启动；上次预热 6 小时内则等下一窗口。
    """
    try:
        from . import community_warmup
        from dewu572.client import Session

        st = auth_status()
        if not st.get("logged_in"):
            return
        session = Session.from_device(str(session_file()), str(profile_file()))
        community_warmup.start_background(session)
    except Exception:
        import logging

        logging.getLogger("cprice.warmup").warning(
            "community warmup scheduler failed", exc_info=True)


def _device_fields() -> dict[str, Any]:
    """Masked device identity for the login card."""
    try:
        from . import identity

        info = identity.profile_info()
    except Exception:
        return {"device_ready": False}
    if not info:
        return {"device_ready": False}
    return {
        "device_ready": True,
        "device_model": info.get("device_trait", ""),
        "device_model_name": info.get("model_name", ""),
        "device_brand": info.get("device_brand", ""),
        "android_version": info.get("android_version", ""),
        "device_sk_source": info.get("sk_source", ""),
        "uuid_prefix": info.get("uuid_prefix", ""),
        "sk_prefix": info.get("sk_prefix", ""),
        "device_created_at": info.get("created_at"),
    }


def _anonymous_status() -> dict[str, Any]:
    return {
        "logged_in": False, "session_expired": False,
        "phone": "", "user_id": "", "user_name": "",
        "uuid": "", **_device_fields(),
    }


def auth_status() -> dict[str, Any]:
    sf = session_file()
    if not sf.is_file():
        return _anonymous_status()
    try:
        st = json.loads(sf.read_text(encoding="utf-8"))
    except Exception:
        return _anonymous_status()
    if not isinstance(st, dict):
        return _anonymous_status()
    tok = str(st.get("login_token") or "").strip()
    x_tok = str(st.get("x_auth_token") or "").strip()
    try:
        jwt_exp = int(st.get("jwt_exp") or 0)
    except (TypeError, ValueError):
        jwt_exp = 0
    if not jwt_exp and x_tok:
        try:
            import login572

            jwt_exp = int((login572.jwt_payload(x_tok) or {}).get("exp") or 0)
        except Exception:
            jwt_exp = 0
    expired = bool(jwt_exp and jwt_exp <= int(time.time()))
    phone = str(st.get("phone") or "")
    masked = (phone[:3] + "****" + phone[-4:]) if len(phone) >= 7 else phone
    uuid = str(st.get("uuid") or "").strip()
    info: dict[str, Any] = {
        "logged_in": bool(tok and x_tok and uuid) and not expired,
        "session_expired": expired,
        "phone": masked,
        "user_id": str(st.get("user_id") or ""),
        "user_name": str(st.get("user_name") or ""),
        "uuid": uuid,
        "logged_in_at": st.get("logged_in_at"),
    }
    info.update(_device_fields())
    if not info.get("uuid_prefix"):
        info["uuid_prefix"] = str(st.get("uuid") or "")[:8]
    return info


def reset_device() -> dict[str, Any]:
    """Rotate uuid/oaid/fingerprint + SK, keeping only the phone number.

    This logs the account out and creates fresh skc/adi/ltk/shumeiid values so
    the next login uses an entirely new device identity.
    """
    import login572

    sf = session_file()
    old = login572.load_state(str(sf)) if sf.is_file() else {}
    if not isinstance(old, dict):
        old = {}
    phone = str(old.get("phone") or "")
    prof = _ensure_profile(force=True)
    state = login572.new_identity(prof)
    if phone:
        state["phone"] = phone
    login572.save_state(str(sf), state)
    status = auth_status()
    return {
        "ok": True,
        "msg": "已生成全新的设备身份（uuid/OAID/Shumei/机型/SK）与登录会话，请重新登录",
        **status,
    }


def logout() -> None:
    sf = session_file()
    if not sf.is_file():
        return
    try:
        st = json.loads(sf.read_text(encoding="utf-8"))
    except Exception:
        st = {}
    if not isinstance(st, dict):
        st = {}
    for k in ("login_token", "x_auth_token", "user_id", "user_name",
              "jwt_exp", "logged_in_at", "login_version"):
        st.pop(k, None)
    import login572

    login572.save_state(str(sf), st)


def _handle_485_and_retry(result: Any, state: dict[str, Any], prof: dict[str, Any], retry_fn):
    """登录路径 485：自动过码后重发，固定最多 3 次。"""
    import logging

    import login572

    from . import captcha_guard

    log = logging.getLogger("cprice.captcha")
    resp = _response_body(result)
    solved: dict[str, Any] = {}
    for attempt in range(1, captcha_guard.MAX_ATTEMPTS + 1):
        code = resp.get("code")
        if str(code) != "485" and _response_status(resp) != 485:
            return resp
        sid = login572.extract_sid(resp)
        if not sid:
            return resp
        log.warning("登录触发 485，自动过码 %d/%d", attempt, captcha_guard.MAX_ATTEMPTS)
        try:
            solved = _as_response_dict(captcha_guard.solve_login_485(sid, state, prof))
        except Exception as exc:  # missing playwright / optional captcha deps
            log.warning("登录 485 自动过码组件不可用: %s", exc)
            return {
                "code": 485,
                "msg": "触发设备验证(485)：自动过验证组件不可用，请重试或改用密码登录"
                       "（可选安装 playwright 后支持自动过验证）",
                "captcha": {"ok": False, "error": str(exc)[:300]},
            }
        if not solved.get("ok"):
            log.warning("登录 485 第 %d 次识别未通过", attempt)
            break
        resp = _response_body(retry_fn())
    if str(resp.get("code")) == "485" or _response_status(resp) == 485:
        return {"code": 485,
                "msg": f"485 验证码自动识别未通过（已尝试 {captcha_guard.MAX_ATTEMPTS} 次上限），请稍后重试",
                "captcha": solved}
    return resp


def _handle_403_and_retry(result: Any, state: dict[str, Any],
                          prof: dict[str, Any], retry_fn):
    """On HTTP 403 mint a fresh SK for this device identity.

    ``login572`` may return either a dict or ``(status, body, headers)``;
    normalize first or tuple responses crash before the status is checked.
    """
    resp = _response_body(result)
    if _response_status(resp) != 403:
        return resp
    from . import identity

    sk = identity.refresh_sk("login-403")
    if not sk:
        return resp
    state["sk"] = sk
    prof["sk"] = sk
    prof["sk_source"] = "mint"
    import login572

    try:
        login572.save_state(str(session_file()), state)
    except Exception:
        pass
    return _response_body(retry_fn())


def send_sms_code(phone: str) -> dict[str, Any]:
    import login572

    state, prof = _load_or_init_identity()
    resp = login572.send_captcha(state, phone)
    resp = _handle_403_and_retry(resp, state, prof, lambda: login572.send_captcha(state, phone))
    resp = _handle_485_and_retry(resp, state, prof, lambda: login572.send_captcha(state, phone))
    ok = _response_status(resp) in (None, 200) and str(resp.get("code")) == "200"
    _log_login_result("短信验证码发送", resp, ok)
    if ok:
        msg = resp.get("msg") or "发送成功"
    elif str(resp.get("code") or "") == "789":
        msg = "验证码发送过于频繁(789)，触发号码级冷却，请24小时后再试"
    else:
        msg = resp.get("msg") or "发送失败"
    return {"ok": ok, "code": resp.get("code"), "msg": msg, "raw": resp}


def login_sms(phone: str, code: str) -> dict[str, Any]:
    import login572

    state, prof = _load_or_init_identity()
    resp = _response_body(login572.union_login(state, phone, code))
    resp = _handle_403_and_retry(resp, state, prof, lambda: login572.union_login(state, phone, code))
    resp = _handle_485_and_retry(resp, state, prof, lambda: login572.union_login(state, phone, code))
    ok = _login_ok(resp)
    _log_login_result("短信", resp, ok)
    if ok:
        _save_login_result(state, resp, phone)
    return {
        "ok": ok,
        "code": resp.get("code"),
        "msg": _login_fail_msg(resp, ok, "登录成功"),
        "status": auth_status(),
    }


def login_password(phone: str, password: str) -> dict[str, Any]:
    import login572

    state, prof = _load_or_init_identity()
    resp = _response_body(login572.union_login_pwd(state, phone, password))
    resp = _handle_403_and_retry(resp, state, prof, lambda: login572.union_login_pwd(state, phone, password))
    resp = _handle_485_and_retry(resp, state, prof, lambda: login572.union_login_pwd(state, phone, password))
    ok = _login_ok(resp)
    _log_login_result("密码", resp, ok)
    if ok:
        _save_login_result(state, resp, phone)
    return {
        "ok": ok,
        "code": resp.get("code"),
        "msg": _login_fail_msg(resp, ok, "登录成功"),
        "status": auth_status(),
    }


def prf_status() -> dict[str, Any]:
    """当前 PRF 加解密后端：unicorn / unicorn-worker / python。

    Windows 上如果显示 ``python``，说明 Unicorn 子进程没起来（会被日志
    记录原因），此时每个请求的加解密会慢 200-500 倍。
    """
    try:
        from dewu572 import native

        return {
            "backend": native.PRF_BACKEND,
            "healthy": bool(getattr(native.prf, "healthy", True)),
        }
    except Exception:
        return {"backend": "unknown", "healthy": False}


def _apply_pacing() -> float:
    """把 UI 的「请求间隔」作为唯一节流来源。

    以前后端在每个请求前 sleep(gap/2)，PACER 又额外等 1.2s；Windows 上
    每次请求还要再付一次 curl 进程启动 + RTT，体感就是「巨慢」。
    现在统一由 PACER 控制 start-to-start 间隔：
        max(1.2s, gap / 2)
    """
    from dewu572.client import PACER

    try:
        from . import db

        gap = float(db.get_settings().get("request_gap_seconds") or 3.0)
    except Exception:
        gap = 3.0
    PACER.set_interval(max(1.2, gap * 0.5))
    return gap


def _recover_device_sk() -> str:
    """Mint a fresh SK after HTTP 403 (called from the protocol layer)."""
    from . import identity

    return identity.refresh_sk("http-403")


def configured_proxy() -> str:
    """Return UI-configured proxy URL, falling back to DEWU_PROXY env var."""
    import os
    try:
        from . import db

        val = str(db.get_settings().get("proxy") or "").strip()
        if val:
            return val
    except Exception:  # noqa: BLE001
        pass
    return str(os.environ.get("DEWU_PROXY") or "").strip()


def get_session():
    from dewu572 import client as client_mod

    from . import captcha_guard

    # 403 时自动为当前设备重铸 SK 并重试一次。
    client_mod.set_device_recovery(_recover_device_sk)
    # 485 时自动过验证码并重放业务请求（每次请求固定最多 3 次）。
    client_mod.set_captcha_recovery(captcha_guard.recover_business)
    Session = client_mod.Session

    st = auth_status()
    if not st["logged_in"]:
        raise RuntimeError("请先登录得物账号")
    _ensure_profile()
    # Legacy profiles are rotated here; the old session identity is cleared at
    # the same time, so re-check before reading session.json.
    st = auth_status()
    if not st["logged_in"]:
        raise RuntimeError("设备身份已更新，请重新登录")
    _apply_pacing()
    return Session.from_device(str(session_file()), str(profile_file()), proxy=configured_proxy())


def extract_categories(search_resp: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract filter categories from search/list response if present."""
    data = search_resp.get("data") if isinstance(search_resp, dict) else None
    if not isinstance(data, dict):
        return list(FALLBACK_CATEGORIES)

    found: list[dict[str, Any]] = []
    seen_names: set[str] = set()

    def _add(cid: Any, name: Any, count: Any = None, param_key: str = "frontCategoryIds") -> None:
        text = str(name or "").strip()
        if not text or text in seen_names:
            return
        seen_names.add(text)
        found.append({
            "id": str(cid if cid not in (None, "") else text),
            "name": text,
            "count": int(count) if isinstance(count, (int, float)) else None,
            "param_key": param_key,
        })

    # 1) Parse /search/entry/search/screen -> data.screenViews (key='frontCategoryId' / title='商品分类')
    screen_views = data.get("screenViews")
    if isinstance(screen_views, list):
        for sv in screen_views:
            if not isinstance(sv, dict):
                continue
            sv_key = str(sv.get("key") or "")
            sv_title = str(sv.get("title") or "")
            if sv_key == "frontCategoryId" or "分类" in sv_title:
                for entry in (sv.get("entries") or []):
                    if isinstance(entry, dict):
                        _add(
                            entry.get("value") or entry.get("id") or entry.get("name"),
                            entry.get("name"),
                            entry.get("count"),
                            param_key="frontCategoryId",
                        )

    # 2) Inspect other common facet/filter keys in Dewu search responses.
    if not found:
        for key in ("filterList", "categoryList", "frontCategoryList", "facets", "aggList", "tabs"):
            nodes = data.get(key)
            if not isinstance(nodes, list):
                continue
            for node in nodes:
                if not isinstance(node, dict):
                    continue
                node_name = str(node.get("name") or node.get("title") or "")
                items = node.get("items") or node.get("values") or node.get("children") or node.get("list")
                if isinstance(items, list) and ("类" in node_name or "category" in key.lower() or key == "categoryList"):
                    for sub in items:
                        if isinstance(sub, dict):
                            _add(sub.get("id") or sub.get("value") or sub.get("categoryId"),
                                 sub.get("name") or sub.get("title") or sub.get("label"),
                                 sub.get("count"))
                elif node.get("categoryId") or node.get("id"):
                    _add(node.get("categoryId") or node.get("id"),
                         node.get("name") or node.get("title"),
                         node.get("count"))

    # Also infer categories from returned product list if facet tree was empty.
    if not found:
        for item in (data.get("productList") or data.get("list") or []):
            if not isinstance(item, dict):
                continue
            cname = item.get("categoryName") or item.get("level1CategoryName") or item.get("level2CategoryName")
            cid = item.get("categoryId") or item.get("level1CategoryId") or cname
            if cname:
                _add(cid, cname, param_key="categoryName")

    if not found:
        return list(FALLBACK_CATEGORIES)
    return [{"id": "all", "name": "全部分类", "count": None, "param_key": ""}] + found



def _blocked_message(resp: dict[str, Any], action: str) -> str:
    """Return a clear message when an upstream response is 403/429."""
    from dewu572.client import failure_message
    status = _response_status(resp)
    if status is None:
        try:
            status = int(resp.get("code") or 0)
        except (TypeError, ValueError):
            status = 0
    return f"{action}失败: {failure_message(status, resp)}"


def _raise_if_blocked(resp: Any, action: str) -> None:
    """Raise on 403/429 so callers cannot silently show an empty table."""
    if not isinstance(resp, dict):
        return
    status = _response_status(resp)
    code = resp.get("code")
    try:
        code_int = int(code) if code not in (None, "") else 0
    except (TypeError, ValueError):
        code_int = 0
    # 0=网络失败，3xx=异常跳转，401=登录失效，403/429=风控，
    # 5xx=上游故障；这些都不能当成“没有数据”静默吞掉。
    blocked_status = status is not None and (
        status == 0 or 300 <= status < 400 or status >= 500
    )
    if (blocked_status or status in (401, 403, 429, 485)
            or code_int in (401, 403, 429, 485)):
        raise RuntimeError(_blocked_message(resp, action))

def _unwrap(resp: Any) -> dict[str, Any]:
    """Unwrap dewu572 Session.call() envelope {'status'/'headers'/'body': ...}."""
    from . import selfdestruct

    # Protocol-layer hook normally catches this first; keep a second line of
    # defence so every backend code path is covered.
    selfdestruct.inspect_response(resp)
    if not isinstance(resp, dict):
        return {}
    if isinstance(resp.get("body"), dict):
        return resp["body"]
    return resp


def search_brand_categories(brand: str) -> dict[str, Any]:
    from dewu572 import api

    sess = get_session()
    raw = api.search_screen(sess, brand, page=0, limit=20)
    resp = _unwrap(raw)
    _raise_if_blocked(resp, "搜索分类")
    code = resp.get("code")
    if code is not None and str(code) != "200":
        raise RuntimeError(f"搜索分类失败: {_blocked_message(resp, '搜索分类')}")
    cats = extract_categories(resp)
    return {"brand": brand, "categories": cats, "code": code, "msg": resp.get("msg")}


def search_brand_page(brand: str, category: dict[str, Any] | None, page: int = 0, limit: int = 20) -> list[dict[str, Any]]:
    from dewu572 import api

    sess = get_session()
    keyword = brand
    if category and category.get("id") not in (None, "", "all"):
        cname = str(category.get("name") or "").strip()
        if cname and cname != "全部分类":
            keyword = f"{brand} {cname}"
    resp = _unwrap(api.search(sess, keyword, page=page, limit=limit))
    _raise_if_blocked(resp, f"搜索商品({keyword})")
    code = resp.get("code")
    if code is not None and str(code) != "200":
        raise RuntimeError(f"搜索商品失败({keyword}): {_blocked_message(resp, '搜索商品')}")
    data = resp.get("data") if isinstance(resp, dict) else {}
    if not isinstance(data, dict):
        return []
    raw_list = data.get("productList") or data.get("list") or []
    return [x for x in raw_list if isinstance(x, dict)]


def is_custom_product(item: dict[str, Any], custom_keywords: list[str]) -> tuple[bool, str]:
    """Filter out customized / DIY / bespoke products."""
    for flag_key in ("isCustom", "customized", "isCustomized"):
        val = item.get(flag_key)
        if val in (True, 1, "1", "true"):
            return True, f"字段标记({flag_key})"
    custom_type = item.get("customType")
    if custom_type not in (None, 0, "", "0"):
        return True, f"定制类型(customType={custom_type})"

    title = str(item.get("title") or item.get("spuTitle") or item.get("shortTitle") or "")
    for kw in custom_keywords:
        if kw and kw in title:
            return True, f"标题命中「{kw}」"

    # Also check tags/labels if present
    for tag_key in ("tags", "labels", "tagList"):
        tags = item.get(tag_key)
        if isinstance(tags, list):
            joined = " ".join(str(t.get("name") or t.get("text") or t) if isinstance(t, dict) else str(t) for t in tags)
            for kw in custom_keywords:
                if kw and kw in joined:
                    return True, f"标签命中「{kw}」"

    return False, ""


def _fen_to_yuan(val: Any) -> float | None:
    if val in (None, "", 0, "0"):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if num <= 0:
        return None
    return round(num / 100.0, 2)


def _extract_channels(sess: Any, spu_id: int, gap_seconds: float) -> dict[str, Any]:
    """Fetch sale_center_info (0 & 2) + income_info to extract 普通发货/闪电发货/到手价."""
    from dewu572 import api

    channel_skus: dict[int, dict[int, float]] = {}  # bidType -> {skuId: price_yuan}
    sku_names: dict[int, str] = {}
    channel_captions: dict[int, str] = {}
    article_num = ""

    for bt in (0, 2):
        # bid_type=0 的返回通常已包含全部 bidChannelList；如果已经拿到 bidType=2
        # 就不再发第二次请求，每个 SPU 可直接省 1 次上游往返。
        if bt == 2 and channel_skus.get(2):
            continue
        try:
            sc = _unwrap(api.sale_center_info(sess, spu_id, bid_type=bt))
            _raise_if_blocked(sc, f"卖家渠道(bidType={bt})")
            if str(sc.get("code")) == "200":
                sd = sc.get("data") or {}
                article_num = article_num or str(sd.get("articleNumber") or "")
                for ch in (sd.get("bidChannelList") or []):
                    if not isinstance(ch, dict):
                        continue
                    c_bt = ch.get("bidType")
                    if c_bt is None:
                        continue
                    c_bt = int(c_bt)
                    if ch.get("caption"):
                        channel_captions[c_bt] = str(ch["caption"])
                    for sku in (ch.get("skuList") or []):
                        if not isinstance(sku, dict) or not sku.get("skuId"):
                            continue
                        sid = int(sku["skuId"])
                        sku_names.setdefault(sid, str(sku.get("skuProp") or sku.get("size") or ""))
                        p = _fen_to_yuan(sku.get("price"))
                        if p is not None:
                            channel_skus.setdefault(c_bt, {})[sid] = p
        except RuntimeError:
            raise
        except Exception:
            pass

    income_skus: dict[int, dict[int, float]] = {}  # bidType -> {skuId: income_yuan}
    try:
        inc = _unwrap(api.income_info(sess, spu_id))
        _raise_if_blocked(inc, "预计收入")
        if str(inc.get("code")) == "200":
            for grp in (inc.get("data") or []):
                if not isinstance(grp, dict) or grp.get("bidType") is None:
                    continue
                g_bt = int(grp["bidType"])
                for item in (grp.get("skuIncomeList") or []):
                    if isinstance(item, dict) and item.get("skuId"):
                        ip = _fen_to_yuan(item.get("incomePrice"))
                        if ip is not None:
                            income_skus.setdefault(g_bt, {})[int(item["skuId"])] = ip
    except RuntimeError:
        raise
    except Exception:
        pass

    def _min_val(mapping: dict[int, float]) -> float | None:
        return min(mapping.values()) if mapping else None

    all_sids = sorted(set(sku_names) | {sid for m in income_skus.values() for sid in m})
    sku_table = []
    for sid in all_sids[:40]:
        sku_table.append({
            "sku_id": sid,
            "size": sku_names.get(sid, ""),
            "normal_price": channel_skus.get(0, {}).get(sid),
            "normal_income": income_skus.get(0, {}).get(sid),
            "lightning_price": channel_skus.get(5, {}).get(sid),
            "lightning_income": income_skus.get(5, {}).get(sid),
            "instant_price": channel_skus.get(2, {}).get(sid),
            "instant_income": income_skus.get(2, {}).get(sid),
        })

    return {
        "article_number": article_num,
        "normal_price": _min_val(channel_skus.get(0, {})),
        "normal_income": _min_val(income_skus.get(0, {})),
        "lightning_price": _min_val(channel_skus.get(5, {})),
        "lightning_income": _min_val(income_skus.get(5, {})),
        "instant_price": _min_val(channel_skus.get(2, {})),
        "instant_income": _min_val(income_skus.get(2, {})),
        "captions": {str(k): v for k, v in channel_captions.items()},
        "sku_table": sku_table,
    }


def fetch_product_pricing(spu_id: int, search_item: dict[str, Any], gap_seconds: float = 1.0) -> dict[str, Any]:
    """Fetch detail_v5 + sale_center_info + income_info + last_sold_list."""
    from dewu572 import api

    sess = get_session()
    pvid = int(search_item.get("propertyValueId") or 0)
    sku_id = int(search_item.get("skuId") or 0)

    detail_resp = _unwrap(api.detail_v5(sess, spu_id, sku_id=sku_id, property_value_id=pvid))
    _raise_if_blocked(detail_resp, "商品详情")
    detail_data = (detail_resp.get("data") or {}) if isinstance(detail_resp, dict) else {}
    detail = detail_data.get("detail") or {}
    price_block = detail_data.get("price") or {}
    price_item = price_block.get("item") or {}

    product_price = _fen_to_yuan(detail.get("authPrice") or detail.get("originalPrice"))
    sale_price = _fen_to_yuan(price_item.get("price") or search_item.get("price"))

    # Scan SKUs if available for min/max sale price range
    sku_prices = []
    for sku in (detail_data.get("skus") or []):
        if isinstance(sku, dict):
            p = _fen_to_yuan(sku.get("price"))
            if p is not None:
                sku_prices.append(p)
    if sku_prices:
        sale_price = min(sku_prices) if sale_price is None else min(sale_price, min(sku_prices))
        sale_price_max = max(sku_prices)
    else:
        sale_price_max = sale_price

    channels = _extract_channels(sess, spu_id, gap_seconds)
    if sale_price is None:
        sale_price = channels.get("normal_price") or channels.get("lightning_price")

    # 销售趋势按 SPU 维度查询：点哪个尺码的 SPU 就取该 SPU 最近 100 件，
    # 不再按 pvId（单尺码）过滤，也不做 50 件截断。
    sold_resp = _unwrap(api.last_sold_list(sess, spu_id, limit=100, history_day=180))
    _raise_if_blocked(sold_resp, "历史成交")
    sold_data = (sold_resp.get("data") or {}) if isinstance(sold_resp, dict) else {}
    sold_rows = sold_data.get("list") or []

    points: list[dict[str, Any]] = []
    # Prefer official daily trend arrays from [937] last-sold-list when available
    trend_series = (
        sold_data.get("simplifiedPriceTrendPoints")
        or sold_data.get("priceTrendPointList")
        or []
    )
    for row in trend_series:
        if not isinstance(row, dict):
            continue
        p = _fen_to_yuan(row.get("avgPrice") or row.get("price"))
        if p is None:
            continue
        dt = str(row.get("time") or row.get("fullTime") or "")
        points.append({"date": dt, "price": p})

    if not points:
        for row in reversed(sold_data.get("latestTabPointList") or []):
            if not isinstance(row, dict):
                continue
            p = _fen_to_yuan(row.get("avgPrice") or row.get("price"))
            if p is None:
                continue
            dt = str(row.get("fullTime") or row.get("avgPriceText") or "")
            points.append({"date": dt, "price": p})

    if not points:
        for row in reversed(sold_rows):
            if not isinstance(row, dict):
                continue
            p = _fen_to_yuan(row.get("price"))
            if p is None:
                continue
            dt = str(row.get("formatTime") or row.get("soldTime") or row.get("time") or "")
            points.append({"date": dt, "price": p})

    trend_avg = trend_min = trend_max = change_pct = None
    direction = "flat"
    if points:
        prices = [pt["price"] for pt in points]
        trend_avg = round(sum(prices) / len(prices), 2)
        trend_min = min(prices)
        trend_max = max(prices)
        if len(prices) >= 2 and prices[0] > 0:
            change_pct = round((prices[-1] - prices[0]) / prices[0] * 100.0, 2)
            if change_pct > 1.0:
                direction = "up"
            elif change_pct < -1.0:
                direction = "down"

    return {
        "spu_id": spu_id,
        "title": str(detail.get("title") or search_item.get("title") or ""),
        "article_number": str(detail.get("articleNumber") or channels.get("article_number") or search_item.get("articleNumber") or ""),
        "image_url": str(detail.get("logoUrl") or search_item.get("logoUrl") or ""),
        "product_price": product_price,
        "sale_price": sale_price,
        "sale_price_max": sale_price_max,
        "trend_avg": trend_avg,
        "trend_min": trend_min,
        "trend_max": trend_max,
        "trend_change_pct": change_pct,
        "trend_direction": direction,
        "trend_points": points,
        "channels": channels,
    }


TRADE_TYPE_MAP = {0: "普通发货", 1: "全球购·韩国", 2: "闪电直发", 3: "全球购", 5: "保税直发", 95: "95分"}


def fetch_buy_prices(spu_id: int, sku_id: int = 0) -> dict[str, Any]:
    """Fetch all sizes/specs and buyer purchase channels (保税直发/全球购/顺丰速运等)."""
    from dewu572 import api

    sess = get_session()
    skus: list[dict[str, Any]] = []
    seen_sids: set[int] = set()

    # 1) Try sku_selector(scene="BUY") for buyer-side sizes/specs
    try:
        sel = _unwrap(api.sku_selector(sess, spu_id, scene="BUY"))
        if str(sel.get("code")) == "200":
            sd = sel.get("data") or {}
            for s in (sd.get("skuList") or sd.get("skus") or []):
                if not isinstance(s, dict) or not s.get("skuId"):
                    continue
                sid = int(s["skuId"])
                if sid in seen_sids:
                    continue
                seen_sids.add(sid)
                pv_parts = [
                    str(s.get(k) or "").strip()
                    for k in ("pvFirstStart", "pvSecondStart", "pvThirdStart", "skuProp", "size", "propName")
                    if str(s.get(k) or "").strip()
                ]
                size_label = " / ".join(dict.fromkeys(pv_parts)) or str(sid)
                skus.append({
                    "sku_id": sid,
                    "size": size_label,
                    "price": _fen_to_yuan(s.get("price") or s.get("minPrice")),
                })
    except Exception:
        pass

    # 2) Fallback to sale_center_info if sku_selector returned empty
    if not skus:
        try:
            sc = _unwrap(api.sale_center_info(sess, spu_id, bid_type=0))
            if str(sc.get("code")) == "200":
                for ch in ((sc.get("data") or {}).get("bidChannelList") or []):
                    for s in (ch.get("skuList") or []):
                        if not isinstance(s, dict) or not s.get("skuId"):
                            continue
                        sid = int(s["skuId"])
                        if sid in seen_sids:
                            continue
                        seen_sids.add(sid)
                        skus.append({
                            "sku_id": sid,
                            "size": str(s.get("skuProp") or s.get("size") or sid),
                            "price": _fen_to_yuan(s.get("price")),
                        })
        except Exception:
            pass

    target_sku = int(sku_id or 0) or (skus[0]["sku_id"] if skus else 0)
    channels: list[dict[str, Any]] = []
    if target_sku:
        multi = _unwrap(api.buy_layer_multi(sess, target_sku, spu_id, num=1))
        if str(multi.get("code")) == "200":
            mdata = multi.get("data") or {}
            for i, c in enumerate(mdata.get("tradeChannelInfoList") or []):
                if not isinstance(c, dict):
                    continue
                details = c.get("details") or []
                tt = c.get("tradeType")
                name = str(
                    c.get("tradeDesc")
                    or (details[0].get("channelName") if details and isinstance(details[0], dict) else "")
                    or TRADE_TYPE_MAP.get(tt, "")
                    or f"渠道{i + 1}"
                )
                channels.append({
                    "name": name,
                    "trade_type": tt,
                    "trade_type_text": TRADE_TYPE_MAP.get(tt, str(tt) if tt is not None else ""),
                    "bid_type": c.get("bidType"),
                    "price": _fen_to_yuan(c.get("price")),
                    "active_price": _fen_to_yuan(c.get("activePrice")),
                    "arrival": str(c.get("arrivalTimeText") or ""),
                    "additive_desc": str(c.get("additiveDesc") or ""),
                })

    return {
        "spu_id": spu_id,
        "selected_sku_id": target_sku,
        "skus": skus,
        "channels": channels,
    }
