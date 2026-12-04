#!/usr/bin/env python3
"""5.72.0 还价分析：建议价、预估匹配时长、当前队列、抢第一价格。

接口：
  POST /api/v1/app/index/ice/sku/skuSelector                 尺码 -> skuId（明文）
  POST /api/v1/app/newbidding/buyer/querySkuPriceList        全 SKU 建议价 + 预估匹配时长
  POST /api/v1/app/newbidding/buyer/querySkuRecord           当前还价队列 + 成交记录（明文）
  POST /api/v1/app/newbidding/buyer/price/suggest            输入价后的下一档高价建议

金额单位统一为分，展示层再转元。

用法：
  python bargain.py --spu 1547881
  python bargain.py --spu 1547881 --sizes 40,40.5,41,42 --records --suggest-first
  python bargain.py --code B90902-900 --records --all-records --out ../reports/x.json
"""
import argparse
import csv
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = Path("/Users/llq/开发/Project/Python/getMoney")
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from dewu572.client import Session  # noqa: E402
from dewu572 import api  # noqa: E402
from sell_analysis import resolve_spu  # noqa: E402


def yuan(fen):
    return None if fen is None else round(fen / 100.0, 2)


def fen_text(fen):
    return "-" if fen is None else "¥%.2f" % (fen / 100.0)


def body_of(resp):
    body = (resp or {}).get("body") if isinstance(resp, dict) else None
    return body if isinstance(body, dict) else {}


def call_plain(session, path, body):
    old = session.headers.get("sks")
    session.headers["sks"] = "0,adw2"
    try:
        return body_of(session.call(path, body, encrypt=False))
    finally:
        if old is None:
            session.headers.pop("sks", None)
        else:
            session.headers["sks"] = old


def request_gap(last, gap):
    if last is not None and gap > 0:
        wait = gap - (time.monotonic() - last)
        if wait > 0:
            time.sleep(wait)


def parse_estimate(sku):
    guide = sku.get("suggestPriceGuideInfoDTO") or {}
    descriptions = guide.get("specialPriceDescribes") or []
    adopted = next((x for x in descriptions if x.get("guideType") == 2), {})
    text = adopted.get("specialPriceDescribe") or ""
    if not text:
        text = next((x.get("specialPriceDescribe", "") for x in descriptions
                     if "匹配成功" in str(x.get("specialPriceDescribe", ""))), "")
    match = re.search(r"(?:预计|后)\s*([0-9]+\s*(?:小时|天)(?:内)?)", text)
    return {
        "text": text,
        "value": match.group(1).replace(" ", "") if match else "",
        "is_first": "第1名" in text,
    }


def price_tiers(sku):
    tiers = ((sku.get("suggestPriceInfo") or {}).get("skuSuggestPriceList") or [])
    return [{"price": x.get("price"), "price_yuan": yuan(x.get("price")),
             "label": x.get("text") or "", "tip": x.get("tip") or ""}
            for x in tiers]


def sku_size(sku):
    raw = str(sku.get("pvSecondStart") or "").strip()
    match = re.search(r"(\d+(?:\.\d+)?)\s*$", raw)
    return match.group(1) if match else raw


def record_summary(body):
    data = body.get("data") or {}
    queue = []
    for item in data.get("wantBuyRangeList") or []:
        queue.append({
            "price": item.get("wantBuyPrice"),
            "price_yuan": yuan(item.get("wantBuyPrice")),
            "num": item.get("wantBuyNum"),
            "label": item.get("label") or "",
            "queueTimeMs": item.get("queueTimeMs"),
        })
    deals = []
    for item in data.get("dealBuyRangeList") or []:
        deals.append({
            "price": item.get("wantBuyPrice"),
            "price_yuan": yuan(item.get("wantBuyPrice")),
            "deal_time_desc": item.get("dealBuyTimeDesc") or "",
            "create_time": item.get("createTime") or "",
            "order_create_time": item.get("orderCreateTime") or "",
            "match_cost_label": item.get("matchCostTimeLabel") or "",
        })
    return {
        "wantBuyRangeTipsText": data.get("wantBuyRangeTipsText") or "",
        "queue": queue,
        "deals": deals,
        "queue_top": queue[0] if queue else None,
    }


