# -*- coding: utf-8 -*-
"""崩溃取证 + 资源看门狗

为什么需要这个模块
------------------
线上服务器上进程「跑着跑着就没了」，而 `logs/app.log` 只是**戛然而止**：
没有 Traceback、没有 ERROR、`logs/launch_stderr.log` 恒为 0 字节。
这不是日志模块坏了，而是以下几种死法**根本不经过 Python 的日志系统**：

1. 整机重启 / RDP 会话注销 / 控制台窗口被关 —— 进程被外部直接杀掉；
2. 工作线程里的异常 —— CPython 只把它打到 stderr，而 stderr 是控制台，
   服务器上没人看；
3. PyQt / 原生扩展（Qt、Playwright、sqlite）在 C 层 abort 或访问违例 ——
   这类崩溃连 Python 的 excepthook 都不会触发。

所以这里做三件事，全部只写文件、不弹窗、不阻断主流程：

* `faulthandler`：C 层崩溃（段错误/abort）时把**所有线程的调用栈**写进
  `logs/crash.log`，这是唯一能拿到原生崩溃现场的手段；
* stdout/stderr 落盘：`logs/stdout.log` / `logs/stderr.log`，线程异常、
  Qt 的 "QObject: Cannot create children for a parent..." 之类都会有记录；
* 资源看门狗：每 N 分钟往 app.log 打一行「存活心跳」，含 RSS / 句柄数 /
  线程数 / 子进程数。崩完之后直接看最后一条心跳，就知道是内存涨上去的、
  还是句柄泄漏、还是平台连接把进程拖死的。

所有开关都走环境变量，默认全开，不需要改配置。
"""
from __future__ import annotations

import atexit
import faulthandler
import os
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

# 延迟导入：本模块必须能在 logger 初始化之前就被调用
_logger = None


def _get_logger():
    global _logger
    if _logger is None:
        try:
            from utils.logger_loguru import get_logger

            _logger = get_logger("CrashGuard")
        except Exception:
            _logger = _NullLogger()
    return _logger


class _NullLogger:
    """logger 还没起来时的占位，避免自我递归"""

    def _print(self, level: str, msg: str) -> None:
        try:
            sys.__stderr__.write(f"[{level}] {msg}\n")
        except Exception:
            pass

    def info(self, msg: str) -> None:
        self._print("INFO", msg)

    def warning(self, msg: str) -> None:
        self._print("WARNING", msg)

    def error(self, msg: str) -> None:
        self._print("ERROR", msg)

    def debug(self, msg: str) -> None:
        pass


_INSTALLED = False
_LOG_DIR: Optional[Path] = None
_CRASH_FILE = None          # faulthandler 要一直持有这个文件对象
_WATCHDOG: Optional[threading.Thread] = None
_STOP = threading.Event()
_START_TS = time.time()


def _resolve_log_dir() -> Path:
    """日志目录：优先项目目录下的 logs（与 logger_loguru 保持一致）"""
    try:
        from utils.path_utils import get_app_dir

        base = Path(get_app_dir())
    except Exception:
        base = Path(__file__).resolve().parent.parent
    log_dir = base / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir


class _Tee:
    """把写入同时送一份到文件（控制台照常输出）"""

    def __init__(self, stream, file_obj):
        self._stream = stream
        self._file = file_obj
        self._lock = threading.Lock()

    def write(self, data):
        with self._lock:
            try:
                if self._stream is not None:
                    self._stream.write(data)
                    self._stream.flush()
            except Exception:
                pass
            try:
                self._file.write(data)
                self._file.flush()
            except Exception:
                pass
        return len(data)

    def flush(self):
        for obj in (self._stream, self._file):
            try:
                if obj is not None:
                    obj.flush()
            except Exception:
                pass

    def __getattr__(self, name):
        return getattr(self._stream, name)


def _tee_std_streams(log_dir: Path) -> None:
    """stdout / stderr 同时写日志文件

    线程里未捕获的异常、PyQt 的 C++ 警告、第三方库直接 print 的调试输出
    都走这里。服务器上没人看控制台，不落盘就等于没发生。
    """
    for name, filename in (("stdout", "stdout.log"), ("stderr", "stderr.log")):
        try:
            fh = open(log_dir / filename, "a", encoding="utf-8", errors="replace", buffering=1)
        except Exception as e:
            _get_logger().warning(f"无法打开 {filename}，跳过重定向: {e}")
            continue
        current = getattr(sys, name, None)
        if isinstance(current, _Tee):
            continue
        setattr(sys, name, _Tee(current, fh))


