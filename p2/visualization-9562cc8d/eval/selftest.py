#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Standard-library-only end-to-end evaluation for scripts/visualize.py.

All inputs, databases, outputs, copied modules and intentionally damaged SVGs are
created below a temporary directory. The only persistent file is
``eval/selftest_result.json``. A nonzero exit means that the real CLI violated an
expectation; such failures are evidence of core-code bugs, not something to hide
by weakening the assertions or editing core from this evaluation asset.
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "scripts" / "visualize.py"
RESULT_PATH = Path(__file__).resolve().with_name("selftest_result.json")
SVG_NS = "{http://www.w3.org/2000/svg}"
CONTRACT = {
    "figure": "Vector SVG figure and chart identity",
    "caption": "Standalone caption with effective sample size and statistics",
    "chart_choice": "Chart selection, encodings, axes and rejected alternatives",
    "plotting_code": "Runnable reproduce.py with all local modules",
    "statistics": "Descriptive and inferential statistics actually computed",
    "quality_check": "Disk SVG audit, readability and caption completeness",
    "cleaned_data": "Cleaned rows, missingness, duplicates and unit conversions",
    "uncertainty": "Effective n, assumptions and limitations",
}


def load_audit_module():
    spec = importlib.util.spec_from_file_location("visualize_audit_under_test", ROOT / "scripts" / "audit.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


AUDIT = load_audit_module()


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def case_json(case_id: str, task: str, *, target=None, group=None, key=None, contract=None):
    case = {"case_id": case_id, "task": task, "output_contract": dict(contract or CONTRACT)}
    if target:
        case["target"] = target
    if group:
        case["group_col"] = group
    if key:
        case["key"] = key
    return case


def make_case(input_dir: Path, case_id: str, task: str, rows, fields, **kwargs):
    input_dir.mkdir(parents=True, exist_ok=True)
    write_json(input_dir / "case.json", case_json(case_id, task, **kwargs))
    with (input_dir / "sample.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def svg_root(path: Path):
    return ET.parse(str(path)).getroot()


def svg_metadata(path: Path):
    node = svg_root(path).find(SVG_NS + "metadata")
    return json.loads(node.text) if node is not None and node.text else {}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def pearson(xs, ys):
    mx = sum(xs) / len(xs)
    my = sum(ys) / len(ys)
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    den = math.sqrt(sum((x - mx) ** 2 for x in xs) * sum((y - my) ** 2 for y in ys))
    return num / den


def ranks(values):
    order = sorted(range(len(values)), key=lambda i: values[i])
    answer = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i + 1
        while j < len(order) and values[order[j]] == values[order[i]]:
            j += 1
        rank = (i + 1 + j) / 2.0
        for k in range(i, j):
            answer[order[k]] = rank
        i = j
    return answer


def spearman(xs, ys):
    return pearson(ranks(xs), ranks(ys))


class CaseContext:
    def __init__(self, record):
        self.record = record
        self.failures = []
        self.total = 0
        self.passed = 0

    def check(self, condition, label, detail=None):
        self.total += 1
        if condition:
            self.passed += 1
        else:
            message = label if detail is None else "%s | %s" % (label, detail)
            self.failures.append(message)
        return bool(condition)

    def detail(self, key, value):
        self.record.setdefault("details", {})[key] = value


class Harness:
    def __init__(self, temp_root: Path):
        self.temp_root = temp_root
        self.records = []

    def command(self, script: Path, input_dir: Path, work: Path, output: Path):
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env.setdefault("LC_ALL", "C.UTF-8")
        return subprocess.run(
            [sys.executable, str(script), "--input", str(input_dir),
             "--work", str(work), "--output", str(output)],
            cwd=str(ROOT), env=env, text=True, encoding="utf-8", errors="replace",
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90, check=False,
        )

    def run_case(self, name, input_dir: Path, *, case_id, chart, n, status="success",
                 exit_code=0, svg=True, validator=None):
        base = input_dir.parent
        work = base / "work"
        output = base / "output"
        record = {
            "name": name,
            "input": "temporary directory; synthetic text" if name != "iris_existing" else
                     "temporary copy of ../simtest/viz/c1",
            "expected": {"exit_code": exit_code, "status": status, "chart": chart,
                         "effective_n": n, "svg": svg},
            "actual": {},
        }
        self.records.append(record)
        ctx = CaseContext(record)
        try:
            proc = self.command(CLI, input_dir, work, output)
            returncode = proc.returncode
            stdout = proc.stdout
            stderr = proc.stderr
        except Exception as exc:
            returncode = None
            stdout = ""
            stderr = "%s: %s" % (type(exc).__name__, exc)
            ctx.check(False, "CLI invocation completed", stderr)
        result = None
        result_path = output / "result.json"
        if result_path.is_file():
            try:
                result = json.loads(result_path.read_text(encoding="utf-8"))
            except Exception as exc:
                ctx.check(False, "result.json is valid UTF-8 JSON", str(exc))
        else:
            ctx.check(False, "result.json exists")

        actual_chart = None
        audit_ok = None
        caption_missing = None
        actual_n = None
        if isinstance(result, dict):
            choice = result.get("chart_choice") or {}
            actual_chart = choice.get("chosen") or (result.get("figure") or {}).get("chart")
            actual_n = (result.get("summary") or {}).get("n")
            quality = result.get("quality_checks") or {}
            caption_missing = quality.get("caption_missing")
            audit_ok = (quality.get("figure_audit") or {}).get("ok")

        record["actual"] = {
            "exit_code": returncode,
            "status": result.get("status") if isinstance(result, dict) else None,
            "case_id": result.get("case_id") if isinstance(result, dict) else None,
            "chart": actual_chart,
            "effective_n": actual_n,
            "svg_exists": (output / "figure_1.svg").is_file(),
            "preview_ok": ((result.get("figure") or {}).get("preview") or {}).get("ok") if isinstance(result, dict) else None,
            "audit_ok": audit_ok,
            "caption_missing": caption_missing,
        }
        if returncode != exit_code or record["actual"]["status"] != status:
            record["actual"]["stdout_tail"] = stdout[-1200:]
            record["actual"]["stderr_tail"] = stderr[-1200:]

        ctx.check(returncode == exit_code, "exit code", "expected %s, got %s" % (exit_code, returncode))
        ctx.check(isinstance(result, dict), "result object available")
        if isinstance(result, dict):
            ctx.check(result.get("status") == status, "status",
                      "expected %s, got %s" % (status, result.get("status")))
            ctx.check(result.get("case_id") == case_id, "original case_id preserved",
                      "expected %s, got %s" % (case_id, result.get("case_id")))
            if chart is not None:
                allowed = (chart,) if isinstance(chart, str) else tuple(chart)
                ctx.check(actual_chart in allowed, "expected chart",
                          "expected %s, got %s" % (allowed, actual_chart))
            try:
                original_case = json.loads((input_dir / "case.json").read_text(encoding="utf-8"))
                contract = original_case.get("output_contract") or {}
            except Exception:
                contract = {}
            for key in contract:
                ctx.check(key in result, "output_contract top-level key: " + key)
            if n is not None:
                summary_n = (result.get("summary") or {}).get("n")
                uncertainty_n = (result.get("uncertainty") or {}).get("n")
                variables_n = ((result.get("chart_choice") or {}).get("variables") or {}).get("n")
                ctx.check(summary_n == n, "actual effective n in summary",
                          "expected %s, got %s" % (n, summary_n))
                ctx.check(uncertainty_n == n, "actual effective n in uncertainty",
                          "expected %s, got %s" % (n, uncertainty_n))
                ctx.check(variables_n == n, "actual effective n in chart variables",
                          "expected %s, got %s" % (n, variables_n))
                ctx.check(("n=%d" % n) in str(result.get("caption") or ""),
                          "actual effective n appears in caption")
            if svg:
                figure_path = output / "figure_1.svg"
                ctx.check(figure_path.is_file(), "figure_1.svg exists")
                if figure_path.is_file():
                    try:
                        svg_root(figure_path)
                        ctx.check(True, "SVG is well-formed XML")
                    except Exception as exc:
                        ctx.check(False, "SVG is well-formed XML", str(exc))
                audit_path = output / "audit.json"
                ctx.check(audit_path.is_file(), "audit.json exists")
                disk_audit = None
                if audit_path.is_file():
                    try:
                        disk_audit = json.loads(audit_path.read_text(encoding="utf-8"))
                    except Exception as exc:
                        ctx.check(False, "audit.json parses", str(exc))
                ctx.check(isinstance(disk_audit, dict) and disk_audit.get("ok") is True,
                          "audit.ok is true")
                ctx.check(caption_missing == [], "no caption items missing",
                          repr(caption_missing))
                ctx.check((output / "figure_caption.md").is_file(), "figure_caption.md exists")
                figure_block = result.get("figure") or {}
                preview_info = figure_block.get("preview") or {}
                ctx.check(isinstance(preview_info, dict) and "ok" in preview_info,
                          "preview report exists in figure block")
                if preview_info.get("ok"):
                    if preview_info.get("png"):
                        ctx.check((output / "figure_1.png").is_file() and
                                  (output / "figure_1.png").stat().st_size > 0,
                                  "preview PNG exists when reported")
                    if preview_info.get("pdf"):
                        ctx.check((output / "figure_1.pdf").is_file() and
                                  (output / "figure_1.pdf").stat().st_size > 0,
                                  "preview PDF exists when reported")
                else:
                    ctx.check(bool(preview_info.get("warnings")),
                              "preview failure is explained without fabricating a file")
            else:
                ctx.check(bool(result.get("reason")), "failed/partial result gives an honest reason")
        ctx.check("Traceback (most recent call last)" not in stdout + stderr,
                  "no traceback exposed by CLI")

        if validator is not None:
            try:
                validator(ctx, result, output, input_dir)
            except Exception as exc:
                ctx.check(False, "case-specific assertions completed",
                          "%s: %s" % (type(exc).__name__, exc))

        record["assertions"] = {"total": ctx.total, "passed": ctx.passed,
                                "failed": ctx.total - ctx.passed}
        record["failures"] = ctx.failures
        record["ok"] = not ctx.failures
        return record, ctx, result, output


def validate_hist_median(ctx, result, output, _input_dir):
    root = svg_root(output / "figure_1.svg")
    vertical = [e for e in root.iter() if local_name(e.tag) == "line" and
                e.get("class") == "ref" and e.get("x1") == e.get("x2")]
    labels = [(e.text or "") for e in root.iter() if local_name(e.tag) == "text" and
              e.get("class") == "ref" and (e.text or "").startswith("中位数")]
    ctx.check(bool(vertical), "hist has a vertical median reference line with class=ref")
    ctx.check(bool(labels), "hist median reference is labelled in SVG")


def correlation_validator(xs, ys):
    def validate(ctx, result, output, _input_dir):
        correlation = (result.get("statistics") or {}).get("correlation") if isinstance(result, dict) else None
        if not isinstance(correlation, dict):
            ctx.check(False, "continuous relation produces correlation statistics")
            return
        used = correlation["used"]
        ctx.check(used in ("pearson", "spearman"), "correlation method declared")
        independent = pearson(xs, ys) if used == "pearson" else spearman(xs, ys)
        reported = correlation[used].get("r" if used == "pearson" else "rho")
        ctx.check(reported is not None and abs(reported - independent) < 1e-10,
                  "caption coefficient source equals independently recomputed coefficient",
                  "reported=%r independent=%r method=%s" % (reported, independent, used))
        symbol = "r" if used == "pearson" else "ρ"
        token = "%s=%.3f" % (symbol, independent)
        caption = (output / "figure_caption.md").read_text(encoding="utf-8")
        ctx.check(token in caption, "correct correlation coefficient in caption", token)
        ctx.check(correlation.get("n") == len(xs), "correlation uses complete-pair effective n")
    return validate


def validate_iso_line(ctx, result, output, _input_dir):
    root = svg_root(output / "figure_1.svg")
    # ElementTree has no parent pointers; select text children of xtick groups.
    ticks = []
    for group in root.iter():
        if local_name(group.tag) == "g" and group.get("class") == "xtick":
            ticks.extend((e.text or "") for e in group if local_name(e.tag) == "text")
    ctx.check(bool(ticks) and all(re.fullmatch(r"\d{4}-\d{2}-\d{2}", t) for t in ticks),
              "line x ticks are ISO dates", repr(ticks))
    audit = json.loads((output / "audit.json").read_text(encoding="utf-8"))
    ctx.check(audit["residual"].get("match_rate") == 1.0,
              "date ticks support numeric x inverse audit")


def validate_facets(ctx, result, output, _input_dir):
    metadata = svg_metadata(output / "figure_1.svg")
    panels = metadata.get("panels") or []
    ctx.check(len(panels) == 8, "line_facet has one panel for each of eight series",
              "panels=%d" % len(panels))
    ctx.check((result.get("figure") or {}).get("panels") == 8,
              "result reports actual panel count")
    xscales = [json.dumps(p.get("xscale"), sort_keys=True) for p in panels]
    # 共享数据标度比较定义域与变换；不同面板的 pmin/pmax 本应不同。
    yscales = [json.dumps({k: (p.get("yscale") or {}).get(k) for k in ("dmin", "dmax", "log")},
                           sort_keys=True) for p in panels]
    ctx.check(len(set(xscales)) == 1, "all facets share x scale")
    ctx.check(len(set(yscales)) == 1, "all facets share y scale")
    titles = [(e.text or "") for e in svg_root(output / "figure_1.svg").iter()
              if local_name(e.tag) == "text" and e.get("class") == "ptitle"]
    ctx.check(len(titles) == 8 and len(set(titles)) == 8, "facet titles identify every series")


def validate_ranked(ctx, result, output, _input_dir):
    root = svg_root(output / "figure_1.svg")
    labels = []
    for group in root.iter():
        if local_name(group.tag) == "g" and group.get("class") == "xtick":
            labels.extend((e.text or "") for e in group if local_name(e.tag) == "text")
    expected = ["cat%02d" % i for i in range(9, -1, -1)]
    ctx.check(labels == expected, "dot_ranked categories sorted by descending independently known mean",
              repr(labels))
    audit = json.loads((output / "audit.json").read_text(encoding="utf-8"))
    ctx.check(audit["svg"]["n_markers"] == 10, "dot plot has ten means while effective n remains 80")


def validate_two_dimensional_composition(ctx, result, output, _input_dir):
    composition = result["statistics"]["composition"]
    ctx.check(composition.get("percent_denominator") == "同一 x 类别内合计",
              "two-dimension composition declares within-x percent denominator")
    segments = composition["segments"]
    for category in ("north", "south"):
        rows = [s for s in segments if s["category"] == category]
        ctx.check(abs(sum(s["percent_within_category"] for s in rows) - 100.0) < 1e-9,
                  "percentages sum to 100 within " + category)
        ctx.check(abs(max(s["display_height"] for s in rows) - 100.0) < 1e-9,
                  "display stack reaches 100 within " + category)
    # Intentional wrong-SVG test: alter one on-disk bar top, never the core or original figure.
    source_bars = [{"height": s["display_height"], "base": s["display_base"]} for s in segments]
    original_audit = AUDIT.check(str(output / "figure_1.svg"), source_bars=source_bars,
                                 expect_bars=len(source_bars), expect_xcats=2,
                                 target_width_mm=88.0)
    ctx.check(original_audit["ok"], "untampered stacked bars pass independent direct audit")
    root = svg_root(output / "figure_1.svg")
    changed = False
    for element in root.iter():
        if local_name(element.tag) == "rect" and element.get("class") == "bar":
            element.set("y", "%.3f" % (float(element.get("y")) + 23.0))
            changed = True
            break
    ctx.check(changed, "found a real SVG bar to tamper")
    wrong_path = output / "intentionally_wrong_bar.svg"
    ET.ElementTree(root).write(str(wrong_path), encoding="utf-8", xml_declaration=True)
    wrong = AUDIT.check(str(wrong_path), source_bars=source_bars,
                        expect_bars=len(source_bars), expect_xcats=2,
                        target_width_mm=88.0)
    ctx.check(not wrong["ok"], "intentional wrong SVG bar is rejected")
    ctx.check(any(c["check"] == "反解柱与源数据匹配" and not c["ok"] for c in wrong["checks"]),
              "wrong bar fails numeric inverse-match check specifically")
    ctx.detail("intentional_wrong_bar_audit_ok", wrong["ok"])


def validate_one_dimensional_composition(ctx, result, output, _input_dir):
    segments = result["statistics"]["composition"]["segments"]
    ctx.check({s["category"] for s in segments} == {"合计"},
              "one-dimension composition honestly uses one total stack")
    ctx.check({s["segment"] for s in segments} == {"A", "B", "C"},
              "one-dimension categories become stack segments")
    ctx.check(abs(sum(s["percent_within_category"] for s in segments) - 100.0) < 1e-9,
              "one-dimension percentages use total as denominator")


def validate_log_positive(ctx, result, _output, _input_dir):
    axis = result["chart_choice"]["axis"]
    ctx.check(axis.get("x_log") is True, "positive >1000-fold hist uses log x axis")
    ctx.check(axis.get("y_log") is False, "hist frequency axis remains linear")


def validate_no_log_nonpositive(ctx, result, _output, _input_dir):
    axis = result["chart_choice"]["axis"]
    ctx.check(not axis.get("x_log") and not axis.get("y_log"),
              "zero/negative input is never placed on a log axis")


def validate_dirty(ctx, result, output, _input_dir):
    anomalies = result["anomalies"]
    ctx.check(anomalies.get("duplicates_detected", 0) >= 1, "duplicate row is detected")
    ctx.check(anomalies.get("duplicates_dropped") == 0, "duplicates are kept, not silently deduplicated")
    ctx.check(anomalies.get("unit_conversions", 0) >= 1, "mixed compatible units are converted with provenance")
    ctx.check(anomalies.get("missing_cells", 0) >= 3, "NA/-999/<LOD remain registered as missing")
    with (output / "cleaned_table.csv").open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    ctx.check(len(rows) == 25, "all raw rows retained in cleaned table; no imputation-by-deletion")
    values = [float(r["value"]) for r in rows if r["value"] != ""]
    ctx.check(len(values) == 22, "valid point count independently recomputed from cleaned table",
              "n=%d" % len(values))
    ctx.check(sum(r["value"] == "" for r in rows) == 3,
              "exactly three invalid/missing measurements remain empty")
    ctx.check(-999.0 not in values, "sentinel -999 is not plotted")
    ctx.check(any(abs(v - 4.0) < 1e-12 for v in values), "0.004 g/L converted to 4 mg/L")
    ctx.check(result["cleaned_data"]["duplicates"].get("policy") == "kept",
              "duplicate policy explicitly kept")



def validate_markdown_dictionary(ctx, result, output, _input_dir):
    columns = (result.get("cleaned_data") or {}).get("columns") or []
    ctx.check(any(c.get("unit") == "mg/L" for c in columns),
              "Markdown dictionary unit loaded into the cleaned column")
    ctx.check((result.get("anomalies") or {}).get("missing_cells") == 2,
              "Markdown dictionary missing token and out-of-range value excluded")
    with (output / "cleaned_table.csv").open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    vals = [float(r["value"]) for r in rows if r["value"] != ""]
    ctx.check(len(vals) == 10, "valid n independently recomputed from cleaned table",
              "n=%d" % len(vals))
    ctx.check(150.0 not in vals, "out-of-range value is not plotted")
    ctx.check(result["chart_choice"]["chosen"] == "strip_jitter",
              "single-group distribution uses a labelled one-category axis")

def validate_chinese(ctx, result, output, _input_dir):
    svg = (output / "figure_1.svg").read_text(encoding="utf-8")
    caption = (output / "figure_caption.md").read_text(encoding="utf-8")
    for text in ("对照", "处理甲", "浓度"):
        ctx.check(text in svg, "Chinese text preserved in SVG: " + text)
    ctx.check("浓度" in caption and "�" not in caption,
              "Chinese caption is UTF-8 without replacement characters")


def validate_sqlite(ctx, result, _output, _input_dir):
    ctx.check((result.get("provenance") or {}).get("kind") == "sqlite",
              "runtime SQLite table discovered and used")


def validate_paired(ctx, result, _output, _input_dir):
    stats = result["statistics"]
    ctx.check((stats.get("paired_observations") or {}).get("n_pairs") == 6,
              "paired_slope uses six explicit subject pairs")
    ctx.check((stats.get("paired_observations") or {}).get("id_column") == "subject_id",
              "pairing keyed by subject_id")
    ctx.check((result.get("chart_choice") or {}).get("variables", {}).get("paired_id") == "subject_id",
              "pair ID reported in chart variables")
    audit = json.loads((_output / "audit.json").read_text(encoding="utf-8"))
    ctx.check(audit["svg"]["n_markers"] == 12, "six pairs produce twelve observation markers")


def validate_not_paired(ctx, result, _output, _input_dir):
    ctx.check(result["chart_choice"]["chosen"] != "paired_slope",
              "paired wording without ID must not become paired_slope")
    ctx.check(result["chart_choice"]["variables"].get("paired_id") is None,
              "no fabricated pair ID")
    tests = result["statistics"].get("tests") or []
    ctx.check(not tests or tests[0].get("method") != "配对 t 检验",
              "no paired test without verifiable pairs")


def validate_audit_tick_discrimination(ctx, _result, output, _input_dir):
    ctx.check(AUDIT._num(" -12.5 ") == -12.5, "audit numeric tick parsed as numeric")
    expected = dt.date(2024, 2, 29).toordinal() + (12 * 3600 + 30 * 60) / 86400.0
    ctx.check(abs(AUDIT._num("2024-02-29 12:30:00") - expected) < 1e-12,
              "audit ISO datetime tick parsed as ordinal day")
    ctx.check(AUDIT._num("control") is None, "audit category tick is not coerced to number")
    ctx.check(AUDIT._num("2023-02-29") is None, "invalid ISO date is rejected")
    numeric = ET.fromstring('<root xmlns="http://www.w3.org/2000/svg"><g class="xtick"><text x="1" y="2">2.5</text></g></root>')
    dates = ET.fromstring('<root xmlns="http://www.w3.org/2000/svg"><g class="xtick"><text x="3" y="4">2024-01-02</text></g></root>')
    categories = ET.fromstring('<root xmlns="http://www.w3.org/2000/svg"><g class="xtick" data-kind="category"><text x="5" y="6">处理甲</text></g></root>')
    ctx.check(AUDIT._ticks(numeric, "x") == [(1.0, 2.5)], "numeric tick collection discriminates numeric text")
    ctx.check(AUDIT._ticks(dates, "x") == [(3.0, float(dt.date(2024, 1, 2).toordinal()))],
              "date tick collection discriminates ISO text")
    ctx.check(AUDIT._ticks(categories, "x") == [], "category tick collection excludes category text")
    audit = json.loads((output / "audit.json").read_text(encoding="utf-8"))
    ctx.check(audit["residual"].get("match_rate") == 1.0,
              "categorical SVG markers pass y inverse without false numeric x parsing")


def mini_validator(ctx, result, output, input_dir):
    base = output.parent
    repeat_out = base / "repeat_output"
    repeat = HARNESS.command(CLI, input_dir, base / "repeat_work", repeat_out)
    ctx.check(repeat.returncode == 0, "repeated mini CLI exits successfully", repeat.stderr[-500:])
    original_bytes = (output / "figure_1.svg").read_bytes()
    repeat_path = repeat_out / "figure_1.svg"
    deterministic = repeat_path.is_file() and repeat_path.read_bytes() == original_bytes
    ctx.check(deterministic, "deterministic SVG bytes on repeated mini input")
    if deterministic:
        ctx.detail("deterministic_svg_sha256", hashlib.sha256(original_bytes).hexdigest())
    for module in ["reproduce.py", "charts.py", "chooser.py", "annotate.py", "audit.py",
                   "cleaning.py", "loader.py", "stats_core.py", "palette.py"]:
        ctx.check((output / module).is_file(), "reproduction module copied: " + module)
    repro_out = base / "reproduce_output"
    repro = HARNESS.command(output / "reproduce.py", input_dir, base / "reproduce_work", repro_out)
    ctx.check(repro.returncode == 0, "emitted reproduce.py runs using copied modules", repro.stderr[-800:])
    repro_result_path = repro_out / "result.json"
    repro_result = None
    if repro_result_path.is_file():
        repro_result = json.loads(repro_result_path.read_text(encoding="utf-8"))
    ctx.check(isinstance(repro_result, dict) and repro_result.get("status") == "success",
              "reproduce.py returns success")
    if isinstance(repro_result, dict):
        ctx.check(repro_result.get("case_id") == "illustrative-mini-strip-001",
                  "reproduce.py preserves mini case_id")
        ctx.check((repro_result.get("chart_choice") or {}).get("chosen") == "strip_jitter",
                  "reproduce.py preserves chart choice")
        ctx.check((repro_result.get("summary") or {}).get("n") == 6,
                  "reproduce.py preserves effective n")
        ctx.detail("reproduce_actual", {
            "exit_code": repro.returncode,
            "status": repro_result.get("status"),
            "chart": (repro_result.get("chart_choice") or {}).get("chosen"),
            "n": (repro_result.get("summary") or {}).get("n"),
        })
    repro_svg = repro_out / "figure_1.svg"
    ctx.check(repro_svg.is_file() and repro_svg.read_bytes() == original_bytes,
              "reproduce.py regenerates byte-identical SVG")


def build_and_run(harness: Harness):
    temp = harness.temp_root

    # Packaged mini case: also deterministic/reproduction/audit tick-discrimination case.
    mini_input = temp / "mini" / "input"
    mini_input.mkdir(parents=True)
    for name in ("case.json", "dictionary.json", "sample.csv"):
        shutil.copyfile(ROOT / "examples" / "mini_case" / name, mini_input / name)
    def mini_all(ctx, result, output, input_dir):
        mini_validator(ctx, result, output, input_dir)
        validate_audit_tick_discrimination(ctx, result, output, input_dir)
    harness.run_case("mini_strip_deterministic_reproduce", mini_input,
                     case_id="illustrative-mini-strip-001", chart="strip_jitter", n=6,
                     validator=mini_all)

    # Existing Iris case, copied to a temp directory so the real source is untouched.
    iris_source = ROOT.parent / "simtest" / "viz" / "c1"
    if iris_source.is_dir():
        iris_input = temp / "iris" / "input"
        iris_input.mkdir(parents=True)
        for path in iris_source.iterdir():
            if path.is_file():
                shutil.copyfile(path, iris_input / path.name)
        iris_case = json.loads((iris_input / "case.json").read_text(encoding="utf-8"))
        harness.run_case("iris_existing", iris_input, case_id=iris_case["case_id"],
                         chart="box_jitter", n=150)

    # Small independent groups (3, 5 and 7 observations).
    rows = []
    for group, count, base in (("A", 3, 1.0), ("B", 5, 3.0), ("C", 7, 5.0)):
        for i in range(count):
            rows.append({"group": group, "response": round(base + i * 0.3, 3)})
    small_input = temp / "small" / "input"
    make_case(small_input, "small-groups-3-5-7", "Compare response among group A B C", rows,
              ["group", "response"], target="response", group="group")
    harness.run_case("small_groups_strip", small_input, case_id="small-groups-3-5-7",
                     chart="strip_jitter", n=15)

    # Skewed single distribution, n=32.
    skew = [0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0, 1.1, 1.2, 1.3,
            1.4, 1.5, 1.6, 1.7, 1.8, 1.9, 2.0, 2.1, 2.2, 2.4,
            2.6, 2.8, 3.0, 3.2, 3.5, 3.8, 4.2, 5.0, 7.0, 9.0, 14.0, 25.0]
    skew_input = temp / "skew" / "input"
    make_case(skew_input, "skewed-distribution-32", "Show the distribution of value",
              [{"value": v} for v in skew], ["value"], target="value")
    harness.run_case("skewed_hist_median", skew_input, case_id="skewed-distribution-32",
                     chart="hist", n=32, validator=validate_hist_median)

    # Linear and nonlinear continuous relations; coefficients recomputed independently.
    linear_x = [float(i) for i in range(1, 41)]
    linear_y = [2.0 * x + 1.0 + 0.35 * math.sin(x * 1.7) for x in linear_x]
    linear_input = temp / "linear" / "input"
    make_case(linear_input, "linear-relation-40", "Assess correlation and regression relationship of x and y",
              [{"x": x, "y": y} for x, y in zip(linear_x, linear_y)], ["x", "y"], target="y")
    harness.run_case("linear_scatter_correlation", linear_input, case_id="linear-relation-40",
                     chart=("scatter_fit", "scatter"), n=40,
                     validator=correlation_validator(linear_x, linear_y))
    nonlinear_x = [float(i) for i in range(1, 41)]
    nonlinear_y = [0.02 * x * x + 0.1 * math.cos(x) for x in nonlinear_x]
    nonlinear_input = temp / "nonlinear" / "input"
    make_case(nonlinear_input, "nonlinear-relation-40", "Assess correlation and association of x and y",
              [{"x": x, "y": y} for x, y in zip(nonlinear_x, nonlinear_y)], ["x", "y"], target="y")
    harness.run_case("nonlinear_scatter_correlation", nonlinear_input, case_id="nonlinear-relation-40",
                     chart=("scatter_fit", "scatter"), n=40,
                     validator=correlation_validator(nonlinear_x, nonlinear_y))

    # Irregular ISO dates and three series.
    dates = ["2024-01-01", "2024-01-03", "2024-01-20", "2024-03-01"]
    rows = []
    for si, series in enumerate(("control", "low", "high")):
        for di, date in enumerate(dates):
            rows.append({"date": date, "series": series, "value": 1.0 + si + di * (0.4 + si * 0.1)})
    line_input = temp / "line" / "input"
    make_case(line_input, "irregular-iso-three-series", "Analyze value trend over time by series",
              rows, ["date", "series", "value"], target="value", group="series")
    harness.run_case("irregular_iso_line", line_input, case_id="irregular-iso-three-series",
                     chart="line", n=12, validator=validate_iso_line)

    # Eight series require eight shared-scale facets.
    rows = []
    for si in range(8):
        for di, date in enumerate(dates):
            rows.append({"date": date, "series": "series_%02d" % si,
                         "value": 1.0 + si * 0.3 + di * (0.2 + si * 0.05)})
    facet_input = temp / "facet" / "input"
    make_case(facet_input, "eight-series-facets", "Analyze value trend over time for every series",
              rows, ["date", "series", "value"], target="value", group="series")
    harness.run_case("eight_series_line_facet", facet_input, case_id="eight-series-facets",
                     chart="line_facet", n=32, validator=validate_facets)

    # Ten categories, eight observations each.
    rows = []
    for gi in range(10):
        for ri in range(8):
            rows.append({"category": "cat%02d" % gi, "value": gi * 2.0 + ri * 0.1})
    ranked_input = temp / "ranked" / "input"
    make_case(ranked_input, "ten-categories-eight-each", "Compare value across category groups",
              rows, ["category", "value"], target="value", group="category")
    harness.run_case("ten_categories_dot_ranked", ranked_input, case_id="ten-categories-eight-each",
                     chart="dot_ranked", n=80, validator=validate_ranked)

    # Two-dimension composition with replicate rows and within-region percentages.
    rows = []
    for ri, region in enumerate(("north", "south")):
        for si, segment in enumerate(("alpha", "beta", "gamma")):
            for rep in range(2):
                rows.append({"region": region, "segment": segment,
                             "value": (ri + 1) * (si + 2) + rep})
    composition_input = temp / "composition2d" / "input"
    make_case(composition_input, "two-dimension-composition", "Analyze value composition percent by region and segment",
              rows, ["region", "segment", "value"], target="value", group="region")
    harness.run_case("two_dimension_stacked_percent_and_bar_tamper", composition_input,
                     case_id="two-dimension-composition", chart="stacked_bar", n=12,
                     validator=validate_two_dimensional_composition)

    # One-dimension composition: categories become segments of one total.
    one_dim_rows = [{"category": cat, "value": value} for cat, value in
                    (("A", 2), ("A", 3), ("B", 5), ("B", 5), ("C", 7), ("C", 3))]
    composition1_input = temp / "composition1d" / "input"
    make_case(composition1_input, "one-dimension-composition", "Show category value composition proportion",
              one_dim_rows, ["category", "value"], target="value", group="category")
    harness.run_case("one_dimension_stacked", composition1_input, case_id="one-dimension-composition",
                     chart="stacked_bar", n=6, validator=validate_one_dimensional_composition)

    # Positive >1000-fold range and a matched nonpositive case.
    positive = [0.5, 0.7, 0.9, 1.0, 1.2, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 7.0,
                10.0, 15.0, 20.0, 30.0, 50.0, 80.0, 120.0, 250.0, 500.0, 1000.0, 2500.0, 5000.0]
    log_input = temp / "log" / "input"
    make_case(log_input, "positive-wide-magnitude", "Show distribution of value",
              [{"value": v} for v in positive], ["value"], target="value")
    harness.run_case("positive_magnitude_log", log_input, case_id="positive-wide-magnitude",
                     chart="hist", n=24, validator=validate_log_positive)
    nonpositive = [-5.0, -1.0, 0.0] + positive[1:]
    nonpositive_input = temp / "nonpositive" / "input"
    make_case(nonpositive_input, "zero-negative-wide-magnitude", "Show distribution of value",
              [{"value": v} for v in nonpositive], ["value"], target="value")
    harness.run_case("zero_negative_no_log", nonpositive_input, case_id="zero-negative-wide-magnitude",
                     chart="hist", n=26, validator=validate_no_log_nonpositive)

    # Dirty text: 22 valid including one exact duplicate and two unit-bearing cells; three missing.
    dirty_values = [1.1, 1.4, 1.8, 2.2, 2.6, 3.0, 3.4, 3.8, 4.2, 4.6,
                    5.0, 5.4, 5.8, 6.2, 6.6, 7.0, 7.0, 7.4, 7.8, 8.2,
                    "0.004 g/L", "5 mg/L", "NA", -999, "<LOD"]
    dirty_input = temp / "dirty" / "input"
    make_case(dirty_input, "dirty-missing-units-duplicates", "Show distribution of value without imputation",
              [{"value(mg/L)": v} for v in dirty_values], ["value(mg/L)"])
    # Declare sentinel and missing tokens through a runtime data dictionary.
    write_json(dirty_input / "dictionary.json", {"missing_values": ["NA", "<LOD"], "sentinels": [-999]})
    harness.run_case("dirty_no_imputation_duplicates_kept", dirty_input,
                     case_id="dirty-missing-units-duplicates", chart="hist", n=22,
                     validator=validate_dirty)

    # Markdown dictionary: units, missing token and valid range must be parsed.
    md_input = temp / "markdown_dictionary" / "input"
    make_case(md_input, "markdown-dictionary-rules", "Show distribution of value",
              [{"value": v} for v in list(range(1, 11)) + ["NA", 150]],
              ["value"], target="value")
    (md_input / "dictionary.md").write_text(
        "| 字段 | 单位 | 缺失码 | 有效范围 | 说明 |\n"
        "|---|---|---|---|---|\n"
        "| value | mg/L | NA | 0-100 | measured concentration |\n",
        encoding="utf-8")
    harness.run_case("markdown_dictionary_unit_missing_range", md_input,
                     case_id="markdown-dictionary-rules", chart="strip_jitter", n=10,
                     validator=validate_markdown_dictionary)

    # Chinese columns, categories and units.
    chinese_rows = []
    for group, base in (("对照", 2.0), ("处理甲", 4.0)):
        for i in range(8):
            chinese_rows.append({"处理": group, "浓度（mg/L）": base + i * 0.2})
    chinese_input = temp / "chinese" / "input"
    make_case(chinese_input, "chinese-columns-categories", "按处理比较浓度（mg/L）的组间差异",
              chinese_rows, ["处理", "浓度（mg/L）"], target="浓度", group="处理")
    harness.run_case("chinese_utf8", chinese_input, case_id="chinese-columns-categories",
                     chart="box_jitter", n=16, validator=validate_chinese)

    # SQLite is created at runtime only; no database is packaged.
    sqlite_input = temp / "sqlite" / "input"
    sqlite_input.mkdir(parents=True)
    write_json(sqlite_input / "case.json", case_json("runtime-sqlite-distribution",
               "Show response distribution", target="response"))
    connection = sqlite3.connect(str(sqlite_input / "runtime.sqlite"))
    try:
        connection.execute("CREATE TABLE observations (response REAL)")
        connection.executemany("INSERT INTO observations(response) VALUES (?)",
                               [(float(i * i + 1),) for i in range(1, 25)])
        connection.commit()
    finally:
        connection.close()
    harness.run_case("runtime_sqlite", sqlite_input, case_id="runtime-sqlite-distribution",
                     chart="hist", n=24, validator=validate_sqlite)

    # Explicit paired long format: exactly two conditions and one row per subject/condition.
    paired_rows = []
    for i in range(6):
        paired_rows.append({"subject_id": "S%02d" % i, "condition": "before", "response": 2.0 + i * 0.3})
        paired_rows.append({"subject_id": "S%02d" % i, "condition": "after", "response": 2.8 + i * 0.3})
    paired_input = temp / "paired" / "input"
    make_case(paired_input, "explicit-six-pairs", "paired within-subject before after comparison of response",
              paired_rows, ["subject_id", "condition", "response"], target="response",
              group="condition", key="subject_id")
    harness.run_case("explicit_paired_slope", paired_input, case_id="explicit-six-pairs",
                     chart="paired_slope", n=6, validator=validate_paired)

    # Same paired wording but deliberately no subject identifier: must remain independent groups.
    unpaired_rows = []
    for i in range(6):
        unpaired_rows.append({"condition": "before", "response": 2.0 + i * 0.3})
        unpaired_rows.append({"condition": "after", "response": 2.8 + i * 0.3})
    unpaired_input = temp / "paired_no_id" / "input"
    make_case(unpaired_input, "paired-task-without-id", "paired before after comparison of response",
              unpaired_rows, ["condition", "response"], target="response", group="condition")
    harness.run_case("paired_task_without_id", unpaired_input, case_id="paired-task-without-id",
                     chart=("strip_jitter", "box_jitter"), n=12, validator=validate_not_paired)

    # Handled edge cases: empty, no numeric, one group and constant numeric column.
    empty_input = temp / "empty" / "input"
    make_case(empty_input, "empty-table", "Compare response by group", [], ["group", "response"],
              target="response", group="group")
    harness.run_case("empty_failed_cleanly", empty_input, case_id="empty-table", chart=None, n=None,
                     status="failed", exit_code=1, svg=False)
    no_numeric_input = temp / "no_numeric" / "input"
    make_case(no_numeric_input, "no-numeric-columns", "Compare label by group",
              [{"group": "A", "label": "alpha"}, {"group": "B", "label": "beta"}],
              ["group", "label"])
    harness.run_case("no_numeric_failed_cleanly", no_numeric_input, case_id="no-numeric-columns",
                     chart=None, n=None, status="failed", exit_code=1, svg=False)
    single_input = temp / "single_group" / "input"
    make_case(single_input, "single-group-honest-fallback", "Compare response by group",
              [{"group": "only", "response": 1.0 + i * 0.2} for i in range(12)],
              ["group", "response"], target="response", group="group")
    harness.run_case("single_group_fallback", single_input, case_id="single-group-honest-fallback",
                     chart="hist", n=12)
    constant_input = temp / "constant" / "input"
    make_case(constant_input, "constant-column", "Show distribution of response",
              [{"response": 5.0} for _ in range(20)], ["response"], target="response")
    harness.run_case("constant_column_success", constant_input, case_id="constant-column",
                     chart="hist", n=20, validator=validate_hist_median)


def main():
    if not CLI.is_file():
        raise SystemExit("Missing real CLI: %s" % CLI)
    global HARNESS
    with tempfile.TemporaryDirectory(prefix="visualize-selftest-") as temporary:
        HARNESS = Harness(Path(temporary))
        build_and_run(HARNESS)
        records = HARNESS.records
    total = sum(r["assertions"]["total"] for r in records)
    passed = sum(r["assertions"]["passed"] for r in records)
    failed = total - passed
    failed_cases = [r for r in records if not r["ok"]]
    report = {
        "schema": "visualize-selftest-result/v1",
        "generated_utc": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
        "scope": "Local real-CLI tests on synthetic temporary inputs; not a platform evaluation.",
        "platform_evaluation": "not_run",
        "standard_library_only": True,
        "python": platform.python_version(),
        "cli": "scripts/visualize.py",
        "core_modified_by_selftest": False,
        "summary": {
            "ok": not failed_cases,
            "cases": len(records),
            "passed_cases": len(records) - len(failed_cases),
            "failed_cases": len(failed_cases),
            "assertions": total,
            "passed_assertions": passed,
            "failed_assertions": failed,
        },
        "cases": records,
        "core_bug_reports": [
            {"case": r["name"], "actual": r["actual"], "assertion_failures": r["failures"]}
            for r in failed_cases
        ],
        "notes": [
            "Statuses, charts, effective n and audit flags above are observed from real CLI outputs.",
            "Expected paired_slope n is complete pairs; its SVG marker count is separately asserted as 2*n pairs.",
            "No platform score is claimed or inferred.",
        ],
    }
    write_json(RESULT_PATH, report)
    for record in records:
        print("%s %-45s chart=%-14s status=%-8s n=%-4s assertions=%d/%d" % (
            "PASS" if record["ok"] else "FAIL", record["name"],
            str(record["actual"].get("chart")), str(record["actual"].get("status")),
            str(record["actual"].get("effective_n")), record["assertions"]["passed"],
            record["assertions"]["total"]))
        for failure in record["failures"]:
            print("  - " + failure)
    print("RESULT %s cases=%d assertions=%d failed=%d -> %s" % (
        "PASS" if not failed_cases else "FAIL", len(records), total, failed, RESULT_PATH))
    return 0 if not failed_cases else 1


HARNESS = None
if __name__ == "__main__":
    sys.exit(main())
