import logging
import os
import re
import shutil
import tempfile
from typing import Optional, List, Dict, Any
from urllib.parse import quote
from fastapi import APIRouter, UploadFile, File, Form, HTTPException, Query, Depends, BackgroundTasks, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.models import User
from app.config import settings
from app.services.ai_service import AIService
from app.services import word_opt_service, word_fragment_service
from app.services.word_revision_service import MODE as CNKI_REWRITE
from app.services.word_identity import owner_key_of, verify_session_owner
from fastapi.concurrency import run_in_threadpool
from app.services.word_opt_service import (
    parse_docx_to_session,
    get_session,
    merge_suggestions,
    session_summary,
    list_sessions,
    delete_session,
    generate_3_suggestions,
    apply_sentence_suggestion,
    restore_sentence_original,
    export_modified_docx,
    process_word_session_full,
    batch_apply_all_suggestions,
)

router = APIRouter(prefix="/word-opt", tags=["word-optimization"])


class GenerateSuggestionRequest(BaseModel):
    sentence_id: str
    force: Optional[bool] = False
    expect_revision: Optional[int] = None


class ApplySuggestionRequest(BaseModel):
    sentence_id: str
    selected_text: str
    suggestion_id: Optional[int] = None
    expect_revision: Optional[int] = None


class RestoreSentenceRequest(BaseModel):
    sentence_id: str
    expect_revision: Optional[int] = None


def json_response(data, status_code: int = 200) -> JSONResponse:
    """直接序列化为 JSON 响应。

    会话包含成千上万个嵌套的句子对象；让 FastAPI 逐个对象做类型转换，在 6000 句的文档上
    实测需要约 0.4 秒（调用 jsonable_encoder 一百万次以上），而直接序列化只需 0.07 秒，
    输出完全相同。会话数据都是 JSON 兼容的基本类型（由 json.load 读入）。
    """
    return JSONResponse(content=data, status_code=status_code)


def is_admin_user(user: User) -> bool:
    return bool(user.is_admin)


def get_user_word_session(
    request: Request,
    session_id: str,
    card_key: Optional[str] = Query(None),
    db: Session = Depends(get_db)
) -> tuple:
    """统一校验用户身份与 Word 会话归属（防越权 IDOR）"""
    if not card_key:
        raise HTTPException(status_code=401, detail="缺少卡密")

    user = db.query(User).filter(User.card_key == card_key, User.is_active.is_(True)).first()
    if not user:
        raise HTTPException(status_code=401, detail="无效的卡密")

    session = session_summary(session_id) if request.scope["route"].name == "get_word_session_progress" else get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="会话不存在")

    is_admin = is_admin_user(user)
    if not is_admin and not verify_session_owner(session, user):
        # 账号被删除后 id 可能被新账号复用：按稳定账号身份校验，而不只比较 user_id。
        raise HTTPException(status_code=404, detail="会话不存在或无权访问")

    if session.get("pending_link") and request.method != "GET":
        raise HTTPException(status_code=409, detail="请先确认上传")
    return session, user


def rethrow_edit_error(exc: Exception, fallback: str) -> HTTPException:
    """把编辑服务的异常映射为 HTTP 状态：已锁定 423、版本冲突 409、参数错误 400。"""
    from app.services.word_edit_service import LockedDocumentError, StaleRevisionError
    if isinstance(exc, LockedDocumentError):
        return HTTPException(status_code=423, detail=str(exc))
    if isinstance(exc, StaleRevisionError):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, ValueError):
        return HTTPException(status_code=400, detail=str(exc))
    return HTTPException(status_code=500, detail=f"{fallback}: {str(exc)}")


