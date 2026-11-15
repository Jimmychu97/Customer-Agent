"""ship_order 工具的分支验证（独立加载，绕开 DI 容器）

覆盖：待发货→发货、非待发货→拒绝、核对不到→交给平台、重复调用→跳过、平台拒绝→透出原因
"""
import importlib.util
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# --- 依赖桩：只测本工具的逻辑，不启动 DI / 网络 ---
fake_custom = types.ModuleType("Agent.CustomerAgent.custom")
dec = types.ModuleType("Agent.CustomerAgent.custom.tool_decorator")
dec.agent_tool = lambda **kw: (lambda fn: fn)
fake_custom.tool_decorator = dec


class FakeAPI:
    calls = []
    result = {"success": True, "error_msg": ""}

    def __init__(self, shop_id, user_id):
        self.shop_id, self.user_id = shop_id, user_id

    def ship_without_logistics(self, order_sn):
        FakeAPI.calls.append(order_sn)
        return dict(FakeAPI.result)


order_api_mod = types.ModuleType("Channel.pinduoduo.utils.API.order_api")
order_api_mod.MmsOrderAPI = FakeAPI
logger_mod = types.ModuleType("utils.logger_loguru")
logger_mod.get_logger = lambda *a, **k: types.SimpleNamespace(
    info=lambda *a, **k: None, warning=lambda *a, **k: None,
    error=lambda *a, **k: None, debug=lambda *a, **k: None)

sys.modules.setdefault("Agent", types.ModuleType("Agent"))
sys.modules.setdefault("Agent.CustomerAgent", types.ModuleType("Agent.CustomerAgent"))
sys.modules["Agent.CustomerAgent.custom"] = fake_custom
sys.modules["Agent.CustomerAgent.custom.tool_decorator"] = dec
sys.modules["Channel.pinduoduo.utils.API.order_api"] = order_api_mod
sys.modules["utils.logger_loguru"] = logger_mod

spec = importlib.util.spec_from_file_location(
    "ship_order_under_test", ROOT / "Agent" / "CustomerAgent" / "tools" / "ship_order.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)

failures = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{extra}]" if not cond else ""))
    if not cond:
        failures.append(name)


def install(detail):
    FakeAPI.calls = []
    FakeAPI.result = {"success": True, "error_msg": ""}
    fake_lookup = types.ModuleType("core.order_lookup")
    fake_lookup.get_order_detail = lambda *a, **k: detail
    sys.modules["core.order_lookup"] = fake_lookup
    tool._shipped_at.clear()


ORD = "261103-498209984820353"


def call(order_sn=ORD):
    return tool.ship_order(tool.ShipOrderParams(
        shop_id="976219636", user_id="15521621375", order_sn=order_sn))


# 1) 待发货 → 发货，并把规格带回来
install({"pending_shipment": True, "spec": "全面验机+人工分析",
         "goods_id": "969745075865", "order_status_str": "待发货"})
text = call()
check("待发货→真的调了发货接口", FakeAPI.calls == [ORD], FakeAPI.calls)
check("成功文案带规格", "全面验机+人工分析" in text, text)

# 2) 刚发过货 → 不重复打接口
text = call()
check("重复调用不再打接口", FakeAPI.calls == [ORD], FakeAPI.calls)
check("重复调用有明确文案", "无需重复发货" in text, text)

# 3) 明确不是待发货 → 拒绝
install({"pending_shipment": False, "order_status_str": "已发货"})
text = call()
check("非待发货→不发接口", FakeAPI.calls == [], FakeAPI.calls)
check("拒绝文案含状态", "不是待发货状态" in text and "已发货" in text, text)

# 4) 读不到商品类型（风控/查不到）→ 绝不发货（盲目发货就是 15:33 那次事故）
install(None)
text = call()
check("核对不到→不发货", FakeAPI.calls == [], FakeAPI.calls)
check("核对不到→说明读不到商品类型", "商品类型" in text and "未发货" in text, text)

# 5) 订单没有商品类型 → 也不发货
install({"pending_shipment": True, "goods_id": None, "spec": "",
         "order_status_str": "待发货"})
text = call()
check("没有商品类型→不发货", FakeAPI.calls == [], FakeAPI.calls)
check("没有商品类型→明确告知", "商品类型" in text, text)

# 6) 平台拒绝 → 透出平台原因
install({"pending_shipment": True, "goods_id": "969745075865", "spec": "特惠激活锁",
         "order_status_str": "待发货"})
FakeAPI.result = {"success": False, "error_msg": "该订单已发货"}
text = call()
check("平台拒绝→失败文案", "发货失败" in text and "已发货" in text, text)

print("\n" + ("全部通过" if not failures else f"失败 {len(failures)} 项: {failures}"))
sys.exit(1 if failures else 0)
