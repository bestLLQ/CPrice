
from __future__ import annotations

import gzip
import json
import shutil
import subprocess
import urllib.error
import urllib.request
from typing import Any

from ._vendor.envelope import build_captcha_data
from ._vendor.x32 import make_uuid
from .constants import (
    APP_CALL_PATH, APP_VERIFY_PATH, BASE_URL, CAPTCHA_SDK_VERSION,
    app_ua_for_device,
)
from .errors import CaptchaError, RiskControlError
from .track import serialize_plaintext


def _decode_body(raw: bytes) -> bytes:
    if raw[:2] == b"\x1f\x8b":
        try:
            return gzip.decompress(raw)
        except Exception:
            pass
    return raw


def curl_header_args(headers: dict) -> list[str]:
    args: list[str] = []
    for key, value in headers.items():
        args += ["-H", f"{key};"] if value == "" else ["-H", f"{key}: {value}"]
    return args


def _post(path: str, data: str, sk: str, *, ua: str = "",
          transport: str = "curl", timeout: int = 30) -> dict:
    # UA 必须由调用方显式传入（与业务请求同 UA），没有写死 KB2000 的默认值。
    ua = str(ua or "").strip()
    if not ua:
        raise CaptchaError("缺少 User-Agent：必须与业务请求同 UA，不允许默认 KB2000")
    body = json.dumps({"data": data}, separators=(",", ":")).encode()
    headers = {
        "sk": sk,
        "bcn": "dewu",
        "pix": "1,adw2",
        "Content-Type": "application/json",
        "User-Agent": ua,
        "Accept-Encoding": "gzip",
    }
    status = 0
    if transport == "curl" and shutil.which("curl"):
        cmd = ["curl", "-sS", "--compressed", "-m", str(timeout), "-w",
               "\n__HTTP_STATUS__%{http_code}", "-X", "POST",
               BASE_URL + path, "--data-binary", body.decode()]
        cmd += curl_header_args(headers)
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout + 5)
        stdout = proc.stdout
        if proc.returncode != 0 or not stdout:
            raise CaptchaError(f"HTTP 失败: {proc.stderr.decode(errors='replace')[:300]}")
        marker = b"\n__HTTP_STATUS__"
        if marker in stdout:
            stdout, status_raw = stdout.rsplit(marker, 1)
            try:
                status = int(status_raw.strip())
            except ValueError:
                status = 0
        raw = _decode_body(stdout)
        if status in (403, 429):
            raise RiskControlError(f"HTTP {status}: {raw[:200]!r}")
    else:
        req = urllib.request.Request(BASE_URL + path, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = _decode_body(resp.read())
        except urllib.error.HTTPError as exc:
            raw = _decode_body(exc.read())
            status = exc.code
            if exc.code in (403, 429):
                raise RiskControlError(f"HTTP {exc.code}: {raw[:200]!r}") from exc
    try:
        return json.loads(raw)
    except Exception as exc:
        if status in (403, 429):
            raise RiskControlError(f"HTTP {status}: {raw[:200]!r}") from exc
        if status >= 400:
            raise CaptchaError(f"HTTP {status}: {raw[:300]!r}") from exc
        raise CaptchaError(f"响应不是 JSON: {raw[:300]!r}") from exc


def app_call(session_id: str, sk: str, device: dict | None = None, *,
             no: str = "1", type_value: str | int = "0", user_id: str = "",
             ua: str = "", transport: str = "curl") -> tuple[dict, dict]:
    dev = dict(device or {})
    # UA 未显式传入时按当前设备画像生成；缺机型字段直接报错，不回退 KB2000。
    ua = str(ua or "").strip() or app_ua_for_device(dev)
    iaid = str(dev.get("iaid") or "").strip()
    if not iaid:
        raise CaptchaError("app_call 缺少 iaid（设备 uuid）：不允许回退默认设备")
    pt = {
        "a": "1",
        "bcn": "dewu",
        "dss": dev.get("dss", "1080,2400,3.0"),
        "sessionID": session_id,
        "lang": dev.get("lang", "zh"),
        "sk": sk,
        "platform": dev.get("platform", "android"),
        "type": str(type_value),
        "userid": str(user_id or dev.get("userid", "")),
        "dtu": dev.get("dtu", "myapp"),
        "iaid": iaid,
        "bcv": dev.get("bcv", CAPTCHA_SDK_VERSION),
        "webp": "1",
    }
    uuid = make_uuid(1)[0]
    data, info = build_captcha_data(serialize_plaintext(pt), uuid_str=uuid)
    return _post(APP_CALL_PATH, data, sk, ua=ua, transport=transport), info


def app_verify(pt: dict, sk: str, *, ua: str = "",
               transport: str = "curl") -> tuple[dict, dict]:
    uuid = make_uuid(1)[0]
    data, info = build_captcha_data(serialize_plaintext(pt), uuid_str=uuid)
    return _post(APP_VERIFY_PATH, data, sk, ua=ua, transport=transport), info


def post_json(path: str, payload: dict, sk: str, *, ua: str = "",
              transport: str = "curl") -> dict:
    return _post(path, payload["data"], sk, ua=ua, transport=transport)

