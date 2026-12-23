"""Word 文档工作台：按用户归集的稳定 document_id、版本父子关系与上传预检。

存储约定（均为新增文件，不改动旧会话格式）：
- word_sessions/<session_id>/session.json            旧格式会话（新增字段均为可选）
- word_sessions/<session_id>/fingerprint.json         正文指纹（懒生成）
- word_documents/<user_id>/<document_id>.json          文档登记：名称、版本列表、导入历史
"""

import json
import os
import re
import threading
import uuid
from datetime import datetime
from typing import Dict, List, Optional

from app.services import word_fingerprint as fp
from app.services.word_locks import InvalidIdentifier, document_lock, lock_for, valid_document_id
from app.services.word_identity import session_owned_by_identity, current_owner_key

DOCS_ROOT = os.path.join(os.environ.get("DATA_DIR") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))), "data"),
    "word_documents")
INDEX_NAME = "index.json"
NAME_MAX_LEN = 120
# 相似度分级阈值
THRESHOLD_STRONG = 0.90
THRESHOLD_HINT = 0.70
MAX_CANDIDATES = 5


def _user_dir(user_id: int) -> str:
    return os.path.join(DOCS_ROOT, str(int(user_id)))


def _atomic_write_json(path: str, data) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path = path + "." + uuid.uuid4().hex[:8] + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp_path, path)


def _read_json(path: str) -> Optional[Dict]:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def new_document_id() -> str:
    return uuid.uuid4().hex


def valid_name(name) -> Optional[str]:
    cleaned = (name or "").strip()
    if not cleaned or len(cleaned) > NAME_MAX_LEN:
        return None
    if re.search(r"[\\/\x00-\x1f]", cleaned):
        return None
    return cleaned


def _doc_path(user_id: int, document_id: str) -> str:
    # 文档 id 来自客户端请求：只接受规范格式，并确保路径不超出该用户自己的登记目录。
    valid_document_id(document_id)
    base = os.path.realpath(_user_dir(user_id))
    path = os.path.realpath(os.path.join(base, document_id + ".json"))
    if os.path.commonpath([base, path]) != base:
        raise InvalidIdentifier("文档标识不合法")
    return path
    # 路径已在上方校验并返回。


def _write_doc(user_id: int, document_id: str, doc: Dict) -> None:
    doc["updated_at"] = datetime.utcnow().isoformat()
    _atomic_write_json(_doc_path(user_id, document_id), doc)


def _read_doc(user_id: int, document_id: str) -> Optional[Dict]:
    # 只读操作：文档 id 不合法时按「文档不存在」处理，不向调用方抛出异常。
    try:
        path = _doc_path(user_id, document_id)
    except InvalidIdentifier:
        return None
    doc = _read_json(path)
    if not doc:
        return None
    doc.setdefault("versions", [])
    doc.setdefault("imports", [])
    return doc


def document_belongs_to(doc: Dict, user_id: int, owner_key: Optional[str]) -> bool:
    """登记及各实际存在的版本必须属于同一账号，拒绝身份不明的旧登记。"""
    if not owner_key or doc.get("user_id") != user_id:
        return False
    if doc.get("owner_key") and doc["owner_key"] != owner_key:
        return False
    from app.services.word_opt_service import session_summary
    verified = False
    for version in doc.get("versions", []):
        summary = session_summary(version.get("session_id"))
        if summary is None:
            continue
        if not session_owned_by_identity(summary, user_id, owner_key):
            return False
        verified = True
    return verified


def registry_guard(user_id: int, *document_ids: Optional[str]):
    """按账号、文档、会话顺序加锁，防止登记和移动同时修改同一索引。"""
    from contextlib import ExitStack
    stack = ExitStack()
    stack.enter_context(lock_for(("registry", int(user_id))))
    for document_id in sorted({d for d in document_ids if d}):
        stack.enter_context(document_lock(document_id))
    return stack


