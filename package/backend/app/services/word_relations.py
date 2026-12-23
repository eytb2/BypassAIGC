"""Word 句子的跨版本关系：同一句话在同一文档各版本之间的对应关系。

版本之间的关系有两种，都记录在版本（会话）自己身上：
- 导入：新版本带 imported_from = 来源版本，并有 sentence_links.json 记录逐句对应关系；
- 复制：新草稿带 forked_from = 来源版本。复制保留来源版本的全文与段落结构，
  因此两个版本里编号相同的句子是同一句话。

关系只在同一位所有者的同一份文档内有效：不会沿着关系走到别人的版本，也不会串到别的文档。

查找时从任一版本出发，沿两种关系向「来源」和「派生」两个方向遍历，
因此导入之后再复制、复制之后再导入的版本之间也能互相看到同一句话的历史。
已经删除的版本只是链路上的一个节点：直接跳过，不让历史接口报错。
"""

import json
import os
from typing import Dict, List, Optional, Set, Tuple


def _session(session_id: str) -> Optional[Dict]:
    from app.services.word_opt_service import get_session
    try:
        return get_session(session_id)
    except Exception:
        return None


def _identity(session):
    from app.services.word_identity import current_owner_key
    return session.get("owner_key") or current_owner_key(session.get("user_id"), session)


def _same_document(a: Optional[Dict], b: Optional[Dict]) -> bool:
    """两个版本是否属于同一位所有者的同一份文档。"""
    if not a or not b:
        return False
    return bool(a.get("document_id")) and a.get("document_id") == b.get("document_id") and \
        a.get("user_id") == b.get("user_id") and _identity(a) == _identity(b) and bool(_identity(a))


def _links(session_id: str) -> Dict[str, str]:
    """导入版本中「新句子 id → 来源句子 id」的对应关系。"""
    from app.services.word_opt_service import session_path
    from app.services.word_locks import InvalidIdentifier
    try:
        path = os.path.join(session_path(session_id), "sentence_links.json")
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError, InvalidIdentifier):
        return {}
    return data if isinstance(data, dict) else {}


class _DocumentIndex:
    """一次遍历中用到的文档结构，只构建一次：各版本的导入 / 复制关系与逐句对应关系。"""

    def __init__(self, document: Dict):
        self.sessions: Dict[str, Optional[Dict]] = {}
        self.links: Dict[str, Dict[str, str]] = {}
        self.import_children: Dict[str, List[str]] = {}
        self.fork_children: Dict[str, List[str]] = {}
        for version in document.get("versions", []):
            session_id = version.get("session_id")
            if not session_id or session_id in self.sessions:
                continue
            session = _session(session_id)
            self.sessions[session_id] = session
            if not session:
                continue
            source = session.get("linked_from") or session.get("imported_from")
            if source:
                self.links[session_id] = _links(session_id)
                self.import_children.setdefault(source, []).append(session_id)
            if session.get("forked_from"):
                self.fork_children.setdefault(session["forked_from"], []).append(session_id)

    def children(self, session_id: str, sentence_id: str) -> List[Tuple[str, str]]:
        """从「这个版本的这句话」派生出去的同一句话。"""
        result = []
        for child_id in self.import_children.get(session_id, []):
            for new_sentence, old_sentence in self.links.get(child_id, {}).items():
                if old_sentence == sentence_id:
                    result.append((child_id, new_sentence))
        # 复制保留来源版本的全文与段落结构：两个版本里编号相同的句子是同一句话。
        for child_id in self.fork_children.get(session_id, []):
            result.append((child_id, sentence_id))
        return result


def related_sentences(session_id: str, sentence_id: str) -> List[Tuple[str, str]]:
    """与「这个版本的这句话」对应的其他版本中的同一句话：[(版本 id, 句子 id)]。

    沿导入与复制关系在两个方向上遍历，只走同一位所有者的同一份文档。
    不包含出发点自身；已经不存在的版本会被跳过。
    """
    start = _session(session_id)
    if not start or not start.get("document_id"):
        return []
    from app.services.word_docs_service import get_document
    document = get_document(start.get("user_id"), start["document_id"])
    if not document:
        return []

    index = _DocumentIndex(document)
    pending: List[Tuple[str, str]] = [(session_id, sentence_id)]
    seen: Set[Tuple[str, str]] = set()
    result: List[Tuple[str, str]] = []
    while pending:
        current_id, current_sentence = pending.pop()
        if (current_id, current_sentence) in seen:
            continue
        seen.add((current_id, current_sentence))
        session = index.sessions.get(current_id)
        if not session or not _same_document(start, session):
            # 版本已删除、或不属于同一位所有者的同一份文档：跳过。
            continue
        if (current_id, current_sentence) != (session_id, sentence_id):
            result.append((current_id, current_sentence))
        # 向来源方向：导入的来源版本，或复制所基于的版本。
        source_id = session.get("linked_from") or session.get("imported_from")
        if source_id:
            old_id = index.links.get(current_id, {}).get(current_sentence)
            if old_id:
                pending.append((source_id, old_id))
        parent_id = session.get("forked_from")
        if parent_id and parent_id in index.sessions:
            # 复制所基于的版本：编号相同的句子是同一句话。来源版本已删除时不再继续。
            pending.append((parent_id, current_sentence))
        # 向派生方向：从它导入的版本，或从它复制出的草稿。
        pending.extend(index.children(current_id, current_sentence))
    return result
