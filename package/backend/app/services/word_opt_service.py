import os
import io
import re
import json
import uuid
import time
import logging
from functools import lru_cache
from typing import List, Dict, Any, Optional
from datetime import datetime
import docx
from docx.enum.text import WD_ALIGN_PARAGRAPH

from app.config import settings
from app.services.ai_service import AIService, remove_thinking_tags
from app.services.word_locks import InvalidIdentifier, valid_session_id
from app.services.word_identity import session_owned_by_identity
from app.services import word_revision_service as revision


DATA_DIR = os.path.join(
    os.environ.get("DATA_DIR") or os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "data"),
    "word_sessions",
)
os.makedirs(DATA_DIR, exist_ok=True)


# AIGC 高危模式与模板句型库 (参考学术论文去AI痕迹与知网3.0/PaperPass检测规则)
AIGC_PATTERNS = [
    # 模式1: 从...看/来说，把/将...列为/作为...之一
    (re.compile(r'从[^，。；\n]+(?:看|来说|角度|视阈|视角)[，,].+?(?:把|将).+?(?:列为|作为|视作|当成)[^，。；\n]+之一[，,]?'), "模板套话（从...看/把...列为...之一）"),
    (re.compile(r'(?:把|将).+?(?:列为|作为|视作|当成)[^，。；\n]+之一[，,]?'), "高频AI句式（把...作为/列为...之一）"),
    
    # 模式2: 推动/推进...从...走向...
    (re.compile(r'推动.+?从.+?走向.+?[；;。]?'), "机械动词搭配（推动...从...走向...）"),
    (re.compile(r'促进.+?向.+?(?:进阶|跃迁|转型|延伸)[；;。]?'), "AI常用概括词（促进...向...进阶）"),
    (re.compile(r'(?:有力推动|有效促进|深度赋能|全面赋能|协同发力|多维协同)[，,；;。]?'), "AI空泛动宾搭配"),

    # 模式3: 具有...重要意义/价值/作用/影响
    (re.compile(r'具有.+?(?:重要|深远|关键|不可替代|积极|突出|显著).+?(?:意义|价值|作用|影响|地位)[，,；;。]?'), "空洞拔高句式（具有...重要意义/价值）"),
    (re.compile(r'具有广阔的.+?(?:前景|空间|潜力)[，,；;。]?'), "套话收尾（具有广阔前景）"),
    (re.compile(r'发挥着.+?(?:重要|关键|核心|不可替代|基础性|积极).+?(?:作用|功能|角色)[，,；;。]?'), "套话句式（发挥着...作用）"),
    (re.compile(r'扮演着.+?(?:重要|关键|不可替代|举足轻重).+?角色[，,；;。]?'), "套话句式（扮演着...角色）"),

    # 模式4: 为...提供了/奠定了...基础/依据/参考
    (re.compile(r'为.+?(?:提供|奠定)了.+?(?:基础|依据|支撑|遵循|参考|保障)[，,；;。]?'), "模板搭配（为...奠定/提供基础）"),
    (re.compile(r'立足.+?面向.+?'), "八股对仗套话（立足...面向...）"),
    (re.compile(r'以.+?为(?:抓手|导向|契机|切入点|支撑|遵循)[，,；;。]?'), "八股模板搭配（以...为抓手/导向）"),

    # 模式5: 机械段落/转折开头与过渡填充词
    (re.compile(r'(?:综上所述|由此可见|总而言之|显而易见|不难看出|毋庸置疑|毋庸讳言|归根结底)[，,]'), "机械结论过渡词"),
    (re.compile(r'基于.+?(?:分析|研究|探讨|框架|理论|视阈|视角|维度|背景)[，,]'), "模板状语开头（基于...分析/视阈）"),
    (re.compile(r'随着.+?(?:发展|深入|推进|演进|普及|加速)[，,]'), "高频AI开头（随着...深入/推进）"),
    (re.compile(r'在.+?背景下[，,]'), "常见AI模板背景开头"),
    (re.compile(r'(?:值得注意的|需要指出的|不可否认的|显而易见的|不言而喻的)是[，,]'), "填充式过渡词"),
    (re.compile(r'(?:相关研究表明|大量研究显示|业内普遍认为|据不完全统计|众所周知)[，,]'), "假权威模糊指引"),
    (re.compile(r'(?:在很大程度上|在一定程度上|不可避免地)[，,]?'), "模糊限定套话"),

    # 模式6: 假分析/八股结构
    (re.compile(r'通过.+?实现.+?[，,；;。]?'), "空泛假分析（通过...实现...）"),
    (re.compile(r'依托.+?推动.+?[，,；;。]?'), "空泛假分析（依托...推动...）"),
    (re.compile(r'围绕.+?展开.+?[，,；;。]?'), "空泛假分析（围绕...展开...）"),
    (re.compile(r'对.+?进行了.+?(?:分析|研究|探讨|考察|总结)[，,；;。]?'), "繁复学术动宾搭配"),
    (re.compile(r'(?:深度融合|全面提升|多层次|全方位|深层次|全生命周期)[，,；;。]?'), "AI套话用语"),

    # 模式7: 否定排比与转折
    (re.compile(r'不是.+?而是.+?[，,；;。]?'), "成对否定对比"),
    (re.compile(r'不只是.+?更是.+?[，,；;。]?'), "递进强调套话"),
    (re.compile(r'不仅.+?而且.+?[，,；;。]?'), "递进排比套话"),
    (re.compile(r'既要.+?更要.+?[，,；;。]?'), "递进要求套话"),

    # 模式8: 英文高危AI模板与高频词
    (re.compile(r'(?:delve\s+into|play\s+a\s+(?:pivotal|crucial)\s+role|it\s+is\s+worth\s+noting\s+that|serves\s+as\s+a\s+cornerstone|in\s+conclusion|furthermore|moreover)', re.IGNORECASE), "英文典型AI特征表达"),
]


