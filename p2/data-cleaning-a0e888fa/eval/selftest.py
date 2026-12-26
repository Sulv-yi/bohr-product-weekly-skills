#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地自测 v3：在多组合成案例上跑 clean.py，断言关键行为。

覆盖：
  A. examples/mini_case（编码/哨兵/未检测/<LOD/重复/单位/日期/QC 上限，22 项）
  B. per-metric 长表 + Markdown 字典 + Markdown 工单（按指标 unit/QC、工单哨兵、
     工单保留规则、工单要求的输出文件名、精度保留、单位列归一化、冲突字段）
  C. 多表多来源：GBK 编码 CSV + xlsx + YAML 规则 + 跨表主键孤儿 + 契约 list 映射
  D. 无显式主键的长表：只删全行完全重复，不按首列合并
  E. 边界：千分位/脚注/未知单位/量纲不匹配/枚举/必填/Excel 序列号日期/mojibake
  F. 无 case.json：仍产出清洗结果，status=partial
  G. v3 证据闭环：change_log/rules/conflicts/dropped/outliers/quality_issues/
     report_metrics/report_reconciliation/evidence_manifest + verify_evidence.py
所有断言基于本地合成数据，不代表官方固定案例结果。
"""
import json
import os
import subprocess
import sys
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
CASE = os.path.join(SKILL, "examples", "mini_case")
CLEAN = os.path.join(SKILL, "scripts", "clean.py")

FAILS = []
PASSED = [0]


def check(name, cond):
    if cond:
        PASSED[0] += 1
        print("  OK    " + name)
    else:
        FAILS.append(name)
        print("  FAIL  " + name)


def write_files(root, files):
    for rel, content in files.items():
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        if isinstance(content, bytes):
            with open(p, "wb") as f:
                f.write(content)
        else:
            with open(p, "w", encoding="utf-8", newline="\n") as f:
                f.write(content)


def run_clean(indir, out=None, work=None):
    out = out or tempfile.mkdtemp(prefix="dc-out-")
    work = work or tempfile.mkdtemp(prefix="dc-work-")
    p = subprocess.run([sys.executable, CLEAN, "--input", indir, "--work", work, "--output", out],
                       capture_output=True, text=True)
    rj = None
    rp = os.path.join(out, "result.json")
    if os.path.exists(rp):
        with open(rp, encoding="utf-8") as f:
            rj = json.load(f)
    return p, out, rj


def read_csv_dict(path):
    import csv
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def read_text(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def make_xlsx(path, rows):
    def col(i):
        s = ""
        i += 1
        while i:
            i, r = divmod(i - 1, 26)
            s = chr(65 + r) + s
        return s
    xml = ['<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.openxmlformats.org/'
           'spreadsheetml/2006/main"><sheetData>']
    for ri, row in enumerate(rows, 1):
        xml.append('<row r="%d">' % ri)
        for ci, v in enumerate(row):
            v = str(v).replace("&", "&amp;").replace("<", "&lt;")
            xml.append('<c r="%s" t="inlineStr"><is><t>%s</t></is></c>' % (col(ci) + str(ri), v))
        xml.append("</row>")
    xml.append("</sheetData></worksheet>")
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("xl/worksheets/sheet1.xml", "".join(xml))


# ---------------- A. mini_case ----------------
def case_a():
    print("\n== A. examples/mini_case")
    out = tempfile.mkdtemp(prefix="dc-out-")
    work = tempfile.mkdtemp(prefix="dc-work-")
    p, out, r = run_clean(CASE, out, work)
    print(p.stdout.strip() or p.stderr[-800:])
    check("A clean.py exit 0", p.returncode == 0)
    s = r["summary"]
    check("A status=complete", r["status"] == "complete")
    check("A 输入 11 行", s["n_rows_input"] == 11)
    check("A 去重后 9 行", s["n_rows_kept"] == 9)
    check("A 重复 2 条", s["n_duplicates"] == 2)
    check("A 单位换算 1 条", s["n_conversions"] == 1)
    fl = r["tables"][0]["field_quality"]
    vf = fl["value"]["flag_counts"]
    check("A 哨兵 -999 标为 missing:sentinel", vf.get("missing:sentinel") == 1)
    check("A 未检测 标为 not_measured", vf.get("missing:not_measured") == 1)
    check("A <LOD 标为 below_detection", vf.get("missing:below_detection") == 1)
    check("A 空值 标为 blank", vf.get("missing:blank") == 1)
    check("A 850 标为 out_of_range_high", vf.get("out_of_range_high") == 1)
    check("A 单位换算被记录", vf.get("unit_converted") == 1)
    rows = read_csv_dict(os.path.join(out, "cleaned_sample.csv"))
    ids = {x["sample_id"]: x for x in rows}
    check("A S-003 未被填补（仍为空）", ids["S-003"]["value"] == "")
    check("A S-004 未被填补（仍为空）", ids["S-004"]["value"] == "")
    check("A S-006 0.017 g/L -> 17.0 mg/L", abs(float(ids["S-006"]["value"]) - 17.0) < 1e-9)
    check("A 日期归一化为 ISO", ids["S-001"]["measured_at"] == "2026-12-01")
    check("A 中文日期归一化", ids["S-007"]["measured_at"] == "2026-12-07")
    check("A 非法日期保留原值", ids["S-009"]["measured_at"] == "not a date")
    check("A 清洗表带 _flags 列且 S-003 有标记", "missing:sentinel" in ids["S-003"]["_flags"])
    check("A 一致性自检通过", r["consistency_check"]["ok"] is True)
    check("A output_contract 字段已回填", all(v is not None for v in r.get("output_contract", {}).values()))
    check("A 存在 run_log.json", os.path.exists(os.path.join(out, "run_log.json")))
    check("A 存在 conversion_log.csv", os.path.exists(os.path.join(out, "conversion_log.csv")))
    check("A 存在 raw_snapshot", os.path.exists(os.path.join(out, "raw_snapshot_sample.csv")))
    check("A 存在 issues.csv/duplicate_log.csv",
          os.path.exists(os.path.join(out, "issues.csv")) and os.path.exists(os.path.join(out, "duplicate_log.csv")))


# ---------------- B. per-metric + Markdown 字典/工单 ----------------
def case_b():
    print("\n== B. per-metric 长表 + Markdown 字典 + 工单")
    tmp = tempfile.mkdtemp(prefix="dc-b-")
    files = {
        "case.json": json.dumps({
            "case_id": "long-metric-01", "task": "清洗长表",
            "output_contract": {"cleaned_table": "clean", "quality_report": "report",
                                "issues": "issues", "workorder": "wo"}}, ensure_ascii=False),
        "dictionary.md": (
            "# 数据字典\n\n## 字段说明\n\n"
            "| field | type | unit | min | max | allowed | role | description |\n"
            "|---|---|---|---|---|---|---|---|\n"
            "| sample_id | string | | | | | key | 样品编号 |\n"
            "| metric | category | | | | | | 指标名 |\n"
            "| value | numeric | | | | | | 测量值（单位见指标规则） |\n"
            "| unit | category | | | | | | 原始单位 |\n"
            "| measured_at | date | | | | | | 测量日期 |\n"
            "| batch | category | | | | B1;B2;B3 | | 批次 |\n\n"
            "## 指标规则（per-metric QC）\n\n"
            "| metric | value_field | unit | min | max |\n"
            "|---|---|---|---|---|\n"
            "| glucose | value | mg/L | 0 | 500 |\n"
            "| HbA1c | value | % | 4 | 15 |\n"
            "| pH | value | pH | 0 | 14 |\n"),
        "workorder.md": (
            "# Cleaning workorder\n\n"
            "1. 不要插补缺失值；缺失按 token 分类标注。\n"
            "2. 按主键 sample_id 去重，保留首次出现的记录。\n"
            "3. 把单位统一换算到字典给出的目标单位。\n"
            "4. 产出 cleaned_data.csv 和 quality_report.md。\n"
            "5. 哨兵值 -999 与 -888 视为缺失。\n"),
        "long.csv": (
            "sample_id,metric,value,unit,measured_at,batch\n"
            "S-01,glucose,5.50,mmol/L,2026/12/01,B1\n"
            "S-02,glucose,0.9,g/L,2026-12-02,B2\n"
            "S-03,glucose,-999,mg/L,2026-12-03,B1\n"
            "S-04,glucose,900,mg/L,2026-12-04,B1\n"
            "S-01,glucose,5.50,mmol/L,2026/12/01,B1\n"
            "s-01 ,glucose,6.1,mmol/L,2026/12/02,B1\n"
            "S-05,HbA1c,6.2,%,2026-12-05,B3\n"
            "S-06,HbA1c,18.0,%,2026-12-06,B4\n"
            "S-07,HbA1c,-888,%,2026-12-07,B1\n"
            "S-08,pH,7.4,pH,2026-12-08,B2\n"
            "S-09,pH,14.5,pH,2026-12-09,B2\n"
            "S-10,glucose,\"12.5 mg/L\",mg/L,2026-12-10,B1\n"
            "S-11,glucose,NM,mg/L,2026-12-11,B1\n"),
    }
    write_files(tmp, files)
    p, out, r = run_clean(tmp)
    check("B exit 0", p.returncode == 0)
    check("B status=complete", r["status"] == "complete")
    t = r["tables"][0]
    check("B per-metric 规则被应用", t["metric_rules_applied"] is True and t["metric_column"] == "metric")
    check("B 主键来自字典 role/表头", t["key_columns"] == ["sample_id"])
    check("B 去重保留 first", t["dedup_keep"] == "first")
    check("B 去重 2 条（1 exact + 1 near）", t["n_duplicates"] == 2)
    d = r["dictionary"]
    check("B 字段规则从 md 表解析（value numeric）", (d["fields"].get("value") or {}).get("type") == "numeric")
    check("B per-metric 解析出 3 个指标",
          set(d["metrics"].keys()) == {"glucose", "HbA1c", "pH"})
    check("B per-metric glucose unit=mg/L, max=500",
          d["metrics"]["glucose"].get("unit") == "mg/L" and d["metrics"]["glucose"].get("max") == 500.0)
    check("B batch allowed 解析", (d["fields"].get("batch") or {}).get("allowed") == ["B1", "B2", "B3"])
    check("B 工单哨兵 -888 纳入缺失识别", "-888" in (d.get("sentinels") or [])
          or "-888" in (d.get("missing_tokens") or {}))
    rows = read_csv_dict(os.path.join(out, "cleaned_long.csv"))
    by = {x["_row_id"]: x for x in rows}
    check("B 清洗后 11 行", len(rows) == 11)
    check("B S-01 精度保留 5.50", by["1"]["value"] == "5.50")
    check("B S-02 0.9 g/L -> 900 mg/L（目标单位）", by["2"]["value"] == "900" and by["2"]["unit"] == "mg/L")
    check("B S-02 标 out_of_range_high(>500) 与 unit_converted",
          "unit_converted" in by["2"]["_flags"] and "out_of_range_high" in by["2"]["_flags"])
    check("B S-02 unit 列被归一化为 mg/L", "unit_normalized" in by["2"]["_flags"])
    check("B S-03 -999 为空 + missing:sentinel", by["3"]["value"] == "" and "missing:sentinel" in by["3"]["_flags"])
    check("B S-07 -888 为空 + missing:sentinel", by["9"]["value"] == "" and "missing:sentinel" in by["9"]["_flags"])
    check("B S-06 HbA1c 18.0 触发 out_of_range_high(>15)",
          "out_of_range_high" in by["8"]["_flags"] and by["8"]["value"] == "18.0")
    check("B S-09 pH 14.5 触发 out_of_range_high(>14)", "out_of_range_high" in by["11"]["_flags"])
    check("B S-06 batch=B4 触发 invalid_category", "invalid_category" in by["8"]["_flags"])
    check("B S-10 单元格内嵌单位解析为 12.5", by["12"]["value"] == "12.5")
    check("B S-11 NM 标 missing:not_measured", by["13"]["value"] == "" and "missing:not_measured" in by["13"]["_flags"])
    check("B S-01 mmol/L→mg/L 量纲不匹配被标出", "unit_dim_mismatch" in by["1"]["_flags"])
    conv = read_csv_dict(os.path.join(out, "conversion_log.csv"))
    check("B 换算日志 1 条且 factor=1000", len(conv) == 1 and float(conv[0]["factor"]) == 1000.0)
    check("B 换算日志含原值原单位与换算值",
          conv[0]["original_unit"] == "g/L" and conv[0]["converted_unit"] == "mg/L"
          and conv[0]["original_text"] == "0.9" and conv[0]["converted_text"] == "900")
    dlog = read_csv_dict(os.path.join(out, "duplicate_log.csv"))
    check("B 重复组 1 组含 1/5/6，保留 1", len(dlog) == 1 and dlog[0]["kept_row"] == "1"
          and set(dlog[0]["rows"].split(",")) == {"1", "5", "6"})
    check("B 重复冲突字段被记录（value/measured_at）",
          "value" in dlog[0]["differing_fields"] and "measured_at" in dlog[0]["differing_fields"])
    wo = r["workorder_requirements"]
    check("B 工单抽取：不插补/去重/keep=first/输出文件/主键",
          wo["no_impute"] is True and wo["dedup"] is True and wo["keep"] == "first"
          and "cleaned_data.csv" in wo["output_files"] and "quality_report.md" in wo["output_files"]
          and wo.get("key") == ["sample_id"])
    wc = r["workorder_checks"]
    check("B 工单检查全部满足",
          wc["no_impute"]["satisfied"] and wc["dedup"]["satisfied"] and wc["keep"]["satisfied"])
    check("B 工单要求的 cleaned_data.csv 已生成（映射自唯一清洗表）",
          os.path.exists(os.path.join(out, "cleaned_data.csv")))
    check("B 工单要求的 quality_report.md 存在", os.path.exists(os.path.join(out, "quality_report.md")))
    check("B 契约 4 个字段全部非 null", all(v is not None for v in r["output_contract"].values()))
    check("B 契约 cleaned_table 映射到 cleaned_long.csv", r["output_contract"]["cleaned_table"] == "cleaned_long.csv")
    iss = read_csv_dict(os.path.join(out, "issues.csv"))
    check("B issues.csv 行数与 summary.n_issues 一致", len(iss) == r["summary"]["n_issues"])
    check("B issues 覆盖 missing/unit/out_of_range/duplicate/invalid_category",
          {"missing:sentinel", "unit_converted", "out_of_range_high", "duplicate_near",
           "invalid_category", "duplicate_conflict"} <= {x["flag"] for x in iss})
    check("B issues 每条有 field/flag/action", all(x["field"] and x["flag"] and x["action"] for x in iss))
    check("B 一致性自检通过", r["consistency_check"]["ok"] is True)
    check("B 一致性检查条数 >= 10（行数/漏计/逐字段缺失/换算/可逆）",
          r["consistency_check"]["n_checks"] >= 10)
    print("    out:", out)


# ---------------- C. GBK + xlsx + YAML + 跨表 ----------------
def case_c():
    print("\n== C. GBK CSV + xlsx + YAML 规则 + 跨表主键")
    tmp = tempfile.mkdtemp(prefix="dc-c-")
    files = {
        "case.json": json.dumps({"case_id": "multi-02", "output_contract": [
            "cleaned_data_file", "qc_report", "duplicate_log", "cross_table_check", "dictionary_rules"]}),
        "samples.csv": ("sample_id,batch,weight_g,note\n"
                        "A-1,B1,12.50,正常\nA-2,B1,13.00,正常\n"
                        "A-3,B2,1.5,正常\nA-4,B2,-999,缺失\n").encode("gbk"),
        "results.csv": ("sample_id,analyte,value,unit,measured_on\n"
                        "A-1,Cr,0.017,g/L,2026/12/01\n"
                        "A-2,Cr,12.5,mg/L,2026-12-02\n"
                        "A-9,Cr,8.0,mg/L,2026-12-03\n"
                        "A-3,Cr,oops,mg/L,not-a-date\n"),
        "rules.yaml": ("fields:\n"
                       "  sample_id:\n    type: string\n    role: key\n"
                       "  value:\n    type: numeric\n    unit: mg/L\n    min: 0\n    max: 100\n"
                       "  weight_g:\n    type: numeric\n    unit: g\n    min: 0\n    max: 1000\n"
                       "key:\n  - sample_id\n"
                       "sentinels:\n  - -999\n  - -777\n"),
    }
    write_files(tmp, files)
    make_xlsx(os.path.join(tmp, "sheet.xlsx"),
              [["id", "reading", "when"], ["X1", "4.5", "2026-01-02"], ["X2", "7.25", "2026-01-03"]])
    p, out, r = run_clean(tmp)
    check("C exit 0", p.returncode == 0)
    check("C status=complete", r["status"] == "complete")
    tnames = {t["name"]: t for t in r["tables"]}
    check("C 发现 3 张表（csv×2 + xlsx）", set(tnames) == {"samples", "results", "sheet"})
    check("C GBK 文件按 gb18030 正确解码", tnames["samples"]["encoding"] == "gb18030")
    check("C xlsx 被解析出行", tnames["sheet"]["n_rows_input"] == 2 and tnames["sheet"]["n_rows_kept"] == 2)
    srows = {x["_row_id"]: x for x in read_csv_dict(os.path.join(out, "cleaned_samples.csv"))}
    check("C GBK 中文正确（正常/缺失）", srows["1"]["note"] == "正常" and srows["4"]["note"] == "缺失")
    check("C 精度保留（12.50/13.00）", srows["1"]["weight_g"] == "12.50" and srows["2"]["weight_g"] == "13.00")
    check("C YAML 规则哨兵 -999 生效", srows["4"]["weight_g"] == "" and "missing:sentinel" in srows["4"]["_flags"])
    rrows = {x["_row_id"]: x for x in read_csv_dict(os.path.join(out, "cleaned_results.csv"))}
    check("C YAML 目标单位 mg/L：0.017 g/L -> 17", rrows["1"]["value"] == "17" and rrows["1"]["unit"] == "mg/L")
    check("C 非数值保留原文并标 non_numeric", rrows["4"]["value"] == "oops"
          and "non_numeric_in_numeric_col" in rrows["4"]["_flags"])
    check("C 日期非法保留原值并标 unparsed_date", "unparsed_date" in rrows["4"]["_flags"])
    check("C xlsx 数值列 reading 识别为 numeric", tnames["sheet"]["col_kind"].get("reading") == "numeric")
    check("C 字典从 YAML 解析（value max=100）", (r["dictionary"]["fields"].get("value") or {}).get("max") == 100.0)
    check("C key 从 YAML 解析", r["dictionary"]["key"] == ["sample_id"])
    cross = r["cross_table"]
    check("C 跨表检查报告了孤儿键", len(cross) >= 2 and sum(c["n_orphan"] for c in cross) == 2)
    orp = set()
    for c in cross:
        orp.update(c["orphan_examples"])
    check("C 孤儿键为 a-4/a-9（大小写归一后）", {"a-4", "a-9"} <= orp)
    oc = r["output_contract"]
    check("C 契约 list 全部非 null", all(v is not None for v in oc.values()))
    check("C duplicate_log 映射到 duplicate_log.csv", str(oc["duplicate_log"]).endswith("duplicate_log.csv"))
    check("C dictionary_rules 映射到 field_rules.json", str(oc["dictionary_rules"]).endswith("field_rules.json"))
    check("C qc_report 映射到 quality_report.json", str(oc["qc_report"]).endswith("quality_report.json"))
    check("C 一致性自检通过", r["consistency_check"]["ok"] is True)
    print("    out:", out)


# ---------------- D. 无显式主键 ----------------
def case_d():
    print("\n== D. 无字典无主键的长表")
    tmp = tempfile.mkdtemp(prefix="dc-d-")
    write_files(tmp, {
        "case.json": json.dumps({"case_id": "nokey-01", "output_contract": {"cleaned_table": "clean"}}),
        "long.csv": ("id,metric,value\n"
                     "S1,glucose,5.0\n"
                     "S1,hba1c,6.0\n"
                     "S1,glucose,5.0\n"
                     "S2,glucose,7.1\n"
                     "S2,glucose,8.2\n"),
    })
    p, out, r = run_clean(tmp)
    t = r["tables"][0]
    check("D exit 0", p.returncode == 0)
    check("D 无显式主键 -> full_row 模式", t["dedup_mode"] == "full_row" and t["key_columns"] == [])
    check("D 只删 1 条完全重复，保留 4 行", t["n_rows_kept"] == 4 and t["n_duplicates"] == 1)
    rows = read_csv_dict(os.path.join(out, "cleaned_long.csv"))
    check("D 同 ID 的不同指标/不同值未被误删", len(rows) == 4 and sum(1 for x in rows if x["id"] == "S1") == 2)


# ---------------- E. 边界与格式故障 ----------------
def case_e():
    print("\n== E. 边界：千分位/脚注/未知单位/量纲/枚举/必填/Excel 日期/mojibake")
    tmp = tempfile.mkdtemp(prefix="dc-e-")
    write_files(tmp, {
        "case.json": json.dumps({"case_id": "edge-01", "output_contract": {"cleaned_table": "clean"}}),
        "rules.json": json.dumps({
            "fields": {
                "val": {"type": "numeric", "unit": "mg/L", "min": 0, "max": 10000, "required": True},
                "pct": {"type": "numeric", "unit": "%", "min": 0, "max": 100},
                "code": {"type": "string", "allowed": ["A", "B"]},
                "day": {"type": "date"},
                "note": {"type": "string"},
            }
        }, ensure_ascii=False),
        "edge.csv": ("id,val,pct,code,day,note\n"
                     "E-1,\"1,234.5\",10,A,45658,cafÃ©\n"
                     "E-2,12.5*,20,C,2026-01-02,ok\n"
                     "E-3,5.0,30,A,2026-01-03,ok\n"
                     "E-4,,40,A,2026-01-04,ok\n"
                     "E-5,7.0,50,B,2026-01-05,ok\n"),
    })
    p, out, r = run_clean(tmp)
    check("E exit 0", p.returncode == 0)
    rows = {x["_row_id"]: x for x in read_csv_dict(os.path.join(out, "cleaned_edge.csv"))}
    check("E 千分位 1,234.5 -> 1234.5", rows["1"]["val"] == "1234.5")
    check("E 千分位记 number_reformatted", "number_reformatted" in rows["1"]["_flags"])
    check("E 脚注 12.5* -> 12.5 且记 footnote_stripped",
          rows["2"]["val"] == "12.5" and "footnote_stripped" in rows["2"]["_flags"])
    check("E 枚举外 C 记 invalid_category", "invalid_category" in rows["2"]["_flags"])
    check("E 必填缺失记 required_missing 且为空",
          rows["4"]["val"] == "" and "required_missing" in rows["4"]["_flags"] and "missing:blank" in rows["4"]["_flags"])
    check("E Excel 序列号 45658 -> 2025-01-01", rows["1"]["day"] == "2025-01-01"
          and "excel_serial_date" in rows["1"]["_flags"])
    check("E mojibake 还原 café", rows["1"]["note"] == "café")
    # 未知单位 / 量纲不匹配
    tmp2 = tempfile.mkdtemp(prefix="dc-e2-")
    write_files(tmp2, {
        "case.json": json.dumps({"case_id": "edge-02", "output_contract": {"cleaned_table": "clean"}}),
        "rules.json": json.dumps({"fields": {
            "v_unknown": {"type": "numeric", "unit": "furlong"},
            "v_dim": {"type": "numeric", "unit": "%"},
        }}),
        "t.csv": "id,v_unknown,v_dim,unit\nR1,3,10,furlong\nR2,2,5,g/L\n",
    })
    p2, out2, r2 = run_clean(tmp2)
    rows2 = {x["_row_id"]: x for x in read_csv_dict(os.path.join(out2, "cleaned_t.csv"))}
    check("E 未知单位记 unit_unknown 且保留数值", rows2["1"]["v_unknown"] == "3"
          and "unit_unknown" in rows2["1"]["_flags"])
    check("E 量纲不匹配（g/L vs %）记 unit_dim_mismatch 且原值保留",
          rows2["2"]["v_dim"] == "5" and "unit_dim_mismatch" in rows2["2"]["_flags"])
    check("E 一致性自检通过", r2["consistency_check"]["ok"] is True)


# ---------------- F. 缺少 case.json ----------------
def case_f():
    print("\n== F. 无 case.json")
    tmp = tempfile.mkdtemp(prefix="dc-f-")
    write_files(tmp, {"data.csv": "id,x\n1,10\n2,-999\n"})
    p, out, r = run_clean(tmp)
    check("F 仍正常退出", p.returncode == 0 and r is not None)
    check("F 无 case.json -> status=partial", r["status"] == "partial")
    check("F 仍完成清洗（哨兵留空）", r["summary"]["n_rows_kept"] == 2)
    rows = read_csv_dict(os.path.join(out, "cleaned_data.csv"))
    check("F 哨兵格为空 + 标记", rows[1]["x"] == "" and "missing:sentinel" in rows[1]["_flags"])
    check("F case_id 缺省为 unknown", r["case_id"] == "unknown")


# ---------------- G. v3 证据闭环 ----------------
def case_g():
    print("\n== G. v3 证据闭环")
    p, out, r = run_clean(CASE)
    need = ["change_log.csv", "rules.csv", "conflicts.csv", "dropped.csv", "outliers.csv",
            "quality_issues.csv", "report_metrics.json", "report_reconciliation.json",
            "evidence_manifest.json"]
    check("G 全部 9 类证据产物存在", all(os.path.exists(os.path.join(out, f)) for f in need))
    check("G report_reconciliation.all_match", r.get("report_reconciliation", {}).get("all_match") is True)
    check("G 证据链摘要写入 result.json", r.get("evidence_chain", {}).get("reconciliation_all_match") is True)
    cl = read_csv_dict(os.path.join(out, "change_log.csv"))
    check("G change_log 有原值/新值/依据", len(cl) >= 10 and all(
        ("raw_value" in row and "new_value" in row and "basis" in row) for row in cl))
    rules_rows = read_csv_dict(os.path.join(out, "rules.csv"))
    rids = {row["rule_id"] for row in rules_rows}
    check("G change_log 的 rule_id 全部关联 rules.csv", all(row["rule_id"] in rids for row in cl))
    dropped = read_csv_dict(os.path.join(out, "dropped.csv"))
    check("G dropped 行数等于去重数", len(dropped) == r["summary"]["n_duplicates"])
    vp = subprocess.run([sys.executable, os.path.join(SKILL, "scripts", "verify_evidence.py"), out],
                        capture_output=True, text=True)
    check("G verify_evidence.py 退出码 0", vp.returncode == 0)
    try:
        vr = json.loads(vp.stdout)
    except Exception:
        vr = {}
    check("G verify_evidence all_ok", vr.get("all_ok") is True)


def main():
    case_a()
    case_b()
    case_c()
    case_d()
    case_e()
    case_f()
    case_g()
    total = PASSED[0] + len(FAILS)
    print("\n%s  (%d/%d 断言通过)" % ("全部通过" if not FAILS else "有失败: " + ", ".join(FAILS),
                                   PASSED[0], total))
    res = {"suite": "scientific-data-cleaning synthetic selftest v3",
           "n_cases": 7, "n_assertions": total, "n_passed": PASSED[0], "n_failed": len(FAILS),
           "fails": FAILS,
           "note": "仅验证本地合成案例（A mini_case / B per-metric 长表+md 字典+工单 / C GBK+xlsx+YAML+跨表 / "
                   "D 无主键长表 / E 边界格式故障 / F 无 case.json / G v3 证据闭环），不代表官方固定案例结果"}
    with open(os.path.join(HERE, "selftest_result.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
