"""
渲染层：把 LLM 输出的轻量标记文本，渲染成固定模板的 HTML。

设计动机（实测结论）：
让 LLM 一次完成"写内容 + 写 HTML + 复制 CSS"三件事，成功率只有 ~1/3。
失败全部集中在格式层：标签不配平、CSS 丢失、输出截断。

所以把职责拆开：
  LLM  → 只写内容和轻量标记（不写任何 HTML 标签）
  代码 → 负责所有标签、CSS、转义

这样标签错误和 CSS 丢失从架构上不可能发生。

轻量标记格式（LLM 只需输出纯文本 + 行首标记）：
  KICKER: 栏目名
  TITLE: 主标题
  SUB: 副标题
  HOOK: 钩子（一段）
  ## 01 小节标题
  正文段落……
  ### 子标题
  TABLE: 列1 | 列2 | 列3
  行1 | 行2 | 行3
  ENDTABLE
  BOX w 标签： | 内容
  BOX r 标签： | 内容
  ENDCARD 标题 | 正文
  FN 1. 来源……

⚠️ CTA 标记（2026-12-11 加）：
   运营诊断报告实测后台点赞/在看/收藏/留言**全部为 0**，
   而读者不会当第一个发言的人 —— 结尾必须替他把问题提出来。
   格式：`CTA 一个具体可答的问题 | 一句给具体对象的转发理由`
   例：`CTA 129万降到30万以下，你觉得这个价格进医保合理吗？ | 做市场的同事可能用得上，转给他`
   没有 CTA 标记的旧稿照常解析（向后兼容）。
正文里可用 **加粗**，渲染时会转成 <strong>。
"""
from __future__ import annotations

import html as _html
import re
import sys

# ============================================================
# 固定 CSS（2430 字符，与既有推文风格一致）
# ============================================================
# 2026-12-30：版式改为「瞪羚社 dengling-wechat-draft」风格。
# 依据 ~/.dsh/skills/dengling-wechat-draft/SKILL.md §1 版式硬规则：
#   小标题颜色酒红 #ab1942，正文 15px 黑字白底，段落式叙述、不用列表、不用分隔线。
#   结构：引题 3-4 段 → 01/02/03 → 结语：… → 风险提示（灰字，固定文案）。
# 旧版(16px serif / 棕色 h2 / 红底 HOOK 卡 / 深色 ENDCARD 卡)停用。
CSS = """:root{--bg:#fff;--ink:#1a1a1a;--ink2:#4a4a4a;--faint:#8a8a8a;--rule:#e6e6e3;--wine:#ab1942;--serif:"Noto Serif SC",Georgia,"Songti SC",serif;--mono:"JetBrains Mono",Menlo,monospace}
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:var(--serif);font-size:15px;line-height:1.9;color:var(--ink);background:var(--bg)}
.wrap{max-width:780px;margin:0 auto;padding:48px 24px 80px}
p{margin-bottom:18px;text-align:justify}
.kicker{font-size:12px;font-weight:700;letter-spacing:.18em;text-transform:uppercase;color:var(--wine);margin-bottom:12px}
h1{font-size:26px;font-weight:700;color:var(--wine);line-height:1.4;margin-bottom:24px}
/* 引题/导语：dengling 不用红底卡片、不用斜体副标题 —— 当普通段落渲染 */
.hook{font-size:15px;line-height:1.9;color:var(--ink);margin-bottom:18px}
.lead{margin-bottom:18px}
/* 01 / 02 / 03：数字单独一行，小标题另起一段 —— 颜色酒红，无分隔线 */
.sec-n{font-size:22px;font-weight:700;color:var(--wine);line-height:1.4;margin:38px 0 6px}
.sec-t{font-size:19px;font-weight:700;color:var(--wine);line-height:1.6;margin:0 0 18px}
h3{font-size:16px;font-weight:700;margin:26px 0 10px}
/* 结语：正文样式 + 酒红加粗，不用深色卡片 */
.end{background:transparent;color:var(--ink);padding:0;margin:40px 0 18px;font-size:15px;line-height:1.9}
.end strong{color:var(--wine)}
/* 风险提示：灰字固定块 */
.risk{font-size:13px;line-height:1.85;color:#9a9a9a;margin:10px 0 22px;text-align:left}
/* 来源脚注：灰字小号 */
.fn{font-size:13px;color:var(--faint);margin-top:26px;line-height:1.8;text-align:left}
.box{background:#faf9f7;border-left:3px solid var(--wine);padding:14px 18px;margin:20px 0;font-size:14px;color:var(--ink2)}
.box b{color:var(--ink)}
.box p{margin-bottom:6px;text-align:left}
.w{background:#faf9f7;border-left-color:var(--wine)}
.g{background:#f3f7f3;border-left-color:#4a7c4e}
.r{background:#fdf4f5;border-left-color:var(--wine)}
table{width:100%;border-collapse:collapse;margin:20px 0;font-size:13px}
th{background:#f4f2ef;color:var(--ink);text-align:left;padding:9px 11px;font-weight:600;font-size:12.5px;border-bottom:1px solid var(--rule)}
td{padding:9px 11px;border-bottom:1px solid var(--rule);vertical-align:top}
tbody tr:nth-child(even){background:#fafaf8}
.m{font-variant-numeric:tabular-nums;font-family:var(--mono);font-size:12.5px}
.foot{font-size:12px;color:var(--faint);margin-top:7px}
strong{font-weight:700}
@media(max-width:720px){.wrap{padding:26px 16px 56px}}"""

