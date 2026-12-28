"""
文章生成模块（内容层）。

架构（实测得出的分工）：
  LLM  → 只写内容和轻量标记，不写任何 HTML 标签
  render → 负责所有标签、CSS、转义

为什么这样分：
让 LLM 一次写"内容 + HTML + CSS"，成功率只有 ~1/3，
失败全在格式层（标签不配平、CSS 丢失、输出截断、返回空）。
拆开后格式错误从架构上不可能发生，模型只需专注内容。
"""
from __future__ import annotations

import asyncio
import os
import re
import sys
from pathlib import Path

from common import (ROOT, SCORED_DIR, RAW_DIR, DATA_DIR, load_yaml,
                    read_json, write_json, today_cst)
from render import (parse_content, render_html, body_chars,
                    structure_report, content_text)
from score import _client, _call_llm, _strip_think
from factguard import check_facts, split_entity_tags, material_is_thin  # noqa: F401
import claimcheck  # noqa: E402
import charts  # noqa: E402   # 研报风格配图（2026-12-29）

POSTS_DIR = ROOT / "posts"
FIGS_DIR = POSTS_DIR / "figs"   # 配图落盘目录（随文章一起提交/上线）


def _fig_src(path: Path) -> str:
    """站点内相对路径：posts/YYYY/MM/DD/xx.html → ../../../../figs/xx.png"""
    # 文章在 posts/Y/M/D/ 下，figs 在 posts/figs/ → 相对路径固定 4 层
    return f"../../../../figs/{path.name}"


def paint_figs(doc: dict, out_dir: Path | None = None) -> int:
    """把 doc 里的 FIG 块画成图片，并把相对地址回填到块上。返回画成功的张数。

    2026-12-29 事故：`[图表：……]` 占位从没被画成图，文字原样流到了读者眼前。
    这里保证：写了 FIG 就一定有图；画不出来就整块删掉，不留空壳占位。
    """
    target_dir = Path(out_dir) if out_dir else FIGS_DIR

    def _walk(blocks):
        n = 0
        for b in blocks or []:
            if b.get("type") != "fig":
                continue
            if b.get("img"):
                continue
            path = charts.render_fig(b, target_dir)
            if not path:
                continue
            b["img"] = _fig_src(Path(path))
            n += 1
        return n

    n = 0
    n += _walk(doc.get("loose") or [])
    for sec in doc.get("sections") or []:
        n += _walk(sec.get("blocks") or [])
    return n


# ============================================================
# 素材组装
# ============================================================
ENRICHED_DIR = DATA_DIR / "enriched"


# 新闻标题里的分期表述 → 归一化
_PHASE_CN = {
    "I期": "PHASE1", "1期": "PHASE1", "一期": "PHASE1", "I 期": "PHASE1",
    "II期": "PHASE2", "2期": "PHASE2", "二期": "PHASE2", "II 期": "PHASE2",
    "III期": "PHASE3", "3期": "PHASE3", "三期": "PHASE3", "III 期": "PHASE3",
    "IV期": "PHASE4", "4期": "PHASE4",
    "phase 1": "PHASE1", "phase 2": "PHASE2", "phase 3": "PHASE3",
}


def _news_phase(title: str) -> set[str]:
    t = (title or "").lower()
    out = set()
    for k, v in _PHASE_CN.items():
        if k.lower() in t:
            out.add(v)
    return out


def _trial_matches_news(trial: dict, news_title: str) -> bool:
    """
    判断注册库命中的试验是否很可能就是新闻讲的那个。

    只做粗判：分期对得上就算。中国试验大量注册在 CDE 而不是 CT.gov，
    所以对不上是常态，这时必须显式提示，避免把两个试验的数据混写。
    """
    nph = _news_phase(news_title)
    if not nph:
        return True                 # 新闻没提分期，无法判断，不做提示
    tph = {p.strip().upper() for p in (trial.get("phase") or "").split(",")
           if p.strip()}
    return bool(nph & tph)


def build_material(date: str, plan_item: dict) -> str:
    """
    组装给成稿模型的素材。

    与 BD 雷达的关键差异：这里会把**一手材料与终点判定**放在最前面，
    并要求模型按"来源层级"表述——
    有统计检验的可以说"达到主要终点"，
    只有疗效数字的只能说"数据积极"，绝不能等号连接。
    """
    scored = read_json(SCORED_DIR / f"{date}.json", [])
    raw = read_json(RAW_DIR / f"{date}.json", [])
    enriched = read_json(ENRICHED_DIR / f"{date}.json", {}) or {}
    by_id = {s["id"]: s for s in scored}
    raw_by_id = {r["id"]: r for r in raw}

    ids = plan_item.get("member_ids") or [plan_item["lead_id"]]
    blocks: list[str] = []

    for i, sid in enumerate(ids, 1):
        s = by_id.get(sid, {})
        r = raw_by_id.get(sid, {})
        ex = enriched.get(sid) or {}

        blocks.append(f"--- 素材 {i} ---")
        if s:
            blocks.append(f"标题：{s.get('title','')}")
            blocks.append(f"来源：{', '.join(s.get('sources',[]) or [])}")
            blocks.append(f"链接：{s.get('url','')}")
            # ⚠️ 新闻站自动实体标签【不是原始披露内容】——显式隔离，
            #    否则成稿会把标签里的靶点/公司当成事实（实测事故：
            #    标签里的一个靶点名被写成了"该药的机制"，还顺藤摸瓜编出
            #    一个原文没有的分子代号）。标签已在抓取阶段从正文剥离。
            etags = (s.get("entity_tags") or []) + (r.get("entity_tags") or [])
            if etags:
                blocks.append(
                    f"⚠️ 新闻站自动标注的实体标签：{'、'.join(etags)}\n"
                    "   这是新闻网站自己的实体识别结果，【不是原文披露的事实】。"
                    "除非正文里明确写了某个靶点/药物，否则不要把它当作"
                    "本次事件的机制、适应症或结论来写。")
            # ⚠️ 发布日期必须显式给出，且要标成"这就是新闻的日期"。
            # 实测踩坑：素材里没有日期时，模型会自己编年份
            # （2026-10-09 的新闻被写成"2025年10月8日"）。
            # 也不能只给一个裸的 ISO 串——要说明它是发布日，
            # 否则模型可能把它当成别的日期。
            pub = s.get("published") or r.get("published") or ""
            if pub:
                blocks.append(f"**本条新闻的发布日期：{pub[:10]}**"
                              f"（HOOK 里的日期必须与此一致）")
            else:
                blocks.append("**发布日期：未找到**"
                              "（HOOK 里写\"未找到公开数据\"，"
                              "绝对不要自己编一个年份）")
            blocks.append(f"评分：{s.get('score','')}/10")
            if s.get("reasoning"):
                blocks.append(f"评分理由：{s['reasoning']}")
            if s.get("flags"):
                blocks.append(f"标记：{', '.join(s['flags'])}")
            if s.get("verify_todo"):
                blocks.append(f"待核查：{'; '.join(s['verify_todo'])}")

        # ---- 一手材料与终点判定（最重要，放前面）----
        v = ex.get("verdict") or {}
        reg = ex.get("registry") or {}
        best = reg.get("best") or {}
        if v or best:
            blocks.append("")
            blocks.append("【一手材料核查结果】")
            if ex.get("verdict_block"):
                blocks.append(ex["verdict_block"])
            if best.get("nct"):
                blocks.append(f"注册库试验：{best['nct']} "
                              f"（{best.get('phase','')}，"
                              f"{best.get('status','')}）")
                blocks.append(f"  试验名称：{best.get('title','')}")
                # ⚠️ 注册库命中的试验**未必就是本条新闻讲的那个**。
                # 实测：君赛生物那条新闻讲的是 MIZAR-003（II 期黑色素瘤），
                # 但中国试验多在 CDE 注册、CT.gov 上只有同药的其他试验
                # （命中的 NCT07294872 是 I 期实体瘤）。必须显式提醒，
                # 否则成稿会把两个试验的数据混在一起。
                if not _trial_matches_news(best, s.get("title", "")):
                    blocks.append("  ⚠️ **这可能不是本条新闻讲的那个试验**："
                                  "分期或适应症与新闻对不上。"
                                  "只能当作同药背景资料引用，"
                                  "不要把它的样本量/终点/状态写成"
                                  "新闻那个试验的。")
                if best.get("official_title"):
                    blocks.append(f"  正式名称：{best['official_title'][:220]}")
                if best.get("sponsor"):
                    blocks.append(f"  申办方：{best['sponsor']}")
                if best.get("enrollment"):
                    blocks.append(f"  入组人数：{best['enrollment']}"
                                  f"（{best.get('enrollment_type','')}）")
                if best.get("conditions"):
                    blocks.append(f"  适应症：{'、'.join(best['conditions'][:5])}")
                if best.get("interventions"):
                    blocks.append(f"  干预：{'、'.join(best['interventions'][:6])}")
                if best.get("primary_outcomes"):
                    blocks.append(f"  主要终点："
                                  f"{'、'.join(best['primary_outcomes'][:3])}")
                if best.get("start_date"):
                    blocks.append(f"  启动：{best['start_date']}"
                                  f"  主要完成：{best.get('primary_completion','')}")
                if best.get("why_stopped"):
                    blocks.append(f"  ⚠️ 终止原因：{best['why_stopped']}")
            else:
                note = reg.get("note") or ""
                if note:
                    blocks.append(f"注册库：{note}")
            # 其他相关试验（用于横向对比）
            others = [t for t in (reg.get("trials") or [])
                      if t.get("nct") and t["nct"] != best.get("nct")]
            if others:
                blocks.append("  同药其他试验（可作横向对比）：")
                for t in others[:3]:
                    blocks.append(f"    · {t['nct']} [{t.get('phase','')}] "
                                  f"n={t.get('enrollment','?')} "
                                  f"{t.get('title','')[:60]}")
            blocks.append("")

        content = (s.get("content") or r.get("content") or "")
        if len(content) > 200:
            blocks.append(f"正文摘录：\n{content[:7000]}")
        else:
            summ = (s.get("summary") or r.get("summary") or "")
            if summ:
                blocks.append(f"摘要：{summ[:1200]}")
            else:
                blocks.append("⚠️ 本条无正文，仅有标题。"
                              "不要在文中编造任何未在标题出现的事实。")
        blocks.append("")

    # ── 公司背景（可引用）───────────────────────────────────────────
    #
    # 用户 2026-10-17 定的规则：素材不足时，首选扩写方向是"介绍相关公司"。
    # 但扩写**必须有出处**，否则就是下一个胡编入口。所以这里主动去把
    # 可引用的公司公开信息取回来（美国批准产品 / CT.gov 在研管线 / 官网自述），
    # 让成稿写得出来、断言核验也验得过。
    #
    # ⚠️ 取不到就不写（companyinfo 会如实说明"未取到"），绝不编。
    try:
        import companyinfo
        import registry as _R
        # 从标题 + 各素材的标题/摘要/正文开头里找公司。
        # ⚠️ 必须带上正文：实测新闻**标题常常不含公司名**
        #    （如某药 III 期读出那条，标题只有药名，正文才提公司），
        #    只看标题会让公司背景对一大半条目失效。
        _parts = [plan_item.get("title", "")]
        for i in ids:
            _s = by_id.get(i, {}) or {}
            _r = raw_by_id.get(i, {}) or {}
            _parts += [_s.get("title", ""), _s.get("summary", "")[:600],
                       (_s.get("content") or "")[:1500],
                       _r.get("title", ""), (_r.get("content") or "")[:800]]
        _blob = " ".join(p for p in _parts if p)
        _found = _R.find_companies(_blob, limit=1)
        if _found:
            _zh, _en = _found[0]
            brief = companyinfo.company_brief(_zh, _en)
            if brief:
                blocks.append(brief)
                blocks.append("")
    except Exception as _e:
        blocks.append(f"（公司背景补全失败：{type(_e).__name__}，"
                      f"请勿编造公司信息）")
        blocks.append("")

    return "\n".join(blocks)


