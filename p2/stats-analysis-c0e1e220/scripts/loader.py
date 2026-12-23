#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""输入发现与读取：CSV/TSV/TXT、SQLite 数据库、JSON 表格。

不假设文件名；递归扫描 /input，按内容识别（编码、分隔符、SQLite 文件头）。
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import sqlite3

META_NAMES = {"case.json", "task.md", "readme.md", "dictionary.json", "data_dictionary.json",
              "dictionary.md", "codebook.json", "codebook.md", "rules.json", "qc_rules.json",
              "field_rules.json", "output_contract.json", "manifest.json", "schema.json",
              "workorder.json", "env.json", "requirements.yaml", "resources.yaml"}


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def read_text_bytes(path):
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "utf-8", "gb18030", "cp1252", "latin-1"):
        try:
            return raw.decode(enc), enc
        except Exception:
            continue
    return raw.decode("utf-8", "replace"), "utf-8-replace"


def _is_sqlite(path):
    try:
        with open(path, "rb") as f:
            return f.read(16).startswith(b"SQLite format 3")
    except Exception:
        return False


def _sniff_delimiter(text):
    lines = [l for l in text.splitlines()[:30] if l.strip()]
    if not lines:
        return ","
    cands = [",", "\t", ";", "|"]
    best, best_score = ",", -1
    for d in cands:
        counts = [l.count(d) for l in lines]
        nz = [c for c in counts if c > 0]
        if not nz:
            continue
        # 一致性：众数频次占比 + 平均列数
        from collections import Counter
        mode, freq = Counter(counts).most_common(1)[0]
        score = (freq / len(counts)) * 10 + mode
        if score > best_score:
            best, best_score = d, score
    return best


def read_delimited(path, max_rows=200000):
    text, enc = read_text_bytes(path)
    text = text.replace("\x00", "")
    delim = _sniff_delimiter(text)
    reader = csv.reader(io.StringIO(text), delimiter=delim)
    rows = []
    for i, r in enumerate(reader):
        if i > max_rows:
            break
        rows.append([("" if c is None else str(c)).strip() for c in r])
    # 去掉全空行
    rows = [r for r in rows if any(c != "" for c in r)]
    notes = []
    if not rows:
        return {"name": os.path.basename(path), "path": path, "kind": "csv",
                "header": [], "rows": [], "error": "空文件", "notes": notes,
                "encoding": enc, "delimiter": delim}
    header_raw = rows[0]
    data = rows[1:]
    ncol = max(len(r) for r in rows)
    # 若首行看起来是数据而不是表头（全为数值），生成列名
    def looks_numeric(s):
        try:
            float(s.replace(",", ""))
            return True
        except Exception:
            return False
    if header_raw and sum(1 for c in header_raw if looks_numeric(c)) >= max(1, len([c for c in header_raw if c])) * 0.6:
        header = ["col_%d" % (i + 1) for i in range(len(header_raw))]
        data = [header_raw] + data
        notes.append("首行看似数据，按无表头处理并生成列名 col_1..")
    else:
        header = [c if c != "" else "col_%d" % (i + 1) for i, c in enumerate(header_raw)]
    header = _dedup_names(header)
    # 补齐/截断
    norm = []
    for r in data:
        if len(r) < len(header):
            r = r + [""] * (len(header) - len(r))
        elif len(r) > len(header):
            notes.append("存在多于表头列的行，多余列已截断（行 %d）" % (len(norm) + 2))
            r = r[:len(header)]
        norm.append(r)
    return {"name": os.path.basename(path), "path": path, "kind": "csv",
            "header": header, "rows": norm, "notes": notes,
            "encoding": enc, "delimiter": delim}


def _dedup_names(names):
    out, seen = [], {}
    for n in names:
        n = (n or "").strip()
        if n in seen:
            seen[n] += 1
            out.append("%s_%d" % (n, seen[n]))
        else:
            seen[n] = 0
            out.append(n)
    return out


