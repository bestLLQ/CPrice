
from __future__ import annotations

import base64
import hashlib

from .cipher import encrypt_padded, pad8
from .x32 import make_uuid, x32_suffix

META_FMT = "param\x1f%s\x1eversion\x1f1\x1eplatform\x1fandroid\x1eec\x1f1"


def iv_for(uuid_str: str, plaintext: bytes = b"") -> bytes:
    from .dusanwa_iv_emu import iv_for as _iv_for
    iv = _iv_for(uuid_str, plaintext)
    if iv is None:
        raise RuntimeError("IV 仿真失败: captcha/_vendor/resources/runtime_dump 不完整")
    return iv


def build_captcha_data(plaintext: bytes, uuid_str: str | None = None,
                       iv16: bytes | None = None) -> tuple[str, dict]:
    padded = pad8(plaintext)
    uuid_str = uuid_str or make_uuid(1)[0]
    iv16 = iv16 or iv_for(uuid_str, padded)
    cipher = encrypt_padded(padded, iv16)
    md5_hex = hashlib.md5(cipher + x32_suffix(uuid_str)).hexdigest().upper()
    meta = (META_FMT % uuid_str).encode()
    head = (md5_hex + "." + base64.b64encode(meta).decode() + ".").encode()
    data = base64.urlsafe_b64encode(head + cipher).decode().rstrip("=")
    return data, {
        "uuid": uuid_str,
        "iv": iv16.hex(),
        "md5": md5_hex,
        "pt_len": len(padded),
        "ct_len": len(cipher),
    }