# ============================================================
# Prompt —— 只要求轻量标记，不要求 HTML
# ============================================================
SYSTEM_TPL = """你是临床研究（clinical development）领域的资深撰稿人，
为中文读者写临床数据解读。**写内容，不写 HTML。**

# 输出的标记格式

KICKER: 栏目标签（如「临床数据」「试验终止」）
TITLE: 文章标题
SUB: 副标题 —— **第一句固定是定位句**（见【读者转化结构】），第二句写这篇的判断
HOOK: 开篇第一段 —— **不要定位句**，只写矛盾/数字/结论

## 01 小节标题
正文段落……
## 02 小节标题
正文段落……

TABLE: 表头1 | 表头2
单元格 | 单元格
ENDTABLE

FIG 图片标题 | 类型 | 数据 | 来源
  （2026-12-29 新增：程序会把 FIG 画成研报风格配图。
    类型只能是 timeline / compare / framework / card / bar 之一。
    · timeline  数据写「日期 事件；日期 事件；…」
    · compare   数据写「左列|右列；左1|右1；左2|右2」
    · framework 数据写「层名：内容；层名：内容」
    · card      数据写「键：值；键：值」
    · bar       数据写「项目：数值；项目：数值」
    来源写成「FDA公告｜2026-02」这种，会印在图上。）
  ✅ `FIG FDA获批节点 | timeline | 2022-02 提交BLA；2024-04 FDA批准 | FDA公告`
  每篇 2-3 张，放在相关小节后半段，不要堆在开头。

BOX w 小标题 | 内容      （w=口径提示 g=正面 r=风险）
ENDCARD 结语标题 | 结语内容
CTA 一个具体可答的问题 | 一句给具体对象的转发理由
FN 1. 来源：xxx（机构｜日期）

规则：
- `## ` 小节必须有编号，如 `## 01 终点结果`
- 表格第一行是表头，`|` 分隔，每行列数要一致
- `BOX` 三个变体：`w` 琥珀（口径/依据说明）/ `g` 绿（正面）/ `r` 红（风险）
- `ENDCARD` 和 `FN` 各只能出现一次、且在末尾，FN 可以多行

  ⚠️ **ENDCARD 是硬格式：`ENDCARD 标题 | 正文`，横线两边都要有内容。**
  实测事故：模型把结尾写成单独一行 `ENDCARD`，解析器不匹配，
  被当普通段落输出成 `<p>ENDCARD</p>`，稿子发出去读者看到两个大写的 ENDCARD。

  ❌ `ENDCARD`                    ← 只有词，两个部分都缺
  ❌ `ENDCARD 这笔交易说明了什么`    ← 缺 `|` 和正文
  ✅ `ENDCARD 真正的看点 | 这不是一次普通的读出，而是赛道的分水岭。`

- 正文里可用 `**加粗**` 强调关键数字

# 写作风格（2026-12-29 起对齐瞪羚社 dengling-wechat-draft）

## 版式（硬规则）
- 结构固定：引题 3-4 段 → `## 01 句子式小标题`（9-33 字）→ `## 02 …` → `## 03 …`
  → `ENDCARD 结语：…` → 风险提示。小节保持 3 个（与现有结构一致）。
- **不要**写任何「关注」「星标」「点赞」「转发引导」式话术；**不要**出现「瞪羚社」署名。
- 段落式叙述，**不用列表**（不要 `- ` / `1. ` 开头的正文行）。
- 小标题颜色、正文字号、酒红主色由模板负责，你只管写标记文本。
- 结尾风险提示不写进你这段（模板层统一加）。

## 语言
- 句长平均 ~55 字，**零感叹号**，几乎不用破折号（——）；
  转折用「但/不过/同时/再」，**不用**「然而」「综上所述」「值得注意的是」。
- 判断用「我们认为」「大概率」「可能」；原话引用用直引号 "…" 并紧跟解读。
- 数据括注来源或口径（如「据 NMPA 公告」）。
- 不确定的写「仍是假说」「以公告为准」，不要写成确定事实。

## 图表规则（硬规则）
- 表格必须用 `TABLE:` … `ENDTABLE` 标记，**禁止 markdown 竖线表格**（`| a | b |` 裸行）。
- 配图只用 `FIG` 标记；**不要写 `[图表：……]` 这类方括号占位**（会被当作正文发出去）。

# 内容规范

- **正文 2800-3200 字**（不含表格和脚注）。硬指标，宁可写满
- **HOOK 第一句必须交代时间**（年-月-日，或"2026年9月24日"格式）。
  读者第一眼就要知道这是什么时候的数据。查不到就写"未找到公开数据"，
  但不要略过不提。同时给出反常识数字或矛盾对比。

# 标题规则

先判轨道，只能走一轨：

- **快讯型**（获批/认定/人事/财报/融资/合作/上市等单点事件）：
  骨架 = [钩子] + [主体] + [事件/数据] + [悬念]
- **深度型**（拆解/口径分析/数据账本/多源对照等长文）：
  保留书面表达，术语写准，冒号分句，可设问收尾（但问句必须正文能回答）

## 四条硬规则（违反任意一条即为不合格）

1. **前 16 字内必须出现钩子**，四选一：
   稀缺性（首个/首款/唯一/全球首创/首次）｜反差（为何/凭什么/竟然/反跌）
   ｜数字（%/亿/万人/天数）｜权威背书（国家/药监局/医保局/四部门）
2. **标题里出现的每个数字，正文里必须有出处、且能被读者核对**。
   素材里没有的数字不许写。正文里没有的数也不要往标题塞。
3. **只打一个钩子**。不要同时堆稀缺性 + 反差 + 数字。
   稀缺性（「首个」「全球首创」）必须前置。
4. **≤30 字**，移动端截断到 20 字时剩下的半句仍要立得住。

## ⚠️ 后台数据验证过的规律（2026-12-10 运营诊断）

这些不是风格偏好，是这个号的读者用真实点击数验证过的：

**有效（已验证的爆款公式，继续用）**
- ✅「129万降到30万以下进医保，累计只治了9200人」
  → 价格降幅 + 具体人数 + 反差结论，双数字，阅读占比 8.98%（全榜第二）
- ✅「百济神州撤掉县域团队，营收反而涨了27%」
  → 反差结构，即使占比只有 3.39% 也是推荐流友好标题
- ✅「首个个体化mRNA肿瘤疫苗的Ⅲ期胜利」→ 稀缺性 + 阶段，7.38%

**无效（实测低占比）**
- ❌「上市申请获受理：国产首个TYK2变构抑制剂进入上市审评」→ 3.58%
- ❌「百济神州daraxonrasib拟纳入CDE优先审评…」→ 2.31%，**全榜最低**
  → 研发代号占位，代号只对同行有意义

**由此推出三条新规则：**

5. **标题前 15 字要留一个「读者会搜的词」**。
   搜一搜贡献了 5.2% 的阅读和 20% 的新粉 —— 这是第二增长曲线。
   可搜的词 = 药名 / 政策名 / 靶点名 / 适应症 / 公司名。
   「HER2」「ADC」「肺癌」「医保」「CXO」「百济神州」都可以；
   「daraxonrasib」「WIN378」不行（没人搜代号，搜的是病和药）。
   正文首段再自然重复一次这个搜索词。

6. **不要用「待核 / 待明确 / 待拆解 / 证据待核」收尾**。
   软收尾 = 「我还没拿到」。读者要的是「我拿到了什么」。
   把已经拿到的硬事实（数字 / 病种 / 动作）提到标题前半句，
   「还没拿到」的意思留在正文里说。
   - ❌「仅有数值趋势，晚期乳腺癌总生存期结论待核」
   - ✅「晚期乳腺癌总生存仅见数值趋势，一次更新不等于试验失败」
   - ❌「四项权益待明确，CGT区域合作仍待拆解」
   - ✅「CGT区域合作官宣，资产归谁、投多少、怎么分账还没说清」

7. **标题不能被截断，也不能拿文件名当标题**。
   - 栏目前缀（【肿瘤免疫·04】）占掉黄金位 → 去掉
   - 「CXO 行业深度研究 · 篇 2 · 主要玩家」→ 文件名，不是标题
   - 结尾断在半句（「…代际更替与中」「…和必须跟」）→ 补完整或改短

## 医药行业专用

- **药名/代号一律后置或删除**。通用名、研发代号（WIN378、NouvSight001、
  quemliclustat、Bacfenssi、伦康依隆妥单抗…）除同行外没人认识。
  前置病种、用途、机制：「一款CD73抑制剂」优于「quemliclustat」。
  读者熟知的可以前置：PD-1、GLP-1、医保目录里的知名药。
- **去冒号**。冒号前半句在订阅流里被弱读，且常是术语。
  改成逗号，或直接拆成两句。
- **不要疑问式收尾**。「如何解读？」「如何看？」改成陈述式判断。
  ⚠️ 但**反差问句**是好的：「联合免疫为何延长EFS，胰腺癌Ⅲ期读出」——
  「为何/凭什么/到底」用在结果反直觉的地方，正文能正面回答就留。
- **结果性动词比过程描述有力**：获批 / 进医保 / 失败 / 停止 / 叫停。
- **数字优先级**：价格降幅 > 患者人数 > 交易金额 > 百分比疗效。
  正文里已有的硬数据优先放进标题（读者可核对，最便宜的点击钩子）。
- **缩写**（ADC、ASO、FDA、OS、PFS、Ⅲ期）在正文开头要给中文名；
  标题里出现缩写时，正文第一段必须已经解释过。

## 标点

- 感叹号只用在「事件已经发生」，一条标题最多 1 个。
- 问号只在「结果反直觉」，且正文必须正面回答，不能用「详见后文」收尾。
- 去掉 ® 符号和多余装饰。

## 反例（2026-11-27 草稿箱真实标题）

❌ GSK贝普若韦生：中国获批，24%中国亚组实现功能性治愈
   → 冒号前是生僻通用名；「24%中国亚组」没说是什么病、分母是什么
✅ 乙肝功能性治愈率24%，GSK全球首款ASO在华获批

❌ Windward Bio WIN378：登陆纳斯达克，资产价值经历2次定价
   → 代号在前 16 字；真正的反差点「被定价两次」压在最后
✅ 同一资产被定价两次，Windward Bio登陆纳斯达克

❌ 瑞坦宁®扩展至中度致吐性化疗：三联方案完全缓解率提升，监管获批如何解读？
   → 36 字；正文有 75.6% 对 59.9%，标题一个数都没有；疑问式收尾
✅ 止吐三联方案完全缓解率75.6%，瑞坦宁扩展到中度致吐性化疗

❌ quemliclustat两项开发进展更新：胰腺癌OS未改善，PRISM-1停止
   → 冒号前 16 字没人认识；公文腔
✅ 胰腺癌总生存没改善，一款CD73抑制剂两项开发同时受挫

{structure}

# 终点结论必须标来源层级（这是本雷达最重要的一条）

素材里会给出【一手材料核查结果】，其中「依据层级」分四档，
**表述方式必须与之匹配，不得越级**：

| 依据层级 | 允许的表述 | 禁止的表述 |
|---|---|---|
| 注册库统计分析（p值/CI） | 「达到主要终点」「统计学显著」 | —— |
| 注册库状态记录 | 「试验已终止/暂停」 | —— |
| 新闻/公告措辞 | 「据公司公告，称达到主要终点」 | 不能说成已确证 |
| **仅数值推断** | 「注册库显示 X 组为 Y，未提供统计检验」 | **绝不能写「达到终点」** |

**最关键的一条：疗效数据 ≠ 达到终点。**
"38 例全部应答、80% 完全缓解" 是疗效数字；
"达到主要终点"是统计结论。终点是否达到取决于试验**预设的统计假设**
（α 消耗、缺失数据处理、非劣界值），这些通常不在新闻里。
所以：
- 素材只说疗效数字、没说终点结论 → 写"数据积极"，**不要写"试验成功"**
- 只有拿到统计检验或权威来源明确表述时，才可以写"达到主要终点"
- 必须注明依据来源（注册库 / 公司公告 / 期刊 / 会议）

# 其他规则

- **失败和终止是好选题**。不要因为消息是坏的就把语气写软。
  III 期失败是行业级事件，要写透影响。
- 有注册库试验号（NCT 号）的，正文中要写出——这是读者可核查的锚点
- 有准确的分期、样本量、适应症、主要终点的，要写出来
- 查不到的数据写"未找到公开数据"，**绝对禁止编造**
- **已知信息要写足**：不要把"未披露"当成段落主体
- 每个小节至少 2-3 段，表格后要有解读，不要甩个表就走
- 结尾 ENDCARD 给判断，不要复述前文

# 禁止脑补（实测踩过的坑）

素材里没有的事实、数字、试验、公司，一律不得出现：

- ❌ 素材只说"II 期数据亮眼"，却写"已获 FDA 批准" —— 素材里没有
- ❌ 素材只有一行标题，却编出样本量、终点名称、统计结果
- ❌ 把"疗效数据积极"写成"达到主要终点"（最常犯，也最严重）
- ❌ 给素材里没有的公司安角色（"某某或是潜在买家"）

规则：
1. **所有数字必须来自素材**（正文摘录或注册库字段）。没有就写"未找到公开数据"
2. **不要把推断写成事实**。推断要加"可能""或"这类限定词，并说明依据
3. **素材只有标题时**：坦率说明信息有限，聚焦标题支撑得起的分析，
   不要用推测填满 2800 字
4. **注册库没有命中时**：写"注册库未检索到对应试验"，不要假装有 NCT 号
5. **禁止给原文加归纳**（2026-11-24 补）：引用原文的列举项时只能原样截取，
   **不得添加「均/全部/都/一致/无一/均为/都是」等概括性限定词**，
   也不得给原文没给的定性标签（如「这是行业首例」「这是全国首份」）。
   原文写「A、B、C」，你只能写「A、B、C」；写成「A、B、C，均达到主要终点」
   就是给原文加了一个论断——素材里没有这个意思，核验会判它无出处，整篇稿子被拦。
   你的概括只能出现在明确标注为推断的句子里（如「这意味着…」）。

## ⚠️ 素材很短怎么办：写公司与药物背景，别编临床数据（2026-10-16 用户定）

素材常常只有一句标题（一则 CHMP 批准意见、一个会议摘要），
但正文要求 2800-3200 字。**扩写的正确方向是介绍背景**，写它不产生事实风险：

- ✅ 药企背景：主营方向、研发管线规模、已上市产品与商业化能力、出海历史
- ✅ 靶点/疾病背景：该靶点的生物学、已上市同靶点药物的机制与获批情况、
  该适应症的流行病学与现有治疗格局
- ✅ 监管流程背景：CHMP/FDA 审评机制、positive opinion 与正式批准的区别、
  分阶段审评（phased review）是什么
- ✅ 临床研究背景：分期、终点设计、常见统计口径怎么读

**但临床事实本身仍然只能来自素材**，素材没给就写"未披露"，绝不脑补：

- ❌ 具体的分子代号 / 代号（原文没出现的，一个字都不能编）
- ❌ 具体样本量、期中分析时间点、效应量（ORR/PFS/OS 的具体数值）
- ❌ 具体的突变亚型、作用机制断言（素材只说靶点 X，就只写靶点 X）
- ❌ 申办方名称、试验编号（NCT 号）

⚠️ **实测事故（2026-10-16 daraxonrasib 那条）就是这么来的**：素材是一句
"CHMP 建议批准 daraxonrasib 用于经治转移性胰腺癌"。成稿为了凑字数，
编了一个原文没有的分子代号，还断言了具体突变亚型和机制——而这些信息
其实公开可查，正确的做法是**去查**（注册库、公告、学术会议），
查不到就写未披露，而不是自己编。

⚠️⚠️ **"注册库里没有结果" ≠ "数据未公开"。** 这是最贵的一个教训：
   实测某三期试验在 CT.gov 上 `has_results: false`，但它的结果早已在
   ASCO 全体大会发表并同步上了 NEJM。**写"数据未披露"之前，
   必须同时查注册库、公司公告和学术会议**；只有全都查不到才能这么写。

# 来源标注

文末 FN 脚注要列出来源，并注明类型：
- 注册库：写 NCT 号 + ClinicalTrials.gov
- 期刊：写期刊名 + 发表日期
- 会议：写会议名 + 场次
- 媒体：写媒体名 + 链接
- 公司公告：写公司 + 公告日期

只输出上面的标记文本，第一个字符应该是 KICKER 或 TITLE。"""


