"""全站选品找货引擎（三大块：海外找货 / 国内找货 / 国内还价）。

复用 5.72.0/code/dewu572 接口：
- search              : 全站关键词/品牌搜索
- sku_selector        : 尺码/规格列表
- buy_layer_multi     : 海外/国内渠道价格、剩余库存(限购/仅剩N件)、第1/2/3件价格排位明细、售完涨价
- sale_center_info    : 卖家普通/闪电/立即变现标价
- income_info         : 卖家普通/闪电/立即变现到手价
- last_sold_list      : 近100件销售时长、历史最高/最低/均价、近30天/180天最低价判定
- query_sku_price_list: 国内还价推荐出价 + 「24小时内匹配成功」判定
"""
from __future__ import annotations

import re
import time
from typing import Any

from . import dewu_bridge

OVERSEAS_REGIONS = [
    ("欧洲", ("欧洲", "欧直", "意大利", "法国", "英国", "德国")),
    ("香港", ("香港", "港直")),
    ("韩国", ("韩国", "韩直")),
    ("日本", ("日本", "日直")),
    ("加拿大", ("加拿大",)),
    ("美国", ("美国", "美直")),
    ("保税直发", ("保税",)),
    ("全球购", ("全球购", "海外", "直邮", "跨境")),
]

DOMESTIC_KEYWORDS = ("闪电", "普通", "极速", "现货", "顺丰", "国内", "品牌专供", "95分")

# 近N件成交明细 TTL 缓存：反复点「查看」不必每次都打上游，Windows 上尤其明显。
# key = (spu_id, sku_id, limit, history_day)；sku_id=0 表示 SPU 全规格。
_HISTORY_CACHE_TTL = 300.0
_history_cache: dict[tuple[int, int, int, int], tuple[float, dict[str, Any]]] = {}


# 货号形如 DD1391-100 / AB1234 / CW2288-111 / 112418806-3 / FZ5602：
# 单个词、无中文、字母数字(可带-/_/.)、至少含一个数字、长度≥4。
_ARTICLE_NO_RE = re.compile(r"^(?=.*\d)[A-Za-z0-9][A-Za-z0-9._/-]{3,}$")


def looks_like_article_number(text: str) -> bool:
    """判断用户输入是否是一个货号（单词、无空格/中文、含数字的字母数字串）。"""
    t = str(text or "").strip()
    if not t or any(ord(c) > 127 for c in t):
        return False
    return bool(_ARTICLE_NO_RE.match(t))


def article_number_matches(keyword: str, item: dict[str, Any]) -> bool:
    """搜索结果的主货号/辅助货号是否精确等于用户输入的货号（忽略大小写）。"""
    kw = str(keyword or "").strip().upper()
    if not kw:
        return False
    nums = [str(item.get("articleNumber") or "")]
    extra = item.get("articleNumbers") or []
    if isinstance(extra, list):
        nums.extend(str(x) for x in extra)
    return any(n.strip().upper() == kw for n in nums if n)


def detect_overseas_region(channel_name: str, trade_type: Any = None) -> str:
    """Return overseas region tag if channel is overseas/bonded, else ''."""
    text = str(channel_name or "")
    for region, kws in OVERSEAS_REGIONS:
        if any(k in text for k in kws):
            return region
    if trade_type in (1, 3):
        return "全球购"
    return ""


_SOLD_SIZE_AT_END = re.compile(
    r"((?:(?:US|UK|EU|CM)\s*)?\d{1,3}(?:[./]\d+)?(?:\s+\d/\d)?\s*(?:码|cm|mm)?"
    r"|XXXXL|XXXL|XXL|XL|XS|XXS|XXXS|均一码|均码|FREE|F|L|M|S)\s*$",
    re.IGNORECASE,
)


def parse_sold_size(properties_values: Any) -> str:
    """Extract the size portion from last-sold ``propertiesValues``.

    Dewu's field often contains the whole spec, e.g. ``白棕色 42.5`` or
    ``黑色 XL``.  The detail modal should still show the full spec, but the
    size filter must group all colours of ``42.5`` together.
    """
    text = str(properties_values or "").strip()
    if not text:
        return ""

    labeled = re.search(
        r"(?:尺码|尺寸|规格|size)\s*[:：/]?\s*"
        r"([^,，;；|]+?)(?=\s*(?:颜色|色|款|规格|尺码)\s*[:：]|\s*[,，;；|]|$)",
        text,
        re.IGNORECASE,
    )
    if labeled:
        candidate = labeled.group(1).strip()
        if candidate:
            return candidate

    m = _SOLD_SIZE_AT_END.search(text)
    if m:
        return re.sub(r"\s+", " ", m.group(1).strip())

    parts = [x for x in re.split(r"[\s,，/|;；]+", text) if x]
    return parts[-1].strip() if parts else text


def parse_time_ago_hours(text: str) -> float | None:
    """Parse Dewu relative/absolute time string into hours ago.

    Supports '18小时前' / '254天前' / '30分钟前' and absolute
    '2026-12-03 17:33:53.000' (server local time, Asia/Shanghai).
    """
    from datetime import datetime

    s = str(text or "").strip()
    if not s:
        return None
    if "刚刚" in s or "秒前" in s:
        return 0.05
    # Absolute timestamp fallback (createTime), interpreted as Asia/Shanghai.
    m_abs = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})[ T](\d{1,2}):(\d{2}):(\d{2})", s)
    if m_abs:
        try:
            dt = datetime(*map(int, m_abs.groups()))
            hours = (datetime.now() - dt).total_seconds() / 3600.0
            return max(0.0, round(hours, 2))
        except Exception:
            return None
    m = re.search(r"(\d+(?:\.\d+)?)\s*分钟前", s)
    if m:
        return round(float(m.group(1)) / 60.0, 2)
    m = re.search(r"(\d+(?:\.\d+)?)\s*小时前", s)
    if m:
        return round(float(m.group(1)), 2)
    m = re.search(r"(\d+(?:\.\d+)?)\s*天前", s)
    if m:
        return round(float(m.group(1)) * 24.0, 2)
    m = re.search(r"(\d+(?:\.\d+)?)\s*个月前", s)
    if m:
        return round(float(m.group(1)) * 30.0 * 24.0, 2)
    return None


