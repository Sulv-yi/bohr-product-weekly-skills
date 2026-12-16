# -*- coding: utf-8 -*-
"""发表级 SVG 图表引擎（纯标准库，无第三方依赖）。

单位系统
--------
1 SVG 用户单位 = 0.1 mm（SCALE = 10）。因此：
  单栏 88 mm  -> viewBox 宽 880
  双栏 183 mm -> viewBox 宽 1830
字号按 pt 声明并换算成用户单位：1 pt = 0.3528 mm = 3.528 单位。
所以 8 pt 正文 = 28.2 单位，7 pt 刻度 = 24.7 单位，6 pt 下限 = 21.2 单位。

为什么不用 matplotlib
--------------------
1. 提交包只收文本，PNG 不合法；SVG 是文本且是矢量，天然满足「发表级导出」。
2. 字体嵌入、栏宽、最小字号、线宽这些期刊硬约束需要精确控制到 pt/mm，直接写 SVG 最稳。
3. 每个图元坐标都可反解回数据值，便于 audit.py 做「图-数一致」逐元素校验。

坐标可逆性
----------
每个 Scale 都保留正反变换；Panel 把所有标度、图元边界写进 `<metadata>` 的 JSON，
audit.py 既可用 metadata 复算，也可只读刻度文本重建变换做独立核对。
"""

import json
import math

from palette import (AXIS_COLOR, GRID_COLOR, SIG_COLOR, TEXT_COLOR,
                     style, gray_hex)

SCALE = 10.0            # 1 用户单位 = 0.1 mm
PT = 0.352778 * SCALE   # 1 pt -> 用户单位

FONT_STACK = ("Arial, Helvetica, 'Nimbus Sans', 'Noto Sans CJK SC', 'Source Han Sans SC', "
              "'Microsoft YaHei', 'WenQuanYi Zen Hei', 'Droid Sans Fallback', sans-serif")

# 期刊常用栏宽（mm）
COLUMN_WIDTH_MM = {"single": 88.0, "1.5": 120.0, "double": 183.0}


def mm(v):
    return v * SCALE


class Scale:
    """一维标度：数据值 <-> 用户单位坐标。"""

    def __init__(self, dmin, dmax, pmin, pmax, log=False):
        self.log = bool(log)
        if self.log:
            eps = 1e-12
            self.dmin = max(dmin, eps)
            self.dmax = max(dmax, self.dmin * 10)
        else:
            self.dmin, self.dmax = float(dmin), float(dmax)
        if self.dmax == self.dmin:
            pad = abs(self.dmin) * 0.05 or 1.0
            self.dmax += pad
            self.dmin -= pad
        self.pmin, self.pmax = float(pmin), float(pmax)
        self._lt = math.log10 if self.log else None

    def _u(self, v):
        return self._lt(v) if self.log else v

    def fwd(self, v):
        a, b = self._u(self.dmin), self._u(self.dmax)
        if b == a:
            return self.pmin
        t = (self._u(v) - a) / (b - a)
        return self.pmin + t * (self.pmax - self.pmin)

    def inv(self, p):
        a, b = self._u(self.dmin), self._u(self.dmax)
        t = (p - self.pmin) / (self.pmax - self.pmin)
        u = a + t * (b - a)
        return 10 ** u if self.log else u

    def span(self):
        return abs(self.pmax - self.pmin)

    def to_json(self):
        return {"dmin": self.dmin, "dmax": self.dmax, "pmin": self.pmin,
                "pmax": self.pmax, "log": self.log}


def nice_ticks(lo, hi, target=5, log=False):
    """1/2/5 x 10^k 的整齐刻度。log 轴按十进制数量级给主刻度，2..9 作次刻度。"""
    if log:
        lo, hi = max(lo, 1e-12), max(hi, 1e-12)
        e0, e1 = math.floor(math.log10(lo)), math.ceil(math.log10(hi))
        e1 = max(e1, e0 + 1)
        majors = [10 ** e for e in range(e0, e1 + 1)]
        minor = []
        for e in range(e0, e1):
            for k in range(2, 10):
                v = k * 10 ** e
                if lo <= v <= hi:
                    minor.append(v)
        return [v for v in majors if lo * 0.999 <= v <= hi * 1.001], minor

    if hi == lo:
        hi = lo + 1
    raw = (hi - lo) / max(1, target - 1)
    mag = 10 ** math.floor(math.log10(raw))
    # 从最小的整齐步长往上试，取第一个能给出 >=3 个刻度的步长，
    # 避免「跨度刚好落在两档之间」时整根轴只剩 1 个刻度。
    best = None
    for mult in (0.1, 0.2, 0.25, 0.5, 1, 2, 2.5, 5, 10, 20):
        step = mag * mult
        if step <= 0:
            continue
        start = math.floor(lo / step) * step
        ticks, v = [], start
        while v <= hi + step * 1e-9:
            if v >= lo - step * 1e-9:
                ticks.append(round(v, 12))
            v += step
        if len(ticks) < 3:
            continue
        if best is None or len(ticks) <= target + 2:
            best = ticks
            if 3 <= len(ticks) <= target:
                break
    ticks = best if best else [lo, (lo + hi) / 2.0, hi]
    return ticks, []


