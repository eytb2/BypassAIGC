"""Context rewrite tests use synthetic text and never contact a model."""
import asyncio
import json
import random
import unittest
from unittest.mock import AsyncMock, patch

import _test_env  # noqa: F401
from app.services import revision_context as context
from app.services.ai_service import AIService
from app.services.paragraph_revision import apply_edits
from app.services.revision_guard import _edits
from app.services.revision_review import SentencePlan


def paragraph(n, *texts):
    rows = [SentencePlan(f"p{n}_s{i}", t, {}) for i, t in enumerate(texts)]
    p = {"id": f"p{n}", "is_title": False, "is_heading": False, "is_subtitle": False,
         "sentences": [{"id": r.sentence_id, "current_text": r.text} for r in rows]}
    return p, rows


def reply(revisions, notes=None):
    return json.dumps({"revisions": revisions, "notes": notes or []})


class ContextContract(unittest.TestCase):
    def test_bad_envelope_cannot_target_context_or_add_metadata(self):
        batch = [paragraph(1, "原句。")]
        for bad in [None, "[]", "null", "x"*24001, reply({}), reply({"p2_s0": "外段。"}),
                    reply({"p1_s0": None}, [{"sentence_id": "p0_s0", "note": "外段"}]),
                    reply({"p1_s0": None}, [{"sentence_id": "p1_s0", "note": "\x00"}]),
                    '{"revisions":{"p1_s0":null,"p1_s0":"重复。"},"notes":[]}',
                    '{"revisions":{"p1_s0":null},"notes":[],"body":"额外字段"}']:
            with self.subTest(bad=str(bad)[:40]), self.assertRaises(ValueError):
                context.parse_response(bad, batch, [])

    def test_coordinated_edits_rejected_per_paragraph(self):
        batch = [paragraph(1, "课程采用小组讨论。", "小组每次讨论20分钟。"),
                 paragraph(2, "教师在最后汇总了意见。")]
        good = "教师最后汇总了意见。"
        for wrong in ("小组每次讨论20小时。", "小组每次讨论30分钟。", 42, False, [], "\x00", ""):
            proposals = {"p1_s0": "课程安排了小组讨论。", "p1_s1": wrong, "p2_s0": good}
            data = reply(proposals, [{"sentence_id": "p1_s1", "note": "丢弃批注。"}])
            checked = context.parse_response(data, batch, [])
            self.assertEqual(set(checked.rejected), {"p1"})
            self.assertEqual(checked.checked, {"p2_s0"})
            self.assertEqual(set(checked.changes), {"p2_s0"})
            self.assertNotIn("丢弃批注", str(checked.notes))
            self.assertEqual(apply_edits(batch[1][1][0].text, checked.changes["p2_s0"]), good)
        missing = context.parse_response(reply({"p1_s0": None, "p2_s0": None}), batch, [])
        self.assertIn("p1", missing.rejected)
        self.assertEqual(missing.changes, {"p2_s0": []})

    def test_guardrails(self):
        cases = [
            ("甲组20%，乙组80%。", "乙组20%，甲组80%。"),
            ("出勤率由20%提高到80%。", "正确率由20%提高到80%。"),
            ("正确率由20%提高到80%。", "正确率由20%降低到80%。"),
            ("参与度有所提高。", "参与度有所降低。"),
            ("出勤率超过80%。", "出勤率不足80%。"),
            ("出勤率高于80%。", "出勤率低于80%。"),
            ("这次活动持续了20 分钟。", "这次活动持续了20 小时。"),
            ("没有足够证据支持该结论。", "已有足够证据支持该结论。"),
            ("分析结果显示有差异。", "分析结果显示有显著差异。"),
            ("学生掌握了归纳法。", "学生掌握了演绎法。"),
            ("结合《收集》一课的素材。", "结合《整理》一课的素材。"),
            ("写出 a+b 的结果。", "写出 a-b 的结果。"),
            ("学生又讨论了这道题。", "学生又\u200b讨论了这道题。"),
            ("重新读题，开始讨论。", "重新读题。开始讨论。"),
            ("重新读题，开始讨论。", "重新读题，开始。讨论"),
            ("一、课堂活动", "二、课堂活动"),
            ("学生又讨论了这道题。", "改写后：学生又讨论了这道题。"),
            ("教师逐项整理记录。", "天气预报很准确。"),
            ("让同学讨论问题。", "让同学讨论问题。"*4),
            ("有\t两个小组。", "有两个小组。"),
            (" 学生讨论了问题。", "学生讨论了问题。"),
        ]
        for original, wrong in cases:
            with self.subTest(wrong=wrong):
                response = context.parse_response(reply({"p1_s0": wrong}), [paragraph(1, original)],
                                                  ["甲组", "乙组", "归纳法"])
                self.assertIn("p1", response.rejected)
                self.assertFalse(response.changes)

    def test_editing_prose_about_an_earlier_change_is_allowed(self):
        batch = [paragraph(3, "修改后的评估数据显示，覆盖率提升至30%。")]
        proposed = "调整后的评估数据显示，覆盖率提升至30%。"
        checked = context.parse_response(reply({"p3_s0": proposed}), batch, [])
        self.assertEqual(checked.checked, {"p3_s0"})
        self.assertEqual(apply_edits(batch[0][1][0].text, checked.changes["p3_s0"]), proposed)

    def test_cross_sentence_quote_and_protected_term(self):
        for first, last, changed, terms in [
            ("老师说“看看这张图。", "图上有什么？”", "老师说“读读这张图。", []),
            ("记录成活情况；", "样本另存。", "记录成活条件；", ["成活情况；样本"]),
        ]:
            with self.subTest(first=first):
                parsed = context.parse_response(reply({"p1_s0": changed, "p1_s1": None}),
                                                [paragraph(1, first, last)], terms)
                self.assertIn("p1", parsed.rejected)

    def test_anchored_edits_round_trip_unicode_and_repeated_characters(self):
        rng = random.Random(2468)
        for _ in range(350):
            source = "".join(rng.choices("甲乙丙丁📚", k=35))
            i = rng.randint(0, 35)
            target = "开" + source[:i] + "中" + source[i:i+1] + "后" + source[i+2:] + "终"
            edits = _edits(source, target)
            self.assertEqual(apply_edits(source, edits), target)
            actual = source
            for e in reversed(edits):
                self.assertTrue(e.before)
                self.assertEqual(actual[e.start:e.end], e.before)
                actual = actual[:e.start] + e.after + actual[e.end:]
            self.assertEqual(actual, target)

    def test_requests_keep_whole_paragraphs_and_only_eligible_context(self):
        plans = [paragraph(0, "记录整理"), paragraph(1, "申报率为15%。", "继续整理。"),
                 ({"id": "p2"}, None), paragraph(3, "保密词" + "长"*701),
                 paragraph(4, "观察其他组。", "计算结果。"), paragraph(5, "15%的学生发言。")]
        plans[0][0]["is_title"] = True
        skipped = set()
        with patch.object(context, "MAX_ROWS", 2):
            requests = list(context.batches(plans, ["申报率", "隐藏词"], skipped))
        self.assertEqual(skipped, {"p3"})
        self.assertEqual([len(batch) for batch, _ in requests], [1, 1, 1, 1])
        for batch, payload in requests:
            self.assertLessEqual(len(payload), context.MAX_INPUT)
            self.assertNotIn("隐藏词", payload)
            self.assertNotIn("保密词", payload)
            self.assertIn("记录整理", json.loads(payload)["outline"])
        target = json.loads(requests[1][1])
        self.assertEqual(target["previous"], "记录整理")
        self.assertEqual(target["following"], "观察其他组。计算结果。")
        self.assertEqual(target["related"], ["15%的学生发言。"])
        self.assertEqual(target["protected"], ["申报率"])


