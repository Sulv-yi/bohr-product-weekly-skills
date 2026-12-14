#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统计分析与结果解读 —— 主入口。

用法:
  python3 analyze.py --input /input --work /app/work --output /app/output

流程: 发现输入 -> 清洗(缺失/异常/重复/单位/类型) -> 描述统计 -> 假设检验
      -> 按分布与设计自动选择检验 -> 效应量 + 置信区间 -> 多重比较校正
      -> 相关性/回归 -> 结果解释 -> 图表 -> 一致性自检 -> 写产物。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import platform
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import loader          # noqa: E402
import cleaning        # noqa: E402
import stats_core as S  # noqa: E402

VERSION = "1.0.0"
ALPHA = 0.05
GROUP_NAME_HINTS = ("species", "class", "group", "treatment", "category", "type",
                    "cultivar", "variety", "label", "group_id", "cohort", "arm", "种", "组", "类别", "类型")
TARGET_NAME_HINTS = ("strength", "target", "label", "response", "outcome", "y", "price",
                     "score", "强度", "目标", "结果", "因变量", "pressure", "yield")

NUM_RE = re.compile(r"^-?\d+(\.\d+)?([eE][+-]?\d+)?$")


def jsonable(o):
    if isinstance(o, dict):
        return {str(k): jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [jsonable(v) for v in o]
    if isinstance(o, float):
        if math.isnan(o) or math.isinf(o):
            return None
        return float("%.8g" % o)
    if isinstance(o, int):
        return o
    try:
        import numpy as _np  # type: ignore
        if isinstance(o, _np.generic):
            v = o.item()
            if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
                return None
            return v
    except Exception:
        pass
    return o


def fnum(x, d=4):
    if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
        return "NA"
    try:
        return ("{:.%df}" % d).format(float(x))
    except Exception:
        return str(x)


def fmt_p(p):
    if p is None:
        return "NA"
    if p < 1e-4:
        return "%.3g" % p
    return "%.4f" % p


def r3(x):
    if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
        return None
    return round(float(x), 6)


def decimate(d):
    """把统计结果里的浮点数收成 6 位小数，避免 JSON 过大。"""
    if isinstance(d, dict):
        return {k: decimate(v) for k, v in d.items()}
    if isinstance(d, list):
        return [decimate(v) for v in d]
    if isinstance(d, float):
        return r3(d)
    return d


# --------------------------------------------------------------------------
# 列角色识别
# --------------------------------------------------------------------------
def column_roles(cleaned, hints, task_text):
    cols = cleaned["columns"]
    recs = cleaned["records"]
    n = len(recs)
    header = cleaned["header"]
    roles = {"numeric": [], "categorical": [], "date": [], "identifier": [], "text": []}

    def is_id(cname):
        low = cname.lower().strip()
        if re.match(r"^(row|unnamed|index|idx|no\.?|nr|id|编号|序号|sample_?id|record_?id|col_\d+)$", low):
            return True
        if ("id" in low or "编号" in cname) and low not in ("valid",):
            return True
        return False

    for c in cols:
        cname, ctype = c["name"], c["type"]
        vals = [r.get(cname) for r in recs if r.get(cname) is not None]
        uniq = len(set(map(str, vals)))
        if ctype == "numeric":
            if is_id(cname) and uniq >= 0.95 * max(1, len(vals)):
                roles["identifier"].append(cname)
                continue
            if 2 <= uniq <= 8 and all(float(v).is_integer() for v in vals if isinstance(v, (int, float))):
                # 可能是编码的分类变量（如 class=1/2/3）：数值小或列名像分组才归为分类
                vmax = max(float(v) for v in vals if isinstance(v, (int, float)))
                low = cname.lower()
                if vmax <= 12 or any(h in low for h in GROUP_NAME_HINTS):
                    roles["categorical"].append(cname)
            roles["numeric"].append(cname)
        elif ctype == "date":
            roles["date"].append(cname)
        elif ctype == "categorical":
            if uniq <= max(30, 0.5 * len(vals)) and uniq >= 2:
                roles["categorical"].append(cname)
            elif uniq == 1:
                roles["text"].append(cname)
            else:
                roles["text"].append(cname)
    # 从字典 hints 强制指定类型
    for f, fh in (hints.get("fields") or {}).items():
        if isinstance(fh, dict) and fh.get("role") == "group" or (isinstance(fh, dict) and fh.get("type") == "categorical"):
            if f in roles["numeric"]:
                roles["numeric"].remove(f)
            if f in header and f not in roles["categorical"]:
                roles["categorical"].append(f)
    return roles


def pick_group_col(roles, cleaned, hints, task_text):
    recs = cleaned["records"]
    cands = []
    for c in roles["categorical"]:
        vals = [r.get(c) for r in recs if r.get(c) is not None]
        uniq = len(set(map(str, vals)))
        if 2 <= uniq <= 12:
            score = 0
            low = c.lower()
            if any(h in low for h in GROUP_NAME_HINTS):
                score += 5
            if c in task_text:
                score += 4
            if 2 <= uniq <= 4:
                score += 2
            if low in ("class", "species", "group", "label", "target"):
                score += 3
            cands.append((score, -uniq, c))
    if hints.get("group_col") and hints["group_col"] in cleaned["header"]:
        return hints["group_col"]
    if not cands:
        return None
    cands.sort(reverse=True)
    return cands[0][2]


def pick_target(roles, hints, task_text):
    numeric = roles["numeric"]
    if hints.get("target") and hints["target"] in numeric:
        return hints["target"]
    for c in numeric:
        low = c.lower()
        for h in TARGET_NAME_HINTS:
            if low == h or (len(h) >= 3 and h in low):
                return c
            if len(h) == 2 and re.search(r"(^|[_\s\-])%s($|[_\s\-])" % re.escape(h), low):
                return c
    if numeric and any(k in task_text for k in ("回归", "regression", "预测", "predict")):
        return numeric[-1]
    return None


def col_vals(cleaned, cname):
    return [r.get(cname) for r in cleaned["records"]]


def numeric_pairs(cleaned, cname, other):
    out = []
    for r in cleaned["records"]:
        a, b = r.get(cname), r.get(other)
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            out.append((a, b))
    return out


# --------------------------------------------------------------------------
# 假设检验与推断
# --------------------------------------------------------------------------
def _normality_ok(nt, xs):
    p = nt.get("p")
    if p is not None:
        return p >= 0.05
    n = len(xs)
    sk = S.skewness(xs) if n >= 3 else 0.0
    return n >= 30 and (sk == sk and abs(sk) < 1.0)


def compare_groups(cleaned, outcome, group_col, unit=None):
    """对 outcome 按 group_col 做完整比较，返回 inference 条目（含假设检验、方法、效应量、CI）。"""
    rows = [(r.get(group_col), r.get(outcome)) for r in cleaned["records"]]
    rows = [(g, v) for g, v in rows if g is not None and isinstance(v, (int, float))]
    levels = sorted(set(str(g) for g, _ in rows), key=lambda x: (0, float(x)) if NUM_RE.match(x) else (1, x))
    groups = []
    for lv in levels:
        groups.append([float(v) for g, v in rows if str(g) == lv])
    keep = [i for i, g in enumerate(groups) if len(g) >= 1]
    levels = [levels[i] for i in keep]
    groups = [groups[i] for i in keep]
    k = len(groups)
    entry = {"outcome": outcome, "unit": unit, "group_col": group_col, "levels": levels,
             "n_per_group": {lv: len(g) for lv, g in zip(levels, groups)},
             "assumptions": {}, "caveats": []}
    if k < 2:
        entry.update({"method": "none", "p": None, "note": "可用组数不足 2"})
        return entry
    # 假设检验
    norm = {}
    for lv, g in zip(levels, groups):
        norm[lv] = S.normality_test(g)
    lev = S.levene_test(groups)
    entry["assumptions"] = {"normality": norm, "levene": lev}
    normal_ok = all(_normality_ok(norm[lv], g) for lv, g in zip(levels, groups))
    var_ok = lev.get("p") is None or lev.get("p") >= ALPHA
    desc = {lv: S.describe(g, unit=unit) for lv, g in zip(levels, groups)}
    entry["desc"] = desc

    if k == 2:
        a, b = groups[0], groups[1]
        t_w = S.ttest_ind(a, b, equal_var=False)
        t_s = S.ttest_ind(a, b, equal_var=True)
        mw = S.mannwhitneyu(a, b)
        d = S.cohen_d(a, b)
        rb = S.rank_biserial(a, b)
        # 中位数差 bootstrap CI
        mdiff = S.quantile(a, 0.5) - S.quantile(b, 0.5)
        mdiff_ci = S.bootstrap_ci(lambda x, y: S.quantile(list(x), 0.5) - S.quantile(list(y), 0.5),
                                  [a, b], seed=S.SEED)
        if normal_ok and var_ok:
            method, primary, eff, eff_name = "Student t-test（正态性/方差齐性满足）", t_s, d, "cohen_d"
            alt = {"welch": {"t": t_w["statistic"], "df": t_w["df"], "p": t_w["p"]},
                   "mannwhitney": {"U": mw["statistic"], "p": mw["p"]}}
        elif normal_ok:
            method, primary, eff, eff_name = "Welch t-test（正态，方差不齐）", t_w, d, "cohen_d"
            alt = {"student": {"t": t_s["statistic"], "df": t_s["df"], "p": t_s["p"]},
                   "mannwhitney": {"U": mw["statistic"], "p": mw["p"]}}
        else:
            primary, method, eff, eff_name = mw, "Mann-Whitney U（非正态/样本不足，不假定正态）", rb, "rank_biserial_r"
            alt = {"welch": {"t": t_w["statistic"], "df": t_w["df"], "p": t_w["p"]},
                   "student": {"t": t_s["statistic"], "df": t_s["df"], "p": t_s["p"]}}
        entry.update({
            "method": method, "statistic": primary.get("statistic"),
            "df": primary.get("df"), "p": primary.get("p"),
            "mean_diff": t_w["mean_diff"], "mean_diff_ci95": t_w["ci"],
            "median_diff": mdiff, "median_diff_ci95": mdiff_ci,
            "effect_size": {"name": eff_name, "value": eff.get(eff_name),
                            "ci95": eff.get("ci"),
                            "magnitude": S.magnitude_label(eff.get(eff_name),
                                                           "d" if eff_name == "cohen_d" else "r"),
                            "all": {"cohen_d": d.get("cohen_d"), "cohen_d_ci95": d.get("ci"),
                                    "hedges_g": d.get("hedges_g"),
                                    "rank_biserial_r": rb.get("rank_biserial_r"),
                                    "rank_biserial_ci95": rb.get("ci")}},
            "alternative_tests": alt,
            "raw": {"welch": t_w, "student": t_s, "mannwhitney": mw,
                    "cohen_d": d, "rank_biserial": rb},
        })
    else:
        aov = S.anova_oneway(groups)
        kw = S.kruskal(groups)
        if normal_ok and var_ok and aov.get("p") is not None:
            method = "One-way ANOVA（正态性/方差齐性满足）+ Tukey HSD"
            post = S.tukey_hsd(groups, levels)
            entry.update({"method": method, "statistic": aov["statistic"], "df1": aov["df1"],
                          "df2": aov["df2"], "p": aov["p"],
                          "effect_size": {"name": "eta_squared", "value": aov["eta_squared"],
                                          "ci95": aov.get("eta2_ci"),
                                          "magnitude": S.magnitude_label(aov["eta_squared"], "eta2"),
                                          "all": {"eta_squared": aov["eta_squared"],
                                                  "omega_squared": aov["omega_squared"],
                                                  "cohen_f": aov["cohen_f"]}},
                          "posthoc": post, "alternative_tests": {"kruskal": {"H": kw["statistic"], "p": kw["p"]}},
                          "raw": {"anova": aov, "kruskal": kw}})
        else:
            method = "Kruskal-Wallis（非正态/方差不齐）+ Dunn(Holm)"
            ep = kw.get("epsilon_squared")
            entry.update({"method": method, "statistic": kw["statistic"], "df": kw["df"],
                          "p": kw["p"],
                          "effect_size": {"name": "epsilon_squared", "value": ep,
                                          "ci95": kw.get("epsilon2_ci"),
                                          "magnitude": S.magnitude_label(ep, "eta2"),
                                          "all": {"epsilon_squared": ep}},
                          "posthoc": S.dunn_test(groups, levels),
                          "alternative_tests": {"anova": {"F": aov["statistic"], "p": aov["p"]}},
                          "raw": {"anova": aov, "kruskal": kw}})
    # 异常值敏感性：剔除 flagged 行后的主检验 p（只做说明，不替换主结果）
    flagged = 0
    for r in cleaned["records"]:
        fl = (r.get("_flags") or {}).get("outliers") or {}
        if outcome in fl:
            flagged += 1
    entry["outlier_flagged_rows"] = flagged
    if flagged:
        sub = []
        for lv in levels:
            arr = [float(r.get(outcome)) for r in cleaned["records"]
                   if r.get(group_col) is not None and str(r.get(group_col)) == lv
                   and isinstance(r.get(outcome), (int, float))
                   and outcome not in ((r.get("_flags") or {}).get("outliers") or {})]
            sub.append(arr)
        if k == 2 and all(len(x) >= 2 for x in sub):
            sw = S.ttest_ind(sub[0], sub[1], equal_var=False)
            entry["sensitivity_excluding_outliers"] = {"n": [len(x) for x in sub],
                                                       "welch_t": sw["statistic"], "welch_p": sw["p"]}
        elif k >= 3 and all(len(x) >= 1 for x in sub):
            sk = S.anova_oneway(sub)
            skw = S.kruskal(sub)
            entry["sensitivity_excluding_outliers"] = {"n": [len(x) for x in sub],
                                                       "anova_f": sk["statistic"], "anova_p": sk["p"],
                                                       "kruskal_H": skw["statistic"], "kruskal_p": skw["p"]}
    # 解释
    entry["conclusion"] = build_conclusion(entry)
    entry["interpretation"] = build_interpretation(entry)
    entry["caveats"] = [
        "观察性/测量数据只能说明差异或关联，不能单独证明因果。",
        "统计显著不等于实际重要：需要同时看效应量大小与其置信区间。",
        "若数据来自非随机抽样或存在未测量的混杂因素，结论的外推需谨慎。",
    ]
    return entry


def build_conclusion(e):
    p = e.get("p")
    if p is None:
        return "检验无法定义：" + str(e.get("note", "样本量或方差不足"))
    sig = p < ALPHA
    lv = e.get("levels", [])
    if len(lv) == 2:
        eff = e.get("effect_size", {})
        d = eff.get("value")
        en = eff.get("name")
        if sig:
            return ("在 α=0.05 下拒绝 H0：%s 在 %s 两组间差异有统计学意义（%s，p=%s；%s=%s，95%%CI %s）。"
                    % (e["outcome"], " vs ".join(lv), e["method"], fmt_p(p), en, fnum(d),
                       fmt_ci(eff.get("ci95"))))
        return ("在 α=0.05 下不足以拒绝 H0：未发现 %s 在 %s 两组间有统计学显著差异（%s，p=%s；%s=%s，95%%CI %s）。"
                "不显著不等于证明“没有差异”，需结合置信区间与效应量判断。"
                % (e["outcome"], " vs ".join(lv), e["method"], fmt_p(p), en, fnum(d),
                   fmt_ci(eff.get("ci95"))))
    eff = e.get("effect_size", {})
    if sig:
        return ("在 α=0.05 下拒绝 H0：%s 在 %d 组间差异有统计学意义（%s，统计量=%s，p=%s；%s=%s）。"
                % (e["outcome"], len(lv), e["method"], fnum(e.get("statistic"), 3), fmt_p(p),
                   eff.get("name"), fnum(eff.get("value"))))
    return ("在 α=0.05 下不足以拒绝 H0：未发现 %s 在 %d 组间有统计学显著差异（%s，p=%s；%s=%s）。"
            "不显著不等于证明无差异。" % (e["outcome"], len(lv), e["method"], fmt_p(p),
                                    eff.get("name"), fnum(eff.get("value"))))


def fmt_ci(ci):
    if not ci or len(ci) < 2 or ci[0] is None or ci[1] is None:
        return "NA"
    return "[%s, %s]" % (fnum(ci[0]), fnum(ci[1]))


def build_interpretation(e):
    lv = e.get("levels", [])
    parts = []
    if len(lv) == 2:
        g1, g2 = lv
        d1, d2 = e["desc"][g1], e["desc"][g2]
        parts.append("%s：%s 组均值 %s（SD %s，n=%d，中位数 %s），%s 组均值 %s（SD %s，n=%d，中位数 %s）。"
                     % (e["outcome"], g1, fnum(d1["mean"]), fnum(d1["sd"]), d1["n"],
                        fnum(d1["median"]), g2, fnum(d2["mean"]), fnum(d2["sd"]), d2["n"],
                        fnum(d2["median"])))
        eff = e.get("effect_size", {})
        parts.append("均值差（%s−%s）= %s（95%%CI %s）；主检验 %s，p=%s；效应量 %s=%s（95%%CI %s，属%s）。"
                     % (g1, g2, fnum(e.get("mean_diff")), fmt_ci(e.get("mean_diff_ci95")),
                        e.get("method"), fmt_p(e.get("p")), eff.get("name"), fnum(eff.get("value")),
                        fmt_ci(eff.get("ci95")), eff.get("magnitude")))
        if e.get("marginal"):
            parts.append("经多重比较校正后 p=%s（%s）。" % (fmt_p(e.get("p_holm")),
                                                 "Holm" if True else ""))
    else:
        for lv_i in lv:
            dd = e["desc"][lv_i]
            parts.append("%s：n=%d，均值 %s（SD %s），中位数 %s（IQR %s–%s）。"
                         % (lv_i, dd["n"], fnum(dd["mean"]), fnum(dd["sd"]), fnum(dd["median"]),
                            fnum(dd["q1"]), fnum(dd["q3"])))
        eff = e.get("effect_size", {})
        parts.append("主检验 %s：统计量=%s，p=%s；效应量 %s=%s（95%%CI %s，属%s）。"
                     % (e["method"], fnum(e.get("statistic"), 3), fmt_p(e.get("p")),
                        eff.get("name"), fnum(eff.get("value")), fmt_ci(eff.get("ci95")),
                        eff.get("magnitude")))
        ph = e.get("posthoc") or {}
        pairs = ph.get("pairs") or []
        if pairs:
            def keyf(x):
                return x.get("p_holm", x.get("p", 1.0))
            top = sorted(pairs, key=keyf)[:3]
            txt = "；".join("%s vs %s: p_holm=%s" % (str(x.get("group_a")), str(x.get("group_b")),
                                                    fmt_p(x.get("p_holm", x.get("p"))))
                            for x in top)
            parts.append("事后两两比较（%s，前 3 对）：%s。" % (ph.get("method", ""), txt))
    if e.get("unit"):
        parts.append("单位：%s。" % e["unit"])
    return "".join(parts)


# --------------------------------------------------------------------------
# 图表（纯 SVG，不依赖 matplotlib）
# --------------------------------------------------------------------------
PALETTE = ["#2b6cb0", "#c05621", "#2f855a", "#805ad5", "#b7791f", "#c53030",
           "#319795", "#6b46c1", "#4a5568", "#d53f8c"]


def _esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def svg_histogram(vals, title, unit=None, width=520, height=320):
    vals = sorted(v for v in vals if isinstance(v, (int, float)))
    if not vals:
        return None
    lo, hi = vals[0], vals[-1]
    if hi == lo:
        hi = lo + 1.0
    nb = 12
    counts = [0] * nb
    for v in vals:
        b = min(nb - 1, int((v - lo) / (hi - lo) * nb))
        counts[b] += 1
    ml, mr, mt, mb = 56, 20, 40, 46
    pw, ph = width - ml - mr, height - mt - mb
    mx = max(counts) or 1
    bars = []
    for i, c in enumerate(counts):
        x = ml + i * pw / nb
        h = c / mx * ph
        bars.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="%s" stroke="#fff"/>'
                    % (x, mt + ph - h, pw / nb - 1.5, h, PALETTE[0]))
        if c > 0:
            bars.append('<text x="%.1f" y="%.1f" font-size="10" text-anchor="middle" fill="#333">%d</text>'
                        % (x + pw / nb / 2, mt + ph - h - 3, c))
    ticks = []
    for t in range(5):
        val = lo + (hi - lo) * t / 4
        x = ml + t * pw / 4
        ticks.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="#999"/>' % (x, mt + ph, x, mt + ph + 4))
        ticks.append('<text x="%.1f" y="%.1f" font-size="10" text-anchor="middle" fill="#333">%s</text>'
                     % (x, mt + ph + 16, fnum(val, 2)))
    yticks = []
    for t in range(5):
        val = mx * t / 4
        y = mt + ph - t * ph / 4
        yticks.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="#e2e8f0"/>' % (ml, y, ml + pw, y))
        yticks.append('<text x="%.1f" y="%.1f" font-size="10" text-anchor="end" fill="#333">%s</text>'
                      % (ml - 6, y + 3, fnum(val, 1)))
    body = (f'<text x="{width // 2}" y="22" font-size="14" font-weight="bold" text-anchor="middle" fill="#1a202c">{_esc(title)}</text>'
            + "".join(yticks) + "".join(bars) + "".join(ticks)
            + f'<line x1="{ml}" y1="{mt + ph}" x2="{ml + pw}" y2="{mt + ph}" stroke="#333"/>'
            + f'<text x="{ml + pw // 2}" y="{height - 8}" font-size="10" text-anchor="middle" fill="#333">{_esc((unit + "（" if unit else "") + "数值")}</text>'
            + f'<text x="14" y="{height // 2}" font-size="10" text-anchor="middle" fill="#333" transform="rotate(-90 14 {height // 2})">频数</text>')
    return _svg_doc(width, height, body)


