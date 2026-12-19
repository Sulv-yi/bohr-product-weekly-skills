#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Task-coverage driver: one figure per requested variable or one full matrix.

The original visualize.py remains the single-figure engine.  This driver only
adds task-shaped orchestration and a result-level contract bundle; it does not
contain dataset-specific answers.  Official task text and dictionaries decide
which numeric fields, grouping column and chart family are used.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import cleaning  # noqa: E402
import chooser  # noqa: E402
import loader  # noqa: E402
import visualize  # noqa: E402

VERSION = "visualize-multifigure/1.0"
MODULES = ["run_case.py", "visualize.py", "heatmap.py", "sql_query.py", "charts.py", "chooser.py",
           "annotate.py", "audit.py", "cleaning.py", "loader.py", "stats_core.py",
           "palette.py", "preview.py"]


def dump(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=1, default=str) + "\n",
                    encoding="utf-8")


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def discover_context(input_dir: Path):
    disc = loader.discover(str(input_dir))
    case = disc.get("case") or {}
    task_text = ""
    if disc.get("task_md"):
        task_text = loader.read_text_bytes(disc["task_md"])[0]
    task_text = task_text + " " + str(case.get("task") or "")
    hints = loader.gather_hints(case, disc.get("meta_docs") or {})
    tables = disc.get("tables") or []
    if not tables:
        raise ValueError("输入目录里没有可解析的表格")
    best, best_score = tables[0], -1
    sqlite_requested = any(w in task_text.lower() for w in ("sqlite", "database", "数据库", "sql "))
    for table in tables:
        score = 0
        names = " ".join(table.get("header") or [])
        for word in visualize.re_words(task_text):
            if word and word in names:
                score += 1
        if table.get("kind") == "csv" and not sqlite_requested:
            score += 1
        if table.get("kind") == "sqlite" and sqlite_requested:
            score += 5
        if score > best_score:
            best, best_score = table, score
    clean = cleaning.clean_table(best, hints, dedup=False)
    if clean.get("invalid") or not clean.get("clean_n"):
        raise ValueError("主表无法解析出有效行")
    prof = visualize.profile(clean, case, task_text, hints)
    if not prof.get("group_col"):
        # A phrase such as “按 class 分组比较各成分” must not turn class into
        # the outcome merely because it is the only explicitly named column.
        candidates = []
        for col in clean["columns"]:
            name = col["name"]
            if not any(h in name.lower() for h in visualize.GROUP_HINTS):
                continue
            if not exact_mention(name, task_text):
                continue
            values = {str(int(v)) if isinstance(v, float) and v.is_integer() else str(v)
                      for v in (r.get(name) for r in clean["records"]) if v is not None}
            integer_numeric = (col["type"] != "numeric" or
                               all(float(v).is_integer() for v in values))
            if 2 <= len(values) <= 30 and integer_numeric:
                candidates.append(col)
        if candidates:
            group = candidates[0]["name"]
            if prof.get("y_name") == group:
                replacement = next((c["name"] for c in visualize._num_cols(clean)
                                    if c["name"] != group), None)
                prof["y_name"] = replacement
                col = next((c for c in clean["columns"] if c["name"] == replacement), {})
                prof["y_unit"] = col.get("unit") or ""
            if prof.get("y_name"):
                pairs = visualize._groups(clean, group, prof["y_name"])
                prof["groups"] = [g for g, _ in pairs]
                prof["n_per_group"] = {g: len(v) for g, v in pairs}
                prof["group_col"] = group
                prof["x_name"] = group
                prof["x_kind"] = "category"
                prof["n_categories"] = len(pairs)
                prof["n_series"] = max(1, len(pairs))
                prof["purpose"] = chooser._purpose_from_text(
                    task_text, prof["y_name"], group, len(pairs))
                prof["evidence"].append("分组列 %s：任务中的分组语义优先于目标列兜底" % group)
    return disc, case, task_text, hints, best, clean, prof


def numeric_fields(clean, prof, hints):
    group = prof.get("group_col")
    keys = {str(x).lower() for x in (hints.get("key") or [])}
    fields = []
    for col in visualize._num_cols(clean):
        name = col["name"]
        low = name.lower()
        if name == group or low in keys:
            continue
        if low in ("id", "row", "index") or low.endswith(("_id", " id")):
            continue
        fields.append(name)
    return fields