def _register(session: Dict, user_id: int, document_id: Optional[str] = None,
              parent_session_id: Optional[str] = None, kind: str = "upload",
              label: Optional[str] = None, source_name: Optional[str] = None) -> Dict:
    """把会话登记进用户的文档（调用方需持有 session 对应的 document 锁）。"""
    document_id = document_id or session.get("document_id") or new_document_id()
    session["document_id"] = document_id
    session.setdefault("original_filename", session.get("filename"))
    doc = _read_doc(user_id, document_id)
    if doc and session.get("owner_key") and not document_belongs_to(doc, user_id, session["owner_key"]):
        raise LookupError("目标文档不存在")
    if doc and session.get("owner_key"):
        doc["owner_key"] = session["owner_key"]
    if doc is None:
        doc = {
            "document_id": document_id,
            "user_id": user_id,
            **({"owner_key": session["owner_key"]} if session.get("owner_key") else {}),
            "name": session.get("original_filename") or session.get("filename") or "未命名文档",
            "created_at": datetime.utcnow().isoformat(),
            "updated_at": None,
            "versions": [],
            "imports": [],
        }
    versions = doc["versions"]
    versions.sort(key=lambda v: v.get("order", 0))
    if not any(v["session_id"] == session["session_id"] for v in versions):
        # 派生关系只由父版本记录，分支复制不能改变之前的版本顺序。
        versions.append({
            "session_id": session["session_id"],
            "parent_session_id": parent_session_id,
            "kind": kind,
            "label": label,
            "source_name": source_name,
            "created_at": session.get("created_at") or datetime.utcnow().isoformat(),
        })
        for idx, v in enumerate(versions):
            v["order"] = idx
    if not doc.get("name"):
        doc["name"] = session.get("original_filename") or session.get("filename") or "未命名文档"
    _write_doc(user_id, document_id, doc)
    return doc


def get_document(user_id: int, document_id: str) -> Optional[Dict]:
    """读取文档登记（无写操作，不加锁）。"""
    return _read_doc(user_id, document_id)


def session_meta(session_id: str) -> Optional[Dict]:
    """会话的展示用元数据（不含正文）。"""
    from app.services.word_opt_service import session_summary
    summary = session_summary(session_id)
    if not summary:
        return None
    return {
        "session_id": session_id,
        "document_id": summary.get("document_id"),
        "revision": summary.get("revision", 0),
        "original_filename": summary.get("original_filename") or summary.get("filename"),
        "filename": summary.get("filename"),
        "status": summary.get("status"),
        "progress": summary.get("progress"),
        "need_mod_count": summary.get("need_mod_count", 0),
        "modified_count": summary.get("modified_count", 0),
        "created_at": summary.get("created_at"),
        "processing_mode": summary.get("processing_mode"),
        "locked": bool(summary.get("locked", False)),
        "note": summary.get("note"),
        "check_rate": summary.get("check_rate"),
        "aigc_rate": summary.get("aigc_rate"),
        "review_marks": summary.get("review_marks", []),
    }


def _fingerprint_of(session_id: str) -> Optional[Dict]:
    """读取会话指纹，没有或已过期时根据当前正文重新生成并落盘。

    已改正文会随采纳/手改/恢复而变化，因此以「已改正文哈希」校验缓存是否仍然有效。
    """
    from app.services.word_opt_service import DATA_DIR, get_session
    from app.services.word_opt_service import session_path
    try:
        session_dir = session_path(session_id)
    except InvalidIdentifier:
        return None
    session = get_session(session_id)
    if not session:
        return None
    current = "".join(
        "".join(s.get("current_text", s.get("original_text", "")) for s in p.get("sentences", []))
        for p in session["paragraphs"])
    cached = fp.load_fingerprint(session_dir)
    if cached and cached.get("norm_cur") == fp.text_digest(current):
        return cached
    sha256 = None
    try:
        sha256 = fp.file_sha256(os.path.join(session_dir, "original.docx"))
    except OSError:
        sha256 = None
    fingerprint = fp.build_fingerprint(
        session.get("original_filename") or session.get("filename"), session["paragraphs"], sha256)
    fp.save_fingerprint(session_dir, fingerprint)
    return fingerprint


