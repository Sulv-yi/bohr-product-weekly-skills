#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""finalize_result.py -- assemble /app/output/result.json from analysis artifacts.

Standalone CLI (also imported and called by analyze_case.py):

    python3 scripts/finalize_result.py \
        --case case.json \
        --results analysis_results.json \
        --quality quality_checks.json \
        --manifest artifact_manifest.json \
        --output-dir output

Exit codes
----------
0  status "success"  (quality_checks.json has literal bool all_pass == true AND
                      every core artifact exists on disk AND no recorded step errors)
1  status "partial" or "failed" (any core file missing, quality check failed,
                      analysis step error recorded, or results unreadable)
2  case.json unreadable / invalid / missing case_id (a minimal failed result.json
   is still written when --output-dir is writable)

Behaviour
---------
* case_id and the *entire* original output_contract are copied verbatim into
  result.json ("output_contract").
* Every contract key is *promoted* to the top level of result.json with a value
  that is an actual relative path (or list of relative paths) that exists in
  --output-dir, chosen by semantic category:

      quality / checks / audit      -> quality_checks.json
      figures / charts / images     -> list of existing figures/<id>.svg|.png
      cleaned data / table          -> cleaned_data.csv (and cleaned_<id>.csv)
      cleaning / dedup / missing    -> cleaning_log.json (+ evidence CSVs)
      provenance / sources / input  -> input_inventory.json, case_snapshot.json
      code / scripts                -> code/analyze_case.py, code/finalize_result.py
      logs                          -> run.log
      environment / versions        -> environment.json
      evidence                      -> cleaning_log.json, quality_checks.json, ...
      statistics / results / tests  -> analysis_results.json
      report / interpretation       -> report.md (report.html if requested)
      generic result                -> analysis_results.json (or report.md)

  Semantic keys are NEVER mapped to result.json; a dedicated "deliverables"
  block lists canonical artifacts and "contract_mapping" records every mapping
  with category and promoted flag.
* sources / uncertainty / errors / change_records are copied or synthesised.
"""
from __future__ import annotations

import argparse
import copy
import datetime
import json
import math
import os
import re
import sys

VERSION = "1.0.0"

CORE_FILES = [
    "analysis_results.json",
    "cleaning_log.json",
    "data_profile.json",
    "input_inventory.json",
    "quality_checks.json",
    "artifact_manifest.json",
    "report.md",
    "environment.json",
    "run.log",
]

RESERVED_KEYS = {
    "case_id", "status", "output_contract", "task", "sources", "errors",
    "uncertainty", "change_records", "contract_mapping", "artifacts",
    "quality_summary", "run_provenance", "generated_at",
    "reproduce_command", "case_snapshot", "deliverables", "manifest_verification",
    "finalize_version", "schema_version",
}


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()


def load_json_safe(path):
    """Return (data_or_None, error_string_or_None)."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh), None
    except Exception as exc:  # noqa: BLE001
        return None, "%s: %s" % (type(exc).__name__, exc)


def to_jsonable(obj):
    """Recursively convert numpy objects and non-finite floats to JSON-safe data."""
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [to_jsonable(v) for v in obj]
    if isinstance(obj, bool):
        return obj
    if isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            return None
        return obj
    if isinstance(obj, int):
        return obj
    try:
        import numpy as _np  # type: ignore

        if isinstance(obj, _np.generic):
            v = obj.item()
            if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
                return None
            return v
        if isinstance(obj, _np.ndarray):
            return [to_jsonable(v) for v in obj.tolist()]
    except Exception:  # noqa: BLE001
        pass
    if isinstance(obj, (str, type(None))):
        return obj
    return str(obj)


def write_json_atomic(path, data):
    """Write pretty JSON with allow_nan=False; NaN/Inf are converted to None first."""
    clean = to_jsonable(data)
    text = json.dumps(clean, ensure_ascii=False, indent=1, allow_nan=False) + "\n"
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


def rel_exists(output_dir, rel):
    if not isinstance(rel, str) or not rel:
        return False
    if os.path.isabs(rel) or rel.startswith(".."):
        return False
    return os.path.isfile(os.path.join(output_dir, rel))


