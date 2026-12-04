#!/usr/bin/env python3
"""5.72.0 报价单：货号/SPU -> 全尺码还价建议 -> 指定尺码可买上限/每双明细/总价。

输出：
  - Excel：尺码还价 / 购买总览 / 渠道对比 / 每双明细 / 逐件价格
  - JSON：完整接口响应，便于二次处理

用法：
  python quote.py --code 553558-040 --size 40.5
  python quote.py --spu 1547881 --size 40,40.5,41,42
  python quote.py --spu 1547881 --all-multi --gap 15
"""
import argparse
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

from openpyxl import Workbook  # noqa: E402
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side  # noqa: E402
from openpyxl.utils import get_column_letter  # noqa: E402

from dewu572.client import Session  # noqa: E402
from dewu572 import api  # noqa: E402
from bargain import (  # noqa: E402
    body_of, call_plain, parse_estimate, price_tiers, request_gap, sku_size, yuan,
)
from sell_analysis import resolve_spu  # noqa: E402

CH_NAME = {
    0: "闪电直发",
    1: "全球购·韩国",
    2: "普通发货",
    3: "95分·全新未使用",
    4: "95分·全新微瑕",
}
TRADE_TYPE = {0: "普通发货", 2: "闪电直发", 3: "全球购", 95: "95分"}


def money(fen):
    return None if fen is None else round(fen / 100.0, 2)


def parse_limit(toast, num, requested):
    match = re.search(r"限购\s*(\d+)\s*件", str(toast or ""))
    if match:
        return int(match.group(1)), "toast"
    if isinstance(num, int) and num > 0:
        return num, "data.num"
    return requested, "requested"


def call(session, tag, path, body, plain=False, gap=15.0, retry_403=0,
         retry_cool=90.0, last=None, log=print):
    request_gap(last[0] if last else None, gap)
    if last is not None:
        last[0] = time.monotonic()
    for attempt in range(retry_403 + 1):
        if plain:
            out = call_plain(session, path, body)
        else:
            out = body_of(session.call(path, body))
        if out.get("code") not in (403, 485) or attempt >= retry_403:
            return out
        log("    %s -> %s，冷却 %.0fs 后重试 %d/%d" %
            (tag, out.get("code"), retry_cool, attempt + 1, retry_403))
        time.sleep(retry_cool)
        if last is not None:
            last[0] = time.monotonic()


def fetch_sizes(session, spu_id, gap=15.0, retry_403=0, retry_cool=90.0, log=print):
    state = [None]
    selector = call(session, "skuSelector", api.SKU_SELECTOR,
                    {**session.base_body(), "spuId": spu_id, "scene": "SALE"},
                    plain=True, gap=gap, retry_403=retry_403,
                    retry_cool=retry_cool, last=state, log=log)
    data = selector.get("data") or {}
    title = (data.get("spuInfo") or {}).get("title") or ""
    skus = data.get("skuList") or []
    if not skus:
        return {"title": title, "rows": [], "raw": {"skuSelector": selector}}

    first_sku = int(skus[0]["skuId"])
    price_list = call(session, "querySkuPriceList", api.P + "/querySkuPriceList",
                      {**session.base_body(), "spuId": spu_id, "skuId": first_sku,
                       "appBottomPriceMatchAb": True, "buyerShowMarkAb": True,
                       "controlExperimentalGroupType": "3"},
                      gap=gap, retry_403=retry_403, retry_cool=retry_cool,
                      last=state, log=log)
    price_rows = (price_list.get("data") or {}).get("skuPriceList") or []
    by_sku = {int(x["skuId"]): x for x in price_rows if x.get("skuId")}

    rows = []
    for sku in skus:
        sid = int(sku["skuId"])
        p = by_sku.get(sid) or {}
        guide = p.get("suggestPriceGuideInfoDTO") or {}
        estimate = parse_estimate(p)
        rows.append({
            "size": sku_size(sku),
            "skuId": sid,
            "skuProp": sku.get("pvFirstStart") or "",
            "status": sku.get("status"),
            "ask": p.get("minBidPrice"),
            "ask_yuan": money(p.get("minBidPrice")),
            "highest_bid": p.get("maxBuyerPrice"),
            "highest_bid_yuan": money(p.get("maxBuyerPrice")),
            "suggest": guide.get("suggestPrice"),
            "suggest_yuan": money(guide.get("suggestPrice")),
            "estimate": estimate,
            "tiers": price_tiers(p),
            "deposit": p.get("depositPercentageRule") or {},
            "price_guide": (guide.get("priceGuideInfos") or [{}])[0].get("priceGuideText", ""),
        })
    return {"title": title, "rows": rows,
            "raw": {"skuSelector": selector, "querySkuPriceList": price_list}}


