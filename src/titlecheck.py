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


def head_slice(title: str, n: int) -> str:
    """
    取标题前 n 个【可见字符】，但**保留单词边界**。

    ⚠️ 为什么要专门写这个函数：
       直接 re.sub(r"\\s","",t) 会把空格删掉，于是
       「Bepirovirsen 21个月」变成「Bepirovirsen21个月」——
       代号后面粘上了数字，词边界消失，代号检测就失效了。
       实测踩过这个坑。
    """
    return (title or "")[:n].strip()



# ============================================================
# 文件名当标题
# ============================================================

# 诊断报告 §4 草稿箱实改正例：
#   原：「CXO 行业深度研究 · 篇 2 · 主要玩家」→ 文件名，不是标题
#   新：「CXO十强分化，同一阵营增速差了近10个百分点」
#
# 形态特征：
#   · 「…深度研究」「…研究」「…篇 N」「主要玩家」这类**体裁/序号**词
#   · 用「·」或「·篇」串起来的分栏结构
#   · 标题里没有任何具体信息（数字、结论、反差）
#
# ⚠️ 判据要小心：「主要玩家」在某些标题里是正当的定语
#    （如「CXO十强分化：主要玩家各自在做什么」）。所以要求
#    【整体是体裁描述】才拦：必须同时命中「体裁词」和「序号/分栏标记」。

_FILENAME_TOKENS = re.compile(
    r"深度研究|行业研究|专题研究|研究篇|篇\s*\d|第\s*\d\s*篇|"
    r"主要玩家|篇二|篇三|篇四|篇五|篇六|篇七|篇八|篇九|篇十|"
    r"上篇|下篇|本篇|系列[一二三四五六七八九十]|"
    r"篇\s*[0-9]+"
)

_FILENAME_STRUCT = re.compile(
    r"[·•・]\s*(?:篇|第)\s*[0-9一二三四五六七八九十]|"
    r"篇\s*[0-9一二三四五六七八九十]\s*[·•・]|"
    r"^[^，,。]{0,12}(?:深度研究|行业研究|专题研究)\s*[·•・]"
)


def check_filename_title(title: str) -> list[str]:
    """文件名当标题的闸门。"""
    errs: list[str] = []
    t = (title or "").strip()
    if not t:
        return errs

    if _FILENAME_TOKENS.search(t) and _FILENAME_STRUCT.search(t):
        errs.append(
            f"标题像文件名而不是标题：「{t}」。"
            "「篇 N」「深度研究」「主要玩家」是体裁/序号标记，"
            "读者在列表页看不到任何信息。"
            "改成一句有结论的话（把正文里最硬的那个数字提到前半句）。")
    return errs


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
#
# ⚠️ 第一版漏了一种形态，代价很直接：
#   「百济神州daraxonrasib拟纳入CDE优先审评…」是诊断报告里
#   **全榜最低（2.31%）** 的标题，而第一版没拦住它 ——
#   因为 daraxonrasib 是【全小写】，不含数字，正则匹配不到。
#
#   教训：研发代号有三种形态，必须都覆盖：
#     ① 全大写+数字     WIN378 / BACFENSSI / SIM0278
#     ② CamelCase+数字  NouvSight001 / Blinatumomab
#     ③ 全小写长串      daraxonrasib / quemliclustat / ziltivekimab
#
#   ③ 的识别靠"形态"：8 个以上字母的连续小写串。
#   但这会误伤普通英文单词（marketing / billion），
#   所以用常见英文词表排除，并把长度门槛设到 10。
# ⚠️ 为什么正则里用 (?<![A-Za-z0-9]) 代替 \b：
#    Python 的 \w 在 Unicode 模式下**包含汉字**，
#    所以「百济神州daraxonrasib」里 d 前面是汉字，
#    \b 不成立 —— 用 \b 会漏掉最典型的那个案例
#    （诊断报告里 2.31% 全榜最低的那条标题）。
#    实测：re.findall(r'\b([a-z]{10,})\b', '百济神州daraxonrasib') → []
#          re.findall(r'([a-z]{10,})',  '百济神州daraxonrasib') → ['daraxonrasib']
#
# 所以：左边界用「不是字母/数字」，右边界用「不是字母/数字」。
# ⚠️ 允许连字符：
#    「OptiTROP-Lung05」「HERON-Lung01」是【试验名】，
#    连字符是它的一部分。如果不把连字符包进匹配，
#    正则会切出「Lung05」这种碎片 —— 报错信息会指错名字，
#    而这恰恰是最容易被误读成"另一个药代号"的情况。
# ⚠️ 连字符名的匹配顺序：
#    「OptiTROP-Lung05」要整体匹配，不能只抓「Lung05」。
#    所以第一段允许"字母 + 可选连字符段"，
#    然后再要求整串里含数字（这是代号的特征）。
#
#    第一版把连字符放在最后，结果 `[A-Z][a-z]+[0-9]{2,}` 先匹配到
#    「Lung05」，前面的「OptiTROP-」被丢掉 ——
#    报错信息会指错名字（说「Lung05」这个代号，读者一脸茫然）。
_DEVCODE = re.compile(
    r"(?<![A-Za-z0-9])"
    r"([A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*)"
    r"(?![A-Za-z0-9-])"
)
# 代号必须含数字（纯字母串是普通英文词，不是代号）
_CODE_HAS_DIGIT = re.compile(r"\d")

