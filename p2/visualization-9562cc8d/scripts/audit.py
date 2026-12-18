# -*- coding: utf-8 -*-
"""图-数一致性审计：把渲染好的 SVG 反解回数值，逐元素与源数据核对。

为什么需要
----------
「图看起来对」和「图上的每个点都对应源数据的一行」是两件事。这个模块只读 SVG 文件本身：
  1. 从可见的刻度文本 + 刻度线位置重建坐标变换（不看任何内部变量）；
  2. 用重建的变换把每个 marker / 柱 / 误差线反解回数据值；
  3. 与源数据做最近邻匹配，报最大残差与匹配率；
  4. 顺带核对栏宽、字号、线宽、图例条目数、轴范围是否覆盖数据。

因此它同样能发现「代码改了但图没重画」这类不一致——因为比对的是磁盘上的 SVG。
"""

import json
import math
import re
import xml.etree.ElementTree as ET

NS = "{http://www.w3.org/2000/svg}"
PT_UNIT = 0.352778   # mm per pt；viewBox 单位 = 0.1 mm


def _tag(e):
    return e.tag.replace(NS, "") if isinstance(e.tag, str) else ""


def _f(v, d=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def _class(e):
    return (e.get("class") or "").strip()


def _num(s):
    if s is None:
        return None
    s = s.strip().replace("−", "-")
    try:
        return float(s)
    except ValueError:
        pass
    # 日期刻度：把 YYYY-MM-DD（可带时间）还原成 ordinal 天数，
    # 与 visualize 里日期轴的编码方式一致，这样日期轴也能做 x 方向反解。
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2})(?::(\d{2}))?)?$", s)
    if m:
        import datetime as _dt
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            base = _dt.date(y, mo, d).toordinal()
        except ValueError:
            return None
        hh = int(m.group(4) or 0)
        mi = int(m.group(5) or 0)
        ss = int(m.group(6) or 0)
        return base + (hh * 3600 + mi * 60 + ss) / 86400.0
    return None


def parse(path):
    tree = ET.parse(path)
    root = tree.getroot()
    vb = [_f(x) for x in (root.get("viewBox") or "0 0 0 0").replace(",", " ").split()]
    width_mm = None
    w = root.get("width") or ""
    m = re.match(r"([\d.]+)\s*mm", w)
    if m:
        width_mm = float(m.group(1))
    return root, vb, width_mm


def metadata(root):
    """Return the panel geometry embedded by charts.Figure, when present."""
    for element in root.iter():
        if _tag(element) == "metadata" and element.text:
            try:
                value = json.loads(element.text)
            except (TypeError, ValueError):
                return {}
            return value if isinstance(value, dict) else {}
    return {}


def _ticks(root, axis):
    """收集刻度：[(位置px, 数值)]。只读 text 内容与锚点坐标。"""
    out = []
    for g in root.iter():
        if _tag(g) == "g" and _class(g) == ("%stick" % axis):
            for t in g:
                if _tag(t) != "text":
                    continue
                val = _num(t.text)
                pos = _f(t.get("x")) if axis == "x" else _f(t.get("y"))
                if val is not None:
                    out.append((pos, val))
                    break
    return out


def _fit(ticks, log=False):
    """最小二乘拟合 v = a*p + b（log 时先取 log10）。返回 (a, b) 或 None。"""
    pts = [(p, (math.log10(v) if log else v)) for p, v in ticks if v is not None
           and (v > 0 or not log)]
    n = len(pts)
    if n < 2:
        return None
    sx = sum(p for p, _ in pts)
    sy = sum(v for _, v in pts)
    sxx = sum(p * p for p, _ in pts)
    sxy = sum(p * v for p, v in pts)
    den = n * sxx - sx * sx
    if abs(den) < 1e-9:
        return None
    a = (n * sxy - sx * sy) / den
    b = (sy - a * sx) / n
    if abs(a) < 1e-12:
        return None
    return a, b, n


def _inv(a, b, p, log=False):
    v = a * p + b
    return 10 ** v if log else v


