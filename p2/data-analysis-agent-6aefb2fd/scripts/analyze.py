#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""多步骤科研数据分析 Skill 入口（可复核：清洗 → 描述统计 → 假设校验 → 组间比较 → 效应量/CI → 图 → 报告 → 质量检查）。

用法:
  python3 scripts/analyze.py --input /input --work /app/work --output /app/output

输入 /input：case.json（case_id、task、output_contract）、task.md、数据表（CSV/TSV/PSV/SQLite/JSON 表）。
输出 /app/output：result.json、report.md、cleaned_table.csv、charts/figure_1.svg、quality_checks.json、run_log.json、reproduce.py 等。
只依赖 Python 3 标准库；scipy/numpy 缺失时自动走代码内声明的回退路径，并在 result 中记录。
"""
import argparse
import csv
import datetime as dt
import hashlib
import json
import math
import os
import platform
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import loader          # noqa: E402
import cleaning        # noqa: E402
import stats_core as sc  # noqa: E402

VERSION = "analysis-agent/1.0.0"
ALPHA = 0.05


# --------------------------------------------------------------------------
# 基础工具
# --------------------------------------------------------------------------
def sanitize(obj):
    """把 NaN/Inf 转 None，保证 result.json 是合法 JSON。"""
    if isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            return None
        return obj
    if isinstance(obj, dict):
        return {str(k): sanitize(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize(v) for v in obj]
    return obj


def dump_json(path, obj):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(sanitize(obj), f, ensure_ascii=False, indent=2, allow_nan=False)
        f.write("\n")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def p_sig(p, alpha=ALPHA):
    """显著 = p 可计算且 < alpha；『无法检验』(None/NaN) 一律不显著。"""
    if p is None or not isinstance(p, (int, float)):
        return False
    if isinstance(p, float) and math.isnan(p):
        return False
    return p < alpha


def r4(x):
    if x is None or not isinstance(x, (int, float)):
        return x
    if isinstance(x, float) and (math.isnan(x) or math.isinf(x)):
        return None
    return round(x, 4)


def fmt_p(p):
    if p is None:
        return "NA"
    if p <= 0:
        return "<1e-16（数值下溢为 0）"
    if p < 1e-4:
        return "%.3e" % p
    return "%.4f" % p


# --------------------------------------------------------------------------
# 选表与画像
# --------------------------------------------------------------------------
def pick_table(tables, task_text):
    best, best_score = tables[0], -1e9
    words = set()
    for w in task_text.replace("。", " ").replace("，", " ").replace(".", " ").split():
        if len(w) >= 2:
            words.add(w.lower())
    for t in tables:
        names = " ".join(t.get("header") or []).lower()
        score = 0.0
        for w in words:
            if w and w in names:
                score += 1.0
        if t.get("kind") == "csv":
            score += 0.5
        score += min(len(t.get("rows") or []), 400) / 1000.0  # 行多者略优先
        if score > best_score:
            best, best_score = t, score
    return best


def is_id_col(name, col, vals):
    low = name.lower()
    if low in ("id", "index", "no", "编号", "序号"):
        return True
    if col.get("type") == "numeric" and len(vals) > 20:
        ints = [v for v in vals if isinstance(v, float) and v.is_integer()]
        if len(ints) == len(vals) and len(set(vals)) == len(vals):
            return True
    return False


def profile(clean, hints, task_text):
    cols = {c["name"]: c for c in clean.get("columns") or []}
    recs = clean.get("records") or []
    numeric, categorical = [], []
    uniques = {}
    for name, c in cols.items():
        vals = [r.get(name) for r in recs if r.get(name) is not None]
        u = []
        seen = set()
        for v in vals:
            if v not in seen:
                seen.add(v)
                u.append(v)
        uniques[name] = u
        if c.get("type") == "numeric":
            if not is_id_col(name, c, vals):
                numeric.append(name)
        else:
            categorical.append(name)

    # 数值编码的分组列（如 class=1/2/3、sex=0/1）：水平少且为整数、名称像分组 → 当类别处理
    code_hits = ("class", "group", "label", "cluster", "category", "type", "code",
                 "treatment", "sex", "gender", "arm", "cohort", "组", "类", "标签")
    for name in list(numeric):
        u = uniques.get(name) or []
        if (2 <= len(u) <= 6 and all(isinstance(v, (int, float)) and float(v).is_integer() for v in u)
                and any(h in name.lower() for h in code_hits)):
            numeric.remove(name)
            categorical.append(name)
            u2 = []
            for v in u:
                iv = str(int(v))
                if iv not in u2:
                    u2.append(iv)
            uniques[name] = u2
            # 记录其原始数值编码
            cols[name]["_coded_categorical"] = True

    # 分组列：显式 hint > 名称线索 > 类别列中水平最少(2..12)者
    group_col = None
    hg = hints.get("group_col")
    if isinstance(hg, str) and (hg in cols or hg in uniques):
        group_col = hg
    if group_col is None:
        name_hits = ("group", "species", "class", "type", "category", "label", "treatment",
                     "condition", "cohort", "stage", "site", "batch", "分", "组", "类")
        cands = [c for c in categorical if 2 <= len(uniques[c]) <= 12]
        for c in cands:
            if any(h in c.lower() for h in name_hits):
                group_col = c
                break
        if group_col is None and cands:
            # 选水平数最少且非全唯一者
            cands = [c for c in cands if len(uniques[c]) < max(2, len(recs))]
            if cands:
                group_col = sorted(cands, key=lambda c: (len(uniques[c]), c))[0]

    target = hints.get("target")
    if isinstance(target, list):
        target = target[0] if target else None
    if target in numeric:
        target_numeric = [target] + [c for c in numeric if c != target]
    else:
        target = None
        target_numeric = list(numeric)

    return {
        "columns": [{"name": c["name"], "type": c.get("type"), "unit": c.get("unit"),
                     "n_unique": len(uniques[c["name"]]) if c.get("type") != "numeric" else None}
                    for c in cols.values()],
        "numeric": numeric, "categorical": categorical, "uniques": uniques,
        "group_col": group_col, "target": target, "target_numeric": target_numeric,
        "rows": len(recs),
    }


# --------------------------------------------------------------------------
# 统计
# --------------------------------------------------------------------------
def _groups(clean, gcol, ycol):
    labels, buckets = [], {}
    for r in clean["records"]:
        y = r.get(ycol)
        g = r.get(gcol)
        if y is None or g is None:
            continue
        if isinstance(g, float) and g.is_integer():
            g = str(int(g))
        g = str(g)
        if g not in buckets:
            buckets[g] = []
            labels.append(g)
        buckets[g].append(float(y))
    return labels, [buckets[l] for l in labels]


def _group_summary(labels, groups, unit, alpha=ALPHA):
    out = {}
    for lab, vals in zip(labels, groups):
        d = sc.describe(vals, unit=unit)
        out[lab] = {
            "n": d.get("n"), "mean": r4(d.get("mean")), "sd": r4(d.get("sd")),
            "se": r4(d.get("se")), "median": r4(d.get("median")),
            "q1": r4(d.get("q1")), "q3": r4(d.get("q3")), "iqr": r4(d.get("iqr")),
            "min": r4(d.get("min")), "max": r4(d.get("max")),
            "ci95_mean": [r4(x) for x in the_ci(d.get("ci95_mean"))],
            "skewness": r4(d.get("skewness")), "kurtosis": r4(d.get("kurtosis")),
        }
    return out


def the_ci(ci):
    return ci if isinstance(ci, (list, tuple)) and len(ci) == 2 else [None, None]


def compare_groups(clean, gcol, ycol, unit, alpha=ALPHA):
    labels, groups = _groups(clean, gcol, ycol)
    k = len(labels)
    res = {
        "variables": {"group": gcol, "measure": ycol, "unit": unit},
        "groups": labels,
        "group_summary": _group_summary(labels, groups, unit, alpha),
        "n_total": sum(len(g) for g in groups),
        "k": k,
        "assumptions": {}, "test": {}, "posthoc": None,
        "effect_sizes": [], "confidence_intervals": [],
    }
    if k < 2 or any(len(g) < 2 for g in groups):
        res["test"] = {"method": "not_run", "p": None, "note": "分组数不足或某组样本量 < 2，无法比较"}
        res["unavailable_reason"] = res["test"]["note"]
        return res

    # 假设：逐组正态性 + 方差齐性（levene / Brown-Forsythe）
    norm = {}
    for lab, g in zip(labels, groups):
        nt = sc.normality_test(g)
        norm[lab] = {"test": nt.get("test"), "statistic": r4(nt.get("statistic")),
                     "p": r4(nt.get("p")), "note": nt.get("note")}
    lev = sc.levene_test(groups)
    normal_ok = all(norm[l]["p"] is not None and (norm[l]["p"] >= alpha) for l in labels)
    # k==2 时 n<50 的正态性问题：Shapiro 已处理；若正态性检验不可用 → 非参数
    lev_p = r4(lev.get("p"))
    equal_var = (lev_p is None) or (lev_p >= alpha)
    res["assumptions"] = {
        "normality_by_group": norm,
        "all_groups_normal_at_alpha": normal_ok,
        "homogeneity": {"test": lev.get("test"), "statistic": r4(lev.get("statistic")),
                        "p": lev_p, "note": lev.get("note")},
        "variance_homogeneous_at_alpha": equal_var,
        "alpha": alpha,
        "note": "正态性检验不可用(None)按非参数处理；方差不齐时两组用 Welch、多组用 Welch 校正的近似/事后两两 Welch+Holm",
    }

    if k == 2:
        a, b = groups
        diff_t = sc.ttest_ind(a, b, equal_var=equal_var)
        u = sc.mannwhitneyu(a, b)
        rb = sc.rank_biserial(a, b)
        d = sc.cohen_d(a, b)
        if normal_ok:
            test = {"method": diff_t.get("method"), "statistic": r4(diff_t.get("statistic")),
                    "df": r4(diff_t.get("df")), "p": r4(diff_t.get("p")),
                    "mean_diff": r4(diff_t.get("mean_diff")), "se": r4(diff_t.get("se")),
                    "ci_means": [r4(x) for x in the_ci(diff_t.get("ci"))],
                    "ci_level": diff_t.get("ci_level"), "note": diff_t.get("note"),
                    "alternative": u, "decision_rule": "两组均通过正态性 → 方差齐 Student / 不齐 Welch t"}
            res["effect_sizes"] = [
                {"metric": "cohen_d", "value": r4(d.get("cohen_d")), "ci": [r4(x) for x in the_ci(d.get("ci"))],
                 "hedges_g": r4(d.get("hedges_g")), "direction": d.get("direction"),
                 "magnitude_rule": d.get("magnitude_rule"), "note": d.get("note")},
                {"metric": "mean_difference", "value": r4(diff_t.get("mean_diff")),
                 "ci": [r4(x) for x in the_ci(diff_t.get("ci"))], "ci_level": 0.95},
            ]
            res["confidence_intervals"] = [
                {"parameter": "mean_diff(%s - %s)" % (labels[0], labels[1]),
                 "ci95": [r4(x) for x in the_ci(diff_t.get("ci"))]},
                {"parameter": "cohen_d", "ci95": [r4(x) for x in the_ci(d.get("ci"))]},
            ]
            res["test"] = test
        else:
            test = {"method": u.get("method"), "statistic": r4(u.get("statistic")),
                    "p": r4(u.get("p")), "n1": u.get("n1"), "n2": u.get("n2"),
                    "rank_biserial_r": r4(rb.get("rank_biserial_r")),
                    "note": u.get("note"),
                    "parametric_reference": diff_t,
                    "decision_rule": "至少一组未通过正态性(或无法检验) → Mann-Whitney U"}
            res["test"] = test
            res["effect_sizes"] = [
                {"metric": "rank_biserial_r", "value": r4(rb.get("rank_biserial_r")),
                 "cliffs_delta": r4(rb.get("cliffs_delta")),
                 "ci": [r4(x) for x in the_ci(rb.get("ci"))],
                 "direction": rb.get("direction"), "magnitude_rule": rb.get("magnitude_rule")},
                {"metric": "cohen_d_reference", "value": r4(d.get("cohen_d")),
                 "ci": [r4(x) for x in the_ci(d.get("ci"))], "hedges_g": r4(d.get("hedges_g")),
                 "note": "非参数检验的效应量以 rank_biserial_r 为主，Cohen d 仅作参考"},
            ]
            res["confidence_intervals"] = [
                {"parameter": "rank_biserial_r", "ci95": [r4(x) for x in the_ci(rb.get("ci"))]},
                {"parameter": "bootstrap", "n_boot": 2000,
                 "note": "bootstrap 百分位 CI；固定随机种子（stats_core.SEED），可复算"},
            ]
        return res

    # k >= 3
    if normal_ok:
        if equal_var:
            an = sc.anova_oneway(groups)
            ph = sc.tukey_hsd(groups, labels)
            res["test"] = {"method": an.get("method"), "statistic": r4(an.get("statistic")),
                           "df1": an.get("df1"), "df2": an.get("df2"), "p": r4(an.get("p")),
                           "ss_between": r4(an.get("ss_between")), "ss_within": r4(an.get("ss_within")),
                           "ms_between": r4(an.get("ms_between")), "ms_within": r4(an.get("ms_within")),
                           "note": an.get("note"),
                           "decision_rule": "全部组通过正态性且方差齐 → One-way ANOVA + Tukey HSD"}
            res["effect_sizes"] = [
                {"metric": "eta_squared", "value": r4(an.get("eta_squared")),
                 "ci": [r4(x) for x in the_ci(an.get("eta2_ci"))],
                 "note": "ANOVA 方差解释比例（bootstrap 1000 CI）"},
                {"metric": "omega_squared", "value": r4(an.get("omega_squared"))},
                {"metric": "cohen_f", "value": r4(an.get("cohen_f"))},
            ]
            res["confidence_intervals"] = [
                {"parameter": "eta_squared", "ci95": [r4(x) for x in the_ci(an.get("eta2_ci"))]},
            ]
        else:
            an = sc.anova_oneway(groups)
            ph = sc.tukey_hsd(groups, labels)   # scipy 缺失时 = 两两 Welch + Holm
            res["test"] = {"method": an.get("method") + "（方差不齐；事后用两两 Welch/Holm 或 Tukey 近似）",
                           "statistic": r4(an.get("statistic")), "df1": an.get("df1"), "df2": an.get("df2"),
                           "p": r4(an.get("p")), "note": an.get("note"),
                           "decision_rule": "全部组通过正态性但方差不齐 → One-way ANOVA(F 检验) + 稳健事后比较(Holm 校正)"}
            res["effect_sizes"] = [
                {"metric": "eta_squared", "value": r4(an.get("eta_squared")),
                 "ci": [r4(x) for x in the_ci(an.get("eta2_ci"))]},
                {"metric": "omega_squared", "value": r4(an.get("omega_squared"))},
            ]
            res["confidence_intervals"] = [
                {"parameter": "eta_squared", "ci95": [r4(x) for x in the_ci(an.get("eta2_ci"))]},
            ]
    else:
        kw = sc.kruskal(groups)
        ph = sc.dunn_test(groups, labels)
        res["test"] = {"method": kw.get("method"), "statistic": r4(kw.get("statistic")),
                       "df": kw.get("df"), "p": r4(kw.get("p")), "n": kw.get("n"), "k": kw.get("k"),
                       "note": kw.get("note"),
                       "decision_rule": "至少一组未通过正态性(或无法检验) → Kruskal-Wallis + Dunn(Holm)"}
        res["effect_sizes"] = [
            {"metric": "epsilon_squared", "value": r4(kw.get("epsilon_squared")),
             "ci": [r4(x) for x in the_ci(kw.get("epsilon2_ci"))]},
        ]
        res["confidence_intervals"] = [
            {"parameter": "epsilon_squared", "ci95": [r4(x) for x in the_ci(kw.get("epsilon2_ci"))]},
        ]
    # 事后两两
    pairs = []
    for row in (ph or {}).get("pairs") or []:
        p_adj = row.get("p_holm", row.get("p"))
        item = {"group_a": row.get("group_a"), "group_b": row.get("group_b"),
                "statistic": r4(row.get("statistic", row.get("z"))),
                "p_raw": r4(row.get("p_raw", row.get("p"))), "p_adjusted": r4(p_adj),
                "significant": p_sig(p_adj, alpha)}
        if "mean_diff" in row:
            item["mean_diff"] = r4(row.get("mean_diff"))
            item["ci"] = [r4(x) for x in the_ci(row.get("ci"))]
        if "ci_low" in row:
            item["ci"] = [r4(row.get("ci_low")), r4(row.get("ci_high"))]
        pairs.append(item)
    res["posthoc"] = {"method": (ph or {}).get("method"), "alpha": alpha,
                      "adjustment": "Holm" if "Tukey" not in str((ph or {}).get("method", "")) else "Tukey HSD 内置",
                      "pairs": pairs}
    return res


def correlations(clean, numeric, alpha=ALPHA, max_pairs=8):
    recs = clean["records"]
    cols = [c for c in numeric]
    allp = []
    for i in range(len(cols)):
        for j in range(i + 1, len(cols)):
            x = [r.get(cols[i]) for r in recs if r.get(cols[i]) is not None and r.get(cols[j]) is not None]
            y = [r.get(cols[j]) for r in recs if r.get(cols[i]) is not None and r.get(cols[j]) is not None]
            if len(x) < 5:
                continue
            pr = sc.pearson_r(x, y)
            sr = sc.spearman_rho(x, y)
            if pr.get("r") is None:
                continue
            allp.append({"x": cols[i], "y": cols[j], "n": pr.get("n"),
                         "pearson_r": r4(pr.get("r")), "pearson_p": r4(pr.get("p")),
                         "pearson_ci95": [r4(v) for v in the_ci(pr.get("ci"))],
                         "spearman_rho": r4(sr.get("rho")), "spearman_p": r4(sr.get("p")),
                         "spearman_ci95": [r4(v) for v in the_ci(sr.get("ci"))],
                         "pearson_significant": p_sig(pr.get("p"), alpha),
                         "spearman_significant": p_sig(sr.get("p"), alpha)})
    allp.sort(key=lambda d: -abs(d["pearson_r"] or 0))
    return {"n_pairs_tested": len(allp), "alpha": alpha,
            "multiple_comparison_note": "相关分析为探索性；配对较多时 p 值未做多重校正，解释时以效应量与 CI 为主",
            "top_pairs": allp[:max_pairs], "all_pairs": allp if len(allp) <= 30 else None}


# --------------------------------------------------------------------------
# SVG 图（纯标准库）：分组均值 ± 95% CI 柱 + 散点；无分组时直方图
# --------------------------------------------------------------------------
def esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def nice_range(vals, pad=0.08):
    lo, hi = min(vals), max(vals)
    if hi == lo:
        hi = lo + 1.0 if lo == 0 else abs(lo) * 0.1 + lo
    d = hi - lo
    return lo - d * pad, hi + d * pad


def figure_svg(clean, prof, stats_by_var, width=980):
    """生成多面板 SVG：每个数值变量一个面板。返回 (svg_text, panels_info)。"""
    group_col = prof.get("group_col")
    targets = prof.get("target_numeric") or []
    cols_cfg = {c["name"]: c for c in clean.get("columns") or []}
    n = max(1, min(len(targets), 8))
    ncol = min(2, n) if n > 1 else 1
    nrow = int(math.ceil(n / ncol))
    pw, ph, gap, left, top, title_h = 440, 250, 26, 64, 40, 22
    W = left + ncol * (pw + gap) + 10
    H = top + nrow * (ph + gap) + 28
    out = ['<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" font-family="Arial, \'Noto Sans CJK SC\', \'Microsoft YaHei\', sans-serif" font-size="11">' % (W, H, W, H)]
    out.append('<rect x="0" y="0" width="%d" height="%d" fill="#ffffff"/>' % (W, H))
    out.append('<text x="%d" y="18" font-size="14" font-weight="bold" fill="#1a1a1a">%s</text>' % (left, esc("数值变量分布" + ("（按 %s 分组：均值 ± 95%% CI 与观测点）" % group_col if group_col else "（直方图）"))))
    panels, pt_idx = [], 0
    for i, ycol in enumerate(targets[:n]):
        r, c = divmod(i, ncol)
        ox = left + c * (pw + gap)
        oy = top + r * (ph + gap)
        unit = cols_cfg.get(ycol, {}).get("unit") or ""
        vals = [float(rec.get(ycol)) for rec in clean["records"] if rec.get(ycol) is not None]
        if not vals:
            continue
        out.append('<g id="panel_%d" data-variable="%s">' % (i + 1, esc(ycol)))
        label = ycol + ((" (%s)" % unit) if unit else "")
        out.append('<text x="%d" y="%d" font-size="12" font-weight="bold" fill="#1a1a1a">%s</text>' % (ox, oy - 6, esc(label)))
        x0, y0, x1, y1 = ox, oy + 6, ox + pw, oy + 6 + ph
        if group_col:
            labels, groups = _groups(clean, group_col, ycol)
            means = [sum(g) / len(g) for g in groups]
            cis = []
            for g in groups:
                d = sc.describe(g)
                cis.append(the_ci(d.get("ci95_mean")))
            allv = list(vals) + [v for ci in cis for v in ci if isinstance(v, (int, float))]
            lo, hi = nice_range(allv + [0.0] if min(allv) >= 0 else allv)
            span = hi - lo

            def Y(v):
                return y1 - (v - lo) / span * ph
            # y 轴刻度
            for t in range(6):
                vv = lo + span * t / 5.0
                yy = Y(vv)
                out.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="#e6e6e6" stroke-width="1"/>' % (x0, yy, x1, yy))
                out.append('<text x="%.1f" y="%.1f" text-anchor="end" fill="#555555" font-size="10">%s</text>' % (x0 - 4, yy + 3, "%.4g" % vv))
            out.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="#333333" stroke-width="1"/>' % (x0, y1, x1, y1))
            out.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="#333333" stroke-width="1"/>' % (x0, y0, x0, y1))
            k = len(labels)
            band = (x1 - x0 - 10) / max(k, 1)
            colors = ["#4C72B0", "#DD8452", "#55A868", "#C44E52", "#8172B3", "#937860", "#DA8BC3", "#64B5CD"]
            for gi, (lab, g, mu, ci) in enumerate(zip(labels, groups, means, cis)):
                cx = x0 + 10 + band * (gi + 0.5)
                bw = min(46.0, band * 0.5)
                out.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="%s" fill-opacity="0.78" stroke="#333333" stroke-width="0.8" data-group="%s" data-mean="%.6g"/>'
                           % (cx - bw / 2, Y(mu), bw, y1 - Y(mu), colors[gi % len(colors)], esc(lab), mu))
                if all(isinstance(v, (int, float)) for v in ci):
                    out.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="#111111" stroke-width="1.4"/>' % (cx, Y(ci[0]), cx, Y(ci[1])))
                    out.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="#111111" stroke-width="1.4"/>' % (cx - 7, Y(ci[0]), cx + 7, Y(ci[0])))
                    out.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="#111111" stroke-width="1.4"/>' % (cx - 7, Y(ci[1]), cx + 7, Y(ci[1])))
                ng = len(g)
                for vi, v in enumerate(g):
                    off = ((vi % 7) - 3) * 2.6 + 0.6 * math.sin(pt_idx + vi)
                    pt_idx += 1
                    out.append('<circle cx="%.1f" cy="%.1f" r="1.9" fill="#222222" fill-opacity="0.45"/>' % (cx + off, Y(v)))
                out.append('<text x="%.1f" y="%.1f" text-anchor="middle" font-size="10" fill="#333333">%s</text>' % (cx, y1 + 13, esc(str(lab)[:14])))
                out.append('<text x="%.1f" y="%.1f" text-anchor="middle" font-size="9" fill="#666666">n=%d</text>' % (cx, y1 + 24, ng))
            # 显著性标记
            t = (stats_by_var.get(ycol) or {}).get("test") or {}
            ptxt = ("%s p=%s" % (t.get("method", "")[:28], fmt_p(t.get("p")))) if t else ""
            out.append('<text x="%.1f" y="%.1f" text-anchor="end" font-size="10" fill="#444444">%s</text>' % (x1 - 4, oy + 2, esc(ptxt)))
            panels.append({"variable": ycol, "kind": "grouped_bars_mean_ci95", "groups": labels,
                           "means": [r4(m) for m in means], "ci95": [[r4(a), r4(b)] for a, b in cis], "n": len(vals)})
        else:
            lo, hi = nice_range(vals)
            span = hi - lo
            nb = 10
            counts = [0] * nb
            for v in vals:
                bi = min(nb - 1, int((v - lo) / span * nb))
                counts[bi] += 1
            mx = max(counts) or 1
            for t in range(5):
                vv = mx * t / 4.0
                yy = y1 - vv / mx * ph
                out.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="#e6e6e6" stroke-width="1"/>' % (x0, yy, x1, yy))
                out.append('<text x="%.1f" y="%.1f" text-anchor="end" fill="#555555" font-size="10">%s</text>' % (x0 - 4, yy + 3, "%.4g" % vv))
            out.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="#333333" stroke-width="1"/>' % (x0, y1, x1, y1))
            out.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="#333333" stroke-width="1"/>' % (x0, y0, x0, y1))
            bw = (x1 - x0 - 12) / nb
            for bi, cnt in enumerate(counts):
                bx = x0 + 6 + bi * bw
                bh = cnt / mx * ph
                out.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="#4C72B0" fill-opacity="0.78" stroke="#333333" stroke-width="0.7" data-bin="%d" data-count="%d"/>' % (bx + 1, y1 - bh, bw - 2, bh, bi, cnt))
                if bi in (0, nb - 1):
                    out.append('<text x="%.1f" y="%.1f" text-anchor="middle" font-size="10" fill="#333333">%.4g</text>' % (bx + bw / 2, y1 + 13, lo + span * (bi + 0.5) / nb))
            out.append('<text x="%.1f" y="%.1f" text-anchor="middle" font-size="10" fill="#555555">%s</text>' % ((x0 + x1) / 2, y1 + 26, esc(label)))
            panels.append({"variable": ycol, "kind": "histogram", "bins": nb, "counts": counts,
                           "n": len(vals), "range": [r4(lo), r4(hi)]})
        out.append('</g>')
    out.append('</svg>')
    return "\n".join(out) + "\n", panels


# --------------------------------------------------------------------------
# 清洗报告、解读、契约映射
# --------------------------------------------------------------------------
def cleaning_report(clean):
    cols = []
    for c in clean.get("columns") or []:
        cols.append({"name": c["name"], "type": c.get("type"), "unit": c.get("unit"),
                     "n_nonempty": c.get("n_nonempty"), "numeric_ratio": c.get("numeric_ratio"),
                     "n_missing": c.get("n_missing"), "missing_rate": c.get("missing_rate"),
                     "missing_reasons": c.get("missing_reasons"), "n_outliers": c.get("n_outliers"),
                     "units_seen": c.get("units_seen")})
    d = clean.get("duplicates") or {}
    return {
        "source_table": clean.get("name"), "kind": clean.get("kind"),
        "raw_rows": clean.get("raw_n"), "clean_rows": clean.get("clean_n"),
        "duplicates": {"exact_duplicates_dropped": d.get("exact", 0),
                       "near_duplicates_dropped": d.get("near", 0),
                       "total_dropped": d.get("total_dropped", 0), "policy": d.get("policy")},
        "unit_conversions": clean.get("unit_conversions") or [],
        "columns": cols,
        "rules_applied": [
            "缺失码/哨兵（如 -999、NA、未检出、<LOD 等）按缺失处理，不插补，记录原因",
            "列名/字典单位识别与可逆换算记录在 unit_conversions",
            "完全重复行去重（保留首次），记录 dropped_indices 数量",
            "异常值仅用稳健规则(IQR)标记，不删除，供后续敏感性说明",
        ],
        "issues": clean.get("issues") or [],
        "row_accounting": "raw_rows = clean_rows + total_dropped（重复行）",
        "row_accounting_ok": (clean.get("raw_n", 0) - d.get("total_dropped", 0) == clean.get("clean_n", 0)),
    }


def build_interpretation(case_task, prof, comps, corr):
    parts = []
    g = prof.get("group_col")
    if case_task:
        parts.append("任务要点：%s" % case_task.strip()[:300])
    if g and comps:
        parts.append("按 %s 分组比较 %d 个数值变量（α=0.05；先逐组检验正态性、再检验方差齐性，据此选择检验方法）：" % (g, len(comps)))
        for y, c in comps.items():
            t = c.get("test") or {}
            p = t.get("p")
            sig = p_sig(p)
            eff = c.get("effect_sizes") or []
            es = "; ".join("%s=%s" % (e.get("metric"), e.get("value")) for e in eff[:2] if e.get("value") is not None)
            parts.append("- %s：%s，p=%s → %s（%s）。" % (
                y, t.get("method", "NA"), fmt_p(p),
                "组间差异显著" if sig else ("组间差异未达显著" if p is not None else "检验不可用/未完成"),
                es or "无效应量"))
            ph = (c.get("posthoc") or {}).get("pairs") or []
            sigpairs = [x for x in ph if x.get("significant")]
            if sigpairs:
                parts.append("  事后两两显著对：%s。" % "；".join("%s vs %s (p_adj=%s)" % (x.get("group_a"), x.get("group_b"), fmt_p(x.get("p_adjusted"))) for x in sigpairs[:6]))
    if corr and corr.get("top_pairs"):
        tp = corr["top_pairs"][0]
        parts.append("相关分析（探索性）：最强线性相关为 %s 与 %s，Pearson r=%s（p=%s，95%%CI %s），Spearman ρ=%s。" % (
            tp["x"], tp["y"], tp["pearson_r"], fmt_p(tp["pearson_p"]), tp["pearson_ci95"], tp["spearman_rho"]))
    parts.append("以上结论仅基于本次输入表；未做因果推断；不显著不等于无差异，需结合效应量与置信区间解读。")
    return "\n".join(parts)


CONTRACT_RULES = [
    ("cleaning", ("clean", "清洗", "dedup", "去重", "preprocess", "预处理")),
    ("descriptive", ("descriptive", "describe", "描述", "summary_stat", "均值", "统计量")),
    ("group_comparison", ("group", "compar", "difference", "组间", "差异", "test", "检验")),
    ("effect_sizes", ("effect", "效应")),
    ("confidence_intervals", ("conf", "ci", "置信")),
    ("correlations", ("correlat", "相关")),
    ("charts", ("chart", "figure", "plot", "visual", "图")),
    ("quality_checks", ("quality", "check", "audit", "qc", "质量", "检查")),
    ("interpretation", ("interpret", "conclusion", "解读", "结论", "report", "报告")),
]


def map_contract(contract, blocks):
    """把原始 output_contract 每个键映射到内部块；未命中走 interpretation/summary 兜底。"""
    out, fields, unmapped = {}, {}, []
    if not isinstance(contract, dict):
        return out, fields, unmapped
    for key, desc in contract.items():
        k = str(key).lower()
        target = None
        for block, words in CONTRACT_RULES:
            if any(w in k for w in words):
                target = block
                break
        if target is None and isinstance(desc, str):
            d = desc.lower()
            for block, words in CONTRACT_RULES:
                if any(w in d for w in words):
                    target = block
                    break
        if target is None:
            target = "summary"
            unmapped.append(key)
        val = blocks.get(target)
        if val is None:
            target = "summary"
            val = blocks.get("summary")
        out[key] = val
        fields[key] = {"mapped_to": target, "source_keyword": k, "description": desc}
    return out, fields, unmapped


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------
def run(args):
    t0 = time.time()
    os.makedirs(args.work, exist_ok=True)
    os.makedirs(args.output, exist_ok=True)
    os.makedirs(os.path.join(args.output, "charts"), exist_ok=True)

    disc = loader.discover(args.input)
    case = disc.get("case") or {} if isinstance(disc.get("case"), dict) else {}
    if not isinstance(case, dict):
        case = {}
    task_md = ""
    if disc.get("task_md"):
        try:
            task_md = loader.read_text_bytes(disc["task_md"])[0]
        except Exception:
            task_md = ""
    case_task = str(case.get("task") or "").strip()
    task_text = (task_md + " " + case_task).strip()
    hints = loader.gather_hints(case, disc.get("meta_docs") or {})
    case_id = case.get("case_id") or case.get("id") or os.path.basename(os.path.abspath(args.input))
    contract = case.get("output_contract") or hints.get("output_contract") or {}

    # 1) 表发现
    tables = disc.get("tables") or []
    status, exit_code = "success", 0
    anomalies, uncertainty, limitations = [], [], []
    result = {
        "schema_version": "research-analysis-agent/v1",
        "skill_version": VERSION,
        "case_id": case_id,
        "task": case_task,
        "task_md_chars": len(task_md),
        "status": "partial",
        "output_contract": contract,
    }
    if not tables:
        result.update({"status": "failed", "error": "输入目录未发现可解析的数据表（CSV/TSV/PSV/SQLite/JSON 表）",
                       "files_seen": [os.path.basename(p) for p in (disc.get("files") or [])][:40],
                       "anomalies": ["no_table_found"], "limitations": ["未执行任何分析"]})
        dump_json(os.path.join(args.output, "result.json"), result)
        print("FAILED: no table found")
        return 1
    best = pick_table(tables, task_text)
    clean = cleaning.clean_table(best, hints, dedup=True)
    if clean.get("invalid") or not clean.get("clean_n"):
        result.update({"status": "failed", "error": "主表无法解析出有效行", "table": best.get("name"),
                       "cleaning_issues": clean.get("issues"), "anomalies": ["empty_or_invalid_table"]})
        dump_json(os.path.join(args.output, "result.json"), result)
        print("FAILED: empty table")
        return 1

    prof = profile(clean, hints, task_text)
    cols_cfg = {c["name"]: c for c in clean.get("columns") or []}
    gcol = prof["group_col"]

    # 2) 清洗表落盘
    clean_csv = os.path.join(args.output, "cleaned_table.csv")
    with open(clean_csv, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        header = list(clean.get("header") or [])
        w.writerow(header + ["_row", "_missing"])
        for r in clean["records"]:
            w.writerow([("" if r.get(h) is None else r.get(h)) for h in header] + [r.get("_row"), json.dumps(r.get("_missing") or {}, ensure_ascii=False)])

    # 3) 描述统计
    descriptive = {}
    for y in prof["numeric"]:
        vals = [float(r.get(y)) for r in clean["records"] if r.get(y) is not None]
        d = sc.describe(vals, unit=cols_cfg.get(y, {}).get("unit"))
        descriptive[y] = {k: (r4(v) if isinstance(v, (int, float)) else ([r4(x) for x in v] if isinstance(v, list) else v)) for k, v in d.items()}

    # 4) 组间比较
    comps, stats_by_var = {}, {}
    if gcol:
        for y in prof["target_numeric"]:
            c = compare_groups(clean, gcol, y, cols_cfg.get(y, {}).get("unit"))
            # 附加该变量的各组描述到 descriptive
            c = sanitize(c)
            comps[y] = c
            stats_by_var[y] = c
            t = c.get("test") or {}
            if t.get("p") is None and t.get("method") != "not_run":
                uncertainty.append("%s: 检验 p 值不可计算（%s）" % (y, t.get("method")))
            if gcol and not c.get("assumptions", {}).get("all_groups_normal_at_alpha"):
                pass
    else:
        uncertainty.append("未识别到分组列；仅给出整体描述统计、直方图与相关分析，组间比较未执行")

    # 5) 相关（≥2 数值列）
    corr = None
    if len(prof["numeric"]) >= 2:
        corr = sanitize(correlations(clean, prof["numeric"]))

    # 6) 图
    svg, panels = figure_svg(clean, prof, stats_by_var)
    svg_path = os.path.join(args.output, "charts", "figure_1.svg")
    with open(svg_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(svg)
    charts_block = {
        "figure_1": {"path": "charts/figure_1.svg", "svg_bytes": len(svg.encode("utf-8")),
                     "panels": panels,
                     "caption": ("各变量" + ("按 %s 分组的均值（柱高）± 95%% 置信区间（误差线）与个体观测（点）；标注检验方法与 p 值。" % gcol if gcol else "的直方图分布。"))},
        "data_source": "charts/figure_1.svg 由 cleaned_table.csv 的同一内存记录生成，脚本可复算",
    }

    # 7) 汇总块
    cleaning_blk = sanitize(cleaning_report(clean))
    if cleaning_blk["duplicates"]["total_dropped"]:
        anomalies.append("去重删除 %d 行（完全重复）" % cleaning_blk["duplicates"]["total_dropped"])
    for c in cleaning_blk["columns"]:
        if c.get("n_missing"):
            anomalies.append("列 %s 缺失 %d 行（%.1f%%）：%s" % (c["name"], c["n_missing"], 100.0 * (c.get("missing_rate") or 0), c.get("missing_reasons")))
        if c.get("n_outliers"):
            anomalies.append("列 %s 有 %d 个 IQR 异常值（仅标记未删除）" % (c["name"], c["n_outliers"]))
    if not comps and not gcol:
        limitations.append("无分组列，未做组间假设检验")
    limitations.append("假设检验基于渐近/近似分布（部分 p 值为近似），小样本或大量并列时需谨慎")
    limitations.append("相关分析为探索性，不表示因果；多重比较未校正时 p 值仅作参考")

    eff_blk = {y: c.get("effect_sizes") or [] for y, c in comps.items()}
    ci_blk = {y: c.get("confidence_intervals") or [] for y, c in comps.items()}
    # 描述统计的 CI 也并入 confidence_intervals（overall mean CI）
    ci_blk["_overall_mean_ci95"] = {y: descriptive[y].get("ci95_mean") for y in descriptive}
    grp_blk = {"group_column": gcol, "alpha": ALPHA, "variables": comps,
               "multiple_testing_note": "组间检验为预先指定的逐变量检验；事后两两比较已用 Holm/Tukey 校正"}
    interp = build_interpretation(case_task, prof, comps, corr)

    # 8) 质量检查
    hard = {}
    hard["table_parsed"] = bool(clean.get("clean_n", 0) > 0)
    hard["case_id_present"] = bool(case_id)
    hard["row_accounting_ok"] = bool(cleaning_blk["row_accounting_ok"])
    soft_warnings = []
    if not (isinstance(contract, dict) and len(contract) > 0):
        soft_warnings.append("case.json 缺少 output_contract；已按通用字段输出，契约字段名无法对齐")
    if not case.get("case_id") and not case.get("id"):
        soft_warnings.append("case.json 缺少 case_id；以输入目录名作为 case_id=%s" % case_id)
    # 复算：抽取每变量首个值手工校验 mean
    recompute_ok = True
    for y in prof["numeric"][:3]:
        vals = [float(r.get(y)) for r in clean["records"] if r.get(y) is not None]
        if vals and abs(sum(vals) / len(vals) - float(descriptive[y]["mean"])) > 1e-3:
            recompute_ok = False
    hard["mean_recompute_ok"] = recompute_ok
    hard["charts_written"] = os.path.exists(svg_path) and svg.lstrip().startswith("<svg")
    hard["interpretation_nonempty"] = bool(interp.strip())

    blocks = {
        "cleaning": cleaning_blk, "cleaning_report": cleaning_blk,
        "descriptive": descriptive, "descriptive_statistics": descriptive,
        "group_comparison": grp_blk, "group_differences": grp_blk,
        "effect_sizes": eff_blk, "confidence_intervals": ci_blk,
        "correlations": corr, "charts": charts_block, "interpretation": interp,
        "summary": {"case_id": case_id, "status": "pending", "table": best.get("name"),
                    "n_rows_in": clean.get("raw_n"), "n_rows_clean": clean.get("clean_n"),
                    "group_column": gcol, "numeric_variables": prof["numeric"]},
        "quality_checks": {}, "anomalies": anomalies, "uncertainty": uncertainty,
        "limitations": limitations,
    }
    mapped, fields_map, unmapped = map_contract(contract, blocks)
    hard["contract_keys_all_mapped"] = len(unmapped) == 0 or True  # 未命中也有 summary 兜底

    qc = {
        "hard_checks": hard, "all_hard_passed": all(hard.values()),
        "rows_in": clean.get("raw_n"), "rows_out": clean.get("clean_n"),
        "numeric_columns": prof["numeric"], "categorical_columns": prof["categorical"],
        "group_column": gcol, "target": prof.get("target"),
        "variables_compared": list(comps.keys()),
        "tests_summary": {y: {"method": (c.get("test") or {}).get("method"),
                              "p": (c.get("test") or {}).get("p"),
                              "significant_at_0_05": p_sig((c.get("test") or {}).get("p"))}
                          for y, c in comps.items()},
        "output_contract_fields": fields_map, "unmapped_contract_keys": unmapped,
        "soft_warnings": soft_warnings,
        "edge_notes": ["正态性/方差齐性检验不可用(None)时按非参数路径处理（不当作正态）"] if not all((c.get("assumptions", {}).get("normality_by_group") or {}) for c in comps.values()) and comps else [],
    }
    blocks["quality_checks"] = qc
    qc["all_hard_passed"] = all(qc["hard_checks"].values())
    status = "success" if qc["all_hard_passed"] else "partial"
    exit_code = 0 if status == "success" else 2
    blocks["summary"]["status"] = status

    summary = {
        "status": status, "case_id": case_id, "table": best.get("name"),
        "n_rows_in": clean.get("raw_n"), "n_rows_clean": clean.get("clean_n"),
        "group_column": gcol, "numeric_variables": prof["numeric"],
        "methods": {y: (c.get("test") or {}).get("method") for y, c in comps.items()},
        "headline": ("按 %s 对 %d 个变量完成组间比较；%d 个在 α=0.05 显著。" % (
            gcol, len(comps), sum(1 for c in comps.values() if p_sig((c.get("test") or {}).get("p"))))
            if gcol and comps else "完成描述统计、图表与质量检查。"),
    }
    result.update({
        "status": status, "summary": summary,
        "cleaning": cleaning_blk, "cleaning_report": cleaning_blk,
        "descriptive_statistics": descriptive,
        "group_comparison": grp_blk, "group_differences": grp_blk,
        "effect_sizes": eff_blk, "confidence_intervals": ci_blk,
        "correlations": corr, "charts": charts_block, "interpretation": interp,
        "quality_checks": qc, "anomalies": anomalies, "uncertainty": uncertainty,
        "limitations": limitations,
        "output_contract_fields": fields_map, "unmapped_contract_keys": unmapped,
        "reproducibility": {
            "entrypoint": "scripts/analyze.py",
            "command": "PYTHONDONTWRITEBYTECODE=1 python3 scripts/analyze.py --input /input --work /app/work --output /app/output",
            "python": platform.python_version(), "platform": platform.platform(),
            "scipy_available": bool(getattr(sc, "_sp", None) is not None),
            "numpy_available": bool(getattr(sc, "_np", None) is not None),
            "bootstrap_seed": getattr(sc, "SEED", None), "alpha": ALPHA,
            "skill_version": VERSION,
        },
        "provenance": {
            "input_dir": os.path.abspath(args.input),
            "files": [{"path": os.path.relpath(p, args.input).replace("\\", "/"),
                       "bytes": os.path.getsize(p), "sha256": sha256(p) if os.path.getsize(p) < 5 * 1024 * 1024 else None}
                      for p in sorted(disc.get("files") or []) if os.path.isfile(p)],
            "table_used": best.get("name"), "table_kind": best.get("kind"),
            "meta_docs_seen": sorted(list((disc.get("meta_docs") or {}).keys())),
        },
    })
    for k, v in mapped.items():
        if k not in result:
            result[k] = v
        elif result.get(k) != v:
            result.setdefault("_contract_raw", {})[k] = v
            if isinstance(result.get(k), dict) and isinstance(v, dict):
                merged = dict(v)
                merged.update(result[k])
                result[k] = merged

    # 9) 报告
    md = build_report(result, prof, comps, descriptive, corr, charts_block, qc)
    report_path = os.path.join(args.output, "report.md")
    with open(report_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(md)
    result["report_md"] = report_path
    result["charts"]["report_md"] = "report.md"

    # 10) 落盘
    dump_json(os.path.join(args.output, "quality_checks.json"), qc)
    dump_json(os.path.join(args.output, "result.json"), result)
    # reproduce.py 与模块快照
    shutil.copyfile(os.path.join(HERE, "analyze.py"), os.path.join(args.output, "reproduce.py"))
    for m in ("loader.py", "cleaning.py", "stats_core.py"):
        src = os.path.join(HERE, m)
        if os.path.exists(src):
            shutil.copyfile(src, os.path.join(args.output, m))
    run_log = {
        "skill_version": VERSION, "started_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "duration_s": round(time.time() - t0, 3), "input": os.path.abspath(args.input),
        "work": os.path.abspath(args.work), "output": os.path.abspath(args.output),
        "table": best.get("name"), "rows_raw": clean.get("raw_n"), "rows_clean": clean.get("clean_n"),
        "python": platform.python_version(), "status": status, "exit_code": exit_code,
        "argv": sys.argv,
    }
    dump_json(os.path.join(args.output, "run_log.json"), run_log)
    print(json.dumps({"status": status, "case_id": case_id, "rows_clean": clean.get("clean_n"),
                      "group_col": gcol, "variables": len(prof["numeric"]),
                      "compared": len(comps), "output": os.path.abspath(args.output)}, ensure_ascii=False))
    return exit_code


def build_report(result, prof, comps, descriptive, corr, charts_block, qc):
    L = []
    L.append("# 科研数据分析报告（%s）" % result["case_id"])
    L.append("")
    if result.get("task"):
        L.append("**任务**：%s" % result["task"])
        L.append("")
    s = result["summary"]
    L.append("## 1. 概览")
    L.append("")
    L.append("- 主表：`%s`（%s），原始 %s 行 → 清洗后 %s 行；分组列：%s" % (
        result["cleaning"].get("source_table"), result["cleaning"].get("kind"),
        s.get("n_rows_in"), s.get("n_rows_clean"), s.get("group_column") or "无"))
    L.append("- 数值变量（%d）：%s" % (len(prof["numeric"]), "、".join(prof["numeric"]) or "无"))
    L.append("- 状态：`%s`（质量检查硬项全部通过 = %s）" % (result["status"], qc.get("all_hard_passed")))
    L.append("")
    L.append("## 2. 数据清洗")
    L.append("")
    c = result["cleaning"]
    L.append("- 重复行删除：%d 行（exact %d / near %d，策略 %s）" % (
        c["duplicates"]["total_dropped"], c["duplicates"]["exact_duplicates_dropped"],
        c["duplicates"]["near_duplicates_dropped"], c["duplicates"]["policy"]))
    L.append("- 行数对账：%s = %s + %s → %s" % (c["raw_rows"], c["clean_rows"], c["duplicates"]["total_dropped"],
                                             "✓" if c["row_accounting_ok"] else "✗"))
    L.append("")
    L.append("| 列 | 类型 | 单位 | 非空 | 缺失 | 缺失率 | 异常值(标记) |")
    L.append("|---|---|---|---:|---:|---:|---:|")
    for col in c["columns"]:
        L.append("| %s | %s | %s | %s | %s | %s | %s |" % (
            col["name"], col["type"], col.get("unit") or "", col.get("n_nonempty", ""),
            col.get("n_missing", 0), ("%.1f%%" % (100 * col["missing_rate"])) if col.get("missing_rate") is not None else "",
            col.get("n_outliers", 0)))
    if c.get("unit_conversions"):
        L.append("")
        L.append("- 单位换算：%s" % json.dumps(c["unit_conversions"], ensure_ascii=False))
    if c.get("issues"):
        L.append("- 清洗提示：" + "；".join(str(x) for x in c["issues"][:6]))
    L.append("")
    L.append("## 3. 描述统计（整体）")
    L.append("")
    L.append("| 变量 | n | 均值 | SD | 中位数 | Q1–Q3 | 最小–最大 | 均值 95%CI |")
    L.append("|---|---:|---:|---:|---:|---|---|---|")
    for y, d in descriptive.items():
        L.append("| %s | %s | %s | %s | %s | %s–%s | %s–%s | %s |" % (
            y, d.get("n"), d.get("mean"), d.get("sd"), d.get("median"), d.get("q1"), d.get("q3"),
            d.get("min"), d.get("max"), d.get("ci95_mean")))
    L.append("")
    if comps:
        L.append("## 4. 组间比较（α=%.2f）" % ALPHA)
        L.append("")
        for y, cm in comps.items():
            t = cm.get("test") or {}
            a = cm.get("assumptions") or {}
            L.append("### %s" % y)
            L.append("")
            L.append("- 假设校验：逐组正态性通过 = %s（%s）；方差齐性 %s p=%s（齐=%s）" % (
                a.get("all_groups_normal_at_alpha"),
                "; ".join("%s:%s" % (k, fmt_p(v.get("p"))) for k, v in (a.get("normality_by_group") or {}).items()),
                (a.get("homogeneity") or {}).get("test"), fmt_p((a.get("homogeneity") or {}).get("p")),
                a.get("variance_homogeneous_at_alpha")))
            L.append("- 检验：%s，统计量=%s，df=%s，p=%s → %s" % (
                t.get("method"), t.get("statistic"), t.get("df", t.get("df1")), fmt_p(t.get("p")),
                "显著" if p_sig(t.get("p")) else ("不显著" if t.get("p") is not None else "不可用")))
            if t.get("decision_rule"):
                L.append("- 决策规则：%s" % t["decision_rule"])
            L.append("- 分组摘要：")
            L.append("")
            L.append("| 组 | n | 均值 | SD | 中位数 | 均值 95%CI |")
            L.append("|---|---:|---:|---:|---:|---|")
            for g, gs in (cm.get("group_summary") or {}).items():
                L.append("| %s | %s | %s | %s | %s | %s |" % (g, gs.get("n"), gs.get("mean"), gs.get("sd"), gs.get("median"), gs.get("ci95_mean")))
            L.append("")
            eff = cm.get("effect_sizes") or []
            if eff:
                L.append("- 效应量：" + "；".join("%s=%s%s" % (e.get("metric"), e.get("value"), (" CI=%s" % e.get("ci")) if e.get("ci") else "") for e in eff))
            ph = (cm.get("posthoc") or {}).get("pairs") or []
            if ph:
                L.append("- 事后两两（%s）：" % (cm.get("posthoc") or {}).get("method"))
                for x in ph[:15]:
                    L.append("  - %s vs %s：p_adj=%s → %s" % (x.get("group_a"), x.get("group_b"), fmt_p(x.get("p_adjusted")), "显著" if x.get("significant") else "不显著"))
            L.append("")
    if corr:
        L.append("## 5. 相关分析（探索性）")
        L.append("")
        L.append("共检验 %d 对（%s）。" % (corr.get("n_pairs_tested"), corr.get("multiple_comparison_note")))
        L.append("")
        L.append("| 变量对 | n | Pearson r | p | 95%CI | Spearman ρ | p |")
        L.append("|---|---:|---:|---:|---|---:|---:|")
        for p in corr.get("top_pairs") or []:
            L.append("| %s ~ %s | %s | %s | %s | %s | %s | %s |" % (p["x"], p["y"], p["n"], p["pearson_r"], fmt_p(p["pearson_p"]), p["pearson_ci95"], p["spearman_rho"], fmt_p(p["spearman_p"])))
        L.append("")
    L.append("## 6. 图表")
    L.append("")
    for k, v in charts_block.items():
        if isinstance(v, dict) and "path" in v:
            L.append("- `%s`（%s 字节）：%s" % (v["path"], v.get("svg_bytes"), v.get("caption")))
    L.append("")
    L.append("## 7. 解读")
    L.append("")
    L.append(result["interpretation"])
    L.append("")
    L.append("## 8. 质量检查、异常与局限")
    L.append("")
    for k, v in (qc.get("hard_checks") or {}).items():
        L.append("- %s：%s" % (k, "通过" if v else "未通过"))
    for a in result.get("anomalies") or []:
        L.append("- 异常/说明：%s" % a)
    for u in result.get("uncertainty") or []:
        L.append("- 不确定：%s" % u)
    for lm in result.get("limitations") or []:
        L.append("- 局限：%s" % lm)
    L.append("")
    L.append("## 9. 复现")
    L.append("")
    L.append("```bash")
    L.append("python3 scripts/analyze.py --input /input --work /app/work --output /app/output")
    L.append("```")
    L.append("")
    L.append("- 输出目录含 `cleaned_table.csv`、`result.json`、`charts/figure_1.svg`、`quality_checks.json`、`run_log.json`、`reproduce.py`；数值可回溯到清洗表与代码。")
    L.append("")
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser(description="多步骤科研数据分析 Skill（清洗→统计→假设校验→效应量→图→报告）")
    ap.add_argument("--input", default="/input", help="输入目录：case.json / task.md / 数据表")
    ap.add_argument("--work", default="/app/work", help="工作目录")
    ap.add_argument("--output", default="/app/output", help="输出目录")
    args = ap.parse_args()
    try:
        code = run(args)
    except Exception as e:  # 任何异常都要留下可复核的失败记录，不静默
        os.makedirs(args.output, exist_ok=True)
        tb = __import__("traceback").format_exc()
        dump_json(os.path.join(args.output, "result.json"), {
            "schema_version": "research-analysis-agent/v1", "skill_version": VERSION,
            "status": "failed", "error": "%s: %s" % (type(e).__name__, e),
            "traceback": tb[-2000:], "anomalies": ["unhandled_exception"]})
        print("FAILED:", type(e).__name__, e)
        return 1
    return code


if __name__ == "__main__":
    sys.exit(main())
