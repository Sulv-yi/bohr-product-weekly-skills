#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一条命令跑完引用管理的机械环节，把请求预算留给"逐句判定引用该挂在哪"。

    python scripts/pipeline.py                        # /input/case.json -> /app/output
    python scripts/pipeline.py --min-citations 20     # 提高引用条数门槛
    python scripts/pipeline.py --strict               # 警告也当错误

它按顺序做：解析文献库 → 去重归并建议 → 编号一致性 → 交付清单骨架（缺则建）
→ 结果文件骨架（缺则建 partial）→ 四性质核验 → 落附件 → 契约门槛，
打印一份紧凑摘要，`next_action` 直接说明下一步该补什么。可反复跑：填完一批引用就重跑。
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
LIB_EXT = (".bib", ".ris", ".json")


def _run(script: str, args: list[str], timeout: int = 240) -> dict:
    cmd = [sys.executable, os.path.join(HERE, script)] + args
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "out": "", "err": "timeout"}
    return {"ok": p.returncode == 0, "out": p.stdout or "", "err": p.stderr or ""}


def _json(text: str) -> dict:
    """脚本把结论打在 stdout 的 JSON 里，取最后一个完整对象。"""
    a, b = text.find("{"), text.rfind("}")
    if a < 0 or b <= a:
        return {}
    try:
        return json.loads(text[a:b + 1])
    except Exception:
        return {}


