
from __future__ import annotations

import hashlib
import os

from . import prf_unicorn as _P
from .x32 import x32_suffix

_PRF1_CACHE: dict[tuple[bytes, bytes], bytes] = {}


def pad8(data: bytes) -> bytes:
    n = 8 - len(data) % 8
    return data + bytes([n]) * n


def unpad8(data: bytes) -> bytes:
    if data:
        n = data[-1]
        if 1 <= n <= 8 and data.endswith(bytes([n]) * n):
            return data[:-n]
    return data


def prf1(block8: bytes, iv16: bytes) -> bytes:
    key = (bytes(block8), bytes(iv16))
    cached = _PRF1_CACHE.get(key)
    if cached is not None:
        return cached
    buf = pad8(bytes(block8))
    stream = _P.compute_keystream(buf, bytes(iv16), len(buf))
    out = bytes(a ^ b for a, b in zip(stream[:8], block8[:8]))
    _PRF1_CACHE[key] = out
    return out


def encrypt_padded(padded: bytes, iv16: bytes) -> bytes:
    if len(padded) % 8:
        raise ValueError("padded plaintext 长度必须是 8 的倍数")
    out = bytearray(len(padded))
    for i in range(0, len(padded), 8):
        block = padded[i:i + 8]
        out[i:i + 8] = bytes(a ^ b for a, b in zip(block, prf1(block, iv16)))
    return bytes(out)


def encrypt(plaintext: bytes, iv16: bytes) -> bytes:
    return encrypt_padded(pad8(plaintext), iv16)


def encrypt_business(plaintext: bytes, iv16: bytes) -> bytes:
    keybuf = pad8(plaintext)
    body = _P.compute_keystream(keybuf, iv16, len(keybuf))
    return body + iv16


def business_envelope(plaintext: bytes, iv16: bytes | None = None,
                      param: str | None = None) -> dict:
    from .x32 import make_uuid
    iv16 = iv16 or os.urandom(16)
    param = param or make_uuid(1)[0]
    raw_cipher = encrypt_business(plaintext, iv16)
    md5_hex = hashlib.md5(raw_cipher + x32_suffix(param)).hexdigest().upper()
    meta = ("param\x1f%s\x1eversion\x1f1\x1eplatform\x1fandroid\x1eec\x1f1" % param).encode()
    import base64
    head = (md5_hex + "." + base64.b64encode(meta).decode() + ".").encode()
    data = base64.urlsafe_b64encode(head + raw_cipher).decode().rstrip("=")
    return {"data": data, "param": param, "iv": iv16.hex(), "md5": md5_hex}


def decrypt_business_data(data_str: str) -> bytes:
    import base64
    blob = base64.urlsafe_b64decode(data_str + "=" * (-len(data_str) % 4))
    i1 = blob.find(b".")
    i2 = blob.find(b".", i1 + 1) if i1 >= 0 else -1
    raw = blob[i2 + 1:] if i2 >= 0 else blob
    if len(raw) < 32 or len(raw) % 8:

        if len(blob) >= 32 and len(blob) % 8 == 0:
            raw = blob
        else:
            raise ValueError(f"bad business envelope length: {len(raw)}")
    body, iv = raw[:-16], raw[-16:]
    return unpad8(_P.compute_plaintext(body, iv, len(body)))