def normalize_multi(body, requested, gap=15.0):
    data = body.get("data") or {}
    toast = data.get("toast") or ""
    limit, limit_source = parse_limit(toast, data.get("num"), requested)
    detail_items = []
    md_channels = (data.get("multiDetail") or {}).get("channelInfos") or []
    for ci in md_channels:
        name = ci.get("tradeDesc") or ""
        items = [p for p in (ci.get("priceDetails") or [])
                 if str(p.get("text", "")).startswith("第")]
        total = next((p for p in (ci.get("priceDetails") or [])
                      if p.get("text") == "总价"), {})
        detail_items.append({"channel": name, "items": items, "total": total})

    channels = []
    for i, c in enumerate(data.get("tradeChannelInfoList") or []):
        details = c.get("details") or []
        name = c.get("tradeDesc") or (details[0].get("channelName") if details else "")
        name = name or CH_NAME.get(i) or "渠道%d" % i
        channels.append({
            "name": name,
            "tradeType": c.get("tradeType"),
            "tradeTypeText": TRADE_TYPE.get(c.get("tradeType"), str(c.get("tradeType"))),
            "bidType": c.get("bidType"),
            "multiBuy": bool(details),
            "qty": len(details) if details else 1,
            "total": c.get("price"),
            "total_yuan": money(c.get("price")),
            "activity": c.get("activePrice"),
            "activity_yuan": money(c.get("activePrice")),
            "unit": c.get("price") if not details else None,
            "unit_yuan": money(c.get("price") if not details else None),
            "arrival": c.get("arrivalTimeText") or "",
            "agingMaxDays": c.get("itemDetailAgingMaxTime"),
            "additiveDesc": c.get("additiveDesc") or "",
            "details": details,
            "saleInvNo": c.get("saleInventoryNo") or "",
        })

    detail_channels = [c for c in channels if c["details"]]
    if detail_channels:
        chosen = min(detail_channels,
                     key=lambda c: c["activity"] if c["activity"] is not None else c["total"])
    else:
        chosen = min(channels, key=lambda c: c["activity"] if c["activity"] is not None else c["total"]) if channels else None

    md_chosen = None
    if chosen:
        md_chosen = next((x for x in detail_items if x["channel"] == chosen["name"]), None)
        if md_chosen is None:
            for x in detail_items:
                if (x["total"].get("activityPrice") or x["total"].get("price")) == (
                        chosen["activity"] or chosen["total"]):
                    md_chosen = x
                    break

    items = (md_chosen or {}).get("items") or []
    if not items:
        items = [{"price": x.get("price"), "text": "第%d件" % j}
                 for j, x in enumerate((chosen or {}).get("details") or [], 1)]
    quoted_qty = len(items) or len((chosen or {}).get("details") or []) or limit
    purch_qty = min(limit, quoted_qty) if quoted_qty else limit
    purch_items = items[:purch_qty]

    def item_price(x, activity=True):
        if activity and x.get("activityPrice") is not None:
            return x.get("activityPrice")
        return x.get("price")

    purch_total = sum(item_price(x) or 0 for x in purch_items)
    details_total = sum((x.get("price") or 0) for x in purch_items)
    quoted_total = data.get("totalPrice")
    purch_avg = round(purch_total / purch_qty / 100.0, 2) if purch_qty else None

    per_item = []
    for j, x in enumerate((chosen or {}).get("details") or [], 1):
        aging = x.get("agingTrackingInfo") or {}
        per_item.append({
            "size": None,
            "channel": chosen["name"] if chosen else "",
            "seq": j,
            "price": x.get("price"),
            "price_yuan": money(x.get("price")),
            "saleInvNo": x.get("saleInvNo"),
            "channelName": x.get("channelName") or "",
            "agingMin": aging.get("min"),
            "agingMax": aging.get("max"),
            "within_limit": j <= purch_qty,
        })

    price_items = []
    for j, x in enumerate(items, 1):
        price_items.append({
            "size": None,
            "channel": (md_chosen or {}).get("channel") or (chosen or {}).get("name", ""),
            "label": x.get("text") or "第%d件" % j,
            "price": x.get("price"),
            "price_yuan": money(x.get("price")),
            "activityPrice": x.get("activityPrice"),
            "activityPrice_yuan": money(x.get("activityPrice")),
            "within_limit": j <= purch_qty,
        })

    return {
        "raw": body,
        "toast": toast,
        "limit": limit,
        "limit_source": limit_source,
        "quoted_qty": quoted_qty,
        "purch_qty": purch_qty,
        "quoted_total": quoted_total,
        "quoted_total_yuan": money(quoted_total),
        "purch_total": purch_total,
        "purch_total_yuan": money(purch_total),
        "details_total": details_total,
        "details_total_yuan": money(details_total),
        "purch_avg_yuan": purch_avg,
        "chosen_channel": chosen["name"] if chosen else "",
        "chosen_arrival": chosen["arrival"] if chosen else "",
        "channels": channels,
        "per_item": per_item,
        "price_items": price_items,
        "md_channels": detail_items,
        "error": None if data else (body.get("toast") or body.get("msg") or "multi 无 data"),
    }