class ContextTransport(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_unknown_ids_and_next_batch_are_isolated(self):
        plans = [paragraph(i, "本组汇总数据。") for i in range(3)]
        send = AsyncMock(side_effect=[asyncio.TimeoutError(), reply({"p0_s0": None}),
                                      reply({"p2_s0": "本组汇总了数据。"})])
        check = AsyncMock(return_value=True)
        with patch.object(context, "MAX_ROWS", 1), patch.object(AIService, "complete", send), \
                self.assertLogs(level="WARNING"):
            result = await context.rewrite(plans, [], check)
        self.assertEqual(result.checked, {"p2_s0"})
        self.assertEqual(result.failed_batches, 2)
        self.assertEqual([c.args[0] for c in check.await_args_list], [0, 1, 2])
        self.assertTrue(all(c.kwargs["primary_only"] for c in send.await_args_list))

    async def test_cancellation_between_requests_abandons_partial_results(self):
        plans = [paragraph(i, "整理记录。") for i in range(2)]
        send = AsyncMock(return_value=reply({"p0_s0": None}))
        with patch.object(context, "MAX_ROWS", 1), patch.object(AIService, "complete", send):
            outcome = await context.rewrite(plans, [], AsyncMock(side_effect=[True, False]))
        self.assertIsNone(outcome)
        send.assert_awaited_once()