@router.post("/upload")
async def upload_docx(
    file: UploadFile = File(...),
    processing_mode: Optional[str] = Form(None),
    mode_q: Optional[str] = Query(None, alias="processing_mode"),
    precheck: Optional[str] = Form(None),
    protected_terms: Optional[str] = Form(None),
    ai_review: bool = Form(False),
    ai_rewrite: bool = Form(False),
    notes_only: bool = Form(False),
    old_assist: bool = Form(False, alias="model_assist"),
    background_tasks: BackgroundTasks = None,
    card_key: Optional[str] = Query(None),
    card_key_f: Optional[str] = Form(None),
    db: Session = Depends(get_db)
):
    """上传 Word (.docx) 文件并初始化降重分析会话。

    precheck=1（新版前端）：只解析并在本人范围内做上传预检，不登记文档、不调用模型；
    用户确认关联后再调用 /session/{id}/link 完成登记并开始生成建议。
    不传 precheck（旧客户端）：保持原行为，直接作为新文档登记并开始后台生成。
    """
    if not file.filename.lower().endswith(".docx"):
        raise HTTPException(status_code=400, detail="目前仅支持上传 .docx 格式的 Word 文档")

    effective_card_key = card_key or card_key_f
    if not effective_card_key:
        raise HTTPException(status_code=401, detail="缺少卡密，请先登录")

    user = db.query(User).filter(User.card_key == effective_card_key, User.is_active.is_(True)).first()
    if not user:
        raise HTTPException(status_code=401, detail="无效的卡密")

    mode = processing_mode or mode_q or "paper_polish_enhance"
    pending = (precheck or "").strip().lower() in ("1", "true", "yes")
    if notes_only and (mode != CNKI_REWRITE or not pending or not ai_review or ai_rewrite):
        raise HTTPException(status_code=400, detail="仅加批注需要在知网降重中选择 AI 通读复核并确认上传")
    if ai_rewrite and (mode != CNKI_REWRITE or not pending or ai_review):
        raise HTTPException(status_code=400, detail="AI 上下文改写仅支持知网降重预检，请单独选择该方式后确认上传")
    valid_modes = ['paper_polish', 'paper_enhance', 'paper_polish_enhance', 'emotion_polish', CNKI_REWRITE]
    if mode not in valid_modes:
        mode = "paper_polish_enhance"
    options = {}
    if mode == CNKI_REWRITE:
        raw = protected_terms or ""
        if len(raw) > 2000:
            raise HTTPException(status_code=400, detail="保护词总长度不能超过 2000 个字符")
        terms = list(dict.fromkeys(t.strip() for t in re.split(r"[\n,，、;；]", raw) if t.strip()))
        if len(terms) > 50 or any(len(t) > 60 for t in terms):
            raise HTTPException(status_code=400, detail="最多填写 50 个保护词，每个不超过 60 个字符")
        # Legacy opt-in covered untouched sentences only. It must not authorize
        # sending all eligible text to a model for document review.
        if old_assist:
            raise HTTPException(status_code=400, detail="模型补充已停用，请刷新页面后重新选择是否开启 AI 通读复核")
        options = dict(protected_terms=terms, ai_review=ai_review, ai_rewrite=ai_rewrite, notes_only=notes_only)

    if not owner_key_of(user):
        raise HTTPException(status_code=403, detail="账号身份信息不完整，无法登记新文档")
    user_id = user.id
    user_email = user.email

    # 临时落盘
    with tempfile.NamedTemporaryFile(delete=False, suffix=".docx") as tmp:
        shutil.copyfileobj(file.file, tmp)
        tmp_path = tmp.name

    try:
        # 解析 docx 是同步的文件与 XML 处理：放到线程池中执行，不阻塞其他请求。
        session_data = await run_in_threadpool(
            parse_docx_to_session,
            tmp_path,
            file.filename,
            processing_mode=mode,
            user_id=user_id,
            user_email=user_email,
            owner_key=owner_key_of(user), persist=not pending,
            **options,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Word 文档解析失败: {str(e)}")
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)

    from app.services import word_docs_service as docs
    from app.services import word_fingerprint as fingerprint
    if pending:
        # 仅预检：比较原件哈希、规范化正文与相似度，不调用模型。
        # 必须先标记「等待用户确认」再做预检，否则预检中的旧会话归集会把本次上传直接登记成文档。
        from app.services.word_locks import session_lock
        from app.services.word_opt_service import save_session
        session_data["pending_link"] = True
        session_data["needs_link_confirm"] = True
        # 预检只是在等待用户确认，并没有在后台处理：不能显示为“处理中”，
        # 也不能在服务重启时被当作被中断的任务写进历史。
        session_data["status"] = "pending_confirm"
        session_data["current_stage"] = "pending_confirm"
        session_data["progress"] = 100.0
        session_data["error_message"] = None
        with session_lock(session_data["session_id"]):
            save_session(session_data)
        sha256 = fingerprint.file_sha256(os.path.join(word_opt_service.DATA_DIR, session_data["session_id"], "original.docx"))
        session_data["precheck"] = await run_in_threadpool(docs.precheck_upload,
            user_id, file.filename, session_data["paragraphs"], sha256=sha256,
            exclude_session_id=session_data["session_id"], owner_key=owner_key_of(user))
        return session_data

    # 旧流程：直接登记为独立文档并开始生成。
    try:
        docs.attach_session(user_id, session_data["session_id"])
    except Exception:
        logging.exception("Word 上传后登记文档失败")
    # 启动后台全量检索与优化建议生成任务（txt优化同款异步处理机制）
    if background_tasks:
        from app.services.word_locks import session_lock
        from app.services.word_opt_service import save_session
        with session_lock(session_data["session_id"]):
            current = get_session(session_data["session_id"])
            if current is not None:
                current["generation_started"] = True
                session_data["generation_started"] = True
                save_session(current)
        background_tasks.add_task(process_word_session_full, session_data["session_id"])

    return session_data