def _marker_center(e):
    t = _tag(e)
    if t == "circle":
        return _f(e.get("cx")), _f(e.get("cy"))
    if t == "rect":
        x, y = _f(e.get("x")), _f(e.get("y"))
        w, h = _f(e.get("width")), _f(e.get("height"))
        return x + w / 2.0, y + h / 2.0
    if t == "polygon":
        # 多边形标记按顶点均值（重心）取中心：三角形/菱形/五边形都设计成重心=数据点位置，
        # 用包围盒中心会引入 0.15r 的系统偏移，导致反解残差虚高。
        pts = e.get("points") or ""
        nums = [_f(x) for x in re.split(r"[,\s]+", pts.strip()) if x]
        xs, ys = nums[0::2], nums[1::2]
        if not xs:
            return None
        return sum(xs) / len(xs), sum(ys) / len(ys)
    if t == "g":
        # cross / x：两条线的中点
        cs = []
        for ln in e:
            if _tag(ln) == "line":
                cs.append(((_f(ln.get("x1")) + _f(ln.get("x2"))) / 2.0,
                           (_f(ln.get("y1")) + _f(ln.get("y2"))) / 2.0))
        if cs:
            return (sum(c[0] for c in cs) / len(cs), sum(c[1] for c in cs) / len(cs))
    return None


def collect(root):
    """从 SVG 抽实际绘制的元素。"""
    markers, bars, errs, brackets, labels = [], [], [], [], {}
    outliers = []
    for e in root.iter():
        c = _class(e)
        t = _tag(e)
        if c == "pt":
            ctr = _marker_center(e)
            if ctr:
                markers.append(ctr)
        elif c == "outlier":
            ctr = _marker_center(e)
            if ctr:
                outliers.append(ctr)
                markers.append(ctr)
        elif c in ("bar", "hist") and t == "rect":
            bars.append((_f(e.get("x")), _f(e.get("y")), _f(e.get("width")), _f(e.get("height"))))
        elif c == "yerr":
            ys, xs = [], []
            for ln in e:
                if _tag(ln) == "line":
                    ys += [_f(ln.get("y1")), _f(ln.get("y2"))]
                    xs += [_f(ln.get("x1")), _f(ln.get("x2"))]
            if ys:
                errs.append((sum(xs) / len(xs), min(ys), max(ys)))
        elif c == "sig":
            brackets.append(e)
        elif t == "text" and c in ("xlabel", "ylabel", "ptitle"):
            labels[c] = (e.text or "").strip()
    return {"markers": markers, "bars": bars, "errs": errs,
            "brackets": len(brackets), "labels": labels, "n_outliers": len(outliers)}


