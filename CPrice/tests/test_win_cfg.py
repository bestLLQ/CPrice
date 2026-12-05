"""Regression tests for stripping Windows Control Flow Guard (GUARD_CF)."""
from __future__ import annotations

import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import disable_win_cfg  # noqa: E402


def _make_fake_pe(*, magic: int = 0x20B, dll_chars: int = 0xC160, checksum: int = 0x12345678,
                  overlay: bytes = b"PYINSTALLER_OVERLAY_MAGIC") -> bytes:
    """Build a minimal valid PE32 / PE32+ header followed by an overlay."""
    buf = bytearray(0x200)
    buf[0:2] = b"MZ"
    pe_off = 0x80
    struct.pack_into("<I", buf, 0x3C, pe_off)
    buf[pe_off : pe_off + 4] = b"PE\x00\x00"
    opt_size = 0xF0 if magic == 0x20B else 0xE0
    struct.pack_into("<H", buf, pe_off + 20, opt_size)
    opt_off = pe_off + 24
    struct.pack_into("<H", buf, opt_off, magic)
    struct.pack_into("<I", buf, opt_off + 64, checksum)
    struct.pack_into("<H", buf, opt_off + 70, dll_chars)
    return bytes(buf) + overlay


@pytest.mark.parametrize("magic", [0x10B, 0x20B])
def test_disable_guard_cf_clears_flag_and_preserves_overlay(tmp_path, magic):
    overlay = b"MEI\x0c\x0b\x0a\x0b\x0e" + b"payload" * 16
    exe = tmp_path / "CPrice.exe"
    original = _make_fake_pe(magic=magic, dll_chars=0xC160, overlay=overlay)
    exe.write_bytes(original)

    assert disable_win_cfg.has_guard_cf(exe) is True
    assert disable_win_cfg.disable_guard_cf(exe) is True
    assert disable_win_cfg.has_guard_cf(exe) is False
    # Idempotent on second run.
    assert disable_win_cfg.disable_guard_cf(exe) is False

    patched = exe.read_bytes()
    assert len(patched) == len(original)
    assert patched.endswith(overlay)
    # Other DllCharacteristics bits (e.g. DYNAMIC_BASE, NX_COMPAT, HIGH_ENTROPY_VA) stay intact.
    opt_off = 0x80 + 24
    (new_chars,) = struct.unpack_from("<H", patched, opt_off + 70)
    (new_sum,) = struct.unpack_from("<I", patched, opt_off + 64)
    assert new_chars == (0xC160 & ~0x4000)
    assert new_sum == 0


def test_cli_check_and_patch(tmp_path):
    exe = tmp_path / "app.exe"
    exe.write_bytes(_make_fake_pe(dll_chars=0x4160))

    assert disable_win_cfg.main(["--check", str(exe)]) == 1
    assert disable_win_cfg.main([str(exe)]) == 0
    assert disable_win_cfg.main(["--check", str(exe)]) == 0


def test_rejects_non_pe_file(tmp_path):
    bad = tmp_path / "not_pe.bin"
    bad.write_bytes(b"\x7fELF" + b"\x00" * 128)
    with pytest.raises(ValueError):
        disable_win_cfg.disable_guard_cf(bad)
