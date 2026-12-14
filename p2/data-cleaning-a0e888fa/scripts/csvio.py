#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""读取与修复：编码探测、mojibake 修复、分隔符探测、表格解析。仅标准库。"""
import csv
import io
import json
import os

ENCODINGS = ["utf-8-sig", "utf-8", "gb18030", "big5", "cp1252", "latin-1", "utf-16"]
MOJIBAKE_MARKERS = ("Ã", "Â", "â€", "ï¿½", "Ð", "Ñ")


def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


def sniff_encoding(raw):
    """返回 (encoding, text, notes)。优先无替换字符的 UTF-8；其次按中文/替换率打分。"""
    notes = []
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return "utf-16", raw.decode("utf-16", errors="replace"), notes + ["UTF-16 BOM 已识别"]
    best, best_score = None, -1e9
    for enc in ENCODINGS:
        try:
            text = raw.decode(enc)
        except Exception:
            continue
        bad = text.count("\ufffd")
        score = -bad * 100
        # 中文/正常文本加分，控制字符减分
        score += sum(1 for ch in text[:2000] if ch.isprintable()) * 0.01
        score -= sum(1 for ch in text[:2000] if ord(ch) < 32 and ch not in "\n\r\t") * 5
        if enc == "utf-8-sig" and raw[:3] == b"\xef\xbb\xbf":
            score += 50
            notes.append("检测到 UTF-8 BOM")
        if score > best_score:
            best, best_score = enc, score
    if best is None:
        best = "latin-1"
        notes.append("所有编码均失败，回退 latin-1（字节级保留）")
    text = raw.decode(best, errors="replace")
    if best not in ("utf-8-sig", "utf-8") and raw[:3] != b"\xef\xbb\xbf":
        notes.append("非 UTF-8，按 %s 解码" % best)
    return best, text, notes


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
        n = (n or "").strip().strip("\ufeff") or ("col_%d" % i)
        if n in seen:
            seen[n] += 1
            n = "%s_%d" % (n, seen[n])
        else:
            seen[n] = 1
        out.append(n)
    return out


def parse_table(path, name=None):
    """解析一个表格文件，返回 {name, path, encoding, delimiter, header, rows, notes, format}.

    rows 为 list[dict]（键为表头）。原始行文本同步保留在 raw_rows（list[list[str]]）。
    """
    raw = read_bytes(path)
    name = name or os.path.basename(path)
    ext = os.path.splitext(path)[1].lower()
    notes = []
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
