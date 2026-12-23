"""Word 会话与文档登记的进程内互斥锁。

所有“读取-修改-写回”都先取锁，保证同一会话的并发请求与后台建议生成不会互相覆盖。
锁按 id 惰性创建，不依赖文件路径；跨进程部署时需要改为文件锁（见 README 说明）。
"""

import threading
from typing import Hashable

_GUARD = threading.Lock()
_LOCKS: dict = {}


def lock_for(key: Hashable) -> threading.RLock:
    """返回 key 对应的可重入锁（同一会话 / 文档 id 复用同一把）。"""
    with _GUARD:
        lock = _LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _LOCKS[key] = lock
        return lock


def session_lock(session_id: str) -> threading.RLock:
    return lock_for(("session", session_id))


# 会话 id 是 UUID；文档 id 是 32 位十六进制。两者都来自客户端请求并会被拼进文件路径，
# 因此在使用前必须通过这里的格式校验，杜绝 “..” 或斜杠造成的目录穿越。
import re as _re

_ID_RE = _re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_DOCUMENT_ID_RE = _re.compile(r"^[0-9a-f]{32}$")


class InvalidIdentifier(ValueError):
    """标识符格式不合法。"""


def valid_session_id(value) -> str:
    """校验会话 id；不合法时抛出 InvalidIdentifier。"""
    if not isinstance(value, str) or not _ID_RE.match(value):
        raise InvalidIdentifier("会话标识不合法")
    return value


def valid_document_id(value) -> str:
    """校验文档 id；不合法时抛出 InvalidIdentifier。"""
    if not isinstance(value, str) or not _DOCUMENT_ID_RE.match(value):
        raise InvalidIdentifier("文档标识不合法")
    return value


def document_lock(document_id: str) -> threading.RLock:
    # 锁只是内存中的键（含 “user:<id>”），不接触文件系统，因此不做文档 id 格式校验。
    return lock_for(("document", document_id))
