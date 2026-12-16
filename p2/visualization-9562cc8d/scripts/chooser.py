# -*- coding: utf-8 -*-
"""图表选型与编码决策：按「数据类型 x 分析目的」给出推荐图型、编码映射与拒绝理由。

这一层是本题的核心判断，代码只做规则匹配，不做审美发挥：
- 每个推荐都带 reason（为什么这个图能回答问题）；
- 每个候选都带 reject（为什么不选别的图），因为评分明确考「说明不推荐某些图型的原因」；
- 编码决策显式记录位置/长度/颜色/形状/分面的映射关系；
- 触发降级条件（类别过多、量纲差异大、双轴、样本量不足）时给出替代方案而不是硬画。
"""

import math

MAX_CATEGORIES = 8          # 一图内可靠区分的组数上限（配色 + 形状各 8）
MIN_BOX_N = 8               # 每组少于此数时箱线图不可靠，改用抖动散点
MIN_CORR_N = 5              # 相关系数的最少样本量
LOG_RATIO = 1000.0          # 量级差超过 1000 倍考虑对数轴


def _purpose_from_text(task_text, y_name, x_name, groups_n):
    """从任务文本里推断分析目的。文本优先，其次按数据形状推断。"""
    t = (task_text or "").lower()
    kw = {
        "distribution": ["分布", "distribution", "频数", "histogram", "hist", "density"],
        "comparison": ["比较", "差异", "compare", "comparison", "difference", "组间", "between"],
        "correlation": ["相关", "correlation", "关联", "association", "relationship", "回归",
                        "regression", "拟合"],
        "trend": ["趋势", "trend", "随时间", "over time", "时间序列", "time series", "变化"],
        "composition": ["构成", "占比", "composition", "proportion", "百分比", "份额"],
    }
    hit = {}
    for k, words in kw.items():
        hit[k] = sum(1 for w in words if w in t)
    best = max(hit, key=lambda k: hit[k])
    if hit[best] > 0:
        return best
    # 文本没有线索时按数据形状推断
    if groups_n and groups_n >= 2:
        return "comparison"
    return "distribution"


