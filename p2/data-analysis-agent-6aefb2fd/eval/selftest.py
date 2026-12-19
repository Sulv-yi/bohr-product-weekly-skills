#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Synthetic CLI-level selftest for the multistep data-analysis engine.

ALL DATA IN THIS SUITE IS SYNTHETIC. Fixtures are generated on the fly inside
temporary directories; no official case, no official dataset (Concrete, Iris,
Wine) and no official result is used, and no benchmark score is claimed.

Run:
    python3 eval/selftest.py            # full suite, writes eval/selftest_result.json
    python3 eval/selftest.py --keep     # keep temp dirs for debugging
Exit code 0 only if every case and every assertion passes.
"""
from __future__ import annotations

import csv
import datetime
import hashlib
import itertools
import json
import math
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import traceback

import numpy as np
import scipy.stats as st

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "analyze_case.py")
FINALIZER = os.path.join(ROOT, "scripts", "finalize_result.py")
RESULT_JSON = os.path.join(ROOT, "eval", "selftest_result.json")
REQUIREMENTS = os.path.join(ROOT, "requirements.txt")


# ===========================================================================
# harness
# ===========================================================================
class Ctx:
    def __init__(self, root):
        self.root = root
        self.cases = []
        self.current = None
        self.total_assertions = 0
        self.total_failed = 0
        self.tmp_roots = [root]

    def scrub(self, text):
        s = str(text)
        for p in sorted(self.tmp_roots, key=len, reverse=True):
            if p:
                s = s.replace(p, "<tmp>")
        return s

    def begin(self, cid, title):
        self.current = {"id": cid, "title": title, "assertions": 0, "passed": 0,
                        "failed": 0, "metrics": {}, "status": "pass"}

    def end(self):
        c = self.current
        c["status"] = "pass" if c["failed"] == 0 and c["assertions"] > 0 else "fail"
        self.cases.append(c)
        print("  [%s] %s: %d/%d assertions, status=%s" % (
            c["id"], c["title"], c["passed"], c["assertions"], c["status"]))
        self.current = None

    def check(self, cond, msg):
        c = self.current
        c["assertions"] += 1
        self.total_assertions += 1
        if cond:
            c["passed"] += 1
        else:
            c["failed"] += 1
            self.total_failed += 1
            print("      FAIL [%s]: %s" % (c["id"], self.scrub(msg)))

    def near(self, got, want, tol, msg):
        ok = (got is not None and want is not None and
              isinstance(got, (int, float)) and isinstance(want, (int, float)) and
              abs(float(got) - float(want)) <= tol)
        self.check(ok, "%s (got=%r want=%r tol=%r)" % (msg, got, want, tol))

    def metric(self, key, val):
        self.current["metrics"][key] = val


def run_case(ctx, cid, title, fn):
    ctx.begin(cid, title)
    try:
        fn(ctx)
    except Exception as exc:  # noqa: BLE001
        ctx.check(False, "case raised %s: %s" % (type(exc).__name__, exc))
        traceback.print_exc()
    ctx.end()


def make_env(ctx, name):
    base = os.path.join(ctx.root, name)
    for sub in ("in", "out", "work"):
        os.makedirs(os.path.join(base, sub), exist_ok=True)
    return base, os.path.join(base, "in"), os.path.join(base, "out"), os.path.join(base, "work")


def write_text(path, text, encoding="utf-8"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding=encoding, newline="") as fh:
        fh.write(text)


def write_bytes(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)


def write_csv(path, header, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        for r in rows:
            w.writerow(r)


def read_csv(path):
    with open(path, "r", encoding="utf-8", newline="") as fh:
        rows = list(csv.reader(fh))
    if not rows:
        return [], []
    return rows[0], rows[1:]


def load_json(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fmt6(x):
    """Same formatting rule as analyze_case.fmt_num (for report traceability checks)."""
    if x is None:
        return "NA"
    if isinstance(x, bool):
        return str(x)
    if isinstance(x, int):
        return str(x)
    if isinstance(x, float):
        if x == int(x) and abs(x) < 1e15:
            return str(int(x))
        return ("{:.6g}").format(x)
    return str(x)


def has_token(text, tok):
    return re.search(r"(?<![0-9.])" + re.escape(tok) + r"(?![0-9])", text) is not None


def run_cli(args, timeout=300):
    t0 = time.time()
    r = subprocess.run([sys.executable] + args, capture_output=True, text=True, timeout=timeout)
    r.elapsed = time.time() - t0
    return r


def run_analyze(case_path, input_dir, output_dir, work_dir, plan=None, extra=None, timeout=300):
    args = [SCRIPT, "--case", case_path, "--input-dir", input_dir,
            "--output-dir", output_dir, "--work-dir", work_dir, "--seed", "0"]
    if plan is not None:
        args += ["--plan", plan]
    if extra:
        args += list(extra)
    return run_cli(args, timeout=timeout)


def run_finalize(case_path, output_dir, results=None, quality=None, manifest=None):
    args = [FINALIZER, "--case", case_path,
            "--results", results or os.path.join(output_dir, "analysis_results.json"),
            "--quality", quality or os.path.join(output_dir, "quality_checks.json"),
            "--manifest", manifest or os.path.join(output_dir, "artifact_manifest.json"),
            "--output-dir", output_dir]
    return run_cli(args)


def holm_ref(ps):
    m = len(ps)
    order = sorted(range(m), key=lambda i: ps[i])
    adj = [None] * m
    running = 0.0
    for rank, i in enumerate(order):
        v = min(1.0, (m - rank) * ps[i])
        running = max(running, v)
        adj[i] = running
    return adj


def cohen_d_ref(a, b):
    a = np.asarray(a, float)
    b = np.asarray(b, float)
    n1, n2 = len(a), len(b)
    sp2 = ((n1 - 1) * a.var(ddof=1) + (n2 - 1) * b.var(ddof=1)) / (n1 + n2 - 2)
    return (a.mean() - b.mean()) / math.sqrt(sp2)


def manual_ols(X, y):
    X = np.asarray(X, float)
    y = np.asarray(y, float)
    n, p = X.shape
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    resid = y - X @ beta
    sse = float(np.sum(resid ** 2))
    sst = float(np.sum((y - y.mean()) ** 2))
    mse = sse / (n - p)
    xtx_inv = np.linalg.inv(X.T @ X)
    se = np.sqrt(np.diag(xtx_inv) * mse)
    tvals = beta / se
    pvals = 2 * st.t.sf(np.abs(tvals), n - p)
    r2 = 1 - sse / sst
    adj = 1 - (1 - r2) * (n - 1) / (n - p)
    F = ((sst - sse) / (p - 1)) / mse
    Fp = float(st.f.sf(F, p - 1, n - p))
    h = np.diag(X @ xtx_inv @ X.T)
    cook = resid ** 2 / (p * mse) * h / (1 - h) ** 2
    dw = float(np.sum(np.diff(resid) ** 2) / sse)
    return {"beta": beta, "se": se, "t": tvals, "p": pvals, "r2": r2, "adj": adj,
            "F": F, "Fp": Fp, "dw": dw, "cook_max": float(np.max(cook)),
            "cond": float(np.linalg.cond(X))}


def contract_ok(ctx, result, contract, case_id):
    ctx.check(result.get("case_id") == case_id, "result.case_id preserved: %r" % result.get("case_id"))
    ctx.check(result.get("output_contract") == contract, "result.output_contract preserved verbatim")
    if isinstance(contract, dict):
        ctx.check(set(contract.keys()).issubset(set(result.keys())), "all output_contract keys promoted")


# ===========================================================================
# shared synthetic fixtures
# ===========================================================================
def main_fixture():
    header = ["id", "species", "x", "y", "age", "note"]
    rows = []
    base = {"S1": 10.0, "S2": 12.0, "S3": 14.5}
    for si, sp in enumerate(["S1", "S2", "S3"]):
        for j in range(12):
            idx = len(rows)
            x = round(base[sp] + j * 0.5 + (j % 3) * 0.1, 3)
            y = round(2.0 + 1.5 * x + ((j % 4) - 1.5) * 0.8 + si * 0.25, 3)
            age = 20 + (j % 5) * 3 + si
            note = ["low", "mid", "high"][j % 3]
            rows.append([idx, sp, x, y, age, note])
    rows[3][2] = ""                 # missing x
    rows[4][3] = round(rows[4][3] + 200.0, 3)  # very large y outlier
    rows[7][4] = 15                 # age < 20 -> filtered out
    rows.append(list(rows[0]))      # exact duplicate
    return header, rows


def main_expected_cleaned():
    header, rows = main_fixture()
    parsed = []
    for r in rows:
        parsed.append({
            "id": str(r[0]), "species": r[1],
            "x": None if r[2] == "" else float(r[2]),
            "y": float(r[3]), "age": float(r[4]), "note": r[5],
        })
    parsed = [d for d in parsed if d["age"] >= 20]
    seen = set()
    deduped = []
    for d in parsed:
        key = tuple(d[k] for k in header)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(d)
    xs = [d["x"] for d in deduped if d["x"] is not None]
    med = float(np.median(xs))
    for d in deduped:
        if d["x"] is None:
            d["x"] = med
    return deduped, med


MAIN_PLAN = {
    "schema_version": "1.0",
    "plan_id": "selftest-main",
    "plan_origin": "explicit",
    "datasets": [{"id": "main", "path": "data.csv", "format": "csv"}],
    "cleaning": {
        "deduplicate": True,
        "missing": {"mode": "median", "columns": ["x"], "max_fraction": 0.5},
        "outliers": {"method": "iqr", "action": "flag", "factor": 1.5, "columns": ["y"]},
        "filters": [{"column": "age", "op": ">=", "value": 20}],
        "rename": {},
        "coerce_numeric": True,
    },
    "analyses": [
        {"id": "desc", "type": "descriptive", "dataset": "main",
         "columns": ["x", "y", "species", "note"]},
        {"id": "grp_x", "type": "group_compare", "dataset": "main", "value": "x", "group": "species"},
        {"id": "corr", "type": "correlation", "dataset": "main", "columns": ["x", "y"], "method": "both"},
        {"id": "reg", "type": "regression", "dataset": "main", "response": "y",
         "predictors": ["x", "age"], "categorical": ["species"]},
    ],
    "plots": [
        {"id": "hist_x", "type": "histogram", "dataset": "main", "x": "x", "group": "species", "bins": 10},
        {"id": "box_x", "type": "box", "dataset": "main", "x": "x", "group": "species"},
        {"id": "bar_grp", "type": "bar", "dataset": "main", "x": "species", "y": "y",
         "agg": "mean", "error": "sem"},
        {"id": "scatter_xy", "type": "scatter", "dataset": "main", "x": "x", "y": "y", "group": "species"},
        {"id": "line_age", "type": "line", "dataset": "main", "x": "age", "y": "y", "group": "species"},
    ],
}


def setup_main_case(ctx, name="main_case"):
    base, ind, outd, workd = make_env(ctx, name)
    header, rows = main_fixture()
    write_csv(os.path.join(ind, "data.csv"), header, rows)
    contract = {
        "cleaned_data": "cleaned table", "statistics": "statistical results",
        "figures": "figures", "charts": "charts", "report": "report",
        "code": "scripts", "logs": "logs", "evidence": "evidence",
        "quality_check": "quality", "provenance": "provenance",
        "cleaning_report": "cleaning", "interpretation": "interpretation",
        "general_result": "generic",
    }
    case = {"case_id": "synthetic-main-001", "task": "Synthetic fixture: compare species and model y ~ x + age.",
            "output_contract": contract}
    write_text(os.path.join(ind, "case.json"), json.dumps(case))
    plan_path = os.path.join(base, "plan.json")
    write_text(plan_path, json.dumps(MAIN_PLAN))
    return base, ind, outd, workd, case, contract, plan_path


# ===========================================================================
# T01: main explicit-plan case with numeric reference assertions
# ===========================================================================
def t01_main_explicit(ctx):
    base, ind, outd, workd, case, contract, plan_path = setup_main_case(ctx)
    r = run_analyze(os.path.join(ind, "case.json"), ind, outd, workd, plan=plan_path)
    ctx.check(r.returncode == 0, "exit code 0 (got %d, stderr=%s)" % (r.returncode, r.stderr[-400:]))
    ctx.metric("elapsed_sec", round(r.elapsed, 2))

    res = load_json(os.path.join(outd, "analysis_results.json"))
    qc = load_json(os.path.join(outd, "quality_checks.json"))
    result = load_json(os.path.join(outd, "result.json"))
    manifest = load_json(os.path.join(outd, "artifact_manifest.json"))
    clog = load_json(os.path.join(outd, "cleaning_log.json"))
    report = open(os.path.join(outd, "report.md"), encoding="utf-8").read()

    # ---- artifacts, status, contract
    for fn in ("input_inventory.json", "analysis_plan.json", "data_profile.json", "cleaning_log.json",
               "analysis_results.json", "quality_checks.json", "artifact_manifest.json", "environment.json",
               "run.log", "report.md", "report.html", "cleaned_data.csv", "case_snapshot.json", "result.json"):
        ctx.check(os.path.isfile(os.path.join(outd, fn)) and os.path.getsize(os.path.join(outd, fn)) > 0,
                  "artifact exists and non-empty: %s" % fn)
    ctx.check(qc.get("all_pass") is True, "quality all_pass is literal True (got %r)" % qc.get("all_pass"))
    ctx.check(res.get("status") == "success", "analysis_results status success")
    ctx.check(result.get("status") == "success", "result.json status success")
    contract_ok(ctx, result, contract, case["case_id"])
    # manifest covers every output file and hashes match
    listed = {f["path"]: f for f in manifest.get("files", [])}
    on_disk = set()
    for root, dirs, names in os.walk(outd):
        for n in names:
            if n == "artifact_manifest.json":
                continue
            on_disk.add(os.path.relpath(os.path.join(root, n), outd).replace(os.sep, "/"))
    ctx.check(on_disk.issubset(set(listed.keys())), "manifest lists all output files (unlisted=%s)" % sorted(on_disk - set(listed)))
    hash_ok = all(sha256_file(os.path.join(outd, p)) == m["sha256"] and
                  os.path.getsize(os.path.join(outd, p)) == m["bytes"] for p, m in listed.items())
    ctx.check(hash_ok and len(listed) == len(on_disk), "manifest hashes/bytes cover %d files exactly" % len(listed))
    mfigs = {f["id"]: f for f in manifest.get("figures", [])}
    ctx.check(len(mfigs) == 5, "manifest records 5 figure entries")
    ctx.check(all(all(k in f and f[k] is not None for k in
                      ("id", "type", "dataset", "source_sha256", "data_hash", "columns_used",
                       "aggregation", "n", "notes", "files"))
                  for f in mfigs.values()),
              "manifest figure entries include id/type/source/hash/columns/aggregation/n/notes/files")
    ctx.check(all(f["files"]["svg"]["sha256"] == listed[f["files"]["svg"]["path"]]["sha256"] and
                  f["files"]["png"]["sha256"] == listed[f["files"]["png"]["path"]]["sha256"] and
                  f["files"]["data_csv"]["sha256"] == listed[f["files"]["data_csv"]["path"]]["sha256"]
                  for f in mfigs.values()), "manifest figure file hashes match manifest file list")

    # ---- cleaning accounting
    clog_ds = clog["datasets"]["main"]
    ctx.check(clog_ds["rows_raw"] == 37, "raw rows = 37 (got %s)" % clog_ds["rows_raw"])
    steps = {s["step"]: s for s in clog_ds["steps"]}
    ctx.check(steps["filter[0]"]["removed"] == 1, "filter removed 1 row")
    ctx.check(steps["deduplicate"]["removed"] == 1, "dedup removed 1 duplicate row")
    ctx.check(clog_ds["rows_cleaned"] == 35, "cleaned rows = 35 (got %s)" % clog_ds["rows_cleaned"])
    ctx.check(clog_ds["removed_total"] == 2, "removed_total = 2")
    expected, med = main_expected_cleaned()
    ctx.check(len(expected) == 35, "independent reference cleaned rows = 35")
    imp = clog_ds["imputations"]
    ctx.check(len(imp) == 1 and imp[0]["column"] == "x" and imp[0]["filled"] == 1,
              "median imputation recorded for x with 1 filled cell")
    ctx.near(imp[0]["fill_value"], med, 1e-9, "imputed median equals independent median")
    ev_filter = read_csv(os.path.join(outd, "evidence", "removed_filter_main_0.csv"))
    ctx.check(len(ev_filter[1]) == 1 and ev_filter[1][0][0] == "7", "filter evidence preserves row_index 7")
    ev_dedup = read_csv(os.path.join(outd, "evidence", "removed_dedup_main.csv"))
    ctx.check(len(ev_dedup[1]) == 1, "dedup evidence has 1 removed row")
    ev_flags = read_csv(os.path.join(outd, "evidence", "outlier_flags_main.csv"))
    flag_rows = ev_flags[1]
    ctx.check(len(flag_rows) >= 1 and all(r[1] == "y" for r in flag_rows), "outlier flags only on y")
    ctx.check(any(r[0] == "4" for r in flag_rows), "outlier flag includes row_index 4")
    cheader, crows = read_csv(os.path.join(outd, "cleaned_data.csv"))
    ctx.check(len(crows) == 35, "cleaned_data.csv has 35 data rows")
    ctx.check(cheader == ["id", "species", "x", "y", "age", "note"], "cleaned header preserved")
    ctx.check(all(r[2] != "" for r in crows), "x has no missing cells after imputation")
    cleaned_csv = [dict(zip(cheader, r)) for r in crows]

    # independent reference arrays
    xs = np.array([d["x"] for d in expected], float)
    ys = np.array([d["y"] for d in expected], float)
    ages = np.array([d["age"] for d in expected], float)
    species = [d["species"] for d in expected]

    # ---- descriptive
    ana = {a["id"]: a for a in res["analyses"]}
    ctx.check(all(a["status"] == "ok" for a in res["analyses"]), "all 4 analyses ok")
    dcols = {c["name"]: c for c in ana["desc"]["result"]["columns"]}
    ctx.check(dcols["x"]["n"] == 35 and dcols["x"]["missing"] == 0, "desc x n=35 missing=0")
    ctx.near(dcols["x"]["mean"], float(xs.mean()), 1e-9, "desc x mean")
    ctx.near(dcols["x"]["sd"], float(xs.std(ddof=1)), 1e-9, "desc x sd")
    ctx.near(dcols["x"]["median"], float(np.median(xs)), 1e-9, "desc x median")
    ctx.near(dcols["x"]["min"], float(xs.min()), 1e-9, "desc x min")
    ctx.near(dcols["x"]["max"], float(xs.max()), 1e-9, "desc x max")
    ctx.near(dcols["y"]["mean"], float(ys.mean()), 1e-9, "desc y mean")
    ctx.near(dcols["y"]["sd"], float(ys.std(ddof=1)), 1e-9, "desc y sd")
    ctx.check(dcols["species"]["type"] == "categorical" and dcols["species"]["unique"] == 3,
              "desc species categorical with 3 unique")
    ctx.check(dcols["note"]["type"] == "categorical" and len(dcols["note"].get("top_values", [])) == 3,
              "desc note top values for 3 categories")

    # ---- group_compare (3 groups)
    g = ana["grp_x"]["result"]
    ctx.check(g["groups"] == ["S1", "S2", "S3"], "group labels sorted S1,S2,S3")
    ctx.check([g["per_group"][k]["n"] for k in g["groups"]] == [11, 12, 12], "group sizes 11/12/12")
    arrays = [np.array([d["x"] for d in expected if d["species"] == sp], float) for sp in ["S1", "S2", "S3"]]
    for sp, arr in zip(["S1", "S2", "S3"], arrays):
        ctx.near(g["per_group"][sp]["mean"], float(arr.mean()), 1e-9, "group %s mean" % sp)
        ctx.near(g["per_group"][sp]["sd"], float(arr.std(ddof=1)), 1e-9, "group %s sd" % sp)
        ctx.near(g["per_group"][sp]["median"], float(np.median(arr)), 1e-9, "group %s median" % sp)
    f_ref = st.f_oneway(*arrays)
    kw_ref = st.kruskal(*arrays)
    ctx.near(g["omnibus"]["parametric"]["statistic"], float(f_ref.statistic), 1e-8, "ANOVA F")
    ctx.near(g["omnibus"]["parametric"]["p"], float(f_ref.pvalue), 1e-12, "ANOVA p")
    ctx.near(g["omnibus"]["nonparametric"]["statistic"], float(kw_ref.statistic), 1e-8, "Kruskal-Wallis H")
    ctx.near(g["omnibus"]["nonparametric"]["p"], float(kw_ref.pvalue), 1e-12, "Kruskal-Wallis p")
    all_vals = np.concatenate(arrays)
    grand = float(all_vals.mean())
    ss_total = float(np.sum((all_vals - grand) ** 2))
    ss_between = float(sum(len(a) * (float(a.mean()) - grand) ** 2 for a in arrays))
    ctx.near(g["effect_size"]["value"], ss_between / ss_total, 1e-9, "eta squared")
    ctx.check(g["effect_size"]["name"] == "eta_squared", "effect size name eta_squared")
    ctx.check(g["effect_size"]["value"] > 0.4, "eta squared > 0.4 (strong group difference)")
    ctx.check(g["omnibus"]["parametric"]["p"] < 0.001, "ANOVA p < 0.001")
    lev_ref = st.levene(*arrays, center="median")
    ctx.near(g["assumptions"]["levene"]["statistic"], float(lev_ref.statistic), 1e-8, "Levene statistic")
    ctx.near(g["assumptions"]["levene"]["p"], float(lev_ref.pvalue), 1e-12, "Levene p")
    for sp, arr in zip(["S1", "S2", "S3"], arrays):
        sw = st.shapiro(arr)
        ctx.near(g["assumptions"]["shapiro_wilk"][sp]["statistic"], float(sw.statistic), 1e-8, "Shapiro W %s" % sp)
        ctx.near(g["assumptions"]["shapiro_wilk"][sp]["p"], float(sw.pvalue), 1e-12, "Shapiro p %s" % sp)
    ctx.check(g["primary_test"] in ("one_way_anova", "kruskal_wallis"), "primary test recorded")
    ctx.check(len(g["posthoc"]) == 3, "3 pairwise post-hoc comparisons")
    pair_map = {(p["group_1"], p["group_2"]): p for p in g["posthoc"]}
    welch_ps = []
    for g1, g2 in [("S1", "S2"), ("S1", "S3"), ("S2", "S3")]:
        a = arrays[["S1", "S2", "S3"].index(g1)]
        b = arrays[["S1", "S2", "S3"].index(g2)]
        wt = st.ttest_ind(a, b, equal_var=False)
        mw = st.mannwhitneyu(a, b, alternative="two-sided", method="auto")
        p = pair_map[(g1, g2)]
        ctx.near(p["welch_t"], float(wt.statistic), 1e-8, "pair %s-%s Welch t" % (g1, g2))
        ctx.near(p["welch_p"], float(wt.pvalue), 1e-12, "pair %s-%s Welch p" % (g1, g2))
        ctx.near(p["mann_whitney_u"], float(mw.statistic), 1e-8, "pair %s-%s MW U" % (g1, g2))
        ctx.near(p["mann_whitney_p"], float(mw.pvalue), 1e-12, "pair %s-%s MW p" % (g1, g2))
        ctx.near(p["cohens_d"], cohen_d_ref(a, b), 1e-8, "pair %s-%s Cohen d" % (g1, g2))
        welch_ps.append(float(wt.pvalue))
    holm_w = holm_ref(welch_ps)
    for (g1, g2), hw in zip([("S1", "S2"), ("S1", "S3"), ("S2", "S3")], holm_w):
        ctx.near(pair_map[(g1, g2)]["welch_p_holm"], hw, 1e-9, "pair %s-%s Welch p Holm" % (g1, g2))
    ctx.check(all(0 <= p["welch_p_holm"] <= 1 for p in g["posthoc"]), "Holm p-values in [0,1]")

    # ---- correlation
    corr = ana["corr"]["result"]
    cm = {m["name"]: m["pairs"][0] for m in corr["methods"]}
    pr_ref = st.pearsonr(xs, ys)
    sp_ref = st.spearmanr(xs, ys)
    ctx.near(cm["pearson"]["r"], float(pr_ref.statistic), 1e-9, "Pearson r")
    ctx.near(cm["pearson"]["p"], float(pr_ref.pvalue), 1e-12, "Pearson p")
    ctx.check(cm["pearson"]["n"] == 35, "Pearson n=35")
    z = math.atanh(float(pr_ref.statistic))
    se = 1.0 / math.sqrt(35 - 3)
    zc = float(st.norm.ppf(0.975))
    ctx.near(cm["pearson"]["ci_low"], math.tanh(z - zc * se), 1e-8, "Pearson Fisher CI low")
    ctx.near(cm["pearson"]["ci_high"], math.tanh(z + zc * se), 1e-8, "Pearson Fisher CI high")
    ctx.check(cm["pearson"]["ci_low"] < cm["pearson"]["r"] < cm["pearson"]["ci_high"], "Pearson r inside CI")
    ctx.near(cm["pearson"]["p_holm"], cm["pearson"]["p"], 1e-12, "single-pair Holm p equals p")
    ctx.near(cm["spearman"]["r"], float(sp_ref.statistic), 1e-9, "Spearman rho")
    ctx.near(cm["spearman"]["p"], float(sp_ref.pvalue), 1e-12, "Spearman p")

    # ---- regression
    reg = ana["reg"]["result"]
    sp_levels = ["S1", "S2", "S3"]
    X = np.column_stack([
        np.ones(35), xs, ages,
        [1.0 if s == "S2" else 0.0 for s in species],
        [1.0 if s == "S3" else 0.0 for s in species],
    ])
    ols = manual_ols(X, ys)
    ctx.check(reg["n_complete"] == 35, "regression n_complete=35")
    ctx.check(reg["formula"] == "y ~ x + age + C(species)", "regression formula recorded")
    ctx.check(reg["encoding"]["species"]["reference"] == "S1", "categorical reference level S1")
    ctx.check(len(reg["terms"]) == 5, "regression has 5 terms (intercept + 2 numeric + 2 dummies)")
    term_names = ["(Intercept)", "x", "age", "species=S2", "species=S3"]
    for i, tn in enumerate(term_names):
        t = reg["terms"][i]
        ctx.check(t["term"] == tn, "term order %d is %s (got %s)" % (i, tn, t["term"]))
        ctx.near(t["coefficient"], float(ols["beta"][i]), 1e-8, "coef %s" % tn)
        ctx.near(t["se"], float(ols["se"][i]), 1e-8, "se %s" % tn)
        ctx.near(t["t"], float(ols["t"][i]), 1e-7, "t %s" % tn)
        ctx.near(t["p"], float(ols["p"][i]), 1e-10, "p %s" % tn)
        ctx.check(t["ci_low"] <= t["coefficient"] <= t["ci_high"], "CI brackets coefficient: %s" % tn)
    ctx.near(reg["r2"], float(ols["r2"]), 1e-9, "R2")
    ctx.near(reg["adj_r2"], float(ols["adj"]), 1e-9, "adjusted R2")
    ctx.check(0.0 <= reg["r2"] <= 1.0, "R2 within [0,1]")
    ctx.near(reg["f_statistic"], float(ols["F"]), 1e-7, "F statistic")
    ctx.near(reg["f_p_value"], float(ols["Fp"]), 1e-10, "F p-value")
    ctx.near(reg["condition_number"], float(ols["cond"]), 1e-6 * max(1.0, float(ols["cond"])), "condition number")
    ctx.near(reg["durbin_watson"], float(ols["dw"]), 1e-8, "Durbin-Watson")
    ctx.near(reg["cooks_distance_max"]["value"], float(ols["cook_max"]), 1e-8, "max Cook's distance")
    resid_ref = ys - X @ ols["beta"]
    sw_ref = st.shapiro(resid_ref)
    ctx.near(reg["residual_shapiro"]["statistic"], float(sw_ref.statistic), 1e-8, "residual Shapiro W")
    ctx.near(reg["residual_shapiro"]["p"], float(sw_ref.pvalue), 1e-10, "residual Shapiro p")
    ctx.check(reg["dropped_terms"] == [], "no terms dropped")
    ctx.check(all(0 <= t["p"] <= 1 for t in reg["terms"]), "all term p-values in [0,1]")

    # ---- figures
    figs = {f["id"]: f for f in res["figures"]}
    ctx.check(len(figs) == 5 and all(f["status"] == "ok" for f in res["figures"]), "5 figures ok")
    from matplotlib import image as mpimg
    for fid, f in figs.items():
        svg = os.path.join(outd, f["files"]["svg"]["path"])
        png = os.path.join(outd, f["files"]["png"]["path"])
        dcsv = os.path.join(outd, f["files"]["data_csv"]["path"])
        ctx.check(os.path.isfile(svg) and os.path.getsize(svg) > 200, "figure %s svg exists" % fid)
        ctx.check(open(svg, "rb").read(400).find(b"<svg") >= 0, "figure %s svg root tag present" % fid)
        arr = mpimg.imread(png)
        ctx.check(arr is not None and arr.shape[0] > 100 and arr.shape[1] > 100, "figure %s png decodes" % fid)
        ctx.check(os.path.isfile(dcsv) and sha256_file(dcsv) == f["data_hash"], "figure %s data hash matches" % fid)
        ctx.check(f["dataset"] == "main" and f["source_sha256"] == res["datasets"][0]["sha256"],
                  "figure %s source dataset linked" % fid)
    # plotted data correctness
    hh, hr = read_csv(os.path.join(outd, figs["hist_x"]["files"]["data_csv"]["path"]))
    ctx.check(hh == ["group", "bin_left", "bin_right", "count"], "histogram csv header")
    ctx.check(sum(int(float(r[3])) for r in hr) == 35, "histogram counts sum to n=35")
    per_g = {}
    for r in hr:
        per_g[r[0]] = per_g.get(r[0], 0) + int(float(r[3]))
    ctx.check(per_g == {"S1": 11, "S2": 12, "S3": 12}, "histogram per-group counts 11/12/12")
    bh, br = read_csv(os.path.join(outd, figs["box_x"]["files"]["data_csv"]["path"]))
    ctx.check(len(br) == 35 and bh == ["group", "value"], "box csv has 35 raw observations")
    barh, barr = read_csv(os.path.join(outd, figs["bar_grp"]["files"]["data_csv"]["path"]))
    bar_map = {r[0]: r for r in barr}
    for sp in ["S1", "S2", "S3"]:
        vals = np.array([d["y"] for d in expected if d["species"] == sp], float)
        row = bar_map[sp]
        ctx.check(int(float(row[1])) == len(vals), "bar n for %s" % sp)
        ctx.near(float(row[2]), float(vals.mean()), 1e-8, "bar mean for %s" % sp)
        ctx.near(float(row[4]), float(vals.std(ddof=1) / math.sqrt(len(vals))), 1e-8, "bar SEM for %s" % sp)
    sh, sr = read_csv(os.path.join(outd, figs["scatter_xy"]["files"]["data_csv"]["path"]))
    ctx.check(sh == ["x", "y", "group"] and len(sr) == 35, "scatter csv has 35 points")
    lh, lr = read_csv(os.path.join(outd, figs["line_age"]["files"]["data_csv"]["path"]))
    unique_age_groups = len(set((d["species"], d["age"]) for d in expected))
    ctx.check(len(lr) == unique_age_groups, "line csv rows equal unique (species, age) = %d" % unique_age_groups)
    ctx.check(all(int(float(r[2])) >= 1 for r in lr), "line aggregation n >= 1")

    # ---- report derived numbers & links
    ctx.check(case["case_id"] in report, "report contains case_id")
    ctx.check("## 1. Methods" in report and "## 6. Limitations" in report, "report sections present")
    for fid in figs:
        rel_svg = figs[fid]["files"]["svg"]["path"]
        ctx.check(rel_svg in report, "report links %s" % rel_svg)
    report_tokens = [
        fmt6(ana["grp_x"]["result"]["omnibus"]["parametric"]["statistic"]),
        fmt6(ana["grp_x"]["result"]["omnibus"]["parametric"]["p"]),
        fmt6(ana["grp_x"]["result"]["effect_size"]["value"]),
        fmt6(ana["corr"]["result"]["methods"][0]["pairs"][0]["r"]),
        fmt6(ana["corr"]["result"]["methods"][0]["pairs"][0]["p"]),
        fmt6(reg["r2"]),
        fmt6(reg["terms"][1]["coefficient"]),
        fmt6(reg["terms"][1]["p"]),
        fmt6(ana["desc"]["result"]["columns"][1]["mean"]),
        fmt6(ana["grp_x"]["result"]["posthoc"][0]["welch_p_holm"]),
    ]
    missing_tokens = [t for t in report_tokens if not has_token(report, t)]
    ctx.check(not missing_tokens, "report derives key numbers from results (missing=%s)" % missing_tokens)
    ctx.metric("anova_F", round(ana["grp_x"]["result"]["omnibus"]["parametric"]["statistic"], 4))
    ctx.metric("anova_p", ana["grp_x"]["result"]["omnibus"]["parametric"]["p"])
    ctx.metric("regression_r2", round(reg["r2"], 6))
    ctx.metric("pearson_r", round(cm["pearson"]["r"], 4))
    ctx.metric("cleaned_rows", 35)

    # ---- contract semantic mapping
    ctx.check(result.get("cleaned_data") == "cleaned_data.csv", "contract cleaned_data -> cleaned_data.csv")
    ctx.check(result.get("statistics") == "analysis_results.json", "contract statistics -> analysis_results.json")
    ctx.check(isinstance(result.get("figures"), list) and len(result["figures"]) == 10 and
              all(p.startswith("figures/") and os.path.isfile(os.path.join(outd, p)) for p in result["figures"]),
              "contract figures -> list of 10 existing svg/png files")
    ctx.check(result.get("charts") == result.get("figures"), "contract charts -> figures list")
    ctx.check(result.get("report") == "report.md", "contract report -> report.md")
    ctx.check(result.get("code") == ["code/analyze_case.py", "code/finalize_result.py", "code/pipeline_state.py", "code/verify_outputs.py"],
              "contract code -> existing code copies")
    ctx.check(all(os.path.isfile(os.path.join(outd, p)) for p in result["code"]), "code copies exist on disk")
    ctx.check(result.get("logs") == "run.log", "contract logs -> run.log")
    ctx.check(result.get("evidence") and isinstance(result["evidence"], list) and
              "cleaning_log.json" in result["evidence"], "contract evidence -> list incl cleaning_log.json")
    ctx.check(result.get("quality_check") == "quality_checks.json", "contract quality_check -> quality_checks.json")
    ctx.check(result.get("provenance") == ["input_inventory.json", "case_snapshot.json"],
              "contract provenance -> existing inventory + snapshot")
    ctx.check(result.get("cleaning_report") == "cleaning_log.json", "contract cleaning_report -> cleaning_log.json")
    ctx.check(result.get("interpretation") == "report.md", "contract interpretation -> report.md")
    ctx.check(result.get("general_result") == "analysis_results.json", "contract generic result -> analysis_results.json")
    ctx.check(all(result.get(k) != "result.json" for k in contract if k != "result"),
              "no semantic contract key mapped to result.json")
    for key in contract:
        vals = result[key] if isinstance(result[key], list) else [result[key]]
        ctx.check(all(isinstance(v, str) and os.path.isfile(os.path.join(outd, v)) for v in vals),
                  "contract key '%s' maps to existing relative path(s)" % key)


# ===========================================================================
# T02: two-group Welch + Mann-Whitney
# ===========================================================================
def t02_two_group(ctx):
    base, ind, outd, workd = make_env(ctx, "two_group")
    a = [10.1, 12.3, 11.5, 13.2, 9.8, 12.9, 11.1, 13.7]
    b = [8.2, 9.4, 7.9, 10.1, 8.8, 9.9, 8.5, 10.3]
    rows = [[g, v] for g, v in zip(["A"] * len(a), a)] + [[g, v] for g, v in zip(["B"] * len(b), b)]
    write_csv(os.path.join(ind, "two.csv"), ["group", "value"], rows)
    case = {"case_id": "synthetic-two-002", "output_contract": {"statistics": "", "figures": ""}}
    write_text(os.path.join(ind, "case.json"), json.dumps(case))
    plan = {"datasets": [{"id": "two", "path": "two.csv"}],
            "cleaning": {"deduplicate": False, "missing": {"mode": "report"}, "outliers": {"method": "none"}},
            "analyses": [{"id": "welch", "type": "group_compare", "dataset": "two", "value": "value", "group": "group"}],
            "plots": [{"id": "box_two", "type": "box", "dataset": "two", "x": "value", "group": "group"}]}
    plan_path = os.path.join(base, "plan.json")
    write_text(plan_path, json.dumps(plan))
    r = run_analyze(os.path.join(ind, "case.json"), ind, outd, workd, plan=plan_path)
    ctx.check(r.returncode == 0, "exit 0 (got %d, %s)" % (r.returncode, r.stderr[-300:]))
    res = load_json(os.path.join(outd, "analysis_results.json"))
    result = load_json(os.path.join(outd, "result.json"))
    qc = load_json(os.path.join(outd, "quality_checks.json"))
    g = res["analyses"][0]["result"]
    ctx.check(res["analyses"][0]["status"] == "ok", "group_compare ok")
    ctx.check(qc["all_pass"] is True and result["status"] == "success", "success + quality pass")
    wt = st.ttest_ind(a, b, equal_var=False)
    mw = st.mannwhitneyu(a, b, alternative="two-sided", method="auto")
    ctx.check(g["groups"] == ["A", "B"], "groups A,B")
    ctx.check(g["per_group"]["A"]["n"] == 8 and g["per_group"]["B"]["n"] == 8, "group n = 8/8")
    ctx.near(g["omnibus"]["parametric"]["statistic"], float(wt.statistic), 1e-9, "Welch t")
    ctx.near(g["omnibus"]["parametric"]["p"], float(wt.pvalue), 1e-12, "Welch p")
    va, vb = np.var(a, ddof=1), np.var(b, ddof=1)
    df_ref = (va / 8 + vb / 8) ** 2 / ((va / 8) ** 2 / 7 + (vb / 8) ** 2 / 7)
    ctx.near(g["omnibus"]["parametric"]["df"], df_ref, 1e-7, "Welch-Satterthwaite df")
    ctx.near(g["omnibus"]["nonparametric"]["statistic"], float(mw.statistic), 1e-9, "Mann-Whitney U")
    ctx.near(g["omnibus"]["nonparametric"]["p"], float(mw.pvalue), 1e-12, "Mann-Whitney p")
    d_ref = cohen_d_ref(a, b)
    ctx.near(g["effect_size"]["value"], d_ref, 1e-9, "Cohen d")
    ctx.check(g["effect_size"]["name"] == "cohens_d" and g["effect_size"]["value"] > 0.8, "large positive Cohen d")
    n1, n2 = len(a), len(b)
    g_ref = d_ref * (1 - 3.0 / (4.0 * (n1 + n2) - 9.0))
    ctx.near(g["effect_size"]["hedges_g"], g_ref, 1e-9, "Hedges g")
    ctx.check(len(g["posthoc"]) == 1, "one pairwise comparison for 2 groups")
    ctx.check(g["posthoc"][0]["welch_p_holm"] == g["posthoc"][0]["welch_p"] or
              abs(g["posthoc"][0]["welch_p_holm"] - g["posthoc"][0]["welch_p"]) < 1e-12,
              "single-pair Holm = raw p")
    ctx.check(g["primary_test"] == "welch_t_test", "parametric primary test selected when assumptions met")
    ctx.check("p=" in g["conclusion"], "derived conclusion text present")
    ctx.check(isinstance(g["assumptions"]["shapiro_wilk"], dict) and len(g["assumptions"]["shapiro_wilk"]) == 2,
              "Shapiro-Wilk per group recorded")
    ctx.check(os.path.isfile(os.path.join(outd, "figures", "box_two.svg")) and
              os.path.isfile(os.path.join(outd, "figures", "box_two.png")), "box figure saved")
    bh, br = read_csv(os.path.join(outd, "figures", "box_two.csv"))
    ctx.check(len(br) == 16, "box plotted data has 16 observations")


# ===========================================================================
# T03: auto-plan mode
# ===========================================================================
def auto_fixture():
    header = ["group", "x", "z", "w", "species"]
    rows = []
    rng = np.random.RandomState(7)
    for i in range(36):
        grp = ["A", "B", "C"][i % 3]
        sp = ["p", "q"][i % 2]
        x = round(5.0 + (2.0 if grp == "C" else 0.0) + rng.normal(0, 0.5), 3)
        z = round(x * 2.0 + rng.normal(0, 0.3), 3)
        w = round(rng.uniform(1, 10), 3)
        rows.append([grp, x, z, w, sp])
    rows.append(list(rows[0]))
    return header, rows


def t03_auto_plan(ctx):
    base, ind, outd, workd = make_env(ctx, "auto_plan")
    header, rows = auto_fixture()
    write_csv(os.path.join(ind, "auto.csv"), header, rows)
    case = {"case_id": "synthetic-auto-003",
            "output_contract": {"statistics": "", "figures": "", "report": "", "cleaned_data": ""}}
    write_text(os.path.join(ind, "case.json"), json.dumps(case))
    r = run_analyze(os.path.join(ind, "case.json"), ind, outd, workd, extra=["--auto-plan"])
    ctx.check(r.returncode == 0, "exit 0 (got %d, err=%s)" % (r.returncode, r.stderr[-300:]))
    plan = load_json(os.path.join(outd, "analysis_plan.json"))
    res = load_json(os.path.join(outd, "analysis_results.json"))
    qc = load_json(os.path.join(outd, "quality_checks.json"))
    result = load_json(os.path.join(outd, "result.json"))
    report = open(os.path.join(outd, "report.md"), encoding="utf-8").read()
    ctx.check(plan["plan_origin"] == "auto", "plan_origin auto")
    ctx.check(res["plan_origin"] == "auto", "results plan_origin auto")
    ctx.check("auto-generated" in plan["notes"].lower(), "auto plan notes labelled auto-generated")
    ctx.check(plan["cleaning"]["deduplicate"] is True, "auto cleaning deduplicates exact duplicates")
    ctx.check(plan["cleaning"]["missing"]["mode"] == "report", "auto missing mode report")
    ctx.check(plan["cleaning"]["outliers"]["action"] == "flag", "auto outliers flag only")
    ctx.check(plan["cleaning"]["outliers"]["method"] == "iqr", "auto outliers iqr")
    types = [a["type"] for a in plan["analyses"]]
    for t in ("descriptive", "correlation", "group_compare", "regression"):
        ctx.check(t in types, "auto plan includes %s" % t)
    ctx.check(all(a.get("auto") is True and a.get("note") for a in plan["analyses"]),
              "all auto analyses labelled auto + note")
    ctx.check(1 <= len(plan["plots"]) <= 4, "auto plots bounded 1..4 (got %d)" % len(plan["plots"]))
    ctx.check(all(p.get("auto") is True and p.get("note") for p in plan["plots"]),
              "all auto plots labelled auto + note")
    ctx.check(all(p["type"] in ("histogram", "box", "bar", "scatter", "line") for p in plan["plots"]),
              "auto plot types valid")
    ctx.check("AUTO-GENERATED EXPLORATORY PLAN" in report, "report labels auto plan exploratory")
    ctx.check(qc["all_pass"] is True and result["status"] == "success", "auto run success + quality pass")
    ctx.check(res["status"] == "success" and not res["errors"], "no errors in auto run")
    ctx.check(all(a["status"] == "ok" for a in res["analyses"]), "all auto analyses ok")
    seg = [s for s in json.load(open(os.path.join(outd, "cleaning_log.json")))["datasets"]["auto"]["steps"]
           if s["step"] == "deduplicate"]
    ctx.check(seg and seg[0]["removed"] == 1, "auto plan dedup removed 1 duplicate")
    contract_ok(ctx, result, case["output_contract"], case["case_id"])
    ctx.metric("auto_analyses", len(plan["analyses"]))
    ctx.metric("auto_plots", len(plan["plots"]))


# ===========================================================================
# T04: inspect-only
# ===========================================================================
def t04_inspect_only(ctx):
    base, ind, outd, workd = make_env(ctx, "inspect_only")
    header, rows = auto_fixture()
    write_csv(os.path.join(ind, "tbl.csv"), header, rows)
    write_csv(os.path.join(ind, "extra.tsv"), ["a", "b"], [["1", "x"], ["2", "y"]])
    write_text(os.path.join(ind, "case.json"), json.dumps({"case_id": "synthetic-inspect-004",
                                                          "output_contract": {"statistics": ""}}))
    r = run_analyze(os.path.join(ind, "case.json"), ind, outd, workd, extra=["--inspect-only"])
    ctx.check(r.returncode == 0, "inspect-only exit 0 (got %d)" % r.returncode)
    ctx.check(os.path.isfile(os.path.join(outd, "input_inventory.json")), "inventory written")
    ctx.check(os.path.isfile(os.path.join(outd, "data_profile.json")), "profile written")
    for fn in ("analysis_results.json", "analysis_plan.json", "cleaning_log.json", "report.md", "result.json"):
        ctx.check(not os.path.exists(os.path.join(outd, fn)), "inspect-only does not write %s" % fn)
    ctx.check(not os.path.isdir(os.path.join(outd, "figures")), "inspect-only writes no figures")
    inv = load_json(os.path.join(outd, "input_inventory.json"))
    ctx.check(inv["file_count"] == 2, "inventory discovers 2 files")
    by = {f["path"]: f for f in inv["files"]}
    ctx.check(by["tbl.csv"]["rows"] == 37 and by["tbl.csv"]["cols"] == 5, "tbl.csv rows=37 cols=5")
    ctx.check(by["extra.tsv"]["delimiter"] == "\t" and by["extra.tsv"]["rows"] == 2, "tsv delimiter + rows")
    prof = load_json(os.path.join(outd, "data_profile.json"))
    p = {d["id"]: d for d in prof["datasets"]}
    ctx.check("tbl" in p and p["tbl"]["rows"] == 37, "profile rows=37")
    types = {c["name"]: c["inferred_type"] for c in p["tbl"]["columns"]}
    ctx.check(types["x"] == "numeric" and types["group"] == "categorical", "profile column types")


# ===========================================================================
# T05 / T06: SQLite query success and DML rejection
# ===========================================================================
def build_sqlite_db(path):
    if os.path.exists(path):
        os.remove(path)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE measurements (id INTEGER, subject TEXT, grp TEXT, value REAL)")
    rows = []
    for i in range(12):
        rows.append((i, "S%d" % (i % 4), ["ctrl", "drug"][i % 2], 10.0 + i * 2.5 + (0.0 if i % 2 else 1.0)))
    conn.executemany("INSERT INTO measurements VALUES (?,?,?,?)", rows)
    conn.execute("CREATE TABLE empty_t (a TEXT, b REAL)")
    conn.commit()
    conn.close()
    return rows


def t05_sqlite_success(ctx):
    base, ind, outd, workd = make_env(ctx, "sqlite_ok")
    db_path = os.path.join(ind, "lab.sqlite")
    rows = build_sqlite_db(db_path)
    h_before = sha256_file(db_path)
    case = {"case_id": "synthetic-sql-005",
            "output_contract": {"sql_results": "", "statistics": "", "figures": "", "cleaned_data": ""}}
    write_text(os.path.join(ind, "case.json"), json.dumps(case))
    plan = {
        "datasets": [{"id": "db", "path": "lab.sqlite", "format": "sqlite", "table": "measurements"}],
        "cleaning": {"deduplicate": False, "missing": {"mode": "report"}, "outliers": {"method": "none"}},
        "analyses": [
            {"id": "agg", "type": "sql", "dataset": "db",
             "query": "SELECT grp, COUNT(*) AS n, AVG(value) AS mean_value FROM measurements GROUP BY grp ORDER BY grp"},
            {"id": "param", "type": "sql", "dataset": "db",
             "query": "SELECT id, value FROM measurements WHERE value > ? ORDER BY id", "params": [30]},
            {"id": "pragma", "type": "sql", "dataset": "db", "query": "PRAGMA table_info('measurements')"},
            {"id": "explain", "type": "sql", "dataset": "db",
             "query": "EXPLAIN QUERY PLAN SELECT * FROM measurements WHERE grp = 'ctrl'"},
            {"id": "cte", "type": "sql", "dataset": "db",
             "query": "WITH t AS (SELECT grp, value FROM measurements) SELECT grp, MAX(value) AS mx FROM t GROUP BY grp ORDER BY grp"},
            {"id": "desc", "type": "descriptive", "dataset": "db", "columns": ["value", "grp"]},
            {"id": "grp", "type": "group_compare", "dataset": "db", "value": "value", "group": "grp"},
        ],
        "plots": [{"id": "bar_grp", "type": "bar", "dataset": "db", "x": "grp", "y": "value", "agg": "mean", "error": "sem"}],
    }
    plan_path = os.path.join(base, "plan.json")
    write_text(plan_path, json.dumps(plan))
    r = run_analyze(os.path.join(ind, "case.json"), ind, outd, workd, plan=plan_path)
    ctx.check(r.returncode == 0, "exit 0 (got %d, err=%s)" % (r.returncode, r.stderr[-300:]))
    res = load_json(os.path.join(outd, "analysis_results.json"))
    qc = load_json(os.path.join(outd, "quality_checks.json"))
    result = load_json(os.path.join(outd, "result.json"))
    ana = {a["id"]: a for a in res["analyses"]}
    ctx.check(all(a["status"] == "ok" for a in res["analyses"]), "all SQLite analyses ok")
    ctx.check(qc["all_pass"] is True and result["status"] == "success", "quality pass + result success")
    # aggregate query
    agg = ana["agg"]["result"]
    ctx.check(agg["columns"] == ["grp", "n", "mean_value"], "aggregate columns")
    ctx.check(agg["row_count"] == 2, "aggregate row_count=2")
    grp_ref = {"ctrl": [r[3] for r in rows if r[2] == "ctrl"], "drug": [r[3] for r in rows if r[2] == "drug"]}
    preview = {p["grp"]: p for p in agg["preview"]}
    for g in ("ctrl", "drug"):
        ctx.check(preview[g]["n"] == len(grp_ref[g]), "SQL count for %s" % g)
        ctx.near(preview[g]["mean_value"], float(np.mean(grp_ref[g])), 1e-9, "SQL mean for %s" % g)
    # parameterised query
    par = ana["param"]["result"]
    expected_ids = [r[0] for r in rows if r[3] > 30]
    ctx.check(par["row_count"] == len(expected_ids), "parameterised query row_count")
    ctx.check([p["id"] for p in par["preview"]] == expected_ids, "parameterised query ids match")
    ctx.check(par["params"] == [30], "params recorded")
    sh, srows = read_csv(os.path.join(outd, par["result_csv"]))
    ctx.check(sh == ["id", "value"] and len(srows) == par["row_count"], "SQL result CSV matches row_count")
    # pragma / explain / cte
    ctx.check(ana["pragma"]["result"]["row_count"] == 4 and "name" in ana["pragma"]["result"]["columns"],
              "PRAGMA table_info returns 4 columns rows")
    ctx.check(ana["explain"]["result"]["statement_type"] == "EXPLAIN" and ana["explain"]["result"]["row_count"] >= 1,
              "EXPLAIN QUERY PLAN executes")
    ctx.check(ana["cte"]["result"]["row_count"] == 2 and ana["cte"]["result"]["statement_type"] == "WITH",
              "WITH ... SELECT executes")
    for aid in ("agg", "param", "pragma", "explain", "cte"):
        rr = ana[aid]["result"]
        ctx.check(rr["read_only_connection"] is True and rr["db_hash_unchanged"] is True and
                  rr["db_sha256_before"] == rr["db_sha256_after"], "SQL %s read-only + db unchanged" % aid)
    ctx.check(sha256_file(db_path) == h_before, "database file hash unchanged after run")
    conn = sqlite3.connect(db_path)
    n_after = conn.execute("SELECT COUNT(*) FROM measurements").fetchone()[0]
    conn.close()
    ctx.check(n_after == 12, "database still has 12 rows")
    # contract sql mapping
    ctx.check(result.get("sql_results") == "analysis_results.json", "contract sql_results -> analysis_results.json")
    ctx.metric("sql_queries", 5)


def t06_sql_rejected(ctx):
    base, ind, outd, workd = make_env(ctx, "sqlite_reject")
    db_path = os.path.join(ind, "lab.sqlite")
    build_sqlite_db(db_path)
    h_before = sha256_file(db_path)
    case = {"case_id": "synthetic-sql-reject-006", "output_contract": {"statistics": "", "quality_checks": ""}}
    write_text(os.path.join(ind, "case.json"), json.dumps(case))
    bad_queries = [
        ("ins", "INSERT INTO measurements VALUES (99, 'X', 'ctrl', 1.0)"),
        ("upd", "UPDATE measurements SET value = 0 WHERE id = 0"),
        ("del", "DELETE FROM measurements"),
        ("drop", "DROP TABLE measurements"),
        ("attach", "ATTACH DATABASE 'evil.db' AS evil"),
        ("create", "CREATE TABLE hacked (a INT)"),
        ("pragma_set", "PRAGMA journal_mode = WAL"),
        ("multi", "SELECT 1; SELECT 2"),
        ("cte_del", "WITH x AS (SELECT 1) DELETE FROM measurements"),
        ("select_into", "SELECT * INTO copy_table FROM measurements"),
    ]
    plan = {
        "datasets": [{"id": "db", "path": "lab.sqlite", "format": "sqlite", "table": "measurements"}],
        "cleaning": {"deduplicate": False, "missing": {"mode": "report"}, "outliers": {"method": "none"}},
        "analyses": [{"id": qid, "type": "sql", "dataset": "db", "query": q} for qid, q in bad_queries] +
                    [{"id": "safe", "type": "sql", "dataset": "db", "query": "SELECT COUNT(*) AS n FROM measurements"}],
        "plots": [],
    }
    plan_path = os.path.join(base, "plan.json")
    write_text(plan_path, json.dumps(plan))
    r = run_analyze(os.path.join(ind, "case.json"), ind, outd, workd, plan=plan_path)
    ctx.check(r.returncode == 1, "rejected SQL -> partial exit 1 (got %d)" % r.returncode)
    res = load_json(os.path.join(outd, "analysis_results.json"))
    qc = load_json(os.path.join(outd, "quality_checks.json"))
    result = load_json(os.path.join(outd, "result.json"))
    ana = {a["id"]: a for a in res["analyses"]}
    for qid, _ in bad_queries:
        ctx.check(ana[qid]["status"] == "failed", "query %s rejected" % qid)
        err = ana[qid].get("error") or {}
        ctx.check(all(k in err for k in ("required", "measured", "error")),
                  "rejected query %s records required/measured/error" % qid)
    ctx.check(ana["safe"]["status"] == "ok" and ana["safe"]["result"]["row_count"] == 1 and
              ana["safe"]["result"]["preview"][0]["n"] == 12,
              "read-only SELECT still succeeds after rejections (COUNT=12)")
    ctx.check(res["status"] == "partial" and result["status"] == "partial", "status partial")
    ctx.check(qc["all_pass"] is False and "analysis_steps_all_ok" in qc["summary"]["failed_ids"],
              "quality all_pass False with failed analysis step")
    ctx.check(sha256_file(db_path) == h_before, "database file hash unchanged after rejected DML")
    conn = sqlite3.connect(db_path)
    n_after = conn.execute("SELECT COUNT(*) FROM measurements").fetchone()[0]
    tables = [t[0] for t in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
    first_val = conn.execute("SELECT value FROM measurements WHERE id = 0").fetchone()[0]
    conn.close()
    ctx.check(n_after == 12 and sorted(t for t in tables if not t.startswith("sqlite_")) == ["empty_t", "measurements"],
              "no rows/table created or dropped")
    ctx.check(abs(first_val - 11.0) < 1e-12, "no row updated")
    ctx.metric("rejected_queries", len(bad_queries))
    ctx.metric("safe_row_count", 12)


# ===========================================================================
# T07: missing analysis column -> partial, not false success
# ===========================================================================
def t07_missing_column(ctx):
    base, ind, outd, workd = make_env(ctx, "missing_col")
    header, rows = main_fixture()
    write_csv(os.path.join(ind, "data.csv"), header, rows)
    case = {"case_id": "synthetic-missing-col-007", "output_contract": {"statistics": "", "figures": ""}}
    write_text(os.path.join(ind, "case.json"), json.dumps(case))
    plan = {
        "datasets": [{"id": "main", "path": "data.csv"}],
        "cleaning": {"deduplicate": False, "missing": {"mode": "report"}, "outliers": {"method": "none"}},
        "analyses": [
            {"id": "ok_desc", "type": "descriptive", "dataset": "main", "columns": ["x"]},
            {"id": "bad_grp", "type": "group_compare", "dataset": "main", "value": "ghost", "group": "species"},
            {"id": "bad_reg", "type": "regression", "dataset": "main", "response": "y", "predictors": ["ghost2"]},
        ],
        "plots": [
            {"id": "ok_hist", "type": "histogram", "dataset": "main", "x": "y", "bins": 5},
            {"id": "bad_box", "type": "box", "dataset": "main", "x": "ghost", "group": "species"},
        ],
    }
    plan_path = os.path.join(base, "plan.json")
    write_text(plan_path, json.dumps(plan))
    r = run_analyze(os.path.join(ind, "case.json"), ind, outd, workd, plan=plan_path)
    ctx.check(r.returncode == 1, "partial exit 1 (got %d)" % r.returncode)
    res = load_json(os.path.join(outd, "analysis_results.json"))
    qc = load_json(os.path.join(outd, "quality_checks.json"))
    result = load_json(os.path.join(outd, "result.json"))
    ana = {a["id"]: a for a in res["analyses"]}
    figs = {f["id"]: f for f in res["figures"]}
    ctx.check(ana["ok_desc"]["status"] == "ok", "valid analysis still ok")
    ctx.check(ana["bad_grp"]["status"] == "failed" and ana["bad_reg"]["status"] == "failed",
              "missing-column analyses failed")
    for aid in ("bad_grp", "bad_reg"):
        e = ana[aid]["error"]
        ctx.check("ghost" in e["required"] and "available columns" in e["measured"] and e["error"],
                  "%s error has required/measured/error" % aid)
    ctx.check(figs["ok_hist"]["status"] == "ok" and os.path.isfile(os.path.join(outd, "figures", "ok_hist.svg")),
              "valid figure still produced")
    ctx.check(figs["bad_box"]["status"] == "failed" and "ghost" in figs["bad_box"]["error"]["required"],
              "missing-column figure failed honestly")
    ctx.check(not os.path.exists(os.path.join(outd, "figures", "bad_box.svg")), "failed figure wrote no svg")
    ctx.check(res["status"] == "partial" and result["status"] == "partial", "status partial in results + result")
    ctx.check(qc["all_pass"] is False, "quality all_pass False")
    for cid in ("analysis_steps_all_ok", "figure_steps_all_ok"):
        ctx.check(cid in qc["summary"]["failed_ids"], "failed quality check: %s" % cid)
    ctx.check(len(res["errors"]) >= 3, "errors recorded for each failed step (%d)" % len(res["errors"]))
    report = open(os.path.join(outd, "report.md"), encoding="utf-8").read()
    ctx.check("FAILED" in report and "ghost" in report, "report lists failed steps")
    ctx.check(result["statistics"] == "analysis_results.json", "contract still mapped on partial run")


# ===========================================================================
# T08: missing dataset (partial vs fatal)
# ===========================================================================
def t08_missing_dataset(ctx):
    # (a) one valid + one missing dataset -> partial
    base, ind, outd, workd = make_env(ctx, "missing_ds_partial")
    header, rows = main_fixture()
    write_csv(os.path.join(ind, "data.csv"), header, rows)
    case = {"case_id": "synthetic-missing-ds-008", "output_contract": {"statistics": ""}}
    write_text(os.path.join(ind, "case.json"), json.dumps(case))
    plan = {
        "datasets": [{"id": "main", "path": "data.csv"}, {"id": "ghost", "path": "ghost.csv"}],
        "cleaning": {"deduplicate": False, "missing": {"mode": "report"}, "outliers": {"method": "none"}},
        "analyses": [{"id": "ok", "type": "descriptive", "dataset": "main", "columns": ["x"]},
                     {"id": "useg", "type": "descriptive", "dataset": "ghost", "columns": ["x"]}],
        "plots": [],
    }
    plan_path = os.path.join(base, "plan.json")
    write_text(plan_path, json.dumps(plan))
    r = run_analyze(os.path.join(ind, "case.json"), ind, outd, workd, plan=plan_path)
    ctx.check(r.returncode == 1, "partial exit 1 (got %d)" % r.returncode)
    res = load_json(os.path.join(outd, "analysis_results.json"))
    qc = load_json(os.path.join(outd, "quality_checks.json"))
    result = load_json(os.path.join(outd, "result.json"))
    ctx.check(res["status"] == "partial" and result["status"] == "partial", "status partial")
    steps = [e.get("step") for e in res["errors"]]
    ctx.check("load_dataset:ghost" in steps, "dataset load error recorded")
    ctx.check(any(s == "analysis:useg" for s in steps), "analysis on missing dataset failed")
    ctx.check("datasets_loaded_without_errors" in qc["summary"]["failed_ids"] and qc["all_pass"] is False,
              "quality flags dataset load error")
    ctx.check(len(res["datasets"]) == 1 and res["datasets"][0]["id"] == "main", "valid dataset still analyzed")

    # (b) only missing dataset -> fatal exit 2
    base2, ind2, outd2, workd2 = make_env(ctx, "missing_ds_fatal")
    write_text(os.path.join(ind2, "case.json"), json.dumps(
        {"case_id": "synthetic-missing-ds-008b", "output_contract": {"statistics": ""}}))
    plan2 = {"datasets": [{"id": "ghost", "path": "ghost.csv"}],
             "analyses": [{"id": "a", "type": "descriptive", "dataset": "ghost"}], "plots": []}
    plan2_path = os.path.join(base2, "plan.json")
    write_text(plan2_path, json.dumps(plan2))
    r2 = run_analyze(os.path.join(ind2, "case.json"), ind2, outd2, workd2, plan=plan2_path)
    ctx.check(r2.returncode == 2, "all datasets missing -> fatal exit 2 (got %d)" % r2.returncode)
    res2 = load_json(os.path.join(outd2, "analysis_results.json"))
    result2 = load_json(os.path.join(outd2, "result.json"))
    qc2 = load_json(os.path.join(outd2, "quality_checks.json"))
    ctx.check(res2["status"] == "failed" and result2["status"] == "failed", "status failed")
    ctx.check(qc2["all_pass"] is False, "quality all_pass False")
    ctx.check(any(e.get("step", "").startswith("load_dataset") for e in res2["errors"]),
              "dataset load error recorded in fatal path")
    ctx.check(result2.get("case_id") == "synthetic-missing-ds-008b", "case_id preserved in failed result")


# ===========================================================================
# T09: empty table
# ===========================================================================
def t09_empty_table(ctx):
    base, ind, outd, workd = make_env(ctx, "empty_table")
    write_csv(os.path.join(ind, "empty.csv"), ["x", "y", "group"], [])
    write_text(os.path.join(ind, "case.json"), json.dumps(
        {"case_id": "synthetic-empty-009", "output_contract": {"statistics": "", "cleaned_data": ""}}))
    plan = {"datasets": [{"id": "main", "path": "empty.csv"}],
            "cleaning": {"deduplicate": False, "missing": {"mode": "report"}, "outliers": {"method": "none"}},
            "analyses": [{"id": "d", "type": "descriptive", "dataset": "main"},
                         {"id": "g", "type": "group_compare", "dataset": "main", "value": "x", "group": "group"}],
            "plots": [{"id": "h", "type": "histogram", "dataset": "main", "x": "x"}]}
    plan_path = os.path.join(base, "plan.json")
    write_text(plan_path, json.dumps(plan))
    r = run_analyze(os.path.join(ind, "case.json"), ind, outd, workd, plan=plan_path)
    ctx.check(r.returncode == 1, "empty table -> partial exit 1 (got %d)" % r.returncode)
    res = load_json(os.path.join(outd, "analysis_results.json"))
    qc = load_json(os.path.join(outd, "quality_checks.json"))
    result = load_json(os.path.join(outd, "result.json"))
    ana = {a["id"]: a for a in res["analyses"]}
    ctx.check(ana["d"]["status"] == "ok" and ana["d"]["result"]["n_rows"] == 0, "descriptive ok with n_rows=0")
    cols = ana["d"]["result"]["columns"]
    ctx.check(all(c["n"] == 0 and c.get("mean") is None and c.get("sd") is None for c in cols),
              "descriptive reports None stats (no invented numbers)")
    ctx.check(ana["g"]["status"] == "failed" and "0 rows" in ana["g"]["error"]["error"],
              "group_compare fails honestly on 0 rows")
    ctx.check(res["figures"][0]["status"] == "failed", "histogram fails honestly on 0 rows")
    ctx.check(res["status"] == "partial" and result["status"] == "partial" and qc["all_pass"] is False,
              "partial status, quality False")
    for name in ("analysis_results.json", "cleaning_log.json", "quality_checks.json", "result.json"):
        txt = open(os.path.join(outd, name), encoding="utf-8").read()
        ctx.check(not re.search(r"(:\s*|\[\s*)(NaN|-?Infinity)(\s*[,}\]])", txt), "no NaN/Infinity in %s" % name)


# ===========================================================================
# T10: bad / non-numeric values
# ===========================================================================
def t10_bad_types(ctx):
    base, ind, outd, workd = make_env(ctx, "bad_types")
    rows = [["A", "1.5", "20", "A1"], ["B", "2.0", "21", "B2"], ["A", "bad", "22", "C3"],
            ["B", "3.5", "23", "D4"], ["A", "4.0", "24", "E5"], ["B", "NA", "25", "F6"],
            ["A", "5.0", "26", "G7"]]
    write_csv(os.path.join(ind, "bad.csv"), ["group", "conc", "age", "code"], rows)
    write_text(os.path.join(ind, "case.json"), json.dumps(
        {"case_id": "synthetic-badtype-010", "output_contract": {"statistics": "", "figures": ""}}))
    plan = {"datasets": [{"id": "main", "path": "bad.csv"}],
            "cleaning": {"deduplicate": False, "missing": {"mode": "report"},
                         "outliers": {"method": "none"}, "coerce_numeric": True},
            "analyses": [
                {"id": "d", "type": "descriptive", "dataset": "main", "columns": ["conc", "group", "age"]},
                {"id": "c", "type": "correlation", "dataset": "main", "columns": ["conc", "age"], "method": "pearson"},
                {"id": "bad_group", "type": "group_compare", "dataset": "main", "value": "group", "group": "group"},
            ],
            "plots": [{"id": "bad_hist", "type": "histogram", "dataset": "main", "x": "group"}]}
    plan_path = os.path.join(base, "plan.json")
    write_text(plan_path, json.dumps(plan))
    r = run_analyze(os.path.join(ind, "case.json"), ind, outd, workd, plan=plan_path)
    ctx.check(r.returncode == 1, "bad types -> partial exit 1 (got %d)" % r.returncode)
    res = load_json(os.path.join(outd, "analysis_results.json"))
    qc = load_json(os.path.join(outd, "quality_checks.json"))
    result = load_json(os.path.join(outd, "result.json"))
    prof = load_json(os.path.join(outd, "data_profile.json"))
    clog = load_json(os.path.join(outd, "cleaning_log.json"))
    ana = {a["id"]: a for a in res["analyses"]}
    col = {c["name"]: c for c in prof["datasets"][0]["columns"]}
    ctx.check(col["conc"]["inferred_type"] == "numeric", "conc inferred numeric (>=80% parseable)")
    ctx.check(col["conc"]["non_numeric_count"] == 1 and "bad" in col["conc"]["non_numeric_examples"],
              "profile records 1 non-numeric cell 'bad'")
    ctx.check(col["conc"]["missing"] == 1, "profile records 'NA' as missing")
    coerce = clog["datasets"]["main"].get("coercion", [])
    ctx.check(len(coerce) == 1 and coerce[0]["column"] == "conc" and coerce[0]["non_numeric_cells"] == 1,
              "cleaning log records coercion of 1 non-numeric cell")
    ctx.check(any("non-numeric" in w for w in clog["datasets"]["main"]["warnings"]),
              "cleaning warning mentions non-numeric coercion")
    cheader, crows = read_csv(os.path.join(outd, "cleaned_data.csv"))
    bad_row = [r for r in crows if r[cheader.index("code")] == "C3"][0]
    ctx.check(bad_row[cheader.index("conc")] == "", "non-numeric cell became empty (missing) in cleaned CSV")
    ctx.near(ana["d"]["result"]["columns"][0]["mean"], float(np.mean([1.5, 2.0, 3.5, 4.0, 5.0])), 1e-9,
             "descriptive conc mean over 5 valid values")
    ctx.check(ana["d"]["result"]["columns"][0]["n"] == 5 and ana["d"]["result"]["columns"][0]["missing"] == 2,
              "desc conc n=5 missing=2")
    cr = ana["c"]["result"]["methods"][0]["pairs"][0]
    ctx.check(cr["n"] == 5, "correlation n=5 complete pairs (bad/NA excluded)")
    ages5 = [20.0, 21.0, 23.0, 24.0, 26.0]
    pr = st.pearsonr([1.5, 2.0, 3.5, 4.0, 5.0], ages5)
    ctx.near(cr["r"], float(pr.statistic), 1e-9, "correlation r on valid pairs")
    ctx.check(ana["bad_group"]["status"] == "failed" and "not numeric" in ana["bad_group"]["error"]["error"],
              "group_compare on text value fails honestly")
    ctx.check(res["figures"][0]["status"] == "failed" and "not numeric" in res["figures"][0]["error"]["error"],
              "histogram on text column fails honestly")
    ctx.check(res["status"] == "partial" and result["status"] == "partial" and qc["all_pass"] is False,
              "partial status, no false success")
    report = open(os.path.join(outd, "report.md"), encoding="utf-8").read()
    ctx.check("non-numeric" in report, "report discloses numeric coercion")


# ===========================================================================
# T11: encodings + delimiters (GBK, UTF-8 BOM, TSV)
# ===========================================================================
def t11_encoding(ctx):
    base, ind, outd, workd = make_env(ctx, "encoding")
    gbk_text = "分组;数值;备注\nA;1.5;x\nB;2.5;y\nA;3.5;z\nB;4.5;w\n"
    write_bytes(os.path.join(ind, "gbk.csv"), gbk_text.encode("gbk"))
    write_text(os.path.join(ind, "tab.tsv"), "g\tv\nA\t1.0\nB\t2.0\nA\t3.0\n")
    write_bytes(os.path.join(ind, "bom.csv"), "\ufeffname,score\np,10\nq,20\nr,30\n".encode("utf-8-sig"))
    write_text(os.path.join(ind, "case.json"), json.dumps(
        {"case_id": "synthetic-encoding-011", "output_contract": {"statistics": ""}}))
    plan = {
        "datasets": [{"id": "gbk", "path": "gbk.csv"}, {"id": "tsv", "path": "tab.tsv"},
                     {"id": "bom", "path": "bom.csv"}],
        "cleaning": {"deduplicate": False, "missing": {"mode": "report"}, "outliers": {"method": "none"}},
        "analyses": [
            {"id": "d_gbk", "type": "descriptive", "dataset": "gbk", "columns": ["数值"]},
            {"id": "d_tsv", "type": "descriptive", "dataset": "tsv", "columns": ["v"]},
            {"id": "d_bom", "type": "descriptive", "dataset": "bom", "columns": ["score"]},
        ],
        "plots": [],
    }
    plan_path = os.path.join(base, "plan.json")
    write_text(plan_path, json.dumps(plan))
    r = run_analyze(os.path.join(ind, "case.json"), ind, outd, workd, plan=plan_path)
    ctx.check(r.returncode == 0, "exit 0 (got %d, err=%s)" % (r.returncode, r.stderr[-300:]))
    inv = load_json(os.path.join(outd, "input_inventory.json"))
    by = {f["path"]: f for f in inv["files"]}
    ctx.check(str(by["gbk.csv"]["encoding"]).startswith("gb"), "GBK file decoded via gb* codec (%s)" % by["gbk.csv"]["encoding"])
    ctx.check(by["gbk.csv"]["delimiter"] == ";" and by["gbk.csv"]["rows"] == 4 and by["gbk.csv"]["cols"] == 3,
              "GBK semicolon CSV parsed: 4 rows, 3 cols")
    ctx.check(by["tab.tsv"]["delimiter"] == "\t" and by["tab.tsv"]["rows"] == 3, "TSV tab delimiter parsed")
    ctx.check(by["bom.csv"]["encoding"] == "utf-8-sig" and by["bom.csv"]["rows"] == 3, "BOM CSV decoded")
    res = load_json(os.path.join(outd, "analysis_results.json"))
    ana = {a["id"]: a for a in res["analyses"]}
    ctx.check(ana["d_gbk"]["result"]["columns"][0]["name"] == "数值", "Chinese column name preserved")
    ctx.near(ana["d_gbk"]["result"]["columns"][0]["mean"], 3.0, 1e-9, "GBK numeric mean = 3.0")
    ctx.near(ana["d_tsv"]["result"]["columns"][0]["mean"], 2.0, 1e-9, "TSV numeric mean = 2.0")
    ctx.near(ana["d_bom"]["result"]["columns"][0]["mean"], 20.0, 1e-9, "BOM CSV mean = 20.0")
    ctx.check(res["status"] == "success", "all encoded datasets processed")
    ctx.metric("gbk_encoding", by["gbk.csv"]["encoding"])
    ctx.metric("gbk_delimiter", by["gbk.csv"]["delimiter"])


# ===========================================================================
# T12: JSON + XLSX inputs (with a wrong-sheet failure)
# ===========================================================================
def t12_json_xlsx(ctx):
    import openpyxl

    base, ind, outd, workd = make_env(ctx, "json_xlsx")
    write_text(os.path.join(ind, "recs.json"), json.dumps(
        [{"a": 1, "b": "x"}, {"a": 2, "b": "y"}, {"a": 3, "b": "x"}]))
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "sheet_a"
    ws.append(["k", "v"])
    ws.append(["p", 1])
    ws2 = wb.create_sheet("sheet_b")
    ws2.append(["u", "w"])
    for i in (1, 2, 3, 4):
        ws2.append([i, i * 2.0])
    wb.save(os.path.join(ind, "book.xlsx"))
    write_text(os.path.join(ind, "case.json"), json.dumps(
        {"case_id": "synthetic-jsonxlsx-012", "output_contract": {"statistics": ""}}))
    plan = {
        "datasets": [{"id": "j", "path": "recs.json"},
                     {"id": "x", "path": "book.xlsx", "sheet": "sheet_b"},
                     {"id": "bad", "path": "book.xlsx", "sheet": "nope"}],
        "cleaning": {"deduplicate": False, "missing": {"mode": "report"}, "outliers": {"method": "none"}},
        "analyses": [{"id": "dj", "type": "descriptive", "dataset": "j"},
                     {"id": "dx", "type": "descriptive", "dataset": "x"}],
        "plots": [],
    }
    plan_path = os.path.join(base, "plan.json")
    write_text(plan_path, json.dumps(plan))
    r = run_analyze(os.path.join(ind, "case.json"), ind, outd, workd, plan=plan_path)
    ctx.check(r.returncode == 1, "wrong sheet -> partial exit 1 (got %d)" % r.returncode)
    inv = load_json(os.path.join(outd, "input_inventory.json"))
    xl = [f for f in inv["files"] if f["path"] == "book.xlsx"][0]
    names = [s["name"] for s in xl["sheets"]]
    ctx.check(names == ["sheet_a", "sheet_b"], "XLSX sheets enumerated (%s)" % names)
    ctx.check(xl["sheets"][1]["rows"] == 4 and xl["sheets"][0]["rows"] == 1, "XLSX per-sheet row counts")
    res = load_json(os.path.join(outd, "analysis_results.json"))
    ana = {a["id"]: a for a in res["analyses"]}
    qc = load_json(os.path.join(outd, "quality_checks.json"))
    ctx.check(ana["dj"]["status"] == "ok" and ana["dj"]["result"]["n_rows"] == 3, "JSON dataset rows=3")
    ctx.check(ana["dx"]["status"] == "ok" and ana["dx"]["result"]["n_rows"] == 4, "XLSX sheet_b rows=4")
    ctx.near(ana["dj"]["result"]["columns"][0]["mean"], 2.0, 1e-9, "JSON numeric mean=2")
    ctx.near(ana["dx"]["result"]["columns"][1]["mean"], 5.0, 1e-9, "XLSX w mean=5")
    errs = [e for e in res["errors"] if "sheet" in str(e.get("error", ""))]
    ctx.check(len(errs) == 1 and errs[0]["step"] == "load_dataset:bad", "wrong sheet error recorded")
    ctx.check(qc["all_pass"] is False, "quality False on dataset load error")
    ctx.check("row_accounting_consistent" not in qc["summary"]["failed_ids"],
              "XLSX per-sheet row accounting stays consistent")
    ctx.check(res["status"] == "partial", "partial status")
    ctx.metric("xlsx_sheets", len(names))


# ===========================================================================
# T13: contract semantic mapping (exhaustive)
# ===========================================================================
def t13_contract_mapping(ctx):
    base, ind, outd, workd = make_env(ctx, "contract_map")
    header, rows = main_fixture()
    write_csv(os.path.join(ind, "data.csv"), header, rows)
    contract = {
        "cleaned_data": "x", "cleaned_table": "x", "statistical_results": "x", "statistics": "x",
        "figures": "x", "charts": "x", "plot_png": "x", "figure_data": "x",
        "report": "x", "report_html": "x", "code": "x", "scripts": "x",
        "logs": "x", "run_log": "x", "evidence": "x", "cleaning_log": "x",
        "quality_checks": "x", "quality_check": "x", "provenance": "x", "source_files": "x",
        "generic_result": "x", "interpretation": "x", "summary": "x",
        "nested": {"statistics": "nested stats", "figures": "nested figs"},
    }
    case = {"case_id": "synthetic-contract-013", "task": "contract mapping", "output_contract": contract,
            "meta_extra": {"note": "preserve me"}}
    write_text(os.path.join(ind, "case.json"), json.dumps(case))
    plan = {
        "datasets": [{"id": "main", "path": "data.csv"}],
        "cleaning": {"deduplicate": True, "missing": {"mode": "report"}, "outliers": {"method": "none"}},
        "analyses": [{"id": "d", "type": "descriptive", "dataset": "main", "columns": ["x", "y"]}],
        "plots": [{"id": "hist_x", "type": "histogram", "dataset": "main", "x": "x", "bins": 5},
                  {"id": "scatter_xy", "type": "scatter", "dataset": "main", "x": "x", "y": "y"}],
    }
    plan_path = os.path.join(base, "plan.json")
    write_text(plan_path, json.dumps(plan))
    r = run_analyze(os.path.join(ind, "case.json"), ind, outd, workd, plan=plan_path)
    ctx.check(r.returncode == 0, "exit 0 (got %d)" % r.returncode)
    result = load_json(os.path.join(outd, "result.json"))
    ctx.check(result["case_id"] == "synthetic-contract-013", "case_id preserved")
    ctx.check(result["output_contract"] == contract, "full output_contract preserved verbatim incl nested")
    mapping = result["contract_mapping"]
    ctx.check("nested.statistics" in mapping and mapping["nested.statistics"]["category"] == "statistics",
              "nested contract keys recorded in contract_mapping")
    files_exist = lambda v: all(isinstance(p, str) and os.path.isfile(os.path.join(outd, p))
                                for p in (v if isinstance(v, list) else [v]))
    ctx.check(result["cleaned_data"] == "cleaned_data.csv" and result["cleaned_table"] == "cleaned_data.csv",
              "cleaned_data/cleaned_table -> cleaned_data.csv")
    ctx.check(result["statistics"] == "analysis_results.json" and
              result["statistical_results"] == "analysis_results.json", "statistics -> analysis_results.json")
    ctx.check(isinstance(result["figures"], list) and len(result["figures"]) == 4 and
              all(p.endswith((".svg", ".png")) for p in result["figures"]), "figures -> list of 4 svg/png")
    ctx.check(result["charts"] == result["figures"], "charts -> same figure list")
    ctx.check(isinstance(result["plot_png"], list) and len(result["plot_png"]) == 2 and
              all(p.endswith(".png") for p in result["plot_png"]), "plot_png -> PNG-only list")
    ctx.check(isinstance(result["figure_data"], list) and len(result["figure_data"]) == 2 and
              all(p.endswith(".csv") and p.startswith("figures/") for p in result["figure_data"]),
              "figure_data -> plotted-data CSV list")
    ctx.check(result["report"] == "report.md" and result["report_html"] == "report.html",
              "report/report_html mapping")
    ctx.check(result["code"] == result["scripts"] == ["code/analyze_case.py", "code/finalize_result.py", "code/pipeline_state.py", "code/verify_outputs.py"],
              "code/scripts -> existing .py copies")
    ctx.check(result["logs"] == result["run_log"] == "run.log", "logs/run_log -> run.log")
    ctx.check("cleaning_log.json" in result["evidence"] and "quality_checks.json" in result["evidence"],
              "evidence -> list including cleaning_log and quality_checks")
    ctx.check(result["cleaning_log"] == "cleaning_log.json", "cleaning_log -> cleaning_log.json")
    ctx.check(result["quality_checks"] == result["quality_check"] == "quality_checks.json",
              "quality_checks/quality_check -> quality_checks.json")
    ctx.check(isinstance(result["provenance"], list) and "input_inventory.json" in result["provenance"] and
              "case_snapshot.json" in result["provenance"], "provenance -> inventory + snapshot")
    ctx.check(result["source_files"] == result["provenance"], "source_files -> provenance list")
    ctx.check(result["generic_result"] == "analysis_results.json", "generic_result -> analysis_results.json")
    ctx.check(result["interpretation"] == "report.md" and result["summary"] == "report.md",
              "interpretation/summary -> report.md")
    mapped_keys = [k for k in contract if k != "nested"]
    for key in mapped_keys + ["nested"]:
        ctx.check(files_exist(result[key]), "contract key %s resolves to existing path(s)" % key)
    ctx.check(all(result[k] != "result.json" for k in mapped_keys), "no semantic key mapped to result.json")
    ctx.check(all(mapping[k]["value"] != "result.json" for k in mapping if k.count(".") == 0 or True),
              "contract_mapping never points at result.json")
    snapshot = load_json(os.path.join(outd, "case_snapshot.json"))
    ctx.check(snapshot["case_id"] == "synthetic-contract-013" and
              snapshot["output_contract"] == contract and snapshot.get("meta_extra") == {"note": "preserve me"},
              "case snapshot preserves full case.json incl extra metadata")
    ctx.check("case_id" in result and result["deliverables"]["result"] == "result.json",
              "deliverables block records canonical artifacts")
    ctx.metric("contract_keys", len(contract))


# ===========================================================================
# T14: finalize_result quality-gating scenarios
# ===========================================================================
def _small_success_runner(ctx, name):
    base, ind, outd, workd = make_env(ctx, name)
    rows = [["g%d" % (i % 2), round(i * 1.5, 3)] for i in range(10)]
    write_csv(os.path.join(ind, "s.csv"), ["g", "v"], rows)
    case = {"case_id": "synthetic-finalize-%s" % name, "output_contract": {
        "cleaned_data": "c", "statistics": "s", "figures": "f", "quality_check": "q"}}
    write_text(os.path.join(ind, "case.json"), json.dumps(case))
    r = run_analyze(os.path.join(ind, "case.json"), ind, outd, workd, extra=["--auto-plan"])
    assert r.returncode == 0, "setup run failed: %s" % r.stderr[-400:]
    return base, ind, outd, workd, case


def t14_finalize_quality_gate(ctx):
    base, ind, outd, workd, case = _small_success_runner(ctx, "finalize_gate")
    # (a) clean finalize copy -> success
    d_ok = outd + "_ok"
    shutil.copytree(outd, d_ok)
    r_ok = run_finalize(os.path.join(ind, "case.json"), d_ok)
    ctx.check(r_ok.returncode == 0, "clean finalize exit 0 (got %d %s)" % (r_ok.returncode, r_ok.stdout[-200:]))
    res_ok = load_json(os.path.join(d_ok, "result.json"))
    ctx.check(res_ok["status"] == "success" and res_ok["quality_summary"]["all_pass"] is True,
              "clean finalize status success")
    ctx.check(res_ok["case_id"] == case["case_id"] and res_ok["output_contract"] == case["output_contract"],
              "clean finalize preserves case_id + contract")
    ctx.check(any(c.get("action") == "finalize_result" for c in res_ok["change_records"]),
              "finalize change record present")

    # (b) missing core artifact -> partial
    d_miss = outd + "_miss"
    shutil.copytree(outd, d_miss)
    os.remove(os.path.join(d_miss, "report.md"))
    r_miss = run_finalize(os.path.join(ind, "case.json"), d_miss)
    res_miss = load_json(os.path.join(d_miss, "result.json"))
    ctx.check(r_miss.returncode == 1 and res_miss["status"] == "partial",
              "missing report.md -> exit 1 partial (got exit %d status %s)" % (r_miss.returncode, res_miss["status"]))
    ctx.check(any("report.md" in str(e.get("measured", "")) for e in res_miss["errors"]),
              "missing core file recorded in errors")
    ctx.check(res_miss["case_id"] == case["case_id"] and res_miss["output_contract"] == case["output_contract"],
              "partial finalize still preserves case_id + contract")

    # (c) quality all_pass as string "true" -> must NOT be success
    d_str = outd + "_str"
    shutil.copytree(outd, d_str)
    q = load_json(os.path.join(d_str, "quality_checks.json"))
    q["all_pass"] = "true"
    write_text(os.path.join(d_str, "quality_checks.json"), json.dumps(q))
    r_str = run_finalize(os.path.join(ind, "case.json"), d_str)
    res_str = load_json(os.path.join(d_str, "result.json"))
    ctx.check(r_str.returncode == 1 and res_str["status"] == "partial",
              "string all_pass 'true' rejected -> partial (got %s)" % res_str["status"])
    ctx.check(any(e.get("step") == "quality_checks" for e in res_str["errors"]),
              "non-literal all_pass recorded as quality error")

    # (d) quality all_pass False -> partial
    d_false = outd + "_false"
    shutil.copytree(outd, d_false)
    q = load_json(os.path.join(d_false, "quality_checks.json"))
    q["all_pass"] = False
    if q.get("checks"):
        q["checks"][0]["passed"] = False
    write_text(os.path.join(d_false, "quality_checks.json"), json.dumps(q))
    r_false = run_finalize(os.path.join(ind, "case.json"), d_false)
    res_false = load_json(os.path.join(d_false, "result.json"))
    ctx.check(r_false.returncode == 1 and res_false["status"] == "partial", "quality False -> partial")

    # (e) unreadable case -> exit 2 failed
    d_bad = outd + "_badcase"
    shutil.copytree(outd, d_bad)
    bad_case = os.path.join(d_bad, "broken_case.json")
    write_text(bad_case, "{not valid json")
    r_bad = run_finalize(bad_case, d_bad)
    res_bad = load_json(os.path.join(d_bad, "result.json"))
    ctx.check(r_bad.returncode == 2 and res_bad["status"] == "failed", "unreadable case -> exit 2 failed")
    ctx.metric("finalize_scenarios", 5)


# ===========================================================================
# T15: cleaning modes (filter/dedup/drop_rows/remove; winsorize/mean/guard; mode)
# ===========================================================================
def t15a_cleaning_remove(ctx):
    base, ind, outd, workd = make_env(ctx, "clean_remove")
    rows = [
        ["yes", "1.0", "10", "5.0", "p"],
        ["yes", "2.0", "", "6.0", "q"],
        ["no", "3.0", "12", "7.0", "r"],
        ["yes", "2.0", "", "6.0", "q"],
        ["yes", "4.0", "14", "1000.0", "s"],
        ["yes", "5.0", "15", "8.0", "t"],
        ["yes", "6.0", "", "9.0", "u"],
    ]
    write_csv(os.path.join(ind, "c.csv"), ["keep", "a", "b", "c", "name"], rows)
    write_text(os.path.join(ind, "case.json"), json.dumps(
        {"case_id": "synthetic-clean-015a", "output_contract": {"cleaned_data": "", "cleaning_log": ""}}))
    plan = {
        "datasets": [{"id": "main", "path": "c.csv"}],
        "cleaning": {
            "deduplicate": True,
            "filters": [{"column": "keep", "op": "==", "value": "yes"}],
            "missing": {"mode": "drop_rows", "columns": ["a", "b"], "max_fraction": 0.9},
            "outliers": {"method": "zscore", "action": "remove", "factor": 1.0, "columns": ["c"]},
            "coerce_numeric": True,
        },
        "analyses": [{"id": "d", "type": "descriptive", "dataset": "main", "columns": ["a", "c"]}],
        "plots": [],
    }
    plan_path = os.path.join(base, "plan.json")
    write_text(plan_path, json.dumps(plan))
    r = run_analyze(os.path.join(ind, "case.json"), ind, outd, workd, plan=plan_path)
    ctx.check(r.returncode == 0, "exit 0 (got %d, err=%s)" % (r.returncode, r.stderr[-300:]))
    clog = load_json(os.path.join(outd, "cleaning_log.json"))["datasets"]["main"]
    qc = load_json(os.path.join(outd, "quality_checks.json"))
    steps = {s["step"]: s for s in clog["steps"]}
    ctx.check(clog["rows_raw"] == 7, "raw rows 7")
    ctx.check(steps["filter[0]"]["removed"] == 1 and steps["filter[0]"]["rows_after"] == 6, "filter removes 'no' row")
    ctx.check(steps["deduplicate"]["removed"] == 1 and steps["deduplicate"]["rows_after"] == 5, "dedup removes 1")
    ctx.check(steps["missing"]["details"]["removed"] == 2 and steps["missing"]["rows_after"] == 3,
              "drop_rows removes 2 rows with missing a/b")
    ctx.check(steps["outliers"]["details"]["removed_rows"] == 1 and steps["outliers"]["rows_after"] == 2,
              "zscore outlier removal drops 1 row")
    ctx.check(clog["rows_cleaned"] == 2 and clog["removed_total"] == 5, "cleaned 2 rows, removed total 5")
    # reference zscore on remaining c = [5, 1000, 8]
    cvals = np.array([5.0, 1000.0, 8.0])
    mean, sd = cvals.mean(), cvals.std(ddof=1)
    lo, hi = mean - 1.0 * sd, mean + 1.0 * sd
    ctx.check(1000.0 > hi and 5.0 >= lo and 8.0 <= hi, "reference zscore bounds isolate 1000")
    rec_c = [o for o in clog["outlier_summary"] if o["column"] == "c"][0]
    ctx.near(rec_c["lower"], lo, 1e-8, "zscore lower bound")
    ctx.near(rec_c["upper"], hi, 1e-8, "zscore upper bound")
    ctx.check(rec_c["n_flagged"] == 1 and rec_c["action"] == "remove", "1 cell flagged and removed")
    # evidence counts
    for rel, expect in [("evidence/removed_filter_main_0.csv", 1), ("evidence/removed_dedup_main.csv", 1),
                        ("evidence/removed_missing_main.csv", 2), ("evidence/removed_outliers_main.csv", 1)]:
        h, rr = read_csv(os.path.join(outd, rel))
        ctx.check(len(rr) == expect, "evidence %s has %d rows" % (rel, expect))
    h, cr = read_csv(os.path.join(outd, "cleaned_data.csv"))
    ctx.check(len(cr) == 2, "cleaned CSV has 2 rows")
    a_idx, c_idx, keep_idx, b_idx = h.index("a"), h.index("c"), h.index("keep"), h.index("b")
    ctx.check(all(row[keep_idx] == "yes" and row[b_idx] != "" and row[a_idx] != "" for row in cr),
              "remaining rows satisfy filter + non-missing constraints")
    ctx.check(sorted(float(row[a_idx]) for row in cr) == [1.0, 5.0], "remaining a values are 1.0 and 5.0")
    ctx.check(all(abs(float(row[c_idx]) - 1000.0) > 1 for row in cr), "outlier row removed")
    ctx.check(qc["all_pass"] is True, "quality all_pass True for cleaning audit")
    ctx.check("no_unrecorded_cleaning" not in qc["summary"]["failed_ids"], "no_unrecorded_cleaning passed")


def t15b_cleaning_winsorize_mean(ctx):
    base, ind, outd, workd = make_env(ctx, "clean_winsor")
    rows = [
        ["X", "1.0", "", "10"],
        ["Y", "2.0", "5", "12"],
        ["X", "", "7", "14"],
        ["Y", "4.0", "8", "15"],
        ["X", "", "9", "16"],
        ["Y", "6.0", "10", "100"],
        ["X", "", "11", "12"],
        ["Y", "8.0", "12", "13"],
    ]
    write_csv(os.path.join(ind, "w.csv"), ["g", "a", "b", "c"], rows)
    write_text(os.path.join(ind, "case.json"), json.dumps(
        {"case_id": "synthetic-clean-015b", "output_contract": {"cleaned_data": ""}}))
    plan = {
        "datasets": [{"id": "main", "path": "w.csv"}],
        "cleaning": {
            "deduplicate": False,
            "missing": {"mode": "mean", "columns": ["a", "b"], "max_fraction": 0.3},
            "outliers": {"method": "iqr", "action": "winsorize", "factor": 1.5, "columns": ["c"]},
            "filters": [],
        },
        "analyses": [{"id": "d", "type": "descriptive", "dataset": "main", "columns": ["a", "b", "c"]}],
        "plots": [],
    }
    plan_path = os.path.join(base, "plan.json")
    write_text(plan_path, json.dumps(plan))
    r = run_analyze(os.path.join(ind, "case.json"), ind, outd, workd, plan=plan_path)
    ctx.check(r.returncode == 0, "exit 0 (got %d, err=%s)" % (r.returncode, r.stderr[-300:]))
    clog = load_json(os.path.join(outd, "cleaning_log.json"))["datasets"]["main"]
    steps = {s["step"]: s for s in clog["steps"]}
    md = steps["missing"]["details"]
    ctx.check(md["mode"] == "mean", "missing mode mean")
    skipped = {s["column"]: s for s in md["skipped"]}
    ctx.check("a" in skipped and "max_fraction" in skipped["a"]["reason"],
              "column a (37.5% missing) skipped due to max_fraction=0.3")
    imps = {i["column"]: i for i in clog["imputations"]}
    ctx.check("b" in imps and imps["b"]["filled"] == 1, "column b imputed once")
    b_vals = np.array([5.0, 7.0, 8.0, 9.0, 10.0, 11.0, 12.0])
    ctx.near(imps["b"]["fill_value"], float(b_vals.mean()), 1e-9, "mean fill for b")
    cvals = np.array([10.0, 12.0, 14.0, 15.0, 16.0, 100.0, 12.0, 13.0])
    q1, q3 = np.percentile(cvals, [25, 75])
    lo, hi = q1 - 1.5 * (q3 - q1), q3 + 1.5 * (q3 - q1)
    rec_c = [o for o in clog["outlier_summary"] if o["column"] == "c"][0]
    ctx.near(rec_c["lower"], lo, 1e-8, "winsorize lower bound")
    ctx.near(rec_c["upper"], hi, 1e-8, "winsorize upper bound")
    ctx.check(rec_c["n_flagged"] == 1 and rec_c["n_winsorized"] == 1 and rec_c["action"] == "winsorize",
              "1 value winsorized")
    h, cr = read_csv(os.path.join(outd, "cleaned_data.csv"))
    cidx, aidx, bidx = h.index("c"), h.index("a"), h.index("b")
    c_out = [float(row[cidx]) for row in cr]
    ctx.near(max(c_out), hi, 1e-8, "cleaned c max clipped to upper bound")
    ctx.near(min(c_out), 10.0, 1e-9, "cleaned c min unchanged (10.0)")
    ctx.check(sum(1 for row in cr if row[aidx] == "") == 3, "a still has 3 missing cells (not imputed)")
    b_fill = float(b_vals.mean())
    ctx.check(cr[0][bidx] != "" and abs(float(cr[0][bidx]) - b_fill) < 1e-9,
              "b missing cell filled with mean")
    ctx.check(all(row[bidx] != "" for row in cr), "b column has no missing cells after imputation")
    dcol = {c["name"]: c for c in load_json(os.path.join(outd, "analysis_results.json"))["analyses"][0]["result"]["columns"]}
    ctx.check(dcol["a"]["n"] == 5 and dcol["a"]["missing"] == 3, "descriptive a n=5 missing=3")
    ctx.near(dcol["b"]["mean"], b_fill, 1e-9, "descriptive b mean equals fill value")
    ctx.near(dcol["c"]["max"], hi, 1e-8, "descriptive c max = winsorized bound")
    ctx.check(load_json(os.path.join(outd, "quality_checks.json"))["all_pass"] is True, "quality all_pass True")
    ctx.check(clog["rows_cleaned"] == 8, "winsorize does not drop rows")


def t15c_cleaning_mode(ctx):
    base, ind, outd, workd = make_env(ctx, "clean_mode")
    rows = [["p", "1"], ["q", "2"], ["p", "3"], ["", "4"], ["p", "5"], ["q", "6"], ["", "7"], ["p", "8"]]
    write_csv(os.path.join(ind, "m.csv"), ["cat", "v"], rows)
    write_text(os.path.join(ind, "case.json"), json.dumps(
        {"case_id": "synthetic-clean-015c", "output_contract": {"cleaned_data": ""}}))
    plan = {
        "datasets": [{"id": "main", "path": "m.csv"}],
        "cleaning": {"deduplicate": False,
                     "missing": {"mode": "mode", "columns": ["cat"], "max_fraction": 0.5},
                     "outliers": {"method": "none"}},
        "analyses": [{"id": "d", "type": "descriptive", "dataset": "main", "columns": ["cat"]}],
        "plots": [],
    }
    plan_path = os.path.join(base, "plan.json")
    write_text(plan_path, json.dumps(plan))
    r = run_analyze(os.path.join(ind, "case.json"), ind, outd, workd, plan=plan_path)
    ctx.check(r.returncode == 0, "exit 0 (got %d)" % r.returncode)
    clog = load_json(os.path.join(outd, "cleaning_log.json"))["datasets"]["main"]
    imp = clog["imputations"][0]
    ctx.check(imp["column"] == "cat" and imp["fill_value"] == "p" and imp["filled"] == 2,
              "categorical mode imputation fills 2 cells with 'p'")
    h, cr = read_csv(os.path.join(outd, "cleaned_data.csv"))
    ctx.check(all(row[0] in ("p", "q") for row in cr) and sum(1 for row in cr if row[0] == "p") == 6,
              "mode-imputed categorical column has 6 'p' and 2 'q'")
    ctx.check(load_json(os.path.join(outd, "quality_checks.json"))["all_pass"] is True, "quality all_pass True")


# ===========================================================================
# T16: determinism and portability (no absolute temp paths in artifacts)
# ===========================================================================
def t16_determinism_portability(ctx):
    base1, ind1, outd1, workd1 = make_env(ctx, "det_run1")
    base2, ind2, outd2, workd2 = make_env(ctx, "det_run2")
    header, rows = auto_fixture()
    case = {"case_id": "synthetic-det-016",
            "output_contract": {"cleaned_data": "", "statistics": "", "figures": "", "report": ""}}
    plans = {}
    for ind, case in [(ind1, case), (ind2, dict(case))]:
        write_csv(os.path.join(ind, "auto.csv"), header, rows)
        write_text(os.path.join(ind, "case.json"), json.dumps(case))
    r1 = run_analyze(os.path.join(ind1, "case.json"), ind1, outd1, workd1, extra=["--auto-plan"])
    r2 = run_analyze(os.path.join(ind2, "case.json"), ind2, outd2, workd2, extra=["--auto-plan"])
    ctx.check(r1.returncode == 0 and r2.returncode == 0, "both runs exit 0")
    res1 = load_json(os.path.join(outd1, "analysis_results.json"))
    res2 = load_json(os.path.join(outd2, "analysis_results.json"))
    strip = lambda res: json.dumps([a.get("result") for a in res["analyses"]], sort_keys=True)
    ctx.check(strip(res1) == strip(res2), "analysis results identical across runs")
    ctx.check(sha256_file(os.path.join(outd1, "cleaned_data.csv")) ==
              sha256_file(os.path.join(outd2, "cleaned_data.csv")), "cleaned CSV bytes identical")
    figs1 = {f["id"]: f for f in res1["figures"]}
    figs2 = {f["id"]: f for f in res2["figures"]}
    ctx.check(set(figs1) == set(figs2), "same figure ids across runs")
    same_svg = all(figs1[k]["files"]["svg"]["sha256"] == figs2[k]["files"]["svg"]["sha256"] for k in figs1)
    same_png = all(figs1[k]["files"]["png"]["sha256"] == figs2[k]["files"]["png"]["sha256"] for k in figs1)
    same_csv = all(figs1[k]["files"]["data_csv"]["sha256"] == figs2[k]["files"]["data_csv"]["sha256"] for k in figs1)
    ctx.check(same_csv, "plotted-data CSV bytes identical across runs")
    ctx.check(same_svg, "SVG bytes deterministic across runs")
    ctx.check(same_png, "PNG bytes deterministic across runs")
    # portability: no temp absolute path leakage in any text artifact
    leaks = []
    for root, dirs, names in os.walk(outd1):
        for n in names:
            p = os.path.join(root, n)
            if n.endswith((".png", ".jpg", ".jpeg")):
                continue
            try:
                txt = open(p, "r", encoding="utf-8", errors="ignore").read()
            except Exception:  # noqa: BLE001
                continue
            if ctx.root in txt or base1 in txt:
                leaks.append(os.path.relpath(p, outd1))
    ctx.check(not leaks, "no absolute temp paths in artifacts (leaks=%s)" % leaks)
    env = load_json(os.path.join(outd1, "environment.json"))
    ctx.check(env.get("network_used") is False, "environment records no network usage")
    ctx.metric("deterministic_svg", same_svg)
    ctx.metric("deterministic_png", same_png)


# ===========================================================================
# T17: fatal unreadable case / no data files
# ===========================================================================
def t17_fatal_inputs(ctx):
    # (a) invalid case.json
    base, ind, outd, workd = make_env(ctx, "fatal_case")
    write_text(os.path.join(ind, "case.json"), "{broken json,,,")
    r = run_cli([SCRIPT, "--case", os.path.join(ind, "case.json"), "--input-dir", ind,
                 "--output-dir", outd, "--work-dir", workd])
    ctx.check(r.returncode == 2, "invalid case.json -> exit 2 (got %d)" % r.returncode)
    res = load_json(os.path.join(outd, "result.json"))
    ctx.check(res["status"] == "failed" and res["errors"], "failed result.json with error record")
    ctx.check(any(e.get("step") == "load_case" for e in res["errors"]), "load_case error recorded")

    # (b) valid case, empty input dir
    base2, ind2, outd2, workd2 = make_env(ctx, "fatal_nodata")
    case = {"case_id": "synthetic-nodata-017", "output_contract": {"statistics": ""}}
    write_text(os.path.join(ind2, "case.json"), json.dumps(case))
    r2 = run_cli([SCRIPT, "--case", os.path.join(ind2, "case.json"), "--input-dir", ind2,
                  "--output-dir", outd2, "--work-dir", workd2])
    ctx.check(r2.returncode == 2, "no data files -> exit 2 (got %d)" % r2.returncode)
    res2 = load_json(os.path.join(outd2, "analysis_results.json"))
    result2 = load_json(os.path.join(outd2, "result.json"))
    qc2 = load_json(os.path.join(outd2, "quality_checks.json"))
    ctx.check(res2["status"] == "failed" and result2["status"] == "failed", "no-data status failed")
    ctx.check(result2["case_id"] == "synthetic-nodata-017" and
              result2["output_contract"] == case["output_contract"], "case_id + contract preserved in failed result")
    ctx.check(qc2["all_pass"] is False, "quality all_pass False")
    ctx.check(os.path.isfile(os.path.join(outd2, "input_inventory.json")), "inventory still written in fatal path")
    ctx.check(not res2.get("analyses") and not res2.get("figures"), "no fabricated analyses/figures")

    # (c) unreadable explicit plan
    base3, ind3, outd3, workd3 = make_env(ctx, "fatal_plan")
    write_csv(os.path.join(ind3, "d.csv"), ["x"], [["1"], ["2"]])
    write_text(os.path.join(ind3, "case.json"), json.dumps({"case_id": "synthetic-badplan-017c",
                                                           "output_contract": {"statistics": ""}}))
    bad_plan = os.path.join(base3, "bad_plan.json")
    write_text(bad_plan, "{not a plan")
    r3 = run_analyze(os.path.join(ind3, "case.json"), ind3, outd3, workd3, plan=bad_plan)
    ctx.check(r3.returncode == 2, "invalid explicit plan -> exit 2 (got %d)" % r3.returncode)
    res3 = load_json(os.path.join(outd3, "result.json"))
    ctx.check(res3["status"] == "failed", "bad plan status failed")


# ===========================================================================
# T18: static hygiene, dependency and network constraints
# ===========================================================================
def t18_hygiene(ctx):
    src = open(SCRIPT, encoding="utf-8").read()
    fin = open(FINALIZER, encoding="utf-8").read()
    req = open(REQUIREMENTS, encoding="utf-8").read()
    ctx.check(not re.search(r"^\s*(import|from)\s+statsmodels", src, re.M), "analyze_case does not import statsmodels")
    ctx.check(not re.search(r"^\s*(import|from)\s+statsmodels", fin, re.M), "finalize_result does not import statsmodels")
    for mod in ("requests", "socket", "urllib.request", "http.client", "urllib3", "aiohttp"):
        ctx.check(not re.search(r"^\s*(import|from)\s+%s" % re.escape(mod), src, re.M),
                  "analyze_case does not import %s" % mod)
    ctx.check("mode=ro" in src, "SQLite connections use URI mode=ro")
    ctx.check("PRAGMA query_only" in src, "SQLite sets PRAGMA query_only")
    ctx.check("validate_sql_readonly" in src, "SQL read-only validator present")
    for pkg in ("pandas", "numpy", "scipy", "matplotlib", "openpyxl"):
        ctx.check(pkg in req, "requirements.txt lists %s" % pkg)
    ctx.check("statsmodels" not in req.lower(), "requirements.txt does not require statsmodels")
    ctx.check("urllib.parse" in src and "urllib.request" not in src, "only urllib.parse used (no network requests)")
    ctx.check("matplotlib.use(\"Agg\"" in src, "matplotlib Agg backend forced")
    ctx.metric("source_files", 2)


# ===========================================================================
# T19: standalone finalize_result CLI success + manifest includes result.json
# ===========================================================================
def t19_finalize_standalone(ctx):
    base, ind, outd, workd, case = _small_success_runner(ctx, "finalize_standalone")
    # remove result.json, then regenerate via standalone finalize CLI
    os.remove(os.path.join(outd, "result.json"))
    r = run_finalize(os.path.join(ind, "case.json"), outd)
    ctx.check(r.returncode == 0, "standalone finalize exit 0 (got %d)" % r.returncode)
    res = load_json(os.path.join(outd, "result.json"))
    ctx.check(res["status"] == "success", "standalone finalize status success")
    ctx.check(res["case_id"] == case["case_id"] and res["output_contract"] == case["output_contract"],
              "case_id + output_contract preserved")
    for k in case["output_contract"]:
        vals = res[k] if isinstance(res[k], list) else [res[k]]
        ctx.check(all(isinstance(v, str) and os.path.isfile(os.path.join(outd, v)) for v in vals),
                  "promoted key %s points to existing files" % k)
    ctx.check(any(c.get("action") == "finalize_result" for c in res["change_records"]),
              "change_records includes finalize_result")
    ctx.check(isinstance(res.get("sources"), list) and len(res["sources"]) >= 1, "sources populated")
    ctx.check(isinstance(res.get("uncertainty"), list), "uncertainty list present")
    ctx.check(isinstance(res.get("errors"), list), "errors list present")
    # manifest from the analyze run must include result.json
    man = load_json(os.path.join(outd, "artifact_manifest.json"))
    paths = {f["path"]: f for f in man.get("files", [])}
    # standalone finalize rewrites result.json (new timestamp) but does not rewrite the manifest;
    # the fresh analyze run below verifies manifest coverage of result.json with matching hash.
    ctx.check(os.path.isfile(os.path.join(outd, "result.json")), "standalone finalize wrote result.json")
    # analyze-produced manifest (from a fresh run) must include result.json + quality
    base2, ind2, outd2, workd2, case2 = _small_success_runner(ctx, "finalize_manifest_check")
    man2 = load_json(os.path.join(outd2, "artifact_manifest.json"))
    paths2 = {f["path"]: f for f in man2.get("files", [])}
    ctx.check("result.json" in paths2 and "quality_checks.json" in paths2,
              "analyze final manifest includes quality_checks.json and result.json")
    ctx.check(paths2["result.json"]["sha256"] == sha256_file(os.path.join(outd2, "result.json")),
              "analyze final manifest result hash matches")
    ctx.check(all(sha256_file(os.path.join(outd2, p)) == m["sha256"] for p, m in paths2.items()),
              "all analyze manifest hashes match disk")


# ===========================================================================
# T20: SQLite auto plan (no explicit plan)
# ===========================================================================
def t20_sqlite_auto(ctx):
    base, ind, outd, workd = make_env(ctx, "sqlite_auto")
    build_sqlite_db(os.path.join(ind, "lab.sqlite"))
    case = {"case_id": "synthetic-sql-auto-020", "output_contract": {"statistics": "", "figures": ""}}
    write_text(os.path.join(ind, "case.json"), json.dumps(case))
    r = run_analyze(os.path.join(ind, "case.json"), ind, outd, workd, extra=["--auto-plan"])
    ctx.check(r.returncode == 0, "exit 0 (got %d, err=%s)" % (r.returncode, r.stderr[-300:]))
    plan = load_json(os.path.join(outd, "analysis_plan.json"))
    res = load_json(os.path.join(outd, "analysis_results.json"))
    qc = load_json(os.path.join(outd, "quality_checks.json"))
    ctx.check(plan["plan_origin"] == "auto", "sqlite auto plan origin auto")
    ctx.check(len(plan["datasets"]) == 1 and plan["datasets"][0]["path"] == "lab.sqlite", "auto discovers sqlite db")
    ctx.check(len(res["datasets"]) == 1 and res["datasets"][0]["format"] == "sqlite", "sqlite dataset loaded")
    ctx.check(any(a["type"] == "descriptive" for a in res["analyses"]), "auto descriptive on sqlite table")
    ctx.check(all(a["status"] == "ok" for a in res["analyses"]), "all sqlite auto analyses ok")
    ctx.check(qc["all_pass"] is True, "quality all_pass True")
    inv = load_json(os.path.join(outd, "input_inventory.json"))
    tabs = inv["files"][0]["tables"]
    names = [t["name"] for t in tabs]
    ctx.check(names == ["empty_t", "measurements"], "inventory lists empty_t and measurements")
    ctx.check([t["rows"] for t in tabs] == [0, 12], "inventory row counts 0 and 12")


# ===========================================================================
# T21: constant / all-missing columns with auto plan
# ===========================================================================
def t21_constant_empty_columns(ctx):
    base, ind, outd, workd = make_env(ctx, "const_empty")
    rows = [["A", "5", "", "1.0"], ["B", "5", "", "2.5"], ["A", "5", "", "3.0"],
            ["B", "5", "", "4.5"], ["A", "5", "", "5.0"], ["B", "5", "", "6.5"]]
    write_csv(os.path.join(ind, "data.csv"), ["g", "const", "empty", "y"], rows)
    write_text(os.path.join(ind, "case.json"), json.dumps(
        {"case_id": "synthetic-const-021", "output_contract": {"statistics": "", "figures": ""}}))
    r = run_analyze(os.path.join(ind, "case.json"), ind, outd, workd, extra=["--auto-plan"])
    ctx.check(r.returncode == 0, "exit 0 (got %d, err=%s)" % (r.returncode, r.stderr[-300:]))
    res = load_json(os.path.join(outd, "analysis_results.json"))
    qc = load_json(os.path.join(outd, "quality_checks.json"))
    prof = load_json(os.path.join(outd, "data_profile.json"))
    types = {c["name"]: c["inferred_type"] for c in prof["datasets"][0]["columns"]}
    ctx.check(types["empty"] == "unknown" and types["const"] == "numeric" and types["g"] == "categorical",
              "profile types: empty=unknown, const=numeric, g=categorical")
    ctx.check(all(a["status"] == "ok" for a in res["analyses"]), "no auto analysis fails on constant/empty columns")
    ctx.check(qc["all_pass"] is True, "quality all_pass True")
    d = [a for a in res["analyses"] if a["type"] == "descriptive"][0]["result"]
    dc = {c["name"]: c for c in d["columns"]}
    ctx.check(dc["empty"]["n"] == 0 and dc["empty"]["type"] == "unknown", "empty column n=0 unknown")
    ctx.near(dc["const"]["mean"], 5.0, 1e-12, "constant column mean 5")
    ctx.near(dc["const"]["sd"], 0.0, 1e-12, "constant column sd 0")
    ctx.check(not any(a["type"] == "regression" for a in res["analyses"]),
              "auto plan skips regression when no non-constant predictor pair exists")
    for name in ("analysis_results.json", "quality_checks.json"):
        txt = open(os.path.join(outd, name), encoding="utf-8").read()
        ctx.check(not re.search(r"(:\s*|\[\s*)(NaN|-?Infinity)(\s*[,}\]])", txt), "no NaN tokens in %s" % name)


# ===========================================================================
# T22: multi-dataset (CSV + SQLite) with per-dataset cleaned files
# ===========================================================================
def t22_multi_dataset(ctx):
    base, ind, outd, workd = make_env(ctx, "multi_ds")
    build_sqlite_db(os.path.join(ind, "lab.sqlite"))
    write_csv(os.path.join(ind, "data.csv"), ["g", "v"], [["A", "1"], ["B", "2"], ["A", "3"], ["A", "3"]])
    case = {"case_id": "synthetic-multi-022", "output_contract": {"cleaned_data": "", "statistics": "", "figures": ""}}
    write_text(os.path.join(ind, "case.json"), json.dumps(case))
    plan = {
        "datasets": [{"id": "main", "path": "data.csv"},
                     {"id": "db", "path": "lab.sqlite", "format": "sqlite", "table": "measurements"}],
        "cleaning": {"deduplicate": True, "missing": {"mode": "report"}, "outliers": {"method": "none"}},
        "analyses": [{"id": "d_main", "type": "descriptive", "dataset": "main", "columns": ["v"]},
                     {"id": "sql_db", "type": "sql", "dataset": "db",
                      "query": "SELECT grp, COUNT(*) AS n FROM measurements GROUP BY grp ORDER BY grp"}],
        "plots": [{"id": "bar_main", "type": "bar", "dataset": "main", "x": "g", "agg": "count"}],
    }
    plan_path = os.path.join(base, "plan.json")
    write_text(plan_path, json.dumps(plan))
    r = run_analyze(os.path.join(ind, "case.json"), ind, outd, workd, plan=plan_path)
    ctx.check(r.returncode == 0, "exit 0 (got %d, err=%s)" % (r.returncode, r.stderr[-300:]))
    res = load_json(os.path.join(outd, "analysis_results.json"))
    result = load_json(os.path.join(outd, "result.json"))
    qc = load_json(os.path.join(outd, "quality_checks.json"))
    clog = load_json(os.path.join(outd, "cleaning_log.json"))
    ctx.check(os.path.isfile(os.path.join(outd, "cleaned_data.csv")), "primary cleaned_data.csv exists")
    ctx.check(os.path.isfile(os.path.join(outd, "cleaned_db.csv")), "secondary cleaned_db.csv exists")
    ctx.check(clog["datasets"]["main"]["rows_cleaned"] == 3 and clog["datasets"]["db"]["rows_cleaned"] == 12,
              "per-dataset cleaned row counts 3 and 12")
    ctx.check(clog["totals"]["rows_raw"] == 16 and clog["totals"]["rows_cleaned"] == 15, "totals rows 16 -> 15")
    ana = {a["id"]: a for a in res["analyses"]}
    ctx.check(ana["d_main"]["status"] == "ok" and ana["sql_db"]["status"] == "ok", "both analyses ok")
    ctx.check(ana["sql_db"]["result"]["row_count"] == 2, "sqlite SQL row_count 2")
    ctx.check(qc["all_pass"] is True and result["status"] == "success", "success + quality pass")
    ctx.check(isinstance(result["cleaned_data"], list) and
              result["cleaned_data"] == ["cleaned_data.csv", "cleaned_db.csv"],
              "contract cleaned_data -> list of both cleaned CSVs")
    ctx.check(isinstance(result["figures"], list) and len(result["figures"]) == 2, "bar figure svg+png mapped")


# ===========================================================================
# T23: bar aggregation variants + plot rejection
# ===========================================================================
def t23_bar_variants(ctx):
    base, ind, outd, workd = make_env(ctx, "bar_variants")
    rows = []
    for i in range(12):
        rows.append(["cat%d" % (i % 3), "h%d" % (i % 2), str(i + 1)])
    write_csv(os.path.join(ind, "b.csv"), ["x", "hue", "y"], rows)
    write_text(os.path.join(ind, "case.json"), json.dumps(
        {"case_id": "synthetic-bar-023", "output_contract": {"figures": "", "figure_data": ""}}))
    plan = {
        "datasets": [{"id": "main", "path": "b.csv"}],
        "cleaning": {"deduplicate": False, "missing": {"mode": "report"}, "outliers": {"method": "none"}},
        "analyses": [{"id": "d", "type": "descriptive", "dataset": "main", "columns": ["y"]}],
        "plots": [
            {"id": "bar_med_ci", "type": "bar", "dataset": "main", "x": "x", "y": "y",
             "agg": "median", "error": "ci95"},
            {"id": "bar_hue_sum", "type": "bar", "dataset": "main", "x": "x", "y": "y",
             "group": "hue", "agg": "sum", "error": "none"},
            {"id": "hist_plain", "type": "histogram", "dataset": "main", "x": "y", "bins": 4},
            {"id": "bad_bar", "type": "bar", "dataset": "main", "x": "missing_col", "y": "y"},
        ],
    }
    plan_path = os.path.join(base, "plan.json")
    write_text(plan_path, json.dumps(plan))
    r = run_analyze(os.path.join(ind, "case.json"), ind, outd, workd, plan=plan_path)
    ctx.check(r.returncode == 1, "one bad bar plot -> partial exit 1 (got %d)" % r.returncode)
    res = load_json(os.path.join(outd, "analysis_results.json"))
    figs = {f["id"]: f for f in res["figures"]}
    ctx.check(figs["bar_med_ci"]["status"] == "ok" and figs["bar_hue_sum"]["status"] == "ok" and
              figs["hist_plain"]["status"] == "ok", "valid bar/hist figures ok")
    ctx.check(figs["bad_bar"]["status"] == "failed", "bad bar failed")
    h, rr = read_csv(os.path.join(outd, "figures", "bar_med_ci.csv"))
    bycat = {}
    for row in rr:
        bycat.setdefault(row[0], []).append(row)
    for cat, crows in bycat.items():
        vals = np.array([i + 1 for i in range(12) if "cat%d" % (i % 3) == cat], float)
        ctx.near(float(crows[0][2]), float(np.median(vals)), 1e-9, "bar median %s" % cat)
        ctx.check(crows[0][5] != "" and crows[0][6] != "", "bar ci95 bounds present for %s" % cat)
        ctx.check(float(crows[0][5]) <= float(crows[0][2]) <= float(crows[0][6]), "median inside ci95 %s" % cat)
    h2, rr2 = read_csv(os.path.join(outd, "figures", "bar_hue_sum.csv"))
    ctx.check(len(rr2) == 6, "hue bar csv has 3 categories x 2 hues = 6 rows")
    sums = {(row[0], row[1]): float(row[3]) for row in rr2}
    for cat_i in range(3):
        for hue_i in range(2):
            vals = [i + 1 for i in range(12) if i % 3 == cat_i and i % 2 == hue_i]
            ctx.near(sums[("cat%d" % cat_i, "h%d" % hue_i)], float(sum(vals)), 1e-9,
                     "bar sum cat%d hue%d" % (cat_i, hue_i))
    h3, rr3 = read_csv(os.path.join(outd, "figures", "hist_plain.csv"))
    ctx.check(len(rr3) == 4 and sum(int(float(r[3])) for r in rr3) == 12, "plain histogram 4 bins summing to 12")
    ctx.check(figs["bar_med_ci"]["aggregation"].startswith("agg=median"), "aggregation string recorded")
    ctx.check(figs["bar_med_ci"]["n"] == 12, "figure n records observations used")


# ===========================================================================
# T24: numeric analysis edge: collinear predictor, constant predictor, rename, filter ops
# ===========================================================================
def t24_edge_modeling(ctx):
    base, ind, outd, workd = make_env(ctx, "edge_model")
    rows = []
    for i in range(20):
        x = float(i + 1)
        rows.append([x, 2.0 * x, 5.0, "g%d" % (i % 2), round(3.0 + 0.5 * x, 4)])
    write_csv(os.path.join(ind, "m.csv"), ["x", "x2", "const", "grp", "y"], [[str(v) for v in r] for r in rows])
    write_text(os.path.join(ind, "case.json"), json.dumps(
        {"case_id": "synthetic-model-024", "output_contract": {"statistics": ""}}))
    plan = {
        "datasets": [{"id": "main", "path": "m.csv"}],
        "cleaning": {"deduplicate": False, "missing": {"mode": "report"}, "outliers": {"method": "none"},
                     "filters": [{"column": "x", "op": "between", "value": [1, 20]}],
                     "rename": {"y2": "y"}},
        "analyses": [
            {"id": "reg_collinear", "type": "regression", "dataset": "main",
             "response": "y2", "predictors": ["x", "x2", "const"], "categorical": ["grp"]},
            {"id": "desc", "type": "descriptive", "dataset": "main", "columns": ["y2", "x"]},
        ],
        "plots": [],
    }
    plan_path = os.path.join(base, "plan.json")
    write_text(plan_path, json.dumps(plan))
    r = run_analyze(os.path.join(ind, "case.json"), ind, outd, workd, plan=plan_path)
    ctx.check(r.returncode == 0, "exit 0 (got %d, err=%s)" % (r.returncode, r.stderr[-400:]))
    res = load_json(os.path.join(outd, "analysis_results.json"))
    clog = load_json(os.path.join(outd, "cleaning_log.json"))["datasets"]["main"]
    ctx.check(clog.get("renamed_columns") == {"y": "y2"}, "rename new<-old recorded")
    ctx.check(clog["rows_cleaned"] == 20, "between filter keeps all 20 rows")
    ana = {a["id"]: a for a in res["analyses"]}
    reg = ana["reg_collinear"]["result"]
    dropped = {d["term"] for d in reg["dropped_terms"]}
    ctx.check("x2" in dropped, "collinear x2 term dropped (x2 = 2*x)")
    ctx.check("const" in dropped, "constant term dropped")
    kept = [t["term"] for t in reg["terms"]]
    ctx.check(kept == ["(Intercept)", "x", "grp=g1"], "remaining terms: intercept, x, grp=g1 (got %s)" % kept)
    # reference OLS on y ~ x + I(grp=g1)
    X = np.column_stack([np.ones(20), np.arange(1.0, 21.0), [1.0 if i % 2 == 0 else 0.0 for i in range(20)]])
    y = 3.0 + 0.5 * np.arange(1.0, 21.0)
    ols = manual_ols(X, y)
    for i, t in enumerate(reg["terms"]):
        ctx.near(t["coefficient"], float(ols["beta"][i]), 1e-8, "coef %s" % t["term"])
        ctx.near(t["se"], float(ols["se"][i]), 1e-8, "se %s" % t["term"])
    ctx.near(reg["r2"], 1.0, 1e-9, "R2 = 1 for exact linear data")
    ctx.check(any("collinear" in n for n in reg["assumption_notes"]), "assumption notes mention dropped collinear terms")
    ctx.check(load_json(os.path.join(outd, "quality_checks.json"))["all_pass"] is True, "quality all_pass True")
    # report mentions dropped terms
    report = open(os.path.join(outd, "report.md"), encoding="utf-8").read()
    ctx.check("x2" in report and "Dropped terms" in report, "report documents dropped terms")


# ===========================================================================
# main
# ===========================================================================
TESTS = [
    ("T01", "main explicit-plan analysis with numeric reference checks", t01_main_explicit),
    ("T02", "two-group Welch t + Mann-Whitney + Cohen d", t02_two_group),
    ("T03", "auto-plan mode labelled exploratory", t03_auto_plan),
    ("T04", "inspect-only writes inventory+profile only", t04_inspect_only),
    ("T05", "SQLite read-only SELECT/params/PRAGMA/EXPLAIN/WITH", t05_sqlite_success),
    ("T06", "SQLite DML/DDL/ATTACH/multi-statement rejected, no mutation", t06_sql_rejected),
    ("T07", "missing analysis columns -> partial, no false success", t07_missing_column),
    ("T08", "missing dataset -> partial (one valid) / fatal (none valid)", t08_missing_dataset),
    ("T09", "empty table handled honestly", t09_empty_table),
    ("T10", "non-numeric values / bad types handled honestly", t10_bad_types),
    ("T11", "CSV encoding + delimiter detection (GBK/BOM/TSV)", t11_encoding),
    ("T12", "JSON + XLSX multi-sheet ingestion with wrong-sheet failure", t12_json_xlsx),
    ("T13", "contract semantic mapping + preservation", t13_contract_mapping),
    ("T14", "finalize_result quality gating (success/partial/failed/exit2)", t14_finalize_quality_gate),
    ("T15a", "cleaning: filter/dedup/drop_rows/zscore remove", t15a_cleaning_remove),
    ("T15b", "cleaning: winsorize/mean imputation/max_fraction guard", t15b_cleaning_winsorize_mean),
    ("T15c", "cleaning: categorical mode imputation", t15c_cleaning_mode),
    ("T16", "deterministic rerun + portable artifacts", t16_determinism_portability),
    ("T17", "fatal unreadable case/plan/no-data handling", t17_fatal_inputs),
    ("T18", "static hygiene: no statsmodels/network, read-only SQLite", t18_hygiene),
    ("T19", "standalone finalize_result CLI + manifest coverage", t19_finalize_standalone),
    ("T20", "SQLite auto plan discovery", t20_sqlite_auto),
    ("T21", "constant / all-missing columns with auto plan", t21_constant_empty_columns),
    ("T22", "multi-dataset CSV + SQLite cleaned files and mapping", t22_multi_dataset),
    ("T23", "bar agg median/ci95, hue sum, plain histogram, bad plot", t23_bar_variants),
    ("T24", "rename, between filter, collinear/constant predictor screening", t24_edge_modeling),
]


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    keep = "--keep" in argv
    t_start = time.time()
    tmp = tempfile.mkdtemp(prefix="analysis_selftest_")
    ctx = Ctx(tmp)
    print("Synthetic selftest: %d cases (all data generated in temporary dirs; NO official datasets)" % len(TESTS))
    try:
        for cid, title, fn in TESTS:
            run_case(ctx, cid, title, fn)
    finally:
        if keep:
            print("kept temp dir:", tmp)
        else:
            shutil.rmtree(tmp, ignore_errors=True)

    cases_total = len(ctx.cases)
    cases_passed = sum(1 for c in ctx.cases if c["status"] == "pass")
    cases_failed = cases_total - cases_passed
    assertions_total = ctx.total_assertions
    assertions_failed = ctx.total_failed
    assertions_passed = assertions_total - assertions_failed

    # portable observed metrics (no temp paths)
    metrics = {
        "cases_total": cases_total,
        "cases_passed": cases_passed,
        "assertions_total": assertions_total,
        "assertions_passed": assertions_passed,
        "assertions_failed": assertions_failed,
        "elapsed_sec": round(time.time() - t_start, 2),
        "per_case_assertions": {c["id"]: c["assertions"] for c in ctx.cases},
        "observed": {c["id"]: c["metrics"] for c in ctx.cases if c["metrics"]},
    }
    result = {
        "suite": "synthetic-cli-selftest",
        "synthetic_only": True,
        "official_results": False,
        "official_datasets_used": [],
        "note": ("All fixtures in this suite are synthetic and generated inside temporary directories. "
                 "No official cases, no official datasets (Concrete/Iris/Wine) and no official SQLite "
                 "databases were available or used. No official score or benchmark result is claimed."),
        "generated_at_utc": datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat(),
        "environment": {
            "python": sys.version.split()[0],
            "numpy": np.__version__,
            "scipy": __import__("scipy").__version__,
            "pandas": __import__("pandas").__version__,
            "matplotlib": __import__("matplotlib").__version__,
            "openpyxl": __import__("openpyxl").__version__,
            "statsmodels_required": False,
            "network_used": False,
        },
        "command": "python3 eval/selftest.py",
        "cases_total": cases_total,
        "cases_passed": cases_passed,
        "cases_failed": cases_failed,
        "assertions_total": assertions_total,
        "assertions_passed": assertions_passed,
        "assertions_failed": assertions_failed,
        "all_passed": bool(cases_failed == 0 and assertions_failed == 0),
        "observed_metrics": metrics,
        "cases": [
            {
                "id": c["id"],
                "title": c["title"],
                "status": c["status"],
                "assertions": c["assertions"],
                "assertions_passed": c["passed"],
                "assertions_failed": c["failed"],
                "observed": c["metrics"],
            }
            for c in ctx.cases
        ],
        "limitations": [
            "Synthetic fixtures only; official Concrete/Iris/Wine datasets and official SQLite databases are not present locally and were not tested.",
            "Statistical checks compare engine output against direct numpy/scipy reference computations on the same synthetic data; they do not validate scientific interpretations.",
            "Excel tests use .xlsx written by openpyxl; legacy .xls is not supported by the engine.",
            "SQLite tests use small in-memory-created on-disk databases; very large databases, locks and permission-denied cases were not simulated beyond read-only URI mode.",
            "Determinism was checked on two runs in one environment; cross-platform byte identity of PNG/SVG is not claimed.",
            "Power analysis, non-parametric post-hoc Dunn tests, mixed models and time-series models are out of scope; regression is OLS only.",
            "Chinese (GBK/BOM) tests cover decoding and parsing only; plotting Chinese text depends on installed fonts and was not asserted.",
        ],
    }
    text = json.dumps(result, ensure_ascii=False, indent=1)
    # portability guard: no absolute temp paths anywhere in the result JSON
    if tmp in text or "/tmp/" in text:
        text = text.replace(tmp, "<tmp>").replace("/tmp/", "<tmp>/")
    with open(RESULT_JSON, "w", encoding="utf-8") as fh:
        fh.write(text + "\n")

    print("")
    print("TOTAL: cases %d/%d passed | assertions %d/%d passed, %d failed | elapsed %.1fs" % (
        cases_passed, cases_total, assertions_passed, assertions_total, assertions_failed,
        metrics["elapsed_sec"]))
    print("written:", os.path.relpath(RESULT_JSON, ROOT) if RESULT_JSON.startswith(ROOT) else RESULT_JSON)
    return 0 if result["all_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
