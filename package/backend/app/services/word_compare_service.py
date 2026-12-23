"""Word 段句对比：任意两个版本（或导入文档）之间的增删改对齐。

以句子的规范化文本为键做序列对齐（difflib.SequenceMatcher），
输出每一段的逐句结果：same（相同）/ modified（修改）/ added（新增）/ removed（删除）。
纯本地计算，不调用模型。
"""

import difflib
from typing import Dict, List, Optional

from app.services.word_fingerprint import normalize_text

# 单个「替换块」内逐句配对的计算量上限（句对数 × 平均字数）。
# 实测一次句对比较约 2.5~3.3 微秒/字，因此这个上限约合 1.5 秒的计算。
# 超过上限的块只在相邻位置之间配对，并在结果中标记 limited=True，不会静默丢弃句子。
BLOCK_WORK_BUDGET = 500_000
# 相似度达到该值才视为「同一句被改写」。实测大幅改写后的句子与原文约 0.28，
# 无关句子约 0.06~0.11，取两者之间。
MODIFY_THRESHOLD = 0.2
# 规范化后不足该字数的极短句不参与“改写”配对：极短句的相似度噪声大
# （实测两个无关的两字句相似度可达 0.4），容易把并不相关的两句硬凑成一处修改。
MIN_LENGTH_FOR_PAIRING = 5


def _sentences_of(session: Dict) -> List[Dict]:
    """把会话展开成句子列表（保留段落顺序）。旧会话没有 current_text 时回退到原文。"""
    result = []
    for paragraph in session.get("paragraphs", []):
        for sentence in paragraph.get("sentences", []):
            text = sentence.get("current_text", sentence.get("original_text", ""))
            result.append({
                "sentence_id": sentence.get("id"),
                "paragraph_id": paragraph.get("id"),
                "text": text,
                "original_text": sentence.get("original_text", ""),
                "norm": normalize_text(text),
                "norm_orig": normalize_text(sentence.get("original_text", "")),
            })
    return result


def _norm(value) -> str:
    """句子的规范化当前文字。参数是句子字典（见 _sentences_of）或纯文字。"""
    return value["norm"] if isinstance(value, dict) else normalize_text(value)


def _keys(sentences: List) -> List[str]:
    return [item["norm"] if isinstance(item, dict) else _norm(item) for item in sentences]


def _norm_orig(item) -> str:
    return item["norm_orig"] if isinstance(item, dict) else _norm(item)


def _text(item) -> str:
    return item["text"] if isinstance(item, dict) else item


def _exact_anchors(old_keys: List[str], new_keys: List[str]) -> List[tuple]:
    """按顺序找出两组句子中文字完全相同的对应关系（最长递增子序列），O(n log n)。

    difflib.SequenceMatcher 在句子数量很多时明显变慢（实测 12000 句约 17 秒，20000 句约 64 秒），
    因此这里先用哈希表找到候选，再求最长递增子序列。结果与 SequenceMatcher 的相同块数量一致。
    """
    positions: Dict[str, List[int]] = {}
    for index, key in enumerate(new_keys):
        positions.setdefault(key, []).append(index)
    candidates: List[tuple] = []
    for old_index, key in enumerate(old_keys):
        for new_index in positions.get(key, []):
            candidates.append((new_index, old_index))
    if not candidates:
        return []
    tails: List[int] = []          # 各长度子序列的最小结尾（新版本中的位置）
    tail_candidate: List[int] = []  # 对应的候选序号
    previous = [-1] * len(candidates)
    for number, (new_index, _) in enumerate(candidates):
        low, high = 0, len(tails)
        while low < high:
            middle = (low + high) // 2
            if tails[middle] < new_index:
                low = middle + 1
            else:
                high = middle
        if low == len(tails):
            tails.append(new_index)
            tail_candidate.append(number)
        else:
            tails[low] = new_index
            tail_candidate[low] = number
        previous[number] = tail_candidate[low - 1] if low > 0 else -1
    result = []
    number = tail_candidate[-1]
    while number != -1:
        result.append((candidates[number][1], candidates[number][0]))
        number = previous[number]
    result.reverse()
    return result