@router.get("/session/{session_id}/progress")
async def get_word_session_progress(
    session_and_user: tuple = Depends(get_user_word_session),
    since: Optional[int] = Query(None, ge=0),
):
    """获取 Word 会话的优化处理进度（与 txt 优化进度接口对齐）"""
    session, _ = session_and_user
    changes = {}
    if session.get("processing_mode") != CNKI_REWRITE and since is not None and session.get("current_position", 0) > since:
        current = get_session(session["session_id"])
        if current:
            changes = {
                s["id"]: {"suggestions": s["suggestions"], "reason": s.get("reason")}
                for p in current["paragraphs"] for s in p["sentences"]
                if s.get("generated_position", 0) > since
            }
    return {
        "changes": changes,
        "session_id": session["session_id"],
        "filename": session.get("filename"),
        "processing_mode": session.get("processing_mode", "paper_polish_enhance"),
        "status": session.get("status", "completed"),
        "progress": session.get("progress", 100.0),
        "current_stage": session.get("current_stage", "completed"),
        "current_position": session.get("current_position", 0),
        "total_to_process": session.get("total_to_process", session.get("need_mod_count", 0)),
        "need_mod_count": session.get("need_mod_count", 0),
        "modified_count": session.get("modified_count", 0),
        "error_message": session.get("error_message")
    }


@router.get("/session/{session_id}")
async def get_word_session(session_and_user: tuple = Depends(get_user_word_session)):
    """获取会话当前状态与文档数据"""
    session, _ = session_and_user
    return json_response(session)


@router.post("/session/{session_id}/retry")
async def retry_word(background_tasks: BackgroundTasks, session_and_user: tuple = Depends(get_user_word_session)):
    existing, _ = session_and_user
    sid = existing["session_id"]
    from app.services.word_locks import session_lock
    with session_lock(sid):
        state = session_summary(sid) or {}
        if state.get("status") != "failed":
            raise HTTPException(status_code=409, detail="当前任务无需重试")
        if state.get("locked"):
            raise HTTPException(status_code=423, detail="请先解除定稿锁定")
        stage = "rewriting" if state.get("processing_mode") == CNKI_REWRITE else "generating"
        session = merge_suggestions(sid, {}, status="processing", current_stage=stage, current_position=0,
                                    error_message=None, completed_at=None)
    background_tasks.add_task(process_word_session_full, sid)
    return session