# dengling skill §1：风险提示固定文案（模板层统一加，模型不得自己写）
RISK_TEXT = ("风险提示： 本文仅基于公开信息讨论相关行业及公司经营情况，"
             "不构成任何投资建议，也不作为买卖决策的依据。股票投资需综合考虑"
             "公司基本面、估值水平、管理层能力及市场环境等多重因素。文中观点"
             "存在时效性与认知局限，请投资者独立判断、审慎决策并自行承担风险。")


# ============================================================
# 解析
# ============================================================
RE_KICKER = re.compile(r"^KICKER\s*[:：]\s*(.+)$", re.I)
RE_TITLE = re.compile(r"^TITLE\s*[:：]\s*(.+)$", re.I)
RE_SUB = re.compile(r"^SUB\s*[:：]\s*(.+)$", re.I)
RE_HOOK = re.compile(r"^HOOK\s*[:：]\s*(.+)$", re.I)
RE_H2 = re.compile(r"^##\s+(\d{1,2})?\s*[.、:：]?\s*(.+)$")
RE_H3 = re.compile(r"^###\s+(.+)$")
# 2026-12-29：模型照 FIG 的写法把 TABLE 写成 `TABLE 表头 | 列 | ...`（无冒号），
# 旧正则要求必须有冒号 → 解析失败 → 整张表被当普通段落。冒号改为可选。
RE_TABLE = re.compile(r"^TABLE\s*[:：]?\s*(.*)$", re.I)
RE_ENDTABLE = re.compile(r"^ENDTABLE\s*$", re.I)
RE_BOX = re.compile(r"^BOX\s+([wgr])\s+(.+?)\s*[|｜]\s*(.+)$", re.I)
RE_ENDCARD = re.compile(r"^ENDCARD\s+(.+?)\s*[|｜]\s*(.+)$", re.I)
# CTA 标记（2026-12-11）：结尾三件套里的「具体问题」+「转发理由」
RE_CTA = re.compile(r"^CTA\s+(.+?)\s*[|｜]\s*(.+)$", re.I)
RE_FN = re.compile(r"^FN\s+(.+)$", re.I)

# ---- 图块 + markdown 表格（2026-12-29）----
# 事故：模型没按 `TABLE:` 标记写，直接输出 markdown 竖线表格，
# 旧解析器把每行当普通段落 → 读者看到的是 <p>| 列1 | 列2 |</p>。
# 另外正文里 5 处 `[图表：……]` 占位没人画图，原样流到读者眼前。
RE_FIG = re.compile(r"^FIG\s+(.+)$", re.I)


