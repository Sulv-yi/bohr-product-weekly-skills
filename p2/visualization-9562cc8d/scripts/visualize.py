# -*- coding: utf-8 -*-
"""科研数据可视化 Skill 的入口：数据 -> 口径 -> 统计 -> 图型选择 -> 编码 -> 标注 -> 导出 -> 自检。

一条命令跑完：
    python3 scripts/visualize.py --input /input --work /app/work --output /app/output

产物（全部文本，可提交、可复核）：
    result.json        含 case_id 与 output_contract 的全部键
    figure_1.svg       发表级矢量图（单栏 / 双栏，字号与线宽按 pt 换算）
    figure_1.pdf       由实际 SVG 渲染的矢量预览（如本机有 LibreOffice/poppler）
    figure_1.png       由实际 SVG 渲染的 300 dpi 预览（如本机有转换器）
    figure_caption.md  可脱离正文阅读的图注
    cleaned_table.csv  画图用的表（与图一一对应）
    chart_plan.json    选型规则、编码映射、被拒绝的图型与理由
    audit.json         图-数一致性审计（从 SVG 反解回数值）
    run_log.json       输入哈希、版本、参数、耗时
    reproduce.py       本次实际使用的绘图代码快照
"""

import argparse
import csv
import datetime as dt
import hashlib
import json
import math
import os
import re
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import annotate                      # noqa: E402
import audit                         # noqa: E402
import charts                        # noqa: E402
import chooser                       # noqa: E402
import preview                       # noqa: E402
import cleaning                      # noqa: E402
import loader                        # noqa: E402
import stats_core as sc              # noqa: E402

VERSION = "visualize/1.4"
SEED = 20261214


# ---------------------------------------------------------------- 工具

def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _num_cols(clean):
    return [c for c in clean["columns"] if c["type"] == "numeric"]


def _cat_cols(clean):
    return [c for c in clean["columns"] if c["type"] in ("categorical", "category", "text")]


def _date_cols(clean):
    return [c for c in clean["columns"] if c["type"] == "date"]


def _values(clean, name):
    out = []
    for r in clean["records"]:
        v = r.get(name)
        if (isinstance(v, (int, float)) and not isinstance(v, bool)
                and math.isfinite(float(v))):
            out.append(float(v))
    return out


def _pairs(clean, xname, yname):
    xs, ys = [], []
    for r in clean["records"]:
        x, y = r.get(xname), r.get(yname)
        if (isinstance(x, (int, float)) and isinstance(y, (int, float))
                and not isinstance(x, bool) and not isinstance(y, bool)
                and math.isfinite(float(x)) and math.isfinite(float(y))):
            xs.append(float(x))
            ys.append(float(y))
    return xs, ys


def _fmt_p(p):
    if p is None:
        return "P 未计算"
    if p < 1e-4:
        return "P<0.0001"
    return "P=%.3g" % p


def _groups(clean, gcol, ycol):
    """按分组列取每组的 y 值，保留原顺序。"""
    order, data = [], {}
    for r in clean["records"]:
        g = r.get(gcol)
        y = r.get(ycol)
        if (g is None or not isinstance(y, (int, float)) or isinstance(y, bool)
                or not math.isfinite(float(y))):
            continue
        g = str(int(g)) if isinstance(g, float) and g.is_integer() else str(g)
        if g not in data:
            data[g] = []
            order.append(g)
        data[g].append(float(y))
    return [(g, data[g]) for g in order]


# ---------------------------------------------------------------- 变量画像

Y_HINTS = ("target", "response", "result", "value", "measure", "outcome",
           "strength", "yield", "score", "rate", "ratio", "abundance",
           "浓度", "强度", "温度", "含量", "产量", "得分", "时长")
X_HINTS = ("time", "date", "year", "month", "day", "时间", "日期", "年份")
GROUP_HINTS = ("group", "class", "category", "condition", "treatment", "species",
               "type", "label", "组", "类别", "处理", "品种", "类型", "分级")


def _name_mentioned(name, text):
    """Match a complete field name, never a shared token such as length."""
    def norm(value):
        value = str(value or "").lower()
        value = re.sub(r"\([^)]*\)", " ", value)
        value = re.sub(r"[_\-\s]+", " ", value)
        value = re.sub(r"[^0-9a-z\u4e00-\u9fff ]+", " ", value)
        return re.sub(r"\s+", " ", value).strip()
    n, t = norm(name), norm(text)
    if not n or not t:
        return False
    if n in t:
        return True
    unit_words = {"cm", "mm", "mpa", "kg", "g", "mg", "l", "ml", "day", "days"}
    words = n.split()
    while words and words[-1] in unit_words:
        words.pop()
    stem = " ".join(words)
    return bool(stem and stem != n and stem in t)


def profile(clean, case, task_text, hints=None):
    """依据任务、字典和列画像确定变量角色；不按数据集名称或行号猜答案。"""
    hints = hints or {}
    nums = _num_cols(clean)
    cats = _cat_cols(clean)
    dates = _date_cols(clean)
    cols = list(clean["columns"])
    text = (task_text or "").lower()
    evidence = []

    def pick(candidates, words):
        for c in candidates:
            if any(h in c["name"].lower() for h in words):
                return c
        return None

    def by_name(name):
        if not name:
            return None
        target = str(name).lower()
        for c in cols:
            if c["name"].lower() == target or target.startswith(c["name"].lower() + "_"):
                return c
        return None

    def levels(c):
        return {str(int(v)) if isinstance(v, float) and v.is_integer() else str(v)
                for v in (r.get(c["name"]) for r in clean["records"]) if v is not None}

    mentioned = [c for c in nums if _name_mentioned(c["name"], text)]
    y = by_name(hints.get("target")) if by_name(hints.get("target")) in nums else None
    if y is not None:
        evidence.append("目标列 %s：数据字典/案例显式指定" % y["name"])
    else:
        declared_purpose = chooser._purpose_from_text(task_text, None, None, 0)
        if declared_purpose == "distribution" and mentioned:
            # “Show the distribution of cement” is explicit even when another
            # column has a generic outcome name such as strength.
            y = mentioned[0]
            evidence.append("目标列 %s：单变量分布任务明确点名" % y["name"])
        else:
            # For a genuine two-variable outcome question, semantic outcome
            # names disambiguate the y role from a covariate.
            y = pick(nums, Y_HINTS)
            if y is not None:
                evidence.append("目标列 %s：列名命中结局语义" % y["name"])
            elif mentioned:
                y = mentioned[0]
                evidence.append("目标列 %s：任务文本点名" % y["name"])
            elif nums:
                y = nums[-1]
                evidence.append("未匹配到目标列，暂取最后一个数值列 %s；该选择列为不确定性" % y["name"])

    preliminary_groups = []
    explicit_group = by_name(hints.get("group_col"))
    group_candidates = ([explicit_group] if explicit_group else []) + cats + nums
    seen = set()
    for c in group_candidates:
        if c is None or c is y or c["name"] in seen:
            continue
        seen.add(c["name"])
        lv = levels(c)
        named = c["name"].lower() in text
        semantic = any(h in c["name"].lower() for h in GROUP_HINTS)
        low_numeric = (c["type"] == "numeric" and 2 <= len(lv) <= 30
                       and all(float(v).is_integer() for v in lv))
        if 2 <= len(lv) <= 30 and (c["type"] != "numeric" or (low_numeric and (named or semantic))):
            preliminary_groups.append(c)
    gcol = explicit_group if explicit_group in preliminary_groups else None
    if gcol is None:
        gcol = pick(preliminary_groups, GROUP_HINTS)
    if gcol is None and preliminary_groups:
        gcol = preliminary_groups[0]
    groups = []
    npg = {}
    if gcol is not None and y is not None:
        pairs = _groups(clean, gcol["name"], y["name"])
        groups = [g for g, _ in pairs]
        npg = {g: len(v) for g, v in pairs}
        evidence.append("分组列 %s：%d 个有效水平；类型 %s" %
                        (gcol["name"], len(groups), gcol["type"]))
    purpose = chooser._purpose_from_text(task_text, y["name"] if y else None, None, len(groups))
    if len(groups) < 2 and purpose == "comparison":
        evidence.append("分组列有效水平不足 2 个，不执行独立组比较")
        gcol, groups, npg = None, [], {}

    # x 的角色随分析目的变化：相关优先另一数值，趋势才使用日期，比较/构成使用类别。
    xkind, xcol = None, None
    others = [c for c in nums if c is not y and c is not gcol]
    if purpose == "correlation" and others:
        xcol, xkind = others[0]["name"], "numeric"
    elif purpose == "trend" and dates:
        xcol, xkind = dates[0]["name"], "datetime"
        evidence.append("趋势任务的 x 轴取日期列 %s" % xcol)
    elif gcol is not None:
        xcol, xkind = gcol["name"], "category"
    elif dates and purpose == "trend":
        xcol, xkind = dates[0]["name"], "datetime"
    # A distribution/histogram has no x predictor.  Assigning the first other
    # numeric column here would add an irrelevant regression and misleading x
    # metadata even though the drawn histogram only uses y.

    series = None
    if purpose == "composition":
        for c in cats:
            if c is gcol or c["name"] in {h for h in (hints.get("key") or [])}:
                continue
            lv = levels(c)
            if 2 <= len(lv) <= 6:
                series = c
                evidence.append("构成的第二分类维度取 %s（%d 个水平）" % (c["name"], len(lv)))
                break

    yv = _values(clean, y["name"]) if y else []
    positive = [v for v in yv if v > 0]
    ratio = max(positive) / min(positive) if positive else 1.0
    paired, pair_id_col = False, None
    pair_words = ("配对", "前后", "重复测量", "paired", "within-subject", "before", "after")
    if purpose == "comparison" and len(groups) == 2 and any(w in text for w in pair_words):
        id_candidates = [by_name(k) for k in (hints.get("key") or [])]
        id_candidates += [c for c in cats if any(w in c["name"].lower() for w in
                          ("id", "subject", "patient", "participant", "样本", "个体", "对象"))]
        for c in id_candidates:
            if c is None or c is gcol:
                continue
            complete, observed = paired_rows(clean, c["name"], gcol["name"], y["name"], groups)
            if len(complete) >= 2 and len(complete) == len(observed):
                paired, pair_id_col = True, c["name"]
                evidence.append("配对由 %s 确认：每个 ID 在两个且仅在两个水平各有一个有效观测" % c["name"])
                break
        if not paired:
            evidence.append("任务提及配对，但没有可验证的配对 ID 与两时点结构；保留独立组方案")

    return {
        "x_name": xcol, "x_kind": xkind,
        "x_unit": (by_name(xcol) or {}).get("unit") or "",
        "y_name": y["name"] if y else None,
        "y_kind": "numeric", "y_unit": (y or {}).get("unit") or "",
        "group_col": gcol["name"] if gcol else None,
        "series_col": series["name"] if series else None,
        "groups": groups, "n_per_group": npg, "n_total": len(yv), "raw_rows": clean["clean_n"],
        "n_series": max(1, len(groups)) if groups else 1,
        "purpose": purpose, "var_ratio": round(ratio, 2),
        "has_zero_or_negative": any(v <= 0 for v in yv), "has_negative": any(v < 0 for v in yv),
        "n_categories": len(groups), "paired": paired, "pair_id_col": pair_id_col,
        "composition_percent": any(w in text for w in ("占比", "百分比", "份额", "proportion", "percent")),
        "evidence": evidence,
        "columns": [{"name": c["name"], "type": c["type"], "unit": c.get("unit"),
                     "n_missing": c.get("n_missing"), "missing_rate": c.get("missing_rate")}
                    for c in clean["columns"]],
    }