# ---------------------------------------------------------------------------
# contract key classification / mapping
# ---------------------------------------------------------------------------
def _norm_key(key):
    return re.sub(r"[^a-z0-9]+", "_", str(key).lower()).strip("_")


def classify_key(key):
    """Map a contract key name to a semantic category (deterministic rules)."""
    k = _norm_key(key)
    if not k:
        return "generic"

    if any(t in k for t in ("quality", "validation", "self_check", "qc", "audit", "check")):
        return "quality"
    if any(t in k for t in ("figure", "chart", "plot", "image", "graph", "visual")):
        return "figures"

    # cleaned data (checked before generic cleaning rules)
    if "clean" in k and any(t in k for t in ("data", "table", "dataset", "csv", "record")) \
            and "cleaning" not in k and "report" not in k and "log" not in k:
        return "cleaned_data"
    if any(t in k for t in ("cleaning", "preprocess", "dedup", "duplicate", "imput", "outlier", "missing")):
        return "cleaning"
    if any(t in k for t in ("code", "script", "program", "implementation", "pipeline", "reproduc", "reproduce")):
        return "code"
    if any(t in k for t in ("provenance", "lineage", "source", "snapshot", "inventory", "origin", "input_file", "metadata")):
        return "provenance"
    if any(t in k for t in ("log", "trace", "history")):
        return "logs"
    if any(t in k for t in ("environment", "version", "dependency", "software")):
        return "environment"
    if "evidence" in k:
        return "evidence"

    # explicit report keys win over 'statistics' (e.g. statistical_report), but
    # specific categories above (quality/figures/cleaning/code/...) win over report
    if "report" in k:
        return "report"

    stats_kw = ("statistic", "stats", "result", "analysis", "analyses", "test", "regression",
                "correlation", "descriptive", "inference", "effect", "confidence", "group",
                "finding", "metric", "model", "coefficient", "pvalue", "p_value", "sql", "query")
    if any(t in k for t in stats_kw):
        return "statistics"
    if any(t in k for t in ("narrative", "writeup", "discussion", "interpretation", "conclusion",
                            "summary", "explanation", "answer", "insight", "markdown", "html")):
        return "report"
    if any(t in k for t in ("data", "table", "dataset", "record", "cleaned", "clean")):
        return "cleaned_data"
    return "generic"


def collect_context(output_dir, manifest, results):
    """Collect existing relative artifact paths grouped by semantic category."""
    manifest_files = []
    if isinstance(manifest, dict):
        for item in manifest.get("files", []) or []:
            if isinstance(item, dict) and isinstance(item.get("path"), str):
                manifest_files.append(item)

    def man_paths(prefix=None, exts=None):
        out = []
        for item in manifest_files:
            p = item["path"]
            if prefix and not p.startswith(prefix):
                continue
            if exts and not p.lower().endswith(tuple(exts)):
                continue
            if rel_exists(output_dir, p):
                out.append(p)
        return sorted(set(out))

    # figures from manifest, fall back to directory scan
    fig_all = man_paths(prefix="figures/")
    if not fig_all and os.path.isdir(os.path.join(output_dir, "figures")):
        for name in sorted(os.listdir(os.path.join(output_dir, "figures"))):
            rel = "figures/" + name
            if rel_exists(output_dir, rel):
                fig_all.append(rel)
    figs_svg = [p for p in fig_all if p.lower().endswith(".svg")]
    figs_png = [p for p in fig_all if p.lower().endswith(".png")]
    figs_csv = [p for p in fig_all if p.lower().endswith(".csv")]

    cleaned = []
    if isinstance(results, dict):
        for p in results.get("cleaned_data_files", []) or []:
            if isinstance(p, str) and rel_exists(output_dir, p) and p not in cleaned:
                cleaned.append(p)
    for name in sorted(os.listdir(output_dir)) if os.path.isdir(output_dir) else []:
        if name.startswith("cleaned") and name.endswith(".csv") and name not in cleaned:
            cleaned.append(name)
    # primary first
    cleaned.sort(key=lambda p: (0 if p == "cleaned_data.csv" else 1, p))

    evidence = man_paths(prefix="evidence/")
    code = man_paths(prefix="code/", exts=[".py"])
    if not code:
        for cand in ("code/analyze_case.py", "code/finalize_result.py"):
            if rel_exists(output_dir, cand):
                code.append(cand)

    ctx = {
        "output_dir": output_dir,
        "cleaned": cleaned,
        "fig_svg": figs_svg,
        "fig_png": figs_png,
        "fig_csv": figs_csv,
        "evidence": evidence,
        "code": code,
        "has": lambda rel: rel_exists(output_dir, rel),
        "has_any": lambda rels: [r for r in rels if rel_exists(output_dir, r)],
    }
    return ctx