def fetch_multi(session, spu_id, sku_id, requested, gap=15.0,
                retry_403=0, retry_cool=90.0, last=None, log=print):
    body = call(session, "buy-layer/multi", api.B + "/multi",
                {**session.base_body(), "skuId": sku_id, "spuId": spu_id,
                 "num": requested, "tradeTypes": [2, 3, 0, 95],
                 "needRemove95": False},
                gap=gap, retry_403=retry_403, retry_cool=retry_cool,
                last=last, log=log)
    return normalize_multi(body, requested)


def choose_targets(rows, size_arg, all_multi=False):
    if all_multi:
        return rows
    if size_arg:
        wanted = {x.strip() for x in size_arg.split(",") if x.strip()}
        return [x for x in rows if x["size"] in wanted]
    priced = [x for x in rows if x.get("ask") is not None]
    if not priced:
        return rows[:1]
    return [min(priced, key=lambda x: x["ask"])]


def build_report(session, spu_id, code="", size_arg="", all_multi=False,
                 requested=10, gap=15.0, retry_403=0, retry_cool=90.0, log=print):
    report = {
        "code": code,
        "spuId": spu_id,
        "ts": datetime.now().isoformat(timespec="seconds"),
        "requested": requested,
        "sizes": [],
        "multi": [],
    }
    sizes = fetch_sizes(session, spu_id, gap=gap, retry_403=retry_403,
                        retry_cool=retry_cool, log=log)
    report["title"] = sizes["title"]
    report["sizes"] = sizes["rows"]
    report["raw_sizes"] = sizes["raw"]
    targets = choose_targets(sizes["rows"], size_arg, all_multi)
    report["targets"] = [x["size"] for x in targets]

    state = [None]
    for row in targets:
        log("  拉取 %s 码多件报价..." % row["size"])
        m = fetch_multi(session, spu_id, row["skuId"], requested,
                        gap=gap, retry_403=retry_403, retry_cool=retry_cool,
                        last=state, log=log)
        m["size"] = row["size"]
        m["skuId"] = row["skuId"]
        m["suggest"] = row.get("suggest")
        m["suggest_yuan"] = row.get("suggest_yuan")
        m["estimate"] = row.get("estimate")
        report["multi"].append(m)
    return report


def style_sheet(ws, widths):
    hdr = Font(bold=True, color="FFFFFF")
    fill = PatternFill("solid", fgColor="2F5597")
    thin = Side(style="thin", color="D9D9D9")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    for cell in ws[1]:
        cell.font = hdr
        cell.fill = fill
        cell.alignment = Alignment(horizontal="center", vertical="center")
    for row in ws.iter_rows(min_row=1, max_row=ws.max_row, max_col=len(widths)):
        for cell in row:
            cell.border = border
    for i, width in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = width
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions


