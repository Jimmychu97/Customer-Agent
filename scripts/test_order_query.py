# -*- coding: utf-8 -*-
"""订单查询 anti-content 自测（离线，不联网、不开浏览器）

背景（线上实证）：
    `recentOrderList` 每次请求都要带一个现算的 anti-content 签名。旧代码从 cookies 里取
    `anti_content`，但登录流程从来没写过这个键 —— 发出去的是空签名，平台固定回
    `40002 操作太过频繁`。于是订单列表/订单详情永远失败 → 发货拿不到 spec →
    报告出不来。这就是「订单查询老是出问题」的根因。

覆盖：
  Q1 新鲜签名在 TTL 内复用（只抓一次）
  Q2 超过 TTL 会重新抓
  Q3 抓不到时进入负缓存，不再连续开浏览器；仍返回旧签名
  Q4 invalidate 后强制重抓
  Q5 _build_headers 用新抓的签名（优先于 cookies 里的旧值）
  Q6 列表返回 40002 → 换新签名重试一次并成功
  Q7 列表仍被风控 → 用「合并发货页」接口按订单号命中，且带出 spec

运行：uv run python scripts/test_order_query.py
"""
import os
import sys
import time

os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ.setdefault("LOG_FILE", "logs/test.log")
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import loguru  # noqa: E402

_o = loguru.logger.add
loguru.logger.add = lambda *a, **k: (k.__setitem__("enqueue", False), _o(*a, **k))[1]

from Channel.pinduoduo import anti_content  # noqa: E402
from Channel.pinduoduo.utils.API import order_api as oa  # noqa: E402
from utils.logger_loguru import get_logger  # noqa: E402

ACCOUNT = "15521621375"
ORDER_SN = "261102-016871626300819"
SPEC = "GSX验机（全面信息）"

_results = {"pass": 0, "fail": 0}


def check(name, ok, detail=""):
    if ok:
        _results["pass"] += 1
        print("  [PASS] %s" % name)
    else:
        _results["fail"] += 1
        print("  [FAIL] %s %s" % (name, str(detail)[:300]))


class FakeApi(oa.MmsOrderAPI):
    """不碰网络：把 post 换成一串预置响应，并记录每次请求带的签名"""

    def __init__(self, posts):
        self.account_name = ACCOUNT
        self.proxy = None
        self.cookies = {"anti_content": "COOKIE_OLD"}
        self.logger = get_logger("TestOrderApi")
        self.max_retries = 1
        self.retry_delay = 0.0
        self.retry_backoff = 1.0
        self.channel_name = "pinduoduo"
        self.shop_id = "S1"
        self.user_id = "U1"
        self._posts = list(posts)
        self.calls = []

    def post(self, url, json_data=None, headers=None):
        self.calls.append({"url": url, "anti": (headers or {}).get("anti-content"),
                           "payload": dict(json_data or {})})
        return self._posts.pop(0) if self._posts else {}

    def _ensure_anti_content(self, force=False):  # 测试里不真去开浏览器
        return None

    def _warm_anti_content(self):  # 不spawn后台签名线程
        return None


def rate_limited():
    return {"success": False, "errorCode": 40002, "errorMsg": "操作太过频繁，请稍后再试！"}


def list_ok(spec=SPEC):
    return {"success": True, "result": {
        "totalItemNum": 1,
        "pageItems": [{
            "order_sn": ORDER_SN, "goods_id": "1010294008341", "spec": spec,
            "goods_name": "gsx验机", "shipping_status": 0, "pay_status": 2,
            "order_status_str": "待发货",
        }],
    }}


def merge_ok(spec=SPEC):
    return {"success": True, "result": {
        "totalNo": 1,
        "mergeShippingMap": {"g1": [{
            "order_sn": ORDER_SN, "goods_id": "1010294008341", "spec": spec,
            "goods_name": "gsx验机", "shipping_status": 0, "pay_status": 2,
        }]},
    }}


