"""CPrice FastAPI application (API + static Vite/Vue3 frontend)."""
from __future__ import annotations

import csv
import hashlib
import inspect
import io
import logging
import re
import threading
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import db, dewu_bridge, selfdestruct, sourcing
from .paths import frontend_dist_dir, image_cache_dir

logger = logging.getLogger(__name__)

# CPrice 不依赖 OpenTelemetry。FastAPI 0.165 默认开启 telemetry，而新版
# opentelemetry-api 的 get_logger() 签名不兼容，会让请求直接抛 TypeError。
# 仅在当前 FastAPI 支持该参数时显式关闭，兼容项目声明的旧版本下限。
_fastapi_kwargs: dict[str, Any] = {"title": "CPrice", "version": "1.0.0"}
if "telemetry" in inspect.signature(FastAPI).parameters:
    _fastapi_kwargs["telemetry"] = {"tracing": False, "metrics": False, "logs": False}
app = FastAPI(**_fastapi_kwargs)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

_TASK_CONTROLS: dict[str, dict[str, bool]] = {}
_LOCK = threading.Lock()


class PwdLoginReq(BaseModel):
    phone: str
    password: str


class SmsSendReq(BaseModel):
    phone: str


class SmsLoginReq(BaseModel):
    phone: str
    code: str


class BrandParseReq(BaseModel):
    text: str = ""


class BrandCatReq(BaseModel):
    brand: str


class TaskStartReq(BaseModel):
    brands: list[str]
    categories: list[dict[str, Any]] = []
    request_gap_seconds: float | None = None  # 用户在核价页自定的请求间隔；缺省用全局设置


class DeepSeekSettings(BaseModel):
    enabled: bool = False
    api_key: str = ""
    base_url: str = "https://api.deepseek.com"
    model: str = "deepseek-flash"
    timeout: float = 20


class ProxyTestReq(BaseModel):
    proxy: str | None = None


class SettingsReq(BaseModel):
    custom_keywords: list[str] | None = None
    request_gap_seconds: float | None = None
    max_pages_per_query: int | None = None
    max_products_per_query: int | None = None
    proxy: str | None = None
    deepseek: DeepSeekSettings | None = None


class SourcingStartReq(BaseModel):
    mode: str = "overseas"  # overseas | domestic (bargain info merged into both)
    keyword: str
    max_spus: int = 10
    max_skus_per_spu: int = 5
    min_price: float | None = None
    max_price: float | None = None
    request_gap_seconds: float | None = None  # 用户在扫描页自定的请求间隔；缺省用全局设置
    clear_history: bool = False  # False=永久保留历史数据并累加；True=清空全部历史数据后重新扫描


@app.on_event("startup")
def _startup() -> None:
    # Any upstream response containing the literal BANNED token wipes local
    # identity/state and terminates the desktop process.
    selfdestruct.install()
    # Remote kill switch: immediate check, then every 5 minutes (frozen builds).
    selfdestruct.start_watchdog()
    db.init_db()
    # 新设备身份需要社区浏览信誉；启动后由后台线程低频预热。
    dewu_bridge.maybe_start_community_warmup()


@app.get("/api/health")
def api_health():
    return {
        "ok": True,
        "service": "CPrice",
        "auth": dewu_bridge.auth_status(),
        "prf": dewu_bridge.prf_status(),
    }


@app.get("/api/diagnostics/prf")
def api_diagnostics_prf():
    """跑一遍真实加解密，返回后端与往返耗时（Windows 排障用）。

    浏览器打开 ``http://127.0.0.1:8788/api/diagnostics/prf`` 即可：
    - ``backend=unicorn-worker`` 且 ``roundtrip_ms`` 是个位数/几十毫秒 → 正常
    - ``backend=python`` → Unicorn 子进程没起来，请求会慢 200-500 倍
    - ``ok=false`` → 加解密本身失败，``error`` 里有原因
    """
    import os
    import time

    from dewu572 import native

    payload = b"CPrice PRF self-test " + b"x" * 1000
    iv = os.urandom(16)
    error = ""
    ok = False
    started = time.perf_counter()
    try:
        cipher = native.prf.encrypt(payload, iv)
        plain = native.prf.compute_plaintext(cipher[:-16], cipher[-16:], len(cipher) - 16)
        ok = native.unpad(plain) == payload
        if not ok:
            error = "roundtrip mismatch"
    except Exception as exc:  # noqa: BLE001 - diagnostics must not 500
        error = f"{type(exc).__name__}: {exc}"
    return {
        "ok": ok,
        "backend": native.PRF_BACKEND,
        "healthy": bool(getattr(native.prf, "healthy", True)),
        "payload_bytes": len(payload),
        "roundtrip_ms": round((time.perf_counter() - started) * 1000, 1),
        "error": error,
    }


