"""Run in a fresh interpreter with python -m unittest discover -s package/backend/tests."""
import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import docx
from sse_starlette.event import ensure_bytes

tmp = tempfile.TemporaryDirectory()
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.update(DATA_DIR=tmp.name, DATABASE_URL="sqlite:///" + tmp.name + "/test.db",
                  API_REQUEST_INTERVAL="0", USE_STREAMING="false")
from app.database import Base, SessionLocal, engine
from app.models.models import OptimizationSession, OptimizationSegment, User
from app.routes.optimization import stop_session
from app.services import word_opt_service as word
from app.services.optimization_service import OptimizationService, concurrency_manager
from app.services.stream_manager import stream_manager


def tearDownModule():
    engine.dispose()
    tmp.cleanup()


class WordTests(unittest.IsolatedAsyncioTestCase):
    sentence = "综上所述，这段测试用文字包含多个重复的句子。"

    def make(self, count=2):
        doc = docx.Document()
        doc.add_paragraph("标题")
        doc.add_paragraph(self.sentence * count)
        path = Path(tmp.name) / "sample.docx"
        doc.save(path)
        return word.parse_docx_to_session(str(path), path.name, user_id=1)["session_id"]

    def test_only_selected_occurrence_is_exported(self):
        sid = self.make()
        word.apply_sentence_suggestion(sid, "p1_s1", selected_text="已修改。")
        result = docx.Document(word.export_modified_docx(sid))
        self.assertEqual(result.paragraphs[1].text, self.sentence + "已修改。")

    def test_across_runs(self):
        p = docx.Document().add_paragraph("保留前缀。待")
        p.add_run("修改。保留后缀。").bold = True
        word.replace_text_in_paragraph(p, 5, "待修改。", "新句。")
        self.assertEqual(p.text, "保留前缀。新句。保留后缀。")
        self.assertTrue(p.runs[-1].bold)

    async def test_background_merge_and_delete(self):
        for delete in (False, True):
            sid = self.make()
            started, resume = asyncio.Event(), asyncio.Event()

            async def generate(*args, **kwargs):
                started.set()
                await resume.wait()
                return {"suggestions": [{"text": "模型建议"}]}

            with patch.object(word, "AIService"), patch.object(word, "generate_3_suggestions", generate):
                task = asyncio.create_task(word.process_word_session_full(sid))
                await asyncio.wait_for(started.wait(), 3)
                if delete:
                    self.assertTrue(word.delete_session(sid, user_id=1))
                else:
                    word.apply_sentence_suggestion(sid, "p1_s0", selected_text="编辑。")
                resume.set()
                await task
            result = word.get_session(sid)
            if delete:
                self.assertIsNone(result)
            else:
                self.assertEqual(result["modified_count"], 1)
                self.assertEqual(result["paragraphs"][1]["sentences"][0]["current_text"], "编辑。")

    async def test_no_invented_text_and_retry_missing_only(self):
        sid = self.make()
        good = json.dumps({"suggestions": [{"text": "结果"}]})
        with patch.object(word, "AIService") as ai:
            ai.return_value.complete = AsyncMock(side_effect=[good, RuntimeError("offline"), good])
            await word.process_word_session_full(sid)
            self.assertEqual(word.session_summary(sid)["status"], "failed")
            self.assertEqual(word.batch_apply_all_suggestions(sid)["applied_count"], 1)
            await word.process_word_session_full(sid)
            self.assertEqual(word.session_summary(sid)["status"], "completed")
            self.assertEqual(ai.return_value.complete.await_count, 3)

    async def test_checkpoints(self):
        sid = self.make(100)
        with patch.object(word, "save_session", wraps=word.save_session) as save, \
             patch.object(word, "AIService"), patch.object(word, "generate_3_suggestions",
                 return_value={"suggestions": [{"id": i, "text": self.sentence} for i in range(3)]}):
            await word.process_word_session_full(sid)
            self.assertLessEqual(save.call_count, 16)
            self.assertEqual(word.session_summary(sid)["current_position"], 100)
            self.assertNotIn("paragraphs", word.session_summary(sid))


class TextTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        Base.metadata.create_all(engine)
        self.db = SessionLocal()
        self.addCleanup(self.db.close)
        self.sid = self._testMethodName
        user = User(card_key=self.sid, access_link=self.sid)
        self.job = OptimizationSession(session_id=self.sid, user=user, status="queued",
                                       processing_mode="paper_polish")
        self.db.add(self.job)
        for i in range(2):
            self.job.segments.append(OptimizationSegment(segment_index=i, original_text="正文内容" * 8,
                                                         stage="polish", status="pending"))
        self.db.commit()
        self.service = OptimizationService(self.db, self.job)
        self.service._init_ai_services = lambda: None
        self.ai = self.service.polish_service = AsyncMock()
        self.ai.polish_text.return_value = "新内容"

    async def stop(self):
        with SessionLocal() as other:
            await stop_session(self.sid, self.sid, other)

    async def test_stop_queued(self):
        old = concurrency_manager.max_concurrent
        await concurrency_manager.update_limit(1)
        await concurrency_manager.acquire("busy")
        try:
            task = asyncio.create_task(self.service.start_optimization())
            await asyncio.sleep(0)
            self.assertIn(self.sid, concurrency_manager.queue)
            await self.stop()
            await asyncio.wait_for(task, 3)
        finally:
            await concurrency_manager.release("busy")
            await concurrency_manager.update_limit(old)
        self.assertEqual(self.job.status, "stopped")
        self.ai.polish_text.assert_not_awaited()

    async def test_stop_while_generating(self):
        async def stop_before_return(*args, **kwargs):
            await self.stop()
            return "过期结果"
        self.ai.polish_text.side_effect = stop_before_return
        await self.service.start_optimization()
        self.assertEqual(self.job.status, "stopped")
        self.assertIsNone(self.job.segments[0].polished_text)

    async def test_retry_context(self):
        self.job.segments[0].polished_text = "前文"
        self.job.failed_segment_index = 1
        seen = []
        async def capture(text, prompt, history, **kwargs):
            seen.extend(history)
            return "已完成"
        self.ai.polish_text.side_effect = capture
        await self.service.start_optimization()
        self.assertEqual(seen, [{"role": "assistant", "content": "前文"}])
        self.assertEqual(self.job.status, "completed")

    async def test_sse_encoding(self):
        queue = await stream_manager.connect(self.sid)
        await stream_manager.broadcast(self.sid, {"type": "content"})
        frame = ensure_bytes(await queue.get(), "\r\n").decode()
        await stream_manager.disconnect(self.sid, queue)
        self.assertEqual(json.loads(frame.removeprefix("data: ")), {"type": "content"})