def scenario_cache():
    print("Q1~Q4 anti-content 缓存 / 过期 / 负缓存 / 作废")
    calls = {"n": 0}

    def fake_capture(username, proxy=None, timeout=25.0):
        calls["n"] += 1
        return "SIG_%d" % calls["n"]

    orig = anti_content.capture
    anti_content.capture = fake_capture
    try:
        anti_content.invalidate(ACCOUNT)
        v1 = anti_content.ensure(ACCOUNT)
        v2 = anti_content.ensure(ACCOUNT)
        check("Q1 首次抓到签名", v1 == "SIG_1", v1)
        check("Q1 TTL 内复用缓存（只抓一次）", calls["n"] == 1 and v2 == "SIG_1", (calls, v2))

        anti_content._store[ACCOUNT]["ts"] = time.time() - (anti_content.DEFAULT_TTL + 1)
        v3 = anti_content.ensure(ACCOUNT)
        check("Q2 超过 TTL 重新抓", calls["n"] == 2 and v3 == "SIG_2", (calls, v3))

        anti_content.invalidate(ACCOUNT)
        anti_content.capture = lambda *a, **k: None
        anti_content._negative.pop(ACCOUNT, None)
        before = calls["n"]
        v4 = anti_content.ensure(ACCOUNT, force=True)
        v5 = anti_content.ensure(ACCOUNT, force=True)
        check("Q3 抓不到返回空（无旧值可退）", v4 == "" and v5 == "", (v4, v5))
        check("Q3 抓不到进入负缓存，不连续开浏览器", calls["n"] == before, calls)

        anti_content.capture = fake_capture
        anti_content.store(ACCOUNT, "SIG_KEEP")
        anti_content._negative.clear()
        anti_content.capture = lambda *a, **k: None
        v6 = anti_content.ensure(ACCOUNT, force=True)
        check("Q3 抓不到时退回旧签名", v6 == "SIG_KEEP", v6)

        anti_content.capture = fake_capture
        calls["n"] = 0
        anti_content.invalidate(ACCOUNT)
        anti_content._negative.clear()
        v7 = anti_content.ensure(ACCOUNT, force=True)
        check("Q4 invalidate 后强制重抓", v7 == "SIG_1" and calls["n"] == 1, (v7, calls))
    finally:
        anti_content.capture = orig
        anti_content.invalidate(ACCOUNT)
        anti_content._negative.clear()


def scenario_headers():
    print("Q5 请求头用新签名")
    anti_content.store(ACCOUNT, "SIG_FRESH")
    try:
        api = FakeApi([])
        headers = api._build_headers()
        check("Q5 anti-content 用新抓的签名（不是 cookies 旧值）",
              headers.get("anti-content") == "SIG_FRESH", headers.get("anti-content"))
        check("Q5 没有新签名时退回 cookies",
              _headers_without_cache(api) == "COOKIE_OLD", None)
    finally:
        anti_content.invalidate(ACCOUNT)


def _headers_without_cache(api):
    saved = anti_content.current
    anti_content.current = lambda *a, **k: ""
    try:
        return api._build_headers().get("anti-content")
    finally:
        anti_content.current = saved


def scenario_retry():
    print("Q6 40002 时不原地阻塞重试：作废签名 + 催后台重取，把这一轮交给兜底")
    anti_content.store(ACCOUNT, "SIG_OLD")
    papers = [rate_limited(), list_ok()]
    api = FakeApi(papers)
    warmed = {"n": 0}
    api._warm_anti_content = lambda: warmed.__setitem__("n", warmed["n"] + 1)
    try:
        result = api.list_orders(page_num=1, page_size=50)
        check("Q6 40002 立刻返回失败（不卡消息处理）", result.get("success") is False, result)
        check("Q6 只打了一次请求（不再原地重试，免得把风控拖长）",
              len([c for c in api.calls if c["url"] == api.ORDER_LIST_URL]) == 1,
              api.calls)
        check("Q6 40002 时作废签名缓存", anti_content.current(ACCOUNT) == "",
              anti_content.current(ACCOUNT))
        check("Q6 催了后台重取签名", warmed["n"] >= 2, warmed)
    finally:
        anti_content.invalidate(ACCOUNT)


def scenario_merge_fallback():
    print("Q7 列表被风控 → 合并发货页兜底命中订单号")
    anti_content.store(ACCOUNT, "SIG_A")
    papers = [rate_limited(), merge_ok()]
    api = FakeApi(papers)
    api._ensure_anti_content = lambda force=False: None
    try:
        result = api.get_order_by_sn(ORDER_SN)
        check("Q7 兜底后按订单号命中", result.get("success") is True, result)
        order = result.get("order") or {}
        check("Q7 命中订单带 goods_id/spec",
              order.get("goods_id") == "1010294008341" and order.get("spec") == SPEC, order)
        check("Q7 走了合并发货页接口",
              any(c["url"] == api.MERGE_ORDER_LIST_URL for c in api.calls),
              [c["url"] for c in api.calls])
    finally:
        anti_content.invalidate(ACCOUNT)