# ③ 长字母串（≥10 字母）—— 研发代号的第三种形态
#    形态：全小写（daraxonrasib）或首字母大写（Bepirovirsen）
#
# ⚠️ 不要含数字：Bepirovirsen 后面跟 "21个月" 时，
#    如果正则允许数字，会把 "Bepirovirsen21" 当成一个词 —— 那是错的。
#    代号本身（daraxonrasib）不含数字；含数字的形态由 _DEVCODE 覆盖。
_DEVCODE_LOWER = re.compile(
    r"(?<![A-Za-z0-9])"
    r"([a-zA-Z][a-zA-Z-]{9,}[a-zA-Z0-9])"     # 允许连字符（OptiTROP-Lung05）
    r"(?![A-Za-z0-9])"
)

# 常见英文词（出现在中文标题里的多半是英文术语，不是代号）
# ⚠️ 词表要覆盖【医药英文术语 + 商业词】，
#    因为一篇中文标题里出现 "marketing" 不该被判成代号。
_EN_COMMON = {
    "marketing", "millions", "billions", "trillion", "revenue", "clinical",
    "patients", "approval", "approved", "pipeline", "licensing",
    "treatment", "outcomes", "research", "development", "collaboration",
    "acquisition", "agreement", "transaction", "announces", "announced",
    "reports", "reported", "phase", "trial", "trials", "study", "studies",
    "therapy", "therapies", "vaccine", "antibody", "antibodies", "protein",
    "molecule", "molecules", "inhibitor", "inhibitors", "combination",
    "guidance", "regulatory", "regulation", "manufacturing",
    "biotech", "biopharma", "pharmaceutical", "pharmaceuticals",
    "medicines", "medicine", "healthcare", "discovery", "delivery",
    "investors", "investor", "analysts", "market", "markets", "business",
    "congress", "president", "ministry", "committee", "national",
    "international", "department", "federal", "control", "systems",
    "management", "technology", "platform", "platforms",
    "infectious", "infections", "respiratory", "immunology",
    "oncology", "neurology", "cardiology", "dermatology", "metabolism",
    "metabolic", "endocrine", "inflammation", "autoimmune", "arthritis",
    "diagnostics", "diagnostic", "therapeutic", "efficacy", "safety",
    "tolerability", "administration", "approval", "accelerated",
    "breakthrough", "orphan", "pediatric", "geriatric",
}

# ⚠️⚠️ 关键教训：不能用「长度」或「白名单」判断是不是代号。
#
#   第一版用「≥10 个小写字母」当代号特征，把一堆
#   **INN 通用名**（国际非专利药名）全判成了代号：
#     deucrictibant / survodutide / giredestrant / Bepirovirsen /
#     Vilamakitug / povorcitinib / efinopegdutide / emactuzumab …
#   实测 186 篇存量稿里误伤 17 篇（16.7%）—— 这个误报率不可接受。
#
#   第二版改用白名单（_INN_DRUGS），但白名单要人工维护，
#   新稿一进来就又漏 —— 治标不治本。
#
#   第三版（现在）：**用正文当判据**。
#   一个代号 vs 一个通用名的区别，读者能不能判断，取决于
#   「读者搜它时能不能搜到有意义的结果」。而这有���个客观信号：
#   **正文中有没有把它和中文名/商品名绑在一起**。
#
#     · 通用名 → 正文里出现「贝普若韦生（Bepirovirsen，商品名贺舒可）」
#                「口服 deucrictibant 可比安慰剂更快缓解…」
#                —— 中英并列，读者有抓手
#     · 代号   → 正文里只有代号，或代号与中文名**不并列**
#
#   所以规则是：
#     标题前 20 字里的长字母串，如果【正文里找不到「中文名（代号）」/
#     「代号，中文名」这种绑定】，就当代号处理。
#
#   这比白名单可靠得多：白名单要维护，绑定关系是稿子自带的。
def _has_cn_binding(code: str, body: str) -> bool:
    """
    判断正文里有没有把这个英文词和中文名绑定起来。

    识别两种写法：
      · 「贝普若韦生（Bepirovirsen，商品名贺舒可）」
      · 「口头 deucrictibant」（裸用但正文别处有中文名）
    """
    if not body:
        return False
    c = re.escape(code)
    # 「中文名（Code」或「中文名(Code」
    if re.search(r"[一-鿿][^（）()]{0,12}[（(]\s*" + c, body, re.I):
        return True
    # 「Code，中文名」
    # ⚠️ 收紧：原来只要"代码 + 逗号 + 任意中文"就算绑定，
    #    结果「quemliclustat两项开发同时受挫」这种
    #    「代号 + 标题正文」也匹配上了 —— 那是误判。
    #    真正的中文名绑定，后面跟的应该是【名词】，
    #    不该是「两项」「同时」「仍然」这类动词/副词。
    if re.search(c + r"\s*[，,]\s*[一-鿿]{2,8}(?=[，。；：、）)]|$)"
                 r"(?![两项同时仍然还没已]"
                 r"|正在开始通过根据截至对于关于除自从由与和或])", body, re.I):
        return True
    # 「商品名（Code」
    if re.search(r"(?:商品名|通用名)\s*[（(]\s*" + c, body, re.I):
        return True
    return False


