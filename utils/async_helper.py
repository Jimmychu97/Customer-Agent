"""
异步处理工具
统一处理异步调用的复杂逻辑
"""
import asyncio
import concurrent.futures
from typing import Any, Coroutine, TypeVar, Optional
import logging

logger = logging.getLogger(__name__)

T = TypeVar('T')


def run_async(coro: Coroutine[T, Any, Any]) -> T:
    """
    统一处理异步调用的工具函数

    自动处理事件循环的复杂情况：
    - 如果已有运行中的事件循环，使用线程池运行
    - 如果没有运行中的事件循环，直接运行

    Args:
        coro: 协程对象

    Returns:
        协程的返回值

    Examples:
        >>> async def fetch_data():
        ...     return "data"
        >>> result = run_async(fetch_data())
        >>> print(result)  # "data"
    """
    try:
        # 尝试获取当前运行的事件循环
        loop = asyncio.get_running_loop()

        # 如果有运行中的事件循环，使用线程池运行
        logger.debug("检测到运行中的事件循环，使用线程池执行")
        with concurrent.futures.ThreadPoolExecutor() as executor:
            future = executor.submit(asyncio.run, coro)
            return future.result()

    except RuntimeError:
        # 没有运行中的事件循环，直接运行
        logger.debug("未检测到运行中的事件循环，直接执行")
        return asyncio.run(coro)


async def run_async_multiple(*coros: Coroutine) -> list:
    """
    并发运行多个协程

    Args:
        *coros: 多个协程对象

    Returns:
        协程返回值列表

    Examples:
        >>> async def task1(): return "task1"
        >>> async def task2(): return "task2"
        >>> results = await run_async_multiple(task1(), task2())
        >>> print(results)  # ["task1", "task2"]
    """
    return await asyncio.gather(*coros)


def run_async_in_thread(coro: Coroutine, timeout: Optional[float] = None) -> Any:
    """
    在独立线程中运行异步协程

    适用于需要在独立线程中隔离运行的情况。

    为什么不用 ThreadPoolExecutor：`with ThreadPoolExecutor(...)` 退出时会
    `shutdown(wait=True)` 去 join 工作线程，于是 `future.result(timeout=...)`
    的超时**形同虚设** —— 超时抛出后还要继续等那个线程跑完，
    调用方（登录/重登）就被一个卡死的浏览器拖住。线上「重登一直不返回、
    自动回复像死了一样」就是这么来的。

    这里改用守护线程 + Event 等待：超时立刻返回，被放弃的协程留在守护线程里
    自己跑完（进程退出时不会拖住），闸门也会在它结束时正常释放。

    Args:
        coro: 协程对象
        timeout: 超时时间（秒），None表示不限制

    Returns:
        协程的返回值

    Raises:
        TimeoutError: 如果超时
    """
    import threading

    box: dict = {"done": False}

    def _runner():
        try:
            box["result"] = asyncio.run(coro)
        except BaseException as e:  # noqa: BLE001 - 原样抛回调用线程
            box["error"] = e
        finally:
            box["done"] = True
            box["event"].set()

    box["event"] = threading.Event()
    worker = threading.Thread(target=_runner, name="async-runner", daemon=True)
    worker.start()

    finished = box["event"].wait(timeout)
    if not finished:
        raise TimeoutError(f"异步任务 {timeout}s 内未完成（已放弃等待，任务自行继续）")

    if "error" in box:
        raise box["error"]
    return box.get("result")
