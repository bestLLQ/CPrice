"""5.72 业务请求信封：{"data": "<b64url(MD5_HEX.meta.raw_cipher)>"}。

raw_cipher = cipher || iv16（IV 随机，尾接 16B）
MD5_HEX    = md5(raw_cipher || X32(信封uuid)).hex().upper()
meta       = b"param\\x1f<uuid>\\x1eversion\\x1f1\\x1eplatform\\x1fandroid\\x1eec\\x1f1"
"""
import base64
import hashlib
import json
import os
import uuid as _uuid

from ..native import encrypt, decrypt_request, pad8, unpad, x32_suffix


def b64url_enc(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def b64url_dec(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def build_envelope(body: dict) -> dict:
    eu = str(_uuid.uuid4())
    pt = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode()
    raw = encrypt(pt, os.urandom(16))
    md5hex = hashlib.md5(raw + x32_suffix(eu)).hexdigest().upper()
    meta = ("param\x1f%s\x1eversion\x1f1\x1eplatform\x1fandroid\x1eec\x1f1" % eu).encode()
    data = b64url_enc(md5hex.encode() + b"." + base64.b64encode(meta) + b"." + raw)
    return {"data": data}


def parse_envelope(payload) -> dict:
    """payload 可为 dict{"data":...} / JSON 字符串 / data 字符串。"""
    if isinstance(payload, str):
        s = payload.strip()
        if s.startswith("{"):
            payload = json.loads(s)
        else:
            payload = {"data": s}
    data = payload["data"]
    blob = b64url_dec(data)
    p1, p2, raw = blob.split(b".", 2)
    meta = base64.b64decode(p2 + b"=" * (-len(p2) % 4)).decode()
    eu = meta.split("\x1f")[1].split("\x1e")[0]
    return {"md5": p1.decode(), "meta": meta, "uuid": eu, "raw": raw}


def decrypt_request_payload(payload) -> dict:
    env = parse_envelope(payload)
    pt = unpad(decrypt_request(env["raw"]))
    return {"uuid": env["uuid"], "md5": env["md5"], "body": json.loads(pt)}