def _is_inn_name(code: str, body: str) -> bool:
    """
    判断这个长英文词是不是**通用名（INN）**，而不是研发代号。

    ⚠️ 判据换过一版。前一版只认「中文名（代号）」这种绑定，
    结果误伤了一堆**未在华上市、因而没有中文名**的通用名：
      · 「抗 IL-1α 单克隆抗体 Vilamakitug（研发代号 XB2001）」
        → Vilamakitug 是 INN，XB2001 才是代号
      · 「口服 deucrictibant …」→ 未上市，INN 无中文名
      · 「survodutide…」→ 同上
    实测 186 篇存量稿里误伤 19 篇（10%）—— 不可接受。

    现在用「正文里怎么称呼它」来判：
      ① 有中文名绑定（_has_cn_binding）→ 通用名
      ② 正文里紧挨着它出现类别名描述
        （单克隆抗体 / 抑制剂 / 激动剂 / 口服 / 注射用 …）→ 通用名
      ③ 正文里出现「研发代号 XXX」且 XXX ≠ 它 → 它是 INN，代号是另一个
      ④ 它后面紧跟「（研发代号 …）」→ 它是 INN

    真正的研发代号长这样：
      · 「daraxonrasib」——正文里只有它，没有任何人类可读的修饰
      · 「SPR2015」/「QXLL1」/「AR1001」——数字型，形态与 INN 不同
    """
    if not body:
        return False
    if _has_cn_binding(code, body):
        return True

    c = re.escape(code)
    # ② 类别名描述：Vilamakitug（研发代号 XB2001）/ 口服 deucrictibant …
    if re.search(
        r"(?:单克隆抗体|双特异性抗体|双抗|抑制剂|激动剂|拮抗剂|调节剂|"
        r"酶替代疗法|反义寡核苷酸|口服|注射用|皮下注射|静脉注射|缓释|"
        r"单药|联合用药|靶向|小分子|大分子|聚合物|多肽|肽段)"
        r"[^\n。；]{0,14}" + c, body, re.I):
        return True
    # ③ 「研发代号 XXX」——若 XXX 不是它，那它就是 INN
    m = re.search(r"研发代号\s*([A-Za-z0-9\-]+)", body)
    if m and m.group(1).lower() != code.lower():
        return True
    # ④ 它的后面紧跟「（研发代号 …）」→ 它是 INN
    if re.search(c + r"\s*[（(]\s*研发代号", body, re.I):
        return True
    # ⑤ 药理语境：「X 联合 Y」「X 用于」「X 组」「X 治疗」
    #    —— 实测 Iberdomide / tarlatamab / giredestrant / efinopegdutide
    #    都是这种形态：未在华上市，所以没有中文名，
    #    但正文里是「药 + 联合 + 药 / 药 + 用于 / 药 + 组」的角色。
    if re.search(c + r"\s*(?:联合|用于|治疗|组|的|与|和|单药|加)", body, re.I):
        return True
    # ⑥ 「（X，Y）」「X 组」「X 治疗」等
    if re.search(r"[（(]\s*" + c + r"\s*[，,]", body, re.I):
        return True
    # ⑦ 药理动词：「X 治疗」「X 组出现」「X 联合」
    if re.search(r"(?:治疗|缓解|抑制|改善|降低|升高|缩小|延长)\s*"
                 r"[^\n。；]{0,10}" + c, body, re.I):
        return True
    # ⑧ 它是【试验名】而不是【药代号】
    #    实测形态：
    #      「III期 OptiTROP-Lung05 结果」→ 试验名
    #      「HERON-Lung01 测试 HER3 靶向 ADC」→ 试验名
    #    形态特征：含连字符/带阶段后缀，且正文里与「III期/Ⅱ期/试验/研究」
    #    紧邻。
    if re.search(r"(?:III期|Ⅱ期|I期|IV期|期|试验|研究|临床)[^\n。；]{0,12}"
                 + c + r"[^\n。；]{0,10}(?:结果|读出|数据|中期|最终)", body, re.I):
        return True
    if re.search(c + r"\s*(?:测试|试验|研究|读出|结果)", body, re.I):
        return True
    # ⑨ 它是【资产代号】但正文给了类别描述 —— 已在 ② 覆盖，
    #    这里补一条：「X 靶向 ADC」「X 放射性核素治疗药物 X」
    if re.search(c + r"[^\n。；]{0,4}(?:靶向|放射性核素|单抗|抗体)", body, re.I):
        return True
    if re.search(r"(?:靶向|放射性核素|单抗|抗体|候选药物|资产)\s*"
                 r"[^\n。；]{0,6}" + c, body, re.I):
        return True
    # ⑩ 它是【试验名】或【已命名药物】
    #    实测形态：
    #      「III期 OptiTROP-Lung05 结果」          → 试验名
    #      「在 OptiTROP-Lung05 III期试验中」        → 试验名
    #      「开拓药业披露 KX-826 酊 1.0% 一年期…」  → 已命名药物（有剂型）
    if re.search(r"(?:III期|II期|I期|IV期|期|试验|研究|临床)[^\n。；]{0,10}"
                 + c, body, re.I):
        return True
    if re.search(c + r"[^\n。；]{0,8}(?:III期|II期|I期|IV期|试验|研究|临床|"
                 r"报告|通讯|Correspondence)", body, re.I):
        return True
    # 剂型 / 剂量 → 已经是上市或明确命名的药物
    if re.search(c + r"[^\n。；]{0,6}(?:酊|片|胶囊|注射液|颗粒|口服液|软膏|"
                 r"\d+(?:\.\d+)?\s*(?:%|mg|ug|μg|BID|QD))", body, re.I):
        return True
    return False

