"""
Cookie 工具模块

提供:
- check_cookies_valid: 轻量级 cookie 有效性验证（HTTP 请求，非浏览器）
- ReloginGuard: 按账户的并发重登互斥锁 + 冷却期
- perform_relogin: 独立的 cookie 刷新/重登函数，可从任意上下文调用
"""

import json
import threading
import time
from typing import Dict, Optional

import requests

from database import db_manager
from utils.logger_loguru import get_logger
from utils.async_helper import run_async_in_thread

logger = get_logger("CookieUtils")

# 会话过期错误码（与 BaseRequest.SESSION_EXPIRED_ERROR_CODE 一致）
SESSION_EXPIRED_ERROR_CODE = 43001

# 验证请求的默认 headers
_VALIDATION_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36',
    'Content-Type': 'application/json',
    'accept-language': 'zh-CN,zh;q=0.9,en;q=0.8',
}


def check_cookies_valid(
    channel_name: str,
    shop_id: str,
    user_id: str,
    cookies: dict,
    timeout: float = 15.0,
) -> bool:
    """
    通过轻量级 HTTP 请求验证 cookie 是否有效。
    """
    url = "https://mms.pinduoduo.com/chats/getToken"
    payload = {'version': '3'}

    # 读取账号代理配置
    proxies = None
    try:
        account_info = db_manager.get_account(channel_name, shop_id, user_id)
        proxy = account_info.get('proxy') if account_info else None
        if proxy and proxy.strip():
            proxies = {"http": proxy.strip(), "https": proxy.strip()}
    except Exception:
        pass

    try:
        response = requests.post(
            url,
            json=payload,
            headers=_VALIDATION_HEADERS,
            cookies=cookies,
            timeout=timeout,
            proxies=proxies,
        )

        if response.status_code == 200:
            try:
                data = response.json()
                if data.get('error_code') == SESSION_EXPIRED_ERROR_CODE and \
                   '会话已过期' in str(data.get('error_msg', '')):
                    logger.warning(f"Cookie 验证失败: 会话已过期 ({channel_name}:{shop_id}:{user_id})")
                    return False
            except json.JSONDecodeError:
                logger.debug(f"Cookie 验证: 响应非 JSON，视为有效")
        else:
            logger.debug(f"Cookie 验证: HTTP {response.status_code}，视为有效")

        return True

    except requests.ConnectionError:
        logger.debug(f"Cookie 验证: 网络连接失败，保守视为有效")
        return True
    except requests.Timeout:
        logger.debug(f"Cookie 验证: 请求超时，保守视为有效")
        return True
    except Exception as e:
        logger.debug(f"Cookie 验证: 异常 {e}，保守视为有效")
        return True


class ReloginGuard:
    """按账户的并发重登互斥锁 + 冷却期，防止多个请求同时触发重登

    失败也要进冷却：线上 2026-11-02~11-13 一共出现 258 次
    `cookies刷新失败`，几乎都是「失败 → 立刻再刷 → 再失败」刷出来的。
    浏览器登录态真失效时，重刷是刷不活的，只会把风控和 CPU 一起打满。
    所以失败按次数指数退避（60s → 120s → … → 上限 30 分钟）。
    """

    MAX_FAIL_BACKOFF = 1800.0

    def __init__(self, cooldown_seconds: float = 60.0):
        self._lock = threading.Lock()
        self._account_locks: Dict[str, threading.Lock] = {}
        self._last_relogin: Dict[str, float] = {}
        self._fail_until: Dict[str, float] = {}
        self._fail_count: Dict[str, int] = {}
        self._cooldown = cooldown_seconds

    @staticmethod
    def _make_key(channel_name: str, shop_id: str, user_id: str) -> str:
        return f"{channel_name}:{shop_id}:{user_id}"

    def try_acquire(self, channel_name: str, shop_id: str, user_id: str) -> bool:
        """
        尝试获取重登权。

        若其他线程正在重登，或冷却期内刚完成/刚失败重登，返回 False。
        否则获取锁并返回 True。
        """
        key = self._make_key(channel_name, shop_id, user_id)

        with self._lock:
            now = time.time()
            last_time = self._last_relogin.get(key, 0)
            if now - last_time < self._cooldown:
                return False

            blocked_until = self._fail_until.get(key, 0)
            if now < blocked_until:
                return False

            if key not in self._account_locks:
                self._account_locks[key] = threading.Lock()
            acct_lock = self._account_locks[key]

        return acct_lock.acquire(blocking=False)

    def release(self, channel_name: str, shop_id: str, user_id: str, success: bool = False):
        """释放锁；成功记时间戳，失败按次数指数退避"""
        key = self._make_key(channel_name, shop_id, user_id)

        with self._lock:
            acct_lock = self._account_locks.get(key)

        if acct_lock:
            try:
                acct_lock.release()
            except RuntimeError:
                pass

        with self._lock:
            if success:
                self._last_relogin[key] = time.time()
                self._fail_count.pop(key, None)
                self._fail_until.pop(key, None)
            else:
                count = self._fail_count.get(key, 0) + 1
                self._fail_count[key] = count
                backoff = min(self._cooldown * (2 ** (count - 1)), self.MAX_FAIL_BACKOFF)
                self._fail_until[key] = time.time() + backoff

    def remaining_block(self, channel_name: str, shop_id: str, user_id: str) -> float:
        """还要等多久才能再次重登（排查用）"""
        key = self._make_key(channel_name, shop_id, user_id)
        with self._lock:
            now = time.time()
            return max(0.0, self._fail_until.get(key, 0) - now,
                       self._cooldown - (now - self._last_relogin.get(key, 0)))


