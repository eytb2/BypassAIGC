"""Word 段句对比：任意两个版本（或导入文档）之间的增删改对齐。

以句子的规范化文本为键做序列对齐（difflib.SequenceMatcher），
输出每一段的逐句结果：same（相同）/ modified（修改）/ added（新增）/ removed（删除）。
纯本地计算，不调用模型。
"""

import difflib
from typing import Dict, List, Optional

from app.services.word_fingerprint import normalize_text

MAX_COMPARE_SENTENCES = 6000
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
            })
    return result


def align_sentences(old: List[str], new: List[str]) -> List[Dict]:
    """对齐两组句子，返回逐句的对齐结果。"""
    old_keys = [normalize_text(t) for t in old]
    new_keys = [normalize_text(t) for t in new]
    matcher = difflib.SequenceMatcher(None, old_keys, new_keys, autojunk=False)
    aligned: List[Dict] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for offset in range(i2 - i1):
                aligned.append({"type": "same", "old_index": i1 + offset,
                                "new_index": j1 + offset})
        elif tag == "delete":
            for index in range(i1, i2):
                aligned.append({"type": "removed", "old_index": index, "new_index": None})
        elif tag == "insert":
            for index in range(j1, j2):
                aligned.append({"type": "added", "old_index": None, "new_index": index})
        else:  # replace：块内按相似度把「被改写的句子」配对，其余记为新增 / 删除
            aligned.extend(_pair_replaced(old, new, range(i1, i2), range(j1, j2)))
    return aligned


def _similarity(old_text: str, new_text: str) -> float:
    return difflib.SequenceMatcher(None, normalize_text(old_text), normalize_text(new_text),
                                   autojunk=False).ratio()


def _pair_replaced(old: List[str], new: List[str], old_range, new_range) -> List[Dict]:
    """在替换块内找出互相对应（被改写）的句子，并按原文顺序输出每一句。

    配对必须保持先后顺序（类似求最长公共子序列）：
    best[a][b] 是「旧句 old_list[:a] 与新句 new_list[:b]」可得到的最大相似度之和；
    相似度未达到 MODIFY_THRESHOLD 的一对不配对（分别记为删除与新增）。
    因为配对顺序一致，输出时用双指针即可，不会出现交叉或漏句。
    """
    old_list, new_list = list(old_range), list(new_range)
    size_old, size_new = len(old_list), len(new_list)
    similarity = [[0.0] * size_new for _ in range(size_old)]
    for a in range(size_old):
        for b in range(size_new):
            score = _similarity(old[old_list[a]], new[new_list[b]])
            short = min(len(normalize_text(old[old_list[a]])),
                        len(normalize_text(new[new_list[b]])))
            eligible = score >= MODIFY_THRESHOLD and short >= MIN_LENGTH_FOR_PAIRING
            similarity[a][b] = score if eligible else 0.0
    best = [[0.0] * (size_new + 1) for _ in range(size_old + 1)]
    for a in range(size_old - 1, -1, -1):
        for b in range(size_new - 1, -1, -1):
            best[a][b] = max(
                best[a + 1][b],
                best[a][b + 1],
                similarity[a][b] + best[a + 1][b + 1] if similarity[a][b] else 0.0)
    result: List[Dict] = []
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
    return result


def compare_sessions(old_session: Dict, new_session: Dict) -> Dict:
    """逐句对比两个版本。返回对齐结果与增删改统计。"""
    old_sentences = _sentences_of(old_session)[:MAX_COMPARE_SENTENCES]
    new_sentences = _sentences_of(new_session)[:MAX_COMPARE_SENTENCES]
    aligned = align_sentences([s["text"] for s in old_sentences], [s["text"] for s in new_sentences])
    rows = []
    counts = {"same": 0, "modified": 0, "added": 0, "removed": 0}
    for item in aligned:
        old = old_sentences[item["old_index"]] if item["old_index"] is not None else None
        new = new_sentences[item["new_index"]] if item["new_index"] is not None else None
        counts[item["type"]] += 1
        rows.append({
            "type": item["type"],
            "old": old and {"sentence_id": old["sentence_id"], "text": old["text"]},
            "new": new and {"sentence_id": new["sentence_id"], "text": new["text"]},
        })
    return {"rows": rows, "counts": counts}