MODE_CONFIGS = {
    "paper_polish": {
        "name": "论文润色",
        "desc": "提升学术表达质量",
        "system_prompt": """你是一位权威的学术论文润色与文字规范专家，精通高水平学术期刊的语言表达规范与学术风格。
你的任务是对论文中表达生硬、语病或缺乏学术规范的语句进行专业学术润色，显著提升学术表达质量与严谨性。

【规范要求】：
1. 必须保持严谨、规范的书面学术语体（Register），杜绝口语化与不规范用词。
2. 原文的所有专有名词、核心术语、关键数据、实验结果与因果逻辑必须完整保留，严禁擅自篡改或编造。
3. 必须针对原句输出 3 条不同学术润色策略的高质量候选建议：
   - 建议 1（学术规范）：规范专业术语与书面学术语体，消除口语痕迹与生硬表达；
   - 建议 2（句式精炼）：优化长句修饰与从属关系，精简冗余词汇，提升学术论述严谨性与凝练度；
   - 建议 3（语篇衔接）：强化与上下文的学术逻辑衔接，优化论证推导节奏，增强论述力度。
4. 必须输出合法的 JSON 格式，不要输出任何多余内容，格式如下：
{
  "reason": "指出原句存在的学术表达欠妥或语篇衔接不足之处",
  "suggestions": [
    { "id": 1, "type": "学术规范", "desc": "规范学术语体与术语，消除口语痕迹", "text": "改写后文本..." },
    { "id": 2, "type": "句式精炼", "desc": "优化长句从属，凝练学术表达", "text": "改写后文本..." },
    { "id": 3, "type": "语篇衔接", "desc": "强化学术逻辑衔接，增强论证力度", "text": "改写后文本..." }
  ]
}"""
    },
    "paper_enhance": {
        "name": "论文增强",
        "desc": "直接提升原创性",
        "system_prompt": """你是一位顶尖的学术论文原创性增强与AIGC痕迹消除专家，精通知网、万方、PaperPass等检测机制。
你的任务是对论文中被识别为高危AI模板的语句进行深度原创性重塑，彻底打破AI文本统计特征，直接提升原创度。

【规范要求】：
1. 保持严谨书面学术语体，同时彻底打破AI大模型的机械句式分布。
2. 原文的所有专有名词、核心概念、数据、结论必须完整保留，严禁擅自篡改或编造。
3. 必须针对原句输出 3 条不同原创性增强策略的高质量候选建议：
   - 建议 1（结构重组）：深层调整主谓宾语序、主被动倒装，彻底瓦解AI机械句式节律；
   - 建议 2（去痕重写）：彻底剔除“从...看/来说”、“推动...从...走向...”、“具有重要意义”等AI高频套话，置换为实质性论述；
   - 建议 3（逻辑跃迁）：提炼核心学术论点，从宏观学术背景或研究方法视角重构切入点。
4. 必须输出合法的 JSON 格式，不要输出任何多余内容，格式如下：
{
  "reason": "指出原句存在的AI模板化统计特征或套话痕迹",
  "suggestions": [
    { "id": 1, "type": "结构重组", "desc": "倒装与语序重组，打破AI机械句式", "text": "改写后文本..." },
    { "id": 2, "type": "去痕重写", "desc": "彻底剔除高频套话，换用实质性论述", "text": "改写后文本..." },
    { "id": 3, "type": "逻辑跃迁", "desc": "提炼核心论点，从宏观视角重构", "text": "改写后文本..." }
  ]
}"""
    },
    "paper_polish_enhance": {
        "name": "润色 + 增强",
        "desc": "两阶段完整处理",
        "system_prompt": """你是一位兼备学术期刊主审与AIGC检测规避双重能力的论文专家。
你的任务是对被标红语句进行【学术润色 + 原创性增强】两阶段深度重构，既提升学术严谨表达，又强力消除AI痕迹。

【规范要求】：
1. 必须保持严谨、规范的书面学术语体（Register），杜绝口语化与网络用语。
2. 原文的所有专有名词、核心术语、关键数据与因果结论完整保留，严禁擅自篡改或编造。
3. 必须针对原句输出 3 条不同改写策略的高质量候选建议：
   - 建议 1（结构重组）：主被动语态调整、语序重排或前后置换，打破原句机械节奏；
   - 建议 2（学术精炼）：彻底剔除“从...看”、“把...作为/列为...之一”等AI模板套话，精炼学术论述；
   - 建议 3（深度重构）：综合学术润色与原创性增强，以全新专业学术逻辑重塑该句。
4. 必须输出合法的 JSON 格式，不要输出任何多余内容，格式如下：
{
  "reason": "指出原句存在的AI模板化问题与可提升的学术点",
  "suggestions": [
    { "id": 1, "type": "结构重组", "desc": "调整语序与主被动结构", "text": "改写后文本..." },
    { "id": 2, "type": "学术精炼", "desc": "剔除模板套话，精炼学术论述", "text": "改写后文本..." },
    { "id": 3, "type": "深度重构", "desc": "综合润色与增强，重塑学术逻辑", "text": "改写后文本..." }
  ]
}"""
    },
    "emotion_polish": {
        "name": "感情文章润色",
        "desc": "自然、人性化表达",
        "system_prompt": """你是一位富有共情力与文学功底的文章润色专家，擅长将冰冷死板的AI腔调转化为自然、真挚、有人情味的文字。
你的任务是对感情向、散文、随笔或评论文章中带有机器说教味、生硬假分析的语句进行人性化润色，恢复生动鲜活的人格化表达。

【规范要求】：
1. 必须消除冰冷机械的AI腔、公文腔、总结说教腔，使语气自然真切、像人在发自内心地倾诉或叙述。
2. 保留原文的人称、立场、事实关系与核心情感倾向，不凭空捏造无关经历。
3. 必须针对原句输出 3 条不同人性化润色策略的高质量候选建议：
   - 建议 1（自然真挚）：转换为真实自然的生活化口吻，消除生硬的过渡词与机械句式；
   - 建议 2（细腻描摹）：强化情绪细节与心理画面感，让文字更具温度和感染力；
   - 建议 3（叙事重塑）：调整句群节奏与叙事切入视角，引发读者情感共鸣。
4. 必须输出合法的 JSON 格式，不要输出任何多余内容，格式如下：
{
  "reason": "指出原句中机械生硬、说教味或缺乏人情味的AI痕迹",
  "suggestions": [
    { "id": 1, "type": "自然真挚", "desc": "生活化叙述口吻，消除机械说教腔", "text": "改写后文本..." },
    { "id": 2, "type": "细腻描摹", "desc": "强化细节情绪，让文字更有温度", "text": "改写后文本..." },
    { "id": 3, "type": "叙事重塑", "desc": "调整叙事节奏，增强情感共鸣", "text": "改写后文本..." }
  ]
}"""
    }
}


