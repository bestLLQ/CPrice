"""5.72 业务接口封装（还价域 + 多件总价）。"""
from .client import Session

P = "/api/v1/app/newbidding/buyer"
B = "/api/v1/app/biz-aggregate/buy-layer"


def query_sku_price_list(s: Session, spu_id: int, sku_id: int, **extra):
    body = s.base_body()
    body.update({
        "spuId": spu_id, "skuId": sku_id,
        "appBottomPriceMatchAb": True, "buyerShowMarkAb": True,
        "controlExperimentalGroupType": "3",
    })
    body.update(extra)
    return s.call(P + "/querySkuPriceList", body)


def query_sku_record(s: Session, sku_id: int, spu_id: int = None, **extra):
    body = s.base_body()
    body.update({"skuId": sku_id, "controlExperimentalGroupType": "3"})
    if spu_id:
        body["spuId"] = spu_id
    body.update(extra)
    return s.call(P + "/querySkuRecord", body)


def price_suggest(s: Session, sku_id: int, price_fen: int = None, first: bool = False, **extra):
    body = s.base_body()
    body.update({"skuId": sku_id, "isFirst": first})
    if price_fen is not None:
        body["buyerEnterPrice"] = price_fen
    body.update(extra)
    return s.call(P + "/price/suggest", body)


def buy_layer_multi(s: Session, sku_id: int, spu_id: int, num: int,
                    trade_types=(2, 3, 0, 95), **extra):
    body = s.base_body()
    body.update({"skuId": sku_id, "spuId": spu_id, "num": num,
                 "tradeTypes": list(trade_types), "needRemove95": False})
    body.update(extra)
    return s.call(B + "/multi", body)


# ============ 搜索 / 详情 / 出售域 ============
SEARCH = "/api/v1/app/search/entry/search/list"
SEARCH_SCREEN = "/api/v1/app/search/entry/search/screen"
SEARCH_ALT = "/api/v1/app/search/ice/search/list"
DETAIL_V5 = "/api/v1/app/index/ice/flow/product/detailV5"
DETAIL_SECOND = DETAIL_V5 + "/detailSecondScreen"
SKU_SELECTOR = "/api/v1/app/index/ice/sku/skuSelector"
LAST_SOLD = "/api/v1/app/commodity/ice/last-sold-list"
SALE_CENTER = "/api/v1/app/inventory/price/sell/querySellerCenterSaleInfo"
INCOME = "/api/v1/app/trade-price-center/price/sell/query-income-info"
SELLER_VALID = "/api/v1/app/newbidding/seller/valid"
POUNDAGE = "/api/v1/app/newbidding/seller/poundageCalculate"
BID_CONFIRM = "/api/v1/app/newbidding/seller/bidConfirmV2"

BID_TYPES = {0: "普通发货", 2: "立即变现", 5: "闪电仓发", 95: "闲置出售"}


def search(s: Session, keyword: str, page: int = 0, limit: int = 20,
           scene: str = "community_trans_product", **extra):
    body = s.base_body()
    body.update({
        "abTest": [
            {"name": "536_related_search", "value": "0"},
            {"name": "search_performance_optimize", "value": "0"},
            {"name": "556_Score", "value": "2"},
            {"name": "search_top_style", "value": "0"},
            {"name": "574_Brand_qianghua", "value": "5"},
            {"name": "571_IP_homepage_upgrade", "value": "3"},
            {"name": "572_IP_series_upgrade", "value": "0"},
            {"name": "572_IP_default_tab_test", "value": "0"},
            {"name": "573_IP_series_click_upgrade", "value": "0"},
            {"name": "578_IP_series_source_upgrade", "value": "0"},
            {"name": "579_IP_category_ichiban", "value": "3"},
            {"name": "search_redirect_router_new", "value": "1"},
            {"name": "cont_guide", "value": "1"},
            {"name": "cont_guide_ab", "value": "0"},
            {"name": "detail2023", "value": "0"},
            {"name": "detail2023-3", "value": "4"},
            {"name": "542_SameStyle", "value": "2"},
            {"name": "541_similar", "value": "0"},
            {"name": "search_list_limit", "value": "0"},
        ],
        "enhancedSearch": 0,
        "extInfo": {"big_search_key_word_type": "1_0", "searchSource": "2"},
        "firstInterfaceStatus": "1",
        "lastClickNpsTimestamp": 0,
        "limit": limit,
        "listColumnCount": 2,
        "originSearch": False,
        "page": page,
        "scene": scene,
        "showHot": 1,
        "showTotal": 0,
        "simplifyStyle": "0",
        "smartMenuStatus": 0,
        "sortMode": 1,
        "sortType": 0,
        "title": keyword,
        "todayShowNpsCounts": 0,
    })
    body.update(extra)
    return s.call(SEARCH, body)


