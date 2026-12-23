"""Word 划选功能回归。只处理当前选区，沿用会话归属和修订号。"""
import io
import json
import unittest
import uuid
from unittest.mock import AsyncMock, patch

import _test_env  # noqa: F401
import docx

from app.database import Base, engine
from app.services import word_opt_service as word
from app.services.word_edit_service import read_history
from test_word_regressions_round2 import Api, add_user


class FragmentTests(unittest.TestCase):
    def setUp(self):
        Base.metadata.create_all(engine)
        self.api = Api()
        self.key = str(uuid.uuid4())
        add_user(self.key, self.key + "@example.test")
        doc = docx.Document()
        doc.add_paragraph("标题")
        for _ in range(2):
            p = doc.add_paragraph()
            p.add_run("📚早班登记人数，晚班")
            p.add_run("登记").bold = True
            p.add_run("人数").italic = True
            p.add_run("。").underline = True
        buf = io.BytesIO()
        doc.save(buf)
        self.sid = self.api.upload(self.key, "观察.docx", buf.getvalue())
        self.api.post(f"/api/word-docs/session/{self.sid}/link", self.key)
        session = word.get_session(self.sid)
        self.base = f"/api/word-opt/session/{self.sid}/fragment/"
        self.s = session["paragraphs"][2]["sentences"][0]
        self.assertFalse(self.s["needs_mod"])
        self.req = dict(sentence_id=self.s["id"], text="登记人数", start=10,
                        expect_revision=session["revision"])
        self.edit = dict(self.req, replacement="核对入场记录")

    def test_suggest_read_only(self):
        before = word.get_session(self.sid)
        options = [dict(id=i, text=f"改写{i}") for i in range(1, 4)]
        with patch.object(word, "generate_3_suggestions", return_value={"suggestions": options}) as generate:
            data = self.api.post(self.base + "suggestions", self.key, self.req)
        self.assertEqual(generate.call_args.args[0], "登记人数")
        self.assertEqual(generate.call_args.args[1], self.s["current_text"])
        self.assertTrue(generate.call_args.kwargs["fragment"])
        self.assertEqual(data["suggestions"], options)
        self.assertEqual(word.get_session(self.sid), before)
        self.assertEqual(read_history(self.sid), [])

    def test_model_prompt_and_incomplete_response(self):
        options = [{"text": t} for t in ("核对人数", "清点人数", "统计人数")]
        with patch.object(word, "AIService") as service:
            complete = service.return_value.complete = AsyncMock()
            complete.return_value = json.dumps({"suggestions": options})
            data = self.api.post(self.base + "suggestions", self.key, self.req)
            self.assertEqual([s["id"] for s in data["suggestions"]], [1, 2, 3])
            messages = complete.call_args.kwargs["messages"]
            self.assertIn("仅写替换片段", messages[0]["content"])
            self.assertIn("【待修改语句】：\n登记人数\n", messages[1]["content"])
            complete.return_value = json.dumps({"suggestions": options[:1]})
            self.api.post(self.base + "suggestions", self.key, self.req, expect=400)
        self.assertEqual(word.get_session(self.sid)["revision"], self.req["expect_revision"])

    def test_partial_apply_export_history_and_stale(self):
        after = self.api.post(self.base + "apply", self.key, dict(self.edit, suggestion_id=2))
        expected = "📚早班登记人数，晚班核对入场记录。"
        self.assertEqual(after["modified_count"], 1)
        self.assertEqual(after["need_mod_count"], 1)
        self.assertTrue(after["paragraphs"][2]["sentences"][0]["manual_target"])
        self.api.post(self.base + "apply", self.key, self.edit, expect=409)
        output = docx.Document(word.export_modified_docx(self.sid))
        self.assertEqual(output.paragraphs[1].text, self.s["current_text"])
        self.assertEqual(output.paragraphs[2].text, expected)
        self.assertTrue(output.paragraphs[2].runs[-1].underline)
        hist = read_history(self.sid, self.s["id"])
        self.assertEqual(len(hist), 1)
        self.assertEqual((hist[0]["before"], hist[0]["after"], hist[0]["method"]),
                         (self.s["current_text"], expected, "adopt"))
        self.api.post(self.base + "apply", self.key, dict(self.edit, text="早班", start=1,
                      replacement="日班", expect_revision=after["revision"]))
        self.assertEqual(docx.Document(word.export_modified_docx(self.sid)).paragraphs[2].text,
                         expected.replace("早班", "日班"))
        self.assertTrue(docx.Document(word.export_modified_docx(self.sid)).paragraphs[2].runs[-1].underline)
        self.assertEqual(read_history(self.sid)[-1]["method"], "manual")

    def test_restore_manual_target_reverts_navigation_and_counts(self):
        after = self.api.post(self.base + "apply", self.key, self.edit)
        restored = self.api.post(f"/api/word-opt/session/{self.sid}/restore", self.key, {
            "sentence_id": self.s["id"], "expect_revision": after["revision"]})
        target = restored["paragraphs"][2]["sentences"][0]
        self.assertEqual(target["current_text"], self.s["original_text"])
        self.assertFalse(target["needs_mod"])
        self.assertNotIn("manual_target", target)
        self.assertNotIn("fragment_edits", target)
        self.assertEqual((restored["need_mod_count"], restored["modified_count"]), (0, 0))
        self.assertEqual(list(word._sentence_targets(restored)), [])
        self.assertEqual(read_history(self.sid)[-1]["method"], "restore")

    def test_restore_skipped_manual_target_preserves_fork_scope(self):
        self.api.post(self.base + "apply", self.key, self.edit)
        draft = self.api.post(f"/api/word-docs/session/{self.sid}/fork", self.key,
                              {"scope": "selection", "sentence_ids": ["p1_s0"]})
        restored = word.restore_sentence_original(draft["session_id"], self.s["id"])
        self.assertEqual((restored["need_mod_count"], restored["skipped_count"]), (1, 0))
        self.assertTrue(restored["paragraphs"][1]["sentences"][0]["needs_mod"])
        self.assertFalse(restored["paragraphs"][2]["sentences"][0]["needs_mod"])

    def test_lock_ownership_and_mismatch(self):
        other = str(uuid.uuid4())
        add_user(other, other + "@example.test")
        for op in ("suggestions", "apply"):
            self.api.post(self.base + op, self.key, dict(self.edit, start=11), expect=409)
            self.api.post(self.base + op, other, self.edit, expect=404)
        self.api.post(f"/api/word-docs/session/{self.sid}/lock", self.key, {"locked": True})
        for op in ("suggestions", "apply"):
            self.api.post(self.base + op, self.key, self.edit, expect=423)
        self.assertEqual(read_history(self.sid), [])

    def test_change_during_generation(self):
        async def change(*args, **kwargs):
            word.apply_sentence_suggestion(self.sid, self.s["id"], selected_text="别人刚保存的文字。")
            return {"suggestions": [{"text": "旧建议"}] * 3}

        with patch.object(word, "generate_3_suggestions", side_effect=change):
            self.api.post(self.base + "suggestions", self.key, self.req, expect=409)
        current = word.get_session(self.sid)["paragraphs"][2]["sentences"][0]
        self.assertEqual(current["current_text"], "别人刚保存的文字。")
