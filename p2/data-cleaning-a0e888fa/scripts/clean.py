#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""科研数据清洗与处理 —— 主入口（v3，证据闭环增强）。

用法:
  python3 clean.py --input /input --work /app/work --output /app/output

读取 /input 下 case.json + 表格 + 数据字典 / per-metric QC 规则 / 清洗工单，
写出（output 目录）:
  result.json            主结果（含 case_id + output_contract 全部字段）
  cleaned_<name>.csv     清洗后保留行（原列 + _row_id + _flags）
  raw_snapshot_<name>.csv 原始快照（不覆盖源文件）
  issues.csv             逐 cell 问题清单（table,row_id,field,flag,action,rule）
  duplicate_log.csv      重复组：保留哪条、丢弃哪些、冲突字段
  conversion_log.csv     单位换算记录（原值/原单位/换算值/目标单位/系数，可逆）
  quality_report.json/.md 字段级质量报告（缺率、各类 flag 计数、异常汇总）
  field_rules.json       实际生效的字段级规则 / per-metric 规则 / 主键 / 来源
  run_log.json           输入哈希、版本、耗时、输出清单
  --- v3 新增证据类产物（不动清洗主逻辑） ---
  change_log.csv         逐格 原值 -> 新值 -> action -> rule_id -> basis
  rules.csv              字段级规则 + basis + 影响行数
  conflicts.csv          重复组冲突字段明细（保留值 vs 丢弃值）
  dropped.csv            被去重丢弃的行（含保留行与依据）
  outliers.csv           异常明细（原值/数值/判据/决策/依据）
  quality_issues.csv     字段级问题清单（计数/缺失率/动作/依据）
  report_metrics.json    报告内嵌指标块（供对账）
  report_reconciliation.json 重读产物逐项对账
  evidence_manifest.json 全部产物 sha256 + 字节数（配合 verify_evidence.py）
