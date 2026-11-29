#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一条命令把"PDF → 文档模型 → 术语表 → 待译段落模板 → 填译后核验 → result.json"跑完。

    python scripts/pipeline.py                      # /input/case.json -> /app/output
    python scripts/pipeline.py --reuse              # 复用已建文档模型与术语表
    python scripts/pipeline.py --max-paragraphs 60  # 只取前 N 段正文（默认全部正文段）

第一次跑会落一份 `/app/output/result.json`，里面 `translation[].target` 是空的——
那是唯一必须由你写的部分。填完再跑一次，本脚本把术语锁定、数字/单位/引用/公式保留
逐段核出来，并把结论写进 `result.checks`。
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def _run(script: str, args: list[str], timeout: int = 600) -> dict:
    cmd = [sys.executable, os.path.join(HERE, script)] + args
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "out": "", "err": "timeout"}
    return {"ok": p.returncode == 0, "out": p.stdout or "", "err": p.stderr or ""}


def _json(t: str) -> dict:
    a, b = t.find("{"), t.rfind("}")
    if a < 0 or b <= a:
        return {}
    try:
        return json.loads(t[a:b + 1])
    except Exception:
        return {}


def _load(p: str) -> dict:
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _dump(o, p: str) -> None:
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(o, f, ensure_ascii=False, indent=1)


def find_pdfs(case: dict, base: str) -> list[str]:
    cands: list[str] = []
    for k in ("material", "pdf", "files", "papers", "inputs", "documents"):
        v = case.get(k)
        items = v if isinstance(v, list) else ([v] if isinstance(v, str) else [])
        for it in items:
            if isinstance(it, dict):
                it = it.get("path") or it.get("file") or ""
            if not isinstance(it, str) or not it:
                continue
            p = it if os.path.isabs(it) else os.path.join(base, it)
            if os.path.isdir(p):
                cands += glob.glob(os.path.join(p, "**", "*.pdf"), recursive=True)
            elif os.path.isfile(p):
                cands.append(p)
    cands = [p for p in cands if p.lower().endswith(".pdf")]
    if not cands:
        cands = glob.glob(os.path.join(base, "**", "*.pdf"), recursive=True)
    seen, out = set(), []
    for p in cands:
        rp = os.path.realpath(p)
        if rp not in seen:
            seen.add(rp)
            out.append(p)
    return out


def body_rows(pairs: dict, limit: int) -> list[dict]:
    """只留值得翻的正文段：跳过页眉页脚、纯数字、参考文献条目、过短串。"""
    rows = []
    for r in (pairs.get("rows") or []):
        src = (r.get("source") or "").strip()
        if len(src) < 40:
            continue
        if re.match(r'^\s*\[?\d{1,3}\]?\s', src):      # 参考文献条目
            continue
        if src.count(" ") < 4 and not re.search(r'[\u4e00-\u9fff]', src):
            continue
        rows.append(r)
        if limit and len(rows) >= limit:
            break
    return rows


def _is_frontmatter(src: str) -> bool:
    """作者行/单位行/脚注：角标数字不进译文是正常的，别当数字丢失。"""
    if not src:
        return False
    if "@" in src or "Email" in src or "Correspondence" in src:
        return True
    if len(re.findall(r"\b[A-Z][a-z]{2,}", src)) >= 6:      # 一串人名
        return True
    if len(re.findall(r"\b(University|Laboratory|Institute|Department|College|School|Academy)\b", src, re.I)) >= 2:
        return True
    return src.count(",") >= 4 and src.count("|") >= 2


