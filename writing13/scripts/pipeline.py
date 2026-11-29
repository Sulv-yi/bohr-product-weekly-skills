#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一条命令跑完整条机械链路，把 64 次请求预算留给"写正文"。

    python scripts/pipeline.py                     # 默认 /input/case.json -> /app/output
    python scripts/pipeline.py --force-build       # 强制重建骨架（覆盖已有 main.tex）
    python scripts/pipeline.py --no-compile        # 跳过编译（明知无引擎时）

它按顺序做：环境探测 → 建骨架（缺则建）→ 静态预检 → 成稿门槛 → 编译（有引擎才做）
→ 落附件 → 契约自检，最后打印一份紧凑摘要，其中 `next_action` 直接说明下一步该干什么。
本脚本可反复跑：写完一节就再跑一次，门槛与附件会刷新，不会覆盖已写好的正文。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def _run(script: str, args: list[str], timeout: int = 300) -> dict:
    """调用同目录脚本，吞掉异常：任一环失败都不该让整条链断掉。"""
    cmd = [sys.executable, os.path.join(HERE, script)] + args
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "rc": -1, "err": "timeout after %ds" % timeout, "out": ""}
    return {"ok": p.returncode == 0, "rc": p.returncode,
            "out": (p.stdout or "")[-4000:], "err": (p.stderr or "")[-2000:]}