def summarize_sold_history(sold_data: dict[str, Any] | None) -> dict[str, Any]:
    """Summarize ``last-sold-list`` response into velocity + history metrics.

    Returns:
        sold_count / sold_100_text / sold_100_hours: 最近 N 条成交的速度；
        hist_max / hist_min / hist_avg: 近 180 天日级成交均价的高/低/均值；
        low_30d / low_180d: 近 30/180 天最低日均价。
    """
    data = sold_data if isinstance(sold_data, dict) else {}
    sold_list = [r for r in (data.get("list") or []) if isinstance(r, dict)]
    sold_count = len(sold_list)
    sold_100_text = ""
    sold_100_hours = None
    if sold_list:
        last = sold_list[-1]
        sold_100_text = str(
            last.get("formatTime")
            or last.get("soldTime")
            or last.get("createTime")
            or ""
        )
        sold_100_hours = parse_time_ago_hours(sold_100_text)

    hist_prices: list[float] = []
    for row in sold_list:
        p = dewu_bridge._fen_to_yuan(row.get("price"))
        if p is not None:
            hist_prices.append(p)

    # 官方日级价格趋势（priceTrendPointList 最多 365 天，avgPrice 单位分）。
    pt_list = (
        data.get("priceTrendPointList")
        or data.get("simplifiedPriceTrendPoints")
        or data.get("latestTabPointList")
        or []
    )
    pt_list = [row for row in pt_list if isinstance(row, dict)][-180:]
    trend_7d_prices: list[float] = []
    trend_30d_prices: list[float] = []
    trend_90d_prices: list[float] = []
    trend_180d_prices: list[float] = []
    n_pts = len(pt_list)
    for idx, row in enumerate(pt_list):
        p = dewu_bridge._fen_to_yuan(row.get("avgPrice") or row.get("price"))
        if p is None:
            continue
        trend_180d_prices.append(p)
        if idx >= max(0, n_pts - 90):
            trend_90d_prices.append(p)
        if idx >= max(0, n_pts - 30):
            trend_30d_prices.append(p)
        if idx >= max(0, n_pts - 7):
            trend_7d_prices.append(p)

    # 最近一次成交距今 / 近N天成交件数：以每条记录自己的距今小时数统计，
    # 不依赖列表排序方向（min=最新，max=第100件耗时）。
    row_hours = [parse_time_ago_hours(
        str(r.get("formatTime") or r.get("soldTime") or r.get("createTime") or ""))
        for r in sold_list]
    row_hours = [h for h in row_hours if h is not None]
    latest_sold_hours = min(row_hours) if row_hours else None
    if sold_100_hours is None and row_hours:
        sold_100_hours = max(row_hours)
    sold_7d_count = sum(1 for h in row_hours if h <= 7 * 24)
    sold_30d_count = sum(1 for h in row_hours if h <= 30 * 24)
    # 近100件成交里的最低成交价（用户确认的安全边际基准）。
    sold_min = min(hist_prices) if hist_prices else None

    hist_base = trend_180d_prices or hist_prices
    return {
        "sold_count": sold_count,
        "sold_100_text": sold_100_text,
        "sold_100_hours": sold_100_hours,
        "sold_min": sold_min,
        "latest_sold_hours": latest_sold_hours,
        "sold_7d_count": sold_7d_count,
        "sold_30d_count": sold_30d_count,
        "hist_max": max(hist_base) if hist_base else None,
        "hist_min": min(hist_base) if hist_base else None,
        "hist_avg": round(sum(hist_base) / len(hist_base), 2) if hist_base else None,
        "low_7d": min(trend_7d_prices) if trend_7d_prices else (min(hist_base) if hist_base else None),
        "low_30d": min(trend_30d_prices) if trend_30d_prices else (min(hist_base) if hist_base else None),
        "low_90d": min(trend_90d_prices) if trend_90d_prices else (min(hist_base) if hist_base else None),
        "low_180d": min(trend_180d_prices) if trend_180d_prices else (min(hist_base) if hist_base else None),
    }


def parse_stock_limit(toast: str, num: Any, details_len: int, requested: int) -> int | None:
    """Extract remaining inventory count from buy_layer_multi toast / num / details."""
    t = str(toast or "")
    m = re.search(r"(?:仅剩|只剩|限购|最多购买|仅支持)\s*(\d+)\s*件", t)
    if m:
        return int(m.group(1))
    if isinstance(num, int) and 0 <= num < requested:
        return num
    if details_len > 0 and details_len < requested:
        return details_len
    return None


def _parse_match_hours(text: str) -> int | None:
    """Parse server match-time wording into hours.

    Supported examples:
    - 推荐出价¥3069，24小时内匹配成功
    - 支付保证金后预计24小时匹配成功
    - 预计1天匹配成功 / 预计5天内匹配成功
    """
    s = str(text or "")
    m = re.search(r"(\d+)\s*小时(?:内)?[^，。；;]{0,12}?匹配", s)
    if m:
        return int(m.group(1))
    m = re.search(r"(\d+)\s*天(?:内)?[^，。；;]{0,12}?匹配", s)
    if m:
        return int(m.group(1)) * 24
    return None


def parse_bargain_estimate(sku_price_item: dict[str, Any]) -> dict[str, Any]:
    """Parse 24h match estimate and suggested bargain price from querySkuPriceList."""
    guide = sku_price_item.get("suggestPriceGuideInfoDTO") or {}
    descs = guide.get("specialPriceDescribes") or []
    adopted = next((x for x in descs if isinstance(x, dict) and x.get("guideType") == 2), {})
    text = str(adopted.get("specialPriceDescribe") or "")
    if not text:
        text = next(
            (str(x.get("specialPriceDescribe") or "") for x in descs
             if isinstance(x, dict) and "匹配成功" in str(x.get("specialPriceDescribe") or "")),
            "",
        )
    suggest_yuan = dewu_bridge._fen_to_yuan(guide.get("suggestPrice"))
    if suggest_yuan is None:
        tiers = (sku_price_item.get("suggestPriceInfo") or {}).get("skuSuggestPriceList") or []
        if tiers and isinstance(tiers[0], dict):
            suggest_yuan = dewu_bridge._fen_to_yuan(tiers[0].get("price"))

    # match_hours 仅用于展示/参考：把 "预计24小时/预计1天/预计5天" 等解析成小时。
    match_hours = _parse_match_hours(text)
    # is_24h_match 严格判定：官方文案必须明确写「24小时内匹配成功」。
    # 「预计24小时匹配成功」「预计1天匹配成功」等预估文案一律不算，原样展示。
    is_24h = "24小时内匹配成功" in text

    return {
        "suggest_price": suggest_yuan,
        "max_buyer_price": dewu_bridge._fen_to_yuan(sku_price_item.get("maxBuyerPrice")),
        "min_bid_price": dewu_bridge._fen_to_yuan(sku_price_item.get("minBidPrice")),
        "estimate_text": text,
        "is_24h_match": is_24h,
        "match_hours": match_hours,
    }


