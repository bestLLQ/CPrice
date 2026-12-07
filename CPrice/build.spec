# PyInstaller spec for CPrice (Windows .exe & macOS .app)
# Usage: pyinstaller build.spec --noconfirm
import os
import sys
from PyInstaller.utils.hooks import collect_all, collect_submodules

# Windows CI 的控制台默认 cp1252，print 中文会 UnicodeEncodeError 直接打断打包。
# 统一把标准输出/错误切到 UTF-8（带 errors=replace 兜底），任何代码页都能打印。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

_root = os.path.abspath(".")
_code572 = os.path.abspath("../code")
_skmint = os.path.abspath(os.path.join(_root, "backend", "sk_mint"))
_icon_ico = os.path.join(_root, "assets", "CPrice.ico")
_icon_icns = os.path.join(_root, "assets", "CPrice.icns")

datas = [
    (os.path.join(_root, "frontend", "dist"), "frontend/dist"),
    (_code572, "code572"),
    # Versioned real-device catalog (identity.py validates it at runtime).
    (os.path.join(_root, "backend", "device_catalog.json"), "backend"),
    # identity.py loads the vendored minter from disk (import mint / lfgen);
    # keep the .py files and binary assets outside the PYZ archive.
    (os.path.join(_root, "backend", "sk_mint"), "backend/sk_mint"),
]
# --- 内嵌 Playwright 浏览器（chromium / headless shell / ffmpeg） -----------
# PyInstaller 的 playwright hook 只带 driver，不带浏览器；运行时若找不到浏览器
# 会报 "Executable doesn't exist at ..._MEI...\.local-browsers\..."。
# 这里把打包机上与当前 playwright 版本匹配的浏览器缓存直接收进安装包
# （code/captcha/page.py::_ensure_browser 优先使用 playwright_browsers/）。
# 注意：浏览器是平台相关的，Windows 包必须在 Windows 机器上打（缓存里是 win64
# 版浏览器），macOS 包在本机打；打包前先在打包机执行 playwright install chromium。
def _embed_playwright_browsers():
    import json
    from pathlib import Path
    import playwright
    pkg = Path(playwright.__file__).parent / "driver" / "package"
    try:
        wanted = json.loads((pkg / "browsers.json").read_text())["browsers"]
    except Exception:
        return []
    if sys.platform == "darwin":
        cache = Path.home() / "Library" / "Caches" / "ms-playwright"
    elif os.name == "nt":
        cache = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))) / "ms-playwright"
    else:
        cache = Path.home() / ".cache" / "ms-playwright"
    out = []
    missing = []
    for b in wanted:
        if b["name"] not in ("chromium", "chromium-headless-shell", "ffmpeg"):
            continue
        folder = b["name"].replace("-", "_") + "-" + b["revision"]
        src = cache / folder
        if src.is_dir():
            out.append((str(src), "playwright_browsers/" + folder))
        else:
            missing.append(folder)
    if missing:
        # 之前只是 WARN：打出来的 exe 没有浏览器，485 自动过码必然失败。
        # 现在直接让打包失败，逼打包机先装好浏览器。
        raise SystemExit(
            "[build.spec] ERROR: 本机 Playwright 缓存缺少浏览器: "
            + ", ".join(missing)
            + " —— 先执行: python -m playwright install chromium（CI 已自动执行）")
    return out

_pw_browsers = _embed_playwright_browsers()
if not sys.platform == "darwin":
    # Windows/Linux：直接进 datas（onefile 解包到 _MEIPASS/playwright_browsers）。
    datas += _pw_browsers
# macOS：Chromium 是完整 .app（带 Framework 符号链接），进 datas 会被
# PyInstaller 逐文件重写/重签名而损坏，改为 BUNDLE 之后原样拷贝到 Resources。

binaries, hidden = [], []
for pkg in ("unicorn", "webview", "pythonnet", "clr_loader", "Crypto", "PIL", "openpyxl",
            "numpy", "playwright"):
    try:
        d, b, h = collect_all(pkg)
        datas += d
        binaries += b
        hidden += h
    except Exception:
        pass

for dep in ("uvicorn", "fastapi", "starlette", "pydantic", "pydantic_core", "anyio",
            "captcha"):
    try:
        hidden += collect_submodules(dep)
    except Exception:
        pass

hidden += [
    "uvicorn.logging", "uvicorn.loops.auto", "uvicorn.protocols.http.auto",
    "uvicorn.lifespan.on", "platformdirs", "sqlite3", "multipart",
    # top-level modules inside backend/sk_mint (added to sys.path at runtime)
    "mint", "lfgen", "harness", "libargs",
    "dewu572.banned",
    # 485 自动过码（code/captcha 随 datas 打包，此处保证懒加载子模块进 PYZ）
    "captcha", "captcha.api", "captcha.flow", "captcha.models", "captcha.vlm",
    "captcha.page", "captcha.images", "captcha.type3", "captcha.track",
    "captcha.offline_d", "captcha.rotate", "captcha.slide",
    "captcha._vendor", "captcha._vendor.envelope", "captcha._vendor.cipher",
    "captcha._vendor.bridge", "captcha._vendor.prf_unicorn",
    "captcha._vendor.dusanwa_iv_emu", "captcha._vendor.x32",
    # PRF backends are imported lazily by dewu572.native.__init__.
    "dewu572.native.dewu_prf_unicorn",
    "dewu572.native.prf_worker",
    "dewu572.native.prf_proxy",
]

# pywebview only needs Cocoa (macOS) / EdgeChromium (Windows).  Silencing
# optional Qt / scientific-stack imports avoids dragging 400+ MB of unused
# binaries into the package when the build machine happens to have them.
excludes = [
    "PySide6", "PyQt5", "PyQt6", "qtpy",
    "scipy", "pandas", "matplotlib",
    "IPython", "jupyter", "pytest", "Crypto.SelfTest",
]

a = Analysis(
    [os.path.join(_root, "run.py")],
    pathex=[_root, _code572, _skmint],
    datas=datas,
    binaries=binaries,
    hiddenimports=hidden,
    excludes=excludes,
    noarchive=False,
)
pyz = PYZ(a.pure)

if sys.platform.startswith("win"):
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name="CPrice", upx=False, console=False,
              icon=_icon_ico if os.path.exists(_icon_ico) else None)
    # PyInstaller's Windows bootloader enables Control Flow Guard (/GUARD:CF),
    # which aborts Unicorn's internal longjmp with 0xC0000409 (3221226505).
    sys.path.insert(0, os.path.join(_root, "scripts"))
    from disable_win_cfg import disable_guard_cf
    disable_guard_cf(exe.name)
else:
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="CPrice", console=False,
              icon=_icon_icns if os.path.exists(_icon_icns) else None)
    coll = COLLECT(exe, a.binaries, a.datas, name="CPrice")
    if sys.platform == "darwin":
        app = BUNDLE(coll, name="CPrice.app", bundle_identifier="com.local.cprice",
                     icon=_icon_icns if os.path.exists(_icon_icns) else None)
        # 原样拷贝浏览器（保留符号链接与官方签名），运行时 page.py 优先使用。
        import shutil
        _dst_root = os.path.join(_root, "dist", "CPrice.app", "Contents", "Resources", "playwright_browsers")
        for _src, _rel in _pw_browsers:
            _dst = os.path.join(_dst_root, os.path.basename(_rel))
            if os.path.isdir(_dst):
                shutil.rmtree(_dst)
            shutil.copytree(_src, _dst, symlinks=True)
            print(f"[build.spec] embedded browser -> {_dst}")
