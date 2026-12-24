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
from app.services import word_revision_service as revision
from app.services.word_locks import session_lock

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
    from app.services.word_identity import current_owner_key, session_owned_by_identity
    base = word.get_session(base_session_id)
    if not base or base.get("pending_link") or base_session_id == upload_session_id:
        raise LookupError("来源版本不存在")
    if not filename.lower().endswith(".docx"):
        raise ValueError("仅支持导入 .docx 格式的 Word 文档")
    # 按登记、父版本、待确认文件依次上锁。导入、取消及确认只能成功一次。
    with registry_guard(user_id, base.get("document_id")), session_lock(base_session_id), session_lock(upload_session_id):
        base = word.get_session(base_session_id)
        uploaded = word.get_session(upload_session_id)
        if not base or not uploaded or base.get("pending_link"):
            raise LookupError("来源版本或外部文档不存在")
        key = current_owner_key(user_id, base)
        if not key or not session_owned_by_identity(uploaded, user_id, key):
            raise LookupError("外部文档不存在")
        if not uploaded.get("pending_link") or uploaded.get("document_id"):
            raise ValueError("请重新上传外部文档")
        if not base.get("document_id"):
            base["owner_key"] = key
            _register(base, user_id)
            word.save_session(base)
        path = os.path.join(word.session_path(upload_session_id), "original.docx")
        draft = word.parse_docx_to_session(
            path, filename, processing_mode=base.get("processing_mode", "paper_polish_enhance"),
            protected_terms=base.get("protected_terms"),
            user_id=user_id, user_email=base.get("user_email"), owner_key=key, persist=False)
        new_id = draft["session_id"]
        try:
            alignment = compare.compare_sessions(base, draft, import_preview=True)
            _carry_over_changes(base, draft, alignment)
            if draft["processing_mode"] == revision.MODE:
                # Preserve accepted changes from the source. Only scan new external text locally.
                selected = {s["id"] for p in draft["paragraphs"] for s in p["sentences"] if not s["is_applied"]}
                revision.prepare(draft, selected)
            now = datetime.utcnow().isoformat()
            draft.update(imported_from=base_session_id, generation_started=False, pending_link=False)
            if not draft["total_to_process"]:
                draft.update(status="completed", progress=100.0, current_stage="completed",
                             completed_at=now, current_position=0)
            _write_imports(new_id, [{
                "id": uuid.uuid4().hex[:12], "at": now, "filename": filename,
                "base_session_id": base_session_id, "counts": alignment["counts"],
                "limited_blocks": alignment.get("limited_blocks", 0), "note": note or "",
            }])
            _write_links(new_id, alignment)
            _register(draft, user_id, document_id=base["document_id"], parent_session_id=base_session_id,
                      kind="import", label=note or f"导入自 {filename}")
            word.save_session(draft)
        except Exception:
            from app.services.word_docs_service import remove_registration
            remove_registration(draft, user_id, owner_key=key)
            shutil.rmtree(word.session_path(new_id), ignore_errors=True)
            raise
        word.delete_session(upload_session_id, user_id=user_id, owner_key=key, pending_only=True)
        return draft


def _carry_over_changes(base: Dict, new_session: Dict, alignment: Dict) -> None:
    """外部原句未动时继承父版改写，另有修改时记录父版当前文字到外部文字的变化。"""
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
        current = source.get("current_text", source["original_text"])
        direct = new_session.get("processing_mode") == revision.MODE
        if direct and external_text == current:
            continue
        # A new document can put a previously editable sentence in a field, drawing
        # or equation. Apply exactly the carry-over decision shown in the preview.
        keep = row.get("preserve") if direct else external_text in (source["original_text"], current)
        if keep:
            target["current_text"] = current
            target["is_applied"] = source.get("is_applied", False) or external_text != current
            target["selected_suggestion_id"] = None
            if direct and source.get("fragment_edits"):
                target["fragment_edits"] = source["fragment_edits"]
        else:
            record_history(session_id, target["id"], current, external_text, "import",
                           {"source_session_id": base["session_id"], "source_sentence_id": source["id"]})
    new_session["need_mod_count"] = sum(
        1 for p in new_session["paragraphs"] for s in p["sentences"] if s.get("needs_mod") and not s.get("is_applied"))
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
