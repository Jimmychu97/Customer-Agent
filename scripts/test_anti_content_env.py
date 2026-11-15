# -*- coding: utf-8 -*-
"""anti-content 取签名必须能在「系统临时目录不可写」的机器上跑

线上 2026-11-03 14:30~14:56 每次取签名都挂在这：
    [anti-content] 抓签名异常 username=13431560467:
    BrowserType.launch_persistent_context: EPERM: operation not permitted,
    mkdtemp 'C:\\Users\\ADMINI~1\\AppData\\Local\\Temp\\playwright-artifacts-XXXXXX'
于是签名永远拿不到 → recentOrderList 固定 40002 → 订单详情没有 spec → 发货被拦、报告出不来。

登录流程（pdd_login）早就有 _PwTempEnv 把 TMPDIR/TEMP/TMP 指到项目内可写目录，
取签名这条却漏了。这里把「漏了」钉住：临时目录不可写时，取签名也不能 EPERM。

用法：python scripts/test_anti_content_env.py    # 需要已安装 Playwright 浏览器
"""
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

from Channel.pinduoduo import anti_content  # noqa: E402
from Channel.pinduoduo import pdd_login  # noqa: E402

_results = {"pass": 0, "fail": 0}
BAD_TEMP = str(ROOT / "temp" / "no_such_dir_zzzz" / "not_writable")


def check(name, ok, detail=""):
    if ok:
        _results["pass"] += 1
        print("  [PASS] %s" % name)
    else:
        _results["fail"] += 1
        print("  [FAIL] %s | %r" % (name, detail))


def main():
    print("A1 系统临时目录不可写时，_PwTempEnv 能把 TMP 指到可写目录")
    print("      系统 TEMP = %s" % os.environ.get("TEMP"))
    os.environ["TMP"] = os.environ["TEMP"] = os.environ["TMPDIR"] = BAD_TEMP
    try:
        with pdd_login._PwTempEnv():
            tmp_now = os.environ.get("TEMP")
            made = tempfile.mkdtemp(prefix="anti_env_probe_")
            check("A1 上下文内 mkdtemp 成功", Path(made).is_dir(), made)
            check("A1 上下文内 TEMP 被改到可写目录",
                  tmp_now and Path(tmp_now).is_dir() and Path(tmp_now).is_dir() != Path(BAD_TEMP),
                  tmp_now)
            shutil.rmtree(made, ignore_errors=True)
        check("A1 退出上下文后 TEMP 还原", os.environ.get("TEMP") == BAD_TEMP,
              os.environ.get("TEMP"))
    finally:
        for k in ("TMP", "TEMP", "TMPDIR"):
            os.environ.pop(k, None)

    print("A2 真启动一次 Playwright（临时目录仍不可写）：不能再 EPERM")
    fake_app = Path(tempfile.mkdtemp(prefix="anti_env_app_"))
    acct = "TESTACCT"
    (fake_app / "user_data" / acct).mkdir(parents=True)
    msgs = []
    sink = loguru.logger.add(lambda m: msgs.append(m.record["message"]), level="DEBUG")

    orig_app_dir = None
    try:
        import utils.path_utils as path_utils

        orig_app_dir = path_utils.get_app_dir
        path_utils.get_app_dir = lambda: fake_app
        os.environ["TMP"] = os.environ["TEMP"] = os.environ["TMPDIR"] = BAD_TEMP
        value = anti_content.capture(acct, timeout=8.0)
        eperm = [m for m in msgs if "EPERM" in m or "mkdtemp" in m]
        check("A2 没有 EPERM/mkdtemp 报错", not eperm, eperm[:2])
        check("A2 取签名流程正常返回（未登录时返回 None 也算正常）",
              value is None or isinstance(value, str), value)
    finally:
        loguru.logger.remove(sink)
        if orig_app_dir is not None:
            import utils.path_utils as path_utils
            path_utils.get_app_dir = orig_app_dir
        for k in ("TMP", "TEMP", "TMPDIR"):
            os.environ.pop(k, None)
        shutil.rmtree(fake_app, ignore_errors=True)

    print("\n合计: %d 通过 / %d 失败" % (_results["pass"], _results["fail"]))
    return 0 if _results["fail"] == 0 else 1


sys.exit(main())
