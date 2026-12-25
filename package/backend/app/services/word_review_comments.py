"""Attach optional Word comments to the *export copy*, without altering its body."""
from bisect import bisect_right
from copy import deepcopy

from docx.text.run import Run


def _comments(sentences):
    offset = 0
    for sentence in sentences:
        text = sentence["current_text"]
        review = sentence.get("review")
        if review and text and review["text"] == text:
            lines = []
            for e in review["reverted"]:
                lines.append(f'已撤销本地替换“{e["before"]} → {e["after"]}”，保留原词。' + e.get("reason", ""))
            if review.get("alternative"):
                lines.append("替代表达（待作者确认，未写入正文）　" + review["alternative"]["text"])
            if review["note"]:
                lines.append(review["note"])
            if lines:
                yield offset, offset + len(text), "\n".join(lines)
        offset += len(text)


def _run_boundaries(paragraph, cuts):
    """Split only at sentence edges. Keep formatting even for a multi-run anchor."""
    starts, ends = {}, {}
    position = 0
    for run in paragraph.runs:
        value = run.text
        if not value:
            continue
        right = position + len(value)
        i = bisect_right(cuts, position)
        left = position
        while i < len(cuts) and cuts[i] < right:
            cut = cuts[i]
            tail = deepcopy(run._r)
            run._r.addnext(tail)
            run.text = value[left - position:cut - position]
            starts[left] = ends[cut] = run
            run = Run(tail, paragraph)
            left = cut
            i += 1
        if left > position:
            run.text = value[left - position:]
        starts[left] = ends[right] = run
        position = right
    return starts, ends


def add_review_comments(document, paragraphs, *, author="AI 通读复核"):
    added = 0
    body = document.paragraphs
    for item in paragraphs:
        ranges = list(_comments(item["sentences"]))
        if not ranges:
            continue
        p = body[item["index"]]
        text = "".join(s["current_text"] for s in item["sentences"])
        if item.get("complex_content") or p.text != text or "".join(r.text for r in p.runs) != text:
            raise ValueError("无法定位复核批注，请先导出普通 Word 改稿")
        cuts = sorted({n for start, end, _ in ranges for n in (start, end)})
        starts, ends = _run_boundaries(p, cuts)
        for start, end, comment in ranges:
            document.add_comment([starts[start], ends[end]], text=comment, author=author, initials="AI")
            added += 1
        if p.text != text:
            raise ValueError("添加复核批注时正文发生变化，已停止导出")
    if not added:
        raise ValueError("当前正文没有可定位的复核批注")
