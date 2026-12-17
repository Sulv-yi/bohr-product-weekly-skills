#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""slides_engine.py — 学术 PPT 生成/编辑/模板适配共用引擎（python-pptx）。

子命令：
  inspect --template T.pptx [--out map.json]       # 读取模板尺寸/版式/占位符结构
  build   --spec deck_spec.json --out deck.pptx [--template T.pptx] [--report report.json]
  check   --pptx deck.pptx [--out check.json]      # 回读检查：页数/空页/备注/图片/溢出风险
  pipeline --input DIR --work DIR --output DIR     # 在输入目录找 deck_spec.json + 模板并产出
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
import xml.etree.ElementTree as ET

try:
    from pptx import Presentation
    from pptx.util import Inches, Pt, Emu
    from pptx.dml.color import RGBColor
    from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
    from pptx.enum.shapes import MSO_SHAPE
except Exception as e:  # pragma: no cover
    print("python-pptx is required: %s" % e)
    raise

EMU_IN = 914400
DEFAULT_THEME = {
    "colors": {"primary": "1F4E79", "accent": "2E75B6", "dark": "222222", "light": "F2F5F9",
               "gray": "666666", "accent2": "C55A11"},
    "fonts": {"latin": "Calibri", "ea": "Microsoft YaHei"},
    "sizes": {"title": 30, "section": 34, "h2": 20, "body": 16, "caption": 11, "footer": 10, "table": 12},
    "footer": True,
}

TYPE_HINTS = {
    "title": ("TITLE", "CENTER_TITLE"),
    "section": ("SECTION_HEADER", "TITLE"),
    "bullets": ("TITLE",),
    "two_column": ("TITLE",),
    "image": ("TITLE",),
    "table": ("TITLE",),
    "statement": ("TITLE", "CENTER_TITLE"),
    "summary": ("TITLE",),
}


def _rgb(hexstr):
    hexstr = (hexstr or "000000").lstrip("#")
    return RGBColor(int(hexstr[0:2], 16), int(hexstr[2:4], 16), int(hexstr[4:6], 16))


def _theme(overrides=None, base=None):
    t = json.loads(json.dumps(DEFAULT_THEME))
    if base:
        for k in ("colors", "fonts", "sizes"):
            if isinstance(base.get(k), dict):
                t[k].update({kk: vv for kk, vv in base[k].items() if vv})
        if "footer" in base:
            t["footer"] = bool(base["footer"])
    if overrides:
        for k in ("colors", "fonts", "sizes"):
            if isinstance(overrides.get(k), dict):
                t[k].update(overrides[k])
        if "footer" in overrides:
            t["footer"] = bool(overrides["footer"])
    return t


def _template_theme(path):
    """从模板的 theme1.xml 读取主题配色与主题字体，作为套用模板时的主题基座（保持模板风格）。"""
    out = {"colors": {}, "fonts": {}}
    try:
        z = zipfile.ZipFile(path)
    except Exception:
        return out
    names = [n for n in z.namelist() if n.startswith("ppt/theme/theme") and n.endswith(".xml")]
    if not names:
        return out
    try:
        root = ET.fromstring(z.read(names[0]))
    except Exception:
        return out
    ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}

    def clr(tag):
        el = root.find(".//a:clrScheme/a:%s" % tag, ns)
        if el is None:
            return None
        for c in el:
            v = (c.get("lastClr") or c.get("val") or "").strip().upper()
            if len(v) == 6:
                return v
        return None

    for tag, key in (("accent1", "primary"), ("accent2", "accent"), ("dk2", "dark")):
        v = clr(tag)
        if v:
            out["colors"][key] = v
    if "primary" not in out["colors"] and "dark" in out["colors"]:
        out["colors"]["primary"] = out["colors"]["dark"]
    for which in ("minorFont", "majorFont"):
        lat = root.find(".//a:fontScheme/a:%s/a:latin" % which, ns)
        ea = root.find(".//a:fontScheme/a:%s/a:ea" % which, ns)
        if lat is not None and lat.get("typeface") and "latin" not in out["fonts"]:
            out["fonts"]["latin"] = lat.get("typeface")
        if ea is not None and ea.get("typeface") and "ea" not in out["fonts"]:
            out["fonts"]["ea"] = ea.get("typeface")
    return out


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for c in iter(lambda: f.read(1 << 20), b""):
            h.update(c)
    return h.hexdigest()


def _text_units(s):
    """估算显示宽度（1 个全角/中文字符 = 1，ASCII ≈ 0.55）。"""
    u = 0.0
    for ch in s:
        u += 1.0 if ord(ch) > 0x2E80 else 0.55
    return u


def _est_lines(text, box_w_in, font_pt, line_spacing=1.18):
    if font_pt <= 0:
        return 1
    usable_pt = box_w_in * 72.0 * 0.94
    per_line = max(1.0, usable_pt / font_pt)
    lines = 0
    for para in str(text).split("\n"):
        lines += max(1, int(_text_units(para) / per_line) + (1 if _text_units(para) % per_line > 0.05 else 0))
    return max(1, lines)


def fit_font(text, box_w_in, box_h_in, base_pt, min_pt=10):
    """逐步减小字号直到估算行高不超过框高；返回 (pt, est_lines, est_height_in)。"""
    pt = base_pt
    while pt >= min_pt:
        lines = _est_lines(text, box_w_in, pt)
        h = lines * pt * 1.2 / 72.0 + 0.12
        if h <= box_h_in:
            return pt, lines, h
        pt -= 1
    return min_pt, _est_lines(text, box_w_in, min_pt), _est_lines(text, box_w_in, min_pt) * min_pt * 1.2 / 72.0