def fmt_tick(v, step=None):
    if v == 0:
        return "0"
    av = abs(v)
    if av >= 1e5 or av < 1e-3:
        return "%g" % v
    if step is not None and step >= 1:
        return "%d" % round(v)
    if step is not None and step >= 0.1:
        s = "%.1f" % v
        return s.rstrip("0").rstrip(".")
    s = "%.3g" % v
    return s


def esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


class Panel:
    """一块绘图区：自己的 x/y 标度、轴标目、图元清单。"""

    def __init__(self, fig, rect, xlabel="", ylabel="", xunit="", yunit="",
                 logx=False, logy=False, letter=None, title=None):
        self.fig = fig
        self.x0, self.y0, self.w, self.h = rect
        self.xlabel, self.ylabel = xlabel, ylabel
        self.xunit, self.yunit = xunit, yunit
        self.logx, self.logy = logx, logy
        self.letter = letter
        self.title = title
        self.xticks = ([], [])
        self.yticks = ([], [])
        self.xscale = Scale(0, 1, self.x0, self.x0 + self.w)
        self.yscale = Scale(0, 1, self.y0 + self.h, self.y0)   # y 轴向上
        self.items = []
        self.notes = []
        self.cat_labels = None      # 类别轴：刻度位置 -> 组名
        self.x_tick_labels = None   # 自定义刻度文本：{数值: 文本}，用于日期轴
        self.x_label_rotate = 0     # 类别过多/名字过长时旋转刻度，避免互相压字
        self.x_label_offset = 8.2   # x 轴标目距轴线的 mm 数；旋转标签时向下移动

    # ---- 数据范围与标度 ----
    def set_xlim(self, lo, hi):
        self.xscale = Scale(lo, hi, self.x0, self.x0 + self.w, self.logx)
        self.xlim = (lo, hi)

    def set_ylim(self, lo, hi):
        self.yscale = Scale(lo, hi, self.y0 + self.h, self.y0, self.logy)
        self.ylim = (lo, hi)

    def auto_xlim(self, vals, pad=0.06):
        vals = [v for v in vals if v is not None]
        lo, hi = min(vals), max(vals)
        if lo == hi:
            lo, hi = lo - 1, hi + 1
        if self.logx:
            return self.set_xlim(lo / (1 + pad * 3), hi * (1 + pad * 3))
        d = hi - lo
        self.set_xlim(lo - d * pad, hi + d * pad)

    def auto_ylim(self, vals, pad=0.08, include_zero=False):
        vals = [v for v in vals if v is not None]
        lo, hi = min(vals), max(vals)
        if include_zero and lo > 0:
            lo = 0.0
        if lo == hi:
            lo, hi = lo - 1, hi + 1
        d = hi - lo
        if self.logy:
            return self.set_ylim(max(lo / (1 + pad * 2), 1e-12), hi * (1 + pad * 2))
        self.set_ylim(lo - d * pad, hi + d * pad)

    # ---- 坐标换算 ----
    def px(self, v):
        return self.xscale.fwd(v)

    def py(self, v):
        return self.yscale.fwd(v)

    # ---- 图元 ----
    def point(self, x, y, gi=0, size=1.0, shape=None, opacity=1.0, cls="pt"):
        st = style(gi)
        sh = shape or st["shape"]
        cx, cy = self.px(x), self.py(y)
        r = 3.0 * size
        self.items.append({"kind": "marker", "shape": sh, "cx": cx, "cy": cy,
                           "r": r, "color": st["color"], "gray": st["gray"],
                           "cls": cls, "gi": gi, "data": [x, y], "opacity": opacity})

    def jitter_point(self, x, y, dx, gi=0, size=1.0):
        self.point(x + dx, y, gi, size=size)

    def error_bar(self, x, y, lo, hi, gi=0, cap=3.0, width=1.2, cls="err"):
        st = style(gi)
        self.items.append({"kind": "yerr", "x": self.px(x), "y1": self.py(hi),
                           "y2": self.py(lo), "y": self.py(y), "cap": cap,
                           "width": width, "color": st["color"], "cls": cls,
                           "gi": gi, "data": {"x": x, "y": y, "lo": lo, "hi": hi}})

    def bar(self, x, height, base=0.0, gi=0, width_data=0.6, hatch=False,
            edge=True, alpha=1.0):
        st = style(gi)
        x0 = self.px(x - width_data / 2.0)
        x1 = self.px(x + width_data / 2.0)
        y0 = self.py(base)
        y1 = self.py(height)
        self.items.append({"kind": "bar", "x": min(x0, x1), "y": min(y0, y1),
                           "w": abs(x1 - x0), "h": abs(y1 - y0), "color": st["color"],
                           "gray": st["gray"], "hatch": hatch, "edge": edge,
                           "alpha": alpha, "cls": "bar", "gi": gi,
                           "data": {"x": x, "height": height, "base": base}})

    def box(self, x, q1, med, q3, wlo, whi, gi=0, width_data=0.5, outliers=()):
        st = style(gi)
        x0 = self.px(x - width_data / 2.0)
        x1 = self.px(x + width_data / 2.0)
        self.items.append({"kind": "box", "x": x0, "w": x1 - x0,
                           "y_q1": self.py(q1), "y_q3": self.py(q3), "y_med": self.py(med),
                           "y_wlo": self.py(wlo), "y_whi": self.py(whi),
                           "color": st["color"], "gray": st["gray"], "cls": "box", "gi": gi,
                           "data": {"x": x, "q1": q1, "med": med, "q3": q3,
                                    "whisker_lo": wlo, "whisker_hi": whi}})
        for ov in outliers:
            self.point(x, ov, gi, size=0.7, shape="circle", opacity=0.55, cls="outlier")

    def line(self, xs, ys, gi=0, width=1.6, dashed=None, marker=True, cls="line",
             color=None, shape=None):
        st = style(gi)
        pts = [[self.px(x), self.py(y)] for x, y in zip(xs, ys) if y is not None]
        dash = st["dash"] if dashed is None else dashed
        self.items.append({"kind": "polyline", "pts": pts, "color": color or st["color"],
                           "width": width, "dash": dash, "marker": marker,
                           "shape": shape or st["shape"], "cls": cls, "gi": gi,
                           "data": list(zip(xs, ys))})

    def vline(self, x, label=None, dash="4 3", color="#888888", width=0.9, cls="ref"):
        self.items.append({"kind": "vline", "x": self.px(x), "y0": self.y0,
                           "y1": self.y0 + self.h, "label": label, "dash": dash,
                           "color": color, "width": width, "cls": cls, "data": {"x": x}})

    def hist_bars(self, edges, counts, gi=0, cls="hist"): 
        st = style(gi)
        bars = []
        for i in range(len(counts)):
            a, b = self.px(edges[i]), self.px(edges[i + 1])
            y0 = self.py(0)
            y1 = self.py(counts[i])
            bars.append([a, min(y0, y1), b - a, abs(y1 - y0)])
        self.items.append({"kind": "hist", "bars": bars, "color": st["color"],
                           "gray": st["gray"], "cls": cls, "gi": gi,
                           "edges": list(edges), "counts": list(counts)})

    def hline(self, y, label=None, dash="4 3", color="#888888", width=0.9, cls="ref"):
        self.items.append({"kind": "hline", "y": self.py(y), "x0": self.x0, "x1": self.x0 + self.w,
                           "label": label, "dash": dash, "color": color, "width": width,
                           "cls": cls, "data": {"y": y}})

    def sig_bracket(self, x1, x2, y, text, h=None, cls="sig"):
        self.items.append({"kind": "bracket", "x1": self.px(x1), "x2": self.px(x2),
                           "y": self.py(y), "h": h or mm(2.0), "text": text,
                           "color": SIG_COLOR, "cls": cls,
                           "data": {"x1": x1, "x2": x2, "y": y, "text": text}})

    def note(self, text, x=None, y=None, cls="note"):
        self.notes.append({"text": text, "x": x, "y": y, "cls": cls})

    # ---- 轴 ----
    def _axis_svg(self):
        out = []
        ax = AXIS_COLOR
        # 轴框（只画左、下，符合期刊习惯）
        out.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" stroke-width="%.2f"/>'
                   % (self.x0, self.y0 + self.h, self.x0, self.y0, ax, 0.75 * PT))
        out.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" stroke-width="%.2f"/>'
                   % (self.x0, self.y0 + self.h, self.x0 + self.w, self.y0 + self.h, ax, 0.75 * PT))

        # x 刻度
        majors, minors = self.xticks
        if not majors:
            majors, minors = nice_ticks(self.xscale.dmin, self.xscale.dmax, 5, self.logx)
        step = (majors[1] - majors[0]) if len(majors) > 1 else None
        out.append('<g class="xaxis">')
        for v in minors:
            x = self.px(v)
            out.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" stroke-width="%.2f"/>'
                       % (x, self.y0 + self.h, x, self.y0 + self.h + mm(1.0), ax, 0.5 * PT))
        for v in majors:
            x = self.px(v)
            out.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" stroke-width="%.2f"/>'
                       % (x, self.y0 + self.h, x, self.y0 + self.h + mm(1.8), ax, 0.75 * PT))
            if self.cat_labels is not None:
                try:
                    lab = self.cat_labels[int(round(v))]
                except (IndexError, ValueError):
                    lab = fmt_tick(v, step)
            elif self.x_tick_labels:
                lab = self.x_tick_labels.get(round(v, 6), fmt_tick(v, step))
            else:
                lab = fmt_tick(v, step)
            tx, ty = x, self.y0 + self.h + mm(2.6)
            if self.x_label_rotate:
                out.append('<g class="xtick" data-kind="%s"><text x="%.1f" y="%.1f" font-family="%s" font-size="%.1f" '
                           'fill="%s" text-anchor="end" dominant-baseline="hanging" '
                           'transform="rotate(%.1f %.1f %.1f)">%s</text></g>'
                           % ("category" if self.cat_labels is not None else "numeric",
                              tx, ty, FONT_STACK, 7 * PT, TEXT_COLOR,
                              -abs(self.x_label_rotate), tx, ty, esc(lab)))
                continue
            out.append('<g class="xtick" data-kind="%s"><text x="%.1f" y="%.1f" font-family="%s" font-size="%.1f" '
                       'fill="%s" text-anchor="middle" dominant-baseline="hanging">%s</text></g>'
                       % ("category" if self.cat_labels is not None else "numeric",
                          tx, ty, FONT_STACK, 7 * PT, TEXT_COLOR, esc(lab)))
        out.append('</g>')

        # y 刻度
        majors, minors = self.yticks
        if not majors:
            majors, minors = nice_ticks(self.yscale.dmin, self.yscale.dmax, 5, self.logy)
        step = (majors[1] - majors[0]) if len(majors) > 1 else None
        out.append('<g class="yaxis">')
        for v in minors:
            y = self.py(v)
            out.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" stroke-width="%.2f"/>'
                       % (self.x0, y, self.x0 - mm(1.0), y, ax, 0.5 * PT))
        for v in majors:
            y = self.py(v)
            out.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" stroke-width="%.2f"/>'
                       % (self.x0, y, self.x0 - mm(1.8), y, ax, 0.75 * PT))
            out.append('<g class="ytick"><text x="%.1f" y="%.1f" font-family="%s" font-size="%.1f" '
                       'fill="%s" text-anchor="end" dominant-baseline="middle">%s</text></g>'
                       % (self.x0 - mm(2.4), y, FONT_STACK, 7 * PT, TEXT_COLOR,
                          esc(fmt_tick(v, step))))
        out.append('</g>')

        # 轴标目（带单位）
        xl = self.xlabel + ((" (%s)" % self.xunit) if self.xunit else "")
        yl = self.ylabel + ((" (%s)" % self.yunit) if self.yunit else "")
        if xl:
            out.append('<text class="xlabel" x="%.1f" y="%.1f" font-family="%s" font-size="%.1f" '
                       'fill="%s" text-anchor="middle">%s</text>'
                       % (self.x0 + self.w / 2.0, self.y0 + self.h + mm(self.x_label_offset), FONT_STACK,
                          8 * PT, TEXT_COLOR, esc(xl)))
        if yl:
            cx = self.x0 - mm(9.6)
            cy = self.y0 + self.h / 2.0
            out.append('<text class="ylabel" x="%.1f" y="%.1f" font-family="%s" font-size="%.1f" '
                       'fill="%s" text-anchor="middle" transform="rotate(-90 %.1f %.1f)">%s</text>'
                       % (cx, cy, FONT_STACK, 8 * PT, TEXT_COLOR, cx, cy, esc(yl)))
        return "\n".join(out)

    def _items_svg(self):
        out = []
        # 网格线先画，压在数据之下
        for it in self.items:
            if it["kind"] == "grid":
                out.append('<line class="grid" x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" '
                           'stroke="%s" stroke-width="%.2f"/>'
                           % (it["x1"], it["y1"], it["x2"], it["y2"],
                              it["color"], it["width"] * PT))
        for it in self.items:
            k = it["kind"]
            if k == "grid":
                continue
            if k == "marker":
                out.append(_marker_svg(it))
            elif k == "yerr":
                x, y1, y2, cap = it["x"], it["y1"], it["y2"], it["cap"]
                out.append('<g class="yerr"><line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" '
                           'stroke="%s" stroke-width="%.2f"/>'
                           '<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" stroke-width="%.2f"/>'
                           '<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" stroke-width="%.2f"/>'
                           '</g>'
                           % (x, y2, x, y1, it["color"], it["width"] * PT,
                              x - cap, y2, x + cap, y2, it["color"], it["width"] * PT,
                              x - cap, y1, x + cap, y1, it["color"], it["width"] * PT))
            elif k == "bar":
                fill = it["color"] if not it["hatch"] else "url(#hatch_%d)" % it["gi"]
                op = (' fill-opacity="%.2f"' % it["alpha"]) if it["alpha"] < 1 else ""
                edge = (' stroke="%s" stroke-width="%.2f"' % (AXIS_COLOR, 0.5 * PT)) if it["edge"] else ""
                out.append('<rect class="bar" x="%.1f" y="%.1f" width="%.1f" height="%.1f" '
                           'fill="%s"%s%s/>' % (it["x"], it["y"], it["w"], it["h"], fill, op, edge))
            elif k == "hist":
                for (x, y, w, h) in it["bars"]:
                    out.append('<rect class="hist" x="%.1f" y="%.1f" width="%.1f" height="%.1f" '
                               'fill="%s" stroke="#FFFFFF" stroke-width="%.2f"/>'
                               % (x, y, w, h, it["color"], 0.6 * PT))
            elif k == "box":
                x, w = it["x"], it["w"]
                c = it["color"]
                g = gray_hex(it["gray"])
                out.append('<g class="box">')
                out.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="%s" '
                           'fill-opacity="0.32" stroke="%s" stroke-width="%.2f"/>'
                           % (x, it["y_q3"], w, abs(it["y_q1"] - it["y_q3"]), c, c, 0.8 * PT))
                out.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" stroke-width="%.2f"/>'
                           % (x, it["y_med"], x + w, it["y_med"], AXIS_COLOR, 1.1 * PT))
                xm = x + w / 2.0
                out.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" stroke-width="%.2f"/>'
                           % (xm, it["y_q3"], xm, it["y_whi"], g, 0.8 * PT))
                out.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" stroke-width="%.2f"/>'
                           % (xm, it["y_q1"], xm, it["y_wlo"], g, 0.8 * PT))
                out.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" stroke-width="%.2f"/>'
                           % (xm - mm(1.6), it["y_whi"], xm + mm(1.6), it["y_whi"], g, 0.8 * PT))
                out.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" stroke-width="%.2f"/>'
                           % (xm - mm(1.6), it["y_wlo"], xm + mm(1.6), it["y_wlo"], g, 0.8 * PT))
                out.append('</g>')
            elif k == "polyline":
                pts = " ".join("%.1f,%.1f" % (x, y) for x, y in it["pts"])
                dash = (' stroke-dasharray="%s"' % it["dash"]) if it["dash"] else ""
                out.append('<polyline class="line" points="%s" fill="none" stroke="%s" '
                           'stroke-width="%.2f"%s stroke-linejoin="round" stroke-linecap="round"/>'
                           % (pts, it["color"], it["width"] * PT, dash))
                if it["marker"]:
                    for (x, y) in it["pts"]:
                        out.append(_marker_svg({"shape": it["shape"], "cx": x, "cy": y, "r": 2.3,
                                                "color": it["color"], "cls": "pt", "opacity": 1.0}))
            elif k == "hline":
                dash = (' stroke-dasharray="%s"' % it["dash"]) if it["dash"] else ""
                out.append('<line class="ref" x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" '
                           'stroke-width="%.2f"%s/>'
                           % (it["x0"], it["y"], it["x1"], it["y"], it["color"],
                              it["width"] * PT, dash))
                if it["label"]:
                    out.append('<text class="ref" x="%.1f" y="%.1f" font-family="%s" font-size="%.1f" '
                               'fill="%s">%s</text>'
                               % (it["x1"] - mm(1.5), it["y"] - mm(1.2), FONT_STACK,
                                  6.5 * PT, "#666666", esc(it["label"])), )
            elif k == "vline":
                dash = (' stroke-dasharray="%s"' % it["dash"]) if it["dash"] else ""
                out.append('<line class="ref" x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" '
                           'stroke-width="%.2f"%s/>'
                           % (it["x"], it["y0"], it["x"], it["y1"], it["color"],
                              it["width"] * PT, dash))
                if it["label"]:
                    out.append('<text class="ref" x="%.1f" y="%.1f" font-family="%s" font-size="%.1f" '
                               'fill="%s" text-anchor="end">%s</text>'
                               % (it["x"] - mm(1.2), it["y0"] + mm(3.0), FONT_STACK,
                                  6.5 * PT, "#666666", esc(it["label"])))
            elif k == "bracket":
                x1, x2, y, h = it["x1"], it["x2"], it["y"], it["h"]
                out.append('<g class="sig"><path d="M%.1f %.1f L%.1f %.1f L%.1f %.1f L%.1f %.1f" '
                           'fill="none" stroke="%s" stroke-width="%.2f"/>'
                           '<text x="%.1f" y="%.1f" font-family="%s" font-size="%.1f" fill="%s" '
                           'text-anchor="middle">%s</text></g>'
                           % (x1, y, x1, y - h, x2, y - h, x2, y, it["color"], 0.8 * PT,
                              (x1 + x2) / 2.0, y - h - mm(1.2), FONT_STACK, 7 * PT,
                              it["color"], esc(it["text"])))
        return "\n".join(out)

    def svg(self):
        g = ['<g class="panel" data-letter="%s">' % esc(self.letter or "")]
        if self.title:
            g.append('<text class="ptitle" x="%.1f" y="%.1f" font-family="%s" font-size="%.1f" '
                     'fill="%s" text-anchor="middle" font-weight="bold">%s</text>'
                     % (self.x0 + self.w / 2.0, self.y0 - mm(3.2), FONT_STACK, 8 * PT,
                        TEXT_COLOR, esc(self.title)))
        if self.letter:
            g.append('<text class="panel-letter" x="%.1f" y="%.1f" font-family="%s" '
                     'font-size="%.1f" font-weight="bold" fill="%s">%s</text>'
                     % (self.x0 - mm(2.0), self.y0 - mm(2.4), FONT_STACK, 9 * PT,
                        TEXT_COLOR, esc(self.letter)))
        g.append(self._axis_svg())
        g.append(self._items_svg())
        for n in self.notes:
            g.append('<text class="note" x="%.1f" y="%.1f" font-family="%s" font-size="%.1f" '
                     'fill="%s">%s</text>'
                     % (n["x"] if n["x"] is not None else self.x0,
                        n["y"] if n["y"] is not None else self.y0 + self.h + mm(13.0),
                        FONT_STACK, 6.5 * PT, "#444444", esc(n["text"])))
        g.append('</g>')
        return "\n".join(g)

    def meta(self):
        return {"rect": [self.x0, self.y0, self.w, self.h],
                "xscale": self.xscale.to_json(), "yscale": self.yscale.to_json(),
                "xlabel": self.xlabel, "xunit": self.xunit,
                "ylabel": self.ylabel, "yunit": self.yunit,
                "letter": self.letter,
                "n_markers": (sum(1 for i in self.items if i["kind"] == "marker") +
                              sum(len(i["pts"]) for i in self.items
                                  if i["kind"] == "polyline" and i.get("marker"))),
                "n_bars": sum(len(i["bars"]) if i["kind"] == "hist" else 1
                              for i in self.items if i["kind"] in ("bar", "hist")),
                "n_err": sum(1 for i in self.items if i["kind"] == "yerr"),
                "n_lines": sum(1 for i in self.items if i["kind"] == "polyline"),
                "n_sig": sum(1 for i in self.items if i["kind"] == "bracket")}