def _owned_sessions(user_id: int, owner_key: Optional[str] = None) -> List[Dict]:
    """该用户的全部会话摘要（含尚未归入文档的旧会话）。

    带有账号身份指纹的会话必须与调用账号的指纹一致；见 word_identity。
    """
    from app.services.word_opt_service import list_sessions
    return list_sessions(user_id=user_id, is_admin=False, owner_key=owner_key)


def _adopt_legacy(user_id: int, owner_key: Optional[str] = None) -> None:
    """把该用户尚未归入文档的旧会话登记进文档。

    仅新增登记文件并给会话补 document_id 字段，不改动正文、建议等其他数据；
    相同原件哈希的旧会话归并为同一文档的多个版本。
    """
    from app.services.word_opt_service import get_session, save_session
    from app.services.word_locks import session_lock
    # 仅归集没有 document_id 且不属于「等待用户确认关联」的会话。
    pending = [s for s in _owned_sessions(user_id=user_id, owner_key=owner_key)
               if not s.get("document_id") and not s.get("pending_link")]
    by_sha: Dict[str, str] = {}
    # 可重入锁：由 list_documents 调用时已持有，独立调用时在此获取。
    with registry_guard(user_id):
        for summary in sorted(pending, key=lambda s: s.get("created_at") or ""):
            sid = summary["session_id"]
            with session_lock(sid):
                session = get_session(sid)
                if not session or session.get("document_id"):
                    continue
                if not session_owned_by_identity(session, user_id, owner_key):
                    continue
                session["owner_key"] = owner_key
                fingerprint = _fingerprint_of(sid) or {}
                document_id = by_sha.get(fingerprint.get("sha256") or "")
                if document_id:
                    parent = _read_doc(user_id, document_id)["versions"][-1]["session_id"]
                    _align_link(session, parent)
                else:
                    parent = None
                _register(session, user_id, document_id=document_id, parent_session_id=parent)
                if fingerprint.get("sha256"):
                    by_sha.setdefault(fingerprint["sha256"], session["document_id"])
                save_session(session)


def list_documents(user_id: int, owner_key: Optional[str] = None) -> List[Dict]:
    """工作台列表：每个文档一条，展开可见各版本。"""
    with registry_guard(user_id):
        _adopt_legacy(user_id, owner_key)
        result = []
        try:
            files = sorted(os.listdir(_user_dir(user_id)))
        except OSError:
            return result
        for fname in files:
            if not fname.endswith(".json"):
                continue
            doc = _read_doc(user_id, fname[:-5])
            if not doc or not document_belongs_to(doc, user_id, owner_key):
                continue
            versions = []
            for version in sorted(doc["versions"], key=lambda v: v.get("order", 0)):
                meta = session_meta(version["session_id"])
                if not meta or meta["document_id"] != doc["document_id"]:
                    continue
                meta["parent_session_id"] = version.get("parent_session_id")
                meta["kind"] = version.get("kind", "upload")
                meta["label"] = version.get("label")
                versions.append(meta)
            if not versions:
                continue
            result.append({
                "document_id": doc["document_id"],
                "name": doc.get("name"),
                "created_at": doc.get("created_at"),
                "updated_at": doc.get("updated_at"),
                "versions": versions,
                "imports": doc.get("imports", []),
            })
    result.sort(key=lambda d: d.get("updated_at") or "", reverse=True)
    return result