def _set_ea(run, font):
    """设置东亚字体（pptX 需要 a:ea）。"""
    try:
        rPr = run._r.get_or_add_rPr()
        ea = rPr.find('{http://schemas.openxmlformats.org/drawingml/2006/main}ea')
        if ea is None:
            ea = rPr.makeelement('{http://schemas.openxmlformats.org/drawingml/2006/main}ea', {})
            rPr.append(ea)
        ea.set('typeface', font)
    except Exception:
        pass


def style_run(run, size, color, bold=False, font_latin="Calibri", font_ea="Microsoft YaHei", italic=False):
    f = run.font
    f.size = Pt(size)
    f.bold = bold
    f.italic = italic
    f.name = font_latin
    f.color.rgb = _rgb(color)
    _set_ea(run, font_ea)


def add_textbox(slide, left, top, width, height, text, size, color, bold=False, align=PP_ALIGN.LEFT,
                theme=None, anchor=MSO_ANCHOR.TOP, spacing=1.15):
    tb = slide.shapes.add_textbox(Inches(left), Inches(top), Inches(width), Inches(height))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = anchor
    tf.margin_left = tf.margin_right = Inches(0.04)
    tf.margin_top = tf.margin_bottom = Inches(0.02)
    lines = str(text).split("\n")
    for i, line in enumerate(lines):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.alignment = align
        p.line_spacing = spacing
        r = p.add_run()
        r.text = line
        th = theme or DEFAULT_THEME
        style_run(r, size, color, bold, th["fonts"]["latin"], th["fonts"]["ea"])
    return tb


def _fill_bullets(tf, items, base_pt, theme, box_w_in, box_h_in, color=None, warnings=None, tag=""):
    """把 items（str 或 {text, level}）写入 text_frame，估算溢出并逐级降字号。"""
    norm = []
    for it in items or []:
        if isinstance(it, str):
            norm.append({"text": it, "level": 0})
        elif isinstance(it, dict):
            norm.append({"text": str(it.get("text", "")), "level": int(it.get("level", 0))})
    if not norm:
        norm = [{"text": "", "level": 0}]
        text_all = ""
    else:
        text_all = "\n".join(("    " * x["level"]) + x["text"] for x in norm)

    def render(pt):
        tf.clear()
        for i, it in enumerate(norm):
            p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
            p.level = min(it["level"], 4)
            pt_i = pt if it["level"] == 0 else max(pt - 2 * it["level"], 10)
            p.line_spacing = 1.12
            p.space_after = Pt(4)
            r = p.add_run()
            r.text = ("• " if it["level"] == 0 else "– ") + it["text"]
            style_run(r, pt_i, color or theme["colors"]["dark"], bold=(it["level"] == 0),
                      font_latin=theme["fonts"]["latin"], font_ea=theme["fonts"]["ea"])

    pt, lines, h = fit_font(text_all, box_w_in, box_h_in, base_pt, 10)
    render(pt)
    if h > box_h_in + 0.05 and warnings is not None:
        warnings.append("%s: 文本估计高度 %.2fin 超出框高 %.2fin（已降至 %dpt）" % (tag, h, box_h_in, pt))
    return pt


def inspect_template(path):
    prs = Presentation(path)
    out = {"path": path, "width_in": round(prs.slide_width / EMU_IN, 3), "height_in": round(prs.slide_height / EMU_IN, 3),
           "n_slides": len(prs.slides), "layouts": [], "masters": len(prs.slide_masters)}
    for mi, m in enumerate(prs.slide_masters):
        for li, lay in enumerate(m.slide_layouts):
            phs = []
            for ph in lay.placeholders:
                pht = str(ph.placeholder_format.type).split()[0] if ph.placeholder_format.type is not None else "NONE"
                phs.append({"idx": ph.placeholder_format.idx, "type": pht, "name": ph.name,
                            "left": round(ph.left / EMU_IN, 2) if ph.left is not None else None,
                            "top": round(ph.top / EMU_IN, 2) if ph.top is not None else None,
                            "width": round(ph.width / EMU_IN, 2) if ph.width is not None else None,
                            "height": round(ph.height / EMU_IN, 2) if ph.height is not None else None})
            out["layouts"].append({"master": mi, "index": li, "name": lay.name, "placeholders": phs})
    return out


_META_PH = ("DATE", "FOOTER", "SLIDE_NUMBER")


def _ltypes(lay):
    out = []
    for ph in lay.placeholders:
        t = str(ph.placeholder_format.type).split()[0]
        if t not in _META_PH:
            out.append(t)
    return out


