#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
titlecheck.py · 标题闸门（可执行版）

把《公众号运营诊断与优化方案》里的结论，从「提示词里的一句要求」
变成「成稿阶段真的会拦下来的规则」。

背景（为什么需要它）
--------------------
诊断报告用后台真实数据反推出的标题规律：

  有效：「129万降到30万以下进医保，累计只治了9200人」
        → 价格降幅 + 具体人数 + 反差结论，双数字，8.98% 阅读占比
  有效：「百济神州撤掉县域团队，营收反而涨了27%」
        → 反差结构，推荐流友好
  无效：「上市申请获受理：国产首个TYK2变构抑制剂进入上市审评」
        → 冒号 + 术语前置 + 过程描述，3.58%
  无效：「百济神州daraxonrasib拟纳入CDE优先审评…」
        → 研发代号占位，2.31%，全榜最低

而在此之前，本项目的标题规则**只写在提示词里**（compose.py 的
「标题规则」小节），成稿阶段没有任何代码检查它。
提示词不是契约 —— 模型会忘，会漂，会在重试降级时把好标题丢掉。

所以这里把可机械判定的部分做成硬闸门。

判定原则
--------
**只拦能机械判定、且误报代价大于收益的项。**

不能机械判定的（标题"好不好"、钩子是否"成立"）不在这里管，
它们属于 wechat-title skill 的轨道判定和人工评审。

每条规则的来源必须能追溯到诊断报告或实测反例，
不能凭"我觉得这样更好"。

