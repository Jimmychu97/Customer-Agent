"""
拼多多商家后台订单 API

基于 MMS 商家后台 cookie 鉴权，提供订单列表查询与无物流（虚拟）发货。
接口地址、请求字段、响应字段均来自真机抓包实测，不推测、不扩展：
- recentOrderList:  订单列表查询（支持分页，接口无独立详情端点）
- shipping/single:  无物流（虚拟商品）发货
"""
import os
import time as _time
from datetime import datetime, timedelta
from typing import Dict, Any, List, Optional

from ..base_request import BaseRequest

# 待发货判定常量：未发货(shipping_status=0) 且 已支付(pay_status=2)
SHIPPING_STATUS_UNSHIPPED = 0
PAY_STATUS_PAID = 2

# 无物流发货默认虚拟发货内容（抓包 seq=462 原值："5" + 反馈文案）
DEFAULT_VIRTUAL_CONTENT = ["5", "序列号查询反馈内容,在聊天窗口。请注意查收~"]


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, default)))
    except Exception:
        return default


# 分页查询上限
ORDER_PAGE_SIZE_MAX = 100
# 按订单号查详情：**至少要 2 页**——平台把订单按时间升序返回，第 1 页是最早的单，
# 客户刚下的单在最后一页（见 list_orders_paged 的说明）。
# 平台对 pageSize=100 固定回「单页数据量过大或非法」，50 可用，10 最稳。
DETAIL_MAX_PAGES = _env_int("ORDER_DETAIL_MAX_PAGES", 2)
DETAIL_PAGE_SIZE = _env_int("ORDER_DETAIL_PAGE_SIZE", 10)
DETAIL_PAGE_SIZE_FALLBACK = _env_int("ORDER_DETAIL_PAGE_SIZE_FALLBACK", 5)
# 待发货扫描：订单列表按时间**升序**，最新的单在最后一页，所以「第 1 页探总页数
# + 末页取最新」两次请求就够（多翻页只会加重 40002 风控）
ORDER_SCAN_MAX_PAGES = _env_int("ORDER_SCAN_MAX_PAGES", 2)
ORDER_SCAN_PAGE_SIZE = _env_int("ORDER_SCAN_PAGE_SIZE", 50)

# 单笔发货成功码：orderShipResultList[].shippingResultCode（实测成功值为 100）
SHIP_RESULT_CODE_SUCCESS = 100

# 商家后台主机（仅用于 origin / referer 请求头；业务 URL 在类内按抓包原值完整声明）
MMS_HOST = "https://mms.pinduoduo.com"

# 平台把风控/限流伪装成「操作太过频繁」（error_code=40002）
_RATE_LIMIT_HINTS = ("40002", "太过频繁")


def _is_rate_limited(code=None, msg: str = "") -> bool:
    text = f"{code or ''} {msg or ''}"
    return any(hint in text for hint in _RATE_LIMIT_HINTS)


# 平台嫌单页太大时的报错（pageSize=100 会踩到）
_PAGE_SIZE_HINTS = ("单页数据量过大", "数据量过大", "非法")


def _is_page_size_invalid(msg: str = "") -> bool:
    text = str(msg or "")
    return any(hint in text for hint in _PAGE_SIZE_HINTS)


def _order_day_range(order_sn: str):
    """从订单号前缀推出这一单的下单日（261031-xxx = 2026-10-31）

    30 天 2000+ 笔的店铺里，一笔几天前的单既不在第 1 页（最早）也不在末页（最新），
    按天收窄成 1~2 页才找得到，也不用多打请求。解析不出来就返回 None。
    """
    try:
        prefix = str(order_sn).split("-")[0]
        if len(prefix) != 6 or not prefix.isdigit():
            return None
        day = datetime.strptime(prefix, "%y%m%d")
        start = int(day.timestamp())
        return start, int((day + timedelta(days=1)).timestamp())
    except Exception:
        return None

