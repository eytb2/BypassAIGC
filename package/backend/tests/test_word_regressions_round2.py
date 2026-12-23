"""第二轮回归：账号 id 复用、复制范围、历史链、旧会话与临时上传。

与 test_word_documents 共用同一套隔离环境。运行：python -m unittest discover -s package/backend/tests
"""

import io
import json
import os
import time
import unittest
import uuid
from datetime import datetime, timedelta
from unittest.mock import patch

import _test_env  # noqa: F401  建立共用的临时数据目录与数据库环境

import docx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.database import Base, SessionLocal, engine
from app.models.models import User
from app.routes import word_opt, word_docs
from app.services import word_docs_service as docs
from app.services import word_opt_service as word
from app.services import word_version_service as version

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
BODY = "综上所述，这一方法具有重要的意义，为后续研究奠定了坚实基础。"
OTHER = "随着人工智能技术的快速发展，深度学习在图像识别领域取得了显著突破。"
S3 = "本文提出一种融合注意力机制的轻量级识别模型，用于提升小样本场景的准确率。"


def build_docx(*paragraphs):
    document = docx.Document()
    document.add_paragraph("标题")
    for text in paragraphs:
        document.add_paragraph(text)
    stream = io.BytesIO()
    document.save(stream)
    return stream.getvalue()


class Api:
    def __init__(self):
        app = FastAPI()
        app.include_router(word_opt.router, prefix="/api")
        app.include_router(word_docs.router, prefix="/api")
        self.client = TestClient(app)

    def get(self, path, key, expect=200, **params):
        query = dict(params, card_key=key)
        response = self.client.get(path, params=query)
        assert response.status_code == expect, (response.status_code, response.text)
        return response.json() if response.content else None

    def post(self, path, key, json_body=None, expect=200):
        response = self.client.post(path, params={"card_key": key}, json=json_body or {})
        assert response.status_code == expect, (response.status_code, response.text)
        return response.json() if response.content else None

    def upload(self, key, name, content):
        response = self.client.post("/api/word-opt/upload", data={"card_key_f": key, "precheck": "1"},
                                    files={"file": (name, content, DOCX_MIME)})
        assert response.status_code == 200, response.text
        return response.json()["session_id"]


def add_user(key, email, admin=False, created_at=None):
    db = SessionLocal()
    try:
        user = User(card_key=key, access_link=key.lower() + "-r2", email=email, is_admin=admin)
        if created_at is not None:
            user.created_at = created_at
        db.add(user)
        db.commit()
        db.refresh(user)
        return user.id, user.created_at
    finally:
        db.close()


class FakeModel:
    """替身模型：只统计调用次数并记录每次请求的正文。"""

    def __init__(self, *args, **kwargs):
        pass

    async def complete(self, messages, temperature=0.7, **kwargs):
        FakeModel.calls.append(messages)
        return json.dumps({"suggestions": [{"text": f"改写第 {len(FakeModel.calls)} 次。", "type": "重构"}]})


FakeModel.calls = []


def run_generation(session_id):
    FakeModel.calls = []
    with patch.object(word, "AIService", FakeModel):
        import asyncio
        asyncio.run(word.process_word_session_full(session_id))
    return len(FakeModel.calls)


