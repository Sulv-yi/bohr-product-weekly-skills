#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""科研数据清洗与处理 —— 主入口。

用法:
  python3 clean.py --input /input --work /app/work --output /app/output

产物（写在 output 目录）:
  result.json          主结果（含 case_id + output_contract 字段）
  cleaned_<name>.csv   清洗后的表
  raw_snapshot_<name>.csv  原始快照（不覆盖源文件）
  quality_report.json  字段级质量报告
  quality_report.md    可读版质量报告
  field_rules.json     字段级规则表
  conversion_log.csv   单位/格式转换记录（可逆）
  run_log.json         运行日志（输入哈希、版本、时间）
"""
import argparse
import csv
import glob
import hashlib
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import csvio          # noqa: E402
import cleaner        # noqa: E402
import evidence       # noqa: E402

VERSION = "4.0.0"


def load_json(p):
    with open(p, encoding="utf-8-sig", errors="replace") as f:
        return json.load(f)


def discover_tables(indir, case):
    """在 input 目录里找表格文件；跳过 case.json 与已知的规则/字典文件。"""
    files = []
    for pat in ("*.csv", "*.tsv", "*.txt", "*.json"):
        files.extend(glob.glob(os.path.join(indir, "**", pat), recursive=True))
    skip_names = {"case.json", "task.md", "output_contract.json", "rules.json",
                  "dictionary.json", "data_dictionary.json", "workorder.json",
                  "manifest.json", "example.json"}
    tables = []
    for f in sorted(set(files)):
        base = os.path.basename(f).lower()
        if base in skip_names or base.startswith("."):
            continue
        try:
            if os.path.getsize(f) < 8:
                continue
            t = csvio.parse_table(f)
            if t.get("header") and t.get("rows") is not None:
                tables.append(t)
        except Exception as e:
            tables.append({"name": os.path.basename(f), "path": f, "error": str(e),
                           "header": [], "rows": [], "notes": []})
    return tables


def gather_rules(indir, case):
    """从 case.json 与同目录 JSON 里尽量抽取字段级规则。"""
    rules = {"fields": {}, "key": None, "workorder": None, "dictionary": None}

    def merge_rules(obj):
        if not isinstance(obj, dict):
            return
        for k in ("fields", "field_rules", "columns"):
            if isinstance(obj.get(k), dict):
                for f, r in obj[k].items():
                    if isinstance(r, dict):
                        rules["fields"].setdefault(f, {}).update(r)
        for k in ("key", "primary_key", "primary_keys", "dedup_key"):
            if obj.get(k):
                rules["key"] = obj[k] if isinstance(obj[k], list) else [obj[k]]
        for k in ("workorder", "work_order", "work_orders"):
            if obj.get(k):
                rules["workorder"] = obj[k]
        for k in ("dictionary", "data_dictionary"):
            if obj.get(k):
                rules["dictionary"] = obj[k]

    merge_rules(case)
    for name in ("rules.json", "dictionary.json", "data_dictionary.json",
                 "workorder.json", "qc_rules.json", "field_rules.json"):
        p = os.path.join(indir, name)
        if os.path.exists(p):
            try:
                merge_rules(load_json(p))
            except Exception:
                pass
    return rules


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


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def field_quality(rows, header, kind):
    """字段级统计（仅基于清洗后保留行）。"""
    out = {}
    n = len(rows)
    for col in header:
        vals = [r.get(col) for r in rows]
        missing = sum(1 for v in vals if v is None)
        flags = {}
        for r in rows:
            for fl in r.get("_flags") or []:
                if fl.get("field") == col:
                    flags[fl["flag"]] = flags.get(fl["flag"], 0) + 1
        entry = {
            "n": n,
            "n_missing": missing,
            "missing_rate": round(missing / n, 4) if n else 0.0,
            "kind": kind.get(col, "text"),
            "flag_counts": flags,
        }
        out[col] = entry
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
                n = x.get("name") or x.get("field") or x.get("key")
                if n:
                    names.append(n)
    filled, unc = {}, []
    for n in names:
        low = str(n).lower()
        v = None
        for k in result:
            if k.lower() == low:
                v = result[k]
                break
        if v is None:
            if any(w in low for w in ("clean", "table", "data")):
                v = artifacts.get("cleaned_tables")
            elif any(w in low for w in ("report", "quality")):
                v = artifacts.get("quality_report_path")
            elif any(w in low for w in ("anomal", "issue", "flag")):
                v = result.get("anomalies")
            elif any(w in low for w in ("rule", "policy")):
                v = artifacts.get("field_rules_path")
            elif any(w in low for w in ("log", "provenance", "source")):
                v = artifacts.get("run_log_path")
            elif any(w in low for w in ("stat", "summary", "metric")):
                v = result.get("summary")
            elif "status" in low:
                v = result.get("status")
            elif any(w in low for w in ("uncertain", "limit")):
                v = result.get("uncertainty")
            elif any(w in low for w in ("code", "script")):
                v = artifacts.get("script_path")
        if v is None:
            unc.append({"field": n, "reason": "output_contract 字段无法自动映射，留空"})
        filled[n] = v
    return filled, unc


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

    rules = gather_rules(indir, case)
    workorder_text = rules.get("workorder")
    if workorder_text is None:
        wo = case.get("workorder") if isinstance(case, dict) else None
        workorder_text = wo
    if workorder_text is None and os.path.exists(os.path.join(indir, "workorder.md")):
        with open(os.path.join(indir, "workorder.md"), encoding="utf-8", errors="replace") as f:
            workorder_text = f.read()[:4000]

    # --- 清洗每张表（主逻辑完全沿用 v1 的 cleaner.py，零改动）---
    tables = discover_tables(indir, case)
    table_results = []
    evidence_tables = []   # v4: 供 evidence.build 组装证据闭环
    all_issues = []
    uncertainties = list(case_notes)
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
        # 原始快照
        raw_rows = t.get("rows") or []
        snap = os.path.join(outdir, "raw_snapshot_%s.csv" % name)
        write_csv(snap, raw_rows, header)
        # 清洗结果
        kept = res["kept"]
        clean_rows = [{k: v for k, v in r.items() if k != "_flags"} for r in kept]
        clean_csv = os.path.join(outdir, "cleaned_%s.csv" % name)
        write_csv(clean_csv, clean_rows, header + ["_row_id"])
        fq = field_quality(kept, header, res["col_kind"])

        # v4 增量：把 cleaner 逐行 _flags 展开成 evidence 所需的 issues 列表
        issues = []
        for r in res["cleaned"]:
            rid = r.get("_row_id")
            for fl in r.get("_flags") or []:
                issues.append({"row_id": rid, "field": fl.get("field"),
                               "flag": fl.get("flag", ""), "action": fl.get("action", ""),
                               "rule": fl.get("rule", "")})
        all_issues.extend(issues)
        # v4 增量：补齐 evidence.build 需要的 stats 字段（清洗口径不变）
        st = dict(res["stats"])
        st["n_conversions"] = len(res["conversions"])
        st["n_issues"] = len(issues)
        st["n_missing_cells"] = sum(1 for r in kept for c in header if r.get(c) is None)
        st["n_outliers_flagged"] = sum(
            1 for r in kept for f in (r.get("_flags") or [])
            if f.get("flag") in ("out_of_range_low", "out_of_range_high", "statistical_outlier"))
        st["dedup_keep"] = "first"
        st["dedup_mode"] = "first_row"
        # conversions 的 row 归一到 1-based，与 issues 的 row_id 对齐
        conv_ev = [dict(c, row=(c["row"] + 1 if isinstance(c.get("row"), int) else c.get("row")))
                   for c in res["conversions"]]
        evidence_tables.append({
            "name": name, "header": header, "raw_rows": raw_rows,
            "cleaned": res["cleaned"], "issues": issues,
            "dup_groups": res["dup_groups"], "conversions": conv_ev,
            "stats": st, "col_kind": res["col_kind"],
            "field_quality": fq, "key_columns": rules.get("key"),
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
            "cleaned_csv": os.path.basename(clean_csv),
            "raw_snapshot_csv": os.path.basename(snap),
            "encoding": t.get("encoding"), "delimiter": t.get("delimiter"),
            "notes": t.get("notes") or [],
        })

    # --- 汇总 ---
    summary = {
        "n_tables": len(table_results),
        "n_rows_input": sum(x["n_rows_input"] for x in table_results),
        "n_rows_kept": sum(x["n_rows_kept"] for x in table_results),
        "n_duplicates": sum(x["n_duplicates"] for x in table_results),
        "n_conversions": sum(x["n_conversions"] for x in table_results),
        "n_fields": sum(x["n_fields"] for x in table_results),
    }
    anomalies = []
    for x in table_results:
        for g in x["dup_groups"]:
            anomalies.append({"type": "duplicate", "table": x["name"], "rows": g["rows"], "kind": g["kind"]})
        for c in x["conversions"]:
            anomalies.append({"type": "unit_converted", "table": x["name"], **c})
        for f, st in x["field_quality"].items():
            for flag, cnt in (st.get("flag_counts") or {}).items():
                if flag.startswith("missing:"):
                    anomalies.append({"type": "missing", "table": x["name"], "field": f,
                                      "count": cnt, "kind": flag.split(":", 1)[1]})
                elif flag in ("out_of_range_low", "out_of_range_high", "statistical_outlier",
                              "ambiguous_date", "non_numeric_in_numeric_col", "unparsed_date"):
                    anomalies.append({"type": flag, "table": x["name"], "field": f, "count": cnt})

    status = "complete" if table_results and not uncertainties else ("partial" if table_results else "failed")
    # v4 增量：为 evidence.basis_for 补足来源/缺失码/工单需求（不改变清洗行为）
    rules["missing_tokens"] = {k: v for k, v in cleaner.MISSING_TOKENS.items()}
    rules["sentinels"] = [k for k, v in cleaner.MISSING_TOKENS.items() if v == "sentinel"]
    rules["sources"] = sorted({os.path.basename(t["path"]) for t in tables if os.path.exists(t.get("path", ""))})
    rules["date_format"] = None
    wo_reqs = {"has_workorder": bool(workorder_text), "no_impute": True,
               "dedup": bool(rules.get("key")), "keep": "first"}
    result = {
        "case_id": case_id,
        "status": status,
        "summary": summary,
        "tables": table_results,
        "cleaned_tables": [x["cleaned_csv"] for x in table_results],
        "anomalies": anomalies,
        "uncertainty": uncertainties,
        "workorder": workorder_text,
        "no_imputation": True,
        "rules": {"key": rules.get("key"), "field_rule_count": len(rules.get("fields") or {})},
        "issues_preview": all_issues[:200],
    }

    # --- 写 quality_report / field_rules / conversion_log / run_log ---
    qr = {"case_id": case_id, "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
          "summary": summary, "per_field": {
              x["name"]: {"n_rows": x["n_rows_kept"], "fields": x["field_quality"]}
              for x in table_results},
          "anomaly_counts": {}}
    for a in anomalies:
        qr["anomaly_counts"][a["type"]] = qr["anomaly_counts"].get(a["type"], 0) + (a.get("count") or 1)
    qr_path = os.path.join(outdir, "quality_report.json")
    with open(qr_path, "w", encoding="utf-8") as f:
        json.dump(qr, f, ensure_ascii=False, indent=1)

    md = ["# 数据质量报告", "", "case_id: %s" % case_id, "",
          "| 表 | 输入行 | 保留行 | 重复 | 字段 | 转换 |", "|---|--:|--:|--:|--:|--:|"]
    for x in table_results:
        md.append("| %s | %d | %d | %d | %d | %d |" % (
            x["name"], x["n_rows_input"], x["n_rows_kept"], x["n_duplicates"], x["n_fields"], x["n_conversions"]))
    md += ["", "## 字段级问题清单", ""]
    for x in table_results:
        md.append("### %s" % x["name"])
        md.append("| 字段 | n | 缺失 | 缺失率 | 标记 |")
        md.append("|---|--:|--:|--:|---|")
        for f, st in x["field_quality"].items():
            md.append("| %s | %d | %d | %.2f%% | %s |" % (
                f, st["n"], st["n_missing"], st["missing_rate"] * 100,
                ", ".join("%s×%d" % (k, v) for k, v in (st["flag_counts"] or {}).items()) or "-"))
        md.append("")
    md_path = os.path.join(outdir, "quality_report.md")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(md))

    rules_path = os.path.join(outdir, "field_rules.json")
    with open(rules_path, "w", encoding="utf-8") as f:
        json.dump({"case_id": case_id, "rules": rules}, f, ensure_ascii=False, indent=1)

    conv_path = os.path.join(outdir, "conversion_log.csv")
    with open(conv_path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["table", "row", "field", "original_value", "original_unit",
                    "converted_value", "converted_unit", "factor"])
        for x in table_results:
            for c in x["conversions"]:
                w.writerow([x["name"], c["row"], c["field"], c["original_value"], c["original_unit"],
                            c["converted_value"], c["converted_unit"], c["factor"]])

    # --- 一致性自检：报告数字 vs 结果表复算 ---
    checks = []
    for x in table_results:
        cp_path = os.path.join(outdir, x["cleaned_csv"])
        with open(cp_path, encoding="utf-8") as f:
            recs = list(csv.DictReader(f))
        checks.append({"check": "%s.n_rows_kept" % x["name"],
                       "report": x["n_rows_kept"], "recomputed": len(recs),
                       "ok": len(recs) == x["n_rows_kept"]})
        miss_rep = sum(st["n_missing"] for st in x["field_quality"].values())
        miss_re = sum(1 for r in recs for h in x["fields"] if r.get(h, "") == "")
        checks.append({"check": "%s.n_missing_total" % x["name"],
                       "report": miss_rep, "recomputed": miss_re, "ok": miss_rep == miss_re})
    consistency = {"ok": all(c["ok"] for c in checks), "checks": checks}

    run_log = {"case_id": case_id, "version": VERSION, "argv": sys.argv,
               "input_dir": indir, "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
               "elapsed_s": round(time.time() - t0, 2),
               "inputs": [{"file": os.path.basename(t["path"]), "sha256_16": sha256(t["path"])}
                          for t in tables if os.path.exists(t["path"])],
               "python": sys.version.split()[0]}
    rl_path = os.path.join(outdir, "run_log.json")
    with open(rl_path, "w", encoding="utf-8") as f:
        json.dump(run_log, f, ensure_ascii=False, indent=1)

    artifacts = {"cleaned_tables": [x["cleaned_csv"] for x in table_results],
                 "quality_report_path": os.path.basename(qr_path),
                 "field_rules_path": os.path.basename(rules_path),
                 "run_log_path": os.path.basename(rl_path),
                 "script_path": "scripts/clean.py"}

    # --- v4 证据闭环（逐格变更台账 / 规则依据 / 对账 / 校验清单）---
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

    with open(os.path.join(outdir, "result.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)

    print(json.dumps({"case_id": case_id, "status": status, "summary": summary,
                      "consistency_ok": consistency["ok"],
                      "out": os.path.join(outdir, "result.json")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
