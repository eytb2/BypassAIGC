"""Word 句子编辑：加锁的读取-修改-写回、句子历史与乐观并发控制。

- 所有修改都会话话级取锁后再读改写，避免并发请求与后台建议生成互相覆盖。
- 每次修改写入一条句子历史（前文、后文、方式、时间），可跨版本追溯。
- 会话带 revision 号：客户端提交时带上读取时的 revision，过期则拒绝（409）。
"""

import json
import os
import uuid
from datetime import datetime
from typing import Callable, Dict, List, Optional

from app.services.word_locks import session_lock

HISTORY_FILE = "sentence_history.jsonl"
HISTORY_LIMIT_PER_SENTENCE = 200


class LockedDocumentError(Exception):
    """文档已定稿锁定，拒绝修改。"""


class StaleRevisionError(Exception):
    """客户端基于旧版本提交，拒绝覆盖。"""

    def __init__(self, message: str, current: Dict):
        super().__init__(message)
        self.current = current


def _session_dir(session_id: str) -> str:
    from app.services.word_opt_service import session_path
    return session_path(session_id)


def _history_path(session_id: str) -> str:
    return os.path.join(_session_dir(session_id), HISTORY_FILE)


def _append_history(session_id: str, entry: Dict) -> None:
    """追加一条历史。调用方持有会话锁，单行一次性写入并 flush。"""
    path = _history_path(session_id)
    # 写入失败必须中止当前编辑，不能让客户端误以为历史已保存。
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")


def record_history(session_id: str, sentence_id: str, before: str, after: str,
                   method: str, extra: Optional[Dict] = None) -> None:
    if before == after:
        return
    entry = {
        "id": uuid.uuid4().hex[:12],
        "sentence_id": sentence_id,
        "before": before,
        "after": after,
        "method": method,
        "at": datetime.utcnow().isoformat(),
    }
    if extra:
        entry.update(extra)
    _append_history(session_id, entry)


def read_history(session_id: str, sentence_id: Optional[str] = None) -> List[Dict]:
    """读取句子历史（按时间正序）。可按句子过滤。"""
    path = _history_path(session_id)
    entries = []
    try:
        with open(path, "r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if sentence_id and entry.get("sentence_id") != sentence_id:
                    continue
                entries.append(entry)
    except OSError:
        return []
    return entries


def _recount(session: Dict) -> None:
    session["modified_count"] = sum(
        1 for p in session["paragraphs"] for s in p["sentences"] if s.get("is_applied"))


def edit_session(session_id: str, mutator: Callable[[Dict], None], *,
                expect_revision: Optional[int] = None, allow_locked: bool = False) -> Optional[Dict]:
    """在会话锁内执行「读取-修改-写回」，并递增 revision。

    mutator(session) 直接修改会话字典；需要记录历史的修改由 mutator 调用 record_history。
    返回更新后的会话；会话不存在时返回 None。
    """
    from app.services.word_opt_service import get_session, save_session
    with session_lock(session_id):
        session = get_session(session_id)
        if session is None:
            return None
        if session.get("locked") and not allow_locked:
            raise LockedDocumentError("该版本已定稿锁定，请先解锁或从该版本复制为新草稿")
        if expect_revision is not None and int(session.get("revision", 0)) != int(expect_revision):
            raise StaleRevisionError("文档已被其他操作更新，请刷新后重试", session)
        mutator(session)
        _recount(session)
        session["revision"] = int(session.get("revision", 0)) + 1
        session["updated_at"] = datetime.utcnow().isoformat()
        save_session(session)
        return session


def find_sentence(session: Dict, sentence_id: str):
    for paragraph in session["paragraphs"]:
        for sentence in paragraph["sentences"]:
            if sentence["id"] == sentence_id:
                return sentence
    return None


def mark_manual_target(session: Dict, sentence: Dict) -> None:
    """让原本未标红的句子进入导航和统计，不改变自动检测规则。"""
    if not sentence.get("needs_mod"):
        sentence.update(needs_mod=True, manual_target=True)
        session["need_mod_count"] = session.get("need_mod_count", 0) + 1


def set_sentence_text(session_id: str, sentence_id: str, new_text: str, method: str,
                      suggestion_id: Optional[int] = None, *, to_original: bool = False,
                      expect_revision: Optional[int] = None, extra: Optional[Dict] = None) -> Optional[Dict]:
    """统一的句子文本修改：记录前后、方式与时间。"""
    from app.services.word_opt_service import get_session

    def mutate(session: Dict) -> None:
        sentence = find_sentence(session, sentence_id)
        if sentence is None:
            raise LookupError("未找到句子")
        before = sentence.get("current_text", sentence["original_text"])
        sentence.pop("fragment_edits", None)
        if not to_original:
            mark_manual_target(session, sentence)
            sentence["current_text"] = new_text
            sentence["is_applied"] = True
            sentence["selected_suggestion_id"] = suggestion_id
        else:
            if sentence.pop("manual_target", False):
                sentence["needs_mod"] = False
                sentence["suggestions"] = []
                sentence["reason"] = None
                sentence.pop("regenerate", None)
                count = "skipped_count" if sentence.pop("manual_skipped", False) else "need_mod_count"
                session[count] = max(0, session.get(count, 0) - 1)
            sentence["current_text"] = sentence["original_text"]
            sentence["is_applied"] = False
            sentence["selected_suggestion_id"] = None
        details = dict(extra or {})
        if suggestion_id is not None:
            details["suggestion_id"] = suggestion_id
        record_history(session_id, sentence_id, before, sentence["current_text"], method, details)

    return edit_session(session_id, mutate, expect_revision=expect_revision)