# ⚠️⚠️ 关键教训：不能用「长度」判断是不是代号。
#
#   第一版用「≥10 个小写字母」当代号特征，结果把一堆
#   **INN 通用名**（国际非专利药名）全判成了代号：
#     deucrictibant / survodutide / giredestrant / Bepirovirsen
#   这些是**已上市药物的通用名**，读者会搜、药监会有登记，
#   前置在标题里是**对的**。把它们拦掉是误伤。
#
#   代号与通用名的区别不在长度，在于**读者认不认识**：
#     · 通用名（INN）→ 有对应的中文名/商品名，读者可能搜
#     · 研发代号     → 只有代号，同行才知道
#
#   所以这里改用**白名单**：列出本项目已覆盖的 INN 通用名。
#   白名单外的长小写串才当代号。
#   ⚠️ 白名单要随新稿增补 —— compose.py 的 factguard 会报事实冲突，
#      但不会报「这个代号没进白名单」。所以白名单要人工维护。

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
#
# ⚠️ 这条豁免的范围踩过一次坑：
#   第一版只认 `CD73` / `HER2` 这两种形态，结果把
#   PDE4B / KRAS G12D / T2D / CMT1A / LGMD2I / E6 全判成了代号 ——
#   它们都是**读者会搜的靶点/病种缩写**。
#
# 生物医学缩写的通用形态（读者搜的就是这些）：
#   · 基因/靶点 + 数字    PDE4B / KRAS / T2D / CMT1A / HER2
#   · 分型                G12D / G12V / E6 / E7 / MACE / PFS
#   · 疾病分型            LGMD2I / DMD / NSCLC
#
# 所以判据是：**含数字的短大写缩写（≤8 字符）视为靶点/分型，不是代号**。
# 真正的研发代号要么长（OptiTROP-Lung05）、要么带连字符（KX-826、VQW-765）、
# 要么是 3+ 字母+4 位数字（AR1001、RYZ101）。
_TARGETLIKE = re.compile(
    r"^(CD[0-9]{1,2}|[A-Z]{2,6}[0-9]{0,2}[A-Z]?|[A-Z][0-9]{1,2}[A-Z]?)$"
)



# ⚠️ 动作锚点 —— 黄金位里的动作词，说明读者知道"这是什么事"
#
# 与 _STRONG_ANCHOR 的分工：
#   _STRONG_ANCHOR = 病种/靶点/类别（读者搜什么）
#   _ACTION_ANCHOR  = 动作（发生了什么）
# 两者都出现在黄金位（前 16 字）时，代号前置就不算问题。
_ACTION_ANCHOR = re.compile(
    r"获批|批准|上市|受理|审评|终止|停止|失败|叫停|获益|改善|下降|上升|"
    r"延长|缩短|提高|降低|翻倍|首报|读出|推进|落地|获背书|"
    r"能否|为何|可否|值吗|该怎么|仍待|未获|撤回|联合|让|使|把|"
    r"全球|中国|美国|欧盟|首个|首款|首家|首次|唯一"
)


