#!/usr/bin/env python3
"""5.72.0 一体化分析脚本：货号/SPU -> 尺码 -> 最低出售价/最高还价 -> 预计收入 -> 销售趋势。

可用链路（2026-11-21 实测）：
  search/entry/search/list                     200
  skuSelector(scene=SALE, 明文)                200
  newbidding/buyer/querySkuPriceList           200
  price/sell/query-income-info(明文)           200
  commodity/ice/last-sold-list                 待验（默认开）
  detailV5 / querySellerCenterSaleInfo         403（接口策略，已绕过）

用法：
  python analyze.py --code B90902-900
  python analyze.py --spu 1547881 --gap 20 --out ../reports/1547881.json
  python analyze.py --code B90902-900 --no-trend --csv ../reports/x.csv
"""
import argparse
import csv
import json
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
from sell_analysis import trend_metrics, resolve_spu  # noqa: E402

BID = {0: "普通发货", 2: "立即变现", 5: "闪电仓发"}


def call_plain(s, path, body):
    old = s.headers.get("sks")
    s.headers["sks"] = "0,adw2"
    try:
        return s.call(path, body, encrypt=False)
    finally:
        if old is None:
            s.headers.pop("sks", None)
        else:
            s.headers["sks"] = old


def body_of(resp):
    b = resp.get("body") if isinstance(resp, dict) else None
    return b if isinstance(b, dict) else {}


def yuan(fen):
    return None if fen is None else round(fen / 100.0, 2)


def fetch(s, spu_id, code=None, gap=15.0, with_trend=True, log=print):
    out = {"spuId": spu_id, "code": code or "", "steps": {},
           "ts": datetime.now().isoformat(timespec="seconds")}

    def note(tag, b):
        out["steps"][tag] = {"code": b.get("code"), "msg": b.get("msg")}
        log("  [%s] code=%s %s" % (tag, b.get("code"), b.get("msg") or ""))

    # 1) 搜索（货号时才跑，顺带拿标题/图/展示价）
    if code:
        b = body_of(api.search(s, code, limit=20))
        note("search", b)
        items = (b.get("data") or {}).get("productList") or []
        hit = next((x for x in items if str(x.get("spuId")) == str(spu_id)), items[0] if items else {})
        out["title"] = hit.get("title") or ""
        out["image"] = hit.get("logoUrl") or hit.get("imageUrl") or ""
        out["brand"] = hit.get("brandName") or ""
        out["listPrice"] = yuan(hit.get("price"))
        time.sleep(gap)

    # 2) 出售场景 SKU 列表（明文）
    body = s.base_body(); body.update({"spuId": spu_id, "scene": "SALE"})
    b = body_of(call_plain(s, api.SKU_SELECTOR, body))
    note("skuSelector", b)
    data = b.get("data") or {}
    skus = data.get("skuList") or []
    spu_info = data.get("spuInfo") or {}
    out["title"] = out.get("title") or spu_info.get("title") or ""
    out["image"] = out.get("image") or spu_info.get("logoUrl") or ""
    if not skus:
        out["error"] = "skuSelector 没有返回尺码"
        return out
    time.sleep(gap)

    # 3) 出售中心：bidType 0/2/5 三个渠道（最低出售价 / 最高还价 / 闪电仓发）
    channels = {}
    for bt in (0, 2, 5):
        b = body_of(api.sale_center_info(s, spu_id, bt))
        note("saleCenter_%d" % bt, b)
        if b.get("code") == 200:
            d = b.get("data") or {}
            out.setdefault("articleNumber", d.get("articleNumber") or "")
            for ch in d.get("bidChannelList") or []:
                channels[ch.get("bidType")] = ch
        time.sleep(gap)

    # 兜底：出售中心没价时，用买家侧 querySkuPriceList
    price_map = {}
    if 0 not in channels or not (channels.get(0) or {}).get("skuList"):
        first_sku = skus[0].get("skuId")
        b = body_of(api.query_sku_price_list(s, spu_id, int(first_sku)))
        note("skuPriceList", b)
        price_map = {x.get("skuId"): x
                     for x in ((b.get("data") or {}).get("skuPriceList") or [])}
        time.sleep(gap)

    out["channels"] = {
        str(bt): {"name": ch.get("bidName"), "priceLabel": ch.get("minPriceTabText"),
                  "caption": ch.get("caption")}
        for bt, ch in channels.items()
    }

    # 4) 预计收入（明文，按 bidType 分组）
    body = s.base_body(); body.update({"spuId": spu_id})
    b = body_of(call_plain(s, api.INCOME, body))
    note("income", b)
    income_map = {}
    for grp in b.get("data") or []:
        bt = grp.get("bidType")
        for item in grp.get("skuIncomeList") or []:
            income_map.setdefault(item.get("skuId"), {})[bt] = item.get("incomePrice")

    # 5) 销售趋势
    trend = None
    if with_trend:
        time.sleep(gap)
        b = body_of(api.last_sold_list(s, spu_id, 100))
        note("lastSold", b)
        if b.get("code") == 200:
            trend = trend_metrics(b.get("data") or {})
    out["trend"] = trend

    # 合并
    def ch_map(bt):
        return {x.get("skuId"): x for x in ((channels.get(bt) or {}).get("skuList") or [])}

    m0, m2, m5 = ch_map(0), ch_map(2), ch_map(5)

    rows = []
    for sku in skus:
        sid = sku.get("skuId")
        p = price_map.get(sid) or {}
        c0, c2, c5 = m0.get(sid) or {}, m2.get(sid) or {}, m5.get(sid) or {}
        inc = income_map.get(sid) or {}
        lowest = c0.get("price") if c0.get("price") is not None else p.get("minBidPrice")
        highest = c2.get("price") if c2.get("price") is not None else p.get("maxBuyerPrice")
        rows.append({
            "skuId": sid,
            "size": sku.get("pvSecondStart") or sku.get("skuProp") or "",
            "version": (sku.get("pvFirstStart") or "").replace(
                str(sku.get("pvSecondStart") or ""), "").strip(),
            "status": sku.get("status"),
            "skuProp": c0.get("skuProp") or sku.get("pvFirstStart") or "",
            "lowestAsk": yuan(lowest),
            "highestBid": yuan(highest),
            "buyerBiddingNo": c2.get("buyerBiddingNo"),
            "flashWarehouse": yuan(c5.get("price")),
            "income": {BID.get(k, str(k)): yuan(v) for k, v in sorted(inc.items())},
            "income_普通": yuan(inc.get(0)),
            "income_立即变现": yuan(inc.get(2)),
            "income_闪电仓发": yuan(inc.get(5)),
        })
    out["skuTable"] = rows
    asks = [r["lowestAsk"] for r in rows if r["lowestAsk"] is not None]
    out["summary"] = {
        "sizes": len(rows),
        "pricedSizes": len(asks),
        "lowestAskMin": min(asks) if asks else None,
        "lowestAskMax": max(asks) if asks else None,
        "lowestAskAvg": round(sum(asks) / len(asks), 2) if asks else None,
    }
    return out


