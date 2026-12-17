#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""template_audit.py — 模板套用 / 版式约束 / 字体配色 / 图表适配 / 批量一致性 的逐页审计。

用法：
  python scripts/template_audit.py --pptx deck.pptx --template template.pptx --out template_audit.json [--spec deck_spec.json] [--strict]

检查项（每项都写到 JSON 的 checks 下，问题汇总到 issues）：
  template_layouts   每页是否使用了模板中真实存在的版式（母版/版式继承可查）
  theme_preserved    deck 的 theme1.xml 是否与模板逐字节一致（主题字体与配色未被覆盖）
  bounds             所有形状是否在页面版心内（±0.02in 容差）
  picture_aspect     图片显示宽高比 vs 原图像素宽高比（>2% 记变形）
  fonts              出现的字体是否都在模板主题字体 / spec 主题字体白名单内
  font_sizes         文本字号分布与最小字号（<10pt 记可读性问题）
  text_overflow_est  文本按字符宽度估算的行高是否超出形状高度（估算，非像素渲染）
  table_shapes       表格形状的位置/尺寸与行列数（是否超出版心）
  footer_page        内容页是否有页码与来源页脚
  title_consistency  同一版式下标题位置是否一致（批量一致性）

退出码：0 通过；1 存在 error（或 --strict 下存在 warning）。
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import statistics
import sys
import zipfile

from pptx import Presentation
from pptx.util import Emu

EMU_IN = 914400


def sha_bytes(b):
    return hashlib.sha256(b).hexdigest()


def theme_zip_hash(path):
    try:
        z = zipfile.ZipFile(path)
        names = [n for n in z.namelist() if n.startswith("ppt/theme/theme") and n.endswith(".xml")]
        if not names:
            return None
        return sha_bytes(z.read(sorted(names)[0]))
    except Exception:
        return None


def _inches(v):
    return round((v or 0) / EMU_IN, 3)


def _iter_runs(shape):
    if not getattr(shape, "has_text_frame", False) or not shape.has_text_frame:
        return
    for p in shape.text_frame.paragraphs:
        for r in p.runs:
            yield r


def _ea_font(run):
    try:
        ns = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
        rPr = run._r.find("{http://schemas.openxmlformats.org/drawingml/2006/main}rPr")
        if rPr is None:
            return None
        ea = rPr.find(ns + "ea")
        return ea.get("typeface") if ea is not None else None
    except Exception:
        return None


