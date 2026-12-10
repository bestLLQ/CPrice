"""485 验证码自动通过 + DeepSeek 识图配置（业务与登录共用）。

- 业务请求：dewu572.client 在 code/HTTP 485 时回调 ``recover_business``，
  过码成功后重放原请求；每次请求最多 3 次（client.CAPTCHA_MAX_ATTEMPTS）。
- 登录请求：dewu_bridge._handle_485_and_retry 同样固定最多 3 次。
- 识图选择题(type3)/识别拖动题(type5) 用 DeepSeek 多模态兜底，配置来自
  设置页（db settings.deepseek），未配置时回退 ~/.config/dewu-captcha/vlm.json。
- 滑块(0/1)/旋转(2) 走本地 CV，不需要 DeepSeek。
"""
from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

from .paths import data_dir, profile_file, session_file

logger = logging.getLogger("cprice.captcha")

MAX_ATTEMPTS = 3  # 固定 3 次，不做可配置放大
_SOLVE_LOCK = threading.Lock()

DEFAULT_DEEPSEEK = {
    "enabled": False,
    "api_key": "",
    "base_url": "https://api.deepseek.com",
    "model": "deepseek-flash",
    "timeout": 20,
}


def deepseek_settings(raw: dict[str, Any] | None = None) -> dict[str, Any]:
    """读取设置页里的 DeepSeek 配置（含默认值兜底）。"""
    if raw is None:
        from . import db
        raw = db.get_settings().get("deepseek") or {}
    out = dict(DEFAULT_DEEPSEEK)
    if isinstance(raw, dict):
        out["enabled"] = bool(raw.get("enabled"))
        for key in ("api_key", "base_url", "model"):
            value = str(raw.get(key) or "").strip()
            if value:
                out[key] = value
        try:
            out["timeout"] = max(5.0, min(120.0, float(raw.get("timeout") or 20)))
        except (TypeError, ValueError):
            pass
    return out


def vlm_config_from_settings(settings: dict[str, Any] | None = None):
    """把设置页配置转成 captcha SDK 的 VlmConfig；未启用返回 None。"""
    cfg = deepseek_settings(settings)
    if not (cfg["enabled"] and cfg["api_key"]):
        return None
    from captcha.vlm import VlmConfig

    return VlmConfig(
        provider="deepseek",
        base_url=cfg["base_url"],
        model=cfg["model"],
        api_key=cfg["api_key"],
        timeout=float(cfg["timeout"]),
        json_mode=True,
        thinking="disabled",
    )


def _fallback_vlm_config():
    """设置页未配置时，兼容旧的本地配置文件 / 环境变量。"""
    try:
        from captcha.vlm import VlmConfig, local_config_path

        path = local_config_path()
        cfg = VlmConfig.from_env(config_path=path if path.is_file() else None)
        return cfg if cfg.configured else None
    except Exception:
        return None


def effective_vlm_config():
    return vlm_config_from_settings() or _fallback_vlm_config()


def _runs_dir() -> Path:
    d = data_dir() / "captcha_runs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _identity() -> tuple[dict[str, Any], dict[str, Any]]:
    """登录态 identity + 设备画像（过码需要 uuid/sk/屏幕/SoC）。"""
    import login572

    prof = json.loads(Path(profile_file()).read_text(encoding="utf-8"))
    st = login572.load_state(str(session_file()))
    if not st.get("uuid"):
        raise RuntimeError("缺少设备身份，请先登录")
    # session.json 顶层不一定带机型字段；用画像补齐，避免 android_ua(st)
    # 取不到 device_trait/android_version/build_id 直接 KeyError。
    for key in ("device_trait", "device_brand", "android_version", "build_id"):
        if not st.get(key) and prof.get(key):
            st[key] = prof[key]
    return st, prof


def _dump_result(workdir: Path, result: Any) -> None:
    """把每次作答的完整载荷（含 d 明文）落盘，失败也能复盘。"""
    try:
        public = getattr(result, "public", None)
        if not callable(public):
            return
        workdir.mkdir(parents=True, exist_ok=True)
        (workdir / "result.json").write_text(
            json.dumps(public(full_d=True), ensure_ascii=False, indent=2),
            encoding="utf-8")
    except Exception as exc:  # 落盘失败不影响过码主流程
        logger.warning("485 result.json 落盘失败: %s", exc)