def compute_profit_blocks(row: dict[str, Any]) -> dict[str, Any]:
    """三大对比板块（统一以闪电到手价为卖出基准，价差越高越好）：

    1. eu_*        海外购买价 vs 闪电到手价（不限欧洲：按实际最低价渠道的
                   地区展示，如 韩国/日本/美国/保税直发…；字段名保留 eu_*
                   兼容旧数据、筛选与排序）
    2. lightning_* 闪电购买价 vs 闪电到手价
    3. bargain_*   推荐还价 vs 闪电到手价

    spread / profit_pct 取三块中的最大值，兼容既有筛选、排序与旧数据。
    """
    income = row.get("dom_lightning_income")
    out: dict[str, Any] = {}
    # 板块1的地区标签：优先新字段 overseas_region（实际最低价渠道的地区），
    # 其次渠道名推断，旧数据只有 overseas_regions 列表时取第一个，兜底「海外」。
    region = str(row.get("overseas_region") or "").strip()
    if not region:
        region = detect_overseas_region(row.get("overseas_channel") or "")
    if not region:
        regs = row.get("overseas_regions") or []
        if isinstance(regs, list) and regs:
            region = str(regs[0])
    out["overseas_region_label"] = region or ("海外" if row.get("eu_buy_price") else "")
    for key, cost_key in (("eu", "eu_buy_price"),
                          ("lightning", "dom_lightning_buy_price"),
                          ("bargain", "bargain_suggest")):
        cost = row.get(cost_key)
        spread = pct = None
        if cost and income:
            spread = round(income - cost, 2)
            pct = round(spread / cost * 100.0, 2)
        out[f"{key}_spread"] = spread
        out[f"{key}_profit_pct"] = pct
    spreads = [out[k] for k in ("eu_spread", "lightning_spread", "bargain_spread") if out[k] is not None]
    pcts = [out[k] for k in ("eu_profit_pct", "lightning_profit_pct", "bargain_profit_pct") if out[k] is not None]
    out["spread"] = max(spreads) if spreads else None
    out["profit_pct"] = max(pcts) if pcts else None
    return out


def _ref_buy_price(row: dict[str, Any]) -> float | None:
    """Current buy-side reference price used for 30d/180d low-price signals."""
    mode = row.get("mode")
    if mode == "overseas":
        return row.get("overseas_price") or row.get("dom_buy_1st")
    if mode == "bargain":
        return row.get("bargain_suggest") or row.get("dom_buy_1st")
    return row.get("dom_normal_price") or row.get("dom_buy_1st")


def apply_history_to_row(row: dict[str, Any], hist: dict[str, Any]) -> None:
    """Merge sold/history metrics into an existing sourcing row and refresh low-price tags."""
    for key in ("sold_count", "sold_100_text", "sold_100_hours",
                "sold_min", "latest_sold_hours", "sold_7d_count", "sold_30d_count",
                "hist_max", "hist_min", "hist_avg", "low_7d", "low_30d", "low_90d", "low_180d"):
        row[key] = hist.get(key)

    ref_buy = _ref_buy_price(row)
    # 安全边际 = 近100件成交最低价 − 当前扫货价（用户确认口径，不用日均价）。
    sold_min = hist.get("sold_min")
    row["safety_margin"] = (round(sold_min - ref_buy, 2)
                            if sold_min is not None and ref_buy is not None else None)
    low_7d = hist.get("low_7d")
    low_30d = hist.get("low_30d")
    low_90d = hist.get("low_90d")
    low_180d = hist.get("low_180d")
    row["is_7d_low"] = bool(ref_buy is not None and low_7d is not None and ref_buy <= low_7d * 1.01)
    row["is_30d_low"] = bool(ref_buy is not None and low_30d is not None and ref_buy <= low_30d * 1.01)
    row["is_90d_low"] = bool(ref_buy is not None and low_90d is not None and ref_buy <= low_90d * 1.01)
    row["is_180d_low"] = bool(ref_buy is not None and low_180d is not None and ref_buy <= low_180d * 1.01)

    low_tags = ("近7天最低", "近30天最低", "近90天最低", "近180天最低")
    tags = [t for t in (row.get("signals") or []) if t not in low_tags]
    if row["is_180d_low"]:
        tags.insert(0, "近180天最低")
    elif row["is_90d_low"]:
        tags.insert(0, "近90天最低")
    elif row["is_30d_low"]:
        tags.insert(0, "近30天最低")
    elif row["is_7d_low"]:
        tags.insert(0, "近7天最低")
    row["signals"] = tags


def _normalize_spec(spec: Any) -> str:
    return re.sub(r"\s+", " ", str(spec or "").strip())


def _build_sold_history_detail(spu_id: int, data: dict[str, Any] | None) -> dict[str, Any]:
    """Convert raw ``last_sold_list`` payload into modal-ready detail dict."""
    raw_data = data if isinstance(data, dict) else {}
    summary = summarize_sold_history(raw_data)

    raw_rows: list[dict[str, Any]] = []
    label_skus: dict[str, set[str]] = {}
    for idx, row in enumerate(raw_data.get("list") or [], 1):
        if not isinstance(row, dict):
            continue
        time_text = str(row.get("formatTime") or "")
        create_time = str(row.get("createTime") or "")
        spec = _normalize_spec(row.get("propertiesValues"))
        sku_id = row.get("skuId")
        sku_str = str(sku_id).strip() if sku_id not in (None, "", 0, "0") else ""
        base_label = spec or (f"SKU {sku_str}" if sku_str else "未知规格")
        if sku_str:
            label_skus.setdefault(base_label, set()).add(sku_str)
        raw_rows.append({
            "idx": idx,
            "price": dewu_bridge._fen_to_yuan(row.get("price")),
            "size": parse_sold_size(spec) or spec,
            "spec": spec,
            "base_label": base_label,
            "sku_str": sku_str,
            "time_text": time_text,
            "create_time": create_time,
            "hours": parse_time_ago_hours(time_text) or parse_time_ago_hours(create_time),
            "order_type": str(row.get("orderSubTypeName") or ""),
            "user": str(row.get("userName") or ""),
            "avatar": str(row.get("avatar") or ""),
            "sku_id": sku_id,
        })

    records: list[dict[str, Any]] = []
    for item in raw_rows:
        base_label = item.pop("base_label")
        sku_str = item.pop("sku_str")
        # 蓝色 XL 与 黑色 XL 保持独立；若同文案对应多个不同 skuId，则附带 SKU 后缀区分。
        if sku_str and len(label_skus.get(base_label, ())) > 1:
            spec_label = f"{base_label} (SKU {sku_str})"
            spec_key = f"sku:{sku_str}"
        else:
            spec_label = base_label
            spec_key = f"spec:{base_label}"
        item["spec_label"] = spec_label
        item["spec_key"] = spec_key
        records.append(item)

    trend: list[dict[str, Any]] = []
    pts = (
        raw_data.get("priceTrendPointList")
        or raw_data.get("simplifiedPriceTrendPoints")
        or raw_data.get("latestTabPointList")
        or []
    )
    for row in pts:
        if not isinstance(row, dict):
            continue
        p = dewu_bridge._fen_to_yuan(row.get("avgPrice") or row.get("price"))
        if p is None:
            continue
        trend.append({"time": row.get("time"), "full_time": row.get("fullTime"), "price": p})

    return {"spu_id": spu_id, **summary, "records": records, "trend": trend[-180:]}