def align_with_limits(old: List, new: List) -> tuple:
    """对齐两组句子，返回 (逐句结果, 受到近似对齐的替换块数量)。

    参数可以是句子文字列表，也可以是带 original_text 的句子字典列表（见 _sentences_of）。
    先按文字完全相同的内容确定顺序一致的对应关系，再在其余的「替换块」内按相似度配对。
    """
    old_keys = _keys(old)
    new_keys = _keys(new)
    anchors = _exact_anchors(old_keys, new_keys)
    aligned: List[Dict] = []
    old_pos = new_pos = 0
    limited_blocks = 0

    def emit_replace(old_range, new_range):
        nonlocal limited_blocks
        rows, limited = _pair_replaced(old, new, old_range, new_range)
        if limited:
            limited_blocks += 1
        aligned.extend(rows)

    for old_index, new_index in anchors + [(len(old_keys), len(new_keys))]:
        if old_pos < old_index or new_pos < new_index:
            emit_replace(range(old_pos, old_index), range(new_pos, new_index))
        if old_index < len(old_keys):
            aligned.append({"type": "same", "old_index": old_index, "new_index": new_index})
        old_pos, new_pos = old_index + 1, new_index + 1
    # 旧版本中已改写过的句子，在外部文档里仍是原来的写法：按原文字面匹配补回「相同」。
    aligned = _recover_original_matches(old, new, aligned)
    return aligned, limited_blocks


def align_sentences(old: List, new: List) -> List[Dict]:
    """对齐两组句子，返回逐句的对齐结果（只要结果、不关心是否近似时使用）。"""
    return align_with_limits(old, new)[0]
def _recover_original_matches(old: List, new: List, aligned: List[Dict]) -> List[Dict]:
    """把「与旧句最初原文相同」的句子对从修改 / 新增 / 删除改为相同。

    SequenceMatcher 只比较当前文字，因此旧版本里已被改写的句子在外部文档中保留原写法时，
    会被配成「修改」。这里把文字与旧句原文完全相同的配对改回「相同」。
    """
    result = []
    for item in aligned:
        oi, ni = item["old_index"], item["new_index"]
        if oi is not None and ni is not None and item["type"] == "modified" and \
                _norm(new[ni]) == _norm_orig(old[oi]):
            result.append(dict(item, type="same"))
        else:
            result.append(item)
    return result
def _similarity(old_text: str, new_text: str) -> float:
    return difflib.SequenceMatcher(None, normalize_text(old_text), normalize_text(new_text),
                                   autojunk=False).ratio()


def _pair_score(old_sentence, new_sentence) -> float:
    """旧句与新句的相似度：取「与旧句当前文字」和「与旧句最初原文」中较高的一个。

    旧版本里可能已经把这句话大幅改写过。外部文档里的同一句话，可能带着改写后的文字，
    也可能仍是原来的写法。只比较当前文字会把原写法的句子当成无关内容
    （实测：原文与外部句 0.70，改写后的文字与外部句 0.06）。
    """
    new_text = _text(new_sentence)
    score = _similarity(_text(old_sentence), new_text)
    if isinstance(old_sentence, dict) and old_sentence.get("norm_orig") != old_sentence.get("norm"):
        score = max(score, _similarity(old_sentence["original_text"], new_text))
    return score