def _pick_layout(prs, stype, name=None):
    """按名称精确/包含匹配 → 再按版式占位符类型结构匹配 → 最后取占位符最少的版式。"""
    layouts = [lay for m in prs.slide_masters for lay in m.slide_layouts]
    if name:
        for lay in layouts:
            if lay.name.lower() == str(name).lower():
                return lay, "name_exact"
        for lay in layouts:
            if str(name).lower() in lay.name.lower():
                return lay, "name_contains"
    cands = [(lay, _ltypes(lay)) for lay in layouts]
    def first(pred, tag):
        for lay, ts in cands:
            if pred(ts):
                return lay, tag
        return None, None
    if stype == "title":
        hit = first(lambda ts: "CENTER_TITLE" in ts and "SUBTITLE" in ts, "center_title+subtitle")[0] or \
              first(lambda ts: "CENTER_TITLE" in ts, "center_title")[0] or \
              first(lambda ts: "TITLE" in ts and len(ts) >= 2, "title+body")[0]
        if hit is not None:
            return hit, "placeholder_types"
    elif stype == "section":
        for lay, ts in cands:
            nm = lay.name.lower()
            if ("section" in nm or "章节" in nm) and "TITLE" in ts:
                return lay, "section_name"
        hit, tag = first(lambda ts: "TITLE" in ts and len(ts) == 1, "title_only_as_section")
        if hit is not None:
            return hit, tag
    elif stype in ("two_column", "image"):
        if stype == "two_column":
            hit, tag = first(lambda ts: sum(1 for t in ts if t in ("BODY", "OBJECT")) >= 2, "two_body_placeholders")
        else:
            hit, tag = first(lambda ts: "PICTURE" in ts, "picture_placeholder")
            if hit is None:
                hit, tag = first(lambda ts: "OBJECT" in ts and any("PICTURE" in (getattr(sh, "name", "") or "").upper() or "图片" in (getattr(sh, "name", "") or "") or "Image" in (getattr(sh, "name", "") or "") for sh in lay.placeholders), "object_picture")
        if hit is not None:
            return hit, tag
    elif stype == "statement":
        hit, tag = first(lambda ts: ts == ["TITLE"], "title_only")
        if hit is not None:
            return hit, tag
    elif stype in ("table",):
        hit, tag = first(lambda ts: any(t.startswith("TABLE") for t in ts) and "TITLE" in ts, "table_placeholder")
        if hit is not None:
            return hit, tag
    # 通用：优先名称含 content/内容 且 TITLE+OBJECT/BODY 的版式；否则占位符最少者（排除 section 版式）
    for lay, ts in cands:
        nm = lay.name.lower()
        if ("content" in nm or "内容" in nm) and "TITLE" in ts and ("OBJECT" in ts or "BODY" in ts) and len([t for t in ts if t in ("OBJECT", "BODY")]) == 1:
            return lay, "title_content_named"
    best = None
    for lay, ts in cands:
        nm = lay.name.lower()
        if ("section" in nm or "章节" in nm):
            continue
        if ("OBJECT" in ts or "BODY" in ts) and "TITLE" in ts:
            score = len(ts)
            if best is None or score < best[0]:
                best = (score, lay)
    if best is not None:
        return best[1], "title_body_placeholder"
    # 最后：占位符最少（通常为 Blank）或第一个
    lay = min(layouts, key=lambda l: len(l.placeholders))
    return lay, "fewest_placeholders"


def _ph_by_types(layout, want):
    for ph in layout.placeholders:
        t = str(ph.placeholder_format.type).split()[0]
        if t in want:
            return ph
    return None


def _body_ph(layout):
    order = ("BODY", "OBJECT", "CONTENT", "TEXT", "SUBTITLE")
    for w in order:
        ph = _ph_by_types(layout, (w,))
        if ph is not None:
            return ph
    return None


def _sph(slide, want):
    """在幻灯片实例上找占位符（写入必须落到 slide 的占位符，而不是 layout 的）。"""
    for ph in slide.placeholders:
        try:
            t = str(ph.placeholder_format.type).split()[0]
        except Exception:
            continue
        if t in want:
            return ph
    return None


def _sbody(slide):
    for w in ("BODY", "OBJECT", "CONTENT", "TEXT", "SUBTITLE"):
        ph = _sph(slide, (w,))
        if ph is not None:
            return ph
    return None


def _remove_empty_placeholders(slide):
    for sh in list(slide.placeholders):
        if sh.has_text_frame and not sh.text_frame.text.strip() and sh.placeholder_format.type is not None \
                and str(sh.placeholder_format.type).split()[0] not in ("SLIDE_NUMBER", "FOOTER", "DATE"):
            try:
                sh._element.getparent().remove(sh._element)
            except Exception:
                pass


def _add_picture_fit(slide, img_path, left, top, w, h):
    """等比缩放置于 (left, top, w, h) 中心；返回 (pic, used_w, used_h)。"""
    from PIL import Image
    with Image.open(img_path) as im:
        iw, ih = im.size
    ratio = iw / float(ih) if ih else 1.0
    box_ratio = w / float(h) if h else 1.0
    if ratio >= box_ratio:
        uw, uh = w, w / ratio
    else:
        uw, uh = h * ratio, h
    ul, ut = left + (w - uw) / 2.0, top + (h - uh) / 2.0
    pic = slide.shapes.add_picture(img_path, Inches(ul), Inches(ut), Inches(uw), Inches(uh))
    return pic, uw, uh


def _add_table(slide, spec, theme, box, warnings, idx):
    rows = spec.get("rows") or []
    header = spec.get("header") or (rows[0] if rows else [])
    body = rows[1:] if (rows and spec.get("header") is None) else rows
    if not rows and header:
        body = []
    ncol = max([len(header)] + [len(r) for r in body]) if (header or body) else 0
    if ncol == 0:
        return False
    max_rows = int(spec.get("max_rows", 9))
    # 行数超限时按块分页（同页内截断并由调用方追加 continuation 页）
    page_body = body[:max_rows]
    trunc = len(body) > len(page_body)
    nrow = (1 if header else 0) + len(page_body)
    left, top, width, height = box
    shape = slide.shapes.add_table(nrow, ncol, Inches(left), Inches(top), Inches(width), Inches(height))
    tbl = shape.table
    base = int(theme["sizes"]["table"])
    if nrow > 8:
        base = max(9, base - 2)
    for ci in range(ncol):
        try:
            tbl.columns[ci].width = Emu(int(width * EMU_IN / ncol))
        except Exception:
            pass
    def fill_row(ri, vals, is_header):
        for ci in range(ncol):
            cell = tbl.cell(ri, ci)
            val = str(vals[ci]) if ci < len(vals) else ""
            cell.text = ""
            tf = cell.text_frame
            tf.word_wrap = True
            p = tf.paragraphs[0]
            r = p.add_run()
            r.text = val
            style_run(r, base, "FFFFFF" if is_header else theme["colors"]["dark"], bold=is_header,
                      font_latin=theme["fonts"]["latin"], font_ea=theme["fonts"]["ea"])
            cell.fill.solid()
            if is_header:
                cell.fill.fore_color.rgb = _rgb(theme["colors"]["primary"])
            else:
                cell.fill.fore_color.rgb = _rgb("FFFFFF" if ri % 2 else "EEF3F8")
    if header:
        fill_row(0, header, True)
    for i, r in enumerate(page_body):
        fill_row(i + (1 if header else 0), r, False)
    if trunc:
        warnings.append("slide %d: 表格行数 %d 超过单页上限 %d，已截断（需续页）" % (idx, len(body), max_rows))
    return True