def _parse_fig(line: str) -> dict | None:
    """解析 `FIG 标题 | 类型 | 数据 | 来源`。

    数据里可能含 `|`（compare 类型左右列），所以不能直接按正则分组切：
    先按最后一个 `|` 切出来源，再从前面依次切标题、类型，剩下全是数据。
    """
    m = RE_FIG.match(line.strip())
    if not m:
        return None
    body = m.group(1).strip()
    if "|" not in body and "｜" not in body:
        return None
    # 统一成全角以外的分隔符以便切分
    body = body.replace("｜", "|")
    left, sep, source = body.rpartition("|")
    if not sep:
        return None
    bits = [b.strip() for b in left.split("|", 2)]
    if len(bits) < 3:
        return None
    title, kind, data = bits[0], bits[1], bits[2]
    if not title.strip():
        return None
    return {"type": "fig", "title": title.strip(),
            "kind": kind.strip(), "data": data.strip(),
            "source": source.strip()}
RE_CHART_PLACEHOLDER = re.compile(
    r"^[\[【]\s*(?:图表|图|配图|插图|图说)\s*[:：](.+?)[\]】]\s*$")
RE_MD_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$")
RE_MD_ROW = re.compile(r"^\s*\|.*\|\s*$")


def _is_md_table_row(s: str) -> bool:
    return bool(RE_MD_ROW.match(s)) and s.count("|") >= 2


def _md_cells(s: str) -> list[str]:
    s = s.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def _inline(text: str) -> str:
    """转义 HTML，再把 **加粗** 和 `代码` 转成标签。"""
    t = _html.escape(text, quote=False)
    t = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", t)
    t = re.sub(r"`([^`]+)`", r'<span class="m">\1</span>', t)
    return t


def _split_row(line: str) -> list[str]:
    parts = re.split(r"\s*[|｜]\s*", line.strip())
    return [p.strip() for p in parts]