def paired_rows(clean, id_col, group_col, y_col, labels=None):
    """返回 (完整配对, 有观测的 ID 索引)；绝不按行号建立配对。"""
    observed = {}
    for r in clean["records"]:
        pid, g, v = r.get(id_col), r.get(group_col), r.get(y_col)
        if pid is None or g is None or not isinstance(v, (int, float)):
            continue
        g = str(int(g)) if isinstance(g, float) and g.is_integer() else str(g)
        observed.setdefault(str(pid), {}).setdefault(g, []).append(float(v))
    order = list(labels or [])
    if len(order) != 2:
        order = sorted({g for by_group in observed.values() for g in by_group})
    complete = []
    if len(order) == 2:
        for pid, by_group in observed.items():
            if (set(by_group) == set(order) and all(len(by_group[g]) == 1 for g in order)):
                complete.append({"id": pid, "a": by_group[order[0]][0],
                                 "b": by_group[order[1]][0], "labels": order})
    return complete, observed


# ---------------------------------------------------------------- 统计

def run_stats(clean, prof, plan=None):
    """按图型准备描述统计、设计匹配的检验、效应量与相关/回归。"""
    out = {"descriptive": [], "tests": [], "notes": []}
    purpose = (plan or {}).get("purpose") or prof.get("purpose")
    y = prof["y_name"]
    if not y:
        return out
    for c in _num_cols(clean):
        vals = _values(clean, c["name"])
        if not vals:
            continue
        d = sc.describe(vals, unit=c.get("unit"))
        d["column"] = c["name"]
        out["descriptive"].append(d)

    # 配对设计必须先于独立组检验；配对数组只来自经过 ID 验证的行。
    if prof.get("paired") and prof.get("pair_id_col"):
        rows = paired_rows(clean, prof["pair_id_col"], prof["group_col"], y,
                           prof["groups"])[0]
        a = [r["a"] for r in rows]
        b = [r["b"] for r in rows]
        differences = [v2 - v1 for v1, v2 in zip(a, b)]
        nd = sc.normality_test(differences) if len(differences) >= 8 else None
        if len(rows) >= 2 and (nd is None or nd.get("p", 0) > 0.05):
            r = sc.ttest_paired(a, b)
            method = "配对 t 检验"
            effect = {"name": "Cohen's dz", "value": r.get("effect_dz")}
            if nd is None:
                out["notes"].append("有效配对 < 8，差值正态性无法可靠检验；配对 t 结果属小样本推断")
        else:
            r = sc.wilcoxon_signed_rank(a, b)
            method = "Wilcoxon 符号秩检验"
            effect = {"name": "配对差值中位数", "value": sc.quantile(differences, 0.5)}
        out["tests"].append({"comparison": "%s → %s" % tuple(prof["groups"]),
                             "method": method, "p": r.get("p"), "statistic": r.get("statistic"),
                             "effect_size": effect, "effect_name": effect["name"],
                             "n": {"pairs": len(rows)}, "paired_id": prof["pair_id_col"],
                             "difference_normality": nd, "detail": r})
        out["paired_descriptive"] = {"n_pairs": len(rows), "first_mean": sc.mean(a),
                                     "second_mean": sc.mean(b), "difference": "第二时点减第一时点"}
        return out

    # 独立分组比较只在比较任务中自动检验；趋势与构成不额外制造组间 P 值。
    if purpose == "comparison" and prof.get("group_col") and len(prof["groups"]) >= 2:
        pairs = _groups(clean, prof["group_col"], y)
        gs = [v for _, v in pairs]
        labels = [g for g, _ in pairs]
        if all(len(g) >= 2 for g in gs):
            if len(gs) == 2:
                a, b = gs
                na = sc.normality_test(a) if len(a) >= 8 else None
                nb = sc.normality_test(b) if len(b) >= 8 else None
                normal = bool((na is None or na.get("p", 0) > 0.05) and
                              (nb is None or nb.get("p", 0) > 0.05))
                if normal:
                    r = sc.ttest_ind(a, b, equal_var=False)
                    eff = sc.cohen_d(a, b)
                    method = "Welch t 检验"
                    es_name = "Cohen's d"
                else:
                    r = sc.mannwhitneyu(a, b)
                    eff = sc.rank_biserial(a, b)
                    method = "Mann-Whitney U 检验"
                    es_name = "秩二列相关 r"
                out["tests"].append({
                    "comparison": "%s vs %s" % (labels[0], labels[1]),
                    "method": method, "p": r.get("p"), "effect_size": eff,
                    "effect_name": es_name, "n": {"a": len(a), "b": len(b)},
                    "normal_check": {"a": na, "b": nb},
                })
            else:
                normals = []
                for g in gs:
                    if len(g) >= 8:
                        normals.append(sc.normality_test(g).get("p", 0) > 0.05)
                lev = sc.levene_test(gs) if all(len(g) >= 2 for g in gs) else None
                if normals and all(normals) and (lev is None or lev.get("p", 0) > 0.05):
                    r = sc.anova_oneway(gs)
                    method, es_name = "单因素方差分析（ANOVA）", "eta^2"
                    eff = {"name": "eta^2", "value": r.get("eta_squared"),
                           "omega_squared": r.get("omega_squared"),
                           "ci95": r.get("eta2_ci")}
                    post = sc.tukey_hsd(gs, labels)
                else:
                    r = sc.kruskal(gs)
                    method, es_name = "Kruskal-Wallis 检验", "epsilon^2"
                    eff = {"name": "epsilon^2", "value": r.get("epsilon_squared"),
                           "ci95": r.get("epsilon2_ci")}
                    post = sc.dunn_test(gs, labels)
                out["tests"].append({
                    "comparison": " / ".join(labels), "method": method, "p": r.get("p"),
                    "statistic": r.get("statistic") or r.get("H") or r.get("F"),
                    "effect_size": eff, "effect_name": es_name,
                    "levene": lev, "posthoc": post,
                    "n": {g: len(v) for g, v in pairs},
                })
        else:
            out["notes"].append("有组样本量 < 2，只报告描述统计，不做检验")
        # 误差线用 SD（并写明）
        out["error_type"] = "SD"
        return out

    # 两连续变量
    if prof["x_kind"] == "numeric" and prof["x_name"]:
        xs, ys = _pairs(clean, prof["x_name"], y)
        if len(xs) >= 5:
            pr = sc.pearson_r(xs, ys)
            sr = sc.spearman_rho(xs, ys)
            normals = []
            for arr in (xs, ys):
                if len(arr) >= 8:
                    normals.append(sc.normality_test(arr).get("p", 0) > 0.05)
            use = pr if (normals and all(normals)) else sr
            out["correlation"] = {"pearson": pr, "spearman": sr,
                                  "used": "pearson" if use is pr else "spearman",
                                  "n": len(xs)}
            reg = sc.ols_regression([[x] for x in xs], ys, [prof["x_name"]])
            if not reg.get("ok"):
                simple = sc.simple_slope_ci(xs, ys)
                if simple:
                    reg = {"method": "OLS 简单线性回归（标准库计算）", "ok": True, "n": len(xs),
                           "intercept": simple["intercept"],
                           "coefficients": [{"term": prof["x_name"], "estimate": simple["slope"],
                                             "se": simple["se_slope"], "ci95": simple["ci_slope"]}],
                           "note": "numpy 不可用或多元求解失败时的一元 OLS 回退；不据此声称已完成残差诊断"}
            out["regression"] = reg
            out["error_type"] = "CI"
    return out