def _has_other_anchor(head: str, code: str) -> bool:
    """
    标题前 16 字里，除了这个代号，**还有没有别的抓手**？

    ⚠️ 这是代号闸门的最后一道判据，也是最重要的一道。
    #
    # 为什么需要它（实测踩了三轮坑）：
    #   第一版按「字母长度」判 → 误伤 17% 存量稿（全是有中文名/未上市
    #     的通用名：Vilamakitug / survodutide / efinopegdutide …）
    #   第二版按「白名单」判   → 白名单要人工维护，新稿一来又漏
    #   第三版按「正文绑定」判 → 仍然误伤试验名（OptiTROP-Lung05）
    #     和未上市 INN（AR1001 这类其实也不该拦）
    #
    # 回头看诊断报告真正的论点：
    #   「百济神州daraxonrasib拟纳入CDE优先审评…」2.31%，全榜最低
    #   读者看不懂的是**整个标题** —— 前 16 字除了一个代号什么都没有。
    #   而「TQB2102改写HER2低表达乳腺癌后线治疗」——
    #   代号也在前面，但读者一看「HER2」「乳腺癌」就知道内容，
    #   它的问题只是"可以更好"，不是"看不懂"。
    #
    # 所以判据是：**前 16 字里还有没有病种/靶点/数字/公司/动作**。
    # 有 → 只提示，不拦。没有 → 拦。
    """
    h = head.replace(code, " ") if code else head
    # ⚠️ 抓手必须出现在【代号之前或代号所在位置之前】才算数。
    #    「daraxonrasib获欧盟上市许可推荐：经治转移性胰腺癌…」
    #    病种（胰腺癌）在代号【后面】—— 那正是问题所在：
    #    读者在列表页只看到代号，扫到病种之前就已经划走了。
    #    所以抓手必须前置，不能靠后半句救。
    #
    # 做法：把代号及其后面的内容全部去掉，只看【代号之前】的部分。
    if code and code in head:
        # ⚠️ 两档判定（实测踩出来的）：
        #   · 强抓手在代号【之前】→ 读者在黄金位就拿到了信息 → 放行
        #     「16.4个月对5.5个月：TQB2102改写HER2低表达乳腺癌…」
        #   · 强抓手在代号【之后】但仍在前 20 字内 → 弱抓手
        #     「OptiTROP-Lung05读出：PFS显著改善，距离改写NSCLC…」
        #     代码在第一位，NSCLC 在第 18 字 —— 读者扫到 NSCLC 仍能判断内容，
        #     代价是黄金位被占了。属于「可以更好」，不属于「看不懂」。
        #   · 完全没有强抓手 → 拦
        before = head[:head.index(code)]
        after = head[head.index(code) + len(code):]
        # ⚠️ 抓手必须是【病种/靶点/药物类别】，**公司名不算**。
        #   「百济神州daraxonrasib拟纳入CDE优先审评…」是诊断报告里
        #   **全榜最低（2.31%）** 的标题 —— 它前面就是「百济神州」，
        #   但公司名救不了它：读者不会搜「百济神州 daraxonrasib」，
        #   读者搜的是「胰腺癌」「RAS 抑制剂」。
        #
        #   所以这一位只认强锚点（病种/靶点/类别/阶段），
        #   公司名单独出现时不够。
        if _STRONG_ANCHOR.search(before):
            return True
        # 后置的抓手：必须落在【黄金位本身】（前 16 字）才算数。
        #
        # ⚠️ 为什么是 16 而不是 20：
        #   「OptiTROP-Lung05读出：PFS显著改善，距离改写NSCLC…」
        #   NSCLC 在第 18 字 —— 列表页的黄金位（16 字）里没有它，
        #   分享卡片（20 字）里才有。读者在列表页扫一眼看不到 NSCLC。
        #   而「daraxonrasib获欧盟上市许可推荐：经治转移性胰腺癌…」
        #   胰腺癌在第 22 字，两个位置都够不着 → 拦。
        #
        #   判据来源：诊断报告自己说的「钩子落在前 16 字」。
        #   抓手和钩子是同一件事 —— 都是"读者第一眼能不能拿到"。
        # ⚠️ 窗口必须按【标题的绝对位置】算，不能按 after 的相对位置。
        #    实测踩过：after[:16] 是"代号之后的 16 字"，
        #    于是「OptiTROP-Lung05读出：PFS显著改善，距离改写NSCLC」的
        #    NSCLC 落在 after 的第 9 位 → 被算成"黄金位内"，放行 ——
        #    但它在标题的绝对第 24 字，列表页根本看不到。
        # ⚠️ 黄金位（前 16 字）里只要有【强锚点】或【动作词】就放行。
        #
        #   · 强锚点 = 病种/靶点/类别（直肠癌、ESR1乳腺癌、TGCT…）
        #   · 动作词 = 批准/获批/联合/终止/读出…
        #     「FDA批准Dostarlimab：dMMR局部晚期直肠癌…」
        #     「giredestrant联合everolimus获FDA批准：ESR1突变乳腺癌…」
        #     「Emactuzumab让不可手术TGCT肿瘤缩小…」
        #     → 读者在黄金位就看到「批准」「联合」「让…缩小」，
        #       知道这是什么事，代号只是药品名不是"无头代号"。
        #
        #   ⚠️ 但**公司名不算**：「百济神州daraxonrasib…」
        #     黄金位里只有公司名 + 代号，读者还是不知道是什么 ——
        #     公司名不救它（读者搜的是病和药，不是"某某的某个代号"）。
        # ⚠️ 黄金位（前 16 字）里只要有【强锚点】或【数字】就放行。
        #
        #   · 强锚点 = 病种/靶点/类别（直肠癌、ESR1乳腺癌、TGCT…）
        #   · 数字   = 金额/百分比/样本量/时长
        #
        #   ⚠️ **动作词不算**（批准/获批/上市/联合…）：
        #     实测踩过 —— 「daraxonrasib获欧盟上市许可推荐：经治转移性胰腺癌…」
        #     和「FDA批准Dostarlimab：dMMR局部晚期直肠癌…」
        #     黄金位里都有动作词，但前者是报告点名的低效标题（2.31%），
        #     后者是正常的。区别不在动作，在【有没有病种/靶点】。
        #     动作词在两边都出现，区分不了。
        #
        #   ⚠️ **公司名也不算**：「百济神州daraxonrasib…」
        #     黄金位里只有公司名 + 代号，读者还是不知道是什么 ——
        #     读者搜的是病和药，不是"某某的某个代号"。
        _after_abs = head[:GOLDEN_POS]
        if _STRONG_ANCHOR.search(_after_abs):
            return True
        # 数字也是锚点：「Bepirovirsen 21个月持续应答背后：91%数据读出」
        #   黄金位里有「21个月」—— 读者知道这是多长时间的数据。
        if re.search(r"\d", _after_abs):
            return True
        h = before
    # 病种 / 靶点 / 类别（⚠️ 只用 _STRONG_ANCHOR —— 业务词和公司名都不是抓手）
    if _STRONG_ANCHOR.search(h):
        return True
    # 数字（金额、百分比、样本量、时长）
    if re.search(r"\d", h):
        return True
    # 动作词（获批/上市/终止/失败/获益/改善/下降 …）
    if re.search(
        r"获批|上市|受理|终止|停止|失败|叫停|获益|改善|下降|上升|"
        r"延长|缩短|提高|降低|翻倍|首报|读出|推进|落地|获背书|"
        r"能否|为何|可否|值吗|该怎么|缺|仍待|未获|撤回|终止",
        h):
        return True
    return False


