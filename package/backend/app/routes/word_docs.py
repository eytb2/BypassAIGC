"""Word 文档工作台与内部版本管理接口。

与 word_opt 共用卡密认证与归属校验（get_user_word_session），保证跨用户隔离。
"""

import logging
import os
from typing import Optional, List, Dict, Any

from fastapi import APIRouter, Depends, HTTPException, Query, BackgroundTasks
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.models import User
from app.services import word_docs_service as docs
from app.services import word_edit_service as edit
from app.services.word_identity import owner_key_of, verify_session_owner, current_owner_key
from fastapi.concurrency import run_in_threadpool
from app.services import word_import_service as imports
from app.services.word_opt_service import get_session
from app.services import word_version_service as version

router = APIRouter(prefix="/word-docs", tags=["word-documents"])


def _current_user(card_key: Optional[str], db: Session) -> User:
    if not card_key:
        raise HTTPException(status_code=401, detail="缺少卡密")
    user = db.query(User).filter(User.card_key == card_key, User.is_active.is_(True)).first()
    if not user:
        raise HTTPException(status_code=401, detail="无效的卡密")
    return user


def _translate(exc: Exception) -> HTTPException:
    if isinstance(exc, LookupError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, edit.LockedDocumentError):
        return HTTPException(status_code=423, detail=str(exc))
    if isinstance(exc, edit.StaleRevisionError):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, ValueError):
        return HTTPException(status_code=400, detail=str(exc))
    return None


@router.get("/documents")
async def list_documents(card_key: Optional[str] = Query(None), db: Session = Depends(get_db)):
    """工作台：按稳定 document_id 归类的文档列表（含版本、锁定与元数据）。"""
    user = _current_user(card_key, db)
    # 首次访问会把旧会话归入文档并生成正文指纹，长文档可能需要几秒：
    # 整体放到线程池中执行，不阻塞其他请求。归集过程要取登记锁与会话锁，
    # 因此整个调用都在同一个工作线程内完成，锁由获取它的线程释放。
    return await run_in_threadpool(docs.list_documents, user.id, owner_key_of(user))


@router.patch("/documents/{document_id}")
async def rename_document(document_id: str, body: dict, card_key: Optional[str] = Query(None),
                          db: Session = Depends(get_db)):
    user = _current_user(card_key, db)
    try:
        return docs.rename_document(user.id, document_id, body.get("name", ""), owner_key_of(user))
    except Exception as exc:
        raise _translate(exc) or HTTPException(status_code=500, detail="重命名失败")


class LinkRequest(BaseModel):
    document_id: Optional[str] = None
    parent_session_id: Optional[str] = None



def _is_admin(user: User) -> bool:
    return bool(user.is_admin)


def _owns(session: Dict, user: User) -> bool:
    """会话是否可被当前账号访问：管理员可代为操作，普通用户必须是会话的所有者。

    所有者按稳定账号身份判断（见 word_identity）：账号被删除后 id 可能被新账号复用，
    只比较 user_id 会让新账号读到被删除账号的数据。
    """
    if _is_admin(user):
        return True
    return verify_session_owner(session, user)


def _require_owned(session_id: str, user: User) -> None:
    """加载会话并校验归属：所有者或管理员，否则一律 404（不泄露会话是否存在）。"""
    from app.services.word_opt_service import get_session
    session = get_session(session_id)
    if not session or not _owns(session, user):
        raise HTTPException(status_code=404, detail="会话不存在或无权访问")


def _owner_of(session_id: str, user: User) -> int:
    """会话所有者的用户 id。

    管理员可以代为操作别人的会话，但登记（文档、版本、历史）始终记在会话所有者名下，
    这样管理员的文档不会与普通用户的会话串联。
    """
    from app.services.word_opt_service import get_session
    from app.services.word_docs_service import _owner_id
    _require_owned(session_id, user)
    session = get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="会话不存在或无权访问")
    owner = _owner_id(session)
    if not current_owner_key(owner, session):
        raise HTTPException(status_code=404, detail="会话归属无法确认")
    return owner