def _marker_body(it):
    cx, cy, r = it["cx"], it["cy"], it["r"]
    c, sh = it["color"], it["shape"]
    op = (' fill-opacity="%.2f"' % it["opacity"]) if it.get("opacity", 1.0) < 1 else ""
    if sh == "square":
        return ('<rect class="pt" x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="%s"%s '
                'stroke="#FFFFFF" stroke-width="%.2f"/>'
                % (cx - r, cy - r, 2 * r, 2 * r, c, op, 0.5 * PT))
    if sh == "triangle":
        # 三角形按重心对称，保证「顶点坐标均值 = (cx, cy)」，反解审计才能精确对到数据值
        pts = "%.1f,%.1f %.1f,%.1f %.1f,%.1f" % (cx, cy - r * 1.05, cx - r * 1.0, cy + r * 0.525,
                                                cx + r * 1.0, cy + r * 0.525)
        return ('<polygon class="pt" points="%s" fill="%s"%s stroke="#FFFFFF" '
                'stroke-width="%.2f"/>' % (pts, c, op, 0.5 * PT))
    if sh == "diamond":
        pts = "%.1f,%.1f %.1f,%.1f %.1f,%.1f %.1f,%.1f" % (cx, cy - r * 1.2, cx + r * 1.2, cy,
                                                          cx, cy + r * 1.2, cx - r * 1.2, cy)
        return ('<polygon class="pt" points="%s" fill="%s"%s stroke="#FFFFFF" '
                'stroke-width="%.2f"/>' % (pts, c, op, 0.5 * PT))
    if sh == "pentagon":
        pts = []
        for k in range(5):
            a = -math.pi / 2 + k * 2 * math.pi / 5
            pts.append("%.1f,%.1f" % (cx + r * 1.15 * math.cos(a), cy + r * 1.15 * math.sin(a)))
        return ('<polygon class="pt" points="%s" fill="%s"%s stroke="#FFFFFF" '
                'stroke-width="%.2f"/>' % (" ".join(pts), c, op, 0.5 * PT))
    if sh == "cross":
        return ('<g class="pt"><line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" '
                'stroke-width="%.2f"/><line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" '
                'stroke-width="%.2f"/></g>'
                % (cx - r, cy, cx + r, cy, c, 1.1 * PT, cx, cy - r, cx, cy + r, c, 1.1 * PT))
    if sh == "x":
        return ('<g class="pt"><line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" '
                'stroke-width="%.2f"/><line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" '
                'stroke-width="%.2f"/></g>'
                % (cx - r * 0.85, cy - r * 0.85, cx + r * 0.85, cy + r * 0.85, c, 1.1 * PT,
                   cx - r * 0.85, cy + r * 0.85, cx + r * 0.85, cy - r * 0.85, c, 1.1 * PT))
    if sh == "hexagon":
        pts = []
        for k in range(6):
            a = -math.pi / 2 + k * math.pi / 3
            pts.append("%.1f,%.1f" % (cx + r * 1.15 * math.cos(a), cy + r * 1.15 * math.sin(a)))
        return ('<polygon class="pt" points="%s" fill="%s"%s stroke="#FFFFFF" '
                'stroke-width="%.2f"/>' % (" ".join(pts), c, op, 0.5 * PT))
    return ('<circle class="pt" cx="%.1f" cy="%.1f" r="%.1f" fill="%s"%s stroke="#FFFFFF" '
            'stroke-width="%.2f"/>' % (cx, cy, r, c, op, 0.5 * PT))