class AccountIdReuseTests(unittest.TestCase):
    """账号被删除后 id 被新账号复用：新账号不能读到或改动旧账号的任何 Word 数据。"""

    def setUp(self):
        Base.metadata.create_all(engine)
        self.api = Api()
        self.stamp = datetime.utcnow().replace(microsecond=0)
        self.token = uuid.uuid4().hex[:10]

    def test_new_account_with_reused_id_inherits_nothing(self):
        old_key = "R2-OLD-" + self.token
        old_id, _ = add_user(old_key, "old-" + self.token + "@example.test", created_at=self.stamp)
        session_id = self.api.upload(old_key, "旧账号.docx", build_docx(BODY, OTHER, S3))
        document_id = self.api.post(f"/api/word-docs/session/{session_id}/link", old_key)["document"]["document_id"]
        self.api.post(f"/api/word-opt/session/{session_id}/apply", old_key,
                      {"sentence_id": "p1_s0", "selected_text": "旧账号改写后的句子。"})

        # 删除这个账号，再新建一个账号：SQLite 会把最大的 id 分配给它。
        time.sleep(0.01)
        db = SessionLocal()
        try:
            db.query(User).filter(User.id == old_id).delete()
            db.add(User(card_key="R2-NEW-" + self.token, access_link="new-" + self.token,
                        email="new-" + self.token + "@example.test"))
            db.commit()
            new_id = db.query(User).filter(User.card_key == "R2-NEW-" + self.token).first().id
        finally:
            db.close()
        self.assertEqual(new_id, old_id, "前提：新账号复用了被删除账号的 id")
        new_key = "R2-NEW-" + self.token

        for path in (f"/api/word-opt/session/{session_id}", f"/api/word-opt/session/{session_id}/progress",
                     f"/api/word-opt/session/{session_id}/docx", f"/api/word-opt/session/{session_id}/export",
                     f"/api/word-docs/session/{session_id}/history", f"/api/word-docs/session/{session_id}/imports",
                     f"/api/word-opt/sessions"):
            expect = 404 if not path.endswith("sessions") else 200
            self.api.get(path, new_key, expect=expect)
        self.assertEqual(self.api.get("/api/word-opt/sessions", new_key), [])
        self.assertEqual(self.api.get("/api/word-docs/documents", new_key), [])
        for path, body in ((f"/api/word-docs/session/{session_id}/lock", {"locked": True}),
                           (f"/api/word-docs/session/{session_id}/meta", {"note": "x"}),
                           (f"/api/word-docs/session/{session_id}/fork", {"scope": "full"}),
                           (f"/api/word-docs/session/{session_id}/unlink", {}),
                           (f"/api/word-opt/session/{session_id}/apply", {"sentence_id": "p1_s0", "selected_text": "x"}),
                           (f"/api/word-opt/session/{session_id}/restore", {"sentence_id": "p1_s0"}),
                           (f"/api/word-opt/session/{session_id}/apply-all", {}),
                           (f"/api/word-docs/session/{session_id}/sentence/adopt-old",
                            {"sentence_id": "p1_s0", "text": "y"}),
                           (f"/api/word-docs/precheck/discard", {"session_id": session_id})):
            self.api.post(path, new_key, body, expect=404)
        self.assertEqual(self.api.client.delete(f"/api/word-opt/session/{session_id}",
                                                params={"card_key": new_key}).status_code, 404)
        renamed = self.api.client.patch(f"/api/word-docs/documents/{document_id}",
                                        params={"card_key": new_key}, json={"name": "抢占"})
        self.assertEqual(renamed.status_code, 404)
        # 预检只在本人范围内比较：不会把旧账号的文档当作候选。
        upload = self.api.client.post("/api/word-opt/upload", data={"card_key_f": new_key, "precheck": "1"},
                                      files={"file": ("新账号.docx", build_docx(BODY), DOCX_MIME)}).json()
        self.assertEqual(upload["precheck"]["candidates"], [])

        # 旧数据原样保留，等原账号恢复访问时仍然可用。
        session = word.get_session(session_id)
        self.assertEqual(session["paragraphs"][1]["sentences"][0]["current_text"], "旧账号改写后的句子。")
        registry = docs.get_document(old_id, document_id)
        self.assertEqual(registry["name"], "旧账号.docx")


