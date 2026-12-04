#!/usr/bin/env python3
"""5.72.0 出售链路分析：货号/SPU -> 搜索 -> 详情 -> 出售中心 -> 预计收入 -> 销售趋势。

接口：
  POST /api/v1/app/search/entry/search/list                     搜索（货号/关键词）
  POST /api/v1/app/index/ice/flow/product/detailV5              商品详情
  POST /api/v1/app/inventory/price/sell/querySellerCenterSaleInfo  分尺码出价（最低出售价/最高还价）
  POST /api/v1/app/trade-price-center/price/sell/query-income-info 各 bidType 预计收入
  POST /api/v1/app/commodity/ice/last-sold-list                  销售趋势（逐日均价 + 最近成交）
  POST /api/v1/app/newbidding/seller/valid                      能否出售

bidType：0=普通发货 2=立即变现 5=闪电仓发 95=闲置出售
金额单位：分。

用法：
  python sell_analysis.py --code B90902-900
  python sell_analysis.py --spu 1237506 --sku 0 --out report.json
  python sell_analysis.py --spu 1237506 --session ../device/session.json
"""
import argparse
import json
import os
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

DEFAULT_SESSION = ROOT / "5.72.0" / "device" / "session.json"
DEFAULT_PROFILE = ROOT / "5.72.0" / "device" / "device_profile.json"
BID_LABELS = api.BID_TYPES


def norm_code(value):
    return re.sub(r"[^0-9A-Z]", "", str(value or "").upper())


_SN_SUFFIX_SEPARATORS = set("-_/\\_.:#|,;，；、+ ")


def _sn_has_variant_suffix(raw, prefix_len):
    """归一化前缀后是否还有颜色/款式后缀，如 X000009612-Black、HP3480鞋。"""
    seen = 0
    raw = str(raw or "").strip()
    for i, ch in enumerate(raw):
        if ch.isascii() and ch.isalnum():
            if seen < prefix_len:
                seen += 1
            else:
                return False
            continue
        if seen != prefix_len:
            continue
        if ch not in _SN_SUFFIX_SEPARATORS:
            return False
        suffix = raw[i + 1:]
        return any(c.isalpha() or ord(c) > 127 for c in suffix)
    return False


def code_match(value, target):
    """货号匹配：完全相同，或一方是另一方的颜色/款式前缀。"""
    a, b = str(value or "").strip(), str(target or "").strip()
    ak, bk = norm_code(a), norm_code(b)
    if not ak or not bk:
        return False
    if ak == bk:
        return True
    if min(len(ak), len(bk)) < 6:
        return False
    if len(ak) > len(bk) and ak.startswith(bk):
        return _sn_has_variant_suffix(a, len(bk))
    if len(bk) > len(ak) and bk.startswith(ak):
        return _sn_has_variant_suffix(b, len(ak))
    return False


def load_session(path, profile_path, proxy=None):
    p = Path(path)
    if p.suffix == ".json" and "session" in p.name:
        return Session.from_device(str(p), str(profile_path), proxy=proxy)
    return Session.from_request_file(str(p))


def _yuan(fen):
    return None if fen is None else round(fen / 100.0, 2)


_SN_PATTERNS = (
    re.compile(r"\b[A-Z]{1,4}\d{4,12}(?:-\d{1,4})?\b"),
    re.compile(r"\b\d{6,7}-\d{3}\b"),
)
_SN_STOP = {"SKU", "SPU", "APP", "USB", "NBA", "GPS", "TEAM", "CODE", "PRO", "NEW",
            "TOP", "ONE", "LOW", "MID", "HIT", "AIR", "SIZE", "ITEM", "TYPE", "PART",
            "BOX", "SET", "RUN", "JORDAN", "NIKE", "PUMA", "ADIDAS", "VANS", "CONVERSE"}
_ARTICLE_FIELDS = ("articleNumber", "articleNumbers", "otherNumbers", "articleNo")
_ARTICLE_LABELS = {"货号", "主货号", "辅助货号", "副货号", "款号", "商家货号", "商品货号"}