def repair_registry(user_id: Optional[int] = None) -> Dict:
    """核对文档登记与实际存在的会话，并修复不一致之处。返回每类修复的数量。

    只做可以确定正确的修复，不改动任何会话正文：
    - 删除指向「会话已不存在」的版本条目；文档因此变空时移除登记文件；
    - 合并同一版本重复出现的条目；
    - 会话记录的 document_id 与登记不一致时，以登记为准改回会话（会话仍登记在某份文档下），
      会话不在任何登记里时清掉它记录的 document_id。
    会话目录存在但暂时读不出来（例如正在写入）时不做处理，避免误删。
    """
    report = {"removed_dangling": 0, "merged_duplicates": 0, "fixed_document_id": 0, "removed_empty_documents": 0}
    if user_id is None:
        try:
            user_ids = [int(name) for name in os.listdir(DOCS_ROOT) if name.isdigit()]
        except OSError:
            return report
    else:
        user_ids = [int(user_id)]
    from app.services.word_opt_service import get_session, save_session, list_sessions
    from app.services.word_locks import session_lock
    for owner in user_ids:
        key = current_owner_key(owner)
        if not key:
            continue
        with registry_guard(owner):
            registered: Dict[str, str] = {}
            try:
                files = sorted(os.listdir(_user_dir(owner)))
            except OSError:
                continue
            for fname in files:
                if not fname.endswith(".json"):
                    continue
                document_id = fname[:-5]
                try:
                    doc = _read_doc(owner, document_id)
                except InvalidIdentifier:
                    continue
                if not doc or doc.get("user_id") != owner or doc.get("owner_key") not in (None, key):
                    continue
                changed = False
                versions, seen = [], set()
                for version in doc.get("versions", []):
                    session_id = version.get("session_id")
                    if not session_id or session_id in seen:
                        # 同一版本重复登记：只保留第一条。
                        if session_id in seen:
                            report["merged_duplicates"] += 1
                        changed = True
                        continue
                    try:
                        session = get_session(session_id)
                    except InvalidIdentifier:
                        session = None
                    if session is None:
                        if os.path.isdir(os.path.join(_sessions_root(), str(session_id))):
                            # 目录还在但暂时读不出来：可能正在写入，不做处理。
                            versions.append(version)
                            seen.add(session_id)
                            continue
                        report["removed_dangling"] += 1
                        changed = True
                        continue
                    if not session_owned_by_identity(session, owner, key):
                        # 不认领归属存疑的文件，也不删除其原登记。
                        versions.append(version)
                        seen.add(session_id)
                        continue
                    if session_id in registered or session.get("pending_link"):
                        changed = True
                        continue
                    seen.add(session_id)
                    registered[session_id] = document_id
                    versions.append(version)
                if not versions:
                    # 文档下已经没有任何存在的版本：移除登记文件。
                    try:
                        os.remove(_doc_path(owner, document_id))
                    except OSError:
                        pass
                    report["removed_empty_documents"] += 1
                    continue
                for idx, version in enumerate(versions):
                    version["order"] = idx
                    parent = version.get("parent_session_id")
                    if parent and parent not in seen:
                        # 父版本已不存在：保留这个版本，只去掉指向它的父子关系。
                        version["parent_session_id"] = None
                        changed = True
                doc["versions"] = versions
                if changed:
                    _write_doc(owner, document_id, doc)
            # 会话自己记录的 document_id 必须与登记一致。
            for summary in list_sessions(user_id=owner, is_admin=False, owner_key=key):
                session_id = summary.get("session_id")
                if not session_id or session_id in registered:
                    continue
                try:
                    with session_lock(session_id):
                        session = get_session(session_id)
                        if session is not None and session.get("document_id"):
                            session.pop("document_id", None)
                            save_session(session)
                            report["fixed_document_id"] += 1
                except InvalidIdentifier:
                    continue
            for session_id, document_id in registered.items():
                try:
                    with session_lock(session_id):
                        session = get_session(session_id)
                        if session is not None and session.get("document_id") != document_id:
                            session["document_id"] = document_id
                            save_session(session)
                            report["fixed_document_id"] += 1
                except InvalidIdentifier:
                    continue
    return report


def _sessions_root() -> str:
    from app.services.word_opt_service import DATA_DIR
    return DATA_DIR