class ForkScopeTests(unittest.TestCase):
    """复制范围决定且只决定重新生成哪些句子：未选中的句子不会被送去调用模型。"""

    def setUp(self):
        Base.metadata.create_all(engine)
        self.api = Api()
        self.token = uuid.uuid4().hex[:10]
        self.key = "R2-FORK-" + self.token
        add_user(self.key, self.key.lower() + "@example.test")
        self.parent = self.api.upload(self.key, "范围.docx", build_docx(BODY, OTHER, S3))
        self.api.post(f"/api/word-docs/session/{self.parent}/link", self.key)

    def regenerate_ids(self, session_id):
        return [s["id"] for p in word.get_session(session_id)["paragraphs"] for s in p["sentences"]
                if s.get("regenerate")]

    def test_selection_only_generates_for_the_chosen_sentence(self):
        draft = self.api.post(f"/api/word-docs/session/{self.parent}/fork", self.key,
                              {"scope": "selection", "sentence_ids": ["p2_s0"]})
        self.assertEqual(self.regenerate_ids(draft["session_id"]), ["p2_s0"])
        self.assertEqual(draft["total_to_process"], 1)
        self.assertEqual(run_generation(draft["session_id"]), 1, "未选中的句子不能被送去调用模型")

    def test_review_only_generates_for_pending_marks(self):
        draft = self.api.post(f"/api/word-docs/session/{self.parent}/fork", self.key, {"scope": "selection",
                                                                                       "sentence_ids": ["p2_s0"]})
        draft_id = draft["session_id"]
        self.api.post(f"/api/word-docs/session/{draft_id}/meta", self.key, {"review_marks": [
            {"sentence_id": "p1_s0", "state": "skipped"}, {"sentence_id": "p2_s0", "state": "done"},
            {"sentence_id": "p3_s0", "state": "pending"}]})
        review = self.api.post(f"/api/word-docs/session/{draft_id}/fork", self.key, {"scope": "review"})
        self.assertEqual(self.regenerate_ids(review["session_id"]), ["p3_s0"])
        self.assertEqual(run_generation(review["session_id"]), 1)

    def test_review_with_no_pending_mark_completes_without_generating(self):
        draft = self.api.post(f"/api/word-docs/session/{self.parent}/fork", self.key, {"scope": "review"})
        self.assertEqual(draft["status"], "completed")
        self.assertEqual(draft["total_to_process"], 0)
        self.assertEqual(run_generation(draft["session_id"]), 0)
        self.assertIsNone(draft.get("generation_started") or None)

    def test_unknown_sentence_id_rejects_the_whole_fork(self):
        before = len(self.api.get("/api/word-docs/documents", self.key)[0]["versions"])
        self.api.post(f"/api/word-docs/session/{self.parent}/fork", self.key,
                      {"scope": "selection", "sentence_ids": ["p2_s0", "p9_s9"]}, expect=400)
        self.api.post(f"/api/word-docs/session/{self.parent}/fork", self.key,
                      {"scope": "full", "sentence_ids": ["p1_s0"]}, expect=400)
        self.assertEqual(len(self.api.get("/api/word-docs/documents", self.key)[0]["versions"]), before)

    def test_retry_only_generates_for_the_original_targets(self):
        draft = self.api.post(f"/api/word-docs/session/{self.parent}/fork", self.key,
                              {"scope": "selection", "sentence_ids": ["p2_s0"]})
        session_id = draft["session_id"]
        word.merge_suggestions(session_id, {}, status="failed", error_message="x")
        self.api.post(f"/api/word-opt/session/{session_id}/retry", self.key)
        self.assertEqual(run_generation(session_id), 1)


