"""Model responses are untrusted metadata. No document text leaves the tests."""
import asyncio
import io
import json
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import _test_env  # noqa: F401
from app.services import revision_review as review
from app.services.ai_service import AIService
from app.services.paragraph_revision import Edit
from app.services.word_revision_service import _safe_subset


def sentence(number):
    return review.SentencePlan(f"p{number}_s0", "历经三轮讨论。", {
        number: Edit(0, 2, "历经", "经过", "交代过程")
    })


def plans(*rows):
    return [({"is_title": False, "is_heading": False, "is_subtitle": False}, list(rows))]


class ReviewContract(unittest.TestCase):
    def setUp(self):
        self.batch = [sentence(1), sentence(3), review.SentencePlan("p4_s0", "两次数据待核实。", {})]

    def test_strict_ids_and_schema(self):
        note = {"sentence_id": "p4_s0", "note": " 请核实两次统计的分母。 "}
        good = {"revert": [3], "notes": [note]}
        self.assertEqual(review.parse_response(json.dumps(good), self.batch),
                         ({3}, {"p4_s0": "请核实两次统计的分母。"}))
        invalid = [None, [], {}, {"revert": []}, {**good, "body": "重写的全文"},
                   {**good, "notes": [note, note]}, {**good, "notes": None},
                   {**good, "notes": [{**note, "sentence_id": "p9_s0"}]},
                   {**good, "notes": [{**note, "text": "整句改写"}]}]
        for ids in [3, [0], [1, 1], [1, 2], [1.0], [True], ["1"], [[1]], [{}], None]:
            invalid.append({**good, "revert": ids})
        for value in [False, {}, "", "  ", "多\n行", "换\u2028行", "隐藏\u200b字符",
                      "\ud800", "\x00", "\ufffe", "字" * 161]:
            invalid.append({**good, "notes": [{**note, "note": value}]})
        bad = [json.dumps(item) for item in invalid] + [
            None, " " * 24001, "\x60\x60\x60json\n" + json.dumps(good) + "\n\x60\x60\x60",
            '{"revert":[1],"revert":[],"notes":[]}',
            '{"revert":[],"notes":[{"sentence_id":"p4_s0","note":"甲","note":"乙"}]}',
        ]
        for raw in bad:
            with self.subTest(raw=str(raw)[:120]), self.assertRaises(ValueError):
                review.parse_response(raw, self.batch)

    def test_notes_limit_is_enforced_on_distinct_valid_anchors(self):
        rows = [sentence(i) for i in range(1, review.MAX_NOTES + 2)]
        notes = [{"sentence_id": row.sentence_id, "note": "请核实。"} for row in rows]
        result = review.parse_response(json.dumps({"revert": [], "notes": notes[:-1]}), rows)
        self.assertEqual(len(result[1]), review.MAX_NOTES)
        with self.assertRaises(ValueError):
            review.parse_response(json.dumps({"revert": [], "notes": notes}), rows)

    def test_batches_bound_serialized_text_edits_and_sentence_count(self):
        rows = [sentence(n) for n in range(1, 12)]
        rows.insert(2, review.SentencePlan("x", "\t" * 130, {}))
        rows.insert(5, review.SentencePlan("y", "甲甲甲", {
            i + 31: Edit(i, i + 1, "甲", "乙", "测试") for i in range(3)}))
        with patch.multiple(review, MAX_INPUT=250, MAX_SENTENCES=3, MAX_EDITS=2):
            batches = list(review._batches(plans(*rows)))
        self.assertEqual([row.sentence_id for group, _ in batches for row in group],
                         [f"p{i}_s0" for i in range(1, 12)])
        for group, raw in batches:
            self.assertLessEqual(len(raw), 250)
            self.assertLessEqual(len(group), 3)
            self.assertLessEqual(sum(len(s.edits) for s in group), 2)
            self.assertEqual(json.loads(raw)["sentences"], [s.row() for s in group])

    def test_subset_cannot_create_new_protected_term(self):
        p = {"sentences": [{"id": "p0_s0", "current_text": "甲乙。"}]}
        row = review.SentencePlan("p0_s0", "甲乙。", {
            1: Edit(0, 1, "甲", "丙", "测试"), 2: Edit(1, 2, "乙", "丁", "测试")})
        self.assertTrue(_safe_subset(p, [row], set(), ["丙乙"]))
        self.assertFalse(_safe_subset(p, [row], {2}, ["丙乙"]))
        self.assertTrue(_safe_subset(p, [row], {1}, ["丙乙"]))


class ReviewTransport(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_and_cross_batch_ids_are_isolated(self):
        ok = '{"revert":[3],"notes":[{"sentence_id":"p3_s0","note":"请核实。"}]}'
        replies = [asyncio.TimeoutError(), '{"revert":[1],"notes":[]}', ok]
        check = AsyncMock(return_value=True)
        with patch.object(review, "MAX_SENTENCES", 1), patch.object(
            AIService, "complete", new=AsyncMock(side_effect=replies)
        ) as send, self.assertLogs(level="WARNING"):
            result = await review.review(plans(sentence(1), sentence(2), sentence(3)), check)
        self.assertEqual(result.checked, {"p3_s0"})
        self.assertEqual(result.failed_batches, 2)
        self.assertEqual(result.reverted, {3})
        self.assertEqual(result.notes, {"p3_s0": "请核实。"})
        self.assertEqual([c.args[0] for c in check.await_args_list], [0, 1, 2])
        self.assertTrue(all(c.kwargs["primary_only"] for c in send.await_args_list))

    async def test_deleted_or_locked_session_stops_before_next_request(self):
        check = AsyncMock(side_effect=[True, False])
        with patch.object(review, "MAX_SENTENCES", 1), patch.object(
            AIService, "complete", new=AsyncMock(return_value='{"revert":[],"notes":[]}')
        ) as send:
            result = await review.review(plans(sentence(1), sentence(2)), check)
        self.assertIsNone(result)
        send.assert_awaited_once()

    async def test_no_fallback_or_provider_error_text_for_review_only(self):
        primary, fallback = MagicMock(), MagicMock()
        primary.chat.completions.create = AsyncMock(side_effect=RuntimeError("敏感的文稿片段"))
        answer = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="正常结果"))])
        fallback.chat.completions.create = AsyncMock(return_value=answer)

        def client(url, key):
            return primary if url == "https://first.example" else fallback

        config = [{"model": "backup", "api_key": "test-key", "base_url": "https://second.example"}]
        log = io.StringIO()
        with patch.object(AIService, "_get_client", side_effect=client), redirect_stdout(log):
            ai = AIService("main", "test-key", "https://first.example", fallback_chain=config)
            with self.assertRaises(RuntimeError):
                await ai.complete([], primary_only=True)
            self.assertNotIn("敏感的文稿片段", log.getvalue())
            fallback.chat.completions.create.assert_not_awaited()
            self.assertEqual(await ai.complete([]), "正常结果")
            fallback.chat.completions.create.assert_awaited_once()