# ---------------------------------------------------------------- 画图

def panel_rect(fig_w, fig_h, left=20.0, right=6.0, top=13.0, bottom=16.0):
    return (charts.mm(left), charts.mm(top),
            charts.mm(fig_w - left - right), charts.mm(fig_h - top - bottom))


def _category_axis(p, labels):
    """在画任何类别图元之前固定类别标度，避免图元与轴使用不同变换。"""
    p.set_xlim(-0.6, len(labels) - 0.4)
    p.cat_labels = list(labels)
    p.xticks = (list(range(len(labels))), [])
    max_len = max([len(str(v)) for v in labels] or [0])
    if len(labels) > 5 or max_len > 10:
        p.x_label_rotate = 45 if len(labels) > 8 else 35
        p.x_label_offset = min(18.0, 10.0 + 0.4 * max_len)
        # 底部空间不足时压缩绘图区，而不是让旋转标签与轴标目重叠或越出画布。
        needed_bottom = p.x_label_offset + 5.0
        current_bottom = (p.fig.H - (p.y0 + p.h)) / charts.SCALE
        if current_bottom < needed_bottom:
            reduction = needed_bottom - current_bottom
            if p.h - charts.mm(reduction) >= charts.mm(12):
                p.h -= charts.mm(reduction)


def _date_ordinal(value):
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(dt.date.fromisoformat(str(value)[:10]).toordinal())
    except (TypeError, ValueError):
        return None


def _trend_data(clean, prof):
    """按系列与时间聚合重复观测；返回均值、SD 与每个均值的 n。"""
    x, y, group = prof["x_name"], prof["y_name"], prof.get("group_col")
    raw = {}
    for r in clean["records"]:
        xv, yv = r.get(x), r.get(y)
        xv = _date_ordinal(xv) if prof["x_kind"] == "datetime" else xv
        if xv is None or not isinstance(yv, (int, float)):
            continue
        label = r.get(group) if group else y
        if label is None:
            continue
        label = str(int(label)) if isinstance(label, float) and label.is_integer() else str(label)
        raw.setdefault(label, {}).setdefault(float(xv), []).append(float(yv))
    series = []
    for label, by_x in raw.items():
        rows = []
        for xv, values in sorted(by_x.items()):
            s = sc.describe(values)
            rows.append({"x": xv, "y": s["mean"], "sd": s["sd"], "n": len(values),
                         "lo": s["mean"] - s["sd"] if len(values) > 1 else None,
                         "hi": s["mean"] + s["sd"] if len(values) > 1 else None,
                         "date": dt.date.fromordinal(int(xv)).isoformat()
                         if prof["x_kind"] == "datetime" else None})
        if rows:
            series.append((label, rows))
    return series


def _trend_ticks(p, series, datetime_axis):
    all_x = sorted({row["x"] for _, rows in series for row in rows})
    if not all_x:
        return
    if datetime_axis:
        k = min(3, len(all_x))
        indices = sorted({int(round(i * (len(all_x) - 1) / max(1, k - 1))) for i in range(k)})
        ticks = [all_x[i] for i in indices]
        p.xticks = (ticks, [])
        p.x_tick_labels = {round(v, 6): dt.date.fromordinal(int(v)).isoformat() for v in ticks}
    else:
        p.xticks = charts.nice_ticks(min(all_x), max(all_x), 5, p.logx)


