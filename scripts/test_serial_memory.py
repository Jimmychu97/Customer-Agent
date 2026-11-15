# -*- coding: utf-8 -*-
"""记住客户发过的序列号：别再「明明发了又要一遍」

线上 2026-11-03 15:19：客户先发了序列号 VQ627F3QQH，随后发新订单卡片
261103-479461414531626，机器人又回「麻烦把订单卡片发我…同时把要查的序列号/IMEI」，
客户被要了第二次。

修法：序列号本来就落在 orders 表（= 卡券那张表）的 sn_imei 上，现在
  1) 客户只发订单号时，先查该客户最近用过的序列号；
  2) 查到就写到这张新单上（持久化，重启也记得），并让客户只需回「确认」；
  3) AI 的待办提示里也带上这个序列号，避免 LLM 再问一遍。

用法：python scripts/test_serial_memory.py
"""
import asyncio
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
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
import Channel.pinduoduo.utils.API.gsxunlocking_api as gsx_api  # noqa: E402

SHOP_ID, USER_ID, CUST_UID = "652909334", "ACC1", "3930379866"
GOODS_ID = "328045268438"
SPEC = "特惠激活锁"
SERIAL = "VQ627F3QQH"
OLD_SN = "261031-629040760451626"
NEW_SN = "261103-479461414531626"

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
    tmpdir = tempfile.mkdtemp(prefix="serial_mem_")
    db = DatabaseManager(db_path=os.path.join(tmpdir, "t.db"))
    container.register_singleton(DatabaseManager, instance=db)
    with db.session_scope() as s:
        shop = Shop(channel_id=1, shop_id=SHOP_ID, shop_name="果粉速查")
        s.add(shop)
        s.flush()
        s.add(ProductKnowledge(shop_id=shop.id, goods_id=GOODS_ID,
                               goods_name="苹果gsx验机查询序列号", service_mode=1))
        s.add(GoodsCommit(shop_id=str(shop.id), goods_id=GOODS_ID, sku_id="k1",
                          spec_name=SPEC, server_id=10105, zhenxin_server_id=1014,
                          device_type="apple"))
        # 客户之前那一单：订单号 + 序列号都已经记在库里的
        s.add(Order(shop_id=SHOP_ID, session_id=CUST_UID, sn_imei=SERIAL, coupons="",
                    order_sn=OLD_SN, status=0, service_mode=1))
    return db, tmpdir


def make_context(content):
    return Context.create_pinduoduo_context(
        content=content, msg_id="m", from_uid=CUST_UID, to_uid="cs", nickname="n",
        user_msg_type=ContextType.TEXT, shop_id=SHOP_ID, user_id=USER_ID,
        username="u", channel_type=ChannelType.PINDUODUO)


class Harness:
    def __init__(self):
        self.sent, self.ship_calls, self.gsx_calls, self.reports = [], [], [], []
        self.h = vh.VoucherDetectionHandler()

        async def fake_send(shop_id, user_id, from_uid, text):
            self.sent.append(text)
            return True

        async def fake_report(serial, goods_id, spec, report_data, order_id,
                             shop_id, user_id, from_uid, voucher_success_text="",
                             on_empty_note=""):
            self.reports.append((serial, spec))
            if voucher_success_text:
                self.sent.append(voucher_success_text)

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
        # 平台订单详情：这一单是待发货的验机单（不让它走网络）
        order_lookup.get_order_detail = lambda shop, user, order_sn, **k: {
            "order_sn": order_sn, "pending_shipment": True, "goods_id": GOODS_ID,
            "goods_name": "苹果gsx验机查询序列号", "spec": SPEC,
            "order_status_str": "待发货", "shipping_status": 0, "pay_status": 2}
        order_lookup.is_cooling_down = lambda *a, **k: False
        order_lookup.pending_orders_summary = lambda *a, **k: {"status": "empty", "orders": []}
        order_lookup.common_pending_goods = lambda *a, **k: None

    def all_text(self):
        return "\n".join(self.sent)

    async def send(self, content):
        return await self.h.handle(make_context(content),
                                   {"shop_id": SHOP_ID, "user_id": USER_ID,
                                    "from_uid": CUST_UID, "goods_id": GOODS_ID,
                                    "spec": SPEC})


async def main():
    db, tmpdir = make_db()
    try:
        print("M1 客户只发新订单号：复用已保存序列号，请客户确认后才查询")
        h = Harness()
        await h.send("订单号 %s" % NEW_SN)
        text = h.all_text()
        check("M1 用了客户之前发过的序列号", SERIAL in text, text)
        check("M1 不再说「请把手机序列号/IMEI 发我」",
              "请把手机序列号/IMEI 发我" not in text, text)
        check("M1 确认前不查询", h.gsx_calls == [], h.gsx_calls)
        check("M1 确认前不发报告", h.reports == [], h.reports)
        check("M1 不要求重发序列号，只要求确认", "请把手机序列号/IMEI 发我" not in text
              and "确认" in text, text)
        await h.send("确认")
        check("M1 确认后请求了 GSX 查询（真心 1014）", h.gsx_calls == ["1014"], h.gsx_calls)
        check("M1 确认后报告已发出", h.reports != [], h.reports)
        check("M1 确认后自动发货", h.ship_calls == [NEW_SN], h.ship_calls)

        print("M2 序列号已写回卡券/订单表（持久化，重启也记得）")
        with db.session_scope() as s_:
            row = s_.query(Order).filter(Order.order_sn == NEW_SN).first()
            got = (row.sn_imei if row else None)
        check("M2 orders.sn_imei 已写入该新单", got == SERIAL, got)

        print("M3 新实例 + 新订单号（模拟重启）：仍记得序列号，但须再次确认后查询")
        from Message.handlers.voucher import state as voucher_state
        voucher_state._serial_confirmed.clear()
        voucher_state._serial_confirm_pending.clear()
        voucher_state._ship_confirmed.clear()
        voucher_state._report_sent.clear()
        h2 = Harness()
        third = "261103-111222333444555"
        await h2.send("订单号 %s" % third)
        text2 = h2.all_text()
        check("M3 新实例仍然用上了序列号", SERIAL in text2, text2)
        check("M3 新实例确认前不查询", h2.gsx_calls == [], h2.gsx_calls)
        check("M3 新实例要求确认而非重发序列号", "确认" in text2
              and "请把手机序列号/IMEI 发我" not in text2, text2)
        with db.session_scope() as s_:
            row = s_.query(Order).filter(Order.order_sn == third).first()
            got2 = (row.sn_imei if row else None)
        check("M3 新单也写入了序列号", got2 == SERIAL, got2)

        print("M4 AI 待办提示里也带上序列号（避免 LLM 再问一遍）")
        hint = order_lookup.pending_order_hint(SHOP_ID, USER_ID, CUST_UID)
        check("M4 提示包含序列号", SERIAL in (hint or ""), hint)
    finally:
        try:
            db.engine.dispose()
        except Exception:
            pass
        shutil.rmtree(tmpdir, ignore_errors=True)

    print("\n合计: %d 通过 / %d 失败" % (_results["pass"], _results["fail"]))
    return 0 if _results["fail"] == 0 else 1


sys.exit(asyncio.run(main()))