def print_table(rows, limit=0):
    print("  %-8s %-12s %10s %10s %10s %10s %10s" %
          ("尺码", "skuId", "最低出售", "最高还价", "收入-普通", "收入-变现", "收入-闪电"))
    for r in (rows[:limit] if limit else rows):
        def f(v):
            return "-" if v is None else "%.2f" % v
        print("  %-8s %-12s %10s %10s %10s %10s %10s" % (
            r["size"], r["skuId"], f(r["lowestAsk"]), f(r["highestBid"]),
            f(r["income_普通"]), f(r["income_立即变现"]), f(r["income_闪电仓发"])))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--code", help="货号/关键词")
    ap.add_argument("--spu", type=int, help="已知 spuId")
    ap.add_argument("--session", default=str(ROOT / "5.72.0" / "device" / "session.json"))
    ap.add_argument("--profile", default=str(ROOT / "5.72.0" / "device" / "device_profile.json"))
    ap.add_argument("--gap", type=float, default=15.0, help="接口间隔秒（默认 15）")
    ap.add_argument("--proxy", default="", help="socks5h://user:pass@host:port")
    ap.add_argument("--no-trend", action="store_true")
    ap.add_argument("--out", help="JSON 输出路径")
    ap.add_argument("--csv", help="CSV 输出路径")
    ap.add_argument("--limit", type=int, default=0, help="控制台只显示前 N 个尺码")
    a = ap.parse_args()

    sess = Session.from_device(a.session, a.profile, proxy=a.proxy or None)
    spu_id = a.spu
    if not spu_id:
        if not a.code:
            raise SystemExit("需要 --code 或 --spu")
        print("[1] 搜索货号 %s ..." % a.code)
        res = resolve_spu(sess, a.code)
        print("   ", json.dumps(res, ensure_ascii=False))
        if not res.get("ok"):
            return 2
        spu_id = int(res["spuId"])

    print("[2] spuId=%s 抓取出售数据（gap=%.0fs）..." % (spu_id, a.gap))
    report = fetch(sess, spu_id, a.code, gap=a.gap, with_trend=not a.no_trend)
    if report.get("error"):
        print("!!", report["error"])
        return 3

    print("\n标题:", report.get("title"))
    print("汇总:", json.dumps(report.get("summary"), ensure_ascii=False))
    if report.get("trend"):
        t = report["trend"]
        print("趋势: 7d均价=%s 30d均价=%s 30d最低=%s 30d成交=%s" % (
            t.get("avg_price_7d"), t.get("avg_price_30d"),
            t.get("lowest_price_30d"), t.get("sold_count_30d")))
    print()
    print_table(report["skuTable"], a.limit)

    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(json.dumps(report, ensure_ascii=False, indent=2),
                               encoding="utf-8")
        print("\nJSON ->", a.out)
    if a.csv:
        Path(a.csv).parent.mkdir(parents=True, exist_ok=True)
        cols = ["skuId", "size", "version", "skuProp", "lowestAsk", "highestBid",
                "buyerBiddingNo", "flashWarehouse",
                "income_普通", "income_立即变现", "income_闪电仓发"]
        with open(a.csv, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            w.writerows(report["skuTable"])
        print("CSV  ->", a.csv)
    return 0


if __name__ == "__main__":
    sys.exit(main())
