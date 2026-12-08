
from __future__ import annotations

import json
import math
import os
import random
import time
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .constants import CAPTCHA_PAGE_URL, SLIDE_IMG_W, WEBVIEW_UA
from .errors import PageBridgeError
from .models import unwrap_response

import logging
import subprocess
import sys
import threading

logger = logging.getLogger("cprice.captcha")

_BROWSER_LOCK = threading.Lock()
_BROWSER_READY = False
_DOWNLOAD_LOCK = threading.Lock()
_DOWNLOAD_THREAD: threading.Thread | None = None


def _default_browsers_dir() -> Path:
    """Playwright 官方默认浏览器缓存目录（与 `playwright install` 一致）。

    故意不读 PLAYWRIGHT_BROWSERS_PATH：冻结版下该 env 被 PyInstaller hook
    指到 _MEIPASS 临时目录，读它会把"默认目录"也解析成临时目录。
    AppData（Windows）/ ~/Library/Caches（macOS）都是持久化目录，
    下载一次后升级安装包无需重新下载。
    """
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "ms-playwright"
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "ms-playwright"
    return Path.home() / ".cache" / "ms-playwright"


def _has_chromium(root: Path) -> bool:
    try:
        return root.is_dir() and any(root.glob("chromium*"))
    except OSError:
        return False


def _driver_cli() -> tuple[str, str, dict]:
    """打包版/源码版都能拿到 playwright 自带 node + cli.js。"""
    from playwright._impl._driver import compute_driver_executable, get_driver_env

    exe = compute_driver_executable()
    env = get_driver_env()
    if isinstance(exe, (tuple, list)):
        return str(exe[0]), str(exe[1]), env
    return str(exe), "", env