def build_deck(spec, out_path, template=None, theme_overrides=None):
    theme_src = ["default"]
    base_theme = None
    if template:
        base_theme = _template_theme(template)
        if base_theme.get("colors") or base_theme.get("fonts"):
            theme_src = ["template"]
    ov = theme_overrides or spec.get("theme")
    theme = _theme(ov, base_theme)
    if ov:
        theme_src.append("spec" if not theme_overrides else "cli")
    if template:
        prs = Presentation(template)
        tpl_info = inspect_template(template)
    else:
        prs = Presentation()
        prs.slide_width = Inches(13.333)
        prs.slide_height = Inches(7.5)
        tpl_info = None
    W, H = prs.slide_width / EMU_IN, prs.slide_height / EMU_IN
    margin = float(spec.get("margin_in", 0.55))
    content_w = W - 2 * margin
    warnings, report_slides = [], []
    slides_spec = spec.get("slides") or []

    for idx, ss in enumerate(slides_spec, 1):
        stype = ss.get("type", "bullets")
        layout_name = ss.get("layout")
        if template:
            lay, how = _pick_layout(prs, stype, layout_name)
        else:
            try:
                blank = [l for l in prs.slide_layouts if l.name.strip().lower() in ("blank", "空白")]
                lay = blank[0] if blank else prs.slide_layouts[len(prs.slide_layouts) - 1]
            except Exception:
                lay = prs.slide_layouts[0]
            how = "blank_default"
        slide = prs.slides.add_slide(lay)
        filled = []
        info = {"index": idx, "type": stype, "title": ss.get("title", ""), "layout": lay.name,
                "layout_match": how, "warnings": []}

        # 背景强调色条（可选）
        if spec.get("accent_bar", True) and stype not in ("section",):
            try:
                bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, prs.slide_width, Inches(0.09))
                bar.fill.solid(); bar.fill.fore_color.rgb = _rgb(theme["colors"]["primary"])
                bar.line.fill.background()
            except Exception:
                pass

        try:
            if stype == "title":
                tph = _sph(slide, ("CENTER_TITLE", "TITLE"))
                sph = _sph(slide, ("SUBTITLE", "BODY"))
                title = ss.get("title", "")
                subtitle = ss.get("subtitle", "")
                if tph is not None:
                    pt, _, _ = fit_font(title, tph.width / EMU_IN, tph.height / EMU_IN, int(theme["sizes"]["title"] + 6), 18)
                    tf = tph.text_frame; tf.clear(); tf.word_wrap = True
                    r = tf.paragraphs[0].add_run(); r.text = title
                    style_run(r, pt, theme["colors"]["primary"], True, theme["fonts"]["latin"], theme["fonts"]["ea"])
                    filled.append("TITLE")
                else:
                    add_textbox(slide, margin, H * 0.30, content_w, 1.3, title, int(theme["sizes"]["title"] + 6),
                                theme["colors"]["primary"], True, PP_ALIGN.LEFT, theme)
                if subtitle:
                    if sph is not None:
                        tf = sph.text_frame; tf.clear(); tf.word_wrap = True
                        for i, line in enumerate(str(subtitle).split("\n")):
                            p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
                            r = p.add_run(); r.text = line
                            style_run(r, int(theme["sizes"]["h2"]), theme["colors"]["gray"], False, theme["fonts"]["latin"], theme["fonts"]["ea"])
                        filled.append("SUBTITLE")
                    else:
                        add_textbox(slide, margin, H * 0.30 + 1.45, content_w, 1.4, subtitle, int(theme["sizes"]["h2"]),
                                    theme["colors"]["gray"], False, PP_ALIGN.LEFT, theme)
                meta = ss.get("meta") or spec.get("meta") or ""
                if meta:
                    add_textbox(slide, margin, H - 0.85, content_w, 0.5, meta, int(theme["sizes"]["caption"]) + 1,
                                theme["colors"]["gray"], False, PP_ALIGN.LEFT, theme)

            elif stype == "section":
                num = ss.get("number") or ("%02d" % idx)
                tph = _sph(slide, ("TITLE", "CENTER_TITLE"))
                title = ss.get("title", "")
                add_textbox(slide, margin, H * 0.26, content_w, 1.1, num, 54, theme["colors"]["accent"], True, PP_ALIGN.LEFT, theme)
                if tph is not None:
                    tf = tph.text_frame; tf.clear(); tf.word_wrap = True
                    r = tf.paragraphs[0].add_run(); r.text = title
                    style_run(r, int(theme["sizes"]["section"]), theme["colors"]["primary"], True, theme["fonts"]["latin"], theme["fonts"]["ea"])
                    filled.append("TITLE")
                    tph.left, tph.top, tph.width, tph.height = Inches(margin), Inches(H * 0.26 + 0.95), Inches(content_w), Inches(1.2)
                else:
                    add_textbox(slide, margin, H * 0.26 + 0.95, content_w, 1.3, title, int(theme["sizes"]["section"]),
                                theme["colors"]["primary"], True, PP_ALIGN.LEFT, theme)
                if ss.get("subtitle"):
                    add_textbox(slide, margin, H * 0.26 + 2.3, content_w, 0.8, ss["subtitle"], int(theme["sizes"]["h2"]), theme["colors"]["gray"], False, PP_ALIGN.LEFT, theme)

            else:
                title = ss.get("title", "")
                tph = _sph(slide, ("TITLE", "CENTER_TITLE"))
                if tph is not None:
                    tpt, _, th = fit_font(title, tph.width / EMU_IN, max(tph.height / EMU_IN, 0.6), int(theme["sizes"]["title"]), 16)
                    tf = tph.text_frame; tf.clear(); tf.word_wrap = True
                    r = tf.paragraphs[0].add_run(); r.text = title
                    style_run(r, tpt, theme["colors"]["primary"], True, theme["fonts"]["latin"], theme["fonts"]["ea"])
                    filled.append("TITLE")
                    top = tph.top / EMU_IN + tph.height / EMU_IN + 0.12
                else:
                    tpt, _, th = fit_font(title, content_w, 0.9, int(theme["sizes"]["title"]), 16)
                    add_textbox(slide, margin, margin * 0.8, content_w, 0.95, title, tpt, theme["colors"]["primary"], True, PP_ALIGN.LEFT, theme)
                    top = margin * 0.8 + 1.02
                bottom = H - (0.62 if theme.get("footer", True) else 0.3)
                body_h = max(1.2, bottom - top - 0.05)

                if stype in ("bullets", "summary"):
                    items = ss.get("bullets") or ss.get("items") or []
                    bph = _sbody(slide)
                    if bph is not None and bph.width and bph.height:
                        bw = max(2.0, bph.width / EMU_IN); bh = max(1.0, min(bph.height / EMU_IN, body_h))
                        pt = _fill_bullets(bph.text_frame, items, int(theme["sizes"]["body"]), theme, bw, bh, warnings=info["warnings"], tag="slide %d" % idx)
                        filled.append("BODY")
                    else:
                        pt = _fill_bullets(slide.shapes.add_textbox(Inches(margin), Inches(top), Inches(content_w), Inches(body_h)).text_frame,
                                           items, int(theme["sizes"]["body"] + 2) if stype == "summary" else int(theme["sizes"]["body"]),
                                           theme, content_w, body_h, warnings=info["warnings"], tag="slide %d" % idx)
                    info["font_pt"] = pt

                elif stype == "statement":
                    text = ss.get("text") or ss.get("quote") or ""
                    add_textbox(slide, margin + 0.3, top + 0.2, content_w - 0.6, body_h - 0.5, text, int(theme["sizes"]["h2"] + 6),
                                theme["colors"]["dark"], True, PP_ALIGN.LEFT, theme, anchor=MSO_ANCHOR.MIDDLE)
                    if ss.get("attribution"):
                        add_textbox(slide, margin + 0.3, bottom - 0.55, content_w - 0.6, 0.4, "— " + ss["attribution"], int(theme["sizes"]["caption"]),
                                    theme["colors"]["gray"], False, PP_ALIGN.RIGHT, theme)

                elif stype == "two_column":
                    left_items = ss.get("left") or []
                    right_items = ss.get("right") or []
                    col_gap = 0.35
                    cw = (content_w - col_gap) / 2.0
                    pt = _fill_bullets(slide.shapes.add_textbox(Inches(margin), Inches(top), Inches(cw), Inches(body_h)).text_frame,
                                       left_items, int(theme["sizes"]["body"]), theme, cw, body_h, warnings=info["warnings"], tag="slide %d L" % idx)
                    if ss.get("right_image"):
                        img = _resolve_img(ss["right_image"], spec)
                        if img:
                            pic, uw, uh = _add_picture_fit(slide, img, margin + cw + col_gap, top, cw, body_h - 0.4)
                            filled.append("PICTURE")
                            if ss.get("caption"):
                                add_textbox(slide, margin + cw + col_gap, top + body_h - 0.35, cw, 0.32, ss["caption"], int(theme["sizes"]["caption"]), theme["colors"]["gray"], False, PP_ALIGN.CENTER, theme)
                        else:
                            info["warnings"].append("slide %d: right_image 不存在：%s" % (idx, ss["right_image"]))
                    else:
                        _fill_bullets(slide.shapes.add_textbox(Inches(margin + cw + col_gap), Inches(top), Inches(cw), Inches(body_h)).text_frame,
                                      right_items, int(theme["sizes"]["body"]), theme, cw, body_h, warnings=info["warnings"], tag="slide %d R" % idx)

                elif stype == "image":
                    img = _resolve_img(ss.get("image") or ss.get("image_path"), spec)
                    if not img:
                        info["warnings"].append("slide %d: 图片不存在：%s" % (idx, ss.get("image") or ss.get("image_path")))
                    else:
                        cap_h = 0.38 if ss.get("caption") else 0.0
                        pph = _sph(slide, ("PICTURE", "OBJECT", "BODY"))
                        if pph is not None and pph.width and pph.height:
                            bx, by, bw, bh = pph.left / EMU_IN, pph.top / EMU_IN, pph.width / EMU_IN, pph.height / EMU_IN
                        else:
                            bx, by, bw, bh = margin, top, content_w, body_h - cap_h
                        pic, uw, uh = _add_picture_fit(slide, img, bx, by, bw, max(1.0, bh - cap_h))
                        filled.append("PICTURE")
                        if ss.get("caption"):
                            add_textbox(slide, margin, bottom - 0.34, content_w, 0.32, ss["caption"], int(theme["sizes"]["caption"]),
                                        theme["colors"]["gray"], False, PP_ALIGN.CENTER, theme)

                elif stype == "table":
                    ok = _add_table(slide, ss, theme, (margin, top, content_w, body_h), info["warnings"], idx)
                    if ok:
                        filled.append("TABLE")
                    if ss.get("note"):
                        add_textbox(slide, margin, bottom - 0.32, content_w, 0.3, ss["note"], int(theme["sizes"]["caption"]), theme["colors"]["gray"], False, PP_ALIGN.LEFT, theme)
                else:
                    info["warnings"].append("slide %d: 未知类型 %s，按 bullets 处理" % (idx, stype))
                    items = ss.get("bullets") or []
                    _fill_bullets(slide.shapes.add_textbox(Inches(margin), Inches(top), Inches(content_w), Inches(body_h)).text_frame,
                                  items, int(theme["sizes"]["body"]), theme, content_w, body_h, warnings=info["warnings"], tag="slide %d" % idx)

        except Exception as e:
            info["warnings"].append("slide %d: 生成异常 %s: %s" % (idx, type(e).__name__, str(e)))

        # 页脚：来源 + 页码
        if theme.get("footer", True) and stype != "title":
            src = ss.get("source") or ""
            if src:
                add_textbox(slide, margin, H - 0.46, content_w - 0.7, 0.3, "来源：" + str(src), int(theme["sizes"]["footer"]),
                            theme["colors"]["gray"], False, PP_ALIGN.LEFT, theme)
            add_textbox(slide, W - margin - 0.6, H - 0.46, 0.6, 0.3, str(idx), int(theme["sizes"]["footer"]) + 1,
                        theme["colors"]["gray"], False, PP_ALIGN.RIGHT, theme)
        elif not theme.get("footer", True) or stype == "title":
            src = ss.get("source") or ""
            if src:
                add_textbox(slide, margin, H - 0.46, content_w - 0.7, 0.3, "来源：" + str(src), int(theme["sizes"]["footer"]),
                            theme["colors"]["gray"], False, PP_ALIGN.LEFT, theme)

        # 备注/讲稿
        notes = ss.get("notes") or ""
        if notes:
            slide.notes_slide.notes_text_frame.text = str(notes)
        elif stype not in ("title", "section"):
            info["warnings"].append("slide %d: 缺少讲稿备注（notes）" % idx)

        # 来源证据（非封面/章节页应有）
        if stype not in ("title", "section") and not ss.get("source"):
            info["warnings"].append("slide %d: 缺少来源定位（source）" % idx)

        _remove_empty_placeholders(slide)
        if template and not filled and stype in ("bullets", "two_column", "table", "image", "summary"):
            info["warnings"].append("slide %d: 未使用模板占位符（以文本框/自绘元素落位）" % idx)
        warnings.extend(info["warnings"])
        report_slides.append(info)

    out_dir = os.path.dirname(os.path.abspath(out_path))
    os.makedirs(out_dir, exist_ok=True)
    prs.save(out_path)
    report = {
        "engine": "slides_engine/1.0", "output": os.path.abspath(out_path), "sha256": _sha(out_path),
        "bytes": os.path.getsize(out_path), "template": os.path.abspath(template) if template else None,
        "template_info": tpl_info, "n_slides": len(slides_spec), "slides": report_slides, "warnings": warnings,
        "theme": theme, "theme_source": "+".join(theme_src), "template_theme": base_theme,
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
    }
    return report


