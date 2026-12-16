#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Deterministic local comparison on the packaged mini_case.

The ``naive`` path below is ONLY a local illustrative baseline implemented in
this file. It is not the platform base Agent, a whiteboard, or a platform score.
It deliberately converts unparseable/missing cells to zero, retains numeric
sentinels, keeps duplicate rows, and draws generic arithmetic-mean bars without
error bars. The ``skill`` path is the real scripts/visualize.py CLI.

The packaged mini_case has no missing cells, sentinels, or duplicate rows. A
separately labelled, temporary probe therefore appends one exact duplicate,
one -999 sentinel, NA, and <LOD to a copy of the same mini_case. This probe is
not represented as part of the unmodified mini_case result.

Only eval/baseline_result.json is persistent. All figures, audits, copied code,
and derived inputs are made under a temporary directory and removed afterwards.
Python standard library only (plus loading the Skill's own standard-library
scripts/audit.py to audit bytes actually written to disk).
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import html
import importlib.util
import json
import math
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
MINI = ROOT / "examples" / "mini_case"
CLI = ROOT / "scripts" / "visualize.py"
RESULT_PATH = Path(__file__).resolve().with_name("baseline_result.json")
SVG_NS = "{http://www.w3.org/2000/svg}"
CONTRACT_FILES = {
    "figure": "figure_1.svg",
    "caption": "figure_caption.md",
}
REPRO_MODULES = ["reproduce.py", "charts.py", "chooser.py", "annotate.py",
                 "audit.py", "cleaning.py", "loader.py", "stats_core.py", "palette.py"]


def write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2,
                               allow_nan=False) + "\n", encoding="utf-8")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def load_audit_module():
    spec = importlib.util.spec_from_file_location(
        "baseline_compare_real_audit", ROOT / "scripts" / "audit.py")
    module = importlib.util.module_from_spec(spec)
    if spec.loader is None:
        raise RuntimeError("Cannot load scripts/audit.py")
    spec.loader.exec_module(module)
    return module


def run_cli(script: Path, input_dir: Path, work: Path, output: Path):
    argv = [sys.executable, str(script), "--input", str(input_dir),
            "--work", str(work), "--output", str(output)]
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.setdefault("LC_ALL", "C.UTF-8")
    proc = subprocess.run(argv, cwd=str(ROOT), env=env, text=True,
                          encoding="utf-8", errors="replace",
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=90, check=False)
    return {
        "argv": argv,
        "shell_command": shlex.join(argv),
        "cwd": str(ROOT),
        "exit_code": proc.returncode,
        "stdout": proc.stdout.strip(),
        "stderr": proc.stderr.strip(),
    }


def raw_rows(input_dir: Path):
    with (input_dir / "sample.csv").open("r", encoding="utf-8-sig",
                                        newline="") as handle:
        return list(csv.DictReader(handle))


def valid_value(raw, dictionary):
    """Independent mini-case validity rule; no Skill cleaning code is used."""
    text = str(raw).strip()
    missing = {str(v).strip().lower() for v in dictionary.get("missing_values", [])}
    if not text or text.lower() in missing:
        return None
    try:
        value = float(text)
    except ValueError:
        return None
    if not math.isfinite(value):
        return None
    sentinels = {float(v) for v in dictionary.get("sentinels", [])}
    return None if value in sentinels else value


def valid_points(input_dir: Path):
    dictionary = load_json(input_dir / "dictionary.json")
    target = dictionary["target"]
    group_col = dictionary["group_col"]
    order = []
    grouped = {}
    valid = []
    invalid = []
    for index, row in enumerate(raw_rows(input_dir), start=1):
        value = valid_value(row[target], dictionary)
        if value is None:
            invalid.append(index)
            continue
        group = row[group_col]
        if group not in grouped:
            grouped[group] = []
            order.append(group)
        grouped[group].append(value)
        valid.append({"source_row": index, "group": group, "value": value})
    points = [[order.index(row["group"]), row["value"]] for row in valid]
    return {
        "dictionary": dictionary,
        "group_order": order,
        "grouped": grouped,
        "valid": valid,
        "invalid_source_rows": invalid,
        "points": points,
        "values": [row["value"] for row in valid],
        "n": len(valid),
        "n_per_group": {group: len(grouped[group]) for group in order},
    }


def naive_values(input_dir: Path):
    """Deliberately naive: float failure -> 0; numeric sentinel is untouched."""
    dictionary = load_json(input_dir / "dictionary.json")
    target = dictionary["target"]
    group_col = dictionary["group_col"]
    values = []
    for index, row in enumerate(raw_rows(input_dir), start=1):
        text = str(row[target]).strip()
        coerced = False
        try:
            value = float(text)
        except ValueError:
            value = 0.0
            coerced = True
        values.append({"source_row": index, "group": row[group_col],
                       "raw": text, "value": value,
                       "missing_coerced_to_zero": coerced})
    return dictionary, values