def draw(clean, prof, plan, stats, width_mm=88.0, height_mm=66.0):
    """按 plan 画图；source_points/source_bars 是磁盘 SVG 审计的独立期望值。"""
    chart = plan["chart"]
    axis = plan.get("axis") or {}
    if chart == "line_facet":
        nfacets = max(1, prof.get("n_series", 1))
        height_mm = max(height_mm, 43.0 + 28.0 * (nfacets - 1))
    fig = charts.Figure(width_mm=width_mm, height_mm=height_mm,
                        title="科研数据可视化结果",
                        desc="由 visualize Skill 生成的矢量图，坐标与源数据一一对应。")
    y, yunit, x = prof["y_name"], prof["y_unit"] or "", prof["x_name"]
    pts, yvals, source_bars = [], [], []
    common = {"logx": bool(axis.get("x_log")), "logy": bool(axis.get("y_log")),
              "source_bars": source_bars, "n_valid": prof["n_total"]}

    if chart in ("box_jitter", "strip_jitter"):
        # A single-group fallback has no grouping column; still give the axis
        # a real label instead of passing None into the SVG writer.
        x_label = x or "all observations"
        p = fig.panel(panel_rect(width_mm, height_mm), xlabel=x_label, ylabel=y,
                      yunit=yunit, logy=common["logy"], letter="A")
        pairs = (_groups(clean, prof["group_col"], y) if prof.get("group_col")
                 else [(y, _values(clean, y))])
        labels = [g for g, _ in pairs]
        allv = [v for _, vs in pairs for v in vs]
        if not allv:
            raise ValueError("所选结局列没有有效数值，无法绘制分组图")
        _category_axis(p, labels)
        p.auto_ylim(allv, pad=0.12)
        sig_pairs = _sig_pairs(stats, labels)
        data_range = (max(allv) - min(allv)) or max(abs(max(allv)), 1.0)
        base = max(allv) + 0.06 * data_range
        step = 0.075 * data_range
        if sig_pairs:
            p.set_ylim(p.yscale.dmin, base + len(sig_pairs[:4]) * step + 0.05 * data_range)
        sds = {}
        for i, (g, vs) in enumerate(pairs):
            s = sc.describe(vs)
            sds[g] = s.get("sd")
            if chart == "box_jitter":
                q1, q3 = sc.quantile(vs, 0.25), sc.quantile(vs, 0.75)
                iqr = q3 - q1
                wlo = min([v for v in vs if v >= q1 - 1.5 * iqr] or [min(vs)])
                whi = max([v for v in vs if v <= q3 + 1.5 * iqr] or [max(vs)])
                p.box(i, q1, s["median"], q3, wlo, whi, gi=i, width_data=0.55, outliers=())
            else:
                p.line([i - 0.25, i + 0.25], [s["median"], s["median"]], gi=7,
                       color="#555555", shape="circle", dashed="", marker=False, width=1.4)
            for k, v in enumerate(vs):
                dx = ((k % 9) - 4) / 4.0 * 0.16 + (0.02 if k % 2 else -0.02)
                p.jitter_point(i, v, dx, gi=i, size=1.0)
                pts.append([i, v])
                yvals.append(v)
        for k, (i1, i2, txt) in enumerate(sig_pairs[:4]):
            p.sig_bracket(i1, i2, base + k * step, txt)
        return fig, pts, yvals, dict(common, labels=labels, sds=sds, legend=False,
                                      n_valid=len(allv), n_per_group={g: len(v) for g, v in pairs},
                                      require_error=(chart == "box_jitter"),
                                      require_test=bool(stats.get("tests")))

    if chart == "hist":
        p = fig.panel(panel_rect(width_mm, height_mm), xlabel=y, xunit=yunit,
                      ylabel="频数", logx=common["logx"], letter="A")
        vals = _values(clean, y)
        if not vals:
            raise ValueError("直方图变量没有有效数值")
        edges, counts = hist_bins(vals, bins_via="sturges", log=common["logx"])
        p.auto_xlim(vals)
        p.set_ylim(0, max(counts) * 1.18)
        p.hist_bars(edges, counts, gi=0)
        source_bars.extend({"x": (math.sqrt(edges[i] * edges[i + 1]) if common["logx"]
                                   else (edges[i] + edges[i + 1]) / 2.0),
                            "height": float(c), "base": 0.0} for i, c in enumerate(counts))
        med = sc.quantile(vals, 0.5)
        p.vline(med, label="中位数 %.4g" % med, color="#D55E00", dash="5 3")
        return fig, [], list(map(float, counts)), dict(common, median=med, bins=len(counts),
                                                       n_valid=len(vals), logy=False,
                                                       extra=["分箱采用 Sturges 规则，共 %d 箱；竖线为中位数 %.4g"
                                                              % (len(counts), med)])

    if chart in ("scatter", "scatter_fit"):
        p = fig.panel(panel_rect(width_mm, height_mm), xlabel=x, ylabel=y,
                      xunit=prof.get("x_unit") or "", yunit=yunit,
                      logx=common["logx"], logy=common["logy"], letter="A")
        xs, ys = _pairs(clean, x, y)
        if not xs:
            raise ValueError("两个连续变量之间没有有效配对观测")
        reg = stats.get("regression") or {}
        b0 = reg.get("intercept")
        if b0 is None and reg.get("coefficients"):
            b0 = next((c.get("estimate") for c in reg["coefficients"]
                       if c.get("term") == "intercept"), 0.0)
        b1 = None
        for c in reg.get("coefficients") or []:
            if c.get("term") == x:
                b1 = c.get("estimate")
        if b1 is None and reg.get("coefficients"):
            non_intercept = [c for c in reg["coefficients"] if c.get("term") != "intercept"]
            if non_intercept:
                b1 = non_intercept[0].get("estimate")
        fit_values = []
        if chart == "scatter_fit" and b0 is not None and b1 is not None:
            fit_values = [b0 + b1 * min(xs), b0 + b1 * max(xs)]
        p.auto_xlim(xs)
        p.auto_ylim(ys + fit_values)
        grouped = bool(prof.get("group_col"))
        for row_index, (a, b) in enumerate(zip(xs, ys)):
            gi = 0
            if grouped:
                # _pairs 与下面的有效行过滤使用同一数值条件，保证颜色不会错行。
                valid_rows = [r for r in clean["records"]
                              if isinstance(r.get(x), (int, float)) and isinstance(r.get(y), (int, float))]
                g = valid_rows[row_index].get(prof["group_col"])
                g = str(int(g)) if isinstance(g, float) and g.is_integer() else str(g)
                gi = prof["groups"].index(g) if g in prof["groups"] else 0
            p.point(a, b, gi=gi, size=1.0)
            pts.append([a, b])
            yvals.append(b)
        if fit_values:
            p.line([min(xs), max(xs)], fit_values, gi=0, width=1.6, marker=False, dashed="")
        if grouped:
            fig.legend([{"label": g, "gi": i} for i, g in enumerate(prof["groups"])],
                       ncol=1 if len(prof["groups"]) <= 4 else 2)
        return fig, pts, yvals, dict(common, n=len(xs), n_valid=len(xs),
                                      labels=prof["groups"] if grouped else [],
                                      legend=grouped, require_test=bool(stats.get("correlation")))

    if chart in ("line", "line_facet"):
        series = _trend_data(clean, prof)
        if not series or x is None:
            raise ValueError("趋势图需要可解析的日期/数值 x 与至少一个有效 y 观测")
        all_means = [row["y"] for _, rows in series for row in rows]
        all_raw = _values(clean, y)
        error_values = [v for _, rows in series for row in rows for v in (row["lo"], row["hi"])
                        if v is not None]
        all_x = [row["x"] for _, rows in series for row in rows]
        facets = ([(label, [(label, rows)]) for label, rows in series]
                  if chart == "line_facet" else [(None, series)])
        n_err = 0
        for fi, (facet_name, facet_series) in enumerate(facets):
            if chart == "line_facet":
                rect = (charts.mm(20), charts.mm(10 + fi * 28),
                        charts.mm(width_mm - 26), charts.mm(16))
                p = fig.panel(rect, xlabel=x if fi == len(facets) - 1 else "",
                              ylabel=y, yunit=yunit, logx=common["logx"], logy=common["logy"],
                              letter=chr(65 + fi) if fi < 26 else str(fi + 1), title=facet_name)
            else:
                p = fig.panel(panel_rect(width_mm, height_mm), xlabel=x, ylabel=y, yunit=yunit,
                              logx=common["logx"], logy=common["logy"], letter="A")
            p.auto_xlim(all_x, pad=0.03)
            p.auto_ylim(all_raw + all_means + error_values, pad=0.10)
            _trend_ticks(p, series, prof["x_kind"] == "datetime")
            for si, (label, rows) in enumerate(facet_series):
                gi = series.index((label, rows)) if chart == "line" else fi
                p.line([r["x"] for r in rows], [r["y"] for r in rows], gi=gi, marker=True)
                for r in rows:
                    pts.append([r["x"], r["y"]])
                    yvals.append(r["y"])
                    if r["n"] > 1 and r["lo"] is not None and (not p.logy or r["lo"] > 0):
                        p.error_bar(r["x"], r["y"], r["lo"], r["hi"], gi=gi)
                        n_err += 1
        if chart == "line" and len(series) > 1:
            fig.legend([{"label": label, "kind": "line", "gi": i}
                        for i, (label, _) in enumerate(series)], ncol=1 if len(series) <= 4 else 2)
        repeated = any(row["n"] > 1 for _, rows in series for row in rows)
        return fig, pts, yvals, dict(common, labels=[s for s, _ in series] if chart == "line" and len(series) > 1 else [],
                                      legend=(chart == "line" and len(series) > 1), panels=len(facets),
                                      n_valid=sum(row["n"] for _, rows in series for row in rows),
                                      n_per_group={label: sum(r["n"] for r in rows) for label, rows in series},
                                      n_err=n_err, error_type="SD" if n_err else None,
                                      extra=["同一系列同一时点的重复观测以均值连线，误差线为 ±1 SD；"
                                             "日期按真实 ordinal 天数定位"] if repeated else
                                            ["日期按真实 ordinal 天数定位，不等间隔不改为等距类别"])

    if chart in ("bar", "bar_ranked", "dot_ranked"):
        p = fig.panel(panel_rect(width_mm, height_mm), xlabel=x, ylabel=y, yunit=yunit,
                      logy=common["logy"], letter="A")
        pairs = (_groups(clean, prof["group_col"], y) if prof.get("group_col")
                 else [(y, _values(clean, y))])
        composition_summary = prof.get("purpose") == "composition"
        summaries = [(g, ({"mean": sum(vs), "sd": float("nan")} if composition_summary
                          else sc.describe(vs)), len(vs)) for g, vs in pairs if vs]
        if not summaries:
            raise ValueError("排序图没有可汇总的有效组")
        if chart in ("bar_ranked", "dot_ranked"):
            summaries.sort(key=lambda z: z[1]["mean"], reverse=True)
        labels = [g for g, _, _ in summaries]
        _category_axis(p, labels)
        error_kind = (plan.get("error") or stats.get("error_type") or "SD").upper()
        if error_kind == "CI95":
            error_kind = "CI95_T"

        def error_bounds(s, n):
            if n <= 1:
                return None
            if error_kind in ("SEM", "SE") and s.get("se") is not None:
                return s["mean"] - s["se"], s["mean"] + s["se"]
            if error_kind in ("CI95_T", "TCI95") and s.get("ci95_mean"):
                return tuple(s["ci95_mean"])
            if s.get("sd") is not None and s["sd"] == s["sd"]:
                return s["mean"] - s["sd"], s["mean"] + s["sd"]
            return None

        bounds = [error_bounds(s, n) for _, s, n in summaries]
        y_candidates = [0.0] if chart != "dot_ranked" else []
        for (_, s, n), bound in zip(summaries, bounds):
            y_candidates.append(s["mean"])
            if bound:
                y_candidates.extend(bound)
        if common["logy"]:
            y_candidates = [v for v in y_candidates if v > 0]
        p.auto_ylim(y_candidates, pad=0.12, include_zero=(chart != "dot_ranked"))
        sig_pairs = _sig_pairs(stats, labels) if chart == "bar" else []
        data_range = (max(y_candidates) - min(y_candidates)) or max(abs(max(y_candidates)), 1.0)
        sig_base = max(y_candidates) + 0.06 * data_range
        sig_step = 0.075 * data_range
        if sig_pairs:
            p.set_ylim(p.yscale.dmin,
                       sig_base + len(sig_pairs[:4]) * sig_step + 0.05 * data_range)
        n_err = 0
        for i, ((g, s, n), bound) in enumerate(zip(summaries, bounds)):
            gi = 0 if chart != "bar" else i
            if chart in ("bar", "bar_ranked"):
                p.bar(i, s["mean"], base=0.0, gi=gi, width_data=0.65)
                source_bars.append({"x": i, "height": s["mean"], "base": 0.0})
            else:
                p.point(i, s["mean"], gi=0, size=1.35, shape="circle")
                pts.append([i, s["mean"]])
            if bound and (not p.logy or bound[0] > 0):
                p.error_bar(i, s["mean"], bound[0], bound[1], gi=gi)
                n_err += 1
                yvals.extend([s["mean"], bound[0], bound[1]])
            else:
                yvals.append(s["mean"])
        for k, (i1, i2, txt) in enumerate(sig_pairs[:4]):
            p.sig_bracket(i1, i2, sig_base + k * sig_step, txt)
        return fig, pts, yvals, dict(common, labels=labels, legend=False, n_err=n_err,
                                      require_test=bool(stats.get("tests")),
                                      error_type=error_kind if n_err else None,
                                      n_valid=sum(n for _, _, n in summaries),
                                      n_per_group={g: n for g, _, n in summaries},
                                      require_error=bool(n_err),
                                      extra=[("类别按构成合计降序排列；每类数值为原始观测之和" if composition_summary
                                              else "类别按均值降序排列；位置编码替代多类别彩虹配色")]
                                      if chart != "bar" else
                                      ["柱高为均值，柱基线为 0；误差线类型为 %s" % error_kind])

    if chart == "stacked_bar":
        groups = prof["groups"]
        if not groups:
            raise ValueError("构成图需要至少一个有效类别")
        series_col = prof.get("series_col")
        xlabels = groups if series_col else ["合计"]
        segment_labels = []
        cells = {}
        n_valid = 0
        for r in clean["records"]:
            value = r.get(y)
            category = r.get(prof["group_col"])
            if value is None or category is None:
                continue
            category = str(int(category)) if isinstance(category, float) and category.is_integer() else str(category)
            if category not in groups:
                continue
            if series_col:
                segment = r.get(series_col)
                if segment is None:
                    continue
                xlabel, segment = category, str(segment)
            else:
                xlabel, segment = "合计", category
            if segment not in segment_labels:
                segment_labels.append(segment)
            cells[(xlabel, segment)] = cells.get((xlabel, segment), 0.0) + float(value)
            n_valid += 1
        percent = bool(prof.get("composition_percent"))
        p = fig.panel(panel_rect(width_mm, height_mm), xlabel=prof["group_col"] if series_col else "总体",
                      ylabel="构成比例" if percent else y, yunit="%" if percent else yunit, letter="A")
        _category_axis(p, xlabels)
        totals = {xg: sum(cells.get((xg, s), 0.0) for s in segment_labels) for xg in xlabels}
        if any(totals[xg] <= 0 for xg in xlabels):
            raise ValueError("构成合计含零或负值，不能定义非负堆叠/百分比")
        # 柱顶与柱基必须使用最终 y 标度；先由合计确定范围，再创建任何柱图元。
        p.set_ylim(0, 100.0 if percent else max(totals.values()) * 1.15)
        composition_rows = []
        tops = []
        for i, xg in enumerate(xlabels):
            base = 0.0
            for j, segment in enumerate(segment_labels):
                raw_sum = cells.get((xg, segment), 0.0)
                shown = 100.0 * raw_sum / totals[xg] if percent else raw_sum
                height = base + shown
                p.bar(i, height, base=base, gi=j, width_data=0.68, hatch=(j >= 4))
                source_bars.append({"x": i, "height": height, "base": base})
                composition_rows.append({"category": xg, "segment": segment, "raw_sum": raw_sum,
                                         "percent_within_category": 100.0 * raw_sum / totals[xg],
                                         "display_base": base, "display_height": height})
                base = height
            tops.append(base)
        fig.legend([{"label": s, "kind": "bar", "gi": j} for j, s in enumerate(segment_labels)],
                   ncol=1 if len(segment_labels) <= 4 else 2)
        return fig, [], tops, dict(common, labels=xlabels, legend=False, expect_legend=len(segment_labels),
                                    panels=1, n_valid=n_valid, composition=composition_rows,
                                    logx=False, logy=False, require_error=False,
                                    extra=["堆叠段为 %s 之和；%s" %
                                           (y, "每类合计归一化为 100%，百分比以该 x 类别为分母"
                                            if percent else "百分比按同一 x 类别合计为分母，明细见 result.json")])

    if chart == "paired_slope":
        rows = paired_rows(clean, prof["pair_id_col"], prof["group_col"], y, prof["groups"])[0]
        if len(rows) < 2:
            raise ValueError("可验证的完整配对少于 2，不能绘制配对斜率图")
        labels = prof["groups"]
        p = fig.panel(panel_rect(width_mm, height_mm), xlabel=prof["group_col"], ylabel=y,
                      yunit=yunit, logy=common["logy"], letter="A")
        _category_axis(p, labels)
        all_values = [v for r in rows for v in (r["a"], r["b"])]
        p.auto_ylim(all_values, pad=0.12)
        for r in rows:
            p.line([0, 1], [r["a"], r["b"]], gi=7, color="#666666", shape="circle",
                   dashed="", marker=True, width=1.0)
            pts.extend([[0, r["a"]], [1, r["b"]]])
            yvals.extend([r["a"], r["b"]])
        return fig, pts, yvals, dict(common, labels=labels, legend=False, n_valid=len(rows),
                                      n_unit="有效配对", require_test=bool(stats.get("tests")),
                                      pair_ids=[r["id"] for r in rows],
                                      extra=["每条灰线连接同一 %s 的两个时点；未按行号配对" % prof["pair_id_col"]])

    raise ValueError("尚未实现的图型分支：%s" % chart)