class SingleSentenceRegenerationTests(unittest.TestCase):
    """单句重新生成使用当前文字、当前段落、有界历史与备注，与批量处理一致。"""

    def setUp(self):
        Base.metadata.create_all(engine)
        self.token = uuid.uuid4().hex[:10]
        self.key = "R2-ONE-" + self.token
        self.key_email = self.key.lower() + "@example.test"
        add_user(self.key, self.key_email)
        self.session_id = self._upload()

    def _upload(self):
        api = Api()
        # 同一段落里有两句话：检验单句重新生成使用的是「当前段落」的文字。
        session_id = api.upload(self.key, "单句.docx", build_docx(BODY + OTHER))
        api.post(f"/api/word-docs/session/{session_id}/link", self.key)
        return session_id

    def test_request_contains_current_text_paragraph_history_and_note(self):
        word.apply_sentence_suggestion(self.session_id, "p1_s0", selected_text="手动改过的句子。")
        word.apply_sentence_suggestion(self.session_id, "p1_s1", selected_text="第二句也改过。")
        version.update_meta(self.session_id, note="术语不要改")
        api = Api()
        FakeModel.calls = []
        with patch.object(word, "AIService", FakeModel):
            result = api.client.post(f"/api/word-opt/session/{self.session_id}/generate-suggestion",
                                     params={"card_key": self.key}, json={"sentence_id": "p1_s0", "force": True})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(len(FakeModel.calls), 1)
        user_prompt = FakeModel.calls[0][1]["content"]
        self.assertIn("手动改过的句子。", user_prompt)
        context = user_prompt.split("【周围上下文】：")[1].split("【修改参考】")[0]
        self.assertIn("第二句也改过。", context, "上下文应使用段落当前的文字")
        self.assertNotIn(OTHER, context, "上下文不应使用段落的最初原文")
        self.assertIn("〔手动修改〕", user_prompt, "应带上这句话的修改历史")
        self.assertIn("术语不要改", user_prompt)
        self.assertIn("不是最初的原文", FakeModel.calls[0][0]["content"])
        saved = word.get_session(self.session_id)["paragraphs"][1]["sentences"][0]
        self.assertEqual(saved["current_text"], "手动改过的句子。", "生成建议不改动正文")
        self.assertEqual(len(saved["suggestions"]), 1)