def _sns_from_title(title):
    """从标题里提取全部货号。"""
    text = str(title or "").upper()
    out, seen = [], set()
    for rx in _SN_PATTERNS:
        for match in rx.finditer(text):
            token = match.group(0).replace(" ", "")
            stem = re.match(r"[A-Z]+", token)
            if stem and stem.group(0) in _SN_STOP:
                continue
            if re.fullmatch(r"\d{2,3}-\d{2}", token):
                continue
            key = norm_code(token)
            if key and key not in seen:
                seen.add(key)
                out.append(token)
    return out


def _article_candidates(data):
    """详情里的全部货号 (值, 字段路径)：主货号 + 辅助/副货号。

    得物把辅助货号放在 detail.articleNumbers / detail.otherNumbers；
    basicParam.windowsListV2 和 basicList 还会用中文 key（主货号/辅助货号）再给一份。
    """
    data = data or {}
    detail = data.get("detail") or {}
    out, seen = [], set()

    def add(value, field):
        for part in re.split(r"[,，;；\n]+", str(value or "")):
            sn = part.strip()
            key = norm_code(sn)
            if sn and key and key not in seen:
                seen.add(key)
                out.append((sn, field))

    for name, src in (("detail", detail), ("data", data)):
        for key in _ARTICLE_FIELDS:
            value = src.get(key)
            if value in (None, ""):
                continue
            if isinstance(value, (list, tuple)):
                for item in value:
                    add(item, "%s.%s[]" % (name, key))
            else:
                add(value, "%s.%s" % (name, key))

    basic = data.get("basicParam") or {}
    for group in basic.get("windowsListV2") or []:
        for param in group.get("paramModelList") or []:
            label = str(param.get("key") or "").strip()
            if label in _ARTICLE_LABELS:
                add(param.get("value"), "basicParam.%s" % label)
    for param in basic.get("basicList") or []:
        label = str(param.get("key") or "").strip()
        if label in _ARTICLE_LABELS:
            add(param.get("value"), "basicParam.basicList.%s" % label)
    return out


def _articles_from_detail(data):
    return [value for value, _ in _article_candidates(data)]


def resolve_spu(session, code, limit=20, verify=True):
    """货号 -> spuId：搜索候选 + 主/副货号字段比对。"""
    r = api.search(session, code, limit=limit)
    body = r["body"] if isinstance(r["body"], dict) else {}
    if body.get("code") != 200:
        return {"ok": False, "code": body.get("code"), "msg": body.get("msg"),
                "error": "search failed"}
    items = (body.get("data") or {}).get("productList") or []
    checked = 0
    for it in items:
        spu_id = it.get("spuId")
        title = str(it.get("title") or "")
        if not spu_id or "待上架" in title:
            continue
        title_codes = _sns_from_title(title)
        title_hit = next((x for x in title_codes if code_match(x, code)), "")
        if title_hit:
            return {"ok": True, "spuId": spu_id, "title": title,
                    "articleNumber": title_hit, "matchedBy": "title",
                    "matchedField": "search.title", "candidates": len(items)}
        if not verify or checked >= 5:
            continue
        checked += 1
        # 出售中心接口小、返回快，先核对主货号；未命中再查详情拿副货号。
        try:
            sc = api.sale_center_info(session, int(spu_id), bid_type=0)
            sb = sc["body"] if isinstance(sc["body"], dict) else {}
            sd = sb.get("data") or {}
            main_code = str(sd.get("articleNumber") or "")
            if main_code and code_match(main_code, code):
                return {"ok": True, "spuId": spu_id, "title": title,
                        "articleNumber": main_code, "matchedBy": "saleCenter",
                        "matchedField": "data.articleNumber",
                        "candidates": len(items)}
        except Exception:
            pass
        try:
            d = api.detail_v5(session, int(spu_id))
        except Exception:
            continue
        dd = d["body"] if isinstance(d["body"], dict) else {}
        if dd.get("code") != 200:
            continue
        arts = _article_candidates(dd.get("data") or {})
        hit = next(((value, field) for value, field in arts if code_match(value, code)), None)
        if hit:
            return {"ok": True, "spuId": spu_id, "title": title,
                    "articleNumber": hit[0], "matchedBy": "detail",
                    "matchedField": hit[1],
                    "articleNumbers": [value for value, _ in arts],
                    "candidates": len(items)}
    return {"ok": False, "error": "no candidate matched", "candidates": len(items)}


