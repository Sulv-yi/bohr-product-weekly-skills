#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""清洗引擎 v2：缺失分类、数值/日期解析、单位换算、去重、异常标记。

仅标准库。原则：不插补、不猜、不静默改值。
每个改动都留下规则（rule）、依据（reason）与影响范围（row/field/flag）。
v2 新增：
  - per-metric（按指标/分析物）的字段级规则覆盖：长表里不同 metric 用不同 unit/QC 上下限；
  - 目标单位换算（src -> rule.unit），换算可逆并带原值原单位；
  - 数值精度保留（未换算时保留原数字文本，不把 12.50 变成 12.5）；
  - 字典/工单里给出的哨兵缺失码、日期格式、必填、枚举；
  - 去重保留哪条可由工单指定（first/last），并记录冲突字段；
  - 每个 cell 的 issue 都可回溯（row_id, field, flag, action, rule）。
"""
import math
import re
import unicodedata
from datetime import datetime, timedelta

# ---------------- 缺失 token 分类 ----------------
BASE_MISSING_TOKENS = {
    "": "blank", " ": "blank", "-": "blank", "--": "blank", "—": "blank", "–": "blank", "/": "blank",
    "na": "na_token", "n/a": "na_token", "nan": "na_token", "null": "na_token", "none": "na_token",
    "missing": "blank", "无": "blank", "空": "blank", "?": "unknown_token",
    "-999": "sentinel", "-999.0": "sentinel", "-9999": "sentinel", "-9999.0": "sentinel",
    "9999": "sentinel", "99999": "sentinel", "-99999": "sentinel", "-99": "sentinel",
    "未检测": "not_measured", "未测": "not_measured", "未测量": "not_measured",
    "not measured": "not_measured", "n.m.": "not_measured", "nm": "not_measured",
    "未检出": "below_detection", "nd": "below_detection", "n.d.": "below_detection",
    "<lod": "below_detection", "<dl": "below_detection", "bdl": "below_detection",
    "<loq": "below_detection", "<llod": "below_detection", "低于检出限": "below_detection",
    "<": "below_detection",
}
MISSING_KINDS = ("blank", "sentinel", "not_measured", "below_detection", "na_token",
                 "unknown_token")

# ---------------- 单位 ----------------
# key -> (dimension, canonical_base_unit, factor_to_base)
UNITS = {}


def _u(names, dim, base, factor):
    for n in names:
        UNITS[n] = {"dim": dim, "base": base, "factor": factor}


_u(["mg/l", "mg·l-1", "mgl-1", "mg l-1"], "mass_conc", "mg/L", 1.0)
_u(["ug/ml", "mcg/ml", "ug·ml-1", "μg/ml", "µg/ml"], "mass_conc", "mg/L", 1.0)  # 1 µg/mL = 1 mg/L
_u(["g/l", "g·l-1"], "mass_conc", "mg/L", 1000.0)
_u(["mg/ml"], "mass_conc", "mg/L", 1000.0)
_u(["ng/ml"], "mass_conc", "mg/L", 0.001)
_u(["ug/l", "mcg/l", "μg/l", "µg/l"], "mass_conc", "mg/L", 0.001)
_u(["ng/l"], "mass_conc", "mg/L", 1e-6)
_u(["g/ml"], "mass_conc", "mg/L", 1e6)
_u(["kg/l"], "mass_conc", "mg/L", 1e6)
_u(["ppm"], "mass_conc", "mg/L", 1.0)       # 稀水溶液近似 1 ppm = 1 mg/L
_u(["ppb"], "mass_conc", "mg/L", 0.001)
_u(["mol/l", "m"], "molar", "mol/L", 1.0)
_u(["mmol/l", "mm"], "molar", "mol/L", 1e-3)
_u(["umol/l", "um", "μmol/l", "µmol/l"], "molar", "mol/L", 1e-6)
_u(["nmol/l", "nm"], "molar", "mol/L", 1e-9)
_u(["kg"], "mass", "g", 1000.0)
_u(["g"], "mass", "g", 1.0)
_u(["mg"], "mass", "g", 1e-3)
_u(["ug", "μg", "µg"], "mass", "g", 1e-6)
_u(["ng"], "mass", "g", 1e-9)
_u(["l"], "vol", "L", 1.0)
_u(["ml"], "vol", "L", 1e-3)
_u(["ul", "μl", "µl"], "vol", "L", 1e-6)
_u(["c", "degc", "°c", "℃"], "temp", "°C", 1.0)
_u(["pa"], "press", "Pa", 1.0)
_u(["kpa"], "press", "Pa", 1e3)
_u(["mpa"], "press", "Pa", 1e6)
_u(["bar"], "press", "Pa", 1e5)
_u(["mmhg"], "press", "Pa", 133.322)
_u(["h", "hr", "hour"], "time", "h", 1.0)
_u(["min", "minute"], "time", "h", 1.0 / 60)
_u(["s", "sec", "second"], "time", "h", 1.0 / 3600)
_u(["d", "day"], "time", "h", 24.0)
_u(["m"], "length", "m", 1.0)
_u(["cm"], "length", "m", 0.01)
_u(["mm"], "length", "m", 0.001)
_u(["um", "μm", "µm"], "length", "m", 1e-6)
_u(["nm_l"], "length", "m", 1e-9)
_u(["%"], "percent", "%", 1.0)


def norm_unit(u):
    """单位字符串归一化到查表键。"""
    if u is None:
        return None
    s = unicodedata.normalize("NFKC", str(u)).strip().lower()
    s = s.replace("μ", "u").replace("µ", "u").replace(" ", "").replace("_", "")
    s = s.replace("per", "/").replace("•", "·").replace("·l-1", "/l").replace("l-1", "/l")
    s = s.replace("⁻¹", "-1")
    return s


def convert_to(value, src_unit, target_unit=None):
    """把 value 从 src_unit 换到 target_unit（若 target 为 None 则换到 base）。

    返回 (converted_value, out_unit, factor, status)：
      status = "ok" | "unknown_unit" | "dim_mismatch"
    """
    key = norm_unit(src_unit)
    if key not in UNITS:
        return value, src_unit, 1.0, "unknown_unit"
    src = UNITS[key]
    if target_unit:
        tkey = norm_unit(target_unit)
        if tkey in UNITS:
            tgt = UNITS[tkey]
            if tgt["dim"] != src["dim"]:
                return value, src_unit, 1.0, "dim_mismatch"
            factor = src["factor"] / tgt["factor"]
            return value * factor, str(target_unit).strip(), factor, "ok"
        # 目标单位无法识别：回退 base
        return value * src["factor"], src["base"], src["factor"], "ok"
    return value * src["factor"], src["base"], src["factor"], "ok"


def convert_unit(value, unit):
    """旧接口兼容：按 UNITS 表换算到 base。"""
    v, bu, f, st = convert_to(value, unit, None)
    if st != "ok":
        return None
    return v, bu, f


# ---------------- 文本与数值 ----------------
NUM_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")
CELL_UNIT_RE = re.compile(
    r"^\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*([A-Za-zµμ°℃%/][A-Za-zµμ°℃%/·\^{-}0-9]*)\s*$")
EXCEL_SERIAL_MIN, EXCEL_SERIAL_MAX = 20000, 60000


def norm_text(s):
    if s is None:
        return ""
    s = unicodedata.normalize("NFKC", str(s))
    s = s.replace("\u2212", "-").replace("\u2013", "-").replace("\u2014", "-")
    s = s.replace("\u00a0", " ").replace("\u200b", "").replace("\ufeff", "")
    return s.strip()


def parse_number(s):
    """把字符串解析为 float；失败返回 None。处理千分位、空格、科学计数法。"""
    if isinstance(s, (int, float)) and not isinstance(s, bool):
        return float(s)
    t = norm_text(s)
    if not t:
        return None
    t = t.replace(",", "").replace(" ", "").replace("_", "")
    if NUM_RE.match(t):
        try:
            return float(t)
        except Exception:
            return None
    return None


def canonical_number_text(t):
    """把数字文本规整为无千分位/空格的形式；失败返回 None。"""
    s = norm_text(t).replace(",", "").replace(" ", "").replace("_", "")
    if NUM_RE.match(s):
        return s
    return None


def fmt_number(x):
    """把 float 格式化成简洁十进制/科学计数文本（12 位有效数字）。"""
    if x is None:
        return None
    if isinstance(x, float) and (math.isnan(x) or math.isinf(x)):
        return str(x)
    a = abs(x)
    if a != 0 and (a >= 1e15 or a < 1e-9):
        return repr(x)
    s = "%.12g" % x
    if s == "-0":
        s = "0"
    return s


def parse_date_format(fmt):
    if not fmt:
        return None
    f = str(fmt).upper()
    if "MDY" in f or "MM-DD" in f or "MM/DD" in f or "月/日/年" in f:
        return "MDY"
    if "DMY" in f or "DD-MM" in f or "DD/MM" in f or "日/月/年" in f:
        return "DMY"
    if "YMD" in f or "YYYY" in f:
        return "YMD"
    return None


def parse_date(s, prefer=None):
    """尽量解析为 ISO 8601。返回 (iso, fmt, ambiguous)。prefer: 'DMY'|'MDY'|'YMD'|None"""
    t = norm_text(s)
    if not t:
        return None, None, False
    t = t.replace("/", "-").replace(".", "-")
    t = re.sub(r"[T ]\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?$", "", t)
    # 2026年12月01日 / 2026年12月
    m = re.match(r"^(\d{4})年(\d{1,2})月(?:(\d{1,2})日?)?$", t)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3) or 1)
        try:
            return datetime(y, mo, d).date().isoformat(), "YYYY年MM月DD日", False
        except Exception:
            return None, None, False
    # 2026-12 (年月)
    m = re.match(r"^(\d{4})-(\d{1,2})$", t)
    if m:
        mo = int(m.group(2))
        if 1 <= mo <= 12:
            return "%04d-%02d" % (int(m.group(1)), mo), "YYYY-MM", False
        return None, None, False
    parts = re.split(r"[-T ]", t)
    if len(parts) >= 3 and all(p.isdigit() for p in parts[:3]):
        a, b, c = parts[0], parts[1], parts[2]
        ai, bi, ci = int(a), int(b), int(c[:2] if len(c) > 2 else c)
        if len(a) == 4:
            y, mo, d, fmt, amb = ai, bi, ci, "YYYY-MM-DD", False
        else:
            if prefer == "MDY":
                if ai > 12 and bi <= 12:
                    d, mo, fmt, amb = ai, bi, "DD-MM-YYYY", False
                else:
                    mo, d, fmt, amb = ai, bi, "MM-DD-YYYY(assumed)", (ai <= 12 and bi <= 12)
            elif ai > 12 and bi <= 12:
                d, mo, fmt, amb = ai, bi, "DD-MM-YYYY", False
            elif bi > 12 and ai <= 12:
                mo, d, fmt, amb = ai, bi, "MM-DD-YYYY", False
            elif ai <= 12 and bi <= 12:
                d, mo, fmt, amb = ai, bi, "DD-MM-YYYY(ambiguous)", True
            else:
                return None, None, False
            y = ci if ci > 100 else (2000 + ci if ci < 70 else 1900 + ci)
        try:
            iso = datetime(y, mo, d).date().isoformat()
            return iso, fmt, amb
        except Exception:
            return None, None, False
    return None, None, False


def excel_serial_to_iso(n):
    try:
        v = float(n)
        if not (EXCEL_SERIAL_MIN <= v <= EXCEL_SERIAL_MAX):
            return None
        d = datetime(1899, 12, 30) + timedelta(days=v)
        return d.date().isoformat()
    except Exception:
        return None


def split_cell_unit(s):
    """单元格内嵌单位：'12.5 mg/L' -> (12.5, 'mg/L')。"""
    t = norm_text(s)
    m = CELL_UNIT_RE.match(t)
    if m:
        try:
            return float(m.group(1)), m.group(2)
        except Exception:
            return None, None
    return None, None


def build_missing_map(rules):
    """合并基础表 + 规则里给出的哨兵/缺失码。"""
    m = dict(BASE_MISSING_TOKENS)
    extra = (rules or {}).get("missing_tokens") or {}
    for tok, kind in extra.items():
        key = norm_text(tok).lower()
        if not key:
            continue
        kind = (kind or "sentinel").lower()
        if kind in ("missing", "missing_code", ""):
            kind = "sentinel"
        if kind not in MISSING_KINDS:
            kind = "sentinel"
        m.setdefault(key, kind)
    for tok in (rules or {}).get("sentinels") or []:
        key = norm_text(tok).lower()
        if key:
            m.setdefault(key, "sentinel")
    return m


def classify_missing(s, mmap=None):
    """返回缺失类型或 None。"""
    if s is None:
        return "blank"
    t = norm_text(s)
    low = t.lower()
    mp = mmap if mmap is not None else BASE_MISSING_TOKENS
    if low in mp:
        return mp[low]
    # 纯数字形式命中哨兵（如 -999.00）
    if NUM_RE.match(low.replace(" ", "")):
        if low.replace(" ", "") in mp:
            return mp[low.replace(" ", "")]
        try:
            f = float(low)
            if f in (-999.0, -9999.0, 9999.0, 99999.0, -99999.0, -99.0):
                return "sentinel"
        except Exception:
            pass
    if low.startswith("<") and (any(w in low for w in ("lod", "loq", "dl", "llod")) or low.startswith("< ")):
        return "below_detection"
    return None


def robust_outliers(values):
    """MAD 判据。返回 set(idx of outliers)。values: list[float|None]。"""
    vs = [(i, v) for i, v in enumerate(values) if v is not None]
    if len(vs) < 4:
        return set()
    nums = sorted(v for _, v in vs)
    n = len(nums)
    med = nums[n // 2] if n % 2 else (nums[n // 2 - 1] + nums[n // 2]) / 2.0
    devs = sorted(abs(v - med) for v in nums)
    mad = devs[n // 2] if n % 2 else (devs[n // 2 - 1] + devs[n // 2]) / 2.0
    if mad == 0:
        return set()
    thr = 6.0 * 1.4826 * mad
    return {i for i, v in vs if abs(v - med) > thr}


# ---------------- 规则辅助 ----------------
METRIC_COL_HINTS = ("metric", "analyte", "indicator", "measure", "measurement", "parameter",
                    "variable", "item", "compound", "assay", "指标", "分析物", "项目",
                    "检测项目", "变量", "参数")
VALUE_COL_HINTS = ("value", "result", "measurement", "reading", "conc", "concentration",
                   "值", "结果", "测定值", "测量值", "浓度", "数值")
UNIT_COL_HINTS = ("unit", "units", "uom", "单位", "测量单位")


def _norm_name(s):
    return re.sub(r"\s+", " ", str(s)).strip().lower()


def find_metric_column(header, rules):
    """找长表里的指标/分析物列；没有返回 None。"""
    if not header:
        return None
    rules = rules or {}
    mc = rules.get("metric_column")
    if mc and mc in header:
        return mc
    for h in header:
        if _norm_name(h) in METRIC_COL_HINTS:
            return h
    return None


def _find_unit_column(header):
    for h in header:
        if _norm_name(h) in UNIT_COL_HINTS:
            return h
    return None


def _find_value_columns(header, col_kind, metric_col):
    """长表的数值列（受 per-metric 规则约束）。"""
    cands = [h for h in header if h != metric_col and col_kind.get(h) == "numeric"]
    if not cands:
        return []
    preferred = [h for h in cands if _norm_name(h) in VALUE_COL_HINTS]
    if preferred:
        return preferred[:1]
    return cands[:1]


def _lookup_metric(metrics, name):
    if not metrics or name is None:
        return None
    if name in metrics:
        return metrics[name]
    low = _norm_name(name)
    for k, v in metrics.items():
        if _norm_name(k) == low:
            return v
    return None


def _merge_rule(base, override):
    """metric 规则覆盖字段规则（只覆盖非 None 值）。"""
    if not override:
        return base
    out = dict(base or {})
    for k, v in override.items():
        if k == "field":
            continue
        if v is not None:
            out[k] = v
    return out


# ---------------- 主清洗 ----------------
def clean_table(table, rules, table_name="table"):
    """对一张表做完整清洗。

    返回 dict: cleaned（全部行，含重复行）、kept（去重保留行）、issues、conversions、
    dup_groups、stats、col_kind、metric_column。
    行结构：{col: str|None, "_row_id": int(1 起), "_flags": [{field,flag,action,rule}],
            "_nums": {col: float}, "_dup_of": int|None, "_dup_kind": str|None}
    """
    header = table.get("header") or []
    rows = table.get("rows") or []
    rules = rules or {}
    fr_raw = rules.get("fields") or {}
    fr = {}
    for col in header:
        if col in fr_raw:
            fr[col] = fr_raw[col]
        else:
            low = _norm_name(col)
            for k, v in fr_raw.items():
                if _norm_name(k) == low:
                    fr[col] = v
                    break
    mmap = build_missing_map(rules)
    date_pref = parse_date_format(rules.get("date_format"))
    metrics = rules.get("metrics") or {}
    metric_col = find_metric_column(header, rules)
    if metrics and not metric_col:
        # 兜底：metrics 的键其实都是表头列名 -> 当作字段级规则
        if all(k in header for k in metrics):
            for k, v in metrics.items():
                fr.setdefault(k, {}).update({kk: vv for kk, vv in v.items() if vv is not None})
            metrics = {}
    unit_col = _find_unit_column(header)

    # 1) 文本规范化
    prep = []
    for row in rows:
        rec = {}
        for col in header:
            rec[col] = norm_text(row.get(col, ""))
        prep.append(rec)

    # 2) 列类型判定：规则 type 优先，其次样本统计
    col_kind = {}
    for col in header:
        rule = fr.get(col, {})
        rtype = str(rule.get("type") or "").lower()
        kind_rule = None
        if rtype in ("numeric", "number", "float", "int", "integer", "continuous", "数值", "数值型"):
            kind_rule = "numeric"
        elif rtype in ("date", "datetime", "日期", "时间"):
            kind_rule = "date"
        elif rtype in ("string", "text", "category", "categorical", "id", "文本", "分类"):
            kind_rule = "text"
        if kind_rule:
            col_kind[col] = kind_rule
            continue
        n_num = n_date = n_non = 0
        for rec in prep:
            raw = rec[col]
            if classify_missing(raw, mmap):
                continue
            n_non += 1
            if parse_number(raw) is not None:
                n_num += 1
                continue
            iso, _, _ = parse_date(raw)
            if iso:
                n_date += 1
                continue
            t2 = re.sub(r"[*†‡#]+$", "", raw)
            if parse_number(t2) is not None:
                n_num += 1
                continue
            n2, _u2 = split_cell_unit(raw)
            if n2 is not None:
                n_num += 1
                continue
        if n_non == 0:
            col_kind[col] = "text"
        elif n_num >= 0.6 * n_non:
            col_kind[col] = "numeric"
        elif n_date >= 0.6 * n_non:
            col_kind[col] = "date"
        else:
            col_kind[col] = "text"

    value_cols = _find_value_columns(header, col_kind, metric_col) if metric_col and metrics else []
    apply_metric = bool(metrics and metric_col and value_cols)

    # 3) 逐行清洗
    cleaned = []
    issues = []
    conversions = []
    metric_unmatched = {}

    for ridx, rec in enumerate(prep):
        out = {"_row_id": ridx + 1, "_flags": [], "_nums": {}}
        row_metric = rec.get(metric_col, "") if apply_metric else None
        metric_rule = _lookup_metric(metrics, row_metric) if apply_metric else None
        if apply_metric and metric_rule is None and row_metric:
            metric_unmatched[row_metric] = metric_unmatched.get(row_metric, 0) + 1
        for col in header:
            raw = rec[col]
            rule = fr.get(col, {})
            if apply_metric and col in value_cols and metric_rule:
                fspec = metric_rule.get("field")
                if not fspec or _norm_name(fspec) == _norm_name(col):
                    rule = _merge_rule(rule, metric_rule)
            kind = classify_missing(raw, mmap)
            if kind:
                out[col] = None
                if rule.get("required"):
                    out["_flags"].append({"field": col, "flag": "required_missing", "action": "flagged"})
                    issues.append({"row_id": ridx + 1, "field": col, "flag": "required_missing",
                                   "action": "flagged", "rule": "required"})
                out["_flags"].append({"field": col, "flag": "missing:" + kind, "action": "kept_empty"})
                issues.append({"row_id": ridx + 1, "field": col, "flag": "missing:" + kind,
                               "action": "kept_empty", "rule": "missing_tokens"})
                continue

            ckind = col_kind[col]
            if ckind == "numeric":
                n = parse_number(raw)
                num_text = canonical_number_text(raw) if n is not None else None
                cell_unit = None
                footnote = False
                if n is None:
                    t2 = re.sub(r"[*†‡#]+$", "", raw)
                    n2 = parse_number(t2)
                    if n2 is not None:
                        n = n2
                        num_text = canonical_number_text(t2)
                        footnote = True
                    else:
                        n2, u2 = split_cell_unit(raw)
                        if n2 is not None:
                            n = n2
                            cell_unit = u2
                            num_text = None
                if n is None:
                    out[col] = raw
                    out["_flags"].append({"field": col, "flag": "non_numeric_in_numeric_col",
                                          "action": "kept_raw"})
                    issues.append({"row_id": ridx + 1, "field": col,
                                   "flag": "non_numeric_in_numeric_col", "action": "kept_raw", "rule": "-"})
                    continue
                if footnote:
                    out["_flags"].append({"field": col, "flag": "footnote_stripped", "action": "stripped"})
                    issues.append({"row_id": ridx + 1, "field": col, "flag": "footnote_stripped",
                                   "action": "stripped", "rule": "trailing footnote mark"})
                if num_text is not None and num_text != raw and not footnote:
                    out["_flags"].append({"field": col, "flag": "number_reformatted", "action": "canonical"})
                    issues.append({"row_id": ridx + 1, "field": col, "flag": "number_reformatted",
                                   "action": "canonical", "rule": "removed grouping/spaces"})

                row_unit_norm = norm_text(rec.get(unit_col, "")) if unit_col and unit_col != col else ""
                row_unit = row_unit_norm or None
                target_unit = rule.get("unit")
                src_unit = cell_unit or row_unit or (target_unit if target_unit else None)
                if cell_unit and row_unit:
                    a = convert_to(1.0, cell_unit, None)
                    b = convert_to(1.0, row_unit, None)
                    if a[3] == "ok" and b[3] == "ok" and a[1] != b[1] and a[2] != b[2]:
                        out["_flags"].append({"field": col, "flag": "unit_conflict",
                                              "action": "cell_unit_used",
                                              "rule": "cell=%s,row=%s" % (cell_unit, row_unit)})
                        issues.append({"row_id": ridx + 1, "field": col, "flag": "unit_conflict",
                                       "action": "cell_unit_used",
                                       "rule": "cell=%s,row=%s" % (cell_unit, row_unit)})
                value_str = num_text if num_text is not None else fmt_number(n)
                same_unit = bool(src_unit and target_unit
                                 and norm_unit(src_unit) == norm_unit(target_unit))
                if src_unit and not same_unit:
                    cv, out_u, factor, st = convert_to(n, src_unit, target_unit)
                    if st == "unknown_unit":
                        out["_flags"].append({"field": col, "flag": "unit_unknown", "action": "kept_raw",
                                              "rule": "unit=%s" % src_unit})
                        issues.append({"row_id": ridx + 1, "field": col, "flag": "unit_unknown",
                                       "action": "kept_raw", "rule": "unit=%s" % src_unit})
                    elif st == "dim_mismatch":
                        out["_flags"].append({"field": col, "flag": "unit_dim_mismatch",
                                              "action": "kept_raw", "rule": "src=%s,target=%s" % (src_unit, target_unit)})
                        issues.append({"row_id": ridx + 1, "field": col, "flag": "unit_dim_mismatch",
                                       "action": "kept_raw", "rule": "src=%s,target=%s" % (src_unit, target_unit)})
                    else:
                        if abs(factor - 1.0) > 1e-12:
                            conversions.append({
                                "row": ridx + 1, "field": col,
                                "original_text": raw, "original_value": n,
                                "original_unit": src_unit, "converted_value": cv,
                                "converted_unit": out_u, "factor": factor,
                                "converted_text": fmt_number(cv)})
                            out["_flags"].append({"field": col, "flag": "unit_converted",
                                                  "action": "multiply_by_%g" % factor,
                                                  "rule": "%s -> %s" % (src_unit, out_u)})
                            issues.append({"row_id": ridx + 1, "field": col, "flag": "unit_converted",
                                           "action": "multiply_by_%g" % factor,
                                           "rule": "%s -> %s" % (src_unit, out_u)})
                            n = cv
                            value_str = fmt_number(cv)
                        if out_u and unit_col and unit_col != col:
                            out.setdefault("_unit_override", {})[unit_col] = out_u

                lo, hi = rule.get("min"), rule.get("max")
                if lo is not None and n < lo:
                    out["_flags"].append({"field": col, "flag": "out_of_range_low",
                                          "action": "flagged_kept", "rule": "min=%s" % lo})
                    issues.append({"row_id": ridx + 1, "field": col, "flag": "out_of_range_low",
                                   "action": "flagged_kept", "rule": "min=%s" % lo})
                if hi is not None and n > hi:
                    out["_flags"].append({"field": col, "flag": "out_of_range_high",
                                          "action": "flagged_kept", "rule": "max=%s" % hi})
                    issues.append({"row_id": ridx + 1, "field": col, "flag": "out_of_range_high",
                                   "action": "flagged_kept", "rule": "max=%s" % hi})
                out[col] = value_str
                out["_nums"][col] = n

            elif ckind == "date":
                iso, dfmt, amb = parse_date(raw, prefer=date_pref)
                if iso:
                    if amb:
                        out["_flags"].append({"field": col, "flag": "ambiguous_date",
                                              "action": "parsed_as_DD_MM_YYYY" if date_pref != "MDY" else "parsed_as_MM_DD_YYYY"})
                        issues.append({"row_id": ridx + 1, "field": col, "flag": "ambiguous_date",
                                       "action": "parsed", "rule": str(dfmt)})
                    if iso != raw:
                        out["_flags"].append({"field": col, "flag": "date_normalized", "action": "ISO8601"})
                        issues.append({"row_id": ridx + 1, "field": col, "flag": "date_normalized",
                                       "action": "ISO8601", "rule": str(dfmt)})
                    out[col] = iso
                else:
                    dn = parse_number(raw)
                    ser = excel_serial_to_iso(dn) if dn is not None else None
                    if ser:
                        out[col] = ser
                        out["_flags"].append({"field": col, "flag": "excel_serial_date", "action": "converted"})
                        issues.append({"row_id": ridx + 1, "field": col, "flag": "excel_serial_date",
                                       "action": "converted", "rule": "1899-12-30 epoch"})
                    else:
                        out["_flags"].append({"field": col, "flag": "unparsed_date", "action": "kept_raw"})
                        issues.append({"row_id": ridx + 1, "field": col, "flag": "unparsed_date",
                                       "action": "kept_raw", "rule": "-"})
                        out[col] = raw
            else:
                out[col] = raw
                allowed = rule.get("allowed")
                if allowed and raw and _norm_name(raw) not in {_norm_name(x) for x in allowed}:
                    out["_flags"].append({"field": col, "flag": "invalid_category", "action": "flagged_kept",
                                          "rule": "allowed=%s" % ",".join(allowed[:6])})
                    issues.append({"row_id": ridx + 1, "field": col, "flag": "invalid_category",
                                   "action": "flagged_kept", "rule": "allowed=%s" % ",".join(allowed[:6])})
        if out.get("_unit_override"):
            for ucol, uval in out.pop("_unit_override").items():
                old_u = out.get(ucol)
                if old_u is not None and str(old_u).strip() != str(uval).strip():
                    out[ucol] = uval
                    out["_flags"].append({"field": ucol, "flag": "unit_normalized",
                                          "action": "set_to_output_unit",
                                          "rule": "%s -> %s" % (old_u, uval)})
                    issues.append({"row_id": ridx + 1, "field": ucol, "flag": "unit_normalized",
                                   "action": "set_to_output_unit", "rule": "%s -> %s" % (old_u, uval)})
        cleaned.append(out)

    # 4) 分布异常（仅数值列，且规则未给上下限时；MAD>6 只打标不删除）
    for col in header:
        if col_kind[col] != "numeric":
            continue
        rule = fr.get(col, {})
        groups = {}
        if apply_metric and col in value_cols:
            for i, r in enumerate(cleaned):
                mv = prep[i].get(metric_col, "")
                mr = _lookup_metric(metrics, mv)
                if mr and (mr.get("min") is not None or mr.get("max") is not None):
                    continue
                if col in r["_nums"]:
                    groups.setdefault(mv, []).append((i, r["_nums"][col]))
        else:
            if rule.get("min") is not None or rule.get("max") is not None:
                continue
            groups[""] = [(i, r["_nums"][col]) for i, r in enumerate(cleaned) if col in r["_nums"]]
        for gname, pairs in groups.items():
            arr = [v for _, v in pairs]
            for j in robust_outliers(arr):
                i, v = pairs[j]
                cleaned[i]["_flags"].append({"field": col, "flag": "statistical_outlier",
                                             "action": "flagged_kept", "rule": "MAD>6"})
                issues.append({"row_id": cleaned[i]["_row_id"], "field": col,
                               "flag": "statistical_outlier", "action": "flagged_kept", "rule": "MAD>6"})

    # 5) 去重
    # 显式主键（rules.key 或字典里 role=key 的列）优先；
    # 没有显式主键时只做「全行归一化后完全相同」的去重，不按首列强行合并，
    # 避免长表（同一 ID 多指标/多时间点）被误删。
    key_cols = rules.get("key")
    if isinstance(key_cols, str):
        key_cols = [key_cols]
    if not key_cols or not all(k in header for k in key_cols):
        role_keys = [c for c, r in fr.items()
                     if str(r.get("role") or "").lower() in ("key", "primary", "主键", "id")]
        if role_keys and all(k in header for k in role_keys):
            key_cols = role_keys
        else:
            key_cols = None
    dedup_mode = "explicit_key" if key_cols else "full_row"
    kcols = list(key_cols) if key_cols else list(header)

    def norm_key_val(c, v):
        if v is None:
            return ""
        s = str(v).strip().lower()
        s = re.sub(r"\s+", "", s)
        try:
            f = float(s)
            if f == int(f) and abs(f) < 1e15:
                return str(int(f))
            return repr(f)
        except Exception:
            return s

    groups = {}
    order = []
    for r in cleaned:
        k = tuple(norm_key_val(c, r.get(c)) for c in kcols)
        if all(x == "" for x in k):
            r["_dup_of"] = None
            r["_dup_kind"] = None
            continue
        if k not in groups:
            groups[k] = []
            order.append(k)
        groups[k].append(r)

    keep_which = "first"
    wo_text = str(rules.get("workorder_text") or "").lower()
    if re.search(r"保留(末次|末条|最后一条)|keep\s+(the\s+)?last|last\s+occurrence", wo_text):
        keep_which = "last"

    dup_groups = []
    for k in order:
        members = groups[k]
        if len(members) < 2:
            continue
        keeper = members[0] if keep_which == "first" else members[-1]
        keeper["_dup_of"] = None
        keeper["_dup_kind"] = None
        others = [m for m in members if m is not keeper]
        differing = []
        for m in others:
            diff_fields = []
            for c in header:
                if c in kcols:
                    continue
                a, b = keeper.get(c), m.get(c)
                if a != b and not (a in (None, "") and b in (None, "")):
                    diff_fields.append(c)
            exact = not diff_fields and all(
                str(keeper.get(c)) == str(m.get(c)) for c in header)
            m["_dup_of"] = keeper["_row_id"]
            m["_dup_kind"] = "exact" if exact else "near"
            key_label = ",".join(kcols) if not key_cols else ",".join(key_cols)
            m["_flags"].append({"field": key_label,
                                "flag": "duplicate_" + ("exact" if exact else "near"),
                                "action": "kept_row_%d" % keeper["_row_id"]})
            issues.append({"row_id": m["_row_id"], "field": key_label,
                           "flag": "duplicate_" + ("exact" if exact else "near"),
                           "action": "dropped_kept_row_%d" % keeper["_row_id"],
                           "rule": "key=%s" % key_label})
            for df in diff_fields:
                differing.append({"row": m["_row_id"], "field": df,
                                  "kept_value": keeper.get(df), "dropped_value": m.get(df)})
                issues.append({"row_id": m["_row_id"], "field": df, "flag": "duplicate_conflict",
                               "action": "kept_row_%d_value" % keeper["_row_id"],
                               "rule": "key=%s" % key_label})
        dup_groups.append({
            "key": list(k), "rows": [m["_row_id"] for m in members], "kept": keeper["_row_id"],
            "kind": "exact" if all(m["_dup_kind"] == "exact" for m in others) else "near",
            "differing_fields": differing,
        })

    kept = [r for r in cleaned if not r.get("_dup_of")]
    stats = {
        "n_rows_input": len(rows),
        "n_rows_kept": len(kept),
        "n_duplicates": len(cleaned) - len(kept),
        "n_fields": len(header),
        "n_issues": len(issues),
        "n_conversions": len(conversions),
        "n_missing_cells": sum(1 for r in kept for c in header if r.get(c) is None),
        "n_outliers_flagged": sum(1 for r in kept for f in r["_flags"]
                                  if f["flag"] in ("statistical_outlier", "out_of_range_low", "out_of_range_high")),
        "key_columns": list(key_cols or []),
        "dedup_mode": dedup_mode,
        "metric_column": metric_col,
        "metric_rules_applied": bool(apply_metric),
        "metric_unmatched": metric_unmatched,
        "dedup_keep": keep_which,
    }
    return {"cleaned": cleaned, "kept": kept, "issues": issues, "actions": [],
            "conversions": conversions, "dup_groups": dup_groups, "stats": stats,
            "col_kind": col_kind, "key_columns": list(key_cols or []),
            "metric_column": metric_col, "value_columns": value_cols}