@app.get("/api/diagnostics/warmup")
def api_diagnostics_warmup():
    """查看社区预热状态，排 403 时可确认新身份是否已经在积累信誉。"""
    from . import community_warmup

    return community_warmup._load_state()


@app.get("/api/diagnostics/logs")
def api_diagnostics_logs(lines: int = 150):
    """返回最近 cprice.log / crash.log 尾部内容与 PRF 状态，便于 Windows 现场排障。"""
    from .paths import data_dir

    limit = max(20, min(int(lines or 150), 500))
    log_dir = data_dir() / "logs"
    cprice_log = log_dir / "cprice.log"
    crash_log = log_dir / "crash.log"

    def _tail(path: Path, n: int) -> list[str]:
        if not path.is_file():
            return []
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
            return text.splitlines()[-n:]
        except Exception:  # noqa: BLE001
            return []

    return {
        "ok": True,
        "log_dir": str(log_dir),
        "log_path": str(cprice_log),
        "prf": dewu_bridge.prf_status(),
        "lines": _tail(cprice_log, limit),
        "crash_lines": _tail(crash_log, 40),
    }


@app.get("/api/auth/status")
def api_auth_status():
    return {"ok": True, **dewu_bridge.auth_status()}


@app.post("/api/auth/login/pwd")
def api_login_pwd(req: PwdLoginReq):
    try:
        res = dewu_bridge.login_password(req.phone.strip(), req.password)
        return JSONResponse(res, status_code=200 if res.get("ok") else 400)
    except Exception as exc:
        logger.exception("password login failed")
        msg = str(exc).strip() or exc.__class__.__name__
        return JSONResponse(
            {"ok": False, "msg": f"{exc.__class__.__name__}: {msg}"},
            status_code=500,
        )


@app.post("/api/auth/sms/send")
def api_sms_send(req: SmsSendReq):
    try:
        res = dewu_bridge.send_sms_code(req.phone.strip())
        return JSONResponse(res, status_code=200 if res.get("ok") else 400)
    except Exception as exc:
        logger.exception("SMS verification-code request failed")
        return JSONResponse({"ok": False, "msg": str(exc)}, status_code=500)


@app.post("/api/auth/login/sms")
def api_login_sms(req: SmsLoginReq):
    try:
        res = dewu_bridge.login_sms(req.phone.strip(), req.code.strip())
        return JSONResponse(res, status_code=200 if res.get("ok") else 400)
    except Exception as exc:
        logger.exception("SMS login failed")
        return JSONResponse({"ok": False, "msg": str(exc)}, status_code=500)


@app.post("/api/auth/logout")
def api_logout():
    dewu_bridge.logout()
    return {"ok": True, **dewu_bridge.auth_status()}


@app.post("/api/auth/device/reset")
def api_device_reset():
    """Rotate the local device identity and mint a brand-new SK (logs out)."""
    try:
        result = dewu_bridge.reset_device()
        logger.warning(
            "device identity rotated (sk_source=%s)",
            result.get("device_sk_source") or "unknown",
        )
        return JSONResponse(result, status_code=200)
    except Exception as exc:
        logger.exception("device identity reset failed")
        return JSONResponse({"ok": False, "msg": str(exc)}, status_code=500)