def _merge_split_markers(text: str) -> str:
    """
    把「标记词单独一行、内容在下一行」的写法合并回一行。

    # 为什么需要这个（2026-10-15 事故）

    提示词里已经反复强调 `ENDCARD 标题 | 内容`，还给了 ❌/✅ 对照，
    但模型仍然经常写成两行：

        ENDCARD
        真正的看点 | 这不是一次普通的读出，而是赛道的分水岭。

    RE_ENDCARD 要求标记后必须有竖线，所以第一行匹配不上，
    掉进下面的"裸标记行"分支 → marker_errors → 整篇作废。
    **结果就是内容其实完全写对了，仅仅因为换了个行就被判死。**

    实测那天 3 篇 × 4 次重试 = 12 次机会全部耗在这一个格式问题上，
    最后 0 篇成稿 —— 而选题明明有 3 篇。

    # 修法：在解析前做一次"缝合"，而不是报错

    宽松只放在【解析】这一层，【输出】那层仍然严格：
    缝合后照样走 RE_ENDCARD，生成的还是正规结语卡，
    读者看到的 HTML 不受影响。
    真正内容缺失（下一行也没有 `|`）的，仍然照旧报错。

    只对 ENDCARD / TABLE / BOX / FN 这些"标签 | 内容"型标记做，
    TITLE/HOOK/KICKER 那几个后面接的是多行正文，不能这么缝。

    # 2026-10-21 扩展：裸 ENDCARD + 下一行【没有竖线】

    实测 2026-10-21 有一篇稿子把 `ENDCARD` 甩在【正文中段】两次
    （都在一个 BOX 之后），每次后面跟着一段正文，整篇从头到尾没有结语卡，
    于是同时吃了三条错：两条"标记行格式不全" + 一条"缺少 ENDCARD 结语卡"。

    这次扩展按**位置**分两种处理，绝不吞正文：

    · 位置在【全文末尾】（后面只剩 FN 脚注/空行）→
      下一行那段就是结语本身，把它提升成正规结语卡
      （标题沿用最后一个小节标题，没有就用"结语"）。
      这是真正的可恢复场景：内容本来就在，只是标记写歪了。

    · 位置在【正文中段】→ 它不是结语卡（模型把它当成小节收尾用了）。
      只丢这个标记词，**不吞后面的正文**（吞了等于删正文），
      真正的病根"全文没有合规结语卡"交给 validate_content 报错，
      并在提示里说清楚"结语卡必须放在全文最后"。
    """
    out: list[str] = []
    lines = text.split("\n")

    # ---- 先定位"全文最后一行有实质内容的行"（FN 脚注不算内容）----
    # 用来判断裸 ENDCARD 是在末尾还是在正文中段。
    last_content = -1
    for i, raw in enumerate(lines):
        s = raw.strip()
        if not s or re.match(r"^FN\b", s, re.I):
            continue
        last_content = i

    # ---- 最后一个小节的标题（给补出来的结语卡当标题用）----
    end_title = ""
    for raw in lines:
        m = re.match(r"^##\s+(?:\d+\s+)?(.+?)\s*$", raw.strip())
        if m and m.group(1).strip():
            end_title = m.group(1).strip()

    # 只处理这三个「标记 标题 | 内容」型的；TITLE/HOOK/KICKER 后面接的是
    # 多行正文，不能这么缝（缝了反而把正文吞掉）。
    for i, raw in enumerate(lines):
        s = raw.strip()
        m = re.match(r"^(ENDCARD|TABLE|BOX)\s*$", s, re.I)
        if m:
            kind = m.group(1).upper()
            # ⚠️ 必须**跳过空行**再找内容（2026-10-19 补充）：
            #    原来只看紧邻的下一行，于是
            #        ENDCARD
            #        <空行>
            #        真正的看点 | 内容……
            #    这种形态找不nxt → 不缝合 → 掉进"裸标记"分支 → 整篇作废。
            #    实测 10-19 有一篇 2318 字（已过 2100 字数下限）
            #    就因为这一处被判死。
            j = i + 1
            while j < len(lines) and not lines[j].strip():
                j += 1
            if j < len(lines):
                nxt = lines[j].strip()
                is_marker = re.match(
                    r"^(ENDCARD|ENDTABLE|TABLE|BOX|FN|KICKER|TITLE|SUB|HOOK)\b",
                    nxt, re.I)
                # 下一行必须有竖线，且不是又一个标记行，才值得缝
                if "|" in nxt and not is_marker:
                    out.append(f"{kind} {nxt}")
                    lines[j] = ""            # 内容行已消费
                    for k in range(i + 1, j):  # 中间的空行也一并清掉
                        lines[k] = ""
                    continue
                # ---- 2026-10-21：裸 ENDCARD + 下一行没有竖线 ----
                if kind == "ENDCARD" and not is_marker:
                    if j == last_content:
                        # 在全文末尾 → 这一段就是结语，提升成正规结语卡
                        title = end_title or "结语"
                        out.append(f"ENDCARD {title} | {nxt}")
                        lines[j] = ""
                        for k in range(i + 1, j):
                            lines[k] = ""
                        continue
                    # 在正文中段 → 只丢标记词，**不吞正文**
                    continue
        out.append(raw)
    return "\n".join(out)