def scenario_page_size():
    print("Q9 按订单号查详情：平台嫌 pageSize 大就自动降档")
    anti_content.store(ACCOUNT, "SIG_A")
    too_big = {"success": False, "errorCode": 4000000,
               "errorMsg": "单页数据量过大或非法"}
    papers = [too_big, list_ok()]
    api = FakeApi(papers)
    api._ensure_anti_content = lambda force=False: None
    try:
        result = api.get_order_by_sn(ORDER_SN)
        sizes = [c["payload"].get("pageSize") for c in api.calls
                 if c["url"] == api.ORDER_LIST_URL]
        check("Q9 首次 pageSize=10（不是 100）", sizes and sizes[0] == 10, sizes)
        check("Q9 平台嫌大后降到 5 重试", 5 in sizes, sizes)
        check("Q9 降级后命中订单并带出 spec",
              (result.get("order") or {}).get("spec") == SPEC, result)
        check("Q9 至少 2 页（末页才是最新单）",
              oa.DETAIL_MAX_PAGES >= 2, oa.DETAIL_MAX_PAGES)
    finally:
        anti_content.invalidate(ACCOUNT)


def list_page(items, total=None):
    return {"success": True, "result": {
        "totalItemNum": total if total is not None else len(items),
        "pageItems": items,
    }}


def _order(sn, spec, ts, status="待发货", shipping=0, pay=2):
    return {"order_sn": sn, "goods_id": "1010294008341", "spec": spec,
            "goods_name": "gsx验机", "shipping_status": shipping, "pay_status": pay,
            "order_status_str": status, "order_time": ts}


class PagedFakeApi(FakeApi):
    """按 pageNumber/pageSize 真分页的服务端替身（订单按时间升序，和线上一致）"""

    def __init__(self, orders):
        super().__init__([])
        self.orders = list(orders)

    def post(self, url, json_data=None, headers=None):
        if url != self.ORDER_LIST_URL:
            return merge_ok()
        self.calls.append({"url": url, "anti": (headers or {}).get("anti-content"),
                           "payload": dict(json_data or {})})
        num = int((json_data or {}).get("pageNumber") or 1)
        size = int((json_data or {}).get("pageSize") or 10)
        chunk = self.orders[(num - 1) * size: num * size]
        return list_page(chunk, total=len(self.orders))


def scenario_ascending_last_page():
    print("Q12 列表升序返回：刚下的单在末页，必须翻末页才拿得到 spec")
    anti_content.store(ACCOUNT, "SIG_A")
    # 升序：前 20 笔是已收货的老单，最后 2 笔（末页）才是客户刚下的
    old = [_order("261004-00000000000%04d" % i, "旧规格", 1785000000 + i,
                  "已收货", 2, 2) for i in range(20)]
    new = [_order("261103-000000000000001", "旧规格", 1793179200),
           _order(ORDER_SN, SPEC, 1793179300)]
    api = PagedFakeApi(old + new)
    api._ensure_anti_content = lambda force=False: None
    api._warm_anti_content = lambda: None      # 测试里不开浏览器
    try:
        result = api.list_orders_paged(max_pages=2, page_size=10)
        check("Q12 第 1 页是最老的单", result.get("pages") == [1, 3], result.get("pages"))
        sns = [o.get("order_sn") for o in result.get("orders") or []]
        check("Q12 拿到刚下的单", ORDER_SN in sns, sns[:3])

        detail_api = PagedFakeApi(old + new)
        detail_api._ensure_anti_content = lambda force=False: None
        detail_api._warm_anti_content = lambda: None
        detail = detail_api.get_order_by_sn(ORDER_SN)
        check("Q12 按订单号查得到 spec",
              (detail.get("order") or {}).get("spec") == SPEC, detail)
    finally:
        anti_content.invalidate(ACCOUNT)