def sig_pairs_of(stats, labels, alpha=0.05, max_pairs=4):
    """从检验结果里取出校正后仍显著的两两比较，转成 (i1, i2, 标记文本)。"""
    tests = (stats.get("tests") or [])
    if not tests:
        return []
    t = tests[0]
    ph = (t.get("posthoc") or {}).get("pairs") or []
    out = []
    if not ph and len(labels) == 2 and t.get("p") is not None and t.get("p") < alpha:
        return [(0, 1, annotate.sig_stars(t.get("p"), alpha))]
    for pr in ph:
        a = pr.get("group_a") or pr.get("a") or (str(pr.get("pair", "")).split(" vs ")[0] if pr.get("pair") else None)
        b = pr.get("group_b") or pr.get("b") or (str(pr.get("pair", "")).split(" vs ")[1] if " vs " in str(pr.get("pair", "")) else None)
        p = pr.get("p_holm", pr.get("p_adj", pr.get("p")))
        if a not in labels or b not in labels or p is None:
            continue
        if p >= alpha:
            continue
        stars = annotate.sig_stars(p, alpha)
        out.append((labels.index(a), labels.index(b), stars))
    out.sort(key=lambda t2: (abs(t2[1] - t2[0]), t2[0]))
    return out[:max_pairs]


def _sig_pairs(stats, labels):
    return sig_pairs_of(stats, labels)


def hist_bins(vals, bins_via="sturges", log=False):
    n = len(vals)
    if n == 0:
        return [0, 1], [0]
    k = max(3, int(math.ceil(1 + 3.322 * math.log10(n)))) if bins_via == "sturges" else 10
    lo, hi = min(vals), max(vals)
    if hi == lo:
        hi = lo * 10 if log and lo > 0 else lo + 1
    if log and lo > 0:
        llo, lhi = math.log10(lo), math.log10(hi)
        edges = [10 ** (llo + i * (lhi - llo) / k) for i in range(k + 1)]
    else:
        w = (hi - lo) / k
        edges = [lo + i * w for i in range(k + 1)]
    counts = [0] * k
    for v in vals:
        if log and lo > 0:
            idx = int((math.log10(v) - math.log10(lo)) / (math.log10(hi) - math.log10(lo)) * k)
        else:
            idx = int((v - lo) / (hi - lo) * k)
        counts[min(k - 1, max(0, idx))] += 1
    return edges, counts


# ---------------------------------------------------------------- 输出契约映射