def collect(session, spu_id, code="", sizes=None, all_records=False,
            with_records=False, with_suggest_first=False, gap=15.0,
            retry_403=0, retry_cool=90.0, log=print):
    report = {
        "spuId": spu_id,
        "code": code,
        "ts": datetime.now().isoformat(timespec="seconds"),
        "gap": gap,
        "requests": {},
        "rows": [],
    }
    last = None

    def call(tag, path, body, plain=False):
        nonlocal last
        request_gap(last, gap)
        last = time.monotonic()
        attempt = 0
        while True:
            if plain:
                out = call_plain(session, path, body)
            else:
                out = body_of(session.call(path, body))
            report["requests"][tag] = {"code": out.get("code"), "msg": out.get("msg")}
            if out.get("code") not in (403, 485) or attempt >= retry_403:
                return out
            attempt += 1
            log("    %s -> %s，冷却 %.0fs 后重试 %d/%d" %
                (tag, out.get("code"), retry_cool, attempt, retry_403))
            time.sleep(retry_cool)
            last = time.monotonic()

    if not spu_id:
        if not code:
            raise ValueError("需要 spuId 或 code")
        resolved = resolve_spu(session, code)
        report["resolve"] = resolved
        if not resolved.get("ok"):
            report["error"] = resolved
            return report
        spu_id = int(resolved["spuId"])
        report["spuId"] = spu_id

    selector = call("skuSelector", api.SKU_SELECTOR,
                    {**session.base_body(), "spuId": spu_id, "scene": "SALE"},
                    plain=True)
    data = selector.get("data") or {}
    report["title"] = (data.get("spuInfo") or {}).get("title") or ""
    skus = data.get("skuList") or []
    if not skus:
        report["error"] = "skuSelector 没有返回尺码"
        return report
    by_id = {int(x["skuId"]): x for x in skus if x.get("skuId")}

    first_sku = int(skus[0]["skuId"])
    price_list = call("querySkuPriceList", api.P + "/querySkuPriceList",
                      {**session.base_body(), "spuId": spu_id, "skuId": first_sku,
                       "appBottomPriceMatchAb": True, "buyerShowMarkAb": True,
                       "controlExperimentalGroupType": "3"})
    price_rows = (price_list.get("data") or {}).get("skuPriceList") or []
    report["skuPriceList"] = price_rows
    report["articleNumber"] = ""

    by_sku = {int(x["skuId"]): x for x in price_rows if x.get("skuId")}
    wanted = None
    if sizes:
        wanted = {str(x).strip() for x in sizes.split(",") if str(x).strip()}
    elif all_records:
        wanted = None
    elif with_records:
        wanted = {"40", "40.5", "41", "42"}

    rows = []
    for sku in skus:
        sid = int(sku["skuId"])
        size = sku_size(sku)
        price_row = by_sku.get(sid) or {}
        guide = price_row.get("suggestPriceGuideInfoDTO") or {}
        estimate = parse_estimate(price_row)
        row = {
            "skuId": sid,
            "size": size,
            "skuProp": sku.get("pvFirstStart") or "",
            "status": sku.get("status"),
            "ask": price_row.get("minBidPrice"),
            "ask_yuan": yuan(price_row.get("minBidPrice")),
            "highest_bid": price_row.get("maxBuyerPrice"),
            "highest_bid_yuan": yuan(price_row.get("maxBuyerPrice")),
            "suggest": guide.get("suggestPrice"),
            "suggest_yuan": yuan(guide.get("suggestPrice")),
            "estimate": estimate,
            "tiers": price_tiers(price_row),
            "deposit": price_row.get("depositPercentageRule") or {},
            "record": None,
            "price_suggest_first": None,
            "queue_top": None,
            "queue_first_price": None,
            "queue_first_price_yuan": None,
            "fastest_price": None,
            "fastest_price_yuan": None,
            "fastest_basis": "",
        }

        if with_records and (wanted is None or size in wanted):
            rec = call("record_%s" % size, api.P + "/querySkuRecord",
                       {**session.base_body(), "skuId": sid, "spuId": spu_id,
                        "controlExperimentalGroupType": "3"}, plain=True)
            summary = record_summary(rec)
            row["record"] = {"code": rec.get("code"), "msg": rec.get("msg"), **summary}
            top = summary.get("queue_top")
            if top and top.get("price") is not None:
                row["queue_top"] = top["price"]
                row["queue_first_price"] = int(top["price"]) + 100
                row["queue_first_price_yuan"] = yuan(row["queue_first_price"])

        if with_suggest_first and (wanted is None or size in wanted):
            sug = call("suggest_%s" % size, api.P + "/price/suggest",
                       {**session.base_body(), "skuId": sid, "isFirst": True})
            row["price_suggest_first"] = {
                "code": sug.get("code"),
                "msg": sug.get("msg"),
                "data": sug.get("data") or {},
            }

        candidates = []
        if row["suggest"] is not None:
            candidates.append((int(row["suggest"]), "querySkuPriceList.suggestPrice"))
        if row["queue_first_price"] is not None:
            candidates.append((row["queue_first_price"], "queue_top+¥1"))
        sug_data = (row["price_suggest_first"] or {}).get("data") or {}
        if sug_data.get("suggestPrice") is not None:
            candidates.append((int(sug_data["suggestPrice"]), "price/suggest.suggestPrice"))
        if candidates:
            row["fastest_price"], row["fastest_basis"] = max(candidates)
            row["fastest_price_yuan"] = yuan(row["fastest_price"])
        rows.append(row)

    report["rows"] = rows
    asks = [x["ask"] for x in rows if x.get("ask") is not None]
    report["summary"] = {
        "title": report["title"],
        "sizes": len(rows),
        "pricedSizes": len(asks),
        "lowestAsk": min(asks) if asks else None,
        "lowestAsk_yuan": yuan(min(asks)) if asks else None,
        "highestAsk": max(asks) if asks else None,
        "highestAsk_yuan": yuan(max(asks)) if asks else None,
        "records": sum(1 for x in rows if x.get("record")),
        "suggestFirst": sum(1 for x in rows if x.get("price_suggest_first")),
    }
    return report


