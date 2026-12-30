#!/usr/bin/env python3
"""
研报风格配图（PIL 绘制）—— 2026-12-29 新增。

背景：草稿箱事故，正文里 5 处 `[图表：……]` 占位从没被画成图，
      文字原样流到了读者眼前。这里提供真正的画图能力。

视觉规范（对齐 dengling-wechat-draft skill 的版式要素；水印品牌用「图灵已死」）：
  - 宽 1080，白底
  - 青绿主色 TEAL (46,139,139)，浅青底 (224,237,237)
  - 左上标题 + 副标题、Insight 框、底部「数据来源」一行
  - 右下角水印「图灵已死」（2026-12-30 用户指令：品牌放 "图灵已死"）
  - Noto CJK 字体；用 √ / × / △，不用 ✓ / ✗

用法：
    from charts import render_fig
    path = render_fig(block_dict, out_dir)   # block: {title, kind, data, source}

block_dict 的 kind 决定画哪种图：
  timeline   → 时间轴（data: 事件1；事件2；……，每项 `日期 描述`）
  compare    → 对照表（data: 左列|右列；行1|行1；……）
  framework  → 分层框架（data: 层1：内容；层2：内容）
  card       → 信息卡（data: 键：值；键：值）
  bar        → 条形图（data: 项：数值；项：数值）
  auto/其它  → 按数据自动选（有日期→timeline，有 | →compare，有 ：→card）
"""
from __future__ import annotations

import os
import re
from pathlib import Path

try:
    from PIL import Image, ImageDraw, ImageFont
except Exception:  # pragma: no cover
    Image = None

W = 1080
BG = (255, 255, 255)
TEAL = (46, 139, 139)
TEAL_L = (224, 237, 237)
TEAL_M = (200, 224, 224)
GREY = (138, 143, 153)
DARK = (38, 42, 48)
RED = (171, 25, 66)
WATERMARK = (232, 232, 232)
FONT_SIZE = 26

FONT_PATHS = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]
BOLD_PATHS = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
]


def _font(size: int, bold: bool = False):
    paths = BOLD_PATHS + FONT_PATHS if bold else FONT_PATHS
    for p in paths:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                pass
    return ImageFont.load_default()


def _txt(d, xy, s, size=FONT_SIZE, fill=DARK, bold=False, anchor="la"):
    d.text(xy, s, font=_font(size, bold), fill=fill, anchor=anchor)


def _wrap(d, s: str, size: int, max_w: int) -> list[str]:
    """按像素宽度折行（中文逐字）。"""
    f = _font(size)
    out, cur = [], ""
    for ch in s:
        if ch == "\n":
            out.append(cur); cur = ""; continue
        if d.textlength(cur + ch, font=f) > max_w and cur:
            out.append(cur); cur = ch
        else:
            cur += ch
    if cur:
        out.append(cur)
    return out or [""]


def _watermark(img, brand: str = "图灵已死"):
    d = ImageDraw.Draw(img)
    _txt(d, (W - 40, img.height - 84), brand, 52, WATERMARK, anchor="ra")


def _insight(d, y, lines, x=60, w=960, size=24):
    h = 34 + (size + 14) * max(1, len(lines))
    d.rounded_rectangle([x, y, x + w, y + h], radius=12, fill=TEAL_L)
    d.rounded_rectangle([x, y, x + 96, y + 44], radius=10, fill=TEAL_M)
    _txt(d, (x + 14, y + 8), "Insight", 24, TEAL, bold=True)
    yy = y + 12
    for ln in lines[:6]:
        _txt(d, (x + 118, yy), ln, size, DARK)
        yy += size + 14
    return y + h


def _source_line(d, y, source: str):
    if source:
        _txt(d, (60, y), f"数据来源：{source}", 20, GREY)


# ---------------------------------------------------------------- 各图型
def _parse_items(data: str) -> list[str]:
    return [x.strip() for x in re.split(r"[；;]", data or "") if x.strip()]


def _parse_kv(data: str) -> list[tuple[str, str]]:
    pairs = []
    for it in _parse_items(data):
        m = re.match(r"^(.+?)[：:]\s*(.+)$", it)
        if m:
            pairs.append((m.group(1).strip(), m.group(2).strip()))
        else:
            pairs.append(("", it))
    return pairs