def exact_mention(name, task_text):
    """Match a full field name, not shared tokens such as petal/length."""
    def norm(value):
        value = str(value or "").lower()
        value = re.sub(r"\([^)]*\)", " ", value)
        value = re.sub(r"[_\-\s]+", " ", value)
        value = re.sub(r"[^0-9a-z\u4e00-\u9fff ]+", " ", value)
        return re.sub(r"\s+", " ", value).strip()
    text = norm(task_text)
    candidate = norm(name)
    if candidate and candidate in text:
        return True
    # Cleaning leaves suffixes such as _cm in some public snapshots.  Remove
    # only recognized unit words; never reduce to a generic token like length.
    unit_words = {"cm", "mm", "mpa", "kg", "g", "mg", "l", "ml", "day", "days"}
    words = candidate.split()
    while words and words[-1] in unit_words:
        words.pop()
    stem = " ".join(words)
    return bool(stem and stem != candidate and stem in text)


def plan_task(clean, prof, task_text, hints, args):
    """Return ('single', request) or ('heatmap', request)."""
    text = (task_text or "").lower()
    all_fields = numeric_fields(clean, prof, hints)
    mentioned = [name for name in all_fields if exact_mention(name, text)]
    explicit_target = hints.get("target")
    explicit_fields = [explicit_target] if explicit_target in all_fields else []
    matrix_words = ("correlation matrix", "correlation heatmap", "heatmap", "相关矩阵",
                    "相关热图", "两两相关", "多变量相关", "各变量间", "所有变量")
    matrix_requested = any(w in text for w in matrix_words)
    multi_words = ("各变量", "各指标", "各化学成分", "所有变量", "全部变量", "多个变量",
                   "四个", "4个", "四种", "each variable", "all variables", "every variable",
                   "multiple variables", "all chemical", "each chemical", "all traits",
                   "four traits", "four morphological")

    if prof.get("purpose") == "correlation":
        fields = explicit_fields or mentioned
        if matrix_requested and len(fields) < 3:
            fields = all_fields
        if (matrix_requested or len(fields) >= 3) and len(fields) >= 3:
            method = "spearman" if any(w in text for w in ("spearman", "秩相关")) else args.method
            return "heatmap", {"fields": fields, "method": method}
        # A two-variable relationship stays on the well-tested scatter path.
        target = explicit_target or prof.get("y_name")
        return "single", {"targets": [target] if target else [],
                          "x": prof.get("x_name"), "group": None,
                          "purpose": prof.get("purpose")}

    if explicit_fields:
        targets = explicit_fields
    elif mentioned:
        targets = mentioned
    elif any(w in text for w in multi_words):
        targets = all_fields
    else:
        targets = [prof.get("y_name")] if prof.get("y_name") else []
    request = {"targets": targets, "x": prof.get("x_name"),
               "group": prof.get("group_col"), "purpose": prof.get("purpose")}
    if prof.get("purpose") == "comparison":
        if any(w in text for w in ("grouped bar", "bar chart", "柱状图", "条形图",
                                   "均值", "平均值", "mean", "误差线", "error bar",
                                   "置信区间", "confidence interval", "ci95")):
            request["chart"] = "bar"
        if any(w in text for w in ("置信区间", "confidence interval", "ci95", "95% ci")):
            request["error"] = "ci95"
        elif any(w in text for w in ("标准误", "standard error", "sem")):
            request["error"] = "sem"
        elif request.get("chart") == "bar":
            request["error"] = "sd"
    return "single", request


def command_for_figure(args, request, target, run_dir: Path):
    cmd = [sys.executable, str(HERE / "visualize.py"), "--input", str(args.input),
           "--work", str(run_dir / "work"), "--output", str(run_dir / "output"),
           "--width-mm", str(args.width_mm), "--height-mm", str(args.height_mm),
           "--target-width-mm", str(args.target_width_mm), "--target", target]
    if request.get("group"):
        cmd += ["--group", request["group"]]
    # For grouped comparisons/distributions the engine derives the category x
    # from --group.  Only pass a numeric x for an ungrouped two-variable task.
    elif request.get("purpose") == "correlation" and request.get("x") and request["x"] != target:
        cmd += ["--x", request["x"]]
    chart = args.chart if args.chart != "auto" else request.get("chart", "auto")
    error = args.error if args.error != "auto" else request.get("error", "auto")
    if chart != "auto":
        cmd += ["--chart", chart]
    if error != "auto":
        cmd += ["--error", error]
    return cmd