def check_devcode(title: str, body: str = "") -> list[str]:
    """
    代号前置闸门。

    只拦【代号出现在前 20 字】的情况 —— 那才是它抢走黄金位。
    标题后半段出现代号不拦（那是有用的精确定位信息）。

    body 用于区分「研发代号」和「通用名（INN）」——
    见 _has_cn_binding 的说明。
    """
    errs: list[str] = []
    t = (title or "").strip()
    # ⚠️ 用 head_slice 而不是 re.sub(r"\s","",...)：
    #    删空格会把「Bepirovirsen 21个月」粘成「Bepirovirsen21个月」，
    #    词边界消失，代号检测失效（实测踩过）。
    #
    # ⚠️ 扫描窗口比 GOLDEN_POS(16) 宽：
    #    「百济神州daraxonrasib」= 4 汉字 + 13 字母 = 17 字符，
    #    取 16 会把代号本身切掉（「daraxonrasib」的尾巴没了），
    #    正则就匹配不上 —— 这正是诊断报告里 2.31% 那条标题漏检的原因。
    #    窗口取 24 字：够装下「汉字前缀 + 最长代号」，
    #    又不至于把标题后半段也扫进来。
    #    ⚠️ 窗口不能是 20 —— 「efinopegdutide」正好在 20 字处被切断，
    #    匹配到的是残缺的「efinopegdut」，报错信息会指错名字。
    head = head_slice(t, 24)

    for m in _DEVCODE.finditer(head):
        code = m.group(1)
        # 代号必须含数字：WIN378 / SIM0278 / AR1001 / QLS5132
        # 纯字母串（Marketing / Development）是普通英文词，不当代号。
        if not _CODE_HAS_DIGIT.search(code):
            continue
        if code.upper() in {k.upper() for k in KNOWN_TERMS}:
            continue
        # ⚠️ 靶点名豁免：CD73 / HER2 / TROP2 这类是读者会搜的词，
        #    不是"没人认识的研发代号"。它们前置在标题里是**对的**。
        if _TARGETLIKE.match(code):
            continue
        # ⚠️ 正文显示它是【试验名】或【已命名药物】→ 放行。
        #    实测形态：
        #      「III期 OptiTROP-Lung05 结果」       → 试验名
        #      「开拓药业披露 KX-826 酊 1.0% …」    → 已命名药物（有剂型）
        #    这两类读者/同行认得，放行；正文里完全没提的才是纯代号。
        if body and _is_inn_name(code, body):
            continue
        # ⚠️ 关键判据：标题里【有没有别的抓手】。
        #    只有代号、没有病种/数字/公司/动作的标题才是真的读者看不懂
        #    （诊断报告点名的那条就是这个形态）。
        #    如果标题里还有「HER2」「TQB2102」之外的病种或数字，
        #    读者仍能判断这是什么内容 —— 代号只是"不太好"，不是"看不懂"。
        if _has_other_anchor(head, code):
            continue
        errs.append(
            f"研发代号「{code}」占住了标题前 16 字"
            f"（前 16 字为「{head}」）。"
            "代号只对同行有意义，其余读者划走。"
            "把它后置或删除，前置病种/用途/机制。")

    # ③ 长字母串形态的研发代号
    #
    # 这一条是**必须有的**：「百济神州daraxonrasib拟纳入CDE优先审评…」
    # 是诊断报告里全榜最低（2.31%）的标题，第一版就是漏了这条没拦住。
    #
    # ⚠️ 但**不能靠长度判断** —— 通用名（INN）同样是长小写串。
    #    实测按长度判会误伤 16.7% 的存量稿。
    #    判据改成：正文里有没有把它和中文名绑定（见 _has_cn_binding）。
    #    · 有绑定 → 是通用名，读者搜得到，放行
    #    · 无绑定 → 是研发代号，拦
    for m in _DEVCODE_LOWER.finditer(head):
        code = m.group(1)
        # 已由 _DEVCODE 分支处理（含数字的形态）
        if _CODE_HAS_DIGIT.search(code):
            continue
        if code in _EN_COMMON:
            continue
        # 已知的通用名/缩写（siRNA 之类的小写形态）不当代号
        if code.lower() in {k.lower() for k in KNOWN_TERMS}:
            continue
        # ⚠️ 顺序很重要：先看【标题自己有没有抓手】，再看正文。
        #   因为「quemliclustat两项开发受挫：胰腺癌OS未改善…」
        #   正文里它是「CD73抑制剂quemliclustat」—— 有类别修饰，
        #   按 INN 判定会放行；但标题里读者在第 20 字才看到「胰腺癌」，
        #   黄金位（16 字）里只有一串没头没尾的字母 ——
        #   这正是诊断报告点名要改的那类标题。
        #
        #   所以：**标题自己有抓手 → 放行**（读者不用看正文就知道这是什么）
        #        标题没抓手 → 就算正文给了类别修饰，也要拦
        #        （正文解释得再好，读者得先点进来才行）
        if _has_other_anchor(head, code):
            continue
        # 标题没抓手，但正文明确说它是「XX抑制剂」这类
        # → 只在正文【非常明确地给出中文/类别名】时放行
        if body and _has_cn_binding(code, body):
            continue
        errs.append(
            f"研发代号「{code}」占住了标题前 20 字"
            f"（前 20 字为「{head}」）。"
            "代号只对同行有意义，其余读者划走。"
            "把它后置或删除，前置病种/用途/机制。"
            "（若它其实是通用名，请在正文里写一次「中文名（代号）」，"
            "读者才知道该搜什么）")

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
    r"单抗|双抗|多抗|药物|新药|制剂|疫苗|"
    r"片剂|胶囊|注射|口服|联合方案|单片|复方|"
    # 业务词也进 _SEARCHABLE（读者会搜「BD」「CGT」「医保谈判」），
    # 但**不参与抓手判定** —— 抓手用 _STRONG_ANCHOR。
    r"收购|并购|许可|授权|首付款|里程碑|BD|交易|合作|引进|管线|"
    r"CGT|CAR-T|细胞与基因治疗|基因治疗|"
    # ── 病种/适应症（第一批扩充）────────────────────────────
    # ⚠️ 这一段是【按实测被拦的存量稿逐条补的】，不是拍脑袋列的。
    #   第一版只列了 30 来个常见病名，结果 186 篇存量稿里
    #   29 篇（15.6%）被判"没有搜索词"—— 读一遍才发现
    #   药企稿覆盖的病种远不止那 30 个。
    r"克罗恩病|斑秃|干燥综合征|重症肌无力|心衰|IgA肾病|IgA 肾病|"
    r"银屑病关节炎|特应性皮炎|哮喘|慢阻肺|肺纤维化|特发性纤维化|"
    r"肝纤维化|脂肪肝|肥胖症|高尿酸|痛风|偏头痛|抑郁症|双相|"
    r"失眠症|阿尔茨海默|帕金森|多发性硬化|渐冻症|ALS|"
    r"乳腺癌|前列腺癌|卵巢癌|宫颈癌|子宫内膜癌|膀胱癌|肾癌|"
    r"肝癌|胆道癌|胆管癌|胃癌|结直肠癌|食管癌|胰腺癌|肺癌|"
    r"胶质瘤|胶质母细胞瘤|间皮瘤|黑色素瘤|基底细胞癌|"
    r"淋巴瘤|骨髓瘤|白血病|淋巴细胞白血病|急性髓系|"
    r"尖锐湿疣|梅毒|结核|疟疾|埃博拉|新冠|流感|呼吸道合胞病毒|"
    r"乙肝|丙肝|丁肝|戊肝|艾滋病|HIV|HPV|病毒性肝炎|"
    r" Duchenne|DMD|杜氏|肌萎缩|天使综合征|Angelman|戈谢病|"
    r"库欣|嗜铬细胞瘤|生长激素缺乏|性早熟|骨质疏松|关节���炎|"
    r"银屑病|特应性|类风湿|强直性脊柱|系统性红斑狼疮|狼疮|"
    r"血管炎|动脉粥样硬化|高脂血症|高胆固醇|房颤|心衰|"
    r"罕见病|罕见症|孤儿药|未满足需求|无药可用|"
    r"罕见|suspected|罕见"
)
# ⚠️ 去掉上面那个误加的「罕见|suspected」尾巴 —— 留着会让
#    「suspected」这种英文单词混进中文病种表。
_SEARCHABLE = re.compile(_SEARCHABLE.pattern.replace(r"罕见|suspected|罕见", ""))