def parse_content(text: str) -> dict:
    """
    把轻量标记文本解析成结构化内容。
    容错：标记缺失时退化为普通段落，绝不抛异常。
    """
    # 剥掉可能的 markdown 代码块包裹
    text = re.sub(r"^\s*```(?:[a-z]*)?\s*\n", "", text.strip())
    text = re.sub(r"\n\s*```\s*$", "", text)

    doc: dict = {
        "kicker": "", "title": "", "sub": "", "hook": "",
        "sections": [], "end": None, "footnotes": [],
        "cta": None,           # CTA 标记（2026-12-11）：结尾三件套的后两件
        "loose": [],           # 标记之外的散段落
    }
    cur_sec: dict | None = None
    in_table = False
    table_head: list[str] = []
    table_rows: list[list[str]] = []

    def _flush_table():
        nonlocal in_table, table_head, table_rows
        if in_table and (table_head or table_rows):
            blk = {"type": "table", "head": table_head, "rows": table_rows}
            _append_block(blk)
        in_table, table_head, table_rows = False, [], []

    def _append_block(blk: dict):
        if cur_sec is not None:
            cur_sec["blocks"].append(blk)
        else:
            doc["loose"].append(blk)

    # ⚠️ 先缝合"标记单独成行、内容在下一行"的写法（见 _merge_split_markers 的说明）。
    #    不做这一步的话，模型换行写的 ENDCARD 会被判成裸标记 → 整篇作废。
    lines = _merge_split_markers(text).split("\n")
    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        s = line.strip()
        i += 1
        if not s:
            continue

        # ---- markdown 竖线表格：3 行起（表头 + 分隔行 + ≥1 数据行）----
        # 2026-12-29：模型没按 TABLE: 写，整张表被当普通段落 →
        # 读者看到 `<p>| 列1 | 列2 |</p>`。
        if _is_md_table_row(s):
            j = i
            rows = [s]
            while j < len(lines):
                t = lines[j].strip()
                if not t or not _is_md_table_row(t):
                    break
                rows.append(t)
                j += 1
            # 必须有分隔行（| --- | --- |）才认定是 markdown 表格
            has_sep = any(RE_MD_TABLE_SEP.match(r) for r in rows[:2])
            if has_sep:
                head = _md_cells(rows[0])
                body = [_md_cells(r) for r in rows[1:]
                        if not RE_MD_TABLE_SEP.match(r)]
                head = [c for c in head]
                if head or body:
                    _append_block({"type": "table",
                                   "head": head, "rows": body})
                i = j
                continue
            # 没有分隔行 → 不是 markdown 表格，退化为普通段落（逐行处理）
            _append_block({"type": "p", "text": s})
            continue

        if in_table:
            if RE_ENDTABLE.match(s):
                _flush_table()
                continue
            # 2026-12-29：模型漏写 ENDTABLE 时不能把整篇都当表格。
            # 只要出现【结构标记行】就自动闭合当前表，并把这行交给后面的分支重解析。
            # 判据：该行不是「纯数据行」（没有 | 分隔）且像标记（## / BOX / ENDCARD /
            # CTA / FN / FIG / TABLE 开头）。
            _is_marker = bool(
                RE_H2.match(s) or RE_H3.match(s) or RE_BOX.match(s)
                or RE_ENDCARD.match(s) or RE_CTA.match(s) or RE_FN.match(s)
                or RE_TABLE.match(s)
                or (s.upper().startswith("FIG ") and "|" not in s[:20])
                or re.match(r"^(ENDCARD|ENDTABLE|TABLE|BOX|FN|KICKER|TITLE|"
                            r"SUB|HOOK|CTA)\b\s*$", s, re.I))
            if _is_marker:
                _flush_table()
                # 不 continue：让这一行走下面正常解析
            else:
                row = _split_row(s)
                if not table_head:
                    table_head = row
                else:
                    table_rows.append(row)
                continue

        if m := RE_KICKER.match(s):
            doc["kicker"] = m.group(1).strip(); continue
        if m := RE_TITLE.match(s):
            doc["title"] = m.group(1).strip(); continue
        if m := RE_SUB.match(s):
            doc["sub"] = m.group(1).strip(); continue
        if m := RE_HOOK.match(s):
            # 2026-12-30 dengling 版式：HOOK 是多行引题，标记行的内容 + 之后
            # 直到下一个标记/小节为止的普通段落，全部归入 hook（引题段落）。
            doc["hook"] = m.group(1).strip()
            continue

        # 2026-12-30：雷达标签行泄漏（正文里出现裸 `FIG …` / `card` / `timeline`
        # 等），一律丢弃，绝不当普通段落输出给读者。
        if s.split()[0].lower() in ("card", "timeline", "compare", "framework", "bar") \
                and len(s.split()) == 1:
            continue

        if m := RE_TABLE.match(s):
            in_table = True
            inline_head = m.group(1).strip()
            if inline_head:
                table_head = _split_row(inline_head)
            continue
        if RE_ENDTABLE.match(s):
            _flush_table(); continue

        if m := RE_BOX.match(s):
            _append_block({"type": "box", "variant": m.group(1).lower(),
                           "label": m.group(2).strip(),
                           "text": m.group(3).strip()})
            continue
        if m := RE_ENDCARD.match(s):
            doc["end"] = {"h4": m.group(1).strip(), "text": m.group(2).strip()}
            # ⚠️ 这里原来**漏了 continue** —— 2026-12-11 加 CTA 时发现的。
            #    后果：ENDCARD 那行既被解析成结语卡，又继续往下走，
            #    被当成普通段落再输出一次 →
            #    正文里出现一行字面量「ENDCARD 标题 | 内容」。
            #    存量稿的 HTML 里其实一直有这行脏字符（之前没人细看）。
            continue
        if m := RE_CTA.match(s):
            # CTA 问句 | 转发理由
            doc["cta"] = {"q": m.group(1).strip(), "share": m.group(2).strip()}
            continue
        if m := RE_FN.match(s):
            doc["footnotes"].append(m.group(1).strip()); continue

        # ---- FIG 图块（2026-12-29）----
        # `FIG 标题 | 类型 | 数据 | 来源`
        if s.upper().startswith("FIG "):
            fig = _parse_fig(s)
            if fig:
                _append_block(fig)
                continue
            # 解析失败的 FIG 行也丢掉，绝不漏成正文段落
            continue
        # ---- 遗留的 `[图表：……]` 占位：绝不能当正文发出去 ----
        # 2026-12-29 事故：5 处占位被原样推到读者眼前。
        # 没有配图能力的稿件宁可丢掉占位，也不发空壳文字。
        if RE_CHART_PLACEHOLDER.match(s):
            continue

        if m := RE_H3.match(s):
            _append_block({"type": "h3", "text": m.group(1).strip()})
            continue
        if m := RE_H2.match(s):
            cur_sec = {"n": (m.group(1) or "").strip(),
                       "title": m.group(2).strip(), "blocks": []}
            doc["sections"].append(cur_sec)
            continue

        # ---- 光秃秃的标记行：必须报错，不能当普通段落 ----
        #
        # ⚠️ 实测事故：模型把结尾写成了单独一行 `ENDCARD`（漏了「标题 | 内容」），
        #    而上面的 RE_ENDCARD 要求有竖线，于是**不匹配**，
        #    这行就掉进"普通段落"分支，最终输出成 <p>ENDCARD</p>——
        #    稿子发到公众号，读者看到的是两个大写的 ENDCARD。
        #    校验层当时只查 TITLE/HOOK/小节数/脚注，没查结语卡，也没拦住。
        #
        #    现在显式识别"像标记但格式不全"的行，记进 marker_errors，
        #    交给 validate_content 判失败并触发重写。
        #    （静默降级比报错危险得多——错误会一路流到读者眼前。）
        bare = re.match(r"^(ENDCARD|ENDTABLE|ENDCARD|TABLE|BOX|FN|KICKER|"
                        r"TITLE|SUB|HOOK)\b\s*$", s, re.I)
        if bare:
            kind = bare.group(1).upper()
            # ⚠️ 裸 ENDCARD 不再记 marker_errors（2026-10-21）。
            #    理由：裸 ENDCARD 本身没有信息量，只有两种情况：
            #      ① 重复的裸标记——doc["end"] 已有内容，本来就该忽略
            #         （2026-10-19 实测：模型写完合规结语卡，末尾再甩一个
            #          裸 ENDCARD，为此把一篇 2318 字的合格稿判死）；
            #      ② 模型把结语卡甩在正文中段（2026-10-21 实测甩了两次）。
            #    两种情况真正的病根都是同一个：**全文没有合规的结语卡**，
            #    而 validate_content 的"缺少 ENDCARD 结语卡"已经能说清楚，
            #    这次还补上了"必须放在全文最后、FN 之前"。
            #    再叠一条"标记行格式不全：'ENDCARD'"只会把重写提示搞得更啰嗦，
            #    模型却看不出到底该改什么（2026-10-21：4 次重试没改对）。
            #    注意：裸 ENDCARD 绝不能流进正文（那是 <p>ENDCARD</p>，
            #    读者会看到两个大写 ENDCARD），这里直接丢弃标记词即可。
            if kind == "ENDCARD":
                continue
            doc.setdefault("marker_errors", []).append(
                f"标记行格式不全：{s!r}（应写成 `关键词 标题 | 内容`）")
            continue

        # 普通段落
        _append_block({"type": "p", "text": s})

    _flush_table()
    return doc