@router.post("/session/{session_id}/link")
async def confirm_link(session_id: str, req: LinkRequest, background_tasks: BackgroundTasks,
                       card_key: Optional[str] = Query(None), db: Session = Depends(get_db)):
    """用户确认关联后登记到文档，并首次启动后台建议生成。

    不传 document_id 表示作为新的独立文档；重复确认不会重复调用模型。
    """
    from app.services.word_locks import session_lock
    from app.services.word_opt_service import get_session, save_session, process_word_session_full
    user = _current_user(card_key, db)
    _require_owned(session_id, user)
    try:
        doc = await run_in_threadpool(docs.attach_session, _owner_of(session_id, user), session_id,
                                  req.document_id, req.parent_session_id)
    except Exception as exc:
        raise _translate(exc) or HTTPException(status_code=500, detail="关联失败")
    with session_lock(session_id):
        session = get_session(session_id)
        should_start = bool(session) and not session.get("generation_started")
        if should_start:
            session["generation_started"] = True
            # 用户已确认关联：此刻才进入后台处理。
            session["status"] = "processing"
            session["current_stage"] = "scanning"
            session["progress"] = 10.0
            session["error_message"] = None
            save_session(session)
    if should_start:
        background_tasks.add_task(process_word_session_full, session_id)
    return {"document": doc, "generation_started": should_start}


@router.post("/session/{session_id}/move")
async def move_session(session_id: str, req: LinkRequest, card_key: Optional[str] = Query(None),
                      db: Session = Depends(get_db)):
    """手动把一个版本关联到另一文档（或调整其在文档内的父版本）。"""
    user = _current_user(card_key, db)
    _require_owned(session_id, user)
    if not req.document_id:
        raise HTTPException(status_code=400, detail="必须指定目标文档")
    # 只能把本人自己的会话移入本人的文档，管理员也不能把别人的会话移进自己的文档。
    if not docs.owns_document(user.id, session_id):
        raise HTTPException(status_code=404, detail="会话不存在或无权访问")
    target = docs.get_document(user.id, req.document_id)
    if not target:
        raise HTTPException(status_code=404, detail="目标文档不存在或无权访问")
    try:
        return await run_in_threadpool(docs.link_session, user.id, session_id, req.document_id, req.parent_session_id)
    except Exception as exc:
        raise _translate(exc) or HTTPException(status_code=500, detail="关联失败")


@router.post("/session/{session_id}/unlink")
async def unlink_session(session_id: str, card_key: Optional[str] = Query(None),
                         db: Session = Depends(get_db)):
    """解除版本的关联，使其成为独立文档。"""
    user = _current_user(card_key, db)
    _require_owned(session_id, user)
    try:
        owner = _owner_of(session_id, user)
        return docs.unlink_session(owner, session_id, current_owner_key(owner))
    except Exception as exc:
        raise _translate(exc) or HTTPException(status_code=500, detail="解除关联失败")


class MetaRequest(BaseModel):
    check_rate: Optional[float] = None
    aigc_rate: Optional[float] = None
    note: Optional[str] = None
    review_marks: Optional[List[Dict[str, str]]] = None
    expect_revision: Optional[int] = None


@router.post("/session/{session_id}/meta")
async def update_meta(session_id: str, req: MetaRequest, card_key: Optional[str] = Query(None),
                      db: Session = Depends(get_db)):
    """录入查重率、AIGC 率、备注与复查标记（已锁定也可录入）。"""
    user = _current_user(card_key, db)
    _require_owned(session_id, user)
    try:
        result = version.update_meta(session_id, check_rate=req.check_rate, aigc_rate=req.aigc_rate,
                                    note=req.note, review_marks=req.review_marks,
                                    expect_revision=req.expect_revision)
    except Exception as exc:
        raise _translate(exc) or HTTPException(status_code=500, detail="保存失败")
    if result is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    return result


class LockRequest(BaseModel):
    locked: bool
    expect_revision: Optional[int] = None


@router.post("/session/{session_id}/lock")
async def set_locked(session_id: str, req: LockRequest, card_key: Optional[str] = Query(None),
                     db: Session = Depends(get_db)):
    user = _current_user(card_key, db)
    _require_owned(session_id, user)
    try:
        result = version.set_locked(session_id, req.locked, expect_revision=req.expect_revision)
    except Exception as exc:
        raise _translate(exc) or HTTPException(status_code=500, detail="操作失败")
    if result is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    return result


class ForkRequest(BaseModel):
    scope: str = "full"
    sentence_ids: Optional[List[str]] = None
    label: Optional[str] = None


