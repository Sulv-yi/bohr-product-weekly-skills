#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""eval/selftest.py — 自备合成材料的功能自测（不冒称官方数据集结果或平台得分）。

用法: python3 eval/selftest.py            # 运行并写 eval/selftest_result.json
退出码: 0 全部通过；1 有断言失败。
"""
import csv
import datetime as dt
import json
import os
import platform
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)
ANALYZE = os.path.join(PKG, "scripts", "analyze.py")

TOTAL = 0
PASSED = 0
FAILS = []


def check(cond, msg, case):
    global TOTAL, PASSED
    TOTAL += 1
    if cond:
        PASSED += 1
    else:
        FAILS.append("[%s] %s" % (case, msg))


def run_case(indir, out_root, tag, timeout=120):
    out = os.path.join(out_root, tag)
    work = os.path.join(out_root, tag + "_work")
    p = subprocess.run([sys.executable, ANALYZE, "--input", indir, "--work", work, "--output", out],
                       capture_output=True, text=True, timeout=timeout,
                       env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
    res = None
    rp = os.path.join(out, "result.json")
    if os.path.exists(rp):
        with open(rp, encoding="utf-8") as f:
            res = json.load(f)
    return p, out, res


def write_csv(path, header, rows):
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def main():
    t0 = time.time()
    tmp = tempfile.mkdtemp(prefix="agent_selftest_")
    cases = []
    try:
        # ---------------- 案例 1：自带 mini_case（3 组，含 1 缺失、1 重复行，含契约）
        c = "mini_case"
        d = os.path.join(tmp, c)
        os.makedirs(d)
        shutil.copyfile(os.path.join(PKG, "examples", "mini_case", "sample.csv"), os.path.join(d, "sample.csv"))
        shutil.copyfile(os.path.join(PKG, "examples", "mini_case", "case.json"), os.path.join(d, "case.json"))
        p, out, r = run_case(d, tmp, c)
        check(p.returncode == 0, "exit code 0", c)
        check(r is not None and r.get("status") == "success", "status=success", c)
        check(r.get("case_id") == "mini-example", "case_id preserved", c)
        cr = (r or {}).get("cleaning_report") or {}
        check(cr.get("raw_rows") == 37 and cr.get("clean_rows") == 36, "raw 37 -> clean 36 (duplicate dropped)", c)
        check(cr.get("duplicates", {}).get("total_dropped") == 1, "duplicates dropped == 1", c)
        check(cr.get("row_accounting_ok") is True, "row accounting ok", c)
        ycol = [x for x in cr.get("columns", []) if x["name"] == "y_val"][0]
        check(ycol.get("n_missing") == 1 and ycol.get("missing_rate") == round(1 / 36, 4), "y_val missing=1/36", c)
        gc = (r or {}).get("group_comparison") or {}
        check(gc.get("group_column") == "group", "group_column=group", c)
        check(gc.get("variables", {}).get("x_val", {}).get("test", {}).get("method") in
              ("One-way ANOVA", "Kruskal-Wallis"), "x_val test method chosen from assumption checks", c)
        check(gc["variables"]["x_val"]["test"].get("p") is not None, "x_val test p computed", c)
        check(len(gc["variables"]["x_val"].get("effect_sizes") or []) >= 1, "x_val effect size present", c)
        check(len(gc["variables"]["x_val"].get("confidence_intervals") or []) >= 1, "x_val CI present", c)
        for k in ("cleaning_report", "group_differences", "effect_sizes", "confidence_intervals", "interpretation"):
            check(k in r, "contract key %s at top level" % k, c)
        check(r.get("output_contract_fields", {}).get("group_differences", {}).get("mapped_to") == "group_comparison", "contract mapping recorded", c)
        check(os.path.exists(os.path.join(out, "charts", "figure_1.svg")), "svg written", c)
        try:
            ET.parse(os.path.join(out, "charts", "figure_1.svg"))
            ok = True
        except Exception:
            ok = False
        check(ok, "svg parses as XML", c)
        check(os.path.exists(os.path.join(out, "report.md")) and os.path.getsize(os.path.join(out, "report.md")) > 500, "report.md written", c)
        check(os.path.exists(os.path.join(out, "cleaned_table.csv")), "cleaned_table.csv written", c)
        check(os.path.exists(os.path.join(out, "run_log.json")), "run_log.json written", c)
        check(os.path.exists(os.path.join(out, "reproduce.py")), "reproduce.py written", c)
        check(os.path.exists(os.path.join(out, "quality_checks.json")), "quality_checks.json written", c)
        vals = {}
        with open(os.path.join(out, "cleaned_table.csv"), encoding="utf-8") as f:
            rd = list(csv.DictReader(f))
        check(len(rd) == 36, "cleaned_table.csv has 36 data rows", c)
        xmean = sum(float(x["x_val"]) for x in rd) / len(rd)
        check(abs(xmean - float(r["descriptive_statistics"]["x_val"]["mean"])) < 1e-3, "overall mean reproducible from cleaned csv", c)
        rep = open(os.path.join(out, "report.md"), encoding="utf-8").read()
        check(("%.4f" % float(r["descriptive_statistics"]["x_val"]["mean"])) in rep or str(r["descriptive_statistics"]["x_val"]["mean"]) in rep, "report numbers match result", c)
        cases.append({"case": c, "exit": p.returncode, "status": r.get("status")})

        # ---------------- 案例 2：数值编码分组列 class(1/2)、缺失码 -999、重复行
        c = "coded_group"
        d = os.path.join(tmp, c)
        os.makedirs(d)
        rows = []
        for cls in (1, 2):
            for i in range(20):
                rows.append([cls, round(5.0 + cls * 1.0 + (i % 7) * 0.21, 2), round(10.0 + cls * 2.0 + (i % 5) * 0.33, 2)])
        rows[3][1] = -999
        rows[10][2] = "NA"
        rows.append(list(rows[0]))
        write_csv(os.path.join(d, "data.csv"), ["class", "feat_a", "feat_b"], rows)
        json.dump({"case_id": "coded-1", "task": "按 class 比较 feat_a 与 feat_b 的差异，给出清洗报告与效应量。",
                   "output_contract": {"cleaning_report": "", "group_differences": "", "effect_sizes": "", "confidence_intervals": ""}},
                  open(os.path.join(d, "case.json"), "w", encoding="utf-8"), ensure_ascii=False)
        p, out, r = run_case(d, tmp, c)
        check(p.returncode == 0 and r.get("status") == "success", "run ok", c)
        gc = r.get("group_comparison") or {}
        check(gc.get("group_column") == "class", "numeric coded class detected as group column", c)
        vkeys = sorted(gc.get("variables", {}).keys())
        check(vkeys == ["feat", "feat_b"], "class not analysed as measure (feat_a -> feat after unit strip)", c)
        v = gc["variables"]["feat"]
        check(sorted(v.get("groups") or []) == ["1", "2"], "groups are ['1','2']", c)
        check(v["test"]["method"] in ("Mann-Whitney U", "Mann-Whitney U（正态近似+连续性校正）", "Welch t-test", "Student t-test"), "2-group test chosen", c)
        check(any(e.get("metric") in ("rank_biserial_r", "cohen_d") for e in v.get("effect_sizes", [])), "2-group effect size present", c)
        cr = r["cleaning_report"]
        check(cr["raw_rows"] == 41 and cr["clean_rows"] == 40, "duplicate row dropped (41->40)", c)
        fa = [x for x in cr["columns"] if x["name"] == "feat"][0]
        check(fa["n_missing"] == 1 and cr["columns"][1]["n_outliers"] == 0, "-999 treated as missing; no outlier", c)
        fb = [x for x in cr["columns"] if x["name"] == "feat_b"][0]
        check(fb["n_missing"] == 1, "NA missing recorded", c)
        cases.append({"case": c, "exit": p.returncode, "status": r.get("status")})

        # ---------------- 案例 3：SQLite 输入 + 单位后缀 + 字典缺失码
        c = "sqlite_units"
        d = os.path.join(tmp, c)
        os.makedirs(d)
        db = os.path.join(d, "lab.sqlite")
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE measurements (id INTEGER, group_name TEXT, weight_g REAL, length_mm REAL)")
        data = []
        for gi, g in enumerate(["ctrl", "treated"]):
            for i in range(15):
                data.append((gi * 100 + i, g, round(50 + gi * 3 + (i % 6) * 0.4, 2), round(20 + gi * 1.5 + (i % 4) * 0.3, 2)))
        data[2] = (102, "ctrl", None, 20.1)  # 缺失
        con.executemany("INSERT INTO measurements VALUES (?,?,?,?)", data)
        con.commit()
        con.close()
        json.dump({"case_id": "sql-1", "task": "按 group_name 比较 weight_g 与 length_mm 的组间差异。",
                   "output_contract": {"descriptive_statistics": "", "group_differences": "", "confidence_intervals": "", "interpretation": ""}},
                  open(os.path.join(d, "case.json"), "w", encoding="utf-8"), ensure_ascii=False)
        p, out, r = run_case(d, tmp, c)
        check(p.returncode == 0 and r.get("status") == "success", "sqlite run ok", c)
        check(r.get("cleaning_report", {}).get("kind") == "sqlite", "table kind sqlite", c)
        check(r["cleaning_report"]["raw_rows"] == 30, "30 rows read from sqlite", c)
        check(r["group_comparison"].get("group_column") == "group_name", "group_name detected (id not a measure)", c)
        w = r["cleaning_report"]["columns"]
        names = [x["name"] for x in w]
        check("id" in names, "id column kept in cleaned table", c)
        wcol = [x for x in w if x["name"].startswith("weight")][0]
        check(wcol["unit"] == "g" and wcol["n_missing"] == 1, "unit suffix g parsed, missing 1", c)
        wstat = [v for k, v in r["descriptive_statistics"].items() if k.startswith("weight")]
        check(bool(wstat) and wstat[0]["unit"] == "g", "unit carried to descriptive stats", c)
        cases.append({"case": c, "exit": p.returncode, "status": r.get("status")})

        # ---------------- 案例 4：无 case.json / 无契约（应 success + soft_warnings）
        c = "no_contract"
        d = os.path.join(tmp, c)
        os.makedirs(d)
        rows = [[g, round(1.0 + i * 0.1 + (0 if g == "A" else 0.5), 2)] for g in ("A", "B") for i in range(10)]
        write_csv(os.path.join(d, "t.csv"), ["grp", "val"], rows)
        p, out, r = run_case(d, tmp, c)
        check(p.returncode == 0 and r.get("status") == "success", "runs without case.json", c)
        check(r.get("case_id") == c, "case_id falls back to dir name", c)
        check(len(r.get("quality_checks", {}).get("soft_warnings") or []) >= 1, "soft warning recorded for missing contract", c)
        check(r.get("group_comparison", {}).get("group_column") == "grp", "grp auto-detected", c)
        cases.append({"case": c, "exit": p.returncode, "status": r.get("status")})

        # ---------------- 案例 5：空输入目录 → 失败但留下 result.json
        c = "empty_input"
        d = os.path.join(tmp, c)
        os.makedirs(d)
        p, out, r = run_case(d, tmp, c)
        check(p.returncode != 0, "non-zero exit on empty input", c)
        check(r is not None and r.get("status") == "failed", "failed status recorded", c)
        check("no_table_found" in (r or {}).get("anomalies", []), "anomaly reason recorded", c)
        cases.append({"case": c, "exit": p.returncode, "status": (r or {}).get("status")})

        # ---------------- 案例 6：混用不可换算单位/缺失码 + 数值列含文本 → 不崩溃
        c = "messy"
        d = os.path.join(tmp, c)
        os.makedirs(d)
        rows = []
        for g in ("x", "y"):
            for i in range(12):
                rows.append([g, ("%g mg/L" % (3 + i * 0.2)) if i != 4 else "未检出", round(7 + i * 0.1 + (1 if g == "y" else 0), 2)])
        write_csv(os.path.join(d, "m.csv"), ["grp", "conc", "score"], rows)
        json.dump({"case_id": "messy-1", "task": "按 grp 比较 conc 与 score。",
                   "output_contract": {"cleaning_report": "", "group_differences": ""}},
                  open(os.path.join(d, "case.json"), "w", encoding="utf-8"), ensure_ascii=False)
        p, out, r = run_case(d, tmp, c)
        check(r is not None, "result.json produced", c)
        check(r.get("status") in ("success", "partial"), "no crash on messy table", c)
        conc = [x for x in r["cleaning_report"]["columns"] if x["name"] == "conc"][0]
        check(conc["unit"] == "mg/L", "inline cell unit adopted", c)
        check(conc["n_missing"] == 2, "'未检出' counted as missing (1 per group)", c)
        cases.append({"case": c, "exit": p.returncode, "status": r.get("status")})
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    out = {
        "schema_version": 1.0,
        "suite": "data-analysis-agent synthetic selftest",
        "scope": "Synthetic functional verification only; no official dataset, score or benchmark claim",
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "environment": {"python": platform.python_version(), "platform": platform.platform()},
        "cases": cases,
        "summary": {"case_total": len(cases), "cases_failed": sum(1 for x in FAILS if x),
                    "assertion_total": TOTAL, "assertions_passed": PASSED, "assertions_failed": TOTAL - PASSED,
                    "all_pass": PASSED == TOTAL and len(FAILS) == 0},
        "failures": FAILS[:50],
        "duration_s": round(time.time() - t0, 2),
        "limitations": [
            "仅验证合成数据上的功能路径（清洗/分组识别/检验选择/效应量/契约映射/图/报告/失败记录）",
            "未获取官方固定案例与白板；未验证真实科研表的全部歧义情形",
            "非参数 p 值为正态近似；小样本时精度有限",
        ],
    }
    with open(os.path.join(HERE, "selftest_result.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print(json.dumps({"cases": len(cases), "assertions": TOTAL, "passed": PASSED,
                      "failed": TOTAL - PASSED, "all_pass": out["summary"]["all_pass"]}, ensure_ascii=False))
    if FAILS:
        for x in FAILS[:30]:
            print("FAIL:", x)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