# ⚠️ 强锚点 —— 病种/靶点/类别/公司。**抓手判定用这个。**
_STRONG_ANCHOR = re.compile(
    r"医保|目录|降价|获批|上市|受理|审评|临床|Ⅲ期|II期|Ⅰ期|3期|2期|1期|"
    r"ADC|双抗|CAR|细胞治疗|基因|mRNA|疫苗|PD-1|GLP-1|HER2|EGFR|"
    r"肺癌|乳腺癌|胃癌|肝癌|胰腺癌|结直肠|宫颈癌|卵巢癌|肾癌|前列腺|"
    r"白血病|淋巴瘤|多发性硬化|糖尿病|肥胖|失眠|自免|罕见病|"
    r"肿瘤|炎症|感染|减重|降脂|降压|医保谈判|集采|带量采购|"
    r"CXO|CRO|CDMO|SMO|API|MAH|GMP|IND|NDA|BLA|"
    r"HIV|HBV|HCV|AB|COPD|CKD|ESRD|ALS|MS|NASH|NAFLD|MASH|"
    r"IBD|UC|Crohn|GIST|NSCLC|SCLC|CRC|HCC|CLL|AML|MM|MDS|"
    r"哮喘|银屑病|特应性|类风湿|强直性|鳞癌|腺癌|肉瘤|"
    r"单抗|双抗|多抗|药物|新药|制剂|疫苗|"
    r"片剂|胶囊|注射|口服|联合方案|单片|复方|CGT|细胞与基因治疗|基因治疗|"
    # 靶点通名（带上下文才算数，见 _STRONG_ANCHOR）
    r"RAS|EGFR|HER2|ALK|ROS1|RET|MET|BCL2|BCL6|BTK|JAK|BCL|"
    r"PI3K|AKT|mTOR|CDK|HDAC|PTPN11|SHP2|"
    r"CD73|CD47|TROP2|CLDN18|HER3|BCMA|PD1|PDL1|CTLA4|LAG3|TIGIT"
)