class LegacySessionTests(unittest.TestCase):
    """旧版未登记会话：补登记后才允许复制与导入；登记与实际会话保持一致。"""

    def setUp(self):
        Base.metadata.create_all(engine)
        self.api = Api()
        self.token = uuid.uuid4().hex[:10]
        self.key = "R2-LEGACY-" + self.token
        self.email = self.key.lower() + "@example.test"
        self.user_id, _ = add_user(self.key, self.email)
        path = os.path.join(os.environ["DATA_DIR"], f"legacy-{self.token}.docx")
        build = docx.Document()
        build.add_paragraph("标题")
        build.add_paragraph(BODY)
        build.save(path)
        # 旧版会话：由旧代码创建，没有账号身份指纹，也没有登记到任何文档。
        self.session = word.parse_docx_to_session(path, "legacy.docx", user_id=self.user_id,
                                                  user_email=self.email)
        legacy = word.get_session(self.session["session_id"])
        legacy.pop("owner_key", None)
        word.save_session(legacy)

    def test_unstamped_legacy_is_inaccessible_after_id_reuse(self):
        sid = self.session["session_id"]
        with SessionLocal() as db:
            user = db.get(User, self.user_id)
            user.created_at = datetime.utcnow() + timedelta(days=1)
            db.commit()
        self.api.get(f"/api/word-opt/session/{sid}", self.key, expect=404)
        self.assertEqual(self.api.get("/api/word-opt/sessions", self.key), [])
        self.assertEqual(self.api.get("/api/word-docs/documents", self.key), [])
        res = self.api.client.post("/api/word-opt/upload", data={"card_key_f": self.key, "precheck": "1"},
                                   files={"file": ("副本.docx", build_docx(BODY), DOCX_MIME)})
        self.assertEqual(res.json()["precheck"]["candidates"], [])
        self.assertEqual(self.api.client.delete(f"/api/word-opt/session/{sid}",
                         params={"card_key": self.key}).status_code, 404)
        self.assertIsNotNone(word.get_session(sid))

    def test_unverifiable_legacy_is_not_claimed(self):
        sid = self.session["session_id"]
        legacy = word.get_session(sid)
        legacy.pop("created_at")
        word.save_session(legacy)
        self.assertEqual(self.api.get("/api/word-docs/documents", self.key), [])
        self.api.get(f"/api/word-opt/session/{sid}", self.key, expect=404)
        self.assertIsNone(word.get_session(sid).get("document_id"))

    def test_legacy_admin_display_label_is_not_an_email(self):
        sid = self.session["session_id"]
        legacy = word.get_session(sid)
        legacy["user_email"] = "管理员自建"
        word.save_session(legacy)
        with SessionLocal() as db:
            user = db.get(User, self.user_id)
            user.email = None
            db.commit()
            self.assertEqual(self.api.get("/api/word-docs/documents", self.key), [])
            user.is_admin = True
            db.commit()
        docs = self.api.get("/api/word-docs/documents", self.key)
        self.assertEqual(docs[0]["versions"][0]["session_id"], sid)

    def test_direct_import_without_targets_is_complete(self):
        sid = self.session["session_id"]
        upload = self.api.upload(self.key, "外部.docx", build_docx("今天下雨了。"))
        draft = self.api.post("/api/word-docs/import", self.key,
                              {"source_session_id": sid, "upload_session_id": upload})["session"]
        self.assertEqual((draft["total_to_process"], draft["status"], draft["progress"]), (0, "completed", 100))
        self.assertTrue(draft["owner_key"])
        self.assertEqual(draft["document_id"], word.get_session(sid)["document_id"])
        self.assertIsNone(word.get_session(upload))

    def test_fork_and_import_ensure_the_parent_is_registered(self):
        session_id = self.session["session_id"]
        self.assertIsNone(word.get_session(session_id).get("document_id"))
        fork = self.api.post(f"/api/word-docs/session/{session_id}/fork", self.key, {"scope": "full"})
        self.assertTrue(fork["document_id"])
        self.assertEqual(word.get_session(session_id)["document_id"], fork["document_id"])
        documents = self.api.get("/api/word-docs/documents", self.key)
        self.assertEqual([v["session_id"] for d in documents for v in d["versions"]],
                         [session_id, fork["session_id"]], "旧会话与其草稿登记在同一份文档下")
        document_id = documents[0]["document_id"]

        upload_id = self.api.upload(self.key, "外部稿.docx", build_docx(BODY, OTHER))
        self.api.post("/api/word-docs/import", self.key,
                      {"source_session_id": session_id, "upload_session_id": upload_id})
        after = self.api.get("/api/word-docs/documents", self.key)
        self.assertEqual([d["document_id"] for d in after], [document_id])
        self.assertEqual(len(after[0]["versions"]), 3)
        self.assertEqual(word.get_session(upload_id), None, "导入完成后临时上传被清理")


