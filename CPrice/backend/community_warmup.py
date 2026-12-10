"""Lightweight community warm-up for newly minted device identities.

敏感搜索端点的 403 不是协议参数问题，而是新设备身份缺少社区行为信誉。
这里只复刻最小、可反复执行且无副作用的浏览链路：
搜索用户 -> 访问主页 -> 浏览主页内容。

不做关注、点赞、评论，也不会轮换设备身份；响应如遇 scheme0 加密则直接丢弃，
因为这些接口只需要发送浏览行为，不需要把社区数据带回 CPrice。
"""
from __future__ import annotations

import gzip
import json
import logging
import random
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from .paths import data_dir

logger = logging.getLogger("cprice.warmup")

SEARCH_USERS_PATH = "/sns-rec/v1/search/user-list"
PROFILE_VISIT_PATH = "/sns-user-biz/v1/user/profile-visit"
USER_CONTENTS_PATH = "/sns-rec/v1/uhomepage/contents"
KEYWORDS = ["穿搭", "OOTD", "球鞋", "开箱", "评测", "通勤穿搭"]
STATE_FILE = "community_warmup.json"
MIN_RUN_INTERVAL = 6 * 60 * 60
_REQUEST_GAP = 3.0
_thread_started = False
_start_lock = threading.Lock()


def _state_file() -> Path:
    return data_dir() / STATE_FILE


