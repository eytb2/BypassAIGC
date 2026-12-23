"""Word 文档工作台：上传预检、确认关联、权限隔离、版本与锁定的接口级测试。

与 test_regressions 共用同一套隔离环境（临时数据目录与 SQLite），
因此无论哪个文件先被导入，测试行为都一致。

运行：python -m unittest discover -s package/backend/tests
"""

import io
import os
import sys
import unittest

import _test_env  # noqa: F401  建立共用的临时数据目录与数据库环境

import docx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.database import Base, SessionLocal, engine
from app.models.models import User
from app.routes import word_opt, word_docs
from app.services import word_opt_service as word
from app.services import word_version_service as version
from unittest.mock import patch
import json


DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
BODY = "综上所述，这一方法具有重要的意义，为后续研究奠定了坚实基础。"


def tearDownModule():
    engine.dispose()


def build_docx(*paragraphs, bold_last=False):
    """生成一份 docx 的字节内容；bold_last 让末段带加粗片段，覆盖跨 run 替换。"""
    document = docx.Document()
    document.add_paragraph("标题")
    for index, text in enumerate(paragraphs):
        paragraph = document.add_paragraph(text)
        if bold_last and index == len(paragraphs) - 1:
            paragraph.add_run("加粗尾巴。").bold = True
    stream = io.BytesIO()
    document.save(stream)
    return stream.getvalue()


class Api:
    """极简的测试客户端封装，让用例读起来接近用户操作。"""

    def __init__(self):
        app = FastAPI()
        app.include_router(word_opt.router, prefix="/api")
        app.include_router(word_docs.router, prefix="/api")
        self.client = TestClient(app)
        self.model_calls = 0

    def get(self, path, key=None, expect=200, **params):
        query = dict(params)
        if key:
            query["card_key"] = key
        response = self.client.get(path, params=query or None)
        assert response.status_code == expect, (response.status_code, response.text)
        return response.json() if response.content else None

    def post(self, path, key=None, json=None, expect=200):
        response = self.client.post(path, params={"card_key": key} if key else None, json=json or {})
        assert response.status_code == expect, (response.status_code, response.text)
        return response.json() if response.content else None

    def upload(self, key, name, content, precheck=True):
        data = {"card_key_f": key}
        if precheck:
            data["precheck"] = "1"
        response = self.client.post("/api/word-opt/upload", data=data,
                                    files={"file": (name, content, DOCX_MIME)})
        assert response.status_code == 200, response.text
        assert "session_id" in response.json(), response.text
        return response.json()


