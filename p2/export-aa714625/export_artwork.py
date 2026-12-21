#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Official entry: export_artwork.py <要求.json> <作图脚本.py> <输出目录>.

Writes the requested figure file, preflight.json and result.json.  Exit 0 means
export and inspection completed (check all_pass for compliance); exit 1 means
export failed.
Requires matplotlib, numpy, Pillow and pypdf; no external converter is needed.
"""
from __future__ import annotations

import json
import os
import platform
import sys
import time
import traceback
import warnings

import matplotlib
import numpy as np

from export_core import (MM_PER_INCH, enforce_line_width, fit_layout, flatten_transparency,
                         load_figure, load_requirements, native_image_dpi, preserve_vector_artists, save_figure)
from inspect_output import build_checks, check, inspect_eps, inspect_pdf, inspect_tiff

VERSION = "2.0.0"


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    started = time.time()
    if len(argv) != 3:
        sys.stderr.write("usage: export_artwork.py <requirements.json> <figure_script.py> <output_dir>\n")
        return 1
    req_path, fig_path, out_dir = argv
    os.makedirs(out_dir, exist_ok=True)
    report = {"schema_version": VERSION, "generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "file": None, "checks": {}, "all_pass": False, "status": "failed", "exit_code": 1,
              "errors": [], "notes": [],
              "environment": {"python": platform.python_version(), "matplotlib": matplotlib.__version__,
                              "numpy": np.__version__, "platform": platform.platform()}}
    code = 1
    try:
        spec = load_requirements(req_path)
        report["file"] = spec["file_name"]
        report["requirements"] = spec["raw"]
        if spec["format"] not in ("TIFF", "PDF", "EPS"):
            raise ValueError("unsupported format: %r" % spec["format"])
        if not spec["file_name"]:
            raise ValueError("file_name missing")
        if not spec["width_mm"] or spec["width_mm"] <= 0:
            raise ValueError("width_mm must be a positive number")
        target = os.path.join(out_dir, os.path.basename(spec["file_name"]))
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            fig = load_figure(fig_path)
        report["notes"].extend("figure import: " + str(w.message)[:160] for w in caught)
        report["layout"] = fit_layout(fig, spec)
        if spec["format"] in ("PDF", "EPS"):
            report["vector_preservation"] = preserve_vector_artists(fig)
        if not spec["transparency_allowed"]:
            report["transparency_flattened"] = flatten_transparency(fig)
        if spec["format"] in ("PDF", "EPS") and spec["min_line_width_pt"]:
            report["line_width_enforcement"] = enforce_line_width(fig, spec["min_line_width_pt"])
        if os.path.exists(target):
            os.remove(target)
        native_images = native_image_dpi(fig) if spec["format"] == "PDF" else []
        saved = save_figure(fig, target, spec["format"], spec,
                            outline=(spec["format"] in ("PDF", "EPS") and spec["fonts"] == "outline"))
        report["export_warnings"] = saved["warnings"]
        if saved["text_outline"] is not None:
            report["text_outline"] = saved["text_outline"]
        size_mb = os.path.getsize(target) / (1024.0 * 1024.0)
        if spec["format"] == "TIFF":
            facts = inspect_tiff(target)
            tag = facts.get("dpi_tag")
            facts["width_mm"] = facts["pixels"][0] / tag[0] * MM_PER_INCH if tag else None
            facts["height_mm"] = facts["pixels"][1] / tag[1] * MM_PER_INCH if tag else None
        elif spec["format"] == "PDF":
            facts = inspect_pdf(target)
        else:
            facts = inspect_eps(target)
        report["measured_file"] = facts
        if native_images:
            report["measured_file"]["native_raster_images"] = native_images
        report["checks"] = build_checks(spec, facts, size_mb)
        report["all_pass"] = all(item["pass"] is True for item in report["checks"].values())
        report["status"] = "passed" if report["all_pass"] else "failed_checks"
        # The evaluator can grade the actual artifact and truthful report even
        # when a requirement fails.  A completed inspection is not a process error.
        code = 0
    except Exception as exc:
        report["errors"].append("%s: %s" % (type(exc).__name__, exc))
        report["traceback"] = traceback.format_exc()[-2000:]
        if not report["checks"]:
            report["checks"] = {"export": check("export the figure file", "%s: %s" % (type(exc).__name__, str(exc)[:120]), False)}
        report["status"] = "failed"
        code = 1
    report["duration_s"] = round(time.time() - started, 2)
    report["exit_code"] = code
    with open(os.path.join(out_dir, "preflight.json"), "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    raw_requirements = report.get("requirements") or {}
    result = {"case_id": raw_requirements.get("case_id", raw_requirements.get("id")),
              "output_contract": raw_requirements.get("output_contract") or {},
              "status": "success" if report["all_pass"] else ("partial" if report["checks"] and code == 0 else "failed"),
              "all_pass": report["all_pass"], "file": report["file"], "preflight": "preflight.json",
              "checks": report["checks"], "errors": report["errors"],
              "sources": [os.path.basename(req_path), os.path.basename(fig_path)]}
    with open(os.path.join(out_dir, "result.json"), "w", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False, indent=2)
    print(json.dumps({"file": report["file"], "all_pass": report["all_pass"], "status": report["status"],
                      "failed": [k for k, c in report["checks"].items() if c["pass"] is not True],
                      "errors": report["errors"]}, ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main())