def _system_browser_candidates() -> list[tuple[str, str]]:
    """系统已装的 Edge / Chrome（Windows 优先 Edge，macOS 优先 Chrome）。

    返回 (channel, executable) 列表；channel 用于 playwright launch，
    让 playwright 按对应品牌调整启动参数。安装包只带 driver 不带浏览器，
    绝大多数 Windows 机器自带 Edge，可以直接零下载过码。
    """
    out: list[tuple[str, str]] = []
    if os.name == "nt":
        # os.path 而非 pathlib：跨平台单测里 WindowsPath 无法在 POSIX 实例化。
        pf = os.environ.get("PROGRAMFILES") or r"C:\Program Files"
        pf86 = os.environ.get("PROGRAMFILES(X86)") or r"C:\Program Files (x86)"
        local = os.environ.get("LOCALAPPDATA") or os.path.expanduser(r"~\AppData\Local")
        for channel, paths in (
            ("msedge", (
                os.path.join(pf86, "Microsoft", "Edge", "Application", "msedge.exe"),
                os.path.join(pf, "Microsoft", "Edge", "Application", "msedge.exe"),
                os.path.join(local, "Microsoft", "Edge", "Application", "msedge.exe"),
            )),
            ("chrome", (
                os.path.join(pf, "Google", "Chrome", "Application", "chrome.exe"),
                os.path.join(pf86, "Google", "Chrome", "Application", "chrome.exe"),
                os.path.join(local, "Google", "Chrome", "Application", "chrome.exe"),
            )),
        ):
            for exe in paths:
                if os.path.isfile(exe):
                    out.append((channel, exe))
                    break
    elif sys.platform == "darwin":
        for channel, exe in (
            ("chrome", Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")),
            ("msedge", Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge")),
        ):
            if exe.is_file():
                out.append((channel, str(exe)))
    else:
        import shutil as _shutil

        for channel, names in (("chrome", ("google-chrome", "google-chrome-stable")),
                               ("msedge", ("microsoft-edge", "microsoft-edge-stable"))):
            for name in names:
                found = _shutil.which(name)
                if found:
                    out.append((channel, found))
                    break
    return out


def _install_chromium(dest: Path) -> None:
    """用 playwright 自带 node CLI 下载 chromium 到持久化目录（阻塞）。"""
    try:
        node, cli, env = _driver_cli()
    except Exception as exc:
        raise PageBridgeError(
            f"playwright 驱动不可用: {exc}；请手动执行 python -m playwright install chromium"
        ) from exc
    env = dict(env)
    env["PLAYWRIGHT_BROWSERS_PATH"] = str(dest)
    cmd = [node] + ([cli] if cli else []) + ["install", "chromium"]
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    logger.warning("未找到 Edge/Chrome/chromium，开始后台下载（playwright install chromium -> %s）", dest)
    try:
        r = subprocess.run(cmd, env=env, capture_output=True, timeout=900, **kwargs)
    except Exception as exc:
        raise PageBridgeError(
            f"chromium 自动下载失败: {exc}；请手动执行 python -m playwright install chromium"
        ) from exc
    if r.returncode != 0 or not _has_chromium(dest):
        tail = (r.stderr or r.stdout or b"").decode("utf-8", "replace")[-300:]
        raise PageBridgeError(
            "chromium 自动下载失败（网络/代理？）：" + tail
            + "；请手动执行 python -m playwright install chromium")
    logger.info("chromium 下载完成 -> %s", dest)


def _download_worker(dest: Path) -> None:
    global _BROWSER_READY
    try:
        _install_chromium(dest)
        _BROWSER_READY = True
    except Exception:  # noqa: BLE001 - 后台失败只记日志，下次过码时同步重试
        logger.warning("chromium 后台下载失败（下次 485 过码时会重试）", exc_info=True)


def prefetch_browser() -> None:
    """应用启动时调用：没有系统 Edge/Chrome 且无缓存时，后台线程下载 chromium。

    绝不阻塞启动；有系统浏览器时什么都不做（零下载）。
    """
    global _DOWNLOAD_THREAD
    if _BROWSER_READY or _system_browser_candidates():
        return
    default = _default_browsers_dir()
    if _has_chromium(default):
        return
    with _DOWNLOAD_LOCK:
        if _DOWNLOAD_THREAD is not None and _DOWNLOAD_THREAD.is_alive():
            return
        _DOWNLOAD_THREAD = threading.Thread(
            target=_download_worker, args=(default,), name="chromium-download", daemon=True)
        _DOWNLOAD_THREAD.start()


def _ensure_browser(prefer_chromium: bool = False) -> dict:
    """决定本次 launch 用什么浏览器，返回附加 launch kwargs。

    优先级：
    1. 系统 Edge / Chrome（channel + executable_path，零下载）；
    2. 已缓存的 chromium（AppData 持久化目录）；
    3. 都没有：等后台下载完成；无后台任务则同步下载一次。

    prefer_chromium=True 跳过系统浏览器（系统浏览器 launch 失败后的兜底）。
    """
    global _BROWSER_READY
    with _BROWSER_LOCK:
        candidates = [] if prefer_chromium else _system_browser_candidates()
        if candidates:
            channel, exe = candidates[0]
            if not _BROWSER_READY:
                logger.info("playwright 浏览器 -> 系统 %s: %s", channel, exe)
                _BROWSER_READY = True
            # 系统浏览器与 playwright 缓存无关，清掉 hook 注入的临时目录。
            os.environ.pop("PLAYWRIGHT_BROWSERS_PATH", None)
            return {"channel": channel, "executable_path": str(exe)}

        default = _default_browsers_dir()
        if not _has_chromium(default):
            thread = _DOWNLOAD_THREAD
            if thread is not None and thread.is_alive():
                logger.info("等待 chromium 后台下载完成…")
                thread.join(timeout=900)
            if not _has_chromium(default):
                _install_chromium(default)
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(default)
        if not _BROWSER_READY:
            logger.info("playwright 浏览器目录 -> %s", default)
        _BROWSER_READY = True
        return {}


# ---- 按设备独立生成浏览器指纹（不能全部写死 KB2000）----
# SoC -> (WebGL UNMASKED_VENDOR, UNMASKED_RENDERER)。Android WebView 的
# WebGL vendor：高通=Qualcomm，ARM Mali 系（联发科/麒麟旧款/Tensor）=ARM，
# 麒麟 9000s 自研 GPU=Huawei，三星 Xclipse=Samsung。
_GPU_BY_SOC = {
    "sm8250": ("Qualcomm", "Adreno (TM) 650"),   # 骁龙865
    "sm8475": ("Qualcomm", "Adreno (TM) 730"),   # 骁龙8+ Gen1
    "sm8550": ("Qualcomm", "Adreno (TM) 740"),   # 骁龙8 Gen2
    "sm8650": ("Qualcomm", "Adreno (TM) 750"),   # 骁龙8 Gen3
    "sm8750": ("Qualcomm", "Adreno (TM) 830"),   # 骁龙8 Elite
    "sm7450": ("Qualcomm", "Adreno (TM) 662"),   # 骁龙7 Gen1
    "sm6450": ("Qualcomm", "Adreno (TM) 710"),   # 骁龙7 Gen3
    "mt6897": ("ARM", "Mali-G615 MC6"),          # 天玑8300
    "mt6896": ("ARM", "Mali-G610 MC6"),          # 天玑8200
    "mt6989": ("ARM", "Immortalis-G720 MC12"),   # 天玑9300
    "mt6833": ("ARM", "Mali-G57 MC2"),           # 天玑700
    "kirin9000s": ("Huawei", "Maleoon 910"),
    "exynos1480": ("Samsung", "Xclipse 530"),
    "tensor g1": ("ARM", "Mali-G78"),
    "tensor g2": ("ARM", "Mali-G710"),
    "tensor g3": ("ARM", "Mali-G715"),
}
# KB2000 实弹成功样本的 WebGL renderer 是 Adreno 640（真机 865 应为 650），
# 已验证机型保留成功样本值，其余机型按 SoC 真实 GPU 独立计算。
_GPU_BY_TRAIT = {"KB2000": ("Qualcomm", "Adreno (TM) 640")}


def _gpu_for_device(info: dict) -> tuple[str, str]:
    trait = str(info.get("dme") or info.get("device_trait") or "")
    if trait in _GPU_BY_TRAIT:
        return _GPU_BY_TRAIT[trait]
    soc = str(info.get("soc") or "").strip().lower()
    if soc in _GPU_BY_SOC:
        return _GPU_BY_SOC[soc]
    hint = str(info.get("dhw") or "").strip().lower()
    if hint == "mtk":
        return ("ARM", "Mali-G610 MC6")
    if hint == "exynos":
        return ("Samsung", "Xclipse 530")
    if hint in ("google", "kirin"):
        return ("ARM", "Mali-G715")
    return ("Qualcomm", "Adreno (TM) 640")


def _device_memory_gb(info: dict) -> int:
    """navigator.deviceMemory 按 Chrome 规范分桶（0.25…8，上限 8）。"""
    try:
        ram = float(info.get("ram_gb") or 8)
    except (TypeError, ValueError):
        ram = 8.0
    if ram <= 0:
        ram = 8.0
    buckets = (0.25, 0.5, 1, 2, 4, 8)
    picked = buckets[0]
    for b in buckets:
        if ram >= b:
            picked = b
    return int(picked) if picked >= 1 else picked


def _env_shim(device_info: dict | None = None, *,
              viewport: tuple[int, int] = (360, 800), dsf: float = 3.0) -> str:
    """按当前设备画像生成 navigator/WebGL/屏幕指纹的 init script。

    设备身份从 25 台真机 catalog 随机生成，每台的内存/GPU/物理分辨率
    各不相同，验证码页面的 JS 环境必须与画像同源，不能全用 KB2000。
    """
    info = dict(device_info or {})
    vendor, renderer = _gpu_for_device(info)
    memory = _device_memory_gb(info)
    cores = 8  # catalog 全部机型均为 8 核 SoC
    phys_w = int(round(viewport[0] * float(dsf)))
    phys_h = int(round(viewport[1] * float(dsf)))
    return """
(function(){
  try { Object.defineProperty(navigator, 'webdriver',
        {get: function(){return false;}, configurable: true}); } catch(e) {}
  try { Object.defineProperty(navigator, 'maxTouchPoints',
        {get: function(){return 5;}, configurable: true}); } catch(e) {}
  try { Object.defineProperty(navigator, 'platform',
        {get: function(){return 'Linux armv8l';}, configurable: true}); } catch(e) {}
  try { Object.defineProperty(navigator, 'deviceMemory',
        {get: function(){return %(memory)s;}, configurable: true}); } catch(e) {}
  try { Object.defineProperty(navigator, 'hardwareConcurrency',
        {get: function(){return %(cores)d;}, configurable: true}); } catch(e) {}
  try {
    Object.defineProperty(screen, 'width',
      {get: function(){return %(phys_w)d;}, configurable: true});
    Object.defineProperty(screen, 'height',
      {get: function(){return %(phys_h)d;}, configurable: true});
    Object.defineProperty(screen, 'colorDepth',
      {get: function(){return 24;}, configurable: true});
    Object.defineProperty(screen, 'pixelDepth',
      {get: function(){return 24;}, configurable: true});
  } catch(e) {}
  try {
    var conn = {type:'cellular', effectiveType:'4g', downlink:9.2, rtt:0,
      saveData:false, onchange:null, addEventListener:function(){},
      removeEventListener:function(){}};
    Object.defineProperty(navigator, 'connection',
      {get: function(){return conn;}, configurable:true});
  } catch(e) {}
  try {
    var glGet = WebGLRenderingContext.prototype.getParameter;
    WebGLRenderingContext.prototype.getParameter = function(p) {
      if (p === 37445) return %(vendor)s;
      if (p === 37446) return %(renderer)s;
      return glGet.call(this, p);
    };
    var gl2Get = WebGL2RenderingContext.prototype.getParameter;
    WebGL2RenderingContext.prototype.getParameter = function(p) {
      if (p === 37445) return %(vendor)s;
      if (p === 37446) return %(renderer)s;
      return gl2Get.call(this, p);
    };
  } catch(e) {}
})()
""" % {"memory": memory, "cores": cores, "phys_w": phys_w, "phys_h": phys_h,
       "vendor": json.dumps(vendor), "renderer": json.dumps(renderer)}


# 兼容旧引用：无设备信息时即 KB2000 成功样本（8GB 桶 / Adreno 640 / 1080x2400）。
_ENV_SHIM = _env_shim({"dme": "KB2000", "ram_gb": 12})

_HOOK = r"""
(function(){
  window.__CAPTCHA_LOG = [];
  window.__STRLOG = [];
  var _str = JSON.stringify;
  JSON.stringify = function(){
    var a = arguments[0];
    try {
      if (a && typeof a === 'object' && a.xys) {
        window.__CAPTCHA_LOG.push({
          kind: a.type === 3 && a.token ? 't3_payload'
                : (a.x !== undefined ? 'slide_payload' : 't5_payload'),
          keys: Object.keys(a), sessionID: a.sessionID, x: a.x, width: a.width,
          type: a.type, pts: a.pts, xys: a.xys, data: a.data, trace: a.trace,
          bcv: a.bcv, pc: a.pc, pn: a.pn, token: a.token
        });
      }
    } catch(e) {}
    var r; try { r = _str.apply(JSON, arguments); } catch(e) { throw e; }
    try { var s = String(r); if (s && s.length > 40) window.__STRLOG.push(s); } catch(e){}
    return r;
  };
})()
"""

_ASSET_DIR = Path(__file__).resolve().parent / "_assets"


@lru_cache(maxsize=4)
def _local_asset(name: str) -> bytes | None:
    path = _ASSET_DIR / name
    try:
        return path.read_bytes()
    except OSError:
        return None

_JS_LAYOUT = r"""
() => {
  const rect = id => {
    const e = document.getElementById(id);
    if (!e) return null;
    const r = e.getBoundingClientRect();
    return {x:r.x, y:r.y, w:r.width, h:r.height};
  };
  const candidates = Array.from(document.getElementsByClassName('moveImg')).map(e => {
    const r = e.getBoundingClientRect();
    return {src:e.src || e.getAttribute('src') || '', x:r.x, y:r.y, w:r.width, h:r.height};
  });
  const t5Prompt = document.getElementById('t5TokenImg');
  const clickPrompt = document.getElementById('clickTokenImg');
  return {
    btn: rect('slideBtn'), slideImg: rect('slideImg'), slideBlock: rect('slideBlock'),
    rotateBlock: rect('rotateBlock'), rotateImg: rect('rotateImg'),
    moveBg: rect('moveBg'), blank: rect('blank'), candidates,
    clickImg: rect('clickImg'), clickTokenImg: rect('clickTokenImg'),
    prompt: t5Prompt ? (t5Prompt.src || t5Prompt.getAttribute('src') || '')
            : (clickPrompt ? (clickPrompt.src || clickPrompt.getAttribute('src') || '') : ''),
    // blank.png 只是占位图，不该阻塞题型布局；CDN 抖动时它会一直
    // pending。真正的题目图是 data URL，下面的题型尺寸检查会兜底。
    ready: Array.from(document.images).every(
      i => i.complete || /\/captcha\/blank\.png(?:$|\?)/.test(i.src))
  };
}
"""

_JS_SYNTH_DRAG = r"""
async ({targetId, targetSelector, targetIndex, x0, y0, x1, y1,
        steps, interval, curved, curve, yCurve, yDrift,
        startDelayMin, startDelayMax, endPauseMin, endPauseMax}) => {
  const target = targetId
    ? document.getElementById(targetId)
    : document.querySelectorAll(targetSelector)[targetIndex];
  if (!target) throw new Error('synth target not found');
  const mk = (x, y) => new Touch({
    identifier: 1, target: target, clientX: x, clientY: y,
    pageX: x, pageY: y, screenX: x, screenY: y,
    radiusX: 11.5, radiusY: 11.5, force: 1
  });
  const fire = (type, t) => target.dispatchEvent(new TouchEvent(type, {
    touches: type === 'touchend' ? [] : [t],
    targetTouches: type === 'touchend' ? [] : [t],
    changedTouches: [t], bubbles: true, cancelable: true
  }));
  const started = performance.now();
  fire('touchstart', mk(x0, y0));
  // 真机从按下到第一个 move 通常有 50~120ms 的起手延迟；页面 xys
  // 会把它计入首段 dt，缺失时轨迹会显得过于机械。旋转样本的起手
  // 更慢（约 111ms），由调用方单独覆盖。
  await new Promise(resolve => setTimeout(
    resolve, startDelayMin + Math.floor(
      Math.random() * Math.max(1, startDelayMax - startDelayMin + 1))));
  for (let i = 1; i <= steps; i++) {
    await new Promise(resolve => setTimeout(resolve, interval));
    const q = i / steps;
    const ease = q < 0.7
      ? Math.pow(q / 0.7, 0.8) * 0.85
      : 0.85 + (q - 0.7) / 0.3 * 0.15;
    const e = Math.min(ease, 1.0);
    const x = x0 + (x1 - x0) * e + (curved ? Math.sin(Math.PI * q) * curve : 0);
    // 真机手指不会严格水平：中段有轻微弧线，松手前还常有几像素纵向漂移。
    const y = y0 + (y1 - y0) * e
      + Math.sin(Math.PI * q) * (yCurve || 0)
      + q * (yDrift || 0)
      + (Math.random() - 0.5) * 0.4;
    fire('touchmove', mk(x, y));
  }
  // Chromium 会合并相邻的合成 touchmove，末点偶尔来不及进入页面记录，
  // 导致 d.xys 比实际拖动少 3~5%。在终点重复几次，确保页面最后一次
  // touchmove 正好落在目标位置，再等一小段再结束触摸。
  const yEnd = y1 + (yDrift || 0);
  for (let i = 0; i < 3; i++) {
    await new Promise(resolve => setTimeout(resolve, interval));
    fire('touchmove', mk(x1, yEnd));
  }
  // 真机在终点常有 80~150ms 的停留，再抬手；旋转样本只有约 74ms。
  await new Promise(resolve => setTimeout(
    resolve, endPauseMin + Math.floor(
      Math.random() * Math.max(1, endPauseMax - endPauseMin + 1))));
  fire('touchend', mk(x1, yEnd));
  return performance.now() - started;
}
"""


def _norm_param(resp: dict | str) -> tuple[str, dict]:
    if isinstance(resp, str):
        resp = json.loads(resp)
    data = unwrap_response(resp)
    code = resp.get("code", 1) if isinstance(resp, dict) else 1
    msg = resp.get("msg", "sucess") if isinstance(resp, dict) else "sucess"
    param = json.dumps({
        "code": code,
        "msg": msg,
        "data": json.dumps(data, ensure_ascii=False),
    }, ensure_ascii=False)
    return param, data


def _pick_d(log: list[str]) -> str | None:
    found = None
    for text in log:
        try:
            obj = json.loads(text)
        except Exception:
            continue
        if isinstance(obj, dict) and obj.get("d") and len(str(obj["d"])) > 80:
            found = obj["d"]
    return found


def _pick_payload(payloads: list[dict], kind: str | None = None) -> dict | None:
    best = None
    best_n = -1
    for item in payloads or []:
        if not isinstance(item, dict) or "xys" not in item:
            continue
        if kind and item.get("kind") != kind:
            continue
        if kind == "t3_payload" and not item.get("token"):
            continue
        n = len(str(item.get("xys") or "").split("|"))
        if n > best_n:
            best, best_n = item, n
    return best


def slide_move_css(gap_x: float, scale: float, piece_offset: float = 0.0) -> float:
    return max(1.0, float(gap_x) * float(scale))


@dataclass(slots=True)
class PageDragResult:
    d: str
    track: list[dict]
    start_x: float
    start_y: float
    end_x: float
    end_y: float
    dist: float
    dsf: float
    xys: str | None
    payload: dict | None
    candidate_index: int | None = None
    extra: dict = field(default_factory=dict)


@dataclass(slots=True)
class PageClickResult:
    d: str
    payload: dict | None
    start_x: float
    start_y: float
    end_x: float
    end_y: float
    dsf: float
    cell_indices: list[int]
    click_points: list[dict]
    extra: dict = field(default_factory=dict)


class CaptchaPage:

    def __init__(self, *, headless: bool = True, viewport: tuple[int, int] = (360, 800),
                 dsf: float = 3.0, ua: str = WEBVIEW_UA, timeout_ms: int = 45000,
                 settle_ms: int = 3200, proxy: str | None = None,
                 device_info: dict | None = None):
        self.headless = headless
        self.device_info = dict(device_info or {})
        self.viewport = viewport
        self.dsf = float(dsf)
        self.ua = ua
        self.proxy = (proxy or os.environ.get("DEWU_CAPTCHA_PROXY")
                      or os.environ.get("HTTPS_PROXY")
                      or os.environ.get("https_proxy") or "")
        self.timeout_ms = timeout_ms
        self.settle_ms = settle_ms
        self._pw = None
        self._browser = None
        self._ctx = None
        self.page = None
        self.challenge_data: dict = {}
        self.captcha_type: int = 0

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()

    def start(self):
        try:
            from playwright.sync_api import sync_playwright
        except Exception as exc:
            raise PageBridgeError("需要 playwright：python -m playwright install chromium") from exc
        extra_launch = _ensure_browser()
        self._pw = sync_playwright().start()
        try:
            launch_kwargs = {"headless": self.headless, "args": ["--no-sandbox"]}
            if self.proxy:
                launch_kwargs["proxy"] = {"server": self.proxy}
            launch_kwargs.update(extra_launch)
            try:
                self._browser = self._pw.chromium.launch(**launch_kwargs)
            except Exception:
                if not extra_launch:
                    raise
                # 系统 Edge/Chrome 版本过老或损坏：回退到缓存/下载 chromium。
                logger.warning("系统浏览器启动失败，回退 chromium", exc_info=True)
                for key in ("channel", "executable_path"):
                    launch_kwargs.pop(key, None)
                _ensure_browser(prefer_chromium=True)
                self._browser = self._pw.chromium.launch(**launch_kwargs)
            self._ctx = self._browser.new_context(
                viewport={"width": self.viewport[0], "height": self.viewport[1]},
                device_scale_factor=self.dsf,
                is_mobile=True,
                has_touch=True,
                user_agent=self.ua,
                locale="zh-CN",
                timezone_id="Asia/Shanghai",
            )
            self._ctx.add_init_script(_env_shim(
                self.device_info, viewport=self.viewport, dsf=self.dsf))
            self.page = self._ctx.new_page()
            self.page.add_init_script(_HOOK)
            self._install_local_assets()



            last_exc = None
            for attempt in range(2):
                try:
                    self.page.goto(CAPTCHA_PAGE_URL, timeout=self.timeout_ms,
                                   wait_until="domcontentloaded")
                    last_exc = None
                    break
                except Exception as exc:
                    last_exc = exc
                    try:
                        self.page.close()
                    except Exception:
                        pass
                    self.page = self._ctx.new_page()
                    self.page.add_init_script(_HOOK)
                    self._install_local_assets()
            if last_exc is not None:
                raise last_exc
            self.page.wait_for_timeout(900)
        except Exception:
            self.close()
            raise
        return self

    def _install_local_assets(self) -> None:
        if os.environ.get("DEWU_CAPTCHA_LOCAL_ASSETS", "1").lower() in (
                "0", "false", "no", "off"):
            return
        if self.page is None:
            return
        if _local_asset("captcha.html") is None or _local_asset("nyuntu.js") is None:
            return

        def asset_route(route):
            name = urlsplit(route.request.url).path.rsplit("/", 1)[-1]
            body = _local_asset(name)
            if body is None:
                route.continue_()
                return
            if name.endswith(".html"):
                content_type = "text/html; charset=utf-8"
            elif name.endswith(".js"):
                content_type = "application/javascript"
            elif name.endswith(".css"):
                content_type = "text/css"
            else:
                content_type = "application/octet-stream"
            route.fulfill(status=200, content_type=content_type, body=body)

        self.page.route("https://davstatic.dewu.com/**", asset_route)

    def close(self):
        for obj, name in ((self._browser, "close"), (self._pw, "stop")):
            if obj is not None:
                try:
                    getattr(obj, name)()
                except Exception:
                    pass
        self._browser = self._ctx = self._pw = self.page = None

    def open_challenge(self, resp: dict | str, captcha_type: int):
        if self.page is None:
            self.start()
        self.captcha_type = int(captcha_type)
        param, data = _norm_param(resp)
        self.challenge_data = data
        self.page.evaluate("window.__STRLOG = []; window.__CAPTCHA_LOG = [];")
        self.page.evaluate("arg => window.openCaptcha(arg)", param)
        self._wait_layout()
        return self

    def _layout_ready(self, cur: dict | None) -> bool:
        if not cur or not cur.get("ready"):
            return False
        if self.captcha_type in (0, 1):
            return bool(cur.get("btn", {}).get("w", 0) > 0
                        and cur.get("slideImg", {}).get("w", 0) > 100)
        if self.captcha_type == 2:
            return bool(cur.get("rotateBlock", {}).get("w", 0) > 100
                        and cur.get("rotateImg", {}).get("w", 0) > 100)
        if self.captcha_type == 3:
            return bool(cur.get("clickImg", {}).get("w", 0) > 100
                        and cur.get("clickTokenImg", {}).get("w", 0) > 20)
        if self.captcha_type == 5:
            candidates = cur.get("candidates") or []
            return bool(cur.get("moveBg", {}).get("w", 0) > 100
                        and cur.get("blank", {}).get("w", 0) > 20
                        and len(candidates) >= 1
                        and all(c.get("w", 0) > 20 for c in candidates))
        return False

    def _layout_signature(self, cur: dict) -> tuple:
        def rect(name: str) -> tuple:
            r = cur.get(name) or {}
            return (round(float(r.get("x", 0)), 3), round(float(r.get("y", 0)), 3),
                    round(float(r.get("w", 0)), 3), round(float(r.get("h", 0)), 3))

        if self.captcha_type in (0, 1):
            return (*rect("btn"), *rect("slideImg"), *rect("slideBlock"))
        if self.captcha_type == 2:
            return (*rect("rotateBlock"), *rect("rotateImg"), *rect("btn"))
        if self.captcha_type == 3:
            return (*rect("clickImg"), *rect("clickTokenImg"), cur.get("prompt", ""))
        if self.captcha_type == 5:
            cand = tuple((c.get("src", ""), round(float(c.get("x", 0)), 3),
                          round(float(c.get("y", 0)), 3), round(float(c.get("w", 0)), 3),
                          round(float(c.get("h", 0)), 3))
                         for c in (cur.get("candidates") or []))
            return (*rect("moveBg"), *rect("blank"), cand, cur.get("prompt", ""))
        return ()

    def _wait_layout(self, timeout_ms: int = 10000) -> dict:
        assert self.page is not None
        deadline = time.time() + timeout_ms / 1000.0
        stable = 0
        prev_sig = None
        last = None
        while time.time() < deadline:
            try:
                cur = self.page.evaluate(_JS_LAYOUT)
            except Exception:
                cur = None
            if self._layout_ready(cur):
                sig = self._layout_signature(cur)
                stable = stable + 1 if sig == prev_sig else 1
                prev_sig = sig
                last = cur
                if stable >= 2:
                    return cur
            else:
                stable = 0
                prev_sig = None
            self.page.wait_for_timeout(150)
        if last is not None:
            return last
        cur = self.page.evaluate(_JS_LAYOUT)
        if not cur:
            raise PageBridgeError("验证码页布局读取失败")
        raise PageBridgeError(f"验证码页题型 {self.captcha_type} 布局未就绪")

    def layout(self) -> dict:
        if self.page is None:
            raise PageBridgeError("page 尚未打开")
        return self.page.evaluate(_JS_LAYOUT)

    def _drag(self, start: dict, end: dict, *, steps: int = 44,
              duration_ms: int = 1400, curved: bool = True,
              step_wait_ms: int | None = None, synth: bool = False,
              target_id: str = "slideBtn", target_selector: str | None = None,
              target_index: int = 0, synth_interval_ms: int = 12,
              y_curve: float | None = None, y_drift: float | None = None,
              start_delay_ms: tuple[int, int] | None = None,
              end_pause_ms: tuple[int, int] | None = None,
              ) -> tuple[list[dict], float, float, float, float]:
        assert self.page is not None
        x0, y0 = float(start["x"]), float(start["y"])
        x1, y1 = float(end["x"]), float(end["y"])
        curve = 0.0 if not curved else random.uniform(-8.0, 8.0)
        if y_curve is None:
            y_curve = random.uniform(-1.6, 1.6)
        if y_drift is None:
            y_drift = random.uniform(-5.5, 5.5)
        if synth:
            sd_min, sd_max = start_delay_ms or (55, 90)
            ep_min, ep_max = end_pause_ms or (80, 150)
            elapsed = float(self.page.evaluate(_JS_SYNTH_DRAG, {
                "targetId": target_id, "targetSelector": target_selector,
                "targetIndex": target_index, "x0": x0, "y0": y0,
                "x1": x1, "y1": y1, "steps": steps,
                "interval": max(1, int(synth_interval_ms)),
                "curved": curved, "curve": curve,
                "yCurve": y_curve, "yDrift": y_drift,
                "startDelayMin": int(sd_min), "startDelayMax": int(sd_max),
                "endPauseMin": int(ep_min), "endPauseMax": int(ep_max),
            }))
            track = []
            for i in range(1, steps + 1):
                q = i / steps
                ease = (q / 0.7) ** 0.8 * 0.85 if q < 0.7 else 0.85 + (q - 0.7) / 0.3 * 0.15
                ease = min(ease, 1.0)
                x = x0 + (x1 - x0) * ease + (math.sin(math.pi * q) * curve if curved else 0.0)
                y = y0 + (y1 - y0) * ease
                track.append({"t": int(round(elapsed * i / steps)),
                              "x": round(x - x0, 3), "y": round(y - y0, 3)})
            track.append({"t": int(round(elapsed)), "x": round(x1 - x0, 3),
                          "y": round(y1 - y0, 3)})
            return track, x0, y0, x1, y1
        cdp = self._ctx.new_cdp_session(self.page)
        tp = lambda x, y: [{"x": x, "y": y, "force": 1.0, "radiusX": 11.5,
                            "radiusY": 11.5, "id": 1}]
        cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": tp(x0, y0)})
        track: list[dict] = []
        t0 = time.time() * 1000.0
        wait_ms = (max(1, duration_ms // steps) if step_wait_ms is None
                   else max(0, int(step_wait_ms)))
        for i in range(1, steps + 1):
            q = i / steps
            ease = (q / 0.7) ** 0.8 * 0.85 if q < 0.7 else 0.85 + (q - 0.7) / 0.3 * 0.15
            ease = min(ease, 1.0)
            if curved:
                x = x0 + (x1 - x0) * ease + random.uniform(-0.35, 0.35)
                y = y0 + (y1 - y0) * ease + math.sin(math.pi * q) * curve + random.uniform(-0.25, 0.25)
            else:
                x = x0 + (x1 - x0) * ease + random.uniform(-0.4, 0.4)
                y = y0 + random.uniform(-0.5, 0.5)
            track.append({"t": int(time.time() * 1000 - t0), "x": round(x - x0, 3),
                          "y": round(y - y0, 3)})
            cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": tp(x, y)})
            if wait_ms:
                self.page.wait_for_timeout(wait_ms)
        cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
        track.append({"t": int(time.time() * 1000 - t0), "x": round(x1 - x0, 3),
                      "y": round(y1 - y0, 3)})
        return track, x0, y0, x1, y1

    def _capture(self, kind: str | None = None) -> tuple[str, dict | None]:
        assert self.page is not None
        deadline = time.time() + self.settle_ms / 1000.0
        d = None
        payload = None
        while time.time() < deadline:
            self.page.wait_for_timeout(180)
            try:
                strings = self.page.evaluate("window.__STRLOG || []")
                d = _pick_d(strings)
                payload = _pick_payload(self.page.evaluate("window.__CAPTCHA_LOG || []"), kind)
            except Exception:
                continue
            if d:
                break
        if not d:
            raise PageBridgeError("页面 VM 没有生成 d（openCaptcha 参数或页面结构可能变化）")
        return d, payload

    def drag_slide(self, gap_x: float, img_w: int = SLIDE_IMG_W,
                   piece_half: float = 21.0, steps: int = 44,
                   synth: bool = True, synth_interval_ms: int = 18,
                   two_stage: bool = False, first_ratio: float = 0.66,
                   pause_ms: int = 236, piece_alpha_x: float = 0.0
                   ) -> PageDragResult:
        layout = self._wait_layout()
        btn = layout.get("btn")
        img = layout.get("slideImg") or layout.get("btn")
        if not btn or not btn.get("w"):
            raise PageBridgeError("页面没有 #slideBtn")
        scale = float(img.get("w", img_w)) / float(img_w)
        piece = layout.get("slideBlock")



        if piece and piece.get("w"):
            piece_offset = max(0.0, float(piece.get("x", 0.0)) - float(img.get("x", 0.0)))
        else:
            piece_offset = 2.0

        move_css = slide_move_css(float(gap_x) - float(piece_alpha_x), scale)
        start = {"x": float(btn["x"]) + float(btn["w"]) / 2.0,
                 "y": float(btn["y"]) + float(btn["h"]) / 2.0}
        end = {"x": start["x"] + move_css, "y": start["y"]}
        extra = {"scale": round(scale, 6), "piece_offset": round(piece_offset, 3),
                 "piece_alpha_x": round(float(piece_alpha_x), 3),
                 "move_css": round(move_css, 3), "two_stage": False}

        def once(x0: dict, x1: dict, count: int):
            try:
                return self._drag(
                    x0, x1, steps=count, curved=False, step_wait_ms=0,
                    synth=synth, target_id="slideBtn",
                    synth_interval_ms=synth_interval_ms)
            except Exception:
                if not synth:
                    raise
                return self._drag(x0, x1, steps=count, curved=False,
                                  step_wait_ms=0)

        if two_stage and move_css >= 24:


            first_end = {"x": start["x"] + move_css * first_ratio,
                         "y": start["y"]}
            track1, x0, y0, fx, fy = once(
                start, first_end, max(16, int(steps * 0.08)))
            self.page.wait_for_timeout(max(80, int(pause_ms)))


            second_start = dict(start)
            track2, _sx, _sy, x1, y1 = once(
                second_start, end, max(60, int(steps * 0.48)))
            offset = float(track1[-1].get("t", 0)) + float(pause_ms)
            track = []
            for part, start_t, base_x, base_y in (
                    (track1, 0.0, 0.0, 0.0),
                    (track2, offset, track1[-1].get("x", 0.0),
                     track1[-1].get("y", 0.0))):
                for point in part:
                    track.append({
                        "t": int(round(float(point.get("t", 0)) + start_t)),
                        "x": round(float(point.get("x", 0)) + base_x, 3),
                        "y": round(float(point.get("y", 0)) + base_y, 3),
                    })
            extra.update({
                "two_stage": True,
                "sld_segments": [track1, track2],
                "sld_counts": [33, 81],
                "sld_pause_ms": max(80, int(pause_ms)),
                "sld_segment_starts": [
                    [start["x"], start["y"]], [start["x"], start["y"]],
                ],

                "dgyro_offset_ms": int(round(offset + 65)),
                "first_ratio": first_ratio,
            })
        else:
            track, x0, y0, x1, y1 = once(start, end, steps)



            extra["sld_move_count"] = 115
        d, payload = self._capture("slide_payload")
        return PageDragResult(
            d=d, track=track, start_x=x0, start_y=y0, end_x=x1, end_y=y1,
            dist=x1 - x0, dsf=self.dsf, xys=(payload or {}).get("xys"), payload=payload,
            extra=extra,
        )

    def drag_rotate(self, dist_css: float, steps: int = 36,
                    synth: bool = True, synth_interval_ms: int = 6
                    ) -> PageDragResult:
        layout = self._wait_layout()
        btn = layout.get("btn")
        if not btn or not btn.get("w"):
            raise PageBridgeError("页面没有 #slideBtn")
        start = {"x": float(btn["x"]) + float(btn["w"]) / 2.0,
                 "y": float(btn["y"]) + float(btn["h"]) / 2.0}
        end = {"x": start["x"] + float(dist_css), "y": start["y"]}
        try:
            track, x0, y0, x1, y1 = self._drag(
                start, end, steps=steps, curved=False, step_wait_ms=0,
                synth=synth, target_id="slideBtn",
                synth_interval_ms=synth_interval_ms,
                y_curve=random.uniform(-0.5, 0.5),
                y_drift=random.uniform(-0.8, 0.8),
                start_delay_ms=(100, 120), end_pause_ms=(75, 85))
        except Exception:
            if not synth:
                raise
            track, x0, y0, x1, y1 = self._drag(
                start, end, steps=steps, curved=False, step_wait_ms=0)
        d, payload = self._capture("slide_payload")
        return PageDragResult(
            d=d, track=track, start_x=x0, start_y=y0, end_x=x1, end_y=y1,
            dist=x1 - x0, dsf=self.dsf, xys=(payload or {}).get("xys"),
            payload=payload, extra={"sld_move_count": 17,
                                     "dgyro_offset_ms": 0},
        )

    def drag_type5(self, candidate_index: int, steps: int = 180,
                   synth: bool = True, synth_interval_ms: int = 9
                   ) -> PageDragResult:
        layout = self._wait_layout()
        candidates = layout.get("candidates") or []
        blank = layout.get("blank")
        if not candidates:
            raise PageBridgeError("页面没有 .moveImg 候选图")
        if candidate_index < 0 or candidate_index >= len(candidates):
            raise PageBridgeError(f"候选序号越界: {candidate_index}/{len(candidates)}")
        if not blank or not blank.get("w"):
            raise PageBridgeError("页面没有 #blank 目标相框")
        src = candidates[candidate_index]
        start = {"x": float(src["x"]) + float(src["w"]) / 2.0,
                 "y": float(src["y"]) + float(src["h"]) / 2.0}
        end = {"x": float(blank["x"]) + float(blank["w"]) / 2.0,
               "y": float(blank["y"]) + float(blank["h"]) / 2.0}
        try:
            track, x0, y0, x1, y1 = self._drag(
                start, end, steps=steps, curved=True, duration_ms=1500,
                synth=synth, target_id="", target_selector=".moveImg",
                target_index=int(candidate_index),
                synth_interval_ms=synth_interval_ms)
        except Exception:
            if not synth:
                raise
            track, x0, y0, x1, y1 = self._drag(
                start, end, steps=steps, curved=True, duration_ms=1500)
        d, payload = self._capture("t5_payload")
        return PageDragResult(
            d=d, track=track, start_x=x0, start_y=y0, end_x=x1, end_y=y1,
            dist=math.hypot(x1 - x0, y1 - y0), dsf=self.dsf,
            xys=(payload or {}).get("xys"), payload=payload,
            candidate_index=int(candidate_index),
            extra={"source": src.get("src", ""), "candidate_count": len(candidates)},
        )

    def click_type3(self, cell_indices: list[int], *, rows: int = 2,
                    cols: int = 3, min_delay_ms: int = 380,
                    max_delay_ms: int = 620) -> PageClickResult:
        layout = self._wait_layout()
        rect = layout.get("clickImg")
        if not rect or not rect.get("w") or not rect.get("h"):
            raise PageBridgeError("页面没有 #clickImg")
        if not cell_indices:
            raise PageBridgeError("顺序点选题没有点击下标")
        if len(set(cell_indices)) != len(cell_indices):
            raise PageBridgeError("顺序点选题点击下标不能重复")
        if any(i < 0 or i >= rows * cols for i in cell_indices):
            raise PageBridgeError(f"顺序点选题点击下标越界: {cell_indices}")

        cell_w = float(rect["w"]) / cols
        cell_h = float(rect["h"]) / rows
        points: list[dict] = []
        for index in cell_indices:
            row, col = divmod(index, cols)

            x = float(rect["x"]) + (col + 0.5) * cell_w + random.uniform(-0.16, 0.16) * cell_w
            y = float(rect["y"]) + (row + 0.5) * cell_h + random.uniform(-0.16, 0.16) * cell_h
            self.page.mouse.click(x, y)
            points.append({"index": index, "row": row, "col": col,
                           "x": round(x, 3), "y": round(y, 3)})
            self.page.wait_for_timeout(random.randint(min_delay_ms, max_delay_ms))

        d, payload = self._capture("t3_payload")
        first, last = points[0], points[-1]
        return PageClickResult(
            d=d, payload=payload, start_x=first["x"], start_y=first["y"],
            end_x=last["x"], end_y=last["y"], dsf=self.dsf,
            cell_indices=list(cell_indices), click_points=points,
            extra={"rows": rows, "cols": cols},
        )

