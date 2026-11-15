# -*- coding: utf-8 -*-
"""按订单实际套餐执行查询和发货的回归脚本。

规则：
  1. 有订单时，查询项目只能以平台订单的 goods_id + spec 为准；
  2. 同一序列号可用于不同查询项目，例如激活锁与全面验机，二者各自查询；
  3. 订单状态不是「待发货」时，仍可按订单套餐查询；但客户确认后绝不发货；
  4. 已核对为待发货时，先查询正确套餐，再等待客户确认后发货。

用法：python scripts/test_serial_first_flow.py
"""
import asyncio
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["AGENT_SERIAL_FIRST"] = "1"      # 本文件专测新流程
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ.setdefault("LOG_FILE", "logs/test.log")
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import loguru  # noqa: E402

_o = loguru.logger.add
loguru.logger.add = lambda *a, **k: (k.__setitem__("enqueue", False), _o(*a, **k))[1]

from database.db_manager import DatabaseManager  # noqa: E402
from database.models import GoodsCommit, Order, ProductKnowledge, Shop  # noqa: E402
from core.di_container import container  # noqa: E402
from core import order_lookup  # noqa: E402
from bridge.context import Context, ContextType, ChannelType  # noqa: E402
from Message.handlers import voucher_handler as vh  # noqa: E402
from Message.handlers.voucher import handler as voucher_handler_module  # noqa: E402
from Message.handlers.voucher import state as voucher_state  # noqa: E402
import Channel.pinduoduo.utils.API.gsxunlocking_api as gsx_api  # noqa: E402

SHOP_ID, USER_ID, CUST_UID = "652909334", "ACC1", "3930379866"
GOODS_ID = "328045268438"
SPEC = "特惠激活锁"
FULL_SPEC = "全面验机"
SERIAL = "VQ627F3QQH"
ORDER_SN = "261103-479461414531626"
FULL_ORDER_SN = "261103-479461414531627"

_results = {"pass": 0, "fail": 0}
tempfile.tempdir = os.path.join(str(ROOT), "temp")
os.makedirs(tempfile.tempdir, exist_ok=True)


def check(name, ok, detail=""):
    if ok:
        _results["pass"] += 1
        print("  [PASS] %s" % name)
    else:
        _results["fail"] += 1
        print("  [FAIL] %s | %r" % (name, detail))


def make_db():
    tmpdir = tempfile.mkdtemp(prefix="serial_first_")
    db = DatabaseManager(db_path=os.path.join(tmpdir, "t.db"))
    container.register_singleton(DatabaseManager, instance=db)
    with db.session_scope() as s:
        shop = Shop(channel_id=1, shop_id=SHOP_ID, shop_name="果粉速查")
        s.add(shop)
        s.flush()
        s.add(ProductKnowledge(shop_id=shop.id, goods_id=GOODS_ID,
                               goods_name="苹果gsx验机查询序列号", service_mode=2))
        s.add(GoodsCommit(shop_id=str(shop.id), goods_id=GOODS_ID, sku_id="k1",
                          spec_name=SPEC, server_id=10105, zhenxin_server_id=1014,
                          device_type="apple"))
        s.add(GoodsCommit(shop_id=str(shop.id), goods_id=GOODS_ID, sku_id="k2",
                          spec_name=FULL_SPEC, server_id=10106, zhenxin_server_id=1032,
                          device_type="apple"))
    return db, tmpdir


_msg_seq = {"n": 0}


def _next_msg_id() -> str:
    _msg_seq["n"] += 1
    return "m%d" % _msg_seq["n"]


def make_context(content):
    return Context.create_pinduoduo_context(
        content=content, msg_id=_next_msg_id(), from_uid=CUST_UID, to_uid="cs", nickname="n",
        user_msg_type=ContextType.TEXT, shop_id=SHOP_ID, user_id=USER_ID,
        username="u", channel_type=ChannelType.PINDUODUO)


