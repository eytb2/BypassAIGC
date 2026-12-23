"""Word 外部导入：把外部文档作为同一文档下的新版本，并与最近版本逐句对齐。

设计要点：
- 导入生成一个新版本，而不是修改现有会话。原会话的段落结构、句子编号、导出定位
  和历史记录都不会被改动，因此不存在“前面插入段落后，旧句历史按位置混到别的句子上”的问题。
- 导入的文件原样保存为新版本的原件，导出时以它为基准，格式与内容都来自正确的原件。
- 对齐结果（相同 / 修改 / 新增 / 删除）作为导入记录保存，可随时回看。
- 新版本的句子与旧版本的句子之间的对应关系单独保存；查看句子历史时按这个对应关系
  找到旧版本中的同一句话，而不是按位置编号去猜。
"""

import json
import os
import uuid
from datetime import datetime
from typing import Dict, List, Optional

from app.services import word_compare_service as compare
from app.services.word_locks import document_lock, session_lock
from app.services.word_docs_service import _owner_id

IMPORTS_FILE = "imports.json"
IMPORTS_LIMIT = 50


def _imports_path(session_id: str) -> str:
    from app.services.word_opt_service import session_path
    return os.path.join(session_path(session_id), IMPORTS_FILE)


def _read_imports(session_id: str) -> List[Dict]:
    try:
        with open(_imports_path(session_id), "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return []
    return data if isinstance(data, list) else []


def _write_imports(session_id: str, imports: List[Dict]) -> None:
    from app.services.word_opt_service import session_path
    path = _imports_path(session_id)
    tmp = path + "." + uuid.uuid4().hex[:8] + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(imports, handle, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


def list_imports(session_id: str) -> List[Dict]:
    """某个版本的导入记录（新的在前）。"""
    return list(reversed(_read_imports(session_id)))


def import_document(base_session_id: str, user_id: int, upload_session_id: str, filename: str,
                    note: Optional[str] = None) -> Dict:
    """把外部文档导入为同一文档下的新版本，并与指定版本（base）逐句对齐。

    upload_session_id 是外部文档通过预检上传得到的临时会话；它的 original.docx 就是导入的文件。
    文件路径只在这里根据会话 id 解析，调用方不需要也不应该自己拼接路径。
    返回新版本。新版本的原件就是导入的文件本身。
    """
    import shutil
    from app.services import word_opt_service as word
    from app.services.word_docs_service import _register, registry_guard
    base = word.get_session(base_session_id)
    if base is None:
        raise LookupError("版本不存在")
    uploaded = word.get_session(upload_session_id)
    if uploaded is None:
        raise LookupError("外部文档不存在")
    if not uploaded.get("pending_link"):
        raise ValueError("外部文档必须是尚未关联的临时上传")
    if not filename.lower().endswith(".docx"):
        raise ValueError("仅支持导入 .docx 格式的 Word 文档")

    def same_owner(base_session: Dict, upload: Dict) -> bool:
        """对齐基准与外部文档必须属于同一位所有者（管理员代为操作时也一样）。"""
        return _owner_id(base_session) == _owner_id(upload)

    document_id = base.get("document_id")
    upload_owner_key = uploaded.get("owner_key")
    with registry_guard(user_id, document_id):
        with session_lock(base_session_id):
            base = word.get_session(base_session_id)
            if base is None:
                raise LookupError("版本不存在")
            # 临时上传在进入锁之前可能已经被确认关联或删除：在锁内重新读取并校验状态。
            uploaded = word.get_session(upload_session_id)
            if uploaded is None:
                raise LookupError("外部文档不存在")
            if not uploaded.get("pending_link"):
                raise ValueError("外部文档必须是尚未关联的临时上传")
            if not same_owner(base, uploaded):
                raise ValueError("外部文档与对齐基准必须属于同一位所有者")
            file_path = os.path.join(word.session_path(upload_session_id), "original.docx")
            new_session = word.parse_docx_to_session(
                file_path, filename, processing_mode=base.get("processing_mode", "paper_polish_enhance"),
                user_id=user_id, user_email=base.get("user_email"))
            new_id = new_session["session_id"]
            try:
                # 导入的文件就是这个版本的原件：保留它原本的格式与内容。
                source_dir = word.session_path(new_id)
                shutil.copyfile(file_path, os.path.join(source_dir, "original.docx"))
                alignment = compare.compare_sessions(base, new_session)
                _carry_over_changes(base, new_session, alignment)
                new_session.update({
                    "status": "processing",
                    "progress": 10.0,
                    "current_stage": "scanning",
                    "current_position": 0,
                    "completed_at": None,
                    "error_message": None,
                    "locked": False,
                    "locked_at": None,
                    "imported_from": base_session_id,
                    "generation_started": False,
                })
                new_session["pending_link"] = False
                # 导入的是更新的版本：排在最后。它与来源版本的对应关系记录在
                # imported_from 与逐句对齐关系里，不靠在列表中的位置来表达。
                _register(new_session, user_id, document_id=document_id,
                          kind="import", label=note or f"导入自 {filename}")
                word.save_session(new_session)
                _write_imports(new_id, [{
                    "id": uuid.uuid4().hex[:12],
                    "at": datetime.utcnow().isoformat(),
                    "filename": filename,
                    "base_session_id": base_session_id,
                    "counts": alignment["counts"],
                    # 超出逐句配对计算上限的替换块数量：这些块没有逐句对应关系，界面需要明确提示。
                    "limited_blocks": alignment.get("limited_blocks", 0),
                    "note": note or "",
                }])
                _write_links(new_id, alignment)
            except Exception:
                # 导入中途失败时清理刚创建的会话目录，不留下半成品版本。
                word.delete_session(new_id, user_id=user_id)
                raise
    # 导入完成后，临时上传不再需要：它已经作为新版本的原件保存。
    # 临时上传由当前调用账号创建：删除时带上它的账号身份指纹，与上传时的校验一致。
    from app.services.word_identity import session_owned_by_identity
    if uploaded is not None and session_owned_by_identity(uploaded, user_id, upload_owner_key):
        word.delete_session(upload_session_id, user_id=user_id, owner_key=upload_owner_key)
    return word.get_session(new_id)


def _carry_over_changes(base: Dict, new_session: Dict, alignment: Dict) -> None:
    """沿对齐关系处理最近版本里已做的修改，并把外部文档带来的改动记入句子历史。

    外部文档里的同一句话与最近版本（base）这一句相比有三种情况，需要比较三方文字来区分：
    - 与最近版本的当前文字相同：外部文档已包含这次修改，新版本沿用为「已采纳」。
    - 与最初的原文相同：外部文档保留的是原来的写法，系统里的修改不带到新版本
      （以外部文档为准；之前的修改仍可在跨版本历史中查看）。
    - 与两者都不同：用户在外部又改了这句，以外部的新文字为准，并记入新版本的历史。
    没有对应旧句的新增句子如果与原文不同，同样记为外部修改。
    """
    from app.services.word_edit_service import record_history
    base_sentences = {s["id"]: s for p in base["paragraphs"] for s in p["sentences"]}
    new_sentences = {s["id"]: s for p in new_session["paragraphs"] for s in p["sentences"]}
    session_id = new_session["session_id"]
    for row in alignment["rows"]:
        old, new = row.get("old"), row.get("new")
        if not new:
            continue
        source = base_sentences.get(old["sentence_id"]) if old else None
        target = new_sentences.get(new["sentence_id"])
        if not target:
            continue
        if source and source.get("needs_mod"):
            # 最近版本里这一句需要优化：外部文档中对应的句子同样标记为待优化。
            target["needs_mod"] = True
        external_text = target["original_text"]
        if source is None:
            # 外部新增的句子：外部文档就是它的原件，没有「之前的写法」。
            continue
        if external_text == source["original_text"]:
            # 外部文档保留最初的写法：不沿用系统里的修改，也不记历史（文字没有变化）。
            continue
        if external_text == source.get("current_text", source["original_text"]):
            # 外部文档已经包含这次修改：沿用为已采纳，并带上它采用的方案编号。
            target["current_text"] = external_text
            target["is_applied"] = True
            target["selected_suggestion_id"] = source.get("selected_suggestion_id")
            continue
        # 外部文档里这一句与最近版本和最初原文都不同：记为一次外部修改。
        if external_text != source["original_text"]:
            record_history(session_id, target["id"], source["original_text"], external_text, "import",
                           {"source_session_id": base["session_id"], "source_sentence_id": source["id"]})
    new_session["need_mod_count"] = sum(
        1 for p in new_session["paragraphs"] for s in p["sentences"] if s.get("needs_mod"))
    new_session["total_to_process"] = new_session["need_mod_count"]
    new_session["modified_count"] = sum(
        1 for p in new_session["paragraphs"] for s in p["sentences"] if s.get("is_applied"))


def _links_path(session_id: str) -> str:
    from app.services.word_opt_service import session_path
    return os.path.join(session_path(session_id), "sentence_links.json")


def _write_links(session_id: str, alignment: Dict) -> None:
    """保存新版本句子与旧版本句子的对应关系（只保存互相对应的句子）。"""
    links = {}
    for row in alignment["rows"]:
        old, new = row.get("old"), row.get("new")
        if old and new and row["type"] in ("same", "modified"):
            links[new["sentence_id"]] = old["sentence_id"]
    path = _links_path(session_id)
    tmp = path + "." + uuid.uuid4().hex[:8] + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(links, handle, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


def linked_sentence_ids(session_id: str, sentence_id: str) -> List[str]:
    """新版本中的这句话，在导入来源版本中对应哪一句（按对齐关系，而不是按位置）。

    返回 [(来源版本 id, 来源句子 id)]。
    """
    from app.services.word_opt_service import get_session
    session = get_session(session_id)
    if not session:
        return []
    source_id = session.get("imported_from")
    if not source_id:
        return []
    try:
        with open(_links_path(session_id), "r", encoding="utf-8") as handle:
            links = json.load(handle)
    except (OSError, ValueError):
        return []
    old_id = links.get(sentence_id)
    return [(source_id, old_id)] if old_id else []
