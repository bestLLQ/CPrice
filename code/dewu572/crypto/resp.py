"""5.72 响应解密：chunked -> gzip -> {"code":200,"data":"..."} -> PRF -> (可能再 zlib)。"""
import gzip
import json
import zlib

from ..native import decrypt_response_body, unpad


def dechunk(body: bytes) -> bytes:
    out, i = b"", 0
    while True:
        j = body.find(b"\r\n", i)
        if j < 0:
            return out or body
        try:
            n = int(body[i:j].split(b";")[0], 16)
        except ValueError:
            return out or body
        if n == 0:
            return out
        out += body[j + 2:j + 2 + n]
        i = j + 2 + n + 2


def split_http(raw: bytes):
    if b"\r\n\r\n" not in raw[:4096]:
        body = raw
        head = b""
    else:
        head, _, body = raw.partition(b"\r\n\r\n")
    hl = head.lower()
    if b"chunked" in hl:
        body = dechunk(body)
    if b"gzip" in hl or body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except OSError:
            pass
    return head, body


def decrypt_response(raw_http: bytes):
    """返回 (obj, kind)。kind: json / zlib-json / plaintext / encrypted-envelope。"""
    _, body = split_http(raw_http)
    try:
        env = json.loads(body)
    except Exception:
        return body, "plaintext"
    if not isinstance(env, dict) or "data" not in env:
        return env, "json"
    if not isinstance(env.get("data"), str):
        return env, "json"
    import base64
    blob = base64.urlsafe_b64decode(env["data"] + "=" * (-len(env["data"]) % 4))
    pt = unpad(decrypt_response_body(blob[:-16], blob[-16:]))
    try:
        return json.loads(pt), "json"
    except Exception:
        try:
            return json.loads(zlib.decompress(pt)), "zlib-json"
        except Exception:
            return pt, "binary"
