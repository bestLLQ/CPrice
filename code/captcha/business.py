
from __future__ import annotations

import base64
import datetime
import hashlib
import json
import os
import re
import secrets
import subprocess
import time
from dataclasses import dataclass
from typing import Any

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad

from .api import curl_header_args
from ._vendor.cipher import business_envelope, decrypt_business_data
from .constants import (
    APP_VERSION, BASE_URL, DEFAULT_GUEST_JWT, DEFAULT_IPVX, DEFAULT_OAID,
    DEFAULT_SHUMEIID, DEFAULT_SHUMEIID_FINGERPRINT, DEFAULT_UUID,
    SEND_CAPTCHA_PATH,
)

ALT = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
NEWSIGN_KEY = b"d245a0ba8d678a61"
USERNAME_KEY = b"mobile0123456789"

_OFF_0_12 = [0, 27, 33, 35, 32, 31, 10, 47, 31, 49, 61, 60]
_OFF_25_34 = [0, 35, 50, 17, 47, 35, 55, 25, 28]
_BAD_SEED0 = {s for s in range(62) if (s - 1) % 16 + 2 * (s // 32) >= 16}
_VALID_SEED0 = [s for s in range(62) if s not in _BAD_SEED0]
_session_skc = None
_session_adi = None
_session_ltk = None


@dataclass(slots=True)
class BusinessIdentity:
    sk: str
    guest_jwt: str = ""
    uuid: str = DEFAULT_UUID
    oaid: str = DEFAULT_OAID
    shumeiid: str = DEFAULT_SHUMEIID
    shumeiid_fingerprint: str = DEFAULT_SHUMEIID_FINGERPRINT
    ipvx: str = DEFAULT_IPVX
    rtk: str = ""
    # 机型字段必须来自当前设备画像；空值即报错，不回退写死的 KB2000。
    device_trait: str = ""
    device_brand: str = ""
    android_version: str = ""
    build_id: str = ""
    app_version: str = APP_VERSION

    @classmethod
    def from_device(cls, device: dict, sk: str) -> "BusinessIdentity":
        # uuid/iaid 必须是当前设备身份；缺失即报错，不回退默认设备。
        uuid = str(device.get("uuid") or device.get("iaid") or "").strip()
        if not uuid:
            raise ValueError(
                "sendCaptcha 缺少设备 uuid/iaid：请传入完整设备画像，"
                "不允许回退默认设备")
        fingerprint = str(
            device.get("shumeiid_fingerprint")
            or (DEFAULT_SHUMEIID_FINGERPRINT if uuid == DEFAULT_UUID else "")
        )
        shumeiid = str(device.get("shumeiid") or "")
        if (not shumeiid and uuid == DEFAULT_UUID
                and fingerprint == DEFAULT_SHUMEIID_FINGERPRINT):
            shumeiid = DEFAULT_SHUMEIID
        guest_jwt = str(
            device.get("guest_jwt") or device.get("x_auth_token")
            or os.environ.get("DEWU_GUEST_JWT", "")
        )
        if not guest_jwt and uuid == DEFAULT_UUID:
            guest_jwt = DEFAULT_GUEST_JWT
        return cls(
            sk=sk or str(device.get("sk") or ""),
            guest_jwt=guest_jwt,
            uuid=uuid,
            oaid=str(device.get("oaid") or DEFAULT_OAID),
            shumeiid=shumeiid,
            shumeiid_fingerprint=fingerprint,
            ipvx=str(device.get("ipvx") or DEFAULT_IPVX),
            rtk=str(device.get("rtk") or ""),
            device_trait=str(device.get("device_trait")
                             or device.get("dme") or "").strip(),
            device_brand=str(device.get("device_brand")
                             or device.get("dbra") or "").strip(),
            android_version=str(device.get("android_version") or "").strip(),
            build_id=str(device.get("build_id") or "").strip(),
            app_version=str(device.get("app_version") or APP_VERSION),
        )

    def require_device(self) -> "BusinessIdentity":
        """sendCaptcha 前校验机型字段齐全；缺失即报错，不回退 KB2000。"""
        missing = [k for k in ("device_trait", "device_brand",
                               "android_version", "build_id")
                   if not str(getattr(self, k) or "").strip()]
        if missing:
            raise ValueError(
                "sendCaptcha 设备信息缺少 %s：请传入完整设备画像，"
                "不允许回退写死的 KB2000" % ", ".join(missing))
        return self


def make_user_name(phone: str) -> str:
    return AES.new(USERNAME_KEY, AES.MODE_ECB).encrypt(pad(phone.encode(), 16)).hex() + "_1"


def make_new_sign(concat: str) -> str:
    encrypted = AES.new(NEWSIGN_KEY, AES.MODE_ECB).encrypt(pad(concat.encode(), 16))
    return hashlib.md5(base64.b64encode(encrypted)).hexdigest()


def _concat(fields: dict) -> str:
    out = []
    for key in sorted(fields):
        value = fields[key]
        if value is None:
            continue
        out.append(key if value == "" else key + str(value))
    return "".join(out)


def _base62_alt(value: int, length: int) -> str:
    chars = []
    for _ in range(length):
        chars.append(ALT[value % 62])
        value //= 62
    return "".join(reversed(chars))


def _generate_ltk() -> str:
    global _session_ltk
    if _session_ltk is None:
        _session_ltk = "".join(secrets.choice(ALT) for _ in range(6))
    seed0 = secrets.choice(_VALID_SEED0)
    p0 = "".join(ALT[(seed0 + off) % 62] for off in _OFF_0_12)
    p12 = _base62_alt(secrets.randbelow(62 ** 13), 13)
    seed25 = (seed0 + 30) % 62
    p25 = "".join(ALT[(seed25 + off) % 62] for off in _OFF_25_34)
    checksum = format((seed0 - 1) % 16 + 2 * (seed0 // 32), "x")
    return p0 + p12 + p25 + _session_ltk + checksum


def _generate_skc() -> str:
    global _session_skc
    if _session_skc is None:
        _session_skc = "".join(secrets.choice(ALT) for _ in range(21))
    return _session_skc


def _generate_adi() -> str:
    global _session_adi
    if _session_adi is None:
        _session_adi = secrets.token_bytes(16)
    return base64.urlsafe_b64encode(_session_adi + secrets.token_bytes(16)).decode()


def _headers(identity: BusinessIdentity, has_body_enc: bool = True,
             timestamp: str | None = None, ts: str | None = None) -> dict:
    ts = timestamp or ts or str(int(time.time() * 1000))
    webua = (f"Dalvik/2.1.0 (Linux; U; Android {identity.android_version}; "
             f"{identity.device_trait} Build/{identity.build_id})"
             f"/duapp/{identity.app_version}(android;{identity.android_version})")
    headers = {
        "app_build": identity.app_version + ".10",
        "duplatform": "android",
        "appId": "duapp",
        "duchannel": "myapp",
        "humeChannel": "",
        "duv": identity.app_version,
        "dudeviceTrait": identity.device_trait,
        "dudeviceBrand": identity.device_brand,
        "webua": webua,
        "User-Agent": f"duapp/{identity.app_version}(android;{identity.android_version})",
        "isRoot": "0",
        "emu": "0",
        "isProxy": "0",
        "SK": identity.sk,
        "dps": "1",
        "skt": "adr1",
        "timestamp": ts,
        "shumeiid": identity.shumeiid or (
            datetime.datetime.now().strftime("%Y%m%d%H%M%S")
            + identity.shumeiid_fingerprint),
        "ipvx": identity.ipvx or DEFAULT_IPVX,
        "edk": bytes(b ^ 0x08 for b in f"duimei=&duuuid={identity.uuid}&oaid={identity.oaid}".encode()).hex().upper(),
        "sks": "1,adwx" if has_body_enc else "0,adw2",
        "ltk": _generate_ltk(),
        "skc": _generate_skc(),
        "adi": _generate_adi(),
        "duloginToken": "",
        "cookieToken": "",
    }
    if identity.rtk:
        headers["rtk"] = identity.rtk
    if identity.guest_jwt:
        headers["X-Auth-Token"] = identity.guest_jwt
    return headers


def _send_captcha_concat(mobile: str, country_code: int, ts: str, uuid: str,
                         app_version: str = APP_VERSION) -> str:
    return _concat({
        "cipherParam": "mobile", "countryCode": str(country_code), "loginToken": "",
        "mobile": mobile, "msgType": "0", "platform": "android", "riskTypeId": "1",
        "timestamp": ts, "typeId": "1", "uuid": uuid, "v": app_version,
    })


def send_captcha(phone: str, identity: BusinessIdentity, country_code: int = 86,
                 timeout: int = 30) -> tuple[dict, int, dict]:
    identity.require_device()
    ts = str(int(time.time() * 1000))
    mobile = make_user_name(phone)
    concat = _send_captcha_concat(mobile, country_code, ts, identity.uuid,
                                  identity.app_version)
    sign = make_new_sign(concat)
    plain = (f"msgType=0&typeId=1&riskTypeId=1&mobile={mobile}&countryCode={country_code}"
             f"&cipherParam=mobile&sign={sign}")
    envelope = business_envelope(plain.encode())
    headers = _headers(identity, has_body_enc=True, timestamp=ts)
    headers["Content-Type"] = "application/x-www-form-urlencoded; charset=utf-8"
    body = ("data=" + envelope["data"]).encode()
    cmd = ["curl", "-sS", "--compressed", "-m", str(timeout), "-w",
           "\\n__HTTP_STATUS__%{http_code}", "-X", "POST",
           BASE_URL + SEND_CAPTCHA_PATH + "?newSign=" + sign, "--data-binary", body.decode()]
    cmd += curl_header_args(headers)
    proc = subprocess.run(cmd, capture_output=True, timeout=timeout + 5)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.decode(errors="replace")[:300])
    marker = b"\n__HTTP_STATUS__"
    if marker in proc.stdout:
        raw, status_raw = proc.stdout.rsplit(marker, 1)
        try:
            status = int(status_raw.strip())
        except ValueError:
            status = 0
    else:
        raw, status = proc.stdout, 0
    resp_headers = {}
    if raw[:2] == b"\x1f\x8b":
        import gzip
        raw = gzip.decompress(raw)
    try:
        result = json.loads(raw)
    except Exception:
        return {"raw": raw.decode(errors="replace")[:1000]}, status, resp_headers
    data = result.get("data")
    if isinstance(data, str) and len(data) > 50:
        try:
            result["data"] = json.loads(decrypt_business_data(data))
        except Exception:
            pass
    return result, status, resp_headers


def _485_nodes(result: dict):
    data: Any = result.get("data")
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except Exception:
            try:
                data = json.loads(decrypt_business_data(data))
            except Exception:
                return
    if isinstance(data, dict):
        inner = data.get("data")
        if isinstance(inner, str) and inner and not inner.startswith("{"):
            try:
                inner = json.loads(decrypt_business_data(inner))
            except Exception:
                inner = None
        for candidate in (data, inner):
            if isinstance(candidate, dict):
                yield candidate


def extract_sid_485(result: dict) -> str:
    for node in _485_nodes(result):
        sid = node.get("sessionId") or node.get("sessionID")
        if sid:
            return str(sid)
    return ""


def extract_type_485(result: dict) -> str:
    for node in _485_nodes(result):
        value = node.get("type")
        if value is not None:
            return str(value)
    return ""

