"""
会话历史管理模块

提供 Agent 会话历史的 SQLite 持久化和上下文压缩功能。
"""
from __future__ import annotations

import os
import json
import threading
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Literal

from sqlalchemy import (
    Column,
    Integer,
    String,
    Text,
    DateTime,
    Index,
    create_engine,
)
from sqlalchemy.orm import declarative_base, sessionmaker
from sqlalchemy.exc import SQLAlchemyError

from utils.logger_loguru import get_logger

logger = get_logger("SessionManager")


def _is_json(s: str) -> bool:
    try:
        json.loads(s)
        return True
    except (json.JSONDecodeError, ValueError):
        return False

Base = declarative_base()


# ==============================================================================
# 模型定义
# ==============================================================================

class AgentMessage(Base):
    """Agent 会话消息模型"""
    __tablename__ = "agent_messages"

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(String(255), nullable=False, index=True)
    role = Column(String(32), nullable=False)  # system | user | assistant | tool
    content = Column(Text, nullable=True)
    tool_call_id = Column(String(128), nullable=True)  # 关联 LLM 请求中的 tool_call id
    # 来源标记：customer-客户 / ai-AI自动回复 / mall_cs-人工客服 / voucher-核销 / control-控制命令 / system-系统
    # role 只有 user/assistant（LLM 需要），来源必须靠这一列区分
    source = Column(String(20), nullable=True, index=True)
    timestamp = Column(DateTime, default=datetime.now, nullable=False)

    __table_args__ = (
        Index("ix_agent_messages_session_timestamp", "session_id", "timestamp"),
    )

    def to_dict(self) -> Dict[str, Any]:
        content = self.content
        if content and isinstance(content, str):
            try:
                parsed = json.loads(content)
                if isinstance(parsed, (list, dict)):
                    content = parsed
            except (json.JSONDecodeError, ValueError):
                pass
        return {
            "id": self.id,
            "session_id": self.session_id,
            "role": self.role,
            "content": content,
            "tool_call_id": self.tool_call_id,
            "source": self.source,
            "timestamp": self.timestamp.isoformat() if self.timestamp else None,
        }


# ==============================================================================
# Token 估算
# ==============================================================================

class TokenEstimator:
    """Token 数量估算器"""

    def __init__(self, model_name: str = "gpt-4"):
        self._encoding = None
        self._available = False
        self._model_name = model_name
        self._init_encoding()

    def _init_encoding(self) -> None:
        try:
            import tiktoken
            self._encoding = tiktoken.encoding_for_model(self._model_name)
            self._available = True
            logger.debug("tiktoken 初始化成功")
        except ImportError:
            logger.warning("tiktoken 未安装，使用字符数估算 tokens")
            self._available = False
        except Exception:
            try:
                import tiktoken
                self._encoding = tiktoken.get_encoding("cl100k_base")
                self._available = True
                logger.debug("tiktoken cl100k_base 编码器初始化成功")
            except Exception as e:
                logger.warning(f"tiktoken 编码器初始化失败: {e}")
                self._available = False

    def estimate(self, text: str) -> int:
        """估算文本的 token 数量"""
        if not text:
            return 0
        if self._available and self._encoding:
            return len(self._encoding.encode(text))
        # 降级：字符数估算（中文字符 ≈ 2 tokens，英文 ≈ 0.25 tokens/字符）
        chinese_chars = sum(1 for c in text if '\u4e00' <= c <= '\u9fff')
        other_chars = len(text) - chinese_chars
        return int(chinese_chars * 2 + other_chars * 0.25)

    def estimate_messages(self, messages: List[Dict[str, Any]]) -> int:
        """估算消息列表的总 token 数量"""
        total = 0
        for msg in messages:
            # 每个消息有 role overhead
            total += 4  # approximate per-message overhead
            if msg.get("content"):
                total += self.estimate(str(msg["content"]))
            if msg.get("tool_calls"):
                total += self.estimate(str(msg["tool_calls"]))
        return total


# ==============================================================================
# SessionManager
# ==============================================================================

