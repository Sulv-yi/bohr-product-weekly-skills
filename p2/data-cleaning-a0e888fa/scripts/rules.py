#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""配置发现与解析：数据字典 / per-metric QC 规则 / 清洗工单。

仅标准库。支持 JSON、Markdown 表格、CSV/TSV 规则表、YAML 浅解析。
所有解析尽量宽松：字段别名、顶层键别名、嵌套结构都做归一化，
解析不到就返回空，不抛异常。

对外：
  collect_configs(indir, skip_paths) -> (rules, notes)
  rules 结构:
    {"fields": {col: rule}, "metrics": {metric: rule}, "metric_column": str|None,
     "key": [col]|None, "sentinels": [tok], "missing_tokens": {tok: kind},
     "date_format": "DMY"|"MDY"|None, "workorder_text": str|None,
     "sources": [...], "raw_workorder": ...}
"""
import csv
import io
import json
import os
import re

CONFIG_HINTS = (
    "dict", "dictionary", "schema", "codebook", "fields", "variables", "metadata",
    "rule", "rules", "qc", "quality", "workorder", "work_order", "work-order",
    "constraint", "constraints", "spec", "readme", "notes", "protocol", "sop",
    "字典", "字段", "规则", "工单", "约束", "质量", "说明", "变量",
)
DATA_EXTS = (".csv", ".tsv", ".txt", ".json", ".md", ".yaml", ".yml", ".ini", ".xlsx")

# ---------- 字段规则别名 ----------
FIELD_ALIASES = {
    "type": ("type", "dtype", "datatype", "data_type", "数据类型", "类型"),
    "unit": ("unit", "units", "canonical_unit", "target_unit", "base_unit", "standard_unit",
             "单位", "基准单位", "目标单位", "标准单位"),
    "min": ("min", "minimum", "qc_min", "valid_min", "min_valid", "lower", "lower_bound",
            "lo", "最小值", "下限", "qc_lower", "min_allowed"),
    "max": ("max", "maximum", "qc_max", "valid_max", "max_valid", "upper", "upper_bound",
            "hi", "最大值", "上限", "qc_upper", "max_allowed"),
    "allowed": ("allowed", "allowed_values", "enum", "enums", "categories", "valid_values",
                "枚举", "允许值"),
    "role": ("role", "key", "角色"),
    "required": ("required", "non_null", "not_null", "必填"),
    "description": ("description", "desc", "definition", "meaning", "说明", "描述", "含义", "定义"),
    "metric": ("metric", "analyte", "indicator", "measure", "测量项目", "指标"),
    "field": ("field", "column", "col", "name", "variable", "字段", "字段名", "列名", "列", "变量"),
}

METRIC_COL_HINTS = ("metric", "analyte", "indicator", "measure", "measurement", "parameter",
                    "variable", "item", "compound", "assay", "指标", "分析物", "项目",
                    "检测项目", "变量", "参数")
VALUE_COL_HINTS = ("value", "result", "measurement", "reading", "conc", "concentration",
                   "值", "结果", "测定值", "测量值", "浓度", "数值")
UNIT_COL_HINTS = ("unit", "units", "uom", "单位", "测量单位")
DATE_COL_HINTS = ("date", "time", "day", "日期", "时间")

TOP_FIELDS = ("fields", "field_rules", "columns", "variables", "metrics", "measures",
              "field_specs", "字段", "字段规则", "变量")
TOP_KEY = ("key", "primary_key", "primary_keys", "dedup_key", "unique_key", "主键", "唯一键")
TOP_SENTINEL = ("sentinels", "sentinel_values", "missing_codes", "missing_values",
                "missing_tokens", "哨兵", "缺失码")
TOP_WORKORDER = ("workorder", "work_order", "workorder_text", "instructions", "tasks", "工单")
TOP_METRIC_COL = ("metric_column", "metric_col", "metric_field", "analyte_column",
                  "metric_key", "指标列", "分析物列")
TOP_DATE_FMT = ("date_format", "date_formats", "日期格式")


# ---------- 通用工具 ----------
def _norm(s):
    return re.sub(r"\s+", " ", str(s)).strip().lower()


def _num(v):
    """把规则的 min/max 等转 float；失败返回 None。"""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    t = str(v).strip().replace(",", "")
    m = re.match(r"^[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?$", t)
    if m:
        try:
            return float(t)
        except Exception:
            return None
    return None


def _as_list(v):
    if v is None:
        return []
    if isinstance(v, (list, tuple, set)):
        return [str(x).strip() for x in v if str(x).strip()]
    if isinstance(v, str):
        parts = re.split(r"[;,/|、\s]+", v)
        return [p.strip() for p in parts if p.strip()]
    return [str(v)]


def normalize_rule(d):
    """把任意字段规则 dict 归一化为 {type,unit,min,max,allowed,role,required,description,field}。"""
    if not isinstance(d, dict):
        return {}
    out = {}
    low = {_norm(k): k for k in d}
    for canon, aliases in FIELD_ALIASES.items():
        for a in aliases:
            k = low.get(_norm(a))
            if k is not None and d.get(k) not in (None, ""):
                out[canon] = d.get(k)
                break
    if "min" in out:
        out["min"] = _num(out["min"])
    if "max" in out:
        out["max"] = _num(out["max"])
    if "allowed" in out:
        out["allowed"] = _as_list(out["allowed"])
    if "required" in out:
        v = out["required"]
        if isinstance(v, str):
            out["required"] = v.strip().lower() in ("1", "true", "yes", "y", "是", "必填")
        else:
            out["required"] = bool(v)
    if "type" in out:
        out["type"] = _norm(out["type"])
    if "role" in out:
        out["role"] = _norm(out["role"])
    return out


def _extract_field_map(obj):
    """从嵌套 dict 中找 fields/metrics 映射（支持 dict 映射与 list 对象两种形式）。"""
    fields = {}
    metrics = {}
    if not isinstance(obj, dict):
        return fields, metrics

    def add(target, name, rule):
        if not name:
            return
        name = str(name).strip()
        if not isinstance(rule, dict):
            rule = {"description": str(rule)}
        nr = normalize_rule(rule)
        if target is metrics:
            nr = dict(nr)
            f = rule.get("field") or rule.get("column") or rule.get("value_field")
            if f:
                nr["field"] = str(f).strip()
        if name in target:
            target[name].update({k: v for k, v in nr.items() if v is not None})
        else:
            target[name] = nr

    for top in TOP_FIELDS:
        v = obj.get(top)
        if isinstance(v, dict):
            for name, rule in v.items():
                if isinstance(rule, dict):
                    # metrics 容器里的项按 metric 处理；fields 容器按字段处理
                    if top in ("metrics", "measures"):
                        add(metrics, name, rule)
                    else:
                        add(fields, name, rule)
        elif isinstance(v, list):
            for item in v:
                if not isinstance(item, dict):
                    continue
                name = (item.get("name") or item.get("field") or item.get("column")
                        or item.get("variable") or item.get("metric"))
                if name:
                    if top in ("metrics", "measures"):
                        add(metrics, name, item)
                    else:
                        add(fields, name, item)
    return fields, metrics


def _merge_into(out, obj):
    """把一个已解析的配置 dict 合并进 out（rules）。"""
    if not isinstance(obj, dict):
        return
    f, m = _extract_field_map(obj)
    for k, v in f.items():
        out["fields"].setdefault(k, {}).update({kk: vv for kk, vv in v.items() if vv is not None})
    for k, v in m.items():
        out["metrics"].setdefault(k, {}).update({kk: vv for kk, vv in v.items() if vv is not None})
    low = {_norm(k): k for k in obj}
    for a in TOP_KEY:
        k = low.get(_norm(a))
        if k is not None and obj.get(k):
            v = obj[k]
            out["key"] = [str(x).strip() for x in (v if isinstance(v, list) else [v])]
            break
    for a in TOP_SENTINEL:
        k = low.get(_norm(a))
        if k is not None and obj.get(k):
            v = obj[k]
            if isinstance(v, dict):
                for tok, kind in v.items():
                    out["missing_tokens"][str(tok).strip()] = _norm(kind)
            else:
                for tok in _as_list(v):
                    out["missing_tokens"][tok] = "sentinel"
            break
    for a in TOP_METRIC_COL:
        k = low.get(_norm(a))
        if k is not None and isinstance(obj.get(k), str) and obj[k].strip():
            out["metric_column"] = obj[k].strip()
            break
    for a in TOP_DATE_FMT:
        k = low.get(_norm(a))
        if k is not None and obj.get(k):
            out["date_format"] = str(obj[k])
            break
    for a in TOP_WORKORDER:
        k = low.get(_norm(a))
        if k is not None and obj.get(k):
            v = obj[k]
            if isinstance(v, str):
                out["workorder_text"] = v
            elif isinstance(v, (list, dict)):
                out["workorder_text"] = json.dumps(v, ensure_ascii=False, indent=1)
            break
    # 顶层直接就是字段名映射（{"value": {"unit": "mg/L", "min": 0}}）也接受
    for k, v in obj.items():
        if isinstance(v, dict) and k not in ("fields", "field_rules", "columns", "variables",
                                              "metrics", "measures", "output_contract", "configuration"):
            nr = normalize_rule(v)
            if nr:
                out["fields"].setdefault(str(k).strip(), {}).update(
                    {kk: vv for kk, vv in nr.items() if vv is not None})


# ---------- Markdown / CSV 表格解析 ----------
def _split_md_row(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def _is_md_sep(cells):
    return all(re.match(r"^:?-{2,}:?$", c.strip().replace(" ", "")) for c in cells if c.strip() != "") and any(cells)


def parse_md_tables(text):
    """解析 markdown 文本中的所有表格为 list[dict]（键为表头）。"""
    tables = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        if "|" in lines[i] and i + 1 < len(lines) and "|" in lines[i + 1]:
            sep = _split_md_row(lines[i + 1])
            if _is_md_sep(sep):
                header = _split_md_row(lines[i])
                rows = []
                j = i + 2
                while j < len(lines) and "|" in lines[j] and lines[j].strip():
                    cells = _split_md_row(lines[j])
                    if len(cells) < len(header):
                        cells = cells + [""] * (len(header) - len(cells))
                    rows.append({header[k]: cells[k] for k in range(len(header))})
                    j += 1
                tables.append({"header": header, "rows": rows})
                i = j
                continue
        i += 1
    return tables


def _col_by_alias(header, aliases):
    names = {_norm(a) for a in aliases}
    for h in header:
        if _norm(h) in names:
            return h
    return None


def table_to_config(tbl):
    """把一张规则表（list[dict]）转成 {"fields": {...}} 或 {"metrics": {...}}。"""
    header = tbl.get("header") or []
    rows = tbl.get("rows") or []
    if not header or not rows:
        return None
    field_col = _col_by_alias(header, FIELD_ALIASES["field"])
    metric_col = _col_by_alias(header, FIELD_ALIASES["metric"])
    if field_col and metric_col and field_col != metric_col:
        kind, name_col, value_field_col = "metric", metric_col, field_col
    elif metric_col and not field_col:
        kind, name_col, value_field_col = "metric", metric_col, None
    elif field_col:
        kind, name_col, value_field_col = "field", field_col, None
    else:
        # 没有明确字段列/指标列：取第一列作名字列，仅当能解析出规则时接受
        kind, name_col, value_field_col = "field", header[0], None
    out_map = {}
    recognized = 0
    for r in rows:
        name = str(r.get(name_col) or "").strip()
        if not name:
            continue
        nr = normalize_rule(r)
        nr.pop("field", None)
        if not nr:
            continue
        recognized += 1
        if kind == "metric" and value_field_col is not None:
            vf = str(r.get(value_field_col) or "").strip()
            if vf:
                nr["field"] = vf
        if name in out_map:
            out_map[name].update({k: v for k, v in nr.items() if v is not None})
        else:
            out_map[name] = nr
    if not recognized:
        return None
    if kind == "metric":
        return {"metrics": out_map}
    return {"fields": out_map}


def parse_csv_config(path):
    raw = open(path, "rb").read()
    text = None
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except Exception:
            continue
    if text is None:
        return None
    first = text.splitlines()[0] if text.splitlines() else ""
    delim = max([",", "\t", ";", "|"], key=lambda d: first.count(d))
    rows = list(csv.reader(io.StringIO(text), delimiter=delim))
    rows = [r for r in rows if any((c or "").strip() for c in r)]
    if len(rows) < 2:
        return None
    header = [c.strip() for c in rows[0]]
    recs = []
    for r in rows[1:]:
        r = list(r) + [""] * (len(header) - len(r))
        recs.append({header[i]: r[i] for i in range(len(header))})
    return table_to_config({"header": header, "rows": recs})


# ---------- YAML 浅解析 ----------
def new_rules():
    return {
        "fields": {}, "metrics": {}, "metric_column": None, "key": None,
        "sentinels": [], "missing_tokens": {}, "date_format": None,
        "workorder_text": None, "sources": [], "notes": [], "config_files": [],
    }



def parse_simple_yaml(text):
    """把简单缩进 YAML 解析为嵌套 dict/list；失败返回 None。"""
    lines = []
    for idx, ln in enumerate(text.splitlines()):
        if not ln.strip() or ln.lstrip().startswith("#"):
            continue
        indent = len(ln) - len(ln.lstrip(" "))
        lines.append((indent, ln.strip(), idx))
    if not lines:
        return None
    root = {}
    stack = [(-1, root, None)]   # (indent, container, key_in_parent)
    for i, (indent, content, _ln) in enumerate(lines):
        while len(stack) > 1 and indent <= stack[-1][0]:
            stack.pop()
        container = stack[-1][1]
        if content.startswith("- "):
            item = content[2:].strip()
            # 列表挂在父 key 下：把容器替换为 list
            if isinstance(container, dict) and stack[-1][2] is not None:
                parent = stack[-2][1] if len(stack) >= 2 else None
                # container 应为空 dict 占位；改成 list
                key = stack[-1][2]
                if parent is not None:
                    lst = []
                    if isinstance(parent, dict):
                        parent[key] = lst
                    stack[-1] = (stack[-1][0], lst, key)
                    container = lst
            if isinstance(container, list):
                container.append(item)
            continue
        if ":" not in content:
            continue
        k, _, v = content.partition(":")
        k, v = k.strip(), v.strip()
        if isinstance(container, list):
            # 列表里的 "- key: value" 映射项
            if not container or not isinstance(container[-1], dict):
                container.append({})
            item = container[-1]
            if v == "":
                child = {}
                item[k] = child
                stack.append((indent, child, None))
            else:
                item[k] = v
            continue
        if not isinstance(container, dict):
            continue
        if v == "":
            # 下一行若更深且是列表项 → list，否则 dict
            nxt_list = (i + 1 < len(lines) and lines[i + 1][0] > indent
                        and lines[i + 1][1].startswith("- "))
            child = [] if nxt_list else {}
            container[k] = child
            stack.append((indent, child, k))
        else:
            val = v.strip('"').strip("'")
            if val.lower() in ("true", "false"):
                val = val.lower() == "true"
            else:
                try:
                    val = int(val) if re.match(r"^[+-]?\d+$", val) else float(val)
                except Exception:
                    pass
            container[k] = val
    return root


# ---------- 单文件解析 ----------
def parse_config_file(path):
    """返回 (config_dict|None, kind, workorder_text|None, notes)。"""
    ext = os.path.splitext(path)[1].lower()
    notes = []
    try:
        raw = open(path, "rb").read()
    except Exception as e:
        return None, "error", None, [str(e)]
    is_workorder = any(w in os.path.basename(path).lower() for w in ("workorder", "work_order", "工单"))
    if ext == ".json":
        try:
            obj = json.loads(raw.decode("utf-8-sig", errors="replace"))
        except Exception as e:
            # 可能是 JSON 但被截断/带尾逗号：尝试宽松修复
            txt = raw.decode("utf-8-sig", errors="replace")
            obj = None
            try:
                obj = json.loads(re.sub(r",\s*([}\]])", r"\1", txt))
            except Exception:
                return None, "json-error", None, ["JSON 解析失败: %s" % e]
        if isinstance(obj, list):
            # 可能是 [{field/name, ...}] 规则列表
            cfg = table_to_config({"header": list(obj[0].keys()) if obj and isinstance(obj[0], dict) else [],
                                   "rows": [x for x in obj if isinstance(x, dict)]}) if obj else None
            return cfg, "json-list", None, notes
        if not isinstance(obj, dict):
            return None, "json", None, notes
        wo = None
        for a in TOP_WORKORDER:
            if isinstance(obj.get(a), str):
                wo = obj[a]
        return obj, "json", wo, notes
    # 文本类
    text = None
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except Exception:
            continue
    if text is None:
        return None, "text-error", None, ["无法解码"]
    if ext in (".md", ".markdown", ".txt"):
        tables = parse_md_tables(text)
        merged = {"fields": {}, "metrics": {}}
        got = False
        for t in tables:
            cfg = table_to_config(t)
            if cfg:
                got = True
                for k, v in (cfg.get("fields") or {}).items():
                    merged["fields"].setdefault(k, {}).update(v)
                for k, v in (cfg.get("metrics") or {}).items():
                    merged["metrics"].setdefault(k, {}).update(v)
        # 文本里可能还有 key: value 的规则（YAML 片段）
        if not got and ext in (".txt", ".md"):
            # 尝试 YAML
            if ":" in text and not text.lstrip().startswith("#"):
                y = parse_simple_yaml(text)
                if isinstance(y, dict):
                    _merge_into(merged, y)
                    got = bool(merged["fields"] or merged["metrics"])
        wo = text if is_workorder else None
        if ext == ".md" and ("workorder" in text.lower() or "工单" in text or True) and not wo:
            # 任何 markdown 里的 workorder 章节也抽出来
            m = re.search(r"(?im)^#{1,4}\s*(work\s*order|工单|清洗要求|任务要求|任务说明)[^\n]*\n(.*)", text)
            if m:
                wo = m.group(0)
        cfg = merged if got else None
        return cfg, "markdown" if got else "text", wo, notes
    if ext in (".yaml", ".yml"):
        y = parse_simple_yaml(text)
        if isinstance(y, dict):
            cfg = new_rules()
            _merge_into(cfg, y)
            has = bool(cfg.get("fields") or cfg.get("metrics") or cfg.get("key")
                       or cfg.get("missing_tokens") or cfg.get("sentinels") or cfg.get("workorder_text"))
            return (cfg if has else None), "yaml", None, notes
        return None, "yaml-error", None, notes
    if ext in (".csv", ".tsv"):
        cfg = parse_csv_config(path)
        return cfg, "csv", None, notes
    if ext == ".ini":
        d = {}
        for ln in text.splitlines():
            if "=" in ln and not ln.strip().startswith(("#", ";")):
                k, _, v = ln.partition("=")
                d[k.strip()] = v.strip()
        cfg = new_rules()
        _merge_into(cfg, d)
        return (cfg if (cfg.get("fields") or cfg.get("key")) else None), "ini", None, notes
    return None, "unknown", None, notes


# ---------- 汇总 ----------
def _merge_rules(dst, src):
    if not isinstance(src, dict):
        return
    for k, v in (src.get("fields") or {}).items():
        dst["fields"].setdefault(k, {}).update({kk: vv for kk, vv in v.items() if vv is not None})
    for k, v in (src.get("metrics") or {}).items():
        dst["metrics"].setdefault(k, {}).update({kk: vv for kk, vv in v.items() if vv is not None})
    for k in ("metric_column", "key", "date_format"):
        if src.get(k) and not dst.get(k):
            dst[k] = src[k]
    if src.get("sentinels"):
        for t in src["sentinels"]:
            if t not in dst["sentinels"]:
                dst["sentinels"].append(t)
    for tok, kind in (src.get("missing_tokens") or {}).items():
        dst["missing_tokens"].setdefault(tok, kind)
    if src.get("workorder_text") and not dst.get("workorder_text"):
        dst["workorder_text"] = src["workorder_text"]


def collect_configs(indir, skip_paths=(), case=None):
    """递归发现配置/工单文件并合并规则。返回 rules dict（新的）。"""
    rules = new_rules()
    skip = set(os.path.abspath(p) for p in skip_paths)
    # 1) case.json 自身
    if isinstance(case, dict):
        from_case = {}
        _merge_into(from_case, case)
        # case.json 里的 workorder
        for a in TOP_WORKORDER:
            if isinstance(case.get(a), str):
                from_case["workorder_text"] = case[a]
        _merge_rules(rules, from_case)
        if from_case.get("fields") or from_case.get("metrics") or from_case.get("key"):
            rules["sources"].append("case.json")
    # 2) 目录里的配置文件
    cand = []
    for dp, dn, fn in os.walk(indir):
        dn[:] = [d for d in dn if d not in (".git", "__pycache__", "node_modules")]
        for f in fn:
            p = os.path.abspath(os.path.join(dp, f))
            if p in skip:
                continue
            ext = os.path.splitext(f)[1].lower()
            if ext not in DATA_EXTS:
                continue
            base = os.path.basename(p).lower()
            if base in ("task.md", "case.json"):
                continue
            rel = os.path.relpath(p, indir)
            # candidate if name hints config, or it's md/yaml (tables are csv/tsv/txt/json)
            hinted = any(h in base for h in CONFIG_HINTS)
            if hinted or ext in (".md", ".yaml", ".yml", ".ini"):
                # skip obvious data-like json/csv handled elsewhere (they were in skip_paths anyway)
                if ext in (".csv", ".tsv", ".txt", ".json") and not hinted:
                    continue
                cand.append((rel, p))
            elif ext == ".json" and base not in ("case.json", "task.json", "package.json"):
                cand.append((rel, p))
    # order: dictionary/qc before workorder; stable by name
    cand.sort(key=lambda x: (x[0].lower()))
    seen = set()
    for rel, p in cand:
        if p in seen:
            continue
        seen.add(p)
        cfg, kind, wo, notes = parse_config_file(p)
        rules["config_files"].append({"file": rel, "kind": kind, "notes": notes})
        if cfg:
            _merge_rules(rules, cfg)
            rules["sources"].append(rel)
        if wo and not rules.get("workorder_text"):
            rules["workorder_text"] = wo
            rules["workorder_file"] = rel
    # 3) workorder.md 兜底
    if not rules.get("workorder_text"):
        for nm in ("workorder.md", "workorder.txt", "work_order.md", "工单.md", "workorder.json"):
            p = os.path.join(indir, nm)
            if os.path.exists(p):
                try:
                    txt = open(p, encoding="utf-8", errors="replace").read()
                    if nm.endswith(".json"):
                        try:
                            j = json.loads(txt)
                            txt = j.get("workorder") or j.get("text") or txt
                            if not isinstance(txt, str):
                                txt = json.dumps(txt, ensure_ascii=False, indent=1)
                        except Exception:
                            pass
                    rules["workorder_text"] = txt
                    rules["workorder_file"] = nm
                except Exception:
                    pass
                break
    # 4) sentinels 归一
    for tok in list(rules["missing_tokens"].keys()):
        if rules["missing_tokens"][tok] in ("sentinel", "missing", ""):
            rules["missing_tokens"][tok] = "sentinel"
    return rules


# ---------- workorder 要求抽取 ----------
def parse_workorder(text, header_all=()):
    """从工单文本抽取结构化要求（尽力而为，抽不到就不写）。"""
    req = {"has_workorder": bool(text), "output_files": [], "no_impute": None,
           "dedup": None, "keep": None, "target_units": [], "sentinels": [],
           "key": None, "flags": []}
    if not text:
        return req
    t = str(text)
    low = t.lower()
    # 输出文件名
    for m in re.finditer(r"[A-Za-z0-9_\-./]+\.(?:csv|json|md|tsv)", t):
        f = m.group(0).strip(".,;:()（）[]")
        if f not in req["output_files"]:
            req["output_files"].append(f)
    # 不插补
    if re.search(r"不(要做?|得)?插补|不填补|不得填补|do not impute|no imput|not impute|never impute|don't impute", low):
        req["no_impute"] = True
    # 去重
    if re.search(r"去重|重复记录|duplicate|dedup", low):
        req["dedup"] = True
    if re.search(r"保留(首次|首条|第一条|最先)|keep\s+(the\s+)?first|first\s+occurrence", low):
        req["keep"] = "first"
    elif re.search(r"保留(末次|末条|最后一条)|keep\s+(the\s+)?last|last\s+occurrence", low):
        req["keep"] = "last"
    # 目标单位：convert/换算/统一 + to
    for m in re.finditer(r"(?:convert|换算|统一|转(?:换)?(?:为|成)?|report(?:ed)?\s+(?:in|as))\s*(?:to|为|成|in|as|到)?\s*[`'\"]?([A-Za-zµμ%°℃/·^0-9\-]+)", t, re.I):
        u = m.group(1).strip("`'\".,;:()（）")
        if u and u.lower() not in ("the", "a", "an", "all", "csv", "json", "md", "table", "values") and u not in req["target_units"]:
            req["target_units"].append(u)
    # 哨兵值
    for m in re.finditer(r"(?:-\d{2,5}|-9{2,4})(?:\.0+)?", t):
        tok = m.group(0)
        if tok not in req["sentinels"] and tok not in ("-99",):
            req["sentinels"].append(tok)
    # 主键声明：'主键 sample_id' / 'primary key: id,time' / 'key = sample_id' / '按 sample_id 去重'
    cols_all = [h for h in (header_all or []) if h]
    for pat in (r"(?:主键|去重键|唯一键|primary\s*key|dedup\s*key|unique\s*key|key)\s*(?:为|是|:|：|=|键)?\s*`?([A-Za-z_][A-Za-z0-9_]*(?:\s*[,+/]\s*[A-Za-z_][A-Za-z0-9_]*)*)`?",
                r"(?:按|根据|using|by)\s+`?([A-Za-z_][A-Za-z0-9_]*(?:\s*[,+/]\s*[A-Za-z_][A-Za-z0-9_]*)*)`?\s*(?:列)?\s*(?:去重|dedup|unique)"):
        m = re.search(pat, t, re.I)
        if m:
            cands = [c.strip() for c in re.split(r"[,+/]", m.group(1)) if c.strip()]
            if cols_all:
                cands = [c for c in cands if c in cols_all]
            if cands:
                req["key"] = cands
                break
    cols = [h for h in header_all if h and h in t]
    if cols:
        req["mentioned_columns"] = cols
    return req


if __name__ == "__main__":
    import sys
    print(json.dumps(collect_configs(sys.argv[1] if len(sys.argv) > 1 else "."), ensure_ascii=False, indent=1)[:2000])