@router.post("/session/{session_id}/fork")
async def fork_session(session_id: str, req: ForkRequest, background_tasks: BackgroundTasks,
                       card_key: Optional[str] = Query(None), db: Session = Depends(get_db)):
    """从任意版本复制当前全文继续为新草稿，并按范围重新生成建议。

    全文 / 复查标记 / 选段三种范围都保留父版本的全部当前内容，范围只决定重新生成哪些句子。
    """
    from app.services.word_opt_service import process_word_session_full
    user = _current_user(card_key, db)
    _require_owned(session_id, user)
    try:
        owner = _owner_of(session_id, user)
        draft = await run_in_threadpool(version.fork_session, session_id, owner, scope=req.scope, owner_key=current_owner_key(owner),
                                     sentence_ids=req.sentence_ids, label=req.label)
    except Exception as exc:
        raise _translate(exc) or HTTPException(status_code=500, detail="复制失败")
    if draft.get("total_to_process"):
        background_tasks.add_task(process_word_session_full, draft["session_id"])
    return draft


@router.get("/session/{session_id}/history")
async def sentence_history(session_id: str, card_key: Optional[str] = Query(None),
                          sentence_id: Optional[str] = Query(None),
                          scope: str = Query("all"),
                          db: Session = Depends(get_db)):
    """句子修改历史（前文、后文、方式、时间）。

    scope=version：只返回当前版本的历史。
    scope=all（默认）：连同同一文档中“同一句话”在其他版本里的历史（跨版本逐句历史）。

    判断“同一句话”的依据不是句子编号在两个版本里是否相同：
    - 外部导入的版本有自己的一份原件，段落和句子编号与来源版本不对应。
      这类版本按导入时保存的逐句对齐关系找到来源版本中的那句话。
    - 只有基于同一份原件的版本之间，编号相同的句子才是同一句话。
    因此在前面插入段落后，不会把别的句子的历史混进来。
    """
    user = _current_user(card_key, db)
    _require_owned(session_id, user)
    session = get_session(session_id)
    history = list(edit.read_history(session_id, sentence_id))
    if scope == "all":
        history.extend(_related_history(session_id, session, sentence_id, user))
    if session.get("document_id"):
        doc = docs.get_document(session["user_id"], session["document_id"]) or {}
        numbers = {v["session_id"]: i for i, v in enumerate(
            sorted(doc.get("versions", []), key=lambda v: v.get("order", 0)), 1)}
        for entry in history:
            entry["version_number"] = numbers.get(entry.get("session_id") or session_id)
    history.sort(key=lambda entry: entry.get("at") or "")
    return {"history": history, "revision": session.get("revision", 0)}


def _related_history(session_id: str, session: Dict, sentence_id: Optional[str], user) -> List[Dict]:
    """同一句话在其他版本里的修改历史，每条带上来源版本。

    “同一句话”沿版本之间的关系查找，而不是按句子编号去猜（见 word_relations）：
    - 导入的版本按导入时保存的逐句对应关系找到来源版本中的那句话；
    - 复制出的草稿保留来源版本的全文与段落结构，编号相同的句子是同一句话；
    - 两个方向都会查找，因此从最早的版本也能看到之后版本里对同一句话的修改。
    关系只在同一位所有者的同一份文档内有效；已经删除的版本会被跳过。
    """
    if not session.get("document_id") or not sentence_id:
        return []
    from app.services.word_relations import related_sentences
    found: List[Dict] = []
    for other_id, other_sentence in related_sentences(session_id, sentence_id):
        if other_id == session_id:
            continue
        _require_owned(other_id, user)
        for entry in edit.read_history(other_id, other_sentence):
            item = dict(entry)
            item["session_id"] = other_id
            item["sentence_id"] = other_sentence
            found.append(item)
    return found


class AdoptOldRequest(BaseModel):
    sentence_id: str
    text: str
    expect_revision: Optional[int] = None


@router.post("/session/{session_id}/sentence/adopt-old")
async def adopt_old_sentence(session_id: str, req: AdoptOldRequest,
                             card_key: Optional[str] = Query(None), db: Session = Depends(get_db)):
    """采用历史记录中的某个旧版本文本作为当前内容（同样会留下一条历史）。"""
    user = _current_user(card_key, db)
    _require_owned(session_id, user)
    try:
        updated = version.adopt_old(session_id, req.sentence_id, req.text,
                                    expect_revision=req.expect_revision)
    except Exception as exc:
        raise _translate(exc) or HTTPException(status_code=500, detail="采用旧句失败")
    if updated is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    return updated



