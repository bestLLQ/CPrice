"""得物 5.72.0 newSign。

算法（对 5.72 抓包 4/4 验证）：
    newSign = MD5( base64( AES-128-ECB-PKCS5(concat) ) )
    key     = b"d245a0ba8d678a61"

concat 规则（与 5.83 唯一差异：**必须把 JWT 的 uuid 作为字段参与拼接**）：
    1. 取请求 JSON 全部字段，去掉 newSign
    2. 追加 uuid=<JWT uuid，32 位无横线>
    3. 按 key 字典序排序，拼接 "key" + "value"
    4. list  -> 元素 JSON 紧凑序列化后逗号连接（外层 [] 去掉，空 list 保留 key）
       dict  -> JSON 紧凑序列化
       bool  -> true / false
       其余  -> str(v)
"""
import base64
import hashlib
import json
from typing import Any

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad

NEWSIGN_KEY = b"d245a0ba8d678a61"


def _value_str(v: Any) -> str:
    if isinstance(v, list):
        return ",".join(json.dumps(x, separators=(",", ":"), ensure_ascii=False) for x in v)
    if isinstance(v, dict):
        return json.dumps(v, separators=(",", ":"), ensure_ascii=False)
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def build_concat(body: dict, uuid: str) -> str:
    fields = {k: v for k, v in body.items() if k != "newSign"}
    fields["uuid"] = uuid
    return "".join(k + _value_str(fields[k]) for k in sorted(fields))


def make_new_sign(concat: str) -> str:
    enc = AES.new(NEWSIGN_KEY, AES.MODE_ECB).encrypt(pad(concat.encode(), 16))
    return hashlib.md5(base64.b64encode(enc)).hexdigest()


def sign_body(body: dict, uuid: str) -> str:
    return make_new_sign(build_concat(body, uuid))


def uuid_from_jwt(token: str) -> str:
    """从 X-Auth-Token / JWT 里取 uuid（payload.uuid），去掉横线。"""
    t = token[7:] if token.lower().startswith("bearer ") else token
    payload = t.split(".")[1]
    payload += "=" * (-len(payload) % 4)
    data = json.loads(base64.urlsafe_b64decode(payload))
    u = data.get("uuid") or data.get("sub") or ""
    return u.replace("-", "")
