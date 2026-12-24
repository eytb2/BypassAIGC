"""Validate the single proposed paragraph and derive replayable Word edits locally."""
from __future__ import annotations

import re
from difflib import SequenceMatcher

from app.services.paragraph_revision import BOUNDARY, HAN, TOKEN, Edit, apply_edits, check_text, signature

# Constrain relations that are easy to reverse without changing any digits.
# These checks catch common mistakes. They cannot establish semantic equivalence.
FACT = re.compile(
    r"\d+(?:\.\d+)?[ ]*(?:人次|分钟|小时|千克|毫升|公里|厘米|毫米|万元|个百分点|"
    r"人|例|组|次|份|年|月|日|天|周|时|岁|秒|元|米|克|吨|倍|件|所|家|名|支|场|题|分|%|％|‰)"
    r"|[+\-−*/×÷=<>≤≥±≈^＋％%‰→]|[①-⑳]"
    r"|[零〇一二两三四五六七八九十百千万亿]+(?=分之|名|岁|月|日|天|场|班|课时|小时|分钟|倍)"
    r"|显著|唯一|首个|首次|所有|从来|完全|必定|证实|证明|相关性|因果|仅|均未|否认|缺乏|有望|以上|以下|超过|不足|高于|低于|多于|少于"
)
TREND = re.compile(r"(提高|提升|升至|上升|增加|增至|增长)|(降低|减少|下降|降至|下滑|减至)")
METRIC = re.compile(r"[\u3400-\u9fff]{1,2}(?:率|时长)(?=(?:由|从|为|达|约|是|仅)?\s*\d)")
PREFIX = re.compile(r"^\s*(?:摘\s*要\s*[：:]|第[一二三四五六七八九十\d]+[章节目]|"
                    r"[（(][一二三四五六七八九十\d]+[）)]|[一二三四五六七八九十\d]+[、.])")
META = re.compile(
    r"^(?:(?:改写(?:后|结果|稿)?|润色(?:后|结果)?|修改后|原文)(?:的(?:句子|段落|文本|句段))?\s*[：:]"
    r"|以下是(?:我|改写|润色|修改)|作为(?:一个|一名)?AI)|[<>#\x60]|(?:https?://|www\.)", re.I
)


def _facts(text, protected):
    # Interleave author-defined terms with numeric anchors. Counts alone would
    # permit exchanging group names on either side of two percentages.
    events = [(m.start(), m.group()) for m in TOKEN.finditer(text)]
    for term in protected:
        events.extend((m.start(), term) for m in re.finditer(re.escape(term), text))
    return (signature(text, protected), tuple(t for _, t in sorted(events)),
            FACT.findall(text), METRIC.findall(text), PREFIX.findall(text))


def _edits(source, target):
    """Anchor a pure insertion to one unchanged character for the Word run writer."""
    matcher = SequenceMatcher(None, source, target, autojunk=False)
    if matcher.ratio() < 0.46:
        raise ValueError("与原句差异过大")
    spans = []
    for op, i, j, u, v in matcher.get_opcodes():
        if op == "equal":
            continue
        if i == j:
            # At either end of a word keep the formatting of its Chinese run
            # in preference to that of a following quote, number or separator.
            if i and (i == len(source) or not HAN.fullmatch(source[i])):
                i -= 1
                u -= 1
            else:
                j += 1
                v += 1
        if spans and i < spans[-1][1]:
            i, _, u, _ = spans.pop()
        spans.append((i, j, u, v))
    edits = [Edit(i, j, source[i:j], target[u:v], "AI 结合上下文改写") for i, j, u, v in spans]
    if apply_edits(source, edits) != target:
        raise ValueError("无法定位改动")
    return edits


def _validate_sentence(text, candidate, protected):
    if (not isinstance(candidate, str) or not candidate.strip()
            or not len(text) * 0.68 <= len(candidate) <= len(text) * 1.4 + 4):
        raise ValueError("句段长度异常")
    if (BOUNDARY.findall(text) != BOUNDARY.findall(candidate)
            or re.findall(r"^\s*|\s*$", text) != re.findall(r"^\s*|\s*$", candidate)
            or text.endswith(tuple("。！？!?；;\n")) and not candidate.endswith(text[-1])):
        raise ValueError("句界或排版改变")
    if META.findall(text.strip()) != META.findall(candidate.strip()):
        raise ValueError("出现额外标记或说明")
    if any(text.count(t) != candidate.count(t) for t in protected):
        raise ValueError("保护词被增删")
    if re.findall(r"\d+(?:\.\d+)?", text) != re.findall(r"\d+(?:\.\d+)?", candidate):
        raise ValueError("数字或数字顺序改变")
    before = [bool(m[1]) for m in TREND.finditer(text)]
    after = [bool(m[1]) for m in TREND.finditer(candidate)]
    if before != after and (re.search(r"\d", text) or (before and after)):
        raise ValueError("变化方向不一致")
    if _facts(text, protected) != _facts(candidate, protected):
        raise ValueError("数字、术语、引文或限定条件改变")


def validate_paragraph(paragraph, rows, proposed, protected):
    """Validate all sentences together. Never accept half of a coordinated rewrite."""
    source = "".join(s["current_text"] for s in paragraph["sentences"])
    replacements = {}
    for row in rows:
        sid = row.sentence_id
        if sid not in proposed:
            raise ValueError("未返回完整段落")
        target = proposed[sid]
        if target is None or target == row.text:
            continue
        _validate_sentence(row.text, target, protected)
        replacements[sid] = target
    # Quotes and protected terms can cross punctuation used by the Word splitter.
    # Include read-only spans in this local check but never in the request.
    result = "".join(replacements.get(s["id"], s["current_text"]) for s in paragraph["sentences"])
    if result != source:
        check_text(result, word_layout=True)
        if signature(result, protected) != signature(source, protected):
            raise ValueError("段落中的保护内容改变")
    changes = {}
    for row in rows:
        target = replacements.get(row.sentence_id)
        if target and target == apply_edits(row.text, row.edits.values()):
            changes[row.sentence_id] = list(row.edits.values())
        else:
            changes[row.sentence_id] = _edits(row.text, target) if target else []
    return changes