def scenario_paged_partial():
    print("Q13 某页失败 → partial，不能据此断言「没有这单」")
    anti_content.store(ACCOUNT, "SIG_A")

    class FlakyApi(PagedFakeApi):
        """末页（最新）被风控：第 1 页能拿到，但绝不能因此说「没这单」"""

        def post(self, url, json_data=None, headers=None):
            if url == self.ORDER_LIST_URL and int(
                    (json_data or {}).get("pageNumber") or 1) > 1:
                self.calls.append({"url": url, "anti": None,
                                   "payload": dict(json_data or {})})
                return rate_limited()
            return super().post(url, json_data, headers)

    orders = [_order("261004-00000000000%04d" % i, "旧规格", 1785000000 + i,
                     "已收货", 2, 2) for i in range(20)]
    api = FlakyApi(orders)
    api._ensure_anti_content = lambda force=False: None
    api._warm_anti_content = lambda: None
    try:
        paged = api.list_orders_paged(max_pages=2, page_size=10)
        check("Q13 末页失败置 partial", paged.get("partial") is True, paged)
        check("Q13 partial 时 success 仍为真（第 1 页可用）",
              paged.get("success") is True, paged.get("success"))
        detail = api.get_order_by_sn("261103-999999999999999")
        check("Q13 partial 时返回 success=False（不是「查无此单」）",
              detail.get("success") is False, detail)
        check("Q13 错误里没有「未找到」结论",
              "未找到" not in str(detail.get("error_msg")), detail.get("error_msg"))
    finally:
        anti_content.invalidate(ACCOUNT)


def scenario_pending_rule():
    print("Q10 待发货判定：中文状态兜底（线上出现过原始 50 笔 / 待发货 0 笔）")
    api = FakeApi([])
    numeric = api._normalize_order({"order_sn": "S1", "shipping_status": 0, "pay_status": 2})
    text_only = api._normalize_order({"order_sn": "S2", "shipping_status": 5,
                                      "pay_status": 5, "order_status_str": "待发货"})
    shipped = api._normalize_order({"order_sn": "S3", "shipping_status": 1, "pay_status": 2,
                                    "order_status_str": "已发货"})
    check("Q10 数字口径照旧识别待发货", numeric.get("pending_shipment") is True, numeric)
    check("Q10 只有中文状态也能识别待发货",
          text_only.get("pending_shipment") is True, text_only)
    check("Q10 已发货不会被误判", shipped.get("pending_shipment") is False, shipped)


def scenario_not_in_latest():
    print("Q11 当天没有、最新几页也没有 → 合并发货页再比一次")
    anti_content.store(ACCOUNT, "SIG_A")
    empty_day = {"success": True, "result": {"totalItemNum": 0, "pageItems": []}}
    other = {"success": True, "result": {"totalItemNum": 1, "pageItems": [{
        "order_sn": "261102-000000000000001", "goods_id": "1", "spec": "别的规格",
        "shipping_status": 1, "pay_status": 2, "order_status_str": "已发货"}]}}
    papers = [empty_day, other, merge_ok()]
    api = FakeApi(papers)
    api._ensure_anti_content = lambda force=False: None
    try:
        result = api.get_order_by_sn(ORDER_SN)
        check("Q11 合并发货页命中", result.get("success") is True, result)
        check("Q11 命中项带 spec", (result.get("order") or {}).get("spec") == SPEC, result)
        check("Q11 先按日期查一次、再查 30 天窗口，最后合并页",
              len([c for c in api.calls if c["url"] == api.ORDER_LIST_URL]) == 2
              and any(c["url"] == api.MERGE_ORDER_LIST_URL for c in api.calls),
              [c["url"] for c in api.calls])
    finally:
        anti_content.invalidate(ACCOUNT)


def scenario_background():
    print("Q8 后台补签名：不阻塞调用方")
    orig = anti_content.capture
    anti_content.capture = lambda *a, **k: "SIG_BG"
    try:
        anti_content.invalidate(ACCOUNT)
        anti_content._negative.clear()
        started = time.time()
        anti_content.ensure_background(ACCOUNT)
        elapsed = time.time() - started
        check("Q8 ensure_background 立刻返回", elapsed < 0.2, elapsed)
        for _ in range(40):
            if anti_content.current(ACCOUNT):
                break
            time.sleep(0.05)
        check("Q8 后台线程最终填入签名", anti_content.current(ACCOUNT) == "SIG_BG",
              anti_content.current(ACCOUNT))
    finally:
        anti_content.capture = orig
        anti_content.invalidate(ACCOUNT)
        anti_content._negative.clear()


def main():
    scenario_cache()
    scenario_headers()
    scenario_retry()
    scenario_merge_fallback()
    scenario_page_size()
    scenario_not_in_latest()
    scenario_ascending_last_page()
    scenario_paged_partial()
    scenario_pending_rule()
    scenario_background()
    print("\n结果: %d 通过, %d 失败" % (_results["pass"], _results["fail"]))
    return 0 if _results["fail"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