def _resolve_img(p, spec):
    if not p:
        return None
    if os.path.isabs(p) and os.path.exists(p):
        return p
    base = spec.get("_base_dir") or os.getcwd()
    for cand in (os.path.join(base, p), os.path.join(base, "input", p), p):
        if os.path.exists(cand):
            return cand
    return None


def check_deck(pptx_path):
    prs = Presentation(pptx_path)
    rep = {"path": os.path.abspath(pptx_path), "sha256": _sha(pptx_path), "bytes": os.path.getsize(pptx_path),
           "n_slides": len(prs.slides), "width_in": round(prs.slide_width / EMU_IN, 3), "height_in": round(prs.slide_height / EMU_IN, 3),
           "slides": [], "warnings": []}
    for i, s in enumerate(prs.slides, 1):
        texts, pics, tables, has_notes = [], 0, 0, False
        total_chars = 0
        for sh in s.shapes:
            if sh.has_text_frame and sh.text_frame.text.strip():
                texts.append(sh.text_frame.text.strip())
                total_chars += len(sh.text_frame.text.strip())
            if sh.shape_type == 13 or sh.__class__.__name__ == "Picture":
                pics += 1
            if getattr(sh, "has_table", False) and sh.has_table:
                tables += 1
        try:
            nt = s.notes_slide.notes_text_frame.text.strip() if s.has_notes_slide else ""
            has_notes = bool(nt)
        except Exception:
            has_notes = False
        empty = (total_chars == 0 and pics == 0 and tables == 0)
        if empty:
            rep["warnings"].append("slide %d: 空页（无文本/图片/表格）" % i)
        if not has_notes and i > 1:
            rep["warnings"].append("slide %d: 无备注讲稿" % i)
        rep["slides"].append({"index": i, "n_shapes": len(s.shapes), "n_pictures": pics, "n_tables": tables,
                              "total_chars": total_chars, "has_notes": has_notes, "empty": empty,
                              "first_text": texts[0][:60] if texts else ""})
    rep["ok"] = (rep["n_slides"] > 0 and not any(x["empty"] for x in rep["slides"]))
    return rep


