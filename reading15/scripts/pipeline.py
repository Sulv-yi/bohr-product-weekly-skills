#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一条命令把"一批 PDF → 文档模型 → 跨篇图谱 → 审计 → 查询 → result.json"跑完。

    python scripts/pipeline.py                       # /input/case.json -> /app/output
    python scripts/pipeline.py --out /tmp/o --work /tmp/w
    python scripts/pipeline.py --reuse               # 复用已有 doc.json / graph.json

为什么要有它：题面给的输入布局不固定（单篇 / 一批 / case.json 里给路径），
一步步手敲 `for f in /input/papers/*.pdf` 一旦猜错，整轮预算就废了。
本脚本自己找 PDF、自己成图、自己审、自己回答查询，最后把 `next_action` 打出来。
"""
from __future__ import annotations

import argparse
import glob
import json
import os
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


def _json(text: str) -> dict:
    a, b = text.find("{"), text.rfind("}")
    if a < 0 or b <= a:
        return {}
    try:
        return json.loads(text[a:b + 1])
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
    """case 里指了就用它，没指就在输入目录里找——不预设 /input/papers 这种布局。"""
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
    # 去重并保序
    seen, out = set(), []
    for p in cands:
        rp = os.path.realpath(p)
        if rp not in seen:
            seen.add(rp)
            out.append(p)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="文献知识图谱：一条命令跑通")
    ap.add_argument("--case", default="/input/case.json")
    ap.add_argument("--out", default="/app/output")
    ap.add_argument("--work", default="/app/work")
    ap.add_argument("--max-per-page", type=int, default=40)
    ap.add_argument("--queries", type=int, default=3, help="至少发起多少个真实查询")
    ap.add_argument("--reuse", action="store_true", help="复用已有 doc.json / graph.json")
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
        rep["notes"].append("输入目录里没有 PDF：检查 case.material 与挂载路径")

    # 1) 逐篇建文档模型
    docs = []
    for p in pdfs:
        stem = os.path.splitext(os.path.basename(p))[0]
        out = os.path.join(a.work, stem + ".doc.json")
        if a.reuse and os.path.isfile(out):
            docs.append(out)
            continue
        r = _run("doctext.py", [p, "--out", out])
        if r["ok"] and os.path.isfile(out):
            docs.append(out)
        else:
            rep["notes"].append("解析失败：%s %s" % (os.path.basename(p), (r["err"] or "")[:120]))
    d = _load(docs[0]) if docs else {}
    rep["stages"]["docs"] = {"ok": bool(docs), "n": len(docs),
                             "stats": {k: d.get("stats", {}).get(k) for k in
                                       ("pages", "unreadable_pages", "tables_parsed",
                                        "tables_unparsed", "reference_entries")}}

    if docs:
        # 2) 跨篇成图
        graph_path = os.path.join(a.work, "graph.json")
        if not (a.reuse and os.path.isfile(graph_path)):
            r = _run("graph_build.py",
                     ["build", "--docs"] + docs + ["--out", graph_path,
                      "--max-per-page", str(a.max_per_page)])
            if not r["ok"]:
                rep["notes"].append("build 失败：" + (r["err"] or "")[:150])
        graph = _load(graph_path)
        rep["stages"]["build"] = {"ok": bool(graph),
                                  "nodes": len(graph.get("nodes") or []),
                                  "edges": len(graph.get("edges") or []),
                                  "mentions": len(graph.get("mentions") or [])}

        # 3) 审计（带 docs 才有意义：不带 docs 无法回查证据）
        audit_path = os.path.join(a.out, "graph-audit.json")
        r = _run("graph_build.py",
                 ["audit", "--graph", graph_path, "--docs"] + docs + ["--out", audit_path])
        audit = _load(audit_path) or _json(r["out"])
        rep["stages"]["audit"] = {"ok": audit.get("ok"), "gates": audit.get("gates") or [],
                                  "node_evidence_rate": audit.get("node_evidence_rate"),
                                  "weak_edge_ratio": audit.get("weak_edge_ratio"),
                                  "orphans": audit.get("orphan_nodes")}

        # 4) 真实查询：度数最高的实体最可能被问到
        queries = []
        if a.queries > 0:
            from collections import Counter
            deg = Counter()
            for e in graph.get("edges") or []:
                deg[e.get("source")] += 1
                deg[e.get("target")] += 1
            label = {n.get("id"): n.get("label") or n.get("id") for n in graph.get("nodes") or []}
            for nid, _ in deg.most_common(a.queries):
                q = label.get(nid) or nid
                qp = os.path.join(a.work, "query-%s.json" % str(nid).replace("/", "_"))
                rq = _run("graph_build.py", ["query", "--graph", graph_path, "--q", str(q)])
                res = _json(rq["out"])
                queries.append({"q": q, "graph_path": os.path.basename(graph_path),
                                "hits": res.get("hits") or res.get("nodes") or [],
                                "subgraph": res.get("edges") or [],
                                "undetermined": res.get("undetermined") or []})
        rep["queries"] = [q["q"] for q in queries]

        # 5) 组装 result.json（顶层对齐 output_contract，另给一份 result 包装供 verify 读）
        status = "success" if audit.get("ok") else "partial"
        # 证据扁平化：graph 把证据放在 nodes[].evidence 与 edges 上，没有顶层 sources，
        # 而回查是按 sources 逐条比对的——不铺平就永远是 "0 条可核"。
        srcs, seen = [], set()
        for n in (graph.get("nodes") or []):
            for ev in (n.get("evidence") or []):
                key = (ev.get("paragraph_id"), (ev.get("quote") or "")[:60])
                if key in seen or not ev.get("paragraph_id"):
                    continue
                seen.add(key)
                srcs.append({"paper": ev.get("paper"), "page": ev.get("page"),
                             "paragraph_id": ev.get("paragraph_id"),
                             "quote": ev.get("quote"), "supports": n.get("label") or n.get("id")})
        for e in (graph.get("edges") or []):
            pid = e.get("paragraph_id")
            if not pid:
                continue
            key = (pid, (e.get("quote") or "")[:60])
            if key in seen:
                continue
            seen.add(key)
            srcs.append({"paper": e.get("paper"), "page": e.get("page"),
                         "paragraph_id": pid, "quote": e.get("quote"),
                         "supports": "%s -[%s]-> %s" % (e.get("source_label") or e.get("source"),
                                                        e.get("relation"),
                                                        e.get("target_label") or e.get("target"))})
        body = {
            "nodes": graph.get("nodes") or [],
            "edges": graph.get("edges") or [],
            "mentions": graph.get("mentions") or [],
            "sources": srcs[:800],
            "schema": graph.get("schema") or graph.get("graph_spec") or {},
            "conflicts": graph.get("conflicts") or [],
            "stats": graph.get("stats") or {},
        }
        unc = []
        for g in (audit.get("gates") or []):
            unc.append("审计未过：" + str(g))
        if d.get("stats", {}).get("unreadable_pages"):
            unc.append("有 %d 页无可读文字层，已逐页标注 unreadable"
                       % len(d["stats"]["unreadable_pages"]))
        if case.get("missing"):
            unc.append("材料缺口（case.missing）：" + json.dumps(case["missing"], ensure_ascii=False)[:200])
        _dump({
            "case_id": case_id,
            "status": status,
            # 顶层字段对齐题目 output_contract（nodes/edges/queries/sources 直接可读）
            "nodes": body["nodes"], "edges": body["edges"], "mentions": body["mentions"],
            "queries": queries, "sources": body["sources"],
            "schema": body["schema"], "conflicts": body["conflicts"], "stats": body["stats"],
            # 同时给一份 result 包装：readwork.py verify 与部分契约按 result.* 取字段
            "result": body,
            "uncertainty": unc,
            "changes": ["pipeline.py：%d 篇 → %d 节点 / %d 边，审计 %s"
                        % (len(docs), len(graph.get("nodes") or []),
                           len(graph.get("edges") or []),
                           "通过" if audit.get("ok") else "未通过")],
        }, os.path.join(a.out, "result.json"))

        # 6) 契约自检
        if docs:
            r = _run("readwork.py", ["verify", os.path.join(a.out, "result.json"),
                                     "--doc", docs[0]])
            rep["stages"]["verify"] = {"ok": r["ok"]}
            rep["verify"] = _json(r["out"])
    rep["next_action"] = _next_action(rep)
    _dump(rep, os.path.join(a.work, "pipeline_report.json"))
    keys = ("pdfs", "stages", "queries", "next_action", "notes")
    print(json.dumps({k: rep[k] for k in keys if k in rep}, ensure_ascii=False, indent=1))
    return 0


def _next_action(rep: dict) -> str:
    st = rep.get("stages", {})
    if not rep.get("pdfs"):
        return "没找到 PDF：确认 /input 下真实文件，或 case.json 的 material 字段指向哪里。"
    if not (st.get("docs") or {}).get("ok"):
        return "文档模型没建起来：先单篇试 python scripts/doctext.py <pdf> --out work/x.doc.json 看报错。"
    g = (st.get("audit") or {}).get("gates") or []
    if g:
        return ("审计未过 %d 条，先看第一条：%s。改完重跑本命令（加 --reuse 复用已有文档模型）。"
                % (len(g), str(g[0])[:130]))
    if len(rep.get("queries") or []) < 3:
        return "补足至少 3 个真实查询（按实体问，不要凭印象写），再重跑本命令。"
    return "机械环节已全过：复核 edges 的关系词方向与 conflicts，把材料冲突写进 uncertainty，再把 status 定为 success。"


if __name__ == "__main__":
    sys.exit(main())