@router.post("/session/{session_id}/generate-suggestion")
async def generate_suggestion_for_sentence(
    req: GenerateSuggestionRequest,
    session_and_user: tuple = Depends(get_user_word_session)
):
    """按需为特定句子生成 3 条修改建议。

    以这句话当前使用的文字为对象，带上当前段落文字、有界的修改历史与用户备注，
    与后台重新生成使用同一套输入。已有完整建议且未要求换一批时不调用模型。
    """
    existing, _ = session_and_user
    if existing.get("processing_mode") == CNKI_REWRITE:
        raise HTTPException(status_code=400, detail="知网降重直接生成改稿，请查看修改对比或手动编辑")
    session_id = existing["session_id"]
    try:
        updated = await word_opt_service.regenerate_sentence(
            session_id, req.sentence_id, force=req.force, expect_revision=req.expect_revision)
    except ValueError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=f"未找到句子: {req.sentence_id}") from exc
    except Exception as exc:
        raise rethrow_edit_error(exc, "生成建议失败") from exc
    if updated is None:
        raise HTTPException(status_code=404, detail="会话已删除")
    target_sentence = next(s for p in updated["paragraphs"] for s in p["sentences"] if s["id"] == req.sentence_id)

    return {
        "sentence_id": req.sentence_id,
        "reason": target_sentence.get("reason"),
        "suggestions": target_sentence["suggestions"]
    }


class FragmentRequest(BaseModel):
    sentence_id: str
    start: int = Field(ge=0)
    text: str = Field(min_length=1)
    expect_revision: int = Field(ge=0)


class FragmentApplyRequest(FragmentRequest):
    replacement: str
    suggestion_id: Optional[int] = Field(default=None, ge=1, le=3)


@router.post("/session/{session_id}/fragment/suggestions")
async def fragment_suggestions(req: FragmentRequest, session_and_user: tuple = Depends(get_user_word_session)):
    session, _ = session_and_user
    try:
        return await word_fragment_service.suggest(
            session, req.sentence_id, req.start, req.text, req.expect_revision)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise rethrow_edit_error(exc, "生成片段建议失败") from exc


@router.post("/session/{session_id}/fragment/apply")
def apply_fragment(req: FragmentApplyRequest, session_and_user: tuple = Depends(get_user_word_session)):
    session, _ = session_and_user
    try:
        updated = word_fragment_service.apply_fragment(
            session["session_id"], req.sentence_id, req.start, req.text, req.expect_revision,
            req.replacement, req.suggestion_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise rethrow_edit_error(exc, "应用片段修改失败") from exc
    if updated is None:
        raise HTTPException(status_code=404, detail="会话已删除")
    return json_response(updated)


@router.post("/session/{session_id}/apply")
async def apply_suggestion(
    req: ApplySuggestionRequest,
    session_and_user: tuple = Depends(get_user_word_session)
):
    """确认采纳某一建议"""
    session, _ = session_and_user
    session_id = session["session_id"]
    try:
        updated = apply_sentence_suggestion(
            session_id=session_id,
            sentence_id=req.sentence_id,
            selected_text=req.selected_text,
            suggestion_id=req.suggestion_id,
            expect_revision=req.expect_revision
        )
    except Exception as e:
        raise rethrow_edit_error(e, "应用修改失败")
    if updated is None:
        raise HTTPException(status_code=404, detail="会话或句子不存在")
    return updated


@router.post("/session/{session_id}/restore")
async def restore_sentence(
    req: RestoreSentenceRequest,
    session_and_user: tuple = Depends(get_user_word_session)
):
    """还原句子为原始状态"""
    session, _ = session_and_user
    session_id = session["session_id"]
    try:
        updated = restore_sentence_original(session_id, req.sentence_id, expect_revision=req.expect_revision)
    except Exception as e:
        raise rethrow_edit_error(e, "还原失败")
    if updated is None:
        raise HTTPException(status_code=404, detail="会话或句子不存在")
    return updated


@router.get("/session/{session_id}/docx")
async def get_word_docx_file(session_and_user: tuple = Depends(get_user_word_session)):
    """获取当前 Word 会话的 docx 二进制文件（供 docx-preview 标准在线预览渲染）"""
    session, _ = session_and_user
    session_id = session["session_id"]
    try:
        stream = await run_in_threadpool(export_modified_docx, session_id)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"读取 Word 文档失败: {str(e)}")

    filename = session.get("filename", "document.docx")
    encoded_filename = quote(filename)

    return Response(
        content=stream.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": f"inline; filename*=UTF-8''{encoded_filename}",
            "Access-Control-Expose-Headers": "Content-Disposition"
        }
    )