class HistoryChainTests(unittest.TestCase):
    """v1 手动编辑 → 复制 v2（不做新编辑）→ 在 v2 上导入段落前移的 v3：历史沿导入与复制关系双向相连。"""

    S1 = "综上所述，这一方法具有重要的意义，为后续研究奠定了坚实基础。"
    S2 = "随着人工智能技术的快速发展，深度学习在图像识别领域取得了显著突破。"
    INSERTED = "绪论部分首先介绍研究背景，并说明本文所要解决的主要问题。"
    EXTERNAL = "综上所述，该方法意义重要，为后续研究打下了基础。"

    def setUp(self):
        Base.metadata.create_all(engine)
        self.token = uuid.uuid4().hex[:10]
        self.key = "R2-CHAIN-" + self.token
        add_user(self.key, self.key.lower() + "@example.test")
        self.api = Api()
        self.v1 = self.api.upload(self.key, "初稿.docx", build_docx(self.S1, self.S2))
        self.api.post(f"/api/word-docs/session/{self.v1}/link", self.key)
        self.api.post(f"/api/word-opt/session/{self.v1}/apply", self.key,
                      {"sentence_id": "p1_s0", "selected_text": "在 v1 里手动改写的句子。", "suggestion_id": 1})

    def history(self, session_id, sentence_id):
        """当前版本自己的条目不带 session_id；来自其他版本的条目带有来源版本的 session_id。"""
        return self.api.get(f"/api/word-docs/session/{session_id}/history", self.key,
                            sentence_id=sentence_id)["history"]

    @staticmethod
    def own(history):
        return [h for h in history if not h.get("session_id")]

    def test_linked_copies_and_exports_retain_history_and_order(self):
        doc_id = word.get_session(self.v1)["document_id"]
        exported = self.api.client.get(f"/api/word-opt/session/{self.v1}/export",
                                       params={"card_key": self.key}).content
        ids = [self.v1]
        for content in [build_docx(self.S1, self.S2), exported]:
            new = self.api.upload(self.key, "毕业论文（1）.docx", content)
            ids.append(new)
            doc = self.api.post(f"/api/word-docs/session/{new}/link", self.key,
                                {"document_id": doc_id, "parent_session_id": self.v1})["document"]
            self.assertEqual([v["session_id"] for v in doc["versions"]], ids)
            history = self.history(new, "p1_s0")
            self.assertEqual([(h["session_id"], h["version_number"]) for h in history],
                             [(sid, i) for i, sid in enumerate(ids[:-1], 1)])
            self.api.post(f"/api/word-docs/session/{new}/sentence/adopt-old", self.key,
                          {"sentence_id": "p1_s0", "text": "本次采用了新的说法。"})
            self.assertTrue(any(h.get("session_id") == new for h in self.history(self.v1, "p1_s0")))
        self.api.post(f"/api/word-docs/session/{new}/unlink", self.key)
        self.assertFalse(any(h.get("session_id") == new for h in self.history(self.v1, "p1_s0")))

    def test_import_preview_distinguishes_preservation_from_restoring(self):
        upload = self.api.upload(self.key, "原句.docx", build_docx(self.S1, self.S2))
        path = f"/api/word-docs/session/{upload}/compare"
        preview = self.api.get(path, self.key, other=self.v1, import_preview=True)
        self.assertTrue(preview["rows"][1]["preserve"])
        normal = self.api.get(path, self.key, other=self.v1)
        self.assertEqual(normal["counts"]["modified"], 1)
        self.assertNotIn("preserve", normal["rows"][1])
        new = self.api.post("/api/word-docs/import", self.key,
                            {"source_session_id": self.v1, "upload_session_id": upload})["session"]
        for before, after in [(self.v1, new["session_id"]), (new["session_id"], self.v1)]:
            diff = self.api.get(f"/api/word-docs/session/{after}/compare", self.key, other=before)
            self.assertEqual(diff["counts"]["modified"], 0)

    def test_branch_from_first_version_appends_after_existing_draft(self):
        drafts = [self.api.post(f"/api/word-docs/session/{self.v1}/fork", self.key,
                                {"scope": "review"})["session_id"] for _ in range(2)]
        versions = self.api.get("/api/word-docs/documents", self.key)[0]["versions"]
        self.assertEqual([v["session_id"] for v in versions], [self.v1, *drafts])
        self.assertEqual([v["parent_session_id"] for v in versions[1:]], [self.v1, self.v1])

    def test_history_is_chained_both_ways_across_import_and_fork(self):
        # v2 is copied from v1 and gets no edit of its own.
        v2 = self.api.post(f"/api/word-docs/session/{self.v1}/fork", self.key,
                           {"scope": "selection", "sentence_ids": ["p2_s0"]})["session_id"]
        # v3 is imported on top of v2; the external file shifts everything down by one paragraph.
        upload = self.api.upload(self.key, "外部稿.docx", build_docx(self.INSERTED, self.EXTERNAL, self.S2))
        v3 = self.api.post("/api/word-docs/import", self.key,
                           {"source_session_id": v2, "upload_session_id": upload})["session"]["session_id"]
        new_sentence = next(s["id"] for p in word.get_session(v3)["paragraphs"] for s in p["sentences"]
                            if s["original_text"] == self.EXTERNAL)
        self.assertEqual(new_sentence, "p2_s0", "外部文档在前面插入一段后，这句话的位置整体后移")

        # From the oldest version: its own edit plus the later external change.
        oldest = self.history(self.v1, "p1_s0")
        self.assertEqual([h["after"] for h in self.own(oldest)], ["在 v1 里手动改写的句子。"])
        self.assertTrue(any(h.get("session_id") == v3 and h["method"] == "import" for h in oldest),
                        "最早的版本应能看到之后版本里对同一句话的修改")

        # From the newest version: the edit made in the oldest version, although the version in between has none.
        newest = self.history(v3, new_sentence)
        self.assertTrue(any(h.get("session_id") == self.v1 and h["after"] == "在 v1 里手动改写的句子。" for h in newest),
                        "v2 没有自己的修改，v1 的修改仍要沿复制关系到达 v3")
        self.assertFalse(any(h.get("session_id") == v2 for h in newest), "v2 没有自己的修改，不应出现它的条目")
        # The external change is recorded in the new version itself, with the previous version as the "before" text.
        own_import = [h for h in self.own(newest) if h["method"] == "import"]
        self.assertEqual([(h["before"], h["after"]) for h in own_import], [("在 v1 里手动改写的句子。", self.EXTERNAL)])

        # A sentence in a different position never shows this history.
        other = self.history(v3, "p3_s0")
        self.assertEqual([h["after"] for h in other if h["method"] in ("adopt", "manual", "import")], [])

    def test_deleting_the_middle_version_does_not_break_history(self):
        v2 = self.api.post(f"/api/word-docs/session/{self.v1}/fork", self.key,
                           {"scope": "selection", "sentence_ids": ["p2_s0"]})["session_id"]
        upload = self.api.upload(self.key, "外部稿.docx", build_docx(self.EXTERNAL, self.S2))
        v3 = self.api.post("/api/word-docs/import", self.key,
                           {"source_session_id": v2, "upload_session_id": upload})["session"]["session_id"]
        response = self.api.client.delete(f"/api/word-opt/session/{v2}", params={"card_key": self.key})
        self.assertEqual(response.status_code, 200)
        # Neither end returns an error, and nothing from the deleted version or an unrelated sentence is mixed in.
        for session_id, sentence_id in ((self.v1, "p1_s0"), (v3, "p1_s0")):
            entries = self.history(session_id, sentence_id)
            self.assertTrue(entries, "删除中间版本后，这一端自己的修改记录仍然可见")
            self.assertTrue(all(not h.get("session_id") or h["session_id"] in (self.v1, v3) for h in entries))