def _marker_svg(it):
    """渲染一个标记；class 由调用方指定（pt / outlier / legend-pt）。"""
    cls = it.get("cls") or "pt"
    out = _marker_body(it)
    return out if cls == "pt" else out.replace('class="pt"', 'class="%s"' % cls)


class Figure:
    """一张图：画布 + 若干面板 + 图例 + 图注底注。"""

    def __init__(self, width_mm=88.0, height_mm=66.0, dpi_note=300,
                 title="", desc=""):
        self.w_mm, self.h_mm = float(width_mm), float(height_mm)
        self.W, self.H = mm(self.w_mm), mm(self.h_mm)
        self.panels = []
        self.legend_items = []
        self.title = title
        self.desc = desc
        self.dpi_note = dpi_note

    def panel(self, rect, **kw):
        p = Panel(self, rect, **kw)
        self.panels.append(p)
        return p

    def legend(self, entries, x=None, y=None, ncol=1, title=None, marker_size=1.0):
        self.legend_items = entries
        self._legend_pos = (x, y, ncol, title, marker_size)

    def svg(self):
        head = ('<svg xmlns="http://www.w3.org/2000/svg" width="%.2fmm" height="%.2fmm" '
                'viewBox="0 0 %.0f %.0f" role="img" aria-labelledby="figtitle figdesc">'
                % (self.w_mm, self.h_mm, self.W, self.H))
        out = [head]
        if self.title:
            out.append('<title id="figtitle">%s</title>' % esc(self.title))
        if self.desc:
            out.append('<desc id="figdesc">%s</desc>' % esc(self.desc))
        out.append('<metadata>%s</metadata>' % esc(json.dumps(self.meta(), ensure_ascii=False)))
        out.append('<defs>')
        for i in range(8):
            st = style(i)
            out.append('<pattern id="hatch_%d" width="6" height="6" patternUnits="userSpaceOnUse" '
                       'patternTransform="rotate(45)"><rect width="6" height="6" fill="#FFFFFF"/>'
                       '<line x1="0" y1="0" x2="0" y2="6" stroke="%s" stroke-width="2.2"/></pattern>'
                       % (i, st["color"]))
        out.append('</defs>')
        out.append('<rect width="100%" height="100%" fill="#FFFFFF"/>')
        for p in self.panels:
            out.append(p.svg())
        if self.legend_items:
            out.append(self._legend_svg())
        out.append('</svg>')
        return "\n".join(out)

    def _legend_svg(self):
        x, y, ncol, title, ms = getattr(self, "_legend_pos", (None, None, 1, None, 1.0))
        n = len(self.legend_items)
        if x is None:
            x = self.W - mm(2.0) - mm(14.0) * ncol
        if y is None:
            y = mm(3.0)
        out = ['<g class="legend">']
        if title:
            out.append('<text x="%.1f" y="%.1f" font-family="%s" font-size="%.1f" fill="%s">%s</text>'
                       % (x, y, FONT_STACK, 7 * PT, TEXT_COLOR, esc(title)))
            y += mm(3.4)
        row_h = mm(4.2)
        for i, e in enumerate(self.legend_items):
            col = i // max(1, math.ceil(n / max(1, ncol)))
            row = i % max(1, math.ceil(n / max(1, ncol)))
            ex = x + col * mm(14.0)
            ey = y + row * row_h
            st = style(e.get("gi", i))
            if e.get("kind") == "bar":
                out.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="%s" '
                           'stroke="%s" stroke-width="%.2f"/>'
                           % (ex, ey - mm(2.0), mm(3.4), mm(2.6), st["color"], AXIS_COLOR, 0.5 * PT))
            elif e.get("kind") == "line":
                dash = (' stroke-dasharray="%s"' % st["dash"]) if st["dash"] else ""
                out.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" '
                           'stroke-width="%.2f"%s/>'
                           % (ex, ey - mm(0.8), ex + mm(3.6), ey - mm(0.8), st["color"], 1.6 * PT, dash))
            else:
                out.append(_marker_svg({"shape": e.get("shape", st["shape"]), "cx": ex + mm(1.6),
                                        "cy": ey - mm(0.8), "r": 2.6 * ms, "color": st["color"],
                                        "cls": "legend-pt", "opacity": 1.0}))
            out.append('<text x="%.1f" y="%.1f" font-family="%s" font-size="%.1f" fill="%s">%s</text>'
                       % (ex + mm(4.4), ey, FONT_STACK, 7 * PT, TEXT_COLOR, esc(e.get("label", ""))))
        out.append('</g>')
        return "\n".join(out)

    def meta(self):
        return {"width_mm": self.w_mm, "height_mm": self.h_mm,
                "unit_per_mm": SCALE, "pt_to_unit": PT,
                "panels": [p.meta() for p in self.panels],
                "legend": [{"label": e.get("label"), "gi": e.get("gi")} for e in self.legend_items]}

    def save(self, path):
        s = self.svg()
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(s)
        return s


def gridlines(panel, which="y", color=GRID_COLOR, width=0.4):
    """给面板加浅色网格线（放在数据之下，需在画图元前调用）。"""
    out = []
    majors, _ = (panel.yticks if which == "y" else panel.xticks)
    if not majors:
        majors, _ = nice_ticks(*(panel.yscale.dmin, panel.yscale.dmax, 5, panel.logy)) \
            if which == "y" else nice_ticks(*(panel.xscale.dmin, panel.xscale.dmax, 5, panel.logx))
    for v in majors:
        if which == "y":
            y = panel.py(v)
            out.append({"kind": "grid", "x1": panel.x0, "y1": y, "x2": panel.x0 + panel.w,
                        "y2": y, "color": color, "width": width})
        else:
            x = panel.px(v)
            out.append({"kind": "grid", "x1": x, "y1": panel.y0, "x2": x,
                        "y2": panel.y0 + panel.h, "color": color, "width": width})
    for g in out:
        panel.items.append(dict(g, cls="grid", gi=0))