def map_key_value(key, ctx):
    """Return (category, mapped_value) using only paths that exist in output-dir."""
    cat = classify_key(key)
    k = _norm_key(key)

    if cat == "figures":
        if any(t in k for t in ("png", "raster", "bitmap")):
            val = list(ctx["fig_png"]) or list(ctx["fig_svg"])
        elif any(t in k for t in ("svg", "vector")):
            val = list(ctx["fig_svg"]) or list(ctx["fig_png"])
        elif any(t in k for t in ("data", "csv", "source_data", "underlying")):
            val = list(ctx["fig_csv"])
        else:
            val = list(ctx["fig_svg"]) + list(ctx["fig_png"])
            if not val:
                val = list(ctx["fig_csv"])
        return cat, val

    if cat == "cleaned_data":
        val = list(ctx["cleaned"])
        if len(val) == 1:
            return cat, val[0]
        return cat, val

    if cat == "cleaning":
        if "log" in k or "report" in k or "audit" in k or "cleaning" in k:
            return cat, "cleaning_log.json"
        val = ["cleaning_log.json"] + list(ctx["evidence"])
        return cat, val

    if cat == "quality":
        return cat, "quality_checks.json"

    if cat == "provenance":
        val = ctx["has_any"](["input_inventory.json", "case_snapshot.json"])
        if len(val) == 1:
            return cat, val[0]
        return cat, val

    if cat == "code":
        return cat, list(ctx["code"])

    if cat == "logs":
        return cat, "run.log"

    if cat == "environment":
        return cat, "environment.json"

    if cat == "evidence":
        val = ctx["has_any"](["cleaning_log.json", "quality_checks.json", "input_inventory.json"]) + list(ctx["evidence"])
        out = []
        for p in val:
            if p not in out and rel_exists(ctx["output_dir"], p):
                out.append(p)
        return cat, out

    if cat == "statistics":
        return cat, "analysis_results.json"

    if cat == "report":
        if "html" in k and ctx["has"]("report.html"):
            return cat, "report.html"
        return cat, "report.md"

    # generic result
    if ctx["has"]("analysis_results.json"):
        return cat, "analysis_results.json"
    if ctx["has"]("report.md"):
        return cat, "report.md"
    return cat, "cleaning_log.json"


def _flatten_contract_keys(contract):
    """Yield (key, path) for top-level keys and one extra nesting level."""
    out = []
    if not isinstance(contract, dict):
        return out
    for k, v in contract.items():
        out.append((k, str(k)))
        if isinstance(v, dict):
            for k2, v2 in v.items():
                out.append((k2, "%s.%s" % (k, k2)))
                if isinstance(v2, dict):
                    for k3 in v2.keys():
                        out.append((k3, "%s.%s.%s" % (k, k2, k3)))
    return out