def _channels(sale_body):
    data = (sale_body.get("data") or {}) if isinstance(sale_body, dict) else {}
    return data, {ch.get("bidType"): ch for ch in (data.get("bidChannelList") or [])}


def collect(session, spu_id, sku_id=0, want=("detail", "sale", "income", "trend", "valid"), gap=0.0):
    report = {"spuId": spu_id, "ts": datetime.now().isoformat(timespec="seconds"),
              "requests": {}}

    def run(tag, fn):
        if tag not in want:
            return None
        if gap:
            time.sleep(gap)
        try:
            r = fn()
        except Exception as exc:  # noqa: BLE001
            report["requests"][tag] = {"error": f"{type(exc).__name__}: {exc}"}
            return None
        body = r["body"] if isinstance(r["body"], dict) else {"raw": str(r["body"])[:300]}
        report["requests"][tag] = {"code": body.get("code"), "msg": body.get("msg")}
        if body.get("code") in (403, 485) and tag in ("sale", "income", "trend"):
            report["blocked"] = {"tag": tag, "code": body.get("code"),
                                 "msg": body.get("msg"), "data": body.get("data")}
        if body.get("code") == 403 and tag == "detail":
            report["detail_blocked"] = ("detailV5 登录态被服务端拒绝（已知策略问题，"
                                        "用 search.productList 兜底）")
        return body

    detail = run("detail", lambda: api.detail_v5(session, spu_id, sku_id))
    if detail and detail.get("code") == 200:
        d = detail.get("data") or {}
        report["title"] = d.get("title") or ((d.get("detail") or {}).get("title"))
        report["articleNumbers"] = _articles_from_detail(d)[:3]
        report["brand"] = d.get("brandName") or ((d.get("detail") or {}).get("brandName"))
        report["image"] = d.get("logoUrl") or ((d.get("detail") or {}).get("logoUrl"))

    sale = run("sale", lambda: api.sale_center_info(session, spu_id, 0))
    sale2 = run("sale_bid2", lambda: api.sale_center_info(session, spu_id, 2))
    channels = {}
    article = ""
    for body in (sale, sale2):
        if body and body.get("code") == 200:
            data, chs = _channels(body)
            channels.update(chs)
            article = article or str(data.get("articleNumber") or "")
    if article:
        report["articleNumber"] = article
    report["channels"] = {
        str(t): {"bidType": t, "name": BID_LABELS.get(t, str(t)),
                 "priceLabel": ch.get("minPriceTabText"),
                 "caption": ch.get("caption"),
                 "sizes": ch.get("skuList") or []}
        for t, ch in sorted(channels.items()) if isinstance(t, int)
    }

    income = run("income", lambda: api.income_info(session, spu_id))
    income_map = {}
    if income and income.get("code") == 200:
        for group in income.get("data") or []:
            bt = group.get("bidType")
            for item in group.get("skuIncomeList") or []:
                income_map.setdefault(item.get("skuId"), {})[bt] = item.get("incomePrice")
    report["income"] = {str(k): {str(bt): v for bt, v in sorted(m.items())}
                        for k, m in income_map.items()}

    trend = run("trend", lambda: api.last_sold_list(session, spu_id, 100))
    if trend and trend.get("code") == 200:
        report["trend"] = trend_metrics(trend.get("data") or {})

    valid = run("valid", lambda: api.seller_valid(session, spu_id))
    if valid and valid.get("code") == 200:
        vd = valid.get("data") or {}
        report["sellable"] = {
            "isMerchant": vd.get("isMerchant"),
            "userRealName": vd.get("userRealName"),
            "tips": (vd.get("validTipsDTO") or {}).get("title")
                    or (vd.get("validTipsDTO") or {}).get("content"),
        }
    report["skuTable"] = merge_sizes(report)
    return report


def _size_of(sku):
    return sku.get("skuProp") or sku.get("size") or sku.get("pvSecondStart") or ""