def _fig_card(title: str, kind: str, data: str, source: str, out_dir: Path, brand: str = "图灵已死") -> str:
    """KEY: VALUE 信息卡（两列对齐）。"""
    pairs = _parse_kv(data)
    line_h = 54
    h = 200 + line_h * max(1, len(pairs)) + 60
    img = Image.new("RGB", (W, h), BG)
    d = ImageDraw.Draw(img)
    _txt(d, (60, 44), title, 34, DARK, bold=True)
    _txt(d, (60, 96), kind.upper(), 20, TEAL, bold=True)
    y = 150
    for k, v in pairs:
        d.line([(60, y + line_h - 8), (W - 60, y + line_h - 8)],
               fill=(235, 238, 240), width=1)
        if k:
            _txt(d, (60, y + 10), k, 25, GREY)
        _txt(d, (300, y + 10), v, 25, DARK)
        y += line_h
    _source_line(d, y + 20, source)
    return _save(img, out_dir, "card", brand)


def _fig_timeline(title: str, kind: str, data: str, source: str, out_dir: Path, brand: str = "图灵已死") -> str:
    items = _parse_items(data)
    nodes = []
    for it in items:
        m = re.match(r"^(\d{4}[-年/.．]\d{1,2}[-月/.．]?\d{0,2}日?|[^\s，,]+)\s+(.+)$", it)
        if m:
            nodes.append((m.group(1), m.group(2)))
        else:
            nodes.append(("", it))
    h = 420
    img = Image.new("RGB", (W, h), BG)
    d = ImageDraw.Draw(img)
    _txt(d, (60, 34), title, 34, DARK, bold=True)
    _txt(d, (60, 86), "时间线（按数据出现顺序）", 22, GREY)
    line_y = 250
    d.line([(110, line_y), (W - 100, line_y)], fill=(180, 190, 190), width=4)
    n = max(1, len(nodes))
    step = (W - 220) / max(1, n - 1) if n > 1 else 0
    for i, (date, desc) in enumerate(nodes):
        x = int(110 + step * i)
        d.ellipse([x - 9, line_y - 9, x + 9, line_y + 9], fill=TEAL)
        if date:
            _txt(d, (x, line_y - 70), date, 22, TEAL, bold=True, anchor="ma")
        for li, ln in enumerate(_wrap(d, desc, 20, 190)[:3]):
            _txt(d, (x, line_y + 30 + li * 26), ln, 20, DARK, anchor="ma")
    _source_line(d, h - 98, source)
    return _save(img, out_dir, "timeline", brand)


def _fig_compare(title: str, kind: str, data: str, source: str, out_dir: Path, brand: str = "图灵已死") -> str:
    """左右两列对照表。"""
    rows = [r for r in _parse_items(data)]
    cells = []
    for r in rows:
        parts = [c.strip() for c in re.split(r"[|｜]", r)]
        cells.append(parts)
    ncol = max((len(c) for c in cells), default=2) or 2
    line_h = 58
    h = 200 + line_h * max(1, len(cells)) + 100
    img = Image.new("RGB", (W, h), BG)
    d = ImageDraw.Draw(img)
    _txt(d, (60, 44), title, 34, DARK, bold=True)
    _txt(d, (60, 96), "对照", 20, TEAL, bold=True)
    y = 140
    col_w = (W - 120) // ncol
    for ri, row in enumerate(cells):
        if ri == 0:
            d.rectangle([60, y, W - 60, y + line_h], fill=TEAL_L)
            for ci, cell in enumerate(row[:ncol]):
                _txt(d, (60 + ci * col_w + 12, y + 14), cell, 23, TEAL, bold=True)
        else:
            d.line([(60, y + line_h), (W - 60, y + line_h)],
                   fill=(235, 238, 240), width=1)
            for ci, cell in enumerate(row[:ncol]):
                _txt(d, (60 + ci * col_w + 12, y + 14), cell, 22, DARK)
        y += line_h
    _source_line(d, y + 24, source)
    return _save(img, out_dir, "compare", brand)


