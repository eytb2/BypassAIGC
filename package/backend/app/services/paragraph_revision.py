"""Chinese paragraph revision. Coordinates refer to the unmodified Python string."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Iterable, Sequence


@dataclass(frozen=True)
class Edit:
    start: int
    end: int
    before: str
    after: str
    reason: str


@dataclass(frozen=True)
class Example:
    before: str
    after: str
    left: str
    right: str
    line: int


# A paragraph is the unit of input. Work in Python string offsets, never byte offsets.
BOUNDARY = re.compile(r"[。！？!?；;\n\t]+")
TOKEN = re.compile(
    r"《[^》]*》|“[^”]*”|‘[^’]*’|\"[^\"]*\"|「[^」]*」|『[^』]*』|"
    r"https?://[^\s。，；]+|\[[0-9,，\-– ]+\]|\$[^$\n]+\$|"
    r"[A-Za-z]+[A-Za-z0-9._-]*|[+-]?\d+(?:[.,]\d+)*(?:[%％‰])?|"
    r"[零〇一二两三四五六七八九十百千万亿]+(?=[轮次版项组步届个种条人支份年篇所重])|"
    r"上册|下册|上学期|下学期|不得|不可|不能|不再|并非|禁止|严禁|必须|可能|大约|至少|至多|"
    r"尚未|仅有|或许|一定|必然|全部|从未|没有|绝非|不|未|无|约"
)
HAN = re.compile(r"[\u3400-\u9fff]+")
CLAUSE_MARKS = "，,。；;：:！!?？"


def check_text(text: str, *, word_layout: bool = False) -> None:
    if not text.strip() or len(text) > 8000:
        raise ValueError("需要一段非空文字，单段最多 8000 字符")
    if any((unicodedata.category(c).startswith("C") or c in "\u2028\u2029")
           and not (word_layout and c in "\n\t") for c in text):
        raise ValueError("请使用无隐藏字符、无控制符的单段正文")
    for left, right in (("“", "”"), ("‘", "’"), ("《", "》"), ("「", "」"), ("『", "』"), ('"', '"')):
        if left == right:
            valid = text.count(left) % 2 == 0
        else:
            valid = re.sub(f"{left}[^{left}{right}]*{right}", "", text)
            valid = left not in valid and right not in valid
        if not valid:
            raise ValueError("请先检查未配对或嵌套的引号、书名号")


def signature(text: str, protected: Sequence[str]) -> tuple:
    """Check order of hard facts and counts of user-defined, possibly nested terms."""
    return tuple(TOKEN.findall(text)), tuple(text.count(word) for word in protected)


def _replacements(a: str, b: str):
    # A single common character can split a phrase (e.g. 构建 -> 建立
    # can be a delete + insert around 建).
    chunks = []
    for op, i, j, x, y in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        if chunks:
            s, e, u, v = chunks[-1]
            if i - e == 1 and HAN.fullmatch(a[e:i]) and (s == e or u == v or i == j or x == y):
                chunks[-1] = (s, j, u, y)
                continue
        chunks.append((i, j, x, y))
    for s, e, u, v in chunks:
        before, after = a[s:e], b[u:v]
        if (1 <= len(before) <= 5 and 1 <= len(after) <= 6 and
                HAN.fullmatch(before) and HAN.fullmatch(after)):
            yield s, e, u, v


def learn(pairs: Iterable[tuple[str, str]], protected: Sequence[str] = ()) -> list[Example]:
    """Collect short, context-bound changes. Never store or retrieve a whole paragraph."""
    examples = []
    for n, (a, b) in enumerate(pairs, 1):
        if n > 200:
            raise ValueError("一次最多使用 200 对示例")
        check_text(a)
        check_text(b)
        if max(len(a), len(b)) > 1500:
            raise ValueError(f"示例第 {n} 行过长，请按对应段落切分")
        blocked_a = _locked(a, protected)
        blocked_b = _locked(b, protected)
        for s, e, u, v in _replacements(a, b):
            if any(blocked_a[s:e]) or any(blocked_b[u:v]):
                continue
            if (s, e) == (0, len(a)) or (u, v) == (0, len(b)):
                continue
            # A verb replaced by only a preposition normally depends on a
            # second, distant edit. Never copy half of such a construction.
            if e - s > 1 and v - u == 1 and b[u:v] in "在从对把被由于和与的地得以":
                continue
            # Only context unchanged on BOTH sides of the example can serve
            # as an anchor. Otherwise two dependent substitutions can leak.
            left = _common(a[max(0, s-10):s][::-1], b[max(0, u-10):u][::-1])
            right = _common(a[e:e+10], b[v:v+10])
            if left + right >= 3:
                examples.append(Example(a[s:e], b[u:v], a[s-left:s], a[e:e+right], n))
    return examples


def _spans(text: str, protected: Sequence[str]):
    for m in TOKEN.finditer(text):
        yield m.span()
    for term in protected:
        if not term:
            raise ValueError("保护词不能为空")
        for m in re.finditer(r"(?=" + re.escape(term) + ")", text):
            yield m.start(), m.start()+len(term)


def _locked(text: str, protected: Sequence[str]) -> list[bool]:
    mask = [False] * len(text)
    for i, j in _spans(text, protected):
        mask[i:j] = [True] * (j-i)
    return mask


def _common(a: str, b: str) -> int:
    for i, (x, y) in enumerate(zip(a, b)):
        if x != y or x in CLAUSE_MARKS:
            return i
    return min(len(a), len(b))


def _transfer(text: str, examples: Sequence[Example]):
    # Ambiguity at equal context length is an instruction to abstain.
    choices = {}
    for ex in examples:
        for m in re.finditer(re.escape(ex.before), text):
            i, j = m.span()
            left = _common(text[max(0, i-10):i][::-1], ex.left[::-1])
            right = _common(text[j:j+10], ex.right)
            if left + right < (5 if len(ex.before) == 1 else 3):
                continue
            # Avoid matching part of another word on a weak one-sided anchor.
            if ex.before == "与":
                if ex.after not in ("和", "以及") or not i or text[i-1] in "参给授赋干予涉":
                    continue
            elif len(ex.before) == 1 and not (left and right):
                continue
            choices.setdefault((i, j), []).append((left + right, ex))
    for (i, j), pool in sorted(choices.items()):
        best = max(item[0] for item in pool)
        ties = [x for score, x in pool if score == best]
        if len({x.after for x in ties}) == 1:
            ex = ties[0]
            yield Edit(i, j, ex.before, ex.after, f"例句第 {ex.line} 行，左右共匹配 {best} 字符")


# Rules target syntactic surroundings, not a document ID, topic, or score.
# For each pattern, replace just (?P<edit>...), leaving context intact.
NUM = r"[一二两三四五六七八九十百\d]{1,6}"
CLAUSE = r"[^。！？!?；;，：\n]"
ITEM = r"[^。！？!?；;，：、\n]{1,24}"
LIST = rf"{ITEM}(?:、{ITEM}){{1,6}}"
HEADING = rf"^(?:第?{NUM}[章节、.]|[（(]{NUM}[）)])\s*"
START = r"(?:^|[，。；：\n])\s*"
RESEARCHER = r"(?:本研究|本文|我们|研究人员|研究者|课题组|项目组|调查组|研究团队)"
RULES = (
    # Headings retain their numbering and subject. Don't turn sentences into headings.
    ("说明案例内容", HEADING + r"(?:案例|课例|项目)(?P<edit>概述)$", "说明"),
    ("明确问题", HEADING + r"(?P<edit>解决的核心)(?=问题$)", "需要解决的主要"),
    ("说明具体帮助", r"为什么需要(?:[A-Za-z]{2,8}|技术|数据)(?P<edit>助力)$", "的帮助"),
    ("标题改用动词", r"(?P<edit>亟需(?P<topic>课堂提问|教学评价|教学设计|教学管理|课堂教学)转型)$",
     r"亟须改变\g<topic>方式"),
    ("说明材料来源", r"以《[^》\n]{1,60}》为(?P<edit>载体)(?=[，。；])", "基础"),
    ("引出多项问题", rf"(?:^|[，。；：])(?P<edit>针对)(?={LIST}等问题，(?:引入|利用|采用))", "对于"),
    ("连接并列问题的末项",
     rf"(?:针对|对于)(?!{CLAUSE}{{0,150}}以及){LIST}(?P<edit>、)(?={ITEM}等问题)", "以及"),
    ("说明采用的工具", rf"等问题，(?P<edit>引入)(?={CLAUSE}{{1,26}}(?:报告|量表|工具|数据))", "利用"),
    ("并列两类资料", r"(?:报告|记录|量表|问卷|数据|指标)(?P<edit>与)(?=(?:人工|现场|课堂|在线|实地)(?:观察|测量|调查|访谈))", "以及"),
    ("交代建立的体系", r"(?P<edit>构建)(?=“[^”]{1,40}”[^。；，]{0,8}(?:闭环|证据链|体系|机制))", "建立"),
    ("交代过程", rf"(?P<edit>历经)(?={NUM}(?:轮|年|次|个|期))", "经过"),
    ("归纳并列结果", rf"(?P<edit>提炼出)(?={CLAUSE}{{2,70}}(?:策略|措施|方法|做法))", "总结出"),
    ("策略的量词", rf"{NUM}(?P<edit>条)(?=[\u3400-\u9fff]{{1,8}}优化策略)", "种"),
    ("展开改进内容", rf"{NUM}[条种][\u3400-\u9fff]{{1,8}}(?P<edit>优化策略)", "改进措施"),
    ("区分措施与实施过程",
     rf"，(?P<edit>凝练成)(?=“[^”]{{0,36}}(?P<work>教研|教学|研究|培训|评价|实验)”{NUM}步操作模式)",
     r"并将\g<work>过程概括为"),
    ("说明归纳结果", r"(?P<edit>凝练成)(?=“[^”]{1,40}”)", "概括为"),
    ("写清操作顺序", rf"{NUM}步(?P<edit>操作模式)(?=[。；，])", "工作程序"),
    ("报告前后数值", r"(?:由|从)\d+(?:\.\d+)?[%％](?P<edit>升至)(?=\d+(?:\.\d+)?[%％])", "提高到"),
    ("说明方式的变化", rf"(?P<edit>范式随之)(?=由{CLAUSE}{{1,16}}转入)", "方式"),
    ("对应起点和终点", rf"范式随之由{CLAUSE}{{1,16}}?(?P<edit>转入)(?={CLAUSE}{{1,16}}[。，；])", "转为"),
    ("将手段、动作和结果写清楚",
     r"，(?P<edit>形成(?P<attr>可复制|可推广|可复用)的(?P<tool>[A-Za-z]{2,12}|数字技术|信息技术)赋能"
     r"(?P<obj>[\u3400-\u9fff]{2,8}?)(?P<act>精准改进|持续改进|精准提升)路径)(?=。)",
     r"从而形成\g<attr>的\g<tool>辅助\g<obj>\g<act>方法"),
    ("交代具体环境", r"(?:^|[。；])(?P<edit>然而)(?=[\u3400-\u9fff]{2,8}(?:中|时))", "但是"),
    ("简化并列副词", r"(?P<edit>亦)(?=缺乏|需要|存在|能够|可见|发现)", "也"),
    ("保留否定语气", r"(?:做法|路径|方法|学生|教师|样本|方案|指标|小组)(?P<edit>均)(?=未|不|无)", "都"),
    ("分清两种做法", rf"{NUM}种(?P<edit>路径)(?=均未(?:达到|解决|改变|突破|带来))", "做法"),
    ("解释前后差异", r"(?P<edit>彼此印证)(?=[，。；])", "相互验证"),
    ("说明原因", r"(?:^|[。；，])要(?P<edit>洞悉成因)(?=，)", "查明原因"),
    ("说明必要条件", r"(?:^|[。；，])(?P<edit>须)(?=引入|考虑|保留|结合|分析|记录|明确)", "需要"),
    ("说明条件", rf"(?:^|[。；])(?P<edit>若)(?={CLAUSE}{{2,30}}，(?:则|极易|可能|就))", "如果"),
    ("保留可能性", r"，(?P<edit>极易)(?=造成|导致|引起|出现)", "很容易"),
)


# Keep conditions local. The same words in a title, a statistical finding or
# a quotation can have different meanings. Only the named span is editable.
RESEARCH_RULES = (
    ("介绍研究对象", r"本(?:案例|课例|研究|文|项目)(?P<edit>选取)(?!了)", "选择"),
    ("引出研究对象", START + r"(?:本研究|本文)(?P<edit>以(?P<obj>[\u3400-\u9fff]{2,18}?)为研究对象)(?=[，。；])",
     r"选择\g<obj>作为研究对象"),
    ("说明研究目的", r"(?:本研究|本文|本次调查|本次实验|本项目)(?P<edit>旨在)(?=分析|探究|探讨|解决|说明|考察|比较|评估)", "的目的是"),
    ("交代研究材料", r"(?:本文|本研究)(?P<edit>基于)(?=[^，。；]{1,20}(?:数据|记录|结果)[，。])", "依据"),
    ("说明研究过程", r"(?P<edit>采用了)(?=[^，。；]{1,12}(?:法|方法)[，。])", "使用了"),
    ("说明采用的方法", r"(?P<edit>运用)(?=问卷调查法|访谈法|文献分析法|案例分析法|观察法|统计软件)", "使用"),
    ("解释分析过程", r"(?P<edit>开展)(?=逻辑分析|对比分析|比较分析|实证研究|跟踪调查|系统分析)", "进行"),
    ("简化分析过程", START + RESEARCHER + r"?(?P<edit>(?:针对|对(?!照组|比实验|比试验|比分析|应))"
     r"(?P<obj>[\u3400-\u9fff]{2,16})进行了(?P<action>分析|比较|评估|调查|统计|整理))(?=[，。；])",
     r"\g<action>了\g<obj>"),
    ("报告调查发现", START + r"(?P<edit>调研显示)(?=[：，])", "调查表明"),
    ("报告实验发现", r"(?P<edit>实验结果表明)(?=[：，])", "实验结果显示"),
    ("交代结果来源", START + r"(?P<edit>(?P<source>研究结果|教学实践|调查结果|统计结果|监测数据|测试结果)表明)(?=[：，])",
     r"从\g<source>可以看出"),
    ("说明比较关系", START + r"(?P<edit>相较于(?P<obj>[\u3400-\u9fff]{2,12}))(?<!而言)(?=，)", r"与\g<obj>相比"),
    ("交代图表依据", rf"从(?:表|图){NUM}(?P<edit>可知)(?=[，：])", "可以看出"),
    ("说明变化过程", START + r"随着[^。！？，；：\n]{2,24}的(?P<edit>快速发展)(?=，)", "迅速发展"),
    ("说明处理步骤", START + RESEARCHER + r"?(?P<edit>通过)(?=[\u3400-\u9fff]{1,12}(?:模型|系统|平台|设备|工具|软件)实现了)", "借助"),
    ("说明观察范围", r"(?:调查|实验|研究|统计)(?P<edit>过程中)(?=，)", "期间"),
    ("展开具体内容", START + r"(?P<edit>具体而言)(?=，)", "具体来看"),
    ("引出总结", START + r"(?P<edit>综上所述)(?=，)", "综合以上分析"),
    ("引出后续研究", START + r"(?P<edit>未来研究)(?=可(?:以|从|考虑|进一步))", "今后的研究"),
    ("说明效果", r"(?P<edit>可有效提升)(?=(?:工作|生产|教学|运行|处理|学习|整体|通行)?效率)", "可以有效提高"),
    ("说明存在的限制", r"(?P<edit>存在一定局限性)(?=[，。；])", "存在一定的局限"),
    ("说明需要完成的工作", r"(?P<edit>尚需)(?=进一步(?:研究|分析|核实|验证|完善))", "还需要"),
    ("交代研究依据", r"(?:^|[。；])(?P<edit>由此可见)(?=，)", "由此可以看出"),
    ("说明推论依据", r"(?P<edit>由此可知)(?=，)", "据此可以判断"),
    ("指出条件", r"(?P<edit>在此基础之上)(?=，)", "在此基础上"),
    ("说明后果", r"，(?P<edit>由此)(?=削弱了|降低了|增加了|减少了|提高了)", "从而"),
    ("提出研究问题", rf"(?P<edit>据此就)(?=“如何[^”]{{1,60}}”开展(?:多|{NUM})轮)", "围绕"),
    ("说明研究活动", rf"据此就“如何[^”]{{1,60}}”(?P<edit>开展)(?=(?:多|{NUM})轮)", "这一问题，进行"),
    ("介绍研究情境", r"”(?P<edit>微场景中使)(?=[A-Za-z\u3400-\u9fff])", "微场景中，让"),
    ("说明工作困难", r"(?P<edit>(?P<act>教学|教研|研究|管理|实践)层面的困境由此生成)", r"给\g<act>工作带来了困难"),
    ("解释原因", r"(?:^|[。；])(?P<edit>成因既无法被精准定位)(?=，[^。；]{1,12}便)", "如果无法精准找出原因"),
    ("描述持续状态", r"(?P<edit>便长期停留于)", "就一直停留在"),
    ("说明阶段", r"停留于“[^”]{2,20}”(?P<edit>的状态)(?=。)", "的阶段"),
    ("说明依据", r"(?P<edit>无从提供数据佐证)", "无法提供相应的数据支持"),
    ("补足研究动作", rf"围绕“[^”]{{2,70}}”(?P<edit>(?:多|{NUM})轮)(?=循证磨课|课堂观察|教学实验|跟踪调查)", r"开展\g<edit>"),
    ("说明材料用途", rf"以[\u3400-\u9fff]{{1,10}}版{NUM}年级[上下]册《[^》\n]{{1,60}}》为(?P<edit>载体)(?=[，。；])", "基础"),
    ("明确工具和用途", r"探索(?P<edit>(?P<tool>AI|数字技术|信息技术)赋能(?P<obj>课堂|教学|管理|评价)精准改进的可复制路径)",
     r"借助\g<tool>精准改进\g<obj>的可复制方法"),
    ("总结研究成果", r"(?P<edit>凝练(?P<tool>AI|数字技术|信息技术)赋能(?P<obj>课堂|教学|管理|评价)精准改进的可复制路径)",
     r"总结出利用\g<tool>精准改进\g<obj>的可复制方法"),
    ("说明范围", r"(?P<edit>涵盖了)(?=[^，。；]{1,24}、)", "包括"),
    ("报告前后数值", r"(?:由|从)\d+(?:\.\d+)?[%％](?P<edit>降至)(?=\d+(?:\.\d+)?[%％])", "下降到"),
    ("说明必要性", r"(?P<edit>有必要对)(?=[^，。；]{1,16}进行)", "需要对"),
    ("说明影响", r"(?P<edit>起到了)(?=重要作用|关键作用|积极作用)", "发挥了"),
    ("简化转折", r"(?:^|[。；])(?P<edit>尽管如此)(?=，)", "即便如此"),
    ("说明面临的问题", r"(?P<edit>仍面临着)(?=[^，。；]{1,24}(?:问题|挑战|困难))", "仍然面临"),
    ("说明后续工作", r"(?P<edit>有待进一步)(?=研究|分析|验证|完善|探讨)", "还需要进一步"),
)

EDUCATION_RULES = (
    ("说明教学活动", r"》(?P<edit>强调以有效(?P<act>提问|反馈|评价)激发)(?=主动思考|学习兴趣|学习动机)",
     r"强调通过有效的\g<act>来激发学生"),
    ("使用常用动词", r"(?P<edit>培育)(?=推理意识|创新意识|问题意识|应用意识)", "培养"),
    ("说明概括过程", r"(?P<edit>从具体(?P<subject>数学|物理|化学)现象抽象)(?=一般规律)", r"从具体\g<subject>现象中概括出"),
    ("说明学习活动", r"(?:小学|初中|高中)阶段(?P<edit>需重点发展归纳与)(?=演绎推理)", "应当着重引导学生进行归纳和"),
    ("交代实践场景", r"然而(?P<edit>教学实践中的)(?=课堂(?:提问|评价|讨论)多)", "在教学实践中，"),
    ("交代生活情境", r"课堂(?:提问|评价|讨论)(?P<edit>多情境脱离生活)", "往往脱离实际生活"),
    ("说明层次", r"(?P<edit>层次梯度不清)(?=[、，。；])", "层次不分明"),
    ("说明类型", r"(?P<edit>类型配置单一)(?=[、，。；])", "类型比较单调"),
    ("说明追问的深度", r"缺乏(?P<edit>深度)(?=追问)", "深入"),
    ("说明思维活动", r"学生的[^，。；]{1,8}，(?P<edit>中断了(?P<act>推理|思考|探究)过程的连续性)", r"打断了学生的\g<act>过程"),
    ("交代个体差异", r"(?P<edit>并使(?P<obj>个体|学生)(?P<kind>认知|学习)差异难以获得回应)", r"使得\g<obj>\g<kind>差异难以得到回应"),
    ("展开观察方式", r"(?P<edit>(?P<a>[\u3400-\u9fff]{2,4}式记录)与(?P<b>[\u3400-\u9fff]{2,4}式点评)长期主导传统(?P<act>听评课|评课))",
     r"\g<a>和\g<b>长期主导着传统的\g<act>"),
    ("说明课堂现象", r"教师(?P<edit>虽能察觉课堂问题繁多)(?=，却)", "能够发现课堂上存在的许多问题"),
    ("明确判断对象", r"却(?P<edit>难以指明具体失当之处)", "很难指出具体哪里失当"),
    ("说明参与情况", r"(?P<edit>虽可感知(?P<obj>学生|教师|家长)参与热度)(?=，却)", r"能够感受到\g<obj>参与的积极性"),
    ("交代内容归属", r"》(?P<edit>系)(?=[\u3400-\u9fff]{1,6}版)", "属于"),
    ("补充结构助词", r"(?:上册|下册)(?P<edit>综合实践内容)", "的综合实践内容"),
    ("说明教学目标", r"(?P<edit>其教学指向(?P<type>单循环|双循环)赛制场次计算方法的建构)",
     r"其教学目的在于引导学生找出\g<type>赛制下比赛场次的计算方法"),
    ("交代探究过程", r"学生(?P<edit>循)(?=“从)", "按照"),
    ("写清步骤", r"”的(?P<edit>探究路径)(?=，)", "探究步骤"),
    ("说明归纳过程", r"(?P<edit>以归纳推理提炼)", "用归纳推理来概括"),
    ("说明两个量的关系", r"(?P<edit>(?P<a>人数|队数|时间|速度|路程|质量)与(?P<b>场次|次数|时间|速度|路程|体积)的内在规律)",
     r"\g<a>和\g<b>之间的内在规律"),
    ("说明演绎过程", r"(?P<edit>以演绎推理澄明)", "用演绎推理阐明"),
    ("保留学科术语", r"”的(?P<edit>算理本质)(?=[。；])", "算理"),
    ("说明解题方法", r"学生(?P<edit>能用(?P<a>画图|枚举|连线)、(?P<b>列表|作图|归纳)法)(?=解决)",
     r"能够用\g<a>以及\g<b>的方法来"),
    ("说明问题类型", r"(?P<edit>简单)(?=组合问题|应用题|计算题)", "简单的"),
    ("区分两种表现", r"(?P<edit>但(?P<a>归纳|演绎)推理薄弱、(?P<b>演绎|归纳)推理意识不足)",
     r"但是\g<a>推理仍较薄弱，\g<b>推理意识不够强"),
    ("说明发现所需时间", r"(?P<edit>能快速)(?=发现规律|找到答案)", "能够很快"),
    ("对照学习情况", r"(?:优等生|优生)[^，。；]{1,20}，(?P<edit>学困生停留)", "而学困生仅仅停留"),
    ("说明学习差异", r"学困生停留在机械(?P<edit>(?P<act>画图|模仿|计算)层面，差异显著)(?=。)", r"\g<act>的阶段，差别很大"),
    ("连接条件与后果", r"若[^，。；]{1,12}缺乏针对性，(?P<edit>极易)(?=造成)", "就很容易"),
    ("说明可能后果", r"提问缺乏针对性，极易(?P<edit>造成思维断层或参与不均)(?=——|。)", "造成学生思维中断或者参与不均衡"),
    ("说明转变方向", r"——(?P<edit>(?P<act>提问|评价|教学)转型势在必行)", r"课堂\g<act>方式亟须改变"),
)


# Keep edits to the reporting language around observations. The recorded
# answers, metric names, directions, denominators and figure numbers stay put.
OBSERVATION_RULES = (
    ("说明步骤", rf"(?:每轮|每次|各轮)(?:磨课|实验|调查|观察|培训)(?P<edit>按)(?=“[^”]{{1,60}}”{NUM}步推进)", "按照"),
    ("说明观察依据", r"(?P<edit>从)(?=(?:指向性|准确性|完整性|连贯性|学生回答方式)[^，。；]{0,20}判断[^，。；]{1,14}是否)", "根据"),
    ("明确记录对象", r"(?P<edit>对(?P<group>抽样小组|实验组|对照组)分层记录)(?=学生在)", r"分层记录\g<group>中"),
    ("保留指标名称", r"记录[^。；]{1,32}的(?P<edit>参与度情况)(?=[，。；])", "参与度"),
    ("交代比照过程", rf"借助“[^”]{{1,48}}”（图{NUM}）(?P<edit>印证)(?=[^，。；]{{1,55}}是否)", "核对"),
    ("说明数据处理", r"(?:调查|研究|分析|样本|相关)数据(?P<edit>均作脱敏处理)(?=[，。；])", "均经过脱敏处理"),
    ("说明探索方式", r"(?P<edit>通过问题链引导)(?=学生从)", "用问题链引导"),
    ("说明方法之间的联系", r"(?P<edit>打通)(?=[^，。；]{2,18}的内在关联[，。；])", "理清"),
    ("说明应用情境", r"(?:将|把)(?:规律|方法|经验|知识)(?P<edit>迁移至)(?=“|其他|新的|不同)", "迁移到"),
    ("交代回顾方式", r"(?P<edit>以回顾性提问梳理)(?=推理过程|解题过程|学习过程)", "通过回顾性提问梳理"),
    ("交代展示顺序", r"(?P<edit>并同步呈现)(?=[\u3400-\u9fff]{1,8}法、)", "，同时展示"),
    ("明确观察来源", START + r"(?P<edit>(?P<source>观察量表|课堂记录|访谈记录|课后访谈|问卷结果)显示)(?=[：，])",
     r"从\g<source>可以看出"),
    ("交代学习基础", r"为(?:归纳推理|演绎推理|后续学习|进一步分析|后续研究)(?P<edit>铺垫基础)", "打下基础"),
    ("写清比例变化", r"占比(?P<edit>提升至)(?=\d+(?:\.\d+)?[%％])", "提高到"),
    ("保留比例下限", r"占比(?P<edit>高达)(?=\d+(?:\.\d+)?[%％]以上)", "在"),
    ("说明时长变化", r"(?:总时长|平均时长)(?P<edit>提升至)(?=\d+(?:\.\d+)?(?:小时|分钟|秒))", "增至"),
    ("对照前后数值", r"(?:由|从)\d+(?:\.\d+)?[%％](?P<edit>提升至)(?=\d+(?:\.\d+)?[%％])", "提高到"),
    ("说明活动顺序", r"学生能(?P<edit>有序探究)(?=[，。；])", "有条理地开展探究"),
    ("描述推理过程", r"能(?P<edit>自主关联(?P<left>列表|图形|数据|图像)与(?P<right>算式|公式|结果|图表))(?=[，。；])", r"自己找出\g<left>与\g<right>之间的联系"),
    ("明确参与程度", r"学生参与度(?P<edit>有所提升)(?=[，。；])", "有所提高"),
    ("说明教师回应", r"教师(?P<edit>仅回应)(?=“[^”]{1,20}”[，。；])", "仅回应了"),
    ("交代追问过程", r"学生回答后(?P<edit>跟进)(?=“[^”]{1,32}[？?]”)", "继续追问"),
    ("说明提问设计", r"(?P<edit>搭建)(?=“[^”]{1,20}型提问”)", "设计"),
    ("说明设计起点", r"(?P<edit>锚定(?P<base>真实生活情境|学生生活实际))(?=设计(?:主问题|任务|活动))", r"从\g<base>出发"),
    ("说明追问后的表现", START + r"(?P<edit>在此追问下)(?=，)", "经过这样的追问"),
    ("明确说明方式", r"能(?P<edit>清晰阐述)(?=自己的(?:推理|解题|设计|研究)思路)", "清楚地说明"),
    ("说明共同现象", r"(?:磨课|实验|调查|测试|观察)(?P<edit>均存在)(?=“[^”]{1,36}”[：，。；])", "都存在"),
    ("交代教学要求", r"(?:课堂提问|教学设计|课堂评价|作业设计)(?P<edit>需兼顾)(?=“[^”]{1,16}”与“)", "要同时考虑"),
    ("说明差异", r"未(?P<edit>适配)(?=(?:学生的?)?(?:认知|学习|个体)差异的问题)", "能适应"),
    ("说明提问分布", r"学生(?P<edit>被提问次数占比分别为)(?=\d+(?:\.\d+)?[%％]、\d)", "被提问的次数分别占"),
    ("补全状语", r"(?:教师|老师|学生|[A-Z]层次)(?:还|也)?能(?P<edit>针对性)(?=补充|提问|指导|反馈|调整)", "有针对性地"),
    ("说明分层教学安排", r"面向[A-Z]层次(?:学生)?，(?P<edit>确保基础推理参与)(?=[，。；])", "确保该层次的学生参与基础推理活动"),
    ("明确调整的时间", START + r"(?P<edit>修改后)(?=(?:课堂|观测|测试|调查)数据（图\d+）显示)", "调整后，"),
    ("说明设计依据", r"(?:设计|选取|选择)(?P<edit>适配)(?=不同层次学生(?:认知|学习)水平的)", "符合"),
    ("明确教研活动", r"(?:报告|数据|记录)让(?P<edit>教研研讨)(?=“)", "教研讨论"),
    ("说明研究结果", r"本(?:案例|课例|研究|项目)(?P<edit>沉淀出)(?=可(?:推广|复制|迁移|复用)的)", "总结出"),
    ("说明检验依据", r"(?P<edit>用同口径数据)(?=检验|验证|比较)", "用统计口径相同的数据"),
    ("简化研究用途", r"(?P<edit>仅作为教师研究使用)(?=[，。；])", "仅供教师研究使用"),
)


def _style(text: str):
    for reason, pattern, replacement in EDUCATION_RULES + RESEARCH_RULES + OBSERVATION_RULES + RULES:
        for m in re.finditer(pattern, text):
            i, j = m.span("edit")
            yield Edit(i, j, m["edit"], m.expand(replacement), reason)


def apply_edits(text: str, edits: Iterable[Edit]) -> str:
    """Render a source-ordered local plan for validation, review and publication."""
    out, start = [], 0
    for edit in edits:
        if not start <= edit.start < edit.end <= len(text) or text[edit.start:edit.end] != edit.before:
            raise ValueError("修改无法定位到原文")
        out.extend((text[start:edit.start], edit.after))
        start = edit.end
    return "".join(out) + text[start:]


def revise(text: str, examples: Sequence[Example] = (), protected: Sequence[str] = (),
           *, style: bool = True, word_layout: bool = False,
           extra: Sequence[Edit] = ()) -> tuple[str, list[Edit]]:
    """One pass over the original. Never feed an earlier substitution into a later rule."""
    check_text(text, word_layout=word_layout)
    frozen = list(_spans(text, protected))
    blocked = [False] * len(text)
    chosen = []
    for candidates in (_style(text) if style else (), _transfer(text, examples), extra):
        for edit in sorted(candidates, key=lambda x: (x.start-x.end, x.start)):
            i, j = edit.start, edit.end
            if any(blocked[i:j]) or edit.before == edit.after:
                continue
            if text[i:j] != edit.before or not 0 <= i < j <= len(text):
                raise ValueError("修改无法定位到原文")
            if BOUNDARY.search(edit.before) or BOUNDARY.search(edit.after):
                continue
            if any(i < b and j > a and (a < i or j < b) for a, b in frozen):
                continue
            if signature(edit.before, protected) != signature(edit.after, protected):
                continue
            blocked[i:j] = [True] * (j-i)
            chosen.append(edit)
    chosen.sort(key=lambda x: x.start)
    result = apply_edits(text, chosen)
    check_text(result, word_layout=word_layout)
    if signature(text, protected) != signature(result, protected) or BOUNDARY.findall(text) != BOUNDARY.findall(result):
        raise ValueError("候选改变了受保护内容或句界，已停止输出")
    return result, chosen
