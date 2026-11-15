"""
订单无物流发货工具

对指定订单执行无物流（虚拟商品）发货。发货不可回滚，所以先按订单号核对平台订单：
- 核对到「不是待发货」→ 绝不调发货接口；
- 核对不到（接口 40002 风控 / 订单不在最近 30 天）→ 只当「无法核对」，交给平台判定，
  平台侧本身就会拒绝非待发货的单。

为什么不拿「合并发货页」（mergeShipping/newOrderList）当依据：该接口只含「可合并发货」
的单，线上实测恒为空（2026-11-03 日志 15 次调用全部 原始=0 待发货=0），用它当唯一依据
会把每一笔订单都判成「不在待发货状态」→ 付了钱的单永远发不了货、报告永远出不来。

商品类型（goods_id/goods_name/spec）**发货接口不返回**（orderShipResultList 里只有
orderSn/shippingResultCode/shippingResultMsg/warningInfo），只能从订单列表/详情里取；
这里把核对到的规格一并写日志，报告出不来时能一眼看出是哪一环丢了 spec。
"""
import time
from typing import Optional, Union

from pydantic import BaseModel, Field

from Agent.CustomerAgent.custom.tool_decorator import agent_tool
from Channel.pinduoduo.utils.API.order_api import MmsOrderAPI
from utils.logger_loguru import get_logger

logger = get_logger("ShipOrderTool")

# 同一进程里发过货的订单号短时间内不再打接口：LLM 会把同一个 ship_order 连发两次
_SHIPPED_TTL = 600.0
_SHIPPED_MAX = 200
_shipped_at: dict = {}


def _recently_shipped(order_sn: str) -> bool:
    ts = _shipped_at.get(order_sn)
    return bool(ts) and time.time() - ts < _SHIPPED_TTL


def _mark_shipped(order_sn: str) -> None:
    if len(_shipped_at) > _SHIPPED_MAX:
        cutoff = time.time() - _SHIPPED_TTL
        for key, ts in list(_shipped_at.items()):
            if ts < cutoff:
                _shipped_at.pop(key, None)
    _shipped_at[order_sn] = time.time()


class ShipOrderParams(BaseModel):
    """无物流发货参数"""
    shop_id: Optional[Union[str, int]] = Field(default=None, description="店铺ID")
    user_id: Optional[Union[str, int]] = Field(default=None, description="用户ID（账号ID）")
    order_sn: str = Field(..., description="订单号，如 261028-296296138371626")


@agent_tool(
    name="ship_order",
    description="对指定订单执行无物流发货（虚拟商品）",
    param_model=ShipOrderParams,
)
def ship_order(params: ShipOrderParams) -> str:
    """
    对指定订单执行无物流（虚拟商品）发货。

    Args:
        params: ShipOrderParams，包含 shop_id, user_id, order_sn

    Returns:
        str: 中文结果文案，成功为发货成功提示，失败为失败原因
    """
    try:
        if not all([params.shop_id, params.user_id, params.order_sn]):
            logger.error(
                f"发货失败: 缺少必要参数 (shop_id={params.shop_id}, "
                f"user_id={params.user_id}, order_sn={params.order_sn})"
            )
            return "发货失败：缺少必要参数（shop_id / user_id / order_sn）"

        order_sn = str(params.order_sn)

        if _recently_shipped(order_sn):
            logger.info(f"发货跳过: 该订单刚发过货，不再重复调用 order_sn={order_sn}")
            return f"订单 {order_sn} 刚刚已发货成功，无需重复发货"

        api = MmsOrderAPI(str(params.shop_id), str(params.user_id))

        # 商品类型只能从「发货功能」读取（这一单在平台上的 goods_id / spec）。
        # 读不到就绝不发货：线上 2026-11-03 15:33 盲目发货，商品类型为空、也没查 GSX，
        # 客户只收到「发货成功」却没有报告。
        from core.order_lookup import get_order_detail

        detail = get_order_detail(params.shop_id, params.user_id, order_sn)
        if detail is None:
            logger.warning(f"发货拒绝: 读不到订单参数（无法确定商品类型）order_sn={order_sn}")
            return (f"未发货：订单 {order_sn} 暂时核对不到（接口风控），"
                    f"读不到商品类型就不能发货，稍后再试")
        if not detail.get("pending_shipment"):
            state = (detail.get("order_status_str")
                     or f"shipping_status={detail.get('shipping_status')} "
                        f"pay_status={detail.get('pay_status')}")
            logger.warning(f"发货跳过: 订单不是待发货状态 order_sn={order_sn} 状态={state}")
            return f"订单 {order_sn} 当前不是待发货状态（{state}），未发货"
        goods_id = detail.get("goods_id")
        spec = str(detail.get("spec") or "")
        if not goods_id:
            logger.warning(f"发货拒绝: 订单没有商品类型 order_sn={order_sn}")
            return f"未发货：订单 {order_sn} 没读到商品类型，避免发错货"
        logger.info(
            f"发货前读取商品类型 order_sn={order_sn} goods_id={goods_id} spec={spec!r}")

        result = api.ship_without_logistics(order_sn)
        if result.get("success"):
            _mark_shipped(order_sn)
            logger.info(f"无物流发货成功 order_sn={order_sn} goods_id={goods_id} spec={spec!r}")
            return (f"订单 {order_sn} 无物流发货成功"
                    + (f"，商品：{spec}" if spec else f"，商品ID：{goods_id}"))

        error_msg = result.get("error_msg") or "未知错误"
        logger.error(f"无物流发货失败 order_sn={order_sn}: {error_msg}")
        return f"订单 {order_sn} 发货失败：{error_msg}"

    except Exception as e:
        logger.error(f"无物流发货异常 order_sn={params.order_sn}: {str(e)}")
        return f"无物流发货异常: {str(e)}"