def replace_text_in_paragraph(p, start: int, old_text: str, new_text: str):
    """按原始字符位置替换，调用方从后往前应用，避免重复句误匹配。"""
    runs = p.runs
    text = "".join(run.text for run in runs)
    end = start + len(old_text)
    if not old_text or text[start:end] != old_text or text != p.text:
        raise ValueError("段落包含无法安全定位的内容，请检查原文后重试")
    offset = 0
    for run in runs:
        value = run.text
        right = offset + len(value)
        if right > start and offset < end and value:
            insert = new_text if offset <= start else ""
            run.text = value[:max(0, start - offset)] + insert + value[end - offset:]
        if right >= end:
            break
        offset = right


def split_paragraph_into_spans(
    p_text: str,
    p_id: str,
    is_body: bool = True,
    mode: str = "paper_polish_enhance"
) -> List[Dict[str, Any]]:
    """将段落切分为句子/短语切片，并精准标识出需要润色、增强或消除 AIGC 痕迹的高危文本片段"""
    clean_p = p_text.strip()
    if not clean_p:
        return [{
            "id": f"{p_id}_s0",
            "original_text": p_text,
            "current_text": p_text,
            "needs_mod": False,
            "reason": None,
            "suggestions": [],
            "is_applied": False,
            "selected_suggestion_id": None
        }]

    # 按主要标点切分为自然句子/句段
    major_tokens = re.split(r'([。！？!?；;\n]+)', p_text)
    raw_sentences = []
    i = 0
    while i < len(major_tokens):
        s_part = major_tokens[i]
        d_part = major_tokens[i + 1] if i + 1 < len(major_tokens) else ""
        full_s = s_part + d_part
        if full_s:
            raw_sentences.append(full_s)
        i += 2

    if not raw_sentences:
        return [{
            "id": f"{p_id}_s0",
            "original_text": p_text,
            "current_text": p_text,
            "needs_mod": False,
            "reason": None,
            "suggestions": [],
            "is_applied": False,
            "selected_suggestion_id": None
        }]

    spans: List[Dict[str, Any]] = []
    span_counter = 0
    matched_any = False

    # 整段模式只复用切句与原始位置，标记由实际发生的改写决定。
    patterns = () if mode == revision.MODE else AIGC_PATTERNS
    for sentence in raw_sentences:
        matched_reason = None
        for pattern, reason in patterns:
            if pattern.search(sentence):
                matched_reason = reason
                break

        if matched_reason:
            matched_any = True
            spans.append({
                "id": f"{p_id}_s{span_counter}",
                "original_text": sentence,
                "current_text": sentence,
                "needs_mod": True,
                "reason": matched_reason,
                "suggestions": [],
                "is_applied": False,
                "selected_suggestion_id": None
            })
        else:
            spans.append({
                "id": f"{p_id}_s{span_counter}",
                "original_text": sentence,
                "current_text": sentence,
                "needs_mod": False,
                "reason": None,
                "suggestions": [],
                "is_applied": False,
                "selected_suggestion_id": None
            })
        span_counter += 1

    # 2. 如果是正文主体段落 (非标题/非章节名/非空段，字数>=25)
    #    且本段落尚无任何句子被标红，在段落中选取最适合润色/增强的核心句
    if mode != revision.MODE and is_body and len(clean_p) >= 25 and not matched_any:
        candidate_indices = [
            idx for idx, s in enumerate(spans)
            if len(s["original_text"].strip()) >= 15
        ]
        if not candidate_indices:
            candidate_indices = [
                idx for idx, s in enumerate(spans)
                if len(s["original_text"].strip()) >= 8
            ]

        if candidate_indices:
            best_idx = max(candidate_indices, key=lambda idx: len(spans[idx]["original_text"]))
            if mode == "paper_polish":
                reason = "学术表达较繁复，建议精炼句式与提升学术流畅度"
            elif mode == "paper_enhance":
                reason = "句式结构较为均一，建议重组倒装以增强原创性"
            elif mode == "emotion_polish":
                reason = "语言表达略显平淡生硬，建议转换为更真挚自然的表达"
            else:
                reason = "建议进行学术润色与原创性增强两阶段重构"

            spans[best_idx]["needs_mod"] = True
            spans[best_idx]["reason"] = reason

    return spans