class SessionManager:
    """
    会话历史管理器

    提供：
    - 消息持久化（SQLite）
    - 历史加载和追加
    - 基于 token_window 的上下文压缩
    """

    def __init__(
        self,
        db_path: str,
        token_window: int = 131072,
        compress_ratio: float = 0.7,
        retain_count: int = 5,
        model_name: str = "gpt-4",
    ):
        """
        Args:
            db_path: SQLite 数据库文件路径
            token_window: 模型 context window 大小（默认 128k = 131072）
            compress_ratio: 压缩触发比例（默认 0.7，即超过 70% 时触发）
            retain_count: 压缩后保留的最近消息条数
            model_name: 用于 tiktoken 的模型名称
        """
        self.db_path = db_path
        self.token_window = token_window
        self.compress_ratio = compress_ratio
        self.retain_count = retain_count
        self.threshold = int(token_window * compress_ratio)

        os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)
        self.engine = create_engine(f"sqlite:///{db_path}")
        self._Session = sessionmaker(bind=self.engine)
        Base.metadata.create_all(self.engine)
        self._migrate_add_source_column()

        self._token_estimator = TokenEstimator(model_name=model_name)
        logger.info(
            f"SessionManager 初始化完成: db={db_path}, "
            f"threshold={self.threshold}, retain={retain_count}"
        )

    def _migrate_add_source_column(self) -> None:
        """为旧库的 agent_messages 表补充 source 列（幂等）"""
        try:
            from sqlalchemy import text as _sql_text
            with self.engine.connect() as conn:
                cols = [row[1] for row in conn.execute(_sql_text("PRAGMA table_info(agent_messages)"))]
                if cols and "source" not in cols:
                    conn.execute(_sql_text("ALTER TABLE agent_messages ADD COLUMN source VARCHAR(20)"))
                    conn.commit()
                    logger.info("agent_messages 已补充 source 列（来源标记：customer/ai/mall_cs/...）")
        except Exception as e:
            logger.warning(f"agent_messages 迁移 source 列失败: {e}")

    def _session(self):
        return self._Session()

    def _is_duplicate_message(self, session, session_id: str, role: str, content, seconds: int) -> bool:
        """同会话 + 同角色 + 同内容，且在 seconds 秒内重复出现过 -> 视为重复"""
        try:
            since = datetime.now() - timedelta(seconds=int(seconds))
            return session.query(AgentMessage.id).filter(
                AgentMessage.session_id == session_id,
                AgentMessage.role == role,
                AgentMessage.content == content,
                AgentMessage.timestamp >= since,
            ).first() is not None
        except Exception as e:
            logger.debug(f"会话历史去重检查失败: {e}")
            return False

    def add_message(
        self,
        session_id: str,
        role: str,
        content,
        tool_call_id: Optional[str] = None,
        source: Optional[str] = None,
        dedup_seconds: int = 0,
    ) -> bool:
        """追加消息到会话历史

        source: 来源标记（customer/ai/mall_cs/voucher/control/system），便于区分人工与 AI
        dedup_seconds: > 0 时，同会话 + 同角色 + 同内容在该秒数内重复写入会被跳过
        """
        session = self._session()
        try:
            if isinstance(content, (list, dict)):
                content = json.dumps(content, ensure_ascii=False)
            if dedup_seconds and self._is_duplicate_message(session, session_id, role, content, dedup_seconds):
                logger.info(
                    f"[消息记录] 会话历史重复写入已跳过 session={session_id} "
                    f"role={role} source={source}"
                )
                return True
            msg = AgentMessage(
                session_id=session_id,
                role=role,
                content=content,
                tool_call_id=tool_call_id,
                source=source,
                timestamp=datetime.now(),
            )
            session.add(msg)
            session.commit()
            return True
        except SQLAlchemyError as e:
            session.rollback()
            logger.error(f"添加消息失败: {e}")
            return False
        finally:
            session.close()

    def get_history(
        self,
        session_id: str,
        limit: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """获取会话历史消息（按时间升序）"""
        session = self._session()
        try:
            query = session.query(AgentMessage).filter(
                AgentMessage.session_id == session_id
            ).order_by(AgentMessage.timestamp.asc())

            if limit is not None:
                query = query.limit(limit)

            messages = query.all()
            return [msg.to_dict() for msg in messages]
        except SQLAlchemyError as e:
            logger.error(f"获取历史消息失败: {e}")
            return []
        finally:
            session.close()

    def get_message_count(self, session_id: str) -> int:
        """获取会话消息总数"""
        session = self._session()
        try:
            return session.query(AgentMessage).filter(
                AgentMessage.session_id == session_id
            ).count()
        except SQLAlchemyError as e:
            logger.error(f"获取消息数量失败: {e}")
            return 0
        finally:
            session.close()

    def estimate_tokens(self, messages: List[Dict[str, Any]]) -> int:
        """估算消息列表的 token 数量"""
        return self._token_estimator.estimate_messages(messages)

    def should_compress(self, session_id: str) -> bool:
        """检查是否需要压缩"""
        messages = self.get_history(session_id)
        if not messages:
            return False
        token_count = self.estimate_tokens(messages)
        return token_count > self.threshold

    def compress_history(
        self,
        session_id: str,
        llm_callable,  # 可调用的 LLM 函数，接收消息列表返回摘要字符串
    ) -> bool:
        """
        压缩会话历史：保留最近 N 条 + 生成摘要

        Args:
            session_id: 会话 ID
            llm_callable: 接受 messages 列表，返回摘要字符串的可调用对象

        Returns:
            压缩是否成功
        """
        session = self._session()
        try:
            # 1. 获取全部历史
            messages = session.query(AgentMessage).filter(
                AgentMessage.session_id == session_id
            ).order_by(AgentMessage.timestamp.asc()).all()

            if len(messages) <= self.retain_count + 1:
                logger.debug(f"消息数量 {len(messages)} 未达到压缩阈值，跳过")
                return False

            # 2. 分离要压缩的旧消息和要保留的新消息
            old_messages = messages[:-self.retain_count]
            retain_messages = messages[-self.retain_count:]

            # 3. 生成摘要
            summary_input = [
                {
                    "role": msg.role,
                    "content": msg.content if not isinstance(msg.content, str) or not msg.content.startswith('[') else json.loads(msg.content) if _is_json(msg.content) else msg.content,
                }
                for msg in old_messages
            ]

            try:
                summary = llm_callable(summary_input)
            except Exception as e:
                logger.error(f"生成摘要失败: {e}")
                # 摘要生成失败时，保留最近的消息，删除更旧的
                summary = "[历史消息已清理，无法生成摘要]"

            # 4. 删除旧消息
            for msg in old_messages:
                session.delete(msg)

            # 5. 在顶部插入摘要消息
            summary_msg = AgentMessage(
                session_id=session_id,
                role="system",
                content=f"[以下是对之前对话的摘要]\n\n{summary}",
                tool_call_id=None,
                timestamp=datetime.now(),
            )
            session.add(summary_msg)

            # 6. 更新保留消息的时间戳（保持顺序）
            # 保留消息已经在数据库中，无需移动

            session.commit()
            logger.info(
                f"压缩完成: session={session_id}, "
                f"删除={len(old_messages)} 条, 保留={len(retain_messages)} 条"
            )
            return True

        except SQLAlchemyError as e:
            session.rollback()
            logger.error(f"压缩历史失败: {e}")
            return False
        finally:
            session.close()


# ==============================================================================
# 进程内复用：同一个 db_path 只建一个 Engine
# ==============================================================================

_factory_lock = threading.Lock()
_instances: Dict[tuple, "SessionManager"] = {}


def get_session_manager(
    db_path: str,
    token_window: int = 131072,
    compress_ratio: float = 0.7,
    retain_count: int = 5,
    model_name: str = "gpt-4",
) -> "SessionManager":
    """按参数缓存 SessionManager（进程内单例）

    为什么必须复用：每回复一条消息就 new 一个 SessionManager，等于 new 一个
    SQLAlchemy Engine + 连接池 + 分词器，而 Engine 从来没人 dispose。线上
    11 天里会话历史管理器被建了 4344 次（最长的一次会话里 1149 次），
    句柄和 RSS 只涨不降 —— 这是"跑几天越来越慢、最后没了"的典型形态。

    SessionManager 的每个方法都是「开 session → 用完 close」，实例本身没有
    可变状态，所以按参数复用是安全的；Engine 的池也是线程安全的。
    """
    key = (str(db_path), int(token_window), float(compress_ratio),
           int(retain_count), str(model_name))
    with _factory_lock:
        inst = _instances.get(key)
        if inst is None:
            inst = SessionManager(
                db_path=db_path,
                token_window=token_window,
                compress_ratio=compress_ratio,
                retain_count=retain_count,
                model_name=model_name,
            )
            _instances[key] = inst
        return inst


def cached_instance_count() -> int:
    """当前缓存的实例数（自检用）"""
    with _factory_lock:
        return len(_instances)


__all__ = ["SessionManager", "get_session_manager", "cached_instance_count"]