def _svg_doc(width, height, body):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">'
            f'<rect width="100%" height="100%" fill="#ffffff"/>{body}</svg>')


def svg_boxplot(groups, title, unit=None, width=560, height=340):
    items = [(k, sorted(v for v in g if isinstance(v, (int, float)))) for k, g in groups.items()]
    items = [(k, v) for k, v in items if v]
    if not items:
        return None
    allv = [x for _, v in items for x in v]
    lo, hi = min(allv), max(allv)
    if hi == lo:
        hi = lo + 1.0
    pad = (hi - lo) * 0.08
    lo -= pad
    hi += pad
    ml, mr, mt, mb = 62, 20, 40, 52
    pw, ph = width - ml - mr, height - mt - mb

    def ypos(v):
        return mt + ph - (v - lo) / (hi - lo) * ph

    parts = []
    for t in range(5):
        val = lo + (hi - lo) * t / 4
        y = ypos(val)
        parts.append('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" stroke="#e2e8f0"/>' % (ml, y, ml + pw, y))
        parts.append('<text x="%d" y="%.1f" font-size="10" text-anchor="end" fill="#333">%s</text>'
                     % (ml - 6, y + 3, fnum(val, 2)))
    ngrp = len(items)
    slot = pw / ngrp
    for gi, (label, v) in enumerate(items):
        color = PALETTE[gi % len(PALETTE)]
        n = len(v)
        q1 = S.quantile(v, 0.25)
        med = S.quantile(v, 0.5)
        q3 = S.quantile(v, 0.75)
        iqr = q3 - q1
        wlo = min(x for x in v if x >= q1 - 1.5 * iqr) if any(x >= q1 - 1.5 * iqr for x in v) else v[0]
        whi = max(x for x in v if x <= q3 + 1.5 * iqr) if any(x <= q3 + 1.5 * iqr for x in v) else v[-1]
        cx = ml + slot * (gi + 0.5)
        bw = min(60, slot * 0.45)
        parts.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" stroke-width="1.5"/>'
                     % (cx, ypos(wlo), cx, ypos(q1), color))
        parts.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" stroke-width="1.5"/>'
                     % (cx, ypos(q3), cx, ypos(whi), color))
        parts.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" stroke-width="1.5"/>'
                     % (cx - bw / 4, ypos(wlo), cx + bw / 4, ypos(wlo), color))
        parts.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" stroke-width="1.5"/>'
                     % (cx - bw / 4, ypos(whi), cx + bw / 4, ypos(whi), color))
        parts.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="%s" fill-opacity="0.28" stroke="%s"/>'
                     % (cx - bw / 2, ypos(q3), bw, max(1.0, ypos(q1) - ypos(q3)), color, color))
        parts.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" stroke-width="2.5"/>'
                     % (cx - bw / 2, ypos(med), cx + bw / 2, ypos(med), color))
        # 散点（上限 60 个，避免遮挡）
        step = max(1, n // 60)
        import random as _rnd
        rr = _rnd.Random(S.SEED + gi)
        for x in v[::step]:
            j = (rr.random() - 0.5) * bw * 0.7
            parts.append('<circle cx="%.1f" cy="%.1f" r="2.0" fill="%s" fill-opacity="0.45"/>'
                         % (cx + j, ypos(x), color))
        parts.append('<text x="%.1f" y="%d" font-size="11" text-anchor="middle" fill="#1a202c">%s (n=%d)</text>'
                     % (cx, mt + ph + 18, _esc(label)[:18], n))
        parts.append('<text x="%.1f" y="%d" font-size="9" text-anchor="middle" fill="#555">中位数 %s</text>'
                     % (cx, mt + ph + 33, fnum(med, 3)))
    body = (f'<text x="{width // 2}" y="22" font-size="14" font-weight="bold" text-anchor="middle" fill="#1a202c">{_esc(title)}</text>'
            + "".join(parts)
            + f'<line x1="{ml}" y1="{mt + ph}" x2="{ml + pw}" y2="{mt + ph}" stroke="#333"/>'
            + f'<text x="{width // 2}" y="{height - 8}" font-size="10" text-anchor="middle" fill="#333">{_esc("分组" + ("；单位：" + unit if unit else ""))}</text>')
    return _svg_doc(width, height, body)


def svg_scatter(xs, ys, title, xlabel, ylabel, width=520, height=340):
    pts = [(x, y) for x, y in zip(xs, ys) if isinstance(x, (int, float)) and isinstance(y, (int, float))]
    if len(pts) < 3:
        return None
    xs2 = [p[0] for p in pts]
    ys2 = [p[1] for p in pts]
    xlo, xhi = min(xs2), max(xs2)
    ylo, yhi = min(ys2), max(ys2)
    if xhi == xlo:
        xhi = xlo + 1
    if yhi == ylo:
        yhi = ylo + 1
    ml, mr, mt, mb = 62, 20, 40, 48
    pw, ph = width - ml - mr, height - mt - mb

    def px(v):
        return ml + (v - xlo) / (xhi - xlo) * pw

    def py(v):
        return mt + ph - (v - ylo) / (yhi - ylo) * ph

    parts = []
    for t in range(5):
        yv = ylo + (yhi - ylo) * t / 4
        xv = xlo + (xhi - xlo) * t / 4
        parts.append('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" stroke="#e2e8f0"/>' % (ml, py(yv), ml + pw, py(yv)))
        parts.append('<text x="%d" y="%.1f" font-size="10" text-anchor="end" fill="#333">%s</text>'
                     % (ml - 6, py(yv) + 3, fnum(yv, 2)))
        parts.append('<text x="%.1f" y="%d" font-size="10" text-anchor="middle" fill="#333">%s</text>'
                     % (px(xv), mt + ph + 16, fnum(xv, 2)))
    step = max(1, len(pts) // 400)
    for x, y in pts[::step]:
        parts.append('<circle cx="%.1f" cy="%.1f" r="2.6" fill="%s" fill-opacity="0.55"/>'
                     % (px(x), py(y), PALETTE[0]))
    fit = S.simple_slope_ci(xs2, ys2)
    if fit and fit.get("se_slope") == fit.get("se_slope"):
        y1 = fit["intercept"] + fit["slope"] * xlo
        y2 = fit["intercept"] + fit["slope"] * xhi
        parts.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="#c53030" stroke-width="1.8"/>'
                     % (px(xlo), py(y1), px(xhi), py(y2)))
    body = (f'<text x="{width // 2}" y="22" font-size="14" font-weight="bold" text-anchor="middle" fill="#1a202c">{_esc(title)}</text>'
            + "".join(parts)
            + f'<line x1="{ml}" y1="{mt + ph}" x2="{ml + pw}" y2="{mt + ph}" stroke="#333"/>'
            + f'<text x="{width // 2}" y="{height - 8}" font-size="10" text-anchor="middle" fill="#333">{_esc(xlabel)}</text>'
            + f'<text x="14" y="{mt + ph // 2}" font-size="10" text-anchor="middle" fill="#333" transform="rotate(-90 14 {mt + ph // 2})">{_esc(ylabel)}</text>')
    return _svg_doc(width, height, body)


def write_figures(outdir, cleaned, roles, inference, target, fig_log):
    fdir = os.path.join(outdir, "figures")
    os.makedirs(fdir, exist_ok=True)
    groups = {}
    for inf in inference:
        g = inf.get("group_col")
        if g:
            groups.setdefault(g, []).append(inf)
    # 1) 分组箱线图（每个组变量 × 最多 6 个 outcome）
    for gcol, infs in groups.items():
        for inf in infs[:6]:
            oc = inf["outcome"]
            gd = {}
            for r in cleaned["records"]:
                gv, v = r.get(gcol), r.get(oc)
                if gv is not None and isinstance(v, (int, float)):
                    gd.setdefault(str(gv), []).append(v)
            svg = svg_boxplot(gd, "%s 按 %s 分组" % (oc, gcol), inf.get("unit"))
            if svg:
                fn = "box_%s_by_%s.svg" % (_safe(oc), _safe(gcol))
                open(os.path.join(fdir, fn), "w", encoding="utf-8").write(svg)
                fig_log.append({"file": "figures/" + fn, "type": "boxplot",
                                "choice_reason": "分组比较：连续变量按组展示中位数/IQR/离群点，与主检验对应",
                                "x": gcol, "y": oc})
    # 2) 直方图（最多 6 个数值列）
    for c in roles["numeric"][:6]:
        vals = [r.get(c) for r in cleaned["records"] if isinstance(r.get(c), (int, float))]
        unit = next((x.get("unit") for x in cleaned["columns"] if x["name"] == c), None)
        svg = svg_histogram(vals, "%s 分布" % c, unit)
        if svg:
            fn = "hist_%s.svg" % _safe(c)
            open(os.path.join(fdir, fn), "w", encoding="utf-8").write(svg)
            fig_log.append({"file": "figures/" + fn, "type": "histogram",
                            "choice_reason": "单变量分布：直方图展示形态/偏态，辅助判断正态性",
                            "x": c})
    # 3) 散点图（目标变量 vs 相关性最高的 2 个自变量）
    if target:
        corrs = []
        for c in roles["numeric"]:
            if c == target:
                continue
            pts = numeric_pairs(cleaned, target, c)
            if len(pts) >= 8:
                r = S.pearson_r([p[0] for p in pts], [p[1] for p in pts])
                if r.get("r") is not None:
                    corrs.append((abs(r["r"]), c, r["r"]))
        corrs.sort(reverse=True)
        for _, c, rv in corrs[:2]:
            pts = numeric_pairs(cleaned, target, c)
            svg = svg_scatter([p[0] for p in pts], [p[1] for p in pts],
                              "%s vs %s" % (c, target), c, target)
            if svg:
                fn = "scatter_%s_vs_%s.svg" % (_safe(c), _safe(target))
                open(os.path.join(fdir, fn), "w", encoding="utf-8").write(svg)
                fig_log.append({"file": "figures/" + fn, "type": "scatter+OLS线",
                                "choice_reason": "两个连续变量关系：散点图 + 拟合线，附 Pearson r=%.3f" % rv,
                                "x": c, "y": target})


def _safe(s):
    return re.sub(r"[^A-Za-z0-9_\-]+", "_", s)[:40]


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", default="/input")
    ap.add_argument("--work", default="/app/work")
    ap.add_argument("--output", default="/app/output")
    args = ap.parse_args()
    t0 = time.time()
    indir, workdir, outdir = args.input, args.work, args.output
    os.makedirs(workdir, exist_ok=True)
    os.makedirs(outdir, exist_ok=True)

    disc = loader.discover(indir)
    case = disc["case"] if isinstance(disc["case"], dict) else {}
    hints = loader.gather_hints(case, disc.get("meta_docs"))
    task_text = hints.get("task_text") or ""
    if disc.get("task_md"):
        try:
            task_text += "\n" + open(disc["task_md"], encoding="utf-8", errors="replace").read()
        except Exception:
            pass
    case_id = case.get("case_id") or case.get("id") or (os.path.basename(os.path.abspath(indir)) or "unknown")
    uncertainty = []
    anomalies = []

    tables = [t for t in disc["tables"] if t.get("header") and t.get("rows") and not t.get("error")]
    if not tables:
        result = {"case_id": case_id, "status": "failed",
                  "error": "在输入目录里没有找到可解析的数据表（CSV/TSV/SQLite/JSON）",
                  "files_seen": [os.path.basename(f) for f in disc["files"]],
                  "uncertainty": ["无输入数据，无法分析"]}
        write_json(os.path.join(outdir, "result.json"), jsonable(result))
        open(os.path.join(outdir, "report.md"), "w", encoding="utf-8").write(
            "# 统计分析报告\n\n状态：失败\n\n输入目录中未发现可解析的数据表。\n")
        print(json.dumps(jsonable(result), ensure_ascii=False, indent=1)[:2000])
        return

    # 去重同源表（CSV 与 SQLite 常是同一数据集）
    primary = None
    for t in tables:
        if t["kind"] == "csv":
            primary = t
            break
    if primary is None:
        primary = tables[0]
    # 若任务文本提到某个表名 / 列名，优先匹配
    if task_text:
        best, bs = primary, -1
        for t in tables:
            sig = set(t["header"])
            ms = sum(1 for h in sig if h and h in task_text)
            ms += sum(1 for h in sig if h and h.lower() in task_text.lower())
            sc = ms + (2 if t is primary else 0)
            if sc > bs and len(t.get("rows") or []) > 0:
                best, bs = t, sc
        primary = best

    cleaned = cleaning.clean_table(primary, hints)
    if not cleaned["header"]:
        uncertainty.append("主表为空或无法解析")
    for note in (primary.get("notes") or []):
        anomalies.append({"type": "input_note", "detail": note})
    for note in (cleaned.get("issues") or []):
        anomalies.append({"type": "cleaning_issue", "detail": note})
    for c in cleaned.get("columns", []):
        if c.get("n_missing", 0) > 0:
            anomalies.append({"type": "missing_values", "column": c["name"],
                              "count": c["n_missing"], "rate": c["missing_rate"],
                              "reasons": c.get("missing_reasons"),
                              "handling": "标记为缺失并保留原值，不插补；该列统计量按有效 n 计算"})
        if c.get("out_of_range", 0) > 0:
            anomalies.append({"type": "out_of_range", "column": c["name"],
                              "count": c["out_of_range"],
                              "handling": "超出字典/QC 规则范围，标为 invalid 并从主统计剔除（原值保留在 cleaning 记录中）"})
    if cleaned["duplicates"]["total_dropped"]:
        anomalies.append({"type": "duplicate_rows", "count": cleaned["duplicates"]["total_dropped"],
                          "exact": cleaned["duplicates"]["exact"],
                          "near": cleaned["duplicates"]["near"],
                          "handling": "保留首次出现，重复行删除并逐条记录 dropped row -> kept row"})
    for col, oi in (cleaned.get("outliers") or {}).items():
        if oi["n_flagged"]:
            anomalies.append({"type": "statistical_outliers", "column": col,
                              "count": oi["n_flagged"], "method": oi["method"],
                              "handling": "保留在主统计并打标(mild/extreme)，另给出剔除异常值后的敏感性检验"})
    for uc in cleaned.get("unit_conversions") or []:
        anomalies.append({"type": "unit_conversion", "column": uc["column"],
                          "from": uc["from"], "to": uc["to"], "factor": uc["factor"], "n": uc["n"],
                          "handling": "按可逆系数换算，原值与系数均保留"})

    # 其他表（SQLite 等）审计
    data_sources = []
    for t in disc["tables"]:
        rec = {"name": t.get("name"), "kind": t.get("kind"), "rows": len(t.get("rows") or []),
               "cols": len(t.get("header") or []), "sha256": None,
               "path": os.path.relpath(t.get("path"), indir) if t.get("path") else None}
        try:
            rec["sha256"] = loader.sha256(t["path"])
        except Exception:
            pass
        if t.get("kind") == "sqlite":
            rec["db_table"] = t.get("db_table")
            rec["total_rows"] = t.get("total_rows")
            rec["sql"] = t.get("sql")
            rec["schema"] = t.get("schema")
        data_sources.append(rec)
    db_audit = None
    sqlite_tabs = [t for t in disc["tables"] if t.get("kind") == "sqlite" and t.get("header")]
    if sqlite_tabs:
        blocks = []
        for t in sqlite_tabs:
            same_cols = bool(set(t["header"]) & set(cleaned["header"]))
            blocks.append({"db_table": t.get("db_table"), "db_file": os.path.basename(t.get("path", "")),
                           "rows": len(t.get("rows") or []), "total_rows": t.get("total_rows"),
                           "columns": t["header"], "sql_executed": t.get("sql"),
                           "schema": t.get("schema"),
                           "shares_columns_with_primary": same_cols,
                           "row_count_matches_primary_csv": (len(t.get("rows") or []) == cleaned["raw_n"]) if same_cols else None})
        db_audit = {"engine": "sqlite3", "tables": blocks,
                    "note": ("SQLite 表与 CSV 主表列名重叠；已用 SQL 读出并核对行数。"
                             if any(b["shares_columns_with_primary"] for b in blocks) else
                             "SQLite 表列名与主表不同，按独立数据源处理。")}

    # 列角色与分析计划
    roles = column_roles(cleaned, hints, task_text)
    if not roles["numeric"]:
        roles["numeric"] = [c["name"] for c in cleaned["columns"] if c["type"] == "numeric"]
    for cinfo in cleaned["columns"]:
        if cinfo["name"] in roles["identifier"]:
            cinfo["type"] = "identifier"
    group_col = pick_group_col(roles, cleaned, hints, task_text)
    target = pick_target(roles, hints, task_text)
    if group_col and group_col in roles["numeric"]:
        outcomes = [c for c in roles["numeric"] if c != group_col]
    else:
        outcomes = list(roles["numeric"])
    # 若任务只点名了部分列，优先它们但不要丢掉其它列（完整性）
    analysis_plan = {
        "primary_table": primary.get("name"), "n_rows_clean": cleaned["clean_n"],
        "numeric_columns": roles["numeric"], "categorical_columns": roles["categorical"],
        "date_columns": roles["date"], "identifier_columns": roles["identifier"],
        "group_column": group_col, "target_column": target,
        "outcomes_compared": outcomes,
        "rule": "按列类型与任务文本自动规划；每个 outcome 先做正态性+方差齐性检验，再选参数/非参数方法",
    }

    # 描述统计
    descriptive = {}
    for c in cleaned["header"]:
        cinfo = next((x for x in cleaned["columns"] if x["name"] == c), None)
        if cinfo and cinfo["type"] == "numeric":
            vals = [r.get(c) for r in cleaned["records"]]
            d = S.describe(vals, unit=cinfo.get("unit"))
            d["n_total"] = len(vals)
            d["n_missing"] = sum(1 for v in vals if v is None)
            d["type"] = "numeric"
            # 剔除异常值敏感性
            clean_vals = [r.get(c) for r in cleaned["records"]
                          if not (c in ((r.get("_flags") or {}).get("outliers") or {}))]
            if any(c in ((r.get("_flags") or {}).get("outliers") or {}) for r in cleaned["records"]):
                d["sensitivity_excl_outliers"] = S.describe(clean_vals, unit=cinfo.get("unit"))
            descriptive[c] = d
        elif cinfo and cinfo["type"] == "categorical":
            vals = [r.get(c) for r in cleaned["records"] if r.get(c) is not None]
            from collections import Counter
            cnt = Counter(vals)
            descriptive[c] = {"type": "categorical", "n": len(vals),
                              "n_missing": len(cleaned["records"]) - len(vals),
                              "n_unique": len(cnt),
                              "frequencies": dict(cnt.most_common(30)),
                              "unit": cinfo.get("unit")}

    # 分组比较
    inference = []
    family = []
    if group_col and outcomes:
        for oc in outcomes:
            inf = compare_groups(cleaned, oc, group_col)
            if inf.get("p") is not None:
                family.append(inf)
            inference.append(inf)
    # 多重比较校正（同一族 = 所有主检验）
    if family:
        ps = [x["p"] for x in family]
        holm = S.holm_adjust(ps)
        bh = S.bh_adjust(ps)
        for x, ph, pb in zip(family, holm, bh):
            x["p_holm"] = ph
            x["p_bh"] = pb
            x["significant_after_holm"] = ph < ALPHA
            x["marginal"] = True
        # 重新生成结论/解释（补上校正后 p）
        for x in family:
            x["conclusion"] = build_conclusion(x) + " Holm 校正后 p=%s（族大小 m=%d）。" % (fmt_p(x["p_holm"]), len(family))
            x["interpretation"] = build_interpretation(x)
    multiple = {"family": "全部分组主检验", "m": len(family),
                "correction": "Holm-Bonferroni（主）+ Benjamini-Hochberg FDR（附）",
                "note": "探索性多重比较的校正；若研究只预设单一主要结局，校正会偏保守，应同时报告原始 p 与校正 p"}

    # 相关性
    correlations = []
    corr_cols = [c for c in roles["numeric"] if c != group_col]
    if len(corr_cols) >= 2:
        pairs = []
        for i in range(len(corr_cols)):
            for j in range(i + 1, len(corr_cols)):
                pairs.append((corr_cols[i], corr_cols[j]))
        for a, b in pairs:
            pts = numeric_pairs(cleaned, a, b)
            if len(pts) < 5:
                continue
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            pr = S.pearson_r(xs, ys)
            sr = S.spearman_rho(xs, ys)
            if pr.get("r") is None:
                continue
            correlations.append({"x": a, "y": b, "n": pr["n"],
                                 "pearson_r": pr["r"], "pearson_p": pr["p"],
                                 "pearson_ci95": pr.get("ci"),
                                 "spearman_rho": sr.get("rho"), "spearman_p": sr.get("p"),
                                 "spearman_ci95": sr.get("ci"),
                                 "magnitude": S.magnitude_label(pr["r"], "r")})
        correlations.sort(key=lambda x: -abs(x["pearson_r"]))
    # 回归
    regression = None
    if target and target in roles["numeric"] and cleaned["clean_n"] >= 10:
        preds = [c for c in roles["numeric"] if c != target and c in cleaned["header"]]
        rows = []
        for r in cleaned["records"]:
            yv = r.get(target)
            if not isinstance(yv, (int, float)):
                continue
            xv = [r.get(c) for c in preds]
            if any(not isinstance(v, (int, float)) for v in xv):
                continue
            rows.append((xv, yv))
        if len(rows) >= len(preds) + 5 and 1 <= len(preds) <= 20:
            model = S.ols_regression([x for x, _ in rows], [y for _, y in rows], preds)
            if model.get("ok"):
                model["outcome"] = target
                model["predictors"] = preds
                model["n_used"] = len(rows)
                regression = model
    # 分类变量关联
    cat_assoc = []
    cat_cols = [c for c in roles["categorical"] if c != group_col] or roles["categorical"]
    if len(roles["categorical"]) >= 2:
        for i in range(len(roles["categorical"])):
            for j in range(i + 1, len(roles["categorical"])):
                a, b = roles["categorical"][i], roles["categorical"][j]
                pairs = [(r.get(a), r.get(b)) for r in cleaned["records"]]
                pairs = [(x, y) for x, y in pairs if x is not None and y is not None]
                if len(pairs) < 5:
                    continue
                lv_a = sorted(set(str(x) for x, _ in pairs))
                lv_b = sorted(set(str(y) for _, y in pairs))
                if len(lv_a) > 12 or len(lv_b) > 12:
                    continue
                table = [[0] * len(lv_b) for _ in lv_a]
                ia = {v: k for k, v in enumerate(lv_a)}
                ib = {v: k for k, v in enumerate(lv_b)}
                for x, y in pairs:
                    table[ia[str(x)]][ib[str(y)]] += 1
                ct = S.chi2_contingency(table)
                ct.update({"x": a, "y": b, "levels_x": lv_a, "levels_y": lv_b,
                           "contingency_table": table})
                if len(lv_a) == 2 and len(lv_b) == 2:
                    ct["fisher_exact_p"] = S.fisher_exact_2x2(table[0][0], table[0][1],
                                                              table[1][0], table[1][1]).get("p")
                ct["magnitude"] = S.magnitude_label(ct.get("cramers_v"), "v")
                cat_assoc.append(ct)

    # 假设汇总
    assumptions = {"alpha": ALPHA, "rule": {
        "normality": "每组 Shapiro-Wilk（或 D'Agostino-Pearson）p>=0.05 视为不拒绝正态；n>=30 且 |偏度|<1 时按中心极限定理宽容",
        "variance": "Levene(center=median/Brown-Forsythe) p>=0.05 视为方差齐",
        "two_group": "正态且方差齐→Student t；正态但方差不齐→Welch t；否则 Mann-Whitney U",
        "multi_group": "正态且方差齐→One-way ANOVA + Tukey HSD；否则 Kruskal-Wallis + Dunn(Holm)",
    }, "by_outcome": {}}
    for inf in inference:
        assumptions["by_outcome"][inf["outcome"]] = {
            "normality": inf.get("assumptions", {}).get("normality"),
            "levene": inf.get("assumptions", {}).get("levene"),
            "chosen_method": inf.get("method"),
            "outlier_flagged_rows": inf.get("outlier_flagged_rows"),
            "sensitivity_excluding_outliers": inf.get("sensitivity_excluding_outliers"),
        }

    # 问答/回答
    answers = build_answers(inference, descriptive, correlations, regression, cat_assoc,
                           cleaned, group_col, hints, task_text)

    # 图表
    fig_log = []
    try:
        write_figures(outdir, cleaned, roles, inference, target, fig_log)
    except Exception as e:
        anomalies.append({"type": "figure_error", "detail": str(e)})

    # 写清洗表 CSV 与快照
    clean_name = _safe(os.path.splitext(os.path.basename(primary.get("name") or "table"))[0]) or "table"
    cleaned_csv = os.path.join(outdir, "cleaned_%s.csv" % clean_name)
    write_cleaned_csv(cleaned_csv, cleaned)
    os.makedirs(workdir, exist_ok=True)
    write_cleaned_csv(os.path.join(workdir, "cleaned_%s.csv" % clean_name), cleaned)

    # 一致性自检：从写出的 CSV 重新读取并复算
    checks = consistency_check(cleaned_csv, cleaned, descriptive)

    # 环境
    env = {"python": platform.python_version(), "platform": platform.platform(),
           "numpy": _ver("numpy"), "scipy": _ver("scipy"),
           "matplotlib": _ver("matplotlib"), "sqlite3": _ver("sqlite3"),
           "seed": S.SEED, "alpha": ALPHA, "skill_version": VERSION}

    # 组装结果
    summary = build_summary(cleaned, descriptive, inference, group_col, target, correlations, regression)
    artifacts = {"cleaned_table": os.path.basename(cleaned_csv),
                 "cleaned_table_path": cleaned_csv,
                 "report": "report.md",
                 "figures": [f["file"] for f in fig_log],
                 "run_log": "run_log.json",
                 "data_dictionary": "data_dictionary.json",
                 "stats_tables": "stats_tables.json"}
    result = {
        "case_id": case_id, "status": "success" if not uncertainty else "partial",
        "summary": summary,
        "data_sources": data_sources, "database_audit": db_audit,
        "analysis_plan": analysis_plan,
        "cleaning": {
            "raw_rows": cleaned["raw_n"], "rows_after_dedup": cleaned["clean_n"],
            "duplicates_removed": cleaned["duplicates"],
            "columns": cleaned["columns"], "outliers": cleaned.get("outliers"),
            "unit_conversions": cleaned.get("unit_conversions"),
            "rules_applied": cleaning_rules_text(cleaned),
            "no_imputation": True,
            "note": "缺失值一律标记不填补；异常值保留并打标；范围外值剔除主统计；重复行删除并留痕",
        },
        "descriptive_stats": descriptive,
        "assumptions": assumptions,
        "inference": inference,
        "multiple_comparison": multiple,
        "effect_sizes": [{"outcome": x["outcome"], "method": x["method"],
                          **{k: v for k, v in x.get("effect_size", {}).items()}}
                         for x in inference if x.get("effect_size")],
        "confidence_intervals": [
            {"outcome": x["outcome"],
             "mean_diff_ci95": x.get("mean_diff_ci95"),
             "effect_size_ci95": (x.get("effect_size") or {}).get("ci95"),
             "note": "均值差的 95%CI 为 t 分布区间；效应量 CI 为近似/自助法区间；区间含义是重复抽样下参数所在范围，不是个体取值范围"}
            for x in inference if x.get("p") is not None],
        "correlations": correlations,
        "regression": regression,
        "categorical_association": cat_assoc,
        "answers": answers,
        "interpretation": build_interpretation_summary(cleaned, inference, correlations, regression),
        "figures": fig_log,
        "anomalies": anomalies,
        "uncertainty": uncertainty or default_uncertainty(cleaned, inference, correlations),
        "quality_checks": checks,
        "environment": env,
        "artifacts": artifacts,
        "output_contract": hints.get("output_contract"),
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "report": {"file": "report.md", "summary": summary,
                   "sections": ["摘要", "数据来源与清洗", "描述统计", "统计假设与检验选择", "推断结果",
                                "多重比较校正", "相关分析", "多元线性回归", "分类变量关联",
                                "结果解释与不确定性", "异常与处理记录", "可核验性"]},
    }
    # 输出契约字段回填
    if hints.get("output_contract") is not None:
        oc, mapping_log = fill_contract(hints["output_contract"], result)
        result["output_contract_fields"] = oc
        result["output_contract_mapping"] = mapping_log
        for k, v in oc.items():
            if k not in result:
                result[k] = v
    result = jsonable(result)
    write_json(os.path.join(outdir, "result.json"), result)
    write_json(os.path.join(workdir, "result.json"), result)
    write_json(os.path.join(outdir, "data_dictionary.json"),
               jsonable({"columns": cleaned["columns"], "duplicates": cleaned["duplicates"],
                         "outliers": cleaned.get("outliers"),
                         "unit_conversions": cleaned.get("unit_conversions")}))
    write_json(os.path.join(outdir, "stats_tables.json"),
               jsonable({"descriptive": descriptive, "inference": inference,
                         "correlations": correlations, "regression": regression,
                         "categorical_association": cat_assoc}))
    report = render_report(result)
    open(os.path.join(outdir, "report.md"), "w", encoding="utf-8").write(report)
    run_log = {"started": time.strftime("%Y-%m-%d %H:%M:%S"), "elapsed_sec": round(time.time() - t0, 2),
               "input_dir": indir, "output_dir": outdir, "version": VERSION,
               "environment": env, "inputs": data_sources,
               "case_keys": sorted(list(case.keys())),
               "status": result["status"], "artifacts": artifacts,
               "seed": S.SEED}
    write_json(os.path.join(outdir, "run_log.json"), jsonable(run_log))

    # 控制台摘要（供 Agent 阅读）
    print(json.dumps(jsonable({"case_id": case_id, "status": result["status"],
                               "summary": summary, "n_rows": cleaned["clean_n"],
                               "group_col": group_col, "n_inference": len(inference),
                               "n_correlations": len(correlations),
                               "has_regression": bool(regression),
                               "consistency_ok": checks.get("consistency_check", {}).get("ok"),
                               "top_findings": [x.get("conclusion") for x in inference[:4]],
                               "output_files": sorted(os.listdir(outdir))}),
                      ensure_ascii=False, indent=1))


def _ver(mod):
    try:
        m = __import__(mod)
        return getattr(m, "__version__", "ok")
    except Exception:
        return None


def write_json(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def write_cleaned_csv(path, cleaned):
    header = cleaned["header"]
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["_row"] + header + ["_missing", "_flags"])
        for r in cleaned["records"]:
            vals = []
            for h in header:
                v = r.get(h)
                vals.append("" if v is None else v)
            miss = ";".join("%s=%s" % (k, v) for k, v in (r.get("_missing") or {}).items())
            flags = []
            for k, v in (r.get("_flags") or {}).items():
                if k == "outliers" and isinstance(v, dict):
                    flags.append("outlier:" + ",".join("%s:%s" % (a, b) for a, b in v.items()))
                elif k == "out_of_range":
                    flags.append("out_of_range:" + ",".join("%s:%s" % (a, b) for a, b in v.items()))
            w.writerow([r.get("_row")] + vals + [miss, "|".join(flags)])


def consistency_check(cleaned_csv, cleaned, descriptive):
    """从清洗后的 CSV 重新读取并复算关键描述统计，与 result 中的数字比对。"""
    checks = {}
    try:
        rows = list(csv.DictReader(open(cleaned_csv, encoding="utf-8")))
    except Exception as e:
        return {"consistency_check": {"ok": False, "error": str(e)}}
    ok = True
    details = []
    if len(rows) != cleaned["clean_n"]:
        ok = False
        details.append("CSV 行数 %d != clean_n %d" % (len(rows), cleaned["clean_n"]))
    for cname, d in descriptive.items():
        if d.get("type") != "numeric":
            continue
        vals = []
        for r in rows:
            v = r.get(cname, "")
            if v == "":
                continue
            try:
                vals.append(float(v))
            except Exception:
                pass
        m = sum(vals) / len(vals) if vals else None
        sdv = None
        if len(vals) > 1:
            mm = m
            sdv = math.sqrt(sum((x - mm) ** 2 for x in vals) / (len(vals) - 1))
        same_n = (len(vals) == d.get("n"))
        same_mean = (m is not None and d.get("mean") is not None and abs(m - d["mean"]) < 1e-4)
        same_sd = (sdv is not None and d.get("sd") is not None and abs(sdv - d["sd"]) < 1e-4) or (len(vals) < 2)
        if not (same_n and same_mean and same_sd):
            ok = False
            details.append("%s 复算不一致: n=%s/%s mean=%s/%s sd=%s/%s" %
                           (cname, len(vals), d.get("n"), m, d.get("mean"), sdv, d.get("sd")))
    # 行数恒等式
    identity = cleaned["raw_n"] - cleaned["duplicates"]["total_dropped"] == cleaned["clean_n"]
    if not identity:
        ok = False
        details.append("行数恒等式不成立：raw - duplicates != clean")
    return {"consistency_check": {"ok": ok, "details": details[:20],
                                  "method": "写出的 cleaned CSV 重新读取后复算 n/均值/SD，与 result.json 逐列比对（容差 1e-4）；另检查 raw_n - dropped == clean_n",
                                  "rows_identity": identity}}


def cleaning_rules_text(cleaned):
    return [
        "编码/分隔符自动探测（utf-8-sig/utf-8/gb18030/cp1252，逗号/制表符/分号/竖线）",
        "缺失码统一标记：NA/N/A/空/未检测/未测 等 → missing_token；<LOD → below_detection；不填补",
        "数值哨兵检测：-999/-9999/9999 等极端且重复的值 → missing:sentinel",
        "重复行：精确重复 + 归一化近重复（大小写/空白）删除并记录 行号 → 保留行号",
        "单位：列名括号单位提取；内嵌单位拆分；可逆换算写入 unit_conversions",
        "异常值：IQR 1.5/3.0 倍围栏 + 修正 z(MAD)>3.5，保留并打标；另做剔除后的敏感性检验",
        "范围规则：字典/QC 给出的 min/max 之外 → invalid_out_of_range，不进主统计",
        "类型：数值/日期/分类/标识符自动识别；日期统一 ISO 格式",
    ]


def default_uncertainty(cleaned, inference, correlations):
    out = []
    if not inference:
        out.append("未找到可比较的分组变量：未做组间推断，结论仅限描述与相关/回归")
    for x in inference:
        if x.get("p") is None:
            out.append("%s 未能检验：%s" % (x["outcome"], x.get("note", "条件不满足")))
    n = cleaned["clean_n"]
    if n < 30:
        out.append("样本量较小（n=%d），参数检验的正态性近似与置信区间可能不稳定" % n)
    if not correlations:
        out.append("数值变量不足 2 个，未计算相关")
    out.append("所有结论基于观测数据的统计推断，不能单独确立因果关系；需结合研究设计与专业知识判断")
    return out


def build_summary(cleaned, descriptive, inference, group_col, target, correlations, regression):
    parts = ["共清洗 %d 行原始记录，去重后 %d 行、%d 列。" % (cleaned["raw_n"], cleaned["clean_n"],
                                                    len(cleaned["header"]))]
    n_miss_cols = sum(1 for c in cleaned["columns"] if c.get("n_missing", 0) > 0)
    parts.append("含缺失的列 %d 个（均标记不填补）；删除重复 %d 行。" %
                 (n_miss_cols, cleaned["duplicates"]["total_dropped"]))
    if group_col and inference:
        sig = [x for x in inference if x.get("p") is not None and x["p"] < ALPHA]
        sig_h = [x for x in inference if x.get("p_holm") is not None and x["p_holm"] < ALPHA]
        parts.append("按 %s 分组比较了 %d 个数值指标：原始 p<0.05 的 %d 个，Holm 校正后仍显著 %d 个。"
                     % (group_col, len(inference), len(sig), len(sig_h)))
    if regression and regression.get("ok"):
        parts.append("以 %s 为因变量的 OLS 回归 R²=%.3f（adj R²=%.3f，n=%d）。"
                     % (target, regression["r2"], regression["adj_r2"], regression["n"]) )
    elif correlations:
        top = correlations[0]
        parts.append("最强相关：%s 与 %s，Pearson r=%.3f（p=%s）。" %
                     (top["x"], top["y"], top["pearson_r"], fmt_p(top["pearson_p"])))
    return "".join(parts)


def build_interpretation_summary(cleaned, inference, correlations, regression):
    blocks = []
    if inference:
        blocks.append("## 分组比较（按效应量大小与不确定性解读）")
        rows = []
        for x in inference:
            if x.get("p") is None:
                continue
            eff = x.get("effect_size") or {}
            rows.append((abs(eff.get("value") or 0), x))
        rows.sort(key=lambda t: -t[0])
        for _, x in rows[:8]:
            blocks.append("- " + x["interpretation"] + " " + x["conclusion"])
    if correlations:
        blocks.append("## 相关")
        for c in correlations[:5]:
            blocks.append("- %s 与 %s：Pearson r=%.3f（95%%CI %s，p=%s），Spearman rho=%.3f；%s。相关不等于因果。"
                          % (c["x"], c["y"], c["pearson_r"], fmt_ci(c.get("pearson_ci95")),
                             fmt_p(c["pearson_p"]), c.get("spearman_rho") or float("nan"),
                             "属%s相关" % c["magnitude"]))
    if regression and regression.get("ok"):
        blocks.append("## 回归")
        blocks.append(regression_interpretation(regression))
    return "\n".join(blocks)


def regression_interpretation(reg):
    parts = ["以 %s 为因变量的 OLS 回归（n=%d，R²=%.4f，adj R²=%.4f，F=%s，p=%s）。"
             % (reg.get("outcome"), reg.get("n_used") or reg.get("n"), reg["r2"], reg["adj_r2"],
                fnum(reg.get("f"), 3), fmt_p(reg.get("f_p")))]
    sig = [c for c in reg["coefficients"] if c["term"] != "intercept" and c["p"] < 0.05]
    if sig:
        parts.append("显著预测变量（p<0.05）：" + "；".join(
            "%s β=%s（95%%CI [%s, %s]，p=%s）" % (c["term"], fnum(c["estimate"], 4),
                                              fnum(c["ci95"][0], 4), fnum(c["ci95"][1], 4),
                                              fmt_p(c["p"])) for c in sig[:8]) + "。")
    else:
        parts.append("没有单个预测变量在 α=0.05 下显著。")
    if reg.get("residual_normality") and reg["residual_normality"].get("p") is not None:
        parts.append("残差正态性检验（%s）p=%s；" % (reg["residual_normality"]["test"],
                                             fmt_p(reg["residual_normality"]["p"])))
    if reg.get("breusch_pagan") and reg["breusch_pagan"].get("p") is not None:
        parts.append("Breusch-Pagan 异方差检验 p=%s。" % fmt_p(reg["breusch_pagan"]["p"]))
    parts.append("回归系数只反映在控制其它自变量后的线性关联，不能解释为因果；"
                 "共线性、外推与测量误差都会影响解读。")
    return "".join(parts)


def build_answers(inference, descriptive, correlations, regression, cat_assoc, cleaned,
                  group_col, hints, task_text):
    answers = []
    questions = hints.get("questions") or []
    header = cleaned["header"]
    inf_by_out = {x["outcome"]: x for x in inference}

    def mention_cols(text):
        found = []
        for h in header:
            if h and (h.lower() in text.lower()):
                found.append(h)
        return found

    # 先把通用问题回答好
    for q in questions:
        qs = str(q)
        ans = {"question": qs, "answer": "", "evidence": []}
        cols = mention_cols(qs)
        low = qs.lower()
        if any(k in qs for k in ("缺失", "异常", "重复", "清洗")) or "missing" in low or "outlier" in low:
            n_missing = sum(c.get("n_missing", 0) for c in cleaned["columns"])
            ans["answer"] = ("清洗后 %d 行（原始 %d 行，删除重复 %d 行）。缺失单元格共 %d 个，"
                             "按列记录原因（缺失码/哨兵/未检测/低于检出限），不插补；"
                             "异常值按 IQR+MAD 打标并保留，另给出剔除后的敏感性检验；"
                             "范围外的值按字典规则剔除主统计。"
                             % (cleaned["clean_n"], cleaned["raw_n"],
                                cleaned["duplicates"]["total_dropped"], n_missing))
            ans["evidence"].append("cleaning / anomalies")
        elif any(k in qs for k in ("正态", "方差", "假设")) or "normality" in low or "assumption" in low:
            picked = [inf_by_out[c] for c in cols if c in inf_by_out] or [x for x in inference if x.get("p") is not None][:3]
            bits = []
            for x in picked:
                nt = x.get("assumptions", {}).get("normality") or {}
                lv = x.get("assumptions", {}).get("levene") or {}
                nps = {}
                for k, v in nt.items():
                    if isinstance(v, dict):
                        nps[k] = "p=%s" % fmt_p(v.get("p"))
                bits.append("%s：正态性 %s；Levene p=%s ⇒ %s" %
                            (x["outcome"], nps, fmt_p(lv.get("p")), x.get("method")))
            ans["answer"] = "；".join(bits) if bits else "未找到可做的分组检验。"
            ans["evidence"].append("assumptions")
        elif any(k in qs for k in ("相关", "关系", "关联")) or "correlation" in low:
            sel = [c for c in correlations if (not cols or c["x"] in cols or c["y"] in cols)]
            sel = sel[:6] if sel else correlations[:5]
            ans["answer"] = "；".join("%s vs %s: r=%.3f（p=%s，95%%CI %s），Spearman=%.3f" %
                                     (c["x"], c["y"], c["pearson_r"], fmt_p(c["pearson_p"]),
                                      fmt_ci(c.get("pearson_ci95")), c.get("spearman_rho") or float("nan"))
                                     for c in sel) or "数值变量不足，未计算相关。"
            ans["evidence"].append("correlations")
        elif any(k in qs for k in ("回归", "预测", "影响")) or "regress" in low or "predict" in low:
            if regression and regression.get("ok"):
                ans["answer"] = regression_interpretation(regression)
                ans["evidence"].append("regression")
            else:
                ans["answer"] = "未满足回归条件（缺少明确因变量或样本量不足），已给出相关分析作为替代。"
                ans["evidence"].append("correlations")
        elif any(k in qs for k in ("差异", "比较", "不同", "组间")) or "difference" in low or "compare" in low:
            picked = [inf_by_out[c] for c in cols if c in inf_by_out] or [x for x in inference if x.get("p") is not None]
            ans["answer"] = " ".join(x["conclusion"] for x in picked[:6]) if picked else "未找到可比较的分组变量。"
            ans["evidence"].append("inference")
        elif any(k in qs for k in ("描述", "统计", "均值", "中位", "分布", "摘要")) or "descriptive" in low or "summary" in low:
            picked = cols or list(descriptive.keys())[:6]
            bits = []
            for c in picked:
                d = descriptive.get(c)
                if d and d.get("type") == "numeric":
                    bits.append("%s: n=%d, mean=%s, SD=%s, median=%s, IQR=%s–%s" %
                                (c, d["n"], fnum(d["mean"]), fnum(d["sd"]), fnum(d["median"]),
                                 fnum(d["q1"]), fnum(d["q3"])))
            ans["answer"] = "；".join(bits) if bits else "无可用数值列。"
            ans["evidence"].append("descriptive_stats")
        else:
            ans["answer"] = ("已按任务要求完成清洗、描述统计、假设检验、效应量/置信区间与解释；"
                             "详见 result.json 的 inference / correlations / regression 与 report.md。")
            ans["evidence"].append("result.json")
        answers.append(ans)

    # 若 case 没有显式问题，则生成默认结论清单
    if not answers:
        answers.append({"question": "数据是否已清洗到可统计状态？",
                        "answer": build_cleaning_qa(cleaned), "evidence": ["cleaning", "anomalies"]})
        answers.append({"question": "各数值变量的分布如何？",
                        "answer": "；".join("%s: n=%d, mean=%s, SD=%s, median=%s, IQR=%s–%s" %
                                          (c, d["n"], fnum(d["mean"]), fnum(d["sd"]),
                                           fnum(d["median"]), fnum(d["q1"]), fnum(d["q3"]))
                                          for c, d in list(descriptive.items()) if d.get("type") == "numeric")[:8],
                        "evidence": ["descriptive_stats"]})
        for x in inference:
            if x.get("p") is None:
                continue
            answers.append({"question": "%s 在 %s 各组间是否有差异？" % (x["outcome"], group_col),
                            "answer": x["conclusion"] + " " + x["interpretation"],
                            "evidence": ["inference[%s]" % x["outcome"]]})
        if regression and regression.get("ok"):
            answers.append({"question": "哪些因素与 %s 相关（多元回归）？" % regression.get("outcome"),
                            "answer": regression_interpretation(regression), "evidence": ["regression"]})
    return answers


def build_cleaning_qa(cleaned):
    parts = ["原始 %d 行 → 去重后 %d 行（删除 %d 行：精确重复 %d，近重复 %d）。"
             % (cleaned["raw_n"], cleaned["clean_n"], cleaned["duplicates"]["total_dropped"],
                cleaned["duplicates"]["exact"], cleaned["duplicates"]["near"])]
    for c in cleaned["columns"]:
        if c.get("n_missing", 0):
            parts.append("%s 缺失 %d（%.1f%%）：%s。" % (c["name"], c["n_missing"],
                                                   100 * c["missing_rate"],
                                                   c.get("missing_reasons")))
    for col, oi in (cleaned.get("outliers") or {}).items():
        if oi.get("n_flagged"):
            parts.append("%s 异常值打标 %d 个（%s）。" % (col, oi["n_flagged"], oi["method"]))
    parts.append("缺失一律不插补，异常值不删除但另做敏感性分析。")
    return "".join(parts)


# --------------------------------------------------------------------------
# 输出契约回填
# --------------------------------------------------------------------------
CONTRACT_RULES = [
    (("clean", "清洗", "quality", "质量", "missing", "缺失", "anomal", "异常", "duplicate", "重复", "preprocess"), "cleaning"),
    (("infer", "推断", "test", "检验", "compare", "比较", "差异", "hypoth", "组间", "comparison"), "inference"),
    (("effect", "效应"), "effect_sizes"),
    (("interval", "置信", "ci"), "confidence_intervals"),
    (("assum", "假设", "normal", "正态", "variance", "方差"), "assumptions"),
    (("interpret", "解释", "结论", "conclusion", "discussion"), "interpretation"),
    (("desc", "描述", "summary", "概括", "statistic", "统计"), "descriptive_stats"),
    (("figure", "chart", "plot", "图", "visual"), "figures"),
    (("sql", "database", "数据库", "query", "查询", "schema"), "database_audit"),
    (("correl", "相关"), "correlations"),
    (("regress", "回归"), "regression"),
    (("answer", "回答", "question", "问题", "finding"), "answers"),
    (("uncertain", "不确定", "limitation", "限制", "caveat"), "uncertainty"),
    (("report", "报告"), "report"),
    (("log", "复现", "reproduc", "evidence", "证据", "可核验"), "quality_checks"),
    (("code", "代码", "script"), "artifacts"),
]


def fill_contract(contract, result):
    """把 output_contract 的每个键映射到 result 的对应块。不认识的关键词返回结构化占位。"""
    if isinstance(contract, dict):
        keys = list(contract.keys())
        descs = {k: contract[k] for k in keys}
    elif isinstance(contract, list):
        keys = [str(k) for k in contract]
        descs = {k: None for k in keys}
    else:
        keys = [str(contract)]
        descs = {keys[0]: None}
    out, mapping = {}, {}
    for k in keys:
        kl = str(k).lower()
        target = None
        for pats, block in CONTRACT_RULES:
            if any(p in kl for p in pats):
                target = block
                break
        if target and target in result:
            out[k] = result[target]
            mapping[k] = {"mapped_to": target, "rule": "keyword", "contract_desc": descs.get(k)}
        else:
            # 尝试直接原名匹配
            if k in result:
                out[k] = result[k]
                mapping[k] = {"mapped_to": k, "rule": "exact"}
            else:
                out[k] = {"available": True,
                          "note": "该契约字段名未匹配到内置块，请参考 result.json 的 analysis_plan/inference/descriptive_stats",
                          "summary": result.get("summary"),
                          "artifacts": result.get("artifacts")}
                mapping[k] = {"mapped_to": "generic", "contract_desc": descs.get(k),
                              "note": "未识别契约字段名，按通用块回填"}
    return out, mapping


# --------------------------------------------------------------------------
# Markdown 报告
# --------------------------------------------------------------------------
def render_report(result):
    L = []
    L.append("# 统计分析与结果解读报告")
    L.append("")
    L.append("**case_id**: `%s` ｜ **状态**: %s ｜ **生成时间**: %s" %
             (result.get("case_id"), result.get("status"), result.get("generated_at")))
    L.append("")
    L.append("## 1. 摘要")
    L.append(result.get("summary") or "")
    L.append("")
    c = result.get("cleaning") or {}
    L.append("## 2. 数据来源与清洗")
    L.append("- 原始行数 **%s** → 去重后 **%s**（删除重复 %s 行：精确 %s，近重复 %s）" %
             (c.get("raw_rows"), c.get("rows_after_dedup"),
              (c.get("duplicates_removed") or {}).get("total_dropped"),
              (c.get("duplicates_removed") or {}).get("exact"),
              (c.get("duplicates_removed") or {}).get("near")))
    L.append("- 处理规则：")
    for r in c.get("rules_applied") or []:
        L.append("  - %s" % r)
    L.append("")
    L.append("| 字段 | 类型 | 单位 | n | 缺失 | 缺失率 | 缺失原因 | 异常值 |")
    L.append("|---|---|---|---:|---:|---:|---|---:|")
    for col in c.get("columns") or []:
        L.append("| %s | %s | %s | %d | %d | %.1f%% | %s | %d |" %
                 (col["name"], col["type"], col.get("unit") or "-", col.get("n_nonempty", 0),
                  col.get("n_missing", 0) * 100 / max(1, (c.get("rows_after_dedup") or 1)),
                  col.get("n_missing", 0), str(col.get("missing_reasons") or "{}"),
                  col.get("n_outliers", 0)))
    L.append("")
    if result.get("database_audit"):
        da = result["database_audit"]
        L.append("### SQLite 数据库核对")
        L.append("- %s" % da.get("note"))
        for t in da.get("tables") or []:
            L.append("- 表 `%s`（%s）：%s 行，%d 列；SQL: `%s`" %
                     (t.get("db_table"), t.get("db_file"), t.get("total_rows") or t.get("rows"),
                      len(t.get("columns") or []), t.get("sql_executed")))
        L.append("")
    L.append("## 3. 描述统计（口径：有效 n，缺失不计入；SD 为样本标准差 ddof=1）")
    L.append("")
    L.append("| 变量 | 单位 | n | 均值 | SD | 中位数 | Q1 | Q3 | IQR | 最小值 | 最大值 | 偏度 | 峰度 | 均值95%CI |")
    L.append("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|")
    for name, d in (result.get("descriptive_stats") or {}).items():
        if d.get("type") != "numeric":
            continue
        L.append("| %s | %s | %d | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | [%s, %s] |" %
                 (name, d.get("unit") or "-", d.get("n", 0), fnum(d.get("mean")), fnum(d.get("sd")),
                  fnum(d.get("median")), fnum(d.get("q1")), fnum(d.get("q3")), fnum(d.get("iqr")),
                  fnum(d.get("min")), fnum(d.get("max")), fnum(d.get("skewness"), 3),
                  fnum(d.get("kurtosis"), 3),
                  fnum((d.get("ci95_mean") or [None, None])[0]), fnum((d.get("ci95_mean") or [None, None])[1])))
    L.append("")
    # 分类频数
    cats = {k: v for k, v in (result.get("descriptive_stats") or {}).items()
            if v.get("type") == "categorical" and v.get("n_unique", 99) <= 12}
    if cats:
        L.append("### 分类变量频数")
        for k, v in cats.items():
            L.append("- **%s**（n=%d）：%s" % (k, v["n"], ", ".join("%s=%d" % (a, b) for a, b in v["frequencies"].items())))
        L.append("")
    L.append("## 4. 统计假设与检验选择")
    L.append("- 规则：%s" % "；".join("%s: %s" % (k, v) for k, v in ((result.get("assumptions") or {}).get("rule") or {}).items()))
    L.append("")
    L.append("| 结局变量 | 正态性（各组 p） | Levene p | 选用方法 | 统计量 | df | p | p_Holm | 效应量（95%CI） | 结论 |")
    L.append("|---|---|---|---|---|---:|---:|---:|---|---|")
    for x in result.get("inference") or []:
        nt = (x.get("assumptions") or {}).get("normality") or {}
        nps = ", ".join("%s:%s" % (k, fmt_p(v.get("p")) if isinstance(v, dict) else "NA") for k, v in nt.items())
        lv = (x.get("assumptions") or {}).get("levene") or {}
        eff = x.get("effect_size") or {}
        df = x.get("df", x.get("df1"))
        if x.get("df2") is not None and x.get("df1") is not None:
            df = "%s,%s" % (x.get("df1"), x.get("df2"))
        L.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s（%s） | %s |" %
                 (x["outcome"], nps, fmt_p(lv.get("p")), x.get("method"), fnum(x.get("statistic"), 3),
                  fnum(df, 2) if isinstance(df, float) else (df if df is not None else "NA"),
                  fmt_p(x.get("p")), fmt_p(x.get("p_holm")), eff.get("name"),
                  fmt_ci(eff.get("ci95")), x.get("conclusion")))
    L.append("")
    for x in result.get("inference") or []:
        L.append("### %s × %s" % (x["outcome"], x["group_col"]))
        L.append("- 各组描述：")
        for lv_i, dd in (x.get("desc") or {}).items():
            L.append("  - %s：n=%d，均值 %s（SD %s），中位数 %s（IQR %s–%s）" %
                     (lv_i, dd.get("n", 0), fnum(dd.get("mean")), fnum(dd.get("sd")),
                      fnum(dd.get("median")), fnum(dd.get("q1")), fnum(dd.get("q3"))))
        L.append("- 解读：%s" % x.get("interpretation"))
        L.append("- 结论：%s" % x.get("conclusion"))
        if x.get("posthoc"):
            ph = x["posthoc"]
            L.append("- 事后比较（%s）：" % ph.get("method"))
            for pr in (ph.get("pairs") or [])[:10]:
                L.append("  - %s vs %s：p_raw=%s，p_holm=%s" %
                         (pr.get("group_a"), pr.get("group_b"), fmt_p(pr.get("p", pr.get("p_raw"))),
                          fmt_p(pr.get("p_holm"))))
        if x.get("sensitivity_excluding_outliers"):
            se = x["sensitivity_excluding_outliers"]
            L.append("- 剔除异常值后的敏感性检验：%s" % json.dumps(se, ensure_ascii=False))
        L.append("")
    L.append("## 5. 多重比较校正")
    mc = result.get("multiple_comparison") or {}
    L.append("- 族：%s，m=%s；%s。%s" % (mc.get("family"), mc.get("m"), mc.get("correction"), mc.get("note")))
    L.append("")
    if result.get("correlations"):
        L.append("## 6. 相关分析（Pearson + Spearman）")
        L.append("| 变量对 | n | Pearson r | 95%CI | p | Spearman rho | p | 强度 |")
        L.append("|---|---:|---:|---|---:|---:|---:|---|")
        for cc in result["correlations"][:20]:
            L.append("| %s × %s | %d | %.4f | %s | %s | %.4f | %s | %s |" %
                     (cc["x"], cc["y"], cc["n"], cc["pearson_r"], fmt_ci(cc.get("pearson_ci95")),
                      fmt_p(cc["pearson_p"]), cc.get("spearman_rho") or float("nan"),
                      fmt_p(cc.get("spearman_p")), cc.get("magnitude")))
        L.append("")
    if result.get("regression") and result["regression"].get("ok"):
        rg = result["regression"]
        L.append("## 7. 多元线性回归（OLS）")
        L.append(regression_interpretation(rg))
        L.append("")
        L.append("| 项 | 系数 | SE | t | p | 95%CI |")
        L.append("|---|---:|---:|---:|---:|---|")
        for cf in rg["coefficients"]:
            L.append("| %s | %s | %s | %s | %s | [%s, %s] |" %
                     (cf["term"], fnum(cf["estimate"], 4), fnum(cf["se"], 4), fnum(cf["t"], 3),
                      fmt_p(cf["p"]), fnum(cf["ci95"][0], 4), fnum(cf["ci95"][1], 4)))
        L.append("")
    if result.get("categorical_association"):
        L.append("## 8. 分类变量关联")
        for ct in result["categorical_association"]:
            L.append("- %s × %s：χ²=%s，df=%s，p=%s，Cramér's V=%s（%s）；%s" %
                     (ct["x"], ct["y"], fnum(ct.get("statistic"), 3), ct.get("df"),
                      fmt_p(ct.get("p")), fnum(ct.get("cramers_v"), 3), ct.get("magnitude"),
                      ct.get("note")))
        L.append("")
    L.append("## 9. 结果解释与不确定性")
    L.append(result.get("interpretation") or "")
    L.append("")
    L.append("### 不确定性与人工确认项")
    for u in result.get("uncertainty") or []:
        L.append("- %s" % u)
    L.append("")
    L.append("## 10. 异常与处理记录")
    for a in result.get("anomalies") or []:
        L.append("- [%s] %s" % (a.get("type"), json.dumps({k: v for k, v in a.items() if k != "type"}, ensure_ascii=False)))
    L.append("")
    L.append("## 11. 可核验性")
    qc = (result.get("quality_checks") or {}).get("consistency_check") or {}
    L.append("- 一致性自检：%s（%s）；明细：%s" %
             ("通过" if qc.get("ok") else "未通过", qc.get("method"), qc.get("details")))
    L.append("- 环境：%s" % json.dumps(result.get("environment"), ensure_ascii=False))
    L.append("- 产物：%s" % json.dumps(result.get("artifacts"), ensure_ascii=False))
    L.append("")

    def _default(o):
        return jsonable(o)
    return "\n".join(L) + "\n" + json.dumps(
        {"note": "本报告由 analyze.py 自动生成；所有数字可由 cleaned 表与 stats_core.py 复算"},
        ensure_ascii=False) + "\n"


if __name__ == "__main__":
    main()