class DocumentFlowTests(unittest.TestCase):
    """按用户的真实操作顺序走一遍：上传 → 预检 → 确认 → 编辑 → 复制 → 定稿。"""

    @classmethod
    def setUpClass(cls):
        Base.metadata.create_all(engine)
        db = SessionLocal()
        for key, link in (("KEY_ALICE", "alice"), ("KEY_BOB", "bob")):
            db.add(User(card_key=key, access_link=link, email=link + "@example.test"))
        db.commit()
        db.close()
        cls.api = Api()

    def test_01_precheck_upload_does_not_register_or_call_model(self):
        first = self.api.upload("KEY_ALICE", "论文.docx", build_docx(BODY))
        self.assertTrue(first["needs_link_confirm"])
        self.assertIsNone(first.get("generation_started"))
        self.assertEqual(first["precheck"]["suggestion"], "independent")
        # 仅预检：没有登记文档，也没有启动后台建议生成。
        self.assertEqual(self.api.get("/api/word-docs/documents", "KEY_ALICE"), [])
        self.assertFalse(os.path.exists(os.path.join(word.DATA_DIR, first["session_id"], "sentence_history.jsonl")))

    def test_02_confirm_link_registers_once_and_starts_generation_once(self):
        first = self.api.upload("KEY_ALICE", "论文.docx", build_docx(BODY))
        session_id = first["session_id"]
        started = self.api.post(f"/api/word-docs/session/{session_id}/link", "KEY_ALICE")
        self.assertTrue(started["generation_started"])
        document_id = started["document"]["document_id"]
        again = self.api.post(f"/api/word-docs/session/{session_id}/link", "KEY_ALICE")
        self.assertFalse(again["generation_started"])
        self.assertEqual(again["document"]["document_id"], document_id)
        documents = self.api.get("/api/word-docs/documents", "KEY_ALICE")
        self.assertEqual(len(documents), 1)
        self.assertEqual(documents[0]["name"], "论文.docx")
        self.__class__.document_id = document_id
        self.__class__.first_session_id = session_id

    def test_03_precheck_finds_own_versions_but_excludes_itself(self):
        result = self.api.upload("KEY_ALICE", "论文(1) - 副本.docx", build_docx(BODY))
        candidates = result["precheck"]["candidates"]
        self.assertEqual(result["precheck"]["suggestion"], "exact")
        self.assertEqual([c["session_id"] for c in candidates], [self.first_session_id])
        self.assertTrue(all(c["document_id"] for c in candidates))

    def test_04_confirmed_upload_joins_the_existing_document(self):
        upload = self.api.upload("KEY_ALICE", "论文(1) - 副本.docx", build_docx(BODY))
        joined = self.api.post(f"/api/word-docs/session/{upload['session_id']}/link", "KEY_ALICE",
                               json={"document_id": self.document_id})
        self.assertEqual(len(joined["document"]["versions"]), 2)
        documents = self.api.get("/api/word-docs/documents", "KEY_ALICE")
        self.assertEqual(len(documents), 1)
        # 文档改名前，展示的是稳定名称；每个版本保留自己的上传原名。
        self.assertEqual([v["original_filename"] for v in documents[0]["versions"]],
                         ["论文.docx", "论文(1) - 副本.docx"])
        self.__class__.second_session_id = upload["session_id"]

    def test_05_rename_keeps_original_upload_names(self):
        renamed = self.api.client.patch(f"/api/word-docs/documents/{self.document_id}",
                                        params={"card_key": "KEY_ALICE"}, json={"name": "毕业论文"})
        self.assertEqual(renamed.status_code, 200)
        self.assertEqual(renamed.json()["name"], "毕业论文")
        documents = self.api.get("/api/word-docs/documents", "KEY_ALICE")
        self.assertEqual(documents[0]["name"], "毕业论文")
        self.assertEqual(documents[0]["versions"][0]["original_filename"], "论文.docx")
        for bad in ("", "   ", "a/b", "x" * 121):
            response = self.api.client.patch(f"/api/word-docs/documents/{self.document_id}",
                                             params={"card_key": "KEY_ALICE"}, json={"name": bad})
            self.assertEqual(response.status_code, 400, bad)

    def test_06_precheck_reports_similarity_against_edited_text(self):
        """已改正文也参与比较：重新上传导出后的版本仍能识别。"""
        edited = "由此可见，这一做法价值突出，值得深入研究。"
        self.api.post(f"/api/word-opt/session/{self.first_session_id}/apply", "KEY_ALICE",
                      json={"sentence_id": "p1_s0", "selected_text": edited, "suggestion_id": 2})
        result = self.api.upload("KEY_ALICE", "已降重.docx", build_docx(edited))
        self.assertEqual(result["precheck"]["suggestion"], "exact")
        self.assertEqual(result["precheck"]["candidates"][0]["session_id"], self.first_session_id)
        self.api.post(f"/api/word-opt/session/{self.first_session_id}/restore", "KEY_ALICE",
                      json={"sentence_id": "p1_s0"})

    def test_07_fork_creates_child_version_and_keeps_parent(self):
        self.api.post(f"/api/word-opt/session/{self.second_session_id}/apply", "KEY_ALICE",
                      json={"sentence_id": "p1_s0", "selected_text": "改写后的句子。", "suggestion_id": 1})
        fork = self.api.post(f"/api/word-docs/session/{self.second_session_id}/fork", "KEY_ALICE",
                             json={"scope": "full", "label": "给导师看的版本"})
        self.assertFalse(fork["locked"])
        self.assertEqual(fork["forked_from"], self.second_session_id)
        self.assertEqual(fork["paragraphs"][1]["sentences"][0]["current_text"], "改写后的句子。")
        documents = self.api.get("/api/word-docs/documents", "KEY_ALICE")
        versions = documents[0]["versions"]
        child = next(v for v in versions if v["session_id"] == fork["session_id"])
        self.assertEqual(child["parent_session_id"], self.second_session_id)
        self.assertEqual(child["kind"], "fork")
        self.assertEqual(child["label"], "给导师看的版本")
        # 新版本紧跟其父版本。
        order = [v["session_id"] for v in versions]
        self.assertEqual(order.index(fork["session_id"]), order.index(self.second_session_id) + 1)
        self.__class__.fork_session_id = fork["session_id"]

    def test_08_every_scope_keeps_the_full_text_and_only_picks_what_to_regenerate(self):
        """三种范围都保留父版本当前全文；范围只决定哪些句子重新生成。"""
        # 父版本的第二段正文句已被改写，且父版本处于锁定状态。
        parent = self.api.get(f"/api/word-opt/session/{self.second_session_id}", "KEY_ALICE")
        body = next(s for p in parent["paragraphs"] for s in p["sentences"] if s["id"] == "p1_s0")
        self.assertEqual(body["current_text"], "改写后的句子。")
        self.api.post(f"/api/word-docs/session/{self.second_session_id}/meta", "KEY_ALICE",
                      json={"review_marks": [{"sentence_id": "p1_s0", "state": "pending"}]})

        # 选段：只选标题句。正文里的修改必须保留，绝不能回退成最初的原文。
        picked_title = self.api.post(f"/api/word-docs/session/{self.second_session_id}/fork", "KEY_ALICE",
                                    json={"scope": "selection", "sentence_ids": ["p0_s0"]})
        kept = picked_title["paragraphs"][1]["sentences"][0]
        self.assertEqual(kept["current_text"], "改写后的句子。")
        self.assertTrue(kept["is_applied"])
        self.assertEqual(kept["original_text"], BODY)
        self.assertEqual([s["id"] for p in picked_title["paragraphs"] for s in p["sentences"]
                          if s.get("regenerate")], ["p0_s0"])

        # 选段：只选正文句时，只有它需要重新生成。
        picked_body = self.api.post(f"/api/word-docs/session/{self.second_session_id}/fork", "KEY_ALICE",
                                   json={"scope": "selection", "sentence_ids": ["p1_s0"]})
        self.assertEqual([s["id"] for p in picked_body["paragraphs"] for s in p["sentences"]
                          if s.get("regenerate")], ["p1_s0"])
        self.assertEqual(picked_body["paragraphs"][1]["sentences"][0]["current_text"], "改写后的句子。")

        # 复查：只重新生成带复查标记的句子。
        review = self.api.post(f"/api/word-docs/session/{self.second_session_id}/fork", "KEY_ALICE",
                               json={"scope": "review"})
        self.assertEqual([s["id"] for p in review["paragraphs"] for s in p["sentences"]
                          if s.get("regenerate")], ["p1_s0"])
        self.assertEqual(review["review_marks"], [{"sentence_id": "p1_s0", "state": "pending"}])

        # 全文：所有可优化句子都重新生成，包括已经采纳过的句子。
        full = self.api.post(f"/api/word-docs/session/{self.second_session_id}/fork", "KEY_ALICE",
                             json={"scope": "full"})
        regenerate = {s["id"] for p in full["paragraphs"] for s in p["sentences"] if s.get("regenerate")}
        self.assertIn("p1_s0", regenerate)
        self.assertEqual(full["paragraphs"][1]["sentences"][0]["current_text"], "改写后的句子。")
        self.assertEqual(full["status"], "processing")
        self.assertEqual(full["total_to_process"], len(regenerate))

        # 旧建议被清空，父版本的操作历史不会复制过来，父版本本身保持不变。
        for fork in (picked_title, picked_body, review, full):
            self.assertTrue(all(not s["suggestions"] for p in fork["paragraphs"] for s in p["sentences"]))
            self.assertEqual(self.api.get(f"/api/word-docs/session/{fork['session_id']}/history",
                                          "KEY_ALICE", scope="version")["history"], [])
        self.api.post(f"/api/word-docs/session/{self.second_session_id}/fork", "KEY_ALICE",
                      json={"scope": "selection", "sentence_ids": []}, expect=400)
        self.api.post(f"/api/word-docs/session/{self.second_session_id}/fork", "KEY_ALICE",
                      json={"scope": "everything"}, expect=400)

    def test_09_scores_note_and_marks_survive_locking(self):
        session_id = self.fork_session_id
        self.api.post(f"/api/word-docs/session/{session_id}/meta", "KEY_ALICE",
                      json={"check_rate": 12.34, "aigc_rate": 40, "note": "第一次查重",
                            "review_marks": [{"sentence_id": "p1_s0", "state": "pending"},
                                             {"sentence_id": "p0_s0", "state": "bogus"}]})
        meta = self.api.post(f"/api/word-docs/session/{session_id}/lock", "KEY_ALICE", json={"locked": True})
        self.assertTrue(meta["locked"])
        self.assertEqual(meta["check_rate"], 12.3)
        self.assertEqual(meta["aigc_rate"], 40.0)
        self.assertEqual(meta["note"], "第一次查重")
        self.assertEqual(meta["review_marks"], [{"sentence_id": "p1_s0", "state": "pending"}])
        # 定稿后仍可录入检测比例，但正文不可再改。
        after = self.api.post(f"/api/word-docs/session/{session_id}/meta", "KEY_ALICE",
                              json={"check_rate": 8, "note": "复测定稿"})
        self.assertEqual(after["check_rate"], 8.0)
        self.api.post(f"/api/word-opt/session/{session_id}/apply", "KEY_ALICE",
                      json={"sentence_id": "p1_s0", "selected_text": "定稿后偷改。"}, expect=423)
        for bad in (-1, 100.5, "abc"):
            self.api.post(f"/api/word-docs/session/{session_id}/meta", "KEY_ALICE",
                          json={"aigc_rate": bad}, expect=422 if bad == "abc" else 400)
        self.api.post(f"/api/word-docs/session/{session_id}/lock", "KEY_ALICE", json={"locked": False})

    def test_10_stale_revision_cannot_overwrite_newer_edit(self):
        session_id = self.fork_session_id
        current = self.api.get(f"/api/word-opt/session/{session_id}", "KEY_ALICE")
        revision = current["revision"]
        self.api.post(f"/api/word-opt/session/{session_id}/apply", "KEY_ALICE",
                      json={"sentence_id": "p1_s0", "selected_text": "先到的一版。"})
        self.api.post(f"/api/word-opt/session/{session_id}/apply", "KEY_ALICE",
                      json={"sentence_id": "p1_s0", "selected_text": "后到的旧页面提交。",
                            "expect_revision": revision}, expect=409)
        text = self.api.get(f"/api/word-opt/session/{session_id}", "KEY_ALICE")["paragraphs"][1]["sentences"][0]
        self.assertEqual(text["current_text"], "先到的一版。")

    def test_11_other_users_cannot_see_or_change(self):
        self.assertEqual(self.api.get("/api/word-docs/documents", "KEY_BOB"), [])
        # 预检只在本人范围内比较：Bob 上传同样内容不会得到 Alice 的版本。
        result = self.api.upload("KEY_BOB", "Bob的论文.docx", build_docx(BODY))
        self.assertEqual(result["precheck"]["suggestion"], "independent")
        self.assertEqual(result["precheck"]["candidates"], [])
        path = f"/api/word-docs/session/{self.first_session_id}"
        for request in ((f"{path}/lock", {"locked": True}), (f"{path}/meta", {"note": "x"}),
                        (f"{path}/unlink", None), (f"{path}/fork", {"scope": "full"})):
            self.api.post(request[0], "KEY_BOB", json=request[1], expect=404)
        self.api.post(f"{path}/link", "KEY_BOB", json={"document_id": self.document_id}, expect=404)
        self.api.get(f"/api/word-opt/session/{self.first_session_id}", "KEY_BOB", expect=404)
        self.api.client.patch(f"/api/word-docs/documents/{self.document_id}",
                             params={"card_key": "KEY_BOB"}, json={"name": "抢占"})
        self.api.get("/api/word-docs/documents", None, expect=401)
        self.api.get("/api/word-docs/documents", "KEY_NOBODY", expect=401)
        documents = self.api.get("/api/word-docs/documents", "KEY_ALICE")
        self.assertEqual(len(documents), 1)
        self.assertEqual(documents[0]["name"], "毕业论文")

    def test_12_manual_link_and_unlink(self):
        upload = self.api.upload("KEY_ALICE", "独立成篇.docx", build_docx("今天天气很好，我们去公园散步。"))
        standalone = self.api.post(f"/api/word-docs/session/{upload['session_id']}/link", "KEY_ALICE")
        other_document_id = standalone["document"]["document_id"]
        self.assertNotEqual(other_document_id, self.document_id)
        moved = self.api.post(f"/api/word-docs/session/{upload['session_id']}/move", "KEY_ALICE",
                              json={"document_id": self.document_id,
                                    "parent_session_id": self.second_session_id})
        self.assertEqual(upload["session_id"] in [v["session_id"] for v in moved["versions"]], True)
        documents = self.api.get("/api/word-docs/documents", "KEY_ALICE")
        self.assertEqual(sorted(d["document_id"] for d in documents), [self.document_id])
        self.api.post(f"/api/word-docs/session/{upload['session_id']}/move", "KEY_ALICE",
                      json={"document_id": self.document_id, "parent_session_id": "nope"}, expect=400)
        detached = self.api.post(f"/api/word-docs/session/{upload['session_id']}/unlink", "KEY_ALICE")
        self.assertNotEqual(detached["document_id"], self.document_id)
        self.assertEqual(len(self.api.get("/api/word-docs/documents", "KEY_ALICE")), 2)

    def test_13_export_uses_the_correct_original_file(self):
        """导出基于该版本自己的原件；不同原件的版本不会串用。"""
        content_a = build_docx("甲文档独有的一句话，用来区分不同的原件。")
        content_b = build_docx("乙文档独有的一句话，用来区分不同的原件。")
        first = self.api.upload("KEY_ALICE", "甲.docx", content_a)["session_id"]
        second = self.api.upload("KEY_ALICE", "乙.docx", content_b)["session_id"]
        self.api.post(f"/api/word-docs/session/{second}/link", "KEY_ALICE",
                      json={"document_id": self.document_id})
        response = self.api.client.get(f"/api/word-opt/session/{second}/export",
                                      params={"card_key": "KEY_ALICE"})
        self.assertEqual(response.status_code, 200)
        exported = docx.Document(io.BytesIO(response.content))
        self.assertIn("乙文档独有", exported.paragraphs[1].text)
        self.assertNotIn("甲文档独有", exported.paragraphs[1].text)
        # 仅预检、未确认的上传不会混入文档；已确认的那个版本保留自己的上传原名。
        self.assertIsNone(word.session_summary(first)["document_id"])
        names = {v["session_id"]: v["original_filename"] for v in
                 self.api.get("/api/word-docs/documents", "KEY_ALICE")[0]["versions"]}
        self.assertEqual(names[second], "乙.docx")