def rename_document(user_id: int, document_id: str, name: str, owner_key: Optional[str] = None) -> Dict:
    """重命名文档（仅改登记名称，保留各版本上传原名）。"""
    clean = valid_name(name)
    if not clean:
        raise ValueError("文档名称不能为空、不能超过 120 字且不能包含斜杠或控制字符")
    with registry_guard(user_id, document_id):
        doc = _read_doc(user_id, document_id)
        if not doc or not document_belongs_to(doc, user_id, owner_key):
            raise LookupError("文档不存在")
        doc["name"] = clean
        _write_doc(user_id, document_id, doc)
    return doc


def _remove_from_doc(doc: Dict, session_id: str) -> None:
    doc["versions"] = [v for v in doc["versions"] if v["session_id"] != session_id]
    for idx, v in enumerate(doc["versions"]):
        v["order"] = idx
        if v.get("parent_session_id") == session_id:
            v["parent_session_id"] = None


def _unlink(session: Dict, user_id: int) -> None:
    """把会话从其文档移出（调用方持有源文档锁）。"""
    from app.services.word_opt_service import save_session
    old_document_id = session.get("document_id")
    if old_document_id:
        doc = _read_doc(user_id, old_document_id)
        if doc:
            _remove_from_doc(doc, session["session_id"])
            if doc["versions"]:
                _write_doc(user_id, old_document_id, doc)
            else:
                try:
                    os.remove(_doc_path(user_id, old_document_id))
                except OSError:
                    pass
    session.pop("document_id", None)
    session.pop("linked_from", None)
    session.pop("forked_from", None)
    session.pop("imported_from", None)
    save_session(session)


def would_cycle(doc: Dict, session_id: str, parent_session_id: Optional[str]) -> bool:
    """把 session_id 的父版本设为 parent_session_id 之后，版本树里是否会出现环。

    版本之间只通过 parent_session_id 表达「派生自」的关系（复制与链接都会写入它）。
    自己不能是自己的父版本；父版本也不能是自己的后代，否则沿父版本回溯会无限循环。
    """
    if not parent_session_id:
        return False
    if parent_session_id == session_id:
        return True
    children: Dict[str, set] = {}
    for version in doc.get("versions", []):
        parent = version.get("parent_session_id")
        if parent:
            children.setdefault(parent, set()).add(version["session_id"])
    stack, seen = [session_id], set()
    while stack:
        current = stack.pop()
        if current == parent_session_id:
            return True
        if current in seen:
            continue
        seen.add(current)
        stack.extend(children.get(current, ()))
    return False


def _align_link(session, parent_id):
    """显式关联保留上传的正文，只记录可对齐的句子，不按位置猜测。"""
    from app.services.word_compare_service import compare_sessions
    from app.services.word_import_service import _write_links
    from app.services.word_opt_service import get_session
    session.pop("linked_from", None)
    if not parent_id:
        return
    parent = get_session(parent_id)
    if not parent or not session_owned_by_identity(parent, session["user_id"], session.get("owner_key")):
        raise LookupError("父版本不存在")
    _write_links(session["session_id"], compare_sessions(parent, session))
    session["linked_from"] = parent_id


def link_session(user_id: int, session_id: str, document_id: str,
                 parent_session_id: Optional[str] = None) -> Dict:
    """把会话移动到目标文档（从原文档移出，成为目标文档的新版本）。

    被移动的会话与目标文档必须属于同一位所有者，因此不会把不同用户的文档串联起来。
    源文档与目标文档的锁按 id 排序后依次获取，避免两个相反方向的移动互相死锁。
    """
    from app.services.word_opt_service import get_session, save_session
    from app.services.word_locks import session_lock
    source = get_session(session_id)
    if not source:
        raise LookupError("会话不存在")
    owner_id = _owner_id(source)
    if owner_id != int(user_id):
        raise LookupError("目标文档不存在")
    with registry_guard(user_id, document_id, source.get("document_id")):
        with session_lock(session_id):
            session = get_session(session_id)
            if not session:
                raise LookupError("会话不存在")
            key = current_owner_key(user_id, session)
            if not key or session.get("pending_link"):
                raise LookupError("请先确认上传")
            session["owner_key"] = key
            target = _read_doc(user_id, document_id)
            if not target or not document_belongs_to(target, user_id, key):
                raise LookupError("目标文档不存在")
            if parent_session_id and not any(
                    v["session_id"] == parent_session_id for v in target["versions"]):
                raise ValueError("父版本不属于目标文档")
            if would_cycle(target, session_id, parent_session_id):
                raise ValueError("父版本不能是它自己或它的后续版本")
            if session.get("document_id") != document_id:
                _unlink(session, user_id)
                _align_link(session, parent_session_id)
                _register(session, user_id, document_id=document_id,
                          parent_session_id=parent_session_id, kind="linked")
            else:
                version = next((v for v in target["versions"]
                                if v["session_id"] == session_id), None)
                if version is not None:
                    version["parent_session_id"] = parent_session_id
                _write_doc(user_id, document_id, target)
            save_session(session)
    return _read_doc(user_id, document_id)