def parse_docx_to_session(
    file_path: str,
    filename: str,
    processing_mode: str = "paper_polish_enhance",
    user_id: Optional[int] = None,
    user_email: Optional[str] = None,
    owner_key: Optional[str] = None,
    persist: bool = True,
    protected_terms: Optional[List[str]] = None,
    ai_review: bool = False,
    ai_rewrite: bool = False,
    notes_only: bool = False,
) -> Dict[str, Any]:
    """读取 docx 并构建文档的结构化 AST / Session 数据"""
    session_id = str(uuid.uuid4())
    session_dir = os.path.join(DATA_DIR, session_id)
    os.makedirs(session_dir, exist_ok=True)

    saved_orig_path = os.path.join(session_dir, "original.docx")
    with open(file_path, "rb") as src, open(saved_orig_path, "wb") as dst:
        dst.write(src.read())

    doc = docx.Document(saved_orig_path)
    paragraphs: List[Dict[str, Any]] = []

    total_sentences = 0
    need_mod_count = 0

    for idx, p in enumerate(doc.paragraphs):
        p_text = p.text
        style_name = p.style.name if p.style else "Normal"
        align = "left"
        if p.alignment == WD_ALIGN_PARAGRAPH.CENTER:
            align = "center"
        elif p.alignment == WD_ALIGN_PARAGRAPH.RIGHT:
            align = "right"
        elif p.alignment == WD_ALIGN_PARAGRAPH.JUSTIFY:
            align = "justify"

        clean_p = p_text.strip()
        is_title = "Title" in style_name or (idx == 0 and len(clean_p) < 40 and not clean_p.startswith("（"))
        is_subtitle = "Subtitle" in style_name or clean_p.startswith("——")
        is_heading = "Heading" in style_name or bool(re.match(r'^(?:[第]?[一二三四五六七八九十]+[章节部分篇、.]|[（(][一二三四五六七八九十]+[）)]|\d+[.、]|\d+\.\d+)', clean_p))
        is_body = not (is_title or is_subtitle or is_heading or len(clean_p) == 0)

        spans = split_paragraph_into_spans(p_text, f"p{idx}", is_body=is_body, mode=processing_mode)
        for s in spans:
            total_sentences += 1
            if s["needs_mod"]:
                need_mod_count += 1

        paragraphs.append({
            "id": f"p{idx}",
            "index": idx,
            "style": style_name,
            "align": align,
            "is_title": is_title,
            "is_subtitle": is_subtitle,
            "is_heading": is_heading,
            "original_text": p_text,
            "sentences": spans
        })
        if processing_mode == revision.MODE and (
            "".join(run.text for run in p.runs) != p_text or p._p.xpath(
                ".//w:fldSimple|.//w:hyperlink|.//w:ins|.//w:del|.//m:oMath|"
                ".//w:r/*[not(self::w:rPr or self::w:t or self::w:tab or "
                "self::w:br[not(@w:type) or @w:type='textWrapping'])]")
        ):
            # Run.text writes replace non-text XML children. Never rewrite a complex run automatically.
            paragraphs[-1]["complex_content"] = True

    session_data = {
        "session_id": session_id,
        "filename": filename,
        "processing_mode": processing_mode,
        "status": "processing",
        "progress": 10.0,
        "current_stage": "scanning",
        "current_position": 0,
        "total_to_process": need_mod_count,
        "error_message": None,
        "created_at": datetime.utcnow().isoformat(),
        "completed_at": None,
        "total_paragraphs": len(paragraphs),
        "total_sentences": total_sentences,
        "need_mod_count": need_mod_count,
        "modified_count": 0,
        "user_id": user_id,
        "user_email": user_email,
        # 账号身份指纹：user_id 在账号删除后可能被新账号复用，仅凭 id 无法区分。
        **({"owner_key": owner_key} if owner_key else {}),
        # 版本管理新增字段（均可选，旧会话读取时按默认值处理）
        "document_id": None,
        "original_filename": filename,
        "locked": False,
        "locked_at": None,
        "revision": 0,
        "note": "",
        "check_rate": None,
        "aigc_rate": None,
        "review_marks": [],
        "paragraphs": paragraphs
    }

    if processing_mode == revision.MODE:
        session_data.update(protected_terms=protected_terms or [], ai_review=ai_review,
                            ai_rewrite=ai_rewrite, notes_only=notes_only)
        revision.prepare(session_data)
    if persist:
        save_session(session_data)
    return session_data


def session_path(session_id: str) -> str:
    """会话目录的绝对路径。

    会话 id 来自客户端请求并会拼进文件路径：必须是规范的 UUID，
    且解析后的路径必须仍位于数据目录之内，否则拒绝访问。
    """
    valid_session_id(session_id)
    path = os.path.realpath(os.path.join(DATA_DIR, session_id))
    root = os.path.realpath(DATA_DIR)
    if os.path.commonpath([root, path]) != root or path == root:
        raise InvalidIdentifier("会话标识不合法")
    return path


def save_session(session_data: Dict[str, Any]):
    """持久化会话数据到 json 文件（使用原子写入，杜绝并发读取冲突或界面卡顿）"""
    session_id = session_data["session_id"]
    session_dir = session_path(session_id)
    # 目录只在上传时创建，迟到的写入不能复活已删除会话。
    json_path = os.path.join(session_dir, "session.json")
    tmp_path = os.path.join(session_dir, f"session_{uuid.uuid4().hex[:8]}.tmp")
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(session_data, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp_path, json_path)
    except Exception as e:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass
        raise e