class HistoryAndCompareTests(unittest.TestCase):
    """句子历史、采用旧句、跨版本逐句历史与版本对比。"""

    @classmethod
    def setUpClass(cls):
        Base.metadata.create_all(engine)
        cls.api = Api()
        cls.text_v1 = "综上所述，这一方法具有重要的意义，为后续研究奠定了坚实基础。"
        cls.text_v2 = "由此可见，这一做法价值突出，值得后续深入探讨。"
        cls.text_v3 = "总而言之，该方案效果明显，后续可继续扩展应用场景。"
        upload = cls.api.upload("KEY_ALICE", "历史测试.docx", build_docx(cls.text_v1))
        cls.v1 = upload["session_id"]
        cls.api.post(f"/api/word-docs/session/{cls.v1}/link", "KEY_ALICE")

    def _apply(self, session_id, text, expect=200):
        return self.api.post(f"/api/word-opt/session/{session_id}/apply", "KEY_ALICE",
                             json={"sentence_id": "p1_s0", "selected_text": text,
                                   "suggestion_id": 1}, expect=expect)

    def test_01_history_records_before_after_method_and_time(self):
        self._apply(self.v1, self.text_v2)
        self.api.post(f"/api/word-opt/session/{self.v1}/restore", "KEY_ALICE", json={"sentence_id": "p1_s0"})
        self._apply(self.v1, self.text_v3)
        history = self.api.get(f"/api/word-docs/session/{self.v1}/history", "KEY_ALICE")["history"]
        self.assertEqual([h["method"] for h in history], ["adopt", "restore", "adopt"])
        self.assertEqual(history[0]["before"], self.text_v1)
        self.assertEqual(history[0]["after"], self.text_v2)
        self.assertEqual(history[1]["before"], self.text_v2)
        self.assertEqual(history[2]["after"], self.text_v3)
        for entry in history:
            self.assertIn("T", entry["at"])
            self.assertEqual(entry["sentence_id"], "p1_s0")

    def test_02_adopt_old_sentence_appends_history(self):
        self._apply(self.v1, self.text_v2)
        updated = self.api.post(f"/api/word-docs/session/{self.v1}/sentence/adopt-old", "KEY_ALICE",
                                json={"sentence_id": "p1_s0", "text": self.text_v1})
        self.assertEqual(updated["paragraphs"][1]["sentences"][0]["current_text"], self.text_v1)
        history = self.api.get(f"/api/word-docs/session/{self.v1}/history", "KEY_ALICE")["history"]
        self.assertEqual(history[-1]["method"], "adopt_old")
        self.assertEqual(history[-1]["before"], self.text_v2)
        self.api.post(f"/api/word-docs/session/{self.v1}/sentence/adopt-old", "KEY_ALICE",
                      json={"sentence_id": "p1_s0", "text": "  "}, expect=400)

    def test_03_history_spans_versions_of_the_same_document(self):
        fork = self.api.post(f"/api/word-docs/session/{self.v1}/fork", "KEY_ALICE", json={"scope": "full"})
        child = fork["session_id"]
        self._apply(child, "子版本里的全新写法。")
        history = self.api.get(f"/api/word-docs/session/{self.v1}/history", "KEY_ALICE",
                              sentence_id="p1_s0")["history"]
        self.assertTrue(any(h.get("session_id") == child for h in history))
        self.assertEqual(history[-1]["after"], "子版本里的全新写法。")
        own = self.api.get(f"/api/word-docs/session/{self.v1}/history", "KEY_ALICE",
                           sentence_id="p1_s0", scope="version")["history"]
        self.assertTrue(all(h.get("session_id") != child for h in own))
        # 不知道是哪一句时，无法判断其他版本里的“同一句话”，因此不按位置混合其他版本的历史。
        without_sentence = self.api.get(f"/api/word-docs/session/{self.v1}/history", "KEY_ALICE")["history"]
        self.assertTrue(all(h.get("session_id") != child for h in without_sentence))

    def test_04_compare_versions_reports_added_removed_modified(self):
        original = build_docx("甲句保持不变。", "乙句将被修改。", "丙句将被删除。", "丁句保持不变。")
        revised = build_docx("甲句保持不变。", "乙句已经修改。", "插入的全新内容。", "丁句保持不变。")
        old_id = self.api.upload("KEY_ALICE", "对比旧.docx", original)["session_id"]
        new_id = self.api.upload("KEY_ALICE", "对比新.docx", revised)["session_id"]
        self.api.post(f"/api/word-docs/session/{old_id}/link", "KEY_ALICE")
        self.api.post(f"/api/word-docs/session/{new_id}/link", "KEY_ALICE")
        result = self.api.get(f"/api/word-docs/session/{new_id}/compare", "KEY_ALICE", other=old_id)
        counts = result["counts"]
        self.assertEqual(counts["modified"], 1)
        self.assertEqual(counts["added"], 1)
        self.assertEqual(counts["removed"], 1)
        self.assertEqual([r["type"] for r in result["rows"]], ["same", "same", "modified", "removed", "added", "same"])
        self.api.get(f"/api/word-docs/session/{new_id}/compare", "KEY_ALICE", expect=400)
        self.api.get(f"/api/word-docs/session/{new_id}/compare", "KEY_ALICE", other=new_id, expect=400)
        self.api.get(f"/api/word-docs/session/{new_id}/compare", "KEY_BOB", other=self.v1, expect=404)

    def test_05_deleting_a_version_updates_the_document(self):
        upload = self.api.upload("KEY_ALICE", "待删除.docx", build_docx("这份文档马上会被删除。"))
        session_id = upload["session_id"]
        document = self.api.post(f"/api/word-docs/session/{session_id}/link", "KEY_ALICE")["document"]
        document_id = document["document_id"]
        response = self.api.client.delete(f"/api/word-opt/session/{session_id}", params={"card_key": "KEY_ALICE"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([d["document_id"] for d in self.api.get("/api/word-docs/documents", "KEY_ALICE")
                          if d["document_id"] == document_id], [])

    def test_06_locked_and_stale_requests_are_rejected(self):
        fork = self.api.post(f"/api/word-docs/session/{self.v1}/fork", "KEY_ALICE", json={"scope": "full"})
        session_id = fork["session_id"]
        revision = fork["revision"]
        self.api.post(f"/api/word-docs/session/{session_id}/lock", "KEY_ALICE", json={"locked": True})
        self.api.post(f"/api/word-opt/session/{session_id}/apply-all", "KEY_ALICE", json={}, expect=423)
        self.api.post(f"/api/word-opt/session/{session_id}/apply-all", "KEY_ALICE",
                      json={"locked": False}, expect=423)
        self.api.post(f"/api/word-docs/session/{session_id}/lock", "KEY_ALICE", json={"locked": False})
        self._apply(session_id, "先到的一版。")
        self.api.post(f"/api/word-opt/session/{session_id}/apply-all", "KEY_ALICE",
                      json={"expect_revision": revision}, expect=409)
        self.api.post(f"/api/word-opt/session/{session_id}/restore", "KEY_ALICE",
                      json={"sentence_id": "p1_s0", "expect_revision": revision}, expect=409)


class RegenerationTests(unittest.IsolatedAsyncioTestCase):
    """复制新草稿后的后台重新生成：以最新文字为对象，不漏掉已采纳的句子，参考有界历史。"""

    def setUp(self):
        Base.metadata.create_all(engine)

    def make_session(self, user_id=1):
        path = os.path.join(os.environ["DATA_DIR"], "regen.docx")
        document = docx.Document()
        document.add_paragraph("标题")
        document.add_paragraph("综上所述，这一方法具有重要的意义，为后续研究奠定了坚实基础。")
        document.save(path)
        return word.parse_docx_to_session(path, "regen.docx", user_id=user_id)

    async def run_generation(self, session_id, responses):
        """用替身模型运行后台任务，返回每次调用收到的消息。"""
        seen = []

        class FakeAI:
            def __init__(self, *args, **kwargs):
                pass

            async def complete(self, messages, temperature=0.7, **kwargs):
                seen.append(messages)
                return json.dumps(responses[len(seen) - 1])

        with patch.object(word, "AIService", FakeAI):
            await word.process_word_session_full(session_id)
        return seen

    async def test_regeneration_targets_the_latest_text_and_keeps_adopted_sentences(self):
        session = self.make_session()
        session_id = session["session_id"]
        word.apply_sentence_suggestion(session_id, "p1_s0", selected_text="改写后的句子。", suggestion_id=2)
        version.update_meta(session_id, note="这一句不要再动术语")
        draft = version.fork_session(session_id, 1, scope="full")
        self.assertEqual(draft["total_to_process"], 1)
        suggestion = {"suggestions": [{"text": "重新生成的句子。", "type": "深度重构"}]}
        messages = await self.run_generation(draft["session_id"], [suggestion])
        self.assertEqual(len(messages), 1, "曾采纳的句子也必须重新生成")
        user_prompt = messages[0][1]["content"]
        self.assertIn("改写后的句子。", user_prompt)
        self.assertNotIn(BODY, user_prompt.split("【修改参考】")[0])
        # 请求带有有界的修改参考与用户备注，并说明该句已被修改过。
        self.assertIn("【修改参考】", user_prompt)
        self.assertIn("采纳建议", user_prompt)
        self.assertIn("这一句不要再动术语", user_prompt)
        self.assertIn("不是最初的原文", messages[0][0]["content"])
        result = word.get_session(draft["session_id"])
        sentence = result["paragraphs"][1]["sentences"][0]
        self.assertEqual([s["text"] for s in sentence["suggestions"]], ["重新生成的句子。"])
        self.assertFalse(sentence.get("regenerate"))
        self.assertEqual(sentence["current_text"], "改写后的句子。", "重新生成建议不会改动当前文字")
        self.assertEqual(result["status"], "completed")
        self.assertEqual(word.get_session(session_id)["paragraphs"][1]["sentences"][0]["suggestions"], [],
                         "父版本的建议不会被改动")
        # 父版本的导出不受影响；新草稿导出时基于同一份原件并带上当前修改。
        exported = docx.Document(word.export_modified_docx(draft["session_id"]))
        self.assertEqual(exported.paragraphs[1].text, "改写后的句子。")

    async def test_failed_regeneration_stays_pending_and_parent_history_is_not_copied(self):
        session = self.make_session()
        session_id = session["session_id"]
        word.apply_sentence_suggestion(session_id, "p1_s0", selected_text="第一次修改。")
        draft = version.fork_session(session_id, 1, scope="full")
        messages = await self.run_generation(draft["session_id"], [{"suggestions": []}])
        self.assertEqual(len(messages), 1)
        result = word.get_session(draft["session_id"])
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["paragraphs"][1]["sentences"][0].get("regenerate"))
        self.assertEqual(result["paragraphs"][1]["sentences"][0]["current_text"], "第一次修改。")
        # 失败的句子不会被标记为完成，后续重试仍会处理它。
        self.assertEqual(word._pending_count(result), 1)

    def test_bounded_context_limits_entries_and_length(self):
        history = [{"method": "manual", "before": "旧" * 400, "after": "新" * 400}
                   for _ in range(10)]
        context = word.bounded_sentence_context(history, note="备注" * 100)
        lines = [line for line in context.split("\n") if line.startswith("〔")]
        self.assertEqual(len(lines), word.HISTORY_MAX_ENTRIES + 1)
        self.assertTrue(all(len(line) <= word.HISTORY_MAX_CHARS * 2 + 20 for line in lines))
        # 备注排在最后并截断到 NOTE_MAX_CHARS 字；每条历史的两端各截断到 HISTORY_MAX_CHARS 字。
        self.assertTrue(lines[-1].startswith("〔用户备注〕"))
        self.assertEqual(len(lines[-1]), len("〔用户备注〕") + word.NOTE_MAX_CHARS)
        self.assertEqual(len(lines) - 1, word.HISTORY_MAX_ENTRIES)
        for line in lines[:-1]:
            label, _, body = line.partition("〕")
            before, _, after = body.partition(" → ")
            self.assertEqual((len(before), len(after)), (word.HISTORY_MAX_CHARS, word.HISTORY_MAX_CHARS))
        # 只保留最近几条，且最新的排在最前。
        self.assertEqual(word.bounded_sentence_context(
            [{"method": "manual", "before": str(i), "after": str(i)} for i in range(10)]).split("\n")[0],
            "〔手动修改〕9 → 9")
        self.assertEqual(word.bounded_sentence_context([]), "")
        self.assertEqual(word.bounded_sentence_context(None, note=None), "")
        # 总长度有界：最多 6 条历史加 1 条备注，每行不超过 600 个字符。
        self.assertLessEqual(len(context), (word.HISTORY_MAX_ENTRIES + 1) * 600)



class OwnershipIsolationTests(unittest.TestCase):
    """登记一致性：会话不能同时属于两个文档；管理员的代操作不会造成跨用户串联。

    每个用例都使用自己上传的文件，因此不依赖其他测试类留下的数据或执行顺序。
    """

    def setUp(self):
        Base.metadata.create_all(engine)
        db = SessionLocal()
        for key, admin in (("KEY_BOB", False), ("KEY_ROOT", True)):
            if not db.query(User).filter(User.card_key == key).first():
                db.add(User(card_key=key, access_link=key.lower() + "-iso",
                            email=key.lower() + "-iso@example.test", is_admin=admin))
                try:
                    db.commit()
                except Exception:
                    db.rollback()
        db.close()
        self.api = Api()

    def upload(self, key, name, body=BODY):
        return self.api.upload(key, name, build_docx(body))["session_id"]

    def register(self, key, session_id, **body):
        return self.api.post(f"/api/word-docs/session/{session_id}/link", key, json=body)["document"]

    def sessions_of(self, key):
        return {v["session_id"]: d["document_id"] for d in self.api.get("/api/word-docs/documents", key)
                for v in d["versions"]}

    def test_01_a_registered_session_cannot_join_a_second_document(self):
        first = self.register("KEY_BOB", self.upload("KEY_BOB", "第一份.docx"))
        second = self.register("KEY_BOB", self.upload("KEY_BOB", "第二份.docx", "另一篇完全不同的文章。"))
        version = first["versions"][0]["session_id"]
        # 该版本已经属于第一个文档：再关联到第二个文档会被拒绝。
        self.api.post(f"/api/word-docs/session/{version}/link", "KEY_BOB",
                      json={"document_id": second["document_id"]}, expect=400)
        # 重复确认同一个文档是幂等的。
        again = self.api.post(f"/api/word-docs/session/{version}/link", "KEY_BOB",
                              json={"document_id": first["document_id"]})
        self.assertEqual(len(again["document"]["versions"]), 1)
        owned = self.sessions_of("KEY_BOB")
        self.assertEqual(owned[version], first["document_id"])
        self.assertEqual(len(self.sessions_of("KEY_BOB")), 2, "每个会话只登记一次")

    def test_02_admin_cannot_link_someone_elses_session_into_their_own_document(self):
        bob_session = self.upload("KEY_BOB", "小张的论文.docx")
        bob_document = self.register("KEY_BOB", bob_session)
        admin_session = self.upload("KEY_ROOT", "管理员自己的.docx")
        admin_document = self.register("KEY_ROOT", admin_session)
        admin_owner = self.api.get(f"/api/word-opt/session/{admin_session}", "KEY_ROOT")["user_id"]
        bob_owner = self.api.get(f"/api/word-opt/session/{bob_session}", "KEY_ROOT")["user_id"]
        self.assertNotEqual(admin_owner, bob_owner)

        # 管理员不能把别人的版本关联或移动到自己的文档。
        response = self.api.client.post(f"/api/word-docs/session/{bob_session}/link",
                                        params={"card_key": "KEY_ROOT"},
                                        json={"document_id": admin_document["document_id"]})
        self.assertIn(response.status_code, (400, 404), response.text)
        self.api.post(f"/api/word-docs/session/{bob_session}/move", "KEY_ROOT",
                      json={"document_id": admin_document["document_id"]}, expect=404)
        self.assertEqual(self.sessions_of("KEY_BOB")[bob_session], bob_document["document_id"])
        self.assertEqual(self.sessions_of("KEY_ROOT"), {admin_session: admin_document["document_id"]})

        # 管理员可以代为操作：复制出的新版本登记在会话所有者名下，而不是管理员名下。
        fork = self.api.post(f"/api/word-docs/session/{bob_session}/fork", "KEY_ROOT", json={"scope": "full"})
        self.assertEqual(fork["user_id"], bob_owner)
        self.assertIn(fork["session_id"], self.sessions_of("KEY_BOB"))
        self.assertEqual(self.sessions_of("KEY_ROOT"), {admin_session: admin_document["document_id"]})

    def test_03_malformed_identifiers_are_rejected(self):
        for bad in ("../../../../tmp/worddocs-escape", "..%2f..%2fx", "not-an-id", "", ".."):
            self.api.client.patch(f"/api/word-docs/documents/{bad}", params={"card_key": "KEY_BOB"},
                                 json={"name": "改名"})
            self.api.post("/api/word-docs/session/00000000-0000-0000-0000-000000000000/link", "KEY_BOB",
                          json={"document_id": bad}, expect=404)
        for bad_session in ("..%2F..%2Fetc%2Fpasswd", "..", "not-a-session"):
            self.api.get(f"/api/word-docs/session/{bad_session}/history", "KEY_BOB", expect=404)
            self.api.get(f"/api/word-opt/session/{bad_session}", "KEY_BOB", expect=404)
        self.assertFalse(os.path.exists("/tmp/worddocs-escape.json"))

    def test_04_deleting_a_version_keeps_the_registry_consistent(self):
        session_id = self.upload("KEY_BOB", "待删除的文档.docx", "这份文档马上会被删除。")
        document_id = self.register("KEY_BOB", session_id)["document_id"]
        # 其他人不能删除；所有者本人删除后，文档登记里不再有这个版本。
        self.api.client.delete(f"/api/word-opt/session/{session_id}", params={"card_key": "KEY_BOB2"})
        self.assertIn(session_id, self.sessions_of("KEY_BOB"))
        response = self.api.client.delete(f"/api/word-opt/session/{session_id}",
                                          params={"card_key": "KEY_ROOT"})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(session_id, self.sessions_of("KEY_BOB"))
        self.assertEqual([d["document_id"] for d in self.api.get("/api/word-docs/documents", "KEY_BOB")
                          if d["document_id"] == document_id], [])
        self.assertFalse(word.delete_session("../escape", user_id=1))


class PrecheckLifecycleTests(unittest.TestCase):
    """上传预检的生命周期：待确认状态、重启不影响、取消时清理临时会话。"""

    def setUp(self):
        Base.metadata.create_all(engine)
        self.api = Api()
        self.tmp = self.api.upload("KEY_ALICE", "预检中的文档.docx", build_docx(BODY))["session_id"]

    def listing_status(self, key="KEY_ALICE"):
        return {s["session_id"]: s for s in word.list_sessions(
            user_id=self._user_id(key), is_admin=False, owner_key=self._owner_key(key))}

    def _account(self, key):
        db = SessionLocal()
        try:
            return db.query(User).filter(User.card_key == key).first()
        finally:
            db.close()

    def _owner_key(self, key):
        from app.services.word_identity import owner_key_of
        return owner_key_of(self._account(key))

    def _user_id(self, key):
        db = SessionLocal()
        try:
            return db.query(User).filter(User.card_key == key).first().id
        finally:
            db.close()

    def test_01_precheck_is_awaiting_confirmation_not_processing(self):
        session = self.api.get(f"/api/word-opt/session/{self.tmp}", "KEY_ALICE")
        self.assertEqual(session["status"], "pending_confirm")
        self.assertFalse(session.get("generation_started"))
        listed = self.listing_status()[self.tmp]
        self.assertEqual(listed["status"], "pending_confirm")
        self.assertEqual(listed["progress"], 100.0)
        self.assertNotIn(self.tmp, [v["session_id"] for d in
                                   self.api.get("/api/word-docs/documents", "KEY_ALICE") for v in d["versions"]])

    def test_02_restart_does_not_turn_an_unconfirmed_upload_into_a_failure(self):
        word.recover_interrupted_sessions()
        session = self.api.get(f"/api/word-opt/session/{self.tmp}", "KEY_ALICE")
        self.assertEqual(session["status"], "pending_confirm")
        self.assertIsNone(session["error_message"])
        # A session whose generation really was interrupted is still marked as failed.
        running = self.api.upload("KEY_ALICE", "正在处理的文档.docx", build_docx(BODY))["session_id"]
        self.api.post(f"/api/word-docs/session/{running}/link", "KEY_ALICE")
        word.recover_interrupted_sessions()
        self.assertEqual(self.api.get(f"/api/word-opt/session/{running}", "KEY_ALICE")["status"], "failed")

    def test_03_cancelling_removes_the_temporary_upload(self):
        discarded = self.api.post("/api/word-docs/precheck/discard", "KEY_ALICE", json={"session_id": self.tmp})
        self.assertEqual(discarded["discarded"], self.tmp)
        self.api.get(f"/api/word-opt/session/{self.tmp}", "KEY_ALICE", expect=404)
        self.assertNotIn(self.tmp, self.listing_status())

    def test_04_other_users_cannot_discard_and_confirmed_versions_are_protected(self):
        self.api.post("/api/word-docs/precheck/discard", "KEY_BOB", json={"session_id": self.tmp}, expect=404)
        self.api.post("/api/word-docs/precheck/discard", None, json={"session_id": self.tmp}, expect=401)
        # Once the user confirms, the version is no longer a temporary upload.
        self.api.post(f"/api/word-docs/session/{self.tmp}/link", "KEY_ALICE")
        self.api.post("/api/word-docs/precheck/discard", "KEY_ALICE", json={"session_id": self.tmp}, expect=409)
        self.api.get(f"/api/word-opt/session/{self.tmp}", "KEY_ALICE")
        self.api.post("/api/word-docs/precheck/discard", "KEY_ALICE",
                      json={"session_id": "00000000-0000-0000-0000-000000000000"}, expect=404)


class SentenceAlignmentTests(unittest.TestCase):
    """逐句对齐的边界情况（这些取值来自真实文档对比中的实测）。"""

    def check(self, old, new, expected):
        from app.services.word_compare_service import align_sentences
        rows = align_sentences(old, new)
        kinds = [row["type"] for row in rows]
        self.assertEqual(kinds, expected)
        # 每个句子恰好出现一次：不丢句，也不重复。
        self.assertEqual(sorted(r["old_index"] for r in rows if r["old_index"] is not None), list(range(len(old))))
        self.assertEqual(sorted(r["new_index"] for r in rows if r["new_index"] is not None), list(range(len(new))))

    def test_heavily_rewritten_sentence_is_a_modification(self):
        self.check(
            ["由此可见，该方法价值突出，值得深入研究。"],
            ["综上所述，这一方法具有重要的意义，为后续研究奠定了坚实基础。"],
            ["modified"])

    def test_unrelated_sentences_are_not_paired_as_a_modification(self):
        self.check(
            ["甲句保持不变。", "乙句将被删除。", "丁句保持不变。"],
            ["甲句保持不变。", "插入的全新内容。", "丁句保持不变。"],
            ["same", "removed", "added", "same"])

    def test_short_sentence_with_one_changed_character_is_a_modification(self):
        self.check(["乙句将被修改。"], ["乙句已经修改。"], ["modified"])

    def test_very_short_sentences_are_not_paired_by_coincidence(self):
        self.check(["甲。", "乙。", "丙。"], ["甲。", "新增。", "丙。"], ["same", "removed", "added", "same"])

    def test_single_character_change_in_a_long_sentence(self):
        self.check(
            ["随着人工智能技术的快速发展，深度学习取得了显著突破。"],
            ["随着人工智能技术的快速发展，深度学习取得了重大突破。"],
            ["modified"])

    def test_wholesale_replacement(self):
        self.check(
            ["第一句内容。", "第二句内容。"],
            ["完全不同的甲文字。", "完全不同的乙文字。", "完全不同的丙文字。"],
            ["removed", "removed", "added", "added", "added"])


class ExternalImportTests(unittest.TestCase):
    """外部导入：与最近版本逐句对齐、保留导入历史，且不按位置混淆旧句历史。"""

    S1 = "综上所述，这一方法具有重要的意义，为后续研究奠定了坚实基础。"
    S2 = "随着人工智能技术的快速发展，深度学习在图像识别领域取得了显著突破。"
    S3 = "本文提出一种融合注意力机制的轻量级识别模型，用于提升小样本场景的准确率。"
    EDITED_S1 = "由此可见，这一做法价值突出，后续可以围绕它继续深入展开研究。"
    INSERTED = "绪论部分首先介绍研究背景，并说明本文所要解决的主要问题与整体结构安排。"
    NEW_TAIL = "最后总结全文工作，并指出目前方法存在的局限以及后续可以继续改进的方向。"

    def setUp(self):
        Base.metadata.create_all(engine)
        self.api = Api()
        self.base = self.api.post("/api/word-docs/session/%s/link" % self.api.upload(
            "KEY_ALICE", "原稿.docx", build_docx(self.S1, self.S2, self.S3))["session_id"], "KEY_ALICE")["document"]
        self.base_id = self.base["versions"][0]["session_id"]
        self.api.post(f"/api/word-opt/session/{self.base_id}/apply", "KEY_ALICE",
                      json={"sentence_id": "p1_s0", "selected_text": self.EDITED_S1, "suggestion_id": 1})

    def import_file(self, name, paragraphs):
        upload = self.api.upload("KEY_ALICE", name, build_docx(*paragraphs))
        session_id = upload["session_id"]
        # 导入使用与上传相同的临时会话：这里直接把它登记为导入版本。
        return session_id

    def test_01_import_aligns_with_the_latest_version_and_records_history(self):
        imported_id = self.import_file("外部修改稿.docx", [self.INSERTED, self.S1, self.S2, self.NEW_TAIL])
        result = self.api.client.post(f"/api/word-docs/import", params={"card_key": "KEY_ALICE"},
                                      json={"source_session_id": self.base_id, "upload_session_id": imported_id})
        self.assertEqual(result.status_code, 200, result.text)
        imported = result.json()["session"]
        records = self.api.get(f"/api/word-docs/session/{imported['session_id']}/imports", "KEY_ALICE")["imports"]
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["filename"], "外部修改稿.docx")
        self.assertEqual(records[0]["base_session_id"], self.base_id)
        self.assertEqual(records[0]["counts"]["added"], 2, "开头插入的一段与结尾新增的一段")
        self.assertEqual(records[0]["counts"]["removed"], 1, "被替换掉的结尾一句")
        # 外部文档里的 S1 是最初的原文：它与最近版本这一句的原文相同，因此算作「相同」，
        # 即使最近版本里这句话已经被改写过。
        self.assertEqual(records[0]["counts"]["same"], 3, "外部文档保留的三句话")

        # 外部文档保留的是原来的写法：以外部文档为准，系统里的修改不再覆盖它。
        paragraph_texts = ["".join(s["current_text"] for s in p["sentences"]) for p in imported["paragraphs"]]
        # 第 1 段是外部插入的新段落，第 2 段是外部文档中原样保留的那句话。
        self.assertEqual(paragraph_texts[1], self.INSERTED)
        self.assertEqual(paragraph_texts[2], self.S1)

        # 新版本的原件就是导入的文件：导出基于它，并带上已确认的修改。
        response = self.api.client.get(f"/api/word-opt/session/{imported['session_id']}/export",
                                      params={"card_key": "KEY_ALICE"})
        exported = docx.Document(io.BytesIO(response.content))
        self.assertEqual([p.text for p in exported.paragraphs][1:],
                         [self.INSERTED, self.S1, self.S2, self.NEW_TAIL])

        # 原版本保持不变。
        original = self.api.get(f"/api/word-opt/session/{self.base_id}", "KEY_ALICE")
        self.assertNotIn("imported_from", original)
        self.assertEqual(len(original["paragraphs"]), 4)
        document = next(d for d in self.api.get("/api/word-docs/documents", "KEY_ALICE")
                        if d["document_id"] == self.base["document_id"])
        self.assertEqual(len(document["versions"]), 2)
        self.assertEqual(document["versions"][-1]["kind"], "import")

    def test_02_old_sentence_history_is_not_mixed_by_position_after_an_insert(self):
        """外部文档在前面插入段落后，位置编号整体后移；历史必须跟着同一句话走。"""
        imported_id = self.import_file("前面插入了一段.docx", [self.INSERTED, self.S1, self.S2, self.S3])
        imported = self.api.client.post(f"/api/word-docs/import", params={"card_key": "KEY_ALICE"},
                                        json={"source_session_id": self.base_id, "upload_session_id": imported_id}).json()["session"]
        imported_id = imported["session_id"]
        # 原稿中 p1_s0 是第一句话；导入后它的位置编号变成了 p2_s0，而 p1_s0 现在是插入的新段落。
        imported_sentences = [s for p in imported["paragraphs"] for s in p["sentences"]]
        self.assertEqual(imported["paragraphs"][1]["sentences"][0]["current_text"], self.INSERTED)
        # 外部文档保留原来的写法：新版本中这句话以外部文档为准。
        self.assertEqual(imported["paragraphs"][2]["sentences"][0]["current_text"], self.S1)

        carried = self.api.get(f"/api/word-docs/session/{imported_id}/history", "KEY_ALICE",
                               sentence_id="p2_s0")["history"]
        self.assertTrue(any(h.get("session_id") == self.base_id and h["after"] == self.EDITED_S1 for h in carried),
                        "同一句话在旧版本里的修改应沿对齐关系出现")

        same_position = self.api.get(f"/api/word-docs/session/{imported_id}/history", "KEY_ALICE",
                                    sentence_id="p1_s0")["history"]
        self.assertTrue(all(h.get("session_id") != self.base_id for h in same_position),
                       "位置编号相同但内容不同的句子，不能带上别的句子的历史")
        self.assertEqual([h["after"] for h in same_position], [])
        self.assertTrue(all(s["id"] != "p1_s0" or s["current_text"] == self.INSERTED for s in imported_sentences))

    def test_03_import_requires_an_owned_version_and_a_docx(self):
        upload = self.api.upload("KEY_BOB", "别人的临时上传.docx", build_docx(self.S1))
        self.api.client.post("/api/word-docs/import", params={"card_key": "KEY_BOB"},
                             json={"source_session_id": self.base_id, "upload_session_id": upload["session_id"]})
        response = self.api.client.post("/api/word-docs/import", params={"card_key": "KEY_BOB"},
                                        json={"source_session_id": self.base_id, "upload_session_id": upload["session_id"]})
        self.assertIn(response.status_code, (403, 404))
        response = self.api.client.post("/api/word-docs/import", params={"card_key": "KEY_ALICE"},
                                        json={"source_session_id": self.base_id, "upload_session_id": "00000000-0000-0000-0000-000000000000"})
        self.assertEqual(response.status_code, 404)
        response = self.api.client.post("/api/word-docs/import", params={"card_key": "KEY_ALICE"},
                                        json={"source_session_id": self.base_id, "upload_session_id": "not-a-session"})
        self.assertEqual(response.status_code, 404)

    def test_04_imported_version_can_be_compared_and_exported_on_its_own(self):
        imported_id = self.import_file("再次导入.docx", [self.INSERTED, self.EDITED_S1, self.S2, self.NEW_TAIL])
        imported = self.api.client.post(f"/api/word-docs/import", params={"card_key": "KEY_ALICE"},
                                         json={"source_session_id": self.base_id, "upload_session_id": imported_id}).json()["session"]
        result = self.api.get(f"/api/word-docs/session/{imported['session_id']}/compare", "KEY_ALICE",
                              other=self.base_id)
        self.assertEqual(result["counts"]["added"], 2)
        self.assertEqual(result["counts"]["removed"], 1)
        response = self.api.client.get(f"/api/word-opt/session/{imported['session_id']}/export",
                                      params={"card_key": "KEY_ALICE"})
        exported = docx.Document(io.BytesIO(response.content))
        self.assertEqual(exported.paragraphs[0].text, "标题")
        self.assertIn(self.INSERTED, [p.text for p in exported.paragraphs])


if __name__ == "__main__":
    unittest.main()
