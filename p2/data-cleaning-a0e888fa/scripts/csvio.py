#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""读取与修复：编码探测、mojibake 修复、分隔符探测、表格解析（含 xlsx）。仅标准库。"""
import csv
import io
import json
import os
import re
import zipfile
import xml.etree.ElementTree as ET

ENCODINGS = ["utf-8-sig", "utf-8", "gb18030", "big5", "cp1252", "latin-1", "utf-16"]
MOJIBAKE_MARKERS = ("Ã", "Â", "â€", "ï¿½", "Ð", "Ñ")


def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


def sniff_encoding(raw):
    """返回 (encoding, text, notes)。优先无 BOM 的合法 UTF-8；否则依次尝试 GB18030/Big5/UTF-16；最终 cp1252/latin-1。"""
    notes = []
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return "utf-16", raw.decode("utf-16", errors="replace"), notes + ["UTF-16 BOM 已识别"]
    if raw[:3] == b"\xef\xbb\xbf":
        return "utf-8-sig", raw.decode("utf-8-sig", errors="replace"), notes + ["检测到 UTF-8 BOM"]
    try:
        return "utf-8", raw.decode("utf-8"), notes
    except Exception:
        pass
    for enc in ("gb18030", "big5"):
        try:
            t = raw.decode(enc)
            return enc, t, notes + ["非 UTF-8，按 %s 解码（无替换字符）" % enc]
        except Exception:
            continue
    if raw.count(b"\x00") > len(raw) // 4:
        try:
            return "utf-16", raw.decode("utf-16"), notes + ["按 UTF-16 解码"]
        except Exception:
            pass
    for enc in ("cp1252", "latin-1"):
        try:
            t = raw.decode(enc)
            return enc, t, notes + ["非 UTF-8，按 %s 解码" % enc]
        except Exception:
            continue
    return "latin-1", raw.decode("latin-1", errors="replace"), notes + ["回退 latin-1（字节级保留）"]


def fix_mojibake(s):
    """把 latin-1 误解码的 UTF-8 文本还原（å¤§ -> 大）。无法还原原样返回。"""
    if not isinstance(s, str) or not any(m in s for m in MOJIBAKE_MARKERS):
        return s, False
    try:
        cand = s.encode("latin-1").decode("utf-8")
        if cand.count("\ufffd") == 0 and cand != s:
            return cand, True
    except Exception:
        pass
    try:
        cand = s.encode("cp1252").decode("utf-8")
        if cand.count("\ufffd") == 0 and cand != s:
            return cand, True
    except Exception:
        pass
    return s, False


def sniff_delimiter(text):
    head = "\n".join(text.splitlines()[:50])
    counts = {d: head.count(d) for d in [",", "\t", ";", "|"]}
    best = max(counts, key=lambda k: counts[k])
    if counts[best] == 0:
        return ","
    return best


def _dedup_header(names):
    seen, out = {}, []
    for i, n in enumerate(names):
        n = (n or "").strip().strip("\ufeff").strip('"').strip("'") or ("col_%d" % i)
        n = re.sub(r"\s+", " ", n)
        if n in seen:
            seen[n] += 1
            n = "%s_%d" % (n, seen[n])
        else:
            seen[n] = 1
        out.append(n)
    return out


def _xlsx_col_index(ref):
    """'AB12' -> 27 (0-based)。"""
    letters = re.match(r"^([A-Z]+)", ref or "")
    if not letters:
        return 0
    idx = 0
    for ch in letters.group(1):
        idx = idx * 26 + (ord(ch) - 64)
    return idx - 1