def _pair_replaced(old: List, new: List, old_range, new_range) -> tuple:
    """在替换块内找出互相对应（被改写的句子），并按原文顺序输出每一句。返回 (逐句结果, 是否受限)。

    配对必须保持先后顺序（类似求最长公共子序列）：
    best[a][b] 是「旧句 old_list[:a] 与新句 new_list[:b]」可得到的最大相似度之和；
    相似度未达到 MODIFY_THRESHOLD 的一对不配对（分别记为删除与新增）。

    计算量与「旧句数 × 新句数 × 句长」成正比。正常的修改产生的替换块都很小
    （实测 4000 句中改写 30% 时，最大的块只有 8 句），因此都走完整配对。
    整篇被替换时会形成一个巨大的块，两两比较需要几十秒：这样的块不再逐句配对，
    整块记为「删除 + 新增」并返回 limited=True，由调用方明确告知用户这一块没有逐句对应。
    """
    old_list, new_list = list(old_range), list(new_range)
    size_old, size_new = len(old_list), len(new_list)
    old_len = [len(_norm(old[index])) for index in old_list]
    new_len = [len(_norm(new[index])) for index in new_list]
    average = (sum(old_len) / max(size_old, 1) + sum(new_len) / max(size_new, 1)) / 2
    if size_old * size_new * average > BLOCK_WORK_BUDGET:
        result: List[Dict] = [{"type": "removed", "old_index": index, "new_index": None}
                              for index in old_list]
        result.extend({"type": "added", "old_index": None, "new_index": index} for index in new_list)
        return result, True
    similarity = [[0.0] * size_new for _ in range(size_old)]
    for a in range(size_old):
        for b in range(size_new):
            score = _pair_score(old[old_list[a]], new[new_list[b]])
            eligible = score >= MODIFY_THRESHOLD and min(old_len[a], new_len[b]) >= MIN_LENGTH_FOR_PAIRING
            similarity[a][b] = score if eligible else 0.0
    best = [[0.0] * (size_new + 1) for _ in range(size_old + 1)]
    for a in range(size_old - 1, -1, -1):
        for b in range(size_new - 1, -1, -1):
            best[a][b] = max(
                best[a + 1][b],
                best[a][b + 1],
                similarity[a][b] + best[a + 1][b + 1] if similarity[a][b] else 0.0)
    result = []
    a = b = 0
    while a < size_old or b < size_new:
        if a < size_old and b < size_new and similarity[a][b] and \
                best[a][b] == similarity[a][b] + best[a + 1][b + 1]:
            result.append({"type": "modified", "old_index": old_list[a], "new_index": new_list[b]})
            a += 1
            b += 1
        elif a < size_old and best[a][b] == best[a + 1][b]:
            result.append({"type": "removed", "old_index": old_list[a], "new_index": None})
            a += 1
        else:
            result.append({"type": "added", "old_index": None, "new_index": new_list[b]})
            b += 1
    return result, False


def _old_keys(old_sentences: List[Dict]) -> List[str]:
    return [item["norm"] for item in old_sentences]


def _same_as_old(old_sentence: Dict, new_sentence: Dict) -> bool:
    """新版本中的这句话与旧版本中的这句话是否是同一句。

    旧版本里的句子可能已经在系统里改写过：外部文档既可能带着改写后的文字，
    也可能保留着最初的原文。两种都算「同一句话」，否则大幅改写过的句子在外部文档里会被当成无关内容。
    """
    new_norm = new_sentence["norm"]
    return new_norm == old_sentence["norm"] or new_norm == old_sentence["norm_orig"]


def compare_sessions(old_session: Dict, new_session: Dict) -> Dict:
    """逐句对比两个版本。返回对齐结果与增删改统计。

    对齐时同时考虑旧版本句子的「当前文字」与「最初原文」：旧版本里被大幅改写过的句子，
    在外部文档中若仍是原来的写法，也能被识别为同一句话。
    """
    old_sentences = _sentences_of(old_session)
    new_sentences = _sentences_of(new_session)
    aligned, limited_blocks = align_with_limits(old_sentences, new_sentences)
    rows = []
    counts = {"same": 0, "modified": 0, "added": 0, "removed": 0}
    for item in aligned:
        old = old_sentences[item["old_index"]] if item["old_index"] is not None else None
        new = new_sentences[item["new_index"]] if item["new_index"] is not None else None
        if old and new and item["type"] != "modified" and not _same_as_old(old, new):
            # 配对成功但文字并不相同：按「修改」处理（由 _align 保证不会出现这种情况，这里只做兜底）。
            item = dict(item, type="modified")
        if old and new and item["type"] == "modified" and _same_as_old(old, new):
            item = dict(item, type="same")
        counts[item["type"]] += 1
        rows.append({
            "type": item["type"],
            "old": old and {"sentence_id": old["sentence_id"], "text": old["text"],
                            "original_text": old["original_text"]},
            "new": new and {"sentence_id": new["sentence_id"], "text": new["text"]},
        })
    return {"rows": rows, "counts": counts, "limited_blocks": limited_blocks}
