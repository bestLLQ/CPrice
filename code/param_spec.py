#!/usr/bin/env python3
"""5.72.0 参数构造器（离线，不发网络请求）。

用途：把 search / detail / 出售域每个接口最终会发送的明文 body（含 newSign、
timestamp）打印出来，便于核对参数、对照抓包、排查 401/11001。

用法：
  python param_spec.py                 # 全部接口
  python param_spec.py -e search       # 单个
  python param_spec.py --session device/session.json --profile device/device_profile.json
  python param_spec.py --envelope      # 额外显示加密信封长度
"""
import argparse
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = Path("/Users/llq/开发/Project/Python/getMoney")
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from dewu572.client import Session  # noqa: E402
from dewu572.crypto.envelope import build_envelope  # noqa: E402
from dewu572.crypto.sign import sign_body  # noqa: E402
from dewu572 import api  # noqa: E402

SPU = 1237506
SKU = 601597140


class DrySession(Session):
    """只签名、不发包：记录 call() 收到的 path / body。"""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.records = []

    def post(self, path, body, sign=True, encrypt=True):
        body = dict(body)
        ts = str(int(time.time() * 1000))
        body["timestamp"] = ts
        if sign:
            body["newSign"] = sign_body(body, self.jwt_uuid)
        self.records.append({"path": path, "body": body,
                             "envelope_len": len(json.dumps(build_envelope(body)))})
        return 200, b""

    def call(self, path, body, encrypt=True):
        self.post(path, body, encrypt=encrypt)
        return {"http": 200, "kind": "dry", "body": {}}


ENDPOINTS = {
    "search": lambda s: api.search(s, "B90902-900", limit=20),
    "detail": lambda s: api.detail_v5(s, SPU),
    "detail-second": lambda s: api.detail_second_screen(s, SPU),
    "sku-selector": lambda s: api.sku_selector(s, SPU, scene="SALE"),
    "sale-center": lambda s: api.sale_center_info(s, SPU, 0),
    "income": lambda s: api.income_info(s, SPU),
    "last-sold": lambda s: api.last_sold_list(s, SPU, 100),
    "seller-valid": lambda s: api.seller_valid(s, SPU),
    "poundage": lambda s: api.poundage(s, SKU, 102998, 0),
    "bid-confirm": lambda s: api.bid_confirm(s, SKU, 102998, 0),
}


def load_session(path, profile):
    p = Path(path)
    if p.suffix == ".json" and "session" in p.name:
        return Session.from_device(str(p), profile)
    return Session.from_request_file(str(p))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-e", "--endpoint", default="all",
                    choices=["all"] + list(ENDPOINTS))
    ap.add_argument("--session", default=str(ROOT / "5.72.0" / "device" / "session.json"))
    ap.add_argument("--profile", default=str(ROOT / "5.72.0" / "device" / "device_profile.json"))
    ap.add_argument("--envelope", action="store_true", help="显示信封长度")
    a = ap.parse_args()

    base = load_session(a.session, a.profile)
    names = list(ENDPOINTS) if a.endpoint == "all" else [a.endpoint]
    for name in names:
        s = DrySession(headers=dict(base.headers), jwt_uuid=base.jwt_uuid)
        ENDPOINTS[name](s)
        rec = s.records[-1]
        body = dict(rec["body"])
        print("=" * 78)
        print("[%s] POST %s" % (name, rec["path"]))
        print("  newSign=%s  timestamp=%s" % (body.pop("newSign"), body.pop("timestamp")))
        if a.envelope:
            print("  envelope_len=%d" % rec["envelope_len"])
        print(json.dumps(body, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