def fetch_sold_history_detail(spu_id: int, limit: int = 100, history_day: int = 180,
                              sku_id: int = 0) -> dict[str, Any]:
    """Fetch the raw 近N件成交明细 + 价格趋势（for the detail modal）。

    ``sku_id``>0 时按该规格（SKU）查近 N 件成交——弹窗展示的是选中行
    这一规格自己的销量/历史价，而不是 SPU 全规格混在一起的数据。
    """
    from dewu572 import api

    spu_id, sku_id = int(spu_id), int(sku_id or 0)
    key = (spu_id, sku_id, int(limit), int(history_day))
    now = time.time()
    cached = _history_cache.get(key)
    if cached and now - cached[0] < _HISTORY_CACHE_TTL:
        return dict(cached[1])

    sess = dewu_bridge.get_session()
    resp = dewu_bridge._unwrap(api.last_sold_list(sess, spu_id, limit=limit, history_day=history_day,
                                                  sku_id=sku_id))
    scope = f"SPU {spu_id}" + (f" SKU {sku_id}" if sku_id else "")
    dewu_bridge._raise_if_blocked(resp, f"近{limit}件成交明细({scope})")
    result = _build_sold_history_detail(spu_id, resp.get("data") or {})
    result["sku_id"] = sku_id
    _history_cache[key] = (time.time(), result)
    return dict(result)


def fetch_bargain_records(spu_id: int, sku_id: int) -> dict[str, Any]:
    """还价成交记录 + 当前还价队列（querySkuRecord，PRD 模块C）。

    deals: 每条含价格(元)、成交距今文案/小时数、匹配耗时文案；
    queue: 当前排队还价（价格、件数）。
    """
    from dewu572 import api

    sess = dewu_bridge.get_session()
    resp = dewu_bridge._unwrap(api.query_sku_record(sess, int(sku_id), spu_id=int(spu_id)))
    dewu_bridge._raise_if_blocked(resp, "还价成交记录")
    data = (resp.get("data") or {}) if isinstance(resp, dict) else {}

    deals: list[dict[str, Any]] = []
    for it in (data.get("dealBuyRangeList") or []):
        if not isinstance(it, dict):
            continue
        desc = str(it.get("dealBuyTimeDesc") or "")
        deals.append({
            "price": dewu_bridge._fen_to_yuan(it.get("wantBuyPrice")),
            "deal_time_desc": desc,
            "deal_hours_ago": parse_time_ago_hours(desc),
            "create_time": it.get("createTime") or "",
            "order_create_time": it.get("orderCreateTime") or "",
            "match_cost_label": str(it.get("matchCostTimeLabel") or ""),
        })

    queue: list[dict[str, Any]] = []
    for it in (data.get("wantBuyRangeList") or []):
        if not isinstance(it, dict):
            continue
        queue.append({
            "price": dewu_bridge._fen_to_yuan(it.get("wantBuyPrice")),
            "num": it.get("wantBuyNum"),
            "label": str(it.get("label") or ""),
        })

    return {
        "spu_id": int(spu_id),
        "sku_id": int(sku_id),
        "tips": str(data.get("wantBuyRangeTipsText") or ""),
        "deals": deals,
        "queue": queue,
    }


def apply_bargain_to_row(row: dict[str, Any], info: dict[str, Any]) -> None:
    """Merge bargain suggestion/match info into an existing row and refresh tags."""
    row["bargain_suggest"] = info.get("suggest_price")
    row["bargain_estimate"] = info.get("estimate_text")
    for key in ("is_24h_match", "match_hours", "max_buyer_price", "min_bid_price"):
        row[key] = info.get(key)
    tags = [t for t in (row.get("signals") or []) if t != "24h内匹配成功"]
    if info.get("is_24h_match"):
        tags.append("24h内匹配成功")
    row["signals"] = tags


def refresh_history_for_rows(rows: list[dict[str, Any]], gap_seconds: float = 1.0) -> dict[str, Any]:
    """Backfill sold/history metrics + bargain info for existing rows."""
    from dewu572 import api

    sess = dewu_bridge.get_session()
    # 近100件按「选中行规格(SKU)」查询；同 (spu,sku) 只打一次上游。
    cache: dict[tuple[int, int], dict[str, Any]] = {}
    spus_seen: set[int] = set()
    for row in rows:
        spu_id = int(row.get("spu_id") or 0)
        sid = int(row.get("sku_id") or 0)
        if not spu_id:
            continue
        spus_seen.add(spu_id)
        key = (spu_id, sid)
        if key not in cache:
            resp = dewu_bridge._unwrap(api.last_sold_list(sess, spu_id, limit=100, history_day=180,
                                                          sku_id=sid))
            scope = f"SPU {spu_id}" + (f" SKU {sid}" if sid else "")
            dewu_bridge._raise_if_blocked(resp, f"近100件成交({scope})")
            sold_data = resp.get("data") or {}
            cache[key] = summarize_sold_history(sold_data)
            # 顺手写入弹窗明细缓存：点「查看」0 请求秒开。
            detail = _build_sold_history_detail(spu_id, sold_data)
            detail["sku_id"] = sid
            _history_cache[(spu_id, sid, 100, 180)] = (time.time(), detail)
        apply_history_to_row(row, cache[key])
        # 旧数据补齐三大价差板块（老行没有 eu_buy_price 时按海外最低价回退）。
        if "eu_buy_price" not in row:
            row["eu_buy_price"] = row.get("overseas_price")
        if "dom_lightning_buy_price" not in row:
            row["dom_lightning_buy_price"] = row.get("dom_lightning_price")
        row.update(compute_profit_blocks(row))

    # Bargain backfill (one request per unique SKU missing it).
    bargain_cache: dict[tuple[int, int], dict[str, Any] | None] = {}
    for row in rows:
        spu_id = int(row.get("spu_id") or 0)
        sid = int(row.get("sku_id") or 0)
        # bargain_suggest 已有但缺匹配时长（老版本只存了价格）也要补拉，
        # 否则「24小时内匹配成功」筛选会漏掉这些行。
        has_bargain = row.get("bargain_suggest") is not None
        has_match_info = row.get("match_hours") is not None or row.get("is_24h_match")
        if not spu_id or not sid or (has_bargain and has_match_info):
            continue
        key = (spu_id, sid)
        if key not in bargain_cache:
            try:
                q_resp = dewu_bridge._unwrap(api.query_sku_price_list(sess, spu_id, sid))
                dewu_bridge._raise_if_blocked(q_resp, f"推荐还价(SPU {spu_id})")
                q_list = ((q_resp.get("data") or {}).get("skuPriceList") or [])
                hit = next((x for x in q_list if isinstance(x, dict) and int(x.get("skuId") or 0) == sid),
                           q_list[0] if q_list else None)
                bargain_cache[key] = parse_bargain_estimate(hit) if isinstance(hit, dict) else None
            except RuntimeError:
                raise
            except Exception:
                bargain_cache[key] = None
        if bargain_cache[key]:
            apply_bargain_to_row(row, bargain_cache[key])

    # Article numbers backfill (one detail_v5 per unique SPU).
    art_cache: dict[int, dict[str, Any] | None] = {}
    for row in rows:
        spu_id = int(row.get("spu_id") or 0)
        if not spu_id or "article_numbers" in row:
            continue
        if spu_id not in art_cache:
            try:
                det = dewu_bridge._unwrap(api.detail_v5(sess, spu_id))
                dewu_bridge._raise_if_blocked(det, f"商品详情(SPU {spu_id})")
                dd = (det.get("data") or {}).get("detail") or {}
                art_cache[spu_id] = {
                    "article_number": str(dd.get("articleNumber") or ""),
                    "article_numbers": [str(x) for x in (dd.get("articleNumbers") or []) if x],
                }
            except RuntimeError:
                raise
            except Exception:
                art_cache[spu_id] = None
        info = art_cache[spu_id]
        if info:
            if info["article_number"]:
                row["article_number"] = info["article_number"]
            row["article_numbers"] = info["article_numbers"]
    return {"updated": len(rows), "spus": len(spus_seen), "skus": len(cache),
            "bargain_skus": sum(1 for v in bargain_cache.values() if v)}