def read_sqlite(path, max_rows=200000):
    tables = []
    try:
        con = sqlite3.connect("file:%s?mode=ro" % path.replace("\\", "/"), uri=True)
    except Exception:
        con = sqlite3.connect(path)
    try:
        cur = con.cursor()
        cur.execute("SELECT type, name, sql FROM sqlite_master WHERE type IN ('table','view') "
                    "AND name NOT LIKE 'sqlite_%' ORDER BY name")
        objs = cur.fetchall()
        for typ, name, sql in objs:
            try:
                cur.execute('SELECT * FROM "%s" LIMIT ?' % name.replace('"', '""'), (max_rows,))
                cols = [d[0] for d in cur.description] if cur.description else []
                rows = []
                for r in cur.fetchall():
                    rows.append(["" if v is None else str(v) for v in r])
                cur.execute('SELECT COUNT(*) FROM "%s"' % name.replace('"', '""'))
                total = cur.fetchone()[0]
                tables.append({"name": "%s:%s" % (os.path.basename(path), name),
                               "path": path, "kind": "sqlite", "db_table": name,
                               "header": _dedup_names(cols), "rows": rows,
                               "total_rows": total,
                               "sql": "SELECT * FROM \"%s\" LIMIT %d" % (name, max_rows),
                               "schema": sql, "notes": [], "encoding": "-", "delimiter": "-"})
            except Exception as e:
                tables.append({"name": name, "path": path, "kind": "sqlite", "db_table": name,
                               "header": [], "rows": [], "error": str(e), "schema": sql,
                               "notes": []})
    finally:
        con.close()
    return tables


def _try_json_table(path):
    try:
        text, _ = read_text_bytes(path)
        d = json.loads(text)
    except Exception:
        return None
    if isinstance(d, list) and d and all(isinstance(x, dict) for x in d):
        header = []
        for x in d[:50]:
            for k in x.keys():
                if k not in header:
                    header.append(k)
        rows = [["" if x.get(h) is None else (json.dumps(x.get(h), ensure_ascii=False)
                                              if isinstance(x.get(h), (list, dict)) else str(x.get(h)))
                 for h in header] for x in d]
        return {"name": os.path.basename(path), "path": path, "kind": "json-table",
                "header": header, "rows": rows, "notes": [], "encoding": "utf-8", "delimiter": "-"}
    return None