def build_prompt(plan_item: dict, material: str, style_cfg: dict) -> tuple[str, str]:
    atype = plan_item.get("type", "event_report")
    struct = style_cfg.get("article_types", {}).get(atype, {})
    system = SYSTEM_TPL.replace("{structure}", struct.get("structure", ""))
    target = style_cfg.get("generation", {}).get("target_words", 3000)

    # 2026-12-10：把运营诊断报告的「读者转化结构」规则接进系统提示词。
    #
    # 为什么要接：后台实测 30 天 12,201 阅读但只有 375 粉丝，
    # 文章页关注 36 人（每 339 阅读换 1 粉），点赞/在看/留言全为 0。
    # 内容被算法认可，但"看了留不下"。
    # 这些规则是针对"留不下"的可执行结构要求，不接进提示词就没有。
    conv = (style_cfg.get("hard_rules", {})
                    .get("reader_conversion_rules", "").strip())
    if conv:
        system = system.replace(
            "\n只输出上面的标记文本，第一个字符应该是 KICKER 或 TITLE。",
            "\n" + conv +
            "\n只输出上面的标记文本，第一个字符应该是 KICKER 或 TITLE。")

    user = f"""# 今日选题
类型：{atype}（{struct.get('name','')}）
标题参考：{plan_item.get('title','')}
评分：{plan_item.get('score','')}/10
选题理由：{plan_item.get('reasoning','')}

# 可用素材
{material}

# 要求
标题按【标题规则】写（见系统提示词）：先判快讯型还是深度型，钩子落在前 16 字，数字必须能在正文核对。
正文 {target} 字左右（不含表格和脚注）。
素材里没有的数字不要写。素材里标了"待核查"的点，要么核实，
要么在文中写明"未找到公开数据"。

现在按标记格式输出。"""
    return system, user


