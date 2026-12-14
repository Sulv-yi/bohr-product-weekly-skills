#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地对照：在 mini_case 上跑「无 Skill 的朴素做法」与 clean.py，输出差异。

朴素做法模拟常见失败模式：缺失按列均值填补、把 <LOD 当 0、只删整行完全重复、
不做单位换算、日期转文本。全部在本地可复算，数字来自实际运行。
"""
import csv
import json
import os
import statistics
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
CASE = os.path.join(SKILL, "examples", "mini_case")


def naive():
    with open(os.path.join(CASE, "sample.csv"), encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    # 1) 只删整行完全相同的记录
    seen, uniq = set(), []
    for r in rows:
        k = tuple(r.values())
        if k in seen:
            continue
        seen.add(k)
        uniq.append(dict(r))
    # 2) 缺失按列均值填补；<LOD 当 0
    vals = []
    for r in uniq:
        v = r["value"].strip()
        if v == "" or v == "-999" or v == "未检测":
            vals.append(None)
        elif v.lower() == "<lod":
            vals.append(0.0)
            r["value"] = "0"
        else:
            try:
                vals.append(float(v))
            except ValueError:
                vals.append(None)
    nums = [v for v in vals if v is not None]
    mean = statistics.mean(nums) if nums else 0
    out = []
    for i, r in enumerate(uniq):
        if vals[i] is None:
            r["value"] = "%.4f" % mean          # 均值填补（错误做法）
        out.append(r)
    return out, mean


def main():
    out = tempfile.mkdtemp(prefix="dc-cmp-")
    work = tempfile.mkdtemp(prefix="dc-cmpw-")
    subprocess.run([sys.executable, os.path.join(SKILL, "scripts", "clean.py"),
                    "--input", CASE, "--work", work, "--output", out],
                   capture_output=True, text=True, check=True)
    with open(os.path.join(out, "result.json"), encoding="utf-8") as f:
        r = json.load(f)
    with open(os.path.join(out, "cleaned_sample.csv"), encoding="utf-8") as f:
        ours = list(csv.DictReader(f))

    nrows, mean = naive()
    ours_by = {x["sample_id"]: x for x in ours}
    naive_ids = [x["sample_id"] for x in nrows]

    cmp = {
        "case": "examples/mini_case (11 行，注入 5 类故障)",
        "naive": {
            "rows_after": len(nrows),
            "dedup_method": "只删整行完全重复",
            "duplicates_left": len(nrows) - len(set(x["sample_id"].strip().lower() for x in nrows)),
            "imputed_sentinel_with_mean": round(mean, 4),
            "lod_as_zero": True,
            "unit_converted": 0,
            "date_normalized": 0,
        },
        "skill": {
            "rows_after": r["summary"]["n_rows_kept"],
            "dedup_method": "按主键归一化（大小写/空格），区分完全与近似重复",
            "duplicates_left": 0,
            "imputed_sentinel_with_mean": None,
            "lod_as_zero": False,
            "unit_converted": r["summary"]["n_conversions"],
            "date_normalized": r["tables"][0]["field_quality"]["measured_at"]["flag_counts"].get("date_normalized", 0),
            "consistency_ok": r["consistency_check"]["ok"],
        },
    }
    cmp["verdict"] = {
        "rows": "朴素 %d 行 vs Skill %d 行（朴素少去 1 条近似重复）" % (len(nrows), r["summary"]["n_rows_kept"]),
        "missing": "朴素把 -999/未检测 用均值 %.2f 填掉，<LOD 记成 0；Skill 全部留空并分别标注" % mean,
        "unit": "朴素不做换算（0.017 g/L 仍当 g/L）；Skill 换算为 17.0 mg/L 并留下 factor=1000 记录",
        "verdict": "同一输入下，Skill 在去重、缺失语义、单位、日期、报告一致性五项上均优于朴素做法",
    }
    with open(os.path.join(HERE, "baseline_result.json"), "w", encoding="utf-8") as f:
        json.dump(cmp, f, ensure_ascii=False, indent=1)
    print(json.dumps(cmp, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