class RegistryRepairTests(unittest.TestCase):
    """启动时核对登记与实际会话：清理指向已删除会话、重复的条目，并修正不一致的 document_id。"""

    def setUp(self):
        Base.metadata.create_all(engine)
        self.token = uuid.uuid4().hex[:10]
        self.key = "R2-REPAIR-" + self.token
        self.owner, _ = add_user(self.key, self.key.lower() + "@example.test")
        self.api = Api()
        self.keep = self.api.upload(self.key, "保留.docx", build_docx(BODY))
        self.gone = self.api.upload(self.key, "将被删除.docx", build_docx(OTHER))
        self.api.post(f"/api/word-docs/session/{self.keep}/link", self.key)
        document = self.api.post(f"/api/word-docs/session/{self.gone}/link", self.key,
                                 {"document_id": word.get_session(self.keep)["document_id"]})["document"]
        self.document_id = document["document_id"]
        self.registry_path = os.path.join(docs.DOCS_ROOT, str(self.owner), self.document_id + ".json")

    def read_registry(self):
        with open(self.registry_path, encoding="utf-8") as handle:
            return json.load(handle)

    def test_startup_repair_removes_dangling_and_duplicate_entries(self):
        import shutil
        # Damage the registry the way interrupted writes can: a duplicate entry and a version removed from disk.
        registry = self.read_registry()
        registry["versions"].append(dict(registry["versions"][0]))
        with open(self.registry_path, "w", encoding="utf-8") as handle:
            json.dump(registry, handle)
        shutil.rmtree(os.path.join(word.DATA_DIR, self.gone))
        self.assertEqual(len(self.read_registry()["versions"]), 3)

        report = docs.repair_registry()

        self.assertEqual(report["removed_dangling"], 1)
        self.assertEqual(report["merged_duplicates"], 1)
        ids = [v["session_id"] for v in self.read_registry()["versions"]]
        self.assertEqual(ids, [self.keep])
        versions = self.api.get("/api/word-docs/documents", self.key)[0]["versions"]
        self.assertEqual([v["session_id"] for v in versions], [self.keep], "工作台里每个版本只出现一次")

    def test_repair_keeps_sessions_and_restores_a_mismatched_document_id(self):
        session = word.get_session(self.keep)
        session["document_id"] = "f" * 32
        word.save_session(session)

        report = docs.repair_registry()

        self.assertEqual(word.get_session(self.keep)["paragraphs"][1]["sentences"][0]["original_text"], BODY,
                         "修复不改动正文")
        self.assertEqual(word.get_session(self.keep)["document_id"], self.document_id)
        self.assertGreaterEqual(report["fixed_document_id"], 1)

    def test_a_version_cannot_become_its_own_ancestor(self):
        child = self.api.post(f"/api/word-docs/session/{self.keep}/fork", self.key,
                             {"scope": "selection", "sentence_ids": ["p1_s0"]})["session_id"]
        grandchild = self.api.post(f"/api/word-docs/session/{child}/fork", self.key,
                                   {"scope": "selection", "sentence_ids": ["p1_s0"]})["session_id"]
        for parent, label in ((self.keep, "自己"), (grandchild, "后续版本")):
            self.api.post(f"/api/word-docs/session/{self.keep}/move", self.key,
                          {"document_id": self.document_id, "parent_session_id": parent}, expect=400)
        # A valid ancestor is still accepted, and the version tree is unchanged after the rejected attempts.
        self.api.post(f"/api/word-docs/session/{grandchild}/move", self.key,
                      {"document_id": self.document_id, "parent_session_id": self.keep})
        self.assertEqual(word.get_session(self.keep).get("forked_from"), None)