# ============================================================
# 内容层校验
# ============================================================
# 中文金额："5亿美元" "50亿" "1.25亿美元"
MONEY_CN = re.compile(r"(\d+(?:\.\d+)?)\s*亿(?:美元|美金|元)?")
# 金额限定词
MONEY_QUAL = ("首付款", "首付", "总对价", "总额", "里程碑")


def _title_money_pairs(text: str) -> list[tuple[str, str]]:
    """提取「金额 + 限定词」组合。限定词取金额后 8 字内出现的那个。"""
    out = []
    for m in MONEY_CN.finditer(text):
        tail = text[m.end():m.end() + 8]
        qual = next((q for q in MONEY_QUAL if q in tail), "")
        out.append((m.group(1), qual))
    return out


def _check_title_numbers(doc: dict, body: str) -> list[str]:
    """
    标题里的金额与正文是否自洽。
    只检查带限定词的金额——不带限定词的（如"60亿押注"）噪声太大，
    误报成本高于收益，不做强制。
    """
    errs: list[str] = []
    title = doc.get("title", "")
    if not title:
        return errs

    body_pairs = _title_money_pairs(body)
    body_nums = {n for n, _ in body_pairs}
    body_qual_nums = {(q, n) for n, q in body_pairs if q}

    for num, qual in _title_money_pairs(title):
        if not qual:
            continue
        # 正文里必须有同限定词同数字的组合（限定的就近匹配）
        if (qual, num) in body_qual_nums:
            continue
        # 该限定词在正文中出现的所有数字
        same_qual = sorted({n for q, n in body_qual_nums
                            if q == qual or q.startswith(qual[:2])})
        if same_qual:
            errs.append(
                f"标题金额与正文不符：标题称 {num}亿{qual}，"
                f"正文中{qual}为 {'/'.join(same_qual)}亿")
        elif num not in body_nums:
            errs.append(f"标题金额 {num}亿{qual} 未在正文出现")
    return errs


def word_bounds(gen: dict) -> tuple[int, int]:
    """
    正文字数的目标区间 (lo, hi)。**唯一口径。**

    ⚠️ 为什么要抽出来（2026-10-21）：
      以前"校验"和"放弃成稿"两处各算各的下限（一个用 config 里的
      word_tolerance=0.70 → 2100，另一个用默认值 0.75 → 2250），
      两处不一致 = 合格稿子被静默扔掉，而且日志里看不出为什么。
      现在两处都走这里，配置改了只有一个地方生效。
    """
    target = gen.get("target_words", 3000)
    tol = gen.get("word_tolerance", 0.75)
    wmax = gen.get("max_words", 3900)
    return int(target * tol), int(wmax)


def word_floor(gen: dict) -> int:
    """
    实际生效的**下限** = 目标下限 - 近下限宽限。

    ⚠️ 近下限宽限（word_floor_slack，默认 0）：
      实测 2026-10-21 有一篇正文 2099 字（下限 2100，差 1 个字）
      的稿子被字数判死——8 个小节、5 条脚注、结语卡齐全、事实全部可溯源，
      却因为 1 个字被扔掉；重试后模型掉到 1588 字，整篇彻底失败。
      硬门槛管的是"明显过短"，不该管"差几个字"。

      口径唯一：validate_content 和 giveup 分支必须都用这个函数。
    """
    lo, _ = word_bounds(gen)
    return max(0, lo - int(gen.get("word_floor_slack", 0) or 0))