def naive_mean_bars(input_dir: Path, output: Path):
    """Create a deterministic generic mean-bar SVG using no external package."""
    output.mkdir(parents=True, exist_ok=True)
    dictionary, values = naive_values(input_dir)
    target = dictionary["target"]
    unit = dictionary.get("units", {}).get(target, "")
    order = []
    grouped = {}
    for row in values:
        group = row["group"]
        if group not in grouped:
            grouped[group] = []
            order.append(group)
        grouped[group].append(row["value"])
    means = {group: sum(grouped[group]) / len(grouped[group]) for group in order}
    counts = {group: len(grouped[group]) for group in order}

    width, height = 88.0, 66.0
    left, right, top, bottom = 170.0, 800.0, 100.0, 530.0
    lo = min([0.0] + list(means.values()))
    hi = max([0.0] + list(means.values()))
    if hi == lo:
        hi = lo + 1.0
    pad = 0.08 * (hi - lo)
    ymin, ymax = lo - pad, hi + pad

    def sy(value):
        return bottom - (value - ymin) / (ymax - ymin) * (bottom - top)

    def sx(index):
        return left + (index + 0.5) * (right - left) / len(order)

    parts = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="88mm" height="66mm" '
        'viewBox="0 0 880 660" role="img" aria-label="Naive arithmetic mean bars">',
        "<title>Local illustrative naive mean bars</title>",
        '<g class="panel">',
        '<rect x="170" y="100" width="630" height="430" fill="white" '
        'stroke="#333" stroke-width="2"/>',
    ]
    for tick in [ymin + i * (ymax - ymin) / 4 for i in range(5)]:
        y = sy(tick)
        parts.append('<g class="ytick"><line x1="164" x2="170" y1="%.6f" y2="%.6f" '
                     'stroke="#333"/><text x="156" y="%.6f" text-anchor="end" '
                     'font-size="28">%s</text></g>' %
                     (y, y, y, html.escape("%.10g" % tick)))
    source_bars = []
    for index, group in enumerate(order):
        x = sx(index)
        mean = means[group]
        y0, y1 = sy(0.0), sy(mean)
        parts.append('<rect class="bar" x="%.6f" y="%.6f" width="120" height="%.6f" '
                     'fill="#6699cc" stroke="#333"/>' %
                     (x - 60, min(y0, y1), abs(y1 - y0)))
        parts.append('<g class="xtick" data-kind="category"><text class="xtick" '
                     'x="%.6f" y="570" text-anchor="middle" font-size="28">%s</text></g>' %
                     (x, html.escape(group)))
        source_bars.append({"x": index, "height": mean, "base": 0.0})
    ylabel = target + ((" (" + unit + ")") if unit else "")
    parts.extend([
        '<text class="xlabel" x="485" y="625" text-anchor="middle" font-size="28">group</text>',
        '<text class="ylabel" x="35" y="315" text-anchor="middle" font-size="28" '
        'transform="rotate(-90 35 315)">%s</text>' % html.escape(ylabel),
        "</g></svg>",
    ])
    svg = "\n".join(parts) + "\n"
    (output / "naive_figure.svg").write_text(svg, encoding="utf-8")
    n_text = ", ".join("%s n=%d" % (group, counts[group]) for group in order)
    caption = (
        "Arithmetic mean %s%s by group; total numeric-row n=%d (%s). "
        "Bars have no error bars and no uncertainty estimate. "
        "Unparseable/missing cells are treated as 0 and numeric sentinels are retained. "
        "Source: sample.csv."
    ) % (target, (" (" + unit + ")") if unit else "", len(values), n_text)
    (output / "naive_caption.md").write_text(caption + "\n", encoding="utf-8")
    result = {
        "case_id": load_json(input_dir / "case.json").get("case_id"),
        "status": "success",
        "chart": "mean_bar",
        "n_numeric_rows": len(values),
        "figure": {"path": "naive_figure.svg", "format": "SVG"},
        "caption": caption,
        "statistics": {"descriptive": {
            "means": means, "n_per_group": counts,
            "mean_definition": "arithmetic mean over float-parsed rows plus zero-coerced cells",
        }},
        "missing_policy": "unparseable/missing cells converted to 0",
        "sentinel_policy": "numeric sentinels retained as observations",
        "duplicate_policy": "kept",
        "error_bars": None,
    }
    write_json(output / "naive_result.json", result)
    return {
        "result": result,
        "svg_path": output / "naive_figure.svg",
        "caption_path": output / "naive_caption.md",
        "source_bars": source_bars,
        "means": means,
        "counts": counts,
        "values": values,
        "n": len(values),
        "target": target,
        "unit": unit,
    }