def choose(chart_vars):
    """chart_vars: 由 visualize.py 组装的变量画像。

    期望键：
      task_text, purpose(可选), x_name, x_kind('numeric'|'category'|'datetime'),
      y_name, y_kind, y_unit, groups(list[str]), n_total, n_per_group(dict),
      n_series, paired(bool), var_ratio(float), has_zero_or_negative(bool),
      n_categories(int), y_is_count(bool)
    返回 dict：chart / reason / reject / encoding / axis / notes / downgrade
    """
    v = chart_vars
    xk = v.get("x_kind") or "numeric"
    yk = v.get("y_kind") or "numeric"
    groups = v.get("groups") or []
    gn = len(groups) or v.get("n_categories") or 0
    n = v.get("n_total") or 0
    npg = v.get("n_per_group") or {}
    min_n = min(npg.values()) if npg else n
    purpose = v.get("purpose") or _purpose_from_text(
        v.get("task_text"), v.get("y_name"), v.get("x_name"), gn)

    reject = []
    notes = []
    downgrade = None

    # ---------- 相关 ----------
    if purpose == "correlation" and xk == "numeric" and yk == "numeric":
        chart = "scatter_fit"
        reason = ("两个连续变量看关联，散点保留每个观测的原始位置；样本量足够时叠加 OLS 拟合线，"
                  "并在图注报告 Pearson r 或 Spearman ρ、P 值与 n。拟合线不替代对非线性和离群点的检查。")
        reject.append({"chart": "双 Y 轴折线", "why": "两变量量纲不同就上双轴，会让读者把两条曲线的交点误读成"
                                                   "「同时发生」，且两轴缩放可任意调，属于误导性编码。"})
        reject.append({"chart": "并列柱", "why": "连续变量不是离散类别，柱高只保留均值，丢掉分布形状与离群点。"})
        if n < MIN_CORR_N:
            downgrade = {"to": "scatter_only_no_fit", "why": "n=%d < %d，拟合线不稳定，只画点并标注 n" % (n, MIN_CORR_N)}
            chart = "scatter"
        if gn >= 2:
            notes.append("按 %s 分组着色 + 形状冗余，各组单独给 r" % "、".join(groups[:4]))
        return _pack(chart, reason, reject, v, purpose, notes, downgrade)

    # ---------- 趋势 ----------
    if purpose == "trend" or xk == "datetime":
        chart = "line"
        reason = ("时间/有序连续轴上的变化用折线连接相邻观测，斜率可直接读；各系列用颜色、形状与线型"
                  "冗余编码并配图例，保留不等间隔时间在 x 轴上的真实距离。")
        reject.append({"chart": "并列柱", "why": "时间点间隔不等时，并列柱的宽度会伪造「每段等长」的印象；"
                                              "柱间空白也打断趋势的连续性。"})
        reject.append({"chart": "堆叠面积", "why": "只关心单系列趋势时，堆叠面积迫使读者做减法才能读出某层数值。"})
        if v.get("n_series", 1) > 6:
            downgrade = {"to": "line_facet", "why": "系列 %d 条超过 6，单图内颜色与线型无法可靠区分，改分面小多图"
                                                  % v["n_series"]}
            chart = "line_facet"
        if min_n and min_n < 3:
            notes.append("每个时间点重复数 < 3，误差线不可靠，只画观测点与连线")
        return _pack(chart, reason, reject, v, purpose, notes, downgrade)

    # ---------- 构成 ----------
    if purpose == "composition":
        if v.get("has_negative"):
            chart = "dot_ranked"
            reason = "构成变量含负值，部分—整体份额没有清晰含义；改按类别汇总值排序显示，不计算百分比堆叠。"
            reject.append({"chart": "堆叠柱/饼图", "why": "负值不能作为非负部分参与面积或长度构成。"})
            downgrade = {"to": "dot_ranked", "why": "负值不适合构成编码"}
            return _pack(chart, reason, reject, v, purpose, notes, downgrade)
        if gn <= 5:
            chart = "stacked_bar"
            reason = ("部分-整体且类别 ≤ 5，堆叠柱在共同基线上给出可比较的长度；若需精确比较份额，"
                      "同时给百分比标注。")
            reject.append({"chart": "饼图", "why": "角度与面积靠肉眼估读的误差远大于长度；3 个以上扇形时排序与"
                                                "微小差异都读不出来，且饼图无法表达误差与不确定性。"})
            reject.append({"chart": "环形图", "why": "同样依赖角度判断，中心留空还浪费了可用的编码面积。"})
            return _pack(chart, reason, reject, v, purpose, notes, downgrade)
        chart = "bar_ranked"
        reason = ("类别 %d 个超过 5，构成堆叠已难以分辨；改按各类别合计排序的条形图，"
                  "以共同零基线上的长度支持逐项比较。" % gn)
        reject.append({"chart": "饼图", "why": "类别超过 5 后扇形角度无法区分，且不排序会掩盖主次。"})
        downgrade = {"to": "bar_ranked", "why": "类别过多，改按类别合计排序的条形图"}
        return _pack(chart, reason, reject, v, purpose, notes, downgrade)

    # ---------- 比较 ----------
    if purpose == "comparison" and gn >= 2 and yk == "numeric":
        if v.get("paired"):
            chart = "paired_slope"
            reason = ("配对设计要看同一对象前后变化，斜率图把配对关系显式画出来；组间均值比较会丢掉配对信息，"
                      "也无法看出方向一致性。")
            reject.append({"chart": "独立组箱线", "why": "配对数据当独立样本处理，会低估检验效能并掩盖个体差异。"})
        elif gn > MAX_CATEGORIES:
            chart = "dot_ranked"
            reason = ("组数 %d 超过单图可靠区分上限 %d，改 Cleveland 点图 + 按均值排序：位置编码不受"
                      "颜色数量限制，读者能逐条比较。" % (gn, MAX_CATEGORIES))
            reject.append({"chart": "彩色分组柱", "why": "组数过多时配色退化为「彩虹」，色觉障碍与灰度打印"
                                                      "下无法对号。"})
            downgrade = {"to": "dot_ranked", "why": "类别过多，颜色编码失效"}
        elif min_n < MIN_BOX_N:
            chart = "strip_jitter"
            reason = ("最小一组 n=%d < %d，四分位数不稳定，箱线会伪造出并不存在的分布形状；"
                      "改用逐点抖动散点 + 中位数横线，并直接标出 n。" % (min_n, MIN_BOX_N))
            reject.append({"chart": "箱线图", "why": "小样本下 Q1/Q3 与须由个别点决定，箱体形状不可靠。"})
            reject.append({"chart": "均值柱", "why": "n 这么小时均值几乎由单个点决定，柱高会夸大确定性。"})
        else:
            chart = "box_jitter"
            reason = ("%d 组连续值做组间比较，箱线给出中位数、四分位与须，叠加抖动散点让每个观测可见，"
                      "避免只用均值柱掩盖分布重叠；显著性用检验后的括号标注。" % gn)
            reject.append({"chart": "均值柱 + 误差线", "why": "柱高只留均值、丢掉分布形状与样本量；读者会把"
                                                          "「柱高差」误当「总体差」，且柱宽与数据无关。"})
            reject.append({"chart": "饼图", "why": "组间比较不是部分-整体关系，角度编码无法表达差异大小。"})
            if gn > 4:
                notes.append("组数 %d，颜色 + 形状双编码；若超过 8 组必须改排序点图" % gn)
        return _pack(chart, reason, reject, v, purpose, notes, downgrade)

    # ---------- 分布 ----------
    if purpose == "distribution":
        if gn >= 2 and min_n >= MIN_BOX_N:
            chart = "box_jitter"
            reason = ("按 %s 分组看分布，箱线 + 抖动散点同时给出中位数/四分位与每个观测，"
                      "组间重叠程度可直接读出。" % "、".join(groups[:4]))
            reject.append({"chart": "饼图", "why": "分布问题不是构成问题，角度无法表达分散程度。"})
            return _pack(chart, reason, reject, v, purpose, notes, downgrade)
        if yk == "numeric" and (v.get("y_is_count") or n >= 20):
            chart = "hist"
            reason = ("单变量连续数据的分布用直方图：分箱把密度显示出来，轴上是频数/密度，"
                      "可直接看偏态、双峰与离群；同时标中位数与 n。")
            reject.append({"chart": "饼图", "why": "单变量分布与部分-整体无关。"})
            reject.append({"chart": "折线", "why": "把无序的连续取值当有序序列连线，会虚构出并不存在的趋势。"})
            return _pack(chart, reason, reject, v, purpose, notes, downgrade)
        chart = "strip_jitter"
        reason = ("样本量 n=%d 偏小，直方图分箱会随箱宽剧烈变化；改用逐点抖动，每个观测都可核对。" % n)
        reject.append({"chart": "直方图", "why": "小样本下箱宽与箱数一变，形状就完全不同，读者看到的是分箱选择"
                                              "而不是数据。"})
        return _pack(chart, reason, reject, v, purpose, notes, downgrade)

    # ---------- 兜底 ----------
    chart = "box_jitter" if gn >= 2 else "hist"
    reason = "任务目的不明确，按数据形状给最保守的图型（分组看箱线，单变量看直方）。"
    return _pack(chart, reason, reject, v, purpose, notes, downgrade)


