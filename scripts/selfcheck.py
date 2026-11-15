# -*- coding: utf-8 -*-
"""部署后自检：一条命令看出「这次部署到底行不行」

为什么要有它：历史上每次「部署了就不行」都是同一类原因——目录/文件复制不全
（例如 bridge、scripts 没跟着更新），于是新调用撞旧实现：
    ERROR | Message.core.persistence - 部署版本不一致：DatabaseManager 缺少 save_message
或者某个文件语法/导入坏了，程序却照常启动、只是业务静默失败。

检查项：
  1. 部署完整性  —— 调用 scripts/doctor.py（关键文件 + 关键符号 + 数据库表 + 记录统计）
  2. 语法编译    —— compileall 全量编译（不执行）
  3. 导入冒烟    —— 逐模块 import，坏掉的立刻暴露
  4. 真实单回放  —— scripts/sim_order_flow.py（线上那一单：40002 → 浏览器兜底 → 发货 → 出报告）
  5. 功能回归    —— scripts/test_*.py 全跑（--skip-tests 可跳过，部署时用 --quick）
  6. 日志体检    —— 最近 800 行 app.log 里的 40002 / 发货跳过 / 版本不一致

用法：
    python scripts/selfcheck.py            # 全量（含全部回归测试，约 2 分钟）
    python scripts/selfcheck.py --quick    # 部署时用：跳过回归测试

退出码：0 = 可以用；1 = 有问题（照着上面 FAIL 的行修）
"""
import argparse
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

SRC_DIRS = ["Agent", "bridge", "Channel", "core", "database", "Message", "ui", "utils"]
SMOKE_MODULES = [
    "core.order_lookup",
    "Channel.pinduoduo.utils.API.order_api",
    "Channel.pinduoduo.utils.API.order_browser",
    "Channel.pinduoduo.core.pdd_lifecycle",
    "Channel.pinduoduo.core.pdd_message_handler",
    "Message.core.persistence",
    "Message.handlers.voucher.handler",
    "utils.resource_manager",
    "bridge.context",
]
results = []      # (名称, 是否通过, 说明)
warnings = []


def run(cmd, timeout=900):
    # 子进程日志单独落 logs/test.log：别把测试输出混进线上 app.log，否则日志体检永远误报
    env = dict(os.environ)
    env["LOG_FILE"] = "logs/test.log"
    env["PYTHONIOENCODING"] = "utf-8"
    p = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout, env=env)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def record(name, ok, note=""):
    results.append((name, ok, note))
    print(f"  [{'OK  ' if ok else 'FAIL'}] {name}" + (f" | {note}" if not ok else ""))


def check_doctor():
    print("\n[1/6] 部署完整性（关键文件 / 符号 / 数据库表）")
    code, out = run([PY, "scripts/doctor.py"])
    tail = [ln for ln in out.splitlines() if ln.strip()][-1:] or [""]
    record("doctor 自检", code == 0, tail[0].strip())
    if code != 0:
        for ln in out.splitlines():
            if "[异常]" in ln or "[缺失]" in ln or "缺少符号" in ln:
                print("        " + ln.strip())


def check_compile():
    print("\n[2/6] 语法编译（compileall，不执行）")
    targets = [d for d in SRC_DIRS if (ROOT / d).exists()] + ["app.py", "config.py", "scripts"]
    code, out = run([PY, "-m", "compileall", "-q", *targets])
    errs = [ln for ln in out.splitlines() if ln.strip() and "SyntaxError" in ln or "Error" in ln]
    record("全部模块编译通过", code == 0, (errs[:3] or [out.strip()[:200]])[0] if code else "")


def check_imports():
    print("\n[3/6] 导入冒烟")
    bad = []
    for mod in SMOKE_MODULES:
        code, out = run([PY, "-c", f"import {mod}"])
        if code != 0:
            bad.append(mod)
            print(f"  [FAIL] import {mod} | {out.strip().splitlines()[-1] if out.strip() else ''}")
    record("关键模块都能 import", not bad, bad)


def check_sim():
    print("\n[4/6] 真实单回放（40002 → 浏览器兜底 → 发货 → 出报告）")
    code, out = run([PY, "scripts/sim_order_flow.py"], timeout=300)
    summary = [ln.strip() for ln in out.splitlines() if "回放结果" in ln]
    record("回放线上那一单跑通", code == 0, summary[0] if summary else "未产出结果行")
    for ln in out.splitlines():
        if "[FAIL]" in ln:
            print("        " + ln.strip())