def owns_document(user_id: int, session_id: str) -> bool:
    """会话是否属于该用户（用于阻止管理员把别人的会话移入自己的文档）。"""
    from app.services.word_opt_service import get_session
    session = get_session(session_id)
    return bool(session) and _owner_id(session) == int(user_id)

def unlink_session(user_id: int, session_id: str, owner_key: Optional[str] = None) -> Dict:
    """解除会话的关联：从文档移出后成为其所有者名下的独立文档。"""
    from app.services.word_opt_service import get_session, save_session
    from app.services.word_locks import document_lock, session_lock
    source = get_session(session_id)
    if not source:
        raise LookupError("会话不存在")
    source_document_id = source.get("document_id")
    if not source_document_id:
        raise ValueError("该版本尚未关联任何文档")
    # 解除后会成为独立的新文档，因此同时持有源文档锁与所有者的登记锁（顺序固定）。
    with registry_guard(user_id, source_document_id):
        with session_lock(session_id):
            session = get_session(session_id)
            if not session or not session_owned_by_identity(session, user_id, owner_key):
                raise LookupError("会话不存在")
            session["owner_key"] = owner_key
            _unlink(session, user_id)
            _register(session, user_id, document_id=None, kind="unlinked")
            save_session(session)
    return _read_doc(user_id, session["document_id"])

def classify(score: float) -> str:
    """相似度分级：exact(100%) / strong(>=90%) / hint(70~90%) / independent(<70%)。"""
    if score >= 1.0:
        return "exact"
    if score >= THRESHOLD_STRONG:
        return "strong"
    if score >= THRESHOLD_HINT:
        return "hint"
    return "independent"


def precheck_upload(user_id: int, filename: str, paragraphs, sha256: Optional[str] = None,
                    exclude_session_id: Optional[str] = None, owner_key: Optional[str] = None) -> Dict:
    """上传预检：在本人范围内比较原件哈希、规范化正文与相似度（不调用模型）。

    返回候选列表（按相似度降序），每个候选都带 document_id 供用户确认关联。
    是否关联由用户确认，预检不会把新上传的文件归入任何文档。
    """
    from app.services.word_opt_service import list_sessions
    with registry_guard(user_id):
        # 旧会话补登记（幂等），保证候选都能提供可关联的 document_id。
        _adopt_legacy(user_id, owner_key)
    new_fp = fp.build_fingerprint(filename, paragraphs, sha256=sha256)
    new_name = fp.normalize_name(filename)
    candidates = []
    for summary in list_sessions(user_id=user_id, is_admin=False, owner_key=owner_key):
        sid = summary["session_id"]
        if exclude_session_id and sid == exclude_session_id:
            # 刚上传的会话本身不能成为自己的候选。
            continue
        if summary.get("pending_link"):
            # 用户尚未确认关联（或已放弃）的上传不参与匹配。
            continue
        existing = _fingerprint_of(sid)
        if not existing:
            continue
        score = fp.similarity_of(new_fp, existing)
        if score < THRESHOLD_HINT:
            continue
        meta = session_meta(sid)
        meta["score"] = score
        meta["level"] = classify(score)
        meta["name_match"] = bool(new_name) and new_name == existing.get("name_norm")
        meta["title_match"] = bool(new_fp["title"]) and new_fp["title"] == existing.get("title")
        candidates.append(meta)
    candidates.sort(key=lambda c: (c["score"], c["name_match"], c["title_match"]), reverse=True)
    return {
        "candidates": candidates[:MAX_CANDIDATES],
        "suggestion": candidates[0]["level"] if candidates else "independent",
    }