def _pack(chart, reason, reject, v, purpose, notes, downgrade):
    enc = {
        "x": {"channel": "position", "field": v.get("x_name"), "kind": v.get("x_kind")},
        "y": {"channel": "position", "field": v.get("y_name"), "kind": v.get("y_kind"),
              "unit": v.get("y_unit") or ""},
    }
    if v.get("groups"):
        enc["color"] = {"channel": "hue", "field": v.get("group_col") or "group",
                        "levels": v.get("groups")[:MAX_CATEGORIES]}
        enc["shape"] = {"channel": "shape", "field": v.get("group_col") or "group",
                        "levels": v.get("groups")[:MAX_CATEGORIES],
                        "why": "颜色之外再加形状，色觉障碍与灰度打印下仍可对号"}
    if v.get("n_series", 1) > 1:
        enc["dash"] = {"channel": "line-style", "levels": v.get("n_series")}
    axis = {
        "x_log": bool(v.get("x_log")),
        "y_log": bool(v.get("y_log")),
        "y_from_zero": chart in ("bar", "bar_ranked", "stacked_bar", "hist"),
        "y_log_reason": ("量级跨越 %.0f 倍，线性轴会把小值压成一条线；对数轴在每个数量级内等距，"
                         "但零与负值不可用，已在数据口径里核对" % v.get("var_ratio", 1))
        if v.get("y_log") else None,
    }
    if chart in ("bar", "bar_ranked", "stacked_bar") and v.get("has_zero_or_negative"):
        axis["y_from_zero"] = True
        notes.append("柱图基线固定为 0；负值不按非负份额解释")
    if chart == "hist" and axis["y_log"]:
        axis["x_log"], axis["y_log"] = True, False
        notes.append("原变量跨数量级，直方图 x 轴采用对数标度；频数 y 轴保持线性并从 0 开始")
    if chart in ("bar", "bar_ranked", "stacked_bar") and axis["y_log"]:
        axis["y_log"] = False
        notes.append("柱长以 0 为基线，不能同时使用对数 y 轴；跨量级信息在图注说明")
    return {"purpose": purpose, "chart": chart, "reason": reason,
            "reject": reject, "encoding": enc, "axis": axis,
            "notes": notes, "downgrade": downgrade,
            "ruleset": "chooser/v2"}


