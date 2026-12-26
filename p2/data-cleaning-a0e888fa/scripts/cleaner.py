#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""清洗引擎：缺失分类、数值/日期解析、单位换算、去重、异常标记。仅标准库。

原则：不插补、不猜、不静默改值。每个改动都留下规则与依据。
"""
import math
import re
import unicodedata
from datetime import datetime

# ---------------- 缺失 token 分类 ----------------
MISSING_TOKENS = {
    "": "blank", " ": "blank", "-": "blank", "--": "blank", "—": "blank", "–": "blank", "/": "blank",
    "na": "na_token", "n/a": "na_token", "nan": "na_token", "null": "na_token", "none": "na_token",
    "missing": "blank", "无": "blank", "空": "blank", "?": "unknown_token",
    "-999": "sentinel", "-999.0": "sentinel", "-9999": "sentinel", "-9999.0": "sentinel",
    "9999": "sentinel", "99999": "sentinel", "-99999": "sentinel",
    "未检测": "not_measured", "未测": "not_measured", "未测量": "not_measured",
    "not measured": "not_measured", "n.m.": "not_measured",
    "未检出": "below_detection", "nd": "below_detection", "n.d.": "below_detection",
    "<lod": "below_detection", "<dl": "below_detection", "bdl": "below_detection",
    "<loq": "below_detection", "<llod": "below_detection", "低于检出限": "below_detection",
}
MISSING_KINDS = ("blank", "sentinel", "not_measured", "below_detection", "na_token",
                 "unknown_token")

# ---------------- 单位 ----------------
# canonical -> (dimension, factor_to_base)
UNITS = {}


def _u(names, dim, base, factor):
    for n in names:
        UNITS[n] = {"dim": dim, "base": base, "factor": factor}


_u(["mg/l", "mg l-1", "mg·l-1"], "mass_conc", "mg/L", 1.0)
_u(["ug/ml", "mcg/ml"], "mass_conc", "mg/L", 1.0)          # 1 µg/mL = 1 mg/L
_u(["g/l"], "mass_conc", "mg/L", 1000.0)
_u(["mg/ml"], "mass_conc", "mg/L", 1000.0)
_u(["ng/ml"], "mass_conc", "mg/L", 0.001)
_u(["ug/l"], "mass_conc", "mg/L", 0.001)
_u(["ng/l"], "mass_conc", "mg/L", 1e-6)
_u(["g/ml"], "mass_conc", "mg/L", 1e6)
_u(["mol/l", "m"], "molar", "mol/L", 1.0)
_u(["mmol/l", "mm"], "molar", "mol/L", 1e-3)
_u(["umol/l", "um"], "molar", "mol/L", 1e-6)
_u(["nmol/l", "nm"], "molar", "mol/L", 1e-9)
_u(["kg"], "mass", "g", 1000.0)
_u(["g"], "mass", "g", 1.0)
_u(["mg"], "mass", "g", 1e-3)
_u(["ug"], "mass", "g", 1e-6)
_u(["ng"], "mass", "g", 1e-9)
_u(["l"], "vol", "L", 1.0)
_u(["ml"], "vol", "L", 1e-3)
_u(["ul"], "vol", "L", 1e-6)
_u(["c", "degc", "°c", "℃"], "temp", "°C", 1.0)
_u(["k"], "temp_k", "K", 1.0)
_u(["pa"], "press", "Pa", 1.0)
_u(["kpa"], "press", "Pa", 1e3)
_u(["mpa"], "press", "Pa", 1e6)
_u(["bar"], "press", "Pa", 1e5)
_u(["h", "hr", "hour"], "time", "h", 1.0)
_u(["min", "minute"], "time", "h", 1.0 / 60)
_u(["s", "sec", "second"], "time", "h", 1.0 / 3600)
_u(["d", "day"], "time", "h", 24.0)


def norm_unit(u):
    """单位字符串归一化到查表键。"""
    if u is None:
        return None
    s = unicodedata.normalize("NFKC", str(u)).strip().lower()
    s = s.replace("μ", "u").replace("µ", "u").replace(" ", "").replace("_", "")
    s = s.replace("per", "/").replace("•", "·")
    return s


def convert_unit(value, unit):
    """按 UNITS 表换算到 base 单位。返回 (base_value, base_unit, factor) 或 None。"""
    key = norm_unit(unit)
    if key not in UNITS:
        return None
    info = UNITS[key]
    return value * info["factor"], info["base"], info["factor"]


# ---------------- 文本与数值 ----------------
NUM_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")
CELL_UNIT_RE = re.compile(
    r"^\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*([A-Za-zµμ°℃%/][A-Za-zµμ°℃%/·\^{-}0-9]*)\s*$")


def norm_text(s):
    if s is None:
        return ""
    s = unicodedata.normalize("NFKC", str(s))
    s = s.replace("\u2212", "-").replace("\u2013", "-").replace("\u2014", "-")
    s = s.replace("\u00a0", " ").replace("\u200b", "")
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


def parse_date(s):
    """尽量解析为 ISO 8601。返回 (iso, fmt, ambiguous)。"""
    t = norm_text(s)
    if not t:
        return None, None, False
    t = t.replace("/", "-").replace(".", "-")
    # 2026年12月01日
    m = re.match(r"^(\d{4})年(\d{1,2})月(\d{1,2})日", t)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            return datetime(y, mo, d).date().isoformat(), "YYYY年MM月DD日", False
        except Exception:
            return None, None, False
    parts = re.split(r"[-T ]", t)
    if len(parts) >= 3 and all(p.isdigit() for p in parts[:3]):
        a, b, c = int(parts[0]), int(parts[1]), int(parts[2])
        if len(parts[0]) == 4:
            y, mo, d = a, b, c
            fmt = "YYYY-MM-DD"
            amb = False
        else:
            y = c if c > 100 else (2000 + c)
            if a > 12 and b <= 12:
                d, mo, fmt, amb = a, b, "DD-MM-YYYY", False
            elif b > 12 and a <= 12:
                mo, d, fmt, amb = a, b, "MM-DD-YYYY", False
            elif a <= 12 and b <= 12:
                mo, d, fmt, amb = b, a, "DD-MM-YYYY(ambiguous)", True
            else:
                return None, None, False
        try:
            iso = datetime(y, mo, d).date().isoformat()
            return iso, fmt, amb
        except Exception:
            return None, None, False
    return None, None, False


def split_cell_unit(s):
    """单元格内嵌单位：'12.5 mg/L' -> (12.5, 'mg/L')。"""
    t = norm_text(s)
    m = CELL_UNIT_RE.match(t)
    if m:
        return float(m.group(1)), m.group(2)
    return None, None


def classify_missing(s):
    """返回缺失类型或 None。"""
    if s is None:
        return "blank"
    t = norm_text(s)
    low = t.lower()
    if low in MISSING_TOKENS:
        return MISSING_TOKENS[low]
    return None


# ---------------- 规则归一 ----------------
def guess_field_rules(fields, rules):
    """从 rules['fields'] 取每列规则；没有则返回空 dict。"""
    out = {}
    rf = (rules or {}).get("fields") or {}
    for f in fields:
        if f in rf:
            out[f] = rf[f]
    return out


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


# ---------------- 主清洗 ----------------
def clean_table(table, rules, table_name="table"):
    """对一张表做完整清洗，返回 {cleaned, issues, actions, conversions, stats}。"""
    header = table.get("header") or []
    rows = table.get("rows") or []
    issues = []
    actions = []
    conversions = []
    cleaned = []

    fr = guess_field_rules(header, rules)
    # 1) 文本规范化 + 缺失分类
    prep = []
    for ridx, row in enumerate(rows):
        rec, flags = {}, []
        for col in header:
            v = row.get(col, "")
            t = norm_text(v)
            rec[col] = t
        prep.append(rec)

    # 2) 逐列：日期 / 数值（含内嵌单位）
    col_kind = {}
    for col in header:
        nums, dates, miss = [], [], 0
        sample = []
        for rec in prep:
            raw = rec[col]
            kind = classify_missing(raw)
            if kind:
                miss += 1
                continue
            n = parse_number(raw)
            if n is not None:
                nums.append(n)
                sample.append("num")
                continue
            iso, fmt, amb = parse_date(raw)
            if iso:
                dates.append(iso)
                sample.append("date")
                continue
            n2, u2 = split_cell_unit(raw)
            if n2 is not None:
                nums.append(n2)
                sample.append("num_unit")
                continue
            sample.append("text")
        n_num = sample.count("num") + sample.count("num_unit")
        n_date = sample.count("date")
        nonmiss = max(1, len([x for x in sample]))
        if n_num >= max(1, 0.5 * nonmiss):
            col_kind[col] = "numeric"
        elif n_date >= max(1, 0.5 * nonmiss):
            col_kind[col] = "date"
        else:
            col_kind[col] = "text"

    # 3) 生成清洗记录
    unit_cols = [c for c in header if str(c).strip().lower() in ("unit", "units", "uom", "单位")]
    for ridx, rec in enumerate(prep):
        out = {}
        flags = []
        for col in header:
            raw = rec[col]
            kind = classify_missing(raw)
            rule = fr.get(col, {})
            if kind:
                flags.append({"field": col, "flag": "missing:" + kind, "action": "kept_empty"})
                out[col] = None
                continue
            if col_kind[col] == "numeric":
                n = parse_number(raw)
                unit_src = None
                if n is None:
                    n, unit_src = split_cell_unit(raw)
                if n is None:
                    flags.append({"field": col, "flag": "non_numeric_in_numeric_col", "action": "kept_raw"})
                    out[col] = raw
                    continue
                # 单位换算
                row_unit = None
                if unit_cols:
                    row_unit = norm_text(rec.get(unit_cols[0], "")) or None
                unit_to_use = unit_src or row_unit or rule.get("unit")
                if unit_to_use:
                    conv = convert_unit(n, unit_to_use)
                    if conv and conv[2] != 1.0:
                        base_v, base_u, factor = conv
                        conversions.append({
                            "row": ridx, "field": col, "original_value": n,
                            "original_unit": unit_to_use, "converted_value": round(base_v, 12),
                            "converted_unit": base_u, "factor": factor})
                        flags.append({"field": col, "flag": "unit_converted", "action": "multiply_by_%g" % factor})
                        n = base_v
                    elif conv:
                        pass
                # QC 上下限
                if rule.get("min") is not None and n < rule["min"]:
                    flags.append({"field": col, "flag": "out_of_range_low", "action": "flagged_kept",
                                  "rule": "min=%s" % rule.get("min")})
                if rule.get("max") is not None and n > rule["max"]:
                    flags.append({"field": col, "flag": "out_of_range_high", "action": "flagged_kept",
                                  "rule": "max=%s" % rule.get("max")})
                out[col] = n
            elif col_kind[col] == "date":
                iso, fmt, amb = parse_date(raw)
                if iso:
                    if amb:
                        flags.append({"field": col, "flag": "ambiguous_date", "action": "parsed_as_DD_MM_YYYY"})
                    if iso != raw:
                        flags.append({"field": col, "flag": "date_normalized", "action": "ISO8601"})
                    out[col] = iso
                else:
                    flags.append({"field": col, "flag": "unparsed_date", "action": "kept_raw"})
                    out[col] = raw
            else:
                out[col] = raw
        out["_row_id"] = ridx + 1
        out["_flags"] = flags
        cleaned.append(out)

    # 4) 异常（分布诊断，仅对数值列，且规则未给上下限时）
    for col in header:
        if col_kind[col] != "numeric":
            continue
        rule = fr.get(col, {})
        has_bounds = rule.get("min") is not None or rule.get("max") is not None
        if has_bounds:
            continue
        vals = [(r["_row_id"], r[col]) for r in cleaned if isinstance(r.get(col), (int, float))]
        arr = [v for _, v in vals]
        idxs = robust_outliers(arr)
        for i in idxs:
            rid, v = vals[i]
            for r in cleaned:
                if r["_row_id"] == rid:
                    r["_flags"].append({"field": col, "flag": "statistical_outlier", "action": "flagged_kept",
                                        "rule": "MAD>6"})

    # 5) 去重
    key_cols = (rules or {}).get("key")
    if not key_cols or not all(k in header for k in key_cols):
        key_cols = [header[0]] if header else []
    dup_groups = []
    seen = {}
    for r in cleaned:
        k = tuple(
            (str(r[c]).strip().lower() if r.get(c) is not None else "")
            for c in key_cols)
        if all(x == "" for x in k):
            continue
        if k in seen:
            first = seen[k]
            exact = all(str(r.get(c)).strip() == str(first.get(c)).strip() for c in header)
            r["_dup_of"] = first["_row_id"]
            r["_dup_kind"] = "exact" if exact else "near"
            r["_flags"].append({"field": ",".join(key_cols), "flag": "duplicate_" + ("exact" if exact else "near"),
                                "action": "kept_first_row_%d" % first["_row_id"]})
            dup_groups.append({"key": list(k), "rows": [first["_row_id"], r["_row_id"]],
                               "kind": "exact" if exact else "near"})
        else:
            seen[k] = r
            r["_dup_of"] = None
            r["_dup_kind"] = None

    # 6) 汇总
    kept = [r for r in cleaned if not r.get("_dup_of")]
    stats = {
        "n_rows_input": len(rows),
        "n_rows_kept": len(kept),
        "n_duplicates": len(cleaned) - len(kept),
        "n_fields": len(header),
    }
    return {"cleaned": cleaned, "kept": kept, "issues": issues, "actions": actions,
            "conversions": conversions, "dup_groups": dup_groups, "stats": stats,
            "col_kind": col_kind}