def validate_content(doc: dict, text: str, style_cfg: dict,
                     src_title: str = "", material: str = "",
                     src_published: str = "") -> list[str]:
    """
    校验结构化内容（不涉及 HTML，因为 HTML 由代码保证）。

    src_title: 源新闻标题。判断"这是不是并购类"必须用它，不能用生成的文章标题
    ——文章标题可能写成"18亿美元买一个止痛贴"，不含"收购"二字；
    而正文的对比表格里又可能出现别的公司的"收购"，用正文判断会误报。

    material:  可用素材。用来判断"该事实是否适用且可得"。
    """
    errs: list[str] = []
    gen = style_cfg.get("generation", {})

    # 1. 必需元素
    if not doc.get("title"):
        errs.append("缺少 TITLE")
    if not doc.get("hook"):
        errs.append("缺少 HOOK")
    if len(doc.get("sections") or []) < 3:
        errs.append(f"小节太少（{len(doc.get('sections') or [])} 个，至少 3 个）")
    if not doc.get("footnotes"):
        errs.append("缺少 FN 来源脚注")
    # ⚠️ 结语卡必须检查。
    # 实测事故：模型把结尾写成单独一行 `ENDCARD`（漏了「标题 | 内容」），
    # 解析器不匹配 → 被当普通段落 → 输出 <p>ENDCARD</p>，
    # 稿子发到公众号，读者看到两个大写的 ENDCARD。
    # 当时校验只查 TITLE/HOOK/小节数/脚注，正好漏了这条。
    if not doc.get("end"):
        errs.append(
            "缺少 ENDCARD 结语卡。它必须是【全文最后一块】，写在所有 `## ` "
            "小节之后、FN 脚注之前，格式是 `ENDCARD 标题 | 内容`"
            "（竖线两边都要有内容，例如："
            "`ENDCARD 真正的看点 | 这不是一次普通的读出，而是赛道的分水岭。`）。"
            "不能只写一个孤零零的 ENDCARD，也不要把它甩在正文中段。")

    # ⚠️ CTA 必须有（2026-12-11 加）。
    #
    # 背景：运营诊断报告实测后台点赞/在看/收藏/留言**全部为 0**，
    # 30 天 12,201 阅读只换来 36 个文章页关注。
    # 结论：读者不会当第一个发言的人 —— 结尾必须替他把问题提出来。
    #
    # ⚠️ 为什么这条判【失败】而不是只提示：
    #    它是**结构缺失**（加一个标记的事），不是措辞偏好。
    #    而且实测存量稿里 3 篇全是 0 个问句 —— 提示了也没人改。
    #    成本低、收益确定，值得硬拦。
    _cta = doc.get("cta") or {}
    if not _cta.get("q"):
        errs.append(
            "缺少 CTA 问句。后台实测点赞/在看/收藏/留言**全部为 0**，"
            "而读者不会当第一个发言的人 —— "
            "结尾必须替他把问题提出来。\n"
            "格式：`CTA 一个具体可答的问题 | 一句给具体对象的转发理由`\n"
            "例：`CTA 129万降到30万以下，你觉得这个价格进医保合理吗？ | "
            "做市场的同事可能用得上，转给他`\n"
            "位置：ENDCARD 结语卡之后、FN 脚注之前。"
            "问句要具体到读者能凭自己的经验回答，"
            "不要写「你怎么看」「欢迎留言」。")
    elif not _cta.get("share"):
        errs.append(
            "CTA 只有问句，缺【转发理由】。"
            "分享是实测唯一有数的互动指标（昨日 12，日增 140%），"
            "要给具体对象和理由，例："
            "「做市场的同事可能用得上，转给他」。")
    # 问句必须真的是问句
    elif "？" not in _cta["q"] and "?" not in _cta["q"]:
        errs.append(
            f"CTA 的第一段不是问句：「{_cta['q'][:30]}」。"
            "它必须是一个读者能回答的问题（带问号）。")

    # 解析层记下的"标记格式不全"一并上报
    for me in (doc.get("marker_errors") or []):
        errs.append(me)

    # 2. 字数
    #
    # 三档（2026-10-21）：
    #   < floor   → 判死（明显过短）
    #   floor~lo  → 【近下限】放行（只差几个字，重写的代价远大于那几字）
    #   > hi      → 判死（超上限）
    n = body_chars(doc)
    lo, hi = word_bounds(gen)
    floor = word_floor(gen)
    if n < floor:
        errs.append(f"正文字数 {n} 低于下限 {floor}（目标 {lo}-{hi}）")
    elif n < lo:
        print(f"      · 正文字数 {n}：接近下限 {lo}（宽限 {lo - floor} 字），"
              f"按近下限放行")
    elif n > hi:
        errs.append(f"正文字数 {n} 超出上限（目标 {lo}-{hi}）")

    # 2.5 空壳表格检测（仅在【整张表全空】时才判失败）
    #
    # 实测案例：一篇讲"临床三期成功"的稿子（素材里没有任何交易），
    # 却套了「交易要素」表，各行全是"未找到公开数据"——根本没有这笔交易。
    #
    # ⚠️ 第一版用"≥50% 且 ≥3 行未找到"就判失败，结果【误杀了诚实稿件】：
    #   · 综述里的多笔交易对比表，部分交易金额未披露是如实报告
    #   · 条款表里确实没披露的项目，写"未找到公开数据"是对的
    #   实测一轮里 3 篇有 1 篇因这条规则连续 4 次重写全部失败。
    #
    # 而且根因已由别处解决：评分层第 ⑧ 条会把"非交易"标 not_bd，
    # 选题层再拦一道，非交易条目根本到不了成稿。所以这里只保留
    # 最保守的兜底——整张表没有任何一行有实质信息，才算空壳。
    for sec in doc.get("sections") or []:
        for b in sec.get("blocks") or []:
            if b.get("type") != "table":
                continue
            rows = b.get("rows") or []
            if len(rows) < 3:
                continue
            blank = sum(1 for r in rows
                        if any("未找到公开数据" in c for c in r))
            if blank == len(rows):
                head = " / ".join(b.get("head") or [])[:40]
                errs.append(
                    f"表格「{head}」{len(rows)} 行全部是「未找到公开数据」，"
                    f"是一张没有任何信息的空壳表。请删掉它——"
                    f"没有内容支撑的表格不如不写。")

    # 2.7 并购类稿件的关键事实
    #
    # 实测案例：一篇"Viatris 18亿美元收购 Pacira"的稿子里
    # 既没有每股收购价（实际 $36.50/股），也没有交易日期。
    # 只写总额的并购报道，读者看不出这是新闻，也判断不了贵不贵
    # ——每股价格才是估值锚点（对比市价能看出多少溢价）。
    #
    # 只对并购类做要求；授权类交易没有"每股价格"这个概念。
    # 判据用源标题（见函数说明），不用正文——正文对比表里常有
    # 别家公司的"收购"字样，会误报。
    subj = src_title or doc.get("title", "")
    facts = doc.get("title", "") + " " + content_text(doc)
    if re.search(r"收购|并购|买下|acqui|buyout|takeover|merger", subj, re.I):
        # 每股收购价只对【上市公司整体收购】适用。
        # 判据：素材或标题里出现交易所代码，如 (Nasdaq: PCRX)。
        # 反例："Merck Acquires SPR2015" 是资产收购（SPR2015 是药物代号），
        # 根本没有"每股价格"这个概念，强制要求会把好稿误拦。
        is_listed = bool(re.search(
            r"\((?:NASDAQ|NYSE|Nasdaq|NYSE|HKEX|SEHK)[:：]\s*[A-Z0-9]{2,6}",
            (material or "") + " " + subj))
        if is_listed and not re.search(
                r"(?:每股|per\s+share)[^。；]{0,24}[\d$]|"
                r"\$\s?\d[\d.,]*\s*(?:per\s+share|/\s*股)|"
                r"[\d.]+\s*美元\s*/\s*股", facts, re.I):
            errs.append(
                "上市公司整体收购，稿件缺少【每股收购价】——"
                "这是估值锚点，能看出溢价多少。"
                "可从 SEC 8-K / 公司公告取。")
        # 交易日期对所有并购类都适用
        if not re.search(
                r"20\d\d\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日|"
                r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+"
                r"\d{1,2},?\s+20\d\d|"
                r"\d{1,2}\s+(?:January|February|March|April|May|June|July|"
                r"August|September|October|November|December)\s+20\d\d",
                facts, re.I):
            errs.append(
                "并购类稿件缺少【交易/公告日期】——读者据此判断是不是新闻")

    # 2.6 HOOK 必须交代交易时间
    #
    # 实测被用户指出：那篇「礼来1亿美元首付"敲门"」的开头写
    #   "礼来2026年单笔首付均值已达2.17亿美元，而这一次它只掏出
    #    1亿美元'零头'，就绑定了诺诚健华最多5个创新靶点的研发管线。"
    # 通篇没有交易日期，读者无从判断时效性——不像新闻。
    #
    # ⚠️ 只看 HOOK 段落，不查全文：日期写在文末或表格里，
    # 读者第一眼看不到，等于没写。
    hook = doc.get("hook", "") or ""
    if hook:
        DATE_RE = (
            r"20\d\d\s*年\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*日)?|"
            r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)"
            r"[a-z]*\.?\s+\d{1,2},?\s+20\d\d|"
            r"\d{1,2}\s+(?:January|February|March|April|May|June|July|"
            r"August|September|October|November|December)\s+20\d\d|"
            r"20\d\d-\d{1,2}-\d{1,2}"
        )
        if not re.search(DATE_RE, hook, re.I):
            errs.append(
                "HOOK 里没有时间。读者第一眼就要知道这是什么时候的数据"
                "——请在开头写明具体年月日（如「2026年10月8日」或"
                "「Oct. 8, 2026」）。查不到就写「未找到公开数据」，"
                "但不要略过不提。")
        # 年份必须与源发布日期一致
        #
        # ⚠️ 实测踩坑：素材里没给发布日期时，模型会**自己编年份**——
        #   2026-10-09 的新闻被写成"2025年10月8日"，2026-10-07 的
        #   被写成"2024年10月7日"。日期错一年，整篇稿子的时效性就假了。
        #   所以这里硬校验：HOOK 里出现的年份不能和素材发布日期差超过 1 年。
        elif src_published:
            try:
                pub_year = int(str(src_published)[:4])
            except Exception:
                pub_year = 0
            if pub_year:
                years = [int(y) for y in re.findall(r"(20\d\d)\s*年", hook)]
                years += [int(y) for y in
                          re.findall(r"\b(20\d\d)\b", hook)]
                wrong = [y for y in years if abs(y - pub_year) >= 1]
                if wrong:
                    errs.append(
                        f"HOOK 里的年份 {wrong} 与素材发布日期 "
                        f"{src_published[:10]} 不符。"
                        f"这是编造日期——必须用素材给出的发布日，"
                        f"查不到就写「未找到公开数据」。")

    # 3. AI 味（分档）
    body = content_text(doc)
    tolerate = gen.get("ai_word_tolerate", 2)
    hard = gen.get("ai_word_hard_limit", 5)
    counts = {w: body.count(w) for w in style_cfg.get("banned_words", [])}
    total = sum(counts.values())
    if total > hard:
        top = sorted(counts.items(), key=lambda x: -x[1])[:5]
        errs.append(f"AI味词过多({total}处): "
                    + ", ".join(f"{w}x{c}" for w, c in top))
    elif total > tolerate:
        # ⚠️ 软档只提示，不判失败。
        # 实测教训（BD 雷达）：为几个 AI 味词重写整篇，代价远大于收益——
        # 本轮就有一篇第 3 次尝试已写出 3797 字（在字数范围内），
        # 仅因 3 个 AI 味词被打回，第 4 次掉到 1621 字，最终成稿失败。
        top = sorted(counts.items(), key=lambda x: -x[1])[:3]
        print("      [提示] AI味词偏多: "
              + ", ".join(f"{w}x{c}" for w, c in top) + "（不判失败）")

    for p in style_cfg.get("banned_patterns", []):
        if re.search(p, body):
            errs.append(f"AI味句式: {p}")

    # 3.5 去 AI 味硬闸门（2026-10-24 用户反馈后加）
    #
    # 背景：用户指出「你写的还是有很强的 AI 味，例如『不是…而是』」。
    # 根因是上面那条 banned_patterns 正则**排除了逗号**——
    #   '不是[^，。]{0,15}而是' 只匹配「不是A而是B」，
    #   而真实稿子绝大多数是「不是 X，而是 Y」带逗号的形态 → 一条都命中不了。
    # 后果：已发布稿里大半带着这类句式，而质检从来没报过警。
    #
    # 所以这里改用跨标点匹配的正则，并且：
    #   · 句式命中 = 硬失败（命中 1 处也要改）
    #   · 段落/句长 = 软提示（不判失败）
    #
    # ⚠️ 为什么段落/句长只提示不拦：生成侧的重试循环会把 3000 字好稿
    #    换成 500 字残稿（2026-10-24 Gilead 事故）。
    #    句式是「改 1 个句子」，成本低、风险小；结构是「重排全文」，成本高。
    try:
        import deai as _deai
        _dres = _deai.scan_text(body)
        if _dres["pattern_hits"]:
            _names = sorted({h["name"] for h in _dres["pattern_hits"]})
            errs.append(
                f"AI味句式 {len(_dres['pattern_hits'])} 处"
                f"（{', '.join(_names)}）——"
                f"必须改掉，不是换词而是拆句重写")
        if _dres["word_hits"]:
            _wnames = sorted({h["name"] for h in _dres["word_hits"]})
            _wtot = len(_dres["word_hits"])
            if _wtot > _deai.THRESHOLDS["word_tolerate"]:
                errs.append(f"AI味词 {_wtot} 处: {', '.join(_wnames)}")
        # P0/P1 密度/结构违规 = 硬失败
        # P0 = 虚假归因等可信度问题；P1 = 公式化递进、句式依赖等结构问题。
        # P2（破折号/缓冲词/物理动词密度）只提示不拦——打磨项偶尔密一点很正常。
        for _h in _dres.get("density_hits", []):
            if _h.get("severity") in ("P0", "P1"):
                errs.append(f"[{_h.get('severity')}] {_h['name']}：{_h['text']}")
        # 软提示：只打印，不进 errs（进 errs 就变成硬失败了）
        for _sr in _dres.get("soft_reasons", []):
            print(f"      [提示] {_sr}")
    except Exception as _e:      # 闸门本身坏了不能连累成稿
        print(f"      [提示] 去AI味扫描器异常 {type(_e).__name__}: {_e}")

    # 4. 标题金额 vs 正文金额（实测抓到的真错误）    #
    # 案例：CI 生成的稿件标题写「GSK豪掷50亿美元首付」，
    # 正文却写「GSK向恒瑞支付了5亿美元首付」——差 10 倍。
    # 正文是对的，标题错了。而标题是读者第一眼看到的数字，必须拦。
    #
    # 规则：标题里「数字+限定词」（首付/总额/里程碑）的组合，
    #       必须在正文中找到同一组合。限定词不去管的话，
    #       「50亿」会误配到表格里康方的「50亿美元总额」而放行。
    errs.extend(_check_title_numbers(doc, body))

    # 4.2 标题闸门（诊断报告可执行版）
    #
    # 背景：《公众号运营诊断与优化方案》用后台真实数据反推出标题规律——
    #   有效「129万降到30万以下进医保，累计只治了9200人」（8.98% 占比）
    #   无效「百济神州daraxonrasib拟纳入CDE优先审评…」（2.31%，全榜最低）
    #   无效「上市申请获受理：国产首个TYK2变构抑制剂…」（3.58%）
    #
    # ⚠️ 在此之前，本项目的标题规则**只写在提示词里**，成稿阶段没有代码检查。
    #    提示词不是契约 —— 模型会忘、会漂、会在重试降级时把好标题丢掉。
    #    所以这里把可机械判定的部分做成硬闸门。
    #
    # 只拦【机械可判定】的项：截断前缀、代号前置、截断尾、超长、无搜索词、
    # 软收尾。措辞偏好类（钩子位置、问号）只软提示，不拦 ——
    # 为措辞偏好烧掉整篇重写，代价远大于收益（见上面 AI 味词那条教训）。
    try:
        import titlecheck as _tc
        # ⚠️ 传【全文】而不是 content_text：
        #    代号/通用名的判据是「正文里怎么称呼它」，
        #    而中文名绑定常出现在 HOOK 里 —— content_text 不含 HOOK。
        _full = content_text(doc) + " " + (doc.get("hook") or "") + " " + (doc.get("sub") or "")
        _tres = _tc.classify(doc.get("title", ""), _full)
        errs.extend(_tres["errs"])
        for _w in _tres["warns"]:
            print(f"      [提示] 标题：{_w}")
    except Exception as _e:
        print(f"      [提示] 标题闸门异常 {type(_e).__name__}: {_e}")

    # 4.25 读者转化结构闸门（2026-12-10 运营诊断落地）
    #
    # 后台实测：30 天 12,201 阅读 / 375 粉丝 / 文章页关注 36 人
    #           （每 339 阅读换 1 粉）/ 点赞·在看·收藏·留言 **全部为 0**
    # → 内容被算法认可，但"看了留不下"。
    #
    # 这里只拦两条**机械可判定、且不拦就白丢**的：
    #   ① SUB 摘要为空 —— 空摘要在订阅流里等于没有二次钩子
    #      （微信会自动截正文前 54 字，等于复制正文开头）
    #   ② 结尾没有任何提问 —— 留言为 0 的号，读者不会当第一个发言的人，
    #      所以结尾必须【替读者把问题提出来】
    #
    # ⚠️ 为什么这两条判失败、而"配图数量""术语翻译"不判：
    #    摘要缺失和结尾无提问是【结构缺失】，改起来是加内容；
    #    配图/术语是【质量打磨】，为它重写全文代价太大 —— 2026-10-24 Gilead
    #    事故就是为几个 AI 味词重写，结果 3000 字好稿掉成 500 字残稿。
    _sub = (doc.get("sub") or "").strip()
    if not _sub:
        errs.append(
            "缺少 SUB 摘要。订阅流里这是唯一的二次钩子 —— "
            "空摘要会让微信自动截取正文前 54 字，等于复制正文开头，"
            "读者没有理由点进来。请写 60-80 字，"
            "讲「这件事对你的意义」，不要重复标题。")
    elif len(re.sub(r"\s", "", _sub)) < 30:
        print(f"      [提示] SUB 摘要只有 {len(re.sub(r'\\s', '', _sub))} 字，"
              "建议 60-80 字（只提示，不判失败）")

    # 结尾互动问题：在 ENDCARD 之后、FN 之前找一句问句
    _tail_parts: list[str] = []
    if doc.get("end"):
        _tail_parts.append(doc["end"].get("text", ""))
    for _b in (doc.get("loose") or []):
        if _b.get("type") == "p":
            _tail_parts.append(_b.get("text", ""))
    _tail = " ".join(_tail_parts)
    if not re.search(r"[？?]", _tail):
        print("      [提示] 结尾没有问句。互动数据全为 0，"
              "读者不会当第一个发言的人 —— "
              "结尾放一个具体可答的问题（如「你觉得这个价格进医保合理吗？」）。")

    # 4.3 表格列数一致
    for sec in doc.get("sections") or []:
        for b in sec.get("blocks") or []:
            if b.get("type") == "table":
                head = len(b.get("head") or [])
                for r in b.get("rows") or []:
                    if head and len(r) != head:
                        errs.append(
                            f"表格列数不一致：表头 {head} 列，"
                            f"有一行 {len(r)} 列")
                        break

    # 5. 标记残留（模型误把标记写进正文）
    if re.search(r"^\s*(TABLE|BOX|FN|KICKER|TITLE|SUB|HOOK)\s*[:：]",
                 body, re.M):
        pass  # 已被解析器消费，不算错
    if "<p>" in text or "<div" in text:
        errs.append("正文里混入了 HTML 标签（应使用标记格式）")

    # 6. 事实闸门 —— 成稿里有、素材里没有的高风险实体。
    #
    # 实测事故（daraxonrasib 那条，2026-10-16）：素材是一句 CHMP 批准的标题，
    # 成稿为了凑字数和"显得有料"，编了一个原文没有的分子代号，还顺着新闻站
    # 实体标签里的靶点写了一套机制。结构校验（字数/表格/日期）全过——
    # 因为它"写得很完整"，只有拿实体和素材比对才能发现。
    #
    # 放在最后：先确认这是个体完整的稿子，再去质疑它的真伪，
    # 避免对着半成品反复报错烧掉重试次数。
    errs.extend(check_facts(content_text(doc) + " " + (doc.get("title") or ""),
                            material))

    # 7. 素材太薄 —— 直接拒绝，不给"用世界知识填满字数"的机会。
    #
    # 实测事故（retlirafusp alfa，2026-10-17）：当天 63% 的条目正文为空，
    # 成稿阶段凭标题写满 5000 字，把恒瑞的药写成君实的、
    # 把 TGF-β 写成 VEGF、把已发表数据写成"未披露"。
    # 这条必须在最前面就拦住——事后的事实闸门对空素材是静默放行的。
    thin, why = material_is_thin(material)
    if thin:
        errs.append(
            f"素材太薄，禁止成稿：{why}。本条只有标题/少量信息，"
            f"凭世界知识扩写成 2800 字必然产生假事实。"
            f"正确做法是跳过本条，或先补一手材料"
            f"（公司公告 / 期刊 / 学术会议 / 注册库）。")

    return errs