def export_preview(pptx_path, out_dir=None):
    """若系统有 soffice/libreoffice，导出 PDF 预览；返回 (ok, detail)。"""
    exe = shutil.which("soffice") or shutil.which("libreoffice") or shutil.which("soffice.bin")
    if not exe:
        return False, "LibreOffice(soffice) 不在 PATH；未导出 PDF 预览（可为空，不影响 pptx 可打开性）"
    out_dir = out_dir or os.path.dirname(os.path.abspath(pptx_path))
    try:
        p = subprocess.run([exe, "--headless", "--convert-to", "pdf", "--outdir", out_dir, os.path.abspath(pptx_path)],
                           capture_output=True, text=True, timeout=120)
        pdf = os.path.join(out_dir, os.path.splitext(os.path.basename(pptx_path))[0] + ".pdf")
        if os.path.exists(pdf):
            return True, pdf
        return False, "soffice 退出码 %s: %s" % (p.returncode, (p.stderr or "")[:200])
    except Exception as e:
        return False, "导出预览失败：%s: %s" % (type(e).__name__, e)


def _find_inputs(indir):
    spec_path, template = None, None
    cands = []
    for fn in sorted(os.listdir(indir)):
        p = os.path.join(indir, fn)
        low = fn.lower()
        if low.endswith((".pptx", ".potx")) and template is None:
            template = p
        if low.endswith(".json") and low != "case.json":
            cands.append(p)
        if low.endswith(".md"):
            pass
    for p in cands:
        try:
            d = json.load(open(p, encoding="utf-8"))
        except Exception:
            continue
        if isinstance(d, dict) and (p.lower().endswith("deck_spec.json") or p.lower().endswith("outline.json") or "slides" in d):
            spec_path = p
            break
    return spec_path, template


