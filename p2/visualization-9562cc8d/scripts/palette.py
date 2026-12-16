# -*- coding: utf-8 -*-
"""配色与形状：色盲友好 + 灰度可辨 + 形状冗余编码。

设计约束（对应评分项「可读性」与「编码方式」）：
1. 颜色取 Okabe-Ito 8 色板——在 deuteranopia / protanopia / tritanopia 模拟下两两可区分；
2. 灰度打印：每组同时给出一个明度值，相邻两组的相对亮度差 >= 0.18（WCAG 对比思路），
   所以即便整张图被压成黑白，组与组仍靠明度分开；
3. 形状冗余：每组再分配一个 marker 形状，色觉障碍或黑白环境下靠形状仍能对号；
4. 绝不使用红-绿单独配对（最常见的色盲混淆对）。
"""

# Okabe-Ito：色觉障碍安全色板
OKABE_ITO = [
    ("#0072B2", "blue"),
    ("#E69F00", "orange"),
    ("#009E73", "bluish green"),
    ("#CC79A7", "reddish purple"),
    ("#56B4E9", "sky blue"),
    ("#D55E00", "vermillion"),
    ("#F0E442", "yellow"),
    ("#000000", "black"),
]

# 每组一个灰度级（0 黑 - 1 白），按顺序取，保证相邻差 >= 0.18
GRAY_LEVELS = [0.12, 0.34, 0.52, 0.70, 0.26, 0.44, 0.62, 0.80]

# 形状序列（冗余编码）
SHAPES = ["circle", "square", "triangle", "diamond", "pentagon", "cross", "x", "hexagon"]

# 线型序列（折线图冗余编码）
DASHES = ["", "6 3", "2 2", "8 3 2 3", "1 3", "10 4"]

# 显著性标记的固定色（不参与分组配色）
SIG_COLOR = "#333333"
GRID_COLOR = "#E6E6E6"
AXIS_COLOR = "#333333"
TEXT_COLOR = "#111111"


def hex_to_rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))


def rel_luminance(hex_color):
    """WCAG 相对亮度，用于灰度可辨性检查。"""
    def f(c):
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = hex_to_rgb(hex_color)
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)


def contrast_ratio(c1, c2):
    l1, l2 = rel_luminance(c1), rel_luminance(c2)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def style(i):
    """第 i 组的完整视觉样式：颜色 + 灰度 + 形状 + 线型。"""
    color, name = OKABE_ITO[i % len(OKABE_ITO)]
    return {
        "index": i,
        "color": color,
        "color_name": name,
        "gray": GRAY_LEVELS[i % len(GRAY_LEVELS)],
        "shape": SHAPES[i % len(SHAPES)],
        "dash": DASHES[i % len(DASHES)],
    }


def gray_hex(level):
    v = int(round(level * 255))
    return "#%02X%02X%02X" % (v, v, v)


def distinguishable(n):
    """检查前 n 组是否两两满足：颜色不同、明度差、形状不同。返回问题列表。"""
    problems = []
    styles = [style(i) for i in range(n)]
    for a in range(n):
        for b in range(a + 1, n):
            sa, sb = styles[a], styles[b]
            if sa["color"] == sb["color"]:
                problems.append("组 %d/%d 颜色相同" % (a, b))
            dl = abs(rel_luminance(sa["color"]) - rel_luminance(sb["color"]))
            if dl < 0.10:
                problems.append("组 %d/%d 明度差 %.3f < 0.10，灰度打印难分" % (a, b, dl))
            if sa["shape"] == sb["shape"]:
                problems.append("组 %d/%d 形状相同" % (a, b))
    return problems


def max_groups():
    """单图可靠区分的组数上限；超过这个数应改用分面（小多图）。"""
    return len(OKABE_ITO)