def main() -> int:
    ap = argparse.ArgumentParser(description="文献分段翻译：一条命令跑通")
    ap.add_argument("--case", default="/input/case.json")
    ap.add_argument("--out", default="/app/output")
    ap.add_argument("--work", default="/app/work")
    ap.add_argument("--max-paragraphs", type=int, default=0, help="0=全部正文段")
    ap.add_argument("--reuse", action="store_true")
    a = ap.parse_args()

    os.makedirs(a.out, exist_ok=True)
    os.makedirs(a.work, exist_ok=True)
    case = _load(a.case)
    case_id = case.get("case_id") or case.get("id") or "unknown"
    base = os.path.dirname(os.path.abspath(a.case)) or "/input"
    rep: dict = {"stages": {}, "notes": []}

    pdfs = find_pdfs(case, base)
    rep["pdfs"] = [os.path.basename(p) for p in pdfs]
    if not pdfs:
        rep["notes"].append("输入目录无 PDF：检查 case.material 与挂载路径")

    docs = []
    for p in pdfs:
        stem = os.path.splitext(os.path.basename(p))[0]
        out = os.path.join(a.work, stem + ".doc.json")
        if not (a.reuse and os.path.isfile(out)):
            r = _run("doctext.py", [p, "--out", out])
            if not r["ok"]:
                rep["notes"].append("解析失败 %s: %s" % (os.path.basename(p), (r["err"] or "")[:100]))
        if os.path.isfile(out):
            docs.append(out)
    rep["stages"]["docs"] = {"ok": bool(docs), "n": len(docs)}
    if not docs:
        rep["next_action"] = "文档模型没建起来：先单篇跑 python scripts/doctext.py <pdf> --out work/x.doc.json 看报错。"
        print(json.dumps({"stages": rep["stages"], "notes": rep["notes"],
                          "next_action": rep["next_action"]}, ensure_ascii=False, indent=1))
        return 0

    doc = _load(docs[0])
    st = doc.get("stats") or {}
    rep["doc"] = {"pages": st.get("pages"), "unreadable_pages": len(st.get("unreadable_pages") or []),
                  "reference_entries": st.get("reference_entries"),
                  "tables_parsed": st.get("tables_parsed"), "tables_unparsed": st.get("tables_unparsed")}

    # 术语表（全篇同一译名的基准）
    terms_path = os.path.join(a.work, "terms.json")
    if not (a.reuse and os.path.isfile(terms_path)):
        _run("readwork.py", ["glossary", docs[0], "--out", terms_path, "--top", "60"])
    terms = _load(terms_path)

    # 待译段落模板
    pairs_path = os.path.join(a.work, "pairs.json")
    if not (a.reuse and os.path.isfile(pairs_path)):
        _run("readwork.py", ["bilingual", docs[0], "--out", pairs_path])
    pairs = _load(pairs_path)
    rows = body_rows(pairs, a.max_paragraphs)
    rep["stages"]["template"] = {"ok": bool(rows), "body_rows": len(rows),
                                 "all_rows": len(pairs.get("rows") or [])}

    res_path = os.path.join(a.out, "result.json")
    cur = _load(res_path)

    # 第一次：落模板，把 target 留给 Agent
    if not cur:
        _dump({
            "case_id": case_id,
            "status": "partial",
            "result": {
                "translation": [{"paragraph_id": r.get("paragraph_id"), "page": r.get("page"),
                                 "source": r.get("source"), "target": ""} for r in rows],
                "glossary": [],
                "checks": [],
                "sources": [],
            },
            "translation": [{"paragraph_id": r.get("paragraph_id"), "page": r.get("page"),
                             "source": r.get("source"), "target": ""} for r in rows],
            "glossary": [], "checks": [],
            "sources": [{"paper": os.path.basename(docs[0]), "page": r.get("page"),
                         "paragraph_id": r.get("paragraph_id"),
                         "quote": (r.get("source") or "")[:120]} for r in rows],
            "uncertainty": ["译文尚未填写：translation[].target 为空，status 保持 partial。"],
            "changes": ["pipeline.py：建 %d 段待译模板" % len(rows)],
        }, res_path)
        rep["stages"]["result"] = {"created": True, "rows": len(rows)}
        rep["next_action"] = ("现在缺的是翻译本身：把 result.json 里 %d 段的 target 逐段填成中文"
                              "（同一术语全篇用同一译名，数字/单位/引用标号原样保留），填完重跑本命令。" % len(rows))
        _dump(rep, os.path.join(a.work, "pipeline_report.json"))
        print(json.dumps({k: rep[k] for k in ("pdfs", "doc", "stages", "next_action", "notes")
                          if k in rep}, ensure_ascii=False, indent=1))
        return 0

    # 后续：把译文注回模板并核验
    tr = cur.get("result", {}).get("translation") or cur.get("translation") or []
    tmap = {t.get("paragraph_id"): (t.get("target") or "").strip() for t in tr}
    filled = 0
    for r in rows:
        tgt = tmap.get(r.get("paragraph_id"))
        if tgt:
            r["target"] = tgt
            filled += 1
    filled_path = os.path.join(a.work, "pairs-filled.json")
    _dump({"source": pairs.get("source"), "rows": rows}, filled_path)
    rep["stages"]["translate"] = {"ok": filled > 0, "filled": filled, "rows": len(rows),
                                  "coverage": round(filled / max(1, len(rows)), 3)}

    rep_path = os.path.join(a.work, "bilingual-report.json")
    args = ["bilingual", docs[0], "--out", rep_path, "--check", filled_path]
    if os.path.isfile(terms_path):
        args += ["--terms", terms_path]
    _run("readwork.py", args)
    br = _load(rep_path)
    problems = br.get("problems") or []
    rep["stages"]["verify"] = {"ok": not problems, "problems": len(problems),
                               "coverage": br.get("coverage")}

    # 把核验结论写回结果：checks 按问题类型分组，glossary 用锁定术语
    # 作者/单位行的角标数字（1,2,3…）本来就不该在译文里保留，这类 number_missing
    # 属于噪声，单独计数不列条目，免得 Agent 把预算花在改作者行上。
    src_of = {r.get("paragraph_id"): (r.get("source") or "") for r in rows}
    dropped_author = 0
    kept = []
    for p in problems:
        if isinstance(p, dict) and (p.get("kind") or p.get("type")) == "number_missing":
            src = src_of.get(p.get("paragraph_id"), "")
            nums = [n for n in (p.get("detail") or []) if str(n).isdigit()]
            if _is_frontmatter(src) and all(len(str(n)) <= 2 for n in nums):
                dropped_author += 1
                continue
        kept.append(p)
    if dropped_author:
        rep["notes"].append("已忽略 %d 条作者/单位行的角标数字告警" % dropped_author)
    by_kind: dict[str, list] = {}
    for p in kept:
        if isinstance(p, dict):
            kind = p.get("kind") or p.get("type") or "issue"
            by_kind.setdefault(kind, []).append(p)
    glossary = []
    for t in (terms.get("terms") or [])[:40]:
        glossary.append({"term": t.get("term"),
                         "target": (t.get("translations") or [None])[0],
                         "note": "待锁定" if not t.get("translations") else "已锁定"})
    cur.setdefault("result", {})["glossary"] = glossary
    cur["result"]["checks"] = [{"kind": k, "count": len(v), "items": v[:20]}
                               for k, v in sorted(by_kind.items(), key=lambda kv: -len(kv[1]))]
    cur["glossary"] = glossary
    cur["checks"] = cur["result"]["checks"]
    cur["status"] = "success" if (not kept and filled == len(rows)) else "partial"
    unc = []
    if filled < len(rows):
        unc.append("还有 %d 段未译（共 %d 段）" % (len(rows) - filled, len(rows)))
    if kept:
        unc.append("核验仍有 %d 条问题，见 result.checks" % len(kept))
    if rep["doc"].get("unreadable_pages"):
        unc.append("%d 页无可读文字层，未译" % rep["doc"]["unreadable_pages"])
    if unc:
        cur["uncertainty"] = unc
    cur["changes"] = (cur.get("changes") or []) + ["pipeline.py：核验 %d 段，问题 %d 条" % (filled, len(kept))]
    _dump(cur, res_path)

    r = _run("readwork.py", ["verify", res_path, "--doc", docs[0]])
    rep["stages"]["contract"] = {"ok": r["ok"]}
    rep["contract"] = _json(r["out"])
    rep["next_action"] = _next_action(rep, kept)
    _dump(rep, os.path.join(a.work, "pipeline_report.json"))
    print(json.dumps({k: rep[k] for k in ("pdfs", "doc", "stages", "next_action", "notes")
                      if k in rep}, ensure_ascii=False, indent=1))
    return 0


def _next_action(rep: dict, problems: list) -> str:
    tr = rep.get("stages", {}).get("translate") or {}
    if not tr.get("filled"):
        return "译文还是空的：先把 result.json 的 translation[].target 填上，再重跑。"
    if tr.get("filled", 0) < tr.get("rows", 0):
        return ("还有 %d 段没译：按模板顺序逐段补 target（数字/单位/引用标号原样搬运），再重跑。"
                % (tr["rows"] - tr["filled"]))
    if problems:
        p0 = problems[0]
        msg = p0 if isinstance(p0, str) else json.dumps(p0, ensure_ascii=False)[:140]
        return "核验有 %d 条问题，先修第一条——%s。改完重跑。" % (len(problems), msg)
    return "核验全过：确认 glossary 每条都锁定同一译名，uncertainty 写清未译与不可读部分，即可定稿。"


if __name__ == "__main__":
    sys.exit(main())