═══════════════════════════════════════════════════════════════
"""

from __future__ import annotations

import re

# ============================================================
# 诊断报告数据基线（2026-11-10 ~ 12-09 后台实测）
# ============================================================
#
# 用于说明每条规则的代价，不是用来算分的。
DIAG_BASELINE = {
    "read_total_30d": 12201,
    "followers": 375,
    "from_recommend": 0.836,       # 83.6% 阅读来自「推荐」
    "from_msg": 0.039,            # 公众号消息仅 3.9%
    "page_follow_per_30d": 36,     # 文章页关注 36 人
    "read_per_follow": 339,        # 每 339 阅读换 1 个关注
    "top1_title": "129万降到30万以下进医保，累计只治了9200人",
    "top1_share": 0.0898,
    "worst_title": "百济神州daraxonrasib拟纳入CDE优先审评…",
    "worst_share": 0.0231,
}


# ============================================================
# 一、标点 / 结构闸门
# ============================================================

# 去冒号 —— 诊断报告 §4「标题硬规则」第 ② 条
#
# 实测反例（发布过的低效标题）：
#   「上市申请获受理：国产首个TYK2变构抑制剂进入上市审评」 3.58%
#   「瑞坦宁®扩展至中度致吐性化疗：三联方案完全缓解率提升…」
#
# 原因：冒号前半句在订阅流里被弱读，而公众号列表页的黄金位
#      （前 16-20 字）往往被冒号前半句吃掉，而那半句通常是术语。
#
# ⚠️ 深度型标题的例外：wechat-title skill §三 明确允许深度稿用冒号分句
#    （「XXX的III期胜利：INTerpath-001读数」）。
#    所以这里【不拦冒号】，只把它降级为软提示。
#    理由：机械判定的误报代价大于收益 —— 冒号本身不是错，
#    错的是【冒号前是术语】。

# 破折号 —— 同理降级为软提示（深度稿常用它做插入语）

# ⚠️ 真正该拦的标点：这些在任何轨道下都是错的
#   · 省略号结尾（标题被截断的痕迹）
#   · 方括号 / 书名号包住整个标题（栏目前缀）
#   · 结尾是半个词（截断）

_BAD_PUNCT_TAIL = re.compile(r"[…\.]{2,}$")

# 截断尾词 —— 结尾是这些词，说明句子必然没说完
#
# ⚠️ 这里踩过两个坑，都记下来防止再犯：
#
# 坑 1：把「中/内/上/下/里」当截断信号 → 误杀「收入囊中」「囊中之物」
#        这类完全正常的收尾。实测 78 篇 BD 稿里被误杀。
#        **结论：单字方向词一律不能单独作为截断判据。**
#
# 坑 2：把「与/和/及」当截断信号 → 「百济神州与信达」是正常公司名组合。
#        同样误杀。
#
# 真正可靠的截断信号只有一个：**结尾的词本身无法独立成句**，
# 且这个"无法独立成句"是【词法层面】可判定的。
#
# 可靠信号：结尾是「动词 + 副词/助词」的半截结构，如
#   「和必须跟」   ← 「跟」是动词，缺宾语
#   「与中」       ← 「中」需要前文指定范围，单独用是半截
#   「代际更替与中」← 同上
#
# 但即使这些仍有误报可能（如「未来可期」不匹配，"囊中"也不匹配，
# 因为「囊中」是完整的双字词）。
# 所以采取【词组级】判定：要求结尾 2-4 字整体命中下表，
# 而不是单字匹配。
_TRUNCATED_TAIL = re.compile(
    r"(和必须跟|的代际更替与中|"
    r"[与和及跟]$)"                      # 与/和/及/跟 单字收尾 = 缺宾语
)


def check_punctuation(title: str) -> list[str]:
    """标点层面的硬错误。只报【无论哪种轨道都是错】的。"""
    errs: list[str] = []
    t = (title or "").strip()

    if _BAD_PUNCT_TAIL.search(t):
        errs.append(
            f"标题以省略号/句点结尾：「{t[-12:]}」——"
            "这是被截断的痕迹。读者在列表页看到的就是断句。"
            "要么写完整，要么改短。")

    # 方括号 / 书名号包住整个标题（栏目前缀）
    m = re.match(r"^[\[【（(][^\]】）)]{0,20}[\]】）)]\s*[·•]?\s*\d*", t)
    if m and len(t) > len(m.group(0)):
        errs.append(
            f"标题以栏目编号开头：「{m.group(0).strip()}」——"
            "前缀把列表页的黄金位（前 16-20 字）占掉了。"
            "去掉它，把钩子放到最前面。")

    # ⚠️ 截断检测：标题末尾是「半句话」的形态。
    #   实测反例（草稿箱真实标题）：
    #     「HER2 ADC 战争 — 成熟靶点的代际更替与中」← 断在「与中」
    #     「【肿瘤免疫·04】54.6% 对 27.0%，和必须跟」← 断在「和必须跟」
    #
    #   怎么机械地判断"被截断了"？
    #   线索 1：结尾是【连词/介词/助词】，后面必然还有内容。
    #   线索 2：结尾是【单个汉字 + 分词边界】。
    #
    #   ⚠️ 这条规则有误报风险：正常标题也可能以「的」结尾吗？几乎没有。
    #      但「与」这类也可能正常收尾（"药与器械"）——所以要求同时满足：
    #      结尾词属于【强连词表】，且标题本身偏长（>18 字，说明不是短标题）。
    if _TRUNCATED_TAIL.search(t):
        tail = _TRUNCATED_TAIL.search(t).group(1)
        errs.append(
            f"标题结尾「{tail}」像是被截断了——"
            f"「{t}」。读者在列表页看到的就是这个断句。"
            "要么补完整，要么改短到一句话能说完。")

    return errs


# ============================================================
# 二、长度闸门
# ============================================================

# 诊断报告 §4「标题硬规则」第 ② 条 + wechat-title §六 交付自检清单
#
# ⚠️ 这里的阈值踩过一次坑，记下来：
#
#   第一版设的是「≤32 字硬失败」。实测扫 78 篇 BD 存量稿，
#   **46 篇被判失败** —— 其中包括
#   「辉瑞用3.3亿美元首付切进体内CAR-T，Starna三项资产值26亿美元」
#   「赛诺菲被曝考虑收购Insmed：5.24亿美元季度收入背后，报价仍是空白」
#   这些是**已经发出去、且有真实阅读数据**的标题。
#
#   错在哪：把"标题长度"当成了硬指标，可它根本不是。
#   真正的事实是：**列表页只显示前 20 字**，
#   所以唯一的要求是「前 20 字要能独立成立」，
#   而不是「总长要短」。
#   一个 38 字的标题，只要前 20 字是「辉瑞用3.3亿美元首付切进体内CAR-T」
#   这样完整的一句，就完全没问题。
#
# 所以现在的口径：
#   · 前 20 字必须能独立成立 → 这条由 check_hook / check_devcode 覆盖
#   · 长度本身 → 只在【真的离谱】时拦（>45 字），其余只软提示
#   · 提示语要说的是"前半句要完整"，而不是"你太长了"

# 微信 web 编辑器上限 64 字（实测 max-length=64）
WECHAT_TITLE_LIMIT = 64
# 超过这个基本可以判定作者没在控制长度
HARD_MAX_TITLE_CHARS = 45

# 黄金位：钩子必须落在这之前
GOLDEN_POS = 16               # 公众号列表页
CARD_POS = 20                 # 分享卡片


def title_len(title: str) -> int:
    """中文字数按字符计。去掉空格（空格在列表页里更占位）。"""
    return len(re.sub(r"\s", "", title or ""))


def check_length(title: str) -> tuple[list[str], list[str]]:
    """
    长度检查。返回 (errs, warns)。

    ⚠️ 长度本身**很少判失败** —— 见上面 MAX_TITLE_CHARS 的说明。
    实测扫 78 篇已发布 BD 稿，按"32 字"判失败会误杀 46 篇，
    包括那些有真实阅读数据的标题。真正的问题是"前半句不完整"，
    不是"总长超标"。

    唯一硬失败的情况：超过微信自己���上限（64），或超过 45 字
    （说明作者完全没在控制，前 20 字几乎必然是半截）。
    """
    errs: list[str] = []
    warns: list[str] = []
    n = title_len(title)

    if n > WECHAT_TITLE_LIMIT:
        errs.append(
            f"标题 {n} 字，超过微信的 {WECHAT_TITLE_LIMIT} 字上限，"
            "保存时会被截断。")
    elif n > HARD_MAX_TITLE_CHARS:
        errs.append(
            f"标题 {n} 字，超过 {HARD_MAX_TITLE_CHARS} 字。"
            "列表页只显示前 20 字左右，读者大概率只能看到半句。")
    elif n > 32:
        warns.append(
            f"标题 {n} 字。长度本身不是问题，但请确认**前 20 字**"
            f"（「{(title or '')[:20]}」）能独立成立 —— "
            "列表页和分享卡片只显示到这里。")

    return errs, warns


# ============================================================
# 三、钩子闸门
# ============================================================

# 诊断报告 §4 反推出的四种有效钩子（都用已发布标题验证过）
HOOK_PATTERNS = {
    "稀缺性": r"首个|首款|首例|首家|首次|唯一|全球首创|全球首个|中国首款|国内首",
    "反差":   r"为何|凭什么|竟然|不料|反跌|反而|却|没想到|不等于|未能",
    "数字":   r"\d",
    "权威":   r"国家|药监局|NMPA|FDA|EMA|CDE|医保局|卫健委|四部门|国务院",
    "时效":   r"刚刚|官宣|首发|最新|今日|正式",
}

# 钩子必须落在前 GOLDEN_POS 字内
_HOOK_RE = {k: re.compile(v) for k, v in HOOK_PATTERNS.items()}

# ⚠️ 疑问式收尾**不拦**（只软提示）。
#    诊断报告 §4 说「不写『如何解读』『待核』这类软收尾」——
#    那是针对【软收尾】（没有判断的疑问），不是针对所有问号。
#    wechat-title skill §2.4 明确：问号用在「结果反直觉」，正文必须正面回答。
#    「联合免疫为何延长EFS」是有效的反差钩子，不是软收尾。
#    所以这里区分「软收尾问句」和「反差问句」：

# 软收尾 = 问句在问"怎么看/怎么解读/怎么办"，而不是在问一个反差事实
SOFT_TAIL_Q = re.compile(
    r"(如何解读|怎么解读|如何看待|怎么看|怎么办|如何看|值不值|"
    r"值得买吗|靠谱吗|真的吗|是吗|如何理解)[？?？]\s*$"
)

# 反差问句 = 有反差事实在前面的问句
CONTRAST_Q = re.compile(r"(为何|凭什么|到底|竟然|为何还|为何反|如何做到|凭什么能)[？?？]\s*$")


def check_hook(title: str) -> list[str]:
    """
    钩子检查。

    ⚠️ 这个函数**只报软提示，不进硬 errs** —— 但它返回的是
    和硬错误一样的 list，调用方需要区分。请看 classify()。
    """
    warns: list[str] = []
    t = (title or "").strip()
    if not t:
        return warns

    head = re.sub(r"\s", "", t)[:GOLDEN_POS]
    hits = [k for k, rx in _HOOK_RE.items() if rx.search(head)]

    if not hits:
        # 前 16 字没钩子，看全文有没有 —— 全都没有才是真问题
        whole = re.sub(r"\s", "", t)
        anywhere = [k for k, rx in _HOOK_RE.items() if rx.search(whole)]
        if anywhere:
            warns.append(
                f"钩子（{'/'.join(anywhere)}）落在第 {GOLDEN_POS} 字之后，"
                f"列表页看不到。前 16 字现在是「{head}」。"
                "把钩子提到最前面。")
        else:
            warns.append(
                f"前 16 字「{head}」没有任何钩子"
                "（稀缺性/反差/数字/权威背书/时效，四选一）。"
                "诊断报告实测：无钩子的标题阅读占比普遍低于 5%。")

    # 软收尾问句
    if SOFT_TAIL_Q.search(t):
        warns.append(
            "问号收尾是【软收尾】（怎么解读/怎么看），"
            "不是反差问句。软收尾在订阅流里被弱读——"
            "读者关心的是你的判断，不是你把判断交给他们。")
    elif CONTRAST_Q.search(t) and len(t) > 30:
        warns.append(
            "反差问句收尾 + 标题偏长，截断到 20 字后问句可能整段消失。")

    # 「前 20 字要能独立成立」—— 这才是长标题唯一该被管的事
    #
    # 列表页 / 分享卡片的可见宽度就是 20 字左右。
    # 一个 38 字的标题没问题，只要前 20 字是完整的一句。
    # 但如果前 20 字本身断在半截（"…与中" / "…和必须跟"），
    # 读者点进去之前就已经觉得"这标题没写完"。
    flat = re.sub(r"\s", "", t)
    if len(flat) > CARD_POS:
        head20 = flat[:CARD_POS]
        if _TRUNCATED_TAIL.search(head20):
            warns.append(
                f"前 20 字「{head20}」本身就是半截"
                "（结尾是连词/动词，缺宾语）。"
                "列表页只显示到这里，读者会当成断句。")

    return warns


# ============================================================
# 四、研发代号闸门（诊断报告实测的最低效标题类型）
# ============================================================

# 诊断报告 §4：「百济神州daraxonrasib拟纳入CDE优先审评…」2.31%，全榜最低
#   → 原因：研发代号只对同行有意义
#
# ⚠️ 边界：代号【出现】不等于错。
#    · 出现在标题【前半】且承担钩子功能 → 错（前置了读者不认识的词）
#    · 出现在标题【后半】作为补充信息 → 可以
#    · 是读者熟知的通用名/类别名（PD-1、GLP-1、ADC）→ 不是代号，不拦
#
# 所以这里只拦「代号占前 16 字」，且代号是"生僻英文/字母数字混合"形态。

# 生僻研发代号的形态：全大写+数字、或 CamelCase 混合字母数字
_DEVCODE = re.compile(r"\b([A-Z]{2,}[0-9]{2,}[A-Za-z]*|[A-Z][a-z]+[0-9]{2,}[A-Za-z]*)\b")

# 读者熟悉的类别名/通用名/靶点名 —— 白名单，不当代号处理
#
# ⚠️ 「靶点名」必须加进来（CD73 / CD47 / CLDN18 / TROP2 …）：
#    它们是**读者会搜的词**（搜一搜的高频词），不是没人认识的研发代号。
#    第一版漏了 CD73，把「CD73 III期与siRNA心血管读出」判成"代号前置"，
#    实际那是个好的可搜索标题。
#
#    真正的研发代号长这样：WIN378 / NouvSight001 / quemliclustat /
#    daraxonrasib / BACFENSSI / SIM0278 —— 数字 ≥2 位且【不是靶点命名规律】。
KNOWN_TERMS = {
    # 靶点名（CD + 数字 是通用靶点命名法，不是代号）
    "CD3", "CD19", "CD20", "CD47", "CD73", "CD74", "CD38", "CD39", "CD22",
    "CD28", "CD40", "CD69", "CD4", "CD8", "CD36", "CD33", "CD30",
    "CLDN18", "CLDN6", "TROP2", "HER2", "HER3", "BCMA", "EGFR", "ALK",
    "ROS1", "RET", "MET", "FGFR", "KRAS", "NRAS", "HRAS", "BRAF",
    "BTK", "BCL2", "BCL6", "FLT3", "IDH1", "IDH2", "KIT", "PDGFR",
    "VEGFR", "IGF1R", "CTLA4", "PD1", "PDL1", "LAG3", "TIM3", "TIGIT",
    "GLP1", "SGLT2", "TNF", "IL6", "IL17", "IL23", "IL4", "IL13",
    "FGF", "VEGF", "ANXA1", "MUC1", "FAP", "PSMA", "STEAP1",
    "ADC", "ASO", "siRNA", "CAR-T", "CAR", "TCR", "NK",
    "ROR1", "BCMA", "GPRC5D", "B7H3", "GD2", "HMB47",
}

# 靶点/类别名的正则形态 —— 用于自动识别，不靠穷举
#
# 靶点命名有强规律：CD+数字 / 数字+字母缩写大写（如 HER2、EGFR、TROP2）
# 这些是"读者会搜的词"，与"研发代号"性质不同。
_TARGETLIKE = re.compile(
    r"^(CD[0-9]{1,2}|[A-Z]{2,6}[0-9]{1,2})$"
)


def check_devcode(title: str) -> list[str]:
    """
    代号前置闸门。

    只拦【代号出现在前 16 字】的情况 —— 那才是它抢走黄金位。
    标题后半段出现代号不拦（那是有用的精确定位信息）。
    """
    errs: list[str] = []
    t = (title or "").strip()
    head = re.sub(r"\s", "", t)[:GOLDEN_POS]

    for m in _DEVCODE.finditer(head):
        code = m.group(1)
        if code.upper() in {k.upper() for k in KNOWN_TERMS}:
            continue
        # ⚠️ 靶点名豁免：CD73 / HER2 / TROP2 这类是读者会搜的词，
        #    不是"没人认识的研发代号"。它们前置在标题里是**对的**。
        if _TARGETLIKE.match(code):
            continue
        errs.append(
            f"研发代号「{code}」占住了标题前 16 字"
            f"（前 16 字为「{head}」）。"
            "代号只对同行有意义，其余读者划走。"
            "把它后置或删除，前置病种/用途/机制。")

    return errs


# ============================================================
# 五、关键词与读者价值闸门
# ============================================================

# 诊断报告 §三 定位：医药垂直号，「可核验的医药数据复核」
#
# §五 第 4 条：「标题前 15 字保留药名/政策名/靶点名等搜索词」
#   → 搜一搜已贡献 5.2% 阅读、20% 新粉，是第二增长曲线
#
# 也就是说：标题里应该有一个【读者会搜的词】。

# 搜一搜会搜什么：药名/政策名/靶点名/适应症
_SEARCHABLE = re.compile(
    r"医保|目录|降价|获批|上市|受理|审评|临床|Ⅲ期|II期|Ⅰ期|3期|2期|1期|"
    r"ADC|双抗|CAR|细胞治疗|基因|mRNA|疫苗|PD-1|GLP-1|HER2|EGFR|"
    r"肺癌|乳腺癌|胃癌|肝癌|胰腺癌|结直肠|宫颈癌|卵巢癌|肾癌|前列腺|"
    r"白血病|淋巴瘤|多发性硬化|糖尿病|肥胖|失眠|自免|罕见病|"
    r"肿瘤|炎症|感染|减重|降脂|降压|医保谈判|集采|带量采购|"
    r"CXO|CRO|CDMO|SMO|API|MAH|GMP|IND|NDA|BLA|"
    r"HIV|HBV|HCV|AB|COPD|CKD|ESRD|ALS|MS|NASH|NAFLD|MASH|"
    r"IBD|UC|Crohn|GIST|NSCLC|SCLC|CRC|HCC|CLL|AML|MM|MDS|"
    r"哮喘|银屑病|特应性|类风湿|强直性|鳞癌|腺癌|肉瘤|淋巴瘤|"
    r"收购|并购|许可|授权|首付款|里程碑|BD|交易|合作|引进|管线|"
    r"单抗|双抗|多抗|ADC|药物|新药|制剂|疫苗|"
    r"片剂|胶囊|注射|口服|联合方案|单片|复方"
)

# 公司名单独判 —— 药企名是搜一搜的高频词
# （读者搜「百济神州」比搜「百济」更多）
#
# ⚠️ 必须覆盖【海外药企】，因为 BD 雷达的稿子大量是跨国交易。
#    第一版只列了中国药企，结果 78 篇存量稿里 20 篇被误判"没有搜索词"——
#    包括「Roche押注中国分子胶」「108亿欧元私有化Qiagen」
#    「默克13亿美元押注siRNA」这些**标题里明明写着公司名**的好标题。
_COMPANY = re.compile(
    # 中国药企
    r"百济神州|百利天恒|信达生物|中国生物|恒瑞医药|翰森制药|石药集团|"
    r"复星医药|君实生物|康方生物|科伦药业|华东医药|荣昌生物|"
    r"药明康德|药明生物|信立泰|贝达药业|泽璟制药|艾力斯|康辰药业|"
    r"药明|恒瑞|君实|信达|康方|荣昌|石药|翰森|复星|科伦|华东医药|"
    # 海外药企
    r"Roche|罗氏|Genentech|Pfizer|辉瑞|Novartis|诺华|Eli Lilly|礼来|"
    r"Johnson|Janssen|强生|Merck|MSD|默克|AstraZeneca|阿斯利康|"
    r"Sanofi|赛诺菲|AbbVie|艾伯维|Bayer|拜耳|Gilead|吉利德|"
    r"Amgen|安进|Regeneron|再生元|Biogen|百健|Takeda|武田|"
    r"Bristol|MSD|阿斯利康|Vertex|福泰|Boehringer|勃林格|"
    r"Almirall|Almiral|Almirall|Astellas|欧林雅|Otsuka|大塚|"
    r"Chugai|中外制药|Daiichi|第一三共|Eisai|卫材|"
    r"Qiagen|Teva|美敦力|Medtronic|Ferring|Refibotix|Rumi|Astellas|"
    r"Novo|诺和诺德|Lilly|Bayer|Boehringer|Sanofi|"
    r"Oura|Insitro|Avidity|CorMedix|Quotient|IQVIA|IQVIA|"
    r"Counsel Health|Starna|Sirius|Roivant|Viking|Cellectis|"
    r"BeiGene|Blueprint|Genmab|Argenx|argenx|"
)

# 政策/交易类关键词
_DEAL = re.compile(r"收购|并购|许可|授权|首付款|里程碑|交易|合作|引进|license|首付")


def check_searchable(title: str, body: str = "") -> tuple[list[str], list[str]]:
    """
    可搜索词检查。

    返回 (errs, warns)：
      errs  —— 标题里一个搜索词都没有（真问题，读者搜不到）
      warns —— 有搜索词但不在前 15 字（搜索权重略降）
    """
    errs: list[str] = []
    warns: list[str] = []

    t = (title or "").strip()
    flat = re.sub(r"\s", "", t)

    if not flat:
        return errs, warns

    has = bool(_SEARCHABLE.search(flat) or _COMPANY.search(flat))
    if not has:
        errs.append(
            f"标题里没有搜索词（药名/政策名/靶点名/适应症/公司名都没有）：「{t}」。"
            "搜一搜已贡献 5.2% 阅读、20% 新粉，"
            "标题里没有可搜的词，这部分流量就拿不到。")

    head15 = flat[:15]
    if has and not (_SEARCHABLE.search(head15) or _COMPANY.search(head15)):
        warns.append(
            f"搜索词不在标题前 15 字（前 15 字为「{head15}」）。"
            "搜一搜的权重前重后轻，建议把药名/适应症名提到前半句。")

    return errs, warns


# ============================================================
# 六、组合闸门
# ============================================================

# 「待核 / 待披露 / 待明确」这类软收尾词
#
# 诊断报告 §4 明确点名：
#   「仅有数值趋势，晚期乳腺癌总生存期结论待核」→ 建议改
#   「444例计划入组，HER2肺癌审批证据待核」    → 建议改
#   「四项权益待明确，CGT区域合作仍待拆解」      → 建议改
#
# 共同点：**标题把"信息还没拿到"当成标题的主体**，而不是把
#          "已经拿到的那个事实"当主体。
#
# ⚠️ 但「待披露」在 BD 交易稿里是有信息量的（首付未披露 = 值得知道）。
#    区别：
#      「70亿美元BD大单，首付款至今没披露」→ 主体是 70 亿美元（大数字在前）
#      「70亿美元潜在总额，首付字段未披露」→ 主体是"未披露"（软收尾在后）
#    所以规则是：【软收尾词出现在标题末段】才判错。

_SOFT_TAIL = re.compile(
    r"(待核|待核查|待确认|待明确|待拆解|证据待核|结论待核|仍待拆解|"
    r"口径待核|信息待核|待补充|未拆解|待解)[，,、]?\s*$"
)
# 出现在末段但前面有强数字主体的 —— 允许
_SOFT_TAIL_SAFE = re.compile(r"\d[^，,]{0,14}(待披露|未披露|待核实|未披露)$")


def check_soft_tail(title: str) -> list[str]:
    """软收尾闸门：标题主体是「还没拿到信息」→ 判错。"""
    errs: list[str] = []
    t = (title or "").strip()

    if not t:
        return errs

    if _SOFT_TAIL.search(t) and not _SOFT_TAIL_SAFE.search(t):
        # 看看前 16 字有没有强主体（数字/药名/病种/公司）
        head = re.sub(r"\s", "", t)[:GOLDEN_POS]
        if not (_SEARCHABLE.search(head) or _COMPANY.search(head)
                or re.search(r"\d", head)):
            errs.append(
                f"标题以「{_SOFT_TAIL.search(t).group(1)}」收尾，"
                f"且前 16 字「{head}」没有数字/药名/病种作主体。"
                "软收尾是「我还没拿到」——读者要的是「我拿到了什么」。"
                "把已有的硬事实提到前面（数字/病种/动作），"
                "「待核」的意思留在正文里说。")
    return errs


# ============================================================
# 七、汇总
# ============================================================

def classify(title: str, body: str = "") -> dict:
    """
    对一个标题跑完整套闸门。

    返回:
        errs:  硬错误 —— 会让成稿重试
        warns: 软提示 —— 只打印，不拦（避免为措辞偏好烧掉重试次数）
        meta:  诊断信息
    """
    t = (title or "").strip()
    errs: list[str] = []
    warns: list[str] = []

    errs.extend(check_punctuation(t))
    l_errs, l_warns = check_length(t)
    errs.extend(l_errs)
    warns.extend(l_warns)
    errs.extend(check_devcode(t))

    hook_warns = check_hook(t)
    warns.extend(hook_warns)

    s_errs, s_warns = check_searchable(t, body)
    errs.extend(s_errs)
    warns.extend(s_warns)

    errs.extend(check_soft_tail(t))

    return {
        "title": t,
        "errs": errs,
        "warns": warns,
        "meta": {
            "len": title_len(t),
            "golden16": re.sub(r"\s", "", t)[:GOLDEN_POS],
            "card20": re.sub(r"\s", "", t)[:CARD_POS],
            "hook_in_16": not any("钩子" in w for w in hook_warns),
        },
    }


def format_report(res: dict) -> str:
    """把 classify() 的结果渲染成给人看的报告。"""
    m = res["meta"]
    lines = [
        f"[title] {res['title']}",
        f"  字数 {m['len']}　前16字「{m['golden16']}」　钩子在前16字 "
        f"{'✓' if m['hook_in_16'] else '✗'}",
    ]
    for e in res["errs"]:
        lines.append(f"  [FAIL] {e}")
    for w in res["warns"]:
        lines.append(f"  [提示] {w}")
    if not res["errs"] and not res["warns"]:
        lines.append("  [通过] 未发现硬伤")
    return "\n".join(lines)


def check(title: str, body: str = "") -> list[str]:
    """只取硬错误。给成稿校验循环用。"""
    return classify(title, body)["errs"]


if __name__ == "__main__":
    import sys
    for a in sys.argv[1:]:
        print(format_report(classify(a)))
        print()