def _extract_tier_prices(channel: dict[str, Any], md_channels: list[dict[str, Any]]) -> list[float]:
    """Extract ranked unit prices (1st, 2nd, 3rd...) for a channel."""
    prices: list[float] = []
    details = channel.get("details") or []
    for d in details:
        if isinstance(d, dict):
            p = dewu_bridge._fen_to_yuan(d.get("price") or d.get("unitPrice"))
            if p is not None:
                prices.append(p)
    if not prices:
        cname = str(channel.get("tradeDesc") or "")
        for ci in md_channels:
            if not isinstance(ci, dict):
                continue
            if cname and str(ci.get("tradeDesc") or "") == cname:
                for pd in (ci.get("priceDetails") or []):
                    if isinstance(pd, dict) and str(pd.get("text") or "").startswith("第"):
                        p = dewu_bridge._fen_to_yuan(pd.get("price"))
                        if p is not None:
                            prices.append(p)
                break
    if not prices:
        p = dewu_bridge._fen_to_yuan(channel.get("price"))
        if p is not None:
            prices.append(p)
    return sorted(prices)


_CAR_BREAK_STOCK_MAX = 1
_CAR_BREAK_SOLD_HOURS_MAX = 720.0
_CAR_LIGHTNING_GAP_PCT_MIN = 20.0
_CAR_LIGHTNING_DEAL_DAYS = 7
_CAR_SIZE_DIP_PCT_MIN = 20.0
_CAR_SIZE_DIP_STOCK_MAX = 4


_SIZE_ORDER = {"XXXS": 0, "XXS": 1, "XS": 2, "S": 3, "M": 4, "L": 5,
               "XL": 6, "XXL": 7, "XXXL": 8, "XXXXL": 9}


def size_sort_key(size_text: str) -> tuple[int, float, str]:
    """Sort sizes numerically (36/36.5/42 1/3) or by letter order (S/M/L/XL)."""
    t = str(size_text or "").strip().upper()
    # '42 1/3' 形式：主数字 + 分数部分
    fm = re.search(r"(\d+)\s+(\d+)/(\d+)", t)
    if fm:
        num = float(fm.group(1)) + float(fm.group(2)) / max(1.0, float(fm.group(3)))
        return (0, num, t)
    m = re.search(r"(\d+(?:\.\d+)?)", t)
    if m:
        return (0, float(m.group(1)), t)
    letter = re.search(r"X{0,4}[SML]\b|XXXXL|XXXL|XXL|XL|XS|XXS|XXXS", t)
    if letter and letter.group(0) in _SIZE_ORDER:
        return (1, float(_SIZE_ORDER[letter.group(0)]), t)
    return (2, 0.0, t)


def split_color_size(size_label: str) -> tuple[str, str]:
    """Split '蓝色 / XL' or '白棕色 42.5' into (color, size) for matrix grouping."""
    text = str(size_label or "").strip()
    size = parse_sold_size(text)
    color = text
    if size and text.endswith(size):
        color = text[: len(text) - len(size)].strip(" /|-·")
    # 纯尺码（无颜色前缀）时颜色置空：同 SPU 各码共享一个空颜色组，
    # 相邻码对比与规格矩阵才能正确分组。
    return (color, size or text)


