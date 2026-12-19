#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Independently verify a multistep scientific-data-analysis output directory.

Usage:
    python3 verify_outputs.py --case CASE --output-dir OUTPUT [--report REPORT_JSON]

The default report is OUTPUT/verification.json.  This module deliberately does
not import analyze_case.py or finalize_result.py.  It reads their serialized
artifacts and recomputes the supported statistics from the cleaned CSV files.

Exit status:
    0  every verification check passed
    1  one or more verification checks failed
    2  a required input document was missing/unreadable/invalid (an honest
       verification report is still written when possible)

A passing report is an integrity/numerical-consistency result, not an official
benchmark score or a judgement that the chosen scientific methods are optimal.
"""
from __future__ import annotations

import argparse
import csv
import datetime
import hashlib
import json
import math
import os
import posixpath
import re
import sys
import traceback
from collections import Counter

import numpy as np
import pandas as pd
import scipy.stats as scipy_stats

VERSION = "1.0.0"
STAT_RTOL = 1e-8
STAT_ATOL = 1e-9
PROB_RTOL = 1e-7
PROB_ATOL = 1e-12
REQUIRED_JSON = (
    "analysis_plan.json",
    "input_inventory.json",
    "cleaning_log.json",
    "analysis_results.json",
    "artifact_manifest.json",
    "quality_checks.json",
    "result.json",
)
RESERVED_RESULT_KEYS = {
    "case_id", "status", "output_contract", "task", "sources", "errors",
    "uncertainty", "change_records", "contract_mapping", "artifacts",
    "quality_summary", "run_provenance", "generated_at", "reproduce_command",
    "case_snapshot", "deliverables", "manifest_verification", "finalize_version",
    "schema_version",
}


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()


def jsonable(obj):
    """Convert numpy/scalar values and reject non-finite floats in the report."""
    if isinstance(obj, dict):
        return {str(k): jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [jsonable(v) for v in obj]
    if isinstance(obj, np.generic):
        return jsonable(obj.item())
    if isinstance(obj, np.ndarray):
        return jsonable(obj.tolist())
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, (str, int, bool)) or obj is None:
        return obj
    return str(obj)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def canonical_json_bytes(obj, compact=False):
    kwargs = {"sort_keys": True, "ensure_ascii": False, "default": str}
    if compact:
        kwargs["separators"] = (",", ":")
    return json.dumps(obj, **kwargs).encode("utf-8")


def strict_json_equal(a, b):
    """JSON-object equality that also distinguishes bool/int and 1/1.0."""
    try:
        return canonical_json_bytes(a, compact=True) == canonical_json_bytes(b, compact=True)
    except Exception:
        return False


def finite_number(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return out if math.isfinite(out) else None


def fmt_num(value, sig=6):
    """The report's documented six-significant-digit representation."""
    if value is None:
        return "NA"
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (int, np.integer)):
        return str(int(value))
    number = finite_number(value)
    if number is None:
        return "NA"
    if number == int(number) and abs(number) < 1e15:
        return str(int(number))
    return ("{:." + str(sig) + "g}").format(number)


def safe_output_file(output_dir, relative_path):
    """Return (normalized_relative, absolute_path, error), confining to OUTPUT."""
    if not isinstance(relative_path, str) or not relative_path.strip():
        return None, None, "path is not a non-empty string"
    raw = relative_path.strip()
    if "\x00" in raw:
        return None, None, "path contains NUL"
    if os.path.isabs(raw) or raw.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:[\\/]", raw):
        return None, None, "absolute paths are not allowed"
    normalized = posixpath.normpath(raw.replace("\\", "/"))
    if normalized in ("", ".") or normalized == ".." or normalized.startswith("../"):
        return None, None, "path escapes output directory"
    root = os.path.realpath(output_dir)
    absolute = os.path.realpath(os.path.join(root, *normalized.split("/")))
    try:
        inside = os.path.commonpath([root, absolute]) == root
    except ValueError:
        inside = False
    if not inside:
        return None, None, "resolved path (including symlinks) escapes output directory"
    if not os.path.isfile(absolute):
        return normalized, absolute, "file does not exist or is not a regular file"
    return normalized, absolute, None


def read_csv_exact(path):
    """Read a CSV without pandas' NA/type inference; empty cells alone are missing."""
    with open(path, "r", encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.reader(fh))
    if not rows:
        return pd.DataFrame()
    header = [str(x) for x in rows[0]]
    if len(set(header)) != len(header):
        raise ValueError("duplicate CSV column names prevent independent column lookup")
    records = []
    for row_number, row in enumerate(rows[1:], start=2):
        if len(row) > len(header):
            raise ValueError("CSV row %d has more fields than the header" % row_number)
        padded = list(row) + [""] * (len(header) - len(row))
        records.append([None if value == "" else value for value in padded])
    return pd.DataFrame.from_records(records, columns=header)


def missing_mask(series):
    return series.map(lambda value: value is None or (isinstance(value, float) and math.isnan(value)))


def numeric_series(series):
    converted = pd.to_numeric(series, errors="coerce")
    # numpy 2.x repr(np.float64(x)) is "np.float64(x)".  Some analyzer CSV
    # writers can therefore leave that explicit, finite scalar representation
    # in a cell.  Recover only a full, tightly constrained numeric wrapper;
    # never eval a cell and never coerce arbitrary text to zero/missing silently.
    unresolved = converted.isna() & ~missing_mask(series)
    if bool(unresolved.any()):
        pattern = re.compile(
            r"^np\.(?:float64|int64)\(\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*\)$")
        def recover(value):
            if not isinstance(value, str):
                return np.nan
            match = pattern.fullmatch(value.strip())
            return float(match.group(1)) if match else np.nan
        converted.loc[unresolved] = series.loc[unresolved].map(recover)
    return converted.replace([np.inf, -np.inf], np.nan)


def summary(values):
    array = np.asarray(values, dtype=float)
    array = array[np.isfinite(array)]
    n = int(array.size)
    if n == 0:
        return {"n": 0, "mean": None, "sd": None, "median": None}
    return {
        "n": n,
        "mean": float(np.mean(array)),
        "sd": float(np.std(array, ddof=1)) if n > 1 else None,
        "median": float(np.median(array)),
    }


def flatten_contract(contract):
    flattened = []
    if not isinstance(contract, dict):
        return flattened
    for key, value in contract.items():
        flattened.append((str(key), str(key)))
        if isinstance(value, dict):
            for key2, value2 in value.items():
                flattened.append((str(key2), "%s.%s" % (key, key2)))
                if isinstance(value2, dict):
                    for key3 in value2:
                        flattened.append((str(key3), "%s.%s.%s" % (key, key2, key3)))
    return flattened


def nonempty(value):
    if value is None or isinstance(value, bool):
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, set)):
        return len(value) > 0 and all(nonempty(item) for item in value)
    if isinstance(value, dict):
        return len(value) > 0 and all(nonempty(item) for item in value.values())
    return finite_number(value) is not None