def build_result(case, results, quality, manifest, output_dir, extra_errors=None):
    """Assemble the result.json dictionary (pure function)."""
    extra_errors = list(extra_errors or [])
    case_id = case.get("case_id")
    if case_id is None:
        case_id = case.get("id")
    contract = case.get("output_contract", {})
    if contract is None:
        contract = {}
    task = case.get("task", case.get("description", ""))

    results_ok = isinstance(results, dict) and bool(results)
    quality_ok = isinstance(quality, dict) and bool(quality)
    manifest_ok = isinstance(manifest, dict) and bool(manifest)

    ctx = collect_context(output_dir, manifest if manifest_ok else {}, results if results_ok else {})
    ctx["output_dir"] = output_dir

    errors = []
    uncertainty = []
    change_records = []
    warnings = []

    if results_ok:
        errors.extend(results.get("errors", []) or [])
        uncertainty.extend(results.get("uncertainty", []) or [])
        change_records.extend(results.get("change_records", []) or [])
        warnings.extend(results.get("warnings", []) or [])
    else:
        errors.append({
            "step": "load_results",
            "required": "readable analysis_results.json",
            "measured": "missing or unreadable",
            "error": "analysis_results.json could not be loaded",
        })
    errors.extend(extra_errors)

    # core files
    missing_core = [f for f in CORE_FILES if not ctx["has"](f)]
    if not ctx["cleaned"]:
        missing_core.append("cleaned_data.csv")

    quality_all_pass = bool(quality_ok and quality.get("all_pass") is True)
    failed_checks = []
    if quality_ok:
        for c in quality.get("checks", []) or []:
            if isinstance(c, dict) and c.get("passed") is not True:
                failed_checks.append(c.get("id") or c.get("name") or "unnamed_check")
        if quality.get("all_pass") is not True:
            errors.append({
                "step": "quality_checks",
                "required": "all_pass is literal boolean true",
                "measured": "all_pass=%r" % (quality.get("all_pass"),),
                "error": "quality checks did not all pass: %s" % (", ".join(failed_checks) or "unspecified"),
            })
    else:
        errors.append({
            "step": "load_quality",
            "required": "readable quality_checks.json",
            "measured": "missing or unreadable",
            "error": "quality_checks.json could not be loaded",
        })

    if missing_core:
        errors.append({
            "step": "core_artifacts",
            "required": "all core artifacts present: %s" % ", ".join(CORE_FILES + ["cleaned_data.csv"]),
            "measured": "missing: %s" % ", ".join(missing_core),
            "error": "one or more core artifacts are missing",
        })

    results_status = results.get("status") if results_ok else None
    analysis_step_errors = [
        e for e in (results.get("errors", []) if results_ok else [])
        if isinstance(e, dict)
    ]

    if not results_ok:
        status = "failed"
    elif results_status == "failed" and not (results.get("datasets") or []):
        status = "failed"
    elif quality_all_pass and not missing_core and not analysis_step_errors and results_status == "success":
        status = "success"
    else:
        status = "partial"

    # contract promotion
    promoted = {}
    contract_mapping = {}
    for key, path in _flatten_contract_keys(contract):
        cat, val = map_key_value(key, ctx)
        entry = {"category": cat, "value": val, "promoted": False}
        if key in RESERVED_KEYS:
            entry["note"] = "key collides with reserved result field; kept in output_contract verbatim only"
        else:
            promoted[key] = val
            entry["promoted"] = True
        contract_mapping[path] = entry

    deliverables = {
        "cleaned_data": ctx["cleaned"],
        "statistics": "analysis_results.json" if ctx["has"]("analysis_results.json") else None,
        "figures": list(ctx["fig_svg"]) + list(ctx["fig_png"]),
        "figure_data": list(ctx["fig_csv"]),
        "report": "report.md" if ctx["has"]("report.md") else None,
        "report_html": "report.html" if ctx["has"]("report.html") else None,
        "cleaning_log": "cleaning_log.json" if ctx["has"]("cleaning_log.json") else None,
        "evidence": list(ctx["evidence"]),
        "quality_checks": "quality_checks.json" if ctx["has"]("quality_checks.json") else None,
        "input_inventory": "input_inventory.json" if ctx["has"]("input_inventory.json") else None,
        "data_profile": "data_profile.json" if ctx["has"]("data_profile.json") else None,
        "environment": "environment.json" if ctx["has"]("environment.json") else None,
        "logs": "run.log" if ctx["has"]("run.log") else None,
        "code": list(ctx["code"]),
        "manifest": "artifact_manifest.json" if ctx["has"]("artifact_manifest.json") else None,
        "result": "result.json",
    }

    # sources from results / inventory
    sources = []
    if results_ok:
        for ds in results.get("datasets", []) or []:
            if isinstance(ds, dict):
                sources.append({
                    "dataset_id": ds.get("id"),
                    "path": ds.get("path"),
                    "format": ds.get("format"),
                    "table": ds.get("table"),
                    "sha256": ds.get("sha256"),
                    "bytes": ds.get("bytes"),
                    "rows_raw": ds.get("rows_raw"),
                    "rows_cleaned": ds.get("rows_cleaned"),
                    "source": ds.get("source"),
                })
    if isinstance(case.get("sources"), list):
        for s in case["sources"]:
            sources.append({"case_declared_source": s})

    # manifest verification (informational)
    man_ver = {"entries": 0, "missing_on_disk": [], "hash_mismatch": []}
    if manifest_ok:
        import hashlib

        for item in manifest.get("files", []) or []:
            if not isinstance(item, dict):
                continue
            man_ver["entries"] += 1
            p = item.get("path")
            if not rel_exists(output_dir, p):
                man_ver["missing_on_disk"].append(p)
                continue
            expected = item.get("sha256")
            if expected:
                try:
                    h = hashlib.sha256()
                    with open(os.path.join(output_dir, p), "rb") as fh:
                        for chunk in iter(lambda: fh.read(1 << 20), b""):
                            h.update(chunk)
                    if h.hexdigest() != expected:
                        man_ver["hash_mismatch"].append(p)
                except Exception:  # noqa: BLE001
                    man_ver["hash_mismatch"].append(p)

    change_records.append({
        "action": "finalize_result",
        "actor": "scripts/finalize_result.py",
        "version": VERSION,
        "details": {
            "status_decision": status,
            "quality_all_pass": quality_all_pass,
            "missing_core": missing_core,
            "promoted_contract_keys": sorted(promoted.keys()),
            "reserved_contract_keys_not_promoted": sorted(
                k for k, _ in _flatten_contract_keys(contract) if k in RESERVED_KEYS
            ),
        },
    })

    quality_summary = {}
    if quality_ok:
        checks = quality.get("checks", []) or []
        passed = sum(1 for c in checks if isinstance(c, dict) and c.get("passed") is True)
        quality_summary = {
            "all_pass": quality_all_pass,
            "checks_total": len(checks),
            "checks_passed": passed,
            "checks_failed": len(checks) - passed,
            "failed_ids": failed_checks,
        }

    result = {
        "schema_version": "1.0",
        "finalize_version": VERSION,
        "generated_at": utc_now(),
        "case_id": case_id,
        "status": status,
        "task": task,
        "output_contract": copy.deepcopy(contract),
        "quality_summary": quality_summary,
        "deliverables": deliverables,
        "contract_mapping": contract_mapping,
        "sources": sources,
        "uncertainty": uncertainty,
        "errors": errors,
        "change_records": change_records,
        "warnings": warnings,
        "case_snapshot": {
            "case_id": case_id,
            "output_contract": copy.deepcopy(contract),
            "case_keys": sorted(case.keys()),
        },
        "manifest_verification": man_ver,
        "reproduce_command": (results.get("reproduce_command") if results_ok else None)
        or ("python3 scripts/analyze_case.py --case /input/case.json --input-dir /input "
            "--output-dir /app/output --work-dir /app/work --seed 0"),
        "run_provenance": {
            "analyzer": "scripts/analyze_case.py",
            "finalizer": "scripts/finalize_result.py",
            "plan_origin": results.get("plan_origin") if results_ok else None,
            "generated_at_utc": utc_now(),
        },
    }
    state_file = os.path.join(output_dir, "state.json")
    if os.path.isfile(state_file):
        state, state_err = load_json_safe(state_file)
        if state_err or not isinstance(state, dict):
            result["errors"].append({"step": "checkpoint_state", "error": state_err or "invalid state"})
            result["status"] = "partial"
        else:
            result["checkpoint_state"] = {
                "path": "state.json", "run_status": state.get("run_status"),
                "plan_fingerprint": state.get("plan_fingerprint"),
                "resumed_steps": state.get("resumed_steps", 0),
                "computed_steps": state.get("computed_steps", 0),
                "failed_steps": state.get("failed_steps", 0),
            }
    verification_file = os.path.join(output_dir, "verification.json")
    if os.path.isfile(verification_file):
        verification, verification_err = load_json_safe(verification_file)
        if verification_err or not isinstance(verification, dict):
            result["errors"].append({"step": "independent_verification", "error": verification_err or "invalid report"})
            result["status"] = "partial"
        else:
            result["independent_verification"] = {"path": "verification.json",
                                                   "all_pass": verification.get("all_pass") is True}
            if verification.get("all_pass") is not True:
                result["status"] = "partial"
    # promote contract keys (never overwrite reserved fields)
    for key, val in promoted.items():
        if key not in RESERVED_KEYS:
            result[key] = val
    return result