# 模块级单例
relogin_guard = ReloginGuard(cooldown_seconds=60.0)


def perform_relogin(
    channel_name: str,
    shop_id: str,
    user_id: str,
    username: str,
    password: str,
    headless_fallback: bool = True,
) -> bool:
    """
    执行 cookie 刷新/重登，优先刷新，失败时回退到完整登录。
    """
    if not relogin_guard.try_acquire(channel_name, shop_id, user_id):
        logger.info(f"重登已在其他线程进行中或冷却期内: {username}")
        from Channel.pinduoduo.cookie_cache import cookie_cache
        return cookie_cache.get(channel_name, shop_id, user_id) is not None

    try:
        import importlib
        pdd_login_module = importlib.import_module('Channel.pinduoduo.pdd_login')

        # 从数据库取代理配置
        account_info = db_manager.get_account(channel_name, shop_id, user_id)
        proxy = account_info.get('proxy') if account_info else None

        # 阶段 1: 刷新 cookie
        logger.info(f"尝试刷新 cookie（无需重新登录）: {username}")
        try:
            refresh_result = run_async_in_thread(
                pdd_login_module.refresh_pdd_cookies(username, password, proxy=proxy),
                timeout=240.0,
            )
            if refresh_result and isinstance(refresh_result, dict):
                new_cookies = refresh_result.get('cookies')
                if new_cookies:
                    _apply_cookies_to_cache_and_db(channel_name, shop_id, user_id, new_cookies)
                    logger.info(f"Cookie 刷新成功: {username}")
                    relogin_guard.release(channel_name, shop_id, user_id, success=True)
                    return True
        except Exception as e:
            logger.warning(f"Cookie 刷新异常: {username}, {e}")

        # 阶段 2: 完整重新登录
        if not password:
            logger.error(f"缺少密码，无法完整重新登录: {username}")
            relogin_guard.release(channel_name, shop_id, user_id, success=False)
            return False

        logger.info(f"回退到完整重新登录 (headless={headless_fallback}): {username}")
        try:
            login_result = run_async_in_thread(
                pdd_login_module.login_pdd(username, password, headless_fallback, proxy=proxy),
                timeout=240.0,
            )
            if login_result and isinstance(login_result, dict):
                new_cookies = login_result.get('cookies')
                if new_cookies:
                    _apply_cookies_to_cache_and_db(channel_name, shop_id, user_id, new_cookies)
                    logger.info(f"完整重新登录成功: {username}")
                    relogin_guard.release(channel_name, shop_id, user_id, success=True)
                    return True
        except Exception as e:
            logger.error(f"完整重新登录异常: {username}, {e}")

        logger.error(f"重新登录失败: {username}")
        relogin_guard.release(channel_name, shop_id, user_id, success=False)
        return False

    except Exception as e:
        logger.error(f"重登流程异常: {username}, {e}")
        relogin_guard.release(channel_name, shop_id, user_id, success=False)
        return False


def _apply_cookies_to_cache_and_db(
    channel_name: str, shop_id: str, user_id: str, new_cookies
):
    """将新 cookie 同步写入缓存和数据库"""
    from Channel.pinduoduo.cookie_cache import cookie_cache

    if isinstance(new_cookies, str):
        try:
            cookies_dict = json.loads(new_cookies)
        except json.JSONDecodeError:
            logger.error("应用 cookie 失败: JSON 解析错误")
            return
    elif isinstance(new_cookies, dict):
        cookies_dict = new_cookies
    else:
        logger.error(f"应用 cookie 失败: 不支持的类型 {type(new_cookies)}")
        return

    cookie_cache.set(channel_name, shop_id, user_id, cookies_dict)
    db_manager.update_account_cookies(channel_name, shop_id, user_id, new_cookies)