def statistical_subblocks(stats, caption_text=""):
    """Expose actual inferential results for common statistical contract keys."""
    stats = stats or {}
    tests = list(stats.get("tests") or [])
    descriptive = list(stats.get("descriptive") or [])
    effects = []
    effect_intervals = []
    pair_intervals = []
    for test in tests:
        if test.get("effect_size") is not None:
            effects.append({"comparison": test.get("comparison"),
                            "name": test.get("effect_name"),
                            "value": test.get("effect_size")})
            if isinstance(test.get("effect_size"), dict) and test["effect_size"].get("ci95"):
                effect_intervals.append({"comparison": test.get("comparison"),
                                         "name": test.get("effect_name"),
                                         "ci95": test["effect_size"].get("ci95")})
        posthoc = test.get("posthoc") or {}
        for pair in posthoc.get("pairs") or []:
            if pair.get("ci") is not None:
                pair_intervals.append({"comparison": test.get("comparison"),
                                       "group_a": pair.get("group_a"), "group_b": pair.get("group_b"),
                                       "mean_difference": pair.get("mean_diff"), "ci95": pair.get("ci")})
    mean_intervals = [{"column": d.get("column"), "n": d.get("n"), "mean": d.get("mean"),
                       "se": d.get("se"), "ci95_mean": d.get("ci95_mean")}
                      for d in descriptive if d.get("ci95_mean") is not None]
    return {
        "group_differences": {"tests": tests, "descriptive": descriptive,
                              "notes": stats.get("notes") or []},
        "effect_sizes": effects,
        "confidence_intervals": {"mean_ci95": mean_intervals, "pairwise_mean_difference_ci95": pair_intervals,
                                 "effect_size_ci95": effect_intervals},
        "interpretation": caption_text or "统计结果与限制见 statistics 和 uncertainty。",
    }


KEYMAP = [
    ("group_differences", ("group_difference", "group_test", "组间差异", "组间检验", "差异分析")),
    ("effect_sizes", ("effect_size", "effect-size", "效应量", "效果量")),
    ("confidence_intervals", ("confidence_interval", "confidence-interval", "置信区间", "可信区间")),
    ("interpretation", ("interpretation", "conclusion", "结果解释", "结论")),
    ("caption", ("caption", "图注", "说明文字", "figure legend")),
    ("plotting_code", ("code", "script", "代码", "reproduce")),
    ("statistics", ("statistic", "检验", "test", "significan", "p 值", "p-value", "误差", "error")),
    ("cleaned_data", ("clean", "清洗", "预处理", "processed", "tidy")),
    ("quality_check", ("audit", "check", "校验", "一致性", "自检", "quality")),
    ("anomalies", ("anomal", "missing", "缺失", "异常", "outlier", "warning")),
    ("uncertainty", ("uncertain", "不确定", "限制", "limitation")),
    ("reproducibility", ("reproduc", "复现", "run_log", "日志", "hash", "版本")),
    ("chart_choice", ("choice", "select", "type", "选型", "推荐", "为什么", "rationale", "design")),
    ("figure", ("figure", "chart", "plot", "图件", "图", "visual", "image", "svg")),
]


def map_contract(contract, blocks):
    """把 output_contract 的每个键映射到内部块；映射不上的给 summary 兜底。"""
    mapped, unmapped = {}, []
    for key, desc in (contract or {}).items():
        d = (desc or "").lower()
        target = None
        # 契约键比自然语言说明更稳定，先按完整键语义映射，避免“绘图代码”被“图”抢匹配。
        for block, words in KEYMAP:
            if any(w.lower() in key.lower() for w in words) and block in blocks:
                target = block
                break
        if target is None:
            for block, words in KEYMAP:
                if any(w.lower() in d for w in words) and block in blocks:
                    target = block
                    break
        if target is None:
            unmapped.append(key)
            mapped[key] = {"value": blocks.get("summary"),
                           "mapped_from": "summary（未匹配到专用块，已用总体结果概述兜底）"}
        else:
            mapped[key] = {"value": blocks[target], "mapped_from": target}
    return mapped, unmapped


# ---------------------------------------------------------------- 主流程

def failure_result(case, reason, **extra):
    """失败时也保留 case_id 与原始 output_contract 的全部键。"""
    contract = case.get("output_contract") or {}
    res = {"case_id": case.get("case_id") or "unknown", "status": "failed", "reason": reason,
           "output_contract": contract, "output_contract_fields": {k: "failure" for k in contract},
           "uncertainty": {"limitations": [reason]}, "anomalies": {"unexplained": [reason]}}
    res.update(extra)
    for key in contract:
        if key not in res:
            res[key] = {"status": "failed", "reason": reason}
    return res