@router.get("/session/{session_id}/export")
async def export_word(session_and_user: tuple = Depends(get_user_word_session), include_review: bool = False):
    """导出替换修改后的 Word (.docx) 文件"""
    session, _ = session_and_user
    session_id = session["session_id"]
    try:
        stream = await run_in_threadpool(export_modified_docx, session_id, include_review=include_review)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"生成 Word 导出失败: {str(e)}")

    filename = session.get("filename", "document.docx")
    prefix = "[复核批注]" if include_review else ("[校对稿]" if session.get("notes_only") else "[已降重]")
    encoded_filename = quote(f"{prefix}_{filename}")

    return Response(
        content=stream.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{encoded_filename}",
            "Access-Control-Expose-Headers": "Content-Disposition"
        }
    )


@router.get("/sessions")
async def list_word_sessions(
    card_key: Optional[str] = Query(None),
    email: Optional[str] = Query(None),
    db: Session = Depends(get_db)
):
    """获取 Word 降重历史会话列表（按用户或管理员权限隔离）"""
    if not card_key:
        raise HTTPException(status_code=401, detail="缺少卡密")

    user = db.query(User).filter(User.card_key == card_key, User.is_active.is_(True)).first()
    if not user:
        raise HTTPException(status_code=401, detail="无效的卡密")

    is_admin = is_admin_user(user)

    user_dict = None
    if is_admin:
        all_users = db.query(User).all()
        user_dict = {u.id: {"email": u.email, "is_admin": getattr(u, "is_admin", False)} for u in all_users}

    return list_sessions(user_id=user.id, is_admin=is_admin, user_dict=user_dict, email_filter=email,
                          owner_key=None if is_admin else owner_key_of(user))


@router.delete("/session/{session_id}")
async def remove_word_session(
    session_id: str,
    card_key: Optional[str] = Query(None),
    db: Session = Depends(get_db)
):
    """删除指定 Word 会话（仅所有者或管理员可删）"""
    if not card_key:
        raise HTTPException(status_code=401, detail="缺少卡密")

    user = db.query(User).filter(User.card_key == card_key, User.is_active.is_(True)).first()
    if not user:
        raise HTTPException(status_code=401, detail="无效的卡密")

    is_admin = is_admin_user(user)
    success = delete_session(session_id, user_id=user.id, is_admin=is_admin,
                              owner_key=None if is_admin else owner_key_of(user))
    if not success:
        raise HTTPException(status_code=404, detail="会话不存在或无权删除")
    return {"message": "会话已删除"}


class BatchApplyRequest(BaseModel):
    expect_revision: Optional[int] = None


@router.post("/session/{session_id}/apply-all")
async def batch_apply_all(req: Optional[BatchApplyRequest] = None,
                          session_and_user: tuple = Depends(get_user_word_session)):
    """一键采纳所有具备生成方案的待修改语句（默认采用第一条推荐方案）"""
    session, _ = session_and_user
    session_id = session["session_id"]
    if session.get("status") == "processing":
        raise HTTPException(status_code=400, detail="后台正在全量检索与生成建议，请待完成后再一键采纳")

    try:
        result = batch_apply_all_suggestions(
            session_id, expect_revision=req.expect_revision if req else None)
    except Exception as e:
        raise rethrow_edit_error(e, "批量采纳失败")
    if "error" in result:
        raise HTTPException(status_code=404, detail=result["error"])
    return result

