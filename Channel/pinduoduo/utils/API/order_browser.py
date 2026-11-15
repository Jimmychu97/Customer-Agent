"""用已登录的浏览器会话查商家后台待发货订单（HTTP 接口被风控时的兜底）

为什么需要它：
拼多多 `mms/recentOrderList` 必须带**每次请求现算的 anti-content 签名**，登录时存下来的
那一个早已失效，HTTP 直连会一直返回 `40002 操作太过频繁`，于是订单永远查不到。
这里换成「打开已登录的浏览器 → 让页面自己去调接口 → 抓页面收到的响应」，
签名由浏览器页面自己生成，必然有效。
"""
import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from utils.logger_loguru import get_logger

logger = get_logger("OrderBrowser")

TARGET_HOST = "mms.pinduoduo.com"
ORDER_LIST_PAGE = "https://mms.pinduoduo.com/orders/list?tab=0"  # tab=0：待发货
ORDER_LIST_API = "recentOrderList"
# 与 Channel/pinduoduo/pdd_login.py 的启动参数保持一致
LAUNCH_ARGS = ["--disable-gpu", "--no-sandbox", "--disable-dev-shm-usage",
               "--disable-blink-features=AutomationControlled",
               "--disable-notifications", "--disable-web-security",
               "--disable-features=VizDisplayCompositor"]
SHIPPING_STATUS_UNSHIPPED = 0
PAY_STATUS_PAID = 2
LAST_FAILURE = ""   # ""=正常；"login_expired"=登录态过期；其它=异常信息


def _prepare_env() -> None:
    """必须在 import playwright 之前设置好浏览器目录与临时目录（与登录脚本一致）"""
    try:
        from utils.path_utils import get_app_dir

        app_dir = get_app_dir()
        browsers = app_dir / ".browsers"
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = (
            str(browsers) if browsers.exists()
            else os.path.join(os.getenv("LOCALAPPDATA", ""), "ms-playwright"))
        # 系统临时目录不可写时（受限环境），把 TMP/TEMP 指到应用自己的 temp 下
        tmp_dir = app_dir / "temp" / "playwright"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        os.environ["TMP"] = str(tmp_dir)
        os.environ["TEMP"] = str(tmp_dir)
    except Exception as e:
        logger.debug(f"[订单查询] 准备浏览器目录失败: {e}")


def _user_dir(account: str) -> Path:
    """把「平台 user_id / 登录名」映射到登录时用的 user_data 目录

    数据库里 accounts.user_id 是平台的 userId（如 110997513），
    而登录目录用的是 accounts.username（如 13431560467），必须做这层映射，
    否则会误报"未登录"。
    """
    from utils.path_utils import get_app_dir

    base = get_app_dir() / "user_data"
    names = [str(account)]
    try:
        from database import db_manager
        from database.models import Account

        with db_manager.session_scope() as session:
            row = (session.query(Account).filter(Account.user_id == str(account)).first()
                   or session.query(Account).filter(Account.username == str(account)).first())
            if row and row.username:
                names.insert(0, str(row.username))
    except Exception as e:
        logger.debug(f"[订单查询] 解析账号登录目录失败 account={account}: {e}")

    for name in names:
        candidate = base / name
        if candidate.exists():
            return candidate

    # 只有一个登录目录时直接用它（单账号店铺）
    try:
        dirs = [d for d in base.iterdir() if d.is_dir()]
        if len(dirs) == 1:
            logger.info(f"[订单查询] 浏览器兜底：账号 {account} 无目录，改用唯一登录目录 {dirs[0].name}")
            return dirs[0]
    except Exception:
        pass
    return base / names[0]


def _normalize(item: Dict[str, Any]) -> Dict[str, Any]:
    shipping_status = item.get("shipping_status")
    pay_status = item.get("pay_status")
    return {
        "order_sn": item.get("order_sn"),
        "order_status": item.get("order_status"),
        "order_status_str": item.get("order_status_str"),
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
        "pending_shipment": (
            shipping_status == SHIPPING_STATUS_UNSHIPPED and pay_status == PAY_STATUS_PAID
        ),
    }


