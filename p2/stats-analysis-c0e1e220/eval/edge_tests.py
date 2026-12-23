#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""边界与契约测试：零方差、小样本、重度缺失、哨兵/检出限、重复与去重敏感性、
Welch ANOVA 路径、无契约/列表契约/字段对象契约/JSON Schema 契约、顶层标量一致性、配对检验、xlsx 读取。

运行: python3 eval/edge_tests.py
"""
import csv
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
SCRIPTS = os.path.join(SKILL, "scripts")
ANALYZE = os.path.join(SCRIPTS, "analyze.py")
sys.path.insert(0, SCRIPTS)

import stats_core as S  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print("  PASS  " + name)
    else:
        FAIL.append((name, detail))
        print("  FAIL  " + name + (" :: " + str(detail) if detail else ""))


def run_case(tmp, name, header, rows, case_obj=None, task_md=None):
    d = os.path.join(tmp, name)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "data.csv"), "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    if case_obj is not None:
        with open(os.path.join(d, "case.json"), "w", encoding="utf-8") as f:
            json.dump(case_obj, f, ensure_ascii=False)
    if task_md:
        open(os.path.join(d, "task.md"), "w", encoding="utf-8").write(task_md)
    work, out = os.path.join(tmp, name + "_work"), os.path.join(tmp, name + "_out")
    p = subprocess.run([sys.executable, ANALYZE, "--input", d, "--work", work, "--output", out],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180)
    res = None
    rp = os.path.join(out, "result.json")
    if os.path.exists(rp):
        res = json.load(open(rp, encoding="utf-8"))
    return p, res, out


def main():
    tmp = tempfile.mkdtemp(prefix="c0e1e220_edge_")
    try:
        # ---------- 1. 零方差组（组内方差=0） ----------
        rows = [[i + 1, ("A" if i < 8 else ("B" if i < 16 else "C")), (5.0 if i < 16 else float(1 + (i % 7)))]
                for i in range(24)]
        p, r, _ = run_case(tmp, "zero_var", ["id", "grp", "y"], rows,
                           {"case_id": "edge-zero", "task": "按 grp 比较 y，先检验正态性与方差齐性。"})
        check("零方差组：脚本不崩溃且写出 result.json", p.returncode == 0 and r is not None,
              (p.returncode, p.stderr.decode("utf-8", "replace")[-300:]))
        if r:
            inf = r.get("inference") or []
            check("零方差组：给出检验记录或明确说明无法定义",
                  bool(inf) and (inf[0].get("p") is not None or inf[0].get("note") or inf[0].get("conclusion")))

        # ---------- 2. 每组 n=2 的小样本 ----------
        rows = [[("A" if i < 2 else ("B" if i < 4 else "C")), float(i + 1) + (0.1 if i % 2 else 0.0)]
                for i in range(6)]
        p, r, _ = run_case(tmp, "tiny", ["grp", "y"], rows,
                           {"case_id": "edge-tiny", "task": "按 grp 比较 y 的差异（小样本）。"})
        check("每组 n=2：脚本正常退出并输出 inference", p.returncode == 0 and r and r.get("inference"),
              (p.returncode, p.stderr.decode("utf-8", "replace")[-300:]))

        # ---------- 3. 重度缺失（>50%） ----------
        rows = []
        for i in range(20):
            rows.append([i + 1, "A" if i < 10 else "B", float(i) * 0.25 + 1.0,
                         ("" if i % 3 else str(i + 1.3))])
        p, r, _ = run_case(tmp, "heavy_missing", ["id", "grp", "x", "y"], rows,
                           {"case_id": "edge-missing", "task": "按 grp 比较 y。"})
        check("重度缺失：脚本正常退出且缺失数被统计", p.returncode == 0 and r is not None)
        if r:
            col = next((c for c in r["cleaning"]["columns"] if c["name"] == "y"), {})
            miss = sum(1 for i in range(20) if i % 3)
            check("重度缺失：n_missing 等于真实缺失数 (%d)" % miss, col.get("n_missing") == miss, col)

        # ---------- 4. 哨兵值与检出限 ----------
        rows = [[1, "A", "0.10", "10"], [2, "A", "0.20", "-999"], [3, "A", "0.30", "NA"],
                [4, "A", "0.40", "<LOD"], [5, "A", "0.50", "14"],
                [6, "B", "0.60", "20"], [7, "B", "0.70", "22"], [8, "B", "0.80", "24"],
                [9, "B", "0.90", "-999"], [10, "B", "1.00", "26"]]
        p, r, _ = run_case(tmp, "sentinel", ["id", "grp", "x", "y"], rows,
                           {"case_id": "edge-sentinel", "task": "按 grp 比较 y；-999 为缺失码。",
                            "missing_values": ["-999", "NA", "<LOD"]})
        check("哨兵/检出限：脚本正常退出", p.returncode == 0 and r is not None)
        if r:
            col = next((c for c in r["cleaning"]["columns"] if c["name"] == "y"), {})
            reasons = col.get("missing_reasons") or {}
            check("哨兵/检出限：-999/NA/<LOD 被标缺失（共 4 个）",
                  col.get("n_missing") == 4 and col.get("missing_rate", 0) > 0.3,
                  (col.get("n_missing"), reasons))
            y = [rr.get("y") for rr in (r.get("quality_checks", {}).get("clean_table_sample")
                                        or []) if isinstance(rr, dict)] or []
            check("哨兵值未进入均值（A 组均值约 12，而非把 -999 当值）",
                  r["descriptive_stats"]["y"]["mean"] not in (None, 0) and
                  -100 < r["descriptive_stats"]["y"]["mean"] < 100,
                  r["descriptive_stats"]["y"].get("mean"))

        # ---------- 5. 无 output_contract ----------
        rows = [["A", "1"], ["A", "2"], ["A", "3"], ["B", "7"], ["B", "8"], ["B", "9"]]
        p, r, _ = run_case(tmp, "no_contract", ["grp", "y"], rows,
                           {"case_id": "edge-nocontract", "task": "按 grp 比较 y 的差异。"})
        check("无 output_contract：正常退出并给出契约说明",
              p.returncode == 0 and r is not None and (r.get("contract") or {}).get("kind") is None
              and "契约" in (r.get("contract") or {}).get("note", ""), (r or {}).get("contract"))
        check("无 output_contract：稳定输出全部标准块",
              r is not None and all(k in r for k in ("descriptive_stats", "assumptions", "inference",
                                                     "effect_sizes", "confidence_intervals", "quality_checks")))

        # ---------- 6. 列表契约 ----------
        contract = ["case_id", "summary", "group_comparison", "effect_sizes", "ci_lower", "p_value", "not_a_field_xyz"]
        p, r, _ = run_case(tmp, "list_contract", ["grp", "y"], rows,
                           {"case_id": "edge-list", "task": "按 grp 比较 y。", "output_contract": contract})
        c = (r or {}).get("contract") or {}
        check("列表契约：kind=list_of_names 且已映射键全部识别",
              c.get("kind") == "list_of_names" and len(c.get("present") or []) == len(contract) - 1
              and abs(c.get("coverage", 0) - 6.0 / 7.0) < 1e-3, c)
        check("列表契约：contract 元信息含 required/missing/coverage 字段",
              all(k in c for k in ("required", "required_present", "required_missing", "coverage", "unmapped")))
        check("列表契约：未识别键 not_a_field_xyz 标为 generic 并回填通用块",
              "not_a_field_xyz" in (c.get("unmapped") or [])
              and "not_a_field_xyz" in (r or {}).get("output_contract_fields", {}))
        check("列表契约：ci_lower/p_value 映射到结果值",
              r.get("ci_lower") is not None and r.get("p_value") is not None)

        # ---------- 7. JSON Schema 契约 + required 缺失检测 ----------
        schema_contract = {
            "properties": {"case_id": {"type": "string", "description": "ID"},
                           "p_value": {"type": "number", "description": "主检验 p"},
                           "effect_sizes": {"type": "array"}},
            "required": ["case_id", "p_value", "missing_required_key"],
        }
        p, r, _ = run_case(tmp, "schema_contract", ["grp", "y"], rows,
                           {"case_id": "edge-schema", "task": "按 grp 比较 y。", "output_contract": schema_contract})
        c = (r or {}).get("contract") or {}
        check("JSON Schema 契约：kind=json_schema 且属性键全部映射",
              c.get("kind") == "json_schema" and c.get("coverage") == 1.0, c)
        check("JSON Schema 契约：required_missing 检出 missing_required_key",
              "missing_required_key" in (c.get("required_missing") or [])
              and set(c.get("required_present") or []) == {"case_id", "p_value"}, c)

        # ---------- 8. 字段对象列表契约 ----------
        obj_contract = [{"name": "case_id", "required": True, "description": "id"},
                        {"name": "p_value", "required": True},
                        {"name": "answers", "required": False}]
        p, r, _ = run_case(tmp, "obj_contract", ["grp", "y"], rows,
                           {"case_id": "edge-obj", "task": "按 grp 比较 y。", "output_contract": obj_contract})
        c = (r or {}).get("contract") or {}
        check("字段对象列表契约：kind=list_of_objects 且 required 被识别",
              c.get("kind") == "list_of_objects" and c.get("required") == ["case_id", "p_value"]
              and not (c.get("required_missing") or []), c)

        # ---------- 9. 重复记录与去重敏感性 ----------
        base = [["A", "1"], ["A", "2"], ["A", "3"], ["A", "4"], ["B", "7"], ["B", "8"], ["B", "9"], ["B", "10"]]
        rows = base + [["A", "1"], ["A", "1"], ["B", "9"]]
        p, r, _ = run_case(tmp, "dups", ["grp", "y"], rows,
                           {"case_id": "edge-dup", "task": "按 grp 比较 y；注意去重。"})
        check("重复记录：精确重复 3 行被删除并记录", p.returncode == 0 and r is not None
              and (r["cleaning"]["duplicates_removed"] or {}).get("exact") == 3
              and (r["cleaning"]["duplicates_removed"] or {}).get("total_dropped") == 3,
              (r or {}).get("cleaning", {}).get("duplicates_removed"))
        ds = (r or {}).get("duplicate_sensitivity")
        check("去重敏感性：给出保留重复行 vs 去重后的对照块",
              bool(ds) and ds.get("n_raw_rows") == 11 and ds.get("n_rows_dedup") == 8
              and len(ds.get("inference") or []) >= 1, ds)
        check("重复记录：逐条 row -> duplicate_of 留痕",
              bool(r) and all(("row" in x and "duplicate_of" in x)
                              for x in (r["cleaning"]["duplicates_removed"] or {}).get("log") or []))

        # ---------- 10. Welch ANOVA 路径（正态、方差不齐） ----------
        rng = random.Random(1)
        rows = []
        specs = [("A", 10.0, 0.4, 40), ("B", 10.6, 2.0, 55), ("C", 11.4, 4.0, 48)]
        for g, mu, sdv, n in specs:
            for _ in range(n):
                rows.append([g, "%.6f" % rng.gauss(mu, sdv)])
        p, r, _ = run_case(tmp, "welch", ["grp", "y"], rows,
                           {"case_id": "edge-welch", "task": "按 grp 比较 y，先检验正态性与方差齐性，选择合适方法。"})
        inf0 = ((r or {}).get("inference") or [{}])[0]
        check("Welch 路径：正态且方差不齐时选 Welch ANOVA + 两两 Welch(Holm)",
              p.returncode == 0 and r is not None and str(inf0.get("method", "")).startswith("Welch ANOVA")
              and "Welch" in ((inf0.get("posthoc") or {}).get("method") or ""), inf0.get("method"))
        eff = inf0.get("effect_size") or {}
        check("Welch 路径：给出 η² 与 bootstrap 95%CI",
              eff.get("name") == "eta_squared" and eff.get("value") is not None
              and isinstance(eff.get("ci95"), list) and len(eff["ci95"]) == 2, eff)

        # ---------- 11. 顶层标量与 primary_result 一致 ----------
        pr = (r or {}).get("primary_result") or {}
        check("顶层标量：p_value/effect_size/significant/alpha 与 primary_result 一致",
              r is not None and r.get("p_value") == pr.get("p_value")
              and r.get("effect_size") == pr.get("effect_size")
              and r.get("alpha") == 0.05
              and r.get("significant") == (pr.get("p_value") is not None and pr.get("p_value") < 0.05),
              ((r or {}).get("p_value"), pr.get("p_value")))
        check("primary_result：含 kind/method/statistic/ci/n/selection_rule",
              all(k in pr for k in ("kind", "method", "statistic", "p_value", "effect_size", "n",
                                     "selection_rule")))

        # ---------- 12. 配对检验（库级） ----------
        a = [10, 12, 14, 16, 18, 20, 22, 24]
        b = [8, 9, 11, 13, 15, 17, 18, 21]
        pt = S.paired_t_test(a, b)
        check("配对 t 检验：ok、df=n-1、均值差=3、CI 覆盖均值差",
              pt.get("ok") and pt.get("df") == 7 and abs(pt.get("mean_diff") - 3.0) < 1e-9
              and pt["ci"][0] <= pt["mean_diff"] <= pt["ci"][1], pt)
        wx = S.wilcoxon_signed_rank(a, b)
        check("Wilcoxon 符号秩：ok 且 p 在 (0,1]", wx.get("ok") and 0 < wx.get("p", 0) <= 1.0, wx)

        # ---------- 13. xlsx 读取（标准库） ----------
        import loader  # noqa: E402
        xp = os.path.join(tmp, "sample.xlsx")

        def col(i):
            s, i = "", i + 1
            while i:
                i, rr = divmod(i - 1, 26)
                s = chr(65 + rr) + s
            return s

        rows_x = [["x", "g"], ["1.5", "A"], ["2.5", "A"], ["3.5", "B"], ["4.5", "B"]]
        cs = []
        for ri, row in enumerate(rows_x, 1):
            cells = []
            for ci, v in enumerate(row):
                ref = "%s%d" % (col(ci), ri)
                try:
                    float(v)
                    cells.append('<c r="%s"><v>%s</v></c>' % (ref, v))
                except Exception:
                    cells.append('<c r="%s" t="inlineStr"><is><t>%s</t></is></c>' % (ref, v))
            cs.append('<row r="%d">%s</row>' % (ri, "".join(cells)))
        sheet = ('<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>%s</sheetData></worksheet>' % "".join(cs))
        with zipfile.ZipFile(xp, "w") as z:
            z.writestr("xl/worksheets/sheet1.xml", sheet)
        tabs = loader.read_xlsx(xp)
        check("xlsx 读取：表头/行数/类型正确（标准库 zipfile+XML）",
              bool(tabs) and tabs[0]["header"] == ["x", "g"] and len(tabs[0]["rows"]) == 4
              and tabs[0]["rows"][0][0] == "1.5" and tabs[0]["rows"][0][1] == "A", tabs[:1])

    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n%d passed, %d failed" % (len(PASS), len(FAIL)))
    if FAIL:
        for n, d in FAIL:
            print("  FAILED:", n, "::", d)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