def main():
    ap = argparse.ArgumentParser(description="学术 PPT 生成/编辑/模板适配引擎")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p1 = sub.add_parser("inspect"); p1.add_argument("--template", required=True); p1.add_argument("--out")
    p2 = sub.add_parser("build"); p2.add_argument("--spec", required=True); p2.add_argument("--out", required=True)
    p2.add_argument("--template"); p2.add_argument("--report"); p2.add_argument("--export-preview", action="store_true")
    p3 = sub.add_parser("check"); p3.add_argument("--pptx", required=True); p3.add_argument("--out")
    p4 = sub.add_parser("pipeline"); p4.add_argument("--input", default="/input"); p4.add_argument("--work", default="/app/work"); p4.add_argument("--output", default="/app/output")
    p4.add_argument("--name", default="deck")
    args = ap.parse_args()

    if args.cmd == "inspect":
        info = inspect_template(args.template)
        s = json.dumps(info, ensure_ascii=False, indent=2)
        if args.out:
            open(args.out, "w", encoding="utf-8", newline="\n").write(s + "\n")
        print(s[:2000]); return 0
    if args.cmd == "build":
        spec = json.load(open(args.spec, encoding="utf-8"))
        spec["_base_dir"] = os.path.dirname(os.path.abspath(args.spec))
        tpl = args.template
        if not tpl:
            cand = [os.path.join(spec["_base_dir"], f) for f in os.listdir(spec["_base_dir"]) if f.lower().endswith((".pptx", ".potx"))]
            tpl = cand[0] if cand else None
        rep = build_deck(spec, args.out, template=tpl)
        if args.export_preview:
            ok, detail = export_preview(args.out)
            rep["preview"] = {"ok": ok, "detail": detail}
        rp = args.report or (os.path.splitext(args.out)[0] + "_build_report.json")
        open(rp, "w", encoding="utf-8", newline="\n").write(json.dumps(rep, ensure_ascii=False, indent=2) + "\n")
        print(json.dumps({"out": rep["output"], "slides": rep["n_slides"], "warnings": len(rep["warnings"]), "bytes": rep["bytes"]}, ensure_ascii=False))
        return 0
    if args.cmd == "check":
        rep = check_deck(args.pptx)
        s = json.dumps(rep, ensure_ascii=False, indent=2)
        if args.out:
            open(args.out, "w", encoding="utf-8", newline="\n").write(s + "\n")
        print(json.dumps({"ok": rep["ok"], "slides": rep["n_slides"], "warnings": rep["warnings"]}, ensure_ascii=False))
        return 0 if rep["ok"] else 2
    if args.cmd == "pipeline":
        os.makedirs(args.work, exist_ok=True); os.makedirs(args.output, exist_ok=True)
        spec_path, template = _find_inputs(args.input)
        case = {}
        cp = os.path.join(args.input, "case.json")
        if os.path.exists(cp):
            try: case = json.load(open(cp, encoding="utf-8"))
            except Exception: case = {}
        if not spec_path:
            fake = {"type": "title", "title": case.get("title") or "（缺少 deck_spec.json）",
                    "subtitle": "请在 /input 提供 deck_spec.json（见 references/deck-spec.md）"}
            spec = {"case_id": case.get("case_id"), "slides": [fake]}
            warn = "未找到 deck_spec.json；仅生成占位封面"
        else:
            spec = json.load(open(spec_path, encoding="utf-8"))
            spec["_base_dir"] = args.input
            warn = None
        case_id = case.get("case_id") or spec.get("case_id") or os.path.basename(os.path.abspath(args.input))
        pptx = os.path.join(args.output, args.name + ".pptx")
        rep = build_deck(spec, pptx, template=template)
        chk = check_deck(pptx)
        ok, detail = export_preview(pptx, args.output)
        evidence = [{"slide": i + 1, "title": s.get("title", ""), "source": s.get("source"), "notes": bool(s.get("notes"))}
                    for i, s in enumerate(spec.get("slides") or [])]
        dump = lambda name, obj: open(os.path.join(args.output, name), "w", encoding="utf-8", newline="\n").write(json.dumps(obj, ensure_ascii=False, indent=2) + "\n")
        dump("build_report.json", rep)
        dump("check_report.json", chk)
        dump("evidence_map.json", {"case_id": case_id, "slides": evidence})
        dump("template_map.json", rep.get("template_info") or {"note": "无模板；使用程序化默认版式"})
        status = "success" if chk.get("ok") and not (warn and not spec.get("slides")) else ("partial" if chk.get("ok") else "partial")
        if warn and len(spec.get("slides") or []) <= 1:
            status = "partial"
        result = {
            "schema_version": "slides-skill/v1", "case_id": case_id, "status": status,
            "task": case.get("task") or spec.get("task") or "",
            "output_contract": case.get("output_contract") or {},
            "summary": {"slides": rep["n_slides"], "pptx": os.path.basename(pptx), "template_used": bool(template),
                        "preview_pdf": detail if ok else None, "warnings": rep["warnings"]},
            "deck": {"pptx": os.path.basename(pptx), "bytes": rep["bytes"], "sha256": rep["sha256"], "slides": rep["slides"]},
            "evidence_map": evidence, "check": chk,
            "preview": {"ok": ok, "detail": detail},
            "limitations": (["未找到 deck_spec.json，仅输出占位封面"] if warn else []) +
                           (["未能导出 PDF 预览：" + detail] if not ok else []) +
                           ["文本溢出为估算（按字符宽度与字号），实际渲染以 PowerPoint/LibreOffice 为准"],
            "reproducibility": {"engine": "slides_engine/1.0", "command": "python3 scripts/slides_engine.py pipeline --input /input --work /app/work --output /app/output",
                                "python": sys.version.split()[0], "python_pptx": getattr(__import__("pptx"), "__version__", "?")},
            "provenance": {"input_files": sorted(os.listdir(args.input)), "spec": os.path.basename(spec_path) if spec_path else None,
                           "template": os.path.basename(template) if template else None},
        }
        # 若工作目录里有 edit_cycle.py 导出的 change_log.json，则把版本摘要并入结果
        change_summary = None
        for cand in (os.path.join(args.work, "edit", "change_log.json"), os.path.join(args.work, "change_log.json")):
            if os.path.exists(cand):
                try:
                    cl = json.load(open(cand, encoding="utf-8"))
                    change_summary = {
                        "current": cl.get("current"),
                        "n_versions": len(cl.get("versions") or []),
                        "versions": [{"version": v.get("version"), "reason": v.get("reason"), "parent": v.get("parent"),
                                      "n_slides": v.get("n_slides"), "deck_sha256": v.get("deck_sha256"),
                                      "warnings": len(v.get("warnings") or [])} for v in (cl.get("versions") or [])],
                        "events": cl.get("events"),
                    }
                except Exception:
                    change_summary = None
                break
        result["change_log"] = change_summary
        # 若工作目录/输出目录有 template_audit.py 导出的 template_audit.json，则并入审计摘要
        audit_summary = None
        for cand in (os.path.join(args.work, "template_audit.json"), os.path.join(args.output, "template_audit.json")):
            if os.path.exists(cand):
                try:
                    au = json.load(open(cand, encoding="utf-8"))
                    sm = au.get("summary") or {}
                    audit_summary = {"path": cand, "passed": sm.get("passed"), "errors": sm.get("errors"),
                                     "warnings": sm.get("warnings"), "error_checks": sm.get("error_checks"),
                                     "warning_checks": sm.get("warning_checks"), "pptx_sha256": au.get("pptx_sha256")}
                except Exception:
                    audit_summary = None
                break
        result["template_audit"] = audit_summary
        # 契约字段平铺：常用键映射
        for key, desc in (result["output_contract"] or {}).items():
            k = str(key).lower()
            if any(w in k for w in ("deck", "slide", "pptx", "演示", "幻灯")):
                result.setdefault(key, result["deck"])
            elif any(w in k for w in ("note", "讲稿", "备注")):
                result.setdefault(key, [{"slide": x["slide"], "notes": (spec.get("slides") or [])[x["slide"] - 1].get("notes", "")} for x in evidence])
            elif any(w in k for w in ("evidence", "map", "source", "证据", "映射")):
                result.setdefault(key, {"slides": evidence})
            elif any(w in k for w in ("template", "模板", "layout", "版式")):
                result.setdefault(key, {"template": os.path.basename(template) if template else None, "map": rep.get("template_info")})
            elif any(w in k for w in ("check", "quality", "检查", "render")):
                result.setdefault(key, chk)
            elif any(w in k for w in ("audit", "审计", "格式")):
                result.setdefault(key, audit_summary if audit_summary is not None
                                  else {"note": "未发现 template_audit.json：本包未运行 template_audit.py"})
            elif any(w in k for w in ("version", "change", "迭代", "版本", "编辑")):
                result.setdefault(key, change_summary if change_summary is not None
                                  else {"note": "未发现 change_log.json：本包未使用 edit_cycle.py"})
            elif any(w in k for w in ("result", "summary", "报告", "说明")):
                result.setdefault(key, result["summary"])
            else:
                result.setdefault(key, result["summary"])
        dump("result.json", result)
        print(json.dumps({"status": status, "case_id": case_id, "slides": rep["n_slides"], "warnings": len(rep["warnings"]), "out": os.path.abspath(args.output)}, ensure_ascii=False))
        return 0 if status == "success" else 2


if __name__ == "__main__":
    sys.exit(main())