def search_screen(s: Session, keyword: str, page: int = 0, limit: int = 20,
                  scene: str = "community_trans_product", **extra):
    """查询搜索筛选面板（包含商品分类 screenViews）。"""
    body = s.base_body()
    body.update({
        "enhancedSearch": 0,
        "extInfo": {"big_search_key_word_type": "1_0", "searchSource": "2"},
        "firstInterfaceStatus": "1",
        "lastClickNpsTimestamp": 0,
        "limit": limit,
        "listColumnCount": 2,
        "originSearch": False,
        "page": page,
        "scene": scene,
        "showHot": 1,
        "showTotal": 0,
        "smartMenuStatus": 0,
        "sortMode": 1,
        "sortType": 0,
        "title": keyword,
        "todayShowNpsCounts": 0,
    })
    body.update(extra)
    return s.call(SEARCH_SCREEN, body)


def detail_v5(s: Session, spu_id: int, sku_id: int = 0,
              property_value_id: int = 0, **extra):
    body = s.base_body()
    body.update({"spuId": spu_id, "skuId": sku_id,
                 "propertyValueId": property_value_id})
    body.update(extra)
    return s.call(DETAIL_V5, body)


def detail_second_screen(s: Session, spu_id: int, property_value_id: int = 0, **extra):
    body = s.base_body()
    body.update({"spuId": spu_id, "propertyValueId": property_value_id})
    body.update(extra)
    return s.call(DETAIL_SECOND, body)


def sku_selector(s: Session, spu_id: int, scene: str = "SALE", **extra):
    body = s.base_body()
    body.update({"spuId": spu_id, "scene": scene})
    body.update(extra)
    return s.call(SKU_SELECTOR, body)


def last_sold_list(s: Session, spu_id: int, limit: int = 100,
                   property_value_id: int = 0, last_id: int | str = "",
                   sku_id: int = 0, history_day: int = 180, **extra):
    """最近购买记录（近 N 件）+ 价格趋势点。

    注意：服务端对 ``lastId`` 的类型敏感。分页游标必须是字符串，传 ``0``
    会被当成非法游标并返回空列表（表现为"近100件无数据/无历史价格"）。
    首次请求传 ``""``，后续翻页透传上一页返回的 ``data.lastId``。
    """
    body = s.base_body()
    # 首次请求 lastId 必须是 ""，数字 0 会导致服务端返回空 list。
    cursor = "" if last_id in (None, 0, "0") else str(last_id)
    body.update({"spuId": spu_id, "lastId": cursor, "limit": limit,
                 "historyDay": history_day})
    if property_value_id:
        # 服务端实际字段名是 pvId；保留 propertyValueId 以兼容旧调用。
        body["pvId"] = property_value_id
        body["propertyValueId"] = property_value_id
    if sku_id:
        body["skuId"] = sku_id
    body.update(extra)
    return s.call(LAST_SOLD, body)


def sale_center_info(s: Session, spu_id: int, bid_type: int = 0, **extra):
    body = s.base_body()
    body.update({"spuId": spu_id, "bidType": bid_type, "pageId": extra.pop("page_id", "")})
    body.update(extra)
    return s.call(SALE_CENTER, body)


def income_info(s: Session, spu_id: int, **extra):
    body = s.base_body()
    body.update({"spuId": spu_id})
    body.update(extra)
    return s.call(INCOME, body)


def seller_valid(s: Session, spu_id: int, scene: str = "APP_BID", **extra):
    body = s.base_body()
    body.update({"spuId": spu_id, "checkUpc": 1, "checkSpuAuth": 1,
                 "bizSceneCode": scene, "uuid": s.jwt_uuid})
    body.update(extra)
    return s.call(SELLER_VALID, body)


def poundage(s: Session, sku_id: int, price: int, bid_type: int = 0,
             quantity: int = 1, **extra):
    body = s.base_body()
    body.update({"skuId": sku_id, "sellerBiddingTypeId": bid_type,
                 "price": price, "quantity": quantity, "afterSaleType": 0,
                 "ifBatchConfirm": False, "saleType": 0,
                 "matchBuyerExpectInfoFlag": False,
                 "appBottomPriceAb": True, "appConfirmNewBidAb": False,
                 "uuid": s.jwt_uuid})
    body.update(extra)
    return s.call(POUNDAGE, body)


def bid_confirm(s: Session, sku_id: int, price: int, bid_type: int = 0, **extra):
    body = s.base_body()
    body.update({"skuId": sku_id, "sellerBiddingTypeId": bid_type,
                 "price": price, "appBottomPriceAb": True,
                 "uuid": s.jwt_uuid})
    body.update(extra)
    return s.call(BID_CONFIRM, body)
