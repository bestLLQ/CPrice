"""PRF backend safety tests (Windows must default to pure Python)."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CODE = ROOT.parent / "code"
for path in (str(ROOT), str(CODE)):
    if path not in sys.path:
        sys.path.insert(0, path)


def test_windows_defaults_to_pure_python_backend():
    from dewu572 import native

    assert native._should_use_unicorn(
        platform="win32", available=True, environ={}
    ) is False
    assert native._should_use_unicorn(
        platform="win32", available=False, environ={}
    ) is False


def test_unavailable_native_backend_falls_back():
    from dewu572 import native

    assert native._should_use_unicorn(
        platform="darwin", available=False, environ={}
    ) is False


def test_macos_defaults_to_unicorn_when_available():
    from dewu572 import native

    assert native._should_use_unicorn(
        platform="darwin", available=True, environ={}
    ) is True


def test_unicorn_can_be_forced_on_or_off():
    from dewu572 import native

    assert native._should_use_unicorn(
        platform="win32", available=True, environ={"DEWU_USE_UNICORN": "1"}
    ) is True
    assert native._should_use_unicorn(
        platform="darwin", available=True, environ={"DEWU_USE_UNICORN": "off"}
    ) is False


def test_running_platform_uses_expected_backend():
    from dewu572 import native

    if sys.platform.startswith("win"):
        # In-process Unicorn can kill the interpreter on Windows, so the
        # intended backend is the isolated worker; pure Python is the
        # degraded fallback when Unicorn is unavailable.
        assert native.PRF_BACKEND in {"python", "unicorn-worker"}
        assert native.PRF_BACKEND != "unicorn"
    else:
        assert native.PRF_BACKEND in {"python", "unicorn"}


def test_frozen_native_data_dir_uses_bundled_code572(tmp_path):
    from dewu572 import native

    frozen = tmp_path / "frozen"
    data = frozen / "code572" / "dewu572" / "native"
    data.mkdir(parents=True)
    (data / "e268_insns.json").write_text("{}", encoding="utf-8")
    (data / "libdusanwa_runtime.so").write_bytes(b"")

    found = native._find_native_data_dir(
        here=str(frozen / "dewu572" / "native"),
        meipass=str(frozen),
    )
    assert Path(found) == data