def analyze_spu_sourcing(
    spu_id: int,
    search_item: dict[str, Any],
    *,
    mode: str = "overseas",
    max_skus: int = 5,
    gap_seconds: float = 1.0,
) -> list[dict[str, Any]]:
    """Analyze a single SPU across its top SKUs for Overseas / Domestic / Bargain sourcing."""
    from dewu572 import api

    sess = dewu_bridge.get_session()
    title = str(search_item.get("title") or search_item.get("spuTitle") or "")
    image_url = str(search_item.get("logoUrl") or "")
    article_number = str(search_item.get("articleNumber") or "")

    # 1) Seller channels & income (普通发货 / 闪电发货 / 立即变现)
    seller_ch = dewu_bridge._extract_channels(sess, spu_id, gap_seconds)
    article_number = article_number or seller_ch.get("article_number") or ""
    sku_table_map = {int(s["sku_id"]): s for s in (seller_ch.get("sku_table") or [])}

    # 1.5) 商品详情：主货号 articleNumber + 辅助货号 articleNumbers
    article_numbers: list[str] = []
    try:
        det = dewu_bridge._unwrap(api.detail_v5(sess, spu_id))
        dewu_bridge._raise_if_blocked(det, "商品详情")
        dd = (det.get("data") or {}).get("detail") or {}
        article_number = str(dd.get("articleNumber") or article_number)
        article_numbers = [str(x) for x in (dd.get("articleNumbers") or []) if x]
    except RuntimeError:
        raise
    except Exception:
        pass

    # 2) Buyer SKU list
    skus: list[dict[str, Any]] = []
    seen_sids: set[int] = set()
    try:
        sel = dewu_bridge._unwrap(api.sku_selector(sess, spu_id, scene="BUY"))
        dewu_bridge._raise_if_blocked(sel, "尺码列表")
        if str(sel.get("code")) == "200":
            for s in ((sel.get("data") or {}).get("skuList") or []):
                if not isinstance(s, dict) or not s.get("skuId"):
                    continue
                sid = int(s["skuId"])
                if sid in seen_sids:
                    continue
                seen_sids.add(sid)
                pv_parts = [
                    str(s.get(k) or "").strip()
                    for k in ("pvFirstStart", "pvSecondStart", "pvThirdStart", "skuProp", "size")
                    if str(s.get(k) or "").strip()
                ]
                size_label = " / ".join(dict.fromkeys(pv_parts)) or str(sid)
                color, size_only = split_color_size(size_label)
                skus.append({"sku_id": sid, "size": size_label,
                             "color": color, "size_only": size_only})
    except RuntimeError:
        raise
    except Exception:
        pass

    if not skus:
        for sid, row in sku_table_map.items():
            size_label = row.get("size") or str(sid)
            color, size_only = split_color_size(size_label)
            skus.append({"sku_id": sid, "size": size_label,
                         "color": color, "size_only": size_only})

    # 规格矩阵（颜色×码数，每格价格）：来自卖家标价表，覆盖全部 SKU（不受 max_skus 限制）。
    spec_matrix: dict[str, list[dict[str, Any]]] = {}
    for srow0 in (seller_ch.get("sku_table") or []):
        label = str(srow0.get("size") or srow0.get("sku_id"))
        color0, size0 = split_color_size(label)
        spec_matrix.setdefault(color0, []).append({
            "sku_id": srow0.get("sku_id"), "size": size0,
            "normal_price": srow0.get("normal_price"),
            "lightning_price": srow0.get("lightning_price"),
        })
    for rows0 in spec_matrix.values():
        rows0.sort(key=lambda x: size_sort_key(x["size"]))

    # 3) Sales velocity per SKU：每个规格查自己的近100件成交（弹窗与行内统计同源）。
    #    结果写入 _history_cache，点「查看」弹窗时 0 请求秒开。
    hist_by_sku: dict[int, dict[str, Any]] = {}

    def _sku_history(sid: int) -> dict[str, Any]:
        if sid in hist_by_sku:
            return hist_by_sku[sid]
        sold_resp = dewu_bridge._unwrap(api.last_sold_list(sess, spu_id, limit=100, history_day=180,
                                                           sku_id=sid))
        scope = f"SPU {spu_id}" + (f" SKU {sid}" if sid else "")
        dewu_bridge._raise_if_blocked(sold_resp, f"近100件成交({scope})")
        sold_data = (sold_resp.get("data") or {}) if isinstance(sold_resp, dict) else {}
        h = summarize_sold_history(sold_data)
        h["_raw_list"] = [r for r in (sold_data.get("list") or []) if isinstance(r, dict)]
        detail = _build_sold_history_detail(spu_id, sold_data)
        detail["sku_id"] = sid
        _history_cache[(int(spu_id), int(sid), 100, 180)] = (time.time(), detail)
        hist_by_sku[sid] = h
        return h

    # Compute peer size median price for size-dip detection (第二大块情况3)
    all_normal_prices = [r["normal_price"] for r in sku_table_map.values() if r.get("normal_price")]
    peer_median = sorted(all_normal_prices)[len(all_normal_prices) // 2] if len(all_normal_prices) >= 3 else None

    results: list[dict[str, Any]] = []
    # querySkuPriceList 经常一次返回同 SPU 下多个 SKU，按 skuId 缓存可避免重复请求。
    bargain_by_sku: dict[int, dict[str, Any]] = {}
    for sku in skus[:max_skus]:
        sid = sku["sku_id"]
        size = sku["size"]
        hist = _sku_history(sid)
        sold_count = hist["sold_count"]
        sold_100_hours = hist["sold_100_hours"]
        sold_100_text = hist["sold_100_text"]
        hist_max = hist["hist_max"]
        hist_min = hist["hist_min"]
        hist_avg = hist["hist_avg"]
        low_7d = hist["low_7d"]
        low_30d = hist["low_30d"]
        low_90d = hist["low_90d"]
        low_180d = hist["low_180d"]
        srow = sku_table_map.get(sid, {})
        dom_normal_price = srow.get("normal_price")
        dom_normal_income = srow.get("normal_income")
        dom_lightning_price = srow.get("lightning_price")
        dom_lightning_income = srow.get("lightning_income")
        dom_instant_income = srow.get("instant_income")

        # 4) buy_layer_multi(num=10)：海外/国内买家价、库存、第1~10件逐件价格排位（PRD 封顶10件）
        requested_qty = 10
        multi_resp = dewu_bridge._unwrap(api.buy_layer_multi(sess, sid, spu_id, num=requested_qty))
        dewu_bridge._raise_if_blocked(multi_resp, "购买渠道")
        mdata = (multi_resp.get("data") or {}) if isinstance(multi_resp, dict) else {}
        toast = str(mdata.get("toast") or "")
        md_channels = (mdata.get("multiDetail") or {}).get("channelInfos") or []

        overseas_regions: list[str] = []
        overseas_ranks: list[float] = []
        overseas_stock: int | None = None
        overseas_channel_name = ""
        overseas_region_tag = ""

        domestic_ranks: list[float] = []
        domestic_stock: int | None = None
        lightning_buy_ranks: list[float] = []
        lightning_stock: int | None = None
        normal_buy_ranks: list[float] = []
        normal_stock: int | None = None

        for ch in (mdata.get("tradeChannelInfoList") or []):
            if not isinstance(ch, dict):
                continue
            details = ch.get("details") or []
            cname = str(
                ch.get("tradeDesc")
                or (details[0].get("channelName") if details and isinstance(details[0], dict) else "")
                or ""
            )
            tt = ch.get("tradeType")
            region = detect_overseas_region(cname, tt)
            tiers = _extract_tier_prices(ch, md_channels)
            ch_stock = parse_stock_limit(toast, mdata.get("num"), len(details), requested_qty)

            if region:
                if region not in overseas_regions:
                    overseas_regions.append(region)
                if tiers and (not overseas_ranks or tiers[0] < overseas_ranks[0]):
                    overseas_ranks = tiers
                    overseas_channel_name = cname or region
                    overseas_region_tag = region
                    overseas_stock = ch_stock
            else:
                if tiers and (not domestic_ranks or tiers[0] < domestic_ranks[0]):
                    domestic_ranks = tiers
                    domestic_stock = ch_stock
                # 闪电直发 / 普通发货购买渠道分开统计（价格排位 + 剩余库存，PRD 分渠道筛选）。
                if tt == 2 or "闪电" in cname:
                    if tiers and (not lightning_buy_ranks or tiers[0] < lightning_buy_ranks[0]):
                        lightning_buy_ranks = tiers
                        lightning_stock = ch_stock
                elif tt == 0 or "普通" in cname:
                    if tiers and (not normal_buy_ranks or tiers[0] < normal_buy_ranks[0]):
                        normal_buy_ranks = tiers
                        normal_stock = ch_stock

        overseas_price = overseas_ranks[0] if overseas_ranks else None
        overseas_2nd = overseas_ranks[1] if len(overseas_ranks) >= 2 else None
        overseas_3rd = overseas_ranks[2] if len(overseas_ranks) >= 3 else None
        # 板块1 = 全部海外/保税渠道中的最低购买价（不限欧洲），
        # 展示时带上实际地区（韩国/日本/美国/欧洲…）。字段名保留 eu_* 兼容旧数据。
        eu_buy_price = overseas_price
        # 板块2 闪电直发买家购买价（缺渠道数据时回退卖家闪电标价）。
        dom_lightning_buy_price = lightning_buy_ranks[0] if lightning_buy_ranks else dom_lightning_price

        dom_buy_1st = domestic_ranks[0] if domestic_ranks else (dom_lightning_price or dom_normal_price)
        dom_buy_2nd = domestic_ranks[1] if len(domestic_ranks) >= 2 else None
        dom_buy_3rd = domestic_ranks[2] if len(domestic_ranks) >= 3 else None

        # Price jump after selling out 1st item ("卖完还要涨X元")。
        # 按地区/渠道算：最低价海外渠道内部第1→第2件的涨幅（同渠道才可比），
        # 没有海外渠道时回退国内渠道第1→第2件。
        next_price_jump = None
        if overseas_price is not None and overseas_2nd is not None:
            next_price_jump = round(overseas_2nd - overseas_price, 2)
        elif dom_buy_1st is not None and dom_buy_2nd is not None:
            next_price_jump = round(dom_buy_2nd - dom_buy_1st, 2)

        # 5) Bargain querySkuPriceList — 推荐还价 + 预计匹配耗时（所有模式都获取，同 SPU 缓存复用）
        bargain_info = {"suggest_price": None, "max_buyer_price": None, "min_bid_price": None,
                        "estimate_text": "", "is_24h_match": False, "match_hours": None}
        if sid in bargain_by_sku:
            bargain_info = dict(bargain_by_sku[sid])
        else:
            try:
                q_resp = dewu_bridge._unwrap(api.query_sku_price_list(sess, spu_id, sid))
                q_list = ((q_resp.get("data") or {}).get("skuPriceList") or [])
                for item in q_list:
                    if isinstance(item, dict) and item.get("skuId"):
                        try:
                            bargain_by_sku[int(item["skuId"])] = parse_bargain_estimate(item)
                        except (TypeError, ValueError):
                            pass
                if sid in bargain_by_sku:
                    bargain_info = dict(bargain_by_sku[sid])
                elif q_list and isinstance(q_list[0], dict):
                    bargain_info = parse_bargain_estimate(q_list[0])
            except Exception:
                pass

        # 6) 三大价差板块（欧洲/闪电/还价 vs 闪电到手价）+ opportunity tags
        profit_blocks = compute_profit_blocks({
            "dom_lightning_income": dom_lightning_income,
            "eu_buy_price": eu_buy_price,
            "overseas_region": overseas_region_tag,
            "overseas_channel": overseas_channel_name,
            "dom_lightning_buy_price": dom_lightning_buy_price,
            "bargain_suggest": bargain_info["suggest_price"],
        })
        spread = profit_blocks["spread"]
        profit_pct = profit_blocks["profit_pct"]
        # 低价信号的参考买入价仍随模式切换。
        if mode == "overseas":
            buy_cost = overseas_price
        elif mode == "bargain":
            buy_cost = bargain_info["suggest_price"]
        else:
            buy_cost = dom_normal_price or dom_buy_1st

        # 闪普价差：优先买家购买价（PRD 口径=购买单页面闪电/普通购买价），
        # 缺买家渠道数据时回退卖家标价。
        ln_buy = lightning_buy_ranks[0] if lightning_buy_ranks else dom_lightning_price
        nm_buy = normal_buy_ranks[0] if normal_buy_ranks else dom_normal_price
        lightning_normal_gap = None
        lightning_normal_gap_pct = None
        if ln_buy and nm_buy:
            lightning_normal_gap = round(ln_buy - nm_buy, 2)
            base = min(ln_buy, nm_buy)
            if base > 0:
                lightning_normal_gap_pct = round(abs(lightning_normal_gap) / base * 100.0, 2)

        # 码数断层：同色系相邻码（按尺码排序取左右邻居）均价对比，PRD 车3口径；
        # 无颜色分组数据时回退全码中位数近似。
        size_dip_gap = None
        size_dip_pct = None
        neighbor_avg = None
        color_key = sku.get("color") or ""
        size_key = sku.get("size_only") or size
        peers = [r for r in sku_table_map.values()
                 if r.get("normal_price") and int(r.get("sku_id") or 0) != sid
                 and split_color_size(str(r.get("size") or ""))[0] == color_key]
        peers.sort(key=lambda r: size_sort_key(split_color_size(str(r.get("size") or ""))[1]))
        my_key = size_sort_key(size_key)
        left = [r for r in peers if size_sort_key(split_color_size(str(r.get("size") or ""))[1]) < my_key]
        right = [r for r in peers if size_sort_key(split_color_size(str(r.get("size") or ""))[1]) > my_key]
        neighbors = ([left[-1]] if left else []) + ([right[0]] if right else [])
        if neighbors and dom_normal_price:
            neighbor_avg = round(sum(r["normal_price"] for r in neighbors) / len(neighbors), 2)
            if dom_normal_price < neighbor_avg:
                size_dip_gap = round(neighbor_avg - dom_normal_price, 2)
                size_dip_pct = round(size_dip_gap / neighbor_avg * 100.0, 2)
        elif peer_median and dom_normal_price and dom_normal_price < peer_median:
            size_dip_gap = round(peer_median - dom_normal_price, 2)
            size_dip_pct = round(size_dip_gap / peer_median * 100.0, 2)

        # 安全边际 = 近100件成交最低价 − 当前扫货价（用户确认口径）。
        # 参考买入价与 _ref_buy_price/apply_history_to_row 同口径：
        # overseas→海外价、bargain→推荐还价、domestic→卖家普通标价，缺失回退买家第1名。
        sold_min = hist.get("sold_min")
        ref_cost = buy_cost if mode != "domestic" else (dom_normal_price or dom_buy_1st)
        ref_cost = ref_cost or dom_buy_1st
        safety_margin = (round(sold_min - ref_cost, 2)
                         if sold_min is not None and ref_cost is not None else None)

        # ---- 三种车型判定 ----
        car_types: list[str] = []
        # 车1 断层车：国内(普通/闪电任一)库存≤N 且 近100件耗时≤X小时
        stock_candidates = [x for x in (normal_stock, lightning_stock, domestic_stock) if x is not None]
        min_dom_stock = min(stock_candidates) if stock_candidates else None
        if (min_dom_stock is not None and min_dom_stock <= _CAR_BREAK_STOCK_MAX
                and sold_100_hours is not None and sold_100_hours <= _CAR_BREAK_SOLD_HOURS_MAX):
            car_types.append("断层车")
        # 车2 闪电普通价差车：价差≥X% 且 高价侧近N天内有成交
        if (lightning_normal_gap_pct is not None
                and lightning_normal_gap_pct >= _CAR_LIGHTNING_GAP_PCT_MIN):
            higher_is_lightning = (ln_buy or 0) >= (nm_buy or 0)
            deal_rows = [r for r in (hist_by_sku.get(sid, {}).get("_raw_list") or [])]
            # 高价侧成交判定：按订单类型文案区分闪电/普通；无类型信息时用任一近期成交兜底。
            limit_h = _CAR_LIGHTNING_DEAL_DAYS * 24
            side_kw = "闪电" if higher_is_lightning else "普通"
            side_hit = False
            any_hit = False
            typed = False
            for dr in deal_rows:
                hrs = parse_time_ago_hours(str(dr.get("formatTime") or dr.get("createTime") or ""))
                if hrs is None or hrs > limit_h:
                    continue
                any_hit = True
                ot = str(dr.get("orderSubTypeName") or "")
                if ot:
                    typed = True
                    if side_kw in ot:
                        side_hit = True
            if side_hit or (any_hit and not typed):
                car_types.append("闪普价差车")
        # 车3 码数断层车：目标码≤两侧相邻码均价×(1−X%) 且 库存≤N
        if (size_dip_pct is not None and size_dip_pct >= _CAR_SIZE_DIP_PCT_MIN
                and min_dom_stock is not None and min_dom_stock <= _CAR_SIZE_DIP_STOCK_MAX):
            car_types.append("码数断层车")

        # Low-price signals (近7/30/90/180天最低)
        ref_buy = buy_cost or dom_buy_1st
        is_7d_low = bool(ref_buy is not None and low_7d is not None and ref_buy <= low_7d * 1.01)
        is_30d_low = bool(ref_buy is not None and low_30d is not None and ref_buy <= low_30d * 1.01)
        is_90d_low = bool(ref_buy is not None and low_90d is not None and ref_buy <= low_90d * 1.01)
        is_180d_low = bool(ref_buy is not None and low_180d is not None and ref_buy <= low_180d * 1.01)

        signals: list[str] = []
        signals.extend(car_types)
        if is_180d_low:
            signals.append("近180天最低")
        elif is_90d_low:
            signals.append("近90天最低")
        elif is_30d_low:
            signals.append("近30天最低")
        elif is_7d_low:
            signals.append("近7天最低")
        if bargain_info["is_24h_match"]:
            signals.append("24h内匹配成功")
        if domestic_stock is not None and domestic_stock <= 1:
            signals.append("国内库存断层(≤1件)")
        elif domestic_stock is not None and domestic_stock <= 3:
            signals.append(f"国内少库存({domestic_stock}件)")
        if overseas_stock is not None and overseas_stock <= 3:
            signals.append(f"海外少库存({overseas_stock}件)")
        if lightning_normal_gap and lightning_normal_gap >= 100:
            signals.append(f"闪普价差¥{lightning_normal_gap:.0f}")
        if next_price_jump and next_price_jump >= 50:
            signals.append(f"售完涨¥{next_price_jump:.0f}")

        results.append({
            "spu_id": spu_id,
            "sku_id": sid,
            "size": size,
            "title": title,
            "article_number": article_number,
            "article_numbers": article_numbers,
            "image_url": image_url,
            "mode": mode,
            "overseas_regions": overseas_regions,
            "overseas_region": overseas_region_tag,
            "overseas_channel": overseas_channel_name,
            "overseas_price": overseas_price,
            "overseas_2nd": overseas_2nd,
            "overseas_3rd": overseas_3rd,
            "overseas_stock": overseas_stock,
            "dom_normal_price": dom_normal_price,
            "dom_normal_income": dom_normal_income,
            "dom_lightning_price": dom_lightning_price,
            "dom_lightning_income": dom_lightning_income,
            "dom_instant_income": dom_instant_income,
            "dom_buy_1st": dom_buy_1st,
            "dom_buy_2nd": dom_buy_2nd,
            "dom_buy_3rd": dom_buy_3rd,
            "domestic_stock": domestic_stock,
            "next_price_jump": next_price_jump,
            "eu_buy_price": eu_buy_price,
            "overseas_region_label": profit_blocks["overseas_region_label"],
            "dom_lightning_buy_price": dom_lightning_buy_price,
            "spread": spread,
            "profit_pct": profit_pct,
            "eu_spread": profit_blocks["eu_spread"],
            "eu_profit_pct": profit_blocks["eu_profit_pct"],
            "lightning_spread": profit_blocks["lightning_spread"],
            "lightning_profit_pct": profit_blocks["lightning_profit_pct"],
            "bargain_spread": profit_blocks["bargain_spread"],
            "bargain_profit_pct": profit_blocks["bargain_profit_pct"],
            "lightning_normal_gap": lightning_normal_gap,
            "lightning_normal_gap_pct": lightning_normal_gap_pct,
            "size_dip_gap": size_dip_gap,
            "size_dip_pct": size_dip_pct,
            "neighbor_avg": neighbor_avg,
            "safety_margin": safety_margin,
            "sold_min": sold_min,
            "latest_sold_hours": hist.get("latest_sold_hours"),
            "sold_7d_count": hist.get("sold_7d_count"),
            "sold_30d_count": hist.get("sold_30d_count"),
            "car_types": car_types,
            "lightning_buy_ranks": lightning_buy_ranks[:10],
            "normal_buy_ranks": normal_buy_ranks[:10],
            "overseas_ranks": overseas_ranks[:10],
            "lightning_stock": lightning_stock,
            "normal_stock": normal_stock,
            "spec_matrix": spec_matrix,
            "sold_count": sold_count,
            "sold_100_hours": sold_100_hours,
            "sold_100_text": sold_100_text,
            "hist_max": hist_max,
            "hist_min": hist_min,
            "hist_avg": hist_avg,
            "low_7d": low_7d,
            "low_30d": low_30d,
            "low_90d": low_90d,
            "low_180d": low_180d,
            "is_7d_low": is_7d_low,
            "is_30d_low": is_30d_low,
            "is_90d_low": is_90d_low,
            "is_180d_low": is_180d_low,
            "bargain_suggest": bargain_info["suggest_price"],
            "bargain_estimate": bargain_info["estimate_text"],
            "is_24h_match": bargain_info["is_24h_match"],
            "match_hours": bargain_info["match_hours"],
            "max_buyer_price": bargain_info["max_buyer_price"],
            "min_bid_price": bargain_info["min_bid_price"],
            "signals": signals,
        })

    return results