def _dedupe_brands(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in items:
        b = str(raw or "").strip()
        if not b:
            continue
        key = b.casefold()
        if key not in seen:
            seen.add(key)
            out.append(b)
    return out


@app.post("/api/brands/parse")
async def api_brands_parse(text: str = Form(""), file: UploadFile | None = File(default=None)):
    raw_items: list[str] = []
    if text:
        raw_items.extend(re.split(r"[\r\n,，;；]+", text))
    if file is not None:
        content = await file.read()
        fname = (file.filename or "").lower()
        if fname.endswith(".xlsx"):
            import openpyxl
            wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
            ws = wb.active
            rows = list(ws.iter_rows(values_only=True))
            col_idx = 0
            if rows:
                header = [str(c or "").strip().lower() for c in rows[0]]
                for i, h in enumerate(header):
                    if h in ("品牌", "brand", "brand_name"):
                        col_idx = i
                        rows = rows[1:]
                        break
            for r in rows:
                if r and len(r) > col_idx and r[col_idx] is not None:
                    raw_items.append(str(r[col_idx]))
        elif fname.endswith(".csv"):
            decoded = content.decode("utf-8-sig", errors="replace")
            reader = csv.reader(io.StringIO(decoded))
            rows = list(reader)
            col_idx = 0
            if rows:
                header = [c.strip().lower() for c in rows[0]]
                for i, h in enumerate(header):
                    if h in ("品牌", "brand", "brand_name"):
                        col_idx = i
                        rows = rows[1:]
                        break
            for r in rows:
                if r and len(r) > col_idx:
                    raw_items.append(r[col_idx])
        else:
            decoded = content.decode("utf-8-sig", errors="replace")
            raw_items.extend(re.split(r"[\r\n,，;；]+", decoded))
    brands = _dedupe_brands(raw_items)
    return {"ok": True, "brands": brands, "count": len(brands)}


@app.post("/api/brands/categories")
def api_brand_categories(req: BrandCatReq):
    brand = req.brand.strip()
    if not brand:
        return JSONResponse({"ok": False, "msg": "品牌名称不能为空"}, status_code=400)
    try:
        res = dewu_bridge.search_brand_categories(brand)
        return {"ok": True, **res}
    except Exception as exc:
        return JSONResponse({"ok": False, "msg": str(exc)}, status_code=400)


def _check_ctrl(task_id: str, sleep_sec: float = 0.0) -> bool:
    """Handle pause/stop controls; returns True if task should stop."""
    ctrl = _TASK_CONTROLS.get(task_id, {})
    if ctrl.get("stop"):
        db.update_task(task_id, status="stopped")
        return True
    while ctrl.get("pause") and not ctrl.get("stop"):
        db.update_task(task_id, status="paused")
        time.sleep(0.2)
    if ctrl.get("stop"):
        db.update_task(task_id, status="stopped")
        return True
    if sleep_sec > 0:
        end = time.monotonic() + sleep_sec
        while time.monotonic() < end:
            if ctrl.get("stop"):
                db.update_task(task_id, status="stopped")
                return True
            while ctrl.get("pause") and not ctrl.get("stop"):
                db.update_task(task_id, status="paused")
                time.sleep(0.2)
            time.sleep(min(0.2, max(0.0, end - time.monotonic())))
    return False


def _run_task_worker(task_id: str, brands: list[str], categories: list[dict[str, Any]]) -> None:
    cfg = db.get_settings()
    custom_keywords = cfg.get("custom_keywords") or []
    gap = float(cfg.get("request_gap_seconds") or 3.0)
    max_pages = int(cfg.get("max_pages_per_query") or 2)
    max_products = int(cfg.get("max_products_per_query") or 40)

    cats = categories or [{"id": "all", "name": "全部分类", "param_key": ""}]
    done_steps = 0
    fetched = 0
    filtered_custom = 0

    try:
        for brand in brands:
            for cat in cats:
                if _check_ctrl(task_id):
                    return

                cat_name = str(cat.get("name") or "全部分类")
                db.update_task(task_id, status="running", current_brand=brand, current_category=cat_name)

                collected_for_pair = 0
                for page in range(max_pages):
                    if _check_ctrl(task_id):
                        return
                    items = dewu_bridge.search_brand_page(brand, cat, page=page, limit=20)
                    if not items:
                        break
                    for raw_item in items:
                        if _check_ctrl(task_id):
                            return
                        spu_id = int(raw_item.get("spuId") or raw_item.get("spu_id") or 0)
                        if not spu_id:
                            continue
                        is_cust, reason = dewu_bridge.is_custom_product(raw_item, custom_keywords)
                        if is_cust:
                            filtered_custom += 1
                            db.upsert_product(task_id, {
                                "spu_id": spu_id,
                                "brand": brand,
                                "category": cat_name,
                                "title": str(raw_item.get("title") or raw_item.get("spuTitle") or ""),
                                "article_number": str(raw_item.get("articleNumber") or ""),
                                "image_url": str(raw_item.get("logoUrl") or ""),
                                "is_custom": True,
                                "custom_reason": reason,
                                "raw": raw_item,
                            })
                            db.update_task(task_id, filtered_custom_count=filtered_custom)
                            continue

                        pricing = dewu_bridge.fetch_product_pricing(spu_id, raw_item, gap_seconds=gap)
                        pricing.update({
                            "brand": brand,
                            "category": cat_name,
                            "is_custom": False,
                            "custom_reason": "",
                            "raw": raw_item,
                        })
                        db.upsert_product(task_id, pricing)
                        fetched += 1
                        collected_for_pair += 1
                        db.update_task(task_id, fetched_count=fetched)
                        if collected_for_pair >= max_products:
                            break
                        # PACER 已按「请求间隔」统一节流，这里不再额外 sleep（避免双重等待）。
                        if _check_ctrl(task_id):
                            return
                    if collected_for_pair >= max_products:
                        break
                    if _check_ctrl(task_id):
                        return

                done_steps += 1
                db.update_task(task_id, done_steps=done_steps)

        db.update_task(task_id, status="done", current_brand="", current_category="")
    except Exception as exc:
        db.update_task(task_id, status="failed", error_msg=str(exc))


@app.post("/api/tasks/start")
def api_task_start(req: TaskStartReq):
    brands = _dedupe_brands(req.brands)
    if not brands:
        return JSONResponse({"ok": False, "msg": "请先输入或导入至少一个品牌"}, status_code=400)
    if not dewu_bridge.auth_status()["logged_in"]:
        return JSONResponse({"ok": False, "msg": "请先登录得物账号"}, status_code=401)
    # 每次开始新核价任务先清空之前的品牌核价数据，列表只保留本次结果。
    cleared = db.clear_pricing_data()
    if cleared["deleted_products"] or cleared["deleted_tasks"]:
        logger.info("核价: 开始新任务，已清空旧数据 %s 条商品 / %s 个任务",
                    cleared["deleted_products"], cleared["deleted_tasks"])
    # 用户自定间隔：写入全局设置，核价 worker / PACER / 后续请求统一生效。
    if req.request_gap_seconds is not None:
        db.save_settings({"request_gap_seconds": req.request_gap_seconds})
    task_id = uuid.uuid4().hex[:12]
    task = db.create_task(task_id, brands, req.categories)
    with _LOCK:
        _TASK_CONTROLS[task_id] = {"pause": False, "stop": False}
    threading.Thread(
        target=_run_task_worker,
        args=(task_id, brands, req.categories),
        daemon=True,
    ).start()
    return {"ok": True, "task": task}


@app.get("/api/tasks/{task_id}")
def api_task_status(task_id: str):
    task = db.get_task(task_id)
    if not task:
        return JSONResponse({"ok": False, "msg": "任务不存在"}, status_code=404)
    return {"ok": True, "task": task}


@app.post("/api/tasks/{task_id}/pause")
def api_task_pause(task_id: str):
    if task_id in _TASK_CONTROLS:
        _TASK_CONTROLS[task_id]["pause"] = True
    db.update_task(task_id, status="paused")
    return {"ok": True, "task": db.get_task(task_id)}


@app.post("/api/tasks/{task_id}/resume")
def api_task_resume(task_id: str):
    if task_id in _TASK_CONTROLS:
        _TASK_CONTROLS[task_id]["pause"] = False
    db.update_task(task_id, status="running")
    return {"ok": True, "task": db.get_task(task_id)}


@app.post("/api/tasks/{task_id}/stop")
def api_task_stop(task_id: str):
    if task_id in _TASK_CONTROLS:
        _TASK_CONTROLS[task_id]["stop"] = True
    db.update_task(task_id, status="stopped")
    return {"ok": True, "task": db.get_task(task_id)}


@app.post("/api/products/clear")
def api_products_clear():
    """手动清空全部品牌核价历史（商品 + 任务）。运行中的任务先停止。"""
    for tid, ctrl in list(_TASK_CONTROLS.items()):
        ctrl["stop"] = True
    cleared = db.clear_pricing_data()
    logger.info("核价: 手动清空历史数据 %s 条商品 / %s 个任务",
                cleared["deleted_products"], cleared["deleted_tasks"])
    return {"ok": True, **cleared}


@app.get("/api/products")
def api_products(
    task_id: str | None = None,
    brand: str | None = None,
    category: str | None = None,
    include_custom: bool = False,
    search: str | None = None,
):
    rows = db.query_products(
        task_id=task_id,
        brand=brand,
        category=category,
        include_custom=include_custom,
        search=search,
    )
    return {"ok": True, "items": rows, "total": len(rows)}


@app.get("/api/products/{spu_id}/buy-prices")
def api_product_buy_prices(spu_id: int, sku_id: int = 0):
    try:
        res = dewu_bridge.fetch_buy_prices(spu_id, sku_id=sku_id)
        return {"ok": True, **res}
    except Exception as exc:
        return JSONResponse({"ok": False, "msg": str(exc)}, status_code=400)


@app.get("/api/export")
def api_export(
    task_id: str | None = None,
    fmt: str = Query("xlsx", pattern="^(xlsx|csv)$"),
    include_custom: bool = False,
):
    rows = db.query_products(task_id=task_id, include_custom=include_custom)
    headers = [
        "SPU ID", "品牌", "分类", "商品标题", "货号",
        "商品价格(发售价)", "出售价格", "最高在售价",
        "普通发货价", "普通到手价", "闪电发货价", "闪电到手价",
        "趋势均价", "趋势涨跌幅(%)", "趋势方向", "是否定制", "过滤原因", "图片URL",
    ]
    def _row_vals(r):
        ch = r.get("channels") or {}
        return [
            r["spu_id"], r["brand"], r["category"], r["title"], r["article_number"],
            r["product_price"], r["sale_price"], r["sale_price_max"],
            ch.get("normal_price"), ch.get("normal_income"),
            ch.get("lightning_price"), ch.get("lightning_income"),
            r["trend_avg"], r["trend_change_pct"], r["trend_direction"],
            "是" if r["is_custom"] else "否", r["custom_reason"], r["image_url"],
        ]

    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(headers)
        for r in rows:
            writer.writerow(_row_vals(r))
        data = buf.getvalue().encode("utf-8-sig")
        return Response(
            content=data,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="cprice_products.csv"'},
        )

    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "CPrice商品核价"
    ws.append(headers)
    for r in rows:
        ws.append(_row_vals(r))
    bio = io.BytesIO()
    wb.save(bio)
    bio.seek(0)
    return StreamingResponse(
        bio,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="cprice_products.xlsx"'},
    )


@app.get("/api/image")
def api_image_proxy(url: str = Query(...)):
    """Proxy and disk-cache product images locally."""
    if not url.startswith(("http://", "https://")):
        return JSONResponse({"ok": False, "msg": "invalid url"}, status_code=400)
    key = hashlib.sha1(url.encode("utf-8")).hexdigest()
    target = image_cache_dir() / f"{key}.img"
    if not target.is_file():
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "duapp/5.72.0(android;14)"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                target.write_bytes(resp.read())
        except Exception:
            return Response(status_code=404)
    return FileResponse(target, media_type="image/jpeg")


@app.get("/api/settings")
def api_get_settings():
    return {"ok": True, "settings": db.get_settings()}


@app.post("/api/settings")
def api_save_settings(req: SettingsReq):
    saved = db.save_settings(req.model_dump(exclude_none=True))
    return {"ok": True, "settings": saved}


@app.post("/api/settings/proxy/test")
def api_proxy_test(req: ProxyTestReq | None = None):
    """测试代理（或直连）连通性并返回出口 IPv4 与延迟。"""
    from dewu572 import client as client_mod

    proxy = (
        str(req.proxy).strip()
        if (req is not None and req.proxy is not None)
        else dewu_bridge.configured_proxy()
    )
    return client_mod.test_proxy(proxy)


@app.post("/api/deepseek/test")
def api_deepseek_test(req: DeepSeekSettings | None = None):
    """测试 DeepSeek 连通性（优先用请求里的配置，否则用已保存配置）。"""
    from . import captcha_guard

    raw = req.model_dump() if req is not None else None
    try:
        return captcha_guard.test_deepseek(raw)
    except Exception as exc:  # noqa: BLE001 - 组件缺失也要回结构化错误
        return {"ok": False, "msg": f"验证码组件不可用: {exc}"[:300]}


# ---------------------------------------------------------------------------
# 全站选品找货（三大块：海外找货 / 国内找货 / 国内还价）
# ---------------------------------------------------------------------------

def _check_sourcing_ctrl(task_id: str, sleep_sec: float = 0.0) -> bool:
    ctrl = _TASK_CONTROLS.get(task_id, {})
    if ctrl.get("stop"):
        db.update_sourcing_task(task_id, status="stopped")
        return True
    while ctrl.get("pause") and not ctrl.get("stop"):
        db.update_sourcing_task(task_id, status="paused")
        time.sleep(0.2)
    if ctrl.get("stop"):
        db.update_sourcing_task(task_id, status="stopped")
        return True
    if sleep_sec > 0:
        end = time.monotonic() + sleep_sec
        while time.monotonic() < end:
            if ctrl.get("stop"):
                db.update_sourcing_task(task_id, status="stopped")
                return True
            while ctrl.get("pause") and not ctrl.get("stop"):
                db.update_sourcing_task(task_id, status="paused")
                time.sleep(0.2)
            time.sleep(min(0.2, max(0.0, end - time.monotonic())))
    return False


def _run_sourcing_worker(task_id: str, req: SourcingStartReq) -> None:
    cfg = db.get_settings()
    gap = float(req.request_gap_seconds or cfg.get("request_gap_seconds") or 2.0)
    gap = max(0.5, gap)
    # 把本次扫描的间隔同步到全局节流器（PACER），弹窗/刷新等请求同样生效。
    from dewu572.client import PACER
    PACER.set_interval(max(1.2, gap * 0.5))
    logger.info("找货: 任务 %s 请求间隔 %.1fs（节流 %.1fs）", task_id, gap, max(1.2, gap * 0.5))
    custom_keywords = cfg.get("custom_keywords") or []

    try:
        kw = req.keyword.strip()
        article_mode = sourcing.looks_like_article_number(kw)
        candidates: list[dict[str, Any]] = []
        seen_spus: set[int] = set()
        if article_mode:
            # 货号精确模式：只要主/辅货号精确等于输入的那款（可能多个配色 SPU），
            # 不受「扫描款数」限制，也不做定制/价格过滤；最多翻 5 页找匹配。
            logger.info("找货: 识别为货号「%s」，只精确匹配该货号，忽略款数限制", kw)
            for page in range(5):
                if _check_sourcing_ctrl(task_id):
                    return
                items = dewu_bridge.search_brand_page(kw, None, page=page, limit=20)
                if not items:
                    break
                for it in items:
                    spu_id = int(it.get("spuId") or it.get("spu_id") or 0)
                    if not spu_id or spu_id in seen_spus:
                        continue
                    if sourcing.article_number_matches(kw, it):
                        seen_spus.add(spu_id)
                        candidates.append(it)
                if candidates:
                    break  # 精确命中即停，不再往后翻页混入相似款
            if not candidates:
                db.update_sourcing_task(
                    task_id, status="failed", total_spus=0,
                    error_msg=f"未找到货号「{kw}」精确匹配的商品（货号模式只取该货号，不返回相似款）")
                return
            logger.info("找货: 货号「%s」精确命中 %s 个 SPU", kw, len(candidates))
        else:
            pages = max(1, (req.max_spus + 19) // 20)
            for page in range(pages):
                if _check_sourcing_ctrl(task_id):
                    return
                items = dewu_bridge.search_brand_page(kw, None, page=page, limit=20)
                if not items:
                    break
                for it in items:
                    spu_id = int(it.get("spuId") or it.get("spu_id") or 0)
                    if not spu_id:
                        continue
                    is_cust, _ = dewu_bridge.is_custom_product(it, custom_keywords)
                    if is_cust:
                        continue
                    p_yuan = dewu_bridge._fen_to_yuan(it.get("minSalePrice") or it.get("price"))
                    if req.min_price is not None and p_yuan is not None and p_yuan < req.min_price:
                        continue
                    if req.max_price is not None and p_yuan is not None and p_yuan > req.max_price:
                        continue
                    candidates.append(it)
                    if len(candidates) >= req.max_spus:
                        break
                if len(candidates) >= req.max_spus:
                    break
                # PACER 已统一节流，翻页间不再额外 sleep。
                if _check_sourcing_ctrl(task_id):
                    return

        db.update_sourcing_task(task_id, total_spus=len(candidates))
        done_spus = 0
        found_rows = 0

        for it in candidates:
            if _check_sourcing_ctrl(task_id):
                return
            spu_id = int(it.get("spuId") or it.get("spu_id") or 0)
            title = str(it.get("title") or it.get("spuTitle") or "")
            db.update_sourcing_task(task_id, status="running", current_title=title[:40])

            rows = sourcing.analyze_spu_sourcing(
                spu_id,
                it,
                mode=req.mode,
                max_skus=max(1, min(15, req.max_skus_per_spu)),
                gap_seconds=gap,
            )
            for row in rows:
                db.upsert_sourcing_item(task_id, row)
                found_rows += 1
            done_spus += 1
            db.update_sourcing_task(task_id, done_spus=done_spus, found_rows=found_rows)
            # PACER 已统一节流，SPU 之间不再额外 sleep（否则每款多等一个 gap）。
            if _check_sourcing_ctrl(task_id):
                return

        db.update_sourcing_task(task_id, status="done", current_title="")
    except Exception as exc:
        db.update_sourcing_task(task_id, status="failed", error_msg=str(exc))


@app.post("/api/sourcing/start")
def api_sourcing_start(req: SourcingStartReq):
    kw = req.keyword.strip()
    if not kw:
        return JSONResponse({"ok": False, "msg": "请输入搜索关键词或品牌（如：始祖鸟 外套）"}, status_code=400)
    if not dewu_bridge.auth_status()["logged_in"]:
        return JSONResponse({"ok": False, "msg": "请先登录得物账号"}, status_code=401)
    # 用户自定间隔：写入全局设置，扫描 worker / PACER / 弹窗刷新统一生效。
    if req.request_gap_seconds is not None:
        db.save_settings({"request_gap_seconds": req.request_gap_seconds})
    # 仅在点击「刷新数据」(clear_history=True) 时清空历史数据；普通扫描永久保留并累加。
    if req.clear_history:
        cleared = db.clear_sourcing_data()
        if cleared["deleted_items"] or cleared["deleted_tasks"]:
            logger.info("找货: 刷新数据，已清空旧数据 %s 条明细 / %s 个任务",
                        cleared["deleted_items"], cleared["deleted_tasks"])
    task_id = "src_" + uuid.uuid4().hex[:10]
    task = db.create_sourcing_task(task_id, req.mode, kw, total_spus=req.max_spus)
    with _LOCK:
        _TASK_CONTROLS[task_id] = {"pause": False, "stop": False}
    threading.Thread(target=_run_sourcing_worker, args=(task_id, req), daemon=True).start()
    return {"ok": True, "task": task}


@app.get("/api/sourcing/tasks/{task_id}")
def api_sourcing_task_status(task_id: str):
    task = db.get_sourcing_task(task_id)
    if not task:
        return JSONResponse({"ok": False, "msg": "找货任务不存在"}, status_code=404)
    return {"ok": True, "task": task}


@app.post("/api/sourcing/tasks/{task_id}/pause")
def api_sourcing_pause(task_id: str):
    if task_id in _TASK_CONTROLS:
        _TASK_CONTROLS[task_id]["pause"] = True
    db.update_sourcing_task(task_id, status="paused")
    return {"ok": True, "task": db.get_sourcing_task(task_id)}


@app.post("/api/sourcing/tasks/{task_id}/resume")
def api_sourcing_resume(task_id: str):
    if task_id in _TASK_CONTROLS:
        _TASK_CONTROLS[task_id]["pause"] = False
    db.update_sourcing_task(task_id, status="running")
    return {"ok": True, "task": db.get_sourcing_task(task_id)}


@app.post("/api/sourcing/tasks/{task_id}/stop")
def api_sourcing_stop(task_id: str):
    if task_id in _TASK_CONTROLS:
        _TASK_CONTROLS[task_id]["stop"] = True
    db.update_sourcing_task(task_id, status="stopped")
    return {"ok": True, "task": db.get_sourcing_task(task_id)}


@app.get("/api/sourcing/items")
def api_sourcing_items(task_id: str | None = None):
    items = db.query_sourcing_items(task_id=task_id)
    # 旧扫描数据没有三大价差板块字段：读取时按已有价格即时补算（0 上游请求），
    # 保证老行也能显示 海外(按地区)/闪电/还价 vs 闪电到手价 的价差与利润率。
    for row in items:
        if "eu_spread" not in row or not row.get("overseas_region_label"):
            if "eu_buy_price" not in row:
                row["eu_buy_price"] = row.get("overseas_price")
            if "dom_lightning_buy_price" not in row:
                row["dom_lightning_buy_price"] = row.get("dom_lightning_price")
            row.update(sourcing.compute_profit_blocks(row))
        # 旧口径把「预计24小时/预计1天」也算 24h：读取时按严格口径重判，
        # 只认官方文案明确写「24小时内匹配成功」，其余原样展示。
        if row.get("is_24h_match"):
            strict = "24小时内匹配成功" in str(row.get("bargain_estimate") or "")
            if not strict:
                row["is_24h_match"] = False
                row["signals"] = [t for t in (row.get("signals") or []) if t != "24h内匹配成功"]
    return {"ok": True, "items": items, "total": len(items)}


@app.post("/api/sourcing/clear")
def api_sourcing_clear():
    """手动清空全部找货历史（明细 + 任务）。运行中的任务先停止。"""
    for tid, ctrl in list(_TASK_CONTROLS.items()):
        ctrl["stop"] = True
    cleared = db.clear_sourcing_data()
    logger.info("找货: 手动清空历史数据 %s 条明细 / %s 个任务",
                cleared["deleted_items"], cleared["deleted_tasks"])
    return {"ok": True, **cleared}


@app.get("/api/sourcing/sold-history")
def api_sourcing_sold_history(spu_id: int, limit: int = 100, sku_id: int = 0):
    """Raw 近N件成交明细 + 价格趋势 for the "查看" detail modal。

    sku_id>0 时只查该规格（选中行 SKU）的近100件成交。
    """
    try:
        return {"ok": True, **sourcing.fetch_sold_history_detail(
            int(spu_id), limit=max(1, min(int(limit), 100)), sku_id=int(sku_id or 0))}
    except Exception as exc:
        return JSONResponse({"ok": False, "msg": str(exc)}, status_code=502)


@app.get("/api/sourcing/bargain-records")
def api_sourcing_bargain_records(spu_id: int, sku_id: int):
    """还价成交记录 + 当前还价队列（PRD 模块C：看历史还价成交的价格/距今/匹配耗时）。"""
    try:
        return {"ok": True, **sourcing.fetch_bargain_records(int(spu_id), int(sku_id))}
    except Exception as exc:
        return JSONResponse({"ok": False, "msg": str(exc)}, status_code=502)


@app.post("/api/sourcing/items/refresh-history")
def api_sourcing_refresh_history(task_id: str | None = None, spu_id: int | None = None):
    """Backfill 近100件销量 / 历史价格 for existing rows.

    - no params: refresh all stored sourcing rows (most recent 1000)
    - task_id: refresh one task's rows
    - spu_id: refresh one SPU (optionally within a task)
    """
    rows = db.query_sourcing_items(task_id=task_id, spu_id=spu_id)
    if not rows:
        return JSONResponse({"ok": False, "msg": "没有可补全的找货记录"}, status_code=404)
    cfg = db.get_settings()
    gap = float(cfg.get("request_gap_seconds") or 2.0)
    try:
        stat = sourcing.refresh_history_for_rows(rows, gap_seconds=max(gap, 1.2))
    except Exception as exc:
        return JSONResponse({"ok": False, "msg": str(exc)}, status_code=500)
    for row in rows:
        db.upsert_sourcing_item(row["task_id"], row)
    return {"ok": True, **stat, "items": rows}


@app.get("/api/sourcing/export")
def api_sourcing_export(task_id: str | None = None):
    import openpyxl

    rows = db.query_sourcing_items(task_id=task_id)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "全站找货结果"
    ws.append([
        "SPU ID", "SKU ID", "尺码/规格", "商品标题", "货号", "辅助货号", "模式",
        "海外渠道/地区", "海外最低价", "海外次低价", "海外第3名", "海外库存",
        "国内普通价", "国内普通到手", "国内闪电价", "国内闪电到手", "国内立即变现到手",
        "国内第1/2/3名", "国内库存", "售完涨价",
        "欧洲购买价", "欧洲价差(vs闪电到手)", "欧洲利润率(%)",
        "闪电购买价", "闪电价差(vs闪电到手)", "闪电利润率(%)",
        "还价价差(vs闪电到手)", "还价利润率(%)",
        "最优价差", "最优利润率(%)",
        "闪普价差", "近100件耗时(h)", "近100件文案",
        "历史最高价", "历史均价", "近7天最低", "近30天最低", "近90天最低", "近180天最低",
        "还价推荐价", "预计匹配小时数", "24h匹配成功", "还价预估", "机会标签",
        "车型", "近100件最低成交价", "安全边际", "闪普价差%", "码间价差%",
        "普通库存", "闪电库存", "最近成交距今(h)", "近7天成交件数", "近30天成交件数",
        "闪电前10件报价", "普通前10件报价", "海外前10件报价",
    ])
    for r in rows:
        dom_ranks = "/".join(str(x) for x in (r.get("dom_buy_1st"), r.get("dom_buy_2nd"), r.get("dom_buy_3rd")) if x)
        ws.append([
            r.get("spu_id"), r.get("sku_id"), r.get("size"), r.get("title"), r.get("article_number"),
            " | ".join(r.get("article_numbers") or []), r.get("mode"),
            ",".join(r.get("overseas_regions") or []), r.get("overseas_price"), r.get("overseas_2nd"), r.get("overseas_3rd"), r.get("overseas_stock"),
            r.get("dom_normal_price"), r.get("dom_normal_income"), r.get("dom_lightning_price"), r.get("dom_lightning_income"), r.get("dom_instant_income"),
            dom_ranks, r.get("domestic_stock"), r.get("next_price_jump"),
            r.get("eu_buy_price"), r.get("eu_spread"), r.get("eu_profit_pct"),
            r.get("dom_lightning_buy_price"), r.get("lightning_spread"), r.get("lightning_profit_pct"),
            r.get("bargain_spread"), r.get("bargain_profit_pct"),
            r.get("spread"), r.get("profit_pct"),
            r.get("lightning_normal_gap"), r.get("sold_100_hours"), r.get("sold_100_text"),
            r.get("hist_max"), r.get("hist_avg"),
            "是" if r.get("is_7d_low") else "否",
            "是" if r.get("is_30d_low") else "否",
            "是" if r.get("is_90d_low") else "否",
            "是" if r.get("is_180d_low") else "否",
            r.get("bargain_suggest"), r.get("match_hours"), "是" if r.get("is_24h_match") else "否", r.get("bargain_estimate"),
            " | ".join(r.get("signals") or []),
            " | ".join(r.get("car_types") or []),
            r.get("sold_min"), r.get("safety_margin"),
            r.get("lightning_normal_gap_pct"), r.get("size_dip_pct"),
            r.get("normal_stock"), r.get("lightning_stock"),
            r.get("latest_sold_hours"), r.get("sold_7d_count"), r.get("sold_30d_count"),
            "/".join(str(x) for x in (r.get("lightning_buy_ranks") or [])),
            "/".join(str(x) for x in (r.get("normal_buy_ranks") or [])),
            "/".join(str(x) for x in (r.get("overseas_ranks") or [])),
        ])
    bio = io.BytesIO()
    wb.save(bio)
    bio.seek(0)
    return StreamingResponse(
        bio,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="cprice_sourcing.xlsx"'},
    )


_DIST = frontend_dist_dir()
if (_DIST / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=str(_DIST / "assets")), name="assets")


@app.get("/", response_class=HTMLResponse)
def index():
    idx = _DIST / "index.html"
    if idx.is_file():
        return HTMLResponse(idx.read_text(encoding="utf-8"))
    return HTMLResponse("<h3>CPrice frontend not built yet. Run npm run build in frontend/.</h3>", status_code=503)


def _serve_icon(name: str):
    f = _DIST / name
    if f.is_file():
        return FileResponse(f, media_type="image/png")
    return Response(status_code=404)


@app.get("/favicon.png", include_in_schema=False)
def _favicon():
    return _serve_icon("favicon.png")


@app.get("/apple-touch-icon.png", include_in_schema=False)
def _apple_touch_icon():
    return _serve_icon("apple-touch-icon.png")
