#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""X32 — 得物信封 MD5_HEX 的 32B 后缀，已破解。

结构（8 个独立样本逐字节验证）：
    X32[2i]   = md5(uuid_str)[i]
    X32[2i+1] = reverse(uuid_raw)[i]
其中 uuid_str 是 36 字符带连字符的每请求 GUID（如 65270ccd-ec24-470d-b2d3-
9f3f0360cb4f），uuid_raw = bytes.fromhex(uuid_str.replace('-', ''))。

信封：MD5_HEX = md5(raw_cipher || iv16 || X32).hexdigest().upper()
"""
import hashlib

__all__ = ['x32_suffix', 'make_uuid', 'md5_hex']


def x32_suffix(uuid_str: str) -> bytes:
    """32B MD5 suffix from the per-request GUID string."""
    m = hashlib.md5(uuid_str.encode()).digest()
    raw = bytes.fromhex(uuid_str.replace('-', ''))[::-1]
    out = bytearray(32)
    for i in range(16):
        out[2 * i] = m[i]
        out[2 * i + 1] = raw[i]
    return bytes(out)


def make_uuid(n: int = 1) -> list:
    """Random v4-format GUIDs matching the app's generator (set 4.1 version bits)."""
    import os
    out = []
    for _ in range(n):
        b = bytearray(os.urandom(16))
        b[6] = (b[6] & 0x0f) | 0x40
        b[8] = (b[8] & 0x3f) | 0x80
        h = b.hex()
        out.append(f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}")
    return out


def md5_hex(raw_cipher: bytes, iv16: bytes, uuid_str: str) -> str:
    """The envelope MD5_HEX field."""
    return hashlib.md5(raw_cipher + iv16 + x32_suffix(uuid_str)).hexdigest().upper()


if __name__ == '__main__':
    # self-test against all captured samples
    samples = [
        ('65270ccd-ec24-470d-b2d3-9f3f0360cb4f',
         '714f45cb56604503093f409fe5d320b2470dd547502491ecadcd300cc127ea65'),
        ('167b2d0f-2d21-4825-98ef-9159978820c8',
         '08c8c52048889597f759ab9155ef0e986625ef4803216e2d440f202d227b6016'),
        ('19c5ba5f-bfd9-40ca-973f-638891ce8c7b',
         'ce7baf8c20ce3991f288f763463f24976eca8c409bd92bbf615f61baa9c58c19'),
        ('878c2166-6b58-4c8f-9a02-3f4c5f51ba18',
         '5b1885ba6451325f264c363f5202cc9a6d8f6d4c9458326b79665421848c1c87'),
        ('70365731-fe26-4c27-b7c7-ad06201fdc42',
         '2442eddc451fa0209206c3adc0c731b710279b4cae2669fea631605717369870'),
        ('9b04dd70-2d80-4ddc-9a62-7a307fe4d6bd',
         'ecbd94d651e4cb7f7a30667ad962099a52dc9f4d56801a2d3e70a4dd5c04e39b'),
        ('1f0d3bef-21dc-4732-bb9b-5fcb0e6bb746',
         '05464cb7906bac0eb6cbc65fdf9bd8bb1d3296472cdcd421b6ef7d3bd20d5b1f'),
        ('d7d669e5-3d6e-4066-bddb-d21ac8dd74d2',
         'f4d2f074e3dd05c81e1a8cd28fdb89bdaa665940996e063d0ee5de69ead63fd7'),
    ]
    ok = 0
    for u, exp in samples:
        got = x32_suffix(u).hex()
        ok += got == exp
        print(('PASS' if got == exp else 'FAIL'), u, got)
    print(f'{ok}/{len(samples)} PASS')
