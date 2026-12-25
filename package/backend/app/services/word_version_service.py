"""Word 内部版本：定稿锁定、版本元数据、从任意版本复制为新草稿、段句对比。

版本即一个 Word 会话（session）；同一文档的多个版本通过 document_id 归集。
"""

import copy
import uuid
from datetime import datetime
from typing import Dict, List, Optional

from app.services.word_edit_service import edit_session
from app.services.word_locks import session_lock
from app.services import word_revision_service as revision

SCORE_FIELDS = ("check_rate", "aigc_rate")
SCORE_MIN, SCORE_MAX = 0.0, 100.0
NOTE_MAX_LEN = 2000
MARK_TYPES = ("pending", "done", "skipped")


def _score(value) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError("比率必须是 0~100 之间的数字")
    if number < SCORE_MIN or number > SCORE_MAX:
        raise ValueError("比率必须是 0~100 之间的数字")
    return round(number, 1)


def set_locked(session_id: str, locked: bool, expect_revision: Optional[int] = None) -> Optional[Dict]:
    """定稿锁定 / 解锁。锁定后正文不可修改，仍可录入查重率、AIGC 率与备注。"""

    def mutate(session: Dict) -> None:
        if locked and session.get("processing_mode") == revision.MODE and session.get("status") == "processing":
            raise ValueError("正在生成改稿，请完成后再定稿")
        session["locked"] = bool(locked)
        session["locked_at"] = datetime.utcnow().isoformat() if locked else None

    return edit_session(session_id, mutate, expect_revision=expect_revision, allow_locked=True)


def update_meta(session_id: str, *, check_rate=None, aigc_rate=None, note=None,
                review_marks: Optional[List[Dict]] = None,
                expect_revision: Optional[int] = None) -> Optional[Dict]:
    """录入查重率、AIGC 率、备注与复查标记（锁定状态下同样允许）。"""
    clean_marks = None
    if review_marks is not None:
        clean_marks = []
        for mark in review_marks[:500]:
            sentence_id = str(mark.get("sentence_id") or "")
            state = mark.get("state") or "pending"
            if sentence_id and state in MARK_TYPES:
                clean_marks.append({"sentence_id": sentence_id, "state": state})
        review_marks = clean_marks

    def mutate(session: Dict) -> None:
        if check_rate is not None:
            session["check_rate"] = _score(check_rate)
        if aigc_rate is not None:
            session["aigc_rate"] = _score(aigc_rate)
        if note is not None:
            session["note"] = str(note)[:NOTE_MAX_LEN]
        if review_marks is not None:
            session["review_marks"] = review_marks
        session["meta_updated_at"] = datetime.utcnow().isoformat()

    return edit_session(session_id, mutate, expect_revision=expect_revision, allow_locked=True)


