#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""analyze_case.py -- core analysis engine for multistep scientific data analysis.

Usage
-----
    python3 scripts/analyze_case.py \
        --case /input/case.json \
        --input-dir /input \
        --output-dir /app/output \
        --work-dir /app/work \
        [--plan plan.json | --auto-plan] [--inspect-only] [--seed 0]

Exit codes
----------
0  full success (every requested analysis/figure ok, quality checks all pass)
1  partial analysis (some dataset/cleaning/analysis/figure step failed or a
   quality check failed; outputs and honest error records were still written)
2  fatal input error (case.json unreadable/invalid, explicit plan unreadable,
   no readable data files, or every requested dataset failed to load)

Pipeline
--------
1. Read case.json (preserve case_id + full output_contract in case_snapshot.json).
2. Discover data files under --input-dir (CSV/TSV/JSON/XLSX/SQLite) and build
   input_inventory.json (relative path, sha256, bytes, rows, cols, sheets/tables).
3. Load an explicit plan (--plan, or case["analysis_plan"], or plan.json /
   analysis_plan.json in --input-dir) or build a deterministic auto plan.
   --inspect-only stops after input_inventory.json + data_profile.json.
4. Load datasets with honest type inference / missing-token handling, then clean
   each dataset with full step-by-step row accounting (filters -> deduplicate ->
   missing -> outliers); removed rows are saved to evidence CSVs.
5. Run analyses (descriptive, group_compare, correlation, regression, sql),
   saving every failed step with required/measured/error.
6. Draw figures with matplotlib Agg (histogram/box/bar/scatter/line), saving
   SVG + PNG + the underlying plotted-data CSV.
7. Write analysis_results.json, cleaning_log.json, data_profile.json,
   quality_checks.json, report.md/report.html, environment.json, run.log,
   code copies, and artifact_manifest.json.
8. Call finalize_result.py to write result.json with case_id + verbatim
   output_contract, promoting every contract key to existing relative paths.

analysis_plan.json schema (all keys optional except analyses/plots may be empty)
------------------------------------------------------------------------------
{
  "schema_version": "1.0",
  "plan_id": "custom-plan",
  "plan_origin": "explicit",
  "notes": "free text",
  "datasets": [
    {"id": "main", "path": "data.csv", "format": "csv|tsv|json|xlsx|sqlite",
     "table": null, "sheet": null, "encoding": null, "delimiter": null}
  ],
  "cleaning": {
    "deduplicate": true,
    "missing": {"mode": "none|report|drop_rows|median|mean|mode",
                "columns": [], "max_fraction": 1.0},
    "outliers": {"method": "iqr|zscore|none", "action": "flag|remove|winsorize",
                 "factor": 1.5, "columns": []},
    "filters": [{"column": "age", "op": ">=|>|<=|<|==|!=|in|not_in|contains|between|isnull|notnull",
                 "value": 18}],
    "rename": {"new_name": "old_name"},
    "coerce_numeric": true
  },
  "analyses": [
    {"id": "desc", "type": "descriptive", "dataset": "main", "columns": ["x", "y"]},
    {"id": "grp", "type": "group_compare", "dataset": "main", "value": "x", "group": "species"},
    {"id": "corr", "type": "correlation", "dataset": "main", "columns": ["x", "y"],
     "method": "pearson|spearman|both"},
    {"id": "reg", "type": "regression", "dataset": "main", "response": "y",
     "predictors": ["x1", "x2"], "categorical": ["group"]},
    {"id": "sql1", "type": "sql", "dataset": "main",
     "query": "SELECT ... WHERE a = ?", "params": [1], "max_rows": 5000,
     "max_preview_rows": 20}
  ],
  "plots": [
    {"id": "fig1", "type": "histogram|box|bar|scatter|line", "dataset": "main",
     "x": "x", "y": null, "group": null, "bins": 20,
     "agg": "mean|median|sum|count", "error": "none|sd|sem|ci95",
     "title": "optional"}
  ]
}

Defaults for explicit plans: deduplicate=false (auto plan sets true), missing
mode="report", outliers={iqr, flag, factor 1.5}, filters=[], rename={},
coerce_numeric=true.  Auto plans are always labelled plan_origin="auto" and
every auto analysis/plot carries "auto": true and an exploratory note.

Only read-only SQL is allowed: statements starting with SELECT, WITH, PRAGMA or
EXPLAIN on a connection opened with SQLite URI mode=ro; DML/DDL/ATTACH and
multi-statement queries are rejected before execution.
"""
from __future__ import annotations

import argparse
import copy
import csv
import datetime
import hashlib
import io
import itertools
import json
import math
import os
import platform
import random
import re
import shutil
import sqlite3
import sys
import time
import traceback
import urllib.parse
import warnings
import xml.etree.ElementTree as ET

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)
import finalize_result as FR  # noqa: E402
import pipeline_state as PS  # noqa: E402

VERSION = "2.0.0"
ALPHA = 0.05
DATA_EXTS = (".csv", ".tsv", ".json", ".xlsx", ".xlsm", ".db", ".sqlite", ".sqlite3")
EXCLUDE_FILES = {
    "case.json", "task.md", "plan.json", "analysis_plan.json", "result.json",
    "input_inventory.json", "data_profile.json", "cleaning_log.json",
    "analysis_results.json", "quality_checks.json", "artifact_manifest.json",
    "environment.json", "run.log", "report.md", "report.html", "case_snapshot.json",
    "state.json", "verification.json",
    "requirements.txt", "SKILL.md", "README.md", "SUBMISSION.md", "GITHUB_URL.txt",
}
CORE_ARTIFACTS = [
    "input_inventory.json", "analysis_plan.json", "data_profile.json",
    "cleaning_log.json", "analysis_results.json", "environment.json",
    "run.log", "report.md",
]
MISSING_TOKENS = {
    "", "na", "n/a", "nan", "null", "none", "?", "#n/a", "<na>", "n.a.", "nil",
}
MAX_DATASET_ROWS = 200000
MAX_SQL_ROWS = 5000
PALETTE = ["#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd",
           "#8c564b", "#e377c2", "#7f7f7f", "#bcbd22", "#17becf"]

_MPL = None


# ===========================================================================
# generic helpers
# ===========================================================================
def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()


def slugify(text, fallback="item"):
    s = re.sub(r"[^A-Za-z0-9]+", "_", str(text)).strip("_").lower()
    if not s:
        s = fallback
    if s[0].isdigit():
        s = "d_" + s
    return s[:60]


def unique_name(base, used):
    name = base
    i = 2
    while name in used:
        name = "%s_%d" % (base, i)
        i += 1
    used.add(name)
    return name


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def is_missing_token(v):
    if v is None:
        return True
    if isinstance(v, str):
        return v.strip().lower() in MISSING_TOKENS
    return False


def parse_number(v):
    """Parse a finite float or return None (never invent a value)."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        f = float(v)
        if math.isnan(f) or math.isinf(f):
            return None
        return f
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return None
        try:
            f = float(s)
        except ValueError:
            return None
        if math.isnan(f) or math.isinf(f):
            return None
        return f
    return None