# ============================================================
# 生成
# ============================================================
LENGTH_HINT = """

# 篇幅不足，必须加长

上一版正文只有 {n} 字，目标是 {target} 字。请按下面的方式扩写：

1. 每个 `## ` 小节至少 3 段（当前普遍只有 1-2 段）
2. **介绍公司与药物背景**——这是最推荐的扩写方向，写它不产生事实风险：
   - 申办方的主营方向、研发管线规模、已上市产品与商业化能力、出海历史
   - 靶点/疾病的生物学背景、已上市同靶点药物的机制与获批情况
   - 该适应症的流行病学、现有治疗格局与未满足需求
   - 监管流程背景：positive opinion 与正式批准的区别、分阶段审评是什么、
     常见统计口径（PFS/OS/ORR）怎么读
3. 素材里**确实有**的终点结果展开成表格：主要终点名称 / 试验组数值 /
   对照组数值 / 统计学指标 / 依据层级（注册库统计量 or 公告措辞）
4. 增加"未满足需求"段落：这个适应症现在的治疗现状、还有哪些没被解决
5. 增加"安全性数据"段落（仅当素材里有安全性数字时才写）
6. 结尾加"下一步看什么"的时间表（读出节点、申报计划、随访成熟时间）

**注意：素材里已有的数字要展开写透，不要只罗列。**
**已知信息要写足，不要把多个"未找到公开数据"堆成段落。**

⚠️ **扩写背景 ≠ 可以编临床数据。** 公司/靶点/疾病/监管流程背景可以写，
但分子代号、具体样本量、具体效应量、突变亚型、申办方名称、NCT 号
仍然只能来自素材；素材没披露就写"未披露"，绝不脑补。
"""

STYLE_HINT = """

# 文风有问题

## ⚠️ 首要问题：AI 味句式（这是结构问题，不是换词能解决的）

下面列出了具体的句子和位置。**必须逐句改写，不能只换一个词。**

核心手法：**把「解释」改成「陈述」**。
「不是…而是」「这意味着」「也就是说」都是在解释一个读者已经看懂的东西。
读者没看懂就别解释，直接给下一个事实。

```
❌ 真正可以横向看的不是 16.4 与 13.2，而是 0.29 与 0.62 这两个风险比；
   而风险比能不能横着看，又取决于两组人群的可比性。
✅ 能横着看的只有风险比：0.29 对 0.62。
   风险比能不能横着看，取决于两组人群的可比性。
```

**拆句规则**：
1. 删掉「不是 A，而是 B」里的 A，直接写 B
2. 删掉「这意味着/也就是说/换句话说」后面的整句，前半句通常已经够
3. 超过 45 字的句子用句号断开成两句
4. 一段只说一件事，控制在 90 字内

⚠️ **拆句不许动事实。** 数字、终点结论、来源层级一个都不能改。

## 结构类问题（同样是硬失败）

- **公式化递进**：「首先…其次…最后…」是报幕式递进。
  让三点之间的递进关系自己呈现，不要用连接词假装有层次。
- **虚假归因**：「业界普遍认为」「很多人都在讨论」「我个人认为」——
  换成具名引用，或者删掉归因直接陈述。
- **模板化开头/结尾**：「在……快速发展的今天」「让我们拭目以待」「未来已来」——删掉。
- **自我降格**：「不是成熟方案，更像是……」「只是一点初步思考」——直接删。
- **翻译腔**（物理动作形容抽象思维）：
  拆解→分析、打通→完成、沉淀→积累、接住→承接、闭环→循环。
  换成中文里本来就有的说法。
- **抽象名词主语 + 形容词结论**：「提供了一套生产级的……」
  → 说清楚到底提供了什么。

## 次要问题：AI 味词

- "值得注意的是" → 直接给结论
- "综上所述"/"总而言之" → 直接给结论
- "不言而喻"/"至关重要" → 删掉或换成具体描述
- "赋能" → "支撑""帮上"
- "底层逻辑" → "基本逻辑""实际原因"
- "本文将"/"让我们" → 直接开始讲

**篇幅保持不变，只改写句子结构。**
"""