class LargeDocumentAlignmentTests(unittest.TestCase):
    """超过 6000 句的文档不再被静默截断；超出计算上限的替换块会明确标记。"""

    @staticmethod
    def sentences(prefix, texts):
        return {"paragraphs": [{"id": "p0", "sentences": [
            {"id": f"{prefix}{index}", "original_text": text, "current_text": text}
            for index, text in enumerate(texts)]}]}

    def test_every_sentence_is_aligned_past_the_old_limit(self):
        from app.services.word_compare_service import compare_sessions
        texts = [f"这是第{index}句用于验证长文档对齐的正文内容。" for index in range(7000)]
        revised = list(texts)
        for index in range(0, 7000, 7):
            revised[index] = revised[index] + "补充说明。"
        result = compare_sessions(self.sentences("a", texts), self.sentences("b", revised))
        self.assertEqual(sum(result["counts"].values()), 7000, "每一句都要出现在结果里")
        self.assertEqual(result["counts"]["modified"], 1000)
        self.assertEqual(result["counts"]["added"], 0)
        self.assertEqual(result["counts"]["removed"], 0)
        self.assertEqual(result["limited_blocks"], 0)

    def test_an_oversized_block_is_reported_instead_of_truncating(self):
        from app.services.word_compare_service import compare_sessions
        old = [f"完全不同的旧句子编号{index}，内容彼此无关，用于构成整篇替换。{index % 97}" for index in range(900)]
        new = [f"另一批全新的句子编号{index}，与旧句子没有任何关系。{index % 89}" for index in range(900)]
        result = compare_sessions(self.sentences("a", old), self.sentences("b", new))
        self.assertEqual(result["limited_blocks"], 1, "整篇替换的块必须明确标记为近似对齐")
        self.assertEqual(sum(result["counts"].values()), 1800, "没有静默丢弃任何句子")


if __name__ == "__main__":
    unittest.main()
