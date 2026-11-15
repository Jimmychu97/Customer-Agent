# -*- coding: utf-8 -*-
"""浏览器闸门：同一登录目录只允许一个 Chromium，且全进程限制同时在开的浏览器数

为什么需要
----------
1) **同一目录并发**：Playwright 的 persistent context 直接读写 `user_data/<账号>`
   里的 Cookies/LocalState。两条链路同时开同一个目录时，后开的那一个经常被跳到
   登录页——线上 2026-11-03 15:05 就发生过：取签名的浏览器还没退干净，订单兜底
   紧接着开同一个目录，于是被误判成「登录态已过期」，订单详情直接查不到。

2) **全局并发数**：登录/刷新/取签名/订单兜底四条链路各自独立，账号又是 3 个，
   一旦 cookie 同时过期，就会在同一秒里拉起 3~4 个 Chromium。服务器的内存和
   句柄撑不住，且每次互相踩目录都会失败，失败又立刻触发下一轮重刷——线上
   2026-11-13 14:07:07 三个账号在同一毫秒触发重登，20 秒后整机重启。
   失败越多、刷得越勤，这就是「重登风暴」。

闸门规则
--------
* 先拿**账号锁**（同一 `user_data/<账号>` 串行），再拿**全局名额**
  （`PW_MAX_CONCURRENCY`，默认 1）。所有链路都按这个顺序拿，不会互相死锁。
* 同一线程重入同一账号直接放行（历史上订单链路会嵌套调用取签名），
  否则非重入锁会把自己锁死。
* 账号锁等不到时**照旧放行**（宁可偶发误判「未登录」，也不要卡死消息处理）；
  全局名额等不到时抛 `BrowserGateTimeout`，由各调用方按「这一次就算了」处理，
  这样并发数才是硬上限。

环境变量
--------
    PW_MAX_CONCURRENCY=1        全进程同时打开的浏览器数上限
    PW_GATE_TIMEOUT=180         等名额/等账号锁的最长秒数
"""
import asyncio
import contextlib
import os
import threading
import time
from typing import Dict

from utils.logger_loguru import get_logger

logger = get_logger("BrowserGate")

_locks: Dict[str, threading.Lock] = {}
_guard = threading.Lock()
_local = threading.local()

DEFAULT_TIMEOUT = float(os.environ.get("PW_GATE_TIMEOUT", "180"))


def _max_concurrency() -> int:
    try:
        return max(1, int(os.environ.get("PW_MAX_CONCURRENCY", "1")))
    except ValueError:
        return 1


MAX_CONCURRENCY = _max_concurrency()
# BoundedSemaphore：release 多了会直接报错，能早点暴露配对 bug
_slots = threading.BoundedSemaphore(MAX_CONCURRENCY)


class BrowserGateTimeout(RuntimeError):
    """等不到浏览器并发名额（这一次操作放弃，不并发硬开）"""


def _lock_for(account: str) -> threading.Lock:
    key = str(account or "").strip()
    with _guard:
        lock = _locks.get(key)
        if lock is None:
            lock = _locks[key] = threading.Lock()
        return lock


def _held() -> Dict[str, int]:
    held = getattr(_local, "held", None)
    if held is None:
        held = _local.held = {}
    return held


def _acquire_account(key: str, timeout: float, what: str):
    """返回 (lock 或 None, got)。got=False 表示超时但仍照旧放行。"""
    lock = _lock_for(key)
    start = time.time()
    got = lock.acquire(timeout=timeout)
    if not got:
        logger.warning(
            f"[浏览器锁] 等 {timeout:.0f}s 仍被占用，{what} 直接开（可能误判未登录）"
            f" account={key}")
        return None, False
    waited = time.time() - start
    if waited > 1.0:
        logger.info(f"[浏览器锁] 等 {waited:.1f}s 拿到账号锁 {key}（{what}）")
    return lock, True


def _acquire_slot(timeout: float, what: str) -> bool:
    start = time.time()
    got = _slots.acquire(timeout=timeout)
    waited = time.time() - start
    if not got:
        logger.error(
            f"[浏览器锁] 等 {timeout:.0f}s 仍没有空闲浏览器名额"
            f"（上限 {MAX_CONCURRENCY}），放弃本次 {what}")
        return False
    if waited > 1.0:
        logger.info(f"[浏览器锁] 等 {waited:.1f}s 拿到浏览器名额（{what}）")
    return True


@contextlib.contextmanager
def locked(account: str, timeout: float = DEFAULT_TIMEOUT, what: str = "browser"):
    """独占某账号的登录目录 + 一个全局浏览器名额

    Raises:
        BrowserGateTimeout: 全局名额等不到（调用方应放弃本次浏览器操作）
    """
    key = str(account or "").strip()
    held = _held()

    # 同线程重入：已经拿着这个账号的锁和名额了，直接放行
    if held.get(key):
        held[key] += 1
        try:
            yield True
        finally:
            held[key] -= 1
        return

    lock, got_lock = _acquire_account(key, timeout, what)
    slot = False
    try:
        slot = _acquire_slot(timeout, what)
        if not slot:
            raise BrowserGateTimeout(
                f"浏览器并发名额已满（上限 {MAX_CONCURRENCY}），跳过 {what} account={key}")
        held[key] = 1
        yield True
    finally:
        held.pop(key, None)
        if slot:
            _slots.release()
        if got_lock and lock is not None:
            lock.release()


@contextlib.asynccontextmanager
async def locked_async(account: str, timeout: float = DEFAULT_TIMEOUT, what: str = "browser"):
    """`locked()` 的异步版本：等锁的过程放到线程里，不阻塞事件循环

    登录链路是 async 的，直接调用同步锁会把整个事件循环冻住，
    表现为「登录期间心跳/消息全部停摆」。
    """
    key = str(account or "").strip()
    held = _held()

    if held.get(key):
        held[key] += 1
        try:
            yield True
        finally:
            held[key] -= 1
        return

    lock = _lock_for(key)
    start = time.time()
    got_lock = await asyncio.to_thread(lock.acquire, True, timeout)
    if not got_lock:
        logger.warning(
            f"[浏览器锁] 等 {timeout:.0f}s 仍被占用，{what} 直接开（可能误判未登录）"
            f" account={key}")
    elif time.time() - start > 1.0:
        logger.info(f"[浏览器锁] 等 {time.time() - start:.1f}s 拿到账号锁 {key}（{what}）")

    slot = False
    try:
        slot = await asyncio.to_thread(_acquire_slot, timeout, what)
        if not slot:
            raise BrowserGateTimeout(
                f"浏览器并发名额已满（上限 {MAX_CONCURRENCY}），跳过 {what} account={key}")
        held[key] = 1
        yield True
    finally:
        held.pop(key, None)
        if slot:
            _slots.release()
        if got_lock:
            try:
                lock.release()
            except RuntimeError:
                pass


__all__ = ["locked", "locked_async", "BrowserGateTimeout", "DEFAULT_TIMEOUT",
           "MAX_CONCURRENCY"]
