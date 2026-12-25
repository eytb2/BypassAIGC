"""Word 直接改稿模式。使用合成文档，不访问模型或第三方检测服务。"""
import asyncio
import io
import json
import random
import unittest
import uuid
from unittest.mock import AsyncMock, patch

import _test_env  # noqa: F401
import docx
from docx.oxml import OxmlElement
from docx.enum.text import WD_BREAK

from app.database import Base, engine
from app.services import ai_service, word_opt_service as word, word_revision_service as revision
from app.services.word_edit_service import read_history
from test_word_regressions_round2 import Api, DOCX_MIME, add_user, build_docx


def lines(snapshot):
    return ["".join(s["current_text"] for s in p["sentences"]) for p in snapshot["paragraphs"]]


def buffer(document):
    stream = io.BytesIO()
    document.save(stream)
    return stream.getvalue()


class DirectRevision(unittest.TestCase):
    def setUp(self):
        Base.metadata.create_all(engine)
        self.api = Api()
        self.key = str(uuid.uuid4())
        self.user_id, _ = add_user(self.key, self.key + "@example.test")
        self.ai = self.enterContext(patch.object(ai_service.AIService, "complete", new_callable=AsyncMock))
        self.legacy = self.enterContext(patch.object(word, "generate_3_suggestions", new_callable=AsyncMock))

    def tearDown(self):
        self.legacy.assert_not_called()

    def upload(self, *texts, content=None, mode=revision.MODE, expect=200, **options):
        response = self.api.client.post("/api/word-opt/upload",
            data={"card_key_f": self.key, "precheck": "1", "processing_mode": mode, **options},
            files={"file": ("试验.docx", content or build_docx(*texts), DOCX_MIME)})
        self.assertEqual(response.status_code, expect, response.text)
        if expect != 200:
            return response.json()
        self.sid = response.json()["session_id"]
        self.path = f"/api/word-opt/session/{self.sid}"
        self.version = f"/api/word-docs/session/{self.sid}"
        return response.json()

    def confirm(self):
        self.api.post(self.version + "/link", self.key)
        return self.api.get(self.path, self.key)

    def test_auto_publish_only_on_confirmation(self):
        original = "以《折纸》为载体，观察学生作品。历经四轮讨论，记录数据；正确率由30%升至60%。"
        prepared = self.upload(original)
        self.assertEqual(lines(prepared), ["标题", original])
        self.assertEqual(prepared["status"], "pending_confirm")
        self.assertFalse(any(s["needs_mod"] for p in prepared["paragraphs"] for s in p["sentences"]))
        asyncio.run(word.process_word_session_full(self.sid))
        self.assertEqual(word.get_session(self.sid)["revision"], 0)
        self.assertFalse(read_history(self.sid))
        result = self.confirm()
        self.assertEqual(lines(result)[1], "以《折纸》为基础，观察学生作品。经过四轮讨论，记录数据；正确率由30%提高到60%。")
        self.assertEqual(result["status"], "completed")
        self.assertEqual((result["revision"], result["modified_count"], result["need_mod_count"]), (1, 3, 3))
        self.assertEqual(result["rewrite_summary"]["edits"], 3)
        self.assertTrue(all(not s["suggestions"] and s["selected_suggestion_id"] is None
                            for p in result["paragraphs"] for s in p["sentences"]))
        self.assertEqual([x["method"] for x in read_history(self.sid)], [revision.MODE]*3)
        self.assertFalse(self.api.post(self.version + "/link", self.key)["generation_started"])
        asyncio.run(word.process_word_session_full(self.sid))
        self.assertEqual(word.get_session(self.sid), result)
        self.ai.assert_not_called()

    def test_old_modes_keep_scanner_and_longest_sentence(self):
        source = "沿着河岸向东走。三名队员在第二个观测点记录当天的水位和水温。"
        for mode in ("paper_polish", "paper_enhance", "paper_polish_enhance", "emotion_polish"):
            data = self.upload(source, mode=mode)
            self.assertEqual(data["processing_mode"], mode)
            self.assertEqual(data["need_mod_count"], 1)
            self.assertNotIn("rewrite_summary", data)
        self.upload(source)
        result = self.confirm()
        self.assertEqual(result["modified_count"], 0)
        self.assertEqual(result["need_mod_count"], 0)
        self.assertEqual(result["revision"], 0)
        self.assertEqual(lines(result)[1], source)
        self.ai.assert_not_called()

    def test_original_runs_and_positioned_replay_survive_undo(self):
        document = docx.Document()
        p = document.add_paragraph()
        p.add_run("📝摘录：").bold = True
        p.add_run("历").italic = True
        p.add_run("经四轮讨论，答对率从10%升至50%。")
        p.add_run("同组记录").underline = True
        p.add_run("，历经三次检查。")
        self.upload(content=buffer(document))
        result = self.confirm()
        self.assertEqual(result["rewrite_summary"]["edits"], 3)
        expected = "📝摘录：经过四轮讨论，答对率从10%提高到50%。同组记录，经过三次检查。"
        self.assertEqual(lines(result)[0], expected)
        for endpoint in ("/docx", "/export"):
            raw = self.api.client.get(self.path + endpoint, params={"card_key": self.key})
            self.assertEqual(raw.status_code, 200)
            p = docx.Document(io.BytesIO(raw.content)).paragraphs[0]
            self.assertEqual(p.text, expected)
            self.assertTrue(p.runs[0].bold and p.runs[1].italic and p.runs[3].underline)
        before = result["paragraphs"][0]["sentences"][0]
        request = dict(sentence_id=before["id"], expect_revision=0)
        self.api.post(self.path + "/restore", self.key, request, expect=409)
        undone = self.api.post(self.path + "/restore", self.key, dict(request, expect_revision=1))
        self.assertEqual(undone["modified_count"], 1)
        self.assertTrue(lines(undone)[0].startswith(before["original_text"]))
        self.api.post(self.version + "/sentence/adopt-old", self.key,
                      dict(request, expect_revision=2, text=before["current_text"]))
        again = docx.Document(word.export_modified_docx(self.sid)).paragraphs[0]
        self.assertEqual(again.text, expected)
        self.assertEqual(again.runs[0].text, "📝摘录：")
        self.assertEqual([e["method"] for e in read_history(self.sid, before["id"])],
                         [revision.MODE, "restore", "adopt_old"])

    def test_protect_across_sentences_and_reference_area(self):
        text = "“历经三轮测试。调研显示：结果可靠。”历经四轮讨论。\t历经五轮讨论。\n重复率从36%降至11%。"
        self.upload(text, "图 3 历经三轮测试。", "参考文献", "甲. 历经三轮测试。", "附录", "历经三轮测试。",
                    protected_terms="历经四轮, 历经四轮，任意术语")
        result = self.confirm()
        self.assertEqual(result["protected_terms"], ["历经四轮", "任意术语"])
        self.assertEqual(lines(result)[1], text.replace("历经五", "经过五").replace("降至", "下降到"))
        self.assertEqual(lines(result)[2:5], ["图 3 历经三轮测试。", "参考文献", "甲. 历经三轮测试。"])
        self.assertEqual(lines(result)[6], "经过三轮测试。")
        self.assertEqual([p.text for p in docx.Document(word.export_modified_docx(self.sid)).paragraphs],
                         lines(result))
        self.assertEqual(result["rewrite_summary"]["excluded"], 3)

    def test_edition_conflict_is_flagged_not_rewritten(self):
        self.upload("研究材料选自三年级下册《观察》一课。", "《观察》属于三年级上册综合实践内容。")
        result = self.confirm()
        self.assertEqual(result["rewrite_summary"]["edition_conflicts"], ["三年级《观察》"])
        self.assertIn("下册", lines(result)[1])
        self.assertIn("上册", lines(result)[2])

    def test_unsafe_input_remains_unchanged(self):
        document = docx.Document()
        document.add_paragraph("“历经四次修改。")
        document.add_paragraph("历经五轮统计。" + "甲"*8000)
        p = document.add_paragraph("历经四次筛查。")
        p.add_run()._r.append(OxmlElement("w:fldChar"))
        document.add_paragraph("历经三次核对。")
        self.upload(content=buffer(document))
        result = self.confirm()
        self.assertEqual(result["rewrite_summary"]["unsafe"], 2)
        self.assertEqual(result["rewrite_summary"]["excluded"], 1)
        self.assertEqual(result["modified_count"], 1)
        self.assertEqual(lines(result)[:3], [p.text for p in document.paragraphs[:3]])
        self.assertEqual(lines(result)[3], "经过三次核对。")
        self.ai.assert_not_called()

    def test_no_numbered_choices_or_batch_and_no_cross_user_access(self):
        self.upload("历经五轮整理，整理出六类材料。")
        self.confirm()
        req = dict(sentence_id="p1_s0", expect_revision=1)
        self.api.post(self.path+"/generate-suggestion", self.key, req, expect=400)
        self.api.post(self.path+"/fragment/suggestions", self.key, dict(req, start=0, text="经过"), expect=400)
        self.api.post(self.path+"/apply-all", self.key, expect=400)
        self.api.post(self.path+"/apply", self.key, dict(req, selected_text="拒绝", suggestion_id=1), expect=400)
        key = str(uuid.uuid4())
        add_user(key, key+"@example.test")
        self.api.get(self.path, key, expect=404)
        self.api.get(self.version+"/history", key, expect=404)
        self.api.post(self.version+"/lock", self.key, dict(locked=True, expect_revision=1))
        self.api.post(self.path+"/restore", self.key, dict(req, expect_revision=2), expect=423)
        self.ai.assert_not_called()

    def test_unexplained_legacy_veto_keeps_draft_and_valid_comment(self):
        self.ai.return_value = json.dumps({"revert": [2], "notes": [
            {"sentence_id": "p1_s1", "note": "请确认统计口径。"},
        ]})
        text = "历经三轮讨论，正确率从20%升至60%。资料记录完毕，保护术语按原样保留。"
        data = self.upload(text, "图 1 不应外发。", "参考文献", "不应外发。", protected_terms="另一个私有术语", ai_review="1")
        self.assertTrue(data["ai_review"])
        self.ai.assert_not_called()
        result = self.confirm()
        self.ai.assert_awaited_once()
        raw = self.ai.call_args.kwargs["messages"][1]["content"]
        self.assertNotIn("不应外发", raw)
        self.assertNotIn("另一个私有术语", raw)
        self.assertNotIn(self.key, raw)
        rows = json.loads(raw)["sentences"]
        self.assertEqual([x["id"] for x in rows], ["p0_s0", "p1_s0", "p1_s1"])
        self.assertEqual([e["id"] for e in rows[1]["edits"]], [1, 2])
        self.assertEqual(rows[1]["draft"], "经过三轮讨论，正确率从20%提高到60%。")
        self.assertNotIn("draft", rows[2])
        self.assertEqual(lines(result)[1], text.replace("历经", "经过").replace("升至", "提高到"))
        stats = result["rewrite_summary"]
        self.assertEqual((stats["edits"], stats["reverted"], stats["notes"], stats["reviewed"]), (2, 0, 1, 3))
        self.assertEqual(stats["ignored_vetoes"], 1)
        first, second = result["paragraphs"][1]["sentences"]
        self.assertNotIn("review", first)
        self.assertEqual(second["review"]["note"], "请确认统计口径。")
        self.assertNotIn("rewrite", second)
        self.assertEqual(len(read_history(self.sid)), 1)
        fork = self.api.post(self.version+"/fork", self.key, {"scope": "full"})
        child = word.get_session(fork["session_id"])
        self.assertFalse(child["ai_review"])
        self.assertFalse(any("review" in s for p in child["paragraphs"] for s in p["sentences"]))
        self.ai.assert_awaited_once()

    def test_context_is_explicit_prechecked_and_mutually_exclusive(self):
        for other in ({"ai_review": "1"}, {"model_assist": "1"}, {"precheck": "0"},
                      {"mode": "paper_polish"}, {"mode": "unknown"}):
            self.upload("记录结果。", ai_rewrite="1", expect=400, **other)
        data = self.upload("记录结果。", ai_rewrite="1")
        self.assertTrue(data["ai_rewrite"])
        self.assertFalse(data["ai_review"])
        self.api.post("/api/word-docs/precheck/discard", self.key, {"session_id": self.sid})
        self.assertIsNone(word.get_session(self.sid))
        self.ai.assert_not_called()

    def test_context_rewrites_unmatched_prose_and_preserves_runs_history_and_comments(self):
        document = docx.Document()
        p = document.add_paragraph()
        p.add_run("📘").bold = True
        p.add_run("教师记录了学生的回答。")
        p.add_run("该图").italic = True
        p.add_run("留作参考。").underline = True
        document.add_paragraph("历经三轮讨论。")
        document.add_paragraph("图 8 保密内容。")
        document.add_paragraph("参考文献")
        document.add_paragraph("其他保密内容。")
        self.ai.return_value = json.dumps({
            "revisions": {"p0_s0": "📘教师逐项记录学生的回答。", "p0_s1": None, "p1_s0": "经过三轮讨论。"},
            "notes": [{"sentence_id": "p0_s1", "note": "核实图号。"}]})
        data = self.upload(content=buffer(document), ai_rewrite="1", protected_terms="该图,保密")
        self.assertEqual(data["status"], "pending_confirm")
        self.ai.assert_not_called()
        result = self.confirm()
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["revision"], 1)
        self.assertEqual(lines(result)[0], "📘教师逐项记录学生的回答。该图留作参考。")
        self.assertEqual(lines(result)[1], "经过三轮讨论。")
        self.assertEqual(lines(result)[2:], [p.text for p in document.paragraphs[2:]])
        self.assertEqual(result["modified_count"], 2)
        stats = result["rewrite_summary"]
        self.assertEqual([stats[k] for k in ("reviewed", "ai_changed", "local_changed", "notes", "rejected")],
                         [3, 1, 1, 1, 0])
        sent = result["paragraphs"][0]["sentences"][0]
        self.assertEqual(sent["rewrite"]["origin"], "ai")
        self.assertFalse(sent["suggestions"])
        self.assertEqual(len(read_history(self.sid)), 2)
        raw = self.ai.call_args.kwargs["messages"][1]["content"]
        self.assertNotIn("保密", raw)
        self.assertNotIn(self.key, raw)
        self.assertNotIn(".docx", raw)
        self.assertNotIn("draft", json.loads(raw)["paragraphs"][0]["sentences"][0])
        self.assertTrue(self.ai.call_args.kwargs["primary_only"])
        annotated = docx.Document(word.export_modified_docx(self.sid, include_review=True))
        self.assertEqual(len(annotated.comments), 1)
        self.assertEqual(annotated.paragraphs[0].text, lines(result)[0])
        clean = docx.Document(word.export_modified_docx(self.sid))
        self.assertEqual(len(clean.comments), 0)
        runs = clean.paragraphs[0].runs
        self.assertEqual([r.text for r in runs], ["📘", "教师逐项记录学生的回答。", "该图", "留作参考。"])
        self.assertTrue(runs[0].bold and runs[2].italic and runs[3].underline)
        key = str(uuid.uuid4())
        add_user(key, key+"@example.test")
        self.api.get(self.path, key, expect=404)
        self.api.post(self.path+"/restore", self.key, dict(sentence_id=sent["id"], expect_revision=0), expect=409)
        restored = self.api.post(self.path+"/restore", self.key, dict(sentence_id=sent["id"], expect_revision=1))
        self.assertEqual(lines(restored)[0], document.paragraphs[0].text)
        self.api.post(self.version+"/sentence/adopt-old", self.key,
                      dict(sentence_id=sent["id"], expect_revision=2, text=sent["current_text"]))
        self.assertEqual([r.text for r in docx.Document(word.export_modified_docx(self.sid)).paragraphs[0].runs],
                         [r.text for r in runs])
        fork = self.api.post(self.version+"/fork", self.key, {"scope": "full"})
        child = word.get_session(fork["session_id"])
        self.assertFalse(child["ai_rewrite"] or child["ai_review"])
        self.assertFalse(any("review" in s for p in child["paragraphs"] for s in p["sentences"]))
        self.ai.assert_awaited_once()

    def test_context_rejects_one_paragraph_and_honors_explicit_no_change(self):
        self.ai.return_value = json.dumps({
            "revisions": {"p0_s0": None, "p1_s0": "经过两次测量。", "p1_s1": "共测量了50人。",
                          "p2_s0": None, "p3_s0": "研究组当场记下答案。"},
            "notes": [{"sentence_id": "p1_s1", "note": "不应保存的意见"}]})
        original = "历经两次测量。共测量了15人。"
        self.upload(original, "历经三轮讨论。", "研究组记下答案。", ai_rewrite="1")
        result = self.confirm()
        self.assertEqual(lines(result), ["标题", original, "历经三轮讨论。", "研究组当场记下答案。"])
        self.assertEqual(result["rewrite_summary"]["rejected"], 1)
        self.assertIn("保留整段原文", result["paragraphs"][1]["sentences"][0]["review"]["note"])
        self.assertNotIn("不应保存", json.dumps(result, ensure_ascii=False))
        self.assertEqual(result["modified_count"], 1)
        self.assertEqual(len(read_history(self.sid)), 1)
        self.ai.assert_awaited_once()

    def test_context_respects_intervening_manual_changes(self):
        async def change_in_flight(**kwargs):
            from app.services.word_edit_service import set_sentence_text
            set_sentence_text(self.sid, "p1_s0", "老师自己改好了。", "manual")
            return json.dumps({"revisions": {"p0_s0": None, "p1_s0": "教师逐项核对记录。", "p2_s0": None},
                               "notes": [{"sentence_id": "p1_s0", "note": "旧批注"}]})
        self.ai.side_effect = change_in_flight
        self.upload("教师核对记录。", "资料收齐。", ai_rewrite="1")
        result = self.confirm()
        self.assertEqual(lines(result)[1], "老师自己改好了。")
        self.assertNotIn("review", result["paragraphs"][1]["sentences"][0])
        self.assertEqual(result["rewrite_summary"]["concurrent"], 1)

    def test_failed_context_batch_is_local_and_import_never_inherits_authorization(self):
        self.ai.side_effect = asyncio.TimeoutError()
        self.upload("历经两轮讨论。", ai_rewrite="1")
        with self.assertLogs(level="WARNING"):
            base = self.confirm()
        self.assertEqual(lines(base)[1], "经过两轮讨论。")
        self.assertEqual(base["rewrite_summary"]["model_failed"], 1)
        self.assertEqual(base["rewrite_summary"]["local_changed"], 1)
        self.upload("历经四轮讨论。", ai_rewrite="1")
        row = self.api.post("/api/word-docs/import", self.key, dict(
            source_session_id=base["session_id"], upload_session_id=self.sid))
        child = word.get_session(row["session"]["session_id"])
        self.assertFalse(child["ai_rewrite"] or child["ai_review"])
        self.ai.assert_awaited_once()

    def test_legacy_phrase_opt_in_cannot_grant_full_review(self):
        self.upload("历经三轮讨论。", model_assist="1", expect=400)
        self.ai.assert_not_called()

    def test_old_supplement_responses_never_supply_draft_text(self):
        self.ai.return_value = json.dumps({"edits": [
            {"id": "p1_s1", "before": "记录完毕", "after": "记录完成"},
            {"id": "p1_s0", "before": "讨论", "after": "上课"},
            {"id": "p1_s1", "before": "20%", "after": "80%"},
        ]}, ensure_ascii=False)
        text = "历经三轮讨论。资料记录完毕，20%的记号指向“核实情况”，保护术语和记号均保留。"
        self.upload(text, protected_terms="保护术语", ai_review="1")
        result = self.confirm()
        self.assertEqual(lines(result)[1], text.replace("历经", "经过"))
        self.assertEqual(result["rewrite_summary"]["model_failed"], 1)
        self.assertNotIn("记录完成", json.dumps(result, ensure_ascii=False))

    def test_malformed_provider_results_do_not_erase_local_draft(self):
        self.ai.return_value = "以下是我的看法……"
        self.upload("历经三轮讨论。所有教师将这份材料交给了记录人员。", ai_review="1")
        result = self.confirm()
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["rewrite_summary"]["model_failed"], 1)
        self.assertEqual(result["modified_count"], 1)
        self.assertIn("经过三轮", lines(result)[1])

    def test_fragment_and_selection_fork_use_current_text(self):
        self.upload("此处需要核实资料。此处需要核实版本。还有需要核实的内容。")
        self.confirm()
        for i in range(3):
            self.api.post(self.path+"/fragment/apply", self.key, dict(
                sentence_id=f"p1_s{i}", start=0, text="此处" if i != 2 else "还有",
                replacement="历经三轮检查后，仍然", expect_revision=i))
        parent = word.get_session(self.sid)
        draft = self.api.post(self.version+"/fork", self.key,
                              {"scope":"selection", "sentence_ids":["p1_s1"]})
        child = word.get_session(draft["session_id"])
        self.assertEqual(child["status"], "completed")
        self.assertEqual(child["rewrite_summary"]["changed"], 1)
        self.assertEqual(child["total_to_process"], 1)
        self.assertEqual(child["scope_recorded"], "partial")
        marked = [s for s in child["paragraphs"][1]["sentences"] if s.get("rewrite_scope")]
        self.assertEqual([(s["id"], s["rewrite_scope"]) for s in marked], [("p1_s1", "checked")])
        self.assertEqual(marked[0]["scope_before"], parent["paragraphs"][1]["sentences"][1]["current_text"])
        self.assertEqual([s["current_text"][:2] for s in child["paragraphs"][1]["sentences"]],
                         ["历经", "经过", "历经"])
        self.assertEqual(word.get_session(self.sid), parent)
        self.assertEqual([p.text for p in docx.Document(word.export_modified_docx(child["session_id"])).paragraphs],
                         lines(child))
        zero = self.api.post(self.version+"/fork", self.key, {"scope": "review"})
        self.assertEqual(zero["status"], "completed")
        self.assertEqual(zero["total_to_process"], 0)
        self.ai.assert_not_called()

    def test_model_does_not_overwrite_concurrent_edits(self):
        self.upload("历经三轮讨论。观察记录保存在班级的文件夹中。", "历经四次检查。", ai_review="1")
        async def edit_while_waiting(**kwargs):
            word.apply_sentence_suggestion(self.sid, "p1_s0", new_text="作者已经核实。", expect_revision=0)
            return '{"revert":[1],"notes":[{"sentence_id":"p1_s1","note":"已过期的批注"}]}'
        self.ai.side_effect = edit_while_waiting
        result = self.confirm()
        self.assertTrue(lines(result)[1].startswith("作者已经核实。"))
        self.assertEqual(lines(result)[2], "经过四次检查。")
        self.assertEqual(result["rewrite_summary"]["concurrent"], 1)
        self.assertNotIn("已过期的批注", json.dumps(result, ensure_ascii=False))
        self.assertEqual(result["revision"], 2)

    def test_only_veto_and_comments_keep_original_runs_and_do_not_create_edits(self):
        document = docx.Document()
        old = document.add_paragraph("作者批过的段落。")
        document.add_comment(old.runs, text="原有批注", author="作者")
        p = document.add_paragraph()
        p.add_run("📝历").bold = True
        p.add_run("经三轮测试。核对数据。核对数据。").italic = True
        self.enterContext(patch("app.services.paragraph_revision.RULES",
                                (("模拟重复词", r"(?P<edit>历经)", "经过经过"),)))
        self.ai.return_value = json.dumps({"revert": [
            {"id": 1, "kind": "grammar", "evidence": "经过经过三轮测试",
             "reason": "“经过经过”连续重复了动词。"}], "notes": [
            {"sentence_id": "p1_s1", "note": "请核实第一组。"},
            {"sentence_id": "p1_s2", "note": "请核实第二组。"}
        ]})
        self.upload(content=buffer(document), ai_review="1")
        self.ai.assert_not_called()
        result = self.confirm()
        self.assertTrue(self.ai.call_args.kwargs["primary_only"])
        self.assertEqual(lines(result), [old.text, p.text])
        self.assertEqual(result["rewrite_summary"]["reverted"], 1)
        self.assertEqual(result["rewrite_summary"]["notes"], 2)
        self.assertEqual((result["modified_count"], result["need_mod_count"], result["revision"]), (0, 0, 1))
        self.assertFalse(read_history(self.sid))
        self.api.post(self.version + "/lock", self.key, dict(locked=True, expect_revision=1))
        other = str(uuid.uuid4())
        add_user(other, other + "@example.test")
        self.api.get(self.path + "/export", other, expect=404, include_review="true")
        for marked in (True, False):
            exported = self.api.client.get(self.path + "/export", params={
                "card_key": self.key, "include_review": marked})
            self.assertEqual(exported.status_code, 200)
            doc = docx.Document(io.BytesIO(exported.content))
            self.assertEqual([x.text for x in doc.paragraphs], [old.text, p.text])
            self.assertEqual(len(doc.comments), 4 if marked else 1)
            self.assertEqual(next(iter(doc.comments)).text, "原有批注")
            paragraph = doc.paragraphs[1]
            runs = [r for r in paragraph.runs if r.text]
            self.assertTrue(runs[0].bold and all(r.italic for r in runs[1:]))
            if marked:
                self.assertEqual(len(paragraph._p.xpath("./w:commentRangeStart")), 3)
                self.assertEqual([r.text for r in runs], ["📝历", "经三轮测试。", "核对数据。", "核对数据。"])
                self.assertEqual([c.text for c in doc.comments][-2:], ["请核实第一组。", "请核实第二组。"])
        self.ai.assert_awaited_once()

    def test_review_alternative_is_a_proposal_until_explicit_save(self):
        doc = docx.Document()
        p = doc.add_paragraph()
        p.add_run("📚先行登记，随后").italic = True
        p.add_run("分析").bold = True
        p.add_run("样本数据。").underline = True
        self.enterContext(patch("app.services.paragraph_revision.RULES", (
            ("步骤", r"(?P<edit>先行)", "首先进行"),
            ("模拟错误", r"(?P<edit>分析)", "删除"))))
        self.ai.return_value = json.dumps({"revert": [
            {"id": 2, "kind": "meaning", "evidence": "随后删除样本数据",
             "reason": "删除改变了分析样本这一操作。", "alternative": "研究"}], "notes": []})
        self.upload(content=buffer(doc), ai_review="1")
        result = self.confirm()
        before = "📚首先进行登记，随后分析样本数据。"
        after = before.replace("分析", "研究")
        self.assertEqual(lines(result), [before])
        review = result["paragraphs"][0]["sentences"][0]["review"]
        self.assertEqual(review["alternative"]["text"], after)
        self.assertEqual(result["rewrite_summary"]["alternatives"], 1)
        self.assertEqual(len(read_history(self.sid)), 1)
        for marked in (True, False):
            exported = docx.Document(word.export_modified_docx(self.sid, include_review=marked))
            self.assertEqual(exported.paragraphs[0].text, before)
            if marked:
                self.assertIn("待作者确认", next(iter(exported.comments)).text)
            else:
                self.assertEqual(len(exported.comments), 0)
        body = {"sentence_id": "p0_s0", "selected_text": after}
        self.api.post(self.path + "/apply", self.key, body, expect=400)
        self.api.post(self.path + "/apply", self.key, dict(body, expect_revision=0), expect=409)
        self.api.post(self.version + "/lock", self.key, dict(locked=True, expect_revision=1))
        self.api.post(self.path + "/apply", self.key, dict(body, expect_revision=2), expect=423)
        self.api.post(self.version + "/lock", self.key, dict(locked=False, expect_revision=2))
        saved = self.api.post(self.path + "/apply", self.key, dict(body, expect_revision=3))
        self.assertEqual(lines(saved), [after])
        self.assertIn("review_alternative", [row["method"] for row in read_history(self.sid)])
        out = docx.Document(word.export_modified_docx(self.sid)).paragraphs[0]
        self.assertEqual(out.text, after)
        self.assertTrue(next(r for r in out.runs if "研究" in r.text).bold)
        self.assertTrue(out.runs[-1].underline)
        self.api.get(self.path + "/export", self.key, expect=409, include_review="true")
        self.ai.assert_awaited_once()

    def test_invalid_alternative_is_dropped_without_losing_valid_veto(self):
        self.enterContext(patch("app.services.paragraph_revision.RULES",
                                (("模拟方向错误", r"(?P<edit>提高)", "降低"),)))
        self.ai.return_value = json.dumps({"revert": [
            {"id": 1, "kind": "fact", "evidence": "人数降低到十人",
             "reason": "降低颠倒了人数的增长方向。", "alternative": "减少"}], "notes": []})
        self.upload("人数提高到十人。", ai_review="1")
        result = self.confirm()
        self.assertEqual(result["rewrite_summary"]["reverted"], 1)
        self.assertNotIn("alternative", result["paragraphs"][1]["sentences"][0]["review"])
        self.assertEqual(result["rewrite_summary"]["alternatives"], 0)

    def test_comment_only_never_sends_edits_or_modifies_any_text(self):
        original = "历经三轮测试，正确率从20%升至60%。"
        for options in ({"ai_review": "0"}, {"precheck": "0"}, {"ai_rewrite": "1"}, {"mode": "paper_polish"}):
            self.upload(original, expect=400, **{"ai_review": "1", "notes_only": "1", **options})
        self.ai.return_value = json.dumps({"revert": [], "notes": [
            {"sentence_id": "p1_s0", "note": "请检查分母。"}]})
        data = self.upload(original, "图2 变化", ai_review="1", notes_only="1")
        self.assertTrue(data["notes_only"])
        self.ai.assert_not_called()
        result = self.confirm()
        request = json.loads(self.ai.call_args.kwargs["messages"][1]["content"])
        self.assertTrue(all(set(r) == {"id", "text"} for r in request["sentences"]))
        self.assertNotIn("图2 变化", str(request))
        self.assertEqual(lines(result), ["标题", original, "图2 变化"])
        self.assertEqual(result["modified_count"], 0)
        self.assertEqual(result["rewrite_summary"]["edits"], 0)
        self.assertEqual(result["rewrite_summary"]["notes"], 1)
        self.assertFalse(read_history(self.sid))
        self.assertFalse(result["paragraphs"][2]["sentences"][0].get("rewrite_scope"))
        for marked in (True, False):
            exported = docx.Document(word.export_modified_docx(self.sid, include_review=marked))
            self.assertEqual([p.text for p in exported.paragraphs], lines(result))
            self.assertEqual(len(exported.comments), int(marked))
        fork = self.api.post(self.version + "/fork", self.key, {"scope": "full"})
        child = word.get_session(fork["session_id"])
        self.assertFalse(child["notes_only"] or child["ai_review"])
        self.assertNotEqual(lines(child), lines(result))
        self.ai.assert_awaited_once()

    def test_legacy_scope_excludes_figures_and_does_not_guess_selected_sentences(self):
        self.upload("历经一次讨论。", "图3 讨论记录", "参考文献", "不处理。")
        result = self.confirm()
        result.pop("scope_recorded")
        for p in result["paragraphs"]:
            for s in p["sentences"]:
                s.pop("rewrite_scope", None)
        for key in ("forked_from", "imported_from"):
            copy = dict(result, **{key: "parent"})
            revision.describe_legacy_scope(copy)
            self.assertNotIn("scope_recorded", copy)
        revision.describe_legacy_scope(result)
        self.assertEqual(result["scope_recorded"], "legacy")
        self.assertEqual([s["id"] for p in result["paragraphs"] for s in p["sentences"]
                          if s.get("rewrite_scope")], ["p0_s0", "p1_s0"])

    def test_stale_review_skipped_on_export_manual_edit_does_not_trigger_ai(self):
        self.ai.return_value = '{"revert":[],"notes":[{"sentence_id":"p1_s0","note":"检查人数。"}]}'
        self.upload("学生交了作业。", ai_review="1")
        before = self.confirm()
        self.assertFalse(before["modified_count"])
        self.assertEqual(before["rewrite_summary"]["notes"], 1)
        self.assertEqual(len(docx.Document(word.export_modified_docx(self.sid, include_review=True)).comments), 1)
        after = self.api.post(self.path + "/apply", self.key, dict(
            sentence_id="p1_s0", selected_text="全班交了作业。", expect_revision=1))
        self.assertEqual(after["paragraphs"][1]["sentences"][0]["review"]["text"], "学生交了作业。")
        self.api.get(self.path + "/export", self.key, expect=409, include_review="true")
        self.assertEqual(docx.Document(word.export_modified_docx(self.sid)).paragraphs[1].text, "全班交了作业。")
        self.ai.assert_awaited_once()

    def test_no_review_authorization_when_opening_old_pending_version_or_importing(self):
        self.upload("历经一次论证。")
        pending = word.get_session(self.sid)
        pending.pop("ai_review")
        pending["model_assist"] = True
        word.save_session(pending)
        first = self.confirm()
        self.assertFalse(first.get("ai_review"))
        self.api.get(self.path + "/export", self.key, expect=409, include_review=1)
        self.ai.assert_not_called()
        self.upload("历经另一次论证。", ai_review="1")
        row = self.api.post("/api/word-docs/import", self.key, dict(
            source_session_id=first["session_id"], upload_session_id=self.sid))
        child = word.get_session(row["session"]["session_id"])
        self.assertFalse(child.get("ai_review"))
        self.ai.assert_not_called()

    def test_partial_model_failure_retains_offline_edits_for_failed_batch(self):
        self.enterContext(patch("app.services.paragraph_revision.RULES", (
            ("模拟正常替换", r"(?P<edit>历经)(?=两轮)", "经过"),
            ("模拟语义错误", r"(?P<edit>历经)(?=三轮)", "取消"))))
        self.ai.side_effect = [
            '{"revert":[1],"notes":[],"body":"整段改写"}',
            '{"revert":[{"id":2,"kind":"meaning","evidence":"取消三轮讨论",'
            '"reason":"取消改变了已开展讨论的原意。"}],"notes":[{"sentence_id":"p2_s0","note":"请确认。"}]}',
        ]
        self.upload("历经两轮讨论。", "历经三轮讨论。", ai_review="1")
        with patch("app.services.revision_review.MAX_SENTENCES", 2), self.assertLogs(level="WARNING"):
            result = self.confirm()
        self.assertEqual(lines(result), ["标题", "经过两轮讨论。", "历经三轮讨论。"])
        stats = result["rewrite_summary"]
        self.assertEqual((stats["model_failed"], stats["reviewed"], stats["notes"]), (1, 1, 1))
        self.assertEqual((stats["edits"], stats["reverted"]), (1, 1))
        self.assertNotIn("整段改写", json.dumps(result, ensure_ascii=False))
        self.assertEqual(self.ai.await_count, 2)

    def test_retry_after_interrupted_publish(self):
        self.upload("历经三轮核对。")
        save = word.save_session
        def fail_final(data):
            if data["status"] == "completed":
                raise OSError("模拟写入失败")
            save(data)
        with patch.object(word, "save_session", fail_final), self.assertLogs(level="ERROR"):
            result = self.confirm()
        self.assertEqual(result["status"], "failed")
        self.assertFalse(read_history(self.sid))
        self.assertEqual(lines(result)[1], "历经三轮核对。")
        self.api.post(self.path+"/retry", self.key)
        self.assertEqual(lines(word.get_session(self.sid))[1], "经过三轮核对。")
        self.assertEqual(len(read_history(self.sid)), 1)

    def test_invalid_terms_fail_before_registration(self):
        self.upload("历经三轮核对。", protected_terms="甲"*61, expect=400)
        self.upload("历经三轮核对。", protected_terms=",".join(str(i) for i in range(51)), expect=400)
        self.ai.assert_not_called()

    def test_external_import_respects_original_and_keeps_history(self):
        self.upload("历经三次检查。")
        base = self.confirm()
        sid = self.api.upload(self.key, "跟进.docx", build_docx("历经三次检查。", "历经五轮核对。"))
        row = self.api.post("/api/word-docs/import", self.key,
                            dict(source_session_id=self.sid, upload_session_id=sid))
        child = word.get_session(row["session"]["session_id"])
        self.assertEqual(lines(child), ["标题", "经过三次检查。", "经过五轮核对。"])
        self.assertEqual(child["modified_count"], 2)
        self.assertEqual(child["rewrite_summary"]["changed"], 1)
        self.assertEqual([x["sentence_id"] for x in read_history(child["session_id"])], ["p2_s0"])
        self.assertEqual(word.get_session(self.sid), base)
        self.assertEqual([p.text for p in docx.Document(word.export_modified_docx(child["session_id"])).paragraphs],
                         lines(child))
        self.ai.assert_not_called()

    def test_complex_runs_kept_in_word_output(self):
        doc = docx.Document()
        doc.add_paragraph("历经三次检查。").add_run().add_break(WD_BREAK.PAGE)
        doc.add_paragraph("历经四次检查。")._p.append(OxmlElement("m:oMath"))
        doc.add_paragraph("历经五次检查。").add_run()._r.append(OxmlElement("w:drawing"))
        doc.add_paragraph("历经六次检查。")
        self.upload(content=buffer(doc))
        result = self.confirm()
        self.assertEqual(result["rewrite_summary"]["excluded"], 3)
        exported = docx.Document(word.export_modified_docx(self.sid))
        self.assertEqual([p.text for p in exported.paragraphs[:3]], [p.text for p in doc.paragraphs[:3]])
        for i, query in enumerate((".//w:br[@w:type='page']", ".//m:oMath", ".//w:drawing")):
            self.assertTrue(exported.paragraphs[i]._p.xpath(query))
        self.assertEqual(exported.paragraphs[-1].text, "经过六次检查。")

    def test_import_never_replaces_complex_runs_with_previous_draft(self):
        self.upload("历经三次检查。")
        base = self.confirm()
        sid = self.sid
        doc = docx.Document()
        doc.add_paragraph("标题")
        doc.add_paragraph("历经三次检查。").add_run()._r.append(OxmlElement("w:drawing"))
        upload = self.upload(content=buffer(doc))
        preview = self.api.get(self.version + "/compare", self.key, other=sid, import_preview=True)
        self.assertFalse(any(row.get("preserve") for row in preview["rows"]))
        row = self.api.post("/api/word-docs/import", self.key,
                            dict(source_session_id=sid, upload_session_id=upload["session_id"]))
        child = word.get_session(row["session"]["session_id"])
        self.assertEqual(lines(child), ["标题", "历经三次检查。"])
        self.assertEqual(child["modified_count"], 0)
        self.assertEqual(child["rewrite_summary"]["excluded"], 1)
        exported = docx.Document(word.export_modified_docx(child["session_id"]))
        self.assertTrue(exported.paragraphs[1]._p.xpath(".//w:drawing"))
        self.assertEqual(word.get_session(sid), base)
        self.api.post("/api/word-opt/session/" + child["session_id"] + "/apply", self.key,
                      dict(sentence_id="p1_s0", selected_text="不可写入", expect_revision=0), expect=400)

    def test_deterministic_runs_equivalent_to_right_to_left_replay(self):
        rng = random.Random(391)
        source = "📝提纲\t名称、对象及记录方法。\n下文按顺序展开。"
        doc = docx.Document()
        edits = [(1, "提纲", "研究提纲"), (4, "名称、对象", "参与者"), (9, "及", "以及")]
        for _ in range(12):
            p, q = doc.add_paragraph(), doc.add_paragraph()
            i = 0
            while i < len(source):
                length = rng.randint(1, 7)
                for para in (p, q):
                    para.add_run(source[i:i+length]).bold = not i % 2
                i += length
            self.assertTrue(word._write_ordered_edits(p, source, edits))
            for change in reversed(edits):
                word.replace_text_in_paragraph(q, *change)
            self.assertEqual([(r.text, r.bold) for r in p.runs], [(r.text, r.bold) for r in q.runs])

    def test_old_client_direct_upload_and_typing_original(self):
        result = self.upload("历经三次检查。", precheck="0")
        self.assertTrue(result["generation_started"])
        saved = self.api.get(self.path, self.key)
        self.assertEqual(lines(saved)[1], "经过三次检查。")
        request = dict(sentence_id="p1_s0", expect_revision=saved["revision"])
        self.api.post(self.path+"/fragment/apply", self.key,
                      dict(request, text="经过", start=0, replacement="改", suggestion_id=1), expect=400)
        restored = self.api.post(self.path+"/apply", self.key, dict(request, selected_text="历经三次检查。"))
        self.assertEqual(restored["modified_count"], 0)
        self.assertEqual(lines(restored)[1], "历经三次检查。")
        self.ai.assert_not_called()