def _enable_faulthandler(log_dir: Path) -> None:
    """C 层崩溃时把全线程调用栈写到 crash.log"""
    global _CRASH_FILE
    try:
        _CRASH_FILE = open(log_dir / "crash.log", "a", encoding="utf-8", buffering=1)
        _CRASH_FILE.write(
            f"\n===== 进程启动 {time.strftime('%Y-%m-%d %H:%M:%S')} pid={os.getpid()} =====\n")
        _CRASH_FILE.flush()
        faulthandler.enable(file=_CRASH_FILE, all_threads=True)
        for sig_name in ("SIGABRT", "SIGSEGV", "SIGILL", "SIGFPE"):
            sig = getattr(signal, sig_name, None)
            if sig is not None:
                try:
                    faulthandler.register(sig, file=_CRASH_FILE, all_threads=True, chain=True)
                except Exception:
                    pass
    except Exception as e:
        _get_logger().warning(f"启用 faulthandler 失败: {e}")


def _install_excepthooks() -> None:
    """主线程 + 工作线程的未捕获异常全部落盘"""
    log = _get_logger()

    prev_hook = sys.excepthook

    def _sys_hook(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            return
        try:
            log.opt(exception=(exc_type, exc_value, exc_tb)).error(
                "未捕获异常（主线程）")
        except Exception:
            pass
        try:
            prev_hook(exc_type, exc_value, exc_tb)
        except Exception:
            pass

    sys.excepthook = _sys_hook

    def _thread_hook(args):
        # SystemExit 是线程正常结束的一种写法，不用当错误
        if args.exc_type is SystemExit:
            return
        if issubclass(args.exc_type, KeyboardInterrupt):
            return
        name = args.thread.name if args.thread is not None else "unknown"
        try:
            log.opt(exception=(args.exc_type, args.exc_value, args.exc_traceback)).error(
                f"未捕获异常（线程 {name}）")
        except Exception:
            pass

    threading.excepthook = _thread_hook


def _proc_memory_mb() -> Optional[float]:
    """当前进程工作集（MB）"""
    try:
        import ctypes
        from ctypes import wintypes

        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        counters = PROCESS_MEMORY_COUNTERS()
        counters.cb = ctypes.sizeof(counters)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        # 必须声明 restype：默认 restype 是 c_int，伪句柄 -1 会被截断成 32 位，
        # 传回去 GetProcessMemoryInfo 直接失败，指标就永远是 None。
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        handle = kernel32.GetCurrentProcess()

        func = getattr(kernel32, "K32GetProcessMemoryInfo", None)
        if func is None:
            func = ctypes.WinDLL("psapi", use_last_error=True).GetProcessMemoryInfo
        func.argtypes = [wintypes.HANDLE,
                         ctypes.POINTER(PROCESS_MEMORY_COUNTERS),
                         wintypes.DWORD]
        func.restype = wintypes.BOOL
        if func(handle, ctypes.byref(counters), counters.cb):
            return round(counters.WorkingSetSize / 1024 / 1024, 1)
    except Exception:
        pass
    return None


def _proc_handle_count() -> Optional[int]:
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        handle = kernel32.GetCurrentProcess()
        kernel32.GetProcessHandleCount.argtypes = [wintypes.HANDLE,
                                                   ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetProcessHandleCount.restype = wintypes.BOOL
        count = wintypes.DWORD()
        if kernel32.GetProcessHandleCount(handle, ctypes.byref(count)):
            return int(count.value)
    except Exception:
        pass
    return None


def _descendant_browser_count() -> Optional[int]:
    """本进程子孙里还有几个 chrome.exe / node.exe

    为什么不用 tasklist：非管理员上下文里 tasklist 看不到 SYSTEM 会话的进程，
    实测本机有 5 个 node.exe 时它直接回「没有运行的任务匹配指定标准」，
    指标永远是 0 —— 那这个指标就失去意义了。
    CreateToolhelp32Snapshot 不需要提权，能看到全系统进程，
    再从本进程 pid 往下走进程树，得到的才是「这次浏览器操作有没有漏进程」。
    """
    try:
        import ctypes
        from ctypes import wintypes

        TH32CS_SNAPPROCESS = 0x00000002
        INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
        MAX_PATH = 260

        class PROCESSENTRY32(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", ctypes.c_char * MAX_PATH),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if not snap or snap == INVALID_HANDLE_VALUE:
            return None

        children = {}
        try:
            entry = PROCESSENTRY32()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32)
            kernel32.Process32First.argtypes = [wintypes.HANDLE,
                                                ctypes.POINTER(PROCESSENTRY32)]
            kernel32.Process32Next.argtypes = [wintypes.HANDLE,
                                               ctypes.POINTER(PROCESSENTRY32)]
            ok = kernel32.Process32First(snap, ctypes.byref(entry))
            while ok:
                name = entry.szExeFile.decode("mbcs", errors="replace").lower()
                children.setdefault(int(entry.th32ParentProcessID), []).append(
                    (int(entry.th32ProcessID), name))
                ok = kernel32.Process32Next(snap, ctypes.byref(entry))
        finally:
            kernel32.CloseHandle(snap)

        wanted = {"chrome.exe", "node.exe"}
        total = 0
        stack = [os.getpid()]
        seen = set()
        while stack:
            pid = stack.pop()
            if pid in seen:
                continue
            seen.add(pid)
            for child_pid, name in children.get(pid, ()):
                if name in wanted:
                    total += 1
                stack.append(child_pid)
        return total
    except Exception:
        return None


def _child_process_count() -> Optional[int]:
    """本进程子孙里的浏览器/驱动进程数（漏了会一直涨，用完应回到 0）"""
    return _descendant_browser_count()


def snapshot() -> Dict[str, Any]:
    """当前资源快照（自检脚本也会调用）"""
    return {
        "uptime_s": int(time.time() - _START_TS),
        "threads": threading.active_count(),
        "thread_names": sorted(t.name for t in threading.enumerate()),
        "rss_mb": _proc_memory_mb(),
        "handles": _proc_handle_count(),
        "browser_procs": _child_process_count(),
        "pid": os.getpid(),
    }


def _watchdog_loop(interval: float) -> None:
    """定期打存活心跳；崩了以后看最后一条就知道资源曲线"""
    log = _get_logger()
    while not _STOP.wait(interval):
        try:
            s = snapshot()
            log.info(
                "[看门狗] 存活 {uptime} 线程={threads} RSS={rss}MB 句柄={handles} "
                "浏览器进程={browsers} pid={pid}".format(
                    uptime=_fmt_uptime(s["uptime_s"]),
                    threads=s["threads"],
                    rss=s["rss_mb"],
                    handles=s["handles"],
                    browsers=s["browser_procs"],
                    pid=s["pid"],
                )
            )
        except Exception:
            pass


def _fmt_uptime(seconds: int) -> str:
    h, rem = divmod(int(seconds), 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h{m:02d}m"
    if m:
        return f"{m}m{s:02d}s"
    return f"{s}s"


def install(start_watchdog: Optional[bool] = None) -> bool:
    """安装全部取证手段（幂等，必须在其它模块之前调用）

    返回是否已安装。任何一步失败都不会阻断程序启动 —— 稳定性优先。
    """
    global _INSTALLED, _LOG_DIR, _WATCHDOG

    if _INSTALLED:
        return True

    log = _get_logger()
    try:
        _LOG_DIR = _resolve_log_dir()
    except Exception as e:
        log.warning(f"崩溃取证：解析日志目录失败，跳过硬伤部分: {e}")
        return False

    # 顺序有讲究：先接 stderr，faulthandler 才能把现场写进文件；
    # 再装 hook，最后起看门狗。
    _tee_std_streams(_LOG_DIR)
    _enable_faulthandler(_LOG_DIR)
    _install_excepthooks()

    if start_watchdog is None:
        start_watchdog = os.environ.get("WATCHDOG_ENABLED", "1") != "0"
    if start_watchdog:
        try:
            interval = float(os.environ.get("WATCHDOG_INTERVAL", "300"))
        except ValueError:
            interval = 300.0
        interval = max(30.0, interval)
        _STOP.clear()
        _WATCHDOG = threading.Thread(
            target=_watchdog_loop, args=(interval,), name="crash-watchdog", daemon=True)
        _WATCHDOG.start()

    def _on_exit():
        try:
            log.info(f"[看门狗] 进程正常退出 pid={os.getpid()} "
                     f"存活={_fmt_uptime(int(time.time() - _START_TS))}")
        except Exception:
            pass
        try:
            _STOP.set()
        except Exception:
            pass

    atexit.register(_on_exit)

    _INSTALLED = True
    log.info(
        f"崩溃取证已启用: crash.log/faulthandler + stderr 落盘 + 线程异常钩子"
        f"{' + 看门狗' if start_watchdog else ''} (日志目录 {_LOG_DIR})")
    return True


__all__ = ["install", "snapshot"]