def check_tests():
    print("\n[5/6] 功能回归（scripts/test_*.py）")
    if SKIP_TESTS:
        print("  [SKIP] --quick / --skip-tests")
        return
    failed = []
    scripts = sorted((ROOT / "scripts").glob("test_*.py"))
    for path in scripts:
        if path.name == "test_sku.py":      # 打真实接口的临时探针，需要登录态
            continue
        code, out = run([PY, str(path.relative_to(ROOT))])
        fails = len(re.findall(r"\[FAIL\]", out))
        ok = code == 0 and fails == 0
        if not ok:
            failed.append(f"{path.name}(exit={code},fail={fails})")
        print(f"        {'ok ' if ok else 'BAD'} {path.name}")
    record(f"{len(scripts) - 1} 个测试脚本全绿", not failed, failed)


def check_logs():
    print("\n[6/6] 日志体检（本次启动之后的 logs/app.log）")
    log = ROOT / "logs" / "app.log"
    if not log.exists():
        print("  [SKIP] 还没有 logs/app.log")
        return
    try:
        with open(log, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()[-4000:]
    except Exception as e:
        print(f"  [SKIP] 读日志失败: {e}")
        return

    # 只看**本次启动之后**的日志：历史上的版本不一致/风控都已经修过了，不该再算到这次头上
    starts = [i for i, ln in enumerate(lines) if "应用程序启动" in ln]
    if starts:
        lines = lines[starts[-1]:]
        print(f"        本次启动起 {len(lines)} 行")
    else:
        lines = lines[-800:]
        print("        （日志里没找到启动标记，只看最近 800 行）")

    patterns = {
        "发货被跳过": r"发货跳过|不在待发货状态",
        "没拿到规格先不发货": r"没拿到规格",
        "订单接口 40002 风控": r"40002|操作太过频繁",
        "事件循环已关闭(ERROR)": r"ERROR.*Event loop is closed",
    }
    for label, pat in patterns.items():
        hits = sum(1 for ln in lines if re.search(pat, ln))
        if hits:
            print(f"        {label}: {hits} 次")
            warnings.append(f"{label} × {hits}")

    # 「部署版本不一致」历史日志里也有（修复前的），所以只当线索；
    # 判失败看**运行实例能力探测**：真缺 save_message 才拦。
    mismatch_hits = sum(1 for ln in lines if "部署版本不一致" in ln)
    if mismatch_hits:
        print(f"        日志里出现「部署版本不一致」: {mismatch_hits} 次（是否真有问题看下面探测）")
        warnings.append(f"日志出现部署版本不一致 × {mismatch_hits}")

    code, out = run([PY, "-c",
                     "import Message.core.persistence as p;"
                     "print('PROBLEMS=' + repr(p.check_deployment()))"])
    bad = "PROBLEMS=[]" not in out
    record("运行实例消息记录能力完整（save_message / session_scope / 表）", not bad,
           (out.strip().splitlines()[-1] if out.strip() else "探测失败"))


def main():
    t0 = time.time()
    print("=" * 74)
    print(f" CustomerAgent 自检   目录: {ROOT}")
    print(f" 解释器: {PY}")
    print("=" * 74)
    check_doctor()
    check_compile()
    check_imports()
    check_sim()
    check_tests()
    check_logs()

    ok = sum(1 for _, passed, _ in results if passed)
    print("\n" + "=" * 74)
    for name, passed, note in results:
        print(f"  {'PASS' if passed else 'FAIL'}  {name}" + (f"  <- {note}" if not passed else ""))
    if warnings:
        print("\n  日志提示（不阻塞）：")
        for w in warnings:
            print(f"    - {w}")
    print(f"\n自检结果: {ok}/{len(results)} 项通过，用时 {time.time() - t0:.0f}s")
    print("=" * 74)
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true", help="跳过回归测试（部署时用）")
    ap.add_argument("--skip-tests", action="store_true", help="同上")
    args = ap.parse_args()
    SKIP_TESTS = args.quick or args.skip_tests
    sys.exit(main())