# ============================================================
# 渲染
# ============================================================
def _render_blocks(blocks: list[dict]) -> list[str]:
    out: list[str] = []
    for b in blocks:
        t = b.get("type")
        if t == "p":
            out.append(f"<p>{_inline(b['text'])}</p>")
        elif t == "h3":
            out.append(f"<h3>{_inline(b['text'])}</h3>")
        elif t == "box":
            v = b.get("variant", "w")
            label = _inline(b.get("label", ""))
            txt = _inline(b.get("text", ""))
            lbl = f"<b>{label}</b>" if label else ""
            out.append(f'<div class="box {v}"><p>{lbl}{txt}</p></div>')
        elif t == "table":
            head = b.get("head") or []
            rows = b.get("rows") or []
            if not head and not rows:
                continue
            parts = ['<table>']
            if head:
                parts.append("<thead><tr>"
                             + "".join(f"<th>{_inline(c)}</th>" for c in head)
                             + "</tr></thead>")
            parts.append("<tbody>")
            for r in rows:
                parts.append("<tr>"
                             + "".join(f"<td>{_inline(c)}</td>" for c in r)
                             + "</tr>")
            parts.append("</tbody></table>")
            out.append("".join(parts))
        elif t == "fig":
            # FIG 块：画好的图挂在 img 上；没画出来就不输出（绝不发占位文字）
            src = b.get("img") or ""
            if not src:
                continue
            cap = b.get("title") or ""
            alt = _html.escape(cap, quote=True)
            safe_src = _html.escape(src, quote=True)
            # 写法对齐 dengling skill：section 包裹 + src/data-src 双份
            out.append(
                '<section style="text-align:center;margin:22px 0;">'
                f'<img src="{safe_src}" data-src="{safe_src}" alt="{alt}" '
                'style="width:100%;display:block;">'
                + (f'<p style="font-size:12px;color:#8a8f99;'
                   f'margin-top:6px;text-align:left;">{_inline(cap)}</p>'
                   if cap else "")
                + "</section>")
    return out


