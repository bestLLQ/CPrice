#!/usr/bin/env python3
"""货号 -> spuId（只查 SPU，不跑报价）。

用法：
  python spu.py --code 553558-040
  python spu.py --code 553558-040,B90902-900 --out ../reports/spu.json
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
from sell_analysis import resolve_spu  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description="货号 -> spuId")
    ap.add_argument("--code", required=True, help="货号，多个用逗号分隔")
    ap.add_argument("--session", default=str(ROOT / "5.72.0" / "device" / "session.json"))
    ap.add_argument("--profile", default=str(ROOT / "5.72.0" / "device" / "device_profile.json"))
    ap.add_argument("--proxy", default="")
    ap.add_argument("--gap", type=float, default=5.0, help="多个货号之间的间隔秒数")
    ap.add_argument("--out", help="结果 JSON 输出路径")
    args = ap.parse_args()

    session = Session.from_device(args.session, args.profile, proxy=args.proxy or None)
    codes = [x.strip() for x in args.code.split(",") if x.strip()]
    rows = {}
    for i, code in enumerate(codes):
        if i:
            time.sleep(args.gap)
        print("解析货号 %s ..." % code, flush=True)
        result = resolve_spu(session, code)
        rows[code] = result
        if result.get("ok"):
            print("  -> spuId=%s  货号字段=%s  命中货号=%s  %s" % (
                result["spuId"], result.get("matchedField") or "-",
                result.get("articleNumber") or code, result.get("title") or ""), flush=True)
        else:
            print("  -> 未命中: %s" % json.dumps(result, ensure_ascii=False), flush=True)

    if args.out:
        path = Path(args.out)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        print("JSON ->", path)
    return 0 if all(r.get("ok") for r in rows.values()) else 2


if __name__ == "__main__":
    sys.exit(main())