def run(args):
    t0 = time.time()
    os.makedirs(args.work, exist_ok=True)
    os.makedirs(args.output, exist_ok=True)

    disc = loader.discover(args.input)
    case = disc.get("case") or {}
    task_text = ""
    if disc.get("task_md"):
        try:
            task_text = loader.read_text_bytes(disc["task_md"])[0]
        except Exception:
            task_text = ""
    task_text = task_text + " " + str(case.get("task") or "")
    hints = loader.gather_hints(case, disc.get("meta_docs") or {})
    if getattr(args, "target", None):
        hints["target"] = args.target
    if getattr(args, "group", None):
        hints["group_col"] = args.group

    if not disc.get("tables"):
        res = failure_result(case, "输入目录里没有可解析的表格（CSV/TSV/SQLite/JSON 表格数组）",
                             files_seen=[os.path.basename(p) for p in (disc.get("files") or [])][:40])
        _dump(os.path.join(args.output, "result.json"), res)
        print("FAILED: no table found")
        return 1

    # 选表：优先与任务文本列名重合度最高的 CSV，其次 SQLite
    tables = disc["tables"]
    best, best_score = tables[0], -1
    for t in tables:
        score = 0
        names = " ".join(t.get("header") or [])
        for w in re_words(task_text):
            if w and w in names:
                score += 1
        if (t.get("kind") == "csv"):
            score += 1
        if score > best_score:
            best, best_score = t, score
    clean = cleaning.clean_table(best, hints, dedup=False)
    if clean.get("invalid") or clean.get("clean_n", 0) == 0:
        res = failure_result(case, "主表无法解析出有效行", table=best.get("name"))
        _dump(os.path.join(args.output, "result.json"), res)
        print("FAILED: empty table")
        return 1

    prof = profile(clean, case, task_text, hints)
    if getattr(args, "x", None):
        xcol = next((c for c in clean["columns"]
                     if c["name"].lower() == args.x.lower()
                     or args.x.lower().startswith(c["name"].lower() + "_")), None)
        if xcol is None:
            raise ValueError("显式指定的 x 列不存在：%s" % args.x)
        prof["x_name"] = xcol["name"]
        prof["x_kind"] = "datetime" if xcol["type"] == "datetime" else xcol["type"]
        prof["x_unit"] = xcol.get("unit") or ""
        prof["evidence"].append("x 列 %s：调用参数显式指定" % xcol["name"])
    if not prof["y_name"]:
        res = failure_result(case, "没有可用的数值列", columns=prof["columns"])
        _dump(os.path.join(args.output, "result.json"), res)
        print("FAILED: no numeric column")
        return 1

    plan = chooser.choose({
        "task_text": task_text, "x_name": prof["x_name"], "x_kind": prof["x_kind"],
        "y_name": prof["y_name"], "y_kind": "numeric", "y_unit": prof["y_unit"],
        "groups": prof["groups"], "n_total": prof["n_total"],
        "n_per_group": prof["n_per_group"], "n_series": prof["n_series"],
        "paired": prof["paired"], "purpose": prof["purpose"], "var_ratio": prof["var_ratio"],
        "has_zero_or_negative": prof["has_zero_or_negative"], "has_negative": prof["has_negative"],
        "n_categories": prof["n_categories"],
        "y_is_count": False, "group_col": prof["group_col"],
        "y_log": prof["var_ratio"] >= chooser.LOG_RATIO and not prof["has_zero_or_negative"],
    })

    if getattr(args, "chart", "auto") != "auto":
        allowed_charts = {"box_jitter", "strip_jitter", "hist", "scatter", "scatter_fit",
                          "line", "line_facet", "bar", "bar_ranked", "dot_ranked",
                          "stacked_bar", "paired_slope"}
        if args.chart not in allowed_charts:
            raise ValueError("不支持的显式图型：%s" % args.chart)
        plan["chart"] = args.chart
        plan["reason"] = "调用者根据任务要求显式指定图型；自动选型证据仍保留用于复核"
        plan["explicit_override"] = True
    if getattr(args, "error", "auto") != "auto":
        plan["error"] = args.error

    stats = run_stats(clean, prof, plan)
    if plan["chart"] == "bar" and getattr(args, "error", "auto") != "auto":
        stats["error_type"] = {"sd": "SD", "sem": "SEM", "ci95": "CI95_T"}[args.error]
    fig, pts, yvals, draw_info = draw(clean, prof, plan, stats,
                                     width_mm=args.width_mm, height_mm=args.height_mm)
    if draw_info.get("composition"):
        stats["composition"] = {"percent_denominator": "同一 x 类别内合计",
                                "segments": draw_info["composition"]}
    if draw_info.get("pair_ids"):
        stats["paired_observations"] = {"id_column": prof["pair_id_col"],
                                        "n_pairs": len(draw_info["pair_ids"])}

    svg_path = os.path.join(args.output, "figure_1.svg")
    svg = fig.save(svg_path)
    # Core artifacts are written before any optional external converter runs.
    preview_report = {"ok": False, "method": None, "png": None, "pdf": None,
                      "dpi": 300, "warnings": ["预览转换尚未执行"]}

    # 图注
    err_type = stats.get("error_type")
    test_desc, p_text, sig_labels = None, None, []
    if stats.get("tests"):
        t0_ = stats["tests"][0]
        test_desc = t0_["method"] + "（%s）" % t0_["comparison"]
        p_text = _fmt_p(t0_.get("p"))
        sig_labels.append(annotate.sig_stars(t0_.get("p")))
    elif stats.get("correlation"):
        c = stats["correlation"]
        used = c["used"]
        r = ((c[used] or {}).get("r") if used == "pearson" else (c[used] or {}).get("rho")) \
            if isinstance(c.get(used), dict) else None
        test_desc = ("Pearson 相关" if used == "pearson" else "Spearman 秩相关")
        p_text = _fmt_p((c[used] or {}).get("p"))
        if r is not None:
            p_text += "，%s=%.3f" % ("r" if used == "pearson" else "ρ", r)
        sig_labels.append(annotate.sig_stars((c[used] or {}).get("p")))

    caption_groups = draw_info.get("n_per_group") or {}
    n_caption = draw_info.get("n_valid", prof["n_total"])
    extra_caption = list(draw_info.get("extra") or [])
    if draw_info.get("n_unit"):
        extra_caption.insert(0, "样本量单位：%s；图中线段数等于完整配对数" % draw_info["n_unit"])
    if plan["chart"] == "strip_jitter" and not draw_info.get("n_err"):
        extra_caption.append("逐点图未叠加误差线；横线为中位数，描述统计与置信区间列于 result.json")
    log_axes = [axis_name for axis_name, enabled in (("x", draw_info.get("logx")),
                ("y", draw_info.get("logy"))) if enabled]
    if log_axes:
        extra_caption.append("%s 轴采用 log10 对数标度；仅正值参与该标度，零与负值不取对数" %
                             "、".join(log_axes))
    if draw_info.get("composition"): 
        extra_caption.append("构成明细包含原始和、类内百分比、堆叠基底与柱顶，可逐段复算")
    bullets = annotate.build_bullets(
        n_total=n_caption,
        n_per_group=caption_groups if 1 < len(caption_groups) <= 8 else None,
        err_type=("IQR" if plan["chart"] == "box_jitter" else draw_info.get("error_type")),
        err_n=(min(caption_groups.values()) if caption_groups else None),
        test=test_desc, p_text=p_text, sig_labels=[s for s in sig_labels if s and s != "ns"],
        units={prof["y_name"]: prof["y_unit"]} if prof["y_unit"] else None,
        extra=extra_caption,
        data_source=best.get("name"),
    )
    cap = annotate.caption(
        "1",
        "%s 的%s%s。" % (prof["y_name"], chart_cn(plan["chart"]),
                        ("（按 %s 分组）" % prof["group_col"]) if prof["group_col"] else ""),
        bullets,
        footnote="注：观测点、聚合均值/合计、误差线与柱段均可由 cleaned_table.csv 和随附代码复算；磁盘 SVG 反解结果见 audit.json。",
    )

    # 审计
    source_bars = draw_info.get("source_bars") or []
    category_charts = {"box_jitter", "strip_jitter", "bar", "bar_ranked", "dot_ranked",
                       "stacked_bar", "paired_slope"}
    legend_expected = draw_info.get("expect_legend")
    if legend_expected is None and draw_info.get("legend") and draw_info.get("labels"):
        legend_expected = len(draw_info["labels"])
    ares = audit.check(
        svg_path,
        source_points=pts if pts else None,
        source_bars=source_bars if source_bars else None,
        expect_markers=(len(pts) if pts else None),
        expect_bars=(len(source_bars) if source_bars else None),
        expect_errs=draw_info.get("n_err"),
        expect_legend=legend_expected,
        expect_xcats=(len(draw_info.get("labels")) if plan["chart"] in category_charts
                      and draw_info.get("labels") else None),
        y_values=yvals,
        target_width_mm=args.target_width_mm,
        logx=bool(draw_info.get("logx")), logy=bool(draw_info.get("logy")),
    )
    legend_for_readability = legend_expected or 1
    read = chooser.check_readability(fig.meta(), legend_for_readability,
                                     target_width_mm=args.target_width_mm)
    cap_miss = annotate.audit_caption(cap, require_error=bool(draw_info.get("require_error") or
                                                               draw_info.get("n_err")),
                                      require_test=bool(draw_info.get("require_test")),
                                      require_unit=bool(prof["y_unit"]))

    # 清洗表落盘
    csv_path = os.path.join(args.output, "cleaned_table.csv")
    write_csv(csv_path, clean)

    # 可独立运行的代码快照：主程序与其全部本地模块放在同一输出目录。
    code_path = os.path.join(args.output, "reproduce.py")
    shutil.copyfile(os.path.abspath(__file__), code_path)
    for module in ("charts.py", "chooser.py", "annotate.py", "audit.py", "cleaning.py",
                   "loader.py", "stats_core.py", "palette.py", "preview.py"):
        shutil.copyfile(os.path.join(HERE, module), os.path.join(args.output, module))

    run_log = {
        "skill": VERSION,
        "started": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "elapsed_s": round(time.time() - t0, 3),
        "input_dir": args.input,
        "case_id": case.get("case_id"),
        "table_used": {"name": best.get("name"), "kind": best.get("kind"),
                       "raw_rows": clean["raw_n"], "clean_rows": clean["clean_n"]},
        "inputs_sha256": {os.path.basename(p): sha256(p) for p in (disc.get("files") or [])
                          if os.path.isfile(p) and _small(p)},
        "params": {"width_mm": args.width_mm, "height_mm": args.height_mm,
                   "target_width_mm": args.target_width_mm, "seed": SEED},
        "deterministic": True,
        "preview": preview_report,
        "notes": "同一输入与参数重跑得到同一 SVG（除 run_log 时间戳外无随机项）；"
                 "PNG/PDF 预览由实际 SVG 经本机转换器渲染，转换器不同可能略有像素差异",
    }

    blocks = {
        "figure": {
            "files": [{"path": "figure_1.svg", "format": "SVG 1.1（矢量，可无损缩放）",
                       "width_mm": fig.w_mm, "height_mm": fig.h_mm,
                       "equivalent_dpi_at_print": 300,
                       "font_family": "Arial/Helvetica + 中文回退 Noto Sans CJK SC",
                       "fonts_embedded": False,
                       "fonts_note": "SVG 保存 UTF-8 文本并声明 CJK 回退字体，但不嵌入字体；渲染/排版端必须安装"
                                     "相应中文与特殊符号字体，否则仍可能出现缺字或替换字体，须目检确认"}]
                       + ([{"path": "figure_1.pdf", "format": "PDF（由实际 SVG 渲染的矢量预览）",
                            "method": preview_report.get("method")}]
                          if preview_report.get("pdf") else [])
                       + ([{"path": "figure_1.png", "format": "PNG（由实际 SVG 渲染的 300 dpi 预览）",
                            "dpi": preview_report.get("dpi"), "method": preview_report.get("method")}]
                          if preview_report.get("png") else []),
            "chart": plan["chart"],
            "panels": len(fig.panels),
            "svg_bytes": len(svg.encode("utf-8")),
            "preview": preview_report,
        },
        "caption": cap,
        "chart_choice": {"chosen": plan["chart"], "purpose": plan["purpose"],
                         "reason": plan["reason"], "rejected": plan["reject"],
                         "encoding": plan["encoding"], "axis": plan["axis"],
                         "notes": plan["notes"], "downgrade": plan["downgrade"],
                         "ruleset": plan["ruleset"],
                         "variables": {"x": prof["x_name"], "y": prof["y_name"],
                                       "group": prof["group_col"], "series": prof.get("series_col"),
                                       "paired_id": prof.get("pair_id_col"),
                                       "n": draw_info.get("n_valid", prof["n_total"])},
                         "evidence": prof["evidence"]},
        "statistics": stats,
        "cleaned_data": {"rows": clean["clean_n"], "raw_rows": clean["raw_n"],
                         "columns": prof["columns"],
                         "duplicates": clean.get("duplicates", {}),
                         "unit_conversions": clean.get("unit_conversions", []),
                         "outliers": clean.get("outliers", {}),
                         "csv": "cleaned_table.csv"},
        "quality_check": {"figure_audit": ares, "readability": read,
                          "caption_missing": cap_miss,
                          "consistency_check": {"ok": ares["ok"] and read["ok"] and not cap_miss,
                                                "detail": audit.summary(ares)}},
        "plotting_code": {"main": "reproduce.py",
                          "modules": ["charts.py", "chooser.py", "annotate.py", "audit.py",
                                      "cleaning.py", "loader.py", "stats_core.py", "palette.py",
                                      "preview.py"],
                          "entry": "python3 scripts/visualize.py --input /input --output /app/output"},
        "anomalies": {
            "missing_cells": sum((c.get("n_missing") or 0) for c in prof["columns"]),
            "missing_by_column": {c["name"]: c["n_missing"] for c in prof["columns"]
                                  if c.get("n_missing")},
            "outliers_flagged": {k: v.get("n_flagged") for k, v in
                                 (clean.get("outliers") or {}).items() if v.get("n_flagged")},
            "duplicates_detected": (clean.get("duplicates", {}).get("exact", 0) +
                                    clean.get("duplicates", {}).get("near", 0)),
            "duplicates_dropped": clean.get("duplicates", {}).get("total_dropped", 0),
            "duplicates_policy": clean.get("duplicates", {}).get("policy"),
            "unit_conversions": len(clean.get("unit_conversions") or []),
            "unexplained": [],
            "policy": "缺失与异常只留痕、不插补；图上不画出被判定为缺失的点，"
                      "因此点数等于有效观测数而非原始行数",
        },
        "uncertainty": {
            "n": draw_info.get("n_valid", prof["n_total"]),
            "limitations": [
                "图只呈现本表可支持的关系；不做因果推断",
                "误差线含义固定写在图注，未标注即为未计算",
                "样本量小于 %d 的分组不做箱线图，改逐点抖动" % chooser.MIN_BOX_N,
            ],
            "assumptions": stats.get("notes") or [],
        },
        "reproducibility": {"run_log": run_log, "code_sha256": sha256(code_path),
                            "svg_sha256": hashlib.sha256(svg.encode("utf-8")).hexdigest()},
    }

    blocks["summary"] = {
        "chart": plan["chart"], "n": draw_info.get("n_valid", prof["n_total"]),
        "figure": "figure_1.svg", "caption": cap.split("\n")[0][:120],
    }
    blocks.update(statistical_subblocks(stats, cap))

    contract = case.get("output_contract") or {}
    mapped, unmapped = map_contract(contract, blocks)

    result = {
        "case_id": case.get("case_id") or "unknown",
        "status": "success" if (ares["ok"] and read["ok"] and not cap_miss) else "partial",
        "task": (case.get("task") or "")[:400],
        "output_contract": contract,
        "output_contract_fields": {k: v["mapped_from"] for k, v in mapped.items()},
        "unmapped_contract_keys": unmapped,
        "chart_choice": blocks["chart_choice"],
        "figure": blocks["figure"],
        "caption": cap,
        "statistics": stats,
        "cleaned_data": blocks["cleaned_data"],
        "quality_checks": blocks["quality_check"],
        "anomalies": blocks["anomalies"],
        "uncertainty": blocks["uncertainty"],
        "reproducibility": blocks["reproducibility"],
        "provenance": {
            "table": best.get("name"), "kind": best.get("kind"),
            "source_files": [os.path.basename(p) for p in (disc.get("files") or [])][:30],
            "skill_version": VERSION,
        },
        "sources": [{"path": best.get("path"), "name": best.get("name"),
                     "kind": best.get("kind"), "access": "read-only"}],
        "changes": [{"stage": "cleaning", "policy": clean.get("duplicates", {}).get("policy"),
                     "unit_conversions": clean.get("unit_conversions", []),
                     "missing_cells": sum((c.get("n_missing") or 0) for c in prof["columns"])}],
        "summary": blocks["summary"],
    }
    if case.get("source_query"):
        result["provenance"]["source_query"] = case["source_query"]
        result["sources"].insert(0, dict(case["source_query"], kind="sqlite_query"))
        result["changes"].append({"stage": "sqlite_query", "sql": case["source_query"].get("sql"),
                                  "row_count": case["source_query"].get("row_count")})
    # 契约字段平铺到顶层，保证「output_contract 的每个键都在 result.json 里」
    for k, v in mapped.items():
        if k not in result:
            result[k] = v["value"]

    _dump(os.path.join(args.output, "result.json"), result)
    with open(os.path.join(args.output, "figure_caption.md"), "w", encoding="utf-8", newline="\n") as f:
        f.write(cap + "\n")
    _dump(os.path.join(args.output, "chart_plan.json"), plan)
    _dump(os.path.join(args.output, "audit.json"), ares)
    _dump(os.path.join(args.output, "run_log.json"), run_log)

    # Optional converters run only after all scientific deliverables exist.
    # A converter crash/timeout therefore cannot erase result.json or the SVG.
    preview_report = preview.render_previews(svg_path, args.output, dpi=300)
    figure_files = result["figure"]["files"]
    if preview_report.get("pdf"):
        figure_files.append({"path": "figure_1.pdf", "format": "PDF（由实际 SVG 渲染的矢量预览）",
                             "method": preview_report.get("method")})
    if preview_report.get("png"):
        figure_files.append({"path": "figure_1.png", "format": "PNG（由实际 SVG 渲染的 300 dpi 预览）",
                             "dpi": preview_report.get("dpi"), "method": preview_report.get("method")})
    result["figure"]["preview"] = preview_report
    result["reproducibility"]["run_log"]["preview"] = preview_report
    run_log["preview"] = preview_report
    _dump(os.path.join(args.output, "result.json"), result)
    _dump(os.path.join(args.output, "run_log.json"), run_log)

    print("chart=%s n=%d status=%s audit=%s"
          % (plan["chart"], draw_info.get("n_valid", prof["n_total"]), result["status"], audit.summary(ares)))
    print("output ->", args.output)
    return 0 if result["status"] == "success" else 2


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", default="/input")
    ap.add_argument("--work", default="/app/work")
    ap.add_argument("--output", default="/app/output")
    ap.add_argument("--width-mm", type=float, default=88.0, help="画布宽，单栏 88 / 双栏 183")
    ap.add_argument("--height-mm", type=float, default=66.0)
    ap.add_argument("--target-width-mm", type=float, default=88.0, help="最终排版栏宽，用于字号自检")
    ap.add_argument("--target", help="显式指定数值结局/分布列；多图调度器逐列调用")
    ap.add_argument("--group", help="显式指定分组列")
    ap.add_argument("--x", help="显式指定 x 列，主要用于两变量相关")
    ap.add_argument("--chart", default="auto",
                    choices=["auto", "box_jitter", "strip_jitter", "hist", "scatter",
                             "scatter_fit", "line", "line_facet", "bar", "bar_ranked",
                             "dot_ranked", "stacked_bar", "paired_slope"])
    ap.add_argument("--error", default="auto", choices=["auto", "sd", "sem", "ci95"],
                    help="bar 图误差线；CI95 为双侧 Student-t 均值区间")
    args = ap.parse_args()
    try:
        if args.width_mm <= 0 or args.height_mm <= 0 or args.target_width_mm <= 0:
            raise ValueError("画布与目标栏宽必须为正数")
        return run(args)
    except Exception as exc:
        import traceback
        os.makedirs(args.work, exist_ok=True)
        os.makedirs(args.output, exist_ok=True)
        case = {}
        try:
            case_path = os.path.join(args.input, "case.json")
            if os.path.isfile(case_path):
                case = json.loads(loader.read_text_bytes(case_path)[0])
        except Exception:
            case = {}
        reason = "运行失败：%s: %s" % (type(exc).__name__, str(exc))
        res = failure_result(case, reason, status="partial")
        res["status"] = "partial"
        res["uncertainty"]["manual_check_required"] = True
        _dump(os.path.join(args.output, "result.json"), res)
        _dump(os.path.join(args.work, "run_error.json"),
              {"error": reason, "traceback": traceback.format_exc(), "skill": VERSION})
        print("PARTIAL:", reason)
        return 1