def write_xlsx(path, report):
    wb = Workbook()
    ws = wb.active
    ws.title = "尺码还价"
    ws.append(["尺码", "skuId", "最低出售¥", "推荐还价¥", "预计售出",
               "最高还价¥", "95折¥", "9折¥", "85折¥", "采集文案"])
    for row in report["sizes"]:
        tiers = {x.get("label"): x.get("price_yuan") for x in row.get("tiers") or []}
        ws.append([
            row["size"], row["skuId"], row.get("ask_yuan"), row.get("suggest_yuan"),
            (row.get("estimate") or {}).get("value") or "",
            row.get("highest_bid_yuan"), tiers.get("售价的95折"), tiers.get("售价的9折"),
            tiers.get("售价的85折"), (row.get("estimate") or {}).get("text") or "",
        ])
    style_sheet(ws, [8, 12, 11, 11, 10, 11, 10, 10, 10, 52])

    ws = wb.create_sheet("购买总览")
    ws.append(["尺码", "skuId", "请求件数", "可买上限", "限购提示", "请求件数报价总价¥",
               "可买件数总价¥", "单双均价¥", "最低渠道", "到货", "推荐还价¥", "预计售出"])
    for m in report["multi"]:
        ws.append([
            m.get("size"), m.get("skuId"), report["requested"], m.get("limit"),
            m.get("toast") or "", m.get("quoted_total_yuan"), m.get("purch_total_yuan"),
            m.get("purch_avg_yuan"), m.get("chosen_channel") or "", m.get("chosen_arrival") or "",
            m.get("suggest_yuan"), (m.get("estimate") or {}).get("value") or "",
        ])
    style_sheet(ws, [8, 12, 9, 9, 42, 16, 15, 11, 14, 13, 11, 10])

    ws = wb.create_sheet("渠道对比")
    ws.append(["尺码", "渠道", "类型", "bidType", "支持多件", "件数", "总价¥", "活动价¥",
               "单双价¥", "到货", "时效上限(天)", "限购说明", "明细条数", "库存号"])
    for m in report["multi"]:
        for c in m.get("channels") or []:
            ws.append([m.get("size"), c["name"], c["tradeTypeText"], c["bidType"],
                       "是" if c["multiBuy"] else "否", c["qty"], c["total_yuan"],
                       c["activity_yuan"], c["unit_yuan"], c["arrival"],
                       c["agingMaxDays"], c["additiveDesc"], len(c["details"]), c["saleInvNo"]])
    style_sheet(ws, [8, 18, 12, 8, 9, 6, 11, 11, 11, 13, 13, 14, 10, 24])

    ws = wb.create_sheet("每双明细")
    ws.append(["尺码", "渠道", "序号", "价格¥", "库存编号", "明细渠道名",
               "时效min", "时效max", "计入可买上限"])
    for m in report["multi"]:
        for x in m.get("per_item") or []:
            ws.append([m.get("size"), x["channel"], x["seq"], x["price_yuan"],
                       x["saleInvNo"], x["channelName"], x["agingMin"], x["agingMax"],
                       "是" if x["within_limit"] else "否"])
    style_sheet(ws, [8, 14, 6, 10, 24, 12, 9, 9, 12])

    ws = wb.create_sheet("逐件价格")
    ws.append(["尺码", "渠道", "条目", "价格¥", "活动价¥", "计入可买上限"])
    for m in report["multi"]:
        for x in m.get("price_items") or []:
            ws.append([m.get("size"), x["channel"], x["label"], x["price_yuan"],
                       x["activityPrice_yuan"], "是" if x["within_limit"] else "否"])
    style_sheet(ws, [8, 14, 10, 10, 10, 12])

    ws = wb.create_sheet("接口状态")
    ws.append(["接口", "说明"])
    ws.append(["search/entry/search/list", "货号 -> spuId（货号搜索可能不到，失败请用 --spu）"])
    ws.append(["index/ice/sku/skuSelector", "spuId -> 尺码/skuId"])
    ws.append(["newbidding/buyer/querySkuPriceList", "全尺码推荐还价 + 预计匹配时长"])
    ws.append(["biz-aggregate/buy-layer/multi", "可买上限/渠道/每双明细/总价"])
    ws.append(["金额单位", "接口为分，Excel 统一为元"])
    style_sheet(ws, [46, 80])

    Path(path).parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