def render_html(doc: dict, lang: str = "zh-CN") -> str:
    """把结构化内容渲染成完整 HTML（标签与 CSS 由代码保证）"""
    body: list[str] = ['<article class="wrap">']

    if doc.get("kicker"):
        kicker = doc["kicker"]
        # ⚠️ 评分不达标的稿件：在 kicker 后挂标记（2026-10-25 用户要求）。
        #    标记与稿件同源——站点可见，本机 publisher 从 kicker 文本就能读到
        #    并写进飞书卡片，不会出现"标记和稿件对不上"。
        if doc.get("below_threshold"):
            kicker = f"{kicker} · 评分不达标"
        body.append(f'<div class="kicker">{_inline(kicker)}</div>')
    body.append(f'<h1>{_inline(doc.get("title", ""))}</h1>')
    # 2026-12-30 dengling 版式：SUB 里旧的「医药数据复核｜每周二、四更新。只写能
    # 查证的结论…」模板头去掉，只留判断句（dengling 模板没有这句模板腔）。
    if doc.get("sub"):
        _sub = doc["sub"]
        _sub = re.sub(r"^医药数据复核\s*[｜|]?\s*每周二、四更新\s*。\s*", "", _sub)
        _sub = re.sub(r"^只写能查证的结论[^。]*。\s*", "", _sub)
        _sub = re.sub(r"^医药数据复核[^。]*。\s*", "", _sub)
        doc["sub"] = _sub.strip()
    # 2026-12-30 dengling 版式：SUB 不再单独输出斜体副标题，并进引题第一段
    # （dengling 模板是「引题 3-4 段」，没有斜体 SUB 一行）。
    if doc.get("sub"):
        body.append(f'<p class="lead">{_inline(doc["sub"])}</p>')
    if doc.get("hook"):
        body.append(f'<p class="hook">{_inline(doc["hook"])}</p>')

    body.extend(_render_blocks(doc.get("loose") or []))

    for sec in doc.get("sections") or []:
        n = sec.get("n") or ""
        # dengling 版式：`01` 单独一行，下一行句子式小标题（酒红）
        if n:
            body.append(f'<div class="sec-n">{_inline(n)}</div>')
        body.append(f'<div class="sec-t">{_inline(sec.get("title", ""))}</div>')
        body.extend(_render_blocks(sec.get("blocks") or []))

    end = doc.get("end")
    if end:
        # 2026-12-30 dengling 版式：结语是「结语：…」一句话式段落，酒红加粗，
        # 不再是深色 ENDCARD 结语卡。ENDCARD 标记的 h4 保留为加粗眉题。
        head = end.get("h4", "")
        if head and not head.startswith("结语"):
            head = f"结语：{head}"
        body.append('<div class="end">'
                    f'<p><strong>{_inline(head)}</strong>{_inline(end.get("text",""))}</p>'
                    "</div>")

    # 2026-12-30 dengling 版式：**不要** CTA 关注引导/转发引导式话术。
    # 旧 CTA 标记（2026-12-11 加）与 dengling skill 冲突（skill 明确「不要写任何
    # 关注、星标、点赞、转发引导式话术」）。这里不再渲染 CTA。
    cta = doc.get("cta")
    if cta:
        pass  # 丢弃 CTA 标记，不输出

    # 2026-12-30 dengling 版式：风险提示（灰字固定文案）由模板层统一加，
    # 来源脚注放其前（灰字小号），对齐 skill §1「结语 → 风险提示（灰字）」。
    if doc.get("footnotes"):
        items = "<br>\n".join(_inline(x) for x in doc["footnotes"])
        body.append(f'<p class="fn"><strong>数据来源：</strong><br>\n{items}</p>')

    body.append(f'<div class="risk">{_html.escape(RISK_TEXT)}</div>')

    body.append("</article>")

    return (f'<!DOCTYPE html>\n<html lang="{lang}">\n<head>\n'
            '<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width,initial-scale=1">\n'
            f"<title>{_html.escape(doc.get('title',''))}</title>\n"
            f"<style>\n{CSS}\n</style>\n</head>\n<body>\n"
            + "\n".join(body)
            + "\n</body>\n</html>\n")