def _load_state() -> dict[str, Any]:
    try:
        obj = json.loads(_state_file().read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(state: dict[str, Any]) -> None:
    try:
        _state_file().write_text(
            json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        logger.debug("warmup state save failed", exc_info=True)


def _now_ms() -> str:
    return str(int(time.time() * 1000))


def _base_fields(session: Any, ts: str) -> dict[str, str]:
    token = str(session.headers.get("duloginToken") or
                session.headers.get("cookieToken") or "")
    return {
        "loginToken": token,
        "platform": "android",
        "timestamp": ts,
        "v": "5.72.0",
    }


def _sign(session: Any, fields: dict[str, Any]) -> str:
    from dewu572.crypto.sign import sign_body
    return sign_body(dict(fields), session.jwt_uuid)


def _plaintext_headers(session: Any, body_len: int, ts: str) -> dict[str, str]:
    """明文社区请求使用 0,adw2 + 21 位 skc（与加密业务通道分离）。"""
    from dewu572.client import SKIP
    out: dict[str, str] = {}
    for key, value in session.headers.items():
        if key.lower() in SKIP or value == "":
            continue
        out[key] = str(value)
    skc = str(session.headers.get("skc") or "")
    out.update({
        "Content-Type": "application/x-www-form-urlencoded" if body_len else "",
        "timestamp": ts,
        "sks": "0,adw2",
        "skc": skc[:21] if len(skc) > 21 else skc,
    })
    if body_len:
        out["Content-Length"] = str(body_len)
    else:
        out.pop("Content-Length", None)
        out.pop("Content-Type", None)
    return {k: v for k, v in out.items() if v != ""}


def _opener(session: Any):
    proxy = str(getattr(session, "proxy", "") or "").strip()
    if proxy:
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener()


def _http(session: Any, method: str, path: str, signed_fields: dict[str, Any],
          form: bool = False) -> tuple[int, Any]:
    """发送明文社区请求；返回 (HTTP status, 可解析 body 或 None)。"""
    ts = _now_ms()
    fields = dict(signed_fields)
    fields.update(_base_fields(session, ts))
    fields["newSign"] = _sign(session, fields)
    if form:
        query = "newSign=" + urllib.parse.quote(fields["newSign"])
        raw_fields = {k: v for k, v in fields.items() if k != "newSign"}
        payload = urllib.parse.urlencode(
            raw_fields, doseq=True, quote_via=urllib.parse.quote).encode()
    else:
        query = urllib.parse.urlencode(
            fields, doseq=True, quote_via=urllib.parse.quote)
        payload = None
    headers = _plaintext_headers(session, len(payload or b""), ts)
    req = urllib.request.Request(
        "https://app.dewu.com" + path + "?" + query,
        data=payload, method=method, headers=headers)
    try:
        resp = _opener(session).open(req, timeout=30)
        status = int(resp.status)
        raw = resp.read()
        response_sks = resp.headers.get("sks")
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
        raw = exc.read()
        response_sks = exc.headers.get("sks") if exc.headers else None
    except Exception as exc:
        logger.warning("community %s %s transport error: %s", method, path, exc)
        return 0, None

    if raw[:2] == b"\x1f\x8b":
        try:
            raw = gzip.decompress(raw)
        except OSError:
            pass

    # 搜索列表通常明文可解析；主页/内容列表可能返回 scheme0，CPrice 只要
    # 发出浏览行为，不需要解出社区内容。这里不能让解密失败影响预热。
    try:
        parsed = json.loads(raw.decode("utf-8", "replace"))
        if isinstance(parsed, dict) and isinstance(parsed.get("data"), str):
            from dewu572.crypto.resp import decrypt_response
            decoded, kind = decrypt_response(raw)
            if kind == "json":
                parsed = decoded
            else:
                parsed = {"_warmup_decoded": kind, "_sks": response_sks}
        return status, parsed if isinstance(parsed, dict) else None
    except Exception:
        return status, None


def _search_user_id(session: Any) -> int | None:
    keyword = random.choice(KEYWORDS)
    fields = {"keyword": keyword, "source": "1", "isNewStruct": "1"}
    status, body = _http(
        session, "POST", SEARCH_USERS_PATH, fields, form=True)
    if status != 200:
        logger.warning("community warmup search failed http=%s", status)
        return None
    data = body.get("data") if isinstance(body, dict) else None
    users = data.get("list") if isinstance(data, dict) else None
    candidates: list[int] = []
    for item in users or []:
        if not isinstance(item, dict):
            continue
        info = item.get("userInfo")
        if isinstance(info, dict) and info.get("userId"):
            candidates.append(int(info["userId"]))
    if not candidates:
        logger.warning("community warmup search returned no users keyword=%s", keyword)
        return None
    return random.choice(candidates[:10])


def _run_steps(session: Any) -> bool:
    user_id = _search_user_id(session)
    if not user_id:
        return False
    time.sleep(_REQUEST_GAP)
    status, _body = _http(session, "GET", PROFILE_VISIT_PATH, {
        "userId": str(user_id), "source": "profile"})
    if status != 200:
        logger.warning("community warmup profile_visit failed uid=%s http=%s",
                       user_id, status)
        return False
    time.sleep(_REQUEST_GAP)
    status, _body = _http(session, "GET", USER_CONTENTS_PATH, {
        "userId": str(user_id), "limit": "10", "tab": "0", "type": "0",
        "seenNum": "0", "gesture": "0", "showSpu": "0"})
    if status != 200:
        logger.warning("community warmup user_contents failed uid=%s http=%s",
                       user_id, status)
        return False
    return True


def warmup_once(session: Any) -> dict[str, Any]:
    """Run one visible-browsing warm-up round and persist a coarse state."""
    ok = False
    error = ""
    try:
        ok = _run_steps(session)
    except Exception as exc:  # noqa: BLE001 - warm-up cannot break CPrice startup
        error = f"{type(exc).__name__}: {exc}"
        logger.exception("community warmup crashed")
    state = {
        "last_run_at": int(time.time()),
        "ok": ok,
        "error": error,
        "steps": "search_users,profile_visit,user_contents",
    }
    _save_state(state)
    if ok:
        logger.info("community warmup completed; search 403 still needs "
                    "identity reputation/time to unlock")
    else:
        logger.warning("community warmup failed: %s", error or "upstream rejected")
    return state


def should_run(last_run_at: int | None) -> bool:
    if not last_run_at:
        return True
    return time.time() - int(last_run_at) >= MIN_RUN_INTERVAL


def start_background(session: Any) -> None:
    """Start a low-frequency daemon scheduler (one process, one thread)."""
    global _thread_started
    with _start_lock:
        if _thread_started:
            return
        _thread_started = True

    def loop() -> None:
        while True:
            state = _load_state()
            if should_run(state.get("last_run_at")):
                warmup_once(session)
            time.sleep(15 * 60)

    thread = threading.Thread(target=loop, name="community-warmup", daemon=True)
    thread.start()
