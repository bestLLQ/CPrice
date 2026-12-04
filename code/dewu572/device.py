"""5.72.0 设备指纹头：离线重置。

服务端对 skc / adi / ltk / shumeiid 只做格式校验（得物 reverse skill 实测），
edk 与登录时设备 uuid 绑定，换设备需要重新登录，所以这里只重置会话级指纹。

长度对齐 5.72 抓包：
  skc       21 位 base62（5.72 抓包实测，会话内固定）
  adi       44 位 b64url(32B)
  ltk       41 位，末 6 位 suffix 沿用会话首值
  shumeiid  62 位 = 14 位时间戳 + 48 位设备指纹
"""
import base64
import secrets
import time

ALT = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"

_OFF_0_12 = [0, 27, 33, 35, 32, 31, 10, 47, 31, 49, 61, 60]
_OFF_25_34 = [0, 35, 50, 17, 47, 35, 55, 25, 28]
_BAD_SEED0 = {s for s in range(62) if (s - 1) % 16 + 2 * (s // 32) >= 16}


def _b62(value, length):
    out = []
    for _ in range(length):
        out.append(ALT[value % 62])
        value //= 62
    return "".join(reversed(out))


def new_skc(n=21):
    return "".join(secrets.choice(ALT) for _ in range(n))


def new_adi():
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()


def new_ltk(suffix=""):
    seed0 = secrets.choice([s for s in range(62) if s not in _BAD_SEED0])
    seed12 = secrets.randbelow(62 ** 13)
    p0 = "".join(ALT[(seed0 + o) % 62] for o in _OFF_0_12)
    p12 = _b62(seed12, 13)
    p25 = "".join(ALT[((seed0 + 30) % 62 + o) % 62] for o in _OFF_25_34)
    checksum = format((seed0 - 1) % 16 + 2 * (seed0 // 32), "x")
    return p0 + p12 + p25 + suffix + checksum


def new_shumeiid(fingerprint=None):
    fp = fingerprint or secrets.token_hex(24)
    return time.strftime("%Y%m%d%H%M%S") + fp


def rotate(headers, rotate_fingerprint=True):
    """返回重置后的请求头副本；edk/登录 token/机型保持不变。"""
    h = dict(headers)
    h["skc"] = new_skc(21)
    h["adi"] = new_adi()
    old_ltk = h.get("ltk", "")
    suffix = old_ltk[34:40] if len(old_ltk) == 41 else ""
    h["ltk"] = new_ltk(suffix)
    if rotate_fingerprint:
        old = h.get("shumeiid", "")
        fp = old[14:] if len(old) == 62 else None
        h["shumeiid"] = new_shumeiid(fp)
    return h
