#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地自测：在注入故障的 mini_case 上跑 clean.py，断言关键行为。"""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
CASE = os.path.join(SKILL, "examples", "mini_case")
CLEAN = os.path.join(SKILL, "scripts", "clean.py")


def main():
    out = tempfile.mkdtemp(prefix="dc-out-")
    work = tempfile.mkdtemp(prefix="dc-work-")
    p = subprocess.run([sys.executable, CLEAN, "--input", CASE, "--work", work, "--output", out],
                       capture_output=True, text=True)
    print(p.stdout.strip() or p.stderr[-800:])
    assert p.returncode == 0, "clean.py 失败: %s" % p.stderr[-500:]
    with open(os.path.join(out, "result.json"), encoding="utf-8") as f:
        r = json.load(f)

    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)
        print(("  OK  " if cond else "  FAIL") + "  " + name)

    s = r["summary"]
    check("status=complete", r["status"] == "complete")
    check("输入 11 行", s["n_rows_input"] == 11)
    check("去重后 9 行", s["n_rows_kept"] == 9)
    check("重复 2 条", s["n_duplicates"] == 2)
    check("单位换算 1 条", s["n_conversions"] == 1)

    fl = r["tables"][0]["field_quality"]
    vf = fl["value"]["flag_counts"]
    check("哨兵 -999 标为 missing:sentinel", vf.get("missing:sentinel") == 1)
    check("未检测 标为 not_measured", vf.get("missing:not_measured") == 1)
    check("<LOD 标为 below_detection", vf.get("missing:below_detection") == 1)
    check("空值 标为 blank", vf.get("missing:blank") == 1)
    check("850 标为 out_of_range_high", vf.get("out_of_range_high") == 1)
    check("单位换算被记录", vf.get("unit_converted") == 1)

    # 不插补：清洗表里这些格必须为空
    import csv
    with open(os.path.join(out, "cleaned_sample.csv"), encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    ids = {x["sample_id"]: x for x in rows}
    check("S-003 未被填补（仍为空）", ids["S-003"]["value"] == "")
    check("S-004 未被填补（仍为空）", ids["S-004"]["value"] == "")
    check("S-006 0.017 g/L -> 17.0 mg/L", abs(float(ids["S-006"]["value"]) - 17.0) < 1e-9)
    check("日期归一化为 ISO", ids["S-001"]["measured_at"] == "2026-12-01")
    check("中文日期归一化", ids["S-007"]["measured_at"] == "2026-12-07")
    check("非法日期保留原值", ids["S-009"]["measured_at"] == "not a date")

    check("一致性自检通过", r["consistency_check"]["ok"] is True)
    check("output_contract 字段已回填", all(v is not None for v in r.get("output_contract", {}).values()))
    check("存在 run_log.json", os.path.exists(os.path.join(out, "run_log.json")))
    check("存在 conversion_log.csv", os.path.exists(os.path.join(out, "conversion_log.csv")))
    check("存在 raw_snapshot", os.path.exists(os.path.join(out, "raw_snapshot_sample.csv")))

    # v4 证据闭环断言
    for fn in ("change_log.csv", "rules.csv", "conflicts.csv", "dropped.csv",
               "outliers.csv", "quality_issues.csv", "report_metrics.json",
               "report_reconciliation.json", "evidence_manifest.json"):
        check("存在证据产物 " + fn, os.path.exists(os.path.join(out, fn)))
    check("report_reconciliation.all_match", r.get("report_reconciliation", {}).get("all_match") is True)
    check("evidence_chain 关联完整", r.get("evidence_chain", {}).get("reconciliation_all_match") is True)
    with open(os.path.join(out, "change_log.csv"), encoding="utf-8") as f:
        cl = list(csv.DictReader(f))
    with open(os.path.join(out, "rules.csv"), encoding="utf-8") as f:
        rr = list(csv.DictReader(f))
    rids = {x["rule_id"] for x in rr}
    check("change_log 非空", len(cl) > 0)
    check("change_log.rule_id 全部可在 rules.csv 关联", all(x["rule_id"] in rids for x in cl))
    with open(os.path.join(out, "dropped.csv"), encoding="utf-8") as f:
        check("dropped 行数 = 去重数", len(list(csv.DictReader(f))) == s["n_duplicates"])

    print("\n%s (%d 项失败)" % ("全部通过" if not fails else "有失败: " + ", ".join(fails), len(fails)))
    print("产物目录:", out)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
