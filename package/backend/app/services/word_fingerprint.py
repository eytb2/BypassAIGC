"""Word 文档指纹与相似度（纯本地计算，上传预检不调用模型）。

指纹包含三类信号：
1. 原件哈希：文件字节 sha256，完全相同即 100%。
2. 规范化正文指纹：去空白、NFKC、忽略大小写后的正文哈希，内容相同即 100%。
3. 正文相似度：字符 shingle 的 Dice 系数，分别与已有版本的原文、已改正文比较并取较大值。

标题与文件名（忽略“(1)/副本/已降重”等后缀）只作为辅助排序和展示，不参与相似度数值。
"""

import hashlib
import json
import os
import re
import unicodedata
import zlib
from typing import Dict, List, Optional, Set, Tuple

FINGERPRINT_FILE = "fingerprint.json"
# 指纹格式版本：算法变化时递增，旧版本指纹会被忽略并按当前正文重新生成。
FINGERPRINT_VERSION = 2
SHINGLE_SIZE = 3
# 文件名中的版本标记（“[已降重]_论文.docx” 的前缀、“论文(1).docx” 的后缀），仅用于辅助比较。
_NAME_PREFIX = re.compile(r"^(?:\[[^\[\]]{1,12}\][\s_\-]*)+", re.IGNORECASE)

_NAME_SUFFIXES = [
    r"[\s\-_]*[(（]\s*\d+\s*[)）]",
    r"[\s\-_]*(?:最终版|最终稿|终稿|定稿|修改版|修订版|已修改|已降重|已润色|副本|备份|最新版|最新)",
    r"[\s\-_]*(?:copy|final|latest|revised)",
    r"[\s\-_]*v\d+(?:\.\d+)*",
    r"(?:\s+|[-_]+)+\d+",
]
_SUFFIX_RES = [re.compile(pattern + r"$", re.IGNORECASE) for pattern in _NAME_SUFFIXES]


def normalize_text(text: Optional[str]) -> str:
    """规范化正文：NFKC、去除空白与零宽字符、忽略大小写。"""
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text)
    return "".join(
        ch for ch in text
        if not ch.isspace() and unicodedata.category(ch) != "Cf"
    ).casefold()


def normalize_name(filename: Optional[str]) -> str:
    """去掉扩展名、方括号前缀与“(1)/副本/已降重/v2”等版本标记后的文件名，仅用于辅助判断是否同名。"""
    if not filename:
        return ""
    name = os.path.basename(filename.replace("\\", "/"))
    name = os.path.splitext(name)[0].strip()
    for _ in range(8):
        stripped = _NAME_PREFIX.sub("", name)
        for pattern in _SUFFIX_RES:
            stripped = pattern.sub("", stripped)
        if stripped == name:
            break
        name = stripped.strip()
    return normalize_text(name)


def _normalize_once(text: Optional[str], normalized: Optional[str] = None) -> str:
    """已规范化过的文字直接复用，避免对同一篇长文反复做同一遍处理。"""
    return normalized if normalized is not None else normalize_text(text)


def shingle_hashes(text: str, size: int = SHINGLE_SIZE, *, normalized: Optional[str] = None) -> List[int]:
    """字符 shingle（排序去重）。

    始终使用全部 shingle：按哈希值抽样会让「只改一个字」的两份长文保留不同的样本，
    导致相似度被严重低估。全文计算在十万字规模下也只需约 0.03 秒。
    """
    text = _normalize_once(text, normalized)
    if not text:
        return []
    if len(text) < size:
        return [zlib.crc32(text.encode("utf-8"))]
    values: Set[int] = set()
    add = values.add
    crc = zlib.crc32
    last = len(text) - size + 1
    for start in range(last):
        add(crc(text[start:start + size].encode("utf-8")))
    return sorted(values)


def dice(a: List[int], b: List[int]) -> float:
    """Dice 系数 2|A∩B|/(|A|+|B|)，输入为两个有序去重列表；任一侧为空时返回 0。"""
    if not a or not b:
        return 0.0
    i = j = common = 0
    len_a, len_b = len(a), len(b)
    while i < len_a and j < len_b:
        if a[i] == b[j]:
            common += 1
            i += 1
            j += 1
        elif a[i] < b[j]:
            i += 1
        else:
            j += 1
    return 2.0 * common / (len_a + len_b)


