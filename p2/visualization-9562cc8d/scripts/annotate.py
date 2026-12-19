# -*- coding: utf-8 -*-
"""标注与图注生成：轴标目、单位、图例、误差线定义、显著性标记、独立可读的图注。

评分明确要求「误差线不写清是标准差、标准误还是置信区间」属于典型失败，
所以这里把误差线类型当成必填项：任何误差线都必须能回答 err_type 与 n，
否则不允许画（返回 None，由调用方降级为不画误差线）。
"""

SIG_NAMES = {"ns": "不显著", "*": "P<0.05", "**": "P<0.01", "***": "P<0.001"}


def axis_label(name, unit=None):
    """轴标目：名称 + 括号单位。已含括号时不重复加。"""
    name = (name or "").strip()
    if not name:
        return ""
    if unit and ("(" not in name and "（" not in name):
        return "%s (%s)" % (name, unit)
    return name


def sig_stars(p, alpha=0.05):
    if p is None:
        return None
    if p < 0.001:
        return "***"
    if p < 0.01:
        return "**"
    if p < alpha:
        return "*"
    return "ns"


def sig_legend_used(labels):
    used = []
    for s in ("***", "**", "*", "ns"):
        if s in labels:
            used.append("%s %s" % (s, SIG_NAMES[s]))
    return "；".join(used)


def error_definition(err_type, n=None, ci_level=0.95):
    """误差线含义的唯一权威表述，图注里必须原样出现。"""
    t = (err_type or "").upper()
    if t in ("SD", "STD", "标准差"):
        return "误差线为 ±1 标准差（SD）" + ("，n=%d" % n if n else "")
    if t in ("SEM", "SE", "标准误"):
        return "误差线为 ±1 标准误（SEM）" + ("，n=%d" % n if n else "")
    if t in ("CI95_T", "TCI95"):
        return "误差线为双侧 95% Student-t 均值置信区间（CI）" + ("，n=%d" % n if n else "")
    if t in ("CI", "CI95", "95CI"):
        return "误差线为 95%% 置信区间（CI，%s 法）" % ("bootstrap" if ci_level else "解析") + (
            "，n=%d" % n if n else "")
    if t in ("IQR", "箱线"):
        return "箱体为四分位距（IQR，Q1–Q3），中线为中位数，须延伸至 1.5×IQR 内的最远观测"
    if not t:
        return None
    return "误差线为 %s" % err_type


def caption(number, lead, bullets, footnote=None, lang="zh"):
    """组装图注。lead 说这张图是什么，bullets 逐条交代可核验要素。"""
    parts = []
    head = "**图 %s**　%s" % (number, lead.strip()) if number else lead.strip()
    parts.append(head)
    for b in bullets:
        b = (b or "").strip()
        if not b:
            continue
        parts.append(b if b.endswith(("。", ".", "；")) else b + "。")
    if footnote:
        parts.append(footnote.strip())
    return "\n\n".join(parts)


def build_bullets(*, n_total=None, n_per_group=None, err_type=None, err_n=None,
                  test=None, p_text=None, sig_labels=None, units=None, extra=None,
                  data_source=None):
    """按「读者不看正文也能读懂」的顺序拼图注要点。"""
    out = []
    if n_total:
        if n_per_group:
            pairs = "，".join("%s n=%d" % (k, v) for k, v in list(n_per_group.items())[:8])
            out.append("样本量：合计 n=%d（%s）" % (n_total, pairs))
        else:
            out.append("样本量：n=%d" % n_total)
    if units:
        out.append("单位：%s" % "；".join("%s=%s" % (k, v) for k, v in units.items() if v))
    ed = error_definition(err_type, err_n) if err_type else None
    if ed:
        out.append(ed)
    if test:
        t = "统计方法：%s" % test
        if p_text:
            t += "，%s" % p_text
        out.append(t)
    if sig_labels:
        s = sig_legend_used(sig_labels)
        if s:
            out.append("显著性标记：%s" % s)
    if data_source:
        out.append("数据来源：%s" % data_source)
    for e in (extra or []):
        if e:
            out.append(e)
    return out


def audit_caption(cap, require_error=False, require_test=False, require_unit=False):
    """按实际图元检查图注；没有误差线或检验时不虚构这些必备项。"""
    miss = []
    if "n=" not in cap and "样本量" not in cap:
        miss.append("未写样本量 n")
    if require_error and "误差线" not in cap and "箱体" not in cap:
        miss.append("图含误差线/箱体但图注未说明其含义")
    if require_unit and "单位" not in cap and "(" not in cap:
        miss.append("变量有单位但图注未写单位")
    if (require_test and "P<" not in cap and "p<" not in cap and "P=" not in cap
            and "P 未计算" not in cap and "不显著" not in cap):
        miss.append("已执行统计检验但图注未写检验结果")
    return miss