def print_summary(report, limit=0):
    print("商品:", report.get("title"))
    print("spuId:", report["spuId"], "尺码:", len(report["sizes"]))
    print("\n尺码还价：")
    print("  %-7s %-12s %9s %9s %-8s" % ("尺码", "skuId", "最低出售", "推荐还价", "预计售出"))
    for row in (report["sizes"][:limit] if limit else report["sizes"]):
        print("  %-7s %-12s %9s %9s %-8s" % (
            row["size"], row["skuId"],
            "-" if row.get("ask_yuan") is None else "¥%.2f" % row["ask_yuan"],
            "-" if row.get("suggest_yuan") is None else "¥%.2f" % row["suggest_yuan"],
            (row.get("estimate") or {}).get("value") or "-"))
    print("\n购买明细：")
    for m in report["multi"]:
        print("  %s 码：可买 %s 件，请求 %s 件报价 ¥%s，按上限合计 ¥%s，渠道 %s，%s" % (
            m.get("size"), m.get("limit"), report["requested"],
            m.get("quoted_total_yuan"), m.get("purch_total_yuan"),
            m.get("chosen_channel") or "-", m.get("chosen_arrival") or "-"))
        if m.get("toast"):
            print("    提示:", m["toast"])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--code", help="货号，如 553558-040")
    parser.add_argument("--spu", type=int, help="已知 spuId，优先于 --code")
    parser.add_argument("--size", help="购买明细尺码，逗号分隔，如 40.5,41；不填取最低出售价尺码")
    parser.add_argument("--all-multi", action="store_true", help="所有尺码都拉 buy-layer/multi（慢）")
    parser.add_argument("--qty", type=int, default=10, help="buy-layer/multi 请求件数，默认 10")
    parser.add_argument("--gap", type=float, default=15.0, help="请求间隔秒")
    parser.add_argument("--retry-403", type=int, default=0)
    parser.add_argument("--retry-cool", type=float, default=90.0)
    parser.add_argument("--session", default=str(ROOT / "5.72.0" / "device" / "session.json"))
    parser.add_argument("--profile", default=str(ROOT / "5.72.0" / "device" / "device_profile.json"))
    parser.add_argument("--proxy", default="")
    parser.add_argument("--xlsx", help="Excel 输出路径")
    parser.add_argument("--json", help="JSON 输出路径")
    parser.add_argument("--limit", type=int, default=0, help="控制台只显示前 N 个尺码")
    args = parser.parse_args()
    if not args.spu and not args.code:
        parser.error("需要 --code 或 --spu")
    if args.qty < 1 or args.qty > 10:
        parser.error("--qty 建议 1~10；超过 10 服务端会返回“不能超过最大可选数量”")

    session = Session.from_device(args.session, args.profile, proxy=args.proxy or None)
    spu_id = args.spu
    if not spu_id:
        print("解析货号 %s ..." % args.code)
        resolved = resolve_spu(session, args.code)
        if not resolved.get("ok"):
            print("货号未稳定命中:", json.dumps(resolved, ensure_ascii=False))
            print("请改用 --spu <spuId>；或先用搜索确认货号。")
            return 2
        spu_id = int(resolved["spuId"])
        print("  ->", spu_id, resolved.get("title") or "")

    report = build_report(session, spu_id, code=args.code or "", size_arg=args.size or "",
                          all_multi=args.all_multi, requested=args.qty, gap=args.gap,
                          retry_403=args.retry_403, retry_cool=args.retry_cool)
    if not report["sizes"]:
        print("没有拿到尺码，接口原始响应见 JSON/控制台。")
        return 3

    key = args.code or str(spu_id)
    safe = re.sub(r"[^0-9A-Za-z._-]+", "_", key)
    xlsx = args.xlsx or str(ROOT / "5.72.0" / "reports" / (safe + "_quote.xlsx"))
    js = args.json or str(ROOT / "5.72.0" / "reports" / (safe + "_quote.json"))
    write_xlsx(xlsx, report)
    Path(js).parent.mkdir(parents=True, exist_ok=True)
    Path(js).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print_summary(report, args.limit)
    print("\nExcel ->", xlsx)
    print("JSON  ->", js)
    return 0


if __name__ == "__main__":
    sys.exit(main())
