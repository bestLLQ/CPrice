"""Strip IMAGE_DLLCHARACTERISTICS_GUARD_CF (0x4000) from Windows PE binaries.

Why this exists
---------------
PyInstaller's prebuilt Windows bootloaders are compiled with MSVC ``/GUARD:CF``
(Control Flow Guard).  Unicorn (``unicorn.dll``) internally relies on
``setjmp``/``longjmp`` (``setjmp-wrapper-win32.asm``) whose dynamic jump
targets are not registered in the bootloader's CFG table.  When Windows sees
``IMAGE_DLLCHARACTERISTICS_GUARD_CF`` on ``CPrice.exe``, the OS enforces CFG
for the whole process and terminates the first ``uc_emu_start()`` exit with
``0xC0000409`` (``3221226505``, ``STATUS_STACK_BUFFER_OVERRUN`` /
``FAST_FAIL_INVALID_SET_OF_CONTEXT``).

Clearing ``IMAGE_DLLCHARACTERISTICS_GUARD_CF`` in-place in the PE Optional
Header disables process-wide CFG without changing file size or touching
PyInstaller's appended CArchive overlay.
"""
from __future__ import annotations

import argparse
import struct
import sys
from pathlib import Path

IMAGE_DLLCHARACTERISTICS_GUARD_CF = 0x4000
_PE32_MAGIC = 0x10B
_PE32PLUS_MAGIC = 0x20B
_OPT_CHECKSUM_OFFSET = 64
_OPT_DLL_CHAR_OFFSET = 70


def _locate_optional_header(data: bytes | bytearray | memoryview) -> tuple[int, int]:
    """Return ``(opt_offset, dll_characteristics)`` for a PE32/PE32+ image."""
    if len(data) < 0x40 or bytes(data[:2]) != b"MZ":
        raise ValueError("Not a valid MZ/PE executable")
    (pe_off,) = struct.unpack_from("<I", data, 0x3C)
    if pe_off + 24 > len(data) or bytes(data[pe_off : pe_off + 4]) != b"PE\x00\x00":
        raise ValueError("Missing PE signature")
    (opt_size,) = struct.unpack_from("<H", data, pe_off + 20)
    opt_off = pe_off + 24
    if opt_size < _OPT_DLL_CHAR_OFFSET + 2 or opt_off + _OPT_DLL_CHAR_OFFSET + 2 > len(data):
        raise ValueError("PE Optional Header too small")
    (magic,) = struct.unpack_from("<H", data, opt_off)
    if magic not in (_PE32_MAGIC, _PE32PLUS_MAGIC):
        raise ValueError(f"Unsupported PE Optional Header magic: 0x{magic:x}")
    (dll_chars,) = struct.unpack_from("<H", data, opt_off + _OPT_DLL_CHAR_OFFSET)
    return opt_off, dll_chars


def has_guard_cf(path: str | Path) -> bool:
    """Return True if *path* has IMAGE_DLLCHARACTERISTICS_GUARD_CF enabled."""
    data = Path(path).read_bytes()
    _, dll_chars = _locate_optional_header(data)
    return bool(dll_chars & IMAGE_DLLCHARACTERISTICS_GUARD_CF)


def disable_guard_cf(path: str | Path) -> bool:
    """Clear IMAGE_DLLCHARACTERISTICS_GUARD_CF in-place on *path*.

    Returns True if the flag was cleared, False if it was already disabled.
    """
    target = Path(path)
    buf = bytearray(target.read_bytes())
    opt_off, dll_chars = _locate_optional_header(buf)
    if not (dll_chars & IMAGE_DLLCHARACTERISTICS_GUARD_CF):
        return False

    new_chars = dll_chars & ~IMAGE_DLLCHARACTERISTICS_GUARD_CF
    struct.pack_into("<H", buf, opt_off + _OPT_DLL_CHAR_OFFSET, new_chars)
    # Zero the PE header CheckSum (standard for unsigned user-mode EXEs;
    # avoids leaving a stale non-zero checksum after modifying the header).
    struct.pack_into("<I", buf, opt_off + _OPT_CHECKSUM_OFFSET, 0)
    target.write_bytes(buf)
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("exe", help="Path to the Windows PE executable")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify GUARD_CF is disabled without modifying the file",
    )
    args = parser.parse_args(argv)

    if args.check:
        if has_guard_cf(args.exe):
            print(f"[FAIL] GUARD_CF is still enabled on {args.exe}", file=sys.stderr)
            return 1
        print(f"[OK] GUARD_CF is disabled on {args.exe}")
        return 0

    changed = disable_guard_cf(args.exe)
    state = "stripped GUARD_CF" if changed else "GUARD_CF already disabled"
    print(f"[OK] {args.exe}: {state}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
