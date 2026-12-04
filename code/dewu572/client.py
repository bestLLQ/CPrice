"""5.72 HTTP 客户端：会话头 + newSign + 信封 + 响应解密。"""
import gzip
import json
import time
import urllib.request
import urllib.error
from dataclasses import dataclass, field

from .crypto.sign import sign_body, uuid_from_jwt
from .crypto.envelope import build_envelope
from .crypto.resp import decrypt_response

HOST = "https://app.dewu.com"

SKIP = {"host", "content-length", "accept-encoding", "connection", "content-type"}


def load_headers(path: str) -> dict:
    raw = open(path, "rb").read().decode("latin1")
    head = raw.split("\r\n\r\n")[0]
    h = {}
    for line in head.split("\r\n")[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            h[k.strip()] = v.strip()
    return h


@dataclass
class Session:
    headers: dict = field(default_factory=dict)
    jwt_uuid: str = ""
    proxy: str = ""

    @classmethod
    def from_request_file(cls, path: str) -> "Session":
        h = load_headers(path)
        tok = h.get("X-Auth-Token") or h.get("x-auth-token") or ""
        return cls(headers=h, jwt_uuid=uuid_from_jwt(tok) if tok else "")

    @classmethod
    def from_device(cls, session_path: str, profile_path: str = None,
                    proxy: str = None) -> "Session":
        """用短信登录产物 session.json + device_profile.json 构造 5.72 会话。"""
        import os
        from .device import new_skc, new_ltk
        st = json.load(open(session_path, encoding="utf-8"))
        prof = {}
        if profile_path and os.path.exists(profile_path):
            prof = json.load(open(profile_path, encoding="utf-8"))
        model = prof.get("device_trait", "KB2000")
        brand = prof.get("device_brand", "OnePlus")
        android = str(prof.get("android_version", "14"))
        build = prof.get("build_id", "UKQ1.230924.001")
        uuid = st["uuid"]
        oaid = st.get("oaid", "")
        edk = bytes(b ^ 0x08 for b in (
            ("duimei=&duuuid=%s&oaid=%s" % (uuid, oaid)).encode()
        )).hex().upper()
        token = st.get("x_auth_token") or ""
        login_token = st.get("login_token") or ""
        adi_pool = st.get("adi_pool") or [st.get("adi", "")]
        headers = {
            "ltk": new_ltk(st.get("ltk_suffix") or ""),
            "app_build": "5.72.0.10",
            "cookieToken": login_token,
            "webua": ("Dalvik/2.1.0 (Linux; U; Android %s; %s Build/%s)"
                      "/duapp/5.72.0(android;%s)" % (android, model, build, android)),
            "duplatform": "android",
            "appId": "duapp",
            "duchannel": "myapp",
            "humeChannel": "",
            "duv": "5.72.0",
            "duloginToken": login_token,
            "dudeviceTrait": model,
            "dudeviceBrand": brand,
            "shumeiid": st.get("shumeiid", ""),
            "User-Agent": "duapp/5.72.0(android;%s)" % android,
            "X-Auth-Token": token,
            "isRoot": "0", "emu": "0", "isProxy": "0",
            "SK": st.get("sk", ""),
            "edk": edk,
            "dps": "1", "sks": "1,adwx",
            "skc": st.get("skc") or new_skc(36),
            "adi": adi_pool[0],
        }
        proxy = proxy if proxy is not None else os.environ.get("DEWU_PROXY", "")
        return cls(headers=headers, jwt_uuid=uuid_from_jwt(token), proxy=proxy)

    def base_body(self) -> dict:
        h = self.headers
        return {
            "loginToken": h.get("duloginToken") or h.get("cookieToken", ""),
            "platform": "android",
            "v": h.get("duv", "5.72.0"),
        }

    def _headers(self, body_len: int, ts: str = None) -> dict:
        out = {}
        for k, v in self.headers.items():
            if k.lower() in SKIP or v == "":
                continue
            out[k] = v
        out["Content-Type"] = "application/json; charset=utf-8"
        out["Content-Length"] = str(body_len)
        out["Accept-Encoding"] = "gzip"
        out["timestamp"] = ts or str(int(time.time() * 1000))
        return out

    def post(self, path: str, body: dict, sign: bool = True, encrypt: bool = True):
        import subprocess
        body = dict(body)
        ts = str(int(time.time() * 1000))
        body["timestamp"] = ts
        if sign:
            body["newSign"] = sign_body(body, self.jwt_uuid)
        payload = json.dumps(
            build_envelope(body) if encrypt else body,
            separators=(",", ":")).encode()
        cmd = ["curl", "-s", "-m", "30", "--compressed"]
        if self.proxy:
            cmd += ["-x", self.proxy]
        cmd += ["-X", "POST", HOST + path, "--data-binary", "@-"]
        for k, v in self._headers(len(payload), ts).items():
            if v != "":
                cmd += ["-H", "%s: %s" % (k, v)]
        r = subprocess.run(cmd, input=payload, capture_output=True)
        raw = r.stdout
        status = 200
        if raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        return status, raw

    def call(self, path: str, body: dict, encrypt: bool = True):
        status, raw = self.post(path, body, encrypt=encrypt)
        obj, kind = decrypt_response(raw)
        from .banned import check_banned
        check_banned(obj)
        return {"http": status, "kind": kind, "body": obj}