def solve_business_485(body: dict[str, Any], sk: str = "", ua: str = "") -> dict[str, Any]:
    """对业务 485 响应执行 app_call -> 识题 -> app_verify，返回 {ok,...}。"""
    import login572
    from captcha.api import app_call
    from captcha.flow import solve_challenge
    from captcha.errors import CaptchaError, ChallengeExpired
    from captcha.models import parse_challenge, unwrap_response, verify_succeeded

    sid = login572.extract_sid(body)
    if not sid:
        return {"ok": False, "error": "485 响应缺少 sessionId"}
    st, prof = _identity()
    # 机型字段必须齐全：缺失直接报错让用户重建设备身份，
    # 绝不静默回退 KB2000（回退设备与业务请求矛盾必被判失败）。
    for key in ("device_trait", "device_brand"):
        if not str(prof.get(key) or "").strip():
            raise RuntimeError(f"设备画像缺少 {key}，请点击「重建设备身份」")
    if not sk:
        sk = str(st.get("sk") or prof.get("sk") or "")
    dev = {
        # bav 跟随业务版本 5.72.0；dss 用 KB2000 实弹基线 3.0（画像
        # 420dpi→2.625 会把 viewport 从 360x800 改成 411x914，导致
        # 旋转/滑块角度→CSS 位移映射偏移，答案被系统性判错）。
        "a": "1", "bcn": "dewu", "dss": login572.captcha_dss(prof),
        "bav": login572.CAPTCHA_BAV, "bcv": "1.3.1.250613", "webp": "1",
        "dme": prof["device_trait"], "dbra": prof["device_brand"],
        "nabi": "arm64-v8a", "dhw": login572.hardware_hint(prof.get("soc")),
        "dsb": "4296", "iaid": st["uuid"], "mf": "3,1,0,0",
        "lism": "0", "lisr": "0", "lish": "0", "bssm": "",
        "dtu": "myapp", "lang": "zh", "platform": "android",
        "userid": str(st.get("user_id") or ""),
    }
    # 按当前画像机型独立计算浏览器指纹（GPU/内存/UA），不再写死 KB2000。
    dev.update(login572.profile_device_hints(prof))
    if not ua:
        ua = login572.android_ua(st)
    # app_call 与 app_verify 必须同 UA（同一会话同一台设备）；
    # 不设置时 flow 会回退成写死 KB2000 的默认 Dalvik UA。
    dev["app_ua"] = ua
    data = body.get("data") or {}
    cfg = effective_vlm_config()
    base_no = str(data.get("no") or "1")
    type_value = str(data.get("type") or "0")
    from captcha.page import _gpu_for_device
    _vendor, _renderer = _gpu_for_device(dev)
    logger.info("485 过码开始 sid=%s… deepseek=%s bav=%s dss=%s",
                str(sid)[:12], (cfg.model if cfg else "未配置"),
                dev["bav"], dev["dss"])
    logger.info("485 设备指纹 dme=%s soc=%s ram=%sGB gpu=%s/%s",
                dev.get("dme"), dev.get("soc"), dev.get("ram_gb"),
                _vendor, _renderer)

    def _fetch() -> dict:
        resp, _info = app_call(sid, sk, dev, no=base_no,
                               type_value=type_value, ua=ua)
        if resp.get("code") != 1:
            logger.warning("485 app_call 失败: %s",
                           json.dumps(resp, ensure_ascii=False)[:200])
        return resp

    resp = _fetch()
    if resp.get("code") != 1:
        return {"ok": False, "error": "拉取验证码失败", "resp": resp}
    base = _runs_dir() / ("biz_" + time.strftime("%Y%m%d_%H%M%S"))
    workdir = base
    vr: dict[str, Any] = {}
    ctype: int | None = None
    # 实测：每个会话第一次 app_verify 固定回「请求异常，请重新校验」并下发新题，
    # 必须在同一 session 内继续作答（最多 MAX_ATTEMPTS 次），而不是失败即放弃。
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            ch = parse_challenge(resp)
        except ChallengeExpired:
            logger.info("485 题目已过期，同会话重新拉题 (第%d/%d次)",
                        attempt, MAX_ATTEMPTS)
            resp = _fetch()
            if resp.get("code") != 1:
                break
            continue
        ctype = ch.type
        logger.info("485 题型 type=%s(%s) 第%d/%d次", ch.type, ch.type_name,
                    attempt, MAX_ATTEMPTS)
        workdir = base / f"a{attempt}"
        result = solve_challenge(
            ch, sk=sk, device=dev, submit=True,
            user_id=str(st.get("user_id") or ""),
            workdir=workdir, vlm_mode="auto", vlm_config=cfg,
            ua=ua,
        )
        _dump_result(workdir, result)
        page = getattr(result, "page", None) or {}
        logger.info("485 解答 type=%s solution=%s d_source=%s d_len=%s",
                    ch.type, json.dumps(result.solution, ensure_ascii=False),
                    page.get("d_source"), getattr(result, "d_len", None))
        vr = result.response or {}
        ok = verify_succeeded(vr)
        logger.info("485 verify %s 第%d/%d次 code=%s msg=%s",
                    "通过" if ok else "未通过", attempt, MAX_ATTEMPTS,
                    vr.get("code"), vr.get("msg"))
        if ok:
            return {"ok": True, "type": ctype, "verify": vr,
                    "workdir": str(workdir)}
        msg = str(vr.get("msg") or "")
        if "存在异常" in msg:
            logger.warning("485 触发风控话术（%s），停止重试", msg)
            break
        if vr.get("code") == 0 and ("过期" in msg or "expired" in msg.lower()):
            logger.info("485 会话已过期，同会话重新拉题")
            resp = _fetch()
            if resp.get("code") != 1:
                break
            continue
        # 失败响应里若带新题（bgImage/image/bgList 全换），同 session 续答。
        try:
            nd = unwrap_response(vr)
        except CaptchaError:
            nd = None
        if isinstance(nd, dict) and (nd.get("bgImage") or nd.get("image")
                                     or nd.get("bgList")):
            logger.info("485 服务端下发新题，同会话继续作答(no=%s)", nd.get("no"))
            nd.setdefault("sessionId", sid)
            resp = {"code": 1, "data": nd}
            continue
        break
    return {"ok": False, "type": ctype, "verify": vr, "workdir": str(workdir)}