def print_table(rows, limit=0):
    print("  %-7s %-12s %8s %8s %8s %8s %8s %s" %
          ("尺码", "skuId", "最低出售", "建议价", "队列第一", "抢第一", "成交价", "预估/依据"))
    for row in (rows[:limit] if limit else rows):
        rec = row.get("record") or {}
        queue = rec.get("queue_top") or {}
        est = (row.get("estimate") or {}).get("value") or "-"
        basis = row.get("fastest_basis") or "-"
        print("  %-7s %-12s %8s %8s %8s %8s %8s %s/%s" % (
            row.get("size", ""), row.get("skuId", ""),
            fen_text(row.get("ask")), fen_text(row.get("suggest")),
            fen_text(queue.get("price")), fen_text(row.get("queue_first_price")),
            fen_text(row.get("fastest_price")), est, basis))


def write_csv(path, rows):
    cols = ["size", "skuId", "ask_yuan", "suggest_yuan", "highest_bid_yuan",
            "queue_top_price_yuan", "queue_first_price_yuan", "fastest_price_yuan",
            "fastest_basis", "estimate", "record_code", "suggest_first_yuan"]
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=cols)
        writer.writeheader()
        for row in rows:
            rec = row.get("record") or {}
            queue = rec.get("queue_top") or {}
            sug = (row.get("price_suggest_first") or {}).get("data") or {}
            writer.writerow({
                "size": row.get("size"),
                "skuId": row.get("skuId"),
                "ask_yuan": row.get("ask_yuan"),
                "suggest_yuan": row.get("suggest_yuan"),
                "highest_bid_yuan": row.get("highest_bid_yuan"),
                "queue_top_price_yuan": queue.get("price_yuan"),
                "queue_first_price_yuan": row.get("queue_first_price_yuan"),
                "fastest_price_yuan": row.get("fastest_price_yuan"),
                "fastest_basis": row.get("fastest_basis"),
                "estimate": (row.get("estimate") or {}).get("value"),
                "record_code": rec.get("code"),
                "suggest_first_yuan": yuan(sug.get("suggestPrice")),
            })


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--spu", type=int, help="spuId")
    parser.add_argument("--code", help="货号/关键词（未给 --spu 时先搜索）")
    parser.add_argument("--session", default=str(ROOT / "5.72.0" / "device" / "session.json"))
    parser.add_argument("--profile", default=str(ROOT / "5.72.0" / "device" / "device_profile.json"))
    parser.add_argument("--proxy", default="", help="socks5h://user:pass@host:port")
    parser.add_argument("--gap", type=float, default=15.0, help="请求间隔秒；风控严时不要低于 15")
    parser.add_argument("--records", action="store_true", help="拉 querySkuRecord 队列")
    parser.add_argument("--all-records", action="store_true", help="所有尺码都拉队列")
    parser.add_argument("--sizes", help="只对指定尺码拉队列/建议，如 40,40.5,41,42")
    parser.add_argument("--suggest-first", action="store_true", help="拉 price/suggest isFirst=true")
    parser.add_argument("--retry-403", type=int, default=0, help="403/485 冷却后重试次数")
    parser.add_argument("--retry-cool", type=float, default=90.0)
    parser.add_argument("--out", help="完整 JSON 输出")
    parser.add_argument("--csv", help="尺码汇总 CSV")
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()
    if not args.spu and not args.code:
        parser.error("需要 --spu 或 --code")

    session = Session.from_device(args.session, args.profile, proxy=args.proxy or None)
    report = collect(
        session, args.spu, code=args.code or "", sizes=args.sizes,
        all_records=args.all_records, with_records=args.records,
        with_suggest_first=args.suggest_first, gap=args.gap,
        retry_403=args.retry_403, retry_cool=args.retry_cool,
    )
    if report.get("error"):
        print(json.dumps(report["error"], ensure_ascii=False, indent=2))
        return 2

    print("商品:", report.get("title"))
    print("spuId:", report.get("spuId"), "尺码:", report["summary"]["sizes"],
          "有价:", report["summary"]["pricedSizes"])
    print_table(report["rows"], args.limit)

    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                  encoding="utf-8")
        print("JSON ->", args.out)
    if args.csv:
        write_csv(args.csv, report["rows"])
        print("CSV  ->", args.csv)
    return 0


if __name__ == "__main__":
    sys.exit(main())