class Verifier:
    def __init__(self, case_path, output_dir):
        self.case_path = os.path.abspath(case_path)
        self.output_dir = os.path.abspath(output_dir)
        self.checks = []
        self.counts = Counter()
        self.limitations = []
        self.unreadable_inputs = []
        self.data = {}
        self.report_text = None
        self.state_present = False
        self.cleaned = {}
        self.figure_paths = set()

    def add(self, check_id, ok, details):
        self.checks.append({"id": str(check_id), "ok": bool(ok), "details": jsonable(details)})
        self.counts["checks_total"] += 1
        self.counts["checks_passed" if ok else "checks_failed"] += 1

    def limitation(self, text):
        if text not in self.limitations:
            self.limitations.append(text)

    def load_inputs(self):
        documents = [("case", self.case_path, "case.json")]
        documents += [(name, os.path.join(self.output_dir, name), name) for name in REQUIRED_JSON]
        state_path = os.path.join(self.output_dir, "state.json")
        self.state_present = os.path.exists(state_path)
        if self.state_present:
            documents.append(("state.json", state_path, "state.json"))
        for key, path, label in documents:
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    value = json.load(fh)
                if not isinstance(value, dict):
                    raise ValueError("top-level JSON value must be an object")
                self.data[key] = value
                self.counts["input_documents_read"] += 1
            except Exception as exc:
                message = "%s: %s" % (type(exc).__name__, exc)
                self.unreadable_inputs.append({"path": path, "error": message})
                self.add("input:" + label, False, {"path": path, "error": message})
        report_path = os.path.join(self.output_dir, "report.md")
        try:
            with open(report_path, "r", encoding="utf-8") as fh:
                self.report_text = fh.read()
            self.counts["input_documents_read"] += 1
        except Exception as exc:
            message = "%s: %s" % (type(exc).__name__, exc)
            self.unreadable_inputs.append({"path": report_path, "error": message})
            self.add("input:report.md", False, {"path": report_path, "error": message})
        self.add(
            "input_documents",
            not self.unreadable_inputs,
            {
                "required_json": ["case.json"] + list(REQUIRED_JSON),
                "report": "report.md",
                "state_json": "optional; present=%s" % self.state_present,
                "unreadable": self.unreadable_inputs,
            },
        )

    def get(self, key):
        value = self.data.get(key)
        return value if isinstance(value, dict) else None

    def compare(self, actual, expected, label, mismatches, probability=False, integer=False):
        self.counts["numeric_comparisons"] += 1
        if integer:
            actual_number = finite_number(actual)
            expected_number = finite_number(expected)
            valid = (
                actual_number is not None and expected_number is not None
                and actual_number == int(actual_number) and expected_number == int(expected_number)
                and int(actual_number) == int(expected_number)
            )
            if not valid:
                mismatches.append({"field": label, "recorded": actual, "recomputed": expected,
                                   "comparison": "exact integer"})
            return
        expected_number = finite_number(expected)
        actual_number = finite_number(actual)
        if expected is None or expected_number is None and isinstance(expected, float):
            if actual is not None:
                mismatches.append({"field": label, "recorded": actual, "recomputed": expected,
                                   "comparison": "both must be null/non-computable"})
            return
        if expected_number is None:
            mismatches.append({"field": label, "recorded": actual, "recomputed": expected,
                               "comparison": "recomputed value is not finite"})
            return
        if actual_number is None:
            mismatches.append({"field": label, "recorded": actual, "recomputed": expected,
                               "comparison": "recorded value must be finite"})
            return
        rtol = PROB_RTOL if probability else STAT_RTOL
        atol = PROB_ATOL if probability else STAT_ATOL
        if not math.isclose(actual_number, expected_number, rel_tol=rtol, abs_tol=atol):
            mismatches.append({"field": label, "recorded": actual_number, "recomputed": expected_number,
                               "absolute_error": abs(actual_number - expected_number),
                               "rtol": rtol, "atol": atol})

    def check_identity_and_contract(self):
        case = self.get("case")
        result = self.get("result.json")
        if case is None or result is None:
            self.add("case_result_identity", False, {"error": "case and/or result.json unavailable"})
            self.add("contract_promotion", False, {"error": "case and/or result.json unavailable"})
            return
        expected_case_id = case.get("case_id") if case.get("case_id") is not None else case.get("id")
        identity_mismatches = []
        if not isinstance(expected_case_id, str) or not expected_case_id.strip():
            identity_mismatches.append({"file": "case.json", "recorded": expected_case_id,
                                        "expected": "a non-empty string case_id (or id fallback)"})
        if result.get("case_id") != expected_case_id or type(result.get("case_id")) is not type(expected_case_id):
            identity_mismatches.append({"file": "result.json", "recorded": result.get("case_id"),
                                        "expected": expected_case_id})
        for key in ("analysis_results.json", "cleaning_log.json", "input_inventory.json"):
            doc = self.get(key)
            if doc is not None and doc.get("case_id") is not None and doc.get("case_id") != expected_case_id:
                identity_mismatches.append({"file": key, "recorded": doc.get("case_id"),
                                            "expected": expected_case_id})
        self.add("case_id_match", not identity_mismatches,
                 {"expected": expected_case_id, "mismatches": identity_mismatches})

        expected_contract = case.get("output_contract", {})
        contract_present = "output_contract" in result
        contract_match = contract_present and strict_json_equal(result.get("output_contract"), expected_contract)
        self.add("output_contract_verbatim", contract_match, {
            "case_contract": expected_contract,
            "result_contract_present": contract_present,
            "match_including_json_scalar_types": contract_match,
        })

        missing_or_empty = []
        reserved = []
        promoted_count = 0
        for key, path in flatten_contract(expected_contract):
            if key in RESERVED_RESULT_KEYS:
                reserved.append(path)
                continue
            promoted_count += 1
            if key not in result or not nonempty(result.get(key)):
                missing_or_empty.append({"contract_path": path, "promoted_key": key,
                                         "value": result.get(key)})
        mapping = result.get("contract_mapping")
        mapping_empty = []
        if isinstance(mapping, dict):
            for path, entry in mapping.items():
                if isinstance(entry, dict) and entry.get("promoted") is True and not nonempty(entry.get("value")):
                    mapping_empty.append(path)
        self.counts["contract_promoted_fields"] = promoted_count
        self.add("contract_promotion", not missing_or_empty and not mapping_empty, {
            "promoted_fields_checked": promoted_count,
            "missing_or_empty": missing_or_empty,
            "empty_values_in_contract_mapping": mapping_empty,
            "reserved_keys_not_promoted_by_design": reserved,
        })

    def check_status_and_quality(self):
        result = self.get("result.json")
        quality = self.get("quality_checks.json")
        if result is None or quality is None:
            self.add("result_status_quality_gate", False, {"error": "result and/or quality checks unavailable"})
            self.add("quality_internal_consistency", False, {"error": "quality_checks.json unavailable"})
            return
        quality_pass = quality.get("all_pass") is True
        status = result.get("status")
        status_ok = ((status == "success") == quality_pass)
        if not quality_pass:
            status_ok = status_ok and status in ("partial", "failed")
        self.add("result_status_quality_gate", status_ok, {
            "quality_all_pass_literal_true": quality_pass,
            "recorded_status": status,
            "required": "status=success iff quality.all_pass is literal true; otherwise partial (or failed for fatal output)",
        })
        checks = quality.get("checks")
        failures = []
        if not isinstance(quality.get("all_pass"), bool):
            failures.append("all_pass is not a literal boolean")
        if not isinstance(checks, list):
            failures.append("checks is not a list")
            checks = []
        nonpassing = []
        for index, check in enumerate(checks):
            if not isinstance(check, dict):
                nonpassing.append("index:%d(not an object)" % index)
                continue
            passed = check.get("passed") if "passed" in check else check.get("pass")
            if passed is not True:
                nonpassing.append(str(check.get("id") or check.get("name") or "index:%d" % index))
        if quality.get("all_pass") is True and not checks:
            failures.append("all_pass=true has no individual quality checks")
        calculated_all_pass = isinstance(quality.get("all_pass"), bool) and not nonpassing
        if quality.get("all_pass") != calculated_all_pass:
            failures.append("all_pass disagrees with individual check results")
        self.add("quality_internal_consistency", not failures, {
            "individual_checks": len(checks), "nonpassing": nonpassing, "failures": failures,
            "all_pass": quality.get("all_pass"),
        })

    def check_manifest(self):
        manifest = self.get("artifact_manifest.json")
        if manifest is None:
            self.add("artifact_manifest_hashes", False, {"error": "artifact_manifest.json unavailable"})
            return
        entries = manifest.get("files")
        if entries is None:
            entries = manifest.get("artifacts")
        if not isinstance(entries, list):
            self.add("artifact_manifest_hashes", False, {"error": "manifest files/artifacts is not a list"})
            return
        failures = []
        verified = 0
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict):
                failures.append({"index": index, "error": "entry is not an object"})
                continue
            rel, absolute, error = safe_output_file(self.output_dir, entry.get("path"))
            if error:
                failures.append({"index": index, "path": entry.get("path"), "error": error})
                continue
            expected_hash = entry.get("sha256")
            if not isinstance(expected_hash, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", expected_hash):
                failures.append({"path": rel, "error": "missing or invalid SHA256"})
                continue
            try:
                actual_hash = sha256_file(absolute)
                actual_bytes = os.path.getsize(absolute)
                if actual_hash.lower() != expected_hash.lower():
                    failures.append({"path": rel, "error": "SHA256 mismatch",
                                     "recorded": expected_hash, "actual": actual_hash})
                    continue
                if entry.get("bytes") is not None and entry.get("bytes") != actual_bytes:
                    failures.append({"path": rel, "error": "byte count mismatch",
                                     "recorded": entry.get("bytes"), "actual": actual_bytes})
                    continue
                verified += 1
            except Exception as exc:
                failures.append({"path": rel, "error": "%s: %s" % (type(exc).__name__, exc)})
        self.counts["manifest_artifacts"] = len(entries)
        self.counts["manifest_artifacts_verified"] = verified
        file_count_mismatch = manifest.get("file_count") is not None and manifest.get("file_count") != len(entries)
        self.add("artifact_manifest_hashes", not failures and not file_count_mismatch, {
            "entries": len(entries), "verified": verified, "failures": failures,
            "declared_file_count": manifest.get("file_count"),
            "file_count_matches_entry_list": not file_count_mismatch,
            "hash_algorithm": "SHA256",
        })

    def check_cleaned_data(self):
        cleaning = self.get("cleaning_log.json")
        results = self.get("analysis_results.json")
        if cleaning is None:
            self.add("cleaned_csv_row_counts", False, {"error": "cleaning_log.json unavailable"})
            return
        datasets = cleaning.get("datasets")
        if not isinstance(datasets, dict):
            self.add("cleaned_csv_row_counts", False, {"error": "cleaning_log.datasets is not an object"})
            return
        result_datasets = {}
        if results is not None and isinstance(results.get("datasets"), list):
            result_datasets = {str(item.get("id")): item for item in results["datasets"] if isinstance(item, dict)}
        failures = []
        verified = 0
        for dataset_id, log in datasets.items():
            dataset_id = str(dataset_id)
            if not isinstance(log, dict):
                failures.append({"dataset": dataset_id, "error": "cleaning log is not an object"})
                continue
            rel, absolute, error = safe_output_file(self.output_dir, log.get("cleaned_path"))
            if error:
                failures.append({"dataset": dataset_id, "path": log.get("cleaned_path"), "error": error})
                continue
            try:
                frame = read_csv_exact(absolute)
                actual_rows = int(len(frame))
                self.cleaned[dataset_id] = {"frame": frame, "path": rel, "absolute": absolute, "log": log}
                self.counts["cleaned_datasets_loaded"] += 1
                if actual_rows != log.get("rows_cleaned"):
                    failures.append({"dataset": dataset_id, "error": "cleaning_log rows_cleaned mismatch",
                                     "recorded": log.get("rows_cleaned"), "actual": actual_rows})
                if log.get("rows_raw") is not None and log.get("removed_total") is not None:
                    if log.get("rows_raw") - actual_rows != log.get("removed_total"):
                        failures.append({"dataset": dataset_id, "error": "raw-cleaned != removed_total",
                                         "raw": log.get("rows_raw"), "cleaned": actual_rows,
                                         "removed_total": log.get("removed_total")})
                expected_cleaned_hash = log.get("cleaned_sha256")
                if expected_cleaned_hash and sha256_file(absolute) != expected_cleaned_hash:
                    failures.append({"dataset": dataset_id, "error": "cleaned_sha256 mismatch"})
                previous = log.get("rows_raw")
                for step_index, step in enumerate(log.get("steps") or []):
                    if not isinstance(step, dict):
                        failures.append({"dataset": dataset_id, "step": step_index, "error": "step not an object"})
                        continue
                    before, after = step.get("rows_before"), step.get("rows_after")
                    if previous is not None and before != previous:
                        failures.append({"dataset": dataset_id, "step": step.get("step"),
                                         "error": "row-accounting chain discontinuity",
                                         "previous_after": previous, "rows_before": before})
                    if finite_number(before) is not None and finite_number(after) is not None:
                        if before - after != step.get("removed"):
                            failures.append({"dataset": dataset_id, "step": step.get("step"),
                                             "error": "before-after != removed"})
                    previous = after
                if previous is not None and previous != actual_rows:
                    failures.append({"dataset": dataset_id, "error": "final step rows_after != CSV rows",
                                     "rows_after": previous, "actual": actual_rows})
                result_log = result_datasets.get(dataset_id)
                if results is not None:
                    if result_log is None:
                        failures.append({"dataset": dataset_id, "error": "dataset absent from analysis_results"})
                    else:
                        if result_log.get("rows_cleaned") != actual_rows:
                            failures.append({"dataset": dataset_id, "error": "analysis_results rows_cleaned mismatch",
                                             "recorded": result_log.get("rows_cleaned"), "actual": actual_rows})
                        if result_log.get("cleaned_path") != log.get("cleaned_path"):
                            failures.append({"dataset": dataset_id, "error": "cleaned_path differs between results and cleaning log"})
                verified += 1
            except Exception as exc:
                failures.append({"dataset": dataset_id, "path": rel,
                                 "error": "%s: %s" % (type(exc).__name__, exc)})
        extra_result_datasets = sorted(set(result_datasets) - set(str(key) for key in datasets))
        if extra_result_datasets:
            failures.append({"error": "analysis_results contains datasets absent from cleaning_log",
                             "datasets": extra_result_datasets})
        totals = cleaning.get("totals")
        if isinstance(totals, dict):
            actual_total = sum(len(item["frame"]) for item in self.cleaned.values())
            if totals.get("rows_cleaned") is not None and totals.get("rows_cleaned") != actual_total:
                failures.append({"error": "cleaning totals.rows_cleaned mismatch",
                                 "recorded": totals.get("rows_cleaned"), "actual": actual_total})
            raw_total = sum((item["log"].get("rows_raw") or 0) for item in self.cleaned.values())
            removed_total = sum((item["log"].get("removed_total") or 0) for item in self.cleaned.values())
            if totals.get("rows_raw") is not None and totals.get("rows_raw") != raw_total:
                failures.append({"error": "cleaning totals.rows_raw mismatch",
                                 "recorded": totals.get("rows_raw"), "actual": raw_total})
            if totals.get("removed_total") is not None and totals.get("removed_total") != removed_total:
                failures.append({"error": "cleaning totals.removed_total mismatch",
                                 "recorded": totals.get("removed_total"), "actual": removed_total})
        self.counts["cleaned_datasets_verified"] = verified
        self.add("cleaned_csv_row_counts", not failures, {
            "datasets_in_log": len(datasets), "datasets_loaded": len(self.cleaned),
            "verified": verified, "failures": failures,
            "checks": ["CSV row count", "results/cleaning-log counts and paths", "step row accounting",
                       "raw-cleaned=removed", "cleaned CSV SHA256 when recorded"],
        })

    def figure_n_from_csv(self, figure, frame):
        figure_type = figure.get("type")
        n_recorded = figure.get("n")
        if n_recorded is None:
            return None, "figure has no recorded n"
        if figure_type in ("box", "scatter"):
            return int(len(frame)), "raw observation rows"
        if figure_type == "histogram" and "count" in frame.columns:
            counts = numeric_series(frame["count"]).dropna()
            return int(counts.sum()), "sum of histogram bin counts"
        if figure_type in ("bar", "line") and "n" in frame.columns:
            counts = numeric_series(frame["n"]).dropna()
            return int(counts.sum()), "sum of aggregate-row n (each source observation belongs to one x/group)"
        return None, "no straightforward independent n identity for this CSV schema/type"

    def check_figures(self):
        results = self.get("analysis_results.json")
        if results is None:
            self.add("figure_file_hashes", False, {"error": "analysis_results.json unavailable"})
            self.add("figure_data_n", False, {"error": "analysis_results.json unavailable"})
            return
        figures = results.get("figures")
        if not isinstance(figures, list):
            self.add("figure_file_hashes", False, {"error": "analysis_results.figures is not a list"})
            self.add("figure_data_n", False, {"error": "analysis_results.figures is not a list"})
            return
        hash_failures = []
        n_failures = []
        n_not_checked = []
        verified = 0
        n_verified = 0
        for index, figure in enumerate(figures):
            if not isinstance(figure, dict) or figure.get("status") != "ok":
                continue
            figure_id = str(figure.get("id") or "index:%d" % index)
            files = figure.get("files")
            if not isinstance(files, dict):
                hash_failures.append({"figure": figure_id, "error": "files object missing"})
                continue
            figure_ok = True
            csv_frame = None
            for kind in ("svg", "png", "data_csv"):
                record = files.get(kind)
                if not isinstance(record, dict):
                    hash_failures.append({"figure": figure_id, "kind": kind, "error": "file record missing"})
                    figure_ok = False
                    continue
                rel, absolute, error = safe_output_file(self.output_dir, record.get("path"))
                if error:
                    hash_failures.append({"figure": figure_id, "kind": kind,
                                          "path": record.get("path"), "error": error})
                    figure_ok = False
                    continue
                self.figure_paths.add(rel)
                expected_hash = record.get("sha256")
                try:
                    actual_hash = sha256_file(absolute)
                    if not isinstance(expected_hash, str) or actual_hash.lower() != expected_hash.lower():
                        hash_failures.append({"figure": figure_id, "kind": kind, "path": rel,
                                              "error": "SHA256 mismatch", "recorded": expected_hash,
                                              "actual": actual_hash})
                        figure_ok = False
                    if kind == "data_csv":
                        if figure.get("data_hash") != actual_hash:
                            hash_failures.append({"figure": figure_id, "path": rel,
                                                  "error": "figure.data_hash != actual CSV SHA256",
                                                  "recorded": figure.get("data_hash"), "actual": actual_hash})
                            figure_ok = False
                        csv_frame = read_csv_exact(absolute)
                except Exception as exc:
                    hash_failures.append({"figure": figure_id, "kind": kind, "path": rel,
                                          "error": "%s: %s" % (type(exc).__name__, exc)})
                    figure_ok = False
            if csv_frame is not None:
                recomputed_n, basis = self.figure_n_from_csv(figure, csv_frame)
                if recomputed_n is None:
                    n_not_checked.append({"figure": figure_id, "reason": basis})
                else:
                    self.counts["numeric_comparisons"] += 1
                    if figure.get("n") != recomputed_n:
                        n_failures.append({"figure": figure_id, "recorded": figure.get("n"),
                                           "recomputed": recomputed_n, "basis": basis})
                    else:
                        n_verified += 1
            if figure_ok:
                verified += 1
        self.counts["figures_successful"] = sum(1 for f in figures if isinstance(f, dict) and f.get("status") == "ok")
        self.counts["figures_hashes_verified"] = verified
        self.counts["figure_n_verified"] = n_verified
        if n_not_checked:
            self.limitation("Some figure n values have no straightforward CSV identity and were not treated as verified: %s" %
                            [item["figure"] for item in n_not_checked])
        self.add("figure_file_hashes", not hash_failures, {
            "successful_figures": self.counts["figures_successful"], "verified": verified,
            "required_per_figure": ["svg", "png", "data_csv"], "failures": hash_failures,
        })
        self.add("figure_data_n", not n_failures, {
            "verified": n_verified, "failures": n_failures, "not_straightforward": n_not_checked,
        })

    def dataset_for_analysis(self, analysis):
        dataset_id = str(analysis.get("dataset") or (analysis.get("result") or {}).get("dataset") or "")
        item = self.cleaned.get(dataset_id)
        if item is None:
            raise ValueError("cleaned CSV for dataset %r is unavailable" % dataset_id)
        return item["frame"]

    def recompute_descriptive(self, analysis):
        result = analysis.get("result") or {}
        frame = self.dataset_for_analysis(analysis)
        mismatches = []
        self.compare(result.get("n_rows"), len(frame), "n_rows", mismatches, integer=True)
        columns = result.get("columns")
        if not isinstance(columns, list):
            raise ValueError("descriptive result.columns is not a list")
        compared_columns = 0
        dataset_id = str(analysis.get("dataset") or result.get("dataset") or "")
        final_types = (self.cleaned[dataset_id]["log"].get("column_types_final") or {})
        for record in columns:
            if not isinstance(record, dict) or record.get("name") not in frame.columns:
                mismatches.append({"field": "column", "recorded": record,
                                   "recomputed": "named column absent from cleaned CSV"})
                continue
            name = record.get("name")
            series = frame[name]
            declared_type = record.get("type") or final_types.get(name)
            is_numeric = declared_type == "numeric" or any(key in record for key in ("mean", "sd", "median"))
            if is_numeric:
                values = numeric_series(series).dropna().to_numpy(dtype=float)
            else:
                values = series.loc[~missing_mask(series)].to_numpy(dtype=object)
            expected = summary(values) if is_numeric else {"n": int(len(values)), "mean": None, "sd": None, "median": None}
            self.compare(record.get("n"), expected["n"], "%s.n" % name, mismatches, integer=True)
            if is_numeric:
                for key in ("mean", "sd", "median"):
                    self.compare(record.get(key), expected[key], "%s.%s" % (name, key), mismatches)
            compared_columns += 1
        return mismatches, {"columns_compared": compared_columns, "dataset_rows": len(frame)}

    def recompute_group(self, analysis):
        result = analysis.get("result") or {}
        frame = self.dataset_for_analysis(analysis)
        value, group = result.get("value"), result.get("group")
        if value not in frame.columns or group not in frame.columns:
            raise ValueError("value/group column absent from cleaned CSV: %r, %r" % (value, group))
        numeric = numeric_series(frame[value])
        complete = numeric.notna() & ~missing_mask(frame[group])
        work = pd.DataFrame({"value": numeric.loc[complete].astype(float),
                             "group": frame.loc[complete, group].map(str)})
        groups = {label: part["value"].to_numpy(dtype=float) for label, part in work.groupby("group", sort=False)}
        mismatches = []
        self.compare(result.get("n_total"), len(frame), "n_total", mismatches, integer=True)
        self.compare(result.get("n_used"), len(work), "n_used", mismatches, integer=True)
        self.compare(result.get("n_excluded_missing"), len(frame) - len(work), "n_excluded_missing", mismatches, integer=True)
        recorded_groups = result.get("per_group")
        if not isinstance(recorded_groups, dict):
            raise ValueError("group_compare result.per_group is not an object")
        if set(recorded_groups) != set(groups):
            mismatches.append({"field": "groups", "recorded": sorted(recorded_groups),
                               "recomputed": sorted(groups)})
        for label, values in groups.items():
            expected = summary(values)
            record = recorded_groups.get(label, {})
            for key in ("n", "mean", "sd", "median"):
                self.compare(record.get(key), expected[key], "group[%s].%s" % (label, key),
                             mismatches, integer=(key == "n"))
        omnibus = result.get("omnibus") or {}
        def group_sort_key(label):
            number = finite_number(label)
            return (0, number, label) if number is not None else (1, 0.0, label)

        labels = sorted(groups, key=group_sort_key)
        if len(labels) == 2:
            a, b = groups[labels[0]], groups[labels[1]]
            welch = scipy_stats.ttest_ind(a, b, equal_var=False)
            record = omnibus.get("parametric") or {}
            self.compare(record.get("statistic"), float(welch.statistic), "Welch.statistic", mismatches)
            self.compare(record.get("p"), float(welch.pvalue), "Welch.p", mismatches, probability=True)
            v1, v2 = np.var(a, ddof=1), np.var(b, ddof=1)
            denominator = (v1 / len(a)) ** 2 / (len(a) - 1) + (v2 / len(b)) ** 2 / (len(b) - 1)
            expected_df = (v1 / len(a) + v2 / len(b)) ** 2 / denominator if denominator > 0 else None
            self.compare(record.get("df"), expected_df, "Welch.df", mismatches)
            mann = scipy_stats.mannwhitneyu(a, b, alternative="two-sided", method="auto")
            nonparametric = omnibus.get("nonparametric") or {}
            self.compare(nonparametric.get("statistic"), float(mann.statistic), "MannWhitney.statistic", mismatches)
            self.compare(nonparametric.get("p"), float(mann.pvalue), "MannWhitney.p", mismatches, probability=True)
            tests = ["Welch t", "Mann-Whitney U"]
        elif len(labels) > 2:
            arrays = [groups[label] for label in labels]
            anova = scipy_stats.f_oneway(*arrays)
            kruskal = scipy_stats.kruskal(*arrays)
            parametric = omnibus.get("parametric") or {}
            nonparametric = omnibus.get("nonparametric") or {}
            self.compare(parametric.get("statistic"), float(anova.statistic), "ANOVA.statistic", mismatches)
            self.compare(parametric.get("p"), float(anova.pvalue), "ANOVA.p", mismatches, probability=True)
            self.compare(parametric.get("df_between"), len(labels) - 1, "ANOVA.df_between", mismatches, integer=True)
            self.compare(parametric.get("df_within"), len(work) - len(labels), "ANOVA.df_within", mismatches, integer=True)
            self.compare(nonparametric.get("statistic"), float(kruskal.statistic), "Kruskal.statistic", mismatches)
            self.compare(nonparametric.get("p"), float(kruskal.pvalue), "Kruskal.p", mismatches, probability=True)
            tests = ["one-way ANOVA", "Kruskal-Wallis"]
        else:
            raise ValueError("fewer than two recomputed groups")
        return mismatches, {"groups": len(groups), "n_used": len(work), "tests": tests}

    def recompute_correlation(self, analysis):
        result = analysis.get("result") or {}
        frame = self.dataset_for_analysis(analysis)
        methods = result.get("methods")
        if not isinstance(methods, list):
            raise ValueError("correlation result.methods is not a list")
        mismatches = []
        pair_count = 0
        for method_record in methods:
            method = method_record.get("name")
            if method not in ("pearson", "spearman"):
                mismatches.append({"field": "method", "recorded": method,
                                   "recomputed": "pearson or spearman required"})
                continue
            for pair in method_record.get("pairs") or []:
                x_name, y_name = pair.get("x"), pair.get("y")
                if x_name not in frame.columns or y_name not in frame.columns:
                    mismatches.append({"field": "%s/%s columns" % (x_name, y_name),
                                       "recomputed": "column absent from cleaned CSV"})
                    continue
                x = numeric_series(frame[x_name])
                y = numeric_series(frame[y_name])
                complete = x.notna() & y.notna()
                xv = x.loc[complete].to_numpy(dtype=float)
                yv = y.loc[complete].to_numpy(dtype=float)
                n = len(xv)
                self.compare(pair.get("n"), n, "%s:%s,%s.n" % (method, x_name, y_name),
                             mismatches, integer=True)
                expected_r = expected_p = None
                if n >= 3 and np.std(xv) != 0 and np.std(yv) != 0:
                    calculated = (scipy_stats.pearsonr(xv, yv) if method == "pearson"
                                  else scipy_stats.spearmanr(xv, yv))
                    expected_r, expected_p = float(calculated[0]), float(calculated[1])
                self.compare(pair.get("r"), expected_r, "%s:%s,%s.r" % (method, x_name, y_name), mismatches)
                self.compare(pair.get("p"), expected_p, "%s:%s,%s.p" % (method, x_name, y_name),
                             mismatches, probability=True)
                pair_count += 1
        return mismatches, {"pairs_compared": pair_count}

    def recompute_regression(self, analysis):
        result = analysis.get("result") or {}
        frame = self.dataset_for_analysis(analysis)
        response = result.get("response")
        predictors = result.get("predictors") or []
        categorical = result.get("categorical") or []
        needed = [response] + list(predictors) + list(categorical)
        if not needed or any(column not in frame.columns for column in needed):
            raise ValueError("response/predictor absent from cleaned CSV: %r" % needed)
        numeric_needed = [response] + list(predictors)
        converted = {column: numeric_series(frame[column]) for column in numeric_needed}
        complete = pd.Series(True, index=frame.index)
        for column in numeric_needed:
            complete &= converted[column].notna()
        for column in categorical:
            complete &= ~missing_mask(frame[column])
        work = frame.loc[complete]
        y = converted[response].loc[complete].to_numpy(dtype=float)
        n_complete = len(work)
        raw_columns = [(column, converted[column].loc[complete].to_numpy(dtype=float)) for column in predictors]
        for column in categorical:
            labels = work[column].map(str)
            levels = sorted(set(labels))
            for level in levels[1:]:
                raw_columns.append(("%s=%s" % (column, level), (labels == level).to_numpy(dtype=float)))
        names = ["(Intercept)"]
        arrays = [np.ones(n_complete, dtype=float)]
        current_rank = 1
        dropped = []
        for name, array in raw_columns:
            trial = np.column_stack(arrays + [array])
            rank = int(np.linalg.matrix_rank(trial))
            if rank > current_rank:
                names.append(name)
                arrays.append(array)
                current_rank = rank
            else:
                dropped.append(name)
        if len(arrays) < 2:
            raise ValueError("all independent predictors are constant/collinear")
        design = np.column_stack(arrays)
        beta, _residuals, _rank, _singular = np.linalg.lstsq(design, y, rcond=None)
        residuals = y - design @ beta
        sse = float(np.sum(residuals ** 2))
        sst = float(np.sum((y - np.mean(y)) ** 2))
        expected_r2 = 1.0 - sse / sst if sst > 0 else None
        recorded_terms = result.get("terms")
        if not isinstance(recorded_terms, list):
            raise ValueError("regression result.terms is not a list")
        terms = {term.get("term"): term for term in recorded_terms if isinstance(term, dict)}
        mismatches = []
        if set(terms) != set(names) or len(terms) != len(recorded_terms):
            mismatches.append({"field": "terms", "recorded": [term.get("term") for term in recorded_terms],
                               "recomputed": names})
        self.compare(result.get("n_complete"), n_complete, "n_complete", mismatches, integer=True)
        self.compare(result.get("r2"), expected_r2, "r2", mismatches)
        for name, coefficient in zip(names, beta):
            self.compare((terms.get(name) or {}).get("coefficient"), float(coefficient),
                         "coefficient[%s]" % name, mismatches)
        return mismatches, {"n_complete": n_complete, "terms_compared": len(names),
                            "independently_dropped_collinear_terms": dropped}

    def check_numeric_results(self):
        results = self.get("analysis_results.json")
        if results is None:
            self.add("numeric_recomputation", False, {"error": "analysis_results.json unavailable"})
            return
        analyses = results.get("analyses")
        if not isinstance(analyses, list):
            self.add("numeric_recomputation", False, {"error": "analysis_results.analyses is not a list"})
            return
        recomputed = 0
        failed = 0
        unsupported = []
        for index, analysis in enumerate(analyses):
            if not isinstance(analysis, dict):
                failed += 1
                self.add("analysis:index:%d" % index, False, {"error": "analysis record is not an object"})
                continue
            analysis_id = str(analysis.get("id") or "index:%d" % index)
            analysis_type = analysis.get("type")
            if analysis.get("status") != "ok":
                self.counts["analyses_not_successful_skipped"] += 1
                continue
            self.counts["analyses_successful"] += 1
            functions = {
                "descriptive": self.recompute_descriptive,
                "group_compare": self.recompute_group,
                "correlation": self.recompute_correlation,
                "regression": self.recompute_regression,
            }
            if analysis_type not in functions:
                self.counts["analyses_unsupported_skipped"] += 1
                unsupported.append({"id": analysis_id, "type": analysis_type})
                continue
            try:
                mismatches, details = functions[analysis_type](analysis)
                ok = not mismatches
                recomputed += 1
                self.counts["analyses_recomputed"] += 1
                if not ok:
                    failed += 1
                self.add("recompute:%s:%s" % (analysis_type, analysis_id), ok, {
                    "dataset": analysis.get("dataset"), "status": "recomputed from cleaned CSV",
                    "mismatches": mismatches, "tolerances": {
                        "statistics": {"rtol": STAT_RTOL, "atol": STAT_ATOL},
                        "p_values": {"rtol": PROB_RTOL, "atol": PROB_ATOL},
                        "counts": "exact integers",
                    }, **details,
                })
            except Exception as exc:
                failed += 1
                self.add("recompute:%s:%s" % (analysis_type, analysis_id), False, {
                    "dataset": analysis.get("dataset"), "error": "%s: %s" % (type(exc).__name__, exc),
                    "status": "could not independently recompute; not a pass",
                })
        if unsupported:
            self.limitation("SQL and other unsupported successful analysis types were not numerically recomputed: %s" % unsupported)
        self.counts["analysis_recomputation_failures"] = failed
        self.add("numeric_recomputation_coverage", failed == 0, {
            "successful_supported_analyses_recomputed": recomputed,
            "recomputation_failures": failed,
            "unsupported_successful_analyses": unsupported,
            "failed_analyses_skipped": self.counts["analyses_not_successful_skipped"],
        })

    def representative_report_numbers(self, analysis):
        result = analysis.get("result") or {}
        analysis_type = analysis.get("type")
        output = []
        if analysis_type == "group_compare":
            for label, record in (result.get("per_group") or {}).items():
                for key in ("n", "mean"):
                    if isinstance(record, dict) and record.get(key) is not None:
                        output.append(("group %s %s" % (label, key), record[key]))
            for family in ("parametric", "nonparametric"):
                record = (result.get("omnibus") or {}).get(family) or {}
                for key in ("statistic", "p"):
                    if record.get(key) is not None:
                        output.append(("%s %s" % (family, key), record[key]))
        elif analysis_type == "correlation":
            for method in result.get("methods") or []:
                for pair in method.get("pairs") or []:
                    for key in ("n", "r", "p"):
                        if pair.get(key) is not None:
                            output.append(("%s %s/%s %s" % (method.get("name"), pair.get("x"), pair.get("y"), key),
                                           pair[key]))
        elif analysis_type == "regression":
            for term in result.get("terms") or []:
                if term.get("coefficient") is not None:
                    output.append(("coefficient %s" % term.get("term"), term["coefficient"]))
            for key in ("n_complete", "r2"):
                if result.get(key) is not None:
                    output.append((key, result[key]))
        return output

    def check_report(self):
        results = self.get("analysis_results.json")
        if self.report_text is None or results is None:
            self.add("report_numeric_strings", False, {"error": "report.md and/or analysis_results.json unavailable"})
            self.add("report_figure_links", False, {"error": "report.md and/or analysis_results.json unavailable"})
            return
        missing = []
        checked = 0
        for index, analysis in enumerate(results.get("analyses") or []):
            if not isinstance(analysis, dict) or analysis.get("status") != "ok":
                continue
            analysis_id = str(analysis.get("id") or "index:%d" % index)
            for label, value in self.representative_report_numbers(analysis):
                rendered = fmt_num(value)
                checked += 1
                if rendered not in self.report_text:
                    missing.append({"analysis": analysis_id, "value": label, "expected_formatted_string": rendered})
        self.counts["report_numeric_strings_checked"] = checked
        self.add("report_numeric_strings", not missing, {
            "representative_values_checked": checked,
            "scope": "successful group comparisons, correlations and OLS regressions",
            "format": "integers verbatim; other finite values with six significant digits (.6g)",
            "missing": missing,
            "interpretation": "substring presence is checked; semantic placement in a particular table cell is not",
        })

        declared = set(self.figure_paths)
        links = []
        malformed = []
        for match in re.finditer(r"!?\[[^\]]*\]\(([^)]+)\)", self.report_text):
            target = match.group(1).strip()
            if target.startswith("<") and target.endswith(">"):
                target = target[1:-1].strip()
            if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", target) or target.startswith("#"):
                continue
            normalized = posixpath.normpath(target.replace("\\", "/").split()[0])
            if normalized.startswith("figures/") or normalized in declared:
                links.append(normalized)
                _rel, _absolute, error = safe_output_file(self.output_dir, normalized)
                if error:
                    malformed.append({"link": target, "error": error})
                elif normalized not in declared:
                    malformed.append({"link": target, "error": "link is not a declared successful figure file"})
        missing_links = sorted(declared - set(links))
        self.add("report_figure_links", not malformed and not missing_links, {
            "declared_figure_files": sorted(declared), "figure_links_found": sorted(set(links)),
            "missing_links": missing_links, "invalid_or_undeclared_links": malformed,
        })

    def fingerprint_candidates(self):
        plan = self.get("analysis_plan.json")
        candidates = {}
        path = os.path.join(self.output_dir, "analysis_plan.json")
        if os.path.isfile(path):
            try:
                candidates["raw_file_sha256"] = sha256_file(path)
            except Exception:
                pass
        if plan is not None:
            candidates["canonical_default_json_sha256"] = hashlib.sha256(canonical_json_bytes(plan)).hexdigest()
            candidates["canonical_compact_json_sha256"] = hashlib.sha256(canonical_json_bytes(plan, compact=True)).hexdigest()
            candidates["canonical_ascii_json_sha256"] = hashlib.sha256(
                json.dumps(plan, sort_keys=True, default=str).encode("utf-8")).hexdigest()
            candidates["canonical_ascii_compact_json_sha256"] = hashlib.sha256(
                json.dumps(plan, sort_keys=True, default=str, separators=(",", ":")).encode("utf-8")).hexdigest()
        return candidates

    @staticmethod
    def checkpoint_records(state):
        records = []
        for key in ("checkpoints", "checkpoint_records"):
            value = state.get(key)
            if isinstance(value, list):
                records.extend((str(key), index, item) for index, item in enumerate(value) if isinstance(item, dict))
            elif isinstance(value, dict):
                records.extend((str(key), str(name), item) for name, item in value.items() if isinstance(item, dict))
        if isinstance(state.get("checkpoint"), dict):
            records.append(("checkpoint", 0, state["checkpoint"]))
        return records

    @staticmethod
    def checkpoint_artifacts(record):
        found = []
        for key in ("artifact_hashes", "artifacts", "files"):
            value = record.get(key)
            if isinstance(value, list):
                for item in value:
                    if isinstance(item, dict):
                        found.append(item)
            elif isinstance(value, dict):
                if any(k in value for k in ("path", "artifact_path", "relative_path")):
                    found.append(value)
                else:
                    for path, digest in value.items():
                        if isinstance(digest, str):
                            found.append({"path": path, "sha256": digest})
                        elif isinstance(digest, dict):
                            found.append({"path": path, **digest})
        return found

    @staticmethod
    def fingerprint_values(record):
        values = []
        candidates = []
        for key in ("plan_fingerprint", "analysis_plan_fingerprint", "planFingerprint",
                    "plan_sha256", "analysis_plan_sha256", "plan_hash"):
            if key in record:
                candidates.append((key, record[key]))
        for container_key in ("plan", "analysis_plan"):
            container = record.get(container_key)
            if isinstance(container, dict):
                for key in ("fingerprint", "sha256", "hash"):
                    if key in container:
                        candidates.append((container_key + "." + key, container[key]))
        for key, value in candidates:
            if isinstance(value, str):
                values.append((key, value))
            elif isinstance(value, dict):
                for subkey in ("value", "sha256", "hash", "fingerprint", "digest"):
                    if isinstance(value.get(subkey), str):
                        values.append((key + "." + subkey, value[subkey]))
                        break
        return values

    def check_state(self):
        if not self.state_present:
            self.add("state_checkpoint_validation", True, {
                "present": False, "status": "not applicable; optional state.json absent",
            })
            self.limitation("Optional state.json was absent, so no checkpoint identity or artifact hashes were available to verify.")
            return
        state = self.get("state.json")
        if state is None:
            self.add("state_checkpoint_validation", False, {"error": "state.json is present but unreadable"})
            return
        case = self.get("case") or {}
        expected_case_id = case.get("case_id") if case.get("case_id") is not None else case.get("id")
        identity_failures = []
        identity_checked = 0
        records = [("state", 0, state)] + self.checkpoint_records(state)
        if isinstance(state.get("case"), dict):
            records.append(("state.case", 0, state["case"]))
        for source, index, record in records:
            if record.get("case_id") is not None:
                identity_checked += 1
                if record.get("case_id") != expected_case_id:
                    identity_failures.append({"record": source, "index": index,
                                              "recorded": record.get("case_id"), "expected": expected_case_id})
        candidates = self.fingerprint_candidates()
        fingerprint_failures = []
        fingerprints_checked = 0
        for source, index, record in records:
            for field, recorded in self.fingerprint_values(record):
                fingerprints_checked += 1
                normalized = recorded.strip().lower()
                if normalized.startswith("sha256:"):
                    normalized = normalized.split(":", 1)[1].strip()
                if not re.fullmatch(r"[0-9a-f]{8,64}", normalized):
                    fingerprint_failures.append({"record": source, "index": index, "field": field,
                                                 "recorded": recorded, "error": "unsupported fingerprint encoding"})
                    continue
                matched_by = [name for name, digest in candidates.items() if digest.startswith(normalized)]
                if not matched_by:
                    fingerprint_failures.append({"record": source, "index": index, "field": field,
                                                 "recorded": recorded, "candidate_algorithms": candidates})
        artifact_failures = []
        artifacts_checked = 0
        for source, index, record in self.checkpoint_records(state):
            for artifact in self.checkpoint_artifacts(record):
                path = artifact.get("path") or artifact.get("artifact_path") or artifact.get("relative_path")
                digest = artifact.get("sha256") or artifact.get("hash") or artifact.get("digest")
                artifacts_checked += 1
                rel, absolute, error = safe_output_file(self.output_dir, path)
                if error:
                    artifact_failures.append({"record": source, "index": index, "path": path, "error": error})
                    continue
                if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
                    artifact_failures.append({"record": source, "index": index, "path": rel,
                                              "error": "missing/invalid checkpoint SHA256"})
                    continue
                try:
                    actual = sha256_file(absolute)
                    if actual.lower() != digest.lower():
                        artifact_failures.append({"record": source, "index": index, "path": rel,
                                                  "recorded": digest, "actual": actual})
                except Exception as exc:
                    artifact_failures.append({"record": source, "index": index, "path": rel,
                                              "error": "%s: %s" % (type(exc).__name__, exc)})
        self.counts["state_case_ids_checked"] = identity_checked
        self.counts["state_plan_fingerprints_checked"] = fingerprints_checked
        self.counts["state_artifact_hashes_checked"] = artifacts_checked
        if artifacts_checked == 0:
            self.limitation("state.json contained no recognized checkpoint artifact-hash records.")
        if fingerprints_checked == 0:
            self.limitation("state.json contained no recognized plan fingerprint field.")
        ok = not identity_failures and not fingerprint_failures and not artifact_failures
        self.add("state_checkpoint_validation", ok, {
            "present": True, "case_ids_checked": identity_checked,
            "plan_fingerprints_checked": fingerprints_checked,
            "recognized_fingerprint_algorithms": candidates,
            "artifact_hashes_checked": artifacts_checked,
            "case_id_failures": identity_failures,
            "plan_fingerprint_failures": fingerprint_failures,
            "artifact_hash_failures": artifact_failures,
        })

    def run(self):
        self.load_inputs()
        stages = (
            self.check_identity_and_contract,
            self.check_status_and_quality,
            self.check_manifest,
            self.check_cleaned_data,
            self.check_figures,
            self.check_numeric_results,
            self.check_report,
            self.check_state,
        )
        for stage in stages:
            try:
                stage()
            except Exception as exc:
                self.add("internal:%s" % stage.__name__, False, {
                    "error": "%s: %s" % (type(exc).__name__, exc),
                    "traceback": traceback.format_exc(limit=8),
                    "note": "verifier stage error is a failed check, never a fabricated pass",
                })
        self.limitation("Raw source datasets were not re-read; source hashes and scientific appropriateness of the analysis plan were not independently judged.")
        self.limitation("Numerical recomputation covers descriptive/group/correlation/OLS analyses backed by cleaned CSV files; SQL query semantics are not recomputed.")
        self.limitation("Figure verification covers paths, bytes/SHA256, straightforward CSV n identities and report links; it does not assess rendered visual quality or scientific encoding choices.")
        all_pass = bool(self.checks) and all(check["ok"] for check in self.checks) and not self.unreadable_inputs
        counts = dict(sorted(self.counts.items()))
        counts["checks_total"] = len(self.checks)
        counts["checks_passed"] = sum(1 for check in self.checks if check["ok"])
        counts["checks_failed"] = len(self.checks) - counts["checks_passed"]
        return {
            "schema_version": "1.0",
            "verifier": "scripts/verify_outputs.py",
            "verifier_version": VERSION,
            "generated_at_utc": utc_now(),
            "case_path": self.case_path,
            "output_dir": self.output_dir,
            "case_id": (self.get("case") or {}).get("case_id", (self.get("case") or {}).get("id")),
            "all_pass": all_pass,
            "exit_code": 2 if self.unreadable_inputs else (0 if all_pass else 1),
            "checks": self.checks,
            "counts": counts,
            "limitations": self.limitations,
            "unreadable_inputs": self.unreadable_inputs,
            "independence": "No analyzer/finalizer module was imported; statistics were recomputed with pandas/numpy/scipy from serialized cleaned CSV artifacts.",
            "official_score": None,
        }


def write_report(path, report):
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    temporary = os.path.abspath(path) + ".tmp"
    with open(temporary, "w", encoding="utf-8") as fh:
        json.dump(jsonable(report), fh, ensure_ascii=False, indent=2, allow_nan=False)
        fh.write("\n")
    os.replace(temporary, path)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--case", required=True, help="path to the original case.json")
    parser.add_argument("--output-dir", required=True, help="analysis output directory")
    parser.add_argument("--report", default=None,
                        help="verification JSON path (default: OUTPUT/verification.json)")
    args = parser.parse_args(argv)
    report_path = args.report or os.path.join(args.output_dir, "verification.json")
    verifier = Verifier(args.case, args.output_dir)
    try:
        report = verifier.run()
    except Exception as exc:
        report = {
            "schema_version": "1.0", "verifier": "scripts/verify_outputs.py",
            "verifier_version": VERSION, "generated_at_utc": utc_now(),
            "all_pass": False, "exit_code": 1,
            "checks": [{"id": "internal:top_level", "ok": False,
                        "details": {"error": "%s: %s" % (type(exc).__name__, exc),
                                    "traceback": traceback.format_exc(limit=12)}}],
            "counts": {"checks_total": 1, "checks_passed": 0, "checks_failed": 1},
            "limitations": ["Verifier terminated unexpectedly; no unexecuted check is claimed as passing."],
            "unreadable_inputs": [], "official_score": None,
        }
    try:
        report["report_path"] = os.path.abspath(report_path)
        write_report(report_path, report)
    except Exception as exc:
        print("verify_outputs.py: could not write report %s: %s: %s" %
              (report_path, type(exc).__name__, exc), file=sys.stderr)
        return 2
    exit_code = int(report.get("exit_code", 1))
    print("verify_outputs.py: all_pass=%s checks=%d failed=%d unreadable_inputs=%d report=%s exit=%d" % (
        report.get("all_pass"), report.get("counts", {}).get("checks_total", 0),
        report.get("counts", {}).get("checks_failed", 0), len(report.get("unreadable_inputs") or []),
        os.path.abspath(report_path), exit_code))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
