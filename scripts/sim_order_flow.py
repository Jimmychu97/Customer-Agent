# -*- coding: utf-8 -*-
"""按线上真实订单回放一次完整链路（不发任何请求，全部平台 I/O 用假实现）

回放对象取自 logs/app.log 里 2026-11-03 11:04~11:07 那一单（真实跑通过的）：
    店铺 652909334 / 客户 2323409908369
    订单 261103-162665664910657，商品 328045268438（4 个规格），
    规格「全面验机报告+人工解析」-> 苹果真心 1032
    序列号 FNR6VYPK9H

线上那一单当时是这么走的（也是「每次都不行」的根因）：
    11:06:08/10 按订单号查详情 → 40002 操作太过频繁（2 次重试全废）
    11:06:10    「验机商品没拿到规格，先不发货」  ← spec 丢了，卡住
    11:06:42    ship_order 工具：「发货跳过: 订单不在待发货状态」
    11:07:04    靠下一轮平台待发货单才补回 spec，11:07:51 才发货成功

本脚本把同一单再跑一遍，验证现在的逻辑：
    recentOrderList 40002 → 浏览器兜底拿回「待发货 + spec」→ 客户确认 → 发货 → 出报告 → 订单落 4

用法：python scripts/sim_order_flow.py        # 退出码 0 = 这一单能正常跑完
"""
import asyncio
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ.setdefault("LOG_FILE", "logs/sim_order.log")
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import loguru  # noqa: E402

_add = loguru.logger.add
loguru.logger.add = lambda *a, **k: (k.__setitem__("enqueue", False), _add(*a, **k))[1]

from database.db_manager import DatabaseManager  # noqa: E402
from database.models import GoodsCommit, Order, ProductKnowledge, Shop  # noqa: E402
from core.di_container import container  # noqa: E402
from core import order_lookup  # noqa: E402
from bridge.context import Context, ContextType, ChannelType  # noqa: E402
from Message.handlers import voucher_handler as vh  # noqa: E402
from Channel.pinduoduo.utils.API import order_api as oa  # noqa: E402
import Channel.pinduoduo.utils.API.gsxunlocking_api as gsx_api  # noqa: E402

# ---- 回放数据（都来自线上日志那一单）----
SHOP_ID, USER_ID, CUST_UID = "652909334", "ACC1", "2323409908369"
GOODS_ID = "328045268438"
SPEC = "全面验机报告+人工解析"
ORDER_SN = "261103-162665664910657"
SERIAL = "FNR6VYPK9H"
ZHENXIN_SID = "1032"

steps = []
failures = []


def step(name, ok, detail=""):
    steps.append((name, ok))
    mark = "OK  " if ok else "FAIL"
    print(f"  [{mark}] {name}" + (f" | {detail}" if not ok else ""))
    if not ok:
        failures.append(name)


def now():
    return time.strftime("%H:%M:%S")


def make_db():
    # 临时库统一放 temp/ 下，别在项目根堆 sim_order_xxx 目录
    tempfile.tempdir = os.path.join(str(ROOT), "temp")
    os.makedirs(tempfile.tempdir, exist_ok=True)
    tmpdir = tempfile.mkdtemp(prefix="sim_order_")
    db = DatabaseManager(db_path=os.path.join(tmpdir, "t.db"))
    container.register_singleton(DatabaseManager, instance=db)
    with db.session_scope() as s:
        shop = Shop(channel_id=1, shop_id=SHOP_ID, shop_name="果粉速查")
        s.add(shop)
        s.flush()
        s.add(ProductKnowledge(shop_id=shop.id, goods_id=GOODS_ID,
                               goods_name="苹果gsx验机查询序列号", service_mode=1))
        # 线上这一单的 4 个规格，客户买的是「全面验机报告+人工解析」
        for spec_name in ("Iphone苹果验机+人工验证", "全面验机+人工分析",
                          SPEC, "特惠激活锁"):
            s.add(GoodsCommit(shop_id=str(shop.id), goods_id=GOODS_ID,
                              sku_id="k-" + spec_name, spec_name=spec_name,
                              server_id=10112, zhenxin_server_id=int(ZHENXIN_SID),
                              device_type="apple"))
    return db, tmpdir


def make_context(content, ctype=ContextType.TEXT):
    return Context.create_pinduoduo_context(
        content=content, msg_id="m", from_uid=CUST_UID, to_uid="cs", nickname="n",
        user_msg_type=ctype, shop_id=SHOP_ID, user_id=USER_ID, username="u",
        channel_type=ChannelType.PINDUODUO)


class Platform40002:
    """平台一直回 40002（线上 11:06 / 13:05 / 13:21 都是这个）"""

    recent_calls = 0

    def __init__(self, shop_id, user_id):
        self.shop_id, self.user_id = shop_id, user_id

    def list_orders(self, **kw):
        Platform40002.recent_calls += 1
        return {"success": False, "total": 0, "orders": [],
                "error_msg": "操作太过频繁，请稍后再试！"}

    def list_orders_paged(self, **kw):
        Platform40002.recent_calls += 1
        return {"success": False, "orders": [], "pages": [], "partial": False,
                "error_msg": "40002 操作太过频繁，请稍后再试！"}

    def list_merge_shipping_orders(self, page_no=1):
        return {"success": True, "total": 0, "orders": [], "error_msg": ""}

    def list_pending_shipment_orders(self, page_num=1, page_size=20):
        return {"success": True, "total": 0, "orders": [], "scanned": 0, "error_msg": ""}

    def get_order_by_sn(self, order_sn, begin_days=30):
        return {"success": False, "order": None,
                "error_msg": "40002 操作太过频繁，请稍后再试！"}


