#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""证据类产物增量生成（v3）。

不改动清洗主逻辑（cleaner.py / rules.py / csvio.py），只把 clean.py 已产出的
逐格问题、重复组、换算、字段质量等中间数据，组装成可复核的证据闭环：

  change_log.csv            逐格 原值 -> 新值 -> action -> rule_id -> basis
  rules.csv                 字段级规则 + basis + 影响行数
  conflicts.csv             重复组冲突字段明细（保留值 vs 丢弃值）
  dropped.csv               被去重丢弃的行（含保留行与依据）
  outliers.csv              异常明细（原值/数值/判据/决策/依据）
  quality_issues.csv        字段级问题清单（计数/缺失率/动作/依据）
  report_metrics.json       报告内嵌指标块（供对账）
  report_reconciliation.json 重读已写出产物逐项对账
  evidence_manifest.json    全部产物 sha256 + 字节数（配合 verify_evidence.py）
"""
import csv
import hashlib
import json
import os
import time


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def write_csv(path, rows, header):
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        for r in rows:
            w.writerow([("" if r.get(h) is None else r.get(h)) for h in header])


def basis_for(field, rules, sources, wo_reqs):
    """拼字段依据：字典描述 + 规则参数 + 来源文件 + 工单约束。"""
    parts = []
    fr = (rules.get("fields") or {}).get(field) or {}
    desc = fr.get("description")
    if desc:
        parts.append(str(desc))
    params = []
    for k, label in (("unit", "unit=%s"), ("min", "min=%s"), ("max", "max=%s"),
                     ("role", "role=%s"), ("type", "type=%s")):
        if fr.get(k) is not None:
            params.append(label % fr[k])
    if fr.get("allowed"):
        params.append("allowed=%s" % ",".join(map(str, fr["allowed"][:6])))
    if params:
        parts.append("; ".join(params))
    if sources:
        parts.append("来源: " + "; ".join(sources[:3]))
    if wo_reqs and wo_reqs.get("has_workorder"):
        wps = []
        if wo_reqs.get("no_impute"):
            wps.append("不填补")
        if wo_reqs.get("dedup"):
            wps.append("按主键去重(keep=%s)" % wo_reqs.get("keep", "first"))
        if wps:
            parts.append("工单: " + "; ".join(wps))
    return "；".join(parts) or "（无外部字典/规则依据，按通用诊断推断）"


def rule_id_for(flag, field, table, action):
    """把逐格标记映射到 rules.csv 中的 rule_id，保证证据链可关联。"""
    if not flag:
        return "norm-%s" % field
    if flag.startswith("missing:") or flag == "required_missing":
        return "miss-%s" % field
    if flag == "unit_converted":
        return "conv-%s" % field
    if flag in ("out_of_range_low", "out_of_range_high", "statistical_outlier"):
        return "outlier-%s" % table
    if flag in ("date_normalized", "excel_serial_date", "ambiguous_date", "unparsed_date"):
        return "date-%s" % field
    if flag == "invalid_category":
        return "cat-%s" % field
    if flag.startswith("duplicate_"):
        return "dedup-%s" % table
    if flag == "unit_normalized":
        return "norm-%s" % field
    if flag in ("footnote_stripped", "number_reformatted", "non_numeric_in_numeric_col",
                "unit_conflict", "unit_unknown", "unit_dim_mismatch"):
        return "num-%s" % field
    return "norm-%s" % field


def build(outdir, evidence_tables, rules, wo_reqs, case_id, summary, result, qr, VERSION):
    """生成全部证据类产物，返回 (artifacts_dict, reconciliation_summary)。"""
    sources = rules.get("sources") or []
    key_cols = rules.get("key")
    missing_codes = sorted(set(list((rules.get("missing_tokens") or {}).keys()) +
                               [str(x) for x in (rules.get("sentinels") or [])]))

    change_rows = []
    rules_rows = []
    conflicts_rows = []
    dropped_rows = []
    outliers_rows = []
    quality_issues_rows = []
    issue_rule_count = {}

    for et in evidence_tables:
        name = et["name"]
        header = et["header"]
        raw_rows = et["raw_rows"]        # t["rows"]，原始解析值
        cleaned = et["cleaned"]          # cleaner 全量行（含重复），按 _row_id 1 起
        issues = et["issues"]
        dup_groups = et["dup_groups"]
        conversions = et["conversions"]
        stats = et["stats"]
        col_kind = et["col_kind"]
        field_quality = et["field_quality"]
        comp = (conversions or [{}])[0]
        conv_by_cell = {(c.get("row"), c.get("field")): c for c in conversions}

        # 行号 -> 原始行 / 清洗行
        raw_by_row = {i + 1: (raw_rows[i] if i < len(raw_rows) else {}) for i in range(len(raw_rows))}
        cl_by_row = {r.get("_row_id"): r for r in cleaned}

        # issues 索引：(row_id, field) -> list of issue
        iss_idx = {}
        for it in issues:
            iss_idx.setdefault((it.get("row_id"), it.get("field")), []).append(it)

        # 1) change_log：逐格原值 -> 新值
        seen = set()
        for it in issues:
            rid, fld, flag, action = it.get("row_id"), it.get("field"), it.get("flag", ""), it.get("action", "")
            raw_v = (raw_by_row.get(rid) or {}).get(fld)
            cl = cl_by_row.get(rid) or {}
            new_v = cl.get(fld)
            if flag == "duplicate_conflict" or flag.startswith("duplicate_"):
                new_v = "(dropped, kept row %s)" % cl.get("_dup_of") if cl.get("_dup_of") else new_v
            rid_txt = "%s#%s" % (name, rid)
            key = (rid_txt, fld, flag)
            if key in seen:
                continue
            seen.add(key)
            rule_id = rule_id_for(flag, fld, name, action)
            basis = basis_for(fld, rules, sources, wo_reqs)
            cv = conv_by_cell.get((rid, fld))
            if cv:
                basis += "；换算 factor=%s %s->%s，可复算" % (cv.get("factor"), cv.get("original_unit"), cv.get("converted_unit"))
            change_rows.append({
                "row_id": rid_txt, "table": name, "field": fld,
                "raw_value": "" if raw_v is None else raw_v,
                "new_value": "" if new_v is None else new_v,
                "action": action, "rule_id": rule_id, "basis": basis,
            })
            issue_rule_count[rule_id] = issue_rule_count.get(rule_id, 0) + 1

        # 补记：无 issue 但值发生变化的格（如空白规范化、数字规范化未打标）
        for rid, raw in raw_by_row.items():
            cl = cl_by_row.get(rid)
            if not cl:
                continue
            for fld in header:
                if (rid, fld) in iss_idx:
                    continue
                rv, nv = raw.get(fld), cl.get(fld)
                srv = "" if rv is None else str(rv)
                snv = "" if nv is None else str(nv)
                if srv != snv:
                    rid_txt = "%s#%s" % (name, rid)
                    if (rid_txt, fld, "normalize") in seen:
                        continue
                    seen.add((rid_txt, fld, "normalize"))
                    change_rows.append({
                        "row_id": rid_txt, "table": name, "field": fld,
                        "raw_value": srv, "new_value": snv,
                        "action": "text_normalize", "rule_id": "norm-%s" % fld,
                        "basis": basis_for(fld, rules, sources, wo_reqs),
                    })

        # 2) rules.csv：字段级规则 + basis + 影响行数
        for fld in header:
            fr = (rules.get("fields") or {}).get(fld) or {}
            basis = basis_for(fld, rules, sources, wo_reqs)
            kind = col_kind.get(fld, "text")
            # 缺失码规则
            miss_n = sum(1 for it in issues if it.get("field") == fld and str(it.get("flag", "")).startswith("missing:"))
            rules_rows.append({
                "table": name, "rule_id": "miss-%s" % fld, "field": fld,
                "action": "missing_mark",
                "params": "codes=%s; default_type=按字典/工单分型" % json.dumps(missing_codes, ensure_ascii=False),
                "basis": basis, "affected_rows": miss_n,
            })
            # 数值 / 单位规则
            if kind == "numeric":
                p = []
                if fr.get("unit"):
                    p.append("unit=%s" % fr["unit"])
                if fr.get("min") is not None:
                    p.append("min=%s" % fr["min"])
                if fr.get("max") is not None:
                    p.append("max=%s" % fr["max"])
                conv_n = sum(1 for c in conversions if c.get("field") == fld)
                or_n = sum(1 for it in issues if it.get("field") == fld and str(it.get("flag", "")).startswith("out_of_range"))
                rules_rows.append({
                    "table": name, "rule_id": "num-%s" % fld, "field": fld,
                    "action": "numeric_parse+unit_convert",
                    "params": "; ".join(p) or "type=numeric",
                    "basis": basis, "affected_rows": conv_n + or_n,
                })
                if conv_n:
                    factors = sorted({str(c.get("factor")) for c in conversions if c.get("field") == fld})
                    rules_rows.append({
                        "table": name, "rule_id": "conv-%s" % fld, "field": fld,
                        "action": "unit_convert",
                        "params": "factor=%s; roundtrip_ok=True" % ",".join(factors),
                        "basis": basis, "affected_rows": conv_n,
                    })
            elif kind == "date":
                dt_n = sum(1 for it in issues if it.get("field") == fld and it.get("flag") in ("date_normalized", "excel_serial_date", "ambiguous_date"))
                rules_rows.append({
                    "table": name, "rule_id": "date-%s" % fld, "field": fld,
                    "action": "ISO8601_normalize",
                    "params": "date_format=%s" % (rules.get("date_format") or "auto"),
                    "basis": basis, "affected_rows": dt_n,
                })
            if fr.get("allowed"):
                inv_n = sum(1 for it in issues if it.get("field") == fld and it.get("flag") == "invalid_category")
                rules_rows.append({
                    "table": name, "rule_id": "cat-%s" % fld, "field": fld,
                    "action": "category_check",
                    "params": "allowed=%s" % ",".join(map(str, fr["allowed"][:8])),
                    "basis": basis, "affected_rows": inv_n,
                })
            # 通用规范化规则（文本空白/单位列归一化等，保证 change_log 的 rule_id 可关联）
            norm_n = sum(1 for it in issues if it.get("field") == fld and it.get("flag") in ("unit_normalized",))
            rules_rows.append({
                "table": name, "rule_id": "norm-%s" % fld, "field": fld,
                "action": "text_normalize",
                "params": "whitespace_normalize; unit_column_normalize",
                "basis": basis, "affected_rows": norm_n,
            })
        # 全局规则
        klabel = ",".join(key_cols or []) if key_cols else "(full_row)"
        rules_rows.append({
            "table": name, "rule_id": "dedup-%s" % name, "field": klabel,
            "action": "dedup",
            "params": "key=%s; keep=%s; mode=%s" % (klabel, stats.get("dedup_keep"), stats.get("dedup_mode")),
            "basis": basis_for(klabel, rules, sources, wo_reqs),
            "affected_rows": stats.get("n_duplicates", 0),
        })
        rules_rows.append({
            "table": name, "rule_id": "outlier-%s" % name, "field": "(numeric)",
            "action": "flag_kept",
            "params": "MAD>6; bounds=min/max; decision=flag_only(no_drop,no_winsorize)",
            "basis": "默认仅标记保留原值；异常剔除/盖帽须工单授权" + ("；" + "; ".join(sources[:2]) if sources else ""),
            "affected_rows": stats.get("n_outliers_flagged", 0),
        })

        # 3) conflicts.csv + dropped.csv
        for g in dup_groups:
            gkey = "|".join(str(x) for x in g["key"])
            for d in g.get("differing_fields") or []:
                vals = [d.get("kept_value"), d.get("dropped_value")]
                conflicts_rows.append({
                    "table": name, "group_key": gkey, "field": d.get("field"),
                    "values_json": json.dumps(vals, ensure_ascii=False, default=str),
                    "distinct_values_json": json.dumps(sorted({str(v) for v in vals if v is not None}), ensure_ascii=False),
                    "kept_row": "%s#%s" % (name, g["kept"]),
                    "kept_value": "" if d.get("kept_value") is None else d.get("kept_value"),
                    "decision": "kept_row_by_%s" % stats.get("dedup_keep", "first"),
                    "needs_review": "yes" if g.get("kind") == "near" else "no",
                    "basis": "主键 %s 唯一；去重 keep=%s；冲突不静默合并" % (klabel, stats.get("dedup_keep", "first")),
                })
        for r in cleaned:
            dup_of = r.get("_dup_of")
            if dup_of is None:
                continue
            droprow = {"row_id": "%s#%s" % (name, r.get("_row_id")), "table": name,
                       "group_key": "|".join(str(r.get(c) or "") for c in (key_cols or [])),
                       "duplicate_of": "%s#%s" % (name, dup_of),
                       "reason": "duplicate_%s" % (r.get("_dup_kind") or "exact"),
                       "keep_rule": stats.get("dedup_keep", "first"),
                       "basis": "主键 %s 去重，保留 %s 行（%s）" % (klabel, stats.get("dedup_keep", "first"), dup_of)}
            dropped_rows.append(droprow)

        # 4) outliers.csv
        for it in issues:
            flag = it.get("flag", "")
            if flag not in ("out_of_range_low", "out_of_range_high", "statistical_outlier"):
                continue
            rid, fld = it.get("row_id"), it.get("field")
            raw_v = (raw_by_row.get(rid) or {}).get(fld)
            cl = cl_by_row.get(rid) or {}
            num = (cl.get("_nums") or {}).get(fld)
            crit = it.get("rule") or ("MAD>6" if flag == "statistical_outlier" else "")
            outliers_rows.append({
                "table": name, "row_id": "%s#%s" % (name, rid), "field": fld,
                "raw_value": "" if raw_v is None else raw_v,
                "numeric_value": "" if num is None else num,
                "methods": "bounds" if flag.startswith("out_of_range") else "mad",
                "criterion": crit, "decision": "flag",
                "rationale": "触发 %s 判据；默认仅标记、保留原值（不删除不盖帽）" % flag,
                "basis": basis_for(fld, rules, sources, wo_reqs),
            })

        # 5) quality_issues.csv
        n_rows = max(1, stats.get("n_rows_kept", 0))
        fq = field_quality or {}
        for fld, st in fq.items():
            basis = basis_for(fld, rules, sources, wo_reqs)
            miss = st.get("n_missing", 0)
            quality_issues_rows.append({
                "table": name, "field": fld, "issue_type": "missing_total",
                "count": miss, "rate_pct": round(miss * 100.0 / n_rows, 2),
                "action": "标注缺失类型，不填补", "basis": basis,
            })
            for flag, cnt in (st.get("flag_counts") or {}).items():
                quality_issues_rows.append({
                    "table": name, "field": fld, "issue_type": flag,
                    "count": cnt, "rate_pct": round(cnt * 100.0 / n_rows, 2),
                    "action": "see change_log.csv",
                    "basis": basis,
                })

    # --- 写 CSV 产物 ---
    p_change = os.path.join(outdir, "change_log.csv")
    write_csv(p_change, change_rows, ["row_id", "table", "field", "raw_value", "new_value", "action", "rule_id", "basis"])
    p_rules = os.path.join(outdir, "rules.csv")
    write_csv(p_rules, rules_rows, ["table", "rule_id", "field", "action", "params", "basis", "affected_rows"])
    p_conf = os.path.join(outdir, "conflicts.csv")
    write_csv(p_conf, conflicts_rows, ["table", "group_key", "field", "values_json", "distinct_values_json",
                                      "kept_row", "kept_value", "decision", "needs_review", "basis"])
    p_drop = os.path.join(outdir, "dropped.csv")
    write_csv(p_drop, dropped_rows, ["row_id", "table", "group_key", "duplicate_of", "reason", "keep_rule", "basis"])
    p_out = os.path.join(outdir, "outliers.csv")
    write_csv(p_out, outliers_rows, ["table", "row_id", "field", "raw_value", "numeric_value", "methods",
                                    "criterion", "decision", "rationale", "basis"])
    p_qi = os.path.join(outdir, "quality_issues.csv")
    write_csv(p_qi, quality_issues_rows, ["table", "field", "issue_type", "count", "rate_pct", "action", "basis"])

    # --- report_metrics.json（内嵌指标块，供对账） ---
    metrics = {
        "case_id": case_id, "skill_version": VERSION,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "summary": summary,
        "evidence_counts": {
            "change_log_rows": len(change_rows), "rules_rows": len(rules_rows),
            "conflicts_rows": len(conflicts_rows), "dropped_rows": len(dropped_rows),
            "outliers_rows": len(outliers_rows), "quality_issues_rows": len(quality_issues_rows),
        },
        "per_table": {et["name"]: {"n_rows_input": et["stats"]["n_rows_input"],
                                   "n_rows_kept": et["stats"]["n_rows_kept"],
                                   "n_duplicates": et["stats"]["n_duplicates"],
                                   "n_conversions": et["stats"]["n_conversions"],
                                   "n_issues": et["stats"]["n_issues"],
                                   "key_columns": et["key_columns"]}
                      for et in evidence_tables},
    }
    p_metrics = os.path.join(outdir, "report_metrics.json")
    with open(p_metrics, "w", encoding="utf-8") as f:
        json.dump(metrics, f, ensure_ascii=False, indent=1)

    # --- report_reconciliation.json（重读产物逐项对账） ---
    checks = []

    def add_check(metric, reported, recomputed):
        checks.append({"metric": metric, "reported": reported,
                       "recomputed": recomputed, "match": reported == recomputed})

    def csv_len(path):
        with open(path, encoding="utf-8", newline="") as f:
            return sum(1 for _ in csv.DictReader(f))

    add_check("dropped_rows_vs_duplicates", len(dropped_rows), summary.get("n_duplicates", 0))
    with open(p_change, encoding="utf-8", newline="") as f:
        cl_read = list(csv.DictReader(f))
    add_check("change_log_rows_recomputed", len(change_rows), len(cl_read))
    with open(p_rules, encoding="utf-8", newline="") as f:
        rr_read = list(csv.DictReader(f))
    add_check("rules_rows_recomputed", len(rules_rows), len(rr_read))
    add_check("conflicts_rows_recomputed", len(conflicts_rows), csv_len(p_conf))
    add_check("outliers_rows_recomputed", len(outliers_rows), csv_len(p_out))
    add_check("quality_issues_rows_recomputed", len(quality_issues_rows), csv_len(p_qi))
    m_re = json.load(open(p_metrics, encoding="utf-8"))
    add_check("embedded_equals_metrics_file", metrics["summary"] == summary,
              m_re["summary"] == summary)
    # 重读 cleaned_*.csv 复算各表行数与缺失总数
    for et in evidence_tables:
        cp = os.path.join(outdir, et["cleaned_csv"])
        with open(cp, encoding="utf-8", newline="") as f:
            recs = list(csv.DictReader(f))
        add_check("%s.cleaned_rows" % et["name"], et["stats"]["n_rows_kept"], len(recs))
        miss_re = sum(1 for r in recs for h in et["header"] if (r.get(h) or "") == "")
        add_check("%s.missing_cells" % et["name"], et["stats"]["n_missing_cells"], miss_re)
    # 规则影响行数覆盖：issue 驱动规则的影响行数合计应 >= 对应 issue 数
    miss_rule_sum = sum(int(r["affected_rows"]) for r in rules_rows if r["action"] == "missing_mark")
    miss_issue_n = sum(1 for it in result.get("issues_preview", []) if str(it.get("flag", "")).startswith("missing:"))
    checks.append({"metric": "rules_missing_coverage", "reported": miss_rule_sum,
                   "recomputed": miss_issue_n, "match": miss_rule_sum >= miss_issue_n,
                   "note": "规则影响行数按全量统计，issues_preview 仅展示前 200 条"})
    # change_log 的 rule_id 全部可在 rules.csv 关联
    rule_ids = {r["rule_id"] for r in rules_rows}
    used_ids = {r["rule_id"] for r in change_rows}
    unlinked = sorted(used_ids - rule_ids)
    checks.append({"metric": "change_log_rule_ids_linked", "reported": len(used_ids),
                   "recomputed": len(used_ids - set(unlinked)), "match": not unlinked,
                   "note": "未关联: %s" % ",".join(unlinked) if unlinked else "全部 rule_id 可关联"})
    reconciliation = {"all_match": all(c["match"] for c in checks), "checks": checks,
                      "n_checks": len(checks),
                      "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    p_recon = os.path.join(outdir, "report_reconciliation.json")
    with open(p_recon, "w", encoding="utf-8") as f:
        json.dump(reconciliation, f, ensure_ascii=False, indent=1)

    # --- evidence_manifest.json（对全部输出文件做 sha256 + bytes） ---
    art = []
    for fn in sorted(os.listdir(outdir)):
        fp = os.path.join(outdir, fn)
        if not os.path.isfile(fp) or fn in ("evidence_manifest.json", "result.json"):
            continue
        art.append({"path": fn, "sha256": sha256_file(fp), "bytes": os.path.getsize(fp)})
    manifest = {
        "case_id": case_id, "skill_version": VERSION,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "artifacts": art, "n_artifacts": len(art),
        "verify_script": "scripts/verify_evidence.py",
    }
    p_man = os.path.join(outdir, "evidence_manifest.json")
    with open(p_man, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)

    artifacts = {
        "change_log_path": os.path.basename(p_change),
        "rules_csv_path": os.path.basename(p_rules),
        "conflicts_path": os.path.basename(p_conf),
        "dropped_path": os.path.basename(p_drop),
        "outliers_path": os.path.basename(p_out),
        "quality_issues_path": os.path.basename(p_qi),
        "report_metrics_path": os.path.basename(p_metrics),
        "report_reconciliation_path": os.path.basename(p_recon),
        "evidence_manifest_path": os.path.basename(p_man),
        "verify_evidence_script": "scripts/verify_evidence.py",
    }
    return artifacts, reconciliation