class MmsOrderAPI(BaseRequest):
    """拼多多商家后台订单查询与无物流发货，使用商家后台 cookie 鉴权"""

    ORDER_LIST_URL = "https://mms.pinduoduo.com/mangkhut/mms/recentOrderList"
    SHIP_SINGLE_URL = "https://mms.pinduoduo.com/robot/shop/orders/shipping/single"
    # 合并发货页的「待发货」新接口：实测不受 recentOrderList 的 40002 风控影响
    MERGE_ORDER_LIST_URL = "https://mms.pinduoduo.com/mars/shop/mergeShipping/newOrderList"

    def __init__(self, shop_id: str, user_id: str):
        super().__init__(shop_id=shop_id, user_id=user_id)

    def _build_headers(self) -> Dict[str, str]:
        """构造商家后台接口请求头

        anti-content 必须是**现算的签名**（页面 JS 生成，几分钟就过期）。
        旧实现取 cookies 里的 `anti_content`，但登录流程从没写过这个键，所以发出去的一直是
        空签名 —— 平台固定回 40002，订单永远查不到。这里优先用 anti_content 模块里
        刚抓到的签名，其次才是历史遗留的 cookies 值。
        """
        from Channel.pinduoduo import anti_content as _anti

        anti_value = (_anti.current(self.account_name)
                      or self.cookies.get('anti_content')
                      or self.cookies.get('anti-content', ''))
        return {
            "accept": "*/*",
            "accept-language": "zh-CN,zh;q=0.9,en;q=0.8",
            "anti-content": anti_value,
            "content-type": "application/json",
            "origin": MMS_HOST,
            "referer": f"{MMS_HOST}/orders/list?tab=1",
            "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/149.0.0.0 Safari/537.36",
        }

    def _ensure_anti_content(self, force: bool = False) -> None:
        """请求前确保签名新鲜（阻塞，可能开一次浏览器；只在 40002 重试时用）"""
        try:
            from Channel.pinduoduo import anti_content as _anti

            _anti.ensure(self.account_name, self.proxy, force=force)
        except Exception as e:
            self.logger.debug(f"[anti-content] 确保签名失败（继续用旧值）: {e}")

    def _warm_anti_content(self) -> None:
        """请求前催一下签名（**不阻塞**）：缓存没有就让后台线程去抄，别卡住消息处理"""
        try:
            from Channel.pinduoduo import anti_content as _anti

            _anti.ensure_background(self.account_name, self.proxy)
        except Exception as e:
            self.logger.debug(f"[anti-content] 后台取签名失败: {e}")

    def _post_order_list(self, payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """打一次 recentOrderList；40002 时只作废签名并催后台重取，**绝不原地阻塞重试**

        线上 2026-11-03 13:20:42→13:21:08 实测：换新签名要开浏览器抄头，26 秒才回来，
        这段时间消息处理全部卡死，而新签名照样被拒——40002 是按账号的短时风控，不是签名
        陈旧。原地多打的那一次请求还把风控拖得更久（13:05 一分钟 9 次请求）。

        所以这里只做两件事：作废缓存 + 后台补签名，把「这一轮查不到」交给调用方：
        core.order_lookup 会熔断本店铺 HTTP（900s）并改走浏览器兜底，
        浏览器那一侧是页面自己算签名，稳定可用。
        """
        raw = self.post(self.ORDER_LIST_URL, json_data=payload, headers=self._build_headers())
        if not raw or raw.get("success"):
            return raw
        code = raw.get("errorCode") or raw.get("error_code")
        msg = raw.get("errorMsg") or raw.get("error_msg") or ""
        if not _is_rate_limited(code, msg):
            return raw
        from Channel.pinduoduo import anti_content as _anti

        self.logger.warning(
            f"[订单查询] 订单列表返回风控（{code}: {msg}），作废签名并后台重取，"
            f"本次不再重试 账号={self.account_name}")
        _anti.invalidate(self.account_name)
        self._warm_anti_content()
        return raw

    def _normalize_order(self, item: Dict[str, Any]) -> Dict[str, Any]:
        """把响应 pageItems 中的原始订单裁剪为业务字典，pending_shipment 由判定规则算出"""
        shipping_status = item.get("shipping_status")
        pay_status = item.get("pay_status")
        status_str = str(item.get("order_status_str") or "")
        return {
            "order_sn": item.get("order_sn"),
            "order_status": item.get("order_status"),
            "order_status_str": status_str,
            "shipping_status": shipping_status,
            "pay_status": pay_status,
            "goods_id": item.get("goods_id"),
            "goods_name": item.get("goods_name"),
            "spec": item.get("spec"),
            "goods_number": item.get("goods_number"),
            "order_amount": item.get("order_amount"),
            "order_time": item.get("order_time"),
            "thumb_url": item.get("thumb_url"),
            "no_need_ship": item.get("no_need_ship"),
            "tracking_number": item.get("tracking_number"),
            # 数字口径优先；平台偶尔只给中文状态（线上出现「原始 50 笔 / 待发货 0 笔」
            # 而客户明明刚下单），此时按状态文案兜底，避免待发货被漏判。
            "pending_shipment": (
                (shipping_status == SHIPPING_STATUS_UNSHIPPED and pay_status == PAY_STATUS_PAID)
                or ("待发货" in status_str)
            ),
        }

    @staticmethod
    def _is_ascending(orders: List[Dict[str, Any]]) -> bool:
        """这一页是不是「越往后越新」

        平台 recentOrderList 按**下单时间升序**返回（sortType=10）：30 天窗口里
        第 1 页是最早的单，客户刚下的那单在最后一页。线上 2026-11-03 00:08 实证：
        第 1 页 50 笔的头几笔是 261004 的老单，当天的 261103 单根本不在第 1 页。
        """
        times = [o.get("order_time") for o in orders
                 if isinstance(o.get("order_time"), (int, float))]
        if len(times) < 2:
            return True
        return times[0] <= times[-1]

    def list_orders_paged(self, max_pages: int = None, page_size: int = None,
                          order_type: int = 0, begin_days: int = 30,
                          begin_time: int = None, end_time: int = None) -> Dict[str, Any]:
        """翻页拉订单，**从最新那一端**取证（刚下的单永远在最后一页）

        只看第 1 页必然漏掉客户刚下的单，于是「待发货 0 笔」→ 拿不到 spec →
        发货后出不了报告。这里先取第 1 页拿 totalItemNum 和排序方向，
        再按方向决定翻哪几页：
          - 升序（平台实测）→ 从末页往回翻，先拿最新的单
          - 降序（平台若改）→ 从第 2 页往后翻

        Args:
            begin_time / end_time: 显式指定下单时间范围（秒级时间戳）。
                线上店铺 30 天有 2000+ 笔单，按订单号找一笔几天前的单，
                落在「第 1 页（最早）」和「末页（最新）」之间——只能按天收窄。

        Returns:
            {"success", "orders", "pages", "partial", "error_msg"}
            success=False 只有「第 1 页就失败」；后面某页失败置 partial=True，
            调用方不能据此对「没有某笔单」下结论。
        """
        size = page_size or ORDER_SCAN_PAGE_SIZE
        limit = max(1, max_pages or ORDER_SCAN_MAX_PAGES)
        now = int(_time.time())
        begin_time = int(begin_time) if begin_time else now - max(1, begin_days) * 24 * 3600
        end_time = int(end_time) if end_time else now

        def _fetch(page_num: int) -> Dict[str, Any]:
            return self.list_orders(page_num=page_num, page_size=size,
                                    order_type=order_type,
                                    begin_time=begin_time, end_time=end_time)

        first = _fetch(1)
        if not first.get("success"):
            return {"success": False, "orders": [], "pages": [], "partial": False,
                    "error_msg": first.get("error_msg") or "查询订单失败"}
        orders: List[Dict[str, Any]] = list(first.get("orders") or [])
        pages: List[int] = [1]
        total = int(first.get("total") or 0)
        if len(orders) < size or total <= size:
            return {"success": True, "orders": orders, "pages": pages,
                    "partial": False, "error_msg": ""}

        total_pages = max(1, (total + size - 1) // size)
        if self._is_ascending(orders):
            targets = range(total_pages, 1, -1)
        else:
            targets = range(2, total_pages + 1)

        error_msg, partial = "", False
        for page_num in list(targets)[:limit - 1]:
            result = _fetch(page_num)
            if not result.get("success"):
                error_msg = result.get("error_msg") or "查询订单失败"
                partial = True
                break
            pages.append(page_num)
            orders.extend(result.get("orders") or [])
        return {"success": True, "orders": orders, "pages": pages,
                "partial": partial, "error_msg": error_msg}

    def list_orders(self, page_num: int = 1, page_size: int = 20,
                    order_type: int = 0, after_sale_type: int = 0, sort_type: int = 10,
                    begin_time: int = None, end_time: int = None) -> Dict[str, Any]:
        """
        查询订单列表

        Args:
            page_num:       页码，从 1 开始
            page_size:      每页数量
            order_type:     订单类型（0 为全部订单 tab）
            after_sale_type: 售后类型（0 为全部）
            sort_type:      排序类型，不同 tab 用不同值（实测 10/11）
            begin_time:     下单时间范围起点（秒级时间戳），默认 30 天前
            end_time:       下单时间范围终点（秒级时间戳），默认当前

        Returns:
            {"success": bool, "total": int, "orders": [...], "error_msg": str}
        """
        try:
            now = int(_time.time())
            payload = {
                "orderType": order_type,
                "afterSaleType": after_sale_type,
                "remarkStatus": -1,
                "urgeShippingStatus": -1,
                "groupStartTime": begin_time or (now - 30 * 24 * 3600),
                "groupEndTime": end_time or now,
                "pageNumber": page_num,
                "pageSize": page_size,
                "hideRegionBlackDelayShipping": False,
                "mobile": "",
            }
            # sortType 在部分 tab 的抓包中出现、部分缺席，仅在有值时下发
            if sort_type is not None:
                payload["sortType"] = sort_type
            self._warm_anti_content()
            raw = self._post_order_list(payload)

            if not raw:
                return {"success": False, "total": 0, "orders": [], "error_msg": "请求失败"}
            if not raw.get("success"):
                msg = raw.get("errorMsg") or raw.get("error_msg") or "查询订单列表失败"
                self.logger.warning(
                    f"查询订单列表失败 page_num={page_num} "
                    f"error_code={raw.get('errorCode') or raw.get('error_code')}: {msg}"
                )
                return {"success": False, "total": 0, "orders": [], "error_msg": msg}

            result = raw.get("result") or {}
            page_items = result.get("pageItems") or []
            orders = [self._normalize_order(i) for i in page_items if isinstance(i, dict)]
            return {"success": True, "total": result.get("totalItemNum") or 0,
                    "orders": orders, "error_msg": ""}

        except Exception as e:
            self.logger.error(f"查询订单列表异常 page_num={page_num}: {str(e)}")
            return {"success": False, "total": 0, "orders": [], "error_msg": str(e)}

    def _normalize_new_order(self, item: Dict[str, Any]) -> Dict[str, Any]:
        """裁剪合并发货页接口返回的订单字段（该接口固定只返回待发货订单）"""
        shipping_status = item.get("shipping_status")
        pay_status = item.get("pay_status")
        status_str = str(item.get("order_status_str") or "")
        return {
            "order_sn": item.get("order_sn"),
            "goods_id": item.get("goods_id"),
            "goods_name": item.get("goods_name"),
            "spec": item.get("spec"),
            "goods_number": item.get("goods_number"),
            "order_amount": item.get("order_amount"),
            "order_time": item.get("order_time"),
            "order_status": item.get("order_status"),
            "order_status_str": status_str,
            "shipping_status": shipping_status,
            "pay_status": pay_status,
            "nickname": item.get("nickname"),
            "receive_name": item.get("receive_name"),
            "pending_shipment": (
                (shipping_status == SHIPPING_STATUS_UNSHIPPED and pay_status == PAY_STATUS_PAID)
                or ("待发货" in status_str)
            ),
        }

    def list_merge_shipping_orders(self, page_no: int = 1) -> Dict[str, Any]:
        """查询待发货订单（合并发货页新接口）

        recentOrderList 对被风控的账号固定返回 40002，而这个接口仍然可用，
        因此按客户识别「有没有待发货订单」一律走这里。

        Args:
            page_no: 页码，从 1 开始

        Returns:
            {"success": bool, "total": int, "orders": [...], "error_msg": str}
        """
        try:
            raw = self.post(self.MERGE_ORDER_LIST_URL, json_data={"pageNo": page_no},
                            headers=self._build_headers())
            if not raw:
                return {"success": False, "total": 0, "orders": [], "error_msg": "请求失败"}
            if raw.get("success") is not True:
                msg = raw.get("errorMsg") or raw.get("error_msg") or "查询待发货订单失败"
                self.logger.warning(f"待发货订单查询失败 page_no={page_no}: {msg}")
                return {"success": False, "total": 0, "orders": [], "error_msg": msg}

            result = raw.get("result") or {}
            groups = result.get("mergeShippingMap") or {}
            orders = []
            for items in groups.values():
                for item in items or []:
                    if isinstance(item, dict):
                        orders.append(self._normalize_new_order(item))
            pending = [o for o in orders if o.get("pending_shipment")]
            self.logger.info(
                f"待发货订单查询完成 page_no={page_no} 原始={len(orders)} 待发货={len(pending)}"
            )
            return {"success": True, "total": result.get("totalNo") or len(pending),
                    "orders": pending, "error_msg": ""}
        except Exception as e:
            self.logger.error(f"待发货订单查询异常 page_no={page_no}: {e}")
            return {"success": False, "total": 0, "orders": [], "error_msg": str(e)}

    def list_pending_shipment_orders(self, page_num: int = 1,
                                     page_size: int = 20) -> Dict[str, Any]:
        """
        查询待发货订单（未发货且已支付）

        改用合并发货页接口：recentOrderList 对被风控账号只会返回 40002。

        Args:
            page_num:  页码（page_size 仅为兼容旧调用，接口固定返回待发货订单）

        Returns:
            {"success": bool, "total": int, "orders": [...], "scanned": int, "error_msg": str}
        """
        result = self.list_merge_shipping_orders(page_no=page_num)
        orders = result.get("orders") or []
        return {"success": result.get("success"), "total": len(orders), "orders": orders,
                "scanned": len(orders), "error_msg": result.get("error_msg") or ""}

    def get_order_by_sn(self, order_sn: str, begin_days: int = 30) -> Dict[str, Any]:
        """
        按订单号查找订单（平台无独立详情接口，靠列表分页精确匹配）

        **三个坑都在这里**：
        1. pageSize=100 会被平台拒（「单页数据量过大或非法」），50 实测可用，嫌大再降到 20；
        2. 列表按**下单时间升序**返回（线上 2026-11-03 00:08：第 1 页前 3 笔是 261004 的老单，
           客户刚下的 261103 单在最后一页），只看第一页等于永远查不到刚下的单
           → spec 为空 → 发货后没有报告；
        3. 合并发货页（mergeShippingMap）只含「可合并发货」的普通单不在里面，
           生产日志实测恒为空，只能当兜底、不能当唯一依据。

        Args:
            order_sn:   订单号，如 "261028-296296138371626"
            begin_days: 回溯天数

        Returns:
            {"success": bool, "order": dict|None, "error_msg": str}
        """
        try:
            if not order_sn:
                return {"success": False, "order": None, "error_msg": "订单号不能为空"}

            def scan(max_pages, page_size, begin_time=None, end_time=None):
                return self.list_orders_paged(
                    max_pages=max_pages, page_size=page_size, begin_days=begin_days,
                    begin_time=begin_time, end_time=end_time)

            def find(result, tag):
                for order in result.get("orders") or []:
                    if order.get("order_sn") == order_sn:
                        self.logger.info(
                            f"[订单查询] {tag}命中 order_sn={order_sn} "
                            f"页数={result.get('pages')} spec={order.get('spec')!r}")
                        return {"success": True, "order": order, "error_msg": ""}
                return None

            # ① 按订单号里的日期收窄到那一天：店铺 30 天 2000+ 笔，几天前的单既不在
            #    第 1 页（最早）也不在末页（最新），只有按天查才找得到，而且 1~2 个请求
            day_range = _order_day_range(order_sn)
            day_limited = False
            if day_range:
                day_result = scan(DETAIL_MAX_PAGES, DETAIL_PAGE_SIZE, *day_range)
                if not day_result.get("success") and _is_page_size_invalid(
                        str(day_result.get("error_msg") or "")):
                    day_result = scan(DETAIL_MAX_PAGES, DETAIL_PAGE_SIZE_FALLBACK, *day_range)
                hit = find(day_result, "按日期")
                if hit:
                    return hit
                day_limited = _is_rate_limited(str(day_result.get("error_msg") or ""))

            # ② 30 天窗口：升序 → 第 1 页 + 末页，兜住「刚下的单」和「最早的单」。
            #    刚才按天那一枪已经被风控的话，这里不再打（只会更糟），直接走合并发货页。
            if day_limited:
                self.logger.warning(
                    f"[订单查询] 按日期查询已被限流，跳过 30 天窗口 order_sn={order_sn}")
                result = {"success": False, "orders": [], "pages": [], "partial": False,
                          "error_msg": "操作太过频繁，请稍后再试！"}
            else:
                result = scan(DETAIL_MAX_PAGES, DETAIL_PAGE_SIZE)

            if not result.get("success") and _is_page_size_invalid(
                    str(result.get("error_msg") or "")):
                # 页大小被拒：降一档把这次查询救回来
                result = scan(DETAIL_MAX_PAGES, DETAIL_PAGE_SIZE_FALLBACK)

            hit = find(result, "订单")
            if hit:
                return hit

            # 列表里没有（或查不了）：用「合并发货页」接口再比一次（它固定只返回待发货单，
            # 带 goods_id/spec，且不受 recentOrderList 风控影响）
            merge = self.list_merge_shipping_orders(page_no=1)
            for order in (merge.get("orders") or []):
                if order.get("order_sn") == order_sn:
                    self.logger.info(
                        f"[订单查询] 列表里没有，合并发货页命中 order_sn={order_sn} "
                        f"spec={order.get('spec')!r}")
                    return {"success": True, "order": order, "error_msg": ""}

            if not result.get("success"):
                return {"success": False, "order": None,
                        "error_msg": result.get("error_msg") or "查询订单失败"}
            if result.get("partial"):
                # 只翻到一部分页，不能断言「没有这单」（否则会被当成已发货/查无此单）
                self.logger.warning(
                    f"[订单查询] 只拉到部分页，无法断言订单不存在 order_sn={order_sn} "
                    f"pages={result.get('pages')} err={result.get('error_msg')}")
                return {"success": False, "order": None,
                        "error_msg": result.get("error_msg") or "订单列表未拉全"}

            self.logger.warning(f"订单未找到 order_sn={order_sn} 回溯天数={begin_days}")
            return {"success": False, "order": None,
                    "error_msg": f"未在最近 {begin_days} 天订单中找到该订单号"}

        except Exception as e:
            self.logger.error(f"按订单号查询异常 order_sn={order_sn}: {str(e)}")
            return {"success": False, "order": None, "error_msg": str(e)}

    @staticmethod
    def _ship_result(error_msg: str = "", result_code: int = None,
                     result_msg: str = "", warning_info: str = "") -> Dict[str, Any]:
        """构造发货结果字典：error_msg 为空即成功"""
        return {"success": not error_msg, "error_msg": error_msg, "result_code": result_code,
                "result_msg": result_msg, "warning_info": warning_info}

    @staticmethod
    def _extract_ship_result(raw: Dict[str, Any], order_sn: str) -> Optional[Dict[str, Any]]:
        """取出 result.orderShipResultList 中 orderSn 匹配的单笔受理结果，未返回时为 None"""
        items = (raw.get("result") or {}).get("orderShipResultList") or []
        return next(
            (i for i in items if isinstance(i, dict) and i.get("orderSn") == order_sn), None
        )

    def ship_without_logistics(self, order_sn: str, virtual_content: list = None) -> Dict[str, Any]:
        """
        无物流（虚拟商品）发货

        请求体严格照真机抓包，字段名 virtualGoodesContent 是平台原始拼写，不可"纠正"。

        响应结构（实测）分三层，必须逐层判定：
        1. 顶层 success=true 只表示请求被受理，成功时 errorCode 为 1000000（不是 0）、errorMsg 为 null；
        2. result.orderShipResultList 为目标订单的受理条目，需按 orderSn 精确匹配；
        3. 单笔成败看该条目的 shippingResultCode（成功=100），失败原因在
           shippingResultMsg / warningInfo 中。

        Args:
            order_sn:        订单号，为空时直接拒绝且不发起请求
            virtual_content: 虚拟发货内容，默认 ["5", "序列号查询反馈内容,在聊天窗口。请注意查收~"]

        Returns:
            {"success": bool, "error_msg": str, "result_code": int|None,
             "result_msg": str, "warning_info": str}
        """
        try:
            if not order_sn or not str(order_sn).strip():
                self.logger.warning("无物流发货被拒绝：订单号为空，未发起任何请求")
                return self._ship_result("订单号不能为空")

            content = list(virtual_content) if virtual_content else list(DEFAULT_VIRTUAL_CONTENT)
            payload = {
                "orderShipRequestList": [
                    {"orderSn": order_sn, "deliveryType": 0, "virtualGoodesContent": content}
                ],
                "isSingleShipment": 1,
                "overWrite": 1,
                "functionType": 6,
                "isVirtualGoods": True,
                "operateFrom": "MMS_VIRTUAL",
            }
            raw = self.post(self.SHIP_SINGLE_URL, json_data=payload, headers=self._build_headers())

            if not raw:
                self.logger.warning(f"发货失败 order_sn={order_sn}: 响应为空或请求失败")
                return self._ship_result("请求失败")

            # 第一层：顶层仅表示请求是否被受理（成功时 errorCode=1000000，不能用 errorCode==0 判定）
            if raw.get("success") is not True:
                msg = raw.get("errorMsg") or raw.get("error_msg") or "发货失败"
                self.logger.warning(f"发货失败 order_sn={order_sn}: {msg}")
                return self._ship_result(msg)

            # 第二层：必须能按 orderSn 找到该单的受理结果
            item = self._extract_ship_result(raw, order_sn)
            if item is None:
                msg = f"发货响应未返回该订单的受理结果 order_sn={order_sn}"
                self.logger.warning(msg)
                return self._ship_result(msg)

            # 第三层：单笔结果以 shippingResultCode 为准（实测成功值 100）
            code = item.get("shippingResultCode")
            result_msg = item.get("shippingResultMsg") or ""
            warning_info = item.get("warningInfo") or ""

            if code == SHIP_RESULT_CODE_SUCCESS:
                self.logger.info(
                    f"发货成功 order_sn={order_sn} shippingResultCode={code}"
                    + (f" warningInfo={warning_info}" if warning_info else "")
                )
                return self._ship_result("", code, result_msg, warning_info)

            error_msg = "；".join(p for p in (result_msg, warning_info) if p) or (
                f"发货失败（shippingResultCode={code}）"
            )
            self.logger.warning(
                f"发货失败 order_sn={order_sn} shippingResultCode={code}: {error_msg}"
            )
            return self._ship_result(error_msg, code, result_msg, warning_info)

        except Exception as e:
            self.logger.error(f"无物流发货异常 order_sn={order_sn}: {str(e)}")
            return self._ship_result(str(e))