def copy_artifacts(run_output: Path, output: Path, index: int, prefix: str):
    files = []
    mapping = {
        "figure_1.svg": f"figure_{index}.svg",
        "figure_1.pdf": f"figure_{index}.pdf",
        "figure_1.png": f"figure_{index}.png",
        "figure_caption.md": f"figure_caption_{index}.md",
        "cleaned_table.csv": f"cleaned_table_{index}.csv",
        "audit.json": f"audit_{index}.json",
        "chart_plan.json": f"chart_plan_{index}.json",
        "figure_map.json": f"figure_map_{index}.json",
    }
    for src_name, dst_name in mapping.items():
        src = run_output / src_name
        if src.is_file() and src.stat().st_size > 0:
            dst = output / dst_name
            shutil.copyfile(src, dst)
            files.append({"path": dst_name, "bytes": dst.stat().st_size,
                          "sha256": sha256(dst)})
    result = load(run_output / "result.json")
    caption = result.get("caption") or ""
    if not caption and (run_output / "figure_caption.md").is_file():
        caption = (run_output / "figure_caption.md").read_text(encoding="utf-8")
    return files, result, caption


def write_source_table(path: Path, clean):
    cols = [c["name"] for c in clean["columns"]]
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(cols + ["_row", "_missing", "_flags"])
        for rec in clean["records"]:
            writer.writerow([rec.get(c, "") for c in cols] + [
                rec.get("_row", ""),
                json.dumps(rec.get("_missing") or {}, ensure_ascii=False),
                json.dumps(rec.get("_flags") or {}, ensure_ascii=False)[:300]])


