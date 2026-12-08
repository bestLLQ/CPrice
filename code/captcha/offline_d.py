
from __future__ import annotations

import base64
import hashlib
import json
import random
from typing import Any

from Crypto.Cipher import DES, PKCS1_v1_5
from Crypto.PublicKey import RSA
from Crypto.Util.Padding import pad

PUBLIC_KEY_B64 = (
    "MFwwDQYJKoZIhvcNAQEBBQADSwAwSAJBALxhgWuEMRTgNLonZoGUt8G3SM3dsn0NqAeVLTj2bMoi3"
    "obYZYXik6odOIF1WzS797rhtalbThLqXHOl/BU8T48CAwEAAQ=="
)
ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
ZWSP = "\u200b"


def gen_key48(rng: random.Random | None = None) -> str:
    rng = rng or random
    return "".join(ALPHABET[rng.randrange(16)] for _ in range(48))


def gen_dje(rng: random.Random | None = None) -> str:
    rng = rng or random
    chars = [rng.choice(ALPHABET) for _ in range(32)]
    chars[ord(chars[-1]) % 31] = "3"
    return "".join(chars)


def trace_from_xys(xys: str) -> str:
    events = str(xys).strip("|").split("|")[:29]
    digest = hashlib.md5("|".join(events).encode()).hexdigest().upper()
    idx = sum(ord(c) for c in digest[25:]) % 25
    return digest[:idx] + "1" + digest[idx + 1:]


def build_env_data(*, ua: str, width: int, height: int,
                   dpr: float, dom: str = "DIV_sDIV_sDIV",
                   dtz: str = "Asia/Shanghai", dje: str | None = None,
                   dmtp: int = 5, rng: random.Random | None = None) -> str:
    # env 必须按当前设备生成（UA/viewport/dpr 全必填），
    # 不允许缺省造一台写死的 KB2000 360x800/dpr3。
    if not str(ua or "").strip():
        raise ValueError("build_env_data 缺少 ua：必须传当前设备的 WebView UA")
    if not (isinstance(width, (int, float)) and width > 0
            and isinstance(height, (int, float)) and height > 0):
        raise ValueError("build_env_data 缺少有效 width/height（当前设备 viewport）")
    if not (isinstance(dpr, (int, float)) and dpr > 0):
        raise ValueError("build_env_data 缺少有效 dpr（当前设备密度）")
    width, height = int(width), int(height)
    rng = rng or random
    env = {
        "dua": ua,
        "dpl": -1,
        "dnt": "cellular",
        "dje": dje or gen_dje(rng),
        "dwd": -1,
        "dbh": height,
        "dbw": width,
        "dsl": 0,
        "dst": 0,
        "dow": width,
        "doh": height,
        "dsw": width,
        "dsh": height,
        "dbwh": height,
        "dbww": width,
        "dor": -1,
        "dcd": 24,
        "dpr": int(dpr) if float(dpr).is_integer() else dpr,
        "dsaw": width,
        "dsah": height,
        "dsal": 0,
        "dsat": 0,
        "dte": 1,
        "dwte": 1,
        "dmtp": dmtp,
        "dm": "Android",
        "dtz": dtz,
        "dom": dom,
    }
    return json.dumps(env, separators=(",", ":"), ensure_ascii=False)


def _data_text(value: Any) -> str:
    if value is None or (isinstance(value, str) and not value.strip()):
        # 页面没吐 env 时必须由调用方按当前设备生成后传入；
        # 这里静默造 KB2000 环境会与 dss/viewport 自相矛盾。
        raise ValueError("页面载荷缺少 env data：须按当前设备 build_env_data 后传入")
    if isinstance(value, str):
        return value
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def build_payload(*, session_id: str = "", x: int, width: int = 304, xys: str,
                  data: Any = None, type_: int = 0, pts: str = "0,0",
                  trace: str | None = None, include_session: bool = False,
                  include_data: bool = False,
                  rng: random.Random | None = None) -> dict:
    xys = str(xys).strip("|")
    out = {}
    if include_session:
        out["sessionID"] = session_id
    out.update({
        "x": int(x),
        "width": int(width),
        "type": int(type_),
        "pts": pts or "0,0",
        "xys": xys,
    })
    if include_data:
        out["data"] = _data_text(data)
        out["trace"] = trace or trace_from_xys(xys)
    return out


def build_d(payload: dict, key48: str | None = None,
            rng: random.Random | None = None) -> tuple[str, str]:
    key48 = key48 or gen_key48(rng)
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()

    cipher = DES.new(key48[10:18].encode(), DES.MODE_ECB).encrypt(pad(raw, 8))
    body = base64.b64encode(cipher).decode()

    pub = RSA.import_key(base64.b64decode(PUBLIC_KEY_B64))
    head = base64.b64encode(PKCS1_v1_5.new(pub).encrypt(key48.encode())).decode()
    head = head.rstrip("=")
    return head + ZWSP + body, key48


def build_from_page(payload: dict, *, session_id: str = "", type_: int | None = None,
                    x: int | None = None, width: int | None = None,
                    xys: str | None = None, data: Any = None,
                    trace: str | None = None, rng: random.Random | None = None,
                    include_session: bool = False,
                    ) -> str:
    payload = payload or {}
    xys_value = xys if xys is not None else payload.get("xys")
    if not xys_value:
        raise ValueError("页面载荷缺少 xys，无法生成离线 d")
    x_value = x if x is not None else payload.get("x")
    if x_value is None:
        raise ValueError("页面载荷缺少 x，无法生成离线 d")
    p = build_page_payload(
        payload, session_id=session_id, type_=type_, x=x, width=width,
        xys=xys, data=data, trace=trace, include_session=include_session,
        rng=rng,
    )
    return build_d(p, rng=rng)[0]


def build_page_payload(payload: dict, *, session_id: str = "",
                       type_: int | None = None,
                       x: int | None = None, width: int | None = None,
                       xys: str | None = None, data: Any = None,
                       trace: str | None = None,
                       include_session: bool = False,
                       rng: random.Random | None = None) -> dict:
    payload = payload or {}
    xys_value = xys if xys is not None else payload.get("xys")
    if not xys_value:
        raise ValueError("页面载荷缺少 xys，无法生成离线 d")
    x_value = x if x is not None else payload.get("x")
    if x_value is None:
        raise ValueError("页面载荷缺少 x，无法生成离线 d")
    kind = int(type_ if type_ is not None else (payload.get("type") or 0))


    return build_payload(
        session_id=session_id,
        x=int(x_value),
        width=int(width if width is not None else (payload.get("width") or 304)),
        xys=str(xys_value),
        data=data if data is not None else payload.get("data"),
        type_=kind,
        pts=str(payload.get("pts") or "0,0"),
        trace=trace or payload.get("trace"),
        include_data=True,
        include_session=include_session,
        rng=rng,
    )


def split_d(d: str) -> tuple[str, str, str]:
    return d.partition(ZWSP)