@router.get("/session/{session_id}/compare")
async def compare_versions(session_id: str, other: Optional[str] = Query(None), import_preview: bool = False,
                           card_key: Optional[str] = Query(None), db: Session = Depends(get_db)):
    """任意两个版本的逐句对比（增删改）。other 为旧版本，session_id 为新版本。"""
    from app.services.word_compare_service import compare_sessions
    from app.services.word_opt_service import get_session
    user = _current_user(card_key, db)
    _require_owned(session_id, user)
    if not other:
        raise HTTPException(status_code=400, detail="必须指定对比版本")
    _require_owned(other, user)
    if other == session_id:
        raise HTTPException(status_code=400, detail="请选择两个不同的版本")
    old_session, new_session = get_session(other), get_session(session_id)
    if not old_session or not new_session:
        raise HTTPException(status_code=404, detail="版本不存在")
    # 逐句对齐是纯计算且可能较慢（长文档可达数秒）：放到线程池中执行，不阻塞其他请求。
    if import_preview and not new_session.get("pending_link"):
        raise HTTPException(status_code=409, detail="请重新上传外部文档")
    result = await run_in_threadpool(compare_sessions, old_session, new_session, import_preview=import_preview)
    result["old_session_id"] = other
    result["new_session_id"] = session_id
    return result


class DiscardPrecheckRequest(BaseModel):
    session_id: str


@router.post("/precheck/discard")
async def discard_precheck(req: DiscardPrecheckRequest, card_key: Optional[str] = Query(None),
                          db: Session = Depends(get_db)):
    """用户取消上传或改为打开已有版本时，删除这次上传产生的临时会话。

    只删除仍在等待确认、且属于当前用户（或管理员代为操作）的临时会话；
    已经确认关联的版本不会被这个接口删除。
    """
    from app.services.word_opt_service import get_session
    from app.routes.word_opt import is_admin_user
    user = _current_user(card_key, db)
    _require_owned(req.session_id, user)
    from app.services.word_opt_service import delete_session
    if not await run_in_threadpool(delete_session, req.session_id, user_id=user.id,
                                   is_admin=is_admin_user(user), owner_key=owner_key_of(user), pending_only=True):
        raise HTTPException(status_code=409, detail="该上传已确认或已被清理")
    return {"discarded": req.session_id}


class ImportRequest(BaseModel):
    source_session_id: str      # 作为对齐基准的最近版本
    upload_session_id: str     # 外部文档（已通过预检上传得到的临时会话）
    note: Optional[str] = None


@router.post("/import")
async def import_document(req: ImportRequest, background_tasks: BackgroundTasks,
                          card_key: Optional[str] = Query(None), db: Session = Depends(get_db)):
    """把外部文档导入为同一文档下的新版本，并与指定版本逐句对齐。

    外部文档先通过上传接口预检得到临时会话，再在这里登记为导入版本：
    导入的文件原样保存为新版本的原件，因此导出基于正确的原件。
    """
    from app.services import word_import_service as imports
    from app.services.word_opt_service import get_session, process_word_session_full
    user = _current_user(card_key, db)
    _require_owned(req.source_session_id, user)
    _require_owned(req.upload_session_id, user)
    source = get_session(req.source_session_id)
    uploaded = get_session(req.upload_session_id)
    if not source or not uploaded:
        raise HTTPException(status_code=404, detail="版本不存在")
    if not uploaded.get("pending_link"):
        raise HTTPException(status_code=409, detail="外部文档必须是通过上传得到的尚未关联的文档")
    if (req.note or "").strip():
        req.note = req.note.strip()[:120]
    owner = _owner_of(req.source_session_id, user)
    try:
        imported = await run_in_threadpool(
            imports.import_document,
            req.source_session_id, owner, req.upload_session_id,
            uploaded.get("original_filename") or uploaded.get("filename") or "导入文档.docx",
            note=req.note or None)
    except Exception as exc:
        raise _translate(exc) or HTTPException(status_code=500, detail="导入失败")
    if imported.get("total_to_process"):
        from app.services.word_locks import session_lock
        from app.services.word_opt_service import save_session
        with session_lock(imported["session_id"]):
            current = get_session(imported["session_id"])
            if current is not None and not current.get("generation_started"):
                current["generation_started"] = True
                save_session(current)
                background_tasks.add_task(process_word_session_full, imported["session_id"])
    return {"session": imported, "generation_started": bool(imported.get("total_to_process"))}


@router.get("/session/{session_id}/imports")
async def list_imports(session_id: str, card_key: Optional[str] = Query(None),
                       db: Session = Depends(get_db)):
    """某个版本的导入记录（新的在前）。"""
    from app.services import word_import_service as imports
    user = _current_user(card_key, db)
    _require_owned(session_id, user)
    return {"imports": imports.list_imports(session_id)}