def _small(p, limit=8 * 1024 * 1024):
    try:
        return os.path.getsize(p) <= limit
    except OSError:
        return False


def re_words(text):
    import re
    return set(re.findall(r"[A-Za-z_]{3,}", text or ""))


def chart_cn(chart):
    return {
        "box_jitter": "分组箱线图（含抖动散点）",
        "strip_jitter": "逐点抖动散点图",
        "hist": "直方图",
        "scatter_fit": "散点图与线性拟合",
        "scatter": "散点图",
        "line": "折线图",
        "line_facet": "分面折线图",
        "bar": "柱状图（含误差线）",
        "bar_ranked": "排序条形图",
        "stacked_bar": "堆叠条形图",
        "paired_slope": "配对斜率图",
        "dot_ranked": "排序点图",
    }.get(chart, chart)


def write_csv(path, clean):
    cols = [c["name"] for c in clean["columns"]]
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols + ["_row", "_missing", "_flags"])
        for rec in clean["records"]:
            row = [rec.get(c, "") for c in cols]
            w.writerow(row + [rec.get("_row", ""),
                              json.dumps(rec.get("_missing") or {}, ensure_ascii=False),
                              json.dumps(rec.get("_flags") or {}, ensure_ascii=False)[:200]])


def _dump(path, obj):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1, default=str)


if __name__ == "__main__":
    sys.exit(main())