def _load(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _dump(obj, path: str) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def resolve_inputs(case: dict, case_path: str, work: str) -> dict:
    """文献库与稿件可能内联在 case.json 里，也可能是独立文件——两种都要接住。"""
    base = os.path.dirname(os.path.abspath(case_path)) or "/input"
    out = {"libs": [], "manuscript": None, "notes": []}

    lib = case.get("library") or case.get("libraries") or case.get("references")
    if isinstance(lib, dict):
        p = os.path.join(work, "library.json")
        _dump(lib, p)
        out["libs"] = [p]
    elif isinstance(lib, list):
        for i, item in enumerate(lib):
            if isinstance(item, dict):
                p = os.path.join(work, "library-%d.json" % i)
                _dump(item, p)
                out["libs"].append(p)
            elif isinstance(item, str) and os.path.isfile(os.path.join(base, item)):
                out["libs"].append(os.path.join(base, item))
    elif isinstance(lib, str) and os.path.isfile(os.path.join(base, lib)):
        out["libs"].append(os.path.join(base, lib))

    if not out["libs"]:
        for ext in LIB_EXT:
            found = [p for p in glob.glob(os.path.join(base, "**", "*" + ext), recursive=True)
                     if os.path.basename(p) not in ("case.json", "config.json", "challenge.json")]
            out["libs"] += found
        if not out["libs"]:
            out["notes"].append("未找到文献库文件（.bib/.ris/.json），dedupe 与核验会跳过")

    ms = case.get("manuscript") or case.get("draft") or case.get("text")
    if isinstance(ms, str) and "\n" in ms:
        p = os.path.join(work, "manuscript.md")
        with open(p, "w", encoding="utf-8") as f:
            f.write(ms)
        out["manuscript"] = p
    elif isinstance(ms, str) and os.path.isfile(os.path.join(base, ms)):
        out["manuscript"] = os.path.join(base, ms)
    else:
        cand = []
        for ext in (".md", ".tex", ".txt"):
            cand += [p for p in glob.glob(os.path.join(base, "**", "*" + ext), recursive=True)
                     if os.path.basename(p) not in ("task.md", "SKILL.md", "README.md")]
        if cand:
            out["manuscript"] = sorted(cand, key=os.path.getsize, reverse=True)[0]
        else:
            out["notes"].append("未找到稿件文本，编号检查会跳过")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="参考文献与引用管理：一条命令跑通机械链路")
    ap.add_argument("--case", default="/input/case.json")
    ap.add_argument("--out", default="/app/output")
    ap.add_argument("--work", default="/app/work")
    ap.add_argument("--min-citations", type=int, default=0,
                    help="引用条数门槛；0=按稿件句数自适应（上限 15）")
    ap.add_argument("--strict", action="store_true")
    a = ap.parse_args()

    os.makedirs(a.out, exist_ok=True)
    os.makedirs(a.work, exist_ok=True)
    case = _load(a.case)
    case_id = case.get("case_id") or case.get("id") or "unknown"
    rep: dict = {"stages": {}, "notes": []}

    inp = resolve_inputs(case, a.case, a.work)
    rep["notes"] += inp["notes"]
    rep["input"] = {"libs": [os.path.basename(p) for p in inp["libs"]],
                    "manuscript": os.path.basename(inp["manuscript"]) if inp["manuscript"] else None}

    # 1) 解析文献库
    entries_path = os.path.join(a.work, "entries.json")
    if inp["libs"]:
        r = _run("parse_library.py", inp["libs"] + ["--out", entries_path])
        ent = _load(entries_path)
        rep["stages"]["parse_library"] = {"ok": r["ok"], "entries": ent.get("entry_count")}
        rep["entries"] = ent.get("entry_count") or 0
        if not r["ok"]:
            rep["notes"].append("parse_library 失败：" + (r["err"] or "")[:150])
    else:
        rep["stages"]["parse_library"] = {"ok": True, "entries": 0, "note": "无文献库"}

    # 2) 去重归并建议
    dedupe_path = os.path.join(a.work, "dedupe.json")
    if os.path.isfile(entries_path):
        r = _run("dedupe_entries.py", [entries_path, "--out", dedupe_path])
        dd = _load(dedupe_path)
        rep["stages"]["dedupe"] = {"ok": r["ok"],
                                   "merge": len(dd.get("merge") or []),
                                   "uncertain": len(dd.get("uncertain") or []),
                                   "keep": len(dd.get("do_not_merge") or [])}
    else:
        rep["stages"]["dedupe"] = {"ok": True, "note": "跳过（无条目）"}

    # 3) 编号一致性
    num_path = os.path.join(a.work, "numbering.json")
    if inp["manuscript"]:
        args = [inp["manuscript"], "--out", num_path]
        if rep.get("entries"):
            args += ["--bib-count", str(rep["entries"])]
        r = _run("check_numbering.py", args)
        nm = _load(num_path)
        rep["stages"]["numbering"] = {"ok": r["ok"], "status": nm.get("status"),
                                      "errors": len(nm.get("errors") or [])}
        rep["numbering_errors"] = nm.get("errors") or []
    else:
        rep["stages"]["numbering"] = {"ok": True, "note": "跳过（无稿件）"}

    # 4) 交付清单骨架（防空壳）
    deliv = os.path.join(a.out, "deliverables.md")
    if not os.path.isfile(deliv):
        r = _run("draft_skeleton.py", ["--case", a.case, "--out", deliv])
        rep["stages"]["skeleton"] = {"ok": r["ok"], "created": True}
    else:
        rep["stages"]["skeleton"] = {"ok": True, "created": False, "note": "沿用已有 deliverables.md"}

    # 5) 结果文件骨架：先落 case_id 与状态，保证契约字段在盘上
    #    deduplication / numbering 是脚本算出来的机械结论，直接预填，
    #    让 Agent 的预算只花在真正需要判断的 citations 上。
    res_path = os.path.join(a.out, "result.json")
    created = False
    dd = _load(dedupe_path)
    nm = _load(num_path)
    mech = {}
    if dd:
        def _items(key):
            """统一成评分口径的字段名，并保证每条都有可解释判据（basis）。"""
            out = []
            for it in (dd.get(key) or []):
                if not isinstance(it, dict):
                    continue
                d = dict(it)
                if not d.get('basis') and not d.get('reason'):
                    rs = d.get('reasons') or d.get('criteria') or d.get('basis_list') or []
                    d['basis'] = '; '.join(str(x) for x in rs) if isinstance(rs, list) else str(rs)
                out.append(d)
            return out
        mech["deduplication"] = {
            "merged": _items('merge'),
            "kept_separate": _items('do_not_merge'),
            "pending": _items('uncertain'),
            "note": "由 dedupe_entries.py 计算，判据见每条 basis；pending 需人工确认后才合并",
        }
    if nm:
        nb = dict(nm)
        body = nb.get('body_numbers') or []
        lst = nb.get('list_numbers') or []
        if nb.get('continuous') is None:
            nb['continuous'] = bool(body == sorted(body) and (not lst or max(body) <= max(lst))) if body else True
        nb.setdefault('dangling', [n for n in body if n not in lst])
        nb.setdefault('uncited', [n for n in lst if n not in body])
        mech["numbering"] = nb
    if not os.path.isfile(res_path):
        ms_text = ""
        if inp["manuscript"]:
            try:
                with open(inp["manuscript"], encoding="utf-8", errors="replace") as f:
                    ms_text = f.read()
            except Exception:
                ms_text = ""
        base_res = {
            "manuscript_path": inp["manuscript"] or "",
            "manuscript_text": ms_text,
            "library_path": (inp["libs"][0] if inp["libs"] else ""),
            "citations": [],
            "deduplication": {}, "numbering": {}, "format_conversion": {},
            "sources": [], "changed_files": [],
        }
        base_res.update(mech)
        _dump({
            "case_id": case_id,
            "status": "partial",
            "result": base_res,
            "sources": [],
            "uncertainty": ["引用条目尚未逐句填写；citations 待补（每句需 claim + location + match_basis）。"],
            "changes": ["pipeline.py 首次运行：落 partial 结果，去重与编号结论已按实际计算预填"],
        }, res_path)
        created = True
    else:
        # 结果文件已存在但机械项还空着 → 补上，不覆盖 Agent 已写的内容
        cur = _load(res_path)
        r0 = cur.get("result") or {}
        touched = []
        for k, v in mech.items():
            if not r0.get(k):
                r0[k] = v
                touched.append(k)
        if touched:
            cur["result"] = r0
            _dump(cur, res_path)
        rep["filled"] = touched
    rep["stages"]["result"] = {"created": created}

    # 6) 四性质核验
    ver_path = os.path.join(a.work, "verify.json")
    if os.path.isfile(res_path):
        args = [res_path, "--library", entries_path if os.path.isfile(entries_path) else "",
                "--out", ver_path]
        if inp["manuscript"]:
            args += ["--manuscript", inp["manuscript"]]
        if os.path.isfile(dedupe_path):
            args += ["--dedupe", dedupe_path]
        if os.path.isfile(num_path):
            args += ["--numbering", num_path]
        if a.strict:
            args.append("--strict")
        r = _run("verify_citations.py", args)
        vj = _load(ver_path) or _json(r["out"])
        rep["stages"]["verify"] = {"ok": r["ok"]}
        rep["verify_errors"] = vj.get("errors") or []
        rep["verify_warnings"] = vj.get("warnings") or []
        rep["verify_props"] = {k: v.get("ok") if isinstance(v, dict) else v
                               for k, v in (vj.get("properties") or {}).items()}

    # 7) 附件
    args = ["--result", res_path, "--outdir", a.out]
    if inp["manuscript"]:
        args += ["--manuscript", inp["manuscript"]]
    r = _run("build_outputs.py", args)
    rep["stages"]["outputs"] = {"ok": r["ok"]}
    if not r["ok"]:
        rep["notes"].append("build_outputs 失败：" + (r["err"] or "")[:150])

    # 8) 契约 + 结构门槛
    args = [res_path, "--case", a.case]
    if a.min_citations:
        args += ["--min-citations", str(a.min_citations)]
    r = _run("validate_result.py", args)
    vd = _json(r["out"])
    cur = _load(res_path)
    _dd = ((cur.get("result") or {}).get("deduplication") or {})
    rep["dedupe_recorded"] = len(_dd.get("merged") or []) + len(_dd.get("pending") or [])
    rep["stages"]["validate"] = {"ok": r["ok"], "ok": vd.get("ok"),
                                 "errors": len(vd.get("errors") or []),
                                 "warnings": len(vd.get("warnings") or [])}
    rep["validate_errors"] = vd.get("errors") or []
    rep["validate_warnings"] = vd.get("warnings") or []

    rep["next_action"] = _next_action(rep, a.min_citations)
    _dump(rep, os.path.join(a.work, "pipeline_report.json"))
    keys = ("input", "entries", "stages", "numbering_errors", "verify_errors",
            "verify_warnings", "validate_errors", "next_action", "notes")
    print(json.dumps({k: rep[k] for k in keys if k in rep}, ensure_ascii=False, indent=1))
    return 0