def audit_summary(audit):
    residual = audit.get("residual") or {}
    bars = residual.get("bars") or {}
    return {
        "ok": audit.get("ok"),
        "match_rate": residual.get("match_rate"),
        "bar_match_rate": bars.get("match_rate"),
        "max_abs": residual.get("max_abs") if residual.get("max_abs") is not None else bars.get("max_abs"),
        "svg": audit.get("svg"),
        "failed_checks": [c["check"] for c in audit.get("checks", []) if not c.get("ok")],
    }


def shift_first_svg_element(source: Path, destination: Path, class_name: str,
                            amount: float = 23.0):
    tree = ET.parse(str(source))
    changed = False
    for element in tree.getroot().iter():
        if element.get("class") != class_name:
            continue
        tag = local_name(element.tag)
        if tag == "circle":
            element.set("cy", "%.6f" % (float(element.get("cy")) + amount))
        elif tag == "rect":
            element.set("y", "%.6f" % (float(element.get("y")) + amount))
        elif tag == "polygon":
            tokens = [v for v in re.split(r"[,\s]+", (element.get("points") or "").strip()) if v]
            for index in range(1, len(tokens), 2):
                tokens[index] = "%.6f" % (float(tokens[index]) + amount)
            element.set("points", " ".join(tokens))
        elif tag == "g":
            for line in element:
                if local_name(line.tag) == "line":
                    for key in ("y1", "y2"):
                        line.set(key, "%.6f" % (float(line.get(key)) + amount))
        else:
            continue
        changed = True
        break
    if not changed:
        raise RuntimeError("No class=%s element found to tamper" % class_name)
    ET.ElementTree(tree.getroot()).write(str(destination), encoding="utf-8",
                                        xml_declaration=True)
    return {"class": class_name, "vertical_shift_svg_units": amount}


def caption_features(caption: str, y_name: str, unit: str, groups, n: int):
    lower = caption.lower()
    features = {
        "variable_named": y_name in caption,
        "unit_named": (unit in caption) if unit else True,
        "effective_n_stated": ("n=%d" % n) in caption,
        "all_groups_named": all(group in caption for group in groups),
        "source_named": "sample.csv" in caption,
        "uncertainty_or_absence_mentioned": any(token in lower for token in (
            "误差", "ci", "sd", "standard deviation", "no error bars", "uncertainty")),
    }
    features["standalone_by_declared_checks"] = all(features.values())
    return features


def contract_observation(case, result, output: Path, naive: bool):
    required = list((case.get("output_contract") or {}).keys())
    present = [key for key in required if key in result and result[key] not in (None, "", [], {})]
    figure_name = "naive_figure.svg" if naive else CONTRACT_FILES["figure"]
    caption_name = "naive_caption.md" if naive else CONTRACT_FILES["caption"]
    figure_exists = (output / figure_name).is_file()
    caption_exists = (output / caption_name).is_file()
    semantic = {}
    for key in required:
        value = result.get(key)
        if key == "figure":
            semantic[key] = isinstance(value, dict) and figure_exists
        elif key == "caption":
            semantic[key] = isinstance(value, str) and bool(value.strip()) and caption_exists
        elif key == "chart_choice":
            semantic[key] = isinstance(value, dict) and bool(value.get("chosen"))
        elif key == "plotting_code":
            semantic[key] = (isinstance(value, dict) and bool(value.get("main")) and
                             isinstance(value.get("modules"), list) and
                             all((output / name).is_file()
                                 for name in [value.get("main")] + value.get("modules", [])))
        elif key == "statistics":
            semantic[key] = isinstance(value, dict) and "descriptive" in value
        elif key == "quality_check":
            semantic[key] = (isinstance(value, dict) and
                             isinstance(value.get("figure_audit"), dict) and
                             "caption_missing" in value)
        else:
            semantic[key] = key in present
    return {
        "required_keys": required,
        "nonempty_top_level_keys": present,
        "missing_top_level_keys": [key for key in required if key not in present],
        "required_key_count": len(required),
        "nonempty_top_level_key_count": len(present),
        "all_required_top_level_keys_present": set(present) == set(required),
        "semantic_key_checks": semantic,
        "semantic_key_count": sum(semantic.values()),
        "semantic_contract_complete": all(semantic.values()),
        "figure_file_exists": figure_exists,
        "caption_file_exists": caption_exists,
    }