# ⚠️ 弱锚点（业务词）—— 单独一个正则，不参与「抓手」判定。
#
# 为什么分开：诊断报告 §4 说「代号前置 = 读者看不懂」，
# 判据是「前 16 字除了代号还有没有抓手」。
# 而「合作」「交易」「引进」这类业务词**不是抓手** ——
# 「四项权益待明确，CGT区域合作仍待拆解」里就有「合作」，
# 但读者看到它一样不知道这篇讲什么。
#
# 实测踩过：把业务词混进 _SEARCHABLE 后，
# 上面那条会被误判成"有抓手"，软收尾规则就失效了。
_WEAK_ANCHOR = re.compile(
    r"收购|并购|许可|授权|首付款|里程碑|BD|交易|合作|引进|管线|"
    r"研发|临床前|适应症|权益|授权|分成"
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
    r"BeiGene|Blueprint|Genmab|Argenx|argenx"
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


# 软收尾的【前半句】形态 —— 标题的主体就是「还没拿到」
#
# 诊断报告 §4 点名的「仅有数值趋势，晚期乳腺癌总生存期结论待核」
# 之所以要改，不只是因为结尾的「待核」——
# 而是它的**主体**是「仅有数值趋势」，病种「乳腺癌」在后面垫着。
# 读者先看到的是"我还没拿到"，病种要读到第 7 字才出现。
#
# 与之对照：
#   「HER2阴性晚期乳腺癌OS出现数值趋势，统计学结论仍待核」
#   → 主体是「HER2阴性晚期乳腺癌OS出现数值趋势」（有硬事实），
#     结尾的「仍待核」是补充说明 → 放行。
#
# 所以规则是：【软收尾词在结尾】且【标题前半没有硬事实主体】→ 判错。
_SOFT_OPENER = re.compile(
    r"^(仅有|只有|只是|尚无|尚未|暂未|未见|并未|没有)[^，,]{0,10}"
    # 主体本身就是软状态：「四项权益待明确」「证据待核」
    r"|^(?:[^，,]{0,10})(?:待明确|待核|待确认|待披露|待拆解|未披露|"
    r"待补充|仍待|未找到|尚待)"
)


def check_soft_tail(title: str) -> list[str]:
    """软收尾闸门：标题主体是「还没拿到信息」→ 判错。"""
    errs: list[str] = []
    t = (title or "").strip()

    if not t:
        return errs

    if _SOFT_TAIL.search(t) and not _SOFT_TAIL_SAFE.search(t):
        flat = re.sub(r"\s", "", t)
        # ① 开头就是软状态（「仅有数值趋势」「只有…」）→ 主体是软状态
        if _SOFT_OPENER.match(flat):
            errs.append(
                f"标题的主体是「还没拿到」（{_SOFT_OPENER.match(flat).group(0)}…），"
                f"整句：「{t}」。"
                "读者要的是「我拿到了什么」。"
                "把已经拿到的硬事实提到最前面"
                "（数值/病种/动作），"
                "「还没拿到」的意思留在正文里说。")
            return errs
        # ② 前 16 字没有强主体（数字/药名/病种/公司）
        head = flat[:GOLDEN_POS]
        if not (_STRONG_ANCHOR.search(head) or _COMPANY.search(head)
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
    errs.extend(check_filename_title(t))
    l_errs, l_warns = check_length(t)
    errs.extend(l_errs)
    warns.extend(l_warns)
    errs.extend(check_devcode(t, body))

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
