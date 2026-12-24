"""对已定位的选区生成建议或应用局部替换。偏移单位为 Unicode 码点。"""
from app.services import word_opt_service as word
from app.services.word_revision_service import MODE as CNKI_REWRITE
from app.services.word_edit_service import (
    LockedDocumentError, StaleRevisionError, edit_session, find_sentence, mark_manual_target, record_history,
)


def locate(session, sentence_id, start, text, revision):
    if session.get("locked"):
        raise LockedDocumentError("版本已定稿，请先复制为新草稿")
    sentence = find_sentence(session, sentence_id, editing=True)
    if not sentence:
        raise LookupError("未找到句子")
    source = sentence["current_text"]
    if not text.strip() or start < 0:
        raise ValueError("请选择有效的正文片段")
    if session.get("revision", 0) != revision or source[start:start + len(text)] != text:
        raise StaleRevisionError("正文已更新，请刷新后重新划选", session)
    return sentence


async def suggest(session, sentence_id, start, text, revision):
    if session.get("processing_mode") == CNKI_REWRITE:
        raise ValueError("知网降重支持手动修改和待复查标记")
    sentence = locate(session, sentence_id, start, text, revision)
    paragraph = next(p for p in session["paragraphs"] if sentence in p["sentences"])
    context = "".join(s["current_text"] for s in paragraph["sentences"])
    sid = session["session_id"]
    notes = word.bounded_sentence_context(
        word._history_for(sid, sentence_id, session), session.get("note") or word._parent_note(session))
    result = await word.generate_3_suggestions(
        text, context, mode=session.get("processing_mode", "paper_polish_enhance"),
        edited_before=bool(sentence.get("is_applied")), revision_notes=notes, fragment=True)
    current = word.get_session(sid)
    if current is None:
        raise LookupError("会话已删除")
    locate(current, sentence_id, start, text, revision)
    if len(result["suggestions"]) != 3:
        raise ValueError("没有获得三条片段建议，请重试")
    # 片段建议仅返回给当前面板，不写入整句建议或批量采纳队列。
    return {"suggestions": result["suggestions"]}


def apply_fragment(session_id, sentence_id, start, text, revision, replacement, suggestion_id):
    if not replacement.strip() or replacement == text:
        raise ValueError("请输入不同的替换文字")

    def mutate(session):
        direct = session.get("processing_mode") == CNKI_REWRITE
        if direct and suggestion_id is not None:
            raise ValueError("知网降重没有编号方案，请直接编辑文字")
        sentence = locate(session, sentence_id, start, text, revision)
        before = sentence["current_text"]
        after = before[:start] + replacement + before[start + len(text):]
        mark_manual_target(session, sentence)
        sentence.update(current_text=after, is_applied=not direct or after != sentence["original_text"],
                        selected_suggestion_id=None)
        # 每次偏移都基于上一步的正文；导出时按顺序重放，保留选区外的 run 格式。
        if before == sentence["original_text"]:
            sentence["fragment_edits"] = []
        if "fragment_edits" in sentence:
            sentence["fragment_edits"].append({"start": start, "text": text, "replacement": replacement})
        method = "adopt" if suggestion_id is not None else "manual"
        record_history(session_id, sentence_id, before, after, method,
                       {"fragment_start": start, "fragment_text": text, "suggestion_id": suggestion_id})

    return edit_session(session_id, mutate, expect_revision=revision)