def file_sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def text_digest(text: str, *, normalized: Optional[str] = None) -> str:
    """规范化正文哈希。传入已规范化的文字（normalized）时直接计算，不再重复规范化。"""
    return hashlib.sha256(_normalize_once(text, normalized).encode("utf-8")).hexdigest()


def title_of(paragraphs) -> str:
    """标题：首个 Title/Heading 段落，否则首个非空段落（仅辅助比较，不参与相似度数值）。"""
    fallback = ""
    for paragraph in paragraphs:
        text = (paragraph.get("original_text") or "").strip()
        if not text:
            continue
        if paragraph.get("is_title") or paragraph.get("is_heading"):
            return normalize_text(text[:80])
        if not fallback:
            fallback = normalize_text(text[:80])
    return fallback


def build_fingerprint(filename: str, paragraphs, sha256: Optional[str]) -> Dict:
    """由会话内容构建指纹。original/current 指针由会话的句子状态决定。"""
    original = "".join(p.get("original_text", "") for p in paragraphs)
    current = "".join(
        "".join(s.get("current_text", s.get("original_text", "")) for s in p.get("sentences", []))
        for p in paragraphs
    )
    # 规范化与 shingle 只对每种不同的文字算一次：没有修改过的文档，原文与当前文字相同。
    # 实测 6000 句的文档由 4.7 秒降到 2.1 秒，结果完全相同。
    normalized_original = normalize_text(original)
    unchanged = current == original
    normalized_current = normalized_original if unchanged else normalize_text(current)
    original_shingles = shingle_hashes(original, normalized=normalized_original)
    fp = {
        "v": FINGERPRINT_VERSION,
        "sha256": sha256,
        "norm_orig": text_digest(original, normalized=normalized_original),
        "norm_cur": text_digest(current, normalized=normalized_current),
        "chars": len(normalized_original),
        "title": title_of(paragraphs),
        "name_norm": normalize_name(filename),
        "sh_orig": original_shingles,
        "sh_cur": original_shingles if unchanged else shingle_hashes(current, normalized=normalized_current),
    }
    return fp


def fingerprint_path(session_dir: str) -> str:
    return os.path.join(session_dir, FINGERPRINT_FILE)


def load_fingerprint(session_dir: str) -> Optional[Dict]:
    """读取已落盘的指纹；没有或损坏时返回 None（由调用方懒生成）。"""
    path = fingerprint_path(session_dir)
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    if isinstance(data, dict) and data.get("v") == FINGERPRINT_VERSION:
        return data
    return None


def save_fingerprint(session_dir: str, fingerprint: Dict) -> None:
    """原子写入指纹文件。失败不影响会话保存。"""
    path = fingerprint_path(session_dir)
    tmp_path = path + ".tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as handle:
            json.dump(fingerprint, handle, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp_path, path)
    except OSError:
        pass


def similarity_of(new: Dict, existing: Dict) -> float:
    """新文档与已有版本的相似度，返回 0~1 之间的数值。

    只有「原件字节完全相同」或「规范化正文完全相同」才返回 1.0（完全相同）。
    相似度无论多高都严格小于 1.0，避免仅因 Dice 接近 1 或四舍五入而被判为完全相同。
    正文为空的新文档不与任何版本匹配（空正文的哈希都相同，不能据此判定）。
    """
    # 正文为空时不参与比较：空正文的哈希彼此相同，不能据此判定为同一份文档。
    if not new.get("chars") or not existing.get("chars"):
        return 0.0
    new_digest = new.get("norm_orig")
    # 原件字节完全相同，即同一份文件（仅当原件哈希确实已计算时才成立）。
    if new.get("sha256") and new.get("sha256") == existing.get("sha256"):
        return 1.0
    # 规范化正文完全相同（文件格式或文件名不同但内容一致）。
    if new_digest in (existing.get("norm_orig"), existing.get("norm_cur")):
        return 1.0
    score = dice(new.get("sh_orig") or [], existing.get("sh_cur") or [])
    score = max(score, dice(new.get("sh_orig") or [], existing.get("sh_orig") or []))
    # 先保留 4 位小数，再限制在 0 ~ 0.9999：任何非完全相同的文本都不会得到 1.0。
    return max(0.0, min(0.9999, round(score, 4)))