def _fig_framework(title: str, kind: str, data: str, source: str, out_dir: Path, brand: str = "图灵已死") -> str:
    layers = _parse_kv(data)
    box_h = 86
    h = 180 + box_h * max(1, len(layers)) + 110
    img = Image.new("RGB", (W, h), BG)
    d = ImageDraw.Draw(img)
    _txt(d, (60, 40), title, 34, DARK, bold=True)
    _txt(d, (60, 92), "框架", 20, TEAL, bold=True)
    y = 140
    for i, (k, v) in enumerate(layers):
        d.rounded_rectangle([60, y, W - 60, y + box_h - 10], radius=12,
                            fill=TEAL_L if i % 2 == 0 else (240, 246, 246))
        _txt(d, (80, y + 20), k or f"层{i + 1}", 24, TEAL, bold=True)
        _txt(d, (300, y + 18), v, 23, DARK)
        y += box_h
    _source_line(d, y + 20, source)
    return _save(img, out_dir, "framework", brand)


def _fig_bar(title: str, kind: str, data: str, source: str, out_dir: Path, brand: str = "图灵已死") -> str:
    pairs = _parse_kv(data)
    nums = []
    for k, v in pairs:
        m = re.search(r"-?\d+(?:\.\d+)?", v.replace(",", ""))
        nums.append((k, float(m.group()) if m else 0.0, v))
    mx = max((n[1] for n in nums), default=1) or 1
    row_h = 62
    h = 200 + row_h * max(1, len(nums)) + 100
    img = Image.new("RGB", (W, h), BG)
    d = ImageDraw.Draw(img)
    _txt(d, (60, 44), title, 34, DARK, bold=True)
    _txt(d, (60, 96), "数值对比", 20, TEAL, bold=True)
    y = 140
    for k, val, raw in nums:
        _txt(d, (60, y + 8), k or "-", 23, DARK)
        bar_w = int((W - 560) * (val / mx)) if mx else 0
        d.rounded_rectangle([360, y + 6, 360 + max(4, bar_w), y + 34],
                            radius=6, fill=TEAL)
        _txt(d, (370 + max(4, bar_w), y + 8), raw, 22, DARK)
        y += row_h
    _source_line(d, y + 20, source)
    return _save(img, out_dir, "bar", brand)


def _save(img, out_dir: Path, stem: str, brand: str = "图灵已死") -> str:
    _watermark(img, brand)
    out_dir.mkdir(parents=True, exist_ok=True)
    # 找可用文件名
    for i in range(1, 100):
        path = out_dir / f"fig-{stem}-{i}.png"
        if not path.exists():
            img.save(path)
            return str(path)
    path = out_dir / f"fig-{stem}-last.png"
    img.save(path)
    return str(path)


def _infer_kind(data: str, kind: str) -> str:
    k = (kind or "").strip().lower()
    if k in ("timeline", "compare", "framework", "card", "bar"):
        return k
    if k in ("对照", "对比", "table"):
        return "compare"
    if k in ("时间轴", "时间线"):
        return "timeline"
    if k in ("框架", "框架图"):
        return "framework"
    # 自动推断
    if re.search(r"\|｜", data or ""):
        return "compare"
    if re.match(r"^\s*\d{4}[-年]", (data or "")):
        return "timeline"
    if "：" in (data or "") or ":" in (data or ""):
        return "card"
    return "card"


def render_fig(block: dict, out_dir: str | Path, brand: str = "图灵已死") -> str | None:
    """把一个 FIG 块画成图片，返回路径；失败返回 None（调用方丢弃占位）。"""
    if Image is None:
        return None
    title = (block.get("title") or "").strip() or "图表"
    kind = _infer_kind(block.get("data", ""), block.get("kind", ""))
    data = (block.get("data") or "").strip()
    source = (block.get("source") or "").strip()
    out = Path(out_dir)
    fn = {
        "timeline": _fig_timeline,
        "compare": _fig_compare,
        "framework": _fig_framework,
        "card": _fig_card,
        "bar": _fig_bar,
    }.get(kind, _fig_card)
    try:
        return fn(title, kind, data, source, out, brand)
    except Exception as e:  # 画图失败不能拖垮整篇成稿
        print(f"      [charts] 画图失败 {title[:20]}: {type(e).__name__} {e}")
        return None


if __name__ == "__main__":
    import json
    import sys
    if len(sys.argv) < 2:
        print("usage: charts.py '<json block>' [out_dir]")
        sys.exit(1)
    blk = json.loads(sys.argv[1])
    print(render_fig(blk, sys.argv[2] if len(sys.argv) > 2 else "."))