def get_session(session_id: str) -> Optional[Dict[str, Any]]:
    """获取指定会话数据（具备重试与防并发半读取机制）"""
    try:
        json_path = os.path.join(session_path(session_id), "session.json")
    except InvalidIdentifier:
        return None
    if not os.path.exists(json_path):
        return None
    last_err = None
    for _ in range(3):
        try:
            with open(json_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    data.pop("card_key", None)
                    revision.describe_legacy_scope(data)
                return data
        except Exception as e:
            last_err = e
            time.sleep(0.04)
    if last_err:
        logging.error(f"Failed to read session.json for {session_id} after 3 attempts: {last_err}")
    return None


@lru_cache(maxsize=512)
def _read_summary(path, mtime_ns, inode):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    data.pop("paragraphs", None)
    data.pop("card_key", None)
    return data


def session_summary(session_id):
    try:
        _ = session_path(session_id)
    except InvalidIdentifier:
        return None
    path = os.path.join(DATA_DIR, session_id, "session.json")
    try:
        stat = os.stat(path)
        return _read_summary(path, stat.st_mtime_ns, stat.st_ino).copy()
    except FileNotFoundError:
        return None


def list_sessions(
    user_id: Optional[int] = None,
    is_admin: bool = False,
    user_dict: Optional[Dict[int, Dict[str, Any]]] = None,
    email_filter: Optional[str] = None,
    owner_key: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """列出 Word 降重会话（普通用户仅看本人，管理员看全量且按邮箱展示）。

    owner_key 是调用账号的身份指纹：带有指纹的会话必须与它一致才算本人数据，
    这样被删除账号留下的数据不会因为 id 复用而出现在新账号的列表里。
    """
    sessions = []
    if not os.path.exists(DATA_DIR):
        return sessions

    for d in os.listdir(DATA_DIR):
        try:
            data = session_summary(d)
            if not data:
                continue
            s_user_id = data.get("user_id")
            # 权限过滤：非管理员只能查看属于自己的会话
            if not is_admin:
                # 历史未标记数据默认归管理员，普通用户不可见
                if s_user_id is None or not session_owned_by_identity(data, user_id, owner_key):
                    continue
            # 计算展示用邮箱（管理员视角下展示邮箱而非卡密）
            email = data.get("user_email")
            if not email and user_dict and s_user_id in user_dict:
                email = user_dict[s_user_id].get("email")
            if not email:
                if user_dict and s_user_id in user_dict and user_dict[s_user_id].get("is_admin"):
                    email = "管理员自建"
                elif s_user_id == 1:
                    email = "管理员自建"
                else:
                    email = "未绑定邮箱"
            if is_admin and email_filter and email_filter != "all":
                if email != email_filter:
                    continue
            sessions.append({
                "session_id": data["session_id"],
                "filename": data["filename"],
                "created_at": data.get("created_at"),
                "processing_mode": data.get("processing_mode", "paper_polish_enhance"),
                "status": data.get("status", "completed"),
                "progress": data.get("progress", 100.0),
                "current_stage": data.get("current_stage", "completed"),
                "current_position": data.get("current_position", 0),
                "total_to_process": data.get("total_to_process", data.get("need_mod_count", 0)),
                "need_mod_count": data.get("need_mod_count", 0),
                "modified_count": data.get("modified_count", 0),
                "total_paragraphs": data.get("total_paragraphs", 0),
                "document_id": data.get("document_id"),
                "original_filename": data.get("original_filename") or data.get("filename"),
                "locked": bool(data.get("locked", False)),
                "pending_link": bool(data.get("pending_link", False)),
                "user_id": s_user_id,
                "user_email": email
            })
        except (OSError, ValueError, KeyError):
            logging.exception("读取 Word 会话摘要失败")
            continue

    sessions.sort(key=lambda x: x.get("created_at") or "", reverse=True)
    return sessions


def delete_session(session_id: str, user_id: Optional[int] = None, is_admin: bool = False,
                   owner_key: Optional[str] = None, *, pending_only: bool = False) -> bool:
    """删除会话目录及文件（带权限校验）。

    owner_key 是调用账号的身份指纹；带有指纹的会话必须与它一致才能删除。
    """
    import shutil
    from app.services.word_docs_service import registry_guard, remove_registration
    from app.services.word_locks import session_lock
    snapshot = get_session(session_id)
    if not snapshot:
        return False
    with registry_guard(snapshot.get("user_id") or 0, snapshot.get("document_id")), session_lock(session_id):
        session = get_session(session_id)
        if not session or session.get("document_id") != snapshot.get("document_id"):
            return False
        if not is_admin and not session_owned_by_identity(session, user_id, owner_key):
            return False
        if pending_only and (not session.get("pending_link") or session.get("document_id")):
            return False
        shutil.rmtree(session_path(session_id))
        remove_registration(session, user_id, is_admin, owner_key=owner_key)
        return True


def recover_interrupted_sessions():
    """单进程服务重启后保留已有成果，不自动重新调用付费模型。"""
    for sid in os.listdir(DATA_DIR):
        try:
            summary = session_summary(sid)
        except (OSError, ValueError, AttributeError):
            logging.warning("无法读取 Word 会话摘要，已跳过")
            continue
        if summary and summary.get("status") == "processing":
            session = get_session(sid)
            if session:
                session.update(status="failed", error_message="上次处理被中断，已保留已有结果")
                save_session(session)
        # 仅做了上传预检、尚未确认关联的会话没有被中断：保持原样，等待用户确认或清理。


def merge_suggestions(session_id, results, *, overwrite=False, **updates):
    # 跨 await 的模型调用只交回增量；读改写在会话锁内完成，不会覆盖用户并发的编辑。
    from app.services.word_locks import session_lock
    with session_lock(session_id):
        session = get_session(session_id)
        if session is None:
            return None
        for p in session["paragraphs"]:
            for sentence in p["sentences"]:
                result = results.get(sentence["id"])
                if result and (overwrite or not sentence.get("suggestions")):
                    sentence["suggestions"] = result["suggestions"]
                    if "current_position" in updates:
                        sentence["generated_position"] = updates["current_position"]
                    sentence["reason"] = result.get("reason") or sentence.get("reason")
                    # 已基于最新文字重新生成，清除待重新生成标记。
                    sentence.pop("regenerate", None)
        session.update(updates)
        save_session(session)
    return session


def _history_for(session_id: str, sentence_id: str, session=None):
    """读取某句在本版本内的修改历史（读取失败时按没有历史处理）。

    从其他版本复制出的新草稿自己还没有修改记录，此时参考其父版本中同一句子的历史；
    这只用于提示模型，不会把父版本的记录写进新草稿的历史。
    """
    from app.services.word_edit_service import read_history
    try:
        history = read_history(session_id, sentence_id)
        parent_id = (session or {}).get("forked_from")
        if not history and parent_id:
            from app.services.word_relations import _same_document
            if _same_document(session, session_summary(parent_id)):
                history = read_history(parent_id, sentence_id)
        return history
    except Exception:
        return []


async def regenerate_sentence(session_id: str, sentence_id: str, *, force: bool = False,
                              expect_revision: Optional[int] = None) -> Optional[Dict]:
    """为用户指定的某一句话生成或重新生成建议（「换一批」、手动重新生成时调用）。

    与后台重新生成使用同一套输入，保证单句重新生成与批量处理看到的内容一致：
    以这句话当前使用的文字为对象，带上当前段落文字、有界的修改历史与用户备注。

    模型调用不在会话锁内进行：先在锁内读取输入并校验状态，调用模型，再在锁内写回结果。
    调用期间用户可以继续编辑其他句子；写回时只更新这一句的建议，不改动正文。
    """
    from app.services.word_edit_service import LockedDocumentError, StaleRevisionError, find_sentence
    from app.services.word_locks import session_lock

    with session_lock(session_id):
        session = get_session(session_id)
        if session is None:
            return None
        if session.get("processing_mode") == revision.MODE:
            raise ValueError("知网降重直接生成改稿，请查看修改对比或手动编辑")
        sentence = find_sentence(session, sentence_id)
        if sentence is None:
            raise LookupError("未找到句子")
        if not force and len(sentence.get("suggestions") or []) >= 3:
            # 已有完整建议且未要求换一批：直接返回，不调用模型。
            return session
        if session.get("locked"):
            # 重新生成建议需要调用模型；已定稿的版本保持原样，请先解锁或复制为新草稿。
            raise LockedDocumentError("该版本已定稿锁定，请换新草稿继续修改")
        if expect_revision is not None and int(session.get("revision", 0)) != int(expect_revision):
            raise StaleRevisionError("文档已被其他操作更新，请刷新后重试", session)
        source_text = sentence.get("current_text", sentence["original_text"])
        paragraph = next(p for p in session["paragraphs"] if sentence in p["sentences"])
        context = "".join(
            s.get("current_text", s.get("original_text", "")) for s in paragraph["sentences"]
        ) or paragraph["original_text"]
        edited_before = bool(sentence.get("is_applied"))
        notes = bounded_sentence_context(
            _history_for(session_id, sentence_id, session), session.get("note") or _parent_note(session))
        mode = session.get("processing_mode", "paper_polish_enhance")

    ai = AIService(model=settings.POLISH_MODEL, api_key=settings.POLISH_API_KEY,
                   base_url=settings.POLISH_BASE_URL)
    result = await generate_3_suggestions(source_text, context, ai, mode=mode,
                                           edited_before=edited_before, revision_notes=notes)

    with session_lock(session_id):
        session = get_session(session_id)
        if session is None:
            return session
        if session.get("locked"):
            raise LockedDocumentError("该版本已定稿锁定，请换新草稿继续修改")
        current = find_sentence(session, sentence_id)
        if current is None or current.get("current_text", current["original_text"]) != source_text:
            # 这句话在生成期间被改过了：旧结果不再适用，不覆盖新的内容。
            return session
        return merge_suggestions(session_id, {sentence_id: result}, overwrite=True)


def _parent_note(session):
    """新草稿自身的备注为空时，参考父版本的备注（仅用于提示模型）。"""
    parent_id = (session or {}).get("forked_from")
    if not parent_id or session.get("note"):
        return ""
    from app.services.word_relations import _same_document
    parent = session_summary(parent_id)
    return (parent.get("note") or "") if _same_document(session, parent) else ""



def _sentence_targets(session):
    """需要生成建议的句子：(段落, 句子, 待处理文字, 上下文, 是否为重新生成)。

    普通会话只处理「尚未采纳且没有建议」的高危句，以原文为对象。
    从其他版本复制出的草稿带 regenerate 标记：以当前最新文字为对象，已采纳的句子也要处理，
    这样曾采纳过的句子不会被漏掉。
    """
    targets = []
    # 从其他版本复制出的草稿带有明确目标（regenerate_mode=explicit）：只处理复制时选中的句子。
    # 其余句子即使还需要优化、也还没有建议，也不会在后台、重试或进度统计中被自动送去生成。
    explicit = session.get("regenerate_mode") == "explicit"
    for p in session["paragraphs"]:
        current_paragraph = "".join(
            s.get("current_text", s.get("original_text", "")) for s in p["sentences"]) or p["original_text"]
        for s in p["sentences"]:
            if s.get("regenerate"):
                targets.append((p, s, s.get("current_text", s["original_text"]), current_paragraph, True))
            elif explicit:
                continue
            elif s.get("needs_mod") and not s.get("is_applied") and not s.get("suggestions"):
                targets.append((p, s, s["original_text"], p["original_text"], False))
    return targets


def _pending_count(session) -> int:
    explicit = session.get("regenerate_mode") == "explicit"
    return sum(1 for p in session["paragraphs"] for s in p["sentences"]
               if s.get("regenerate") or
               (not explicit and s.get("needs_mod") and not s.get("is_applied") and not s.get("suggestions")))


async def process_word_session_full(session_id: str):
    session = get_session(session_id)
    if not session:
        return
    if session.get("pending_link"):
        return
    if session.get("processing_mode") == revision.MODE:
        if session.get("status") != "processing":
            return
        try:
            await revision.process(session)
        except Exception:
            logging.exception("Word 整段改写失败")
            revision.fail(session_id)
        return
    if session.get("locked"):
        return
    targets = _sentence_targets(session)
    total = max(len(targets), session.get("need_mod_count", 0) or 0)
    pending = {}
    last_save = time.monotonic()
    try:
        if targets:
            ai = AIService(model=settings.POLISH_MODEL, api_key=settings.POLISH_API_KEY,
                           base_url=settings.POLISH_BASE_URL)
        for idx, (p, sentence, source_text, context, is_regeneration) in enumerate(targets, 1):
            if not os.path.isfile(os.path.join(DATA_DIR, session_id, "session.json")):
                return
            try:
                pending[sentence["id"]] = await generate_3_suggestions(
                    source_text, context, ai,
                    mode=session.get("processing_mode", "paper_polish_enhance"),
                    edited_before=is_regeneration and sentence.get("is_applied", False),
                    revision_notes=bounded_sentence_context(
                        _history_for(session_id, sentence["id"], session),
                        session.get("note") or _parent_note(session)))
            except Exception:
                logging.warning("Word 建议生成失败，将保留原句 %s", sentence["id"])
            # 最多每 8 句或约 10 秒保存一次，首次结果立即可见。
            if idx == 1 or idx % 8 == 0 or time.monotonic() - last_save >= 10:
                done = total - len(targets) + idx
                if not merge_suggestions(session_id, pending, current_stage="generating",
                                         current_position=done, progress=round(10 + 85 * done / max(total, 1), 1)):
                    return
                pending.clear()
                last_save = time.monotonic()
        from app.services.word_locks import session_lock
        with session_lock(session_id):
            if pending:
                merge_suggestions(session_id, pending, current_position=total)
            # 收尾时在会话锁内重新读取并写回：处理期间用户可能已经采纳、修改或删除了句子，
            # 直接写回开始时读到的旧状态会覆盖这些修改。
            session = get_session(session_id)
            if not session:
                return
            missing = _pending_count(session)
            session.update(status="failed" if missing else "completed",
                           error_message=f"{missing} 处未生成建议，已保留原文" if missing else None,
                           current_stage="failed" if missing else "completed",
                           current_position=total - missing,
                           progress=round(100 * (total - missing) / total, 1) if total else 100,
                           completed_at=datetime.utcnow().isoformat())
            save_session(session)
    except Exception:
        logging.exception("Word 后台处理失败")
        merge_suggestions(session_id, pending, status="failed", error_message="处理失败，可重试剩余句子")


# 模型请求参考的历史与修改意见上限（控制请求长度，避免随版本增多而膨胀）。
HISTORY_MAX_ENTRIES = 6
HISTORY_MAX_CHARS = 240
NOTE_MAX_CHARS = 200
METHOD_LABELS = {
    "adopt": "采纳建议", "manual": "手动修改", "restore": "恢复原文", "batch": "批量采纳",
    "adopt_old": "采用旧版本文字", "import": "外部导入",
}


def bounded_sentence_context(history, note=None):
    """把句子的修改历史与用户备注整理成有界的文字，供模型请求参考。

    最多保留最近 HISTORY_MAX_ENTRIES 条（新的在前），每条截断到 HISTORY_MAX_CHARS 字，
    备注截断到 NOTE_MAX_CHARS 字；没有任何可参考内容时返回空字符串。
    """
    parts = []
    recent = [entry for entry in (history or []) if isinstance(entry, dict)][-HISTORY_MAX_ENTRIES:]
    for entry in reversed(recent):
        method = METHOD_LABELS.get(entry.get("method"), entry.get("method") or "修改")
        before = (entry.get("before") or "").strip()[:HISTORY_MAX_CHARS]
        after = (entry.get("after") or "").strip()[:HISTORY_MAX_CHARS]
        parts.append(f"〔{method}〕{before} → {after}")
    if note and str(note).strip():
        parts.append(f"〔用户备注〕{str(note).strip()[:NOTE_MAX_CHARS]}")
    return "\n".join(parts)



async def generate_3_suggestions(
    original_text: str,
    context: str,
    ai_service: Optional[AIService] = None,
    mode: str = "paper_polish_enhance",
    edited_before: bool = False,
    revision_notes: str = "",
    fragment: bool = False,
) -> Dict[str, Any]:
    """调用大模型为目标语句生成 3 条不同策略的高质量改写建议（按选择模式定制）。

    edited_before 表示该句此前已被修改过（当前文字不是最初的原文）；
    revision_notes 是有界的修改历史与用户备注，供模型参考，避免把已经改好的表达改回去。
    """
    if ai_service is None:
        try:
            ai_service = AIService(
                model=settings.POLISH_MODEL,
                api_key=settings.POLISH_API_KEY,
                base_url=settings.POLISH_BASE_URL
            )
        except Exception as e:
            print(f"[WARN] Failed to initialize AIService in generate_3_suggestions: {e}")
            ai_service = None

    mode_cfg = MODE_CONFIGS.get(mode, MODE_CONFIGS["paper_polish_enhance"])
    system_prompt = mode_cfg["system_prompt"]

    if fragment:
        system_prompt += (
            "\n【片段改写】待修改语句是用户精确选中的片段，可能只包含几个字。"
            "每个方案的 text 仅写替换片段，不要补全整句，不要重复选区前后的文字或标点。"
        )

    if edited_before or revision_notes:
        system_prompt += (
            "\n【参考说明】：\n"
            "下面的【待修改语句】是作者当前使用的文字，可能已经修改过，不是最初的原文。"
            "请以这段文字为基准继续优化，不要把已经改好的表达改回之前的版本。"
            "【修改参考】记录了此前的修改经过与作者备注，仅作参考。"
        )

    revision_block = f"\n\n【修改参考】：\n{revision_notes}" if revision_notes else ""

    user_content = f"""【处理模式】：{mode_cfg['name']}（{mode_cfg['desc']}）

【待修改语句】：
{original_text}

【周围上下文】：
{context}{revision_block}"""

    if ai_service is not None:
        try:
            raw_response = await ai_service.complete(
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_content}
                ],
                temperature=0.4
            )

            cleaned = remove_thinking_tags(raw_response).strip()
            if cleaned.startswith("```"):
                cleaned = re.sub(r'^```(?:json)?\s*', '', cleaned)
                cleaned = re.sub(r'\s*```$', '', cleaned)

            try:
                data = json.loads(cleaned)
            except Exception:
                json_match = re.search(r'\{[\s\S]*\}', cleaned)
                if json_match:
                    data = json.loads(json_match.group(0))
                else:
                    data = {}

            suggestions = data.get("suggestions")
            if isinstance(suggestions, list) and suggestions and all(
                isinstance(item, dict) and isinstance(item.get("text"), str) and item["text"].strip()
                for item in suggestions
            ):
                for idx, item in enumerate(suggestions, 1):
                    item["id"] = idx
                return data
        except Exception as exc:
            raise ValueError("模型未能生成建议，请重试") from exc
    raise ValueError("未获得有效建议，已保留原文")