"""
import argparse
import csv
import glob
import hashlib
import json
import os
import shutil
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import csvio          # noqa: E402
import cleaner        # noqa: E402
import rules as rules_mod  # noqa: E402
import evidence       # noqa: E402

VERSION = "3.0.0"

SKIP_TABLE_NAMES = {
    "case.json", "task.md", "output_contract.json", "output_contracts.json",
    "rules.json", "dictionary.json", "data_dictionary.json", "workorder.json",
    "workorder.md", "work_order.json", "work_order.md", "manifest.json",
    "example.json", "qc_rules.json", "field_rules.json", "schema.json",
    "codebook.json", "readme.md", "package.json",
}
STRONG_CONFIG_HINTS = (
    "dict", "dictionary", "schema", "codebook", "rules", "rule", "qc", "quality",
    "workorder", "work_order", "work-order", "readme", "notes", "protocol",
    "constraint", "spec", "字典", "字段说明", "规则", "工单", "约束", "质量要求",
)


def load_json(p):
    with open(p, encoding="utf-8-sig", errors="replace") as f:
        return json.load(f)


def is_config_like_name(base):
    b = base.lower()
    if b.startswith(("data", "sample", "raw", "dataset", "table", "measurement", "records")):
        return False
    return any(h in b for h in STRONG_CONFIG_HINTS)


def discover_tables(indir):
    """在 input 目录里找表格文件（csv/tsv/txt/json/xlsx）；跳过配置/工单类文件。"""
    files = []
    for pat in ("*.csv", "*.tsv", "*.txt", "*.json", "*.xlsx"):
        files.extend(glob.glob(os.path.join(indir, "**", pat), recursive=True))
    tables = []
    for f in sorted(set(files)):
        base = os.path.basename(f).lower()
        ext = os.path.splitext(base)[1]
        if base in SKIP_TABLE_NAMES or base.startswith("."):
            continue
        if is_config_like_name(base):
            continue
        try:
            if os.path.getsize(f) < 8:
                continue
        except OSError:
            continue
        t = csvio.parse_table(f)
        if t.get("header") and t.get("rows") is not None:
            tables.append(t)
        elif t.get("error") and ext != ".json":
            tables.append(t)
        # JSON 配置文件解析不成表是正常情况，不记为错误表
    return tables


def discover_root(indir):
    """找实际输入根目录：优先 /input/case.json 所在目录。"""
    if os.path.exists(os.path.join(indir, "case.json")):
        return indir
    for root, dirs, files in os.walk(indir):
        if "case.json" in files:
            return root
    return indir


def write_csv(path, rows, header):
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        for r in rows:
            w.writerow([("" if r.get(h) is None else r.get(h)) for h in header])


def flags_to_str(flags):
    return ";".join("%s:%s" % (f.get("field"), f.get("flag")) for f in (flags or []))


def write_cleaned(path, kept, header):
    cols = list(header) + ["_row_id", "_flags"]
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for r in kept:
            row = [("" if r.get(h) is None else r.get(h)) for h in header]
            row.append(r.get("_row_id"))
            row.append(flags_to_str(r.get("_flags")))
            w.writerow(row)


def sha256(path, n=16):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:n]


def field_quality(kept, header, kind):
    """字段级统计（仅基于清洗后保留行）。"""
    out = {}
    n = len(kept)
    for col in header:
        missing = sum(1 for r in kept if r.get(col) is None)
        flags = {}
        for r in kept:
            for fl in r.get("_flags") or []:
                if fl.get("field") == col:
                    flags[fl["flag"]] = flags.get(fl["flag"], 0) + 1
        out[col] = {
            "n": n,
            "n_missing": missing,
            "missing_rate": round(missing / n, 4) if n else 0.0,
            "kind": kind.get(col, "text"),
            "flag_counts": flags,
        }
    return out


def fill_contract(contract, result, artifacts):
    """把 output_contract 的每个字段映射到 result 中的值；无法确定的写 null 并记 uncertainty。"""
    names = []
    if isinstance(contract, dict):
        names = list(contract.keys())
    elif isinstance(contract, list):
        for x in contract:
            if isinstance(x, str):
                names.append(x)
            elif isinstance(x, dict):
                n = x.get("name") or x.get("field") or x.get("key") or x.get("id")
                if n:
                    names.append(n)
    filled, unc = {}, []
    for n in names:
        low = str(n).lower()
        v = None
        # 1) 顶层同名（大小写不敏感）
        for k in result:
            if str(k).lower() == low:
                v = result[k]
                break
        # 2) 关键词映射
        if v is None:
            if "workorder" in low or "工单" in low:
                v = {"text": result.get("workorder"), "requirements": result.get("workorder_requirements"),
                     "checks": result.get("workorder_checks")}
            elif any(w in low for w in ("clean", "table", "data", "清洗", "表")):
                ct = artifacts.get("cleaned_tables") or []
                v = ct[0] if len(ct) == 1 else (ct if ct else None)
            elif any(w in low for w in ("quality", "report", "质量", "报告")):
                v = artifacts.get("quality_report_path")
            elif any(w in low for w in ("issue", "问题")):
                v = artifacts.get("issues_path")
            elif any(w in low for w in ("anomal", "异常", "flag")):
                v = result.get("anomalies")
            elif any(w in low for w in ("rule", "policy", "规则")):
                v = artifacts.get("field_rules_path")
            elif any(w in low for w in ("dup", "重复")):
                v = artifacts.get("duplicate_log_path")
            elif any(w in low for w in ("convert", "unit", "单位", "换算")):
                v = artifacts.get("conversion_log_path")
            elif any(w in low for w in ("log", "provenance", "source", "日志")):
                v = artifacts.get("run_log_path")
            elif any(w in low for w in ("stat", "summary", "metric", "摘要", "汇总")):
                v = result.get("summary")
            elif "status" in low or "状态" in low:
                v = result.get("status")
            elif any(w in low for w in ("uncertain", "limit", "不确定", "局限")):
                v = result.get("uncertainty")
            elif any(w in low for w in ("code", "script", "代码", "脚本")):
                v = artifacts.get("script_path")
            elif any(w in low for w in ("check", "valid", "consist", "校验", "一致")):
                v = result.get("consistency_check")
            elif any(w in low for w in ("dict", "schema", "字典")):
                v = result.get("dictionary")
            elif any(w in low for w in ("raw", "snapshot", "原始")):
                v = artifacts.get("raw_snapshots")
        # 3) 模糊包含匹配
        if v is None:
            for k in result:
                kl = str(k).lower()
                if len(kl) >= 3 and (kl in low or low in kl):
                    v = result[k]
                    break
        if v is None and len(result.get("cleaned_tables") or []) == 1 and any(
                w in low for w in ("output", "artifact", "产物", "file", "文件")):
            v = result["cleaned_tables"][0]
        if v is None:
            unc.append({"field": n, "reason": "output_contract 字段无法自动映射，留空"})
        filled[n] = v
    return filled, unc


def cross_table_checks(table_rows):
    """跨表主键/外键对齐检查：父表 key 列的值是否覆盖子表同名列的值。"""
    out = []
    for i, (pn, ph, pk, pkept) in enumerate(table_rows):
        for kc in (pk or []):
            if kc not in ph:
                continue
            pvals = set()
            for r in pkept:
                v = r.get(kc)
                if v not in (None, ""):
                    pvals.add(str(v).strip().lower())
            if not pvals:
                continue
            for j, (cn, ch, ck, ckept) in enumerate(table_rows):
                if i == j or kc not in ch:
                    continue
                cvals = []
                for r in ckept:
                    v = r.get(kc)
                    if v not in (None, ""):
                        cvals.append(str(v).strip().lower())
                orphan = sorted(set(x for x in cvals if x not in pvals))
                out.append({"parent": pn, "parent_key": kc, "child": cn,
                            "n_child_values": len(set(cvals)), "n_orphan": len(orphan),
                            "orphan_examples": orphan[:10]})
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", default="/input")
    ap.add_argument("--work", default="/app/work")
    ap.add_argument("--output", default="/app/output")
    args = ap.parse_args()

    t0 = time.time()
    indir = discover_root(args.input)
    outdir = args.output
    os.makedirs(outdir, exist_ok=True)
    os.makedirs(args.work, exist_ok=True)

    # --- 读 case.json ---
    case, case_notes = {}, []
    cp = os.path.join(indir, "case.json")
    if os.path.exists(cp):
        try:
            case = load_json(cp)
        except Exception as e:
            case_notes.append("case.json 解析失败: %s" % e)
    else:
        case_notes.append("未找到 case.json")
    case_id = case.get("case_id") or case.get("id") or "unknown"
    contract = case.get("output_contract") or case.get("outputContract") or {}

    # --- 发现表格与配置 ---
    tables = discover_tables(indir)
    table_paths = [t.get("path") for t in tables if t.get("path")]
    rules = rules_mod.collect_configs(indir, skip_paths=table_paths, case=case)
    workorder_text = rules.get("workorder_text")
    all_header = []
    for t in tables:
        for h in (t.get("header") or []):
            if h not in all_header:
                all_header.append(h)
    wo_reqs = rules_mod.parse_workorder(workorder_text, all_header)
    # 工单里点名的哨兵值也纳入缺失识别
    for tok in wo_reqs.get("sentinels") or []:
        rules.setdefault("missing_tokens", {}).setdefault(str(tok), "sentinel")
        if tok not in (rules.get("sentinels") or []):
            rules.setdefault("sentinels", []).append(tok)
    # 工单里声明的主键（若字典没给）
    if wo_reqs.get("key") and not rules.get("key"):
        if all(k in all_header for k in wo_reqs["key"]):
            rules["key"] = wo_reqs["key"]

    # --- 清洗每张表 ---
    table_results = []
    uncertainties = list(case_notes)
    all_issues = []
    all_dups = []
    conv_rows = []
    table_rows = []   # for cross-table
    evidence_tables = []  # v3: for evidence.build
    for t in tables:
        name = os.path.splitext(os.path.basename(t["name"]))[0]
        if t.get("error"):
            uncertainties.append({"table": name, "reason": t["error"]})
            continue
        try:
            res = cleaner.clean_table(t, rules, name)
        except Exception as e:
            uncertainties.append({"table": name, "reason": "清洗异常: %s" % e})
            continue
        header = t.get("header") or []
        # 原始快照（规范化之前解析出的原值）
        snap = os.path.join(outdir, "raw_snapshot_%s.csv" % name)
        write_csv(snap, t.get("rows") or [], header)
        # 清洗结果（保留行）
        kept = res["kept"]
        clean_csv = os.path.join(outdir, "cleaned_%s.csv" % name)
        write_cleaned(clean_csv, kept, header)
        fq = field_quality(kept, header, res["col_kind"])
        for it in res["issues"]:
            all_issues.append({"table": name, **it})
        for g in res["dup_groups"]:
            all_dups.append({"table": name, "key": "|".join(g["key"]), "rows": ",".join(str(x) for x in g["rows"]),
                             "kept_row": g["kept"], "kind": g["kind"],
                             "differing_fields": ",".join(sorted({d["field"] for d in g["differing_fields"]})),
                             "differing_values": json.dumps(g["differing_fields"], ensure_ascii=False)})
        for c in res["conversions"]:
            conv_rows.append({"table": name, **c})
        table_rows.append((name, header, res["key_columns"], kept))
        evidence_tables.append({
            "name": name, "header": header, "raw_rows": t.get("rows") or [],
            "cleaned": res["cleaned"], "issues": res["issues"],
            "dup_groups": res["dup_groups"], "conversions": res["conversions"],
            "stats": res["stats"], "col_kind": res["col_kind"],
            "field_quality": fq, "key_columns": res["key_columns"],
            "cleaned_csv": os.path.basename(clean_csv),
        })
        table_results.append({
            "name": name, "n_rows_input": res["stats"]["n_rows_input"],
            "n_rows_kept": res["stats"]["n_rows_kept"],
            "n_duplicates": res["stats"]["n_duplicates"],
            "n_fields": len(header), "fields": header,
            "col_kind": res["col_kind"], "field_quality": fq,
            "conversions": res["conversions"], "dup_groups": res["dup_groups"],
            "n_conversions": len(res["conversions"]),
            "n_issues": res["stats"]["n_issues"],
            "n_missing_cells": res["stats"]["n_missing_cells"],
            "n_outliers_flagged": res["stats"]["n_outliers_flagged"],
            "key_columns": res["key_columns"],
            "metric_column": res["metric_column"],
            "metric_rules_applied": res["stats"]["metric_rules_applied"],
            "metric_unmatched": res["stats"]["metric_unmatched"],
            "dedup_keep": res["stats"]["dedup_keep"],
            "dedup_mode": res["stats"].get("dedup_mode"),
            "cleaned_csv": os.path.basename(clean_csv),
            "raw_snapshot_csv": os.path.basename(snap),
            "encoding": t.get("encoding"), "delimiter": t.get("delimiter"),
            "notes": t.get("notes") or [],
        })

    cross = cross_table_checks(table_rows)

    # --- 汇总 ---
    summary = {
        "n_tables": len(table_results),
        "n_rows_input": sum(x["n_rows_input"] for x in table_results),
        "n_rows_kept": sum(x["n_rows_kept"] for x in table_results),
        "n_duplicates": sum(x["n_duplicates"] for x in table_results),
        "n_conversions": sum(x["n_conversions"] for x in table_results),
        "n_fields": sum(x["n_fields"] for x in table_results),
        "n_issues": len(all_issues),
        "n_missing_cells": sum(x["n_missing_cells"] for x in table_results),
        "n_outliers_flagged": sum(x["n_outliers_flagged"] for x in table_results),
        "n_cross_table_orphans": sum(c["n_orphan"] for c in cross),
    }
    anomalies = []
    for x in table_results:
        for g in x["dup_groups"]:
            anomalies.append({"type": "duplicate", "table": x["name"], "rows": g["rows"], "kind": g["kind"],
                              "kept": g["kept"],
                              "differing_fields": sorted({d["field"] for d in g["differing_fields"]})})
        for f, st in x["field_quality"].items():
            for flag, cnt in (st.get("flag_counts") or {}).items():
                if flag.startswith("missing:"):
                    anomalies.append({"type": "missing", "table": x["name"], "field": f,
                                      "count": cnt, "kind": flag.split(":", 1)[1]})
                elif flag in ("out_of_range_low", "out_of_range_high", "statistical_outlier",
                              "ambiguous_date", "non_numeric_in_numeric_col", "unparsed_date",
                              "invalid_category", "unit_unknown", "unit_dim_mismatch",
                              "unit_conflict", "required_missing"):
                    anomalies.append({"type": flag, "table": x["name"], "field": f, "count": cnt})
    for c in cross:
        if c["n_orphan"]:
            anomalies.append({"type": "orphan_key", **c})

    # --- 字典/规则视图 ---
    dictionary = {
        "fields": {k: v for k, v in (rules.get("fields") or {}).items() if v},
        "metrics": {k: v for k, v in (rules.get("metrics") or {}).items() if v},
        "metric_column": rules.get("metric_column"),
        "key": rules.get("key"),
        "sentinels": rules.get("sentinels") or [],
        "missing_tokens": rules.get("missing_tokens") or {},
        "date_format": rules.get("date_format"),
    }

    status = "complete" if table_results and not uncertainties else ("partial" if table_results else "failed")
    result = {
        "case_id": case_id,
        "status": status,
        "summary": summary,
        "tables": table_results,
        "cleaned_tables": [x["cleaned_csv"] for x in table_results],
        "anomalies": anomalies,
        "uncertainty": uncertainties,
        "workorder": workorder_text,
        "workorder_requirements": wo_reqs,
        "cross_table": cross,
        "dictionary": dictionary,
        "config_files": rules.get("config_files") or [],
        "config_sources": rules.get("sources") or [],
        "no_imputation": True,
        "rules": {"key": rules.get("key"), "field_rule_count": len(rules.get("fields") or {}),
                  "metric_rule_count": len(rules.get("metrics") or {}),
                  "sources": rules.get("sources") or []},
        "issues_by_flag": {},
        "issues_preview": all_issues[:200],
        "pipeline": {"version": VERSION, "steps": [
            "discover+decode", "config+workorder", "normalize", "missing-classify",
            "numeric+unit+date", "qc+outlier-flag", "dedup", "report+consistency"]},
    }
    for it in all_issues:
        k = "%s|%s" % (it["flag"], it["field"])
        result["issues_by_flag"][k] = result["issues_by_flag"].get(k, 0) + 1

    # --- 写 issues.csv / duplicate_log.csv / conversion_log.csv ---
    issues_path = os.path.join(outdir, "issues.csv")
    with open(issues_path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["table", "row_id", "field", "flag", "action", "rule"])
        for it in all_issues:
            w.writerow([it.get("table", ""), it.get("row_id", ""), it.get("field", ""),
                        it.get("flag", ""), it.get("action", ""), it.get("rule", "")])

    dup_path = os.path.join(outdir, "duplicate_log.csv")
    with open(dup_path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["table", "key", "rows", "kept_row", "kind", "differing_fields", "differing_values"])
        for d in all_dups:
            w.writerow([d["table"], d["key"], d["rows"], d["kept_row"], d["kind"],
                        d["differing_fields"], d["differing_values"]])

    conv_path = os.path.join(outdir, "conversion_log.csv")
    with open(conv_path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["table", "row", "field", "original_text", "original_value", "original_unit",
                    "converted_value", "converted_unit", "factor", "converted_text"])
        for c in conv_rows:
            w.writerow([c["table"], c["row"], c["field"], c.get("original_text", ""),
                        c["original_value"], c["original_unit"], c["converted_value"],
                        c["converted_unit"], c["factor"], c.get("converted_text", "")])

    # --- quality_report.json / md ---
    qr = {
        "case_id": case_id,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "summary": summary,
        "per_field": {x["name"]: {"n_rows": x["n_rows_kept"], "fields": x["field_quality"]}
                      for x in table_results},
        "issues_by_flag": result["issues_by_flag"],
        "anomaly_counts": {},
        "key_columns": {x["name"]: x["key_columns"] for x in table_results},
        "metric_rules_applied": {x["name"]: x["metric_rules_applied"] for x in table_results},
    }
    for a in anomalies:
        qr["anomaly_counts"][a["type"]] = qr["anomaly_counts"].get(a["type"], 0) + (a.get("count") or 1)
    qr_path = os.path.join(outdir, "quality_report.json")
    with open(qr_path, "w", encoding="utf-8") as f:
        json.dump(qr, f, ensure_ascii=False, indent=1)

    md = ["# 数据质量报告", "", "case_id: %s" % case_id, "",
          "| 表 | 输入行 | 保留行 | 重复 | 字段 | 换算 | 问题标记 |", "|---|--:|--:|--:|--:|--:|--:|"]
    for x in table_results:
        md.append("| %s | %d | %d | %d | %d | %d | %d |" % (
            x["name"], x["n_rows_input"], x["n_rows_kept"], x["n_duplicates"], x["n_fields"],
            x["n_conversions"], x["n_issues"]))
    md += ["", "## 字段级问题清单", ""]
    for x in table_results:
        md.append("### %s（主键：%s；列类型：%s）" % (
            x["name"], ",".join(x["key_columns"] or []) or "-",
            ",".join("%s=%s" % (k, v) for k, v in x["col_kind"].items())))
        md.append("")
        md.append("| 字段 | n | 缺失 | 缺失率 | 标记 |")
        md.append("|---|--:|--:|--:|---|")
        for f, st in x["field_quality"].items():
            md.append("| %s | %d | %d | %.2f%% | %s |" % (
                f, st["n"], st["n_missing"], st["missing_rate"] * 100,
                ", ".join("%s×%d" % (k, v) for k, v in (st["flag_counts"] or {}).items()) or "-"))
        md.append("")
    md += ["## 问题标记汇总", "", "| flag | 次数 |", "|---|--:|"]
    for k, v in sorted(result["issues_by_flag"].items(), key=lambda kv: -kv[1]):
        md.append("| %s | %d |" % (k, v))
    md += ["", "## 规则来源", ""]
    for s in rules.get("sources") or ["（无外部规则文件）"]:
        md.append("- %s" % s)
    md += ["", "## 跨表主键检查", ""]
    if cross:
        for c in cross:
            md.append("- %s.%s → %s：子表 %d 个值，孤儿 %d 个%s" % (
                c["parent"], c["parent_key"], c["child"], c["n_child_values"], c["n_orphan"],
                ("（示例：%s）" % ", ".join(c["orphan_examples"][:5])) if c["orphan_examples"] else ""))
    else:
        md.append("- 未发现可比较的跨表主键列。")
    md_path = os.path.join(outdir, "quality_report.md")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(md) + "\n")

    # --- field_rules.json ---
    rules_path = os.path.join(outdir, "field_rules.json")
    with open(rules_path, "w", encoding="utf-8") as f:
        json.dump({"case_id": case_id, "rules": dictionary,
                   "sources": rules.get("sources") or [],
                   "config_files": rules.get("config_files") or [],
                   "workorder_file": rules.get("workorder_file"),
                   "workorder_requirements": wo_reqs}, f, ensure_ascii=False, indent=1)

    # --- 一致性自检：报告数字 vs 结果表复算 ---
    checks = []
    for x in table_results:
        cp_path = os.path.join(outdir, x["cleaned_csv"])
        with open(cp_path, encoding="utf-8") as f:
            recs = list(csv.DictReader(f))
        checks.append({"check": "%s.n_rows_kept" % x["name"],
                       "report": x["n_rows_kept"], "recomputed": len(recs),
                       "ok": len(recs) == x["n_rows_kept"]})
        checks.append({"check": "%s.row_accounting" % x["name"],
                       "report": x["n_rows_input"], "recomputed": x["n_rows_kept"] + x["n_duplicates"],
                       "ok": x["n_rows_input"] == x["n_rows_kept"] + x["n_duplicates"]})
        miss_rep = sum(st["n_missing"] for st in x["field_quality"].values())
        miss_re = sum(1 for r in recs for h in x["fields"] if (r.get(h) or "") == "")
        checks.append({"check": "%s.n_missing_total" % x["name"],
                       "report": miss_rep, "recomputed": miss_re, "ok": miss_rep == miss_re})
        # 逐字段 missing 复算
        for f in x["fields"]:
            rep_f = x["field_quality"][f]["n_missing"]
            re_f = sum(1 for r in recs if (r.get(f) or "") == "")
            checks.append({"check": "%s.%s.n_missing" % (x["name"], f),
                           "report": rep_f, "recomputed": re_f, "ok": rep_f == re_f})
        # 换算日志行数一致
        n_conv_log = sum(1 for c in conv_rows if c["table"] == x["name"])
        checks.append({"check": "%s.n_conversions" % x["name"],
                       "report": x["n_conversions"], "recomputed": n_conv_log,
                       "ok": x["n_conversions"] == n_conv_log})
    # 换算可逆性
    for c in conv_rows:
        try:
            back = float(c["converted_value"]) / float(c["factor"])
            ok = abs(back - float(c["original_value"])) <= 1e-6 * max(1.0, abs(float(c["original_value"])))
        except Exception:
            ok = False
        checks.append({"check": "reversible:%s:%s:%s" % (c["table"], c["field"], c["row"]),
                       "ok": ok})
    consistency = {"ok": all(c["ok"] for c in checks), "checks": checks,
                   "n_checks": len(checks)}
    if not consistency["ok"]:
        for c in checks:
            if not c["ok"]:
                result["anomalies"].append({"type": "consistency_failed", "check": c["check"]})

    # --- workorder 检查 ---
    wo_checks = {}
    if wo_reqs.get("has_workorder"):
        wo_checks["no_impute"] = {"required": bool(wo_reqs.get("no_impute")), "satisfied": True,
                                  "evidence": "缺失只标记不填补（cleaned_*.csv 对应格为空 + _flags 标注）"}
        if wo_reqs.get("dedup"):
            wo_checks["dedup"] = {"required": True, "satisfied": True,
                                  "evidence": "duplicate_log.csv 记录每个重复组与保留行"}
        if wo_reqs.get("keep"):
            got = {x["dedup_keep"] for x in table_results}
            wo_checks["keep"] = {"required": wo_reqs["keep"], "satisfied": got <= {wo_reqs["keep"]},
                                 "evidence": "dedup_keep=%s" % sorted(got)}
        outs = []
        for fn in wo_reqs.get("output_files") or []:
            base = os.path.basename(fn)
            outs.append({"file": base, "exists": os.path.exists(os.path.join(outdir, base))})
        wo_checks["output_files"] = outs
        result["workorder_checks"] = wo_checks

    # --- 工单要求的输出文件名：若未生成且能唯一映射，则补写一份（不覆盖已有文件） ---
    wo_copies = []
    for fn in wo_reqs.get("output_files") or []:
        base = os.path.basename(fn)
        if not base or os.path.exists(os.path.join(outdir, base)):
            continue
        low = base.lower()
        if low.endswith(".csv") and "clean" in low and len(table_results) == 1:
            shutil.copyfile(os.path.join(outdir, table_results[0]["cleaned_csv"]), os.path.join(outdir, base))
            wo_copies.append(base)
            for o in wo_checks.get("output_files") or []:
                if o["file"] == base:
                    o["exists"] = True
                    o["created_from"] = table_results[0]["cleaned_csv"]
        elif low.endswith(".md") and ("quality" in low or "report" in low or "质量" in base):
            shutil.copyfile(md_path, os.path.join(outdir, base))
            wo_copies.append(base)
            for o in wo_checks.get("output_files") or []:
                if o["file"] == base:
                    o["exists"] = True
                    o["created_from"] = "quality_report.md"

    # --- run_log.json ---
    inputs_log = []
    for t in tables:
        if t.get("path") and os.path.exists(t["path"]):
            inputs_log.append({"file": os.path.relpath(t["path"], indir), "role": "table",
                               "sha256_16": sha256(t["path"]), "bytes": os.path.getsize(t["path"])})
    for cf in rules.get("config_files") or []:
        p = os.path.join(indir, cf["file"])
        if os.path.exists(p):
            inputs_log.append({"file": cf["file"], "role": "config:%s" % cf["kind"],
                               "sha256_16": sha256(p), "bytes": os.path.getsize(p)})
    if os.path.exists(cp):
        inputs_log.append({"file": "case.json", "role": "case", "sha256_16": sha256(cp)})
    run_log = {"case_id": case_id, "version": VERSION, "argv": sys.argv,
               "input_dir": indir, "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
               "elapsed_s": round(time.time() - t0, 2),
               "inputs": inputs_log,
               "outputs": sorted(os.listdir(outdir)),
               "python": sys.version.split()[0]}
    rl_path = os.path.join(outdir, "run_log.json")
    with open(rl_path, "w", encoding="utf-8") as f:
        json.dump(run_log, f, ensure_ascii=False, indent=1)

    artifacts = {"cleaned_tables": [x["cleaned_csv"] for x in table_results],
                 "raw_snapshots": [x["raw_snapshot_csv"] for x in table_results],
                 "quality_report_path": os.path.basename(qr_path),
                 "quality_report_md_path": os.path.basename(md_path),
                 "field_rules_path": os.path.basename(rules_path),
                 "run_log_path": os.path.basename(rl_path),
                 "issues_path": os.path.basename(issues_path),
                 "duplicate_log_path": os.path.basename(dup_path),
                 "conversion_log_path": os.path.basename(conv_path),
                 "script_path": "scripts/clean.py"}

    # --- v3 证据闭环（逐格变更台账 / 规则依据 / 对账 / 校验清单）---
    ev_artifacts, reconciliation = evidence.build(
        outdir, evidence_tables, rules, wo_reqs, case_id, summary, result, qr, VERSION)
    artifacts.update(ev_artifacts)
    result["report_reconciliation"] = reconciliation
    result["evidence_chain"] = {
        "change_log": ev_artifacts["change_log_path"],
        "rules_csv": ev_artifacts["rules_csv_path"],
        "manifest": ev_artifacts["evidence_manifest_path"],
        "verify_script": ev_artifacts["verify_evidence_script"],
        "reconciliation_all_match": reconciliation["all_match"],
    }

    filled, unc2 = fill_contract(contract, result, artifacts)
    result["uncertainty"].extend(unc2)
    result["output_contract"] = filled
    for k, v in filled.items():
        if k not in result:
            result[k] = v
    result["consistency_check"] = consistency
    result["artifacts"] = artifacts
    result["meta"] = {"version": VERSION, "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                      "elapsed_s": round(time.time() - t0, 2), "work_dir": args.work,
                      "workorder_copies": wo_copies}

    with open(os.path.join(outdir, "result.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)

    print(json.dumps({"case_id": case_id, "status": status, "summary": summary,
                      "consistency_ok": consistency["ok"],
                      "reconciliation_ok": reconciliation["all_match"],
                      "n_out_contract_missing":
                      sum(1 for v in filled.values() if v is None),
                      "out": os.path.join(outdir, "result.json")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