def attach_session(user_id: int, session_id: str, document_id: Optional[str] = None,
                   parent_session_id: Optional[str] = None) -> Dict:
    """上传确认后，把新会话登记到文档（新建文档，或作为已有文档的新版本）。

    只负责「首次登记」：
    - 会话已属于同一文档：幂等返回，不重复登记。
    - 会话已属于其他文档：拒绝。已登记的会话不能同时出现在两个文档里，请改用移动关联。
    无论操作人是谁，登记都记在会话所有者名下：管理员可以代为操作，
    但不会把别人的会话登记到管理员自己的文档里。
    """
    from app.services.word_opt_service import get_session, save_session
    from app.services.word_locks import session_lock
    session = get_session(session_id)
    if not session:
        raise LookupError("会话不存在")
    owner_id = _owner_id(session)
    with registry_guard(owner_id, document_id):
        with session_lock(session_id):
            session = get_session(session_id)
            if not session:
                raise LookupError("会话不存在")
            key = current_owner_key(user_id, session)
            if not key:
                raise LookupError("会话不存在")
            session["owner_key"] = key
            current = session.get("document_id")
            if current:
                if document_id is None or current == document_id:
                    existing = _read_doc(owner_id, current)
                    if not existing or not document_belongs_to(existing, owner_id, key):
                        raise LookupError("目标文档不存在")
                    return existing
                raise ValueError("该版本已关联到其他文档，如需调整请使用移动关联")
            if document_id:
                target = _read_doc(owner_id, document_id)
                if not target or not document_belongs_to(target, owner_id, key):
                    raise LookupError("目标文档不存在")
                if parent_session_id and not any(
                        v["session_id"] == parent_session_id for v in target["versions"]):
                    raise ValueError("父版本不属于目标文档")
                if would_cycle(target, session_id, parent_session_id):
                    raise ValueError("父版本不能是它自己或它的后续版本")
            if parent_session_id and not document_id:
                raise ValueError("请指定父版本所属文档")
            _align_link(session, parent_session_id)
            _register(session, owner_id, document_id=document_id,
                      parent_session_id=parent_session_id, kind="upload")
            session.pop("pending_link", None)
            session.pop("needs_link_confirm", None)
            save_session(session)
    return _read_doc(owner_id, session["document_id"])


def _owner_id(session: Dict) -> int:
    """会话所有者的用户 id。没有所有者的旧会话按 0 处理（仅管理员可见）。"""
    try:
        return int(session.get("user_id") or 0)
    except (TypeError, ValueError):
        return 0

def remove_registration(session: Dict, user_id: Optional[int], is_admin: bool = False,
                        owner_key: Optional[str] = None) -> None:
    """删除会话前，把它从所属文档的版本列表中移出（文档为空时移除登记）。"""
    from app.services.word_locks import document_lock
    document_id = session.get("document_id")
    if not document_id:
        return
    from app.services.word_identity import session_owned_by_identity
    owner_id = session.get("user_id")
    if owner_id is None:
        return
    if not is_admin and user_id is not None and \
            not session_owned_by_identity(session, user_id, owner_key):
        return
    with document_lock(document_id):
        doc = _read_doc(owner_id, document_id)
        if not doc:
            return
        _remove_from_doc(doc, session["session_id"])
        if doc["versions"]:
            _write_doc(owner_id, document_id, doc)
        else:
            try:
                os.remove(_doc_path(owner_id, document_id))
            except OSError:
                pass
