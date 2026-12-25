"""No user documents, network, or external models required."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from revision import Example, learn, revise, signature


class RevisionTests(unittest.TestCase):
    def test_examples_transfer_only_in_context(self):
        samples = learn([("构建“同伴互评”工具。", "建立“同伴互评”工具。")])
        self.assertEqual(revise("先构建“同伴互评”记录。", samples)[0], "先建立“同伴互评”记录。")
        self.assertEqual(revise("构建桥梁模型。", samples)[1], [])

    def test_no_transfer_from_within_quote(self):
        self.assertEqual(learn([("“构建同伴互评模型”", "“建立同伴互评模型”")]), [])

    def test_avoid_preposition_without_predicate(self):
        pairs = [("材料赋能课程持续改进。", "材料在课程中发挥作用。")]
        examples = learn(pairs)
        self.assertFalse(any(x.after == "在" for x in examples))
        self.assertEqual(revise("材料赋能课程持续改进模式。", examples)[1], [])

    def test_conjunction_not_inside_word(self):
        samples = learn([("日志与观察记录数据。", "日志以及观察记录数据。")])
        self.assertEqual(revise("问卷与观察记录数据。", samples)[0], "问卷以及观察记录数据。")
        for stem in ("参", "给", "授", "干", "赋"):
            s = f"{stem}与观察记录数据。"
            self.assertEqual(revise(s, samples)[0], s)

    def test_ambiguous_neighbours(self):
        examples = [Example("选取", v, "实验", "相同材料", n)
                    for n, v in enumerate(("选择", "采用"), 1)]
        for order in (examples, examples[::-1]):
            self.assertEqual(revise("实验选取相同材料。", order)[1], [])

    def test_protect_names_percentages_and_counts(self):
        original = "以《折纸》为载体，历经五轮讨论，准确率由3.8％升至6.2％。"
        edited, changes = revise(original)
        self.assertEqual(edited, "以《折纸》为基础，经过五轮讨论，准确率由3.8％提高到6.2％。")
        self.assertEqual(signature(original, []), signature(edited, []))
        self.assertEqual(len(changes), 3)

    def test_quotes_formulae_and_unicode_offsets(self):
        s = '🧮“历经四轮讨论”与《历经二轮讨论》及"历经三轮测试"。历经五轮讨论，得到“n(n-1)/2”。'
        text, changes = revise(s)
        self.assertEqual(text, s.replace("历经五轮", "经过五轮"))
        self.assertEqual(changes[0].start, s.rfind("历经"))

    def test_user_term_can_cross_rule_boundary(self):
        s = "历经三轮训练，历经四次迭代。"
        self.assertEqual(revise(s, protected=["经三", "经四次"])[0], s)
        self.assertEqual(revise(s, protected=["训练"])[0], "经过三轮训练，经过四次迭代。")

    def test_scope_and_names(self):
        src = "提炼出甲、乙、丙三条设计优化策略，凝练成“资料评价”四步操作模式。"
        output, edits = revise(src)
        self.assertEqual(output, "总结出甲、乙、丙三种设计改进措施，并将评价过程概括为“资料评价”四步工作程序。")
        self.assertEqual(revise(output)[1], [])
        self.assertEqual(len(edits), 5)

    def test_repeated_application(self):
        src = "针对采样偏少、时间受限、样本重复、条件不同等问题，采用分析工具。"
        one, _ = revise(src)
        self.assertEqual(one, "对于采样偏少、时间受限、样本重复以及条件不同等问题，采用分析工具。")
        self.assertEqual((one, []), revise(one))

    def test_replay_and_reverse_on_original_offsets(self):
        s = "🧪历经二次试验，正确率从12%升至43%；历经三轮修改，归纳成文。"
        outcome, edits = revise(s)
        self.assertEqual(len(edits), 3)
        text = s
        for e in reversed(edits):
            self.assertEqual(text[e.start:e.end], e.before)
            text = text[:e.start] + e.after + text[e.end:]
        self.assertEqual(text, outcome)
        for e in edits:
            self.assertEqual(text[e.start:e.start+len(e.after)], e.after)
            text = text[:e.start] + e.before + text[e.start+len(e.after):]
        self.assertEqual(text, s)

    def test_do_not_cascade(self):
        ex = [Example("建立", "搭建", "随后", "课堂模型", 1),
              Example("构建", "建立", "随后", "课堂模型", 2)]
        self.assertEqual(revise("随后构建课堂模型。", ex)[0], "随后建立课堂模型。")

    def test_example_must_not_change_polarity_numbers_or_scope(self):
        for old, new in [("未能", "已经"), ("3%", "4%"), ("可能", "必然")]:
            src = f"检查结果{old}达到要求。"
            self.assertEqual(revise(src, learn([(src, src.replace(old, new))]))[0], src)

    def test_malformed_data(self):
        for s in ("", " ", "含\n两段", "字符\u200b隐藏", "a\ufeffb", "《未配对", "“未配对", "”先出现“", "深"*8001):
            with self.subTest(s=s[:12]), self.assertRaises(ValueError):
                revise(s)
        with self.assertRaises(ValueError):
            learn([("嗯"*1501, "嗯。")])
        with self.assertRaises(ValueError):
            revise("有数据。", protected=[""])

    def test_neutral_input_and_partial_negation(self):
        s = "路程的平均不足十公里。学生无须引入新材料，教师必须保留原始数据。"
        self.assertEqual(revise(s), (s, []))

    def test_only_three_sentences_can_all_change(self):
        src = "以《统计》为载体，介绍研究。历经六轮讨论，记录数据；通过率由21%升至80%。"
        out, changes = revise(src)
        self.assertEqual(len(changes), 3)
        self.assertEqual(out, "以《统计》为基础，介绍研究。经过六轮讨论，记录数据；通过率由21%提高到80%。")

    def test_cli_mismatched_training_lines(self):
        with tempfile.TemporaryDirectory() as d:
            raw = Path(d)/"input.txt"
            aligned = Path(d)/"examples.txt"
            raw.write_text("历经三轮测试。\n", encoding="utf-8")
            aligned.write_text("一\n二", encoding="utf-8")
            cmd = [sys.executable, "-B", str(Path(__file__).with_name("revision.py")), str(raw)]
            res = subprocess.run(cmd + ["--examples", str(raw), str(aligned)], capture_output=True, text=True)
            self.assertNotEqual(res.returncode, 0)
            self.assertFalse(res.stdout)
            self.assertIn("逐行对应", res.stderr)
            aligned.write_text("经过三轮测试。", encoding="utf-8")
            res = subprocess.run(cmd + ["--examples", str(raw), str(aligned)], capture_output=True, text=True)
            self.assertNotEqual(res.returncode, 0)
            self.assertFalse(res.stdout)
            self.assertIn("含待改原段", res.stderr)
            res = subprocess.run(cmd, capture_output=True, text=True, check=True)
            self.assertEqual(json.loads(res.stdout)["text"], "经过三轮测试。")
            self.assertEqual(raw.read_text(encoding="utf-8"), "历经三轮测试。\n")

    def test_no_trailing_connector_when_list_is_short(self):
        s = "针对采样偏少、时间受限等问题，采用分析工具。"
        outcome, _ = revise(s)
        self.assertNotIn("以及", outcome)
        self.assertEqual(revise(outcome)[1], [])

    def test_incomplete_examples_are_not_a_reason_to_edit(self):
        for src, dst in [("准备", "开展"), ("样本甲", "样本乙")]:
            self.assertEqual(learn([(src, dst)]), [])

    def test_language_of_origin_and_numbers_are_retained(self):
        old = "经过四轮讨论，形成可复用的VR赋能实验教学持续改进路径。"
        new, log = revise(old, protected=["可复用", "实验教学"])
        self.assertEqual(len(log), 1)
        self.assertEqual(new, "经过四轮讨论，从而形成可复用的VR辅助实验教学持续改进方法。")
        self.assertEqual(revise(old, protected=["VR赋能实验教学"])[0], old)

    def test_observation_reports_preserve_units_direction_quotes_and_terms(self):
        examples = {
            "问卷结果显示，满意占比提升至81.5%，总时长提升至32分钟。":
                "从问卷结果可以看出，满意占比提高到81.5%，总时长增至32分钟。",
            "样本数据均作脱敏处理，采用同口径数据检验成效。":
                "样本数据均经过脱敏处理，采用统计口径相同的数据检验成效。",
            "记录实验组成员的参与度情况。": "记录实验组成员的参与度。",
            "教师仅回应“占比提升至20%”，学生继续讨论。": "教师仅回应了“占比提升至20%”，学生继续讨论。",
            "修改后课堂数据（图9）显示，两组学生被提问次数占比分别为40%、60%。":
                "调整后，课堂数据（图9）显示，两组学生被提问的次数分别占40%、60%。",
            "课堂评价需兼顾“过程”与“结果”。": "课堂评价要同时考虑“过程”与“结果”。",
            "教师能针对性指导，学生有机会补充。": "教师能有针对性地指导，学生有机会补充。",
            "这是进行逻辑分析的核心能力，小学阶段应予关注。": "这是进行逻辑分析的核心能力，小学阶段应予关注。",
        }
        for source, expected in examples.items():
            with self.subTest(source=source):
                result, _ = revise(source)
                self.assertEqual(result, expected)
                self.assertEqual(revise(result)[1], [])
                self.assertEqual(signature(source, ()), signature(result, ()))
        source = "记录实验组成员的参与度情况。"
        self.assertEqual(revise(source, protected=["参与度情况"])[0], source)

    def test_analysis_verb_must_not_split_another_word(self):
        examples = {
            "针对该问题进行了分析。": "分析了该问题。",
            "我们对居民出行数据进行了统计。": "我们统计了居民出行数据。",
            "对照组进行了调查。": "对照组进行了调查。",
            "第二组针对性地进行了分析。": "第二组针对性地进行了分析。",
            "这对样本进行了比较。": "这对样本进行了比较。",
            "相较于传统算法，成本下降。": "与传统算法相比，成本下降。",
        }
        for before, after in examples.items():
            with self.subTest(before=before):
                self.assertEqual(revise(before)[0], after)
                self.assertEqual(revise(after)[0], after)

    def test_research_examples_outside_education(self):
        source = "本研究以城市公共交通为研究对象，对居民出行数据进行了分析。研究结果表明，候车时间没有增加。"
        result, edits = revise(source)
        self.assertEqual(result, "本研究选择城市公共交通作为研究对象，分析了居民出行数据。从研究结果可以看出，候车时间没有增加。")
        self.assertEqual(len(edits), 3)
        self.assertEqual(revise(result), (result, []))
        protected = ["以城市公共交通为研究对象", "居民出行数据进行了分析"]
        self.assertTrue(revise(source, protected=protected)[0].startswith(source[:source.index("。")]))

    def test_word_layout_quotes_and_headings(self):
        raw = "历经三次检查。\n“调研显示：样本有限。\n历经四轮讨论。”\t历经五轮讨论。"
        self.assertEqual(revise(raw, word_layout=True)[0], raw.replace("历经三", "经过三").replace("历经五", "经过五"))
        with self.assertRaises(ValueError):
            revise(raw)
        self.assertEqual(revise("二、项目概述")[0], "二、项目说明")
        self.assertEqual(revise("在《二、项目概述》中提到的术语。")[1], [])


if __name__ == "__main__":
    unittest.main()