class Harness:
    """平台 detail 可切换；记录 GSX 查询与发货调用"""

    def __init__(self, detail):
        self.sent, self.ship_calls, self.gsx_calls, self.reports = [], [], [], []
        self.detail = detail
        self.h = vh.VoucherDetectionHandler()

        async def fake_send(shop_id, user_id, from_uid, text):
            self.sent.append(text)
            return True

        async def fake_report(serial, goods_id, spec, report_data, order_id,
                             shop_id, user_id, from_uid, voucher_success_text="",
                             on_empty_note=""):
            self.reports.append((serial, spec))
            self.h._mark_report_sent(
                shop_id, from_uid, serial, self.h._query_type_key(goods_id, spec))
            if voucher_success_text:
                self.sent.append(voucher_success_text)
            if on_empty_note:
                self.sent.append(on_empty_note)

        def fake_ship(order_sn, shop_id, user_id):
            self.ship_calls.append(order_sn)
            return {"success": True, "result_code": 100}

        self.h._send = fake_send
        self.h._record_message = lambda *a, **k: None
        self.h._ship_via_platform = fake_ship
        self.h._query_gsxunlocking_and_send = fake_report
        self.h._query_gsx_and_send = fake_report
        gsx_api.query_gsxunlocking = lambda sn, srv: (
            self.gsx_calls.append(srv), {"success": True, "result": "报告内容"})[1]
        order_lookup.get_order_detail = lambda shop, user, order_sn, **k: self.detail
        order_lookup.is_cooling_down = lambda *a, **k: False
        order_lookup.pending_orders_summary = lambda *a, **k: {"status": "empty", "orders": []}
        order_lookup.common_pending_goods = lambda *a, **k: None

    def all_text(self):
        return "\n".join(self.sent)

    async def send(self, content, goods=True, order_sn=None):
        meta = {"shop_id": SHOP_ID, "user_id": USER_ID, "from_uid": CUST_UID}
        if goods:
            meta["goods_id"] = GOODS_ID
            meta["spec"] = SPEC
        if order_sn:
            meta["order_id"] = order_sn
        return await self.h.handle(make_context(content), meta)


PENDING = {"order_sn": ORDER_SN, "pending_shipment": True, "goods_id": GOODS_ID,
           "goods_name": "苹果gsx验机查询序列号", "spec": SPEC,
           "order_status_str": "待发货", "shipping_status": 0, "pay_status": 2}