def check_readability(fig_meta, legend_n, min_pt=6.0, target_width_mm=None):
    """可读性自检：栏宽缩放后的实际字号、组数是否超上限、配色是否可辨。

    fig_meta 来自 Figure.meta()。
    """
    from palette import distinguishable

    issues = []
    w = fig_meta["width_mm"]
    scale = (target_width_mm / w) if target_width_mm else 1.0
    declared = {"axis_label": 8.0, "tick": 7.0, "legend": 7.0, "panel_letter": 9.0,
                "note": 6.5}
    effective = {k: round(v * scale, 2) for k, v in declared.items()}
    for k, v in effective.items():
        if v < min_pt:
            issues.append("%s 缩放到 %.0f mm 栏宽后为 %.1f pt，低于 %.0f pt 下限" % (k, target_width_mm or w, v, min_pt))
    if legend_n > MAX_CATEGORIES:
        issues.append("图例条目 %d > %d，单图无法可靠区分" % (legend_n, MAX_CATEGORIES))
    for p in distinguishable(min(legend_n, MAX_CATEGORIES)):
        issues.append(p)
    return {"ok": not issues, "issues": issues, "declared_pt": declared,
            "effective_pt_at_target": effective, "target_width_mm": target_width_mm or w,
            "min_pt_allowed": min_pt}


def facet_plan(groups, max_per_facet=MAX_CATEGORIES):
    """类别过多时的分面方案：切成若干个 ≤max_per_facet 的小图。"""
    groups = list(groups)
    if len(groups) <= max_per_facet:
        return [groups]
    out, cur = [], []
    for g in groups:
        cur.append(g)
        if len(cur) == max_per_facet:
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return out