def fork_session(session_id: str, user_id: int, *, scope: str = "full",
                sentence_ids: Optional[List[str]] = None, label: Optional[str] = None,
                owner_key: Optional[str] = None) -> Dict:
    """从任意版本复制当前全文，作为同一文档下的新草稿继续修改。

    三种范围都会完整复制父版本「当前」的全部内容：已采纳或手改过的句子原样保留，
    未选中的句子绝不会回退成最初的原文。范围只决定哪些句子需要重新生成建议：
    - full:      所有可优化句子都重新生成（含已采纳的句子）。
    - review:    带复查标记的句子重新生成。
    - selection: 仅指定句子重新生成（sentence_ids 必填）。
    重新生成以父版本的最新文字为对象；旧建议清空，父版本的操作历史不会复制过来。
    新草稿不锁定；父版本保持不变（包括锁定状态与文档格式），并记录父子关系。
    """
    import os
    import shutil
    from app.services.word_opt_service import DATA_DIR, get_session, save_session
    from app.services.word_docs_service import _register
    if scope not in ("full", "review", "selection"):
        raise ValueError("不支持的复制范围")
    if scope == "selection" and not sentence_ids:
        raise ValueError("选段复制需要至少选择一个句子")
    if sentence_ids and scope != "selection":
        raise ValueError("只有选段复制可以指定句子")
    # 固定加锁顺序：先文档锁（按 id 排序）再会话锁，与其他「文档+会话」操作保持一致，避免死锁。
    from app.services.word_docs_service import _owner_id, registry_guard
    from app.services.word_identity import session_owned_by_identity
    preview = get_session(session_id)
    if preview is None:
        raise LookupError("版本不存在")
    with registry_guard(user_id, preview.get("document_id")), session_lock(session_id):
        source = get_session(session_id)
        if source is None:
            raise LookupError("版本不存在")
        if source.get("pending_link"):
            # 还在等待用户确认关联的上传不能作为复制来源。
            raise ValueError("该上传尚未确认关联，请先确认上传")
        if _owner_id(source) != int(user_id):
            # 复制出的草稿只能登记在会话所有者名下。
            raise LookupError("版本不存在")
        if owner_key:
            if not session_owned_by_identity(source, user_id, owner_key):
                raise LookupError("版本不存在")
            source["owner_key"] = owner_key
        if not source.get("document_id"):
            # 旧版会话尚未登记到任何文档：先把它登记为独立文档，草稿才能归入同一份文档。
            _register(source, user_id, kind="upload")
            save_session(source)
        new_id = str(uuid.uuid4())
        source_dir = os.path.join(DATA_DIR, session_id)
        new_dir = os.path.join(DATA_DIR, new_id)
        draft = copy.deepcopy(source)
        draft.pop("imported_from", None)
        draft.pop("linked_from", None)
        draft["session_id"] = new_id
        regenerate_count = 0
        draft["status"] = "processing"
        draft["progress"] = 100.0
        draft["current_stage"] = "completed"
        draft["error_message"] = None
        draft["completed_at"] = datetime.utcnow().isoformat()
        draft["created_at"] = datetime.utcnow().isoformat()
        draft["updated_at"] = draft["created_at"]
        draft["locked"] = False
        draft["locked_at"] = None
        draft["revision"] = 0
        draft["forked_from"] = session_id
        draft["fork_scope"] = scope
        # 复制出的草稿带有明确的复制目标：后台处理、重试与「待处理」统计都只认这些目标，
        # 不会把没有选中的句子也拿去调用模型。
        draft["regenerate_mode"] = "explicit"
        known_ids = {s["id"] for p in draft["paragraphs"] for s in p["sentences"]}
        chosen = set(sentence_ids or [])
        if chosen - known_ids:
            # 句子编号不存在（例如页面切换了版本后仍提交旧编号）：整次复制拒绝，不猜测对应关系。
            raise ValueError("所选句子不在当前版本中，请刷新后重试")
        draft["label"] = label or {"full": "完整副本", "review": "复查草稿", "selection": "选段草稿"}[scope]
        if scope != "review":
            draft["review_marks"] = []
        # 父版本当前的全文原样保留；只决定哪些句子需要基于最新文字重新生成建议。
        # 只有「待复查」的句子才是复查目标；已复查与跳过的标记只是记录，不触发重新生成。
        marked = {mark.get("sentence_id") for mark in draft.get("review_marks") or []
                  if mark.get("state", "pending") == "pending"}
        for paragraph in draft["paragraphs"]:
            for sentence in paragraph["sentences"]:
                sentence.pop("regenerate", None)
                sentence.pop("generated_position", None)
                sentence["suggestions"] = []
                sentence["reason"] = None
                if scope == "full":
                    target = bool(sentence.get("needs_mod")) and bool(sentence["original_text"].strip())
                elif scope == "review":
                    target = sentence["id"] in marked
                else:
                    target = sentence["id"] in chosen
                if sentence.get("manual_target"):
                    # 选段复制时，未选中的手动句只计入 skipped_count。
                    sentence["manual_skipped"] = not target
                if target:
                    sentence["selected_suggestion_id"] = None
                    sentence["regenerate"] = True
                    regenerate_count += 1
                    sentence["needs_mod"] = True
        # 新草稿处于后台处理中，由调用方启动重新生成。
        draft["need_mod_count"] = regenerate_count
        draft["total_to_process"] = regenerate_count
        draft["current_position"] = 0
        # 没有任何需要重新生成的句子时，草稿直接完成，不会停留在「处理中」。
        draft["current_stage"] = "generating" if regenerate_count else "completed"
        draft["status"] = "processing" if regenerate_count else "completed"
        draft["progress"] = 10.0 if regenerate_count else 100.0
        draft["completed_at"] = None if regenerate_count else draft["created_at"]
        draft["generation_started"] = bool(regenerate_count)
        draft["skipped_count"] = sum(1 for p in draft["paragraphs"] for s in p["sentences"]
                                    if s.get("needs_mod") and not s.get("regenerate"))
        draft["modified_count"] = sum(1 for p in draft["paragraphs"] for s in p["sentences"] if s.get("is_applied"))
        if draft.get("processing_mode") == revision.MODE:
            # Opt-in to a model applies to one upload only. Subsequent drafts are local.
            draft.pop("model_assist", None)
            draft["ai_review"] = False
            draft["ai_rewrite"] = False
            draft["notes_only"] = False
            selected = None if scope == "full" else marked if scope == "review" else chosen
            count = revision.prepare(draft, selected)
            draft.update(status="processing" if count else "completed", progress=10.0 if count else 100.0,
                         generation_started=bool(count), completed_at=None if count else draft["created_at"],
                         skipped_count=0)
        draft.pop("check_rate", None)
        draft.pop("aigc_rate", None)
        draft["note"] = ""
        os.makedirs(new_dir)
        try:
            shutil.copyfile(os.path.join(source_dir, "original.docx"), os.path.join(new_dir, "original.docx"))
            _register(draft, user_id, document_id=source["document_id"],
                      parent_session_id=session_id, kind="fork", label=draft["label"])
            save_session(draft)
        except Exception:
            from app.services.word_docs_service import remove_registration
            remove_registration(draft, user_id, owner_key=owner_key)
            shutil.rmtree(new_dir, ignore_errors=True)
            raise
    return draft


def adopt_old(session_id: str, sentence_id: str, text: str, expect_revision: Optional[int] = None) -> Optional[Dict]:
    """采用历史记录中的旧文本作为当前内容；记录为一条新的历史（方式 adopt_old）。"""
    from app.services.word_edit_service import set_sentence_text
    if not isinstance(text, str) or not text.strip():
        raise ValueError("采用的内容不能为空")
    return set_sentence_text(session_id, sentence_id, text, "adopt_old",
                             expect_revision=expect_revision)
