#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""End-to-end tests for task-shaped multi-figure orchestration (synthetic data)."""
from __future__ import annotations

import csv
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "scripts" / "run_case.py"
RESULT = Path(__file__).resolve().with_name("multifigure_result.json")
CONTRACT = {
    "figure": "all requested editable figures and previews",
    "caption": "standalone caption for every figure",
    "chart_choice": "task-shaped chart choices",
    "plotting_code": "reproducible code",
    "statistics": "per-figure statistics or full correlation matrix",
    "quality_check": "per-figure audit",
    "cleaned_data": "cleaned source rows",
}


def make_case(root: Path, case_id: str, task: str, rows, fields):
    root.mkdir(parents=True, exist_ok=True)
    (root / "case.json").write_text(json.dumps({
        "case_id": case_id, "task": task, "output_contract": CONTRACT,
    }, ensure_ascii=False), encoding="utf-8")
    with (root / "sample.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def run(input_dir: Path, work: Path, output: Path, extra=()):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run([sys.executable, str(CLI), "--input", str(input_dir),
                           "--work", str(work), "--output", str(output), *extra],
                          text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=300, check=False, env=env)


def result(output: Path):
    return json.loads((output / "result.json").read_text(encoding="utf-8"))


def main():
    records = []

    def case(name, input_dir, extra=()):
        work, output = input_dir.parent / "work", input_dir.parent / "output"
        proc = run(input_dir, work, output, extra)
        failures = []
        record = {"name": name, "returncode": proc.returncode, "status": None,
                  "assertions": 0, "failures": failures, "result": None}
        records.append(record)

        def check(condition, label):
            record["assertions"] += 1
            if not condition:
                failures.append(label)

        check(proc.returncode == 0, "exit 0: " + proc.stdout[-300:] + proc.stderr[-300:])
        check((output / "result.json").is_file(), "result.json exists")
        r = result(output)
        record["status"] = r.get("status")
        record["result"] = r
        check(r.get("status") == "success", "success status")
        for key in CONTRACT:
            check(key in r and r[key] not in (None, "", [], {}), "contract key " + key)
        return r, output, check

    with tempfile.TemporaryDirectory(prefix="viz-multifigure-") as tmp:
        temp = Path(tmp)
        rows = []
        for gi, group in enumerate(("control", "treatment")):
            for i in range(12):
                rows.append({"group": group, "alpha": 1 + gi + i * 0.1,
                             "beta": 2 + 2 * gi + i * 0.2,
                             "gamma": 4 + 3 * gi + i * 0.3})
        multi = temp / "multi" / "input"
        make_case(multi, "synthetic-three-outcomes", "Compare all variables by group",
                  rows, ["group", "alpha", "beta", "gamma"])
        r, out, check = case("three_outcomes_with_student_t_ci", multi,
                             ("--chart", "bar", "--error", "ci95"))
        check(r["figure"]["count"] == 3, "exactly three figures")
        check([e["variable"] for e in r["figures"]] == ["alpha", "beta", "gamma"],
              "all and only requested outcomes")
        check(all(e["chart"] == "bar" for e in r["figures"]), "explicit grouped bars")
        check("Student-t" in r["caption"], "Student-t CI defined in captions")
        for i in (1, 2, 3):
            for ext in ("svg", "pdf", "png"):
                check((out / f"figure_{i}.{ext}").is_file(), f"figure_{i}.{ext}")
            check((out / f"cleaned_table_{i}.csv").is_file(), f"cleaned_table_{i}.csv")
            check((out / f"audit_{i}.json").is_file(), f"audit_{i}.json")

        # Shared tokens such as length must not pull sibling columns into a
        # single-trait request.  Unrelated README tables must not become rules.
        exact = temp / "exact" / "input"
        exact_rows = []
        for gi, group in enumerate(("A", "B")):
            for i in range(10):
                exact_rows.append({"group": group, "a_length": 2 + gi + i * 0.1,
                                   "b_length": 5 + gi + i * 0.2})
        make_case(exact, "synthetic-exact-a-length", "Compare a_length by group",
                  exact_rows, ["group", "a_length", "b_length"])
        (exact / "README.md").write_text(
            "| 字段 | 单位 | 缺失码 | 有效范围 |\n|---|---|---|---|\n"
            "| a_length | mg/L | NA | 0-0 |\n", encoding="utf-8")
        r, out, check = case("exact_single_trait_and_readme_negative", exact)
        variables = r["chart_choice"]["variables"]
        check(variables["y"] == "a_length", "a_length is the only y")
        check(variables["n"] == 20, "README table did not invalidate values")
        check(not (out / "figure_2.svg").exists(), "no sibling b_length figure")

        # Numeric class codes are grouping labels, not another chemical assay.
        wine = temp / "wine" / "input"
        wine_rows = []
        for gi, cls in enumerate((1, 2, 3)):
            for i in range(8):
                wine_rows.append({"class": cls, "alpha": 1 + gi + i * 0.1,
                                  "beta": 2 + 2 * gi + i * 0.2,
                                  "gamma": 4 + 3 * gi + i * 0.3})
        make_case(wine, "synthetic-numeric-class", "按 class 分组比较各化学成分差异，给出效应量与置信区间",
                  wine_rows, ["class", "alpha", "beta", "gamma"])
        wine_case_path = wine / "case.json"
        wine_case = json.loads(wine_case_path.read_text(encoding="utf-8"))
        wine_case["output_contract"].update({
            "group_differences": "per-outcome tests",
            "effect_sizes": "per-outcome effect sizes",
            "confidence_intervals": "mean, pairwise and effect intervals",
            "interpretation": "standalone interpretation",
        })
        wine_case_path.write_text(json.dumps(wine_case, ensure_ascii=False), encoding="utf-8")
        r, out, check = case("numeric_class_excluded_from_outcomes", wine)
        check(r["figure"]["count"] == 3, "three chemical outcomes")
        check("class" not in [e["variable"] for e in r["figures"]], "class is not plotted as y")
        check(all(e["statistics"]["tests"] for e in r["figures"]), "group tests present")
        check(len(r["group_differences"]["tests"]) == 3, "three actual omnibus tests")
        check(len(r["effect_sizes"]) == 3, "three actual effect sizes")
        check(len(r["confidence_intervals"]["mean_ci95"]) == 3, "three actual mean CIs")
        check(r["output_contract_fields"]["group_differences"] == "group_differences",
              "group_differences is not generic summary")
        check(r["output_contract_fields"]["effect_sizes"] == "effect_sizes",
              "effect_sizes is not generic summary")
        check(r["output_contract_fields"]["confidence_intervals"] == "confidence_intervals",
              "confidence_intervals is not generic summary")
        check(r["interpretation"] == r["caption"], "interpretation uses actual captions")

        sql_input = temp / "sql" / "input"
        sql_input.mkdir(parents=True)
        (sql_input / "case.json").write_text(json.dumps({
            "case_id": "synthetic-read-only-sql",
            "task": "Show the distribution of value in the treatment rows selected by the supplied SQL",
            "output_contract": CONTRACT,
        }), encoding="utf-8")
        connection = sqlite3.connect(sql_input / "research.db")
        connection.execute("CREATE TABLE measurements (sample_id INTEGER, grp TEXT, value REAL)")
        for group in ("control", "treatment"):
            for i in range(10):
                connection.execute("INSERT INTO measurements VALUES (?,?,?)",
                                   (i, group, 1 + i + (group == "treatment")))
        connection.commit()
        connection.close()
        query_input = temp / "sql" / "query-input"
        sql = "SELECT sample_id, grp, value FROM measurements WHERE grp = 'treatment'"
        proc = subprocess.run([sys.executable, str(ROOT / "scripts" / "sql_query.py"),
                               "--input", str(sql_input), "--database", "research.db",
                               "--sql", sql, "--output", str(query_input)],
                              text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=30, check=False)
        assert proc.returncode == 0, proc.stderr
        r, out, check = case("read_only_sql_filter_and_provenance", query_input)
        check(r["summary"]["n"] == 10, "SQL WHERE controls n")
        check(r["provenance"]["source_query"]["row_count"] == 10, "query row provenance")
        check(r["provenance"]["source_query"]["sql"] == sql, "exact SQL retained")
        check(r["sources"][0]["kind"] == "sqlite_query", "database query is first source")
        rejected = subprocess.run([sys.executable, str(ROOT / "scripts" / "sql_query.py"),
                                   "--input", str(sql_input), "--database", "research.db",
                                   "--sql", "DELETE FROM measurements", "--output", str(temp / "sql" / "bad")],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  timeout=30, check=False)
        check(rejected.returncode != 0, "mutation SQL rejected")
        connection = sqlite3.connect(sql_input / "research.db")
        count = connection.execute("SELECT COUNT(*) FROM measurements").fetchone()[0]
        connection.close()
        check(count == 20, "source database unchanged")

        corr = temp / "corr" / "input"
        corr_rows = []
        for i in range(1, 31):
            corr_rows.append({"x1": i, "x2": 2 * i + 1, "x3": (i % 7) - 3,
                              "x4": 100 - i * i * 0.05})
        make_case(corr, "synthetic-full-matrix",
                  "Show the correlation matrix and pairwise relationships among all numeric variables",
                  corr_rows, ["x1", "x2", "x3", "x4"])
        r, out, check = case("full_pairwise_correlation_matrix", corr)
        check(r["chart_choice"]["chosen"] == "correlation_heatmap", "heatmap selected")
        check(r["figure"]["count"] == 1, "one complete matrix figure")
        stats = r["statistics"]["figures"][0]["statistics"]
        check(len(stats["fields"]) == 4, "all four fields present")
        check(len(stats["matrix"]) == 4 and all(len(row) == 4 for row in stats["matrix"]),
              "4x4 coefficients")
        check(len(stats["pairwise_n"]) == 4 and all(n == 30 for row in stats["pairwise_n"] for n in row),
              "pairwise n for all 16 cells")
        fmap = json.loads((out / "figure_map_1.json").read_text(encoding="utf-8"))
        check(len(fmap["cells"]) == 16, "16 mapped SVG cells")
        for ext in ("svg", "pdf", "png"):
            check((out / f"figure_1.{ext}").is_file(), "heatmap " + ext)

    summary = {"ok": all(not r["failures"] for r in records),
               "cases": len(records),
               "assertions": sum(r["assertions"] for r in records),
               "failed_assertions": sum(len(r["failures"]) for r in records),
               "scope": "synthetic local CLI tests; not official platform evaluation"}
    serializable = []
    for r in records:
        item = dict(r)
        item.pop("result", None)
        serializable.append(item)
    RESULT.write_text(json.dumps({"summary": summary, "cases": serializable},
                                 ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    for r in serializable:
        print("%s %-42s assertions=%d failures=%s" %
              ("PASS" if not r["failures"] else "FAIL", r["name"], r["assertions"], r["failures"]))
    print("RESULT", summary, "->", RESULT)
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