# ============================================================
# 内容度量（质检用）
# ============================================================
def content_text(doc: dict, include_tables: bool = False) -> str:
    """取正文纯文本。默认不含表格和脚注，与推文字数口径一致。"""
    parts: list[str] = []
    if doc.get("hook"):
        parts.append(doc["hook"])
    for b in (doc.get("loose") or []):
        if b.get("type") == "p":
            parts.append(b["text"])
    for sec in (doc.get("sections") or []):
        for b in (sec.get("blocks") or []):
            if b.get("type") in ("p", "h3"):
                parts.append(b["text"])
            elif b.get("type") == "box":
                parts.append(b.get("text", ""))
            elif b.get("type") == "table" and include_tables:
                parts.extend(b.get("head") or [])
                for r in (b.get("rows") or []):
                    parts.extend(r)
    if doc.get("end"):
        parts.append(doc["end"].get("text", ""))
    return "\n".join(parts)


def cn_count(s: str) -> int:
    return len(re.findall(r"[\u4e00-\u9fff]", s))


def body_chars(doc: dict) -> int:
    return cn_count(content_text(doc, include_tables=False))


def structure_report(doc: dict) -> dict:
    return {
        "body_chars": body_chars(doc),
        "sections": len(doc.get("sections") or []),
        "tables": sum(1 for s in (doc.get("sections") or [])
                      for b in s["blocks"] if b["type"] == "table")
                  + sum(1 for b in (doc.get("loose") or [])
                        if b["type"] == "table"),
        "boxes": sum(1 for s in (doc.get("sections") or [])
                     for b in s["blocks"] if b["type"] == "box"),
        "footnotes": len(doc.get("footnotes") or []),
        "has_hook": bool(doc.get("hook")),
        "has_end": doc.get("end") is not None,
        "has_title": bool(doc.get("title")),
    }


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    import json
    src = open(sys.argv[1], encoding="utf-8").read() if len(sys.argv) > 1 else sys.stdin.read()
    d = parse_content(src)
    print(json.dumps(structure_report(d), ensure_ascii=False, indent=1))
    if len(sys.argv) > 2:
        open(sys.argv[2], "w", encoding="utf-8").write(render_html(d))
        print("rendered ->", sys.argv[2])