def _order_day_range(order_sn: str):
    """订单号前缀 261031 -> (2026-10-31 00:00, 2026-11-01 00:00) 的秒级时间戳"""
    from datetime import datetime, timedelta

    try:
        prefix = str(order_sn).split("-")[0]
        if len(prefix) != 6 or not prefix.isdigit():
            return None
        day = datetime.strptime(prefix, "%y%m%d")
        start = int(day.timestamp())
        return start, int((day + timedelta(days=1)).timestamp())
    except Exception:
        return None


def _fetch_sync(account: str, timeout: float,
                order_sn: Optional[str] = None) -> List[Dict[str, Any]]:
    """用已登录的浏览器抓订单（**同步 API**，调用方都在线程池里）

    为什么用 sync 而不是 asyncio.run(async ...)：每次 asyncio.run 都会新建/关闭一个
    事件循环，Playwright 的 Node 驱动在多次切换后会 EPIPE 崩掉（线上 15:08 实测：
    Emitted 'error' event on Socket instance ... code: 'EPIPE'）。
    sync API 一次调用一个驱动，干净得多。
    """
    global LAST_FAILURE
    LAST_FAILURE = ""
    _prepare_env()
    from playwright.sync_api import sync_playwright

    user_data_dir = _user_dir(account)
    if not user_data_dir.exists():
        logger.warning(f"[订单查询] 浏览器兜底：账号 {account} 未登录（无用户目录）")
        return []

    captured: List[Dict[str, Any]] = []
    first_page = {"total": 0, "size": 0}
    last_req: Dict[str, Any] = {}
    current_url = ""

    def on_response(response):
        if ORDER_LIST_API not in response.url:
            return
        try:
            body = response.json()
        except Exception:
            return
        result = body.get("result") or {}
        items = result.get("pageItems") or []
        if items:
            captured.append({"items": items})
            first_page["total"] = int(result.get("totalItemNum") or len(items))
            payload = last_req.get("payload") or {}
            first_page["size"] = int(payload.get("pageSize") or len(items))

    def on_request(request):
        # 顺手抄下页面现算的 anti-content：兜底成功一次，HTTP 直连就能恢复一阵
        try:
            if "pinduoduo.com" not in (request.url or ""):
                return
            headers = request.headers or {}
            value = headers.get("anti-content") or headers.get("anti_content") or ""
            if not value:
                return
            from Channel.pinduoduo import anti_content as _anti

            _anti.store(account, value)
            if ORDER_LIST_API in (request.url or ""):
                import json as _json

                try:
                    last_req["payload"] = _json.loads(request.post_data or "{}")
                except Exception:
                    last_req["payload"] = {}
                last_req["anti"] = value
        except Exception:
            pass

    try:
        with sync_playwright() as p:
            context = p.chromium.launch_persistent_context(
                str(user_data_dir), headless=True, args=LAUNCH_ARGS,
            )
            try:
                page = context.pages[0] if context.pages else context.new_page()
                page.on("response", on_response)
                page.on("request", on_request)
                page.goto(ORDER_LIST_PAGE, wait_until="domcontentloaded",
                          timeout=int(timeout * 1000))
                current_url = getattr(page, "url", "") or ""
                if "login" in current_url or "mobile_login" in current_url:
                    LAST_FAILURE = "login_expired"
                    logger.warning(
                        "[订单查询] 浏览器兜底：登录态已过期（被跳转到登录页），"
                        "请在程序里重新登录该账号")
                    return []
                deadline = time.time() + timeout
                while not captured and time.time() < deadline:
                    page.wait_for_timeout(200)
                if not captured:
                    logger.info(
                        f"[订单查询] 浏览器兜底：{int(timeout)}s 内没抓到订单列表响应"
                        f"（当前页面 {current_url[:60]}）")

                def fetch_more(extra_payload: Dict[str, Any], tag: str) -> int:
                    """在页面里用它的 anti-content 再打一次 recentOrderList"""
                    if not last_req.get("anti"):
                        return 0
                    payload = dict(last_req.get("payload") or {})
                    payload.update(extra_payload)
                    try:
                        body = page.evaluate(
                            """async ({anti, payload}) => {
                                const r = await fetch(
                                    'https://mms.pinduoduo.com/mangkhut/mms/recentOrderList',
                                    {method: 'POST',
                                     headers: {'content-type': 'application/json',
                                               'anti-content': anti},
                                     body: JSON.stringify(payload)});
                                try { return await r.json(); } catch (e) { return null; }
                            }""",
                            {"anti": last_req["anti"], "payload": payload})
                        items = (((body or {}).get("result") or {}).get("pageItems")) or []
                        if items:
                            captured.append({"items": items})
                            logger.info(f"[订单查询] 浏览器兜底：{tag} {len(items)} 笔")
                        return len(items)
                    except Exception as e:
                        logger.debug(f"[订单查询] 浏览器兜底 {tag} 失败: {e}")
                        return 0

                # 第 1 页是**最早**的单（平台按时间升序），客户刚下的单在最后一页
                total, size = first_page["total"], first_page["size"] or 20
                total_pages = max(1, (total + size - 1) // size)
                if total_pages > 1:
                    fetch_more({"pageNumber": total_pages, "pageSize": size},
                               f"补抓末页 {total_pages}/{total_pages}（共 {total} 笔）")

                # 指定了订单号：再按「下单那一天」收窄查一次（几天前的单不在首末页）
                if order_sn:
                    day = _order_day_range(order_sn)
                    if day:
                        fetch_more({"pageNumber": 1, "pageSize": 50,
                                    "groupStartTime": day[0], "groupEndTime": day[1]},
                                   f"按日期补抓 {str(order_sn)[:6]}")
            finally:
                try:
                    context.close()
                except Exception:
                    pass
    except Exception as e:
        logger.warning(f"[订单查询] 浏览器兜底失败: {e}")
        return []

    orders: List[Dict[str, Any]] = []
    for group in captured:
        for item in group["items"]:
            if isinstance(item, dict):
                orders.append(_normalize(item))
    pending = [o for o in orders if o.get("pending_shipment")]
    logger.info(
        f"[订单查询] 浏览器兜底：抓到订单 {len(orders)} 笔，其中待发货 {len(pending)} 笔")
    if not order_sn:
        return pending
    # 指定了订单号：把这一单本身也带回去（哪怕不是待发货，也要能判状态/拿 spec）
    hit = next((o for o in orders if str(o.get("order_sn")) == str(order_sn)), None)
    if hit is None:
        return pending
    logger.info(
        f"[订单查询] 浏览器兜底命中指定订单 order_sn={order_sn} "
        f"待发货={hit.get('pending_shipment')} spec={hit.get('spec')!r}")
    return pending + [hit]


def fetch_pending_orders_via_browser(
    account: str, timeout: float = 20.0, order_sn: Optional[str] = None
) -> List[Dict[str, Any]]:
    """同步入口（供线程池调用）：返回待发货订单；给了 order_sn 就把那一单也带上

    order_sn 用来在「30 天 2000+ 笔」的店铺里定位几天前的那一笔（按日期收窄），
    发货前核对状态、拿 spec 都靠它。
    """
    if not account:
        return []
    from Channel.pinduoduo import browser_gate

    profile = _user_dir(account).name
    try:
        with browser_gate.locked(profile, what=f"订单兜底 {account}"):
            return _fetch_sync(str(account), timeout, order_sn=order_sn)
    except Exception as e:
        logger.warning(f"[订单查询] 浏览器兜底异常: {e}")
        return []
