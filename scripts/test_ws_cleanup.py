"""WebSocket 清理只关本条连接（不能一个账号断线把别的账号一起关掉）

线上现象：2026-11-03 13:21:33 一个账号 1006 断线，日志出现
「所有WebSocket连接已清理，共 1 个连接」——重连路径调的是全局 cleanup_all，
三个账号同时在线时会把另外两条健康连接一起关掉。这里把「只关自己那条」钉住。
"""
import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("LOG_FILE", "logs/test.log")
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from utils.resource_manager import WebSocketResourceManager  # noqa: E402
from Channel.pinduoduo.core.pdd_lifecycle import LifecycleMixin  # noqa: E402

_results = {"pass": 0, "fail": 0}


def check(name, ok, detail=""):
    if ok:
        _results["pass"] += 1
        print("  [PASS] %s" % name)
    else:
        _results["fail"] += 1
        print("  [FAIL] %s | %r" % (name, detail))


class FakeWS:
    def __init__(self, name):
        self.name = name
        self.closed = False

    def close(self):
        self.closed = True


class FakeLifecycle(LifecycleMixin):
    def __init__(self):
        import logging

        self.logger = logging.getLogger("test-ws")
        self.resource_manager = WebSocketResourceManager()
        self.ws = None
        self.cleaned = []

    async def cleanup_processing_tasks(self):
        self.cleaned.append("processing")

    async def _cleanup_heartbeat_tasks(self):
        self.cleaned.append("heartbeat")

    async def _cleanup_health_tasks(self):
        self.cleaned.append("health")


async def main():
    print("W1 关一条连接不动另一条")
    mgr = WebSocketResourceManager()
    ws_a, ws_b = FakeWS("A"), FakeWS("B")
    mgr.register_websocket(ws_a, "A")
    mgr.register_websocket(ws_b, "B")
    await mgr.close_websocket(ws_a)
    check("W1 只关掉自己那条", ws_a.closed is True and ws_b.closed is False,
          (ws_a.closed, ws_b.closed))
    check("W1 释放后只剩一条登记", mgr.get_connection_count() == 1,
          mgr.get_connection_count())

    print("W2 单账号重连的清理路径不碰别的账号")
    life = FakeLifecycle()
    ws_1, ws_2 = FakeWS("1"), FakeWS("2")
    life.resource_manager.register_websocket(ws_1, "acc1")
    life.resource_manager.register_websocket(ws_2, "acc2")
    life.ws = ws_1
    await life._cleanup_ws_resources("pdd_1", stop_consumer=False, close_ws=ws_1)
    check("W2 自己那条被关", ws_1.closed is True, ws_1.closed)
    check("W2 另一个账号仍连着", ws_2.closed is False, ws_2.closed)
    check("W2 另一个账号仍在登记表里",
          life.resource_manager.get_connection_count() == 1,
          life.resource_manager.get_connection_count())
    check("W2 self.ws 指向本条时被置空", life.ws is None, life.ws)

    print("W3 只传 close_ws 之外的连接不会误关 self.ws")
    life2 = FakeLifecycle()
    ws_x, ws_y = FakeWS("X"), FakeWS("Y")
    life2.resource_manager.register_websocket(ws_x, "X")
    life2.ws = ws_y          # 共享属性可能正好指向别人的连接
    await life2._cleanup_ws_resources("pdd_2", stop_consumer=False, close_ws=ws_x)
    check("W3 关的是要关的那条", ws_x.closed is True, ws_x.closed)
    check("W3 self.ws 不是本条就不动它", life2.ws is ws_y, life2.ws)

    print("\n合计: %d 通过 / %d 失败" % (_results["pass"], _results["fail"]))
    return 0 if _results["fail"] == 0 else 1


sys.exit(asyncio.run(main()))