async def main():
    db, tmpdir = make_db()
    handler = vh.VoucherDetectionHandler()
    sent, ship_calls, gsx_calls, reports = [], [], [], []

    async def fake_send(shop_id, user_id, from_uid, text):
        sent.append(text)
        return True

    async def fake_report(serial, goods_id, spec, report_data, order_id,
                          shop_id, user_id, from_uid, voucher_success_text="",
                          on_empty_note=""):
        reports.append((serial, spec, report_data))
        if voucher_success_text:
            sent.append(voucher_success_text)

    def fake_ship(order_sn, shop_id, user_id):
        ship_calls.append(order_sn)
        return {"success": True, "result_code": 100}

    handler._send = fake_send
    handler._record_message = lambda *a, **k: None
    handler._ship_via_platform = fake_ship
    handler._query_gsxunlocking_and_send = fake_report
    handler._query_gsx_and_send = fake_report
    gsx_api.query_gsxunlocking = lambda sn, srv: (
        gsx_calls.append(srv), {"success": True, "result": "线上同款报告内容"})[1]

    # 平台：HTTP 全 40002；浏览器兜底抄到这一单（状态+规格都在）
    oa.MmsOrderAPI = Platform40002
    order_lookup._fetch_orders_via_browser = lambda account, order_sn=None: [{
        "order_sn": ORDER_SN, "goods_id": GOODS_ID,
        "goods_name": "苹果gsx验机查询序列号", "spec": SPEC,
        "shipping_status": 0, "pay_status": 2, "pending_shipment": True}]
    order_lookup._DETAIL_RETRY_DELAYS = (0.0, 0.0)
    order_lookup.clear_cache()
    os.environ["ORDER_BROWSER_FALLBACK"] = "1"

    # 会话里已有这一单（等价于客户把订单卡片推进了聊天）
    with db.session_scope() as s:
        s.add(Order(shop_id=SHOP_ID, session_id=CUST_UID, sn_imei="", coupons="",
                    order_sn=ORDER_SN, status=0, service_mode=1))

    print(f"\n===== 回放 {ORDER_SN}（{now()}）=====")
    try:
        print(f"\n[{now()}] 1) 客户只发序列号：{SERIAL}（记录后先要求确认，不查询）")
        await handler.handle(make_context("序列号 %s" % SERIAL),
                              {"shop_id": SHOP_ID, "user_id": USER_ID,
                               "from_uid": CUST_UID, "goods_id": GOODS_ID, "spec": SPEC})
        step("只有序列号时不查询", gsx_calls == [], gsx_calls)
        step("只有序列号时不发货", ship_calls == [], ship_calls)

        print(f"\n[{now()}] 2) 客户确认序列号：等待订单卡片")
        await handler.handle(make_context("确认"),
                              {"shop_id": SHOP_ID, "user_id": USER_ID, "from_uid": CUST_UID})
        step("确认序列号后仍未查询", reports == [], reports)

        print(f"\n[{now()}] 3) 客户发订单卡片：{ORDER_SN}（按订单套餐查询并自动发货）")
        await handler.handle(make_context("订单号 %s" % ORDER_SN),
                              {"shop_id": SHOP_ID, "user_id": USER_ID,
                               "from_uid": CUST_UID, "goods_id": GOODS_ID, "spec": SPEC,
                               "order_id": ORDER_SN})
        step("订单到达后请求了 GSX 查询（真心 %s）" % ZHENXIN_SID,
             gsx_calls == [ZHENXIN_SID], gsx_calls)
        step("订单到达后报告已发给客户", reports != [], reports)
        step("订单到达后自动发货", ship_calls == [ORDER_SN], ship_calls)
        with db.session_scope() as s:
            rows = s.query(Order).filter(Order.order_sn == ORDER_SN).all()
            states = [(r.id, r.status, bool(r.shipped_at)) for r in rows]
        step("订单落发货完成状态(4) 并记 shipped_at",
             any(st[1] == 4 and st[2] for st in states), states)
    finally:
        os.environ["ORDER_BROWSER_FALLBACK"] = "0"
        order_lookup.clear_cache()
        try:
            db.engine.dispose()      # 不释放 SQLite 连接的话 Windows 删不掉临时库
        except Exception:
            pass
        try:
            import shutil
            shutil.rmtree(tmpdir, ignore_errors=True)
        except Exception:
            pass

    ok = sum(1 for _, passed in steps if passed)
    print(f"\n回放结果: {ok}/{len(steps)} 步通过"
          + ("" if not failures else f"，失败: {failures}"))
    return 0 if not failures else 1


sys.exit(asyncio.run(main()))