def read_xlsx(path, max_rows=200000):
    """用标准库 zipfile + ElementTree 读取 .xlsx（不依赖 openpyxl）。

    返回表列表（每个 sheet 一张表，最多 5 个）；第一非空行作表头；
    共享字符串、内联字符串、数值三种单元格均支持。
    """
    import zipfile
    import xml.etree.ElementTree as ET
    NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    out = []
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        shared = []
        if "xl/sharedStrings.xml" in names:
            try:
                root = ET.fromstring(z.read("xl/sharedStrings.xml"))
                for si in root.findall("{%s}si" % NS):
                    shared.append("".join(t.text or "" for t in si.iter("{%s}t" % NS)))
            except Exception:
                shared = []
        sheets = sorted(n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
        for si, sname in enumerate(sheets[:5]):
            try:
                root = ET.fromstring(z.read(sname))
            except Exception:
                continue
            rows = []
            for row in root.iter("{%s}row" % NS):
                cells = {}
                for c in row.findall("{%s}c" % NS):
                    ref = c.get("r") or ""
                    letters = "".join(ch for ch in ref if ch.isalpha())
                    col_idx = 0
                    for ch in letters:
                        col_idx = col_idx * 26 + (ord(ch.upper()) - 64)
                    if col_idx <= 0:
                        continue
                    t = c.get("t")
                    v = c.find("{%s}v" % NS)
                    if t == "s" and v is not None and v.text is not None:
                        try:
                            val = shared[int(v.text)]
                        except Exception:
                            val = ""
                    elif t == "inlineStr":
                        is_el = c.find("{%s}is" % NS)
                        val = "".join(x.text or "" for x in is_el.iter("{%s}t" % NS)) if is_el is not None else ""
                    else:
                        val = v.text if v is not None and v.text is not None else ""
                    cells[col_idx - 1] = val
                if cells:
                    width = max(cells) + 1
                    rows.append([cells.get(i, "") for i in range(width)])
            rows = [r for r in rows if any(str(x).strip() for x in r)]
            if len(rows) < 2:
                continue
            header = [str(x).strip() for x in rows[0]]
            body = [(list(r) + [""] * len(header))[:len(header)] for r in rows[1:max_rows + 1]]
            nm = os.path.basename(path) if len(sheets) == 1 else "%s:sheet%d" % (os.path.basename(path), si + 1)
            out.append({"name": nm, "path": path, "kind": "xlsx", "header": header, "rows": body,
                        "notes": ["xlsx 由标准库读取（sheet %d）" % (si + 1)], "sheet_index": si + 1})
    return out


def discover(indir):
    """扫描目录。返回 dict: case, case_path, task_md, tables, meta_docs, files。"""
    case = {}
    case_path = None
    task_md = None
    tables = []
    meta_docs = {}
    all_files = []
    for root, dirs, files in os.walk(indir):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__", "node_modules")]
        for fn in sorted(files):
            p = os.path.join(root, fn)
            all_files.append(p)
            base = fn.lower()
            if base == "case.json":
                case_path = p
                try:
                    case = json.loads(read_text_bytes(p)[0])
                    if not isinstance(case, dict):
                        case = {"case": case}
                except Exception as e:
                    case = {"_parse_error": str(e)}
                continue
            if base == "task.md" and task_md is None:
                task_md = p
                continue
            if base in META_NAMES or base.endswith((".md", ".yaml", ".yml", ".txt")):
                if base.endswith((".json",)):
                    try:
                        meta_docs[fn] = json.loads(read_text_bytes(p)[0])
                    except Exception:
                        pass
                elif base.endswith((".md",)) and base not in ("task.md",):
                    meta_docs[fn] = read_text_bytes(p)[0]
                continue
            low = base
            if low.endswith((".xlsx", ".xlsm")):
                try:
                    tabs = read_xlsx(p)
                    if tabs:
                        tables.extend(tabs)
                    else:
                        meta_docs.setdefault(fn, "（xlsx 无有效数据表）")
                except Exception as e:
                    tables.append({"name": fn, "path": p, "kind": "xlsx", "header": [],
                                   "rows": [], "error": str(e), "notes": []})
                continue
            if low.endswith((".csv", ".tsv", ".psv")):
                try:
                    tables.append(read_delimited(p))
                except Exception as e:
                    tables.append({"name": fn, "path": p, "kind": "csv", "header": [],
                                   "rows": [], "error": str(e), "notes": []})
                continue
            if low.endswith((".db", ".sqlite", ".sqlite3")) or _is_sqlite(p):
                try:
                    tables.extend(read_sqlite(p))
                except Exception as e:
                    tables.append({"name": fn, "path": p, "kind": "sqlite", "header": [],
                                   "rows": [], "error": str(e), "notes": []})
                continue
            if low.endswith(".json"):
                t = _try_json_table(p)
                if t:
                    tables.append(t)
                else:
                    try:
                        meta_docs[fn] = json.loads(read_text_bytes(p)[0])
                    except Exception:
                        pass
                continue
            if low.endswith(".txt") and not low.startswith("requirements"):
                # 可能是 tab/逗号分隔的表格；行数>1 且列数一致时当表
                try:
                    t = read_delimited(p)
                    if t.get("header") and len(t.get("rows") or []) >= 1 and len(t["header"]) >= 2:
                        tables.append(t)
                except Exception:
                    pass
    # environment/resources.yaml 中声明的数据路径（相对 /input 或绝对路径），用于数据不在 /input 内的布局
    seen_paths = set(os.path.abspath(f) for f in all_files)
    res_yaml = []
    for root, dirs, files in os.walk(indir):
        for fn in files:
            if fn.lower() in ("resources.yaml", "resources.yml"):
                res_yaml.append(os.path.join(root, fn))
    for extra in (os.path.join(os.path.dirname(os.path.abspath(indir)), "environment", "resources.yaml"),
                  "/environment/resources.yaml", "/app/environment/resources.yaml"):
        if os.path.isfile(extra) and extra not in res_yaml:
            res_yaml.append(extra)
    for yf in res_yaml:
        try:
            txt = read_text_bytes(yf)[0]
        except Exception:
            continue
        base_dir = indir
        for m in re.finditer(r"^\s*[-]?\s*path\s*:\s*[\"']?([^\"'\n#]+)", txt, flags=re.M):
            cand = m.group(1).strip()
            if not cand:
                continue
            cp = cand if os.path.isabs(cand) else os.path.join(base_dir, cand)
            if not os.path.exists(cp) or os.path.abspath(cp) in seen_paths:
                continue
            try:
                low2 = os.path.basename(cp).lower()
                if low2.endswith((".csv", ".tsv", ".psv")):
                    tables.append(read_delimited(cp))
                elif low2.endswith(".xlsx") or low2.endswith(".xlsm"):
                    tables.extend(read_xlsx(cp))
                elif low2.endswith((".db", ".sqlite", ".sqlite3")) or _is_sqlite(cp):
                    tables.extend(read_sqlite(cp))
                elif low2.endswith(".json"):
                    t = _try_json_table(cp)
                    if t:
                        tables.append(t)
                seen_paths.add(os.path.abspath(cp))
                all_files.append(cp)
            except Exception:
                pass
    return {"case": case, "case_path": case_path, "task_md": task_md,
            "tables": tables, "meta_docs": meta_docs, "files": all_files}


def gather_hints(case, meta_docs):
    """从 case.json 与字典/规则文件里抽取字段规则、单位、缺失码、问题清单、输出契约。"""
    hints = {"fields": {}, "missing_tokens": [], "sentinels": [], "units": {},
             "renames": {}, "key": None, "questions": [], "output_contract": None,
             "task_text": "", "valid_ranges": {}, "group_col": None, "target": None}
    if not isinstance(case, dict):
        case = {}

    # 汇整任务文本
    chunks = []
    for k in ("task", "task_text", "question", "prompt", "instructions", "description",
              "background", "scenario"):
        v = case.get(k)
        if isinstance(v, str):
            chunks.append(v)
        elif isinstance(v, list):
            chunks.extend(str(x) for x in v)
    for k in ("questions", "tasks", "subquestions", "requirements", "goals"):
        v = case.get(k)
        if isinstance(v, list):
            for q in v:
                if isinstance(q, str):
                    hints["questions"].append(q)
                    chunks.append(q)
                elif isinstance(q, dict):
                    qt = q.get("question") or q.get("text") or q.get("task") or \
                         q.get("prompt") or json.dumps(q, ensure_ascii=False)
                    hints["questions"].append(str(qt))
                    chunks.append(str(qt))
        elif isinstance(v, str):
            hints["questions"].append(v)
            chunks.append(v)
    hints["task_text"] = "\n".join(chunks)

    if case.get("output_contract") is not None:
        hints["output_contract"] = case.get("output_contract")

    def merge(obj):
        if not isinstance(obj, dict):
            return
        for k in ("fields", "field_rules", "columns", "variables"):
            v = obj.get(k)
            if isinstance(v, dict):
                for f, r in v.items():
                    if isinstance(r, dict):
                        hints["fields"].setdefault(f, {}).update(r)
                    else:
                        hints["fields"].setdefault(f, {})["description"] = r
            elif isinstance(v, list):
                for item in v:
                    if isinstance(item, dict):
                        nm = item.get("name") or item.get("column") or item.get("field")
                        if nm:
                            hints["fields"].setdefault(nm, {}).update(item)
        for k in ("missing_values", "missing_codes", "na_values", "na_tokens", "missing"):
            v = obj.get(k)
            if isinstance(v, list):
                hints["missing_tokens"].extend(str(x) for x in v)
        for k in ("sentinels", "sentinel_values"):
            v = obj.get(k)
            if isinstance(v, list):
                hints["sentinels"].extend(v)
                hints["missing_tokens"].extend(str(x) for x in v)
        for k in ("units", "unit"):
            v = obj.get(k)
            if isinstance(v, dict):
                hints["units"].update({str(a): str(b) for a, b in v.items()})
        for k in ("renames", "aliases", "column_map", "name_map"):
            v = obj.get(k)
            if isinstance(v, dict):
                hints["renames"].update({str(a): str(b) for a, b in v.items()})
        for k in ("key", "primary_key", "id_column", "id_col"):
            if obj.get(k):
                hints["key"] = obj[k] if isinstance(obj[k], list) else [obj[k]]
        for k in ("group_column", "group_col", "group", "by"):
            if isinstance(obj.get(k), str):
                hints["group_col"] = hints["group_col"] or obj[k]
        for k in ("target", "outcome", "response", "label", "dependent"):
            if isinstance(obj.get(k), str):
                hints["target"] = hints["target"] or obj[k]
        for k in ("valid_ranges", "ranges", "qc_rules", "constraints"):
            v = obj.get(k)
            if isinstance(v, dict):
                for f, r in v.items():
                    if isinstance(r, dict):
                        hints["valid_ranges"].setdefault(f, {}).update(r)
        if obj.get("output_contract") is not None and hints["output_contract"] is None:
            hints["output_contract"] = obj.get("output_contract")

    merge(case)
    for name, doc in (meta_docs or {}).items():
        if isinstance(doc, dict):
            merge(doc)
        elif isinstance(doc, str) and name.lower().startswith(("dictionary", "codebook")):
            # 简单解析 markdown 字典表：| 字段 | 单位 | 缺失码 | 范围 |
            pass
    # 去重非法 token
    hints["missing_tokens"] = sorted(set(t for t in hints["missing_tokens"] if t != ""))
    return hints


def load_table(table):
    """把原始字符串表转成 records（dict 列表）与列序。"""
    header = table.get("header") or []
    rows = table.get("rows") or []
    recs = []
    for r in rows:
        recs.append({h: (r[i] if i < len(r) else "") for i, h in enumerate(header)})
    return header, recs
