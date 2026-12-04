#!/usr/bin/env python3
"""485 -> captcha app_call 探针：触发风控，拉题图，保存 challenge。"""
import sys, os, json, time
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = "/Users/llq/开发/Project/Python/getMoney"
for p in (HERE, ROOT + "/得物/offline", ROOT + "/得物/sms_login",
          ROOT + "/.agents/skills/dewu-reverse/captcha"):
    if p not in sys.path:
        sys.path.insert(0, p)

from dewu572.client import Session
from dewu572 import api
import run_captcha_offline as R

def main():
    sess_file = os.path.join(HERE, "..", "http", "20261120_suggest_multi", "querySkuPriceList_request.txt")
    s = Session.from_request_file(sess_file)
    r = api.query_sku_price_list(s, 1237506, 601597140)
    print("[1] business:", r["http"], r["kind"], str(r["body"])[:200])
    d = (r["body"] if isinstance(r["body"], dict) else {}).get("data") or {}
    sid = d.get("sessionId") or d.get("sessionID")
    if not sid:
        print("no sessionId"); return 1
    print("    sid =", sid[:32], "type =", d.get("type"))
    sk = s.headers.get("SK", "")
    pt = dict(R.APP_CALL_FIELDS)
    pt.update({"sessionID": sid, "sk": sk, "userid": "31037637",
               "iaid": R.DEVICE["iaid"], "dss": R.DEVICE["dss"]})
    body = json.dumps(pt, separators=(",", ":")).encode()
    r2 = R._post(R.APP_CALL, body, sk)
    print("[2] app_call code=", r2.get("code"), "msg=", r2.get("msg"))
    ch = R._unwrap_data(r2)
    out = os.path.join(HERE, "captcha_runs", "probe1")
    os.makedirs(out, exist_ok=True)
    json.dump(r2, open(os.path.join(out, "app_call.json"), "w"), ensure_ascii=False, indent=1)
    print("    keys:", sorted(ch.keys())[:12], "type=", ch.get("type"), "no=", ch.get("no"))
    if ch.get("bgImage"):
        R.decode_png(R._b64_value(ch["bgImage"]), "bg", out)
    if ch.get("image"):
        R.decode_png(R._b64_value(ch["image"]), "piece", out)
    print("    saved ->", out)
    return 0

if __name__ == "__main__":
    sys.exit(main())