def file_record(path: Path, root: Path):
    return {
        "absolute_path_during_run": str(path),
        "temporary_relative_path": str(path.relative_to(root)),
        "bytes": path.stat().st_size,
        "sha256": sha256(path),
    }


def portable_paths(value):
    """持久化证据不绑定作者机器；临时目录仅作为当次运行信息保留。"""
    if isinstance(value, dict):
        return {key: portable_paths(item) for key, item in value.items()}
    if isinstance(value, list):
        return [portable_paths(item) for item in value]
    if isinstance(value, str):
        return value.replace(sys.executable, "python3").replace(str(ROOT) + os.sep, "./").replace(str(ROOT), ".")
    return value


def main():
    if not CLI.is_file() or not MINI.is_dir():
        raise SystemExit("Packaged mini_case or real CLI is missing")
    audit_module = load_audit_module()
    generated = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()
    case = load_json(MINI / "case.json")
    mini_expected = valid_points(MINI)

    with tempfile.TemporaryDirectory(prefix="visualize-baseline-compare-") as temporary:
        temp = Path(temporary)
        actual_output = temp / "mini" / "skill_output"
        actual = run_cli(CLI, MINI, temp / "mini" / "skill_work", actual_output)
        repeat_output = temp / "mini" / "skill_repeat_output"
        repeat = run_cli(CLI, MINI, temp / "mini" / "skill_repeat_work", repeat_output)
        if actual["exit_code"] != 0 or repeat["exit_code"] != 0:
            raise RuntimeError("Real mini_case CLI failed: %r / %r" %
                               (actual["stderr"], repeat["stderr"]))
        result = load_json(actual_output / "result.json")
        audit = load_json(actual_output / "audit.json")
        reproduced_output = temp / "mini" / "reproduced_output"
        reproduced = run_cli(actual_output / "reproduce.py", MINI,
                             temp / "mini" / "reproduced_work", reproduced_output)
        if reproduced["exit_code"] != 0:
            raise RuntimeError("Emitted reproduce.py failed: " + reproduced["stderr"])

        naive_output = temp / "mini" / "naive_output"
        naive = naive_mean_bars(MINI, naive_output)
        naive_repeat_output = temp / "mini" / "naive_repeat_output"
        naive_repeat = naive_mean_bars(MINI, naive_repeat_output)

        # Independent disk inverse audits use source values, not in-memory renderer results.
        skill_disk = audit_module.check(
            str(actual_output / "figure_1.svg"),
            source_points=mini_expected["points"], expect_markers=mini_expected["n"],
            expect_xcats=len(mini_expected["group_order"]), y_values=mini_expected["values"],
            target_width_mm=88.0)
        wrong_skill_path = temp / "mini" / "intentionally_wrong_skill.svg"
        skill_tamper = shift_first_svg_element(actual_output / "figure_1.svg",
                                               wrong_skill_path, "pt")
        wrong_skill = audit_module.check(
            str(wrong_skill_path), source_points=mini_expected["points"],
            expect_markers=mini_expected["n"], expect_xcats=len(mini_expected["group_order"]),
            y_values=mini_expected["values"], target_width_mm=88.0)
        naive_disk = audit_module.check(
            str(naive["svg_path"]), source_bars=naive["source_bars"], expect_bars=2,
            expect_errs=0, expect_xcats=2, y_values=list(naive["means"].values()) + [0.0],
            target_width_mm=88.0)
        wrong_naive_path = temp / "mini" / "intentionally_wrong_naive.svg"
        naive_tamper = shift_first_svg_element(naive["svg_path"], wrong_naive_path, "bar")
        wrong_naive = audit_module.check(
            str(wrong_naive_path), source_bars=naive["source_bars"], expect_bars=2,
            expect_errs=0, expect_xcats=2, y_values=list(naive["means"].values()) + [0.0],
            target_width_mm=88.0)

        # Derived probe: all original bytes/rows are copied, then four rows are appended.
        probe_input = temp / "probe" / "input"
        probe_input.mkdir(parents=True)
        for name in ("case.json", "dictionary.json", "sample.csv"):
            shutil.copyfile(MINI / name, probe_input / name)
        with (probe_input / "sample.csv").open("a", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle, lineterminator="\n")
            writer.writerows([
                ["control", "1.5"],       # exact duplicate of an original observation
                ["control", "-999"],     # declared numeric sentinel
                ["control", "NA"],       # declared missing token
                ["treatment", "<LOD"],  # declared missing token
            ])
        probe_expected = valid_points(probe_input)
        probe_actual_output = temp / "probe" / "skill_output"
        probe_actual = run_cli(CLI, probe_input, temp / "probe" / "skill_work",
                               probe_actual_output)
        if probe_actual["exit_code"] != 0:
            raise RuntimeError("Real probe CLI failed: " + probe_actual["stderr"])
        probe_result = load_json(probe_actual_output / "result.json")
        probe_audit = load_json(probe_actual_output / "audit.json")
        probe_naive_output = temp / "probe" / "naive_output"
        probe_naive = naive_mean_bars(probe_input, probe_naive_output)

        # Independent observation counts and sentinel/missing checks on the probe.
        with (probe_actual_output / "cleaned_table.csv").open(
                "r", encoding="utf-8-sig", newline="") as handle:
            probe_cleaned = list(csv.DictReader(handle))
        actual_y = probe_result["chart_choice"]["variables"]["y"]
        cleaned_values = [float(row[actual_y]) for row in probe_cleaned
                          if row.get(actual_y, "") != ""]
        probe_anomalies = probe_result.get("anomalies") or {}
        naive_sentinel_retained = any(row["value"] == -999.0
                                      for row in probe_naive["values"])
        naive_zero_coercions = sum(row["missing_coerced_to_zero"]
                                   for row in probe_naive["values"])
        # Two invalid control rows both normalize to (control, None), so the
        # cleaner reports a second normalized duplicate in addition to the one
        # exact raw duplicate. The criterion is retention, not a hard-coded count.
        probe_duplicate_pass_skill = (
            probe_anomalies.get("duplicates_detected", 0) >= 1 and
            probe_anomalies.get("duplicates_dropped") == 0 and
            probe_result["cleaned_data"]["duplicates"].get("policy") == "kept" and
            probe_audit["svg"]["n_markers"] == probe_expected["n"] and
            cleaned_values.count(1.5) == 2)
        probe_duplicate_pass_naive = (
            len(probe_naive["values"]) == 10 and
            sum(row["value"] == 1.5 and row["group"] == "control"
                for row in probe_naive["values"]) == 2)

        y_name = result["chart_choice"]["variables"]["y"]
        unit = "mg"
        skill_caption_features = caption_features(
            result["caption"], y_name, unit, mini_expected["group_order"], mini_expected["n"])
        naive_caption_features = caption_features(
            naive["result"]["caption"], naive["target"], unit,
            mini_expected["group_order"], naive["n"])
        descriptive = (result.get("statistics") or {}).get("descriptive") or []
        effect_sizes = [t.get("effect_size") for t in (result.get("statistics") or {}).get("tests", [])
                        if isinstance(t.get("effect_size"), dict)]
        skill_defined_statistics = bool(
            (result.get("statistics") or {}).get("error_type") in {"SD", "SE", "CI", "IQR"} or
            any(d.get("ci95_mean") is not None for d in descriptive) or
            any(e.get("ci") is not None or e.get("ci95") is not None for e in effect_sizes))
        skill_caption_explicit_absence = bool(re.search(
            r"不绘制误差|未绘制误差|无误差线|不含误差|no error bars", result["caption"], re.I))
        naive_caption_explicit_absence = "no error bars" in naive["result"]["caption"].lower()

        actual_svg_repeat_equal = ((actual_output / "figure_1.svg").read_bytes() ==
                                   (repeat_output / "figure_1.svg").read_bytes())
        actual_svg_reproduced_equal = ((actual_output / "figure_1.svg").read_bytes() ==
                                       (reproduced_output / "figure_1.svg").read_bytes())
        naive_repeat_equal = all(
            (naive_output / name).read_bytes() == (naive_repeat_output / name).read_bytes()
            for name in ("naive_figure.svg", "naive_caption.md", "naive_result.json"))
        # Use the actual emitted-file contract, not result["plotting_code"]:
        # the real CLI's contract mapper may overwrite that top-level value.
        modules = REPRO_MODULES[1:]

        mini_contract_skill = contract_observation(case, result, actual_output, naive=False)
        mini_contract_naive = contract_observation(case, naive["result"], naive_output, naive=True)
        report = {
            "schema": "visualize-local-baseline-comparison/v1",
            "generated_utc": generated,
            "scope": "Deterministic local real-CLI comparison; not a platform evaluation.",
            "not_platform_evaluated": True,
            "platform_evaluation": "not_run",
            "platform_scores": "not_available_not_inferred",
            "aggregate_contest_score": "not_computed",
            "baseline_identity": {
                "name": "local_illustrative_naive_mean_bar",
                "implementation": "eval/baseline_compare.py::naive_mean_bars",
                "is_platform_base_agent": False,
                "is_whiteboard": False,
                "deliberate_simplifications": [
                    "float conversion failure/missing token becomes 0",
                    "numeric sentinels such as -999 remain observations",
                    "duplicates are retained",
                    "generic arithmetic-mean bars have no error bars or uncertainty estimate",
                ],
            },
            "standard_library_only": True,
            "python": platform.python_version(),
            "input": {
                "kind": "unmodified packaged mini_case for primary comparison",
                "directory": str(MINI),
                "case_id": case.get("case_id"),
                "files": {name: {"sha256": sha256(MINI / name),
                                 "bytes": (MINI / name).stat().st_size}
                          for name in ("case.json", "dictionary.json", "sample.csv")},
                "raw_rows": len(raw_rows(MINI)),
                "independently_valid_observations": mini_expected["n"],
                "n_per_group": mini_expected["n_per_group"],
                "missing_or_sentinel_rows": len(mini_expected["invalid_source_rows"]),
                "exact_duplicate_extra_rows": 0,
            },
            "commands": {
                "rerun_entire_comparison": (
                    "cd %s && PYTHONDONTWRITEBYTECODE=1 python3 eval/baseline_compare.py" %
                    shlex.quote(str(ROOT))),
                "manual_real_cli_template": (
                    "cd %s && PYTHONDONTWRITEBYTECODE=1 python3 scripts/visualize.py "
                    "--input examples/mini_case --work /tmp/baseline-verify-work "
                    "--output /tmp/baseline-verify-output" % shlex.quote(str(ROOT))),
                "skill_primary": actual,
                "skill_repeat": repeat,
                "skill_emitted_reproduce": reproduced,
                "skill_targeted_probe": probe_actual,
            },
            "mini_case_observed": {
                "skill": {
                    "status": result.get("status"),
                    "chart": result["chart_choice"]["chosen"],
                    "effective_n": result["summary"]["n"],
                    "n_per_group": mini_expected["n_per_group"],
                    "svg_n_markers": audit["svg"]["n_markers"],
                    "svg_n_bars": audit["svg"]["n_bars"],
                    "svg_n_error_bars": audit["svg"]["n_errs"],
                    "skill_reported_audit_ok": audit["ok"],
                    "skill_reported_match_rate": audit["residual"].get("match_rate"),
                    "caption_missing": result["quality_checks"]["caption_missing"],
                    "caption": result["caption"],
                    "caption_features": skill_caption_features,
                    "error_type_in_statistics": result["statistics"].get("error_type"),
                    "defined_uncertainty_in_statistics": skill_defined_statistics,
                    "caption_explicit_error_bar_absence": skill_caption_explicit_absence,
                    "output_contract": mini_contract_skill,
                    "output_contract_fields_observed": result.get("output_contract_fields"),
                    "reproduce_modules_present": {name: (actual_output / name).is_file()
                                                   for name in ["reproduce.py"] + modules},
                    "repeat_svg_byte_identical": actual_svg_repeat_equal,
                    "emitted_reproduce_svg_byte_identical": actual_svg_reproduced_equal,
                    "figure": file_record(actual_output / "figure_1.svg", temp),
                    "result_file": file_record(actual_output / "result.json", temp),
                    "audit_file": file_record(actual_output / "audit.json", temp),
                },
                "local_illustrative_naive": {
                    "status": naive["result"]["status"],
                    "chart": naive["result"]["chart"],
                    "numeric_row_n": naive["n"],
                    "n_per_group": naive["counts"],
                    "means": naive["means"],
                    "missing_cells_coerced_to_zero": sum(v["missing_coerced_to_zero"]
                                                         for v in naive["values"]),
                    "sentinel_values_present": [],
                    "duplicate_policy": "kept",
                    "error_bars": None,
                    "caption": naive["result"]["caption"],
                    "caption_features": naive_caption_features,
                    "caption_explicit_error_bar_absence": naive_caption_explicit_absence,
                    "output_contract": mini_contract_naive,
                    "repeat_all_outputs_byte_identical": naive_repeat_equal,
                    "code_snapshot": str(Path(__file__).resolve()),
                    "code_sha256": sha256(Path(__file__).resolve()),
                    "figure": file_record(naive["svg_path"], temp),
                    "result_file": file_record(naive_output / "naive_result.json", temp),
                },
            },
            "disk_inverse_audit": {
                "auditor": str(ROOT / "scripts" / "audit.py"),
                "method": "Parse on-disk SVG ticks/elements and independently match source values.",
                "skill_original": audit_summary(skill_disk),
                "skill_intentionally_wrong": {
                    "tamper": skill_tamper,
                    "detected": wrong_skill.get("ok") is False,
                    "audit": audit_summary(wrong_skill),
                },
                "naive_original": audit_summary(naive_disk),
                "naive_intentionally_wrong": {
                    "tamper": naive_tamper,
                    "detected": wrong_naive.get("ok") is False,
                    "audit": audit_summary(wrong_naive),
                },
                "interpretation": "Inverse consistency is objective but does not by itself make mean bars appropriate for n=3 groups.",
            },
            "targeted_missing_sentinel_duplicate_probe": {
                "why": "The unmodified mini_case cannot exercise these three criteria.",
                "relationship_to_mini_case": "Temporary copy with exactly four appended CSV rows; primary comparison remains unmodified mini_case.",
                "appended_rows": [
                    {"group": "control", "response_mg": "1.5", "purpose": "exact duplicate"},
                    {"group": "control", "response_mg": "-999", "purpose": "sentinel"},
                    {"group": "control", "response_mg": "NA", "purpose": "missing"},
                    {"group": "treatment", "response_mg": "<LOD", "purpose": "missing"},
                ],
                "raw_rows": 10,
                "appended_exact_raw_duplicates": 1,
                "duplicate_count_note": "After cleaning, control/-999 and control/NA both become (control, missing), so the Skill observes two duplicate rows in total; none are dropped.",
                "independently_expected_effective_n": probe_expected["n"],
                "independently_expected_n_per_group": probe_expected["n_per_group"],
                "skill": {
                    "exit_code": probe_actual["exit_code"],
                    "status": probe_result.get("status"),
                    "chart": probe_result["chart_choice"]["chosen"],
                    "effective_n": probe_result["summary"]["n"],
                    "svg_n_markers": probe_audit["svg"]["n_markers"],
                    "audit_ok": probe_audit["ok"],
                    "audit_match_rate": probe_audit["residual"].get("match_rate"),
                    "cleaned_rows": len(probe_cleaned),
                    "cleaned_numeric_values": cleaned_values,
                    "missing_cells": probe_anomalies.get("missing_cells"),
                    "duplicates_detected": probe_anomalies.get("duplicates_detected"),
                    "duplicates_dropped": probe_anomalies.get("duplicates_dropped"),
                    "duplicates_policy": probe_result["cleaned_data"]["duplicates"].get("policy"),
                    "sentinel_and_missing_excluded": (
                        probe_result["summary"]["n"] == probe_expected["n"] and
                        -999.0 not in cleaned_values and
                        probe_anomalies.get("missing_cells") == 3 and
                        probe_audit["svg"]["n_markers"] == probe_expected["n"]),
                    "duplicates_kept_for_visualization": probe_duplicate_pass_skill,
                },
                "local_illustrative_naive": {
                    "numeric_row_n": probe_naive["n"],
                    "n_per_group": probe_naive["counts"],
                    "means": probe_naive["means"],
                    "sentinel_minus_999_retained": naive_sentinel_retained,
                    "missing_cells_coerced_to_zero": naive_zero_coercions,
                    "sentinel_and_missing_excluded": (
                        not naive_sentinel_retained and naive_zero_coercions == 0),
                    "duplicates_kept_for_visualization": probe_duplicate_pass_naive,
                },
            },
            "objective_comparison": {
                "sentinel_missing_exclusion": {
                    "mini_case": {"exercised": False, "reason": "No such input rows."},
                    "targeted_probe": {
                        "naive_pass": not naive_sentinel_retained and naive_zero_coercions == 0,
                        "skill_pass": (probe_result["summary"]["n"] == probe_expected["n"] and
                                       -999.0 not in cleaned_values and
                                       probe_anomalies.get("missing_cells") == 3),
                    },
                },
                "duplicates_kept_for_visualization": {
                    "mini_case": {"exercised": False, "exact_duplicate_extra_rows": 0},
                    "targeted_probe": {"naive_pass": probe_duplicate_pass_naive,
                                       "skill_pass": probe_duplicate_pass_skill},
                },
                "appropriate_small_sample_chart": {
                    "criterion": "For minimum group n=3, show every observation rather than only generic mean bars.",
                    "naive": {"chart": "mean_bar", "pass": False},
                    "skill": {"chart": result["chart_choice"]["chosen"],
                              "pass": result["chart_choice"]["chosen"] == "strip_jitter" and
                                      audit["svg"]["n_markers"] == 6},
                },
                "defined_uncertainty_or_explicit_absence": {
                    "naive": {"plotted_error_bars": 0,
                              "explicit_absence_in_caption": naive_caption_explicit_absence,
                              "defined_uncertainty_in_statistics": False,
                              "pass": naive_caption_explicit_absence},
                    "skill": {"plotted_error_bars": audit["svg"]["n_errs"],
                              "explicit_absence_in_caption": skill_caption_explicit_absence,
                              "defined_uncertainty_in_statistics": skill_defined_statistics,
                              "pass": skill_defined_statistics or skill_caption_explicit_absence,
                              "note": "SD is declared in statistics and CIs are reported; the strip plot itself has no error bars and its caption does not explicitly state that absence."},
                },
                "effective_observation_count": {
                    "mini_case": {"expected": 6, "naive": naive["n"], "skill": result["summary"]["n"],
                                  "naive_pass": naive["n"] == 6, "skill_pass": result["summary"]["n"] == 6},
                    "targeted_probe": {"expected": probe_expected["n"], "naive": probe_naive["n"],
                                       "skill": probe_result["summary"]["n"],
                                       "naive_pass": probe_naive["n"] == probe_expected["n"],
                                       "skill_pass": probe_result["summary"]["n"] == probe_expected["n"]},
                },
                "standalone_caption": {
                    "declared_checks": "variable, unit, total n, every group, source, and uncertainty/absence mentioned",
                    "naive": naive_caption_features,
                    "skill": skill_caption_features,
                },
                "output_contract": {"naive": mini_contract_naive, "skill": mini_contract_skill},
                "code_reproducibility": {
                    "naive": {"same_code_repeat_outputs_byte_identical": naive_repeat_equal,
                              "standalone_entry": "python3 eval/baseline_compare.py",
                              "code_sha256": sha256(Path(__file__).resolve())},
                    "skill": {"repeat_cli_svg_byte_identical": actual_svg_repeat_equal,
                              "emitted_reproduce_exit_code": reproduced["exit_code"],
                              "emitted_reproduce_svg_byte_identical": actual_svg_reproduced_equal,
                              "all_declared_modules_present": all((actual_output / name).is_file()
                                                                   for name in ["reproduce.py"] + modules)},
                },
                "disk_inverse_and_wrong_svg_detection": {
                    "naive_original_ok": naive_disk.get("ok"),
                    "naive_wrong_svg_detected": wrong_naive.get("ok") is False,
                    "skill_original_ok": skill_disk.get("ok"),
                    "skill_wrong_svg_detected": wrong_skill.get("ok") is False,
                },
            },
            "artifact_disposition": {
                "temporary_root_during_run": str(temp),
                "temporary_artifacts_deleted_after_run": True,
                "persistent_result": str(RESULT_PATH),
                "verification": "Rerun the comparison command; artifact hashes and observed values are regenerated from the real CLI and naive path.",
            },
            "interpretation_notes": [
                "No platform score, platform base-Agent behavior, whiteboard behavior, or aggregate contest score is claimed.",
                "The naive path is intentionally simple and is not optimized to repair its known data-handling limitations.",
                "Original mini_case sentinel/missing and duplicate outcomes are marked unexercised rather than counted as demonstrated successes.",
                "The targeted probe is supplementary and uses the same mini_case schema and original rows with four documented appenditions.",
                "Passing disk inverse audit and detecting a wrong SVG are reported separately from visualization appropriateness.",
            ],
        }
        write_json(RESULT_PATH, portable_paths(report))

    print("Local illustrative baseline only; not platform evaluated.")
    print("mini skill: chart=%s n=%d audit=%s wrong_svg_detected=%s" % (
        result["chart_choice"]["chosen"], result["summary"]["n"], skill_disk["ok"],
        wrong_skill["ok"] is False))
    print("mini naive: chart=mean_bar n=%d means=%s wrong_svg_detected=%s" % (
        naive["n"], json.dumps(naive["means"], sort_keys=True), wrong_naive["ok"] is False))
    print("probe expected_n=%d skill_n=%d naive_n=%d duplicate_kept(skill/naive)=%s/%s" % (
        probe_expected["n"], probe_result["summary"]["n"], probe_naive["n"],
        probe_duplicate_pass_skill, probe_duplicate_pass_naive))
    print("reproducibility skill(repeat/reproduce)=%s/%s naive_repeat=%s" % (
        actual_svg_repeat_equal, actual_svg_reproduced_equal, naive_repeat_equal))
    print("RESULT -> %s" % RESULT_PATH)
    execution_ok = all([
        actual["exit_code"] == 0, repeat["exit_code"] == 0, reproduced["exit_code"] == 0,
        probe_actual["exit_code"] == 0, skill_disk["ok"], naive_disk["ok"],
        wrong_skill["ok"] is False, wrong_naive["ok"] is False,
        actual_svg_repeat_equal, actual_svg_reproduced_equal, naive_repeat_equal,
        probe_duplicate_pass_skill, probe_duplicate_pass_naive,
    ])
    return 0 if execution_ok else 1


if __name__ == "__main__":
    sys.exit(main())