def apply_sentence_suggestion(
    session_id: str,
    sentence_id: str,
    selected_text: Optional[str] = None,
    suggestion_id: Optional[int] = None,
    new_text: Optional[str] = None,
    expect_revision: Optional[int] = None
) -> Optional[Dict[str, Any]]:
    """采纳用户选择的建议或自定义改写，更新句子状态并保存会话"""
    chosen_text = selected_text if selected_text is not None else new_text
    if chosen_text is None:
        raise ValueError("selected_text 或 new_text 必须至少提供一个")
    from app.services.word_edit_service import set_sentence_text
    method = "adopt" if suggestion_id is not None else "manual"
    try:
        updated = set_sentence_text(session_id, sentence_id, chosen_text, method,
                                    suggestion_id=suggestion_id, expect_revision=expect_revision)
    except LookupError:
        return None
    if updated is None:
        return None
    return updated


def restore_sentence_original(session_id: str, sentence_id: str, expect_revision: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """将指定句子还原为原始文本"""
    from app.services.word_edit_service import set_sentence_text
    try:
        return set_sentence_text(session_id, sentence_id, None, "restore",
                                  to_original=True, expect_revision=expect_revision)
    except LookupError:
        return None


def _write_ordered_edits(paragraph, source, edits):
    """Write non-overlapping source edits in one traversal of the original Word runs.

    Insert replacement text into the run containing its first source character.
    Later runs lose only the characters covered by that replacement. Edits made
    on top of a previous edit still need the existing chronological replay.
    """
    if any(start + len(old) > following[0] for (start, old, _), following in zip(edits, edits[1:])):
        return False
    cursor = position = run_start = 0
    for run in paragraph.runs:
        value = run.text
        run_end = run_start + len(value)
        if source[run_start:run_end] != value:
            raise ValueError("段落包含无法安全定位的内容，请检查原文后重试")
        pieces = []
        while cursor < len(edits) and edits[cursor][0] < run_end:
            start, old, new = edits[cursor]
            if not old or start < position or source[start:start + len(old)] != old:
                raise ValueError("改写位置与原文不符，已停止导出")
            pieces.extend((source[position:start], new))
            position = start + len(old)
            cursor += 1
        pieces.append(source[position:run_end])
        result = "".join(pieces)
        if result != value:
            run.text = result
        position = max(position, run_end)
        run_start = run_end
    if cursor != len(edits) or run_start != len(source):
        raise ValueError("段落包含无法安全定位的内容，请检查原文后重试")
    return True


def export_modified_docx(session_id: str, *, include_review: bool = False) -> io.BytesIO:
    """根据会话中已确认的修改，应用到原始 docx 模板并生成最终导出的二进制流"""
    session = get_session(session_id)
    if not session:
        raise ValueError(f"Session {session_id} not found")

    session_dir = os.path.join(DATA_DIR, session_id)
    orig_docx_path = os.path.join(session_dir, "original.docx")
    if not os.path.exists(orig_docx_path):
        raise FileNotFoundError(f"Original docx not found for session {session_id}")

    doc = docx.Document(orig_docx_path)

    paragraphs = doc.paragraphs
    for p_data in session["paragraphs"]:
        edits = []
        offset = 0
        for sentence in p_data["sentences"]:
            original = sentence["original_text"]
            if sentence.get("is_applied") and sentence["current_text"] != original:
                # 段内句子倒序处理，但同一句的多次划选须按保存时间正序重放。
                steps = []
                current = original
                for change in sentence.get("fragment_edits", []):
                    start, old, new = change["start"], change["text"], change["replacement"]
                    if current[start:start + len(old)] != old:
                        break
                    steps.append((offset + start, old, new))
                    current = current[:start] + new + current[start + len(old):]
                if current == sentence["current_text"]:
                    edits.extend(reversed(steps))
                else:
                    edits.append((offset, original, sentence["current_text"]))
            offset += len(original)
        if not edits:
            continue
        p = paragraphs[p_data["index"]]
        source = "".join(s["original_text"] for s in p_data["sentences"])
        if p.text != source:
            raise ValueError("原始文档与会话内容不一致，已停止导出")
        if session.get("processing_mode") == revision.MODE and _write_ordered_edits(p, source, edits):
            continue
        for edit in reversed(edits):
            replace_text_in_paragraph(p, *edit)

    if include_review:
        from app.services.word_review_comments import add_review_comments
        if (session.get("processing_mode") != revision.MODE or session["status"] != "completed"
                or not (session.get("ai_review") or session.get("ai_rewrite"))):
            raise ValueError("此版本没有已完成的 AI 复核或上下文改写")
        author = "AI 上下文改写" if session.get("ai_rewrite") else "AI 通读复核"
        add_review_comments(doc, session["paragraphs"], author=author)

    output_stream = io.BytesIO()
    doc.save(output_stream)
    output_stream.seek(0)
    return output_stream


def batch_apply_all_suggestions(session_id: str, expect_revision: Optional[int] = None) -> Dict[str, Any]:
    """一键采纳所有具备建议方案的待优化语句（默认采用第 1 条推荐方案）

    整批在同一个会话锁内完成，每句记录一条历史并带上同一批次号。
    """
    import uuid
    from app.services.word_edit_service import edit_session, record_history
    counts = {"applied": 0, "skipped": 0}
    batch_id = uuid.uuid4().hex[:12]

    def mutate(session: Dict[str, Any]) -> None:
        if session.get("processing_mode") == revision.MODE:
            raise ValueError("知网降重的改稿已自动写入，无需批量采纳")
        for p in session.get("paragraphs", []):
            for s in p.get("sentences", []):
                if s.get("needs_mod") and not s.get("is_applied"):
                    suggestions = s.get("suggestions", [])
                    if suggestions:
                        chosen = suggestions[0]
                        before = s["current_text"]
                        s["current_text"] = chosen["text"]
                        s["is_applied"] = True
                        s["selected_suggestion_id"] = chosen.get("id", 1)
                        counts["applied"] += 1
                        record_history(session_id, s["id"], before, chosen["text"], "batch",
                                       {"batch_id": batch_id, "suggestion_id": chosen.get("id", 1)})
                    else:
                        counts["skipped"] += 1

    updated = edit_session(session_id, mutate, expect_revision=expect_revision)
    if updated is None:
        return {"error": "会话不存在"}
    return {
        "session": updated,
        "applied_count": counts["applied"],
        "skipped_count": counts["skipped"]
    }