def aggregate(args, context, plan_kind, request, runs, output: Path, started: float,
              truncated=False):
    disc, case, task_text, hints, best, clean, prof = context
    entries, all_files, captions = [], [], []
    for index, run in enumerate(runs, 1):
        files, result, caption = copy_artifacts(run["output"], output, index, run["id"])
        all_files.extend(files)
        if caption:
            captions.append(str(caption))
        entries.append({
            "id": run["id"], "variable": run.get("variable"), "fields": run.get("fields"),
            "status": result.get("status"), "chart": (result.get("chart_choice") or {}).get("chosen")
                                                      or (result.get("figure") or {}).get("chart"),
            "files": files, "caption": caption,
            "statistics": result.get("statistics"),
            "quality_check": result.get("quality_checks") or result.get("quality_check"),
            "cleaned_data": result.get("cleaned_data"),
            "preview": (result.get("figure") or {}).get("preview"),
        })
    success = bool(entries) and all(e["status"] == "success" for e in entries) and not truncated
    caption_text = "\n\n---\n\n".join(captions)
    (output / "figure_caption.md").write_text(caption_text + "\n", encoding="utf-8")
    write_source_table(output / "cleaned_table.csv", clean)
    figure_block = {"files": all_files, "count": len(entries), "figures": entries,
                    "chart": "correlation_heatmap" if plan_kind == "heatmap" else "multi_figure",
                    "preview": {"ok": all((e["preview"] or {}).get("ok") for e in entries),
                                "figures": [{"id": e["id"], "preview": e["preview"]} for e in entries]}}
    stats = {"figures": [{"id": e["id"], "variable": e["variable"],
                          "fields": e["fields"], "statistics": e["statistics"]} for e in entries]}
    quality = {"ok": success, "figures": [{"id": e["id"], "status": e["status"],
                                           "checks": e["quality_check"]} for e in entries]}
    quality["readability"] = {"ok": all((e["quality_check"] or {}).get("readability", {}).get("ok", True)
                                        for e in entries)}
    quality["caption_missing"] = [item for e in entries
                                  for item in ((e["quality_check"] or {}).get("caption_missing") or [])]
    if truncated:
        quality["truncated"] = True
    chart_choice = {"chosen": figure_block["chart"], "purpose": prof.get("purpose"),
                    "figures": [{"id": e["id"], "variable": e["variable"],
                                 "fields": e["fields"], "chart": e["chart"]} for e in entries],
                    "requested_fields": request.get("fields") or request.get("targets"),
                    "evidence": prof.get("evidence")}
    cleaned_block = {"rows": clean["clean_n"], "raw_rows": clean["raw_n"],
                     "columns": prof["columns"], "csv": "cleaned_table.csv",
                     "per_figure_csv": [f"cleaned_table_{i}.csv" for i in range(1, len(entries) + 1)]}
    anomaly_block = {
        "missing_cells": sum((c.get("n_missing") or 0) for c in prof["columns"]),
        "missing_by_column": {c["name"]: c["n_missing"] for c in prof["columns"] if c.get("n_missing")},
        "duplicates_detected": (clean.get("duplicates", {}).get("exact", 0)
                                + clean.get("duplicates", {}).get("near", 0)),
        "duplicates_dropped": clean.get("duplicates", {}).get("total_dropped", 0),
        "duplicates_policy": clean.get("duplicates", {}).get("policy"),
        "unit_conversions": len(clean.get("unit_conversions") or []),
        "unexplained": [],
    }
    limits = ["每图只呈现当前任务字段可支持的关系，不作因果推断"]
    if truncated:
        limits.append("请求字段超过 --max-figures；本结果为 partial，未声称完整覆盖")
    limits.extend("图 %s 状态为 %s" % (e["id"], e["status"]) for e in entries if e["status"] != "success")
    run_log = {"skill": VERSION, "elapsed_s": round(time.monotonic() - started, 3),
               "input_dir": str(args.input), "case_id": case.get("case_id"),
               "table_used": {"name": best.get("name"), "kind": best.get("kind"),
                              "path": best.get("path")},
               "figure_count": len(entries), "preview": [e["preview"] for e in entries],
               "deterministic_core": True}
    dump(output / "run_log.json", run_log)
    dump(output / "chart_plan.json", chart_choice)
    dump(output / "audit.json", quality)

    shutil.copyfile(Path(__file__).resolve(), output / "reproduce.py")
    for module in MODULES:
        src = HERE / module
        if src.is_file() and module != "run_case.py":
            shutil.copyfile(src, output / module)
    reproducibility = {"run_log": run_log, "entry": "python3 reproduce.py --input /input --work /app/work --output /app/output",
                       "modules": MODULES, "reproduce_sha256": sha256(output / "reproduce.py")}
    blocks = {"figure": figure_block, "caption": caption_text, "chart_choice": chart_choice,
              "statistics": stats, "cleaned_data": cleaned_block, "quality_check": quality,
              "anomalies": anomaly_block, "uncertainty": {"n": clean["clean_n"], "limitations": limits},
              "reproducibility": reproducibility,
              "summary": {"figure_count": len(entries), "variables": request.get("targets") or request.get("fields"),
                          "n": clean["clean_n"], "status": "success" if success else "partial"}}
    combined_stats = {"tests": [], "descriptive": [], "notes": []}
    for entry in entries:
        variable = entry.get("variable")
        sub = entry.get("statistics") or {}
        for test in sub.get("tests") or []:
            combined_stats["tests"].append(dict(test, figure=entry["id"], variable=variable))
        for desc in sub.get("descriptive") or []:
            # A single-figure run may contain whole-table descriptive statistics;
            # retain only the outcome for this figure in the combined contract.
            if variable is None or desc.get("column") == variable:
                combined_stats["descriptive"].append(dict(desc, figure=entry["id"]))
        combined_stats["notes"].extend(sub.get("notes") or [])
    blocks.update(visualize.statistical_subblocks(combined_stats, caption_text))
    contract = case.get("output_contract") or {}
    mapped, unmapped = visualize.map_contract(contract, blocks)
    result = {
        "case_id": case.get("case_id") or "unknown",
        "status": "success" if success else "partial",
        "task": case.get("task") or task_text[:400],
        "output_contract": contract,
        "output_contract_fields": {k: v["mapped_from"] for k, v in mapped.items()},
        "unmapped_contract_keys": unmapped,
        "contract_complete": success and all(k in mapped for k in contract),
        "unresolved_contract_fields": [] if success else ["一个或多个图件未成功或字段被截断"],
        "figure": figure_block, "figures": entries, "caption": caption_text,
        "chart_choice": chart_choice, "statistics": stats, "cleaned_data": cleaned_block,
        "quality_check": quality, "quality_checks": quality, "anomalies": anomaly_block,
        "uncertainty": blocks["uncertainty"], "reproducibility": reproducibility,
        "provenance": {"table": best.get("name"), "kind": best.get("kind"),
                       "source_files": [os.path.basename(p) for p in (disc.get("files") or [])][:30],
                       "source_query": case.get("source_query"), "skill_version": VERSION},
        "sources": ([dict(case["source_query"], kind="sqlite_query")] if case.get("source_query") else [])
                   + [{"path": best.get("path"), "name": best.get("name"),
                       "kind": best.get("kind"), "access": "read-only"}],
        "changes": [{"stage": "orchestration", "figure_count": len(entries),
                     "requested_fields": request.get("targets") or request.get("fields"),
                     "duplicates_policy": clean.get("duplicates", {}).get("policy")}],
        "group_differences": blocks["group_differences"],
        "effect_sizes": blocks["effect_sizes"],
        "confidence_intervals": blocks["confidence_intervals"],
        "interpretation": blocks["interpretation"],
        "summary": blocks["summary"],
    }
    for key, value in mapped.items():
        if key not in result:
            result[key] = value["value"]
    dump(output / "result.json", result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", default="/input")
    parser.add_argument("--work", default="/app/work")
    parser.add_argument("--output", default="/app/output")
    parser.add_argument("--width-mm", type=float, default=88.0)
    parser.add_argument("--height-mm", type=float, default=66.0)
    parser.add_argument("--target-width-mm", type=float, default=88.0)
    parser.add_argument("--chart", default="auto",
                        choices=["auto", "box_jitter", "strip_jitter", "hist", "bar", "scatter_fit"])
    parser.add_argument("--error", default="auto", choices=["auto", "sd", "sem", "ci95"])
    parser.add_argument("--method", default="pearson", choices=["pearson", "spearman"])
    parser.add_argument("--max-figures", type=int, default=16)
    args = parser.parse_args(argv)
    args.input = str(Path(args.input).resolve())
    args.work = str(Path(args.work).resolve())
    args.output = str(Path(args.output).resolve())
    work, output = Path(args.work), Path(args.output)
    work.mkdir(parents=True, exist_ok=True)
    output.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    try:
        context = discover_context(Path(args.input))
        case = context[1]
        prof = context[-1]
        plan_kind, request = plan_task(context[-2], prof, context[2], context[3], args)
        # Preserve the exact, regression-tested single-variable path.
        if plan_kind == "single" and len(request.get("targets") or []) <= 1:
            target = (request.get("targets") or [prof.get("y_name")])[0]
            if not target:
                raise ValueError("没有可用的数值结局列")
            cmd = command_for_figure(args, request, target, work / "single")
            cmd[cmd.index("--output") + 1] = args.output
            proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, timeout=240, check=False)
            sys.stdout.write(proc.stdout)
            if proc.stderr:
                sys.stderr.write(proc.stderr)
            return proc.returncode

        runs = []
        if plan_kind == "heatmap":
            fields = request["fields"]
            if len(fields) > args.max_figures:
                fields = fields[:args.max_figures]
                truncated = True
            else:
                truncated = False
            run_output = work / "heatmap" / "output"
            cmd = [sys.executable, str(HERE / "heatmap.py"), "--input", args.input,
                   "--work", str(work / "heatmap" / "work"), "--output", str(run_output),
                   "--fields", ",".join(fields), "--method", request["method"],
                   "--source", str(context[4].get("path"))]
            proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, timeout=240, check=False)
            sys.stdout.write(proc.stdout)
            if proc.stderr:
                sys.stderr.write(proc.stderr)
            if not (run_output / "result.json").is_file():
                raise RuntimeError("相关热图未生成 result.json")
            runs.append({"id": "correlation_heatmap", "fields": fields,
                         "variable": None, "output": run_output})
        else:
            targets = request.get("targets") or []
            truncated = len(targets) > args.max_figures
            targets = targets[:args.max_figures]
            if not targets:
                raise ValueError("任务没有可调用的数值字段")
            for index, target in enumerate(targets, 1):
                run_dir = work / ("figure_%03d" % index)
                cmd = command_for_figure(args, request, target, run_dir)
                proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      text=True, timeout=240, check=False)
                sys.stdout.write(proc.stdout)
                if proc.stderr:
                    sys.stderr.write(proc.stderr)
                run_output = run_dir / "output"
                if not (run_output / "result.json").is_file():
                    raise RuntimeError("图 %s 未生成 result.json" % target)
                runs.append({"id": "figure_%d" % index, "variable": target,
                             "fields": None, "output": run_output})
        result = aggregate(args, context, plan_kind, request, runs, output, started, truncated)
        print("figures=%d status=%s output=%s" % (len(runs), result["status"], args.output))
        return 0 if result["status"] == "success" else 2
    except Exception as exc:
        import traceback
        case = {}
        try:
            case = json.loads((Path(args.input) / "case.json").read_text(encoding="utf-8"))
        except Exception:
            pass
        reason = "多图任务运行失败：%s: %s" % (type(exc).__name__, str(exc))
        result = visualize.failure_result(case, reason, status="partial")
        result["status"] = "partial"
        result["sources"] = []
        result["changes"] = [{"stage": "orchestration", "error": reason}]
        dump(output / "result.json", result)
        dump(work / "run_error.json", {"error": reason, "traceback": traceback.format_exc(),
                                       "skill": VERSION})
        print("PARTIAL:", reason)
        return 1


if __name__ == "__main__":
    sys.exit(main())