def finalize(case_path, results_path, quality_path, manifest_path, output_dir,
             extra_errors=None):
    """Run finalization; returns (exit_code, result_dict_or_None, message)."""
    os.makedirs(output_dir, exist_ok=True)
    case, case_err = load_json_safe(case_path)
    if case_err or not isinstance(case, dict):
        msg = "case.json unreadable or invalid: %s" % (case_err or "not a JSON object")
        minimal = {
            "schema_version": "1.0",
            "finalize_version": VERSION,
            "generated_at": utc_now(),
            "case_id": None,
            "status": "failed",
            "output_contract": {},
            "errors": [{
                "step": "load_case",
                "required": "readable JSON object case.json with case_id",
                "measured": case_err or "not a JSON object",
                "error": msg,
            }],
            "uncertainty": [],
            "change_records": [{"action": "finalize_result", "details": {"status_decision": "failed"}}],
            "run_provenance": {"finalizer": "scripts/finalize_result.py"},
        }
        try:
            write_json_atomic(os.path.join(output_dir, "result.json"), minimal)
        except Exception:  # noqa: BLE001
            pass
        return 2, minimal, msg

    case_id = case.get("case_id")
    if case_id is None:
        case_id = case.get("id")
    if not isinstance(case_id, str) or not case_id.strip():
        msg = "case.json has no usable case_id"
        minimal = {
            "schema_version": "1.0",
            "finalize_version": VERSION,
            "generated_at": utc_now(),
            "case_id": case_id,
            "status": "failed",
            "output_contract": case.get("output_contract", {}),
            "errors": [{
                "step": "load_case",
                "required": "non-empty string case_id in case.json",
                "measured": repr(case_id),
                "error": msg,
            }],
            "uncertainty": [],
            "change_records": [{"action": "finalize_result", "details": {"status_decision": "failed"}}],
            "run_provenance": {"finalizer": "scripts/finalize_result.py"},
        }
        try:
            write_json_atomic(os.path.join(output_dir, "result.json"), minimal)
        except Exception:  # noqa: BLE001
            pass
        return 2, minimal, msg

    results, res_err = load_json_safe(results_path) if results_path else (None, "no results path")
    quality, qual_err = load_json_safe(quality_path) if quality_path else (None, "no quality path")
    manifest, man_err = load_json_safe(manifest_path) if manifest_path else (None, "no manifest path")

    errs = list(extra_errors or [])
    if res_err:
        errs.append({"step": "load_results", "required": "readable analysis_results.json",
                     "measured": res_err, "error": "results file unreadable"})
    if qual_err:
        errs.append({"step": "load_quality", "required": "readable quality_checks.json",
                     "measured": qual_err, "error": "quality file unreadable"})
    if man_err:
        errs.append({"step": "load_manifest", "required": "readable artifact_manifest.json",
                     "measured": man_err, "error": "manifest file unreadable"})

    result = build_result(case, results, quality, manifest, output_dir, errs)
    out_path = os.path.join(output_dir, "result.json")
    write_json_atomic(out_path, result)
    status = result["status"]
    code = 0 if status == "success" else 1
    msg = "result.json written: status=%s, exit=%d" % (status, code)
    return code, result, msg


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Finalize result.json preserving case_id + output_contract and promoting contract keys.")
    parser.add_argument("--case", required=True, help="path to case.json")
    parser.add_argument("--results", required=True, help="path to analysis_results.json")
    parser.add_argument("--quality", required=True, help="path to quality_checks.json")
    parser.add_argument("--manifest", required=True, help="path to artifact_manifest.json")
    parser.add_argument("--output-dir", required=True, help="directory containing artifacts and result.json")
    args = parser.parse_args(argv)
    code, result, msg = finalize(
        args.case, args.results, args.quality, args.manifest, args.output_dir
    )
    print(msg)
    if result is not None:
        print("case_id=%r status=%r errors=%d" % (
            result.get("case_id"), result.get("status"), len(result.get("errors", []))))
    return code


if __name__ == "__main__":
    sys.exit(main())
