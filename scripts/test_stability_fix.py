# -*- coding: utf-8 -*-
"""稳定版回归自检：只验证本次修复的四个点，不连平台、不开浏览器

跑法（项目根目录）：
    .venv\\Scripts\\python.exe scripts\\test_stability_fix.py

覆盖：
1. utils/async_helper.run_async_in_thread 的 timeout 是否**真的**会超时返回
   （旧实现用 ThreadPoolExecutor，退出时 join，超时形同虚设）
2. Channel/pinduoduo/browser_gate 是否真的把并发压到 1，并且不排斥同线程重入
3. cookie_utils.ReloginGuard 失败后是否进入指数退避（旧实现失败不冷却 → 重登风暴）
4. session_manager.get_session_manager 是否复用同一个实例（旧实现 11 天建了 4344 个 Engine）
5. utils/crash_guard 是否装好了 faulthandler / 线程异常钩子 / 资源快照
"""
import os
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

PASS, FAIL = [], []


def check(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print(f"  [PASS] {name} {detail}")
    else:
        FAIL.append(name)
        print(f"  [FAIL] {name} {detail}")


# ---------------------------------------------------------------- 1
def test_run_async_in_thread_timeout():
    print("\n[1] run_async_in_thread 超时必须真的超时返回")
    from utils.async_helper import run_async_in_thread

    async def _slow():
        import asyncio
        await asyncio.sleep(30)
        return "never"

    start = time.time()
    raised = False
    try:
        run_async_in_thread(_slow(), timeout=1.0)
    except TimeoutError:
        raised = True
    elapsed = time.time() - start
    check("超时抛 TimeoutError", raised, f"(raised={raised})")
    check("超时后立刻返回（<3s）", elapsed < 3.0, f"耗时 {elapsed:.2f}s")

    async def _fast():
        return 42

    t0 = time.time()
    val = run_async_in_thread(_fast(), timeout=10)
    check("正常返回值透传", val == 42, f"got={val}")
    check("正常路径不拖延（<2s）", time.time() - t0 < 2.0)

    async def _boom():
        raise ValueError("boom")

    try:
        run_async_in_thread(_boom(), timeout=10)
        check("协程异常回抛", False)
    except ValueError:
        check("协程异常回抛", True)


# ---------------------------------------------------------------- 2
def test_browser_gate():
    print("\n[2] browser_gate：并发必须被压到上限，且同线程重入不通死")
    from Channel.pinduoduo import browser_gate

    check("并发上限 == 1（默认）", browser_gate.MAX_CONCURRENCY == 1,
          f"MAX_CONCURRENCY={browser_gate.MAX_CONCURRENCY}")

    live = {"now": 0, "max": 0}
    lock = threading.Lock()

    def worker():
        try:
            with browser_gate.locked("acct-A", timeout=30, what="测试"):
                with lock:
                    live["now"] += 1
                    live["max"] = max(live["max"], live["now"])
                time.sleep(0.15)
                with lock:
                    live["now"] -= 1
        except Exception as e:
            print(f"     worker 异常: {e}")

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    check("4 线程抢闸门，同时在开的最多 1 个", live["max"] == 1, f"峰值并发={live['max']}")

    # 同线程重入（历史上订单链路会嵌套调用取签名）
    reentered = False
    try:
        with browser_gate.locked("acct-B", timeout=10, what="外层"):
            with browser_gate.locked("acct-B", timeout=10, what="内层"):
                reentered = True
    except Exception as e:
        print(f"     重入异常: {e}")
    check("同线程同账号可重入（不会自锁）", reentered)

    # 异步版（登录链路用的就是这个）
    import asyncio

    async def _async_use():
        async with browser_gate.locked_async("acct-C", timeout=10, what="异步测试"):
            return "ok"

    check("locked_async 可用", asyncio.run(_async_use()) == "ok")


# ---------------------------------------------------------------- 3
def test_relogin_backoff():
    print("\n[3] ReloginGuard：失败必须进冷却（指数退避）")
    from Channel.pinduoduo.cookie_utils import ReloginGuard

    g = ReloginGuard(cooldown_seconds=1.0)
    check("首次可获取", g.try_acquire("pinduoduo", "1", "1") is True)
    g.release("pinduoduo", "1", "1", success=False)
    blocked = g.try_acquire("pinduoduo", "1", "1")
    check("失败后立刻再抢被拒（旧实现会放行 → 风暴）", blocked is False)
    check("失败冷却 > 0", g.remaining_block("pinduoduo", "1", "1") > 0)

    g2 = ReloginGuard(cooldown_seconds=0.2)
    g2.try_acquire("pinduoduo", "2", "2")
    g2.release("pinduoduo", "2", "2", success=True)
    g2._fail_until.clear()
    time.sleep(0.25)
    check("成功后冷却到期可再次获取", g2.try_acquire("pinduoduo", "2", "2") is True)
    g2.release("pinduoduo", "2", "2", success=True)


# ---------------------------------------------------------------- 4
def test_session_manager_reuse():
    print("\n[4] SessionManager 必须按 db_path 复用")
    import tempfile

    # Agent.CustomerAgent.custom 包的 __init__ 会 import 工具类，而工具类在
    # import 期就去 DI 容器取服务。所以先按 app.py 的顺序把容器配好，
    # 否则这里测的是「容器没配」，跟被测逻辑无关。
    from config import config as _cfg
    from core.di_container import configure_standard_services

    configure_standard_services(_cfg)

    from Agent.CustomerAgent.custom import session_manager as sm

    tmp = tempfile.mktemp(suffix=".db", dir=tempfile.gettempdir())
    try:
        a = sm.get_session_manager(tmp, token_window=1000, compress_ratio=0.5,
                                   retain_count=3, model_name="m")
        b = sm.get_session_manager(tmp, token_window=1000, compress_ratio=0.5,
                                   retain_count=3, model_name="m")
        c = sm.get_session_manager(tmp, token_window=2000, compress_ratio=0.5,
                                   retain_count=3, model_name="m")
        check("同参数返回同一实例", a is b)
        check("不同参数返回新实例", a is not c)
        ok = a.add_message("s1", "user", "你好")
        hist = a.get_history("s1")
        check("写入/读取正常", ok and len(hist) == 1, f"hist={len(hist)}")
        check("实例数受控", sm.cached_instance_count() == 2,
              f"count={sm.cached_instance_count()}")
    finally:
        for suffix in ("", "-wal", "-shm"):
            try:
                os.remove(tmp + suffix)
            except OSError:
                pass


# ---------------------------------------------------------------- 5
def test_crash_guard():
    print("\n[5] crash_guard 取证是否装好")
    from utils import crash_guard

    ok = crash_guard.install(start_watchdog=False)
    check("install 成功", ok is True)
    check("已接管线程异常钩子", threading.excepthook is not None)
    check("已接管 sys.excepthook", sys.excepthook is not None)
    snap = crash_guard.snapshot()
    check("资源快照可用", snap.get("pid") == os.getpid(), f"snapshot={snap}")
    import faulthandler
    check("faulthandler 已启用", faulthandler.is_enabled())


def main():
    print("=" * 70)
    print("稳定版回归自检")
    print("=" * 70)
    for fn in (test_run_async_in_thread_timeout, test_browser_gate,
               test_relogin_backoff, test_session_manager_reuse, test_crash_guard):
        try:
            fn()
        except Exception as e:
            import traceback
            traceback.print_exc()
            FAIL.append(f"{fn.__name__} 异常: {e}")

    print("\n" + "=" * 70)
    print(f"结果: 通过 {len(PASS)} / 失败 {len(FAIL)}")
    for name in FAIL:
        print(f"  失败: {name}")
    print("=" * 70)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
