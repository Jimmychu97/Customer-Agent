"""跨消息状态的薄封装（等确认 / 报告去重 / 发货确认）。"""
from .state import _REPORT_DEDUP_TTL
from .state import _SHIP_CONFIRMED_TTL
from .state import _SN_CONFIRM_MIGRATE_TTL
from .state import _SN_CONFIRMED_TTL
from .state import _SN_CONFIRM_TTL
from .state import _report_sent
from .state import _report_sent_guard
from .state import _serial_confirm_guard
from .state import _serial_confirm_pending
from .state import _serial_confirmed
from .state import _ship_confirm_guard
from .state import _ship_confirmed
from .state import _sn_key
from typing import Any
from typing import Dict
from typing import Optional
import time


class StateMixin:
    @staticmethod
    def _serial_state_key(shop_id: str, from_uid: str, sn: str, query_key: str = "") -> str:
        return f"{_sn_key(shop_id, from_uid)}:{sn}:{query_key or '_default'}"

    def _serial_needs_confirm(self, shop_id: str, from_uid: str, sn: str,
                              query_key: str = "") -> bool:
        """该会话是否还需要确认序列号。

        同一客户在一次查询会话内可能先发序列号、再发 IMEI，订单卡又带出另一种
        设备标识。这些值可能都是同一台设备的不同标识，确认一次即可，不应因
        sn 文本变化再次弹确认卡片。
        """
        if not sn:
            return False
        key = self._serial_state_key(shop_id, from_uid, sn, query_key)
        default_key = self._serial_state_key(shop_id, from_uid, sn)
        now = time.time()
        session_prefix = f"{_sn_key(shop_id, from_uid)}:"
        with _serial_confirm_guard:
            record = _serial_confirmed.get(key) or _serial_confirmed.get(default_key)
            if record:
                if now - float(record.get("ts") or 0) <= _SN_CONFIRMED_TTL:
                    return False
                _serial_confirmed.pop(key, None)

            # 同一会话刚刚确认过另一个设备标识（序列号 <-> IMEI）：直接把确认状态迁移到
            # 当前这个，避免序列号与 IMEI 来回切换时重复询问客户。
            # 窗口必须很短（_SN_CONFIRM_MIGRATE_TTL）：迁移等于替客户确认了一台他还没
            # 确认过的设备。2026-11-09 09:24 的客户确认了新序列号 J2YJNXKXPC，7 分钟后
            # 订单卡把旧序列号 GJH93P43GH 带出来，这条迁移就把它当「已确认」直接放行
            # 去查验机 —— 于是查的是 11/05 查过的旧机器。迁移必须留日志，便于追。
            for confirmed_key, confirmed in list(_serial_confirmed.items()):
                if not confirmed_key.startswith(session_prefix):
                    continue
                if now - float(confirmed.get("ts") or 0) <= _SN_CONFIRM_MIGRATE_TTL:
                    self.logger.info(
                        f"[核销] 序列号确认状态迁移 sn={sn} <- 本会话已确认项 {confirmed_key}，"
                        f"窗口 {_SN_CONFIRM_MIGRATE_TTL:g}s")
                    _serial_confirmed[key] = {"ts": now}
                    return False
                _serial_confirmed.pop(confirmed_key, None)
        return True

    def _mark_serial_confirmed(self, shop_id: str, from_uid: str, sn: str,
                               query_key: str = "") -> None:
        if not sn:
            return
        with _serial_confirm_guard:
            _serial_confirmed[self._serial_state_key(shop_id, from_uid, sn, query_key)] = {
                "ts": time.time()
            }

    def _report_recently_sent(self, shop_id: str, from_uid: str, sn: str,
                              query_key: str = "") -> bool:
        """同一客户、同一设备、同一查询项目在 TTL 内只发一次报告。"""
        if not sn:
            return False
        key = self._serial_state_key(shop_id, from_uid, sn, query_key)
        now = time.time()
        with _report_sent_guard:
            record = _report_sent.get(key)
            if not record:
                return False
            if now - float(record.get("ts") or 0) > _REPORT_DEDUP_TTL:
                _report_sent.pop(key, None)
                return False
            return True

    def _mark_report_sent(self, shop_id: str, from_uid: str, sn: str,
                          query_key: str = "") -> None:
        if not sn:
            return
        with _report_sent_guard:
            _report_sent[self._serial_state_key(shop_id, from_uid, sn, query_key)] = {
                "ts": time.time()
            }

    def _clear_report_sent(self, shop_id: str, from_uid: str, sn: str,
                           query_key: str = "") -> None:
        with _report_sent_guard:
            _report_sent.pop(self._serial_state_key(shop_id, from_uid, sn, query_key), None)

    def _set_confirm_pending(self, shop_id: str, from_uid: str, **info: Any) -> None:
        record = dict(info)
        record["ts"] = time.time()
        with _serial_confirm_guard:
            _serial_confirm_pending[_sn_key(shop_id, from_uid)] = record

    def _pop_confirm_pending(self, shop_id: str, from_uid: str) -> Optional[Dict[str, Any]]:
        key = _sn_key(shop_id, from_uid)
        with _serial_confirm_guard:
            record = _serial_confirm_pending.pop(key, None)
        if not record:
            return None
        if time.time() - float(record.get("ts") or 0) > _SN_CONFIRM_TTL:
            return None
        return record

    def _peek_confirm_pending(self, shop_id: str, from_uid: str) -> Optional[Dict[str, Any]]:
        key = _sn_key(shop_id, from_uid)
        with _serial_confirm_guard:
            record = _serial_confirm_pending.get(key)
            if not record:
                return None
            if time.time() - float(record.get("ts") or 0) > _SN_CONFIRM_TTL:
                _serial_confirm_pending.pop(key, None)
                return None
            return dict(record)

    def _mark_ship_confirmed(self, shop_id: str, from_uid: str, sn: str, order_sn: str) -> None:
        with _ship_confirm_guard:
            _ship_confirmed[f"{shop_id}:{from_uid}:{sn}:{order_sn}"] = {"ts": time.time()}

    def _ship_needs_confirm(self, shop_id: str, from_uid: str, sn: str, order_sn: str) -> bool:
        """这次发货是不是还没经客户确认（同一序列号+订单确认一次即可，TTL 内不再问）"""
        if not sn or not order_sn:
            return True
        key = f"{shop_id}:{from_uid}:{sn}:{order_sn}"
        now = time.time()
        with _ship_confirm_guard:
            record = _ship_confirmed.get(key)
            if not record:
                return True
            if now - float(record.get("ts") or 0) > _SHIP_CONFIRMED_TTL:
                _ship_confirmed.pop(key, None)
                return True
            return False