async def main():
    db, tmpdir = make_db()

    def clear_orders():
        with db.session_scope() as s_:
            s_.query(Order).delete()
        # 每个场景独立：报告/确认去重是运行期状态，不能泄漏到下一个用例。
        voucher_state._report_sent.clear()
        voucher_state._serial_confirmed.clear()
        voucher_state._serial_confirm_pending.clear()
        voucher_state._ship_confirmed.clear()
        voucher_handler_module._recent_handled.clear()
    try:
        clear_orders()
        print("P1 先发序列号：先确认设备；再发待发货订单：按订单套餐查询并等待发货确认")
        h = Harness(PENDING)
        await h.send("序列号 %s" % SERIAL)
        check("P1 单独序列号不查询", h.gsx_calls == [], h.gsx_calls)
        check("P1 单独序列号要求确认", "确认" in h.all_text(), h.all_text())
        await h.send("确认", goods=False)
        await h.send("订单号 %s" % ORDER_SN, order_sn=ORDER_SN)
        text = h.all_text()
        check("P1 请求了激活锁查询（真心 1014）", h.gsx_calls == ["1014"], h.gsx_calls)
        check("P1 报告已发给客户", h.reports == [(SERIAL, SPEC)], h.reports)
        check("P1 查询开始时立即提示等待", "正在查询，请稍等" in text, text)
        check("P1 订单到达后自动发货", h.ship_calls == [ORDER_SN], h.ship_calls)
        check("P1 不再发送第二次订单发货确认", "请核对本次查询信息" not in text, text)
        with db.session_scope() as s:
            row = s.query(Order).filter(Order.order_sn == ORDER_SN).first()
            state = ((row.status, row.query_key) if row else None)
        check("P1 订单按激活锁项目落库", state is not None and SPEC in state[1], state)

        clear_orders()
        print("P2 同一序列号 + 另一笔全面验机订单：必须查询全面验机，不受激活锁报告去重影响")
        full_pending = dict(PENDING, order_sn=FULL_ORDER_SN, spec=FULL_SPEC)
        h = Harness(PENDING)
        await h.send("序列号 %s" % SERIAL)
        await h.send("确认", goods=False)
        await h.send("订单号 %s" % ORDER_SN, order_sn=ORDER_SN)
        h.detail = full_pending
        await h.send("订单号 %s" % FULL_ORDER_SN, order_sn=FULL_ORDER_SN)
        check("P2 两个套餐分别查询", h.gsx_calls == ["1014", "1032"], h.gsx_calls)
        check("P2 全面验机报告单独发送", h.reports == [(SERIAL, SPEC), (SERIAL, FULL_SPEC)], h.reports)
        check("P2 两笔订单均自动发货", h.ship_calls == [ORDER_SN, FULL_ORDER_SN], h.ship_calls)
        with db.session_scope() as s:
            rows = s.query(Order).filter(Order.sn_imei == SERIAL).all()
            keys = {r.query_key for r in rows if r.query_key}
        check("P2 同一序列号按套餐保留两条订单", len(keys) == 2, keys)

        clear_orders()
        print("P3 只有序列号：保存并要求确认，绝不查询或发货")
        h = Harness(PENDING)
        await h.send("序列号 %s" % SERIAL)
        check("P3 没有请求 GSX", h.gsx_calls == [], h.gsx_calls)
        check("P3 没有发送报告", h.reports == [], h.reports)
        check("P3 没有发货", h.ship_calls == [], h.ship_calls)
        check("P3 要求确认并提醒发订单卡片", "确认" in h.all_text() and "订单卡片" in h.all_text(), h.all_text())

        clear_orders()
        print("P4 只有订单：提示补序列号，不发货、不查询")
        h = Harness(PENDING)
        await h.send("订单号 %s" % ORDER_SN, order_sn=ORDER_SN)
        check("P4 没有查 GSX", h.gsx_calls == [], h.gsx_calls)
        check("P4 没有发货", h.ship_calls == [], h.ship_calls)
        check("P4 要序列号", "序列号" in h.all_text() or "IMEI" in h.all_text(), h.all_text())

        clear_orders()
        print("P5 序列号和订单同时到达：先确认序列号，再按订单卡套餐查询，不发货")
        h = Harness(None)
        await h.send("序列号 %s 订单号 %s" % (SERIAL, ORDER_SN), order_sn=ORDER_SN)
        check("P5 确认前不请求 GSX", h.gsx_calls == [], h.gsx_calls)
        await h.send("确认", goods=False)
        check("P5 确认后按已知套餐请求 GSX", h.gsx_calls == ["1014"], h.gsx_calls)
        check("P5 没有发货", h.ship_calls == [], h.ship_calls)
        check("P5 已提示订单确认", "确认" in h.all_text(), h.all_text())

        clear_orders()
        print("P6 订单待收货：可查询正确套餐，但确认发货时必须拒绝")
        shipped = dict(PENDING, pending_shipment=False, order_status_str="已发货，待收货")
        h = Harness(shipped)
        await h.send("序列号 %s 订单号 %s" % (SERIAL, ORDER_SN), order_sn=ORDER_SN)
        await h.send("确认", goods=False)
        check("P6 仍请求正确套餐的 GSX", h.gsx_calls == ["1014"], h.gsx_calls)
        check("P6 确认前没有发货", h.ship_calls == [], h.ship_calls)
        await h.send("确认", goods=False)
        check("P6 确认后仍不发货", h.ship_calls == [], h.ship_calls)
        check("P6 告知服务已使用并要求重新下单",
              "服务已使用" in h.all_text() and "重新下单" in h.all_text(), h.all_text())
    finally:
        try:
            db.engine.dispose()
        except Exception:
            pass
        shutil.rmtree(tmpdir, ignore_errors=True)

    print("\n合计: %d 通过 / %d 失败" % (_results["pass"], _results["fail"]))
    return 0 if _results["fail"] == 0 else 1


sys.exit(asyncio.run(main()))