def audit(pptx_path, template_path, spec=None):
    prs = Presentation(pptx_path)
    tpl = Presentation(template_path) if template_path else None
    W, H = prs.slide_width / EMU_IN, prs.slide_height / EMU_IN
    out = {"schema": "template_audit/1.0", "pptx": os.path.abspath(pptx_path), "pptx_sha256": sha_bytes(open(pptx_path, "rb").read()),
           "template": os.path.abspath(template_path) if template_path else None,
           "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
           "slide_size_in": [round(W, 3), round(H, 3)], "checks": {}, "issues": []}

    def issue(check, severity, msg, slide=None):
        it = {"check": check, "severity": severity, "message": msg}
        if slide is not None:
            it["slide"] = slide
        out["issues"].append(it)

    # ---------- 1. 模板版式继承 ----------
    if tpl is not None:
        tpl_layouts = [l.name for l in tpl.slide_layouts]
        used, bad = [], []
        for i, s in enumerate(prs.slides, 1):
            nm = s.slide_layout.name
            used.append({"slide": i, "layout": nm})
            if nm not in tpl_layouts:
                bad.append({"slide": i, "layout": nm})
                issue("template_layouts", "error", "版式 %r 不在模板版式清单中" % nm, i)
        out["checks"]["template_layouts"] = {
            "template_layout_count": len(tpl_layouts), "template_layouts": tpl_layouts,
            "used": used, "unknown": bad,
            "unique_layouts_used": sorted(set(u["layout"] for u in used)),
            "master_count_deck": len(prs.slide_masters), "master_count_template": len(tpl.slide_masters),
            "ok": not bad,
        }
        # ---------- 2. 主题保留 ----------
        hd, ht = theme_zip_hash(pptx_path), theme_zip_hash(template_path)
        same = (hd is not None and hd == ht)
        out["checks"]["theme_preserved"] = {"deck_theme_sha256": hd, "template_theme_sha256": ht, "identical": same,
                                            "ok": same}
        if not same:
            issue("theme_preserved", "error", "deck 的 theme1.xml 与模板不一致（主题字体/配色可能被改写）")
    else:
        out["checks"]["template_layouts"] = {"ok": None, "note": "未提供模板，跳过模板继承检查"}
        out["checks"]["theme_preserved"] = {"ok": None, "note": "未提供模板，跳过主题一致性检查"}

    # ---------- 字体白名单 ----------
    allowed = set()
    if spec and isinstance(spec.get("theme"), dict):
        allowed |= set((spec["theme"].get("fonts") or {}).values())
    if tpl is not None:
        try:
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import slides_engine  # noqa: E402
            allowed |= set(slides_engine._template_theme(template_path).get("fonts", {}).values())
        except Exception:
            pass
    allowed |= {"Calibri", "Microsoft YaHei"}
    allowed.discard(None)
    allowed.discard("")

    bounds, aspects, fonts_used, sizes, overflow, tables, titles = [], [], {}, {}, [], [], []
    footer = {"slides_missing_page_number": [], "slides_missing_source": []}
    spec_slides = (spec or {}).get("slides") or []

    for i, s in enumerate(prs.slides, 1):
        txt_all = "\n".join(sh.text_frame.text for sh in s.shapes if getattr(sh, "has_text_frame", False) and sh.has_text_frame)
        # 3. bounds
        for sh in s.shapes:
            l, t = _inches(sh.left), _inches(sh.top)
            w, h = _inches(sh.width), _inches(sh.height)
            if l < -0.02 or t < -0.02 or l + w > W + 0.02 or t + h > H + 0.02:
                bounds.append({"slide": i, "shape": sh.name, "box_in": [l, t, w, h], "type": sh.shape_type is not None and str(sh.shape_type)})
                issue("bounds", "error", "形状 %r 超出版心: %s" % (sh.name, [l, t, w, h]), i)
            if w <= 0 or h <= 0:
                bounds.append({"slide": i, "shape": sh.name, "box_in": [l, t, w, h], "zero_size": True})
                issue("bounds", "warning", "形状 %r 尺寸为 0" % sh.name, i)
        # 4. 图片比例 & 9. 表格
        for sh in s.shapes:
            if sh.__class__.__name__ == "Picture":
                try:
                    px_w, px_h = sh.image.size
                    native = px_w / float(px_h)
                    shown = sh.width / float(sh.height)
                    dev = abs(shown - native) / native
                    aspects.append({"slide": i, "shape": sh.name, "native_ratio": round(native, 4), "shown_ratio": round(shown, 4),
                                    "deviation": round(dev, 4), "ok": dev <= 0.02})
                    if dev > 0.02:
                        issue("picture_aspect", "error", "图片 %r 比例偏差 %.1f%%（原生 %.3f → 显示 %.3f）" % (sh.name, dev * 100, native, shown), i)
                except Exception:
                    aspects.append({"slide": i, "shape": sh.name, "ok": None, "note": "无法读取原图尺寸"})
            if getattr(sh, "has_table", False) and sh.has_table:
                tb = sh.table
                tables.append({"slide": i, "shape": sh.name, "rows": len(tb.rows), "cols": len(tb.columns),
                               "box_in": [_inches(sh.left), _inches(sh.top), _inches(sh.width), _inches(sh.height)]})
                if len(tb.rows) < 2:
                    issue("table_shapes", "warning", "表格 %r 少于 2 行（可能只有表头）" % sh.name, i)
        # 5/6/7. 字体、字号、溢出估算
        for sh in s.shapes:
            if not getattr(sh, "has_text_frame", False) or not sh.has_text_frame:
                continue
            tf = sh.text_frame
            text = tf.text
            if not text.strip():
                continue
            max_pt = 0.0
            for r in _iter_runs(sh):
                nm = r.font.name
                ea = _ea_font(r)
                for f in (nm, ea):
                    if f:
                        fonts_used[f] = fonts_used.get(f, 0) + 1
                        if f not in allowed:
                            issue("fonts", "error", "字体 %r 不在模板/规范字体白名单内" % f, i)
                if r.font.size is not None:
                    pt = round(r.font.size.pt, 1)
                    sizes[str(pt)] = sizes.get(str(pt), 0) + 1
                    max_pt = max(max_pt, pt)
                    if pt < 10:
                        issue("font_sizes", "warning", "字号 %.1fpt < 10pt（可读性风险）" % pt, i)
            if max_pt > 0:
                try:
                    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                    import slides_engine  # noqa: E402
                    bw = _inches(sh.width) - 0.08
                    bh = _inches(sh.height) - 0.04
                    lines = slides_engine._est_lines(text, max(0.3, bw), max_pt)
                    need = lines * max_pt * 1.18 / 72.0 + 0.04
                    if need > bh * 1.05:
                        overflow.append({"slide": i, "shape": sh.name, "est_lines": lines, "need_in": round(need, 2),
                                         "box_h_in": round(bh, 2), "font_pt": max_pt})
                        issue("text_overflow_est", "warning", "形状 %r 估算需要 %.2fin 高，实际 %.2fin（%d 行 @%.1fpt）" % (sh.name, need, bh, lines, max_pt), i)
                except Exception:
                    pass
        # 10. 标题位置
        tshape = None
        for sh in s.shapes:
            if sh.is_placeholder:
                try:
                    if "TITLE" in str(sh.placeholder_format.type):
                        tshape = sh
                        break
                except Exception:
                    pass
        if tshape is None:
            for sh in s.shapes:
                if getattr(sh, "has_text_frame", False) and sh.has_text_frame and sh.text_frame.text.strip():
                    tshape = sh
                    break
        if tshape is not None and spec_slides and i <= len(spec_slides) and spec_slides[i - 1].get("type") not in ("title", "section"):
            titles.append({"slide": i, "layout": s.slide_layout.name, "title": tshape.text_frame.text.strip()[:40] if tshape.has_text_frame else "",
                           "left_in": _inches(tshape.left), "top_in": _inches(tshape.top)})
        # 8. 页脚：页码 + 来源
        has_page_no = False
        for p in txt_all.split("\n"):
            if p.strip() == str(i):
                has_page_no = True
                break
        if not has_page_no and i > 1:  # 第 1 页按封面处理，不要求页码
            footer["slides_missing_page_number"].append(i)
            if spec_slides and i <= len(spec_slides) and spec_slides[i - 1].get("type") not in ("title", "section"):
                issue("footer_page", "warning", "内容页缺页码", i)
        stype = spec_slides[i - 1].get("type") if spec_slides and i <= len(spec_slides) else None
        if stype not in ("title", "section") and stype is not None:
            if "来源：" not in txt_all and "来源:" not in txt_all:
                footer["slides_missing_source"].append(i)
                issue("footer_page", "warning", "内容页缺“来源：”页脚", i)
    out["checks"]["bounds"] = {"n_issues": len(bounds), "items": bounds, "ok": not any(x.get("type") for x in bounds) and not any(x.get("zero_size") for x in bounds)}
    out["checks"]["picture_aspect"] = {"n_pictures": len(aspects), "items": aspects, "ok": all(x.get("ok") is not False for x in aspects)}
    out["checks"]["fonts"] = {"allowed": sorted(allowed), "used": fonts_used,
                              "ok": all(f in allowed for f in fonts_used)}
    out["checks"]["font_sizes"] = {"distribution": dict(sorted(sizes.items(), key=lambda kv: -kv[1])),
                                   "min_pt": min((float(k) for k in sizes), default=None),
                                   "max_pt": max((float(k) for k in sizes), default=None),
                                   "ok": all(float(k) >= 10 for k in sizes)}
    out["checks"]["text_overflow_est"] = {"n_flagged": len(overflow), "items": overflow, "ok": not overflow,
                                          "note": "字符宽度估算（CJK=1em, ASCII≈0.55em），非像素渲染"}
    out["checks"]["table_shapes"] = {"items": tables, "ok": True}
    out["checks"]["footer_page"] = {"cover_exempt": True, "slides_missing_page_number": footer["slides_missing_page_number"],
                                    "slides_missing_source": footer["slides_missing_source"],
                                    "slides_total": len(prs.slides)}
    groups = {}
    for t in titles:
        groups.setdefault(t["layout"], []).append(t)
    incons = []
    for lay, items in groups.items():
        if len(items) < 2:
            continue
        mtop = statistics.median(x["top_in"] for x in items)
        mleft = statistics.median(x["left_in"] for x in items)
        for x in items:
            if abs(x["top_in"] - mtop) > 0.25 or abs(x["left_in"] - mleft) > 0.25:
                incons.append({"layout": lay, "slide": x["slide"], "title_top": x["top_in"], "title_left": x["left_in"],
                               "median_top": round(mtop, 3), "median_left": round(mleft, 3)})
                issue("title_consistency", "warning", "版式 %r 下标题位置偏离中位数（top %.2f vs %.2f）" % (lay, x["top_in"], mtop), x["slide"])
    out["checks"]["title_consistency"] = {"groups": {k: len(v) for k, v in groups.items()}, "items": titles,
                                          "inconsistent": incons, "ok": not incons}
    errors = [x for x in out["issues"] if x["severity"] == "error"]
    warns = [x for x in out["issues"] if x["severity"] == "warning"]
    out["summary"] = {"errors": len(errors), "warnings": len(warns),
                      "error_checks": sorted(set(x["check"] for x in errors)),
                      "warning_checks": sorted(set(x["check"] for x in warns)),
                      "passed": not errors}
    return out


def main():
    ap = argparse.ArgumentParser(description="模板套用与版式一致性审计")
    ap.add_argument("--pptx", required=True)
    ap.add_argument("--template")
    ap.add_argument("--spec")
    ap.add_argument("--out")
    ap.add_argument("--strict", action="store_true", help="warning 也视为失败")
    args = ap.parse_args()
    spec = json.load(open(args.spec, encoding="utf-8")) if args.spec else None
    rep = audit(args.pptx, args.template, spec)
    out = args.out or os.path.join(os.path.dirname(os.path.abspath(args.pptx)), "template_audit.json")
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        json.dump(rep, f, ensure_ascii=False, indent=2)
    ok = rep["summary"]["passed"] and (not args.strict or rep["summary"]["warnings"] == 0)
    print(json.dumps({"ok": ok, "out": out, "errors": rep["summary"]["errors"], "warnings": rep["summary"]["warnings"],
                      "error_checks": rep["summary"]["error_checks"], "warning_checks": rep["summary"]["warning_checks"]},
                     ensure_ascii=False))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