def check(svg_path, source_points=None, *, expect_markers=None, expect_bars=None,
          expect_errs=None, expect_legend=None, expect_xcats=None, y_values=None, min_pt=6.0,
          target_width_mm=None, min_font_unit=None, logy=False, logx=False, source_bars=None):
    """主入口。source_points: [[x, y], ...] 源数据（用于最近邻匹配）。

    source_bars: [{"height": float, "base": float, "x": float（可选）}, ...]。
    每个 panel 独立重建坐标变换，再与全局源数据做最近邻匹配。

    返回 {"ok": bool, "checks": [...], "residual": {...}}
    """
    root, vb, width_mm = parse(svg_path)
    meta = metadata(root)
    meta_rects = (meta.get("panels") or []) if isinstance(meta, dict) else []
    checks = []

    def add(name, ok, detail):
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    # 1) 画布与栏宽
    if width_mm:
        ok = target_width_mm is None or abs(width_mm - target_width_mm) < 1.0
        add("栏宽匹配", ok, "画布宽 %.1f mm，目标 %.1f mm" %
            (width_mm, target_width_mm if target_width_mm else width_mm))

    # 2) 字号下限（按 viewBox 单位与 mm 的换算）
    unit_per_mm = (vb[2] / width_mm) if (width_mm and vb[2]) else 10.0
    min_pt_units = min_pt * PT_UNIT * unit_per_mm  # = pt * 0.3528 mm/pt * 单位/mm
    small = []
    for e in root.iter():
        if _tag(e) == "text":
            fs = _f(e.get("font-size"), 99)
            if fs < min_pt_units - 0.01:
                small.append("%s: %.1fpt" % ((e.text or "")[:14], fs / (PT_UNIT * unit_per_mm)))
    add("最小字号", not small, "低于 %.0f pt 的文本 %d 个%s" % (min_pt, len(small),
                                                          ("：" + "; ".join(small[:4])) if small else ""))

    # 3) 每个 panel 只使用自己的可见刻度重建变换。没有 panel 的旧 SVG 按单 panel 处理。
    panel_nodes = [e for e in root.iter() if _tag(e) == "g" and _class(e) == "panel"]
    scopes = panel_nodes or [root]
    panels = []
    got = {"markers": [], "bars": [], "errs": [], "brackets": 0,
           "labels": {}, "n_outliers": 0}
    n_xlabels = 0
    for index, scope in enumerate(scopes):
        part = collect(scope)
        for key in ("markers", "bars", "errs"):
            got[key].extend(part[key])
        got["brackets"] += part["brackets"]
        got["n_outliers"] += part["n_outliers"]
        got["labels"].update(part["labels"])

        xt = _ticks(scope, "x")
        yt = _ticks(scope, "y")
        xtick_groups = [g for g in scope.iter()
                        if _tag(g) == "g" and _class(g) == "xtick"]
        n_xlabels += len(xtick_groups)
        # data-kind 可明确声明类别轴；否则沿用旧行为，以不可解析的刻度文字识别。
        marked_categorical = any(g.get("data-kind") == "category" for g in xtick_groups)
        categorical = bool(xtick_groups) and (marked_categorical or not xt)
        fx = None if categorical else _fit(xt, log=logx)
        fy = _fit(yt, log=logy)
        rect = None
        if index < len(meta_rects) and isinstance(meta_rects[index], dict):
            candidate = meta_rects[index].get("rect")
            if isinstance(candidate, (list, tuple)) and len(candidate) == 4:
                rect = [float(x) for x in candidate]
        panels.append({"index": index, "got": part, "xt": xt, "yt": yt,
                       "categorical": categorical, "fx": fx, "fy": fy,
                       "rect": rect})

    categorical_x = all(p["categorical"] for p in panels)
    x_ok = all(p["categorical"] or p["fx"] is not None for p in panels)
    y_ok = all(p["fy"] is not None for p in panels)
    if categorical_x:
        add("x 轴为类别轴（刻度为文字）", True,
            "取到 %d 个类别刻度，不做数值反解，按组内点数与 y 反解核对" % n_xlabels)
    else:
        add("x 轴刻度可反解", x_ok, "取到 %d 个 x 刻度" % sum(len(p["xt"]) for p in panels))
    add("y 轴刻度可反解", y_ok, "取到 %d 个 y 刻度" % sum(len(p["yt"]) for p in panels))

    resid = {"max_abs": None, "max_rel": None, "match_rate": None, "n_svg": 0, "n_src": 0}
    spanx = abs(vb[2]) or 1.0
    spany = abs(vb[3]) or 1.0

    # 4) 点数一致（多 panel 时核对全图总数）
    if expect_markers is not None:
        add("marker 数量", len(got["markers"]) == expect_markers,
            "SVG 画出 %d 个，期望 %d 个" % (len(got["markers"]), expect_markers))
    if expect_bars is not None:
        add("柱/箱数量", len(got["bars"]) == expect_bars,
            "SVG 画出 %d 个，期望 %d 个" % (len(got["bars"]), expect_bars))
    if expect_errs is not None:
        add("误差线数量", len(got["errs"]) == expect_errs,
            "SVG 画出 %d 条，期望 %d 条" % (len(got["errs"]), expect_errs))

    # 5) 用各 panel 的变换反解 marker，再与全局源数据最近邻匹配。
    if source_points:
        src = [(float(x), float(y)) for x, y in source_points
               if x is not None and y is not None]
        matched, maxrel, worst = 0, 0.0, None
        unmatched = []
        for p in panels:
            fx, fy, categorical = p["fx"], p["fy"], p["categorical"]
            for (cx, cy) in p["got"]["markers"]:
                if fy is None or (fx is None and not categorical):
                    if len(unmatched) < 10:
                        unmatched.append({"panel": p["index"] + 1,
                                          "svg_px": [round(cx, 1), round(cy, 1)],
                                          "decoded": [None, None], "nearest_src": None,
                                          "rel_dev": None})
                    continue
                try:
                    vx = _inv(fx[0], fx[1], cx, logx) if fx else None
                    vy = _inv(fy[0], fy[1], cy, logy)
                except (OverflowError, ValueError):
                    continue
                best, bd = None, None
                for (sx, sy) in src:
                    if vx is None:
                        dy_num = (abs(math.log10(sy) - math.log10(vy))
                                  if logy and sy > 0 and vy > 0 else abs(sy - vy))
                        d = dy_num / (abs(fy[0]) * spany or 1.0)
                    else:
                        dx_num = (abs(math.log10(sx) - math.log10(vx))
                                  if logx and sx > 0 and vx > 0 else abs(sx - vx))
                        dx = dx_num / (abs(fx[0]) * spanx or 1.0)
                        dy_num = (abs(math.log10(sy) - math.log10(vy))
                                  if logy and sy > 0 and vy > 0 else abs(sy - vy))
                        dy = dy_num / (abs(fy[0]) * spany or 1.0)
                        d = max(dx, dy)
                    if bd is None or d < bd:
                        bd, best = d, (sx, sy)
                if bd is not None and bd < 0.02:
                    matched += 1
                    if bd > maxrel:
                        maxrel, worst = bd, ((vx, vy), best)
                elif len(unmatched) < 10:
                    unmatched.append({"panel": p["index"] + 1,
                                      "svg_px": [round(cx, 1), round(cy, 1)],
                                      "decoded": [None if vx is None else round(vx, 4),
                                                  round(vy, 4)],
                                      "nearest_src": best,
                                      "rel_dev": None if bd is None else round(bd, 5)})
        resid["n_svg"] = len(got["markers"])
        resid["n_src"] = len(src)
        resid["match_rate"] = round(matched / max(1, len(got["markers"])), 4)
        resid["max_rel"] = round(maxrel, 5)
        resid["worst"] = worst
        resid["unmatched"] = unmatched
        add("反解点与源数据匹配", resid["match_rate"] >= 0.98,
            "SVG %d 点中 %d 点匹配到源数据（%.1f%%），最大相对偏差 %.2f%%"
            % (len(got["markers"]), matched, 100 * (resid["match_rate"] or 0),
               100 * (resid["max_rel"] or 0)))

    # 5b) 柱顶/柱底是无序数值对；hist 与 bar 一样逐根匹配。可选 x 也参与距离。
    if source_bars is not None:
        src = []
        for b in source_bars:
            try:
                height, base = float(b["height"]), float(b["base"])
                sx = b.get("x")
                sx = None if sx is None else float(sx)
            except (KeyError, TypeError, ValueError):
                continue
            src.append((height, base, sx))
        bar_resid = {"max_abs": None, "max_rel": None, "match_rate": None,
                     "n_svg": len(got["bars"]), "n_src": len(src),
                     "residuals": [], "unmatched": []}
        matched, maxrel, maxabs = 0, 0.0, 0.0
        for p in panels:
            fx, fy, categorical = p["fx"], p["fy"], p["categorical"]
            for rect in p["got"]["bars"]:
                x, y, w, h = rect
                if fy is None:
                    if len(bar_resid["unmatched"]) < 10:
                        bar_resid["unmatched"].append({"panel": p["index"] + 1,
                                                       "svg_px": list(rect),
                                                       "decoded": None, "nearest_src": None,
                                                       "rel_dev": None})
                    continue
                try:
                    top = _inv(fy[0], fy[1], y, logy)
                    bottom = _inv(fy[0], fy[1], y + h, logy)
                    vx = _inv(fx[0], fx[1], x + w / 2.0, logx) if fx else None
                except (OverflowError, ValueError):
                    continue
                decoded = sorted((top, bottom))
                best, bd, best_abs = None, None, None
                for height, base, sx in src:
                    source_pair = sorted((height, base))
                    abs_pair = [abs(decoded[i] - source_pair[i]) for i in (0, 1)]
                    scaled_pair = [(abs(math.log10(decoded[i]) - math.log10(source_pair[i]))
                                    if logy and decoded[i] > 0 and source_pair[i] > 0 else abs_pair[i])
                                   for i in (0, 1)]
                    d = max(scaled_pair) / (abs(fy[0]) * spany or 1.0)
                    if sx is not None and not categorical:
                        if vx is None:
                            continue
                        dx_num = (abs(math.log10(sx) - math.log10(vx))
                                  if logx and sx > 0 and vx > 0 else abs(sx - vx))
                        dx = dx_num / (abs(fx[0]) * spanx or 1.0)
                        d = max(d, dx)
                    if bd is None or d < bd:
                        bd, best, best_abs = d, (height, base, sx), abs_pair
                if bd is not None and bd < 0.02:
                    matched += 1
                    maxrel = max(maxrel, bd)
                    maxabs = max(maxabs, max(best_abs))
                    bar_resid["residuals"].append({
                        "panel": p["index"] + 1,
                        "decoded": decoded, "source": list(best[:2]),
                        "abs": best_abs, "rel_dev": bd})
                elif len(bar_resid["unmatched"]) < 10:
                    bar_resid["unmatched"].append({
                        "panel": p["index"] + 1, "svg_px": list(rect),
                        "decoded": [None if vx is None else round(vx, 4)] + decoded,
                        "nearest_src": best,
                        "rel_dev": None if bd is None else round(bd, 5)})
        bar_resid["match_rate"] = round(matched / max(1, len(got["bars"])), 4)
        bar_resid["max_rel"] = round(maxrel, 5)
        bar_resid["max_abs"] = round(maxabs, 6) if matched else None
        resid["bars"] = bar_resid
        add("反解柱与源数据匹配", bar_resid["match_rate"] >= 0.98,
            "SVG %d 根柱中 %d 根匹配到源数据（%.1f%%），最大绝对残差 %s"
            % (len(got["bars"]), matched, 100 * (bar_resid["match_rate"] or 0),
               "无" if bar_resid["max_abs"] is None else "%.4g" % bar_resid["max_abs"]))

    # 6) 轴范围覆盖数据。单 panel 保持原计算；多 panel 使用各轴范围的并集。
    coverage_fits = [p["fy"] for p in panels if p["fy"] is not None]
    if y_values and coverage_fits:
        vals = [v for v in y_values if isinstance(v, (int, float))]
        if vals:
            ranges = []
            for panel in panels:
                fy = panel.get("fy")
                if fy is None:
                    continue
                rect = panel.get("rect")
                top = rect[1] if rect else 0.0
                bottom = (rect[1] + rect[3]) if rect else vb[3]
                ylo = _inv(fy[0], fy[1], bottom, logy)
                yhi = _inv(fy[0], fy[1], top, logy)
                ranges.append((min(ylo, yhi), max(ylo, yhi)))
            axis_lo = min(r[0] for r in ranges)
            axis_hi = max(r[1] for r in ranges)
            coverage_tol = max(abs(axis_hi - axis_lo) * 1e-3, 1e-9)
            lo_ok = min(vals) >= axis_lo - coverage_tol
            hi_ok = max(vals) <= axis_hi + coverage_tol
            add("y 轴覆盖数据范围", lo_ok and hi_ok,
                "数据 [%.4g, %.4g]，轴 [%.4g, %.4g]" % (min(vals), max(vals), axis_lo, axis_hi))

    # 7) 图例条目
    if expect_legend is not None:
        n = 0
        for g in root.iter():
            if _tag(g) == "g" and _class(g) == "legend":
                n = sum(1 for t in g if _tag(t) == "text")
                break
        add("图例条目数", n == expect_legend,
            "图例文本 %d 行，期望 %d 行（含标题时差 1）" % (n, expect_legend))

    # 7b) 类别轴刻度数（轴已直接标注组名时，不再要求图例）
    if expect_xcats is not None:
        add("x 轴类别数", n_xlabels == expect_xcats,
            "轴上 %d 个类别刻度，期望 %d 个" % (n_xlabels, expect_xcats))

    # 8) 轴标目存在性
    for k, need in (("xlabel", True), ("ylabel", True)):
        if need:
            txt = got["labels"].get(k)
            add("%s 存在" % k, bool(txt), "内容：%s" % (txt or "缺失"))

    ok = all(c["ok"] for c in checks)
    return {"ok": ok, "checks": checks, "residual": resid,
            "svg": {"width_mm": width_mm, "viewbox": vb,
                    "n_markers": len(got["markers"]), "n_bars": len(got["bars"]),
                    "n_errs": len(got["errs"]), "n_sig": got["brackets"]}}


def summary(result):
    bad = [c for c in result["checks"] if not c["ok"]]
    if not bad:
        return "全部 %d 项通过" % len(result["checks"])
    return "%d/%d 项未通过：%s" % (len(bad), len(result["checks"]),
                                   "；".join("%s（%s）" % (c["check"], c["detail"]) for c in bad[:4]))


if __name__ == "__main__":
    import sys
    r = check(sys.argv[1])
    print(json.dumps(r, ensure_ascii=False, indent=1))