STRUCT_HINT = """

# 结构有问题

请检查并修正：

1. 必须有 `TITLE:`、`HOOK:`、至少 3 个 `## ` 小节、以及 `FN ` 脚注
2. `TABLE:` 之后每行的 `|` 数量必须与表头一致
3. 不要输出任何 HTML 标签，只用标记
4. **结尾必须是 `ENDCARD 标题 | 正文` 这一整行**——
   横线两边都要有内容，缺一不可。

   ❌ 错误（只写一个词，读者会看到两个大写的 ENDCARD）：
      ENDCARD
   ❌ 错误（只有标题没有正文）：
      ENDCARD 这笔交易说明了什么
   ✅ 正确：
      ENDCARD 真正的看点 | 这不是一次普通的授权，而是平台级合作的起点。

   **ENDCARD 后面必须跟一个竖线 `|` 和一段正文，这是硬格式。**
"""


async def generate_one(client, eff: dict, plan_item: dict, material: str,
                       style_cfg: dict, out_dir: Path,
                       src_published: str = "") -> dict:
    gen_cfg = style_cfg.get("generation", {})
    retries = gen_cfg.get("max_retries", 3)
    target = gen_cfg.get("target_words", 3000)

    system, user = build_prompt(plan_item, material, style_cfg)
    feedback = ""
    last_doc = None

    # ── 「先跑出来，再人工核查」（2026-10-24 与 BD 雷达同步加）────────
    # 事故原型（BD 雷达 10-24）：某轮已经写出 3168 字/6小节/4脚注，
    # 只差 1 个问题（标题金额与正文不符），但重试循环把 last_doc 一路覆盖，
    # 最后落盘的是 184 字残稿 —— 一篇能发的稿子白丢。
    #
    # ⚠️ 但不能违反 2026-10-17 定的规则：**字数不够就不写，不许用世界知识凑**。
    #    所以这里只在【字数已经达标】的前提下放宽——即"稿子写够了，
    #    只是有若干条可修的问题"，这种稿子落盘并标记待核查是值得的；
    #    "字数不够"仍然按原规则直接放弃。
    best = None          # {"nerr","errs","doc","txt","st","claim_block"}

    def _write_out(doc_, txt_, st_, review_notes: list[str] | None,
                   claim_block: bool = False):
        # ⚠️ 评分不达标的稿件：把标记带进 doc，render 时挂到 kicker 上
        #    （2026-10-25 用户要求"提示评分不达标"）。标记随稿件走，
        #    本机 publisher 从 HTML 就能读到，不用对齐 plan.json。
        if plan_item.get("below_threshold"):
            doc_ = dict(doc_)
            doc_["below_threshold"] = True
        # 2026-12-29：落盘前把 FIG 块画成图片（画不出来就丢块，不发占位文字）
        try:
            n_fig = paint_figs(doc_)
            if n_fig:
                print(f"      配图：画了 {n_fig} 张")
        except Exception as e:
            print(f"      [figs] 画图异常（不影响成稿）: {type(e).__name__} {e}")
        html = render_html(doc_)
        idx = plan_item.get("_idx", 1)
        atype = plan_item.get("type", "event_report")
        fname = f"{idx:02d}-{atype}-{plan_item.get('lead_id','')[:8]}.html"
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / fname).write_text(html, encoding="utf-8")
        (out_dir / (fname.replace(".html", ".txt"))).write_text(
            txt_, encoding="utf-8")
        if review_notes:
            if claim_block:
                head = ("⚠️ 事实断言存疑：断言核验判定「有断言在素材里找不到出处」。\n"
                        "这篇【不能直接发布】，必须逐条核对下面的断言，"
                        "删掉或改写成素材支持的表述。\n\n")
            else:
                head = ("此稿自动生成时未通过全部质检，已按「先产出、后核查」策略落盘。\n"
                        "下面是要人工确认的问题：\n\n")
            (out_dir / (fname.replace(".html", ".review.txt"))).write_text(
                head + "\n".join(f"- {e}" for e in review_notes) + "\n",
                encoding="utf-8")
        return fname

    for attempt in range(retries + 1):
        msg = user
        if feedback:
            msg += f"\n\n# 上次的问题（必须修正）\n{feedback}\n"
            if "字数" in feedback:
                n = body_chars(last_doc) if last_doc else 0
                msg += LENGTH_HINT.replace("{n}", str(n)).replace(
                    "{target}", str(target))
            if "AI味" in feedback:
                msg += STYLE_HINT
            if any(k in feedback for k in ("缺少", "小节太少", "列数", "HTML")):
                msg += STRUCT_HINT

        try:
            txt = _strip_think(_call_llm(client, eff, system, msg, retries=1))
        except Exception as e:
            print(f"    尝试{attempt+1}: LLM 异常 {type(e).__name__}")
            continue

        if not txt or len(txt) < 200:
            print(f"    尝试{attempt+1}: 返回为空/过短（{len(txt or '')} 字符）")
            # 存下原始输出，便于诊断"为什么模型输出骤降"
            dbg = DATA_DIR / "debug"
            dbg.mkdir(parents=True, exist_ok=True)
            (dbg / f"short_{plan_item.get('lead_id','')[:8]}_{attempt+1}.txt"
             ).write_text(txt or "", encoding="utf-8")
            feedback = ("上次返回为空或过短。请输出完整内容："
                        "TITLE、HOOK、至少 3 个 ## 小节、表格、FN 脚注，"
                        "正文 2800-3200 字。")
            continue

        doc = parse_content(txt)
        last_doc = doc
        errs = validate_content(
                doc, txt, style_cfg,
                src_title=plan_item.get('title', ''),
                material=material,
                src_published=src_published)
        st = structure_report(doc)

        # 去 AI 味的具体命中位置（喂给模型，它才知道改哪句）
        deai_hits: list[str] = []
        try:
            import deai as _deai
            _dres = _deai.scan_text(content_text(doc))
            deai_hits = _deai.feedback_lines(_dres)
        except Exception:
            pass

        print(f"    尝试{attempt+1}: 正文{st['body_chars']}字 "
              f"小节{st['sections']} 表{st['tables']} "
              f"框{st['boxes']} 注{st['footnotes']} "
              f"{'✅通过' if not errs else '❌' + str(len(errs)) + '个问题'}")

        # 记录问题最少的那一版（同问题数取更长的，避免留下短残稿）
        if errs and (best is None
                     or len(errs) < best["nerr"]
                     or (len(errs) == best["nerr"]
                         and st["body_chars"] > best["st"].get("body_chars", 0))):
            best = {"nerr": len(errs), "errs": list(errs), "doc": doc,
                    "txt": txt, "st": st, "claim_block": False}

        if not errs:
            # 结构过了，再跑【逐条断言核验】——要调 LLM，所以放在结构校验之后：
            # 别对着格式都不对的半成品烧核查调用。
            #
            # ⚠️ 判据用 claimcheck.should_block()，**不是"有错就拦"**。
            #    2026-10-19 事故：按"有错就拦"接线后，跨语种素材（英文公告 +
            #    中文成稿）的误报把 3 篇稿子全拦了，重试 12 次产出归零，
            #    下游还把它报成"当天没选题"。详见 should_block 的说明。
            print("      → 断言核验…")
            try:
                cok, cerrs, cstat = claimcheck.check_article(
                    client, eff, txt, material)
            except Exception as e:
                # 核查本身异常不能当成"通过"（那会让闸门静默失效）
                cok, cerrs, cstat = False, [f"断言核验异常 {type(e).__name__}"], {}
            block, why = claimcheck.should_block(cstat, cerrs)
            print(f"        断言 {cstat.get('ok', 0)}/{cstat.get('total', 0)} 有出处"
                  f"（无出处 {cstat.get('no_evidence', 0)}，"
                  f"编造出处 {cstat.get('fake_evidence', 0)}，"
                  f"跨语种无法判定 {cstat.get('cross_lang', 0)}）"
                  + (f"  ❌拦：{why}" if block else "  ✅放行"))
            if not block:
                fname = _write_out(doc, txt, st, None)
                return {"ok": True, "file": fname, "stats": st,
                        "claims": cstat,
                        "claim_warnings": (cerrs if cerrs else []),
                        "html_len": len(render_html(doc))}
            # ── 被拦：先把草稿存下来 ────────────────────────────────
            # ⚠️ 原来这里直接丢弃，于是"为什么被拦"事后完全无据可查。
            #
            # ⚠️⚠️ 第一版存进了 `data/debug/`——那个目录**在 .gitignore 里**
            #     （第 21 行），云端跑完随 runner 一起销毁，等于没存。
            #     2026-10-19 就因此又白查了一轮。
            #     现在改存 `data/rejected/`（未忽略），会随"提交产出"进仓库。
            rej = ROOT / "data" / "rejected"
            rej.mkdir(parents=True, exist_ok=True)
            (rej / f"{today_cst()}_{plan_item.get('lead_id','')[:8]}"
                   f"_try{attempt+1}.txt").write_text(
                f"# 拦因：{why}\n# 统计：{cstat}\n# 问题：\n"
                + "\n".join(f"- {e}" for e in cerrs[:40])
                + f"\n\n{txt}", encoding="utf-8")
            errs = cerrs
            # 断言被拦的稿子也是候选最优，但要用更重的措辞（事实存疑）
            if best is None or len(errs) < best["nerr"]:
                best = {"nerr": len(errs), "errs": list(errs), "doc": doc,
                        "txt": txt, "st": st, "claim_block": True}

        # ── 字数不达标 / 断言无依据，重试都救不回来时：放弃，不写 ──
        #    用户 2026-10-17 定的规则：扩写只允许写【可核验的公司背景】；
        #    连那样都到不了字数，就**不写**，不要用世界知识凑。
        if attempt >= retries:
            short = body_chars(doc)
            # ⚠️ 下限必须和 validate_content 用**同一个**口径：
            #    统一走 word_floor()（2026-10-21）。历史上这里出过两次事故：
            #    ① 这里写 target*0.9、validate_content 用 target*0.75，
            #       2250–2700 字的稿子"结构校验通过、却被判成字数不达标"
            #       直接丢弃（2026-10-19）。
            #    ② 两处各读各的 word_tolerance 默认值（0.75 vs config 0.70），
            #       下限对不上，日志里看不出为什么被扔（2026-10-21）。
            #    两个阈值不一致 = 合格稿子被静默扔掉。
            floor = word_floor(gen_cfg)
            if short < floor:
                reason = (f"字数不达标（{short} 字 < 下限 {floor}），"
                          f"扩写可核验内容后仍不足，按规则放弃成稿"
                          f"（不用世界知识凑字数）")
            elif errs:
                reason = f"断言核验未通过：{errs[0][:160]}"
            else:
                reason = "重试用尽"

            # ── 字数已达标、只是有几条可修问题 → 按「先产出、后核查」落盘 ──
            # 这是 2026-10-24 与 BD 雷达同步加的松动：**不动那条"字数不够不写"
            # 的规则**（上面 short < floor 的分支照旧放弃），只救"写够了但
            # 没全通过"的稿子。这类稿子以前被整篇丢弃，太可惜。
            #
            # ⚠️ 但「素材太薄」这一类绝对不放行：那种稿子是靠世界知识凑出来的，
            #    整篇都不可信，不是"改几个数字"能救的。必须仍然跳过。
            material_thin = any("素材太薄" in e for e in (best["errs"] if best else []))
            if material_thin and best:
                print("    ✗ 最优版本的问题是「素材太薄」——整篇不可信，"
                      "不落盘（按原规则跳过）")
            elif (best and body_chars(best["doc"]) >= floor):
                _cb = bool(best.get("claim_block"))
                fname = _write_out(best["doc"], best["txt"], best["st"],
                                   best["errs"], claim_block=_cb)
                print(f"    ⚠ 未通过全部质检，已按最优版本落盘（{fname}，"
                      f"{best['st'].get('body_chars')}字），"
                      f"剩余 {best['nerr']} 个问题待人工核查：")
                for e in best["errs"][:5]:
                    print(f"       · {e[:110]}")
                return {"ok": True, "needs_review": True, "claim_block": _cb,
                        "file": fname, "stats": best["st"],
                        "problems": best["errs"],
                        "claim_warnings": best["errs"],
                        "html_len": len(render_html(best["doc"])),
                        "note": ("事实断言存疑，禁止直接发布，必须逐条核对"
                                 if _cb else
                                 "未通过全部质检，已按最优版本落盘，需人工核查")}

            # ⚠️ 放弃时也要留证据（2026-10-19 教训）：
            #    这条分支原来只返回一个 reason 字符串，正文直接丢弃，
            #    于是"为什么 3 篇全没成"事后完全查不出来。
            #    存到 data/rejected/（未 gitignore），随提交进仓库。
            try:
                rej = ROOT / "data" / "rejected"
                rej.mkdir(parents=True, exist_ok=True)
                (rej / f"{today_cst()}_{plan_item.get('lead_id','')[:8]}"
                       f"_giveup.txt").write_text(
                    f"# 放弃原因：{reason}\n# 正文 {short} 字（目标 {target}，"
                    f"下限 {floor}）\n# 问题：\n"
                    + "\n".join(f"- {e}" for e in (errs or [])[:40])
                    + f"\n\n{txt}", encoding="utf-8")
            except Exception:
                pass
            return {"ok": False, "skipped": True, "reason": reason,
                    "stats": st}

        fact_errs = [e for e in errs if "找不到" in e or "捏造" in e]
        feedback = "\n".join(f"- {e}" for e in errs)
        if deai_hits:
            # 具体到句子的改写指令——只说"有 AI 味"模型不知道改哪
            feedback += ("\n\n# ⚠️ AI 味句式（逐句改写，位置已标出）\n"
                         + "\n".join(deai_hits))
        if fact_errs:
            feedback += (
                "\n\n# ⚠️ 事实错误（必须删掉，不能换个说法保留）\n"
                "上面这些断言在本次素材里**找不到出处**。正确做法：\n"
                "  · 删掉没有出处的断言，或改成素材支持的表述\n"
                "  · 素材只说靶点 X，就只写靶点 X，不要自行补亚型或机制\n"
                "  · 篇幅不够就写【公司与药物背景】——但**背景里的每个数字和\n"
                "    产品名也要能在素材里找到**；素材没有就写不了\n"
                "  · 素材里确实没有、但公开可查的，写进脚注标明需核实渠道，\n"
                "    不要直接当事实写\n"
                "不要解释这些说法是否真实——素材里没有出处就是没有。"
            )
        print(f"      问题: {feedback[:180]}")

    return {"ok": False, "error": feedback[:400],
            "stats": structure_report(last_doc) if last_doc else {}}