def parse_xlsx(path, name=None):
    """仅标准库读取 xlsx 的第一个工作表（或表头最像表的那张）。"""
    name = name or os.path.basename(path)
    notes = []
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"

    def text_of(el):
        return "".join(t.text or "" for t in el.iter(ns + "t"))

    try:
        z = zipfile.ZipFile(path)
    except Exception as e:
        return {"name": name, "path": path, "error": "xlsx 打开失败: %s" % e,
                "header": [], "rows": [], "notes": notes, "format": "xlsx"}
    try:
        shared = []
        if "xl/sharedStrings.xml" in z.namelist():
            root = ET.fromstring(z.read("xl/sharedStrings.xml"))
            for si in root.findall(ns + "si"):
                shared.append(text_of(si))
        # 找 sheet 文件
        sheets = sorted([n for n in z.namelist() if re.match(r"^xl/worksheets/sheet\d+\.xml$", n)])
        if not sheets:
            return {"name": name, "path": path, "error": "xlsx 无工作表", "header": [],
                    "rows": [], "notes": notes, "format": "xlsx"}
        grid = []
        for sn in sheets[:5]:
            root = ET.fromstring(z.read(sn))
            rows = []
            for row in root.iter(ns + "row"):
                cells = {}
                for c in row.findall(ns + "c"):
                    ref = c.get("r") or ""
                    ci = _xlsx_col_index(ref)
                    t = c.get("t")
                    v = c.find(ns + "v")
                    if t == "s" and v is not None:
                        try:
                            val = shared[int(v.text)]
                        except Exception:
                            val = ""
                    elif t == "inlineStr":
                        is_el = c.find(ns + "is")
                        val = text_of(is_el) if is_el is not None else ""
                    elif t == "b" and v is not None:
                        val = "TRUE" if v.text == "1" else "FALSE"
                    else:
                        val = (v.text if v is not None else "")
                    cells[ci] = val or ""
                if cells:
                    width = max(cells) + 1
                    rows.append([cells.get(i, "") for i in range(width)])
            if rows:
                grid.append(rows)
        if not grid:
            return {"name": name, "path": path, "error": "xlsx 无数据", "header": [],
                    "rows": [], "notes": notes, "format": "xlsx"}
        grid.sort(key=lambda g: -len(g[0]))
        raw_rows = [r for r in grid[0] if any((str(c) or "").strip() for c in r)]
        header = _dedup_header([str(c) for c in raw_rows[0]])
        rows = []
        for r in raw_rows[1:]:
            rows.append({header[i]: (r[i] if i < len(r) else "") for i in range(len(header))})
        notes.append("xlsx 已解析（%d 行，%d 列）" % (len(rows), len(header)))
        return {"name": name, "path": path, "encoding": "xlsx", "delimiter": None,
                "header": header, "rows": rows, "notes": notes, "format": "xlsx",
                "raw_rows": raw_rows}
    except Exception as e:
        return {"name": name, "path": path, "error": "xlsx 解析失败: %s" % e,
                "header": [], "rows": [], "notes": notes, "format": "xlsx"}


def parse_table(path, name=None):
    """解析一个表格文件，返回 {name, path, encoding, delimiter, header, rows, notes, format}。

    rows 为 list[dict]（键为表头）。原始行文本同步保留在 raw_rows（list[list[str]]）。
    """
    raw = read_bytes(path)
    name = name or os.path.basename(path)
    ext = os.path.splitext(path)[1].lower()
    notes = []
    if ext == ".xlsx":
        return parse_xlsx(path, name)
    if ext == ".json":
        try:
            obj = json.loads(raw.decode("utf-8-sig", errors="replace"))
        except Exception as e:
            return {"name": name, "path": path, "error": "JSON 解析失败: %s" % e,
                    "rows": [], "header": [], "notes": notes, "format": "json"}
        if isinstance(obj, dict):
            cols = obj.get("columns") or obj.get("header")
            data = obj.get("rows") or obj.get("records") or obj.get("data")
            if cols and isinstance(data, list):
                header = _dedup_header([str(c) for c in cols])
                rows = []
                for r in data:
                    if isinstance(r, dict):
                        rows.append({h: r.get(h, r.get(str(h), "")) for h in header})
                    elif isinstance(r, list):
                        rows.append({header[i]: (r[i] if i < len(r) else "") for i in range(len(header))})
                return {"name": name, "path": path, "encoding": "json", "delimiter": None,
                        "header": header, "rows": rows, "notes": notes, "format": "json"}
            if isinstance(data, list) and data and isinstance(data[0], dict):
                header = _dedup_header(list(data[0].keys()))
                rows = [{h: r.get(h, "") for h in header} for r in data]
                return {"name": name, "path": path, "encoding": "json", "delimiter": None,
                        "header": header, "rows": rows, "notes": notes, "format": "json"}
        return {"name": name, "path": path, "error": "JSON 结构无法识别为表", "rows": [],
                "header": [], "notes": notes, "format": "json"}

    enc, text, n1 = sniff_encoding(raw)
    notes.extend(n1)
    text2, fixed = fix_mojibake(text)
    if fixed:
        notes.append("mojibake 已还原（latin-1→utf-8）")
    delim = sniff_delimiter(text2)
    reader = csv.reader(io.StringIO(text2, newline=""), delimiter=delim)
    raw_rows = [r for r in reader if any((c or "").strip() for c in r)]
    if not raw_rows:
        return {"name": name, "path": path, "encoding": enc, "delimiter": delim,
                "header": [], "rows": [], "notes": notes + ["空表"], "format": "csv"}
    header = _dedup_header(raw_rows[0])
    rows = []
    for r in raw_rows[1:]:
        d = {}
        for i, h in enumerate(header):
            d[h] = r[i] if i < len(r) else ""
        rows.append(d)
    return {"name": name, "path": path, "encoding": enc, "delimiter": delim,
            "header": header, "rows": rows, "notes": notes, "format": "csv",
            "raw_rows": raw_rows}