def recover_business(session, body: dict[str, Any]) -> bool:
    """dewu572.client 的 485 钩子：串行过码，成功返回 True 让协议层重放。"""
    if not _SOLVE_LOCK.acquire(blocking=False):
        # 已有别的线程在过码：等它完成后直接重试业务（大概率已放行）。
        logger.info("485 过码进行中，等待其它线程完成")
        with _SOLVE_LOCK:
            return True
    try:
        out = solve_business_485(
            body,
            sk=str(session.headers.get("SK") or session.headers.get("sk") or ""),
            ua=str(session.headers.get("User-Agent") or ""),
        )
        return bool(out.get("ok"))
    except Exception as exc:  # noqa: BLE001 - 组件缺失/网络失败不能掩盖 485
        logger.warning("485 自动过码失败: %s", exc)
        return False
    finally:
        _SOLVE_LOCK.release()


def solve_login_485(sid: str, state: dict[str, Any], prof: dict[str, Any]) -> dict[str, Any]:
    """登录路径过码，复用设置页 DeepSeek 配置。"""
    import login572

    cfg = effective_vlm_config()
    with _SOLVE_LOCK:
        logger.info("登录 485 过码 sid=%s… deepseek=%s", str(sid)[:12],
                    (cfg.model if cfg else "未配置"))
        out = login572.solve_485(sid, state, prof, vlm_config=cfg)
        from .dewu_bridge import _as_response_dict

        out = _as_response_dict(out)
    logger.info("登录 485 %s type=%s", "通过" if out.get("ok") else "未通过",
                out.get("type"))
    return out


def test_deepseek(settings: dict[str, Any] | None = None) -> dict[str, Any]:
    """设置页「测试连通」：发一条最小 chat/completions 请求验证 key/model。"""
    from captcha.vlm import _headers, _post_json

    cfg = vlm_config_from_settings(settings)
    if cfg is None:
        return {"ok": False, "msg": "请先启用 DeepSeek 并填写 API Key"}
    payload = {
        "model": cfg.model,
        "max_tokens": 8,
        "messages": [{"role": "user", "content": "回复：ok"}],
    }
    if cfg.thinking:
        payload["thinking"] = {"type": cfg.thinking}
    t0 = time.perf_counter()
    try:
        resp = _post_json(cfg.endpoint, payload, _headers(cfg), float(cfg.timeout))
    except Exception as exc:  # noqa: BLE001 - 测试接口必须回结构化错误
        logger.warning("DeepSeek 连通测试失败: %s", exc)
        return {"ok": False, "msg": str(exc)[:300]}
    ms = int((time.perf_counter() - t0) * 1000)
    model = str(resp.get("model") or cfg.model)
    logger.info("DeepSeek 连通测试成功 model=%s %dms", model, ms)
    return {"ok": True, "msg": f"连通正常（{model}，{ms}ms）", "model": model, "elapsed_ms": ms}