def format_cell(v):
    """Deterministic string rendering of a non-missing cell value."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return ""
        if v == int(v) and abs(v) < 1e15:
            return str(int(v))
        return repr(v)
    if isinstance(v, int):
        return str(v)
    return str(v)


def fmt_num(x, sig=6):
    """Format a number for report text; also used by traceability checks."""
    if x is None:
        return "NA"
    if isinstance(x, bool):
        return str(x)
    if isinstance(x, int):
        return str(x)
    if isinstance(x, float):
        if math.isnan(x) or math.isinf(x):
            return "NA"
        if x == int(x) and abs(x) < 1e15:
            return str(int(x))
        return ("{:." + str(sig) + "g}").format(x)
    return str(x)


def clean_float(x):
    if x is None:
        return None
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    if math.isnan(f) or math.isinf(f):
        return None
    return f


def clean_p(p):
    if p is None:
        return None
    f = clean_float(p)
    if f is None:
        return None
    if -1e-9 <= f < 0:
        f = 0.0
    if 1 < f <= 1 + 1e-9:
        f = 1.0
    if f < 0 or f > 1:
        return None
    return f


def date_like(v):
    if not isinstance(v, str):
        return False
    s = v.strip()
    return bool(re.match(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}([ T]\d{2}:\d{2}(:\d{2})?)?$", s)
                or re.match(r"^\d{1,2}/\d{1,2}/\d{4}$", s))


def id_like(name):
    low = str(name).lower().strip()
    if re.match(r"^(row_?id|id|index|idx|unnamed.*|no\.?|nr|编号|序号|sample_?id|record_?id)$", low):
        return True
    if re.match(r"^.*_id$", low) or low.endswith("编号"):
        return True
    return False


class StepError(Exception):
    def __init__(self, required, measured, error):
        super().__init__(error)
        self.info = {"required": str(required), "measured": str(measured), "error": str(error)}


class RunLogger:
    def __init__(self):
        self.lines = []
        self.replacements = []

    def add_replacements(self, mapping):
        for k, v in mapping.items():
            if k:
                self.replacements.append((os.path.abspath(k), v))
                self.replacements.append((k, v))
        self.replacements.sort(key=lambda kv: -len(kv[0]))

    def scrub(self, text):
        s = str(text)
        for k, v in self.replacements:
            if k:
                s = s.replace(k, v)
        return s

    def log(self, level, msg):
        self.lines.append("%s [%s] %s" % (utc_now(), level.upper(), self.scrub(msg)))

    def text(self):
        return "\n".join(self.lines) + "\n"

    def write(self, path):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(self.text())


# ===========================================================================
# CSV / JSON / XLSX / SQLite readers (raw string/object tables)
# ===========================================================================
def decode_bytes(raw):
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk", "latin-1"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", errors="replace"), "latin-1-replace"


def detect_delimiter(text, default=","):
    lines = [ln for ln in text.splitlines() if ln.strip()][:25]
    if not lines:
        return default
    sample = "\n".join(lines)
    try:
        d = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
        if d in ",;\t|":
            return d
    except Exception:  # noqa: BLE001
        pass
    counts = {d: sum(ln.count(d) for ln in lines) for d in [",", ";", "\t", "|"]}
    best = max(counts, key=lambda d: (counts[d], -list(",;\t|").index(d)))
    return best if counts[best] > 0 else default


def normalize_header(cells):
    header = []
    used = set()
    for i, c in enumerate(cells):
        name = "" if c is None else str(c).strip()
        if not name:
            name = "column_%d" % (i + 1)
        name = unique_name(name, used)
        header.append(name)
    return header


def clean_raw_value(v, from_text=True):
    if v is None:
        return None
    if isinstance(v, str):
        s = v.strip()
        if s == "" or s.lower() in MISSING_TOKENS:
            return None
        return s
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (datetime.datetime, datetime.date, datetime.time)):
        return v.isoformat()
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return None
        return v
    if isinstance(v, (int,)):
        return v
    if isinstance(v, bytes):
        return "0x" + v.hex()
    return str(v)


def read_csv_table(path, encoding=None, delimiter=None, fmt="csv"):
    with open(path, "rb") as fh:
        raw = fh.read()
    text, enc = decode_bytes(raw) if not encoding else (raw.decode(encoding), encoding)
    delim = delimiter or ("\t" if fmt == "tsv" else None) or detect_delimiter(text)
    warnings = []
    if enc == "latin-1":
        warnings.append("no utf-8/gb18030 decode succeeded; fell back to latin-1 (characters may be misinterpreted)")
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim)
    rows_raw = list(reader)
    if not rows_raw:
        return {"columns": [], "rows": [], "encoding": enc, "delimiter": delim,
                "warnings": ["file is empty"], "meta": {"blank_lines": 0}}
    header_cells = rows_raw[0]
    header = normalize_header(header_cells)
    data_rows = rows_raw[1:]
    n_header = len(header)
    n_blank = 0
    records = []
    for i, r in enumerate(data_rows, start=2):
        if len(r) == 0:
            n_blank += 1
            records.append({c: None for c in header})
            continue
        if len(r) > n_header:
            extra = len(r) - n_header
            if len(warnings) < 5:
                warnings.append("row %d has %d extra field(s); added extra column(s)" % (i, extra))
            for j in range(n_header, len(r)):
                header.append(unique_name("extra_column_%d" % (j + 1), set(header)))
            n_header = len(header)
        rec = {}
        for j, col in enumerate(header):
            val = r[j] if j < len(r) else None
            rec[col] = clean_raw_value(val)
        records.append(rec)
    return {"columns": header, "rows": records, "encoding": enc, "delimiter": delim,
            "warnings": warnings, "meta": {"blank_lines": n_blank}}


def read_json_table(path, table=None):
    with open(path, "r", encoding="utf-8") as fh:
        obj = json.load(fh)
    notes = []
    if isinstance(obj, list):
        if not obj:
            return {"columns": [], "rows": [], "tables": [], "warnings": ["empty JSON list"], "meta": {}}
        if all(isinstance(x, dict) for x in obj):
            cols = []
            for rec in obj:
                for k in rec.keys():
                    if k not in cols:
                        cols.append(str(k))
            rows = []
            for rec in obj:
                rows.append({c: _json_cell(rec.get(c)) for c in cols})
            return {"columns": cols, "rows": rows, "tables": [], "warnings": notes, "meta": {}}
        if all(isinstance(x, list) for x in obj) and all(isinstance(x, str) for x in obj[0]):
            cols = normalize_header(obj[0])
            rows = []
            for r in obj[1:]:
                rows.append({cols[j]: (_json_cell(r[j]) if j < len(r) else None) for j in range(len(cols))})
            return {"columns": cols, "rows": rows, "tables": [], "warnings": notes, "meta": {}}
        raise ValueError("unsupported JSON list shape (expected list of objects)")
    if isinstance(obj, dict):
        cands = [(k, v) for k, v in obj.items()
                 if isinstance(v, list) and v and all(isinstance(x, dict) for x in v)]
        if cands:
            keys = [k for k, _ in cands]
            key = table if table in keys else keys[0]
            if table and table not in keys:
                raise ValueError("JSON table %r not found; available: %s" % (table, keys))
            records = obj[key]
            cols = []
            for rec in records:
                for k in rec.keys():
                    if k not in cols:
                        cols.append(str(k))
            rows = [{c: _json_cell(rec.get(c)) for c in cols} for rec in records]
            return {"columns": cols, "rows": rows, "tables": keys, "warnings": notes, "meta": {}}
        list_vals = [(k, v) for k, v in obj.items() if isinstance(v, list)]
        if list_vals and all(isinstance(v, list) for _, v in list_vals):
            lens = {len(v) for _, v in list_vals}
            if len(lens) == 1:
                cols = [str(k) for k, _ in list_vals]
                n = lens.pop()
                rows = [{cols[i]: _json_cell(list_vals[i][1][row]) for i in range(len(cols))} for row in range(n)]
                return {"columns": cols, "rows": rows, "tables": [], "warnings": notes, "meta": {}}
        cols = [str(k) for k in obj.keys()]
        rows = [{c: _json_cell(obj.get(c)) for c in cols}]
        return {"columns": cols, "rows": rows, "tables": [], "warnings": ["JSON object treated as a single record"],
                "meta": {}}
    raise ValueError("unsupported JSON top-level type: %s" % type(obj).__name__)


def _json_cell(v):
    if v is None:
        return None
    if isinstance(v, (str, int, float, bool)):
        return clean_raw_value(v)
    return json.dumps(v, ensure_ascii=False, sort_keys=True)


def read_xlsx_table(path, sheet=None):
    import openpyxl

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        names = list(wb.sheetnames)
        chosen = sheet or names[0]
        if chosen not in names:
            raise ValueError("sheet %r not found; available: %s" % (chosen, names))
        ws = wb[chosen]
        raw_rows = []
        for row in ws.iter_rows(values_only=True):
            raw_rows.append([clean_raw_value(v) for v in row])
    finally:
        wb.close()
    # drop leading fully-empty rows
    while raw_rows and all(v is None for v in raw_rows[0]):
        raw_rows.pop(0)
    if not raw_rows:
        return {"columns": [], "rows": [], "sheets": names, "warnings": ["sheet is empty"], "meta": {}}
    # trim trailing empty columns from header
    header_cells = list(raw_rows[0])
    while header_cells and header_cells[-1] is None:
        header_cells.pop()
    header = normalize_header(header_cells)
    rows = []
    for r in raw_rows[1:]:
        rec = {c: (r[j] if j < len(r) else None) for j, c in enumerate(header)}
        rows.append(rec)
    return {"columns": header, "rows": rows, "sheets": names, "warnings": [], "meta": {}}


def sqlite_connect_ro(path):
    uri = "file:%s?mode=ro" % urllib.parse.quote(os.path.abspath(path))
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    try:
        conn.execute("PRAGMA query_only = ON")
    except Exception:  # noqa: BLE001
        pass
    return conn


def sqlite_list_tables(path):
    conn = sqlite_connect_ro(path)
    try:
        tables = []
        cur = conn.execute(
            "SELECT name, type FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY name")
        names = cur.fetchall()
        for name, typ in names:
            escaped = str(name).replace('"', '""')
            try:
                cols = [r[1] for r in conn.execute('PRAGMA table_info("%s")' % escaped).fetchall()]
            except Exception:  # noqa: BLE001
                cols = []
            try:
                cnt = conn.execute('SELECT COUNT(*) FROM "%s"' % escaped).fetchone()[0]
            except Exception:  # noqa: BLE001
                cnt = None
            schema = None
            try:
                row = conn.execute("SELECT sql FROM sqlite_master WHERE name = ?", (name,)).fetchone()
                schema = row[0] if row else None
            except Exception:  # noqa: BLE001
                pass
            tables.append({"name": str(name), "type": str(typ), "rows": cnt, "columns": cols, "schema": schema})
        return tables
    finally:
        conn.close()


def read_sqlite_table(path, table=None):
    conn = sqlite_connect_ro(path)
    try:
        names = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()]
        if not names:
            return {"columns": [], "rows": [], "tables": [], "warnings": ["database has no tables"], "meta": {}}
        if table:
            if table not in names:
                raise ValueError("table %r not found; available: %s" % (table, names))
            chosen = table
        else:
            chosen = names[0]
        escaped = chosen.replace('"', '""')
        cur = conn.execute('SELECT * FROM "%s"' % escaped)
        columns = [d[0] for d in cur.description] if cur.description else []
        rows = []
        truncated = False
        fetched = 0
        while True:
            chunk = cur.fetchmany(5000)
            if not chunk:
                break
            for rec in chunk:
                fetched += 1
                if fetched > MAX_DATASET_ROWS:
                    truncated = True
                    break
                rows.append({columns[j]: clean_raw_value(rec[j]) for j in range(len(columns))})
            if truncated:
                break
        warns = []
        if truncated:
            warns.append("table exceeds %d rows; dataset truncated at %d rows" % (MAX_DATASET_ROWS, MAX_DATASET_ROWS))
        return {"columns": columns, "rows": rows, "tables": names, "warnings": warns,
                "meta": {"table": chosen, "truncated": truncated}}
    finally:
        conn.close()


# ===========================================================================
# type inference and dataset construction
# ===========================================================================
def infer_columns(columns, rows):
    """Infer honest column types and build a pandas DataFrame.

    Rules:
      numeric   : >=80% of non-missing cells parse as finite float; unparseable
                  cells are counted in column_meta and become NaN when coerced
                  (recorded in the cleaning log).
      id        : identifier-like names are kept as strings (no false numeric).
      date      : all non-missing values match ISO/slash date patterns.
      categorical: everything else.
      unknown   : all cells missing.
    """
    import numpy as np
    import pandas as pd

    col_types = {}
    col_meta = {}
    data = {}
    n = len(rows)
    for col in columns:
        vals = [r.get(col) for r in rows]
        non_missing = [v for v in vals if v is not None]
        n_non = len(non_missing)
        num_ok = 0
        bad_examples = []
        for v in non_missing:
            if parse_number(v) is not None:
                num_ok += 1
            elif len(bad_examples) < 5:
                bad_examples.append(str(v)[:80])
        if n_non == 0:
            ctype = "unknown"
        elif id_like(col):
            ctype = "id"
        elif num_ok == n_non:
            ctype = "numeric"
        elif num_ok >= 0.8 * n_non:
            ctype = "numeric"
        elif all(date_like(v) for v in non_missing):
            ctype = "date"
        else:
            ctype = "categorical"
        col_types[col] = ctype
        n_unique = len(set(format_cell(v) for v in non_missing))
        non_numeric_count = (n_non - num_ok) if ctype == "numeric" else 0
        col_meta[col] = {
            "name": col,
            "inferred_type": ctype,
            "n_total": n,
            "non_missing": n_non,
            "missing": n - n_non,
            "missing_fraction": (float(n - n_non) / n) if n else None,
            "unique": n_unique,
            "numeric_parse_ok": num_ok,
            "non_numeric_count": non_numeric_count,
            "non_numeric_examples": bad_examples if ctype == "numeric" else [],
        }
        if ctype == "numeric":
            arr = np.array([np.nan if parse_number(v) is None else parse_number(v) for v in vals], dtype="float64")
            data[col] = pd.Series(arr, dtype="float64")
        else:
            data[col] = pd.Series(
                [None if v is None else format_cell(v) for v in vals], dtype="object")
    if columns:
        df = pd.DataFrame(data)
    else:
        df = pd.DataFrame()
    return df, col_types, col_meta


def build_dataset(ds_id, rel_path, abs_path, fmt, raw_table, sha, size, spec):
    """Build the internal dataset dict from a raw table."""
    columns = raw_table["columns"]
    rows = raw_table["rows"]
    warnings = list(raw_table.get("warnings", []))
    df, col_types, col_meta = infer_columns(columns, rows)
    return {
        "id": ds_id,
        "path": rel_path,
        "abs_path": abs_path,
        "format": fmt,
        "table": raw_table.get("meta", {}).get("table") or spec.get("table"),
        "sheet": spec.get("sheet") or spec.get("table"),
        "encoding": raw_table.get("encoding"),
        "delimiter": raw_table.get("delimiter"),
        "sha256": sha,
        "bytes": size,
        "source": "<input_dir>/" + rel_path,
        "raw_rows": int(len(rows)),
        "raw_cols": int(len(columns)),
        "columns": list(columns),
        "column_types": col_types,
        "column_meta": col_meta,
        "df": df,
        "warnings": warnings,
        "errors": [],
        "tables": raw_table.get("tables", []),
        "sheets": raw_table.get("sheets", []),
    }


def load_dataset(spec, input_dir, inventory_by_path, logger):
    """Load one dataset from a plan spec; raises StepError on failure."""
    ds_id = str(spec.get("id") or "dataset")
    rel = spec.get("path") or spec.get("file") or spec.get("filename")
    if not rel:
        raise StepError("dataset spec with 'path'", "path missing in spec: %s" % spec,
                        "dataset '%s' has no path" % ds_id)
    rel = str(rel).replace("\\", "/")
    rel = re.sub(r"^\./", "", rel)
    real_input = os.path.realpath(input_dir)
    abs_path = os.path.realpath(os.path.join(input_dir, rel))
    try:
        inside = os.path.commonpath([real_input, abs_path]) == real_input
    except ValueError:
        inside = False
    if not inside:
        raise StepError("dataset path inside input-dir",
                        "resolved path escapes input-dir: %s" % rel,
                        "dataset path must stay inside input-dir")
    if not os.path.isfile(abs_path):
        raise StepError("dataset file '%s' under input-dir" % rel,
                        "file not found (inventory has %d file(s))" % len(inventory_by_path),
                        "dataset file not found: %s" % rel)
    rel = os.path.relpath(abs_path, real_input).replace(os.sep, "/")
    inv = inventory_by_path.get(rel)
    if inv:
        fmt = spec.get("format") or inv.get("format")
        sha, size = inv.get("sha256"), inv.get("bytes")
    else:
        ext = os.path.splitext(rel)[1].lower()
        fmt = spec.get("format") or {".csv": "csv", ".tsv": "tsv", ".json": "json",
                                     ".xlsx": "xlsx", ".xlsm": "xlsx", ".db": "sqlite",
                                     ".sqlite": "sqlite", ".sqlite3": "sqlite"}.get(ext)
        sha, size = sha256_file(abs_path), os.path.getsize(abs_path)
    fmt = (fmt or "").lower()
    if fmt not in ("csv", "tsv", "json", "xlsx", "sqlite"):
        raise StepError("supported format (csv/tsv/json/xlsx/sqlite)", "format=%r" % fmt,
                        "unsupported dataset format: %r" % fmt)
    try:
        if fmt in ("csv", "tsv"):
            raw = read_csv_table(abs_path, encoding=spec.get("encoding"),
                                 delimiter=spec.get("delimiter"), fmt=fmt)
        elif fmt == "json":
            raw = read_json_table(abs_path, table=spec.get("table"))
        elif fmt == "xlsx":
            raw = read_xlsx_table(abs_path, sheet=spec.get("sheet") or spec.get("table"))
        else:
            raw = read_sqlite_table(abs_path, table=spec.get("table"))
    except Exception as exc:  # noqa: BLE001
        raise StepError("readable %s dataset '%s'" % (fmt, rel),
                        "%s: %s" % (type(exc).__name__, exc),
                        "failed to read dataset %s: %s" % (rel, exc))
    ds = build_dataset(ds_id, rel, abs_path, fmt, raw, sha, size, spec)
    if not ds["columns"]:
        ds["warnings"].append("dataset has no columns (empty table)")
    logger.log("INFO", "loaded dataset id=%s path=%s format=%s rows=%d cols=%d" % (
        ds_id, rel, fmt, ds["raw_rows"], ds["raw_cols"]))
    return ds


# ===========================================================================
# input discovery & inventory
# ===========================================================================
def probe_csv(path, fmt="csv"):
    with open(path, "rb") as fh:
        raw = fh.read()
    text, enc = decode_bytes(raw)
    delim = "\t" if fmt == "tsv" else detect_delimiter(text)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim)
    header = None
    n_data = 0
    max_fields = 0
    blank = 0
    for i, row in enumerate(reader):
        if i == 0:
            header = row
            continue
        n_data += 1
        if len(row) == 0:
            blank += 1
        max_fields = max(max_fields, len(row))
    cols = len(header) if header else 0
    if max_fields > cols:
        cols = max_fields
    return {"rows": n_data, "cols": cols, "encoding": enc, "delimiter": delim,
            "blank_lines": blank, "notes": "header detected" if header is not None else "no header row"}


def probe_json(path):
    raw = read_json_table(path)
    return {"rows": len(raw["rows"]), "cols": len(raw["columns"]),
            "tables": raw.get("tables", []), "columns": raw["columns"]}


def probe_xlsx(path):
    import openpyxl

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        sheets = []
        for name in wb.sheetnames:
            ws = wb[name]
            n_rows = 0
            header_cols = 0
            seen_header = False
            for row in ws.iter_rows(values_only=True):
                if not seen_header:
                    if all(v is None for v in row):
                        continue
                    seen_header = True
                    header_cols = len([v for v in row if v is not None or True])
                    while header_cols > 0 and row[header_cols - 1] is None:
                        header_cols -= 1
                    continue
                n_rows += 1
            sheets.append({"name": name, "rows": n_rows, "cols": header_cols})
        if sheets:
            return {"rows": sheets[0]["rows"], "cols": sheets[0]["cols"], "sheets": sheets}
        return {"rows": 0, "cols": 0, "sheets": []}
    finally:
        wb.close()


def probe_sqlite(path):
    tables = sqlite_list_tables(path)
    first = tables[0] if tables else {}
    return {"rows": first.get("rows") or 0, "cols": len(first.get("columns") or []),
            "tables": tables}


def probe_file(abs_path, rel, fmt):
    entry = {"path": rel, "format": fmt}
    try:
        entry["sha256"] = sha256_file(abs_path)
        entry["bytes"] = os.path.getsize(abs_path)
    except Exception as exc:  # noqa: BLE001
        entry.update({"status": "error", "error": "hash/size failed: %s" % exc,
                      "sha256": None, "bytes": None})
        return entry
    try:
        if fmt in ("csv", "tsv"):
            info = probe_csv(abs_path, fmt)
        elif fmt == "json":
            info = probe_json(abs_path)
        elif fmt == "xlsx":
            info = probe_xlsx(abs_path)
        elif fmt == "sqlite":
            info = probe_sqlite(abs_path)
        else:
            raise ValueError("unsupported format: %s" % fmt)
        entry.update(info)
        entry["status"] = "ok"
        entry["error"] = None
    except Exception as exc:  # noqa: BLE001
        entry.update({"status": "error", "error": "%s: %s" % (type(exc).__name__, exc),
                      "rows": None, "cols": None})
    return entry


def default_sqlite_table(entry):
    """Deterministic default table choice: most rows, then name."""
    tables = [t for t in (entry.get("tables") or []) if isinstance(t, dict)]
    if not tables:
        return None
    best = max(tables, key=lambda t: (int(t.get("rows") or 0), str(t.get("name") or "")))
    return best.get("name")


def format_from_ext(rel):
    ext = os.path.splitext(rel)[1].lower()
    return {".csv": "csv", ".tsv": "tsv", ".json": "json", ".xlsx": "xlsx",
            ".xlsm": "xlsx", ".db": "sqlite", ".sqlite": "sqlite", ".sqlite3": "sqlite"}.get(ext)


def scan_case_references(obj, input_dir, case_abs, excluded_abs, skip_keys=("output_contract",)):
    """Find data-file references declared inside case.json (explicit paths)."""
    real_input = os.path.realpath(input_dir)
    found = []

    def consider(cand):
        if not isinstance(cand, str):
            return
        c = cand.strip().replace("\\", "/")
        if not c or not c.lower().endswith(DATA_EXTS):
            return
        c = re.sub(r"^\./", "", c)
        abs_p = os.path.realpath(os.path.join(input_dir, c))
        try:
            if os.path.commonpath([real_input, abs_p]) != real_input:
                return
        except ValueError:
            return
        if not os.path.isfile(abs_p) or abs_p in excluded_abs or abs_p == case_abs:
            return
        if os.path.basename(abs_p) in EXCLUDE_FILES:
            return
        rel = os.path.relpath(abs_p, real_input).replace(os.sep, "/")
        if rel not in found:
            found.append(rel)

    def walk(node, key=None):
        if "." in str(key or "") and str(key) in skip_keys:
            return
        if isinstance(node, dict):
            for k, v in node.items():
                if str(k) in skip_keys:
                    continue
                if str(k).lower() in ("path", "file", "filename", "data_file", "data_path") and isinstance(v, str):
                    consider(v)
                walk(v, k)
        elif isinstance(node, list):
            for v in node:
                walk(v, key)
        elif isinstance(node, str):
            consider(node)

    walk(obj)
    return found


def discover_inputs(input_dir, output_dir, work_dir, case_path, case, logger):
    """Walk input-dir, probe data files, return inventory dict + by-path map."""
    real_input = os.path.realpath(input_dir)
    case_abs = os.path.realpath(case_path) if case_path else None
    excluded_abs = set()
    for p in (output_dir, work_dir):
        if p:
            excluded_abs.add(os.path.realpath(p))
    skip_dirs = {"output", "work", "figures", "evidence", "__pycache__", ".git", "tmp", "code"}
    candidates = []
    if not os.path.isdir(input_dir):
        return {"files": [], "explicit_references": [], "errors": [
            {"step": "discover_inputs", "required": "readable input-dir", "measured": "not a directory",
             "error": "input directory does not exist: %s" % input_dir}]}, {}

    for root, dirs, names in os.walk(real_input):
        dirs[:] = sorted(d for d in dirs
                         if d not in skip_dirs and os.path.realpath(os.path.join(root, d)) not in excluded_abs)
        for name in sorted(names):
            abs_p = os.path.realpath(os.path.join(root, name))
            if abs_p in excluded_abs or abs_p == case_abs:
                continue
            if name in EXCLUDE_FILES or name.startswith("."):
                continue
            fmt = format_from_ext(name)
            if not fmt:
                continue
            rel = os.path.relpath(abs_p, real_input).replace(os.sep, "/")
            candidates.append((rel, abs_p, fmt))
    candidates.sort(key=lambda t: t[0])

    explicit = scan_case_references(case, input_dir, case_abs, excluded_abs) if case else []
    explicit_set = set(explicit)
    candidates.sort(key=lambda t: (0 if t[0] in explicit_set else 1, t[0]))

    files = []
    used_ids = set()
    inv_by_path = {}
    explicit_hit = []
    for rel, abs_p, fmt in candidates:
        fid = unique_name(slugify(os.path.splitext(os.path.basename(rel))[0], "dataset"), used_ids)
        entry = probe_file(abs_p, rel, fmt)
        entry["id"] = fid
        entry["explicit_reference"] = rel in explicit_set
        if rel in explicit_set:
            explicit_hit.append(rel)
        files.append(entry)
        inv_by_path[rel] = entry
        logger.log("INFO", "inventory file=%s format=%s status=%s rows=%s cols=%s" % (
            rel, fmt, entry.get("status"), entry.get("rows"), entry.get("cols")))

    inventory = {
        "schema_version": "1.0",
        "case_id": case.get("case_id") if isinstance(case, dict) else None,
        "generated_by": "scripts/analyze_case.py",
        "analyzer_version": VERSION,
        "generated_at": utc_now(),
        "input_dir_label": "<input_dir>",
        "discovery_rules": {
            "extensions": list(DATA_EXTS),
            "excluded_names": sorted(EXCLUDE_FILES),
            "excluded_dirs": sorted(skip_dirs),
            "note": "files are addressed by path relative to --input-dir; absolute host paths are intentionally omitted",
        },
        "explicit_references": explicit,
        "explicit_references_found": explicit_hit,
        "explicit_references_missing": [e for e in explicit if e not in explicit_hit],
        "files": files,
        "file_count": len(files),
        "errors": [],
    }
    return inventory, inv_by_path


# ===========================================================================
# plans: explicit normalization + deterministic auto plan
# ===========================================================================
def _short_hash(obj):
    payload = json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:10]


def sanitize_id_list(items, prefix, used):
    out = []
    for i, item in enumerate(items):
        raw = item.get("id") if isinstance(item, dict) else None
        base = slugify(raw, "%s_%d" % (prefix, i + 1)) if raw else "%s_%d" % (prefix, i + 1)
        iid = unique_name(base, used)
        out.append(iid)
    return out


def normalize_explicit_plan(plan):
    if not isinstance(plan, dict):
        raise ValueError("plan must be a JSON object")
    p = copy.deepcopy(plan)
    p.setdefault("schema_version", "1.0")
    p.setdefault("plan_origin", "explicit")
    p.setdefault("plan_id", "explicit-plan")
    p.setdefault("notes", "")
    p["datasets"] = p.get("datasets") if isinstance(p.get("datasets"), list) else []
    cleaning = p.get("cleaning") if isinstance(p.get("cleaning"), dict) else {}
    c = {
        "deduplicate": bool(cleaning.get("deduplicate", False)),
        "missing": {"mode": "report", "columns": [], "max_fraction": 1.0},
        "outliers": {"method": "iqr", "action": "flag", "factor": 1.5, "columns": []},
        "filters": [],
        "rename": {},
        "coerce_numeric": True,
    }
    if isinstance(cleaning.get("missing"), dict):
        c["missing"].update(cleaning["missing"])
    if isinstance(cleaning.get("outliers"), dict):
        c["outliers"].update(cleaning["outliers"])
    if isinstance(cleaning.get("filters"), list):
        c["filters"] = cleaning["filters"]
    if isinstance(cleaning.get("rename"), dict):
        c["rename"] = cleaning["rename"]
    if "coerce_numeric" in cleaning:
        c["coerce_numeric"] = bool(cleaning["coerce_numeric"])
    p["cleaning"] = c
    p["analyses"] = p.get("analyses") if isinstance(p.get("analyses"), list) else []
    p["plots"] = p.get("plots") if isinstance(p.get("plots"), list) else []
    used_a, used_p, used_d = set(), set(), set()
    a_ids = sanitize_id_list(p["analyses"], "analysis", used_a)
    p_ids = sanitize_id_list(p["plots"], "figure", used_p)
    d_ids = sanitize_id_list(p["datasets"], "dataset", used_d)
    for item, iid in zip(p["analyses"], a_ids):
        if isinstance(item, dict):
            item["id"] = iid
            if item.get("type") is None:
                item["type"] = "unknown"
            item.setdefault("auto", False)
    for item, iid in zip(p["plots"], p_ids):
        if isinstance(item, dict):
            item["id"] = iid
            if item.get("type") is None:
                item["type"] = "unknown"
            item.setdefault("auto", False)
    for item, iid in zip(p["datasets"], d_ids):
        if isinstance(item, dict) and not item.get("id"):
            item["id"] = iid
    return p


def build_auto_plan(datasets_loaded):
    """Deterministic, bounded, exploratory auto plan from loaded dataset metadata."""
    first = datasets_loaded[0] if datasets_loaded else None
    specs = []
    for ds in datasets_loaded[:5]:
        specs.append({
            "id": ds["id"], "path": ds["path"], "format": ds["format"],
            "table": ds.get("table") or None, "sheet": ds.get("sheet") or None,
        })
    plan = {
        "schema_version": "1.0",
        "plan_origin": "auto",
        "plan_id": "auto-" + _short_hash([s["path"] for s in specs]),
        "notes": ("Auto-generated exploratory plan. Analyses, grouping variables, "
                  "targets and plot encodings are chosen by deterministic heuristics from "
                  "the data types and column names only; they are exploratory and not "
                  "confirmatory, not causal, and may not match the case's scientific intent. "
                  "No dataset-specific answers are hardcoded."),
        "datasets": specs,
        "cleaning": {
            "deduplicate": True,
            "missing": {"mode": "report", "columns": [], "max_fraction": 1.0},
            "outliers": {"method": "iqr", "action": "flag", "factor": 1.5, "columns": []},
            "filters": [],
            "rename": {},
            "coerce_numeric": True,
        },
        "analyses": [],
        "plots": [],
    }
    if first is None:
        return plan
    df, types = first["df"], first["column_types"]
    cols = list(df.columns)
    numeric = [c for c in cols if types.get(c) == "numeric" and not id_like(c)
               and int(df[c].nunique(dropna=True)) > 1]
    categorical = [c for c in cols if types.get(c) in ("categorical", "date") and not id_like(c)]
    pid = first["id"]
    n_rows = len(df)

    # 1) descriptive (bounded to 30 columns)
    desc_cols = [c for c in cols if not id_like(c)][:30]
    plan["analyses"].append({
        "id": "auto_descriptive", "type": "descriptive", "dataset": pid,
        "columns": desc_cols, "auto": True,
        "note": "auto-generated exploratory descriptive statistics",
    })

    # 2) correlation (max 8 numeric columns)
    if len(numeric) >= 2:
        plan["analyses"].append({
            "id": "auto_correlation", "type": "correlation", "dataset": pid,
            "columns": numeric[:8], "method": "pearson", "auto": True,
            "note": "auto-generated exploratory Pearson correlation (pairwise complete); Spearman also reported when method='both'",
        })

    # 3) group comparisons: categorical columns with 2..min(12, n//3) levels x up to 3 numeric (max 6)
    suitable_groups = []
    for c in categorical:
        try:
            nun = int(df[c].nunique(dropna=True))
        except Exception:  # noqa: BLE001
            nun = 0
        if 2 <= nun <= min(12, max(2, n_rows // 3)):
            suitable_groups.append(c)
    added = 0
    for g in suitable_groups:
        for v in numeric[:3]:
            if added >= 6:
                break
            plan["analyses"].append({
                "id": "auto_group_%s_by_%s" % (slugify(v), slugify(g)),
                "type": "group_compare", "dataset": pid, "value": v, "group": g,
                "auto": True,
                "note": "auto-generated exploratory group comparison; both parametric and rank-based tests reported",
            })
            added += 1
        if added >= 6:
            break

    # 4) regression heuristic
    target = None
    hints = ("strength", "target", "response", "outcome", "price", "score", "yield",
             "quality", "compressive", "mpg", "medv", "conc", "label")
    for c in numeric:
        lc = c.lower()
        if any(h in lc for h in hints) and "id" not in lc:
            target = c
            break
    if target is None and len(numeric) >= 2:
        target = numeric[-1]
    if target is not None:
        preds = [c for c in numeric if c != target][:6]
        if preds:
            plan["analyses"].append({
                "id": "auto_regression", "type": "regression", "dataset": pid,
                "response": target, "predictors": preds, "categorical": [],
                "auto": True,
                "note": "auto-generated exploratory OLS regression; associations are not causal",
            })

    # 5) plots (max 4)
    plots = []
    if numeric:
        plots.append({
            "id": "auto_hist_%s" % slugify(numeric[0]), "type": "histogram",
            "dataset": pid, "x": numeric[0], "bins": 20, "auto": True,
            "note": "auto-generated exploratory histogram",
        })
    if numeric and suitable_groups:
        plots.append({
            "id": "auto_box_%s_by_%s" % (slugify(numeric[0]), slugify(suitable_groups[0])),
            "type": "box", "dataset": pid, "x": numeric[0], "group": suitable_groups[0],
            "auto": True, "note": "auto-generated exploratory box plot",
        })
    if categorical:
        plots.append({
            "id": "auto_bar_count_%s" % slugify(categorical[0]), "type": "bar",
            "dataset": pid, "x": categorical[0], "agg": "count", "auto": True,
            "note": "auto-generated exploratory bar chart of category counts",
        })
    elif numeric and suitable_groups:
        plots.append({
            "id": "auto_bar_mean_%s_by_%s" % (slugify(numeric[0]), slugify(suitable_groups[0])),
            "type": "bar", "dataset": pid, "x": suitable_groups[0], "y": numeric[0],
            "agg": "mean", "error": "sem", "auto": True,
            "note": "auto-generated exploratory bar chart of group means +/- SEM",
        })
    if len(numeric) >= 2:
        sx, sy = numeric[0], numeric[1]
        if target in numeric and target != numeric[0]:
            sx, sy = numeric[0], target
        plots.append({
            "id": "auto_scatter_%s_vs_%s" % (slugify(sx), slugify(sy)), "type": "scatter",
            "dataset": pid, "x": sx, "y": sy, "auto": True,
            "note": "auto-generated exploratory scatter plot",
        })
    dates = [c for c in cols if types.get(c) == "date"]
    if dates and numeric and len(plots) < 5:
        plots.append({
            "id": "auto_line_%s_by_%s" % (slugify(numeric[0]), slugify(dates[0])), "type": "line",
            "dataset": pid, "x": dates[0], "y": numeric[0], "auto": True,
            "note": "auto-generated exploratory line chart (mean per x)",
        })
    plan["plots"] = plots[:4]
    return plan


def load_plan_file(path):
    with open(path, "r", encoding="utf-8") as fh:
        obj = json.load(fh)
    if not isinstance(obj, dict):
        raise ValueError("analysis plan must be a JSON object")
    return obj


# ===========================================================================
# cleaning with step-by-step row accounting
# ===========================================================================
def write_csv_rows(path, header, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        for r in rows:
            w.writerow([format_cell(v) for v in r])
    return path


def df_rows_for_csv(df, cols):
    out = []
    for _, row in df.iterrows():
        out.append([row[c] for c in cols])
    return out


def _filter_check(x, op, val, is_num):
    import pandas as pd

    if op in ("isnull", "is_null"):
        return bool(pd.isna(x))
    if op in ("notnull", "not_null"):
        return not bool(pd.isna(x))
    if x is None or (isinstance(x, float) and math.isnan(x)) or pd.isna(x):
        return False
    if op == "contains":
        return str(val) in format_cell(x)
    if op in ("in", "not_in"):
        vals = val if isinstance(val, list) else [val]
        if is_num:
            try:
                xv = float(x)
            except (TypeError, ValueError):
                return False
            hit = any(parse_number(v) is not None and float(xv) == parse_number(v) for v in vals)
        else:
            hit = format_cell(x) in {format_cell(v) for v in vals}
        return (not hit) if op == "not_in" else hit
    if op == "between":
        if not isinstance(val, (list, tuple)) or len(val) != 2:
            raise ValueError("between requires a two-element value list")
        if is_num:
            b0, b1 = parse_number(val[0]), parse_number(val[1])
            if b0 is None or b1 is None:
                raise ValueError("between bounds must be numeric for numeric column")
            xv = float(x)
        else:
            b0, b1 = str(val[0]), str(val[1])
            xv = format_cell(x)
        lo, hi = (b0, b1) if b0 <= b1 else (b1, b0)
        return lo <= xv <= hi
    if op in ("==", "!=", ">", ">=", "<", "<="):
        if is_num:
            a = float(x)
            b = parse_number(val)
            if b is None:
                raise ValueError("filter value must be numeric for numeric column")
        else:
            a = format_cell(x)
            b = str(val)
        if op == "==":
            return a == b
        if op == "!=":
            return a != b
        if op == ">":
            return a > b
        if op == ">=":
            return a >= b
        if op == "<":
            return a < b
        return a <= b
    raise ValueError("unsupported filter op: %r" % op)


def clean_dataset(ds, cfg, ds_id, is_primary, output_dir, logger):
    """Apply cleaning plan to ds['df'] and return cleaned df + audit log."""
    import numpy as np
    import pandas as pd

    df = ds["df"].copy()
    types = dict(ds["column_types"])
    orig_columns = list(df.columns)
    df.insert(0, "_src_row", list(range(len(df)))) if "_src_row" not in df.columns else None
    data_cols = [c for c in df.columns if c != "_src_row"]
    evidence_dir = os.path.join(output_dir, "evidence")
    os.makedirs(evidence_dir, exist_ok=True)

    log = {
        "dataset": ds_id,
        "source": ds["source"],
        "source_path": ds["path"],
        "source_sha256": ds["sha256"],
        "format": ds["format"],
        "table": ds.get("table"),
        "sheet": ds.get("sheet"),
        "rows_raw": int(len(df)),
        "columns_raw": list(orig_columns),
        "steps": [],
        "warnings": [],
        "errors": [],
        "evidence_files": [],
        "imputations": [],
        "outlier_summary": [],
        "missing_summary": [],
        "coercion": [],
        "thresholds": {},
    }

    def add_step(name, before, after, details):
        log["steps"].append({"step": name, "rows_before": int(before), "rows_after": int(after),
                             "removed": int(before - after), "details": details})

    def save_evidence(rel_name, frame, extra_cols=None, reason_fn=None):
        rel = "evidence/" + rel_name
        path = os.path.join(output_dir, rel)
        cols = ["_src_row"] + data_cols
        header = ["row_index"] + data_cols
        extra = extra_cols or []
        header += extra
        rows = []
        for _, r in frame.iterrows():
            row = [int(r["_src_row"])] + [r[c] for c in data_cols]
            if extra_cols and reason_fn:
                row += reason_fn(r)
            rows.append(row)
        write_csv_rows(path, header, rows)
        log["evidence_files"].append(rel)
        return rel

    # -- rename -------------------------------------------------------------
    rename = cfg.get("rename") or {}
    if isinstance(rename, dict) and rename:
        mapping = {}
        for new_name, old_name in rename.items():
            if old_name not in df.columns:
                log["errors"].append({
                    "step": "cleaning:rename",
                    "required": "source column '%s' exists" % old_name,
                    "measured": "available columns: %s" % data_cols,
                    "error": "rename target not found: %s -> %s" % (old_name, new_name),
                })
                continue
            if new_name in df.columns and new_name != old_name:
                log["errors"].append({
                    "step": "cleaning:rename",
                    "required": "destination column '%s' not already present" % new_name,
                    "measured": "destination exists",
                    "error": "rename would collide: %s -> %s" % (old_name, new_name),
                })
                continue
            mapping[old_name] = str(new_name)
        if mapping:
            df = df.rename(columns=mapping)
            for old, new in mapping.items():
                if old in types:
                    types[new] = types.pop(old)
            log["renamed_columns"] = mapping
        data_cols = [c for c in df.columns if c != "_src_row"]

    # -- coerce numeric (non-numeric cells -> missing, recorded) ------------
    if cfg.get("coerce_numeric", True):
        for c in data_cols:
            if types.get(c) == "numeric":
                meta = ds["column_meta"].get(c, {})
                bad = int(meta.get("non_numeric_count", 0) or 0)
                if bad > 0:
                    log["warnings"].append(
                        "column '%s': %d non-numeric cell(s) treated as missing after numeric coercion; examples: %s"
                        % (c, bad, meta.get("non_numeric_examples", [])[:3]))
                    log["coercion"].append({
                        "column": c, "non_numeric_cells": bad,
                        "action": "non-numeric cells treated as missing (NaN) because coerce_numeric=true",
                        "examples": meta.get("non_numeric_examples", [])[:5],
                    })
    else:
        for c in data_cols:
            if types.get(c) == "numeric":
                n_bad = int(ds["column_meta"].get(c, {}).get("non_numeric_count", 0) or 0)
                if n_bad > 0:
                    df[c] = df[c].map(lambda x: None if (isinstance(x, float) and math.isnan(x)) else format_cell(x))
                    df[c] = df[c].astype("object")
                    types[c] = "categorical"
                    log["warnings"].append(
                        "column '%s': coerce_numeric=false, %d non-numeric cell(s) kept; column re-typed as categorical"
                        % (c, n_bad))
                    log["coercion"].append({
                        "column": c, "non_numeric_cells": n_bad,
                        "action": "kept as strings; column re-typed as categorical because coerce_numeric=false",
                        "examples": ds["column_meta"].get(c, {}).get("non_numeric_examples", [])[:5],
                    })

    # -- filters ------------------------------------------------------------
    filters = cfg.get("filters") or []
    if not isinstance(filters, list):
        log["errors"].append({"step": "cleaning:filters", "required": "filters as a list",
                              "measured": type(filters).__name__, "error": "filters must be a list; ignored"})
        filters = []
    for i, f in enumerate(filters):
        before = len(df)
        if not isinstance(f, dict):
            log["errors"].append({"step": "cleaning:filter[%d]" % i, "required": "filter object",
                                  "measured": repr(f), "error": "filter entry must be an object; skipped"})
            add_step("filter[%d]" % i, before, len(df), {"skipped": True, "reason": "invalid filter entry"})
            continue
        col = f.get("column")
        op = str(f.get("op", "==")).strip().lower()
        val = f.get("value")
        if col not in df.columns or col == "_src_row":
            log["errors"].append({
                "step": "cleaning:filter[%d]" % i,
                "required": "column '%s' exists" % col,
                "measured": "available columns: %s" % data_cols,
                "error": "filter column not found; filter skipped",
            })
            add_step("filter[%d]" % i, before, len(df), {"skipped": True, "reason": "column not found", "column": col})
            continue
        is_num = types.get(col) == "numeric"
        try:
            mask = df[col].map(lambda x: _filter_check(x, op, val, is_num)).astype(bool)
        except Exception as exc:  # noqa: BLE001
            log["errors"].append({
                "step": "cleaning:filter[%d]" % i,
                "required": "valid filter definition for column '%s'" % col,
                "measured": "op=%r value=%r type=%s" % (op, val, types.get(col)),
                "error": "filter evaluation failed: %s" % exc,
            })
            add_step("filter[%d]" % i, before, len(df), {"skipped": True, "reason": str(exc)})
            continue
        removed = df.loc[~mask]
        rel = None
        if len(removed):
            rel = save_evidence("removed_filter_%s_%d.csv" % (ds_id, i), removed,
                                extra_cols=["reason"],
                                reason_fn=lambda r, col=col, op=op, val=val, i=i: [
                                    "filter[%d]: %s %s %r" % (i, col, op, val)])
        df = df.loc[mask].copy()
        details = {"filter_index": i, "column": col, "op": op, "value": val,
                   "column_type": types.get(col), "removed": int(len(removed)),
                   "evidence": rel, "missing_treated_as": "not matching (removed)"}
        add_step("filter[%d]" % i, before, len(df), details)
        log["thresholds"]["filter[%d]" % i] = {"column": col, "op": op, "value": val}

    # -- deduplicate --------------------------------------------------------
    if cfg.get("deduplicate", False):
        before = len(df)
        key_df = df.drop(columns=["_src_row"])
        dup_mask = key_df.duplicated(keep="first")
        removed = df.loc[dup_mask]
        rel = None
        if len(removed):
            rel = save_evidence("removed_dedup_%s.csv" % ds_id, removed,
                                extra_cols=["reason"], reason_fn=lambda r: ["exact duplicate row (keep first)"])
        df = df.loc[~dup_mask].copy()
        details = {"key": "all columns (exact match)", "keep": "first",
                   "duplicates_removed": int(len(removed)), "evidence": rel}
        add_step("deduplicate", before, len(df), details)
    else:
        add_step("deduplicate", len(df), len(df), {"skipped": True, "reason": "deduplicate=false"})

    # -- missing ------------------------------------------------------------
    miss_cfg = cfg.get("missing") or {}
    mode = str(miss_cfg.get("mode", "report")).strip().lower()
    m_cols_req = miss_cfg.get("columns") or []
    if isinstance(m_cols_req, str):
        m_cols_req = [m_cols_req]
    missing_cols = [c for c in data_cols if c not in m_cols_req] if m_cols_req else []
    for c in m_cols_req:
        if c not in data_cols:
            log["errors"].append({"step": "cleaning:missing", "required": "column '%s' exists" % c,
                                  "measured": "available columns: %s" % data_cols,
                                  "error": "missing-mode column not found; ignored"})
    sel_cols = [c for c in m_cols_req if c in data_cols] if m_cols_req else list(data_cols)
    try:
        max_frac = float(miss_cfg.get("max_fraction", 1.0))
    except (TypeError, ValueError):
        max_frac = 1.0
    max_frac = min(1.0, max(0.0, max_frac))
    log["thresholds"]["missing_max_fraction"] = max_frac
    before = len(df)

    def missing_profile(frame, cols):
        out = []
        n = len(frame)
        for c in cols:
            cnt = int(frame[c].isna().sum())
            out.append({"column": c, "missing": cnt, "fraction": (float(cnt) / n) if n else 0.0,
                        "n": int(n)})
        return out

    if mode in ("none", "report"):
        prof = missing_profile(df, sel_cols)
        log["missing_summary"] = prof
        add_step("missing", before, len(df), {"mode": mode, "columns": sel_cols,
                                              "missing_before": sum(p["missing"] for p in prof),
                                              "max_fraction": max_frac,
                                              "summary": prof})
    elif mode == "drop_rows":
        prof = {p["column"]: p for p in missing_profile(df, sel_cols)}
        eligible = [c for c in sel_cols if prof[c]["fraction"] <= max_frac]
        skipped = [{"column": c, "missing_fraction": prof[c]["fraction"],
                    "reason": "missing fraction exceeds max_fraction"} for c in sel_cols if c not in eligible]
        if eligible:
            bad_mask = df[eligible].isna().any(axis=1)
        else:
            bad_mask = pd.Series(False, index=df.index)
        removed = df.loc[bad_mask]
        rel = None
        if len(removed):
            miss_cols_per_row = []
            for _, r in removed.iterrows():
                mc = [c for c in eligible if bool(r[c] is None or (isinstance(r[c], float) and math.isnan(r[c])) or pd.isna(r[c]))]
                miss_cols_per_row.append(mc)
            rel = "evidence/removed_missing_%s.csv" % ds_id
            header = ["row_index"] + data_cols + ["missing_columns"]
            rows = []
            for k, (_, r) in enumerate(removed.iterrows()):
                rows.append([int(r["_src_row"])] + [r[c] for c in data_cols] + [";".join(miss_cols_per_row[k])])
            write_csv_rows(os.path.join(output_dir, rel), header, rows)
            log["evidence_files"].append(rel)
        df = df.loc[~bad_mask].copy()
        add_step("missing", before, len(df), {
            "mode": "drop_rows", "columns": sel_cols, "eligible_columns": eligible,
            "skipped_columns": skipped, "max_fraction": max_frac,
            "removed": int(len(removed)), "missing_before": sum(p["missing"] for p in prof.values()),
            "evidence": rel})
        log["missing_summary"] = missing_profile(df, sel_cols)
    elif mode in ("mean", "median", "mode"):
        imps = []
        skipped = []
        for c in sel_cols:
            n_miss = int(df[c].isna().sum())
            n = len(df)
            frac = (float(n_miss) / n) if n else 0.0
            if n_miss == 0:
                continue
            if frac > max_frac:
                skipped.append({"column": c, "missing": n_miss, "fraction": frac,
                                "reason": "missing fraction exceeds max_fraction"})
                continue
            nonmiss = df[c].dropna()
            if len(nonmiss) == 0:
                skipped.append({"column": c, "missing": n_miss, "fraction": frac,
                                "reason": "no non-missing values to compute fill value"})
                continue
            if mode in ("mean", "median"):
                if types.get(c) != "numeric":
                    skipped.append({"column": c, "missing": n_miss, "fraction": frac,
                                    "reason": "column is not numeric; %s imputation skipped" % mode})
                    continue
                fill = float(nonmiss.mean()) if mode == "mean" else float(nonmiss.median())
            else:
                if types.get(c) == "numeric":
                    vc = nonmiss.value_counts()
                    best_count = int(vc.max())
                    cands = sorted(float(v) for v in vc[vc == best_count].index)
                    fill = cands[0]
                else:
                    vc = nonmiss.map(format_cell).value_counts()
                    best_count = int(vc.max())
                    cands = sorted(str(v) for v in vc[vc == best_count].index)
                    fill = cands[0]
            df.loc[df[c].isna(), c] = fill
            imp = {"column": c, "mode": mode, "fill_value": fill, "filled": n_miss,
                   "missing_fraction": frac, "max_fraction": max_frac,
                   "non_missing_before": int(len(nonmiss))}
            imps.append(imp)
            log["imputations"].append(imp)
        log["missing_summary"] = missing_profile(df, sel_cols)
        add_step("missing", before, len(df), {"mode": mode, "columns": sel_cols,
                                              "imputations": imps, "skipped": skipped,
                                              "max_fraction": max_frac})
        if skipped:
            log["warnings"].extend(["missing imputation skipped for %s: %s" % (s["column"], s["reason"]) for s in skipped])
    else:
        log["errors"].append({"step": "cleaning:missing", "required": "mode in none|report|drop_rows|median|mean|mode",
                              "measured": "mode=%r" % mode, "error": "unknown missing mode; no rows changed"})
        log["missing_summary"] = missing_profile(df, sel_cols)
        add_step("missing", before, len(df), {"mode": mode, "skipped": True, "reason": "unknown mode"})

    # -- outliers -----------------------------------------------------------
    out_cfg = cfg.get("outliers") or {}
    method = str(out_cfg.get("method", "iqr")).strip().lower()
    action = str(out_cfg.get("action", "flag")).strip().lower()
    o_cols_req = out_cfg.get("columns") or []
    if isinstance(o_cols_req, str):
        o_cols_req = [o_cols_req]
    if o_cols_req:
        o_cols = []
        for c in o_cols_req:
            if c not in data_cols:
                log["errors"].append({"step": "cleaning:outliers", "required": "column '%s' exists" % c,
                                      "measured": "available columns: %s" % data_cols,
                                      "error": "outlier column not found; ignored"})
            elif types.get(c) != "numeric":
                log["errors"].append({"step": "cleaning:outliers", "required": "numeric column '%s'" % c,
                                      "measured": "inferred type: %s" % types.get(c),
                                      "error": "outlier detection requires a numeric column; ignored"})
            else:
                o_cols.append(c)
    else:
        o_cols = [c for c in data_cols if types.get(c) == "numeric"]
    before = len(df)
    if method not in ("iqr", "zscore", "none"):
        log["errors"].append({"step": "cleaning:outliers", "required": "method in iqr|zscore|none",
                              "measured": "method=%r" % method, "error": "unknown outlier method; no rows changed"})
        add_step("outliers", before, len(df), {"skipped": True, "reason": "unknown method", "method": method})
    elif action not in ("flag", "remove", "winsorize"):
        log["errors"].append({"step": "cleaning:outliers", "required": "action in flag|remove|winsorize",
                              "measured": "action=%r" % action, "error": "unknown outlier action; no rows changed"})
        add_step("outliers", before, len(df), {"skipped": True, "reason": "unknown action", "action": action})
    elif method == "none":
        add_step("outliers", before, len(df), {"method": "none", "skipped": True, "reason": "outlier method disabled"})
    else:
        default_factor = 1.5 if method == "iqr" else 3.0
        try:
            factor = float(out_cfg.get("factor", default_factor))
        except (TypeError, ValueError):
            factor = default_factor
        log["thresholds"]["outliers"] = {"method": method, "action": action, "factor": factor}
        per_col = []
        flag_rows = []
        remove_mask = pd.Series(False, index=df.index)
        column_flag_map = {}
        for c in o_cols:
            vals = df[c].astype(float)
            arr = vals.dropna().to_numpy()
            if len(arr) < 3:
                log["warnings"].append("outlier detection skipped for '%s': fewer than 3 non-missing values" % c)
                continue
            if method == "iqr":
                q1 = float(np.percentile(arr, 25))
                q3 = float(np.percentile(arr, 75))
                iqr = q3 - q1
                low, high = q1 - factor * iqr, q3 + factor * iqr
                ref = {"q1": q1, "q3": q3, "iqr": iqr}
                if iqr == 0:
                    log["warnings"].append("column '%s': IQR=0; bounds collapse to quartile value" % c)
            else:
                mean = float(np.mean(arr))
                sd = float(np.std(arr, ddof=1))
                if not np.isfinite(sd) or sd == 0:
                    log["warnings"].append("outlier detection skipped for '%s': standard deviation is zero or undefined" % c)
                    continue
                low, high = mean - factor * sd, mean + factor * sd
                ref = {"mean": mean, "sd": sd}
            fmask = vals.notna() & ((vals < low) | (vals > high))
            n_flag = int(fmask.sum())
            rec = {"column": c, "method": method, "factor": factor, "lower": float(low),
                   "upper": float(high), "n_flagged": n_flag, "action": action, "reference": ref}
            if n_flag:
                for idx in df.index[fmask]:
                    src = int(df.at[idx, "_src_row"])
                    v = float(df.at[idx, c])
                    flag_rows.append([src, c, v, float(low), float(high), method, action])
                    column_flag_map.setdefault(idx, []).append(c)
                if action == "winsorize":
                    df.loc[fmask, c] = vals.loc[fmask].clip(lower=low, upper=high)
                    rec["n_winsorized"] = n_flag
                elif action == "remove":
                    remove_mask = remove_mask | fmask
            per_col.append(rec)
            log["outlier_summary"].append(rec)
        flag_rel = None
        if flag_rows:
            flag_rel = "evidence/outlier_flags_%s.csv" % ds_id
            write_csv_rows(os.path.join(output_dir, flag_rel),
                           ["row_index", "column", "value", "lower", "upper", "method", "action"], flag_rows)
            log["evidence_files"].append(flag_rel)
        removed_rel = None
        if action == "remove" and bool(remove_mask.any()):
            removed = df.loc[remove_mask]
            rel = "evidence/removed_outliers_%s.csv" % ds_id
            header = ["row_index"] + data_cols + ["outlier_columns"]
            rows = []
            for idx, r in removed.iterrows():
                rows.append([int(r["_src_row"])] + [r[c] for c in data_cols] +
                            [";".join(column_flag_map.get(idx, []))])
            write_csv_rows(os.path.join(output_dir, rel), header, rows)
            log["evidence_files"].append(rel)
            removed_rel = rel
            df = df.loc[~remove_mask].copy()
        add_step("outliers", before, len(df), {
            "method": method, "action": action, "factor": factor,
            "columns": o_cols, "per_column": per_col,
            "total_flagged_cells": int(sum(r["n_flagged"] for r in per_col)),
            "removed_rows": int(before - len(df)),
            "evidence": removed_rel,
            "flag_evidence": flag_rel,
        })

    # -- finalize cleaned frame --------------------------------------------
    final_cols = [c for c in df.columns if c != "_src_row"]
    cleaned_df = df[final_cols].copy().reset_index(drop=True)
    rows_cleaned = int(len(cleaned_df))
    removed_total = int(len(df) - rows_cleaned)
    if is_primary:
        cleaned_rel = "cleaned_data.csv"
    else:
        cleaned_rel = "cleaned_%s.csv" % slugify(ds_id)
    write_csv_rows(os.path.join(output_dir, cleaned_rel), final_cols, df_rows_for_csv(cleaned_df, final_cols))

    log.update({
        "rows_cleaned": rows_cleaned,
        "removed_total": int(log["rows_raw"] - rows_cleaned),
        "columns_final": final_cols,
        "column_types_final": {c: types.get(c) for c in final_cols},
        "cleaned_path": cleaned_rel,
        "cleaned_sha256": sha256_file(os.path.join(output_dir, cleaned_rel)),
    })
    logger.log("INFO", "cleaned dataset id=%s rows %d -> %d (removed %d)" % (
        ds_id, log["rows_raw"], rows_cleaned, log["removed_total"]))
    return {
        "df": cleaned_df,
        "column_types": types,
        "log": log,
        "cleaned_rel": cleaned_rel,
        "evidence_files": list(log["evidence_files"]),
    }


# ===========================================================================
# statistical analyses (numpy/scipy only; no statsmodels)
# ===========================================================================
def require_col(df, col, role="column", numeric=False, types=None):
    if col is None or col == "":
        raise StepError("non-empty %s name" % role, "missing",
                        "%s was not specified" % role)
    if col not in df.columns:
        raise StepError("%s '%s' present in cleaned data" % (role, col),
                        "available columns: %s" % list(df.columns),
                        "column not found: %s" % col)
    if numeric and (types or {}).get(col) != "numeric":
        raise StepError("%s '%s' to be numeric" % (role, col),
                        "inferred type: %s" % (types or {}).get(col),
                        "column is not numeric: %s" % col)


def summary_stats(values):
    import numpy as np

    arr = np.asarray([v for v in values if v is not None and np.isfinite(v)], dtype=float)
    n = int(len(arr))
    out = {"n": n, "mean": None, "sd": None, "median": None, "q1": None, "q3": None,
           "iqr": None, "min": None, "max": None}
    if n == 0:
        return out
    out["mean"] = clean_float(np.mean(arr))
    out["sd"] = clean_float(np.std(arr, ddof=1)) if n > 1 else None
    q1, med, q3 = np.percentile(arr, [25, 50, 75])
    out.update({"q1": clean_float(q1), "median": clean_float(med), "q3": clean_float(q3),
                "iqr": clean_float(q3 - q1), "min": clean_float(np.min(arr)),
                "max": clean_float(np.max(arr))})
    return out


def holm_adjust(pvals):
    idx = [(i, p) for i, p in enumerate(pvals) if p is not None]
    out = [None] * len(pvals)
    m = len(idx)
    if m == 0:
        return out
    idx_sorted = sorted(idx, key=lambda t: (t[1], t[0]))
    running = 0.0
    for rank, (i, p) in enumerate(idx_sorted):
        adj = min(1.0, (m - rank) * p)
        running = max(running, adj)
        out[i] = clean_p(running)
    return out


def _safe_call(fn):
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return fn(), None
    except Exception as exc:  # noqa: BLE001
        return None, "%s: %s" % (type(exc).__name__, exc)


def cohen_d(a, b):
    import numpy as np

    n1, n2 = len(a), len(b)
    if n1 < 1 or n2 < 1:
        return None, None
    s1 = float(np.std(a, ddof=1)) if n1 > 1 else 0.0
    s2 = float(np.std(b, ddof=1)) if n2 > 1 else 0.0
    denom = n1 + n2 - 2
    if denom <= 0:
        return None, None
    sp2 = ((n1 - 1) * s1 * s1 + (n2 - 1) * s2 * s2) / denom
    if sp2 <= 0 or not np.isfinite(sp2):
        return None, None
    sp = math.sqrt(sp2)
    d = (float(np.mean(a)) - float(np.mean(b))) / sp
    j = 1 - 3.0 / (4.0 * (n1 + n2) - 9.0) if (4.0 * (n1 + n2) - 9.0) != 0 else None
    g = d * j if j is not None else None
    return clean_float(d), clean_float(g)


def _label_sort_key(s):
    try:
        return (0, float(s), s)
    except (TypeError, ValueError):
        return (1, 0.0, s)


def run_descriptive(ds, spec):
    import numpy as np
    import pandas as pd

    df, types = ds["df"], ds["column_types"]
    cols = spec.get("columns") or spec.get("variables")
    if cols is None:
        cols = [c for c in df.columns]
    if isinstance(cols, str):
        cols = [cols]
    if not isinstance(cols, list) or not cols:
        raise StepError("non-empty list of descriptive columns", repr(cols),
                        "descriptive analysis needs at least one column")
    out_cols = []
    n_total = int(len(df))
    for c in cols:
        require_col(df, c, "descriptive column")
        ser = df[c]
        missing = int(ser.isna().sum())
        n = int(n_total - missing)
        nonmiss = ser.dropna()
        unique = int(nonmiss.map(format_cell).nunique())
        rec = {"name": c, "type": types.get(c), "n_total": n_total, "n": n, "missing": missing,
               "missing_fraction": (float(missing) / n_total) if n_total else None,
               "unique": unique}
        if types.get(c) == "numeric":
            arr = pd.to_numeric(nonmiss, errors="coerce").dropna().to_numpy(dtype=float)
            st = summary_stats(arr)
            rec.update({k: st[k] for k in ("mean", "sd", "median", "q1", "q3", "iqr", "min", "max")})
        else:
            vc = nonmiss.map(format_cell).value_counts()
            top = []
            for val, cnt in sorted(vc.items(), key=lambda kv: (-int(kv[1]), str(kv[0])))[:5]:
                top.append({"value": str(val), "count": int(cnt)})
            rec["top_values"] = top
        out_cols.append(rec)
    return {"dataset": ds["id"], "n_rows": n_total, "columns": out_cols}


def run_group_compare(ds, spec):
    import numpy as np
    import pandas as pd
    import scipy.stats as st

    df, types = ds["df"], ds["column_types"]
    value = spec.get("value") or spec.get("y") or spec.get("outcome") or spec.get("column") or spec.get("numeric")
    group = spec.get("group") or spec.get("by") or spec.get("group_column") or spec.get("x")
    require_col(df, value, "value column", numeric=True, types=types)
    require_col(df, group, "group column", numeric=False, types=types)
    if value == group:
        raise StepError("value and group columns to differ", "both are %r" % value,
                        "value column and group column must be different")
    sub = df[[value, group]].copy()
    sub[value] = pd.to_numeric(sub[value], errors="coerce")
    n_total = int(len(sub))
    sub = sub.dropna(subset=[value, group])
    n_used = int(len(sub))
    n_excluded = int(n_total - n_used)
    if n_used == 0:
        raise StepError("at least 2 groups with numeric observations",
                        "0 complete rows for value=%s group=%s" % (value, group),
                        "no complete observations after dropping missing values")
    sub["_g"] = sub[group].map(format_cell)
    groups = {}
    for g, part in sub.groupby("_g", sort=False):
        groups[str(g)] = part[value].to_numpy(dtype=float)
    labels = sorted(groups.keys(), key=_label_sort_key)
    k = len(labels)
    if k < 2:
        raise StepError("at least 2 distinct groups", "only %d group(s): %s" % (k, labels),
                        "group variable has fewer than 2 levels; between-group comparison impossible")
    ns = {g: int(len(groups[g])) for g in labels}
    small = {g: n for g, n in ns.items() if n < 2}
    if small:
        raise StepError("each group to have n>=2", "group sizes: %s" % ns,
                        "insufficient observations per group for variance-based tests: %s" % small)

    per_group = {}
    for g in labels:
        per_group[g] = dict(summary_stats(groups[g]), median=clean_float(np.median(groups[g])))

    # assumption checks
    shapiro = {}
    shapiro_ps = []
    for g in labels:
        arr = groups[g]
        n = len(arr)
        if n < 3:
            shapiro[g] = {"n": n, "status": "skipped", "reason": "n<3"}
        elif n > 5000:
            shapiro[g] = {"n": n, "status": "skipped", "reason": "n>5000 (Shapiro-Wilk cap)"}
        else:
            res, err = _safe_call(lambda arr=arr: st.shapiro(arr))
            if res is None:
                shapiro[g] = {"n": n, "status": "error", "error": err}
            else:
                W, p = res
                shapiro[g] = {"n": n, "status": "ok", "statistic": clean_float(W), "p": clean_p(p)}
                if shapiro[g]["p"] is not None:
                    shapiro_ps.append(shapiro[g]["p"])
    levene_res, levene_err = _safe_call(lambda: st.levene(*[groups[g] for g in labels], center="median"))
    if levene_res is None:
        levene = {"status": "error", "error": levene_err}
    else:
        levene = {"status": "ok", "statistic": clean_float(levene_res.statistic),
                  "p": clean_p(levene_res.pvalue), "center": "median"}
    shapiro_ok = (len(shapiro_ps) == k) and all(p >= ALPHA for p in shapiro_ps)
    levene_ok = levene.get("p") is not None and levene["p"] >= ALPHA
    parametric_ok = bool(shapiro_ok and levene_ok)

    result = {
        "dataset": ds["id"],
        "value": value,
        "group": group,
        "alpha": ALPHA,
        "n_total": n_total,
        "n_used": n_used,
        "n_excluded_missing": n_excluded,
        "groups": labels,
        "per_group": per_group,
        "assumptions": {
            "shapiro_wilk": shapiro,
            "levene": levene,
            "shapiro_all_normal_at_alpha": bool(shapiro_ok),
            "levene_equal_variance_at_alpha": bool(levene_ok),
            "assumptions_met": parametric_ok,
            "note": "Levene uses center='median' (Brown-Forsythe); Shapiro-Wilk capped at n<=5000 per group",
        },
        "omnibus": {},
        "effect_size": {},
        "posthoc": [],
        "primary_test": None,
        "primary_reason": None,
    }

    if k == 2:
        a, b = groups[labels[0]], groups[labels[1]]
        wt, wt_err = _safe_call(lambda: st.ttest_ind(a, b, equal_var=False))
        mw, mw_err = _safe_call(lambda: st.mannwhitneyu(a, b, alternative="two-sided", method="auto"))
        welch = {"statistic": None, "df": None, "p": None}
        if wt is not None:
            welch["statistic"] = clean_float(wt.statistic)
            welch["p"] = clean_p(wt.pvalue)
            v1, v2 = np.var(a, ddof=1), np.var(b, ddof=1)
            n1, n2 = len(a), len(b)
            denom = (v1 / n1) ** 2 / (n1 - 1) + (v2 / n2) ** 2 / (n2 - 1) if n1 > 1 and n2 > 1 else 0
            if denom > 0:
                welch["df"] = clean_float((v1 / n1 + v2 / n2) ** 2 / denom)
        else:
            welch["error"] = wt_err
        mw_res = {"statistic": None, "p": None, "method": "two-sided"}
        if mw is not None:
            mw_res["statistic"] = clean_float(mw.statistic)
            mw_res["p"] = clean_p(mw.pvalue)
        else:
            mw_res["error"] = mw_err
        d, g = cohen_d(a, b)
        result["omnibus"] = {
            "parametric": {"test": "welch_t_test", "statistic": welch["statistic"], "df": welch["df"],
                           "p": welch["p"]},
            "nonparametric": {"test": "mann_whitney_u", "statistic": mw_res["statistic"],
                              "p": mw_res["p"], "alternative": "two-sided"},
        }
        if wt_err:
            result["omnibus"]["parametric"]["error"] = wt_err
        if mw_err:
            result["omnibus"]["nonparametric"]["error"] = mw_err
        result["effect_size"] = {
            "name": "cohens_d", "value": d, "direction": "%s - %s" % (labels[1], labels[0]),
            "hedges_g": g,
            "interpretation": ("small" if d is not None and abs(d) < 0.5 else
                               "medium" if d is not None and abs(d) < 0.8 else
                               "large" if d is not None else "undefined"),
        }
        if parametric_ok:
            result["primary_test"] = "welch_t_test"
            result["primary_reason"] = "Shapiro-Wilk and Levene assumptions met at alpha=0.05; Welch t-test reported as primary"
        else:
            result["primary_test"] = "mann_whitney_u"
            reason = []
            if not shapiro_ok:
                reason.append("Shapiro-Wilk normality not confirmed")
            if not levene_ok:
                reason.append("Levene equal-variance not confirmed")
            result["primary_reason"] = "; ".join(reason) + "; rank-based Mann-Whitney U reported as primary"
    else:
        arrays = [groups[g] for g in labels]
        f_res, f_err = _safe_call(lambda: st.f_oneway(*arrays))
        kw_res, kw_err = _safe_call(lambda: st.kruskal(*arrays))
        anova = {"test": "one_way_anova", "statistic": None, "p": None, "df_between": k - 1,
                 "df_within": int(sum(ns.values()) - k)}
        if f_res is not None:
            anova["statistic"] = clean_float(f_res.statistic)
            anova["p"] = clean_p(f_res.pvalue)
        else:
            anova["error"] = f_err
        all_vals = np.concatenate(arrays)
        grand = float(np.mean(all_vals))
        ss_total = float(np.sum((all_vals - grand) ** 2))
        ss_between = float(sum(ns[g] * (float(np.mean(groups[g])) - grand) ** 2 for g in labels))
        eta2 = (ss_between / ss_total) if ss_total > 0 else None
        kruskal = {"test": "kruskal_wallis", "statistic": None, "p": None}
        eps2 = None
        if kw_res is not None:
            kruskal["statistic"] = clean_float(kw_res.statistic)
            kruskal["p"] = clean_p(kw_res.pvalue)
            if kw_res.statistic is not None and np.isfinite(kw_res.statistic) and (n_used - k) > 0:
                eps2 = max(0.0, (float(kw_res.statistic) - k + 1) / float(n_used - k))
        else:
            kruskal["error"] = kw_err
        result["omnibus"] = {
            "parametric": anova,
            "nonparametric": kruskal,
            "ss_total": clean_float(ss_total),
            "ss_between": clean_float(ss_between),
        }
        result["effect_size"] = {
            "name": "eta_squared", "value": clean_float(eta2),
            "epsilon_squared_kruskal": clean_float(eps2),
            "interpretation": ("small" if eta2 is not None and eta2 < 0.06 else
                               "medium" if eta2 is not None and eta2 < 0.14 else
                               "large" if eta2 is not None else "undefined"),
        }
        if parametric_ok:
            result["primary_test"] = "one_way_anova"
            result["primary_reason"] = "Shapiro-Wilk and Levene assumptions met at alpha=0.05; one-way ANOVA reported as primary"
        else:
            result["primary_test"] = "kruskal_wallis"
            reason = []
            if not shapiro_ok:
                reason.append("Shapiro-Wilk normality not confirmed")
            if not levene_ok:
                reason.append("Levene equal-variance not confirmed")
            result["primary_reason"] = "; ".join(reason) + "; rank-based Kruskal-Wallis reported as primary"

    # pairwise post-hoc with Holm correction
    pairs = []
    for g1, g2 in itertools.combinations(labels, 2):
        a, b = groups[g1], groups[g2]
        wt, wt_err = _safe_call(lambda a=a, b=b: st.ttest_ind(a, b, equal_var=False))
        mw, mw_err = _safe_call(lambda a=a, b=b: st.mannwhitneyu(a, b, alternative="two-sided", method="auto"))
        d, _g = cohen_d(a, b)
        pairs.append({
            "group_1": g1, "group_2": g2,
            "n_1": len(a), "n_2": len(b),
            "mean_1": clean_float(np.mean(a)), "mean_2": clean_float(np.mean(b)),
            "mean_diff": clean_float(float(np.mean(a)) - float(np.mean(b))),
            "welch_t": clean_float(wt.statistic) if wt is not None else None,
            "welch_p": clean_p(wt.pvalue) if wt is not None else None,
            "mann_whitney_u": clean_float(mw.statistic) if mw is not None else None,
            "mann_whitney_p": clean_p(mw.pvalue) if mw is not None else None,
            "cohens_d": d,
            "welch_p_holm": None,
            "mann_whitney_p_holm": None,
        })
    for key, adj_key in (("welch_p", "welch_p_holm"), ("mann_whitney_p", "mann_whitney_p_holm")):
        adj = holm_adjust([p[key] for p in pairs])
        for p, a in zip(pairs, adj):
            p[adj_key] = a
    result["posthoc"] = pairs
    result["posthoc_method"] = "pairwise Welch t-tests and Mann-Whitney U with Holm correction across all pairs"

    # derived conclusion text (no hardcoded numbers)
    prim = result["primary_test"]
    if k == 2:
        p_primary = result["omnibus"]["parametric" if prim == "welch_t_test" else "nonparametric"]["p"]
    else:
        p_primary = result["omnibus"]["parametric" if prim == "one_way_anova" else "nonparametric"]["p"]
    if p_primary is None:
        result["conclusion"] = "Primary test %s could not be computed (p unavailable); see omnibus errors." % prim
    elif p_primary < ALPHA:
        result["conclusion"] = ("Primary test %s: p=%s < alpha=%s; reject H0 of equal %s distributions across '%s' groups."
                                % (prim, fmt_num(p_primary), fmt_num(ALPHA), value, group))
    else:
        result["conclusion"] = ("Primary test %s: p=%s >= alpha=%s; fail to reject H0; no statistically significant difference in %s across '%s' detected."
                                % (prim, fmt_num(p_primary), fmt_num(ALPHA), value, group))
    return result


def run_correlation(ds, spec):
    import numpy as np
    import pandas as pd
    import scipy.stats as st

    df, types = ds["df"], ds["column_types"]
    cols = spec.get("columns") or spec.get("variables")
    if cols is None:
        cols = [c for c in df.columns if types.get(c) == "numeric"]
    if isinstance(cols, str):
        cols = [cols]
    if not isinstance(cols, list) or len(cols) < 2:
        raise StepError("at least two numeric columns", "columns=%r" % (cols,),
                        "correlation needs at least two numeric columns")
    for c in cols:
        require_col(df, c, "correlation column", numeric=True, types=types)
    method = str(spec.get("method", "pearson")).strip().lower()
    methods = ["pearson", "spearman"] if method == "both" else [method]
    for m in methods:
        if m not in ("pearson", "spearman"):
            raise StepError("method in pearson|spearman|both", "method=%r" % method,
                            "unsupported correlation method: %r" % method)
    out_methods = []
    for m in methods:
        pairs = []
        for a, b in itertools.combinations(cols, 2):
            sub = df[[a, b]].apply(pd.to_numeric, errors="coerce").dropna()
            n = int(len(sub))
            rec = {"x": a, "y": b, "n": n, "r": None, "p": None, "p_holm": None,
                   "ci_low": None, "ci_high": None, "status": "ok", "note": None}
            if n < 3:
                rec["status"] = "insufficient_n"
                rec["note"] = "n<3; correlation not computed"
            else:
                x = sub[a].to_numpy(dtype=float)
                y = sub[b].to_numpy(dtype=float)
                if np.std(x) == 0 or np.std(y) == 0:
                    rec["status"] = "constant"
                    rec["note"] = "zero variance in at least one variable; correlation undefined"
                else:
                    try:
                        if m == "pearson":
                            r, p = st.pearsonr(x, y)
                        else:
                            r, p = st.spearmanr(x, y)
                        r = clean_float(r)
                        rec["r"] = r
                        rec["p"] = clean_p(p)
                        if m == "pearson":
                            if n > 3 and r is not None and abs(r) < 1.0:
                                z = math.atanh(r)
                                se = 1.0 / math.sqrt(n - 3)
                                zc = float(st.norm.ppf(0.975))
                                lo = float(np.tanh(z - zc * se))
                                hi = float(np.tanh(z + zc * se))
                                rec["ci_low"] = clean_float(max(-1.0, min(1.0, lo)))
                                rec["ci_high"] = clean_float(max(-1.0, min(1.0, hi)))
                                rec["ci_method"] = "Fisher z 95% CI"
                            elif n <= 3:
                                rec["note"] = "n<=3; Fisher z CI not computed"
                            else:
                                rec["note"] = "|r|=1; Fisher z CI not computed"
                        else:
                            rec["note"] = "no CI for Spearman (not required)"
                    except Exception as exc:  # noqa: BLE001
                        rec["status"] = "error"
                        rec["note"] = "%s: %s" % (type(exc).__name__, exc)
            pairs.append(rec)
        adj = holm_adjust([q["p"] for q in pairs])
        for q, hp in zip(pairs, adj):
            q["p_holm"] = hp
        out_methods.append({"name": m, "pairs": pairs})
    return {"dataset": ds["id"], "columns": cols, "alpha": ALPHA,
            "multiple_comparison": "Holm adjustment within each method across all pairs",
            "methods": out_methods}


def run_regression(ds, spec):
    import numpy as np
    import pandas as pd
    import scipy.stats as st

    df, types = ds["df"], ds["column_types"]
    response = spec.get("response") or spec.get("y") or spec.get("target") or spec.get("dependent")
    require_col(df, response, "response column", numeric=True, types=types)
    predictors = spec.get("predictors")
    if predictors is None:
        predictors = spec.get("x") or spec.get("features") or spec.get("independent") or []
    if isinstance(predictors, str):
        predictors = [predictors]
    predictors = list(predictors)
    categorical = spec.get("categorical") or spec.get("categorical_predictors") or spec.get("factors") or []
    if isinstance(categorical, str):
        categorical = [categorical]
    categorical = [c for c in categorical if c not in predictors]
    num_preds = []
    for c in predictors:
        require_col(df, c, "predictor", numeric=True, types=types)
        num_preds.append(c)
    for c in categorical:
        require_col(df, c, "categorical predictor")
        if c == response:
            raise StepError("categorical predictor different from response", "both %r" % c,
                            "response cannot also be a categorical predictor")
    if not num_preds and not categorical:
        raise StepError("at least one predictor", "empty predictor list", "no predictors specified")

    needed = [response] + num_preds + categorical
    mask = df[needed].notna().all(axis=1)
    n_total = int(len(df))
    n_complete = int(mask.sum())
    if n_complete < 3:
        raise StepError("at least 3 complete-case rows", "n_complete=%d of %d" % (n_complete, n_total),
                        "insufficient complete-case rows for regression")
    y = pd.to_numeric(df.loc[mask, response], errors="coerce").to_numpy(dtype=float)
    work = df.loc[mask]

    raw_cols = []
    for c in num_preds:
        raw_cols.append((c, "numeric", pd.to_numeric(work[c], errors="coerce").to_numpy(dtype=float), {}))
    encoding = {}
    for c in categorical:
        vals = work[c].map(format_cell).astype(str)
        levels = sorted(set(vals))
        ref = levels[0]
        enc = {"levels": levels, "reference": ref, "dummies": []}
        if len(levels) < 2:
            enc["note"] = "only one level present; no dummy columns created"
        for lev in levels[1:]:
            arr = (vals == lev).to_numpy(dtype=float)
            dname = "%s=%s" % (c, lev)
            raw_cols.append((dname, "dummy", arr, {"source_column": c, "level": lev}))
            enc["dummies"].append(dname)
        encoding[c] = enc

    # sequential rank check drops constant/collinear terms honestly
    names = ["(Intercept)"]
    term_meta = [{"term": "(Intercept)", "type": "intercept"}]
    cols_arr = [np.ones(n_complete, dtype=float)]
    dropped = []
    cur_rank = 1
    for name, typ, arr, meta in raw_cols:
        arr = np.asarray(arr, dtype=float)
        if not np.all(np.isfinite(arr)):
            dropped.append({"term": name, "reason": "non-finite values after complete-case selection"})
            continue
        trial = np.column_stack(cols_arr + [arr])
        r = int(np.linalg.matrix_rank(trial))
        if r > cur_rank:
            cols_arr.append(arr)
            names.append(name)
            term_meta.append({"term": name, "type": typ, **meta})
            cur_rank = r
        else:
            dropped.append({"term": name, "reason": "constant or collinear with existing terms"})
    if len(cols_arr) < 2:
        raise StepError("at least one non-collinear predictor",
                        "all predictors dropped: %s" % dropped,
                        "no usable predictor remains after collinearity screening")

    X = np.column_stack(cols_arr)
    n, p = X.shape
    df_resid = int(n - p)
    if df_resid <= 0:
        raise StepError("residual degrees of freedom > 0", "n=%d, parameters=%d" % (n, p),
                        "not enough observations for the number of regression parameters")
    beta, _res, _rank, _sv = np.linalg.lstsq(X, y, rcond=None)
    resid = y - X @ beta
    sse = float(np.sum(resid ** 2))
    sst = float(np.sum((y - float(np.mean(y))) ** 2))
    ssr = sst - sse
    mse = sse / df_resid
    sigma = math.sqrt(max(mse, 0.0))
    xtx_inv = np.linalg.pinv(X.T @ X)
    var_beta = np.diag(xtx_inv) * mse
    se = np.sqrt(np.maximum(var_beta, 0.0))
    tcrit = float(st.t.ppf(1.0 - ALPHA / 2.0, df_resid))
    with np.errstate(divide="ignore", invalid="ignore"):
        tvals = np.where(se > 0, beta / se, np.nan)
    terms = []
    for i in range(p):
        tv = float(tvals[i]) if np.isfinite(tvals[i]) else None
        pv = clean_p(2.0 * float(st.t.sf(abs(tv), df_resid))) if tv is not None else None
        sed = clean_float(se[i])
        ci_lo = clean_float(beta[i] - tcrit * se[i]) if sed is not None else None
        ci_hi = clean_float(beta[i] + tcrit * se[i]) if sed is not None else None
        terms.append({
            "term": names[i],
            "type": term_meta[i]["type"],
            "coefficient": clean_float(beta[i]),
            "se": sed,
            "t": clean_float(tv),
            "p": pv,
            "ci_low": ci_lo,
            "ci_high": ci_hi,
            **({k: term_meta[i][k] for k in ("source_column", "level") if k in term_meta[i]}),
        })
    if sst > 0:
        r2 = clean_float(1.0 - sse / sst)
        adj_r2 = clean_float(1.0 - (1.0 - (1.0 - sse / sst)) * (n - 1) / df_resid)
    else:
        r2, adj_r2 = None, None
    df_model = int(p - 1)
    if df_model >= 1 and mse > 0:
        f_stat = clean_float((ssr / df_model) / mse)
        f_p = clean_p(float(st.f.sf(f_stat, df_model, df_resid))) if f_stat is not None else None
        f_note = None
    elif mse == 0:
        f_stat, f_p = None, None
        f_note = "perfect fit (SSE=0); F statistic undefined"
    else:
        f_stat, f_p = None, None
        f_note = "no model degrees of freedom"

    # diagnostics
    if 3 <= n <= 5000:
        sw, sw_err = _safe_call(lambda: st.shapiro(resid))
        if sw is not None:
            shapiro = {"n": int(n), "status": "ok", "statistic": clean_float(sw.statistic), "p": clean_p(sw.pvalue)}
        else:
            shapiro = {"n": int(n), "status": "error", "error": sw_err}
    else:
        shapiro = {"n": int(n), "status": "skipped",
                   "reason": "n<3" if n < 3 else "n>5000 (Shapiro-Wilk cap)"}
    dw = clean_float(float(np.sum(np.diff(resid) ** 2) / sse)) if sse > 0 and n > 1 else None
    h = np.einsum("ij,jk,ik->i", X, xtx_inv, X)
    if mse > 0:
        cook = (resid ** 2 / (p * mse)) * (h / np.maximum(1.0 - h, 1e-12) ** 2)
        cook_max = {"value": clean_float(np.max(cook)), "index": int(np.argmax(cook)),
                    "row_index_complete_case": int(np.argmax(cook))}
    else:
        cook_max = {"value": None, "index": None, "note": "MSE=0; Cook's distance undefined"}
    cond = clean_float(np.linalg.cond(X))
    notes = []
    if cond is not None and cond > 30:
        notes.append("condition number %.6g > 30 suggests potential multicollinearity" % cond)
    if dropped:
        notes.append("dropped terms (constant/collinear): %s" % [d["term"] for d in dropped])
    if f_note:
        notes.append(f_note)
    if shapiro.get("p") is not None and shapiro["p"] < ALPHA:
        notes.append("residual Shapiro-Wilk p < 0.05: normality of residuals not supported; interpret inference cautiously")
    if dw is not None and (dw < 1.5 or dw > 2.5):
        notes.append("Durbin-Watson %.6g outside [1.5, 2.5]: possible residual autocorrelation" % dw)

    formula_terms = list(num_preds) + ["C(%s)" % c for c in categorical]
    formula = "%s ~ %s" % (response, " + ".join(formula_terms) if formula_terms else "1")
    return {
        "dataset": ds["id"],
        "formula": formula,
        "response": response,
        "predictors": num_preds,
        "categorical": categorical,
        "encoding": encoding,
        "complete_case_rule": "rows with missing response, predictors or categorical factors excluded",
        "n_total": n_total,
        "n_complete": n_complete,
        "n_excluded_missing": int(n_total - n_complete),
        "terms": terms,
        "rank": int(p),
        "df_resid": df_resid,
        "r2": r2,
        "adj_r2": adj_r2,
        "f_statistic": f_stat,
        "f_df1": df_model,
        "f_df2": df_resid,
        "f_p_value": f_p,
        "sigma": clean_float(sigma),
        "condition_number": cond,
        "residual_shapiro": shapiro,
        "durbin_watson": dw,
        "cooks_distance_max": cook_max,
        "dropped_terms": dropped,
        "assumption_notes": notes,
        "alpha": ALPHA,
    }


FORBIDDEN_SQL = {
    "insert", "update", "delete", "drop", "alter", "create", "attach", "detach",
    "replace", "reindex", "vacuum", "trigger", "grant", "revoke", "merge", "into",
    "load_extension", "exec", "execute", "call",
}


def _sql_text_outside_literals(sql):
    out = []
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            j = sql.find("\n", i)
            i = n if j == -1 else j + 1
            out.append(" ")
        elif ch == "/" and i + 1 < n and sql[i + 1] == "*":
            j = sql.find("*/", i + 2)
            if j == -1:
                raise ValueError("unterminated block comment")
            i = j + 2
            out.append(" ")
        elif ch in ("'", '"', "`"):
            q = ch
            j = i + 1
            while j < n:
                if sql[j] == q:
                    if j + 1 < n and sql[j + 1] == q:
                        j += 2
                        continue
                    break
                j += 1
            if j >= n:
                raise ValueError("unterminated quoted string/identifier in SQL")
            i = j + 1
            out.append(" '' " if q == "'" else ' "" ')
        elif ch == "[":
            j = sql.find("]", i + 1)
            if j == -1:
                raise ValueError("unterminated bracketed identifier in SQL")
            i = j + 1
            out.append(" [] ")
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def validate_sql_readonly(query):
    """Return (ok, reason, statement_type). Rejects non-read-only / multi-statement SQL."""
    if not isinstance(query, str) or not query.strip():
        return False, "empty query", None
    try:
        cleaned = _sql_text_outside_literals(query)
    except ValueError as exc:
        return False, str(exc), None
    parts = [p.strip() for p in cleaned.split(";")]
    nonempty = [p for p in parts if p]
    if not nonempty:
        return False, "empty query", None
    if len(nonempty) > 1:
        return False, "multiple SQL statements are not allowed", None
    stmt = nonempty[0]
    m = re.match(r"^\s*\(?\s*([A-Za-z_][A-Za-z0-9_]*)", stmt)
    if not m:
        return False, "cannot determine statement keyword", None
    first = m.group(1).upper()
    if first not in ("SELECT", "WITH", "PRAGMA", "EXPLAIN"):
        return False, "statement type %s not allowed; read-only SELECT/WITH/PRAGMA/EXPLAIN only" % first, first
    tokens = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", stmt.lower())
    for tok in tokens:
        if tok in FORBIDDEN_SQL:
            return False, "forbidden SQL keyword: %s (read-only queries only)" % tok.upper(), first
    if first == "PRAGMA" and "=" in stmt:
        return False, "PRAGMA assignment is not allowed (read-only)", first
    if first == "WITH" and "select" not in tokens:
        return False, "WITH query must contain a SELECT", first
    if first == "EXPLAIN":
        inner = stmt[len(m.group(0)):].strip()
        m2 = re.match(r"^(QUERY\s+PLAN\s+)?([A-Za-z_]+)", inner, flags=re.I)
        if m2 and m2.group(2).upper() not in ("SELECT", "WITH", "PRAGMA"):
            return False, "EXPLAIN target %s not allowed (read-only only)" % m2.group(2).upper(), first
    return True, "ok", first


def _json_safe_cell(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return clean_float(v)
    if isinstance(v, bytes):
        return "0x" + v.hex()
    return str(v)


def run_sql(ds, spec, analysis_id, output_dir):
    if ds.get("format") != "sqlite":
        raise StepError("SQLite dataset for sql analysis", "dataset %r format=%r" % (ds["id"], ds.get("format")),
                        "sql analysis requires a SQLite dataset")
    query = spec.get("query") or spec.get("sql")
    ok, reason, stmt_type = validate_sql_readonly(query)
    if not ok:
        raise StepError("read-only SQL (SELECT/WITH/PRAGMA/EXPLAIN)",
                        "query rejected before execution: %s" % reason,
                        "SQL rejected: %s" % reason)
    params = spec.get("params", spec.get("parameters", []))
    if params is None:
        params = []
    if isinstance(params, (str, int, float)):
        params = [params]
    try:
        max_rows = int(spec.get("max_rows", MAX_SQL_ROWS))
    except (TypeError, ValueError):
        max_rows = MAX_SQL_ROWS
    max_rows = max(1, min(max_rows, 100000))
    abs_path = ds["abs_path"]
    before_hash = sha256_file(abs_path)
    conn = sqlite_connect_ro(abs_path)
    try:
        cur = conn.cursor()
        cur.execute(query, params)
        columns = [d[0] for d in cur.description] if cur.description else []
        rows = []
        truncated = False
        while True:
            chunk = cur.fetchmany(1000)
            if not chunk:
                break
            for rec in chunk:
                if len(rows) >= max_rows:
                    truncated = True
                    break
                rows.append([rec[j] for j in range(len(rec))])
            if truncated:
                break
        if not truncated and len(rows) >= max_rows:
            extra = cur.fetchone()
            if extra is not None:
                truncated = True
    except sqlite3.Error as exc:
        raise StepError("executable read-only SQL query", "sqlite3 error: %s" % exc,
                        "SQL execution failed: %s" % exc)
    finally:
        conn.close()
    after_hash = sha256_file(abs_path)
    if before_hash != after_hash:
        raise StepError("database file unchanged after read-only query",
                        "sha256 changed from %s to %s" % (before_hash, after_hash),
                        "database file was modified during SQL analysis")
    rel_csv = "evidence/sql_%s.csv" % slugify(analysis_id)
    header = columns if columns else ["result"]
    csv_rows = rows if columns else [[format_cell(r[0]) for r in rows]]
    write_csv_rows(os.path.join(output_dir, rel_csv), header, csv_rows)
    try:
        preview_n = max(0, int(spec.get("max_preview_rows", 20)))
    except (TypeError, ValueError):
        preview_n = 20
    preview_n = min(preview_n, len(rows))
    preview = []
    if columns:
        for rec in rows[:preview_n]:
            preview.append({columns[j]: _json_safe_cell(rec[j]) for j in range(len(columns))})
    return {
        "dataset": ds["id"],
        "query": query,
        "params": list(params) if isinstance(params, (list, tuple)) else params,
        "statement_type": stmt_type,
        "columns": columns,
        "row_count": int(len(rows)),
        "truncated": bool(truncated),
        "max_rows": int(max_rows),
        "preview_row_count": int(preview_n),
        "preview": preview,
        "result_csv": rel_csv,
        "read_only_connection": True,
        "db_sha256_before": before_hash,
        "db_sha256_after": after_hash,
        "db_hash_unchanged": True,
    }


ANALYSIS_ALIASES = {
    "descriptive": "descriptive", "descriptive_statistics": "descriptive",
    "descriptive_stats": "descriptive", "describe": "descriptive",
    "group_compare": "group_compare", "group_comparison": "group_compare",
    "compare_groups": "group_compare", "group_test": "group_compare",
    "correlation": "correlation", "correlate": "correlation", "corr": "correlation",
    "regression": "regression", "ols": "regression", "linear_regression": "regression",
    "sql": "sql", "sql_query": "sql", "query": "sql",
}


def run_analysis(analysis, cleaned_map, output_dir):
    a_type_raw = str(analysis.get("type", "unknown")).strip().lower()
    a_type = ANALYSIS_ALIASES.get(a_type_raw, a_type_raw)
    ds_id = analysis.get("dataset")
    if ds_id is None:
        if len(cleaned_map) == 1:
            ds_id = next(iter(cleaned_map.keys()))
        else:
            raise StepError("analysis dataset id", "dataset not specified; available: %s" % list(cleaned_map.keys()),
                            "analysis does not name a dataset and the choice is ambiguous")
    if ds_id not in cleaned_map:
        raise StepError("dataset %r present in plan" % ds_id,
                        "available datasets: %s" % list(cleaned_map.keys()),
                        "dataset not found: %r" % ds_id)
    ds = cleaned_map[ds_id]
    if a_type not in ("sql", "descriptive") and len(ds["df"]) == 0:
        raise StepError("non-empty cleaned dataset for %s analysis" % a_type,
                        "cleaned dataset has 0 rows",
                        "dataset '%s' has 0 rows after cleaning; %s analysis cannot be computed" % (ds_id, a_type))
    if a_type == "descriptive":
        res = run_descriptive(ds, analysis)
    elif a_type == "group_compare":
        res = run_group_compare(ds, analysis)
    elif a_type == "correlation":
        res = run_correlation(ds, analysis)
    elif a_type == "regression":
        res = run_regression(ds, analysis)
    elif a_type == "sql":
        res = run_sql(ds, analysis, str(analysis.get("id")), output_dir)
    else:
        raise StepError("analysis type in descriptive|group_compare|correlation|regression|sql",
                        "type=%r" % a_type_raw, "unsupported analysis type: %r" % a_type_raw)
    return a_type, ds_id, res


# ===========================================================================
# figures: matplotlib Agg, deterministic style, SVG + PNG + plotted-data CSV
# ===========================================================================
def get_mpl(work_dir):
    global _MPL
    if _MPL is not None:
        return _MPL
    os.environ.setdefault("MPLBACKEND", "Agg")
    mpl_dir = os.path.join(work_dir, "mplconfig")
    os.makedirs(mpl_dir, exist_ok=True)
    os.environ["MPLCONFIGDIR"] = mpl_dir
    import matplotlib
    matplotlib.use("Agg", force=True)
    import matplotlib.pyplot as plt
    from cycler import cycler

    rc = matplotlib.rcParams
    rc.update({
        "font.size": 10, "axes.titlesize": 11, "axes.labelsize": 10,
        "xtick.labelsize": 9, "ytick.labelsize": 9, "legend.fontsize": 9,
        "figure.facecolor": "white", "axes.facecolor": "white",
        "axes.grid": True, "grid.alpha": 0.3, "grid.linestyle": "-",
        "axes.spines.top": False, "axes.spines.right": False,
        "axes.prop_cycle": cycler(color=PALETTE),
        "svg.hashsalt": "analyze_case_v1", "svg.fonttype": "none",
        "path.simplify": False, "figure.max_open_warning": 0,
        "axes.unicode_minus": False,
    })
    _MPL = (matplotlib, plt)
    return _MPL


def _error_stats(vals, error_type):
    """Return dict with sd/sem/ci_low/ci_high/err for a 1-D float array."""
    import numpy as np
    import scipy.stats as st

    arr = np.asarray(vals, dtype=float)
    n = int(len(arr))
    out = {"sd": None, "sem": None, "ci_low": None, "ci_high": None, "err": None}
    if n < 2:
        return out
    sd = float(np.std(arr, ddof=1))
    sem = sd / math.sqrt(n)
    out["sd"] = clean_float(sd)
    out["sem"] = clean_float(sem)
    if error_type == "sd":
        out["err"] = clean_float(sd)
    elif error_type == "sem":
        out["err"] = clean_float(sem)
    elif error_type == "ci95":
        crit = float(st.t.ppf(0.975, n - 1))
        half = crit * sem
        mean = float(np.mean(arr))
        out["ci_low"] = clean_float(mean - half)
        out["ci_high"] = clean_float(mean + half)
        out["err"] = clean_float(half)
    return out


def _agg_values(vals, agg):
    import numpy as np

    arr = np.asarray(vals, dtype=float)
    if len(arr) == 0:
        return None
    if agg == "mean":
        return clean_float(np.mean(arr))
    if agg == "median":
        return clean_float(np.median(arr))
    if agg == "sum":
        return clean_float(np.sum(arr))
    if agg == "min":
        return clean_float(np.min(arr))
    if agg == "max":
        return clean_float(np.max(arr))
    if agg == "count":
        return float(len(arr))
    return None


def make_figure(plot, cleaned_map, output_dir, work_dir):
    import numpy as np
    import pandas as pd

    fig_id = slugify(plot.get("id") or "figure", "figure")
    ptype = str(plot.get("type", "")).strip().lower()
    if ptype not in ("histogram", "box", "bar", "scatter", "line"):
        raise StepError("plot type in histogram|box|bar|scatter|line", "type=%r" % plot.get("type"),
                        "unsupported plot type: %r" % plot.get("type"))
    ds_id = plot.get("dataset")
    if ds_id is None:
        if len(cleaned_map) == 1:
            ds_id = next(iter(cleaned_map))
        else:
            raise StepError("plot dataset id", "not specified; available: %s" % list(cleaned_map.keys()),
                            "plot does not name a dataset and the choice is ambiguous")
    if ds_id not in cleaned_map:
        raise StepError("dataset %r present in plan" % ds_id,
                        "available datasets: %s" % list(cleaned_map.keys()),
                        "dataset not found: %r" % ds_id)
    ds = cleaned_map[ds_id]
    df, types = ds["df"], ds["column_types"]
    matplotlib, plt = get_mpl(work_dir)
    fig, ax = plt.subplots(figsize=(6.4, 4.0))
    notes = []
    csv_header, csv_rows = [], []
    columns_used = []
    aggregation = ""
    n_obs = 0
    title = plot.get("title")
    xlabel, ylabel = "", ""
    try:
        if ptype == "histogram":
            xcol = plot.get("x") or plot.get("column") or plot.get("value")
            gcol = plot.get("group") or plot.get("hue")
            require_col(df, xcol, "histogram x column", numeric=True, types=types)
            columns_used = [xcol] + ([gcol] if gcol else [])
            if gcol:
                require_col(df, gcol, "histogram group column")
            use_cols = [xcol] + ([gcol] if gcol else [])
            sub = df[use_cols].copy()
            sub[xcol] = pd.to_numeric(sub[xcol], errors="coerce")
            sub = sub.dropna(subset=use_cols)
            n_dropped = int(len(df) - len(sub))
            if len(sub) == 0:
                raise StepError("at least one non-missing observation", "0 rows after dropping missing",
                                "histogram has no data to plot")
            bins_raw = plot.get("bins", 20)
            if isinstance(bins_raw, str) and bins_raw.lower() == "auto":
                bins_desc = "auto"
                edges = np.histogram_bin_edges(sub[xcol].to_numpy(float), bins="auto")
            else:
                try:
                    bins = int(bins_raw)
                except (TypeError, ValueError):
                    bins = 20
                bins = max(1, min(bins, 200))
                bins_desc = str(bins)
                edges = np.histogram_bin_edges(sub[xcol].to_numpy(float), bins=bins)
            if gcol:
                sub["_g"] = sub[gcol].map(format_cell)
                glabels = sorted(set(sub["_g"]))
                csv_header = ["group", "bin_left", "bin_right", "count"]
                for gi, g in enumerate(glabels):
                    part = sub.loc[sub["_g"] == g, xcol].to_numpy(float)
                    counts, _ = np.histogram(part, bins=edges)
                    ax.hist(part, bins=edges, alpha=0.55, label=str(g), color=PALETTE[gi % len(PALETTE)],
                            edgecolor="white", linewidth=0.4)
                    for j, cnt in enumerate(counts):
                        csv_rows.append([str(g), float(edges[j]), float(edges[j + 1]), int(cnt)])
                ax.legend(title=str(gcol), frameon=False)
            else:
                part = sub[xcol].to_numpy(float)
                counts, _ = np.histogram(part, bins=edges)
                ax.hist(part, bins=edges, color=PALETTE[0], edgecolor="white", linewidth=0.4)
                csv_header = ["group", "bin_left", "bin_right", "count"]
                for j, cnt in enumerate(counts):
                    csv_rows.append(["all", float(edges[j]), float(edges[j + 1]), int(cnt)])
            n_obs = int(len(sub))
            aggregation = "count per bin (%s bins)" % bins_desc
            xlabel, ylabel = str(xcol), "Count"
            if n_dropped:
                notes.append("%d row(s) with missing x/group excluded from plot" % n_dropped)

        elif ptype == "box":
            xcol = plot.get("x") or plot.get("y") or plot.get("value") or plot.get("column")
            gcol = plot.get("group") or plot.get("hue")
            require_col(df, xcol, "box value column", numeric=True, types=types)
            columns_used = [xcol] + ([gcol] if gcol else [])
            if gcol:
                require_col(df, gcol, "box group column")
                if gcol == xcol:
                    raise StepError("group column different from value column", "both %r" % gcol,
                                    "box group column must differ from the value column")
            use_cols = [xcol] + ([gcol] if gcol else [])
            sub = df[use_cols].copy()
            sub[xcol] = pd.to_numeric(sub[xcol], errors="coerce")
            sub = sub.dropna(subset=use_cols)
            n_dropped = int(len(df) - len(sub))
            if len(sub) == 0:
                raise StepError("at least one non-missing observation", "0 rows after dropping missing",
                                "box plot has no data to plot")
            if gcol:
                sub["_g"] = sub[gcol].map(format_cell)
                glabels = sorted(set(sub["_g"]), key=_label_sort_key)
                data = [sub.loc[sub["_g"] == g, xcol].to_numpy(float) for g in glabels]
                tick_labels = [str(g) for g in glabels]
            else:
                glabels = ["all"]
                data = [sub[xcol].to_numpy(float)]
                tick_labels = [str(xcol)]
            bp = ax.boxplot(data, tick_labels=tick_labels, patch_artist=True, showfliers=True,
                            medianprops={"color": "#222222", "linewidth": 1.4},
                            flierprops={"marker": "o", "markersize": 3, "markerfacecolor": PALETTE[3],
                                        "markeredgecolor": PALETTE[3], "alpha": 0.6})
            for i, patch in enumerate(bp["boxes"]):
                patch.set_facecolor(PALETTE[i % len(PALETTE)])
                patch.set_alpha(0.55)
                patch.set_edgecolor("#333333")
            csv_header = ["group", "value"]
            group_ns = {}
            for gi, g in enumerate(glabels):
                arr = data[gi]
                group_ns[str(g)] = int(len(arr))
                for v in arr:
                    csv_rows.append([str(g), float(v)])
            n_obs = int(len(sub))
            aggregation = "raw observations; box shows median, quartiles and 1.5*IQR whiskers"
            notes.append("group n: %s" % group_ns)
            xlabel, ylabel = str(gcol) if gcol else "", str(xcol)
            if any(len(t) > 12 for t in tick_labels):
                ax.tick_params(axis="x", rotation=30)
            if n_dropped:
                notes.append("%d row(s) with missing value/group excluded from plot" % n_dropped)

        elif ptype == "bar":
            xcol = plot.get("x") or plot.get("category")
            ycol = plot.get("y") or plot.get("value")
            hcol = plot.get("group") or plot.get("hue")
            require_col(df, xcol, "bar x column")
            if ycol is not None:
                require_col(df, ycol, "bar y column", numeric=True, types=types)
            if hcol is not None:
                require_col(df, hcol, "bar group/hue column")
                if hcol == xcol:
                    raise StepError("hue column different from x column", "both %r" % hcol,
                                    "bar hue column must differ from the x column")
            agg = str(plot.get("agg", "count" if ycol is None else "mean")).strip().lower()
            if agg not in ("mean", "median", "sum", "count", "min", "max"):
                raise StepError("agg in mean|median|sum|count|min|max", "agg=%r" % agg,
                                "unsupported bar aggregation: %r" % agg)
            if ycol is None and agg != "count":
                notes.append("no y column supplied; aggregation forced to count")
                agg = "count"
            if ycol is not None and agg == "count":
                notes.append("agg=count with y column supplied counts non-missing observations")
            err = str(plot.get("error", plot.get("error_bars", "none")) or "none").strip().lower()
            if err not in ("none", "sd", "sem", "ci95"):
                raise StepError("error in none|sd|sem|ci95", "error=%r" % err,
                                "unsupported bar error type: %r" % err)
            if err != "none" and ycol is None:
                notes.append("error bars requested without a y column; error bars omitted")
                err = "none"
            columns_used = [c for c in [xcol, ycol, hcol] if c is not None]
            sub = df[columns_used].copy()
            sub["_x"] = sub[xcol].map(format_cell)
            sub = sub[sub["_x"].astype(str) != ""]
            sub = sub[sub[xcol].notna()]
            if ycol is not None:
                sub["_y"] = pd.to_numeric(sub[ycol], errors="coerce")
                sub = sub.dropna(subset=["_y"])
            if hcol is not None:
                sub["_h"] = sub[hcol].map(format_cell)
                sub = sub[sub[hcol].notna()]
            n_dropped = int(len(df) - len(sub))
            if len(sub) == 0:
                raise StepError("at least one non-missing observation", "0 rows after dropping missing",
                                "bar chart has no data to plot")
            xlabels = sorted(set(sub["_x"]), key=_label_sort_key)
            hlabels = sorted(set(sub["_h"]), key=_label_sort_key) if hcol is not None else [None]
            csv_header = ["x"] + (["hue"] if hcol is not None else []) + \
                         ["n", "value", "sd", "sem", "ci_low", "ci_high", "aggregation", "error_type"]
            bar_width = 0.8 / max(1, len(hlabels))
            xpos = np.arange(len(xlabels), dtype=float)
            err_plotted = False
            for hi, h in enumerate(hlabels):
                vals = []
                errs = []
                for xl in xlabels:
                    mask = sub["_x"] == xl
                    if h is not None:
                        mask = mask & (sub["_h"] == h)
                    part = sub.loc[mask]
                    if ycol is None:
                        n = int(len(part))
                        val = float(n) if agg == "count" else _agg_values(part["_y"].to_numpy(float) if "_y" in part else [], agg)
                        es = _error_stats([], "none")
                    else:
                        arr = part["_y"].to_numpy(float)
                        n = int(len(arr))
                        val = float(n) if agg == "count" else _agg_values(arr, agg)
                        es = _error_stats(arr, err) if (err != "none" and agg in ("mean", "median", "sum")) else \
                            _error_stats([], "none")
                    vals.append(np.nan if val is None else val)
                    errs.append(es["err"] if es["err"] is not None else 0.0)
                    if es["err"] is not None:
                        err_plotted = True
                    csv_rows.append([xl] + ([h] if hcol is not None else []) +
                                    [n, val, es["sd"], es["sem"], es["ci_low"], es["ci_high"], agg, err])
                pos = xpos - 0.4 + bar_width * (hi + 0.5)
                label = str(h) if h is not None else None
                yerr = np.array(errs, dtype=float) if (err != "none" and err_plotted) else None
                ax.bar(pos, np.array(vals, dtype=float), width=bar_width * 0.95, label=label,
                       color=PALETTE[hi % len(PALETTE)], alpha=0.85,
                       yerr=yerr, capsize=3 if yerr is not None else 0,
                       error_kw={"elinewidth": 1.0, "ecolor": "#333333"} if yerr is not None else None)
            ax.set_xticks(xpos)
            ax.set_xticklabels([str(x) for x in xlabels])
            if hcol is not None:
                ax.legend(title=str(hcol), frameon=False)
            if any(len(str(x)) > 12 for x in xlabels):
                ax.tick_params(axis="x", rotation=30)
            n_obs = int(len(sub))
            aggregation = "agg=%s%s" % (agg, ("; error=%s" % err) if err != "none" else "")
            xlabel, ylabel = str(xcol), (str(ycol) if ycol is not None else "count")
            if n_dropped:
                notes.append("%d row(s) with missing x/y/hue excluded from plot" % n_dropped)

        elif ptype == "scatter":
            xcol = plot.get("x") or plot.get("x_column")
            ycol = plot.get("y") or plot.get("y_column")
            hcol = plot.get("group") or plot.get("hue")
            require_col(df, xcol, "scatter x column", numeric=True, types=types)
            require_col(df, ycol, "scatter y column", numeric=True, types=types)
            if hcol is not None:
                require_col(df, hcol, "scatter group/hue column")
            columns_used = [c for c in [xcol, ycol, hcol] if c is not None]
            sub = df[columns_used].copy()
            sub["_x"] = pd.to_numeric(sub[xcol], errors="coerce")
            sub["_y"] = pd.to_numeric(sub[ycol], errors="coerce")
            sub = sub.dropna(subset=["_x", "_y"] + ([hcol] if hcol is not None else []))
            n_dropped = int(len(df) - len(sub))
            if len(sub) == 0:
                raise StepError("at least one non-missing observation", "0 rows after dropping missing",
                                "scatter plot has no data to plot")
            csv_header = ["x", "y"] + (["group"] if hcol is not None else [])
            if hcol is not None:
                sub["_g"] = sub[hcol].map(format_cell)
                glabels = sorted(set(sub["_g"]), key=_label_sort_key)
                for gi, g in enumerate(glabels):
                    part = sub[sub["_g"] == g]
                    ax.scatter(part["_x"].to_numpy(float), part["_y"].to_numpy(float), s=18, alpha=0.75,
                               label=str(g), color=PALETTE[gi % len(PALETTE)], edgecolors="none")
                    for xv, yv in zip(part["_x"].to_numpy(float), part["_y"].to_numpy(float)):
                        csv_rows.append([float(xv), float(yv), str(g)])
                ax.legend(title=str(hcol), frameon=False)
            else:
                ax.scatter(sub["_x"].to_numpy(float), sub["_y"].to_numpy(float), s=18, alpha=0.75,
                           color=PALETTE[0], edgecolors="none")
                for xv, yv in zip(sub["_x"].to_numpy(float), sub["_y"].to_numpy(float)):
                    csv_rows.append([float(xv), float(yv)])
            n_obs = int(len(sub))
            aggregation = "raw observations (no aggregation)"
            xlabel, ylabel = str(xcol), str(ycol)
            if n_dropped:
                notes.append("%d row(s) with missing x/y/hue excluded from plot" % n_dropped)

        else:  # line
            xcol = plot.get("x") or plot.get("x_column")
            ycol = plot.get("y") or plot.get("y_column") or plot.get("value")
            hcol = plot.get("group") or plot.get("hue")
            require_col(df, xcol, "line x column")
            require_col(df, ycol, "line y column", numeric=True, types=types)
            if hcol is not None:
                require_col(df, hcol, "line group/hue column")
            err = str(plot.get("error", plot.get("error_bars", "none")) or "none").strip().lower()
            if err not in ("none", "sd", "sem", "ci95"):
                raise StepError("error in none|sd|sem|ci95", "error=%r" % err,
                                "unsupported line error type: %r" % err)
            columns_used = [c for c in [xcol, ycol, hcol] if c is not None]
            sub = df[columns_used].copy()
            sub["_y"] = pd.to_numeric(sub[ycol], errors="coerce")
            sub = sub.dropna(subset=[xcol, "_y"] + ([hcol] if hcol is not None else []))
            n_dropped = int(len(df) - len(sub))
            if len(sub) == 0:
                raise StepError("at least one non-missing observation", "0 rows after dropping missing",
                                "line chart has no data to plot")
            # x coordinate handling: numeric / datetime / categorical
            x_is_numeric = types.get(xcol) == "numeric"
            x_dt = None
            if not x_is_numeric:
                parsed = pd.to_datetime(sub[xcol].astype(str), errors="coerce")
                if bool(parsed.notna().all()):
                    x_dt = parsed
            sub["_xkey"] = sub[xcol].map(format_cell)
            sub["_g"] = sub[hcol].map(format_cell) if hcol is not None else "all"
            glabels = sorted(set(sub["_g"]), key=_label_sort_key) if hcol is not None else ["all"]
            xkeys = sorted(set(sub["_xkey"]), key=_label_sort_key) if not x_dt is not None else None
            if x_dt is not None:
                sub["_xsort"] = x_dt
                sub["_xdisp"] = x_dt
            elif x_is_numeric:
                sub["_xsort"] = sub[xcol].map(parse_number)
                sub["_xdisp"] = sub["_xsort"]
            else:
                sub["_xsort"] = sub["_xkey"]
                sub["_xdisp"] = sub["_xkey"]
            csv_header = ["x", "group", "n", "y_mean", "sd", "sem", "ci_low", "ci_high", "aggregation"]
            agg = plot.get("agg", "mean")
            agg = agg if agg in ("mean", "median", "sum") else "mean"
            for gi, g in enumerate(glabels):
                gpart = sub[sub["_g"] == g]
                agg_rows = []
                for xk, xpart in gpart.groupby("_xkey", sort=False):
                    arr = xpart["_y"].to_numpy(float)
                    val = _agg_values(arr, agg)
                    es = _error_stats(arr, err) if err != "none" else _error_stats([], "none")
                    sort_val = xpart["_xsort"].iloc[0]
                    disp_val = xpart["_xdisp"].iloc[0]
                    agg_rows.append((sort_val, disp_val, str(xk), int(len(arr)), val, es))
                try:
                    agg_rows.sort(key=lambda t: t[0])
                except TypeError:
                    agg_rows.sort(key=lambda t: str(t[0]))
                xs = [t[1] for t in agg_rows]
                ys = [t[4] if t[4] is not None else np.nan for t in agg_rows]
                ax.plot(xs, ys, marker="o", markersize=4, linewidth=1.6,
                        color=PALETTE[gi % len(PALETTE)], label=None if hcol is None else str(g))
                if err != "none":
                    yerrs = [t[5]["err"] if t[5]["err"] is not None else 0.0 for t in agg_rows]
                    if any(t[5]["err"] is not None for t in agg_rows):
                        ax.errorbar(xs, ys, yerr=np.array(yerrs, dtype=float), fmt="none",
                                    ecolor="#333333", elinewidth=1.0, capsize=3)
                for sort_val, disp_val, xk, n, val, es in agg_rows:
                    csv_rows.append([disp_val, str(g), n, val, es["sd"], es["sem"],
                                     es["ci_low"], es["ci_high"], agg])
            if hcol is not None:
                ax.legend(title=str(hcol), frameon=False)
            if x_dt is not None:
                plt.setp(ax.get_xticklabels(), rotation=30, ha="right")
            n_obs = int(len(sub))
            aggregation = "%s per x%s" % (agg, ("; error=%s" % err) if err != "none" else "")
            xlabel, ylabel = str(xcol), str(ycol)
            if n_dropped:
                notes.append("%d row(s) with missing x/y/hue excluded from plot" % n_dropped)

        if title is None:
            if ptype in ("histogram", "box", "scatter", "line"):
                title = "%s: %s%s" % (ptype.capitalize(), ", ".join(columns_used),
                                      (" vs " + ylabel) if ptype in ("scatter", "line") and ylabel else "")
            else:
                title = "Bar: %s%s" % (", ".join(columns_used), "")
        ax.set_title(str(title))
        ax.set_xlabel(xlabel)
        ax.set_ylabel(ylabel)

        fig_dir = os.path.join(output_dir, "figures")
        os.makedirs(fig_dir, exist_ok=True)
        rel_csv = "figures/%s.csv" % fig_id
        rel_svg = "figures/%s.svg" % fig_id
        rel_png = "figures/%s.png" % fig_id
        abs_csv = os.path.join(output_dir, rel_csv)
        abs_svg = os.path.join(output_dir, rel_svg)
        abs_png = os.path.join(output_dir, rel_png)
        write_csv_rows(abs_csv, csv_header, csv_rows)
        csv_sha = sha256_file(abs_csv)
        fig.tight_layout()
        fig.savefig(abs_svg, format="svg", metadata={"Date": None})
        fig.savefig(abs_png, format="png", dpi=150, metadata={"Date": None})
        plt.close(fig)
        entry = {
            "id": fig_id,
            "type": ptype,
            "title": str(title),
            "dataset": ds_id,
            "source_path": ds["path"],
            "source_sha256": ds["sha256"],
            "columns_used": columns_used,
            "aggregation": aggregation,
            "n": n_obs,
            "notes": notes,
            "status": "ok",
            "data_hash": csv_sha,
            "plotted_data_csv": rel_csv,
            "files": {
                "svg": {"path": rel_svg, "sha256": sha256_file(abs_svg), "bytes": os.path.getsize(abs_svg)},
                "png": {"path": rel_png, "sha256": sha256_file(abs_png), "bytes": os.path.getsize(abs_png)},
                "data_csv": {"path": rel_csv, "sha256": csv_sha, "bytes": os.path.getsize(abs_csv)},
            },
        }
        return entry
    except Exception:
        plt.close(fig)
        raise


# ===========================================================================
# report generation (every number mechanically derived from results JSON)
# ===========================================================================
def _fv(v):
    if v is None:
        return "NA"
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, (int, float)):
        return fmt_num(v)
    return str(v)


def _md_escape(s):
    return str(s).replace("|", "\\|").replace("\n", " ")


def _md_table(header, rows):
    lines = ["| " + " | ".join(_md_escape(h) for h in header) + " |",
             "| " + " | ".join(["---"] * len(header)) + " |"]
    for r in rows:
        lines.append("| " + " | ".join(_md_escape(c) for c in r) + " |")
    return "\n".join(lines)


def collect_report_numbers(analyses):
    """Collect (label, value) pairs that the report must contain verbatim (via fmt_num)."""
    out = []
    for a in analyses or []:
        if a.get("status") != "ok":
            continue
        aid = a.get("id")
        t = a.get("type")
        r = a.get("result") or {}
        if t == "descriptive":
            for c in r.get("columns", []):
                for k in ("n", "missing", "unique", "mean", "sd", "median", "q1", "q3", "min", "max"):
                    if isinstance(c.get(k), (int, float)) and not isinstance(c.get(k), bool):
                        out.append(("%s:%s:%s" % (aid, c.get("name"), k), c[k]))
        elif t == "group_compare":
            for g, s in (r.get("per_group") or {}).items():
                for k in ("n", "mean", "sd", "median", "iqr", "q1", "q3", "min", "max"):
                    if isinstance(s.get(k), (int, float)) and not isinstance(s.get(k), bool):
                        out.append(("%s:%s:%s" % (aid, g, k), s[k]))
            om = r.get("omnibus") or {}
            for blk in ("parametric", "nonparametric"):
                for k in ("statistic", "p", "df", "df_between", "df_within"):
                    v = (om.get(blk) or {}).get(k)
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        out.append(("%s:%s:%s" % (aid, blk, k), v))
            es = r.get("effect_size") or {}
            for k in ("value", "hedges_g", "epsilon_squared_kruskal"):
                if isinstance(es.get(k), (int, float)) and not isinstance(es.get(k), bool):
                    out.append(("%s:effect_size:%s" % (aid, k), es[k]))
            for pr in r.get("posthoc") or []:
                for k in ("mean_diff", "welch_t", "welch_p", "welch_p_holm",
                          "mann_whitney_u", "mann_whitney_p", "mann_whitney_p_holm", "cohens_d"):
                    if isinstance(pr.get(k), (int, float)) and not isinstance(pr.get(k), bool):
                        out.append(("%s:posthoc:%s:%s-%s" % (aid, k, pr.get("group_1"), pr.get("group_2")), pr[k]))
        elif t == "correlation":
            for m in r.get("methods") or []:
                for pr in m.get("pairs") or []:
                    for k in ("n", "r", "p", "p_holm", "ci_low", "ci_high"):
                        if isinstance(pr.get(k), (int, float)) and not isinstance(pr.get(k), bool):
                            out.append(("%s:%s:%s-%s:%s" % (aid, m.get("name"), pr.get("x"), pr.get("y"), k), pr[k]))
        elif t == "regression":
            for term in r.get("terms") or []:
                for k in ("coefficient", "se", "t", "p", "ci_low", "ci_high"):
                    if isinstance(term.get(k), (int, float)) and not isinstance(term.get(k), bool):
                        out.append(("%s:%s:%s" % (aid, term.get("term"), k), term[k]))
            for k in ("n_complete", "n_excluded_missing", "df_resid", "r2", "adj_r2",
                      "f_statistic", "f_p_value", "condition_number", "durbin_watson"):
                if isinstance(r.get(k), (int, float)) and not isinstance(r.get(k), bool):
                    out.append(("%s:%s" % (aid, k), r[k]))
            cm = (r.get("cooks_distance_max") or {}).get("value")
            if isinstance(cm, (int, float)) and not isinstance(cm, bool):
                out.append(("%s:cooks_distance_max:value" % aid, cm))
            rs = r.get("residual_shapiro") or {}
            for k in ("statistic", "p"):
                if isinstance(rs.get(k), (int, float)) and not isinstance(rs.get(k), bool):
                    out.append(("%s:residual_shapiro:%s" % (aid, k), rs[k]))
        elif t == "sql":
            if isinstance(r.get("row_count"), (int, float)) and not isinstance(r.get("row_count"), bool):
                out.append(("%s:row_count" % aid, r["row_count"]))
            if isinstance(r.get("max_rows"), (int, float)) and not isinstance(r.get("max_rows"), bool):
                out.append(("%s:max_rows" % aid, r["max_rows"]))
            for pr in r.get("preview") or []:
                for val in pr.values():
                    if isinstance(val, (int, float)) and not isinstance(val, bool):
                        out.append(("%s:preview" % aid, val))
    return out


def build_report(case, plan, inventory, profile, cleaning_log, results, env):
    L = []
    case_id = results.get("case_id") or case.get("case_id")
    L.append("# Data Analysis Report — %s" % case_id)
    L.append("")
    L.append("- **Case ID**: `%s`" % case_id)
    L.append("- **Generated (UTC)**: %s" % env.get("generated_at"))
    L.append("- **Plan origin**: `%s` (plan_id `%s`)" % (plan.get("plan_origin"), plan.get("plan_id")))
    if str(plan.get("plan_origin")) == "auto":
        L.append("- **Plan label**: AUTO-GENERATED EXPLORATORY PLAN — choices were made by deterministic heuristics and are not confirmatory; verify against the scientific task.")
    L.append("- **Run status**: `%s`" % results.get("status"))
    if case.get("task"):
        L.append("- **Task (verbatim from case.json)**: %s" % str(case.get("task")).replace("\n", " "))
    L.append("")

    # 1 methods
    L.append("## 1. Methods")
    L.append("")
    cl = plan.get("cleaning") or {}
    L.append("### Cleaning rules (as executed)")
    L.append("")
    L.append("- Exact duplicate rows: `deduplicate=%s` (keep first; all columns compared)." % cl.get("deduplicate"))
    miss = cl.get("missing") or {}
    L.append("- Missing values: mode=`%s`, columns=`%s`, max_fraction=`%s`." % (
        miss.get("mode"), miss.get("columns") or "all", _fv(miss.get("max_fraction"))))
    L.append("- Outliers: method=`%s`, action=`%s`, factor=`%s`, columns=`%s`." % (
        (cl.get("outliers") or {}).get("method"), (cl.get("outliers") or {}).get("action"),
        _fv((cl.get("outliers") or {}).get("factor")), (cl.get("outliers") or {}).get("columns") or "all numeric"))
    L.append("- Filters: %s" % (json.dumps(cl.get("filters") or [], ensure_ascii=False)))
    L.append("- Rename map: %s; coerce_numeric=`%s`." % (json.dumps(cl.get("rename") or {}, ensure_ascii=False),
                                                          cl.get("coerce_numeric")))
    L.append("")
    L.append("### Statistical methods")
    L.append("")
    L.append("- Descriptive statistics: n, missing, unique, mean, sample SD (ddof=1), quartiles/median (linear interpolation), min, max.")
    L.append("- Group comparison: Shapiro-Wilk per group (n<=5000 cap) and Levene (center=median) as assumption checks; "
             "two groups: Welch t-test + Mann-Whitney U; three or more: one-way ANOVA + Kruskal-Wallis; effect sizes Cohen's d / Hedges' g or eta-squared / epsilon-squared; "
             "pairwise Welch t-tests and Mann-Whitney U with Holm correction across all pairs; alpha=%s." % _fv(ALPHA))
    L.append("- Correlation: pairwise-complete Pearson and/or Spearman with n, r, p, Fisher z 95% CI for Pearson, Holm-adjusted p within each method.")
    L.append("- Regression: OLS implemented with numpy/scipy (intercept, numeric predictors, treatment-coded categorical dummies with first sorted level as reference), "
             "complete-case rows, rank screening for constant/collinear terms, classical SE/t/p/CI, R2, adjusted R2, F test, condition number, residual Shapiro-Wilk, Durbin-Watson, max Cook's distance.")
    L.append("- SQL: SQLite opened read-only (`mode=ro`, `PRAGMA query_only=ON`); only SELECT/WITH/PRAGMA/EXPLAIN accepted; DML/DDL/ATTACH and multi-statement queries are rejected before execution.")
    L.append("- Figures: matplotlib Agg backend, deterministic rcParams, SVG + PNG exported together with the underlying plotted-data CSV.")
    L.append("- Software: %s" % json.dumps(env.get("packages", {}), ensure_ascii=False))
    L.append("")

    # 2 inputs
    L.append("## 2. Input inventory and provenance")
    L.append("")
    inv_rows = []
    for f in inventory.get("files", []):
        inv_rows.append([f.get("path"), f.get("format"), _fv(f.get("rows")), _fv(f.get("cols")),
                         _fv(f.get("bytes")), (f.get("sha256") or "")[:16], f.get("status")])
    if inv_rows:
        L.append(_md_table(["file", "format", "rows", "cols", "bytes", "sha256 (prefix)", "probe status"], inv_rows))
    else:
        L.append("_No data files were discovered._")
    L.append("")
    L.append("- Explicit references in case.json: %s" % (inventory.get("explicit_references") or "none"))
    L.append("- Raw files are never modified; all paths are relative to `--input-dir` (`<input_dir>`), recorded in `input_inventory.json` and `case_snapshot.json`.")
    L.append("")

    # 3 data profile & cleaning
    L.append("## 3. Data profile and cleaning audit")
    L.append("")
    for d in profile.get("datasets", []):
        L.append("### Dataset `%s` — `%s` (%s)" % (d.get("id"), d.get("path"), d.get("format")))
        L.append("")
        L.append("- Raw rows: %s; raw columns: %s; sha256: `%s`; bytes: %s" % (
            _fv(d.get("rows")), _fv(d.get("cols")), d.get("sha256"), _fv(d.get("bytes"))))
        cols = d.get("columns", [])
        if cols:
            crows = []
            for c in cols:
                crows.append([c.get("name"), c.get("inferred_type"), _fv(c.get("non_missing")),
                              _fv(c.get("missing")), _fv(c.get("unique")), _fv(c.get("non_numeric_count"))])
            L.append(_md_table(["column", "inferred type", "non-missing", "missing", "unique", "non-numeric cells"], crows))
        if d.get("warnings"):
            L.append("- Probe warnings: %s" % "; ".join(str(w) for w in d["warnings"]))
        L.append("")
    for ds_id, clog in (cleaning_log.get("datasets") or {}).items():
        L.append("### Cleaning steps — dataset `%s`" % ds_id)
        L.append("")
        L.append("- Source: `%s` (sha256 `%s`); columns raw: %s -> final: %s" % (
            clog.get("source_path"), clog.get("source_sha256"), len(clog.get("columns_raw", [])),
            len(clog.get("columns_final", []))))
        srows = []
        srows.append(["raw", _fv(clog.get("rows_raw")), _fv(clog.get("rows_raw")), "0", "initial table"])
        for s in clog.get("steps", []):
            srows.append([s.get("step"), _fv(s.get("rows_before")), _fv(s.get("rows_after")),
                          _fv(s.get("removed")), _step_detail_summary(s)])
        L.append(_md_table(["step", "rows before", "rows after", "removed", "details"], srows))
        L.append("")
        L.append("- Rows cleaned: **%s**; total removed: **%s**; cleaned file: `%s`" % (
            _fv(clog.get("rows_cleaned")), _fv(clog.get("removed_total")), clog.get("cleaned_path")))
        if clog.get("renamed_columns"):
            L.append("- Renamed columns (new <- old): `%s`" % json.dumps(clog["renamed_columns"], ensure_ascii=False))
        if clog.get("coercion"):
            L.append("- Numeric coercion: %s" % "; ".join(
                "%s: %s non-numeric cell(s) (%s; examples %s)" % (
                    x.get("column"), _fv(x.get("non_numeric_cells")), x.get("action"), x.get("examples"))
                for x in clog["coercion"]))
        if clog.get("imputations"):
            irows = [[i.get("column"), i.get("mode"), _fv(i.get("fill_value")), _fv(i.get("filled")),
                      _fv(i.get("missing_fraction")), _fv(i.get("max_fraction"))] for i in clog["imputations"]]
            L.append("")
            L.append(_md_table(["imputed column", "mode", "fill value", "filled cells", "missing fraction", "max_fraction"], irows))
        if clog.get("outlier_summary"):
            orows = [[o.get("column"), o.get("method"), _fv(o.get("factor")), _fv(o.get("lower")),
                      _fv(o.get("upper")), _fv(o.get("n_flagged")), o.get("action")] for o in clog["outlier_summary"]]
            L.append("")
            L.append(_md_table(["outlier column", "method", "factor", "lower bound", "upper bound", "flagged", "action"], orows))
        if clog.get("evidence_files"):
            L.append("")
            L.append("- Evidence files: %s" % ", ".join("`%s`" % e for e in clog["evidence_files"]))
        if clog.get("warnings"):
            L.append("- Warnings: %s" % "; ".join(str(w) for w in clog["warnings"]))
        if clog.get("errors"):
            L.append("- Errors: %s" % "; ".join("%s (%s)" % (e.get("error"), e.get("step")) for e in clog["errors"]))
        L.append("")

    # 4 analyses
    L.append("## 4. Analysis results")
    L.append("")
    analyses = results.get("analyses") or []
    if not analyses:
        L.append("_No analyses were requested or executed._")
        L.append("")
    for a in analyses:
        L.append("### Analysis `%s` — %s (dataset `%s`)" % (a.get("id"), a.get("type"), a.get("dataset")))
        L.append("")
        if a.get("auto"):
            L.append("- _Auto-generated exploratory analysis._")
        if a.get("status") != "ok":
            err = a.get("error") or {}
            L.append("- **Status: FAILED**")
            L.append("- Required: %s" % err.get("required"))
            L.append("- Measured: %s" % err.get("measured"))
            L.append("- Error: %s" % err.get("error"))
            L.append("")
            continue
        L.append("- Status: `ok`")
        r = a.get("result") or {}
        t = a.get("type")
        if t == "descriptive":
            L.append("- Dataset rows: %s" % _fv(r.get("n_rows")))
            L.append("")
            rows = []
            for c in r.get("columns", []):
                rows.append([c.get("name"), c.get("type"), _fv(c.get("n")), _fv(c.get("missing")),
                             _fv(c.get("unique")), _fv(c.get("mean")), _fv(c.get("sd")), _fv(c.get("median")),
                             _fv(c.get("q1")), _fv(c.get("q3")), _fv(c.get("iqr")), _fv(c.get("min")), _fv(c.get("max"))])
            L.append(_md_table(["column", "type", "n", "missing", "unique", "mean", "sd", "median",
                                "q1", "q3", "iqr", "min", "max"], rows))
            for c in r.get("columns", []):
                if c.get("top_values"):
                    L.append("- Top values for `%s`: %s" % (c.get("name"), ", ".join(
                        "%s (%s)" % (tv.get("value"), _fv(tv.get("count"))) for tv in c["top_values"])))
            L.append("")
        elif t == "group_compare":
            L.append("- Value: `%s`; group: `%s`; n_used=%s; n_excluded_missing=%s" % (
                r.get("value"), r.get("group"), _fv(r.get("n_used")), _fv(r.get("n_excluded_missing"))))
            L.append("")
            grows = []
            for g, s in (r.get("per_group") or {}).items():
                grows.append([g, _fv(s.get("n")), _fv(s.get("mean")), _fv(s.get("sd")), _fv(s.get("median")),
                              _fv(s.get("q1")), _fv(s.get("q3")), _fv(s.get("iqr")), _fv(s.get("min")), _fv(s.get("max"))])
            L.append(_md_table(["group", "n", "mean", "sd", "median", "q1", "q3", "iqr", "min", "max"], grows))
            L.append("")
            ass = r.get("assumptions") or {}
            sw = ass.get("shapiro_wilk") or {}
            sw_txt = "; ".join("%s: status=%s, W=%s, p=%s" % (
                g, v.get("status"), _fv(v.get("statistic")), _fv(v.get("p"))) for g, v in sw.items())
            lev = ass.get("levene") or {}
            L.append("- Assumption checks: Shapiro-Wilk per group: %s. Levene (center=%s): statistic=%s, p=%s. "
                     "Assumptions met at alpha=%s: `%s`." % (
                         sw_txt or "not computed", lev.get("center"), _fv(lev.get("statistic")),
                         _fv(lev.get("p")), _fv(ALPHA), ass.get("assumptions_met")))
            om = r.get("omnibus") or {}
            orows = []
            for blk in ("parametric", "nonparametric"):
                b = om.get(blk) or {}
                if b.get("df") is not None:
                    df_txt = _fv(b.get("df"))
                elif b.get("df_between") is not None or b.get("df_within") is not None:
                    df_txt = "%s, %s" % (_fv(b.get("df_between")), _fv(b.get("df_within")))
                else:
                    df_txt = "NA"
                orows.append([blk, b.get("test"), _fv(b.get("statistic")), df_txt, _fv(b.get("p"))])
            L.append("")
            L.append(_md_table(["family", "test", "statistic", "df", "p-value"], orows))
            es = r.get("effect_size") or {}
            extra = []
            if es.get("hedges_g") is not None:
                extra.append("hedges_g=%s" % _fv(es.get("hedges_g")))
            if es.get("epsilon_squared_kruskal") is not None:
                extra.append("epsilon_squared(Kruskal)=%s" % _fv(es.get("epsilon_squared_kruskal")))
            L.append("")
            L.append("- Effect size: %s = %s (%s) %s" % (es.get("name"), _fv(es.get("value")),
                                                       es.get("interpretation"), ("; " + "; ".join(extra)) if extra else ""))
            L.append("- Primary test: `%s` — %s" % (r.get("primary_test"), r.get("primary_reason")))
            L.append("- Conclusion: %s" % r.get("conclusion"))
            ph = r.get("posthoc") or []
            if ph:
                L.append("")
                L.append("- Post-hoc pairwise comparisons (Holm correction across %d pairs):" % len(ph))
                prow = []
                for p in ph:
                    prow.append([p.get("group_1"), p.get("group_2"), _fv(p.get("n_1")), _fv(p.get("n_2")),
                                 _fv(p.get("mean_diff")), _fv(p.get("welch_t")), _fv(p.get("welch_p")),
                                 _fv(p.get("welch_p_holm")), _fv(p.get("mann_whitney_u")),
                                 _fv(p.get("mann_whitney_p")), _fv(p.get("mann_whitney_p_holm")),
                                 _fv(p.get("cohens_d"))])
                L.append(_md_table(["group 1", "group 2", "n1", "n2", "mean diff", "Welch t", "Welch p",
                                    "Welch p Holm", "MW U", "MW p", "MW p Holm", "Cohen d"], prow))
            L.append("")
        elif t == "correlation":
            L.append("- Columns: %s; alpha=%s; multiple comparison: %s" % (
                ", ".join("`%s`" % c for c in r.get("columns", [])), _fv(r.get("alpha")), r.get("multiple_comparison")))
            for m in r.get("methods", []):
                L.append("")
                L.append("#### Method: %s" % m.get("name"))
                rows = []
                for p in m.get("pairs", []):
                    rows.append([p.get("x"), p.get("y"), _fv(p.get("n")), _fv(p.get("r")), _fv(p.get("p")),
                                 _fv(p.get("p_holm")), _fv(p.get("ci_low")), _fv(p.get("ci_high")),
                                 p.get("status"), p.get("note") or ""])
                L.append(_md_table(["x", "y", "n", "r", "p", "p Holm", "CI low", "CI high", "status", "note"], rows))
            L.append("")
        elif t == "regression":
            L.append("- Formula: `%s`" % r.get("formula"))
            L.append("- Complete-case rows: n_complete=%s (n_total=%s, excluded missing=%s); rank=%s; df_resid=%s" % (
                _fv(r.get("n_complete")), _fv(r.get("n_total")), _fv(r.get("n_excluded_missing")),
                _fv(r.get("rank")), _fv(r.get("df_resid"))))
            enc = r.get("encoding") or {}
            for c, e in enc.items():
                L.append("- Categorical encoding `%s`: reference=`%s`, dummies=%s" % (
                    c, e.get("reference"), e.get("dummies")))
            L.append("")
            trows = []
            for term in r.get("terms", []):
                trows.append([term.get("term"), term.get("type"), _fv(term.get("coefficient")),
                              _fv(term.get("se")), _fv(term.get("t")), _fv(term.get("p")),
                              _fv(term.get("ci_low")), _fv(term.get("ci_high"))])
            L.append(_md_table(["term", "type", "coefficient", "SE", "t", "p", "CI low", "CI high"], trows))
            L.append("")
            L.append("- Model fit: R2=%s; adjusted R2=%s; F(%s, %s)=%s; F p-value=%s; residual sigma=%s" % (
                _fv(r.get("r2")), _fv(r.get("adj_r2")), _fv(r.get("f_df1")), _fv(r.get("f_df2")),
                _fv(r.get("f_statistic")), _fv(r.get("f_p_value")), _fv(r.get("sigma"))))
            rs = r.get("residual_shapiro") or {}
            cm = r.get("cooks_distance_max") or {}
            L.append("- Diagnostics: condition number=%s; Durbin-Watson=%s; residual Shapiro-Wilk (n=%s, status=%s) statistic=%s, p=%s; "
                     "max Cook's distance=%s at complete-case index %s" % (
                         _fv(r.get("condition_number")), _fv(r.get("durbin_watson")),
                         _fv(rs.get("n")), rs.get("status"), _fv(rs.get("statistic")), _fv(rs.get("p")),
                         _fv(cm.get("value")), _fv(cm.get("index"))))
            if r.get("dropped_terms"):
                L.append("- Dropped terms (constant/collinear): %s" % json.dumps(r["dropped_terms"], ensure_ascii=False))
            if r.get("assumption_notes"):
                L.append("- Assumption notes: %s" % "; ".join(r["assumption_notes"]))
            L.append("")
        elif t == "sql":
            L.append("- Statement type: `%s`; params: `%s`" % (r.get("statement_type"), json.dumps(r.get("params"), ensure_ascii=False)))
            L.append("- Read-only connection: `%s`; database hash unchanged after query: `%s`" % (
                r.get("read_only_connection"), r.get("db_hash_unchanged")))
            L.append("- Columns: %s" % (", ".join("`%s`" % c for c in r.get("columns", [])) or "none"))
            L.append("- Rows returned: %s (max_rows=%s, truncated=%s); full result CSV: `%s`" % (
                _fv(r.get("row_count")), _fv(r.get("max_rows")), r.get("truncated"), r.get("result_csv")))
            L.append("")
            L.append("Query:")
            L.append("")
            L.append("```sql")
            L.append(str(r.get("query")))
            L.append("```")
            L.append("")
            prev = r.get("preview") or []
            if prev and r.get("columns"):
                L.append("Preview (%s row(s)):" % _fv(r.get("preview_row_count")))
                L.append("")
                rows = [[_fv(p.get(c)) for c in r["columns"]] for p in prev]
                L.append(_md_table(r["columns"], rows))
            L.append("")

    # 5 figures
    L.append("## 5. Figures")
    L.append("")
    figs = results.get("figures") or []
    ok_figs = [f for f in figs if f.get("status") == "ok"]
    if ok_figs:
        frows = []
        for f in ok_figs:
            svg = (f.get("files") or {}).get("svg", {}).get("path")
            png = (f.get("files") or {}).get("png", {}).get("path")
            csvp = (f.get("files") or {}).get("data_csv", {}).get("path")
            frows.append([f.get("id"), f.get("type"), f.get("title"), _fv(f.get("n")), f.get("aggregation"),
                          "[%s](%s)" % (svg, svg) if svg else "missing",
                          "[%s](%s)" % (png, png) if png else "missing",
                          "[%s](%s)" % (csvp, csvp) if csvp else "missing",
                          f.get("dataset"), (f.get("data_hash") or "")[:16]])
        L.append(_md_table(["id", "type", "title", "n", "aggregation", "SVG", "PNG", "plotted-data CSV",
                            "source dataset", "data hash (prefix)"], frows))
        for f in ok_figs:
            if f.get("notes"):
                L.append("- `%s` notes: %s" % (f.get("id"), "; ".join(str(n) for n in f["notes"])))
    else:
        L.append("_No figures were successfully generated._")
    failed_figs = [f for f in figs if f.get("status") != "ok"]
    if failed_figs:
        L.append("")
        L.append("Failed figures:")
        for f in failed_figs:
            e = f.get("error") or {}
            L.append("- `%s` (%s): required=%s; measured=%s; error=%s" % (
                f.get("id"), f.get("type"), e.get("required"), e.get("measured"), e.get("error")))
    L.append("")

    # 6 limitations & failures
    L.append("## 6. Limitations, uncertainties and failures")
    L.append("")
    if str(plan.get("plan_origin")) == "auto":
        L.append("- **Auto-generated exploratory plan**: analysis/plot choices are heuristic and exploratory, not confirmatory and not causal.")
    for u in results.get("uncertainty") or []:
        L.append("- Uncertainty: %s" % u)
    errs = results.get("errors") or []
    if errs:
        L.append("- Recorded failures/errors (%d):" % len(errs))
        for e in errs:
            L.append("  - step=%s; required=%s; measured=%s; error=%s" % (
                e.get("step"), e.get("required"), e.get("measured"), e.get("error")))
    else:
        L.append("- No analysis or figure step failed in this run.")
    warns = results.get("warnings") or []
    if warns:
        L.append("- Warnings:")
        for w in warns:
            L.append("  - %s" % w)
    L.append("- Missing data were handled only by the rules recorded in the cleaning log (never silently imputed or dropped).")
    L.append("- Statistical assumptions were checked with Shapiro-Wilk (n<=5000 cap per group) and Levene; when assumptions were not met, rank-based tests were reported as primary, but no causal inference is made.")
    L.append("- Multiple comparisons are Holm-adjusted only where stated (pairwise post-hoc, correlation pairs within a method).")
    L.append("- SQL analyses run on read-only connections; truncated result sets are flagged in analysis_results.json and the CSV evidence.")
    L.append("")

    # 7 reproducibility
    L.append("## 7. Reproducibility")
    L.append("")
    L.append("```bash")
    L.append("%s" % results.get("reproduce_command"))
    L.append("```")
    L.append("")
    L.append("- Seed: `%s`; alpha: `%s`; effective plan: `analysis_plan.json`." % (
        _fv((results.get("config") or {}).get("seed")), _fv(ALPHA)))
    L.append("- Environment and package versions: `environment.json`; full step log: `run.log`; code copies: `code/analyze_case.py`, `code/finalize_result.py`.")
    L.append("- Quality checks: `quality_checks.json`; artifact hashes: `artifact_manifest.json`; final contract mapping: `result.json`.")
    L.append("- Case snapshot (case_id + verbatim output_contract): `case_snapshot.json`.")
    L.append("")
    L.append("## 8. Sources")
    L.append("")
    for s in results.get("datasets") or []:
        L.append("- Dataset `%s`: `<input_dir>/%s` (format=%s, table=%s, sha256=`%s`, bytes=%s, rows_raw=%s -> rows_cleaned=%s)" % (
            s.get("id"), s.get("path"), s.get("format"), s.get("table"), s.get("sha256"),
            _fv(s.get("bytes")), _fv(s.get("rows_raw")), _fv(s.get("rows_cleaned"))))
    for e in results.get("errors") or []:
        if e.get("step", "").startswith("load_dataset"):
            L.append("- Failed dataset load: step=%s; error=%s" % (e.get("step"), e.get("error")))
    L.append("")
    return "\n".join(L) + "\n"


def _step_detail_summary(step):
    d = step.get("details") or {}
    s = step.get("step", "")
    if s.startswith("filter"):
        if d.get("skipped"):
            return "skipped: %s" % d.get("reason")
        return "%s %s %r; removed=%s; evidence=%s" % (d.get("column"), d.get("op"), d.get("value"),
                                                      _fv(d.get("removed")), d.get("evidence"))
    if s == "deduplicate":
        if d.get("skipped"):
            return "skipped: %s" % d.get("reason")
        return "exact duplicates (all columns, keep first); removed=%s; evidence=%s" % (
            _fv(d.get("duplicates_removed")), d.get("evidence"))
    if s == "missing":
        if d.get("skipped"):
            return "skipped: %s" % d.get("reason")
        mode = d.get("mode")
        if mode in ("none", "report"):
            return "mode=%s; missing cells=%s" % (mode, _fv(d.get("missing_before")))
        if mode == "drop_rows":
            return "mode=drop_rows; removed=%s; eligible=%s; skipped=%s" % (
                _fv(d.get("removed")), d.get("eligible_columns"), [x.get("column") for x in d.get("skipped_columns", [])])
        if mode in ("mean", "median", "mode"):
            return "mode=%s; imputed=%s; skipped=%s" % (
                mode, [x.get("column") for x in d.get("imputations", [])], [x.get("column") for x in d.get("skipped", [])])
        return json.dumps(d, ensure_ascii=False)[:200]
    if s == "outliers":
        if d.get("skipped"):
            return "skipped: %s" % d.get("reason")
        ev = d.get("evidence") or d.get("flag_evidence")
        return "method=%s; action=%s; factor=%s; flagged cells=%s; removed rows=%s; evidence=%s" % (
            d.get("method"), d.get("action"), _fv(d.get("factor")),
            _fv(d.get("total_flagged_cells")), _fv(d.get("removed_rows")), ev)
    return json.dumps(d, ensure_ascii=False)[:200]


def markdown_to_html(md_text, title):
    """Minimal HTML wrapper for the markdown report (headings, links, tables as pre blocks)."""
    import html as _html

    lines = md_text.splitlines()
    out = ["<!DOCTYPE html>", "<html lang=\"en\"><head><meta charset=\"utf-8\">",
           "<title>%s</title>" % _html.escape(title),
           "<style>body{font-family:sans-serif;max-width:1100px;margin:2em auto;padding:0 1em;line-height:1.45}"
           "table{border-collapse:collapse;margin:0.6em 0}td,th{border:1px solid #bbb;padding:3px 6px;font-size:0.9em}"
           "code,pre{background:#f5f5f5}pre{padding:0.6em;overflow-x:auto}</style></head><body>"]
    in_code = False
    code_buf = []
    table_buf = []
    list_open = False

    def flush_table():
        nonlocal table_buf
        if table_buf:
            out.append("<pre>" + _html.escape("\n".join(table_buf)) + "</pre>")
            table_buf = []

    def inline(text):
        t = _html.escape(text)
        t = re.sub(r"`([^`]+)`", r"<code>\1</code>", t)
        t = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"<a href=\"\2\">\1</a>", t)
        t = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", t)
        return t

    for ln in lines:
        if ln.strip().startswith("```"):
            flush_table()
            if in_code:
                out.append("<pre><code>" + _html.escape("\n".join(code_buf)) + "</code></pre>")
                code_buf = []
                in_code = False
            else:
                in_code = True
            continue
        if in_code:
            code_buf.append(ln)
            continue
        if ln.startswith("|"):
            table_buf.append(ln)
            continue
        flush_table()
        if list_open and not (ln.startswith("- ") or ln.startswith("  - ")):
            out.append("</ul>")
            list_open = False
        if ln.startswith("### "):
            out.append("<h3>%s</h3>" % inline(ln[4:]))
        elif ln.startswith("## "):
            out.append("<h2>%s</h2>" % inline(ln[3:]))
        elif ln.startswith("# "):
            out.append("<h1>%s</h1>" % inline(ln[2:]))
        elif ln.startswith("- ") or ln.startswith("  - "):
            if not list_open:
                out.append("<ul>")
                list_open = True
            out.append("<li>%s</li>" % inline(ln.strip()[2:]))
        elif ln.strip() == "":
            out.append("")
        else:
            out.append("<p>%s</p>" % inline(ln))
    flush_table()
    if list_open:
        out.append("</ul>")
    out.append("</body></html>")
    return "\n".join(out) + "\n"


# ===========================================================================
# quality checks
# ===========================================================================
def _read_csv_file(path):
    with open(path, "r", encoding="utf-8", newline="") as fh:
        rows = list(csv.reader(fh))
    if not rows:
        return [], []
    return rows[0], rows[1:]


def _num_in_range_token(text, token):
    return re.search(r"(?<![0-9.])" + re.escape(token) + r"(?![0-9])", text) is not None


def run_quality_checks(ctx):
    output_dir = ctx["output_dir"]
    input_dir = ctx["input_dir"]
    case = ctx["case"]
    inventory = ctx["inventory"]
    inv_by_path = ctx["inv_by_path"]
    plan = ctx["plan"]
    cleaning_log = ctx["cleaning_log"]
    results = ctx["results"]
    figures = ctx["figure_entries"]
    report_text = ctx["report_text"]
    manifest = ctx["manifest"]
    checks = []

    def add(cid, category, passed, detail):
        checks.append({"id": cid, "category": category, "passed": bool(passed), "detail": str(detail)})

    def run(cid, category, fn):
        try:
            passed, detail = fn()
        except Exception as exc:  # noqa: BLE001
            passed, detail = False, "check raised %s: %s" % (type(exc).__name__, exc)
        add(cid, category, passed, detail)

    def c_snapshot():
        snap, err = FR.load_json_safe(os.path.join(output_dir, "case_snapshot.json"))
        if err:
            return False, "case_snapshot.json unreadable: %s" % err
        want_id = case.get("case_id") if case.get("case_id") is not None else case.get("id")
        ok_id = snap.get("case_id") == want_id
        ok_contract = snap.get("output_contract") == case.get("output_contract", {})
        return ok_id and ok_contract, "case_id_preserved=%s output_contract_verbatim=%s" % (ok_id, ok_contract)
    run("case_snapshot_contract", "contract", c_snapshot)

    def c_inventory():
        inv, err = FR.load_json_safe(os.path.join(output_dir, "input_inventory.json"))
        if err:
            return False, "input_inventory.json unreadable: %s" % err
        files = inv.get("files", [])
        bad = [f.get("path") for f in files if f.get("status") != "ok"]
        bad_sha = [f.get("path") for f in files if not re.match(r"^[0-9a-f]{64}$", str(f.get("sha256") or ""))]
        ok = len(files) > 0 and not bad and not bad_sha and not inv.get("errors")
        return ok, "files=%d probe_errors=%s bad_sha=%s" % (len(files), bad, bad_sha)
    run("input_inventory_complete", "inventory", c_inventory)

    def c_source_hashes():
        problems = []
        for f in inventory.get("files", []):
            if f.get("status") != "ok":
                continue
            abs_p = os.path.join(input_dir, f.get("path", ""))
            if not os.path.isfile(abs_p):
                problems.append("missing source file %s" % f.get("path"))
                continue
            if sha256_file(abs_p) != f.get("sha256"):
                problems.append("hash changed since inventory: %s" % f.get("path"))
        for ds in results.get("datasets", []):
            inv = inv_by_path.get(ds.get("path"))
            if inv and inv.get("sha256") != ds.get("sha256"):
                problems.append("dataset %s sha mismatch with inventory" % ds.get("id"))
        return not problems, "problems=%s" % problems[:5]
    run("source_hashes_match", "provenance", c_source_hashes)

    def c_row_accounting():
        problems = []
        for ds_id, clog in (cleaning_log.get("datasets") or {}).items():
            raw = clog.get("rows_raw")
            prev = raw
            total_removed = 0
            if not isinstance(raw, int) or raw < 0:
                problems.append("%s: invalid rows_raw" % ds_id)
                continue
            for s in clog.get("steps", []):
                if s.get("rows_before") != prev:
                    problems.append("%s/%s: rows_before %s != previous %s" % (ds_id, s.get("step"), s.get("rows_before"), prev))
                if not isinstance(s.get("rows_after"), int) or s.get("rows_after") < 0 or s.get("rows_after") > s.get("rows_before", 0):
                    problems.append("%s/%s: invalid rows_after" % (ds_id, s.get("step")))
                if s.get("rows_before", 0) - s.get("rows_after", 0) != s.get("removed"):
                    problems.append("%s/%s: removed mismatch" % (ds_id, s.get("step")))
                total_removed += s.get("removed", 0)
                prev = s.get("rows_after")
            if prev != clog.get("rows_cleaned"):
                problems.append("%s: final %s != rows_cleaned %s" % (ds_id, prev, clog.get("rows_cleaned")))
            if raw - total_removed != clog.get("rows_cleaned"):
                problems.append("%s: raw-removed != rows_cleaned" % ds_id)
            if clog.get("removed_total") != raw - clog.get("rows_cleaned"):
                problems.append("%s: removed_total inconsistent" % ds_id)
            inv = inv_by_path.get(clog.get("source_path"))
            if inv and inv.get("status") == "ok":
                if clog.get("format") in ("csv", "tsv", "json") and inv.get("rows") is not None:
                    if int(inv["rows"]) != raw:
                        problems.append("%s: inventory rows %s != raw rows %s" % (ds_id, inv["rows"], raw))
                elif clog.get("format") == "xlsx":
                    sheets = inv.get("sheets") or []
                    sheet = clog.get("sheet")
                    match = [sh for sh in sheets if sh.get("name") == sheet] if sheet else (sheets[:1] if sheets else [])
                    if match and match[0].get("rows") is not None and int(match[0]["rows"]) != raw:
                        problems.append("%s: inventory sheet %s rows %s != raw rows %s" % (
                            ds_id, sheet, match[0]["rows"], raw))
        if not (cleaning_log.get("datasets") or {}):
            problems.append("no datasets in cleaning log")
        return not problems, "problems=%s" % problems[:8]
    run("row_accounting_consistent", "cleaning", c_row_accounting)

    def c_cleaned_matches():
        problems = []
        for ds_id, clog in (cleaning_log.get("datasets") or {}).items():
            rel = clog.get("cleaned_path")
            abs_p = os.path.join(output_dir, rel or "")
            if not rel or not os.path.isfile(abs_p):
                problems.append("%s: cleaned file missing" % ds_id)
                continue
            header, rows = _read_csv_file(abs_p)
            if header != clog.get("columns_final"):
                problems.append("%s: cleaned header != columns_final" % ds_id)
            if len(rows) != clog.get("rows_cleaned"):
                problems.append("%s: cleaned rows %d != rows_cleaned %s" % (ds_id, len(rows), clog.get("rows_cleaned")))
            if sha256_file(abs_p) != clog.get("cleaned_sha256"):
                problems.append("%s: cleaned sha256 mismatch" % ds_id)
        if not cleaning_log.get("datasets"):
            problems.append("no cleaned datasets")
        return not problems, "problems=%s" % problems[:8]
    run("cleaned_data_matches_log", "cleaning", c_cleaned_matches)

    def c_evidence_no_unrecorded():
        problems = []
        for ds_id, clog in (cleaning_log.get("datasets") or {}).items():
            steps = clog.get("steps", [])
            removed_sum = sum(s.get("removed", 0) for s in steps)
            if removed_sum != clog.get("removed_total"):
                problems.append("%s: sum(step removed) != removed_total" % ds_id)
            if clog.get("rows_raw") != clog.get("rows_cleaned") and removed_sum == 0:
                problems.append("%s: rows changed but no step recorded a removal" % ds_id)
            if clog.get("rows_raw") == clog.get("rows_cleaned") and removed_sum != 0:
                problems.append("%s: rows unchanged but steps report removals" % ds_id)
            for s in steps:
                d = s.get("details")
                if not isinstance(d, dict) or not d:
                    problems.append("%s/%s: missing details" % (ds_id, s.get("step")))
                    continue
                name = s.get("step", "")
                if name.startswith("filter") and not d.get("skipped"):
                    ev, rem = d.get("evidence"), d.get("removed", 0)
                    if rem > 0:
                        if not ev or not os.path.isfile(os.path.join(output_dir, ev)):
                            problems.append("%s/%s: evidence missing" % (ds_id, name))
                        else:
                            _, rows = _read_csv_file(os.path.join(output_dir, ev))
                            if len(rows) != rem:
                                problems.append("%s/%s: evidence rows %d != removed %s" % (ds_id, name, len(rows), rem))
                if name == "deduplicate" and not d.get("skipped"):
                    ev, rem = d.get("evidence"), d.get("duplicates_removed", 0)
                    if rem > 0:
                        if not ev or not os.path.isfile(os.path.join(output_dir, ev)):
                            problems.append("%s/dedup: evidence missing" % ds_id)
                        else:
                            _, rows = _read_csv_file(os.path.join(output_dir, ev))
                            if len(rows) != rem:
                                problems.append("%s/dedup: evidence rows %d != removed %s" % (ds_id, len(rows), rem))
                if name == "missing" and d.get("mode") == "drop_rows":
                    ev, rem = d.get("evidence"), d.get("removed", 0)
                    if rem > 0:
                        if not ev or not os.path.isfile(os.path.join(output_dir, ev)):
                            problems.append("%s/missing: evidence missing" % ds_id)
                        else:
                            _, rows = _read_csv_file(os.path.join(output_dir, ev))
                            if len(rows) != rem:
                                problems.append("%s/missing: evidence rows %d != removed %s" % (ds_id, len(rows), rem))
                if name == "outliers" and not d.get("skipped"):
                    if d.get("action") == "remove" and d.get("removed_rows", 0) > 0:
                        ev = d.get("evidence")
                        if not ev or not os.path.isfile(os.path.join(output_dir, ev)):
                            problems.append("%s/outliers: removal evidence missing" % ds_id)
                        else:
                            _, rows = _read_csv_file(os.path.join(output_dir, ev))
                            if len(rows) != d.get("removed_rows"):
                                problems.append("%s/outliers: evidence rows %d != removed %s" % (ds_id, len(rows), d.get("removed_rows")))
            for imp in clog.get("imputations", []):
                if imp.get("column") not in (clog.get("columns_final") or []):
                    problems.append("%s: imputed column %s not in final columns" % (ds_id, imp.get("column")))
                if not (isinstance(imp.get("filled"), int) and imp["filled"] > 0):
                    problems.append("%s: imputation filled count invalid" % ds_id)
        return not problems, "problems=%s" % problems[:8]
    run("no_unrecorded_cleaning", "cleaning", c_evidence_no_unrecorded)

    def c_finite_stats():
        problems = []

        def rec(obj, path):
            if isinstance(obj, dict):
                for k, v in obj.items():
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
                            problems.append("%s.%s non-finite" % (path, k))
                        if k in ("p", "p_holm", "f_p_value", "welch_p", "welch_p_holm",
                                 "mann_whitney_p", "mann_whitney_p_holm") and not (0.0 <= v <= 1.0):
                            problems.append("%s.%s=%s out of [0,1]" % (path, k, v))
                        if k in ("r", "r_value") and not (-1.0000001 <= v <= 1.0000001):
                            problems.append("%s.%s=%s out of [-1,1]" % (path, k, v))
                        if k in ("n", "n_used", "n_total", "n_complete", "row_count", "filled", "n_flagged") and v < 0:
                            problems.append("%s.%s negative" % (path, k))
                    elif isinstance(v, (dict, list)):
                        rec(v, "%s.%s" % (path, k))
                if obj.get("ci_low") is not None and obj.get("ci_high") is not None:
                    lo, hi = obj.get("ci_low"), obj.get("ci_high")
                    if isinstance(lo, (int, float)) and isinstance(hi, (int, float)) and lo > hi + 1e-9:
                        problems.append("%s CI low %s > high %s" % (path, lo, hi))
            elif isinstance(obj, list):
                for i, v in enumerate(obj):
                    if isinstance(v, (dict, list)):
                        rec(v, "%s[%d]" % (path, i))
        rec(results.get("analyses", []), "analyses")
        return not problems, "problems=%s" % problems[:8]
    run("finite_and_in_range_stats", "statistics", c_finite_stats)

    def c_analysis_steps():
        failed = [a.get("id") for a in results.get("analyses", []) if a.get("status") != "ok"]
        errs = results.get("errors") or []
        ok = not failed and not errs
        return ok, "analyses=%d failed=%s errors=%d" % (len(results.get("analyses", [])), failed, len(errs))
    run("analysis_steps_all_ok", "analysis", c_analysis_steps)

    def c_dataset_loads():
        load_errs = [e for e in results.get("errors", []) if str(e.get("step", "")).startswith("load_dataset")]
        loaded = results.get("datasets", [])
        planned = plan.get("datasets", [])
        ok = (not load_errs) and len(loaded) > 0 and len(loaded) >= len([d for d in planned if not d.get("load_failed")])
        return ok, "loaded=%d planned=%d load_errors=%d" % (len(loaded), len(planned), len(load_errs))
    run("datasets_loaded_without_errors", "ingest", c_dataset_loads)

    def c_figure_integrity():
        problems = []
        ids = {d.get("id") for d in results.get("datasets", [])}
        man_by_path = {f["path"]: f for f in manifest.get("files", []) if isinstance(f, dict) and f.get("path")}
        for f in figures:
            if f.get("status") != "ok":
                continue
            fid = f.get("id")
            files = f.get("files") or {}
            svg = (files.get("svg") or {}).get("path")
            png = (files.get("png") or {}).get("path")
            csvp = (files.get("data_csv") or {}).get("path")
            if not svg or not os.path.isfile(os.path.join(output_dir, svg)):
                problems.append("%s: svg missing" % fid)
            else:
                try:
                    tree = ET.parse(os.path.join(output_dir, svg))
                    root = tree.getroot()
                    if not str(root.tag).lower().endswith("svg"):
                        problems.append("%s: svg root tag %s" % (fid, root.tag))
                    draw_tags = {"path", "rect", "line", "circle", "ellipse", "polyline", "polygon", "use", "image"}
                    n_draw = sum(1 for el in root.iter() if str(el.tag).split("}")[-1] in draw_tags)
                    if n_draw < 1:
                        problems.append("%s: svg has no drawing elements" % fid)
                except Exception as exc:  # noqa: BLE001
                    problems.append("%s: svg parse failed: %s" % (fid, exc))
            if not png or not os.path.isfile(os.path.join(output_dir, png)):
                problems.append("%s: png missing" % fid)
            else:
                try:
                    with open(os.path.join(output_dir, png), "rb") as fh:
                        sig = fh.read(8)
                    if sig != b"\x89PNG\r\n\x1a\n":
                        problems.append("%s: png signature invalid" % fid)
                    _, plt = get_mpl(ctx.get("work_dir") or output_dir)
                    from matplotlib import image as mpimg
                    arr = mpimg.imread(os.path.join(output_dir, png))
                    if arr is None or getattr(arr, "size", 0) == 0 or arr.shape[0] < 10 or arr.shape[1] < 10:
                        problems.append("%s: png decoded empty/tiny" % fid)
                except Exception as exc:  # noqa: BLE001
                    problems.append("%s: png decode failed: %s" % (fid, exc))
            if not csvp or not os.path.isfile(os.path.join(output_dir, csvp)):
                problems.append("%s: plotted-data csv missing" % fid)
            else:
                _, rows = _read_csv_file(os.path.join(output_dir, csvp))
                if len(rows) < 1:
                    problems.append("%s: plotted-data csv has no rows" % fid)
                if sha256_file(os.path.join(output_dir, csvp)) != f.get("data_hash"):
                    problems.append("%s: plotted-data hash mismatch" % fid)
            if f.get("dataset") not in ids:
                problems.append("%s: source dataset not in results" % fid)
            src_inv = inv_by_path.get(f.get("source_path"))
            if not src_inv or src_inv.get("sha256") != f.get("source_sha256"):
                problems.append("%s: source file hash link mismatch" % fid)
            for key in ("svg", "png", "data_csv"):
                meta = files.get(key) or {}
                p = meta.get("path")
                if p:
                    mp = man_by_path.get(p)
                    if not mp:
                        problems.append("%s: %s not in manifest" % (fid, key))
                    else:
                        if mp.get("sha256") != meta.get("sha256") or mp.get("bytes") != meta.get("bytes"):
                            problems.append("%s: %s manifest hash/size mismatch" % (fid, key))
        return not problems, "figures_ok=%d problems=%s" % (sum(1 for f in figures if f.get("status") == "ok"), problems[:8])
    run("figure_files_and_source_links", "figures", c_figure_integrity)

    def c_figure_steps():
        failed = [f.get("id") for f in figures if f.get("status") != "ok"]
        n_ok = sum(1 for f in figures if f.get("status") == "ok")
        return not failed, "ok=%d failed=%s planned=%d" % (n_ok, failed, len(plan.get("plots", [])))
    run("figure_steps_all_ok", "figures", c_figure_steps)

    def c_report_links():
        problems = []
        for f in figures:
            if f.get("status") != "ok":
                continue
            for key in ("svg", "data_csv"):
                p = ((f.get("files") or {}).get(key) or {}).get("path")
                if p and p not in report_text:
                    problems.append("report missing link to %s" % p)
        for m in re.finditer(r"figures/[A-Za-z0-9_.\-]+", report_text):
            rel = m.group(0)
            if not os.path.isfile(os.path.join(output_dir, rel)):
                problems.append("report references missing figure file %s" % rel)
        for m in re.finditer(r"\]\(([^)]+)\)", report_text):
            target = m.group(1)
            if target.startswith("http") or target.startswith("#"):
                continue
            if not os.path.isfile(os.path.join(output_dir, target)):
                problems.append("report link target missing: %s" % target)
        return not problems, "problems=%s" % problems[:8]
    run("report_figure_links_exist", "report", c_report_links)

    def c_report_numbers():
        nums = collect_report_numbers(results.get("analyses", []))
        missing = []
        for label, val in nums:
            tok = fmt_num(val)
            if tok in ("NA", ""):
                continue
            if not _num_in_range_token(report_text, tok):
                missing.append((label, tok))
        ok = not missing and (len(nums) == 0 or len(nums) > 0)
        return ok, "numbers_checked=%d missing=%d examples=%s" % (len(nums), len(missing), missing[:6])
    run("report_numbers_derived_from_results", "report", c_report_numbers)

    def c_report_written():
        problems = []
        p = os.path.join(output_dir, "report.md")
        if not os.path.isfile(p) or os.path.getsize(p) < 100:
            problems.append("report.md missing or too small")
        cid = results.get("case_id")
        if cid and str(cid) not in report_text:
            problems.append("case_id not in report")
        if str(plan.get("plan_origin")) == "auto" and "AUTO-GENERATED EXPLORATORY PLAN" not in report_text:
            problems.append("auto plan label missing from report")
        if "## 1. Methods" not in report_text:
            problems.append("methods section missing")
        return not problems, "problems=%s" % problems
    run("report_written", "report", c_report_written)

    def c_required():
        required = list(CORE_ARTIFACTS) + ["case_snapshot.json", "artifact_manifest.json"]
        for rel in results.get("cleaned_data_files", []):
            required.append(rel)
        missing = [r for r in required if (not os.path.isfile(os.path.join(output_dir, r)) or os.path.getsize(os.path.join(output_dir, r)) == 0)]
        bad_json = []
        for name in sorted(os.listdir(output_dir)):
            if name.endswith(".json") and name != "result.json":
                obj, err = FR.load_json_safe(os.path.join(output_dir, name))
                if err:
                    bad_json.append("%s: %s" % (name, err))
        return (not missing and not bad_json), "missing=%s bad_json=%s" % (missing, bad_json)
    run("required_artifacts_exist", "artifacts", c_required)

    def c_manifest():
        problems = []
        files = manifest.get("files", [])
        listed = {f["path"]: f for f in files if isinstance(f, dict) and f.get("path")}
        for rel, meta in listed.items():
            abs_p = os.path.join(output_dir, rel)
            if not os.path.isfile(abs_p):
                problems.append("manifest path missing: %s" % rel)
                continue
            if sha256_file(abs_p) != meta.get("sha256") or os.path.getsize(abs_p) != meta.get("bytes"):
                problems.append("manifest hash/size mismatch: %s" % rel)
        on_disk = set()
        for root, dirs, names in os.walk(output_dir):
            dirs[:] = sorted(d for d in dirs if d not in ("__pycache__", ".ipynb_checkpoints"))
            for name in names:
                if name in ("artifact_manifest.json", "verification.json") or name.endswith(".tmp"):
                    continue
                on_disk.add(os.path.relpath(os.path.join(root, name), output_dir).replace(os.sep, "/"))
        unlisted = sorted(on_disk - set(listed.keys()))
        if unlisted:
            problems.append("files not listed in manifest: %s" % unlisted)
        return not problems, "manifest_entries=%d unlisted=%s problems=%s" % (len(listed), unlisted[:5], problems[:5])
    run("manifest_covers_artifacts", "artifacts", c_manifest)

    def c_contract():
        ctx2 = FR.collect_context(output_dir, manifest, results)
        problems = []
        contract = case.get("output_contract") or {}
        keys = FR._flatten_contract_keys(contract)
        for key, path in keys:
            cat, val = FR.map_key_value(key, ctx2)
            vals = val if isinstance(val, list) else [val]
            for v in vals:
                # quality_checks.json is this very check's output and is written immediately after
                pending_self = (v == "quality_checks.json" and cat == "quality")
                if not isinstance(v, str) or not (FR.rel_exists(output_dir, v) or pending_self):
                    problems.append("%s -> nonexistent %r" % (path, v))
                if v == "result.json":
                    problems.append("%s mapped to result.json" % path)
            if cat == "figures" and vals and not all(str(v).endswith((".svg", ".png", ".csv")) for v in vals):
                problems.append("%s figure mapping has non-figure path" % path)
            if cat == "figures" and not vals and any(f.get("status") == "ok" for f in figures):
                problems.append("%s figure mapping empty although figures exist" % path)
            if cat == "cleaned_data" and vals and not all(str(v).endswith(".csv") for v in vals):
                problems.append("%s cleaned_data mapping is not csv" % path)
            if cat == "statistics" and val != "analysis_results.json":
                problems.append("%s statistics mapping %r != analysis_results.json" % (path, val))
            if cat == "report" and not str(val).endswith((".md", ".html")):
                problems.append("%s report mapping %r" % (path, val))
            if cat == "quality" and val != "quality_checks.json":
                problems.append("%s quality mapping %r" % (path, val))
            if cat == "code" and (not vals or not all(str(v).endswith(".py") for v in vals)):
                problems.append("%s code mapping invalid: %r" % (path, val))
        return not problems, "contract_keys=%d problems=%s" % (len(keys), problems[:6])
    run("contract_mapping_resolvable", "contract", c_contract)

    def c_no_nan_json():
        problems = []
        for name in sorted(os.listdir(output_dir)):
            if not name.endswith(".json"):
                continue
            try:
                with open(os.path.join(output_dir, name), "r", encoding="utf-8") as fh:
                    txt = fh.read()
            except Exception as exc:  # noqa: BLE001
                problems.append("%s unreadable: %s" % (name, exc))
                continue
            if re.search(r"(:\s*|\[\s*)(NaN|-?Infinity)(\s*[,}\]])", txt):
                problems.append("%s contains NaN/Infinity literal" % name)
        return not problems, "problems=%s" % problems
    run("json_has_no_nan_tokens", "json", c_no_nan_json)

    def c_auto_label():
        if str(plan.get("plan_origin")) != "auto":
            return True, "explicit plan (auto labeling not required)"
        problems = []
        if results.get("plan_origin") != "auto":
            problems.append("results.plan_origin != auto")
        if "auto-generated" not in str(plan.get("notes", "")).lower():
            problems.append("plan notes missing auto-generated label")
        for a in plan.get("analyses", []):
            if a.get("auto") is not True or not a.get("note"):
                problems.append("analysis %s not labelled auto/exploratory" % a.get("id"))
        for p in plan.get("plots", []):
            if p.get("auto") is not True or not p.get("note"):
                problems.append("plot %s not labelled auto/exploratory" % p.get("id"))
        return not problems, "problems=%s" % problems[:6]
    run("auto_plan_labelled_exploratory", "plan", c_auto_label)

    def c_sql_safety():
        problems = []
        n_sql = 0
        for a in results.get("analyses", []):
            if a.get("type") != "sql" or a.get("status") != "ok":
                continue
            n_sql += 1
            r = a.get("result") or {}
            if r.get("read_only_connection") is not True:
                problems.append("%s: not read-only" % a.get("id"))
            if r.get("db_hash_unchanged") is not True:
                problems.append("%s: db hash changed" % a.get("id"))
            if r.get("statement_type") not in ("SELECT", "WITH", "PRAGMA", "EXPLAIN"):
                problems.append("%s: statement type %s" % (a.get("id"), r.get("statement_type")))
        return not problems, "sql_analyses=%d problems=%s" % (n_sql, problems)
    run("sql_read_only_and_unmodified", "sql", c_sql_safety)

    def c_checkpoint_state():
        state = ctx.get("state")
        if state is None:
            return True, "checkpoint state not requested by this direct quality-check fixture"
        steps = state.get("steps") or {}
        bad_ids = [key for key, step in steps.items()
                   if step.get("execution") not in ("computed", "skipped_verified", "failed")]
        bad_fp = state.get("semantic_fingerprint") != PS.canonical_hash({
            "datasets": plan.get("datasets"), "cleaning": plan.get("cleaning"),
            "analyses": plan.get("analyses"), "plots": plan.get("plots"),
        })
        expected_case_id = case.get("case_id") if case.get("case_id") is not None else case.get("id")
        return (state.get("case_id") == expected_case_id and not bad_ids and not bad_fp,
                "steps=%d resumed=%d bad_execution=%s plan_fingerprint_match=%s" %
                (len(steps), sum(s.get("execution") == "skipped_verified" for s in steps.values()),
                 bad_ids, not bad_fp))
    run("checkpoint_state_valid", "checkpoint", c_checkpoint_state)

    passed_n = sum(1 for c in checks if c["passed"])
    all_pass = bool(all(c["passed"] for c in checks)) if checks else False
    return {
        "schema_version": "1.0",
        "generated_by": "scripts/analyze_case.py",
        "analyzer_version": VERSION,
        "generated_at": utc_now(),
        "all_pass": all_pass,
        "checks": checks,
        "summary": {"total": len(checks), "passed": passed_n, "failed": len(checks) - passed_n,
                    "failed_ids": [c["id"] for c in checks if not c["passed"]]},
    }


# ===========================================================================
# manifest / profile / environment helpers
# ===========================================================================
def categorize_artifact(rel):
    base = os.path.basename(rel)
    if rel.startswith("figures/"):
        if base.endswith((".svg", ".png")):
            return "figure"
        if base.endswith(".csv"):
            return "figure_data"
        return "figure_other"
    if rel.startswith("evidence/"):
        return "evidence"
    if rel.startswith("code/"):
        return "code"
    if base.startswith("cleaned") and base.endswith(".csv"):
        return "cleaned_data"
    if base in ("report.md", "report.html"):
        return "report"
    if base == "run.log":
        return "log"
    special = {
        "input_inventory.json": "inventory",
        "analysis_plan.json": "plan",
        "data_profile.json": "profile",
        "cleaning_log.json": "cleaning_log",
        "analysis_results.json": "results",
        "quality_checks.json": "quality_checks",
        "environment.json": "environment",
        "case_snapshot.json": "case_snapshot",
        "result.json": "result",
    }
    if base in special:
        return special[base]
    if base.endswith(".json"):
        return "json_artifact"
    return "other"


def build_manifest(output_dir, figure_entries):
    files = []
    for root, dirs, names in os.walk(output_dir):
        dirs[:] = sorted(d for d in dirs if d not in ("__pycache__", ".ipynb_checkpoints"))
        for name in sorted(names):
            if name in ("artifact_manifest.json", "verification.json") or name.endswith(".tmp"):
                # verification.json is written by the independent verifier after
                # manifest validation; including it would create a hash cycle.
                continue
            abs_p = os.path.join(root, name)
            rel = os.path.relpath(abs_p, output_dir).replace(os.sep, "/")
            files.append({
                "path": rel,
                "sha256": sha256_file(abs_p),
                "bytes": os.path.getsize(abs_p),
                "category": categorize_artifact(rel),
            })
    files.sort(key=lambda f: f["path"])
    return {
        "schema_version": "1.0",
        "generated_by": "scripts/analyze_case.py",
        "analyzer_version": VERSION,
        "generated_at": utc_now(),
        "hash_algorithm": "sha256",
        "path_base": "relative to --output-dir",
        "file_count": len(files),
        "files": files,
        "figures": [
            {"id": f.get("id"), "type": f.get("type"), "title": f.get("title"),
             "status": f.get("status"), "dataset": f.get("dataset"),
             "source_path": f.get("source_path"), "source_sha256": f.get("source_sha256"),
             "columns_used": f.get("columns_used"), "aggregation": f.get("aggregation"),
             "n": f.get("n"), "notes": f.get("notes"),
             "data_hash": f.get("data_hash"), "plotted_data_csv": f.get("plotted_data_csv"),
             "files": f.get("files")}
            for f in figure_entries
        ],
        "excluded": ["artifact_manifest.json"],
    }


def build_profile(datasets):
    out = {
        "schema_version": "1.0",
        "generated_by": "scripts/analyze_case.py",
        "analyzer_version": VERSION,
        "generated_at": utc_now(),
        "description": "Raw input profile computed before cleaning: inferred column types, missing counts, non-numeric cells, unique counts.",
        "datasets": [],
    }
    for ds in datasets:
        type_counts = {}
        for t in ds["column_types"].values():
            type_counts[t] = type_counts.get(t, 0) + 1
        tables = []
        for t in ds.get("tables") or []:
            if isinstance(t, dict):
                tables.append({"name": t.get("name"), "type": t.get("type"), "rows": t.get("rows"),
                               "columns": t.get("columns")})
            else:
                tables.append({"name": str(t)})
        out["datasets"].append({
            "id": ds["id"],
            "path": ds["path"],
            "format": ds["format"],
            "table": ds.get("table"),
            "source": ds["source"],
            "sha256": ds["sha256"],
            "bytes": ds["bytes"],
            "rows": ds["raw_rows"],
            "cols": ds["raw_cols"],
            "column_types_summary": type_counts,
            "columns": [ds["column_meta"].get(c, {}) for c in ds["columns"]],
            "tables": tables,
            "warnings": ds.get("warnings", []),
        })
    return out


def collect_env(args):
    import importlib.metadata as md
    pkgs = {}
    for name in ("pandas", "numpy", "scipy", "matplotlib", "openpyxl"):
        try:
            pkgs[name] = md.version(name)
        except Exception:  # noqa: BLE001
            pkgs[name] = None
    return {
        "schema_version": "1.0",
        "generated_by": "scripts/analyze_case.py",
        "analyzer_version": VERSION,
        "generated_at": utc_now(),
        "python": sys.version.split()[0],
        "implementation": platform.python_implementation(),
        "os": platform.system(),
        "packages": pkgs,
        "cli": {
            "case": "<case>", "input_dir": "<input_dir>", "output_dir": "<output_dir>",
            "work_dir": "<work_dir>",
            "plan": os.path.basename(args.plan) if getattr(args, "plan", None) else None,
            "auto_plan": bool(getattr(args, "auto_plan", False)),
            "inspect_only": bool(getattr(args, "inspect_only", False)),
            "seed": int(getattr(args, "seed", 0)),
        },
        "network_used": False,
        "statsmodels_required": False,
        "notes": "All analyses use pandas/numpy/scipy/matplotlib/openpyxl only; OLS is implemented with numpy/scipy; SQL uses stdlib sqlite3 in read-only mode.",
    }


def write_code_copies(output_dir):
    code_dir = os.path.join(output_dir, "code")
    os.makedirs(code_dir, exist_ok=True)
    here = os.path.abspath(__file__)
    target = os.path.join(code_dir, "analyze_case.py")
    if os.path.abspath(target) != here:
        shutil.copyfile(here, target)
    for module in ("finalize_result.py", "pipeline_state.py", "verify_outputs.py"):
        src = os.path.join(SCRIPT_DIR, module)
        if os.path.isfile(src):
            shutil.copyfile(src, os.path.join(code_dir, module))


def _finalize_failure(output_dir, work_dir, case, case_path, message, step, logger, env):
    """Write honest failed artifacts, run finalize, return exit code 2."""
    case_id = None
    if isinstance(case, dict):
        case_id = case.get("case_id") if case.get("case_id") is not None else case.get("id")
    results = {
        "schema_version": "1.0",
        "case_id": case_id,
        "generated_at": utc_now(),
        "analyzer_version": VERSION,
        "status": "failed",
        "plan_origin": None,
        "datasets": [],
        "cleaned_data_files": [],
        "analyses": [],
        "figures": [],
        "errors": [{
            "step": step,
            "required": "readable, valid inputs to run the analysis",
            "measured": "fatal input error",
            "error": message,
        }],
        "warnings": [],
        "uncertainty": ["Run stopped at a fatal input error; no analysis results are claimed."],
        "change_records": [{"action": "analyze_case", "version": VERSION,
                            "details": {"fatal": True, "step": step, "message": message}}],
        "reproduce_command": "python3 scripts/analyze_case.py --case /input/case.json --input-dir /input --output-dir /app/output --work-dir /app/work --seed 0",
        "config": {"seed": None, "alpha": ALPHA, "inspect_only": False},
    }
    FR.write_json_atomic(os.path.join(output_dir, "analysis_results.json"), results)
    for name, default in (
        ("analysis_plan.json", {"schema_version": "1.0", "plan_origin": None, "plan_id": None,
                                "notes": "plan not produced due to fatal input error", "datasets": [],
                                "cleaning": {}, "analyses": [], "plots": []}),
        ("data_profile.json", {"schema_version": "1.0", "datasets": [],
                               "description": "profile not produced due to fatal input error"}),
        ("cleaning_log.json", {"schema_version": "1.0", "case_id": case_id, "datasets": {},
                               "totals": {"datasets": 0, "rows_raw": 0, "rows_cleaned": 0, "removed_total": 0},
                               "note": "cleaning not run due to fatal input error"}),
    ):
        p = os.path.join(output_dir, name)
        if not os.path.isfile(p):
            FR.write_json_atomic(p, default)
    quality = {
        "schema_version": "1.0",
        "generated_by": "scripts/analyze_case.py",
        "generated_at": utc_now(),
        "all_pass": False,
        "checks": [{"id": "fatal_input_error", "category": "fatal", "passed": False, "detail": message}],
        "summary": {"total": 1, "passed": 0, "failed": 1, "failed_ids": ["fatal_input_error"]},
    }
    FR.write_json_atomic(os.path.join(output_dir, "quality_checks.json"), quality)
    report = ("# Data Analysis Report — %s\n\n"
              "Run failed at step `%s`.\n\n"
              "- Status: `failed`\n"
              "- Error: %s\n\n"
              "No analysis results are claimed. See `analysis_results.json` and `run.log`.\n"
              % (case_id if case_id is not None else "unknown", step, message))
    with open(os.path.join(output_dir, "report.md"), "w", encoding="utf-8") as fh:
        fh.write(report)
    with open(os.path.join(output_dir, "report.html"), "w", encoding="utf-8") as fh:
        fh.write(markdown_to_html(report, "Data Analysis Report"))
    FR.write_json_atomic(os.path.join(output_dir, "environment.json"), env)
    logger.log("ERROR", "fatal input error at %s: %s" % (step, message))
    logger.write(os.path.join(output_dir, "run.log"))
    manifest_path = os.path.join(output_dir, "artifact_manifest.json")
    FR.write_json_atomic(manifest_path, build_manifest(output_dir, []))
    FR.finalize(case_path, os.path.join(output_dir, "analysis_results.json"),
                os.path.join(output_dir, "quality_checks.json"), manifest_path, output_dir)
    FR.write_json_atomic(manifest_path, build_manifest(output_dir, []))
    print("FATAL: %s" % message)
    return 2


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Core analysis engine for multistep scientific data analysis (synthetic-friendly, honest failure reporting).")
    parser.add_argument("--case", required=True, help="path to case.json")
    parser.add_argument("--input-dir", required=True, help="directory with input data files")
    parser.add_argument("--output-dir", required=True, help="directory for result artifacts")
    parser.add_argument("--work-dir", required=True, help="scratch directory (matplotlib cache, temp files)")
    parser.add_argument("--plan", default=None, help="explicit analysis plan JSON")
    parser.add_argument("--auto-plan", action="store_true", help="force deterministic auto-generated exploratory plan")
    parser.add_argument("--inspect-only", action="store_true", help="write inventory + profile only, then exit 0")
    parser.add_argument("--resume", action="store_true",
                        help="reuse only fingerprint-matched, artifact-hash-verified analysis/figure checkpoints")
    parser.add_argument("--seed", type=int, default=0, help="random seed (recorded; analyses are deterministic)")
    args = parser.parse_args(argv)

    import numpy as np

    input_dir = args.input_dir
    output_dir = args.output_dir
    work_dir = args.work_dir
    case_path = args.case
    os.makedirs(output_dir, exist_ok=True)
    os.makedirs(work_dir, exist_ok=True)
    stale_verification = os.path.join(output_dir, "verification.json")
    if os.path.isfile(stale_verification):
        shutil.copyfile(stale_verification, os.path.join(work_dir, "verification.previous.json"))
        os.remove(stale_verification)
    logger = RunLogger()
    logger.add_replacements({input_dir: "<input_dir>", output_dir: "<output_dir>",
                             work_dir: "<work_dir>", case_path: "<case_path>"})
    np.random.seed(args.seed)
    random.seed(args.seed)
    env = collect_env(args)
    logger.log("INFO", "start analyze_case.py v%s seed=%d inspect_only=%s auto_plan=%s" % (
        VERSION, args.seed, bool(args.inspect_only), bool(args.auto_plan)))
    write_code_copies(output_dir)

    try:
        case, case_err = FR.load_json_safe(case_path)
    except Exception as exc:  # noqa: BLE001
        case, case_err = None, "%s: %s" % (type(exc).__name__, exc)
    if case_err or not isinstance(case, dict):
        msg = "case.json unreadable or invalid: %s" % (case_err or "not a JSON object")
        return _finalize_failure(output_dir, work_dir, None, case_path, msg, "load_case", logger, env)
    case_id = case.get("case_id") if case.get("case_id") is not None else case.get("id")
    if not isinstance(case_id, str) or not case_id.strip():
        msg = "case.json has no usable case_id (found %r)" % (case_id,)
        return _finalize_failure(output_dir, work_dir, case, case_path, msg, "load_case", logger, env)
    FR.write_json_atomic(os.path.join(output_dir, "case_snapshot.json"), copy.deepcopy(case))
    contract = case.get("output_contract")
    logger.log("INFO", "case loaded case_id=%s output_contract_keys=%d" % (
        case_id, len(contract) if isinstance(contract, dict) else 0))

    inventory, inv_by_path = discover_inputs(input_dir, output_dir, work_dir, case_path, case, logger)
    FR.write_json_atomic(os.path.join(output_dir, "input_inventory.json"), inventory)
    logger.log("INFO", "input discovery: %d data file(s), explicit refs=%s" % (
        len(inventory["files"]), inventory.get("explicit_references")))

    # ---------------------------------------------------------------- inspect-only
    if args.inspect_only:
        specs = [{"id": f["id"], "path": f["path"], "format": f["format"],
                  "table": default_sqlite_table(f) if f.get("format") == "sqlite" else None}
                 for f in inventory["files"] if f.get("status") == "ok"][:12]
        datasets = []
        errs = []
        for spec in specs:
            try:
                datasets.append(load_dataset(spec, input_dir, inv_by_path, logger))
            except StepError as e:
                errs.append({"step": "load_dataset:%s" % spec.get("id"), **e.info})
        profile = build_profile(datasets)
        profile["errors"] = errs
        profile["note"] = "inspect-only mode: no plan, cleaning, analyses, figures or report were produced"
        FR.write_json_atomic(os.path.join(output_dir, "data_profile.json"), profile)
        FR.write_json_atomic(os.path.join(output_dir, "environment.json"), env)
        logger.log("INFO", "inspect-only complete: files=%d profiled=%d" % (len(inventory["files"]), len(datasets)))
        logger.write(os.path.join(output_dir, "run.log"))
        print("inspect-only: inventory=%d file(s), profiled=%d dataset(s); no analysis run" % (
            len(inventory["files"]), len(datasets)))
        return 0

    # ---------------------------------------------------------------- plan resolution
    explicit_plan = None
    plan_source = None
    try:
        if args.auto_plan:
            plan_source = "auto"
        elif args.plan:
            explicit_plan = load_plan_file(args.plan)
            plan_source = "explicit-file"
        elif isinstance(case.get("analysis_plan"), dict):
            explicit_plan = case["analysis_plan"]
            plan_source = "explicit-case"
        else:
            for cand in ("plan.json", "analysis_plan.json"):
                pp = os.path.join(input_dir, cand)
                if os.path.isfile(pp):
                    explicit_plan = load_plan_file(pp)
                    plan_source = "explicit-file"
                    break
            if explicit_plan is None:
                plan_source = "auto"
    except Exception as exc:  # noqa: BLE001
        msg = "analysis plan unreadable/invalid: %s: %s" % (type(exc).__name__, exc)
        return _finalize_failure(output_dir, work_dir, case, case_path, msg, "load_plan", logger, env)
    logger.log("INFO", "plan source=%s" % plan_source)

    ok_files = [f for f in inventory.get("files", []) if f.get("status") == "ok"]
    plan_pre = None
    if plan_source == "auto":
        dataset_specs = [{"id": f["id"], "path": f["path"], "format": f["format"],
                          "table": default_sqlite_table(f) if f.get("format") == "sqlite" else None,
                          "sheet": None}
                         for f in ok_files[:5]]
    else:
        try:
            plan_pre = normalize_explicit_plan(explicit_plan)
        except Exception as exc:  # noqa: BLE001
            msg = "analysis plan invalid: %s: %s" % (type(exc).__name__, exc)
            return _finalize_failure(output_dir, work_dir, case, case_path, msg, "load_plan", logger, env)
        if plan_pre.get("datasets"):
            dataset_specs = [dict(d) if isinstance(d, dict) else {"id": "dataset_%d" % (i + 1), "path": str(d)}
                             for i, d in enumerate(plan_pre["datasets"])]
        else:
            dataset_specs = [{"id": f["id"], "path": f["path"], "format": f["format"],
                              "table": default_sqlite_table(f) if f.get("format") == "sqlite" else None,
                              "sheet": None}
                             for f in ok_files[:5]]

    # ---------------------------------------------------------------- load datasets
    datasets = []
    dataset_errors = []
    used_ids = set()
    for i, spec in enumerate(dataset_specs):
        spec = dict(spec)
        raw_id = spec.get("id")
        base = slugify(raw_id, "dataset_%d" % (i + 1)) if raw_id else "dataset_%d" % (i + 1)
        spec["id"] = unique_name(base, used_ids)
        try:
            ds = load_dataset(spec, input_dir, inv_by_path, logger)
            datasets.append(ds)
        except StepError as e:
            dataset_errors.append({"step": "load_dataset:%s" % spec.get("id"), "dataset": spec.get("id"),
                                   "path": spec.get("path"), **e.info})
            logger.log("ERROR", "dataset load failed id=%s: %s" % (spec.get("id"), e.info["error"]))
        except Exception as e:  # noqa: BLE001
            dataset_errors.append({"step": "load_dataset:%s" % spec.get("id"), "dataset": spec.get("id"),
                                   "path": spec.get("path"), "required": "readable dataset",
                                   "measured": type(e).__name__, "error": str(e)})
            logger.log("ERROR", "dataset load crashed id=%s: %s" % (spec.get("id"), e))

    # write a preliminary effective plan even if all datasets failed
    if not datasets:
        plan_fail = plan_pre if plan_pre is not None else {
            "schema_version": "1.0", "plan_origin": "auto", "plan_id": "auto-failed",
            "notes": "auto plan could not be built because no dataset loaded",
            "datasets": [{"id": e.get("dataset"), "path": e.get("path"), "load_failed": True}
                         for e in dataset_errors],
            "cleaning": {}, "analyses": [], "plots": [],
        }
        plan_fail = copy.deepcopy(plan_fail)
        plan_fail["datasets"] = [{"id": e.get("dataset"), "path": e.get("path"), "load_failed": True,
                                  "error": e.get("error")} for e in dataset_errors]
        plan_fail["resolved_datasets"] = []
        FR.write_json_atomic(os.path.join(output_dir, "analysis_plan.json"), plan_fail)
        msg = "no dataset could be loaded (%d error(s)): %s" % (
            len(dataset_errors), "; ".join("%s: %s" % (e.get("step"), e.get("error")) for e in dataset_errors)
            or "no readable data files discovered")
        return _finalize_failure(output_dir, work_dir, case, case_path, msg, "load_datasets", logger, env)

    # ---------------------------------------------------------------- effective plan
    if plan_source == "auto":
        plan = build_auto_plan(datasets)
    else:
        plan = plan_pre
    plan["datasets"] = [
        {"id": ds["id"], "path": ds["path"], "format": ds["format"],
         "table": ds.get("table"), "sheet": ds.get("sheet")} for ds in datasets
    ] + [{"id": e.get("dataset"), "path": e.get("path"), "load_failed": True, "error": e.get("error")}
         for e in dataset_errors]
    if plan_source == "auto":
        plan["plan_origin"] = "auto"
    elif plan.get("plan_origin") not in ("auto", "explicit"):
        plan["plan_origin"] = "explicit"
    plan["primary_dataset"] = datasets[0]["id"]
    plan["resolved_datasets"] = [ds["id"] for ds in datasets]
    loaded_paths = {ds["path"] for ds in datasets}
    plan["skipped_discovered_files"] = [f["path"] for f in ok_files if f["path"] not in loaded_paths][:20]
    plan["effective_generated_at"] = utc_now()
    plan["analyzer_version"] = VERSION
    FR.write_json_atomic(os.path.join(output_dir, "analysis_plan.json"), plan)
    logger.log("INFO", "effective plan: origin=%s datasets=%d analyses=%d plots=%d" % (
        plan.get("plan_origin"), len(datasets), len(plan.get("analyses", [])), len(plan.get("plots", []))))

    # ---------------------------------------------------------------- profile (raw)
    profile = build_profile(datasets)

    # ---------------------------------------------------------------- cleaning
    cleaned_map = {}
    cleaning_datasets = {}
    cleaned_files = []
    cleaning_errors = []
    cleaning_warnings = []
    cleaning_cfg = plan.get("cleaning") or {}
    for i, ds in enumerate(datasets):
        res = clean_dataset(ds, cleaning_cfg, ds["id"], i == 0, output_dir, logger)
        clog = res["log"]
        cleaning_datasets[ds["id"]] = clog
        cleaned_files.append(res["cleaned_rel"])
        cleaned_map[ds["id"]] = {
            "id": ds["id"], "path": ds["path"], "abs_path": ds["abs_path"], "format": ds["format"],
            "sha256": ds["sha256"], "bytes": ds["bytes"], "source": ds["source"],
            "df": res["df"], "column_types": res["column_types"], "cleaned_rel": res["cleaned_rel"],
        }
        for e in clog.get("errors", []):
            cleaning_errors.append({"dataset": ds["id"], **e})
            logger.log("ERROR", "cleaning %s: %s" % (ds["id"], e.get("error")))
        for w in clog.get("warnings", []):
            cleaning_warnings.append("%s: %s" % (ds["id"], w))
    cleaning_log = {
        "schema_version": "1.0",
        "case_id": case_id,
        "generated_at": utc_now(),
        "analyzer_version": VERSION,
        "cleaning_config": cleaning_cfg,
        "datasets": cleaning_datasets,
        "totals": {
            "datasets": len(cleaning_datasets),
            "rows_raw": int(sum(c["rows_raw"] for c in cleaning_datasets.values())),
            "rows_cleaned": int(sum(c["rows_cleaned"] for c in cleaning_datasets.values())),
            "removed_total": int(sum(c["removed_total"] for c in cleaning_datasets.values())),
        },
        "no_silent_changes": True,
        "notes": "Every row removal, imputation and winsorization is recorded per dataset with row counts, rules and thresholds; removed rows are preserved in evidence CSVs; cleaned tables are written as CSV.",
    }
    FR.write_json_atomic(os.path.join(output_dir, "cleaning_log.json"), cleaning_log)
    profile["cleaned"] = [
        {"id": ds["id"], "cleaned_path": cleaning_datasets[ds["id"]]["cleaned_path"],
         "rows_cleaned": cleaning_datasets[ds["id"]]["rows_cleaned"],
         "removed_total": cleaning_datasets[ds["id"]]["removed_total"],
         "columns_final": cleaning_datasets[ds["id"]]["columns_final"],
         "column_types_final": cleaning_datasets[ds["id"]]["column_types_final"]}
        for ds in datasets
    ]
    profile["generated_at"] = utc_now()
    FR.write_json_atomic(os.path.join(output_dir, "data_profile.json"), profile)

    # ---------------------------------------------------------------- analyses
    code_fingerprint = PS.canonical_hash({
        "analyze_case.py": sha256_file(os.path.abspath(__file__)),
        "pipeline_state.py": sha256_file(os.path.abspath(PS.__file__)),
    })
    checkpoints = PS.CheckpointManager(work_dir, output_dir, case_id, plan, VERSION,
                                       resume=bool(args.resume), code_fingerprint=code_fingerprint)
    analyses_out = []
    errors = list(dataset_errors) + cleaning_errors
    warnings = list(cleaning_warnings)
    for idx, spec in enumerate(plan.get("analyses") or []):
        if not isinstance(spec, dict):
            spec = {"id": "analysis_%d" % (idx + 1), "type": "unknown", "raw_spec": spec}
        aid = spec.get("id") or ("analysis_%d" % (idx + 1))
        rec = {
            "id": aid, "type": spec.get("type"), "dataset": spec.get("dataset"),
            "params": {k: v for k, v in spec.items() if k not in ("id", "type", "dataset")},
            "auto": bool(spec.get("auto", False)), "status": "ok",
        }
        fingerprint = checkpoints.fingerprint("analysis", spec, cleaned_map, output_dir)
        cached = checkpoints.load("analysis", aid, fingerprint)
        if cached is not None:
            rec = cached
            analyses_out.append(rec)
            logger.log("INFO", "analysis %s skipped_verified from checkpoint" % aid)
            continue
        t0 = time.time()
        try:
            atype, ds_used, result = run_analysis(spec, cleaned_map, output_dir)
            rec.update({"type": atype, "dataset": ds_used, "result": result, "status": "ok"})
            logger.log("INFO", "analysis %s (%s) ok" % (aid, atype))
        except StepError as e:
            rec.update({"status": "failed", "error": e.info})
            errors.append({"step": "analysis:%s" % aid, "analysis_id": aid, "type": spec.get("type"), **e.info})
            logger.log("ERROR", "analysis %s failed: %s" % (aid, e.info["error"]))
        except Exception as e:  # noqa: BLE001
            info = {"required": "successful execution of %s analysis" % spec.get("type"),
                    "measured": type(e).__name__, "error": str(e)}
            rec.update({"status": "failed", "error": info})
            errors.append({"step": "analysis:%s" % aid, "analysis_id": aid, "type": spec.get("type"), **info})
            logger.log("ERROR", "analysis %s crashed: %s: %s" % (aid, type(e).__name__, e))
        rec["elapsed_sec"] = round(time.time() - t0, 4)
        rec["checkpoint_status"] = "computed"
        checkpoints.save("analysis", aid, fingerprint, rec)
        analyses_out.append(rec)

    # ---------------------------------------------------------------- figures
    figures_out = []
    used_fig_ids = set()
    for idx, spec in enumerate(plan.get("plots") or []):
        if not isinstance(spec, dict):
            spec = {"id": "figure_%d" % (idx + 1), "type": "unknown"}
        raw_id = spec.get("id") or ("figure_%d" % (idx + 1))
        fid = unique_name(slugify(raw_id, "figure_%d" % (idx + 1)), used_fig_ids)
        spec2 = dict(spec)
        spec2["id"] = fid
        fingerprint = checkpoints.fingerprint("figure", spec2, cleaned_map, output_dir)
        cached = checkpoints.load("figure", fid, fingerprint)
        if cached is not None:
            figures_out.append(cached)
            logger.log("INFO", "figure %s skipped_verified from checkpoint" % fid)
            continue
        t0 = time.time()
        try:
            rec = make_figure(spec2, cleaned_map, output_dir, work_dir)
            rec["auto"] = bool(spec.get("auto", False))
            rec["elapsed_sec"] = round(time.time() - t0, 4)
            logger.log("INFO", "figure %s (%s) ok: n=%s" % (fid, rec.get("type"), rec.get("n")))
        except StepError as e:
            rec = {"id": fid, "type": spec.get("type"), "dataset": spec.get("dataset"),
                   "auto": bool(spec.get("auto", False)), "status": "failed", "error": e.info}
            errors.append({"step": "figure:%s" % fid, "figure_id": fid, "type": spec.get("type"), **e.info})
            logger.log("ERROR", "figure %s failed: %s" % (fid, e.info["error"]))
        except Exception as e:  # noqa: BLE001
            info = {"required": "successful figure rendering", "measured": type(e).__name__, "error": str(e)}
            rec = {"id": fid, "type": spec.get("type"), "dataset": spec.get("dataset"),
                   "auto": bool(spec.get("auto", False)), "status": "failed", "error": info}
            errors.append({"step": "figure:%s" % fid, "figure_id": fid, "type": spec.get("type"), **info})
            logger.log("ERROR", "figure %s crashed: %s: %s" % (fid, type(e).__name__, e))
        rec["checkpoint_status"] = "computed"
        checkpoints.save("figure", fid, fingerprint, rec)
        figures_out.append(rec)

    # ---------------------------------------------------------------- uncertainty & results
    uncertainty = []
    if plan.get("plan_origin") == "auto":
        uncertainty.append("Plan was auto-generated by deterministic heuristics (exploratory, not confirmatory, not causal).")
    for a in analyses_out:
        if a.get("status") != "ok":
            continue
        r = a.get("result") or {}
        if a.get("type") == "group_compare" and not (r.get("assumptions") or {}).get("assumptions_met", False):
            uncertainty.append("Analysis %s: parametric assumptions not met at alpha=0.05; primary test is %s." % (
                a.get("id"), r.get("primary_test")))
        if a.get("type") == "regression":
            if (r.get("residual_shapiro") or {}).get("p") is not None and r["residual_shapiro"]["p"] < ALPHA:
                uncertainty.append("Analysis %s: residual normality not supported by Shapiro-Wilk (p<0.05); inference is approximate." % a.get("id"))
            if r.get("dropped_terms"):
                uncertainty.append("Analysis %s: collinear/constant terms dropped: %s." % (
                    a.get("id"), [d.get("term") for d in r["dropped_terms"]]))
        if a.get("type") == "sql" and r.get("truncated"):
            uncertainty.append("Analysis %s: SQL result truncated at max_rows=%s." % (a.get("id"), r.get("max_rows")))
    for ds in datasets:
        clog = cleaning_datasets[ds["id"]]
        if clog["rows_raw"] != clog["rows_cleaned"]:
            uncertainty.append("Dataset %s: %d of %d rows removed by the cleaning rules recorded in cleaning_log.json." % (
                ds["id"], clog["removed_total"], clog["rows_raw"]))
        if clog.get("imputations"):
            uncertainty.append("Dataset %s: %d column(s) imputed (%s); imputation is a modeling assumption." % (
                ds["id"], len(clog["imputations"]), [i["column"] for i in clog["imputations"]]))
        for w in ds.get("warnings", []):
            uncertainty.append("Dataset %s: %s" % (ds["id"], w))

    repro = ("python3 scripts/analyze_case.py --case /input/case.json --input-dir /input "
             "--output-dir /app/output --work-dir /app/work --seed %d" % args.seed)
    if plan_source == "auto":
        repro += " --auto-plan"
    elif args.plan:
        repro += " --plan %s" % os.path.basename(args.plan)

    results = {
        "schema_version": "1.0",
        "case_id": case_id,
        "generated_at": utc_now(),
        "analyzer_version": VERSION,
        "status": "success" if not errors else "partial",
        "plan_origin": plan.get("plan_origin"),
        "plan_id": plan.get("plan_id"),
        "datasets": [{
            "id": ds["id"], "path": ds["path"], "format": ds["format"], "table": ds.get("table"),
            "sheet": ds.get("sheet"), "sha256": ds["sha256"], "bytes": ds["bytes"], "source": ds["source"],
            "rows_raw": ds["raw_rows"], "rows_cleaned": cleaning_datasets[ds["id"]]["rows_cleaned"],
            "removed_total": cleaning_datasets[ds["id"]]["removed_total"],
            "cleaned_path": cleaning_datasets[ds["id"]]["cleaned_path"],
        } for ds in datasets],
        "cleaned_data_files": cleaned_files,
        "checkpoint_state": "state.json",
        "analyses": analyses_out,
        "figures": figures_out,
        "errors": errors,
        "warnings": warnings,
        "uncertainty": uncertainty,
        "change_records": [{
            "action": "analyze_case", "actor": "scripts/analyze_case.py", "version": VERSION,
            "details": {
                "plan_origin": plan.get("plan_origin"), "plan_id": plan.get("plan_id"),
                "seed": args.seed, "alpha": ALPHA,
                "datasets_loaded": [ds["id"] for ds in datasets],
                "dataset_load_errors": len(dataset_errors),
                "cleaning_rows": {k: {"raw": v["rows_raw"], "cleaned": v["rows_cleaned"]} for k, v in cleaning_datasets.items()},
            },
        }],
        "config": {
            "seed": args.seed, "alpha": ALPHA, "plan_source": plan_source,
            "cli_plan_file": os.path.basename(args.plan) if args.plan else None,
            "auto_plan_flag": bool(args.auto_plan), "inspect_only": False,
            "resume_requested": bool(args.resume),
        },
        "reproduce_command": repro,
    }
    FR.write_json_atomic(os.path.join(output_dir, "analysis_results.json"), results)

    # ---------------------------------------------------------------- report, env, log, manifest, quality, finalize
    report_text = build_report(case, plan, inventory, profile, cleaning_log, results, env)
    with open(os.path.join(output_dir, "report.md"), "w", encoding="utf-8") as fh:
        fh.write(report_text)
    with open(os.path.join(output_dir, "report.html"), "w", encoding="utf-8") as fh:
        fh.write(markdown_to_html(report_text, "Data Analysis Report - %s" % case_id))
    FR.write_json_atomic(os.path.join(output_dir, "environment.json"), env)
    logger.log("INFO", "artifacts written: analyses=%d figures_ok=%d errors=%d" % (
        len(analyses_out), sum(1 for f in figures_out if f.get("status") == "ok"), len(errors)))
    logger.write(os.path.join(output_dir, "run.log"))

    manifest_path = os.path.join(output_dir, "artifact_manifest.json")
    manifest = build_manifest(output_dir, figures_out)
    FR.write_json_atomic(manifest_path, manifest)

    qc = run_quality_checks({
        "output_dir": output_dir, "input_dir": input_dir, "work_dir": work_dir,
        "case": case, "inventory": inventory, "inv_by_path": inv_by_path, "plan": plan,
        "cleaning_log": cleaning_log, "results": results, "figure_entries": figures_out,
        "report_text": report_text, "manifest": manifest, "state": checkpoints.state,
    })
    quality_path = os.path.join(output_dir, "quality_checks.json")
    FR.write_json_atomic(quality_path, qc)
    checkpoints.complete("quality_all_pass" if qc["all_pass"] else "quality_failed")
    logger.log("INFO", "quality checks: %d/%d passed, all_pass=%s, failed=%s" % (
        qc["summary"]["passed"], qc["summary"]["total"], qc["all_pass"], qc["summary"]["failed_ids"]))

    code, result, msg = FR.finalize(
        case_path, os.path.join(output_dir, "analysis_results.json"), quality_path, manifest_path, output_dir)
    logger.log("INFO", "finalize_result: %s" % msg)
    logger.write(os.path.join(output_dir, "run.log"))

    final_status = (result or {}).get("status")
    checkpoints.complete(final_status or "partial", os.path.join(output_dir, "result.json"))
    # state.json now contains the final result hash; only then freeze manifest.
    manifest = build_manifest(output_dir, figures_out)
    FR.write_json_atomic(manifest_path, manifest)
    print("analyze_case.py done: case_id=%s status=%s analyses=%d figures_ok=%d errors=%d quality_all_pass=%s" % (
        case_id, final_status, len(analyses_out),
        sum(1 for f in figures_out if f.get("status") == "ok"), len(errors), qc["all_pass"]))
    if final_status == "success" and code == 0:
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