def _load(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _read_result(path: str) -> dict:
    return _load(path)


def build_starter_result(case: dict, out_dir: str, report: dict) -> dict:
    """结果文件缺失时先落一份诚实的 partial，保证契约字段与 case_id 先在盘上。"""
    main = report.get("main_file") or "main.tex"
    return {
        "case_id": case.get("case_id") or case.get("id") or "unknown",
        "status": "partial",
        "result": {
            "artifacts": [{"path": main, "kind": "editable_source"}],
            "manuscript": {"path": main, "sections": report.get("sections") or [],
                           "real_chars": report.get("total_chars") or 0,
                           "gate": "skeleton built; body text pending"},
            "changed_files": [main],
            "source_map": [],
            "build": {"compile_status": report.get("compile_status") or "unavailable",
                      "converged": bool(report.get("converged")),
                      "error_count": report.get("error_count")},
            "reproduction": {"engine": report.get("engine"), "engine_version": "unknown",
                             "template": report.get("template") or "article",
                             "packages": {}, "fonts": [],
                             "command": report.get("command") or "", "rounds": 0},
        },
        "sources": [],
        "uncertainty": ["正文尚为骨架，未逐节写实；source_map 待填（success 需 >=3 条）。"],
        "changes": ["pipeline.py 首次运行：建骨架并落 partial 结果"],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="LaTeX 交付链路一条命令跑通")
    ap.add_argument("--case", default="/input/case.json")
    ap.add_argument("--out", default="/app/output")
    ap.add_argument("--work", default="/app/work")
    ap.add_argument("--main", default="main.tex")
    ap.add_argument("--bib", default="refs.bib")
    ap.add_argument("--force-build", action="store_true")
    ap.add_argument("--no-compile", action="store_true")
    ap.add_argument("--min-section", type=int, default=250)
    ap.add_argument("--min-total", type=int, default=1400)
    a = ap.parse_args()

    os.makedirs(a.out, exist_ok=True)
    os.makedirs(a.work, exist_ok=True)
    case = _load(a.case)
    tex = os.path.join(a.out, a.main)
    bib = os.path.join(a.out, a.bib)
    rep: dict = {"case": a.case, "out": a.out, "notes": [], "stages": {}}

    # 1) 环境探测：只为知道有没有引擎，失败不阻断
    probe_path = os.path.join(a.work, "project.json")
    r = _run("probe_project.py", [os.path.dirname(a.case) or "/input", "--out", probe_path])
    probe = _load(probe_path)
    engine = probe.get("selected_engine")
    rep["stages"]["probe"] = {"ok": r["ok"], "engine": engine}
    if not r["ok"]:
        rep["notes"].append("probe_project 未成功，按无引擎处理")

    # 2) 骨架：已有正文就不覆盖
    need_build = a.force_build or not os.path.isfile(tex) or os.path.getsize(tex) < 200
    if need_build:
        args = ["--case", a.case, "--out", a.out, "--main", a.main, "--bib", a.bib[:-4] or "refs"]
        tpl = (case.get("template") or "").strip()
        if tpl:
            args += ["--template", tpl]
        r = _run("build_manuscript.py", args)
        rep["stages"]["build"] = {"ok": r["ok"], "built": True}
        if not r["ok"]:
            rep["notes"].append("build_manuscript 失败：" + (r["err"] or "")[:200])
    else:
        rep["stages"]["build"] = {"ok": True, "built": False,
                                 "note": "已存在 %s，未覆盖（要重建加 --force-build）" % a.main}

    plan = _load(os.path.join(a.out, "manuscript_plan.json"))
    rep["main_file"] = a.main
    rep["sections"] = [s.get("title") for s in (plan.get("sections") or []) if s.get("title")]
    rep["template"] = plan.get("template")

    # 3) 静态预检（无需引擎）
    sc_path = os.path.join(a.work, "static_check.json")
    r = _run("static_check.py", [a.out, "--out", sc_path])
    sc = _load(sc_path)
    rep["stages"]["static"] = {"ok": r["ok"], "status": sc.get("status"),
                               "errors": len([i for i in (sc.get("issues") or [])
                                              if i.get("severity") == "error"])}

    # 4) 成稿门槛
    mc_path = os.path.join(a.work, "manuscript_check.json")
    r = _run("check_manuscript.py",
             [tex, "--case", a.case, "--bib", bib, "--json", mc_path,
              "--min-section-chars", str(a.min_section),
              "--min-total-chars", str(a.min_total)])
    mc = _load(mc_path)
    st = mc.get("stats") or {}
    rep["stages"]["manuscript"] = {"ok": r["ok"], "status": mc.get("status")}
    rep["total_chars"] = st.get("total_real_chars") or 0
    rep["failed_gates"] = mc.get("errors") or []
    rep["warnings"] = mc.get("warnings") or []
    # 最薄的一节：直接告诉 Agent 该先补哪里，省掉它自己算
    per = st.get("section_chars") or {}
    if per:
        thin = min(per.items(), key=lambda kv: kv[1])
        if thin[1] < a.min_section:
            rep["thinnest"] = {"section": thin[0], "chars": thin[1], "need": a.min_section}

    # 5) 编译（有引擎且未禁用）
    cr_path = os.path.join(a.work, "compile_report.json")
    do_compile = bool(engine) and not a.no_compile
    if do_compile:
        r = _run("compile_and_parse.py",
                 [a.out, "--out", cr_path, "--engine", str(engine),
                  "--rounds", "3", "--main", a.main], timeout=600)
        cr = _load(cr_path)
        rep["stages"]["compile"] = {"ok": r["ok"], "status": cr.get("status"),
                                    "converged": cr.get("converged"),
                                    "errors": cr.get("error_count")}
        rep["compile_status"] = cr.get("status")
        rep["converged"] = cr.get("converged")
        rep["error_count"] = cr.get("error_count")
        rep["engine"] = str(engine)
        rep["command"] = cr.get("command") or ""
    else:
        rep["stages"]["compile"] = {"ok": True, "status": "skipped",
                                    "note": "无引擎或被 --no-compile 跳过"}
        rep["compile_status"] = "unavailable"
        rep["error_count"] = None

    # 6) 结果文件缺失时先落 partial，保证契约字段在盘上
    res_path = os.path.join(a.out, "result.json")
    if not os.path.isfile(res_path):
        _dump(build_starter_result(case, a.out, rep), res_path)
        rep["stages"]["result"] = {"created": True}
    else:
        rep["stages"]["result"] = {"created": False, "note": "沿用已有 result.json"}

    # 7) 附件（cite-map / compile-report / selfcheck / preview）
    args = ["--tex", tex, "--result", res_path, "--outdir", a.out,
            "--bib", bib, "--min-sec", str(a.min_section), "--min-total", str(a.min_total)]
    if not do_compile:
        args.append("--no-compile")
    r = _run("build_outputs.py", args)
    rep["stages"]["outputs"] = {"ok": r["ok"]}
    if not r["ok"]:
        rep["notes"].append("build_outputs 失败：" + (r["err"] or "")[:200])

    # 8) 契约自检
    args = [res_path, "--case", a.case, "--tex", tex,
            "--min-section-chars", str(a.min_section), "--min-total-chars", str(a.min_total)]
    if os.path.isfile(sc_path):
        args += ["--static", sc_path]
    if do_compile and os.path.isfile(cr_path):
        args += ["--compile", cr_path]
    r = _run("verify_result.py", args)
    rep["stages"]["verify"] = {"ok": r["ok"]}
    try:
        rep["verify"] = json.loads(r["out"][r["out"].find("{"):r["out"].rfind("}") + 1])
    except Exception:
        rep["verify"] = {"raw": (r["out"] or r["err"])[-800:]}

    rep["next_action"] = _next_action(rep)
    _dump(rep, os.path.join(a.work, "pipeline_report.json"))
    print(json.dumps({k: rep[k] for k in
                      ("engine", "total_chars", "thinnest", "failed_gates", "warnings",
                       "compile_status", "stages", "next_action", "notes") if k in rep},
                     ensure_ascii=False, indent=1))
    return 0


def _next_action(rep: dict) -> str:
    """把门槛结论翻译成一句可执行的下一步，省掉 Agent 自己推理的那几轮。"""
    gates = rep.get("failed_gates") or []
    thin = rep.get("thinnest")
    if gates:
        head = gates[0]
        if thin and "篇幅" in head:
            return ("先补最薄一节：%s（现 %s 字，需 >=%s 字）。改完直接重跑本命令。"
                    % (thin["section"], thin["chars"], thin["need"]))
        return "正文未达门槛：%s。改完直接重跑本命令。" % str(head)[:120]
    if rep.get("compile_status") == "unavailable":
        return "成稿已过门槛但环境无 TeX 引擎：在 uncertainty 写明未编译，result 保持 partial；不要花请求装引擎。"
    errs = rep.get("error_count")
    if errs:
        return "编译有 %s 条错误：看 compile-report.json 的 file:line 与 fix_hint，逐条修后重跑本命令。" % errs
    if rep.get("compile_status") == "success":
        return "编译通过：补齐 result.source_map（>=3 条）与 reproduction 版本信息，然后把 status 改 success。"
    return "重跑本命令确认门槛全过，再定稿 result.json。"


def _dump(obj: dict, path: str) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    sys.exit(main())