def merge_sizes(report):
    """把三个渠道 + 预计收入按 SKU 合并成一行一只鞋。"""
    rows = {}
    for ch in report.get("channels", {}).values():
        bt = ch["bidType"]
        for sku in ch["sizes"]:
            sid = sku.get("skuId")
            if not sid:
                continue
            row = rows.setdefault(sid, {"skuId": sid, "size": _size_of(sku)})
            row["bt%d" % bt] = sku.get("price")
            if sku.get("buyerBiddingNo"):
                row["bt%d_no" % bt] = sku.get("buyerBiddingNo")
    for sid_s, inc in report.get("income", {}).items():
        sid = int(sid_s)
        row = rows.setdefault(sid, {"skuId": sid, "size": ""})
        for bt_s, v in inc.items():
            row["income_bt%s" % bt_s] = v
    out = []
    for sid in sorted(rows):
        row = rows[sid]
        out.append({
            "skuId": sid,
            "size": row.get("size", ""),
            "lowest_ask": _yuan(row.get("bt0")),
            "instant_cash": _yuan(row.get("bt2")),
            "flash_warehouse": _yuan(row.get("bt5")),
            "instant_cash_no": row.get("bt2_no"),
            "income": {BID_LABELS.get(int(k.split("_bt")[1]), k.split("_bt")[1]): _yuan(v)
                       for k, v in row.items() if k.startswith("income_bt") and v is not None},
        })
    return out


def trend_metrics(data):
    """last-sold-list -> 7/30 日均价、30 日最低均价、30 日成交计数。"""
    points = data.get("priceTrendPointList") or []
    now = datetime.now()
    daily = []
    for p in points:
        t = p.get("fullTime") or ""
        avg = p.get("avgPrice")
        try:
            dt = datetime.strptime(str(t)[:10], "%Y-%m-%d")
        except Exception:
            continue
        if avg is None or avg < 0:
            continue
        daily.append((dt, avg))
    def win(days):
        return [v for d, v in daily if (now - d).days <= days]
    w7, w30 = win(7), win(30)
    sales = data.get("list") or []
    recent = []
    for s in sales[:10]:
        recent.append({"price": _yuan(s.get("price")), "time": s.get("createTime"),
                       "size": s.get("skuProp") or s.get("size")})
    return {
        "points": len(daily),
        "avg_price_7d": _yuan(round(sum(w7) / len(w7))) if w7 else None,
        "avg_price_30d": _yuan(round(sum(w30) / len(w30))) if w30 else None,
        "lowest_price_30d": _yuan(min(w30)) if w30 else None,
        "sold_count_30d": len(sales),
        "sold_lower_bound": len(sales) >= 100,
        "recent_sales": recent,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", default=str(DEFAULT_SESSION))
    ap.add_argument("--profile", default=str(DEFAULT_PROFILE))
    ap.add_argument("--proxy", default="", help="socks5h://user:pass@host:port")
    ap.add_argument("--code", help="货号，如 B90902-900")
    ap.add_argument("--spu", type=int, help="已知 spuId（跳过搜索）")
    ap.add_argument("--sku", type=int, default=0)
    ap.add_argument("--gap", type=float, default=15.0, help="接口间隔秒数，默认 15")
    ap.add_argument("--only", default="detail,sale,income,trend,valid",
                    help="只跑哪些：detail,sale,income,trend,valid")
    ap.add_argument("--no-verify", action="store_true", help="搜索时不用详情校验货号")
    ap.add_argument("--out", help="报告 JSON 输出路径")
    a = ap.parse_args()

    session = load_session(a.session, a.profile, proxy=a.proxy or None)
    spu_id = a.spu
    resolved = {}
    if not spu_id:
        if not a.code:
            raise SystemExit("需要 --code 或 --spu")
        resolved = resolve_spu(session, a.code, verify=not a.no_verify)
        print("[resolve]", json.dumps(resolved, ensure_ascii=False))
        if not resolved.get("ok"):
            return 2
        spu_id = int(resolved["spuId"])

    want = tuple(x.strip() for x in a.only.split(",") if x.strip())
    report = collect(session, spu_id, a.sku, want=want, gap=a.gap)
    report["resolved"] = resolved
    text = json.dumps(report, ensure_ascii=False, indent=1)
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
        print("saved", a.out)
    print(text[:4000])
    return 0 if not report.get("blocked") else 3


if __name__ == "__main__":
    sys.exit(main())
