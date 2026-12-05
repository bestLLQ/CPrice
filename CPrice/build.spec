# PyInstaller spec for CPrice (Windows .exe & macOS .app)
# Usage: pyinstaller build.spec --noconfirm
import os
import sys
from PyInstaller.utils.hooks import collect_all, collect_submodules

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
binaries, hidden = [], []
for pkg in ("unicorn", "webview", "pythonnet", "clr_loader", "Crypto", "PIL", "openpyxl"):
    try:
        d, b, h = collect_all(pkg)
        datas += d
        binaries += b
        hidden += h
    except Exception:
        pass

for dep in ("uvicorn", "fastapi", "starlette", "pydantic", "pydantic_core", "anyio"):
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
    "numpy", "scipy", "pandas", "matplotlib",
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