def _next_action(rep: dict, min_cit: int) -> str:
    ve = rep.get("verify_errors") or []
    if ve and "citations 为空" in str(ve[0]):
        need = "至少 %d 条" % min_cit if min_cit else "覆盖全部需支撑的论断"
        return ("现在缺的是正文工作本身：逐句找出需要来源支撑的论断，把它们写进 result.citations"
                "（claim 用稿件原句 + claim_location 落到句如 sec1.p1.s2 + ref_key + match_basis），"
                + need + "，再重跑本命令。")
    if ve:
        return "核验有 %d 条错误：先修第一条——%s。改完重跑本命令。" % (len(ve), str(ve[0])[:150])
    vd = rep.get("validate_errors") or []
    if vd:
        return "契约门槛未过：%s。补齐后重跑本命令。" % str(vd[0])[:160]
    st_d = rep.get("stages", {}).get("dedupe") or {}
    mg, pend = st_d.get("merge") or 0, st_d.get("uncertain") or 0
    if pend and not rep.get("dedupe_recorded"):
        return ("有 %d 组歧义条目待人工确认：看 /app/work/dedupe.json 的判据，"
                "决定合并还是分开写进 result.deduplication 并说明理由。" % pend)
    if mg and not rep.get("filled"):
        return ("有 %d 组重复条目已按判据合并（见 result.deduplication.merged）："
                "核对判据是否成立，不成立就改成 kept_separate 并写理由。" % mg)
    if not rep.get("entries"):
        return "没读到文献库：确认 /input 下的 .bib/.ris/.json 路径，或在 result 里说明材料缺失。"
    return ("机械环节已全过：逐句判定「哪句该挂哪条引用」并填 result.citations"
            "（claim + 到句的 location + match_basis，>=%d 条），再重跑本命令复审。" % min_cit)


if __name__ == "__main__":
    sys.exit(main())
