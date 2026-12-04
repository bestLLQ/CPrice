"""libdusanwa PRF 0xe268 / 0xe908：优先 Unicorn C 引擎（毫秒级），缺失时回退纯 Python 仿真。"""
import os, sys
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
import dewu_prf as _py_prf  # noqa: E402
import dewu_x32 as x32  # noqa: E402

try:
    if os.path.isfile(os.path.join(_HERE, "libdusanwa_runtime.so")):
        import dewu_prf_unicorn as prf  # noqa: E402
    else:
        prf = _py_prf
except Exception:
    prf = _py_prf

def pad8(b: bytes) -> bytes:
    n = 8 - (len(b) % 8)
    return b + bytes([n]) * n

unpad = _py_prf.unpad

def encrypt(plaintext: bytes, iv16: bytes) -> bytes:
    """业务请求加密：返回 cipher||iv16。"""
    return prf.encrypt(plaintext, iv16)

def decrypt_request(raw_cipher: bytes) -> bytes:
    """raw_cipher = cipher||iv16 -> PKCS7-padded plaintext。"""
    return prf.compute_plaintext(raw_cipher[:-16], raw_cipher[-16:], len(raw_cipher) - 16)

def decrypt_response_body(cipher_body: bytes, iv16: bytes) -> bytes:
    return prf.compute_plaintext(cipher_body, iv16, len(cipher_body))

x32_suffix = x32.x32_suffix

__all__ = ["prf", "pad8", "unpad", "encrypt", "decrypt_request", "decrypt_response_body", "x32_suffix"]
