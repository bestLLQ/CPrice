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
# --- Playwright：只带 driver，不带浏览器 ---------------------------------
# 浏览器几百 MB 且平台相关，不再打进安装包。运行时 page.py 的选择顺序：
#   1. 系统 Edge / Chrome（Windows 几乎都自带 Edge，零下载）；
#   2. AppData 持久化目录里已下载的 chromium；
#   3. 都没有 -> 启动时后台线程 playwright install chromium（不阻塞界面）。
# PyInstaller 的 playwright hook（collect_all）已包含 node driver。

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
