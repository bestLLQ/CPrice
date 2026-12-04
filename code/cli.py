#!/usr/bin/env python3
"""5.72.0 参数链 CLI。

用法:
  python cli.py decrypt-req http/xxx/request.txt
  python cli.py decrypt-resp http/xxx/response.txt
  python cli.py verify-sign http/xxx/request.txt
  python cli.py call-sku-price-list --session http/xxx/request.txt --spu 1237506 --sku 601597140
  python cli.py call-record --session ... --sku 601597142
  python cli.py call-multi --session ... --spu 1237506 --sku 601597139 --num 10
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dewu572.client import Session  # noqa: E402
from dewu572.crypto.envelope import decrypt_request_payload  # noqa: E402
from dewu572.crypto.sign import sign_body  # noqa: E402
from dewu572.crypto.resp import decrypt_response  # noqa: E402
from dewu572 import api  # noqa: E402


def body_of_request(path):
    raw = open(path, "rb").read()
    head, _, body = raw.partition(b"\r\n\r\n")
    if b"chunked" in head.lower():
        from dewu572.crypto.resp import dechunk
        body = dechunk(body)
    return json.loads(body.decode("utf-8", "replace"))


def cmd_decrypt_req(a):
    print(json.dumps(decrypt_request_payload(body_of_request(a.file)), ensure_ascii=False, indent=1))


def cmd_decrypt_resp(a):
    obj, kind = decrypt_response(open(a.file, "rb").read())
    print("[kind]", kind)
    print(json.dumps(obj, ensure_ascii=False, indent=1) if not isinstance(obj, bytes) else obj[:400])


def cmd_verify(a):
    s = Session.from_request_file(a.file)
    pt = decrypt_request_payload(body_of_request(a.file))
    got = pt["body"].get("newSign")
    calc = sign_body(pt["body"], s.jwt_uuid)
    print("uuid:", s.jwt_uuid)
    print("newSign:", got, "calc:", calc, "OK" if got == calc else "MISMATCH")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn in (("decrypt-req", cmd_decrypt_req), ("decrypt-resp", cmd_decrypt_resp), ("verify-sign", cmd_verify)):
        p = sub.add_parser(name)
        p.add_argument("file")
        p.set_defaults(fn=fn)

    p = sub.add_parser("call-sku-price-list")
    p.add_argument("--session", required=True)
    p.add_argument("--spu", type=int, required=True)
    p.add_argument("--sku", type=int, required=True)
    p = sub.add_parser("call-record")
    p.add_argument("--session", required=True)
    p.add_argument("--sku", type=int, required=True)
    p = sub.add_parser("call-multi")
    p.add_argument("--session", required=True)
    p.add_argument("--spu", type=int, required=True)
    p.add_argument("--sku", type=int, required=True)
    p.add_argument("--num", type=int, default=10)

    a = ap.parse_args()
    if a.cmd == "call-sku-price-list":
        print(json.dumps(api.query_sku_price_list(Session.from_request_file(a.session), a.spu, a.sku), ensure_ascii=False)[:800])
    elif a.cmd == "call-record":
        print(json.dumps(api.query_sku_record(Session.from_request_file(a.session), a.sku), ensure_ascii=False)[:800])
    elif a.cmd == "call-multi":
        print(json.dumps(api.buy_layer_multi(Session.from_request_file(a.session), a.sku, a.spu, a.num), ensure_ascii=False)[:800])
    else:
        a.fn(a)


if __name__ == "__main__":
    main()