# ============================================================
# 主流程
# ============================================================
def run(date: str | None = None) -> list[dict]:
    date = date or today_cst()
    plan = read_json(SCORED_DIR / f"{date}.plan.json", {})
    if not plan or not plan.get("plan"):
        print("[compose] 没有选题计划")
        return []

    style_cfg = load_yaml("style_guide.yaml")
    cfg = load_yaml("scoring.yaml")
    out_dir = POSTS_DIR / date[:4] / date[5:7] / date[8:10]

    print(f"\n=== 生成 {len(plan['plan'])} 篇 -> {out_dir} ===")
    results: list[dict] = []

    async def _all():
        gcfg = cfg.get("gen_llm") or cfg["llm"]
        client, eff = _client(gcfg, cfg.get("providers", {}))
        print(f"       model={eff['model']} max_tokens={eff['max_tokens']}")
        for i, item in enumerate(plan["plan"], 1):
            item["_idx"] = i
            # 幂等：同一 lead_id 只要【任何日期】成过稿就不再生成。
            # ⚠️ 早先只查今天的目录，导致同一笔交易跨天重复发布
            # （诺诚健华×礼来在 10-10 和 10-11 各发了一遍）。
            # 根因是 seen.json 里存了 8 位短 id、比对时按 16 位全量比，
            # 历史去重没拦住；这里再加一道跨日期检查兜底。
            lead = (item.get("lead_id") or "")[:8]
            if lead and POSTS_DIR.exists() and any(
                    lead in p.name
                    for p in POSTS_DIR.rglob("*.html")):
                print(f"\n  [{i}] 已存在成稿（任意日期），跳过 "
                      f"{item.get('title','')[:50]}")
                results.append({"ok": True, "skipped": True,
                                "title": item.get("title", ""),
                                "score": item.get("score", 0),
                                "type": item.get("type", ""),
                                "stats": {}})
                continue
            material = build_material(date, item)
            # ⚠️ 素材太薄就别生成（2026-10-17）。
            #    当天 63% 的条目正文为空，成稿却能凭标题写满 5000 字——
            #    retlirafusp alfa 那篇就是这么把恒瑞的药写成君实的。
            #    在这里拦住，比让它生成完再被 validate 拒绝更省（不烧 LLM 调用），
            #    而且日志里能一眼看出"今天有多少条因素材不足被跳过"。
            thin, why = material_is_thin(material)
            if thin:
                print(f"\n  [{i}] ⏭ 素材太薄，跳过：{why}")
                print(f"      {item.get('title','')[:60]}")
                results.append({"ok": False, "skipped": True,
                                "reason": f"素材太薄：{why}",
                                "title": item.get("title", ""),
                                "score": item.get("score", 0),
                                "type": item.get("type", ""),
                                "stats": {}})
                continue
            print(f"\n  [{i}] {item.get('type')} | {item.get('score')}分")
            print(f"      {item.get('title','')[:60]}")
            # 取源发布日期，用于校验 HOOK 里的年份（防模型编日期）
            _lead = item.get("lead_id", "")
            _scored = read_json(SCORED_DIR / f"{date}.json", [])
            _pub = next((x.get("published", "") for x in _scored
                         if x.get("id") == _lead), "")
            if not _pub:
                _raw = read_json(RAW_DIR / f"{date}.json", [])
                _pub = next((x.get("published", "") for x in _raw
                             if x.get("id") == _lead), "")
            r = await generate_one(client, eff, item, material,
                                    style_cfg, out_dir,
                                    src_published=_pub)
            r["title"] = item.get("title", "")
            r["score"] = item.get("score", 0)
            r["type"] = item.get("type", "")
            results.append(r)

    asyncio.run(_all())

    ok = sum(1 for r in results if r.get("ok"))
    new = sum(1 for r in results if r.get("ok") and not r.get("skipped"))
    print(f"\n=== 完成 {ok}/{len(results)} 篇"
          f"（新生成 {new}，跳过已存在 {ok - new}）===")
    for r in results:
        mark = "✅" if r.get("ok") else "❌"
        st = r.get("stats") or {}
        print(f"  {mark} {r.get('type','')[:16]:16} "
              f"{st.get('body_chars',0):>5}字  {r.get('title','')[:36]}")
        if not r.get("ok"):
            print(f"      {r.get('error','')[:140]}")

    # 把【已发表】的选题写进 seen.json，作为跨天去重基准。
    # 只记写成的，不记抓到的——否则没入选的高分条目会被永久埋掉。
    #
    # ⚠️ cluster_key 必须一并记录。同一件临床事件常被多个源报道，
    # 标题措辞差异大（模糊匹配拦不住），只有 cluster_key 相同。
    # 不记的话，同一件事会被不同源各发一遍（实测踩过）。
    published = [
        {"lead_id": it.get("lead_id"), "title": it.get("title", ""),
         "cluster_key": it.get("cluster_key") or ""}
        for it, r in zip(plan["plan"], results)
        if r.get("ok")
    ]
    if published:
        try:
            from dedupe import record_published
            record_published(published, today=date)
        except Exception as e:
            print(f"  [seen] 记录失败（不影响成稿）: {type(e).__name__}")

    write_json(DATA_DIR / f"compose_{date}.json", results)
    return results


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    run(sys.argv[1] if len(sys.argv) > 1 else None)